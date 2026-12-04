"""JSON 输入解析与校验、结果序列化。"""

from __future__ import annotations

from typing import Any

from .models import Compartment, PlanSettings


class InputError(ValueError):
    """输入数据校验错误，消息可直接返回给调用方。"""


def parse_compartments(payload: dict[str, Any]) -> list[Compartment]:
    raw = payload.get("compartments")
    if not isinstance(raw, list) or not raw:
        raise InputError("compartments 必须为非空数组")
    seen: set[str] = set()
    result: list[Compartment] = []
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            raise InputError(f"第 {i + 1} 个小班不是对象")
        cid = str(item.get("id", "")).strip()
        if not cid:
            raise InputError(f"第 {i + 1} 个小班缺少 id")
        if cid in seen:
            raise InputError(f"小班 id 重复：{cid}")
        seen.add(cid)
        try:
            c = Compartment(
                id=cid,
                species=str(item["species"]),
                age=int(item["age"]),
                area_ha=float(item["area_ha"]),
                volume_m3=float(item["volume_m3"]),
                slope_deg=float(item["slope_deg"]),
                is_water_protection=bool(item.get("is_water_protection", False)),
                neighbors=[str(n) for n in item.get("neighbors", [])],
            )
        except KeyError as ex:
            raise InputError(f"小班 {cid} 缺少字段 {ex.args[0]}") from ex
        except (TypeError, ValueError) as ex:
            raise InputError(f"小班 {cid} 字段类型错误：{ex}") from ex
        result.append(c)
    # 邻接表去重与双向一致性检查
    id_set = {c.id for c in result}
    for c in result:
        c.neighbors = sorted(set(c.neighbors))
        for n in c.neighbors:
            if n not in id_set:
                raise InputError(f"小班 {c.id} 引用了不存在的相邻小班 {n}")
    reverse: dict[str, set[str]] = {c.id: set() for c in result}
    for c in result:
        for n in c.neighbors:
            reverse[n].add(c.id)
    for c in result:
        if set(c.neighbors) != reverse[c.id]:
            raise InputError(
                f"邻接关系不是双向的：请检查小班 {c.id} 与其相邻小班的 neighbors 是否互相登记"
            )
    return result


def parse_settings(payload: dict[str, Any]) -> PlanSettings:
    raw = payload.get("settings") or {}
    if not isinstance(raw, dict):
        raise InputError("settings 必须为对象")
    allowed = set(PlanSettings.__dataclass_fields__)
    unknown = set(raw) - allowed
    if unknown:
        raise InputError(f"settings 含未知字段：{sorted(unknown)}")
    kwargs: dict[str, Any] = {}
    for k, v in raw.items():
        kwargs[k] = v
    try:
        return PlanSettings(**kwargs)
    except TypeError as ex:
        raise InputError(str(ex)) from ex
    except ValueError as ex:
        raise InputError(str(ex)) from ex


def check_species(compartments: list[Compartment], catalog: dict) -> None:
    unknown = sorted({c.species for c in compartments if c.species not in catalog})
    if unknown:
        raise InputError(
            f"未知树种：{unknown}；树种表当前支持：{sorted(catalog)}"
        )


def result_to_dict(result, settings: PlanSettings, violations_extra: list[str] | None = None) -> dict:
    all_violations = list(result.violations)
    if violations_extra:
        all_violations.extend(violations_extra)
    return {
        "status": "infeasible" if all_violations else "ok",
        "objectives": {
            "total_revenue_yuan": result.total_revenue,
            "total_harvest_m3": result.total_harvest,
            "mean_annual_harvest_m3": result.mean_annual_harvest,
            "stability_mad_ratio": result.stability_mad,
            "empty_years": result.empty_years,
            "quota_utilization_ratio": result.quota_utilization,
            "composite_score": result.score,
            "revenue_component": result.revenue_component,
            "stability_component": result.stability_component,
            "revenue_weight_alpha": settings.revenue_weight,
        },
        "annual_plan": [
            {
                "year": y + 1,
                "harvest_volume_m3": result.annual_profile[y],
                "revenue_yuan": result.annual_revenue[y],
                "quota_m3": settings.annual_quota_m3,
                "quota_used_ratio": round(
                    result.annual_profile[y] / settings.annual_quota_m3, 4
                ),
            }
            for y in range(settings.horizon_years)
        ],
        "compartment_schedule": [e.to_dict() for e in result.events],
        "clearcut_count": result.clearcut_count,
        "violations": all_violations,
        "solver_meta": result.solver_meta,
    }
