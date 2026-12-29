"""模型测评中心 Ops 页面:新建任务、详情/取消、版本对比、人工盲评与匿名导出。

设计要点:
    1. **只读渲染 + POST 控制**:GET 页面只查库(刷新不会重新执行评测);创建、取消、
       盲评提交全部走 POST 并由 Django CSRF 中间件保护;
    2. **权限按职责分离**:查看报告 ``bot.view_eval``、发起有成本任务 ``bot.run_eval``、
       处理异常/取消 ``bot.handle_eval``、人工盲评 ``bot.review_eval`` 互不蕴含;
    3. **请求路径不调外部服务**:创建任务只写库并在事务提交后入队;外部模型调用全部在
       Celery ``bot_eval`` 队列与隔离子进程里发生;
    4. **匿名导出**:JSON / CSV 只导出白名单字段，CSV 所有单元格做公式注入前缀转义;
       盲评载荷(合成题面 + 气泡)不进导出;
    5. **盲评先锁定再揭示**:页面与提交只接收左右两侧 0–2 分、偏好与原因枚举，模型版本在
       服务端锁定后才写进评审记录。

关联文档:
    - P1 方案:agent-audit/2026-12-28-agent-p1-evaluation-ops-plan.md(§4)

文件信息:
    文件名称          bot/eval_ops_views.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-29        shiliu153          P1-B Ops 模型测评中心视图
"""

import csv
import io
import json
import logging
import uuid
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render, reverse
from django.views.decorators.http import require_POST

from ops.decorators import staff_permission

from . import eval_compare as compare_service
from . import eval_reviews as review_service
from . import eval_runs
from . import tool_eval
from .agent import replay
from .models import BotEvalResult, BotEvalReview, BotEvalRun, BotModelConfig

logger = logging.getLogger(__name__)

#: 查看报告 / 历史 / 导出
PERM_VIEW_EVAL = "bot.view_eval"
#: 发起有成本任务(真实模型或脚本任务)
PERM_RUN_EVAL = "bot.run_eval"
#: 取消任务与处理异常
PERM_HANDLE_EVAL = "bot.handle_eval"
#: 人工盲评
PERM_REVIEW_EVAL = "bot.review_eval"
#: 改变模型路由(P1-E 使用，本批先建权限点)
PERM_ROUTE_EVAL = "bot.route_eval"

#: 新建页可选场景(标签 / 用例来源 / 是否展开变体)
SCENARIO_DEFS = {
    "core": {"label": "核心 8 题（首变体）", "case_ids": None,
             "include_variants": False},
    "local": {"label": "本地试评表全部变体", "case_ids": list(replay.LOCAL_CASE_IDS),
              "include_variants": True},
    "longmemeval": {"label": "LongMemEval 中文改编 16 题",
                    "case_ids": list(replay.SUITES["longmemeval"]),
                    "include_variants": True},
    "bfcl": {"label": "BFCL 无关请求 16 题", "case_ids": list(replay.SUITES["bfcl"]),
             "include_variants": True},
    "dates": {"label": "日期边界 12 题", "case_ids": list(replay.SUITES["dates"]),
              "include_variants": True},
    "public": {"label": "公开改编合集（32 题）", "case_ids": list(replay.SUITES["public"]),
               "include_variants": True},
    "all": {"label": "全部题库（含本地全部变体与公开改编）",
            "case_ids": list(replay.ALL_CASE_IDS), "include_variants": True},
    "tool_sim": {"label": "工具专项 · 本地工具矩阵与多步组合（模拟）",
                 "case_ids": None, "include_variants": False, "kind": "tool_sim"},
    "mcp_sim": {"label": "MCP 专项 · 缓存 / 故障隔离 / 拒绝与降级（模拟）",
                "case_ids": None, "include_variants": False, "kind": "mcp_sim"},
    "mcp_real": {"label": "MCP 真实只读小样本（需已审核服务；未配置记未测）",
                 "case_ids": None, "include_variants": False, "kind": "mcp_real"},
}

