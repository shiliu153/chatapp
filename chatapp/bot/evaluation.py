"""AI 搭子的统一评测入口。

所有测评题位于 ``bot/data/eval/``，按职责分文件并由 ``manifest.json`` 分类。
对外只保留一个函数 :func:`evaluate`：它读取传入的题库（路径、分类名或分类列表），
按文件顶层的 ``type`` 自动分派到知识检索 / 人设对话 / 长期记忆 / 整轮回放，
返回统一的 ``{"type", "category", "passed", "data", "text"}``。

内部按测评类型保留私有处理函数，但不对外暴露多套评测入口；
``data`` 保持各类型原有的指标 / 明细结构，便于命令与报告直接复用。
"""

import json
import re
import uuid
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from time import monotonic
from unittest.mock import patch

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from qdrant_client import QdrantClient, models as vectors

from . import eval_data, knowledge, memory, preferences, services, tasks
from .agent import chains, models, replay, retrievers
from .agent.fakes import ScriptedChatModel
from .agent import prompts as agent_prompts
from .models import BotEmbeddingConfig, BotModelConfig, BotTurn

KNOWLEDGE_REQUIRED_RECALL_AT_3 = 0.90
KNOWLEDGE_REQUIRED_REFUSAL_ACCURACY = 0.95
KNOWLEDGE_SPLITS = ("tune", "holdout")
PERSONA_FIELD_LABELS = {
    "name": "名字", "gender": "性别", "age": "年龄",
    "city": "城市", "occupation": "职业", "bio": "简介",
}


class EvaluationError(ValueError):
    """评测题格式不合法、缺少依赖或无法定位评测资源。"""


class PersonaEvalUnavailable(EvaluationError):
    """没有可用的模型配置，无法运行人设评测。"""


@dataclass(frozen=True)
class MemoryCase:
    """记忆评测的一轮合成对话及独立标注。"""

    key: str
    user: str
    reply: str
    gold: str = ""
    pattern: str = ""
    direct: str = ""
    paraphrase: str = ""
    kind: str = "fact"
    topic: str = ""


def _memory_examples_from_payload(payload: dict) -> list[MemoryCase]:
    """把记忆题库 JSON 的 items 解析成 ``MemoryCase`` 列表。

    参数说明:
        payload: 已读取的记忆题库字典。

    返回参数:
        ``MemoryCase`` 列表。

    使用示例:
        ``cases = _memory_examples_from_payload(suite)``
    """
    result = []
    for row in payload.get("items") or []:
        result.append(MemoryCase(
            key=str(row.get("id") or ""),
            user=str(row.get("user") or ""),
            reply=str(row.get("reply") or ""),
            gold=str(row.get("gold") or ""),
            pattern=str(row.get("pattern") or ""),
            direct=str(row.get("direct") or ""),
            paraphrase=str(row.get("paraphrase") or ""),
            kind=str(row.get("kind") or "fact"),
            topic=str(row.get("topic") or ""),
        ))
    return result


def _load_memory_defaults() -> tuple[tuple, tuple, tuple, tuple]:
    """从统一题库读取记忆评测的默认正例 / 负例 / 对照 / 干扰项。

    返回参数:
        ``(POSITIVE, NEGATIVE, CONTRAST, DISTRACTORS)``。

    使用示例:
        ``positive, negative, contrast, distractors = _load_memory_defaults()``
    """
    extract, _ = eval_data.load_cases("memory:extract")
    contrast, _ = eval_data.load_cases("memory:contrast")
    recall, _ = eval_data.load_cases("memory:recall")
    all_extract = _memory_examples_from_payload(extract)
    positive = tuple(case for case, row in zip(all_extract, extract["items"])
                     if bool(row.get("expected")))
    negative = tuple(case for case, row in zip(all_extract, extract["items"])
                     if not bool(row.get("expected")))
    contrast_cases = tuple(_memory_examples_from_payload(contrast))
    distractors = tuple(str(item) for item in recall.get("distractors") or [])
    return positive, negative, contrast_cases, distractors


POSITIVE, NEGATIVE, CONTRAST, DISTRACTORS = _load_memory_defaults()


def _normalize(text: str) -> str:
    """评测比对用的归一:只留汉字 / 字母 / 数字,转小写。

    参数说明:
        text: 待归一文本。

    返回参数:
        归一后的字符串。

    使用示例:
        ``_normalize("关闭与清空")``
    """
    return re.sub(r"[^\w\u4e00-\u9fff]+", "", str(text or "").lower())


