# -*- coding: utf-8 -*-
"""失败批量分流（triage）测试：触发阈值、分类校验、检查与渲染。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qa_skill_common import triage as T  # noqa: E402


def _coverage(*statuses):
    return {"schema_version": 1, "cases": [
        {"id": f"TC-{i}", "priority": "P1", "module": "M", "title": f"t{i}", "status": s,
         "evidence_ids": [], "note": ""}
        for i, s in enumerate(statuses, 1)]}


class TriageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run_dir = Path(self.tmp.name) / "run"
        self.run_dir.mkdir()

    def _write(self, coverage):
        (self.run_dir / "coverage.json").write_text(
            json.dumps(coverage, ensure_ascii=False), encoding="utf-8")

    def test_below_threshold_does_not_write(self):
        self._write(_coverage("失败", "失败", "通过"))
        result = T.init_triage(self.run_dir)
        self.assertFalse(result["triggered"])
        self.assertFalse(T.triage_path(self.run_dir).exists())

    def test_init_lists_failed_and_renders_markdown(self):
        self._write(_coverage("失败", "通过", "失败", "失败"))
        result = T.init_triage(self.run_dir)
        self.assertTrue(result["triggered"])
        self.assertEqual(result["failed"], 3)
        items = T.load_triage(self.run_dir)["items"]
        self.assertEqual([item["case_id"] for item in items], ["TC-1", "TC-3", "TC-4"])
        self.assertTrue(list(self.run_dir.glob("triage_*.md")))

    def test_class_a_needs_running_evidence_and_s_review(self):
        self._write(_coverage("失败", "失败", "失败"))
        T.init_triage(self.run_dir)
        bad = T.set_classification(self.run_dir, "TC-1", cls="A")
        self.assertFalse(bad["ok"])
        self.assertTrue(any("E3/E4" in e for e in bad["errors"]))
        ok = T.set_classification(self.run_dir, "TC-1", cls="A", level="E3",
                                  evidence_source="ui", s_review="复现 2/3",
                                  disposition="提缺陷")
        self.assertTrue(ok["ok"])
        item = ok["item"]
        self.assertEqual(item["class"], "A")
        self.assertEqual(item["evidence"]["level"], "E3")

    def test_class_b1_needs_basis_and_c_needs_retest(self):
        self._write(_coverage("失败", "失败", "失败"))
        T.init_triage(self.run_dir)
        self.assertFalse(T.set_classification(self.run_dir, "TC-1", cls="B1")["ok"])
        self.assertTrue(T.set_classification(self.run_dir, "TC-1", cls="B1",
                                             basis="需求 v3 删除该字段")["ok"])
        self.assertFalse(T.set_classification(self.run_dir, "TC-2", cls="C")["ok"])
        self.assertTrue(T.set_classification(self.run_dir, "TC-2", cls="C",
                                             retest="原步骤 1-3")["ok"])

    def test_check_blocks_unresolved_in_strict(self):
        self._write(_coverage("失败", "通过", "通过"))
        self._write(_coverage("失败", "失败", "失败"))
        T.init_triage(self.run_dir)
        loose = T.check_triage(self.run_dir)
        self.assertTrue(loose["ok"])
        self.assertEqual(loose["summary"]["unresolved"], 3)
        strict = T.check_triage(self.run_dir, strict=True)
        self.assertFalse(strict["ok"])
        self.assertTrue(any("未定性" in e for e in strict["errors"]))

    def test_render_after_classification_has_label(self):
        self._write(_coverage("失败", "失败", "失败"))
        T.init_triage(self.run_dir)
        T.set_classification(self.run_dir, "TC-1", cls="B1", basis="环境变更")
        T.render_triage(self.run_dir)
        text = sorted(self.run_dir.glob("triage_*.md"))[-1].read_text(encoding="utf-8")
        self.assertIn("需求/环境已变更", text)


if __name__ == "__main__":
    unittest.main()