#: 导出 JSON / CSV 的统一字段白名单
EXPORT_COLUMNS = (
    "case_key", "case_id", "suite", "group", "split", "variant", "repeat_index",
    "turn_index", "verdict", "path", "assertions", "failure_kind",
    "failure_category", "failure_check", "failure_code", "elapsed_ms",
    "model_requests", "tool_requests", "tool_executions", "prompt_tokens",
    "completion_tokens", "total_tokens", "cost_micros", "degraded",
)


def _audit_eval(request, action: str, run=None, extra: str = "") -> None:
    """写一行评测运营动作日志(创建 / 拒绝 / 取消 / 导出 / 盲评)。"""
    logger.info(
        "bot 评测动作 operator=%s action=%s run=%s scope=%s",
        getattr(request.user, "pk", None), action,
        getattr(run, "pk", None) if run is not None else "-", extra or "-",
    )


def _yuan(micros) -> str:
    """把微元金额渲染成中文金额文案;未知返回“未知”。"""
    if micros is None:
        return "未知（未配置单价）"
    return f"{int(micros) / 1_000_000:.2f} 元"


def _scenario_options() -> list:
    """按当前题库与单价计算场景表的预计会话 / 轮次 / 默认预算 / 费用范围。"""
    rows = []
    for key, item in SCENARIO_DEFS.items():
        scenario_kind = str(item.get("kind") or "chat")
        preview = (tool_eval.preview_plan(scenario_kind)
                   if scenario_kind != "chat"
                   else eval_runs.preview_plan(item["case_ids"], item["include_variants"], 1))
        cost_text = ("0 ~ " + _yuan(preview["max_cost_micros"])
                     if preview["price_known"] else "未知（未配置单价）")
        rows.append({"key": key, "label": item["label"], "kind": scenario_kind, **preview,
                     "cost_text": cost_text})
    return rows


def _model_name(run: BotEvalRun) -> str:
    """运行快照里的模型名(脚本模式为 fake-model)。"""
    model = (run.snapshot or {}).get("model") or {}
    return str(model.get("name") or "")


def _home_context(request, *, error: str = "", request_token: str | None = None) -> dict:
    """拼模型测评首页上下文(场景表、新建表单、过滤后的历史列表)。"""
    status = str(request.GET.get("status") or "").strip()
    config_id = str(request.GET.get("config_id") or "").strip()
    catalog_digest = str(request.GET.get("catalog_digest") or "").strip()
    queryset = BotEvalRun.objects.select_related("model_config", "baseline_run",
                                                 "created_by").all()
    if status in dict(BotEvalRun.Status.choices):
        queryset = queryset.filter(status=status)
    if config_id.isdigit():
        queryset = queryset.filter(model_config_id=int(config_id))
    if catalog_digest:
        queryset = queryset.filter(catalog_digest=catalog_digest)
    runs = list(queryset.order_by("-created_at", "-id")[:100])
    for run in runs:
        run.model_name = _model_name(run)
    return {
        "scenario_options": _scenario_options(),
        "model_configs": list(BotModelConfig.objects.filter(enabled=True)
                              .order_by("-is_default", "-updated_at")),
        "baseline_options": list(BotEvalRun.objects.filter(results__isnull=False)
                                 .distinct().order_by("-created_at", "-id")[:50]),
        "runs": runs,
        "request_token": request_token or uuid.uuid4().hex,
        "can_run": request.user.has_perm(PERM_RUN_EVAL),
        "can_view": request.user.has_perm(PERM_VIEW_EVAL),
        "can_handle": request.user.has_perm(PERM_HANDLE_EVAL),
        "can_review": request.user.has_perm(PERM_REVIEW_EVAL),
        "error": error or "",
        "filters": {"status": status, "config_id": config_id,
                    "catalog_digest": catalog_digest},
        "status_choices": BotEvalRun.Status.choices,
        "mode_choices": BotEvalRun.Mode.choices,
    }


