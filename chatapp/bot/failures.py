"""模型与投递失败的统一分类:P0 第一批。

生成节点把 SDK / HTTP / 本地异常归一成有限枚举、上游状态码与建议等待时间,
任务层只消费这里的结论,不再自己截取异常正文。
"""

from dataclasses import dataclass
from datetime import timezone as dt_timezone
from email.utils import parsedate_to_datetime
from enum import Enum

from django.utils import timezone


class FailureCode(str, Enum):
    """可以被持久化的失败原因码(不包含异常正文)。"""

    CONNECTION = "connection_error"
    TIMEOUT = "timeout"
    UPSTREAM_5XX = "upstream_5xx"
    RATE_LIMITED = "rate_limited"
    BAD_REQUEST = "bad_request"
    AUTH = "auth_failed"
    FORBIDDEN = "forbidden"
    NOT_FOUND = "not_found"
    UNPROCESSABLE = "unprocessable"
    SECRET = "secret_unavailable"
    POLICY = "policy_rejected"
    MODEL_OFFLINE = "model_offline"
    CIRCUIT_OPEN = "circuit_open"
    EMPTY_REPLY = "empty_reply"
    INVALID_JSON = "invalid_json"
    INVALID_CITATION = "invalid_citation"
    TOOL_OUTCOME_UNKNOWN = "tool_outcome_unknown"
    DELIVERY_FAILED = "delivery_failed"
    PARTIAL_DELIVERY = "partial_delivery"
    RETRY_EXHAUSTED = "retry_exhausted"
    EXPIRED = "expired"
    UNBOUND = "unbound"
    MEMORY_CHANGED = "memory_changed"
    KNOWLEDGE_CHANGED = "knowledge_changed"
    TOOLS_CHANGED = "tools_changed"
    LEASE_LOST = "lease_lost"
    DATE_REBUILT = "date_rebuilt"
    CITATION_REBUILT = "citation_rebuilt"


TRANSIENT_CODES = frozenset({
    FailureCode.CONNECTION, FailureCode.TIMEOUT, FailureCode.UPSTREAM_5XX,
})
STOP_CODES = frozenset({
    FailureCode.BAD_REQUEST, FailureCode.AUTH, FailureCode.FORBIDDEN,
    FailureCode.NOT_FOUND, FailureCode.UNPROCESSABLE, FailureCode.SECRET,
    FailureCode.POLICY,
})


@dataclass(frozen=True)
class FailureInfo:
    """一次失败的纯数据结论。

    Attributes:
        code: ``FailureCode`` 的值。
        status_code: 上游 HTTP 状态码;没有时为空。
        retry_after: 服务方建议的最短等待秒数(仅 429 / Retry-After 有值)。
        phase: 发生阶段(``model`` / ``output`` / ``delivery`` 等)。
        transient: 是否属于可延后恢复的瞬时故障。
        retry_once: 是否属于「尚未外呼工具时最多立即再试一次」的故障。
    """

    code: str
    status_code: int | None = None
    retry_after: float | None = None
    phase: str = "model"
    transient: bool = False
    retry_once: bool = False

    @property
    def stop(self) -> bool:
        """是否属于停止自动重放的永久失败。"""
        return self.code in {item.value for item in STOP_CODES}


def _status_of(exc: BaseException) -> int | None:
    """从异常或其响应对象里提取上游 HTTP 状态码。

    参数说明:
        exc: 捕获到的异常。

    返回参数:
        状态码整数;取不到时返回 ``None``。
    """
    for name in ("status_code", "http_status"):
        value = getattr(exc, name, None)
        if isinstance(value, int) and 100 <= value <= 599:
            return value
    response = getattr(exc, "response", None)
    value = getattr(response, "status_code", None)
    if isinstance(value, int) and 100 <= value <= 599:
        return value
    return None


def _headers_of(exc: BaseException) -> dict:
    """取出异常/响应里的头字典(统一成小写键)。"""
    candidates = [getattr(exc, "headers", None)]
    response = getattr(exc, "response", None)
    candidates.append(getattr(response, "headers", None))
    for headers in candidates:
        if not headers:
            continue
        try:
            return {str(key).lower(): value for key, value in headers.items()}
        except Exception:  # noqa: BLE001  非常规头对象按缺失处理
            continue
    return {}


