"""轮次认领、租约、到期恢复与历史只读盘点(P0 第一、二批共用)。

所有租约写入/续租/终态条件更新都以数据库时间为准;任务层与节点只调用这里,
不再各自判断「能不能继续执行」。
"""

import logging
import random
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import DateTimeField, ExpressionWrapper, F, Q
from django.db.models.functions import Now
from django.utils import timezone

from .failures import FailureCode, TRANSIENT_CODES
from .models import BotBinding, BotInboundEvent, BotToolRun, BotTurn, BotTurnDelivery

logger = logging.getLogger(__name__)


def lease_seconds() -> int:
    """返回认领租约的初值秒数。"""
    return max(1, int(getattr(settings, "BOT_TURN_LEASE_SECONDS", 90)))


def max_retries() -> int:
    """返回单轮允许的恢复生成次数上限。"""
    return max(0, int(getattr(settings, "BOT_TURN_MAX_RETRIES", 3)))


def retry_delays() -> tuple[int, ...]:
    """返回首次失败后各次恢复的等待秒数。"""
    raw = getattr(settings, "BOT_TURN_RETRY_DELAYS", (30, 120, 600))
    if isinstance(raw, str):
        values = [int(part.strip()) for part in raw.split(",") if part.strip()]
    else:
        values = [int(item) for item in raw]
    return tuple(max(1, value) for value in values) or (30, 120, 600)


def offline_poll_seconds() -> float:
    """模型离线 / 熔断时到期复查可用性的间隔。"""
    return max(1.0, float(getattr(settings, "BOT_TURN_OFFLINE_POLL_SECONDS", 30)))


def max_hours() -> int:
    """恢复队列的有效期(小时)。"""
    return max(1, int(getattr(settings, "BOT_DEFER_MAX_HOURS", 24)))


def new_claim_token() -> str:
    """生成一次认领的随机令牌。"""
    return uuid.uuid4().hex


def lease_expr(seconds: int | None = None):
    """返回基于数据库当前时间的租约到期表达式。

    参数说明:
        seconds: 租约秒数;为空取 ``BOT_TURN_LEASE_SECONDS``。

    返回参数:
        Django 查询表达式。
    """
    value = lease_seconds() if seconds is None else max(1, int(seconds))
    return ExpressionWrapper(Now() + timedelta(seconds=value),
                             output_field=DateTimeField())


def active_lease_q() -> Q:
    """有效租约的查询条件。"""
    return Q(claim_token__isnull=False, lease_until__gt=Now())


def expiry_for(turn: BotTurn):
    """一轮的最晚有效时间。

    参数说明:
        turn: 当前轮次。

    返回参数:
        ``created_at + BOT_DEFER_MAX_HOURS``。
    """
    return turn.created_at + timedelta(hours=max_hours())


def validate_claim(turn_id: int, token: str | None) -> bool:
    """判断令牌仍持有未过期的租约。

    参数说明:
        turn_id: 轮次主键。
        token: 认领令牌。

    返回参数:
        True 表示仍拥有该轮次。
    """
    if not token:
        return False
    return bool(BotTurn.objects.filter(
        pk=int(turn_id), claim_token=str(token), lease_until__gt=Now()).exists())


def renew_claim(turn_id: int, token: str | None, seconds: int | None = None) -> bool:
    """长任务外呼前续租(只续仍有效的租约,不复活已过期令牌)。

    参数说明:
        turn_id: 轮次主键。
        token: 认领令牌。
        seconds: 新租约秒数;为空取默认值。

    返回参数:
        True 表示续租成功。
    """
    if not token:
        return False
    updated = BotTurn.objects.filter(
        pk=int(turn_id), claim_token=str(token), lease_until__gt=Now(),
        status__in=(BotTurn.Status.PENDING, BotTurn.Status.GENERATING),
    ).update(lease_until=lease_expr(seconds), updated_at=Now())
    return bool(updated)


def check_and_renew(turn_id: int, token: str | None,
                    seconds: int | None = None) -> bool:
    """外呼/发送前的令牌与租约检查并续期。

    参数说明:
        turn_id: 轮次主键。
        token: 认领令牌。
        seconds: 新租约秒数;为空取默认值。

    返回参数:
        True 表示仍持有有效租约。
    """
    return renew_claim(turn_id, token, seconds=seconds)


