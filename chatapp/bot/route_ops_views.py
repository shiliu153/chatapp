"""搭子 P1-E 主备模型路由 Ops 页面:查看资格、配置主备、灰度绑定与一键停用。

设计要点:
    1. **查看与修改分权**:页面只读需要 ``bot.view_eval``;保存、单用途停用与一键停用
       需要 ``bot.route_eval``(迁移 0022 已建权限点);
    2. **只做后台、POST 改状态**:GET 只查库与 Redis 探针/熔断状态,不在请求路径调用模型
       或发起外部请求;所有修改走 POST + CSRF;
    3. **首期仅聊天开放切换**:抽取与摘要可以保存主用/备用配置与仅记录模式,但
       ``gray`` / ``all`` 实际切换只允许聊天;
    4. **保存时预检结构资格**:``gray`` / ``all`` 要求备选启用、出站允许、数据处理范围
       相容且通过对应真实对话评测(版本未变);运行时还会再次校验健康、工具能力、
       阶段、预算与熔断;
    5. **每次变更留痕**:结构化日志记操作人、动作、用途、模式、灰度数量与拒绝原因,
       不记密钥或完整地址。

关联文档:
    - P1 方案:agent-audit/2026-12-28-agent-p1-evaluation-ops-plan.md(§4、§8)
    - 运维手册:docs/ops/bot-model.md

文件信息:
    文件名称          bot/route_ops_views.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-29        shiliu153          P1-E Ops 主备路由配置、灰度与一键停用
"""

import logging
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.db import transaction
from django.shortcuts import redirect, render, reverse
from django.views.decorators.http import require_POST

from ops.decorators import staff_permission

from . import routing, services
from .models import BotBinding, BotModelConfig, BotModelRoute, BotTurnTrace

logger = logging.getLogger("bot.ops_views")

#: 查看路由页与追踪/评测一致的只读权限
PERM_VIEW_EVAL = "bot.view_eval"
#: 调整主备、灰度与开关的权限
PERM_ROUTE_EVAL = "bot.route_eval"

#: 原因码 → 运营可读说明
REASON_LABELS = {
    routing.REASON_ROUTE_OFF: "路由已关闭",
    routing.REASON_OBSERVE: "仅记录模式（不发送备用请求）",
    routing.REASON_NOT_OPEN: "首期仅聊天开放主备切换",
    routing.REASON_NO_PRIMARY: "未选择主用配置",
    routing.REASON_PRIMARY_DISABLED: "主用配置已停用",
    routing.REASON_PRIMARY_SCOPE: "主用数据处理范围不含该用途",
    routing.REASON_NO_BACKUP: "未选择备用配置",
    routing.REASON_SAME_CONFIG: "主备不能是同一个配置",
    routing.REASON_BACKUP_DISABLED: "备用配置已停用",
    routing.REASON_OUTBOUND_BLOCKED: "备用出站地址未通过白名单 / 公网校验",
    routing.REASON_DATA_SCOPE: "备用数据处理范围不含该用途",
    routing.REASON_EVAL_MISSING: "备用尚未完成对应真实对话评测",
    routing.REASON_EVAL_STALE: "备用配置已变化，评测快照版本过期",
    routing.REASON_EVAL_NOT_PASSED: "备用评测未全部通过",
    routing.REASON_EVAL_INCOMPLETE: "备用评测存在未测项",
    routing.REASON_EVAL_EMPTY: "备用评测没有结果",
    routing.REASON_TOOLS_UNVERIFIED: "备用未验证原生工具能力",
    routing.REASON_BACKUP_UNHEALTHY: "备用探针不健康或已熔断",
    routing.REASON_CIRCUIT_OPEN: "路由熔断中",
    routing.REASON_HALF_OPEN_BUSY: "半开探测进行中",
    routing.REASON_BINDING_NOT_GRAY: "该绑定不在灰度名单",
    routing.REASON_BUDGET_EXHAUSTED: "轮次预算已耗尽",
    routing.REASON_COST_EXCEEDED: "超过单轮费用上限",
    routing.REASON_SWITCH_USED: "本轮已经切换过",
    routing.REASON_RETRY_USED: "本轮已使用重试机会",
    routing.REASON_PHASE_FORBIDDEN: "当前阶段禁止切换",
    routing.REASON_CONTEXT_CHANGED: "上下文版本或权限已变化",
    routing.REASON_TOOLS_EXECUTED: "已有工具执行或结果不明",
    routing.REASON_BUBBLES_SENT: "已有气泡发出",
    routing.REASON_NOT_RECOVERABLE: "故障类型不允许切换",
}