def parse_retry_after(value, *, now=None) -> float | None:
    """解析 Retry-After 头(秒数或 HTTP 日期)成等待秒数。

    参数说明:
        value: 原始头值。
        now: 计算 HTTP 日期差值用的当前时刻;为空取 ``timezone.now()``。

    返回参数:
        不小于 0 的秒数;解析不了时返回 ``None``。
    """
    if value in (None, ""):
        return None
    try:
        seconds = float(str(value).strip())
        return max(0.0, seconds)
    except (TypeError, ValueError):
        pass
    try:
        target = parsedate_to_datetime(str(value))
    except (TypeError, ValueError, IndexError):
        return None
    if target.tzinfo is None:
        target = target.replace(tzinfo=dt_timezone.utc)
    current = now or timezone.now()
    return max(0.0, (target - current).total_seconds())


def _chain_contains(exc: BaseException, cls) -> bool:
    """沿异常链判断是否包含某类异常。"""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, cls):
            return True
        current = current.__cause__ or current.__context__
    return False


def classify_exception(exc: BaseException, *, phase: str = "model",
                       now=None) -> FailureInfo:
    """把一次异常归一成失败原因码、状态码与等待时间。

    参数说明:
        exc: 捕获到的异常(先判具体 SDK 子类,再判父类与标准库类型)。
        phase: 发生阶段(默认 ``model``)。
        now: 解析 HTTP 日期格式 Retry-After 用的当前时刻。

    返回参数:
        ``FailureInfo`` 纯数据结论。

    使用示例:
        ``info = classify_exception(exc)``
    """
    from . import crypto
    from .agent.models import ModelUnavailable, OutboundGuardError

    # 先处理具体异常(本地异常 + openai 的具名子类),再退到 SDK 父类。
    if isinstance(exc, crypto.BotSecretError) or _chain_contains(exc, crypto.BotSecretError):
        return FailureInfo(FailureCode.SECRET.value, phase=phase)
    if _chain_contains(exc, OutboundGuardError):
        return FailureInfo(FailureCode.POLICY.value, phase=phase)
    if isinstance(exc, ModelUnavailable) or _chain_contains(exc, ModelUnavailable):
        return FailureInfo(FailureCode.MODEL_OFFLINE.value, phase=phase, transient=True)

    try:
        import httpx
        import openai
    except Exception:  # noqa: BLE001  测试环境缺 SDK 时仍按标准库分类
        httpx = None
        openai = None

    status = _status_of(exc)
    retry_after = None
    if status is not None:
        retry_after = parse_retry_after(
            _headers_of(exc).get("retry-after"), now=now)

    if openai is not None:
        concrete = [
            ("RateLimitError", FailureCode.RATE_LIMITED),
            ("AuthenticationError", FailureCode.AUTH),
            ("PermissionDeniedError", FailureCode.FORBIDDEN),
            ("NotFoundError", FailureCode.NOT_FOUND),
            ("UnprocessableEntityError", FailureCode.UNPROCESSABLE),
            ("BadRequestError", FailureCode.BAD_REQUEST),
            ("InternalServerError", FailureCode.UPSTREAM_5XX),
            ("APITimeoutError", FailureCode.TIMEOUT),
            ("APIConnectionError", FailureCode.CONNECTION),
        ]
        for name, code in concrete:
            cls = getattr(openai, name, None)
            if cls is not None and isinstance(exc, cls):
                if code is FailureCode.RATE_LIMITED:
                    return FailureInfo(code.value, status_code=status or 429,
                                       retry_after=retry_after, phase=phase,
                                       transient=True)
                return FailureInfo(
                    code.value, status_code=status, retry_after=retry_after,
                    phase=phase, transient=code in TRANSIENT_CODES,
                    retry_once=code in TRANSIENT_CODES)
        parent = getattr(openai, "APIStatusError", None)
        api_error = getattr(openai, "APIError", None)
        if (parent is not None and isinstance(exc, parent)) or (
                api_error is not None and isinstance(exc, api_error)):
            if status:
                return _from_status(status, retry_after=retry_after, phase=phase)
            return FailureInfo(FailureCode.CONNECTION.value, status_code=None,
                               phase=phase, transient=True, retry_once=True)

    if httpx is not None:
        if isinstance(exc, httpx.HTTPStatusError):
            status = exc.response.status_code if exc.response is not None else status
            return _from_status(status, retry_after=retry_after, phase=phase)
        timeout_cls = getattr(httpx, "TimeoutException", None)
        connect_cls = getattr(httpx, "ConnectError", None)
        if timeout_cls is not None and isinstance(exc, timeout_cls):
            return FailureInfo(FailureCode.TIMEOUT.value, status_code=None,
                               phase=phase, transient=True, retry_once=True)
        if connect_cls is not None and isinstance(exc, connect_cls):
            return FailureInfo(FailureCode.CONNECTION.value, phase=phase,
                               transient=True, retry_once=True)
        if isinstance(exc, httpx.HTTPError):
            return FailureInfo(FailureCode.CONNECTION.value, phase=phase,
                               transient=True, retry_once=True)
    if isinstance(exc, TimeoutError) or isinstance(exc, OSError) and isinstance(
            exc, (ConnectionError, TimeoutError)):
        return FailureInfo(FailureCode.TIMEOUT.value, status_code=None,
                           phase=phase, transient=True, retry_once=True)
    if isinstance(exc, ConnectionError):
        return FailureInfo(FailureCode.CONNECTION.value, phase=phase,
                           transient=True, retry_once=True)
    if status is not None:
        return _from_status(status, retry_after=retry_after, phase=phase)
    return FailureInfo(FailureCode.CONNECTION.value, phase=phase,
                       transient=True, retry_once=True)


