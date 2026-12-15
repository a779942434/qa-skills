# -*- coding: utf-8 -*-
"""数据蓝图核心异常。"""
from __future__ import annotations


class DataBlueprintError(RuntimeError):
    """数据蓝图通用错误。"""


class BlueprintValidationError(DataBlueprintError):
    """蓝图定义或输入不合法。"""

    def __init__(self, errors):
        self.errors = [str(x) for x in (errors or [])]
        super().__init__("; ".join(self.errors) or "蓝图校验失败")


class AdapterError(DataBlueprintError):
    """环境适配器执行失败或能力不满足。"""


class BlockedError(DataBlueprintError):
    """计划被前置条件、冲突或环境能力阻塞。"""


class ReviewRequiredError(BlockedError):
    """需要人工确认后才能执行。"""


class MissingContextError(DataBlueprintError):
    """模板引用了尚未产生的执行上下文。"""
