"""搭子内置工具:登记表、网关校验、date_diff 与执行记录(搭子扩展 P2)。

设计要点:
    1. **先登记后暴露**:每个工具都有名称、版本、说明、输入 / 输出 JSON Schema、允许场景、
       数据范围、授权方式、超时、大小限制与执行器(``ToolSpec``);
    2. **模型只看到筛选后的定义**:``visible_tools(scenario)`` → ``model_definitions`` 只给
       名称、说明与参数定义,不泄漏执行器、数据范围等内部字段;
    3. **网关独立校验**:类型、枚举、范围、未知字段、禁用字段(账号 / 绑定 / 凭据 / 目的地址)
       与用户原始意图都在这里判,不信任模型说过的任何一句;校验不过的执行次数为 0;
    4. **``date_diff`` 是审核过的内置纯函数**:两个合法日期(``YYYY-MM-DD``)或字面量
       ``today``(由服务端按 ``BOT_TOOL_TODAY_TIMEZONE`` 解析);不接受表达式;
       返回 ``{"days": N}``;日期缺年份 / 对不上原话一律拒绝(先追问,不猜);
    5. **执行前原子认领**:``claim_step`` 靠 ``(turn, step)`` 联合唯一建行;撞约束就是
       重复投递,不再执行;``BotToolRun`` 只存状态、耗时、错误类别与用量,**不存参数与结果**;
    6. **日志只留追踪 ID、版本、耗时、原因码**:不记录提示全文、私人记忆、调用参数、
       密钥与异常响应体。

关联文档:
    - 设计与决策:docs/superpowers/specs/2026-12-22-bot-agent-design.md(§5、§7.1、§7.2)
    - 运维手册:docs/ops/bot-tools.md
    - 模型出站与原生工具能力:docs/ops/bot-model.md

文件信息:
    文件名称          bot/tools.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-22        shiliu153          搭子扩展 P2:工具登记、网关、date_diff 与执行记录
"""

import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from datetime import timezone as dt_timezone
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone as dj_timezone

from . import llm, prompt

logger = logging.getLogger(__name__)

#: 唯一允许工具的场景:正常轮次聊天(主动消息 / 记忆抽取 / 摘要 / 输出纠偏都不给工具)
SCENARIO_CHAT = "chat"
#: 工具策略版本:写进 ``BotToolRun.policy_version``,策略一改就跟着升
POLICY_VERSION = "p2.1"
#: 固定兜底文案:只告诉用户「没算出」,绝不把参数或内部错误当气泡发出去
FALLBACK_NOT_COMPUTED = "这个我这边没算出来,换个说法再问我一次吧。"
FALLBACK_AMBIGUOUS = "这个日子没说是哪一年的,你告诉我具体年份我再算。"
#: 客户端 / 模型传入这些字段一律拒绝(spec §5):账号、绑定、凭据、目的地址等
FORBIDDEN_FIELDS = frozenset({
    "account", "account_id", "user", "user_id", "binding", "binding_id",
    "credential", "credentials", "token", "access_token", "refresh_token",
    "api_key", "apikey", "secret", "password", "cookie", "authorization",
    "url", "uri", "host", "endpoint", "callback", "webhook", "target", "target_url",
    "destination", "phone", "email",
})
#: 工具能处理的日期范围:早于 1900 / 晚于 2100 判非法,避免离谱输入
MIN_TOOL_DATE = date(1900, 1, 1)
MAX_TOOL_DATE = date(2100, 12, 31)

