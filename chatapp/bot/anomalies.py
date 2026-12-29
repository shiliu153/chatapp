"""搭子 P1-C 异常巡检与通过 P0 服务的人工处置。

设计要点:
    1. **只读巡检 + 明确动作**:异常页展示待恢复数、最老等待、租约过期、部分投递、配置
       故障与 MCP 熔断;每条给出下一次动作与不可重试原因;
    2. **只走 P0 服务**:人工处置只允许「重新排队」或「续发剩余气泡」,复用 P0 的
       ``handle_turn`` / ``recovery.dispatch_wakeups`` / 投递记录,不开放任意重放工具;
    3. **禁止三种危险重试**:失效绑定、已清空 / 已打码内容、已有工具外呼记录(结果不明或
       不开放整轮重放)一律拒绝;有更新的回复、超过有效期、记忆版本变化同样拒绝;
    4. **连续扫描无进展告警**:周期扫描把最近扫描到的绑定集合写入缓存;连续两次集合
       不变且队列仍有到期项时,异常页提示运营;进度变化自动清零。

关联文档:
    - P1 方案:agent-audit/2026-12-28-agent-p1-evaluation-ops-plan.md(§6、§9)

文件信息:
    文件名称          bot/anomalies.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-29        shiliu153          P1-C 运行异常巡检与 P0 受控处置
"""

import logging
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .failures import FailureCode, STOP_CODES
from .models import (BotBinding, BotInboundEvent, BotMcpServer, BotToolRun,
                     BotTurn, BotTurnDelivery, BotTurnTrace)

logger = logging.getLogger(__name__)

#: 最近扫描状态缓存键(连续无进展告警用)
SCAN_STATE_KEY = "bot:scan:state"
#: 连续多少次扫描无进展后提示运营
STALL_THRESHOLD = 2
#: 异常页历史类条目默认观察窗口(天)
ANOMALY_WINDOW_DAYS = 7
#: 每类异常最多列出多少条
ANOMALY_LIST_LIMIT = 50
#: 视为「配置故障」的失败原因码(鉴权 / 策略 / 密钥 / 请求格式)
CONFIG_FAILURE_CODES = tuple(sorted({item.value for item in STOP_CODES}
                                    | {FailureCode.SECRET.value}))
#: MCP 服务健康短码中属于配置 / 审核问题的类别
MCP_CONFIG_HEALTH = ("mcp_credential", "mcp_definition_changed", "mcp_target_denied")


class ManualActionError(ValueError):
    """人工处置被拒绝(带用户可读原因与短码)。"""

    def __init__(self, message: str, code: str = "blocked"):
        """构造拒绝结果。

        参数说明:
            message: 给运营看的中文原因。
            code: 机器可读短码。

        返回参数:
            无返回值(异常对象)。
        """
        super().__init__(message)
        self.message = str(message)
        self.code = str(code)


def _masked_text() -> str:
    """延迟读取轮次原文打码占位串(避免模块循环导入)。"""
    from .tasks import TURN_MASKED_TEXT

    return str(TURN_MASKED_TEXT or "")


def note_scan(binding_ids, *, now=None) -> dict:
    """记录一次周期扫描结果并计算「连续无进展」告警状态。

    参数说明:
        binding_ids: 本次扫描命中的绑定主键集合(到期 / 卡死 / 待处理入站)。
        now: 当前时刻;为空取当前时间。

    返回参数:
        最新扫描状态字典(``last_ids`` / ``stalled_scans`` / ``stalled_since`` 等)。
    """
    current = now or timezone.now()
    ids = sorted({int(item) for item in (binding_ids or []) if item})
    try:
        previous = cache.get(SCAN_STATE_KEY) or {}
    except Exception:  # noqa: BLE001 缓存不可用按首次扫描处理
        previous = {}
    if not isinstance(previous, dict):
        previous = {}
    if not ids:
        state = {"last_ids": [], "stalled_scans": 0, "stalled_since": None,
                 "checked_at": current.isoformat(), "due_bindings": 0}
    else:
        prev_ids = sorted({int(item) for item in (previous.get("last_ids") or [])
                           if str(item).isdigit()})
        same = bool(prev_ids) and prev_ids == ids
        stalled = (int(previous.get("stalled_scans") or 0) + 1) if same else 1
        since = (previous.get("stalled_since")
                 if same and previous.get("stalled_since") else current.isoformat())
        state = {"last_ids": ids, "stalled_scans": stalled, "stalled_since": since,
                 "checked_at": current.isoformat(), "due_bindings": len(ids)}
    try:
        cache.set(SCAN_STATE_KEY, state, timeout=None)
    except Exception:  # noqa: BLE001 告警状态丢一次可接受
        logger.warning("扫描进展状态写入失败", exc_info=True)
    if state["stalled_scans"] >= STALL_THRESHOLD:
        logger.warning("恢复扫描连续 %s 次无进展:绑定 %s",
                       state["stalled_scans"], state.get("last_ids"))
    return state


