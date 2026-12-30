"""评测运行服务:创建、认领、预算守卫、匿名结果持久化、取消与扫描恢复。

设计要点:
    1. **创建幂等、提交后投递**:``create_run`` 在同一事务里保存任务与上限，事务提交后
       才投递任务 ID;``request_key`` 唯一，重复点击复用同一任务;
    2. **父进程持久化结果**:回放夹具在隔离子进程的事务里建并回滚，匿名事件经标准输出
       流式交给父进程;父进程在夹具事务外写 ``BotEvalResult``，报告不随回滚丢失;
    3. **硬上限与取消**:每次模型外呼前检查取消状态、时间、请求、token 与可选金额上限，
       缺单价时金额记未知但仍执行请求与 token 硬上限;取消后不再开始下一次外呼;
    4. **中断不盲目重放**:已有完整结果的会话单元跳过;只完成一部分的单元记“待核账”;
       心跳失联的 Worker 由扫描标为执行异常并保留已落库结果;
    5. **只存匿名元数据**:结果表只写题号、版本、路径标记、断言、耗时与用量，不写气泡、
       提示、工具参数或异常正文。

关联文档:
    - P1 方案:agent-audit/2026-12-28-agent-p1-evaluation-ops-plan.md(§3.2、§3.3)

文件信息:
    文件名称          bot/eval_runs.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-29        shiliu153          P1-A 评测任务服务与预算/取消/扫描
"""

import logging
import os
import time
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError, connections, transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone

from . import eval_snapshot, services
from .agent import replay
from .models import (BotEvalResult, BotEvalReviewPayload, BotEvalRun, BotModelConfig)

logger = logging.getLogger(__name__)

#: 隔离子进程标准输出的匿名事件前缀(其余输出一律忽略)
RESULT_PREFIX = "EVAL_JSON:"
#: 取消标记缓存键前缀(供运行中的子进程在下一次外呼前读取)
CANCEL_KEY = "bot:eval:cancel:{run_id}"
#: 投递标记缓存键前缀(数据库扫描在标记过期且任务仍未认领时补投递)
DISPATCH_KEY = "bot:eval:dispatched:{run_id}"
#: 取消标记保留时长(秒)
CANCEL_TTL_SECONDS = 7200
#: 投递标记保留时长(秒)
DISPATCH_TTL_SECONDS = 20
#: Worker 心跳失联阈值(秒)
HEARTBEAT_STALE_SECONDS = 120
#: 取消后等待子进程自行收尾的宽限(秒)
CANCEL_GRACE_SECONDS = 30
#: 单次运行允许选中的最大用例单元数(容量上限的保守闸门)
MAX_PLANNED_CASES = 500
#: 单题重复次数上限
MAX_REPEAT = 10
#: 盲评载荷(合成题面 + 脱敏气泡)保留天数上限
REVIEW_PAYLOAD_TTL_DAYS = 7
#: 默认预算下限(题数很少时也给出可执行的硬上限)
DEFAULT_MIN_REQUESTS = 100
DEFAULT_MIN_TOKENS = 50_000
DEFAULT_MIN_SECONDS = 600


class EvalRunError(ValueError):
    """评测任务创建参数不合法或前置条件不满足。

    Attributes:
        code: 机器可读原因短码(如 ``model_missing`` / ``model_disabled``)。
    """

    def __init__(self, message: str, code: str = "invalid"):
        """记下中文错误提示与原因短码。

        参数说明:
            message: 面向运营的中文提示。
            code: 机器可读原因短码。

        返回参数:
            无返回值(构造函数)。
        """
        super().__init__(message)
        self.code = str(code)


def cancel_key(run_id: int) -> str:
    """取消标记的缓存键。

    参数说明:
        run_id: 评测运行主键。

    返回参数:
        缓存键字符串。
    """
    return CANCEL_KEY.format(run_id=int(run_id))


def dispatch_key(run_id: int) -> str:
    """投递标记的缓存键。

    参数说明:
        run_id: 评测运行主键。

    返回参数:
        缓存键字符串。
    """
    return DISPATCH_KEY.format(run_id=int(run_id))


def prices() -> tuple[float, float]:
    """读取输入 / 输出单价(单位:分 / 千 token，与成本看板同一口径)。

    返回参数:
        ``(input_price, output_price)``;未配置时为 ``(0, 0)``。
    """
    price_in = float(getattr(settings, "BOT_PRICE_INPUT_PER_1K", 0) or 0)
    price_out = float(getattr(settings, "BOT_PRICE_OUTPUT_PER_1K", 0) or 0)
    return price_in, price_out


def price_known() -> bool:
    """是否配置过任一模型单价(未配置时费用显示“未知”)。

    返回参数:
        True 表示至少配了输入或输出单价。
    """
    price_in, price_out = prices()
    return price_in > 0 or price_out > 0


def compute_cost_micros(prompt_tokens, completion_tokens) -> int | None:
    """按 token 用量与配置单价折算成本(元百万分之一)。

    参数说明:
        prompt_tokens: 输入 token 数;未知为 ``None``。
        completion_tokens: 输出 token 数;未知为 ``None``。

    返回参数:
        成本整数;单价未配置或 token 未知时返回 ``None``(表示未知)。
    """
    if prompt_tokens is None or completion_tokens is None or not price_known():
        return None
    price_in, price_out = prices()
    value = (float(prompt_tokens) / 1000.0 * price_in
             + float(completion_tokens) / 1000.0 * price_out) * 10_000
    return int(value)


def model_version_of(snapshot: dict) -> str:
    """从快照取模型版本标识(用于结果唯一键)。

    参数说明:
        snapshot: 运行快照字典。

    返回参数:
        至多 120 字符的版本字符串(不存密钥)。
    """
    model = (snapshot or {}).get("model") or {}
    return str(model.get("version") or model.get("name") or "unknown")[:120]


def _coerce_positive(name: str, value, default: int) -> int:
    """把可空上限转成正整数(非法值报中文错误)。"""
    if value is None or value == "":
        return int(default)
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise EvalRunError(f"{name} 必须是整数", "invalid_budget") from exc
    if number < 1:
        raise EvalRunError(f"{name} 必须大于 0", "invalid_budget")
    return number


def _coerce_optional_money(value) -> int | None:
    """把可空金额上限转成非负整数(元百万分之一)。"""
    if value is None or value == "":
        return None
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise EvalRunError("金额上限必须是整数(元百万分之一)", "invalid_budget") from exc
    if number < 0:
        raise EvalRunError("金额上限不能为负", "invalid_budget")
    return number