@staff_permission(PERM_VIEW_EVAL)
def eval_home(request):
    """模型测评首页:场景表、新建任务表单、历史运行列表与导出入口(GET)。

    参数说明:
        request: Django 请求对象。

    返回参数:
        渲染后的整页。

    使用示例:
        ``self.client.get("/ops/bots/evaluations/")``
    """
    return render(request, "bot/evaluations.html", _home_context(request))


def _budget_yuan_to_micros(raw) -> int | None:
    """把元为单位的输入金额转成元百万分之一的整数上限。"""
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        amount = Decimal(text)
    except InvalidOperation as exc:
        raise eval_runs.EvalRunError("金额上限必须是数字(元)", "invalid_budget") from exc
    if amount < 0:
        raise eval_runs.EvalRunError("金额上限不能为负", "invalid_budget")
    return int(amount * Decimal("1000000"))


@require_POST
@staff_permission(PERM_RUN_EVAL)
def eval_create(request):
    """创建评测任务(POST):只写库并在事务提交后入队，不发起外部调用。

    参数说明:
        request: Django 请求对象(POST 字段 ``scenario`` / ``mode`` / ``config_id`` /
            ``baseline_run`` / ``repeat`` / ``max_requests`` / ``max_tokens`` /
            ``max_seconds`` / ``max_cost_yuan`` / ``confirm_real_model`` /
            ``request_token``)。

    返回参数:
        创建成功重定向到运行详情;参数不合法时以 400 渲染首页并带中文提示。

    使用示例:
        ``POST /ops/bots/evaluations/create``
    """
    token = str(request.POST.get("request_token") or "").strip()[:64]
    scenario = str(request.POST.get("scenario") or "").strip()
    mode = str(request.POST.get("mode") or BotEvalRun.Mode.SCRIPTED).strip()
    config_id = str(request.POST.get("config_id") or "").strip() or None
    baseline_raw = str(request.POST.get("baseline_run") or "").strip()
    baseline_id = int(baseline_raw) if baseline_raw.isdigit() else None
    confirm_real = str(request.POST.get("confirm_real_model") or "") == "1"
    try:
        if not token:
            raise eval_runs.EvalRunError("缺少请求幂等令牌，请刷新页面后重试", "missing_token")
        if scenario not in SCENARIO_DEFS:
            raise eval_runs.EvalRunError("请选择有效的测评场景", "invalid_scenario")
        definition = SCENARIO_DEFS[scenario]
        scenario_kind = str(definition.get("kind") or "chat")
        if scenario_kind == "chat" and mode == BotEvalRun.Mode.REAL and not confirm_real:
            raise eval_runs.EvalRunError(
                "真实模型模式会消耗模型调用与费用，请勾选确认后再提交", "confirm_required")
        max_cost_micros = _budget_yuan_to_micros(request.POST.get("max_cost_yuan"))
        if scenario_kind != "chat":
            if (scenario_kind == "mcp_real"
                    and str(request.POST.get("confirm_real_mcp") or "") != "1"):
                raise eval_runs.EvalRunError(
                    "真实只读 MCP 小样本会使用合成公开参数发起外部只读调用，请勾选确认后再提交",
                    "confirm_required")
            mode = BotEvalRun.Mode.SCRIPTED
        else:
            mode = str(request.POST.get("mode") or BotEvalRun.Mode.SCRIPTED).strip()
        run, created = eval_runs.create_run(
            operator=request.user, model_mode=mode, kind=scenario_kind,
            config_id=(int(config_id) if config_id and config_id.isdigit() else None)
            if mode == BotEvalRun.Mode.REAL and scenario_kind == "chat" else None,
            case_ids=(definition["case_ids"] if scenario_kind == "chat" else None),
            include_variants=(definition["include_variants"]
                              if scenario_kind == "chat" else False),
            repeat=(request.POST.get("repeat") or 1) if scenario_kind == "chat" else 1,
            max_requests=request.POST.get("max_requests") or None,
            max_tokens=request.POST.get("max_tokens") or None,
            max_seconds=request.POST.get("max_seconds") or None,
            max_cost_micros=max_cost_micros, request_key=token, baseline_run=baseline_id,
        )
    except eval_runs.EvalRunError as exc:
        _audit_eval(request, "create-rejected", extra=f"scenario={scenario} mode={mode} reason={exc.code}")
        return render(request, "bot/evaluations.html",
                      _home_context(request, error=str(exc), request_token=token), status=400)
    _audit_eval(request, "create", run=run,
                extra=(f"created={created} mode={run.mode} scenario={scenario} "
                       f"cases={run.planned_cases} turns={run.planned_turns} "
                       f"baseline={baseline_id or '-'}"))
    messages.success(request, f"已创建评测任务 #{run.pk}"
                              f"（{'新建' if created else '复用同一幂等请求'}）")
    return redirect("ops:bot_eval_detail", run_id=run.pk)


