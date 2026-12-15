# qa_skill_common

本目录是 `web-blackbox-testing` 与 `ones-create-linked-defect` 的**唯一公共实现源**（开发侧维护，不单独分发）。集中维护 MES 测试所需的登录、导航、页面侦察、错误监听、数据基线与造数逻辑。

> 各技能要求**可独立安装**，因此本包会被内置到每个技能内（`<技能>/scripts/qa_skill_common/`），由仓库根的 `vendor-common.sh` 生成、`--check` 防漂移。
> 修改公共实现时只改本目录，然后运行 `./vendor-common.sh` 重新生成；**不要直接改各技能内的副本**。

## 目录职责

| 路径 | 内容 |
| --- | --- |
| `paths.py` | **统一产物路径解析**：缺陷清单/报告/用例/知识库都相对「产物根 workspace」，保证 web 产出、ones 找得到 |
| `bbt_helpers.py` | 浏览器连接、错误监听、条件等待、表格读取、截图、数据基线、页面结构侦察与防超时 helper |
| `api_wait.py` | 接口观测等待：用「等业务接口返回」替代固定 sleep / 立即读 DOM |
| `qa_action.py` | **判定入口**：`verdict()` 四源判定（新接口 + toast + 内联错误 + 数据变化）、`control()` 控件能力**行为判定**（多选/只读/日期，禁止靠 DOM class 猜）、`emit_verdict()` 限长输出 —— 下结论统一走这里 |
| `bbt_osd_common.py` | MES 登录、导航、表单/表格辅助与幂等造数函数 |
| `bbt_osd_setup.py` | 产品、工艺路线、工序与 BOM 的一次性造数入口 |
| `phase_runner.py` | 分阶段执行、弹窗 micro-case 批处理、用例检查点、数据台账、恢复执行与失败分级 |
| `env_check.py` | 公共环境自检核心：依赖/浏览器/站点/环境变量/目录，每条 FAIL 都给修复命令 |
| `preflight.py` | 通用预检（URL、活动页签、控件类型、按钮状态） |
| `session_helpers.py` | 普通会话与持久 MES 会话（CDP 9222）管理；CDP 健康检查、受管 PID 回收、自动重启与检查点恢复配合 |
| `recon_generic/` | 页面、弹窗、下拉与主子表的四个参数化侦察命令 |
| `import_helpers.py` | 导入边界框架：混合文件、部分成功、失败文件下载与解析 |
| `datagrip_datasources.py` | DataGrip 数据源自动发现与只读查询（复用本机已配置连接，免再要连接串） |
| `field_contracts.py` | 页面字段到接口参数的契约注册表 |
| `data_factory.py` | 测试批次、唯一编号、数据配方前置校验、清理动作与不可逆标记 |
| `data_cleanup.py` | 数据基线对比、结构化清理报告与「已恢复 / 保留 / 未恢复」留痕 |
| `data_blueprint/` | **测试数据蓝图引擎**：schema、模板、目录、规划器、环境适配器、幂等执行、验证和清理；与仓库 `data-blueprints/` 配合 |
| `output.py` | **输出限长契约**：`emit()` 截断观察字段并给 counts/full_path；判定字段（toast/内联错误/HTTP/data_diff）永不截断 |
| `fingerprint.py` | 元素指纹：组件探针 / 结构快照对比 / 相似度自愈定位 |
| `page_registry.py` | **站点/页面注册表**：跨会话复用直达 URL / 等待接口 / 选择器 / 坑；两级可信度 + 一致性校验 |
| `case_cli.py` | **单用例/批次闭环 CLI**（`scripts/qa_case.py`）：`exec` / `run` / `status` / `report` / `pages` / `init` / `audit` / `gaps` / `oracle` / `decision` / `metrics` / `replay` / `triage`；是 phase_runner 的门面，**不碰状态文件**（由 `tests/test_case_cli_boundary.py` 静态断言） |
| `run_package.py` | **标准运行包**：manifest / contract / coverage / evidence index / defects 的初始化、读取、证据索引、需求版本绑定与综合审计；证据按 E0–E4 分级，缺陷准入只认 E3/E4 运行证据；兼容 legacy 目录 |
| `triage.py` | **批量失败分流**：失败 ≥3 条时按 A/B1/B2/C/D/U 定性（A 需 E3/E4 + S 复核，B1/B2 需依据，C 需重跑记录），落 `triage.json` 并渲染 Markdown 表 |
| `gaps.py` | **测试就绪度缺口**：区分未执行、未覆盖、环境/数据阻塞、待确认、失败、缺证据、证据过期/未绑定和明确豁免；输出 `ready` 与可执行下一步 |
| `oracle.py` | **结论判定树**：区分 implementation_defect / requirement_risk / environment_blocked / test_artifact / pass，并校验缺陷准入门槛 |
| `coverage.py` | 需求条款→风险→用例→不变量覆盖审计：检查孤儿用例、空决策、P0/P1 未执行和缺失映射 |
| `requirement_refs.py` | **需求引用展示层**：内部保留 `R-xx`，报告/ONES 优先用 `contract.requirements[].quote` 渲染需求正文并附 `R-xx` 追溯；查不到正文才回退原 ID |
| `invariants.py` | 可执行业务不变量：数量守恒、状态转移、身份唯一、时间顺序、数据血缘等 |
| `metrics.py` | 运行包指标聚合：qa_case/qa_action 采纳率、覆盖率、无效缺陷率、复现率、耗时 |
| `report_gen.py` | 报告/缺陷清单骨架生成：`gen_report(..., conclusions=, coverage=, evidence_index=, defects=, requirements=)` / `gen_bug(..., requirements=)` 接结构化结论并单次渲染；用例表/缺陷清单自动填需求正文，禁止手写正文 |
| `bug_report_schema.py` | **缺陷清单 schema**：web 产出与 ones 解析的唯一契约（标题/字段/证据行；含需求引用、关联用例、分类/置信度/复现方式/证据ID/ONES单号） |

