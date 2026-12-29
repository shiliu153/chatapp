"""搭子 P1-C 运行追踪与异常管理 Ops 页面(受控明细 + 通过 P0 的人工处置)。

设计要点:
    1. **只读页面 + POST 控制**:追踪列表 / 详情只查库;异常页的人工动作全部 POST 并由
       Django CSRF 保护,权限分离:查看追踪与异常 ``bot.view_eval``,处置异常
       ``bot.handle_eval``;
    2. **受控明细**:页面只展示匿名追踪号、阶段、耗时、模型版本、调用数、失败 / 降级
       原因与气泡状态;不展示用户原文、模型正文、提示、工具参数或结果;
    3. **处置只走 P0**:动作仅「重新排队」与「续发剩余气泡」,具体校验和入队由
       ``bot.anomalies.manual_turn_action`` 调用 P0 服务完成,请求路径不发起外部调用;
    4. **匿名标签**:列表 / 筛选只用有限阶段、状态、原因短码;追踪号仅在本页受控明细中查询。

关联文档:
    - P1 方案:agent-audit/2026-12-28-agent-p1-evaluation-ops-plan.md(§4、§6)

文件信息:
    文件名称          bot/trace_ops_views.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-29        shiliu153          P1-C 运行追踪与异常管理 Ops 视图
"""

import logging
from datetime import datetime, time, timedelta

from django.contrib import messages
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from ops.decorators import staff_permission

from . import anomalies as anomaly_service
from .models import BotToolRun, BotTurn, BotTurnDelivery, BotTurnTrace
from .ops_views import parse_usage_date
from .trace import STAGE_LABELS, TRACE_STAGES

logger = logging.getLogger(__name__)

#: 查看追踪 / 异常页面
PERM_VIEW = "bot.view_eval"
#: 人工处置异常(重新排队 / 续发)
PERM_HANDLE = "bot.handle_eval"
#: 追踪列表每页条数
TRACE_PAGE_SIZE = 50
#: 追踪列表默认时间窗口(天)
TRACE_DEFAULT_DAYS = 7
#: 追踪详情候选结果条目上限
DETAIL_DELIVERY_LIMIT = 100
#: 详情事件 / 状态英文短码 → 中文标签
OUTCOME_LABELS = dict(BotTurn.Status.choices)
#: 事件结果短码 → 中文标签
EVENT_OUTCOME_LABELS = {
    "ok": "成功", "fail": "失败", "degraded": "降级", "blocked": "受阻",
    "skipped": "跳过", "rejected": "拒绝",
}
#: 元数据字段中文名(只用于展示)
META_LABELS = {
    "model": "模型",
    "status": "状态",
    "reason": "原因",
    "name": "工具",
    "version": "版本",
    "tool_name": "工具",
    "error": "异常类",
    "error_category": "错误类别",
    "cache_hit": "缓存命中",
    "fallback_type": "降级方式",
    "ordinal": "气泡序号",
    "attempt": "尝试次数",
    "prompt_tokens": "输入 token",
    "completion_tokens": "输出 token",
    "usage_known": "上游返回用量",
    "guard": "安全前置",
    "node": "节点",
    "phase": "阶段类型",
    "executor_type": "执行类型",
    "scenario": "场景",
    "latency_ms": "工具耗时(ms)",
    "action": "动作",
    "dispatched": "已投递",
    "mode": "尝试类型",
    "switch": "主备切换",
}


def _duration_text(ms) -> str:
    """把毫秒数渲染成可读短文本。"""
    if ms is None:
        return "—"
    value = int(ms)
    if value >= 1000:
        return f"{value / 1000:.2f}s"
    return f"{value}ms"


def _seconds_text(seconds) -> str:
    """把等待秒数渲染成小时 / 分钟可读文本。"""
    value = max(0, int(seconds or 0))
    if value >= 3600:
        return f"{value // 3600}小时{value % 3600 // 60}分"
    if value >= 60:
        return f"{value // 60}分{value % 60}秒"
    return f"{value}秒"


def _meta_items(meta) -> list:
    """把事件 meta 字典整理成模板可渲染的键值对列表(键用中文标签)。"""
    if not isinstance(meta, dict):
        return []
    items = []
    for key, value in meta.items():
        if isinstance(value, bool):
            text = "是" if value else "否"
        else:
            text = str(value)
        items.append({"key": key, "label": META_LABELS.get(key, key), "value": text[:120]})
    return items


