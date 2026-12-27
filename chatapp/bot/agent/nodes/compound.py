"""复合任务节点:本地路由、帮助检索、独立日期子任务、帮助子任务与确定性汇合。

设计要点:
    1. ``route_tasks`` 只在 ``BOT_COMPOUND_TASKS`` 打开且增强路径下做本地路由:命中白名单
       「产品帮助 + 日期差」才进复合分支,其他路径原样走原图;
    2. 日期子任务在独立的专用场景(``date_subtask``)里运行:消息数组只有受控策略、
       当日日期 / 时区、工具 Schema 与日期子句,不带帮助片段、记忆、摘要与画像;
    3. 帮助子任务用独立消息数组,不带工具定义、工具调用消息或结果;
    4. 汇合只接受服务端校验过的分项:帮助项走引用校验,日期项由服务端从成功工具结果
       确定性渲染;汇总结果仍交给 ``output_filter`` / ``commit_check`` 与原发送流程。
"""

import logging

from django.conf import settings

from config import metrics

from ...models import BotModelConfig, BotTurn
from ... import safety
from .. import compound as rules
from .. import prompts
from .. import tools as agent_tools
from ..state import STALE
from .context import fresh_binding, revision_matches
from .finalize import finalize_knowledge_reply

logger = logging.getLogger(__name__)


def _config_for(state: dict):
    """取本轮模型配置(优先用 state 里的对象,其次按 id 查库)。

    参数说明:
        state: ``TurnState``。

    返回参数:
        ``BotModelConfig`` 实例或 ``None``。

    使用示例:
        ``config = _config_for(state)``
    """
    config = state.get("config")
    if config is not None:
        return config
    config_id = state.get("config_id")
    if config_id:
        return BotModelConfig.objects.filter(pk=config_id).first()
    return None


def route_tasks(state: dict) -> dict:
    """本地路由器:白名单「产品帮助 + 日期差」复合请求 → ``help_and_date``。

    参数说明:
        state: ``TurnState``(读 ``turn_id`` / ``enhanced``)。

    返回参数:
        增量字典:命中时 ``compound_route="help_and_date"`` 并带子句 / 原始区间;
        未命中(开关关、非增强路径或本地规则不匹配)时 ``compound_route=""``。

    使用示例:
        ``route_tasks(state)``(由 LangGraph 的 route_tasks 节点调用)

    备注信息:
        本地规则只读用户原文,不调模型、不做改写授权;命中与否都不影响其他路径。
    """
    if not bool(getattr(settings, "BOT_COMPOUND_TASKS", False)) or not state.get("enhanced"):
        return {"compound_route": "", "compound": {}}
    turn = BotTurn.objects.filter(pk=state.get("turn_id")).first()
    text = str(getattr(turn, "user_text", "") or "")
    matched = rules.route(text)
    if matched is None:
        return {"compound_route": "", "compound": {}}
    logger.info("复合任务路由命中 binding=%s route=%s", state.get("binding_id"),
                matched.get("route"))
    return {"compound_route": str(matched.get("route") or ""), "compound": matched}


def _retrieve_help(clause: str, *, retriever, knowledge_module):
    """只在产品帮助子句上做一次检索(失败按无证据降级,不把整轮打挂)。

    参数说明:
        clause: 产品帮助子句原文。
        retriever: ``retrieve(text) -> Retrieval`` 可调用对象。
        knowledge_module: 知识领域模块(取 ``Retrieval`` 与 ``KIND_*``)。

    返回参数:
        检索结果对象(``chat`` / ``no_evidence`` / ``evidence``)。

    使用示例:
        ``retrieval = _retrieve_help(clause, retriever=retriever,
        knowledge_module=knowledge)``
    """
    try:
        retrieval = retriever(clause)
    except Exception:  # noqa: BLE001  检索故障按无证据处理
        logger.warning("复合帮助检索失败,按无证据处理", exc_info=True)
        retrieval = knowledge_module.Retrieval(
            kind=knowledge_module.KIND_NO_EVIDENCE, reason="error")
    if retrieval is not None:
        metrics.BOT_KNOWLEDGE.labels(result=retrieval.kind).inc()
        metrics.BOT_KNOWLEDGE_SECONDS.observe(
            max(0.0, float(getattr(retrieval, "elapsed_ms", 0) or 0) / 1000.0))
    return retrieval


