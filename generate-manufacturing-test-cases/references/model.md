# coverage.json v2 契约与校验

> 用途：把 Markdown 用例文档中的事实写成机器可审计的 sidecar。字段名和枚举值是校验器契约；领域包只能增加业务问题，不能改变核心结构。完整可运行样例见 `scripts/tests/fixtures/*.valid.json`。

## 1. 顶层结构

```json
{
  "case_schema_version": 2,
  "inputs": {
    "history_status": "provided|none_found|not_provided",
    "history_note": "未提供关联历史时必填",
    "related_history": [{"id": "H-01", "type": "bug|change|context", "source": "...", "summary": "..."}],
    "domain_packs": [{"id": "scheduling", "path": "references/domain-packs/scheduling.md"}]
  },
  "requirements": [], "cases": [], "invariants": [], "exclusions": [], "decisions": [],
  "trigger_scan": [], "lens_scan": [], "adversarial_candidates": [], "history_impact": []
}
```

- `case_schema_version` 必须为 `2`；旧版 sidecar 可被非严格模式读取，但 `--strict` 会要求升级。
- `related_history` 有记录时 `history_status=provided`；无记录时写 `none_found` 或 `not_provided`，并在 `history_note` 显式说明。
- `domain_packs` 只记录实际加载的包，不能把包内问题直接视作需求。

## 2. requirements、维度与分区

```json
{
  "id": "R-01", "quote": "需求原文可验收句", "source": "PRD 3.1", "status": "defined",
  "case_ids": ["TC-001"],
  "dimensions": [
    {"lens": "value_boundaries", "partitions": [
      {"id": "P-01", "name": "输入 0 被拦截", "required": true},
      {"id": "P-02", "name": "输入 5 位小数可保存", "required": true}
    ]}
  ],
  "negative_not_applicable_reason": "纯展示项，无可构造反例",
  "positive_not_applicable_reason": "仅允许填写，用于补充可选字段",
  "oracle": {"mode": "mixed", "expected": "页面与接口一致", "precision": "整数"}
}
```

- `quote` 保存可独立验收的需求正文，也是测试报告/缺陷报告中人类可读“需求引用”的来源；报告以正文为主并附 `R-xx` 追溯，内部覆盖与版本绑定仍只使用 `R-xx`。
- `status`：`defined` / `undefined` / `ambiguous` / `conflict` / `changed` / `pending` / `waived` / `rejected`。
- `dimensions[].lens` 只能取 12 个固定视角之一；分区 ID 在同一需求内唯一，全局引用写作 `R-01:P-01`。
- `required=true` 的分区必须由正式用例覆盖，或被分区排除、已终结决策豁免；`case_ids` 必填（无用例时写 `[]`），必须与用例的主需求引用双向一致。
- 非 `defined` 需求必须有对应决策；仍有 `open/pending` 时产生 warning，严格模式失败。

**12 视角固定键**：`value_boundaries`、`missing_disabled`、`sequence_state`、`rule_composition`、`quantity_conservation`、`time_resource`、`permission_scope`、`field_mapping`、`concurrency_idempotency`、`failure_recovery`、`query_observability`、`history_regression`。中文含义见 `method.md`。

## 3. 正式用例

```json
{
  "id": "TC-001", "priority": "P0", "kind": "positive", "module": "核心功能",
  "test_point": "具体测试点", "requirement_refs": ["R-01"],
  "related_requirement_refs": ["R-02"],
  "covers_partition_refs": ["R-01:P-01"], "preconditions": ["可执行前置"],
  "steps": ["1.打开页面", "2.输入 0 并点击保存"],
  "assertions": ["提示「数量必须大于 0」（页面）；列表无新增（接口）"],
  "invariant_ids": ["INV-01"], "history_refs": ["H-01"]
}
```

- `kind`：`positive` / `negative` / `boundary` / `regression` / `observation`。
- `requirement_refs` 必须恰好 1 个主需求；关联需求放 `related_requirement_refs`，不参与主覆盖统计。
- `preconditions`、`steps`、`assertions` 为非空字符串数组；步骤写对象/操作/具体输入，断言写可观察结果与核对层。`boundary` 仍按断言是接受还是拦截归入正向/反向覆盖。
- 每条 R-xx 至少需 1 条 `positive` 与 1 条 `negative`；确实不适用时分别填写 `positive_not_applicable_reason` 或 `negative_not_applicable_reason`。
- 正式用例禁止占位符、不可判定预期；异步动作需写明确时限。

