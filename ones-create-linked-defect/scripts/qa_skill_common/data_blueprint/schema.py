# -*- coding: utf-8 -*-
"""数据蓝图契约、校验和输入解析。"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .errors import BlueprintValidationError
from .naming import auto_code
from .templating import TOKEN_RE, flatten_mapping

STATUSES = ("draft", "reviewed", "published", "deprecated")
KINDS = ("capability", "blueprint", "scenario")
INPUT_TYPES = ("string", "integer", "number", "boolean", "array", "object", "any")
MODES = ("reuse_only", "ensure", "create_owned", "require_existing")
CONFLICT_POLICIES = ("block", "clone", "update_owned")
OPERATIONS = ("ensure", "transition")
ASSERTION_OPS = ("eq", "ne", "exists", "not_empty", "contains", "count_eq", "gte", "lte")
CLEANUP_POLICIES = ("delete_owned", "retain")

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_/-]*$")
_LOGIC_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
_INPUT_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*$")
_STEP_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_TOP_KEYS = {
    "id", "title", "domain", "logic", "logic_label", "kind", "version", "status", "description",
    "when_to_use", "when_not_to_use", "owner", "reviewers", "tags",
    "review_required", "cleanup", "inputs", "steps", "verify", "outputs",
    "examples", "reviewed_by", "reviewed_at", "metadata",
}
_STEP_KEYS = {
    "id", "capability", "use", "operation", "with", "depends_on", "mode",
    "on_conflict", "review_required", "when", "verify", "description", "metadata",
}


def _err(errors, message):
    errors.append(str(message))


def _is_text(value):
    return isinstance(value, str) and bool(value.strip())


def _string_list(value, field_name, errors, required=False):
    if value is None:
        if required:
            _err(errors, "{}: 必须填写非空数组".format(field_name))
        return []
    if not isinstance(value, list):
        _err(errors, "{}: 应为数组".format(field_name))
        return []
    out = []
    for idx, item in enumerate(value):
        if not _is_text(item):
            _err(errors, "{}[{}]: 应为非空字符串".format(field_name, idx))
        else:
            out.append(str(item).strip())
    if required and not out:
        _err(errors, "{}: 至少需要 1 项".format(field_name))
    return out


def _validate_assertions(value, field_name, errors):
    if value is None:
        return []
    if not isinstance(value, list):
        _err(errors, "{}: 应为数组".format(field_name))
        return []
    out = []
    for idx, raw in enumerate(value):
        where = "{}[{}]".format(field_name, idx)
        if not isinstance(raw, dict):
            _err(errors, where + ": 应为对象")
            continue
        path = raw.get("path")
        op = raw.get("op")
        if not _is_text(path):
            _err(errors, where + ": 缺少 path")
        if op not in ASSERTION_OPS:
            _err(errors, where + ": op 应为 {}".format("/".join(ASSERTION_OPS)))
        if op in ("eq", "ne", "contains", "count_eq", "gte", "lte") and "value" not in raw:
            _err(errors, where + ": op={} 必须提供 value".format(op))
        item = copy.deepcopy(raw)
        item["path"] = str(path).strip() if isinstance(path, str) else ""
        out.append(item)
    return out


def _validate_inputs(value, errors):
    if value is None:
        return {}
    if not isinstance(value, dict):
        _err(errors, "inputs: 应为对象")
        return {}
    out = {}
    for key, raw in value.items():
        key = str(key).strip()
        if not _INPUT_RE.match(key):
            _err(errors, "inputs.{}: 非法输入名（要求小写点路径）".format(key))
        if not isinstance(raw, dict):
            _err(errors, "inputs.{}: 应为对象".format(key))
            continue
        item = copy.deepcopy(raw)
        typ = item.get("type")
        if typ not in INPUT_TYPES:
            _err(errors, "inputs.{}: type 应为 {}".format(key, "/".join(INPUT_TYPES)))
        required = item.get("required", False)
        if not isinstance(required, bool):
            _err(errors, "inputs.{}.required: 应为布尔值".format(key))
            required = False
        if "default" in item and required:
            _err(errors, "inputs.{}: required=true 时不能同时设置 default".format(key))
        if "enum" in item and not isinstance(item["enum"], list):
            _err(errors, "inputs.{}.enum: 应为数组".format(key))
        item["required"] = required
        out[key] = item
    return out


def _validate_steps(value, errors, blueprint_review):
    if not isinstance(value, list) or not value:
        _err(errors, "steps: 必须是非空数组")
        return []
    out = []
    seen = set()
    for idx, raw in enumerate(value):
        where = "steps[{}]".format(idx)
        if not isinstance(raw, dict):
            _err(errors, where + ": 应为对象")
            continue
        extra = sorted(set(raw) - _STEP_KEYS)
        if extra:
            _err(errors, "{}: 未允许字段 {}".format(where, ", ".join(extra)))
        sid = str(raw.get("id") or "").strip()
        if not sid or not _STEP_RE.match(sid):
            _err(errors, where + ": 非法 id {!r}".format(sid))
        if sid in seen:
            _err(errors, "steps: 重复 id {}".format(sid))
        seen.add(sid)
        item = copy.deepcopy(raw)
        item["id"] = sid
        item["review_required"] = bool(item.get("review_required", False))
        item["depends_on"] = _string_list(item.get("depends_on", []), where + ".depends_on", errors)
        for dep in item["depends_on"]:
            if dep not in seen or dep == sid:
                _err(errors, "{}: depends_on 必须引用更早的步骤 {}".format(where, dep))
        is_use = "use" in item
        if is_use:
            if "capability" in item:
                _err(errors, where + ": use 与 capability 不能同时设置")
            if not _is_text(item.get("use")):
                _err(errors, where + ".use: 必须填写蓝图 ID")
            for forbidden in ("operation", "mode", "on_conflict"):
                if forbidden in item:
                    _err(errors, where + ": use 步骤不能设置 {}".format(forbidden))
            # use 步骤不写 operation，保持规范化快照可以再次校验。
        else:
            if not _is_text(item.get("capability")):
                _err(errors, where + ": 必须设置 capability 或 use")
            op = item.get("operation", "ensure")
            if op not in OPERATIONS:
                _err(errors, where + ": operation 应为 ensure/transition")
            item["operation"] = op
            if op == "ensure":
                mode = item.get("mode", "ensure")
                if mode not in MODES:
                    _err(errors, where + ": mode 应为 {}".format("/".join(MODES)))
                item["mode"] = mode
                conflict = item.get("on_conflict", "block")
                if conflict not in CONFLICT_POLICIES:
                    _err(errors, where + ": on_conflict 应为 {}".format("/".join(CONFLICT_POLICIES)))
                item["on_conflict"] = conflict
            else:
                for forbidden in ("mode", "on_conflict"):
                    if forbidden in item:
                        _err(errors, where + ": transition 不能设置 {}".format(forbidden))
        if "with" in item and not isinstance(item["with"], dict):
            _err(errors, where + ".with: 应为对象")
            item["with"] = {}
        item.setdefault("with", {})
        when = item.get("when")
        if when is not None:
            if not isinstance(when, (str, bool)):
                _err(errors, where + ".when: 应为字符串或布尔值")
            elif isinstance(when, str):
                for expr in TOKEN_RE.findall(when):
                    expr = expr.strip()
                    if not (expr == "inputs" or expr.startswith("inputs.")):
                        _err(errors, where + ".when: 只能引用 inputs.*，实际为 {}".format(expr))
        item["verify"] = _validate_assertions(item.get("verify"), where + ".verify", errors)
        if item["review_required"] or blueprint_review:
            # 仅用于聚合，不改变原始校验；review 由 planner 收集。
            pass
        out.append(item)
    return out


def validate_blueprint_dict(data: dict, *, path: str | None = None) -> dict:
    """校验蓝图并返回带默认值的规范化副本。"""
    errors = []
    if not isinstance(data, dict):
        raise BlueprintValidationError(["蓝图顶层应为对象"])
    extra = sorted(set(data) - _TOP_KEYS)
    if extra:
        _err(errors, "未允许的顶层字段: {}".format(", ".join(extra)))

    bid = str(data.get("id") or "").strip()
    if not bid or not _ID_RE.match(bid):
        _err(errors, "id: 必须是小写字母/数字/下划线/斜杠组成的标识")
    for field_name in ("title", "domain", "description", "owner"):
        if not _is_text(data.get(field_name)):
            _err(errors, "{}: 不能为空".format(field_name))
    logic = str(data.get("logic") or "").strip().lower()
    if not _LOGIC_RE.match(logic):
        _err(errors, "logic: 必须是小写字母/数字/下划线组成的造数逻辑名（如 standard/dafu/aolian）")
    logic_label = str(data.get("logic_label") or ("标准" if logic == "standard" else logic)).strip()
    if not logic_label:
        _err(errors, "logic_label: 不能为空")
    if bid and logic and not bid.startswith(logic + "/"):
        _err(errors, "id: 必须使用造数逻辑前缀 {}/".format(logic))
    kind = data.get("kind")
    if kind not in KINDS:
        _err(errors, "kind: 应为 {}".format("/".join(KINDS)))
    version = data.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        _err(errors, "version: 应为 >=1 的整数")
    status = data.get("status")
    if status not in STATUSES:
        _err(errors, "status: 应为 {}".format("/".join(STATUSES)))

    review_required = data.get("review_required", False)
    if not isinstance(review_required, bool):
        _err(errors, "review_required: 应为布尔值")
        review_required = False
    cleanup = data.get("cleanup", "delete_owned")
    if cleanup not in CLEANUP_POLICIES:
        _err(errors, "cleanup: 应为 {}".format("/".join(CLEANUP_POLICIES)))

    when_to_use = _string_list(data.get("when_to_use"), "when_to_use", errors)
    when_not_to_use = _string_list(data.get("when_not_to_use"), "when_not_to_use", errors)
    tags = _string_list(data.get("tags"), "tags", errors)
    reviewers = _string_list(data.get("reviewers"), "reviewers", errors)
    inputs = _validate_inputs(data.get("inputs"), errors)
    steps = _validate_steps(data.get("steps"), errors, review_required)
    verify = _validate_assertions(data.get("verify"), "verify", errors)

    outputs = data.get("outputs", {})
    if not isinstance(outputs, dict):
        _err(errors, "outputs: 应为对象")
        outputs = {}
    for key, value in outputs.items():
        if not _is_text(key) or not isinstance(value, (str, int, float, bool, type(None))):
            _err(errors, "outputs.{}: 应为模板字符串或简单值".format(key))

    examples = data.get("examples", [])
    if not isinstance(examples, list):
        _err(errors, "examples: 应为数组")
        examples = []
    for idx, item in enumerate(examples):
        if not isinstance(item, dict):
            _err(errors, "examples[{}]: 应为输入对象".format(idx))

    reviewed_by = str(data.get("reviewed_by") or "").strip()
    reviewed_at = str(data.get("reviewed_at") or "").strip()
    if reviewed_at and not _DATE_RE.match(reviewed_at):
        _err(errors, "reviewed_at: 应为 YYYY-MM-DD")
    if status == "published":
        if not reviewed_by:
            _err(errors, "published 蓝图必须填写 reviewed_by")
        if not reviewed_at:
            _err(errors, "published 蓝图必须填写 reviewed_at")
        if not examples:
            _err(errors, "published 蓝图必须至少提供 1 个 examples")
        if not when_to_use or not when_not_to_use:
            _err(errors, "published 蓝图必须填写 when_to_use 与 when_not_to_use")

    if errors:
        prefix = "{}: ".format(path) if path else ""
        raise BlueprintValidationError([prefix + item for item in errors])

    normalized = {
        "id": bid,
        "title": str(data.get("title")).strip(),
        "domain": str(data.get("domain")).strip(),
        "logic": logic,
        "logic_label": logic_label,
        "kind": kind,
        "version": version,
        "status": status,
        "description": str(data.get("description")).strip(),
        "when_to_use": when_to_use,
        "when_not_to_use": when_not_to_use,
        "owner": str(data.get("owner")).strip(),
        "reviewers": reviewers,
        "tags": tags,
        "review_required": review_required,
        "cleanup": cleanup,
        "inputs": inputs,
        "steps": steps,
        "verify": verify,
        "outputs": copy.deepcopy(outputs),
        "examples": copy.deepcopy(examples),
        "metadata": copy.deepcopy(data.get("metadata") or {}),
    }
    if reviewed_by:
        normalized["reviewed_by"] = reviewed_by
    if reviewed_at:
        normalized["reviewed_at"] = reviewed_at
    return normalized


def load_blueprint(path: str | Path) -> dict:
    """读取并校验一个 blueprint.yaml。"""
    p = Path(path).expanduser()
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8"))
    except Exception as exc:
        raise BlueprintValidationError(["{}: 读取 YAML 失败: {}".format(p, exc)]) from exc
    return validate_blueprint_dict(data, path=str(p))


def _check_type(value: Any, typ: str) -> bool:
    if typ == "any":
        return True
    if typ == "string":
        return isinstance(value, str)
    if typ == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if typ == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if typ == "boolean":
        return isinstance(value, bool)
    if typ == "array":
        return isinstance(value, list)
    if typ == "object":
        return isinstance(value, dict)
    return False


def _set_nested(target: dict, dotted: str, value: Any):
    parts = dotted.split(".")
    cur = target
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur[parts[-1]] = value


def resolve_inputs(blueprint: dict, supplied: dict | None, plan_id: str,
                   *, allow_unresolved: bool = False) -> dict:
    """合并默认值与用户输入，生成嵌套结构并处理自动编码。"""
    supplied = copy.deepcopy(supplied or {})
    declarations = blueprint.get("inputs") or {}
    errors = []
    unknown = sorted(set(supplied) - set(declarations))
    if unknown:
        errors.append("未知输入: {}".format(", ".join(unknown)))
    values = {}
    for key, decl in declarations.items():
        present = key in supplied
        if present:
            value = supplied[key]
        elif "default" in decl:
            value = copy.deepcopy(decl["default"])
        else:
            value = None
        if decl.get("required") and (value is None or value == ""):
            errors.append("缺少必填输入: {}".format(key))
            continue
        if value is not None:
            declared_type = decl.get("type", "any")
            if declared_type == "string" and isinstance(value, (int, float)) and not isinstance(value, bool):
                # 兼容 CLI 把纯数字 ID/编码解析成数字；ID 作为字符串输入时保持原值。
                value = str(value)
            unresolved = isinstance(value, str) and "{{" in value and allow_unresolved
            if not unresolved and not _check_type(value, declared_type):
                errors.append("输入 {} 类型应为 {}，实际为 {}".format(
                    key, declared_type, type(value).__name__))
            if decl.get("enum") and value not in decl["enum"] and not unresolved:
                errors.append("输入 {} 不在允许值中: {}".format(key, decl["enum"]))
        values[key] = value
    if errors:
        raise BlueprintValidationError(errors)

    for key, value in list(values.items()):
        if key.endswith(".code") and isinstance(value, str) and value.strip().lower() == "auto":
            scope = key.split(".")[0]
            name = values.get(scope + ".name")
            if not isinstance(name, str) or not name.strip():
                name = scope
            values[key] = auto_code(plan_id, scope, name)

    nested: dict = {}
    for key, value in values.items():
        _set_nested(nested, key, value)
    return nested


def flatten_inputs(nested: dict) -> dict:
    return flatten_mapping(nested)


def blueprint_required_inputs(blueprint: dict) -> list[str]:
    return [key for key, decl in (blueprint.get("inputs") or {}).items() if decl.get("required")]
