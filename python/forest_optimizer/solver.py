"""采伐安排优化求解器（纯标准库）。

决策内容
--------
对规划期 1..H 年内的每个小班，决定是否/何时执行：

* 皆伐（clearcut）：每个小班规划期内至多一次；
* 择伐（selection）：水源保护带或陡坡小班只能择伐，成熟林分方可实施；
* 抚育间伐（thinning）：未达主伐龄的中龄林实施，达到间伐最小年龄即可。

硬约束
------
1. 陡坡（>阈值）与水源保护带小班禁止皆伐，只能部分采伐；
2. 未达主伐龄不得皆伐；
3. 相邻小班皆伐时间间隔必须大于更新郁闭期 greenup_years（绿带约束）；
4. 每年采伐蓄积合计不超过年度限额；
5. 同一小班两次部分采伐间隔不小于 rest_years_partial；
6. 可选：年际采伐量相对均值偏差不超过 stability_tolerance（硬稳定约束）。

目标（软权衡）
--------------
score = alpha * 归一化总收益 - (1-alpha) * 蓄积波动指标
alpha = settings.revenue_weight。alpha=1 只追求收益，alpha=0 只追求平稳，
中间取值给出收益—平稳权衡曲线上的不同方案（问题本身不存在唯一最优）。

算法：GRASP 随机贪心构造（多起点）+ 局部搜索（移动/交换/剔除/插入）。
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

from .growth import GrowthModel
from .models import Compartment, HarvestEvent, Operation, PlanSettings, SpeciesParams

_E = math.e


@dataclass
class PlanResult:
    """一次求解的完整结果。"""

    events: list[HarvestEvent]
    annual_profile: list[float]          # 长度 H，年采伐蓄积
    annual_revenue: list[float]          # 长度 H，年收益
    total_revenue: float
    total_harvest: float
    mean_annual_harvest: float
    stability_mad: float                 # 平均绝对偏差 / 均值
    empty_years: int
    quota_utilization: float             # 总采伐 / (H * 年限额)
    score: float
    revenue_component: float
    stability_component: float
    violations: list[str]
    clearcut_count: int
    solver_meta: dict


class HarvestScheduler:
    def __init__(
        self,
        compartments: list[Compartment],
        settings: PlanSettings,
        catalog: dict[str,SpeciesParams],
        growth: GrowthModel | None = None,
    ):
        self.compartments = compartments
        self.settings = settings
        self.catalog = catalog
        self.growth = growth or GrowthModel(catalog)
        self.H = settings.horizon_years
        self.rng = random.Random(settings.rng_seed)

        self.by_id = {c.id: c for c in compartments}
        self._validate_neighbors()
        self._max_unit_price = max(sp.price_yuan_per_m3 for sp in catalog.values())
        # 各作业类型的单位立方米收益（与年份/蓄积无关，预计算）
        self._unit_rev: dict[str, dict[Operation, float]] = {}
        for c in compartments:
            price = catalog[c.species].price_yuan_per_m3
            self._unit_rev[c.id] = {
                Operation.CLEARCUT: price,
                Operation.SELECTION: price * settings.selection_revenue_ratio,
                Operation.THINNING: price * settings.thinning_revenue_ratio,
            }
        self.calib = {c.id: self.growth.calibration_factor(c) for c in compartments}
        # age[y-1] = 规划年 y 的林龄；vol0[y-1] = 无任何采伐时该年年初（生长后）蓄积
        self.ages: dict[str, list[int]] = {}
        self.vol_undisturbed: dict[str, list[float]] = {}
        self.clearcut_eligible: dict[str, bool] = {}
        for c in compartments:
            ages = [c.age + y for y in range(1, self.H + 1)]
            self.ages[c.id] = ages
            self.vol_undisturbed[c.id] = [
                self.growth.stand_volume(c, y, calib=self.calib[c.id])
                for y in range(1, self.H + 1)
            ]
            self.clearcut_eligible[c.id] = self._clearcut_allowed(c)

    # ------------------------------------------------------------------ 基础判定
    def _validate_neighbors(self) -> None:
        ids = set(self.by_id)
        for c in self.compartments:
            for n in c.neighbors:
                if n not in ids:
                    raise ValueError(f"小班 {c.id} 的相邻小班 {n} 不存在")

    def _clearcut_allowed(self, c: Compartment) -> bool:
        """地形/保护属性层面的皆伐准入（年龄另按年份判定）。"""
        if c.is_water_protection or c.slope_deg > self.settings.steep_slope_deg:
            return False
        return True

    def _operation_allowed_at_age(self, c: Compartment, op: Operation, age: int) -> bool:
        sp = self.catalog[c.species]
        if op is Operation.CLEARCUT:
            return self.clearcut_eligible[c.id] and age >= sp.rotation_age
        if op is Operation.SELECTION:
            return age >= sp.maturity_age
        if op is Operation.THINNING:
            return age >= sp.thinning_min_age and age < sp.rotation_age
        raise ValueError(op)

    def _event_revenue(self, c: Compartment, op: Operation, volume: float) -> float:
        price = self.catalog[c.species].price_yuan_per_m3
        if op is Operation.CLEARCUT:
            ratio = 1.0
        elif op is Operation.SELECTION:
            ratio = self.settings.selection_revenue_ratio
        else:
            ratio = self.settings.thinning_revenue_ratio
        return volume * price * ratio

    def _partial_op(self, c: Compartment, age: int) -> tuple[Operation, float] | None:
        """该林分在给定林龄下允许的部分采伐类型与强度；不允许返回 None。"""
        s = self.settings
        if c.is_water_protection or c.slope_deg > s.steep_slope_deg:
            # 保护带/陡坡只能择伐；未达成熟龄时允许抚育间伐作为兜底
            if self._operation_allowed_at_age(c, Operation.SELECTION, age):
                return Operation.SELECTION, s.selection_intensity
            if self._operation_allowed_at_age(c, Operation.THINNING, age):
                return Operation.THINNING, s.thinning_intensity
            return None
        if self._operation_allowed_at_age(c, Operation.SELECTION, age):
            return Operation.SELECTION, s.selection_intensity
        if self._operation_allowed_at_age(c, Operation.THINNING, age):
            return Operation.THINNING, s.thinning_intensity
        return None

    # ------------------------------------------------ 给定皆伐安排，推算完整方案
    def simulate(self, clearcut_year: dict[str, int]) -> PlanResult:
        """根据皆伐年份安排，补入择伐/间伐并推算全部作业。

        clearcut_year: {小班id: 皆伐规划年}，只含皆伐小班。

        阶段 A：逐年落地皆伐，占用年限额；
        阶段 B：平衡式部分采伐调度——每轮选择“可行年份最少”的小班（约束最紧优先），
                再按 alpha 混合评分（收益密度 vs 年份负载）选择作业年份，
                从而在总收益与年际平稳之间显式权衡。
        """
        s = self.settings
        # 每小班状态
        current_vol = {c.id: c.volume_m3 for c in self.compartments}
        events: list[HarvestEvent] = []
        profile = [0.0] * self.H
        revenue_profile = [0.0] * self.H
        violations: list[str] = []

        def clearcut_conflict(cid: str, year: int) -> str | None:
            c = self.by_id[cid]
            for nid in c.neighbors:
                ny = clearcut_year.get(nid)
                if ny is not None and abs(ny - year) <= s.greenup_years:
                    return f"小班 {cid} 与相邻小班 {nid} 皆伐间隔不足 {s.greenup_years + 1} 年"
            return None

        def grow_to(cid: str, year_idx: int) -> float:
            """返回规划年(year_idx+1)生长后、作业前的蓄积。"""
            c = self.by_id[cid]
            target_vol = self.vol_undisturbed[cid][year_idx]
            if cid in clearcut_year:
                cy = clearcut_year[cid]
                y = year_idx + 1
                if y >= cy:
                    reset_age = y - cy  # 皆伐当年更新，age=0
                    target_vol = self.growth.stand_volume(c, y, reset_age=reset_age)
            # 用未干扰曲线与当前留存蓄积的比例，近似部分采伐后的生长恢复
            base = current_vol[cid]
            if base <= 0:
                return 0.0
            if cid in clearcut_year and year_idx + 1 >= clearcut_year[cid]:
                return target_vol
            prev_idx = year_idx - 1
            if prev_idx < 0:
                prev_target = c.volume_m3
            else:
                prev_target = self.vol_undisturbed[cid][prev_idx]
            if prev_target <= 0:
                return base
            ratio = min(1.0, base / prev_target)
            return target_vol * ratio

        # ---- 阶段 A：皆伐逐年落地
        for yi in range(self.H):
            year = yi + 1
            grown = {c.id: grow_to(c.id, yi) for c in self.compartments}
            for cid, cy in clearcut_year.items():
                if cy != year:
                    continue
                c = self.by_id[cid]
                conflict = clearcut_conflict(cid, year)
                if conflict:
                    violations.append(conflict)
                vol = grown[cid]
                age = self.ages[cid][yi]
                if not self._operation_allowed_at_age(c, Operation.CLEARCUT, age):
                    violations.append(f"小班 {cid} 在第 {year} 年不满足皆伐条件")
                rev = self._event_revenue(c, Operation.CLEARCUT, vol)
                events.append(HarvestEvent(cid, year, Operation.CLEARCUT, age, vol, rev, 0.0))
                profile[yi] += vol
                revenue_profile[yi] += rev
                current_vol[cid] = 0.0

        # ---- 阶段 B：平衡式部分采伐调度
        alpha = s.revenue_weight
        residual_factor = {c.id: 1.0 for c in self.compartments}
        options_by_cid: dict[str, list[dict]] = {}
        for c in self.compartments:
            cid = c.id
            opts: list[dict] = []
            for yi in range(self.H):
                year = yi + 1
                # 皆伐当年及以后不再安排部分采伐（皆伐前可间伐/择伐）
                if cid in clearcut_year and clearcut_year[cid] <= year:
                    break
                age = self.ages[cid][yi]
                op_int = self._partial_op(c, age)
                if op_int is None:
                    continue
                op, intensity = op_int
                pre_vol = self.vol_undisturbed[cid][yi] * residual_factor[cid]
                if pre_vol <= 1.0:
                    continue
                opts.append(
                    {"year": year, "op": op, "intensity": intensity, "pre_vol": pre_vol}
                )
            if opts:
                options_by_cid[cid] = opts

        last_partial: dict[str, int] = {}
        # 抖动只与起点种子有关，与 alpha 无关：保证同一起点在不同权重下随机序列一致，
        # 各 alpha 的方案差异只反映权重差异，结果可比。
        rng_state = (self.settings.rng_seed & 0x3FFFFFFF) ^ 0x9E3779B9
        while True:
            best_choice: tuple | None = None  # (可行年数, 评分, cid, 选项, 计划采伐量)
            for cid, opts in options_by_cid.items():
                feasible = []
                for opt in opts:
                    yi = opt["year"] - 1
                    last = last_partial.get(cid)
                    if last is not None and opt["year"] - last < s.rest_years_partial:
                        continue
                    if s.annual_quota_m3 - profile[yi] < 1.0:
                        continue
                    feasible.append(opt)
                if not feasible:
                    continue
                c = self.by_id[cid]
                unit_rev = self._unit_rev[cid]
                for opt in feasible:
                    yi = opt["year"] - 1
                    headroom = s.annual_quota_m3 - profile[yi]
                    take = min(opt["pre_vol"] * opt["intensity"], headroom)
                    if take < 1.0:
                        continue
                    rev_per_m3 = unit_rev[opt["op"]]
                    # 年份负载（相对限额）：与限额约束同尺度，驱动削峰填谷
                    load = profile[yi] / s.annual_quota_m3
                    # 尾部年限惩罚：剩余可排年份越少，越不优先（缓解作业向末年堆积）
                    tail = opt["year"] / self.H
                    # 确定性抖动（不调用 RNG，避免热区开销），随起点种子变化
                    h = (rng_state + hash((cid, opt["year"]))) & 0xFFFF
                    jitter = 0.995 + 0.01 * (h / 65535.0)  # ±0.5%，仅做平局扰动
                    # alpha 越大越看重单位收益，越小越倾向负载最低的年份；
                    # 即使 alpha=1 也保留 0.05 的负载偏好，防止作业在同一年扎堆。
                    score = (
                        alpha * (rev_per_m3 / self._max_unit_price)
                        - (0.05 + 0.95 * (1.0 - alpha)) * load
                        - 0.06 * tail
                    ) * jitter
                    # 主排序：混合评分；可行年数（约束松紧）作为次级 tiebreak
                    key = (score, -len(feasible))
                    if best_choice is None or key > (best_choice[1], best_choice[0]):
                        best_choice = (key[1], key[0], cid, opt, take)
            if best_choice is None:
                break
            _slots, _score, cid, opt, take = best_choice
            yi = opt["year"] - 1
            c = self.by_id[cid]
            rev = self._unit_rev[cid][opt["op"]] * take
            remaining = opt["pre_vol"] - take
            events.append(
                HarvestEvent(
                    cid, opt["year"], opt["op"], self.ages[cid][yi], take, rev, remaining
                )
            )
            profile[yi] += take
            revenue_profile[yi] += rev
            last_partial[cid] = opt["year"]
            residual_factor[cid] *= 1.0 - opt["intensity"]
            # 刷新该小班后续选项：剔除休息年内的、按新留存系数重算可用蓄积
            refreshed = []
            for o in options_by_cid[cid]:
                if o["year"] <= opt["year"]:
                    continue
                if o["year"] - opt["year"] < s.rest_years_partial:
                    continue
                pre = self.vol_undisturbed[cid][o["year"] - 1] * residual_factor[cid]
                if pre > 1.0:
                    refreshed.append({**o, "pre_vol": pre})
            if refreshed:
                options_by_cid[cid] = refreshed
            else:
                del options_by_cid[cid]

        events.sort(key=lambda e: (e.year, e.compartment_id))
        return self._assemble(events, profile, revenue_profile, clearcut_year, violations)

    # ------------------------------------------------------------------ 指标汇总
    def _assemble(
        self,
        events: list[HarvestEvent],
        profile: list[float],
        revenue_profile: list[float],
        clearcut_year: dict[str, int],
        violations: list[str],
    ) -> PlanResult:
        s = self.settings
        total_rev = sum(revenue_profile)
        total_harvest = sum(profile)
        mean_h = total_harvest / self.H
        if mean_h > 0:
            mad = sum(abs(v - mean_h) for v in profile) / self.H / mean_h
        else:
            mad = 1.0
        empty = sum(1 for v in profile if v <= 1e-6)
        for yi, v in enumerate(profile):
            if v > s.annual_quota_m3 + 1e-6:
                violations.append(
                    f"第 {yi + 1} 年采伐 {v:.1f}m³ 超过限额 {s.annual_quota_m3:.1f}m³"
                )
        if s.stability_tolerance is not None and mean_h > 0:
            for yi, v in enumerate(profile):
                if abs(v - mean_h) / mean_h > s.stability_tolerance + 1e-9:
                    violations.append(
                        f"第 {yi + 1} 年采伐量偏离均值超过 ±{s.stability_tolerance:.0%}"
                    )
        r_ref = self._reference_revenue()
        rev_norm = min(1.0, total_rev / r_ref) if r_ref > 0 else 0.0
        stability_penalty = mad + 0.15 * empty
        stability_component = max(0.0, 1.0 - stability_penalty)
        alpha = s.revenue_weight
        score = alpha * rev_norm + (1 - alpha) * stability_component
        return PlanResult(
            events=events,
            annual_profile=[round(v, 2) for v in profile],
            annual_revenue=[round(v, 1) for v in revenue_profile],
            total_revenue=round(total_rev, 1),
            total_harvest=round(total_harvest, 2),
            mean_annual_harvest=round(mean_h, 2),
            stability_mad=round(mad, 4),
            empty_years=empty,
            quota_utilization=round(total_harvest / (self.H * s.annual_quota_m3), 4),
            score=round(score, 6),
            revenue_component=round(rev_norm, 6),
            stability_component=round(stability_component, 6),
            violations=violations,
            clearcut_count=len(clearcut_year),
            solver_meta={
                "restarts": s.restarts,
                "revenue_weight_alpha": alpha,
                "greenup_years": s.greenup_years,
                "reference_revenue_yuan": round(r_ref, 1),
            },
        )

    def _reference_revenue(self) -> float:
        """乐观参考收益（归一化用）：皆伐小班最佳年份收益 + 限额封顶。"""
        s = self.settings
        total = 0.0
        for c in self.compartments:
            if not self.clearcut_eligible[c.id]:
                continue
            sp = self.catalog[c.species]
            best = 0.0
            for yi, age in enumerate(self.ages[c.id]):
                if age >= sp.rotation_age:
                    vol = self.vol_undisturbed[c.id][yi]
                    best = max(best, vol * sp.price_yuan_per_m3)
            total += best
        cap = self.H * s.annual_quota_m3 * max(
            sp.price_yuan_per_m3 for sp in self.catalog.values()
        )
        return max(total, cap * 0.5)

    # ------------------------------------------------------------------ 绿带判定
    def _greenup_ok(self, cid: str, year: int, assigned: dict[str, int]) -> bool:
        c = self.by_id[cid]
        for nid in c.neighbors:
            ny = assigned.get(nid)
            if ny is not None and abs(ny - year) <= self.settings.greenup_years:
                return False
        return True

    # ------------------------------------------------------------ GRASP 构造
    def _greedy_construct(self) -> dict[str, int]:
        """随机构造一个满足绿带约束的皆伐年份安排（限额在 simulate 阶段校验）。"""
        s = self.settings
        assigned: dict[str, int] = {}
        ids = [c.id for c in self.compartments if self.clearcut_eligible[c.id]]
        # 优先级：单位面积价值高 + 临近主伐龄的先排，加入随机抖动
        def priority(cid: str) -> float:
            c = self.by_id[cid]
            sp = self.catalog[c.species]
            age_factor = min(2.0, c.age / sp.rotation_age)
            base = sp.price_yuan_per_m3 * age_factor * c.area_ha
            return base * self.rng.uniform(0.75, 1.25)

        ids.sort(key=priority, reverse=True)
        # 年限额的粗略容量估计（按蓄积），避免构造阶段把限额全挤在一年
        planned_vol = [0.0] * self.H
        for cid in ids:
            c = self.by_id[cid]
            sp = self.catalog[c.species]
            options: list[tuple[float, int]] = []
            for yi, age in enumerate(self.ages[cid]):
                year = yi + 1
                if age < sp.rotation_age:
                    continue
                if not self._greenup_ok(cid, year, assigned):
                    continue
                vol = self.vol_undisturbed[cid][yi]
                if planned_vol[yi] + vol > s.annual_quota_m3 * 1.15:
                    continue
                # 越早且越空闲的年份越好，加抖动；alpha 越小，年份负载（平稳）权重越大
                load_penalty = planned_vol[yi] / s.annual_quota_m3
                score = (
                    self.rng.uniform(0.9, 1.1)
                    - (0.05 + 0.30 * (1.0 - s.revenue_weight)) * load_penalty
                    - (0.005 + 0.02 * s.revenue_weight) * year
                )
                options.append((score, year))
            if options:
                options.sort(reverse=True)
                year = options[0][1]
                assigned[cid] = year
                yi = year - 1
                planned_vol[yi] += self.vol_undisturbed[cid][yi]
        return assigned

    # ------------------------------------------------------------ 局部搜索
    def _local_search(self, start: dict[str, int]) -> dict[str, int]:
        """最陡下降：每轮在 4 类邻域中评估全部候选，只接受累计的最佳改进。"""
        s = self.settings
        current = dict(start)
        current_res = self.simulate(current)
        best_plan = current
        best_penalized = current_res.score - 5.0 * len(current_res.violations)
        eligible_ids = [c.id for c in self.compartments if self.clearcut_eligible[c.id]]

        def evaluate(trial: dict[str, int]) -> float:
            res = self.simulate(trial)
            return res.score - 5.0 * len(res.violations)

        def greenup_ok_except(cid: str, year: int, plan: dict[str, int]) -> bool:
            c = self.by_id[cid]
            for nid in c.neighbors:
                ny = plan.get(nid)
                if ny is not None and abs(ny - year) <= s.greenup_years:
                    return False
            return True

        for _pass in range(2):
            improved_plan: dict[str, int] | None = None
            improved_val = best_penalized
            # 邻域 1：移动皆伐年份
            for cid in eligible_ids:
                if cid not in current:
                    continue
                old_year = current[cid]
                for year in range(1, self.H + 1):
                    if year == old_year:
                        continue
                    trial = dict(current)
                    trial[cid] = year
                    if not greenup_ok_except(cid, year, trial):
                        continue
                    val = evaluate(trial)
                    if val > improved_val + 1e-9:
                        improved_val, improved_plan = val, trial
            # 邻域 2：插入新皆伐
            for cid in eligible_ids:
                if cid in current:
                    continue
                for year in range(1, self.H + 1):
                    if not greenup_ok_except(cid, year, current):
                        continue
                    trial = dict(current)
                    trial[cid] = year
                    val = evaluate(trial)
                    if val > improved_val + 1e-9:
                        improved_val, improved_plan = val, trial
            # 邻域 3：剔除一个皆伐（修复违约/释放限额）
            for cid in list(current):
                trial = {k: v for k, v in current.items() if k != cid}
                val = evaluate(trial)
                if val > improved_val + 1e-9:
                    improved_val, improved_plan = val, trial
            # 邻域 4：成对交换皆伐年份
            ids_in = list(current)
            for i in range(len(ids_in)):
                for j in range(i + 1, len(ids_in)):
                    a, b = ids_in[i], ids_in[j]
                    trial = dict(current)
                    trial[a], trial[b] = current[b], current[a]
                    if not greenup_ok_except(a, trial[a], trial):
                        continue
                    if not greenup_ok_except(b, trial[b], trial):
                        continue
                    val = evaluate(trial)
                    if val > improved_val + 1e-9:
                        improved_val, improved_plan = val, trial
            if improved_plan is None:
                break
            current = dict(improved_plan)
            best_penalized, best_plan = improved_val, dict(improved_plan)
        return best_plan

    def solve(self) -> PlanResult:
        """多起点 GRASP + 局部搜索，返回得分最高的方案。"""
        best: PlanResult | None = None
        best_plan: dict[str, int] = {}
        for r in range(max(1, self.settings.restarts)):
            self.rng = random.Random(self.settings.rng_seed + r * 7919)
            construct = self._greedy_construct()
            plan = self._local_search(construct)
            res = self.simulate(plan)
            if best is None or res.score > best.score or (
                res.score == best.score and len(res.violations) < len(best.violations)
            ):
                best, best_plan = res, plan
        assert best is not None
        best.solver_meta["restarts_completed"] = max(1, self.settings.restarts)
        best.solver_meta["clearcut_compartments"] = sorted(best_plan)
        return best
