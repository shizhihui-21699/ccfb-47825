#!/usr/bin/env bash
# 生成虚构示例林场数据（48 个小班的 6x8 网格），输出到 sample_data/sample_request.json
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
mkdir -p "$ROOT/sample_data"
python3 -I "$ROOT/python/scripts/generate_sample_data.py" \
  --out "$ROOT/sample_data/sample_request.json"
