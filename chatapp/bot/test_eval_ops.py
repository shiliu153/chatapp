"""P1-A 评测执行器测试:快照、显式配置、配对差异、隔离执行、预算与取消。

设计要点:
    1. 一律使用脚本模式 / 假模型 / 内存 Qdrant / 模拟发送器，不出网也不碰真实对话数据;
    2. 临时夹具事务回滚后业务表计数不变，默认模型配置与在线探针缓存不变;
    3. 父进程用假进程模拟隔离子进程的匿名事件流，验证持久化与失败收尾。

文件信息:
    文件名称          bot/test_eval_ops.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-29        shiliu153          P1-A 评测运行快照/配对差异/预算取消/隔离持久化单测
"""

import io
import json
from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from . import crypto, eval_compare, eval_runs, eval_snapshot, eval_tasks, evaluation
from . import services
from .agent import replay
from .agent.fakes import ScriptedChatModel
from .models import (BotBinding, BotEvalResult, BotEvalRun, BotModelConfig,
                     BotTurn, KnowledgeArticle)


class _EvalCase(TestCase):
    """评测用例公共底座:每个用例前清缓存(探针 / 开关 / 取消标记都在 Redis)。"""

    def setUp(self):
        cache.clear()


class EvalSnapshotTests(_EvalCase):
    """运行快照覆盖固定输入、只含摘要数值，且摘要稳定。"""

    def test_snapshot_contains_required_fixed_inputs(self):
        snapshot = eval_snapshot.build_snapshot(model_mode="scripted", repeat=2)
        self.assertEqual(snapshot["schema"], replay.REPLAY_SCHEMA)
        self.assertEqual(snapshot["snapshot_schema"], eval_snapshot.SNAPSHOT_SCHEMA)
        self.assertEqual(snapshot["grading_version"], eval_snapshot.GRADING_VERSION)
        self.assertEqual(snapshot["repeat"], 2)
        self.assertEqual(snapshot["model"]["mode"], "scripted")
        self.assertEqual(len(snapshot["snapshot_digest"]), 64)
        self.assertEqual(len(snapshot["prompt_sha"]), 16)
        self.assertEqual(len(snapshot["prompt_sha256"]), 64)
        self.assertEqual(snapshot["persona"], {"slug": replay.PERSONA_SLUG,
                                               "version": replay.PERSONA_VERSION})
        self.assertIn("tool_registry_revision", snapshot)
        self.assertIn("corpus_sha", snapshot["knowledge_release"])
        self.assertEqual(len(snapshot["knowledge_release"]["corpus_sha"]), 64)
        files = {item["name"] for item in snapshot["catalog"]["files"]}
        self.assertIn("bot/data/eval/manifest.json", files)
        self.assertIn("bot/data/eval/replay_local.json", files)
        self.assertIn("bot/data/eval/knowledge.json", files)
        self.assertIn("bot/data/eval/persona_dialogue.json", files)
        self.assertGreaterEqual(len(files), 7)

    def test_snapshot_digest_stable_and_ignores_knowledge_version_key(self):
        first = eval_snapshot.build_snapshot(model_mode="scripted")
        second = eval_snapshot.build_snapshot(
            model_mode="scripted",
            knowledge_release={"version_key": "a" * 64})
        self.assertEqual(eval_snapshot.compute_digest(first),
                         eval_snapshot.compute_digest(second))
        changed = deepcopy(second)
        changed["switches"]["BOT_MEMORY_ENABLED"] = False
        self.assertNotEqual(eval_snapshot.compute_digest(first),
                            eval_snapshot.compute_digest(changed))

    def test_model_snapshot_records_config_version_without_secret(self):
        with override_settings(BOT_SECRET_KEY="unit-test-snapshot-secret-0123456789abcd"):
            cipher = crypto.encrypt_secret("sk-secret-should-not-leak")
        config = BotModelConfig.objects.create(
            chat_base_url="https://replay.invalid/v1", chat_model="model-a",
            chat_api_key_cipher=cipher, temperature=0.3, max_output_tokens=512,
            tools_verified=True)
        snapshot = eval_snapshot.build_snapshot(model_mode="real", config=config)
        blob = json.dumps(snapshot, ensure_ascii=False)
        self.assertEqual(snapshot["model"]["mode"], "real")
        self.assertEqual(snapshot["model"]["config_id"], config.pk)
        self.assertEqual(snapshot["model"]["temperature"], 0.3)
        self.assertEqual(snapshot["model"]["max_output_tokens"], 512)
        self.assertTrue(snapshot["model"]["tools_verified"])
        self.assertIn(str(config.pk), snapshot["model"]["version"])
        self.assertNotIn("sk-secret-should-not-leak", blob)
        self.assertNotIn(cipher, blob)

    def test_model_snapshot_treats_raw_sql_naive_utc_datetime_as_utc(self):
        """隔离子进程裸 SQL 读回的 naive UTC 与 ORM aware 值生成同一快照。"""
        config = BotModelConfig.objects.create(
            chat_base_url="https://replay.invalid/v1", chat_model="model-raw",
            temperature=0.3, max_output_tokens=512, tools_verified=True)
        aware = eval_snapshot.model_snapshot("real", config)
        raw_config = {
            "pk": config.pk, "chat_model": config.chat_model,
            "temperature": config.temperature, "max_output_tokens": config.max_output_tokens,
            "tools_verified": config.tools_verified, "enabled": config.enabled,
            "updated_at": config.updated_at.replace(tzinfo=None),
        }
        raw = eval_snapshot.model_snapshot("real", raw_config)
        self.assertEqual(raw, aware)
        self.assertTrue(raw["updated_at"].endswith("+00:00"))

    def test_diff_fields_reports_changed_paths(self):
        left = eval_snapshot.build_snapshot(model_mode="scripted")
        right = deepcopy(left)
        right["model"]["temperature"] = 0.99
        right["prompt_sha256"] = "0" * 64
        changed = eval_snapshot.diff_fields(left, right)
        self.assertIn("model.temperature", changed)
        self.assertIn("prompt_sha256", changed)
        self.assertEqual(eval_snapshot.diff_fields(left, left), [])


