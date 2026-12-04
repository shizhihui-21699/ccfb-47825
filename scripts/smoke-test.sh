#!/usr/bin/env bash
# 一键冒烟测试：构建 C# 服务 -> 启动 -> 健康检查 -> 求解 -> 权衡扫描 -> 关闭
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
PORT="${PORT:-5080}"
BASE="http://localhost:$PORT"
LOG="$(mktemp -t forest_smoke.XXXXXX.log)"

cleanup() {
  if [[ -n "${APP_PID:-}" ]] && kill -0 "$APP_PID" 2>/dev/null; then
    kill "$APP_PID" 2>/dev/null || true
    wait "$APP_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT

echo ">> 构建服务..."
dotnet build "$ROOT/dotnet/ForestHarvestService/ForestHarvestService.csproj" -v q --nologo

echo ">> 启动服务，端口 ${PORT}"
ASPNETCORE_URLS="$BASE" ASPNETCORE_ENVIRONMENT=Development \
  dotnet run --project "$ROOT/dotnet/ForestHarvestService/ForestHarvestService.csproj" --no-build \
  >"$LOG" 2>&1 &
APP_PID=$!

echo ">> 等待健康检查..."
for _ in $(seq 1 30); do
  if curl -fsS "$BASE/health" -m 2 >/dev/null 2>&1; then break; fi
  sleep 1
done
curl -fsS "$BASE/health" -m 5 | python3 -m json.tool

echo ">> 求解（虚构样例数据）..."
curl -fsS -X POST "$BASE/api/v1/harvest-plans" \
  -H "Content-Type: application/json" \
  --data-binary @"$ROOT/sample_data/sample_request.json" -m 120 \
  | python3 -c "import json,sys; d=json.load(sys.stdin); o=d['objectives']; print('状态=%s 违约=%d 总收益=%.0f元 MAD=%.3f 利用率=%.1f%%' % (d['status'], len(d['violations']), o['total_revenue_yuan'], o['stability_mad_ratio'], 100*o['quota_utilization_ratio']))"

echo ">> 权衡扫描..."
curl -fsS -X POST "$BASE/api/v1/harvest-plans/tradeoff" \
  -H "Content-Type: application/json" \
  --data-binary @"$ROOT/sample_data/sample_request.json" -m 120 \
  | python3 -c "import json,sys; d=json.load(sys.stdin); [print('alpha=%.2f 收益=%.0f MAD=%.3f' % (p['alpha'], p['total_revenue_yuan'], p['stability_mad_ratio'])) for p in d['tradeoff_points']]; print('Pareto:', d['pareto_front_alphas'])"

echo ">> 冒烟测试通过。日志：$LOG"
