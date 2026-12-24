"""收尾节点:finalize(解析 / 引用校验)→ output_filter(自曝过滤)→ commit_check(发送前复查)。

设计要点:
    1. 带帮助证据的轮次走 ``finalize_knowledge_reply``:校验 ``source_ids`` 后拼「依据《…》」;
       缺引用 / 伪造编号 / 出现网址 / 发布版本已变一律回固定提示;
    2. 自曝命中:预算允许时由 ``output_filter`` 路由到 ``regenerate`` 重生成一次;
       仍命中或没额度 → 固定安全句;
    3. ``commit_check`` 是发送前最后一道:绑定已关闭 → ``stale/unbound``;
       记忆版本变化 / 知识发布版本变化 → 预算允许 ``reload`` 重读重生成,否则 ``stale`` 或固定提示。
"""

import logging

from config import metrics

from ... import safety
from ...models import BotBinding
from .. import prompts
from .. import tools as agent_tools
from ..state import FINAL, STALE

logger = logging.getLogger(__name__)


def finalize_knowledge_reply(raw: str, retrieval, knowledge_module) -> tuple[list[str], int | None, bool]:
    """把模型原文收成可发送的气泡:校验 ``source_ids`` 后拼「依据《…》」。

    参数说明:
        raw: 模型返回的正文。
        retrieval: 本轮的 ``knowledge.Retrieval``(``kind=evidence``)。
        knowledge_module: 知识领域模块。

    返回参数:
        ``(气泡列表, mood, 是否命中自曝)``;缺引用 / 编号伪造 / 出现网址 /
        发布版本已变时返回固定提示气泡,不让无依据的原文发出去。

    使用示例:
        ``bubbles, mood, meta = finalize_knowledge_reply(text, retrieval, knowledge)``
    """
    bubbles, mood, meta_hit = prompts.parse_bubbles(raw)
    valid = knowledge_module.valid_sources(retrieval, prompts.parse_source_ids(raw))
    if not valid or knowledge_module.contains_url(str(raw or "")):
        metrics.BOT_KNOWLEDGE.labels(result="rejected").inc()
        return [knowledge_module.fallback_reply("no_citation")], None, False
    if not knowledge_module.evidence_still_valid(retrieval):
        return [knowledge_module.fallback_reply("stale")], None, False
    return knowledge_module.attach_citations(bubbles, valid), mood, meta_hit


def finalize(state: dict, *, knowledge_module=None) -> dict:
    """解析模型原文成气泡与 mood(带帮助证据时做引用校验)。

    参数说明:
        state: ``TurnState``(读 ``raw`` / ``retrieval`` / ``budget``)。
        knowledge_module: 知识领域模块(默认 ``bot.knowledge``)。

    返回参数:
        增量字典:``bubbles`` / ``mood`` / ``meta_hit`` / ``sources`` / ``route``
        (``output_filter`` 或 ``reload``)。

    使用示例:
        ``finalize(state, knowledge_module=knowledge)``
    """
    if knowledge_module is None:
        from ... import knowledge as knowledge_module
    raw = str(state.get("raw") or "")
    retrieval = state.get("retrieval")
    evidence = (retrieval is not None
                and getattr(retrieval, "kind", "") == knowledge_module.KIND_EVIDENCE)
    if evidence:
        if not knowledge_module.evidence_still_valid(retrieval):
            budget = state.get("budget")
            if budget is not None and budget.can_call_model():
                logger.info("知识版本在生成中变化,重新检索 binding=%s", state.get("binding_id"))
                return {"route": "reload"}
            return {"bubbles": [knowledge_module.fallback_reply("stale")], "mood": None,
                    "meta_hit": False, "sources": [], "route": "output_filter"}
        bubbles, mood, meta_hit = finalize_knowledge_reply(raw, retrieval, knowledge_module)
        sources = [item.citation for item in knowledge_module.valid_sources(
            retrieval, prompts.parse_source_ids(raw))]
        return {"bubbles": bubbles, "mood": mood, "meta_hit": meta_hit, "sources": sources,
                "route": "output_filter"}
    bubbles, mood, meta_hit = prompts.parse_bubbles(raw)
    if (state.get("tool_defs") or state.get("tool_exchange")) \
            and agent_tools.looks_like_tool_call_text(raw):
        # 模型把调用写进了正文(伪造调用):不执行,也不把参数当气泡发出去
        logger.info("模型正文出现工具调用形状,按固定兜底处理 binding=%s",
                    state.get("binding_id"))
        return {"bubbles": [agent_tools.FALLBACK_NOT_COMPUTED], "mood": None,
                "meta_hit": False, "sources": [], "route": "output_filter"}
    return {"bubbles": bubbles, "mood": mood, "meta_hit": meta_hit, "sources": [],
            "route": "output_filter"}


