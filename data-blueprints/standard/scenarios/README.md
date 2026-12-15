# 组合场景域（scenarios）

本目录放由多个原子蓝图组合而成的完整测试数据场景。场景只负责编排和参数传递，不复制底层造数细节。

| 目录 | 蓝图 ID | 包含链路 | 主要参数 |
| --- | --- | --- | --- |
| `routable-product/` | `standard/scenarios/routable-product` | 产品 → 工艺路线/工序 → 产品 BOM / 工艺 BOM | 产品名、路线名、工序来源、BOM 明细、是否包含 BOM |

组合场景可以引用 `master-data` 或其他已发布蓝图。新增场景时优先使用 `use` 组合；只有确实属于该场景独有的能力才增加新的 `capability` 步骤。