def get_scan_state() -> dict:
    """读取最近一次周期扫描状态(缓存不可用时返回空字典)。

    返回参数:
        扫描状态字典或 ``{}``。
    """
    try:
        value = cache.get(SCAN_STATE_KEY) or {}
    except Exception:  # noqa: BLE001
        return {}
    return value if isinstance(value, dict) else {}


def _pending_rows(turn: BotTurn) -> list:
    """返回轮次仍需发送的气泡(待发送 / 失败)。"""
    return list(BotTurnDelivery.objects.filter(
        turn_id=turn.pk,
        status__in=(BotTurnDelivery.Status.PENDING, BotTurnDelivery.Status.FAILED),
    ).order_by("ordinal", "id"))


def _delivery_counts(turn: BotTurn) -> dict:
    """统计一轮气泡总数、已确认数与待续发数。"""
    rows = list(BotTurnDelivery.objects.filter(turn_id=turn.pk)
                .values_list("status", flat=True))
    confirmed = sum(1 for item in rows if item == BotTurnDelivery.Status.SENT)
    pending = sum(1 for item in rows
                  if item in (BotTurnDelivery.Status.PENDING,
                              BotTurnDelivery.Status.FAILED))
    return {"total": len(rows), "confirmed": confirmed, "pending": pending}


def _has_newer_reply(turn: BotTurn) -> bool:
    """是否有比该轮更新的成功发送 / 部分发送 / 危机固定回复。"""
    return (BotTurn.objects.filter(binding_id=turn.binding_id,
                                   created_at__gt=turn.created_at)
            .filter(Q(status=BotTurn.Status.SENT) | Q(partial_sent=True)
                    | Q(status=BotTurn.Status.SKIPPED,
                        skip_reason__in=("crisis", "probe")))
            .exists())


def retry_block(turn: BotTurn, action: str, *, now=None,
                binding=None, deliveries=None) -> str:
    """判断一轮是否允许人工重新排队 / 续发;允许返回空串,否则返回中文原因。

    参数说明:
        turn: 目标轮次。
        action: ``requeue``(重新排队生成)或 ``resume``(只续发剩余气泡)。
        now: 当前时刻。
        binding: 已取到的绑定(可空,函数内查库)。
        deliveries: 已取到的待续发气泡列表(可空)。

    返回参数:
        空串表示允许;否则是给运营看的不可重试原因。
    """
    from . import delivery as delivery_module
    from . import recovery

    current = now or timezone.now()
    binding = binding or BotBinding.objects.filter(pk=turn.binding_id).first()
    if binding is None or binding.status != BotBinding.Status.ACTIVE:
        return "绑定已失效，禁止重试"
    if current >= recovery.expiry_for(turn):
        return "轮次已超过有效恢复期，禁止重试"
    if int(binding.memory_revision or 0) != int(turn.memory_revision or 0):
        return "记忆版本已变化（可能已清空），旧内容已失效"
    if turn.user_msg_id is None:
        return "主动消息不进入恢复队列"
    if _has_newer_reply(turn):
        return "已有更新的回复，避免重复发送"
    masked = _masked_text()
    if str(turn.user_text or "").strip() in ("", masked):
        return "用户原文已清空或已打码，禁止重试"
    if action == "requeue":
        if turn.status not in (BotTurn.Status.FAILED, BotTurn.Status.DEFERRED):
            return "当前状态不可重新排队"
        if (turn.status == BotTurn.Status.DEFERRED and turn.next_retry_at
                and turn.next_retry_at > current):
            moment = timezone.localtime(turn.next_retry_at).strftime("%H:%M:%S")
            return f"尚未到自动重试窗口（下次 {moment}）"
        if BotTurnDelivery.objects.filter(turn_id=turn.pk).exists():
            return "已有投递记录，请使用续发剩余气泡"
        if BotToolRun.objects.filter(turn_id=turn.pk).exists():
            return "已有工具外呼记录，结果不明或不开放整轮重放"
        return ""
    if action == "resume":
        rows = list(deliveries) if deliveries is not None else _pending_rows(turn)
        if not rows:
            return "没有待续发气泡"
        if turn.status not in (BotTurn.Status.FAILED, BotTurn.Status.DEFERRED):
            if not turn.partial_sent:
                return "当前状态不可续发"
        for row in rows:
            if str(row.text or "").strip() in ("", masked):
                return "待发气泡内容已清空或已打码，禁止续发"
        for row in rows:
            reason = delivery_module.send_validity(
                binding, turn, row, guard=str(turn.skip_reason or "") in ("crisis", "probe"))
            if reason:
                return f"待发内容已失效（{reason}）"
        return ""
    return "未知处置动作"