#: 网关错误类别(写库与日志用短码,固定枚举)
ERR_UNKNOWN_TOOL = "unknown_tool"
ERR_SCENARIO_DENIED = "scenario_denied"
ERR_INVALID_ARGUMENTS = "invalid_arguments"
ERR_FORBIDDEN_FIELD = "forbidden_field"
ERR_UNKNOWN_FIELD = "unknown_field"
ERR_MISSING_FIELD = "missing_field"
ERR_INVALID_TYPE = "invalid_type"
ERR_INVALID_FORMAT = "invalid_format"
ERR_INVALID_VALUE = "invalid_value"
ERR_INTENT_MISMATCH = "intent_mismatch"
ERR_AMBIGUOUS_DATE = "ambiguous_date"
ERR_EXECUTION_FAILED = "execution_failed"
ERR_INVALID_OUTPUT = "invalid_output"
ERR_TIMEOUT = "timeout"
ERR_RESULT_TOO_LARGE = "result_too_large"
ERR_PROTOCOL = "protocol_error"
ERR_TOOLS_UNAVAILABLE = "tools_unavailable"

# 日期差问题的词面判据(网关的「用户原始意图」校验):要有「差多少」类问法 + 日期线索
_DIFF_RE = re.compile(r"(相差|差几|差多少|隔几|隔了?多少|还有(?:几|多少)天|多少天|几天|多久)")
_DATE_HINT_RE = re.compile(
    r"(\d{4}\s*[-/.年]\s*\d{1,2}|\d{1,2}\s*月\s*\d{1,2}\s*[日号]?|\d{1,2}\s*[-/]\s*\d{1,2}"
    r"|今天|明天|昨天|后天)")
_TODAY_WORDS = ("今天", "今日", "现在", "today")
_WHITESPACE_RE = re.compile(r"\s+")
# 文本里出现「name + arguments」或 tool_calls 形状时,视为模型把调用当气泡发出来了
_TOOL_PAYLOAD_RE = re.compile(r'"(?:tool_calls|arguments)"\s*:')


class ToolError(Exception):
    """工具执行器抛出的可归类失败(不携带用户可见文案)。"""

    def __init__(self, category: str):
        """构造一条工具失败。

        参数说明:
            category: 错误类别短码(如 ``invalid_format`` / ``out_of_range``)。

        返回参数:
            无返回值(异常对象)。

        使用示例:
            ``raise ToolError(ERR_INVALID_VALUE)``

        备注信息:
            消息文本只给日志分类用,不包含参数值;用户只会看到固定兜底文案。
        """
        super().__init__(category)
        self.category = category


@dataclass(frozen=True)
class ToolSpec:
    """一个工具的登记项(spec §5:名称、版本、说明、Schema、场景、范围、授权、超时、限额、执行器)。

    Attributes:
        name: 模型看到的工具名(也是网关查找键)。
        version: 工具版本;定义一改必须升版本(写进 ``BotToolRun``)。
        description: 给模型看的说明(受控文本,由仓库审核)。
        input_schema: 输入 JSON Schema(网关独立校验;``additionalProperties: false``)。
        output_schema: 输出 JSON Schema(执行后复查)。
        scenarios: 允许的场景(当前只有 ``chat``)。
        data_scope: 数据范围说明(纯函数不读任何外部数据)。
        auth: 授权方式(内置工具为 ``none``)。
        timeout_seconds: 单次执行超时(秒)。
        max_result_tokens: 结果 token 上限(与全局 ``BOT_TOOL_RESULT_MAX_TOKENS`` 取小)。
        executor: ``executor(arguments: dict) -> dict`` 的纯函数。
        intent: ``intent(user_text: str, arguments: dict) -> str``;返回空串表示意图校验通过。
    """

    name: str
    version: str
    description: str
    input_schema: dict
    output_schema: dict
    scenarios: tuple
    data_scope: str
    auth: str
    timeout_seconds: float
    max_result_tokens: int
    executor: object
    intent: object = None


@dataclass(frozen=True)
class GatewayResult:
    """网关校验结果:通过时带登记项与归一后的参数,不通过时只带错误类别。

    Attributes:
        ok: 是否通过。
        error_category: 不通过时的类别短码。
        spec: 通过时的 ``ToolSpec``。
        arguments: 通过时的参数副本。
    """

    ok: bool
    error_category: str = ""
    spec: ToolSpec | None = None
    arguments: dict = field(default_factory=dict)


