"""端到端约束自检：加载虚构数据 -> 完整 Pareto 优化 -> 断言全部硬约束。

用法（在 python/ 目录下）：
    ../.venv/bin/python tests/test_constraints.py
退出码 0 表示通过。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

PY_DIR = Path(__file__).resolve().parents[1]
ROOT = PY_DIR.parent
sys.path.insert(0, str(PY_DIR))

from forest_planner.model import load_request  # noqa: E402
from forest_planner.optimizer import optimize, solve_custom  # noqa: E402


def main() -> int:
    data_path = ROOT / "data" / "forest_farm.json"
    req = load_request(str(data_path))
    print(f"加载数据: {len(req.stands)} 个小班, 限额 {req.annual_quota_m3} m³/年")

    result = optimize(req)
    print(f"Pareto 前沿 {len(result['frontier'])} 个点, "
          f"总耗时 {result['model_stats']['elapsed_seconds_total']}s")
    print(f"模型: 路径 {result['model_stats']['path_count']}, "
          f"约束行 {result['model_stats']['constraint_rows']}, "
          f"冲突行 {result['model_stats']['adjacency_conflict_rows']}")

    failures: list[str] = []

    for mode_name, detail in result["presets"].items():
        checks = detail["constraint_checks"]
        bad = [c for c in checks if not c["passed"]]
        print(f"\n== 预设方案 {mode_name} ({detail['label']}) ==")
        print(f"  净收益 {detail['summary']['total_net_revenue_wan']:,.1f} 万元, "
              f"总采伐 {detail['summary']['total_harvest_m3']:,.0f} m³, "
              f"波动 {detail['summary']['annual_churn_m3']:,.0f} m³")
        for c in checks:
            print(f"  [{'PASS' if c['passed'] else 'FAIL'}] {c['name']}: {c['detail']}")
        if bad:
            failures.extend(f"{mode_name}: {c['id']}" for c in bad)

    # 前沿上每个点都内嵌完整方案，逐一校验
    print(f"\n== 前沿 {len(result['frontier'])} 个点的内嵌方案校验 ==")
    for i, p in enumerate(result["frontier"]):
        d = p.get("plan") or {}
        ok = d.get("all_checks_passed", False)
        print(f"  点{i} {p['label']:<8} rev={p['total_net_revenue_wan']:8.1f} "
              f"churn={p['annual_churn_m3']:6.0f} checks={'PASS' if ok else 'FAIL'}")
        if not ok:
            failures.append(f"frontier[{i}] {p['label']} 存在未通过校验")

    # 前沿单调性 sanity：波动越大，收益不应显著低于平稳锚点（扫描近似 + 过滤后应基本单调）
    fp = result["frontier"]
    if len(fp) >= 2:
        top_profit = max(fp, key=lambda p: p["total_net_revenue_wan"])
        top_stable = min(fp, key=lambda p: p["annual_churn_m3"])
        print(f"\n前沿端点: 收益最高 {top_profit['total_net_revenue_wan']:,.1f} 万元/"
              f"波动 {top_profit['annual_churn_m3']:,.0f}; "
              f"波动最低 {top_stable['annual_churn_m3']:,.0f}/"
              f"收益 {top_stable['total_net_revenue_wan']:,.1f} 万元")

    # 单次 ε 求解（模拟 C# 自定义滑块）：用宽松上限，约束不紧、应快速最优
    eps = 4000.0
    custom = solve_custom(req, epsilon_churn=eps)
    if not custom["plan"]["all_checks_passed"]:
        failures.append("custom ε 方案约束校验未全部通过")
    else:
        print(f"\nε={eps:,.0f} 单次求解通过全部校验, "
              f"收益 {custom['plan']['summary']['total_net_revenue_wan']:,.1f} 万元, "
              f"耗时 {custom['plan']['solve_seconds']}s")

    # 落一份自检结果快照（仅指标，不含内嵌方案明细）
    out = ROOT / "outputs" / "test_result.json"
    out.parent.mkdir(exist_ok=True)
    frontier_metrics = [{k: v for k, v in p.items() if k != "plan"} for p in fp]
    out.write_text(json.dumps({
        "ok": not failures,
        "failures": failures,
        "frontier": frontier_metrics,
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    if failures:
        print("\n❌ 自检失败:", failures)
        return 1
    print("\n✅ 全部约束自检通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
