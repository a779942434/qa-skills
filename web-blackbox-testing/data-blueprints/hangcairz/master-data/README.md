# 航材 master-data

该域固化航材计划排产依赖的主数据：

- `product`：产品与材料牌号（`extension.materialGrade`）
- `procedure`：标准工序与是否熔炼工序
- `device`：设备台账
- `process-route`：主工艺路线及工序明细、自制/外协、可生产设备
- `product-device-procedure-constraint`：产品设备工序约束与标准节拍
- `crucible-ledger`：坩埚台账主表和三个子页签（工序/材料牌号/设备）
- `alloy-contamination-rule`：合金污染规则及审核
- `wash-product-definition`：目标产品与洗炉料优先级

主数据准备顺序：基础组织/单位/系列/编码规则 → 产品、工序、设备 → 工艺路线 → 产品设备工序约束 → 坩埚/合金规则/洗炉定义。目标熔炼炉、批次拆分和洗炉判定分别依赖上述配置，缺少任一前置都会在下游表现为“无候选/不生成/被拦截”。
