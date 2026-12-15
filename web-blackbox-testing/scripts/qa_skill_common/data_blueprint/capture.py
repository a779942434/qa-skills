# -*- coding: utf-8 -*-
"""用户自定义造数链路的捕获、确认、修改与留存。"""
from __future__ import annotations

import copy
from datetime import datetime
from pathlib import Path

import yaml

from .errors import DataBlueprintError
from .review import render_review
from .schema import load_blueprint, validate_blueprint_dict
from .store import PlanStore


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def capture_prompt(plan_id: str) -> str:
    return (
        "本次使用用户自定义造数逻辑。是否保留该蓝图和执行链？是否需要对名称、参数、步骤或备注做修改？"
        "如不保留则不执行 capture；如直接保留，请确认后执行 `python scripts/qa_data.py capture {} --confirm`；"
        "如修改后保留，请编辑蓝图文件后执行 `python scripts/qa_data.py capture {} --blueprint-file <yaml> --confirm`。"
    ).format(plan_id, plan_id)


def _chain_rows(ledger: dict) -> list[dict]:
    rows = []
    for path, entry in (ledger.get("entries") or {}).items():
        record = entry.get("record") or {}
        rows.append({
            "path": path,
            "capability": entry.get("capability", ""),
            "operation": entry.get("operation", ""),
            "action": entry.get("action", ""),
            "owned": bool(entry.get("owned")),
            "record_id": record.get("id", ""),
            "name": record.get("name", ""),
            "code": record.get("code", ""),
            "verified": entry.get("verified", False),
        })
    return rows


def _capture_metadata(plan: dict, ledger: dict, *, modified=False) -> dict:
    logic = plan.get("logic") or "standard"
    logic_label = plan.get("logic_label") or logic
    return {
        "captured_from_plan": plan.get("plan_id"),
        "captured_at": _now(),
        "captured_logic": logic,
        "captured_logic_label": logic_label,
        "environment": copy.deepcopy(plan.get("env") or {}),
        "actual_inputs": copy.deepcopy(plan.get("inputs") or {}),
        "outputs": copy.deepcopy(ledger.get("outputs") or {}),
        "execution_chain": _chain_rows(ledger),
        "modified_blueprint": bool(modified),
    }


def build_capture(plan: dict, ledger: dict) -> tuple[dict, dict]:
    """从计划和台账构建待确认的草稿蓝图与完整执行链（不落盘）。"""
    root_id = plan.get("blueprint_id")
    root = copy.deepcopy((plan.get("blueprints") or {}).get(root_id) or {})
    if not root:
        raise DataBlueprintError("计划缺少根蓝图快照，无法捕获: {}".format(plan.get("plan_id", "")))
    logic = plan.get("logic") or root.get("logic") or "standard"
    logic_label = plan.get("logic_label") or root.get("logic_label") or logic
    env = copy.deepcopy(plan.get("env") or {})
    meta = dict(root.get("metadata") or {})
    meta.update(_capture_metadata(plan, ledger))
    root["status"] = "draft"
    root["logic"] = logic
    root["logic_label"] = logic_label
    root["metadata"] = meta
    if not root.get("examples"):
        root["examples"] = [copy.deepcopy(plan.get("inputs") or {})]
    root.pop("reviewed_by", None)
    root.pop("reviewed_at", None)
    validate_blueprint_dict(root)
    chain = {
        "plan_id": plan.get("plan_id"),
        "captured_at": meta["captured_at"],
        "logic": logic,
        "logic_label": logic_label,
        "environment": env,
        "inputs": copy.deepcopy(plan.get("inputs") or {}),
        "outputs": copy.deepcopy(ledger.get("outputs") or {}),
        "blueprints": copy.deepcopy(plan.get("blueprints") or {}),
        "entries": copy.deepcopy(ledger.get("entries") or {}),
        "execution_chain": meta["execution_chain"],
    }
    return root, chain


