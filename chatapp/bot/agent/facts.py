"""日期差回答的事实核对与整句重建(P0 第三批)。

工具结果是唯一可信来源;模型只负责把日期和天数说出来,缺字段或矛盾时由
后端按可信结果重建整句,不重新执行工具。
"""

import re
from datetime import date

_DATE_RE = re.compile(r"(?<!\d)(\d{4})[年\-/.](\d{1,2})[月\-/.](\d{1,2})[日号]?")
_DAYS_RE = re.compile(r"(?<![\d-])(-?)(\d+)\s*天")
_SPACE_RE = re.compile(r"\s+")

#: 日期差无法可靠计算时的固定拒答（不输出任何编造天数）。
DATE_FALLBACK = "这次没法帮你把日期算出来，你可以把两个日期写完整再问我。"


def _compact(text: str) -> str:
    """比对用文本:去掉空白。"""
    return _SPACE_RE.sub("", str(text or ""))


def _fmt_date(value: date) -> str:
    """按聊天口径格式化日期(数字与年月日之间留空格)。"""
    return f"{value.year} 年 {value.month} 月 {value.day} 日"


def _parse_date(value: str) -> date | None:
    """把结果里的 ISO 日期解析成 ``date``;非法返回 ``None``。"""
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _date_mentions(text: str) -> list[date | None]:
    """取出文本里提到的所有完整日期(非法日期返回 None 占位)。"""
    found: list[date | None] = []
    for match in _DATE_RE.finditer(_compact(text)):
        try:
            found.append(date(int(match.group(1)), int(match.group(2)),
                              int(match.group(3))))
        except ValueError:
            found.append(None)
    return found


def _day_mentions(text: str) -> list[int]:
    """取出文本里提到的所有有向天数(保留负号)。"""
    result: list[int] = []
    for match in _DAYS_RE.finditer(_compact(text)):
        value = int(match.group(2))
        result.append(-value if match.group(1) == "-" else value)
    return result


def _position(value: date, compact_text: str) -> int:
    """找一个日期在原话里最早出现的位置;找不到返回一个很大的数。"""
    patterns = (
        f"{value.year}年{value.month}月{value.day}日",
        f"{value.year}年{value.month:02d}月{value.day:02d}日",
        f"{value.year}-{value.month}-{value.day}",
        f"{value.year}-{value.month:02d}-{value.day:02d}",
        f"{value.year}/{value.month}/{value.day}",
        f"{value.year}/{value.month:02d}/{value.day:02d}",
        f"{value.year}.{value.month}.{value.day}",
    )
    hits = [compact_text.find(item) for item in patterns if compact_text.find(item) >= 0]
    return min(hits) if hits else 10 ** 9


def order_date_results(results: list[dict], user_text: str) -> list[dict]:
    """按原话提问顺序排列多步日期结果(找不到依据时保持执行顺序)。

    参数说明:
        results: 可信工具结果字典列表(含 ``start`` / ``end`` / ``days``)。
        user_text: 用户这一轮原话。

    返回参数:
        排序后的结果列表。
    """
    compact = _compact(user_text)
    indexed = []
    for index, item in enumerate(results):
        start = _parse_date(item.get("start"))
        end = _parse_date(item.get("end"))
        pos = _position(end, compact) if end is not None else 10 ** 9
        if start is not None:
            pos = min(pos, _position(start, compact))
        indexed.append((pos, index, item))
    return [item for _pos, _index, item in sorted(indexed, key=lambda row: (row[0], row[1]))]


def _result_ok(item: dict) -> bool:
    """可信结果字段是否完整(非法结果不能拿来重建)。"""
    return (_parse_date(item.get("start")) is not None
            and _parse_date(item.get("end")) is not None
            and isinstance(item.get("days"), int))


def _needs_full_dates(item: dict) -> bool:
    """原话是否用了相对日期或缺年份月日(这类日期必须补齐起止完整日期)。"""
    for key in ("query_start", "query_end"):
        value = str(item.get(key) or "").strip()
        if not value:
            continue
        if value == "today" or re.fullmatch(r"\d{1,2}[-/]\d{1,2}", value):
            return True
        if not re.search(r"\d{4}", value):
            return True
    return False


def enforce_date_reply(bubbles: list[str], results: list[dict], failures: list[str],
                       user_text: str) -> tuple[list[str], str | None]:
    """核对日期差回复并在缺失/矛盾时用可信结果重建整句。

    参数说明:
        bubbles: 已解析的模型气泡。
        results: 本轮成功执行的 ``date_diff`` 结果(可信来源)。
        failures: 本轮失败的 ``date_diff`` 错误类别列表。
        user_text: 用户原话(用于多步结果的提问顺序)。

    返回参数:
        ``(气泡列表, 降级原因码)``;模型本就说对时为 ``(bubbles, None)``。
    """
    if not results:
        if failures:
            return ([DATE_FALLBACK], "date_tool_failed")
        return bubbles, None
    valid = [dict(item) for item in results if _result_ok(item)]
    if not valid:
        return ([DATE_FALLBACK], "date_tool_failed")
    ordered = order_date_results(valid, user_text)
    joined = " ".join(str(item) for item in bubbles if str(item).strip())
    allowed_dates = set()
    for item in ordered:
        allowed_dates.add(_parse_date(item["start"]))
        allowed_dates.add(_parse_date(item["end"]))
    allowed_days = [int(item["days"]) for item in ordered]
    date_mentions = _date_mentions(joined)
    day_mentions = _day_mentions(joined)
    dates_valid = all(item is not None and item in allowed_dates for item in date_mentions)
    days_valid = all(item in allowed_days for item in day_mentions)
    if len(ordered) == 1:
        target = ordered[0]
        start_date = _parse_date(target["start"])
        end_date = _parse_date(target["end"])
        start = _fmt_date(start_date)
        end = _fmt_date(end_date)
        has_dates = start_date in date_mentions and end_date in date_mentions
        has_days = allowed_days[0] in day_mentions
        if failures:
            if has_days and days_valid and dates_valid:
                return bubbles, "date_partial"
            return ([f"目前只算出：相差 {allowed_days[0]} 天。"], "date_partial")
        if (has_days and days_valid and dates_valid
                and (has_dates or not _needs_full_dates(target))):
            return bubbles, None
        sentence = f"从 {start}到 {end}，相差 {allowed_days[0]} 天。"
        return [sentence], "date_rebuilt"
    present = all(day in day_mentions for day in allowed_days)
    if failures:
        if present and dates_valid and days_valid:
            return bubbles, "date_partial"
        return ([f"只算出其中 {len(ordered)} 组:" + "、".join(
            f"{item}天" for item in allowed_days)], "date_partial")
    if present and dates_valid and days_valid:
        positions = []
        for day in allowed_days:
            pos = 10 ** 9
            for mention in _DAYS_RE.finditer(_compact(joined)):
                value = int(mention.group(2))
                if mention.group(1) == "-":
                    value = -value
                if value == day:
                    pos = mention.start()
                    break
            positions.append(pos)
        if positions == sorted(positions):
            return bubbles, None
    rebuilt = "、".join(f"{days}天" for days in allowed_days) + "。"
    return [rebuilt], "date_rebuilt"
