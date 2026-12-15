# -*- coding: utf-8 -*-
"""环境适配器契约。

适配器只负责“在某个环境里如何查找/创建/校验/清理某类数据”；名称、依赖规划、
审核门禁、幂等与台账由通用引擎统一负责。
"""
from __future__ import annotations

from abc import ABC, abstractmethod


class EnvironmentAdapter(ABC):
    name = "base"

    @abstractmethod
    def capabilities(self) -> set[str]:
        raise NotImplementedError

    @abstractmethod
    def find(self, capability: str, spec: dict, context: dict | None = None) -> list[dict]:
        raise NotImplementedError

    @abstractmethod
    def compare(self, capability: str, record: dict, spec: dict,
                context: dict | None = None) -> list[str]:
        raise NotImplementedError

    @abstractmethod
    def create(self, capability: str, spec: dict, context: dict | None = None) -> dict:
        raise NotImplementedError

    @abstractmethod
    def update(self, capability: str, record: dict, spec: dict,
               context: dict | None = None) -> dict:
        raise NotImplementedError

    @abstractmethod
    def transition(self, capability: str, spec: dict, context: dict | None = None) -> dict:
        raise NotImplementedError

    @abstractmethod
    def verify(self, capability: str, record: dict, spec: dict,
               context: dict | None = None) -> list[str]:
        raise NotImplementedError

    @abstractmethod
    def cleanup(self, capability: str, record: dict, context: dict | None = None) -> dict:
        raise NotImplementedError

    def environment_snapshot(self) -> dict:
        return {"adapter": getattr(self, "name", self.__class__.__name__)}