def claim_turn(turn_id: int, *, token: str | None = None,
               allowed_statuses=None) -> BotTurn | None:
    """在绑定行锁与轮次行锁内认领一个已有轮次。

    参数说明:
        turn_id: 轮次主键。
        token: 复用已有令牌;为空时生成新令牌。
        allowed_statuses: 允许认领的状态集合;为空不限制。

    返回参数:
        认领成功返回已刷新的 ``BotTurn``;不存在、状态不符或同绑定有其它有效租约时返回 ``None``。
    """
    binding_id = (BotTurn.objects.filter(pk=int(turn_id))
                  .values_list("binding_id", flat=True).first())
    if binding_id is None:
        return None
    claim = str(token or new_claim_token())
    with transaction.atomic():
        binding = (BotBinding.objects.select_for_update()
                   .select_related("instance", "instance__persona")
                   .filter(pk=binding_id).first())
        if binding is None:
            return None
        turn = BotTurn.objects.select_for_update().filter(pk=int(turn_id)).first()
        if turn is None:
            return None
        if allowed_statuses is not None and turn.status not in allowed_statuses:
            return None
        conflict = (BotTurn.objects.filter(binding_id=binding_id)
                    .filter(active_lease_q()).exclude(pk=turn.pk).exists())
        if conflict:
            return None
        BotTurn.objects.filter(pk=turn.pk).update(
            claim_token=claim, lease_until=lease_expr(), next_retry_at=None,
            updated_at=Now())
    turn.refresh_from_db()
    turn.binding = binding
    return turn


def update_claimed(turn_id: int, token: str | None, **fields) -> bool:
    """在仍持有令牌与有效租约时更新轮次字段(不清租约)。

    参数说明:
        turn_id: 轮次主键。
        token: 认领令牌。
        **fields: 要更新的字段。

    返回参数:
        True 表示条件更新生效。
    """
    if not token:
        return False
    values = dict(fields)
    values["updated_at"] = Now()
    return bool(BotTurn.objects.filter(
        pk=int(turn_id), claim_token=str(token), lease_until__gt=Now(),
    ).update(**values))


def mark_generating(turn_id: int, token: str | None) -> bool:
    """条件把已认领轮次推进到 generating。

    参数说明:
        turn_id: 轮次主键。
        token: 认领令牌。

    返回参数:
        True 表示条件更新生效。
    """
    return update_claimed(turn_id, token, status=BotTurn.Status.GENERATING)


def mark_terminal(turn_id: int, token: str | None, status: str, **fields) -> bool:
    """按令牌与未过期租约条件写入终态(或失败后的 DEFERRED 排期)。

    参数说明:
        turn_id: 轮次主键。
        token: 当前认领令牌。
        status: 目标状态。
        **fields: 其余要写入的字段;``next_retry_at`` 只在调用方给了值时才写。

    返回参数:
        True 表示条件更新生效(仍持有所有权);False 表示旧 Worker 已失去所有权。
    """
    if not token:
        return False
    values = dict(fields)
    values.update(status=status, claim_token=None, lease_until=None, updated_at=Now())
    if "next_retry_at" not in values:
        values["next_retry_at"] = None
    return bool(BotTurn.objects.filter(
        pk=int(turn_id), claim_token=str(token), lease_until__gt=Now(),
    ).update(**values))


def release_binding_lease(binding_id: int, token: str | None) -> None:
    """进程退出/异常路径释放仍属于自己的租约(防止新候选干等 90 秒)。

    参数说明:
        binding_id: 绑定主键。
        token: 该进程持有的认领令牌。

    返回参数:
        无返回值。
    """
    if not token:
        return
    BotTurn.objects.filter(binding_id=int(binding_id), claim_token=str(token)).update(
        claim_token=None, lease_until=None, updated_at=Now())