def compound_retrieve(state: dict, *, retriever=None, knowledge_module=None) -> dict:
    """复合路径的帮助子任务检索与日期子任务可用性判断。

    参数说明:
        state: ``TurnState``(读 ``compound`` / ``enhanced`` / ``budget`` / ``config``)。
        retriever: ``retrieve(text) -> Retrieval``;为空用 ``knowledge_module.retrieve``。
        knowledge_module: 知识领域模块(默认 ``bot.knowledge``)。

    返回参数:
        增量字典:更新后的 ``compound``、帮助检索 ``retrieval`` 与 ``knowledge_version``,
        ``route`` 为 ``date``(先跑日期子任务)/``help``(再跑帮助子任务)/``merge``(直接汇合)。

    使用示例:
        ``compound_retrieve(state, retriever=knowledge.retrieve,
        knowledge_module=knowledge)``
    """
    if knowledge_module is None:
        from ... import knowledge as knowledge_module
    if retriever is None:
        retriever = knowledge_module.retrieve
    compound = dict(state.get("compound") or {})
    retrieval = _retrieve_help(str(compound.get("help_clause") or ""),
                               retriever=retriever, knowledge_module=knowledge_module)
    evidence = (retrieval is not None
                and getattr(retrieval, "kind", "") == knowledge_module.KIND_EVIDENCE)
    if evidence:
        help_item = {"status": "pending", "bubbles": [], "sources": []}
    else:
        reason = str(getattr(retrieval, "reason", "") or "")
        logger.info("复合帮助检索无证据 binding=%s reason=%s",
                    state.get("binding_id"), reason)
        help_item = {"status": "no_evidence",
                     "bubbles": [knowledge_module.fallback_reply(reason)], "sources": []}
    compound["help"] = help_item

    date_item = dict(compound.get("date") or {})
    if not date_item:
        budget = state.get("budget")
        config = _config_for(state)
        tools_ready = (bool(state.get("enhanced")) and config is not None
                       and bool(getattr(config, "tools_verified", False))
                       and bool(agent_tools.visible_tools(agent_tools.scenario_for(
                           None, compound_phase="date"))))
        budget_ready = budget is not None and budget.can_call_model()
        if tools_ready and budget_ready:
            date_item = {"status": "pending", "bubbles": []}
        else:
            date_item = rules.date_unavailable()
            logger.info("日期子任务未启用 binding=%s tools_ready=%s budget_ready=%s",
                        state.get("binding_id"), tools_ready, budget_ready)
        compound["date"] = date_item

    if date_item.get("status") == "pending":
        route = "date"
    elif help_item.get("status") == "pending":
        route = "help"
    else:
        route = "merge"
    version = str(getattr(retrieval, "version_key", "") or "") if evidence else ""
    return {"compound": compound, "retrieval": retrieval, "knowledge_version": version,
            "route": route}


