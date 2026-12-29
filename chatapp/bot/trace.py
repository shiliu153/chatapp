"""搭子 P1-C 运行追踪：元数据采集、阶段耗时与 14 天清理。

设计要点:
    1. **只存元数据**:每轮一条 ``BotTurnTrace``,事件只含阶段、结果、耗时与受控枚举 /
       数值(模型名、token 数、工具名、错误类别),不存用户原文、模型正文、提示全文、
       工具参数或结果、异常正文;
    2. **匿名追踪号**:``trace_id`` 随机生成、不含用户与绑定信息;只在受控 Ops 明细中
       查询,不进入日志、指标标签或导出;
    3. **一轮一条**:重试 / 续发向同一行追加事件并刷新终态;首次排队、首次确认发送、
       最后确认发送与异步抽取分别留字段,模拟 IM 耗时只代表服务端调用;
    4. **清理与注销联动**:``BotTurnTrace.turn`` 外键 CASCADE,轮次清理 / 账号注销时
       一并删除;超过 ``BOT_TRACE_RETENTION_DAYS`` (默认 14 天)由任务定时删除。

关联文档:
    - P1 方案:agent-audit/2026-12-28-agent-p1-evaluation-ops-plan.md(§3.3、§6)

文件信息:
    文件名称          bot/trace.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-29        shiliu153          P1-C 运行追踪采集、阶段耗时与追踪号
"""

import logging
import secrets
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar

from django.conf import settings
from django.utils import timezone

from .models import (BotInboundEvent, BotToolRun, BotTurn, BotTurnDelivery,
                     BotTurnTrace)

logger = logging.getLogger(__name__)

#: 阶段枚举(顺序即详情页展示与筛选项顺序)
TRACE_STAGES = (
    ("receive", "事件接收"),
    ("queue", "排队"),
    ("lock", "绑定锁等待"),
    ("attempt", "尝试"),
    ("guard", "安全判断"),
    ("context", "上下文"),
    ("memory", "记忆"),
    ("knowledge", "知识"),
    ("generate", "生成"),
    ("model", "模型调用"),
    ("route", "主备路由"),
    ("tool", "工具调用"),
    ("output", "输出检查"),
    ("check", "版本复核"),
    ("send", "发送"),
    ("confirm", "逐气泡确认"),
    ("extract", "异步抽取"),
    ("manual", "人工处置"),
    ("error", "异常中断"),
)
#: 阶段短码 → 中文标签
STAGE_LABELS = dict(TRACE_STAGES)
#: 图节点名 → 追踪阶段短码
NODE_STAGES = {
    "precheck": "guard",
    "load_context": "context",
    "retrieve_memory": "memory",
    "retrieve_knowledge": "knowledge",
    "compose": "context",
    "call_model": "model",
    "regenerate": "model",
    "gate_tool": "tool",
    "run_tool": "tool",
    "finalize": "output",
    "output_filter": "output",
    "commit_check": "check",
    "fixed_reply": "output",
}
#: 当前线程 / 任务内的追踪记录器(任务层与节点共用;无追踪时为 None)
_CURRENT = ContextVar("bot_turn_trace", default=None)


def retention_days() -> int:
    """返回追踪明细保留天数(默认 14,必须为正整数)。

    返回参数:
        ``BOT_TRACE_RETENTION_DAYS`` 的值。
    """
    value = int(getattr(settings, "BOT_TRACE_RETENTION_DAYS", 14))
    if value <= 0:
        raise ValueError(f"追踪保留期必须是正整数天,拿到 {value}")
    return value


def new_trace_id() -> str:
    """生成一个匿名追踪号(24 位十六进制随机串,不含用户或绑定信息)。

    返回参数:
        追踪号字符串。
    """
    return secrets.token_hex(12)


