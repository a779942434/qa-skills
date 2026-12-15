# -*- coding: utf-8 -*-
"""数据蓝图引擎：规划、审核门禁、创建/复用、恢复、校验与清理。"""
import copy
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qa_skill_common.data_blueprint import (  # noqa: E402
    AdapterError,
    BlockedError,
    BlueprintValidationError,
    MemoryAdapter,
    PlanStore,
    ReviewRequiredError,
    apply_plan,
    cleanup_plan,
    create_plan,
    verify_plan,
)

CATALOG = ROOT / "data-blueprints"
SEED = {
    "products": [
        {"id": "MAT-1", "name": "测试组件A", "code": "TEST-MAT-001", "family": "测试物料", "enabled": True, "kind": "material"},
        {"id": "MAT-2", "name": "测试组件B", "code": "TEST-MAT-002", "family": "测试物料", "enabled": True, "kind": "material"},
    ],
    "procedures": [
        {"id": "PROC-1", "name": "CNC1", "code": "CNC1", "type": "自制", "enabled": True},
    ],
}


def scenario_inputs(**overrides):
    data = {
        "product.name": "无糖可乐",
        "route.name": "无糖可乐-工艺路线",
        "route.procedures": [
            {"use_existing": "CNC1"},
            {"create": {"name": "标准工序2", "type": "外协"}},
        ],
        "product_bom.items": [{"component_ref": "TEST-MAT-001", "quantity": 2}],
        "process_bom.items": [{"component_ref": "TEST-MAT-001", "quantity": 2, "procedure_ref": "标准工序2"}],
    }
    data.update(overrides)
    return data


class FailOnceAdapter(MemoryAdapter):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fail_route_once = True

    def create(self, capability, spec, context=None):
        if capability == "process_route.ensure" and self.fail_route_once:
            self.fail_route_once = False
            raise AdapterError("模拟工艺路线创建失败")
        return super().create(capability, spec, context)


class NoApproveAdapter(MemoryAdapter):
    def capabilities(self):
        return super().capabilities() - {"process_route.approve"}


class EngineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store_dir = Path(self.tmp.name) / "data-plans"
        self.adapter = MemoryAdapter({"seed": copy.deepcopy(SEED)})

    def _plan(self, blueprint, inputs, adapter=None, plan_id=None, catalog_root=CATALOG):
        return create_plan(
            blueprint, inputs, adapter=adapter or self.adapter,
            catalog_root=catalog_root, store_dir=self.store_dir,
            plan_id=plan_id,
        )

    def _apply(self, plan_id, adapter=None, confirm=True):
        return apply_plan(plan_id, adapter=adapter or self.adapter,
                          store_dir=self.store_dir, confirm=confirm)

    def test_blueprint_requires_logic_selection_and_profile_support(self):
        with self.assertRaises(BlueprintValidationError) as ctx:
            create_plan("master-data/product", {"product.name": "逻辑测试"},
                        adapter=self.adapter, catalog_root=CATALOG,
                        store_dir=self.store_dir)
        self.assertIn("造数逻辑", "\n".join(ctx.exception.errors))

        with self.assertRaises(BlueprintValidationError) as ctx2:
            create_plan("master-data/product", {"product.name": "逻辑测试"},
                        logic="dafu", adapter=self.adapter, catalog_root=CATALOG,
                        store_dir=self.store_dir)
        self.assertIn("没有蓝图", "\n".join(ctx2.exception.errors))

        plan = create_plan("master-data/product", {"product.name": "逻辑测试"},
                           logic="standard", adapter=self.adapter, catalog_root=CATALOG,
                           store_dir=self.store_dir, plan_id="dp-logic-standard")
        self.assertEqual(plan["status"], "planned")
        self.assertEqual(plan["logic"], "standard")
        self.assertEqual(plan["logic_label"], "标准")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "data-blueprints"
            shutil.copytree(CATALOG, root)
            dafu_dir = root / "dafu/master-data/product"
            dafu_dir.mkdir(parents=True)
            raw = yaml.safe_load((CATALOG / "standard/master-data/product/blueprint.yaml").read_text(encoding="utf-8"))
            raw["id"] = "dafu/master-data/product"
            raw["domain"] = "master-data"
            raw["logic"] = "dafu"
            raw["logic_label"] = "dafu"
            (dafu_dir / "blueprint.yaml").write_text(
                yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
            (root / "dafu/master-data/README.md").write_text("# dafu master-data\n", encoding="utf-8")
            profile_path = Path(tmp) / "profile.yaml"
            profile = {
                "id": "aolian-test", "logic": "aolian", "supported_logics": ["standard", "aolian"],
                "adapter": "qa_skill_common.data_blueprint.adapters.memory:MemoryAdapter",
                "config": {"seed": copy.deepcopy(SEED)},
            }
            profile_path.write_text(yaml.safe_dump(profile, allow_unicode=True, sort_keys=False), encoding="utf-8")
            blocked = create_plan(
                "master-data/product", {"product.name": "逻辑隔离"}, logic="dafu",
                profile_path=profile_path, workspace=tmp, catalog_root=root,
                store_dir=Path(tmp) / "plans", plan_id="dp-logic-blocked",
            )
            self.assertEqual(blocked["status"], "blocked")
            self.assertTrue(any("未启用造数逻辑 dafu" in x["reason"] for x in blocked["blocked"]))

            profile["supported_logics"] = ["standard", "dafu"]
            profile_path.write_text(yaml.safe_dump(profile, allow_unicode=True, sort_keys=False), encoding="utf-8")
            allowed = create_plan(
                "master-data/product", {"product.name": "逻辑隔离"}, logic="dafu",
                profile_path=profile_path, workspace=tmp, catalog_root=root,
                store_dir=Path(tmp) / "plans", plan_id="dp-logic-allowed",
            )
            self.assertNotEqual(allowed["status"], "blocked")
            self.assertEqual(allowed["logic"], "dafu")

    def test_product_plan_create_verify_reuse_and_cleanup(self):
        p1 = self._plan("standard/master-data/product", {"product.name": "单品A"}, plan_id="dp-product-1")
        self.assertEqual(p1["status"], "planned")
        result = self._apply("dp-product-1")
        self.assertTrue(result["ok"], result)
        ledger1 = PlanStore(self.store_dir).load_ledger("dp-product-1")
        self.assertEqual(ledger1["entries"]["product"]["action"], "created")
        self.assertEqual(ledger1["outputs"]["name"], "单品A")

        p2 = self._plan("standard/master-data/product", {"product.name": "单品A"}, plan_id="dp-product-2")
        product_preview = [x for x in p2["previews"] if x.get("capability") == "product.ensure"][0]
        self.assertEqual(product_preview["decision"], "reuse")
        self.assertTrue(self._apply("dp-product-2")["ok"])
        ledger2 = PlanStore(self.store_dir).load_ledger("dp-product-2")
        self.assertEqual(ledger2["entries"]["product"]["action"], "reused")
        self.assertFalse(ledger2["entries"]["product"]["owned"])

        cleaned = cleanup_plan("dp-product-1", store_dir=self.store_dir, adapter=self.adapter,
                               dry_run=False, confirm=True)
        self.assertEqual(cleaned["status"], "cleaned")
        self.assertEqual(len(self.adapter.state["products"]), 2)  # 两个种子组件仍在，单品A 已清理

    def test_routable_product_requires_confirm_and_cleans_owned_data(self):
        plan = self._plan("standard/scenarios/routable-product", scenario_inputs(), plan_id="dp-scenario")
        self.assertTrue(plan["review_required"])
        self.assertEqual(plan["status"], "needs_review")
        self.assertFalse(plan["blocked"], plan["blocked"])
        with self.assertRaises(ReviewRequiredError):
            self._apply("dp-scenario", confirm=False)

        result = self._apply("dp-scenario", confirm=True)
        self.assertTrue(result["ok"], result)
        ledger = PlanStore(self.store_dir).load_ledger("dp-scenario")
        self.assertEqual(ledger["entries"]["product"]["action"], "created")
        self.assertEqual(ledger["entries"]["route"]["action"], "created")
        self.assertEqual(ledger["entries"]["route.approve"]["action"], "transitioned")
        self.assertEqual(ledger["entries"]["product_bom"]["action"], "created")
        self.assertEqual(ledger["entries"]["process_bom"]["action"], "created")
        self.assertTrue(ledger["outputs"]["product_id"])
        self.assertTrue(ledger["outputs"]["route_id"])
        route = next(iter(self.adapter.state["process_routes"].values()))
        self.assertEqual(route["status"], "approved")

        before = {k: len(v) for k, v in self.adapter.state.items() if isinstance(v, dict) and k != "version"}
        dry = cleanup_plan("dp-scenario", store_dir=self.store_dir, adapter=self.adapter, dry_run=True)
        self.assertEqual(dry["status"], "would_clean")
        self.assertTrue(all(a["status"] == "would_clean" for a in dry["actions"]))
        self.assertEqual(len(self.adapter.state["products"]), before["products"])

        cleaned = cleanup_plan("dp-scenario", store_dir=self.store_dir, adapter=self.adapter,
                               dry_run=False, confirm=True)
        self.assertEqual(cleaned["status"], "cleaned", cleaned)
        self.assertEqual(len(self.adapter.state["products"]), 2)
        self.assertEqual(len(self.adapter.state["procedures"]), 1)
        self.assertEqual(len(self.adapter.state["process_routes"]), 0)
        self.assertEqual(len(self.adapter.state["product_boms"]), 0)
        self.assertEqual(len(self.adapter.state["process_boms"]), 0)

    def test_scenario_can_skip_boms_and_approval(self):
        inputs = scenario_inputs(**{
            "include.product_bom": False,
            "include.process_bom": False,
            "route.require_approved": False,
        })
        self._plan("standard/scenarios/routable-product", inputs, plan_id="dp-skip")
        result = self._apply("dp-skip", confirm=True)
        self.assertTrue(result["ok"], result)
        ledger = PlanStore(self.store_dir).load_ledger("dp-skip")
        self.assertEqual(ledger["entries"]["product_bom"]["action"], "skipped")
        self.assertEqual(ledger["entries"]["process_bom"]["action"], "skipped")
        self.assertEqual(ledger["entries"]["route.approve"]["action"], "skipped")
        self.assertEqual(len(self.adapter.state["product_boms"]), 0)
        self.assertEqual(len(self.adapter.state["process_boms"]), 0)
        route = next(iter(self.adapter.state["process_routes"].values()))
        self.assertEqual(route["status"], "draft")

    def test_conflicting_same_name_is_blocked_and_multi_match_is_blocked(self):
        self._plan("standard/master-data/product", {"product.name": "冲突产品", "product.code": "CODE-1"}, plan_id="dp-c1")
        self._apply("dp-c1")
        p2 = self._plan("standard/master-data/product", {
            "product.name": "冲突产品", "product.code": "CODE-2"}, plan_id="dp-c2")
        self.assertEqual(p2["status"], "blocked")
        with self.assertRaises(BlockedError):
            self._apply("dp-c2")

        self.adapter.state["products"]["DUP-1"] = {
            "id": "DUP-1", "name": "重名产品", "code": "DUP-A", "family": "", "enabled": True, "kind": "product"}
        self.adapter.state["products"]["DUP-2"] = {
            "id": "DUP-2", "name": "重名产品", "code": "DUP-B", "family": "", "enabled": True, "kind": "product"}
        p3 = self._plan("standard/master-data/product", {"product.name": "重名产品"}, plan_id="dp-c3")
        self.assertEqual(p3["status"], "blocked")
        self.assertTrue(any("多条" in x["reason"] for x in p3["blocked"]))

    def test_clone_policy_creates_independent_copy_and_verifies(self):
        self._plan("standard/master-data/product", {"product.name": "克隆产品", "product.code": "CLONE-1"}, plan_id="dp-base")
        self._apply("dp-base")
        with tempfile.TemporaryDirectory() as tmp:
            cat = Path(tmp) / "data-blueprints"
            bpdir = cat / "dafu/demo/clone-product"
            bpdir.mkdir(parents=True)
            bp = {
                "id": "dafu/demo/clone-product", "title": "克隆产品",
                "domain": "demo", "logic": "dafu", "logic_label": "dafu",
                "kind": "blueprint", "version": 1, "status": "published",
                "description": "验证冲突克隆策略", "owner": "test",
                "reviewers": ["test"], "reviewed_by": "test", "reviewed_at": "2026-12-15",
                "when_to_use": ["存在冲突时"], "when_not_to_use": ["无冲突时"],
                "inputs": {
                    "product.name": {"type": "string", "required": True},
                    "product.code": {"type": "string", "required": True},
                },
                "steps": [{
                    "id": "product", "capability": "product.ensure", "mode": "ensure",
                    "on_conflict": "clone", "with": {
                        "name": "{{ inputs.product.name }}", "code": "{{ inputs.product.code }}"
                    },
                }],
                "outputs": {"id": "{{ product.id }}", "name": "{{ product.name }}"},
                "examples": [{"product": {"name": "克隆产品", "code": "CLONE-2"}}],
            }
            (bpdir / "blueprint.yaml").write_text(
                yaml.safe_dump(bp, allow_unicode=True, sort_keys=False), encoding="utf-8")
            plan = self._plan("dafu/demo/clone-product", {
                "product.name": "克隆产品", "product.code": "CLONE-2"
            }, plan_id="dp-clone", catalog_root=cat)
            self.assertEqual(plan["previews"][0]["decision"], "clone")
            result = self._apply("dp-clone", confirm=True)
            self.assertTrue(result["ok"], result)
            ledger = PlanStore(self.store_dir).load_ledger("dp-clone")
            self.assertIn("副本2", ledger["entries"]["product"]["record"]["name"])
            self.assertTrue(ledger["entries"]["product"]["owned"])

    def test_partial_failure_resume_does_not_duplicate_product(self):
        adapter = FailOnceAdapter({"seed": copy.deepcopy(SEED)})
        self._plan("standard/scenarios/routable-product", scenario_inputs(), adapter=adapter, plan_id="dp-resume")
        with self.assertRaises(AdapterError):
            self._apply("dp-resume", adapter=adapter, confirm=True)
        store = PlanStore(self.store_dir)
        self.assertEqual(store.load_ledger("dp-resume")["status"], "failed")
        self.assertEqual(len(adapter.state["products"]), 3)  # 2 seed + 产品
        # 首次已 --confirm 的失败计划，重试无需再次确认。
        result = self._apply("dp-resume", adapter=adapter, confirm=False)
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(adapter.state["products"]), 3)
        self.assertEqual(len(adapter.state["process_routes"]), 1)

    def test_update_owned_refuses_to_modify_unowned_existing_data(self):
        self._plan("standard/master-data/product", {"product.name": "受控产品", "product.code": "OWN-1"}, plan_id="dp-own-base")
        self._apply("dp-own-base")
        with tempfile.TemporaryDirectory() as tmp:
            cat = Path(tmp) / "data-blueprints"
            bpdir = cat / "dafu/demo/update-product"
            bpdir.mkdir(parents=True)
            bp = {
                "id": "dafu/demo/update-product", "title": "更新受控产品",
                "domain": "demo", "logic": "dafu", "logic_label": "dafu",
                "kind": "blueprint", "version": 1, "status": "published",
                "description": "验证 update_owned 所有权保护", "owner": "test",
                "reviewers": ["test"], "reviewed_by": "test", "reviewed_at": "2026-12-15",
                "when_to_use": ["更新本轮创建数据"], "when_not_to_use": ["更新他轮数据"],
                "inputs": {
                    "product.name": {"type": "string", "required": True},
                    "product.code": {"type": "string", "required": True},
                    "product.enabled": {"type": "boolean", "default": False},
                },
                "steps": [{
                    "id": "product", "capability": "product.ensure", "mode": "ensure",
                    "on_conflict": "update_owned", "with": {
                        "name": "{{ inputs.product.name }}", "code": "{{ inputs.product.code }}",
                        "enabled": "{{ inputs.product.enabled }}"
                    },
                }],
                "outputs": {"id": "{{ product.id }}"},
                "examples": [{"product": {"name": "受控产品", "code": "OWN-1", "enabled": False}}],
            }
            (bpdir / "blueprint.yaml").write_text(
                yaml.safe_dump(bp, allow_unicode=True, sort_keys=False), encoding="utf-8")
            self._plan("dafu/demo/update-product", {
                "product.name": "受控产品", "product.code": "OWN-1", "product.enabled": False
            }, plan_id="dp-own-update", catalog_root=cat)
            with self.assertRaises(BlockedError):
                self._apply("dp-own-update", confirm=True)
        product = next(x for x in self.adapter.state["products"].values() if x.get("code") == "OWN-1")
        self.assertTrue(product["enabled"])

    def test_missing_environment_capability_blocks_plan_when_branch_is_active(self):
        adapter = NoApproveAdapter({"seed": copy.deepcopy(SEED)})
        blocked = self._plan("standard/scenarios/routable-product", scenario_inputs(), adapter=adapter, plan_id="dp-no-cap")
        self.assertEqual(blocked["status"], "blocked")
        self.assertTrue(any(x["path"] == "route.approve" for x in blocked["blocked"]))
        with self.assertRaises(BlockedError):
            self._apply("dp-no-cap", adapter=adapter, confirm=True)

        allowed = self._plan(
            "standard/scenarios/routable-product",
            scenario_inputs(**{"route.require_approved": False}),
            adapter=adapter, plan_id="dp-no-cap-skip",
        )
        self.assertNotEqual(allowed["status"], "blocked")
        self.assertFalse(allowed["blocked"], allowed["blocked"])

    def test_missing_existing_procedure_fails_without_creating_fake_route(self):
        inputs = scenario_inputs(**{
            "route.procedures": [{"use_existing": "NOT-EXIST"}],
            "include.product_bom": False,
            "include.process_bom": False,
        })
        self._plan("standard/scenarios/routable-product", inputs, plan_id="dp-missing-proc")
        with self.assertRaises(AdapterError):
            self._apply("dp-missing-proc", confirm=True)
        self.assertEqual(len(self.adapter.state["process_routes"]), 0)
        self.assertEqual(PlanStore(self.store_dir).load_ledger("dp-missing-proc")["status"], "failed")

    def test_verify_detects_external_drift_after_ready(self):
        self._plan("standard/master-data/product", {"product.name": "漂移产品"}, plan_id="dp-drift")
        self.assertTrue(self._apply("dp-drift")["ok"])
        ledger = PlanStore(self.store_dir).load_ledger("dp-drift")
        rid = ledger["entries"]["product"]["record"]["id"]
        self.adapter.state["products"][rid]["name"] = "被外部修改"
        report = verify_plan("dp-drift", store_dir=self.store_dir, adapter=self.adapter)
        self.assertFalse(report["ok"])
        self.assertEqual(PlanStore(self.store_dir).load_plan("dp-drift")["status"], "failed")


if __name__ == "__main__":
    unittest.main()
