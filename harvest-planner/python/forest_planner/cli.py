"""命令行入口：供 C# 服务以子进程方式调用。"""
from __future__ import annotations

import argparse
import json
import sys
import traceback
from pathlib import Path

from .model import PlanRequest, load_request, validate_inputs
from .optimizer import optimize, solve_custom
from .report import write_all_outputs


def _cmd_health(_args: argparse.Namespace) -> int:
    info = {"ok": True, "module": "forest_planner", "version": "1.0.0"}
    try:
        import scipy
        from scipy.optimize import milp  # noqa: F401
        info["scipy_version"] = scipy.__version__
        info["solver"] = "HiGHS (via scipy.optimize.milp)"
    except Exception as exc:  # pragma: no cover
        info["ok"] = False
        info["error"] = f"scipy/HiGHS 不可用: {exc}"
    print(json.dumps(info, ensure_ascii=False))
    return 0 if info["ok"] else 2


def _cmd_solve(args: argparse.Namespace) -> int:
    try:
        if args.input:
            req = load_request(args.input)
        else:
            # 默认使用仓库自带虚构数据
            default_data = Path(__file__).resolve().parents[2] / "data" / "forest_farm.json"
            req = load_request(str(default_data))

        if args.mode:
            req.mode = args.mode.lower()
        if args.epsilon is not None:
            req.epsilon_churn_m3 = float(args.epsilon)
            req.mode = "custom"

        errors = validate_inputs(req)
        if errors:
            payload = {"ok": False, "error": "输入数据校验失败", "errors": errors}
            print(json.dumps(payload, ensure_ascii=False, indent=2), file=sys.stderr)
            if args.output:
                Path(args.output).write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                             encoding="utf-8")
            return 3

        if args.single:
            result = solve_custom(req)
        else:
            result = optimize(req)

        out_path = Path(args.output) if args.output else None
        if out_path is not None:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            report_dir = Path(args.report_dir) if args.report_dir else out_path.parent
            written = write_all_outputs(result, report_dir, stem=out_path.stem)
            result["_written_files"] = [str(p) for p in written]
            # 把附带文件清单也写回结果文件，方便 C# / 人工查阅
            out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps({
                "ok": True,
                "output": str(out_path),
                "plan_mode": result["plan"]["mode"],
                "all_checks_passed": result["plan"]["all_checks_passed"],
                "revenue_wan": result["plan"]["summary"]["total_net_revenue_wan"],
                "churn_m3": result["plan"]["summary"]["annual_churn_m3"],
                "elapsed_total": result.get("model_stats", {}).get("elapsed_seconds_total"),
            }, ensure_ascii=False))
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2))

        if not result["plan"]["all_checks_passed"]:
            print("警告：方案存在未通过的约束校验项，请检查 result.constraint_checks", file=sys.stderr)
            return 4
        return 0
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        payload = {"ok": False, "error": str(exc), "trace": traceback.format_exc()}
        if args.output:
            Path(args.output).write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                         encoding="utf-8")
        return 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="forest_planner", description="林场采伐作业设计优化模块")
    sub = p.add_subparsers(dest="command", required=True)

    h = sub.add_parser("health", help="检查 Python 求解环境")
    h.set_defaults(func=_cmd_health)

    s = sub.add_parser("solve", help="求解十年采伐安排")
    s.add_argument("--input", "-i", default=None, help="请求 JSON（缺省用 data/forest_farm.json）")
    s.add_argument("--output", "-o", default=None, help="结果 JSON 输出路径")
    s.add_argument("--report-dir", default=None, help="CSV/Markdown 报告目录（默认与输出同目录）")
    s.add_argument("--mode", default=None,
                   choices=["profit", "balanced", "stable", "custom"],
                   help="直接指定查看的预设方案（完整 Pareto 扫描仍会执行；custom 需配合 --epsilon/--single）")
    s.add_argument("--epsilon", type=float, default=None,
                   help="年波动上限 m³；给定后按 ε-约束单次求解（配合 --single）")
    s.add_argument("--single", action="store_true", help="只做单次求解，不扫描 Pareto")
    s.set_defaults(func=_cmd_solve)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