def format_stamp(value=None) -> str:
    """把时刻格式化为本地时间的可读毫秒字符串(事件时间线展示用)。

    参数说明:
        value: 时刻;为空取当前时间。

    返回参数:
        形如 ``2026-12-29 01:23:45.123`` 的字符串。
    """
    moment = value or timezone.now()
    if timezone.is_aware(moment):
        moment = timezone.localtime(moment)
    return moment.strftime("%Y-%m-%d %H:%M:%S.") + f"{moment.microsecond // 1000:03d}"


def _ms_since(started: float) -> int:
    """把单调时钟起点换算成非负毫秒数。"""
    return max(0, int((time.monotonic() - started) * 1000))


def _sanitize_meta(meta: dict) -> dict:
    """只保留可持久化的受控元数据(布尔 / 数值 / 截断短字符串)。"""
    clean = {}
    for key, value in (meta or {}).items():
        if value is None:
            continue
        if isinstance(value, bool):
            clean[str(key)[:32]] = value
        elif isinstance(value, int):
            clean[str(key)[:32]] = int(value)
        elif isinstance(value, float):
            clean[str(key)[:32]] = round(float(value), 3)
        elif isinstance(value, str):
            clean[str(key)[:32]] = value[:80]
    return clean


def stage_list(stages_text: str, extra: str = "") -> str:
    """维护逗号分隔且两端带逗号的阶段集合(便于按 ``,stage,`` 精确筛选)。

    参数说明:
        stages_text: 已有阶段集合文本。
        extra: 本次新增阶段短码。

    返回参数:
        规范化后的阶段集合字符串。
    """
    items = {part for part in str(stages_text or "").split(",") if part}
    if extra:
        items.add(str(extra))
    if not items:
        return ","
    return "," + ",".join(sorted(items)) + ","


