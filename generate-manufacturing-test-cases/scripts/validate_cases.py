#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""校验测试用例生成结果的结构完整性与可判定性（coverage.json v2）。

设计边界：
- 只校验机械可判的事实：结构、引用、覆盖完整性、分区闭环、12 视角处置、
  历史影响矩阵、占位符/模糊预期/异步时限、Markdown 与 JSON 一致性。
- 不评价业务语义是否正确，不替代执行验证，也不自动把对抗候选算入需求覆盖。
- 兼容旧版 coverage.json 读取：默认给 warning；--strict 要求升级到 v2。

用法：
    python3 scripts/validate_cases.py coverage.json
    python3 scripts/validate_cases.py coverage.json --markdown cases.md --strict
    python3 scripts/validate_cases.py coverage.json --json

退出码：0=通过；1=校验失败；2=参数、文件或 JSON 解析错误。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

CASE_SCHEMA_VERSION = 2
VALID_PRIORITIES = frozenset({"P0", "P1", "P2", "P3"})
VALID_CASE_KINDS = frozenset({"positive", "negative", "boundary", "regression", "observation"})
VALID_REQUIREMENT_STATUSES = frozenset({
    "defined", "undefined", "ambiguous", "conflict", "changed", "pending", "waived", "rejected",
})
VALID_ORACLE_MODES = frozenset({"ui", "api", "db", "mixed", "downstream"})
VALID_DECISION_STATUSES = frozenset({
    "open", "pending", "confirmed", "resolved", "approved", "rejected", "waived",
})
TERMINAL_DECISION_STATUSES = frozenset({"confirmed", "resolved", "approved", "rejected", "waived"})
VALID_HISTORY_STATUSES = frozenset({"provided", "none_found", "not_provided"})
VALID_TRIGGER_DISPOSITIONS = frozenset({"requirement", "excluded", "undefined"})
VALID_HISTORY_RELATIONS = frozenset({"override", "regression", "context"})
VALID_HISTORY_DISPOSITIONS = frozenset({"covered", "excluded", "undefined"})
VALID_ADV_DISPOSITIONS = frozenset({"open", "promoted", "rejected"})
VALID_LENS_DISPOSITIONS = frozenset({"cases", "adversarial", "decision", "not_applicable"})

# 12 个域无关测试视角。键名固定，供机器覆盖审计；中文名仅用于报告。
LENSES: tuple[str, ...] = (
    "value_boundaries",
    "missing_disabled",
    "sequence_state",
    "rule_composition",
    "quantity_conservation",
    "time_resource",
    "permission_scope",
    "field_mapping",
    "concurrency_idempotency",
    "failure_recovery",
    "query_observability",
    "history_regression",
)
LENS_NAMES = {
    "value_boundaries": "值域/等价类/边界/精度",
    "missing_disabled": "缺失/默认/未配置/未启用/停用",
    "sequence_state": "顺序/状态流转/操作合法性",
    "rule_composition": "多规则叠加/优先级/冲突",
    "quantity_conservation": "数量/合计/守恒/汇总口径",
    "time_resource": "时间/容量/资源/优先级/回退",
    "permission_scope": "权限/角色/范围/租户隔离",
    "field_mapping": "字段来源/映射/联动/上下游一致性",
    "concurrency_idempotency": "并发/多实体竞争/重复提交/幂等",
    "failure_recovery": "失败/回滚/取消/超时/恢复/全量校验",
    "query_observability": "查询/筛选/分页/导出/展示/可观测性",
    "history_regression": "历史变更/兼容/回归影响",
}

PLACEHOLDER = re.compile(
    r"\{[^{}\n]{0,24}(?:xxx|XXX|占位|某|待填|TODO)[^{}\n]*\}"
    r"|<[^<>\n]{0,24}(?:xxx|XXX|占位|某|待填|TODO)[^<>\n]*>"
    r"|某某|某数据|待补充|待填写|\bTBD\b"
)
VAGUE_ASSERTION = re.compile(
    r"^(?:功能正常|显示正常|操作成功|保存成功|提交成功|正常|成功|正确|无异常|符合预期|按预期|页面正常)[。.!！]?$"
)
ASYNC_WORDS = ("生成", "同步", "导出", "刷新", "推送", "异步", "轮询")
DEADLINE_WORDS = ("秒", "分钟", "毫秒", "超时", "时限", "以内", "之内", "不超过", "立即", "≤")
REQ_ID_RE = re.compile(r"R-[A-Za-z0-9][A-Za-z0-9_-]*")
CASE_ID_RE = re.compile(r"TC-[A-Za-z0-9][A-Za-z0-9_-]*")
HISTORY_ID_RE = re.compile(r"H-[A-Za-z0-9][A-Za-z0-9_-]*")
RANGE_ID_RE = re.compile(
    r"([A-Z][A-Z0-9]*-(?:[A-Z0-9]+-)*)(\d{2,})(?:\s*[~～]\s*(\d{2,})|((?:/\d{2,})+))?"
)


def _is_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _list(value: Any, name: str, errors: list[str]) -> list[Any]:
    if value is None:
        errors.append(f"{name}: 缺失，应为数组")
        return []
    if not isinstance(value, list):
        errors.append(f"{name}: 应为数组")
        return []
    return value


