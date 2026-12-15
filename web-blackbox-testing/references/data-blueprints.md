# 测试数据蓝图（qa_data）

用于按蓝图准备产品、工艺路线/工序、产品 BOM、工艺 BOM 及后续计划等数据。核心实现在 `scripts/qa_skill_common/data_blueprint/`，仓库蓝图目录见 [../data-blueprints/README.md](../data-blueprints/README.md)。

## 先确认造数逻辑（强制）

蓝图按**造数逻辑**分层：

- `standard`：显示为“标准”，通用造数逻辑，所有环境都可以选；
- `dafu`、`aolian` 等：环境专属造数逻辑，不能在其他环境直接复用；
- 后续可出现其他环境目录，以 `qa_data logics` 输出为准。

**在调用 `python scripts/qa_data.py plan` 前，如果用户没有明确说用哪套造数逻辑，必须向用户确认：**

> 这次使用哪套造数逻辑：标准（standard），还是环境专属的 dafu / aolian / 其他？

不得默认为标准，也不得根据当前站点擅自选择环境专属逻辑。查询本机 profile 可选的逻辑：

```bash
python scripts/qa_data.py logics
python scripts/qa_data.py logics --env <profile>
python scripts/qa_data.py logics --env <profile> --json
```

`plan` 对于短 ID 必须同时提供 `--logic`；完整蓝图 ID 也必须带正确的逻辑前缀，如 `standard/master-data/product`。逻辑未启用、逻辑不匹配或专属蓝图不存在时会阻塞，不会静默回退到标准。

## 先查有哪些蓝图

```bash
python scripts/qa_data.py list --json
python scripts/qa_data.py list --logic standard
python scripts/qa_data.py list --domain master-data
```

目录结构：

```text
data-blueprints/<logic>/
  logic.yaml
  README.md
  master-data/      产品、工艺路线/工序、产品 BOM、工艺 BOM
  scenarios/        组合场景，如 routable-product
  planning/         计划、分单、月度计划
  execution/        报工等执行数据
  quality/          质量数据
  warehouse/        仓储数据
```

`data-blueprints/README.md` 说明目录职责，`CATALOG.md` 是自动生成的索引，`python scripts/qa_data.py list --json` 供 AI/程序读取。环境专属逻辑下的 README 必须说明其专属规则；标准蓝图不能引用环境专属蓝图。

## 环境 profile 与适配器

环境地址、账号、凭据和适配器配置放本机 workspace，不提交仓库：

```text
<QA_WORKSPACE>/data-profiles/<profile>/profile.yaml
```

profile 声明可用的造数逻辑：

```yaml
id: dafu-test
logic: dafu
supported_logics: [standard, dafu]
adapter: qa_skill_common.data_blueprint.adapters.memory:MemoryAdapter
environment:
  name: dafu测试
config:
  state_file: data-plans/memory-store.json
```

- `standard` 始终可作为通用逻辑使用。
- 选择 `dafu`/`aolian` 等专属逻辑时，profile 的 `logic` 或 `supported_logics` 必须包含它。
- 未声明 `supported_logics` 且没有 `logic` 时，只允许 standard。
- 真实适配器入口支持 `module:Class` 或 `adapter.py:Class`，构造参数统一为 `config=<profile.config>, workspace=<QA_WORKSPACE>`。实现 `EnvironmentAdapter`：`capabilities / find / compare / create / update / transition / verify / cleanup`。
- 适配器优先查询复用 → API → 批量导入 → UI 自动化；缺少能力时在 Plan 阶段阻塞并说明原因，不能绕过业务规则写库。

内置 memory 适配器可用于离线演练：

```yaml
id: local-memory
logic: dafu
supported_logics: [standard, dafu, aolian]
adapter: qa_skill_common.data_blueprint.adapters.memory:MemoryAdapter
config:
  state_file: data-plans/memory-store.json
  seed:
    products:
      - {id: MAT-1, name: 测试组件A, code: TEST-MAT-001, enabled: true, kind: material}
    procedures:
      - {id: PROC-1, name: CNC1, code: CNC1, type: 自制, enabled: true}
```

## 典型流程：造可排产产品

