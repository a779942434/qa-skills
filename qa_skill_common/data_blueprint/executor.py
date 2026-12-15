# -*- coding: utf-8 -*-
"""蓝图计划执行、幂等恢复、校验与清理。"""
from __future__ import annotations

import copy
from datetime import datetime
from pathlib import Path

from .adapters import load_adapter
from .capture import capture_prompt
from .errors import (
    AdapterError,
    BlockedError,
    DataBlueprintError,
    MissingContextError,
    ReviewRequiredError,
)
from .naming import clone_spec
from .review import render_review
from .schema import resolve_inputs, validate_blueprint_dict
from .store import PlanStore
from .templating import evaluate_when, resolve_strict
from .verifier import evaluate_assertions


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _join_path(prefix: str, step_id: str) -> str:
    if not prefix:
        return step_id
    if prefix == step_id or prefix.rsplit(".", 1)[-1] == step_id:
        return prefix
    return "{}.{}".format(prefix, step_id)


def _default_store(store_dir=None, workspace=None) -> PlanStore:
    if store_dir:
        return PlanStore(store_dir)
    if workspace:
        return PlanStore(Path(workspace).expanduser().resolve() / "data-plans")
    from .. import paths
    return PlanStore(paths.workspace_root() / "data-plans")


def _load_adapter_for_plan(plan: dict, adapter=None, workspace=None):
    if adapter is not None:
        return adapter
    profile_path = (plan.get("env") or {}).get("profile_path")
    if not profile_path:
        raise DataBlueprintError("计划缺少环境 profile，无法执行；请重新 plan --env")
    if workspace is None:
        from .. import paths
        workspace = paths.workspace_root()
    return load_adapter(profile_path, workspace).adapter


def _resolve_outputs(blueprint: dict, context: dict) -> dict:
    out = {}
    for key, expr in (blueprint.get("outputs") or {}).items():
        if isinstance(expr, str):
            try:
                out[key] = copy.deepcopy(resolve_strict(expr, context))
            except MissingContextError:
                out[key] = None
        else:
            out[key] = copy.deepcopy(expr)
    return out


