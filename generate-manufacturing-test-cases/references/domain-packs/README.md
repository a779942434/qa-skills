# 领域包索引

领域包是可选的业务追问插件，不改变 `coverage.json` 核心契约，也不能自动产生需求。按当前任务命中一个或多个包，把它们写入 `inputs.domain_packs`，再在 12 视角展开时叠加包内问题。

| 包 | 适用 | 文件 |
| --- | --- | --- |
| scheduling | 排产、资源预排、工序计划、设备/模具/夹具占用 | [scheduling.md](scheduling.md) |
| approval | 审批流、单据状态、撤回/驳回/重审 | [approval.md](approval.md) |
| import-export | 批量导入、模板校验、导出、部分成功 | [import-export.md](import-export.md) |
| reporting | 查询报表、统计汇总、筛选导出、看板 | [reporting.md](reporting.md) |
| template | 新增领域包时复制 | [_template.md](_template.md) |

无匹配包时直接使用核心 12 视角与 `scenarios.md` 的通用模式，不得为了“覆盖完整”强行加载无关包。
