# 测试数据蓝图目录

> 本文件由 `python scripts/qa_data.py catalog --write` 自动生成，请勿手工修改；新增/修改蓝图后重新生成并提交。

| 造数逻辑 | 业务域 | 蓝图 ID | 类型 | 状态 | 版本 | 能造什么 | 必需输入 | 需审核 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 标准 (standard) | master-data | `standard/master-data/process-bom` | 数据蓝图 | 已发布 | 1 | 维护工艺 BOM | process_bom.route、process_bom.items | 是 |
| 标准 (standard) | master-data | `standard/master-data/process-route` | 数据蓝图 | 已发布 | 1 | 造工艺路线与工序 | route.name、route.product、route.procedures | 是 |
| 标准 (standard) | master-data | `standard/master-data/product` | 数据蓝图 | 已发布 | 1 | 造产品 | product.name | 否 |
| 标准 (standard) | master-data | `standard/master-data/product-bom` | 数据蓝图 | 已发布 | 1 | 维护产品 BOM | product_bom.product、product_bom.items | 是 |
| 标准 (standard) | scenarios | `standard/scenarios/routable-product` | 组合场景 | 已发布 | 1 | 造可排产产品（产品→路线→工序→BOM） | product.name、route.name、route.procedures | 是 |
