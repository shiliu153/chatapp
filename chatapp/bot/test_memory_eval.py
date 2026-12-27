"""合成记忆评测的判分、模型隔离和故障清理回归。"""

import io
import json
from unittest.mock import Mock, patch

from django.core.management import call_command
from django.test import TestCase, override_settings
from qdrant_client import QdrantClient

from bot import memory, services, tasks
from bot import evaluation as bench

POSITIVE, NEGATIVE, CONTRAST, DISTRACTORS = bench._load_memory_defaults()
from bot.models import BotBinding, BotTurn


@override_settings(BOT_MEMORY_ENABLED=True, BOT_MEMORY_SCOPED_WRITES=True,
                   BOT_MEMORY_LEXICAL=True, BOT_MEMORY_TOP_K=8)
class MemoryEvalTests(TestCase):
    """用本地 Qdrant 执行存取，任何测试都不应接触线上集合。"""

    def test_command_runs_all_offline_without_persisting_or_printing_content(self):
        stream = io.StringIO()
        counts = BotBinding.objects.count(), BotTurn.objects.count()
        before = memory._STORE_OVERRIDE, memory._EMBEDDINGS_OVERRIDE
        with patch.object(bench.retrievers, "get_qdrant_client", side_effect=AssertionError), \
                patch.object(bench.models, "build_embeddings", side_effect=AssertionError):
            call_command("bot_memory_eval", stdout=stream)
        rows = [json.loads(line) for line in stream.getvalue().splitlines()]
        self.assertFalse(rows[0]["real"])
        self.assertTrue(rows[-1]["cleaned"])
        summary = rows[-1]["summary"]
        self.assertEqual(summary["positive"], dict(total=16, extracted=16, written=16,
                                                  read=16, degraded=0))
        self.assertEqual(summary["negative"], dict(total=12, abstained=12, clean=12))
        self.assertEqual((summary["failed"], summary["leaks"], summary["degraded"]), (0, 0, 0))
        self.assertEqual(len(rows), 74)
        queries = [r for r in rows if "variant" in r]
        self.assertEqual(len({(r["case"], r["variant"]) for r in queries}), 32)
        self.assertEqual({r["returned"] for r in queries}, {24})
        self.assertEqual(len({c.gold for c in POSITIVE} | set(DISTRACTORS)), 32)
        self.assertEqual(len({c.key for c in POSITIVE + NEGATIVE + CONTRAST}), 40)
        for case in POSITIVE + NEGATIVE + CONTRAST:
            self.assertNotIn(case.user, stream.getvalue())
            if case.gold:
                self.assertNotIn(case.gold, stream.getvalue())
        self.assertEqual(counts, (BotBinding.objects.count(), BotTurn.objects.count()))
        self.assertEqual(before, (memory._STORE_OVERRIDE, memory._EMBEDDINGS_OVERRIDE))

    def test_contrast_uses_persisted_points_and_keeps_its_own_denominators(self):
        rows = []
        with patch.object(bench, "_memory_seed", side_effect=AssertionError):
            result = bench.evaluate("memory:contrast", emit=rows.append)
        self.assertEqual(result["data"].keys(), {"contrast"})
        summary = result["data"]["contrast"]
        self.assertEqual((summary["positive"], summary["negative"]), (6, 6))
        self.assertEqual((summary["written"], summary["clean"], summary["failed"]), (6, 6, 0))
        self.assertEqual(summary["direct"], 6)
        controls = [row for row in rows if row.get("expected")]
        self.assertEqual(len(controls), 6)
        self.assertEqual(summary["direct"], sum(r["read"] for r in controls))
        self.assertEqual(summary["alternate"], sum(r["alternate"]["read"] for r in controls))
        for row in controls:
            self.assertTrue(row["vector_hit"])
            self.assertTrue(row["alternate"]["vector_hit"])

    def test_failure_and_malformed_payload_do_not_pass_negatives(self):
        rows = []
        with patch.object(bench, "POSITIVE", ()), patch.object(bench, "NEGATIVE", NEGATIVE[:3]), \
                patch.object(tasks, "_request_extraction", side_effect=[None, {}, {"memories": []}]):
            result = bench.evaluate("memory:extract", emit=rows.append)
        self.assertEqual(result["data"]["failed"], 2)
        self.assertEqual(result["data"]["negative"], dict(total=3, abstained=1, clean=1))
        self.assertEqual([r["clean"] for r in rows[1:-1]], [False, False, True])

    def test_candidate_filtered_before_write_and_unwanted_card(self):
        candidate = dict(content=POSITIVE[0].gold, confidence=0.1, salience=3)
        proposal = dict(memories=[dict(candidate, confidence=0.99, salience=1)],
                        card_patch={"city": "泉州"})
        rows = []
        with patch.object(bench, "POSITIVE", POSITIVE[:1]), \
                patch.object(bench, "NEGATIVE", NEGATIVE[:1]), \
                patch.object(tasks, "_request_extraction",
                             side_effect=[{"memories": [candidate]}, proposal]):
            result = bench.evaluate("memory:extract", emit=rows.append)
        self.assertEqual(result["data"]["positive"], dict(total=1, extracted=1, written=0,
                                                         read=0, degraded=0))
        self.assertTrue(rows[2]["card"])
        self.assertEqual(rows[2]["points"], 0)
        self.assertFalse(rows[2]["clean"])

    def test_failed_write_is_not_a_correct_abstention(self):
        # 用早安寒暄触发错误写入。假设姓名会在调用存储前被拒绝，无法模拟存储故障。
        payload = {"memories": [dict(content="用户每天早起", confidence=0.95, salience=3)]}
        with patch.object(bench, "POSITIVE", ()), patch.object(bench, "NEGATIVE", NEGATIVE[:1]), \
                patch.object(tasks, "_request_extraction", return_value=payload), \
                patch.object(memory, "save_memory", return_value="unavailable"):
            result = bench.evaluate("memory:extract")
        self.assertEqual(result["data"]["failed"], 1)
        self.assertEqual(result["data"]["negative"]["clean"], 0)

    def test_specific_topic_can_be_vector_hit_but_outside_query_scope(self):
        rows = []
        case = POSITIVE[-1]
        item = dict(content=case.gold, kind=case.kind, evidence="我一直喜欢黑巧克力",
                    scope=dict(bench._scope(case), topic="黑巧克力"), confidence=0.95, salience=3)
        with patch.object(bench, "POSITIVE", (case,)), patch.object(bench, "NEGATIVE", ()), \
                patch.object(bench.preferences, "applicable", return_value=False), \
                patch.object(tasks, "_request_extraction", return_value={"memories": [item]}):
            bench.evaluate("memory:extract", emit=rows.append)
        self.assertTrue(rows[1]["written"])
        self.assertTrue(rows[1]["vector_hit"])
        self.assertFalse(rows[1]["applicable"])
        self.assertFalse(rows[1]["read"])

    def test_recall_only_uses_configured_embeddings_and_discards_degraded_queries(self):
        rows = []
        client = QdrantClient(":memory:")
        self.addCleanup(client.close)
        embeddings = bench.replay._HashEmbeddings()
        config = Mock(dimensions=embeddings.dim, model="test")
        with patch.object(services, "default_config", side_effect=AssertionError), \
                patch.object(bench.BotEmbeddingConfig.objects, "get", return_value=config), \
                patch.object(bench.retrievers, "get_qdrant_client", return_value=client), \
                patch.object(bench.models, "build_embeddings", return_value=embeddings) as build, \
                patch.object(embeddings, "embed_query", side_effect=TimeoutError):
            result = bench.evaluate("memory:recall", real=True, emit=rows.append)
        result = result["data"]
        build.assert_called_once_with(config)
        self.assertEqual(result["degraded"], 32)
        self.assertEqual(result["all"]["total"], 32)
        self.assertEqual(result["all"]["vector@5"], 0)
        self.assertEqual(result["all"]["final@5"], 0)
        self.assertEqual(client.get_collections().collections, [])

    def test_wrong_binding_or_expired_hit_invalidates_both_ranks(self):
        case = POSITIVE[0]
        store = Mock()
        store.search.return_value = [{"payload": {"content": case.gold}},
                                     {"payload": {"content": "外部记录"}}]

        def recall(*args, **kwargs):
            store.search()
            return memory.MemoryContext(None, [case.gold], False)

        with patch.object(memory, "retrieve", recall):
            row = bench._memory_query(store, Mock(), case, "direct", {case.gold}, None)
        self.assertTrue(row["leaked"])
        self.assertIsNone(row["vector_rank"])
        self.assertIsNone(row["final_rank"])

    def test_ranks_include_misses_and_distinguish_lexical_recovery(self):
        rows = [dict(variant="direct", returned=24, degraded=False, leaked=False,
                     vector_rank=v, final_rank=f) for v, f in [(1, 1), (5, 3), (None, 2), (None, None)]]
        self.assertEqual(bench._memory_summary(rows)["all"], {
            "total": 4, "vector@1": 1, "vector@3": 1, "vector@5": 2,
            "final@1": 1, "final@3": 3, "final@5": 3})

    def test_cleanup_on_exception_and_refusal_to_delete_existing_collection(self):
        client = Mock()
        client.collection_exists.side_effect = [False, False, True]
        with self.assertRaisesRegex(RuntimeError, "中断"):
            with bench._temporary_store(client, 8) as store:
                name = store.collection
                raise RuntimeError("中断")
        self.assertRegex(name, r"^bot_eval_[a-f0-9]{32}$")
        with self.assertRaisesRegex(RuntimeError, "独占"):
            with bench._temporary_store(client, 8):
                self.fail("不允许进入已有集合")
        client.delete_collection.assert_called_once_with(name)

    def test_failed_cleanup_never_reports_success(self):
        client = Mock()
        client.collection_exists.side_effect = [False, True]
        with self.assertRaisesRegex(RuntimeError, "清理失败"):
            with bench._temporary_store(client, 8):
                pass
