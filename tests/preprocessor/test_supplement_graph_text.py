"""TXT 旧格式与图快照补全的离线回归测试，不读取网络或真实实验输出。"""

import sys as _sys
from pathlib import Path as _Path
_TEST_ROOT = _Path(__file__).resolve().parents[2]
for _folder in ("src", "src/requirement-extraction", "src/retrieval", "src/rfc-preprocessor", "src/s3", "src/formal-synthesis", "scripts"):
    _sys.path.insert(0, str(_TEST_ROOT / _folder))


import copy
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
# 从新位置加载对应阶段的脚本。
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/s1"))

import supplement_text_sections as tool
from data_models import Reference, ReferenceResolutionStatus


class SupplementTests(unittest.TestCase):
    def source(self, directory):
        path = Path(directory) / "rfc123.txt"
        path.write_text(
            "   1.  Indented contents entry\n\n"
            "1. OLD HEADING\nBody one.\n\n"
            "1.1. Old subsection\nBody two.\n\n"
            "2.  Modern heading\nBody three.\n\n"
            "Appendix A.  Appendix\nAppendix body.\n\n"
            "A.1.  Detail\nDetail body.\n", encoding="utf-8")
        return path

    def test_old_and_new_headings_without_indented_contents(self):
        with tempfile.TemporaryDirectory() as directory:
            graph = tool.parser_module.parse_rfc_file(self.source(directory))
            self.assertEqual(len(graph.sections), 5)
            self.assertEqual(graph.sections["RFC123:section-1"].title, "OLD HEADING")
            self.assertEqual(graph.sections["RFC123:section-1.1"].parent_section_id,
                             "RFC123:section-1")
            self.assertEqual(graph.blocks["RFC123:section-1.1-1"].text, "Body two.")
            self.assertEqual(graph.sections["RFC123:section-appendix.a.1"].parent_section_id,
                             "RFC123:section-appendix.a")

    def test_supplement_preserves_records_and_resolves_section_reference(self):
        with tempfile.TemporaryDirectory() as directory:
            graph = tool.parser_module.parse_rfc_file(self.source(directory))
            graph.sections.clear()
            graph.blocks.clear()
            graph.references["ref"] = Reference(
                id="ref", source_block_id="RFC123:section-1-1", raw_target="RFC123",
                target_section="1.1")
            documents, anchors = copy.deepcopy(graph.documents), copy.deepcopy(graph.anchors)
            added = tool.supplement(graph, ["RFC123"])
            self.assertEqual(added["RFC123"], {"sections": 5, "blocks": 5})
            self.assertEqual(graph.documents, documents)
            self.assertEqual(graph.anchors, anchors)
            self.assertEqual(graph.references["ref"].resolution_status,
                             ReferenceResolutionStatus.RESOLVED)
            self.assertEqual(graph.references["ref"].resolved_target_id, "RFC123:section-1.1")
            with self.assertRaisesRegex(ValueError, "already has structure"):
                tool.supplement(graph, ["RFC123"])

    def test_changed_source_rejected_without_mutating_graph(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.source(directory)
            graph = tool.parser_module.parse_rfc_file(path)
            graph.sections.clear()
            graph.blocks.clear()
            before = copy.deepcopy(graph)
            path.write_text("1. Changed\nDifferent source.\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "differs from snapshot"):
                tool.supplement(graph, ["RFC123"])
            self.assertEqual(graph, before)

    def test_cli_never_overwrites_existing_output(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "existing.json"
            output.write_text("keep", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "output already exists"):
                tool.main(["missing.json", "--document-id", "RFC123", "--output", str(output)])
            self.assertEqual(output.read_text(), "keep")


if __name__ == "__main__":
    unittest.main()
