# 主数据域（master-data）

本目录放可独立准备、可被其他领域复用的主数据蓝图。流程类、单据类数据不要放在这里，应放到 `planning/` 或对应业务域。

| 目录 | 蓝图 ID | 能造什么 | 关键输入 | 复核 |
| --- | --- | --- | --- | --- |
| `product/` | `standard/master-data/product` | 按名称创建或复用产品 | 产品名称、可选产品编码、产品系列、启用状态 | 否 |
| `process-route/` | `standard/master-data/process-route` | 为已有产品维护工艺路线；工序可引用已有工序或新建 | 路线名称、产品、工序列表、是否需要批准 | 是 |
| `product-bom/` | `standard/master-data/product-bom` | 维护产品 BOM 及子件数量 | 产品、BOM 明细 | 是 |
| `process-bom/` | `standard/master-data/process-bom` | 维护工艺 BOM 及子件/工序关系 | 工艺路线、BOM 明细 | 是 |

公共租户、地点、班次等通常由适配器以 `reuse_only` 复用，不应在每个场景里重复创建。新增主数据蓝图前，先确认它确实能独立存在；需要串联多个主数据时，优先放到 `standard/scenarios/` 组合。
