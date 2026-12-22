"""帮助知识库的固定评测集:加载、分组校验与自动指标(搭子扩展 P1,spec §8)。

放行条件(spec §8 P1 行):
    - 可回答问题 Recall@3 ≥ 90%(前三段命中至少一个标注依据的问题占比);
    - 无依据问题正确拒答或追问 ≥ 95%;
    - 「有依据的正确回答占可回答问题 ≥ 85%」要人工核对答案与证据是否一致 —— 不在这里判。

设计要点:
    1. **原问题分组分调参与留出**:同一组同义改写必须在同一个 split,否则 Recall 会虚高;
       ``load_eval_set`` 会拒绝跨 split 的组;
    2. **离线可跑**:只调 ``knowledge.retrieve``(纯本地 BM25),不请求模型 ——
       评测跑得快,也能在 CI 里钉住「改检索会不会把门槛跑丢」;
    3. **只做自动项**:人工忠实度核对写进「留给人验」,不在这里造一个假指标。

关联文档:
    - 设计与决策:docs/superpowers/specs/2026-12-22-bot-agent-design.md(§3、§8)
    - 运维手册:docs/ops/bot-knowledge.md

文件信息:
    文件名称          bot/knowledge_eval.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-22        shiliu153          搭子扩展 P1:固定评测集指标与放行判定
"""

import json
import re
from pathlib import Path

from django.conf import settings

from . import knowledge

#: spec §8 P1 的两条自动放行线
REQUIRED_RECALL_AT_3 = 0.90
REQUIRED_REFUSAL_ACCURACY = 0.95
SPLITS = ("tune", "holdout")


class EvalSetError(ValueError):
    """评测集格式不合法(缺字段、分组跨 split 等)。"""


def _normalize(text: str) -> str:
    """评测比对用的归一:只留汉字 / 字母 / 数字,转小写。

    参数说明:
        text: 待归一文本。

    返回参数:
        归一后的字符串。

    使用示例:
        ``_normalize("关闭与清空")`` 得到 ``"关闭与清空"``

    备注信息:
        与 ``knowledge.normalize_text`` 同口径,但这里只需要「包不包含」。
    """
    return re.sub(r"[^\w\u4e00-\u9fff]+", "", str(text or "").lower())