class TraceRecorder:
    """一轮对话的追踪收集器:内存追加事件,收尾或关键节点落库。

    设计要点:
        1. 同一轮重试 / 续发复用同一行 ``BotTurnTrace``,只追加事件并刷新终态;
        2. 事件里的 ``meta`` 只放受控枚举与数值,绝不放正文 / 参数 / 异常文本;
        3. 任何写库异常只记日志,不影响回复主链路。
    """

    def __init__(self, turn, *, lock_wait_ms: int | None = None,
                 attempt_mode: str = ""):
        """加载或创建一轮的追踪行,并补记本次尝试的开始信息。

        参数说明:
            turn: ``BotTurn`` 实例。
            lock_wait_ms: 本次绑定锁等待毫秒数;直接调用时可空。
            attempt_mode: 尝试类型(``new`` / ``recovery`` / ``delivery``);为空自动判断。

        返回参数:
            无返回值(构造函数)。
        """
        self.turn_id = int(turn.pk)
        self._lock = threading.RLock()
        self._row_pk = None
        now = timezone.now()
        row = BotTurnTrace.objects.filter(turn_id=self.turn_id).first()
        if row is None:
            received_at = (
                BotInboundEvent.objects.filter(turn_id=self.turn_id)
                .order_by("received_at").values_list("received_at", flat=True).first()
            ) or getattr(turn, "created_at", None) or now
            queue_ms = max(0, int((now - received_at).total_seconds() * 1000))
            mode = attempt_mode or self._detect_mode(turn)
            row = BotTurnTrace.objects.create(
                trace_id=new_trace_id(), turn_id=self.turn_id,
                received_at=received_at, started_at=now,
                queue_ms=queue_ms,
                lock_wait_ms=(None if lock_wait_ms is None else max(0, int(lock_wait_ms))),
                model=str(getattr(turn, "model", "") or "")[:120],
                outcome=str(getattr(turn, "status", "") or BotTurn.Status.PENDING),
                events=[], stages=",",
            )
            events = []
        else:
            events = [item for item in (row.events or []) if isinstance(item, dict)]
            if row.lock_wait_ms is None and lock_wait_ms is not None:
                row.lock_wait_ms = max(0, int(lock_wait_ms))
                BotTurnTrace.objects.filter(pk=row.pk).update(
                    lock_wait_ms=row.lock_wait_ms, updated_at=now)
            mode = attempt_mode or self._detect_mode(turn)
        self._row_pk = row.pk
        self.trace_id = row.trace_id
        self.events = events
        self._stages = {part for part in str(row.stages or "").split(",") if part}
        self.received_at = row.received_at
        self.started_at = row.started_at or now
        self.queue_ms = int(row.queue_ms or 0)
        self.lock_wait_ms = row.lock_wait_ms
        self.generate_ms = int(row.generate_ms or 0)
        self.send_ms = int(row.send_ms or 0)
        self.model = str(row.model or "")
        self.model_calls = int(row.model_calls or 0)
        self.tool_calls = int(row.tool_calls or 0)
        self.failed_calls = int(row.failed_calls or 0)
        self.unknown_usage_calls = int(row.unknown_usage_calls or 0)
        self.switch_calls = int(row.switch_calls or 0)
        self.initial_failed_calls = self.failed_calls
        self.initial_unknown_usage_calls = self.unknown_usage_calls
        self.initial_switch_calls = self.switch_calls
        self.degraded = bool(row.degraded)
        self.degrade_reason = str(row.degrade_reason or "")
        if not events:
            self.record("receive", "ok", at=self.received_at)
            self.record("queue", "ok", duration_ms=self.queue_ms)
            if self.lock_wait_ms is not None:
                self.record("lock", "ok", duration_ms=int(self.lock_wait_ms))
        attempt = (int(getattr(turn, "retry_count", 0) or 0)
                   + int(getattr(turn, "delivery_retry_count", 0) or 0) + 1)
        self.record("attempt", "ok", attempt=attempt, mode=str(mode)[:16])
        self.flush()

    @staticmethod
    def _detect_mode(turn) -> str:
        """按轮次状态与投递记录自动判断本次尝试类型。"""
        if BotTurnDelivery.objects.filter(turn_id=turn.pk).exists():
            return "delivery"
        if (getattr(turn, "status", "") in (BotTurn.Status.DEFERRED,
                                             BotTurn.Status.GENERATING,
                                             BotTurn.Status.FAILED)
                or int(getattr(turn, "retry_count", 0) or 0) > 0):
            return "recovery"
        return "new"

    def record(self, stage: str, outcome: str = "ok", *,
               duration_ms: int | None = None, at=None, **meta) -> None:
        """追加一条受控事件并更新耗时 / 调用计数(不写库)。

        参数说明:
            stage: 阶段短码(见 ``TRACE_STAGES``)。
            outcome: 结果短码(``ok`` / ``fail`` / ``skipped`` / ``degraded`` 等)。
            duration_ms: 阶段耗时毫秒;可空。
            at: 事件时刻;为空取当前时间。
            **meta: 受控元数据(只保留布尔 / 数值 / 短字符串)。

        返回参数:
            无返回值。
        """
        with self._lock:
            code = str(stage or "unknown")[:24]
            result = str(outcome or "ok")[:24]
            event = {"at": format_stamp(at), "stage": code, "outcome": result}
            ms = None if duration_ms is None else max(0, int(duration_ms))
            if ms is not None:
                event["duration_ms"] = ms
            clean = _sanitize_meta(meta)
            if clean:
                event["meta"] = clean
            self.events.append(event)
            if len(self.events) > 200:
                self.events = self.events[-200:]
            self._stages.add(code)
            if code == "model":
                self.model_calls += 1
                if result == "fail":
                    self.failed_calls += 1
                if clean.get("usage_known") is False:
                    self.unknown_usage_calls += 1
                if clean.get("model"):
                    self.model = str(clean["model"])[:120]
            if code == "tool" and clean.get("phase") == "exec":
                self.tool_calls += 1
            if code == "generate" and ms is not None:
                self.generate_ms += ms
            if code == "send" and ms is not None:
                self.send_ms += ms
            if result == "degraded":
                self.degraded = True
                reason = str(clean.get("reason") or "degraded")
                if not self.degrade_reason:
                    self.degrade_reason = reason[:64]
            if clean.get("switch"):
                self.switch_calls += 1

    def flush(self, **extra) -> None:
        """把当前事件与聚合计数写回追踪行(不抛异常)。

        参数说明:
            **extra: 额外要写的字段(只由本模块传入受控字段)。

        返回参数:
            无返回值。
        """
        if self._row_pk is None:
            return
        with self._lock:
            payload = {
                "events": list(self.events),
                "stages": ("," + ",".join(sorted(self._stages)) + ","
                           if self._stages else ","),
                "queue_ms": int(self.queue_ms or 0),
                "lock_wait_ms": self.lock_wait_ms,
                "generate_ms": int(self.generate_ms or 0),
                "send_ms": int(self.send_ms or 0),
                "model": str(self.model or "")[:120],
                "model_calls": int(self.model_calls or 0),
                "tool_calls": int(self.tool_calls or 0),
                "failed_calls": int(self.failed_calls or 0),
                "unknown_usage_calls": int(self.unknown_usage_calls or 0),
                "switch_calls": int(self.switch_calls or 0),
                "degraded": bool(self.degraded),
                "degrade_reason": str(self.degrade_reason or "")[:64],
            }
            payload.update(extra)
            payload["updated_at"] = timezone.now()
            try:
                BotTurnTrace.objects.filter(pk=self._row_pk).update(**payload)
            except Exception:  # noqa: BLE001 追踪写库失败不影响主链路
                logger.warning("运行追踪落库失败 trace=%s", self.trace_id, exc_info=True)

    def finish(self) -> None:
        """按数据库最新轮次状态与投递记录刷新追踪终态并落库。

        返回参数:
            无返回值。
        """
        now = timezone.now()
        fresh = (BotTurn.objects.filter(pk=self.turn_id)
                 .values("status", "model", "failure_code", "failure_phase",
                         "skip_reason", "degraded", "partial_sent")
                 .first())
        if fresh is None:
            self.flush(finished_at=now)
            return
        rows = list(BotTurnDelivery.objects.filter(turn_id=self.turn_id)
                    .values("status", "sent_at"))
        sent_times = [item["sent_at"] for item in rows
                      if item["status"] == BotTurnDelivery.Status.SENT and item["sent_at"]]
        first_sent_at = min(sent_times) if sent_times else None
        confirmed_at = max(sent_times) if sent_times else None
        existing = (BotTurnTrace.objects.filter(pk=self._row_pk)
                    .values("extract_at", "extract_ms", "extract_outcome",
                            "extract_reason",
                            "received_at", "started_at")
                    .first() or {})
        received = existing.get("received_at") or self.received_at or self.started_at or now
        started = existing.get("started_at") or self.started_at or received
        total_ms = max(0, int((now - received).total_seconds() * 1000))
        failure_code = str(fresh.get("failure_code") or "")
        skip_reason = str(fresh.get("skip_reason") or "")
        degraded = bool(fresh.get("degraded"))
        reason = failure_code or skip_reason or self.degrade_reason
        if degraded and not reason:
            reason = "degraded"
        model = str(fresh.get("model") or self.model or "")[:120]
        outcome = str(fresh.get("status") or BotTurn.Status.PENDING)
        self.flush(
            received_at=received, started_at=started, finished_at=now,
            first_sent_at=first_sent_at, confirmed_at=confirmed_at,
            total_ms=total_ms, outcome=outcome, reason=reason[:64],
            failure_code=failure_code[:64],
            failure_phase=str(fresh.get("failure_phase") or "")[:32],
            skip_reason=skip_reason[:32],
            degraded=degraded,
            degrade_reason=(failure_code if degraded else self.degrade_reason)[:64],
            partial_sent=bool(fresh.get("partial_sent")),
            delivery_total=len(rows),
            delivery_confirmed=len(sent_times),
            model=model,
            extract_at=existing.get("extract_at"),
            extract_ms=existing.get("extract_ms"),
            extract_outcome=str(existing.get("extract_outcome") or ""),
            extract_reason=str(existing.get("extract_reason") or ""),
        )


