# -*- coding: utf-8 -*-
"""需求引用的展示层格式化。

内部结构化数据始终保留 ``R-xx`` 作为稳定锚点；面向人阅读的测试报告和缺陷报告
按 ``contract.json.requirements[].quote`` 渲染需求正文，并保留 ``R-xx`` 作为追溯。
找不到正文时回退原始引用，不编造内容。
"""
from __future__ import annotations

from typing import Any, Iterable


def clean_text(value: Any) -> str:
    """把正文压成单行，避免 Markdown 表格/缺陷字段被换行截断。"""
    return " ".join(str(value or "").split())


def normalize_refs(value: Any) -> list[str]:
    """把 requirement_refs / 需求点 归一成去重字符串列表。"""
    if value is None:
        return []
    if isinstance(value, str):
        candidates: Iterable[Any] = [value]
    elif isinstance(value, dict):
        candidates = [value.get("id") or value.get("requirement_ref") or ""]
    elif isinstance(value, (list, tuple, set)):
        candidates = value
    else:
        candidates = [value]
    out: list[str] = []
    for item in candidates:
        if isinstance(item, dict):
            item = item.get("id") or item.get("requirement_ref") or ""
        ref = clean_text(item)
        if ref and ref not in out:
            out.append(ref)
    return out


def requirement_quote_map(requirements: Iterable[dict] | None) -> dict[str, str]:
    """建立 ``R-xx -> 需求正文`` 映射；无 quote 的需求不进入映射。"""
    out: dict[str, str] = {}
    for req in requirements or ():
        if not isinstance(req, dict):
            continue
        rid = clean_text(req.get("id") or req.get("requirement_ref"))
        quote = clean_text(req.get("quote"))
        if rid and quote:
            out[rid] = quote
    return out


def has_requirement_quote(refs: Any, requirements: Iterable[dict] | None) -> bool:
    """至少有一个引用能在 contract 中解析到需求正文。"""
    quotes = requirement_quote_map(requirements)
    return any(ref in quotes for ref in normalize_refs(refs))


def format_requirement_references(
    refs: Any,
    requirements: Iterable[dict] | None = None,
    *,
    include_ids: bool = True,
    separator: str = "；",
) -> str:
    """渲染需求正文；正文为主，``R-xx`` 仅作辅助追溯。

    - 相同正文的多个需求合并为 ``正文（R-01、R-02）``；
    - contract 中找不到正文的引用保留原始 ID，避免静默丢失追溯；
    - 无任何参数时返回空串，由调用方决定回退策略。
    """
    ordered: list[tuple[str, list[str]]] = []
    by_quote: dict[str, list[str]] = {}
    raw: list[str] = []
    quotes = requirement_quote_map(requirements)
    for ref in normalize_refs(refs):
        quote = quotes.get(ref)
        if quote:
            if quote not in by_quote:
                by_quote[quote] = []
                ordered.append((quote, by_quote[quote]))
            if ref not in by_quote[quote]:
                by_quote[quote].append(ref)
        elif ref not in raw:
            raw.append(ref)
    parts: list[str] = []
    for quote, ids in ordered:
        if include_ids and ids:
            parts.append("{}（{}）".format(quote, "、".join(ids)))
        else:
            parts.append(quote)
    parts.extend(raw)
    return separator.join(parts)
