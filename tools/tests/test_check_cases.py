#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/check_cases.py 的回归测试：闸门只拦机械可判的问题，不误伤历史写法。"""
from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path

TOOL = Path(__file__).resolve().parent.parent / "check_cases.py"


def load_tool():
    spec = importlib.util.spec_from_file_location("check_cases", TOOL)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(mod)
    return mod


HEAD = """# 用例

| 需求点 | 原文引用 | 出处 |
| --- | --- | --- |
| R-01 | 支持保存 | #1 |
| R-02 | 支持批量 | #2 |

| 用例ID | 需求点 | 优先级 | 测试模块 | 测试点 | 前置条件 | 操作步骤 | 预期结果 |
| --- | --- | --- | --- | --- | --- | --- | --- |
"""


class CheckCasesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.tool = load_tool()

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, text: str) -> Path:
        p = self.root / "cases.md"
        p.write_text(text, encoding="utf-8")
        return p

    def check(self, text: str, strict: bool = False) -> dict:
        return self.tool.check_file(self.write(text), strict=strict)

    def test_clean_file_passes(self):
        text = HEAD + "| TC-A-001 | R-01 | P0 | 保存 | 正常保存 | 已登录 | 1.点保存 | 提示保存成功，列表出现新记录 |\n" \
            + "\n| 需求点 | 用例 |\n| --- | --- |\n| R-01 | TC-A-001 |\n"
        result = self.check(text)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["cases"], 1)

    def test_placeholder_vague_and_duplicate(self):
        text = HEAD + "| TC-A-001 | R-01 | P0 | 保存 | 填写{xxx} | 已登录 | 1.点保存 | 正常 |\n" \
            + "| TC-A-001 | R-02 | P1 | 保存 | 空步骤 | 已登录 |  | 无异常 |\n"
        errors = "\n".join(self.check(text)["errors"])
        self.assertIn("占位符", errors)
        self.assertIn("不可判定", errors)
        self.assertIn("重复", errors)
        self.assertIn("步骤为空", errors)

    def test_column_mismatch_is_reported_and_row_skipped(self):
        text = HEAD + "| TC-A-001 | R-01 | P0 | 保存 | 含|竖线 | 已登录 | 1.点保存 | 成功提示 |\n"
        result = self.check(text)
        self.assertTrue(any("列数与表头不一致" in e for e in result["errors"]), result)
        self.assertFalse(any("不可判定" in e for e in result["errors"]), result)

    def test_escaped_pipe_keeps_columns(self):
        text = HEAD + "| TC-A-001 | R-01 | P0 | 保存 | 组织=A\\|B | 已登录 | 1.点保存 | 提示保存成功 |\n"
        result = self.check(text)
        self.assertEqual(result["errors"], [], result)
        self.assertEqual(result["cases"], 1)

    def test_async_expectation_without_deadline_warns(self):
        text = HEAD + "| TC-A-001 | R-01 | P0 | 导出 | 异步导出 | 已登录 | 1.点导出 | 文件生成并可下载 |\n"
        self.assertTrue(any("时限" in w for w in self.check(text)["warnings"]))
        text2 = HEAD + "| TC-A-001 | R-01 | P0 | 导出 | 异步导出 | 已登录 | 1.点导出 | 30 秒内文件生成并可下载 |\n"
        self.assertFalse(any("时限" in w for w in self.check(text2)["warnings"]))

    def test_matrix_range_and_slash_cover_cases(self):
        text = HEAD + "| TC-SLC-051 | R-02 | P0 | 保存 | 范围内 | 已登录 | 1.点保存 | 提示保存成功 |\n" \
            + "| TC-SLC-003 | R-02 | P1 | 保存 | 斜杠写法 | 已登录 | 1.点保存 | 提示保存成功 |\n" \
            + "\n| 需求点 | 用例 |\n| --- | --- |\n| R-02 | TC-SLC-050~057、TC-SLC-002/003/004 |\n"
        warnings = "\n".join(self.check(text)["warnings"])
        self.assertNotIn("未出现在覆盖矩阵", warnings)

    def test_strict_turns_warning_into_error(self):
        text = HEAD + "| TC-A-001 | R-01 | P0 | 导出 | 异步导出 | 已登录 | 1.点导出 | 文件生成并可下载 |\n"
        result = self.check(text, strict=True)
        self.assertTrue(any("时限" in e for e in result["errors"]))


if __name__ == "__main__":
    unittest.main()
