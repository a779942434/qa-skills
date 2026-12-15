# -*- coding: utf-8 -*-
"""航材环境适配器：把航材熔铸造数链路固化为可复用 capability。

适配器只处理“航材环境里如何查找/创建/校验数据”，名称、依赖、复核、幂等、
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
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from ..errors import AdapterError
from .base import EnvironmentAdapter

TZ = timezone(timedelta(hours=8))
DAY_MS = 86400000
END_MS = "4102444800000"  # 2100-01-01，工艺路线默认有效期终点

CAPABILITIES = {
    "product.ensure",
    "procedure.ensure",
    "device.ensure",
    "process_route.ensure",
    "process_route.approve",
    "product_device_procedure_constraint.ensure",
    "alloy_contamination_rule.ensure",
    "alloy_contamination_rule.approve",
    "wash_product_definition.ensure",
    "crucible_ledger.ensure",
    "production_sub_order.ensure",
    "furnace_plan.ensure",
    "furnace_batch_plan.push",
    "furnace_heat_plan.push",
    "furnace_heat_plan.add_wash",
    "furnace_heat_plan.audit",
    "order_plan.ensure",
    "outsourced_process_plan.ensure",
}

PRIORITY_MAP = {"特急": 0, "加急": 1, "普通": 2, "0": 0, "1": 1, "2": 2}
WASH_TYPE_MAP = {
    "专用洗炉料": 0, "专用": 0, "0": 0, "special": 0,
    "通用洗炉料": 1, "通用": 1, "1": 1, "general": 1,
    "料头重熔": 2, "重熔": 2, "2": 2, "remelt": 2,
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


def _int(value, default=0, field="整数"):
    num = _number(value, default, field)
    try:
        return int(num)
    except Exception as exc:
        raise AdapterError("{}必须为整数: {!r}".format(field, value)) from exc


def _to_ms(value, *, default=None):
    """把毫秒/秒时间戳或 ISO/本地时间字符串统一成接口使用的毫秒字符串。"""
    if value is None or value == "":
        return default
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
            raise AdapterError(
                "时间格式无法识别: {!r}（支持毫秒时间戳或 YYYY-MM-DD HH:MM:SS）".format(value)
            ) from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return str(int(dt.timestamp() * 1000))


def _produce_type(value) -> int:
    if value is None or value == "":
        return 0
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    text = str(value).strip().lower()
    if text in ("0", "自制", "自产", "self"):
        return 0
    if text in ("1", "外协", "委外", "outsource"):
        return 1
    raise AdapterError("生产类型只支持 0/自制 或 1/外协: {!r}".format(value))


def _priority(value, default=2) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        num = int(value)
        if num not in (0, 1, 2):
            raise AdapterError("优先级只支持 0/1/2: {!r}".format(value))
        return num
    text = str(value).strip()
    if text in PRIORITY_MAP:
        return PRIORITY_MAP[text]
    raise AdapterError("优先级只支持 特急/加急/普通 或 0/1/2: {!r}".format(value))


def _wash_type(value, default=0) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        num = int(value)
        if num in (0, 1, 2):
            return num
    text = str(value).strip()
    if text in WASH_TYPE_MAP:
        return WASH_TYPE_MAP[text]
    raise AdapterError("洗炉料类型只支持 专用洗炉料/通用洗炉料/料头重熔: {!r}".format(value))


def _alloy_priority(value, default=0) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        num = int(value)
        if num in (0, 1):
            return num
    text = str(value).strip().lower()
    if text in ("0", "高", "high"):
        return 0
    if text in ("1", "低", "low"):
        return 1
    raise AdapterError("合金污染规则优先级只支持 高/低 或 0/1: {!r}".format(value))


def _beat_unit(seconds, field="标准节拍"):
    sec = _number(seconds, None, field)
    if sec is None or sec <= 0:
        raise AdapterError("{}必须大于 0".format(field))
    if float(sec).is_integer() and int(sec) % 3600 == 0:
        return int(sec) // 3600, 2
    if float(sec).is_integer() and int(sec) % 60 == 0:
        return int(sec) // 60, 1
    return sec, 0


def _strip_display(value: str) -> list[str]:
    text = _text(value)
    if not text:
        return []
    values = [text]
    # 兼容 “名称(编码)” “编码(名称)” “现场编号(设备名)” 等展示文本
    m = re.match(r"^(.*?)\s*[（(]([^()（）]+)[）)]\s*$", text)
    if m:
        left, right = m.group(1).strip(), m.group(2).strip()
        for item in (left, right):
            if item and item not in values:
                values.append(item)
    return values


def _ref_values(ref) -> list[str]:
    if isinstance(ref, dict):
        values = []
        for key in ("id", "code", "name", "no", "material_grade"):
            value = _text(ref.get(key))
            if value and value not in values:
                values.append(value)
        return values
    return _strip_display(_text(ref))


def _match_any(candidate_values: set[str], ref) -> bool:
    targets = _ref_values(ref)
    if not targets:
        return False
    for target in targets:
        if target in candidate_values:
            return True
    return False


def _aggregate_id(prefix: str, values) -> str:
    payload = "|".join(sorted(_text(x) for x in values if _text(x)))
    digest = hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16] if payload else "none"
    return "{}:{}".format(prefix, digest)


def _same_num(actual, expected) -> bool:
    if expected is None or expected == "":
        return True
    try:
        return abs(float(actual) - float(expected)) < 1e-6
    except Exception:
        return _text(actual) == _text(expected)


def _same_timestamp(actual, expected) -> bool:
    if expected is None or expected == "":
        return True
    return _text(actual) == _text(expected)


def _records(data) -> list[dict]:
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        rows = data.get("records")
        if rows is None:
            rows = data.get("list") or data.get("content") or []
        return [x for x in (rows or []) if isinstance(x, dict)]
    return []


class HangcairzHttpTransport:
    """标准库 HTTP transport：用 Playwright storage_state 中的 Cookie 访问航材。"""

    def __init__(self, config: dict, workspace: str | Path | None = None):
        self.config = dict(config or {})
        self.base_url = _text(self.config.get("base_url")).rstrip("/")
        if not self.base_url:
            raise AdapterError("HangcairzAdapter 缺少 profile.config.base_url")
        self.api_prefix = _text(self.config.get("api_prefix") or "/linkim-pc/admin-console").rstrip("/")
        self.timeout = float(self.config.get("request_timeout_seconds") or 60)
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
            raise AdapterError("航材 storage_state 不存在: {}".format(state_path))
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise AdapterError("读取航材 storage_state 失败: {}".format(exc)) from exc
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
        text_path = _text(path)
        if text_path.startswith("http://") or text_path.startswith("https://"):
            url = text_path
        elif text_path.startswith("/linkim-pc"):
            url = self.base_url + text_path
        else:
            url = self.base_url + self.api_prefix + text_path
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
                    "航材会话无效或已过期（HTTP {}）：请更新 profile.config.storage_state。{}".format(exc.code, detail)
                ) from exc
            raise AdapterError("Hangcairz API HTTP {} {} {}: {}".format(exc.code, method.upper(), path, detail)) from exc
        except urllib.error.URLError as exc:
            raise AdapterError("航材请求失败 {} {}: {}".format(method.upper(), path, exc.reason)) from exc
        except OSError as exc:
            raise AdapterError("航材请求失败 {} {}: {}".format(method.upper(), path, exc)) from exc
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise AdapterError("航材返回非 JSON（HTTP {} {}）: {}".format(status, path, raw[:300])) from exc
        if not isinstance(body, dict):
            raise AdapterError("航材返回结构异常（{}）: {}".format(path, type(body).__name__))
        code = body.get("code")
        if code is not None and str(code) != "0":
            message = body.get("message") or body.get("msg") or body.get("errorId") or "未知业务错误"
            raise AdapterError("Hangcairz API {} {} 失败: {}（code={}）".format(method.upper(), path, message, code))
        return body


class HangcairzAdapter(EnvironmentAdapter):
    name = "hangcairz"

    def __init__(self, config: dict | None = None, workspace: str | None = None, transport=None):
        self.config = dict(config or {})
        self.defaults = dict(self.config.get("defaults") or {})
        self.workspace = Path(workspace).expanduser().resolve() if workspace else None
        self.transport = transport if transport is not None else HangcairzHttpTransport(self.config, self.workspace)
        self._cache: dict = {}
        self._owners = self._load_owners()

    # ---------------- ownership / transport helpers ----------------
    def _state_path(self) -> Path:
        configured = _text(self.config.get("state_file"))
        if configured:
            path = Path(configured).expanduser()
            if not path.is_absolute():
                path = (self.workspace or Path.cwd()) / path
            return path
        if self.workspace:
            return self.workspace / "data-plans" / "hangcairz-adapter-ownership.json"
        return Path.home() / ".codex" / "qa-workspace" / "data-plans" / "hangcairz-adapter-ownership.json"

    def _load_owners(self) -> dict:
        path = self._state_path()
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise AdapterError("读取航材适配器归属台账失败 {}: {}".format(path, exc)) from exc
        owners = data.get("owners") if isinstance(data, dict) else {}
        return dict(owners) if isinstance(owners, dict) else {}

    def _save_owners(self) -> None:
        path = self._state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(
            json.dumps({"version": 1, "owners": self._owners}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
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
        owner = self._owners.get("{}:{}".format(kind, _text(object_id)))
        if owner:
            record["owner_plan_id"] = owner
        return record

    def _api(self, method: str, path: str, payload=None) -> dict:
        return self.transport.request(method, path, payload)

    def _data(self, method: str, path: str, payload=None):
        return self._api(method, path, payload).get("data")

    def _invalidate(self, *keys) -> None:
        if not keys:
            self._cache.clear()
            return
        for key in keys:
            self._cache.pop(key, None)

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
        return _records(self._data("POST", path, dict(payload or {})))

    def _cache_list(self, key: str, path: str, payload: dict | None = None, *, force: bool = False) -> list[dict]:
        if force or key not in self._cache:
            self._cache[key] = self._list(path, payload)
        return copy.deepcopy(self._cache[key])

    # ---------------- generic matching / resolution ----------------
    def _pick(self, rows: list[dict], ref, fields: tuple[str, ...], label: str,
              *, required: bool = True, aliases: dict | None = None):
        targets = _ref_values(ref)
        if not targets:
            if required:
                raise AdapterError("缺少{}引用".format(label))
            return None
        matches = []
        for row in rows:
            values = set()
            for field in fields:
                val = _text(row.get(field))
                if val:
                    values.add(val)
            for alias_name, fn in (aliases or {}).items():
                val = _text(fn(row))
                if val:
                    values.add(val)
            if _match_any(values, ref) or any(t in values for t in targets):
                matches.append(row)
        unique = {}
        for row in matches:
            unique[_text(row.get("id")) or json.dumps(row, sort_keys=True, ensure_ascii=False)] = row
        matches = list(unique.values())
        if len(matches) > 1:
            ids = ", ".join(_text(x.get("id")) or _text(x.get("name")) for x in matches[:5])
            raise AdapterError("{}引用 {!r} 匹配到多条记录（{}）".format(label, ref, ids))
        if not matches:
            if required:
                raise AdapterError("未找到{}: {!r}".format(label, ref))
            return None
        return matches[0]

    def _resolve_series(self, ref=None, *, required=True):
        rows = self._cache_list("series", "/main-data/product-series-definition/list", {})
        ref = ref if _text(ref) else self.defaults.get("product_series") or self.defaults.get("product_series_id")
        if not _text(ref):
            enabled = [r for r in rows if _flag(r.get("enableInd"), True)]
            if len(enabled) == 1:
                return enabled[0]
            if required:
                raise AdapterError("请在 profile.config.defaults.product_series 指定航材产品系列")
            return None
        return self._pick(
            rows, ref, ("id", "productSeriesCode", "productSeriesName"), "产品系列", required=required,
            aliases={
                "display": lambda r: "{}({})".format(r.get("productSeriesName") or "", r.get("productSeriesCode") or ""),
                "display2": lambda r: "{}({})".format(r.get("productSeriesCode") or "", r.get("productSeriesName") or ""),
            },
        )

    def _resolve_unit(self, ref=None, *, required=True):
        rows = self._cache_list("units", "/main-data/unit-of-measure-definition/list", {})
        ref = ref if _text(ref) else self.defaults.get("unit") or self.defaults.get("unit_id")
        if not _text(ref):
            enabled = [r for r in rows if _flag(r.get("enableInd"), True)]
            preferred = [r for r in enabled if "kg" in (_text(r.get("unitName")) + _text(r.get("unitCode"))).lower()]
            if len(preferred) == 1:
                return preferred[0]
            if len(enabled) == 1:
                return enabled[0]
            if required:
                raise AdapterError("请在 profile.config.defaults.unit 指定航材计量单位")
            return None
        picked = self._pick(
            rows, ref, ("id", "unitCode", "unitName"), "计量单位", required=False,
            aliases={
                "display": lambda r: "{}({})".format(r.get("unitName") or "", r.get("unitCode") or ""),
                "display2": lambda r: "{}({})".format(r.get("unitCode") or "", r.get("unitName") or ""),
            },
        )
        if not picked and _text(ref).lower() in ("kg", "千克", "公斤"):
            fallback = self.defaults.get("unit") or self.defaults.get("unit_id")
            if _text(fallback):
                picked = self._pick(rows, fallback, ("id", "unitCode", "unitName"), "计量单位", required=required)
        if not picked and required:
            raise AdapterError("未找到计量单位: {!r}".format(ref))
        return picked

    def _resolve_location(self, ref=None, *, required=True):
        rows = self._cache_list("locations", "/main-data/location-definition/list-all", {})
        ref = ref if _text(ref) else self.defaults.get("location") or self.defaults.get("location_id")
        if not _text(ref):
            if required:
                raise AdapterError("缺少地点组织引用；请在 profile.config.defaults.location 配置默认地点")
            return None
        return self._pick(rows, ref, ("id", "locationCode", "locationName"), "地点组织", required=required)

    def _resolve_device_type(self, ref=None, *, required=True):
        rows = self._cache_list("device_types", "/main-data/device-type-definition/list", {})
        ref = ref if _text(ref) else self.defaults.get("device_type") or self.defaults.get("device_type_id")
        if not _text(ref):
            enabled = [r for r in rows if _flag(r.get("enableInd"), True)]
            if len(enabled) == 1:
                return enabled[0]
            if required:
                raise AdapterError("缺少设备分类引用；请在 profile.config.defaults.device_type 配置默认设备分类")
            return None
        return self._pick(rows, ref, ("id", "code", "name"), "设备分类", required=required)

    def _all_products(self, force=False):
        return self._cache_list("products", "/main-data/product-definition/page", {"page": 1, "size": 1000}, force=force)

    def _resolve_product(self, ref, *, required=True):
        rows = self._all_products()
        return self._pick(
            rows, ref, ("id", "productCode", "productName"), "产品", required=required,
            aliases={
                "display": lambda r: "{}({})".format(r.get("productName") or "", r.get("productCode") or ""),
                "display2": lambda r: "{}({})".format(r.get("productCode") or "", r.get("productName") or ""),
            },
        )

    def _all_procedures(self, force=False):
        return self._cache_list("procedures", "/main-data/procedure-definition/list", {"page": 1, "size": 2000}, force=force)

    def _resolve_procedure(self, ref, *, required=True):
        rows = self._all_procedures()
        return self._pick(rows, ref, ("id", "code", "name"), "工序", required=required)

    def _all_devices(self, force=False):
        return self._cache_list("devices", "/main-data/device-definition/page", {"page": 1, "size": 2000}, force=force)

    def _resolve_device(self, ref, *, required=True):
        rows = self._all_devices()
        return self._pick(
            rows, ref, ("id", "deviceUniqueCode", "deviceName", "worksiteCode"), "设备", required=required,
            aliases={
                "display": lambda r: "{}({})".format(r.get("worksiteCode") or "", r.get("deviceName") or ""),
                "display2": lambda r: "{}({})".format(r.get("deviceName") or "", r.get("worksiteCode") or ""),
                "display3": lambda r: "{}({})".format(r.get("deviceName") or "", r.get("deviceUniqueCode") or ""),
            },
        )

    def _all_routes(self, force=False):
        return self._cache_list("routes", "/main-data/workstation-route-definition/page", {"page": 1, "size": 2000}, force=force)

    def _resolve_route(self, ref, *, product_id=None, required=True):
        rows = self._all_routes()
        candidates = rows
        if product_id is not None:
            candidates = [r for r in rows if _text(r.get("productId")) == _text(product_id)]
        return self._pick(candidates, ref, ("id", "name"), "工艺路线", required=required)

    def _route_details(self, route_id, force=False):
        key = "route_details:" + _text(route_id)
        if force or key not in self._cache:
            data = self._data("POST", "/main-data/workstation-route-definition-detail/list",
                              {"workstationRouteId": _text(route_id)})
            self._cache[key] = _records(data)
        return copy.deepcopy(self._cache[key])

    def _all_constraints(self, force=False):
        return self._cache_list("constraints", "/plan/product-device-procedure-constraint/page",
                                {"page": 1, "size": 3000}, force=force)

    def _all_beats(self, force=False):
        return self._cache_list("beats", "/main-data/standard-beat-setting/page",
                                {"page": 1, "size": 3000}, force=force)

    def _all_rules(self, force=False):
        return self._cache_list("alloy_rules", "/plan/alloy-contamination-rule/page",
                                {"page": 1, "size": 3000}, force=force)

    def _all_wash_defs(self, force=False):
        return self._cache_list("wash_defs", "/plan/wash-product-definition/page",
                                {"page": 1, "size": 2000}, force=force)

    def _all_wash_details(self, force=False):
        return self._cache_list("wash_details", "/plan/wash-product-detail/page",
                                {"page": 1, "size": 3000}, force=force)

    def _all_crucibles(self, force=False):
        return self._cache_list("crucibles", "/plan/crucible-definition/list",
                                {"page": 1, "size": 2000}, force=force)

    def _all_crucible_processes(self, force=False):
        return self._cache_list("crucible_procs", "/plan/crucible-process-definition/page",
                                {"page": 1, "size": 4000}, force=force)

    def _all_crucible_materials(self, force=False):
        return self._cache_list("crucible_mats", "/plan/crucible-material-definition/page",
                                {"page": 1, "size": 4000}, force=force)

    def _all_crucible_devices(self, force=False):
        return self._cache_list("crucible_devs", "/plan/crucible-device-definition/page",
                                {"page": 1, "size": 4000}, force=force)

    def _all_suborders(self, force=False):
        return self._cache_list("suborders", "/plan/plan-sub-order-main/page",
                                {"page": 1, "size": 3000, "locationIdList": [], "queryType": 0,
                                 "queryStartTime": "", "queryEndTime": ""}, force=force)

    def _resolve_suborder(self, ref, *, required=True):
        rows = self._all_suborders()
        return self._pick(rows, ref, ("id", "subProductionOrder", "productionOrder"), "生产订单分单", required=required)

    def _all_production_orders(self, force=False):
        return self._cache_list("production_orders", "/plan/planOrderMain/page",
                                {"page": 1, "size": 2000}, force=force)

    def _resolve_production_order(self, ref, *, required=True):
        rows = self._all_production_orders()
        return self._pick(rows, ref, ("id", "productionOrder"), "生产订单", required=required)

    def _all_furnace_plans(self, force=False):
        return self._cache_list("furnace_plans", "/plan/melting-furnace-push/page",
                                {"page": 1, "size": 3000}, force=force)

    def _resolve_furnace_plan(self, ref, *, required=True):
        rows = self._all_furnace_plans()
        return self._pick(rows, ref, ("id", "subNum", "subOrderId", "mergeNo"), "熔炼炉计划", required=required)

    def _batch_groups(self, force=False):
        key = "batch_groups"
        if force or key not in self._cache:
            data = self._data("POST", "/plan/melting-furnace-batch/page-tree", {"page": 1, "size": 3000})
            groups = [x for x in (data or []) if isinstance(x, dict)] if isinstance(data, list) else _records(data)
            self._cache[key] = groups
        return copy.deepcopy(self._cache[key])

    def _batch_rows(self, force=False):
        rows = []
        for group in self._batch_groups(force=force):
            details = (group.get("detailPage") or {}).get("records") or []
            for row in details:
                if not isinstance(row, dict):
                    continue
                item = dict(row)
                item.setdefault("crucibleName", group.get("crucibleName"))
                item.setdefault("crucibleCode", group.get("crucibleCode"))
                rows.append(item)
        return rows

    def _heat_groups(self, force=False):
        key = "heat_groups"
        if force or key not in self._cache:
            data = self._data("POST", "/plan/furnace-heat/page-tree", {"page": 1, "size": 3000})
            groups = [x for x in (data or []) if isinstance(x, dict)] if isinstance(data, list) else _records(data)
            self._cache[key] = groups
        return copy.deepcopy(self._cache[key])

    def _heat_rows(self, force=False):
        rows = []
        for group in self._heat_groups(force=force):
            details = (group.get("detailPage") or {}).get("records") or []
            for row in details:
                if not isinstance(row, dict):
                    continue
                item = dict(row)
                item.setdefault("crucibleName", group.get("crucibleName"))
                item.setdefault("crucibleCode", group.get("crucibleCode"))
                rows.append(item)
        return rows

    def _all_order_plans(self, force=False):
        return self._cache_list("order_plans", "/plan/plan-detail/page",
                                {"page": 1, "size": 3000}, force=force)

    def _all_outsource_plans(self, force=False):
        payload = {"queryType": 0, "queryStartTime": 0, "queryEndTime": int(END_MS),
                   "page": 1, "size": 3000}
        return self._cache_list("outsource_plans", "/plan/outsource-scheduling/procedure-plan/page",
                                payload, force=force)

    # ---------------- code generation ----------------
    def _generated_code(self, kind: str, name: str) -> str:
        prefix_keys = {
            "product": ("product_code_prefix", "product_code"),
            "procedure": ("procedure_code_prefix", "procedure_code"),
            "device": ("device_code_prefix", "device_code"),
        }
        prefixes = self.config.get("code_prefixes") if isinstance(self.config.get("code_prefixes"), dict) else {}
        prefix = ""
        for key in prefix_keys[kind]:
            prefix = _text(self.defaults.get(key)) or _text(prefixes.get(kind)) or _text(prefixes.get(key))
            if prefix:
                break
        if not prefix:
            raise AdapterError(
                "航材{}编码必须符合环境编码规则：请显式提供编码，或在 "
                "profile.config.defaults.{}_code_prefix 配置本环境合法前缀（如 TEST-）".format(
                    {"product": "产品", "procedure": "工序", "device": "设备"}[kind], kind
                )
            )
        if kind == "product":
            rows = self._all_products()
            existing = {_text(r.get("productCode")) for r in rows}
        elif kind == "procedure":
            rows = self._all_procedures()
            existing = {_text(r.get("code")) for r in rows}
        else:
            rows = self._all_devices()
            existing = {_text(r.get("deviceUniqueCode")) for r in rows}
        digits = int(self.config.get("generated_code_digits") or 7)
        for salt in range(200):
            digest = hashlib.sha1("{}-{}-{}".format(kind, name, salt).encode("utf-8")).hexdigest()
            candidate = prefix + str(int(digest, 16) % (10 ** digits)).zfill(digits)
            if candidate not in existing:
                return candidate
        raise AdapterError("无法生成唯一的航材{}编码，请显式提供".format(kind))

    def capabilities(self) -> set[str]:
        return set(CAPABILITIES)

    def environment_snapshot(self) -> dict:
        return {
            "adapter": self.name,
            "base_url": _text(self.config.get("base_url")),
            "tenant": _text(self.config.get("tenant") or self.defaults.get("tenant")),
        }

    # ---------------- normalized records ----------------
    def _product_public(self, raw: dict) -> dict:
        ext = raw.get("extension") if isinstance(raw.get("extension"), dict) else {}
        return {
            "id": _text(raw.get("id")),
            "name": raw.get("productName") or "",
            "code": raw.get("productCode") or "",
            "series_id": _text(raw.get("productSeriesId")),
            "series_name": raw.get("productSeriesName") or "",
            "unit_id": _text(raw.get("unitId")),
            "unit_name": raw.get("unitName") or "",
            "enabled": _flag(raw.get("enableInd"), True),
            "material_grade": _text(ext.get("materialGrade")),
            "chart_code": raw.get("chartCode") or "",
            "product_standard": raw.get("productStandard") or "",
            "extension": copy.deepcopy(ext),
        }

    def _procedure_public(self, raw: dict) -> dict:
        ext = raw.get("extension") if isinstance(raw.get("extension"), dict) else {}
        return {
            "id": _text(raw.get("id")),
            "name": raw.get("name") or "",
            "code": raw.get("code") or "",
            "enabled": _flag(raw.get("enableInd"), True),
            "rework_ind": _int(raw.get("reworkInd"), 0, "是否返工"),
            "smelting_ind": _int(ext.get("smeltingInd"), 0, "是否熔炼工序"),
            "extension": copy.deepcopy(ext),
        }

    def _device_public(self, raw: dict) -> dict:
        ext = raw.get("extension") if isinstance(raw.get("extension"), dict) else {}
        available = raw.get("availableProcedureIds") or []
        return {
            "id": _text(raw.get("id")),
            "name": raw.get("deviceName") or "",
            "code": raw.get("deviceUniqueCode") or "",
            "worksite_code": _text(raw.get("worksiteCode")),
            "location_id": _text(raw.get("locationId")),
            "device_type_id": _text(raw.get("deviceTypeId")),
            "enabled": _flag(raw.get("enableInd"), True),
            "available_procedure_ids": [_text(x) for x in available if _text(x)],
            "extension": copy.deepcopy(ext),
        }

    def _route_public(self, raw: dict, *, details: list[dict] | None = None) -> dict:
        details = details if details is not None else self._route_details(raw.get("id"))
        public_details = []
        for d in details:
            if not isinstance(d, dict):
                continue
            if _text(d.get("deleteInd")) == "1":
                continue
            locs = d.get("locationIdList")
            if not isinstance(locs, list):
                locs = [x.strip() for x in _text(locs).split(",") if x.strip()] if locs else []
            ext = d.get("extension") if isinstance(d.get("extension"), dict) else {}
            public_details.append({
                "id": _text(d.get("id")),
                "procedure_id": _text(d.get("procedureId")),
                "procedure_name": d.get("procedureName") or "",
                "procedure_code": d.get("procedureCode") or "",
                "sort": _int(d.get("sort"), 0, "工序顺序"),
                "produce_type": _produce_type(d.get("produceType")),
                "enabled": _flag(d.get("enableInd"), True),
                "location_ids": sorted(_text(x) for x in locs if _text(x)),
                "report_error_ind": _int(d.get("reportErrorInd"), 1, "是否报错"),
                "remark": d.get("remark") or "",
                "extension": copy.deepcopy(ext),
            })
        public_details.sort(key=lambda x: (x["sort"], x["procedure_id"]))
        return {
            "id": _text(raw.get("id")),
            "name": raw.get("name") or "",
            "product_id": _text(raw.get("productId")),
            "is_main": _int(raw.get("mainInd"), 0, "是否主工艺") == 1,
            "enabled": _flag(raw.get("enableInd"), True),
            "audit": _int(raw.get("audit"), 0, "是否审核"),
            "start_time": _text(raw.get("startTime")),
            "end_time": _text(raw.get("endTime")),
            "details": public_details,
            "procedure_ids": [x["procedure_id"] for x in public_details],
        }

    def _constraint_public(self, raw: dict) -> dict:
        return {
            "id": _text(raw.get("id")),
            "procedure_id": _text(raw.get("procedureId")),
            "device_id": _text(raw.get("deviceId")),
            "device_sort": _int(raw.get("deviceSort"), 1, "设备顺序"),
            "enabled": _flag(raw.get("enableInd"), True),
            "product_series_id": _text(raw.get("productSeriesId")),
            "device_type_id": _text(raw.get("deviceTypeId")),
        }

    def _beat_public(self, raw: dict) -> dict:
        return {
            "id": _text(raw.get("id")),
            "procedure_id": _text(raw.get("procedureId")),
            "device_id": _text(raw.get("deviceId")),
            "device_type_id": _text(raw.get("deviceTypeId")),
            "value": raw.get("standardBeatValue"),
            "unit_type": _int(raw.get("unitType"), 0, "节拍单位"),
            "enabled": _flag(raw.get("enableInd"), True),
        }

    def _alloy_public(self, raw: dict) -> dict:
        return {
            "id": _text(raw.get("id")),
            "source_material_grade": _text(raw.get("sourceGrade")),
            "target_material_grade": _text(raw.get("targetGrade")),
            "need_wash": _flag(raw.get("washInd"), False),
            "wash_times": _int(raw.get("washCount"), 1, "洗炉次数"),
            "priority": _alloy_priority(raw.get("priority"), 0),
            "rule_description": raw.get("ruleDesc") or "",
            "enabled": True,
            "audit_ind": _int(raw.get("auditInd"), 0, "是否审核"),
        }

    def _wash_def_public(self, main: dict, details: list[dict]) -> dict:
        items = []
        for d in details:
            items.append({
                "id": _text(d.get("id")),
                "wash_product_id": _text(d.get("washProductId")),
                "wash_product_code": d.get("washProductCode") or "",
                "wash_product_name": d.get("washProductName") or "",
                "wash_type": d.get("washMaterialTypeName") or "",
                "wash_type_code": _int(d.get("washMaterialType"), 0, "洗炉料类型"),
                "priority": _int(d.get("priority"), 0, "优先级"),
                "enabled": True,
            })
        items.sort(key=lambda x: (x["priority"], x["wash_product_id"]))
        return {
            "id": _text(main.get("id")),
            "target_product_id": _text(main.get("targetProductId")),
            "target_product_name": main.get("targetProductName") or "",
            "target_product_code": main.get("targetProductCode") or "",
            "wash_product_ids": [x["wash_product_id"] for x in items],
            "items": items,
        }

    def _crucible_public(self, raw: dict, *, procs: list[dict] | None = None,
                         mats: list[dict] | None = None, devs: list[dict] | None = None) -> dict:
        cid = _text(raw.get("id"))
        if procs is None:
            procs = [x for x in self._all_crucible_processes() if _text(x.get("crucibleDefinitionId")) == cid]
        if mats is None:
            mats = [x for x in self._all_crucible_materials() if _text(x.get("crucibleDefinitionId")) == cid]
        if devs is None:
            devs = [x for x in self._all_crucible_devices() if _text(x.get("crucibleDefinitionId")) == cid]
        proc_rows = []
        for x in procs:
            proc_rows.append({
                "id": _text(x.get("id")),
                "procedure_id": _text(x.get("procedureId")),
                "procedure_name": x.get("procedureName") or "",
                "procedure_code": x.get("procedureCode") or "",
            })
        proc_rows.sort(key=lambda x: x["procedure_id"])
        grades = sorted({_text(x.get("materialGrade")) for x in mats if _text(x.get("materialGrade"))})
        device_rows = []
        for x in devs:
            device_rows.append({
                "id": _text(x.get("id")),
                "device_id": _text(x.get("deviceId")),
                "device_name": x.get("deviceName") or "",
                "capacity": _number(x.get("capacity"), None, "坩埚容量"),
                "change_time": _number(x.get("changeTime"), None, "更换时间"),
                "replacement_time_hours": _number(x.get("changeTime"), None, "更换时间"),
                "first_wash": _flag(x.get("firstWashInd"), False),
                "first_wash_ind": _int(x.get("firstWashInd"), 0, "首件洗炉"),
                "wash_after_unload": _number(x.get("washAfterUnload"), None, "卸载后洗炉"),
            })
        device_rows.sort(key=lambda x: x["device_id"])
        return {
            "id": cid,
            "name": raw.get("name") or "",
            "name_no": raw.get("code") or "",
            "code": raw.get("code") or "",
            "life": _int(raw.get("crucibleLife"), 0, "坩埚寿命"),
            "enabled": _flag(raw.get("enableInd"), True),
            "remark": raw.get("remark") or "",
            "procedures": [x["procedure_name"] or x["procedure_id"] for x in proc_rows],
            "procedure_ids": [x["procedure_id"] for x in proc_rows],
            "material_grades": grades,
            "devices": device_rows,
        }

    def _suborder_public(self, raw: dict) -> dict:
        ext = raw.get("extension") if isinstance(raw.get("extension"), dict) else {}
        return {
            "id": _text(raw.get("id")),
            "production_order_id": _text(raw.get("planOrderId")),
            "production_order_no": raw.get("productionOrder") or "",
            "production_order": raw.get("productionOrder") or "",
            "sub_order_id": _text(raw.get("id")),
            "sub_order_no": raw.get("subProductionOrder") or "",
            "product_id": _text(raw.get("productId")),
            "route_id": _text(raw.get("workstationRouteId")),
            "location_id": _text(raw.get("locationId")),
            "quantity": _number(raw.get("subOrderNum"), None, "分单数量"),
            "start_time": _text(raw.get("startTime")),
            "end_time": _text(raw.get("endTime")),
            "material_grade": _text(ext.get("materialGrade")),
            "extension": copy.deepcopy(ext),
            "status": _int(raw.get("status"), 0, "分单状态"),
            "audit_ind": _int(raw.get("auditInd"), 0, "分单审核"),
        }

    def _furnace_plan_public(self, raw: dict) -> dict:
        return {
            "id": _text(raw.get("id")),
            "sub_order_id": _text(raw.get("subOrderId")),
            "sub_num": raw.get("subNum") or "",
            "product_id": _text(raw.get("productId")),
            "location_id": _text(raw.get("locationId")),
            "device_id": _text(raw.get("deviceId")),
            "device_name": raw.get("deviceName") or "",
            "procedure_id": _text(raw.get("procedureId")),
            "procedure_name": raw.get("procedureName") or "",
            "process_route_id": _text(raw.get("processRouteId")),
            "plan_num": _number(raw.get("planNum"), None, "炉计划产量"),
            "plan_finish_date": _text(raw.get("planFinishDate")),
            "batch_finish_date": _text(raw.get("batchFinishDate")),
            "priority": _int(raw.get("priority"), 2, "优先级"),
            "pushed_ind": _int(raw.get("pushedInd"), 0, "是否下推"),
            "pushed_num": _number(raw.get("pushedNum"), 0, "已下推数量"),
            "push_status": _int(raw.get("pushStatus"), 0, "下推状态"),
            "merge_no": _text(raw.get("mergeNo")),
            "remark": raw.get("remark") or "",
        }

    # ---------------- product.ensure ----------------
    def _product_conflicts(self, record: dict, spec: dict) -> list[str]:
        issues = []
        name = _text(spec.get("name"))
        if name and _text(record.get("name")) != name:
            issues.append("产品名称不一致: 期望 {} 实际 {}".format(name, record.get("name")))
        code = _text(spec.get("code"))
        if code and code.lower() != "auto" and _text(record.get("code")) != code:
            issues.append("产品编码不一致: 期望 {} 实际 {}".format(code, record.get("code")))
        series = self._resolve_series(spec.get("series"), required=False)
        if series and _text(record.get("series_id")) != _text(series.get("id")):
            issues.append("产品系列不一致: 期望 {} 实际 {}".format(series.get("id"), record.get("series_id")))
        unit = self._resolve_unit(spec.get("unit"), required=False)
        if unit and _text(record.get("unit_id")) != _text(unit.get("id")):
            issues.append("计量单位不一致: 期望 {} 实际 {}".format(unit.get("id"), record.get("unit_id")))
        if "enabled" in spec and spec.get("enabled") is not None:
            if bool(record.get("enabled")) != _flag(spec.get("enabled"), True):
                issues.append("产品启用状态不一致")
        grade = _text(spec.get("material_grade"))
        if grade and _text(record.get("material_grade")) != grade:
            issues.append("材料牌号不一致: 期望 {} 实际 {}".format(grade, record.get("material_grade")))
        for key, label in (("chart_code", "图号"), ("product_standard", "产品规格")):
            expected = _text(spec.get(key))
            if expected and _text(record.get(key)) != expected:
                issues.append("{}不一致: 期望 {} 实际 {}".format(label, expected, record.get(key)))
        return issues

    def _find_product(self, spec: dict, ctx: dict) -> list[dict]:
        rows = self._all_products()
        code = _text(spec.get("code"))
        name = _text(spec.get("name"))
        candidates = {}
        if code and code.lower() != "auto":
            for row in rows:
                if _text(row.get("productCode")) == code:
                    candidates[_text(row.get("id"))] = row
        if name:
            for row in rows:
                if _text(row.get("productName")) == name:
                    candidates[_text(row.get("id"))] = row
        if not code or code.lower() == "auto":
            # 同名复用；如果给了显式编码，上面已合并同编码和同名命中，交给引擎判冲突
            candidates = {k: v for k, v in candidates.items() if _text(v.get("productName")) == name}
        result = []
        for raw in candidates.values():
            record = self._attach_owner(self._product_public(raw), "product", raw.get("id"))
            result.append(record)
        return result

    def _create_product(self, spec: dict, ctx: dict) -> dict:
        name = _text(spec.get("name"))
        if not name:
            raise AdapterError("product.ensure 需要 name")
        series = self._resolve_series(spec.get("series"), required=True)
        unit = self._resolve_unit(spec.get("unit"), required=False)
        code = _text(spec.get("code"))
        if code.lower() == "auto":
            code = ""
        if not code:
            code = self._generated_code("product", name)
        ext = copy.deepcopy(spec.get("extension") if isinstance(spec.get("extension"), dict) else {})
        grade = _text(spec.get("material_grade"))
        if grade:
            ext["materialGrade"] = grade
        payload = {
            "productSeriesId": _text(series.get("id")),
            "backflushInd": 0,
            "procurementInd": 0,
            "enableInd": 1 if _flag(spec.get("enabled"), True) else 0,
            "currencyCode": _text(self.defaults.get("currency")) or "CNY",
            "productName": name,
            "productCode": code,
            "productStandard": _text(spec.get("product_standard")),
            "chartCode": _text(spec.get("chart_code")),
            "extension": ext,
        }
        if unit:
            payload["unitId"] = _text(unit.get("id"))
        data = self._data("POST", "/main-data/product-definition", payload)
        self._invalidate()
        new_id = _text(data.get("id")) if isinstance(data, dict) else _text(data)
        raw = self._pick(self._all_products(force=True), {"id": new_id}, ("id",), "产品", required=False) if new_id else None
        if not raw:
            matches = [r for r in self._all_products(force=True) if _text(r.get("productCode")) == code]
            if len(matches) != 1:
                raise AdapterError("产品创建后无法唯一回读: code={}".format(code))
            raw = matches[0]
        self._mark_owned("product", raw.get("id"), ctx)
        return self._product_public(raw)

    def _update_product(self, record: dict, spec: dict, ctx: dict) -> dict:
        raw = self._pick(self._all_products(force=True), {"id": record.get("id")}, ("id",), "产品")
        payload = copy.deepcopy(raw)
        if _text(spec.get("name")):
            payload["productName"] = _text(spec.get("name"))
        code = _text(spec.get("code"))
        if code and code.lower() != "auto":
            payload["productCode"] = code
        series = self._resolve_series(spec.get("series"), required=False)
        if series:
            payload["productSeriesId"] = _text(series.get("id"))
        unit = self._resolve_unit(spec.get("unit"), required=False)
        if unit:
            payload["unitId"] = _text(unit.get("id"))
        if "enabled" in spec and spec.get("enabled") is not None:
            payload["enableInd"] = 1 if _flag(spec.get("enabled"), True) else 0
        ext = copy.deepcopy(payload.get("extension") if isinstance(payload.get("extension"), dict) else {})
        if _text(spec.get("material_grade")):
            ext["materialGrade"] = _text(spec.get("material_grade"))
        if isinstance(spec.get("extension"), dict):
            ext.update(copy.deepcopy(spec.get("extension")))
        payload["extension"] = ext
        if "chart_code" in spec:
            payload["chartCode"] = _text(spec.get("chart_code"))
        if "product_standard" in spec:
            payload["productStandard"] = _text(spec.get("product_standard"))
        self._data("PUT", "/main-data/product-definition", payload)
        self._invalidate()
        raw = self._pick(self._all_products(force=True), {"id": record.get("id")}, ("id",), "产品")
        return self._product_public(raw)

    def _verify_product(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        raw = self._pick(self._all_products(force=True), {"id": record.get("id")}, ("id",), "产品", required=False)
        if not raw:
            return ["产品不存在: {}".format(record.get("id"))]
        return self._product_conflicts(self._product_public(raw), spec)

    # ---------------- procedure.ensure ----------------
    def _procedure_conflicts(self, raw: dict, item: dict) -> list[str]:
        record = self._procedure_public(raw)
        issues = []
        if _text(item.get("name")) and record["name"] != _text(item.get("name")):
            issues.append("工序名称不一致: 期望 {} 实际 {}".format(item.get("name"), record["name"]))
        code = _text(item.get("code"))
        if code and code.lower() != "auto" and record["code"] != code:
            issues.append("工序编码不一致: 期望 {} 实际 {}".format(code, record["code"]))
        if "enabled" in item and item.get("enabled") is not None:
            if record["enabled"] != _flag(item.get("enabled"), True):
                issues.append("工序启用状态不一致")
        if "rework_ind" in item and item.get("rework_ind") is not None:
            if record["rework_ind"] != _int(item.get("rework_ind"), 0, "是否返工"):
                issues.append("工序返工标识不一致")
        if "smelting_ind" in item and item.get("smelting_ind") is not None:
            expected = 1 if _flag(item.get("smelting_ind"), False) else 0
            if record["smelting_ind"] != expected:
                issues.append("是否熔炼工序不一致: 期望 {} 实际 {}".format(expected, record["smelting_ind"]))
        return issues

    def _find_procedure_item(self, item: dict):
        rows = self._all_procedures()
        code = _text(item.get("code"))
        name = _text(item.get("name"))
        matches = []
        if code and code.lower() != "auto":
            matches = [r for r in rows if _text(r.get("code")) == code]
        if name:
            name_matches = [r for r in rows if _text(r.get("name")) == name]
            by_id = {_text(r.get("id")): r for r in matches}
            for row in name_matches:
                by_id.setdefault(_text(row.get("id")), row)
            matches = list(by_id.values())
        if not code or code.lower() == "auto":
            matches = [r for r in matches if _text(r.get("name")) == name]
        if len(matches) > 1:
            raise AdapterError("工序 {} 匹配到多条记录".format(item.get("name") or item.get("code")))
        return matches[0] if matches else None

    def _procedure_aggregate(self, raws: list[dict]) -> dict:
        items = [self._procedure_public(r) for r in raws]
        ids = [x["id"] for x in items]
        return {
            "id": _aggregate_id("composite:procedure", ids),
            "ids": ids,
            "items": items,
            "count": len(items),
        }

    def _find_procedure(self, spec: dict, ctx: dict) -> list[dict]:
        items = spec.get("items") or []
        if not items:
            return []
        raws = []
        for item in items:
            try:
                raw = self._find_procedure_item(item)
            except AdapterError:
                return []
            if not raw:
                return []
            raws.append(raw)
        return [self._procedure_aggregate(raws)]

    def _compare_procedure(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        issues = []
        rows = self._all_procedures(force=True)
        for item in spec.get("items") or []:
            code = _text(item.get("code"))
            name = _text(item.get("name"))
            raw = None
            for candidate in rows:
                if code and code.lower() != "auto":
                    if _text(candidate.get("code")) == code:
                        raw = candidate
                        break
                elif name and _text(candidate.get("name")) == name:
                    raw = candidate
                    break
            if not raw:
                issues.append("缺少工序: {}".format(name or code))
                continue
            for issue in self._procedure_conflicts(raw, item):
                issues.append("{}: {}".format(raw.get("name") or raw.get("id"), issue))
        return issues

    def _create_procedure(self, spec: dict, ctx: dict) -> dict:
        raws = []
        items = spec.get("items") or []
        if not items:
            raise AdapterError("procedure.ensure 至少需要 1 道工序")
        for item in items:
            name = _text(item.get("name"))
            if not name:
                raise AdapterError("procedure.ensure 的工序项缺少 name")
            existing = self._find_procedure_item(item)
            if existing:
                issues = self._procedure_conflicts(existing, item)
                if issues:
                    raise AdapterError("已有工序配置不一致，拒绝覆盖: {}; {}".format(name, "; ".join(issues)))
                raws.append(existing)
                continue
            code = _text(item.get("code"))
            if not code or code.lower() == "auto":
                code = self._generated_code("procedure", name)
            ext = {"smeltingInd": 1 if _flag(item.get("smelting_ind"), False) else 0}
            payload = {
                "name": name,
                "code": code,
                "enableInd": 1 if _flag(item.get("enabled"), True) else 0,
                "reworkInd": _int(item.get("rework_ind"), 0, "是否返工"),
                "extension": ext,
            }
            data = self._data("POST", "/main-data/procedure-definition", payload)
            self._invalidate()
            new_id = _text(data.get("id")) if isinstance(data, dict) else _text(data)
            raw = None
            if new_id:
                raw = next((r for r in self._all_procedures(force=True) if _text(r.get("id")) == new_id), None)
            if not raw:
                raw = next((r for r in self._all_procedures(force=True) if _text(r.get("code")) == code), None)
            if not raw:
                raise AdapterError("工序创建后无法回读: {}".format(name))
            self._mark_owned("procedure", raw.get("id"), ctx)
            raws.append(raw)
        self._invalidate()
        return self._procedure_aggregate(raws)

    def _update_procedure(self, record: dict, spec: dict, ctx: dict) -> dict:
        raws = []
        for item in spec.get("items") or []:
            existing = self._find_procedure_item(item)
            if not existing:
                raise AdapterError("待更新工序不存在: {}".format(item.get("name") or item.get("code")))
            payload = copy.deepcopy(existing)
            if _text(item.get("name")):
                payload["name"] = _text(item.get("name"))
            code = _text(item.get("code"))
            if code and code.lower() != "auto":
                payload["code"] = code
            if "enabled" in item and item.get("enabled") is not None:
                payload["enableInd"] = 1 if _flag(item.get("enabled"), True) else 0
            if "rework_ind" in item and item.get("rework_ind") is not None:
                payload["reworkInd"] = _int(item.get("rework_ind"), 0, "是否返工")
            ext = copy.deepcopy(payload.get("extension") if isinstance(payload.get("extension"), dict) else {})
            if "smelting_ind" in item and item.get("smelting_ind") is not None:
                ext["smeltingInd"] = 1 if _flag(item.get("smelting_ind"), False) else 0
            payload["extension"] = ext
            self._data("PUT", "/main-data/procedure-definition", payload)
            self._invalidate()
            refreshed = next((r for r in self._all_procedures(force=True)
                              if _text(r.get("id")) == _text(existing.get("id"))), None)
            if not refreshed:
                raise AdapterError("工序更新后无法回读: {}".format(existing.get("id")))
            raws.append(refreshed)
        return self._procedure_aggregate(raws)

    def _verify_procedure(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        ids = record.get("ids") or []
        raws = [r for r in self._all_procedures(force=True) if _text(r.get("id")) in {_text(x) for x in ids}]
        if not raws:
            return ["工序记录不存在"]
        return self._compare_procedure(self._procedure_aggregate(raws), spec, ctx)

    # ---------------- device.ensure ----------------
    def _device_conflicts(self, raw: dict, item: dict) -> list[str]:
        record = self._device_public(raw)
        issues = []
        if _text(item.get("name")) and record["name"] != _text(item.get("name")):
            issues.append("设备名称不一致")
        code = _text(item.get("code"))
        if code and code.lower() != "auto" and record["code"] != code:
            issues.append("设备唯一编码不一致: 期望 {} 实际 {}".format(code, record["code"]))
        if item.get("worksite_code") not in (None, "") and record["worksite_code"] != _text(item.get("worksite_code")):
            issues.append("现场编号不一致: 期望 {} 实际 {}".format(item.get("worksite_code"), record["worksite_code"]))
        location = self._resolve_location(item.get("location"), required=False)
        if location and record["location_id"] != _text(location.get("id")):
            issues.append("所属地点不一致")
        dtype = self._resolve_device_type(item.get("device_type"), required=False)
        if dtype and record["device_type_id"] != _text(dtype.get("id")):
            issues.append("设备分类不一致")
        if "enabled" in item and item.get("enabled") is not None:
            if record["enabled"] != _flag(item.get("enabled"), True):
                issues.append("设备启用状态不一致")
        procs = item.get("available_procedures")
        if isinstance(procs, list) and procs:
            expected_ids = sorted(_text(self._resolve_procedure(ref, required=True).get("id")) for ref in procs)
            if sorted(record["available_procedure_ids"]) != expected_ids:
                issues.append("设备可用工序不一致")
        return issues

    def _find_device_item(self, item: dict):
        rows = self._all_devices()
        code = _text(item.get("code"))
        name = _text(item.get("name"))
        if code and code.lower() != "auto":
            matches = [r for r in rows if _text(r.get("deviceUniqueCode")) == code]
        else:
            matches = [r for r in rows if _text(r.get("deviceName")) == name]
        if len(matches) > 1:
            raise AdapterError("设备 {} 匹配到多条记录".format(code or name))
        return matches[0] if matches else None

    def _device_aggregate(self, raws: list[dict]) -> dict:
        items = [self._device_public(r) for r in raws]
        ids = [x["id"] for x in items]
        return {
            "id": _aggregate_id("composite:device", ids),
            "ids": ids,
            "items": items,
            "count": len(items),
        }

    def _find_device(self, spec: dict, ctx: dict) -> list[dict]:
        items = spec.get("items") or []
        if not items:
            return []
        raws = []
        for item in items:
            try:
                raw = self._find_device_item(item)
            except AdapterError:
                return []
            if not raw:
                return []
            raws.append(raw)
        return [self._device_aggregate(raws)]

    def _compare_device(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        issues = []
        raws = [r for r in self._all_devices() if _text(r.get("id")) in set(record.get("ids") or [])]
        for item in spec.get("items") or []:
            raw = None
            for candidate in raws:
                code = _text(item.get("code"))
                name = _text(item.get("name"))
                if ((code and code.lower() != "auto" and _text(candidate.get("deviceUniqueCode")) == code) or
                        (not code or code.lower() == "auto") and _text(candidate.get("deviceName")) == name):
                    raw = candidate
                    break
            if not raw:
                issues.append("缺少设备: {}".format(item.get("name") or item.get("code")))
                continue
            for issue in self._device_conflicts(raw, item):
                issues.append("{}: {}".format(raw.get("deviceName") or raw.get("id"), issue))
        return issues

    def _create_device(self, spec: dict, ctx: dict) -> dict:
        items = spec.get("items") or []
        if not items:
            raise AdapterError("device.ensure 至少需要 1 台设备")
        raws = []
        for item in items:
            name = _text(item.get("name"))
            if not name:
                raise AdapterError("device.ensure 的设备项缺少 name")
            existing = self._find_device_item(item)
            if existing:
                issues = self._device_conflicts(existing, item)
                if issues:
                    raise AdapterError("已有设备配置不一致，拒绝覆盖: {}; {}".format(name, "; ".join(issues)))
                raws.append(existing)
                continue
            code = _text(item.get("code"))
            if not code or code.lower() == "auto":
                code = self._generated_code("device", name)
            location = self._resolve_location(item.get("location"), required=True)
            dtype = self._resolve_device_type(item.get("device_type"), required=True)
            proc_ids = []
            for ref in item.get("available_procedures") or []:
                proc_ids.append(_text(self._resolve_procedure(ref, required=True).get("id")))
            payload = {
                "enableInd": 1 if _flag(item.get("enabled"), True) else 0,
                "locationId": _text(location.get("id")),
                "deviceName": name,
                "deviceTypeId": _text(dtype.get("id")),
                "deviceModel": _text(item.get("device_model")),
                "deviceUniqueCode": code,
                "worksiteCode": _text(item.get("worksite_code")),
                "deviceParts": _text(item.get("device_parts")),
                "availableProcedureIds": proc_ids,
                "extension": copy.deepcopy(item.get("extension") if isinstance(item.get("extension"), dict) else {}),
            }
            data = self._data("POST", "/main-data/device-definition", payload)
            self._invalidate()
            new_id = _text(data.get("id")) if isinstance(data, dict) else _text(data)
            raw = None
            if new_id:
                raw = next((r for r in self._all_devices(force=True) if _text(r.get("id")) == new_id), None)
            if not raw:
                raw = next((r for r in self._all_devices(force=True) if _text(r.get("deviceUniqueCode")) == code), None)
            if not raw:
                raise AdapterError("设备创建后无法回读: {}".format(name))
            self._mark_owned("device", raw.get("id"), ctx)
            raws.append(raw)
        self._invalidate()
        return self._device_aggregate(raws)

    def _update_device(self, record: dict, spec: dict, ctx: dict) -> dict:
        raws = []
        for item in spec.get("items") or []:
            existing = self._find_device_item(item)
            if not existing:
                raise AdapterError("待更新设备不存在: {}".format(item.get("name") or item.get("code")))
            payload = copy.deepcopy(existing)
            if _text(item.get("name")):
                payload["deviceName"] = _text(item.get("name"))
            if item.get("worksite_code") not in (None, ""):
                payload["worksiteCode"] = _text(item.get("worksite_code"))
            location = self._resolve_location(item.get("location"), required=False)
            if location:
                payload["locationId"] = _text(location.get("id"))
            dtype = self._resolve_device_type(item.get("device_type"), required=False)
            if dtype:
                payload["deviceTypeId"] = _text(dtype.get("id"))
            if "enabled" in item and item.get("enabled") is not None:
                payload["enableInd"] = 1 if _flag(item.get("enabled"), True) else 0
            if isinstance(item.get("available_procedures"), list):
                payload["availableProcedureIds"] = [
                    _text(self._resolve_procedure(ref, required=True).get("id"))
                    for ref in item.get("available_procedures") or []
                ]
            self._data("PUT", "/main-data/device-definition", payload)
            self._invalidate()
            refreshed = next((r for r in self._all_devices(force=True)
                              if _text(r.get("id")) == _text(existing.get("id"))), None)
            if not refreshed:
                raise AdapterError("设备更新后无法回读: {}".format(existing.get("id")))
            raws.append(refreshed)
        return self._device_aggregate(raws)

    def _verify_device(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        ids = set(record.get("ids") or [])
        raws = [r for r in self._all_devices(force=True) if _text(r.get("id")) in ids]
        if not raws:
            return ["设备记录不存在"]
        return self._compare_device(self._device_aggregate(raws), spec, ctx)

    # ---------------- process_route.ensure / approve ----------------
    def _resolve_route_procedure(self, item: dict, ctx: dict | None = None) -> dict:
        proc_ref = item.get("procedure")
        if _text(proc_ref) or isinstance(proc_ref, dict):
            return self._resolve_procedure(proc_ref, required=True)
        create_spec = item.get("create")
        if isinstance(create_spec, dict):
            existing = self._find_procedure_item(create_spec)
            if existing:
                return existing
            # 路线内嵌创建工序时，复用 procedure.ensure 的创建逻辑
            agg = self._create_procedure({"items": [create_spec]}, ctx or {})
            if not agg.get("ids"):
                raise AdapterError("路线内嵌工序创建失败: {}".format(create_spec.get("name")))
            return self._resolve_procedure(agg["ids"][0], required=True)
        raise AdapterError("路线工序项缺少 procedure 或 create: {!r}".format(item))

    def _route_location_ids(self, item: dict, route_spec: dict) -> list[str]:
        refs = item.get("locations")
        if refs in (None, ""):
            refs = route_spec.get("locations")
        if refs in (None, ""):
            return []
        if not isinstance(refs, list):
            refs = [refs]
        ids = []
        for ref in refs:
            row = self._resolve_location(ref, required=False)
            if not row:
                raise AdapterError("未找到路线地点组织: {!r}".format(ref))
            ids.append(_text(row.get("id")))
        return sorted(set(ids))

    def _route_conflicts(self, record: dict, spec: dict, ctx: dict | None = None) -> list[str]:
        issues = []
        if _text(spec.get("name")) and _text(record.get("name")) != _text(spec.get("name")):
            issues.append("工艺路线名称不一致")
        product = self._resolve_product(spec.get("product"), required=False)
        if product and _text(record.get("product_id")) != _text(product.get("id")):
            issues.append("工艺路线所属产品不一致")
        if "is_main" in spec and spec.get("is_main") is not None:
            if bool(record.get("is_main")) != _flag(spec.get("is_main"), True):
                issues.append("是否主工艺不一致")
        if "enabled" in spec and spec.get("enabled") is not None:
            if bool(record.get("enabled")) != _flag(spec.get("enabled"), True):
                issues.append("工艺路线启用状态不一致")
        details = record.get("details") or []
        by_proc = {_text(d.get("procedure_id")): d for d in details}
        expected_proc_ids = []
        for item in spec.get("procedures") or []:
            proc_raw = self._resolve_route_procedure(item, ctx)
            pid = _text(proc_raw.get("id"))
            expected_proc_ids.append(pid)
            detail = by_proc.get(pid)
            if not detail:
                issues.append("缺少路线工序明细: {}".format(proc_raw.get("name") or pid))
                continue
            if item.get("sort") is not None and _int(detail.get("sort"), 0, "工序顺序") != _int(item.get("sort"), 0, "工序顺序"):
                issues.append("路线工序 {} 顺序不一致".format(proc_raw.get("name") or pid))
            if item.get("produce_type") is not None and _produce_type(detail.get("produce_type")) != _produce_type(item.get("produce_type")):
                issues.append("路线工序 {} 生产类型不一致".format(proc_raw.get("name") or pid))
            if "enabled" in item and item.get("enabled") is not None:
                if bool(detail.get("enabled")) != _flag(item.get("enabled"), True):
                    issues.append("路线工序 {} 启用状态不一致".format(proc_raw.get("name") or pid))
            expected_locs = self._route_location_ids(item, spec)
            if expected_locs and sorted(detail.get("location_ids") or []) != expected_locs:
                issues.append("路线工序 {} 地点组织不一致".format(proc_raw.get("name") or pid))
            if "smelting_ind" in item and item.get("smelting_ind") is not None:
                expected_smelting = 1 if _flag(item.get("smelting_ind"), False) else 0
                actual_smelting = _int((proc_raw.get("extension") or {}).get("smeltingInd"), 0, "是否熔炼工序")
                if expected_smelting != actual_smelting:
                    issues.append("路线工序 {} 熔炼标识与工序主数据不一致".format(proc_raw.get("name") or pid))
        if not _flag(spec.get("allow_extra_details"), False):
            extras = [pid for pid in by_proc if pid not in expected_proc_ids]
            if extras:
                issues.append("工艺路线存在未声明的额外工序: {}".format(", ".join(extras)))
        return issues

    def _find_route(self, spec: dict, ctx: dict) -> list[dict]:
        product = self._resolve_product(spec.get("product"), required=False)
        if not product:
            return []
        rows = [r for r in self._all_routes()
                if _text(r.get("productId")) == _text(product.get("id"))]
        name = _text(spec.get("name"))
        if name:
            rows = [r for r in rows if _text(r.get("name")) == name]
        return [self._attach_owner(self._route_public(r), "route", r.get("id")) for r in rows]

    def _create_route(self, spec: dict, ctx: dict) -> dict:
        name = _text(spec.get("name"))
        if not name:
            raise AdapterError("process_route.ensure 需要 name")
        product = self._resolve_product(spec.get("product"), required=True)
        now_ms = _to_ms(spec.get("start_time")) if spec.get("start_time") not in (None, "") else str(int(datetime.now(TZ).timestamp() * 1000))
        end_ms = _to_ms(spec.get("end_time"), default=END_MS) or END_MS
        payload = {
            "productId": _text(product.get("id")),
            "name": name,
            "mainInd": 1 if _flag(spec.get("is_main"), True) else 0,
            "enableInd": 1 if _flag(spec.get("enabled"), True) else 0,
            "startTime": now_ms,
            "endTime": end_ms,
            "remark": _text(spec.get("remark")),
            "extension": copy.deepcopy(spec.get("extension") if isinstance(spec.get("extension"), dict) else {}),
        }
        data = self._data("POST", "/main-data/workstation-route-definition", payload)
        self._invalidate("routes")
        new_id = _text(data.get("id")) if isinstance(data, dict) else _text(data)
        rows = self._all_routes(force=True)
        raw = None
        if new_id:
            raw = next((r for r in rows if _text(r.get("id")) == new_id), None)
        if not raw:
            raw = next((r for r in rows if _text(r.get("productId")) == _text(product.get("id")) and _text(r.get("name")) == name), None)
        if not raw:
            raise AdapterError("工艺路线创建后无法回读: {}".format(name))
        rid = _text(raw.get("id"))
        for item in spec.get("procedures") or []:
            proc_raw = self._resolve_route_procedure(item, ctx)
            loc_ids = self._route_location_ids(item, spec)
            ext = {}
            if _flag(self.config.get("write_route_related_devices"), False) and isinstance(item.get("devices"), list):
                ext["relatedDeviceIds"] = [
                    _text(self._resolve_device(ref, required=True).get("id")) for ref in item.get("devices") or []
                ]
            detail_payload = {
                "workstationRouteId": rid,
                "procedureId": _text(proc_raw.get("id")),
                "sort": _int(item.get("sort"), len(spec.get("procedures") or []), "工序顺序"),
                "produceType": _produce_type(item.get("produce_type")),
                "enableInd": 1 if _flag(item.get("enabled"), True) else 0,
                "locationIdList": loc_ids,
                "reportErrorInd": 1 if _flag(item.get("report_error_ind"), True) else 0,
                "remark": _text(item.get("remark")),
                "extension": ext,
            }
            self._data("POST", "/main-data/workstation-route-definition-detail", detail_payload)
            self._invalidate("routes")
        self._invalidate("routes", "route_details:" + rid)
        refreshed = next((r for r in self._all_routes(force=True) if _text(r.get("id")) == rid), None)
        if not refreshed:
            raise AdapterError("工艺路线回读失败: {}".format(rid))
        self._mark_owned("route", rid, ctx)
        return self._route_public(refreshed, details=self._route_details(rid, force=True))

    def _update_route(self, record: dict, spec: dict, ctx: dict) -> dict:
        rid = _text(record.get("id"))
        raw = next((r for r in self._all_routes(force=True) if _text(r.get("id")) == rid), None)
        if not raw:
            raise AdapterError("待更新工艺路线不存在: {}".format(rid))
        issues = self._route_conflicts(record, spec, ctx)
        payload = copy.deepcopy(raw)
        if _text(spec.get("name")):
            payload["name"] = _text(spec.get("name"))
        if "is_main" in spec and spec.get("is_main") is not None:
            payload["mainInd"] = 1 if _flag(spec.get("is_main"), True) else 0
        if "enabled" in spec and spec.get("enabled") is not None:
            payload["enableInd"] = 1 if _flag(spec.get("enabled"), True) else 0
        if _text(spec.get("remark")):
            payload["remark"] = _text(spec.get("remark"))
        if not any("未声明的额外工序" in x for x in issues):
            self._data("PUT", "/main-data/workstation-route-definition", payload)
        else:
            raise AdapterError("工艺路线包含未声明额外工序且存在冲突: {}".format("; ".join(issues)))
        details = self._route_details(rid, force=True)
        by_proc = {_text(d.get("procedureId")): d for d in details if _text(d.get("deleteInd")) != "1"}
        for item in spec.get("procedures") or []:
            proc_raw = self._resolve_route_procedure(item, ctx)
            pid = _text(proc_raw.get("id"))
            existing = by_proc.get(pid)
            loc_ids = self._route_location_ids(item, spec)
            if existing:
                payload_d = copy.deepcopy(existing)
                if item.get("sort") is not None:
                    payload_d["sort"] = _int(item.get("sort"), 0, "工序顺序")
                if item.get("produce_type") is not None:
                    payload_d["produceType"] = _produce_type(item.get("produce_type"))
                if "enabled" in item and item.get("enabled") is not None:
                    payload_d["enableInd"] = 1 if _flag(item.get("enabled"), True) else 0
                if loc_ids:
                    payload_d["locationIdList"] = loc_ids
                self._data("PUT", "/main-data/workstation-route-definition-detail", payload_d)
            else:
                detail_payload = {
                    "workstationRouteId": rid,
                    "procedureId": pid,
                    "sort": _int(item.get("sort"), len(by_proc) + 1, "工序顺序"),
                    "produceType": _produce_type(item.get("produce_type")),
                    "enableInd": 1 if _flag(item.get("enabled"), True) else 0,
                    "locationIdList": loc_ids,
                    "reportErrorInd": 1 if _flag(item.get("report_error_ind"), True) else 0,
                    "remark": _text(item.get("remark")),
                    "extension": {},
                }
                self._data("POST", "/main-data/workstation-route-definition-detail", detail_payload)
        self._invalidate("routes", "route_details:" + rid)
        raw = next((r for r in self._all_routes(force=True) if _text(r.get("id")) == rid), None)
        return self._route_public(raw, details=self._route_details(rid, force=True))

    def _verify_route(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        rid = _text(record.get("id"))
        raw = next((r for r in self._all_routes(force=True) if _text(r.get("id")) == rid), None)
        if not raw:
            return ["工艺路线不存在: {}".format(rid)]
        current = self._route_public(raw, details=self._route_details(rid, force=True))
        return self._route_conflicts(current, spec, ctx)

    def _approve_route(self, spec: dict, ctx: dict) -> dict:
        ref = spec.get("route")
        raw = self._resolve_route(ref, required=True)
        rid = _text(raw.get("id"))
        if _int(raw.get("audit"), 0, "是否审核") != 1:
            self._data("POST", "/main-data/workstation-route-definition/audit",
                       {"ids": [rid], "audit": 1})
            self._invalidate("routes")
            raw = self._resolve_route(rid, required=True)
        refresh = next((r for r in self._all_routes(force=True) if _text(r.get("id")) == rid), raw)
        if _int(refresh.get("audit"), 0, "是否审核") != 1:
            raise AdapterError("工艺路线审核后仍未变为已审核: {}".format(rid))
        return {
            "id": rid,
            "route_id": rid,
            "ids": [rid],
            "audit": 1,
            "status": "approved",
            "name": refresh.get("name") or "",
        }

    def _verify_route_approve(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        rid = _text(spec.get("route")) or _text(record.get("route_id")) or _text(record.get("id"))
        row = next((r for r in self._all_routes(force=True) if _text(r.get("id")) == rid), None)
        if not row:
            return ["工艺路线不存在: {}".format(rid)]
        if _int(row.get("audit"), 0, "是否审核") != 1:
            return ["工艺路线尚未审核: {}".format(rid)]
        return []

    # ---------------- product_device_procedure_constraint.ensure ----------------
    def _expected_constraints(self, spec: dict) -> list[dict]:
        product = self._resolve_product(spec.get("product"), required=True)
        default_beat = _number(spec.get("default_standard_beat_seconds"), 300, "默认标准节拍")
        result = []
        for proc_item in spec.get("procedures") or []:
            proc = self._resolve_procedure(proc_item.get("procedure"), required=True)
            devices = proc_item.get("devices") or []
            for idx, dev_item in enumerate(devices):
                if isinstance(dev_item, dict):
                    dev_ref = dev_item.get("device")
                    sort_val = dev_item.get("device_sort", idx + 1)
                    beat = dev_item.get("standard_beat_seconds")
                    dtype_ref = dev_item.get("device_type")
                else:
                    dev_ref, sort_val, beat, dtype_ref = dev_item, idx + 1, None, None
                dev = self._resolve_device(dev_ref, required=True)
                if beat is None:
                    beat = proc_item.get("standard_beat_seconds")
                if beat is None:
                    beat = default_beat
                dtype = self._resolve_device_type(dtype_ref, required=False)
                result.append({
                    "product_id": _text(product.get("id")),
                    "procedure_id": _text(proc.get("id")),
                    "procedure_name": proc.get("name") or "",
                    "device_id": _text(dev.get("id")),
                    "device_name": dev.get("deviceName") or "",
                    "device_type_id": _text(dtype.get("id")) if dtype else _text(dev.get("deviceTypeId")),
                    "device_sort": _int(sort_val, idx + 1, "设备顺序"),
                    "beat_seconds": beat,
                })
        if not result:
            raise AdapterError("product_device_procedure_constraint.ensure 至少需要 1 条工序设备约束")
        return result

    def _constraint_aggregate(self, product_id: str, constraints: list[dict], beats: list[dict]) -> dict:
        con_ids = [_text(x.get("id")) for x in constraints]
        beat_ids = [_text(x.get("id")) for x in beats]
        return {
            "id": _aggregate_id("composite:constraint", [product_id] + con_ids + beat_ids),
            "product_id": product_id,
            "constraints": [self._constraint_public(x) for x in constraints],
            "standard_beats": [self._beat_public(x) for x in beats],
        }

    def _find_constraint(self, spec: dict, ctx: dict) -> list[dict]:
        expected = self._expected_constraints(spec)
        product_id = expected[0]["product_id"]
        all_constraints = self._all_constraints()
        all_beats = self._all_beats()
        constraints = []
        beats = []
        for exp in expected:
            row = next((x for x in all_constraints
                        if _text(x.get("productId")) == exp["product_id"]
                        and _text(x.get("procedureId")) == exp["procedure_id"]
                        and _text(x.get("deviceId")) == exp["device_id"]), None)
            if not row:
                return []
            constraints.append(row)
            if _flag(spec.get("include_standard_beats"), True):
                beat = next((x for x in all_beats
                             if _text(x.get("productId")) == exp["product_id"]
                             and _text(x.get("procedureId")) == exp["procedure_id"]
                             and _text(x.get("deviceId")) == exp["device_id"]
                             and _text(x.get("deviceTypeId")) == exp["device_type_id"]), None)
                if not beat:
                    return []
                beats.append(beat)
        return [self._attach_owner(self._constraint_aggregate(product_id, constraints, beats), "constraint", product_id)]

    def _constraint_conflicts(self, record: dict, spec: dict) -> list[str]:
        issues = []
        expected = self._expected_constraints(spec)
        cons = {(x["procedure_id"], x["device_id"]): x for x in record.get("constraints") or []}
        beats = {(x["procedure_id"], x["device_id"]): x for x in record.get("standard_beats") or []}
        for exp in expected:
            c = cons.get((exp["procedure_id"], exp["device_id"]))
            if not c:
                issues.append("缺少产品设备工序约束: {} / {}".format(exp["procedure_name"], exp["device_name"]))
                continue
            if not c.get("enabled"):
                issues.append("产品设备工序约束未启用: {} / {}".format(exp["procedure_name"], exp["device_name"]))
            if _int(c.get("device_sort"), 0, "设备顺序") != exp["device_sort"]:
                issues.append("产品设备工序约束设备顺序不一致: {} / {}".format(exp["procedure_name"], exp["device_name"]))
            if _flag(spec.get("include_standard_beats"), True):
                beat = beats.get((exp["procedure_id"], exp["device_id"]))
                if not beat:
                    issues.append("缺少标准节拍: {} / {}".format(exp["procedure_name"], exp["device_name"]))
                else:
                    exp_val, exp_unit = _beat_unit(exp["beat_seconds"])
                    if not _same_num(beat.get("value"), exp_val) or _int(beat.get("unit_type"), 0, "节拍单位") != exp_unit:
                        issues.append("标准节拍不一致: {} / {} 期望 {}{}".format(
                            exp["procedure_name"], exp["device_name"], exp_val,
                            {0: "s", 1: "min", 2: "h"}.get(exp_unit, "")))
        if _flag(spec.get("disable_extra_constraints"), True):
            expected_pairs = {(x["procedure_id"], x["device_id"]) for x in expected}
            expected_procs = {x["procedure_id"] for x in expected}
            extras = [c for c in record.get("constraints") or []
                      if c.get("enabled") and c.get("procedure_id") in expected_procs
                      and (c.get("procedure_id"), c.get("device_id")) not in expected_pairs]
            if extras:
                issues.append("同产品同工序存在额外有效约束 {} 条".format(len(extras)))
        return issues

    def _constraint_create_missing(self, spec: dict, ctx: dict, *, update_existing: bool = False) -> dict:
        expected = self._expected_constraints(spec)
        product_id = expected[0]["product_id"]
        product = self._resolve_product(product_id, required=True)
        constraints_all = self._all_constraints(force=True)
        disabled = 0
        if _flag(spec.get("disable_extra_constraints"), True):
            expected_pairs = {(x["procedure_id"], x["device_id"]) for x in expected}
            expected_procs = {x["procedure_id"] for x in expected}
            for row in constraints_all:
                if (_text(row.get("productId")) == product_id
                        and _text(row.get("procedureId")) in expected_procs
                        and (_text(row.get("procedureId")), _text(row.get("deviceId"))) not in expected_pairs
                        and _flag(row.get("enableInd"), False)):
                    payload = copy.deepcopy(row)
                    payload["enableInd"] = 0
                    self._data("PUT", "/plan/product-device-procedure-constraint", payload)
                    disabled += 1
            if disabled:
                self._invalidate("constraints")
                constraints_all = self._all_constraints(force=True)
        con_rows = []
        beat_rows = []
        for exp in expected:
            row = next((x for x in constraints_all
                        if _text(x.get("productId")) == exp["product_id"]
                        and _text(x.get("procedureId")) == exp["procedure_id"]
                        and _text(x.get("deviceId")) == exp["device_id"]), None)
            if row:
                if (_int(row.get("deviceSort"), 1, "设备顺序") != exp["device_sort"]
                        or not _flag(row.get("enableInd"), True)):
                    if not update_existing:
                        raise AdapterError("已有产品设备工序约束不一致，拒绝覆盖: {} / {}".format(
                            exp["procedure_name"], exp["device_name"]))
                    payload = copy.deepcopy(row)
                    payload["deviceSort"] = exp["device_sort"]
                    payload["enableInd"] = 1
                    self._data("PUT", "/plan/product-device-procedure-constraint", payload)
                    self._invalidate("constraints")
                    row = next((x for x in self._all_constraints(force=True)
                                if _text(x.get("id")) == _text(row.get("id"))), payload)
                con_rows.append(row)
            else:
                payload = {
                    "productId": exp["product_id"],
                    "productSeriesId": _text(product.get("productSeriesId")),
                    "procedureId": exp["procedure_id"],
                    "deviceId": exp["device_id"],
                    "deviceSort": exp["device_sort"],
                    "enableInd": 1,
                }
                if exp.get("device_type_id"):
                    payload["deviceTypeId"] = exp["device_type_id"]
                self._data("POST", "/plan/product-device-procedure-constraint", payload)
                self._invalidate("constraints")
                row = next((x for x in self._all_constraints(force=True)
                            if _text(x.get("productId")) == exp["product_id"]
                            and _text(x.get("procedureId")) == exp["procedure_id"]
                            and _text(x.get("deviceId")) == exp["device_id"]), None)
                if not row:
                    raise AdapterError("产品设备工序约束创建后无法回读: {} / {}".format(
                        exp["procedure_name"], exp["device_name"]))
                con_rows.append(row)
            if _flag(spec.get("include_standard_beats"), True):
                beat_rows.append(self._ensure_standard_beat(exp, update_existing=update_existing))
        self._invalidate("constraints", "beats")
        return self._constraint_aggregate(product_id, con_rows, beat_rows)

    def _ensure_standard_beat(self, exp: dict, *, update_existing: bool = False) -> dict:
        value, unit_type = _beat_unit(exp["beat_seconds"])
        key_payload = {
            "mouldId": "-1", "mouldCategoryId": "-1", "enableInd": 1,
            "productId": exp["product_id"], "procedureId": exp["procedure_id"],
            "deviceTypeId": exp["device_type_id"], "deviceId": exp["device_id"],
        }
        existing = _records(self._data("POST", "/main-data/standard-beat-setting/exist", key_payload))
        existing = next((x for x in existing
                         if _text(x.get("productId")) == exp["product_id"]
                         and _text(x.get("procedureId")) == exp["procedure_id"]
                         and _text(x.get("deviceId")) == exp["device_id"]
                         and _text(x.get("deviceTypeId")) == exp["device_type_id"]), existing[0] if existing else None)
        if existing:
            if (_same_num(existing.get("standardBeatValue"), value)
                    and _int(existing.get("unitType"), 0, "节拍单位") == unit_type
                    and _flag(existing.get("enableInd"), True)):
                return existing
            if not update_existing:
                raise AdapterError("已有标准节拍不一致，拒绝覆盖: {} / {}".format(
                    exp["procedure_name"], exp["device_name"]))
            payload = copy.deepcopy(existing)
            payload["standardBeatValue"] = value
            payload["unitType"] = unit_type
            payload["enableInd"] = 1
            self._data("PUT", "/main-data/standard-beat-setting", payload)
            self._invalidate("beats")
            return self._find_beat(exp) or payload
        payload = dict(key_payload)
        payload.update({"standardBeatValue": value, "unitType": unit_type, "extension": {}})
        self._data("POST", "/main-data/standard-beat-setting", payload)
        self._invalidate("beats")
        row = self._find_beat(exp)
        if not row:
            raise AdapterError("标准节拍创建后无法回读: {} / {}".format(
                exp["procedure_name"], exp["device_name"]))
        return row

    def _find_beat(self, exp: dict):
        for x in self._all_beats(force=True):
            if (_text(x.get("productId")) == exp["product_id"]
                    and _text(x.get("procedureId")) == exp["procedure_id"]
                    and _text(x.get("deviceId")) == exp["device_id"]
                    and _text(x.get("deviceTypeId")) == exp["device_type_id"]):
                return x
        return None

    def _verify_constraint(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        product_id = _text(record.get("product_id"))
        con_ids = {_text(c.get("id")) for c in record.get("constraints") or [] if _text(c.get("id"))}
        beat_ids = {_text(b.get("id")) for b in record.get("standard_beats") or [] if _text(b.get("id"))}
        all_c = self._all_constraints(force=True)
        all_b = self._all_beats(force=True)
        constraints = [x for x in all_c if _text(x.get("id")) in con_ids]
        beats = [x for x in all_b if _text(x.get("id")) in beat_ids]
        current = self._constraint_aggregate(product_id, constraints, beats)
        return self._constraint_conflicts(current, spec)

    # ---------------- alloy_contamination_rule.ensure / approve ----------------
    def _alloy_key(self, item: dict) -> tuple[str, str]:
        return _text(item.get("source_material_grade")), _text(item.get("target_material_grade"))

    def _find_alloy_rule(self, item: dict):
        source, target = self._alloy_key(item)
        matches = [r for r in self._all_rules()
                   if _text(r.get("sourceGrade")) == source and _text(r.get("targetGrade")) == target]
        if len(matches) > 1:
            raise AdapterError("合金污染规则匹配到多条: {} -> {}".format(source or "(任意)", target))
        return matches[0] if matches else None

    def _alloy_aggregate(self, rows: list[dict]) -> dict:
        items = [self._alloy_public(r) for r in rows]
        ids = [x["id"] for x in items]
        return {
            "id": _aggregate_id("composite:alloy_rule", ids),
            "ids": ids,
            "items": items,
            "count": len(items),
        }

    def _alloy_conflicts(self, record: dict, spec: dict) -> list[str]:
        issues = []
        current = {}
        for row in record.get("items") or []:
            current[(_text(row.get("source_material_grade")), _text(row.get("target_material_grade")))] = row
        for item in spec.get("rules") or []:
            key = self._alloy_key(item)
            if not key[1]:
                issues.append("合金污染规则缺少 target_material_grade")
                continue
            row = current.get(key)
            if not row:
                issues.append("缺少合金污染规则: {} -> {}".format(key[0] or "(任意)", key[1]))
                continue
            expected_need = 1 if _flag(item.get("need_wash"), False) else 0
            actual_need = 1 if row.get("need_wash") else 0
            if expected_need != actual_need:
                issues.append("规则 {} -> {} 是否洗炉不一致".format(key[0] or "(任意)", key[1]))
            expected_count = _int(item.get("wash_times"), 1, "洗炉次数")
            if _int(row.get("wash_times"), 1, "洗炉次数") != expected_count:
                issues.append("规则 {} -> {} 洗炉次数不一致".format(key[0] or "(任意)", key[1]))
            expected_priority = _alloy_priority(item.get("priority"), 0)
            if _alloy_priority(row.get("priority"), 0) != expected_priority:
                issues.append("规则 {} -> {} 优先级不一致".format(key[0] or "(任意)", key[1]))
            desc = item.get("rule_description")
            if desc is not None and _text(row.get("rule_description")) != _text(desc):
                issues.append("规则 {} -> {} 说明不一致".format(key[0] or "(任意)", key[1]))
            if "enabled" in item and item.get("enabled") is not None and not _flag(item.get("enabled"), True):
                issues.append("当前航材接口不支持停用合金污染规则")
        return issues

    def _find_alloy(self, spec: dict, ctx: dict) -> list[dict]:
        rules = spec.get("rules") or []
        if not rules:
            return []
        rows = []
        for item in rules:
            try:
                row = self._find_alloy_rule(item)
            except AdapterError:
                return []
            if not row:
                return []
            rows.append(row)
        return [self._attach_owner(self._alloy_aggregate(rows), "alloy_rule", rows[0].get("id"))]

    def _create_alloy(self, spec: dict, ctx: dict) -> dict:
        rules = spec.get("rules") or []
        if not rules:
            raise AdapterError("alloy_contamination_rule.ensure 至少需要 1 条规则")
        rows = []
        for item in rules:
            source, target = self._alloy_key(item)
            if not target:
                raise AdapterError("合金污染规则需要 target_material_grade")
            if "enabled" in item and item.get("enabled") is not None and not _flag(item.get("enabled"), True):
                raise AdapterError("当前航材接口不支持停用合金污染规则: {} -> {}".format(source or "(任意)", target))
            existing = self._find_alloy_rule(item)
            if existing:
                issues = self._alloy_conflicts(self._alloy_aggregate([existing]), {"rules": [item]})
                if issues:
                    raise AdapterError("已有合金污染规则配置不一致，拒绝覆盖: {}; {}".format(
                        "{} -> {}".format(source or "(任意)", target), "; ".join(issues)))
                rows.append(existing)
                continue
            payload = {
                "sourceGrade": source,
                "targetGrade": target,
                "washInd": 1 if _flag(item.get("need_wash"), False) else 0,
                "washCount": _int(item.get("wash_times"), 1, "洗炉次数"),
                "priority": _alloy_priority(item.get("priority"), 0),
                "ruleDesc": _text(item.get("rule_description")),
            }
            self._data("POST", "/plan/alloy-contamination-rule", payload)
            self._invalidate("alloy_rules")
            row = self._find_alloy_rule(item)
            if not row:
                raise AdapterError("合金污染规则创建后无法回读: {} -> {}".format(source or "(任意)", target))
            self._mark_owned("alloy_rule", row.get("id"), ctx)
            rows.append(row)
        self._invalidate("alloy_rules")
        return self._alloy_aggregate(rows)

    def _update_alloy(self, record: dict, spec: dict, ctx: dict) -> dict:
        rows = []
        for item in spec.get("rules") or []:
            existing = self._find_alloy_rule(item)
            if not existing:
                raise AdapterError("待更新合金污染规则不存在: {} -> {}".format(
                    item.get("source_material_grade") or "(任意)", item.get("target_material_grade")))
            payload = copy.deepcopy(existing)
            payload["washInd"] = 1 if _flag(item.get("need_wash"), False) else 0
            payload["washCount"] = _int(item.get("wash_times"), 1, "洗炉次数")
            payload["priority"] = _alloy_priority(item.get("priority"), 0)
            if item.get("rule_description") is not None:
                payload["ruleDesc"] = _text(item.get("rule_description"))
            self._data("PUT", "/plan/alloy-contamination-rule", payload)
            self._invalidate("alloy_rules")
            row = self._find_alloy_rule(item)
            if not row:
                raise AdapterError("合金污染规则更新后无法回读")
            rows.append(row)
        return self._alloy_aggregate(rows)

    def _verify_alloy(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        ids = {_text(x) for x in record.get("ids") or []}
        rows = [r for r in self._all_rules(force=True) if _text(r.get("id")) in ids]
        if not rows:
            return ["合金污染规则不存在"]
        return self._alloy_conflicts(self._alloy_aggregate(rows), spec)

    def _approve_alloy(self, spec: dict, ctx: dict) -> dict:
        ids = spec.get("rule_ids") or []
        if not isinstance(ids, list):
            ids = [ids] if _text(ids) else []
        ids = [_text(x) for x in ids if _text(x)]
        if not ids:
            raise AdapterError("alloy_contamination_rule.approve 需要 rule_ids")
        rows = [r for r in self._all_rules(force=True) if _text(r.get("id")) in set(ids)]
        if len(rows) != len(ids):
            raise AdapterError("部分合金污染规则不存在: {}".format(ids))
        pending = [_text(r.get("id")) for r in rows if _int(r.get("auditInd"), 0, "是否审核") != 1]
        if pending:
            # 该接口接收 JSON 字符串数组
            self._data("POST", "/plan/alloy-contamination-rule/audit", pending)
            self._invalidate("alloy_rules")
            rows = [r for r in self._all_rules(force=True) if _text(r.get("id")) in set(ids)]
        audited = [r for r in rows if _int(r.get("auditInd"), 0, "是否审核") == 1]
        if len(audited) != len(ids):
            raise AdapterError("合金污染规则审核后仍有未审核记录: {}".format(
                [r.get("id") for r in rows if _int(r.get("auditInd"), 0, "是否审核") != 1]))
        return {
            "id": _aggregate_id("composite:alloy_rule", ids),
            "ids": ids,
            "status": "approved",
            "audit_ind": 1,
        }

    def _verify_alloy_approve(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        ids = {_text(x) for x in (spec.get("rule_ids") or record.get("ids") or [])}
        rows = [r for r in self._all_rules(force=True) if _text(r.get("id")) in ids]
        if len(rows) != len(ids):
            return ["部分合金污染规则不存在"]
        pending = [_text(r.get("id")) for r in rows if _int(r.get("auditInd"), 0, "是否审核") != 1]
        return ["合金污染规则未审核: {}".format(", ".join(pending))] if pending else []

    # ---------------- wash_product_definition.ensure ----------------
    def _expected_wash_items(self, spec: dict) -> list[dict]:
        result = []
        for item in spec.get("items") or []:
            product = self._resolve_product(item.get("wash_product"), required=True)
            result.append({
                "wash_product_id": _text(product.get("id")),
                "wash_product_code": product.get("productCode") or "",
                "wash_product_name": product.get("productName") or "",
                "wash_type_code": _wash_type(item.get("wash_type"), 0),
                "priority": _int(item.get("priority"), 0, "洗炉产品优先级"),
            })
        return result

    def _wash_conflicts(self, record: dict, spec: dict) -> list[str]:
        issues = []
        target = self._resolve_product(spec.get("target_product"), required=False)
        if target and _text(record.get("target_product_id")) != _text(target.get("id")):
            issues.append("洗炉产品定义的目标产品不一致")
        current = {_text(x.get("wash_product_id")): x for x in record.get("items") or []}
        for item in self._expected_wash_items(spec):
            row = current.get(item["wash_product_id"])
            if not row:
                issues.append("缺少洗炉产品: {}".format(item["wash_product_code"] or item["wash_product_id"]))
                continue
            if _int(row.get("wash_type_code"), 0, "洗炉料类型") != item["wash_type_code"]:
                issues.append("洗炉产品 {} 类型不一致".format(item["wash_product_code"]))
            if _int(row.get("priority"), 0, "优先级") != item["priority"]:
                issues.append("洗炉产品 {} 优先级不一致".format(item["wash_product_code"]))
        return issues

    def _find_wash_def(self, spec: dict, ctx: dict) -> list[dict]:
        target = self._resolve_product(spec.get("target_product"), required=False)
        if not target:
            return []
        main = next((x for x in self._all_wash_defs() if _text(x.get("targetProductId")) == _text(target.get("id"))), None)
        if not main:
            return []
        details = [x for x in self._all_wash_details() if _text(x.get("washProductDefinitionId")) == _text(main.get("id"))]
        current_ids = {_text(x.get("washProductId")) for x in details}
        for item in spec.get("items") or []:
            product = self._resolve_product(item.get("wash_product"), required=False)
            if not product or _text(product.get("id")) not in current_ids:
                return []
        return [self._attach_owner(self._wash_def_public(main, details), "wash_def", main.get("id"))]

    def _create_wash_def(self, spec: dict, ctx: dict) -> dict:
        target = self._resolve_product(spec.get("target_product"), required=True)
        tid = _text(target.get("id"))
        main = next((x for x in self._all_wash_defs() if _text(x.get("targetProductId")) == tid), None)
        if not main:
            data = self._data("POST", "/plan/wash-product-definition", {"targetProductId": tid})
            self._invalidate("wash_defs")
            new_id = _text(data.get("id")) if isinstance(data, dict) else _text(data)
            main = next((x for x in self._all_wash_defs(force=True) if _text(x.get("id")) == new_id), None) if new_id else None
            if not main:
                main = next((x for x in self._all_wash_defs(force=True) if _text(x.get("targetProductId")) == tid), None)
            if not main:
                raise AdapterError("洗炉产品定义创建后无法回读: targetProductId={}".format(tid))
        main_id = _text(main.get("id"))
        for item in self._expected_wash_items(spec):
            details = [x for x in self._all_wash_details(force=True)
                       if _text(x.get("washProductDefinitionId")) == main_id]
            existing = next((x for x in details if _text(x.get("washProductId")) == item["wash_product_id"]), None)
            if existing:
                if (_int(existing.get("washMaterialType"), 0, "洗炉料类型") != item["wash_type_code"]
                        or _int(existing.get("priority"), 0, "优先级") != item["priority"]):
                    raise AdapterError("已有洗炉产品定义不一致，拒绝覆盖: {}".format(item["wash_product_code"]))
                continue
            payload = {
                "washProductDefinitionId": main_id,
                "washProductId": item["wash_product_id"],
                "washMaterialType": item["wash_type_code"],
                "priority": item["priority"],
            }
            self._data("POST", "/plan/wash-product-detail", payload)
            self._invalidate("wash_details")
            self._mark_owned("wash_detail", item["wash_product_id"], ctx)
        self._invalidate("wash_defs", "wash_details")
        main = next((x for x in self._all_wash_defs(force=True) if _text(x.get("id")) == main_id), main)
        details = [x for x in self._all_wash_details(force=True)
                   if _text(x.get("washProductDefinitionId")) == main_id]
        return self._wash_def_public(main, details)

    def _update_wash_def(self, record: dict, spec: dict, ctx: dict) -> dict:
        main_id = _text(record.get("id"))
        main = next((x for x in self._all_wash_defs(force=True) if _text(x.get("id")) == main_id), None)
        if not main:
            raise AdapterError("洗炉产品定义主表不存在: {}".format(main_id))
        for item in self._expected_wash_items(spec):
            details = [x for x in self._all_wash_details(force=True)
                       if _text(x.get("washProductDefinitionId")) == main_id]
            existing = next((x for x in details if _text(x.get("washProductId")) == item["wash_product_id"]), None)
            if existing:
                payload = copy.deepcopy(existing)
                payload["washMaterialType"] = item["wash_type_code"]
                payload["priority"] = item["priority"]
                self._data("PUT", "/plan/wash-product-detail", payload)
            else:
                self._data("POST", "/plan/wash-product-detail", {
                    "washProductDefinitionId": main_id,
                    "washProductId": item["wash_product_id"],
                    "washMaterialType": item["wash_type_code"],
                    "priority": item["priority"],
                })
            self._invalidate("wash_details")
        details = [x for x in self._all_wash_details(force=True)
                   if _text(x.get("washProductDefinitionId")) == main_id]
        return self._wash_def_public(main, details)

    def _verify_wash_def(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        main_id = _text(record.get("id"))
        main = next((x for x in self._all_wash_defs(force=True) if _text(x.get("id")) == main_id), None)
        if not main:
            return ["洗炉产品定义不存在: {}".format(main_id)]
        details = [x for x in self._all_wash_details(force=True)
                   if _text(x.get("washProductDefinitionId")) == main_id]
        return self._wash_conflicts(self._wash_def_public(main, details), spec)

    # ---------------- crucible_ledger.ensure ----------------
    def _expected_crucible(self, spec: dict) -> dict:
        proc_ids = []
        for ref in spec.get("procedures") or []:
            proc_ids.append(_text(self._resolve_procedure(ref, required=True).get("id")))
        materials = sorted({_text(x) for x in (spec.get("material_grades") or []) if _text(x)})
        devices = []
        for idx, item in enumerate(spec.get("devices") or []):
            if isinstance(item, dict):
                dev = self._resolve_device(item.get("device"), required=True)
                capacity = _number(item.get("capacity"), None, "坩埚容量")
                change_time = item.get("replacement_time_hours", item.get("change_time"))
                change_time = _number(change_time, None, "更换时间")
                first_wash = 1 if _flag(item.get("first_piece_wash"), False) else 0
                wash_after_unload = _number(item.get("wash_after_unload"), None, "卸载后洗炉")
            else:
                dev = self._resolve_device(item, required=True)
                capacity, change_time, first_wash, wash_after_unload = None, None, 0, None
            devices.append({
                "device_id": _text(dev.get("id")),
                "device_name": dev.get("deviceName") or "",
                "capacity": capacity,
                "change_time": change_time,
                "first_wash_ind": first_wash,
                "wash_after_unload": wash_after_unload,
            })
        return {
            "name": _text(spec.get("name")),
            "name_no": _text(spec.get("name_no")),
            "life": _int(spec.get("life"), 0, "坩埚寿命"),
            "enabled": _flag(spec.get("enabled"), True),
            "remark": spec.get("remark"),
            "procedure_ids": sorted(set(proc_ids)),
            "material_grades": materials,
            "devices": devices,
        }

    def _crucible_conflicts(self, record: dict, spec: dict) -> list[str]:
        issues = []
        exp = self._expected_crucible(spec)
        if exp["name"] and _text(record.get("name")) != exp["name"]:
            issues.append("坩埚名称不一致")
        if exp["name_no"] and _text(record.get("name_no")) != exp["name_no"]:
            issues.append("坩埚名称编号不一致")
        if _int(record.get("life"), 0, "坩埚寿命") != exp["life"]:
            issues.append("坩埚寿命不一致: 期望 {} 实际 {}".format(exp["life"], record.get("life")))
        if bool(record.get("enabled")) != exp["enabled"]:
            issues.append("坩埚启用状态不一致")
        if _text(exp["remark"]) and _text(record.get("remark")) != _text(exp["remark"]):
            issues.append("坩埚备注不一致")
        actual_procs = set(record.get("procedure_ids") or [])
        missing_procs = [x for x in exp["procedure_ids"] if x not in actual_procs]
        if missing_procs:
            issues.append("坩埚缺少可生产工序: {}".format(", ".join(missing_procs)))
        actual_grades = set(record.get("material_grades") or [])
        missing_grades = [x for x in exp["material_grades"] if x not in actual_grades]
        if missing_grades:
            issues.append("坩埚缺少可生产材料牌号: {}".format(", ".join(missing_grades)))
        actual_devs = {_text(x.get("device_id")): x for x in record.get("devices") or []}
        for item in exp["devices"]:
            row = actual_devs.get(item["device_id"])
            if not row:
                issues.append("坩埚缺少可生产设备: {}".format(item["device_name"] or item["device_id"]))
                continue
            if item["capacity"] is not None and not _same_num(row.get("capacity"), item["capacity"]):
                issues.append("坩埚设备容量不一致: {}".format(item["device_name"] or item["device_id"]))
            if item["change_time"] is not None and not _same_num(row.get("change_time"), item["change_time"]):
                issues.append("坩埚更换时间不一致: {}".format(item["device_name"] or item["device_id"]))
            if _int(row.get("first_wash_ind"), 0, "首件洗炉") != item["first_wash_ind"]:
                issues.append("坩埚是否首件洗炉不一致: {}".format(item["device_name"] or item["device_id"]))
            if item["wash_after_unload"] is not None and not _same_num(row.get("wash_after_unload"), item["wash_after_unload"]):
                issues.append("坩埚卸载后洗炉不一致: {}".format(item["device_name"] or item["device_id"]))
        return issues

    def _find_crucible(self, spec: dict, ctx: dict) -> list[dict]:
        name = _text(spec.get("name"))
        name_no = _text(spec.get("name_no"))
        candidates = {}
        for row in self._all_crucibles():
            if (_text(row.get("name")) == name and name) or (_text(row.get("code")) == name_no and name_no):
                candidates[_text(row.get("id"))] = row
        return [self._attach_owner(self._crucible_public(row), "crucible", row.get("id"))
                for row in candidates.values()]

    def _crucible_mutation(self, spec: dict, ctx: dict, *, update_existing: bool = False) -> dict:
        exp = self._expected_crucible(spec)
        if not exp["name"]:
            raise AdapterError("crucible_ledger.ensure 需要 name")
        if not exp["name_no"]:
            raise AdapterError("crucible_ledger.ensure 需要 name_no")
        candidates = []
        for row in self._all_crucibles(force=True):
            if _text(row.get("name")) == exp["name"] or _text(row.get("code")) == exp["name_no"]:
                candidates.append(row)
        if len(candidates) > 1:
            raise AdapterError("坩埚台账名称/名称编号匹配到多条记录")
        if candidates:
            main = candidates[0]
            if update_existing:
                payload = copy.deepcopy(main)
                payload["name"] = exp["name"]
                if _text(payload.get("code")) != exp["name_no"]:
                    payload["code"] = exp["name_no"]
                payload["crucibleLife"] = exp["life"]
                payload["enableInd"] = 1 if exp["enabled"] else 0
                if exp["remark"] is not None:
                    payload["remark"] = _text(exp["remark"])
                self._data("PUT", "/plan/crucible-definition", payload)
                self._invalidate("crucibles")
                main = next((r for r in self._all_crucibles(force=True)
                             if _text(r.get("id")) == _text(main.get("id"))), None)
                if not main:
                    raise AdapterError("坩埚台账更新后无法回读")
        else:
            payload = {
                "name": exp["name"],
                "code": exp["name_no"],
                "enableInd": 1 if exp["enabled"] else 0,
                "crucibleLife": exp["life"],
                "remark": _text(exp["remark"]),
            }
            data = self._data("POST", "/plan/crucible-definition", payload)
            self._invalidate("crucibles")
            new_id = _text(data.get("id")) if isinstance(data, dict) else _text(data)
            main = next((r for r in self._all_crucibles(force=True) if _text(r.get("id")) == new_id), None) if new_id else None
            if not main:
                main = next((r for r in self._all_crucibles(force=True) if _text(r.get("code")) == exp["name_no"]), None)
            if not main:
                raise AdapterError("坩埚台账创建后无法回读: {}".format(exp["name"]))
            self._mark_owned("crucible", main.get("id"), ctx)
        cid = _text(main.get("id"))
        # 工序页签
        existing_procs = [x for x in self._all_crucible_processes(force=True)
                          if _text(x.get("crucibleDefinitionId")) == cid]
        by_proc = {_text(x.get("procedureId")): x for x in existing_procs}
        for pid in exp["procedure_ids"]:
            if pid not in by_proc:
                self._data("POST", "/plan/crucible-process-definition",
                           {"crucibleDefinitionId": cid, "procedureId": pid})
                self._invalidate("crucible_procs")
        # 材料页签
        existing_mats = [x for x in self._all_crucible_materials(force=True)
                         if _text(x.get("crucibleDefinitionId")) == cid]
        by_grade = {_text(x.get("materialGrade")): x for x in existing_mats}
        for grade in exp["material_grades"]:
            if grade not in by_grade:
                self._data("POST", "/plan/crucible-material-definition",
                           {"crucibleDefinitionId": cid, "materialGrade": grade})
                self._invalidate("crucible_mats")
        # 设备页签
        existing_devs = [x for x in self._all_crucible_devices(force=True)
                         if _text(x.get("crucibleDefinitionId")) == cid]
        by_dev = {_text(x.get("deviceId")): x for x in existing_devs}
        for item in exp["devices"]:
            row = by_dev.get(item["device_id"])
            if row:
                changed = False
                payload = copy.deepcopy(row)
                if item["capacity"] is not None and not _same_num(row.get("capacity"), item["capacity"]):
                    payload["capacity"] = item["capacity"]
                    changed = True
                if item["change_time"] is not None and not _same_num(row.get("changeTime"), item["change_time"]):
                    payload["changeTime"] = item["change_time"]
                    changed = True
                if _int(row.get("firstWashInd"), 0, "首件洗炉") != item["first_wash_ind"]:
                    payload["firstWashInd"] = item["first_wash_ind"]
                    changed = True
                if item["wash_after_unload"] is not None and not _same_num(row.get("washAfterUnload"), item["wash_after_unload"]):
                    payload["washAfterUnload"] = item["wash_after_unload"]
                    changed = True
                if changed:
                    if not update_existing:
                        raise AdapterError("已有坩埚设备页签配置不一致，拒绝覆盖: {}".format(item["device_name"]))
                    self._data("PUT", "/plan/crucible-device-definition", payload)
                    self._invalidate("crucible_devs")
            else:
                payload = {
                    "crucibleDefinitionId": cid,
                    "deviceId": item["device_id"],
                    "changeTime": item["change_time"] if item["change_time"] is not None else 0,
                    "capacity": item["capacity"] if item["capacity"] is not None else 0,
                    "firstWashInd": item["first_wash_ind"],
                }
                if item["wash_after_unload"] is not None:
                    payload["washAfterUnload"] = item["wash_after_unload"]
                self._data("POST", "/plan/crucible-device-definition", payload)
                self._invalidate("crucible_devs")
        self._invalidate("crucibles", "crucible_procs", "crucible_mats", "crucible_devs")
        main = next((r for r in self._all_crucibles(force=True) if _text(r.get("id")) == cid), main)
        return self._crucible_public(main)

    def _verify_crucible(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        cid = _text(record.get("id"))
        main = next((r for r in self._all_crucibles(force=True) if _text(r.get("id")) == cid), None)
        if not main:
            return ["坩埚台账不存在: {}".format(cid)]
        current = self._crucible_public(main)
        return self._crucible_conflicts(current, spec)

    # ---------------- production_sub_order.ensure ----------------
    def _choose_route_for_product(self, product_id: str, ref=None) -> dict:
        rows = [r for r in self._all_routes()
                if _text(r.get("productId")) == _text(product_id)]
        if _text(ref):
            raw = self._resolve_route(ref, product_id=product_id, required=True)
        else:
            raw = next((r for r in rows
                        if _flag(r.get("enableInd"), False) and _int(r.get("audit"), 0, "是否审核") == 1
                        and _int(r.get("mainInd"), 0, "是否主工艺") == 1), None)
            if not raw:
                raw = next((r for r in rows
                            if _flag(r.get("enableInd"), False) and _int(r.get("audit"), 0, "是否审核") == 1), None)
            if not raw:
                raise AdapterError("产品 {} 没有已审核启用的工艺路线".format(product_id))
        if _text(raw.get("productId")) != _text(product_id):
            raise AdapterError("工艺路线不属于目标产品: {}".format(ref))
        if not _flag(raw.get("enableInd"), False) or _int(raw.get("audit"), 0, "是否审核") != 1:
            raise AdapterError("工艺路线未启用或未审核: {}".format(raw.get("name") or raw.get("id")))
        return raw

    def _ensure_production_order(self, spec: dict, product: dict, location: dict,
                                 start_ms: str, end_ms: str, quantity, ctx: dict):
        ref = spec.get("production_order")
        po_no = _text(spec.get("production_order_no"))
        sub_no = _text(spec.get("no"))
        create_flag = _flag(spec.get("create_production_order"), True)
        existing = None
        if _text(ref) or isinstance(ref, dict):
            existing = self._resolve_production_order(ref, required=False)
        if existing:
            return existing
        if not create_flag:
            if _text(ref) or isinstance(ref, dict):
                raise AdapterError("指定的生产订单不存在: {!r}".format(ref))
            return None
        if not po_no:
            po_no = sub_no or "HC-PO-{}".format(int(datetime.now(TZ).timestamp() * 1000))
        existing = next((r for r in self._all_production_orders()
                         if _text(r.get("productionOrder")) == po_no), None)
        if existing:
            return existing
        payload = {
            "productionOrder": po_no,
            "productId": _text(product.get("id")),
            "locationId": _text(location.get("id")),
            "startTime": start_ms,
            "endTime": end_ms,
            "orderNum": quantity,
            "status": 1,
            "enableInd": 1,
            "rework": 0,
            "extension": {},
        }
        data = self._data("POST", "/plan/planOrderMain", payload)
        self._invalidate("production_orders")
        new_id = _text(data.get("id")) if isinstance(data, dict) else _text(data)
        row = None
        if new_id:
            row = next((r for r in self._all_production_orders(force=True)
                        if _text(r.get("id")) == new_id), None)
        if not row:
            row = next((r for r in self._all_production_orders(force=True)
                        if _text(r.get("productionOrder")) == po_no), None)
        if not row:
            raise AdapterError("生产订单创建后无法回读: {}".format(po_no))
        self._mark_owned("production_order", row.get("id"), ctx)
        return row

    def _suborder_conflicts(self, record: dict, spec: dict) -> list[str]:
        issues = []
        product = self._resolve_product(spec.get("product"), required=False)
        if product and _text(record.get("product_id")) != _text(product.get("id")):
            issues.append("分单产品不一致")
        route = self._resolve_route(spec.get("route"), required=False) if _text(spec.get("route")) else None
        if route and _text(record.get("route_id")) != _text(route.get("id")):
            issues.append("分单工艺路线不一致")
        location = self._resolve_location(spec.get("location"), required=False)
        if location and _text(record.get("location_id")) != _text(location.get("id")):
            issues.append("分单地点组织不一致")
        expected_qty = _number(spec.get("quantity"), None, "分单数量")
        if expected_qty is not None and not _same_num(record.get("quantity"), expected_qty):
            issues.append("分单数量不一致: 期望 {} 实际 {}".format(expected_qty, record.get("quantity")))
        expected_start = _to_ms(spec.get("start_time"))
        expected_end = _to_ms(spec.get("end_time"))
        if expected_start and _text(record.get("start_time")) != expected_start:
            issues.append("分单开工日期不一致")
        if expected_end and _text(record.get("end_time")) != expected_end:
            issues.append("分单完工日期不一致")
        grade = _text(spec.get("material_grade"))
        product_grade = _text((product or {}).get("extension", {}).get("materialGrade")) if product else ""
        expected_grade = grade or product_grade
        if expected_grade and _text(record.get("material_grade")) != expected_grade:
            issues.append("分单材料牌号不一致: 期望 {} 实际 {}".format(expected_grade, record.get("material_grade")))
        po_ref = spec.get("production_order")
        po_no = _text(spec.get("production_order_no"))
        if po_no and _text(record.get("production_order_no")) != po_no:
            issues.append("生产订单号不一致")
        if _text(po_ref) and not isinstance(po_ref, dict) and _text(record.get("production_order_no")) != _text(po_ref) \
                and _text(record.get("production_order_id")) != _text(po_ref):
            # po_ref 可能是生产订单 ID 或订单号
            resolved = self._resolve_production_order(po_ref, required=False)
            if not resolved or _text(record.get("production_order_id")) != _text(resolved.get("id")):
                issues.append("关联生产订单不一致")
        return issues

    def _find_suborder(self, spec: dict, ctx: dict) -> list[dict]:
        no = _text(spec.get("no"))
        if not no:
            return []
        rows = [r for r in self._all_suborders() if _text(r.get("subProductionOrder")) == no]
        return [self._attach_owner(self._suborder_public(r), "sub_order", r.get("id")) for r in rows]

    def _create_suborder(self, spec: dict, ctx: dict) -> dict:
        product = self._resolve_product(spec.get("product"), required=True)
        if not _flag(product.get("enableInd"), True):
            raise AdapterError("分单产品未启用: {}".format(spec.get("product")))
        material_grade = _text(spec.get("material_grade")) or _text((product.get("extension") or {}).get("materialGrade"))
        product_grade = _text((product.get("extension") or {}).get("materialGrade"))
        if not material_grade:
            raise AdapterError("分单材料牌号为空：产品未维护 extension.materialGrade，请在 sub_order.material_grade 指定")
        if product_grade and material_grade != product_grade:
            raise AdapterError("分单材料牌号与产品不一致: 分单 {} 产品 {}".format(material_grade, product_grade))
        route = self._choose_route_for_product(_text(product.get("id")), spec.get("route"))
        location = self._resolve_location(spec.get("location"), required=True)
        quantity = _number(spec.get("quantity"), None, "分单数量")
        if quantity is None or quantity <= 0:
            raise AdapterError("分单数量必须大于 0")
        start_ms = _to_ms(spec.get("start_time"))
        end_ms = _to_ms(spec.get("end_time"))
        if not start_ms or not end_ms:
            raise AdapterError("分单 start_time/end_time 为必填")
        if int(end_ms) < int(start_ms):
            raise AdapterError("分单完工日期不能早于开工日期")
        production_order = self._ensure_production_order(spec, product, location, start_ms, end_ms, quantity, ctx)
        no = _text(spec.get("no"))
        ext = copy.deepcopy(spec.get("extension") if isinstance(spec.get("extension"), dict) else {})
        ext["materialGrade"] = material_grade
        if not _text(ext.get("planCompletionDate")):
            ext["planCompletionDate"] = end_ms
        payload = {
            "locationId": _text(location.get("id")),
            "subOrderNum": quantity,
            "productId": _text(product.get("id")),
            "status": 1,
            "enableInd": 1,
            "rework": 0,
            "auditInd": 0,
            "closeInd": 0,
            "issueInd": 0,
            "startTime": start_ms,
            "endTime": end_ms,
            "workstationRouteId": _text(route.get("id")),
            "extension": ext,
        }
        if no:
            payload["subProductionOrder"] = no
        if production_order:
            payload["productionOrder"] = production_order.get("productionOrder") or ""
            payload["planOrderId"] = _text(production_order.get("id"))
        data = self._data("POST", "/plan/plan-sub-order-main", payload)
        self._invalidate("suborders")
        new_id = _text(data.get("id")) if isinstance(data, dict) else _text(data)
        rows = self._all_suborders(force=True)
        raw = None
        if new_id:
            raw = next((r for r in rows if _text(r.get("id")) == new_id), None)
        if not raw and no:
            matches = [r for r in rows if _text(r.get("subProductionOrder")) == no]
            if len(matches) == 1:
                raw = matches[0]
        if not raw:
            raise AdapterError("生产订单分单创建后无法回读: {}".format(no or new_id))
        self._mark_owned("sub_order", raw.get("id"), ctx)
        return self._suborder_public(raw)

    def _update_suborder(self, record: dict, spec: dict, ctx: dict) -> dict:
        raw = next((r for r in self._all_suborders(force=True)
                    if _text(r.get("id")) == _text(record.get("id"))), None)
        if not raw:
            raise AdapterError("待更新分单不存在: {}".format(record.get("id")))
        payload = copy.deepcopy(raw)
        product = self._resolve_product(spec.get("product"), required=True)
        payload["productId"] = _text(product.get("id"))
        if _text(spec.get("route")):
            route = self._choose_route_for_product(_text(product.get("id")), spec.get("route"))
            payload["workstationRouteId"] = _text(route.get("id"))
        location = self._resolve_location(spec.get("location"), required=False)
        if location:
            payload["locationId"] = _text(location.get("id"))
        if spec.get("quantity") is not None:
            payload["subOrderNum"] = _number(spec.get("quantity"), None, "分单数量")
        start_ms = _to_ms(spec.get("start_time"))
        end_ms = _to_ms(spec.get("end_time"))
        if start_ms:
            payload["startTime"] = start_ms
        if end_ms:
            payload["endTime"] = end_ms
        ext = copy.deepcopy(payload.get("extension") if isinstance(payload.get("extension"), dict) else {})
        grade = _text(spec.get("material_grade")) or _text((product.get("extension") or {}).get("materialGrade"))
        if grade:
            ext["materialGrade"] = grade
        if isinstance(spec.get("extension"), dict):
            ext.update(copy.deepcopy(spec.get("extension")))
        payload["extension"] = ext
        self._data("PUT", "/plan/plan-sub-order-main", payload)
        self._invalidate("suborders")
        refreshed = next((r for r in self._all_suborders(force=True)
                          if _text(r.get("id")) == _text(record.get("id"))), None)
        if not refreshed:
            raise AdapterError("分单更新后无法回读")
        return self._suborder_public(refreshed)

    def _verify_suborder(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        raw = next((r for r in self._all_suborders(force=True)
                    if _text(r.get("id")) == _text(record.get("id"))), None)
        if not raw:
            return ["生产订单分单不存在: {}".format(record.get("id"))]
        return self._suborder_conflicts(self._suborder_public(raw), spec)

    # ---------------- furnace_plan.ensure ----------------
    def _expected_furnace_plans(self, spec: dict) -> list[dict]:
        mode = _text(spec.get("mode") or "merge").lower()
        sub_refs = spec.get("sub_orders") or []
        subs = [self._resolve_suborder(ref, required=True) for ref in sub_refs]
        allocations = spec.get("allocations") or []
        if mode == "merge":
            if len(subs) < 2:
                raise AdapterError("合单模式至少需要 2 条分单")
            grades = {_text((s.get("extension") or {}).get("materialGrade")) for s in subs}
            if len(grades) > 1:
                raise AdapterError("合单分单材料牌号不一致: {}".format(sorted(grades)))
        result = []
        for idx, item in enumerate(allocations):
            sub_ref = item.get("sub_order")
            if _text(sub_ref) or isinstance(sub_ref, dict):
                sub = self._resolve_suborder(sub_ref, required=True)
            elif len(subs) == 1:
                sub = subs[0]
            elif mode == "merge" and len(subs) >= 1:
                sub = subs[0]
            else:
                raise AdapterError("熔炼炉计划分配项缺少 sub_order")
            if mode == "generate" and _text(sub.get("id")) not in {_text(x.get("id")) for x in subs}:
                raise AdapterError("generate 模式的分配项不在 sub_orders 中: {}".format(sub_ref))
            device_ref = item.get("device")
            device = self._resolve_device(device_ref, required=True)
            proc = self._resolve_procedure(item.get("procedure"), required=True)
            route_ref = item.get("route")
            if _text(route_ref) or isinstance(route_ref, dict):
                route = self._resolve_route(route_ref, product_id=_text(sub.get("productId")), required=True)
            else:
                route = self._resolve_route(_text(sub.get("workstationRouteId")), required=True)
            qty = _number(item.get("planned_quantity"), None, "熔炼炉计划产量")
            if qty is None:
                qty = _number(sub.get("subOrderNum"), None, "分单数量")
            if qty is None or qty <= 0:
                raise AdapterError("熔炼炉计划产量必须大于 0")
            plan_finish_spec = item.get("plan_completion_date")
            batch_finish_spec = item.get("furnace_batch_completion_date")
            plan_finish = _to_ms(plan_finish_spec) if plan_finish_spec not in (None, "") else _to_ms(sub.get("endTime"))
            if batch_finish_spec not in (None, ""):
                batch_finish = _to_ms(batch_finish_spec)
            elif plan_finish:
                batch_finish = str(int(plan_finish) - 7 * DAY_MS)
            else:
                batch_finish = None
            result.append({
                "sub_order_id": _text(sub.get("id")),
                "sub_num": sub.get("subProductionOrder") or "",
                "device_id": _text(device.get("id")),
                "device_name": "{}({})".format(device.get("worksiteCode") or "", device.get("deviceName") or ""),
                "procedure_id": _text(proc.get("id")),
                "procedure_name": proc.get("name") or "",
                "process_route_id": _text(route.get("id")),
                "planned_quantity": qty,
                "plan_finish_date": plan_finish,
                "batch_finish_date": batch_finish,
                "plan_finish_date_spec": plan_finish_spec,
                "batch_finish_date_spec": batch_finish_spec,
                "priority": _priority(item.get("priority"), 2),
                "priority_spec": item.get("priority"),
                "remark": _text(item.get("remark")),
            })
        return result

    def _furnace_aggregate(self, rows: list[dict], *, merge_no=None) -> dict:
        plans = [self._furnace_plan_public(r) for r in rows]
        ids = [x["id"] for x in plans]
        return {
            "id": _aggregate_id("composite:furnace_plan", ids),
            "furnace_plan_ids": ids,
            "merge_no": merge_no or next((x.get("merge_no") for x in plans if x.get("merge_no")), None),
            "total_planned_quantity": sum(_number(x.get("plan_num"), 0) for x in plans),
            "status": [x.get("push_status") for x in plans],
            "pushed_ind": [x.get("pushed_ind") for x in plans],
            "plans": plans,
        }

    def _find_furnace_plans(self, spec: dict, ctx: dict) -> list[dict]:
        expected = self._expected_furnace_plans(spec)
        all_rows = self._all_furnace_plans()
        used = set()
        matched = []
        if _text(spec.get("mode") or "merge").lower() == "merge":
            sub_ids = {x["sub_order_id"] for x in expected}
            sub_nos = {x["sub_num"] for x in expected}
            candidates = []
            for row in all_rows:
                blob = json.dumps(row, ensure_ascii=False)
                if _text(row.get("subOrderId")) in sub_ids or any(sn and sn in blob for sn in sub_nos):
                    candidates.append(row)
            if not candidates:
                return []
            # 合单可拆多台炉，按总产量校验；若存在多条且不是同一次合单，由 compare 判定
            matched = candidates
        else:
            for exp in expected:
                row = None
                for cand in all_rows:
                    cid = _text(cand.get("id"))
                    if cid in used:
                        continue
                    if _text(cand.get("subOrderId")) != exp["sub_order_id"]:
                        continue
                    if _text(cand.get("deviceId")) != exp["device_id"]:
                        continue
                    if _text(cand.get("procedureId")) != exp["procedure_id"]:
                        continue
                    if not _same_num(cand.get("planNum"), exp["planned_quantity"]):
                        continue
                    row = cand
                    break
                if not row:
                    return []
                used.add(_text(row.get("id")))
                matched.append(row)
        return [self._attach_owner(self._furnace_aggregate(matched), "furnace_plan", matched[0].get("id"))]

    def _furnace_conflicts(self, record: dict, spec: dict) -> list[str]:
        issues = []
        expected = self._expected_furnace_plans(spec)
        plans = record.get("plans") or []
        if _text(spec.get("mode") or "merge").lower() == "merge":
            total_spec = sum(_number(x.get("planned_quantity"), 0) for x in expected)
            total_actual = sum(_number(x.get("plan_num"), 0) for x in plans)
            if not expected or not plans or not _same_num(total_actual, total_spec):
                issues.append("合单熔炼炉计划总产量不一致: 期望 {} 实际 {}".format(total_spec, total_actual))
            for exp in expected:
                if not any(_same_num(x.get("plan_num"), exp["planned_quantity"]) for x in plans):
                    issues.append("合单缺少对应熔炼炉分配产量: {}".format(exp["planned_quantity"]))
            return issues
        if len(plans) != len(expected):
            issues.append("熔炼炉计划条数不一致: 期望 {} 实际 {}".format(len(expected), len(plans)))
        used = set()
        for exp in expected:
            row = None
            for p in plans:
                pid = _text(p.get("id"))
                if pid in used:
                    continue
                if (_text(p.get("sub_order_id")) == exp["sub_order_id"]
                        and _text(p.get("device_id")) == exp["device_id"]
                        and _text(p.get("procedure_id")) == exp["procedure_id"]):
                    row = p
                    used.add(pid)
                    break
            if not row:
                issues.append("缺少熔炼炉计划: 分单 {} 设备 {}".format(exp["sub_num"], exp["device_name"]))
                continue
            if not _same_num(row.get("plan_num"), exp["planned_quantity"]):
                issues.append("熔炼炉计划产量不一致: 分单 {}".format(exp["sub_num"]))
            if _text(row.get("process_route_id")) and _text(row.get("process_route_id")) != exp["process_route_id"]:
                issues.append("熔炼炉计划工艺路线不一致: 分单 {}".format(exp["sub_num"]))
            if exp["plan_finish_date_spec"] not in (None, "") and _text(row.get("plan_finish_date")) != exp["plan_finish_date"]:
                issues.append("熔炼炉计划完工日期不一致: 分单 {}".format(exp["sub_num"]))
            if exp["batch_finish_date_spec"] not in (None, "") and _text(row.get("batch_finish_date")) != exp["batch_finish_date"]:
                issues.append("熔炼炉批次完工日期不一致: 分单 {}".format(exp["sub_num"]))
            if exp["priority_spec"] not in (None, "") and _int(row.get("priority"), 2, "优先级") != exp["priority"]:
                issues.append("熔炼炉计划优先级不一致: 分单 {}".format(exp["sub_num"]))
        return issues

    def _create_furnace_plans(self, spec: dict, ctx: dict) -> dict:
        expected = self._expected_furnace_plans(spec)
        if not expected:
            raise AdapterError("furnace_plan.ensure 至少需要 1 条熔炼炉分配")
        mode = _text(spec.get("mode") or "merge").lower()
        if mode == "merge":
            sub_ids = []
            for exp in expected:
                if exp["sub_order_id"] not in sub_ids:
                    sub_ids.append(exp["sub_order_id"])
            procs = {exp["procedure_id"] for exp in expected}
            if len(procs) > 1:
                raise AdapterError("合单所选熔炼工序必须一致")
            first = expected[0]
            furnaces = [{
                "deviceId": exp["device_id"],
                "deviceName": exp["device_name"],
                "planNum": exp["planned_quantity"],
            } for exp in expected]
            payload = {
                "subOrderIds": sub_ids,
                "processRouteId": first["process_route_id"],
                "procedureId": first["procedure_id"],
                "planFinishDate": first["plan_finish_date"],
                "batchFinishDate": first["batch_finish_date"],
                "priority": first["priority"],
                "remark": first["remark"],
                "furnaces": furnaces,
            }
            self._data("POST", "/plan/sub-order-merge/prepare", {"subOrderIds": sub_ids})
            data = self._data("POST", "/plan/sub-order-merge/submit", payload)
            self._invalidate("furnace_plans")
            merge_no = _text(data.get("mergeNo")) if isinstance(data, dict) else ""
            rows = self._all_furnace_plans(force=True)
            matched = []
            for row in rows:
                blob = json.dumps(row, ensure_ascii=False)
                if _text(row.get("subOrderId")) in sub_ids or any(
                        _text(self._resolve_suborder(sid, required=False).get("subProductionOrder")) in blob
                        for sid in sub_ids):
                    matched.append(row)
            if not matched:
                raise AdapterError("合单提交后无法回读熔炼炉计划")
            agg = self._furnace_aggregate(matched, merge_no=merge_no)
            self._mark_owned("furnace_plan", agg["furnace_plan_ids"][0], ctx)
            return agg
        items = []
        for exp in expected:
            item = {
                "subOrderId": exp["sub_order_id"],
                "deviceId": exp["device_id"],
                "deviceName": exp["device_name"],
                "planNum": exp["planned_quantity"],
                "priority": exp["priority"],
                "processRouteId": exp["process_route_id"],
                "procedureId": exp["procedure_id"],
                "remark": exp["remark"],
            }
            if exp["plan_finish_date"]:
                item["planFinishDate"] = int(exp["plan_finish_date"])
            if exp["batch_finish_date"]:
                item["batchFinishDate"] = int(exp["batch_finish_date"])
            items.append(item)
        self._data("POST", "/plan/melting-furnace-plan/generate", {"items": items})
        self._invalidate("furnace_plans")
        # 回查并匹配刚创建的熔炼炉计划
        all_rows = self._all_furnace_plans(force=True)
        matched = []
        used = set()
        for exp in expected:
            row = None
            for cand in all_rows:
                cid = _text(cand.get("id"))
                if cid in used:
                    continue
                if (_text(cand.get("subOrderId")) == exp["sub_order_id"]
                        and _text(cand.get("deviceId")) == exp["device_id"]
                        and _text(cand.get("procedureId")) == exp["procedure_id"]
                        and _same_num(cand.get("planNum"), exp["planned_quantity"])):
                    row = cand
                    break
            if not row:
                raise AdapterError("生成熔炼炉计划后未能回查到对应行: 分单 {} 设备 {}".format(
                    exp["sub_num"], exp["device_name"]))
            used.add(_text(row.get("id")))
            matched.append(row)
        agg = self._furnace_aggregate(matched)
        for pid in agg["furnace_plan_ids"]:
            self._mark_owned("furnace_plan", pid, ctx)
        return agg

    def _verify_furnace_plans(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        ids = {_text(x) for x in record.get("furnace_plan_ids") or []}
        rows = [r for r in self._all_furnace_plans(force=True) if _text(r.get("id")) in ids]
        if not rows:
            return ["熔炼炉计划不存在"]
        return self._furnace_conflicts(self._furnace_aggregate(rows, merge_no=record.get("merge_no")), spec)

    # ---------------- furnace_batch_plan.push ----------------
    def _batch_assignments(self, spec: dict) -> list[dict]:
        all_plans = self._all_furnace_plans()
        assignments = []
        for idx, item in enumerate(spec.get("assignments") or []):
            plan_ref = item.get("furnace_plan")
            if not _text(plan_ref) and not isinstance(plan_ref, dict) and len(spec.get("furnace_plans") or []) == 1:
                plan_ref = (spec.get("furnace_plans") or [None])[0]
            plan = self._resolve_furnace_plan(plan_ref, required=True)
            crucible_ref = item.get("crucible_name")
            crucible = self._pick(
                self._all_crucibles(), crucible_ref, ("id", "name", "code"), "坩埚台账", required=True,
            )
            code = _text(item.get("crucible_code"))
            qty = _number(item.get("quantity"), _number(plan.get("remainNum"), plan.get("planNum"), "批次产量"), "批次产量")
            if qty is None or qty <= 0:
                raise AdapterError("炉批次计划产量必须大于 0")
            start_ms = _to_ms(item.get("start_date")) if item.get("start_date") not in (None, "") else None
            assignments.append({
                "furnace_plan_id": _text(plan.get("id")),
                "furnace_plan": plan,
                "crucible_definition_id": _text(crucible.get("id")),
                "crucible_name": crucible.get("name") or "",
                "crucible_code": code,
                "quantity": qty,
                "start_date": start_ms,
                "priority": item.get("priority"),
                "remark": item.get("remark"),
            })
        if not assignments:
            raise AdapterError("furnace_batch_plan.push 至少需要 1 条 assignments")
        return assignments

    def _batch_aggregate(self, rows: list[dict], furnace_plan_ids=None) -> dict:
        prod_rows = [r for r in rows if _int(r.get("type"), 1 if _text(r.get("batchNo")) == "洗护作业" else 0, "批次类型") == 0]
        wash_rows = [r for r in rows if _int(r.get("type"), 0, "批次类型") == 1]
        # 当生产行尚未生成但仅有洗炉行时也要能识别，故 prod_rows 为空时回退到全部行
        ids = [_text(r.get("id")) for r in prod_rows if _text(r.get("id"))]
        return {
            "id": _aggregate_id("composite:batch_plan", ids or [_text(r.get("id")) for r in rows]),
            "batch_plan_ids": ids,
            "batch_nos": sorted({_text(r.get("batchNo")) for r in rows if _text(r.get("batchNo")) and _text(r.get("batchNo")) != "洗护作业"}),
            "wash_plan_ids": [_text(r.get("id")) for r in wash_rows if _text(r.get("id"))],
            "crucible_codes": sorted({_text(r.get("crucibleCode")) for r in rows if _text(r.get("crucibleCode"))}),
            "statuses": [{"id": _text(r.get("id")), "pushed_ind": _int(r.get("pushedInd"), 0, "是否下推")} for r in rows],
            "furnace_plan_ids": furnace_plan_ids or sorted({_text(r.get("furnacePlanId")) for r in rows if _text(r.get("furnacePlanId"))}),
            "batch_rows": [{
                "id": _text(r.get("id")), "batch_no": r.get("batchNo") or "", "type": _int(r.get("type"), 0, "批次类型"),
                "furnace_plan_id": _text(r.get("furnacePlanId")), "sub_num": r.get("subNum") or "",
                "product_name": r.get("productName") or "", "product_code": r.get("productCode") or "",
                "crucible_code": r.get("crucibleCode") or "", "crucible_name": r.get("crucibleName") or "",
                "plan_num": _number(r.get("planNum"), None, "批次产量"),
                "open_furnace_date": _text(r.get("openFurnaceDate")), "sequence_no": _int(r.get("sequenceNo"), 0, "顺序号"),
                "pushed_ind": _int(r.get("pushedInd"), 0, "是否下推"),
            } for r in rows],
        }

    def _find_batch_plan(self, spec: dict, ctx: dict) -> list[dict]:
        assignments = self._batch_assignments(spec)
        plan_ids = []
        for a in assignments:
            if a["furnace_plan_id"] not in plan_ids:
                plan_ids.append(a["furnace_plan_id"])
        rows = self._batch_rows()
        all_plans = {_text(p.get("id")): p for p in self._all_furnace_plans()}
        selected = []
        for pid in plan_ids:
            plan = all_plans.get(pid)
            if not plan:
                return []
            plan_rows = [r for r in rows if _text(r.get("furnacePlanId")) == pid]
            prod_rows = [r for r in plan_rows if _int(r.get("type"), 0, "批次类型") == 0]
            target_qty = _number(plan.get("planNum"), 0, "炉计划产量")
            pushed = sum(_number(r.get("planNum"), 0) for r in prod_rows)
            if _int(plan.get("pushedInd"), 0, "是否下推") != 1 and not _same_num(pushed, target_qty):
                return []
            # 显式指定坩埚编号时，已有记录必须匹配，否则视为未满足
            specified_codes = {a["crucible_code"] for a in assignments if a["furnace_plan_id"] == pid and a["crucible_code"]}
            if specified_codes and not specified_codes.issubset({_text(r.get("crucibleCode")) for r in prod_rows}):
                return []
            selected.extend(plan_rows)
        if not selected:
            return []
        return [self._attach_owner(self._batch_aggregate(selected, plan_ids), "batch_plan", selected[0].get("id"))]

    def _batch_conflicts(self, record: dict, spec: dict) -> list[str]:
        assignments = self._batch_assignments(spec)
        rows = record.get("batch_rows") or []
        issues = []
        for a in assignments:
            plan_rows = [r for r in rows if r.get("furnace_plan_id") == a["furnace_plan_id"]]
            prod_rows = [r for r in plan_rows if r.get("type") == 0]
            if not prod_rows:
                issues.append("熔炼炉计划 {} 尚未生成炉批次".format(a["furnace_plan_id"]))
                continue
            if a["crucible_code"] and not any(r.get("crucible_code") == a["crucible_code"] for r in prod_rows):
                issues.append("炉批次坩埚编号不一致: {}".format(a["crucible_code"]))
            if not any(_same_num(r.get("plan_num"), a["quantity"]) for r in prod_rows):
                issues.append("炉批次计划产量不一致: {}".format(a["quantity"]))
        return issues

    def _push_batches(self, spec: dict, ctx: dict) -> dict:
        assignments = self._batch_assignments(spec)
        by_plan = {}
        for a in assignments:
            by_plan.setdefault(a["furnace_plan_id"], []).append(a)
        all_plans = {_text(p.get("id")): p for p in self._all_furnace_plans(force=True)}
        existing_rows = self._batch_rows(force=True)
        auto_code = _flag(spec.get("auto_generate_crucible"), False)
        code_pattern = _text(self.config.get("crucible_code_pattern") or r"^GG\d+$")
        groups_to_submit = []
        skipped_plans = []
        for pid, items in by_plan.items():
            plan = all_plans.get(pid)
            if not plan:
                raise AdapterError("熔炼炉计划不存在: {}".format(pid))
            existing_prod = [r for r in existing_rows
                             if _text(r.get("furnacePlanId")) == pid and _int(r.get("type"), 0, "批次类型") == 0]
            remaining = _number(plan.get("planNum"), 0, "炉计划产量") - sum(_number(r.get("planNum"), 0) for r in existing_prod)
            if _int(plan.get("pushedInd"), 0, "是否下推") == 1 or remaining <= 1e-6:
                skipped_plans.append(pid)
                continue
            # 计算每个分组的批次项，数量按剩余可推控制；调用 prepare 获取默认开炉日期
            prep = self._data("POST", "/plan/melting-furnace-push/push/prepare", [pid])
            prep_rows = _records(prep) if not isinstance(prep, list) else prep
            if isinstance(prep, dict):
                prep_rows = [prep]
            prepared = prep_rows[0] if prep_rows else {}
            batch_items = []
            for a in items:
                code = a["crucible_code"]
                if not code:
                    if not auto_code:
                        raise AdapterError("坩埚编号为空且 auto_generate_crucible=false: {}".format(a["crucible_name"]))
                    data = self._data("POST", "/plan/crucible-detail/generate-code",
                                      {"crucibleDefinitionId": a["crucible_definition_id"]})
                    if isinstance(data, dict):
                        code = _text(data.get("crucibleCode") or data.get("code"))
                    else:
                        code = _text(data)
                    if not code:
                        raise AdapterError("坩埚明细编码生成失败: {}".format(a["crucible_name"]))
                elif code_pattern and not re.match(code_pattern, code):
                    raise AdapterError("坩埚编号 {!r} 不是有效明细编码；请先调用 crucible-detail/generate-code 或留空自动生成".format(code))
                open_ms = a["start_date"] or _to_ms(prepared.get("batchFinishDate")) or _to_ms(plan.get("batchFinishDate"))
                if not open_ms:
                    raise AdapterError("炉批次缺少开炉日期: {}".format(a["furnace_plan_id"]))
                qty = a["quantity"]
                if qty > remaining + 1e-6:
                    raise AdapterError("炉批次产量 {} 超过剩余可推量 {}".format(qty, remaining))
                batch_items.append({
                    "crucibleDefinitionId": a["crucible_definition_id"],
                    "crucibleName": a["crucible_name"],
                    "crucibleCode": code,
                    "planNum": float(qty),
                    "openFurnaceDate": int(open_ms),
                    "_open_ms": int(open_ms),
                })
                remaining -= qty
            groups_to_submit.append({
                "furnacePlanId": pid,
                "batchItems": batch_items,
                "_open_ms": min((x["_open_ms"] for x in batch_items), default=0),
            })
        # 提交前按开炉日期排序，保证跨材料牌号污染规则可命中
        groups_to_submit.sort(key=lambda g: g.get("_open_ms", 0))
        for group in groups_to_submit:
            for item in group["batchItems"]:
                item.pop("_open_ms", None)
            group.pop("_open_ms", None)
            self._data("POST", "/plan/melting-furnace-push/push/submit", {"groups": [group]})
            self._invalidate("batch_groups")
        self._invalidate("batch_groups", "furnace_plans")
        rows = self._batch_rows(force=True)
        plan_ids = list(by_plan.keys())
        selected = [r for r in rows if _text(r.get("furnacePlanId")) in set(plan_ids)]
        if not selected:
            raise AdapterError("炉批次下推后无法回读批次计划")
        return self._batch_aggregate(selected, plan_ids)

    def _verify_batch_plan(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        ids = set(record.get("furnace_plan_ids") or [])
        rows = [r for r in self._batch_rows(force=True) if _text(r.get("furnacePlanId")) in ids]
        if not rows:
            return ["炉批次计划不存在"]
        current = self._batch_aggregate(rows, list(ids))
        return self._batch_conflicts(current, spec)

    # ---------------- furnace_heat_plan.push / add_wash / audit ----------------
    def _resolve_batch_refs(self, refs) -> list[dict]:
        rows = self._batch_rows()
        if not isinstance(refs, list):
            refs = [refs] if _text(refs) else []
        result = []
        for ref in refs:
            ref_text = _text(ref)
            match = next((r for r in rows if _text(r.get("id")) == ref_text), None)
            if not match:
                candidates = [r for r in rows if _text(r.get("batchNo")) == ref_text]
                if len(candidates) > 1:
                    match = next((r for r in candidates if _int(r.get("type"), 0, "批次类型") == 0), candidates[0])
                elif candidates:
                    match = candidates[0]
            if not match:
                raise AdapterError("未找到炉批次计划: {!r}".format(ref))
            result.append(match)
        return result

    def _heat_push_plan_rows(self, batch_rows: list[dict], *, include_existing_companions: bool = False) -> list[dict]:
        all_rows = self._batch_rows()
        heat_rows = self._heat_rows()
        heat_batch_ids = {_text(r.get("batchId")) for r in heat_rows}
        selected = {}
        for row in batch_rows:
            selected[_text(row.get("id"))] = row
            if _int(row.get("type"), 0, "批次类型") == 0:
                # 首炉洗炉批次已作为同熔炼炉计划下的一条独立批次行存在，下推炉次时一并带上
                companions = [x for x in all_rows
                              if _text(x.get("furnacePlanId")) == _text(row.get("furnacePlanId"))
                              and _int(x.get("type"), 0, "批次类型") == 1
                              and _int(x.get("sequenceNo"), 0, "顺序号") < _int(row.get("sequenceNo"), 0, "顺序号")]
                if not companions:
                    companions = [x for x in all_rows
                                  if _text(x.get("batchNo")) == _text(row.get("batchNo"))
                                  and _int(x.get("type"), 0, "批次类型") == 1
                                  and _text(x.get("id")) != _text(row.get("id"))]
                for comp in companions:
                    if include_existing_companions or _text(comp.get("id")) not in heat_batch_ids:
                        selected[_text(comp.get("id"))] = comp
        rows = list(selected.values())
        rows.sort(key=lambda r: (
            _int(r.get("openFurnaceDate"), 0, "开炉日期"),
            _text(r.get("crucibleCode")),
            _int(r.get("sequenceNo"), 0, "顺序号"),
        ))
        return rows

    def _heat_aggregate(self, rows: list[dict], batch_ids: list[str]) -> dict:
        # 防止同一 group 内出现重复行
        uniq = {}
        for r in rows:
            rid = _text(r.get("id")) or json.dumps(r, sort_keys=True, ensure_ascii=False)
            uniq[rid] = r
        rows = list(uniq.values())
        rows.sort(key=lambda r: (_text(r.get("crucibleCode")), _int(r.get("sequenceNo"), 0, "顺序号")))
        batch_set = set(batch_ids)
        wash_ids = []
        for r in rows:
            batch_row = next((b for b in self._batch_rows() if _text(b.get("id")) == _text(r.get("batchId"))), None)
            is_first_wash_source = batch_row and _int(batch_row.get("type"), 0, "批次类型") == 1
            if is_first_wash_source or _int(r.get("type"), 0, "炉次类型") == 1:
                wash_ids.append(_text(r.get("id")))
        return {
            "id": _aggregate_id("composite:heat_plan", [_text(r.get("id")) for r in rows]),
            "heat_plan_ids": [_text(r.get("id")) for r in rows if _text(r.get("id"))],
            "heat_nos": [r.get("furnaceHeatNo") or "" for r in rows],
            "wash_plan_ids": wash_ids,
            "statuses": [{"id": _text(r.get("id")), "status": _int(r.get("status"), 0, "炉次状态")} for r in rows],
            "batch_ids": batch_ids,
            "heat_rows": [{
                "id": _text(r.get("id")), "furnace_heat_no": r.get("furnaceHeatNo") or "",
                "batch_id": _text(r.get("batchId")), "batch_no": r.get("batchNo") or "",
                "product_code": r.get("productCode") or "", "product_name": r.get("productName") or "",
                "material_grade": r.get("materialGrade") or "", "sub_num": r.get("subNum") or "",
                "crucible_code": r.get("crucibleCode") or "", "type": _int(r.get("type"), 0, "炉次类型"),
                "status": _int(r.get("status"), 0, "炉次状态"), "sequence_no": _int(r.get("sequenceNo"), 0, "顺序号"),
                "feed_kg": _number(r.get("feedKg"), None, "投料 kg"),
                "fed_weight": _number(r.get("fedWeight"), None, "累计已投料"),
                "melting_start_time": _text(r.get("meltingStartTime")),
                "melting_end_time": _text(r.get("meltingEndTime")),
            } for r in rows],
        }

    def _find_heat_plan(self, spec: dict, ctx: dict) -> list[dict]:
        batch_rows = self._resolve_batch_refs(spec.get("batch_plans") or [])
        push_rows = self._heat_push_plan_rows(batch_rows, include_existing_companions=True)
        push_ids = [_text(r.get("id")) for r in push_rows]
        target_ids = [_text(r.get("id")) for r in batch_rows]
        heat_rows = self._heat_rows()
        for tid in target_ids:
            if not any(_text(r.get("batchId")) == tid for r in heat_rows):
                return []
        selected = [r for r in heat_rows if _text(r.get("batchId")) in set(push_ids)]
        if not selected:
            return []
        agg = self._attach_owner(self._heat_aggregate(selected, push_ids), "heat_plan", selected[0].get("id"))
        plan_id = _text(ctx.get("plan_id"))
        heat_ids = [_text(r.get("id")) for r in selected if _text(r.get("id"))]
        if plan_id and heat_ids and all(self._owners.get("heat_plan:" + hid) == plan_id for hid in heat_ids):
            agg["owner_plan_id"] = plan_id
        return [agg]

    def _heat_conflicts(self, record: dict, spec: dict) -> list[str]:
        batch_rows = self._resolve_batch_refs(spec.get("batch_plans") or [])
        current = record.get("heat_rows") or []
        issues = []
        for row in batch_rows:
            bid = _text(row.get("id"))
            if not any(r.get("batch_id") == bid for r in current):
                issues.append("炉批次 {} 尚未生成炉次计划".format(row.get("batchNo") or bid))
        return issues

    def _push_heat_plans(self, spec: dict, ctx: dict) -> dict:
        requested_rows = self._resolve_batch_refs(spec.get("batch_plans") or [])
        push_rows = self._heat_push_plan_rows(requested_rows)
        push_ids = [_text(r.get("id")) for r in push_rows if _text(r.get("id"))]
        heat_rows = self._heat_rows()
        missing_rows = []
        for row in push_rows:
            rid = _text(row.get("id"))
            if not any(_text(r.get("batchId")) == rid for r in heat_rows):
                missing_rows.append(row)
        if not missing_rows:
            selected = [r for r in heat_rows if _text(r.get("batchId")) in set(push_ids)]
            return self._heat_aggregate(selected, push_ids)
        missing_rows.sort(key=lambda r: (
            _int(r.get("openFurnaceDate"), 0, "开炉日期"),
            _int(r.get("sequenceNo"), 0, "顺序号"),
        ))
        missing_ids = [_text(r.get("id")) for r in missing_rows]
        prep = self._data("POST", "/plan/furnace-heat-push/prepare", {"batchIds": missing_ids})
        prep_rows = prep if isinstance(prep, list) else _records(prep)
        if not prep_rows:
            raise AdapterError("炉次下推预检未返回可下推批次: {}".format(missing_ids))
        prepped_by_id = {_text(x.get("batchId")): x for x in prep_rows if isinstance(x, dict) and _text(x.get("batchId"))}
        auto_wash = _flag(spec.get("auto_generate_wash"), True)
        groups = []
        for row in missing_rows:
            bid = _text(row.get("id"))
            item = prepped_by_id.get(bid) or {}
            wash_plans = copy.deepcopy(item.get("washPlans") or []) if auto_wash else []
            for wash in wash_plans:
                if not _text(wash.get("washProductCode")) and _text(wash.get("washProductName")):
                    prod = self._resolve_product(wash.get("washProductName"), required=False)
                    if prod:
                        wash["washProductCode"] = prod.get("productCode") or ""
                        wash["washProductName"] = prod.get("productName") or wash.get("washProductName") or ""
                if not _text(wash.get("processRouteId")) and _text(wash.get("washProductCode")):
                    wash_prod = self._resolve_product(wash.get("washProductCode"), required=False)
                    if wash_prod:
                        routes = self._list("/main-data/workstation-route-definition/list-by-product",
                                            {"enableInd": 1, "auditInd": 1,
                                             "productIds": [_text(wash_prod.get("id"))]})
                        if len(routes) == 1:
                            wash["processRouteId"] = _text(routes[0].get("id"))
                if not _text(wash.get("washProductName")):
                    wash["washProductName"] = row.get("productName") or ""
            group = {"batchId": bid, "washPlans": wash_plans}
            if item.get("planNum") is not None and _text(item.get("planNum")):
                group["planNum"] = _number(item.get("planNum"), None, "炉次计划数量")
            groups.append(group)
        before_ids = {_text(r.get("id")) for r in heat_rows if _text(r.get("id"))}
        self._data("POST", "/plan/furnace-heat-push/push", {"groups": groups})
        self._invalidate("heat_groups")
        refreshed = self._heat_rows(force=True)
        for r in refreshed:
            hid = _text(r.get("id"))
            if hid and hid not in before_ids:
                self._mark_owned("heat_plan", hid, ctx)
        target_ids = [_text(r.get("id")) for r in requested_rows]
        selected = [r for r in refreshed if _text(r.get("batchId")) in set(push_ids) or _text(r.get("batchId")) in set(target_ids)]
        # 若同一批次存在污染洗炉炉次，其 batchId 通常等于目标批次 id，上面已包含
        if not selected:
            raise AdapterError("炉次下推后无法回读炉次计划")
        for tid in target_ids:
            if not any(_text(r.get("batchId")) == tid for r in selected):
                raise AdapterError("炉批次 {} 下推炉次后仍未找到炉次计划".format(tid))
        agg = self._heat_aggregate(selected, push_ids)
        plan_id = _text(ctx.get("plan_id"))
        heat_ids = [_text(r.get("id")) for r in selected if _text(r.get("id"))]
        if plan_id and heat_ids and all(self._owners.get("heat_plan:" + hid) == plan_id for hid in heat_ids):
            agg["owner_plan_id"] = plan_id
        return agg

    def _verify_heat_plan(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        ids = {_text(x) for x in record.get("heat_plan_ids") or []}
        rows = [r for r in self._heat_rows(force=True) if _text(r.get("id")) in ids]
        if not rows:
            return ["炉次计划不存在"]
        return self._heat_conflicts(self._heat_aggregate(rows, record.get("batch_ids") or []), spec)

    def _expected_manual_wash(self, spec: dict) -> list[dict]:
        result = []
        for item in spec.get("items") or []:
            target = self._resolve_heat_row(item.get("target_heat_plan"), required=True)
            wash_prod = self._resolve_product(item.get("wash_product"), required=True)
            route_ref = item.get("process_route")
            route = self._resolve_route(route_ref, product_id=_text(wash_prod.get("id")), required=False) if _text(route_ref) or isinstance(route_ref, dict) else None
            result.append({
                "target": target,
                "target_id": _text(target.get("id")),
                "wash_product": wash_prod,
                "wash_product_id": _text(wash_prod.get("id")),
                "wash_product_code": wash_prod.get("productCode") or "",
                "wash_product_name": wash_prod.get("productName") or "",
                "feed_kg": _number(item.get("feed_kg"), None, "洗炉投料 kg"),
                "process_route_id": _text(route.get("id")) if route else "",
            })
        return result

    def _resolve_heat_row(self, ref, *, required=True):
        rows = self._heat_rows()
        row = self._pick(rows, ref, ("id", "furnaceHeatNo"), "炉次计划", required=required)
        return row

    def _find_manual_wash(self, spec: dict, ctx: dict) -> list[dict]:
        expected = self._expected_manual_wash(spec)
        rows = self._heat_rows()
        found = []
        for exp in expected:
            target = exp["target"]
            same_group = [r for r in rows if _text(r.get("crucibleCode")) == _text(target.get("crucibleCode"))]
            tid = _text(target.get("id"))
            # 匹配紧邻在目标炉次之前、类型为洗炉且产品一致的炉次
            before = [r for r in same_group
                      if _int(r.get("type"), 0, "炉次类型") == 1
                      and _text(r.get("productCode")) == exp["wash_product_code"]
                      and _int(r.get("sequenceNo"), 0, "顺序号") < _int(target.get("sequenceNo"), 0, "顺序号")]
            if not before:
                return []
            before.sort(key=lambda r: _int(r.get("sequenceNo"), 0, "顺序号"))
            chosen = before[-1]
            # 校验它确实是目标的紧前炉次
            if _int(target.get("sequenceNo"), 0, "顺序号") not in (0, _int(chosen.get("sequenceNo"), 0, "顺序号") + 1):
                return []
            found.append(chosen)
        return [self._attach_owner(self._heat_aggregate(found, [exp["target_id"] for exp in expected]),
                                  "heat_plan", found[0].get("id"))]

    def _manual_wash_conflicts(self, record: dict, spec: dict) -> list[str]:
        expected = self._expected_manual_wash(spec)
        current_rows = record.get("heat_rows") or []
        issues = []
        for exp in expected:
            if not any(r.get("product_code") == exp["wash_product_code"] for r in current_rows):
                issues.append("缺少手工洗炉计划: {}".format(exp["wash_product_code"]))
            if exp["feed_kg"] is not None:
                target_matches = [r for r in current_rows if r.get("product_code") == exp["wash_product_code"]]
                if target_matches and not any(_same_num(r.get("feed_kg"), exp["feed_kg"]) for r in target_matches):
                    issues.append("手工洗炉投料量不一致: {}".format(exp["wash_product_code"]))
        return issues

    def _add_manual_wash(self, spec: dict, ctx: dict) -> dict:
        expected = self._expected_manual_wash(spec)
        if not expected:
            raise AdapterError("furnace_heat_plan.add_wash 至少需要 1 条手工洗炉项")
        for exp in expected:
            target = exp["target"]
            prepared = self._data("POST", "/plan/furnace-heat/wash/prepare", {"id": exp["target_id"]})
            if not isinstance(prepared, dict):
                prepared = {}
            wash_id = exp["wash_product_id"] or _text(prepared.get("defaultWashProductId"))
            feed = exp["feed_kg"] if exp["feed_kg"] is not None else _number(prepared.get("defaultFeedKg"), None, "投料量")
            route_id = exp["process_route_id"]
            if not route_id and isinstance(prepared.get("processRouteOptions"), list) and len(prepared.get("processRouteOptions")) == 1:
                route_id = _text(prepared["processRouteOptions"][0].get("id"))
            payload = {
                "targetId": exp["target_id"],
                "washProductId": wash_id,
                "washProductCode": exp["wash_product_code"],
                "washProductName": exp["wash_product_name"],
                "feedKg": feed,
                "processRouteId": route_id,
                "heatRemark": _text(prepared.get("heatRemark")),
            }
            self._data("POST", "/plan/furnace-heat/wash/add", payload)
            self._invalidate("heat_groups")
        rows = self._heat_rows(force=True)
        target_ids = [exp["target_id"] for exp in expected]
        selected = []
        for exp in expected:
            target = next((r for r in rows if _text(r.get("id")) == exp["target_id"]), None)
            if not target:
                raise AdapterError("手工洗炉目标炉次不存在: {}".format(exp["target_id"]))
            same_group = [r for r in rows if _text(r.get("crucibleCode")) == _text(target.get("crucibleCode"))
                          and _int(r.get("type"), 0, "炉次类型") == 1
                          and _text(r.get("productCode")) == exp["wash_product_code"]
                          and _int(r.get("sequenceNo"), 0, "顺序号") < _int(target.get("sequenceNo"), 0, "顺序号")]
            if not same_group:
                raise AdapterError("手工洗炉计划未生成: {}".format(exp["wash_product_code"]))
            same_group.sort(key=lambda r: _int(r.get("sequenceNo"), 0, "顺序号"))
            selected.append(same_group[-1])
        return self._heat_aggregate(selected, target_ids)

    def _verify_manual_wash(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        ids = set(record.get("heat_plan_ids") or [])
        rows = [r for r in self._heat_rows(force=True) if _text(r.get("id")) in ids]
        if not rows:
            return ["手工洗炉炉次计划不存在"]
        return self._manual_wash_conflicts(self._heat_aggregate(rows, record.get("batch_ids") or []), spec)

    def _audit_heat_plans(self, spec: dict, ctx: dict) -> dict:
        refs = spec.get("heat_plan_ids") or []
        if not isinstance(refs, list):
            refs = [refs] if _text(refs) else []
        ids = [_text(x.get("id")) if isinstance(x, dict) else _text(x) for x in refs]
        ids = [x for x in ids if x]
        if not ids:
            raise AdapterError("furnace_heat_plan.audit 需要 heat_plan_ids")
        rows = self._heat_rows(force=True)
        missing = [rid for rid in ids if not any(_text(r.get("id")) == rid for r in rows)]
        if missing:
            raise AdapterError("待审核炉次计划不存在: {}".format(missing))
        # 按坩埚与顺序号逐条审核，避免跳序被后端拦截
        selected = [r for r in rows if _text(r.get("id")) in set(ids)]
        selected.sort(key=lambda r: (_text(r.get("crucibleCode")), _int(r.get("sequenceNo"), 0, "顺序号")))
        for row in selected:
            if _int(row.get("status"), 0, "炉次状态") != 0:
                continue
            self._data("POST", "/plan/furnace-heat/audit", {"ids": [_text(row.get("id"))]})
            self._invalidate("heat_groups")
            rows = self._heat_rows(force=True)
        final_rows = [r for r in self._heat_rows(force=True) if _text(r.get("id")) in set(ids)]
        pending = [_text(r.get("id")) for r in final_rows if _int(r.get("status"), 0, "炉次状态") == 0]
        if pending:
            raise AdapterError("炉次计划审核后仍有待审核记录: {}".format(pending))
        return {
            "id": _aggregate_id("composite:heat_audit", ids),
            "ids": ids,
            "status": "approved",
            "statuses": [{"id": _text(r.get("id")), "status": _int(r.get("status"), 0, "炉次状态")} for r in final_rows],
        }

    def _verify_heat_audit(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        refs = spec.get("heat_plan_ids") or record.get("ids") or []
        if not isinstance(refs, list):
            refs = [refs]
        ids = {_text(x.get("id")) if isinstance(x, dict) else _text(x) for x in refs}
        ids.discard("")
        rows = [r for r in self._heat_rows(force=True) if _text(r.get("id")) in ids]
        if len(rows) != len(ids):
            return ["部分炉次计划不存在"]
        pending = [_text(r.get("id")) for r in rows if _int(r.get("status"), 0, "炉次状态") == 0]
        return ["炉次计划未审核: {}".format(", ".join(pending))] if pending else []

    # ---------------- downstream: order_plan / outsourced_process_plan ----------------
    def _resolve_heat_refs(self, refs) -> list[dict]:
        if not isinstance(refs, list):
            refs = [refs] if _text(refs) or isinstance(refs, dict) else []
        rows = self._heat_rows()
        result = []
        for ref in refs:
            row = self._pick(rows, ref, ("id", "furnaceHeatNo"), "炉次计划", required=True)
            result.append(row)
        return result

    def _expected_post_procedures(self, heat_plans, produce_type: int) -> list[dict]:
        heat_rows = self._resolve_heat_refs(heat_plans)
        procedures = {_text(x.get("id")): x for x in self._all_procedures()}
        expected = []
        seen = set()
        for heat in heat_rows:
            if _int(heat.get("type"), 0, "炉次类型") == 1:
                continue  # 批次间洗炉炉次不产生后工序
            sub_num = _text(heat.get("subNum"))
            if not sub_num:
                continue
            sub = self._resolve_suborder(sub_num, required=False)
            if not sub:
                continue
            route_id = _text(sub.get("workstationRouteId"))
            details = [d for d in self._route_details(route_id) if _text(d.get("deleteInd")) != "1"]
            for d in details:
                if _produce_type(d.get("produceType")) != produce_type:
                    continue
                proc = procedures.get(_text(d.get("procedureId"))) or {}
                if _int((proc.get("extension") or {}).get("smeltingInd"), 0, "是否熔炼工序") == 1:
                    continue
                key = (_text(heat.get("furnaceHeatNo")), _text(d.get("procedureId")))
                if key in seen:
                    continue
                seen.add(key)
                expected.append({
                    "heat_id": _text(heat.get("id")),
                    "heat_no": heat.get("furnaceHeatNo") or "",
                    "sub_num": sub_num,
                    "product_id": _text(sub.get("productId")),
                    "route_id": route_id,
                    "procedure_id": _text(d.get("procedureId")),
                })
        return expected

    def _order_plan_public(self, raw: dict) -> dict:
        ext = raw.get("extension") if isinstance(raw.get("extension"), dict) else {}
        return {
            "id": _text(raw.get("id")),
            "serial_num": raw.get("serialNum") or ext.get("furnaceHeatNo") or "",
            "heat_no": ext.get("furnaceHeatNo") or raw.get("serialNum") or "",
            "batch_no": ext.get("furnaceBatchNo") or "",
            "sub_num": raw.get("subNum") or ext.get("hcSubOrderNum") or "",
            "product_id": _text(raw.get("productId")),
            "product_name": ext.get("hcProductName") or raw.get("productName") or "",
            "procedure_id": _text(raw.get("procedureId")),
            "procedure_name": raw.get("procedureName") or "",
            "plan_num": _number(raw.get("planNum"), None, "计划数量"),
            "start_time": _text(raw.get("startTime")),
            "end_time": _text(raw.get("endTime")),
            "production_schedule_time": _text(raw.get("productionScheduleTime")),
            "audit_ind": _int(raw.get("auditInd"), 0, "是否审核"),
            "production_order": raw.get("productionOrder") or "",
            "extension": copy.deepcopy(ext),
        }

    def _match_order_plans(self, expected: list[dict], rows: list[dict] | None = None) -> list[tuple[dict, dict]]:
        rows = rows if rows is not None else self._all_order_plans()
        matched = []
        used = set()
        for exp in expected:
            row = None
            for cand in rows:
                cid = _text(cand.get("id"))
                if cid in used:
                    continue
                ext = cand.get("extension") if isinstance(cand.get("extension"), dict) else {}
                heat_no = _text(ext.get("furnaceHeatNo") or cand.get("serialNum"))
                if heat_no == exp["heat_no"] and _text(cand.get("procedureId")) == exp["procedure_id"]:
                    row = cand
                    break
            if row:
                used.add(_text(row.get("id")))
                matched.append((exp, row))
        return matched

    def _order_plan_aggregate(self, pairs: list[tuple[dict, dict]], expected: list[dict]) -> dict:
        rows = [r for _, r in pairs]
        ids = [_text(r.get("id")) for r in rows]
        if not ids:
            agg_id = _aggregate_id("composite:order_plan", [e["heat_no"] + ":" + e["procedure_id"] for e in expected] or ["none"])
        else:
            agg_id = _aggregate_id("composite:order_plan", ids)
        audit_ind = [_int(r.get("auditInd"), 0, "是否审核") for r in rows]
        return {
            "id": agg_id,
            "order_plan_ids": ids,
            "items": [self._order_plan_public(r) for r in rows],
            "expected": copy.deepcopy(expected),
            "audit_status": "not_required" if not ids else ("approved" if all(x == 1 for x in audit_ind) else "pending"),
        }

    def _find_order_plan(self, spec: dict, ctx: dict) -> list[dict]:
        expected = self._expected_post_procedures(spec.get("heat_plans") or [], produce_type=0)
        if not expected:
            return [self._order_plan_aggregate([], expected)]
        pairs = self._match_order_plans(expected)
        if len(pairs) != len(expected):
            return []
        plan_id = _text(ctx.get("plan_id"))
        heat_ids = {_text(x.get("heat_id")) for x in expected if _text(x.get("heat_id"))}
        if plan_id and heat_ids and all(self._owners.get("heat_plan:" + hid) == plan_id for hid in heat_ids):
            for _, row in pairs:
                self._mark_owned("order_plan", row.get("id"), ctx)
        agg = self._attach_owner(self._order_plan_aggregate(pairs, expected),
                                 "order_plan", pairs[0][1].get("id"))
        if plan_id and all(self._owners.get("order_plan:" + _text(r.get("id"))) == plan_id for _, r in pairs):
            agg["owner_plan_id"] = plan_id
        return [agg]

    def _order_plan_conflicts(self, record: dict, spec: dict) -> list[str]:
        expected = self._expected_post_procedures(spec.get("heat_plans") or [], produce_type=0)
        issues = []
        current = {x.get("id"): x for x in record.get("items") or []}
        for exp in expected:
            found = next((x for x in current.values()
                          if x.get("heat_no") == exp["heat_no"] and x.get("procedure_id") == exp["procedure_id"]), None)
            if not found:
                issues.append("缺少后工序订单计划: {} / {}".format(exp["heat_no"], exp["procedure_id"]))
                continue
            if _flag(spec.get("fill_dates"), False):
                exp_start = _to_ms(spec.get("start_time"))
                exp_end = _to_ms(spec.get("end_time"))
                if exp_start and _text(found.get("start_time")) != exp_start:
                    issues.append("订单计划开工日期不一致: {}".format(exp["heat_no"]))
                if exp_end and _text(found.get("end_time")) != exp_end:
                    issues.append("订单计划完工日期不一致: {}".format(exp["heat_no"]))
                if exp_start and _text(found.get("production_schedule_time")) not in ("", exp_start):
                    issues.append("订单计划排产日期不一致: {}".format(exp["heat_no"]))
            if _flag(spec.get("audit"), False) and _int(found.get("audit_ind"), 0, "是否审核") != 1:
                issues.append("订单计划尚未审核: {}".format(exp["heat_no"]))
        return issues

    def _ensure_order_plan(self, spec: dict, ctx: dict) -> dict:
        expected = self._expected_post_procedures(spec.get("heat_plans") or [], produce_type=0)
        if not expected:
            return self._order_plan_aggregate([], expected)
        pairs = self._match_order_plans(expected, self._all_order_plans(force=True))
        missing = []
        matched_heat_procs = {(exp["heat_no"], exp["procedure_id"]) for exp, _ in pairs}
        for exp in expected:
            if (exp["heat_no"], exp["procedure_id"]) not in matched_heat_procs:
                missing.append(exp)
        if missing:
            raise AdapterError(
                "后工序订单计划应由已审核炉次自动生成，当前缺失: {}. 请先完成炉次审核并确认工艺路线后工序配置".format(
                    ", ".join("{}:{}".format(x["heat_no"], x["procedure_id"]) for x in missing)
                )
            )
        if _flag(spec.get("fill_dates"), False):
            exp_start = _to_ms(spec.get("start_time"))
            exp_end = _to_ms(spec.get("end_time"))
            for _, raw in pairs:
                start_ms = exp_start or _text(raw.get("startTime")) or _text(raw.get("productionScheduleTime"))
                end_ms = exp_end or _text(raw.get("endTime"))
                schedule_ms = start_ms or _text(raw.get("productionScheduleTime"))
                if (_text(raw.get("startTime")) == start_ms and _text(raw.get("endTime")) == end_ms
                        and _text(raw.get("productionScheduleTime")) == schedule_ms):
                    continue
                payload = copy.deepcopy(raw)
                if start_ms:
                    payload["startTime"] = start_ms
                if end_ms:
                    payload["endTime"] = end_ms
                if schedule_ms:
                    payload["productionScheduleTime"] = schedule_ms
                self._data("PUT", "/plan/plan-detail", payload)
                self._invalidate("order_plans")
        if _flag(spec.get("audit"), False):
            rows = [r for _, r in self._match_order_plans(expected, self._all_order_plans(force=True))]
            pending_ids = [_text(r.get("id")) for r in rows if _int(r.get("auditInd"), 0, "是否审核") != 1]
            if pending_ids:
                self._data("POST", "/plan/plan-detail/batch-audit", pending_ids)
                self._invalidate("order_plans")
        # 回读最终状态
        pairs = self._match_order_plans(expected, self._all_order_plans(force=True))
        if len(pairs) != len(expected):
            raise AdapterError("订单计划处理完成后回读不完整")
        return self._order_plan_aggregate(pairs, expected)

    def _verify_order_plan(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        ids = {_text(x) for x in record.get("order_plan_ids") or []}
        rows = [r for r in self._all_order_plans(force=True) if _text(r.get("id")) in ids]
        expected = self._expected_post_procedures(spec.get("heat_plans") or [], produce_type=0)
        if len(rows) != len(ids) or (expected and len(rows) < len(expected)):
            return ["订单计划回读不完整"]
        pairs = []
        for exp in expected:
            row = next((r for r in rows
                        if _text((r.get("extension") or {}).get("furnaceHeatNo") or r.get("serialNum")) == exp["heat_no"]
                        and _text(r.get("procedureId")) == exp["procedure_id"]), None)
            if not row:
                return ["缺少后工序订单计划: {} / {}".format(exp["heat_no"], exp["procedure_id"])]
            pairs.append((exp, row))
        current = self._order_plan_aggregate(pairs or [(e, {}) for e in []], expected)
        return self._order_plan_conflicts(current, spec)

    def _outsource_public(self, raw: dict) -> dict:
        ext = raw.get("extension") if isinstance(raw.get("extension"), dict) else {}
        return {
            "id": _text(raw.get("id")),
            "heat_no": ext.get("furnaceHeatNo") or "",
            "source_heat_id": _text(ext.get("hcSourceHeatId")),
            "batch_no": ext.get("furnaceBatchNo") or "",
            "sub_num": raw.get("subProductionOrder") or ext.get("hcSubOrderNum") or "",
            "product_id": _text(raw.get("productId")),
            "product_name": ext.get("hcProductName") or raw.get("productName") or "",
            "procedure_id": _text(raw.get("procedureId")),
            "procedure_name": raw.get("procedureName") or "",
            "outsource_demand_num": _number(raw.get("outsourceDemandNum"), None, "委外需求数量"),
            "outsource_status": raw.get("outsourceStatusName") or "",
            "extension": copy.deepcopy(ext),
        }

    def _match_outsource_plans(self, expected: list[dict], rows: list[dict] | None = None) -> list[tuple[dict, dict]]:
        rows = rows if rows is not None else self._all_outsource_plans()
        matched = []
        used = set()
        for exp in expected:
            row = None
            for cand in rows:
                cid = _text(cand.get("id"))
                if cid in used:
                    continue
                ext = cand.get("extension") if isinstance(cand.get("extension"), dict) else {}
                if (_text(ext.get("furnaceHeatNo")) == exp["heat_no"]
                        and _text(cand.get("procedureId")) == exp["procedure_id"]
                        and _text(cand.get("subProductionOrder") or ext.get("hcSubOrderNum")) in ("", exp["sub_num"])):
                    row = cand
                    break
            if row:
                used.add(_text(row.get("id")))
                matched.append((exp, row))
        return matched

    def _outsource_aggregate(self, pairs: list[tuple[dict, dict]], expected: list[dict]) -> dict:
        rows = [r for _, r in pairs]
        ids = [_text(r.get("id")) for r in rows]
        return {
            "id": _aggregate_id("composite:outsource_plan", ids or [x["heat_no"] + ":" + x["procedure_id"] for x in expected] or ["none"]),
            "outsourced_plan_ids": ids,
            "items": [self._outsource_public(r) for r in rows],
            "expected": copy.deepcopy(expected),
        }

    def _find_outsource_plan(self, spec: dict, ctx: dict) -> list[dict]:
        expected = self._expected_post_procedures(spec.get("heat_plans") or [], produce_type=1)
        if not expected:
            return [self._outsource_aggregate([], expected)]
        pairs = self._match_outsource_plans(expected)
        if len(pairs) != len(expected):
            return []
        return [self._attach_owner(self._outsource_aggregate(pairs, expected),
                                   "outsource_plan", pairs[0][1].get("id"))]

    def _outsource_conflicts(self, record: dict, spec: dict) -> list[str]:
        expected = self._expected_post_procedures(spec.get("heat_plans") or [], produce_type=1)
        current = {x.get("id"): x for x in record.get("items") or []}
        issues = []
        required_ext = ("hcProductName", "furnaceHeatNo", "hcSourceHeatId", "hcProductCode",
                        "furnaceBatchNo", "smeltingDeviceName", "hcSubOrderNum")
        for exp in expected:
            found = next((x for x in current.values()
                          if x.get("heat_no") == exp["heat_no"] and x.get("procedure_id") == exp["procedure_id"]), None)
            if not found:
                issues.append("缺少工序委外计划: {} / {}".format(exp["heat_no"], exp["procedure_id"]))
                continue
            ext = found.get("extension") or {}
            missing = [k for k in required_ext if not _text(ext.get(k))]
            if missing:
                issues.append("工序委外计划缺少航材扩展字段 {}: {}".format(exp["heat_no"], ", ".join(missing)))
            demand = _number(found.get("outsource_demand_num"), 0, "委外需求数量")
            if demand is None or demand <= 0:
                issues.append("工序委外计划需求数量必须大于 0: {}".format(exp["heat_no"]))
            if _text(found.get("sub_num")) != exp["sub_num"]:
                issues.append("工序委外计划分单号不一致: {}".format(exp["heat_no"]))
        return issues

    def _ensure_outsource_plan(self, spec: dict, ctx: dict) -> dict:
        expected = self._expected_post_procedures(spec.get("heat_plans") or [], produce_type=1)
        if not expected:
            return self._outsource_aggregate([], expected)
        pairs = self._match_outsource_plans(expected, self._all_outsource_plans(force=True))
        missing = []
        matched = {(exp["heat_no"], exp["procedure_id"]) for exp, _ in pairs}
        for exp in expected:
            if (exp["heat_no"], exp["procedure_id"]) not in matched:
                missing.append(exp)
        if missing:
            raise AdapterError(
                "工序委外计划应由已审核炉次自动生成，当前缺失: {}. 请先完成炉次审核并确认外协后工序配置".format(
                    ", ".join("{}:{}".format(x["heat_no"], x["procedure_id"]) for x in missing)
                )
            )
        return self._outsource_aggregate(pairs, expected)

    def _verify_outsource_plan(self, record: dict, spec: dict, ctx: dict) -> list[str]:
        ids = {_text(x) for x in record.get("outsourced_plan_ids") or []}
        rows = [r for r in self._all_outsource_plans(force=True) if _text(r.get("id")) in ids]
        expected = self._expected_post_procedures(spec.get("heat_plans") or [], produce_type=1)
        if expected and len(rows) < len(expected):
            return ["工序委外计划回读不完整"]
        pairs = []
        for exp in expected:
            row = next((r for r in rows
                        if _text((r.get("extension") or {}).get("furnaceHeatNo")) == exp["heat_no"]
                        and _text(r.get("procedureId")) == exp["procedure_id"]), None)
            if not row:
                return ["缺少工序委外计划: {} / {}".format(exp["heat_no"], exp["procedure_id"])]
            pairs.append((exp, row))
        return self._outsource_conflicts(self._outsource_aggregate(pairs, expected), spec)

    # ---------------- EnvironmentAdapter contract ----------------
    def find(self, capability: str, spec: dict, context: dict | None = None) -> list[dict]:
        ctx = context or {}
        dispatch = {
            "product.ensure": lambda: self._find_product(spec, ctx),
            "procedure.ensure": lambda: self._find_procedure(spec, ctx),
            "device.ensure": lambda: self._find_device(spec, ctx),
            "process_route.ensure": lambda: self._find_route(spec, ctx),
            "product_device_procedure_constraint.ensure": lambda: self._find_constraint(spec, ctx),
            "alloy_contamination_rule.ensure": lambda: self._find_alloy(spec, ctx),
            "wash_product_definition.ensure": lambda: self._find_wash_def(spec, ctx),
            "crucible_ledger.ensure": lambda: self._find_crucible(spec, ctx),
            "production_sub_order.ensure": lambda: self._find_suborder(spec, ctx),
            "furnace_plan.ensure": lambda: self._find_furnace_plans(spec, ctx),
            "furnace_batch_plan.push": lambda: self._find_batch_plan(spec, ctx),
            "furnace_heat_plan.push": lambda: self._find_heat_plan(spec, ctx),
            "furnace_heat_plan.add_wash": lambda: self._find_manual_wash(spec, ctx),
            "order_plan.ensure": lambda: self._find_order_plan(spec, ctx),
            "outsourced_process_plan.ensure": lambda: self._find_outsource_plan(spec, ctx),
        }
        fn = dispatch.get(capability)
        if not fn:
            raise AdapterError("HangcairzAdapter 不支持查找能力: {}".format(capability))
        return fn()

    def compare(self, capability: str, record: dict, spec: dict, context: dict | None = None) -> list[str]:
        ctx = context or {}
        if capability == "product.ensure":
            return self._product_conflicts(record, spec)
        if capability == "procedure.ensure":
            return self._compare_procedure(record, spec, ctx)
        if capability == "device.ensure":
            return self._compare_device(record, spec, ctx)
        if capability == "process_route.ensure":
            return self._route_conflicts(record, spec, ctx)
        if capability == "product_device_procedure_constraint.ensure":
            return self._constraint_conflicts(record, spec)
        if capability == "alloy_contamination_rule.ensure":
            return self._alloy_conflicts(record, spec)
        if capability == "wash_product_definition.ensure":
            return self._wash_conflicts(record, spec)
        if capability == "crucible_ledger.ensure":
            return self._crucible_conflicts(record, spec)
        if capability == "production_sub_order.ensure":
            return self._suborder_conflicts(record, spec)
        if capability == "furnace_plan.ensure":
            return self._furnace_conflicts(record, spec)
        if capability == "furnace_batch_plan.push":
            return self._batch_conflicts(record, spec)
        if capability == "furnace_heat_plan.push":
            return self._heat_conflicts(record, spec)
        if capability == "furnace_heat_plan.add_wash":
            return self._manual_wash_conflicts(record, spec)
        if capability == "order_plan.ensure":
            return self._order_plan_conflicts(record, spec)
        if capability == "outsourced_process_plan.ensure":
            return self._outsource_conflicts(record, spec)
        return []

    def create(self, capability: str, spec: dict, context: dict | None = None) -> dict:
        ctx = context or {}
        if capability == "product.ensure":
            return self._create_product(spec, ctx)
        if capability == "procedure.ensure":
            return self._create_procedure(spec, ctx)
        if capability == "device.ensure":
            return self._create_device(spec, ctx)
        if capability == "process_route.ensure":
            return self._create_route(spec, ctx)
        if capability == "product_device_procedure_constraint.ensure":
            return self._constraint_create_missing(spec, ctx, update_existing=False)
        if capability == "alloy_contamination_rule.ensure":
            return self._create_alloy(spec, ctx)
        if capability == "wash_product_definition.ensure":
            return self._create_wash_def(spec, ctx)
        if capability == "crucible_ledger.ensure":
            return self._crucible_mutation(spec, ctx, update_existing=False)
        if capability == "production_sub_order.ensure":
            return self._create_suborder(spec, ctx)
        if capability == "furnace_plan.ensure":
            return self._create_furnace_plans(spec, ctx)
        if capability == "furnace_batch_plan.push":
            return self._push_batches(spec, ctx)
        if capability == "furnace_heat_plan.push":
            return self._push_heat_plans(spec, ctx)
        if capability == "furnace_heat_plan.add_wash":
            return self._add_manual_wash(spec, ctx)
        if capability == "order_plan.ensure":
            return self._ensure_order_plan(spec, ctx)
        if capability == "outsourced_process_plan.ensure":
            return self._ensure_outsource_plan(spec, ctx)
        raise AdapterError("HangcairzAdapter 不支持创建能力: {}".format(capability))

    def update(self, capability: str, record: dict, spec: dict, context: dict | None = None) -> dict:
        ctx = context or {}
        if capability == "product.ensure":
            return self._update_product(record, spec, ctx)
        if capability == "procedure.ensure":
            return self._update_procedure(record, spec, ctx)
        if capability == "device.ensure":
            return self._update_device(record, spec, ctx)
        if capability == "process_route.ensure":
            return self._update_route(record, spec, ctx)
        if capability == "product_device_procedure_constraint.ensure":
            return self._constraint_create_missing(spec, ctx, update_existing=True)
        if capability == "alloy_contamination_rule.ensure":
            return self._update_alloy(record, spec, ctx)
        if capability == "wash_product_definition.ensure":
            return self._update_wash_def(record, spec, ctx)
        if capability == "crucible_ledger.ensure":
            return self._crucible_mutation(spec, ctx, update_existing=True)
        if capability == "production_sub_order.ensure":
            return self._update_suborder(record, spec, ctx)
        if capability == "order_plan.ensure":
            return self._ensure_order_plan(spec, ctx)
        if capability == "outsourced_process_plan.ensure":
            return self._ensure_outsource_plan(spec, ctx)
        if capability in ("furnace_plan.ensure", "furnace_batch_plan.push", "furnace_heat_plan.push", "furnace_heat_plan.add_wash"):
            raise AdapterError("{} 生成后不支持原地修改；未下推前请取消后重新生成".format(capability))
        raise AdapterError("HangcairzAdapter 不支持更新能力: {}".format(capability))

    def transition(self, capability: str, spec: dict, context: dict | None = None) -> dict:
        ctx = context or {}
        if capability == "process_route.approve":
            return self._approve_route(spec, ctx)
        if capability == "alloy_contamination_rule.approve":
            return self._approve_alloy(spec, ctx)
        if capability == "furnace_heat_plan.audit":
            return self._audit_heat_plans(spec, ctx)
        raise AdapterError("HangcairzAdapter 不支持流转能力: {}".format(capability))

    def verify(self, capability: str, record: dict, spec: dict, context: dict | None = None) -> list[str]:
        ctx = context or {}
        if capability == "product.ensure":
            return self._verify_product(record, spec, ctx)
        if capability == "procedure.ensure":
            return self._verify_procedure(record, spec, ctx)
        if capability == "device.ensure":
            return self._verify_device(record, spec, ctx)
        if capability == "process_route.ensure":
            return self._verify_route(record, spec, ctx)
        if capability == "process_route.approve":
            return self._verify_route_approve(record, spec, ctx)
        if capability == "product_device_procedure_constraint.ensure":
            return self._verify_constraint(record, spec, ctx)
        if capability == "alloy_contamination_rule.ensure":
            return self._verify_alloy(record, spec, ctx)
        if capability == "alloy_contamination_rule.approve":
            return self._verify_alloy_approve(record, spec, ctx)
        if capability == "wash_product_definition.ensure":
            return self._verify_wash_def(record, spec, ctx)
        if capability == "crucible_ledger.ensure":
            return self._verify_crucible(record, spec, ctx)
        if capability == "production_sub_order.ensure":
            return self._verify_suborder(record, spec, ctx)
        if capability == "furnace_plan.ensure":
            return self._verify_furnace_plans(record, spec, ctx)
        if capability == "furnace_batch_plan.push":
            return self._verify_batch_plan(record, spec, ctx)
        if capability == "furnace_heat_plan.push":
            return self._verify_heat_plan(record, spec, ctx)
        if capability == "furnace_heat_plan.add_wash":
            return self._verify_manual_wash(record, spec, ctx)
        if capability == "furnace_heat_plan.audit":
            return self._verify_heat_audit(record, spec, ctx)
        if capability == "order_plan.ensure":
            return self._verify_order_plan(record, spec, ctx)
        if capability == "outsourced_process_plan.ensure":
            return self._verify_outsource_plan(record, spec, ctx)
        return []

    def cleanup(self, capability: str, record: dict, context: dict | None = None) -> dict:
        return {
            "status": "retained",
            "reason": "航材主数据、坩埚明细及炉次/计划对象存在跨单据引用，适配器默认保留，不自动删除。",
        }