def reason_label(reason: str) -> str:
    """把原因码渲染成中文短句;未知码原样返回。

    参数说明:
        reason: 机器可读原因码。

    返回参数:
        运营可读的中文说明。

    使用示例:
        ``reason_label("eval_stale")``
    """
    key = str(reason or "")
    return REASON_LABELS.get(key, key)


def _audit(request, action: str, *, purpose: str = "", mode: str = "",
           changed: str = "", reason: str = "", perm: str = PERM_ROUTE_EVAL) -> None:
    """写一行路由运营动作日志(成功与拒绝都记录)。

    参数说明:
        request: Django 请求对象(取操作人)。
        action: 动作短码(``route-save`` / ``route-disable`` / ``route-disable-all``)。
        purpose: 路由用途。
        mode: 目标模式。
        changed: 修改摘要(不含密钥)。
        reason: 拒绝原因。
        perm: 本次动作的权限点。

    返回参数:
        无返回值。

    使用示例:
        ``_audit(request, "route-save", purpose="chat", mode="gray")``
    """
    logger.info(
        "bot 运营动作 operator=%s action=%s route=%s mode=%s perm=%s changed=%s reason=%s",
        getattr(request.user, "pk", None), action, purpose or "-", mode or "-",
        perm or "-", changed or "-", reason or "-",
    )


def _parse_binding_ids(raw: str):
    """解析灰度绑定 id 列表并核对都存在。

    参数说明:
        raw: 逗号、中文逗号或空白分隔的绑定主键文本。

    返回参数:
        ``(绑定列表, 错误消息)``;文本为空时返回空列表与空消息。

    使用示例:
        ``bindings, error = _parse_binding_ids("12, 15")``
    """
    text = str(raw or "").replace("，", ",")
    tokens = [part for part in text.replace(" ", ",").split(",") if part.strip()]
    ids: list[int] = []
    for token in tokens:
        try:
            value = int(token)
        except (TypeError, ValueError):
            return [], f"灰度绑定 id 不合法:{token}"
        if value <= 0:
            return [], f"灰度绑定 id 不合法:{token}"
        if value not in ids:
            ids.append(value)
    if not ids:
        return [], ""
    found = {item.pk: item for item in BotBinding.objects.filter(pk__in=ids)}
    missing = [str(item) for item in ids if item not in found]
    if missing:
        return [], f"灰度绑定不存在:{', '.join(missing)}"
    return [found[item] for item in ids], ""


def _parse_cost_micros(raw: str):
    """把「单轮费用上限(元)」解析成元百万分之一的整数。

    参数说明:
        raw: 表单输入文本;空串表示不额外限制。

    返回参数:
        ``(微单位整数或 None, 错误消息)``。

    使用示例:
        ``cap, error = _parse_cost_micros("0.50")``
    """
    text = str(raw or "").strip()
    if not text:
        return None, ""
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None, f"单轮费用上限不是合法数字:{text}"
    if value < 0:
        return None, "单轮费用上限不能为负数"
    micros = int((value * Decimal("1000000")).to_integral_value())
    if micros == 0:
        return None, ""
    return micros, ""