def _compare_meta(model_name="m1", config_id=1, **overrides):
    """构造最小可比对的快照字典。"""
    meta = {
        "schema": replay.REPLAY_SCHEMA,
        "code_sha": "a" * 40,
        "prompt_sha": "p1",
        "grading_version": eval_snapshot.GRADING_VERSION,
        "catalog": {"digest": "c1"},
        "model": {"mode": "real", "name": model_name, "config_id": config_id,
                  "version": f"config:{config_id}:t1", "updated_at": "t1",
                  "temperature": 0.7, "max_output_tokens": 800,
                  "tools_verified": True, "enabled": True},
        "knowledge_release": {"version_key": "k1"},
    }
    meta.update(overrides)
    return meta


def _compare_doc(meta, rows):
    """构造含逐轮记录的匿名回放文档。

    参数说明:
        meta: 抬头快照。
        rows: ``[(case_id, variant, run, turn, checks, group, split, suite)]``。
    """
    grouped: dict = {}
    for case_id, variant, run, turn, checks, group, split, suite in rows:
        key = (case_id, variant, run)
        bucket = grouped.setdefault(key, {
            "run": run, "case_id": case_id, "group": group, "split": split,
            "variant": variant, "suite": suite, "turns": [], "failures": [],
            "all_passed": True,
        })
        failure = None
        if any(item["status"] == "fail" for item in checks):
            failure = {"case_id": case_id, "turn": turn, "check": "x",
                       "reason": "assertion_failed"}
            bucket["all_passed"] = False
            bucket["failures"].append(failure)
        bucket["turns"].append({"turn": turn, "checks": checks, "failure": failure})
    return {"meta": meta, "cases": list(grouped.values()), "summary": {}}


class EvalCompareTests(_EvalCase):
    """两版配对差异:改善 / 退步 / 持平 / 缺证、左右对称与不可归因判定。"""

    def test_improved_regressed_tied_missing_and_denominators(self):
        left_meta = _compare_meta()
        right_meta = _compare_meta(model_name="m2", config_id=2)
        base = _compare_doc(left_meta, [
            ("T01", "base", 1, 1, [{"id": "a", "status": "fail"}], "g1", "core", "local"),
            ("D01", "base", 1, 1, [{"id": "a", "status": "pass"}], "g1", "core", "local"),
            ("D01", "base", 1, 2, [{"id": "a", "status": "pass"}], "g1", "core", "local"),
            ("K01", "base", 1, 1, [{"id": "a", "status": "pass"}], "g2", "core", "local"),
        ])
        cand = _compare_doc(right_meta, [
            ("T01", "base", 1, 1, [{"id": "a", "status": "pass"}], "g1", "core", "local"),
            ("D01", "base", 1, 1, [{"id": "a", "status": "fail"}], "g1", "core", "local"),
            ("D01", "base", 1, 2, [{"id": "a", "status": "pass"}], "g1", "core", "local"),
            ("K02", "base", 1, 1, [{"id": "a", "status": "pass"}], "g2", "core", "local"),
        ])
        diff = eval_compare.compare_docs(base, cand)
        summary = diff["summary"]
        self.assertEqual(summary["total"], 5)
        self.assertEqual(summary["matched"], 3)
        self.assertEqual(summary["improved"], 1)
        self.assertEqual(summary["regressed"], 1)
        self.assertEqual(summary["tied"], 1)
        self.assertEqual(summary["missing"], 2)
        self.assertEqual(summary["baseline_only"], 1)
        self.assertEqual(summary["candidate_only"], 1)
        verdicts = {(p["case_key"], p["turn_index"]): p["verdict"] for p in diff["pairs"]}
        self.assertEqual(verdicts[("local:T01", 1)], eval_compare.VERDICT_IMPROVED)
        self.assertEqual(verdicts[("local:D01", 1)], eval_compare.VERDICT_REGRESSED)
        self.assertEqual(verdicts[("local:D01", 2)], eval_compare.VERDICT_TIED)
        self.assertEqual(verdicts[("local:K01", 1)], eval_compare.VERDICT_MISSING_CANDIDATE)
        self.assertEqual(verdicts[("local:K02", 1)], eval_compare.VERDICT_MISSING_BASELINE)
        self.assertEqual(diff["by_group"]["g1"]["improved"], 1)
        self.assertEqual(diff["by_group"]["g1"]["regressed"], 1)
        self.assertEqual(diff["by_group"]["g1"]["tied"], 1)
        self.assertEqual(diff["by_group"]["g2"]["missing"], 2)
        self.assertTrue(diff["attribution"]["attributable"])
        self.assertFalse(diff["switch_recommendable"])  # 存在退步
        improved = next(p for p in diff["pairs"] if p["verdict"] == "improved")
        self.assertEqual(improved["check_diffs"]["improved"], ["a"])

    def test_swap_sides_pairing_symmetric(self):
        meta = _compare_meta()
        base = _compare_doc(meta, [
            ("T01", "base", 1, 1, [{"id": "a", "status": "fail"}], "g1", "core", "local"),
            ("K01", "base", 1, 1, [{"id": "a", "status": "pass"}], "g2", "core", "local"),
        ])
        cand = _compare_doc(_compare_meta(model_name="m2", config_id=2), [
            ("T01", "base", 1, 1, [{"id": "a", "status": "pass"}], "g1", "core", "local"),
            ("K01", "base", 1, 1, [{"id": "a", "status": "fail"}], "g2", "core", "local"),
            ("D01", "base", 1, 1, [{"id": "a", "status": "pass"}], "g3", "core", "local"),
        ])
        self.assertTrue(eval_compare.compare_docs_symmetric(base, cand))
        forward = eval_compare.compare_docs(base, cand)
        reverse = eval_compare.compare_docs(cand, base)
        self.assertEqual(forward["summary"]["improved"], reverse["summary"]["regressed"])
        self.assertEqual(forward["summary"]["regressed"], reverse["summary"]["improved"])
        self.assertEqual(forward["summary"]["missing"], reverse["summary"]["missing"])

    def test_extra_factor_change_not_attributable(self):
        base_meta = _compare_meta()
        rows = [("T01", "base", 1, 1, [{"id": "a", "status": "pass"}], "g", "core", "local")]
        base = _compare_doc(base_meta, rows)
        for override in ({"prompt_sha": "p2"}, {"code_sha": "b" * 40},
                         {"grading_version": "replay-grade/old"},
                         {"catalog": {"digest": "c2"}}):
            cand_meta = _compare_meta(model_name="m2", config_id=2, **override)
            diff = eval_compare.compare_docs(base, _compare_doc(cand_meta, rows))
            self.assertFalse(diff["attribution"]["attributable"], override)
            self.assertTrue(diff["attribution"]["changed_fields"])
            self.assertFalse(diff["switch_recommendable"])
        cand_meta = _compare_meta(model_name="m2", config_id=2)
        cand_meta["model"]["temperature"] = 0.1
        diff = eval_compare.compare_docs(base, _compare_doc(cand_meta, rows))
        self.assertFalse(diff["attribution"]["attributable"])
        self.assertIn("model.temperature", diff["attribution"]["changed_fields"])

    def test_improved_without_regressions_can_recommend_switch(self):
        rows_base = [("T01", "base", 1, 1, [{"id": "a", "status": "fail"}], "g", "core", "local")]
        rows_cand = [("T01", "base", 1, 1, [{"id": "a", "status": "pass"}], "g", "core", "local")]
        diff = eval_compare.compare_docs(
            _compare_doc(_compare_meta(), rows_base),
            _compare_doc(_compare_meta(model_name="m2", config_id=2), rows_cand))
        self.assertTrue(diff["attribution"]["attributable"])
        self.assertTrue(diff["switch_recommendable"])


