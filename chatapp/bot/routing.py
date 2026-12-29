"""搭子 P1-E 主备模型路由:候选资格、启用开关与按配置熔断。

设计要点:
    1. **可关闭**:路由总开关是 ``BotModelRoute.mode``；``off`` 时 ``primary_config`` 回退
       现有默认配置，调用链也不读取或写入路由熔断状态，下一轮立即恢复原路径；
    2. **按用途区分**:聊天、记忆抽取、会话摘要各一行配置；首期只有聊天开放
       ``gray`` / ``all`` 实际切换，抽取与摘要可配置主用与备用但不会自动切换；
    3. **候选资格每次现算**:备用模型必须启用、健康、出站允许、数据处理范围包含用途、
       通过对应真实对话评测且评测快照与当前配置版本一致；需要工具时还必须已验证原生工具能力；
    4. **按配置分别熔断**:只统计可恢复故障（连接失败、超时、5xx、429），连续
       ``BOT_ROUTE_FAILURE_THRESHOLD`` 次后暂停该配置 ``BOT_ROUTE_COOLDOWN_SECONDS`` 秒；
       冷却结束的半开期只允许一个探测请求，成功后清零，失败则重新暂停；
    5. **评测锁定版本**:评测隔离子进程与回放上下文通过 ``evaluation_locked`` 关闭路由，
       被测模型配置不会被主备选择替换。

关联文档:
    - P1 方案:agent-audit/2026-12-28-agent-p1-evaluation-ops-plan.md(§8、§9)
    - 运维手册:docs/ops/bot-model.md

文件信息:
    文件名称          bot/routing.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-29        shiliu153          P1-E 主备模型候选资格、开关与按配置熔断
"""

import logging
import os
import time
from contextlib import contextmanager
from contextvars import ContextVar
from urllib.parse import urlsplit

from django.conf import settings
from django.core.cache import cache

from . import outbound, services
from .failures import FailureCode

logger = logging.getLogger(__name__)

#: 路由用途(与 ``BotModelRoute.Purpose`` 一致)
PURPOSE_CHAT = "chat"
PURPOSE_EXTRACT = "extract"
PURPOSE_SUMMARY = "summary"
PURPOSES = (PURPOSE_CHAT, PURPOSE_EXTRACT, PURPOSE_SUMMARY)
#: 首期开放主备切换的用途
SWITCHABLE_PURPOSES = frozenset({PURPOSE_CHAT})
#: 模型配置允许声明的数据处理范围
DATA_SCOPES = (PURPOSE_CHAT, PURPOSE_EXTRACT, PURPOSE_SUMMARY)
DEFAULT_DATA_SCOPE = "chat,extract,summary"

#: 允许触发主备切换的模型故障(429 也允许切换,由备用替代等待)
QUALIFYING_FAILURE_CODES = frozenset({
    FailureCode.CONNECTION.value,
    FailureCode.TIMEOUT.value,
    FailureCode.UPSTREAM_5XX.value,
    FailureCode.RATE_LIMITED.value,
})

#: 资格与切换检查的机器可读原因码(进入 trace、日志与 Ops 页面)
REASON_ROUTE_OFF = "route_off"
REASON_OBSERVE = "observe_only"
REASON_NOT_OPEN = "purpose_not_open"
REASON_NO_PRIMARY = "no_primary"
REASON_PRIMARY_DISABLED = "primary_disabled"
REASON_PRIMARY_SCOPE = "primary_scope_mismatch"
REASON_NO_BACKUP = "no_backup"
REASON_SAME_CONFIG = "same_config"
REASON_BACKUP_DISABLED = "backup_disabled"
REASON_OUTBOUND_BLOCKED = "outbound_blocked"
REASON_DATA_SCOPE = "data_scope_mismatch"
REASON_EVAL_MISSING = "eval_missing"
REASON_EVAL_STALE = "eval_stale"
REASON_EVAL_NOT_PASSED = "eval_not_passed"
REASON_EVAL_INCOMPLETE = "eval_incomplete"
REASON_EVAL_EMPTY = "eval_empty"
REASON_TOOLS_UNVERIFIED = "tools_unverified"
REASON_BACKUP_UNHEALTHY = "backup_unhealthy"
REASON_CIRCUIT_OPEN = "circuit_open"
REASON_HALF_OPEN_BUSY = "half_open_busy"
REASON_BINDING_NOT_GRAY = "binding_not_gray"
REASON_BUDGET_EXHAUSTED = "budget_exhausted"
REASON_COST_EXCEEDED = "cost_exceeded"
REASON_SWITCH_USED = "switch_used"
REASON_RETRY_USED = "retry_used"
REASON_PHASE_FORBIDDEN = "phase_forbidden"
REASON_CONTEXT_CHANGED = "context_changed"
REASON_TOOLS_EXECUTED = "tools_executed"
REASON_BUBBLES_SENT = "bubbles_sent"
REASON_NOT_RECOVERABLE = "not_recoverable"

