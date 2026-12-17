"""Regression tests for the shared component-reference audit, using synthetic Word XML."""

import csv
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile


SCANNER = (Path(__file__).resolve().parents[1] / "plugins/mechanical-patent-workflow"
           / "skills/shensheng-patent-qa/scripts/audit_component_occurrences.py")
inspect = runpy.run_path(str(SCANNER))["inspect"]


def run(text):
    return f"<w:r><w:t>{text}</w:t></w:r>"


class ComponentReferenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.docx = Path(tmp.name) / "fixture.docx"
        self.config = {"components": [], "regions": [
            {"name": "实施方式", "start_paragraph": 1, "end_paragraph": 100, "mode": "required"}
        ]}

    def write(self, *paragraphs):
        body = "".join(f"<w:p>{xml}</w:p>" for xml in paragraphs)
        with ZipFile(self.docx, "w") as package:
            package.writestr("word/document.xml",
                             '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                             f"<w:body>{body}</w:body></w:document>")

    def test_no_dictionary_match_needed_in_any_section(self):
        sections = [("权利要求", "required"), ("实用新型内容", "forbidden"),
                    ("摘要", "optional"), ("附图说明", "exempt")]
        self.config["regions"] = [
            dict(name=name, mode=mode, start_paragraph=i, end_paragraph=i)
            for i, (name, mode) in enumerate(sections, 1)
        ]
        self.write(*(run("图示两") + run("者分离。") for _ in sections))
        report = inspect(self.docx, self.config)
        self.assertEqual(report["summary"]["component_reference_reviews"], len(sections))
        rows = report["component_reference_candidates"]
        self.assertEqual(len(rows), len(sections))
        for i, row in enumerate(rows, 1):
            self.assertEqual((row["paragraph"], row["source_paragraph"], row["section"]),
                             (i, i, sections[i - 1][0]))
            self.assertEqual((row["start"], row["end"], row["text"]), (2, 4, "两者"))
            self.assertIn("两者", row["context"])
            self.assertEqual(row["status"], "needs_review")

    def test_common_indirect_references(self):
        phrases = ["二者贴合", "其上设有槽", "与其配合", "该孔贯通", "各自的端面",
                   "其中一个设有孔", "前者固定", "后者滑动", "上述支座", "它们相连",
                   "该处连接", "此板设有加强筋", "彼此分离", "据此驱动", "前述底座"]
        self.write(*(run(s) for s in phrases))
        rows = inspect(self.docx, self.config)["component_reference_candidates"]
        self.assertEqual({r["paragraph"] for r in rows}, set(range(1, len(phrases) + 1)))
        for row in rows:
            self.assertEqual(row["text"], phrases[row["paragraph"] - 1][row["start"]:row["end"]])

    def test_conventions_and_non_referential_words(self):
        self.config["components"] = [{"name": "导向件", "number": "1"}]
        self.write(run("一种滑台，其特征在于，两个所述导向件（1）分别位于两侧。"),
                   run("本实用新型尤其适合其他工况，因此应该当场检查两个导向件1。"))
        report = inspect(self.docx, self.config)
        self.assertEqual(report["component_reference_candidates"], [])
        self.assertEqual(report["issues"], [])

    def test_only_visible_text_in_selected_revision(self):
        self.write('<w:del><w:r><w:delText>两者贴合。</w:delText></w:r></w:del>'
                   f'<w:ins>{run("滑块1与支座2贴合。")}</w:ins>')
        self.assertEqual(inspect(self.docx, self.config)["component_reference_candidates"], [])
        rows = inspect(self.docx, self.config, "rejected")["component_reference_candidates"]
        self.assertEqual([r["text"] for r in rows], ["两者"])

    def test_exception_is_local_and_preserves_number_checks(self):
        self.config["components"] = [{"name": "滑块", "number": "1"}, {"name": "支座", "number": "2"}]
        self.write(run("两者均为静态工况。滑块2与支座2相接，两者贴合。"))
        reason = "仅指两种试验工况。"
        item = dict(paragraph=1, start=0, text="两者", reason=reason)
        self.config["component_reference_exceptions"] = [item]
        report = inspect(self.docx, self.config)
        self.assertEqual(report["summary"]["component_reference_reviews"], 1)
        first, second = report["component_reference_candidates"]
        self.assertEqual((first["status"], first["exception_reason"]), ("accepted_exception", reason))
        self.assertEqual(second["status"], "needs_review")
        self.assertEqual([r["status"] for r in report["issues"]], ["wrong_label"])
        for invalid in ([dict(item, start=1)], [dict(item, text="二者")], [item, item], [dict(item, reason=" ")]):
            with self.subTest(exceptions=invalid), self.assertRaises(ValueError):
                inspect(self.docx, dict(self.config, component_reference_exceptions=invalid))

    def test_strict_cli_blocks_unresolved_references(self):
        config = self.docx.with_suffix(".json")
        config.write_text(json.dumps(self.config), encoding="utf-8")
        for phrase, count in [("两者贴合。", 1), ("滑块1与支座2贴合。", 0)]:
            self.write(run(phrase))
            result = subprocess.run(
                [sys.executable, str(SCANNER), str(self.docx), "--config", str(config),
                 "--output", str(self.docx.parent / "audit"), "--fail-on-issues"],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(result.returncode, count, result.stderr)
            self.assertEqual(json.loads(result.stdout)["component_reference_reviews"], count)
            with (self.docx.parent / "audit.references.csv").open(encoding="utf-8-sig") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual([r["text"] for r in rows], ["两者"] * count)
