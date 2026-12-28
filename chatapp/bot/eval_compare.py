"""两版匿名评测报告的配对差异。

按 ``(题库前缀:用例, 变体, 重复序号, 轮次)`` 配对基线与候选的逐轮结果，输出改善 /
持平 / 退步 / 缺证及各自分母；同时检查两份快照，除模型身份（模型名 / 配置主键 /
配置更新时间）外的任一因素变化都标为不可归因，不能据此推荐切换。

配对键与报告顺序只由用例与轮次决定，与基线和候选谁在左无关：调换左右只会让
改善与退步互换，配对集合不变。

关联文档:
    - P1 方案:agent-audit/2026-12-28-agent-p1-evaluation-ops-plan.md(§3.1、§4)

文件信息:
    文件名称          bot/eval_compare.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-29        shiliu153          P1-A 两版配对差异与不可归因判定
"""

from . import eval_snapshot

#: 差异报告 schema 版本
COMPARE_SCHEMA = "bot_eval_compare/v1"
#: 改善 / 退步 / 持平 / 缺证(基线缺 / 候选缺)
VERDICT_IMPROVED = "improved"
VERDICT_REGRESSED = "regressed"
VERDICT_TIED = "tied"
VERDICT_MISSING_BASELINE = "missing_baseline"
VERDICT_MISSING_CANDIDATE = "missing_candidate"
#: 允许因“换了哪个模型”而不同的快照字段(其余任何差异都导致不可归因)
MODEL_IDENTITY_FIELDS = (
    "snapshot_digest",
    "knowledge_release.version_key",
    "model.name",
    "model.config_id",
    "model.updated_at",
    "model.version",
)
#: 所有配对裁决的集合
VERDICTS = (VERDICT_IMPROVED, VERDICT_REGRESSED, VERDICT_TIED,
            VERDICT_MISSING_BASELINE, VERDICT_MISSING_CANDIDATE)


def _empty_bucket() -> dict:
    """建一个空的配对计数桶。"""
    return {
        "total": 0, "matched": 0, "improved": 0, "regressed": 0, "tied": 0,
        "missing": 0, "baseline_only": 0, "candidate_only": 0,
    }


def _bump(bucket: dict, verdict: str) -> None:
    """按裁决给计数桶加一。"""
    bucket["total"] += 1
    if verdict == VERDICT_IMPROVED:
        bucket["improved"] += 1
        bucket["matched"] += 1
    elif verdict == VERDICT_REGRESSED:
        bucket["regressed"] += 1
        bucket["matched"] += 1
    elif verdict == VERDICT_TIED:
        bucket["tied"] += 1
        bucket["matched"] += 1
    else:
        bucket["missing"] += 1
        if verdict == VERDICT_MISSING_BASELINE:
            bucket["baseline_only"] += 1
        else:
            bucket["candidate_only"] += 1


def _record_passed(record: dict) -> bool:
    """一轮是否通过(存在失败或未测断言即不算通过)。"""
    if record.get("failure"):
        return False
    return all(item.get("status") == "pass" for item in record.get("checks") or [])


def _index_records(doc: dict) -> dict:
    """把文档里的逐轮记录按稳定配对键建索引。"""
    index: dict = {}
    for case_doc in doc.get("cases") or []:
        suite = str(case_doc.get("suite") or "local")
        case_id = str(case_doc.get("case_id") or "")
        case_key = f"{suite}:{case_id}"
        variant = str(case_doc.get("variant") or "base")
        run_index = int(case_doc.get("run") or 1)
        for record in case_doc.get("turns") or []:
            key = (case_key, variant, run_index, int(record.get("turn") or 1))
            index[key] = {
                "case_id": case_id, "case_key": case_key, "suite": suite,
                "group": str(case_doc.get("group") or ""),
                "split": str(case_doc.get("split") or ""),
                "variant": variant, "repeat_index": run_index,
                "turn_index": int(record.get("turn") or 1), "record": record,
            }
    return index


def _check_diffs(baseline_record: dict | None, candidate_record: dict | None) -> dict:
    """比较两份逐轮断言的 id→status，分出改善 / 退步 / 未测集合。"""
    if baseline_record is None or candidate_record is None:
        return {"improved": [], "regressed": [],
                "untested_baseline": [], "untested_candidate": []}
    left = {str(item.get("id")): str(item.get("status")) for item in
            baseline_record.get("checks") or []}
    right = {str(item.get("id")): str(item.get("status")) for item in
             candidate_record.get("checks") or []}
    improved, regressed, untested_left, untested_right = [], [], [], []
    for check_id in sorted(set(left) | set(right)):
        before, after = left.get(check_id), right.get(check_id)
        if before == "未测" or before is None:
            untested_left.append(check_id)
        if after == "未测" or after is None:
            untested_right.append(check_id)
        if before == "pass" and after == "fail":
            regressed.append(check_id)
        elif before == "fail" and after == "pass":
            improved.append(check_id)
    return {"improved": improved, "regressed": regressed,
            "untested_baseline": untested_left, "untested_candidate": untested_right}