class Executor:
    def __init__(self, plan: dict, ledger: dict, adapter, store: PlanStore):
        self.plan = plan
        self.ledger = ledger
        self.adapter = adapter
        self.store = store
        self.plan_id = plan["plan_id"]
        self.blueprints = {
            bid: validate_blueprint_dict(snapshot)
            for bid, snapshot in (plan.get("blueprints") or {}).items()
        }
        self.entries = ledger.setdefault("entries", {})

    def _adapter_context(self, local_context: dict) -> dict:
        ctx = copy.deepcopy(local_context)
        ctx["plan_id"] = self.plan_id
        return ctx

    def _save(self):
        self.store.save_ledger(self.ledger)

    def _owns(self, record: dict, previous_entry: dict | None) -> bool:
        rid = str((record or {}).get("id") or "")
        if previous_entry and previous_entry.get("owned") and \
                str((previous_entry.get("record") or {}).get("id") or "") == rid:
            return True
        owner = record.get("owner_plan_id") if isinstance(record, dict) else None
        return bool(owner and str(owner) == self.plan_id)

    def _entry(self, path: str, **payload) -> dict:
        item = copy.deepcopy(payload)
        item["path"] = path
        item["at"] = _now()
        self.entries[path] = item
        self._save()
        return item

    def _mark_skipped(self, path: str, *, reason="when_false", capability="", operation="step"):
        return self._entry(
            path, operation=operation, capability=capability,
            action="skipped", reason=reason, owned=False, verified=True, record={},
        )

    def run(self) -> dict:
        root = self.blueprints[self.plan["blueprint_id"]]
        context = self._execute_blueprint(root, copy.deepcopy(self.plan["inputs"]), prefix="")
        self.ledger["context"] = context
        self.ledger["outputs"] = _resolve_outputs(root, context)
        self.ledger["status"] = "ready"
        self.ledger["updated_at"] = _now()
        self._save()
        return context

    def _execute_blueprint(self, blueprint: dict, inputs_nested: dict, *, prefix: str) -> dict:
        local_context = {"inputs": copy.deepcopy(inputs_nested)}
        completed = set()
        for step in blueprint.get("steps") or []:
            sid = step["id"]
            path = _join_path(prefix, sid)
            for dep in step.get("depends_on") or []:
                if dep not in completed:
                    raise BlockedError("步骤 {} 依赖未完成的步骤 {}".format(path, dep))
            try:
                active = evaluate_when(step.get("when"), {"inputs": inputs_nested})
            except Exception as exc:
                raise BlockedError("步骤 {} 的 when 条件无法解析: {}".format(path, exc)) from exc
            if not active:
                self._mark_skipped(path, reason="when_false")
                local_context[sid] = {}
                completed.add(sid)
                continue
            if step.get("use"):
                child_id = step["use"]
                child = self.blueprints.get(child_id)
                if child is None:
                    raise BlockedError("未找到子蓝图: {}".format(child_id))
                child_with = resolve_strict(step.get("with") or {}, local_context)
                child_inputs = resolve_inputs(child, child_with, self.plan_id)
                child_context = self._execute_blueprint(child, child_inputs, prefix=path)
                outputs = _resolve_outputs(child, child_context)
                local_context[sid] = outputs
                completed.add(sid)
                continue

            capability = step["capability"]
            if capability not in set(self.adapter.capabilities()):
                raise BlockedError("当前环境适配器不支持能力: {}".format(capability))
            spec = resolve_strict(step.get("with") or {}, local_context)
            ctx = self._adapter_context(local_context)
            operation = step.get("operation") or "ensure"
            if operation == "ensure":
                record, action, owned, spec = self._ensure(
                    step, capability, spec, ctx, path, blueprint["id"])
            elif operation == "transition":
                record = self.adapter.transition(capability, spec, ctx)
                action = "transitioned"
                owned = False
                self._entry(
                    path, blueprint_id=blueprint["id"], capability=capability,
                    operation="transition", spec=copy.deepcopy(spec), action=action,
                    owned=False, record=copy.deepcopy(record), verified=False, issues=[],
                )
            else:
                raise BlockedError("不支持的步骤 operation: {}".format(operation))

            local_context[sid] = record
            issues = self.adapter.verify(capability, record, spec, self._adapter_context(local_context))
            step_failures = evaluate_assertions(step.get("verify") or [], local_context)
            all_issues = list(issues or []) + list(step_failures or [])
            current = self.entries.get(path) or {}
            current.update({
                "verified": not all_issues,
                "issues": all_issues,
                "action": action,
                "owned": bool(owned),
                "record": copy.deepcopy(record),
                "spec": copy.deepcopy(spec),
            })
            self.entries[path] = current
            self._save()
            if all_issues:
                raise BlockedError("步骤 {} 校验失败: {}".format(path, "; ".join(all_issues)))
            completed.add(sid)

        failures = evaluate_assertions(blueprint.get("verify") or [], local_context)
        if failures:
            raise BlockedError("蓝图 {} 校验失败: {}".format(blueprint["id"], "; ".join(failures)))
        return local_context

    def _ensure(self, step: dict, capability: str, spec: dict, ctx: dict,
                path: str, blueprint_id: str):
        mode = step.get("mode") or "ensure"
        on_conflict = step.get("on_conflict") or "block"
        previous = self.entries.get(path)
        if previous and previous.get("action") != "skipped" and previous.get("record") and previous.get("verified"):
            issues = self.adapter.verify(capability, previous["record"], previous.get("spec") or spec, ctx)
            if not issues:
                return previous["record"], "reused", bool(previous.get("owned")), previous.get("spec") or spec

        candidates = self.adapter.find(capability, spec, ctx)
        if len(candidates) == 0:
            if mode in ("reuse_only", "require_existing"):
                raise BlockedError("{}: 要求复用已有对象，但当前环境未找到".format(path))
            record = self.adapter.create(capability, spec, ctx)
            self._entry(
                path, blueprint_id=blueprint_id, capability=capability,
                operation="ensure", spec=copy.deepcopy(spec), action="created",
                owned=True, record=copy.deepcopy(record), verified=False, issues=[],
            )
            return record, "created", True, spec
        if len(candidates) > 1:
            ids = ", ".join(str(x.get("id")) for x in candidates[:5])
            raise BlockedError("{}: 匹配到多条已有记录（{}）".format(path, ids))
        existing = candidates[0]
        mismatches = self.adapter.compare(capability, existing, spec, ctx)
        if not mismatches:
            if mode == "create_owned" and not self._owns(existing, previous):
                raise BlockedError("{}: create_owned 要求新建，但同名对象不属于本轮计划".format(path))
            owned = self._owns(existing, previous)
            self._entry(
                path, blueprint_id=blueprint_id, capability=capability,
                operation="ensure", spec=copy.deepcopy(spec), action="reused",
                owned=owned, record=copy.deepcopy(existing), verified=False, issues=[],
            )
            return existing, "reused", owned, spec
        if mode in ("reuse_only", "require_existing"):
            raise BlockedError("{}: 已有对象配置不一致且在 {} 模式下不能修改".format(path, mode))
        if on_conflict == "block":
            raise BlockedError("{}: 同名/同编码对象配置不一致: {}".format(path, "; ".join(mismatches)))
        if on_conflict == "update_owned":
            if not self._owns(existing, previous):
                raise BlockedError("{}: update_owned 仅允许更新本轮计划创建的数据".format(path))
            record = self.adapter.update(capability, existing, spec, ctx)
            self._entry(
                path, blueprint_id=blueprint_id, capability=capability,
                operation="ensure", spec=copy.deepcopy(spec), action="updated",
                owned=True, record=copy.deepcopy(record), verified=False, issues=[],
            )
            return record, "updated", True, spec
        if on_conflict == "clone":
            for attempt in range(2, 101):
                cloned = clone_spec(spec, attempt)
                if len(self.adapter.find(capability, cloned, ctx)) == 0:
                    record = self.adapter.create(capability, cloned, ctx)
                    self._entry(
                        path, blueprint_id=blueprint_id, capability=capability,
                        operation="ensure", spec=copy.deepcopy(cloned), action="created",
                        owned=True, record=copy.deepcopy(record), verified=False, issues=[],
                        clone_of=existing.get("id"), clone_attempt=attempt,
                    )
                    return record, "created", True, cloned
            raise BlockedError("{}: 克隆命名尝试 100 次仍全部冲突".format(path))
        raise BlockedError("{}: 不支持的冲突策略 {}".format(path, on_conflict))


