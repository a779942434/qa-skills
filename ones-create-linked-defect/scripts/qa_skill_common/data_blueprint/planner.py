# -*- coding: utf-8 -*-
"""蓝图依赖展开、输入解析、计划预检与人工复核收集。"""
from __future__ import annotations

import copy
from datetime import datetime
from pathlib import Path

from .adapters import load_adapter
from .adapters.base import EnvironmentAdapter
from .catalog import (
    blueprint_snapshots, catalog_logics, load_catalog, snapshot_hash, snapshots_from_root,
)
from .errors import AdapterError, BlueprintValidationError, DataBlueprintError
from .naming import make_plan_id
from .review import render_review
from .schema import load_blueprint, resolve_inputs, validate_blueprint_dict
from .store import PlanStore
from .templating import evaluate_when, flatten_mapping, has_template, resolve_preview

TARGET_BLUEPRINT_STATUS = ("published",)


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _join_path(prefix: str, step_id: str) -> str:
    if not prefix:
        return step_id
    if prefix == step_id or prefix.rsplit(".", 1)[-1] == step_id:
        return prefix
    return "{}.{}".format(prefix, step_id)


def _dedupe_review(items: list[dict]) -> list[dict]:
    out = []
    seen = set()
    for item in items:
        key = (item.get("path"), item.get("kind"), item.get("title"))
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


