#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""技能文档结构闸门：防止瘦身把「红线」等硬约束删掉或稀释。

为什么不用关键词匹配：把 7 条红线合并成 1 条超长句，关键词照样命中。
所以这里断言的是 **条数** + **每条必含动作动词**（禁止/必须/不得/只用/…）。
这是低成本方案：能防「删条」，防不住「合并稀释」——后者需要逐条语义锚，
本轮不做（见计划 Assumptions）。

用法:
    python3 tools/check_skill_docs.py            # 通过打印 OK
    python3 tools/check_skill_docs.py -v         # 显示逐条明细
"""
import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB_SKILL = ROOT / "web-blackbox-testing/SKILL.md"
ADVERSARIAL_SKILL = ROOT / "web-adversarial-testing/SKILL.md"
WORKFLOW_REF = ROOT / "web-blackbox-testing/references/workflow.md"
GENERATE_SKILL = ROOT / "generate-manufacturing-test-cases/SKILL.md"
GENERATE_MODEL = ROOT / "generate-manufacturing-test-cases/references/model.md"
GENERATE_VALIDATOR = ROOT / "generate-manufacturing-test-cases/scripts/validate_cases.py"
DOMAIN_PACKS = ROOT / "generate-manufacturing-test-cases/references/domain-packs"
QA_COMMON = ROOT / "qa_skill_common"
README = QA_COMMON / "README.md"
# 包初始化文件没有独立职责，不进模块表
MODULE_INDEX_EXCLUDE = ("__init__.py",)

# 红线最少条数（A 段）。必须等于当前实际条数：留余量会让「新增的红线被删掉」
# 恰好逃过闸门（8 条时下限设 7，删掉第 8 条仍然通过——实测过）。
RED_LINE_MIN = 9
# 必须逐条存在的关键红线（计数挡不住"删掉某一条"，这里按语义锚点兜住）
RED_LINE_MUST_HAVE = ("输出限长", "判定信号", "多信号", "不脑补", "标准用户操作")
# 每条红线必须含约束性表述（禁止/必须/…），否则视为空话被稀释
ACTION_VERBS = ("禁止", "必须", "不得", "不许", "不要", "只用", "只做",
                "只操作", "仅", "一律", "统一", "不泄露", "不碰", "不写入",
                "不编造", "不执行", "不下载", "不脑补", "不写")

# 除红线外必须留存的结构锚点
REQUIRED_MARKERS = (
    ("停顿边界", "C 段停顿边界（何时该停下来问用户）"),
    ("结束闸门", "结束闸门（数据清理与留档纪律）"),
    ("必守", "必守清单标题"),
    ("标准运行包", "标准/深度运行包默认路径"),
    ("defects.json", "结构化缺陷主账"),
)


def _sections(text):
    """按 markdown 标题切段，返回 [(标题, 正文)]。"""
    out, cur_title, buf = [], None, []
    for line in text.splitlines():
        m = re.match(r"^(#{1,6})\s+(.*)$", line)
        if m:
            if cur_title is not None:
                out.append((cur_title, "\n".join(buf)))
            cur_title, buf = m.group(2).strip(), []
        else:
            buf.append(line)
    if cur_title is not None:
        out.append((cur_title, "\n".join(buf)))
    return out


def check_red_lines(text):
    """返回 (条数, 不合格条目列表)。"""
    items = []
    for title, body in _sections(text):
        if "红线" in title:
            for line in body.splitlines():
                m = re.match(r"^\s*(\d+)[.、)]\s*(.+)$", line)
                if m:
                    items.append(m.group(2).strip())
    bad = [it for it in items if not any(v in it for v in ACTION_VERBS)]
    return items, bad


def check_module_index():
    """双向断言 README 模块表与 qa_skill_common 顶层模块一致（G4）。

    单向只堵一半：漏登记新模块会漂移，登记了不存在的模块同样是漂移。
    这条断言的存在理由：模块表曾靠「改文档时 str.replace 命中」维持，
    锚点没命中就静默跳过——实测漏登记了 8 个模块。
    """
    problems = []
    if not README.exists():
        return ["找不到 {}".format(README)]
    text = README.read_text(encoding="utf-8")
    listed = set(re.findall(r"^\|\s*`([\w./-]+\.py)`\s*\|", text, re.M))
    actual = {f.name for f in QA_COMMON.glob("*.py")
              if f.name not in MODULE_INDEX_EXCLUDE}
    for name in sorted(actual - listed):
        problems.append("模块未登记进 README 模块表：{}".format(name))
    for name in sorted(listed - actual):
        problems.append("README 模块表登记了不存在的模块：{}".format(name))
    return problems


def check_adversarial_anchors():
    """对抗性技能必须明确探索性边界，且主技能有入口。"""
    if not ADVERSARIAL_SKILL.exists():
        return ["缺少 web-adversarial-testing/SKILL.md"]
    problems = []
    text = ADVERSARIAL_SKILL.read_text(encoding="utf-8")
    for marker in ("不计入需求覆盖", "只读 Oracle", "implementation_defect",
                   "requirement_risk", "test_artifact"):
        if marker not in text:
            problems.append("对抗性技能缺少锚点: {}".format(marker))
    if "web-adversarial-testing" not in WORKFLOW_REF.read_text(encoding="utf-8"):
        problems.append("web-blackbox-testing 未提供对抗性技能入口")
    return problems



def check_generate_contract():
    """细粒度用例生成技能必须保留通用契约、12 视角和可插拔领域包入口。"""
    problems = []
    required = (
        (GENERATE_SKILL, ("12 视角", "validate_cases.py", "domain-packs", "对抗候选")),
        (GENERATE_MODEL, ("case_schema_version", "trigger_scan", "lens_scan",
                          "adversarial_candidates", "history_impact", "covers_partition_refs")),
    )
    for path, markers in required:
        if not path.exists():
            problems.append("缺少细粒度用例生成文件：{}".format(path.relative_to(ROOT)))
            continue
        text = path.read_text(encoding="utf-8")
        for marker in markers:
            if marker not in text:
                problems.append("{} 缺少通用覆盖锚点：{}".format(path.relative_to(ROOT), marker))
    if not GENERATE_VALIDATOR.exists():
        problems.append("缺少 coverage v2 校验入口：generate-manufacturing-test-cases/scripts/validate_cases.py")
    if not DOMAIN_PACKS.exists():
        problems.append("缺少可插拔领域包目录：generate-manufacturing-test-cases/references/domain-packs")
    return problems


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)

    problems = []
    if not WEB_SKILL.exists():
        print("✗ 找不到 {}".format(WEB_SKILL))
        return 1
    text = WEB_SKILL.read_text(encoding="utf-8")

    items, bad = check_red_lines(text)
    print("红线条数: {}（下限 {}）".format(len(items), RED_LINE_MIN))
    if len(items) < RED_LINE_MIN:
        problems.append("红线只剩 {} 条，少于下限 {}".format(len(items), RED_LINE_MIN))
    if bad:
        problems.append("{} 条红线缺少动作动词（疑似被稀释）".format(len(bad)))
    if args.verbose:
        for i, it in enumerate(items, 1):
            mark = "✓" if it not in bad else "✗"
            print("  {} {}. {}".format(mark, i, it[:70]))

    for marker, label in REQUIRED_MARKERS:
        if marker not in text:
            problems.append("缺少结构锚点：{}（{}）".format(marker, label))

    for kw in RED_LINE_MUST_HAVE:
        if kw not in text:
            problems.append("缺少关键红线关键词：{}".format(kw))

    # 判定信号不得被截断：这条是防误报的红线，必须留在文档里
    if "判定信号" not in text and "多信号" not in text:
        problems.append("缺少「多信号/判定信号」表述（防误报红线被删）")

    idx = check_module_index()
    if idx:
        problems.extend(idx)
    elif args.verbose:
        print("模块索引: ✓ 与 qa_skill_common 一致")

    problems.extend(check_adversarial_anchors())
    problems.extend(check_generate_contract())

    if problems:
        print("\n✗ 文档闸门未通过：")
        for p in problems:
            print("  - {}".format(p))
        return 1
    print("\n✓ 文档闸门通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
