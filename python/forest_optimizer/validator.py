"""独立约束校验器：对求解结果做事后复核。

与求解器内部逻辑分离，从原始输入 + 事件清单重新推演林分状态，
逐条核对业务硬约束，避免“求解器自己证明自己正确”。
"""

from __future__ import annotations

from .growth import GrowthModel
from .models import Compartment, HarvestEvent, Operation, PlanSettings
from .solver import HarvestScheduler


class ConstraintValidator:
    def __init__(
        self,
        compartments: list[Compartment],
        settings: PlanSettings,
        catalog,
        growth: GrowthModel | None = None,
    ):
        self.compartments = compartments
        self.settings = settings
        self.catalog = catalog
        self.growth = growth or GrowthModel(catalog)
        self.by_id = {c.id: c for c in compartments}
        self.scheduler = HarvestScheduler(compartments, settings, catalog, self.growth)

    def validate(self, events: list[HarvestEvent]) -> list[str]:
        s = self.settings
        violations: list[str] = []
        H = s.horizon_years
        by_comp: dict[str, list[HarvestEvent]] = {}
        profile = [0.0] * H
        clearcut_year: dict[str, int] = {}

        for e in events:
            if e.year < 1 or e.year > H:
                violations.append(f"事件年份越界：{e.compartment_id} 第 {e.year} 年")
            if e.compartment_id not in self.by_id:
                violations.append(f"事件引用了不存在的小班：{e.compartment_id}")
                continue
            by_comp.setdefault(e.compartment_id, []).append(e)
            profile[e.year - 1] += e.harvest_volume_m3
            if e.operation is Operation.CLEARCUT:
                if e.compartment_id in clearcut_year:
                    violations.append(f"小班 {e.compartment_id} 规划期内出现多次皆伐")
                clearcut_year[e.compartment_id] = e.year

        # 1) 限额
        for yi, v in enumerate(profile):
            if v > s.annual_quota_m3 + 1e-6:
                violations.append(
                    f"限额超限：第 {yi + 1} 年 {v:.1f}m³ > {s.annual_quota_m3:.1f}m³"
                )

        # 2) 可选硬稳定约束
        mean_h = sum(profile) / H
        if s.stability_tolerance is not None and mean_h > 0:
            for yi, v in enumerate(profile):
                if abs(v - mean_h) / mean_h > s.stability_tolerance + 1e-9:
                    violations.append(
                        f"稳定约束：第 {yi + 1} 年偏差 {abs(v - mean_h) / mean_h:.1%}"
                        f" 超过 ±{s.stability_tolerance:.0%}"
                    )

        # 3) 逐小班：准入条件、龄级、间隔、作业量合理性
        for cid, evs in by_comp.items():
            c = self.by_id[cid]
            sp = self.catalog[c.species]
            evs_sorted = sorted(evs, key=lambda x: x.year)
            last_partial: int | None = None
            has_cc = False
            for e in evs_sorted:
                age = self.scheduler.ages[cid][e.year - 1]
                if e.age_at_harvest != age:
                    violations.append(
                        f"小班 {cid} 第 {e.year} 年作业林龄 {e.age_at_harvest} 与推演值 {age} 不符"
                    )
                # 地形/保护约束
                if e.operation is Operation.CLEARCUT:
                    if c.is_water_protection:
                        violations.append(f"水源保护带小班 {cid} 被安排皆伐")
                    if c.slope_deg > s.steep_slope_deg:
                        violations.append(
                            f"陡坡小班 {cid}（{c.slope_deg}°）被安排皆伐"
                        )
                    if age < sp.rotation_age:
                        violations.append(
                            f"小班 {cid} 林龄 {age} 未达主伐龄 {sp.rotation_age} 即皆伐"
                        )
                    has_cc = True
                elif e.operation is Operation.SELECTION:
                    if age < sp.maturity_age:
                        violations.append(
                            f"小班 {cid} 林龄 {age} 未达成熟龄 {sp.maturity_age} 即择伐"
                        )
                elif e.operation is Operation.THINNING:
                    if age < sp.thinning_min_age:
                        violations.append(
                            f"小班 {cid} 林龄 {age} 未达间伐起始龄 {sp.thinning_min_age}"
                        )
                    if age >= sp.rotation_age:
                        violations.append(
                            f"小班 {cid} 已达主伐龄 {sp.rotation_age}，不应再安排抚育间伐"
                        )
                # 部分采伐间隔
                if e.operation in (Operation.SELECTION, Operation.THINNING):
                    if last_partial is not None and e.year - last_partial < s.rest_years_partial:
                        violations.append(
                            f"小班 {cid} 两次部分采伐间隔 {e.year - last_partial} 年"
                            f" 小于规定 {s.rest_years_partial} 年"
                        )
                    last_partial = e.year
                # 皆伐后不应再有作业
                if has_cc and e.operation is not Operation.CLEARCUT:
                    violations.append(f"小班 {cid} 皆伐后仍安排了 {e.operation.value} 作业")
                # 作业量上限（强度上限 + 容差）
                if e.operation is not Operation.CLEARCUT:
                    intensity = (
                        s.selection_intensity
                        if e.operation is Operation.SELECTION
                        else s.thinning_intensity
                    )
                    # 允许因限额截断，所以只校验不超过强度+容差
                    expected_max = self._pre_harvest_volume(c, e.year, clearcut_year) * intensity
                    if e.harvest_volume_m3 > expected_max * 1.02 + 1.0:
                        violations.append(
                            f"小班 {cid} 第 {e.year} 年{e.operation.value}作业量"
                            f" {e.harvest_volume_m3:.1f}m³ 超过强度上限 {expected_max:.1f}m³"
                        )

        # 4) 绿带约束（相邻皆伐间隔）
        for c in self.compartments:
            cy = clearcut_year.get(c.id)
            if cy is None:
                continue
            for nid in c.neighbors:
                ny = clearcut_year.get(nid)
                if ny is not None and abs(ny - cy) <= s.greenup_years:
                    violations.append(
                        f"绿带约束：相邻小班 {c.id}（第{cy}年）与 {nid}（第{ny}年）"
                        f"皆伐间隔不足 {s.greenup_years + 1} 年"
                    )

        # 5) 作业量与生长模型一致性（容差 5%）
        for cid, evs in by_comp.items():
            c = self.by_id[cid]
            for e in evs:
                pre = self._pre_harvest_volume(c, e.year, clearcut_year)
                if e.operation is Operation.CLEARCUT:
                    if abs(e.harvest_volume_m3 - pre) > max(2.0, pre * 0.05):
                        violations.append(
                            f"小班 {cid} 第 {e.year} 年皆伐量 {e.harvest_volume_m3:.1f}"
                            f" 与模型蓄积 {pre:.1f} 偏差超过 5%"
                        )
                elif e.harvest_volume_m3 > pre * 1.02 + 1.0:
                    violations.append(
                        f"小班 {cid} 第 {e.year} 年作业量超过模型可用蓄积"
                    )
        return violations

    def _pre_harvest_volume(self, c: Compartment, year: int, clearcut_year: dict[str, int]) -> float:
        """近似复核用：该年作业前蓄积（不考虑其它部分采伐对后续的细节影响，
        部分采伐强度复核只用于发现量级错误）。"""
        yi = year - 1
        cy = clearcut_year.get(c.id)
        if cy is not None and year >= cy:
            return self.growth.stand_volume(c, year, reset_age=year - cy)
        return self.scheduler.vol_undisturbed[c.id][yi]
