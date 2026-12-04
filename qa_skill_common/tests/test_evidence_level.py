# -*- coding: utf-8 -*-
"""证据分级（E0-E4）与缺陷运行证据闸门测试。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qa_skill_common import run_package as RP  # noqa: E402
from qa_skill_common.phase_runner import RunState  # noqa: E402


class EvidenceLevelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run_dir = Path(self.tmp.name) / "run"
        RP.init_run_package(self.run_dir, "示例功能", mode="standard", requirements=["R-01"])
        state = RunState.load_or_create(self.run_dir, "R1", "示例功能")
        state.mark_cleanup("clean")

    def _defect(self, evidence_id):
        return {
            "id": "BUG-01", "title": "生成后数量偏差", "classification": "implementation_defect",
            "confidence": "high", "severity_local": "P1", "requirement_refs": ["R-01"],
            "evidence_ids": [evidence_id], "evidence_channels": ["doc"],
            "reproducibility": "2/2", "environment": "test", "expected": "x",
            "actual": "y", "steps": "1", "status": "ready",
        }

    def test_default_level_by_type(self):
        self.assertEqual(RP.normalize_evidence_level("", "ui"), "E3")
        self.assertEqual(RP.normalize_evidence_level("", "api"), "E3")
        self.assertEqual(RP.normalize_evidence_level("", "code"), "E2")
        self.assertEqual(RP.normalize_evidence_level("", "doc"), "E1")
        self.assertEqual(RP.normalize_evidence_level("", "user"), "E0")
        self.assertEqual(RP.normalize_evidence_level("e4", ""), "E4")
        self.assertEqual(RP.normalize_evidence_level("E9", "ui"), "E3")

    def test_legacy_evidence_without_level_infers_type(self):
        item = {"type": "code", "path": "a.py"}
        self.assertEqual(RP.evidence_level_of(item), "E2")

    def test_add_evidence_records_level_and_source_ref(self):
        shot = self.run_dir / "evidence" / "doc.md"
        shot.write_text("需求 v3", encoding="utf-8")
        item = RP.add_evidence(self.run_dir, shot, defect_id="BUG-01", source="doc",
                               source_ref="需求 v3 第 2 节")
        self.assertEqual(item["level"], "E1")
        self.assertEqual(item["source_ref"], "需求 v3 第 2 节")
        explicit = RP.add_evidence(self.run_dir, shot, defect_id="BUG-01", source="doc",
                                   level="E3", source_ref="截图复现")
        self.assertEqual(explicit["level"], "E3")

    def test_doc_only_defect_is_warning_then_strict_error(self):
        doc = self.run_dir / "evidence" / "req.md"
        doc.write_text("需求", encoding="utf-8")
        ev = RP.add_evidence(self.run_dir, doc, defect_id="BUG-01", source="doc")
        (self.run_dir / "defects.json").write_text(json.dumps(
            {"schema_version": 1, "defects": [self._defect(ev["id"])]}, ensure_ascii=False),
            encoding="utf-8")
        (self.run_dir / "judgements.jsonl").write_text(
            json.dumps({"kind": "verdict", "ok": True}) + "\n", encoding="utf-8")
        loose = RP.audit_run_package(self.run_dir, strict=False)
        self.assertTrue(any("缺少 E3/E4 运行证据" in w for w in loose["warnings"]), loose)
        strict = RP.audit_run_package(self.run_dir, strict=True)
        self.assertFalse(strict["ok"])
        self.assertTrue(any("缺少 E3/E4 运行证据" in e for e in strict["errors"]), strict)
        self.assertEqual(strict["summary"]["evidence_by_level"]["E1"], 1)

    def test_running_evidence_satisfies_gate(self):
        shot = self.run_dir / "evidence" / "shot.png"
        shot.write_bytes(b"png")
        ev = RP.add_evidence(self.run_dir, shot, defect_id="BUG-01", source="ui",
                             source_ref="分单页截图")
        (self.run_dir / "defects.json").write_text(json.dumps(
            {"schema_version": 1, "defects": [self._defect(ev["id"])]}, ensure_ascii=False),
            encoding="utf-8")
        audit = RP.audit_run_package(self.run_dir, strict=False)
        self.assertFalse(any("缺少 E3/E4" in msg
                             for msg in audit["errors"] + audit["warnings"]), audit)


if __name__ == "__main__":
    unittest.main()
