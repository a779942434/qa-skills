# -*- coding: utf-8 -*-
"""用例静态闸门：只查机械可判的问题，不评价业务正确性。

四类高频返工，人工评审常看漏、脚本能稳定拦住：
1. 占位符（{xxx}、<待填>、某某、某数据）留在提交的用例里；
2. 预期结果只写"正常/成功/正确"，执行时无法判定；
3. 异步动作（生成/同步/导出/刷新）的预期没有时限（警告）；
4. 用例 ID 重复、行内列数与表头不一致、覆盖矩阵漏列（警告）。

用法::

    python tools/check_cases.py                      # 查 knowledge-base/test-cases 全部
    python tools/check_cases.py 文件1.md 文件2.md
    python tools/check_cases.py --changed            # 只查 git 里新增/修改的 md（CI 用）
    python tools/check_cases.py --strict             # 警告也按失败处理

退出码：0=通过；1=有错误；2=参数或文件问题。
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DIR = ROOT / "knowledge-base" / "test-cases"

PLACEHOLDER = re.compile(
    r"\{[^{}\n]{0,24}(?:xxx|XXX|占位|某|待填|TODO)[^{}\n]*\}"
    r"|<[^<>\n]{0,24}(?:xxx|XXX|占位|某|待填|TODO)[^<>\n]*>"
    r"|某某|某数据|待补充|待填写|\bTBD\b")
VAGUE_EXPECTED = re.compile(
    r"^(?:功能正常|显示正常|操作成功|保存成功|提交成功|正常|成功|正确|无异常|符合预期|按预期|页面正常)[。.!！]?$")
ASYNC_WORDS = ("生成", "同步", "导出", "刷新", "推送", "异步", "轮询")
DEADLINE_WORDS = ("秒", "分钟", "毫秒", "超时", "时限", "以内", "之内", "不超过", "立即", "≤")
EMPTY_CELLS = ("", "无", "—", "-", "／", "/", "none", "N/A")
# 覆盖矩阵里的紧凑写法：TC-SLC-050~057、TC-SLC-002/003/004
RANGE_RE = re.compile(
    r"([A-Z][A-Z0-9]*-(?:[A-Z0-9]+-)*)(\d{2,})(?:\s*[~～]\s*(\d{2,})|((?:/\d{2,})+))?")
SINGLE_ID_RE = re.compile(r"[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*-[A-Z]?\d{2,}[A-Z]?")


def _cells(line: str) -> list[str]:
    # 支持单元格内用 \| 转义竖线，避免把一格拆成两格
    body = re.sub(r"(?<!\\)\|$", "", re.sub(r"^\|", "", line.strip()))
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", body)]


def _iter_tables(lines: list[str]):
    """产出连续的 | 行块（含行号）。"""
    block: list[tuple[int, str]] = []
    for lineno, line in enumerate(lines, 1):
        stripped = line.strip()
        if stripped.startswith("|") and stripped.endswith("|"):
            block.append((lineno, line))
        else:
            if block:
                yield block
                block = []
    if block:
        yield block


def _split_table(block: list[tuple[int, str]]):
    """拆成 (表头, 数据行[(行号, cells)])；不是合法表格返回 None。"""
    if len(block) < 3:
        return None
    header = _cells(block[0][1])
    if not re.fullmatch(r"[\s|:\-]+", block[1][1].strip()):
        return None
    return header, [(lineno, _cells(line)) for lineno, line in block[2:]]


def _find_col(header: list[str], *names: str) -> int:
    for idx, cell in enumerate(header):
        if any(name in cell for name in names):
            return idx
    return -1


def _expand_matrix(text: str) -> set[str]:
    """把矩阵单元格里的紧凑 ID 展开；看不懂的散文一律忽略。"""
    ids: set[str] = set()
    for match in RANGE_RE.finditer(text):
        prefix, start_raw = match.group(1), match.group(2)
        start = int(start_raw)
        width = len(start_raw)
        if match.group(3):
            numbers = list(range(start, int(match.group(3)) + 1))
        elif match.group(4):
            numbers = [start] + [int(x) for x in match.group(4).split("/") if x]
        else:
            numbers = [start]
        ids.update(f"{prefix}{n:0{width}d}" for n in numbers)
    ids.update(SINGLE_ID_RE.findall(text))
    return ids


def check_file(path: Path, strict: bool = False) -> dict:
    lines = path.read_text(encoding="utf-8").splitlines()
    errors: list[str] = []
    warnings: list[str] = []
    case_ids: dict[str, int] = {}
    requirement_ids: set[str] = set()
    matrix_ids: set[str] = set()
    matrix_seen = False
    case_rows: list[tuple[int, dict[str, str]]] = []
    checked = 0

    for block in _iter_tables(lines):
        parsed = _split_table(block)
        if not parsed:
            continue
        header, rows = parsed
        id_col = _find_col(header, "用例ID", "用例编号")
        expected_col = _find_col(header, "预期结果", "预期")
        req_col = _find_col(header, "需求点")
        has_case_col = _find_col(header, "用例") >= 0

        if id_col >= 0 and expected_col >= 0:
            step_col = _find_col(header, "操作步骤", "步骤")
            pre_col = _find_col(header, "前置条件", "前置")
            for lineno, cells in rows:
                if len(cells) != len(header):
                    errors.append(f"{path}:{lineno}: 列数与表头不一致（{len(cells)}/{len(header)}）")
                    continue
                row = {name: cells[i] for i, name in enumerate(header)}
                cid = cells[id_col]
                if not cid:
                    errors.append(f"{path}:{lineno}: 用例 ID 为空")
                    continue
                checked += 1
                if cid in case_ids:
                    errors.append(f"{path}:{lineno}: 用例 ID 重复 {cid}（首次在第 {case_ids[cid]} 行）")
                else:
                    case_ids[cid] = lineno
                expected = cells[expected_col]
                steps = cells[step_col] if step_col >= 0 else ""
                pre = cells[pre_col] if pre_col >= 0 else ""
                for name, value in row.items():
                    hit = PLACEHOLDER.search(value)
                    if hit:
                        errors.append(f"{path}:{lineno}: {cid} 列「{name}」残留占位符 {hit.group(0)!r}")
                if not expected:
                    errors.append(f"{path}:{lineno}: {cid} 预期结果为空")
                elif VAGUE_EXPECTED.match(expected):
                    errors.append(f"{path}:{lineno}: {cid} 预期结果不可判定（仅写「{expected}」）")
                if any(w in expected for w in ASYNC_WORDS) and not any(
                        w in expected for w in DEADLINE_WORDS):
                    warnings.append(f"{path}:{lineno}: {cid} 异步动作预期未写时限（补 秒/分钟/超时 等）")
                if not steps:
                    errors.append(f"{path}:{lineno}: {cid} 操作步骤为空")
                if pre in EMPTY_CELLS and any(w in steps for w in ("依赖", "已有", "基于", "需要")):
                    warnings.append(f"{path}:{lineno}: {cid} 步骤依赖数据但前置条件未写来源")
                case_rows.append((lineno, row))
            continue

        if req_col >= 0 and id_col < 0 and any(k in "".join(header) for k in ("验收", "原文", "来源", "描述")):
            for _, cells in rows:
                if req_col < len(cells):
                    rid = cells[req_col].strip()
                    if rid:
                        requirement_ids.add(rid)
            continue

        if req_col >= 0 and has_case_col:
            for _, cells in rows:
                for col in range(len(header)):
                    if col != req_col and col < len(cells):
                        matrix_ids |= _expand_matrix(cells[col])
            matrix_seen = True

    if checked:
        if matrix_seen:
            for lineno, row in case_rows:
                cid = row.get("用例ID") or row.get("用例编号") or ""
                rid = row.get("需求点", "")
                if cid and cid not in matrix_ids:
                    warnings.append(f"{path}:{lineno}: 用例 {cid} 未出现在覆盖矩阵")
                for ref in re.split(r"[、,，/\s]+", rid):
                    if re.fullmatch(r"R[-_]?\w+", ref) and requirement_ids and ref not in requirement_ids:
                        warnings.append(f"{path}:{lineno}: 用例 {cid} 引用的需求点 {ref} 未在需求点表定义")
        elif requirement_ids:
            warnings.append(f"{path}: 存在需求点表但没有覆盖矩阵")
    if strict:
        errors.extend(warnings)
        warnings = []
    return {"path": str(path), "cases": checked, "errors": errors, "warnings": warnings}


def _changed_files() -> list[Path]:
    """git 工作区里新增或修改的 Markdown（CI 里通常为空）。"""
    try:
        tracked = subprocess.run(
            ["git", "diff", "--name-only", "--diff-filter=ACMR", "HEAD"],
            cwd=ROOT, capture_output=True, text=True, timeout=20)
        untracked = subprocess.run(
            ["git", "ls-files", "--others", "--exclude-standard"],
            cwd=ROOT, capture_output=True, text=True, timeout=20)
    except Exception:
        return []
    prefix = DEFAULT_DIR.relative_to(ROOT).as_posix() + "/"
    names = [n for n in tracked.stdout.splitlines() + untracked.stdout.splitlines()
             if n.endswith(".md") and n.startswith(prefix)]
    return [ROOT / n for n in names if (ROOT / n).exists()]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="用例静态闸门（占位符/不可判定/异步时限/矩阵一致性）")
    ap.add_argument("files", nargs="*", help="待检查的 Markdown；默认查 knowledge-base/test-cases")
    ap.add_argument("--dir", default=None, help="改用指定目录下的 *.md")
    ap.add_argument("--changed", action="store_true", help="只查 git 新增/修改的 md")
    ap.add_argument("--strict", action="store_true", help="警告也按失败处理")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--quiet", action="store_true", help="只打印错误和汇总，不逐条列警告")
    args = ap.parse_args(argv)

    if args.files:
        paths = [Path(f) for f in args.files]
    elif args.changed:
        paths = _changed_files()
        if not paths:
            print("本次无新增/修改的用例文件")
            return 0
    else:
        base = Path(args.dir) if args.dir else DEFAULT_DIR
        paths = sorted(base.glob("*.md")) if base.exists() else []
    if not paths:
        print("没有找到待检查的用例文件", file=sys.stderr)
        return 2

    results = [check_file(p, strict=args.strict) for p in paths]
    errors = sum(len(r["errors"]) for r in results)
    warnings = sum(len(r["warnings"]) for r in results)
    cases = sum(r["cases"] for r in results)
    if args.json:
        import json
        print(json.dumps({"files": results, "cases": cases, "errors": errors,
                          "warnings": warnings}, ensure_ascii=False, indent=2))
    else:
        for r in results:
            for msg in r["errors"]:
                print(msg)
            if not args.quiet:
                for msg in r["warnings"]:
                    print(msg)
        print(f"检查 {len(results)} 个文件、{cases} 条用例：{errors} 个错误，{warnings} 个警告")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