class ReplayConfigSelectionTests(_EvalCase):
    """显式选配置、全链路传递、默认模型不变与中途配置变化停止。"""

    REAL_SECRET = "unit-test-eval-real-secret-0123456789abcdef"

    def _make_config(self, model_name, *, default=False, enabled=True):
        """在已覆盖密钥的环境里建一条真实模式模型配置。"""
        return BotModelConfig.objects.create(
            chat_base_url="https://replay.invalid/v1", chat_model=model_name,
            chat_api_key_cipher=crypto.encrypt_secret(f"sk-{model_name}"),
            enabled=enabled, is_default=default, tools_verified=True)

    def test_explicit_config_id_used_and_default_unchanged(self):
        built: list = []
        script = ScriptedChatModel(*replay._script_specs("T01", None))

        def _fake_chat(**kwargs):
            """替身:记下构造参数并返回脚本模型(不出网)。"""
            built.append(kwargs)
            return script

        with override_settings(BOT_SECRET_KEY=self.REAL_SECRET):
            default_config = self._make_config("model-default", default=True)
            chosen = self._make_config("model-chosen")
            counts_before = (BotBinding.objects.count(), BotTurn.objects.count(),
                             KnowledgeArticle.objects.count(),
                             BotModelConfig.objects.count())
            with patch("bot.agent.models.ChatOpenAI", new=_fake_chat):
                doc = evaluation.evaluate("replay:local", case_ids=["T01"],
                                          model_mode="real", config_id=chosen.pk)["data"]
            default_config.refresh_from_db()
            chosen.refresh_from_db()
            self.assertEqual(counts_before, (BotBinding.objects.count(), BotTurn.objects.count(),
                                             KnowledgeArticle.objects.count(),
                                             BotModelConfig.objects.count()))
            self.assertTrue(default_config.is_default)
            self.assertFalse(chosen.is_default)
            self.assertIsNone(cache.get(services.probe_ok_key(chosen.pk)))
            self.assertIsNone(cache.get(services.probe_ok_key(default_config.pk)))

        self.assertTrue(doc["summary"]["all_passed"], doc["summary"]["failures"])
        self.assertEqual(doc["meta"]["model"]["config_id"], chosen.pk)
        self.assertEqual(doc["meta"]["model"]["name"], "model-chosen")
        self.assertEqual([item["api_key"] for item in built], ["sk-model-chosen"] * 2)
        self.assertEqual([item["model"] for item in built], ["model-chosen"] * 2)

    def test_config_id_command_errors(self):
        with override_settings(BOT_SECRET_KEY=self.REAL_SECRET):
            disabled = self._make_config("model-off", enabled=False)
        with self.assertRaises(CommandError):
            call_command("bot_agent_replay", "--case", "T01", "--model", "scripted",
                         "--config-id", "1", stdout=io.StringIO())
        with self.assertRaises(CommandError):
            call_command("bot_agent_replay", "--case", "T01", "--model", "real",
                         "--config-id", "99999", stdout=io.StringIO())
        with self.assertRaises(CommandError):
            call_command("bot_agent_replay", "--case", "T01", "--model", "real",
                         "--config-id", str(disabled.pk), stdout=io.StringIO())

    def test_config_change_mid_run_stops_remaining_and_keeps_tested(self):
        built: list = []
        script = ScriptedChatModel(*replay._script_specs("D01", None))

        def _fake_chat(**kwargs):
            """替身:返回 D01 的脚本模型(不出网;用例顺序按题库排序 D01 在前)。"""
            built.append(kwargs)
            return script

        with override_settings(BOT_SECRET_KEY=self.REAL_SECRET):
            config = self._make_config("model-moving", default=True)
            changed = {"done": False}

            def _emit(event):
                """首条用例结束后在夹具事务外改模型温度，模拟配置中途变化。"""
                if event.get("type") == "unit_finished" and not changed["done"]:
                    changed["done"] = True
                    BotModelConfig.objects.filter(pk=config.pk).update(temperature=0.11)

            with patch("bot.agent.models.ChatOpenAI", new=_fake_chat):
                doc = replay.run_cases(case_ids=["T01", "D01"], model_mode="real",
                                       config_id=config.pk, emit=_emit)
        self.assertTrue(changed["done"])
        self.assertEqual(len(doc["cases"]), 1)
        self.assertEqual(doc["cases"][0]["case_id"], "D01")
        self.assertEqual(doc["summary"]["aborted"]["reason"], "input_changed")
        self.assertEqual(doc["summary"]["aborted"]["field"], "model.temperature")
        self.assertFalse(doc["summary"]["complete"])
        self.assertFalse(doc["summary"]["all_passed"])