def _action_for(turn: BotTurn, *, now, pending_count: int) -> str:
    """给出该轮的首选人工处置动作(不可用时仍由 ``retry_block`` 给出原因)。"""
    if pending_count:
        return "resume"
    if turn.status in (BotTurn.Status.FAILED, BotTurn.Status.DEFERRED):
        return "requeue"
    return ""


def _next_action_text(turn: BotTurn, category: str, action: str,
                      blocked: str) -> str:
    """生成「下一次动作」中文说明。"""
    if category == "deferred":
        if turn.next_retry_at:
            moment = timezone.localtime(turn.next_retry_at).strftime("%m-%d %H:%M:%S")
            return f"到期扫描自动恢复（下次 {moment}）"
        return "等待到期扫描自动恢复"
    if category == "expired":
        return "下一次扫描回收过期租约并接管"
    if category == "partial":
        if action == "resume" and not blocked:
            return "运营可续发剩余气泡（不重新调用模型）"
        return "仅保留已发送事实，剩余气泡需人工核对"
    if category == "config":
        if action == "requeue" and not blocked:
            return "人工修复配置后，可重新排队"
        return "等待人工检查模型配置 / 密钥"
    if category == "legacy":
        return "人工只读盘点，不自动重放"
    return "等待人工处置"


def _row(turn: BotTurn, category: str, now, trace_map: dict) -> dict:
    """把一条待观察轮次整理成模板行(不含用户 / 模型正文)。"""
    counts = _delivery_counts(turn)
    pending_rows = _pending_rows(turn)
    action = _action_for(turn, now=now, pending_count=len(pending_rows))
    if category in ("expired", "legacy"):
        action, blocked = "", ("无租约历史轮次，禁止自动重放，请人工核对"
                               if category == "legacy"
                               else "过期租约由 P0 扫描自动回收，不开放人工重放")
    else:
        blocked = retry_block(turn, action, now=now, deliveries=pending_rows) if action else ""
        if action and blocked:
            action = ""
    action_labels = {"requeue": "重新排队", "resume": "续发剩余气泡"}
    return {
        "turn_id": turn.pk,
        "trace_id": trace_map.get(turn.pk, ""),
        "category": category,
        "status": turn.status,
        "status_label": turn.get_status_display(),
        "failure_code": str(turn.failure_code or ""),
        "failure_phase": str(turn.failure_phase or ""),
        "skip_reason": str(turn.skip_reason or ""),
        "reason_text": str(turn.failure_code or turn.skip_reason or ""),
        "degraded": bool(turn.degraded),
        "partial_sent": bool(turn.partial_sent),
        "partial_reason": str(turn.partial_reason or ""),
        "created_at": turn.created_at,
        "next_retry_at": turn.next_retry_at,
        "lease_until": turn.lease_until,
        "failure_at": turn.failure_at,
        "wait_seconds": max(0, int((now - turn.created_at).total_seconds())),
        "retry_count": int(turn.retry_count or 0),
        "delivery_retry_count": int(turn.delivery_retry_count or 0),
        "delivery_total": counts["total"],
        "delivery_confirmed": counts["confirmed"],
        "delivery_pending": counts["pending"],
        "action": action,
        "action_label": action_labels.get(action, ""),
        "next_action": _next_action_text(turn, category, action, blocked),
        "blocked_reason": str(blocked or ""),
    }


