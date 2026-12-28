"""工具执行与运行记录:超时 / 结果大小上限、原子认领、落 ``BotToolRun`` 与保留期清理。

设计要点:
    - 执行前先 ``claim_step``:靠 ``(turn, step)`` 联合唯一建行,撞约束就是重复投递,不再执行;
    - 执行结果只给当次任务回填给模型,``BotToolRun`` 只存状态、耗时、错误类别与用量,
      **不存参数与结果**;日志只留追踪 ID、版本、耗时与原因码;
    - 失败 / 超时 / 结果过大只返回固定兜底文案,参数与内部错误永远不当气泡。
"""

import json
import logging
import time
from dataclasses import dataclass, field

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone as dj_timezone

from .gateway import _check_object
from .registry import (ERR_EXECUTION_FAILED, ERR_INVALID_OUTPUT, ERR_RESULT_TOO_LARGE,
                       ERR_TIMEOUT, ERR_UNKNOWN_TOOL, POLICY_VERSION, ToolError, result_text)

logger = logging.getLogger(__name__)


@dataclass
class ExecutionResult:
    """一次工具执行的结果(值只在当次任务内传递,不落库)。

    Attributes:
        ok: 是否成功。
        value: 成功时的输出字典(对 date_diff 是 ``{"days": N, "start": ..., "end": ...}``)。
        error_category: 失败类别。
        latency_ms: 执行耗时(毫秒)。
        result_tokens: 结果的估算 token 数。
        timeout: 是否因超时失败。
    """

    ok: bool
    value: dict = field(default_factory=dict)
    error_category: str = ""
    latency_ms: int = 0
    result_tokens: int = 0
    timeout: bool = False


def execute(spec, arguments: dict, *, timeout_seconds: float | None = None,
            run=None) -> ExecutionResult:
    """执行一个已通过网关校验的工具并复查输出。

    参数说明:
        spec: 登记项。
        arguments: 已经归一并通过校验的参数。
        timeout_seconds: 本次允许的执行秒数;为空取 ``spec.timeout_seconds``。
        run: 远程执行必须提供已认领的步骤。

    返回参数:
        ``ExecutionResult``;失败时带错误类别,绝不带异常响应体。

    使用示例:
        ``result = execute(spec, checked.arguments, timeout_seconds=5.0)``

    备注信息:
        纯函数无法中途打断,超时按「返回时已超限」判定后丢弃结果;异常只记类型名。
    """
    from ..prompts import estimate_tokens

    limit = float(timeout_seconds if timeout_seconds is not None else spec.timeout_seconds)
    if limit <= 0:
        return ExecutionResult(False, error_category=ERR_TIMEOUT, timeout=True)
    started = time.monotonic()
    try:
        if spec.executor_type == "local":
            if spec.executor is None:
                raise ToolError(ERR_UNKNOWN_TOOL)
            value = spec.executor(arguments)
        elif spec.executor_type == "mcp" and run is not None:
            from ...mcp import resilience

            value = resilience.execute(run, spec, arguments, started + limit)
        else:
            raise ToolError("mcp_denied")
    except ToolError as exc:
        elapsed = int((time.monotonic() - started) * 1000)
        return ExecutionResult(False, error_category=str(exc.category or ERR_EXECUTION_FAILED),
                               latency_ms=elapsed, timeout=exc.category == ERR_TIMEOUT)
    except Exception as exc:  # noqa: BLE001  工具故障不能把整轮打挂
        elapsed = int((time.monotonic() - started) * 1000)
        logger.warning("工具执行异常 tool=%s version=%s err=%s",
                       spec.name, spec.version, type(exc).__name__)
        return ExecutionResult(False, error_category=ERR_EXECUTION_FAILED, latency_ms=elapsed)
    elapsed_seconds = time.monotonic() - started
    elapsed = int(elapsed_seconds * 1000)
    if elapsed_seconds > limit:
        return ExecutionResult(False, error_category=ERR_TIMEOUT, latency_ms=elapsed,
                               timeout=True)
    if not isinstance(value, dict):
        return ExecutionResult(False, error_category=ERR_INVALID_OUTPUT, latency_ms=elapsed)
    if spec.executor_type == "mcp":
        # 远程结果原样交给模型：不做输出 Schema 校验，也不按 token 截断。
        tokens = estimate_tokens(result_text(value))
        return ExecutionResult(True, value=value, latency_ms=elapsed, result_tokens=tokens)
    error = _check_object(spec.output_schema, value)
    if error:
        return ExecutionResult(False, error_category=ERR_INVALID_OUTPUT, latency_ms=elapsed)
    text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    tokens = estimate_tokens(text)
    cap = int(getattr(settings, "BOT_TOOL_RESULT_MAX_TOKENS", 600))
    if spec.max_result_tokens:
        cap = min(cap, int(spec.max_result_tokens))
    if tokens > cap:
        return ExecutionResult(False, error_category=ERR_RESULT_TOO_LARGE,
                               latency_ms=elapsed, result_tokens=tokens)
    return ExecutionResult(True, value=value, latency_ms=elapsed, result_tokens=tokens)