def unit_expected_turns(run: BotEvalRun) -> dict:
    """列出一次运行应有的会话单元及每个单元轮次数。

    参数说明:
        run: ``BotEvalRun`` 实例(使用 ``case_ids`` / ``include_variants`` / ``repeat``)。

    返回参数:
        ``{unit_key: 轮次数}``;单元键与回放事件一致(``题库:用例:变体:重复序号``)。
    """
    if getattr(run, "kind", BotEvalRun.Kind.CHAT) != BotEvalRun.Kind.CHAT:
        from . import tool_eval

        ids = list(run.case_ids or tool_eval.CASE_IDS.get(run.kind, ()))
        return {f"{case_key}:base:1": 1 for case_key in ids}
    ids = list(run.case_ids or [])
    if not ids:
        ids = list(replay._resolve_case_ids(None))
    expected: dict = {}
    for case_id in ids:
        variants = replay.VARIANTS.get(case_id, ("base",))
        if not run.include_variants:
            variants = variants[:1]
        for variant in variants:
            turns = len(replay.case_spec(case_id, variant).turns)
            suite = replay._case_suite(case_id)
            for run_index in range(1, int(run.repeat or 1) + 1):
                expected[f"{suite}:{case_id}:{variant}:{run_index}"] = int(turns)
    return expected


def _plan_counts(ids: list, include_variants: bool, repeat: int) -> tuple[int, int]:
    """计算计划用例单元数与计划轮次数。"""
    placeholder = BotEvalRun(case_ids=ids, include_variants=include_variants, repeat=repeat)
    expected = unit_expected_turns(placeholder)
    return len(expected), sum(expected.values())


def preview_plan(case_ids=None, include_variants=None, repeat: int = 1) -> dict:
    """预览一次创建计划的会话数、轮次数、默认预算与费用上限估算。

    参数说明:
        case_ids: 用例编号列表 / 逗号分隔字符串;``None`` 表示默认核心集。
        include_variants: 是否展开全部变体;``None`` 沿用回放口径。
        repeat: 重复次数。

    返回参数:
        ``planned_cases`` / ``planned_turns`` / 默认 ``max_requests`` / ``max_tokens`` /
        ``max_seconds`` / ``max_cost_micros``(未知单价为 None) / ``price_known``。

    使用示例:
        ``preview = preview_plan(None, False, 1)``(Ops 新建页场景表)
    """
    try:
        repeat_value = max(1, int(repeat))
    except (TypeError, ValueError):
        repeat_value = 1
    ids, expand = _resolve_case_selection(case_ids, include_variants)
    planned_cases, planned_turns = _plan_counts(ids, expand, repeat_value)
    requests = max(DEFAULT_MIN_REQUESTS, planned_turns * 5)
    tokens = max(DEFAULT_MIN_TOKENS, planned_turns * 6000)
    seconds = max(DEFAULT_MIN_SECONDS, planned_turns * 30)
    price_in, price_out = prices()
    priced = price_in > 0 or price_out > 0
    max_cost_micros = (int(float(tokens) / 1000.0 * max(price_in, price_out) * 10_000)
                       if priced else None)
    return {
        "planned_cases": planned_cases, "planned_turns": planned_turns,
        "max_requests": requests, "max_tokens": tokens, "max_seconds": seconds,
        "max_cost_micros": max_cost_micros, "price_known": priced,
    }


def _resolve_case_selection(case_ids, include_variants) -> tuple[list, bool]:
    """把调用方给的用例参数解析成明确用例列表与是否展开变体。"""
    resolved = list(replay._resolve_case_ids(case_ids))
    if include_variants is None:
        expand = case_ids is not None
    else:
        expand = bool(include_variants)
    return resolved, expand


def create_run(*, operator=None, model_mode: str = "scripted", config_id=None,
               case_ids=None, repeat: int = 1, inject: str | None = None,
               max_requests=None, max_tokens=None, max_seconds=None,
               max_cost_micros=None, request_key: str | None = None,
               baseline_run=None, include_variants: bool | None = None,
               kind: str = "chat") -> tuple:
    """创建一个评测任务并在事务提交后投递解析结果。

    参数说明:
        operator: 创建人(运营台账号),可为空。
        model_mode: ``scripted`` 或 ``real``。
        config_id: 真实模式显式指定的 ``BotModelConfig`` 主键;脚本模式禁止携带。
        case_ids: 用例编号列表 / 逗号分隔字符串;``None`` 表示默认核心用例(只跑首变体)。
        repeat: 每个用例重复次数(1..10)。
        inject: 脚本模式单用例故障注入短码。
        max_requests: 模型请求硬上限;为空按计划轮次给出保守默认值。
        max_tokens: 总 token 硬上限;为空按计划轮次给出保守默认值。
        max_seconds: 运行时长硬上限(秒);为空按计划轮次给出保守默认值。
        max_cost_micros: 可空金额上限(元百万分之一);缺单价时只记未知不据此拦截。
        request_key: 幂等键(同键重复调用复用同一任务，不重复投递)。
        baseline_run: 对照基线运行(可选)。
        include_variants: 是否展开全部变体;``None`` 沿用回放口径。
        kind: 场景类型:``chat``(默认)或 ``tool_sim`` / ``mcp_sim`` / ``mcp_real``。

    返回参数:
        ``(run, created)``;``created`` 为 False 表示命中幂等已存在任务。

    使用示例:
        ``run, created = create_run(model_mode="scripted", case_ids=["D01"], repeat=1)``

    备注信息:
        不修改全局默认模型配置，也不发任何模型请求;发现配置缺失 / 停用时抛
        ``EvalRunError``，任务保持排队等错误状态由调用方展示。
    """
    mode = str(model_mode or "").strip()
    if mode not in (BotEvalRun.Mode.SCRIPTED, BotEvalRun.Mode.REAL):
        raise EvalRunError("模式只能是脚本或真实生成", "invalid_mode")
    from . import tool_eval

    run_kind = str(kind or BotEvalRun.Kind.CHAT).strip() or BotEvalRun.Kind.CHAT
    if run_kind not in tool_eval.ALL_KINDS:
        raise EvalRunError("未知的评测场景类型", "invalid_kind")
    try:
        repeat = int(repeat)
    except (TypeError, ValueError) as exc:
        raise EvalRunError("重复次数必须是整数", "invalid_repeat") from exc
    if repeat < 1 or repeat > MAX_REPEAT:
        raise EvalRunError(f"重复次数必须在 1..{MAX_REPEAT} 之间", "invalid_repeat")
    if inject is not None and str(inject).strip() == "":
        inject = None
    if run_kind != BotEvalRun.Kind.CHAT:
        if mode != BotEvalRun.Mode.SCRIPTED:
            raise EvalRunError("工具 / MCP 专项只使用脚本模式(不调用对话模型)", "invalid_mode")
        if config_id not in (None, ""):
            raise EvalRunError("工具 / MCP 专项不能指定模型配置", "config_not_allowed")
        inject = None
        repeat = 1
        ids = list(tool_eval.CASE_IDS[run_kind])
        expand = False
        plan = tool_eval.preview_plan(run_kind)
        planned_cases, planned_turns = int(plan["planned_cases"]), int(plan["planned_turns"])
        default_requests = max(DEFAULT_MIN_REQUESTS, int(plan["max_requests"]))
        default_tokens = max(DEFAULT_MIN_TOKENS, int(plan["max_tokens"]))
        default_seconds = max(DEFAULT_MIN_SECONDS, int(plan["max_seconds"]))
    else:
        if inject is not None and mode != BotEvalRun.Mode.SCRIPTED:
            raise EvalRunError("故障注入只在脚本模式可用", "invalid_inject")
        ids, expand = _resolve_case_selection(case_ids, include_variants)
        if inject is not None:
            if len(ids) != 1:
                raise EvalRunError("故障注入只能选一个用例", "invalid_inject")
            faults = replay.case_spec(ids[0]).fault_ids
            if inject not in faults:
                raise EvalRunError(f"{ids[0]} 不支持注入 {inject}", "invalid_inject")
        planned_cases, planned_turns = _plan_counts(ids, expand, repeat)
        default_requests = max(DEFAULT_MIN_REQUESTS, planned_turns * 5)
        default_tokens = max(DEFAULT_MIN_TOKENS, planned_turns * 6000)
        default_seconds = max(DEFAULT_MIN_SECONDS, planned_turns * 30)
    if planned_cases > MAX_PLANNED_CASES:
        raise EvalRunError(f"计划会话数 {planned_cases} 超过上限 {MAX_PLANNED_CASES}",
                           "too_many_cases")
    limits = {
        "max_requests": _coerce_positive("请求上限", max_requests, default_requests),
        "max_tokens": _coerce_positive("token 上限", max_tokens, default_tokens),
        "max_seconds": _coerce_positive("时长上限", max_seconds, default_seconds),
        "max_cost_micros": _coerce_optional_money(max_cost_micros),
    }
    key = str(request_key).strip() if request_key is not None else ""
    if len(key) > 64:
        key = key[:64]
    if key:
        existing = BotEvalRun.objects.filter(request_key=key).first()
        if existing is not None:
            return existing, False
    config = None
    if mode == BotEvalRun.Mode.REAL:
        if config_id in (None, ""):
            config = services.default_config()
            if config is None:
                raise EvalRunError("没有可用的模型配置;请先在模型页配置并启用",
                                   "model_missing")
        else:
            try:
                config = BotModelConfig.objects.filter(pk=int(config_id)).first()
            except (TypeError, ValueError) as exc:
                raise EvalRunError("模型配置编号不合法", "model_missing") from exc
            if config is None:
                raise EvalRunError(f"没有找到模型配置 #{config_id}", "model_missing")
        if not bool(config.enabled):
            raise EvalRunError(f"模型配置 #{config.pk} 已停用", "model_disabled")
    elif run_kind == BotEvalRun.Kind.CHAT and config_id not in (None, ""):
        raise EvalRunError("脚本模式不能指定模型配置", "config_not_allowed")
    baseline = None
    if baseline_run is not None:
        baseline_pk = getattr(baseline_run, "pk", baseline_run)
        baseline = BotEvalRun.objects.filter(pk=baseline_pk).first()
        if baseline is None:
            raise EvalRunError("对照基线运行不存在", "baseline_missing")
    snapshot = eval_snapshot.build_snapshot(model_mode=mode, config=config, repeat=repeat,
                                            inject=inject)
    creator = operator if getattr(operator, "pk", None) else None
    try:
        with transaction.atomic():
            run = BotEvalRun.objects.create(
                created_by=creator, mode=mode, kind=run_kind, case_ids=ids,
                include_variants=expand,
                repeat=repeat, inject=inject or "", model_config=config,
                baseline_run=baseline, snapshot=snapshot,
                snapshot_digest=snapshot.get("snapshot_digest") or "",
                catalog_digest=(snapshot.get("catalog") or {}).get("digest") or "",
                planned_cases=planned_cases, planned_turns=planned_turns,
                request_key=key or None, **limits,
            )
            transaction.on_commit(lambda: enqueue_run(run.pk))
    except IntegrityError:
        existing = BotEvalRun.objects.filter(request_key=key).first() if key else None
        if existing is not None:
            return existing, False
        raise
    return run, True


