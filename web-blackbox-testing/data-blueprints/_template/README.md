# 新蓝图模板

1. 先确定造数逻辑：通用逻辑放 `standard/`，环境专属逻辑放 `dafu/`、`aolian/` 或新增的环境逻辑目录。
2. 在目标逻辑的业务域下复制本模板，例如 `data-blueprints/standard/master-data/product`。
3. 修改 `id` 为相对 `data-blueprints/` 的完整路径，并填写：
   - `logic`、`logic_label`（必须与首层目录一致）；
   - `domain`（必须与第二层目录一致）；
   - 人工/AI 都能理解的 `description`、`when_to_use`、`when_not_to_use`；
   - 输入、步骤、复用/新建策略、复核要求、`outputs` 和至少一个 `examples`。
4. 状态从 `draft` 开始；审核后将 `status` 改为 `published` 并填写 `reviewed_by`、`reviewed_at`。
5. 提交前执行：

```bash
python scripts/qa_data.py catalog --write
python scripts/qa_data.py catalog --check
```
