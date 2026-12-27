"""只读节假日契约。P3.1–3.3 由模拟服务提供，不内置供应商或假数据。"""

import re
from datetime import datetime, timezone

from langchain_core.tools import StructuredTool

from .registry import ERR_INTENT_MISMATCH, SCENARIO_CHAT, ToolSpec, register


_GUIDANCE = ("另可查询法定节假日，仅在本轮用户明确要求时使用。必须提供原话中的地区和完整日期。"
             "这项查询不适用日期差计算规则。无结果时不要猜测，查询结果只代表该日是否为法定节假日。")
_DATE_RE = re.compile(r"(?<!\d)([0-9]{4})[-年]([0-9]{1,2})[-月]([0-9]{1,2})(?!\d)")
_REGION_RE = re.compile(r"中国大陆|中国内地|查中国|中国的|中国\s*\d")
_ASK_RE = re.compile(r"法定节假日|法定假日|是否放假|放假吗|节假日吗")
_REFUSE_RE = re.compile(r"不要查|别查|不用查|不允许|拒绝|取消|不授权|香港|澳门|台湾")


def _extract(text):
    """从用户原话解析唯一合法参数；否定、多日期或地区不清时返回 None。"""
    text = str(text or "")
    dates = _DATE_RE.findall(text)
    if (len(dates) != 1 or not _REGION_RE.search(text) or not _ASK_RE.search(text)
            or _REFUSE_RE.search(text)):
        return None
    year, month, day = dates[0]
    return {"region": "CN", "date": f"{year}-{month:0>2}-{day:0>2}"}


def _intent(text, arguments):
    """地区、完整日期和查询意图必须同时出现在本轮，拒绝猜测与多日期。"""
    expected = _extract(text)
    if expected is None or arguments != expected:
        return ERR_INTENT_MISMATCH
    return ""


def _blocked(**kwargs):
    """模型仅获得定义，不能绕过网关通过 StructuredTool 执行。"""
    raise RuntimeError("gateway_only")


def _render_cached(value, timestamp):
    """使用固定模板保留缓存时间和数据时效提示。"""
    stamp = datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    label = "是" if value["is_holiday"] else "不是"
    return (f"暂时查不到最新信息。按 {stamp} 的缓存，"
            f"{value['date']} {label}中国大陆法定节假日，请以最新公告为准。")


def _schema(properties):
    """创建封闭的必填字段集合。"""
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


_FIELDS = {"region": {"type": "string", "enum": ["CN"]},
           "date": {"type": "string", "pattern": r"[0-9]{4}-[0-9]{2}-[0-9]{2}", "format": "date"}}
_INPUT = _schema(_FIELDS)
_DESCRIPTION = "仅查询用户明确给出的中国大陆某个完整日期是否为法定节假日。日期格式 YYYY-MM-DD。"
HOLIDAY = register(ToolSpec(
    name="holiday_lookup", version="1", description=_DESCRIPTION, input_schema=_INPUT,
    output_schema=_schema({**_FIELDS, "is_holiday": {"type": "boolean"}}),
    scenarios=(SCENARIO_CHAT,), data_scope="public_calendar:region,date:v1",
    timeout_seconds=3, max_result_tokens=128,
    executor=None, intent=_intent, extract=_extract, guidance=_GUIDANCE,
    executor_type="mcp", server_key="calendar",
    remote_tool="holiday_lookup", cache_ttl=86400, stale_seconds=86400, render_cached=_render_cached,
    tool=StructuredTool.from_function(func=_blocked, name="holiday_lookup",
                                      description=_DESCRIPTION, args_schema=_INPUT),
))
