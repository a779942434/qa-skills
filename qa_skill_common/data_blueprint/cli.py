# -*- coding: utf-8 -*-
"""qa_data 命令行：列蓝图、生成目录、plan/apply/verify/status/cleanup。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .. import paths
from .adapters import load_profile, resolve_profile_path
from .capture import capture_plan
from .catalog import (
    catalog_logics,
    default_catalog_dir,
    load_catalog,
    validate_catalog,
    write_catalog_markdown,
)
from .errors import (
    AdapterError,
    BlueprintValidationError,
    BlockedError,
    DataBlueprintError,
    ReviewRequiredError,
)
from .executor import apply_plan, cleanup_plan, verify_plan
from .naming import parse_cli_value
from .planner import create_plan
from .review import render_review
from .schema import blueprint_required_inputs
from .store import PlanStore


def _json_out(payload):
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _profile_path(env_name: str):
    return str(resolve_profile_path(env_name, paths.workspace_root()))


def _store():
    return PlanStore(paths.data_plans_dir())


def _summary(plan_id: str, store: PlanStore) -> dict:
    plan = store.load_plan(plan_id)
    ledger = store.load_ledger(plan_id) or {}
    entries = list((ledger.get("entries") or {}).values())
    verify = store.load_verify(plan_id)
    cleanup = store.load_cleanup(plan_id)
    return {
        "plan_id": plan_id,
        "blueprint_id": plan.get("blueprint_id"),
        "logic": plan.get("logic"),
        "logic_label": plan.get("logic_label"),
        "status": plan.get("status"),
        "review_required": bool(plan.get("review_required")),
        "created_at": plan.get("created_at"),
        "applied_at": plan.get("applied_at", ""),
        "ledger_status": ledger.get("status", ""),
        "verify_ok": verify.get("ok") if verify else None,
        "cleanup_status": (cleanup or {}).get("status", ""),
        "steps": {
            "total": len(entries),
            "created": sum(1 for x in entries if x.get("action") == "created"),
            "reused": sum(1 for x in entries if x.get("action") == "reused"),
            "updated": sum(1 for x in entries if x.get("action") == "updated"),
            "transitioned": sum(1 for x in entries if x.get("action") == "transitioned"),
            "skipped": sum(1 for x in entries if x.get("action") == "skipped"),
            "failed": sum(1 for x in entries if x.get("verified") is False),
        },
        "outputs": ledger.get("outputs") or {},
        "plan_file": str(store.plan_path(plan_id)),
        "captured_blueprint": plan.get("captured_blueprint", ""),
        "captured_chain": plan.get("captured_chain", ""),
        "capture_pending": bool(plan.get("capture_pending")),
        "capture_prompt": plan.get("capture_prompt", ""),
    }


def _cmd_list(args):
    blueprints = load_catalog(args.catalog_root)
    rows = []
    for bid in sorted(blueprints):
        bp = blueprints[bid]
        if not args.include_draft and bp.get("status") != "published":
            continue
        if args.domain and bp.get("domain") != args.domain:
            continue
        if args.logic and bp.get("logic") != args.logic.lower():
            continue
        rows.append({
            "id": bid,
            "title": bp.get("title"),
            "logic": bp.get("logic"),
            "logic_label": bp.get("logic_label"),
            "domain": bp.get("domain"),
            "kind": bp.get("kind"),
            "version": bp.get("version"),
            "status": bp.get("status"),
            "description": bp.get("description"),
            "required_inputs": blueprint_required_inputs(bp),
            "review_required": bool(bp.get("review_required") or any(
                s.get("review_required") for s in bp.get("steps") or [])),
        })
    if args.json:
        _json_out(rows)
    else:
        for row in rows:
            print("[{}] {} [{} v{} · {}] {}".format(
                row["logic_label"], row["id"], row["kind"], row["version"], row["status"], row["title"]))
            req = "、".join(row["required_inputs"]) or "无"
            print("  必填输入: {}；需复核: {}".format(req, "是" if row["review_required"] else "否"))
    return 0


def _profile_supported(profile: dict) -> list[str]:
    raw = profile.get("supported_logics")
    if isinstance(raw, str):
        raw = [raw]
    values = [str(x).strip().lower() for x in (raw or []) if str(x).strip()]
    if not values and profile.get("logic"):
        values = ["standard", str(profile["logic"]).strip().lower()]
    if "standard" not in values:
        values.insert(0, "standard")
    return values


def _cmd_logics(args):
    logics = catalog_logics(args.catalog_root)
    supported = None
    if args.env:
        path = resolve_profile_path(args.env, paths.workspace_root())
        supported = set(_profile_supported(load_profile(path)))
    rows = []
    for item in logics:
        row = dict(item)
        row["supported"] = None if supported is None else (item["id"] == "standard" or item["id"] in supported)
        rows.append(row)
    if args.json:
        _json_out(rows)
    else:
        for row in rows:
            support = ("未检查（使用 --env 查询）" if row.get("supported") is None
                       else ("是" if row.get("supported") else "否"))
            print("{} ({}) - {}；已发布蓝图 {}；当前 profile 支持：{}".format(
                row["label"], row["id"], row.get("description", ""), row.get("blueprints", 0),
                support))
    return 0



def _cmd_catalog(args):
    root = Path(args.catalog_root).expanduser().resolve() if args.catalog_root else default_catalog_dir()
    if args.write:
        problems = validate_catalog(root, check_markdown=False, include_template=True)
        if problems:
            print("蓝图目录校验失败，不能生成 CATALOG.md：", file=sys.stderr)
            for p in problems:
                print(" - " + p, file=sys.stderr)
            return 1
        path = write_catalog_markdown(root)
        print("已生成 {}".format(path))
        return 0
    problems = validate_catalog(root, check_markdown=True, include_template=True)
    if args.check:
        if problems:
            for p in problems:
                print(p)
            return 1
        print("蓝图目录校验通过")
        return 0
    if problems:
        for p in problems:
            print(p)
    else:
        print((root / "CATALOG.md").read_text(encoding="utf-8"))
    return 0 if not problems else 1


def _cmd_plan(args):
    if args.blueprint and args.blueprint_file:
        raise DataBlueprintError("蓝图 ID 与 --file 只能二选一")
    target = args.blueprint_file or args.blueprint
    if not target:
        raise DataBlueprintError("请提供蓝图 ID，或使用 --file 提供用户自定义蓝图 YAML")
    inputs = {}
    for item in args.param or []:
        if "=" not in item:
            raise DataBlueprintError("--param 必须是 key=value 形式: {}".format(item))
        key, raw = item.split("=", 1)
        inputs[key.strip()] = parse_cli_value(raw)
    profile_path = _profile_path(args.env)
    plan = create_plan(
        target,
        inputs,
        profile_path=profile_path,
        workspace=paths.workspace_root(),
        store_dir=paths.data_plans_dir(),
        plan_id=args.plan_id,
        allow_draft=bool(args.allow_draft),
        logic=args.logic,
        save=True,
    )
    if args.json:
        _json_out({"plan": plan, "review_file": str(_store().review_path(plan["plan_id"]))})
    else:
        print("计划已生成: {}（造数逻辑：{} / {}）".format(
            plan["plan_id"], plan.get("logic_label", ""), plan.get("logic", "")))
        print("状态: {}；复核要求: {}".format(
            plan["status"], "需要 --confirm" if plan["review_required"] else "不需要"))
        if plan.get("blocked"):
            print("阻塞项:")
            for item in plan["blocked"]:
                print(" - {}: {}".format(item.get("path", ""), item.get("reason", "")))
        print("复核单: {}".format(_store().review_path(plan["plan_id"])))
    return 1 if plan.get("status") == "blocked" else 0


def _cmd_show(args):
    store = _store()
    plan = store.load_plan(args.plan_id)
    if args.json:
        _json_out(plan)
    else:
        text = store.load_review(args.plan_id) or render_review(plan)
        print(text, end="" if text.endswith("\n") else "\n")
    return 0


def _cmd_apply(args):
    result = apply_plan(
        args.plan_id,
        store_dir=paths.data_plans_dir(),
        workspace=paths.workspace_root(),
        confirm=bool(args.confirm),
    )
    if args.json:
        _json_out(result)
    else:
        print("计划 {} 执行{}".format(args.plan_id, "成功" if result.get("ok") else "未通过"))
        print("校验状态: {}；失败断言: {}".format(
            result.get("status"), len(result.get("assertions") or [])))
        for check in result.get("checks") or []:
            if not check.get("ok"):
                print(" - {}: {}".format(check.get("path"), "; ".join(check.get("issues") or [])))
        for item in result.get("assertions") or []:
            print(" - " + str(item))
        if result.get("capture_pending"):
            print("待确认：{}".format(result.get("capture_prompt", "")))
    return 0 if result.get("ok") else 1


def _cmd_verify(args):
    result = verify_plan(
        args.plan_id,
        store_dir=paths.data_plans_dir(),
        workspace=paths.workspace_root(),
    )
    if args.json:
        _json_out(result)
    else:
        print("计划 {} 校验{}".format(args.plan_id, "通过" if result.get("ok") else "未通过"))
        for check in result.get("checks") or []:
            if not check.get("ok"):
                print(" - {}: {}".format(check.get("path"), "; ".join(check.get("issues") or [])))
        for item in result.get("assertions") or []:
            print(" - " + str(item))
    return 0 if result.get("ok") else 1


def _cmd_status(args):
    store = _store()
    summary = _summary(args.plan_id, store)
    if args.json:
        _json_out(summary)
    else:
        print("计划 {}：{} [{}]（造数逻辑：{} / {}）".format(
            summary["plan_id"], summary["blueprint_id"], summary["status"],
            summary.get("logic_label", ""), summary.get("logic", "")))
        print("Ledger: {} | verify: {} | cleanup: {}".format(
            summary["ledger_status"], summary["verify_ok"], summary["cleanup_status"]))
        print("步骤: {}".format(json.dumps(summary["steps"], ensure_ascii=False)))
        if summary["outputs"]:
            print("输出: {}".format(json.dumps(summary["outputs"], ensure_ascii=False)))
        if summary.get("captured_blueprint"):
            print("捕获草图: {}".format(summary["captured_blueprint"]))
        if summary.get("captured_chain"):
            print("执行链: {}".format(summary["captured_chain"]))
        if summary.get("capture_pending"):
            print("待确认：{}".format(summary.get("capture_prompt", "")))
    return 0


def _cmd_cleanup(args):
    confirm = bool(args.confirm)
    dry_run = bool(args.dry_run) or not confirm
    report = cleanup_plan(
        args.plan_id,
        store_dir=paths.data_plans_dir(),
        workspace=paths.workspace_root(),
        dry_run=dry_run,
        confirm=confirm,
    )
    if args.json:
        _json_out(report)
    else:
        print("计划 {} 清理{}：{}".format(args.plan_id, "预览" if dry_run else "结果", report.get("status")))
        for action in report.get("actions") or []:
            print(" - {} {} ({}) -> {}".format(
                action.get("path"), action.get("name") or action.get("record_id"),
                action.get("record_id"), action.get("status")))
    if dry_run:
        return 0
    return 0 if report.get("status") == "cleaned" else 1


def _cmd_capture(args):
    report = capture_plan(
        args.plan_id,
        store=_store(),
        output_path=args.output,
        force=bool(args.force),
        confirm=bool(args.confirm),
        blueprint_file=args.blueprint_file,
    )
    if args.json:
        _json_out(report)
    elif not report.get("saved"):
        print("尚未保存蓝图和执行链。")
        print("造数逻辑：{} ({})".format(report.get("logic_label", ""), report.get("logic", "")))
        print("候选蓝图：{} / {}（{} 步）".format(
            report.get("blueprint_id", ""), report.get("blueprint_title", ""), report.get("step_count", 0)))
        print("执行链：{} 步；环境：{}".format(
            report.get("chain_step_count", 0),
            (report.get("environment") or {}).get("profile_id", "")))
        print(report.get("prompt", "请确认是否保留或修改。"))
    else:
        print("已保存用户自定义造数链路：{}".format(report["plan_id"]))
        print("造数逻辑：{} ({})".format(report.get("logic_label", ""), report.get("logic", "")))
        print("草稿蓝图：{}".format(report.get("captured_blueprint", "")))
        print("完整链路：{}".format(report.get("captured_chain", "")))
        if report.get("output_path"):
            print("输出文件：{}".format(report["output_path"]))
    return 0



def build_parser():
    ap = argparse.ArgumentParser(prog="qa_data", description="测试数据蓝图 plan/apply/verify/cleanup")
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("list", help="列出可用蓝图")
    p.add_argument("--domain", default="")
    p.add_argument("--logic", default=None, help="按造数逻辑过滤，如 standard/dafu/aolian")
    p.add_argument("--include-draft", action="store_true")
    p.add_argument("--catalog-root", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_list)

    p = sub.add_parser("logics", help="列出可用造数逻辑（标准/环境专属）")
    p.add_argument("--env", default=None, help="可选：检查 profile 是否支持各造数逻辑")
    p.add_argument("--catalog-root", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_logics)

    p = sub.add_parser("catalog", help="查看/校验/生成蓝图目录")
    p.add_argument("--root", dest="catalog_root", default=None)
    p.add_argument("--write", action="store_true")
    p.add_argument("--check", action="store_true")
    p.set_defaults(func=_cmd_catalog)

    p = sub.add_parser("plan", help="生成执行计划（只读）")
    p.add_argument("blueprint", nargs="?", help="蓝图 ID，例如 master-data/product；可配合 --logic")
    p.add_argument("--file", dest="blueprint_file", default=None,
                   help="用户自定义蓝图 YAML 文件（用于保留用户描述的造数链路）")
    p.add_argument("--logic", default=None,
                   help="造数逻辑：standard(标准) 或环境专属逻辑如 dafu/aolian")
    p.add_argument("--env", required=True, help="环境 profile 名或 profile.yaml 路径")
    p.add_argument("--param", action="append", default=[], help="输入参数 key=value，可重复")
    p.add_argument("--plan-id", default=None)
    p.add_argument("--allow-draft", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_plan)

    p = sub.add_parser("show", help="查看计划与复核单")
    p.add_argument("plan_id")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_show)

    p = sub.add_parser("apply", help="执行计划；需复核时必须加 --confirm")
    p.add_argument("plan_id")
    p.add_argument("--confirm", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_apply)

    p = sub.add_parser("verify", help="重新校验计划结果")
    p.add_argument("plan_id")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_verify)

    p = sub.add_parser("status", help="查看计划状态")
    p.add_argument("plan_id")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_status)

    p = sub.add_parser("cleanup", help="清理本轮拥有的数据")
    p.add_argument("plan_id")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true")
    g.add_argument("--confirm", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_cleanup)

    p = sub.add_parser("capture", help="保留用户自定义造数链路并导出草稿蓝图")
    p.add_argument("plan_id")
    p.add_argument("--output", default=None, help="可选：导出 captured-blueprint.yaml 的目标路径")
    p.add_argument("--blueprint-file", default=None,
                   help="可选：用户修改后的蓝图 YAML；确认后按修改版保存")
    p.add_argument("--confirm", action="store_true",
                   help="用户确认保留/修改后保存蓝图与执行链；不传则只预览")
    p.add_argument("--force", action="store_true", help="允许覆盖输出文件")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_capture)
    return ap


def main(argv=None):
    ap = build_parser()
    args = ap.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except (BlueprintValidationError, ReviewRequiredError, BlockedError, AdapterError) as exc:
        if getattr(args, "json", False):
            _json_out({"ok": False, "error": str(exc)})
        else:
            print("错误: {}".format(exc), file=sys.stderr)
        return 1
    except DataBlueprintError as exc:
        if getattr(args, "json", False):
            _json_out({"ok": False, "error": str(exc)})
        else:
            print("错误: {}".format(exc), file=sys.stderr)
        return 1
    except Exception as exc:
        if getattr(args, "json", False):
            _json_out({"ok": False, "error": "{}: {}".format(type(exc).__name__, exc)})
        else:
            print("系统错误: {}: {}".format(type(exc).__name__, exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