def _mcp_circuit_rows(now) -> tuple[list, str]:
    """读取 active MCP 服务的熔断状态(Redis 不可用时返回空与原因)。"""
    rows = []
    servers = list(BotMcpServer.objects.filter(status="active").order_by("key"))
    if not servers:
        return rows, ""
    try:
        from .mcp import resilience

        db = resilience._pool(str(getattr(settings, "REDIS_URL", "")))
    except Exception:  # noqa: BLE001
        return rows, "Redis 不可用，无法判断 MCP 熔断状态"
    now_ts = int(now.timestamp())
    for server in servers:
        prefix = f"bot:mcp:{server.key}:"
        try:
            raw_open = db.get(prefix + "open")
            raw_failures = db.get(prefix + "failures")
        except Exception:  # noqa: BLE001
            return rows, "Redis 不可用，无法判断 MCP 熔断状态"
        if not raw_open:
            continue
        try:
            until_ts = int(float(raw_open))
        except (TypeError, ValueError):
            until_ts = 0
        if until_ts <= now_ts:
            continue
        rows.append({
            "server_key": server.key,
            "name": server.name,
            "health": str(server.health or ""),
            "open_until": timezone.localtime(
                datetime.fromtimestamp(until_ts, tz=dt_timezone.utc)),
            "failures": int(raw_failures or 0),
            "next_action": "熔断期内等待冷却；半开时仅放行一个探测请求",
            "blocked_reason": "熔断打开期间不执行新的远端调用",
        })
    return rows, ""