def claim_step(turn, *, step: int = 1, tool_name: str = "", tool_version: str = "",
               definition_tokens: int = 0) -> tuple:
    """原子认领一个 ``(turn, step)`` 步骤(执行前调用)。

    参数说明:
        turn: ``BotTurn`` 实例。
        step: 本轮从 1 递增的步骤号。
        tool_name: 工具名(未登记名截断到 64 字符,不存参数)。
        tool_version: 工具版本与策略版本(为空时写 ``unknown``)。
        definition_tokens: 本轮工具定义的估算 token 数。

    返回参数:
        ``(BotToolRun 或 None, 状态)``:成功时状态为 ``claimed``;失败时返回已有行的状态。

    使用示例:
        ``run, state = claim_step(turn, tool_name="date_diff", tool_version="1")``
    """
    from ...models import BotToolRun

    try:
        with transaction.atomic():
            run = BotToolRun.objects.create(
                turn=turn,
                step=int(step),
                tool_name=str(tool_name or "unknown")[:64],
                tool_version=str(tool_version or "unknown")[:16],
                policy_version=POLICY_VERSION[:32],
                status=BotToolRun.Status.RUNNING,
                definition_tokens=int(definition_tokens or 0),
            )
        return run, "claimed"
    except IntegrityError:
        existing = BotToolRun.objects.filter(turn=turn, step=int(step)).first()
        return None, (str(existing.status) if existing is not None else "duplicate")


def finish_step(run, *, status: str, error_category: str = "", latency_ms: int = 0,
                queue_ms: int = 0, result_tokens: int = 0) -> None:
    """把认领到的步骤落到终态(只写状态与用量,不写参数 / 结果)。

    参数说明:
        run: ``claim_step`` 返回的 ``BotToolRun``。
        status: 终态(``BotToolRun.Status`` 之一)。
        error_category: 失败 / 拒绝时的类别短码;成功留空。
        latency_ms: 执行耗时(毫秒)。
        queue_ms: 从网关收到到开始执行的排队毫秒数。
        result_tokens: 结果估算 token 数。

    返回参数:
        无返回值。

    使用示例:
        ``finish_step(run, status=BotToolRun.Status.SUCCEEDED, latency_ms=2)``
    """
    run.status = status
    run.error_category = str(error_category or run.error_category or "")[:32]
    run.latency_ms = max(0, int(latency_ms or 0))
    run.queue_ms = max(0, int(queue_ms or 0))
    run.result_tokens = max(0, int(result_tokens or 0))
    run.save(update_fields=["status", "error_category", "latency_ms", "queue_ms",
                            "result_tokens", "updated_at", "executor_type", "server_key",
                            "cache_hit", "fallback_type"])
    if run.executor_type == "mcp":
        from config import metrics

        metrics.BOT_MCP_SECONDS.labels(run.server_key, status).observe(run.latency_ms / 1000)
        for event in ("cache_hit" if run.cache_hit else "", run.fallback_type,
                      run.error_category if run.error_category in {"mcp_open", "mcp_rate", "mcp_busy"} else ""):
            if event:
                metrics.BOT_MCP_EVENTS.labels(run.server_key, event).inc()
    logger.info("工具步骤 turn=%s step=%s tool=%s version=%s policy=%s status=%s "
                "latency_ms=%s queue_ms=%s reason=%s",
                run.turn_id, run.step, run.tool_name, run.tool_version, run.policy_version,
                run.status, run.latency_ms, run.queue_ms, run.error_category or "-")


def looks_like_tool_call_text(raw: str) -> bool:
    """判断一段模型正文像不像「把工具调用当话说了出来」(只用于拦截,绝不解析执行)。

    参数说明:
        raw: 模型返回的正文或一条气泡。

    返回参数:
        True 表示文本里有 tool_calls / name+arguments 的调用形状。

    使用示例:
        ``if looks_like_tool_call_text(raw): 回固定兜底``
    """
    import re

    from ..prompts import parse_json_object

    text = str(raw or "")
    if re.search(r'"(?:tool_calls|arguments)"\s*:', text):
        return True
    payload = parse_json_object(text)
    if isinstance(payload, dict):
        if "tool_calls" in payload:
            return True
        if "name" in payload and "arguments" in payload:
            return True
    return False


def prune(dry_run: bool = False, days: int | None = None) -> int:
    """删除超过保留期的 ``BotToolRun`` 记录(默认 14 天)。

    参数说明:
        dry_run: True 时只统计不删除。
        days: 覆盖 ``BOT_TOOL_RETENTION_DAYS`` 的保留期(天)。

    返回参数:
        命中(或已删除)的行数。

    使用示例:
        ``deleted = prune()``(见 ``bot.tasks.prune_tool_runs``)

    备注信息:
        只删工具运行记录,不动 ``BotTurn``;保留期必须为正整数天,给 0 直接报错。
    """
    from datetime import timedelta

    from ...models import BotToolRun

    retention = int(days if days is not None
                    else getattr(settings, "BOT_TOOL_RETENTION_DAYS", 14))
    if retention <= 0:
        raise ValueError(f"保留期必须是正整数天,拿到 {retention}")
    cutoff = dj_timezone.now() - timedelta(days=retention)
    queryset = BotToolRun.objects.filter(created_at__lt=cutoff)
    if dry_run:
        return int(queryset.count())
    deleted, _ = queryset.delete()
    return int(deleted)
