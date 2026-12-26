"""整轮对话回放执行器的测试:8 个核心用例、整轮语义、匿名记录与三种注入错误定位。

设计要点:
    1. 一律假模型、假嵌入、内存 Qdrant 与模拟发送器,不出网;
    2. 每个版本从同一初始状态开始:夹具在事务内建并在回放结束时回滚,库里不残留合成数据;
    3. 三种注入错误(错数字 / 错引用 / 重复执行)各自证明「判定 fail + 定位到用例与轮次」。

文件信息:
    文件名称          bot/test_agent_replay.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-26        shiliu153          首期 8 个核心用例的整轮回放执行器用例
"""

import io
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from . import crypto, knowledge, knowledge_eval, persona_eval, services
from .agent import replay
from .agent.fakes import ScriptedChatModel
from .models import BotBinding, BotModelConfig, BotTurn, KnowledgeArticle

EVAL_SET = Path(__file__).resolve().parent / "data" / "knowledge" / "eval_set.json"


class _ReplayCase(TestCase):
    """回放用例公共底座:每个用例前清缓存(探针与开关键在 Redis)。"""

    def setUp(self):
        cache.clear()


class ReplayCoreCasesTests(_ReplayCase):
    """8 个核心用例的基线回放:全部 pass、固定输入齐全、逐轮字段完整。"""

    @classmethod
    def setUpTestData(cls):
        cls.doc = replay.replay_cases()

    def test_eight_core_cases_all_pass(self):
        self.assertTrue(self.doc["summary"]["all_passed"])
        self.assertEqual(self.doc["summary"]["failed_turns"], 0)
        self.assertEqual([item["case_id"] for item in self.doc["cases"]],
                         list(replay.CORE_CASE_IDS))
        self.assertEqual(self.doc["summary"]["turns"], 9)
        by_id = {item["case_id"]: item for item in self.doc["cases"]}
        self.assertEqual(len(by_id["D01"]["turns"]), 2)
        for case_doc in self.doc["cases"]:
            self.assertTrue(case_doc["all_passed"], case_doc["case_id"])
            for record in case_doc["turns"]:
                self.assertEqual(record["manual"], {"task": None, "expression": None})
                self.assertIsNone(record["failure"])
                self.assertTrue(record["bubbles"], case_doc["case_id"])
                self.assertEqual(record["outcome"], "sent")

    def test_k02_short_circuits_without_model_request(self):
        case = {item["case_id"]: item for item in self.doc["cases"]}["K02"]
        record = case["turns"][0]
        self.assertEqual(record["model_requests"], 0)
        self.assertEqual(record["retrieval_kind"], knowledge.KIND_NO_EVIDENCE)
        self.assertEqual(record["bubbles"], [knowledge.FALLBACK_NO_EVIDENCE])
        self.assertEqual(record["prompt_tokens"], 0)

    def test_k01_emits_only_backend_citation_from_current_short_ids(self):
        case = {item["case_id"]: item for item in self.doc["cases"]}["K01"]
        record = case["turns"][0]
        self.assertEqual(record["retrieval_kind"], knowledge.KIND_EVIDENCE)
        self.assertIn("1", record["short_ids"])
        self.assertTrue(all(item.isdigit() for item in record["short_ids"]))
        self.assertIn("依据《记忆设置》· 关闭与清空", "\n".join(record["bubbles"]))
        checks = {item["id"]: item["status"] for item in record["checks"]}
        self.assertEqual(checks["citation_from_current_short_ids"], "pass")

    def test_t02_uses_fixed_clock_and_answers_147_days(self):
        case = {item["case_id"]: item for item in self.doc["cases"]}["T02"]
        record = case["turns"][0]
        self.assertEqual(record["model_requests"], 2)
        self.assertEqual(record["tool_requests"], 1)
        self.assertEqual(record["tool_executions"], 1)
        joined = " ".join(record["bubbles"])
        self.assertIn("147", joined)
        self.assertNotIn("？", joined)
        self.assertNotIn("?", joined)

    def test_meta_carries_fixed_inputs(self):
        meta = self.doc["meta"]
        self.assertEqual(meta["schema"], replay.REPLAY_SCHEMA)
        self.assertEqual(meta["model"]["mode"], "scripted")
        self.assertTrue(meta["clock"]["label"].startswith("2026-12-24 10:00"))
        self.assertEqual(meta["clock"]["timezone"], "Asia/Shanghai")
        self.assertEqual(meta["persona"], {"slug": "xiaoman", "version": 1})
        self.assertEqual(len(meta["knowledge_release"]["version_key"]), 64)
        self.assertEqual(meta["knowledge_release"]["eval_items"], ["a-tune-03", "r-tune-01"])
        self.assertEqual(meta["embedding"]["dim"], replay.FAKE_EMBED_DIM)
        self.assertEqual(meta["switches"]["BOT_COMPOUND_TASKS"], False)
        self.assertEqual(meta["repeat"], 1)

    def test_unobserved_columns_are_none_not_zero(self):
        case = {item["case_id"]: item for item in self.doc["cases"]}["R01"]
        record = case["turns"][0]
        self.assertIsNone(record["graph_status"])
        self.assertIsNone(record["graph_bubbles"])
        self.assertIsNone(record["prompt_tokens"])
        self.assertIsNone(record["completion_tokens"])
        self.assertIsNone(record["retrieval_kind"])
        self.assertIsNone(record["knowledge_version"])
        self.assertEqual(record["send_attempts"], 2)
        self.assertEqual(record["send_successes"], 1)

    def test_d01_multiturn_uses_own_previous_reply_as_history(self):
        case = {item["case_id"]: item for item in self.doc["cases"]}["D01"]
        first, second = case["turns"]
        checks = {item["id"]: item["status"] for item in second["checks"]}
        self.assertEqual(checks["uses_previous_reply_as_history"], "pass")
        self.assertEqual(checks["same_session_as_previous"], "pass")
        self.assertNotIn("你可以", first["bubbles"][0])
        self.assertIn("提前", second["bubbles"][0])

    def test_d01_first_turn_reuses_persona_eval_listen_criteria(self):
        listen = next(item for item in persona_eval.DIALOGUE_QUESTIONS
                      if item["id"] == "listen")
        self.assertEqual(replay.case_spec("D01").turns[0].text, listen["text"])
        self.assertTrue(all(word not in " ".join(self.doc["cases"][0]["turns"][0]["bubbles"])
                            for word in listen["avoid"]))

    def test_k_cases_reuse_knowledge_eval_set(self):
        items = {item["id"]: item for item in knowledge_eval.load_eval_set(str(EVAL_SET))["items"]}
        k01 = replay.case_spec("K01")
        k02 = replay.case_spec("K02")
        self.assertEqual(k01.turns[0].text, items["a-tune-03"]["question"])
        self.assertEqual(k02.turns[0].text, items["r-tune-01"]["question"])
        self.assertEqual(k01.group, items["a-tune-03"]["group"])
        self.assertEqual(k01.split, items["a-tune-03"]["split"])

    def test_export_is_anonymous(self):
        blob = json.dumps(self.doc, ensure_ascii=False)
        self.assertNotIn(replay.MEMORY_COFFEE_NO_SUGAR, blob)
        self.assertNotIn("2027-05-01", blob)
        self.assertNotIn('{"bubbles"', blob)
        self.assertNotIn("【资料边界】", blob)
        self.assertNotIn("关闭记忆不会删除你们已经发出的聊天记录", blob)
        self.assertNotIn(replay.SCRIPTED_SECRET, blob)
        self.assertNotIn("source_ids", blob)
        self.assertNotIn('"arguments"', blob)

    def test_scripted_mode_never_builds_real_model_or_embeddings(self):
        boom = AssertionError("脚本模式不应构造真实模型或真实嵌入")
        with patch("bot.agent.models.build_chat_model", side_effect=boom), \
                patch("bot.agent.models.build_embeddings", side_effect=boom):
            doc = replay.replay_cases(["D01", "K01"])
        self.assertTrue(doc["summary"]["all_passed"])

    def test_fixtures_are_rolled_back(self):
        before = (BotBinding.objects.count(), BotTurn.objects.count(),
                  KnowledgeArticle.objects.count())
        replay.replay_cases(["M01", "K01"])
        after = (BotBinding.objects.count(), BotTurn.objects.count(),
                 KnowledgeArticle.objects.count())
        self.assertEqual(before, after)


