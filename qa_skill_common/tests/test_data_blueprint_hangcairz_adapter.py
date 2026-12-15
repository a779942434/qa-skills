# -*- coding: utf-8 -*-
"""航材适配器离线回归：用内存 transport 跑通完整链路和幂等复用。"""
from __future__ import annotations

import copy
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qa_skill_common.data_blueprint.templating import flatten_mapping  # noqa: E402
from qa_skill_common.data_blueprint import (  # noqa: E402
    AdapterError,
    HangcairzAdapter,
    apply_plan,
    create_plan,
    verify_plan,
)

CATALOG = ROOT / "data-blueprints"
PREFIX = "QAHC-TEST"


def _ok(data):
    return {"code": "0", "message": "OK", "data": data}


def _page(rows, payload=None):
    payload = payload or {}
    page = int(payload.get("page") or 1)
    size = int(payload.get("size") or 30)
    start = (page - 1) * size
    chunk = copy.deepcopy(list(rows)[start:start + size])
    pages = (len(rows) + size - 1) // size if rows else 1
    return _ok({"records": chunk, "total": len(rows), "pages": max(1, pages), "current": page, "size": size})


class FakeHangcairzTransport:
    """模拟航材接口的最小内存 transport，验证适配器链路契约。"""

    def __init__(self):
        self.seq = 1000
        self.calls = []
        self.series = [{"id": "SER-1", "productSeriesName": "测试系列", "productSeriesCode": "TEST-CPXL-1", "enableInd": 1}]
        self.units = [{"id": "UNIT-1", "unitName": "测试千克", "unitCode": "KG", "enableInd": 1}]
        self.locations = [{"id": "LOC-1", "locationName": "测试车间", "locationCode": "LOC-1", "enableInd": 1}]
        self.device_types = [{"id": "DT-1", "name": "测试设备分类", "code": "DT-1", "enableInd": 1}]
        self.products = {
            "PROD-C": {
                "id": "PROD-C", "tenantId": "TENANT-1", "productName": "C测试产品",
                "productCode": "C-CP-0001", "productSeriesId": "SER-1", "unitId": "UNIT-1",
                "enableInd": 1, "deleteInd": "0", "chartCode": "", "productStandard": "",
                "extension": {"materialGrade": "C产品材料牌号"},
            }
        }
        self.procedures = {}
        self.devices = {}
        self.routes = {}
        self.route_details = {}
        self.constraints = []
        self.beats = []
        self.alloy_rules = []
        self.wash_defs = []
        self.wash_details = []
        self.crucibles = {}
        self.crucible_procs = []
        self.crucible_mats = []
        self.crucible_devs = []
        self.crucible_details = []
        self.production_orders = []
        self.suborders = []
        self.furnace_plans = []
        self.batch_rows = []
        self.heat_rows = []
        self.order_plans = []
        self.outsource_plans = []
        self.failures = []

    def _id(self, prefix):
        self.seq += 1
        return "{}-{}".format(prefix, self.seq)

    def _list(self, key, payload=None):
        return _page(self.__dict__[key], payload)

    def _filter_list(self, rows, payload):
        rows = list(rows)
        for field, value in (payload or {}).items():
            if field in ("page", "size") or value in (None, "", [], {}):
                continue
            if rows and not any(field in r for r in rows):
                continue
            if isinstance(value, list):
                rows = [r for r in rows if str(r.get(field)) in {str(x) for x in value}]
            else:
                rows = [r for r in rows if str(r.get(field)) == str(value)]
        return rows

    def request(self, method, path, payload=None):
        method = method.upper()
        path = path.replace("/linkim-pc/admin-console", "")
        payload = copy.deepcopy(payload if payload is not None else {})
        self.calls.append((method, path, copy.deepcopy(payload)))

        def page_result(key):
            return _page(self._filter_list(self.__dict__[key], payload), payload)

        # -------- 基础主数据 --------
        if method == "POST" and path == "/main-data/product-series-definition/list":
            return _ok(copy.deepcopy(self.series))
        if method == "POST" and path == "/main-data/unit-of-measure-definition/list":
            return _ok(copy.deepcopy(self.units))
        if method == "POST" and path == "/main-data/location-definition/list-all":
            return _ok(copy.deepcopy(self.locations))
        if method == "POST" and path == "/main-data/device-type-definition/list":
            return _ok(copy.deepcopy(self.device_types))

        if method == "POST" and path == "/main-data/product-definition/page":
            rows = list(self.products.values())
            for key in ("productCode", "productName", "id"):
                if payload.get(key):
                    rows = [r for r in rows if str(r.get(key)) == str(payload[key])]
            return _page(rows, payload)
        if method == "POST" and path == "/main-data/product-definition":
            rid = self._id("PROD")
            row = copy.deepcopy(payload)
            row.update({"id": rid, "tenantId": "TENANT-1", "deleteInd": "0", "extension": copy.deepcopy(payload.get("extension") or {})})
            self.products[rid] = row
            return _ok({"id": rid})
        if method == "PUT" and path == "/main-data/product-definition":
            rid = str(payload.get("id"))
            if rid not in self.products:
                return {"code": "10001", "message": "产品不存在"}
            self.products[rid].update(copy.deepcopy(payload))
            return _ok(self.products[rid])

        if method == "POST" and path == "/main-data/procedure-definition/list":
            rows = list(self.procedures.values())
            for key in ("code", "name", "id"):
                if payload.get(key):
                    rows = [r for r in rows if str(r.get(key)) == str(payload[key])]
            return _page(rows, payload)
        if method == "POST" and path == "/main-data/procedure-definition":
            rid = self._id("PROC")
            row = copy.deepcopy(payload)
            row.update({"id": rid, "deleteInd": "0", "tenantId": "TENANT-1"})
            self.procedures[rid] = row
            return _ok({"id": rid})
        if method == "PUT" and path == "/main-data/procedure-definition":
            rid = str(payload.get("id"))
            if rid not in self.procedures:
                return {"code": "10001", "message": "工序不存在"}
            self.procedures[rid].update(copy.deepcopy(payload))
            return _ok(self.procedures[rid])

        if method == "POST" and path == "/main-data/device-definition/page":
            rows = list(self.devices.values())
            for key in ("deviceUniqueCode", "deviceName", "id"):
                if payload.get(key):
                    rows = [r for r in rows if str(r.get(key)) == str(payload[key])]
            return _page(rows, payload)
        if method == "POST" and path == "/main-data/device-definition":
            rid = self._id("DEV")
            row = copy.deepcopy(payload)
            row.update({"id": rid, "deleteInd": "0", "tenantId": "TENANT-1"})
            self.devices[rid] = row
            return _ok({"id": rid})
        if method == "PUT" and path == "/main-data/device-definition":
            rid = str(payload.get("id"))
            if rid not in self.devices:
                return {"code": "10001", "message": "设备不存在"}
            self.devices[rid].update(copy.deepcopy(payload))
            return _ok(self.devices[rid])

        # -------- 工艺路线 --------
        if method == "POST" and path == "/main-data/workstation-route-definition/page":
            rows = list(self.routes.values())
            if payload.get("productId"):
                rows = [r for r in rows if str(r.get("productId")) == str(payload["productId"])]
            return _page(rows, payload)
        if method == "POST" and path == "/main-data/workstation-route-definition/list-by-product":
            rows = list(self.routes.values())
            if payload.get("productIds"):
                ids = {str(x) for x in payload["productIds"]}
                rows = [r for r in rows if str(r.get("productId")) in ids]
            if "enableInd" in payload:
                rows = [r for r in rows if int(r.get("enableInd") or 0) == int(payload["enableInd"])]
            if "auditInd" in payload:
                rows = [r for r in rows if int(r.get("audit") or 0) == int(payload["auditInd"])]
            return _ok(copy.deepcopy(rows))
        if method == "POST" and path == "/main-data/workstation-route-definition":
            rid = self._id("ROUTE")
            row = copy.deepcopy(payload)
            row.update({"id": rid, "audit": 0, "deleteInd": "0", "tenantId": "TENANT-1"})
            self.routes[rid] = row
            return _ok({"id": rid})
        if method == "PUT" and path == "/main-data/workstation-route-definition":
            rid = str(payload.get("id"))
            self.routes[rid].update(copy.deepcopy(payload))
            return _ok(self.routes[rid])
        if method == "POST" and path == "/main-data/workstation-route-definition/audit":
            for rid in payload.get("ids") or []:
                if str(rid) in self.routes:
                    self.routes[str(rid)]["audit"] = int(payload.get("audit") or 1)
            return _ok(None)
        if method == "POST" and path == "/main-data/workstation-route-definition-detail/list":
            rid = str(payload.get("workstationRouteId"))
            return _ok(copy.deepcopy(self.route_details.get(rid, [])))
        if method == "POST" and path == "/main-data/workstation-route-definition-detail":
            rid = str(payload.get("workstationRouteId"))
            row = copy.deepcopy(payload)
            row.update({"id": self._id("RD"), "deleteInd": "0",
                        "procedureName": self.procedures.get(str(payload.get("procedureId")), {}).get("name", ""),
                        "procedureCode": self.procedures.get(str(payload.get("procedureId")), {}).get("code", "")})
            self.route_details.setdefault(rid, []).append(row)
            return _ok(row)
        if method == "PUT" and path == "/main-data/workstation-route-definition-detail":
            for rid, rows in self.route_details.items():
                for idx, row in enumerate(rows):
                    if str(row.get("id")) == str(payload.get("id")):
                        rows[idx].update(copy.deepcopy(payload))
                        return _ok(rows[idx])
            return {"code": "10001", "message": "路线明细不存在"}

        # -------- 约束和标准节拍 --------
        if method == "POST" and path == "/plan/product-device-procedure-constraint/page":
            rows = self._filter_list(self.constraints, payload)
            return _page(rows, payload)
        if method == "POST" and path == "/plan/product-device-procedure-constraint":
            row = copy.deepcopy(payload)
            row.update({"id": self._id("CON"), "deleteInd": "0"})
            self.constraints.append(row)
            return _ok({"id": row["id"]})
        if method == "PUT" and path == "/plan/product-device-procedure-constraint":
            for row in self.constraints:
                if str(row.get("id")) == str(payload.get("id")):
                    row.update(copy.deepcopy(payload))
                    return _ok(row)
            return {"code": "10001", "message": "约束不存在"}

        if method == "POST" and path == "/main-data/standard-beat-setting/exist":
            rows = [r for r in self.beats
                    if all(str(r.get(k) or "-1") == str(payload.get(k) or "-1")
                           for k in ("productId", "procedureId", "deviceId", "deviceTypeId", "mouldId", "mouldCategoryId"))]
            return _ok(copy.deepcopy(rows))
        if method == "POST" and path == "/main-data/standard-beat-setting/page":
            return _page(self._filter_list(self.beats, payload), payload)
        if method == "POST" and path == "/main-data/standard-beat-setting":
            row = copy.deepcopy(payload)
            row.update({"id": self._id("BEAT"), "deleteInd": "0", "mouldId": "通用", "mouldCategoryId": "通用"})
            self.beats.append(row)
            return _ok({"id": row["id"]})
        if method == "PUT" and path == "/main-data/standard-beat-setting":
            for row in self.beats:
                if str(row.get("id")) == str(payload.get("id")):
                    row.update(copy.deepcopy(payload))
                    return _ok(row)
            return {"code": "10001", "message": "节拍不存在"}

        # -------- 合金污染规则 --------
        if method == "POST" and path == "/plan/alloy-contamination-rule/page":
            return _page(self._filter_list(self.alloy_rules, payload), payload)
        if method in ("POST", "PUT") and path == "/plan/alloy-contamination-rule":
            if method == "PUT":
                for row in self.alloy_rules:
                    if str(row.get("id")) == str(payload.get("id")):
                        row.update(copy.deepcopy(payload))
                        return _ok(row)
                return {"code": "10001", "message": "规则不存在"}
            row = copy.deepcopy(payload)
            row.update({"id": self._id("RULE"), "auditInd": 0, "deleteInd": "0"})
            self.alloy_rules.append(row)
            return _ok({"id": row["id"]})
        if method == "POST" and path == "/plan/alloy-contamination-rule/audit":
            for rid in payload:
                for row in self.alloy_rules:
                    if str(row.get("id")) == str(rid):
                        row["auditInd"] = 1
            return _ok(None)

        # -------- 洗炉产品定义 --------
        if method == "POST" and path == "/plan/wash-product-definition/page":
            return _page(self.wash_defs, payload)
        if method == "POST" and path == "/plan/wash-product-definition":
            row = copy.deepcopy(payload)
            row.update({"id": self._id("WASHDEF"), "deleteInd": "0"})
            self.wash_defs.append(row)
            return _ok({"id": row["id"]})
        if method == "POST" and path == "/plan/wash-product-detail/page":
            return _page(self.wash_details, payload)
        if method == "POST" and path == "/plan/wash-product-detail":
            prod = self.products.get(str(payload.get("washProductId")), {})
            row = copy.deepcopy(payload)
            row.update({"id": self._id("WASHDETAIL"), "deleteInd": "0",
                        "washProductCode": prod.get("productCode", ""), "washProductName": prod.get("productName", ""),
                        "washMaterialTypeName": {0: "专用洗炉料", 1: "通用洗炉料", 2: "料头重熔"}.get(int(payload.get("washMaterialType") or 0), "")})
            self.wash_details.append(row)
            return _ok({"id": row["id"]})
        if method == "PUT" and path == "/plan/wash-product-detail":
            for row in self.wash_details:
                if str(row.get("id")) == str(payload.get("id")):
                    row.update(copy.deepcopy(payload))
                    return _ok(row)
            return {"code": "10001", "message": "洗炉子表不存在"}

        # -------- 坩埚台账 --------
        if method == "POST" and path == "/plan/crucible-definition/list":
            return _ok(copy.deepcopy(list(self.crucibles.values())))
        if method == "POST" and path == "/plan/crucible-definition":
            row = copy.deepcopy(payload)
            row.update({"id": self._id("CRU"), "deleteInd": "0"})
            self.crucibles[row["id"]] = row
            return _ok({"id": row["id"]})
        if method == "PUT" and path == "/plan/crucible-definition":
            rid = str(payload.get("id"))
            self.crucibles[rid].update(copy.deepcopy(payload))
            return _ok(self.crucibles[rid])
        for suffix, collection, key, prefix in (
            ("process", "crucible_procs", "procedureId", "CRPROC"),
            ("material", "crucible_mats", "materialGrade", "CRMAT"),
            ("device", "crucible_devs", "deviceId", "CRDEV"),
        ):
            if method == "POST" and path == "/plan/crucible-{}-definition/page".format(suffix):
                return _page(self._filter_list(self.__dict__[collection], payload), payload)
            if method in ("POST", "PUT") and path == "/plan/crucible-{}-definition".format(suffix):
                coll = self.__dict__[collection]
                if method == "PUT":
                    for row in coll:
                        if str(row.get("id")) == str(payload.get("id")):
                            row.update(copy.deepcopy(payload))
                            return _ok(row)
                    return {"code": "10001", "message": "坩埚页签不存在"}
                row = copy.deepcopy(payload)
                row.update({"id": self._id(prefix), "deleteInd": "0"})
                if suffix == "process":
                    proc = self.procedures.get(str(payload.get("procedureId")), {})
                    row["procedureName"] = proc.get("name", "")
                    row["procedureCode"] = proc.get("code", "")
                elif suffix == "device":
                    dev = self.devices.get(str(payload.get("deviceId")), {})
                    row["deviceName"] = dev.get("deviceName", "")
                coll.append(row)
                return _ok({"id": row["id"]})
        if method == "POST" and path == "/plan/crucible-detail/generate-code":
            cid = str(payload.get("crucibleDefinitionId"))
            code = "GG{:06d}".format(len(self.crucible_details) + 1)
            row = {"id": self._id("CRD"), "crucibleDefinitionId": cid, "crucibleCode": code}
            self.crucible_details.append(row)
            return _ok({"crucibleCode": code, "crucibleDetailId": row["id"]})

        # -------- 生产订单 / 分单 --------
        if method == "POST" and path == "/plan/planOrderMain/page":
            return _page(self._filter_list(self.production_orders, payload), payload)
        if method == "POST" and path == "/plan/planOrderMain":
            row = copy.deepcopy(payload)
            row.update({"id": self._id("PO"), "deleteInd": "0"})
            self.production_orders.append(row)
            return _ok({"id": row["id"]})
        if method == "POST" and path == "/plan/plan-sub-order-main/page":
            rows = self._filter_list(self.suborders, payload)
            return _page(rows, payload)
        if method == "POST" and path == "/plan/plan-sub-order-main":
            row = copy.deepcopy(payload)
            row.update({"id": self._id("SUB"), "deleteInd": "0"})
            self.suborders.append(row)
            return _ok({"id": row["id"]})
        if method == "PUT" and path == "/plan/plan-sub-order-main":
            for row in self.suborders:
                if str(row.get("id")) == str(payload.get("id")):
                    row.update(copy.deepcopy(payload))
                    return _ok(row)
            return {"code": "10001", "message": "分单不存在"}

        # -------- 熔炼炉计划 --------
        if method == "POST" and path == "/plan/melting-furnace-plan/generate":
            for item in payload.get("items") or []:
                sub_id = str(item.get("subOrderId"))
                sub = next((x for x in self.suborders if str(x.get("id")) == sub_id), {})
                row = copy.deepcopy(item)
                row.update({
                    "id": self._id("FP"), "subNum": sub.get("subProductionOrder", ""),
                    "productId": sub.get("productId", ""), "locationId": sub.get("locationId", ""),
                    "pushedInd": 0, "pushedNum": "0", "pushStatus": 0,
                    "remainNum": str(item.get("planNum", "")),
                    "planFinishDate": str(item.get("planFinishDate", "")),
                    "batchFinishDate": str(item.get("batchFinishDate", "")),
                    "deleteInd": "0",
                })
                self.furnace_plans.append(row)
            return _ok(None)
        if method == "POST" and path == "/plan/melting-furnace-push/page":
            return _page(self._filter_list(self.furnace_plans, payload), payload)
        if method == "POST" and path == "/plan/melting-furnace-push/push/prepare":
            rows = []
            for pid in payload if isinstance(payload, list) else []:
                plan = next((x for x in self.furnace_plans if str(x.get("id")) == str(pid)), None)
                if plan:
                    rows.append({"id": plan["id"], "batchFinishDate": plan.get("batchFinishDate"),
                                 "remainNum": plan.get("remainNum"), "planNum": plan.get("planNum")})
            return _ok(rows)
        if method == "POST" and path == "/plan/melting-furnace-push/push/submit":
            for group in payload.get("groups") or []:
                fp_id = str(group.get("furnacePlanId"))
                plan = next((x for x in self.furnace_plans if str(x.get("id")) == fp_id), None)
                if not plan:
                    return {"code": "20001", "message": "炉计划不存在"}
                for item in group.get("batchItems") or []:
                    cid = str(item.get("crucibleDefinitionId"))
                    code = str(item.get("crucibleCode"))
                    existing_group = [r for r in self.batch_rows if r.get("crucibleCode") == code]
                    seq = max([int(r.get("sequenceNo") or 0) for r in existing_group] or [0])
                    batch_no = "LPC{:06d}".format(len({r.get("batchNo") for r in self.batch_rows}) + 1)
                    cdev = next((x for x in self.crucible_devs
                                 if str(x.get("crucibleDefinitionId")) == cid and str(x.get("deviceId")) == str(plan.get("deviceId"))), None)
                    first_wash = bool(cdev and int(cdev.get("firstWashInd") or 0) == 1 and not existing_group)
                    if first_wash:
                        wash_def = next((x for x in self.wash_defs if str(x.get("targetProductId")) == str(plan.get("productId"))), None)
                        detail = None
                        if wash_def:
                            details = [x for x in self.wash_details if str(x.get("washProductDefinitionId")) == str(wash_def.get("id"))]
                            details.sort(key=lambda x: int(x.get("priority") or 0))
                            detail = details[0] if details else None
                        wash_prod = self.products.get(str(detail.get("washProductId"))) if detail else None
                        if wash_prod:
                            seq += 1
                            self.batch_rows.append({
                                "id": self._id("BP"), "furnacePlanId": fp_id, "subNum": None,
                                "batchNo": batch_no, "productId": wash_prod["id"], "productCode": wash_prod["productCode"],
                                "productName": wash_prod["productName"],
                                "materialGrade": (wash_prod.get("extension") or {}).get("materialGrade", ""),
                                "type": 1, "crucibleName": item.get("crucibleName"),
                                "crucibleCode": code, "deviceId": plan.get("deviceId"), "planNum": str(int(cdev.get("capacity") or 0)),
                                "openFurnaceDate": str(item.get("openFurnaceDate")), "sequenceNo": seq,
                                "pushedInd": 0, "batchFinishDate": plan.get("batchFinishDate"),
                            })
                    seq += 1
                    sub = next((x for x in self.suborders if str(x.get("id")) == str(plan.get("subOrderId"))), {})
                    prod = self.products.get(str(plan.get("productId")), {})
                    self.batch_rows.append({
                        "id": self._id("BP"), "furnacePlanId": fp_id, "subNum": sub.get("subProductionOrder"),
                        "subOrderId": plan.get("subOrderId"), "batchNo": batch_no,
                        "productId": prod.get("id"), "productCode": prod.get("productCode", ""),
                        "productName": prod.get("productName", ""),
                        "materialGrade": (prod.get("extension") or {}).get("materialGrade", ""),
                        "type": 0, "crucibleName": item.get("crucibleName"), "crucibleCode": code,
                        "deviceId": plan.get("deviceId"), "planNum": str(item.get("planNum")),
                        "openFurnaceDate": str(item.get("openFurnaceDate")), "sequenceNo": seq,
                        "pushedInd": 0, "batchFinishDate": plan.get("batchFinishDate"),
                        "processRouteId": plan.get("processRouteId"),
                    })
                    plan["pushedInd"] = 1
                    plan["pushedNum"] = str(plan.get("planNum"))
                    plan["pushStatus"] = 2
            return _ok(None)
        if method == "POST" and path == "/plan/melting-furnace-batch/page-tree":
            groups = []
            seen = []
            for row in self.batch_rows:
                code = row.get("crucibleCode")
                if code in seen:
                    continue
                seen.append(code)
                rows = [r for r in self.batch_rows if r.get("crucibleCode") == code]
                cid = next((str(x.get("crucibleDefinitionId")) for x in self.crucible_details if x.get("crucibleCode") == code), "")
                cdev = next((x for x in self.crucible_devs if str(x.get("crucibleDefinitionId")) == cid), {})
                groups.append({
                    "crucibleName": rows[0].get("crucibleName"), "crucibleCode": code,
                    "usedCount": len(rows), "crucibleLife": 20, "remainCount": 20 - len(rows),
                    "capacity": cdev.get("capacity"), "openFurnaceDate": rows[0].get("openFurnaceDate"),
                    "detailPage": {"records": copy.deepcopy(rows), "total": len(rows), "pages": 1},
                })
            return _ok(groups)

        # -------- 炉次下推 --------
        if method == "POST" and path == "/plan/furnace-heat-push/prepare":
            items = []
            for bid in payload.get("batchIds") or []:
                row = next((x for x in self.batch_rows if str(x.get("id")) == str(bid)), None)
                if not row:
                    continue
                wash_plans = []
                if int(row.get("type") or 0) == 0:
                    prev_rows = [r for r in self.batch_rows
                                 if str(r.get("crucibleCode")) == str(row.get("crucibleCode"))
                                 and int(r.get("type") or 0) == 0
                                 and int(r.get("sequenceNo") or 0) < int(row.get("sequenceNo") or 0)]
                    if prev_rows:
                        prev_rows.sort(key=lambda r: int(r.get("sequenceNo") or 0))
                        prev = prev_rows[-1]
                        prev_prod = self.products.get(str(prev.get("productId")), {})
                        cur_prod = self.products.get(str(row.get("productId")), {})
                        prev_grade = (prev_prod.get("extension") or {}).get("materialGrade", "")
                        cur_grade = (cur_prod.get("extension") or {}).get("materialGrade", "")
                        rule = next((x for x in self.alloy_rules
                                     if str(x.get("sourceGrade") or "") == str(prev_grade)
                                     and str(x.get("targetGrade") or "") == str(cur_grade)
                                     and int(x.get("washInd") or 0) == 1), None)
                        if rule:
                            wash_def = next((x for x in self.wash_defs
                                             if str(x.get("targetProductId")) == str(row.get("productId"))), None)
                            detail = None
                            if wash_def:
                                details = [x for x in self.wash_details
                                           if str(x.get("washProductDefinitionId")) == str(wash_def.get("id"))]
                                details.sort(key=lambda x: int(x.get("priority") or 0))
                                detail = details[0] if details else None
                            wash_prod = self.products.get(str(detail.get("washProductId"))) if detail else None
                            if wash_prod:
                                cdev = next((x for x in self.crucible_devs
                                             if str(x.get("crucibleDefinitionId")) == str(next(
                                                 (d.get("crucibleDefinitionId") for d in self.crucible_details
                                                  if d.get("crucibleCode") == row.get("crucibleCode")), ""))
                                             and str(x.get("deviceId")) == str(row.get("deviceId"))), {})
                                wash_plans.append({
                                    "washProductCode": wash_prod.get("productCode"),
                                    "washProductName": wash_prod.get("productName"),
                                    "feedKg": cdev.get("capacity") or row.get("planNum"),
                                    "processRouteId": "",
                                })
                items.append({"batchId": str(bid), "planNum": row.get("planNum"), "washPlans": wash_plans})
            return _ok(items)
        if method == "POST" and path == "/plan/furnace-heat-push/push":
            for group in payload.get("groups") or []:
                bid = str(group.get("batchId"))
                row = next((x for x in self.batch_rows if str(x.get("id")) == bid), None)
                if not row:
                    continue
                existing_seq = [int(r.get("sequenceNo") or 0) for r in self.heat_rows
                                if str(r.get("crucibleCode")) == str(row.get("crucibleCode"))]
                seq = max(existing_seq or [0])
                for wash in group.get("washPlans") or []:
                    wash_prod = next((p for p in self.products.values()
                                      if str(p.get("productCode")) == str(wash.get("washProductCode"))), {})
                    seq += 1
                    self.heat_rows.append({
                        "id": self._id("HEAT"), "batchId": bid, "batchNo": "洗护作业",
                        "furnaceHeatNo": "LCH{:06d}".format(len(self.heat_rows) + 1),
                        "productId": wash_prod.get("id", ""), "productCode": wash_prod.get("productCode", ""),
                        "productName": wash_prod.get("productName", ""),
                        "materialGrade": (wash_prod.get("extension") or {}).get("materialGrade", ""),
                        "crucibleCode": row.get("crucibleCode"), "crucibleName": row.get("crucibleName"),
                        "type": 1, "status": 0, "sequenceNo": seq, "feedKg": str(wash.get("feedKg") or row.get("planNum")),
                        "subNum": row.get("subNum"), "productId": row.get("productId"),
                        "deviceId": row.get("deviceId"), "processRouteId": row.get("processRouteId"),
                        "meltingStartTime": row.get("openFurnaceDate"), "meltingEndTime": row.get("openFurnaceDate"),
                    })
                seq += 1
                self.heat_rows.append({
                    "id": self._id("HEAT"), "batchId": bid, "batchNo": row.get("batchNo"),
                    "furnaceHeatNo": "LCH{:06d}".format(len(self.heat_rows) + 1),
                    "productId": row.get("productId"), "productCode": row.get("productCode", ""),
                    "productName": row.get("productName", ""), "materialGrade": row.get("materialGrade", ""),
                    "crucibleCode": row.get("crucibleCode"), "crucibleName": row.get("crucibleName"),
                    "type": 0, "status": 0, "sequenceNo": seq, "feedKg": str(row.get("planNum") or ""),
                    "fedWeight": str(float(row.get("planNum") or 0) * 2),
                    "subNum": row.get("subNum"), "deviceId": row.get("deviceId"),
                    "processRouteId": row.get("processRouteId"), "subOrderPlanNum": str(row.get("planNum") or ""),
                    "meltingStartTime": row.get("openFurnaceDate"), "meltingEndTime": row.get("openFurnaceDate"),
                })
            return _ok(None)
        if method == "POST" and path == "/plan/furnace-heat/page-tree":
            groups = []
            seen = []
            for row in self.heat_rows:
                code = row.get("crucibleCode")
                if code in seen:
                    continue
                seen.append(code)
                rows = [r for r in self.heat_rows if r.get("crucibleCode") == code]
                groups.append({
                    "crucibleName": rows[0].get("crucibleName"), "crucibleCode": code,
                    "usedCount": len(rows), "crucibleLife": 20, "remainCount": 20 - len(rows),
                    "detailPage": {"records": copy.deepcopy(rows), "total": len(rows), "pages": 1},
                })
            return _ok(groups)

        if method == "POST" and path == "/plan/furnace-heat/wash/prepare":
            target = next((r for r in self.heat_rows if str(r.get("id")) == str(payload.get("id"))), None)
            wash_def = next((x for x in self.wash_defs if str(x.get("targetProductId")) == str(target.get("productId"))), None) if target else None
            detail = None
            if wash_def:
                details = [x for x in self.wash_details if str(x.get("washProductDefinitionId")) == str(wash_def.get("id"))]
                details.sort(key=lambda x: int(x.get("priority") or 0))
                detail = details[0] if details else None
            prod = self.products.get(str(detail.get("washProductId"))) if detail else {}
            return _ok({
                "defaultWashProductId": prod.get("id"), "defaultWashProductCode": prod.get("productCode"),
                "defaultWashProductName": prod.get("productName"), "defaultFeedKg": target.get("feedKg") if target else None,
                "processRouteOptions": [],
            })
        if method == "POST" and path == "/plan/furnace-heat/wash/add":
            target = next((r for r in self.heat_rows if str(r.get("id")) == str(payload.get("targetId"))), None)
            if not target:
                return {"code": "20001", "message": "目标炉次不存在"}
            seq = int(target.get("sequenceNo") or 0)
            for r in self.heat_rows:
                if str(r.get("crucibleCode")) == str(target.get("crucibleCode")) and int(r.get("sequenceNo") or 0) >= seq:
                    r["sequenceNo"] = int(r.get("sequenceNo") or 0) + 1
            prod = self.products.get(str(payload.get("washProductId")), {})
            self.heat_rows.append({
                "id": self._id("HEAT"), "batchId": target.get("batchId"), "batchNo": "洗护作业",
                "furnaceHeatNo": "LCH{:06d}".format(len(self.heat_rows) + 1),
                "productId": prod.get("id"), "productCode": prod.get("productCode", ""),
                "productName": prod.get("productName", ""), "materialGrade": (prod.get("extension") or {}).get("materialGrade", ""),
                "crucibleCode": target.get("crucibleCode"), "crucibleName": target.get("crucibleName"),
                "type": 1, "status": 0, "sequenceNo": seq, "feedKg": str(payload.get("feedKg") or ""),
                "subNum": target.get("subNum"), "processRouteId": target.get("processRouteId"),
            })
            return _ok({"id": self._id("HEAT")})
        if method == "POST" and path == "/plan/furnace-heat/audit":
            for hid in payload.get("ids") or []:
                row = next((r for r in self.heat_rows if str(r.get("id")) == str(hid)), None)
                if not row:
                    continue
                row["status"] = 1
                if row.get("subNum") and int(row.get("type") or 0) == 0:
                    self._generate_downstream(row)
            return _ok(None)

        # -------- 下游计划 --------
        if method == "POST" and path == "/plan/plan-detail/page":
            return _page(self._filter_list(self.order_plans, payload), payload)
        if method == "PUT" and path == "/plan/plan-detail":
            for row in self.order_plans:
                if str(row.get("id")) == str(payload.get("id")):
                    row.update(copy.deepcopy(payload))
                    return _ok(row)
            return {"code": "10001", "message": "订单计划不存在"}
        if method == "POST" and path == "/plan/plan-detail/batch-audit":
            for oid in payload:
                for row in self.order_plans:
                    if str(row.get("id")) == str(oid):
                        row["auditInd"] = 1
            return _ok(None)
        if method == "POST" and path == "/plan/outsource-scheduling/procedure-plan/page":
            return _page(self.outsource_plans, payload)

        return {"code": "404", "message": "FakeHangcairzTransport 未实现 {} {}".format(method, path)}

    def _generate_downstream(self, heat_row):
        sub_no = heat_row.get("subNum")
        sub = next((x for x in self.suborders if str(x.get("subProductionOrder")) == str(sub_no)), None)
        if not sub:
            return
        details = self.route_details.get(str(sub.get("workstationRouteId")), [])
        ext_base = {
            "hcProductName": heat_row.get("productName", ""),
            "furnaceHeatNo": heat_row.get("furnaceHeatNo", ""),
            "hcProductCode": heat_row.get("productCode", ""),
            "furnaceBatchNo": heat_row.get("batchNo", ""),
            "smeltingDeviceName": "{}".format(heat_row.get("crucibleName", "")),
            "hcSubOrderNum": sub_no,
        }
        for d in details:
            proc = self.procedures.get(str(d.get("procedureId")), {})
            if int((proc.get("extension") or {}).get("smeltingInd") or 0) == 1:
                continue
            if int(d.get("produceType") or 0) == 0:
                self.order_plans.append({
                    "id": self._id("OP"), "serialNum": heat_row["furnaceHeatNo"], "subNum": sub_no,
                    "subOrderId": sub["id"], "productionOrder": sub.get("productionOrder", ""),
                    "productId": sub.get("productId"), "workstationRouteId": sub.get("workstationRouteId"),
                    "procedureId": d.get("procedureId"), "planNum": sub.get("subOrderNum"),
                    "startTime": sub.get("startTime"), "endTime": sub.get("endTime"),
                    "productionScheduleTime": sub.get("startTime"), "auditInd": 0,
                    "extension": dict(ext_base), "deleteInd": "0",
                })
            else:
                ext = dict(ext_base)
                ext["hcSourceHeatId"] = heat_row.get("id")
                self.outsource_plans.append({
                    "id": self._id("OS"), "subProductionOrder": sub_no,
                    "productionOrder": sub.get("productionOrder", ""), "productId": sub.get("productId"),
                    "procedureId": d.get("procedureId"), "outsourceDemandNum": sub.get("subOrderNum"),
                    "outsourcedNum": "0", "remainingOutsourceNum": sub.get("subOrderNum"),
                    "outsourceStatusName": "待委外", "extension": ext, "deleteInd": "0",
                })


