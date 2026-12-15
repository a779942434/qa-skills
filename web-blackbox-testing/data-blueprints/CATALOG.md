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
| 标准 (standard) | master-data | `standard/master-data/process-bom` | 数据蓝图 | 已发布 | 1 | 维护工艺 BOM | process_bom.route、process_bom.items | 是 |
| 标准 (standard) | master-data | `standard/master-data/process-route` | 数据蓝图 | 已发布 | 1 | 造工艺路线与工序 | route.name、route.product、route.procedures | 是 |
| 标准 (standard) | master-data | `standard/master-data/product` | 数据蓝图 | 已发布 | 1 | 造产品 | product.name | 否 |
| 标准 (standard) | master-data | `standard/master-data/product-bom` | 数据蓝图 | 已发布 | 1 | 维护产品 BOM | product_bom.product、product_bom.items | 是 |
| 标准 (standard) | scenarios | `standard/scenarios/routable-product` | 组合场景 | 已发布 | 1 | 造可排产产品（产品→路线→工序→BOM） | product.name、route.name、route.procedures | 是 |