@dataclass
class ExecutionResult:
    """一次工具执行的结果(值只在当次任务内传递,不落库)。

    Attributes:
        ok: 是否成功。
        value: 成功时的输出字典(对 date_diff 是 ``{"days": N}``)。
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


_TOOLS: dict[str, ToolSpec] = {}


def register(spec: ToolSpec) -> ToolSpec:
    """登记一个工具(同名覆盖:测试可临时替换执行器)。

    参数说明:
        spec: 工具登记项。

    返回参数:
        同一个 ``ToolSpec``(便于链式引用)。

    使用示例:
        ``register(ToolSpec(name="date_diff", ...))``

    备注信息:
        登记表在进程内:模块导入时登记内置工具,测试用 ``patch.dict`` 注入替身。
    """
    _TOOLS[str(spec.name)] = spec
    return spec


def all_tools() -> list[ToolSpec]:
    """按名称排序列出全部已登记工具。

    返回参数:
        ``ToolSpec`` 列表。

    使用示例:
        ``for spec in all_tools(): ...``(见 ``manage.py bot_tools list``)

    备注信息:
        排序只为输出稳定,与模型看到的顺序无关。
    """
    return sorted(_TOOLS.values(), key=lambda item: item.name)


def get_tool(name: str) -> ToolSpec | None:
    """按名称查已登记工具。

    参数说明:
        name: 工具名。

    返回参数:
        登记项;未登记返回 ``None``。

    使用示例:
        ``spec = get_tool("date_diff")``

    备注信息:
        未登记的工具一律由网关拒绝(``unknown_tool``),不会执行。
    """
    return _TOOLS.get(str(name or "").strip())


def visible_tools(scenario: str) -> list[ToolSpec]:
    """取某个场景下允许暴露给模型的工具。

    参数说明:
        scenario: 场景短码(当前只有 ``SCENARIO_CHAT``;空串表示不给)。

    返回参数:
        ``ToolSpec`` 列表(可能为空)。

    使用示例:
        ``specs = visible_tools(SCENARIO_CHAT)``(见 ``bot/orchestrator.py``)

    备注信息:
        筛选发生在网关之前:非允许场景连定义都不发给模型。
    """
    if not scenario:
        return []
    return [spec for spec in all_tools() if scenario in spec.scenarios]


def model_definitions(specs: list[ToolSpec]) -> list[dict]:
    """把登记项转成 OpenAI 兼容的 ``tools`` 数组(只给名称、说明、参数定义)。

    参数说明:
        specs: ``visible_tools`` 的结果。

    返回参数:
        工具定义列表;``specs`` 为空时返回空列表。

    使用示例:
        ``defs = model_definitions(visible_tools(SCENARIO_CHAT))``

    备注信息:
        执行器、数据范围、授权方式、超时都不进定义:模型只需要知道「叫什么、干什么、要什么参数」。
    """
    return [{
        "type": "function",
        "function": {
            "name": spec.name,
            "description": spec.description,
            "parameters": spec.input_schema,
        },
    } for spec in specs]


def definition_tokens(definitions: list[dict]) -> int:
    """估算工具定义的 token 数(计入本轮用量与预算,spec §7.2)。

    参数说明:
        definitions: ``model_definitions`` 的结果。

    返回参数:
        估算 token 数;空列表为 0。

    使用示例:
        ``stats["tool_definition_tokens"] = definition_tokens(defs)``

    备注信息:
        用 ``prompt.estimate_tokens`` 的同一口径(中文按 2 字符/token),只做量级比较。
    """
    if not definitions:
        return 0
    payload = json.dumps(definitions, ensure_ascii=False, sort_keys=True)
    return prompt.estimate_tokens(payload)


def result_text(value: dict) -> str:
    """把工具输出序列化成回填给模型的结果文本(确定性排序)。

    参数说明:
        value: 执行器的输出字典。

    返回参数:
        JSON 文本。

    使用示例:
        ``content = result_text({"days": 19})``

    备注信息:
        只用于当次任务的消息数组;不写日志、不落库。
    """
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _utcnow() -> datetime:
    """当前 UTC 时间(可被测试替换的时钟入口)。"""
    return datetime.now(dt_timezone.utc)


def timezone_name() -> str:
    """取「今天」使用的明确时区名。

    返回参数:
        时区名(默认 ``BOT_TOOL_TODAY_TIMEZONE``,缺省回落到 ``TIME_ZONE``)。

    使用示例:
        ``name = timezone_name()``

    备注信息:
        服务端时钟 + 固定时区是「今天」的唯一来源:不读用户定位、设备时区或日历。
    """
    configured = str(getattr(settings, "BOT_TOOL_TODAY_TIMEZONE", "") or "").strip()
    return configured or str(getattr(settings, "TIME_ZONE", "Asia/Shanghai"))


def today(tz_name: str | None = None) -> date:
    """服务端按明确时区解析的「今天」。

    参数说明:
        tz_name: 时区名;为空取 ``timezone_name()``。

    返回参数:
        该时区下的 ``datetime.date``。

    使用示例:
        ``d = today("Asia/Shanghai")``

    备注信息:
        ``date_diff`` 的 ``today`` 参数就靠它落地;测试用 ``patch("bot.tools._utcnow")`` 钉住。
    """
    zone = ZoneInfo(str(tz_name or timezone_name()))
    return _utcnow().astimezone(zone).date()


def _resolve_date(value: str) -> date:
    """把参数里的日期值解析成 ``date``(只接受 ``YYYY-MM-DD`` 或 ``today``)。"""
    if value == "today":
        return today()
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError) as exc:
        raise ToolError(ERR_INVALID_FORMAT) from exc


def _date_diff(arguments: dict) -> dict:
    """``date_diff`` 的执行器:返回两个日期相差的天数(``end - start``)。"""
    start = _resolve_date(str(arguments.get("start") or ""))
    end = _resolve_date(str(arguments.get("end") or ""))
    if not (MIN_TOOL_DATE <= start <= MAX_TOOL_DATE and MIN_TOOL_DATE <= end <= MAX_TOOL_DATE):
        raise ToolError(ERR_INVALID_VALUE)
    return {"days": (end - start).days}


def _date_grounded(text: str, value: str) -> bool:
    """判断模型给的日期能不能在用户原话里找到依据(缺年份 / 对不上都算不成立)。"""
    if value == "today":
        return any(word in text for word in _TODAY_WORDS)
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return False
    year, month, day = parsed.year, parsed.month, parsed.day
    full_forms = (
        f"{year}-{month:02d}-{day:02d}", f"{year}-{month}-{day}",
        f"{year}/{month}/{day}", f"{year}/{month:02d}/{day:02d}",
        f"{year}.{month}.{day}", f"{year}年{month}月{day}日",
        f"{year}年{month:02d}月{day:02d}日", f"{year}年{month}月{day}号",
    )
    if any(form in text for form in full_forms):
        return True
    # 「2027年5月1日到5月20日」:后一个日期省略年份,沿用文中出现过的同一年份
    if str(year) not in text:
        return False
    month_day_forms = (
        f"{month}月{day}日", f"{month}月{day}号",
        f"{month:02d}-{day:02d}", f"{month}/{day}", f"{month}.{day}",
    )
    return any(form in text for form in month_day_forms)


def _date_diff_intent(user_text: str, arguments: dict) -> str:
    """``date_diff`` 的意图校验:既要是日期差问题,两个日期也要有原话依据。"""
    text = _WHITESPACE_RE.sub("", str(user_text or ""))
    if not text or not _DIFF_RE.search(text) or not _DATE_HINT_RE.search(text):
        return ERR_INTENT_MISMATCH
    for key in ("start", "end"):
        if not _date_grounded(text, str(arguments.get(key) or "")):
            return ERR_AMBIGUOUS_DATE
    return ""


_DIFF_SCHEMA = {
    "type": "object",
    "properties": {
        "start": {"type": "string", "pattern": r"^(?:\d{4}-\d{2}-\d{2}|today)$",
                  "format": "date"},
        "end": {"type": "string", "pattern": r"^(?:\d{4}-\d{2}-\d{2}|today)$",
                "format": "date"},
    },
    "required": ["start", "end"],
    "additionalProperties": False,
}
_DIFF_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {"days": {"type": "integer"}},
    "required": ["days"],
    "additionalProperties": False,
}

register(ToolSpec(
    name="date_diff",
    version="1",
    description="计算两个日期相差的天数(end - start)。start / end 是 YYYY-MM-DD 的合法日期;"
                "说到今天时参数写 today,由服务端按固定时区解析;不接受表达式。",
    input_schema=_DIFF_SCHEMA,
    output_schema=_DIFF_OUTPUT_SCHEMA,
    scenarios=(SCENARIO_CHAT,),
    data_scope="public_dates_only",
    auth="none",
    timeout_seconds=1.0,
    max_result_tokens=64,
    executor=_date_diff,
    intent=_date_diff_intent,
))


def _type_ok(expected: str, value) -> bool:
    """JSON Schema 的基本类型判断(``bool`` 不算整数)。"""
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    return False


def _check_value(schema: dict, value) -> str:
    """按一个属性 Schema 校验取值;通过返回空串,否则返回错误类别。"""
    expected = str(schema.get("type") or "")
    if expected and not _type_ok(expected, value):
        return ERR_INVALID_TYPE
    enum = schema.get("enum")
    if enum is not None and value not in enum:
        return ERR_INVALID_VALUE
    if expected == "string":
        pattern = schema.get("pattern")
        if pattern and not re.fullmatch(str(pattern), value):
            return ERR_INVALID_FORMAT
        if schema.get("format") == "date" and value != "today":
            try:
                parsed = date.fromisoformat(value)
            except ValueError:
                return ERR_INVALID_FORMAT
            if not (MIN_TOOL_DATE <= parsed <= MAX_TOOL_DATE):
                return ERR_INVALID_VALUE
        if "minLength" in schema and len(value) < int(schema["minLength"]):
            return ERR_INVALID_VALUE
        if "maxLength" in schema and len(value) > int(schema["maxLength"]):
            return ERR_INVALID_VALUE
    if expected in ("integer", "number"):
        if "minimum" in schema and value < schema["minimum"]:
            return ERR_INVALID_VALUE
        if "maximum" in schema and value > schema["maximum"]:
            return ERR_INVALID_VALUE
    if expected == "array":
        if "maxItems" in schema and len(value) > int(schema["maxItems"]):
            return ERR_INVALID_VALUE
        items = schema.get("items")
        if isinstance(items, dict):
            for item in value:
                error = _check_value(items, item)
                if error:
                    return error
    if expected == "object":
        return _check_object(schema, value)
    return ""


def _check_object(schema: dict, value) -> str:
    """校验一个对象值:必填、未知字段(``additionalProperties: false``)与各属性。"""
    if not isinstance(value, dict):
        return ERR_INVALID_TYPE
    properties = schema.get("properties") or {}
    for key in schema.get("required") or []:
        if key not in value:
            return ERR_MISSING_FIELD
    if schema.get("additionalProperties") is False:
        for key in value:
            if key not in properties:
                return ERR_UNKNOWN_FIELD
    for key, item in value.items():
        sub_schema = properties.get(key)
        if not isinstance(sub_schema, dict):
            continue
        error = _check_value(sub_schema, item)
        if error:
            return error
    return ""


def _has_forbidden_field(value) -> bool:
    """递归判断参数里有没有禁用字段(账号 / 绑定 / 凭据 / 目的地址等)。"""
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).strip().lower() in FORBIDDEN_FIELDS:
                return True
            if _has_forbidden_field(item):
                return True
    elif isinstance(value, list):
        return any(_has_forbidden_field(item) for item in value)
    return False


def validate(name: str, arguments, *, user_text: str, scenario: str) -> GatewayResult:
    """网关校验:登记、场景、禁用字段、Schema 与用户原始意图。

    参数说明:
        name: 模型提出的工具名。
        arguments: 模型给出的参数(必须是 ``dict``)。
        user_text: 用户这一轮的原始输入(意图校验只读它,不信模型转述)。
        scenario: 当前场景(仅 ``chat`` 允许工具)。

    返回参数:
        ``GatewayResult``;``ok`` 为 False 时执行器**一次都不会被调用**。

    使用示例:
        ``checked = validate("date_diff", {"start": "today", "end": "2027-05-20"},
        user_text=turn.user_text, scenario="chat")``

    备注信息:
        校验顺序固定:未登记 → 场景 → 结构 → 禁用字段 → 必填 / 未知字段 / 类型 / 格式 /
        范围 → 意图。每步失败都只返回短码,不回显参数值(避免把私有内容带进日志)。
    """
    spec = get_tool(str(name or ""))
    if spec is None:
        return GatewayResult(False, ERR_UNKNOWN_TOOL)
    if not scenario or scenario not in spec.scenarios:
        return GatewayResult(False, ERR_SCENARIO_DENIED)
    if not isinstance(arguments, dict):
        return GatewayResult(False, ERR_INVALID_ARGUMENTS)
    if _has_forbidden_field(arguments):
        return GatewayResult(False, ERR_FORBIDDEN_FIELD)
    error = _check_object(spec.input_schema, arguments)
    if error:
        return GatewayResult(False, error)
    if spec.intent is not None:
        error = str(spec.intent(str(user_text or ""), arguments) or "")
        if error:
            return GatewayResult(False, error)
    return GatewayResult(True, "", spec, dict(arguments))


def execute(spec: ToolSpec, arguments: dict, *,
            timeout_seconds: float | None = None) -> ExecutionResult:
    """执行一个已通过网关校验的工具并复查输出。

    参数说明:
        spec: 登记项。
        arguments: 已经归一并通过校验的参数。
        timeout_seconds: 本次允许的执行秒数;为空取 ``spec.timeout_seconds``。
            调用方还会用整轮剩余时间与 ``BOT_TOOL_TIMEOUT_SECONDS`` 收紧它。

    返回参数:
        ``ExecutionResult``;失败时带错误类别,绝不带异常响应体。

    使用示例:
        ``result = execute(spec, checked.arguments, timeout_seconds=5.0)``

    备注信息:
        纯函数无法中途打断,超时按「返回时已超限」判定后丢弃结果;异常只记类型名,
        不把消息正文写进日志(可能夹带参数或内部细节)。
    """
    limit = float(timeout_seconds if timeout_seconds is not None else spec.timeout_seconds)
    limit = max(0.001, limit)
    started = time.monotonic()
    try:
        value = spec.executor(arguments)
    except ToolError as exc:
        elapsed = int((time.monotonic() - started) * 1000)
        return ExecutionResult(False, error_category=str(exc.category or ERR_EXECUTION_FAILED),
                               latency_ms=elapsed)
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
    error = _check_object(spec.output_schema, value)
    if error:
        return ExecutionResult(False, error_category=ERR_INVALID_OUTPUT, latency_ms=elapsed)
    text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    tokens = prompt.estimate_tokens(text)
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
        step: 步骤号(首期恒为 1)。
        tool_name: 工具名(未登记名截断到 64 字符,不存参数)。
        tool_version: 工具版本与策略版本(``tool_version`` 为空时写 ``unknown``)。
        definition_tokens: 本轮工具定义的估算 token 数。

    返回参数:
        ``(BotToolRun 或 None, 状态)``:成功时状态为 ``claimed``;失败时返回已有行的状态
        (``running`` / ``unknown`` / ``succeeded`` ...),表示这一步已有人认领过。

    使用示例:
        ``run, state = claim_step(turn, tool_name="date_diff", tool_version="1")``

    备注信息:
        认领靠 ``(turn, step)`` 联合唯一约束:``create`` 撞约束(``IntegrityError``)就是
        重复投递。重复投递遇到「运行中 / 结果未知」不再执行,由调用方给明确失败提示。
    """
    from .models import BotToolRun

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

    备注信息:
        日志只留追踪 ID、工具与版本、策略版本、状态、耗时与原因码 —— 不记参数与结果。
    """
    run.status = status
    run.error_category = str(error_category or "")[:32]
    run.latency_ms = max(0, int(latency_ms or 0))
    run.queue_ms = max(0, int(queue_ms or 0))
    run.result_tokens = max(0, int(result_tokens or 0))
    run.save(update_fields=["status", "error_category", "latency_ms", "queue_ms",
                            "result_tokens", "updated_at"])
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
        ``if looks_like_tool_call_text(result.text): 回固定兜底``

    备注信息:
        这里**只检测不执行**:模型走正文说的「调用」一律不算工具请求,也不允许原样当气泡发出去
        (会泄漏参数)。
    """
    text = str(raw or "")
    if _TOOL_PAYLOAD_RE.search(text):
        return True
    payload = prompt.parse_json_object(text)
    if isinstance(payload, dict):
        if "tool_calls" in payload:
            return True
        if "name" in payload and "arguments" in payload:
            return True
    return False


