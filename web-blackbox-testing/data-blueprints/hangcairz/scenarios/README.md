# 航材 scenarios

- `furnace-plan-ready`：从 0 到「熔炼炉计划」的最短链路，不包含坩埚/合金规则/洗炉定义，适合合单/生成炉计划测试。
- `full-chain`：单分单完整链路，覆盖主数据 → 熔炼专用定义 → 分单/炉计划 → 炉批次 → 炉次 → 审核 → 可选订单/委外下游计划。

合单多个已有分单时使用 `hangcairz/planning/furnace-plan` 的 `mode: merge`；完整场景默认用单分单生成炉计划路径，便于一次跑通。
