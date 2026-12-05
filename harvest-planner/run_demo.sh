#!/usr/bin/env bash
# 一键搭建并验证「C# 采伐作业设计服务 + Python 优化模块」演示系统。
# 用法：./run_demo.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

# 选择 Python：优先 3.13（SciPy 轮子齐全），其次 python3
PY_BIN="${HARVEST_PYTHON:-}"
if [ -z "$PY_BIN" ]; then
  if command -v python3.13 >/dev/null 2>&1; then PY_BIN="python3.13";
  else PY_BIN="python3"; fi
fi
echo "==> 使用 Python: $PY_BIN ($($PY_BIN --version 2>&1))"

# 1) 虚拟环境 + 依赖
if [ ! -d ".venv" ]; then
  echo "==> 创建 .venv"
  "$PY_BIN" -m venv .venv
fi
# shellcheck disable=SC1091
. .venv/bin/activate
python -m pip install --quiet --upgrade pip
python -m pip install --quiet -r python/requirements.txt
python -m forest_planner.cli health || { echo "Python 求解环境检查失败"; exit 1; }

# 2) 生成虚构数据
echo "==> 生成虚构林场数据"
( cd python && python -m forest_planner.synthetic_data --out ../data/forest_farm.json )

# 3) 完整 Pareto 优化（写出 outputs/ 下 JSON/CSV/Markdown）
echo "==> 运行十年采伐优化（Pareto 扫描，约 1 分钟）"
( cd python && python -m forest_planner.cli solve \
    --input ../data/forest_farm.json \
    --output ../outputs/plan_result.json --mode balanced )

# 4) 约束自检
echo "==> 运行端到端约束自检"
( cd python && python tests/test_constraints.py )

# 5) 编译 C# 服务
echo "==> 编译 C# ASP.NET Core 服务"
( cd csharp/HarvestPlanService && dotnet build -c Debug )

cat <<'EOF'

============================================================
 演示系统已就绪。启动 C# 服务（技术员操作台）：

   cd csharp/HarvestPlanService && dotnet run -c Debug
   浏览器打开 http://127.0.0.1:5180

 命令行直接调用 Python：
   .venv/bin/python -m forest_planner.cli solve \
     --input data/forest_farm.json --output outputs/plan_result.json

 报告产物：outputs/设计方案报告.md、outputs/*.csv、outputs/plan_result.json
============================================================
EOF
