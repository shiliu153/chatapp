"""生成节点:compose(拼消息)→ call_model(调 ChatOpenAI)→ regenerate(自曝纠偏)。

设计要点:
    1. ``compose`` 只做拼装与版本复查;``call_model`` 申请模型额度、调用并累计用量;
       ``regenerate`` 带一句纠偏约束再问一次(仍受单轮模型调用额度约束);
    2. 模型异常映射:网络 / 超时 / 5xx → ``deferred``(等探针恢复合并补发),
       密钥不可用 / 其余意外 → ``failed``;记忆版本在生成中变化 → 丢弃候选输出,
       预算允许时按新权限 ``reload`` 重读重生成,否则 ``stale``;
    3. 模型调用不重试(``max_retries=0``):重试预算由 ``TurnBudget`` 统一管。
"""

import logging
import time

from django.conf import settings
from langchain_core.messages import SystemMessage

from config import metrics

from ... import crypto
from ...mcp import authorization
from ...models import BotModelConfig, BotToolRun, BotTurn
from .. import prompts
from ..models import ModelUnavailable, OutboundGuardError, build_chat_model
from ..state import DEFERRED, FAILED, FINAL, STALE
from .. import compound as compound_rules
from .. import tools as agent_tools
from . import compound as compound_nodes
from .context import fresh_binding, revision_matches

logger = logging.getLogger(__name__)

#: 输出自曝时的纠偏约束(旧 tasks._regenerate 同文)
REGENERATE_NUDGE = ("刚才那句话里提到了不该提的东西。现在只以当事人的口吻重说一句口语化的回应,"
                    "不要提任何技术词、不要解释、不要道歉。")


def _content_text(response) -> str:
    """把模型响应对象的内容取成字符串。

    参数说明:
        response: LangChain 的 ``AIMessage``(或纯字符串,测试用)。

    返回参数:
        正文字符串。

    使用示例:
        ``raw = _content_text(response)``
    """
    if isinstance(response, str):
        return response
    content = getattr(response, "content", "")
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                parts.append(str(item.get("text") or ""))
            else:
                parts.append(str(item))
        return "".join(parts)
    return str(content or "")


def _usage_delta(response, config=None) -> dict:
    """从一次模型响应里取用量(输入 / 输出 token 与模型名)。

    参数说明:
        response: LangChain 的 ``AIMessage``。
        config: ``BotModelConfig``(模型名兜底)。

    返回参数:
        ``{"prompt_tokens", "completion_tokens", "model"}``。

    使用示例:
        ``delta = _usage_delta(response, config)``
    """
    usage = getattr(response, "usage_metadata", None) or {}
    meta = getattr(response, "response_metadata", None) or {}
    model_name = str(meta.get("model_name") or meta.get("model") or "")
    if not model_name and config is not None:
        model_name = str(getattr(config, "chat_model", "") or "")
    return {
        "prompt_tokens": int(usage.get("input_tokens") or 0),
        "completion_tokens": int(usage.get("output_tokens") or 0),
        "model": model_name,
    }


def _accumulate(usage_state: dict, delta: dict) -> dict:
    """把一次调用的用量累加进本轮累计用量。

    参数说明:
        usage_state: 本轮累计用量字典。
        delta: ``_usage_delta`` 的返回值。

    返回参数:
        更新后的累计用量字典(原地更新并返回)。

    使用示例:
        ``usage = _accumulate(usage, _usage_delta(response, config))``
    """
    usage_state["prompt_tokens"] = int(usage_state.get("prompt_tokens") or 0) + int(
        delta.get("prompt_tokens") or 0)
    usage_state["completion_tokens"] = int(usage_state.get("completion_tokens") or 0) + int(
        delta.get("completion_tokens") or 0)
    if delta.get("model"):
        usage_state["model"] = str(delta["model"])
    return usage_state