def date_compose(state: dict) -> dict:
    """日期子任务拼装:孤立消息数组 + 专用场景 ``date_subtask`` + date_diff 工具定义。

    参数说明:
        state: ``TurnState``(读 ``compound`` / ``binding_id`` / ``turn_id`` / ``budget``)。

    返回参数:
        增量字典:``messages`` / ``tool_defs`` / ``scenario`` / ``compound_phase="date"``,
        ``route`` 为 ``call_model``、``reload`` 或 ``end``。

    使用示例:
        ``date_compose(state)``(由 LangGraph 的 compound_date_compose 节点调用)

    备注信息:
        消息里只有受控策略、当日日期 / 时区与日期子句:不带帮助片段、记忆、摘要与画像。
    """
    binding = fresh_binding(state.get("binding_id"))
    if binding is None or binding.status != "active":
        return {"status": STALE, "skip_reason": "unbound", "route": "end"}
    turn = BotTurn.objects.filter(pk=state.get("turn_id")).first()
    if turn is None:
        return {"status": STALE, "skip_reason": "memory_changed", "route": "end"}
    compound = state.get("compound") or {}
    scenario = agent_tools.scenario_for(None, compound_phase="date")
    messages, stats = prompts.build_date_subtask_messages(
        str(compound.get("date_clause") or ""))
    tool_defs = list(agent_tools.visible_tools(scenario))
    stats["tool_definition_tokens"] = agent_tools.definition_tokens(tool_defs)
    if not revision_matches(turn):
        logger.info("日期子任务拼装期间记忆版本变化 binding=%s", state.get("binding_id"))
        return {"route": "reload"}
    return {"messages": messages, "tool_defs": tool_defs,
            "scenario": scenario,
            "compound_phase": "date", "stats": stats, "route": "call_model"}


def date_done(state: dict) -> dict:
    """日期子任务没有发起原生工具调用:丢弃模型正文,服务端给澄清或不可用文案。

    参数说明:
        state: ``TurnState``(读 ``compound``)。

    返回参数:
        增量字典:写回 ``compound["date"]`` 的服务端分项,``route="compound_help"``。

    使用示例:
        ``date_done(state)``(由 LangGraph 的 compound_date_done 节点调用)
    """
    compound = dict(state.get("compound") or {})
    clause = str(compound.get("date_clause") or "")
    if rules.date_clause_needs_clarification(clause):
        date_item = rules.date_clarify()
    else:
        date_item = rules.date_unavailable()
    compound["date"] = date_item
    logger.info("日期子任务未发起有效调用 binding=%s status=%s",
                state.get("binding_id"), date_item.get("status"))
    return {"compound": compound, "route": "compound_help"}


def compound_date_failure(state: dict, error_category: str) -> dict:
    """复合日期子任务被拒 / 失败:记服务端分项结果并转帮助子任务(不结束整轮)。

    参数说明:
        state: ``TurnState``(读 ``compound``)。
        error_category: 网关 / 执行器错误类别短码(``ambiguous_date`` 走澄清文案)。

    返回参数:
        增量字典:写回 ``compound["date"]`` 的服务端分项,``route="compound_help"``。

    使用示例:
        ``return {**compound_date_failure(state, checked.error_category),
        "tool_run": summary}``(见 ``generation.gate_tool``)
    """
    compound = dict(state.get("compound") or {})
    if error_category == agent_tools.ERR_AMBIGUOUS_DATE:
        date_item = rules.date_clarify()
    else:
        date_item = rules.date_unavailable()
    compound["date"] = date_item
    logger.info("日期子任务未产出结果 binding=%s reason=%s",
                state.get("binding_id"), error_category or "-")
    return {"compound": compound, "route": "compound_help"}