class Planner:
    def __init__(self, *, root: str | Path | None = None, inputs: dict | None = None,
                 profile_path: str | Path | None = None,
                 adapter: EnvironmentAdapter | None = None,
                 workspace: str | Path | None = None,
                 store_dir: str | Path | None = None,
                 plan_id: str | None = None,
                 allow_draft: bool = False,
                 logic: str | None = None):
        self.catalog_root = root
        self.inputs_flat = dict(inputs or {})
        self.profile_path = str(Path(profile_path).expanduser().resolve()) if profile_path else ""
        self.adapter = adapter
        self.loaded = None
        self.workspace = Path(workspace).expanduser().resolve() if workspace else None
        self.store = PlanStore(store_dir) if store_dir else None
        self.plan_id = plan_id
        self.allow_draft = bool(allow_draft)
        self.logic = str(logic or "").strip().lower()
        self.blocked: list[dict] = []
        self.warnings: list[str] = []
        self.previews: list[dict] = []
        self.review_items: list[dict] = []

    def _resolve_root(self, target: str):
        """解析蓝图 ID/文件与造数逻辑；未指定逻辑时明确提示用户选择。"""
        target_text = str(target or "").strip()
        target_path = Path(target_text).expanduser()
        if target_path.is_file():
            root_bp = load_blueprint(target_path)
            blueprints = load_catalog(self.catalog_root)
            if self.logic and self.logic != root_bp["logic"]:
                raise BlueprintValidationError([
                    "蓝图文件逻辑为 {}，与所选造数逻辑 {} 不一致".format(root_bp["logic"], self.logic)
                ])
            self.logic = root_bp["logic"]
            self.allow_draft = True  # 用户显式提供的自定义蓝图文件允许以草稿执行并捕获
            snapshots = snapshots_from_root(root_bp, blueprints)
            return root_bp, snapshots, "file", str(target_path.resolve())
        if target_text.endswith(('.yaml', '.yml')) and not target_path.exists():
            raise BlueprintValidationError(["蓝图文件不存在: {}".format(target_text)])
        blueprints = load_catalog(self.catalog_root)
        requested = target_text
        if requested in blueprints:
            root = blueprints[requested]
            if self.logic and self.logic != root["logic"]:
                raise BlueprintValidationError([
                    "蓝图 {} 的造数逻辑为 {}，与所选 {} 不一致".format(
                        requested, root["logic"], self.logic)
                ])
            self.logic = root["logic"]
            root, snapshots = blueprint_snapshots(self.catalog_root, requested)
            return root, snapshots, "catalog", ""
        if not self.logic:
            options = catalog_logics(self.catalog_root)
            text = " / ".join("{}({})".format(x["label"], x["id"]) for x in options) or "标准(standard)"
            raise BlueprintValidationError([
                "必须先确认造数逻辑：{}；请传 logic/--logic，或使用完整蓝图 ID（如 standard/master-data/product）".format(text)
            ])
        candidate = "{}/{}".format(self.logic, requested)
        if candidate not in blueprints:
            available = [bid for bid in blueprints if bid.startswith(self.logic + "/")]
            hint = "；该逻辑下可用蓝图：{}".format("、".join(available)) if available else "；该逻辑下暂无可用蓝图"
            raise BlueprintValidationError([
                "造数逻辑 {} 下没有蓝图 {}{}".format(self.logic, requested, hint)
            ])
        root, snapshots = blueprint_snapshots(self.catalog_root, candidate)
        return root, snapshots, "catalog", ""

    def _profile_supported_logics(self) -> list[str]:
        if self.loaded is None:
            return [self.logic] if self.logic else []
        profile = self.loaded.profile or {}
        raw = profile.get("supported_logics")
        if isinstance(raw, str):
            raw = [raw]
        if not isinstance(raw, list):
            raw = []
        supported = [str(x).strip().lower() for x in raw if str(x).strip()]
        if not supported and profile.get("logic"):
            supported = ["standard", str(profile["logic"]).strip().lower()]
        if not supported:
            supported = ["standard"]
        if "standard" not in supported:
            supported.insert(0, "standard")
        return supported

    def _load_adapter(self):
        if self.adapter is not None:
            return self.adapter
        if not self.profile_path:
            return None
        if self.workspace is None:
            from .. import paths
            self.workspace = paths.workspace_root()
        self.loaded = load_adapter(self.profile_path, self.workspace)
        self.adapter = self.loaded.adapter
        return self.adapter

    def _check_status(self, bp: dict, is_root: bool = False):
        status = str(bp.get("status") or "")
        if status == "deprecated":
            self.blocked.append({"path": bp["id"], "reason": "蓝图状态为 deprecated，禁止生成新计划"})
            return
        if status not in TARGET_BLUEPRINT_STATUS and not self.allow_draft:
            self.blocked.append({
                "path": bp["id"],
                "reason": "蓝图状态为 {}；仅 published 可执行（调试可用 --allow-draft）".format(status),
            })

    def _preview_capability(self, step: dict, path: str, spec: dict, unresolved: bool,
                            local_context: dict, bp: dict):
        cap = step["capability"]
        op = step.get("operation") or "ensure"
        issues = []
        decision = "runtime"
        if self.adapter is not None:
            try:
                caps = set(self.adapter.capabilities())
            except Exception as exc:
                caps = set()
                issues.append("适配器能力查询失败: {}".format(exc))
            if cap not in caps:
                reason = "当前环境适配器不支持能力 {}".format(cap)
                self.blocked.append({"path": path, "reason": reason})
                decision = "blocked"
                issues.append(reason)
            elif op == "ensure" and not unresolved:
                try:
                    candidates = self.adapter.find(cap, spec, self._adapter_context(local_context))
                    mode = step.get("mode") or "ensure"
                    policy = step.get("on_conflict") or "block"
                    if len(candidates) == 0:
                        if mode in ("reuse_only", "require_existing"):
                            reason = "要求复用/必须存在，但未找到已有对象"
                            self.blocked.append({"path": path, "reason": reason})
                            decision = "blocked"
                            issues.append(reason)
                        else:
                            decision = "create"
                    elif len(candidates) > 1:
                        reason = "匹配到多条已有记录: {}".format(
                            ", ".join(str(x.get("id")) for x in candidates[:5]))
                        self.blocked.append({"path": path, "reason": reason})
                        decision = "blocked"
                        issues.append(reason)
                    else:
                        existing = candidates[0]
                        mismatches = self.adapter.compare(cap, existing, spec, self._adapter_context(local_context))
                        if not mismatches:
                            decision = "reuse"
                        elif policy == "clone":
                            decision = "clone"
                            issues.extend(mismatches)
                        elif policy == "update_owned":
                            decision = "update_owned"
                            issues.extend(mismatches)
                        else:
                            reason = "存在同名/同编码对象但配置不一致: {}".format("; ".join(mismatches))
                            self.blocked.append({"path": path, "reason": reason})
                            decision = "blocked"
                            issues.extend(mismatches)
                except (AdapterError, DataBlueprintError) as exc:
                    reason = str(exc)
                    self.blocked.append({"path": path, "reason": reason})
                    decision = "blocked"
                    issues.append(reason)
            elif op == "transition":
                decision = "runtime"
        else:
            decision = "runtime"
        self.previews.append({
            "path": path,
            "type": "capability",
            "capability": cap,
            "operation": op,
            "mode": step.get("mode", "ensure") if op == "ensure" else "",
            "on_conflict": step.get("on_conflict", "block") if op == "ensure" else "",
            "review_required": bool(step.get("review_required")),
            "spec": spec,
            "unresolved": bool(unresolved),
            "decision": decision,
            "issues": issues,
            "description": step.get("description", ""),
        })
        if step.get("review_required"):
            self.review_items.append({
                "path": path, "kind": "step", "capability": cap,
                "title": step.get("description") or cap,
                "name": spec.get("name") if isinstance(spec, dict) else "",
            })

    def _adapter_context(self, local_context: dict) -> dict:
        ctx = copy.deepcopy(local_context)
        ctx["plan_id"] = self.plan_id
        return ctx

    def _walk(self, bp: dict, inputs_nested: dict, snapshots: dict,
              prefix: str = "", parent_preview_context: dict | None = None):
        self._check_status(bp, is_root=(prefix == ""))
        if bp.get("review_required"):
            self.review_items.append({
                "path": prefix or bp["id"], "kind": "blueprint",
                "title": "{}（整份蓝图需人工确认）".format(bp.get("title") or bp["id"]),
            })
        local_context = {"inputs": inputs_nested}
        for step in bp.get("steps") or []:
            sid = step["id"]
            path = _join_path(prefix, sid)
            try:
                active = evaluate_when(step.get("when"), {"inputs": inputs_nested})
            except Exception as exc:
                self.blocked.append({"path": path, "reason": "when 条件无法解析: {}".format(exc)})
                self.previews.append({"path": path, "type": "skipped", "reason": "when_error"})
                continue
            if not active:
                self.previews.append({"path": path, "type": "skipped", "reason": "when_false"})
                continue
            if step.get("use"):
                child_id = step["use"]
                child = snapshots.get(child_id)
                if child is None:
                    self.blocked.append({"path": path, "reason": "未找到子蓝图 {}".format(child_id)})
                    continue
                child_with_preview, unresolved = resolve_preview(
                    step.get("with") or {}, local_context)
                unresolved = bool(unresolved or has_template(child_with_preview))
                try:
                    child_inputs = resolve_inputs(
                        child, child_with_preview, self.plan_id, allow_unresolved=True)
                except BlueprintValidationError as exc:
                    self.blocked.extend([{"path": path, "reason": x} for x in exc.errors])
                    self.previews.append({
                        "path": path, "type": "use", "blueprint_id": child_id,
                        "inputs": child_with_preview, "unresolved": unresolved,
                        "decision": "blocked",
                    })
                    continue
                self.previews.append({
                    "path": path, "type": "use", "blueprint_id": child_id,
                    "inputs": flatten_mapping(child_inputs), "unresolved": unresolved,
                    "decision": "runtime" if unresolved else "create",
                })
                if step.get("review_required"):
                    self.review_items.append({
                        "path": path, "kind": "group",
                        "title": step.get("description") or "组合蓝图 {}".format(child_id),
                    })
                self._walk(child, child_inputs, snapshots, prefix=path)
                continue
            spec, unresolved = resolve_preview(step.get("with") or {}, local_context)
            unresolved = bool(unresolved or has_template(spec))
            self._preview_capability(step, path, spec, unresolved, local_context, bp)
        return

    def build(self, blueprint_id: str) -> dict:
        root_bp, snapshots, source_kind, source_path = self._resolve_root(blueprint_id)
        self.plan_id = self.plan_id or make_plan_id(root_bp["id"])
        root_inputs = resolve_inputs(root_bp, self.inputs_flat, self.plan_id)
        self._load_adapter()
        supported_logics = self._profile_supported_logics()
        if self.logic and self.logic not in supported_logics:
            self.blocked.append({
                "path": root_bp["id"],
                "reason": "当前环境 profile 未启用造数逻辑 {}；可选：{}".format(
                    self.logic, " / ".join(supported_logics)),
            })
        self._walk(root_bp, root_inputs, snapshots)
        self.review_items = _dedupe_review(self.review_items)
        review_required = bool(root_bp.get("review_required") or self.review_items)
        env = {}
        if self.loaded is not None:
            env = dict(self.loaded.environment)
            env["profile_path"] = str(self.loaded.profile_path)
        elif self.profile_path:
            env = {"profile_path": self.profile_path}
        env["selected_logic"] = self.logic
        env["supported_logics"] = supported_logics
        capture_on_success = bool(
            source_kind == "file" or root_bp.get("status") != "published"
            or (root_bp.get("metadata") or {}).get("capture_on_success")
        )
        plan = {
            "plan_id": self.plan_id,
            "created_at": _now(),
            "status": "blocked" if self.blocked else ("needs_review" if review_required else "planned"),
            "blueprint_id": root_bp["id"],
            "blueprint_version": root_bp.get("version"),
            "blueprint_hash": snapshot_hash(snapshots),
            "logic": root_bp.get("logic"),
            "logic_label": root_bp.get("logic_label"),
            "blueprint_source": source_kind,
            "source_path": source_path,
            "capture_on_success": capture_on_success,
            "blueprints": copy.deepcopy(snapshots),
            "inputs": root_inputs,
            "env": env,
            "allow_draft": self.allow_draft,
            "review_required": review_required,
            "review_items": self.review_items,
            "previews": self.previews,
            "blocked": self.blocked,
            "warnings": self.warnings,
            "blueprint_outputs": copy.deepcopy(root_bp.get("outputs") or {}),
        }
        return plan


def create_plan(blueprint_id: str, inputs: dict | None = None, *,
                catalog_root: str | Path | None = None,
                profile_path: str | Path | None = None,
                adapter: EnvironmentAdapter | None = None,
                workspace: str | Path | None = None,
                store_dir: str | Path | None = None,
                plan_id: str | None = None,
                allow_draft: bool = False,
                logic: str | None = None,
                save: bool = True) -> dict:
    planner = Planner(root=catalog_root, inputs=inputs, profile_path=profile_path,
                      adapter=adapter, workspace=workspace, store_dir=store_dir,
                      plan_id=plan_id, allow_draft=allow_draft, logic=logic)
    plan = planner.build(blueprint_id)
    if save:
        if planner.store is None:
            from .. import paths
            planner.store = PlanStore(Path(store_dir) if store_dir else paths.workspace_root() / "data-plans")
        planner.store.save_plan(plan)
        planner.store.save_review(plan["plan_id"], render_review(plan))
    return plan
