#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数据蓝图仓库契约闸门：schema、目录说明、引用、示例、CATALOG 同步。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qa_skill_common.data_blueprint.catalog import validate_catalog  # noqa: E402


def check(root: Path) -> list[str]:
    return validate_catalog(root, check_markdown=True, include_template=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="校验 data-blueprints 目录")
    ap.add_argument("--root", type=Path, default=ROOT / "data-blueprints")
    args = ap.parse_args(argv)
    problems = check(args.root.expanduser().resolve())
    if problems:
        print("✗ 数据蓝图目录校验未通过：")
        for item in problems:
            print("  - " + item)
        return 1
    print("✓ 数据蓝图目录校验通过（schema / 引用 / 示例 / CATALOG）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
