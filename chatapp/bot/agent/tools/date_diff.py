"""内置工具 ``date_diff``:LangChain ``StructuredTool`` + Pydantic 参数模型。

设计要点:
    - 输入用 Pydantic 模型(``DateDiffArgs``:``start`` / ``end``,接受 ``YYYY-MM-DD`` 或 ``today``),
      输出 ``{"days": N}``;不接受表达式;
    - 「今天」由服务端按 ``BOT_TOOL_TODAY_TIMEZONE`` 解析(不读定位、设备时区或日历);
    - 网关的意图校验(``_date_diff_intent``)要求日期能在用户原话里找到依据:缺年份 / 对不上
      一律拒绝(先追问,不猜)。
"""

import re
from datetime import date, datetime, timedelta
from datetime import timezone as dt_timezone
from zoneinfo import ZoneInfo

from django.conf import settings
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ConfigDict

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


class DateDiffArgs(BaseModel):
    """``date_diff`` 的参数模型(严格:不允许多余字段)。"""

    model_config = ConfigDict(extra="forbid")

    start: str
    end: str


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


def _resolve_date(value: str) -> date:
    """把参数里的日期值解析成 ``date``(只接受 ``YYYY-MM-DD`` 或 ``today``)。

    参数说明:
        value: 模型给的日期字符串。

    返回参数:
        ``date`` 对象;格式不对抛 ``ToolError(ERR_INVALID_FORMAT)``。

    使用示例:
        ``_resolve_date("2027-05-01")``
    """
    if value == "today":
        return today()
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError) as exc:
        raise ToolError(ERR_INVALID_FORMAT) from exc


def resolve_date(value: str) -> date:
    """公开的日期值解析:只接受 ``YYYY-MM-DD`` 或 ``today``(与工具同一口径)。

    参数说明:
        value: 日期值字符串。

    返回参数:
        ``date`` 对象;格式不对抛 ``ToolError(ERR_INVALID_FORMAT)``。

    使用示例:
        ``resolve_date("today")``
    """
    return _resolve_date(value)


def _date_diff_tool(start: str, end: str) -> dict:
    """``date_diff`` 的执行器:返回两个日期相差的天数(``end - start``)。

    参数说明:
        start: 起始日期(``YYYY-MM-DD`` 或 ``today``)。
        end: 结束日期(``YYYY-MM-DD`` 或 ``today``)。

    返回参数:
        ``{"days": N}``。

    使用示例:
        ``_date_diff_tool("2027-05-01", "2027-05-20")`` 得到 ``{"days": 19}``
    """
    start_date = _resolve_date(str(start or ""))
    end_date = _resolve_date(str(end or ""))
    if not (MIN_TOOL_DATE <= start_date <= MAX_TOOL_DATE
            and MIN_TOOL_DATE <= end_date <= MAX_TOOL_DATE):
        raise ToolError(ERR_INVALID_VALUE)
    return {"days": (end_date - start_date).days}


def _date_diff(arguments: dict) -> dict:
    """``date_diff`` 的字典入口(网关校验通过后的执行器)。

    参数说明:
        arguments: 已通过网关校验的参数 ``{"start", "end"}``。

    返回参数:
        ``{"days": N}``。

    使用示例:
        ``_date_diff({"start": "2027-05-01", "end": "2027-05-20"})``
    """
    return _date_diff_tool(str(arguments.get("start") or ""), str(arguments.get("end") or ""))


def _date_grounded(text: str, value: str) -> bool:
    """判断模型给的日期能不能在用户原话里找到依据(缺年份 / 对不上都算不成立)。

    参数说明:
        text: 去掉空白后的用户原话。
        value: 模型给的日期值(``YYYY-MM-DD`` 或 ``today``)。

    返回参数:
        True 表示原话里有这个日期(或明确说了今天)。

    使用示例:
        ``_date_grounded("2027年5月1日到5月20日相差几天", "2027-05-20")``
    """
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
    """``date_diff`` 的意图校验:既要是日期差问题,两个日期也要有原话依据。

    参数说明:
        user_text: 用户这一轮的原始输入。
        arguments: 模型给出的参数。

    返回参数:
        空串表示通过;否则是错误类别短码(``intent_mismatch`` / ``ambiguous_date``)。

    使用示例:
        ``_date_diff_intent("2027年5月1日到5月20日相差几天", {"start": "2027-05-01", ...})``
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


#: 模块级别名:计划里的 ``agent.tools.date_diff.args_schema``
args_schema = DateDiffArgs

DATE_DIFF = StructuredTool.from_function(
    func=_date_diff_tool,
    name="date_diff",
    description=("计算两个日期相差的天数(end - start)。start / end 是 YYYY-MM-DD 的合法日期;"
                 "说到今天时参数写 today,由服务端按固定时区解析;不接受表达式。"),
    args_schema=DateDiffArgs,
    handle_tool_error=False,
)

register(ToolSpec(
    name="date_diff",
    version="1",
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
    tool=DATE_DIFF,
))