def current():
    """返回当前线程 / 任务内的追踪记录器(没有时为 None)。

    返回参数:
        ``TraceRecorder`` 或 ``None``。
    """
    return _CURRENT.get()


@contextmanager
def using(recorder: TraceRecorder):
    """在 with 块内把 ``recorder`` 设为当前追踪记录器。

    参数说明:
        recorder: 追踪记录器。

    返回参数:
        上下文管理器(产出 ``recorder``)。
    """
    token = _CURRENT.set(recorder)
    try:
        yield recorder
    finally:
        _CURRENT.reset(token)


def record_stage(stage: str, outcome: str = "ok", *,
                 duration_ms: int | None = None, **meta) -> None:
    """往当前追踪记录器追加一条事件;没有追踪器时静默跳过。

    参数说明:
        stage: 阶段短码。
        outcome: 结果短码。
        duration_ms: 耗时毫秒。
        **meta: 受控元数据。

    返回参数:
        无返回值。
    """
    recorder = _CURRENT.get()
    if recorder is not None:
        recorder.record(stage, outcome, duration_ms=duration_ms, **meta)


def record_existing_event(turn_id: int, stage: str, outcome: str, *,
                          duration_ms: int | None = None, **meta) -> bool:
    """向已存在的追踪行追加一条事件(供异步抽取等独立任务使用)。

    参数说明:
        turn_id: 轮次主键。
        stage: 阶段短码。
        outcome: 结果短码。
        duration_ms: 耗时毫秒。
        **meta: 受控元数据。

    返回参数:
        True 表示写入了事件;False 表示没有对应追踪行。
    """
    row = BotTurnTrace.objects.filter(turn_id=int(turn_id)).first()
    if row is None:
        return False
    events = [item for item in (row.events or []) if isinstance(item, dict)]
    event = {"at": format_stamp(), "stage": str(stage)[:24],
             "outcome": str(outcome)[:24]}
    if duration_ms is not None:
        event["duration_ms"] = max(0, int(duration_ms))
    clean = _sanitize_meta(meta)
    if clean:
        event["meta"] = clean
    events.append(event)
    if len(events) > 200:
        events = events[-200:]
    BotTurnTrace.objects.filter(pk=row.pk).update(
        events=events, stages=stage_list(row.stages, stage),
        updated_at=timezone.now())
    return True


