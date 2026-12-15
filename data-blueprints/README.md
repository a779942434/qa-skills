# 测试数据蓝图目录

这里是仓库中**数据准备能力的唯一目录源**。每份 `blueprint.yaml` 描述一个可复用的数据目标：输入、依赖、复核点、验证和输出。

目录按**造数逻辑**分类：

| 目录/逻辑 | 显示名 | 含义 |
| --- | --- | --- |
| `standard/` | 标准 | 与具体环境无关的通用造数逻辑，任何环境都可选择 |
| `dafu/` | dafu | dafu 环境专属造数逻辑，不能在其他环境复用 |
| `aolian/` | aolian | aolian 环境专属造数逻辑，不能在其他环境复用 |
| `hangcairz/` | 航材 | 航材测试环境专属造数逻辑（航材熔铸一期计划排产），不能在其他环境复用 |
| `_template/` | 模板 | 新增蓝图时复制 |

每个逻辑目录内的业务域再按以下结构分类：

```text
<logic>/
  logic.yaml                  # 逻辑 ID、显示名和说明
  README.md                   # 该造数逻辑的适用范围
  master-data/                # 产品、工艺路线/工序、产品 BOM、工艺 BOM
  scenarios/                  # 组合场景
  planning/                   # 计划、分单、月度计划
  execution/                  # 报工等执行数据
  quality/                    # 质量数据
  warehouse/                  # 仓储数据
```

## 使用前必须先确认造数逻辑

在生成计划前，先询问用户：

> 这次造数使用哪套逻辑：**标准（standard）**，还是当前环境专属逻辑 **dafu / aolian / hangcairz / 其他**？

不能在没有用户选择时默认标准，也不能把 dafu/aolian 的逻辑复用到其他环境。

> 以下命令在 `web-blackbox-testing` 技能目录执行；在仓库根目录执行时使用 `python web-blackbox-testing/scripts/qa_data.py`。

查看可用逻辑：

```bash
python scripts/qa_data.py logics
python scripts/qa_data.py logics --env <profile> --json
```

然后在 `plan` 中明确传入 `--logic`，或使用带逻辑前缀的完整蓝图 ID：

```bash
# 逻辑 + 业务能力
python scripts/qa_data.py plan master-data/product \
  --logic standard --env local-memory \
  --param product.name="无糖可乐"

# 或直接使用完整蓝图 ID
python scripts/qa_data.py plan scenarios/routable-product \
  --logic standard --env local-memory \
  --param product.name="无糖可乐" \
  --param route.name="无糖可乐-工艺路线" \
  --param 'route.procedures=[{"use_existing":"CNC1"},{"create":{"name":"标准工序2","type":"外协"}}]' \
  --param 'product_bom.items=[{"component_ref":"TEST-MAT-001","quantity":2}]' \
  --param 'process_bom.items=[{"component_ref":"TEST-MAT-001","quantity":2,"procedure_ref":"标准工序2"}]'
```

- 未传 `--logic` 且使用短 ID（如 `master-data/product`）时，`python scripts/qa_data.py` 会报错并提示可选逻辑，不会静默默认。
- 环境专属逻辑还需要环境 profile 通过 `logic` 或 `supported_logics` 显式启用；标准逻辑始终允许。
- 同一逻辑内可复用 `standard` 蓝图；环境专属逻辑之间不能互相引用。

## 用户自定义造数逻辑如何保留

如果用户描述了目录中尚不存在的特殊造数链路：

1. 将用户描述整理为用户自定义蓝图 YAML（带 `logic: <环境或 standard>`、`domain`、`steps`、`outputs`），放到临时或本机草案路径；
2. 执行：

```bash
python scripts/qa_data.py plan --file <custom-blueprint.yaml> --env <profile>
python scripts/qa_data.py show <plan-id>
python scripts/qa_data.py apply <plan-id> --confirm
python scripts/qa_data.py capture <plan-id>          # 仅预览
# 用户确认保留后：
python scripts/qa_data.py capture <plan-id> --confirm
```