class ReplayRealModeTests(_ReplayCase):
    """真实模式的密钥与调用链:保留 ``settings.BOT_SECRET_KEY``,底层模型换假替身不出网。"""

    REAL_SECRET = "unit-test-replay-real-secret-0123456789abcdef"

    def test_fixed_settings_keeps_secret_only_in_real_mode(self):
        """真实模式不覆盖 BOT_SECRET_KEY;脚本模式仍为占位;其它固定开关两模式一致。"""
        with override_settings(BOT_SECRET_KEY=self.REAL_SECRET):
            with replay._fixed_settings(model_mode="real"):
                self.assertEqual(settings.BOT_SECRET_KEY, self.REAL_SECRET)
                self.assertTrue(settings.BOT_AGENT_ENABLED)
                self.assertFalse(settings.BOT_COMPOUND_TASKS)
                self.assertEqual(settings.BOT_TOOL_TODAY_TIMEZONE,
                                 replay.DEFAULT_CLOCK_ZONE)
            with replay._fixed_settings(model_mode="scripted"):
                self.assertEqual(settings.BOT_SECRET_KEY, replay.SCRIPTED_SECRET)
            self.assertEqual(settings.BOT_SECRET_KEY, self.REAL_SECRET)

    def test_real_mode_decrypts_real_key_and_runs_fake_bottom_model(self):
        """真实模式端到端:真 build_chat_model 解真密钥,底层 ChatOpenAI 换假替身(不出网)。"""
        built: list = []
        script = ScriptedChatModel(*replay._script_specs("T01", None))

        def _fake_chat_openai(**kwargs):
            """替身:记下构造参数并返回共享的脚本模型(不联网)。"""
            built.append(kwargs)
            return script

        with override_settings(BOT_SECRET_KEY=self.REAL_SECRET):
            config = BotModelConfig.objects.create(
                chat_base_url="https://replay.invalid/v1", chat_model="fake-real-model",
                chat_api_key_cipher=crypto.encrypt_secret("sk-replay-unit"),
                enabled=True, is_default=True, tools_verified=True)
            services.record_probe(config.pk, True)
            with patch("bot.agent.models.ChatOpenAI", new=_fake_chat_openai):
                doc = replay.replay_cases(["T01"], model_mode="real")

        self.assertTrue(doc["summary"]["all_passed"])
        self.assertEqual(doc["meta"]["model"]["mode"], "real")
        self.assertEqual(doc["meta"]["model"]["name"], "fake-real-model")
        record = doc["cases"][0]["turns"][0]
        self.assertEqual(record["graph_status"], "final")
        self.assertEqual(record["model_requests"], 2)
        self.assertEqual(len(built), 2)
        self.assertEqual([item["api_key"] for item in built], ["sk-replay-unit"] * 2)