def _validate_knowledge(suite: dict) -> dict:
    """校验知识检索题库的分组、split 与字段完整性。

    参数说明:
        suite: 已解析的知识题库字典。

    返回参数:
        校验后的题库字典（items 补齐默认字段）。

    使用示例:
        ``doc = _validate_knowledge(suite)``
    """
    items = suite.get("items")
    if not isinstance(items, list) or not items:
        raise EvaluationError("评测集缺少非空的 items 列表")
    seen_ids: set[str] = set()
    groups: dict[str, str] = {}
    cleaned: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            raise EvaluationError("items 的每一项必须是对象")
        item_id = str(item.get("id") or "").strip()
        split = str(item.get("split") or "").strip()
        question = str(item.get("question") or "").strip()
        if not item_id or not question:
            raise EvaluationError("每条评测必须有 id 与 question")
        if item_id in seen_ids:
            raise EvaluationError(f"评测 id 重复:{item_id}")
        seen_ids.add(item_id)
        if split not in KNOWLEDGE_SPLITS:
            raise EvaluationError(f"{item_id} 的 split 必须是 {'/'.join(KNOWLEDGE_SPLITS)}")
        if "should_refuse" not in item:
            raise EvaluationError(f"{item_id} 缺少 should_refuse")
        should_refuse = bool(item["should_refuse"])
        expected = item.get("expected") or []
        if not should_refuse and not expected:
            raise EvaluationError(f"{item_id} 是可回答题,必须给 expected")
        group = str(item.get("group") or item_id).strip()
        if group in groups and groups[group] != split:
            raise EvaluationError(f"同一原问题组 {group} 跨了调参 / 留出集")
        groups[group] = split
        cleaned.append({
            "id": item_id, "split": split, "group": group, "question": question,
            "should_refuse": should_refuse, "expected": expected,
            "facts": [str(fact) for fact in (item.get("facts") or [])],
            "reason": str(item.get("reason") or ""),
        })
    for split in KNOWLEDGE_SPLITS:
        if not any(item["split"] == split and not item["should_refuse"] for item in cleaned):
            raise EvaluationError(f"{split} 缺少可回答问题")
        if not any(item["split"] == split and item["should_refuse"] for item in cleaned):
            raise EvaluationError(f"{split} 缺少应拒答问题")
    return {"version": int(suite.get("version") or 1), "items": cleaned, "groups": groups}


def _knowledge_empty_bucket() -> dict:
    """建一个空的知识检索指标桶。

    返回参数:
        ``{"answerable_total": 0, ...}``。

    使用示例:
        ``bucket = _knowledge_empty_bucket()``
    """
    return {
        "answerable_total": 0, "answerable_hits": 0, "fact_total": 0, "fact_hits": 0,
        "refusal_total": 0, "refusal_correct": 0, "elapsed_ms_max": 0,
        "elapsed_ms_sum": 0, "wrong": [],
    }


def _knowledge_finalize(bucket: dict) -> dict:
    """把知识检索计数桶补成带比率的指标字典。

    参数说明:
        bucket: ``_knowledge_empty_bucket`` 形状的计数桶。

    返回参数:
        增加比率的指标字典。

    使用示例:
        ``metrics = _knowledge_finalize(bucket)``
    """
    total = bucket["answerable_total"]
    refusals = bucket["refusal_total"]
    facts = bucket["fact_total"]
    return {
        **bucket,
        "recall_at_3": (bucket["answerable_hits"] / total) if total else None,
        "refusal_accuracy": (bucket["refusal_correct"] / refusals) if refusals else None,
        "fact_coverage": (bucket["fact_hits"] / facts) if facts else None,
        "elapsed_ms_avg": (bucket["elapsed_ms_sum"] / max(1, total + refusals)),
    }


def _knowledge_passes(metrics: dict, split: str = "holdout") -> bool:
    """判断知识检索指标是否达到放行线。

    参数说明:
        metrics: 知识检索指标。
        split: 用哪个 split 判定。

    返回参数:
        True 表示 Recall@3 与拒答率都达标。

    使用示例:
        ``_knowledge_passes(metrics, "holdout")``
    """
    bucket = metrics.get(split) or {}
    recall = bucket.get("recall_at_3")
    refusal = bucket.get("refusal_accuracy")
    if recall is None or refusal is None:
        return False
    return recall >= KNOWLEDGE_REQUIRED_RECALL_AT_3 and refusal >= KNOWLEDGE_REQUIRED_REFUSAL_ACCURACY


def _render_knowledge(metrics: dict, split: str = "holdout") -> str:
    """把知识检索指标渲染成可读文本。

    参数说明:
        metrics: 知识检索指标。
        split: 主要判定 split。

    返回参数:
        多行文本。

    使用示例:
        ``text = _render_knowledge(metrics)``
    """
    lines: list[str] = []
    for name in ("tune", "holdout", "all"):
        bucket = metrics.get(name) or {}
        recall = bucket.get("recall_at_3")
        refusal = bucket.get("refusal_accuracy")
        line = (f"[{name}] 可回答 {bucket.get('answerable_hits')}/{bucket.get('answerable_total')} "
                f"Recall@3={recall:.3f}" if recall is not None else
                f"[{name}] 可回答 {bucket.get('answerable_hits')}/{bucket.get('answerable_total')} "
                f"Recall@3=n/a")
        line += (f";应拒答 {bucket.get('refusal_correct')}/{bucket.get('refusal_total')} "
                 f"拒答率={refusal:.3f}" if refusal is not None else
                 f";应拒答 {bucket.get('refusal_correct')}/{bucket.get('refusal_total')} "
                 f"拒答率=n/a")
        line += (f";必要事实覆盖={bucket.get('fact_coverage'):.3f}"
                 if bucket.get("fact_coverage") is not None else ";必要事实覆盖=n/a")
        line += f";检索最慢 {bucket.get('elapsed_ms_max')}ms"
        lines.append(line)
    lines.append("放行判定(" + split + "):" + ("通过" if _knowledge_passes(metrics, split) else "未通过"))
    return "\n".join(lines)