## 环境配置（站点/账号不再写死）

`bbt_osd_common` 不再把目标环境写死为具体站点，全部改为环境变量配置（留空即未配置，调用时会报明确提示）：

| 环境变量 | 含义 | 示例 |
| --- | --- | --- |
| `MES_URL` | 被测 MES 站点根地址 | `http://<你的测试站点>` |
| `MES_ACCOUNT` | Keycloak 登录账号 | `admin` |
| `MES_PASSWORD` | Keycloak 登录密码 | 依环境而定 |

说明：
- `login_ousida(page, base_url=...)` 可传参指定站点；`recon-generic/*.py` 会自动按 `--url` 所在站点登录，未配置 `MES_URL` 也能用。
- `login_for_page(page, target_url)`：优先 `MES_URL`，否则取目标页面根地址登录。
- 兼容入口 `login_ousida` 名称保留，行为已环境无关化。

## 兼容约定

各技能原有的 `scripts/bbt_helpers.py`、`scripts/bbt_osd_common.py`、`scripts/bbt_osd_setup.py` 和 `scripts/recon-generic/*.py` 均保留为**兼容入口**。既有命令和导入语句无需修改，例如：

```bash
python web-blackbox-testing/scripts/recon-generic/recon_page.py --url <页面URL>
python ones-create-linked-defect/scripts/bbt_osd_setup.py
```

新功能和修复应只提交到本目录；除非需要增加或调整兼容入口，不应在两个技能目录中重复修改实现代码。

## 安装

共享包必须与两个技能目录保持同一父目录。建议直接复制整个仓库，或在按目录安装时一并复制 `qa_skill_common/`：

```bash
cp -R qa_skill_common ~/.codex/skills/
cp -R web-blackbox-testing ~/.codex/skills/
cp -R ones-create-linked-defect ~/.codex/skills/
```