def _is_deferred_error(exc: BaseException) -> bool:
    """判断一个模型调用异常是否属于「暂时不可用 → deferred」。

    参数说明:
        exc: 捕获到的异常。

    返回参数:
        True 表示网络 / 超时 / 服务端 / 限流 / 出站被拒(可等待恢复);False 表示配置类错误。

    使用示例:
        ``if _is_deferred_error(exc): return {... "status": DEFERRED}``
    """
    if isinstance(exc, (OutboundGuardError, ModelUnavailable, TimeoutError, OSError)):
        return True
    try:
        import httpx
        from openai import APIError as OpenAIAPIError

        if isinstance(exc, (httpx.HTTPError, OpenAIAPIError)):
            return True
    except Exception:  # noqa: BLE001  openai 导入失败不影响分类
        return False
    return False


def _failure(exc: BaseException) -> dict:
    """把模型调用异常映射成终态增量字典。

    参数说明:
        exc: 捕获到的异常。

    返回参数:
        含 ``status`` / ``error`` / ``route="end"`` 的增量字典。

    使用示例:
        ``return _failure(exc)``
    """
    if isinstance(exc, crypto.BotSecretError):
        logger.error("模型密钥不可用")
        return {"status": FAILED, "error": str(exc)[:200], "route": "end"}
    if _is_deferred_error(exc):
        logger.warning("模型不可用,进 deferred:%s", type(exc).__name__)
        return {"status": DEFERRED, "error": f"{type(exc).__name__}: {exc}"[:200],
                "route": "end"}
    logger.warning("模型调用异常:%s", type(exc).__name__)
    return {"status": FAILED, "error": f"{type(exc).__name__}: {exc}"[:200], "route": "end"}


