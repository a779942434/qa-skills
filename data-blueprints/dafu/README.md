# dafu 环境解析造数逻辑（dafu）

本目录存放 **dafu 环境专属**的造数蓝图。它们与环境的数据规则、基础数据或页面/接口差异相关，不能在其他环境直接复用。

使用前必须由用户明确选择 `dafu` 逻辑，且当前环境 profile 必须在 `supported_logics` 或 `logic` 中启用 `dafu`；未启用或用户选择其他环境逻辑时不得执行。

当前尚无已发布的环境专属蓝图。新增时：

1. 在本目录下按业务域建立 `dafu/<domain>/<blueprint>/blueprint.yaml`；
2. 顶层填写 `logic: dafu`、`logic_label: dafu`，`id` 必须以 `dafu/` 开头；
3. 可复用 `standard/` 下的通用蓝图，但不得引用 `aolian/` 或其他专属逻辑；
4. 在 `dafu/<domain>/README.md` 中写清该域的特殊数据规则；
5. 完成模拟适配器测试与人工审核后再改为 `published`。
