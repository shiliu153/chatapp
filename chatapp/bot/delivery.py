"""逐气泡投递记录的创建、确认与发送前版本检查(P0 第二、三批)。

每个气泡只生成一次稳定投递 ID;重试复用同一条记录与同一个 ID。
"""

import logging
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from . import knowledge
from .models import (BotBinding, BotToolRegistryState, BotToolRun, BotTurn,
                     BotTurnDelivery)

logger = logging.getLogger(__name__)


def new_client_msg_id() -> str:
    """生成不携带用户信息的稳定投递 ID(随机 UUID + 短业务前缀)。"""
    return f"bot-{uuid.uuid4().hex}"


def deliveries(turn: BotTurn) -> list[BotTurnDelivery]:
    """按序号取出一轮的投递记录。

    参数说明:
        turn: 当前轮次。

    返回参数:
        按 ``ordinal`` 升序排列的投递记录。
    """
    return list(BotTurnDelivery.objects.filter(turn_id=turn.pk)
                .order_by("ordinal", "id"))


def ensure_deliveries(turn: BotTurn, bubbles: list[str], *,
                      binding: BotBinding | None = None) -> list[BotTurnDelivery]:
    """首次发送前一次性保存全部有序气泡;已有记录时原样返回,不重新拼接。

    参数说明:
        turn: 当前轮次。
        bubbles: 已经过滤、截断的有序气泡(延迟说明也在内)。
        binding: 当前绑定(保留参数;版本取自轮次快照)。

    返回参数:
        按序号排列的 ``BotTurnDelivery`` 列表。
    """
    existing = deliveries(turn)
    if existing:
        return existing
    texts = [str(item) for item in (bubbles or []) if str(item).strip()]
    if not texts:
        return []
    has_tools = BotToolRun.objects.filter(turn_id=turn.pk).exists()
    tool_revision = int(BotToolRegistryState.current_revision()) if has_tools else 0
    rows = [
        BotTurnDelivery(
            turn=turn, ordinal=index, client_msg_id=new_client_msg_id(),
            text=text, status=BotTurnDelivery.Status.PENDING,
            memory_revision=int(getattr(turn, "memory_revision", 0) or 0),
            knowledge_version=str(getattr(turn, "knowledge_version", "") or ""),
            tool_revision=tool_revision,
        )
        for index, text in enumerate(texts, start=1)
    ]
    try:
        with transaction.atomic():
            BotTurnDelivery.objects.bulk_create(rows)
    except IntegrityError:
        # 并发首次发送:唯一约束保证只有一份,读回已有记录。
        existing = deliveries(turn)
        if existing:
            return existing
        raise
    return deliveries(turn)


def append_deliveries(turn: BotTurn, bubbles: list[str], *,
                      binding: BotBinding | None = None) -> list[BotTurnDelivery]:
    """在既有已取消/已发记录之后追加新的待发送气泡(用于未发任何旧气泡时的固定降级文案)。

    参数说明:
        turn: 当前轮次。
        bubbles: 新的有序气泡。
        binding: 当前绑定(保留参数)。

    返回参数:
        追加后的全部投递记录。
    """
    existing = deliveries(turn)
    start = max((row.ordinal for row in existing), default=0) + 1
    texts = [str(item) for item in (bubbles or []) if str(item).strip()]
    if not texts:
        return existing
    has_tools = BotToolRun.objects.filter(turn_id=turn.pk).exists()
    tool_revision = int(BotToolRegistryState.current_revision()) if has_tools else 0
    rows = [
        BotTurnDelivery(
            turn=turn, ordinal=start + offset, client_msg_id=new_client_msg_id(),
            text=text, status=BotTurnDelivery.Status.PENDING,
            memory_revision=int(getattr(turn, "memory_revision", 0) or 0),
            knowledge_version=str(getattr(turn, "knowledge_version", "") or ""),
            tool_revision=tool_revision,
        )
        for offset, text in enumerate(texts)
    ]
    with transaction.atomic():
        BotTurnDelivery.objects.bulk_create(rows)
    return deliveries(turn)


def pending_rows(turn: BotTurn) -> list[BotTurnDelivery]:
    """仍需发送(待发送 / 上次失败)的气泡,按序号排列。

    参数说明:
        turn: 当前轮次。

    返回参数:
        待续投的投递记录列表。
    """
    return [row for row in deliveries(turn)
            if row.status in (BotTurnDelivery.Status.PENDING,
                              BotTurnDelivery.Status.FAILED)]


def confirmed_rows(turn: BotTurn) -> list[BotTurnDelivery]:
    """已经确认送达的气泡,按序号排列。

    参数说明:
        turn: 当前轮次。

    返回参数:
        已确认的投递记录列表。
    """
    return [row for row in deliveries(turn)
            if row.status == BotTurnDelivery.Status.SENT]


def confirmed_texts(turn: BotTurn) -> list[str]:
    """只返回已确认气泡正文(历史上下文与终态拼装用)。

    参数说明:
        turn: 当前轮次。

    返回参数:
        已确认气泡的正文列表。
    """
    return [str(row.text) for row in confirmed_rows(turn) if str(row.text).strip()]


def all_confirmed(turn: BotTurn) -> bool:
    """是否至少有一条气泡且全部已确认。

    参数说明:
        turn: 当前轮次。

    返回参数:
        True 表示所有投递记录均为已确认。
    """
    rows = deliveries(turn)
    return bool(rows) and all(
        row.status == BotTurnDelivery.Status.SENT for row in rows)


