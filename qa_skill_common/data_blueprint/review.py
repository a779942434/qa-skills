# -*- coding: utf-8 -*-
"""执行计划的人工复核文档渲染。"""
from __future__ import annotations

import json


_DECISION_LABELS = {
    "create": "将新建",
    "reuse": "将复用",
    "clone": "冲突后克隆",
    "update_owned": "将更新本轮创建数据",
    "runtime": "执行时解析/判定",
    "blocked": "已阻塞",
    "skipped": "条件不满足跳过",
}


def _short(value, limit=220):
    text = json.dumps(value, ensure_ascii=False, indent=2)
    return text if len(text) <= limit else text[:limit] + "\n..."


def render_review(plan: dict) -> str:
    lines = [
        "# 数据蓝图执行计划复核单",
        "",
        "- 计划 ID：{}".format(plan.get("plan_id", "")),
        "- 蓝图：{}（v{}）".format(plan.get("blueprint_id", ""), plan.get("blueprint_version", "")),
        "- 造数逻辑：{}（{}）".format(plan.get("logic_label", ""), plan.get("logic", "")),
        "- 蓝图来源：{}".format(plan.get("blueprint_source", "")),
        "- 环境：{}".format((plan.get("env") or {}).get("profile_id") or (plan.get("env") or {}).get("name") or ""),
        "- 状态：{}".format(plan.get("status", "")),
        "- 创建时间：{}".format(plan.get("created_at", "")),
        "- 审核要求：{}".format("需要人工确认（apply 时加 --confirm）" if plan.get("review_required") else "无需额外确认"),
        "- 确认时间：{}".format(plan.get("confirmed_at") or plan.get("reviewed_at") or "未确认"),
        "",
        "## 输入参数",
        "",
        "```json",
        json.dumps(plan.get("inputs") or {}, ensure_ascii=False, indent=2),
        "```",
        "",
        "## 执行链路与预检",
        "",
    ]
    previews = plan.get("previews") or []
    if not previews:
        lines.append("（无步骤）")
    for item in previews:
        path = item.get("path", "")
        typ = item.get("type")
        if typ == "use":
            lines.append("- `{}`: 组合蓝图 `{}`（状态：{}）".format(
                path, item.get("blueprint_id", ""), _DECISION_LABELS.get(item.get("decision"), item.get("decision") or "")
            ))
            if item.get("inputs"):
                lines.append("  - 传入预览：`{}`".format(json.dumps(item["inputs"], ensure_ascii=False)))
            continue
        if typ == "skipped":
            lines.append("- `{}`: 条件不满足，跳过".format(path))
            continue
        decision = item.get("decision") or "runtime"
        op = item.get("operation") or "ensure"
        cap = item.get("capability") or ""
        line = "- `{}`: `{}` [{} / {}]".format(
            path, cap, op, _DECISION_LABELS.get(decision, decision)
        )
        if item.get("review_required"):
            line += " **[需人工复核]**"
        lines.append(line)
        spec = item.get("spec")
        if spec:
            lines.append("  - 参数预览：`{}`".format(json.dumps(spec, ensure_ascii=False, sort_keys=True)))
        if item.get("unresolved"):
            lines.append("  - 含运行时输出表达式，apply 时按前序步骤结果解析。")
        for issue in item.get("issues") or []:
            lines.append("  - 注意：{}".format(issue))
    blocked = plan.get("blocked") or []
    if blocked:
        lines += ["", "## 阻塞项", ""]
        for item in blocked:
            lines.append("- `{}`: {}".format(item.get("path", ""), item.get("reason", "")))
    review_items = plan.get("review_items") or []
    if review_items:
        lines += ["", "## 人工复核事项", ""]
        for item in review_items:
            lines.append("- `{}`: {} {}".format(
                item.get("path", ""), item.get("title", ""),
                ("（名称：{}）".format(item["name"]) if item.get("name") else "")
            ))
    lines += ["", "## 输出变量", ""]
    outputs = plan.get("blueprint_outputs") or {}
    if outputs:
        for key in sorted(outputs):
            lines.append("- `{}`: `{}`".format(key, outputs[key]))
    else:
        lines.append("（无）")
    status = plan.get("status") or ""
    lines += ["", "## 执行要求", ""]
    if status in ("ready", "cleaned", "partially_cleaned"):
        lines.append("当前状态：{}。".format(status))
        if status == "ready":
            lines.append("计划已执行并通过校验；清理前先执行 `qa_data cleanup {} --dry-run`。".format(
                plan.get("plan_id", "")))
        else:
            lines.append("清理状态：{}；请查看 cleanup.json 处理保留或失败项。".format(status))
    else:
        lines.append("确认无误后执行：`qa_data apply {} --confirm`".format(plan.get("plan_id", "")))
        lines.append("清理前先执行：`qa_data cleanup {} --dry-run`".format(plan.get("plan_id", "")))
    if plan.get("capture_pending"):
        lines += [
            "", "## 造数逻辑留存（待用户确认）", "",
            plan.get("capture_prompt") or "是否保留本次蓝图和执行链？是否需要修改？",
            "确认保留：`python scripts/qa_data.py capture {} --confirm`；修改后保留：`python scripts/qa_data.py capture {} --blueprint-file <yaml> --confirm`。".format(
                plan.get("plan_id", ""), plan.get("plan_id", "")),
        ]
    lines.append("")
    return "\n".join(lines)
