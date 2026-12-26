"""复合任务(产品帮助 + 日期差)的本地路由、确定性日期渲染与分项汇合规则。

设计要点:
    1. **只认白名单、只用本地规则**:整轮只有「产品帮助 + 日期差」这一种白名单复合请求
       才拆成两个子句;两个子句都必须能在原文里定位到区间(保留原始区间),不调模型、
       不做模型改写授权;
    2. **两个意图各自成立**:帮助子句走 ``knowledge.is_product_question`` 的现有词面口径,
       日期子句沿用 ``date_diff`` 的现有词面口径(差多少 / 相差 / 还有几天 + 日期线索)
       并要求至少两个日期表达;依赖句、缺必要信息、单项请求一律不拆,留在原图;
    3. **日期答案只由服务端渲染**:从成功的工具结果(``days`` 与解析后的 ``start`` / ``end``)
       确定性拼出「从 X 到 Y,相差 N 天。」,正负方向照实写;不采信模型正文;
    4. **按原问题顺序汇合**:帮助项与帮助引用同组,日期项不附帮助出处。

关联文档:
    - 运维手册:docs/ops/bot-tools.md(「复合任务(受限编排)」一节)
"""

import re
from datetime import date

from .. import knowledge
from .tools import date_diff
from .tools.registry import FALLBACK_AMBIGUOUS, FALLBACK_NOT_COMPUTED

#: 复合路由短码(日志 / 统计枚举只有它)
ROUTE_HELP_AND_DATE = "help_and_date"
#: 分项名:产品帮助 / 日期差
ITEM_HELP = "help"
ITEM_DATE = "date"

#: 明确连接词:命中处可作为两个子句的切分点(按长度优先匹配)
CONNECTIVES = ("另外还想问", "顺便问下", "顺便帮我", "再帮我", "还有就是",
               "另外", "还有", "顺便", "此外")

#: 标点切分:问号 / 句号 / 感叹号 / 分号 / 逗号 / 换行都算两个子句的分界
_PUNCT_CUT_RE = re.compile(r"[?？!！。；;，,\n]")
#: 一个子句要像独立问句(或含明确问法)才算可分别回答,碎片 / 陈述段不拆
_QUESTION_RE = re.compile(
    r"[?？]|吗|呢|怎么|如何|多少|几天|多久|几号|什么|哪|是否|能不能|会不会|可不可以|有没有|请问")
#: 依赖句信号:后一句依赖前一句的结论时不拆(比如「如果会的话…」)
_DEPENDENCY_RE = re.compile(r"如果|若|假如|要是|那么|的话|否则|因此|所以|据此")
#: 账号 / 注册类相对日期:不能路由去读账号资料或注册日
_ACCOUNT_STATE_RE = re.compile(r"注册|账号|绑定|开通|加入|创建|入会|开始使用")
#: 日期表达:完整年月日 / 月日 / 相对日
_DATE_TOKEN_RE = re.compile(
    r"\d{4}\s*[-/.年]\s*\d{1,2}\s*[-/.月]\s*\d{1,2}\s*[日号]?"
    r"|\d{1,2}\s*月\s*\d{1,2}\s*[日号]?"
    r"|(?<!\d)\d{1,2}\s*[-/]\s*\d{1,2}(?!\d)"
    r"|今天|今日|明天|昨天|后天|现在")
#: 端点顺序线索:两个日期之间要有明确的起止关系
_ORDER_CUE_RE = re.compile(r"到|至|之间")
_WHITESPACE_RE = re.compile(r"\s+")


def _compact(text: str) -> str:
    """去掉空白,得到本地规则用的紧凑文本。

    参数说明:
        text: 用户原话或子句原文。

    返回参数:
        去掉全部空白后的字符串。

    使用示例:
        ``_compact("2026-12-24 到 2027-01-01")``
    """
    return _WHITESPACE_RE.sub("", str(text or ""))


def _date_tokens(text: str) -> list[str]:
    """列出文本里的日期表达(完整日期 / 月日 / 相对日)。

    参数说明:
        text: 已去空白的紧凑文本。

    返回参数:
        日期表达列表(按出现顺序)。

    使用示例:
        ``_date_tokens("2026-12-24到2027-01-01差几天")`` 得到两个完整日期
    """
    return _DATE_TOKEN_RE.findall(str(text or ""))