#: 当前上下文是否处于评测锁定(主备路由不生效)
_EVAL_LOCKED = ContextVar("bot_route_eval_locked", default=False)

#: 模型配置表单可读的数据处理范围标签
SCOPE_LABELS = {
    PURPOSE_CHAT: "聊天",
    PURPOSE_EXTRACT: "记忆抽取",
    PURPOSE_SUMMARY: "会话摘要",
}


def is_evaluation_locked() -> bool:
    """判断当前是否处于评测锁定上下文(路由不得替换被测模型)。

    返回参数:
        True 表示评测隔离子进程或回放上下文,路由停用。

    使用示例:
        ``if routing.is_evaluation_locked(): ...``
    """
    if os.environ.get("BOT_EVAL_CHILD") == "1":
        return True
    if _EVAL_LOCKED.get():
        return True
    return bool(getattr(settings, "BOT_ROUTE_EVALUATION_LOCKED", False))


@contextmanager
def evaluation_locked():
    """在上下文内锁定路由(评测任务按被测算子固定模型,不参与自动切换)。

    返回参数:
        上下文管理器;退出时恢复原状态。

    使用示例:
        ``with routing.evaluation_locked(): ...``(见 ``bot/agent/replay.py``)
    """
    token = _EVAL_LOCKED.set(True)
    try:
        yield
    finally:
        _EVAL_LOCKED.reset(token)


def normalize_data_scope(raw) -> tuple[str, str]:
    """把数据处理范围输入归一成逗号分隔的许可用途列表。

    参数说明:
        raw: 原始字符串或容器;逗号、中文逗号与空白都作为分隔。

    返回参数:
        ``(归一后的字符串, 错误消息)``;合法时错误消息为空串。

    使用示例:
        ``scope, error = normalize_data_scope("chat, extract")``
    """
    if isinstance(raw, str):
        text = raw.replace("，", ",")
        tokens = [part.strip().lower() for part in text.split(",") if part.strip()]
    else:
        tokens = [str(part).strip().lower() for part in (raw or ()) if str(part).strip()]
    unknown = sorted({token for token in tokens if token not in DATA_SCOPES})
    if unknown:
        return "", f"数据处理范围含未知用途:{', '.join(unknown)}(只允许 chat / extract / summary)"
    if not tokens:
        return "", "数据处理范围不能为空(至少保留一个用途)"
    ordered = [token for token in DATA_SCOPES if token in set(tokens)]
    return ",".join(ordered), ""


def scope_tokens(config) -> set[str]:
    """读取一条模型配置声明允许处理的数据用途。

    参数说明:
        config: ``BotModelConfig`` 实例或 ``None``。

    返回参数:
        允许的用途集合(去空白、小写)。

    使用示例:
        ``if "chat" in scope_tokens(config): ...``
    """
    raw = str(getattr(config, "data_scope", "") or "")
    return {part.strip().lower() for part in raw.split(",") if part.strip()}


def config_version(config) -> str:
    """生成与评测快照一致的模型配置版本标识。

    参数说明:
        config: ``BotModelConfig`` 实例。

    返回参数:
        形如 ``config:3:2026-12-29T01:02:03+00:00`` 的版本字符串;无主键时为空串。

    使用示例:
        ``snapshot["model"]["version"] == routing.config_version(config)``
    """
    if config is None or not getattr(config, "pk", None):
        return ""
    updated = getattr(config, "updated_at", None)
    updated_text = updated.isoformat() if hasattr(updated, "isoformat") else str(updated or "")
    return f"config:{int(config.pk)}:{updated_text}"


