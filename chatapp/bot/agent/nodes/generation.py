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

from ... import crypto, recovery
from ...failures import FailureCode, classify_exception
from ...mcp import authorization
from ...models import BotModelConfig, BotToolRun, BotTurn
from .. import prompts
from ..models import ModelUnavailable, OutboundGuardError, build_chat_model
from ..state import DEFERRED, FAILED, FINAL, STALE
from .. import tools as agent_tools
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
        ``{"prompt_tokens", "completion_tokens", "model", "usage_known"}``。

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
        "usage_known": bool(isinstance(usage, dict) and usage),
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
    if delta.get("usage_known") is False:
        usage_state["unknown_usage_calls"] = int(
            usage_state.get("unknown_usage_calls") or 0) + 1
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
    info = classify_exception(exc)
    return bool(info.transient)


def _failure(exc: BaseException) -> dict:
    """把模型调用异常映射成终态增量字典。

    参数说明:
        exc: 捕获到的异常。

    返回参数:
        含 ``status`` / ``error`` / ``route="end"`` 的增量字典。

    使用示例:
        ``return _failure(exc)``
    """
    info = classify_exception(exc, phase="model")
    payload = {
        "status": DEFERRED if info.transient and not info.stop else FAILED,
        "error": info.code,
        "failure_code": info.code,
        "failure_status": info.status_code,
        "failure_phase": info.phase,
        "retry_after": info.retry_after,
        "route": "end",
    }
    if payload["status"] == DEFERRED:
        logger.warning("模型暂不可用,进 deferred code=%s", info.code)
    else:
        logger.warning("模型永久失败 code=%s status=%s", info.code, info.status_code)
    return payload


def _lease_ok(state: dict) -> bool:
    """外呼前检查并续租;没有令牌的兼容/单测路径直接放行。"""
    token = state.get("claim_token")
    if not token:
        return True
    return recovery.renew_claim(int(state.get("turn_id")), str(token))


def _lost() -> dict:
    """失去租约/令牌后的统一终止增量。"""
    return {"status": STALE, "skip_reason": "lease_lost", "lost_ownership": True,
            "bubbles": [], "route": "end"}


def _has_tool_effects(state: dict) -> bool:
    """本轮是否已经发生工具请求或外呼(包括结果不明)。"""
    if any(state.get(key) for key in ("tool_run", "tool_history", "mcp_step", "tool_step")):
        return True
    turn_id = state.get("turn_id")
    return bool(turn_id and BotToolRun.objects.filter(turn_id=turn_id).exists())


def _tool_failure_code(state: dict) -> str:
    """工具已执行后模型失败时的固定兜底类别。"""
    if state.get("mcp_step"):
        return "mcp_summary"
    turn_id = state.get("turn_id")
    if turn_id and BotToolRun.objects.filter(
            turn_id=turn_id, executor_type="mcp").exists():
        return "mcp_summary"
    return "tool_summary"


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
        scenario: 本轮场景短码(``chat`` 或 ``evidence``)。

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
        return "这个查询现在用不了，稍后再试试吧。"
    if error_category.startswith("mcp_"):
        return "这次没能查到可靠的信息，稍后再试试吧。"
    return agent_tools.FALLBACK_NOT_COMPUTED