def _is_date_clause(text: str) -> bool:
    """判断一个子句是否满足「日期差意图」(沿用 date_diff 的词面口径)。

    参数说明:
        text: 候选子句原文。

    返回参数:
        True 表示既有日期差问法、又有日期线索与至少两个日期表达,且不依赖账号资料。

    使用示例:
        ``if _is_date_clause("顺便算下 2026-12-24 到 2027-01-01 差几天"): ...``
    """
    compact = _compact(text)
    if not compact:
        return False
    if not date_diff.DIFF_RE.search(compact) or not date_diff.DATE_HINT_RE.search(compact):
        return False
    if _ACCOUNT_STATE_RE.search(compact):
        return False
    return len(_date_tokens(compact)) >= 2


def _is_help_clause(text: str) -> bool:
    """判断一个子句是否满足「产品帮助意图」(不是日期差问句)。

    参数说明:
        text: 候选子句原文。

    返回参数:
        True 表示命中产品知识词表且不是日期差子句。

    使用示例:
        ``if _is_help_clause("关闭记忆会删聊天记录吗"): ...``
    """
    return knowledge.is_product_question(str(text or "")) and not _is_date_clause(text)


def _looks_like_question(text: str) -> bool:
    """判断一个子句像不像能独立回答的问句。

    参数说明:
        text: 候选子句原文。

    返回参数:
        True 表示含问号或明确问法。

    使用示例:
        ``if not _looks_like_question(clause): continue``
    """
    return bool(_QUESTION_RE.search(str(text or "")))


def _cut_is_connective(text: str, cut: int) -> bool:
    """判断切分点是不是落在明确连接词上(连接词本身就能分隔两个子句)。

    参数说明:
        text: 用户原话。
        cut: 切分下标。

    返回参数:
        True 表示 ``text[cut:]`` 以 ``CONNECTIVES`` 里的词开头。

    使用示例:
        ``if _cut_is_connective(text, cut): ...``
    """
    return any(text.startswith(word, cut) for word in CONNECTIVES)


def _cut_candidates(text: str) -> list[int]:
    """列出所有可把原文切成两段的切分点(标点之后 / 连接词之前)。

    参数说明:
        text: 用户原话。

    返回参数:
        升序排列的切分下标(都满足 ``0 < 下标 < len(text)``)。

    使用示例:
        ``for cut in _cut_candidates(text): ...``
    """
    points: set[int] = set()
    for match in _PUNCT_CUT_RE.finditer(text):
        points.add(match.end())
    for connective in CONNECTIVES:
        start = 0
        while True:
            index = text.find(connective, start)
            if index < 0:
                break
            points.add(index)
            start = index + 1
    return sorted(point for point in points if 0 < point < len(text))


def _split_at(text: str, cut: int) -> tuple[str, tuple[int, int], str, tuple[int, int]]:
    """按切分点把原文切成两段,并给出各自在原文里的区间。

    参数说明:
        text: 用户原话。
        cut: 切分下标。

    返回参数:
        ``(左子句, 左区间, 右子句, 右区间)``;子句已去首尾空白,区间取原文下标。

    使用示例:
        ``left, span_l, right, span_r = _split_at(text, cut)``
    """
    raw_left, raw_right = text[:cut], text[cut:]
    left = raw_left.strip()
    left_start = len(raw_left) - len(raw_left.lstrip())
    right = raw_right.strip()
    right_start = cut + (len(raw_right) - len(raw_right.lstrip()))
    return (left, (left_start, left_start + len(left)),
            right, (right_start, right_start + len(right)))


def _build(clause_help: str, span_help: tuple, clause_date: str, span_date: tuple,
           order: list[str], text: str) -> dict:
    """构造一条复合路由结果(原始区间 + 子句 + 原文 + 顺序)。

    参数说明:
        clause_help: 产品帮助子句原文。
        span_help: 帮助子句在原文里的 ``(起, 止)`` 区间。
        clause_date: 日期差子句原文。
        span_date: 日期子句在原文里的 ``(起, 止)`` 区间。
        order: 原问题里的分项顺序(``["help", "date"]`` 或 ``["date", "help"]``)。
        text: 本轮用户原文。

    返回参数:
        写进 ``TurnState["compound"]`` 的初始字典。

    使用示例:
        ``return _build(h, span_h, d, span_d, ["help", "date"], text)``
    """
    return {
        "route": ROUTE_HELP_AND_DATE,
        "user_text": str(text),
        "order": list(order),
        "help_clause": clause_help,
        "date_clause": clause_date,
        "help_span": [int(span_help[0]), int(span_help[1])],
        "date_span": [int(span_date[0]), int(span_date[1])],
        "help": {},
        "date": {},
        "pending": [],
    }


