#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""validate_cases.py 的离线回归测试：证明 v2 契约可校验、跨领域通用、旧版可兼容。"""
from __future__ import annotations

import copy
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "validate_cases.py"
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def load_tool():
    spec = importlib.util.spec_from_file_location("validate_cases", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(mod)
    return mod


DOMAIN_TEXT = {
    "generic-no-pack": {
        "pack": None,
        "quote": "数量范围为 1～100，保存后列表显示本次输入数量",
        "positive": ("输入 10 并保存", "保存成功，列表数量=10（页面与查询接口一致）"),
        "negative": ("输入 0 并保存", "拦截保存，提示含「数量必须大于 0」，列表不新增"),
        "missing": ("清空数量并保存", "拦截保存，数量输入框提示必填，列表不新增"),
    },
    "scheduling": {
        "pack": "scheduling",
        "quote": "资源预排时同组分单的工序计划应满足资源约束并按作业计划数量全量排产",
        "positive": ("对同组两条工序计划执行资源预排", "两条日计划占用同一设备，累计计划量=月度计划量"),
        "negative": ("仅勾选分单下部分自制工序并执行资源预排", "接口 60 秒内返回拦截结果，提示该分单工序计划未全部勾选，不生成日计划"),
        "missing": ("停用唯一可用设备后执行资源预排", "接口 60 秒内返回失败结果，不生成日计划，剩余排产明细出现设备可排时间不足原因"),
    },
    "approval": {
        "pack": "approval",
        "quote": "单据审批通过后锁定编辑，撤回后恢复草稿状态",
        "positive": ("提交草稿并由审批人通过", "状态变为已通过，编辑按钮不可用"),
        "negative": ("对已通过单据再次执行审批", "拦截并提示当前状态不可审批，状态保持已通过"),
        "missing": ("未配置审批人时提交审批", "拦截并提示未找到可用审批人，单据保持草稿"),
    },
    "import-export": {
        "pack": "import-export",
        "quote": "导入按行返回成功与失败结果，失败行不得写入",
        "positive": ("导入 2 行有效数据", "2 行均写入，结果摘要成功=2、失败=0"),
        "negative": ("导入含 1 条非法值的数据行", "非法行不入库，结果标明行号与失败原因"),
        "missing": ("不上传文件直接点击导入", "拦截并提示请选择文件，任务不创建"),
    },
    "reporting": {
        "pack": "reporting",
        "quote": "报表按地点组织筛选并汇总数量，分页合计与导出数据一致",
        "positive": ("选择地点组织 A 查询", "仅返回 A 的数据，合计等于当前筛选全量汇总"),
        "negative": ("输入开始日期晚于结束日期查询", "拦截并提示日期范围不合法，保留原查询结果"),
        "missing": ("清空地点组织筛选条件查询", "按当前用户数据权限返回全量可见数据，分页总数正确"),
    },
}


def build_fixture(domain: str = "generic-no-pack") -> dict:
    meta = DOMAIN_TEXT[domain]
    pack_id = meta["pack"]
    return {
        "case_schema_version": 2,
        "inputs": {
            "history_status": "provided",
            "history_note": "",
            "related_history": [{
                "id": "H-01",
                "type": "regression",
                "source": "历史缺陷/变更记录",
                "summary": f"{domain} 旧规则回归约束",
            }],
            "domain_packs": ([{"id": pack_id, "path": f"references/domain-packs/{pack_id}.md"}]
                             if pack_id else []),
        },
        "requirements": [{
            "id": "R-01",
            "quote": meta["quote"],
            "source": "PRD 3.1",
            "status": "defined",
            "case_ids": ["TC-001", "TC-002", "TC-003"],
            "dimensions": [
                {
                    "lens": "value_boundaries",
                    "partitions": [
                        {"id": "P-01", "name": "主路径", "required": True},
                        {"id": "P-02", "name": "非法或边界输入", "required": True},
                    ],
                },
                {
                    "lens": "missing_disabled",
                    "partitions": [
                        {"id": "P-03", "name": "缺失或未配置", "required": True},
                    ],
                },
            ],
            "oracle": {"mode": "mixed", "expected": "页面结果、查询接口与数据库状态一致"},
        }],
        "cases": [
            {
                "id": "TC-001", "priority": "P0", "kind": "positive", "module": "核心功能",
                "test_point": f"{domain} 主路径", "requirement_refs": ["R-01"],
                "related_requirement_refs": [], "covers_partition_refs": ["R-01:P-01"],
                "preconditions": ["已准备可操作的本轮测试数据"],
                "steps": [f"1.{meta['positive'][0]}"],
                "assertions": [meta["positive"][1]],
                "invariant_ids": ["INV-01"], "history_refs": ["H-01"],
            },
            {
                "id": "TC-002", "priority": "P1", "kind": "negative", "module": "异常校验",
                "test_point": f"{domain} 反例", "requirement_refs": ["R-01"],
                "related_requirement_refs": [], "covers_partition_refs": ["R-01:P-02"],
                "preconditions": ["已准备可操作的本轮测试数据"],
                "steps": [f"1.{meta['negative'][0]}"],
                "assertions": [meta["negative"][1]],
                "invariant_ids": [], "history_refs": [],
            },
            {
                "id": "TC-003", "priority": "P1", "kind": "positive", "module": "缺失与默认",
                "test_point": f"{domain} 缺失状态", "requirement_refs": ["R-01"],
                "related_requirement_refs": [], "covers_partition_refs": ["R-01:P-03"],
                "preconditions": ["已准备可操作的本轮测试数据"],
                "steps": [f"1.{meta['missing'][0]}"],
                "assertions": [meta["missing"][1]],
                "invariant_ids": [], "history_refs": [],
            },
        ],
        "invariants": [{"id": "INV-01", "name": "操作结果与明细数据一致", "case_ids": ["TC-001"]}],
        "exclusions": [],
        "decisions": [],
        "trigger_scan": [{
            "signal": "条件规则", "source": "PRD 3.1", "disposition": "requirement",
            "requirement_refs": ["R-01"],
        }],
        "lens_scan": [
            {"scope_ref": "R-01", "lens": lens, "disposition": "not_applicable", "reason": "该视角不适用于本原子规则"}
            for lens in (
                "sequence_state", "rule_composition", "quantity_conservation", "time_resource",
                "permission_scope", "field_mapping", "failure_recovery", "query_observability",
            )
        ] + [
            {"scope_ref": "R-01", "lens": "value_boundaries", "disposition": "cases",
             "case_refs": ["TC-001", "TC-002"]},
            {"scope_ref": "R-01", "lens": "missing_disabled", "disposition": "cases",
             "case_refs": ["TC-003"]},
            {"scope_ref": "R-01", "lens": "concurrency_idempotency", "disposition": "adversarial",
             "adversarial_refs": ["ADV-01"]},
            {"scope_ref": "R-01", "lens": "history_regression", "disposition": "cases",
             "case_refs": ["TC-001"]},
        ],
        "adversarial_candidates": [{
            "id": "ADV-01", "lens": "concurrency_idempotency",
            "hypothesis": "重复提交是否产生两条结果", "source_refs": ["R-01"], "disposition": "open",
        }],
        "history_impact": [{
            "source_ref": "H-01", "relation": "regression", "old_rule": "历史版本中的既有约束",
            "affected_requirement_refs": ["R-01"], "disposition": "covered", "case_refs": ["TC-001"],
        }],
    }


def build_markdown(data: dict) -> str:
    lines = [
        "# 测试用例",
        "",
        "## 用例表",
        "| 用例ID | 需求点 | 优先级 | 测试模块 | 测试点 | 前置条件 | 操作步骤 | 预期结果 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for case in data["cases"]:
        cells = [
            case["id"], "、".join(case["requirement_refs"]), case["priority"], case["module"],
            case["test_point"], "；".join(case["preconditions"]),
            "；".join(case["steps"]), "；".join(case["assertions"]),
        ]
        lines.append("| " + " | ".join(cells) + " |")
    lines += [
        "",
        "## 覆盖矩阵",
        "| 需求点 | 正向用例 | 反向用例 | 其他用例 |",
        "| --- | --- | --- | --- |",
    ]
    for req in data["requirements"]:
        rid = req["id"]
        positives = [c["id"] for c in data["cases"]
                     if rid in c["requirement_refs"] and c["kind"] == "positive"]
        negatives = [c["id"] for c in data["cases"]
                     if rid in c["requirement_refs"] and c["kind"] == "negative"]
        others = [c["id"] for c in data["cases"]
                  if rid in c["requirement_refs"] and c["kind"] not in ("positive", "negative")]
        lines.append("| {} | {} | {} | {} |".format(
            rid, "、".join(positives) or "无", "、".join(negatives) or "无", "、".join(others) or "无"
        ))
    return "\n".join(lines) + "\n"


class ValidateCasesTest(unittest.TestCase):
    def setUp(self):
        self.tool = load_tool()

    def assert_error(self, data: dict, needle: str, *, markdown: bool = False):
        report = self.tool.validate_coverage(
            data, markdown_text=build_markdown(data) if markdown else None
        )
        self.assertFalse(report["ok"], report)
        joined = "\n".join(report["errors"])
        self.assertIn(needle, joined)

    def test_valid_v2_with_markdown(self):
        data = build_fixture()
        report = self.tool.validate_coverage(data, markdown_text=build_markdown(data), strict=True)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["summary"]["schema"], "v2")
        self.assertEqual(report["summary"]["cases"], 3)
        self.assertEqual(report["summary"]["lens_scans"], 12)

    def test_checked_in_cross_domain_fixtures(self):
        expected = {"generic-no-pack.valid.json", "scheduling.valid.json", "approval.valid.json",
                    "import-export.valid.json", "reporting.valid.json"}
        found = {p.name for p in FIXTURES.glob("*.valid.json")}
        self.assertEqual(found, expected)
        for name in sorted(expected):
            with self.subTest(fixture=name):
                data = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
                report = self.tool.validate_coverage(
                    data, markdown_text=build_markdown(data), strict=True
                )
                self.assertTrue(report["ok"], report)

    def test_legacy_sidecar_is_readable_but_strict_requires_v2(self):
        legacy = {
            "requirements": [{
                "id": "R-01", "quote": "保存成功", "source": "PRD", "status": "defined",
                "case_ids": ["TC-01"], "oracle": {"mode": "ui", "expected": "提示保存成功"},
            }],
            "cases": [{"id": "TC-01", "priority": "P0", "requirement_refs": ["R-01"]}],
            "invariants": [], "exclusions": [], "decisions": [],
        }
        loose = self.tool.validate_coverage(legacy)
        self.assertTrue(loose["ok"], loose)
        self.assertTrue(any("旧版" in w for w in loose["warnings"]))
        strict = self.tool.validate_coverage(legacy, strict=True)
        self.assertFalse(strict["ok"])
        self.assertTrue(any("严格模式" in e for e in strict["errors"]))

    def test_open_decision_is_warning_and_strict_fails(self):
        data = {
            "case_schema_version": 2,
            "inputs": {
                "history_status": "not_provided", "history_note": "未提供关联历史",
                "related_history": [], "domain_packs": [],
            },
            "requirements": [{
                "id": "R-01", "quote": "系统应处理该情形", "source": "口头补充",
                "status": "pending", "dimensions": [], "case_ids": [],
            }],
            "cases": [], "invariants": [], "exclusions": [],
            "decisions": [{
                "id": "DEC-001", "status": "open", "requirement_refs": ["R-01"],
                "resolution": "",
            }],
            "trigger_scan": [{
                "signal": "未明确条件", "source": "口头补充", "disposition": "undefined",
                "reason": "需求未定义", "decision_refs": ["DEC-001"],
            }],
            "lens_scan": [
                {"scope_ref": "R-01", "lens": lens, "disposition": "decision",
                 "decision_refs": ["DEC-001"]}
                for lens in self.tool.LENSES
            ],
            "adversarial_candidates": [], "history_impact": [],
        }
        loose = self.tool.validate_coverage(data)
        self.assertTrue(loose["ok"], loose)
        self.assertTrue(loose["warnings"])
        strict = self.tool.validate_coverage(data, strict=True)
        self.assertFalse(strict["ok"])

    def test_missing_negative_reason_and_required_partition(self):
        data = build_fixture()
        data["cases"] = [c for c in data["cases"] if c["id"] != "TC-002"]
        data["requirements"][0]["case_ids"] = ["TC-001", "TC-003"]
        report = self.tool.validate_coverage(data)
        self.assertFalse(report["ok"])
        joined = "\n".join(report["errors"])
        self.assertIn("negative", joined)
        self.assertIn("必需分区 R-01:P-02 未覆盖", joined)

    def test_or_duplicate_case_and_adv_not_counted(self):
        data = build_fixture()
        data["cases"] = [c for c in data["cases"] if c["id"] != "TC-002"]
        data["requirements"][0]["case_ids"] = ["TC-001", "TC-003"]
        data["requirements"][0]["negative_not_applicable_reason"] = "通过对抗候选观察"
        report = self.tool.validate_coverage(data)
        self.assertFalse(report["ok"], report)
        self.assertIn("必需分区 R-01:P-02 未覆盖", "\n".join(report["errors"]))

        data2 = build_fixture()
        data2["cases"].append(copy.deepcopy(data2["cases"][0]))
        self.assert_error(data2, "重复 id TC-001")


    def test_missing_case_ids_and_orphan_requirement(self):
        data = build_fixture()
        del data["requirements"][0]["case_ids"]
        report = self.tool.validate_coverage(data)
        self.assertFalse(report["ok"])
        self.assertIn("缺少 case_ids", "\n".join(report["errors"]))

        data2 = build_fixture()
        data2["cases"][0]["requirement_refs"] = ["R-999"]
        report2 = self.tool.validate_coverage(data2)
        self.assertFalse(report2["ok"])
        self.assertIn("引用不存在的需求点 R-999", "\n".join(report2["errors"]))

    def test_trigger_and_lens_empty_dispositions(self):
        data = build_fixture()
        data["trigger_scan"] = [{"signal": "条件", "source": "PRD", "disposition": ""}]
        report = self.tool.validate_coverage(data)
        self.assertFalse(report["ok"])
        self.assertIn("disposition 为空或非法", "\n".join(report["errors"]))

        data_undefined = build_fixture()
        data_undefined["trigger_scan"] = [{
            "signal": "未定义条件", "source": "PRD", "disposition": "undefined",
        }]
        report_undefined = self.tool.validate_coverage(data_undefined)
        self.assertFalse(report_undefined["ok"])
        self.assertIn("必须写 reason 或 decision_refs", "\n".join(report_undefined["errors"]))

        data2 = build_fixture()
        data2["lens_scan"] = [x for x in data2["lens_scan"] if x["lens"] != "permission_scope"]
        self.assert_error(data2, "缺少测试视角处置 permission_scope")

    def test_history_requires_impact_matrix_disposition(self):
        data = build_fixture()
        data["history_impact"] = []
        self.assert_error(data, "H-01: 历史来源未进入 history_impact")

    def test_placeholders_vague_and_async_deadline(self):
        data = build_fixture()
        data["cases"][0]["steps"] = ["填写{xxx}后点保存"]
        self.assert_error(data, "占位符")

        data2 = build_fixture()
        data2["cases"][0]["assertions"] = ["正常"]
        self.assert_error(data2, "不可判定预期")

        data3 = build_fixture()
        data3["cases"][0]["steps"] = ["点击异步生成任务"]
        data3["cases"][0]["assertions"] = ["任务生成并显示结果"]
        loose = self.tool.validate_coverage(data3)
        self.assertTrue(loose["ok"], loose)
        self.assertTrue(any("异步动作未写明确时限" in w for w in loose["warnings"]))
        strict = self.tool.validate_coverage(data3, strict=True)
        self.assertFalse(strict["ok"])

    def test_markdown_case_id_and_matrix_must_match_json(self):
        data = build_fixture()
        md = build_markdown(data).replace("TC-003", "TC-999")
        report = self.tool.validate_coverage(data, markdown_text=md)
        self.assertFalse(report["ok"])
        joined = "\n".join(report["errors"])
        self.assertIn("Markdown 与 JSON 正式用例ID不一致", joined)

        md2 = build_markdown(data).replace("| R-01 | TC-001、TC-003 | TC-002 |", "| R-01 | TC-001 | TC-002 |")
        report2 = self.tool.validate_coverage(data, markdown_text=md2)
        self.assertFalse(report2["ok"])
        self.assertIn("Markdown 覆盖矩阵 R-01 与 JSON 用例不一致", "\n".join(report2["errors"]))

    def test_cli_exit_codes_and_json_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            good = root / "good.json"
            bad = root / "bad.json"
            broken = root / "broken.json"
            md = root / "cases.md"
            data = build_fixture()
            good.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            md.write_text(build_markdown(data), encoding="utf-8")
            bad.write_text(json.dumps({"requirements": []}, ensure_ascii=False), encoding="utf-8")
            broken.write_text("{", encoding="utf-8")

            ok = subprocess.run(
                [sys.executable, str(SCRIPT), str(good), "--markdown", str(md), "--strict", "--json"],
                capture_output=True, text=True,
            )
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
            self.assertTrue(json.loads(ok.stdout)["ok"])
            invalid = subprocess.run([sys.executable, str(SCRIPT), str(bad)], capture_output=True, text=True)
            self.assertEqual(invalid.returncode, 1)
            parse_error = subprocess.run(
                [sys.executable, str(SCRIPT), str(broken)], capture_output=True, text=True
            )
            self.assertEqual(parse_error.returncode, 2)


if __name__ == "__main__":
    unittest.main()
