#!/usr/bin/env bash
# 本地/CI 统一门禁：文档预算、结构、完整性、公共包一致性、用例闸门和离线测试。
set -euo pipefail
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_DIR"

echo "===== 1/8 上下文预算 ====="
python3 tools/measure_context.py --check

echo "===== 2/8 文档结构 ====="
python3 tools/check_skill_docs.py

echo "===== 3/8 技能完整性 ====="
python3 tools/check_skill_integrity.py

echo "===== 4/8 数据蓝图契约 ====="
python3 tools/check_data_blueprints.py

echo "===== 5/8 公共包/蓝图副本 ====="
./vendor-common.sh --check

echo "===== 6/8 用例闸门 ====="
# knowledge-base 在 .gitignore 里，--changed 在 CI 看不到；全量扫描但只拦错误，警告折叠成一行。
python3 tools/check_cases.py --quiet

echo "===== 7/8 公共/工具单测 ====="
python3 -m unittest discover -s qa_skill_common/tests -q
python3 -m unittest discover -s tools/tests -q

echo "===== 8/8 技能单测 ====="
python3 -m unittest discover -s ones-create-linked-defect/scripts/tests -q
python3 -m unittest discover -s generate-arun-api-scripts/scripts/tests -q
python3 -m unittest discover -s generate-manufacturing-test-cases/scripts/tests -q

echo "✓ CI 门禁全部通过"