def record_extract(turn_id: int, outcome: str, duration_ms: int, *,
                   prompt_tokens: int = 0, completion_tokens: int = 0,
                   usage_known: bool = True, failed: bool = False,
                   reason: str = "") -> bool:
    """记录异步记忆抽取的阶段事件、耗时与 token 用量。

    参数说明:
        turn_id: 触发抽取的轮次主键。
        outcome: 抽取结果短码(``ok`` / ``empty`` / ``failed`` 等)。
        duration_ms: 抽取耗时毫秒。
        prompt_tokens: 抽取输入 token。
        completion_tokens: 抽取输出 token。
        usage_known: 上游是否返回了用量;False 计入未知用量调用。
        failed: 本次模型调用是否失败。
        reason: 失败原因短码(仅失败时有意义,如 ``timeout`` / ``invalid_json``)。

    返回参数:
        True 表示追踪行存在并已更新。
    """
    row = BotTurnTrace.objects.filter(turn_id=int(turn_id)).first()
    if row is None:
        return False
    events = [item for item in (row.events or []) if isinstance(item, dict)]
    meta = {"prompt_tokens": int(prompt_tokens or 0),
            "completion_tokens": int(completion_tokens or 0),
            "usage_known": bool(usage_known)}
    if reason:
        meta["reason"] = str(reason)[:24]
    event = {"at": format_stamp(), "stage": "extract", "outcome": str(outcome)[:24],
             "duration_ms": max(0, int(duration_ms)), "meta": _sanitize_meta(meta)}
    events.append(event)
    if len(events) > 200:
        events = events[-200:]
    now = timezone.now()
    BotTurnTrace.objects.filter(pk=row.pk).update(
        events=events, stages=stage_list(row.stages, "extract"),
        extract_at=now, extract_ms=max(0, int(duration_ms)),
        extract_outcome=str(outcome)[:24],
        extract_reason=str(reason or "")[:24],
        failed_calls=int(row.failed_calls or 0) + (1 if failed else 0),
        unknown_usage_calls=(int(row.unknown_usage_calls or 0)
                             + (1 if not usage_known else 0)),
        updated_at=now)
    return True


