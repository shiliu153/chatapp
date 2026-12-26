"""内置工具 ``date_diff``:LangChain ``StructuredTool`` + Pydantic 参数模型。

设计要点:
    - 输入用 Pydantic 模型(``DateDiffArgs``:``start`` / ``end``,接受 ``YYYY-MM-DD``、字面量
      ``today`` 或缺年份的 ``MM-DD``),输出 ``{"days": N, "start": ..., "end": ...}``;不接受
      表达式;
    - 「今天」由服务端按 ``BOT_TOOL_TODAY_TIMEZONE`` 解析(不读定位、设备时区或日历);
    - 缺年份的月日由服务端确定性解析:原话 / 同次参数里出现过 4 位年份就沿用该年,否则取
      「今天之后最近的该月日」(今天当天算今天);原话带相对年份词或模型自己猜年份仍然拒绝;
    - 网关的意图校验(``_date_diff_intent``)要求日期能在用户原话里找到依据:对不上原话 /
      缺年份的月日不在原话里一律拒绝。
"""

import re
from datetime import date, datetime, timedelta
from datetime import timezone as dt_timezone
from zoneinfo import ZoneInfo

from django.conf import settings
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ConfigDict, Field

from .registry import (ERR_AMBIGUOUS_DATE, ERR_INVALID_FORMAT, ERR_INVALID_VALUE,
                       ERR_INTENT_MISMATCH, MAX_TOOL_DATE, MIN_TOOL_DATE, SCENARIO_CHAT,
                       SCENARIO_DATE_SUBTASK, ToolError, ToolSpec, register)

#: 日期差问题的词面判据(网关的「用户原始意图」校验):要有「差多少」类问法 + 日期线索
_DIFF_RE = re.compile(r"(相差|差几|差多少|隔几|隔了?多少|还有(?:几|多少)天|多少天|几天|多久)")
_DATE_HINT_RE = re.compile(
    r"(\d{4}\s*[-/.年]\s*\d{1,2}|\d{1,2}\s*月\s*\d{1,2}\s*[日号]?|\d{1,2}\s*[-/]\s*\d{1,2}"
    r"|今天|明天|昨天|后天)")
#: 公开别名：复合任务路由复用同一词面口径（差多少 / 还有几天 + 日期线索）
DIFF_RE = _DIFF_RE
DATE_HINT_RE = _DATE_HINT_RE
_TODAY_WORDS = ("今天", "今日", "现在", "today")
_WHITESPACE_RE = re.compile(r"\s+")
#: 明确的起止关系词（复合日期子任务要求端点顺序清楚，缺了就只追问）
_ORDER_CUE_RE = re.compile(r"到|至|之间")
#: 合法日期值的字面形状：完整日期 / 缺年份月日 / 今天
_DATE_VALUE_PATTERN = r"^(?:\d{4}-\d{2}-\d{2}|\d{2}-\d{2}|today)$"
#: 缺年份月日（如 ``05-20``）与完整 ISO 日期
_MONTH_DAY_RE = re.compile(r"^(\d{2})-(\d{2})$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
#: 原话里的 4 位年份 / 相对年份词（相对年份词没给具体年,保持拒绝）
_YEAR_RE = re.compile(r"(?<!\d)(?:19|20|21)\d{2}(?!\d)")
_RELATIVE_YEAR_RE = re.compile(r"去年|今年|明年|前年|后年")

_DIFF_SCHEMA = {
    "type": "object",
    "properties": {
        "start": {"type": "string", "pattern": _DATE_VALUE_PATTERN,
                  "format": "date_or_month_day"},
        "end": {"type": "string", "pattern": _DATE_VALUE_PATTERN,
                "format": "date_or_month_day"},
    },
    "required": ["start", "end"],
    "additionalProperties": False,
}
_DIFF_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "days": {"type": "integer"},
        "start": {"type": "string"},
        "end": {"type": "string"},
    },
    "required": ["days", "start", "end"],
    "additionalProperties": False,
}


class DateDiffArgs(BaseModel):
    """``date_diff`` 的参数模型(严格:不允许多余字段)。

    两个字段都接受 ``YYYY-MM-DD``、字面量 ``today`` 或缺年份的 ``MM-DD``(如 ``05-20``)。
    """

    model_config = ConfigDict(extra="forbid")

    start: str = Field(pattern=_DATE_VALUE_PATTERN,
                       description="起始日期:YYYY-MM-DD;今天写 today;缺年份写 MM-DD(如 05-20)")
    end: str = Field(pattern=_DATE_VALUE_PATTERN,
                     description="结束日期:YYYY-MM-DD;今天写 today;缺年份写 MM-DD(如 05-20)")


