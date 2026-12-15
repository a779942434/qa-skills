# -*- coding: utf-8 -*-
"""数据计划、台账与审阅产物的持久化。"""
from __future__ import annotations

import json
import os
import re
import time
from contextlib import contextmanager
from pathlib import Path

from .errors import DataBlueprintError

_PLAN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


def _atomic_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _read_json(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise DataBlueprintError("读取 JSON 失败 {}: {}".format(path, exc)) from exc


class PlanStore:
    """一个 workspace 下的 data-plans 目录。"""

    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser().resolve()

    def plan_dir(self, plan_id: str) -> Path:
        if not _PLAN_ID_RE.match(str(plan_id or "")):
            raise DataBlueprintError("非法计划 ID: {}".format(plan_id))
        return self.root / plan_id

    def plan_path(self, plan_id: str) -> Path:
        return self.plan_dir(plan_id) / "plan.json"

    def ledger_path(self, plan_id: str) -> Path:
        return self.plan_dir(plan_id) / "ledger.json"

    def review_path(self, plan_id: str) -> Path:
        return self.plan_dir(plan_id) / "review.md"

    def verify_path(self, plan_id: str) -> Path:
        return self.plan_dir(plan_id) / "verify.json"

    def cleanup_path(self, plan_id: str) -> Path:
        return self.plan_dir(plan_id) / "cleanup.json"

    def captured_blueprint_path(self, plan_id: str) -> Path:
        return self.plan_dir(plan_id) / "captured-blueprint.yaml"

    def captured_chain_path(self, plan_id: str) -> Path:
        return self.plan_dir(plan_id) / "captured-chain.json"

    def save_plan(self, plan: dict) -> None:
        _atomic_json(self.plan_path(plan["plan_id"]), plan)

    def load_plan(self, plan_id: str) -> dict:
        data = _read_json(self.plan_path(plan_id), None)
        if data is None:
            raise DataBlueprintError("未找到计划: {}".format(plan_id))
        return data

    def save_ledger(self, ledger: dict) -> None:
        _atomic_json(self.ledger_path(ledger["plan_id"]), ledger)

    def load_ledger(self, plan_id: str, default=None) -> dict:
        data = _read_json(self.ledger_path(plan_id), default)
        return data

    def save_review(self, plan_id: str, text: str) -> None:
        path = self.review_path(plan_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def load_review(self, plan_id: str) -> str:
        path = self.review_path(plan_id)
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def save_verify(self, plan_id: str, data: dict) -> None:
        _atomic_json(self.verify_path(plan_id), data)

    def load_verify(self, plan_id: str) -> dict:
        return _read_json(self.verify_path(plan_id), {})

    def save_cleanup(self, plan_id: str, data: dict) -> None:
        _atomic_json(self.cleanup_path(plan_id), data)

    def load_cleanup(self, plan_id: str) -> dict:
        return _read_json(self.cleanup_path(plan_id), {})

    def save_captured_blueprint(self, plan_id: str, text: str) -> Path:
        path = self.captured_blueprint_path(plan_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def save_captured_chain(self, plan_id: str, payload: dict) -> Path:
        path = self.captured_chain_path(plan_id)
        _atomic_json(path, payload)
        return path

    def load_captured_blueprint(self, plan_id: str) -> str:
        path = self.captured_blueprint_path(plan_id)
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def load_captured_chain(self, plan_id: str) -> dict:
        return _read_json(self.captured_chain_path(plan_id), {})

    def list_plan_ids(self) -> list[str]:
        if not self.root.exists():
            return []
        return sorted(p.name for p in self.root.iterdir() if p.is_dir() and self.plan_path(p.name).exists())

    @contextmanager
    def lock(self, plan_id: str):
        """同一计划禁止并发 apply/cleanup；只锁计划目录，不影响其他计划。"""
        directory = self.plan_dir(plan_id)
        directory.mkdir(parents=True, exist_ok=True)
        lock_path = directory / ".lock"
        def _acquire():
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.write(fd, str(os.getpid()).encode("ascii"))
            os.close(fd)

        try:
            _acquire()
        except FileExistsError as exc:
            stale = False
            try:
                text = lock_path.read_text(encoding="utf-8").strip()
                pid = int(text)
                try:
                    os.kill(pid, 0)
                except OSError:
                    stale = True
                if time.time() - lock_path.stat().st_mtime > 6 * 3600:
                    stale = True
            except Exception:
                stale = True
            if not stale:
                raise DataBlueprintError("计划 {} 正在被其他进程执行（存在 .lock）".format(plan_id)) from exc
            try:
                lock_path.unlink()
            except FileNotFoundError:
                pass
            try:
                _acquire()
            except FileExistsError as exc2:
                raise DataBlueprintError("计划 {} 正在被其他进程执行（存在 .lock）".format(plan_id)) from exc2
        try:
            yield
        finally:
            try:
                lock_path.unlink()
            except FileNotFoundError:
                pass
