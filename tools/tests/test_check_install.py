#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check_install.py 的回归测试：独立脚本技能不误要求内置公共包。"""
from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path

TOOL = Path(__file__).resolve().parent.parent / "check_install.py"


def load_tool():
    spec = importlib.util.spec_from_file_location("check_install", TOOL)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(mod)
    return mod


class CheckInstallTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.tool = load_tool()

    def tearDown(self):
        self.tmp.cleanup()

    def test_independent_validator_skill_passes_without_common_package(self):
        skill = self.root / "generate-manufacturing-test-cases"
        (skill / "scripts").mkdir(parents=True)
        (skill / "SKILL.md").write_text("---\nname: generate\n---\n", encoding="utf-8")
        (skill / "scripts/validate_cases.py").write_text(
            "import argparse\nap=argparse.ArgumentParser()\nap.parse_args()\n", encoding="utf-8"
        )
        problems = self.tool.check_root(self.root, strict=False)
        self.assertEqual(problems, [])

    def test_missing_validator_entry_fails(self):
        skill = self.root / "generate-manufacturing-test-cases"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("---\nname: generate\n---\n", encoding="utf-8")
        problems = self.tool.check_root(self.root, strict=False)
        self.assertTrue(any("缺少入口 scripts/validate_cases.py" in p for p in problems), problems)


if __name__ == "__main__":
    unittest.main()
