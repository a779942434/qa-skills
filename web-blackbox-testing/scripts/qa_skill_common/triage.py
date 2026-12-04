# -*- coding: utf-8 -*-
"""批量失败分流（triage）：把"一片用例失败"从体力活变成有记录的判定。

触发条件：同一批次失败 >=3 条。顺序固定：先全局扫描（G）、再聚簇（S），
最后才允许对个体重跑定性。每条失败用例必须落到 A/B1/B2/C/D/U 之一，
且证据分级要撑得住该结论；未定性的 U 会一直挂在未闭环里，不能当通过。

数据落在 <run-dir>/triage.json，渲染成 triage_<date>.md 供人看。
"""
from __future__ import annotations

import json
from datetime import date as date_cls
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
TRIAGE_FILE = "triage.json"
DEFAULT_THRESHOLD = 3
FAILED_STATUSES = ("失败", "fail", "failed", "不通过")

# 分类含义固定，避免同一现象在不同运行里被归到不同类。
CLASS_LABELS = {
    "A": "真实缺陷",
    "B1": "需求/环境已变更",
    "B2": "用例/脚本自身问题",
    "C": "修复后原样复验",
    "D": "多轮反复失败，升级",
    "U": "未定性",
}
CLASS_HINTS = {
    "A": "需 E3/E4 运行证据 + S 聚簇复核；缺一不可",
    "B1": "basics 必填：commit / 需求章节 / 用户裁决，三者之一",
    "B2": "basics 必填：指到具体用例 ID 或脚本路径",
    "C": "retest 必填：记录原环境原数据重跑次数与结果",
    "D": "note 必填：同一 TC 连续 >=3 轮失败，升级给人",
    "U": "note 必填：写清缺什么证据；U 不计入闭环",
}
VALID_CLASSES = tuple(CLASS_LABELS)
RUNNING_LEVELS = ("E3", "E4")


def triage_path(run_dir: str | Path) -> Path:
    return Path(run_dir).expanduser() / TRIAGE_FILE


def _read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load_triage(run_dir: str | Path) -> dict:
    data = _read_json(triage_path(run_dir), {})
    if not isinstance(data, dict):
        data = {}
    data.setdefault("schema_version", SCHEMA_VERSION)
    data.setdefault("date", date_cls.today().isoformat())
    data.setdefault("threshold", DEFAULT_THRESHOLD)
    data.setdefault("items", [])
    if not isinstance(data["items"], list):
        data["items"] = []
    return data


def failed_cases(coverage: dict) -> list[dict]:
    """从 coverage.json 取失败用例；兼容 cases 为 dict 或 list。"""
    cases = coverage.get("cases") if isinstance(coverage, dict) else {}
    if isinstance(cases, dict):
        values = list(cases.values())
    elif isinstance(cases, list):
        values = cases
    else:
        values = []
    out = []
    for case in values:
        if not isinstance(case, dict):
            continue
        status = str(case.get("status") or "").strip()
        if status in FAILED_STATUSES or status.lower() in FAILED_STATUSES:
            out.append(case)
    return out


def init_triage(run_dir: str | Path, *, threshold: int = DEFAULT_THRESHOLD,
                date: str = "", force: bool = False) -> dict:
    """按失败用例初始化分流表；失败数不足阈值时不动手。"""
    run_dir = Path(run_dir).expanduser()
    coverage_path = run_dir / "coverage.json"
    if not coverage_path.exists():
        raise FileNotFoundError("运行包缺少 coverage.json，无法分流")
    coverage = _read_json(coverage_path, {})
    failed = failed_cases(coverage)
    result = {
        "triggered": len(failed) >= threshold,
        "threshold": threshold,
        "failed": len(failed),
        "file": str(triage_path(run_dir)),
    }
    if not result["triggered"]:
        result["next_hint"] = "失败数不足阈值，先按单条失败流程处理，不做批量分流"
        return result

    data = load_triage(run_dir)
    if force:
        data = {"schema_version": SCHEMA_VERSION, "date": date or date_cls.today().isoformat(),
                "threshold": threshold, "items": []}
    data["threshold"] = threshold
    if date:
        data["date"] = date
    known = {str(item.get("case_id") or "") for item in data["items"]}
    added = 0
    for case in failed:
        cid = str(case.get("id") or "")
        if not cid or cid in known:
            continue
        data["items"].append({
            "case_id": cid,
            "title": str(case.get("title") or case.get("name") or ""),
            "module": str(case.get("module") or ""),
            "priority": str(case.get("priority") or ""),
            "class": "",
            "status": "open",
            "pending": True,
            "g_signal": "",
            "s_review": "",
            "evidence": {"level": "", "source": ""},
            "basis": "",
            "retest": "",
            "note": "",
            "disposition": "",
            "updated_at": "",
        })
        known.add(cid)
        added += 1
    _write_json(triage_path(run_dir), data)
    result["added"] = added
    result["items"] = len(data["items"])
    result["markdown"] = str(render_triage(run_dir))
    return result