def _routes_context(request, error: str = "") -> dict:
    """拼主备路由页面的上下文(三用途、配置列表、熔断状态与最近追踪)。

    参数说明:
        request: Django 请求对象(取权限隐藏操作按钮)。
        error: 非空时作为页面错误提示展示。

    返回参数:
        渲染 ``bot/routes.html`` 用的上下文字典。

    使用示例:
        ``render(request, "bot/routes.html", _routes_context(request))``
    """
    configs = list(BotModelConfig.objects.all().order_by("-is_default", "-updated_at"))
    routes = {route.purpose: route for route in
              BotModelRoute.objects.select_related("primary", "backup", "updated_by")
              .prefetch_related("gray_bindings")}
    rows = []
    for purpose, label in BotModelRoute.Purpose.choices:
        route = routes.get(purpose)
        candidate = (routing.evaluate_backup(route, purpose=purpose, require_health=True,
                                             resolve_outbound=False)
                     if route is not None else None)
        if candidate is not None:
            candidate = {
                **candidate,
                "reason_label": reason_label(candidate.get("reason") or ""),
                "check_rows": [
                    {**item, "detail": item.get("detail") or ""}
                    for item in candidate.get("checks", [])
                ],
            }
        rows.append({
            "purpose": purpose,
            "label": label,
            "route": route,
            "mode": route.mode if route is not None else "off",
            "mode_label": route.get_mode_display() if route is not None else "关闭",
            "primary_id": route.primary_id if route is not None else None,
            "backup_id": route.backup_id if route is not None else None,
            "gray_bindings": list(route.gray_bindings.all()) if route is not None else [],
            "gray_ids": (",".join(str(item.pk) for item in route.gray_bindings.all())
                         if route is not None else ""),
            "cost_yuan": (f"{route.max_turn_cost_micros / 1_000_000:.2f}"
                          if route is not None and route.max_turn_cost_micros is not None
                          else ""),
            "updated_at": route.updated_at if route is not None else None,
            "updated_by": route.updated_by if route is not None else None,
            "switchable": routing.switchable(purpose),
            "candidate": candidate,
        })
    circuit_rows = []
    for config in configs:
        status = routing.circuit_status(config.pk)
        circuit_rows.append({
            "config": config,
            "available": services.llm_available(config),
            "breaker": services.breaker_open(config.pk),
            "circuit": status["state"],
            "failures": status["failures"],
            "retry_after_ms": status["retry_after_ms"],
            "probe_busy": status["probe_busy"],
            "scope": "、".join(routing.SCOPE_LABELS.get(token, token)
                              for token in sorted(routing.scope_tokens(config))),
        })
    recent_routes = list(
        BotTurnTrace.objects.filter(stages__contains=",route,")
        .order_by("-updated_at", "-id")[:20]
        .values("trace_id", "turn_id", "model", "switch_calls", "outcome",
                "reason", "failure_code", "updated_at")
    )
    recent_switches = [item for item in recent_routes if int(item["switch_calls"] or 0) > 0]
    recent_failures = list(
        BotTurnTrace.objects.filter(failed_calls__gt=0)
        .order_by("-updated_at", "-id")[:10]
        .values("trace_id", "turn_id", "model", "failed_calls", "outcome",
                "reason", "failure_code", "updated_at")
    )
    return {
        "rows": rows,
        "configs": configs,
        "circuit_rows": circuit_rows,
        "recent_routes": recent_routes,
        "recent_switches": recent_switches[:10],
        "recent_failures": recent_failures,
        "mode_choices": BotModelRoute.Mode.choices,
        "can_route": request.user.has_perm(PERM_ROUTE_EVAL),
        "error": error,
        "reason_labels": REASON_LABELS,
    }


@staff_permission(PERM_VIEW_EVAL)
def bot_routes(request):
    """主备模型路由页面(GET /ops/bots/routes/)。

    参数说明:
        request: Django 请求对象。

    返回参数:
        渲染后的整页;只查库与 Redis 探针 / 熔断状态,不调用模型。

    使用示例:
        ``self.client.get("/ops/bots/routes/")``
    """
    return render(request, "bot/routes.html", _routes_context(request))