def load_eval_set(path) -> dict:
    """读取并校验固定评测集。

    参数说明:
        path: 评测集 JSON 文件路径(只接受本地文件)。

    返回参数:
        ``{"version": int, "items": [...], "groups": {...}}``。

    使用示例:
        ``doc = load_eval_set("chatapp/bot/data/knowledge/eval_set.json")``

    备注信息:
        校验三项硬规矩:每题都有 ``id`` / ``split`` / ``question`` /
        ``should_refuse``;可回答题必须有 ``expected``;同一 ``group`` 不能跨 split。
    """
    raw = str(path or "").strip()
    if not raw or "://" in raw:
        raise EvalSetError("评测集只接受本地 JSON 文件")
    raw_path = Path(raw).expanduser()
    if raw_path.is_absolute():
        candidates = [raw_path]
    else:
        candidates = [Path.cwd() / raw_path, Path(settings.BASE_DIR) / raw_path,
                      Path(settings.BASE_DIR).parent / raw_path]
    file_path = next((item for item in candidates if item.is_file()), None)
    if file_path is None:
        raise EvalSetError(f"评测集不存在:{raw}")
    try:
        payload = json.loads(file_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise EvalSetError(f"评测集解析失败:{exc}") from exc
    if not isinstance(payload, dict):
        raise EvalSetError("评测集必须是 JSON 对象")
    items = payload.get("items")
    if not isinstance(items, list) or not items:
        raise EvalSetError("评测集缺少非空的 items 列表")
    seen_ids: set[str] = set()
    groups: dict[str, str] = {}
    cleaned: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            raise EvalSetError("items 的每一项必须是对象")
        item_id = str(item.get("id") or "").strip()
        split = str(item.get("split") or "").strip()
        question = str(item.get("question") or "").strip()
        if not item_id or not question:
            raise EvalSetError("每条评测必须有 id 与 question")
        if item_id in seen_ids:
            raise EvalSetError(f"评测 id 重复:{item_id}")
        seen_ids.add(item_id)
        if split not in SPLITS:
            raise EvalSetError(f"{item_id} 的 split 必须是 {'/'.join(SPLITS)}")
        if "should_refuse" not in item:
            raise EvalSetError(f"{item_id} 缺少 should_refuse")
        should_refuse = bool(item["should_refuse"])
        expected = item.get("expected") or []
        if not should_refuse and not expected:
            raise EvalSetError(f"{item_id} 是可回答题,必须给 expected")
        group = str(item.get("group") or item_id).strip()
        if group in groups and groups[group] != split:
            raise EvalSetError(f"同一原问题组 {group} 跨了调参 / 留出集")
        groups[group] = split
        cleaned.append({
            "id": item_id,
            "split": split,
            "group": group,
            "question": question,
            "should_refuse": should_refuse,
            "expected": expected,
            "facts": [str(fact) for fact in (item.get("facts") or [])],
            "reason": str(item.get("reason") or ""),
        })
    for split in SPLITS:
        if not any(item["split"] == split and not item["should_refuse"] for item in cleaned):
            raise EvalSetError(f"{split} 缺少可回答问题")
        if not any(item["split"] == split and item["should_refuse"] for item in cleaned):
            raise EvalSetError(f"{split} 缺少应拒答问题")
    return {"version": int(payload.get("version") or 1), "items": cleaned, "groups": groups}


def _matches_expected(chunk, expected: dict) -> bool:
    """判断一个检索片段是否命中标注依据(文章 + 小节)。

    参数说明:
        chunk: ``knowledge.EvidenceChunk``。
        expected: ``{"article": slug, "section": 小节路径}``。

    返回参数:
        True 表示命中。

    使用示例:
        ``any(_matches_expected(c, e) for c in retrieval.chunks)``

    备注信息:
        ``section`` 按归一后的子串比:小节路径是「记忆与隐私 · 关闭与清空」时,
        标注只写「关闭与清空」也能命中。
    """
    if not expected:
        return False
    if expected.get("article") and chunk.slug != str(expected["article"]):
        return False
    section = _normalize(expected.get("section") or "")
    if section and section not in _normalize(chunk.section_path):
        return False
    return True


def _empty_bucket() -> dict:
    """建一个空指标桶。

    返回参数:
        ``{"answerable_total": 0, ...}``。

    使用示例:
        ``bucket = _empty_bucket()``(见 ``run``)

    备注信息:
        调参集与留出集各一份,最后再汇总一份总分。
    """
    return {
        "answerable_total": 0,
        "answerable_hits": 0,
        "fact_total": 0,
        "fact_hits": 0,
        "refusal_total": 0,
        "refusal_correct": 0,
        "elapsed_ms_max": 0,
        "elapsed_ms_sum": 0,
        "wrong": [],
    }


def _finalize(bucket: dict) -> dict:
    """把计数桶补成带比率的指标字典。

    参数说明:
        bucket: ``_empty_bucket`` 形状的计数桶。

    返回参数:
        增加 ``recall_at_3`` / ``refusal_accuracy`` / ``fact_coverage`` /
        ``elapsed_ms_avg`` 的指标字典。

    使用示例:
        ``metrics = _finalize(bucket)``

    备注信息:
        分母为 0 时给 ``None`` 而不是 0:没有样本时不能假装达标。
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


def run(eval_doc: dict, *, version_map: dict[str, int] | None = None,
        retriever=None) -> dict:
    """跑一遍固定评测集,返回调参 / 留出 / 汇总指标。

    参数说明:
        eval_doc: ``load_eval_set`` 的结果。
        version_map: ``{slug: version}``;为空时评当前发布版本,给定时评候选版本。
        retriever: 可注入的检索器(测试用);为空时用 ``KnowledgeRetriever()``。

    返回参数:
        ``{"tune": 指标, "holdout": 指标, "all": 指标, "items": [...]}``;
        每项明细含 ``id`` / ``split`` / ``kind`` / ``hit`` / ``facts_ok``。

    使用示例:
        ``metrics = run(load_eval_set(eval_path))``

    备注信息:
        - 可回答题:``retrieve`` 必须给 ``evidence`` 且前三段命中至少一个标注依据;
        - 应拒答题:``retrieve`` 必须给 ``no_evidence``(明确未查到 / 追问)—— 返回
          ``chat``(当成普通陪聊混过去)不算正确拒答;
        - ``facts`` 是必要事实子串,只作为诊断指标(是否出现在前三段里),不设自动门槛。
    """
    if retriever is None:
        from .agent.retrievers import KnowledgeRetriever

        retriever = KnowledgeRetriever()
    if version_map is not None:
        # 候选版本先建向量索引(幂等),再评
        knowledge.build_vector_index(knowledge.version_key_for(version_map),
                                     version_map=version_map)
    buckets = {split: _empty_bucket() for split in SPLITS}
    overall = _empty_bucket()
    details: list[dict] = []
    for item in eval_doc.get("items", []):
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
        hit = any(_matches_expected(chunk, expected)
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
    return {
        "tune": _finalize(buckets["tune"]),
        "holdout": _finalize(buckets["holdout"]),
        "all": _finalize(overall),
        "items": details,
    }


def passes(metrics: dict, split: str = "holdout") -> bool:
    """判断指标是否达到 spec §8 的 P1 自动放行线。

    参数说明:
        metrics: ``run`` 的返回。
        split: 用哪个 split 判(默认留出集 ``holdout``)。

    返回参数:
        True 表示 Recall@3 与拒答率都达标。

    使用示例:
        ``if not passes(metrics): return 1``(见 ``bot_knowledge`` 命令)

    备注信息:
        只看自动项:人工「有依据的正确回答 ≥ 85%」不在判定里(spec §8 写明要人看)。
    """
    bucket = metrics.get(split) or {}
    recall = bucket.get("recall_at_3")
    refusal = bucket.get("refusal_accuracy")
    if recall is None or refusal is None:
        return False
    return recall >= REQUIRED_RECALL_AT_3 and refusal >= REQUIRED_REFUSAL_ACCURACY


def render(metrics: dict, split: str = "holdout") -> str:
    """把指标渲染成可贴进 PR / 命令输出的几行文字。

    参数说明:
        metrics: ``run`` 的返回。
        split: 主要判定的 split 名。

    返回参数:
        多行文本(含留出集规模、Recall@3、拒答率与放行判定)。

    使用示例:
        ``print(render(metrics))``

    备注信息:
        同时打印调参集与留出集的样本数:留出集规模是验收要求之一。
    """
    lines: list[str] = []
    for name in ("tune", "holdout", "all"):
        bucket = metrics.get(name) or {}
        recall = bucket.get("recall_at_3")
        refusal = bucket.get("refusal_accuracy")
        lines.append(
            f"[{name}] 可回答 {bucket.get('answerable_hits')}/{bucket.get('answerable_total')} "
            f"Recall@3={recall:.3f}" if recall is not None else
            f"[{name}] 可回答 {bucket.get('answerable_hits')}/{bucket.get('answerable_total')} "
            f"Recall@3=n/a"
        )
        lines[-1] += (f";应拒答 {bucket.get('refusal_correct')}/{bucket.get('refusal_total')} "
                      f"拒答率={refusal:.3f}" if refusal is not None else
                      f";应拒答 {bucket.get('refusal_correct')}/{bucket.get('refusal_total')} "
                      f"拒答率=n/a")
        lines[-1] += (f";必要事实覆盖={bucket.get('fact_coverage'):.3f}"
                      if bucket.get("fact_coverage") is not None else ";必要事实覆盖=n/a")
        lines[-1] += f";检索最慢 {bucket.get('elapsed_ms_max')}ms"
    lines.append("放行判定(" + split + "):" + ("通过" if passes(metrics, split) else "未通过"))
    return "\n".join(lines)