def _record_rejection(turn, step: int, *, tool_name: str, error_category: str,
                      tool_version: str = "unknown",
                      definition_tokens: int = 0) -> dict:
    """认领步骤并记为拒绝(不执行任何工具)。

    参数说明:
        turn: ``BotTurn``。
        step: 本次请求的步骤号。
        tool_name: 模型提出的工具名(截断保存,不存参数)。
        error_category: 拒绝类别短码。
        tool_version: 已知工具版本;未登记 / 协议错误时写 ``unknown``。
        definition_tokens: 本轮工具定义估算 token 数。

    返回参数:
        写进 ``TurnState["tool_run"]`` 的摘要字典。

    使用示例:
        ``summary = _record_rejection(turn, step, tool_name="date_diff",
        error_category="invalid_format")``
    """
    claimed, _state = agent_tools.claim_step(
        turn, step=step, tool_name=tool_name, tool_version=tool_version,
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
    registry = agent_tools.ToolRegistry.snapshot()
    if (not state.get("tool_exchange") and budget is not None
            and budget.model_calls + 1 < budget.max_model_calls
            and _tools_allowed(budget, config, scenario)):
        tool_defs = list(registry.visible_tools(scenario))
    guidance = [spec.guidance for spec in
                (registry.get_tool(getattr(tool, "name", "")) for tool in tool_defs)
                if spec is not None and spec.guidance]
    messages, stats = prompts.build_messages(
        binding, turn.user_text, card=context.get("card"),
        memories=context.get("memories"), summaries=context.get("summaries"),
        knowledge=knowledge_payload, tools=bool(tool_defs), tool_guidance=guidance)
    tool_exchange = list(state.get("tool_exchange") or [])
    if tool_exchange:
        messages = [*messages, *tool_exchange]
        for key in ("tool_definition_tokens", "tool_result_tokens"):
            stats[key] = (state.get("stats") or {}).get(key, 0)
    if not revision_matches(turn):
        logger.info("拼装期间记忆版本变化,重读上下文 binding=%s", binding.pk)
        return {"route": "reload"}
    return {"messages": messages, "stats": stats, "scenario": scenario,
            "tool_defs": tool_defs, "tool_registry": registry, "route": "call_model"}


def _mcp_current(state: dict) -> bool:
    """后续每次模型调用和工具执行前复核原远程步骤的权限。"""
    step = state.get("mcp_step")
    if not step:
        return True
    run = BotToolRun.objects.filter(turn_id=state["turn_id"], step=step,
                                    executor_type="mcp", status=BotToolRun.Status.SUCCEEDED).first()
    if run is None:
        return False
    try:
        authorization.ensure_server_current(run)
    except agent_tools.ToolError:
        return False
    return True


def _revoked() -> dict:
    """撤权后终止整个轮次，禁止复用已有文本。"""
    return {"status": STALE, "skip_reason": "mcp_revoked", "bubbles": [], "route": "end"}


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
    turn_id = state.get("turn_id")
    if turn_id:
        history_len = len(state.get("tool_history") or [])
        if BotToolRun.objects.filter(turn_id=turn_id).count() > history_len:
            logger.warning("发现本图之外的工具执行记录,禁止重新生成 turn=%s", turn_id)
            return {"status": FINAL, "bubbles": [_tool_failure_bubble(_tool_failure_code(state))],
                    "degraded": True, "degraded_code": FailureCode.TOOL_OUTCOME_UNKNOWN.value,
                    "failure_code": FailureCode.TOOL_OUTCOME_UNKNOWN.value,
                    "failure_phase": "model", "model_calls": budget.model_calls,
                    "route": "end"}
    retry_used = bool(state.get("model_retry_used"))
    typed = bool(state.get("typed"))
    while True:
        if not budget.take_model_call():
            if state.get("tool_run") is not None:
                # 工具已跑过但没额度组织答复:回固定提示,不编造、不把结果当气泡
                logger.info("工具已执行但模型额度用尽 binding=%s", state.get("binding_id"))
                return {"status": FINAL, "bubbles": [agent_tools.FALLBACK_NOT_COMPUTED],
                        "model_calls": budget.model_calls, "route": "end"}
            return {"status": STALE, "skip_reason": "memory_changed", "bubbles": [],
                    "model_calls": budget.model_calls, "route": "end"}
        if not _mcp_current(state):
            return _revoked()
        if not _lease_ok(state):
            return {**_lost(), "model_calls": budget.model_calls, "typed": typed}
        if not typed:
            if on_model_start is not None:
                on_model_start()
            typed = True
        config = _config_for(state)
        tool_defs = list(state.get("tool_defs") or [])
        if not budget.can_call_model():
            tool_defs = []
        stats = dict(state.get("stats") or {})
        if tool_defs:
            stats["tool_definition_tokens"] = (stats.get("tool_definition_tokens", 0)
                                               + agent_tools.definition_tokens(tool_defs))
        started = time.monotonic()
        try:
            chat = model if model is not None else build_chat_model(config, budget)
            if tool_defs and hasattr(chat, "bind_tools"):
                chat = chat.bind_tools(tool_defs, parallel_tool_calls=False)
            response = chat.invoke(list(state.get("messages") or []))
            break
        except Exception as exc:  # noqa: BLE001  模型异常统一归一成有限枚举
            info = classify_exception(exc, phase="model")
            if _has_tool_effects(state):
                return {
                    "status": FINAL,
                    "bubbles": [_tool_failure_bubble(_tool_failure_code(state))],
                    "degraded": True,
                    "degraded_code": FailureCode.TOOL_OUTCOME_UNKNOWN.value,
                    "failure_code": FailureCode.TOOL_OUTCOME_UNKNOWN.value,
                    "failure_status": info.status_code,
                    "failure_phase": "model",
                    "model_calls": budget.model_calls,
                    "typed": typed,
                    "model_retry_used": retry_used,
                    "route": "end",
                }
            if info.retry_once and not retry_used and budget.can_call_model():
                retry_used = True
                logger.warning("模型瞬时故障,同轮立即重试一次 code=%s", info.code)
                continue
            return {
                "status": DEFERRED if info.transient and not info.stop else FAILED,
                "error": info.code,
                "failure_code": info.code,
                "failure_status": info.status_code,
                "failure_phase": info.phase,
                "retry_after": info.retry_after,
                "model_calls": budget.model_calls,
                "typed": typed,
                "model_retry_used": retry_used,
                "route": "end",
            }
    usage = _accumulate(dict(state.get("usage") or {}), _usage_delta(response, config))
    usage["latency_ms"] = int((time.monotonic() - started) * 1000)
    turn = BotTurn.objects.filter(pk=turn_id).first()
    if turn is not None and not revision_matches(turn):
        logger.info("记忆版本在生成中变化,丢弃候选输出 binding=%s", state.get("binding_id"))
        if budget.can_call_model():
            return {"usage": usage, "model_calls": budget.model_calls, "typed": typed,
                    "model_retry_used": retry_used, "route": "reload"}
        return {"status": STALE, "skip_reason": "memory_changed", "bubbles": [],
                "usage": usage, "model_calls": budget.model_calls, "typed": typed,
                "model_retry_used": retry_used, "route": "end"}
    if not _mcp_current(state):
        return {**_revoked(), "usage": usage, "model_calls": budget.model_calls,
                "model_retry_used": retry_used}
    tool_calls = list(getattr(response, "tool_calls", None) or [])
    # LangChain 将参数解析失败的调用单列。混合返回同样属于多调用，整批拒绝。
    tool_calls.extend(getattr(response, "invalid_tool_calls", None) or [])
    delta = {"usage": usage, "model_calls": budget.model_calls, "typed": typed,
             "model_retry_used": retry_used, "tool_defs": tool_defs, "stats": stats}
    if tool_calls:
        return {**delta, "tool_calls_raw": tool_calls, "route": "gate_tool"}
    return {**delta, "raw": _content_text(response), "route": "finalize"}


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
    if not _lease_ok(state):
        return {**_lost(), "regenerated": True}
    if not _mcp_current(state):
        return {"regenerated": True, "raw": "", "route": "finalize"}
    if budget is None or not budget.take_model_call():
        return {"regenerated": True, "route": "finalize"}
    config = _config_for(state)
    chat = model
    if chat is None:
        try:
            chat = build_chat_model(config, budget)
        except Exception:  # noqa: BLE001  配置问题按「仍命中」处理
            return {"regenerated": True, "route": "finalize"}
    note = str(state.get("regenerate_note") or REGENERATE_NUDGE)
    messages = [*list(state.get("messages") or []),
                SystemMessage(content=note)]
    try:
        tool_defs = list(state.get("tool_defs") or [])
        if tool_defs and hasattr(chat, "bind_tools") and budget.can_call_model():
            chat = chat.bind_tools(tool_defs, parallel_tool_calls=False)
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
    history = state.get("tool_history") or []
    step = len(history) + 1
    definition_tokens = agent_tools.definition_tokens(state.get("tool_defs") or [])
    calls, protocol_error = agent_tools.parse_tool_calls(raw_calls)
    if protocol_error:
        first_name = "unknown"
        if raw_calls and isinstance(raw_calls[0], dict):
            first_name = str(raw_calls[0].get("name") or "unknown")
        summary = _record_rejection(turn, step, tool_name=first_name, error_category=agent_tools.ERR_PROTOCOL,
                                    definition_tokens=definition_tokens)
        metrics.BOT_TOOL.labels(tool="unknown", result="protocol_error").inc()
        logger.warning("工具协议错误 binding=%s turn=%s reason=%s",
                       state.get("binding_id"), state.get("turn_id"), protocol_error)
        return {"tool_run": summary, "status": FINAL,
                "bubbles": [agent_tools.FALLBACK_NOT_COMPUTED], "route": "fixed"}
    if not state.get("tool_defs") or not state["budget"].can_call_model():
        first = raw_calls[0] if raw_calls and isinstance(raw_calls[0], dict) else {}
        summary = _record_rejection(turn, step, tool_name=str(first.get("name") or "unknown"),
                                    error_category=agent_tools.ERR_TOOLS_UNAVAILABLE)
        metrics.BOT_TOOL.labels(tool="unknown", result="rejected").inc()
        logger.info("工具未向模型提供,忽略调用 binding=%s turn=%s",
                    state.get("binding_id"), state.get("turn_id"))
        return {"tool_run": summary, "status": FINAL,
                "bubbles": [agent_tools.FALLBACK_NOT_COMPUTED], "route": "fixed"}
    call = calls[0]
    registry = state.get("tool_registry") or agent_tools.ToolRegistry.snapshot()
    spec = registry.get_tool(call.name)
    label = spec.name if spec is not None else "unknown"
    user_text = str(getattr(turn, "user_text", "") or "")
    checked = agent_tools.validate(call.name, call.arguments, user_text=user_text,
                                   scenario=str(state.get("scenario") or ""), spec=spec)
    if checked.ok and call.name not in {tool.name for tool in state["tool_defs"]}:
        checked = agent_tools.GatewayResult(False, agent_tools.ERR_TOOLS_UNAVAILABLE)
    if checked.ok and any(call.call_id == prior_id or (call.name == name and checked.arguments == args)
                          for prior_id, name, args in history):
        checked = agent_tools.GatewayResult(False, "duplicate")
    if checked.ok and spec.executor_type == "mcp":
        from ...models import BotMcpServer

        current = BotMcpServer.objects.filter(key=spec.server_key).first()
        if (spec.server is None or current is None or spec.server.pk != current.pk
                or not authorization.approved(current)):
            checked = agent_tools.GatewayResult(False, authorization.DENIED)
    if not checked.ok:
        summary = _record_rejection(
            turn, step, tool_name=call.name, error_category=checked.error_category,
            tool_version=(spec.version if spec is not None else "unknown"),
            definition_tokens=definition_tokens)
        metrics.BOT_TOOL.labels(tool=label, result="rejected").inc()
        bubble = _tool_failure_bubble(checked.error_category)
        return {"tool_run": summary, "status": FINAL, "bubbles": [bubble], "route": "fixed"}
    return {"tool_step": {"call": call, "spec": checked.spec,
                          "arguments": dict(checked.arguments),
                          "raw_arguments": dict(call.arguments)}, "route": "run_tool"}


def run_tool(state: dict) -> dict:
    """工具执行节点:原子认领 → 执行(含超时)→ 落 ``BotToolRun`` → 回填 ``ToolMessage``。

    参数说明:
        state: ``TurnState``(读 ``tool_step`` / ``budget`` / ``messages`` / ``stats``)。

    返回参数:
        成功时回填本步 ``ToolMessage``，保留历史并返回模型决定下一步。
        后续执行失败可在关闭工具后总结已有结果，其余失败和重复投递回固定兜底、``status="final"``、``route="fixed"``。

    使用示例:
        ``run_tool(state)``(由 LangGraph 的 run_tool 节点调用)
    """
    tool_step = state.get("tool_step") or {}
    call = tool_step.get("call")
    spec = tool_step.get("spec")
    arguments = dict(tool_step.get("arguments") or {})
    raw_arguments = dict(tool_step.get("raw_arguments") or arguments)
    if call is None or spec is None:
        return {"status": FINAL, "bubbles": [agent_tools.FALLBACK_NOT_COMPUTED],
                "route": "fixed"}
    if not _lease_ok(state):
        return _lost()
    turn = BotTurn.objects.filter(pk=state.get("turn_id")).first()
    history = state.get("tool_history") or []
    step = len(history) + 1
    definition_tokens = agent_tools.definition_tokens(state.get("tool_defs") or [])
    if not _mcp_current(state):
        return _revoked()
    queued = time.monotonic()
    claimed, existing = agent_tools.claim_step(
        turn, step=step, tool_name=call.name, tool_version=spec.version,
        definition_tokens=definition_tokens)
    if claimed is None:
        logger.warning("工具步骤已被认领,不再执行 turn=%s step=%s state=%s",
                       state.get("turn_id"), step, existing)
        metrics.BOT_TOOL.labels(tool=spec.name, result="duplicate").inc()
        summary = {"name": str(call.name)[:64], "status": "duplicate",
                   "error_category": "duplicate"}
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
    if not _lease_ok(state):
        return _lost()
    result = agent_tools.execute(spec, arguments, timeout_seconds=timeout, run=claimed)
    date_results = list(state.get("date_results") or [])
    date_failures = list(state.get("date_failures") or [])
    if spec.name == "date_diff":
        if result.ok and isinstance(result.value, dict):
            date_results.append({
                "start": str(result.value.get("start") or ""),
                "end": str(result.value.get("end") or ""),
                "days": int(result.value.get("days") or 0),
                "query_start": str(raw_arguments.get("start") or ""),
                "query_end": str(raw_arguments.get("end") or ""),
            })
        else:
            date_failures.append(str(result.error_category or "failed"))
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
        category = result.error_category
        if spec.executor_type == "mcp" and not category.startswith("mcp_"):
            category = "mcp_unavailable"
        if history and budget.can_call_model() and category != authorization.DENIED:
            # 已有成功结果时只给模型固定失败说明，关闭工具，避免它重试或泄漏异常。
            exchange = prompts.tool_result_messages(call.call_id, call.name, call.arguments,
                                                    {"unavailable": True})
            return {"tool_run": summary, "tool_defs": [], "route": "call_model",
                    "tool_history": [*history, (call.call_id, call.name, arguments)],
                    "messages": [*state["messages"], *exchange],
                    "tool_exchange": [*state["tool_exchange"], *exchange],
                    "date_results": date_results, "date_failures": date_failures}
        return {"tool_run": summary, "status": FINAL,
                "bubbles": [_tool_failure_bubble(category)], "route": "fixed",
                "date_results": date_results, "date_failures": date_failures}
    agent_tools.finish_step(claimed, status=BotToolRun.Status.SUCCEEDED,
                            latency_ms=result.latency_ms, queue_ms=queue_ms,
                            result_tokens=result.result_tokens)
    metrics.BOT_TOOL.labels(tool=spec.name, result="ok").inc()
    metrics.BOT_TOOL_SECONDS.labels(tool=spec.name, result="ok").observe(
        result.latency_ms / 1000.0)
    metrics.BOT_TOOL_QUEUE_SECONDS.labels(tool=spec.name).observe(queue_ms / 1000.0)
    stats = dict(state.get("stats") or {})
    stats["tool_result_tokens"] = stats.get("tool_result_tokens", 0) + int(result.result_tokens or 0)
    summary = {"name": spec.name, "version": spec.version,
               "status": str(BotToolRun.Status.SUCCEEDED), "error_category": "",
               "latency_ms": result.latency_ms}
    if spec.executor_type == "mcp":
        summary.update(executor_type="mcp", fallback_type=claimed.fallback_type,
                       cache_hit=claimed.cache_hit)
        if claimed.fallback_type == "stale_cache":
            bubble = spec.render_cached(result.value, claimed.cached_at)
            return {"tool_run": summary, "mcp_step": step, "status": FINAL,
                    "bubbles": [bubble], "route": "fixed",
                    "date_results": date_results, "date_failures": date_failures}
    mcp_step = step if spec.executor_type == "mcp" else state.get("mcp_step", 0)
    # 远程授权只消费一次，后续仍可使用本地纯函数。
    registry = state.get("tool_registry") or agent_tools.ToolRegistry.snapshot()
    definitions = []
    for tool in state["tool_defs"]:
        if mcp_step:
            tool_spec = registry.get_tool(tool.name)
            if tool_spec is None or tool_spec.executor_type != "local":
                continue
        definitions.append(tool)
    if spec.executor_type == "mcp":
        exchange = prompts.tool_result_messages(
            call.call_id, call.name, call.arguments, result.value,
            content=prompts.mcp_result_text(result.value),
            status="error" if result.value.get("isError") else "success")
    else:
        exchange = prompts.tool_result_messages(call.call_id, call.name, call.arguments, result.value)
    return {
        "messages": [*list(state.get("messages") or []), *exchange],
        "tool_exchange": [*state.get("tool_exchange", []), *exchange],
        "tool_history": [*history, (call.call_id, call.name, arguments)],
        "mcp_step": mcp_step,
        "tool_defs": definitions,
        "stats": stats,
        "tool_run": summary,
        "date_results": date_results,
        "date_failures": date_failures,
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
    """工具结果回填后继续生成，失败走固定回复，撤权则终止。

    参数说明:
        state: ``TurnState``。

    返回参数:
        ``"call_model"``、``"fixed"`` 或 ``"end"``。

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
    """根据模型响应决定下一步。

    参数说明:
        state: ``TurnState``。

    返回参数:
        返回 ``reload``、``end``、``gate_tool`` 或 ``finalize``。

    使用示例:
        ``g.add_conditional_edges("call_model", route_after_call_model, {...})``
    """
    return str(state.get("route") or "finalize")
