"""P1-B Ops 模型测评中心测试:权限、创建幂等、详情取消、对比、导出与盲评。

设计要点:
    1. 每个用例只创建必要的最少运行，结果用匿名事件直接持久化，不跑整套回放;
    2. 权限按职责点分离:查看 / 发起 / 处理异常 / 盲评分别验证 403 与放行;
    3. 导出只含白名单字段且 CSV 防公式注入;盲评提交前不泄露模型版本。

文件信息:
    文件名称          bot/test_eval_ops_views.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-29        shiliu153          P1-B Ops 测评中心权限/导出/盲评单测
"""

import csv
import io
import json
from datetime import timedelta
from urllib.parse import urlencode

from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User

from . import eval_ops_views, eval_runs, eval_snapshot
from .models import (BotEvalResult, BotEvalReview, BotEvalReviewPayload,
                     BotEvalRun, BotModelConfig)


def _grant(user, codename):
    """给员工账号挂一个评测权限点并清掉权限缓存。"""
    perm = Permission.objects.get(content_type__app_label="bot", codename=codename)
    user.user_permissions.add(perm)
    for attr in ("_perm_cache", "_user_perm_cache", "_group_perm_cache"):
        if hasattr(user, attr):
            delattr(user, attr)
    return user


def _staff(phone, *codenames):
    """建一个 ``is_staff`` 账号并按需授权。"""
    user = User.objects.create_user(phone=phone, is_staff=True)
    for codename in codenames:
        _grant(user, codename)
    return user


def _result_event(*, case_key="local:T01", case_id="T01", variant="base", repeat_index=1,
                  turn_index=1, checks=None, failure=None, prompt="今天到 5 月 20 日还差几天",
                  bubbles=(), group="date-diff", split="core", record_extra=None):
    """构造一条匿名结果事件(可带盲评用题面与气泡)。"""
    checks = checks if checks is not None else [{"id": "delivered", "status": "pass"}]
    record = {
        "turn": turn_index, "checks": checks, "failure": failure,
        "path": {"scripted_generation": True}, "elapsed_ms": 12,
        "model_requests": 2, "tool_requests": 0, "tool_executions": 0,
        "prompt_tokens": 10, "completion_tokens": 5, "degraded": False,
        "bubbles": list(bubbles), "failure_code": "",
    }
    if record_extra:
        record.update(record_extra)
    return {
        "type": "result", "unit_key": f"{case_key}:{variant}:{repeat_index}",
        "case_key": case_key, "case_id": case_id, "suite": case_key.split(":")[0],
        "group": group, "split": split, "variant": variant,
        "repeat_index": repeat_index, "turn_index": turn_index,
        "record": record, "prompt": prompt,
    }


def _make_run(**kwargs):
    """建一条脚本模式运行(默认 T01 单轮)。"""
    kwargs.setdefault("case_ids", ["T01"])
    run, _created = eval_runs.create_run(model_mode="scripted", **kwargs)
    return run


class _OpsCase(TestCase):
    """Ops 用例公共底座:清缓存，准备权限账号。"""

    def setUp(self):
        cache.clear()
        self.viewer = _staff("13900006001", "view_eval")
        self.runner = _staff("13900006002", "view_eval", "run_eval")
        self.handler = _staff("13900006003", "view_eval", "handle_eval")
        self.reviewer = _staff("13900006004", "view_eval", "review_eval")
        self.reviewer2 = _staff("13900006005", "view_eval", "review_eval")
        self.low = _staff("13900006006")
        self.mortal = User.objects.create_user(phone="13900006007")


