# -*- coding: utf-8 -*-
"""dafu 环境适配器：把大富常用的造数链路固化为可复用 capability。

适配器只处理“大富环境里如何查找/创建/校验数据”，名称、依赖、复核、幂等、
台账和清理门禁仍由数据蓝图通用引擎负责。

所有真实环境连接参数放在本机 ``<QA_WORKSPACE>/data-profiles``，不提交仓库。
离线测试可注入实现了 ``request(method, path, payload)`` 的 transport。
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import ssl
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from ..errors import AdapterError
from ..naming import auto_code
from .base import EnvironmentAdapter

TZ = timezone(timedelta(hours=8))
DAY_MS = 86400000

CAPABILITIES = {
    "product.ensure",
    "procedure.ensure",
    "process_route.ensure",
    "process_route.approve",
    "product_bom.ensure",
    "process_bom.ensure",
    "resource_config.ensure",
    "monthly_plan.ensure",
    "monthly_plan.adjust",
    "resource_pre_schedule.run",
}


def _text(value) -> str:
    return "" if value is None else str(value).strip()


def _flag(value, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "y", "是", "启用", "开启"):
        return True
    if text in ("0", "false", "no", "n", "否", "停用", "关闭", ""):
        return False
    return default


def _number(value, default=None, field="数值"):
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise AdapterError("{}必须为数字".format(field))
    try:
        num = float(value)
    except Exception as exc:
        raise AdapterError("{}必须为数字: {!r}".format(field, value)) from exc
    return int(num) if num.is_integer() else num


def _to_ms(value):
    """把毫秒/秒时间戳或 ISO/本地时间字符串统一成大富接口使用的毫秒字符串。"""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        num = int(value)
        if abs(num) < 100000000000:
            num *= 1000
        return str(num)
    else:
        text = str(value).strip()
        if re.fullmatch(r"-?\d+(?:\.\d+)?", text):
            num = int(float(text))
            if abs(num) < 100000000000:
                num *= 1000
            return str(num)
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except Exception as exc:
            raise AdapterError("时间格式无法识别: {!r}（支持毫秒时间戳或 YYYY-MM-DD HH:MM:SS）".format(value)) from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return str(int(dt.timestamp() * 1000))


def _produce_type(value) -> int:
    if value is None or value == "":
        return 0
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    text = str(value).strip().lower()
    if text in ("0", "自制", "自产"):
        return 0
    if text in ("1", "外协", "委外", "outsource"):
        return 1
    raise AdapterError("生产类型只支持 0/自制 或 1/外协: {!r}".format(value))


def _same_device_of(detail: dict) -> bool:
    ext = (detail or {}).get("extension") or {}
    return _text(ext.get("extension01")).upper() == "Y"


def _same_sort_num_of(detail: dict):
    value = (detail or {}).get("sameSortNum")
    if value in (None, ""):
        return None
    try:
        return int(value)
    except Exception:
        return value


def _locations_of(detail: dict) -> list[str]:
    values = (detail or {}).get("locationIdList")
    if isinstance(values, list):
        return sorted(str(x) for x in values if _text(x))
    raw = _text((detail or {}).get("locationIds") or "")
    if not raw:
        return []
    return sorted(x.strip() for x in raw.split(",") if x.strip())


def _dedupe_auth_suffix(value: str) -> str:
    # 兼容 UI 展示的 “名称(编码)” 文本。
    return re.sub(r"\s*\([^()]*\)\s*$", "", value).strip()


def _id_matches(record: dict, ref: str, fields: tuple[str, ...]) -> bool:
    ref = _text(ref)
    if not ref:
        return False
    for field in fields:
        if _text(record.get(field)) == ref:
            return True
    return False


class DafuHttpTransport:
    """标准库 HTTP transport：用 Playwright storage_state 中的 Cookie 访问大富。"""

    def __init__(self, config: dict, workspace: str | Path | None = None):
        self.config = dict(config or {})
        self.base_url = _text(self.config.get("base_url")).rstrip("/")
        if not self.base_url:
            raise AdapterError("DafuAdapter 缺少 profile.config.base_url")
        self.api_prefix = _text(self.config.get("api_prefix") or "/linkim-pc/admin-console").rstrip("/")
        self.timeout = float(self.config.get("request_timeout_seconds") or 30)
        self.verify_tls = _flag(self.config.get("verify_tls"), True)
        self.workspace = Path(workspace).expanduser().resolve() if workspace else None
        self.cookie = self._load_cookie_header()
        self.headers = {
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "User-Agent": "qa-skills-data-blueprint/1.0",
            "Origin": self.base_url,
            "Referer": self.base_url + "/",
        }
        if self.cookie:
            self.headers["Cookie"] = self.cookie

    def _resolve_path(self, path: str) -> Path:
        candidate = Path(path).expanduser()
        if candidate.is_absolute():
            return candidate
        base = self.workspace or Path.cwd()
        return (base / candidate).resolve()

    def _load_cookie_header(self) -> str:
        explicit = _text(self.config.get("cookie"))
        if explicit:
            return explicit
        raw_state = self.config.get("storage_state")
        if not raw_state:
            return ""
        state_path = self._resolve_path(str(raw_state))
        if not state_path.exists():
            raise AdapterError("大富 storage_state 不存在: {}".format(state_path))
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise AdapterError("读取大富 storage_state 失败: {}".format(exc)) from exc
        host = urlsplit(self.base_url).hostname or ""
        values = []
        for cookie in state.get("cookies") or []:
            domain = _text(cookie.get("domain")).lstrip(".")
            name = _text(cookie.get("name"))
            if not name:
                continue
            if domain and host and (host == domain or host.endswith("." + domain)):
                values.append("{}={}".format(name, cookie.get("value", "")))
        return "; ".join(values)

    def request(self, method: str, path: str, payload=None) -> dict:
        if _text(path).startswith("http://") or _text(path).startswith("https://"):
            url = _text(path)
        elif _text(path).startswith("/linkim-pc"):
            url = self.base_url + _text(path)
        else:
            url = self.base_url + self.api_prefix + _text(path)
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, method=method.upper(), headers=dict(self.headers))
        context = None
        if url.lower().startswith("https") and not self.verify_tls:
            context = ssl._create_unverified_context()
        try:
            kwargs = {"timeout": self.timeout}
            if context is not None:
                kwargs["context"] = context
            with urllib.request.urlopen(req, **kwargs) as resp:
                status = getattr(resp, "status", 200)
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            detail = raw.decode("utf-8", errors="replace")[:500]
            try:
                parsed = json.loads(raw.decode("utf-8"))
                detail = parsed.get("message") or parsed.get("msg") or detail
            except Exception:
                pass
            if exc.code in (401, 403):
                raise AdapterError(
                    "大富会话无效或已过期（HTTP {}）：请更新 profile.config.storage_state。{}".format(exc.code, detail)
                ) from exc
            raise AdapterError("Dafu API HTTP {} {} {}: {}".format(exc.code, method.upper(), path, detail)) from exc
        except urllib.error.URLError as exc:
            raise AdapterError("Dafu 请求失败 {} {}: {}".format(method.upper(), path, exc.reason)) from exc
        except OSError as exc:
            raise AdapterError("Dafu 请求失败 {} {}: {}".format(method.upper(), path, exc)) from exc
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise AdapterError("Dafu 返回非 JSON（HTTP {} {}）: {}".format(status, path, raw[:300])) from exc
        if not isinstance(body, dict):
            raise AdapterError("Dafu 返回结构异常（{}）: {}".format(path, type(body).__name__))
        code = body.get("code")
        if code is not None and str(code) != "0":
            message = body.get("message") or body.get("msg") or body.get("errorId") or "未知业务错误"
            raise AdapterError("Dafu API {} {} 失败: {}（code={}）".format(method.upper(), path, message, code))
        return body


class DafuAdapter(EnvironmentAdapter):
    name = "dafu"

    def __init__(self, config: dict | None = None, workspace: str | None = None, transport=None):
        self.config = dict(config or {})
        self.defaults = dict(self.config.get("defaults") or {})
        self.workspace = Path(workspace).expanduser().resolve() if workspace else None
        self.transport = transport if transport is not None else DafuHttpTransport(self.config, self.workspace)
        self._cache: dict = {}
        self._owners = self._load_owners()

    # ---------------- ownership / helpers ----------------
    def _state_path(self) -> Path:
        configured = _text(self.config.get("state_file"))
        if configured:
            path = Path(configured).expanduser()
            if not path.is_absolute():
                path = (self.workspace or Path.cwd()) / path
            return path
        if self.workspace:
            return self.workspace / "data-plans" / "dafu-adapter-ownership.json"
        return Path.home() / ".codex" / "qa-workspace" / "data-plans" / "dafu-adapter-ownership.json"

    def _load_owners(self) -> dict:
        path = self._state_path()
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise AdapterError("读取大富适配器归属台账失败 {}: {}".format(path, exc)) from exc
        owners = data.get("owners") if isinstance(data, dict) else {}
        return dict(owners) if isinstance(owners, dict) else {}

    def _save_owners(self) -> None:
        path = self._state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps({"version": 1, "owners": self._owners}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)

    def _mark_owned(self, kind: str, object_id, ctx: dict | None) -> None:
        plan_id = _text((ctx or {}).get("plan_id"))
        object_id = _text(object_id)
        if not plan_id or not object_id:
            return
        key = "{}:{}".format(kind, object_id)
        if key not in self._owners:
            self._owners[key] = plan_id
            self._save_owners()

    def _attach_owner(self, record: dict, kind: str, object_id) -> dict:
        key = "{}:{}".format(kind, _text(object_id))
        owner = self._owners.get(key)
        if owner:
            record["owner_plan_id"] = owner
        return record

    def _api(self, method: str, path: str, payload=None) -> dict:
        return self.transport.request(method, path, payload)

    def _data(self, method: str, path: str, payload=None):
        return self._api(method, path, payload).get("data")

    def _page(self, path: str, payload: dict | None = None, page_size: int | None = None) -> list[dict]:
        base = dict(payload or {})
        size = int(page_size or base.get("size") or self.config.get("page_size") or 1000)
        page = int(base.get("page") or 1)
        records: list[dict] = []
        while True:
            body = dict(base)
            body["page"] = page
            body["size"] = size
            data = self._data("POST", path, body)
            if isinstance(data, list):
                records.extend(x for x in data if isinstance(x, dict))
                break
            if not isinstance(data, dict):
                break
            rows = data.get("records")
            if rows is None:
                rows = data.get("list") or data.get("content") or []
            records.extend(x for x in rows if isinstance(x, dict))
            total = data.get("total")
            if total is None:
                total = data.get("totalElements")
            pages = data.get("pages")
            if pages is None:
                pages = data.get("totalPages")
            try:
                total = int(total) if total is not None else 0
            except Exception:
                total = 0
            try:
                pages = int(pages) if pages is not None else 0
            except Exception:
                pages = 0
            if not rows:
                break
            if total and len(records) >= total:
                break
            if pages and page >= pages:
                break
            if not total and not pages and len(rows) < size:
                break
            page += 1
            if page > int(self.config.get("max_pages") or 20):
                break
        return records

    def _list(self, path: str, payload: dict | None = None) -> list[dict]:
        data = self._data("POST", path, dict(payload or {}))
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict)]
        if isinstance(data, dict):
            rows = data.get("records") or data.get("list") or []
            return [x for x in rows if isinstance(x, dict)]
        return []

    def _cache_list(self, key: str, path: str, payload: dict | None = None, *, force: bool = False) -> list[dict]:
        if force or key not in self._cache:
            self._cache[key] = self._list(path, payload)
        return copy.deepcopy(self._cache[key])

    def _pick(self, rows: list[dict], ref, fields: tuple[str, ...], label: str, *, required: bool = True):
        def values(row: dict) -> set[str]:
            vals = {_text(row.get(f)) for f in fields if _text(row.get(f))}
            for name_key, code_key in (
                ("productName", "productCode"), ("name", "code"),
                ("deviceName", "deviceUniqueCode"), ("locationName", "locationCode"),
                ("stationName", "stationCode"), ("productSeriesName", "productSeriesCode"),
                ("unitName", "unitCode"),
            ):
                name = _text(row.get(name_key))
                code = _text(row.get(code_key))
                if name and code:
                    vals.add("{}({})".format(name, code))
                    vals.add("{}（{}）".format(name, code))
            return vals

        matches: list[dict] = []
        if isinstance(ref, dict):
            wanted = {}
            for key in ("id", "code", "name"):
                value = _text(ref.get(key))
                if value and not (key == "code" and value.lower() == "auto"):
                    wanted[key] = value
            if not wanted and _text(ref.get("value")):
                wanted["value"] = _text(ref.get("value"))
            for row in rows or []:
                vals = values(row)
                if wanted and all(v in vals for v in wanted.values()):
                    matches.append(row)
        else:
            text = _text(ref)
            if text:
                for row in rows or []:
                    vals = values(row)
                    if text in vals or text in {_dedupe_auth_suffix(v) for v in vals}:
                        matches.append(row)
                if not matches:
                    for row in rows or []:
                        candidates = []
                        for name_key, code_key in (
                            ("name", "code"), ("productName", "productCode"),
                            ("productSeriesName", "productSeriesCode"), ("unitName", "unitCode"),
                            ("locationName", "locationCode"), ("stationName", "stationCode"),
                            ("deviceName", "deviceUniqueCode"),
                        ):
                            name = _text(row.get(name_key))
                            code = _text(row.get(code_key))
                            if name and code:
                                candidates.extend(["{}({})".format(name, code), "{}（{}）".format(name, code)])
                        if text in candidates:
                            matches.append(row)
        uniq = []
        seen = set()
        for row in matches:
            key = _text(row.get("id")) or id(row)
            if key not in seen:
                seen.add(key)
                uniq.append(row)
        if len(uniq) > 1:
            raise AdapterError("{}引用匹配到多条记录: {!r} -> {}".format(label, ref, [_text(x.get("id")) for x in uniq[:5]]))
        if not uniq:
            if required:
                raise AdapterError("{}不存在: {!r}".format(label, ref))
            return None
        return uniq[0]

    # ---------------- reference resolvers ----------------
    def _resolve_product(self, ref, *, required: bool = True):
        rows: list[dict] = []

        def add_id(value):
            if _text(value):
                rows.extend(self._page("/main-data/product-definition/page", {
                    "id": _text(value), "productSeriesIds": [],
                }, page_size=20))

        def add_code(code):
            if _text(code) and _text(code).lower() != "auto":
                rows.extend(self._page("/main-data/product-definition/page", {
                    "productCode": _text(code), "productSeriesIds": [],
                }, page_size=20))

        def add_name(name):
            name = _text(name)
            if not name:
                return
            # 兼容 “产品名称(产品编码)” 展示名：先拆出编码做精确查询。
            match = re.match(r"^(.*?)[（(]([^（）()]+)[）)]\s*$", name)
            candidates = [name]
            if match:
                base, inner = match.group(1).strip(), match.group(2).strip()
                if base:
                    candidates.append(base)
                if inner:
                    add_code(inner)
            seen_names = set()
            for candidate in candidates:
                if not candidate or candidate in seen_names:
                    continue
                seen_names.add(candidate)
                rows.extend(self._page("/main-data/product-definition/page", {
                    "productName": candidate, "productSeriesIds": [],
                }, page_size=20))

        def looks_like_id(value):
            return bool(re.fullmatch(r"\d{16,}", _text(value)))

        if isinstance(ref, dict):
            if _text(ref.get("id")) and looks_like_id(ref.get("id")):
                add_id(ref.get("id"))
            if _text(ref.get("code")) and not rows:
                add_code(ref.get("code"))
            if _text(ref.get("name")) and not rows:
                add_name(ref.get("name"))
            if not rows and _text(ref.get("id")):
                add_code(ref.get("id"))
                if not rows:
                    add_name(ref.get("id"))
        else:
            text = _text(ref)
            if text:
                # 先按产品编码精确查；长数字 ID 再走 id 过滤；最后才按产品名查。
                add_code(text)
                if not rows and looks_like_id(text):
                    add_id(text)
                if not rows:
                    add_name(text)
        return self._pick(rows, ref, ("id", "productCode", "productName", "productDisplay", "name"), "产品", required=required)

    def _resolve_procedure(self, ref, *, required: bool = True):
        rows: list[dict] = []

        def add_id(value):
            value = _text(value)
            if value.isdigit():
                rows.extend(self._page("/main-data/procedure-definition/page", {"id": value}, page_size=20))

        def add(name=None, code=None):
            if _text(name):
                rows.extend(self._page("/main-data/procedure-definition/page", {"name": _text(name)}, page_size=200))
            if _text(code) and not rows:
                rows.extend(self._page("/main-data/procedure-definition/page", {"code": _text(code)}, page_size=200))

        if isinstance(ref, dict):
            if _text(ref.get("id")):
                add_id(ref.get("id"))
            if _text(ref.get("name")) and not rows:
                add(name=ref.get("name"))
            if _text(ref.get("code")) and not rows:
                add(code=ref.get("code"))
            if not rows and _text(ref.get("id")) and not _text(ref.get("id")).isdigit():
                add(name=ref.get("id"))
                if not rows:
                    add(code=ref.get("id"))
        else:
            text = _text(ref)
            if text:
                add(name=text)
                if not rows:
                    add(code=text)
                if not rows and text.isdigit():
                    add_id(text)
        return self._pick(rows, ref, ("id", "code", "name"), "工序", required=required)

    def _resolve_device(self, ref, *, required: bool = True):
        rows: list[dict] = []
        if isinstance(ref, dict):
            if _text(ref.get("id")):
                rid = _text(ref.get("id"))
                if rid.isdigit():
                    rows.extend(self._page("/main-data/device-definition/page", {"ids": [rid]}, page_size=20))
            if _text(ref.get("code")):
                rows.extend(self._page("/main-data/device-definition/page", {"deviceUniqueCode": _text(ref["code"])}, page_size=50))
            if _text(ref.get("name")):
                rows.extend(self._page("/main-data/device-definition/page", {"deviceName": _text(ref["name"])}, page_size=50))
        else:
            text = _text(ref)
            if text:
                rows.extend(self._page("/main-data/device-definition/page", {"deviceUniqueCode": text}, page_size=50))
                if not rows:
                    rows.extend(self._page("/main-data/device-definition/page", {"deviceName": text}, page_size=50))
                if not rows and text.isdigit() and len(text) >= 10:
                    rows.extend(self._page("/main-data/device-definition/page", {"ids": [text]}, page_size=20))
        fields = ("id", "deviceUniqueCode", "deviceName", "worksiteCode")
        return self._pick(rows, ref, fields, "设备", required=required)

    def _resolve_device_type(self, ref, *, required: bool = True):
        rows = self._cache_list("device_types", "/main-data/device-type-definition/list", {})
        fields = ("id", "code", "name")
        if not _text(ref if not isinstance(ref, dict) else ref.get("id") or ref.get("code") or ref.get("name")):
            if required:
                raise AdapterError("缺少设备分类引用")
            return None
        return self._pick(rows, ref, fields, "设备分类", required=required)

    def _resolve_location(self, ref, *, required: bool = True):
        rows = self._cache_list("locations", "/main-data/location-definition/list-all", {})
        fields = ("id", "locationCode", "locationName")
        if not _text(ref if not isinstance(ref, dict) else ref.get("id") or ref.get("code") or ref.get("name")):
            if required:
                raise AdapterError("缺少地点组织引用")
            return None
        return self._pick(rows, ref, fields, "地点组织", required=required)

    def _resolve_station(self, ref, *, required: bool = True):
        rows = self._cache_list("stations", "/main-data/station-definition/get-option", {"page": 1, "size": 2000})
        fields = ("id", "stationCode", "stationName")
        if not _text(ref if not isinstance(ref, dict) else ref.get("id") or ref.get("code") or ref.get("name")):
            if required:
                raise AdapterError("缺少站点引用")
            return None
        return self._pick(rows, ref, fields, "站点", required=required)

    def _resolve_series(self, ref, *, required: bool = True):
        rows = self._cache_list("series", "/main-data/product-series-definition/list", {})
        fields = ("id", "productSeriesCode", "productSeriesName")
        if not _text(ref if not isinstance(ref, dict) else ref.get("id") or ref.get("code") or ref.get("name")):
            return None if not required else self._pick(rows, ref, fields, "产品系列", required=True)
        return self._pick(rows, ref, fields, "产品系列", required=required)

    def _resolve_unit(self, ref, *, required: bool = True):
        rows = self._cache_list("units", "/main-data/unit-of-measure-definition/list", {})
        fields = ("id", "unitCode", "unitName")
        if not _text(ref if not isinstance(ref, dict) else ref.get("id") or ref.get("code") or ref.get("name")):
            return None if not required else self._pick(rows, ref, fields, "计量单位", required=True)
        return self._pick(rows, ref, fields, "计量单位", required=required)

    def _first_enabled_unit(self):
        rows = [x for x in self._cache_list("units", "/main-data/unit-of-measure-definition/list", {}) if int(x.get("enableInd") or 0) == 1]
        if not rows:
            raise AdapterError("创建产品需要在 profile.config.defaults.unit 指定计量单位，当前环境没有启用的计量单位")
        return rows[0]

    # ---------------- normalized records ----------------
    def _product_public(self, raw: dict) -> dict:
        return {
            "id": _text(raw.get("id")),
            "name": raw.get("productName") or raw.get("name") or "",
            "code": raw.get("productCode") or raw.get("code") or "",
            "series_id": _text(raw.get("productSeriesId")),
            "series_name": raw.get("productSeriesName") or "",
            "unit_id": _text(raw.get("unitId")),
            "unit_name": raw.get("unitName") or "",
            "enabled": int(raw.get("enableInd") or 0) == 1,
            "chart_code": raw.get("chartCode") or "",
            "product_standard": raw.get("productStandard") or "",
            "extension": copy.deepcopy(raw.get("extension") or {}),
        }

    def _procedure_public(self, raw: dict) -> dict:
        return {
            "id": _text(raw.get("id")),
            "name": raw.get("name") or raw.get("procedureName") or "",
            "code": raw.get("code") or raw.get("procedureCode") or "",
            "enabled": int(raw.get("enableInd") or 0) == 1,
        }

    # ---------------- product.ensure ----------------
    def _product_conflicts(self, record: dict, spec: dict) -> list[str]:
        issues = []
        name = _text(spec.get("name"))
        actual_name = _text(record.get("name"))
        code = _text(record.get("code"))
        name_ok = (not name) or actual_name == name or name in (
            "{}({})".format(actual_name, code), "{}（{}）".format(actual_name, code),
        )
        if not name_ok:
            issues.append("产品名称不一致: 期望 {} 实际 {}".format(name, actual_name))
        code = _text(spec.get("code"))
        if code and code.lower() != "auto" and record.get("code") != code:
            issues.append("产品编码不一致: 期望 {} 实际 {}".format(code, record.get("code")))
        series_ref = spec.get("series")
        if _text(series_ref):
            series = self._resolve_series(series_ref, required=False)
            expected = _text(series.get("id")) if series else ""
            if expected and record.get("series_id") != expected:
                issues.append("产品系列不一致: 期望 {} 实际 {}".format(expected, record.get("series_id")))
        unit_ref = spec.get("unit")
        if _text(unit_ref):
            unit = self._resolve_unit(unit_ref, required=False)
            expected = _text(unit.get("id")) if unit else ""
            if expected and record.get("unit_id") != expected:
                issues.append("计量单位不一致: 期望 {} 实际 {}".format(expected, record.get("unit_id")))
        if "enabled" in spec and spec.get("enabled") is not None and bool(record.get("enabled")) != _flag(spec.get("enabled"), True):
            issues.append("产品启用状态不一致")
        for key, label in (("chart_code", "产品图号"), ("product_standard", "产品规格")):
            want = _text(spec.get(key))
            if want and _text(record.get(key)) != want:
                issues.append("{}不一致: 期望 {} 实际 {}".format(label, want, record.get(key)))
        want_ext = spec.get("extension") if isinstance(spec.get("extension"), dict) else {}
        actual_ext = record.get("extension") if isinstance(record.get("extension"), dict) else {}
        for key, value in want_ext.items():
            if actual_ext.get(key) != value:
                issues.append("产品扩展字段 {} 不一致".format(key))
        return issues

    def _find_product(self, spec: dict, ctx: dict) -> list[dict]:
        ref = {"name": spec.get("name")}
        code = _text(spec.get("code"))
        if code and code.lower() != "auto":
            ref["code"] = code
        raw = self._resolve_product(ref, required=False)
        if not raw:
            return []
        record = self._attach_owner(self._product_public(raw), "product", raw.get("id"))
        return [record]

    def _compare_product(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        return self._product_conflicts(record, spec)

    def _create_product(self, spec: dict, ctx: dict) -> dict:
        name = _text(spec.get("name"))
        if not name:
            raise AdapterError("product.ensure 需要 name")
        code = _text(spec.get("code"))
        if not code or code.lower() == "auto":
            code = auto_code(_text(ctx.get("plan_id")) or "dafu", "product", name)
        series_ref = spec.get("series") or self.defaults.get("product_series")
        if not _text(series_ref):
            raise AdapterError("创建产品需要 product.series（或在 profile.config.defaults.product_series 配置默认系列）")
        series = self._resolve_series(series_ref, required=True)
        unit_ref = spec.get("unit") or self.defaults.get("unit")
        unit = self._resolve_unit(unit_ref, required=True) if _text(unit_ref) else self._first_enabled_unit()
        extension = copy.deepcopy(spec.get("extension") if isinstance(spec.get("extension"), dict) else {})
        payload = {
            "enableInd": 1 if _flag(spec.get("enabled"), True) else 0,
            "productSeriesId": _text(series.get("id")),
            "productName": name,
            "productCode": code,
            "unitId": _text(unit.get("id")),
            "backflushInd": int(self.config.get("backflush_ind") or 0),
            "procurementInd": int(self.config.get("procurement_ind") or 0),
            "currencyCode": _text(self.config.get("currency_code") or "CNY"),
        }
        if _text(spec.get("chart_code")):
            payload["chartCode"] = _text(spec.get("chart_code"))
        if _text(spec.get("product_standard")):
            payload["productStandard"] = _text(spec.get("product_standard"))
        if extension:
            payload["extension"] = extension
        data = self._data("POST", "/main-data/product-definition", payload)
        raw = self._resolve_product({"id": _text(data.get("id")) if isinstance(data, dict) else _text(data)}, required=False)
        if not raw:
            raw = self._resolve_product({"code": code, "name": name}, required=False)
        if not raw:
            raise AdapterError("产品创建成功但未能回读: {} / {}".format(name, code))
        self._mark_owned("product", raw.get("id"), ctx)
        return self._product_public(raw)

    def _update_product(self, record: dict, spec: dict, ctx: dict) -> dict:
        raw = self._resolve_product({"id": record.get("id")}, required=True)
        payload = copy.deepcopy(raw)
        if _text(spec.get("name")):
            payload["productName"] = _text(spec.get("name"))
        if _text(spec.get("code")) and _text(spec.get("code")).lower() != "auto":
            payload["productCode"] = _text(spec.get("code"))
        if "enabled" in spec and spec.get("enabled") is not None:
            payload["enableInd"] = 1 if _flag(spec.get("enabled"), True) else 0
        series_ref = spec.get("series") or self.defaults.get("product_series")
        if _text(series_ref):
            payload["productSeriesId"] = _text(self._resolve_series(series_ref, required=True).get("id"))
        unit_ref = spec.get("unit") or self.defaults.get("unit")
        if _text(unit_ref):
            payload["unitId"] = _text(self._resolve_unit(unit_ref, required=True).get("id"))
        if _text(spec.get("chart_code")):
            payload["chartCode"] = _text(spec.get("chart_code"))
        if _text(spec.get("product_standard")):
            payload["productStandard"] = _text(spec.get("product_standard"))
        if isinstance(spec.get("extension"), dict) and spec.get("extension"):
            ext = dict(payload.get("extension") or {})
            ext.update(spec["extension"])
            payload["extension"] = ext
        self._data("PUT", "/main-data/product-definition", payload)
        raw = self._resolve_product({"id": record.get("id")}, required=True)
        return self._product_public(raw)

    def _verify_product(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        raw = self._resolve_product({"id": record.get("id")}, required=False)
        if not raw:
            return ["产品不存在: {}".format(record.get("id"))]
        return self._product_conflicts(self._product_public(raw), spec)

    # ---------------- procedure.ensure ----------------
    def _procedure_conflicts(self, record: dict, spec: dict) -> list[str]:
        issues = []
        if _text(spec.get("name")) and record.get("name") != _text(spec.get("name")):
            issues.append("工序名称不一致")
        code = _text(spec.get("code"))
        if code and code.lower() != "auto" and record.get("code") != code:
            issues.append("工序编码不一致: 期望 {} 实际 {}".format(code, record.get("code")))
        if "enabled" in spec and spec.get("enabled") is not None and bool(record.get("enabled")) != _flag(spec.get("enabled"), True):
            issues.append("工序启用状态不一致")
        return issues

    def _find_procedure(self, spec: dict, ctx: dict) -> list[dict]:
        raw = self._resolve_procedure({"name": spec.get("name"), "code": spec.get("code")}, required=False)
        if not raw:
            return []
        record = self._attach_owner(self._procedure_public(raw), "procedure", raw.get("id"))
        return [record]

    def _generate_procedure_code(self, prefix: str, name: str) -> str:
        digits = int(self.config.get("procedure_code_digits") or 7)
        prefix = _text(prefix)
        if not prefix:
            return ""
        for salt in range(100):
            digest = hashlib.sha1("{}-{}".format(name, salt).encode("utf-8")).hexdigest()
            number = int(digest, 16) % (10 ** digits)
            candidate = prefix + str(number).zfill(digits)
            existing = self._resolve_procedure({"code": candidate}, required=False)
            if not existing or _text(existing.get("name")) == name:
                return candidate
        raise AdapterError("无法生成唯一的大富工序编码，请显式提供 procedure.code")

    def _create_procedure(self, spec: dict, ctx: dict) -> dict:
        name = _text(spec.get("name"))
        if not name:
            raise AdapterError("procedure.ensure 需要 name")
        code = _text(spec.get("code"))
        if code.lower() == "auto":
            code = ""
        if not code:
            prefix = _text(self.config.get("procedure_code_prefix") or self.defaults.get("procedure_code_prefix"))
            if not prefix:
                raise AdapterError(
                    "大富标准工序编码受环境编码规则限制：请显式提供 procedure.code，"
                    "或在 profile.config.defaults.procedure_code_prefix 配置本环境合法前缀（例如 TEST-GX-）"
                )
            code = self._generate_procedure_code(prefix, name)
        payload = {
            "name": name,
            "enableInd": 1 if _flag(spec.get("enabled"), True) else 0,
            "reworkInd": int(spec.get("rework_ind") or 0),
            "extension": copy.deepcopy(spec.get("extension") if isinstance(spec.get("extension"), dict) else {}),
        }
        if code:
            payload["code"] = code
        data = self._data("POST", "/main-data/procedure-definition", payload)
        raw = self._resolve_procedure({"id": _text(data.get("id")) if isinstance(data, dict) else _text(data)}, required=False)
        if not raw:
            raw = self._resolve_procedure({"name": name, "code": code}, required=False)
        if not raw:
            raise AdapterError("工序创建成功但未能回读: {}".format(name))
        self._mark_owned("procedure", raw.get("id"), ctx)
        return self._procedure_public(raw)

    def _update_procedure(self, record: dict, spec: dict, ctx: dict) -> dict:
        rows = self._page("/main-data/procedure-definition/page", {"id": _text(record.get("id"))}, page_size=10)
        raw = self._pick(rows, {"id": record.get("id")}, ("id",), "工序", required=True)
        payload = copy.deepcopy(raw)
        if _text(spec.get("name")):
            payload["name"] = _text(spec.get("name"))
        if _text(spec.get("code")) and _text(spec.get("code")).lower() != "auto":
            payload["code"] = _text(spec.get("code"))
        if "enabled" in spec and spec.get("enabled") is not None:
            payload["enableInd"] = 1 if _flag(spec.get("enabled"), True) else 0
        self._data("PUT", "/main-data/procedure-definition", payload)
        raw = self._resolve_procedure({"id": record.get("id")}, required=True)
        return self._procedure_public(raw)

    def _verify_procedure(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        raw = self._resolve_procedure({"id": record.get("id")}, required=False)
        if not raw:
            return ["工序不存在: {}".format(record.get("id"))]
        return self._procedure_conflicts(self._procedure_public(raw), spec)

    # ---------------- process_route.ensure / approve ----------------
    def _route_raw_by_id(self, route_id):
        text = _text(route_id)
        if not text or not text.isdigit():
            return None
        rows = self._page("/main-data/workstation-route-definition/page", {"id": text}, page_size=20)
        for row in rows:
            if _text(row.get("id")) == text and _text(row.get("deleteInd", "0")) == "0":
                return row
        return None

    def _find_route_raw(self, product_id: str, name: str):
        rows = self._page("/main-data/workstation-route-definition/page", {"productId": product_id}, page_size=1000)
        matches = [
            x for x in rows
            if _text(x.get("deleteInd", "0")) == "0"
            and _text(x.get("name")) == name
            and (_text(x.get("productId")) in ("", _text(product_id)))
        ]
        if not matches:
            rows = self._list("/main-data/workstation-route-definition/list-by-product", {
                "productIds": [product_id], "queryChild": True,
            })
            matches = [x for x in rows if _text(x.get("deleteInd", "0")) == "0" and _text(x.get("name")) == name]
        if len(matches) > 1:
            raise AdapterError("产品 {} 下存在多条同名工艺路线: {}".format(product_id, name))
        return matches[0] if matches else None

    def _route_details(self, route_id: str) -> list[dict]:
        rows = self._list("/main-data/workstation-route-definition-detail/list", {"workstationRouteId": route_id})
        rows = [x for x in rows if _text(x.get("deleteInd", "0")) == "0"]
        rows.sort(key=lambda x: int(x.get("sort") or 0))
        return rows

    def _route_record(self, raw: dict) -> dict:
        route_id = _text(raw.get("id"))
        details = self._route_details(route_id)
        public_details = []
        for d in details:
            public_details.append({
                "id": _text(d.get("id")),
                "procedure_id": _text(d.get("procedureId")),
                "procedure_name": d.get("procedureName") or "",
                "procedure_code": d.get("procedureCode") or "",
                "sort": int(d.get("sort") or 0),
                "produce_type": int(d.get("produceType") or 0),
                "location_ids": _locations_of(d),
                "same_sort_num": _same_sort_num_of(d),
                "same_device": _same_device_of(d),
                "report_error_ind": int(d.get("reportErrorInd") or 0),
                "has_report": int(d.get("hasReport") or 0),
                "remark": d.get("remark") or "",
                "enabled": int(d.get("enableInd") or 0) == 1,
            })
        record = {
            "id": route_id,
            "name": raw.get("name") or "",
            "product_id": _text(raw.get("productId")),
            "enabled": int(raw.get("enableInd") or 0) == 1,
            "start_time": _text(raw.get("startTime")),
            "end_time": _text(raw.get("endTime")),
            "audit": int(raw.get("audit") if raw.get("audit") is not None else (raw.get("auditInd") or 0)),
            "details": public_details,
            "procedure_ids": [x["procedure_id"] for x in public_details],
            "procedure_names": [x["procedure_name"] for x in public_details],
        }
        return self._attach_owner(record, "route", route_id)

    def _desired_route_details(self, spec: dict, ctx: dict, *, create_missing: bool):
        items = spec.get("procedures") or []
        if not isinstance(items, list) or not items:
            raise AdapterError("工艺路线至少需要 1 道工序（procedures 不能为空）")
        fallback_locations = spec.get("locations")
        if not fallback_locations and spec.get("location"):
            fallback_locations = [spec.get("location")]
        desired = []
        created_ids = []
        for idx, raw_item in enumerate(items, 1):
            if isinstance(raw_item, str):
                item = {"use_existing": raw_item}
            elif isinstance(raw_item, dict):
                item = copy.deepcopy(raw_item)
            else:
                raise AdapterError("route.procedures[{}] 应为字符串或对象".format(idx))
            proc = None
            create_spec = None
            if item.get("use_existing") is not None or item.get("procedure") is not None or item.get("ref") is not None:
                ref = item.get("use_existing") if item.get("use_existing") is not None else (item.get("procedure") if item.get("procedure") is not None else item.get("ref"))
                proc = self._resolve_procedure(ref, required=True)
            elif item.get("create") is not None:
                create_spec = item.get("create")
                if isinstance(create_spec, str):
                    create_spec = {"name": create_spec}
                elif not isinstance(create_spec, dict):
                    raise AdapterError("route.procedures[{}].create 应为对象或字符串".format(idx))
                proc = self._resolve_procedure({"name": create_spec.get("name"), "code": create_spec.get("code")}, required=False)
                if not proc:
                    if create_missing:
                        created = self._create_procedure(create_spec, ctx)
                        created_ids.append(created.get("id"))
                        proc = self._resolve_procedure({"id": created.get("id")}, required=True)
                    else:
                        proc = None
            else:
                raise AdapterError("route.procedures[{}] 必须提供 use_existing / procedure / ref 或 create".format(idx))
            location_refs = item.get("location_ids")
            if location_refs is None:
                location_refs = item.get("locations")
            if location_refs is None and item.get("location") is not None:
                location_refs = [item.get("location")]
            if location_refs is None:
                location_refs = fallback_locations
            if location_refs is None:
                location_refs = []
            if not isinstance(location_refs, list):
                location_refs = [location_refs]
            location_ids = []
            for loc_ref in location_refs:
                if not _text(loc_ref):
                    continue
                location_ids.append(_text(self._resolve_location(loc_ref, required=True).get("id")))
            same_sort = item.get("same_sort_num")
            if same_sort is not None and same_sort != "":
                same_sort = int(same_sort)
            else:
                same_sort = None
            desired.append({
                "procedure_id": _text(proc.get("id")) if proc else "",
                "procedure_name": (proc.get("name") or (create_spec or {}).get("name") or "") if proc else ((create_spec or {}).get("name") or ""),
                "procedure_code": (proc.get("code") or (create_spec or {}).get("code") or "") if proc else ((create_spec or {}).get("code") or ""),
                "sort": int(item.get("sort") or idx),
                "produce_type": _produce_type(item.get("produce_type", 0)),
                "location_ids": sorted(set(location_ids)),
                "same_sort_num": same_sort,
                "same_device": _flag(item.get("same_device"), False),
                "report_error_ind": int(item.get("report_error_ind", 1)),
                "has_report": int(item.get("has_report", 0)),
                "remark": item.get("remark") or "",
                "enabled": _flag(item.get("enabled"), True),
            })
        return desired, created_ids

    def _route_conflicts(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        issues = []
        if _text(spec.get("enabled")) and bool(record.get("enabled")) != _flag(spec.get("enabled"), True):
            issues.append("工艺路线启用状态不一致")
        for key, label in (("start_time", "路线开始时间"), ("end_time", "路线结束时间")):
            want = _to_ms(spec.get(key))
            if want and _text(record.get(key)) != want:
                issues.append("{}不一致".format(label))
        desired, _ = self._desired_route_details(spec, ctx, create_missing=False)
        actual = list(record.get("details") or [])
        actual_by_proc = {}
        duplicate = set()
        for d in actual:
            pid = d.get("procedure_id")
            if pid in actual_by_proc:
                duplicate.add(pid)
            actual_by_proc[pid] = d
        if duplicate:
            issues.append("路线存在重复工序: {}".format(sorted(duplicate)))
        for want in desired:
            pid = want.get("procedure_id")
            if not pid:
                issues.append("路线缺少待新建工序: {}".format(want.get("procedure_name") or "未命名"))
                continue
            have = actual_by_proc.get(pid)
            if not have:
                issues.append("路线缺少工序: {}（{}）".format(want.get("procedure_name"), pid))
                continue
            if have.get("sort") != want.get("sort"):
                issues.append("工序 {} 顺序不一致: 期望 {} 实际 {}".format(want.get("procedure_name"), want.get("sort"), have.get("sort")))
            if have.get("produce_type") != want.get("produce_type"):
                issues.append("工序 {} 生产类型不一致".format(want.get("procedure_name")))
            if list(have.get("location_ids") or []) != list(want.get("location_ids") or []):
                issues.append("工序 {} 地点组织不一致".format(want.get("procedure_name")))
            if have.get("same_sort_num") != want.get("same_sort_num"):
                issues.append("工序 {} 同顺序标识不一致".format(want.get("procedure_name")))
            if bool(have.get("same_device")) != bool(want.get("same_device")):
                issues.append("工序 {} 同设备标识(extension01)不一致".format(want.get("procedure_name")))
            if int(have.get("report_error_ind") or 0) != int(want.get("report_error_ind") or 0):
                issues.append("工序 {} 报工防错不一致".format(want.get("procedure_name")))
            if int(have.get("has_report") or 0) != int(want.get("has_report") or 0):
                issues.append("工序 {} 是否报工不一致".format(want.get("procedure_name")))
            if (have.get("remark") or "") != (want.get("remark") or ""):
                issues.append("工序 {} 备注不一致".format(want.get("procedure_name")))
            if bool(have.get("enabled")) != bool(want.get("enabled")):
                issues.append("工序 {} 启用状态不一致".format(want.get("procedure_name")))
        if not _flag(spec.get("allow_extra_details"), False):
            wanted_ids = {x.get("procedure_id") for x in desired if x.get("procedure_id")}
            extra = [d.get("procedure_name") or d.get("procedure_id") for d in actual if d.get("procedure_id") not in wanted_ids]
            if extra:
                issues.append("路线存在列表外的工序: {}".format("、".join(str(x) for x in extra)))
        return issues

    def _find_process_route(self, spec: dict, ctx: dict) -> list[dict]:
        product = self._resolve_product(spec.get("product"), required=True)
        route = self._find_route_raw(_text(product.get("id")), _text(spec.get("name")))
        if not route:
            return []
        return [self._route_record(route)]

    def _compare_process_route(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        return self._route_conflicts(record, spec, ctx)

    def _route_detail_payload(self, route_id: str, desired: dict, existing: dict | None = None) -> dict:
        payload = copy.deepcopy(existing or {})
        payload.update({
            "enableInd": 1 if desired.get("enabled") else 0,
            "sort": int(desired.get("sort") or 0),
            "procedureId": desired.get("procedure_id"),
            "produceType": int(desired.get("produce_type") or 0),
            "locationIds": ",".join(desired.get("location_ids") or []),
            "locationIdList": list(desired.get("location_ids") or []),
            "workstationRouteId": route_id,
            "reportErrorInd": int(desired.get("report_error_ind") or 0),
            "hasReport": int(desired.get("has_report") or 0),
            "remark": desired.get("remark") or "",
        })
        ext = copy.deepcopy(payload.get("extension") or {})
        ext.setdefault("backToErp", 0)
        if desired.get("same_device"):
            ext["extension01"] = "Y"
        else:
            ext.pop("extension01", None)
        payload["extension"] = ext
        if desired.get("same_sort_num") is not None:
            payload["sameSortNum"] = int(desired.get("same_sort_num"))
        elif existing is not None and "sameSortNum" in existing:
            payload["sameSortNum"] = None
        return payload

    def _create_process_route(self, spec: dict, ctx: dict) -> dict:
        product = self._resolve_product(spec.get("product"), required=True)
        product_id = _text(product.get("id"))
        desired, created_proc_ids = self._desired_route_details(spec, ctx, create_missing=True)
        start_time = _to_ms(spec.get("start_time") or self.defaults.get("route_start")) or str(int(time.time() * 1000) - DAY_MS)
        end_time = _to_ms(spec.get("end_time") or self.defaults.get("route_end")) or str(int(time.time() * 1000) + 3650 * DAY_MS)
        payload = {
            "enableInd": 1 if _flag(spec.get("enabled"), True) else 0,
            "name": _text(spec.get("name")),
            "startTime": start_time,
            "endTime": end_time,
            "mainInd": 1,
            "productId": product_id,
            "extension": copy.deepcopy(spec.get("extension") if isinstance(spec.get("extension"), dict) else {}),
        }
        data = self._data("POST", "/main-data/workstation-route-definition", payload)
        route_id = _text(data.get("id")) if isinstance(data, dict) else _text(data)
        raw = self._route_raw_by_id(route_id) if route_id else None
        if not raw:
            raw = self._find_route_raw(product_id, _text(spec.get("name")))
        if not raw:
            raise AdapterError("工艺路线创建成功但未能回读: {}".format(spec.get("name")))
        route_id = _text(raw.get("id"))
        self._mark_owned("route", route_id, ctx)
        for item in desired:
            detail_payload = self._route_detail_payload(route_id, item)
            self._data("POST", "/main-data/workstation-route-definition-detail", detail_payload)
        for pid in created_proc_ids:
            self._mark_owned("procedure", pid, ctx)
        return self._route_record(self._route_raw_by_id(route_id))

    def _update_process_route(self, record: dict, spec: dict, ctx: dict) -> dict:
        route_id = _text(record.get("id"))
        raw = self._route_raw_by_id(route_id)
        if not raw:
            raise AdapterError("工艺路线不存在: {}".format(route_id))
        if int(raw.get("audit") if raw.get("audit") is not None else (raw.get("auditInd") or 0)) == 1:
            self._data("POST", "/main-data/workstation-route-definition/audit", {"audit": 0, "ids": [route_id]})
        desired, created_proc_ids = self._desired_route_details(spec, ctx, create_missing=True)
        payload = copy.deepcopy(raw)
        if "enabled" in spec and spec.get("enabled") is not None:
            payload["enableInd"] = 1 if _flag(spec.get("enabled"), True) else 0
        if _to_ms(spec.get("start_time")):
            payload["startTime"] = _to_ms(spec.get("start_time"))
        if _to_ms(spec.get("end_time")):
            payload["endTime"] = _to_ms(spec.get("end_time"))
        self._data("PUT", "/main-data/workstation-route-definition", payload)
        existing = self._route_details(route_id)
        by_proc = {_text(x.get("procedureId")): x for x in existing}
        wanted_ids = {x.get("procedure_id") for x in desired}
        for item in desired:
            pid = item.get("procedure_id")
            old = by_proc.get(pid)
            body = self._route_detail_payload(route_id, item, old)
            if old:
                self._data("PUT", "/main-data/workstation-route-definition-detail", body)
            else:
                self._data("POST", "/main-data/workstation-route-definition-detail", body)
        if not _flag(spec.get("allow_extra_details"), False):
            extra_ids = [x.get("id") for x in existing if _text(x.get("procedureId")) not in wanted_ids and _text(x.get("id"))]
            if extra_ids:
                self._data("POST", "/main-data/workstation-route-definition-detail/batch-delete", extra_ids)
        for pid in created_proc_ids:
            self._mark_owned("procedure", pid, ctx)
        return self._route_record(self._route_raw_by_id(route_id))

    def _approve_process_route(self, spec: dict, ctx: dict) -> dict:
        ref = spec.get("route")
        route_raw = None
        if isinstance(ref, dict) and _text(ref.get("id")):
            route_raw = self._route_raw_by_id(_text(ref.get("id")))
        elif isinstance(ref, dict) and _text(ref.get("name")) and _text(ref.get("product_id")):
            route_raw = self._find_route_raw(_text(ref.get("product_id")), _text(ref.get("name")))
        else:
            # 允许直接传 route_id 或 route 名称（需要 product_id 时由调用方传 dict）。
            text = _text(ref)
            if text:
                route_raw = self._route_raw_by_id(text)
                if not route_raw and _text(spec.get("product")):
                    product = self._resolve_product(spec.get("product"), required=True)
                    route_raw = self._find_route_raw(_text(product.get("id")), text)
        if not route_raw:
            raise AdapterError("无法定位待审核工艺路线: {!r}".format(ref))
        route_id = _text(route_raw.get("id"))
        current = int(route_raw.get("audit") if route_raw.get("audit") is not None else (route_raw.get("auditInd") or 0))
        if current != 1:
            self._data("POST", "/main-data/workstation-route-definition/audit", {"audit": 1, "ids": [route_id]})
            route_raw = self._route_raw_by_id(route_id)
        record = self._route_record(route_raw)
        return record

    def _verify_process_route(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        raw = self._route_raw_by_id(record.get("id"))
        if not raw:
            return ["工艺路线不存在: {}".format(record.get("id"))]
        current = self._route_record(raw)
        return self._route_conflicts(current, spec, ctx)

    def _verify_process_route_approve(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        raw = self._route_raw_by_id(record.get("id"))
        if not raw:
            return ["工艺路线不存在: {}".format(record.get("id"))]
        audit = int(raw.get("audit") if raw.get("audit") is not None else (raw.get("auditInd") or 0))
        return [] if audit == 1 else ["工艺路线尚未审核"]

    # ---------------- BOM capability ----------------
    def _bom_rows(self, product_id: str, process: bool) -> list[dict]:
        path = "/main-data/craft-bom-definition/page" if process else "/main-data/product-bom-definition/page"
        rows = self._page(path, {"productId": product_id}, page_size=1000)
        return [x for x in rows if _text(x.get("deleteInd", "0")) == "0"]

    def _desired_bom_items(self, spec: dict, *, process: bool, route_id: str | None = None) -> list[dict]:
        items = spec.get("items") or []
        if not isinstance(items, list):
            raise AdapterError("BOM items 必须为数组")
        out = []
        seen = set()
        route_proc_ids = set()
        if process and route_id:
            route_proc_ids = {_text(x.get("procedureId")) for x in self._route_details(route_id)}
        for idx, raw in enumerate(items, 1):
            if isinstance(raw, str):
                item = {"component_ref": raw, "quantity": 1}
            elif isinstance(raw, dict):
                item = copy.deepcopy(raw)
            else:
                raise AdapterError("BOM items[{}] 格式错误".format(idx))
            comp_ref = item.get("component_ref") or item.get("component") or item.get("bom_product")
            if comp_ref is None:
                raise AdapterError("BOM items[{}] 缺少 component_ref".format(idx))
            qty = item.get("quantity")
            if qty is None:
                qty = item.get("bom_product_qty", item.get("bomProductQty"))
            if qty is None:
                raise AdapterError("BOM items[{}] 缺少 quantity".format(idx))
            qty = _number(qty, field="BOM 数量")
            product_qty = _number(item.get("product_qty", item.get("productQty", 1)), field="BOM 母件用量")
            loss_rate = _number(item.get("loss_rate", item.get("lossRate", 0)), field="BOM 损耗率")
            comp = self._resolve_product(comp_ref, required=True)
            entry = {
                "component_id": _text(comp.get("id")),
                "component_code": comp.get("productCode") or comp.get("code") or "",
                "component_name": comp.get("productName") or comp.get("name") or "",
                "quantity": qty,
                "product_qty": product_qty,
                "loss_rate": loss_rate,
                "enabled": _flag(item.get("enabled"), True),
                "procedure_id": "",
                "procedure_name": "",
            }
            if process:
                proc_ref = item.get("procedure_ref") or item.get("procedure")
                if proc_ref is None:
                    details = self._route_details(route_id) if route_id else []
                    if len(details) != 1:
                        raise AdapterError("工艺 BOM items[{}] 缺少 procedure_ref".format(idx))
                    proc = {"id": _text(details[0].get("procedureId")), "name": details[0].get("procedureName") or ""}
                else:
                    proc = self._resolve_procedure(proc_ref, required=True)
                proc_id = _text(proc.get("id"))
                if route_proc_ids and proc_id not in route_proc_ids:
                    raise AdapterError("工艺 BOM 引用工序不在路线中: {}".format(proc_ref))
                entry["procedure_id"] = proc_id
                entry["procedure_name"] = proc.get("name") or ""
            key = (entry["component_id"], entry["procedure_id"] if process else "")
            if key in seen:
                raise AdapterError("BOM items 存在重复项: {}".format(key))
            seen.add(key)
            out.append(entry)
        return out

    def _bom_key(self, row: dict, process: bool) -> tuple[str, str]:
        return (
            _text(row.get("bomId")),
            _text(row.get("procedureId")) if process else "",
        )

    def _bom_analysis(self, rows: list[dict], desired: list[dict], process: bool,
                      replace: bool) -> tuple[list[str], list[dict], list[dict]]:
        conflicts: list[str] = []
        missing: list[dict] = []
        actual: dict[tuple[str, str], dict] = {}
        dup: list[str] = []
        for row in rows:
            key = self._bom_key(row, process)
            if key in actual:
                dup.append("/".join(key))
            actual[key] = row
        if dup:
            conflicts.append("BOM 存在重复物料: {}".format("、".join(dup)))
        for item in desired:
            key = (item["component_id"], item["procedure_id"] if process else "")
            row = actual.get(key)
            label = item["component_name"] or item["component_id"]
            if process:
                label = "{}@{}".format(label, item.get("procedure_name") or item.get("procedure_id"))
            if not row:
                missing.append(item)
                continue
            if abs(_number(row.get("productQty"), 0) - item["product_qty"]) > 1e-6:
                conflicts.append("BOM {} 母件用量不一致".format(label))
            if abs(_number(row.get("bomProductQty"), 0) - item["quantity"]) > 1e-6:
                conflicts.append("BOM {} 子件消耗量不一致".format(label))
            if abs(_number(row.get("lossRate"), 0) - item["loss_rate"]) > 1e-6:
                conflicts.append("BOM {} 损耗率不一致".format(label))
            if _flag(row.get("enableInd"), False) != item["enabled"]:
                conflicts.append("BOM {} 启用状态不一致".format(label))
        if replace:
            wanted = {(item["component_id"], item["procedure_id"] if process else "") for item in desired}
            extra = [row for key, row in actual.items() if key not in wanted]
            if extra:
                conflicts.append("BOM 存在列表外物料 {} 条（replace=true）".format(len(extra)))
        return conflicts, missing, rows

    def _bom_record(self, product: dict, route_id: str | None, rows: list[dict],
                    desired: list[dict], process: bool, conflicts: list[str]) -> dict:
        record = {
            "id": "{}:{}".format("process-bom" if process else "product-bom", product.get("id")),
            "name": product.get("productName") or product.get("name") or "",
            "product_id": _text(product.get("id")),
            "route_id": _text(route_id),
            "process": bool(process),
            "items": copy.deepcopy(desired),
            "rows": copy.deepcopy(rows),
            "conflicts": list(conflicts),
        }
        return self._attach_owner(record, "process_bom" if process else "product_bom", product.get("id"))

    def _find_bom(self, spec: dict, ctx: dict, *, process: bool) -> list[dict]:
        product = self._resolve_product(spec.get("product"), required=True)
        product_id = _text(product.get("id"))
        route_id = ""
        if process and spec.get("route"):
            route_id = self._route_id_from_ref(spec.get("route"))
        desired = self._desired_bom_items(spec, process=process, route_id=route_id or None)
        rows = self._bom_rows(product_id, process)
        replace = _flag(spec.get("replace"), False)
        if not rows:
            return []
        conflicts, missing, _ = self._bom_analysis(rows, desired, process, replace)
        if missing and not conflicts:
            return []
        record = self._bom_record(product, route_id or None, rows, desired, process, conflicts)
        record["missing"] = copy.deepcopy(missing)
        return [record]

    def _compare_bom(self, record: dict, spec: dict, ctx: dict, *, process: bool) -> list[str]:
        product = self._resolve_product({"id": record.get("product_id")}, required=True)
        route_id = record.get("route_id") or None
        desired = self._desired_bom_items(spec, process=process, route_id=route_id)
        rows = self._bom_rows(_text(product.get("id")), process)
        conflicts, missing, _ = self._bom_analysis(rows, desired, process, _flag(spec.get("replace"), False))
        for item in missing:
            label = item["component_name"] or item["component_id"]
            if process:
                label = "{}@{}".format(label, item.get("procedure_name") or item.get("procedure_id"))
            conflicts.append("缺少 BOM 物料 {}".format(label))
        return conflicts

    def _create_bom(self, spec: dict, ctx: dict, *, process: bool) -> dict:
        product = self._resolve_product(spec.get("product"), required=True)
        product_id = _text(product.get("id"))
        route_id = self._route_id_from_ref(spec.get("route")) if process and spec.get("route") else ""
        desired = self._desired_bom_items(spec, process=process, route_id=route_id or None)
        rows = self._bom_rows(product_id, process)
        conflicts, missing, _ = self._bom_analysis(rows, desired, process, _flag(spec.get("replace"), False))
        hard_conflicts = [x for x in conflicts if "缺少" not in x]
        if hard_conflicts:
            raise AdapterError("已存在同物料但配置不同的 BOM，拒绝覆盖: {}".format("; ".join(hard_conflicts)))
        path = "/main-data/craft-bom-definition" if process else "/main-data/product-bom-definition"
        for item in missing:
            payload = {
                "enableInd": 1 if item["enabled"] else 0,
                "productId": product_id,
                "bomId": item["component_id"],
                "productQty": item["product_qty"],
                "bomProductQty": item["quantity"],
                "lossRate": item["loss_rate"],
                "extension": {},
            }
            if process:
                payload["procedureId"] = item["procedure_id"]
            else:
                payload["bomVersion"] = "0"
                payload["latestVersionInd"] = 1
            self._data("POST", path, payload)
        self._mark_owned("process_bom" if process else "product_bom", product_id, ctx)
        fresh = self._find_bom({"product": product_id, "route": route_id, "items": spec.get("items") or [], "replace": _flag(spec.get("replace"), False)}, ctx, process=process)
        if fresh:
            return fresh[0]
        # 所有条目刚创建时，find 会正常返回；若仍未返回则强制回读。
        return self._bom_record(product, route_id or None, self._bom_rows(product_id, process), desired, process, [])

    def _update_bom(self, record: dict, spec: dict, ctx: dict, *, process: bool) -> dict:
        product_id = _text(record.get("product_id"))
        route_id = record.get("route_id") or ""
        desired = self._desired_bom_items(spec, process=process, route_id=route_id or None)
        rows = self._bom_rows(product_id, process)
        replace = _flag(spec.get("replace"), False)
        by_key = {self._bom_key(row, process): row for row in rows}
        path = "/main-data/craft-bom-definition" if process else "/main-data/product-bom-definition"
        for item in desired:
            key = (item["component_id"], item["procedure_id"] if process else "")
            old = by_key.get(key)
            payload = copy.deepcopy(old or {})
            payload.update({
                "enableInd": 1 if item["enabled"] else 0,
                "productId": product_id,
                "bomId": item["component_id"],
                "productQty": item["product_qty"],
                "bomProductQty": item["quantity"],
                "lossRate": item["loss_rate"],
                "extension": copy.deepcopy((old or {}).get("extension") or {}),
            })
            if process:
                payload["procedureId"] = item["procedure_id"]
            else:
                payload.setdefault("bomVersion", "0")
                payload.setdefault("latestVersionInd", 1)
            if old:
                self._data("PUT", path, payload)
            else:
                self._data("POST", path, payload)
        if replace:
            wanted = {(item["component_id"], item["procedure_id"] if process else "") for item in desired}
            extra_ids = [_text(row.get("id")) for key, row in by_key.items() if key not in wanted and _text(row.get("id"))]
            if extra_ids:
                self._data("POST", path + "/batch-delete", extra_ids)
        fresh = self._find_bom(spec | {"product": product_id}, ctx, process=process)
        if fresh:
            return fresh[0]
        product = self._resolve_product({"id": product_id}, required=True)
        return self._bom_record(product, route_id or None, self._bom_rows(product_id, process), desired, process, [])

    def _verify_bom(self, record: dict, spec: dict, ctx: dict, *, process: bool) -> list[str]:
        try:
            product = self._resolve_product({"id": record.get("product_id")}, required=True)
        except AdapterError as exc:
            return [str(exc)]
        desired = self._desired_bom_items(spec, process=process, route_id=record.get("route_id") or None)
        rows = self._bom_rows(_text(product.get("id")), process)
        conflicts, missing, _ = self._bom_analysis(rows, desired, process, _flag(spec.get("replace"), False))
        for item in missing:
            label = item["component_name"] or item["component_id"]
            conflicts.append("缺少 BOM 物料 {}".format(label))
        return conflicts

    def _route_id_from_ref(self, ref) -> str:
        if isinstance(ref, dict) and _text(ref.get("id")):
            return _text(ref.get("id"))
        text = _text(ref)
        if not text:
            return ""
        raw = self._route_raw_by_id(text)
        if raw:
            return _text(raw.get("id"))
        rows = self._page("/main-data/workstation-route-definition/page", {"name": text}, page_size=100)
        matches = [x for x in rows if _text(x.get("name")) == text and _text(x.get("deleteInd", "0")) == "0"]
        if len(matches) == 1:
            return _text(matches[0].get("id"))
        raise AdapterError("无法解析工艺路线: {!r}".format(ref))

    def _generate_device_code(self, prefix: str, seed: str, name: str = "") -> str:
        digits = int(self.config.get("device_code_digits") or self.defaults.get("device_code_digits") or 7)
        prefix = _text(prefix)
        if not prefix:
            return ""
        for salt in range(100):
            digest = hashlib.sha1("{}-{}".format(seed, salt).encode("utf-8")).hexdigest()
            number = int(digest, 16) % (10 ** digits)
            candidate = prefix + str(number).zfill(digits)
            existing = self._resolve_device({"code": candidate}, required=False)
            if not existing:
                return candidate
            if _text(name) and _text(existing.get("deviceName")) == _text(name):
                # 相同名称的确定性编码视为同一设备，确保重复计划能复用。
                return candidate
        raise AdapterError("无法生成唯一的大富设备唯一编码，请显式提供 devices[].code")

    # ---------------- resource_config.ensure ----------------
    def _resource_snapshot(self, spec: dict, ctx: dict, *, include_internal: bool = False) -> dict:
        product = self._resolve_product(spec.get("product"), required=True)
        product_id = _text(product.get("id"))
        route_ref = spec.get("route")
        route_raw = None
        if isinstance(route_ref, dict) and _text(route_ref.get("id")):
            route_raw = self._route_raw_by_id(_text(route_ref.get("id")))
        elif _text(route_ref):
            route_raw = self._route_raw_by_id(_text(route_ref))
            if not route_raw:
                route_raw = self._find_route_raw(product_id, _text(route_ref))
        if not route_raw:
            raise AdapterError("无法定位资源约束所属工艺路线: {!r}".format(route_ref))
        route_id = _text(route_raw.get("id"))
        route_details = self._route_details(route_id)
        route_proc_ids = {_text(x.get("procedureId")) for x in route_details}
        proc_specs = spec.get("procedures") or []
        if not isinstance(proc_specs, list) or not proc_specs:
            raise AdapterError("resource_config 需要 procedures（至少 1 道工序）")

        procedures = []
        device_map: dict[str, dict] = {}
        for idx, raw_proc in enumerate(proc_specs, 1):
            if isinstance(raw_proc, str):
                raw_proc = {"procedure": raw_proc}
            elif not isinstance(raw_proc, dict):
                raise AdapterError("resource.procedures[{}] 格式错误".format(idx))
            proc_raw = self._resolve_procedure(raw_proc.get("procedure") or raw_proc.get("ref") or raw_proc.get("name"), required=True)
            proc_id = _text(proc_raw.get("id"))
            if _flag(spec.get("check_route_membership"), True) and route_proc_ids and proc_id not in route_proc_ids:
                raise AdapterError("工序 {} 不在工艺路线 {} 中".format(proc_raw.get("name"), route_id))
            proc_entry = {
                "procedure_id": proc_id,
                "procedure_name": proc_raw.get("name") or "",
                "procedure_code": proc_raw.get("code") or "",
                "standard_beat_seconds": raw_proc.get("standard_beat_seconds", spec.get("default_standard_beat_seconds", 300)),
                "standard_beat_enabled": _flag(raw_proc.get("standard_beat_enabled"), True),
                "unit_type": int(raw_proc.get("unit_type") or 0),
                "device_type_ref": raw_proc.get("device_type"),
                "pass_rate": _number(raw_proc.get("pass_rate", 1.0), 1.0, "pass_rate"),
                "lead_time_hours": _number(raw_proc.get("lead_time_hours", 0.0), 0.0, "lead_time_hours"),
                "period_pass_enabled": _flag(raw_proc.get("period_pass_enabled"), True),
                "devices": [],
            }
            dev_specs = raw_proc.get("devices") or []
            if not isinstance(dev_specs, list):
                raise AdapterError("resource.procedures[{}].devices 必须为数组".format(idx))
            for didx, raw_dev in enumerate(dev_specs, 1):
                if isinstance(raw_dev, str):
                    dev = {"code": raw_dev}
                elif isinstance(raw_dev, dict):
                    dev = copy.deepcopy(raw_dev)
                else:
                    raise AdapterError("resource.procedures[{}].devices[{}] 格式错误".format(idx, didx))
                code = _text(dev.get("code") or dev.get("device_code") or dev.get("unique_code"))
                if code.lower() == "auto":
                    code = ""
                name = _text(dev.get("name") or dev.get("device_name"))
                dev_id = _text(dev.get("id") or dev.get("device_id"))
                if not code and not dev_id:
                    prefix = _text(self.config.get("device_code_prefix") or self.defaults.get("device_code_prefix"))
                    if prefix:
                        code = self._generate_device_code(prefix, name or "{}:{}".format(proc_id, didx), name=name)
                ref = {"id": dev_id} if dev_id else ({"code": code} if code else ({"name": name} if name else None))
                existing = self._resolve_device(ref, required=False) if ref else None
                if not existing and (_flag(dev.get("reuse_only"), False) or not _flag(dev.get("create"), _flag(spec.get("create_missing_devices"), True))):
                    raise AdapterError("设备不存在且不允许创建: {}".format(code or name or dev_id))
                if existing:
                    key = "id:" + _text(existing.get("id"))
                elif code:
                    key = "code:" + code
                elif name:
                    key = "name:" + name
                elif dev_id:
                    key = "id:" + dev_id
                else:
                    key = "auto:{}:{}".format(proc_id, didx)
                if key not in device_map:
                    device_map[key] = {
                        "key": key,
                        "existing": existing,
                        "id": _text((existing or {}).get("id")) or dev_id,
                        "code": code or _text((existing or {}).get("deviceUniqueCode")),
                        "name": name or _text((existing or {}).get("deviceName")),
                        "type_ref": dev.get("type") or dev.get("device_type") or spec.get("default_device_type"),
                        "location_ref": dev.get("location") or dev.get("location_id") or spec.get("default_location"),
                        "station_ref": dev.get("station") or spec.get("default_station"),
                        "worksite_code": dev.get("worksite_code") or dev.get("worksiteCode") or "",
                        "enabled": _flag(dev.get("enabled"), True),
                        "create": _flag(dev.get("create"), _flag(spec.get("create_missing_devices"), True)),
                        "procedures": set(),
                        "mappings": [],
                    }
                info = device_map[key]
                info["procedures"].add(proc_id)
                sort = int(dev.get("device_sort") or didx)
                info["mappings"].append({"procedure_id": proc_id, "procedure_name": proc_entry["procedure_name"], "device_sort": sort})
                proc_entry["devices"].append({"key": key, "device_sort": sort, "procedure_id": proc_id})
            procedures.append(proc_entry)

        conflicts: list[str] = []
        missing_devices: list[dict] = []
        device_infos = []
        # 先解析设备分类和地点，确定应存在的设备属性。
        for key, info in device_map.items():
            existing = info.get("existing")
            type_ref = info.get("type_ref") or self.defaults.get("device_type")
            loc_ref = info.get("location_ref") or self.defaults.get("location")
            station_ref = info.get("station_ref") or self.defaults.get("station")
            type_raw = self._resolve_device_type(type_ref, required=False) if _text(type_ref) else None
            if _text(type_ref) and not type_raw:
                raise AdapterError("设备分类不存在: {!r}".format(type_ref))
            loc_raw = self._resolve_location(loc_ref, required=False) if _text(loc_ref) else None
            if _text(loc_ref) and not loc_raw:
                raise AdapterError("地点组织不存在: {!r}".format(loc_ref))
            station_raw = self._resolve_station(station_ref, required=False) if _text(station_ref) else None
            if _text(station_ref) and not station_raw:
                raise AdapterError("站点不存在: {!r}".format(station_ref))
            desired_type_id = _text(type_raw.get("id")) if type_raw else _text((existing or {}).get("deviceTypeId"))
            desired_loc_id = _text(loc_raw.get("id")) if loc_raw else _text((existing or {}).get("locationId"))
            if existing:
                if _text(info.get("name")) and _text(existing.get("deviceName")) != _text(info.get("name")):
                    conflicts.append("设备 {} 名称不一致".format(info.get("code") or existing.get("id")))
                if type_raw and _text(existing.get("deviceTypeId")) != desired_type_id:
                    conflicts.append("设备 {} 设备分类不一致".format(info.get("code") or existing.get("id")))
                if loc_raw and _text(existing.get("locationId")) != desired_loc_id:
                    conflicts.append("设备 {} 地点组织不一致".format(info.get("code") or existing.get("id")))
                if int(existing.get("enableInd") or 0) != (1 if info.get("enabled") else 0):
                    conflicts.append("设备 {} 启用状态不一致".format(info.get("code") or existing.get("id")))
                info.update({
                    "id": _text(existing.get("id")),
                    "code": _text(existing.get("deviceUniqueCode")),
                    "name": _text(existing.get("deviceName")),
                    "type_id": desired_type_id or _text(existing.get("deviceTypeId")),
                    "location_id": desired_loc_id or _text(existing.get("locationId")),
                    "station_id": _text(station_raw.get("id")) if station_raw else "",
                })
            else:
                if not type_raw or not _text(desired_type_id):
                    raise AdapterError("创建设备 {} 需要设备分类（resource.default_device_type 或设备项 type）".format(info.get("code") or info.get("name")))
                if not loc_raw or not _text(desired_loc_id):
                    raise AdapterError("创建设备 {} 需要地点组织（resource.default_location 或设备项 location）".format(info.get("code") or info.get("name")))
                if not _text(info.get("code")) and not _text(info.get("name")):
                    raise AdapterError("创建设备需要 code 或 name")
                info.update({
                    "type_id": desired_type_id,
                    "location_id": desired_loc_id,
                    "station_id": _text(station_raw.get("id")) if station_raw else "",
                    "worksite_code": info.get("worksite_code") or info.get("code") or "",
                })
                serial_info = copy.deepcopy(info)
                serial_info["procedures"] = sorted(serial_info.get("procedures") or [])
                missing_devices.append(serial_info)
            device_infos.append(info)

        snapshot = {
            "id": "{}:{}".format(product_id, route_id),
            "name": "{} / {}".format(product.get("productName") or product.get("name") or "", route_raw.get("name") or ""),
            "product_id": product_id,
            "route_id": route_id,
            "devices": [
                {
                    "id": info.get("id"),
                    "code": info.get("code"),
                    "name": info.get("name"),
                    "type_id": info.get("type_id"),
                    "location_id": info.get("location_id"),
                    "procedures": sorted(info.get("procedures") or []),
                }
                for info in device_infos
                if info.get("id")
            ],
            "constraints": [],
            "standard_beats": [],
            "period_pass": [],
            "conflicts": conflicts,
            "missing_devices": missing_devices,
            "missing_station_relations": [],
            "missing_available_procedures": [],
            "missing_constraints": [],
            "extra_constraints_to_disable": [],
            "missing_beats": [],
            "missing_period_pass": [],
        }

        # 有设备尚未创建时，后续以设备 ID 为键的校验无法进行；先让 create 建完设备。
        if missing_devices:
            snapshot["has_missing"] = True
            if include_internal:
                snapshot["_internal"] = {
                    "product": product, "route": route_raw, "procedures": procedures,
                    "device_infos": device_infos, "station_rows": {}, "available_rows": [],
                    "constraint_rows": [], "beat_rows": [], "period_rows": [],
                }
            return snapshot

        # 站点设备关系
        station_rows_by_station: dict[str, list[dict]] = {}
        for info in device_infos:
            station_id = _text(info.get("station_id"))
            if not station_id:
                continue
            if station_id not in station_rows_by_station:
                station_rows_by_station[station_id] = self._page(
                    "/main-data/station-definition/station-device-relation/page",
                    {"stationId": station_id}, page_size=1000,
                )
            rows = station_rows_by_station[station_id]
            if not any(_text(x.get("deviceId")) == _text(info.get("id")) and _text(x.get("deleteInd", "0")) == "0" for x in rows):
                snapshot["missing_station_relations"].append({
                    "station_id": station_id, "device_id": info.get("id"), "device_code": info.get("code"),
                })

        # 设备可用工序关系
        available_rows = self._page("/main-data/device-available-procedure-associated-definition/page", {}, page_size=2000)
        available_rows = [x for x in available_rows if _text(x.get("deleteInd", "0")) == "0"]
        available_by_device: dict[str, list[dict]] = {}
        for row in available_rows:
            available_by_device.setdefault(_text(row.get("deviceId")), []).append(row)
        replace_available = _flag(spec.get("replace_available_procedures"), False)
        for info in device_infos:
            dev_id = _text(info.get("id"))
            desired_ids = sorted(info.get("procedures") or [])
            if not desired_ids:
                continue
            rows = available_by_device.get(dev_id) or []
            existing_ids: set[str] = set()
            for row in rows:
                raw_ids = row.get("procedureIds") or row.get("availableProcedureIds") or ""
                if isinstance(raw_ids, list):
                    existing_ids.update(_text(x) for x in raw_ids if _text(x))
                else:
                    existing_ids.update(x.strip() for x in _text(raw_ids).split(",") if x.strip())
            missing_ids = [x for x in desired_ids if x not in existing_ids]
            extra_ids = sorted(existing_ids - set(desired_ids)) if replace_available else []
            if missing_ids or extra_ids:
                snapshot["missing_available_procedures"].append({
                    "device_id": dev_id, "relation_ids": [_text(x.get("id")) for x in rows],
                    "desired_ids": desired_ids, "missing_ids": missing_ids,
                    "replace": replace_available, "existing_ids": sorted(existing_ids),
                })

        # 产品设备工序约束
        constraint_rows = self._page("/plan/product-device-procedure-constraint/page", {"productId": product_id}, page_size=2000)
        constraint_rows = [x for x in constraint_rows if _text(x.get("deleteInd", "0")) == "0" and _text(x.get("productId")) == product_id]
        active_constraints = [x for x in constraint_rows if int(x.get("enableInd") or 0) == 1]
        by_pair = {}
        for row in active_constraints:
            by_pair[(_text(row.get("procedureId")), _text(row.get("deviceId")))] = row
        desired_pairs = set()
        for info in device_infos:
            for mapping in info.get("mappings") or []:
                proc_id = mapping["procedure_id"]
                dev_id = _text(info.get("id"))
                key = (proc_id, dev_id)
                desired_pairs.add(key)
                existing = by_pair.get(key)
                if not existing:
                    snapshot["missing_constraints"].append({
                        "procedure_id": proc_id, "procedure_name": mapping.get("procedure_name"),
                        "device_id": dev_id, "device_type_id": info.get("type_id"),
                        "device_sort": mapping["device_sort"],
                    })
                else:
                    if int(existing.get("deviceSort") or 0) != int(mapping["device_sort"]):
                        conflicts.append("工艺路线工序 {} → 设备 {} 的 deviceSort 不一致".format(
                            mapping.get("procedure_name"), info.get("code") or dev_id))
                    if _text(existing.get("deviceTypeId")) != _text(info.get("type_id")):
                        conflicts.append("工艺路线工序 {} → 设备 {} 的 deviceTypeId 不一致".format(
                            mapping.get("procedure_name"), info.get("code") or dev_id))
        wanted_proc_ids = {p["procedure_id"] for p in procedures}
        if _flag(spec.get("disable_extra_constraints"), True):
            desired_by_proc: dict[str, set[str]] = {}
            for proc_id, dev_id in desired_pairs:
                desired_by_proc.setdefault(proc_id, set()).add(dev_id)
            for row in active_constraints:
                proc_id = _text(row.get("procedureId"))
                if proc_id in wanted_proc_ids and _text(row.get("deviceId")) not in desired_by_proc.get(proc_id, set()):
                    snapshot["extra_constraints_to_disable"].append({
                        "id": _text(row.get("id")), "row": copy.deepcopy(row),
                        "procedure_id": proc_id, "device_id": _text(row.get("deviceId")),
                    })

        # 标准节拍
        beat_rows = self._page("/main-data/standard-beat-setting/page", {"productId": product_id}, page_size=2000)
        beat_rows = [x for x in beat_rows if _text(x.get("deleteInd", "0")) == "0"]
        beat_map = {}
        for row in beat_rows:
            key = (
                _text(row.get("procedureId")), _text(row.get("deviceTypeId")),
                _text(row.get("deviceId")), _text(row.get("mouldCategoryId")),
                _text(row.get("mouldId")),
            )
            beat_map[key] = row
        beat_mode = _text(spec.get("standard_beat_mode") or "device_type").lower()
        if _flag(spec.get("include_standard_beats"), True) and beat_mode != "none":
            for proc in procedures:
                raw_val = proc.get("standard_beat_seconds")
                if raw_val is None or _number(raw_val, 0) <= 0 or not proc.get("standard_beat_enabled"):
                    continue
                value = _number(raw_val, 0)
                targets = []
                if beat_mode in ("device_type", "both"):
                    type_ids = set()
                    for info in device_infos:
                        if proc["procedure_id"] in (info.get("procedures") or set()):
                            if _text(info.get("type_id")):
                                type_ids.add(_text(info.get("type_id")))
                    if _text(proc.get("device_type_ref")):
                        type_ids.add(_text(self._resolve_device_type(proc.get("device_type_ref"), required=True).get("id")))
                    if not type_ids and _text(self.defaults.get("device_type")):
                        type_ids.add(_text(self._resolve_device_type(self.defaults.get("device_type"), required=True).get("id")))
                    for type_id in sorted(type_ids):
                        targets.append((type_id, "-1"))
                if beat_mode in ("device", "both"):
                    for info in device_infos:
                        if proc["procedure_id"] in (info.get("procedures") or set()) and _text(info.get("id")):
                            targets.append((_text(info.get("type_id")), _text(info.get("id"))))
                seen_targets = set()
                for type_id, device_id in targets:
                    if (type_id, device_id) in seen_targets:
                        continue
                    seen_targets.add((type_id, device_id))
                    key = (proc["procedure_id"], type_id, device_id, "-1", "-1")
                    existing = beat_map.get(key)
                    if not existing:
                        snapshot["missing_beats"].append({
                            "procedure_id": proc["procedure_id"], "procedure_name": proc["procedure_name"],
                            "device_type_id": type_id, "device_id": device_id,
                            "mould_category_id": "-1", "mould_id": "-1",
                            "standard_beat_value": value, "unit_type": proc.get("unit_type", 0),
                            "enabled": True,
                        })
                    else:
                        if abs(_number(existing.get("standardBeatValue"), 0) - value) > 1e-6:
                            conflicts.append("标准节拍不一致: {} / {}".format(proc["procedure_name"], existing.get("deviceTypeName") or type_id))
                        if int(existing.get("enableInd") or 0) != 1:
                            conflicts.append("标准节拍被停用: {} / {}".format(proc["procedure_name"], existing.get("deviceTypeName") or type_id))

        # 工序周期及合格率
        period_rows = self._page("/plan/procedure-period-pass-constraint/page", {
            "productId": product_id, "workstationRouteId": route_id,
        }, page_size=2000)
        period_rows = [x for x in period_rows if _text(x.get("deleteInd", "0")) == "0"]
        period_map = {_text(x.get("procedureId")): x for x in period_rows}
        if _flag(spec.get("include_period_pass"), True):
            for proc in procedures:
                if not proc.get("period_pass_enabled"):
                    continue
                existing = period_map.get(proc["procedure_id"])
                pass_rate = proc.get("pass_rate")
                lead = proc.get("lead_time_hours")
                if existing is None:
                    snapshot["missing_period_pass"].append({
                        "procedure_id": proc["procedure_id"], "procedure_name": proc["procedure_name"],
                        "pass_rate": pass_rate, "lead_time_hours": lead,
                    })
                else:
                    if abs(_number(existing.get("passRate"), 0) - _number(pass_rate, 0)) > 1e-6:
                        conflicts.append("工序 {} 合格率不一致".format(proc["procedure_name"]))
                    if abs(_number(existing.get("productionLeadTimed"), 0) - _number(lead, 0)) > 1e-6:
                        conflicts.append("工序 {} 生产提前期不一致".format(proc["procedure_name"]))
                    if int(existing.get("enableInd") or 0) != 1:
                        conflicts.append("工序 {} 周期合格率约束被停用".format(proc["procedure_name"]))

        snapshot["conflicts"] = conflicts
        snapshot["constraints"] = [
            {"id": _text(x.get("id")), "procedure_id": _text(x.get("procedureId")),
             "device_id": _text(x.get("deviceId")), "device_sort": int(x.get("deviceSort") or 0)}
            for x in active_constraints
        ]
        snapshot["standard_beats"] = [
            {"id": _text(x.get("id")), "procedure_id": _text(x.get("procedureId")),
             "device_type_id": _text(x.get("deviceTypeId")), "device_id": _text(x.get("deviceId")),
             "value": _number(x.get("standardBeatValue"), 0)}
            for x in beat_rows
        ]
        snapshot["period_pass"] = [
            {"id": _text(x.get("id")), "procedure_id": _text(x.get("procedureId")),
             "pass_rate": _number(x.get("passRate"), 0), "lead_time_hours": _number(x.get("productionLeadTimed"), 0)}
            for x in period_rows
        ]
        snapshot["has_missing"] = bool(
            snapshot["missing_station_relations"] or snapshot["missing_available_procedures"]
            or snapshot["missing_constraints"] or snapshot["extra_constraints_to_disable"]
            or snapshot["missing_beats"] or snapshot["missing_period_pass"]
        )
        if include_internal:
            snapshot["_internal"] = {
                "product": product, "route": route_raw, "procedures": procedures,
                "device_infos": device_infos, "station_rows": station_rows_by_station,
                "available_rows": available_rows, "constraint_rows": constraint_rows,
                "beat_rows": beat_rows, "period_rows": period_rows,
            }
        return snapshot

    def _find_resource_config(self, spec: dict, ctx: dict) -> list[dict]:
        snap = self._resource_snapshot(spec, ctx, include_internal=False)
        rec = self._attach_owner(snap, "resource_config", snap["id"])
        if snap.get("conflicts"):
            return [rec]
        if snap.get("has_missing"):
            return []
        return [rec]

    def _compare_resource_config(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        return list(record.get("conflicts") or [])

    def _apply_resource_changes(self, spec: dict, ctx: dict, *, fix_conflicts: bool) -> dict:
        snap = self._resource_snapshot(spec, ctx, include_internal=True)
        if snap.get("conflicts") and not fix_conflicts:
            raise AdapterError("资源约束与已有数据冲突: {}".format("; ".join(snap["conflicts"])))
        # 1) 创建设备
        for info in snap.get("missing_devices") or []:
            payload = {
                "enableInd": 1 if info.get("enabled") else 0,
                "locationId": info.get("location_id"),
                "deviceName": info.get("name") or info.get("code"),
                "deviceTypeId": info.get("type_id"),
                "deviceModel": "",
                "deviceUniqueCode": info.get("code") or "",
                "worksiteCode": info.get("worksite_code") or info.get("code") or "",
                "deviceParts": "",
                "availableProcedureIds": sorted(info.get("procedures") or []),
                "extension": {},
            }
            data = self._data("POST", "/main-data/device-definition", payload)
            dev_id = _text(data.get("id")) if isinstance(data, dict) else _text(data)
            if not dev_id and _text(info.get("code")):
                raw = self._resolve_device({"code": info.get("code")}, required=False)
                dev_id = _text((raw or {}).get("id"))
            if not dev_id:
                raise AdapterError("设备创建后未拿到 ID: {}".format(info.get("code") or info.get("name")))
            self._mark_owned("device", dev_id, ctx)
        if snap.get("missing_devices"):
            snap = self._resource_snapshot(spec, ctx, include_internal=True)

        # 2) 修复已存在设备属性（仅 update_owned 路径）
        if fix_conflicts:
            for issue in snap.get("conflicts") or []:
                if "设备 " not in issue:
                    continue
                # 重新根据设备编码定位并更新
                for info in snap.get("_internal", {}).get("device_infos") or []:
                    existing = info.get("existing")
                    if not existing:
                        continue
                    code = info.get("code") or existing.get("deviceUniqueCode")
                    desired_name = info.get("name") or existing.get("deviceName")
                    desired_type = info.get("type_id") or existing.get("deviceTypeId")
                    desired_loc = info.get("location_id") or existing.get("locationId")
                    if (_text(existing.get("deviceName")) != _text(desired_name)
                            or _text(existing.get("deviceTypeId")) != _text(desired_type)
                            or _text(existing.get("locationId")) != _text(desired_loc)
                            or int(existing.get("enableInd") or 0) != (1 if info.get("enabled") else 0)):
                        payload = copy.deepcopy(existing)
                        payload.update({
                            "deviceName": desired_name,
                            "deviceTypeId": desired_type,
                            "locationId": desired_loc,
                            "enableInd": 1 if info.get("enabled") else 0,
                        })
                        self._data("PUT", "/main-data/device-definition", payload)
                        self._mark_owned("device", existing.get("id"), ctx)
            snap = self._resource_snapshot(spec, ctx, include_internal=True)

        # 3) 站点设备关系
        for item in snap.get("missing_station_relations") or []:
            station_id = item["station_id"]
            rows = self._page("/main-data/station-definition/station-device-relation/page", {"stationId": station_id}, page_size=1000)
            sort_base = max([int(x.get("sort") or 0) for x in rows] or [0]) + 1
            self._data("POST", "/main-data/station-definition/station-device-relation", {
                "stationId": station_id, "deviceId": item["device_id"], "defaultInd": 0, "sort": sort_base,
            })

        # 4) 设备可用工序关系
        for item in snap.get("missing_available_procedures") or []:
            existing_rows = item.get("relation_ids") or []
            desired_ids = item.get("desired_ids") or []
            if existing_rows:
                # 关系由 deviceId 唯一维护；优先使用已有记录。
                for row in snap.get("_internal", {}).get("available_rows") or []:
                    if _text(row.get("deviceId")) == item["device_id"] and _text(row.get("deleteInd", "0")) == "0":
                        payload = copy.deepcopy(row)
                        ids = set(item.get("existing_ids") or [])
                        if item.get("replace"):
                            ids = set(desired_ids)
                        else:
                            ids.update(desired_ids)
                        payload["procedureIds"] = ",".join(sorted(ids))
                        payload["enableInd"] = 1
                        self._data("PUT", "/main-data/device-available-procedure-associated-definition", payload)
                        break
                if len(existing_rows) > 1:
                    # 多行关系属于异常，保留第一行并停用其余行。
                    for rid in existing_rows[1:]:
                        for row in snap.get("_internal", {}).get("available_rows") or []:
                            if _text(row.get("id")) == rid:
                                payload = copy.deepcopy(row)
                                payload["enableInd"] = 0
                                self._data("PUT", "/main-data/device-available-procedure-associated-definition", payload)
                                break
            else:
                self._data("POST", "/main-data/device-available-procedure-associated-definition", {
                    "deviceId": item["device_id"], "procedureIds": ",".join(desired_ids),
                    "enableInd": 1, "deleteInd": "0",
                })

        # 5) 产品设备工序约束
        for item in snap.get("missing_constraints") or []:
            self._data("POST", "/plan/product-device-procedure-constraint", {
                "productId": snap["product_id"], "deviceId": item["device_id"],
                "procedureId": item["procedure_id"], "deviceSort": item["device_sort"],
                "productSeriesId": _text((snap.get("_internal", {}).get("product") or {}).get("productSeriesId") or spec.get("product_series")),
                "deviceTypeId": item.get("device_type_id"),
                "enableInd": 1, "extension": {},
            })
        for item in snap.get("extra_constraints_to_disable") or []:
            payload = copy.deepcopy(item["row"])
            payload["enableInd"] = 0
            self._data("PUT", "/plan/product-device-procedure-constraint", payload)
        if fix_conflicts:
            # 同 product+procedure+device 的排序/设备分类冲突，允许更新本计划拥有的记录。
            for row in snap.get("_internal", {}).get("constraint_rows") or []:
                if int(row.get("enableInd") or 0) != 1:
                    continue
                for info in snap.get("_internal", {}).get("device_infos") or []:
                    if _text(info.get("id")) != _text(row.get("deviceId")):
                        continue
                    for mapping in info.get("mappings") or []:
                        if mapping["procedure_id"] != _text(row.get("procedureId")):
                            continue
                        if int(row.get("deviceSort") or 0) != int(mapping["device_sort"]) or _text(row.get("deviceTypeId")) != _text(info.get("type_id")):
                            payload = copy.deepcopy(row)
                            payload["deviceSort"] = int(mapping["device_sort"])
                            payload["deviceTypeId"] = info.get("type_id")
                            payload["enableInd"] = 1
                            self._data("PUT", "/plan/product-device-procedure-constraint", payload)
                            self._mark_owned("constraint", row.get("id"), ctx)

        # 6) 标准节拍
        for item in snap.get("missing_beats") or []:
            product_raw = snap.get("_internal", {}).get("product") or {}
            ext = copy.deepcopy(product_raw.get("extension") or {})
            payload = {
                "enableInd": 1 if item.get("enabled", True) else 0,
                "productId": snap["product_id"], "procedureId": item["procedure_id"],
                "deviceTypeId": item["device_type_id"], "deviceId": item["device_id"],
                "mouldCategoryId": item.get("mould_category_id") or "-1",
                "mouldId": item.get("mould_id") or "-1",
                "unitType": int(item.get("unit_type") or 0),
                "standardBeatValue": item["standard_beat_value"],
                "extension": {
                    "chartCode": product_raw.get("chartCode") or "",
                    "productVersion": ext.get("productVersion") or ext.get("extension01") or "",
                    "personBeatUnit": "s", "personBeatValue": 0,
                },
            }
            self._data("POST", "/main-data/standard-beat-setting", payload)
        if fix_conflicts:
            for row in snap.get("_internal", {}).get("beat_rows") or []:
                for proc in snap.get("_internal", {}).get("procedures") or []:
                    if proc["procedure_id"] != _text(row.get("procedureId")):
                        continue
                    raw_val = proc.get("standard_beat_seconds")
                    if raw_val is None or _number(raw_val, 0) <= 0 or not proc.get("standard_beat_enabled"):
                        continue
                    mode = _text(spec.get("standard_beat_mode") or "device_type").lower()
                    row_is_type_beat = _text(row.get("deviceId")) == "-1"
                    desired_row = False
                    if mode in ("device_type", "both") and row_is_type_beat and _text(row.get("deviceTypeId")):
                        desired_row = True
                    if mode in ("device", "both") and not row_is_type_beat:
                        for info in snap.get("_internal", {}).get("device_infos") or []:
                            if _text(info.get("id")) == _text(row.get("deviceId")) and proc["procedure_id"] in (info.get("procedures") or set()):
                                desired_row = True
                                break
                    if desired_row and (abs(_number(row.get("standardBeatValue"), 0) - _number(raw_val, 0)) > 1e-6 or int(row.get("enableInd") or 0) != 1):
                        payload = copy.deepcopy(row)
                        payload["standardBeatValue"] = _number(raw_val, 0)
                        payload["enableInd"] = 1
                        self._data("PUT", "/main-data/standard-beat-setting", payload)
                        self._mark_owned("standard_beat", row.get("id"), ctx)

        # 7) 工序周期及合格率
        product_raw = snap.get("_internal", {}).get("product") or {}
        for item in snap.get("missing_period_pass") or []:
            self._data("POST", "/plan/procedure-period-pass-constraint", {
                "enableInd": 1, "productId": snap["product_id"],
                "workstationRouteId": snap["route_id"], "procedureId": item["procedure_id"],
                "passRate": item["pass_rate"], "productionLeadTimed": item["lead_time_hours"],
                "productSeriesId": _text(product_raw.get("productSeriesId") or spec.get("product_series")),
            })
        if fix_conflicts:
            for row in snap.get("_internal", {}).get("period_rows") or []:
                for proc in snap.get("_internal", {}).get("procedures") or []:
                    if proc["procedure_id"] != _text(row.get("procedureId")):
                        continue
                    if (_number(row.get("passRate"), 0) != _number(proc.get("pass_rate"), 0)
                            or _number(row.get("productionLeadTimed"), 0) != _number(proc.get("lead_time_hours"), 0)
                            or int(row.get("enableInd") or 0) != 1):
                        payload = copy.deepcopy(row)
                        payload.update({
                            "passRate": proc.get("pass_rate"),
                            "productionLeadTimed": proc.get("lead_time_hours"),
                            "enableInd": 1,
                        })
                        self._data("PUT", "/plan/procedure-period-pass-constraint", payload)
                        self._mark_owned("period_pass", row.get("id"), ctx)

        final = self._resource_snapshot(spec, ctx, include_internal=False)
        if final.get("conflicts") or final.get("has_missing"):
            problems = list(final.get("conflicts") or [])
            for key in ("missing_devices", "missing_station_relations", "missing_available_procedures",
                        "missing_constraints", "missing_beats", "missing_period_pass"):
                if final.get(key):
                    problems.append("{} 条 {}".format(len(final[key]), key))
            raise AdapterError("补齐资源预排关联关系后仍不完整: {}".format("; ".join(problems)))
        self._mark_owned("resource_config", final["id"], ctx)
        return final

    def _create_resource_config(self, spec: dict, ctx: dict) -> dict:
        return self._apply_resource_changes(spec, ctx, fix_conflicts=False)

    def _update_resource_config(self, record: dict, spec: dict, ctx: dict) -> dict:
        return self._apply_resource_changes(spec, ctx, fix_conflicts=True)

    def _verify_resource_config(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        try:
            snap = self._resource_snapshot(spec, ctx, include_internal=False)
        except AdapterError as exc:
            return [str(exc)]
        issues = list(snap.get("conflicts") or [])
        for key in ("missing_devices", "missing_station_relations", "missing_available_procedures",
                    "missing_constraints", "missing_beats", "missing_period_pass", "extra_constraints_to_disable"):
            if snap.get(key):
                issues.append("{} 条 {}".format(len(snap[key]), key))
        return issues

    # ---------------- monthly_plan.ensure / adjust ----------------
    def _get_suborder(self, sub_order_no: str):
        if not _text(sub_order_no):
            return None
        rows = self._page("/plan/plan-sub-order-main/page", {"subProductionOrder": sub_order_no}, page_size=50)
        matches = [x for x in rows if _text(x.get("subProductionOrder")) == sub_order_no and _text(x.get("deleteInd", "0")) == "0"]
        if not matches:
            rows = self._page("/plan/plan-sub-order-main/page", {"subProductionOrderList": [sub_order_no]}, page_size=50)
            matches = [x for x in rows if _text(x.get("subProductionOrder")) == sub_order_no and _text(x.get("deleteInd", "0")) == "0"]
        if len(matches) > 1:
            raise AdapterError("存在多条同分单号记录: {}".format(sub_order_no))
        return matches[0] if matches else None

    def _get_monthly_plans(self, sub_order_id: str) -> list[dict]:
        rows = self._page("/plan/monthlyProcedurePlan/page", {"subOrderIdIn": [sub_order_id]}, page_size=2000)
        rows = [x for x in rows if _text(x.get("deleteInd", "0")) == "0" and _text(x.get("subOrderId")) in ("", sub_order_id)]
        rows.sort(key=lambda x: int(x.get("procedureSort") or 0))
        return rows

    def _monthly_targets(self, spec: dict, plans: list[dict]) -> dict:
        targets = {}
        for plan in plans:
            targets[_text(plan.get("id"))] = {
                "quantity": _number(plan.get("planScheduleNum"), 0),
                "start": _to_ms(plan.get("theoryStartTime")),
                "finish": _to_ms(plan.get("theoryFinishTime")),
            }
        apply_defaults = _flag(spec.get("apply_defaults"), False)
        if apply_defaults:
            default_qty = spec.get("default_quantity")
            if default_qty not in (None, "") and _number(default_qty, 0, "default_quantity") > 0:
                qty = _number(default_qty, 0, "default_quantity")
                for key in targets:
                    targets[key]["quantity"] = qty
            window_start = _to_ms(spec.get("window_start"))
            if window_start:
                stagger = int(spec.get("stagger_days") if spec.get("stagger_days") is not None else 1)
                duration = int(spec.get("duration_days") if spec.get("duration_days") is not None else 3)
                for idx, plan in enumerate(plans):
                    start = int(window_start) + idx * stagger * DAY_MS
                    targets[_text(plan.get("id"))]["start"] = str(start)
                    targets[_text(plan.get("id"))]["finish"] = str(start + duration * DAY_MS)
        overrides = spec.get("procedures") or []
        for raw in overrides:
            if not isinstance(raw, dict):
                raise AdapterError("monthly_plan.procedures 每项应为对象")
            matched = None
            if raw.get("procedure") is not None:
                proc = self._resolve_procedure(raw.get("procedure"), required=True)
                pid = _text(proc.get("id"))
                for plan in plans:
                    if _text(plan.get("procedureId")) == pid:
                        matched = plan
                        break
            elif raw.get("procedure_sort") is not None:
                sort_no = int(raw.get("procedure_sort"))
                for plan in plans:
                    if int(plan.get("procedureSort") or 0) == sort_no:
                        matched = plan
                        break
            if not matched:
                raise AdapterError("月度工序计划覆盖项未匹配到工序: {!r}".format(raw.get("procedure") or raw.get("procedure_sort")))
            key = _text(matched.get("id"))
            if raw.get("quantity") is not None or raw.get("plan_schedule_num") is not None:
                targets[key]["quantity"] = _number(raw.get("quantity", raw.get("plan_schedule_num")), 0)
            start = raw.get("theory_start_time", raw.get("window_start"))
            finish = raw.get("theory_finish_time", raw.get("window_end"))
            if start is not None and _to_ms(start):
                targets[key]["start"] = _to_ms(start)
                if finish is None and raw.get("duration_days") is not None:
                    targets[key]["finish"] = str(int(_to_ms(start)) + int(raw.get("duration_days")) * DAY_MS)
            if finish is not None and _to_ms(finish):
                targets[key]["finish"] = _to_ms(finish)
        sub_target = {}
        if spec.get("quantity") not in (None, "") and _number(spec.get("quantity"), 0) > 0:
            sub_target["quantity"] = _number(spec.get("quantity"), 0)
        if spec.get("start_time") not in (None, ""):
            sub_target["start"] = _to_ms(spec.get("start_time"))
        if spec.get("end_time") not in (None, ""):
            sub_target["end"] = _to_ms(spec.get("end_time"))
        return {"plans": targets, "suborder": sub_target}

    def _monthly_plan_record(self, spec: dict, ctx: dict, sub: dict, plans: list[dict], *, route_detail_count: int | None = None) -> dict:
        targets = self._monthly_targets(spec, plans)
        conflicts: list[str] = []
        if _flag(spec.get("split"), True) and not plans and (route_detail_count is None or route_detail_count > 0):
            conflicts.append("尚未拆分工序计划")
        if route_detail_count is not None and plans and len(plans) < route_detail_count:
            conflicts.append("月度工序计划数量不足: 期望至少 {} 条，实际 {} 条".format(route_detail_count, len(plans)))
        if spec.get("quantity") not in (None, "") and _number(spec.get("quantity"), 0) > 0:
            want_qty = _number(spec.get("quantity"), 0)
            if abs(_number(sub.get("subOrderNum"), 0) - want_qty) > 1e-6:
                conflicts.append("分单数量不一致: 期望 {} 实际 {}".format(want_qty, sub.get("subOrderNum")))
        for key, field, label in (("start_time", "startTime", "分单开工时间"), ("end_time", "endTime", "分单完工时间")):
            want = _to_ms(spec.get(key))
            if want and _text(sub.get(field)) != want:
                conflicts.append("{}不一致".format(label))
        for plan in plans:
            target = targets["plans"].get(_text(plan.get("id")))
            if not target:
                continue
            if abs(_number(plan.get("planScheduleNum"), 0) - _number(target.get("quantity"), 0)) > 1e-6:
                conflicts.append("工序 {} 作业计划数量不一致".format(plan.get("procedureName") or plan.get("procedureId")))
            if _text(plan.get("theoryStartTime")) != _text(target.get("start")):
                conflicts.append("工序 {} 理论开工时间不一致".format(plan.get("procedureName") or plan.get("procedureId")))
            if _text(plan.get("theoryFinishTime")) != _text(target.get("finish")):
                conflicts.append("工序 {} 理论完工时间不一致".format(plan.get("procedureName") or plan.get("procedureId")))
        public_plans = []
        for plan in plans:
            public_plans.append({
                "id": _text(plan.get("id")),
                "procedure_id": _text(plan.get("procedureId")),
                "procedure_name": plan.get("procedureName") or "",
                "procedure_sort": int(plan.get("procedureSort") or 0),
                "quantity": _number(plan.get("planScheduleNum"), 0),
                "theory_start_time": _text(plan.get("theoryStartTime")),
                "theory_finish_time": _text(plan.get("theoryFinishTime")),
                "pre_scheduled_ind": int(plan.get("preScheduledInd") or 0),
                "raw": copy.deepcopy(plan),
            })
        record = {
            "id": _text(sub.get("id")),
            "sub_order_id": _text(sub.get("id")),
            "sub_order_no": _text(sub.get("subProductionOrder")),
            "product_id": _text(sub.get("productId")),
            "route_id": _text(sub.get("workstationRouteId")),
            "quantity": _number(sub.get("subOrderNum"), 0),
            "start_time": _text(sub.get("startTime")),
            "end_time": _text(sub.get("endTime")),
            "monthly_plan_ids": [_text(x.get("id")) for x in plans],
            "monthly_plans": public_plans,
            "conflicts": conflicts,
            "targets": targets,
        }
        return self._attach_owner(record, "monthly_plan", sub.get("id"))

    def _expected_monthly_plan_count(self, route_id: str) -> int:
        # 大富当前拆分行为：生产类型=1（外协）的路线明细不生成月度工序计划。
        return sum(1 for d in self._route_details(route_id) if int(d.get("produceType") or 0) != 1)

    def _find_monthly_plan(self, spec: dict, ctx: dict) -> list[dict]:
        sub = self._get_suborder(spec.get("sub_order_no"))
        if not sub:
            return []
        plans = self._get_monthly_plans(_text(sub.get("id")))
        route_detail_count = None
        route_ref = spec.get("route") or sub.get("workstationRouteId")
        if route_ref:
            try:
                route_id = self._route_id_from_ref(route_ref)
                route_detail_count = self._expected_monthly_plan_count(route_id)
            except AdapterError:
                pass
        return [self._monthly_plan_record(spec, ctx, sub, plans, route_detail_count=route_detail_count)]

    def _compare_monthly_plan(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        return list(record.get("conflicts") or [])

    def _create_suborder(self, spec: dict, ctx: dict) -> dict:
        sub_order_no = _text(spec.get("sub_order_no"))
        if not sub_order_no:
            raise AdapterError("monthly_plan.ensure 需要 sub_order_no")
        seed = None
        if _text(spec.get("seed_sub_order")):
            seed = self._get_suborder(_text(spec.get("seed_sub_order")))
            if not seed:
                raise AdapterError("复制种子分单不存在: {}".format(spec.get("seed_sub_order")))
        product_ref = spec.get("product") or (seed.get("productId") if seed else None)
        if not product_ref:
            raise AdapterError("创建分单需要 product（或 seed_sub_order）")
        product = self._resolve_product(product_ref, required=True)
        product_id = _text(product.get("id"))
        route_ref = spec.get("route") or (seed.get("workstationRouteId") if seed else None)
        if not route_ref:
            raise AdapterError("创建分单需要 route（或 seed_sub_order）")
        route_id = self._route_id_from_ref(route_ref)
        location_ref = spec.get("location") or (seed.get("locationId") if seed else None) or self.defaults.get("location")
        if not location_ref:
            raise AdapterError("创建分单需要 location（或 seed_sub_order，或在 profile.config.defaults.location 配置默认地点）")
        location = self._resolve_location(location_ref, required=True)
        location_id = _text(location.get("id"))
        quantity = spec.get("quantity")
        if quantity in (None, "") and seed:
            quantity = seed.get("subOrderNum")
        if quantity in (None, ""):
            raise AdapterError("创建分单需要 quantity（或 seed_sub_order）")
        quantity = _number(quantity, 0)
        start = _to_ms(spec.get("start_time") or (seed.get("startTime") if seed else None))
        end = _to_ms(spec.get("end_time") or (seed.get("endTime") if seed else None))
        if not start or not end:
            raise AdapterError("创建分单需要 start_time 和 end_time（或 seed_sub_order）")
        product_raw = self._resolve_product({"id": product_id}, required=True)
        extension = {}
        if seed:
            extension.update(copy.deepcopy(seed.get("extension") or {}))
        product_ext = product_raw.get("extension") or {}
        extension.update({
            "productCode": product_raw.get("productCode") or "",
            "productVersion": product_ext.get("productVersion") or product_ext.get("extension01") or "",
            "productStandard": product_raw.get("productStandard") or "",
            "chartCode": product_raw.get("chartCode") or "",
            "splitStatus": "未拆分",
        })
        payload = {
            "productionOrder": spec.get("production_order") or (seed.get("productionOrder") if seed else sub_order_no),
            "enableInd": 1,
            "locationId": location_id,
            "subOrderNum": str(quantity),
            "productId": product_id,
            "subProductionOrder": sub_order_no,
            "status": 1,
            "rework": 0,
            "startTime": start,
            "endTime": end,
            "workstationRouteId": route_id,
            "auditInd": 0,
            "closeInd": 0,
            "issueInd": 0,
            "procedurePlanInd": 0,
            "dispatchInd": 0,
            "completedInd": 0,
            "splitLevel": 0,
            "extension": extension,
        }
        data = self._data("POST", "/plan/plan-sub-order-main", payload)
        sub_id = _text(data.get("id")) if isinstance(data, dict) else _text(data)
        sub = self._get_suborder(sub_order_no)
        if not sub and not sub_id:
            raise AdapterError("分单创建成功但未能回读: {}".format(sub_order_no))
        if not sub and sub_id:
            rows = self._page("/plan/plan-sub-order-main/page", {"id": sub_id}, page_size=20)
            sub = self._pick(rows, {"id": sub_id}, ("id",), "分单", required=True)
        sub_id = _text(sub.get("id"))
        self._mark_owned("monthly_plan", sub_id, ctx)
        expected_count = self._expected_monthly_plan_count(route_id)
        if _flag(spec.get("split"), True):
            plans = self._get_monthly_plans(sub_id)
            if expected_count > 0 and not plans:
                self._data("POST", "/plan/monthlyProcedurePlanSplit/split", {"subOrderIdList": [sub_id]})
            if expected_count > 0 and len(plans) < expected_count:
                timeout = float(self.config.get("split_timeout_seconds") or 45)
                deadline = time.time() + timeout
                while time.time() < deadline:
                    try:
                        plans = self._get_monthly_plans(sub_id)
                    except AdapterError:
                        plans = []
                    if len(plans) >= expected_count:
                        break
                    time.sleep(float(self.config.get("split_poll_seconds") or 1))
                if len(plans) < expected_count:
                    raise AdapterError("拆分工序计划未完整生成: 期望 {} 条（不含外协），实际 {} 条".format(expected_count, len(plans)))
        self._apply_monthly_targets(spec, sub_id, ctx)
        sub = self._get_suborder(sub_order_no)
        plans = self._get_monthly_plans(_text(sub.get("id")))
        return self._monthly_plan_record(spec, ctx, sub, plans, route_detail_count=expected_count)

    def _apply_monthly_targets(self, spec: dict, sub_id: str, ctx: dict) -> None:
        sub = None
        rows = self._page("/plan/plan-sub-order-main/page", {"id": sub_id}, page_size=20)
        for row in rows:
            if _text(row.get("id")) == _text(sub_id):
                sub = row
                break
        if not sub:
            raise AdapterError("分单不存在: {}".format(sub_id))
        plans = self._get_monthly_plans(sub_id)
        targets = self._monthly_targets(spec, plans)
        for plan in plans:
            target = targets["plans"].get(_text(plan.get("id")))
            if not target:
                continue
            qty_changed = abs(_number(plan.get("planScheduleNum"), 0) - _number(target.get("quantity"), 0)) > 1e-6
            start_changed = _text(plan.get("theoryStartTime")) != _text(target.get("start"))
            finish_changed = _text(plan.get("theoryFinishTime")) != _text(target.get("finish"))
            if (qty_changed or start_changed or finish_changed) and int(plan.get("preScheduledInd") or 0) != 0:
                raise AdapterError("工序 {} 已预排，需先清理日计划后再调整数量或理论时间".format(plan.get("procedureName") or plan.get("procedureId")))
            if qty_changed or start_changed or finish_changed:
                payload = copy.deepcopy(plan)
                if qty_changed:
                    payload["planScheduleNum"] = target.get("quantity")
                if start_changed:
                    payload["theoryStartTime"] = _text(target.get("start"))
                if finish_changed:
                    payload["theoryFinishTime"] = _text(target.get("finish"))
                self._data("PUT", "/plan/monthlyProcedurePlan", payload)
        sub_target = targets.get("suborder") or {}
        changed = False
        payload = copy.deepcopy(sub)
        if sub_target.get("quantity") is not None and abs(_number(sub.get("subOrderNum"), 0) - _number(sub_target.get("quantity"), 0)) > 1e-6:
            payload["subOrderNum"] = str(sub_target.get("quantity"))
            changed = True
        if sub_target.get("start") and _text(sub.get("startTime")) != _text(sub_target.get("start")):
            payload["startTime"] = _text(sub_target.get("start"))
            changed = True
        if sub_target.get("end") and _text(sub.get("endTime")) != _text(sub_target.get("end")):
            payload["endTime"] = _text(sub_target.get("end"))
            changed = True
        if changed:
            self._data("PUT", "/plan/plan-sub-order-main", payload)

    def _update_monthly_plan(self, record: dict, spec: dict, ctx: dict) -> dict:
        sub_id = _text(record.get("sub_order_id") or record.get("id"))
        sub = None
        for row in self._page("/plan/plan-sub-order-main/page", {"id": sub_id}, page_size=20):
            if _text(row.get("id")) == _text(sub_id):
                sub = row
                break
        if not sub:
            raise AdapterError("分单不存在: {}".format(sub_id))
        plans = self._get_monthly_plans(sub_id)
        expected_count = self._expected_monthly_plan_count(_text(sub.get("workstationRouteId")))
        if _flag(spec.get("split"), True) and expected_count > 0 and not plans:
            self._data("POST", "/plan/monthlyProcedurePlanSplit/split", {"subOrderIdList": [sub_id]})
            deadline = time.time() + float(self.config.get("split_timeout_seconds") or 45)
            while time.time() < deadline:
                try:
                    plans = self._get_monthly_plans(sub_id)
                except AdapterError:
                    plans = []
                if plans:
                    break
                time.sleep(float(self.config.get("split_poll_seconds") or 1))
        self._apply_monthly_targets(spec, sub_id, ctx)
        sub = None
        for row in self._page("/plan/plan-sub-order-main/page", {"id": sub_id}, page_size=20):
            if _text(row.get("id")) == _text(sub_id):
                sub = row
                break
        plans = self._get_monthly_plans(sub_id)
        return self._monthly_plan_record(spec, ctx, sub, plans, route_detail_count=expected_count)

    def _adjust_monthly_plan(self, spec: dict, ctx: dict) -> dict:
        sub = self._get_suborder(spec.get("sub_order_no"))
        if not sub:
            raise AdapterError("要调整的分单不存在: {}".format(spec.get("sub_order_no")))
        sub_id = _text(sub.get("id"))
        plans = self._get_monthly_plans(sub_id)
        if not plans:
            raise AdapterError("分单 {} 尚未拆分工序计划，无法调整月度计划".format(spec.get("sub_order_no")))
        self._apply_monthly_targets(spec, sub_id, ctx)
        sub = self._get_suborder(spec.get("sub_order_no"))
        plans = self._get_monthly_plans(sub_id)
        return self._monthly_plan_record(spec, ctx, sub, plans)

    def _verify_monthly_plan(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        sub = self._get_suborder(record.get("sub_order_no") or spec.get("sub_order_no"))
        if not sub:
            return ["分单不存在: {}".format(record.get("sub_order_no") or spec.get("sub_order_no"))]
        plans = self._get_monthly_plans(_text(sub.get("id")))
        expected = self._expected_monthly_plan_count(_text(sub.get("workstationRouteId")))
        current = self._monthly_plan_record(spec, ctx, sub, plans, route_detail_count=expected)
        return list(current.get("conflicts") or [])

    # ---------------- resource_pre_schedule.run ----------------
    def _run_resource_pre_schedule(self, spec: dict, ctx: dict) -> dict:
        ids = [str(x) for x in (spec.get("monthly_plan_ids") or []) if _text(x)]
        sub_order = _text(spec.get("sub_order"))
        if not ids and sub_order:
            sub = self._get_suborder(sub_order)
            if not sub:
                raise AdapterError("分单不存在: {}".format(sub_order))
            ids = [_text(x.get("id")) for x in self._get_monthly_plans(_text(sub.get("id")))]
        if not ids:
            raise AdapterError("resource_pre_schedule.run 需要 monthly_plan_ids 或 sub_order")
        if not sub_order:
            rows = self._page("/plan/monthlyProcedurePlan/page", {"idIn": ids}, page_size=2000)
            for row in rows:
                if _text(row.get("subProductionOrder")):
                    sub_order = _text(row.get("subProductionOrder"))
                    break
        submit = self._data("POST", "/plan/monthlyProcedurePlanResourcePreSchedule/async/submit", {"idList": ids})
        task_id = submit.get("taskId") if isinstance(submit, dict) else submit
        if task_id in (None, ""):
            raise AdapterError("资源预排提交成功但未返回 taskId: {}".format(submit))
        timeout = float(spec.get("timeout_seconds") or 600)
        interval = float(spec.get("poll_interval_seconds") or self.config.get("poll_interval_seconds") or 2)
        started = time.time()
        detail = {}
        while time.time() - started <= timeout:
            body = self._data("POST", "/plan/monthlyProcedurePlanResourcePreSchedule/async/detail", {"taskId": task_id})
            detail = body if isinstance(body, dict) else {}
            if detail.get("finished"):
                break
            time.sleep(interval)
        if not detail.get("finished"):
            raise AdapterError("资源预排任务 {} 在 {} 秒内未结束".format(task_id, timeout))
        details = []
        if sub_order:
            rows = self._page("/plan/plan-detail/page", {"queryType": 1, "subNumList": [sub_order]}, page_size=3000)
            details = [x for x in rows if _text(x.get("subNum")) in ("", sub_order)]
        failures = []
        if sub_order:
            try:
                rows = self._page("/plan/monthlyProcedurePlanScheduleFailRecord/page", {
                    "subProductionOrderIn": [sub_order], "queryConditionType": 1,
                    "queryStartTime": "0", "queryEndTime": "4102444800000",
                }, page_size=2000)
                failures = [x for x in rows if _text(x.get("subProductionOrder")) in ("", sub_order)]
            except AdapterError:
                rows = self._page("/plan/monthlyProcedurePlanScheduleFailRecord/page", {"page": 1, "size": 2000}, page_size=2000)
                failures = [x for x in rows if _text(x.get("subProductionOrder")) == sub_order]
        record = {
            "id": str(task_id),
            "task_id": task_id,
            "status": detail.get("status"),
            "status_name": detail.get("statusName") or "",
            "finished": bool(detail.get("finished")),
            "message": detail.get("message") or "",
            "fail_message": detail.get("failMessage") or "",
            "elapsed_ms": int((time.time() - started) * 1000),
            "monthly_plan_count": len(ids),
            "detail_count": len(details),
            "failure_count": len(failures),
            "details": copy.deepcopy(details),
            "failures": copy.deepcopy(failures),
        }
        return record

    def _verify_resource_pre_schedule(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        task_id = record.get("task_id") or record.get("id")
        if task_id in (None, ""):
            return ["缺少资源预排任务 ID"]
        try:
            detail = self._data("POST", "/plan/monthlyProcedurePlanResourcePreSchedule/async/detail", {"taskId": task_id})
        except AdapterError as exc:
            return [str(exc)]
        issues = []
        if not isinstance(detail, dict) or not detail.get("finished"):
            issues.append("资源预排任务尚未结束")
        if _flag(spec.get("require_success"), False) and str((detail or {}).get("status")) != "3":
            issues.append("资源预排任务未成功: {}".format((detail or {}).get("failMessage") or (detail or {}).get("statusName") or ""))
        return issues

    # ---------------- EnvironmentAdapter contract ----------------
    def capabilities(self) -> set[str]:
        return set(CAPABILITIES)

    def environment_snapshot(self) -> dict:
        return {
            "adapter": self.name,
            "base_url": _text(self.config.get("base_url")),
            "defaults": copy.deepcopy(self.defaults),
        }

    def find(self, capability: str, spec: dict, context: dict | None = None) -> list[dict]:
        ctx = context or {}
        if capability == "product.ensure":
            return self._find_product(spec, ctx)
        if capability == "procedure.ensure":
            return self._find_procedure(spec, ctx)
        if capability == "process_route.ensure":
            return self._find_process_route(spec, ctx)
        if capability == "product_bom.ensure":
            return self._find_bom(spec, ctx, process=False)
        if capability == "process_bom.ensure":
            return self._find_bom(spec, ctx, process=True)
        if capability == "resource_config.ensure":
            return self._find_resource_config(spec, ctx)
        if capability == "monthly_plan.ensure":
            return self._find_monthly_plan(spec, ctx)
        if capability in ("process_route.approve", "monthly_plan.adjust", "resource_pre_schedule.run"):
            return []
        raise AdapterError("DafuAdapter 不支持能力: {}".format(capability))

    def compare(self, capability: str, record: dict, spec: dict, context: dict | None = None) -> list[str]:
        ctx = context or {}
        if capability == "product.ensure":
            return self._compare_product(record, spec, ctx)
        if capability == "procedure.ensure":
            return self._procedure_conflicts(record, spec)
        if capability == "process_route.ensure":
            return self._compare_process_route(record, spec, ctx)
        if capability == "product_bom.ensure":
            return self._compare_bom(record, spec, ctx, process=False)
        if capability == "process_bom.ensure":
            return self._compare_bom(record, spec, ctx, process=True)
        if capability == "resource_config.ensure":
            return self._compare_resource_config(record, spec, ctx)
        if capability == "monthly_plan.ensure":
            return self._compare_monthly_plan(record, spec, ctx)
        return []

    def create(self, capability: str, spec: dict, context: dict | None = None) -> dict:
        ctx = context or {}
        if capability == "product.ensure":
            return self._create_product(spec, ctx)
        if capability == "procedure.ensure":
            return self._create_procedure(spec, ctx)
        if capability == "process_route.ensure":
            return self._create_process_route(spec, ctx)
        if capability == "product_bom.ensure":
            return self._create_bom(spec, ctx, process=False)
        if capability == "process_bom.ensure":
            return self._create_bom(spec, ctx, process=True)
        if capability == "resource_config.ensure":
            return self._create_resource_config(spec, ctx)
        if capability == "monthly_plan.ensure":
            return self._create_suborder(spec, ctx)
        raise AdapterError("DafuAdapter 不支持创建能力: {}".format(capability))

    def update(self, capability: str, record: dict, spec: dict, context: dict | None = None) -> dict:
        ctx = context or {}
        if capability == "product.ensure":
            return self._update_product(record, spec, ctx)
        if capability == "procedure.ensure":
            return self._update_procedure(record, spec, ctx)
        if capability == "process_route.ensure":
            return self._update_process_route(record, spec, ctx)
        if capability == "product_bom.ensure":
            return self._update_bom(record, spec, ctx, process=False)
        if capability == "process_bom.ensure":
            return self._update_bom(record, spec, ctx, process=True)
        if capability == "resource_config.ensure":
            return self._update_resource_config(record, spec, ctx)
        if capability == "monthly_plan.ensure":
            return self._update_monthly_plan(record, spec, ctx)
        raise AdapterError("DafuAdapter 不支持更新能力: {}".format(capability))

    def transition(self, capability: str, spec: dict, context: dict | None = None) -> dict:
        ctx = context or {}
        if capability == "process_route.approve":
            return self._approve_process_route(spec, ctx)
        if capability == "monthly_plan.adjust":
            return self._adjust_monthly_plan(spec, ctx)
        if capability == "resource_pre_schedule.run":
            return self._run_resource_pre_schedule(spec, ctx)
        raise AdapterError("DafuAdapter 不支持流转能力: {}".format(capability))

    def verify(self, capability: str, record: dict, spec: dict, context: dict | None = None) -> list[str]:
        ctx = context or {}
        if capability == "product.ensure":
            return self._verify_product(record, spec, ctx)
        if capability == "procedure.ensure":
            return self._verify_procedure(record, spec, ctx)
        if capability == "process_route.ensure":
            return self._verify_process_route(record, spec, ctx)
        if capability == "process_route.approve":
            return self._verify_process_route_approve(record, spec, ctx)
        if capability == "product_bom.ensure":
            return self._verify_bom(record, spec, ctx, process=False)
        if capability == "process_bom.ensure":
            return self._verify_bom(record, spec, ctx, process=True)
        if capability == "resource_config.ensure":
            return self._verify_resource_config(record, spec, ctx)
        if capability == "monthly_plan.ensure":
            return self._verify_monthly_plan(record, spec, ctx)
        if capability == "monthly_plan.adjust":
            return self._verify_monthly_plan(record, spec, ctx)
        if capability == "resource_pre_schedule.run":
            return self._verify_resource_pre_schedule(record, spec, ctx)
        return []

    def cleanup(self, capability: str, record: dict, context: dict | None = None) -> dict:
        return {
            "status": "retained",
            "reason": "大富环境对象存在跨产品、BOM、计划引用，适配器默认保留，不自动删除主数据或排产记录。",
        }
