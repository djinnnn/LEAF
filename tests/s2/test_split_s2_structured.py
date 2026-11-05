"""拆分器只做保真导出；离线测试不读取凭证或调用模型。"""

import sys as _sys
from pathlib import Path as _Path
_TEST_ROOT = _Path(__file__).resolve().parents[2]
for _folder in ("src", "src/requirement-extraction", "src/retrieval", "src/rfc-preprocessor", "src/s3", "src/formal-synthesis", "scripts"):
    _sys.path.insert(0, str(_TEST_ROOT / _folder))


import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
# 从新位置加载对应阶段的脚本。
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/s2"))

from export_unit_files import split_result


class SplitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.graph = self.root / "graph.json"
        self.graph.write_text(json.dumps({"blocks": [
            {"id": "RFC1:b", "text": "Target."}, {"id": "RFC1:c", "text": "Context."}
        ]}), encoding="utf-8")
        self.unit = {"semantic_unit_id": "RFC1:b:A1:U1",
                     "provenance": {"anchor_id": "RFC1:b:A1", "source_block_id": "RFC1:b"},
                     "requirement": {"kind": "opaque", "text": "Target."},
                     "evidence": [{"source_id": "RFC1:c", "path": "/requirement", "quote": "Context."}],
                     "issues": []}
        self.record = {"anchor_id": "RFC1:b:A1", "repeat": 1, "status": "accepted",
                       "attempts": [{"index": 0, "extraction": {"semantic_units": [self.unit]},
                                     "review": {"decision": "pass", "issues": []}}]}
        self.payload = {
            "stage": "S2", "schema_version": 2, "representation": "structured_requirement_reviewed",
            "source_graph": str(self.graph), "source_graph_sha256": hashlib.sha256(self.graph.read_bytes()).hexdigest(),
            "status": "completed", "repeat": 1,
            "semantic_units": [self.unit], "anchor_runs": [self.record],
        }
        self.source, self.destination = self.root / "source.json", self.root / "units"

    def run_split(self):
        self.source.write_text(json.dumps(self.payload), encoding="utf-8")
        before = self.source.read_bytes()
        result = split_result(self.source, self.destination)
        self.assertEqual(before, self.source.read_bytes())
        return result

    def test_exact_candidate_review_context_and_no_overwrite(self):
        result = self.run_split()
        path = self.destination / result["units"][0]["file"]
        data = json.loads(path.read_text())
        self.assertEqual(data["semantic_units"], [self.unit])
        self.assertEqual(data["review"], self.record["attempts"][0]["review"])
        self.assertEqual(data["cited_context_blocks"], [{"id": "RFC1:c", "text": "Context."}])
        self.assertTrue(data["exported"])
        before = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "already exists"):
            split_result(self.source, self.destination)
        self.assertEqual(before, path.read_bytes())

    def test_pending_history_is_preserved_without_export(self):
        old = copy.deepcopy(self.record["attempts"][0])
        old["review"] = {"decision": "revise", "issues": []}
        self.record["attempts"] = [old, dict(self.record["attempts"][0], index=1)]
        self.record["status"] = "unresolved"
        self.payload["semantic_units"] = []
        result = self.run_split()
        data = json.loads((self.destination / result["units"][0]["file"]).read_text())
        self.assertFalse(data["exported"])
        self.assertEqual(data["previous_attempts"][0]["semantic_units"], old["extraction"]["semantic_units"])
        self.assertEqual(data["previous_attempts"][0]["review"], old["review"])

    def test_multiple_units_keep_original_review_paths_and_indices(self):
        second = copy.deepcopy(self.unit)
        second["semantic_unit_id"] = "RFC1:b:A1:U2"
        self.record["attempts"][0]["extraction"]["semantic_units"].append(second)
        self.payload["semantic_units"].append(second)
        result = self.run_split()
        self.assertEqual(result["statistics"]["unit_files"], 2)
        for index, item in enumerate(result["units"]):
            data = json.loads((self.destination / item["file"]).read_text())
            self.assertEqual(len(data["semantic_units"]), 1)
            self.assertEqual(data["original_unit_index"], index)

    def test_repeats_get_distinct_files_only_final_repeat_is_exported(self):
        second = copy.deepcopy(self.record)
        second["repeat"] = 2
        self.payload["repeat"] = 2
        self.payload["anchor_runs"].append(second)
        result = self.run_split()
        self.assertEqual(len({u["file"] for u in result["units"]}), 2)
        self.assertEqual([u["exported"] for u in result["units"]], [False, True])

    def test_interrupted_without_current_candidate_is_listed_not_fabricated(self):
        self.record["attempts"].append({"index": 1, "extraction_trace": []})
        self.record["status"] = "failed"
        self.payload["semantic_units"] = []
        result = self.run_split()
        self.assertEqual(result["statistics"]["unit_files"], 0)
        self.assertEqual(result["runs_without_current_units"][0]["status"], "failed")

    def test_bad_graph_or_filename_collision_creates_no_directory(self):
        self.payload["source_graph_sha256"] = "wrong"
        with self.assertRaisesRegex(ValueError, "graph hash"):
            self.run_split()
        self.assertFalse(self.destination.exists())
        self.payload["source_graph_sha256"] = hashlib.sha256(self.graph.read_bytes()).hexdigest()
        self.record["attempts"][0]["extraction"]["semantic_units"].append(copy.deepcopy(self.unit))
        with self.assertRaisesRegex(ValueError, "colliding"):
            self.run_split()
        self.assertFalse(self.destination.exists())


if __name__ == "__main__":
    unittest.main()