class EvalRunServiceTests(_EvalCase):
    """评测任务创建、认领、守卫、取消、隔离执行、持久化与扫描恢复。"""

    def test_create_run_validation_and_idempotency(self):
        run, created = eval_runs.create_run(model_mode="scripted", case_ids=["D01"],
                                            repeat=1, request_key="same-key")
        self.assertTrue(created)
        self.assertEqual(run.status, BotEvalRun.Status.QUEUED)
        self.assertEqual(run.planned_cases, 1)
        self.assertEqual(run.planned_turns, 2)
        self.assertEqual(run.include_variants, True)
        self.assertEqual(len(run.snapshot["snapshot_digest"]), 64)
        again, created_again = eval_runs.create_run(model_mode="scripted", case_ids=["D01"],
                                                    repeat=1, request_key="same-key")
        self.assertFalse(created_again)
        self.assertEqual(again.pk, run.pk)
        with self.assertRaises(eval_runs.EvalRunError):
            eval_runs.create_run(model_mode="bogus")
        with self.assertRaises(eval_runs.EvalRunError):
            eval_runs.create_run(model_mode="scripted", repeat=0)
        with self.assertRaises(eval_runs.EvalRunError):
            eval_runs.create_run(model_mode="scripted", config_id=1)
        with self.assertRaises(eval_runs.EvalRunError):
            eval_runs.create_run(model_mode="real", config_id=99999)
        with self.assertRaises(eval_runs.EvalRunError):
            eval_runs.create_run(model_mode="scripted", case_ids=["T01"], inject="bad_citation")

    def test_create_run_rejects_disabled_config(self):
        config = BotModelConfig.objects.create(
            chat_base_url="https://replay.invalid/v1", chat_model="off",
            enabled=False, is_default=False)
        with self.assertRaises(eval_runs.EvalRunError) as caught:
            eval_runs.create_run(model_mode="real", config_id=config.pk, case_ids=["T01"])
        self.assertEqual(caught.exception.code, "model_disabled")

    def test_create_run_dispatches_after_commit_only_once(self):
        with patch("bot.eval_tasks.run_eval.delay") as delay:
            with self.captureOnCommitCallbacks(execute=True):
                run, created = eval_runs.create_run(model_mode="scripted",
                                                    case_ids=["T01"], request_key="dispatch-1")
            self.assertTrue(created)
            delay.assert_called_once_with(run.pk)
            with self.captureOnCommitCallbacks(execute=True):
                same, created_again = eval_runs.create_run(
                    model_mode="scripted", case_ids=["T01"], request_key="dispatch-1")
            self.assertFalse(created_again)
            self.assertEqual(same.pk, run.pk)
            self.assertEqual(delay.call_count, 1)

    def test_claim_run_and_single_active_guard(self):
        first, _ = eval_runs.create_run(model_mode="scripted", case_ids=["T01"])
        claimed = eval_runs.claim_run(first.pk)
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed.status, BotEvalRun.Status.RUNNING)
        self.assertIsNotNone(claimed.started_at)
        self.assertIsNotNone(claimed.heartbeat_at)
        self.assertIsNone(eval_runs.claim_run(first.pk))
        second, _ = eval_runs.create_run(model_mode="scripted", case_ids=["T01"])
        self.assertIsNone(eval_runs.claim_run(second.pk))
        second.refresh_from_db()
        self.assertEqual(second.status, BotEvalRun.Status.QUEUED)

    def test_claim_rejects_disabled_changed_or_deleted_config(self):
        with override_settings(BOT_SECRET_KEY="unit-test-claim-config-secret-0123456789abcd"):
            config = BotModelConfig.objects.create(
                chat_base_url="https://replay.invalid/v1", chat_model="m-claim",
                chat_api_key_cipher=crypto.encrypt_secret("sk-claim"),
                enabled=True, tools_verified=True)
            run, _ = eval_runs.create_run(model_mode="real", config_id=config.pk,
                                          case_ids=["T01"])
            config.enabled = False
            config.save()
            self.assertIsNone(eval_runs.claim_run(run.pk))
            run.refresh_from_db()
            self.assertEqual(run.status, BotEvalRun.Status.ERROR)
            self.assertEqual(run.failure_code, "config_disabled")

            config.enabled = True
            config.temperature = 0.2
            config.save()
            run2, _ = eval_runs.create_run(model_mode="real", config_id=config.pk,
                                           case_ids=["T01"])
            config.temperature = 0.9
            config.save()
            self.assertIsNone(eval_runs.claim_run(run2.pk))
            run2.refresh_from_db()
            self.assertEqual(run2.status, BotEvalRun.Status.ERROR)
            self.assertEqual(run2.failure_code, "input_changed")
            self.assertEqual(run2.failure_field, "model.temperature")

            run3, _ = eval_runs.create_run(model_mode="real", config_id=config.pk,
                                           case_ids=["T01"])
            config.delete()
            self.assertIsNone(eval_runs.claim_run(run3.pk))
            run3.refresh_from_db()
            self.assertEqual(run3.status, BotEvalRun.Status.ERROR)
            self.assertEqual(run3.failure_code, "config_unavailable")

    def test_live_guard_budgets_requests_tokens_time_cost(self):
        reply = SimpleNamespace(usage_metadata={"input_tokens": 5, "output_tokens": 3})
        run, _ = eval_runs.create_run(model_mode="scripted", case_ids=["T01"],
                                      max_requests=1, max_tokens=100000)
        guard = eval_runs.LiveGuard(run)
        guard.before_model_call()
        guard.after_model_call(reply)
        usage = guard.usage()
        self.assertEqual(usage["requests"], 1)
        self.assertEqual(usage["prompt_tokens"], 5)
        self.assertEqual(usage["completion_tokens"], 3)
        self.assertEqual(usage["tokens"], 8)
        self.assertFalse(usage["cost_known"])
        with self.assertRaises(replay.ReplayStop) as caught:
            guard.before_model_call()
        self.assertEqual(caught.exception.code, "budget_requests")

        token_run, _ = eval_runs.create_run(model_mode="scripted", case_ids=["T01"],
                                            max_tokens=100)
        with self.assertRaises(replay.ReplayStop) as caught:
            eval_runs.LiveGuard(token_run).before_model_call()
        self.assertEqual(caught.exception.code, "budget_tokens")

        time_run, _ = eval_runs.create_run(model_mode="scripted", case_ids=["T01"],
                                           max_seconds=10)
        time_guard = eval_runs.LiveGuard(time_run, clock=lambda: 1000.0)
        time_guard._clock = lambda: 1000.0 + time_guard.max_seconds + 1
        with self.assertRaises(replay.ReplayStop) as caught:
            time_guard.before_model_call()
        self.assertEqual(caught.exception.code, "budget_time")

        with override_settings(BOT_PRICE_INPUT_PER_1K=1, BOT_PRICE_OUTPUT_PER_1K=1):
            priced_run, _ = eval_runs.create_run(model_mode="scripted", case_ids=["T01"],
                                                 max_cost_micros=1)
            priced_guard = eval_runs.LiveGuard(priced_run)
            with self.assertRaises(replay.ReplayStop) as caught:
                priced_guard.before_model_call()
            self.assertEqual(caught.exception.code, "budget_cost")
        with override_settings(BOT_PRICE_INPUT_PER_1K=0, BOT_PRICE_OUTPUT_PER_1K=0):
            unpriced_run, _ = eval_runs.create_run(model_mode="scripted", case_ids=["T01"],
                                                   max_cost_micros=1)
            unpriced_guard = eval_runs.LiveGuard(unpriced_run)
            unpriced_guard.before_model_call()
            unpriced_guard.after_model_call(reply)
            self.assertFalse(unpriced_guard.usage()["cost_known"])
            self.assertIsNone(unpriced_guard.usage()["cost_micros"])

    def test_live_guard_missing_usage_marks_cost_unknown(self):
        run, _ = eval_runs.create_run(model_mode="scripted", case_ids=["T01"])
        guard = eval_runs.LiveGuard(run)
        guard.before_model_call()
        guard.after_model_call(SimpleNamespace(usage_metadata={}))
        self.assertEqual(guard.usage()["requests"], 1)
        self.assertEqual(guard.usage()["tokens"], 0)
        self.assertFalse(guard.usage()["cost_known"])
        guard.before_model_call()
        guard.after_model_error()
        self.assertEqual(guard.usage()["requests"], 2)
        self.assertEqual(guard.reserved_requests, 0)

    def test_execute_run_streams_events_and_rolls_back(self):
        before = (BotBinding.objects.count(), BotTurn.objects.count(),
                  KnowledgeArticle.objects.count(), BotModelConfig.objects.count())
        run, _ = eval_runs.create_run(model_mode="scripted", case_ids=["T01"])
        claimed = eval_runs.claim_run(run.pk)
        events: list = []
        result = eval_runs.execute_run(claimed, emit=events.append)
        kinds = [item["type"] for item in events]
        self.assertEqual(kinds[0], "unit_started")
        self.assertIn("result", kinds)
        self.assertEqual(kinds[-1], "unit_finished")
        self.assertTrue(result["document"]["summary"]["all_passed"])
        record = next(item for item in events if item["type"] == "result")["record"]
        self.assertTrue(record["path"]["scripted_generation"])
        self.assertFalse(record["path"]["real_generation"])
        self.assertFalse(record["path"]["controlled_response"])
        self.assertFalse(record["path"]["real_retrieval"])
        self.assertFalse(record["path"]["real_tool"])
        self.assertEqual(before, (BotBinding.objects.count(), BotTurn.objects.count(),
                                  KnowledgeArticle.objects.count(),
                                  BotModelConfig.objects.count()))
        self.assertEqual(BotEvalResult.objects.filter(run=run).count(), 0)

    def test_path_markers_for_controlled_and_no_model_branches(self):
        run, _ = eval_runs.create_run(model_mode="scripted", case_ids=["K02", "K03"])
        claimed = eval_runs.claim_run(run.pk)
        events: list = []
        result = eval_runs.execute_run(claimed, emit=events.append)
        by_case = {}
        for item in events:
            if item["type"] == "result":
                by_case.setdefault(item["case_id"], []).append(item["record"]["path"])
        self.assertTrue(result["document"]["summary"]["all_passed"])
        self.assertTrue(by_case["K02"][0]["no_model_branch"])
        self.assertFalse(by_case["K02"][0]["scripted_generation"])
        self.assertTrue(all(path["controlled_response"] for path in by_case["K03"]))
        self.assertTrue(all(not path["real_generation"] for path in by_case["K03"]))

    def test_persist_results_and_finalize_completed(self):
        run, _ = eval_runs.create_run(model_mode="scripted", case_ids=["T01"])
        claimed = eval_runs.claim_run(run.pk)
        events: list = []
        result = eval_runs.execute_run(claimed, emit=events.append)
        for item in events:
            eval_runs.persist_event(claimed, item)
        rows = list(BotEvalResult.objects.filter(run=run))
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row.verdict, BotEvalResult.Verdict.PASS)
        self.assertEqual(row.case_key, "local:T01")
        self.assertEqual(row.model_version, eval_runs.model_version_of(run.snapshot))
        self.assertTrue(row.assertions)
        self.assertTrue(row.path["scripted_generation"])
        finished = eval_runs.finalize_run(claimed.pk, done_event=result["done"])
        self.assertEqual(finished.status, BotEvalRun.Status.COMPLETED)
        self.assertEqual(finished.failure_code, "")
        self.assertEqual(finished.completed_turns, 1)
        self.assertEqual(finished.summary["total"], 1)
        self.assertEqual(finished.summary["passed"], 1)
        self.assertGreaterEqual(finished.used_requests, 2)
        self.assertEqual(finished.snapshot["knowledge_release"]["version_key"],
                         result["done"]["meta"]["knowledge_release"]["version_key"])
        blob = json.dumps({"summary": finished.summary,
                           "assertions": row.assertions, "path": row.path},
                          ensure_ascii=False)
        self.assertNotIn(replay.MEMORY_COFFEE_NO_SUGAR, blob)
        self.assertNotIn(replay.SCRIPTED_SECRET, blob)
        self.assertNotIn("bubbles", blob)

    def test_persist_result_verdicts_and_idempotency(self):
        run, _ = eval_runs.create_run(model_mode="scripted", case_ids=["T01"])
        base_event = {
            "type": "result", "unit_key": "local:T01:base:1", "case_key": "local:T01",
            "case_id": "T01", "suite": "local", "group": "g", "split": "core",
            "variant": "base", "repeat_index": 1, "turn_index": 1,
            "record": {"turn": 1, "checks": [{"id": "x", "status": "fail"}],
                       "failure": {"check": "x", "reason": "tool_result_mismatch"},
                       "path": {}, "elapsed_ms": 10, "model_requests": 1,
                       "prompt_tokens": 5, "completion_tokens": 3},
        }
        row = eval_runs.persist_result(run, base_event)
        self.assertEqual(row.verdict, BotEvalResult.Verdict.FAIL)
        self.assertEqual(row.failure_category, "tool_result_mismatch")
        self.assertEqual(row.failure_check, "x")
        self.assertEqual(row.total_tokens, 8)
        updated = dict(base_event)
        updated["record"] = {"turn": 1, "checks": [{"id": "x", "status": "未测"}],
                             "failure": {"check": "x", "reason": "missing_evidence"},
                             "path": {}, "elapsed_ms": 11, "model_requests": 1}
        row = eval_runs.persist_result(run, updated)
        self.assertEqual(BotEvalResult.objects.filter(run=run).count(), 1)
        self.assertEqual(row.verdict, BotEvalResult.Verdict.UNTESTED)
        self.assertEqual(row.failure_category, "untested")
        updated["record"] = {"turn": 1, "checks": [{"id": "x", "status": "pass"}],
                             "failure": None, "path": {"scripted_generation": True},
                             "elapsed_ms": 12, "model_requests": 1}
        row = eval_runs.persist_result(run, updated)
        self.assertEqual(row.verdict, BotEvalResult.Verdict.PASS)
        self.assertEqual(row.failure_category, "passed")

    def test_execute_run_budget_stops_mid_case(self):
        run, _ = eval_runs.create_run(model_mode="scripted", case_ids=["T01"],
                                      max_requests=1)
        claimed = eval_runs.claim_run(run.pk)
        events: list = []
        result = eval_runs.execute_run(claimed, emit=events.append)
        kinds = [item["type"] for item in events]
        self.assertEqual(kinds, ["unit_started", "unit_aborted"])
        self.assertNotIn("result", kinds)
        self.assertEqual(result["done"]["aborted"]["reason"], "budget_requests")
        self.assertEqual(result["document"]["cases"], [])
        self.assertFalse(result["document"]["summary"]["complete"])

    def test_cancel_run_marks_and_stops_before_next_call(self):
        queued, _ = eval_runs.create_run(model_mode="scripted", case_ids=["T01"])
        cancelled = eval_runs.cancel_run(queued.pk)
        self.assertEqual(cancelled.status, BotEvalRun.Status.CANCELLED)
        self.assertEqual(cancelled.failure_code, "cancelled")
        self.assertIsNotNone(cancelled.ended_at)

        running, _ = eval_runs.create_run(model_mode="scripted", case_ids=["T01"])
        claimed = eval_runs.claim_run(running.pk)
        request = eval_runs.cancel_run(claimed.pk)
        self.assertEqual(request.status, BotEvalRun.Status.CANCELLING)
        self.assertTrue(cache.get(eval_runs.cancel_key(claimed.pk)))
        events: list = []
        result = eval_runs.execute_run(claimed, emit=events.append)
        self.assertEqual(result["done"]["aborted"]["reason"], "cancelled")
        self.assertNotIn("result", [item["type"] for item in events])
        self.assertEqual(result["document"]["cases"], [])

    def test_resume_skips_completed_units_and_pending_settlement(self):
        run, _ = eval_runs.create_run(model_mode="scripted", case_ids=["D01"])
        claimed = eval_runs.claim_run(run.pk)
        version = eval_runs.model_version_of(run.snapshot)
        for turn in (1, 2):
            BotEvalResult.objects.create(
                run=run, model_version=version, case_key="local:D01",
                case_id="D01", suite="local", group="g", split="core",
                variant="base", repeat_index=1, turn_index=turn,
                verdict=BotEvalResult.Verdict.PASS)
        events: list = []
        result = eval_runs.execute_run(claimed, emit=events.append)
        self.assertEqual(events, [])
        self.assertEqual(result["document"]["cases"], [])
        self.assertIn("local:D01:base:1", result["document"]["summary"]["skipped_units"])
        self.assertIsNone(result["done"]["aborted"])
        self.assertIn("local:D01:base:1", result["done"]["skipped_units"])
        BotEvalRun.objects.filter(pk=claimed.pk).update(
            status=BotEvalRun.Status.COMPLETED, ended_at=timezone.now())

        partial_run, _ = eval_runs.create_run(model_mode="scripted", case_ids=["D01"])
        partial_claimed = eval_runs.claim_run(partial_run.pk)
        BotEvalResult.objects.create(
            run=partial_run, model_version=eval_runs.model_version_of(partial_run.snapshot),
            case_key="local:D01", case_id="D01", suite="local", group="g", split="core",
            variant="base", repeat_index=1, turn_index=1,
            verdict=BotEvalResult.Verdict.PASS)
        partial_events: list = []
        partial_result = eval_runs.execute_run(partial_claimed, emit=partial_events.append)
        self.assertEqual(partial_events, [])
        self.assertEqual(partial_result["done"]["aborted"]["reason"], "pending_settlement")
        self.assertEqual(partial_result["done"]["pending_units"], ["local:D01:base:1"])

    def test_finalize_worker_lost_and_scan_redispatch(self):
        run, _ = eval_runs.create_run(model_mode="scripted", case_ids=["T01"])
        claimed = eval_runs.claim_run(run.pk)
        eval_runs.persist_result(claimed, {
            "type": "result", "unit_key": "local:T01:base:1", "case_key": "local:T01",
            "case_id": "T01", "suite": "local", "group": "g", "split": "core",
            "variant": "base", "repeat_index": 1, "turn_index": 1,
            "record": {"turn": 1, "checks": [{"id": "a", "status": "pass"}],
                       "failure": None, "path": {}, "model_requests": 2,
                       "prompt_tokens": 4, "completion_tokens": 2},
        })
        BotEvalRun.objects.filter(pk=run.pk).update(
            heartbeat_at=timezone.now() - timedelta(seconds=600))
        queued, _ = eval_runs.create_run(model_mode="scripted", case_ids=["T01"])
        cancelling, _ = eval_runs.create_run(model_mode="scripted", case_ids=["T01"])
        eval_runs.claim_run(cancelling.pk)
        BotEvalRun.objects.filter(pk=cancelling.pk).update(
            status=BotEvalRun.Status.CANCELLING,
            heartbeat_at=timezone.now() - timedelta(seconds=600))
        with patch("bot.eval_tasks.run_eval.delay") as delay:
            stats = eval_runs.scan_and_dispatch(now=timezone.now())
        self.assertEqual(stats["queued_dispatched"], 1)
        self.assertEqual(stats["worker_lost"], 1)
        self.assertEqual(stats["cancelling_closed"], 1)
        delay.assert_called_once_with(queued.pk)
        run.refresh_from_db()
        self.assertEqual(run.status, BotEvalRun.Status.ERROR)
        self.assertEqual(run.failure_code, "worker_lost")
        self.assertEqual(run.summary["total"], 1)
        self.assertEqual(BotEvalResult.objects.filter(run=run).count(), 1)
        cancelling.refresh_from_db()
        self.assertEqual(cancelling.status, BotEvalRun.Status.CANCELLED)

    def test_run_eval_task_with_fake_child_and_failures(self):
        run, _ = eval_runs.create_run(model_mode="scripted", case_ids=["T01"])
        events = [
            {"type": "unit_started", "unit_key": "local:T01:base:1",
             "case_key": "local:T01", "case_id": "T01", "suite": "local",
             "variant": "base", "repeat_index": 1, "turns": 1},
            {"type": "result", "unit_key": "local:T01:base:1",
             "case_key": "local:T01", "case_id": "T01", "suite": "local",
             "group": "g", "split": "core", "variant": "base", "repeat_index": 1,
             "turn_index": 1,
             "record": {"turn": 1, "checks": [{"id": "delivered", "status": "pass"}],
                        "failure": None, "path": {"scripted_generation": True},
                        "elapsed_ms": 5, "model_requests": 2, "tool_requests": 0,
                        "tool_executions": 0, "prompt_tokens": 22,
                        "completion_tokens": 14, "degraded": False}},
            {"type": "unit_finished", "unit_key": "local:T01:base:1"},
            {"type": "done", "aborted": None, "pending_units": [], "skipped_units": [],
             "summary": {"all_passed": True},
             "meta": {"snapshot_digest": run.snapshot_digest,
                      "knowledge_release": {"version_key": "v" * 64, "eval_items": []}},
             "usage": {"requests": 2, "prompt_tokens": 22, "completion_tokens": 14,
                       "tokens": 36, "cost_micros": None, "cost_known": False}},
        ]
        lines = [eval_runs.RESULT_PREFIX + json.dumps(item, ensure_ascii=False)
                 for item in events]
        with patch("bot.eval_tasks._spawn_child", return_value=_FakeProc(lines, 0)):
            status = eval_tasks.run_eval(run.pk)
        self.assertEqual(status, "completed")
        run.refresh_from_db()
        self.assertEqual(run.status, BotEvalRun.Status.COMPLETED)
        self.assertEqual(run.summary["passed"], 1)
        self.assertEqual(run.used_requests, 2)
        self.assertEqual(run.used_tokens, 36)
        self.assertEqual(run.snapshot["knowledge_release"]["version_key"], "v" * 64)

        failed_run, _ = eval_runs.create_run(model_mode="scripted", case_ids=["T01"])
        with patch("bot.eval_tasks._spawn_child", return_value=_FakeProc([], 3)):
            status = eval_tasks.run_eval(failed_run.pk)
        self.assertEqual(status, "error")
        failed_run.refresh_from_db()
        self.assertEqual(failed_run.failure_code, "worker_failed")
        self.assertEqual(failed_run.failure_field, "exit:3")

        timeout_run, _ = eval_runs.create_run(model_mode="scripted", case_ids=["T01"],
                                              max_seconds=1)
        with patch("bot.eval_tasks._spawn_child", return_value=_HangingProc()), \
                patch.object(eval_tasks, "HARD_GRACE_SECONDS", 0), \
                patch.object(eval_tasks, "POLL_SECONDS", 0.02), \
                patch.object(eval_tasks, "HEARTBEAT_SECONDS", 0.05):
            status = eval_tasks.run_eval(timeout_run.pk)
        self.assertEqual(status, "error")
        timeout_run.refresh_from_db()
        self.assertEqual(timeout_run.failure_code, "budget_time")
        self.assertEqual(timeout_run.failure_field, "worker_timeout")

    def test_child_command_and_env_mark_isolation(self):
        command = eval_tasks._child_command(42)
        self.assertEqual(command[-2:], ["bot_eval_worker", "42"])
        self.assertIn("-u", command)
        env = eval_tasks._child_env(42)
        self.assertEqual(env["BOT_EVAL_CHILD"], "1")
        self.assertEqual(env["BOT_EVAL_RUN_ID"], "42")