def _row_view(trace: BotTurnTrace) -> dict:
    """把一条追踪整理成列表页行数据(不含敏感内容)。"""
    stages = [STAGE_LABELS.get(part, part) for part in str(trace.stages or "").split(",")
              if part]
    event_count = len(trace.events or []) if isinstance(trace.events, list) else 0
    return {
        "id": trace.pk,
        "trace_id": trace.trace_id,
        "turn_id": trace.turn_id,
        "created_at": trace.created_at,
        "outcome": trace.outcome,
        "outcome_label": OUTCOME_LABELS.get(trace.outcome, trace.outcome),
        "reason": trace.reason,
        "model": trace.model,
        "queue_text": _duration_text(trace.queue_ms),
        "lock_text": _duration_text(trace.lock_wait_ms) if trace.lock_wait_ms is not None else "—",
        "generate_text": _duration_text(trace.generate_ms),
        "send_text": _duration_text(trace.send_ms),
        "total_text": _duration_text(trace.total_ms),
        "model_calls": trace.model_calls,
        "tool_calls": trace.tool_calls,
        "failed_calls": trace.failed_calls,
        "unknown_usage_calls": trace.unknown_usage_calls,
        "degraded": trace.degraded,
        "degrade_reason": trace.degrade_reason,
        "partial_sent": trace.partial_sent,
        "delivery_text": f"{trace.delivery_confirmed}/{trace.delivery_total}",
        "stages": stages,
        "event_count": event_count,
        "has_extract": bool(trace.extract_at),
    }


@staff_permission(PERM_VIEW)
def trace_home(request):
    """运行追踪列表(GET /ops/bots/traces/):按时间、追踪号、阶段、模型、原因与终态筛选。

    参数说明:
        request: Django 请求对象。

    返回参数:
        渲染后的整页;URL 参数非法时忽略该条件而不报错。
    """
    today = timezone.localdate()
    end = parse_usage_date(request.GET.get("end")) or today
    start = parse_usage_date(request.GET.get("start")) or (
        end - timedelta(days=TRACE_DEFAULT_DAYS - 1))
    if start > end:
        start, end = end, start
    tz = timezone.get_current_timezone()
    start_at = timezone.make_aware(datetime.combine(start, time.min), tz)
    end_at = timezone.make_aware(datetime.combine(end + timedelta(days=1), time.min), tz)
    trace_id = str(request.GET.get("trace_id") or "").strip()[:64]
    stage = str(request.GET.get("stage") or "").strip()
    model = str(request.GET.get("model") or "").strip()[:120]
    reason = str(request.GET.get("reason") or "").strip()[:64]
    outcome = str(request.GET.get("status") or "").strip()
    queryset = BotTurnTrace.objects.select_related("turn").filter(
        created_at__gte=start_at, created_at__lt=end_at)
    if trace_id:
        queryset = queryset.filter(trace_id__icontains=trace_id)
    if stage in STAGE_LABELS:
        queryset = queryset.filter(stages__contains=f",{stage},")
    else:
        stage = ""
    if model:
        queryset = queryset.filter(model__icontains=model)
    if reason:
        queryset = queryset.filter(reason__icontains=reason)
    if outcome in OUTCOME_LABELS:
        queryset = queryset.filter(outcome=outcome)
    else:
        outcome = ""
    queryset = queryset.order_by("-created_at", "-id")
    page_obj = Paginator(queryset, TRACE_PAGE_SIZE).get_page(request.GET.get("page"))
    rows = [_row_view(item) for item in page_obj.object_list]
    return render(request, "bot/traces.html", {
        "rows": rows,
        "page_obj": page_obj,
        "page_size": TRACE_PAGE_SIZE,
        "start": start,
        "end": end,
        "today": today,
        "stage_choices": TRACE_STAGES,
        "outcome_choices": BotTurn.Status.choices,
        "filters": {"trace_id": trace_id, "stage": stage, "model": model,
                    "reason": reason, "status": outcome},
        "can_handle": request.user.has_perm(PERM_HANDLE),
        "window_days": TRACE_DEFAULT_DAYS,
    })


