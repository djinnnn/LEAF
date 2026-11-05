"""修正实验入口的离线契约测试；模拟通过不证明真实候选语义正确。"""

import sys as _sys
from pathlib import Path as _Path
_TEST_ROOT = _Path(__file__).resolve().parents[2]
for _folder in ("src", "src/requirement-extraction", "src/retrieval", "src/rfc-preprocessor", "src/s3", "src/formal-synthesis", "scripts"):
    _sys.path.insert(0, str(_TEST_ROOT / _folder))


import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_structured_requirement_agent import FakeBackend, graph_fixture, output, SOURCE
from structured_requirement_agent import StructuredRequirementAgent
from structured_requirement_pipeline import StructuredRequirementReviewer
from retrieval_tools import GraphRetriever
from review_statistics import candidate_sha256

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
# 从新位置加载对应阶段的脚本。
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/s2"))

import repair_requirements as cli

PASS = {'decision': 'pass', 'issues': []}
REVISE = {'decision': 'revise', 'issues': [{
    'target_path': '/semantic_units/0/requirement',
    'evidence': [{'source_id': 'RFC1:b', 'quote': SOURCE}],
    'problem': 'REPAIR_FEEDBACK_ONLY: inspect participant identity against source.',
}]}


class RepairCLITests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.graph = graph_fixture()
        self.anchor = self.graph.anchors['RFC1:b:A1']
        retriever = GraphRetriever(self.graph)
        self.units = StructuredRequirementAgent(backend=FakeBackend([output()]),
            retriever=retriever).extract(self.anchor, trace=[])['semantic_units']
        self.source, self.cases = self.root/'source.json', self.root/'cases.json'
        self.source.write_text('{}'); self.cases.write_text('{}')
        self.metadata = {'source_graph': 'test-graph', 'source_graph_sha256': 'graph-hash'}
        self.prompt_hash = StructuredRequirementReviewer(backend=None, retriever=retriever).prompt_sha256
        self.baseline = self.root/'baseline.json'
        self.baseline.write_text(json.dumps({'snapshots': [], 'dependency_fingerprints': [],
            'review_prompt_sha256': self.prompt_hash,
            'test_plan': {'requested_model': 'fake', 'schema_mode': 'json_object'}}))
        self.review = self.root/'review.json'
        self.review_data = {'source_s2_sha256': cli.file_hash(self.source),
            'source_graph_sha256': 'graph-hash', 'cases_sha256': cli.file_hash(self.cases),
            'review_prompt_sha256': self.prompt_hash, 'reviews': [{
                'anchor_id': self.anchor.id, 'status': 'reviewed',
                'candidate_sha256': candidate_sha256(self.units), 'report': REVISE,
                'review_trace': []}]}
        self.review.write_text(json.dumps(self.review_data))
        self.config = self.root/'config.toml'; self.config.write_text('provider="fake"\n')
        self.destination = self.root/'output'
        self.args = [str(self.source), '--cases', str(self.cases), '--review', str(self.review),
            '--baseline', str(self.baseline), '--config', str(self.config),
            '--output-dir', str(self.destination)]

    def run_cli(self, responses, extra=()):
        self.backend = FakeBackend(responses)
        self.backend.model, self.backend.schema_mode = 'fake', 'json_object'
        prepared = (self.metadata, {}, self.graph, [({}, self.anchor, self.units, [], PASS)])
        with patch.object(cli, 'load_cases', return_value=prepared), \
             patch.object(cli, 'load_llm_backend', return_value=self.backend):
            return cli.main(self.args + list(extra))

    def result(self):
        return json.loads((self.destination/'results.json').read_text())

    def test_feedback_only_reaches_extractor_and_inputs_unchanged(self):
        before = self.review.read_bytes()
        self.assertEqual(self.run_cli([output(), PASS]), 0)
        extraction = json.loads(self.backend.requests[0][0][1].content)
        recheck = json.loads(self.backend.requests[1][0][1].content)
        self.assertEqual(extraction['repair_request']['review'], REVISE)
        self.assertNotIn('REPAIR_FEEDBACK_ONLY', json.dumps(recheck))
        self.assertNotIn('repair_request', recheck)
        result = self.result()
        self.assertEqual(result['review_statistics']['completed_reviews'], 1)
        self.assertIsNone(result['review_statistics']['reference_exact_agreement']['value'])
        self.assertEqual(self.review.read_bytes(), before)
        self.assertTrue((self.destination/'summary.csv').exists())
        with self.assertRaises(ValueError):
            self.run_cli([])

    def test_two_repairs_are_bounded_and_keep_history(self):
        self.assertEqual(self.run_cli([output(), REVISE, output(), REVISE]), 1)
        result = self.result()
        self.assertEqual(result['anchor_runs'][0]['status'], 'needs_revision')
        self.assertEqual(result['review_statistics']['completed_reviews'], 2)
        self.assertEqual(result['semantic_units'], [])
        second = json.loads(self.backend.requests[2][0][1].content)['repair_request']
        self.assertEqual(len(second['history']), 1)
        self.assertEqual(len(self.backend.requests), 4)

    def test_budget_failure_keeps_extraction_and_not_counted_as_rejection(self):
        self.assertEqual(self.run_cli([output()], ['--max-requests', '1']), 1)
        result = self.result()
        self.assertIn('extraction', result['anchor_runs'][0]['attempts'][0])
        self.assertEqual(result['anchor_runs'][0]['status'], 'failed')
        self.assertEqual(result['review_statistics']['completed_reviews'], 0)
        self.assertIsNone(result['review_statistics']['review_pass_rate']['value'])

    def test_wrong_source_binding_stops_before_backend(self):
        self.review_data['source_s2_sha256'] = 'wrong'
        self.review.write_text(json.dumps(self.review_data))
        with self.assertRaisesRegex(ValueError, 'mismatch'):
            self.run_cli([])
        self.assertEqual(self.backend.requests, [])
        self.assertFalse(self.destination.exists())

    def test_adjudication_does_not_overwrite_original_pass(self):
        self.review_data['reviews'][0]['report'] = PASS
        self.review.write_text(json.dumps(self.review_data))
        path = self.root/'adjudication.json'
        path.write_text(json.dumps({'source_review_sha256': cli.file_hash(self.review),
            'frozen_review_prompt_sha256': self.prompt_hash, 'adjudicated_decision': 'revise',
            'anchor_id': self.anchor.id, 'candidate_sha256': candidate_sha256(self.units),
            'adjudication_origin': 'assistant_source_audit',
            'candidate_paths': ['/semantic_units/0/requirement'],
            'source_evidence': {'source_id': 'RFC1:b', 'quote': SOURCE},
            'reasoning': ['Source-grounded adjudication feedback.']}))
        self.assertEqual(self.run_cli([output(), PASS], ['--adjudication', str(path)]), 0)
        record = self.result()['anchor_runs'][0]
        self.assertEqual(record['original_review'], PASS)
        self.assertEqual(record['input_feedback']['decision'], 'revise')
        self.assertEqual(record['feedback_origin'], 'assistant_source_audit')
        self.assertEqual(self.result()['review_statistics']['completed_reviews'], 1)


if __name__ == '__main__':
    unittest.main()