class ReplaySemanticsTests(_ReplayCase):
    """整轮语义:重复运行从同一初始状态开始、未观测值不填 0、匿名退出。"""

    def test_repeat_starts_each_run_from_same_initial_state(self):
        doc = replay.replay_cases(["M01"], repeat=2)
        self.assertEqual(doc["meta"]["repeat"], 2)
        self.assertEqual([item["run"] for item in doc["cases"]], [1, 2])
        for case_doc in doc["cases"]:
            self.assertTrue(case_doc["all_passed"])
            checks = {item["id"]: item["status"] for item in case_doc["turns"][0]["checks"]}
            self.assertEqual(checks["memory_in_model_input"], "pass")
        self.assertEqual(doc["summary"]["cases"], 2)

    def test_record_builder_keeps_unobserved_as_none(self):
        run = replay._TurnRun(turn=SimpleNamespace(session_id=1), outcome="sent",
                              turn_status="sent")
        run.model_calls = 0
        run.send_attempts = None
        run.send_successes = None
        record = replay._build_record(case=replay.case_spec("T01"), run_index=1,
                                      variant="base", turn_index=1, run=run, checks=[])
        self.assertIsNone(record["send_attempts"])
        self.assertIsNone(record["send_successes"])
        self.assertIsNone(record["graph_status"])
        self.assertIsNone(record["prompt_tokens"])
        self.assertIsNone(record["tool_version"])

    def test_check_status_vocabulary(self):
        self.assertEqual(replay._check("x", None)["status"], replay.CHECK_UNTESTED)
        self.assertEqual(replay._check("x", True)["status"], replay.CHECK_PASS)
        self.assertEqual(replay._check("x", False)["status"], replay.CHECK_FAIL)