def _inputs():
    return {
        "product": {
            "name": "QA-HC-产品A", "code": "TEST-CP-0000011", "series": "测试系列", "unit": "测试千克",
            "enabled": True, "material_grade": "QA-HC-材料牌号A",
        },
        "procedure": {
            "items": [
                {"name": "QA-HC-熔炼工序1", "code": "TEST-GX-0000011", "enabled": True, "rework_ind": 0, "smelting_ind": True},
                {"name": "QA-HC-自制后工序2", "code": "TEST-GX-0000012", "enabled": True, "rework_ind": 0, "smelting_ind": False},
                {"name": "QA-HC-外协后工序3", "code": "TEST-GX-0000013", "enabled": True, "rework_ind": 0, "smelting_ind": False},
            ]
        },
        "device": {
            "items": [{
                "name": "QA-HC-设备1", "code": "TEST-SB-0000011", "worksite_code": "9001001",
                "location": "测试车间", "device_type": "测试设备分类", "enabled": True,
            }]
        },
        "route": {
            "name": "QA-HC-工艺路线", "is_main": True, "enabled": True, "require_approved": True,
            "allow_extra_details": False, "locations": ["测试车间"],
            "procedures": [
                {"procedure": "QA-HC-熔炼工序1", "sort": 1, "produce_type": "自制", "smelting_ind": True},
                {"procedure": "QA-HC-自制后工序2", "sort": 2, "produce_type": "自制", "smelting_ind": False},
                {"procedure": "QA-HC-外协后工序3", "sort": 3, "produce_type": "外协", "smelting_ind": False},
            ],
        },
        "resource": {
            "procedures": [
                {"procedure": "QA-HC-熔炼工序1", "devices": [{"device": "QA-HC-设备1", "device_sort": 1, "standard_beat_seconds": 3600}]},
                {"procedure": "QA-HC-自制后工序2", "devices": [{"device": "QA-HC-设备1", "device_sort": 1, "standard_beat_seconds": 3600}]},
                {"procedure": "QA-HC-外协后工序3", "devices": [{"device": "QA-HC-设备1", "device_sort": 1, "standard_beat_seconds": 3600}]},
            ],
            "include_standard_beats": True, "default_standard_beat_seconds": 300, "disable_extra_constraints": True,
        },
        "crucible": {
            "name": "QA-HC-坩埚A", "name_no": "QA-HC-CR-001", "life": 20, "enabled": True,
            "remark": "QA-HC 完整链路", "procedures": ["QA-HC-熔炼工序1"],
            "material_grades": ["QA-HC-材料牌号A"],
            "devices": [{"device": "QA-HC-设备1", "capacity": 30, "replacement_time_hours": 25, "first_piece_wash": True}],
        },
        "alloy_rule": {
            "rules": [{
                "source_material_grade": "QA-HC-材料牌号A", "target_material_grade": "QA-HC-材料牌号A",
                "need_wash": False, "wash_times": 1, "priority": "高", "rule_description": "同牌号不洗炉", "enabled": True,
            }],
            "require_approved": True,
        },
        "wash_def": {
            "items": [{"wash_product": "C测试产品", "wash_type": "专用洗炉料", "priority": 1, "enabled": True}]
        },
        "sub_order": {
            "no": "QA-HC-SUB-001", "location": "测试车间", "quantity": 30,
            "start_time": "2027-01-02 08:00:00", "end_time": "2027-01-05 17:00:00", "extension": {},
        },
        "furnace_plan": {
            "allocations": [{
                "sub_order": "QA-HC-SUB-001", "procedure": "QA-HC-熔炼工序1", "device": "QA-HC-设备1",
                "route": "QA-HC-工艺路线", "planned_quantity": 30,
                "plan_completion_date": "2027-01-05 17:00:00",
                "furnace_batch_completion_date": "2026-12-29 17:00:00",
                "priority": "普通",
            }]
        },
        "batch_plan": {
            "crucible_code": "", "auto_generate_crucible": True, "quantity": 30,
            "start_date": "2026-12-29 17:00:00", "priority": "", "remark": "QA-HC 炉批次",
        },
        "heat_plan": {"audit": True, "include_manual_wash": False, "manual_wash_items": []},
        "downstream": {
            "include": True, "include_order_plan": True, "include_outsourced_plan": True,
            "fill_dates": True, "start_time": "2027-01-02 08:00:00",
            "end_time": "2027-01-05 17:00:00", "audit": True,
        },
    }


class HangcairzAdapterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store_dir = Path(self.tmp.name) / "data-plans"
        self.transport = FakeHangcairzTransport()
        self.adapter = HangcairzAdapter(
            config={
                "state_file": str(Path(self.tmp.name) / "owners.json"),
                "defaults": {
                    "product_series": "测试系列", "unit": "测试千克", "location": "测试车间",
                    "device_type": "测试设备分类", "product_code_prefix": "TEST-CP-",
                    "procedure_code_prefix": "TEST-GX-", "device_code_prefix": "TEST-SB-",
                },
            },
            workspace=self.tmp.name,
            transport=self.transport,
        )

    def _plan(self):
        return create_plan(
            "hangcairz/scenarios/full-chain", flatten_mapping(_inputs()), adapter=self.adapter,
            catalog_root=CATALOG, store_dir=self.store_dir, plan_id="dp-hangcairz-full",
            allow_draft=True, logic="hangcairz",
        )

    def test_capabilities_are_complete(self):
        self.assertTrue({
            "product.ensure", "procedure.ensure", "device.ensure", "process_route.ensure",
            "product_device_procedure_constraint.ensure", "alloy_contamination_rule.ensure",
            "wash_product_definition.ensure", "crucible_ledger.ensure", "production_sub_order.ensure",
            "furnace_plan.ensure", "furnace_batch_plan.push", "furnace_heat_plan.push",
            "furnace_heat_plan.audit", "order_plan.ensure", "outsourced_process_plan.ensure",
        }.issubset(self.adapter.capabilities()))

    def test_full_chain_and_idempotent_verify(self):
        plan = self._plan()
        self.assertEqual(plan["status"], "needs_review", plan.get("blocked"))
        result = apply_plan("dp-hangcairz-full", adapter=self.adapter, store_dir=self.store_dir, confirm=True)
        self.assertTrue(result["ok"], result)
        self.assertTrue(self.transport.heat_rows)
        self.assertTrue(all(int(x.get("status") or 0) >= 1 for x in self.transport.heat_rows))
        self.assertTrue(self.transport.order_plans)
        self.assertTrue(all(int(x.get("auditInd") or 0) == 1 for x in self.transport.order_plans))
        self.assertTrue(self.transport.outsource_plans)
        self.assertTrue(all(x.get("extension", {}).get("furnaceHeatNo") for x in self.transport.outsource_plans))
        # 首炉洗炉批次 + 生产批次，以及对应的两条炉次
        self.assertTrue(any(int(x.get("type") or 0) == 1 for x in self.transport.batch_rows))
        self.assertGreaterEqual(len(self.transport.heat_rows), 2)
        # 二次执行应走幂等校验，不重复创建
        before = len(self.transport.furnace_plans), len(self.transport.heat_rows), len(self.transport.order_plans)
        result2 = apply_plan("dp-hangcairz-full", adapter=self.adapter, store_dir=self.store_dir, confirm=True)
        self.assertTrue(result2["ok"], result2)
        after = len(self.transport.furnace_plans), len(self.transport.heat_rows), len(self.transport.order_plans)
        self.assertEqual(before, after)
        self.assertTrue(verify_plan("dp-hangcairz-full", adapter=self.adapter, store_dir=self.store_dir)["ok"])

    def _apply_full(self):
        plan = self._plan()
        self.assertEqual(plan["status"], "needs_review", plan.get("blocked"))
        result = apply_plan("dp-hangcairz-full", adapter=self.adapter, store_dir=self.store_dir, confirm=True)
        self.assertTrue(result["ok"], result)
        return result

    def test_cross_batch_pollution_wash(self):
        self._apply_full()
        product_a = next(p for p in self.transport.products.values()
                         if p.get("productCode") == "TEST-CP-0000011")
        product_b = copy.deepcopy(product_a)
        product_b.update({"id": "PROD-B", "productName": "QA-HC-产品B", "productCode": "TEST-CP-0000012",
                          "extension": {"materialGrade": "QA-HC-材料牌号B"}})
        self.transport.products["PROD-B"] = product_b
        self.transport.wash_defs.append({"id": "WASHDEF-B", "targetProductId": "PROD-B"})
        self.transport.wash_details.append({
            "id": "WASHDETAIL-B", "washProductDefinitionId": "WASHDEF-B",
            "washProductId": "PROD-C", "washMaterialType": 0, "priority": 1,
            "washProductCode": "C-CP-0001", "washProductName": "C测试产品",
            "washMaterialTypeName": "专用洗炉料",
        })
        self.transport.alloy_rules.append({
            "id": "RULE-AB", "sourceGrade": "QA-HC-材料牌号A", "targetGrade": "QA-HC-材料牌号B",
            "washInd": 1, "washCount": 1, "priority": 0, "ruleDesc": "A->B 洗炉", "auditInd": 1,
        })
        first_batch = next(r for r in self.transport.batch_rows if int(r.get("type") or 0) == 0)
        max_seq = max(int(r.get("sequenceNo") or 0) for r in self.transport.batch_rows
                      if r.get("crucibleCode") == first_batch["crucibleCode"])
        self.transport.batch_rows.append({
            "id": "BP-B", "furnacePlanId": "FP-B", "subNum": "QA-HC-SUB-B", "batchNo": "LPC-B",
            "productId": "PROD-B", "productCode": "TEST-CP-0000012", "productName": "QA-HC-产品B",
            "materialGrade": "QA-HC-材料牌号B", "type": 0, "crucibleName": first_batch["crucibleName"],
            "crucibleCode": first_batch["crucibleCode"], "deviceId": first_batch["deviceId"],
            "planNum": "30", "openFurnaceDate": "1802000000000", "sequenceNo": max_seq + 1,
            "pushedInd": 0, "batchFinishDate": "1802000000000", "processRouteId": first_batch.get("processRouteId"),
        })
        self.adapter._invalidate()
        spec = {"batch_plans": ["BP-B"], "auto_generate_wash": True}
        record = self.adapter.create("furnace_heat_plan.push", spec, {"plan_id": "p-cross"})
        self.assertEqual(len(record["heat_plan_ids"]), 2)
        self.assertTrue(any(r.get("type") == 1 and r.get("product_code") == "C-CP-0001"
                            for r in record["heat_rows"]))
        self.assertTrue(record.get("wash_plan_ids"))
        self.assertEqual(self.adapter.verify("furnace_heat_plan.push", record, spec), [])

    def test_manual_wash_add_and_verify(self):
        self._apply_full()
        product = next(p for p in self.transport.products.values()
                       if p.get("productCode") == "TEST-CP-0000011")
        existing_heat = self.transport.heat_rows[0]
        seq = max(int(r.get("sequenceNo") or 0) for r in self.transport.heat_rows
                  if r.get("crucibleCode") == existing_heat["crucibleCode"]) + 1
        self.transport.heat_rows.append({
            "id": "HEAT-TARGET", "batchId": "BP-TARGET", "batchNo": "LPC-TARGET",
            "furnaceHeatNo": "LCH999999", "productId": product["id"],
            "productCode": product["productCode"], "productName": product["productName"],
            "materialGrade": product.get("extension", {}).get("materialGrade", ""),
            "crucibleName": existing_heat.get("crucibleName"), "crucibleCode": existing_heat["crucibleCode"],
            "type": 0, "status": 0, "sequenceNo": seq, "feedKg": "30", "subNum": "QA-HC-SUB-001",
            "deviceId": existing_heat.get("deviceId"),
        })
        self.adapter._invalidate()
        spec = {"items": [{"target_heat_plan": "HEAT-TARGET", "wash_product": "C测试产品", "feed_kg": 30}]}
        self.assertEqual(self.adapter.find("furnace_heat_plan.add_wash", spec, {"plan_id": "p-m"}), [])
        record = self.adapter.create("furnace_heat_plan.add_wash", spec, {"plan_id": "p-m"})
        self.assertEqual(len(record["heat_plan_ids"]), 1)
        self.assertEqual(record["heat_rows"][0]["product_code"], "C-CP-0001")
        self.assertEqual(self.adapter.verify("furnace_heat_plan.add_wash", record, spec), [])
        self.assertTrue(self.adapter.find("furnace_heat_plan.add_wash", spec, {"plan_id": "p-m"}))

    def test_missing_hangcairz_specific_input_raises(self):
        self.transport.locations = []
        with self.assertRaises(AdapterError):
            self.adapter.create("device.ensure", {
                "items": [{"name": "缺省配置设备", "code": "TEST-SB-9999999",
                           "worksite_code": "9999999", "enabled": True}]
            }, {"plan_id": "p"})


if __name__ == "__main__":
    unittest.main()