def compare_docs(baseline: dict, candidate: dict) -> dict:
    """对基线与候选两份匿名报告做配对差异。

    参数说明:
        baseline: 基线 ``run_cases`` 文档(或含 ``meta`` / ``cases`` 的同形报告)。
        candidate: 候选同形文档；两份文档的用例/变体/重复/轮次按稳定键配对。

    返回参数:
        匿名差异报告字典，含 ``summary`` / ``by_group`` / ``by_case`` / ``pairs`` /
        ``attribution``。

    使用示例:
        ``diff = compare_docs(base_doc, cand_doc)``

    备注信息:
        输出只含题号、变体、枚举、数值与断言 id；不含气泡、提示、模型原始返回或密钥。
        除模型身份外的任一快照字段不同（例如提示、代码、温度、题库、判分版本）即
        ``attribution.attributable`` 为 False。
    """
    baseline = baseline or {}
    candidate = candidate or {}
    meta_a = baseline.get("meta") or {}
    meta_b = candidate.get("meta") or {}
    changed_fields = eval_snapshot.diff_fields(meta_a, meta_b, ignore=MODEL_IDENTITY_FIELDS)
    attributable = not changed_fields

    index_a = _index_records(baseline)
    index_b = _index_records(candidate)
    keys = sorted(set(index_a) | set(index_b))
    summary = _empty_bucket()
    by_group: dict = {}
    by_case: dict = {}
    pairs: list = []
    for key in keys:
        left = index_a.get(key)
        right = index_b.get(key)
        base_info = left or right
        bucket_group = by_group.setdefault(base_info["group"] or "未分组", _empty_bucket())
        bucket_case = by_case.setdefault(base_info["case_key"], _empty_bucket())
        if left is None:
            verdict = VERDICT_MISSING_BASELINE
            baseline_passed = None
            candidate_passed = _record_passed(right["record"])
        elif right is None:
            verdict = VERDICT_MISSING_CANDIDATE
            baseline_passed = _record_passed(left["record"])
            candidate_passed = None
        else:
            baseline_passed = _record_passed(left["record"])
            candidate_passed = _record_passed(right["record"])
            if baseline_passed == candidate_passed:
                verdict = VERDICT_TIED
            elif candidate_passed:
                verdict = VERDICT_IMPROVED
            else:
                verdict = VERDICT_REGRESSED
        _bump(summary, verdict)
        _bump(bucket_group, verdict)
        _bump(bucket_case, verdict)
        pairs.append({
            "case_key": base_info["case_key"], "case_id": base_info["case_id"],
            "variant": base_info["variant"], "repeat_index": base_info["repeat_index"],
            "turn_index": base_info["turn_index"], "group": base_info["group"],
            "split": base_info["split"], "verdict": verdict,
            "baseline_passed": baseline_passed, "candidate_passed": candidate_passed,
            "check_diffs": _check_diffs(
                left["record"] if left else None, right["record"] if right else None),
        })
    switch_recommendable = bool(attributable and summary["missing"] == 0
                                and summary["regressed"] == 0 and summary["improved"] > 0)
    return {
        "schema": COMPARE_SCHEMA,
        "summary": summary,
        "by_group": by_group,
        "by_case": by_case,
        "pairs": pairs,
        "attribution": {
            "attributable": bool(attributable),
            "changed_fields": changed_fields,
            "allowed_model_fields": list(MODEL_IDENTITY_FIELDS),
            "note": ("仅模型身份不同，可归因" if attributable
                     else "同时存在多个因素变化或基线/候选非同条件，不可归因"),
        },
        "switch_recommendable": switch_recommendable,
    }


def compare_docs_symmetric(baseline: dict, candidate: dict) -> bool:
    """验证左右互换后配对集合一致(改善/退步互换)。

    参数说明:
        baseline: 基线文档。
        candidate: 候选文档。

    返回参数:
        True 表示两份对比的配对键集合与各自裁决一致。

    使用示例:
        ``compare_docs_symmetric(a, b)``
    """
    forward = compare_docs(baseline, candidate)
    reverse = compare_docs(candidate, baseline)
    keys_forward = [(item["case_key"], item["variant"], item["repeat_index"],
                     item["turn_index"]) for item in forward["pairs"]]
    keys_reverse = [(item["case_key"], item["variant"], item["repeat_index"],
                     item["turn_index"]) for item in reverse["pairs"]]
    if keys_forward != keys_reverse:
        return False
    for left, right in zip(forward["pairs"], reverse["pairs"]):
        if left["verdict"] == VERDICT_IMPROVED and right["verdict"] != VERDICT_REGRESSED:
            return False
        if left["verdict"] == VERDICT_REGRESSED and right["verdict"] != VERDICT_IMPROVED:
            return False
        if left["verdict"] == VERDICT_TIED and right["verdict"] != VERDICT_TIED:
            return False
        if left["verdict"] == VERDICT_MISSING_BASELINE \
                and right["verdict"] != VERDICT_MISSING_CANDIDATE:
            return False
        if left["verdict"] == VERDICT_MISSING_CANDIDATE \
                and right["verdict"] != VERDICT_MISSING_BASELINE:
            return False
    return True


__all__ = ["COMPARE_SCHEMA", "MODEL_IDENTITY_FIELDS", "VERDICT_IMPROVED",
           "VERDICT_MISSING_BASELINE", "VERDICT_MISSING_CANDIDATE", "VERDICT_REGRESSED",
           "VERDICT_TIED", "VERDICTS", "compare_docs", "compare_docs_symmetric"]