def get_route(purpose: str = PURPOSE_CHAT):
    """读取某用途的路由配置行(含主用/备用关联)。

    参数说明:
        purpose: ``chat`` / ``extract`` / ``summary``。

    返回参数:
        ``BotModelRoute`` 实例;未配置时为 ``None``。

    使用示例:
        ``route = get_route("chat")``
    """
    from .models import BotModelRoute

    return (BotModelRoute.objects.select_related("primary", "backup")
            .filter(purpose=purpose).first())


def route_mode(purpose: str = PURPOSE_CHAT) -> str:
    """返回某用途当前路由模式短码(未配置或评测锁定视为关闭)。

    参数说明:
        purpose: 路由用途。

    返回参数:
        ``off`` / ``observe`` / ``gray`` / ``all``。

    使用示例:
        ``mode = route_mode("chat")``
    """
    if is_evaluation_locked():
        return "off"
    route = get_route(purpose)
    return str(route.mode) if route is not None else "off"


def active_route(purpose: str = PURPOSE_CHAT):
    """取当前生效的路由配置(关闭或评测锁定时返回 ``None``)。

    参数说明:
        purpose: 路由用途。

    返回参数:
        非关闭状态的 ``BotModelRoute`` 实例或 ``None``。

    使用示例:
        ``route = active_route("chat")``(见 ``bot/agent/nodes/generation.py``)
    """
    if is_evaluation_locked():
        return None
    route = get_route(purpose)
    if route is None or route.mode == "off":
        return None
    return route


def primary_config(purpose: str = PURPOSE_CHAT):
    """取某用途本次使用的主用模型配置。

    参数说明:
        purpose: ``chat`` / ``extract`` / ``summary``。

    返回参数:
        ``BotModelConfig`` 实例或 ``None``;路由关闭、评测锁定或主用未启用/为空时
        回退 ``services.default_config()``。

    使用示例:
        ``config = routing.primary_config("extract")``
    """
    if is_evaluation_locked():
        return services.default_config()
    route = get_route(purpose)
    if (route is not None and route.mode != "off" and route.primary is not None
            and route.primary.enabled):
        return route.primary
    return services.default_config()


def switchable(purpose: str = PURPOSE_CHAT) -> bool:
    """判断该用途在首期是否允许实际主备切换。

    参数说明:
        purpose: 路由用途。

    返回参数:
        True 表示允许(首期仅聊天)。

    使用示例:
        ``if switchable("extract"): ...``
    """
    return purpose in SWITCHABLE_PURPOSES


def binding_in_gray(route, binding) -> bool:
    """判断绑定是否在路由灰度范围内。

    参数说明:
        route: ``BotModelRoute`` 或 ``None``。
        binding: ``BotBinding`` 或 ``None``。

    返回参数:
        ``all`` 模式恒为 True;``gray`` 模式看白名单;其余为 False。

    使用示例:
        ``if binding_in_gray(route, binding): ...``
    """
    if route is None or binding is None or not getattr(binding, "pk", None):
        return False
    if route.mode == "all":
        return True
    if route.mode != "gray":
        return False
    return route.gray_bindings.filter(pk=binding.pk).exists()


def switch_permission(route, binding, purpose: str = PURPOSE_CHAT) -> tuple[bool, str]:
    """判断当前路由模式是否允许对本绑定实际发出备用请求。

    参数说明:
        route: ``BotModelRoute`` 或 ``None``。
        binding: 当前 ``BotBinding``。
        purpose: 路由用途。

    返回参数:
        ``(是否允许, 原因码)``;允许时原因码为空串。

    使用示例:
        ``allowed, reason = switch_permission(route, binding, "chat")``
    """
    if not switchable(purpose):
        return False, REASON_NOT_OPEN
    if route is None or route.mode == "off":
        return False, REASON_ROUTE_OFF
    if route.mode == "observe":
        return False, REASON_OBSERVE
    if not binding_in_gray(route, binding):
        return False, REASON_BINDING_NOT_GRAY
    return True, ""


