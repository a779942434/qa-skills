#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数据蓝图入口：环境 Profile + Plan → Apply → Verify → Cleanup。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from qa_skill_common.data_blueprint.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
