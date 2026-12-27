"""本地 lunar_calendar 处理器：公农历转换、农历节日与节气（lunar-python）。"""

import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from lunar_python import Lunar, Solar

from ..registry import ToolError
from . import LocalHandler, install

_ERROR = "invalid_value"
_FESTIVALS = {"春节": (1, 1), "元宵": (1, 15), "端午": (5, 5), "七夕": (7, 7),
              "中秋": (8, 15), "重阳": (9, 9), "腊八": (12, 8)}
_MIN_DATE = date(1900, 1, 1)
_MAX_DATE = date(2100, 12, 31)


def _lunar_text(lunar):
    """拼出中文农历日期文本。"""
    return f"{lunar.getYearInGanZhi()}年{lunar.getMonthInChinese()}月{lunar.getDayInChinese()}"


def _today():
    """按服务端配置时区返回今天的日期。"""
    tz = str(getattr(settings, "BOT_TOOL_TODAY_TIMEZONE", "") or "Asia/Shanghai")
    return datetime.now(ZoneInfo(tz)).date()


def _parse_solar(value):
    """解析 ``YYYY-MM-DD`` 或 ``today`` 并校验 1900-2100 范围。"""
    text = str(value or "")
    if text == "today":
        parsed = _today()
    else:
        try:
            parsed = date.fromisoformat(text)
        except ValueError as exc:
            raise ToolError(_ERROR) from exc
    if not (_MIN_DATE <= parsed <= _MAX_DATE):
        raise ToolError(_ERROR)
    return parsed


def _executor(arguments):
    """按 mode 执行公转农、农转公或节日查公历。"""
    mode = arguments.get("mode")
    if mode == "solar_to_lunar":
        parsed = _parse_solar(arguments.get("date"))
        try:
            lunar = Solar.fromYmd(parsed.year, parsed.month, parsed.day).getLunar()
        except Exception as exc:  # noqa: BLE001  第三方库对越界日期抛通用 Exception
            raise ToolError(_ERROR) from exc
        return {"mode": mode, "date": arguments["date"], "lunar_year": lunar.getYear(),
                "lunar_month": abs(lunar.getMonth()), "lunar_day": lunar.getDay(),
                "is_leap_month": lunar.getMonth() < 0, "lunar_text": _lunar_text(lunar),
                "solar_term": lunar.getJieQi() or ""}
    if mode == "lunar_to_solar":
        try:
            year = int(arguments["lunar_year"])
            month = int(arguments["lunar_month"])
            day = int(arguments["lunar_day"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ToolError(_ERROR) from exc
        if not (1900 <= year <= 2100 and 1 <= month <= 12 and 1 <= day <= 30):
            raise ToolError(_ERROR)
        signed_month = -month if arguments.get("is_leap_month") else month
        try:
            lunar = Lunar.fromYmd(year, signed_month, day)
            if lunar.getMonth() != signed_month:
                raise ToolError(_ERROR)
            solar = lunar.getSolar()
            target = date(solar.getYear(), solar.getMonth(), solar.getDay())
        except ToolError:
            raise
        except Exception as exc:  # noqa: BLE001  第三方库对不存在的闰月抛通用 Exception
            raise ToolError(_ERROR) from exc
        if not (_MIN_DATE <= target <= _MAX_DATE):
            raise ToolError(_ERROR)
        return {"mode": mode, "lunar_year": year, "lunar_month": month,
                "lunar_day": day, "is_leap_month": bool(arguments.get("is_leap_month")),
                "solar_date": f"{solar.getYear():04d}-{solar.getMonth():02d}-{solar.getDay():02d}"}
    if mode == "festival_lookup":
        try:
            year = int(arguments["year"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ToolError(_ERROR) from exc
        name = arguments.get("festival")
        if not (1900 <= year <= 2100) or (name not in _FESTIVALS and name != "除夕"):
            raise ToolError(_ERROR)
        try:
            if name == "除夕":
                nxt = Lunar.fromYmd(year + 1, 1, 1).getSolar()
                target = date(nxt.getYear(), nxt.getMonth(), nxt.getDay()) - timedelta(days=1)
            else:
                month, day = _FESTIVALS[name]
                solar = Lunar.fromYmd(year, month, day).getSolar()
                target = date(solar.getYear(), solar.getMonth(), solar.getDay())
        except Exception as exc:  # noqa: BLE001  第三方库对越界年份抛通用 Exception
            raise ToolError(_ERROR) from exc
        if not (_MIN_DATE <= target <= _MAX_DATE):
            raise ToolError(_ERROR)
        return {"mode": mode, "festival": name, "year": year, "solar_date": target.isoformat()}
    raise ToolError(_ERROR)


def _normalize(arguments, text):
    """按 mode 检查必填字段组合；缺参/多参抛 ToolError。"""
    mode = arguments.get("mode")
    required = {"solar_to_lunar": {"date"},
                "lunar_to_solar": {"lunar_year", "lunar_month", "lunar_day", "is_leap_month"},
                "festival_lookup": {"festival", "year"}}.get(mode)
    if required is None or not required <= set(arguments):
        raise ToolError("missing_field")
    if mode == "festival_lookup" and arguments["festival"] != "除夕" and arguments["festival"] not in _FESTIVALS:
        raise ToolError(_ERROR)
    return {key: value for key, value in arguments.items() if key in required | {"mode"}}


def _intent(text, arguments):
    """原话需含日期/农历/节日问法；不接受与原话无关的纯猜测。"""
    if not re.search(r"农历|阴历|公历|阳历|节气|七夕|中秋|春节|元宵|端午|重阳|腊八|除夕|生日",
                     str(text or "")):
        return "intent_mismatch"
    return ""


install(LocalHandler(key="lunar_calendar", executor=_executor, intent=_intent, normalize=_normalize))