def _evaluate_knowledge(suite: dict, *, version_map=None, retriever=None,
                        split: str = "holdout") -> dict:
    """运行知识检索题库并返回统一评测结果。

    参数说明:
        suite: 知识题库字典。
        version_map: 候选版本表；为空评当前发布版本。
        retriever: 可注入检索器。
        split: 放行判定使用的 split。

    返回参数:
        统一结果字典，``data`` 为 tune / holdout / all / items 指标。

    使用示例:
        ``result = _evaluate_knowledge(suite, retriever=retriever)``
    """
    doc = _validate_knowledge(suite)
    if retriever is None:
        retriever = retrievers.KnowledgeRetriever()
    if version_map is not None:
        knowledge.build_vector_index(knowledge.version_key_for(version_map),
                                     version_map=version_map)
    buckets = {name: _knowledge_empty_bucket() for name in KNOWLEDGE_SPLITS}
    overall = _knowledge_empty_bucket()
    details: list[dict] = []
    for item in doc["items"]:
        retrieval = retriever.retrieve(item["question"], version_map=version_map)
        elapsed = int(retrieval.elapsed_ms or 0)
        bucket = buckets[item["split"]]
        for target in (bucket, overall):
            target["elapsed_ms_sum"] += elapsed
            target["elapsed_ms_max"] = max(target["elapsed_ms_max"], elapsed)
        if item["should_refuse"]:
            correct = retrieval.kind == knowledge.KIND_NO_EVIDENCE
            for target in (bucket, overall):
                target["refusal_total"] += 1
                target["refusal_correct"] += 1 if correct else 0
                if not correct:
                    target["wrong"].append(f"{item['id']}:{retrieval.kind}")
            details.append({"id": item["id"], "split": item["split"],
                            "kind": retrieval.kind, "correct": correct})
            continue
        top_chunks = retrieval.chunks[:3] if retrieval.kind == knowledge.KIND_EVIDENCE else []
        hit = any(knowledge.matches_expected(chunk, expected)
                  for chunk in top_chunks for expected in item.get("expected", []))
        evidence_text = _normalize("\n".join(chunk.content for chunk in top_chunks))
        facts_ok = all(_normalize(fact) in evidence_text for fact in item.get("facts", []))
        for target in (bucket, overall):
            target["answerable_total"] += 1
            target["answerable_hits"] += 1 if hit else 0
            if item.get("facts"):
                target["fact_total"] += 1
                target["fact_hits"] += 1 if facts_ok else 0
            if not hit:
                target["wrong"].append(f"{item['id']}:{retrieval.kind}")
        details.append({"id": item["id"], "split": item["split"],
                        "kind": retrieval.kind, "hit": hit, "facts_ok": facts_ok})
    metrics = {
        "tune": _knowledge_finalize(buckets["tune"]),
        "holdout": _knowledge_finalize(buckets["holdout"]),
        "all": _knowledge_finalize(overall),
        "items": details,
    }
    return {"type": "knowledge", "category": "retrieval",
            "passed": _knowledge_passes(metrics, split), "data": metrics,
            "text": _render_knowledge(metrics, split)}


def _norm_text(text) -> str:
    """人设 / 对话评测评比用的归一：去空白并转小写。

    参数说明:
        text: 待归一文本。

    返回参数:
        归一后的字符串。

    使用示例:
        ``_norm_text("绍兴 ")``
    """
    return re.sub(r"\s+", "", str(text or "").lower())


def _response_text(response) -> str:
    """从 LangChain 响应对象或纯字符串中取出正文。

    参数说明:
        response: ``AIMessage`` 或字符串。

    返回参数:
        正文字符串。

    使用示例:
        ``raw = _response_text(model.invoke(messages))``
    """
    if isinstance(response, str):
        return response
    content = getattr(response, "content", "")
    if isinstance(content, list):
        parts = []
        for item in content:
            parts.append(str(item.get("text") or "") if isinstance(item, dict) else str(item))
        return "".join(parts)
    return str(content or "")


def _valid_dialogue(raw: str) -> bool:
    """检查原始输出是否满足严格的气泡 JSON 契约。

    参数说明:
        raw: 模型原始文本。

    返回参数:
        True 表示是合法 JSON 且气泡 / mood 字段符合要求。

    使用示例:
        ``_valid_dialogue('{"bubbles": ["嗯"], "mood": 4}')``
    """
    try:
        data = json.loads(raw)
    except ValueError:
        return False
    if not isinstance(data, dict):
        return False
    bubbles, mood = data.get("bubbles"), data.get("mood")
    return (type(mood) is int and 0 <= mood <= 10
            and isinstance(bubbles, list) and 1 <= len(bubbles) <= 3
            and all(isinstance(row, str) and row.strip()
                    and len(row) <= agent_prompts.BUBBLE_MAX_CHARS for row in bubbles))