def _plain_number(value) -> int:
    """把 token / 计数等字段安全转成非负整数。"""
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _node_meta(node_name: str, state: dict, result, before_usage: dict) -> dict:
    """按节点名与执行前后状态提取受控事件元数据(含 outcome)。"""
    res = result if isinstance(result, dict) else {}
    meta = {}
    after = res.get("usage") if isinstance(res.get("usage"), dict) else None
    status = str(res.get("status") or "")
    failure = str(res.get("failure_code") or "")

    if node_name in ("call_model", "regenerate"):
        meta["node"] = node_name
        if after is not None:
            meta["model"] = str(after.get("model") or "")
            tokens_in = _plain_number(after.get("prompt_tokens")) - _plain_number(
                before_usage.get("prompt_tokens"))
            tokens_out = _plain_number(after.get("completion_tokens")) - _plain_number(
                before_usage.get("completion_tokens"))
            if tokens_in or tokens_out:
                meta["prompt_tokens"] = max(0, tokens_in)
                meta["completion_tokens"] = max(0, tokens_out)
            unknown_delta = (_plain_number(after.get("unknown_usage_calls"))
                             - _plain_number(before_usage.get("unknown_usage_calls")))
            meta["usage_known"] = unknown_delta <= 0
        if failure or status in ("deferred", "failed"):
            meta["outcome"] = "fail"
            meta["reason"] = failure
            meta["status"] = status
        else:
            meta["outcome"] = "ok"
        return meta

    if node_name == "gate_tool":
        meta["phase"] = "gate"
        summary = res.get("tool_run") if isinstance(res.get("tool_run"), dict) else {}
        step = res.get("tool_step") if isinstance(res.get("tool_step"), dict) else {}
        call = step.get("call") if isinstance(step, dict) else None
        tool_name = summary.get("name") or getattr(call, "name", "") or ""
        if tool_name:
            meta["name"] = str(tool_name)
        if summary:
            meta["status"] = str(summary.get("status") or "")
            meta["reason"] = str(summary.get("error_category") or "")
            meta["outcome"] = ("rejected" if summary.get("status") == "rejected"
                               else "fail")
        else:
            meta["outcome"] = "ok"
        return meta

    if node_name == "run_tool":
        meta["phase"] = "exec"
        summary = res.get("tool_run") if isinstance(res.get("tool_run"), dict) else {}
        if summary:
            for key in ("name", "version", "status", "error_category", "cache_hit",
                        "fallback_type", "executor_type", "latency_ms"):
                if summary.get(key) is not None:
                    meta[key] = summary.get(key)
            if summary.get("fallback_type") == "stale_cache":
                meta["outcome"] = "degraded"
                meta["reason"] = "stale_cache"
            elif str(summary.get("status") or "") == "succeeded":
                meta["outcome"] = "ok"
            else:
                meta["outcome"] = "fail"
                meta["reason"] = str(summary.get("error_category") or "")
        else:
            meta["outcome"] = "fail" if status in ("failed", "deferred") else "ok"
            if failure:
                meta["reason"] = failure
        return meta

    if res.get("degraded"):
        meta["outcome"] = "degraded"
        meta["reason"] = failure or str(res.get("degraded_code") or "degraded")
    elif failure or status in ("deferred", "failed"):
        meta["outcome"] = "fail"
        meta["reason"] = failure
        meta["status"] = status
    else:
        meta["outcome"] = "ok"
    if node_name == "precheck" and res.get("guard"):
        meta["guard"] = str(res.get("guard"))
    if node_name == "compose" and res.get("scenario"):
        meta["scenario"] = str(res.get("scenario"))
    if res.get("tool_run") and node_name not in ("gate_tool", "run_tool"):
        meta.setdefault("reason", str(res.get("tool_run", {}).get("error_category") or ""))
    return meta


