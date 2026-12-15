# -*- coding: utf-8 -*-
"""数据蓝图目录发现、造数逻辑校验与 CATALOG.md 生成。"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
from pathlib import Path

import yaml

from .errors import BlueprintValidationError
from .schema import load_blueprint, resolve_inputs
from .templating import flatten_mapping

REQUIRED_DOMAINS = ("master-data", "scenarios", "planning", "execution", "quality", "warehouse")
SECRET_OR_ENV_PATTERNS = (
    re.compile(r"https?://", re.IGNORECASE),
    re.compile(r"/Users/[^/\s]+/"),
    re.compile(r"[A-Za-z]:\\\\Users\\\\"),
    re.compile(r"(?i)\b(?:password|passwd|token|secret)\s*[:=]"),
)
KIND_LABELS = {"capability": "原子能力", "blueprint": "数据蓝图", "scenario": "组合场景"}
STATUS_LABELS = {"draft": "草稿", "reviewed": "已审核", "published": "已发布", "deprecated": "已废弃"}


def default_catalog_dir() -> Path:
    env = os.environ.get("QA_BLUEPRINTS_DIR", "").strip()
    if env:
        return Path(env).expanduser().resolve()
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / "data-blueprints"
        if candidate.is_dir():
            return candidate
    return Path.cwd() / "data-blueprints"


def _discover_paths(root: Path, *, include_template: bool = False) -> list[Path]:
    paths = []
    for path in sorted(root.rglob("blueprint.yaml")):
        rel = path.relative_to(root)
        if not include_template and "_template" in rel.parts:
            continue
        paths.append(path)
    return paths


def _blueprint_hash(snapshots: dict) -> str:
    raw = json.dumps(snapshots, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _load_logic_meta(logic_dir: Path) -> dict:
    meta_path = logic_dir / "logic.yaml"
    if not meta_path.exists():
        raise BlueprintValidationError(["缺少造数逻辑定义: {}/logic.yaml".format(logic_dir)])
    try:
        raw = yaml.safe_load(meta_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise BlueprintValidationError(["{}: 读取 logic.yaml 失败: {}".format(meta_path, exc)]) from exc
    if not isinstance(raw, dict):
        raise BlueprintValidationError(["{}: logic.yaml 顶层应为对象".format(meta_path)])
    lid = str(raw.get("id") or "").strip().lower()
    label = str(raw.get("label") or "").strip()
    if not lid or lid != logic_dir.name:
        raise BlueprintValidationError(["{}: logic id 应等于目录名 {}".format(meta_path, logic_dir.name)])
    if not label:
        raise BlueprintValidationError(["{}: logic label 不能为空".format(meta_path)])
    return {
        "id": lid,
        "label": label,
        "description": str(raw.get("description") or "").strip(),
        "path": str(meta_path),
    }


def catalog_logics(root: str | Path | None = None) -> list[dict]:
    """返回目录中可用的造数逻辑（standard / dafu / aolian / 后续逻辑）。"""
    base = Path(root).expanduser().resolve() if root else default_catalog_dir()
    if not base.is_dir():
        return []
    try:
        blueprints = load_catalog(base)
    except BlueprintValidationError:
        blueprints = {}
    out = []
    order = {"standard": 0, "dafu": 1, "aolian": 2}
    for child in sorted(base.iterdir(), key=lambda p: (order.get(p.name, 99), p.name)):
        if not child.is_dir() or child.name in ("_template", "__pycache__"):
            continue
        if not (child / "logic.yaml").exists():
            continue
        meta = _load_logic_meta(child)
        count = sum(1 for bid, bp in blueprints.items() if bp.get("logic") == meta["id"])
        meta["blueprints"] = count
        out.append(meta)
    return out


def load_catalog(root: str | Path | None = None, *, include_template: bool = False) -> dict:
    """加载并校验目录中的全部蓝图；返回 ``id -> blueprint``。"""
    catalog_root = Path(root).expanduser().resolve() if root else default_catalog_dir()
    if not catalog_root.is_dir():
        raise BlueprintValidationError(["蓝图目录不存在: {}".format(catalog_root)])
    errors = []
    items = {}
    for path in _discover_paths(catalog_root, include_template=include_template):
        try:
            bp = load_blueprint(path)
        except BlueprintValidationError as exc:
            errors.extend(exc.errors)
            continue
        rel = path.relative_to(catalog_root)
        if "_template" not in rel.parts:
            expected_id = rel.parent.as_posix()
            if bp["id"] != expected_id:
                errors.append("{}: id 应等于目录路径 {}".format(path, expected_id))
            if len(rel.parts) < 4:
                errors.append("{}: 路径应形如 <logic>/<domain>/<blueprint>/blueprint.yaml".format(path))
            else:
                if bp["logic"] != rel.parts[0]:
                    errors.append("{}: logic 应等于 {}".format(path, rel.parts[0]))
                if bp["domain"] != rel.parts[1]:
                    errors.append("{}: domain 应等于 {}".format(path, rel.parts[1]))
        if bp["id"] in items:
            errors.append("重复蓝图 ID: {}".format(bp["id"]))
        items[bp["id"]] = bp
    if errors:
        raise BlueprintValidationError(errors)
    return items


def _logic_display(bp: dict) -> str:
    lid = str(bp.get("logic") or "")
    label = str(bp.get("logic_label") or lid)
    return "{} ({})".format(label, lid) if label != lid else lid


def catalog_markdown(blueprints: dict) -> str:
    """生成稳定的人类可读目录。"""
    lines = [
        "# 测试数据蓝图目录",
        "",
        "> 本文件由 `python scripts/qa_data.py catalog --write` 自动生成，请勿手工修改；新增/修改蓝图后重新生成并提交。",
        "",
        "| 造数逻辑 | 业务域 | 蓝图 ID | 类型 | 状态 | 版本 | 能造什么 | 必需输入 | 需审核 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for bid in sorted(blueprints):
        bp = blueprints[bid]
        required = [key for key, decl in (bp.get("inputs") or {}).items() if decl.get("required")]
        def cell(value):
            return str(value or "").replace("|", "\\|").replace("\n", " ")
        lines.append("| {} | {} | `{}` | {} | {} | {} | {} | {} | {} |".format(
            cell(_logic_display(bp)), cell(bp.get("domain")), cell(bid),
            KIND_LABELS.get(bp.get("kind"), bp.get("kind")),
            STATUS_LABELS.get(bp.get("status"), bp.get("status")),
            cell(bp.get("version")),
            cell(bp.get("title")),
            cell("、".join(required) or "无"),
            "是" if (bp.get("review_required") or any(s.get("review_required") for s in bp.get("steps") or [])) else "否",
        ))
    lines.append("")
    return "\n".join(lines)


def catalog_markdown_path(root: str | Path | None = None) -> Path:
    base = Path(root).expanduser().resolve() if root else default_catalog_dir()
    return base / "CATALOG.md"


def write_catalog_markdown(root: str | Path | None = None) -> Path:
    base = Path(root).expanduser().resolve() if root else default_catalog_dir()
    blueprints = load_catalog(base)
    path = base / "CATALOG.md"
    path.write_text(catalog_markdown(blueprints), encoding="utf-8")
    return path


def _find_cycles(blueprints: dict) -> list[str]:
    graph = {}
    for bid, bp in blueprints.items():
        graph[bid] = [s["use"] for s in bp.get("steps") or [] if s.get("use")]
    state = {}
    stack = []
    cycles = []

    def visit(node):
        mark = state.get(node, 0)
        if mark == 1:
            try:
                start = stack.index(node)
                cycles.append(" -> ".join(stack[start:] + [node]))
            except ValueError:
                cycles.append(node)
            return
        if mark == 2:
            return
        state[node] = 1
        stack.append(node)
        for nxt in graph.get(node, []):
            if nxt in graph:
                visit(nxt)
        stack.pop()
        state[node] = 2

    for node in sorted(graph):
        visit(node)
    return cycles


def composition_allowed(source_logic: str, target_logic: str) -> bool:
    """环境专属逻辑不能用其他环境逻辑；任何逻辑都可复用 standard。"""
    source_logic = str(source_logic or "")
    target_logic = str(target_logic or "")
    if source_logic == target_logic:
        return True
    return target_logic == "standard" and source_logic != "standard"


def validate_catalog(root: str | Path | None = None, *, check_markdown: bool = True,
                     include_template: bool = True) -> list[str]:
    """返回目录级校验问题列表；空列表代表通过。"""
    base = Path(root).expanduser().resolve() if root else default_catalog_dir()
    problems = []
    if not base.is_dir():
        return ["蓝图目录不存在: {}".format(base)]
    required_files = ["README.md", "_template/README.md", "_template/blueprint.yaml", "standard/logic.yaml", "standard/README.md"]
    if check_markdown:
        required_files.append("CATALOG.md")
    for name in required_files:
        if not (base / name).exists():
            problems.append("缺少目录文件: {}".format(name))
    for domain in REQUIRED_DOMAINS:
        if not (base / "standard" / domain / "README.md").exists():
            problems.append("缺少标准领域说明: standard/{}/README.md".format(domain))

    logic_meta = {}
    for child in sorted(base.iterdir()):
        if not child.is_dir() or child.name in ("_template", "__pycache__"):
            continue
        if not (child / "README.md").exists():
            problems.append("缺少造数逻辑说明: {}/README.md".format(child.name))
        if not (child / "logic.yaml").exists():
            problems.append("缺少造数逻辑定义: {}/logic.yaml".format(child.name))
            continue
        try:
            meta = _load_logic_meta(child)
        except BlueprintValidationError as exc:
            problems.extend(exc.errors)
            continue
        logic_meta[child.name] = meta

    if (base / "_template/blueprint.yaml").exists():
        try:
            load_blueprint(base / "_template/blueprint.yaml")
        except BlueprintValidationError as exc:
            problems.extend(exc.errors)

    blueprints = {}
    domains_with_blueprints = set()
    for path in _discover_paths(base, include_template=False):
        try:
            bp = load_blueprint(path)
        except BlueprintValidationError as exc:
            problems.extend(exc.errors)
            continue
        rel = path.relative_to(base)
        expected_id = rel.parent.as_posix()
        if len(rel.parts) < 4:
            problems.append("{}: 路径应形如 <logic>/<domain>/<blueprint>/blueprint.yaml".format(rel))
        else:
            if bp["id"] != expected_id:
                problems.append("{}: id 应等于 {}".format(rel, expected_id))
            if bp["logic"] != rel.parts[0]:
                problems.append("{}: logic 应等于 {}".format(rel, rel.parts[0]))
            if bp["domain"] != rel.parts[1]:
                problems.append("{}: domain 应等于 {}".format(rel, rel.parts[1]))
            domains_with_blueprints.add((rel.parts[0], rel.parts[1]))
        if bp["logic"] not in logic_meta:
            problems.append("{}: 造数逻辑 {} 缺少 logic.yaml".format(rel, bp["logic"]))
        if bp["id"] in blueprints:
            problems.append("重复蓝图 ID: {}".format(bp["id"]))
        blueprints[bp["id"]] = bp
        text = path.read_text(encoding="utf-8")
        for pattern in SECRET_OR_ENV_PATTERNS:
            if pattern.search(text):
                problems.append("{}: 疑似包含环境地址/凭据/绝对路径".format(rel))

    for logic, domain in sorted(domains_with_blueprints):
        if not (base / logic / domain / "README.md").exists():
            problems.append("缺少领域说明: {}/{}/README.md".format(logic, domain))

    for bid, bp in blueprints.items():
        for step in bp.get("steps") or []:
            if step.get("use"):
                target = step["use"]
                if target not in blueprints:
                    problems.append("{}: 引用了不存在的蓝图 {}".format(bid, target))
                else:
                    target_bp = blueprints[target]
                    if not composition_allowed(bp.get("logic"), target_bp.get("logic")):
                        problems.append("{}: 造数逻辑 {} 不能引用 {}".format(
                            bid, bp.get("logic"), target_bp.get("logic")))
                    if bp.get("status") == "published" and target_bp.get("status") != "published":
                        problems.append("{}: 已发布蓝图不能引用未发布的 {}".format(bid, target))
        if bp.get("status") == "published":
            for idx, example in enumerate(bp.get("examples") or []):
                try:
                    resolve_inputs(bp, flatten_mapping(example), plan_id="catalog-example-{}".format(idx))
                except BlueprintValidationError as exc:
                    problems.append("{}.examples[{}]: {}".format(bid, idx, "; ".join(exc.errors)))

    for cycle in _find_cycles(blueprints):
        problems.append("蓝图组合存在循环依赖: {}".format(cycle))

    if check_markdown and (base / "CATALOG.md").exists():
        expected = catalog_markdown(blueprints)
        actual = (base / "CATALOG.md").read_text(encoding="utf-8")
        if actual != expected:
            problems.append("CATALOG.md 与 blueprint.yaml 不一致，请执行 qa_data catalog --write")
    return problems


def snapshots_from_root(root_bp: dict, blueprints: dict) -> dict:
    """从临时/用户自定义根蓝图与目录依赖构造快照闭包。"""
    snapshots = {}

    def collect(bp, stack):
        bid = bp["id"]
        if bid in stack:
            raise BlueprintValidationError(["蓝图组合存在循环依赖: {}".format(" -> ".join(stack + [bid]))])
        if bid in snapshots:
            return
        stack = stack + [bid]
        for step in bp.get("steps") or []:
            if not step.get("use"):
                continue
            target_id = step["use"]
            target = root_bp if target_id == root_bp["id"] else blueprints.get(target_id)
            if target is None:
                raise BlueprintValidationError(["{}: 引用了不存在的蓝图 {}".format(bid, target_id)])
            if not composition_allowed(bp.get("logic"), target.get("logic")):
                raise BlueprintValidationError(["{}: 造数逻辑 {} 不能引用 {}".format(
                    bid, bp.get("logic"), target.get("logic"))])
            collect(target, stack)
        snapshots[bid] = copy.deepcopy(bp)

    collect(root_bp, [])
    return snapshots


def blueprint_snapshots(root: str | Path | None, root_id: str) -> tuple[dict, dict]:
    """返回 (root blueprint, 依赖闭包快照)，并做 use 引用/循环检查。"""
    blueprints = load_catalog(root)
    if root_id not in blueprints:
        raise BlueprintValidationError(["未找到蓝图: {}".format(root_id)])
    snapshots = snapshots_from_root(blueprints[root_id], blueprints)
    return blueprints[root_id], snapshots


def snapshot_hash(snapshots: dict) -> str:
    return _blueprint_hash(snapshots)