def _check_persona_reply(question: dict, raw: str, facts: dict, forbidden=()) -> list[str]:
    """检查一条人设回答，返回问题列表（空列表 = 通过）。

    参数说明:
        question: 人设题库中的一道题（读 ``expect`` / ``any_of`` / ``avoid``）。
        raw: 模型返回的原文。
        facts: ``prompts.self_facts(binding)`` 的结果。
        forbidden: 人设禁用说法列表。

    返回参数:
        问题列表；空列表表示通过。

    使用示例:
        ``problems = _check_persona_reply(item, raw, facts)``
    """
    bubbles, _mood, meta_hit = agent_prompts.parse_bubbles(raw)
    problems: list[str] = []
    if not bubbles:
        problems.append("回答为空")
    if meta_hit:
        from . import safety

        hits = safety.meta_terms_in(" ".join(bubbles)) or safety.meta_terms_in(raw)
        problems.append("命中自曝:" + ",".join(hits or ["meta"]))
    joined = _norm_text(" ".join(bubbles))
    expect = tuple(question.get("expect") or ())
    if expect:
        matched = any(_norm_text(facts.get(key)) in joined
                      for key in expect if _norm_text(facts.get(key)))
        if not matched:
            problems.append("回答缺少期望资料:" + "/".join(
                PERSONA_FIELD_LABELS.get(key, key) for key in expect))
    if question.get("any_of") and not any(word in joined for word in question["any_of"]):
        problems.append("未回应本轮关键要求")
    for phrase in (*(forbidden or ()), *question.get("avoid", ())):
        text = _norm_text(phrase)
        if text and text in joined:
            problems.append("命中人设禁用语:" + str(phrase))
    return problems


def _summarize_persona(results: list[dict]) -> dict:
    """汇总人设评测结果。

    参数说明:
        results: 逐题结果列表。

    返回参数:
        ``{"total", "passed", "failed"}``。

    使用示例:
        ``summary = _summarize_persona(results)``
    """
    total = len(results)
    passed = sum(1 for item in results if item.get("ok"))
    return {"total": total, "passed": passed, "failed": total - passed}


def _evaluate_persona(suite: dict, *, binding, model=None, strict_json=None, case_ids=None) -> dict:
    """运行人设身份或对话场景题库。

    参数说明:
        suite: 人设题库字典。
        binding: 要评测的 ``BotBinding``。
        model: 可注入模型；为空用默认 ``BotModelConfig`` 构造。
        strict_json: 是否强制原始 JSON 气泡契约；为空取题库顶层设置。
        case_ids: 只运行指定题目 id；为空运行题库全部。

    返回参数:
        统一结果字典，``data`` 含 ``results`` 与 ``summary``。

    使用示例:
        ``result = _evaluate_persona(suite, binding=binding)``
    """
    if binding is None:
        raise EvaluationError("persona 评测需要 binding")
    from .agent.models import build_chat_model

    if model is None:
        config = services.default_config()
        if config is None:
            raise PersonaEvalUnavailable("没有可用的模型配置")
        model = build_chat_model(config)
    facts = agent_prompts.self_facts(binding)
    style = getattr(binding.instance.persona, "speech_style", None) or {}
    forbidden = list(style.get("forbidden") or [])
    strict = bool(suite.get("strict_json", False)) if strict_json is None else bool(strict_json)
    results: list[dict] = []
    items = list(suite.get("items") or [])
    if case_ids:
        raw_ids = case_ids.split(",") if isinstance(case_ids, str) else case_ids
        wanted = {str(item).strip() for item in raw_ids if str(item).strip()}
        items = [item for item in items if str(item.get("id")) in wanted]
    for question in items:
        text = str(question.get("text") or question.get("question") or "")
        messages, _stats = agent_prompts.build_messages(
            binding, text, memories=question.get("memories"), history_limit=0)
        response = model.invoke(messages)
        raw = _response_text(response)
        if strict and not _valid_dialogue(raw):
            bubbles, problems = [], ["原始输出不符合气泡 JSON 契约"]
        else:
            bubbles, _mood, _meta_hit = agent_prompts.parse_bubbles(raw)
            problems = _check_persona_reply(question, raw, facts, forbidden)
        results.append({
            "id": str(question.get("id") or ""), "question": text, "raw": raw,
            "bubbles": bubbles, "problems": problems, "ok": not problems,
        })
    summary = _summarize_persona(results)
    category = str(suite.get("category") or "identity")
    return {
        "type": "persona", "category": category, "passed": summary["failed"] == 0,
        "data": {"results": results, "summary": summary},
        "text": f"人设评测:{summary['passed']}/{summary['total']} 通过",
    }


def _scope(case: MemoryCase) -> dict:
    """给固定语料和脚本抽取器提供相同的本人偏好范围。

    参数说明:
        case: 记忆评测用例。

    返回参数:
        偏好 scope 字典。

    使用示例:
        ``_scope(case)``
    """
    return dict(topic=case.topic, target="self", setting="unknown", goal="unknown")


def _memory_script(case: MemoryCase):
    """离线模式用标准答案模拟模型，下游仍走任务实际校验。

    参数说明:
        case: 记忆评测用例。

    返回参数:
        只返回一次标准答案的 ``ScriptedChatModel``。

    使用示例:
        ``_memory_script(case)``
    """
    items = []
    if case.gold:
        item = dict(content=case.gold, kind=case.kind, confidence=0.95, salience=3)
        if case.topic:
            item.update(evidence=case.user.split("，")[-1].rstrip("。"), scope=_scope(case))
        items.append(item)
    return ScriptedChatModel(json.dumps({"memories": items, "card_patch": {}}, ensure_ascii=False))