def wrap_node(node_name: str, fn):
    """把图节点包装成自动记录阶段耗时的可调用对象(无追踪器时零改动)。

    参数说明:
        node_name: 图节点名(用于映射阶段与提取元数据)。
        fn: 原始节点可调用对象。

    返回参数:
        包装后的节点可调用对象(签名 ``fn(state)``)。
    """
    stage = NODE_STAGES.get(node_name, node_name)

    def wrapped(state):
        """执行原节点并记录阶段事件。"""
        recorder = state.get("trace") if isinstance(state, dict) else None
        if recorder is None:
            return fn(state)
        started = time.monotonic()
        before_usage = dict(state.get("usage") or {}) if isinstance(state, dict) else {}
        try:
            result = fn(state)
        except Exception as exc:
            recorder.record(stage, "fail", duration_ms=_ms_since(started),
                            node=node_name, error=type(exc).__name__)
            raise
        elapsed = _ms_since(started)
        meta = _node_meta(node_name, state if isinstance(state, dict) else {},
                          result, before_usage)
        outcome = str(meta.pop("outcome", "ok"))
        recorder.record(stage, outcome, duration_ms=elapsed, **meta)
        return result

    wrapped.__name__ = getattr(fn, "__name__", node_name)
    return wrapped


def finish_for_turn(turn_id: int) -> None:
    """为直接调用 ``run_turn`` 的调用方补记一次收尾(测试 / 兼容用)。

    参数说明:
        turn_id: 轮次主键。

    返回参数:
        无返回值。
    """
    row = BotTurnTrace.objects.filter(turn_id=int(turn_id)).first()
    if row is None:
        return
    recorder = TraceRecorder.__new__(TraceRecorder)
    recorder._lock = threading.RLock()
    recorder._row_pk = row.pk
    recorder.trace_id = row.trace_id
    recorder.turn_id = int(row.turn_id)
    recorder.events = list(row.events or [])
    recorder._stages = {part for part in str(row.stages or "").split(",") if part}
    recorder.received_at = row.received_at
    recorder.started_at = row.started_at
    recorder.queue_ms = int(row.queue_ms or 0)
    recorder.lock_wait_ms = row.lock_wait_ms
    recorder.generate_ms = int(row.generate_ms or 0)
    recorder.send_ms = int(row.send_ms or 0)
    recorder.model = str(row.model or "")
    recorder.model_calls = int(row.model_calls or 0)
    recorder.tool_calls = int(row.tool_calls or 0)
    recorder.failed_calls = int(row.failed_calls or 0)
    recorder.unknown_usage_calls = int(row.unknown_usage_calls or 0)
    recorder.switch_calls = int(row.switch_calls or 0)
    recorder.degraded = bool(row.degraded)
    recorder.degrade_reason = str(row.degrade_reason or "")
    recorder.finish()


__all__ = ["NODE_STAGES", "STAGE_LABELS", "TRACE_STAGES", "TraceRecorder",
           "current", "format_stamp", "new_trace_id", "record_existing_event",
           "record_extract", "record_stage", "retention_days", "stage_list",
           "using", "wrap_node"]
