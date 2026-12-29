"""收尾节点:finalize(解析 / 引用校验)→ output_filter(自曝过滤)→ commit_check(发送前复查)。

设计要点:
    1. 带帮助证据的轮次走 ``finalize_knowledge_reply``:校验 ``source_ids`` 后拼「依据《…》」;
       缺引用 / 伪造编号 / 出现网址 / 发布版本已变一律回固定提示;
    2. 自曝命中:预算允许时由 ``output_filter`` 路由到 ``regenerate`` 重生成一次;
       仍命中或没额度 → 固定安全句;
    3. ``commit_check`` 是发送前最后一道:绑定已关闭 → ``stale/unbound``;
       记忆版本变化 / 知识发布版本变化 → 预算允许 ``reload`` 重读重生成,否则 ``stale`` 或固定提示。
"""

import logging

from config import metrics

from ... import recovery, safety
from ...failures import FailureCode
from ...models import BotBinding, BotTurn
from .. import prompts
from .. import tools as agent_tools
from .. import facts
from ..tools.handlers.date_diff import detect_date_diff
from .generation import REGENERATE_NUDGE
from ..state import FINAL, STALE

logger = logging.getLogger(__name__)

STRUCTURED_NUDGE = (
    '上一条输出不是约定的 JSON 对象。请只输出 JSON:'
    '{"bubbles": ["…"], "mood": 4}，不要输出任何其它内容。'
)
CITATION_NUDGE = (
    "上一条回答缺少有效来源编号。只能使用本轮已提供的帮助资料短编号，"
    "在 JSON 的 source_ids 里列出你实际依据的编号；"
    "不要重新检索、不要添加外部网址、不要编造编号。"
)


def _record_date_guard(state: dict, *, ok: bool, reason: str = "") -> None:
    """向本轮追踪记录器追加日期守卫事件(没有追踪器时静默跳过)。

    参数说明:
        state: 当前 ``TurnState``(优先取其中的 ``trace``)。
        ok: 服务端是否算出了可信日期差。
        reason: 无法计算时的类别短码(可空)。

    返回参数:
        无返回值。
    """
    recorder = state.get("trace") if isinstance(state, dict) else None
    if recorder is None:
        return
    meta = {"name": "date_diff", "source": "date_guard", "ok": bool(ok)}
    if reason:
        meta["reason"] = str(reason)[:32]
    try:
        recorder.record("tool", "auto", **meta)
    except Exception:  # noqa: BLE001 追踪写失败不影响回复
        logger.warning("日期守卫追踪记录失败 binding=%s", state.get("binding_id"),
                       exc_info=True)


def _structured_problem(raw: str, bubbles: list[str]) -> str:
    """判断模型输出是否属于空回复或坏 JSON。"""
    if not str(raw or "").strip():
        return FailureCode.EMPTY_REPLY.value
    payload = prompts.parse_json_object(raw)
    if payload is None or not isinstance(payload.get("bubbles"), list):
        return FailureCode.INVALID_JSON.value
    if not bubbles:
        return FailureCode.EMPTY_REPLY.value
    return ""


def _structured_fallback(evidence: bool, state: dict, knowledge_module) -> str:
    """空回复 / 坏 JSON 的对应场景固定文案。"""
    if evidence and knowledge_module is not None:
        return knowledge_module.fallback_reply("no_citation")
    if state.get("tool_run") or state.get("tool_history") or state.get("mcp_step"):
        return agent_tools.FALLBACK_NOT_COMPUTED
    return safety.SAFE_FALLBACK


def finalize_knowledge_reply(raw: str, retrieval, knowledge_module) -> tuple[list[str], int | None, bool]:
    """把模型原文收成可发送的气泡:校验 ``source_ids`` 后拼「依据《…》」。

    参数说明:
        raw: 模型返回的正文。
        retrieval: 本轮的 ``knowledge.Retrieval``(``kind=evidence``)。
        knowledge_module: 知识领域模块。

    返回参数:
        ``(气泡列表, mood, 是否命中自曝)``;缺引用 / 编号伪造 / 出现网址 /
        发布版本已变时返回固定提示气泡,不让无依据的原文发出去。

    使用示例:
        ``bubbles, mood, meta = finalize_knowledge_reply(text, retrieval, knowledge)``
    """
    bubbles, mood, meta_hit = prompts.parse_bubbles(raw)
    valid = knowledge_module.valid_sources(retrieval, prompts.parse_source_ids(raw))
    if not valid or knowledge_module.contains_url(str(raw or "")):
        metrics.BOT_KNOWLEDGE.labels(result="rejected").inc()
        return [knowledge_module.fallback_reply("no_citation")], None, False
    if not knowledge_module.evidence_still_valid(retrieval):
        return [knowledge_module.fallback_reply("stale")], None, False
    return knowledge_module.attach_citations(bubbles, valid), mood, meta_hit


