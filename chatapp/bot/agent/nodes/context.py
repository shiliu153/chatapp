"""上下文节点(load_context):按绑定 / 轮次快照重读记忆版本、画像摘要与近轮来源。

设计要点:
    1. 每次进图与版本变化重读时都走这里:绑定已关闭 → ``stale``/``unbound``;
    2. 轮次的 ``memory_revision`` 快照落后于绑定当前值时,先把快照推进到最新值
       (只写这一列),之后的检索按新权限进行;
    3. 跨会话摘要受记忆开关与清空待办约束(与长期记忆同受一个开关控制)。
"""

import logging

from ... import memory, revisions
from ...models import BotBinding, BotSession, BotTurn

logger = logging.getLogger(__name__)


def fresh_binding(binding_id: int):
    """从库里重新读绑定(取最新的开关、状态与记忆版本)。

    参数说明:
        binding_id: ``BotBinding`` 主键。

    返回参数:
        ``BotBinding`` 实例;行不存在时返回 ``None``。

    使用示例:
        ``fresh = fresh_binding(binding.pk)``
    """
    return (BotBinding.objects.select_related("instance", "instance__persona")
            .filter(pk=int(binding_id)).first())


def revision_matches(turn) -> bool:
    """轮次的记忆版本快照是否仍等于绑定当前版本。

    参数说明:
        turn: ``BotTurn`` 实例(读 ``binding_id`` 与 ``memory_revision``)。

    返回参数:
        True 表示版本未变;绑定行已不存在或版本已变返回 False。

    使用示例:
        ``if not revision_matches(turn): ...``
    """
    return revisions.current(turn.binding_id) == int(getattr(turn, "memory_revision", 0) or 0)


def record_snapshot(turn, revision: int) -> None:
    """把轮次的记忆版本快照推进到最新值(只写这一列)。

    参数说明:
        turn: ``BotTurn`` 实例。
        revision: 新的版本号。

    返回参数:
        无返回值。

    使用示例:
        ``record_snapshot(turn, fresh.memory_revision)``
    """
    turn.memory_revision = int(revision or 0)
    turn.save(update_fields=["memory_revision"])


def recent_summaries(binding) -> list[str]:
    """取当前会话与上一条会话的摘要(最新在前);记忆关掉或有待清空时为空。

    参数说明:
        binding: ``BotBinding`` 实例。

    返回参数:
        摘要文本列表(最多两条);没有摘要、记忆关闭或清空待办未完成时为空列表。

    使用示例:
        ``summaries = recent_summaries(binding)``
    """
    if not memory.memory_enabled(binding) or revisions.pending_clear(binding.pk):
        return []
    rows = (BotSession.objects.filter(binding=binding).exclude(summary="")
            .order_by("-seq")[:2])
    return [str(row.summary).strip() for row in rows if str(row.summary).strip()]


def load_context(state: dict) -> dict:
    """载入本轮上下文元信息:绑定状态、记忆版本快照与跨会话摘要。

    参数说明:
        state: ``TurnState``(读 ``binding_id`` / ``turn_id``)。

    返回参数:
        增量字典:正常时 ``context`` 含 ``summaries`` / ``revision``,``route="continue"``;
        绑定已关闭时 ``status="stale"``、``skip_reason="unbound"``、``route="end"``。

    使用示例:
        ``load_context(state)``(由 LangGraph 的 load_context 节点调用)
    """
    binding = fresh_binding(state.get("binding_id"))
    if binding is None or binding.status != BotBinding.Status.ACTIVE:
        return {"status": "stale", "skip_reason": "unbound", "reason": "unbound",
                "bubbles": [], "route": "end"}
    turn = BotTurn.objects.filter(pk=state.get("turn_id")).first()
    snapshot = int(getattr(turn, "memory_revision", 0) or 0) if turn is not None else 0
    if turn is not None and int(binding.memory_revision or 0) != snapshot:
        snapshot = int(binding.memory_revision or 0)
        record_snapshot(turn, snapshot)
    context = dict(state.get("context") or {})
    context["summaries"] = recent_summaries(binding)
    context["revision"] = snapshot
    return {"context": context, "revision": snapshot, "route": "continue"}


def route_after_load_context(state: dict) -> str:
    """load_context 之后的条件边:绑定已关闭走 ``end``,否则 ``continue``。

    参数说明:
        state: ``TurnState``。

    返回参数:
        ``"end"`` 或 ``"continue"``。

    使用示例:
        ``g.add_conditional_edges("load_context", route_after_load_context, {...})``
    """
    if state.get("status") in ("stale", "failed", "deferred"):
        return "end"
    return "continue"