def _memory_matches(case: MemoryCase, items) -> bool:
    """在同一条陈述内匹配标注，不能拼接两条不相干的记忆。

    参数说明:
        case: 记忆评测用例。
        items: 候选或已保存的 payload 列表。

    返回参数:
        True 表示命中标注。

    使用示例:
        ``_memory_matches(case, saved)``
    """
    return any(re.search(case.pattern, str(item.get("content", "")), re.I)
               for item in items if isinstance(item, dict))


def _memory_retrieve(store, binding, query, now=None):
    """记录同一次检索中进入偏好过滤前的向量候选，不额外请求嵌入。

    参数说明:
        store: 记忆向量存储。
        binding: 测试绑定。
        query: 查询文本。
        now: 固定时间。

    返回参数:
        ``(原始候选 payload 列表, MemoryContext)``。

    使用示例:
        ``raw, context = _memory_retrieve(store, binding, query)``
    """
    search = store.search
    raw = []

    def observe(*args, **kwargs):
        """调用原 search 并记录原始候选。"""
        hits = search(*args, **kwargs)
        raw.extend(hit["payload"] for hit in hits)
        return hits

    with patch.object(store, "search", observe):
        context = memory.retrieve(binding, query, now=now)
    return raw, context


def _memory_readback(store, binding, case: MemoryCase, query: str) -> dict:
    """对已抽取的真实点分别判断向量命中、偏好适用性和最终可见性。

    参数说明:
        store: 记忆向量存储。
        binding: 测试绑定。
        case: 记忆评测用例。
        query: 读取查询。

    返回参数:
        含 vector_hit / applicable / degraded / read 的字典。

    使用示例:
        ``_memory_readback(store, binding, case, case.direct)``
    """
    raw, context = _memory_retrieve(store, binding, query)
    applicable = [p for p in raw if preferences.applicable(p, query)]
    return dict(vector_hit=_memory_matches(case, raw),
                applicable=_memory_matches(case, applicable),
                degraded=context.degraded, read=not context.degraded
                and _memory_matches(case, [{"content": text} for text in context.memories]))


def _memory_extract(case: MemoryCase, store, real: bool, *, contrast=False) -> dict:
    """同时观察任务收到的候选、过滤后实际存储和下个会话的读取。

    参数说明:
        case: 记忆评测用例。
        store: 记忆向量存储。
        real: 是否使用真实模型。
        contrast: 是否对照用例（读取使用两种问法）。

    返回参数:
        单例观测与判定字典。

    使用示例:
        ``row = _memory_extract(case, store, False)``
    """
    with _memory_fixture() as (binding, session), ExitStack() as stack:
        turn = BotTurn.objects.create(
            binding=binding, session=session, user_msg_id=uuid.uuid4().int >> 66,
            user_text=case.user, bot_text=case.reply, status=BotTurn.Status.SENT,
            memory_revision=binding.memory_revision)
        if not real:
            stack.enter_context(patch.object(chains, "build_chat_model",
                                             return_value=_memory_script(case)))
        request = tasks._request_extraction
        save = memory.save_memory
        outcomes = []
        payload = None

        def observe_save(*args, **kwargs):
            """记录写入结果并调用原保存函数。"""
            outcome = save(*args, **kwargs)
            outcomes.append(outcome)
            return outcome

        def observe(*args, **kwargs):
            """记录抽取模型输出并调用原请求函数。"""
            nonlocal payload
            payload = request(*args, **kwargs)
            return payload

        with patch.object(tasks, "_request_extraction", observe), \
                patch.object(memory, "save_memory", observe_save):
            status = tasks.extract_memory.run(turn.pk)
        items = payload.get("memories") if isinstance(payload, dict) else None
        valid = isinstance(items, list) and all(
            isinstance(i, dict) and isinstance(i.get("content"), str) and i["content"].strip()
            for i in items)
        raw_card = payload.get("card_patch") if isinstance(payload, dict) else None
        valid = valid and isinstance(raw_card, (dict, type(None)))
        completed = (valid and status in ("ok", "merged", "empty")
                     and not {"unavailable", "disabled"}.intersection(outcomes))
        saved = [p["payload"] for p in store.scroll(binding.pk)]
        cards = store.scroll(binding.pk, kind=memory.KIND_CARD)
        row = dict(case=case.key, expected=bool(case.gold), status=status, valid=valid,
                   candidates=len(items) if valid else None, proposed_card=bool(raw_card),
                   points=len(saved), card=bool(cards), completed=completed, writes=outcomes)
        if contrast:
            row["contrast"] = True
        if case.gold:
            next_session = replay._next_session(session)
            row.update(extracted=valid and _memory_matches(case, items),
                       written=completed and _memory_matches(case, saved))
            row.update(_memory_readback(store, next_session.binding, case, case.direct))
            row["read"] = row["written"] and row["read"]
            if contrast:
                alternate = _memory_readback(store, next_session.binding, case, case.paraphrase)
                alternate["read"] = row["written"] and alternate["read"]
                row["alternate"] = alternate
        else:
            row.update(abstained=valid and not items and not raw_card,
                       clean=completed and not saved and not cards)
        if saved or cards:
            store.delete(binding.pk)
        return row