def qualifying_eval(config) -> dict:
    """检查模型配置是否通过对应评测且评测快照仍是当前版本。

    参数说明:
        config: ``BotModelConfig`` 实例。

    返回参数:
        含 ``ok`` / ``reason`` / ``run_id`` / ``total`` / ``passed`` / ``failed`` /
        ``untested`` 的字典;要求真实对话评测已完成、全部通过且无未测项,
        配置名称、温度、输出上限、工具能力与更新时间均与评测快照一致。

    使用示例:
        ``result = qualifying_eval(backup_config)``
    """
    from .models import BotEvalRun

    empty = {"ok": False, "reason": REASON_EVAL_MISSING, "run_id": None,
             "total": 0, "passed": 0, "failed": 0, "untested": 0}
    if config is None or not getattr(config, "pk", None):
        return empty
    run = (BotEvalRun.objects
           .filter(model_config_id=config.pk, mode=BotEvalRun.Mode.REAL,
                   kind=BotEvalRun.Kind.CHAT, status=BotEvalRun.Status.COMPLETED)
           .order_by("-ended_at", "-id").first())
    if run is None:
        return empty
    snapshot = run.snapshot if isinstance(run.snapshot, dict) else {}
    model = snapshot.get("model") if isinstance(snapshot.get("model"), dict) else {}
    version_ok = (
        int(model.get("config_id") or 0) == int(config.pk)
        and str(model.get("version") or "") == config_version(config)
        and str(model.get("name") or "") == str(config.chat_model or "")
        and bool(model.get("tools_verified")) == bool(config.tools_verified)
    )
    try:
        temperature_ok = abs(float(model.get("temperature", -1.0))
                             - float(config.temperature)) < 1e-6
        tokens_ok = int(model.get("max_output_tokens") or -1) == int(config.max_output_tokens)
    except (TypeError, ValueError):
        temperature_ok = False
        tokens_ok = False
    if not (version_ok and temperature_ok and tokens_ok):
        return {**empty, "reason": REASON_EVAL_STALE, "run_id": run.pk}
    summary = run.summary if isinstance(run.summary, dict) else {}
    if "total" not in summary:
        from . import eval_runs

        summary = eval_runs.summarize_results(run)
    total = int(summary.get("total") or 0)
    passed = int(summary.get("passed") or 0)
    failed = int(summary.get("failed") or 0)
    untested = int(summary.get("untested") or 0)
    payload = {"ok": False, "reason": "", "run_id": run.pk, "total": total,
               "passed": passed, "failed": failed, "untested": untested}
    if total <= 0:
        return {**payload, "reason": REASON_EVAL_EMPTY}
    if failed > 0 or passed < total:
        return {**payload, "reason": REASON_EVAL_NOT_PASSED}
    if untested > 0:
        return {**payload, "reason": REASON_EVAL_INCOMPLETE}
    return {**payload, "ok": True, "reason": ""}


def _static_outbound_ok(base_url: str) -> tuple[bool, str]:
    """不解析 DNS 地检查出站协议、主机黑名单与白名单(仅供 Ops 展示)。

    参数说明:
        base_url: 模型配置的 base_url。

    返回参数:
        ``(是否通过, 说明)``;真正调用前仍由 ``validate_base_url`` 做完整解析校验。

    使用示例:
        ``ok, detail = _static_outbound_ok(config.chat_base_url)``
    """
    text = str(base_url or "").strip().rstrip("/")
    if not text:
        return False, outbound.REASON_NO_HOST
    try:
        parts = urlsplit(text)
        host = (parts.hostname or "").lower().rstrip(".")
    except ValueError:
        return False, outbound.REASON_NO_HOST
    scheme = (parts.scheme or "").lower()
    if scheme not in outbound.ALLOWED_SCHEMES:
        return False, outbound.REASON_SCHEME
    if not host:
        return False, outbound.REASON_NO_HOST
    if host in outbound.BLOCKED_HOSTS:
        return False, outbound.REASON_NOT_PUBLIC
    try:
        outbound.check_host(host)
    except outbound.OutboundRejected as exc:
        return False, exc.reason
    return True, ""


