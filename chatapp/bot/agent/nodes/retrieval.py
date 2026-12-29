"""检索节点:长期记忆(memory)与帮助知识(knowledge)的向量 / 领域函数调用。

设计要点:
    1. 两个检索都**不调模型**:记忆与知识各自走注入的 ``memory_fn`` / ``retriever``
       (Task 7/8 接真实实现;测试注入假实现);
    2. 异常一律降级:记忆检索失败 → 空上下文;知识检索失败 → 按无证据处理;
    3. 知识检索与增强灰度解耦:命中产品词的帮助问题无论绑定是否开增强都检索;
       ``no_evidence`` 不调模型,直接回固定提示(``route="fixed"``)并标降级。
"""

import logging

from django.conf import settings

from config import metrics

from .context import fresh_binding
from ... import preferences, recovery
from ...models import BotTurn

logger = logging.getLogger(__name__)


def retrieve_memory(state: dict, *, memory_fn=None) -> dict:
    """取画像、置顶与相关记忆(注入的 ``memory_fn``;失败降级为空上下文)。

    参数说明:
        state: ``TurnState``(读 ``binding_id`` / ``turn_id`` / ``context``)。
        memory_fn: ``memory.retrieve`` 形状的可调用对象;为空时用 ``bot.memory.retrieve``。

    返回参数:
        增量字典:``context`` 补上 ``card`` / ``memories``,``memory_hits`` 为记忆正文列表。

    使用示例:
        ``retrieve_memory(state, memory_fn=memory.retrieve)``
    """
    if memory_fn is None:
        from ... import memory as memory_module

        memory_fn = memory_module.retrieve
    token = state.get("claim_token")
    if token and not recovery.renew_claim(int(state.get("turn_id")), str(token)):
        return {"status": "stale", "skip_reason": "lease_lost",
                "lost_ownership": True, "bubbles": [], "route": "end"}
    binding = fresh_binding(state.get("binding_id"))
    if binding is None:
        return {"status": "stale", "skip_reason": "unbound", "route": "end"}
    turn = BotTurn.objects.filter(pk=state.get("turn_id")).first()
    query = str(getattr(turn, "user_text", "") or "")
    context = dict(state.get("context") or {})
    topics = ()
    try:
        result = memory_fn(binding, query)
        card = getattr(result, "card", None)
        memories = list(getattr(result, "memories", None) or [])
        topics = getattr(result, "scoped_topics", ())
    except Exception:  # noqa: BLE001  记忆故障不能把正常聊天打挂
        logger.warning("记忆检索失败,按空上下文继续 binding=%s", binding.pk, exc_info=True)
        card, memories = None, []
        metrics.BOT_MEMORY.labels(op="degraded").inc()
    # 向量检索失败时摘要仍在，不能让摘要绕过受益人检查。
    context["summaries"] = preferences.filter_background(query, context.get("summaries") or [], topics)
    context["card"] = card
    context["memories"] = memories
    return {"context": context, "memory_hits": memories}


def _no_evidence(knowledge_module, reason: str):
    """构造一个 ``no_evidence`` 的检索结果(异常降级用)。

    参数说明:
        knowledge_module: 知识模块(提供 ``Retrieval`` 与 ``KIND_NO_EVIDENCE``)。
        reason: 原因短码(如 ``error``)。

    返回参数:
        检索结果对象(``kind=no_evidence``)。

    使用示例:
        ``retrieval = _no_evidence(knowledge_module, "error")``
    """
    return knowledge_module.Retrieval(kind=knowledge_module.KIND_NO_EVIDENCE, reason=reason)


