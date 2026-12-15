# 缺陷清单格式契约（web 产出 ↔ ones 解析）

> **单一来源**：`qa_skill_common/bug_report_schema.py`。生成侧（web）与解析侧（ones）都调它，
> 任一边改格式都会被下面这条自检拦住。
>
> 自检（往返契约测试）：`python scripts/qa_skill_common/bug_report_schema.py`

## 一、文件与标题格式

- 文件名：`YYYY-MM-DD_功能名_缺陷清单.md`，放在 `<产物根>/bug-reports/`（见 environment.md）。
- 文档头：

  ```markdown
  # 缺陷清单：<功能名>

  - 测试时间：YYYY-MM-DD
  - 环境：<环境地址>
  ```

- 每条缺陷标题（二选一，推荐第一种）：

  ```markdown
  ### BUG-01：<缺陷标题>
  ## BUG-01【一般】<缺陷标题>
  ```

  > 编号规则：`BUG-` + 字母数字/连字符。**标题不得自带前导冒号**（解析会自动去除）。

## 二、字段清单（每条缺陷下）

| 字段 | 必填 | 说明 | 示例 |
| --- | --- | --- | --- |
| `严重程度` | **是** | 一般 / 严重 / 致命 / 提示 / 建议 / 保留 | `一般` |
| `环境` | 否 | 缺省取文档头「环境」 | `http://t-xxx.ob.shuyilink.com` |
| `前置条件` | 否 | 复现所需数据/状态 | `存在剩余>0的计划` |
| `操作步骤` | 否 | 编号步骤 | `1.勾选 2.点生成` |
| `预期结果` | 否 | 应有行为 | `生成成功` |
| `实际结果` | 否 | 实测行为 | `无响应` |
| `复现率` | 否 | 如 `3/3` | `3/3` |
| `证据` | 否 | **纯文件名/通配符**，空格或顿号分隔 | `BUG-01.png export_*.xlsx` |
| `需求引用` | 否 | **需求正文为主**，括号附 `R-xx` 追溯；结构化缺陷从 `contract.json` 自动回填，正文缺失才回退原引用 | `数量必须大于 0（R-01）` |
| `关联用例` | 否 | 触发该缺陷的正式用例，独立列 `TC-xx` | `TC-01、TC-02` |
| `分类` | 新结构化缺陷必填 | `implementation_defect` / `requirement_risk` / `environment_blocked` / `test_artifact` | `implementation_defect` |
| `置信度` | 新结构化缺陷必填 | `high` / `medium` / `low` | `high` |
| `复现方式` | 新结构化缺陷必填 | `2/2`、确定性 API、单通道模式等 | `2/2` |
| `证据ID` | 新结构化缺陷必填 | 运行包 evidence index 中的 ID | `EV-abc123` |
| `ONES单号` | 否 | 提交后回填 | `#211474` |
| `备注` | 否 | 补充说明 | `待产品确认` |

行格式统一为 `- 字段名：值`。缺陷记录若手工填写 `requirement_ref_text`，优先使用该展示文本；否则由 `contract.json` 的 `quote` 解析需求正文，避免报告只显示 `R-xx`。

> **缺 `严重程度` 会被解析侧明确报 `[清单校验] ...缺必填字段 严重程度`**，不会静默丢字段。
> 新结构化缺陷还必须通过 `qa_skill_common.oracle.validate_defect()`：只有 `implementation_defect` 且证据/复现/需求引用齐全才允许进入 ONES。

## 三、证据规则

- 「证据」只写**纯文件名**（不带路径/分号/说明），多个用空格或顿号分隔，支持 `*`/`?` 通配符。
- 证据文件实际放在 `<产物根>/bug-reports/<功能名>/`；ones 解析时会自动把该目录的**一级子目录**纳入查找范围。
- 例：`- 证据：BUG-01_点击无响应.png export_*.xlsx`

## 四、两侧接入点（改这里就够，改完跑一次自检）

| 侧 | 文件 | 调用 |
| --- | --- | --- |
| 生成（web） | `qa_skill_common/report_gen.py` → `gen_bug(..., requirements=contract.requirements)` | `bug_report_schema.render()` |
| 解析（ones） | `ones-create-linked-defect/scripts/ones_submit_defects.py` → `parse_bug_report()` | `bug_report_schema.parse()` |