def enqueue_run(run_id: int) -> bool:
    """投递一次评测任务到专用队列(失败时保留排队状态，由扫描补投递)。

    参数说明:
        run_id: 评测运行主键。

    返回参数:
        True 表示已成功投递;False 表示入队失败并记录日志。
    """
    try:
        from . import eval_tasks

        eval_tasks.run_eval.delay(int(run_id))
    except Exception:  # noqa: BLE001 broker 不可用时由数据库扫描接管
        logger.warning("评测任务投递失败 run=%s", run_id, exc_info=True)
        return False
    try:
        cache.set(dispatch_key(run_id), 1, DISPATCH_TTL_SECONDS)
    except Exception:  # noqa: BLE001 缓存抖动不影响已投递任务
        logger.warning("评测投递标记写入失败 run=%s", run_id, exc_info=True)
    return True


def _mark_claim_error(run: BotEvalRun, code: str, field: str) -> None:
    """认领校验失败时把任务置为执行异常并保留原因短码。"""
    now = timezone.now()
    BotEvalRun.objects.filter(pk=run.pk, status=BotEvalRun.Status.QUEUED).update(
        status=BotEvalRun.Status.ERROR, failure_code=code, failure_field=field[:120],
        ended_at=now, heartbeat_at=now, updated_at=now)
    run.status = BotEvalRun.Status.ERROR
    run.failure_code = code
    run.failure_field = field[:120]
    run.ended_at = now


def claim_run(run_id: int) -> BotEvalRun | None:
    """认领排队中的评测任务(同一时刻只允许一个在跑)。

    参数说明:
        run_id: 评测运行主键。

    返回参数:
        认领成功的 ``BotEvalRun``;任务不在排队、已有其它运行在跑、或模型配置
        缺失 / 停用 / 快照变化(后三种会把任务标为执行异常)时返回 ``None``。

    使用示例:
        ``run = claim_run(run.pk)``(见 ``eval_tasks.run_eval``)
    """
    now = timezone.now()
    with transaction.atomic():
        run = BotEvalRun.objects.select_for_update().filter(pk=run_id).first()
        if run is None or run.status != BotEvalRun.Status.QUEUED:
            return None
        active = BotEvalRun.objects.filter(
            status__in=[BotEvalRun.Status.RUNNING, BotEvalRun.Status.CANCELLING]
        ).exclude(pk=run.pk).exists()
        if active:
            return None
        config = None
        if run.mode == BotEvalRun.Mode.REAL:
            config_id = ((run.snapshot or {}).get("model") or {}).get("config_id")
            config = (BotModelConfig.objects.filter(pk=config_id).first()
                      if config_id else None)
            if config is None:
                _mark_claim_error(run, "config_unavailable", "model.config_id")
                return None
            if not bool(config.enabled):
                _mark_claim_error(run, "config_disabled", "model.enabled")
                return None
        live = eval_snapshot.build_snapshot(
            model_mode=run.mode, config=config, repeat=run.repeat,
            inject=run.inject or None,
            knowledge_release=run.snapshot.get("knowledge_release"))
        changed = eval_snapshot.diff_fields(run.snapshot, live,
                                            ignore=eval_snapshot.VOLATILE_FIELDS)
        if changed:
            _mark_claim_error(run, "input_changed", changed[0])
            return None
        updated = BotEvalRun.objects.filter(
            pk=run.pk, status=BotEvalRun.Status.QUEUED).update(
            status=BotEvalRun.Status.RUNNING, started_at=now, heartbeat_at=now,
            failure_code="", failure_field="", inflight_unit={}, updated_at=now)
        if not updated:
            return None
        run.status = BotEvalRun.Status.RUNNING
        run.started_at = now
        run.heartbeat_at = now
        run.failure_code = ""
        run.failure_field = ""
        run.inflight_unit = {}
        return run