def _utcnow() -> datetime:
    """当前 UTC 时间(可被测试替换的时钟入口)。"""
    return datetime.now(dt_timezone.utc)


def timezone_name() -> str:
    """取「今天」使用的明确时区名。

    返回参数:
        时区名(默认 ``BOT_TOOL_TODAY_TIMEZONE``,缺省回落到 ``TIME_ZONE``)。

    使用示例:
        ``name = timezone_name()``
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
    """
    zone = ZoneInfo(str(tz_name or timezone_name()))
    return _utcnow().astimezone(zone).date()


def _month_day_forms(month: int, day: int) -> tuple[str, ...]:
    """列出月日在原话里可能出现的写法(按去空白后的紧凑文本比对)。

    参数说明:
        month: 月(1–12)。
        day: 日(1–31)。

    返回参数:
        写法元组(``M月D日`` / ``M月D号`` / ``MM-DD`` / ``M-DD`` / ``M/D`` / ``M.D``)。

    使用示例:
        ``"5月20日" in _month_day_forms(5, 20)``
    """
    return (f"{month}月{day}日", f"{month}月{day}号",
            f"{month:02d}-{day:02d}", f"{month}-{day}",
            f"{month}/{day}", f"{month:02d}/{day:02d}", f"{month}.{day}")


def _valid_month_day(month: int, day: int) -> bool:
    """判断月日是否合法(``02-29`` 按闰年算合法,``02-30`` 不合法)。

    参数说明:
        month: 月。
        day: 日。

    返回参数:
        True 表示这个月日在某个闰年里存在。

    使用示例:
        ``_valid_month_day(2, 29)`` 为 True,``_valid_month_day(2, 30)`` 为 False
    """
    try:
        date(2000, month, day)   # 2000 是闰年:二月二十九算合法月日
    except ValueError:
        return False
    return True


def _resolve_month_day(month: int, day: int, *, year_hint: int | None = None) -> date:
    """把缺年份月日解析成具体日期(原话有年用该年,否则取今天之后最近的该月日)。

    参数说明:
        month: 月。
        day: 日。
        year_hint: 4 位年份;为空时按「今天之后最近」(今天当天算今天,闰年日找最近的闰年)。

    返回参数:
        ``date`` 对象;月日非法、给定年份里没有这天或超出日期范围抛
        ``ToolError(ERR_INVALID_VALUE)``。

    使用示例:
        ``_resolve_month_day(5, 20)``(今天 2026-12-26)得到 ``date(2027, 5, 20)``
    """
    if not _valid_month_day(month, day):
        raise ToolError(ERR_INVALID_VALUE)
    if year_hint is not None:
        try:
            resolved = date(int(year_hint), month, day)
        except ValueError as exc:
            raise ToolError(ERR_INVALID_VALUE) from exc
        if not (MIN_TOOL_DATE <= resolved <= MAX_TOOL_DATE):
            raise ToolError(ERR_INVALID_VALUE)
        return resolved
    current = today()
    for offset in range(0, 9):   # 闰年最多隔 8 年(例如 2096 年之后的 02-29)
        try:
            candidate = date(current.year + offset, month, day)
        except ValueError:
            continue
        if candidate < current:
            continue
        if candidate > MAX_TOOL_DATE:
            break
        return candidate
    raise ToolError(ERR_INVALID_VALUE)


def _resolve_date(value: str, *, year_hint: int | None = None) -> date:
    """把参数里的日期值解析成 ``date``(``YYYY-MM-DD`` / ``today`` / 缺年份的 ``MM-DD``)。

    参数说明:
        value: 模型给的日期字符串。
        year_hint: 缺年份月日要落的 4 位年份(来自原话或同次参数);为空时取今天之后
            最近的该月日(今天当天算今天)。

    返回参数:
        ``date`` 对象;格式不对抛 ``ToolError(ERR_INVALID_FORMAT)``,月日非法或超出
        日期范围抛 ``ToolError(ERR_INVALID_VALUE)``。

    使用示例:
        ``_resolve_date("05-20", year_hint=2027)`` 得到 ``date(2027, 5, 20)``
    """
    if value == "today":
        return today()
    missing = _MONTH_DAY_RE.fullmatch(str(value))
    if missing:
        return _resolve_month_day(int(missing.group(1)), int(missing.group(2)),
                                  year_hint=year_hint)
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError) as exc:
        raise ToolError(ERR_INVALID_FORMAT) from exc


