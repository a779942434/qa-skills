# -*- coding: utf-8 -*-
"""大富专属数据蓝图与适配器的离线回归。"""
from __future__ import annotations

import copy
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qa_skill_common.data_blueprint import (  # noqa: E402
    AdapterError,
    BlockedError,
    DafuAdapter,
    apply_plan,
    create_plan,
    load_catalog,
    verify_plan,
)

CATALOG = ROOT / "data-blueprints"


def _ok(data):
    return {"code": "0", "message": "OK", "data": data}


def _page(rows):
    rows = copy.deepcopy(list(rows))
    return _ok({"records": rows, "total": len(rows), "pages": 1, "current": 1, "size": len(rows) or 30})


class FakeDafuTransport:
    """模拟大富 OpenAPI 的最小内存实现，用于验证适配器和蓝图链路。"""

    def __init__(self):
        self.calls = []
        self.seq = 10000
        self.series = [{"id": "SERIES-1", "productSeriesName": "测试产品系列", "productSeriesCode": "CPXL", "enableInd": 1}]
        self.units = [{"id": "UNIT-1", "unitName": "个", "unitCode": "PCS", "enableInd": 1}]
        self.device_types = [{"id": "DTYPE-1", "name": "测试设备分类", "code": "DTYPE", "enableInd": 1}]
        self.locations = [{"id": "LOC-1", "locationName": "测试地点", "locationCode": "LOC", "enableInd": 1}]
        self.stations = [{"id": "STATION-1", "stationName": "测试站点", "stationCode": "STATION", "enableInd": 1}]
        self.products = {
            "COMP-1": {
                "id": "COMP-1", "productName": "测试组件A", "productCode": "TEST-MAT-001",
                "productSeriesId": "SERIES-1", "unitId": "UNIT-1", "enableInd": 1,
                "chartCode": "", "productStandard": "", "extension": {}, "deleteInd": "0",
            }
        }
        self.procedures = {
            "PROC-1": {"id": "PROC-1", "name": "CNC1", "code": "CNC1", "enableInd": 1, "deleteInd": "0"}
        }
        self.routes = {}
        self.route_details = []
        self.product_boms = []
        self.craft_boms = []
        self.devices = {}
        self.station_relations = []
        self.available_relations = []
        self.constraints = []
        self.standard_beats = []
        self.period_pass = []
        self.suborders = {}
        self.monthly_plans = {}
        self.plan_details = []
        self.failures = []
        self.tasks = {}

    def _id(self, prefix):
        self.seq += 1
        # 与真实大富一致：主键是长数字字符串，便于覆盖 ID/编码两种查询路径。
        return str(2100000000000000000 + self.seq)

    def _list_page(self, rows, payload):
        rows = copy.deepcopy(list(rows))
        page = int((payload or {}).get("page") or 1)
        size = int((payload or {}).get("size") or 30)
        start = (page - 1) * size
        chunk = rows[start:start + size]
        pages = (len(rows) + size - 1) // size if size else 1
        return _ok({"records": chunk, "total": len(rows), "pages": max(1, pages), "current": page, "size": size})

    def _get_source(self, collection, key):
        for item in collection:
            if str(item.get("id")) == str(key):
                return item
        return None

    def request(self, method, path, payload=None):
        method = method.upper()
        path = path.replace("/linkim-pc/admin-console", "")
        payload = copy.deepcopy(payload or {})
        self.calls.append((method, path, copy.deepcopy(payload)))
        if method == "POST" and path == "/main-data/product-series-definition/list":
            return _ok(copy.deepcopy(self.series))
        if method == "POST" and path == "/main-data/unit-of-measure-definition/list":
            return _ok(copy.deepcopy(self.units))
        if method == "POST" and path == "/main-data/device-type-definition/list":
            return _ok(copy.deepcopy(self.device_types))
        if method == "POST" and path == "/main-data/location-definition/list-all":
            return _ok(copy.deepcopy(self.locations))
        if method == "POST" and path == "/main-data/station-definition/get-option":
            return self._list_page(self.stations, payload)
        if method == "POST" and path in ("/main-data/product-definition/page", "/main-data/product-definition/get-option"):
            rows = list(self.products.values())
            if payload.get("ids"):
                rows = [r for r in rows if str(r.get("id")) in {str(x) for x in payload["ids"]}]
            if payload.get("id"):
                rows = [r for r in rows if str(r.get("id")) == str(payload["id"])]
            if payload.get("productCode"):
                rows = [r for r in rows if str(r.get("productCode")) == str(payload["productCode"])]
            if payload.get("productName"):
                rows = [r for r in rows if str(r.get("productName")) == str(payload["productName"])]
            if payload.get("nameOrCode"):
                q = str(payload["nameOrCode"]).lower()
                rows = [r for r in rows if q in str(r.get("productName", "")).lower() or q in str(r.get("productCode", "")).lower() or q == str(r.get("id", "")).lower()]
            if path.endswith("/get-option"):
                return self._list_page(rows, payload)
            return self._list_page(rows, payload)
        if method == "POST" and path == "/main-data/product-definition":
            rid = self._id("PROD")
            row = {
                "id": rid, "deleteInd": "0", "enableInd": payload.get("enableInd", 1),
                "productName": payload.get("productName", ""), "productCode": payload.get("productCode", ""),
                "productSeriesId": payload.get("productSeriesId", ""), "unitId": payload.get("unitId", ""),
                "chartCode": payload.get("chartCode", ""), "productStandard": payload.get("productStandard", ""),
                "extension": copy.deepcopy(payload.get("extension") or {}),
            }
            self.products[rid] = row
            return _ok(copy.deepcopy(row))
        if method == "PUT" and path == "/main-data/product-definition":
            row = self.products.get(str(payload.get("id")))
            if not row:
                return {"code": "10001", "message": "产品不存在"}
            row.update(payload)
            return _ok(copy.deepcopy(row))
        if method == "POST" and path == "/main-data/procedure-definition/page":
            rows = list(self.procedures.values())
            if payload.get("id"):
                rows = [r for r in rows if str(r.get("id")) == str(payload["id"])]
            if payload.get("name"):
                rows = [r for r in rows if str(r.get("name")) == str(payload["name"])]
            if payload.get("code"):
                rows = [r for r in rows if str(r.get("code")) == str(payload["code"])]
            return self._list_page(rows, payload)
        if method == "POST" and path == "/main-data/procedure-definition":
            rid = self._id("PROC")
            row = {
                "id": rid, "name": payload.get("name", ""), "code": payload.get("code", ""),
                "enableInd": payload.get("enableInd", 1), "deleteInd": "0", "extension": {},
            }
            self.procedures[rid] = row
            return _ok(copy.deepcopy(row))
        if method == "PUT" and path == "/main-data/procedure-definition":
            row = self.procedures.get(str(payload.get("id")))
            if not row:
                return {"code": "10001", "message": "工序不存在"}
            row.update(payload)
            return _ok(copy.deepcopy(row))
        if method == "POST" and path == "/main-data/workstation-route-definition/page":
            rows = list(self.routes.values())
            if payload.get("productId"):
                rows = [r for r in rows if str(r.get("productId")) == str(payload["productId"])]
            if payload.get("id"):
                rows = [r for r in rows if str(r.get("id")) == str(payload["id"])]
            if payload.get("name"):
                rows = [r for r in rows if str(r.get("name")) == str(payload["name"])]
            return self._list_page(rows, payload)
        if method == "POST" and path == "/main-data/workstation-route-definition/list-by-product":
            ids = {str(x) for x in payload.get("productIds") or []}
            rows = [r for r in self.routes.values() if str(r.get("productId")) in ids]
            return _ok(copy.deepcopy(rows))
        if method == "POST" and path == "/main-data/workstation-route-definition":
            rid = self._id("ROUTE")
            row = {
                "id": rid, "name": payload.get("name", ""), "productId": payload.get("productId", ""),
                "enableInd": payload.get("enableInd", 1), "audit": 0, "deleteInd": "0",
                "startTime": payload.get("startTime", ""), "endTime": payload.get("endTime", ""),
                "extension": copy.deepcopy(payload.get("extension") or {}),
            }
            self.routes[rid] = row
            return _ok(copy.deepcopy(row))
        if method == "PUT" and path == "/main-data/workstation-route-definition":
            row = self.routes.get(str(payload.get("id")))
            if not row:
                return {"code": "10001", "message": "路线不存在"}
            row.update(payload)
            return _ok(copy.deepcopy(row))
        if method == "POST" and path == "/main-data/workstation-route-definition-detail/list":
            rows = [r for r in self.route_details if str(r.get("workstationRouteId")) == str(payload.get("workstationRouteId"))]
            return _ok(copy.deepcopy(rows))
        if method == "POST" and path == "/main-data/workstation-route-definition-detail":
            rid = self._id("RD")
            row = copy.deepcopy(payload)
            row.update({"id": rid, "deleteInd": "0", "procedureName": self.procedures.get(str(payload.get("procedureId")), {}).get("name", "")})
            self.route_details.append(row)
            return _ok(copy.deepcopy(row))
        if method == "PUT" and path == "/main-data/workstation-route-definition-detail":
            row = self._get_source(self.route_details, payload.get("id"))
            if not row:
                return {"code": "10001", "message": "路线明细不存在"}
            row.update(payload)
            return _ok(copy.deepcopy(row))
        if method == "POST" and path == "/main-data/workstation-route-definition-detail/batch-delete":
            ids = {str(x) for x in payload}
            self.route_details = [r for r in self.route_details if str(r.get("id")) not in ids]
            return _ok(None)
        if method == "POST" and path == "/main-data/workstation-route-definition/audit":
            for rid in payload.get("ids") or []:
                row = self.routes.get(str(rid))
                if row:
                    row["audit"] = int(payload.get("audit") or 0)
            return _ok(None)
        if method == "POST" and path in ("/main-data/product-bom-definition/page", "/main-data/craft-bom-definition/page"):
            rows = self.product_boms if "product-bom" in path else self.craft_boms
            if payload.get("productId"):
                rows = [r for r in rows if str(r.get("productId")) == str(payload["productId"])]
            return self._list_page(rows, payload)
        if method == "POST" and path in ("/main-data/product-bom-definition", "/main-data/craft-bom-definition"):
            rows = self.product_boms if "product-bom" in path else self.craft_boms
            rid = self._id("BOM")
            row = copy.deepcopy(payload)
            row.update({"id": rid, "deleteInd": "0"})
            rows.append(row)
            return _ok(copy.deepcopy(row))
        if method == "PUT" and path in ("/main-data/product-bom-definition", "/main-data/craft-bom-definition"):
            rows = self.product_boms if "product-bom" in path else self.craft_boms
            row = self._get_source(rows, payload.get("id"))
            if not row:
                return {"code": "10001", "message": "BOM 不存在"}
            row.update(payload)
            return _ok(copy.deepcopy(row))
        if method == "POST" and path in ("/main-data/product-bom-definition/batch-delete", "/main-data/craft-bom-definition/batch-delete"):
            rows = self.product_boms if "product-bom" in path else self.craft_boms
            ids = {str(x) for x in payload}
            if "product-bom" in path:
                self.product_boms = [r for r in rows if str(r.get("id")) not in ids]
            else:
                self.craft_boms = [r for r in rows if str(r.get("id")) not in ids]
            return _ok(None)
        if method == "POST" and path == "/main-data/standard-beat-setting/page":
            rows = list(self.standard_beats)
            if payload.get("productId"):
                rows = [r for r in rows if str(r.get("productId")) == str(payload["productId"])]
            return self._list_page(rows, payload)
        if method == "POST" and path == "/main-data/standard-beat-setting":
            rid = self._id("BEAT")
            row = copy.deepcopy(payload)
            row.update({"id": rid, "deleteInd": "0"})
            self.standard_beats.append(row)
            return _ok(copy.deepcopy(row))
        if method == "PUT" and path == "/main-data/standard-beat-setting":
            row = self._get_source(self.standard_beats, payload.get("id"))
            if not row:
                return {"code": "10001", "message": "节拍不存在"}
            row.update(payload)
            return _ok(copy.deepcopy(row))
        if method == "POST" and path == "/main-data/device-definition/page":
            rows = list(self.devices.values())
            if payload.get("deviceUniqueCode"):
                rows = [r for r in rows if str(r.get("deviceUniqueCode")) == str(payload["deviceUniqueCode"])]
            if payload.get("deviceName"):
                rows = [r for r in rows if str(r.get("deviceName")) == str(payload["deviceName"])]
            if payload.get("ids"):
                rows = [r for r in rows if str(r.get("id")) in {str(x) for x in payload["ids"]}]
            if payload.get("id"):
                rows = [r for r in rows if str(r.get("id")) == str(payload["id"])]
            return self._list_page(rows, payload)
        if method == "POST" and path == "/main-data/device-definition":
            rid = self._id("DEV")
            row = {
                "id": rid, "deviceName": payload.get("deviceName", ""),
                "deviceUniqueCode": payload.get("deviceUniqueCode", ""),
                "deviceTypeId": payload.get("deviceTypeId", ""), "locationId": payload.get("locationId", ""),
                "enableInd": payload.get("enableInd", 1), "deleteInd": "0",
                "worksiteCode": payload.get("worksiteCode", ""),
            }
            self.devices[rid] = row
            return _ok(copy.deepcopy(row))
        if method == "PUT" and path == "/main-data/device-definition":
            row = self.devices.get(str(payload.get("id")))
            if not row:
                return {"code": "10001", "message": "设备不存在"}
            row.update(payload)
            return _ok(copy.deepcopy(row))
        if method == "POST" and path == "/main-data/station-definition/station-device-relation/page":
            rows = [r for r in self.station_relations if str(r.get("stationId")) == str(payload.get("stationId"))]
            return self._list_page(rows, payload)
        if method == "POST" and path == "/main-data/station-definition/station-device-relation":
            rid = self._id("SR")
            row = copy.deepcopy(payload)
            row.update({"id": rid, "deleteInd": "0"})
            self.station_relations.append(row)
            return _ok(copy.deepcopy(row))
        if method == "POST" and path == "/main-data/device-available-procedure-associated-definition/page":
            return self._list_page(self.available_relations, payload)
        if method == "POST" and path == "/main-data/device-available-procedure-associated-definition":
            rid = self._id("AP")
            row = copy.deepcopy(payload)
            row.update({"id": rid, "deleteInd": "0"})
            self.available_relations.append(row)
            return _ok(copy.deepcopy(row))
        if method == "PUT" and path == "/main-data/device-available-procedure-associated-definition":
            row = self._get_source(self.available_relations, payload.get("id"))
            if not row:
                return {"code": "10001", "message": "可用工序关系不存在"}
            row.update(payload)
            return _ok(copy.deepcopy(row))
        if method == "POST" and path == "/plan/product-device-procedure-constraint/page":
            rows = [r for r in self.constraints if str(r.get("productId")) == str(payload.get("productId"))]
            return self._list_page(rows, payload)
        if method == "POST" and path == "/plan/product-device-procedure-constraint":
            rid = self._id("CON")
            row = copy.deepcopy(payload)
            row.update({"id": rid, "deleteInd": "0"})
            self.constraints.append(row)
            return _ok(copy.deepcopy(row))
        if method == "PUT" and path == "/plan/product-device-procedure-constraint":
            row = self._get_source(self.constraints, payload.get("id"))
            if not row:
                return {"code": "10001", "message": "产品设备工序约束不存在"}
            row.update(payload)
            return _ok(copy.deepcopy(row))
        if method == "POST" and path == "/plan/procedure-period-pass-constraint/page":
            rows = list(self.period_pass)
            if payload.get("productId"):
                rows = [r for r in rows if str(r.get("productId")) == str(payload["productId"])]
            if payload.get("workstationRouteId"):
                rows = [r for r in rows if str(r.get("workstationRouteId")) == str(payload["workstationRouteId"])]
            return self._list_page(rows, payload)
        if method == "POST" and path == "/plan/procedure-period-pass-constraint":
            rid = self._id("PP")
            row = copy.deepcopy(payload)
            row.update({"id": rid, "deleteInd": "0"})
            self.period_pass.append(row)
            return _ok(copy.deepcopy(row))
        if method == "PUT" and path == "/plan/procedure-period-pass-constraint":
            row = self._get_source(self.period_pass, payload.get("id"))
            if not row:
                return {"code": "10001", "message": "周期合格率约束不存在"}
            row.update(payload)
            return _ok(copy.deepcopy(row))
        if method == "POST" and path == "/plan/plan-sub-order-main/page":
            rows = list(self.suborders.values())
            if payload.get("id"):
                rows = [r for r in rows if str(r.get("id")) == str(payload["id"])]
            if payload.get("subProductionOrder"):
                rows = [r for r in rows if str(r.get("subProductionOrder")) == str(payload["subProductionOrder"])]
            if payload.get("subProductionOrderList"):
                ids = {str(x) for x in payload["subProductionOrderList"]}
                rows = [r for r in rows if str(r.get("subProductionOrder")) in ids]
            return self._list_page(rows, payload)
        if method == "POST" and path == "/plan/plan-sub-order-main":
            rid = self._id("SUB")
            row = copy.deepcopy(payload)
            row.update({"id": rid, "deleteInd": "0"})
            self.suborders[rid] = row
            return _ok(copy.deepcopy(row))
        if method == "PUT" and path == "/plan/plan-sub-order-main":
            row = self.suborders.get(str(payload.get("id")))
            if not row:
                return {"code": "10001", "message": "分单不存在"}
            row.update(payload)
            return _ok(copy.deepcopy(row))
        if method == "POST" and path == "/plan/monthlyProcedurePlanSplit/split":
            for sid in payload.get("subOrderIdList") or []:
                sub = self.suborders.get(str(sid))
                if not sub:
                    continue
                for old in [k for k, v in self.monthly_plans.items() if str(v.get("subOrderId")) == str(sid)]:
                    del self.monthly_plans[old]
                details = [
                    d for d in self.route_details
                    if str(d.get("workstationRouteId")) == str(sub.get("workstationRouteId"))
                    and int(d.get("produceType") or 0) != 1
                ]
                for detail in sorted(details, key=lambda x: int(x.get("sort") or 0)):
                    pid = self._id("MP")
                    self.monthly_plans[pid] = {
                        "id": pid, "deleteInd": "0", "enableInd": 1,
                        "subOrderId": str(sid), "subProductionOrder": sub.get("subProductionOrder"),
                        "productId": sub.get("productId"), "workstationRouteId": sub.get("workstationRouteId"),
                        "procedureId": detail.get("procedureId"), "procedureName": detail.get("procedureName"),
                        "procedureSort": int(detail.get("sort") or 0),
                        "planScheduleNum": sub.get("subOrderNum"),
                        "theoryStartTime": sub.get("startTime"), "theoryFinishTime": sub.get("endTime"),
                        "preScheduledInd": 0, "sourceInd": 0, "locationId": sub.get("locationId"),
                    }
            return _ok(None)
        if method == "POST" and path == "/plan/monthlyProcedurePlan/page":
            rows = list(self.monthly_plans.values())
            if payload.get("subOrderIdIn"):
                ids = {str(x) for x in payload["subOrderIdIn"]}
                rows = [r for r in rows if str(r.get("subOrderId")) in ids]
            if payload.get("idIn"):
                ids = {str(x) for x in payload["idIn"]}
                rows = [r for r in rows if str(r.get("id")) in ids]
            return self._list_page(rows, payload)
        if method == "PUT" and path == "/plan/monthlyProcedurePlan":
            row = self.monthly_plans.get(str(payload.get("id")))
            if not row:
                return {"code": "10001", "message": "月度工序计划不存在"}
            row.update(payload)
            return _ok(copy.deepcopy(row))
        if method == "POST" and path == "/plan/monthlyProcedurePlanResourcePreSchedule/async/submit":
            tid = self._id("TASK")
            ids = list(payload.get("idList") or [])
            self.tasks[tid] = {
                "taskId": tid, "status": 3, "statusName": "成功", "finished": True,
                "totalStep": len(ids), "successStep": len(ids), "successStepName": "资源预排完成",
                "progress": 100, "message": "共勾选{}条月度工序计划，其中排产完成{}条".format(len(ids), len(ids)),
                "failMessage": "", "startTime": 1, "endTime": 2,
            }
            for mid in ids:
                plan = self.monthly_plans.get(str(mid)) or {}
                self.plan_details.append({
                    "id": self._id("PD"), "subNum": plan.get("subProductionOrder"),
                    "procedureName": plan.get("procedureName"), "deviceName": "测试设备",
                })
            return _ok(tid)
        if method == "POST" and path == "/plan/monthlyProcedurePlanResourcePreSchedule/async/detail":
            task = self.tasks.get(str(payload.get("taskId")))
            return _ok(copy.deepcopy(task)) if task else {"code": "10001", "message": "任务不存在"}
        if method == "POST" and path == "/plan/plan-detail/page":
            rows = list(self.plan_details)
            if payload.get("subNumList"):
                ids = {str(x) for x in payload["subNumList"]}
                rows = [r for r in rows if str(r.get("subNum")) in ids]
            return self._list_page(rows, payload)
        if method == "POST" and path == "/plan/monthlyProcedurePlanScheduleFailRecord/page":
            rows = list(self.failures)
            if payload.get("subProductionOrderIn"):
                ids = {str(x) for x in payload["subProductionOrderIn"]}
                rows = [r for r in rows if str(r.get("subProductionOrder")) in ids]
            return self._list_page(rows, payload)
        raise AssertionError("FakeDafuTransport 未实现: {} {} payload={}".format(method, path, payload))