def apply_plan(plan_id: str, *, store_dir=None, workspace=None, adapter=None,
               confirm: bool = False) -> dict:
    """执行计划；需要复核时要求 confirm=True。返回执行后的校验报告。"""
    store = _default_store(store_dir, workspace)
    plan = store.load_plan(plan_id)
    if plan.get("status") == "blocked":
        reasons = "; ".join(x.get("reason", "") for x in plan.get("blocked") or [])
        raise BlockedError("计划处于阻塞状态，不能执行: {}".format(reasons))

    existing_ledger = store.load_ledger(plan_id)
    if existing_ledger and existing_ledger.get("status") in ("cleaned", "partially_cleaned"):
        raise DataBlueprintError("计划已执行清理，请重新生成计划再执行")
    if existing_ledger and existing_ledger.get("status") == "ready":
        result = verify_plan(plan_id, store_dir=store_dir, workspace=workspace, adapter=adapter)
        if result.get("ok") and plan.get("capture_on_success") and not plan.get("captured_blueprint"):
            plan["capture_pending"] = True
            plan["capture_prompt"] = capture_prompt(plan_id)
            store.save_plan(plan)
            store.save_review(plan_id, render_review(plan))
        if plan.get("capture_pending"):
            result["capture_pending"] = True
            result["capture_prompt"] = plan.get("capture_prompt") or capture_prompt(plan_id)
        return result

    already_confirmed = bool(plan.get("confirmed_at") or plan.get("reviewed_at"))
    if plan.get("review_required") and not confirm and not already_confirmed:
        raise ReviewRequiredError("计划包含需人工复核的步骤；查看 review.md 后执行 apply --confirm")
    adapter = _load_adapter_for_plan(plan, adapter=adapter, workspace=workspace)
    if confirm:
        plan["reviewed_at"] = plan.get("reviewed_at") or _now()
        plan["confirmed_at"] = _now()
        store.save_plan(plan)

    with store.lock(plan_id):
        ledger = store.load_ledger(plan_id) or {
            "plan_id": plan_id,
            "created_at": _now(),
            "status": "applying",
            "entries": {},
            "context": {},
            "outputs": {},
        }
        ledger["status"] = "applying"
        ledger["updated_at"] = _now()
        store.save_ledger(ledger)
        try:
            executor = Executor(plan, ledger, adapter, store)
            executor.run()
            plan["status"] = "ready"
            plan["applied_at"] = _now()
            plan.pop("last_error", None)
            store.save_plan(plan)
            store.save_review(plan_id, render_review(plan))
        except Exception as exc:
            ledger["status"] = "failed"
            ledger["last_error"] = "{}: {}".format(type(exc).__name__, exc)
            ledger["updated_at"] = _now()
            store.save_ledger(ledger)
            plan["status"] = "failed"
            plan["last_error"] = ledger["last_error"]
            store.save_plan(plan)
            store.save_review(plan_id, render_review(plan))
            raise
    result = verify_plan(plan_id, store_dir=store_dir, workspace=workspace, adapter=adapter)
    if result.get("ok") and plan.get("capture_on_success") and not plan.get("captured_blueprint"):
        plan["capture_pending"] = True
        plan["capture_prompt"] = capture_prompt(plan_id)
        store.save_plan(plan)
        store.save_review(plan_id, render_review(plan))
        result["capture_pending"] = True
        result["capture_prompt"] = plan["capture_prompt"]
    return result


