"""本地 world_time 处理器：IANA 时区当前时间与偏移（只读公共时区）。"""

import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..registry import ToolError
from . import LocalHandler, install

ERROR = "invalid_value"
_ALIASES = {"纽约": "America/New_York", "洛杉矶": "America/Los_Angeles", "伦敦": "Europe/London",
            "巴黎": "Europe/Paris", "东京": "Asia/Tokyo", "首尔": "Asia/Seoul",
            "新加坡": "Asia/Singapore", "曼谷": "Asia/Bangkok", "迪拜": "Asia/Dubai",
            "悉尼": "Australia/Sydney", "北京": "Asia/Shanghai", "上海": "Asia/Shanghai"}


def _now() -> datetime:
    """可被测试替换的当前时间。"""
    return datetime.now(timezone.utc)


def _executor(arguments):
    """按 IANA 时区返回当地时间、UTC 偏移与星期。"""
    zone_name = str(arguments.get("timezone") or "")
    try:
        zone = ZoneInfo(zone_name)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        raise ToolError(ERROR)
    local = _now().astimezone(zone)
    offset = local.strftime("%z")
    return {"timezone": zone_name, "local_time": local.isoformat(timespec="minutes"),
            "utc_offset": f"{offset[:3]}:{offset[3:]}", "weekday": local.isoweekday()}


def _intent(text, arguments):
    """原话需有时点问法且出现该时区 IANA 名或常见城市别名。"""
    tz = str(arguments.get("timezone", "") or "")
    hits = [tz.lower(), tz.rsplit("/", 1)[-1].replace("_", " ").lower()]
    hits += [city for city, value in _ALIASES.items() if value == tz]
    if not re.search(r"几点|时间|时差|差几小时|现在.*点", text or ""):
        return "intent_mismatch"
    return "" if any(hit and hit in (text or "").lower() for hit in hits) else "intent_mismatch"


install(LocalHandler(key="world_time", executor=_executor, intent=_intent))