class EvalOpsPermissionTests(_OpsCase):
    """五个评测权限点存在且各动作按职责点判权。"""

    def test_permission_rows_exist(self):
        codenames = {"view_eval", "run_eval", "handle_eval", "review_eval", "route_eval"}
        found = set(Permission.objects.filter(content_type__app_label="bot",
                                              codename__in=codenames)
                    .values_list("codename", flat=True))
        self.assertEqual(found, codenames)

    def test_view_pages_require_view_permission(self):
        url = reverse("ops:bot_evaluations")
        self.client.force_login(self.low)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.mortal)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.logout()
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/ops/login/", resp.url)
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_create_requires_run_permission(self):
        self.client.force_login(self.viewer)
        resp = self.client.post(reverse("ops:bot_eval_create"), {
            "scenario": "core", "mode": "scripted", "request_token": "tok-perm"})
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(BotEvalRun.objects.count(), 0)
        self.client.force_login(self.runner)
        resp = self.client.post(reverse("ops:bot_eval_create"), {
            "scenario": "core", "mode": "scripted", "request_token": "tok-perm-ok"})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(BotEvalRun.objects.count(), 1)

    def test_cancel_requires_handle_permission(self):
        run = _make_run()
        url = reverse("ops:bot_eval_cancel", args=[run.pk])
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.post(url).status_code, 403)
        run.refresh_from_db()
        self.assertEqual(run.status, BotEvalRun.Status.QUEUED)
        self.client.force_login(self.handler)
        resp = self.client.post(url)
        self.assertEqual(resp.status_code, 302)
        run.refresh_from_db()
        self.assertEqual(run.status, BotEvalRun.Status.CANCELLED)
        self.assertEqual(self.client.get(url).status_code, 405)

    def test_review_pages_require_review_permission(self):
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.get(reverse("ops:bot_eval_reviews")).status_code, 403)
        self.assertEqual(self.client.post(reverse("ops:bot_eval_review_item"), {}).status_code,
                         403)

    def test_export_requires_view_permission(self):
        run = _make_run()
        only_run = _staff("13900006008", "run_eval")
        self.client.force_login(only_run)
        self.assertEqual(self.client.get(reverse("ops:bot_eval_export", args=[run.pk]))
                         .status_code, 403)
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.get(reverse("ops:bot_eval_export", args=[run.pk]))
                         .status_code, 200)

    def test_revoked_permission_is_denied_immediately(self):
        self.client.force_login(self.viewer)
        url = reverse("ops:bot_evaluations")
        self.assertEqual(self.client.get(url).status_code, 200)
        perm = Permission.objects.get(content_type__app_label="bot", codename="view_eval")
        self.viewer.user_permissions.remove(perm)
        for attr in ("_perm_cache", "_user_perm_cache", "_group_perm_cache"):
            if hasattr(self.viewer, attr):
                delattr(self.viewer, attr)
        self.assertEqual(self.client.get(url).status_code, 403)


