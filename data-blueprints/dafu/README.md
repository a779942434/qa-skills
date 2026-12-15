# dafu 环境专属造数逻辑（dafu）

本目录固化大富环境常用的造数链路。它们依赖大富的数据规则、关联关系和接口差异，**不能在其他环境直接复用**。使用前必须由用户明确选择 `dafu` 逻辑，且本机 profile 启用 `dafu`。

已固化能力：

| 蓝图 | 作用 |
| --- | --- |
| `dafu/master-data/product` | 按名称造/复用产品，解析产品系列与单位 |
| `dafu/master-data/procedure` | 造/复用标准工序 |
| `dafu/master-data/process-route` | 造工艺路线与工序明细、地点、自制/外协、工序组标识、审核 |
| `dafu/master-data/product-bom` | 产品 BOM |
| `dafu/master-data/process-bom` | 工艺 BOM（按路线工序） |
| `dafu/master-data/resource-config` | 标准节拍、周期合格率、设备池、站点/可用工序、产品设备工序约束 |
| `dafu/planning/monthly-plan` | 复制种子分单或直接建分单，拆分工序计划并设置数量/时间窗 |
| `dafu/planning/monthly-plan-adjust` | 调整已有未预排分单与月度计划时间/数量 |
| `dafu/planning/resource-pre-schedule-run` | 提交异步资源预排、轮询并回读排产/失败明细 |
| `dafu/scenarios/resource-pre-schedule-ready` | 上述链路的组合场景（可选执行资源预排） |

## 本机 profile

环境地址、Cookie/storage_state 和默认主数据只放本机，不提交仓库：

```yaml
# <QA_WORKSPACE>/data-profiles/dafu-test/profile.yaml
id: dafu-test
logic: dafu
supported_logics: [standard, dafu]
adapter: qa_skill_common.data_blueprint.adapters.dafu:DafuAdapter
environment:
  name: dafu测试
config:
  base_url: "http://<dafu-host>"
  api_prefix: "/linkim-pc/admin-console"
  storage_state: "runs/<最近一次已登录的运行目录>/state.json"
  defaults:
    product_series: "TEST-1130021|1产品系列1"
    unit: "个、台、块"
    device_type: "TEST-1130021|1设备分类1"
    location: "TEST-1130021|1地点车间1"
    procedure_code_prefix: "TEST-GX-"   # 仅供标准工序自动编码；按环境合法编码规则配置
    procedure_code_digits: 7
    device_code_prefix: "TEST-SB-"   # 创建缺失设备时生成合法设备唯一编码
    device_code_digits: 7
```

`storage_state` 可使用相对 QA_WORKSPACE 的路径或绝对路径。Cookie 过期时更新该文件即可；适配器不会把凭据写入蓝图或台账。适配器写入的数据默认在清理阶段保留，不自动删除主数据或排产记录。

## 常用全链路

先列出并确认：`python scripts/qa_data.py logics --env dafu-test`。

```bash
python scripts/qa_data.py plan dafu/scenarios/resource-pre-schedule-ready \
  --logic dafu --env dafu-test \
  --param product.name="大富排产测试产品" \
  --param product.series="TEST-1130021|1产品系列1" \
  --param product.unit="个、台、块" \
  --param route.name="大富排产测试路线" \
  --param 'route.procedures=[{"use_existing":"CNC1","produce_type":"自制","same_device":true},{"create":{"name":"DAFU-标准工序2"},"produce_type":"外协","same_device":true}]' \
  --param 'resource.procedures=[{"procedure":"CNC1","standard_beat_seconds":360,"devices":[{"code":"TEST-SB-8880901","device_sort":1}]},{"procedure":"DAFU-标准工序2","standard_beat_seconds":300,"devices":[{"code":"TEST-SB-8880901","device_sort":1},{"code":"TEST-SB-8880902","device_sort":2}]}]' \
  --param resource.default_device_type="TEST-1130021|1设备分类1" \
  --param resource.default_location="TEST-1130021|1地点车间1" \
  --param monthly_plan.sub_order_no="QA-DAFU-0001" \
  --param monthly_plan.quantity=1000 \
  --param monthly_plan.start_time="2027-01-01 08:00:00" \
  --param monthly_plan.end_time="2027-01-25 17:00:00" \
  --param monthly_plan.location="TEST-1130021|1地点车间1" \
  --param monthly_plan.apply_defaults=true \
  --param monthly_plan.window_start="2027-01-01 08:00:00"
```

