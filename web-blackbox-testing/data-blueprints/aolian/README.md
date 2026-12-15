# aolian 环境解析造数逻辑（aolian）

本目录存放 **aolian 环境专属**的造数蓝图。它们只适用于 aolian 环境，不能在其他环境直接复用。

使用前必须由用户明确选择 `aolian` 逻辑，且当前环境 profile 必须启用 `aolian`；未启用的 profile 不得执行这些蓝图。

当前尚无已发布的环境专属蓝图。新增时：

1. 在本目录下按业务域建立 `aolian/<domain>/<blueprint>/blueprint.yaml`；
2. 顶层填写 `logic: aolian`、`logic_label: aolian`，`id` 必须以 `aolian/` 开头；
3. 可复用 `standard/` 下的通用蓝图，但不得引用 `dafu/` 或其他专属逻辑；
4. 在 `aolian/<domain>/README.md` 中写清该域的特殊数据规则；
5. 完成模拟适配器测试与人工审核后再改为 `published`。
