# -*- coding: utf-8 -*-
"""数据蓝图目录、schema、模板与示例校验。"""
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

from qa_skill_common.data_blueprint.catalog import (  # noqa: E402
    catalog_logics,
    catalog_markdown,
    load_catalog,
    validate_catalog,
    write_catalog_markdown,
)
from qa_skill_common.data_blueprint.errors import BlueprintValidationError  # noqa: E402
from qa_skill_common.data_blueprint.schema import (  # noqa: E402
    load_blueprint,
    resolve_inputs,
    validate_blueprint_dict,
)
from qa_skill_common.data_blueprint.templating import (  # noqa: E402
    evaluate_when,
    resolve_preview,
    resolve_strict,
)

CATALOG = ROOT / "data-blueprints"


class CatalogContractTest(unittest.TestCase):
    def test_initial_catalog_is_valid_and_generated_doc_matches(self):
        self.assertEqual(validate_catalog(CATALOG), [])
        blueprints = load_catalog(CATALOG)
        self.assertIn("standard/master-data/product", blueprints)
        self.assertIn("standard/scenarios/routable-product", blueprints)
        self.assertEqual(
            (CATALOG / "CATALOG.md").read_text(encoding="utf-8"),
            catalog_markdown(blueprints),
        )
        logics = {x["id"]: x for x in catalog_logics(CATALOG)}
        self.assertEqual(logics["standard"]["label"], "标准")
        self.assertEqual(logics["standard"]["blueprints"], 5)
        self.assertIn("dafu", logics)
        self.assertIn("aolian", logics)

    def test_catalog_detects_stale_markdown_and_use_cycles(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "data-blueprints"
            shutil.copytree(CATALOG, root)
            (root / "CATALOG.md").write_text("stale\n", encoding="utf-8")
            problems = validate_catalog(root)
            self.assertTrue(any("CATALOG.md" in p for p in problems), problems)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "data-blueprints"
            shutil.copytree(CATALOG, root)
            target = root / "standard/scenarios/routable-product/blueprint.yaml"
            data = yaml.safe_load(target.read_text(encoding="utf-8"))
            data["steps"][0]["use"] = "standard/scenarios/routable-product"
            target.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
            problems = validate_catalog(root, check_markdown=False)
            self.assertTrue(any("循环依赖" in p for p in problems), problems)

    def test_environment_specific_logic_cannot_cross_reference_other_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "data-blueprints"
            shutil.copytree(CATALOG, root)
            base = yaml.safe_load((
                CATALOG / "standard/master-data/product/blueprint.yaml"
            ).read_text(encoding="utf-8"))
            for logic in ("dafu", "aolian"):
                target = root / logic / "master-data/product"
                target.mkdir(parents=True, exist_ok=True)
                bp = copy.deepcopy(base)
                bp["id"] = "{}/master-data/product".format(logic)
                bp["logic"] = logic
                bp["logic_label"] = logic
                # aolian 故意引用 dafu 的专属逻辑，必须被目录校验拒绝。
                if logic == "aolian":
                    bp["steps"] = [{"id": "product", "use": "dafu/master-data/product"}]
                (target / "blueprint.yaml").write_text(
                    yaml.safe_dump(bp, allow_unicode=True, sort_keys=False), encoding="utf-8")
                (root / logic / "master-data/README.md").write_text("# {}\n".format(logic), encoding="utf-8")
            problems = validate_catalog(root, check_markdown=False)
            self.assertTrue(any("不能引用" in p for p in problems), problems)

    def test_published_blueprint_requires_review_metadata_and_examples(self):
        bp = load_blueprint(CATALOG / "standard/master-data/product/blueprint.yaml")
        raw = copy.deepcopy(bp)
        raw.pop("reviewed_by", None)
        raw["examples"] = []
        with self.assertRaises(BlueprintValidationError) as ctx:
            validate_blueprint_dict(raw)
        joined = "\n".join(ctx.exception.errors)
        self.assertIn("reviewed_by", joined)
        self.assertIn("examples", joined)

    def test_unknown_step_field_is_rejected(self):
        bp = copy.deepcopy(load_blueprint(CATALOG / "standard/master-data/product/blueprint.yaml"))
        bp["steps"][0]["unknown_option"] = True
        with self.assertRaises(BlueprintValidationError) as ctx:
            validate_blueprint_dict(bp)
        self.assertIn("未允许字段", "\n".join(ctx.exception.errors))


class SchemaTemplateTest(unittest.TestCase):
    def test_auto_code_is_stable_by_name_across_plans(self):
        bp = load_blueprint(CATALOG / "standard/master-data/product/blueprint.yaml")
        a = resolve_inputs(bp, {"product.name": "无糖可乐"}, "plan-a")
        b = resolve_inputs(bp, {"product.name": "无糖可乐"}, "plan-b")
        self.assertEqual(a["product"]["code"], b["product"]["code"])
        self.assertTrue(a["product"]["code"].startswith("QA-PRODUCT-"))

    def test_required_input_and_type_validation(self):
        bp = load_blueprint(CATALOG / "standard/master-data/product/blueprint.yaml")
        with self.assertRaises(BlueprintValidationError):
            resolve_inputs(bp, {}, "plan-x")
        with self.assertRaises(BlueprintValidationError):
            resolve_inputs(bp, {"product.name": "x", "product.enabled": "yes"}, "plan-x")

    def test_templates_and_when_are_deterministic(self):
        ctx = {"inputs": {"items": [1, 2], "flag": True, "name": "A"}}
        self.assertEqual(resolve_strict("{{ inputs.items }}", ctx), [1, 2])
        self.assertEqual(resolve_strict("名称={{ inputs.name }}", ctx), "名称=A")
        self.assertTrue(evaluate_when("{{ inputs.flag }}", ctx))
        resolved, unresolved = resolve_preview(
            {"name": "{{ inputs.name }}", "id": "{{ product.id }}"}, ctx)
        self.assertEqual(resolved["name"], "A")
        self.assertEqual(resolved["id"], "{{ product.id }}")
        self.assertTrue(unresolved)


if __name__ == "__main__":
    unittest.main()