@staff_permission(PERM_VIEW_EVAL)
def eval_detail(request, run_id: int):
    """运行详情:进度、剩余预算、失败筛选、取消按钮与匿名结果(GET)。

    参数说明:
        request: Django 请求对象(查询参数 ``verdict`` / ``kind`` / ``case_key``)。
        run_id: 评测运行主键。

    返回参数:
        渲染后的运行详情页;运行不存在返回 404。
    """
    run = get_object_or_404(BotEvalRun, pk=run_id)
    results = BotEvalResult.objects.filter(run=run)
    verdict = str(request.GET.get("verdict") or "").strip()
    kind = str(request.GET.get("kind") or "").strip()
    case_key = str(request.GET.get("case_key") or "").strip()
    if verdict in dict(BotEvalResult.Verdict.choices):
        results = results.filter(verdict=verdict)
    if kind:
        results = results.filter(failure_kind=kind)
    if case_key:
        results = results.filter(case_key=case_key)
    rows = list(results.order_by("case_key", "variant", "repeat_index", "turn_index")[:500])
    now = run.ended_at or timezone_now()
    started = run.started_at or run.created_at
    elapsed_seconds = max(0, int((now - started).total_seconds())) if started else 0
    active = run.status in (BotEvalRun.Status.QUEUED, BotEvalRun.Status.RUNNING,
                            BotEvalRun.Status.CANCELLING)
    snapshot = run.snapshot or {}
    model = snapshot.get("model") or {}
    compare_query = urlencode({"candidate": run.pk,
                               **({"baseline": run.baseline_run_id}
                                  if run.baseline_run_id else {})})
    return render(request, "bot/evaluation_detail.html", {
        "run": run, "rows": rows, "active": active,
        "model_name": model.get("name") or "", "model_meta": model,
        "catalog_digest": run.catalog_digest,
        "grading_version": snapshot.get("grading_version") or "",
        "filters": {"verdict": verdict, "kind": kind, "case_key": case_key},
        "remaining": {
            "requests": max(0, int(run.max_requests) - int(run.used_requests)),
            "tokens": max(0, int(run.max_tokens) - int(run.used_tokens)),
            "seconds": max(0, int(run.max_seconds) - elapsed_seconds),
            "cost": (None if not run.cost_known or run.max_cost_micros is None
                     else max(0, int(run.max_cost_micros) - int(run.used_cost_micros or 0))),
        },
        "elapsed_seconds": elapsed_seconds,
        "can_handle": request.user.has_perm(PERM_HANDLE_EVAL),
        "can_view": request.user.has_perm(PERM_VIEW_EVAL),
        "compare_query": compare_query,
        "status_choices": BotEvalRun.Status.choices,
        "verdict_choices": BotEvalResult.Verdict.choices,
        "kind_choices": (("passed", "通过"), ("model_timeout", "模型超时"),
                         ("env_failure", "环境故障"), ("judge_failure", "判分失败"),
                         ("untested", "未测")),
    })


