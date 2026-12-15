# -*- coding: utf-8 -*-
"""测试报告 / 缺陷报告的需求正文渲染测试。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qa_skill_common import bug_report_schema  # noqa: E402
from qa_skill_common.report_gen import gen_bug, gen_report  # noqa: E402


class ReportRequirementTextTest(unittest.TestCase):
    def fill(self, **kwargs):
        defaults = dict(meta={"功能": "数量校验", "环境": "test"},
                        cases=[], problems=[], uncovered=[], evidence=[])
        defaults.update(kwargs)
        return defaults

    def test_test_report_uses_requirement_body_not_only_r_id(self):
        cases = [{
            "id": "TC-01", "需求点": ["R-01"], "模块": "校验",
            "结果": "通过", "阻塞类型": "", "证据": "shot.png",
        }]
        text = gen_report(
            **self.fill(cases=cases),
            requirements=[{"id": "R-01", "quote": "数量必须大于 0"}],
        )
        self.assertIn("| 用例ID | 需求引用 | 模块 | 结果 | 阻塞类型 | 证据 |", text)
        self.assertIn("数量必须大于 0（R-01）", text)

    def test_test_report_escapes_pipe_and_supports_multiple_refs(self):
        cases = [{"id": "TC-01", "requirement_refs": ["R-01", "R-02"],
                  "模块": "查询", "结果": "通过", "证据": ""}]
        text = gen_report(
            **self.fill(cases=cases),
            requirements=[
                {"id": "R-01", "quote": "名称=A|B"},
                {"id": "R-02", "quote": "结果保持"},
            ],
        )
        self.assertIn("名称=A\\|B（R-01）；结果保持（R-02）", text)

    def test_defect_report_uses_requirement_body_and_related_cases(self):
        bugs = [{
            "编号": "BUG-01", "标题": "数量未校验", "严重程度": "一般",
            "需求引用": "R-01", "requirement_refs": ["R-01"],
            "case_ids": ["TC-01", "TC-02"],
        }]
        text = gen_bug(
            {"功能": "数量校验", "环境": "test"}, bugs,
            requirements=[{"id": "R-01", "quote": "数量必须大于 0"}],
        )
        self.assertIn("- 需求引用：数量必须大于 0（R-01）", text)
        self.assertIn("- 关联用例：TC-01、TC-02", text)
        parsed = bug_report_schema.parse(text)
        self.assertFalse(parsed["errors"], parsed)
        self.assertEqual(parsed["bugs"][0]["fields"]["关联用例"], "TC-01、TC-02")

    def test_explicit_requirement_ref_text_wins(self):
        bugs = [{
            "编号": "BUG-02", "标题": "特殊摘要", "严重程度": "一般",
            "requirement_ref_text": "产品确认后的需求摘要",
            "requirement_refs": ["R-01"],
        }]
        text = gen_bug(
            {"功能": "数量校验", "环境": "test"}, bugs,
            requirements=[{"id": "R-01", "quote": "原始需求正文"}],
        )
        self.assertIn("- 需求引用：产品确认后的需求摘要", text)
        self.assertNotIn("原始需求正文", text)


if __name__ == "__main__":
    unittest.main()