def finalize(state: dict, *, knowledge_module=None) -> dict:
    """解析模型原文成气泡与 mood(带帮助证据时做引用校验)。

    参数说明:
        state: ``TurnState``(读 ``raw`` / ``retrieval`` / ``budget``)。
        knowledge_module: 知识领域模块(默认 ``bot.knowledge``)。

    返回参数:
        增量字典:``bubbles`` / ``mood`` / ``meta_hit`` / ``sources`` / ``route``
        (``output_filter`` 或 ``reload``)。

    使用示例:
        ``finalize(state, knowledge_module=knowledge)``
    """
    if knowledge_module is None:
        from ... import knowledge as knowledge_module
    if state.get("lost_ownership"):
        return {"status": STALE, "skip_reason": "lease_lost", "bubbles": [],
                "lost_ownership": True, "route": "end"}
    raw = str(state.get("raw") or "")
    retrieval = state.get("retrieval")
    evidence = (retrieval is not None
                and getattr(retrieval, "kind", "") == knowledge_module.KIND_EVIDENCE)
    if (state.get("tool_defs") or state.get("tool_exchange")) \
            and agent_tools.looks_like_tool_call_text(raw):
        # 模型把调用写进了正文(伪造调用):不执行,也不把参数当气泡发出去
        logger.info("模型正文出现工具调用形状,按固定兜底处理 binding=%s",
                    state.get("binding_id"))
        return {"bubbles": [agent_tools.FALLBACK_NOT_COMPUTED], "mood": None,
                "meta_hit": False, "sources": [], "route": "output_filter"}
    parsed_bubbles, parsed_mood, parsed_meta = prompts.parse_bubbles(raw)
    problem = _structured_problem(raw, parsed_bubbles)
    if problem:
        budget = state.get("budget")
        if budget is not None and budget.can_call_model() \
                and not state.get("structured_retried"):
            logger.info("模型输出结构不合法,原证据范围内纠偏一次 binding=%s code=%s",
                        state.get("binding_id"), problem)
            return {"route": "regenerate", "regenerate_note": STRUCTURED_NUDGE,
                    "structured_retried": True, "structured_error": problem}
        fallback = _structured_fallback(evidence, state, knowledge_module)
        code = str(state.get("structured_error") or problem)
        return {"bubbles": [fallback], "mood": None, "meta_hit": False,
                "sources": [], "route": "output_filter", "degraded": True,
                "degraded_code": code, "failure_code": code,
                "failure_phase": "output"}
    if evidence:
        if not knowledge_module.evidence_still_valid(retrieval):
            budget = state.get("budget")
            if budget is not None and budget.can_call_model():
                logger.info("知识版本在生成中变化,重新检索 binding=%s", state.get("binding_id"))
                return {"route": "reload"}
            return {"bubbles": [knowledge_module.fallback_reply("stale")], "mood": None,
                    "meta_hit": False, "sources": [], "route": "output_filter"}
        raw_ids = prompts.parse_source_ids(raw)
        allowed = {str(chunk.short_id) for chunk in retrieval.chunks}
        invalid_ids = [item for item in raw_ids if str(item) not in allowed]
        if knowledge_module.contains_url(raw) or invalid_ids:
            metrics.BOT_KNOWLEDGE.labels(result="rejected").inc()
            return {"bubbles": [knowledge_module.fallback_reply("no_citation")],
                    "mood": None, "meta_hit": False, "sources": [],
                    "route": "output_filter", "degraded": True,
                    "degraded_code": FailureCode.INVALID_CITATION.value,
                    "failure_code": FailureCode.INVALID_CITATION.value,
                    "failure_phase": "citation"}
        valid = knowledge_module.valid_sources(retrieval, raw_ids)
        if not valid:
            budget = state.get("budget")
            if budget is not None and budget.can_call_model() \
                    and not state.get("citation_retried"):
                logger.info("证据回答缺来源编号,原证据范围内纠偏一次 binding=%s",
                            state.get("binding_id"))
                return {"route": "regenerate", "regenerate_note": CITATION_NUDGE,
                        "citation_retried": True}
            metrics.BOT_KNOWLEDGE.labels(result="rejected").inc()
            return {"bubbles": [knowledge_module.fallback_reply("no_citation")],
                    "mood": None, "meta_hit": False, "sources": [],
                    "route": "output_filter", "degraded": True,
                    "degraded_code": FailureCode.INVALID_CITATION.value,
                    "failure_code": FailureCode.INVALID_CITATION.value,
                    "failure_phase": "citation"}
        bubbles = knowledge_module.attach_citations(parsed_bubbles, valid)
        sources = [item.citation for item in valid]
        delta = {"bubbles": bubbles, "mood": parsed_mood, "meta_hit": parsed_meta,
                 "sources": sources, "route": "output_filter"}
        if state.get("citation_retried") or state.get("structured_retried"):
            code = (FailureCode.INVALID_CITATION.value if state.get("citation_retried")
                    else str(state.get("structured_error") or FailureCode.INVALID_JSON.value))
            delta.update(degraded=True, degraded_code=code, failure_code=code,
                         failure_phase="citation")
        return delta
    bubbles, mood, meta_hit = parsed_bubbles, parsed_mood, parsed_meta
    delta = {"bubbles": bubbles, "mood": mood, "meta_hit": meta_hit, "sources": [],
             "route": "output_filter"}
    results = list(state.get("date_results") or [])
    failures = list(state.get("date_failures") or [])
    turn = BotTurn.objects.filter(pk=state.get("turn_id")).first()
    user_text = str(getattr(turn, "user_text", "") or "")
    if not results and not failures:
        # 模型漏调 date_diff 时的最后一道确定性核对:只接管「明确两日期求差」，
        # 计算复用 date_diff 同一套解析与时钟，不依赖增强开关或工具定义。
        guard = detect_date_diff(user_text)
        if guard.get("kind") == "result":
            results = [dict(guard.get("result") or {})]
            _record_date_guard(state, ok=True)
        elif guard.get("kind") == "unparseable":
            _record_date_guard(state, ok=False,
                               reason=str(guard.get("reason") or "unparseable"))
            delta["bubbles"] = [facts.DATE_FALLBACK]
            delta.update(degraded=True, degraded_code="date_tool_failed",
                         failure_code="date_tool_failed", failure_phase="output")
            return delta
    if results or failures:
        bubbles, date_code = facts.enforce_date_reply(bubbles, results, failures, user_text)
        delta["bubbles"] = bubbles
        if date_code:
            delta.update(degraded=True, degraded_code=date_code, failure_code=date_code,
                         failure_phase="output")
    elif state.get("structured_retried"):
        code = str(state.get("structured_error") or FailureCode.INVALID_JSON.value)
        delta.update(degraded=True, degraded_code=code, failure_code=code,
                     failure_phase="output")
    return delta