def timezone_now():
    """取当前带时区时间(单独成函数便于测试替换)。"""
    from django.utils import timezone as django_timezone

    return django_timezone.now()


@require_POST
@staff_permission(PERM_HANDLE_EVAL)
def eval_cancel(request, run_id: int):
    """请求取消评测任务(POST):排队中直接取消，运行中写取消标记。

    参数说明:
        request: Django 请求对象。
        run_id: 评测运行主键。

    返回参数:
        重定向回运行详情页。
    """
    run = get_object_or_404(BotEvalRun, pk=run_id)
    updated = eval_runs.cancel_run(run.pk)
    _audit_eval(request, "cancel", run=updated,
                extra=f"status={updated.status if updated else '-'}")
    label = updated.get_status_display() if updated is not None else "不存在"
    messages.success(request, f"任务 #{run_id} 状态：{label}")
    return redirect("ops:bot_eval_detail", run_id=run_id)


def _doc_from_run(run: BotEvalRun) -> dict:
    """把持久化的匿名结果还原成配对差异模块可读的文档形状。"""
    rows = list(BotEvalResult.objects.filter(run=run)
                .order_by("case_key", "variant", "repeat_index", "turn_index"))
    grouped: dict = {}
    for row in rows:
        key = (row.case_key, row.variant, row.repeat_index)
        bucket = grouped.setdefault(key, {
            "run": row.repeat_index, "case_id": row.case_id, "suite": row.suite,
            "group": row.group, "split": row.split, "variant": row.variant,
            "turns": [], "failures": [], "all_passed": True,
        })
        failure = None
        if row.verdict != BotEvalResult.Verdict.PASS:
            failure = {"case_id": row.case_id, "turn": row.turn_index,
                       "check": row.failure_check or row.failure_kind or "failed",
                       "reason": row.failure_category or row.failure_kind or "failed"}
            bucket["all_passed"] = False
            bucket["failures"].append(failure)
        bucket["turns"].append({"turn": row.turn_index,
                                "checks": list(row.assertions or []),
                                "failure": failure})
    return {"meta": run.snapshot or {}, "cases": list(grouped.values()), "summary": {}}


def _runs_with_results(limit: int = 100) -> list:
    """最近有结果的运行列表(供对比与盲评页的下拉选择)。"""
    ids = list(BotEvalResult.objects.values_list("run_id", flat=True).distinct())
    return list(BotEvalRun.objects.filter(pk__in=ids).select_related("model_config")
                .order_by("-created_at", "-id")[:limit])


@staff_permission(PERM_VIEW_EVAL)
def eval_compare(request):
    """版本对比(GET):按基线与候选运行配对，展示差异、分母与归因判定。

    参数说明:
        request: Django 请求对象(查询参数 ``baseline`` / ``candidate``，可选筛选
            ``verdict`` / ``group`` / ``case`` 仅过滤明细表)。

    返回参数:
        渲染后的对比页;未选全两条运行时只显示选择表单。
    """
    runs = _runs_with_results()
    baseline_id = str(request.GET.get("baseline") or "").strip()
    candidate_id = str(request.GET.get("candidate") or "").strip()
    context = {"runs": runs, "baseline_id": baseline_id, "candidate_id": candidate_id,
               "diff": None, "error": "", "pairs": [], "verdict": "", "group": "",
               "case": "", "verdict_choices": compare_service.VERDICTS}
    if not baseline_id or not candidate_id:
        return render(request, "bot/evaluation_compare.html", context)
    if not baseline_id.isdigit() or not candidate_id.isdigit():
        context["error"] = "请选择有效的基线与候选运行"
        return render(request, "bot/evaluation_compare.html", context, status=400)
    baseline = BotEvalRun.objects.filter(pk=int(baseline_id)).first()
    candidate = BotEvalRun.objects.filter(pk=int(candidate_id)).first()
    if baseline is None or candidate is None or baseline.pk == candidate.pk:
        context["error"] = "基线与候选必须是两条不同的已有运行"
        return render(request, "bot/evaluation_compare.html", context, status=400)
    diff = compare_service.compare_docs(_doc_from_run(baseline), _doc_from_run(candidate))
    verdict = str(request.GET.get("verdict") or "").strip()
    group = str(request.GET.get("group") or "").strip()
    case = str(request.GET.get("case") or "").strip()
    pairs = list(diff["pairs"])
    if verdict in compare_service.VERDICTS:
        pairs = [item for item in pairs if item["verdict"] == verdict]
    else:
        verdict = ""
    if group:
        pairs = [item for item in pairs if item["group"] == group]
    if case:
        pairs = [item for item in pairs if item["case_key"] == case or item["case_id"] == case]
    context.update({
        "diff": diff, "pairs": pairs, "baseline": baseline, "candidate": candidate,
        "verdict": verdict, "group": group, "case": case,
    })
    return render(request, "bot/evaluation_compare.html", context)