def _validate_item(item: dict) -> list[str]:
    cid = str(item.get("case_id") or "")
    cls = str(item.get("class") or "").strip().upper()
    problems: list[str] = []
    if item.get("pending"):
        return problems
    if not cls:
        return [f"{cid}: 未分类"]
    if cls not in VALID_CLASSES:
        return [f"{cid}: 未知分类 {cls}"]
    level = str((item.get("evidence") or {}).get("level") or "").upper()
    if cls == "A":
        if level not in RUNNING_LEVELS:
            problems.append(f"{cid}: A 类需 E3/E4 运行证据（当前 {level or '无'}）")
        if not str(item.get("s_review") or "").strip():
            problems.append(f"{cid}: A 类需 S 聚簇复核结论")
    if cls == "B1" and not str(item.get("basis") or "").strip():
        problems.append(f"{cid}: B1 类需 basis（commit/需求章节/用户裁决）")
    if cls == "B2" and not str(item.get("basis") or "").strip():
        problems.append(f"{cid}: B2 类需 basis（用例 ID 或脚本路径）")
    if cls == "C" and not str(item.get("retest") or "").strip():
        problems.append(f"{cid}: C 类需 retest（重跑次数与结果）")
    if cls == "D" and not (str(item.get("note") or "").strip() or item.get("defect_id")):
        problems.append(f"{cid}: D 类需 note 或已登记缺陷/工单")
    if cls == "U" and not str(item.get("note") or "").strip():
        problems.append(f"{cid}: U 类需 note 说明缺什么证据")
    return problems


def set_classification(run_dir: str | Path, case_id: str, *, cls: str,
                       level: str = "", evidence_source: str = "", basis: str = "",
                       retest: str = "", note: str = "", s_review: str = "",
                       g_signal: str = "", disposition: str = "",
                       defect_id: str = "") -> dict:
    """写入一条失败用例的分流结论；校验不通过则不落盘。"""
    run_dir = Path(run_dir).expanduser()
    data = load_triage(run_dir)
    cls = str(cls or "").strip().upper()
    if cls not in VALID_CLASSES:
        raise ValueError(f"未知分类 {cls}，可选 {', '.join(VALID_CLASSES)}")
    target = None
    for item in data["items"]:
        if str(item.get("case_id") or "") == case_id:
            target = item
            break
    if target is None:
        raise KeyError(f"分流表里没有用例 {case_id}，先跑 triage init")
    target["class"] = cls
    target.pop("pending", None)
    target["status"] = "open" if cls == "U" else "fact"
    target["evidence"] = {"level": str(level or "").upper(), "source": str(evidence_source or "")}
    for key, value in (("basis", basis), ("retest", retest), ("note", note),
                       ("s_review", s_review), ("g_signal", g_signal),
                       ("disposition", disposition), ("defect_id", defect_id)):
        if value:
            target[key] = value
    target["updated_at"] = date_cls.today().isoformat()
    problems = _validate_item(target)
    if problems:
        return {"ok": False, "errors": problems, "item": target}
    _write_json(triage_path(run_dir), data)
    return {"ok": True, "item": target, "markdown": str(render_triage(run_dir))}


def check_triage(run_dir: str | Path, *, strict: bool = False) -> dict:
    """校验分流表：未分类、缺证据、U 未闭环都算问题。"""
    data = load_triage(run_dir)
    errors: list[str] = []
    counts = {cls: 0 for cls in VALID_CLASSES}
    unresolved = 0
    for item in data["items"]:
        cls = str(item.get("class") or "").strip().upper()
        if cls in counts:
            counts[cls] += 1
        if cls == "U" or item.get("pending"):
            unresolved += 1
        errors.extend(_validate_item(item))
    if strict and unresolved:
        errors.append(f"仍有 {unresolved} 条 U 未定性")
    summary = {
        "items": len(data["items"]),
        "classified": sum(v for k, v in counts.items() if k != "U"),
        "unresolved": unresolved,
        "by_class": counts,
    }
    return {"ok": not errors, "errors": errors, "summary": summary, "data": data}


def render_triage(run_dir: str | Path) -> Path:
    """渲染分流表为 Markdown，返回文件路径。"""
    run_dir = Path(run_dir).expanduser()
    data = load_triage(run_dir)
    lines = [
        f"# 批量失败分流 {data.get('date', '')}",
        "",
        f"- 触发阈值：失败 >= {data.get('threshold', DEFAULT_THRESHOLD)} 条",
        f"- 条目数：{len(data['items'])}",
        f"- 未闭环（U）：{sum(1 for i in data['items'] if str(i.get('class')) == 'U')}",
        "",
        "| 用例 | 分类 | 证据 | 依据/重跑 | 处置 | 状态 |",
        "|---|---|---|---|---|---|",
    ]
    for item in data["items"]:
        cls = str(item.get("class") or "").upper() or "—"
        label = CLASS_LABELS.get(cls, "")
        ev = item.get("evidence") or {}
        ev_text = "/".join(x for x in (str(ev.get("level") or ""), str(ev.get("source") or "")) if x) or "—"
        basis = str(item.get("basis") or item.get("retest") or item.get("note") or "—")
        status = "已定性" if item.get("status") == "fact" else "未闭环"
        lines.append("| {} | {} {} | {} | {} | {} | {} |".format(
            item.get("case_id", ""), cls, label, ev_text,
            basis.replace("|", "/").replace("\n", " "),
            str(item.get("disposition") or "—").replace("|", "/"), status))
    lines.append("")
    lines.append("> A 类必须同时有 E3/E4 运行证据和 S 聚簇复核；U 未定性不算通过。")
    out = run_dir / f"triage_{data.get('date') or date_cls.today().isoformat()}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out
