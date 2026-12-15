# -*- coding: utf-8 -*-
"""适配器加载：按环境 profile 选择可插拔实现。"""
from __future__ import annotations

import importlib
import importlib.util
from dataclasses import dataclass
from pathlib import Path

import yaml

from ..errors import AdapterError, DataBlueprintError


@dataclass
class LoadedAdapter:
    adapter: object
    profile: dict
    profile_path: Path
    environment: dict


def default_profiles_dir(workspace: str | Path) -> Path:
    return Path(workspace).expanduser().resolve() / "data-profiles"


def resolve_profile_path(profile: str | Path, workspace: str | Path) -> Path:
    raw = Path(str(profile)).expanduser()
    if raw.is_file():
        return raw.resolve()
    workspace = Path(workspace).expanduser().resolve()
    candidates = [
        workspace / "data-profiles" / str(profile) / "profile.yaml",
        workspace / "data-profiles" / (str(profile) + ".yaml"),
        Path.cwd() / str(profile),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise DataBlueprintError(
        "未找到环境 profile: {}；请传文件路径或放到 <QA_WORKSPACE>/data-profiles/<name>/profile.yaml".format(profile)
    )


def load_profile(profile_path: str | Path) -> dict:
    path = Path(profile_path).expanduser().resolve()
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise DataBlueprintError("读取 profile 失败 {}: {}".format(path, exc)) from exc
    if not isinstance(data, dict):
        raise DataBlueprintError("profile 顶层应为对象: {}".format(path))
    if not isinstance(data.get("adapter"), str) or not data["adapter"].strip():
        raise DataBlueprintError("profile 缺少 adapter（module:Class 或 file.py:Class）")
    return data


def _load_class(ref: str, profile_path: Path):
    if ":" not in ref:
        raise DataBlueprintError("adapter 应写为 module:Class 或 file.py:Class")
    target, class_name = ref.rsplit(":", 1)
    target = target.strip()
    if target.endswith(".py") or "/" in target or "\\" in target:
        path = Path(target).expanduser()
        if not path.is_absolute():
            path = (profile_path.parent / path).resolve()
        if not path.exists():
            raise DataBlueprintError("adapter 文件不存在: {}".format(path))
        spec = importlib.util.spec_from_file_location("qa_data_adapter_" + path.stem, str(path))
        if not spec or not spec.loader:
            raise DataBlueprintError("无法加载 adapter 文件: {}".format(path))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    else:
        try:
            module = importlib.import_module(target)
        except Exception as exc:
            raise DataBlueprintError("导入 adapter 模块失败 {}: {}".format(target, exc)) from exc
    cls = getattr(module, class_name, None)
    if cls is None:
        raise DataBlueprintError("adapter 模块 {} 中未找到 {}".format(target, class_name))
    return cls


def load_adapter(profile_path: str | Path, workspace: str | Path) -> LoadedAdapter:
    path = Path(profile_path).expanduser().resolve()
    profile = load_profile(path)
    cls = _load_class(profile["adapter"], path)
    try:
        adapter = cls(config=profile.get("config") or {}, workspace=str(Path(workspace).expanduser().resolve()))
    except TypeError:
        adapter = cls(profile.get("config") or {})
    except Exception as exc:
        raise AdapterError("初始化 adapter 失败: {}: {}".format(type(exc).__name__, exc)) from exc
    env = dict(profile.get("environment") or {})
    env.setdefault("profile_id", str(profile.get("id") or path.stem))
    env.setdefault("adapter", str(profile.get("adapter")))
    return LoadedAdapter(adapter=adapter, profile=profile, profile_path=path, environment=env)