class _FakeProc:
    """假隔离子进程:按给定行输出并立即退出。"""

    def __init__(self, lines: list, exit_code: int):
        """记下待输出的行与退出码。"""
        self.stdout = io.StringIO("\n".join(lines) + ("\n" if lines else ""))
        self.stderr = io.StringIO("")
        self.returncode = int(exit_code)

    def poll(self):
        """返回退出码。"""
        return self.returncode

    def wait(self, timeout=None):
        """返回退出码。

        参数说明:
            timeout: 等待超时(秒;假进程立即返回)。

        返回参数:
            进程退出码。
        """
        return self.returncode

    def terminate(self):
        """无需终止。"""
        return None

    def kill(self):
        """无需强杀。"""
        return None


class _HangingProc:
    """模拟不输出也不退出的隔离子进程，用于验证超时回收。"""

    def __init__(self):
        """建空管道。"""
        self.stdout = io.StringIO("")
        self.stderr = io.StringIO("")
        self.returncode = None
        self.terminated = False

    def poll(self):
        """一直表示仍在运行。"""
        return None if not self.terminated else self.returncode

    def wait(self, timeout=None):
        """返回终止码。

        参数说明:
            timeout: 等待超时(秒;假进程立即返回)。

        返回参数:
            终止码。
        """
        return self.returncode if self.returncode is not None else -15

    def terminate(self):
        """标记已终止。"""
        self.terminated = True
        self.returncode = -15

    def kill(self):
        """标记已强杀。"""
        self.terminated = True
        self.returncode = -9