def mark_attempt(row: BotTurnDelivery) -> None:
    """一次实际 IM 调用前持久化尝试次数。

    参数说明:
        row: 本次要发的投递记录。

    返回参数:
        无返回值。
    """
    BotTurnDelivery.objects.filter(pk=row.pk).update(
        attempts=F("attempts") + 1, updated_at=timezone.now())
    row.attempts = int(row.attempts or 0) + 1


def mark_sent(row: BotTurnDelivery, im_msg_id: int | None, *,
              now=None) -> None:
    """确认一条气泡已送达;消息 ID 允许为空,不为了补 ID 重发。

    参数说明:
        row: 投递记录。
        im_msg_id: IM 返回的消息 ID;允许为空。
        now: 确认时刻;为空取当前时间。

    返回参数:
        无返回值。
    """
    stamp = now or timezone.now()
    BotTurnDelivery.objects.filter(pk=row.pk).update(
        status=BotTurnDelivery.Status.SENT,
        im_msg_id=im_msg_id, sent_at=stamp, error_code="", updated_at=stamp)
    row.status = BotTurnDelivery.Status.SENT
    row.im_msg_id = im_msg_id
    row.sent_at = stamp
    row.error_code = ""


def mark_failed(row: BotTurnDelivery, error_code: str) -> None:
    """记录本条气泡本轮发送失败,保留已确认的其它气泡。

    参数说明:
        row: 投递记录。
        error_code: 失败原因短码。

    返回参数:
        无返回值。
    """
    BotTurnDelivery.objects.filter(pk=row.pk).update(
        status=BotTurnDelivery.Status.FAILED,
        error_code=str(error_code or "")[:32], updated_at=timezone.now())
    row.status = BotTurnDelivery.Status.FAILED
    row.error_code = str(error_code or "")[:32]


def cancel_rows(rows: list[BotTurnDelivery], reason: str) -> None:
    """取消尚未发送的气泡并写明原因。

    参数说明:
        rows: 待检查的投递记录列表。
        reason: 取消原因短码。

    返回参数:
        无返回值。
    """
    ids = [row.pk for row in rows if row.status != BotTurnDelivery.Status.SENT]
    if not ids:
        return
    stamp = timezone.now()
    BotTurnDelivery.objects.filter(pk__in=ids).update(
        status=BotTurnDelivery.Status.CANCELLED,
        error_code=str(reason or "")[:32], updated_at=stamp)
    for row in rows:
        if row.pk in ids:
            row.status = BotTurnDelivery.Status.CANCELLED
            row.error_code = str(reason or "")[:32]


def send_validity(binding: BotBinding, turn: BotTurn,
                  row: BotTurnDelivery, *, guard: bool = False) -> str:
    """发送某条气泡前复核绑定状态与记忆 / 知识 / 工具版本。

    参数说明:
        binding: 当前绑定。
        turn: 当前轮次。
        row: 即将发送的投递记录。
        guard: 是否危机 / 破甲固定回复(只复核绑定状态与租约)。

    返回参数:
        空串表示可发送;否则是失效原因码。
    """
    fresh = (BotBinding.objects.filter(pk=binding.pk)
             .values_list("status", "memory_revision").first())
    if fresh is None or fresh[0] != BotBinding.Status.ACTIVE:
        return "unbound"
    if guard:
        return ""
    current_revision = int(fresh[1] or 0)
    if (current_revision != int(turn.memory_revision or 0)
            or current_revision != int(row.memory_revision or 0)):
        return "memory_changed"
    version = str(row.knowledge_version or turn.knowledge_version or "")
    if version:
        if knowledge.current_version_key() != version:
            return "knowledge_changed"
    tool_revision = int(row.tool_revision or 0)
    if tool_revision and int(BotToolRegistryState.current_revision()) != tool_revision:
        return "tools_changed"
    return ""


def cleanup_old_rows(cutoff, text_placeholder: str) -> int:
    """把超过保留期的投递正文替换为占位串(状态保持可审计)。

    参数说明:
        cutoff: 截止时间。
        text_placeholder: 占位串。

    返回参数:
        本次更新的记录数。
    """
    return (BotTurnDelivery.objects.filter(created_at__lt=cutoff)
            .exclude(text=text_placeholder).update(text=text_placeholder))


def mask_turn_deliveries(turn_ids: list[int], text_placeholder: str) -> int:
    """按轮次批量打码投递正文(与轮次原文同一保留期)。

    参数说明:
        turn_ids: 轮次主键列表。
        text_placeholder: 占位串。

    返回参数:
        本次更新的记录数。
    """
    if not turn_ids:
        return 0
    return (BotTurnDelivery.objects.filter(turn_id__in=turn_ids)
            .exclude(text=text_placeholder).update(text=text_placeholder))


def retry_delay_for_delivery(count: int) -> timedelta:
    """投递恢复的下一档退避时间。

    参数说明:
        count: 已排过的投递恢复次数。

    返回参数:
        下一次投递恢复的等待时长。
    """
    delays = getattr(settings, "BOT_TURN_RETRY_DELAYS", (30, 120, 600))
    values = [int(item) for item in delays] if not isinstance(delays, str) else [
        int(part) for part in delays.split(",") if part.strip()]
    index = min(max(0, int(count)), max(0, len(values) - 1))
    return timedelta(seconds=values[index] if values else 30)