def route(user_text: str) -> dict | None:
    """本地复合路由器:命中「产品帮助 + 日期差」白名单返回路由结果,否则 ``None``。

    参数说明:
        user_text: 用户这一轮的原始输入。

    返回参数:
        命中时返回 ``{"route", "user_text", "order", "help_clause", "date_clause",
        "help_span", "date_span", "help", "date", "pending"}``;不命中返回 ``None``。

    使用示例:
        ``matched = route("关闭记忆会删聊天记录吗？顺便算下 2026-12-24 到 2027-01-01 差几天。")``

    备注信息:
        不调模型、不做改写授权:只按本地标点 / 连接词切分,要求恰好两段、两段都能独立成问、
        不含依赖句,且一段是产品帮助意图、另一段是日期差意图;其余一律 ``None``(留在原图)。
    """
    text = str(user_text or "")
    if not text.strip():
        return None
    for cut in _cut_candidates(text):
        left, span_left, right, span_right = _split_at(text, cut)
        if not left or not right:
            continue
        connective = _cut_is_connective(text, cut)
        if connective:
            # 明确的连接词本身就是分界;整句只要有一处问法即可
            if not (_looks_like_question(left) or _looks_like_question(right)):
                continue
        elif not (_looks_like_question(left) and _looks_like_question(right)):
            # 只靠标点切开时,两边都要像能独立回答的问句
            continue
        if _DEPENDENCY_RE.search(left) or _DEPENDENCY_RE.search(right):
            continue
        left_help, left_date = _is_help_clause(left), _is_date_clause(left)
        right_help, right_date = _is_help_clause(right), _is_date_clause(right)
        if left_help and right_date and not left_date:
            return _build(left, span_left, right, span_right, [ITEM_HELP, ITEM_DATE], text)
        if right_help and left_date and not right_date:
            return _build(right, span_right, left, span_left, [ITEM_DATE, ITEM_HELP], text)
    return None


def date_clause_needs_clarification(date_clause: str) -> bool:
    """判断日期子句是否缺少可安全计算的信息(缺顺序线索 / 日期不足两个)。

    参数说明:
        date_clause: 已验证的日期子句原文。

    返回参数:
        True 表示服务端应回澄清问句而不是「没算出来」。

    使用示例:
        ``if date_clause_needs_clarification(clause): item = date_clarify()``

    备注信息:
        缺年份不再是澄清理由:缺年份的月日由 ``date_diff`` 按原话里的 4 位年份或今天之后
        最近的该月日确定性解析(原话带「去年 / 明年」等相对年份词时由网关拒绝)。
    """
    compact = _compact(date_clause)
    if not _ORDER_CUE_RE.search(compact):
        return True
    return len(_date_tokens(compact)) < 2


def date_ok(days: int, start_iso: str, end_iso: str) -> dict:
    """构造日期子任务的成功分项(只接受工具结果,服务端渲染成一句)。

    参数说明:
        days: 工具返回的 ``days``(``end - start``,可为负)。
        start_iso: 已解析的起始日期 ``YYYY-MM-DD``。
        end_iso: 已解析的结束日期 ``YYYY-MM-DD``。

    返回参数:
        ``{"status": "ok", "days": N, "start", "end", "bubbles": [...]}``。

    使用示例:
        ``compound["date"] = date_ok(8, "2026-12-24", "2027-01-01")``
    """
    return {"status": "ok", "days": int(days), "start": str(start_iso), "end": str(end_iso),
            "bubbles": [render_date_answer(start_iso, end_iso, days)]}


