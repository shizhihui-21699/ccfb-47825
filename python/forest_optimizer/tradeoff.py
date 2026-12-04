"""收益—平稳权衡扫描：在多组 alpha 权重下求解，输出权衡曲线。"""

from __future__ import annotations

import copy

from .growth import GrowthModel
from .io_utils import result_to_dict
from .solver import HarvestScheduler
from .validator import ConstraintValidator

DEFAULT_ALPHAS = (0.0, 0.25, 0.5, 0.75, 1.0)


def run_tradeoff(compartments, settings, catalog, alphas=DEFAULT_ALPHAS,
                 restarts_per_point: int | None = None) -> dict:
    """对每个 alpha 独立求解并做独立约束复核。"""
    growth = GrowthModel(catalog)
    points = []
    for alpha in alphas:
        st = copy.deepcopy(settings)
        st.revenue_weight = float(alpha)
        if restarts_per_point is not None:
            st.restarts = restarts_per_point
        scheduler = HarvestScheduler(compartments, st, catalog, growth)
        result = scheduler.solve()
        validator = ConstraintValidator(compartments, st, catalog, growth)
        extra = validator.validate(result.events)
        payload = result_to_dict(result, st, extra)
        points.append(
            {
                "alpha": float(alpha),
                "status": payload["status"],
                "total_revenue_yuan": result.total_revenue,
                "total_harvest_m3": result.total_harvest,
                "stability_mad_ratio": result.stability_mad,
                "empty_years": result.empty_years,
                "composite_score": result.score,
                "violations": payload["violations"],
                "annual_profile": result.annual_profile,
            }
        )
    # 帕累托前沿：收益最大化、波动最小化
    frontier = []
    for p in points:
        dominated = False
        for q in points:
            if q is p:
                continue
            if (
                q["total_revenue_yuan"] >= p["total_revenue_yuan"]
                and q["stability_mad_ratio"] <= p["stability_mad_ratio"]
                and (
                    q["total_revenue_yuan"] > p["total_revenue_yuan"]
                    or q["stability_mad_ratio"] < p["stability_mad_ratio"]
                )
            ):
                dominated = True
                break
        if not dominated:
            frontier.append(p["alpha"])
    return {
        "status": "ok",
        "tradeoff_points": points,
        "pareto_front_alphas": frontier,
        "note": "alpha 越大越偏向总收益，越小越偏向年际蓄积平稳；不存在唯一最优，请按决策偏好选点。",
    }
