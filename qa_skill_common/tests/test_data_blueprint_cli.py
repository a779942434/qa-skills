# -*- coding: utf-8 -*-
"""qa_data.py 安装式入口的端到端 CLI 测试（使用本地 memory 环境 profile）。"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "web-blackbox-testing" / "scripts" / "qa_data.py"
CATALOG = ROOT / "data-blueprints"


class DataBlueprintCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.workspace = Path(self.tmp.name)
        self.env = dict(os.environ)
        self.env["QA_WORKSPACE"] = str(self.workspace)
        self.env["QA_BLUEPRINTS_DIR"] = str(CATALOG)
        profile_dir = self.workspace / "data-profiles" / "memory"
        profile_dir.mkdir(parents=True)
        profile = {
            "id": "memory-test",
            "logic": "dafu",
            "supported_logics": ["standard", "dafu", "aolian"],
            "adapter": "qa_skill_common.data_blueprint.adapters.memory:MemoryAdapter",
            "environment": {"name": "本地内存"},
            "config": {
                "state_file": "data-plans/memory-store.json",
                "seed": {
                    "products": [
                        {"id": "MAT-1", "name": "测试组件A", "code": "TEST-MAT-001", "enabled": True, "kind": "material"}
                    ],
                    "procedures": [
                        {"id": "PROC-1", "name": "CNC1", "code": "CNC1", "type": "自制", "enabled": True}
                    ],
                },
            },
        }
        (profile_dir / "profile.yaml").write_text(
            yaml.safe_dump(profile, allow_unicode=True, sort_keys=False), encoding="utf-8")

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(CLI), *args], cwd=str(ROOT), env=self.env,
            capture_output=True, text=True, timeout=30,
        )

    def test_list_catalog_and_full_plan_lifecycle(self):
        p = self.run_cli("list", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        ids = {x["id"] for x in json.loads(p.stdout)}
        self.assertIn("standard/master-data/product", ids)
        self.assertIn("standard/scenarios/routable-product", ids)

        p = self.run_cli("logics", "--env", "memory", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        logics = {x["id"]: x for x in json.loads(p.stdout)}
        self.assertEqual(logics["standard"]["label"], "标准")
        self.assertTrue(logics["dafu"]["supported"])
        self.assertTrue(logics["aolian"]["supported"])

        p = self.run_cli("plan", "master-data/product", "--env", "memory", "--json")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("造数逻辑", p.stdout)

        p = self.run_cli("catalog", "--root", str(CATALOG), "--check")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

        params = [
            "--param", "product.name=无糖可乐",
            "--param", "route.name=无糖可乐-工艺路线",
            "--param", 'route.procedures=[{"use_existing":"CNC1"},{"create":{"name":"标准工序2","type":"外协"}}]',
            "--param", 'product_bom.items=[{"component_ref":"TEST-MAT-001","quantity":2}]',
            "--param", 'process_bom.items=[{"component_ref":"TEST-MAT-001","quantity":2,"procedure_ref":"标准工序2"}]',
        ]
        p = self.run_cli("plan", "scenarios/routable-product", "--logic", "standard",
                         "--env", "memory", *params, "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        payload = json.loads(p.stdout)
        plan = payload["plan"]
        plan_id = plan["plan_id"]
        self.assertEqual(plan["status"], "needs_review")
        self.assertTrue(plan["review_required"])
        self.assertTrue(Path(payload["review_file"]).exists())

        p = self.run_cli("show", plan_id, "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout)["plan_id"], plan_id)

        p = self.run_cli("apply", plan_id)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("confirm", p.stderr.lower())

        p = self.run_cli("apply", plan_id, "--confirm", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(json.loads(p.stdout)["ok"])

        p = self.run_cli("verify", plan_id, "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(json.loads(p.stdout)["ok"])

        p = self.run_cli("status", plan_id, "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        status = json.loads(p.stdout)
        self.assertEqual(status["status"], "ready")
        self.assertEqual(status["steps"]["created"], 4)

        # 数据计划 ID 可进入运行包清单，供 audit 校验数据就绪状态。
        qa_case = ROOT / "web-blackbox-testing" / "scripts" / "qa_case.py"
        run_dir = self.workspace / "run"
        p = subprocess.run(
            [sys.executable, str(qa_case), "init", "--run-dir", str(run_dir),
             "--feature", "数据蓝图", "--mode", "standard", "--requirement", "R-01",
             "--data-plan", plan_id],
            cwd=str(ROOT), env=self.env, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["data_plan_ids"], [plan_id])

        p = self.run_cli("cleanup", plan_id, "--dry-run", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout)["status"], "would_clean")
        p = self.run_cli("cleanup", plan_id, "--confirm", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout)["status"], "cleaned")
        state = json.loads((self.workspace / "data-plans/memory-store.json").read_text(encoding="utf-8"))
        self.assertEqual(len(state["products"]), 1)
        self.assertEqual(len(state["procedures"]), 1)
        self.assertEqual(len(state["process_routes"]), 0)

    def test_custom_file_logic_is_captured_with_environment_chain(self):
        draft = self.workspace / "drafts" / "dafu-product.yaml"
        draft.parent.mkdir(parents=True)
        blueprint = {
            "id": "dafu/master-data/custom-product",
            "title": "dafu 自定义产品",
            "domain": "master-data",
            "logic": "dafu",
            "logic_label": "dafu",
            "kind": "blueprint",
            "version": 1,
            "status": "draft",
            "owner": "tester",
            "description": "用户描述的 dafu 专属造数链路。",
            "when_to_use": ["需要 dafu 专属产品链路时"],
            "when_not_to_use": ["其他环境不可复用"],
            "inputs": {"product.name": {"type": "string", "required": True}},
            "steps": [{
                "id": "product", "capability": "product.ensure",
                "with": {"name": "{{ inputs.product.name }}"},
            }],
            "outputs": {"id": "{{ product.id }}", "name": "{{ product.name }}"},
            "examples": [{"product": {"name": "dafu专属产品"}}],
        }
        draft.write_text(yaml.safe_dump(blueprint, allow_unicode=True, sort_keys=False), encoding="utf-8")
        p = self.run_cli("plan", "--file", str(draft), "--env", "memory",
                         "--param", "product.name=dafu专属产品", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        plan = json.loads(p.stdout)["plan"]
        plan_id = plan["plan_id"]
        self.assertEqual(plan["logic"], "dafu")
        self.assertEqual(plan["blueprint_source"], "file")
        p = self.run_cli("apply", plan_id, "--confirm", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        apply_result = json.loads(p.stdout)
        self.assertTrue(apply_result.get("capture_pending"))
        self.assertIn("是否保留", apply_result.get("capture_prompt", ""))
        plan_dir = self.workspace / "data-plans" / plan_id
        captured = plan_dir / "captured-blueprint.yaml"
        chain = plan_dir / "captured-chain.json"
        # 未询问用户前不自动保存蓝图和执行链。
        self.assertFalse(captured.exists())
        self.assertFalse(chain.exists())

        p = self.run_cli("capture", plan_id, "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        preview = json.loads(p.stdout)
        self.assertFalse(preview["saved"])
        self.assertTrue(preview["requires_confirmation"])
        self.assertIn("是否保留", preview["prompt"])
        self.assertFalse(captured.exists())

        edited = self.workspace / "drafts" / "dafu-product-edited.yaml"
        blueprint["title"] = "dafu 自定义产品（已复核修改）"
        blueprint["description"] = "用户确认修改后的 dafu 专属造数链路。"
        edited.write_text(yaml.safe_dump(blueprint, allow_unicode=True, sort_keys=False), encoding="utf-8")
        exported = self.workspace / "exported" / "dafu-product.yaml"
        p = self.run_cli("capture", plan_id, "--blueprint-file", str(edited),
                         "--confirm", "--output", str(exported), "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        saved = json.loads(p.stdout)
        self.assertTrue(saved["saved"])
        self.assertTrue(saved["modified_blueprint"])
        self.assertTrue(captured.exists())
        self.assertTrue(chain.exists())
        self.assertTrue(exported.exists())
        bp = yaml.safe_load(captured.read_text(encoding="utf-8"))
        self.assertEqual(bp["status"], "draft")
        self.assertEqual(bp["title"], "dafu 自定义产品（已复核修改）")
        self.assertEqual(bp["logic"], "dafu")
        self.assertEqual(bp["metadata"]["captured_logic"], "dafu")
        self.assertTrue(bp["metadata"]["modified_blueprint"])
        self.assertEqual(bp["metadata"]["environment"]["selected_logic"], "dafu")
        chain_data = json.loads(chain.read_text(encoding="utf-8"))
        self.assertEqual(chain_data["logic"], "dafu")
        self.assertTrue(chain_data["execution_chain"])


if __name__ == "__main__":
    unittest.main()