def evaluate_backup(route, *, purpose: str = PURPOSE_CHAT, need_tools: bool = False,
                    require_health: bool = True,
                    resolve_outbound: bool = True) -> dict:
    """校验路由备用配置是否满足候选资格。

    参数说明:
        route: ``BotModelRoute`` 实例或 ``None``。
        purpose: 使用用途。
        need_tools: 本轮是否向模型提供工具;为真时备用必须已验证原生工具能力。
        require_health: 是否要求在线探针健康且路由熔断未打开;Ops 预览也传 True。
        resolve_outbound: 为真时做完整出站 DNS 校验;Ops 页面只读展示传 False 以免在
            GET 请求路径做外部 DNS 解析,真正切换前始终使用完整校验。

    返回参数:
        含 ``ok`` / ``reason`` / ``reasons`` / ``config`` / ``eval`` / ``checks`` 的字典;
        ``checks`` 是逐项 ``{"key","label","ok","detail"}`` 列表,供 Ops 展示。

    使用示例:
        ``candidate = evaluate_backup(route, purpose="chat", need_tools=True)``
    """
    checks: list[dict] = []
    reasons: list[str] = []

    def add(key: str, label: str, ok: bool, detail: str = "", reason: str = "") -> None:
        """追加一项检查结果并记录首个阻断原因。"""
        checks.append({"key": key, "label": label, "ok": bool(ok),
                       "detail": detail})
        if not ok and reason and reason not in reasons:
            reasons.append(reason)

    primary = getattr(route, "primary", None) if route is not None else None
    backup = getattr(route, "backup", None) if route is not None else None
    add("purpose", "首期开放范围", switchable(purpose),
        "首期仅聊天开放主备切换" if not switchable(purpose) else "允许", REASON_NOT_OPEN)
    add("primary", "主用配置", primary is not None, "", REASON_NO_PRIMARY)
    primary_scope = primary is not None and purpose in scope_tokens(primary)
    add("primary_scope", "主用数据处理范围", primary_scope,
        f"声明:{getattr(primary, 'data_scope', '')}" if primary is not None else "",
        REASON_PRIMARY_SCOPE)
    add("backup", "备用配置", backup is not None, "", REASON_NO_BACKUP)
    same = bool(primary is not None and backup is not None and primary.pk == backup.pk)
    add("distinct", "主备不同配置", not same, "", REASON_SAME_CONFIG)
    add("enabled", "备用已启用", bool(getattr(backup, "enabled", False)),
        "", REASON_BACKUP_DISABLED)
    outbound_ok, outbound_detail = False, ""
    if backup is not None:
        if resolve_outbound:
            try:
                outbound.validate_base_url(backup.chat_base_url)
                outbound_ok = True
            except outbound.OutboundRejected as exc:
                outbound_detail = f"{exc.reason}: {exc.message}"
        else:
            outbound_ok, static_detail = _static_outbound_ok(backup.chat_base_url)
            outbound_detail = ("" if outbound_ok
                               else f"静态校验未通过:{static_detail}(运行时仍完整校验)")
    add("outbound", "出站允许", outbound_ok, outbound_detail, REASON_OUTBOUND_BLOCKED)
    scope_ok = backup is not None and purpose in scope_tokens(backup)
    add("data_scope", "数据处理范围相容", scope_ok,
        f"声明:{getattr(backup, 'data_scope', '')}" if backup is not None else "",
        REASON_DATA_SCOPE)
    eval_result = qualifying_eval(backup) if backup is not None else {
        "ok": False, "reason": REASON_EVAL_MISSING, "run_id": None,
        "total": 0, "passed": 0, "failed": 0, "untested": 0}
    eval_detail = (f"运行 #{eval_result.get('run_id')} "
                   f"{eval_result.get('passed', 0)}/{eval_result.get('total', 0)}"
                   if eval_result.get("run_id")
                   else "没有已完成的真实对话评测")
    add("eval", "通过对应评测", bool(eval_result.get("ok")),
        eval_detail, str(eval_result.get("reason") or REASON_EVAL_NOT_PASSED))
    if need_tools:
        add("tools", "原生工具能力", bool(getattr(backup, "tools_verified", False)),
            "", REASON_TOOLS_UNVERIFIED)
    if require_health and backup is not None and backup.enabled:
        healthy = services.llm_available(backup)
        breaker = services.breaker_open(backup.pk)
        circuit = circuit_status(backup.pk)
        detail = ""
        health_ok = healthy and circuit["state"] != "open"
        if breaker:
            detail = "探针健康熔断中"
        elif not healthy:
            detail = "探针未通过或未探测"
        elif circuit["state"] == "open":
            detail = "主备路由熔断中"
        add("health", "健康", health_ok, detail, REASON_BACKUP_UNHEALTHY)
        add("circuit", "路由熔断状态", circuit["state"] != "open",
            str(circuit["state"]), REASON_CIRCUIT_OPEN)
    return {
        "ok": not reasons,
        "reason": reasons[0] if reasons else "",
        "reasons": reasons,
        "config": backup,
        "eval": eval_result,
        "checks": checks,
    }