def cancel_run(run_id: int) -> BotEvalRun | None:
    """请求取消一次评测任务。

    参数说明:
        run_id: 评测运行主键。

    返回参数:
        更新后的 ``BotEvalRun``(不存在返回 ``None``);已终态的任务保持原状态。

    使用示例:
        ``run = cancel_run(run.pk)``

    备注信息:
        排队中的任务直接置为已取消、不再投递;运行中的任务先进入取消中并写缓存取消标记，
        子进程在下一次模型外呼前看到标记后停止。取消后不再开始新外呼。
    """
    now = timezone.now()
    with transaction.atomic():
        run = BotEvalRun.objects.select_for_update().filter(pk=run_id).first()
        if run is None:
            return None
        if run.is_terminal:
            return run
        if run.status == BotEvalRun.Status.QUEUED:
            BotEvalRun.objects.filter(pk=run.pk).update(
                status=BotEvalRun.Status.CANCELLED, failure_code="cancelled",
                failure_field="queued", ended_at=now, heartbeat_at=now, updated_at=now)
            run.status = BotEvalRun.Status.CANCELLED
            run.failure_code = "cancelled"
            run.ended_at = now
        else:
            run.status = BotEvalRun.Status.CANCELLING
            BotEvalRun.objects.filter(pk=run.pk).update(
                status=BotEvalRun.Status.CANCELLING, heartbeat_at=now, updated_at=now)
    try:
        cache.set(cancel_key(run.pk), 1, CANCEL_TTL_SECONDS)
    except Exception:  # noqa: BLE001 缓存不可用时由子进程在会话边界查库
        logger.warning("评测取消标记写入失败 run=%s", run.pk, exc_info=True)
    return run


def _extract_usage(reply) -> tuple:
    """从模型响应提取 ``(input_tokens, output_tokens)``;缺失返回 ``(None, None)``。"""
    usage = getattr(reply, "usage_metadata", None) or {}
    if not usage:
        metadata = getattr(reply, "response_metadata", None) or {}
        usage = metadata.get("token_usage") or metadata.get("usage") or {}
    if not isinstance(usage, dict) or not usage:
        return None, None
    prompt = usage.get("input_tokens", usage.get("prompt_tokens"))
    completion = usage.get("output_tokens", usage.get("completion_tokens"))
    if prompt is None and completion is None:
        return None, None
    return (int(prompt) if prompt is not None else 0,
            int(completion) if completion is not None else 0)


def _existing_usage(run_id: int) -> dict:
    """从已持久化的结果行汇总已用量(父进程与子进程守卫共用)。"""
    rows = list(BotEvalResult.objects.filter(run_id=run_id).values(
        "model_requests", "prompt_tokens", "completion_tokens", "cost_micros"))
    priced = price_known()
    prompt = sum(int(row.get("prompt_tokens") or 0) for row in rows)
    completion = sum(int(row.get("completion_tokens") or 0) for row in rows)
    costs = [row.get("cost_micros") for row in rows]
    cost_known = bool(priced and rows and all(value is not None for value in costs))
    return {
        "requests": sum(int(row.get("model_requests") or 0) for row in rows),
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "tokens": prompt + completion,
        "cost_micros": sum(int(value) for value in costs) if cost_known else None,
        "cost_known": cost_known,
        "usage_unknown": any(row.get("prompt_tokens") is None
                             or row.get("completion_tokens") is None for row in rows),
    }