class EvalOpsCreateFlowTests(_OpsCase):
    """新建任务:默认脚本、确认真实模式、预算换算、重复点击幂等。"""

    def test_create_scripted_and_idempotent_click(self):
        self.client.force_login(self.runner)
        data = {"scenario": "core", "mode": "scripted", "repeat": "1",
                "request_token": "same-token-001"}
        resp = self.client.post(reverse("ops:bot_eval_create"), data)
        self.assertEqual(resp.status_code, 302)
        run = BotEvalRun.objects.get()
        self.assertEqual(resp.url, reverse("ops:bot_eval_detail", args=[run.pk]))
        self.assertEqual(run.created_by, self.runner)
        self.assertEqual(run.mode, BotEvalRun.Mode.SCRIPTED)
        self.assertEqual(run.planned_cases, 8)
        self.assertEqual(run.planned_turns, 9)
        self.assertEqual(run.status, BotEvalRun.Status.QUEUED)
        resp2 = self.client.post(reverse("ops:bot_eval_create"), data, follow=True)
        self.assertEqual(resp2.status_code, 200)
        self.assertEqual(BotEvalRun.objects.count(), 1)
        self.assertIn("复用同一幂等请求", resp2.content.decode())

    def test_create_validation_errors_render_400(self):
        self.client.force_login(self.runner)
        cases = (
            {"scenario": "nope", "mode": "scripted", "request_token": "t1"},
            {"scenario": "core", "mode": "scripted"},
            {"scenario": "core", "mode": "scripted", "request_token": "t2",
             "max_cost_yuan": "abc"},
        )
        for data in cases:
            resp = self.client.post(reverse("ops:bot_eval_create"), data)
            self.assertEqual(resp.status_code, 400, data)
        self.assertEqual(BotEvalRun.objects.count(), 0)

    def test_real_mode_requires_explicit_confirmation(self):
        config = BotModelConfig.objects.create(
            chat_base_url="https://replay.invalid/v1", chat_model="m-real",
            enabled=True, tools_verified=True)
        self.client.force_login(self.runner)
        base = {"scenario": "core", "mode": "real", "request_token": "real-token",
                "config_id": str(config.pk)}
        resp = self.client.post(reverse("ops:bot_eval_create"), base)
        self.assertEqual(resp.status_code, 400)
        self.assertIn("请勾选确认", resp.content.decode())
        self.assertEqual(BotEvalRun.objects.count(), 0)
        ok = dict(base, confirm_real_model="1")
        resp = self.client.post(reverse("ops:bot_eval_create"), ok)
        self.assertEqual(resp.status_code, 302)
        run = BotEvalRun.objects.get()
        self.assertEqual(run.mode, BotEvalRun.Mode.REAL)
        self.assertEqual(run.model_config_id, config.pk)
        self.assertEqual(run.snapshot["model"]["config_id"], config.pk)
        self.assertEqual(run.snapshot["model"]["name"], "m-real")

    def test_real_mode_rejects_disabled_config(self):
        config = BotModelConfig.objects.create(
            chat_base_url="https://replay.invalid/v1", chat_model="m-off",
            enabled=False, tools_verified=True)
        self.client.force_login(self.runner)
        resp = self.client.post(reverse("ops:bot_eval_create"), {
            "scenario": "core", "mode": "real", "config_id": str(config.pk),
            "confirm_real_model": "1", "request_token": "real-off"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("已停用", resp.content.decode())
        self.assertEqual(BotEvalRun.objects.count(), 0)

    def test_budget_fields_and_money_conversion(self):
        self.client.force_login(self.runner)
        resp = self.client.post(reverse("ops:bot_eval_create"), {
            "scenario": "core", "mode": "scripted", "repeat": "2",
            "max_requests": "12", "max_tokens": "345", "max_seconds": "67",
            "max_cost_yuan": "1.50", "request_token": "budget-token"})
        self.assertEqual(resp.status_code, 302)
        run = BotEvalRun.objects.get()
        self.assertEqual(run.repeat, 2)
        self.assertEqual(run.planned_cases, 16)
        self.assertEqual(run.planned_turns, 18)
        self.assertEqual(run.max_requests, 12)
        self.assertEqual(run.max_tokens, 345)
        self.assertEqual(run.max_seconds, 67)
        self.assertEqual(run.max_cost_micros, 1_500_000)

    def test_home_shows_scenario_preview_and_no_run_before_submit(self):
        self.client.force_login(self.runner)
        resp = self.client.get(reverse("ops:bot_evaluations"))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        self.assertIn("核心 8 题", html)
        self.assertIn("默认脚本模式不出网", html)
        self.client.force_login(self.viewer)
        again = self.client.get(reverse("ops:bot_evaluations")).content.decode()
        self.assertIn("bot.run_eval", again)  # 无发起权限时提示权限点
        self.assertNotIn("默认脚本模式不出网", again)
        self.assertEqual(BotEvalRun.objects.count(), 0)


class EvalOpsDetailCancelTests(_OpsCase):
    """详情/取消:进度、剩余预算、失败筛选、刷新不重跑与取消状态机。"""

    def _prepared_run(self):
        """建一条含 T01 通过 / D01 判分失败的已完成运行。"""
        run = _make_run()
        claimed = eval_runs.claim_run(run.pk)
        eval_runs.persist_result(claimed, _result_event(
            case_key="local:T01", case_id="T01", checks=[{"id": "a", "status": "pass"}]))
        eval_runs.persist_result(claimed, _result_event(
            case_key="local:D01", case_id="D01", turn_index=1,
            checks=[{"id": "a", "status": "fail"}],
            failure={"check": "a", "reason": "assertion_failed"}))
        eval_runs.finalize_run(claimed.pk, done_event={
            "type": "done", "aborted": None, "pending_units": [], "summary": {},
            "meta": {}, "usage": {"requests": 4, "prompt_tokens": 20,
                                  "completion_tokens": 10, "tokens": 30,
                                  "cost_micros": None, "cost_known": False}})
        return run

    def test_detail_shows_progress_and_failures_filters(self):
        run = self._prepared_run()
        self.client.force_login(self.viewer)
        url = reverse("ops:bot_eval_detail", args=[run.pk])
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        self.assertIn("local:T01", html)
        self.assertIn("local:D01", html)
        self.assertIn("判分失败", html)
        self.assertIn("已完成 2 轮", html)
        resp = self.client.get(url, {"verdict": "fail"})
        html = resp.content.decode()
        self.assertIn("local:D01", html)
        self.assertNotIn("local:T01&lt;", html)
        self.assertNotIn("local:T01</code>", html)
        resp = self.client.get(url, {"kind": "judge_failure"})
        self.assertIn("local:D01", resp.content.decode())
        self.assertNotIn("location.reload", self.client.get(url).content.decode())

    def test_active_detail_auto_refreshes_without_reexecuting(self):
        run = _make_run()
        self.client.force_login(self.viewer)
        resp = self.client.get(reverse("ops:bot_eval_detail", args=[run.pk]))
        html = resp.content.decode()
        self.assertIn("location.reload", html)
        run.refresh_from_db()
        self.assertEqual(run.status, BotEvalRun.Status.QUEUED)
        self.assertEqual(run.completed_turns, 0)

    def test_detail_hides_blind_review_payload(self):
        run = self._prepared_run()
        eval_runs.persist_result(run, _result_event(
            prompt="秘密合成题面", bubbles=["秘密气泡内容"]))
        self.client.force_login(self.viewer)
        html = self.client.get(reverse("ops:bot_eval_detail", args=[run.pk])).content.decode()
        self.assertNotIn("秘密合成题面", html)
        self.assertNotIn("秘密气泡内容", html)

    def test_cancel_running_sets_cancelling_and_cache_flag(self):
        run = _make_run()
        eval_runs.claim_run(run.pk)
        self.client.force_login(self.handler)
        with self.assertLogs("bot.eval_ops_views", level="INFO") as captured:
            resp = self.client.post(reverse("ops:bot_eval_cancel", args=[run.pk]))
        self.assertEqual(resp.status_code, 302)
        run.refresh_from_db()
        self.assertEqual(run.status, BotEvalRun.Status.CANCELLING)
        self.assertTrue(cache.get(eval_runs.cancel_key(run.pk)))
        self.assertIn("action=cancel", "\n".join(captured.output))


class EvalOpsCompareExportTests(_OpsCase):
    """版本对比与匿名导出:改善/退步计数、不可归因、白名单与 CSV 防注入。"""

    def _run_with_result(self, *, checks, failure=None, mutate=None):
        """建一条含单轮结果并可改快照的已完成运行。"""
        run = _make_run()
        claimed = eval_runs.claim_run(run.pk)
        eval_runs.persist_result(claimed, _result_event(checks=checks, failure=failure))
        if mutate is not None:
            snapshot = dict(claimed.snapshot or {})
            mutate(snapshot)
            claimed.snapshot = snapshot
            claimed.snapshot_digest = eval_snapshot.compute_digest(snapshot)
            claimed.save(update_fields=["snapshot", "snapshot_digest"])
        eval_runs.finalize_run(claimed.pk, done_event={
            "type": "done", "aborted": None, "pending_units": [], "summary": {},
            "meta": {}, "usage": {}})
        return run

    def test_compare_shows_improved_and_attributable(self):
        base = self._run_with_result(checks=[{"id": "a", "status": "fail"}],
                                     failure={"check": "a", "reason": "assertion_failed"})
        cand = self._run_with_result(checks=[{"id": "a", "status": "pass"}])
        self.client.force_login(self.viewer)
        resp = self.client.get(reverse("ops:bot_eval_compare"),
                               {"baseline": base.pk, "candidate": cand.pk})
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        self.assertIn("仅模型身份不同，可归因", html)
        self.assertIn("存在改善且无退步", html)
        diff = resp.context["diff"]
        self.assertEqual(diff["summary"]["improved"], 1)
        self.assertEqual(diff["summary"]["regressed"], 0)
        self.assertEqual(resp.context["pairs"][0]["verdict"], "improved")

    def test_compare_flags_non_attributable_when_other_factor_changes(self):
        base = self._run_with_result(checks=[{"id": "a", "status": "fail"}],
                                     failure={"check": "a", "reason": "assertion_failed"})
        cand = self._run_with_result(
            checks=[{"id": "a", "status": "pass"}],
            mutate=lambda snapshot: snapshot.update({"prompt_sha256": "0" * 64}))
        self.client.force_login(self.viewer)
        resp = self.client.get(reverse("ops:bot_eval_compare"),
                               {"baseline": base.pk, "candidate": cand.pk})
        html = resp.content.decode()
        self.assertIn("不可归因", html)
        self.assertIn("prompt_sha256", html)
        self.assertFalse(resp.context["diff"]["attribution"]["attributable"])
        self.assertFalse(resp.context["diff"]["switch_recommendable"])

    def test_compare_validates_selection(self):
        run = self._run_with_result(checks=[{"id": "a", "status": "pass"}])
        self.client.force_login(self.viewer)
        resp = self.client.get(reverse("ops:bot_eval_compare"))
        self.assertEqual(resp.status_code, 200)
        self.assertIsNone(resp.context["diff"])
        resp = self.client.get(reverse("ops:bot_eval_compare"),
                               {"baseline": run.pk, "candidate": run.pk})
        self.assertEqual(resp.status_code, 400)
        resp = self.client.get(reverse("ops:bot_eval_compare"),
                               {"baseline": run.pk, "candidate": 999999})
        self.assertEqual(resp.status_code, 400)

    def test_export_json_is_allowlisted_and_excludes_payloads(self):
        run = _make_run()
        claimed = eval_runs.claim_run(run.pk)
        eval_runs.persist_result(claimed, _result_event(
            prompt="敏感合成题面不应导出", bubbles=["气泡不应导出"]))
        eval_runs.finalize_run(claimed.pk, done_event={
            "type": "done", "aborted": None, "pending_units": [], "summary": {},
            "meta": {}, "usage": {}})
        self.client.force_login(self.viewer)
        with self.assertLogs("bot.eval_ops_views", level="INFO") as captured:
            resp = self.client.get(reverse("ops:bot_eval_export", args=[run.pk]),
                                   {"format": "json"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Content-Type"], "application/json; charset=utf-8")
        self.assertIn("attachment;", resp["Content-Disposition"])
        payload = json.loads(resp.content.decode())
        self.assertEqual(payload["schema"], "bot_eval_export/v1")
        result = payload["results"][0]
        self.assertEqual(set(result), set(eval_ops_views.EXPORT_COLUMNS))
        self.assertNotIn("bubbles", result)
        self.assertNotIn("prompt", result)
        blob = resp.content.decode()
        self.assertNotIn("敏感合成题面不应导出", blob)
        self.assertNotIn("气泡不应导出", blob)
        self.assertIn("action=export", "\n".join(captured.output))

    def test_export_csv_neutralizes_formula_injection(self):
        run = _make_run()
        claimed = eval_runs.claim_run(run.pk)
        eval_runs.persist_result(claimed, _result_event())
        BotEvalResult.objects.filter(run=run).update(group="=cmd|' /c calc'!A0")
        self.client.force_login(self.viewer)
        resp = self.client.get(reverse("ops:bot_eval_export", args=[run.pk]),
                               {"format": "csv"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Content-Type"], "text/csv; charset=utf-8")
        rows = list(csv.reader(io.StringIO(resp.content.decode())))
        self.assertEqual(tuple(rows[0]), eval_ops_views.EXPORT_COLUMNS)
        group_index = rows[0].index("group")
        self.assertTrue(rows[1][group_index].startswith("'="))


class EvalReviewsFlowTests(_OpsCase):
    """人工盲评:匿名两侧、先锁定后揭示、同人同配对只计一次与过期清理。"""

    def _pair_runs(self, *, bubbles_a=("甲模型的气泡",), bubbles_b=("乙模型的气泡",),
                   prompt="今天到 5 月 20 日还差几天"):
        """建两条模型名不同的运行并写入盲评载荷。"""
        runs = []
        for name, version, config_id, bubbles in (
                ("alpha", "v-alpha", 101, bubbles_a),
                ("beta", "v-beta", 102, bubbles_b)):
            run = _make_run()
            claimed = eval_runs.claim_run(run.pk)
            eval_runs.persist_result(claimed, _result_event(
                prompt=prompt, bubbles=list(bubbles)))
            snapshot = dict(claimed.snapshot or {})
            snapshot["model"] = {**(snapshot.get("model") or {}), "mode": "real",
                                 "name": name, "version": version,
                                 "config_id": config_id}
            claimed.snapshot = snapshot
            claimed.snapshot_digest = eval_snapshot.compute_digest(snapshot)
            claimed.save(update_fields=["snapshot", "snapshot_digest"])
            eval_runs.finalize_run(claimed.pk, done_event={
                "type": "done", "aborted": None, "pending_units": [], "summary": {},
                "meta": {}, "usage": {}})
            runs.append(run)
        return runs[0], runs[1]

    def _item_url(self, run_a, run_b, **extra):
        """拼盲评单条页面的 GET 地址。"""
        query = {"run_a": run_a.pk, "run_b": run_b.pk, "case_key": "local:T01",
                 "variant": "base", "repeat_index": 1, "turn_index": 1}
        query.update(extra)
        return reverse("ops:bot_eval_review_item") + "?" + urlencode(query)

    def test_reviews_page_lists_pairs_and_item_hides_versions(self):
        run_a, run_b = self._pair_runs()
        self.client.force_login(self.reviewer)
        resp = self.client.get(reverse("ops:bot_eval_reviews"),
                               {"baseline": run_a.pk, "candidate": run_b.pk})
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        self.assertIn("local:T01", html)
        self.assertIn("未评", html)
        resp = self.client.get(self._item_url(run_a, run_b))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        self.assertIn("今天到 5 月 20 日还差几天", html)
        self.assertIn("甲模型的气泡", html)
        self.assertIn("乙模型的气泡", html)
        for secret in ("alpha", "beta", "v-alpha", "v-beta"):
            self.assertNotIn(secret, html)
        payload = BotEvalReviewPayload.objects.filter(run=run_a).first()
        delta = payload.expires_at - payload.created_at
        self.assertGreater(delta, timedelta(days=6, hours=23))
        self.assertLessEqual(delta, timedelta(days=7, minutes=1))

    def test_review_submit_locks_reveals_and_blocks_duplicate(self):
        run_a, run_b = self._pair_runs()
        base = {"run_a": run_a.pk, "run_b": run_b.pk, "case_key": "local:T01",
                "variant": "base", "repeat_index": 1, "turn_index": 1}
        scores = {"left_task_score": 2, "left_expression_score": 2,
                  "right_task_score": 1, "right_expression_score": 0,
                  "preference": "left", "reason": "accurate"}
        self.client.force_login(self.reviewer)
        resp = self.client.post(reverse("ops:bot_eval_review_item"), {**base, **scores})
        self.assertEqual(resp.status_code, 302)
        review = BotEvalReview.objects.get()
        self.assertEqual(review.reviewer, self.reviewer)
        self.assertIsNotNone(review.locked_at)
        self.assertEqual(review.preference, "left")
        if review.left_side == "a":
            self.assertIn("alpha", review.left_version)
            self.assertIn("beta", review.right_version)
        else:
            self.assertIn("beta", review.left_version)
            self.assertIn("alpha", review.right_version)
        self.assertIn(f"revealed={review.pk}", resp.url)
        reveal_html = self.client.get(resp.url).content.decode()
        self.assertIn("评分已锁定", reveal_html)
        self.assertIn("alpha", reveal_html)
        self.assertIn("beta", reveal_html)
        dup = self.client.post(reverse("ops:bot_eval_review_item"), {**base, **scores})
        self.assertEqual(dup.status_code, 400)
        self.assertIn("只计一次", dup.content.decode())
        self.assertEqual(BotEvalReview.objects.count(), 1)
        other = self.client.get(self._item_url(run_a, run_b)).content.decode()
        self.assertIn("已评审锁定", other)

        self.client.force_login(self.reviewer2)
        resp2 = self.client.post(reverse("ops:bot_eval_review_item"), {**base, **scores})
        self.assertEqual(resp2.status_code, 302)
        self.assertEqual(BotEvalReview.objects.count(), 2)

    def test_review_submission_validation(self):
        run_a, run_b = self._pair_runs()
        base = {"run_a": run_a.pk, "run_b": run_b.pk, "case_key": "local:T01",
                "variant": "base", "repeat_index": 1, "turn_index": 1}
        valid = {"left_task_score": 1, "left_expression_score": 1,
                 "right_task_score": 1, "right_expression_score": 1,
                 "preference": "tie", "reason": "other"}
        self.client.force_login(self.reviewer)
        for patch_data, needle in (
                ({"left_task_score": ""}, "请为左右两侧"),
                ({"left_task_score": 9}, "0–2"),
                ({"preference": "both"}, "偏好"),
                ({"reason": "bogus"}, "原因枚举")):
            resp = self.client.post(reverse("ops:bot_eval_review_item"),
                                    {**base, **valid, **patch_data})
            self.assertEqual(resp.status_code, 400, patch_data)
            self.assertIn(needle, resp.content.decode())
        self.assertEqual(BotEvalReview.objects.count(), 0)

    def test_expired_payloads_are_hidden_and_purged(self):
        run_a, run_b = self._pair_runs()
        BotEvalReviewPayload.objects.update(expires_at=timezone.now() - timedelta(minutes=1))
        self.client.force_login(self.reviewer)
        resp = self.client.get(self._item_url(run_a, run_b))
        self.assertEqual(resp.status_code, 404)
        self.assertIn("已过期", resp.content.decode())
        listing = self.client.get(reverse("ops:bot_eval_reviews"),
                                  {"baseline": run_a.pk, "candidate": run_b.pk})
        self.assertIn("没有两条运行都未过期的可评载荷", listing.content.decode())
        stats = eval_runs.scan_and_dispatch(now=timezone.now() + timedelta(days=8))
        self.assertGreaterEqual(stats["purged_payloads"], 2)
        self.assertEqual(BotEvalReviewPayload.objects.count(), 0)
