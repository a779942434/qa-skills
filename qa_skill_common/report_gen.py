# -*- coding: utf-8 -*-
"""报告 / 缺陷清单骨架生成器（web-blackbox-testing 配套）。

执行脚本在跑完用例后，把结果喂给本工具直接生成 markdown 骨架，
AI 只补充分析与定级，避免手工整理报告消耗 token。
"""
from __future__ import annotations

from datetime import datetime

from .requirement_refs import (
    clean_text,
    format_requirement_references,
    has_requirement_quote,
)

DATE = datetime.now().strftime("%Y-%m-%d")


def gen_report(meta: dict, cases: list, problems: list, uncovered: list,
               evidence: list, conclusions: list | None = None,
               coverage: dict | None = None,
               evidence_index: list | None = None,
               defects: list | None = None,
               requirements: list | None = None) -> str:
    """生成测试报告骨架。

    meta:        {功能, 环境, 范围, 结果}
    cases:       [{"id","需求点"/"requirement_refs","模块","结果","证据"}]，
                 结果 ∈ 通过/失败/阻塞/未执行；需求引用自动解析为需求正文
    problems:    [{"id","标题","级别","备注"}]（P0~P4/待确认/环境观察）
    uncovered:   [str] 未覆盖项
    evidence:    [str] 截图/导出/SQL 路径
    conclusions: [str] 业务结论条目（**结论回流的结构化入参**）

    结论回流纪律：业务结论只以结构化形式给出（`<run-dir>/conclusions.json`
    的 "结论" 字段），由本函数渲染进报告；测试过程中结论变化时**改数据再
    重渲染**（`qa_case.py report --run-dir <dir>`），不手写 markdown 正文——
    避免同一份报告被逐句重写十余次（实测发生过）。
    """
    lines = [
        f"# 测试报告：{meta.get('功能', '')}",
        "",
        "## 结论",
        f"- 测试时间：{meta.get('时间', DATE)}",
        f"- 环境：{meta.get('环境', '')}",
        f"- 范围：{meta.get('范围', '')}",
        f"- 结果：通过 {sum(1 for c in cases if c.get('结果')=='通过')}，"
        f"失败 {sum(1 for c in cases if c.get('结果')=='失败')}，"
        f"阻塞 {sum(1 for c in cases if c.get('结果')=='阻塞')}，"
        f"未覆盖 {sum(1 for c in cases if c.get('结果')=='未覆盖')}，"
        f"环境观察 {sum(1 for c in cases if c.get('结果')=='环境观察')}",
    ]
    jg = meta.get("判定动作") or {}
    if jg:
        # 判定动作统计：total=0 表示本次没走 qa_action 统一入口（可观测的红旗）
        hint = "" if jg.get("total") else "（**未走 qa_action 统一入口，需核查是否用了弱判据**）"
        lines.append("- 判定动作：verdict {} 次 / control {} 次{}".format(
            jg.get("verdict", 0), jg.get("control", 0), hint))
    if conclusions:
        lines += ["", "### 业务结论"]
        lines += ["- {}".format(str(c)) for c in conclusions]
    if coverage:
        lines += [
            "",
            "### 覆盖摘要",
            "- 需求条款：{}（已映射 {}，覆盖率 {:.1%}）".format(
                coverage.get("requirements", 0), coverage.get("requirements_mapped", 0),
                float(coverage.get("requirement_coverage") or 0)),
            "- 用例：{}，P0/P1：{}，已执行：{}".format(
                coverage.get("cases", 0), coverage.get("p0_p1_cases", 0),
                coverage.get("p0_p1_executed", 0)),
            "- 不变量：{}（已映射 {}，覆盖率 {:.1%}）".format(
                coverage.get("invariants", 0), coverage.get("invariants_mapped", 0),
                float(coverage.get("invariant_coverage") or 0)),
        ]
    lines += [
        "",
        "## 用例执行结果",
        "| 用例ID | 需求引用 | 模块 | 结果 | 阻塞类型 | 证据 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for c in cases:
        ref_text = _case_requirement_text(c, requirements)
        lines.append(
            "| {} | {} | {} | {} | {} | {} |".format(
                _table_cell(c.get("id", "")), _table_cell(ref_text),
                _table_cell(c.get("模块", "")), _table_cell(c.get("结果", "")),
                _table_cell(c.get("阻塞类型", "")), _table_cell(c.get("证据", "")),
            )
        )
    if defects:
        lines += ["", "### 缺陷门槛摘要"]
        for d in defects:
            lines.append("- {}：分类={}，置信度={}，复现={}".format(
                d.get("id", ""), d.get("classification", ""),
                d.get("confidence", ""), d.get("reproducibility", "")))
    lines += [
        "",
        "## 问题清单",
    ]
    for p in problems:
        lines.append(f"- {p.get('id','')}：{p.get('标题','')}（{p.get('级别','')}）{p.get('备注','')}")
    lines += [
        "",
        "## 本次未覆盖",
    ]
    lines += [f"- {u}" for u in uncovered]
    lines += [
        "",
        "## 证据",
    ]
    lines += [f"- {e}" for e in evidence]
    if evidence_index:
        lines += ["", "### 证据索引"]
        for item in evidence_index:
            lines.append("- {} [{}] case={} defect={}".format(
                item.get("id", ""), item.get("type", ""),
                item.get("case_id", ""), item.get("defect_id", "")))
    lines.append("")
    return "\n".join(lines)


def _table_cell(value) -> str:
    """Markdown 表格单元格：压成单行并转义竖线。"""
    return clean_text(value).replace("|", "\\|")


def _case_requirement_text(case: dict, requirements: list | None) -> str:
    """把用例的 R-xx 解析成需求正文；无正文时保留已有展示或原始引用。"""
    explicit = clean_text(case.get("requirement_ref_text"))
    if explicit:
        return explicit
    refs = (case.get("requirement_refs") or case.get("需求点")
            or case.get("requirements") or [])
    if refs and has_requirement_quote(refs, requirements):
        return format_requirement_references(refs, requirements)
    existing = clean_text(case.get("需求引用"))
    if existing:
        return existing
    if refs:
        return format_requirement_references(refs, requirements)
    return ""


def _case_ids_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        values = [value]
    elif isinstance(value, (list, tuple, set)):
        values = list(value)
    else:
        values = [value]
    out = []
    for item in values:
        text = clean_text(item)
        if text and text not in out:
            out.append(text)
    return "、".join(out)


def gen_bug(meta: dict, bugs: list, requirements: list | None = None) -> str:
    """生成缺陷清单骨架（契约单一来源：qa_skill_common.bug_report_schema）。

    meta: {功能, 环境, 时间?}
    bugs: [{"编号","标题","严重程度","前置条件","操作步骤","预期结果","实际结果",
            "复现率","证据","需求引用","关联用例","备注"}]；若提供 requirement_refs
            与 requirements，则自动用需求正文填充“需求引用”并独立输出“关联用例”。
    """
    from .bug_report_schema import render as _render_bug

    prepared = []
    for raw in bugs:
        bug = dict(raw or {})
        explicit = clean_text(bug.get("requirement_ref_text"))
        refs = (bug.get("requirement_refs") or bug.get("需求点")
                or bug.get("requirements") or [])
        if explicit:
            bug["需求引用"] = explicit
        elif refs and has_requirement_quote(refs, requirements):
            bug["需求引用"] = format_requirement_references(refs, requirements)
        elif not clean_text(bug.get("需求引用")) and refs:
            bug["需求引用"] = format_requirement_references(refs, requirements)
        if not clean_text(bug.get("关联用例")):
            case_refs = (bug.get("case_ids") or bug.get("case_refs")
                         or bug.get("case_id") or [])
            case_text = _case_ids_text(case_refs)
            if case_text:
                bug["关联用例"] = case_text
        prepared.append(bug)
    return _render_bug(meta, prepared)


if __name__ == "__main__":
    print("report_gen 可用：gen_report(meta, cases, problems, uncovered, evidence) / gen_bug(meta, bugs)")