class LiveGuard:
    """评测守卫:取消、预算(请求 / token / 时间 / 金额)与输入变更检查。

    参数说明:
        run: 当前 ``BotEvalRun``。
        skip_units: 已有完整结果、可直接跳过的会话单元键集合。
        pending_units: 只完成一部分、记“待核账”并跳过重放的会话单元键集合。
        fresh: True 表示本对象在隔离子进程里运行，控制字段用独立连接读已提交数据。
        clock: 可注入的时钟函数(默认 ``time.time``)。
    """

    def __init__(self, run: BotEvalRun, *, skip_units=(), pending_units=(), fresh: bool = False,
                 clock=None):
        """记下运行快照、预算与已用量。"""
        self.run_id = int(run.pk)
        self.mode = str(run.mode)
        self.snapshot = dict(run.snapshot or {})
        self.config_id = ((self.snapshot.get("model") or {}).get("config_id"))
        self.repeat = int(run.repeat or 1)
        self.inject = run.inject or None
        self.max_requests = int(run.max_requests or 0)
        self.max_tokens = int(run.max_tokens or 0)
        self.max_seconds = int(run.max_seconds or 0)
        self.max_cost_micros = run.max_cost_micros
        self.fresh = bool(fresh)
        self._clock = clock
        self.skip_units = set(skip_units or ())
        self.pending_units = set(pending_units or ())
        self.pending_seen: list = []
        existing = _existing_usage(self.run_id)
        self.used_requests = int(existing["requests"])
        self.used_prompt_tokens = int(existing["prompt_tokens"])
        self.used_completion_tokens = int(existing["completion_tokens"])
        self.used_tokens = int(existing["tokens"])
        self.used_cost = existing["cost_micros"]
        price_in, price_out = prices()
        self.price_in = price_in
        self.price_out = price_out
        self.priced = price_in > 0 or price_out > 0
        self.cost_known = bool(existing["cost_known"])
        self.usage_unknown_calls = 1 if existing["usage_unknown"] else 0
        self.reserved_requests = 0
        self.reserved_tokens = 0
        self.reserved_cost = 0
        self._last_reserve = (0, 0)
        self._price_known = self.priced
        started = run.started_at
        start_epoch = started.timestamp() if started is not None else self._now()
        self.deadline = start_epoch + self.max_seconds

    def _now(self) -> float:
        """当前 epoch 秒(允许测试注入时钟)。"""
        if self._clock is not None:
            return float(self._clock())
        return time.time()

    def _cache_cancel(self) -> bool:
        """读取取消缓存标记(缓存异常按未取消处理)。"""
        try:
            return bool(cache.get(cancel_key(self.run_id)))
        except Exception:  # noqa: BLE001
            return False

    def _fresh_scalar(self, sql: str, params: list):
        """用独立数据库连接读一行标量(子进程绕过长事务快照用)。"""
        conn = connections.create_connection("default")
        try:
            with conn.cursor() as cursor:
                cursor.execute(sql, params)
                return cursor.fetchone()
        finally:
            conn.close()

    def _live_status(self):
        """读取任务当前状态(子进程用独立连接看已提交状态)。"""
        if self.fresh:
            row = self._fresh_scalar("SELECT status FROM bot_botevalrun WHERE id = %s",
                                     [self.run_id])
            return row[0] if row else None
        return (BotEvalRun.objects.filter(pk=self.run_id)
                .values_list("status", flat=True).first())

    def _live_tool_revision(self) -> int:
        """读取工具注册表当前版本号(子进程用独立连接)。"""
        if not self.fresh:
            return eval_snapshot.tool_registry_revision()
        row = self._fresh_scalar(
            "SELECT revision FROM bot_bottoolregistrystate WHERE id = 1", [])
        return int(row[0] or 0) if row else 0

    def _live_config(self):
        """读取模型配置当前值;真实模式删掉配置时返回 ``None``。"""
        if not self.config_id:
            return None
        if self.fresh:
            row = self._fresh_scalar(
                "SELECT id, chat_model, temperature, max_output_tokens, enabled, "
                "tools_verified, updated_at FROM bot_botmodelconfig WHERE id = %s",
                [int(self.config_id)])
            if not row:
                return None
            return {
                "pk": row[0], "chat_model": row[1], "temperature": row[2],
                "max_output_tokens": row[3], "enabled": bool(row[4]),
                "tools_verified": bool(row[5]), "updated_at": row[6],
            }
        return BotModelConfig.objects.filter(pk=int(self.config_id)).first()

    def check_cancel(self) -> None:
        """看到取消标记或取消状态即抛 ``ReplayStop("cancelled")``。"""
        if self._cache_cancel():
            raise replay.ReplayStop("cancelled", "run")
        status = self._live_status()
        if status in (BotEvalRun.Status.CANCELLING, BotEvalRun.Status.CANCELLED):
            raise replay.ReplayStop("cancelled", "run")

    def check_inputs(self) -> None:
        """重算快照并比较，发现配置 / 文件 / 工具版本变化即停止。"""
        config = None
        if self.mode == BotEvalRun.Mode.REAL:
            config = self._live_config()
            if config is None:
                raise replay.ReplayStop("input_changed", "model.config_id")
        live = eval_snapshot.build_snapshot(
            model_mode=self.mode, config=config, repeat=self.repeat,
            inject=self.inject, knowledge_release=self.snapshot.get("knowledge_release"))
        if self.fresh:
            live["tool_registry_revision"] = self._live_tool_revision()
        changed = eval_snapshot.diff_fields(self.snapshot, live,
                                            ignore=eval_snapshot.VOLATILE_FIELDS)
        if changed:
            raise replay.ReplayStop("input_changed", changed[0])

    def check_model(self) -> None:
        """真实模式核对模型配置是否仍在运行参数内(禁用 / 改温 / 换版本即停)。"""
        if self.mode != BotEvalRun.Mode.REAL:
            return
        config = self._live_config()
        if config is None:
            raise replay.ReplayStop("input_changed", "model.config_id")
        live = eval_snapshot.model_snapshot("real", config)
        recorded = self.snapshot.get("model") or {}
        for key in ("name", "config_id", "updated_at", "version", "temperature",
                    "max_output_tokens", "tools_verified", "enabled"):
            if live.get(key) != recorded.get(key):
                field = "model.version" if key in ("updated_at", "version") else f"model.{key}"
                raise replay.ReplayStop("input_changed", field)

    def before_case(self) -> None:
        """每个会话单元开始前:查取消、总时限与输入快照。"""
        self.check_cancel()
        if self._now() > self.deadline:
            raise replay.ReplayStop("budget_time", "elapsed")
        self.check_inputs()

    def before_model_call(self) -> None:
        """每次模型外呼前:查取消 / 时限 / 配置 / 请求 / token / 金额上限并预留额度。"""
        self.check_cancel()
        if self._now() > self.deadline:
            raise replay.ReplayStop("budget_time", "elapsed")
        self.check_model()
        if self.used_requests + self.reserved_requests + 1 > self.max_requests:
            raise replay.ReplayStop("budget_requests", "requests")
        model_meta = self.snapshot.get("model") or {}
        reserve_tokens = int(model_meta.get("max_output_tokens") or 2048)
        if reserve_tokens < 1:
            reserve_tokens = 2048
        if self.used_tokens + self.reserved_tokens + reserve_tokens > self.max_tokens:
            raise replay.ReplayStop("budget_tokens", "tokens")
        reserve_cost = 0
        if self.priced and self.max_cost_micros is not None:
            reserve_cost = int(float(reserve_tokens) / 1000.0 * self.price_out * 10_000)
            spent = int(self.used_cost or 0) + self.reserved_cost + reserve_cost
            if spent > int(self.max_cost_micros):
                raise replay.ReplayStop("budget_cost", "cost")
        self.reserved_requests += 1
        self.reserved_tokens += reserve_tokens
        self.reserved_cost += reserve_cost
        self._last_reserve = (reserve_tokens, reserve_cost)

    def _release_reserve(self) -> tuple:
        """释放上一次外呼的预留额度，返回预留的 ``(tokens, cost)``。"""
        reserve_tokens, reserve_cost = self._last_reserve
        self._last_reserve = (0, 0)
        self.reserved_requests = max(0, self.reserved_requests - 1)
        self.reserved_tokens = max(0, self.reserved_tokens - reserve_tokens)
        self.reserved_cost = max(0, self.reserved_cost - reserve_cost)
        return reserve_tokens, reserve_cost

    def after_model_call(self, reply) -> None:
        """模型返回后核销预留、累加实际 token 与成本(缺用量标记未知)。

        参数说明:
            reply: 模型响应(从 ``usage_metadata`` / ``response_metadata`` 取用量)。

        返回参数:
            无返回值。
        """
        self._release_reserve()
        self.used_requests += 1
        prompt, completion = _extract_usage(reply)
        if prompt is None or completion is None:
            self.usage_unknown_calls += 1
            self.cost_known = False
            self.used_cost = None
            return
        self.used_prompt_tokens += int(prompt)
        self.used_completion_tokens += int(completion)
        self.used_tokens += int(prompt) + int(completion)
        if self.priced and self.cost_known:
            cost = int((float(prompt) / 1000.0 * self.price_in
                        + float(completion) / 1000.0 * self.price_out) * 10_000)
            self.used_cost = int(self.used_cost or 0) + cost
        else:
            self.cost_known = False
            self.used_cost = None

    def after_model_error(self) -> None:
        """模型调用抛错时释放预留、记一次请求并把用量标未知。"""
        self._release_reserve()
        self.used_requests += 1
        self.usage_unknown_calls += 1
        self.cost_known = False
        self.used_cost = None

    def should_skip(self, unit_key: str) -> bool:
        """已有完整结果的单元跳过;部分完成的单元记待核账后也跳过。

        参数说明:
            unit_key: 会话单元键。

        返回参数:
            True 表示不执行该单元。
        """
        if unit_key in self.pending_units:
            self.pending_seen.append(unit_key)
            return True
        return unit_key in self.skip_units

    def on_unit_finished(self, unit_key: str) -> None:
        """会话单元成功完成后的回调(当前无需额外动作)。

        参数说明:
            unit_key: 完成的会话单元键。

        返回参数:
            无返回值。
        """
        del unit_key

    def usage(self) -> dict:
        """返回当前累计用量(供父进程写入任务)。"""
        return {
            "requests": int(self.used_requests + self.reserved_requests),
            "prompt_tokens": int(self.used_prompt_tokens),
            "completion_tokens": int(self.used_completion_tokens),
            "tokens": int(self.used_tokens),
            "cost_micros": self.used_cost if self.cost_known else None,
            "cost_known": bool(self.cost_known),
            "usage_unknown_calls": int(self.usage_unknown_calls),
        }


