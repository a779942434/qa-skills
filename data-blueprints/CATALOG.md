# 测试数据蓝图目录

> 本文件由 `python scripts/qa_data.py catalog --write` 自动生成，请勿手工修改；新增/修改蓝图后重新生成并提交。

| 造数逻辑 | 业务域 | 蓝图 ID | 类型 | 状态 | 版本 | 能造什么 | 必需输入 | 需审核 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| dafu | master-data | `dafu/master-data/procedure` | 数据蓝图 | 已发布 | 1 | 大富造工序 | procedure.name | 否 |
| dafu | master-data | `dafu/master-data/process-bom` | 数据蓝图 | 已发布 | 1 | 大富维护工艺 BOM | process_bom.product、process_bom.route、process_bom.items | 是 |
| dafu | master-data | `dafu/master-data/process-route` | 数据蓝图 | 已发布 | 1 | 大富造工艺路线与工序明细 | route.name、route.product、route.procedures | 是 |
| dafu | master-data | `dafu/master-data/product` | 数据蓝图 | 已发布 | 1 | 大富造产品 | product.name | 否 |
| dafu | master-data | `dafu/master-data/product-bom` | 数据蓝图 | 已发布 | 1 | 大富维护产品 BOM | product_bom.product、product_bom.items | 是 |
| dafu | master-data | `dafu/master-data/resource-config` | 数据蓝图 | 已发布 | 1 | 大富维护资源预排关联关系 | resource.product、resource.route、resource.procedures | 是 |
| dafu | planning | `dafu/planning/monthly-plan` | 数据蓝图 | 已发布 | 1 | 大富造月度工序计划（复制种子分单并拆分） | monthly_plan.sub_order_no、monthly_plan.quantity、monthly_plan.start_time、monthly_plan.end_time | 是 |
| dafu | planning | `dafu/planning/monthly-plan-adjust` | 数据蓝图 | 已发布 | 1 | 大富调整已有分单和月度工序计划时间 | monthly_plan.sub_order_no | 是 |
| dafu | planning | `dafu/planning/resource-pre-schedule-run` | 数据蓝图 | 已发布 | 1 | 大富执行异步资源预排并收集结果 | 无 | 是 |
| dafu | scenarios | `dafu/scenarios/resource-pre-schedule-ready` | 组合场景 | 已发布 | 1 | 大富资源预排全链路造数 | product.name、route.name、route.procedures、resource.procedures、monthly_plan.sub_order_no、monthly_plan.quantity、monthly_plan.start_time、monthly_plan.end_time | 是 |
| 航材 (hangcairz) | master-data | `hangcairz/master-data/alloy-contamination-rule` | 数据蓝图 | 草稿 | 1 | 航材维护合金污染规则 | alloy_rule.rules | 是 |
| 航材 (hangcairz) | master-data | `hangcairz/master-data/crucible-ledger` | 数据蓝图 | 草稿 | 1 | 航材维护坩埚台账定义 | crucible.name、crucible.name_no、crucible.life、crucible.procedures、crucible.material_grades、crucible.devices | 是 |
| 航材 (hangcairz) | master-data | `hangcairz/master-data/device` | 数据蓝图 | 草稿 | 1 | 航材建设备台账 | device.items | 否 |
| 航材 (hangcairz) | master-data | `hangcairz/master-data/procedure` | 数据蓝图 | 草稿 | 1 | 航材造标准工序（含熔炼工序标识） | procedure.items | 否 |
| 航材 (hangcairz) | master-data | `hangcairz/master-data/process-route` | 数据蓝图 | 草稿 | 1 | 航材造工艺路线与工序明细 | route.name、route.product、route.procedures | 是 |
| 航材 (hangcairz) | master-data | `hangcairz/master-data/product` | 数据蓝图 | 草稿 | 1 | 航材造产品（含材料牌号） | product.name、product.material_grade | 否 |
| 航材 (hangcairz) | master-data | `hangcairz/master-data/product-device-procedure-constraint` | 数据蓝图 | 草稿 | 1 | 航材维护产品设备工序约束与标准节拍 | constraint.product、constraint.procedures | 是 |
| 航材 (hangcairz) | master-data | `hangcairz/master-data/wash-product-definition` | 数据蓝图 | 草稿 | 1 | 航材维护洗炉产品定义 | wash_def.target_product、wash_def.items | 是 |
| 航材 (hangcairz) | planning | `hangcairz/planning/downstream-plan` | 数据蓝图 | 草稿 | 1 | 航材炉次审核后的订单计划与工序委外 | downstream.heat_plans | 是 |
| 航材 (hangcairz) | planning | `hangcairz/planning/furnace-batch-plan` | 数据蓝图 | 草稿 | 1 | 航材下推生成熔炼炉批次计划 | batch_plan.furnace_plans、batch_plan.assignments | 是 |
| 航材 (hangcairz) | planning | `hangcairz/planning/furnace-heat-plan` | 数据蓝图 | 草稿 | 1 | 航材下推生成炉次计划并审核下发 | heat_plan.batch_plans | 是 |
| 航材 (hangcairz) | planning | `hangcairz/planning/furnace-plan` | 数据蓝图 | 草稿 | 1 | 航材合单或生成熔炼炉计划 | furnace_plan.sub_orders、furnace_plan.allocations | 是 |
| 航材 (hangcairz) | planning | `hangcairz/planning/production-sub-order` | 数据蓝图 | 草稿 | 1 | 航材造生产订单与生产订单分单 | sub_order.product、sub_order.quantity、sub_order.start_time、sub_order.end_time | 是 |
| 航材 (hangcairz) | scenarios | `hangcairz/scenarios/full-chain` | 组合场景 | 草稿 | 1 | 航材完整造数链路（主数据→炉计划→炉批次→炉次→下游） | product.name、product.material_grade、procedure.items、device.items、route.name、route.procedures、resource.procedures、crucible.name、crucible.name_no、crucible.life、crucible.procedures、crucible.material_grades、crucible.devices、alloy_rule.rules、wash_def.items、sub_order.no、sub_order.quantity、sub_order.start_time、sub_order.end_time、furnace_plan.allocations、batch_plan.quantity、batch_plan.start_date | 是 |
| 航材 (hangcairz) | scenarios | `hangcairz/scenarios/furnace-plan-ready` | 组合场景 | 草稿 | 1 | 航材熔炼炉计划全链路造数（主数据→分单→炉计划） | product.name、product.material_grade、procedure.items、device.items、route.name、route.procedures、resource.procedures、sub_order.no、sub_order.quantity、sub_order.start_time、sub_order.end_time、furnace_plan.sub_orders、furnace_plan.allocations | 是 |
| 标准 (standard) | master-data | `standard/master-data/process-bom` | 数据蓝图 | 已发布 | 1 | 维护工艺 BOM | process_bom.route、process_bom.items | 是 |
| 标准 (standard) | master-data | `standard/master-data/process-route` | 数据蓝图 | 已发布 | 1 | 造工艺路线与工序 | route.name、route.product、route.procedures | 是 |
| 标准 (standard) | master-data | `standard/master-data/product` | 数据蓝图 | 已发布 | 1 | 造产品 | product.name | 否 |
| 标准 (standard) | master-data | `standard/master-data/product-bom` | 数据蓝图 | 已发布 | 1 | 维护产品 BOM | product_bom.product、product_bom.items | 是 |
| 标准 (standard) | scenarios | `standard/scenarios/routable-product` | 组合场景 | 已发布 | 1 | 造可排产产品（产品→路线→工序→BOM） | product.name、route.name、route.procedures | 是 |