@require_POST
@staff_permission(PERM_ROUTE_EVAL)
def bot_routes_save(request):
    """保存一条用途的主备路由配置(POST /ops/bots/routes/save)。

    参数说明:
        request: Django 请求对象;POST 字段 ``purpose`` / ``primary_id`` /
            ``backup_id`` / ``mode`` / ``gray_bindings`` / ``max_turn_cost_yuan``。

    返回参数:
        重定向回路由页(PRG),结果通过 ``messages`` 展示;校验失败不写库并留审计。

    使用示例:
        ``self.client.post("/ops/bots/routes/save", {...})``

    备注信息:
        聊天 ``gray`` / ``all`` 保存前按结构资格预检(启用、出站、数据范围、真实评测);
        健康、工具能力、阶段、预算与熔断在运行时每次重新校验。
    """
    purpose = str(request.POST.get("purpose") or "").strip()
    valid_purposes = {item[0] for item in BotModelRoute.Purpose.choices}
    if purpose not in valid_purposes:
        _audit(request, "route-save-rejected", purpose=purpose, reason="purpose_invalid")
        messages.error(request, "路由用途不合法")
        return redirect("ops:bot_routes")
    valid_modes = {item[0] for item in BotModelRoute.Mode.choices}
    mode = str(request.POST.get("mode") or "off").strip()
    if mode not in valid_modes:
        _audit(request, "route-save-rejected", purpose=purpose, mode=mode,
               reason="mode_invalid")
        messages.error(request, "路由模式不合法")
        return redirect("ops:bot_routes")
    if purpose != routing.PURPOSE_CHAT and mode in ("gray", "all"):
        _audit(request, "route-save-rejected", purpose=purpose, mode=mode,
               reason=routing.REASON_NOT_OPEN)
        messages.error(request, "首期仅聊天开放主备切换;抽取与摘要只允许关闭或仅记录模式")
        return redirect("ops:bot_routes")
    primary = backup = None
    primary_raw = str(request.POST.get("primary_id") or "").strip()
    backup_raw = str(request.POST.get("backup_id") or "").strip()
    if primary_raw:
        try:
            primary = BotModelConfig.objects.filter(pk=int(primary_raw)).first()
        except (TypeError, ValueError):
            primary = None
        if primary is None:
            messages.error(request, "主用配置不存在")
            return redirect("ops:bot_routes")
    if backup_raw:
        try:
            backup = BotModelConfig.objects.filter(pk=int(backup_raw)).first()
        except (TypeError, ValueError):
            backup = None
        if backup is None:
            messages.error(request, "备用配置不存在")
            return redirect("ops:bot_routes")
    if mode != "off" and primary is None:
        _audit(request, "route-save-rejected", purpose=purpose, mode=mode,
               reason=routing.REASON_NO_PRIMARY)
        messages.error(request, "启用路由时必须选择主用配置")
        return redirect("ops:bot_routes")
    if mode in ("gray", "all"):
        if backup is None:
            _audit(request, "route-save-rejected", purpose=purpose, mode=mode,
                   reason=routing.REASON_NO_BACKUP)
            messages.error(request, "开启主备切换时必须选择备用配置")
            return redirect("ops:bot_routes")
        if primary is not None and backup.pk == primary.pk:
            _audit(request, "route-save-rejected", purpose=purpose, mode=mode,
                   reason=routing.REASON_SAME_CONFIG)
            messages.error(request, "主用与备用不能是同一个配置")
            return redirect("ops:bot_routes")
    bindings, bind_error = _parse_binding_ids(request.POST.get("gray_bindings") or "")
    if bind_error:
        _audit(request, "route-save-rejected", purpose=purpose, mode=mode,
               reason=bind_error)
        messages.error(request, bind_error)
        return redirect("ops:bot_routes")
    if mode == "gray" and not bindings:
        _audit(request, "route-save-rejected", purpose=purpose, mode=mode,
               reason="gray_bindings_empty")
        messages.error(request, "按绑定灰度模式至少需要一个灰度绑定 id")
        return redirect("ops:bot_routes")
    cap, cap_error = _parse_cost_micros(request.POST.get("max_turn_cost_yuan") or "")
    if cap_error:
        _audit(request, "route-save-rejected", purpose=purpose, mode=mode, reason=cap_error)
        messages.error(request, cap_error)
        return redirect("ops:bot_routes")
    route = BotModelRoute.objects.filter(purpose=purpose).first() or BotModelRoute(
        purpose=purpose)
    route.primary = primary
    route.backup = backup
    route.mode = mode
    route.max_turn_cost_micros = cap
    route.updated_by = request.user
    if mode in ("gray", "all"):
        candidate = routing.evaluate_backup(
            route, purpose=purpose, require_health=False)
        if not candidate["ok"]:
            label = reason_label(candidate["reason"])
            _audit(request, "route-save-rejected", purpose=purpose, mode=mode,
                   reason=candidate["reason"])
            messages.error(request, f"备用配置尚不满足条件:{label}")
            return redirect("ops:bot_routes")
    with transaction.atomic():
        route.save()
        route.gray_bindings.set(bindings)
    if mode == "off":
        routing.reset_circuits([item for item in (route.primary_id, route.backup_id) if item])
    _audit(request, "route-save", purpose=purpose, mode=mode,
           changed=(f"primary={primary.pk if primary else '-'},"
                    f"backup={backup.pk if backup else '-'},gray={len(bindings)},"
                    f"cost_micros={cap if cap is not None else '-'}"))
    messages.success(request, f"已保存{route.get_purpose_display()}路由:{route.get_mode_display()}")
    return redirect("ops:bot_routes")