def _fail_key(config_id: int) -> str:
    """路由连续失败计数键(按模型配置区分)。"""
    return f"bot:route:fail:{int(config_id)}"


def _pause_key(config_id: int) -> str:
    """路由暂停键(值为暂停截止的 epoch 秒)。"""
    return f"bot:route:pause:{int(config_id)}"


def _probe_key(config_id: int) -> str:
    """半开期单探测占位键。"""
    return f"bot:route:probe:{int(config_id)}"


def circuit_status(config_id: int) -> dict:
    """读取某模型配置的路由熔断状态。

    参数说明:
        config_id: ``BotModelConfig`` 主键。

    返回参数:
        含 ``state``(``closed`` / ``open`` / ``half_open``)、``failures``(连续失败数)、
        ``retry_after_ms``(打开时剩余毫秒)与 ``probe_busy``(半开探测是否进行中)的字典。

    使用示例:
        ``state = circuit_status(config.pk)``
    """
    try:
        failures = int(cache.get(_fail_key(config_id)) or 0)
        pause_until = float(cache.get(_pause_key(config_id)) or 0)
        threshold = max(1, int(getattr(settings, "BOT_ROUTE_FAILURE_THRESHOLD", 3)))
        now = time.time()
        if pause_until > now:
            return {"state": "open", "failures": failures,
                    "retry_after_ms": max(0, int((pause_until - now) * 1000)),
                    "probe_busy": False}
        if failures >= threshold:
            return {"state": "half_open", "failures": failures,
                    "retry_after_ms": 0,
                    "probe_busy": bool(cache.get(_probe_key(config_id)))}
        return {"state": "closed", "failures": failures,
                "retry_after_ms": 0, "probe_busy": False}
    except Exception:  # noqa: BLE001 缓存抖动时保守按关闭处理，不阻断主链路
        logger.warning("读取路由熔断状态失败 config=%s", config_id, exc_info=True)
        return {"state": "closed", "failures": 0, "retry_after_ms": 0,
                "probe_busy": False}


def admit_request(config) -> tuple[bool, str]:
    """在真正外呼前申请放行;半开期只允许一个探测请求。

    参数说明:
        config: ``BotModelConfig`` 实例。

    返回参数:
        ``(是否放行, 原因码)``;熔断打开或半开探测被占用时返回 False。

    使用示例:
        ``admitted, reason = admit_request(primary)``
    """
    if config is None or not getattr(config, "pk", None):
        return False, REASON_BACKUP_UNHEALTHY
    status = circuit_status(config.pk)
    if status["state"] == "open":
        return False, REASON_CIRCUIT_OPEN
    if status["state"] == "half_open":
        ttl = max(1, int(getattr(settings, "BOT_ROUTE_PROBE_LOCK_SECONDS", 60)))
        try:
            if not cache.add(_probe_key(config.pk), 1, ttl):
                return False, REASON_HALF_OPEN_BUSY
        except Exception:  # noqa: BLE001
            logger.warning("半开探测占位失败 config=%s", config.pk, exc_info=True)
            return False, REASON_HALF_OPEN_BUSY
    return True, ""


def release_probe(config) -> None:
    """释放半开探测占位(请求以非可恢复错误失败时调用)。

    参数说明:
        config: ``BotModelConfig`` 实例或主键;为空时忽略。

    返回参数:
        无返回值。

    使用示例:
        ``release_probe(primary)``
    """
    config_id = getattr(config, "pk", config)
    if not config_id:
        return
    try:
        cache.delete(_probe_key(int(config_id)))
    except Exception:  # noqa: BLE001
        logger.warning("释放半开探测占位失败 config=%s", config_id, exc_info=True)


def record_success(config) -> None:
    """记录一次成功调用:清零该配置的连续失败、暂停与探测占位。

    参数说明:
        config: ``BotModelConfig`` 实例或主键。

    返回参数:
        无返回值。

    使用示例:
        ``record_success(config)``
    """
    config_id = getattr(config, "pk", config)
    if not config_id:
        return
    try:
        cache.delete_many([_fail_key(config_id), _pause_key(config_id),
                           _probe_key(config_id)])
    except Exception:  # noqa: BLE001
        logger.warning("重置路由熔断失败 config=%s", config_id, exc_info=True)