def retrieve_knowledge(state: dict, *, retriever=None, knowledge_module=None) -> dict:
    """查一次帮助知识库;``no_evidence`` 时回固定提示并终止(不调模型)。

    参数说明:
        state: ``TurnState``(读 ``turn_id`` / ``retrieval``)。
        retriever: ``retrieve(text) -> Retrieval`` 的可调用对象;为空用
            ``knowledge_module.retrieve``。
        knowledge_module: 知识领域模块(默认 ``bot.knowledge``)。

    返回参数:
        增量字典:``retrieval`` 与 ``route``(``fixed`` 表示无证据回固定提示,``continue``
        表示继续拼装);``no_evidence`` 时同时给出 ``bubbles`` / ``status="final"``
        与 ``degraded`` / ``degraded_code="knowledge_no_evidence"``。

    使用示例:
        ``retrieve_knowledge(state, retriever=knowledge.retrieve,
        knowledge_module=knowledge)``
    """
    if knowledge_module is None:
        from ... import knowledge as knowledge_module
    if retriever is None:
        retriever = knowledge_module.retrieve
    token = state.get("claim_token")
    if token and not recovery.renew_claim(int(state.get("turn_id")), str(token)):
        return {"status": "stale", "skip_reason": "lease_lost",
                "lost_ownership": True, "bubbles": [], "route": "end"}
    turn = BotTurn.objects.filter(pk=state.get("turn_id")).first()
    text = str(getattr(turn, "user_text", "") or "")
    try:
        retrieval = retriever(text)
    except Exception:  # noqa: BLE001  检索故障不能把正常聊天打挂
        logger.warning("知识检索失败,按无证据处理 binding=%s", state.get("binding_id"),
                       exc_info=True)
        retrieval = _no_evidence(knowledge_module, "error")
    if retrieval is not None:
        metrics.BOT_KNOWLEDGE.labels(result=retrieval.kind).inc()
        metrics.BOT_KNOWLEDGE_SECONDS.observe(
            max(0.0, float(getattr(retrieval, "elapsed_ms", 0) or 0) / 1000.0))
    if retrieval is not None and retrieval.kind == knowledge_module.KIND_NO_EVIDENCE:
        logger.info("知识检索无证据 binding=%s reason=%s", state.get("binding_id"),
                    retrieval.reason)
        return {
            "retrieval": retrieval,
            "status": "final",
            "bubbles": [knowledge_module.fallback_reply(retrieval.reason)],
            "knowledge_version": str(getattr(retrieval, "version_key", "") or ""),
            "degraded": True,
            "degraded_code": "knowledge_no_evidence",
            "failure_phase": "knowledge",
            "route": "fixed",
        }
    return {"retrieval": retrieval,
            "knowledge_version": str(getattr(retrieval, "version_key", "") or ""),
            "route": "continue"}


def route_after_retrieve_memory(state: dict) -> str:
    """retrieve_memory 之后的条件边，绑定已关闭时终止。

    参数说明:
        state: ``TurnState``。

    返回参数:
        返回 ``"end"`` 或 ``"continue"``，继续时检索帮助知识。

    使用示例:
        ``g.add_conditional_edges("retrieve_memory", route_after_retrieve_memory, {...})``
    """
    if state.get("status") in ("stale", "failed", "deferred"):
        return "end"
    return "continue"


def route_after_retrieve_knowledge(state: dict) -> str:
    """retrieve_knowledge 之后的条件边:无证据走 ``fixed``,否则 ``continue``。

    参数说明:
        state: ``TurnState``。

    返回参数:
        ``"fixed"`` 或 ``"continue"``。

    使用示例:
        ``g.add_conditional_edges("retrieve_knowledge", route_after_retrieve_knowledge, {...})``
    """
    return str(state.get("route") or "continue")


def retrieval_seconds(state: dict) -> float:
    """取本轮检索耗时(秒),给指标 / 日志用。

    参数说明:
        state: ``TurnState``。

    返回参数:
        检索耗时(秒);没有检索结果时为 0.0。

    使用示例:
        ``retrieval_seconds(state)``
    """
    retrieval = state.get("retrieval")
    return max(0.0, float(getattr(retrieval, "elapsed_ms", 0) or 0) / 1000.0) if retrieval else 0.0


#: 供外部判断当前配置下的检索超时(秒)
def retrieval_timeout_seconds() -> float:
    """取知识检索的耗时上限(秒)。

    返回参数:
        ``BOT_KNOWLEDGE_RETRIEVAL_MS`` / 1000。

    使用示例:
        ``timeout = retrieval_timeout_seconds()``
    """
    return float(getattr(settings, "BOT_KNOWLEDGE_RETRIEVAL_MS", 3000)) / 1000.0