def _export_payload(run: BotEvalRun) -> dict:
    """构造匿名导出的 JSON 载荷(仅白名单字段，不含盲评载荷与气泡)。"""
    rows = list(BotEvalResult.objects.filter(run=run)
                .order_by("case_key", "variant", "repeat_index", "turn_index")
                .values(*EXPORT_COLUMNS))
    run_meta = {
        "id": run.pk, "mode": run.mode, "status": run.status,
        "failure_code": run.failure_code, "failure_field": run.failure_field,
        "created_at": run.created_at.isoformat() if run.created_at else None,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "ended_at": run.ended_at.isoformat() if run.ended_at else None,
        "planned_cases": run.planned_cases, "planned_turns": run.planned_turns,
        "completed_turns": run.completed_turns,
        "budget": {"max_requests": run.max_requests, "max_tokens": run.max_tokens,
                   "max_seconds": run.max_seconds,
                   "max_cost_micros": run.max_cost_micros},
        "usage": {"requests": run.used_requests, "prompt_tokens": run.used_prompt_tokens,
                  "completion_tokens": run.used_completion_tokens,
                  "tokens": run.used_tokens, "cost_micros": run.used_cost_micros,
                  "cost_known": run.cost_known},
        "snapshot": run.snapshot or {}, "summary": run.summary or {},
    }
    return {"schema": "bot_eval_export/v1", "run": run_meta, "results": rows}


def _csv_safe(value) -> str:
    """把单元格转成字符串并防止被表格软件当作公式执行。"""
    if isinstance(value, (dict, list)):
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    elif value is None:
        text = ""
    else:
        text = str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


