"""Per-anchor output is produced by the S2 runner, without a split command."""
import copy
from dataclasses import replace
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
for folder in ("scripts", "src/s3"):
    sys.path.insert(0, str(ROOT / folder))

from test_structured_requirement_agent import FakeBackend, graph_fixture, output
from test_structured_requirement_pipeline import PASS, review
from llm_backend import LLMBackendError
from structured_input import load_structured
import run_s2 as runner


class AnchorOutputTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.graph = graph_fixture()
        self.anchor = replace(self.graph.anchors["RFC1:b:A1"], id="RFC1:section-5.4-3.1:A1")
        self.graph.anchors = {self.anchor.id: self.anchor}
        self.graph_path = self.root / "graph.json"
        self.graph_path.write_text(json.dumps({"blocks": [
            {"id": b.id, "text": b.text} for b in self.graph.blocks.values()]}))
        self.config = self.root / "config.toml"
        self.config.write_text('provider="fake"\n')

    def run_cli(self, responses, *options, name="result.json"):
        backend = FakeBackend(responses)
        backend.model, backend.schema_mode = "fake", "json_object"
        destination = self.root / name
        with patch.object(runner, "load_graph_json", return_value=self.graph), \
             patch.object(runner, "load_llm_backend", return_value=backend):
            code = runner.main([str(self.graph_path), "--document-id", "RFC1", "--all",
                                "--config", str(self.config), "--output", str(destination),
                                *map(str, options)])
        return code, backend, destination

    def anchor_path(self, destination):
        return destination.with_suffix(".anchors") / (self.anchor.id + ".json")

    def read_anchor(self, destination):
        return json.loads(self.anchor_path(destination).read_text())

    def test_exact_filename_multiple_units_and_existing_s3_input(self):
        extracted = output()
        second = copy.deepcopy(extracted["semantic_units"][0])
        second["requirement"]["body"]["args"]["body"]["name"] = "indicate_fin"
        extracted["semantic_units"].append(second)
        code, backend, destination = self.run_cli([extracted, PASS])
        self.assertEqual(code, 0)
        self.assertEqual(len(backend.requests), 2)
        files = list(destination.with_suffix(".anchors").iterdir())
        self.assertEqual([p.name for p in files], ["RFC1:section-5.4-3.1:A1.json"])
        anchor = self.read_anchor(destination)
        total = json.loads(destination.read_text())
        self.assertEqual(anchor["semantic_units"], total["semantic_units"])
        self.assertEqual([u["semantic_unit_id"] for u in anchor["semantic_units"]],
                         [self.anchor.id + ":U1", self.anchor.id + ":U2"])
        self.assertEqual(anchor["status"], "accepted")
        self.assertTrue(anchor["exported"])
        self.assertNotIn("anchor_runs", anchor)
        packet = load_structured(destination)
        self.assertEqual(packet["units"], total["semantic_units"])

    def test_repair_replaces_candidate_but_history_stays_in_total(self):
        corrected = output()
        corrected["semantic_units"][0]["requirement"]["body"]["args"]["body"]["name"] = "transmit"
        code, _, destination = self.run_cli([output(), review(), corrected, PASS])
        self.assertEqual(code, 0)
        anchor = self.read_anchor(destination)
        attempts = json.loads(destination.read_text())["anchor_runs"][0]["attempts"]
        self.assertEqual(len(attempts), 2)
        self.assertEqual(anchor["semantic_units"], attempts[-1]["extraction"]["semantic_units"])
        self.assertNotEqual(anchor["semantic_units"], attempts[0]["extraction"]["semantic_units"])
        self.assertNotIn("attempts", anchor)

    def test_unaccepted_candidates_are_saved_without_export(self):
        for decision, expected in (("unresolved", "unresolved"), ("revise", "needs_revision")):
            with self.subTest(decision=decision):
                code, _, destination = self.run_cli([output(), review(decision)], "--max-repairs", 0,
                                                    name=decision + ".json")
                self.assertEqual(code, 1)
                anchor = self.read_anchor(destination)
                self.assertEqual(anchor["status"], expected)
                self.assertFalse(anchor["exported"])
                self.assertEqual(len(anchor["semantic_units"]), 1)
                self.assertEqual(json.loads(destination.read_text())["semantic_units"], [])

    def test_failed_latest_attempt_does_not_reuse_earlier_candidate(self):
        code, _, destination = self.run_cli([output(), review(), LLMBackendError("test failure")])
        self.assertEqual(code, 1)
        anchor = self.read_anchor(destination)
        self.assertEqual(anchor["status"], "failed")
        self.assertEqual(anchor["semantic_units"], [])
        self.assertFalse(anchor["exported"])
        old = json.loads(destination.read_text())["anchor_runs"][0]["attempts"][0]
        self.assertTrue(old["extraction"]["semantic_units"])

    def test_interrupt_during_review_keeps_current_unaccepted_candidate(self):
        code, _, destination = self.run_cli([output(), KeyboardInterrupt()])
        self.assertEqual(code, 1)
        anchor = self.read_anchor(destination)
        self.assertEqual(anchor["status"], "interrupted")
        self.assertEqual(len(anchor["semantic_units"]), 1)
        self.assertFalse(anchor["exported"])

    def test_last_repeat_kept_but_all_repeats_required_for_export(self):
        final = output()
        final["semantic_units"][0]["requirement"]["body"]["args"]["body"]["name"] = "transmit"
        for first_review, exported, name in ((PASS, True, "accepted.json"),
                                             (review("unresolved"), False, "partial.json")):
            with self.subTest(exported=exported):
                code, _, destination = self.run_cli([output(), first_review, final, PASS],
                                                    "--repeat", 2, name=name)
                self.assertEqual(code, 0 if exported else 1)
                anchor = self.read_anchor(destination)
                self.assertEqual(anchor["repeat"], 2)
                self.assertEqual(anchor["status"], "accepted")
                self.assertEqual(anchor["exported"], exported)
                self.assertEqual(anchor["semantic_units"][0]["requirement"], final["semantic_units"][0]["requirement"])

    def test_resume_creates_new_anchor_files_and_preserves_previous_run(self):
        options = ("--repeat", 2, "--max-requests", 5)
        code, _, old = self.run_cli([output(), PASS, output(), LLMBackendError("test failure")],
                                   *options, name="old.json")
        self.assertEqual(code, 1)
        total_before, anchor_before = old.read_bytes(), self.anchor_path(old).read_bytes()
        code, backend, new = self.run_cli([PASS], *options, "--resume", old, name="new.json")
        self.assertEqual(code, 0)
        self.assertEqual(len(backend.requests), 1)
        self.assertTrue(self.read_anchor(new)["exported"])
        self.assertEqual(self.read_anchor(new)["repeat"], 2)
        self.assertEqual(old.read_bytes(), total_before)
        self.assertEqual(self.anchor_path(old).read_bytes(), anchor_before)

    def test_existing_anchor_directory_is_rejected_before_backend_creation(self):
        folder = self.root / "result.anchors"
        folder.mkdir()
        marker = folder / "keep.json"
        marker.write_text("previous run")
        with patch.object(runner, "load_llm_backend") as backend:
            code = runner.main([str(self.graph_path), "--all", "--output", str(self.root / "result.json")])
        self.assertEqual(code, 1)
        backend.assert_not_called()
        self.assertEqual(marker.read_text(), "previous run")
        self.assertFalse((self.root / "result.json").exists())


if __name__ == "__main__":
    unittest.main()