def build_capture_with_edits(plan: dict, ledger: dict, blueprint_file: str | Path) -> tuple[dict, dict]:
    """使用用户修改后的蓝图，同时保留原始执行链和环境信息。"""
    base, chain = build_capture(plan, ledger)
    edited = copy.deepcopy(load_blueprint(blueprint_file))
    if edited.get("logic") != base.get("logic"):
        raise DataBlueprintError(
            "修改后的蓝图不得改变造数逻辑：原逻辑 {}，新逻辑 {}".format(base.get("logic"), edited.get("logic"))
        )
    edited["status"] = "draft"
    edited.pop("reviewed_by", None)
    edited.pop("reviewed_at", None)
    meta = dict(edited.get("metadata") or {})
    meta.update(_capture_metadata(plan, ledger, modified=True))
    edited["metadata"] = meta
    if not edited.get("examples"):
        edited["examples"] = [copy.deepcopy(plan.get("inputs") or {})]
    validate_blueprint_dict(edited)
    return edited, chain


def save_capture_payload(blueprint: dict, chain: dict, plan: dict,
                         ledger: dict, store: PlanStore) -> dict:
    text = yaml.safe_dump(blueprint, allow_unicode=True, sort_keys=False)
    bp_path = store.save_captured_blueprint(plan["plan_id"], text)
    chain_path = store.save_captured_chain(plan["plan_id"], chain)
    return {
        "plan_id": plan["plan_id"],
        "logic": blueprint.get("logic"),
        "logic_label": blueprint.get("logic_label"),
        "captured_blueprint": str(bp_path),
        "captured_chain": str(chain_path),
    }


def save_capture(plan: dict, ledger: dict, store: PlanStore, *,
                 blueprint_override: dict | None = None) -> dict:
    if blueprint_override is None:
        blueprint, chain = build_capture(plan, ledger)
    else:
        blueprint = copy.deepcopy(blueprint_override)
        _, chain = build_capture(plan, ledger)
    return save_capture_payload(blueprint, chain, plan, ledger, store)


def capture_plan(plan_id: str, *, store: PlanStore,
                 output_path: str | Path | None = None,
                 force: bool = False,
                 confirm: bool = False,
                 blueprint_file: str | Path | None = None) -> dict:
    """默认只预览，不保存；用户确认（confirm=True）后才写入蓝图/执行链。"""
    plan = store.load_plan(plan_id)
    ledger = store.load_ledger(plan_id)
    if not ledger or not ledger.get("entries") or ledger.get("status") != "ready":
        raise DataBlueprintError("计划尚未成功完成，不能捕获造数链路: {}".format(plan_id))
    if blueprint_file:
        candidate, chain = build_capture_with_edits(plan, ledger, blueprint_file)
        modified = True
    else:
        candidate, chain = build_capture(plan, ledger)
        modified = bool((candidate.get("metadata") or {}).get("modified_blueprint"))
    result = {
        "plan_id": plan_id,
        "logic": candidate.get("logic"),
        "logic_label": candidate.get("logic_label"),
        "saved": False,
        "requires_confirmation": not bool(confirm),
        "prompt": capture_prompt(plan_id),
        "blueprint_id": candidate.get("id"),
        "blueprint_title": candidate.get("title"),
        "modified_blueprint": modified,
        "step_count": len(candidate.get("steps") or []),
        "chain_step_count": len(chain.get("execution_chain") or []),
        "environment": copy.deepcopy(plan.get("env") or {}),
        "would_write": [
            str(store.captured_blueprint_path(plan_id)),
            str(store.captured_chain_path(plan_id)),
        ],
    }
    if output_path:
        result["would_write"].append(str(Path(output_path).expanduser()))
    if not confirm:
        result["candidate_blueprint"] = candidate
        return result
    if output_path:
        target = Path(output_path).expanduser()
        if target.exists() and not force:
            raise DataBlueprintError("捕获目标已存在（如需覆盖请加 --force）: {}".format(target))
    saved = save_capture_payload(candidate, chain, plan, ledger, store)
    result.update(saved)
    result["saved"] = True
    result["requires_confirmation"] = False
    text = store.load_captured_blueprint(plan_id)
    if output_path:
        target = Path(output_path).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        result["output_path"] = str(target.resolve())
    plan = store.load_plan(plan_id)
    plan["captured_blueprint"] = saved["captured_blueprint"]
    plan["captured_chain"] = saved["captured_chain"]
    plan["capture_pending"] = False
    plan["captured_at"] = _now()
    store.save_plan(plan)
    store.save_review(plan_id, render_review(plan))
    result["candidate_blueprint"] = candidate
    return result