`apply` 成功后**不会自动保存捕获文件**，会返回 `capture_pending` 提示。先询问用户是否保留、是否需要修改；用户不保留则不执行 `capture`，用户确认后再执行 `python scripts/qa_data.py capture <plan-id> --confirm`，修改后保留则传 `--blueprint-file <edited.yaml> --confirm`。确认后保存：

```text
<QA_WORKSPACE>/data-plans/<plan-id>/
  ledger.json                # 真实对象 ID、来源、所有权、验证结果
  captured-blueprint.yaml    # 可继续编辑的 draft 蓝图
  captured-chain.json        # 完整依赖蓝图 + 输入 + 执行链
```

`capture` 不带 `--confirm` 只预览、不写入；`--blueprint-file` 可提供用户修改版，执行链仍保留原始记录。`captured-blueprint.yaml` 和 `captured-chain.json` 会记录：

- 用户选择/声明的造数逻辑名（如 `dafu`、`aolian`、`standard`）；
- 环境 profile 名称与 profile 路径；
- 实际输入、每一步 capability、动作、对象 ID、名称和校验结果。

如需留入仓库，显式导出到目标目录后走审核发布：

```bash
python scripts/qa_data.py capture <plan-id> --confirm \
  --output data-blueprints/dafu/master-data/用户场景/blueprint.yaml
```

导出的文件保持 `status: draft`，不自动覆盖仓库或变为已发布；补上领域 README、示例并通过审核后再改 `published`。


## 已固化的环境专属逻辑

- `dafu/`：已固化大富资源预排常用全链路（产品 → 工艺路线/工序 → 产品/工艺 BOM → 设备、标准节拍与产品设备工序约束 → 分单/月度工序计划 → 可选异步资源预排）。入口蓝图：`dafu/scenarios/resource-pre-schedule-ready`，详见 [dafu/README.md](dafu/README.md)。
- `aolian/`：当前仅预留目录结构，尚无已发布蓝图。
- `hangcairz/`：已留档航材熔铸一期计划排产造数链路，覆盖产品/材料牌号、工序熔炼标识、设备、工艺路线、产品设备工序约束、坩埚台账、合金污染规则、洗炉产品定义、分单/合单/炉计划、炉批次、炉次及下游订单/委外计划。入口蓝图：`hangcairz/scenarios/full-chain`；最短链路：`hangcairz/scenarios/furnace-plan-ready`；当前蓝图仍为 `draft`，但已于 2026-12-15 在航材测试环境实跑验证通过；待绑定 `HangcairzAdapter` 后按引擎发布，详见 [hangcairz/README.md](hangcairz/README.md)。

## 新增蓝图规范

1. 目录路径即蓝图 ID：`data-blueprints/<logic>/<domain>/<blueprint>/blueprint.yaml`。
2. 顶层必须填写 `id`、`logic`、`logic_label`、`domain`、`kind`、`version`、`status`、`description`、`owner`、`when_to_use`、`when_not_to_use`。
3. 每个步骤只能是：
   - `capability`: 调用环境适配器，如 `product.ensure`；
   - `use`: 组合另一个蓝图，如 `use: standard/master-data/product`。
4. 工序、BOM 子件等可复用数据使用 `use_existing`；需要新建时使用 `create`，不要覆盖已有记录。
5. 生命周期：`draft → reviewed → published → deprecated`；只有 `published` 默认允许正式执行。
6. 发布前填写 `reviewed_by`、`reviewed_at`、`examples`，并执行：

```bash
python scripts/qa_data.py catalog --write
python scripts/qa_data.py catalog --check
```

人类可读目录见 [CATALOG.md](CATALOG.md)（自动生成）；`python scripts/qa_data.py list --json` 供 AI/程序读取。