## 4. 扫描与三本账

**trigger_scan**：每条记录 `{signal, source, disposition, requirement_refs?, reason?, decision_refs?}`；`disposition` 只能是 `requirement` / `excluded` / `undefined`。落需求必须给 `requirement_refs`；排除必须给 `reason`；未定义必须给 `reason` 或 `decision_refs`。

**lens_scan**：每条记录 `{scope_ref, lens, disposition, case_refs?, adversarial_refs?, decision_refs?, reason?}`；`scope_ref` 为 R-xx，且**每条 R-xx 必须恰好覆盖 12 个 lens 各一次**。
- `cases`：`case_refs` 非空，且用例主需求就是 `scope_ref`；
- `adversarial`：`adversarial_refs` 非空，且候选 `source_refs` 含该需求；
- `decision`：`decision_refs` 非空，且决策关联该需求；
- `not_applicable`：必须写 `reason`。

**adversarial_candidates**：`{id: "ADV-01", lens, hypothesis, source_refs, disposition, case_refs?, reason?}`；`disposition` 为 `open` / `promoted` / `rejected`。候选不进入 `cases`、不计需求覆盖；只有 `promoted` 时引用升格后的正式用例。

`lens_scan` 记录节选（实际必须为每条 R-xx 写满 12 条）：

```json
[
  {"scope_ref": "R-01", "lens": "value_boundaries", "disposition": "cases",
   "case_refs": ["TC-001"]},
  {"scope_ref": "R-01", "lens": "concurrency_idempotency", "disposition": "adversarial",
   "adversarial_refs": ["ADV-01"]},
  {"scope_ref": "R-01", "lens": "permission_scope", "disposition": "not_applicable",
   "reason": "当前需求无角色或数据范围差异"}
]
```

**decisions**：`{id: "DEC-001", status, requirement_refs, resolution, partition_refs?}`；`status` 为 `open/pending/confirmed/resolved/approved/rejected/waived`，终结态必须有 `resolution`。

**exclusions**：`{requirement_ref: "R-01", partition_ref?: "R-01:P-02", reason: "..."}`；没有 `partition_ref` 表示整条需求不纳入本次范围，有则只豁免该分区。

**invariants**：`{id: "INV-01", name, case_ids}`；用于数量守恒、状态单调、父子一致等跨用例不变量。

## 5. 历史影响矩阵

`history_impact` 每条：`{source_ref, relation, old_rule, affected_requirement_refs, disposition, case_refs?, reason?, decision_refs?}`。

- `relation`：`override`（补充规则覆盖旧规则）、`regression`（旧行为必须保持）、`context`（背景约束）。
- `disposition`：`covered` 必须给 `case_refs` 且用例属于受影响需求；`excluded` 必须给 `reason`；`undefined` 必须给 `decision_refs`。
- 每个 `inputs.related_history` 来源至少要有一条影响矩阵记录，不能只登记不处置。

```json
{
  "source_ref": "H-01", "relation": "override", "old_rule": "旧版允许数量为空",
  "affected_requirement_refs": ["R-01"], "disposition": "covered",
  "case_refs": ["TC-001"]
}
```

## 6. Markdown 一致性与校验

```bash
python3 scripts/validate_cases.py coverage.json --markdown cases.md --strict
python3 scripts/validate_cases.py coverage.json --json
```

- `--markdown` 要求的正式用例表表头须含 `用例ID`、`需求点`、`预期结果`；覆盖矩阵表头须含 `需求点` 与至少一个含“用例”的列（如 `正向用例`、`反向用例`）。
- 校验器比较 JSON 与 Markdown 的正式用例 ID、主需求、每个需求的覆盖用例集合；对抗表不得混入正式用例 ID。
- 退出码：`0` 通过；`1` 结构/引用/覆盖/可判定性失败；`2` 参数、文件或 JSON 解析失败。
- 校验器只做机械可判检查，不判断业务预期是否正确；业务语义错误必须靠评审和执行验证发现。