def due_turn_q(now=None) -> Q:
    """到期恢复与卡死回收共用的候选条件(主动消息不进补发队列)。

    参数说明:
        now: 当前时刻;为空取当前时间。

    返回参数:
        Django ``Q`` 条件。
    """
    current = now or timezone.now()
    return Q(user_msg_id__isnull=False) & (
        Q(status=BotTurn.Status.DEFERRED, next_retry_at__lte=current)
        | Q(status__in=(BotTurn.Status.PENDING, BotTurn.Status.GENERATING),
            lease_until__isnull=False, lease_until__lte=current)
    )


def due_candidates(now=None, limit: int | None = None) -> list[BotTurn]:
    """按到期时间取候选轮次(最多 ``BOT_SCAN_BATCH`` 条)。

    参数说明:
        now: 当前时刻;为空取当前时间。
        limit: 最多取多少条;为空读配置。

    返回参数:
        候选 ``BotTurn`` 列表。
    """
    current = now or timezone.now()
    batch = limit or int(getattr(settings, "BOT_SCAN_BATCH", 50))
    return list(BotTurn.objects.filter(due_turn_q(current))
                .order_by("status", "next_retry_at", "lease_until", "id")[:max(1, batch)])


def due_binding_ids(now=None, limit: int | None = None) -> list[int]:
    """到期轮次按绑定去重后的绑定主键列表(保持到期顺序)。

    参数说明:
        now: 当前时刻;为空取当前时间。
        limit: 最多检查多少条候选。

    返回参数:
        去重后的绑定主键列表。
    """
    seen: set[int] = set()
    result: list[int] = []
    for turn in due_candidates(now=now, limit=limit):
        if turn.binding_id in seen:
            continue
        seen.add(turn.binding_id)
        result.append(int(turn.binding_id))
    return result


def pending_inbound_ids(limit: int | None = None) -> list[int]:
    """有 MySQL 待处理入站事件的绑定主键(入队失败由扫描找回)。

    参数说明:
        limit: 最多取多少个绑定;为空读配置。

    返回参数:
        绑定主键列表。
    """
    batch = limit or int(getattr(settings, "BOT_SCAN_BATCH", 50))
    rows = (BotInboundEvent.objects.filter(status=BotInboundEvent.Status.PENDING)
            .order_by("received_at", "id")
            .values_list("binding_id", flat=True).distinct()[:max(1, batch)])
    return [int(item) for item in rows]


def _jitter() -> float:
    """恢复排期的少量正向随机延迟(绝不提前于 Retry-After)。"""
    ceiling = float(getattr(settings, "BOT_TURN_RETRY_JITTER_SECONDS", 2.0))
    if ceiling <= 0:
        return 0.0
    return random.uniform(0.0, ceiling)


