# -*- coding: utf-8 -*-
"""离线/测试用内存环境适配器。

用于验证蓝图契约、依赖规划、审核门禁、幂等、恢复与清理逻辑，也可作为本地演示环境。
真实环境的 API/UI/导入适配器实现同一 EnvironmentAdapter 接口，不改变蓝图目录。
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

from ..errors import AdapterError
from ..naming import auto_code
from .base import EnvironmentAdapter

CAPABILITIES = {
    "product.ensure",
    "procedure.ensure",
    "process_route.ensure",
    "process_route.approve",
    "product_bom.ensure",
    "process_bom.ensure",
}
COLLECTIONS = {
    "product.ensure": "products",
    "procedure.ensure": "procedures",
    "process_route.ensure": "process_routes",
    "product_bom.ensure": "product_boms",
    "process_bom.ensure": "process_boms",
}
ID_PREFIX = {
    "products": "PROD",
    "procedures": "PROC",
    "process_routes": "ROUTE",
    "product_boms": "PBOM",
    "process_boms": "QBOM",
}


def _blank_state():
    return {
        "version": 1,
        "sequence": 0,
        "products": {},
        "procedures": {},
        "process_routes": {},
        "product_boms": {},
        "process_boms": {},
    }


def _num(value, label="数量"):
    if isinstance(value, bool):
        raise AdapterError("{}必须为数字".format(label))
    try:
        return float(value)
    except Exception as exc:
        raise AdapterError("{}必须为数字: {!r}".format(label, value)) from exc


class MemoryAdapter(EnvironmentAdapter):
    name = "memory"

    def __init__(self, config: dict | None = None, workspace: str | None = None):
        self.config = dict(config or {})
        self.workspace = Path(workspace).expanduser().resolve() if workspace else None
        state_file = self.config.get("state_file")
        self.state_file = None
        if state_file:
            path = Path(str(state_file)).expanduser()
            if not path.is_absolute() and self.workspace is not None:
                path = self.workspace / path
            self.state_file = path
        self.state = self._load_state()
        self._seed(self.config.get("seed") or {})

    def _load_state(self) -> dict:
        if self.state_file and self.state_file.exists():
            try:
                data = json.loads(self.state_file.read_text(encoding="utf-8"))
            except Exception as exc:
                raise AdapterError("读取 memory 状态失败: {}".format(exc)) from exc
            base = _blank_state()
            if isinstance(data, dict):
                base.update(data)
            for key in ("products", "procedures", "process_routes", "product_boms", "process_boms"):
                if not isinstance(base.get(key), dict):
                    base[key] = {}
            return base
        return _blank_state()

    def _save(self) -> None:
        if not self.state_file:
            return
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(self.state_file.suffix + ".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.state_file)

    def _seed(self, seed: dict) -> None:
        if not isinstance(seed, dict):
            return
        changed = False
        for collection in ("products", "procedures", "process_routes", "product_boms", "process_boms"):
            for raw in seed.get(collection) or []:
                if not isinstance(raw, dict):
                    continue
                item = copy.deepcopy(raw)
                rid = str(item.get("id") or "").strip()
                if not rid:
                    rid = self._next_id(collection)
                    item["id"] = rid
                if rid not in self.state[collection]:
                    item.setdefault("owner_plan_id", None)
                    item.setdefault("seeded", True)
                    if collection in ("products", "procedures"):
                        item.setdefault("enabled", True)
                        item.setdefault("name", "")
                        item.setdefault("code", "")
                        item.setdefault("type", "")
                        item.setdefault("family", "")
                        item.setdefault("kind", "product" if collection == "products" else "")
                    if collection == "process_routes":
                        item.setdefault("procedure_ids", [])
                        item.setdefault("status", "approved")
                        item.setdefault("enabled", True)
                    self.state[collection][rid] = item
                    changed = True
        if changed:
            self._save()

    def _next_id(self, collection: str) -> str:
        self.state["sequence"] = int(self.state.get("sequence", 0)) + 1
        return "MEM-{}-{:04d}".format(ID_PREFIX.get(collection, "ITEM"), self.state["sequence"])

    def _commit(self):
        self._save()

    def capabilities(self) -> set[str]:
        return set(CAPABILITIES)

    def environment_snapshot(self) -> dict:
        return {"adapter": "memory", "name": str(self.config.get("name") or "memory")}

    # ---------------- helpers ----------------
    def _public(self, collection: str, record: dict) -> dict:
        if collection == "process_routes":
            out = copy.deepcopy(record)
            out["procedures"] = [
                self._public("procedures", self.state["procedures"][pid])
                for pid in record.get("procedure_ids") or []
                if pid in self.state["procedures"]
            ]
            out.pop("procedure_ids", None)
            return out
        return copy.deepcopy(record)

    def _read(self, collection: str, record_id: str, *, public: bool = True):
        record = self.state.get(collection, {}).get(str(record_id))
        if not record:
            return None
        return self._public(collection, record) if public else copy.deepcopy(record)

    def _matches_ref(self, record: dict, ref) -> bool:
        if isinstance(ref, dict):
            if "use_existing" in ref:
                ref = ref["use_existing"]
            elif "use" in ref:
                ref = ref["use"]
            elif "id" in ref or "code" in ref or "name" in ref:
                checks = []
                if ref.get("id"):
                    checks.append(str(record.get("id") or "") == str(ref["id"]))
                if ref.get("code"):
                    checks.append(str(record.get("code") or "") == str(ref["code"]))
                if ref.get("name"):
                    checks.append(str(record.get("name") or "") == str(ref["name"]))
                return bool(checks) and all(checks)
            else:
                return False
        if isinstance(ref, bool) or ref is None:
            return False
        value = str(ref).strip()
        if not value:
            return False
        return value in (str(record.get("id") or ""), str(record.get("code") or ""), str(record.get("name") or ""))

    def _resolve_one(self, collection: str, ref, label: str) -> dict:
        if isinstance(ref, dict) and ("use_existing" in ref or "use" in ref):
            ref = ref.get("use_existing", ref.get("use"))
        matches = [r for r in self.state[collection].values() if self._matches_ref(r, ref)]
        if not matches:
            raise AdapterError("未找到{}: {!r}".format(label, ref))
        if len(matches) > 1:
            details = ", ".join("{}:{}".format(x.get("id"), x.get("name")) for x in matches[:5])
            raise AdapterError("{}匹配到多条记录: {} ({})".format(label, ref, details))
        return matches[0]

    def _meaningful_code(self, code):
        return isinstance(code, str) and code.strip() and code.strip().lower() != "auto"

    def _find_candidates_by_name_code(self, collection: str, spec: dict) -> list[dict]:
        name = spec.get("name")
        code = spec.get("code")
        out = []
        for record in self.state[collection].values():
            code_match = self._meaningful_code(code) and str(record.get("code") or "") == str(code).strip()
            name_match = name is not None and str(record.get("name") or "") == str(name).strip()
            if code_match or name_match:
                out.append(self._public(collection, record))
        return sorted(out, key=lambda x: str(x.get("id") or ""))

    def _procedure_requirements(self, items, *, create_if_missing: bool, context: dict) -> list[dict]:
        if items is None:
            items = []
        if not isinstance(items, list):
            raise AdapterError("工序列表必须为数组")
        plan_id = str((context or {}).get("plan_id") or "data-plan")
        resolved = []
        seen_ids = set()
        for idx, item in enumerate(items):
            spec = None
            existing_ref = None
            if isinstance(item, str):
                existing_ref = item
            elif isinstance(item, dict):
                if "use_existing" in item or "use" in item:
                    existing_ref = item.get("use_existing", item.get("use"))
                elif "create" in item or "ensure" in item:
                    spec = item.get("create", item.get("ensure"))
                    if isinstance(spec, str):
                        spec = {"name": spec}
                elif "name" in item or "code" in item:
                    spec = item
                else:
                    raise AdapterError("工序[{}]格式错误: {}".format(idx, item))
            else:
                raise AdapterError("工序[{}]格式错误: {!r}".format(idx, item))
            if existing_ref is not None:
                proc = self._resolve_one("procedures", existing_ref, "已有工序")
            else:
                if not isinstance(spec, dict) or not str(spec.get("name") or "").strip():
                    raise AdapterError("新建工序[{}]缺少 name".format(idx))
                name = str(spec["name"]).strip()
                code = spec.get("code")
                ptype = str(spec.get("type") or "").strip()
                candidates = self._find_candidates_by_name_code("procedures", {"name": name, "code": code})
                if len(candidates) > 1:
                    raise AdapterError("工序匹配到多条记录: {}".format(name))
                if candidates:
                    proc = candidates[0]
                    mismatches = []
                    if self._meaningful_code(code) and str(proc.get("code") or "") != str(code).strip():
                        mismatches.append("code")
                    if ptype and str(proc.get("type") or "") != ptype:
                        mismatches.append("type")
                    if mismatches:
                        raise AdapterError("已有工序 {} 与蓝图配置不一致: {}".format(name, ", ".join(mismatches)))
                elif create_if_missing:
                    proc_code = str(code).strip() if self._meaningful_code(code) else auto_code(plan_id, "procedure", name)
                    proc = {
                        "id": self._next_id("procedures"),
                        "name": name,
                        "code": proc_code,
                        "type": ptype,
                        "enabled": bool(spec.get("enabled", True)),
                        "owner_plan_id": plan_id,
                    }
                    self.state["procedures"][proc["id"]] = proc
                else:
                    proc = {"_missing": True, "name": name, "code": code or "", "type": ptype}
            pid = proc.get("id")
            if pid:
                if pid in seen_ids:
                    raise AdapterError("同一工艺路线中工序重复: {}".format(proc.get("name") or pid))
                seen_ids.add(pid)
            resolved.append(proc)
        return resolved

    def _normalize_bom_items(self, items, *, route_record: dict | None = None) -> list[dict]:
        if items is None:
            items = []
        if not isinstance(items, list):
            raise AdapterError("BOM 明细必须为数组")
        out = []
        for idx, item in enumerate(items):
            if isinstance(item, str):
                comp_ref = item
                qty = 1
                proc_ref = None
            elif isinstance(item, dict):
                comp_ref = item.get("component_ref") or item.get("component")
                if isinstance(comp_ref, dict) and ("use_existing" in comp_ref or "use" in comp_ref):
                    comp_ref = comp_ref.get("use_existing", comp_ref.get("use"))
                qty = item.get("quantity")
                proc_ref = item.get("procedure_ref") or item.get("procedure")
            else:
                raise AdapterError("BOM 明细[{}]格式错误".format(idx))
            if comp_ref is None or str(comp_ref).strip() == "":
                raise AdapterError("BOM 明细[{}]缺少 component_ref".format(idx))
            if qty is None:
                raise AdapterError("BOM 明细[{}]缺少 quantity".format(idx))
            qty_num = _num(qty, "BOM 明细数量")
            comp = self._resolve_one("products", comp_ref, "BOM 组件")
            proc_id = ""
            if proc_ref is not None and route_record is not None:
                route_procs = [self.state["procedures"].get(pid) for pid in route_record.get("procedure_ids") or []]
                route_procs = [p for p in route_procs if p]
                matches = [p for p in route_procs if self._matches_ref(p, proc_ref)]
                if not matches:
                    raise AdapterError("工艺 BOM 引用的工序不在路线中: {!r}".format(proc_ref))
                if len(matches) > 1:
                    raise AdapterError("工艺 BOM 工序引用匹配多条: {!r}".format(proc_ref))
                proc_id = matches[0]["id"]
            out.append({
                "component_id": comp["id"],
                "component_code": comp.get("code", ""),
                "component_name": comp.get("name", ""),
                "quantity": qty_num,
                "procedure_id": proc_id,
            })
        return out

    def _bom_signature(self, items: list[dict]) -> list[tuple]:
        return sorted((
            str(x.get("component_id") or ""),
            round(float(x.get("quantity") or 0), 8),
            str(x.get("procedure_id") or ""),
        ) for x in items or [])

    def _route_descriptor(self, proc: dict) -> tuple:
        return (
            str(proc.get("id") or ""),
            str(proc.get("name") or ""),
            str(proc.get("code") or ""),
            str(proc.get("type") or ""),
        )

    def _same_procedure(self, actual: dict, expected: dict) -> bool:
        if expected.get("_missing"):
            return False
        if expected.get("id"):
            return actual.get("id") == expected.get("id")
        if self._meaningful_code(expected.get("code")) and str(actual.get("code") or "") != str(expected.get("code")):
            return False
        if expected.get("name") and actual.get("name") != expected.get("name"):
            return False
        if expected.get("type") and str(actual.get("type") or "") != str(expected.get("type")):
            return False
        return True

    def _public_bom(self, record: dict) -> dict:
        return copy.deepcopy(record)

    # ---------------- adapter contract ----------------
    def find(self, capability: str, spec: dict, context: dict | None = None) -> list[dict]:
        if capability not in CAPABILITIES:
            raise AdapterError("memory adapter 不支持能力: {}".format(capability))
        spec = spec or {}
        if capability == "product.ensure":
            return self._find_candidates_by_name_code("products", spec)
        if capability == "procedure.ensure":
            return self._find_candidates_by_name_code("procedures", spec)
        if capability == "process_route.ensure":
            try:
                product = self._resolve_one("products", spec.get("product"), "产品")
            except AdapterError:
                return []
            out = []
            for rec in self.state["process_routes"].values():
                if rec.get("product") == product["id"] and rec.get("name") == spec.get("name"):
                    out.append(self._public("process_routes", rec))
            return sorted(out, key=lambda x: str(x.get("id")))
        if capability == "product_bom.ensure":
            try:
                product = self._resolve_one("products", spec.get("product"), "产品")
            except AdapterError:
                return []
            return [self._public_bom(r) for r in sorted(
                self.state["product_boms"].values(), key=lambda x: str(x.get("id"))
            ) if r.get("product") == product["id"]]
        if capability == "process_bom.ensure":
            try:
                route = self._resolve_one("process_routes", spec.get("route"), "工艺路线")
            except AdapterError:
                return []
            return [self._public_bom(r) for r in sorted(
                self.state["process_boms"].values(), key=lambda x: str(x.get("id"))
            ) if r.get("route") == route["id"]]
        if capability == "process_route.approve":
            try:
                route = self._resolve_one("process_routes", spec.get("route"), "工艺路线")
            except AdapterError:
                return []
            return [self._public("process_routes", route)]
        return []

    def compare(self, capability: str, record: dict, spec: dict,
                context: dict | None = None) -> list[str]:
        if capability not in CAPABILITIES:
            raise AdapterError("memory adapter 不支持能力: {}".format(capability))
        spec = spec or {}
        collection = COLLECTIONS.get(capability)
        current = self._read(collection, record.get("id")) if collection else None
        if current is None:
            return ["对象不存在: {}".format(record.get("id"))]
        issues = []
        if capability == "product.ensure":
            for key in ("name", "family", "enabled"):
                if key in spec and current.get(key) != spec.get(key):
                    issues.append("{} 不一致: 期望 {!r} 实际 {!r}".format(
                        key, spec.get(key), current.get(key)))
            if self._meaningful_code(spec.get("code")) and current.get("code") != spec.get("code"):
                issues.append("code 不一致: 期望 {!r} 实际 {!r}".format(spec.get("code"), current.get("code")))
        elif capability == "procedure.ensure":
            for key in ("name", "type", "enabled"):
                if key in spec and current.get(key) != spec.get(key):
                    issues.append("{} 不一致".format(key))
            if self._meaningful_code(spec.get("code")) and current.get("code") != spec.get("code"):
                issues.append("code 不一致")
        elif capability == "process_route.ensure":
            try:
                product = self._resolve_one("products", spec.get("product"), "产品")
            except AdapterError as exc:
                return [str(exc)]
            if current.get("name") != spec.get("name"):
                issues.append("工艺路线名称不一致")
            if current.get("product") != product["id"]:
                issues.append("工艺路线产品不一致")
            if "enabled" in spec and current.get("enabled") != spec.get("enabled"):
                issues.append("工艺路线启用状态不一致")
            try:
                expected = self._procedure_requirements(
                    spec.get("procedures") or [], create_if_missing=False, context=context or {})
            except AdapterError as exc:
                issues.append(str(exc))
                expected = []
            actual = current.get("procedures") or []
            if len(actual) != len(expected):
                issues.append("工序数量不一致: 期望 {} 实际 {}".format(len(expected), len(actual)))
            else:
                for idx, (a, e) in enumerate(zip(actual, expected)):
                    if not self._same_procedure(a, e):
                        issues.append("第 {} 道工序不一致".format(idx + 1))
        elif capability in ("product_bom.ensure", "process_bom.ensure"):
            parent_key = "product" if capability == "product_bom.ensure" else "route"
            parent_collection = "products" if parent_key == "product" else "process_routes"
            try:
                parent = self._resolve_one(parent_collection, spec.get(parent_key), parent_key)
            except AdapterError as exc:
                return [str(exc)]
            if current.get(parent_key) != parent["id"]:
                issues.append("{} 不一致".format(parent_key))
            if "enabled" in spec and current.get("enabled") != spec.get("enabled"):
                issues.append("启用状态不一致")
            try:
                route_record = parent if capability == "process_bom.ensure" else None
                expected_items = self._normalize_bom_items(spec.get("items") or [], route_record=route_record)
            except AdapterError as exc:
                issues.append(str(exc))
                expected_items = []
            if self._bom_signature(current.get("items") or []) != self._bom_signature(expected_items):
                issues.append("BOM 明细不一致")
        return issues

    def create(self, capability: str, spec: dict, context: dict | None = None) -> dict:
        if capability not in CAPABILITIES:
            raise AdapterError("memory adapter 不支持能力: {}".format(capability))
        spec = spec or {}
        plan_id = str((context or {}).get("plan_id") or "data-plan")
        if capability == "product.ensure":
            name = str(spec.get("name") or "").strip()
            if not name:
                raise AdapterError("产品缺少 name")
            code = spec.get("code")
            code = str(code).strip() if self._meaningful_code(code) else auto_code(plan_id, "product", name)
            rec = {
                "id": self._next_id("products"),
                "name": name,
                "code": code,
                "family": spec.get("family") or "",
                "enabled": bool(spec.get("enabled", True)),
                "kind": spec.get("kind") or "product",
                "owner_plan_id": plan_id,
            }
            self.state["products"][rec["id"]] = rec
            self._commit()
            return self._public("products", rec)
        if capability == "procedure.ensure":
            name = str(spec.get("name") or "").strip()
            if not name:
                raise AdapterError("工序缺少 name")
            code = spec.get("code")
            code = str(code).strip() if self._meaningful_code(code) else auto_code(plan_id, "procedure", name)
            rec = {
                "id": self._next_id("procedures"),
                "name": name,
                "code": code,
                "type": str(spec.get("type") or ""),
                "enabled": bool(spec.get("enabled", True)),
                "owner_plan_id": plan_id,
            }
            self.state["procedures"][rec["id"]] = rec
            self._commit()
            return self._public("procedures", rec)
        if capability == "process_route.ensure":
            product = self._resolve_one("products", spec.get("product"), "产品")
            name = str(spec.get("name") or "").strip()
            if not name:
                raise AdapterError("工艺路线缺少 name")
            procs = self._procedure_requirements(
                spec.get("procedures") or [], create_if_missing=True, context={"plan_id": plan_id})
            code = spec.get("code")
            code = str(code).strip() if self._meaningful_code(code) else auto_code(plan_id, "process_route", name)
            rec = {
                "id": self._next_id("process_routes"),
                "name": name,
                "code": code,
                "product": product["id"],
                "procedure_ids": [p["id"] for p in procs],
                "enabled": bool(spec.get("enabled", True)),
                "status": "draft",
                "owner_plan_id": plan_id,
            }
            self.state["process_routes"][rec["id"]] = rec
            self._commit()
            return self._public("process_routes", rec)
        if capability == "product_bom.ensure":
            product = self._resolve_one("products", spec.get("product"), "产品")
            items = self._normalize_bom_items(spec.get("items") or [])
            rec = {
                "id": self._next_id("product_boms"),
                "product": product["id"],
                "items": items,
                "enabled": bool(spec.get("enabled", True)),
                "owner_plan_id": plan_id,
            }
            self.state["product_boms"][rec["id"]] = rec
            self._commit()
            return self._public_bom(rec)
        if capability == "process_bom.ensure":
            route = self._resolve_one("process_routes", spec.get("route"), "工艺路线")
            items = self._normalize_bom_items(spec.get("items") or [], route_record=route)
            rec = {
                "id": self._next_id("process_boms"),
                "route": route["id"],
                "items": items,
                "enabled": bool(spec.get("enabled", True)),
                "owner_plan_id": plan_id,
            }
            self.state["process_boms"][rec["id"]] = rec
            self._commit()
            return self._public_bom(rec)
        raise AdapterError("该能力不能直接 create: {}".format(capability))

    def update(self, capability: str, record: dict, spec: dict,
               context: dict | None = None) -> dict:
        if capability not in CAPABILITIES or capability == "process_route.approve":
            raise AdapterError("memory adapter 不支持更新能力: {}".format(capability))
        collection = COLLECTIONS[capability]
        current = self.state[collection].get(str(record.get("id")))
        if not current:
            raise AdapterError("对象不存在: {}".format(record.get("id")))
        plan_id = str((context or {}).get("plan_id") or current.get("owner_plan_id") or "data-plan")
        if capability == "product.ensure":
            name = str(spec.get("name") or current.get("name") or "").strip()
            code = spec.get("code")
            current.update({
                "name": name,
                "code": str(code).strip() if self._meaningful_code(code) else current.get("code") or auto_code(plan_id, "product", name),
                "family": spec.get("family") if "family" in spec else current.get("family", ""),
                "enabled": bool(spec.get("enabled", current.get("enabled", True))),
            })
            self._commit()
            return self._public("products", current)
        if capability == "procedure.ensure":
            current.update({
                "name": str(spec.get("name") or current.get("name") or "").strip(),
                "type": spec.get("type") if "type" in spec else current.get("type", ""),
                "enabled": bool(spec.get("enabled", current.get("enabled", True))),
            })
            code = spec.get("code")
            if self._meaningful_code(code):
                current["code"] = str(code).strip()
            self._commit()
            return self._public("procedures", current)
        if capability == "process_route.ensure":
            product = self._resolve_one("products", spec.get("product"), "产品")
            procs = self._procedure_requirements(
                spec.get("procedures") or [], create_if_missing=True, context={"plan_id": plan_id})
            current.update({
                "name": str(spec.get("name") or current.get("name") or "").strip(),
                "product": product["id"],
                "procedure_ids": [p["id"] for p in procs],
                "enabled": bool(spec.get("enabled", current.get("enabled", True))),
            })
            self._commit()
            return self._public("process_routes", current)
        if capability == "product_bom.ensure":
            product = self._resolve_one("products", spec.get("product"), "产品")
            current.update({
                "product": product["id"],
                "items": self._normalize_bom_items(spec.get("items") or []),
                "enabled": bool(spec.get("enabled", current.get("enabled", True))),
            })
            self._commit()
            return self._public_bom(current)
        if capability == "process_bom.ensure":
            route = self._resolve_one("process_routes", spec.get("route"), "工艺路线")
            current.update({
                "route": route["id"],
                "items": self._normalize_bom_items(spec.get("items") or [], route_record=route),
                "enabled": bool(spec.get("enabled", current.get("enabled", True))),
            })
            self._commit()
            return self._public_bom(current)
        raise AdapterError("该能力不能直接 update: {}".format(capability))

    def transition(self, capability: str, spec: dict, context: dict | None = None) -> dict:
        if capability != "process_route.approve":
            raise AdapterError("memory adapter 不支持转移能力: {}".format(capability))
        route = self._resolve_one("process_routes", (spec or {}).get("route"), "工艺路线")
        route["status"] = "approved"
        self._commit()
        return self._public("process_routes", route)

    def verify(self, capability: str, record: dict, spec: dict,
               context: dict | None = None) -> list[str]:
        if capability not in CAPABILITIES:
            return ["memory adapter 不支持能力: {}".format(capability)]
        if capability == "process_route.approve":
            try:
                route = self._resolve_one("process_routes", (spec or {}).get("route"), "工艺路线")
            except AdapterError as exc:
                return [str(exc)]
            return [] if route.get("status") == "approved" else [
                "工艺路线未达到 approved 状态，当前为 {}".format(route.get("status"))
            ]
        try:
            return self.compare(capability, record, spec, context=context)
        except AdapterError as exc:
            return [str(exc)]

    # ---------------- cleanup ----------------
    def _is_referenced(self, collection: str, rid: str) -> bool:
        if collection == "products":
            for route in self.state["process_routes"].values():
                if route.get("product") == rid:
                    return True
            for bom in self.state["product_boms"].values():
                if bom.get("product") == rid or any(i.get("component_id") == rid for i in bom.get("items") or []):
                    return True
            for bom in self.state["process_boms"].values():
                if any(i.get("component_id") == rid for i in bom.get("items") or []):
                    return True
        elif collection == "procedures":
            for route in self.state["process_routes"].values():
                if rid in (route.get("procedure_ids") or []):
                    return True
            for bom in self.state["process_boms"].values():
                if any(i.get("procedure_id") == rid for i in bom.get("items") or []):
                    return True
        return False

    def cleanup(self, capability: str, record: dict, context: dict | None = None) -> dict:
        plan_id = str((context or {}).get("plan_id") or "")
        rid = str((record or {}).get("id") or "")
        if capability == "process_route.approve":
            return {"status": "skipped", "reason": "transition_not_owned", "record_id": rid}
        collection = COLLECTIONS.get(capability)
        if not collection:
            return {"status": "failed", "reason": "unsupported_capability", "record_id": rid}
        current = self.state[collection].get(rid)
        if not current:
            return {"status": "cleaned", "already_absent": True, "record_id": rid}
        if current.get("owner_plan_id") != plan_id:
            return {"status": "retained", "reason": "not_owned", "record_id": rid}
        if capability == "process_route.ensure":
            proc_ids = list(current.get("procedure_ids") or [])
            self.state["process_routes"].pop(rid, None)
            removed_procs = []
            for pid in proc_ids:
                proc = self.state["procedures"].get(pid)
                if not proc or proc.get("owner_plan_id") != plan_id:
                    continue
                if not self._is_referenced("procedures", pid):
                    self.state["procedures"].pop(pid, None)
                    removed_procs.append(pid)
            self._commit()
            return {"status": "cleaned", "record_id": rid, "related_removed": removed_procs}
        if capability in ("product.ensure", "procedure.ensure") and self._is_referenced(collection, rid):
            return {"status": "retained", "reason": "still_referenced", "record_id": rid}
        self.state[collection].pop(rid, None)
        self._commit()
        return {"status": "cleaned", "record_id": rid}