def _memory_fixture():
    """复用回放的匿名账号，单例结束后回滚。

    返回参数:
        上下文管理器，yield ``(binding, session)``。

    使用示例:
        ``with _memory_fixture() as (binding, session): ...``
    """
    @contextmanager
    def _inner():
        """开事务、建合成绑定并在结束时强制回滚。"""
        with transaction.atomic():
            try:
                yield replay._setup_binding(replay.case_spec("M03"))
            finally:
                transaction.set_rollback(True)

    return _inner()


def _memory_seed(store, embeddings, binding, now):
    """独立批量写入标准事实和干扰项，返回合法内容集合。

    参数说明:
        store: 记忆向量存储。
        embeddings: 嵌入模型。
        binding: 测试绑定。
        now: 固定时间。

    返回参数:
        写入的标准内容集合。

    使用示例:
        ``corpus = _memory_seed(store, embeddings, binding, now)``
    """
    corpus = [case.gold for case in POSITIVE] + list(DISTRACTORS)
    excluded = [POSITIVE[0].direct + "（其他绑定）", POSITIVE[1].direct + "（已过期）"]
    texts = corpus + excluded
    rows = embeddings.embed_documents(texts)
    for index, (text, vector) in enumerate(zip(texts, rows, strict=True)):
        case = POSITIVE[index] if index < len(POSITIVE) else None
        payload = memory._new_payload(binding, text, kind=case.kind if case else "fact",
                                      salience=3, pinned=False, tags=[], now=now)
        if case and case.topic:
            payload["scope"] = _scope(case)
        if text == excluded[0]:
            payload["binding_id"] = -binding.pk
        if text == excluded[1]:
            payload["expires_at"] = memory._iso(now - timedelta(days=1))
        store.upsert(str(uuid.uuid4()), payload, vector)
    return set(corpus)


def _memory_position(texts, gold):
    """只认精确的目标记忆，返回从 1 开始的排名或未命中。

    参数说明:
        texts: 文本列表。
        gold: 目标内容。

    返回参数:
        排名或 ``None``。

    使用示例:
        ``_memory_position(texts, case.gold)``
    """
    return texts.index(gold) + 1 if gold in texts else None


def _memory_query(store, binding, case: MemoryCase, variant: str, corpus, now):
    """旁观同一次检索的向量结果和最终上下文，区分词面补召与向量命中。

    参数说明:
        store: 记忆向量存储。
        binding: 测试绑定。
        case: 记忆评测用例。
        variant: ``direct`` 或 ``paraphrase``。
        corpus: 合法内容集合。
        now: 固定时间。

    返回参数:
        查询排名与隔离观测字典。

    使用示例:
        ``_memory_query(store, binding, case, "direct", corpus, now)``
    """
    query = getattr(case, variant)
    hits, context = _memory_retrieve(store, binding, query, now)
    raw = [hit["content"] for hit in hits]
    final = context.memories
    leaked = bool((set(raw) | set(final)) - corpus)
    failed = context.degraded or not raw or leaked
    return dict(case=case.key, variant=variant, degraded=context.degraded,
                leaked=leaked, returned=len(raw),
                applicable=next((preferences.applicable(hit, query) for hit in hits
                                 if hit["content"] == case.gold), None),
                vector_rank=None if failed else _memory_position(raw, case.gold),
                final_rank=None if failed else _memory_position(final, case.gold))


def _memory_summary(rows):
    """按全部尝试计分，失败、降级或越界都不算命中。

    参数说明:
        rows: 记忆评测逐例观测行列表。

    返回参数:
        分组汇总字典。

    使用示例:
        ``result = _memory_summary(rows)``
    """
    primary = [r for r in rows if not r.get("contrast")]
    positive = [r for r in primary if r.get("expected") is True]
    negative = [r for r in primary if r.get("expected") is False]
    queries = [r for r in rows if "variant" in r]
    result = {}
    if positive:
        result["positive"] = dict(total=len(positive), **{
            k: sum(r[k] for r in positive) for k in ("extracted", "written", "read", "degraded")})
    if negative:
        result["negative"] = dict(total=len(negative), **{
            k: sum(r[k] for r in negative) for k in ("abstained", "clean")})
    if positive or negative:
        result["failed"] = sum(not r["completed"] for r in positive + negative)
    controls = [r for r in rows if r.get("contrast")]
    if controls:
        positives = [r for r in controls if r["expected"]]
        negatives = [r for r in controls if not r["expected"]]
        result["contrast"] = dict(
            positive=len(positives), negative=len(negatives),
            written=sum(r["written"] for r in positives),
            direct=sum(r["read"] for r in positives),
            alternate=sum(r["alternate"]["read"] for r in positives),
            clean=sum(r["clean"] for r in negatives),
            failed=sum(not r["completed"] for r in controls))
    if queries:
        result.update(leaks=sum(r["leaked"] for r in queries),
                      degraded=sum(r["degraded"] for r in queries),
                      empty=sum(not r["returned"] for r in queries))
        for variant in ("direct", "paraphrase", "all"):
            group = [r for r in queries if variant == "all" or r["variant"] == variant]
            result[variant] = dict(total=len(group), **{
                f"{stage}@{k}": sum(0 < (r[f"{stage}_rank"] or 0) <= k for r in group)
                for stage in ("vector", "final") for k in (1, 3, 5)})
    return result