@staff_permission(PERM_VIEW)
def trace_detail(request, trace_id: str):
    """运行追踪详情(GET /ops/bots/traces/<trace_id>/):按时间展开阶段事件与气泡状态。

    参数说明:
        request: Django 请求对象。
        trace_id: 匿名追踪号。

    返回参数:
        渲染后的整页;追踪号不存在返回 404。
    """
    trace = get_object_or_404(
        BotTurnTrace.objects.select_related("turn"), trace_id=str(trace_id))
    events = []
    for event in (trace.events or []):
        if not isinstance(event, dict):
            continue
        events.append({
            "at": event.get("at") or "",
            "stage": event.get("stage") or "",
            "stage_label": STAGE_LABELS.get(event.get("stage"), event.get("stage") or ""),
            "outcome": event.get("outcome") or "",
            "outcome_label": (EVENT_OUTCOME_LABELS.get(event.get("outcome"))
                              or OUTCOME_LABELS.get(event.get("outcome"))
                              or event.get("outcome") or ""),
            "duration_text": _duration_text(event.get("duration_ms")),
            "meta_items": _meta_items(event.get("meta")),
        })
    deliveries = list(
        BotTurnDelivery.objects.filter(turn_id=trace.turn_id)
        .order_by("ordinal", "id")
        .values("ordinal", "status", "attempts", "error_code", "sent_at")
        [:DETAIL_DELIVERY_LIMIT])
    for row in deliveries:
        row["status_label"] = dict(BotTurnDelivery.Status.choices).get(
            row["status"], row["status"])
    tool_runs = list(
        BotToolRun.objects.filter(turn_id=trace.turn_id).order_by("step", "id")
        .values("step", "tool_name", "tool_version", "executor_type", "server_key",
                "status", "error_category", "latency_ms", "queue_ms", "cache_hit",
                "fallback_type", "created_at")[:DETAIL_DELIVERY_LIMIT])
    tool_status = dict(BotToolRun.Status.choices)
    for row in tool_runs:
        row["status_label"] = tool_status.get(row["status"], row["status"])
    turn = trace.turn
    return render(request, "bot/trace_detail.html", {
        "trace": trace,
        "row": _row_view(trace),
        "events": events,
        "deliveries": deliveries,
        "tool_runs": tool_runs,
        "turn": turn,
        "turn_outcome_label": OUTCOME_LABELS.get(turn.status, turn.status),
        "queue_text": _duration_text(trace.queue_ms),
        "lock_text": (_duration_text(trace.lock_wait_ms)
                      if trace.lock_wait_ms is not None else "—"),
        "generate_text": _duration_text(trace.generate_ms),
        "send_text": _duration_text(trace.send_ms),
        "total_text": _duration_text(trace.total_ms),
        "extract_text": _duration_text(trace.extract_ms),
        "can_handle": request.user.has_perm(PERM_HANDLE),
    })


def _anomaly_row_view(overview: dict) -> dict:
    """给异常页行补上展示文本(等待时长等)。"""
    for group in ("pending", "expired", "legacy", "partial", "config_turns"):
        for item in overview.get(group) or []:
            item["wait_text"] = _seconds_text(item.get("wait_seconds"))
    return overview


@staff_permission(PERM_VIEW)
def anomalies(request):
    """异常管理页(GET /ops/bots/anomalies/):待恢复、租约过期、部分投递、配置故障与 MCP 熔断。

    参数说明:
        request: Django 请求对象。

    返回参数:
        渲染后的整页(只查库 / 缓存,不发起外部调用)。
    """
    overview = _anomaly_row_view(anomaly_service.anomaly_overview())
    overview["summary"]["oldest_wait_text"] = _seconds_text(
        overview["summary"].get("oldest_wait_seconds"))
    return render(request, "bot/anomalies.html", {
        "overview": overview,
        "can_handle": request.user.has_perm(PERM_HANDLE),
        "config_empty_text": (
            f"近 {overview['summary'].get('window_days', 7)} 天"
            "没有鉴权 / 策略 / 密钥类的失败轮次。"
        ),
    })


@require_POST
@staff_permission(PERM_HANDLE)
def anomaly_turn_action(request, turn_id: int):
    """异常页人工处置(POST):通过 P0 服务重新排队或续发剩余气泡。

    参数说明:
        request: Django 请求对象(POST 字段 ``action`` 为 ``requeue`` / ``resume``)。
        turn_id: 目标轮次主键。

    返回参数:
        302 跳回异常管理页;失败时带错误消息跳回。
    """
    action = str(request.POST.get("action") or "").strip()
    labels = {"requeue": "重新排队", "resume": "续发剩余气泡"}
    try:
        anomaly_service.manual_turn_action(
            int(turn_id), action, operator=request.user)
        messages.success(
            request, f"轮次 #{int(turn_id)} 已通过 P0 服务{labels.get(action, action)}，"
                     "任务已入队或等待下一次扫描接管。")
        logger.info("bot 运行人工处置成功 operator=%s turn=%s action=%s",
                    request.user.pk, turn_id, action)
    except anomaly_service.ManualActionError as exc:
        logger.warning("bot 运行人工处置拒绝 operator=%s turn=%s action=%s reason=%s",
                       request.user.pk, turn_id, action, exc.code)
        messages.error(request, f"处置被拒绝：{exc.message}")
    except Exception:  # noqa: BLE001 事件动作异常不暴露堆栈给运营页
        logger.exception("bot 运行人工处置异常 operator=%s turn=%s action=%s",
                         request.user.pk, turn_id, action)
        messages.error(request, "处置失败：服务暂时不可用，请稍后再试。")
    target = reverse("ops:bot_anomalies")
    return redirect(f"{target}?turn={int(turn_id)}#turn-{int(turn_id)}")


__all__ = ["PERM_HANDLE", "PERM_VIEW", "anomalies", "anomaly_turn_action",
           "trace_detail", "trace_home"]
