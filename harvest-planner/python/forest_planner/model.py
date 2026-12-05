"""采伐作业设计优化模块 —— 数据契约。

所有 JSON 字段统一使用 snake_case，C# 服务的 DTO 用
[JsonPropertyName("snake_case")] 与之对应。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


def _pick(d: dict[str, Any], *keys: str, default: Any = None) -> Any:
    """兼容 snake_case / camelCase 两种键名。"""
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    camel = keys[0].split("_")[0] + "".join(p.capitalize() for p in keys[0].split("_")[1:])
    if camel in d and d[camel] is not None:
        return d[camel]
    return default


@dataclass(frozen=True)
class SpeciesParams:
    """树种经营参数（数值均为虚构的规划用参数）。"""

    key: str
    name: str
    main_age: int                 # 主伐年龄（年）
    closure_years: int             # 皆伐后更新造林达到郁闭所需年数 -> 相邻小班等待期
    mai_peak: float               # 峰值连年生长量 m³/ha/年
    price_clearcut: float         # 皆伐木材出厂单价 元/m³
    price_selective: float         # 择伐木材单价 元/m³
    price_thinning: float          # 间伐小径材单价 元/m³
    cost_logging_clearcut: float  # 皆伐采运成本 元/m³
    cost_logging_selective: float
    cost_logging_thinning: float
    regen_cost_per_ha: float      # 皆伐后更新造林成本 元/ha

    @property
    def margin_clearcut(self) -> float:
        return self.price_clearcut - self.cost_logging_clearcut

    @property
    def margin_selective(self) -> float:
        return self.price_selective - self.cost_logging_selective

    @property
    def margin_thinning(self) -> float:
        return self.price_thinning - self.cost_logging_thinning

    @classmethod
    def from_dict(cls, key: str, d: dict[str, Any]) -> "SpeciesParams":
        return cls(
            key=key,
            name=_pick(d, "name", default=key),
            main_age=int(_pick(d, "main_age", "mainAge", default=26)),
            closure_years=int(_pick(d, "closure_years", "closureYears", default=5)),
            mai_peak=float(_pick(d, "mai_peak", "maiPeak", default=8.0)),
            price_clearcut=float(_pick(d, "price_clearcut", "priceClearcut", default=1000)),
            price_selective=float(_pick(d, "price_selective", "priceSelective", default=800)),
            price_thinning=float(_pick(d, "price_thinning", "priceThinning", default=480)),
            cost_logging_clearcut=float(_pick(d, "cost_logging_clearcut", "costLoggingClearcut", default=170)),
            cost_logging_selective=float(_pick(d, "cost_logging_selective", "costLoggingSelective", default=230)),
            cost_logging_thinning=float(_pick(d, "cost_logging_thinning", "costLoggingThinning", default=150)),
            regen_cost_per_ha=float(_pick(d, "regen_cost_per_ha", "regenCostPerHa", default=2400)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "name": self.name,
            "main_age": self.main_age,
            "closure_years": self.closure_years,
            "mai_peak": self.mai_peak,
            "price_clearcut": self.price_clearcut,
            "price_selective": self.price_selective,
            "price_thinning": self.price_thinning,
            "cost_logging_clearcut": self.cost_logging_clearcut,
            "cost_logging_selective": self.cost_logging_selective,
            "cost_logging_thinning": self.cost_logging_thinning,
            "regen_cost_per_ha": self.regen_cost_per_ha,
        }


@dataclass
class Stand:
    """小班（forest compartment / sub-compartment）。"""

    id: str
    species: str
    age: int                 # 基准年（2026）林龄
    area_ha: float           # 面积 ha
    volume_m3: float         # 现状蓄积 m³（全小班）
    slope_deg: float         # 平均坡度（度）
    water_protection: bool   # 是否位于水源保护带
    adjacent: list[str] = field(default_factory=list)
    name: str = ""

    @property
    def is_steep(self) -> bool:
        # 阈值在请求里，这里仅作无阈值的原始判断由调用方传 threshold
        return False

    def restricted_by_site(self, steep_threshold_deg: float) -> bool:
        """陡坡或水源保护带 -> 只允许择伐/抚育，不允许皆伐。"""
        return self.slope_deg >= steep_threshold_deg or self.water_protection

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Stand":
        adj = _pick(d, "adjacent", "neighbors", default=[]) or []
        return cls(
            id=str(_pick(d, "id", "standId", default="")),
            species=str(_pick(d, "species", default="杉木")),
            age=int(_pick(d, "age", default=20)),
            area_ha=float(_pick(d, "area_ha", "areaHa", "area", default=30.0)),
            volume_m3=float(_pick(d, "volume_m3", "volumeM3", "volume", default=0.0)),
            slope_deg=float(_pick(d, "slope_deg", "slopeDeg", "slope", default=12.0)),
            water_protection=bool(_pick(d, "water_protection", "waterProtection", default=False)),
            adjacent=[str(x) for x in adj],
            name=str(_pick(d, "name", default="")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "species": self.species,
            "age": self.age,
            "area_ha": round(self.area_ha, 2),
            "volume_m3": round(self.volume_m3, 1),
            "slope_deg": round(self.slope_deg, 1),
            "water_protection": self.water_protection,
            "adjacent": list(self.adjacent),
        }


@dataclass
class PlanRequest:
    """优化请求：林场参数 + 小班录入数据 + 求解偏好。"""

    stands: list[Stand]
    species: dict[str, SpeciesParams]
    farm_name: str = "青川林场（虚构数据）"
    base_year: int = 2026
    horizon_years: int = 10
    annual_quota_m3: float = 11000.0
    steep_slope_deg: float = 25.0
    mode: str = "balanced"          # profit | balanced | stable | custom
    epsilon_churn_m3: float | None = None  # custom 模式下的年波动上限
    min_stock_ratio: float = 0.0    # 年末总蓄积不得低于期初的比例（0=不设硬底线）
    min_total_harvest_ratio: float = 0.0  # 十年总采伐 ≥ 该比例 × 限额总量（防止平稳解退化为不经营）
    pareto_points: int = 7
    solver_time_limit_s: float = 30.0

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "PlanRequest":
        species_raw = _pick(d, "species", "speciesParams", default={}) or {}
        species = {
            k: SpeciesParams.from_dict(k, v) if isinstance(v, dict) else SpeciesParams(key=k, name=k)
            for k, v in species_raw.items()
        }
        stands_raw = _pick(d, "stands", "compartments", default=[]) or []
        stands = [Stand.from_dict(s) for s in stands_raw]
        mode = str(_pick(d, "mode", default="balanced")).lower()
        eps = _pick(d, "epsilon_churn_m3", "epsilonChurnM3", "epsilon", default=None)
        return cls(
            stands=stands,
            species=species,
            farm_name=str(_pick(d, "farm_name", "farmName", default="青川林场（虚构数据）")),
            base_year=int(_pick(d, "base_year", "baseYear", default=2026)),
            horizon_years=int(_pick(d, "horizon_years", "horizonYears", default=10)),
            annual_quota_m3=float(_pick(d, "annual_quota_m3", "annualQuotaM3", "quota", default=11000.0)),
            steep_slope_deg=float(_pick(d, "steep_slope_deg", "steepSlopeDeg", default=25.0)),
            mode=mode,
            epsilon_churn_m3=(float(eps) if eps is not None else None),
            min_stock_ratio=float(_pick(d, "min_stock_ratio", "minStockRatio", default=0.0) or 0.0),
            min_total_harvest_ratio=float(_pick(d, "min_total_harvest_ratio", "minTotalHarvestRatio", default=0.0) or 0.0),
            pareto_points=int(_pick(d, "pareto_points", "paretoPoints", default=7)),
            solver_time_limit_s=float(_pick(d, "solver_time_limit_s", "solverTimeLimitS", default=30.0)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "farm_name": self.farm_name,
            "base_year": self.base_year,
            "horizon_years": self.horizon_years,
            "annual_quota_m3": self.annual_quota_m3,
            "steep_slope_deg": self.steep_slope_deg,
            "mode": self.mode,
            "epsilon_churn_m3": self.epsilon_churn_m3,
            "min_stock_ratio": self.min_stock_ratio,
            "min_total_harvest_ratio": self.min_total_harvest_ratio,
            "pareto_points": self.pareto_points,
            "species": {k: v.to_dict() for k, v in self.species.items()},
            "stands": [s.to_dict() for s in self.stands],
        }


def load_request(path: str) -> PlanRequest:
    import json
    with open(path, "r", encoding="utf-8") as f:
        return PlanRequest.from_dict(json.load(f))


def validate_inputs(req: PlanRequest) -> list[str]:
    """对录入数据做基本校验，返回错误列表（空=通过）。"""
    errors: list[str] = []
    if not req.stands:
        errors.append("小班列表为空")
    ids = {s.id for s in req.stands}
    if len(ids) != len(req.stands):
        errors.append("存在重复的小班 ID")
    for s in req.stands:
        if s.species not in req.species:
            errors.append(f"小班 {s.id} 的树种 '{s.species}' 没有对应的树种参数")
        if s.area_ha <= 0:
            errors.append(f"小班 {s.id} 面积必须为正")
        if s.volume_m3 <= 0:
            errors.append(f"小班 {s.id} 蓄积必须为正")
        if s.age < 0:
            errors.append(f"小班 {s.id} 林龄不能为负")
        for n in s.adjacent:
            if n not in ids:
                errors.append(f"小班 {s.id} 的邻接小班 {n} 不存在")
            if n == s.id:
                errors.append(f"小班 {s.id} 不能与自身相邻")
    if req.horizon_years <= 0 or req.horizon_years > 30:
        errors.append("规划期年数应在 1..30 之间")
    if req.annual_quota_m3 <= 0:
        errors.append("年度采伐限额必须为正")
    return errors