def resolve_date(value: str, *, year_hint: int | None = None) -> date:
    """公开的日期值解析:``YYYY-MM-DD`` / ``today`` / 缺年份的 ``MM-DD``(与工具同一口径)。

    参数说明:
        value: 日期值字符串。
        year_hint: 缺年份月日要落的 4 位年份;为空时取今天之后最近的该月日。

    返回参数:
        ``date`` 对象;格式不对抛 ``ToolError(ERR_INVALID_FORMAT)``,月日非法抛
        ``ToolError(ERR_INVALID_VALUE)``。

    使用示例:
        ``resolve_date("today")``
    """
    return _resolve_date(value, year_hint=year_hint)


def _date_diff_tool(start: str, end: str) -> dict:
    """``date_diff`` 的执行器:返回两个日期相差的天数(``end - start``)与实际用的日期。

    参数说明:
        start: 起始日期(``YYYY-MM-DD``、``today`` 或缺年份的 ``MM-DD``)。
        end: 结束日期(写法同 ``start``)。

    返回参数:
        ``{"days": N, "start": "YYYY-MM-DD", "end": "YYYY-MM-DD"}``。

    使用示例:
        ``_date_diff_tool("2027-05-01", "2027-05-20")`` 得到
        ``{"days": 19, "start": "2027-05-01", "end": "2027-05-20"}``
    """
    start_date = _resolve_date(str(start or ""))
    end_date = _resolve_date(str(end or ""))
    if not (MIN_TOOL_DATE <= start_date <= MAX_TOOL_DATE
            and MIN_TOOL_DATE <= end_date <= MAX_TOOL_DATE):
        raise ToolError(ERR_INVALID_VALUE)
    return {"days": (end_date - start_date).days,
            "start": start_date.isoformat(), "end": end_date.isoformat()}


def _date_diff(arguments: dict) -> dict:
    """``date_diff`` 的字典入口(网关校验通过后的执行器)。

    参数说明:
        arguments: 已通过网关校验的参数 ``{"start", "end"}``(缺年份月日已归一成完整日期)。

    返回参数:
        ``{"days": N, "start": "YYYY-MM-DD", "end": "YYYY-MM-DD"}``。

    使用示例:
        ``_date_diff({"start": "2027-05-01", "end": "2027-05-20"})``
    """
    return _date_diff_tool(str(arguments.get("start") or ""), str(arguments.get("end") or ""))


def _date_grounded(text: str, value: str) -> bool:
    """判断模型给的日期能不能在用户原话里找到依据(对不上原话一律不成立)。

    参数说明:
        text: 去掉空白后的用户原话。
        value: 模型给的日期值(``YYYY-MM-DD`` / ``today`` / 缺年份的 ``MM-DD``)。

    返回参数:
        True 表示原话里有这个日期;缺年份月日只要求原话里有对应月日表达(不拿「原话有某个
        年份」当依据),``today`` 要求原话有今天类词。

    使用示例:
        ``_date_grounded("2027年5月1日到5月20日相差几天", "05-20")``
    """
    if value == "today":
        return any(word in text for word in _TODAY_WORDS)
    missing = _MONTH_DAY_RE.fullmatch(str(value))
    if missing:
        month, day = int(missing.group(1)), int(missing.group(2))
        return any(form in text for form in _month_day_forms(month, day))
    try:
        parsed = date.fromisoformat(str(value))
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
    return any(form in text for form in _month_day_forms(month, day))


def _date_diff_intent(user_text: str, arguments: dict) -> str:
    """``date_diff`` 的意图校验:既要是日期差问题,两个日期也要有原话依据。

    参数说明:
        user_text: 用户这一轮的原始输入。
        arguments: 模型给出的参数(缺年份月日按原话里的月日表达校验)。

    返回参数:
        空串表示通过;否则是错误类别短码(``intent_mismatch`` / ``ambiguous_date``)。

    使用示例:
        ``_date_diff_intent("2027年5月1日到5月20日相差几天", {"start": "2027-05-01", ...})``

    备注信息:
        缺年份月日的年份沿用 / 「今天之后最近」解析在 ``_normalize_arguments`` 里做;
        这里只负责「原话有没有依据」。
    """
    text = _WHITESPACE_RE.sub("", str(user_text or ""))
    if not text or not _DIFF_RE.search(text) or not _DATE_HINT_RE.search(text):
        return ERR_INTENT_MISMATCH
    for key in ("start", "end"):
        if not _date_grounded(text, str(arguments.get(key) or "")):
            return ERR_AMBIGUOUS_DATE
    return ""