def record_failure(config, code: str) -> None:
    """记录一次符合条件的失败;达到阈值后暂停该配置,半开期失败则重新暂停。

    参数说明:
        config: ``BotModelConfig`` 实例或主键。
        code: 失败原因码;只有连接 / 超时 / 5xx / 429 计入路由熔断。

    返回参数:
        无返回值。

    使用示例:
        ``record_failure(primary, "timeout")``
    """
    if code not in QUALIFYING_FAILURE_CODES:
        release_probe(config)
        return
    config_id = getattr(config, "pk", config)
    if not config_id:
        return
    try:
        threshold = max(1, int(getattr(settings, "BOT_ROUTE_FAILURE_THRESHOLD", 3)))
        cooldown = max(1, int(getattr(settings, "BOT_ROUTE_COOLDOWN_SECONDS", 60)))
        ttl = max(cooldown * 2, int(getattr(settings, "BOT_ROUTE_FAILURE_TTL_SECONDS", 86400)))
        key = _fail_key(config_id)
        try:
            failures = int(cache.incr(key))
        except ValueError:
            failures = 1
            cache.set(key, failures, ttl)
        try:
            cache.touch(key, ttl)
        except Exception:  # noqa: BLE001 后端不支持 touch 时保持 incr 后的 TTL
            pass
        cache.delete(_probe_key(config_id))
        if failures >= threshold:
            pause_until = time.time() + cooldown
            cache.set(_pause_key(config_id), str(pause_until), cooldown)
            logger.warning("模型配置路由熔断打开 config=%s failures=%s cooldown=%ss",
                           config_id, failures, cooldown)
    except Exception:  # noqa: BLE001
        logger.warning("记录路由失败计数失败 config=%s", config_id, exc_info=True)


def reset_circuits(config_ids=None) -> int:
    """清除指定或全部模型配置的路由熔断状态。

    参数说明:
        config_ids: 模型配置主键可迭代对象;为空时清除所有 ``BotModelConfig``。

    返回参数:
        清除的配置数量。

    使用示例:
        ``reset_circuits()``(一键停用路由时调用)
    """
    from .models import BotModelConfig

    if config_ids is None:
        ids = list(BotModelConfig.objects.values_list("pk", flat=True))
    else:
        ids = [int(item) for item in config_ids if item]
    keys = []
    for config_id in ids:
        keys.extend([_fail_key(config_id), _pause_key(config_id), _probe_key(config_id)])
    if keys:
        try:
            cache.delete_many(keys)
        except Exception:  # noqa: BLE001
            logger.warning("清理路由熔断状态失败", exc_info=True)
    return len(ids)


def probe_targets() -> list:
    """列出周期探针需要覆盖的模型配置(默认配置与路由主用/备用)。

    返回参数:
        去重后的 ``BotModelConfig`` 列表,默认配置排在第一位。

    使用示例:
        ``for config in probe_targets(): ...``(见 ``bot/tasks.py::probe_llm``)
    """
    from .models import BotModelConfig, BotModelRoute

    ordered: list = []
    seen: set[int] = set()

    def add(config) -> None:
        """按主键去重追加配置。"""
        if config is not None and config.pk not in seen:
            seen.add(config.pk)
            ordered.append(config)

    add(services.default_config())
    route_ids = set()
    for route in BotModelRoute.objects.all():
        if route.primary_id:
            route_ids.add(route.primary_id)
        if route.backup_id:
            route_ids.add(route.backup_id)
    if route_ids:
        for config in BotModelConfig.objects.filter(pk__in=route_ids, enabled=True):
            add(config)
    return ordered


__all__ = [
    "DEFAULT_DATA_SCOPE", "DATA_SCOPES", "PURPOSES", "PURPOSE_CHAT",
    "PURPOSE_EXTRACT", "PURPOSE_SUMMARY", "QUALIFYING_FAILURE_CODES",
    "active_route", "admit_request", "binding_in_gray", "circuit_status",
    "config_version", "evaluate_backup", "evaluation_locked", "get_route",
    "is_evaluation_locked", "normalize_data_scope", "primary_config",
    "probe_targets", "qualifying_eval", "record_failure", "record_success",
    "release_probe", "reset_circuits", "route_mode", "scope_tokens",
    "switch_permission", "switchable",
]