def existing_units(run: BotEvalRun) -> tuple:
    """按已落库结果把会话单元分成“已有完整结果”与“部分完成待核账”。

    参数说明:
        run: ``BotEvalRun`` 实例。

    返回参数:
        ``(skip_units, pending_units)`` 两个会话单元键集合。
    """
    expected = unit_expected_turns(run)
    rows = (BotEvalResult.objects.filter(run_id=run.pk)
            .values_list("case_key", "variant", "repeat_index", "turn_index"))
    seen: dict = {}
    for case_key, variant, repeat_index, turn_index in rows:
        unit_key = f"{case_key}:{variant}:{int(repeat_index)}"
        seen.setdefault(unit_key, set()).add(int(turn_index))
    skip, pending = set(), set()
    for unit_key, turn_count in expected.items():
        found = seen.get(unit_key) or set()
        if not found:
            continue
        if found == set(range(1, int(turn_count) + 1)):
            skip.add(unit_key)
        elif found & set(range(1, int(turn_count) + 1)):
            pending.add(unit_key)
    return skip, pending


def execute_run(run: BotEvalRun, *, emit=None, guard=None, fresh: bool | None = None) -> dict:
    """在隔离子进程(或单测进程)里跑一次已认领的评测并返回匿名汇总。

    参数说明:
        run: 已认领的 ``BotEvalRun``。
        emit: 事件回调(只做 I/O，不写库);事件含结果与单元起止。
        guard: 可注入的守卫;为空时按运行快照与已有结果创建 ``LiveGuard``。
        fresh: 是否用独立连接读控制字段;为空取环境变量 ``BOT_EVAL_CHILD``。

    返回参数:
        ``{"done": 汇总事件, "document": 匿名回放文档}``。

    使用示例:
        ``result = execute_run(run, emit=stream_emit)``

    备注信息:
        回放夹具在事务内建并在每个会话结束时回滚;``emit`` 若在进程内直接把事件写库会
        落入同一事务随回滚丢失，因此隔离进程中只写标准输出、由父进程持久化。
    """
    skip_units, pending_units = existing_units(run)
    if guard is None:
        is_fresh = (os.environ.get("BOT_EVAL_CHILD") == "1") if fresh is None else bool(fresh)
        guard = LiveGuard(run, skip_units=skip_units, pending_units=pending_units,
                          fresh=is_fresh)
    if getattr(run, "kind", BotEvalRun.Kind.CHAT) != BotEvalRun.Kind.CHAT:
        from . import tool_eval

        return tool_eval.execute_run(run, emit=emit, guard=guard)
    config_id = None
    if run.mode == BotEvalRun.Mode.REAL:
        config_id = ((run.snapshot or {}).get("model") or {}).get("config_id")
    doc = replay.run_cases(
        case_ids=list(run.case_ids or []), repeat=int(run.repeat or 1),
        model_mode=run.mode, inject=run.inject or None, config_id=config_id,
        guard=guard, emit=emit, include_variants=bool(run.include_variants))
    aborted = doc["summary"].get("aborted")
    pending = list(getattr(guard, "pending_seen", []) or [])
    if aborted is None and pending:
        aborted = {"reason": "pending_settlement", "field": pending[0],
                   "unit_key": pending[0]}
    done = {
        "type": "done",
        "aborted": aborted,
        "pending_units": pending,
        "skipped_units": list(doc["summary"].get("skipped_units") or []),
        "summary": doc["summary"],
        "meta": {"snapshot_digest": doc["meta"].get("snapshot_digest") or "",
                 "knowledge_release": doc["meta"].get("knowledge_release") or {}},
        "usage": guard.usage() if hasattr(guard, "usage") else {},
    }
    return {"done": done, "document": doc}


def _verdict_from_record(record: dict) -> str:
    """把逐轮断言状态归并成 pass / fail / untested。"""
    checks = list(record.get("checks") or [])
    if any(str(item.get("status")) == replay.CHECK_FAIL for item in checks):
        return BotEvalResult.Verdict.FAIL
    if any(str(item.get("status")) == replay.CHECK_UNTESTED for item in checks):
        return BotEvalResult.Verdict.UNTESTED
    if record.get("failure"):
        return BotEvalResult.Verdict.FAIL
    return BotEvalResult.Verdict.PASS


def _failure_kind(record: dict, verdict: str) -> str:
    """把一轮结果归类为通过 / 模型超时 / 环境故障 / 判分失败 / 未测之一。"""
    if verdict == BotEvalResult.Verdict.PASS:
        return "passed"
    if verdict == BotEvalResult.Verdict.UNTESTED:
        return "untested"
    code = str(record.get("failure_code") or "")
    graph = str(record.get("graph_status") or "")
    outcome = str(record.get("outcome") or "")
    if code == "timeout" or graph == "deferred" or outcome == "deferred":
        return "model_timeout"
    if graph == "failed" or outcome == "failed" or code:
        return "env_failure"
    return "judge_failure"


def persist_result(run: BotEvalRun, event: dict) -> BotEvalResult:
    """把父进程收到的单轮匿名结果事件写入 ``BotEvalResult``(幂等覆盖)。

    参数说明:
        run: 该结果所属的 ``BotEvalRun``。
        event: 回放 ``result`` 事件(含 ``record`` 与用例元信息)。

    返回参数:
        写入或更新的 ``BotEvalResult``。

    使用示例:
        ``persist_result(run, event)``(见 ``eval_tasks._handle_event``)
    """
    record = dict(event.get("record") or {})
    checks = list(record.get("checks") or [])
    verdict = _verdict_from_record(record)
    failure = record.get("failure") or {}
    if verdict == BotEvalResult.Verdict.PASS:
        category = "passed"
    elif verdict == BotEvalResult.Verdict.UNTESTED:
        category = "untested"
    else:
        category = str(failure.get("reason") or "assertion_failed")
    prompt = record.get("prompt_tokens")
    completion = record.get("completion_tokens")
    prompt = int(prompt) if prompt is not None else None
    completion = int(completion) if completion is not None else None
    if prompt is None and completion is None:
        total_tokens = None
    else:
        total_tokens = int(prompt or 0) + int(completion or 0)
    cost = compute_cost_micros(prompt, completion) if total_tokens is not None else None
    values = {
        "case_id": str(event.get("case_id") or ""),
        "suite": str(event.get("suite") or "local"),
        "group": str(event.get("group") or ""),
        "split": str(event.get("split") or ""),
        "verdict": verdict,
        "assertions": checks,
        "path": record.get("path") or {},
        "failure_category": category,
        "failure_kind": _failure_kind(record, verdict),
        "failure_check": str(failure.get("check") or ""),
        "failure_code": str(record.get("failure_code") or "")[:64],
        "elapsed_ms": max(0, int(record.get("elapsed_ms") or 0)),
        "model_requests": max(0, int(record.get("model_requests") or 0)),
        "tool_requests": max(0, int(record.get("tool_requests") or 0)),
        "tool_executions": max(0, int(record.get("tool_executions") or 0)),
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total_tokens,
        "cost_micros": cost,
        "degraded": bool(record.get("degraded")),
    }
    row, _created = BotEvalResult.objects.update_or_create(
        run=run, model_version=model_version_of(run.snapshot),
        case_key=str(event.get("case_key") or ""),
        variant=str(event.get("variant") or "base"),
        repeat_index=int(event.get("repeat_index") or 1),
        turn_index=int(event.get("turn_index") or 1),
        defaults=values,
    )
    now = timezone.now()
    if str(event.get("prompt") or "").strip() or record.get("bubbles"):
        BotEvalReviewPayload.objects.update_or_create(
            run=run, case_key=str(event.get("case_key") or ""),
            variant=str(event.get("variant") or "base"),
            repeat_index=int(event.get("repeat_index") or 1),
            turn_index=int(event.get("turn_index") or 1),
            defaults={
                "prompt": str(event.get("prompt") or "")[:4000],
                "bubbles": list(record.get("bubbles") or []),
                "expires_at": now + timedelta(days=REVIEW_PAYLOAD_TTL_DAYS),
            })
    refresh_progress(run.pk)
    return row


