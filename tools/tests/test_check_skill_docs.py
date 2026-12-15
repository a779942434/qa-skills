#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check_skill_docs.py 新契约锚点的回归测试。"""
from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOL = Path(__file__).resolve().parent.parent / "check_skill_docs.py"


def load_tool():
    spec = importlib.util.spec_from_file_location("check_skill_docs", TOOL)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(mod)
    return mod


class GenerateContractTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.tool = load_tool()

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_generic_contract_anchors_fail(self):
        skill = self.root / "SKILL.md"
        model = self.root / "model.md"
        validator = self.root / "validate_cases.py"
        packs = self.root / "domain-packs"
        skill.write_text("12 视角\n", encoding="utf-8")
        model.write_text("case_schema_version\n", encoding="utf-8")
        validator.write_text("print('ok')\n", encoding="utf-8")
        packs.mkdir()
        with mock.patch.multiple(
            self.tool,
            ROOT=self.root,
            GENERATE_SKILL=skill,
            GENERATE_MODEL=model,
            GENERATE_VALIDATOR=validator,
            DOMAIN_PACKS=packs,
        ):
            problems = self.tool.check_generate_contract()
        joined = "\n".join(problems)
        self.assertIn("validate_cases.py", joined)
        self.assertIn("history_impact", joined)
        self.assertIn("adversarial_candidates", joined)


if __name__ == "__main__":
    unittest.main()