def output_filter(state: dict) -> dict:
    """输出过滤:自曝命中且还能再调一次模型 → ``regenerate``;否则换固定安全句。

    参数说明:
        state: ``TurnState``(读 ``bubbles`` / ``meta_hit`` / ``regenerated`` / ``budget``)。

    返回参数:
        增量字典:``bubbles`` 与 ``route``(``regenerate`` 或 ``commit_check``)。

    使用示例:
        ``output_filter(state)``
    """
    budget = state.get("budget")
    if state.get("lost_ownership"):
        return {"route": "end"}
    bubbles = list(state.get("bubbles") or [])
    meta_hit = bool(state.get("meta_hit"))
    if meta_hit and not state.get("regenerated") and budget is not None \
            and budget.can_call_model():
        metrics.BOT_JAILBREAK.labels(action="refuse").inc()
        logger.warning("输出命中自曝,重生成一次 binding=%s", state.get("binding_id"))
        return {"route": "regenerate", "regenerate_note": REGENERATE_NUDGE}
    if meta_hit or not bubbles:
        bubbles = [safety.SAFE_FALLBACK]
    return {"bubbles": bubbles, "route": "commit_check"}


def commit_check(state: dict, *, knowledge_module=None) -> dict:
    """发送前复查:绑定状态、记忆版本与知识发布版本。

    参数说明:
        state: ``TurnState``(读 ``binding_id`` / ``revision`` / ``knowledge_version``)。
        knowledge_module: 知识领域模块(默认 ``bot.knowledge``)。

    返回参数:
        增量字典:通过时 ``status="final"``、``route="end"``;否则 ``reload`` 或 ``stale``。

    使用示例:
        ``commit_check(state, knowledge_module=knowledge)``
    """
    if knowledge_module is None:
        from ... import knowledge as knowledge_module
    if state.get("lost_ownership"):
        return {"status": STALE, "skip_reason": "lease_lost", "bubbles": [],
                "lost_ownership": True, "route": "end"}
    token = state.get("claim_token")
    if token and not recovery.renew_claim(int(state.get("turn_id")), str(token)):
        return {"status": STALE, "skip_reason": "lease_lost", "bubbles": [],
                "lost_ownership": True, "route": "end"}
    fresh = (BotBinding.objects.filter(pk=state.get("binding_id"))
             .values_list("status", "memory_revision").first())
    if fresh is None or fresh[0] != BotBinding.Status.ACTIVE:
        return {"status": STALE, "skip_reason": "unbound", "bubbles": [], "route": "end"}
    if int(fresh[1] or 0) != int(state.get("revision") or 0):
        budget = state.get("budget")
        if budget is not None and budget.can_call_model():
            return {"route": "reload"}
        return {"status": STALE, "skip_reason": "memory_changed", "bubbles": [],
                "route": "end"}
    snapshot = str(state.get("knowledge_version") or "").strip()
    if snapshot:
        # 全部撤回时当前指纹为空，同样意味着原有证据失效。
        current = knowledge_module.current_version_key()
        if current != snapshot:
            budget = state.get("budget")
            if budget is not None and budget.can_call_model():
                return {"route": "reload"}
            return {"bubbles": [knowledge_module.fallback_reply("stale")], "status": FINAL,
                    "mood": None, "meta_hit": False, "knowledge_version": "", "sources": [],
                    "route": "end"}
    return {"status": FINAL, "route": "end"}


