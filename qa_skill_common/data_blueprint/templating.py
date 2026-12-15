# -*- coding: utf-8 -*-
"""蓝图参数模板与断言表达式解析。

模板语法只支持 ``{{ path.to.value }}``，不执行任意表达式，避免把蓝图变成脚本。
"""
from __future__ import annotations

import copy
import re
from typing import Any

from .errors import MissingContextError

TOKEN_RE = re.compile(r"{{\s*([^{}]+?)\s*}}")
PATH_PART_RE = re.compile(r"([^\.\[\]]+)|\[(\d+)\]")


def has_template(value: Any) -> bool:
    if isinstance(value, str):
        return bool(TOKEN_RE.search(value))
    if isinstance(value, list):
        return any(has_template(x) for x in value)
    if isinstance(value, dict):
        return any(has_template(x) for x in value.values())
    return False


def get_path(context: dict, path: str) -> Any:
    """读取点路径/数组下标；不存在会抛出 MissingContextError。"""
    key = str(path or "").strip()
    if not key:
        raise MissingContextError("空路径")
    if isinstance(context, dict) and key in context:
        return context[key]
    current: Any = context
    for match in PATH_PART_RE.finditer(key):
        part = match.group(1) if match.group(1) is not None else int(match.group(2))
        if isinstance(current, dict):
            if part not in current:
                raise MissingContextError("缺少上下文: {}".format(key))
            current = current[part]
        elif isinstance(current, (list, tuple)):
            try:
                current = current[int(part)]
            except Exception as exc:
                raise MissingContextError("上下文下标无效: {}".format(key)) from exc
        else:
            raise MissingContextError("上下文路径不可读: {}".format(key))
    return current


def resolve_strict(value: Any, context: dict) -> Any:
    """严格解析模板；缺失路径报错。整段是单个模板时保留原对象类型。"""
    if isinstance(value, str):
        matches = list(TOKEN_RE.finditer(value))
        if not matches:
            return value
        if len(matches) == 1 and matches[0].span() == (0, len(value)):
            return copy.deepcopy(get_path(context, matches[0].group(1)))
        def repl(match):
            found = get_path(context, match.group(1))
            return "" if found is None else str(found)
        return TOKEN_RE.sub(repl, value)
    if isinstance(value, list):
        return [resolve_strict(item, context) for item in value]
    if isinstance(value, dict):
        return {key: resolve_strict(item, context) for key, item in value.items()}
    return value


def resolve_preview(value: Any, context: dict):
    """宽松解析：已知路径解析，未知路径保留模板并返回 unresolved=True。"""
    if isinstance(value, str):
        matches = list(TOKEN_RE.finditer(value))
        if not matches:
            return value, False
        if len(matches) == 1 and matches[0].span() == (0, len(value)):
            try:
                return copy.deepcopy(get_path(context, matches[0].group(1))), False
            except MissingContextError:
                return value, True
        unresolved = False
        def repl(match):
            nonlocal unresolved
            try:
                found = get_path(context, match.group(1))
                return "" if found is None else str(found)
            except MissingContextError:
                unresolved = True
                return match.group(0)
        return TOKEN_RE.sub(repl, value), unresolved
    if isinstance(value, list):
        out = []
        flag = False
        for item in value:
            resolved, item_flag = resolve_preview(item, context)
            out.append(resolved)
            flag = flag or item_flag
        return out, flag
    if isinstance(value, dict):
        out = {}
        flag = False
        for key, item in value.items():
            resolved, item_flag = resolve_preview(item, context)
            out[key] = resolved
            flag = flag or item_flag
        return out, flag
    return value, False


def evaluate_when(value: Any, context: dict) -> bool:
    """解析 when 条件；只允许布尔/字符串/数字及可解析模板。"""
    if value is None:
        return True
    if isinstance(value, bool):
        return value
    resolved = resolve_strict(value, context) if isinstance(value, str) else value
    if isinstance(resolved, bool):
        return resolved
    if isinstance(resolved, (int, float)):
        return bool(resolved)
    if resolved is None:
        return False
    text = str(resolved).strip().lower()
    if text in ("false", "0", "no", "n", "否", "关闭"):
        return False
    if text in ("true", "1", "yes", "y", "是", "开启"):
        return True
    return bool(text)


def flatten_mapping(value: Any, prefix: str = "") -> dict:
    """把嵌套输入展开成点路径，用于展示与检查。"""
    out = {}
    if isinstance(value, dict):
        for key, item in value.items():
            path = "{}.{}".format(prefix, key) if prefix else str(key)
            if isinstance(item, dict):
                out.update(flatten_mapping(item, path))
            else:
                out[path] = item
    else:
        out[prefix] = value
    return out