def schedule_retry(turn: BotTurn, *, token: str, code: str,
                   status_code: int | None = None, phase: str = "model",
                   now=None, retry_after: float | None = None,
                   transient: bool | None = None) -> str:
    """按失败分类写 ``DEFERRED`` 排期、失败终态或过期终态。

    参数说明:
        turn: 当前 ``BotTurn``(``retry_count`` 为本次已消耗的恢复次数)。
        token: 认领令牌(条件写入)。
        code: 失败原因码。
        status_code: 上游状态码(可空)。
        phase: 失败阶段。
        now: 当前时刻;为空取 ``timezone.now()``。
        retry_after: 429 建议等待秒数(可空)。
        transient: 是否可延后恢复;为空按原因码判断。

    返回参数:
        ``deferred`` / ``expired`` / ``retry_exhausted`` / ``failed`` 之一。
    """
    current = now or timezone.now()
    expiry = expiry_for(turn)
    info_code = str(code)
    is_transient = (info_code in {item.value for item in TRANSIENT_CODES}
                    if transient is None else bool(transient))
    failure_fields = {
        "failure_code": info_code,
        "failure_status": status_code,
        "failure_phase": str(phase or "")[:32],
        "failure_at": current,
    }
    if info_code in (FailureCode.MODEL_OFFLINE.value, FailureCode.CIRCUIT_OPEN.value):
        if current >= expiry:
            return _expire(turn, token, info_code, now=current)
        next_at = current + timedelta(seconds=offline_poll_seconds())
        if next_at >= expiry:
            next_at = expiry
        ok = mark_terminal(turn.pk, token, BotTurn.Status.DEFERRED,
                           next_retry_at=next_at, error=info_code, **failure_fields)
        return "deferred" if ok else "lost"
    if info_code == FailureCode.RATE_LIMITED.value:
        wait = (float(retry_after) if retry_after is not None
                else float(getattr(settings, "BOT_RATE_LIMIT_DEFAULT_SECONDS", 60)))
        next_at = current + timedelta(seconds=max(0.0, wait) + _jitter())
        if next_at > expiry or current >= expiry:
            return _expire(turn, token, info_code, now=current)
        ok = mark_terminal(turn.pk, token, BotTurn.Status.DEFERRED,
                           next_retry_at=next_at, error=info_code, **failure_fields)
        return "deferred" if ok else "lost"
    if not is_transient:
        ok = mark_terminal(turn.pk, token, BotTurn.Status.FAILED,
                           error=info_code, **failure_fields)
        if ok:
            logger.error("轮次永久失败 turn=%s code=%s status=%s phase=%s",
                         turn.pk, info_code, status_code, phase)
            return "failed"
        return "lost"
    if int(turn.retry_count or 0) >= max_retries() or current >= expiry:
        if current >= expiry and int(turn.retry_count or 0) < max_retries():
            return _expire(turn, token, info_code, now=current)
        exhausted_fields = dict(failure_fields)
        exhausted_fields.update(
            failure_code=FailureCode.RETRY_EXHAUSTED.value,
            failure_phase="recovery",
            error=info_code,
        )
        ok = mark_terminal(turn.pk, token, BotTurn.Status.FAILED,
                           next_retry_at=None, **exhausted_fields)
        return "retry_exhausted" if ok else "lost"
    delays = retry_delays()
    index = min(int(turn.retry_count or 0), len(delays) - 1)
    next_at = current + timedelta(seconds=delays[index] + _jitter())
    if next_at > expiry:
        next_at = expiry
    ok = mark_terminal(turn.pk, token, BotTurn.Status.DEFERRED,
                       next_retry_at=next_at, error=info_code, **failure_fields)
    return "deferred" if ok else "lost"


def _expire(turn: BotTurn, token: str, original_code: str, *, now) -> str:
    """把过期轮次标成静默跳过,不发送任何内容。"""
    ok = mark_terminal(
        turn.pk, token, BotTurn.Status.SKIPPED,
        skip_reason="expired", next_retry_at=None,
        failure_code=FailureCode.EXPIRED.value,
        failure_phase="recovery", failure_at=now, error=original_code,
    )
    return "expired" if ok else "lost"


def expire_if_needed(turn: BotTurn, *, token: str, now=None) -> str | None:
    """恢复前检查有效期与解绑/记忆版本,需要终止时静默落终态。

    参数说明:
        turn: 待恢复轮次。
        token: 认领令牌。
        now: 当前时刻;为空取当前时间。

    返回参数:
        终止时返回结果短码;可以继续时返回 ``None``。
    """
    current = now or timezone.now()
    if current >= expiry_for(turn):
        return _expire(turn, token, str(turn.failure_code or "expired"), now=current)
    fresh = BotBinding.objects.filter(pk=turn.binding_id).first()
    if fresh is None or fresh.status != BotBinding.Status.ACTIVE:
        mark_terminal(turn.pk, token, BotTurn.Status.SKIPPED,
                      skip_reason="unbound", failure_code=FailureCode.UNBOUND.value,
                      failure_phase="recovery", failure_at=current)
        return "unbound"
    if int(fresh.memory_revision or 0) != int(turn.memory_revision or 0):
        mark_terminal(turn.pk, token, BotTurn.Status.SKIPPED,
                      skip_reason="memory_changed",
                      failure_code=FailureCode.MEMORY_CHANGED.value,
                      failure_phase="recovery", failure_at=current)
        return "memory_changed"
    newer = (BotTurn.objects.filter(
        binding_id=turn.binding_id, created_at__gt=turn.created_at,
    ).filter(Q(status=BotTurn.Status.SENT) | Q(partial_sent=True)
             | Q(status=BotTurn.Status.SKIPPED, skip_reason__in=("crisis", "probe")))
     .exists())
    if newer:
        fields = {"skip_reason": "newer_reply", "failure_code": None,
                  "next_retry_at": None}
        rows = list(BotTurnDelivery.objects.filter(turn_id=turn.pk)
                    .order_by("ordinal", "id"))
        confirmed = [row for row in rows
                     if row.status == BotTurnDelivery.Status.SENT]
        if confirmed:
            pending = [row for row in rows
                       if row.status != BotTurnDelivery.Status.SENT]
            if pending:
                BotTurnDelivery.objects.filter(
                    pk__in=[row.pk for row in pending],
                ).update(status=BotTurnDelivery.Status.CANCELLED,
                         error_code="newer_reply", updated_at=Now())
            ids = [int(row.im_msg_id) for row in confirmed
                   if row.im_msg_id is not None]
            fields.update(
                partial_sent=True, partial_reason="newer_reply",
                bot_text="\n".join(str(row.text) for row in confirmed),
                bot_msg_id=(ids[-1] if ids else None),
            )
        mark_terminal(turn.pk, token, BotTurn.Status.SUPERSEDED, **fields)
        return "newer_reply"
    return None