人工复核 `review.md`（产品、路线/工序、设备、产品设备工序约束、月度计划窗口）后再：

```bash
python scripts/qa_data.py apply <plan-id> --confirm
python scripts/qa_data.py verify <plan-id>
```

需要同时验证异步资源预排时，增加 `--param execute.pre_schedule=true`；大分单轮询等待可传 `execute.timeout_seconds`。

## 大富专属规则

1. **设备来源**：资源预排设备候选只来自「产品设备工序约束关系」。`resource.procedures[].devices` 每道工序 1~2 台设备，`device_sort=1/2` 表优先级；多个工序填同一设备编码即保留“多工序共用一台设备”场景。`resource.disable_extra_constraints=true` 时会停用同产品同工序的额外旧约束，避免被其他设备兜底。
2. **同设备标识 vs 同顺序标识**：`same_device: true` 写入路线明细 `extension.extension01="Y"`（同设备标识）；`same_sort_num` 写入 `sameSortNum`（同顺序标识）。两者不可混用。
3. **生产类型**：`produce_type` 支持 `0/自制`、`1/外协`。外协工序仍在路线中；当前大富新建分单拆分时外协路线明细不生成月度工序计划，若历史月度计划中存在外协工序，资源预排也会忽略它、不生成日计划。
4. **标准节拍**：`resource.standard_beat_mode=device_type`（默认）时使用通用设备 `deviceId=-1` 加设备分类维护，与大富批量查询规则一致。生产型场景常用 300 秒/件以上；纯功能快速造数可显式设 1 秒/件。
5. **周期与合格率**：`pass_rate: 1.0` 表示 100%，`lead_time_hours` 为提前期小时数；默认按工序补齐。
6. **夹具/模具/检具**：当前校验已调整为未维护也不阻断资源预排，本链路默认不造；确有专测需要时再单独维护对应关系。
7. **月度计划来源**：月度工序计划由生产订单分单的「拆分工序计划」生成，不是订单计划排产明细表。`monthly-plan` 支持复制种子分单（大富常用）或按产品/路线/地点直接创建；`apply_defaults=true` 时按 `stagger_days` 错峰、`duration_days` 设窗口。已预排的计划需先撤销日计划才能改时间。
8. **异步资源预排**：`resource-pre-schedule-run` 使用 `async/submit` 提交、轮询 `async/detail` 至 `finished=true`，再回读 `/plan/plan-detail/page` 和剩余排产失败明细。业务失败不一定会让任务 `status=4`，默认 `require_success=false`，由失败明细体现。

## 常见失败场景怎么造

- **无可用设备**：将指定工序的 `devices` 置空并保持 `disable_extra_constraints=true`；同时保留 `default_device_type` 或该工序 `device_type`、打开标准节拍，确保只命中“无可用设备”而不是先报“未维护标准节拍”。
- **未维护标准节拍**：对该工序设 `standard_beat_seconds: 0`，或整体 `include_standard_beats=false`。
- **设备可排时间不足 / 时间窗不足**：提高 `standard_beat_seconds`（如 300~360）与数量，同时把 `duration_days` 缩小或缩短分单时间范围。
- **子件物料不齐套**：维护 `product_bom` / `process_bom`，但不补对应库存；同时保证设备和节拍正常，避免被其他前置原因掩盖。
- **外协工序过滤回归**：在路线中设置 `produce_type: 外协`；新建分单拆分时该外协明细通常不生成月度计划，若用历史含外协月度计划的数据，则验证其不参与资源预排、不生成日计划。

## 目录约定

- `master-data/`：产品、工序、路线、BOM、资源关联；
- `planning/`：分单/月度计划、调整、异步资源预排；
- `scenarios/`：完整组合链路；
- `execution/`、`quality/`、`warehouse/`：为后续报工、质量、仓储蓝图预留分类。

本链路整理自 2026-12-09 大富资源预排异步测试的通用做法，重点保留了标准节拍、工序约束、设备共用、月度计划拆分和失败场景造数规律；未固化任何环境账号、地址或一次性测试 ID。
