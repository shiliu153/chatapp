"""人工盲评服务:确定性左右分配、匿名气泡配对、评分校验与揭示版本。

设计要点:
    1. **盲评**:左侧来自基线还是候选由服务端按 ``(两条运行, 配对键, 评审人)`` 的哈希
       决定，页面与提交都只接受评分，不接收模型标识;提交锁定后才由服务端写上
       ``left_version`` / ``right_version``;
    2. **同一人同一配对只计一次**:由 ``BotEvalReview`` 唯一约束兜底，应用层先查后建;
    3. **载荷受限**:气泡与合成题面只存在 ``BotEvalReviewPayload``(独立权限、最长 7 天)，
       过期由扫描任务清理;不进入报告与导出。

关联文档:
    - P1 方案:agent-audit/2026-12-28-agent-p1-evaluation-ops-plan.md(§3.3、§4)

文件信息:
    文件名称          bot/eval_reviews.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-29        shiliu153          P1-B 人工盲评服务与载荷清理
"""

import hashlib
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import BotEvalReview, BotEvalReviewPayload, BotEvalRun

#: 盲评载荷最长保留天数
REVIEW_PAYLOAD_TTL_DAYS = 7
#: 合法的 0–2 分取值
SCORE_VALUES = (0, 1, 2)


def blind_left_side(run_a_id: int, run_b_id: int, *, case_key: str, variant: str,
                    repeat_index: int, turn_index: int, reviewer_id: int) -> str:
    """决定某个评审人看到的左侧来自基线(a)还是候选(b)。

    参数说明:
        run_a_id: 基线运行主键(左候选 A)。
        run_b_id: 候选运行主键(右候选 B)。
        case_key: 配对用例键(含题库前缀)。
        variant: 变体名。
        repeat_index: 重复序号。
        turn_index: 轮次序号。
        reviewer_id: 评审人账号主键。

    返回参数:
        ``"a"``(左侧展示基线)或 ``"b"``(左侧展示候选)。

    使用示例:
        ``left = blind_left_side(1, 2, case_key="local:T01", variant="base",
        repeat_index=1, turn_index=1, reviewer_id=7)``

    备注信息:
        同一配对同一评审人每次结果一致，刷新不会翻转;跨评审人随机，避免只看一侧。
    """
    raw = (f"{int(run_a_id)}|{int(run_b_id)}|{case_key}|{variant}|"
           f"{int(repeat_index)}|{int(turn_index)}|{int(reviewer_id)}")
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return "a" if int(digest[:8], 16) % 2 == 0 else "b"


def model_label(run: BotEvalRun) -> str:
    """把运行的模型快照渲染成可揭示的版本标签(不含密钥)。

    参数说明:
        run: ``BotEvalRun`` 实例。

    返回参数:
        例如 ``真实模型 gpt-x (配置 #3)`` 或 ``脚本模型 fake-model``。
    """
    model = (run.snapshot or {}).get("model") or {}
    name = str(model.get("name") or "unknown")
    if str(model.get("mode") or "") == BotEvalRun.Mode.SCRIPTED:
        return f"脚本模型 {name}"
    config_id = model.get("config_id")
    return f"{name} (配置 #{config_id if config_id is not None else '-'})"


def _pair_key(case_key: str, variant: str, repeat_index: int, turn_index: int) -> tuple:
    """配对键元组(题库前缀用例 / 变体 / 重复 / 轮次)。"""
    return (str(case_key), str(variant), int(repeat_index), int(turn_index))


def available_pairs(run_a: BotEvalRun, run_b: BotEvalRun, *, now=None) -> list[dict]:
    """列出两条运行都还有未过期盲评载荷的配对键(按稳定顺序)。

    参数说明:
        run_a: 基线运行。
        run_b: 候选运行。
        now: 可注入当前时间(默认 ``timezone.now()``)。

    返回参数:
        ``[{"case_key", "variant", "repeat_index", "turn_index"}, ...]``。
    """
    current = now or timezone.now()
    filter_args = {"expires_at__gt": current, "run__in": [run_a.pk, run_b.pk]}
    keys_a = {_pair_key(row["case_key"], row["variant"], row["repeat_index"],
                        row["turn_index"])
              for row in BotEvalReviewPayload.objects.filter(
                  **filter_args, run_id=run_a.pk).values(
                  "case_key", "variant", "repeat_index", "turn_index")}
    keys_b = {_pair_key(row["case_key"], row["variant"], row["repeat_index"],
                        row["turn_index"])
              for row in BotEvalReviewPayload.objects.filter(
                  **filter_args, run_id=run_b.pk).values(
                  "case_key", "variant", "repeat_index", "turn_index")}
    rows = []
    for key in sorted(keys_a & keys_b):
        rows.append({"case_key": key[0], "variant": key[1], "repeat_index": key[2],
                     "turn_index": key[3]})
    return rows


def pair_payloads(run_a: BotEvalRun, run_b: BotEvalRun, pair: dict, *, now=None) -> dict | None:
    """取一个配对在两边的未过期盲评载荷;任一缺失或过期返回 ``None``。

    参数说明:
        run_a: 基线运行。
        run_b: 候选运行。
        pair: ``{"case_key", "variant", "repeat_index", "turn_index"}``。
        now: 可注入当前时间。

    返回参数:
        ``{"a": {"prompt", "bubbles"}, "b": {...}}`` 或 ``None``。

    使用示例:
        ``payload = pair_payloads(run_a, run_b, pair)``
    """
    current = now or timezone.now()
    lookups = _pair_key(pair["case_key"], pair["variant"], pair["repeat_index"],
                        pair["turn_index"])
    payloads = {}
    for label, run in (("a", run_a), ("b", run_b)):
        row = (BotEvalReviewPayload.objects
               .filter(run_id=run.pk, expires_at__gt=current,
                       case_key=lookups[0], variant=lookups[1],
                       repeat_index=lookups[2], turn_index=lookups[3]).first())
        if row is None:
            return None
        payloads[label] = {"prompt": str(row.prompt or ""),
                           "bubbles": list(row.bubbles or [])}
    return payloads


