"""Offline regression tests for RFCXML reference rendering and pinned rebuilds."""
from dataclasses import replace
import json
from pathlib import Path
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
# 从新位置加载对应阶段的脚本。
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/s1"))

import rebuild_and_audit_graph as rebuild
from graph_loader import load_graph_json
from graph_export_utils import write_graph_json
from reference_resolver import resolve_references

PARSER = rebuild.PARSER


class ReferenceRenderingTests(unittest.TestCase):
    def test_literal_rendering_cases(self):
        cases = [
            ('<li>See <xref target="RFC6891"/> and <xref target="RFC8914"/>; see <xref target="inside" derivedContent="Section 8.3"/>.</li>',
             'See RFC6891 and RFC8914; see Section 8.3.'),
            ('<li>As defined in <xref target="RFC9001" section="4.1.1" derivedContent="RFC9001"/>.</li>',
             'As defined in Section 4.1.1 of RFC9001.'),
            ('<t><xref target="RFC9001" section="4.1.1" sectionFormat="comma"/></t>',
             'RFC9001, Section 4.1.1'),
            ('<t><xref target="RFC9001" section="4.1.1" sectionFormat="parens"/></t>',
             'RFC9001 (Section 4.1.1)'),
            ('<t>Sections <xref target="RFC9001" section="4" sectionFormat="bare"/> and <xref target="RFC9001" section="5" sectionFormat="bare"/>.</t>',
             'Sections 4 and 5.'),
            ('<t>Section <xref target="QUIC-TLS" section="5.8" sectionFormat="bare">"Retry <em>Packet</em> Integrity"</xref>.</t>',
             'Section 5.8 ("Retry Packet Integrity").'),
            ('<t><em>See <xref target="RFC9001" section="4.1.1">TLS</xref></em>; done.</t>',
             'See Section 4.1.1 of TLS; done.'),
            ('<t><xref target="local" derivedContent="Section 8.3"/></t>', 'Section 8.3'),
            ('<t><xref target="local" format="counter" derivedContent="8.3"/></t>', '8.3'),
            ('<t><xref target="local" format="title" derivedContent="Security"/></t>', 'Security'),
            ('<t><xref target="RFC9001" format="none">custom text</xref></t>', 'custom text'),
            ('<t>left<xref target="RFC9001" format="none"/>right</t>', 'leftright'),
            ('<t><xref target="RFC9001" format="none" section="4"/></t>', 'Section 4'),
        ]
        for xml, expected in cases:
            with self.subTest(xml=xml):
                element = ET.fromstring(xml)
                actual = PARSER._extract_list_item_text(element) if element.tag == 'li' else PARSER._extract_text(element)
                self.assertEqual(actual, expected)

    def test_invalid_section_format_is_not_silently_dropped(self):
        with self.assertRaisesRegex(ValueError, 'sectionFormat'):
            PARSER._extract_text(ET.fromstring('<xref target="RFC9001" section="4" sectionFormat="mystery"/>'))

    def source_graph(self, directory):
        first = directory / 'rfc123.xml'
        second = directory / 'rfc456.xml'
        first.write_text('''<rfc number="123"><front><title>Test RFC</title></front><middle>
<section anchor="main" pn="section-1"><name>Main</name>
<t pn="section-1-1"><bcp14>MUST</bcp14> read <em><xref target="RFC456" section="3.2"/></em>; then <bcp14>MUST NOT</bcp14> skip.</t>
<ul pn="section-1-2"><li pn="section-1-2.1">See <xref target="RFC456" section="3.2"/> and <xref target="RFC456" section="3.2"/>; <bcp14>SHOULD</bcp14> follow.</li></ul>
<t pn="section-1-3">See <xref target="main" derivedContent="Section 1"/>.</t>
<t pn="section-1-4">No visible text<xref target="RFC456" format="none"/>.</t>
</section></middle></rfc>''')
        second.write_text('''<rfc number="456"><front><title>Target</title></front><middle>
<section pn="section-3"><name>Third</name><section pn="section-3.2"><name>Detail</name><t pn="section-3.2-1">Body.</t></section></section>
</middle></rfc>''')
        graph = PARSER.parse_rfc_files([first, second])
        resolve_references(graph)
        return graph

    def test_body_reference_metadata_offsets_resolution_and_roundtrip(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            baseline = self.source_graph(folder)
            graph, scanners, warnings = rebuild.rebuild(baseline)
            self.assertFalse(warnings)
            body = graph.blocks['RFC123:section-1-1'].text
            self.assertEqual(body, 'MUST read Section 3.2 of RFC456; then MUST NOT skip.')
            reference = graph.references['RFC123:section-1-1:R1']
            self.assertEqual(reference.display_text, 'Section 3.2 of RFC456')
            self.assertEqual(reference.raw_target, 'RFC456')
            self.assertEqual(reference.target_section, '3.2')
            self.assertEqual(reference.resolved_target_id, 'RFC456:section-3.2')
            for anchor in graph.anchors.values():
                text = graph.blocks[anchor.block_id].text
                self.assertEqual(text[anchor.start_offset:anchor.end_offset], anchor.keyword.value.replace('_', ' '))
            audit = rebuild.audit_references(graph, scanners)
            self.assertEqual(audit['errors'], [])
            self.assertEqual(audit['checked_references'], 5)
            self.assertFalse(audit['outside_block_coverage'])
            file = folder / 'graph.json'
            write_graph_json(graph, file)
            self.assertEqual(load_graph_json(file), graph)

    def test_audit_catches_missing_occurrences_wrong_display_and_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            graph, scanners, _ = rebuild.rebuild(self.source_graph(Path(directory)))
            bid = 'RFC123:section-1-2.1'
            graph.blocks[bid] = replace(graph.blocks[bid], text='See Section 3.2 of RFC456; SHOULD follow.')
            rid = 'RFC123:section-1-1:R1'
            graph.references[rid] = replace(graph.references[rid], display_text='RFC456', target_section='9')
            reasons = [e['reason'] for e in rebuild.audit_references(graph, scanners)['errors']]
            self.assertIn('display differs from XML layout', reasons)
            self.assertIn('source metadata mismatch: target_section', reasons)
            self.assertIn('reference display missing/repeated occurrence lost in body', reasons)

    def test_structural_audit_rejects_removed_record_and_stale_anchor(self):
        with tempfile.TemporaryDirectory() as directory:
            before = self.source_graph(Path(directory))
            after, _, _ = rebuild.rebuild(before)
            aid = next(iter(after.anchors))
            after.anchors[aid] = replace(after.anchors[aid], start_offset=1)
            del after.references[next(iter(after.references))]
            errors = rebuild.structural_audit(before, after, rebuild.diff_graphs(before, after))
            self.assertTrue(any('ID set' in e for e in errors))
            self.assertTrue(any('anchor offset' in e for e in errors))

    def capture(self, folder):
        graph = self.source_graph(folder)
        baseline = folder / 'baseline.json'
        write_graph_json(graph, baseline)
        capture = folder / 'capture'
        capture.mkdir()
        before = capture / 'document-graph.json'
        write_graph_json(graph, before)
        (capture / 'rfc-parser.py').write_bytes(rebuild.PARSER_PATH.read_bytes())
        (capture / 'warnings.json').write_text('[]')
        rebuild.write_new(capture / 'manifest.json', {
            'baseline_sha256': rebuild.sha(baseline), 'graph_sha256': rebuild.sha(before),
            'parser_sha256': rebuild.sha(rebuild.PARSER_PATH), 'sources': rebuild.check_sources(graph),
            'warnings_sha256': rebuild.sha(capture / 'warnings.json'),
            'support_sha256': {p: rebuild.sha(ROOT / p) for p in rebuild.SUPPORT}})
        return baseline, before

    def test_cli_complete_rebuild_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            baseline, before = self.capture(folder)
            destination = folder / 'rebuilt'
            args = ['--baseline', str(baseline), '--before-fix', str(before), '--output-dir', str(destination)]
            self.assertEqual(rebuild.main(args), 0)
            result = json.loads((destination / 'validation.json').read_text())
            self.assertTrue(result['reference_repair_passed'])
            self.assertFalse(result['s2_run'])
            self.assertFalse(result['s3_run'])
            original = rebuild.sha(destination / 'document-graph.json')
            with self.assertRaisesRegex(ValueError, 'already exists'):
                rebuild.main(args)
            self.assertEqual(rebuild.sha(destination / 'document-graph.json'), original)

    def test_legacy_support_path_keeps_hash_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            baseline, before = self.capture(Path(directory))
            manifest_path = before.parent / 'manifest.json'
            manifest = json.loads(manifest_path.read_text())
            current = 'scripts/s1/graph_export_utils.py'
            legacy = 'scripts/rfc_graph_exporter.py'
            hashes = manifest['support_sha256']
            hashes[legacy] = hashes.pop(current)
            manifest_path.write_text(json.dumps(manifest))
            graph = load_graph_json(baseline)
            rebuild.verify_capture(baseline, before, graph, load_graph_json(before))
            hashes[legacy] = '0' * 64
            manifest_path.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, 'support implementation changed'):
                rebuild.verify_capture(baseline, before, graph, load_graph_json(before))

    def test_changed_source_and_tampered_capture_rejected_before_output(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            baseline, before = self.capture(folder)
            args = ['--baseline', str(baseline), '--before-fix', str(before), '--output-dir', str(folder / 'output')]
            path = folder / 'rfc123.xml'
            content = path.read_bytes()
            path.write_bytes(content + b'\n')
            with self.assertRaisesRegex(ValueError, 'changed local source'):
                rebuild.main(args)
            self.assertFalse((folder / 'output').exists())
            path.write_bytes(content)
            with (before.parent / 'rfc-parser.py').open('a') as stream:
                stream.write('\n# changed\n')
            with self.assertRaisesRegex(ValueError, 'snapshot hash mismatch'):
                rebuild.main(args)
            self.assertFalse((folder / 'output').exists())


if __name__ == '__main__':
    unittest.main()
