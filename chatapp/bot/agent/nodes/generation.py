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

from langchain_core.messages import SystemMessage

from ... import crypto
from ...models import BotModelConfig, BotTurn
from .. import prompts
from ..models import ModelUnavailable, OutboundGuardError, build_chat_model
from ..state import DEFERRED, FAILED, FINAL, STALE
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
    tool_defs = list(state.get("tool_defs") or [])
    messages, stats = prompts.build_messages(
        binding, turn.user_text, card=context.get("card"),
        memories=context.get("memories"), summaries=context.get("summaries"),
        knowledge=knowledge_payload, tools=bool(tool_defs))
    tool_exchange = list(state.get("tool_exchange") or [])
    if tool_exchange:
        messages = [*messages, *tool_exchange]
    if not revision_matches(turn):
        logger.info("拼装期间记忆版本变化,重读上下文 binding=%s", binding.pk)
        return {"route": "reload"}
    scenario = ("chat" if retrieval is None
                or getattr(retrieval, "kind", "") == knowledge_module.KIND_CHAT else "")
    return {"messages": messages, "stats": stats, "scenario": scenario,
            "route": "call_model"}


def call_model(state: dict, *, model=None) -> dict:
    """申请模型额度并调用 ``ChatOpenAI``(或注入的假模型)。

    参数说明:
        state: ``TurnState``(读 ``messages`` / ``budget`` / ``turn_id``)。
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
    if not budget.take_model_call():
        return {"status": STALE, "skip_reason": "memory_changed", "bubbles": [],
                "model_calls": budget.model_calls, "route": "end"}
    config = _config_for(state)
    chat = model
    if chat is None:
        try:
            chat = build_chat_model(config, budget)
        except Exception as exc:  # noqa: BLE001  密钥解不开 / 配置缺失
            return _failure(exc)
    started = time.monotonic()
    try:
        response = chat.invoke(list(state.get("messages") or []))
    except Exception as exc:  # noqa: BLE001  模型异常一律映射成终态
        return _failure(exc)
    usage = _accumulate(dict(state.get("usage") or {}), _usage_delta(response, config))
    usage["latency_ms"] = int((time.monotonic() - started) * 1000)
    turn = BotTurn.objects.filter(pk=state.get("turn_id")).first()
    if turn is not None and not revision_matches(turn):
        logger.info("记忆版本在生成中变化,丢弃候选输出 binding=%s", state.get("binding_id"))
        if budget.can_call_model():
            return {"usage": usage, "model_calls": budget.model_calls, "route": "reload"}
        return {"status": STALE, "skip_reason": "memory_changed", "bubbles": [],
                "usage": usage, "model_calls": budget.model_calls, "route": "end"}
    return {"raw": _content_text(response), "usage": usage, "model_calls": budget.model_calls,
            "route": "finalize"}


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
    """call_model 之后的条件边:``reload`` / ``end`` / ``finalize``。

    参数说明:
        state: ``TurnState``。

    返回参数:
        目标节点名。

    使用示例:
        ``g.add_conditional_edges("call_model", route_after_call_model, {...})``
    """
    return str(state.get("route") or "finalize")
