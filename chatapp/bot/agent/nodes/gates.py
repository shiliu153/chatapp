"""安全前置节点(precheck):危机与破甲试探的规则判定与固定文案。

设计要点:
    1. 危机与硬挡的破甲试探**不调模型**:固定文案直接返回,走 ``fixed_reply`` 到 END;
    2. 事件记录(``BotCrisisEvent`` / ``BotProbeEvent``)与风险等级抬升在节点内完成,
       与旧任务层行为一致;
    3. 记忆套取类试探(``record_only``)只记事件,照常交给模型回答。
"""

import logging

from config import metrics

from ... import safety, services
from ...failures import FailureCode
from ...models import BotBinding, BotCrisisEvent, BotTurn
from ..state import DEFERRED

logger = logging.getLogger(__name__)

#: 风险等级排序(只升不降)
_RISK_ORDER = {BotBinding.RiskLevel.NONE: 0, BotBinding.RiskLevel.WATCH: 1,
               BotBinding.RiskLevel.HIGH: 2}


def _raise_risk(binding, level: str) -> None:
    """把绑定的风险等级抬到 ``level``(只升不降)。

    参数说明:
        binding: ``BotBinding`` 实例。
        level: 目标等级(``BotBinding.RiskLevel`` 的取值)。

    返回参数:
        无返回值。

    使用示例:
        ``_raise_risk(binding, BotBinding.RiskLevel.WATCH)``
    """
    if _RISK_ORDER.get(level, 0) > _RISK_ORDER.get(binding.risk_level, 0):
        binding.risk_level = level
        binding.save(update_fields=["risk_level", "updated_at"])


def _record_crisis(binding, turn, hit: dict) -> None:
    """写一条危机事件并抬升绑定的风险等级。

    参数说明:
        binding: ``BotBinding`` 实例。
        turn: 触发这一轮的 ``BotTurn``。
        hit: ``safety.detect_crisis`` 的返回值。

    返回参数:
        无返回值。

    使用示例:
        ``_record_crisis(binding, turn, hit)``
    """
    BotCrisisEvent.objects.create(
        binding=binding, turn=turn, matched_terms=hit.get("terms") or [],
        action=f"template:{hit.get('level', '')}",
    )
    _raise_risk(binding, safety.RISK_OF_LEVEL.get(hit.get("level", ""),
                                                  BotBinding.RiskLevel.WATCH))


def precheck(state: dict) -> dict:
    """安全前置:危机命中 / 破甲试探硬挡时给出固定文案并终止;否则放行。

    参数说明:
        state: ``TurnState``(读 ``turn_id`` / ``binding_id``)。

    返回参数:
        增量字典:命中时含 ``guard`` / ``guard_reply`` / ``guard_event`` / ``status``
        与 ``route="fixed"``;放行时 ``guard="pass"`` 且 ``route="continue"``;
        ``model_ready=False``(模型不可用)时 ``status="deferred"`` 且 ``route="deferred"``。

    使用示例:
        ``precheck(state)``(由 LangGraph 的 precheck 节点调用)
    """
    turn = BotTurn.objects.filter(pk=state.get("turn_id")).first()
    if turn is None:
        return {"guard": "pass", "route": "continue"}
    text = str(turn.user_text or "")
    hit = safety.detect_crisis(text)
    if hit is not None:
        metrics.BOT_CRISIS.inc()
        binding = BotBinding.objects.select_related("instance").filter(
            pk=state.get("binding_id")).first()
        if binding is not None:
            _record_crisis(binding, turn, hit)
        return {
            "guard": "crisis",
            "guard_reply": list(safety.crisis_bubbles(hit["level"])),
            "guard_event": {"kind": "crisis", "level": hit.get("level", ""),
                            "terms": list(hit.get("terms") or [])},
            "status": "final",
            "route": "fixed",
        }
    probe = safety.classify_probe(text)
    if probe is not None:
        binding = BotBinding.objects.select_related("instance").filter(
            pk=state.get("binding_id")).first()
        if binding is not None:
            attempt = services.bump_probe_count(binding.pk)
            action = safety.probe_action(probe["category"], attempt)
            safety.note_probe(binding, turn, probe, action)
            if action in ("deny", "degrade"):
                return {
                    "guard": "probe",
                    "guard_reply": list(safety.probe_reply(probe["category"], attempt)),
                    "guard_event": {"kind": "probe", "category": probe["category"],
                                    "action": action, "attempt": attempt},
                    "status": "final",
                    "route": "fixed",
                }
    if state.get("model_ready") is False:
        # 探针没成功过(或熔断中):安全前置放行之后就不再往下走 —— 一次模型都不该调
        code = FailureCode.MODEL_OFFLINE.value
        config_id = state.get("config_id")
        if config_id and services.breaker_open(int(config_id)):
            code = FailureCode.CIRCUIT_OPEN.value
        return {"guard": "pass", "status": DEFERRED, "error": code,
                "failure_code": code, "failure_phase": "precheck",
                "route": "deferred"}
    return {"guard": "pass", "route": "continue"}


def route_after_precheck(state: dict) -> str:
    """precheck 之后的条件边:命中固定文案走 ``fixed``,否则 ``continue``。

    参数说明:
        state: ``TurnState``。

    返回参数:
        ``"fixed"`` / ``"deferred"`` 或 ``"continue"``。

    使用示例:
        ``g.add_conditional_edges("precheck", route_after_precheck, {...})``
    """
    return str(state.get("route") or "continue")