@require_POST
@staff_permission(PERM_ROUTE_EVAL)
def bot_route_disable(request, purpose: str):
    """停用一个用途的路由开关(POST /ops/bots/routes/<purpose>/disable)。

    参数说明:
        request: Django 请求对象。
        purpose: 路由用途短码。

    返回参数:
        重定向回路由页;下一轮立即回退现有默认配置与 P0 路径。

    使用示例:
        ``self.client.post("/ops/bots/routes/chat/disable")``
    """
    route = BotModelRoute.objects.filter(purpose=purpose).first()
    if route is None:
        messages.info(request, "该用途还没有路由配置")
        return redirect("ops:bot_routes")
    with transaction.atomic():
        route.mode = BotModelRoute.Mode.OFF
        route.updated_by = request.user
        route.save(update_fields=["mode", "updated_by", "updated_at"])
    routing.reset_circuits([item for item in (route.primary_id, route.backup_id) if item])
    _audit(request, "route-disable", purpose=purpose, mode="off", changed="mode=off")
    messages.success(request, f"已停用{route.get_purpose_display()}主备路由")
    return redirect("ops:bot_routes")


@require_POST
@staff_permission(PERM_ROUTE_EVAL)
def bot_routes_disable_all(request):
    """一键停用全部主备路由(POST /ops/bots/routes/disable-all)。

    参数说明:
        request: Django 请求对象。

    返回参数:
        重定向回路由页;所有用途立即回退现有默认配置与 P0 路径。

    使用示例:
        ``self.client.post("/ops/bots/routes/disable-all")``
    """
    updated = BotModelRoute.objects.exclude(mode=BotModelRoute.Mode.OFF).update(
        mode=BotModelRoute.Mode.OFF, updated_by=request.user)
    routing.reset_circuits()
    _audit(request, "route-disable-all", mode="off", changed=f"rows={updated}")
    messages.success(request, "已关闭全部主备路由并清除路由熔断状态")
    return redirect("ops:bot_routes")