def _from_status(status: int | None, *, retry_after=None, phase: str) -> FailureInfo:
    """按 HTTP 状态码映射失败码与动作。"""
    if status == 429:
        return FailureInfo(FailureCode.RATE_LIMITED.value, status_code=429,
                           retry_after=retry_after, phase=phase, transient=True)
    if status in (408, 504):
        return FailureInfo(FailureCode.TIMEOUT.value, status_code=status,
                           phase=phase, transient=True, retry_once=True)
    if status is not None and 500 <= status <= 599:
        return FailureInfo(FailureCode.UPSTREAM_5XX.value, status_code=status,
                           phase=phase, transient=True, retry_once=True)
    if status == 400:
        return FailureInfo(FailureCode.BAD_REQUEST.value, status_code=400, phase=phase)
    if status == 401:
        return FailureInfo(FailureCode.AUTH.value, status_code=401, phase=phase)
    if status == 403:
        return FailureInfo(FailureCode.FORBIDDEN.value, status_code=403, phase=phase)
    if status == 404:
        return FailureInfo(FailureCode.NOT_FOUND.value, status_code=404, phase=phase)
    if status == 422:
        return FailureInfo(FailureCode.UNPROCESSABLE.value, status_code=422,
                           phase=phase)
    if status is not None and 400 <= status <= 499:
        return FailureInfo(FailureCode.BAD_REQUEST.value, status_code=status,
                           phase=phase)
    return FailureInfo(FailureCode.CONNECTION.value, status_code=status, phase=phase,
                       transient=True, retry_once=True)


def recovery_failure(code: str, *, phase: str, status_code: int | None = None,
                     retry_after: float | None = None) -> FailureInfo:
    """按原因码构造一个已知失败信息(用于输出降级等非异常路径)。

    参数说明:
        code: 失败原因码。
        phase: 发生阶段。
        status_code: 上游状态码(可空)。
        retry_after: 建议等待秒数(可空)。

    返回参数:
        ``FailureInfo``。
    """
    return FailureInfo(str(code), status_code=status_code, retry_after=retry_after,
                       phase=phase, transient=str(code) in {
                           item.value for item in TRANSIENT_CODES})
