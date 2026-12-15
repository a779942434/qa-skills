# -*- coding: utf-8 -*-
"""需求引用展示层：正文为主、R-xx 仅作追溯。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qa_skill_common.requirement_refs import (  # noqa: E402
    format_requirement_references,
    has_requirement_quote,
    normalize_refs,
)


class RequirementRefsTest(unittest.TestCase):
    def test_same_quote_is_grouped_and_order_is_stable(self):
        reqs = [
            {"id": "R-01", "quote": "同组数量必须一致"},
            {"id": "R-02", "quote": "同组数量必须一致"},
            {"id": "R-03", "quote": "必须全量排产"},
        ]
        self.assertEqual(
            format_requirement_references(["R-01", "R-02", "R-03"], reqs),
            "同组数量必须一致（R-01、R-02）；必须全量排产（R-03）",
        )

    def test_missing_quote_and_unknown_ref_fall_back_without_inventing(self):
        reqs = [{"id": "R-01", "quote": "数量必须大于\n0"}]
        self.assertEqual(
            format_requirement_references(["R-01", "R-99"], reqs),
            "数量必须大于 0（R-01）；R-99",
        )
        self.assertFalse(has_requirement_quote(["R-99"], reqs))

    def test_no_contract_keeps_raw_refs(self):
        self.assertEqual(format_requirement_references(["R-01", "R-01"]), "R-01")
        self.assertEqual(normalize_refs("R-01"), ["R-01"])


if __name__ == "__main__":
    unittest.main()