def output_filter(state: dict) -> dict:
    """输出过滤:自曝命中且还能再调一次模型 → ``regenerate``;否则换固定安全句。

    参数说明:
        state: ``TurnState``(读 ``bubbles`` / ``meta_hit`` / ``regenerated`` / ``budget``)。

    返回参数:
        增量字典:``bubbles`` 与 ``route``(``regenerate`` 或 ``commit_check``)。

    使用示例:
        ``output_filter(state)``
    """
    budget = state.get("budget")
    bubbles = list(state.get("bubbles") or [])
    meta_hit = bool(state.get("meta_hit"))
    if meta_hit and not state.get("regenerated") and budget is not None \
            and budget.can_call_model():
        metrics.BOT_JAILBREAK.labels(action="refuse").inc()
        logger.warning("输出命中自曝,重生成一次 binding=%s", state.get("binding_id"))
        return {"route": "regenerate"}
    if meta_hit or not bubbles:
        bubbles = [safety.SAFE_FALLBACK]
    return {"bubbles": bubbles, "route": "commit_check"}


def commit_check(state: dict, *, knowledge_module=None) -> dict:
    """发送前复查:绑定状态、记忆版本与知识发布版本。

    参数说明:
        state: ``TurnState``(读 ``binding_id`` / ``revision`` / ``knowledge_version``)。
        knowledge_module: 知识领域模块(默认 ``bot.knowledge``)。

    返回参数:
        增量字典:通过时 ``status="final"``、``route="end"``;否则 ``reload`` 或 ``stale``。

    使用示例:
        ``commit_check(state, knowledge_module=knowledge)``
    """
    if knowledge_module is None:
        from ... import knowledge as knowledge_module
    fresh = (BotBinding.objects.filter(pk=state.get("binding_id"))
             .values_list("status", "memory_revision").first())
    if fresh is None or fresh[0] != BotBinding.Status.ACTIVE:
        return {"status": STALE, "skip_reason": "unbound", "bubbles": [], "route": "end"}
    if int(fresh[1] or 0) != int(state.get("revision") or 0):
        budget = state.get("budget")
        if budget is not None and budget.can_call_model():
            return {"route": "reload"}
        return {"status": STALE, "skip_reason": "memory_changed", "bubbles": [],
                "route": "end"}
    snapshot = str(state.get("knowledge_version") or "").strip()
    if snapshot:
        # 全部撤回时当前指纹为空，同样意味着原有证据失效。
        current = knowledge_module.current_version_key()
        if current != snapshot:
            budget = state.get("budget")
            if budget is not None and budget.can_call_model():
                return {"route": "reload"}
            if state.get("compound_route"):
                # 复合路径:只丢弃失效帮助与引用,保留已渲染的日期项。
                from .. import compound as compound_rules

                bubbles, updated = compound_rules.stale_help_update(
                    dict(state.get("compound") or {}), knowledge_module)
                return {"compound": updated, "bubbles": bubbles, "status": FINAL,
                        "mood": None, "meta_hit": False, "knowledge_version": "",
                        "sources": [], "route": "end"}
            return {"bubbles": [knowledge_module.fallback_reply("stale")], "status": FINAL,
                    "mood": None, "meta_hit": False, "knowledge_version": "", "sources": [],
                    "route": "end"}
    return {"status": FINAL, "route": "end"}


def fixed_reply(state: dict) -> dict:
    """固定文案节点:安全前置 / 无证据等已给出 ``bubbles`` 或 ``guard_reply`` 时直接终态。

    参数说明:
        state: ``TurnState``。

    返回参数:
        增量字典:``bubbles`` 与 ``status="final"``。

    使用示例:
        ``fixed_reply(state)``(由 LangGraph 的 fixed_reply 节点调用)
    """
    bubbles = list(state.get("guard_reply") or state.get("bubbles") or [])
    if not bubbles:
        bubbles = [safety.SAFE_FALLBACK]
    return {"bubbles": bubbles, "status": FINAL, "route": "end"}


def route_after_finalize(state: dict) -> str:
    """finalize 之后的条件边:``reload`` 回 load_context,否则去 ``output_filter``。

    参数说明:
        state: ``TurnState``。

    返回参数:
        ``"reload"`` 或 ``"output_filter"``。

    使用示例:
        ``g.add_conditional_edges("finalize", route_after_finalize, {...})``
    """
    return str(state.get("route") or "output_filter")


def route_after_output_filter(state: dict) -> str:
    """output_filter 之后的条件边:``regenerate`` 或 ``commit_check``。

    参数说明:
        state: ``TurnState``。

    返回参数:
        ``"regenerate"`` 或 ``"commit_check"``。

    使用示例:
        ``g.add_conditional_edges("output_filter", route_after_output_filter, {...})``
    """
    return str(state.get("route") or "commit_check")


def route_after_commit_check(state: dict) -> str:
    """commit_check 之后的条件边:``reload`` 或 ``end``。

    参数说明:
        state: ``TurnState``。

    返回参数:
        ``"reload"`` 或 ``"end"``。

    使用示例:
        ``g.add_conditional_edges("commit_check", route_after_commit_check, {...})``
    """
    return str(state.get("route") or "end")