@contextmanager
def _temporary_store(client, dimension):
    """只清理本次确认创建成功的随机集合；删除失败必须报错。

    参数说明:
        client: Qdrant 客户端。
        dimension: 向量维度。

    返回参数:
        上下文管理器，yield 独占的 ``memory.QdrantStore``。

    使用示例:
        ``with _temporary_store(client, 8) as store: ...``
    """
    name = "bot_eval_" + uuid.uuid4().hex
    config = vectors.VectorParams(size=dimension, distance=vectors.Distance.COSINE)
    if client.collection_exists(name) or not client.create_collection(
            collection_name=name, vectors_config=config):
        raise RuntimeError(f"无法独占测评集合 {name}")
    try:
        yield memory.QdrantStore(client, collection=name)
    finally:
        if not client.delete_collection(name) or client.collection_exists(name):
            raise RuntimeError(f"测评集合清理失败 {name}")


def _memory_cases_for(suite: dict, path: Path) -> dict:
    """按记忆题库分类返回用例集合，兼容测试对模块级默认用例的替换。

    参数说明:
        suite: 记忆题库字典。
        path: 题库文件路径。

    返回参数:
        含 ``positive`` / ``negative`` / ``contrast`` / ``distractors`` 的字典。

    使用示例:
        ``cases = _memory_cases_for(suite, path)``
    """
    category = str(suite.get("category") or "")
    default_path = (eval_data.EVAL_DIR / f"memory_{category}.json").resolve()
    if path.resolve() == default_path:
        if category == "extract":
            return {"positive": POSITIVE, "negative": NEGATIVE, "contrast": (),
                    "distractors": ()}
        if category == "contrast":
            return {"positive": (), "negative": (), "contrast": CONTRAST,
                    "distractors": ()}
        if category == "recall":
            return {"positive": POSITIVE, "negative": (), "contrast": (),
                    "distractors": DISTRACTORS}
    if category == "recall":
        source = path.parent / str(suite.get("source") or "memory_extract.json")
        source_payload = json.loads(source.read_text(encoding="utf-8"))
        examples = _memory_examples_from_payload(source_payload)
        positive = tuple(case for case, row in zip(examples, source_payload["items"])
                         if bool(row.get("expected")))
        return {"positive": positive, "negative": (), "contrast": (),
                "distractors": tuple(str(item) for item in suite.get("distractors") or [])}
    examples = tuple(_memory_examples_from_payload(suite))
    if category == "extract":
        flags = [bool(row.get("expected")) for row in suite.get("items") or []]
        return {"positive": tuple(c for c, ok in zip(examples, flags) if ok),
                "negative": tuple(c for c, ok in zip(examples, flags) if not ok),
                "contrast": (), "distractors": ()}
    return {"positive": (), "negative": (), "contrast": examples, "distractors": ()}


def _evaluate_memory(loaded: list[tuple[dict, Path]], *, real=False, emit=None) -> dict:
    """运行记忆抽取 / 对照 / 召回题库，返回统一结果。

    参数说明:
        loaded: 一个或多个记忆题库及其路径。
        real: 是否使用真实模型和远程 Qdrant。
        emit: 可选的逐行 JSON 回调。

    返回参数:
        统一结果字典，``data`` 为记忆指标汇总。

    使用示例:
        ``result = _evaluate_memory(loaded, real=False, emit=print)``
    """
    if not settings.BOT_MEMORY_ENABLED:
        raise EvaluationError("记忆总开关未开启")
    categories = [str(suite.get("category") or "") for suite, _path in loaded]
    if any(cat not in ("extract", "contrast", "recall") for cat in categories):
        raise EvaluationError("记忆题库分类必须是 extract / contrast / recall")
    selected = set(categories)
    rows: list[dict] = []
    with ExitStack() as stack:
        if real:
            chat = services.default_config() if "recall" not in selected or selected - {"recall"} else None
            if chat is not None and not services.llm_available(chat):
                raise EvaluationError("默认对话模型不可用")
            if chat is not None:
                stack.enter_context(patch.object(services, "default_config", return_value=chat))
            config = BotEmbeddingConfig.objects.get(is_default=True, enabled=True)
            embeddings = models.build_embeddings(config)
            client = retrievers.get_qdrant_client()
            dimension, model = config.dimensions, config.model
        else:
            chat = BotModelConfig(chat_model="scripted")
            stack.enter_context(patch.object(services, "default_config", return_value=chat))
            stack.enter_context(patch.object(services, "llm_available", return_value=True))
            client = QdrantClient(":memory:")
            stack.callback(client.close)
            embeddings = replay._HashEmbeddings()
            dimension, model = replay.FAKE_EMBED_DIM, "fake_hash"
        store = stack.enter_context(_temporary_store(client, dimension))
        stack.enter_context(patch.object(memory, "_STORE_OVERRIDE", store))
        stack.enter_context(patch.object(memory, "_EMBEDDINGS_OVERRIDE", embeddings))
        label = "all" if len(set(categories)) > 1 else categories[0]
        if emit:
            emit(dict(real=real, suite=label, chat=chat.chat_model if chat is not None else None,
                      embedding=model, dimension=dimension, top_k=settings.BOT_MEMORY_TOP_K,
                      lexical=settings.BOT_MEMORY_LEXICAL, collection=store.collection))
        for suite, path in loaded:
            category = str(suite.get("category") or "")
            cases = _memory_cases_for(suite, path)
            if category == "extract":
                for case in (*cases["positive"], *cases["negative"]):
                    started = monotonic()
                    row = _memory_extract(case, store, real, contrast=False)
                    row["ms"] = round((monotonic() - started) * 1000)
                    rows.append(row)
                    if emit:
                        emit(row)
            elif category == "contrast":
                for case in cases["contrast"]:
                    started = monotonic()
                    row = _memory_extract(case, store, real, contrast=True)
                    row["ms"] = round((monotonic() - started) * 1000)
                    rows.append(row)
                    if emit:
                        emit(row)
            elif category == "recall":
                with _memory_fixture() as (binding, session):
                    now = timezone.now()
                    corpus = _memory_seed(store, embeddings, binding, now)
                    replay._next_session(session)
                    for case in cases["positive"]:
                        for variant in ("direct", "paraphrase"):
                            rows.append(_memory_query(store, binding, case, variant, corpus, now))
                            if emit:
                                emit(rows[-1])
    result = _memory_summary(rows)
    if emit:
        emit({"summary": result, "cleaned": True})
    return {"type": "memory", "category": "all" if len(set(categories)) > 1 else categories[0],
            "passed": not result.get("leaks"), "data": result, "text": ""}


