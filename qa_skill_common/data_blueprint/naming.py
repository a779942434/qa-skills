# -*- coding: utf-8 -*-
"""数据蓝图命名、计划 ID 与克隆命名策略。"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import uuid
from datetime import datetime


def _clean_ascii(text: str, fallback: str) -> str:
    value = re.sub(r"[^A-Za-z0-9]+", "-", str(text or "")).strip("-").upper()
    return value[:18] or fallback


def make_plan_id(blueprint_id: str) -> str:
    """生成唯一计划 ID。"""
    stem = _clean_ascii(str(blueprint_id or "data").split("/")[-1], "DATA").lower()
    return "dp-{}-{}-{}".format(
        datetime.now().strftime("%Y%m%d-%H%M%S"), stem[:16], uuid.uuid4().hex[:6]
    )


def auto_code(plan_id: str, scope: str, name: str) -> str:
    """为未指定/auto 编码生成稳定、可读、唯一的测试编码。"""
    scope_token = _clean_ascii(str(scope or "item").split(".")[-1], "ITEM")[:12]
    name_token = _clean_ascii(name, "NAME")[:16]
    # 编码按业务作用域和名称稳定生成，确保跨计划同名同作用域可复用。
    digest = hashlib.sha1(
        "{}|{}".format(scope, name).encode("utf-8")
    ).hexdigest()[:6].upper()
    return "QA-{}-{}-{}".format(scope_token, name_token, digest)


def clone_spec(spec: dict, attempt: int) -> dict:
    """按冲突策略生成可控副本规格；不修改原 spec。"""
    data = copy.deepcopy(spec or {})
    if isinstance(data.get("name"), str) and data["name"].strip():
        data["name"] = "{}-副本{}".format(data["name"].strip(), attempt)
    code = data.get("code")
    if isinstance(code, str) and code.strip() and code.strip().lower() != "auto":
        data["code"] = "{}-C{}".format(code.strip(), attempt)
    return data


def parse_cli_value(raw: str):
    """把 --param 的值解析成 JSON 基础类型；解析失败按普通字符串处理。"""
    text = str(raw)
    stripped = text.strip()
    if stripped == "":
        return ""
    try:
        return json.loads(stripped)
    except Exception:
        return text