def date_ok_from_tool(arguments: dict, value: dict) -> dict:
    """把一次成功的 ``date_diff`` 结果转成日期分项(先说清两个日期,再渲染)。

    参数说明:
        arguments: 网关校验通过的参数 ``{"start", "end"}``(可能是 ``today`` 或缺年份月日)。
        value: 执行器输出 ``{"days": N, "start": ..., "end": ...}``(解析后的两个日期)。

    返回参数:
        与 ``date_ok`` 相同形状的日期分项。

    使用示例:
        ``compound["date"] = date_ok_from_tool(arguments, {"days": 8})``

    备注信息:
        优先用工具结果里解析后的 ``start`` / ``end``;缺这两个字段时退回按 ``arguments``
        复原(``today`` 与缺年份月日走 ``date_diff.resolve_date``,同一时区 / 同一时钟)。
        这里还原出具体日期只为渲染,不改变工具的计算结果。
    """
    start = date_diff.resolve_date(str(value.get("start") or arguments.get("start") or ""))
    end = date_diff.resolve_date(str(value.get("end") or arguments.get("end") or ""))
    days = int(value.get("days") or 0)
    return date_ok(days, start.isoformat(), end.isoformat())


def date_clarify() -> dict:
    """构造日期子任务的澄清分项(端点不明 / 相对年份词 / 猜年份等仍歧义的情况,不猜值)。

    返回参数:
        ``{"status": "clarify", "bubbles": [固定追问文案]}``。

    使用示例:
        ``compound["date"] = date_clarify()``
    """
    return {"status": "clarify", "bubbles": [FALLBACK_AMBIGUOUS]}


def date_unavailable() -> dict:
    """构造日期子任务的不可用分项(未验证 / 超时 / 拒绝 / 重复投递,不输出天数)。

    返回参数:
        ``{"status": "unavailable", "bubbles": [固定兜底文案]}``。

    使用示例:
        ``compound["date"] = date_unavailable()``
    """
    return {"status": "unavailable", "bubbles": [FALLBACK_NOT_COMPUTED]}


def render_date_answer(start_iso: str, end_iso: str, days: int) -> str:
    """确定性渲染日期差答案(正负方向照实写)。

    参数说明:
        start_iso: 起始日期 ``YYYY-MM-DD``。
        end_iso: 结束日期 ``YYYY-MM-DD``。
        days: 工具返回的 ``days``(``end - start``)。

    返回参数:
        一句确定性文案,例如「从 2026 年 12 月 24 日到 2027 年 1 月 1 日,相差 8 天。」。

    使用示例:
        ``render_date_answer("2026-12-24", "2027-01-01", 8)``
    """
    start = date.fromisoformat(str(start_iso))
    end = date.fromisoformat(str(end_iso))
    return (f"从 {start.year} 年 {start.month} 月 {start.day} 日到 "
            f"{end.year} 年 {end.month} 月 {end.day} 日，相差 {int(days)} 天。")


def merge_bubbles(compound: dict, help_bubbles: list, date_bubbles: list) -> list:
    """按原问题顺序拼接帮助项与日期项气泡。

    参数说明:
        compound: 复合状态字典(读 ``order``)。
        help_bubbles: 帮助项气泡列表(帮助结论 + 引用同组)。
        date_bubbles: 日期项气泡列表(服务端渲染,不附帮助出处)。

    返回参数:
        拼接后的气泡列表。

    使用示例:
        ``bubbles = merge_bubbles(compound, help_bubbles, date_bubbles)``
    """
    order = list(compound.get("order") or [ITEM_HELP, ITEM_DATE])
    result: list[str] = []
    for name in order:
        result.extend(list(help_bubbles if name == ITEM_HELP else date_bubbles))
    return result


def stale_help_update(compound: dict, knowledge_module) -> tuple[list, dict]:
    """知识版本变化且预算不足:丢弃失效帮助与引用,保留已渲染的日期项。

    参数说明:
        compound: 复合状态字典(读 ``help`` / ``date`` / ``order``)。
        knowledge_module: 知识领域模块(取固定 stale 文案)。

    返回参数:
        ``(汇合后的气泡列表, 更新后的 compound 字典)``。

    使用示例:
        ``bubbles, updated = stale_help_update(compound, knowledge)``
    """
    updated = dict(compound)
    help_item = dict(updated.get("help") or {})
    help_bubbles = [knowledge_module.fallback_reply("stale")]
    help_item.update({"status": "stale", "bubbles": help_bubbles, "sources": []})
    updated["help"] = help_item
    date_bubbles = list((updated.get("date") or {}).get("bubbles") or [])
    return merge_bubbles(updated, help_bubbles, date_bubbles), updated