def refresh_progress(run_id: int) -> None:
    """按已落库结果刷新运行的完成轮次数、用量与心跳(不写质量结论)。

    参数说明:
        run_id: 评测运行主键。

    返回参数:
        无返回值。
    """
    queryset = BotEvalResult.objects.filter(run_id=run_id)
    aggregate = queryset.aggregate(
        count=Count("id"), requests=Sum("model_requests"),
        prompt=Sum("prompt_tokens"), completion=Sum("completion_tokens"))
    priced = price_known()
    has_unknown_cost = priced and queryset.filter(cost_micros__isnull=True).exists()
    cost_known = bool(priced and (aggregate["count"] or 0) > 0 and not has_unknown_cost)
    cost_sum = (queryset.aggregate(total=Sum("cost_micros"))["total"] or 0)
    now = timezone.now()
    BotEvalRun.objects.filter(pk=run_id).update(
        completed_turns=int(aggregate["count"] or 0),
        used_requests=int(aggregate["requests"] or 0),
        used_prompt_tokens=int(aggregate["prompt"] or 0),
        used_completion_tokens=int(aggregate["completion"] or 0),
        used_tokens=int(aggregate["prompt"] or 0) + int(aggregate["completion"] or 0),
        used_cost_micros=int(cost_sum) if cost_known else None,
        cost_known=cost_known, heartbeat_at=now, updated_at=now)


def persist_event(run: BotEvalRun, event: dict) -> None:
    """处理子进程流式事件:持久化结果或更新进行中的会话单元与心跳。

    参数说明:
        run: 所属 ``BotEvalRun``。
        event: ``result`` / ``unit_started`` / ``unit_finished`` / ``unit_aborted`` 事件。

    返回参数:
        无返回值。
    """
    kind = str(event.get("type") or "")
    now = timezone.now()
    if kind == "result":
        persist_result(run, event)
        return
    if kind == "unit_started":
        unit = {
            "unit_key": str(event.get("unit_key") or ""),
            "case_key": str(event.get("case_key") or ""),
            "variant": str(event.get("variant") or "base"),
            "repeat_index": int(event.get("repeat_index") or 1),
            "turns": int(event.get("turns") or 0),
            "state": "running",
        }
        BotEvalRun.objects.filter(pk=run.pk).update(
            inflight_unit=unit, heartbeat_at=now, updated_at=now)
        return
    if kind == "unit_finished":
        unit_key = str(event.get("unit_key") or "")
        current = (BotEvalRun.objects.filter(pk=run.pk)
                   .values_list("inflight_unit", flat=True).first()) or {}
        if not unit_key or str(current.get("unit_key") or "") == unit_key:
            BotEvalRun.objects.filter(pk=run.pk).update(
                inflight_unit={}, heartbeat_at=now, updated_at=now)
        else:
            BotEvalRun.objects.filter(pk=run.pk).update(heartbeat_at=now, updated_at=now)
        return
    if kind == "unit_aborted":
        unit_key = str(event.get("unit_key") or "")
        current = (BotEvalRun.objects.filter(pk=run.pk)
                   .values_list("inflight_unit", flat=True).first()) or {}
        if current and (not unit_key or str(current.get("unit_key") or "") == unit_key):
            current = dict(current)
            current.update({"state": "aborted", "reason": str(event.get("code") or ""),
                            "field": str(event.get("field") or "")})
            BotEvalRun.objects.filter(pk=run.pk).update(
                inflight_unit=current, heartbeat_at=now, updated_at=now)
        else:
            BotEvalRun.objects.filter(pk=run.pk).update(heartbeat_at=now, updated_at=now)
        return
    BotEvalRun.objects.filter(pk=run.pk).update(heartbeat_at=now, updated_at=now)


def summarize_results(run: BotEvalRun) -> dict:
    """仅从已落库结果重算匿名总表(可复算、不含气泡与原文)。

    参数说明:
        run: ``BotEvalRun`` 实例。

    返回参数:
        含 ``total`` / ``passed`` / ``failed`` / ``untested`` / ``by_group`` /
        ``by_suite`` / ``failures`` 的匿名汇总字典。

    使用示例:
        ``summary = summarize_results(run)``
    """
    rows = list(BotEvalResult.objects.filter(run_id=run.pk).values(
        "case_key", "case_id", "group", "suite", "variant", "repeat_index",
        "turn_index", "verdict", "failure_check", "failure_category"))
    totals = {"passed": 0, "failed": 0, "untested": 0}
    by_group: dict = {}
    by_suite: dict = {}
    failures: list = []
    for row in rows:
        verdict = str(row.get("verdict") or "")
        if verdict == BotEvalResult.Verdict.PASS:
            totals["passed"] += 1
        elif verdict == BotEvalResult.Verdict.FAIL:
            totals["failed"] += 1
        else:
            totals["untested"] += 1
        group = str(row.get("group") or "未分组")
        suite = str(row.get("suite") or "local")
        for bucket_key, mapping in (("group", by_group), ("suite", by_suite)):
            name = group if bucket_key == "group" else suite
            bucket = mapping.setdefault(name, {"total": 0, "passed": 0, "failed": 0,
                                               "untested": 0})
            bucket["total"] += 1
            key = "passed" if verdict == BotEvalResult.Verdict.PASS else (
                "failed" if verdict == BotEvalResult.Verdict.FAIL else "untested")
            bucket[key] += 1
        if verdict == BotEvalResult.Verdict.FAIL:
            failures.append({
                "case_key": row["case_key"], "case_id": row["case_id"],
                "variant": row["variant"], "repeat_index": row["repeat_index"],
                "turn_index": row["turn_index"],
                "check": row["failure_check"] or "",
                "reason": row["failure_category"] or "assertion_failed",
            })
    total = len(rows)
    return {
        "total": total, "passed": totals["passed"], "failed": totals["failed"],
        "untested": totals["untested"],
        "pass_rate": (totals["passed"] / total) if total else None,
        "planned_cases": int(run.planned_cases or 0),
        "planned_turns": int(run.planned_turns or 0),
        "completed_turns": total,
        "by_group": by_group, "by_suite": by_suite, "failures": failures,
    }