def parse_submission(post) -> tuple[dict | None, str]:
    """校验盲评 POST 字段(左右两侧任务分 / 表达分各 0–2，偏好与原因枚举)。

    参数说明:
        post: Django 请求的 POST 字典。

    返回参数:
        ``(payload, error)``;成功时 ``payload`` 为四分数 + 偏好 + 原因，失败时
        ``payload`` 为 ``None`` 且 ``error`` 为中文提示。

    使用示例:
        ``data, error = parse_submission(request.POST)``
    """
    fields = ("left_task_score", "left_expression_score", "right_task_score",
              "right_expression_score")
    values = {}
    for field in fields:
        raw = str(post.get(field, "")).strip()
        if raw == "":
            return None, "请为左右两侧分别打任务分与表达分"
        try:
            number = int(raw)
        except ValueError:
            return None, "评分必须是 0、1、2 之一"
        if number not in SCORE_VALUES:
            return None, "评分必须在 0–2 之间"
        values[field] = number
    preference = str(post.get("preference", "")).strip()
    if preference not in dict(BotEvalReview.Preference.choices):
        return None, "请选择偏好:左侧更好、右侧更好或持平"
    reason = str(post.get("reason", "")).strip()
    if reason not in dict(BotEvalReview.Reason.choices):
        return None, "请选择偏好原因枚举"
    values["preference"] = preference
    values["reason"] = reason
    return values, ""


def submit_review(*, run_a: BotEvalRun, run_b: BotEvalRun, pair: dict, reviewer,
                  data: dict) -> tuple:
    """锁定并保存一条盲评记录，随后揭示两侧模型版本。

    参数说明:
        run_a: 基线运行。
        run_b: 候选运行。
        pair: 配对键字典。
        reviewer: 评审人账号(必须带主键)。
        data: 已经 ``parse_submission`` 校验的字段。

    返回参数:
        ``(review, error)``;同一人同一配对已评过时返回 ``(None, 提示)``。

    使用示例:
        ``review, error = submit_review(run_a=a, run_b=b, pair=pair, reviewer=user,
        data=data)``
    """
    if reviewer is None or getattr(reviewer, "pk", None) is None:
        return None, "缺少评审人身份"
    key = _pair_key(pair["case_key"], pair["variant"], pair["repeat_index"],
                    pair["turn_index"])
    existing = BotEvalReview.objects.filter(
        run_a_id=run_a.pk, run_b_id=run_b.pk, case_key=key[0], variant=key[1],
        repeat_index=key[2], turn_index=key[3], reviewer_id=reviewer.pk).first()
    if existing is not None:
        return None, "该配对已评审过，同一人同一配对只计一次"
    left_side = blind_left_side(run_a.pk, run_b.pk, case_key=key[0], variant=key[1],
                                repeat_index=key[2], turn_index=key[3],
                                reviewer_id=reviewer.pk)
    label_a, label_b = model_label(run_a), model_label(run_b)
    left_version, right_version = ((label_a, label_b) if left_side == "a"
                                   else (label_b, label_a))
    now = timezone.now()
    try:
        with transaction.atomic():
            review = BotEvalReview.objects.create(
                run_a=run_a, run_b=run_b, case_key=key[0], variant=key[1],
                repeat_index=key[2], turn_index=key[3], reviewer=reviewer,
                left_side=left_side,
                left_task_score=int(data["left_task_score"]),
                left_expression_score=int(data["left_expression_score"]),
                right_task_score=int(data["right_task_score"]),
                right_expression_score=int(data["right_expression_score"]),
                preference=data["preference"], reason=data["reason"],
                left_version=left_version[:120], right_version=right_version[:120],
                locked_at=now)
    except IntegrityError:
        return None, "该配对已评审过，同一人同一配对只计一次"
    return review, ""


def reveal_review(review: BotEvalReview) -> dict:
    """把已锁定的评审整理成揭示视图数据(左右分数与版本)。

    参数说明:
        review: 已锁定的 ``BotEvalReview``。

    返回参数:
        ``{"left_version", "right_version", "left_scores", "right_scores",
        "preference", "reason"}``。
    """
    return {
        "left_version": review.left_version,
        "right_version": review.right_version,
        "left_scores": (review.left_task_score, review.left_expression_score),
        "right_scores": (review.right_task_score, review.right_expression_score),
        "preference": review.get_preference_display(),
        "reason": review.get_reason_display(),
    }


def purge_expired_payloads(now=None) -> int:
    """删除已过期的盲评载荷(合成题面与脱敏气泡)，返回删除条数。

    参数说明:
        now: 可注入当前时间。

    返回参数:
        删除的载荷条数。
    """
    current = now or timezone.now()
    rows = BotEvalReviewPayload.objects.filter(expires_at__lte=current)
    count = rows.count()
    rows.delete()
    return count


def expiry_for_now(now=None):
    """计算一条新盲评载荷的过期时间(当前时间 + 7 天)。

    参数说明:
        now: 可注入当前时间。

    返回参数:
        带时区的过期时间。
    """
    return (now or timezone.now()) + timedelta(days=REVIEW_PAYLOAD_TTL_DAYS)


__all__ = ["REVIEW_PAYLOAD_TTL_DAYS", "available_pairs", "blind_left_side",
           "expiry_for_now", "model_label", "pair_payloads", "parse_submission",
           "purge_expired_payloads", "reveal_review", "submit_review"]