def anomaly_overview(now=None) -> dict:
    """汇总异常页所需的全部计数、待恢复轮次与每条的下一次动作 / 阻塞原因。

    参数说明:
        now: 当前时刻(测试可控);为空取当前时间。

    返回参数:
        模板与测试共用的字典(见 ``anomaly_overview`` 使用示例)。
    """
    from . import recovery, services

    current = now or timezone.now()
    window_start = current - timedelta(days=ANOMALY_WINDOW_DAYS)
    limit = ANOMALY_LIST_LIMIT
    base = BotTurn.objects.select_related("binding").filter(user_msg_id__isnull=False)

    deferred_qs = base.filter(status=BotTurn.Status.DEFERRED)
    expired_qs = base.filter(
        status__in=(BotTurn.Status.PENDING, BotTurn.Status.GENERATING),
        lease_until__isnull=False, lease_until__lte=current)
    legacy_qs = base.filter(
        status__in=(BotTurn.Status.PENDING, BotTurn.Status.GENERATING),
        lease_until__isnull=True,
        created_at__lt=current - timedelta(minutes=5))

    deferred_rows = list(deferred_qs.order_by("next_retry_at", "id")[:limit])
    expired_rows = list(expired_qs.order_by("lease_until", "id")[:limit])
    legacy_rows = list(legacy_qs.order_by("created_at", "id")[:limit])

    partial_filter = Q(partial_sent=True) | Q(
        status__in=(BotTurn.Status.FAILED, BotTurn.Status.DEFERRED),
        deliveries__status__in=(BotTurnDelivery.Status.PENDING,
                                BotTurnDelivery.Status.FAILED))
    partial_qs = (base.filter(created_at__gte=window_start).filter(partial_filter)
                  .distinct())
    partial_rows = list(partial_qs.order_by("-created_at", "-id")[:limit])

    config_qs = base.filter(
        failure_code__in=CONFIG_FAILURE_CODES, failure_at__gte=window_start)
    config_rows = list(config_qs.order_by("-failure_at", "-id")[:limit])

    extract_failed_qs = BotTurnTrace.objects.filter(
        extract_outcome="failed", extract_at__gte=window_start, extract_at__lte=current)
    extract_attempt_qs = BotTurnTrace.objects.filter(
        extract_outcome__in=("ok", "merged", "empty", "failed"),
        extract_at__gte=window_start, extract_at__lte=current)
    extract_failed_count = extract_failed_qs.count()
    extract_attempts = extract_attempt_qs.count()
    extract_percent = (int(round(extract_failed_count * 100 / extract_attempts))
                       if extract_attempts else 0)
    extract_alert_min = int(getattr(settings, "BOT_EXTRACT_ALERT_FAILURES", 3))
    extract_alert = bool(
        extract_failed_count >= max(1, extract_alert_min)
        or (extract_attempts >= 5 and extract_percent >= 20))
    extract_rows = [
        dict(row) for row in extract_failed_qs
        .order_by("-extract_at", "-id")[:limit]
        .values("trace_id", "turn_id", "extract_at", "extract_ms",
                "extract_outcome", "extract_reason")
    ]

    trace_ids = {}
    all_ids = [item.pk for item in (deferred_rows + expired_rows + legacy_rows
                                    + partial_rows + config_rows)]
    if all_ids:
        trace_ids = dict(BotTurnTrace.objects.filter(turn_id__in=all_ids)
                         .values_list("turn_id", "trace_id"))

    pending_rows = [_row(item, "deferred", current, trace_ids) for item in deferred_rows]
    expired_list = [_row(item, "expired", current, trace_ids) for item in expired_rows]
    legacy_list = [_row(item, "legacy", current, trace_ids) for item in legacy_rows]
    partial_list = [_row(item, "partial", current, trace_ids) for item in partial_rows]
    config_list = [_row(item, "config", current, trace_ids) for item in config_rows]

    # 默认模型配置不可用 / MCP 配置问题单列,便于「配置故障」一类有直观入口
    config_issues = []
    default_config = services.default_config()
    if default_config is None:
        config_issues.append({
            "kind": "model", "label": "默认模型配置", "detail": "没有可用的默认模型配置",
            "next_action": "检查模型配置并设置默认", "blocked_reason": "",
        })
    elif not services.llm_available(default_config):
        config_issues.append({
            "kind": "model", "label": f"默认模型 #{default_config.pk}",
            "detail": f"{default_config.chat_model} 当前不可用（探针失败或熔断）",
            "next_action": "检查密钥、地址与探针后再人工重试",
            "blocked_reason": "模型当前不可用，不自动重放",
        })
    for server in BotMcpServer.objects.filter(status="disabled",
                                               health__in=MCP_CONFIG_HEALTH).order_by("key"):
        config_issues.append({
            "kind": "mcp", "label": f"MCP 服务 {server.key}",
            "detail": f"{server.name} 已自动停用（{server.health}）",
            "next_action": "核对凭据 / 地址 / 工具定义后重新审核",
            "blocked_reason": "服务已停用，停止调用",
        })

    mcp_rows, mcp_error = _mcp_circuit_rows(current)
    scan_state = get_scan_state()
    stalled = bool(
        scan_state.get("last_ids")
        and int(scan_state.get("stalled_scans") or 0) >= STALL_THRESHOLD)
    stalled_alert = ({
        "stalled_scans": int(scan_state.get("stalled_scans") or 0),
        "since": scan_state.get("stalled_since"),
        "checked_at": scan_state.get("checked_at"),
        "due_bindings": int(scan_state.get("due_bindings") or 0),
        "next_action": "检查 Worker、租约与队列消费；必要时对安全轮次人工重新排队或续发",
        "blocked_reason": "连续扫描无进展：队列仍有到期项但未推进",
    } if stalled else None)

    deferred_count = deferred_qs.count()
    expired_count = expired_qs.count()
    oldest = (base.filter(
        Q(status=BotTurn.Status.DEFERRED)
        | Q(status__in=(BotTurn.Status.PENDING, BotTurn.Status.GENERATING),
            lease_until__isnull=False, lease_until__lte=current))
        .order_by("created_at").values_list("created_at", flat=True).first())
    pending_inbound_qs = BotInboundEvent.objects.filter(
        status=BotInboundEvent.Status.PENDING)
    oldest_inbound = pending_inbound_qs.order_by("received_at").values_list(
        "received_at", flat=True).first()
    summary = {
        "pending_recovery": deferred_count + expired_count,
        "deferred": deferred_count,
        "expired_leases": expired_count,
        "legacy_no_lease": legacy_qs.count(),
        "pending_inbound": pending_inbound_qs.count(),
        "oldest_created_at": oldest,
        "oldest_wait_seconds": (max(0, int((current - oldest).total_seconds()))
                                if oldest else 0),
        "oldest_inbound_at": oldest_inbound,
        "partial_delivery": partial_qs.count(),
        "config_faults": len(config_issues) + len(config_rows),
        "mcp_open": len(mcp_rows),
        "stalled": stalled,
        "window_days": ANOMALY_WINDOW_DAYS,
        "extract_failures": extract_failed_count,
        "extract_attempts": extract_attempts,
        "extract_failed_percent": extract_percent,
        "extract_alert": extract_alert,
    }
    return {
        "generated_at": current,
        "summary": summary,
        "pending": pending_rows,
        "expired": expired_list,
        "legacy": legacy_list,
        "partial": partial_list,
        "config_turns": config_list,
        "config_issues": config_issues,
        "mcp_circuits": mcp_rows,
        "mcp_error": mcp_error,
        "stalled_alert": stalled_alert,
        "scan_state": scan_state,
        "extract_failure_rows": extract_rows,
    }


