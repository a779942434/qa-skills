# 计划域（planning）

本目录预留给生产订单、分单、月度工序计划、资源预排前置状态等计划链路的数据蓝图。

当前尚无已发布蓝图。新增时遵守：

- 目录对应蓝图 ID，如 `planning/production-plan/blueprint.yaml`；
- 明确计划的状态机、目标状态、不可逆步骤和前置主数据；
- 优先通过 `requires` / 步骤依赖复用 `master-data` 结果，不重复造产品、路线或 BOM；
- 状态推进步骤使用 `operation: transition` 或适配器审批能力；
- 提供 `examples`，并通过模拟适配器验证 `plan → apply → verify → cleanup`。
