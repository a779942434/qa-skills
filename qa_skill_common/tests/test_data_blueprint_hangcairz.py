# -*- coding: utf-8 -*-
"""航材环境专属数据蓝图契约的离线回归。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qa_skill_common.data_blueprint import create_plan, load_catalog  # noqa: E402
from qa_skill_common.data_blueprint.adapters.base import EnvironmentAdapter  # noqa: E402
from qa_skill_common.data_blueprint.catalog import catalog_logics  # noqa: E402
from qa_skill_common.data_blueprint.schema import resolve_inputs  # noqa: E402
from qa_skill_common.data_blueprint.templating import flatten_mapping  # noqa: E402

CATALOG = ROOT / "data-blueprints"
SCENARIOS = (
    "hangcairz/scenarios/furnace-plan-ready",
    "hangcairz/scenarios/full-chain",
)


class _DummyAdapter(EnvironmentAdapter):
    """只验证蓝图组合/规划；真实执行需由 HangcairzAdapter 提供。"""

    name = "hangcairz-preview"

    def __init__(self, capabilities):
        self._capabilities = set(capabilities)

    def capabilities(self) -> set[str]:
        return set(self._capabilities)

    def find(self, capability, spec, context=None):
        return []

    def compare(self, capability, record, spec, context=None):
        return []

    def create(self, capability, spec, context=None):
        return {"id": "preview"}

    def update(self, capability, record, spec, context=None):
        return record

    def transition(self, capability, spec, context=None):
        return {"id": "preview", "status": "transitioned"}

    def verify(self, capability, record, spec, context=None):
        return []

    def cleanup(self, capability, record, context=None):
        return {}


class HangcairzBlueprintContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.blueprints = load_catalog(CATALOG)
        cls.hangcairz = {
            bid: bp for bid, bp in cls.blueprints.items()
            if bp.get("logic") == "hangcairz"
        }

    def test_logic_is_registered_and_blueprints_are_draft(self):
        logics = {x["id"]: x for x in catalog_logics(CATALOG)}
        self.assertIn("hangcairz", logics)
        self.assertEqual(logics["hangcairz"]["label"], "航材")
        self.assertEqual(len(self.hangcairz), 15)
        self.assertTrue(all(bp["status"] == "draft" for bp in self.hangcairz.values()))

    def test_yaml_mapping_keys_are_strings(self):
        """避免 no/yes/on/off 被 PyYAML 解析成布尔键导致计划快照不可序列化。"""

        def walk(value, where):
            if isinstance(value, dict):
                for key, item in value.items():
                    self.assertIsInstance(key, str, "{} 存在非字符串键: {!r}".format(where, key))
                    walk(item, where)
            elif isinstance(value, list):
                for item in value:
                    walk(item, where)

        for path in sorted((CATALOG / "hangcairz").rglob("*.yaml")):
            walk(yaml.safe_load(path.read_text(encoding="utf-8")), path)

    def test_all_examples_resolve_all_inputs(self):
        for bid, bp in sorted(self.hangcairz.items()):
            for idx, example in enumerate(bp.get("examples") or []):
                with self.subTest(blueprint=bid, example=idx):
                    resolve_inputs(bp, flatten_mapping(example), "hangcairz-example-{}".format(idx))

    def test_composition_with_mappings_match_child_inputs(self):
        for bid, bp in sorted(self.hangcairz.items()):
            for step in bp.get("steps") or []:
                if not step.get("use"):
                    continue
                child = self.blueprints[step["use"]]
                with_keys = set((step.get("with") or {}).keys())
                declared = set((child.get("inputs") or {}).keys())
                self.assertFalse(with_keys - declared, "{}:{} 传入了子蓝图不存在的输入".format(bid, step["id"]))
                required = {
                    key for key, decl in (child.get("inputs") or {}).items()
                    if decl.get("required")
                }
                self.assertFalse(required - with_keys, "{}:{} 缺少子蓝图必填输入".format(bid, step["id"]))

    def test_scenarios_plan_without_blocked_items(self):
        capabilities = {
            step["capability"]
            for bp in self.hangcairz.values()
            for step in bp.get("steps") or []
            if step.get("capability")
        }
        adapter = _DummyAdapter(capabilities)
        for bid in SCENARIOS:
            bp = self.hangcairz[bid]
            example = flatten_mapping(bp["examples"][0])
            with self.subTest(blueprint=bid):
                plan = create_plan(
                    bid,
                    example,
                    catalog_root=CATALOG,
                    adapter=adapter,
                    allow_draft=True,
                    logic="hangcairz",
                    save=False,
                )
                self.assertEqual(plan["status"], "needs_review")
                self.assertEqual(plan["blocked"], [])


if __name__ == "__main__":
    unittest.main()