def merge_eligible(binding: BotBinding, absorbing: BotTurn,
                   candidates: list[BotTurn], *, now=None) -> list[BotTurn]:
    """在一个已开启的事务内合并可承接的旧轮次(调用方负责 ``atomic``)。

    参数说明:
        binding: 承接轮所属绑定。
        absorbing: 承接轮(保留其会话与快照)。
        candidates: 候选旧轮次(按接收顺序)。
        now: 当前时刻。

    返回参数:
        已被置为 ``superseded`` 的旧轮次列表。
    """
    current = now or timezone.now()
    superseded: list[BotTurn] = []
    texts: list[str] = []
    for old in sorted(candidates, key=lambda item: (item.created_at, item.pk)):
        if old.pk == absorbing.pk:
            continue
        if old.status not in (BotTurn.Status.DEFERRED, BotTurn.Status.PENDING):
            continue
        if old.binding_id != absorbing.binding_id or old.session_id != absorbing.session_id:
            continue
        if int(old.memory_revision or 0) != int(binding.memory_revision or 0):
            continue
        if old.created_at < current - timedelta(hours=max_hours()):
            continue
        if str(old.bot_text or "").strip():
            continue
        if BotTurnDelivery.objects.filter(turn=old).exists():
            continue
        if BotToolRun.objects.filter(turn=old).exists():
            continue
        if (BotTurn.objects.filter(binding=binding, created_at__gt=old.created_at)
                .filter(Q(status=BotTurn.Status.SENT) | Q(partial_sent=True)).exists()):
            continue
        texts.append(str(old.user_text or ""))
        superseded.append(old)
    if not superseded:
        return []
    texts.append(str(absorbing.user_text or ""))
    max_chars = int(getattr(settings, "BOT_MAX_INPUT_CHARS", 2000))
    merged = "\n".join(item for item in texts if item.strip())[:max_chars]
    old_ids = [old.pk for old in superseded]
    BotInboundEvent.objects.filter(turn_id__in=old_ids).update(turn=absorbing)
    BotTurn.objects.filter(pk__in=old_ids).update(
        status=BotTurn.Status.SUPERSEDED, skip_reason="merged",
        claim_token=None, lease_until=None, next_retry_at=None,
        failure_code=None, updated_at=Now(),
    )
    BotTurn.objects.filter(pk=absorbing.pk).update(user_text=merged, updated_at=Now())
    absorbing.user_text = merged
    logger.info("合并旧轮次 binding=%s into=%s count=%s", binding.pk, absorbing.pk,
                len(superseded))
    return superseded