def _config_for(state: dict):
    """取本轮使用的 ``BotModelConfig``(优先用 state 里的对象,其次按 id 查库)。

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


def _tools_allowed(budget, config, scenario: str) -> bool:
    """工具是否可用:增强开关 ∧ 模型已验证原生工具能力 ∧ 场景允许。

    参数说明:
        budget: ``TurnBudget``(``enhanced`` 是全局开关 ∧ 绑定灰度)。
        config: ``BotModelConfig``(``tools_verified`` 来自 ``manage.py bot_tools verify``)。
        scenario: 本轮场景短码(``chat`` 或空串)。

    返回参数:
        True 表示本轮可以向模型提供工具定义。

    使用示例:
        ``if _tools_allowed(budget, config, scenario): ...``
    """
    if budget is None or not getattr(budget, "enhanced", False) or not scenario:
        return False
    if config is None or not bool(getattr(config, "tools_verified", False)):
        return False
    return bool(agent_tools.visible_tools(scenario))


def _tool_failure_bubble(error_category: str) -> str:
    """把工具失败类别映射成固定兜底文案(不暴露参数与内部错误)。

    参数说明:
        error_category: 网关 / 执行器的错误类别。

    返回参数:
        一条用户可见的固定气泡。

    使用示例:
        ``bubble = _tool_failure_bubble(step["error_category"])``
    """
    if error_category == agent_tools.ERR_AMBIGUOUS_DATE:
        return agent_tools.FALLBACK_AMBIGUOUS
    if error_category == "mcp_rate":
        return "刚才查询得有点频繁，稍等一下再试吧。"
    if error_category == authorization.DENIED:
        return "这次没有查询权限，我没有使用外部查询结果。"
    if error_category.startswith("mcp_"):
        return "这次没能查到可靠的信息，稍后再试试吧。"
    return agent_tools.FALLBACK_NOT_COMPUTED


def _record_rejection(turn, *, tool_name: str, error_category: str,
                      tool_version: str = "unknown",
                      definition_tokens: int = 0) -> dict:
    """认领步骤并记为拒绝(不执行任何工具)。

    参数说明:
        turn: ``BotTurn``。
        tool_name: 模型提出的工具名(截断保存,不存参数)。
        error_category: 拒绝类别短码。
        tool_version: 已知工具版本;未登记 / 协议错误时写 ``unknown``。
        definition_tokens: 本轮工具定义估算 token 数。

    返回参数:
        写进 ``TurnState["tool_run"]`` 的摘要字典。

    使用示例:
        ``summary = _record_rejection(turn, tool_name="date_diff",
        error_category="invalid_format")``
    """
    claimed, _state = agent_tools.claim_step(
        turn, step=1, tool_name=tool_name, tool_version=tool_version,
        definition_tokens=definition_tokens)
    if claimed is not None:
        spec = agent_tools.get_tool(tool_name)
        if spec and spec.executor_type == "mcp":
            claimed.executor_type = spec.executor_type
            claimed.server_key = spec.server_key
            claimed.fallback_type = "fixed"
        agent_tools.finish_step(claimed, status=BotToolRun.Status.REJECTED,
                                error_category=error_category)
    return {"name": str(tool_name or "unknown")[:64],
            "status": str(BotToolRun.Status.REJECTED),
            "error_category": error_category}


def compose(state: dict, *, knowledge_module=None) -> dict:
    """拼装本轮发往模型的消息数组(含版本复查)。

    参数说明:
        state: ``TurnState``。
        knowledge_module: 知识领域模块(判断检索结果是否为 ``evidence``;默认 ``bot.knowledge``)。

    返回参数:
        增量字典:``messages`` / ``stats`` / ``route``(``call_model`` 或 ``reload``)。

    使用示例:
        ``compose(state, knowledge_module=knowledge)``
    """
    if knowledge_module is None:
        from ... import knowledge as knowledge_module
    binding = fresh_binding(state.get("binding_id"))
    if binding is None or binding.status != "active":
        return {"status": STALE, "skip_reason": "unbound", "route": "end"}
    turn = BotTurn.objects.filter(pk=state.get("turn_id")).first()
    if turn is None:
        return {"status": STALE, "skip_reason": "memory_changed", "route": "end"}
    context = state.get("context") or {}
    retrieval = state.get("retrieval")
    evidence = (retrieval is not None
                and getattr(retrieval, "kind", "") == knowledge_module.KIND_EVIDENCE)
    knowledge_payload = retrieval.prompt_payload() if evidence else None
    scenario = agent_tools.scenario_for(retrieval, knowledge_module)
    budget = state.get("budget")
    config = _config_for(state)
    tool_defs = []
    snapshots = {}
    if (not state.get("tools_closed") and not state.get("tool_exchange")
            and _tools_allowed(budget, config, scenario)):
        tool_defs = list(agent_tools.visible_tools(scenario))
        # 远程工具及授权请求是否可见只由场景与工具登记项决定。
        if agent_tools.visible_specs(scenario, executor_type="mcp"):
            snapshots = authorization.offered(turn, scenario)
            if not snapshots and turn.mcp_capable:
                from ...mcp.consent import pause
                if pause(turn, scenario):
                    return {"status": BotTurn.Status.CONSENT, "route": "end"}
            tool_defs.extend(agent_tools.get_tool(name).tool for name in snapshots)
    guidance = [spec.guidance for spec in
                (agent_tools.get_tool(getattr(tool, "name", "")) for tool in tool_defs)
                if spec is not None and spec.guidance]
    messages, stats = prompts.build_messages(
        binding, turn.user_text, card=context.get("card"),
        memories=context.get("memories"), summaries=context.get("summaries"),
        knowledge=knowledge_payload, tools=bool(tool_defs), tool_guidance=guidance)
    if tool_defs:
        stats["tool_definition_tokens"] = agent_tools.definition_tokens(tool_defs)
    tool_exchange = list(state.get("tool_exchange") or [])
    if tool_exchange:
        messages = [*messages, *tool_exchange]
    if not revision_matches(turn):
        logger.info("拼装期间记忆版本变化,重读上下文 binding=%s", binding.pk)
        return {"route": "reload"}
    return {"messages": messages, "stats": stats, "scenario": scenario,
            "tool_defs": tool_defs, "mcp_grants": snapshots, "route": "call_model"}


def call_model(state: dict, *, model=None, on_model_start=None) -> dict:
    """申请模型额度并调用 ``ChatOpenAI``(或注入的假模型)。

    参数说明:
        state: ``TurnState``(读 ``messages`` / ``budget`` / ``turn_id``)。
        on_model_start: 首次生成前发送输入状态的回调。
        model: 可注入的模型对象(测试用);为空时 ``build_chat_model(config, budget)``。

    返回参数:
        增量字典:成功时 ``raw`` / ``usage`` / ``route="finalize"``;额度耗尽 → ``stale``;
        记忆版本变化 → ``route="reload"``;异常 → ``deferred`` / ``failed`` + ``route="end"``。

    使用示例:
        ``call_model(state, model=fake_model)``
    """
    budget = state.get("budget")
    if budget is None:
        return {"status": STALE, "skip_reason": "memory_changed", "route": "end"}
    summarizing_mcp = (state.get("tool_run") or {}).get("executor_type") == "mcp"
    if not budget.take_model_call():
        if state.get("tool_run") is not None:
            # 工具已跑过但没额度组织答复:回固定提示,不编造、不把结果当气泡
            logger.info("工具已执行但模型额度用尽 binding=%s", state.get("binding_id"))
            return {"status": FINAL, "bubbles": [agent_tools.FALLBACK_NOT_COMPUTED],
                    "model_calls": budget.model_calls, "route": "end"}
        return {"status": STALE, "skip_reason": "memory_changed", "bubbles": [],
                "model_calls": budget.model_calls, "route": "end"}
    typed = bool(state.get("typed"))
    if not typed:
        # 「正在输入」在调模型之前亮起(整轮只打一次):危机 / 破甲 / 模型不可用都不走这里
        if on_model_start is not None:
            on_model_start()
        typed = True
    config = _config_for(state)
    chat = model
    if chat is None:
        try:
            chat = build_chat_model(config, budget)
        except Exception as exc:  # noqa: BLE001  密钥解不开 / 配置缺失
            return {**_failure(exc), "typed": typed}
    tool_defs = list(state.get("tool_defs") or [])
    if tool_defs and hasattr(chat, "bind_tools"):
        try:
            chat = chat.bind_tools(tool_defs)
        except Exception as exc:  # noqa: BLE001  工具定义绑定失败按模型异常处理
            return {**_failure(exc), "typed": typed}
    started = time.monotonic()
    if summarizing_mcp:
        run = BotToolRun.objects.filter(turn_id=state["turn_id"], step=1).first()
        try:
            if not run:
                raise agent_tools.ToolError(authorization.DENIED)
            authorization.ensure_current(run)
        except agent_tools.ToolError:
            return {"status": STALE, "skip_reason": "mcp_revoked", "bubbles": [], "route": "end"}
    try:
        response = chat.invoke(list(state.get("messages") or []))
    except Exception as exc:  # noqa: BLE001  模型异常一律映射成终态
        if summarizing_mcp:
            # 已经执行过外呼的轮次不能进入 deferred 合并补发和再次生成。
            return {"status": FINAL, "bubbles": [_tool_failure_bubble("mcp_summary")],
                    "model_calls": budget.model_calls, "route": "end"}
        return {**_failure(exc), "typed": typed}
    usage = _accumulate(dict(state.get("usage") or {}), _usage_delta(response, config))
    usage["latency_ms"] = int((time.monotonic() - started) * 1000)
    turn = BotTurn.objects.filter(pk=state.get("turn_id")).first()
    if turn is not None and not revision_matches(turn):
        logger.info("记忆版本在生成中变化,丢弃候选输出 binding=%s", state.get("binding_id"))
        if budget.can_call_model():
            return {"usage": usage, "model_calls": budget.model_calls, "typed": typed,
                    "route": "reload"}
        return {"status": STALE, "skip_reason": "memory_changed", "bubbles": [],
                "usage": usage, "model_calls": budget.model_calls, "typed": typed,
                "route": "end"}
    tool_calls = list(getattr(response, "tool_calls", None) or [])
    # LangChain 将参数解析失败的调用单列。混合返回同样属于多调用，整批拒绝。
    tool_calls.extend(getattr(response, "invalid_tool_calls", None) or [])
    if tool_calls:
        if summarizing_mcp:
            return {"status": FINAL, "bubbles": [_tool_failure_bubble("mcp_summary")],
                    "usage": usage, "model_calls": budget.model_calls, "route": "end"}
        return {"tool_calls_raw": tool_calls, "usage": usage,
                "model_calls": budget.model_calls, "typed": typed, "route": "gate_tool"}
    return {"raw": _content_text(response), "usage": usage, "model_calls": budget.model_calls,
            "typed": typed, "route": "finalize"}


def regenerate(state: dict, *, model=None) -> dict:
    """带一句纠偏约束再问一次模型(输出自曝时用,最多一次)。

    参数说明:
        state: ``TurnState``(读 ``messages`` / ``raw`` / ``budget``)。
        model: 可注入的模型对象(测试用)。

    返回参数:
        增量字典:``raw``(新候选文本;失败保留旧值)与 ``regenerated=True``。

    使用示例:
        ``regenerate(state, model=fake_model)``

    备注信息:
        第二次仍自曝时由 ``output_filter`` 换固定安全句;重生成也要申请模型额度。
    """
    budget = state.get("budget")
    usage = dict(state.get("usage") or {})
    raw = str(state.get("raw") or "")
    if budget is None or not budget.take_model_call():
        return {"regenerated": True, "route": "finalize"}
    config = _config_for(state)
    chat = model
    if chat is None:
        try:
            chat = build_chat_model(config, budget)
        except Exception:  # noqa: BLE001  配置问题按「仍命中」处理
            return {"regenerated": True, "route": "finalize"}
    messages = [*list(state.get("messages") or []),
                SystemMessage(content=REGENERATE_NUDGE)]
    try:
        response = chat.invoke(messages)
    except Exception as exc:  # noqa: BLE001  重生成失败 → 仍按命中走安全句
        logger.warning("重生成失败,改用安全句:%s", type(exc).__name__)
        return {"regenerated": True, "route": "finalize"}
    usage = _accumulate(usage, _usage_delta(response, config))
    return {"raw": _content_text(response), "regenerated": True, "usage": usage,
            "model_calls": budget.model_calls, "route": "finalize"}


def gate_tool(state: dict) -> dict:
    """工具网关节点:协议解析 → 是否向模型提供过工具 → 独立校验。

    参数说明:
        state: ``TurnState``(读 ``tool_calls_raw`` / ``tool_defs`` / ``scenario`` / ``turn_id``)。

    返回参数:
        通过时 ``tool_step`` 含 ``call`` / ``spec`` / ``arguments`` 且 ``route="run_tool"``;
        拒绝 / 协议错误时写 ``tool_run``、``status="final"``、固定兜底 ``bubbles`` 且
        ``route="fixed"``(执行次数为 0)。

    使用示例:
        ``gate_tool(state)``(由 LangGraph 的 gate_tool 节点调用)
    """
    turn = BotTurn.objects.filter(pk=state.get("turn_id")).first()
    raw_calls = list(state.get("tool_calls_raw") or [])
    definition_tokens = int((state.get("stats") or {}).get("tool_definition_tokens") or 0)
    compound_date = str(state.get("compound_phase") or "") == "date"
    calls, protocol_error = agent_tools.parse_tool_calls(raw_calls)
    if protocol_error:
        first_name = "unknown"
        if raw_calls and isinstance(raw_calls[0], dict):
            first_name = str(raw_calls[0].get("name") or "unknown")
        summary = _record_rejection(turn, tool_name=first_name, error_category=agent_tools.ERR_PROTOCOL,
                                    definition_tokens=definition_tokens)
        metrics.BOT_TOOL.labels(tool="unknown", result="protocol_error").inc()
        logger.warning("工具协议错误 binding=%s turn=%s reason=%s",
                       state.get("binding_id"), state.get("turn_id"), protocol_error)
        if compound_date:
            return {**compound_nodes.compound_date_failure(state, agent_tools.ERR_PROTOCOL),
                    "tool_run": summary}
        return {"tool_run": summary, "status": FINAL,
                "bubbles": [agent_tools.FALLBACK_NOT_COMPUTED], "route": "fixed"}
    if not state.get("tool_defs"):
        first = raw_calls[0] if raw_calls and isinstance(raw_calls[0], dict) else {}
        summary = _record_rejection(turn, tool_name=str(first.get("name") or "unknown"),
                                    error_category=agent_tools.ERR_TOOLS_UNAVAILABLE)
        metrics.BOT_TOOL.labels(tool="unknown", result="rejected").inc()
        logger.info("工具未向模型提供,忽略调用 binding=%s turn=%s",
                    state.get("binding_id"), state.get("turn_id"))
        if compound_date:
            return {**compound_nodes.compound_date_failure(
                state, agent_tools.ERR_TOOLS_UNAVAILABLE), "tool_run": summary}
        return {"tool_run": summary, "status": FINAL,
                "bubbles": [agent_tools.FALLBACK_NOT_COMPUTED], "route": "fixed"}
    call = calls[0]
    spec = agent_tools.get_tool(call.name)
    label = spec.name if spec is not None else "unknown"
    user_text = str(getattr(turn, "user_text", "") or "")
    clause_text = ""
    if compound_date:
        clause_text = str((state.get("compound") or {}).get("date_clause") or "")
    checked = agent_tools.validate(call.name, call.arguments, user_text=user_text,
                                   scenario=str(state.get("scenario") or ""),
                                   clause_text=clause_text or None)
    if checked.ok and call.name not in {tool.name for tool in state["tool_defs"]}:
        checked = agent_tools.GatewayResult(False, agent_tools.ERR_TOOLS_UNAVAILABLE)
    if checked.ok and spec.executor_type == "mcp":
        try:
            authorization.verify(turn, spec, (state.get("mcp_grants") or {}).get(call.name),
                                 checked.arguments)
        except agent_tools.ToolError as exc:
            checked = agent_tools.GatewayResult(False, exc.category)
    if not checked.ok:
        summary = _record_rejection(
            turn, tool_name=call.name, error_category=checked.error_category,
            tool_version=(spec.version if spec is not None else "unknown"),
            definition_tokens=definition_tokens)
        metrics.BOT_TOOL.labels(tool=label, result="rejected").inc()
        if compound_date:
            return {**compound_nodes.compound_date_failure(state, checked.error_category),
                    "tool_run": summary}
        bubble = _tool_failure_bubble(checked.error_category)
        if spec and spec.executor_type == "mcp" and checked.error_category != authorization.DENIED:
            bubble = "这次没有查询。请说清要查的地区和完整日期，并确认查询权限。"
        return {"tool_run": summary, "status": FINAL, "bubbles": [bubble], "route": "fixed"}
    return {"tool_step": {"call": call, "spec": checked.spec,
                          "arguments": dict(checked.arguments)}, "route": "run_tool"}


def run_tool(state: dict) -> dict:
    """工具执行节点:原子认领 → 执行(含超时)→ 落 ``BotToolRun`` → 回填 ``ToolMessage``。

    参数说明:
        state: ``TurnState``(读 ``tool_step`` / ``budget`` / ``messages`` / ``stats``)。

    返回参数:
        成功时把工具结果按原调用 id 以 ``ToolMessage`` 回填到 ``messages``,关闭工具
        (``tool_defs=[]``、``tools_closed=True``)并 ``route="call_model"``;
        失败 / 超时 / 重复投递时回固定兜底、``status="final"``、``route="fixed"``。

    使用示例:
        ``run_tool(state)``(由 LangGraph 的 run_tool 节点调用)
    """
    tool_step = state.get("tool_step") or {}
    call = tool_step.get("call")
    spec = tool_step.get("spec")
    arguments = dict(tool_step.get("arguments") or {})
    if call is None or spec is None:
        return {"status": FINAL, "bubbles": [agent_tools.FALLBACK_NOT_COMPUTED],
                "route": "fixed"}
    turn = BotTurn.objects.filter(pk=state.get("turn_id")).first()
    definition_tokens = int((state.get("stats") or {}).get("tool_definition_tokens") or 0)
    queued = time.monotonic()
    claimed, existing = agent_tools.claim_step(
        turn, step=1, tool_name=call.name, tool_version=spec.version,
        definition_tokens=definition_tokens)
    if claimed is None:
        logger.warning("工具步骤已被认领,不再执行 turn=%s step=1 state=%s",
                       state.get("turn_id"), existing)
        metrics.BOT_TOOL.labels(tool=spec.name, result="duplicate").inc()
        summary = {"name": str(call.name)[:64], "status": "duplicate",
                   "error_category": "duplicate"}
        if str(state.get("compound_phase") or "") == "date":
            return {**compound_nodes.compound_date_failure(state, ""), "tool_run": summary}
        return {"tool_run": summary, "status": FINAL,
                "bubbles": [agent_tools.FALLBACK_NOT_COMPUTED], "route": "fixed"}
    budget = state.get("budget")
    timeout = float(getattr(settings, "BOT_TOOL_TIMEOUT_SECONDS", 5))
    if spec.timeout_seconds:
        timeout = min(timeout, float(spec.timeout_seconds))
    remaining = budget.remaining() if budget is not None else None
    queue_seconds = max(0.0, time.monotonic() - queued)
    queue_ms = int(queue_seconds * 1000)
    timeout -= queue_seconds
    if remaining is not None:
        timeout = min(timeout, remaining)
    claimed.executor_type = spec.executor_type
    claimed.server_key = spec.server_key
    result = agent_tools.execute(spec, arguments, timeout_seconds=timeout, run=claimed,
                                 snapshot=(state.get("mcp_grants") or {}).get(spec.name))
    if not result.ok:
        status = BotToolRun.Status.TIMEOUT if result.timeout else BotToolRun.Status.FAILED
        label_result = "timeout" if result.timeout else "failed"
        if spec.executor_type == "mcp":
            claimed.fallback_type = "fixed"
            if result.error_category == authorization.DENIED:
                status, label_result = BotToolRun.Status.REJECTED, "rejected"
        agent_tools.finish_step(claimed, status=status, error_category=result.error_category,
                                latency_ms=result.latency_ms, queue_ms=queue_ms,
                                result_tokens=result.result_tokens)
        metrics.BOT_TOOL.labels(tool=spec.name, result=label_result).inc()
        metrics.BOT_TOOL_SECONDS.labels(tool=spec.name, result=label_result).observe(
            result.latency_ms / 1000.0)
        summary = {"name": spec.name, "version": spec.version,
                   "status": str(status), "error_category": result.error_category,
                   "latency_ms": result.latency_ms}
        if str(state.get("compound_phase") or "") == "date":
            return {**compound_nodes.compound_date_failure(state, result.error_category),
                    "tool_run": summary}
        category = result.error_category
        if spec.executor_type == "mcp" and not category.startswith("mcp_"):
            category = "mcp_unavailable"
        return {"tool_run": summary, "status": FINAL,
                "bubbles": [_tool_failure_bubble(category)], "route": "fixed"}
    agent_tools.finish_step(claimed, status=BotToolRun.Status.SUCCEEDED,
                            latency_ms=result.latency_ms, queue_ms=queue_ms,
                            result_tokens=result.result_tokens)
    metrics.BOT_TOOL.labels(tool=spec.name, result="ok").inc()
    metrics.BOT_TOOL_SECONDS.labels(tool=spec.name, result="ok").observe(
        result.latency_ms / 1000.0)
    metrics.BOT_TOOL_QUEUE_SECONDS.labels(tool=spec.name).observe(queue_ms / 1000.0)
    stats = dict(state.get("stats") or {})
    stats["tool_result_tokens"] = int(result.result_tokens or 0)
    summary = {"name": spec.name, "version": spec.version,
               "status": str(BotToolRun.Status.SUCCEEDED), "error_category": "",
               "latency_ms": result.latency_ms}
    if spec.executor_type == "mcp":
        summary.update(executor_type="mcp", fallback_type=claimed.fallback_type,
                       cache_hit=claimed.cache_hit)
        if claimed.fallback_type == "stale_cache":
            bubble = spec.render_cached(result.value, claimed.cached_at)
            return {"tool_run": summary, "status": FINAL, "bubbles": [bubble], "route": "fixed"}
    if str(state.get("compound_phase") or "") == "date":
        # 复合日期子任务:工具成功即转汇合准备,跳过原图第二次日期生成(不回填 ToolMessage)。
        compound = dict(state.get("compound") or {})
        compound["date"] = compound_rules.date_ok_from_tool(arguments, result.value)
        return {"compound": compound, "tools_closed": True, "tool_defs": [],
                "stats": stats, "tool_run": summary, "route": "compound_help"}
    exchange = prompts.tool_result_messages(call.call_id, call.name, call.arguments,
                                            result.value)
    return {
        "messages": [*list(state.get("messages") or []), *exchange],
        "tool_exchange": exchange,
        "tools_closed": True,
        "tool_defs": [],
        "stats": stats,
        "tool_run": summary,
        "route": "call_model",
    }


def route_after_gate_tool(state: dict) -> str:
    """gate_tool 之后的条件边:``run_tool`` 或 ``fixed_reply``。

    参数说明:
        state: ``TurnState``。

    返回参数:
        ``"run_tool"`` 或 ``"fixed"``。

    使用示例:
        ``g.add_conditional_edges("gate_tool", route_after_gate_tool, {...})``
    """
    return str(state.get("route") or "fixed")


def route_after_run_tool(state: dict) -> str:
    """run_tool 之后的条件边:``call_model``(结果已回填)或 ``fixed_reply``。

    参数说明:
        state: ``TurnState``。

    返回参数:
        ``"call_model"`` 或 ``"fixed"``。

    使用示例:
        ``g.add_conditional_edges("run_tool", route_after_run_tool, {...})``
    """
    return str(state.get("route") or "fixed")


def route_after_compose(state: dict) -> str:
    """compose 之后的条件边:``reload`` 回 load_context,否则去 ``call_model``。

    参数说明:
        state: ``TurnState``。

    返回参数:
        ``"reload"`` / ``"call_model"`` / ``"end"``。

    使用示例:
        ``g.add_conditional_edges("compose", route_after_compose, {...})``
    """
    return str(state.get("route") or "call_model")


def route_after_call_model(state: dict) -> str:
    """call_model 之后的条件边:``reload`` / ``end`` / ``finalize`` / 复合子任务出口。

    参数说明:
        state: ``TurnState``。

    返回参数:
        目标节点名;复合日期子任务返回文本 → ``compound_date_done``,复合帮助子任务
        返回文本 → ``compound_merge``(帮助阶段模型硬给工具调用也直接去汇合丢弃正文)。

    使用示例:
        ``g.add_conditional_edges("call_model", route_after_call_model, {...})``
    """
    route = str(state.get("route") or "finalize")
    phase = str(state.get("compound_phase") or "")
    if phase == "date" and route == "finalize":
        return "compound_date_done"
    if phase == "help" and route in ("finalize", "gate_tool"):
        return "compound_merge"
    return route
