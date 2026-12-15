# -*- coding: utf-8 -*-
"""蓝图断言求值器。"""
from __future__ import annotations

from .errors import MissingContextError
from .templating import get_path, resolve_strict


def evaluate_assertions(assertions: list | None, context: dict) -> list[str]:
    """返回失败项；空列表表示全部通过。只支持声明式比较，不执行脚本。"""
    failures = []
    for idx, raw in enumerate(assertions or []):
        if not isinstance(raw, dict):
            failures.append("verify[{}]: 非法断言".format(idx))
            continue
        path = str(raw.get("path") or "")
        op = str(raw.get("op") or "")
        expected_raw = raw.get("value")
        where = "{} {}".format(path, op).strip()
        try:
            actual = get_path(context, path)
        except MissingContextError:
            if op == "exists":
                failures.append("{}: 路径不存在".format(where))
            elif op == "ne":
                continue
            else:
                failures.append("{}: 路径不存在".format(where))
            continue
        if op == "exists":
            continue
        if op == "not_empty":
            if actual in (None, "", [], {}):
                failures.append("{}: 值为空".format(where))
            continue
        try:
            expected = resolve_strict(expected_raw, context) if isinstance(expected_raw, str) else expected_raw
        except MissingContextError as exc:
            failures.append("{}: 期望值无法解析: {}".format(where, exc))
            continue
        if op == "eq":
            if actual != expected:
                failures.append("{}: 期望 {!r} 实际 {!r}".format(where, expected, actual))
        elif op == "ne":
            if actual == expected:
                failures.append("{}: 不应等于 {!r}".format(where, expected))
        elif op == "contains":
            try:
                ok = expected in actual
            except Exception:
                ok = False
            if not ok:
                failures.append("{}: {!r} 不包含 {!r}".format(where, actual, expected))
        elif op == "count_eq":
            try:
                ok = len(actual) == int(expected)
            except Exception:
                ok = False
            if not ok:
                failures.append("{}: 数量应为 {}，实际 {!r}".format(where, expected, actual))
        elif op in ("gte", "lte"):
            try:
                left, right = float(actual), float(expected)
                ok = left >= right if op == "gte" else left <= right
            except Exception:
                ok = False
            if not ok:
                failures.append("{}: 期望 {} {!r}，实际 {!r}".format(where, op, expected, actual))
        else:
            failures.append("{}: 不支持的断言操作".format(where))
    return failures
