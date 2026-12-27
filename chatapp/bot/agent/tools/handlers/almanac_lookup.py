"""本地 almanac_lookup 处理器：黄历宜忌（娱乐参考）。"""

import re
from datetime import date
from zoneinfo import ZoneInfo

from django.conf import settings
from lunar_python import Solar

from ..registry import ToolError
from . import LocalHandler, install
from .date_diff import _resolve_date as _diff_resolve_date

_ERROR = "invalid_value"
_ASK_RE = re.compile(r"黄历|宜忌|宜什么|忌什么|吉日|冲煞|适合(?:干|做)|有什么宜")
_MIN_DATE = date(1900, 1, 1)
_MAX_DATE = date(2100, 12, 31)


def _resolve_date(value):
    """把 YYYY-MM-DD / today / MM-DD 解析为完整日期（1900-2100）。"""
    try:
        parsed = _diff_resolve_date(str(value or ""))
    except ToolError as exc:
        raise ToolError(_ERROR) from exc
    if not (_MIN_DATE <= parsed <= _MAX_DATE):
        raise ToolError(_ERROR)
    return parsed


def _executor(arguments):
    """返回指定公历日期的农历文本、宜、忌与冲煞。"""
    target = _resolve_date(arguments.get("date"))
    lunar = Solar.fromYmd(target.year, target.month, target.day).getLunar()
    yi = [item for item in (lunar.getDayYi() or []) if item][:6]
    ji = [item for item in (lunar.getDayJi() or []) if item][:6]
    chong = " ".join(str(x) for x in (lunar.getDayChongDesc(), lunar.getDaySha()) if x)
    return {"date": arguments["date"], "lunar_date": lunar.toString(),
            "yi": yi, "ji": ji, "chong_sha": chong}


def _intent(text, arguments):
    """原话必须像在问黄历吉凶。"""
    return "" if _ASK_RE.search(str(text or "")) else "intent_mismatch"


install(LocalHandler(key="almanac_lookup", executor=_executor, intent=_intent))