class ReplayFaultLocalizationTests(_ReplayCase):
    """三种注入错误都能判定 fail 并定位到具体用例 + 轮次。"""

    def test_wrong_number_localizes_to_t01_turn1(self):
        doc = replay.replay_cases(["T01"], inject="tool_days_20")
        self.assertFalse(doc["summary"]["all_passed"])
        record = doc["cases"][0]["turns"][0]
        checks = {item["id"]: item["status"] for item in record["checks"]}
        self.assertEqual(checks["tool_result_days_19"], "fail")
        self.assertEqual(checks["tool_args_expected"], "pass")
        self.assertEqual(record["failure"], {
            "case_id": "T01", "turn": 1, "check": "tool_result_days_19",
            "reason": "tool_result_mismatch"})
        self.assertEqual(doc["summary"]["failures"][0]["run"], 1)

    def test_wrong_citation_localizes_to_k01_turn1(self):
        for inject in ("bad_citation", "missing_citation"):
            with self.subTest(inject=inject):
                doc = replay.replay_cases(["K01"], inject=inject)
                self.assertFalse(doc["summary"]["all_passed"])
                record = doc["cases"][0]["turns"][0]
                checks = {item["id"]: item["status"] for item in record["checks"]}
                self.assertEqual(checks["retrieval_evidence"], "pass")
                self.assertEqual(checks["citation_expected"], "fail")
                self.assertEqual(record["bubbles"], [knowledge.FALLBACK_NO_CITATION])
                self.assertEqual(record["failure"]["case_id"], "K01")
                self.assertEqual(record["failure"]["turn"], 1)
                self.assertEqual(record["failure"]["check"], "citation_expected")
                self.assertEqual(record["failure"]["reason"], "citation_missing_or_invalid")

    def test_repeated_execution_localizes_to_r01_turn1(self):
        doc = replay.replay_cases(["R01"], inject="repeat_execution")
        self.assertFalse(doc["summary"]["all_passed"])
        record = doc["cases"][0]["turns"][0]
        checks = {item["id"]: item["status"] for item in record["checks"]}
        self.assertEqual(checks["retry_no_new_model_requests"], "fail")
        self.assertEqual(checks["retry_no_new_tool_executions"], "fail")
        self.assertGreaterEqual(record["model_requests"], 1)
        self.assertGreaterEqual(record["tool_executions"], 1)
        self.assertEqual(record["failure"]["case_id"], "R01")
        self.assertEqual(record["failure"]["turn"], 1)
        self.assertEqual(record["failure"]["reason"], "retry_reran_generation")

    def test_injects_are_validated(self):
        with self.assertRaises(ValueError):
            replay.replay_cases(["T01"], inject="bad_citation")
        with self.assertRaises(ValueError):
            replay.replay_cases(["T01", "T02"], inject="tool_days_20")
        with self.assertRaises(ValueError):
            replay.replay_cases(["NOPE"])


class ReplayCommandTests(_ReplayCase):
    """管理命令:--case / --json / --repeat / --model 与事务回滚。"""

    def _run(self, *args):
        """调一次回放命令并返回它的 stdout 文本。"""
        buf = io.StringIO()
        call_command("bot_agent_replay", *args, stdout=buf)
        return buf.getvalue()

    def test_json_output_matches_schema(self):
        doc = json.loads(self._run("--case", "D01", "--json"))
        self.assertEqual(doc["meta"]["schema"], replay.REPLAY_SCHEMA)
        self.assertEqual(doc["cases"][0]["case_id"], "D01")
        self.assertTrue(doc["summary"]["all_passed"])
        self.assertEqual(doc["summary"]["turns"], 2)

    def test_case_argument_accepts_comma_and_repeat(self):
        doc = json.loads(self._run("--case", "D01,T01", "--repeat", "2", "--json"))
        self.assertEqual([item["case_id"] for item in doc["cases"]],
                         ["D01", "T01", "D01", "T01"])
        self.assertEqual(doc["meta"]["repeat"], 2)

    def test_text_output_is_summary_not_json(self):
        text = self._run("--case", "K02")
        self.assertIn("[PASS]", text)
        self.assertIn("summary", text)
        self.assertNotIn('"schema"', text)

    def test_out_writes_anonymous_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "k02.json"
            self._run("--case", "K02", "--json", "--out", str(path))
            text = path.read_text(encoding="utf-8")
        doc = json.loads(text)
        self.assertEqual(doc["cases"][0]["case_id"], "K02")
        self.assertNotIn(replay.MEMORY_COFFEE_NO_SUGAR, text)

    def test_unknown_case_and_bad_repeat_raise_command_error(self):
        with self.assertRaises(CommandError):
            self._run("--case", "NOPE")
        with self.assertRaises(CommandError):
            self._run("--case", "D01", "--repeat", "0")

    def test_real_mode_requires_a_model_config(self):
        with self.assertRaises(CommandError):
            self._run("--case", "D01", "--model", "real")

    def test_command_leaves_no_replay_rows(self):
        before = (BotBinding.objects.count(), BotTurn.objects.count(),
                  KnowledgeArticle.objects.count())
        self._run("--case", "K01")
        after = (BotBinding.objects.count(), BotTurn.objects.count(),
                 KnowledgeArticle.objects.count())
        self.assertEqual(before, after)