def fixed_reply(state: dict) -> dict:
    """固定文案节点:安全前置 / 无证据等已给出 ``bubbles`` 或 ``guard_reply`` 时直接终态。

    参数说明:
        state: ``TurnState``。

    返回参数:
        增量字典:``bubbles`` 与 ``status="final"``。

    使用示例:
        ``fixed_reply(state)``(由 LangGraph 的 fixed_reply 节点调用)
    """
    bubbles = list(state.get("guard_reply") or state.get("bubbles") or [])
    if not bubbles:
        bubbles = [safety.SAFE_FALLBACK]
    return {"bubbles": bubbles, "status": FINAL, "route": "end"}


def route_after_finalize(state: dict) -> str:
    """finalize 之后的条件边:``reload`` 回 load_context,否则去 ``output_filter``。

    参数说明:
        state: ``TurnState``。

    返回参数:
        ``"reload"`` 或 ``"output_filter"``。

    使用示例:
        ``g.add_conditional_edges("finalize", route_after_finalize, {...})``
    """
    return str(state.get("route") or "output_filter")


def route_after_output_filter(state: dict) -> str:
    """output_filter 之后的条件边:``regenerate`` 或 ``commit_check``。

    参数说明:
        state: ``TurnState``。

    返回参数:
        ``"regenerate"`` 或 ``"commit_check"``。

    使用示例:
        ``g.add_conditional_edges("output_filter", route_after_output_filter, {...})``
    """
    return str(state.get("route") or "commit_check")


def route_after_commit_check(state: dict) -> str:
    """commit_check 之后的条件边:``reload`` 或 ``end``。

    参数说明:
        state: ``TurnState``。

    返回参数:
        ``"reload"`` 或 ``"end"``。

    使用示例:
        ``g.add_conditional_edges("commit_check", route_after_commit_check, {...})``
    """
    return str(state.get("route") or "end")
