# 标准造数逻辑（standard）

本目录是所有环境通用的造数逻辑，界面和目录中显示为“标准”。标准蓝图只依赖通用业务能力和适配器接口，不写死某个站点或客户逻辑。

目录结构与业务域：

| 业务域 | 说明 |
| --- | --- |
| `standard/master-data/` | 产品、工艺路线/工序、产品 BOM、工艺 BOM |
| `standard/scenarios/` | 标准组合场景，如可排产产品 |
| `planning/` | 生产订单、分单、月度计划等后续扩展 |
| `execution/` | 报工等执行数据后续扩展 |
| `quality/` | 质量数据后续扩展 |
| `warehouse/` | 仓储数据后续扩展 |

新增蓝图必须保持 `id` 以 `standard/` 开头，并在顶层填写 `logic: standard` 与 `logic_label: 标准`。标准蓝图不能引用环境专属蓝图。