def compound_help(state: dict, *, knowledge_module=None) -> dict:
    """帮助子任务:有证据且预算允许时用独立消息数组调模型(不带工具),否则转汇合。

    参数说明:
        state: ``TurnState``(读 ``compound`` / ``retrieval`` / ``context`` / ``budget``)。
        knowledge_module: 知识领域模块(默认 ``bot.knowledge``)。

    返回参数:
        增量字典:``messages`` / ``tool_defs=[]`` / ``compound_phase="help"`` 且
        ``route="call_model"``;无证据或预算不足时写回帮助项并 ``route="merge"``。

    使用示例:
        ``compound_help(state, knowledge_module=knowledge)``
    """
    if knowledge_module is None:
        from ... import knowledge as knowledge_module
    compound = dict(state.get("compound") or {})
    help_item = dict(compound.get("help") or {})
    budget = state.get("budget")
    if help_item.get("status") != "pending":
        return {"route": "merge"}
    if budget is None or not budget.can_call_model():
        logger.info("复合帮助子任务无可用预算 binding=%s", state.get("binding_id"))
        help_item.update({"status": "budget",
                          "bubbles": [knowledge_module.fallback_reply("")], "sources": []})
        compound["help"] = help_item
        return {"compound": compound, "route": "merge"}
    binding = fresh_binding(state.get("binding_id"))
    if binding is None or binding.status != "active":
        return {"status": STALE, "skip_reason": "unbound", "route": "end"}
    turn = BotTurn.objects.filter(pk=state.get("turn_id")).first()
    if turn is None:
        return {"status": STALE, "skip_reason": "memory_changed", "route": "end"}
    retrieval = state.get("retrieval")
    evidence = (retrieval is not None
                and getattr(retrieval, "kind", "") == knowledge_module.KIND_EVIDENCE)
    context = state.get("context") or {}
    messages, stats = prompts.build_help_subtask_messages(
        binding, str(compound.get("help_clause") or ""),
        card=context.get("card"), memories=context.get("memories"),
        summaries=context.get("summaries"),
        knowledge=retrieval.prompt_payload() if evidence else None)
    if not revision_matches(turn):
        logger.info("帮助子任务拼装期间记忆版本变化 binding=%s", state.get("binding_id"))
        return {"route": "reload"}
    return {"messages": messages, "tool_defs": [], "scenario": "",
            "tools_closed": True, "compound_phase": "help", "stats": stats,
            "route": "call_model"}


def compound_merge(state: dict, *, knowledge_module=None) -> dict:
    """确定性汇合:帮助项引用校验 + 日期项服务端渲染,按原问题顺序拼接。

    参数说明:
        state: ``TurnState``(读 ``compound`` / ``retrieval`` / ``raw`` / ``budget``)。
        knowledge_module: 知识领域模块(默认 ``bot.knowledge``)。

    返回参数:
        增量字典:``bubbles`` / ``mood`` / ``meta_hit=False`` / ``sources`` /
        ``knowledge_version`` / ``stats``;``route`` 为 ``output_filter`` 或 ``reload``
        (帮助证据失效且预算允许重查时)。

    使用示例:
        ``compound_merge(state, knowledge_module=knowledge)``

    备注信息:
        帮助项只有引用校验通过才采信;模型自报成功不算数。日期项只读服务端保存的工具
        结果渲染。帮助自曝命中不再发起第三次请求,该项换固定安全句并保留日期项。
    """
    if knowledge_module is None:
        from ... import knowledge as knowledge_module
    compound = dict(state.get("compound") or {})
    help_item = dict(compound.get("help") or {})
    date_item = dict(compound.get("date") or {})
    retrieval = state.get("retrieval")
    evidence = (retrieval is not None
                and getattr(retrieval, "kind", "") == knowledge_module.KIND_EVIDENCE)
    budget = state.get("budget")
    mood = None
    help_bubbles = list(help_item.get("bubbles") or [])
    help_sources = list(help_item.get("sources") or [])
    help_status = str(help_item.get("status") or "no_evidence")
    if help_status == "pending":
        if not evidence:
            help_bubbles, help_sources, help_status = (
                [knowledge_module.fallback_reply("")], [], "no_evidence")
        elif not knowledge_module.evidence_still_valid(retrieval):
            if budget is not None and budget.can_call_model():
                logger.info("复合帮助证据失效,重新检索 binding=%s", state.get("binding_id"))
                return {"route": "reload"}
            help_bubbles = [knowledge_module.fallback_reply("stale")]
            help_sources = []
            help_status = "stale"
        else:
            raw = "" if state.get("route") == "gate_tool" else str(state.get("raw") or "")
            valid = knowledge_module.valid_sources(retrieval, prompts.parse_source_ids(raw))
            bubbles, help_mood, help_meta = finalize_knowledge_reply(
                raw, retrieval, knowledge_module)
            if valid and not knowledge_module.contains_url(raw):
                help_bubbles = bubbles
                help_sources = [item.citation for item in valid]
                help_status = "supported"
                mood = help_mood
            else:
                help_bubbles = bubbles
                help_sources = []
                help_status = "no_citation"
            if help_meta:
                # 复合路径不发起第三次请求:帮助项换固定安全句,日期项保留。
                help_bubbles = [safety.SAFE_FALLBACK]
                help_sources = []
                help_status = "meta_fallback"
                mood = None
    help_item.update({"status": help_status, "bubbles": help_bubbles,
                      "sources": help_sources})
    compound["help"] = help_item

    date_bubbles = list(date_item.get("bubbles") or [])
    if not date_bubbles:
        date_item = rules.date_unavailable()
        compound["date"] = date_item
        date_bubbles = list(date_item.get("bubbles") or [])
    compound["pending"] = []
    bubbles = rules.merge_bubbles(compound, help_bubbles, date_bubbles)
    supported = help_status == "supported" and evidence
    version = str(getattr(retrieval, "version_key", "") or "") if supported else ""
    stats = dict(state.get("stats") or {})
    stats["compound_route"] = str(compound.get("route") or "")
    stats["compound_help"] = help_status
    stats["compound_date"] = str(date_item.get("status") or "")
    return {"compound": compound, "bubbles": bubbles, "mood": mood, "meta_hit": False,
            "sources": help_sources, "knowledge_version": version,
            "retrieval": retrieval, "stats": stats, "route": "output_filter"}