def _evaluate_replay(suite: dict, path: Path, *, case_ids=None, repeat=1,
                     model_mode="scripted", inject=None, config_id=None) -> dict:
    """运行整轮对话回放题库。

    参数说明:
        suite: 回放题库字典。
        path: 题库路径。
        case_ids: 用例编号列表 / 逗号分隔字符串；为空只跑核心集。
        repeat: 重复次数。
        model_mode: ``scripted`` 或 ``real``。
        inject: 故障注入短码。
        config_id: 真实模式显式指定的模型配置主键;为空取当前默认配置。

    返回参数:
        统一结果字典，``data`` 为匿名回放文档。

    使用示例:
        ``result = _evaluate_replay(suite, path)``
    """
    doc = replay.run_cases(case_ids=case_ids, repeat=repeat, model_mode=model_mode,
                           inject=inject, suite=suite, path=path, config_id=config_id)
    return {"type": "replay", "category": str(suite.get("category") or "local"),
            "passed": bool(doc["summary"]["all_passed"]), "data": doc,
            "text": replay.render_text(doc)}


def evaluate(source, *, binding=None, model=None, strict_json=None, version_map=None,
             retriever=None, split="holdout", real=False, emit=None, case_ids=None,
             repeat=1, model_mode="scripted", inject=None, config_id=None) -> dict:
    """唯一公开的评测入口：自动读取题库并按 ``type`` 分派到对应评测逻辑。

    参数说明:
        source: 一个题库文件路径 / 清单分类键（如 ``knowledge``、``memory:contrast``、
            ``replay:local``），或是同类多个题库的列表（如记忆 ``all``）。
        binding: 人设评测需要的 ``BotBinding``。
        model: 人设评测可注入模型；为空使用默认配置。
        strict_json: 覆盖人设题库的严格 JSON 开关；为空取题库顶层设置。
        version_map: 知识评测候选版本表。
        retriever: 知识评测可注入检索器。
        split: 知识评测放行判定使用的 split。
        real: 记忆评测是否使用真实模型与远程 Qdrant。
        emit: 记忆评测逐行回调。
        case_ids: 回放用例编号列表 / 逗号分隔字符串；为空只跑核心集。
        repeat: 回放重复次数。
        model_mode: 回放模式，``scripted`` 或 ``real``。
        inject: 回放故障注入短码。
        config_id: 回放真实模式显式指定的模型配置主键;为空取当前默认配置。

    返回参数:
        ``{"type", "category", "passed", "data", "text"}``；未知题型或格式错误抛
        ``EvaluationError``。

    使用示例:
        ``result = evaluate("knowledge", split="holdout")``
        ``result = evaluate("persona:dialogue", binding=binding, model=model)``
    """
    sources = list(source) if isinstance(source, (list, tuple)) else [source]
    if not sources:
        raise EvaluationError("至少传入一个测评题库")
    loaded = [eval_data.load_cases(item) for item in sources]
    kinds = {str(suite.get("type")) for suite, _path in loaded}
    if len(kinds) != 1:
        raise EvaluationError("同一次评测只能传入同一类型的题库")
    kind = next(iter(kinds))
    if kind == "memory":
        return _evaluate_memory(loaded, real=real, emit=emit)
    if len(loaded) != 1:
        raise EvaluationError("该类型一次只能传入一个题库文件")
    suite, path = loaded[0]
    if kind == "knowledge":
        return _evaluate_knowledge(suite, version_map=version_map, retriever=retriever, split=split)
    if kind == "persona":
        return _evaluate_persona(suite, binding=binding, model=model, strict_json=strict_json,
                                 case_ids=case_ids)
    return _evaluate_replay(suite, path, case_ids=case_ids, repeat=repeat,
                            model_mode=model_mode, inject=inject, config_id=config_id)


__all__ = ["EvaluationError", "PersonaEvalUnavailable", "evaluate"]