def dispatch_wakeups(binding_ids: list[int], *, countdown: float = 0.0) -> int:
    """把绑定主键去重后逐个投递 ``handle_turn``(只传 binding id)。

    参数说明:
        binding_ids: 候选绑定主键列表。
        countdown: 投递延迟秒数;0 表示立即。

    返回参数:
        成功入队的任务数。
    """
    from . import tasks

    dispatched = 0
    for binding_id in dict.fromkeys(int(item) for item in binding_ids if item):
        try:
            if countdown and float(countdown) > 0:
                tasks.handle_turn.apply_async(args=[binding_id], countdown=float(countdown))
            else:
                tasks.handle_turn.apply_async(args=[binding_id])
            dispatched += 1
        except Exception:  # noqa: BLE001  入队失败留给下一轮扫描
            logger.warning("恢复任务入队失败 binding=%s", binding_id, exc_info=True)
    return dispatched


def scan_due(now=None, *, bot_user_id: int | None = None,
             limit: int | None = None, dispatch: bool = True) -> dict:
    """扫描到期/卡死轮次与待处理入站事件,按绑定去重后仅投递绑定 ID。

    参数说明:
        now: 当前时刻(测试可控)。
        bot_user_id: 只扫描某个 bot 账号名下的绑定(探针恢复提早唤醒用)。
        limit: 单次最多取多少条候选。
        dispatch: False 时只返回绑定列表,不入队(盘点/测试用)。

    返回参数:
        ``{"bindings": [...], "dispatched": n}``。
    """
    from django.db.models import Q as _Q

    current = now or timezone.now()
    ids: list[int] = []
    qs = BotTurn.objects.filter(due_turn_q(current))
    if bot_user_id is not None:
        qs = qs.filter(binding__instance__user_id=int(bot_user_id))
    batch = limit or int(getattr(settings, "BOT_SCAN_BATCH", 50))
    for row in qs.order_by("status", "next_retry_at", "lease_until", "id").values_list(
            "binding_id", flat=True)[:max(1, batch)]:
        ids.append(int(row))
    inbound = BotInboundEvent.objects.filter(status=BotInboundEvent.Status.PENDING)
    if bot_user_id is not None:
        inbound = inbound.filter(binding__instance__user_id=int(bot_user_id))
    for row in (inbound.order_by("received_at", "id").values_list("binding_id", flat=True)
                .distinct()[:max(1, batch)]):
        ids.append(int(row))
    bindings = list(dict.fromkeys(ids))[:max(1, batch)]
    dispatched = dispatch_wakeups(bindings) if dispatch else 0
    if dispatch and bot_user_id is None:
        from . import anomalies

        anomalies.note_scan(bindings, now=current)
    return {"bindings": bindings, "dispatched": dispatched}


def inventory_legacy_turns(now=None) -> dict:
    """只读盘点没有租约的历史轮次,禁止自动重放。

    参数说明:
        now: 当前时刻。

    返回参数:
        ``{"safe_recoverable": [...], "partial_or_unknown": [...], "outcall_unknown": [...]}``,
        每项是轮次主键列表。
    """
    result = {"safe_recoverable": [], "partial_or_unknown": [], "outcall_unknown": []}
    legacy = (BotTurn.objects.filter(
        status__in=(BotTurn.Status.PENDING, BotTurn.Status.GENERATING,
                    BotTurn.Status.DEFERRED, BotTurn.Status.FAILED),
        lease_until__isnull=True, user_msg_id__isnull=False,
    ).order_by("created_at", "id"))
    for turn in legacy.iterator():
        if BotToolRun.objects.filter(turn=turn).exists():
            result["outcall_unknown"].append(turn.pk)
        elif (str(turn.bot_text or "").strip()
              or BotTurnDelivery.objects.filter(turn=turn).exists()
              or turn.status == BotTurn.Status.FAILED):
            result["partial_or_unknown"].append(turn.pk)
        else:
            result["safe_recoverable"].append(turn.pk)
    return result


def clear_binding_inbound(binding_id: int, *, keep_ids: list[int] | None = None) -> int:
    """清空某绑定待收正文与关联,保留最小去重记录。

    参数说明:
        binding_id: 绑定主键。
        keep_ids: 保留的事件主键列表。

    返回参数:
        被清理的事件行数。
    """
    qs = BotInboundEvent.objects.filter(binding_id=int(binding_id))
    if keep_ids is not None:
        qs = qs.exclude(pk__in=[int(item) for item in keep_ids])
    return qs.update(text="", status=BotInboundEvent.Status.DROPPED,
                     drop_reason="cleared")