__all__ = ["route_tasks", "compound_retrieve", "date_compose", "date_done",
           "compound_date_failure", "compound_help", "compound_merge",
           "route_after_compound_retrieve", "route_after_date_compose",
           "route_after_compound_help", "route_after_compound_merge"]


def route_after_compound_retrieve(state: dict) -> str:
    """compound_retrieve 之后的条件边:先日期子任务 / 帮助子任务 / 直接汇合。

    参数说明:
        state: ``TurnState``(读 ``route``)。

    返回参数:
        ``"date"`` / ``"help"`` / ``"merge"``。

    使用示例:
        ``g.add_conditional_edges("compound_retrieve", route_after_compound_retrieve, {...})``
    """
    return str(state.get("route") or "merge")


def route_after_date_compose(state: dict) -> str:
    """compound_date_compose 之后的条件边:调模型 / 重读上下文 / 终止。

    参数说明:
        state: ``TurnState``(读 ``route``)。

    返回参数:
        ``"call_model"`` / ``"reload"`` / ``"end"``。

    使用示例:
        ``g.add_conditional_edges("compound_date_compose", route_after_date_compose, {...})``
    """
    return str(state.get("route") or "call_model")


def route_after_compound_help(state: dict) -> str:
    """compound_help 之后的条件边:调帮助模型 / 重读上下文 / 终止 / 直接汇合。

    参数说明:
        state: ``TurnState``(读 ``route``)。

    返回参数:
        ``"call_model"`` / ``"reload"`` / ``"end"`` / ``"merge"``。

    使用示例:
        ``g.add_conditional_edges("compound_help", route_after_compound_help, {...})``
    """
    return str(state.get("route") or "merge")


def route_after_compound_merge(state: dict) -> str:
    """compound_merge 之后的条件边:进入原收尾流程或重读上下文重查帮助。

    参数说明:
        state: ``TurnState``(读 ``route``)。

    返回参数:
        ``"output_filter"`` 或 ``"reload"``。

    使用示例:
        ``g.add_conditional_edges("compound_merge", route_after_compound_merge, {...})``
    """
    return str(state.get("route") or "output_filter")