# 原生工具能力验证用的探测工具定义(不登记进登记表,不对用户暴露)
_PROBE_DEFINITION = {
    "type": "function",
    "function": {
        "name": "echo",
        "description": "把 value 原样返回。",
        "parameters": {
            "type": "object",
            "properties": {"value": {"type": "integer"}},
            "required": ["value"],
            "additionalProperties": False,
        },
    },
}


def verify_native(config, timeout: float = 10.0) -> bool:
    """向真实模型发一次最小工具请求,验证它是否支持原生工具调用(spec §5)。

    参数说明:
        config: ``BotModelConfig`` 实例。
        timeout: 本次探测的超时(秒)。

    返回参数:
        True 表示返回了合法的原生 ``tool_calls``;失败写回 ``tools_verified=False``。

    使用示例:
        ``ok = verify_native(config)``(见 ``manage.py bot_tools verify``)

    备注信息:
        只在运维命令 / 后台任务里跑,余额与网络由运营掌握;响应路径绝不调它。
        结果写进 ``BotModelConfig.tools_verified``:验证失败时保留普通对话与 RAG,
        不向模型提供任何工具。
    """
    ok = False
    messages = [{"role": "user", "content": "请调用 echo 工具,把 value 设为 1。"}]
    try:
        result = llm.chat_complete(config, messages, tools=[_PROBE_DEFINITION],
                                   max_tokens=128, timeout=timeout, attempts=1)
    except llm.LlmError:
        ok = False
    except Exception as exc:  # noqa: BLE001  密钥解不开等配置问题同样算验证失败
        logger.warning("原生工具能力验证失败 config=%s err=%s",
                       getattr(config, "pk", None), type(exc).__name__)
        ok = False
    else:
        ok = (not result.protocol_error and len(result.tool_calls) == 1
              and result.tool_calls[0].name == "echo")
    if getattr(config, "pk", None):
        from .models import BotModelConfig

        BotModelConfig.objects.filter(pk=config.pk).update(tools_verified=bool(ok))
    logger.info("原生工具能力验证 config=%s ok=%s", getattr(config, "pk", None), ok)
    return ok


def prune(dry_run: bool = False, days: int | None = None) -> int:
    """删除超过保留期的 ``BotToolRun`` 记录(默认 14 天,spec §7.1)。

    参数说明:
        dry_run: True 时只统计不删除。
        days: 覆盖 ``BOT_TOOL_RETENTION_DAYS`` 的保留期(天)。

    返回参数:
        命中(或已删除)的行数。

    使用示例:
        ``deleted = prune()``(见 ``bot.tasks.prune_tool_runs``)

    备注信息:
        只删工具运行记录,不动 ``BotTurn``:轮次另有 180 天打码口径。
        保留期必须为正整数天,给 0 直接报错(不静默清空整表)。
    """
    from .models import BotToolRun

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
