"""统一评测题库目录与单一入口的契约测试。"""

import json
import tempfile
from pathlib import Path

from django.test import SimpleTestCase

from . import eval_data, evaluation


class EvaluationCatalogTests(SimpleTestCase):
    """确认所有题库都在同一目录、清单分类一致，且入口按 type 自动分派。"""

    def test_all_questions_live_in_one_folder_and_match_manifest(self):
        manifest = eval_data.load_manifest()
        declared = set()
        for kind, bucket in manifest["categories"].items():
            for category, filename in bucket.items():
                with self.subTest(kind=kind, category=category):
                    path = eval_data.EVAL_DIR / filename
                    self.assertTrue(path.is_file(), path)
                    payload = json.loads(path.read_text(encoding="utf-8"))
                    self.assertEqual(payload["type"], kind)
                    self.assertEqual(payload["category"], category)
                    declared.add(path.resolve())
        actual = {path.resolve() for path in eval_data.EVAL_DIR.glob("*.json")}
        self.assertEqual(actual - {eval_data.MANIFEST_FILE.resolve()}, declared)

    def test_evaluate_rejects_unknown_type_and_mixed_types(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text(json.dumps({"type": "unknown", "items": [{"id": "x"}]}),
                           encoding="utf-8")
            with self.assertRaises(eval_data.EvalDataError):
                evaluation.evaluate(str(bad))
        with self.assertRaises(evaluation.EvaluationError):
            evaluation.evaluate(["knowledge.json", "memory:extract"])

    def test_category_aliases_resolve_to_the_same_file(self):
        self.assertEqual(eval_data.resolve_source("knowledge"),
                         eval_data.resolve_source("knowledge:retrieval"))
        self.assertEqual(eval_data.resolve_source("memory:contrast").name,
                         "memory_contrast.json")
        self.assertEqual(eval_data.resolve_source("replay:longmemeval").name,
                         "replay_longmemeval.json")

    def test_memory_recall_references_extract_bank(self):
        suite, path = eval_data.load_cases("memory:recall")
        source = path.parent / suite["source"]
        self.assertTrue(source.is_file())
        self.assertGreaterEqual(len(evaluation.POSITIVE), 10)
        self.assertEqual(len(evaluation.DISTRACTORS), 16)


__all__ = ["EvaluationCatalogTests"]