def _dict(value: Any, name: str, errors: list[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        errors.append(f"{name}: 应为对象")
        return {}
    return value


def _text_list(value: Any, name: str, errors: list[str]) -> list[str]:
    items = _list(value, name, errors)
    out: list[str] = []
    for idx, item in enumerate(items):
        if not _is_text(item):
            errors.append(f"{name}[{idx}]: 应为非空字符串")
        else:
            out.append(str(item).strip())
    if isinstance(value, list) and not out:
        errors.append(f"{name}: 至少需要 1 项")
    return out


def _refs(value: Any, name: str, errors: list[str]) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        errors.append(f"{name}: 应为数组")
        return []
    out: list[str] = []
    for idx, item in enumerate(value):
        if not _is_text(item):
            errors.append(f"{name}[{idx}]: 应为非空字符串")
            continue
        ref = str(item).strip()
        if ref not in out:
            out.append(ref)
    return out


def _parse_json(path: Path) -> Any:
    text = path.read_text(encoding="utf-8")
    return json.loads(text)


def _find_col(header: list[str], *names: str) -> int:
    for idx, cell in enumerate(header):
        if any(name in cell for name in names):
            return idx
    return -1


def _cells(line: str) -> list[str]:
    body = re.sub(r"(?<!\\)\|$", "", re.sub(r"^\|", "", line.strip()))
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", body)]


def _iter_tables(lines: list[str]):
    block: list[tuple[int, str]] = []
    for lineno, line in enumerate(lines, 1):
        stripped = line.strip()
        if stripped.startswith("|") and stripped.endswith("|"):
            block.append((lineno, line))
        elif block:
            yield block
            block = []
    if block:
        yield block


def _split_table(block: list[tuple[int, str]]):
    if len(block) < 3:
        return None
    header = _cells(block[0][1])
    if not re.fullmatch(r"[\s|:\-]+", block[1][1].strip()):
        return None
    return header, [(lineno, _cells(line)) for lineno, line in block[2:]]


def _expand_case_ids(text: str) -> set[str]:
    ids: set[str] = set()
    for match in RANGE_ID_RE.finditer(text):
        prefix, start_raw = match.group(1), match.group(2)
        if not prefix.startswith("TC-"):
            continue
        start = int(start_raw)
        width = len(start_raw)
        if match.group(3):
            numbers = list(range(start, int(match.group(3)) + 1))
        elif match.group(4):
            numbers = [start] + [int(x) for x in match.group(4).split("/") if x]
        else:
            numbers = [start]
        ids.update(f"{prefix}{n:0{width}d}" for n in numbers)
    ids.update(CASE_ID_RE.findall(text))
    return ids


def _active_ids(value: Any) -> set[str]:
    if not isinstance(value, list):
        return set()
    return {str(item).strip() for item in value if isinstance(item, str) and item.strip()}


def _decision_requirement_refs(decision: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for key in ("requirement_ids", "requirement_refs", "requirements", "requirement_ref", "requirement_id"):
        value = decision.get(key)
        values = value if isinstance(value, list) else ([value] if value is not None else [])
        for item in values:
            if isinstance(item, str) and item.strip() and item.strip() not in out:
                out.append(item.strip())
    return out


def _decision_case_id(decision: dict[str, Any], fallback: int) -> str:
    value = decision.get("id")
    return str(value).strip() if _is_text(value) else f"#{fallback}"


def _check_placeholders(value: Any, where: str, errors: list[str]) -> None:
    texts = value if isinstance(value, list) else [value]
    for text in texts:
        if not isinstance(text, str):
            continue
        hit = PLACEHOLDER.search(text)
        if hit:
            errors.append(f"{where}: 残留占位符 {hit.group(0)!r}")


def _check_async(combined: str, assertions: str, where: str, warnings: list[str]) -> None:
    if any(word in combined for word in ASYNC_WORDS) and not any(word in assertions for word in DEADLINE_WORDS):
        warnings.append(f"{where}: 异步动作未写明确时限（秒/分钟/超时等）")


def _legacy_validate(data: dict[str, Any], warnings: list[str]) -> dict[str, Any]:
    """旧版 sidecar 的最小兼容检查：只验核心映射，不假装修复缺失的 v2 信息。"""
    errors: list[str] = []
    requirements = _list(data.get("requirements"), "requirements", errors)
    cases = _list(data.get("cases"), "cases", errors)
    _list(data.get("invariants"), "invariants", errors)
    _list(data.get("exclusions"), "exclusions", errors)
    _list(data.get("decisions", []), "decisions", errors)

    req_ids: dict[str, int] = {}
    for idx, raw in enumerate(requirements):
        req = _dict(raw, f"requirements[{idx}]", errors)
        rid = str(req.get("id") or "").strip()
        if not rid:
            errors.append(f"requirements[{idx}]: 缺少 id")
        elif rid in req_ids:
            errors.append(f"requirements: 重复 id {rid}")
        else:
            req_ids[rid] = idx
    case_ids: set[str] = set()
    for idx, raw in enumerate(cases):
        case = _dict(raw, f"cases[{idx}]", errors)
        cid = str(case.get("id") or "").strip()
        if not cid:
            errors.append(f"cases[{idx}]: 缺少 id")
        elif cid in case_ids:
            errors.append(f"cases: 重复 id {cid}")
        case_ids.add(cid)
        refs = case.get("requirement_refs") or case.get("requirements") or []
        if isinstance(refs, str):
            refs = [refs]
        if not isinstance(refs, list) or not refs:
            errors.append(f"cases[{idx}]: 缺少 requirement_refs")
        else:
            for ref in refs:
                if req_ids and str(ref) not in req_ids:
                    errors.append(f"cases[{idx}]: 引用不存在的需求 {ref}")
    warnings.append("case_schema_version 缺失：按旧版 coverage 兼容检查；新交付请升级到 v2 并运行 --strict")
    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "summary": {
            "schema": "legacy",
            "requirements": len(requirements),
            "cases": len(cases),
            "cases_checked": len(case_ids),
        },
    }


def _parse_markdown(text: str) -> tuple[
    dict[str, str], dict[str, set[str]], dict[str, set[str]], bool, list[str]
]:
    """解析正式用例表与覆盖矩阵。返回 case->primary req、matrix req->case ids 等。"""
    lines = text.splitlines()
    md_cases: dict[str, str] = {}
    md_case_refs: dict[str, set[str]] = {}
    matrix: dict[str, set[str]] = {}
    case_table_seen = False
    matrix_seen = False
    errors: list[str] = []

    for block in _iter_tables(lines):
        parsed = _split_table(block)
        if not parsed:
            continue
        header, rows = parsed
        id_col = _find_col(header, "用例ID", "用例编号")
        expected_col = _find_col(header, "预期结果")
        req_col = _find_col(header, "需求点")
        if id_col >= 0 and expected_col >= 0 and req_col >= 0:
            case_table_seen = True
            for lineno, cells in rows:
                if len(cells) != len(header):
                    errors.append(f"Markdown 第 {lineno} 行: 列数与表头不一致（{len(cells)}/{len(header)}）")
                    continue
                cid = cells[id_col].strip()
                if not cid:
                    errors.append(f"Markdown 第 {lineno} 行: 用例ID为空")
                    continue
                if cid in md_cases:
                    errors.append(f"Markdown 第 {lineno} 行: 用例ID重复 {cid}")
                refs = REQ_ID_RE.findall(cells[req_col])
                if not refs:
                    errors.append(f"Markdown 第 {lineno} 行: {cid} 未写需求点")
                md_cases[cid] = refs[0] if refs else ""
                md_case_refs[cid] = set(refs)
            continue

        case_columns = [i for i, h in enumerate(header) if i != req_col and "用例" in h]
        if req_col >= 0 and case_columns:
            matrix_seen = True
            for lineno, cells in rows:
                if len(cells) != len(header):
                    errors.append(f"Markdown 第 {lineno} 行: 覆盖矩阵列数与表头不一致")
                    continue
                row_refs = REQ_ID_RE.findall(cells[req_col])
                if len(row_refs) != 1:
                    errors.append(f"Markdown 第 {lineno} 行: 覆盖矩阵需求点列应恰好包含 1 个 R-xx")
                    continue
                rid = row_refs[0]
                ids = set()
                for col in case_columns:
                    ids |= _expand_case_ids(cells[col])
                matrix.setdefault(rid, set()).update(ids)

    if not case_table_seen:
        errors.append("Markdown 未找到正式用例表（表头须含 用例ID/需求点/预期结果）")
    if not matrix_seen:
        errors.append("Markdown 未找到覆盖矩阵（表头须含 需求点与*用例列，如 正向用例/反向用例）")
    return md_cases, md_case_refs, matrix, matrix_seen, errors


def validate_coverage(
    data: Any,
    *,
    markdown_text: str | None = None,
    strict: bool = False,
) -> dict[str, Any]:
    """校验 coverage 对象，返回 {ok, errors, warnings, summary}。"""
    if not isinstance(data, dict):
        return {
            "ok": False,
            "errors": ["coverage.json 顶层应为对象"],
            "warnings": [],
            "summary": {},
        }

    errors: list[str] = []
    warnings: list[str] = []

    version_present = "case_schema_version" in data
    version = data.get("case_schema_version")
    if not version_present:
        report = _legacy_validate(data, warnings)
        if markdown_text is not None:
            # 旧版只校验 Markdown 表存在与 ID 集合基本一致，不假装具备 v2 的分区/视角能力。
            md_cases, _, _, _, md_errors = _parse_markdown(markdown_text)
            report["errors"].extend(md_errors)
            json_ids = {
                str(c.get("id") or "") for c in (data.get("cases") or []) if isinstance(c, dict)
            }
            md_ids = set(md_cases)
            if md_ids != json_ids:
                report["errors"].append(
                    "Markdown 与 JSON 用例ID不一致："
                    f"仅MD={sorted(md_ids - json_ids)}；仅JSON={sorted(json_ids - md_ids)}"
                )
        if strict:
            report["errors"] = list(report["errors"]) + [
                f"严格模式: {item}" for item in warnings
            ]
            report["warnings"] = []
        report["ok"] = not report["errors"]
        return report

    if version != CASE_SCHEMA_VERSION:
        errors.append(f"case_schema_version: 仅支持 {CASE_SCHEMA_VERSION}，实际为 {version!r}")

    inputs = _dict(data.get("inputs"), "inputs", errors)
    requirements_raw = _list(data.get("requirements"), "requirements", errors)
    cases_raw = _list(data.get("cases"), "cases", errors)
    invariants_raw = _list(data.get("invariants"), "invariants", errors)
    exclusions_raw = _list(data.get("exclusions"), "exclusions", errors)
    decisions_raw = _list(data.get("decisions"), "decisions", errors)
    trigger_scan = _list(data.get("trigger_scan"), "trigger_scan", errors)
    lens_scan_raw = _list(data.get("lens_scan"), "lens_scan", errors)
    adversarial_raw = _list(data.get("adversarial_candidates"), "adversarial_candidates", errors)
    history_impact = _list(data.get("history_impact"), "history_impact", errors)

    # ---- inputs / 历史来源 ----
    related_history = _list(inputs.get("related_history", []), "inputs.related_history", errors)
    history_status = str(inputs.get("history_status") or "").strip()
    if history_status not in VALID_HISTORY_STATUSES:
        errors.append(
            "inputs.history_status: 应为 provided / none_found / not_provided 之一"
        )
    history_note = str(inputs.get("history_note") or "").strip()
    history_map: dict[str, dict[str, Any]] = {}
    for idx, raw in enumerate(related_history):
        item = _dict(raw, f"inputs.related_history[{idx}]", errors)
        hid = str(item.get("id") or "").strip()
        if not hid:
            errors.append(f"inputs.related_history[{idx}]: 缺少 id")
        elif hid in history_map:
            errors.append(f"inputs.related_history: 重复 id {hid}")
        else:
            history_map[hid] = item
        if not _is_text(item.get("source")):
            errors.append(f"inputs.related_history[{idx}]: 缺少 source")
        if not _is_text(item.get("summary")):
            errors.append(f"inputs.related_history[{idx}]: 缺少 summary")
    if history_status == "provided" and not related_history:
        errors.append("inputs.history_status=provided 时 related_history 不能为空")
    if history_status in ("none_found", "not_provided") and related_history:
        errors.append("inputs.history_status 为 none_found/not_provided 时 related_history 应为空")
    if history_status in ("none_found", "not_provided") and not history_note:
        errors.append(
            "inputs.history_status 为 none_found/not_provided 时必须填写 history_note（如：未提供关联历史）"
        )
    domain_packs = _list(inputs.get("domain_packs", []), "inputs.domain_packs", errors)
    seen_packs: set[str] = set()
    for idx, raw in enumerate(domain_packs):
        item = _dict(raw, f"inputs.domain_packs[{idx}]", errors)
        pid = str(item.get("id") or "").strip()
        if not pid:
            errors.append(f"inputs.domain_packs[{idx}]: 缺少 id")
        elif pid in seen_packs:
            errors.append(f"inputs.domain_packs: 重复 id {pid}")
        else:
            seen_packs.add(pid)
        if "path" in item and not _is_text(item.get("path")):
            errors.append(f"inputs.domain_packs[{idx}].path: 应为非空字符串")

    # ---- requirements / dimensions / partitions ----
    req_map: dict[str, dict[str, Any]] = {}
    req_order: list[str] = []
    partitions: dict[str, dict[str, Any]] = {}
    req_lenses: dict[str, set[str]] = {}
    for idx, raw in enumerate(requirements_raw):
        req = _dict(raw, f"requirements[{idx}]", errors)
        rid = str(req.get("id") or "").strip()
        where = rid or f"requirements[{idx}]"
        if not rid:
            errors.append(f"requirements[{idx}]: 缺少 id")
        elif not rid.startswith("R-"):
            errors.append(f"{where}: 需求点 id 应以 R- 开头")
        elif rid in req_map:
            errors.append(f"requirements: 重复 id {rid}")
        else:
            req_map[rid] = req
            req_order.append(rid)
        if not _is_text(req.get("quote")):
            errors.append(f"{where}: 缺少原文引用 quote")
        if not _is_text(req.get("source")):
            errors.append(f"{where}: 缺少出处 source")
        status = str(req.get("status") or "defined").strip().lower()
        if status not in VALID_REQUIREMENT_STATUSES:
            errors.append(f"{where}: 非法需求状态 {status!r}")
        dims = _list(req.get("dimensions"), f"{where}.dimensions", errors)
        used_lenses: set[str] = set()
        if status == "defined" and not dims:
            errors.append(f"{where}: defined 需求至少需要 1 个测试维度")
        for d_idx, raw_dim in enumerate(dims):
            dim = _dict(raw_dim, f"{where}.dimensions[{d_idx}]", errors)
            lens = str(dim.get("lens") or "").strip()
            if lens not in LENSES:
                errors.append(f"{where}.dimensions[{d_idx}].lens: 未知测试视角 {lens!r}")
            elif lens in used_lenses:
                errors.append(f"{where}: dimensions 重复视角 {lens}")
            else:
                used_lenses.add(lens)
            parts = _list(dim.get("partitions"), f"{where}.dimensions[{d_idx}].partitions", errors)
            if not parts:
                errors.append(f"{where}.dimensions[{d_idx}].partitions: 至少需要 1 个分区")
            for p_idx, raw_part in enumerate(parts):
                part = _dict(raw_part, f"{where}.dimensions[{d_idx}].partitions[{p_idx}]", errors)
                pid = str(part.get("id") or "").strip()
                if not pid:
                    errors.append(f"{where}.dimensions[{d_idx}].partitions[{p_idx}]: 缺少 id")
                    continue
                qref = f"{rid}:{pid}"
                if qref in partitions:
                    errors.append(f"{where}: 重复分区引用 {qref}")
                if not _is_text(part.get("name")):
                    errors.append(f"{qref}: 缺少 name")
                required = part.get("required", True)
                if not isinstance(required, bool):
                    errors.append(f"{qref}.required: 应为布尔值")
                    required = True
                partitions[qref] = {
                    "requirement_ref": rid,
                    "lens": lens,
                    "required": required,
                    "covered_by": set(),
                }
        req_lenses[rid] = used_lenses
        if "negative_not_applicable_reason" in req and not isinstance(req.get("negative_not_applicable_reason"), str):
            errors.append(f"{where}.negative_not_applicable_reason: 应为字符串")
        if "positive_not_applicable_reason" in req and not isinstance(req.get("positive_not_applicable_reason"), str):
            errors.append(f"{where}.positive_not_applicable_reason: 应为字符串")
        oracle = req.get("oracle")
        if oracle is not None:
            orc = _dict(oracle, f"{where}.oracle", errors)
            if str(orc.get("mode") or "").lower() not in VALID_ORACLE_MODES:
                errors.append(f"{where}.oracle.mode: 应为 ui/api/db/mixed/downstream")
            if not _is_text(orc.get("expected")):
                errors.append(f"{where}.oracle.expected: 不能为空")

    if not req_map:
        errors.append("requirements: 至少需要 1 条需求点")

    # ---- exclusions / decisions（先建索引，供后续覆盖判断） ----
    whole_excluded: set[str] = set()
    excluded_partitions: set[str] = set()
    for idx, raw in enumerate(exclusions_raw):
        ex = _dict(raw, f"exclusions[{idx}]", errors)
        rid = str(ex.get("requirement_ref") or ex.get("id") or "").strip()
        if rid not in req_map:
            errors.append(f"exclusions[{idx}]: requirement_ref 引用不存在的需求 {rid!r}")
        if not _is_text(ex.get("reason")):
            errors.append(f"exclusions[{idx}]: 缺少 reason")
        pref = str(ex.get("partition_ref") or "").strip()
        if pref:
            if pref not in partitions:
                errors.append(f"exclusions[{idx}]: partition_ref 引用不存在的分区 {pref!r}")
            elif partitions[pref]["requirement_ref"] != rid:
                errors.append(f"exclusions[{idx}]: partition_ref 不属于需求 {rid}")
            else:
                excluded_partitions.add(pref)
        else:
            if rid in req_map:
                whole_excluded.add(rid)

    decision_map: dict[str, dict[str, Any]] = {}
    for idx, raw in enumerate(decisions_raw):
        dec = _dict(raw, f"decisions[{idx}]", errors)
        did = _decision_case_id(dec, idx + 1)
        if not str(dec.get("id") or "").strip():
            errors.append(f"decisions[{idx}]: 缺少 id")
        elif did in decision_map:
            errors.append(f"decisions: 重复 id {did}")
        else:
            decision_map[did] = dec
        refs = _decision_requirement_refs(dec)
        if not refs:
            errors.append(f"decisions[{idx}] ({did}): 至少关联 1 个需求点")
        for rid in refs:
            if rid not in req_map:
                errors.append(f"decisions[{idx}] ({did}): 引用不存在的需求 {rid}")
        status = str(dec.get("status") or "open").strip().lower()
        if status not in VALID_DECISION_STATUSES:
            errors.append(f"decisions[{idx}] ({did}): 非法状态 {status!r}")
        if status in TERMINAL_DECISION_STATUSES and not _is_text(dec.get("resolution")):
            errors.append(f"decisions[{idx}] ({did}): 已终结决策必须填写 resolution")
        for pref in _refs(dec.get("partition_refs"), f"decisions[{idx}].partition_refs", errors):
            if pref not in partitions:
                errors.append(f"decisions[{idx}] ({did}): partition_ref 不存在 {pref}")

    # ---- cases ----
    case_map: dict[str, dict[str, Any]] = {}
    cases_by_req: dict[str, list[str]] = {rid: [] for rid in req_order}
    case_negative: dict[str, bool] = {rid: False for rid in req_order}
    case_positive: dict[str, bool] = {rid: False for rid in req_order}
    for idx, raw in enumerate(cases_raw):
        case = _dict(raw, f"cases[{idx}]", errors)
        cid = str(case.get("id") or "").strip()
        where = cid or f"cases[{idx}]"
        if not cid:
            errors.append(f"cases[{idx}]: 缺少 id")
        elif cid.upper().startswith("ADV-"):
            errors.append(f"{where}: 对抗候选必须放 adversarial_candidates，不得混入正式用例")
        elif not cid.startswith("TC-"):
            errors.append(f"{where}: 正式用例 id 应以 TC- 开头")
        elif cid in case_map:
            errors.append(f"cases: 重复 id {cid}")
        else:
            case_map[cid] = case
        priority = str(case.get("priority") or "").strip().upper()
        if priority not in VALID_PRIORITIES:
            errors.append(f"{where}: 非法优先级 {priority!r}")
        kind = str(case.get("kind") or "").strip().lower()
        if kind not in VALID_CASE_KINDS:
            errors.append(f"{where}: kind 应为 {'/'.join(sorted(VALID_CASE_KINDS))}")
        if not _is_text(case.get("module")):
            errors.append(f"{where}: 缺少 module")
        if not _is_text(case.get("test_point")):
            errors.append(f"{where}: 缺少 test_point")
        preconditions = _text_list(case.get("preconditions"), f"{where}.preconditions", errors)
        steps = _text_list(case.get("steps"), f"{where}.steps", errors)
        assertions = _text_list(case.get("assertions"), f"{where}.assertions", errors)
        refs = _refs(case.get("requirement_refs"), f"{where}.requirement_refs", errors)
        if len(refs) != 1:
            errors.append(f"{where}: requirement_refs 必须恰好 1 个主需求点")
        primary = refs[0] if refs else ""
        if primary and primary not in req_map:
            errors.append(f"{where}: 引用不存在的需求点 {primary}")
        related = _refs(case.get("related_requirement_refs", []), f"{where}.related_requirement_refs", errors)
        for rid in related:
            if rid not in req_map:
                errors.append(f"{where}: related_requirement_refs 引用不存在需求 {rid}")
            if rid == primary:
                errors.append(f"{where}: related_requirement_refs 不应重复主需求 {rid}")
        part_refs = _refs(case.get("covers_partition_refs"), f"{where}.covers_partition_refs", errors)
        if not part_refs:
            errors.append(f"{where}: covers_partition_refs 不能为空")
        for pref in part_refs:
            if pref not in partitions:
                errors.append(f"{where}: 引用不存在的分区 {pref}")
            elif primary and partitions[pref]["requirement_ref"] != primary:
                errors.append(f"{where}: 分区 {pref} 不属于主需求 {primary}")
            else:
                partitions[pref]["covered_by"].add(cid)
        for hid in _refs(case.get("history_refs", []), f"{where}.history_refs", errors):
            if hid not in history_map:
                errors.append(f"{where}: history_refs 引用不存在历史 {hid}")
        for iid in _refs(case.get("invariant_ids", []), f"{where}.invariant_ids", errors):
            if iid not in {str(x.get("id") or "") for x in invariants_raw if isinstance(x, dict)}:
                errors.append(f"{where}: invariant_ids 引用不存在不变量 {iid}")

        for field_name, value in (
            ("test_point", case.get("test_point")),
            ("preconditions", preconditions),
            ("steps", steps),
            ("assertions", assertions),
        ):
            _check_placeholders(value, f"{where}.{field_name}", errors)
        for a_idx, assertion in enumerate(assertions):
            if VAGUE_ASSERTION.match(assertion.strip()):
                errors.append(f"{where}.assertions[{a_idx}]: 不可判定预期「{assertion}」")
        combined = " ".join(
            [str(case.get("test_point") or "")]
            + [str(x) for x in steps]
            + [str(x) for x in assertions]
        )
        _check_async(combined, " ".join(assertions), where, warnings)

        if primary in cases_by_req:
            cases_by_req[primary].append(cid)
            if kind == "negative":
                case_negative[primary] = True
            if kind == "positive":
                case_positive[primary] = True

    # invariant 引用的用例必须存在
    seen_invariants: set[str] = set()
    for idx, raw in enumerate(invariants_raw):
        inv = _dict(raw, f"invariants[{idx}]", errors)
        iid = str(inv.get("id") or "").strip()
        if not iid:
            errors.append(f"invariants[{idx}]: 缺少 id")
        elif iid in seen_invariants:
            errors.append(f"invariants: 重复 id {iid}")
        elif not _is_text(inv.get("name")):
            errors.append(f"{iid}: 缺少 name")
        if iid:
            seen_invariants.add(iid)
        for cid in _refs(inv.get("case_ids", []), f"{iid or idx}.case_ids", errors):
            if cid not in case_map:
                errors.append(f"{iid or idx}: case_ids 引用不存在用例 {cid}")

    # 需求自身的 case_ids 与 cases.requirement_refs 双向一致
    for rid in req_order:
        req = req_map[rid]
        expected = set(cases_by_req.get(rid, []))
        if "case_ids" not in req:
            errors.append(f"{rid}: 缺少 case_ids（没有正式用例时显式写 []）")
        else:
            declared = _active_ids(req.get("case_ids"))
            if declared != expected:
                errors.append(
                    f"{rid}.case_ids 与用例主需求不一致：仅声明={sorted(declared - expected)}；"
                    f"仅用例={sorted(expected - declared)}"
                )
        if rid in whole_excluded:
            continue
        has_terminal_decision = any(
            str(decision_map.get(did, {}).get("status") or "").lower() in TERMINAL_DECISION_STATUSES
            for did, dec in decision_map.items()
            if rid in _decision_requirement_refs(dec)
        )
        open_decision = any(
            str(dec.get("status") or "open").lower() in ("open", "pending")
            for dec in decision_map.values()
            if rid in _decision_requirement_refs(dec)
        )
        status = str(req.get("status") or "defined").lower()
        if status != "defined":
            if not any(rid in _decision_requirement_refs(dec) for dec in decision_map.values()):
                errors.append(f"{rid}: 非 defined 需求必须有对应决策")
            elif open_decision and not has_terminal_decision:
                warnings.append(f"{rid}: 需求状态为 {status}，决策仍 open/pending")
        if not expected:
            if has_terminal_decision:
                pass
            elif open_decision:
                warnings.append(f"{rid}: 尚无正式用例，已有 open/pending 决策待确认")
            else:
                errors.append(f"{rid}: 未映射正式用例，也没有排除项或已终结决策")
        else:
            if not case_positive[rid] and not _is_text(req.get("positive_not_applicable_reason")):
                errors.append(f"{rid}: 至少需要 1 条 positive 用例（或填写 positive_not_applicable_reason）")
            if not case_negative[rid] and not _is_text(req.get("negative_not_applicable_reason")):
                errors.append(f"{rid}: 至少需要 1 条 negative 用例（或填写 negative_not_applicable_reason）")
        if status == "defined" and not has_terminal_decision:
            for qref, part in partitions.items():
                if part["requirement_ref"] != rid or not part["required"]:
                    continue
                if qref in excluded_partitions:
                    continue
                decision_exempt = any(
                    qref in _refs(dec.get("partition_refs", []), "partition_refs", [])
                    and str(dec.get("status") or "").lower() in TERMINAL_DECISION_STATUSES
                    for dec in decision_map.values()
                )
                if not part["covered_by"] and not decision_exempt:
                    errors.append(f"{rid}: 必需分区 {qref} 未覆盖（需用例、分区排除或已终结决策）")

    # ---- trigger_scan ----
    if req_map and not trigger_scan:
        errors.append("trigger_scan: 需求点化后必须留下至少 1 条触发扫描记录")
    for idx, raw in enumerate(trigger_scan):
        item = _dict(raw, f"trigger_scan[{idx}]", errors)
        if not _is_text(item.get("signal")):
            errors.append(f"trigger_scan[{idx}]: 缺少 signal")
        if not _is_text(item.get("source")):
            errors.append(f"trigger_scan[{idx}]: 缺少 source")
        disposition = str(item.get("disposition") or "").strip()
        if disposition not in VALID_TRIGGER_DISPOSITIONS:
            errors.append(f"trigger_scan[{idx}]: disposition 为空或非法 {disposition!r}")
            continue
        refs = _refs(item.get("requirement_refs", []), f"trigger_scan[{idx}].requirement_refs", errors)
        if disposition == "requirement":
            if not refs:
                errors.append(f"trigger_scan[{idx}]: 落需求时必须写 requirement_refs")
            for rid in refs:
                if rid not in req_map:
                    errors.append(f"trigger_scan[{idx}]: 引用不存在的需求 {rid}")
        elif disposition == "excluded":
            if not _is_text(item.get("reason")):
                errors.append(f"trigger_scan[{idx}]: 排除时必须写 reason")
        elif disposition == "undefined":
            if not _is_text(item.get("reason")) and not item.get("decision_refs"):
                errors.append(f"trigger_scan[{idx}]: 需求未定义时必须写 reason 或 decision_refs")
        for did in _refs(item.get("decision_refs", []), f"trigger_scan[{idx}].decision_refs", errors):
            if did not in decision_map:
                errors.append(f"trigger_scan[{idx}]: 引用不存在的决策 {did}")

    # ---- adversarial_candidates ----
    adv_map: dict[str, dict[str, Any]] = {}
    for idx, raw in enumerate(adversarial_raw):
        adv = _dict(raw, f"adversarial_candidates[{idx}]", errors)
        aid = str(adv.get("id") or "").strip()
        where = aid or f"adversarial_candidates[{idx}]"
        if not aid or not aid.startswith("ADV-"):
            errors.append(f"{where}: 对抗候选 id 应以 ADV- 开头")
        elif aid in adv_map:
            errors.append(f"adversarial_candidates: 重复 id {aid}")
        else:
            adv_map[aid] = adv
        lens = str(adv.get("lens") or "").strip()
        if lens not in LENSES:
            errors.append(f"{where}: 未知视角 {lens!r}")
        if not _is_text(adv.get("hypothesis")):
            errors.append(f"{where}: 缺少 hypothesis")
        sources = _refs(adv.get("source_refs", []), f"{where}.source_refs", errors)
        if not sources:
            errors.append(f"{where}: source_refs 不能为空")
        for ref in sources:
            if ref not in req_map and ref not in history_map:
                errors.append(f"{where}: source_refs 引用不存在来源 {ref}")
        disp = str(adv.get("disposition") or "").strip()
        if disp not in VALID_ADV_DISPOSITIONS:
            errors.append(f"{where}: disposition 应为 open/promoted/rejected")
        if disp == "rejected" and not _is_text(adv.get("reason")):
            errors.append(f"{where}: rejected 候选必须写 reason")
        if disp == "promoted":
            cref = _refs(adv.get("case_refs", []), f"{where}.case_refs", errors)
            if not cref:
                errors.append(f"{where}: promoted 候选必须写 case_refs")
            for cid in cref:
                if cid not in case_map:
                    errors.append(f"{where}: case_refs 引用不存在用例 {cid}")

    # ---- lens_scan: 每个 R × 12 视角全部处置 ----
    lens_seen: dict[tuple[str, str], dict[str, Any]] = {}
    for idx, raw in enumerate(lens_scan_raw):
        item = _dict(raw, f"lens_scan[{idx}]", errors)
        scope = str(item.get("scope_ref") or "").strip()
        lens = str(item.get("lens") or "").strip()
        if scope not in req_map:
            errors.append(f"lens_scan[{idx}]: scope_ref 引用不存在需求 {scope!r}")
        if lens not in LENSES:
            errors.append(f"lens_scan[{idx}]: 未知视角 {lens!r}")
        key = (scope, lens)
        if key in lens_seen:
            errors.append(f"lens_scan: ({scope}, {lens}) 重复")
        else:
            lens_seen[key] = item
        disp = str(item.get("disposition") or "").strip()
        if disp not in VALID_LENS_DISPOSITIONS:
            errors.append(f"lens_scan[{idx}] ({scope}/{lens}): disposition 应为 cases/adversarial/decision/not_applicable")
            continue
        if disp == "cases":
            refs = _refs(item.get("case_refs", []), f"lens_scan[{idx}].case_refs", errors)
            if not refs:
                errors.append(f"lens_scan[{idx}] ({scope}/{lens}): cases 必须写 case_refs")
            for cid in refs:
                if cid not in case_map:
                    errors.append(f"lens_scan[{idx}]: case_refs 引用不存在用例 {cid}")
                elif scope in cases_by_req and cid not in cases_by_req[scope]:
                    errors.append(f"lens_scan[{idx}]: 用例 {cid} 的主需求不是 {scope}")
        elif disp == "adversarial":
            refs = _refs(item.get("adversarial_refs", []), f"lens_scan[{idx}].adversarial_refs", errors)
            if not refs:
                errors.append(f"lens_scan[{idx}] ({scope}/{lens}): adversarial 必须写 adversarial_refs")
            for aid in refs:
                if aid not in adv_map:
                    errors.append(f"lens_scan[{idx}]: adversarial_refs 引用不存在候选 {aid}")
                elif scope not in _refs(adv_map[aid].get("source_refs", []), "source_refs", []):
                    errors.append(f"lens_scan[{idx}]: 候选 {aid} 未关联需求 {scope}")
        elif disp == "decision":
            refs = _refs(item.get("decision_refs", []), f"lens_scan[{idx}].decision_refs", errors)
            if not refs:
                errors.append(f"lens_scan[{idx}] ({scope}/{lens}): decision 必须写 decision_refs")
            for did in refs:
                if did not in decision_map:
                    errors.append(f"lens_scan[{idx}]: decision_refs 引用不存在决策 {did}")
                elif scope not in _decision_requirement_refs(decision_map[did]):
                    errors.append(f"lens_scan[{idx}]: 决策 {did} 未关联需求 {scope}")
        elif disp == "not_applicable" and not _is_text(item.get("reason")):
            errors.append(f"lens_scan[{idx}] ({scope}/{lens}): not_applicable 必须写 reason")

    if req_map:
        for rid in req_order:
            for lens in LENSES:
                if (rid, lens) not in lens_seen:
                    errors.append(f"{rid}: 缺少测试视角处置 {lens}（{LENS_NAMES[lens]}）")

    # ---- history_impact ----
    impact_sources: set[str] = set()
    for idx, raw in enumerate(history_impact):
        item = _dict(raw, f"history_impact[{idx}]", errors)
        src = str(item.get("source_ref") or "").strip()
        if src not in history_map:
            errors.append(f"history_impact[{idx}]: source_ref 引用不存在历史 {src!r}")
        else:
            impact_sources.add(src)
        if str(item.get("relation") or "").strip() not in VALID_HISTORY_RELATIONS:
            errors.append(f"history_impact[{idx}]: relation 应为 override/regression/context")
        if not _is_text(item.get("old_rule")):
            errors.append(f"history_impact[{idx}]: 缺少 old_rule")
        refs = _refs(item.get("affected_requirement_refs", []), f"history_impact[{idx}].affected_requirement_refs", errors)
        for rid in refs:
            if rid not in req_map:
                errors.append(f"history_impact[{idx}]: 引用不存在需求 {rid}")
        disp = str(item.get("disposition") or "").strip()
        if disp not in VALID_HISTORY_DISPOSITIONS:
            errors.append(f"history_impact[{idx}]: disposition 应为 covered/excluded/undefined")
        elif disp == "covered":
            if not refs:
                errors.append(f"history_impact[{idx}]: covered 必须填写 affected_requirement_refs")
            cref = _refs(item.get("case_refs", []), f"history_impact[{idx}].case_refs", errors)
            if not cref:
                errors.append(f"history_impact[{idx}]: covered 必须写 case_refs")
            for cid in cref:
                if cid not in case_map:
                    errors.append(f"history_impact[{idx}]: case_refs 引用不存在用例 {cid}")
                elif refs and case_map[cid].get("requirement_refs") and \
                        case_map[cid]["requirement_refs"][0] not in refs:
                    errors.append(f"history_impact[{idx}]: 用例 {cid} 不属于受影响需求")
        elif disp == "excluded":
            if not _is_text(item.get("reason")):
                errors.append(f"history_impact[{idx}]: excluded 必须写 reason")
        elif disp == "undefined":
            dref = _refs(item.get("decision_refs", []), f"history_impact[{idx}].decision_refs", errors)
            if not dref:
                errors.append(f"history_impact[{idx}]: undefined 必须写 decision_refs")
            for did in dref:
                if did not in decision_map:
                    errors.append(f"history_impact[{idx}]: decision_refs 引用不存在决策 {did}")

    if history_status == "provided":
        for hid in history_map:
            if hid not in impact_sources:
                errors.append(f"{hid}: 历史来源未进入 history_impact 矩阵")

    # ---- Markdown 与 JSON 一致性 ----
    if markdown_text is not None:
        md_cases, md_case_refs, matrix, _, md_errors = _parse_markdown(markdown_text)
        errors.extend(md_errors)
        json_ids = set(case_map)
        md_ids = set(md_cases)
        if md_ids != json_ids:
            errors.append(
                "Markdown 与 JSON 正式用例ID不一致："
                f"仅MD={sorted(md_ids - json_ids)}；仅JSON={sorted(json_ids - md_ids)}"
            )
        for cid in sorted(md_ids & json_ids):
            refs = case_map[cid].get("requirement_refs") or []
            primary = str(refs[0]) if refs else ""
            if primary and primary not in md_case_refs.get(cid, set()):
                errors.append(f"Markdown 用例 {cid} 的需求点未包含 JSON 主需求 {primary}")
        if req_map:
            if set(matrix) != set(req_map):
                errors.append(
                    "Markdown 覆盖矩阵需求点与 JSON 不一致："
                    f"仅MD={sorted(set(matrix) - set(req_map))}；仅JSON={sorted(set(req_map) - set(matrix))}"
                )
            for rid in sorted(set(matrix) & set(req_map)):
                expected = set(cases_by_req.get(rid, []))
                if matrix[rid] != expected:
                    errors.append(
                        f"Markdown 覆盖矩阵 {rid} 与 JSON 用例不一致："
                        f"仅MD={sorted(matrix[rid] - expected)}；仅JSON={sorted(expected - matrix[rid])}"
                    )

    if strict:
        errors.extend(f"严格模式: {item}" for item in warnings)
        warnings = []

    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "summary": {
            "schema": f"v{CASE_SCHEMA_VERSION}",
            "requirements": len(req_map),
            "cases": len(case_map),
            "partitions": len(partitions),
            "required_partitions": sum(1 for x in partitions.values() if x["required"]),
            "trigger_scans": len(trigger_scan),
            "lens_scans": len(lens_seen),
            "adversarial_candidates": len(adv_map),
            "history_sources": len(history_map),
            "history_impacts": len(history_impact),
        },
    }


def _print_human(report: dict[str, Any], json_mode: bool = False) -> None:
    if json_mode:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    summary = report.get("summary") or {}
    print(
        "coverage 校验：{status}（schema={schema}, 需求={r}, 用例={c}, "
        "必需分区={p}, 视角处置={l}）".format(
            status="通过" if report.get("ok") else "未通过",
            schema=summary.get("schema", "?"),
            r=summary.get("requirements", 0),
            c=summary.get("cases", 0),
            p=summary.get("required_partitions", 0),
            l=summary.get("lens_scans", 0),
        )
    )
    for err in report.get("errors") or []:
        print(f"  [ERROR] {err}")
    for warn in report.get("warnings") or []:
        print(f"  [WARN] {warn}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="校验 generate-manufacturing-test-cases 的 coverage.json")
    ap.add_argument("coverage", type=Path, help="coverage.json 路径")
    ap.add_argument("--markdown", type=Path, help="对应 Markdown 用例文档；给定时校验用例ID与覆盖矩阵一致")
    ap.add_argument("--strict", action="store_true", help="warning 也按失败处理；同时要求 v2 schema")
    ap.add_argument("--json", action="store_true", dest="json_mode", help="输出机器可读 JSON")
    args = ap.parse_args(argv)

    try:
        data = _parse_json(args.coverage.expanduser())
    except Exception as exc:  # noqa: BLE001
        report = {"ok": False, "errors": [f"读取/解析 coverage.json 失败: {exc}"], "warnings": [], "summary": {}}
        _print_human(report, args.json_mode)
        return 2

    markdown_text: str | None = None
    if args.markdown:
        try:
            markdown_text = args.markdown.expanduser().read_text(encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            report = {"ok": False, "errors": [f"读取 Markdown 失败: {exc}"], "warnings": [], "summary": {}}
            _print_human(report, args.json_mode)
            return 2

    report = validate_coverage(data, markdown_text=markdown_text, strict=args.strict)
    _print_human(report, args.json_mode)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