```bash
python scripts/qa_data.py plan scenarios/routable-product \
  --logic standard \
  --env local-memory \
  --param product.name="无糖可乐" \
  --param route.name="无糖可乐-工艺路线" \
  --param 'route.procedures=[{"use_existing":"CNC1"},{"create":{"name":"标准工序2","type":"外协"}}]' \
  --param 'product_bom.items=[{"component_ref":"TEST-MAT-001","quantity":2}]' \
  --param 'process_bom.items=[{"component_ref":"TEST-MAT-001","quantity":2,"procedure_ref":"标准工序2"}]'

python scripts/qa_data.py show <plan-id>
# 人工复核产品名、路线名、工序来源、BOM 明细和复用/新建决策后：
python scripts/qa_data.py apply <plan-id> --confirm
python scripts/qa_data.py verify <plan-id>
python scripts/qa_data.py status <plan-id>
python scripts/qa_data.py cleanup <plan-id> --dry-run
python scripts/qa_data.py cleanup <plan-id> --confirm
```

- `product.code=auto` 时按作用域和名称稳定生成，跨计划同名同作用域可复用；显式传不同编码时按 `on_conflict` 处理（默认阻断）。
- 工艺路线、工序、BOM 步骤带 `review_required`，必须复核后 `apply --confirm`。
- `apply` 失败后可在同一计划重试，已确认过的计划继续使用已记录的确认；Ledger 会复用已创建对象。
- 清理默认只预览；`--confirm` 只清理本轮 `created_owned`，复用数据不删。

## 用户自定义造数逻辑与链路留存

用户描述的临时造数链路不应只留在聊天里。流程：

1. 将用户描述整理为自定义蓝图 YAML，顶层写明 `logic`（例如 `dafu`）、`logic_label`、`domain`、`id`（必须以 `<logic>/` 开头）、`steps`、`outputs`；
2. 用 `--file` 执行并保留链路：

```bash
python scripts/qa_data.py plan --file <custom-blueprint.yaml> --env <profile>
python scripts/qa_data.py show <plan-id>
python scripts/qa_data.py apply <plan-id> --confirm
python scripts/qa_data.py capture <plan-id>
```

自定义文件在用户显式授权下可以 draft 状态执行。**`apply` 成功后不会自动保存蓝图和执行链**，而是返回 `capture_pending` 并提示询问用户：

> 是否保留这套蓝图和执行链？是否需要对名称、参数、步骤或备注做修改？

- 用户不保留：不执行 `capture`，本轮执行记录仍保留在 `plan.json/ledger.json`。
- 用户确认直接保留：`python scripts/qa_data.py capture <plan-id> --confirm` 才写入 `captured-blueprint.yaml` 与 `captured-chain.json`。
- 用户要修改：编辑蓝图 YAML 后执行 `python scripts/qa_data.py capture <plan-id> --blueprint-file <edited.yaml> --confirm`，执行链仍保留原记录。

```bash
# 只预览，不写入
python scripts/qa_data.py capture <plan-id>

# 用户确认保留后写入
python scripts/qa_data.py capture <plan-id> --confirm

# 修改后保留并导出到仓库草稿路径
python scripts/qa_data.py capture <plan-id> \
  --blueprint-file <edited.yaml> --confirm \
  --output data-blueprints/dafu/master-data/<场景>/blueprint.yaml
```

确认后保存：

```text
<QA_WORKSPACE>/data-plans/<plan-id>/captured-blueprint.yaml
<QA_WORKSPACE>/data-plans/<plan-id>/captured-chain.json
```

捕获内容包含：用户所用造数逻辑和显示名、环境 profile 名称/路径、输入、步骤 chain、执行动作、真实对象 ID 和验证结果；修改后的蓝图状态固定为 `draft`。导出后补齐该逻辑/领域的 `README.md`，执行 `python scripts/qa_data.py catalog --write/--check` 并人工审核后才可将 `status` 改为 `published`。环境专属逻辑不得被其他环境引用。

## 运行包接入

```bash
python scripts/qa_case.py init --run-dir <run-dir> --feature <功能> \
  --data-plan <plan-id>
```

运行包 `manifest.json` 记录 `data_plan_ids`；`qa_case.py audit --strict` 检查关联数据计划是否 `ready`。数据计划文件位于 `<QA_WORKSPACE>/data-plans/<plan-id>/`。

## 新增蓝图

- 目录路径即 ID：`data-blueprints/<logic>/<domain>/<blueprint>/blueprint.yaml`；
- 必备字段：`id`、`title`、`logic`、`logic_label`、`domain`、`kind`、`version`、`status`、`description`、`owner`、`when_to_use`、`when_not_to_use`、`inputs`、`steps`、`outputs`、`examples`；
- 步骤只用 `capability` 调环境能力或 `use` 组合其它蓝图；复用写 `use_existing`，新建写 `create`；
- 生命周期：`draft → reviewed → published → deprecated`，只有 `published` 默认允许正式执行；修改后升版本并重新审核；
- 标准蓝图可引用 `standard`；环境专属蓝图可引用 `standard` 或同逻辑蓝图，不能引用其他环境逻辑。