def manual_turn_action(turn_id: int, action: str, *, operator=None, now=None) -> dict:
    """通过 P0 服务对某一轮执行「重新排队」或「续发剩余气泡」(运营 POST 动作)。

    参数说明:
        turn_id: ``BotTurn`` 主键。
        action: ``requeue`` 或 ``resume``。
        operator: 发起处置的运营账号(只进审计日志)。
        now: 当前时刻;为空取当前时间。

    返回参数:
        ``{"turn": 轮次 id, "action": 动作, "dispatched": 投递任务数}``。

    异常:
        ``ManualActionError``:无条件不成立(绑定失效 / 内容失效 / 状态冲突等)。
    """
    from . import recovery, trace as trace_module

    if action not in ("requeue", "resume"):
        raise ManualActionError("未知处置动作", "invalid_action")
    current = now or timezone.now()
    binding_id = (BotTurn.objects.filter(pk=int(turn_id))
                  .values_list("binding_id", flat=True).first())
    if binding_id is None:
        raise ManualActionError("轮次不存在", "not_found")
    with transaction.atomic():
        binding = BotBinding.objects.select_for_update().filter(pk=binding_id).first()
        turn = (BotTurn.objects.select_for_update().select_related("binding")
                .filter(pk=int(turn_id)).first())
        if binding is None or turn is None:
            raise ManualActionError("轮次或绑定不存在", "not_found")
        if (turn.claim_token and turn.lease_until and turn.lease_until > current):
            raise ManualActionError("轮次正被 Worker 持有有效租约，请稍后再处置",
                                    "busy")
        deliveries = _pending_rows(turn) if action == "resume" else None
        blocked = retry_block(turn, action, now=current, binding=binding,
                              deliveries=deliveries)
        if blocked:
            raise ManualActionError(blocked, "blocked")
        updates = {
            "status": BotTurn.Status.DEFERRED,
            "next_retry_at": current,
            "retry_count": 0,
            "delivery_retry_count": 0,
            "claim_token": None,
            "lease_until": None,
            "error": "",
            "failure_code": None,
            "failure_status": None,
            "failure_phase": "",
            "failure_at": None,
            "updated_at": current,
        }
        if action == "requeue":
            updates.update(skip_reason="", partial_sent=False, partial_reason="",
                           degraded=False)
        else:
            guard_reason = str(turn.skip_reason or "")
            if guard_reason not in ("crisis", "probe"):
                updates["skip_reason"] = ""
        BotTurn.objects.filter(pk=turn.pk).update(**updates)
    dispatched = 0
    try:
        dispatched = int(recovery.dispatch_wakeups([binding_id]) or 0)
    except Exception:  # noqa: BLE001 入队失败由下一次扫描接管
        logger.warning("人工处置入队失败 turn=%s action=%s", turn_id, action)
    try:
        trace_module.record_existing_event(
            int(turn_id), "manual", "ok", action=action,
            dispatched=bool(dispatched))
    except Exception:  # noqa: BLE001 追踪写失败不影响处置
        logger.warning("人工处置追踪落库失败 turn=%s", turn_id, exc_info=True)
    logger.info("bot 运行人工处置 operator=%s turn=%s action=%s dispatched=%s",
                getattr(operator, "pk", None), turn_id, action, dispatched)
    return {"turn": int(turn_id), "action": action, "dispatched": dispatched}


__all__ = ["ANOMALY_WINDOW_DAYS", "CONFIG_FAILURE_CODES", "ManualActionError",
           "SCAN_STATE_KEY", "STALL_THRESHOLD", "anomaly_overview", "get_scan_state",
           "manual_turn_action", "note_scan", "retry_block"]