def base_inputs():
    return {
        "product.name": "大富全链路测试产品",
        "product.code": "QA-DAFU-001",
        "product.series": "测试产品系列",
        "product.unit": "个",
        "product.enabled": True,
        "product.chart_code": "CHART-DAFU-001",
        "product.product_standard": "测试规格",
        "product.extension": {"productVersion": "V1"},
        "route.name": "大富全链路工艺路线",
        "route.procedures": [
            {
                "use_existing": "CNC1", "produce_type": "自制", "locations": ["测试地点"],
                "same_device": True, "same_sort_num": 1,
            },
            {
                "create": {"name": "DAFU-标准工序2"},
                "produce_type": "自制", "locations": ["测试地点"],
                "same_device": True, "same_sort_num": 1,
            },
        ],
        "route.locations": [],
        "route.require_approved": True,
        "route.enabled": True,
        "route.allow_extra_details": False,
        "route.start_time": "",
        "route.end_time": "",
        "include.product_bom": True,
        "product_bom.items": [{"component_ref": "TEST-MAT-001", "quantity": 2}],
        "include.process_bom": True,
        "process_bom.items": [{"component_ref": "TEST-MAT-001", "quantity": 1, "procedure_ref": "DAFU-标准工序2"}],
        "resource.procedures": [
            {
                "procedure": "CNC1", "standard_beat_seconds": 360, "pass_rate": 1.0, "lead_time_hours": 0,
                "devices": [
                    {"name": "DAFU-设备1", "device_sort": 1,
                     "type": "测试设备分类", "location": "测试地点", "station": "测试站点"},
                ],
            },
            {
                "procedure": "DAFU-标准工序2", "standard_beat_seconds": 300, "pass_rate": 1.0, "lead_time_hours": 0,
                "devices": [
                    {"name": "DAFU-设备1", "device_sort": 1},
                    {"name": "DAFU-设备2", "device_sort": 2,
                     "type": "测试设备分类", "location": "测试地点"},
                ],
            },
        ],
        "resource.product_series": "",
        "resource.default_device_type": "测试设备分类",
        "resource.default_location": "测试地点",
        "resource.default_station": "",
        "resource.default_standard_beat_seconds": 300,
        "resource.standard_beat_mode": "device_type",
        "resource.include_standard_beats": True,
        "resource.include_period_pass": True,
        "resource.create_missing_devices": True,
        "resource.disable_extra_constraints": True,
        "resource.replace_available_procedures": False,
        "resource.check_route_membership": True,
        "monthly_plan.sub_order_no": "QA-DAFU-SUB-001",
        "monthly_plan.quantity": 1000,
        "monthly_plan.start_time": "2027-01-01 08:00:00",
        "monthly_plan.end_time": "2027-01-25 17:00:00",
        "monthly_plan.seed_sub_order": "",
        "monthly_plan.location": "测试地点",
        "monthly_plan.production_order": "",
        "monthly_plan.split": True,
        "monthly_plan.apply_defaults": True,
        "monthly_plan.default_quantity": 500,
        "monthly_plan.window_start": "2027-01-01 08:00:00",
        "monthly_plan.stagger_days": 1,
        "monthly_plan.duration_days": 3,
        "monthly_plan.procedures": [],
        "execute.pre_schedule": False,
        "execute.timeout_seconds": 5,
        "execute.poll_interval_seconds": 0.01,
        "execute.require_success": False,
    }


class DafuBlueprintTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store_dir = Path(self.tmp.name) / "data-plans"
        self.transport = FakeDafuTransport()
        self.adapter = DafuAdapter(config={
            "state_file": str(Path(self.tmp.name) / "owners.json"),
            "procedure_code_prefix": "TEST-GX-",
            "procedure_code_digits": 7,
            "device_code_prefix": "TEST-SB-",
            "device_code_digits": 7,
        }, workspace=self.tmp.name, transport=self.transport)

    def _plan(self, blueprint, inputs=None, plan_id=None):
        return create_plan(
            blueprint, inputs or base_inputs(), adapter=self.adapter,
            catalog_root=CATALOG, store_dir=self.store_dir, plan_id=plan_id,
        )

    def _apply(self, plan_id):
        return apply_plan(plan_id, adapter=self.adapter, store_dir=self.store_dir, confirm=True)

    def test_dafu_catalog_contains_expected_blueprints(self):
        catalog = load_catalog(CATALOG)
        for bid in (
            "dafu/master-data/product",
            "dafu/master-data/process-route",
            "dafu/master-data/product-bom",
            "dafu/master-data/process-bom",
            "dafu/master-data/resource-config",
            "dafu/planning/monthly-plan",
            "dafu/planning/monthly-plan-adjust",
            "dafu/planning/resource-pre-schedule-run",
            "dafu/scenarios/resource-pre-schedule-ready",
        ):
            self.assertIn(bid, catalog)
            self.assertEqual(catalog[bid]["logic"], "dafu")
            self.assertEqual(catalog[bid]["status"], "published")

    def test_full_resource_pre_schedule_chain(self):
        plan = self._plan("dafu/scenarios/resource-pre-schedule-ready", plan_id="dp-dafu-full")
        self.assertEqual(plan["status"], "needs_review", plan.get("blocked"))
        result = self._apply("dp-dafu-full")
        self.assertTrue(result["ok"], result)
        self.assertTrue(verify_plan("dp-dafu-full", adapter=self.adapter, store_dir=self.store_dir)["ok"])

        # 产品、路线和两条工序明细
        self.assertEqual(len(self.transport.products), 2)
        self.assertEqual(len(self.transport.routes), 1)
        route = next(iter(self.transport.routes.values()))
        self.assertEqual(route["audit"], 1)
        details = sorted([d for d in self.transport.route_details if d["workstationRouteId"] == route["id"]], key=lambda x: x["sort"])
        self.assertEqual(len(details), 2)
        self.assertEqual(details[0]["extension"].get("extension01"), "Y")
        self.assertEqual(details[0].get("sameSortNum"), 1)
        self.assertEqual(details[1]["produceType"], 0)

        # 产品 BOM / 工艺 BOM
        self.assertEqual(len(self.transport.product_boms), 1)
        self.assertEqual(len(self.transport.craft_boms), 1)
        self.assertEqual(self.transport.product_boms[0]["bomProductQty"], 2)
        self.assertEqual(self.transport.craft_boms[0]["bomProductQty"], 1)

        # 设备：2 台，1 号设备被两道工序共用；站点与可用工序关系齐全
        self.assertEqual(len(self.transport.devices), 2)
        dev1 = next(d for d in self.transport.devices.values() if d["deviceName"] == "DAFU-设备1")
        dev2 = next(d for d in self.transport.devices.values() if d["deviceName"] == "DAFU-设备2")
        self.assertRegex(dev1["deviceUniqueCode"], r"^TEST-SB-\d{7}$")
        self.assertRegex(dev2["deviceUniqueCode"], r"^TEST-SB-\d{7}$")
        self.assertEqual(len(self.transport.station_relations), 1)
        available = {r["deviceId"]: r["procedureIds"] for r in self.transport.available_relations}
        self.assertEqual(len(available[dev1["id"]].split(",")), 2)
        self.assertEqual(len(available[dev2["id"]].split(",")), 1)

        # 产品设备工序约束：CNC1→设备1；工序2→设备1、设备2
        active_constraints = [c for c in self.transport.constraints if int(c.get("enableInd") or 0) == 1]
        self.assertEqual(len(active_constraints), 3)
        proc2 = next(p for p in self.transport.procedures.values() if p["name"] == "DAFU-标准工序2")
        self.assertRegex(proc2["code"], r"^TEST-GX-\d{7}$")
        proc2_constraints = sorted([c for c in active_constraints if c["procedureId"] == proc2["id"]], key=lambda x: x["deviceSort"])
        self.assertEqual([c["deviceSort"] for c in proc2_constraints], [1, 2])
        self.assertEqual({c["deviceId"] for c in proc2_constraints}, {dev1["id"], dev2["id"]})

        # 标准节拍（通用设备 -1 + 设备分类）与周期合格率
        self.assertEqual(len(self.transport.standard_beats), 2)
        self.assertTrue(all(str(b["deviceId"]) == "-1" for b in self.transport.standard_beats))
        self.assertEqual(sorted(float(b["standardBeatValue"]) for b in self.transport.standard_beats), [300.0, 360.0])
        self.assertEqual(len(self.transport.period_pass), 2)

        # 分单与月度计划
        sub = next(iter(self.transport.suborders.values()))
        self.assertEqual(sub["subProductionOrder"], "QA-DAFU-SUB-001")
        self.assertEqual(str(sub["subOrderNum"]), "1000")
        plans = sorted(self.transport.monthly_plans.values(), key=lambda x: x["procedureSort"])
        self.assertEqual(len(plans), 2)
        self.assertEqual([float(p["planScheduleNum"]) for p in plans], [500.0, 500.0])
        self.assertEqual(int(plans[1]["theoryStartTime"]) - int(plans[0]["theoryStartTime"]), 86400000)
        self.assertEqual(int(plans[0]["theoryFinishTime"]) - int(plans[0]["theoryStartTime"]), 3 * 86400000)

    def test_same_plan_reuses_existing_chain_and_second_plan_does_not_duplicate(self):
        first = self._plan("dafu/scenarios/resource-pre-schedule-ready", plan_id="dp-dafu-reuse-1")
        self.assertEqual(first["status"], "needs_review", first.get("blocked"))
        self.assertTrue(self._apply("dp-dafu-reuse-1")["ok"])
        snapshot = {
            "products": len(self.transport.products), "routes": len(self.transport.routes),
            "devices": len(self.transport.devices), "constraints": len(self.transport.constraints),
            "beats": len(self.transport.standard_beats), "suborders": len(self.transport.suborders),
            "monthly_plans": len(self.transport.monthly_plans),
        }
        second = self._plan("dafu/scenarios/resource-pre-schedule-ready", plan_id="dp-dafu-reuse-2")
        self.assertEqual(second["status"], "needs_review", second.get("blocked"))
        self.assertTrue(self._apply("dp-dafu-reuse-2")["ok"])
        after = {
            "products": len(self.transport.products), "routes": len(self.transport.routes),
            "devices": len(self.transport.devices), "constraints": len(self.transport.constraints),
            "beats": len(self.transport.standard_beats), "suborders": len(self.transport.suborders),
            "monthly_plans": len(self.transport.monthly_plans),
        }
        self.assertEqual(snapshot, after)

    def test_monthly_plan_copy_from_seed_and_adjust(self):
        self.assertTrue(self._apply("dp-dafu-copy-base")["ok"]) if self._plan("dafu/scenarios/resource-pre-schedule-ready", plan_id="dp-dafu-copy-base")["status"] == "needs_review" else self.fail("base plan blocked")
        copy_inputs = {
            "monthly_plan.sub_order_no": "QA-DAFU-SUB-002",
            "monthly_plan.quantity": 200,
            "monthly_plan.start_time": "2027-02-01 08:00:00",
            "monthly_plan.end_time": "2027-02-10 17:00:00",
            "monthly_plan.seed_sub_order": "QA-DAFU-SUB-001",
            "monthly_plan.product": "",
            "monthly_plan.route": "",
            "monthly_plan.location": "",
            "monthly_plan.production_order": "",
            "monthly_plan.split": True,
            "monthly_plan.apply_defaults": False,
            "monthly_plan.default_quantity": 0,
            "monthly_plan.window_start": "",
            "monthly_plan.stagger_days": 1,
            "monthly_plan.duration_days": 3,
            "monthly_plan.procedures": [],
        }
        plan = self._plan("dafu/planning/monthly-plan", copy_inputs, plan_id="dp-dafu-copy")
        self.assertEqual(plan["status"], "needs_review", plan.get("blocked"))
        self.assertTrue(self._apply("dp-dafu-copy")["ok"])
        copied = next(s for s in self.transport.suborders.values() if s["subProductionOrder"] == "QA-DAFU-SUB-002")
        copied_plans = [p for p in self.transport.monthly_plans.values() if p["subOrderId"] == copied["id"]]
        self.assertEqual(len(copied_plans), 2)
        self.assertTrue(all(str(p["planScheduleNum"]) == "200" for p in copied_plans))

        adjust_inputs = {
            "monthly_plan.sub_order_no": "QA-DAFU-SUB-002",
            "monthly_plan.quantity": 300,
            "monthly_plan.start_time": "2027-02-02 08:00:00",
            "monthly_plan.end_time": "2027-02-12 17:00:00",
            "monthly_plan.apply_defaults": True,
            "monthly_plan.default_quantity": 150,
            "monthly_plan.window_start": "2027-02-02 08:00:00",
            "monthly_plan.stagger_days": 1,
            "monthly_plan.duration_days": 2,
            "monthly_plan.procedures": [],
        }
        adj = self._plan("dafu/planning/monthly-plan-adjust", adjust_inputs, plan_id="dp-dafu-adjust")
        self.assertEqual(adj["status"], "needs_review", adj.get("blocked"))
        self.assertTrue(self._apply("dp-dafu-adjust")["ok"])
        updated = [p for p in self.transport.monthly_plans.values() if p["subOrderId"] == copied["id"]]
        self.assertTrue(all(float(p["planScheduleNum"]) == 150.0 for p in updated))
        self.assertEqual(int(updated[1]["theoryStartTime"]) - int(updated[0]["theoryStartTime"]), 86400000)
        self.assertEqual(int(updated[0]["theoryFinishTime"]) - int(updated[0]["theoryStartTime"]), 2 * 86400000)

        time_only = {
            "monthly_plan.sub_order_no": "QA-DAFU-SUB-002",
            "monthly_plan.quantity": 0,
            "monthly_plan.start_time": "2027-02-03 08:00:00",
            "monthly_plan.end_time": "2027-02-12 17:00:00",
            "monthly_plan.apply_defaults": True,
            "monthly_plan.default_quantity": 0,
            "monthly_plan.window_start": "2027-02-03 08:00:00",
            "monthly_plan.stagger_days": 2,
            "monthly_plan.duration_days": 4,
            "monthly_plan.procedures": [],
        }
        adj2 = self._plan("dafu/planning/monthly-plan-adjust", time_only, plan_id="dp-dafu-adjust-time")
        self.assertEqual(adj2["status"], "needs_review", adj2.get("blocked"))
        self.assertTrue(self._apply("dp-dafu-adjust-time")["ok"])
        sub_after = next(s for s in self.transport.suborders.values() if s["subProductionOrder"] == "QA-DAFU-SUB-002")
        self.assertEqual(str(sub_after["subOrderNum"]), "300")
        updated2 = sorted([p for p in self.transport.monthly_plans.values() if p["subOrderId"] == copied["id"]], key=lambda x: x["procedureSort"])
        self.assertTrue(all(float(p["planScheduleNum"]) == 150.0 for p in updated2))
        self.assertEqual(int(updated2[1]["theoryStartTime"]) - int(updated2[0]["theoryStartTime"]), 2 * 86400000)
        self.assertEqual(int(updated2[0]["theoryFinishTime"]) - int(updated2[0]["theoryStartTime"]), 4 * 86400000)

    def test_external_procedure_is_excluded_from_monthly_plan(self):
        inputs = base_inputs()
        inputs["product.name"] = "外协链路测试产品"
        inputs["product.code"] = "QA-DAFU-EXT-001"
        inputs["route.name"] = "外协链路测试路线"
        inputs["route.procedures"] = [
            {"use_existing": "CNC1", "produce_type": "自制", "locations": ["测试地点"]},
            {"create": {"name": "外协测试工序"}, "produce_type": "外协", "locations": ["测试地点"]},
        ]
        inputs["include.product_bom"] = False
        inputs["include.process_bom"] = False
        inputs["resource.procedures"] = [
            {"procedure": "CNC1", "devices": []},
            {"procedure": "外协测试工序", "devices": []},
        ]
        inputs["resource.include_standard_beats"] = False
        inputs["resource.include_period_pass"] = False
        inputs["monthly_plan.sub_order_no"] = "QA-DAFU-EXT-SUB-001"
        inputs["monthly_plan.apply_defaults"] = False
        inputs["monthly_plan.default_quantity"] = 0
        inputs["monthly_plan.window_start"] = ""
        plan = self._plan("dafu/scenarios/resource-pre-schedule-ready", inputs, plan_id="dp-dafu-ext")
        self.assertEqual(plan["status"], "needs_review", plan.get("blocked"))
        self.assertTrue(self._apply("dp-dafu-ext")["ok"])
        sub = next(s for s in self.transport.suborders.values() if s["subProductionOrder"] == "QA-DAFU-EXT-SUB-001")
        plans = [p for p in self.transport.monthly_plans.values() if p["subOrderId"] == sub["id"]]
        self.assertEqual(len(plans), 1)
        cnc = next(p for p in self.transport.procedures.values() if p["name"] == "CNC1")
        self.assertEqual(plans[0]["procedureId"], cnc["id"])

    def test_missing_reuse_only_device_blocks_plan(self):
        self.assertTrue(self._apply("dp-dafu-missing-base")["ok"]) if self._plan("dafu/scenarios/resource-pre-schedule-ready", plan_id="dp-dafu-missing-base")["status"] == "needs_review" else self.fail("base plan blocked")
        product = next(p for p in self.transport.products.values() if p["productCode"] == "QA-DAFU-001")
        route = next(iter(self.transport.routes.values()))
        inputs = {
            "resource.product": product["id"],
            "resource.route": route["id"],
            "resource.procedures": [
                {"procedure": "CNC1", "devices": [{"code": "NOT-EXIST", "reuse_only": True}]}
            ],
            "resource.product_series": "SERIES-1",
            "resource.default_device_type": "测试设备分类",
            "resource.default_location": "测试地点",
            "resource.default_station": "",
            "resource.default_standard_beat_seconds": 300,
            "resource.standard_beat_mode": "device_type",
            "resource.include_standard_beats": True,
            "resource.include_period_pass": True,
            "resource.create_missing_devices": True,
            "resource.disable_extra_constraints": True,
            "resource.replace_available_procedures": False,
            "resource.check_route_membership": True,
        }
        plan = self._plan("dafu/master-data/resource-config", inputs, plan_id="dp-dafu-missing-device")
        self.assertEqual(plan["status"], "blocked")
        reasons = "\n".join(x.get("reason", "") for x in plan.get("blocked") or [])
        self.assertIn("设备不存在", reasons)

    def test_async_pre_schedule_run_blueprint(self):
        self.assertTrue(self._apply("dp-dafu-run-base")["ok"]) if self._plan("dafu/scenarios/resource-pre-schedule-ready", plan_id="dp-dafu-run-base")["status"] == "needs_review" else self.fail("base plan blocked")
        plan_record = next(iter(self.transport.monthly_plans.values()))
        plan_ids = [p["id"] for p in self.transport.monthly_plans.values()]
        inputs = {
            "run.monthly_plan_ids": plan_ids,
            "run.sub_order": "QA-DAFU-SUB-001",
            "run.timeout_seconds": 5,
            "run.poll_interval_seconds": 0.01,
            "run.require_success": False,
        }
        plan = self._plan("dafu/planning/resource-pre-schedule-run", inputs, plan_id="dp-dafu-run")
        self.assertEqual(plan["status"], "needs_review", plan.get("blocked"))
        result = self._apply("dp-dafu-run")
        self.assertTrue(result["ok"], result)
        status = self.transport.tasks
        self.assertEqual(len(status), 1)
        task = next(iter(status.values()))
        self.assertTrue(task["finished"])
        # 模拟的明细接口按分单回读到了月度计划对应的排产明细
        self.assertGreaterEqual(len(self.transport.plan_details), len(plan_ids))
        self.assertTrue(verify_plan("dp-dafu-run", adapter=self.adapter, store_dir=self.store_dir)["ok"])


if __name__ == "__main__":
    unittest.main()