def _date_clause_check(clause: str, arguments: dict) -> str:
    """复合日期子任务的子句校验：参数要匹配日期子句本身，且端点顺序要明确。

    参数说明:
        clause: 已验证的日期子句原文（不是整句）。
        arguments: 模型给出的参数。

    返回参数:
        空串表示通过；否则是错误类别短码（``intent_mismatch`` / ``ambiguous_date``）。

    使用示例:
        ``_date_clause_check("顺便算下 2026-12-24 到 2027-01-01 差几天", args)``

    备注信息:
        整句的意图校验仍由 ``_date_diff_intent`` 单独做；这里防的是「拿产品子句里的数字 /
        日期去过 ``_date_grounded``」，以及「两个日期先后不明」。
    """
    error = _date_diff_intent(str(clause or ""), arguments)
    if error:
        return error
    text = _WHITESPACE_RE.sub("", str(clause or ""))
    if not _ORDER_CUE_RE.search(text):
        return ERR_AMBIGUOUS_DATE
    return ""


def _year_candidates(arguments: dict, text: str) -> set[int]:
    """列出缺年份参数可以沿用的 4 位年份(同次参数里的完整日期 + 原话里的 4 位年份)。

    参数说明:
        arguments: 模型给出的参数(含完整日期与缺年份月日)。
        text: 去掉空白后的原话(复合日期子任务是已验证的日期子句)。

    返回参数:
        年份集合;空集表示原话与参数里都没有年份。

    使用示例:
        ``_year_candidates({"start": "2027-05-01", "end": "05-20"}, "2027年5月1日到5月20日")``
    """
    years: set[int] = set()
    for key in ("start", "end"):
        value = str(arguments.get(key) or "")
        if _ISO_DATE_RE.fullmatch(value):
            years.add(date.fromisoformat(value).year)
    years.update(int(found) for found in _YEAR_RE.findall(text))
    return years


def _normalize_arguments(arguments: dict, text: str) -> dict:
    """把缺年份的 ``MM-DD`` 参数解析成 ``YYYY-MM-DD``(网关校验通过后的确定性归一)。

    参数说明:
        arguments: 已通过 Schema 与意图校验的参数副本。
        text: 取年份依据的原话(复合日期子任务传已验证的日期子句)。

    返回参数:
        归一后的参数副本(完整日期 / ``today`` 原样保留);原话带相对年份词(去年 / 今年 /
        明年等)或能沿用的年份不止一个时抛 ``ToolError(ERR_AMBIGUOUS_DATE)``,月日非法抛
        ``ToolError(ERR_INVALID_VALUE)``。

    使用示例:
        ``_normalize_arguments({"start": "today", "end": "05-20"}, "今天到5月20日还差几天")``
    """
    normalized = dict(arguments)
    missing = [key for key in ("start", "end")
               if _MONTH_DAY_RE.fullmatch(str(normalized.get(key) or ""))]
    if not missing:
        return normalized
    compact = _WHITESPACE_RE.sub("", str(text or ""))
    if _RELATIVE_YEAR_RE.search(compact):
        raise ToolError(ERR_AMBIGUOUS_DATE)
    years = _year_candidates(normalized, compact)
    if len(years) > 1:
        raise ToolError(ERR_AMBIGUOUS_DATE)
    year_hint = next(iter(years), None)
    for key in missing:
        normalized[key] = _resolve_date(str(normalized[key]),
                                        year_hint=year_hint).isoformat()
    return normalized


#: 模块级别名:计划里的 ``agent.tools.date_diff.args_schema``
args_schema = DateDiffArgs

DATE_DIFF = StructuredTool.from_function(
    func=_date_diff_tool,
    name="date_diff",
    description=("计算两个日期相差的天数(end - start)。start / end 用 YYYY-MM-DD 的合法日期;"
                 "说到今天时参数写 today,由服务端按固定时区解析;原话只说了月日、没提年份时"
                 "就照原话写 MM-DD(如 05-20),不要自己补年份;服务端按原话里的年份或今天"
                 "之后最近的该月日解析。不接受表达式。结果含 days 与实际使用的 start / end。"),
    args_schema=DateDiffArgs,
    handle_tool_error=False,
)

register(ToolSpec(
    name="date_diff",
    version="2",
    description=DATE_DIFF.description,
    input_schema=_DIFF_SCHEMA,
    output_schema=_DIFF_OUTPUT_SCHEMA,
    scenarios=(SCENARIO_CHAT, SCENARIO_DATE_SUBTASK),
    data_scope="public_dates_only",
    auth="none",
    timeout_seconds=1.0,
    max_result_tokens=64,
    executor=_date_diff,
    intent=_date_diff_intent,
    clause_check=_date_clause_check,
    normalize=_normalize_arguments,
    tool=DATE_DIFF,
))