def verify_plan(plan_id: str, *, store_dir=None, workspace=None, adapter=None) -> dict:
    store = _default_store(store_dir, workspace)
    plan = store.load_plan(plan_id)
    ledger = store.load_ledger(plan_id)
    if not ledger:
        result = {
            "plan_id": plan_id, "checked_at": _now(), "ok": False,
            "checks": [], "assertions": ["计划尚未执行"], "status": "not_applied",
        }
        store.save_verify(plan_id, result)
        return result
    adapter = _load_adapter_for_plan(plan, adapter=adapter, workspace=workspace)
    ctx = dict(ledger.get("context") or {})
    ctx["plan_id"] = plan_id
    checks = []
    for path, entry in (ledger.get("entries") or {}).items():
        if entry.get("action") == "skipped" or not entry.get("capability"):
            continue
        issues = adapter.verify(entry["capability"], entry.get("record") or {},
                                entry.get("spec") or {}, ctx)
        checks.append({
            "path": path, "capability": entry["capability"],
            "ok": not issues, "issues": list(issues or []),
        })
    root = (plan.get("blueprints") or {}).get(plan.get("blueprint_id")) or {}
    assertions = evaluate_assertions(root.get("verify") or [], ledger.get("context") or {})
    if ledger.get("status") != "ready":
        assertions = list(assertions) + ["计划尚未完成执行（ledger.status={}）".format(ledger.get("status"))]
    ok = all(c["ok"] for c in checks) and not assertions
    result = {
        "plan_id": plan_id,
        "checked_at": _now(),
        "ok": ok,
        "status": "ready" if ok else "failed",
        "checks": checks,
        "assertions": assertions,
    }
    store.save_verify(plan_id, result)
    if ledger.get("status") == "ready" and not ok:
        ledger["status"] = "failed"
        ledger["updated_at"] = _now()
        store.save_ledger(ledger)
        plan["status"] = "failed"
        store.save_plan(plan)
    return result


def cleanup_plan(plan_id: str, *, store_dir=None, workspace=None, adapter=None,
                 dry_run: bool = True, confirm: bool = False) -> dict:
    """清理本轮拥有的数据。默认 dry-run；真正清理必须 confirm=True。"""
    if not dry_run and not confirm:
        raise ReviewRequiredError("清理必须显式传 confirm=True/--confirm")
    store = _default_store(store_dir, workspace)
    plan = store.load_plan(plan_id)
    ledger = store.load_ledger(plan_id)
    if not ledger:
        raise DataBlueprintError("计划尚未执行，没有可清理的数据: {}".format(plan_id))
    root_snapshot = (plan.get("blueprints") or {}).get(plan.get("blueprint_id")) or {}
    if root_snapshot.get("cleanup") == "retain":
        report = {
            "plan_id": plan_id, "checked_at": _now(), "dry_run": bool(dry_run),
            "status": "retained", "actions": [],
        }
        if not dry_run:
            store.save_cleanup(plan_id, report)
        return report
    owned = []
    for path, entry in reversed(list((ledger.get("entries") or {}).items())):
        if entry.get("owned") and entry.get("operation") == "ensure" and \
                entry.get("action") in ("created", "updated", "reused") and entry.get("record"):
            owned.append((path, entry))
    if dry_run:
        actions = [{
            "path": path, "capability": entry.get("capability"),
            "record_id": (entry.get("record") or {}).get("id"),
            "name": (entry.get("record") or {}).get("name", ""),
            "status": "would_clean",
        } for path, entry in owned]
        report = {
            "plan_id": plan_id, "checked_at": _now(), "dry_run": True,
            "status": "would_clean" if actions else "nothing_to_clean",
            "actions": actions,
        }
        store.save_cleanup(plan_id, report)
        return report

    adapter = _load_adapter_for_plan(plan, adapter=adapter, workspace=workspace)
    with store.lock(plan_id):
        actions = []
        for path, entry in owned:
            try:
                result = adapter.cleanup(entry["capability"], entry["record"],
                                         {"plan_id": plan_id})
            except Exception as exc:
                result = {"status": "failed", "reason": "{}: {}".format(type(exc).__name__, exc)}
            actions.append({
                "path": path, "capability": entry.get("capability"),
                "record_id": (entry.get("record") or {}).get("id"),
                "name": (entry.get("record") or {}).get("name", ""),
                "status": (result or {}).get("status", "unknown"),
                "detail": result,
            })
        failed = any(a["status"] in ("failed", "error", "unknown") for a in actions)
        retained = any(a["status"] == "retained" for a in actions)
        overall = "partially_cleaned" if (failed or retained) else "cleaned"
        report = {
            "plan_id": plan_id, "checked_at": _now(), "dry_run": False,
            "status": overall, "actions": actions,
        }
        store.save_cleanup(plan_id, report)
        ledger["cleanup_status"] = overall
        ledger["status"] = overall
        ledger["updated_at"] = _now()
        store.save_ledger(ledger)
        plan["cleanup_status"] = overall
        plan["status"] = overall
        plan["cleaned_at"] = _now()
        store.save_plan(plan)
        store.save_review(plan_id, render_review(plan))
    return report
