# 工作流细节（按需读取）

本文件承接 SKILL.md 中的跨会话复用、快速分层和用例生成执行细节；只有需要决定执行模式或复用旧资产时再读。

## 跨会话复用（注册表 + 两级可信度）

- **复跑/回归**先 `pages --url <URL>`（不带 `--feature` 列全站，0 条=全站新）：命中 `verified` 才可直接 goto；**全新功能直接侦察、不查**。
- **两级可信度**：验证可达且落到目标页 → `verified:true`；仅观测到（如报错后的中间页）→ `verified:false`，只作线索，仍走 `goto_feature` 并按结果回写。
- **一致性校验**：命中 verified 并 goto 后校验「标题归一化一致」或「组件库判定一致且为已知库」；不一致自动标 `stale`、降级并回退重侦察。
- 反复测的页面侦察后 `--save-fingerprint <host>#<功能名>` 固化指纹，改版用 `--diff` 看差异。
- **用例复用**：同一功能在 `knowledge-base/test-cases/` 已有用例时默认**复用 + 差量更新**（先 diff 需求点 R-01…），不重新全量生成；回归/补测复用上一轮用例表。

## 快速分层

给了完整 PRD/需求文档/流程图，或用户说「按需求测 / 标准测试」，一律走**标准功能测**（涉导入导出/金额库存/权限/上线前回归则**深度专项测**），且**必须**调 `$generate-manufacturing-test-cases` 出用例表，不得自行手写。**快速核心流**仅在用户明确要求快速冒烟且未给完整需求时用。

| 模式 | 适用 | 执行范围 | 交付物 |
| --- | --- | --- | --- |
| 快速核心流 | 明确要求快速冒烟且无完整需求 | 1 条主链路 + 关键校验 + 明显缺陷 | 简版报告 + 缺陷清单 |
| 标准功能测 | 有需求文档 / 要求「按需求测」 | 核心流、异常、筛选、状态、导入导出基础 | 用例与结果 + 缺陷清单 + 总结 |
| 深度专项测 | 上线前 / 导入导出 / 金额库存 / 权限 / 兼容 | 边界值、组合筛选、数据一致性、回归专项 | 完整计划、用例、证据、报告 |

## 用例生成与执行

1. 把需求、补充规则、关联历史和所选领域包**完整**交给 `$generate-manufacturing-test-cases`，指定颗粒度，拿八列用例表 + `coverage.json` v2；先运行 `validate_cases.py coverage.json --markdown cases.md --strict`，不通过不得进入执行。
2. 需要主数据/计划等前置数据时，**先向用户确认造数逻辑：标准(standard) 或 dafu/aolian 等环境专属逻辑**；再按 `references/data-blueprints.md` 执行 `qa_data.py logics → list → plan --logic → show/复核 → apply --confirm → verify`。工艺路线、工序和 BOM 必须复核后再写入；用户自定义逻辑完成后先询问是否保留、是否要修改，确认后用 `qa_data.py capture --confirm` 保留链路与环境名。
3. 标准/深度包用 `qa_case.py init --with-runner --from-cases coverage.json --data-plan <plan-id>` 建 runner 和运行包；`ADV-xx` 对抗候选不计入需求覆盖，`R-xx`、分区和决策用于执行前核对，产品确认后才把候选转正。
4. 按 P0 → P1 → P2 执行（共用一次登录，统一走 `qa_case.py`）并挂错误监听；失败用例截图后转缺陷清单。
5. 结果写回用例表并归档 `<产物根>/knowledge-base/test-cases/`。

## 对抗性补充（可选）

需要并发、幂等、状态迁移、导入半成功、跨地点等探索性风险时，交给 `web-adversarial-testing`；结果单独输出，**不计入需求覆盖**。