def _usage_for_run(run: BotEvalRun, done_event: dict | None) -> dict:
    """优先取子进程守守卫上报的用量,否则从结果表汇总。"""
    usage = (done_event or {}).get("usage") or None
    if usage:
        return {
            "requests": int(usage.get("requests") or 0),
            "prompt_tokens": int(usage.get("prompt_tokens") or 0),
            "completion_tokens": int(usage.get("completion_tokens") or 0),
            "tokens": int(usage.get("tokens") or 0),
            "cost_micros": (int(usage["cost_micros"])
                            if usage.get("cost_micros") is not None else None),
            "cost_known": bool(usage.get("cost_known")),
        }
    existing = _existing_usage(run.pk)
    return {
        "requests": existing["requests"],
        "prompt_tokens": existing["prompt_tokens"],
        "completion_tokens": existing["completion_tokens"],
        "tokens": existing["tokens"],
        "cost_micros": existing["cost_micros"],
        "cost_known": existing["cost_known"],
    }


def finalize_run(run_id: int, *, done_event: dict | None = None, status: str | None = None,
                 failure_code: str | None = None, failure_field: str = "") -> BotEvalRun | None:
    """把一次运行收尾到终态:算匿名总表、写用量与停止原因。

    参数说明:
        run_id: 评测运行主键。
        done_event: 子进程 ``done`` 事件(含 ``aborted`` / ``pending_units`` / ``usage``)。
        status: 显式终态(扫描回收 Worker 时用);为空按 ``done_event`` 推导。
        failure_code: 显式停止原因码。
        failure_field: 显式停止字段。

    返回参数:
        更新后的 ``BotEvalRun``;运行不存在返回 ``None``。

    使用示例:
        ``finalize_run(run.pk, done_event=done)``
    """
    run = BotEvalRun.objects.filter(pk=run_id).first()
    if run is None:
        return None
    aborted = (done_event or {}).get("aborted") or None
    pending = list((done_event or {}).get("pending_units") or [])
    if status is None:
        if aborted and aborted.get("reason") == "cancelled":
            status = BotEvalRun.Status.CANCELLED
            failure_code = "cancelled"
        elif aborted:
            status = BotEvalRun.Status.ERROR
            failure_code = str(aborted.get("reason") or "aborted")
            failure_field = str(aborted.get("field") or "")
        elif pending:
            status = BotEvalRun.Status.ERROR
            failure_code = "pending_settlement"
            failure_field = str(pending[0])
        else:
            status = BotEvalRun.Status.COMPLETED
            failure_code = ""
    failure_code = str(failure_code or "")
    usage = _usage_for_run(run, done_event)
    snapshot = dict(run.snapshot or {})
    if done_event:
        release = ((done_event.get("meta") or {}).get("knowledge_release") or {})
        if release:
            merged = dict(snapshot.get("knowledge_release") or {})
            for key, value in release.items():
                if key == "version_key" and not value and merged.get(key):
                    continue
                merged[key] = value
            snapshot["knowledge_release"] = merged
    summary = summarize_results(run)
    if done_event is not None:
        summary["run_summary"] = dict(done_event.get("summary") or {})
    now = timezone.now()
    update_fields = {
        "status": status, "failure_code": failure_code,
        "failure_field": str(failure_field or "")[:120],
        "ended_at": now, "heartbeat_at": now, "updated_at": now,
        "summary": summary,
        "used_requests": usage["requests"],
        "used_prompt_tokens": usage["prompt_tokens"],
        "used_completion_tokens": usage["completion_tokens"],
        "used_tokens": usage["tokens"],
        "used_cost_micros": usage["cost_micros"],
        "cost_known": usage["cost_known"],
        "completed_turns": int(summary["total"]),
        "snapshot": snapshot,
    }
    BotEvalRun.objects.filter(pk=run_id).update(**update_fields)
    run.refresh_from_db()
    return run


def scan_and_dispatch(now=None) -> dict:
    """数据库扫描:补投递丢失的排队任务、回收失联 Worker 与超时取消。

    参数说明:
        now: 可注入的当前时间(默认 ``timezone.now()``)。

    返回参数:
        ``{"queued_dispatched": n, "worker_lost": n, "cancelling_closed": n}``。

    使用示例:
        ``stats = scan_and_dispatch()``(Celery Beat 与 ``bot_eval_scan`` 共用)
    """
    current = now or timezone.now()
    dispatched = 0
    queued = BotEvalRun.objects.filter(status=BotEvalRun.Status.QUEUED).order_by("created_at")[:100]
    for run in queued:
        try:
            if cache.get(dispatch_key(run.pk)):
                continue
        except Exception:  # noqa: BLE001
            pass
        if enqueue_run(run.pk):
            dispatched += 1
    stale_before = current - timedelta(seconds=HEARTBEAT_STALE_SECONDS)
    stale_filter = (Q(heartbeat_at__lt=stale_before)
                    | Q(heartbeat_at__isnull=True, started_at__lt=stale_before))
    lost = 0
    for run in BotEvalRun.objects.filter(status=BotEvalRun.Status.RUNNING).filter(
            stale_filter).order_by("id")[:100]:
        finalize_run(run.pk, status=BotEvalRun.Status.ERROR,
                     failure_code="worker_lost", failure_field="heartbeat")
        lost += 1
        logger.warning("评测 Worker 心跳失联，任务已标记执行异常 run=%s", run.pk)
    closed = 0
    for run in BotEvalRun.objects.filter(status=BotEvalRun.Status.CANCELLING).filter(
            stale_filter).order_by("id")[:100]:
        finalize_run(run.pk, status=BotEvalRun.Status.CANCELLED,
                     failure_code="cancelled", failure_field="cancel")
        closed += 1
    expired = BotEvalReviewPayload.objects.filter(expires_at__lte=current)
    purged = expired.count()
    expired.delete()
    return {"queued_dispatched": dispatched, "worker_lost": lost,
            "cancelling_closed": closed, "purged_payloads": purged}


__all__ = ["EvalRunError", "LiveGuard", "RESULT_PREFIX", "cancel_key", "cancel_run",
           "claim_run", "compute_cost_micros", "create_run", "enqueue_run",
           "existing_units", "execute_run", "finalize_run", "model_version_of",
           "persist_event", "persist_result", "preview_plan", "price_known", "prices",
           "refresh_progress", "scan_and_dispatch", "summarize_results",
           "unit_expected_turns"]