@staff_permission(PERM_VIEW_EVAL)
def eval_export(request, run_id: int):
    """下载一次运行的匿名 JSON 或 CSV(仅允许字段，CSV 防公式注入，记录审计)。

    参数说明:
        request: Django 请求对象(查询参数 ``format=json|csv``)。
        run_id: 评测运行主键。

    返回参数:
        附件响应;运行不存在返回 404。
    """
    run = get_object_or_404(BotEvalRun, pk=run_id)
    fmt = str(request.GET.get("format") or "json").lower()
    if fmt not in ("json", "csv"):
        fmt = "json"
    payload = _export_payload(run)
    _audit_eval(request, "export", run=run, extra=f"format={fmt} rows={len(payload['results'])}")
    if fmt == "json":
        body = json.dumps(payload, ensure_ascii=False, indent=2)
        response = HttpResponse(body, content_type="application/json; charset=utf-8")
    else:
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(list(EXPORT_COLUMNS))
        for row in payload["results"]:
            writer.writerow([_csv_safe(row.get(column)) for column in EXPORT_COLUMNS])
        response = HttpResponse(buffer.getvalue(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="bot_eval_run_{run.pk}.{fmt}"'
    return response


@staff_permission(PERM_REVIEW_EVAL)
def eval_reviews(request):
    """人工盲评首页:选择基线与候选运行、列出可评配对与我的评审记录(GET)。

    参数说明:
        request: Django 请求对象(查询参数 ``baseline`` / ``candidate`` / ``revealed``)。

    返回参数:
        渲染后的盲评页。
    """
    runs = _runs_with_results()
    baseline_id = str(request.GET.get("baseline") or "").strip()
    candidate_id = str(request.GET.get("candidate") or "").strip()
    context = {"runs": runs, "baseline_id": baseline_id, "candidate_id": candidate_id,
               "pairs": [], "revealed": None, "error": "", "my_reviews": []}
    revealed_id = str(request.GET.get("revealed") or "").strip()
    if revealed_id.isdigit():
        review = (BotEvalReview.objects.filter(pk=int(revealed_id),
                                               reviewer=request.user,
                                               locked_at__isnull=False)
                  .select_related("run_a", "run_b").first())
        if review is not None:
            context["revealed"] = {"review": review,
                                   "reveal": review_service.reveal_review(review)}
    my_reviews = list(BotEvalReview.objects.filter(reviewer=request.user)
                      .select_related("run_a", "run_b").order_by("-created_at", "-id")[:50])
    context["my_reviews"] = [{"review": item, "reveal": review_service.reveal_review(item)}
                             for item in my_reviews]
    if baseline_id and candidate_id:
        if not baseline_id.isdigit() or not candidate_id.isdigit():
            context["error"] = "请选择有效的基线与候选运行"
        else:
            run_a = BotEvalRun.objects.filter(pk=int(baseline_id)).first()
            run_b = BotEvalRun.objects.filter(pk=int(candidate_id)).first()
            if run_a is None or run_b is None or run_a.pk == run_b.pk:
                context["error"] = "基线与候选必须是两条不同的已有运行"
            else:
                existing = {(item.case_key, item.variant, item.repeat_index, item.turn_index):
                            item for item in BotEvalReview.objects.filter(
                                run_a=run_a, run_b=run_b, reviewer=request.user)}
                pairs = []
                for pair in review_service.available_pairs(run_a, run_b):
                    key = (pair["case_key"], pair["variant"], pair["repeat_index"],
                           pair["turn_index"])
                    reviewed = existing.get(key)
                    query = urlencode({"run_a": run_a.pk, "run_b": run_b.pk, **pair})
                    pairs.append({**pair, "reviewed": reviewed is not None,
                                  "review_id": reviewed.pk if reviewed else None,
                                  "item_url": reverse("ops:bot_eval_review_item") + "?" + query})
                context.update({"pairs": pairs, "run_a": run_a, "run_b": run_b})
    return render(request, "bot/evaluation_reviews.html", context)


@staff_permission(PERM_REVIEW_EVAL)
def eval_review_item(request):
    """单条配对盲评:GET 展示匿名气泡，POST 锁定评分并揭示版本。

    参数说明:
        request: Django 请求对象(GET/POST 字段 ``run_a`` / ``run_b`` / ``case_key`` /
            ``variant`` / ``repeat_index`` / ``turn_index``;POST 另含四个 0–2 分、
            ``preference``、``reason``)。

    返回参数:
        GET 渲染盲评表单;POST 成功重定向到盲评首页并显示揭示结果，校验失败以 400
        重新渲染表单。
    """
    source = request.POST if request.method == "POST" else request.GET
    try:
        run_a_id = int(source.get("run_a") or 0)
        run_b_id = int(source.get("run_b") or 0)
        repeat_index = int(source.get("repeat_index") or 1)
        turn_index = int(source.get("turn_index") or 1)
    except (TypeError, ValueError):
        messages.error(request, "盲评配对参数不合法")
        return redirect("ops:bot_eval_reviews")
    case_key = str(source.get("case_key") or "").strip()
    variant = str(source.get("variant") or "base").strip()
    if not case_key or run_a_id < 1 or run_b_id < 1 or run_a_id == run_b_id:
        messages.error(request, "盲评配对参数不合法")
        return redirect("ops:bot_eval_reviews")
    run_a = BotEvalRun.objects.filter(pk=run_a_id).first()
    run_b = BotEvalRun.objects.filter(pk=run_b_id).first()
    if run_a is None or run_b is None:
        messages.error(request, "运行不存在")
        return redirect("ops:bot_eval_reviews")
    pair = {"case_key": case_key, "variant": variant, "repeat_index": repeat_index,
            "turn_index": turn_index}
    existing = BotEvalReview.objects.filter(
        run_a=run_a, run_b=run_b, case_key=case_key, variant=variant,
        repeat_index=repeat_index, turn_index=turn_index, reviewer=request.user).first()
    context = {
        "run_a": run_a, "run_b": run_b, "pair": pair, "existing": existing,
        "reveal": review_service.reveal_review(existing) if existing else None,
        "error": "", "prompt_text": "", "left": None, "right": None,
        "score_values": (0, 1, 2),
        "preferences": BotEvalReview.Preference.choices,
        "reasons": BotEvalReview.Reason.choices,
    }
    if request.method == "POST":
        if existing is not None:
            context["error"] = "该配对已评审过，同一人同一配对只计一次"
            return render(request, "bot/evaluation_review_item.html", context, status=400)
        payloads = review_service.pair_payloads(run_a, run_b, pair)
        if payloads is None:
            context["error"] = "盲评样本不存在或已过期"
            return render(request, "bot/evaluation_review_item.html", context, status=400)
        data, error = review_service.parse_submission(request.POST)
        left_side = review_service.blind_left_side(
            run_a.pk, run_b.pk, case_key=case_key, variant=variant,
            repeat_index=repeat_index, turn_index=turn_index, reviewer_id=request.user.pk)
        context["left"] = payloads[left_side]
        context["right"] = payloads["b" if left_side == "a" else "a"]
        context["prompt_text"] = str(payloads[left_side].get("prompt")
                                     or payloads["a"].get("prompt") or "")
        if error:
            context["error"] = error
            return render(request, "bot/evaluation_review_item.html", context, status=400)
        review, error = review_service.submit_review(run_a=run_a, run_b=run_b, pair=pair,
                                                    reviewer=request.user, data=data)
        if review is None:
            context["error"] = error or "提交失败"
            return render(request, "bot/evaluation_review_item.html", context, status=400)
        _audit_eval(request, "review-submit", run=run_a,
                    extra=(f"review={review.pk} candidate={run_b.pk} case={case_key} "
                           f"variant={variant} repeat={repeat_index} turn={turn_index}"))
        messages.success(request, "评分已锁定，模型版本已揭示")
        return redirect(reverse("ops:bot_eval_reviews") + "?" + urlencode({
            "baseline": run_a.pk, "candidate": run_b.pk, "revealed": review.pk}))
    if existing is not None:
        return render(request, "bot/evaluation_review_item.html", context)
    payloads = review_service.pair_payloads(run_a, run_b, pair)
    if payloads is None:
        context["error"] = "盲评样本不存在或已过期"
        return render(request, "bot/evaluation_review_item.html", context, status=404)
    left_side = review_service.blind_left_side(
        run_a.pk, run_b.pk, case_key=case_key, variant=variant,
        repeat_index=repeat_index, turn_index=turn_index, reviewer_id=request.user.pk)
    context["left"] = payloads[left_side]
    context["right"] = payloads["b" if left_side == "a" else "a"]
    context["prompt_text"] = str(payloads[left_side].get("prompt")
                                 or payloads["a"].get("prompt") or "")
    return render(request, "bot/evaluation_review_item.html", context)
