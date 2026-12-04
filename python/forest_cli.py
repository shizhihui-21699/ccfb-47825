"""命令行入口：solve / tradeoff / species 三个子命令，JSON 经 stdin/stdout 交互。

用法（C# 服务以子进程方式调用）：
    python3 forest_cli.py solve     < request.json > response.json
    python3 forest_cli.py tradeoff  < request.json > response.json
    python3 forest_cli.py species
"""

from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path

# 允许以 `python3 -I /abs/path/forest_cli.py` 直接运行（-I 模式下也能找到同目录包）
sys.path.insert(0, str(Path(__file__).resolve().parent))

from forest_optimizer.growth import GrowthModel, load_species_catalog
from forest_optimizer.io_utils import (
    InputError,
    check_species,
    parse_compartments,
    parse_settings,
    result_to_dict,
)
from forest_optimizer.solver import HarvestScheduler
from forest_optimizer.tradeoff import run_tradeoff
from forest_optimizer.validator import ConstraintValidator


def _read_payload() -> dict:
    raw = sys.stdin.read()
    if not raw.strip():
        raise InputError("stdin 未收到 JSON 数据")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as ex:
        raise InputError(f"JSON 解析失败：{ex}") from ex
    if not isinstance(payload, dict):
        raise InputError("请求根节点必须是 JSON 对象")
    return payload


def cmd_solve(payload: dict, catalog: dict) -> dict:
    compartments = parse_compartments(payload)
    settings = parse_settings(payload)
    check_species(compartments, catalog)
    growth = GrowthModel(catalog)
    scheduler = HarvestScheduler(compartments, settings, catalog, growth)
    result = scheduler.solve()
    # 独立复核
    validator = ConstraintValidator(compartments, settings, catalog, growth)
    extra_violations = validator.validate(result.events)
    return result_to_dict(result, settings, extra_violations)


def cmd_tradeoff(payload: dict, catalog: dict) -> dict:
    # tradeoff_alphas 是请求级参数，不属于 PlanSettings，解析前先取出
    raw_settings = payload.get("settings") or {}
    raw_alphas = raw_settings.get("tradeoff_alphas") if isinstance(raw_settings, dict) else None
    if isinstance(raw_settings, dict) and "tradeoff_alphas" in raw_settings:
        payload = dict(payload)
        payload["settings"] = {k: v for k, v in raw_settings.items() if k != "tradeoff_alphas"}
    compartments = parse_compartments(payload)
    settings = parse_settings(payload)
    check_species(compartments, catalog)
    try:
        alphas = tuple(float(a) for a in raw_alphas) if raw_alphas else None
    except (TypeError, ValueError) as ex:
        raise InputError(f"tradeoff_alphas 必须全部为数值：{ex}") from ex
    if alphas is not None:
        if not alphas:
            raise InputError("tradeoff_alphas 不能为空数组")
        bad = [a for a in alphas if not 0.0 <= a <= 1.0]
        if bad:
            raise InputError(f"tradeoff_alphas 中每个权重都应在 [0,1] 区间，非法值：{bad}")
    kwargs = {}
    if alphas is not None:
        kwargs["alphas"] = alphas
    return run_tradeoff(compartments, settings, catalog, **kwargs)


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else "solve"
    catalog = load_species_catalog()
    try:
        if command == "species":
            resp = {"status": "ok", "species": [
                {
                    "species": sp.species,
                    "rotation_age": sp.rotation_age,
                    "maturity_age": sp.maturity_age,
                    "thinning_min_age": sp.thinning_min_age,
                    "price_yuan_per_m3": sp.price_yuan_per_m3,
                    "growth": sp.growth.__dict__,
                }
                for sp in catalog.values()
            ]}
        elif command == "solve":
            resp = cmd_solve(_read_payload(), catalog)
        elif command == "tradeoff":
            resp = cmd_tradeoff(_read_payload(), catalog)
        else:
            print(json.dumps({"status": "error", "error": f"未知子命令：{command}"},
                             ensure_ascii=False), file=sys.stdout)
            return 2
        sys.stdout.write(json.dumps(resp, ensure_ascii=False, indent=2))
        sys.stdout.write("\n")
        return 0
    except InputError as ex:
        sys.stdout.write(json.dumps(
            {"status": "validation_error", "error": str(ex)}, ensure_ascii=False, indent=2))
        sys.stdout.write("\n")
        return 4
    except Exception as ex:  # noqa: BLE001 - CLI 边界需兜底
        sys.stderr.write(traceback.format_exc())
        sys.stdout.write(json.dumps(
            {"status": "error", "error": f"{type(ex).__name__}: {ex}"},
            ensure_ascii=False, indent=2))
        sys.stdout.write("\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
