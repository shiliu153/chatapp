"""本地 bill_split 处理器：AA / 小费分摊，Decimal 两位小数。"""

import re
from decimal import Decimal, ROUND_HALF_UP

from ..registry import ToolError
from . import LocalHandler, install

_ERROR = "invalid_value"


def _executor(arguments):
    """按总额、人数与可选小费计算每人应付与含小费总额。"""
    try:
        total = Decimal(str(arguments["total"]))
        people = int(arguments["people"])
        tip = Decimal(str(arguments.get("tip_percent", 0)))
    except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
        raise ToolError(_ERROR) from exc
    if total <= 0 or total > Decimal("1000000") or people < 2 or people > 20 or not (0 <= tip <= 50):
        raise ToolError(_ERROR)
    with_tip = (total * (Decimal(100) + tip) / Decimal(100)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP)
    per = (with_tip / people).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    out = {"total": float(total), "people": people, "per_person": float(per),
           "total_with_tip": float(with_tip)}
    if "tip_percent" in arguments:
        out["tip_percent"] = float(tip)
    return out


def _intent(text, arguments):
    """原话必须含分摊问法、金额与人数；否则拒绝。"""
    text = str(text or "")
    if not re.search(r"AA|aa|分摊|平摊|每人|怎么分|小费", text):
        return "intent_mismatch"
    if not re.search(r"\d", text) or not re.search(
            r"[两二三四五六七八九十\d]+\s*(?:个)?人|[两二三四五六七八九十\d]+\s*个人|除以\s*\d", text):
        return "intent_mismatch"
    return ""


install(LocalHandler(key="bill_split", executor=_executor, intent=_intent))
