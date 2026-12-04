"""数据模型：树种参数、小班、规划设置、采伐事件。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Operation(str, Enum):
    """采伐类型。"""

    CLEARCUT = "clearcut"          # 主伐（皆伐）
    SELECTION = "selection"        # 择伐
    THINNING = "thinning"          # 抚育间伐


@dataclass(frozen=True)
class GrowthParams:
    """Chapman-Richards 单木材积曲线参数：V_ha(age) = theta * (1 - exp(-k*age))^p。"""

    theta_m3_per_ha: float
    k: float
    p: float


@dataclass(frozen=True)
class SpeciesParams:
    """树种经济与生长参数。"""

    species: str
    rotation_age: int                  # 主伐龄（龄级口径），未到此龄不得皆伐
    maturity_age: int                  # 成熟龄（择伐要求达到成熟）
    thinning_min_age: int              # 抚育间伐最小林龄
    price_yuan_per_m3: float           # 出材单价（元/立方米）
    growth: GrowthParams


@dataclass
class Compartment:
    """一个小班（作业小班）。"""

    id: str
    species: str
    age: int                           # 当前林龄（规划基准年）
    area_ha: float                     # 面积（公顷）
    volume_m3: float                   # 当前活立木蓄积（立方米）
    slope_deg: float                   # 坡度（度）
    is_water_protection: bool = False  # 是否位于水源保护带
    neighbors: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.area_ha <= 0:
            raise ValueError(f"小班 {self.id} 面积必须为正数")
        if self.volume_m3 < 0:
            raise ValueError(f"小班 {self.id} 蓄积不能为负")
        if self.age < 0:
            raise ValueError(f"小班 {self.id} 林龄不能为负")


@dataclass
class PlanSettings:
    """规划参数与经营规则参数（均可由调用方覆盖）。"""

    horizon_years: int = 10                  # 规划期
    annual_quota_m3: float = 12000.0         # 上级下达的年度采伐限额（蓄积口径，硬约束）
    steep_slope_deg: float = 25.0            # 坡度阈值：超过只能择伐
    greenup_years: int = 4                   # 皆伐后更新造林郁闭所需年数（相邻小班的等待期）
    stability_tolerance: float | None = None # 年际采伐量相对均值允许偏差（如 0.15 表示 ±15%），None 表示仅软惩罚
    revenue_weight: float = 0.5              # 目标权重 alpha：1=只看总收益，0=只看蓄积平稳
    thinning_intensity: float = 0.20         # 抚育间伐强度（占当时蓄积比例）
    selection_intensity: float = 0.25        # 择伐强度（占当时蓄积比例）
    thinning_revenue_ratio: float = 0.75     # 间伐材出材单价折算系数
    selection_revenue_ratio: float = 0.90    # 择伐材出材单价折算系数
    rest_years_partial: int = 4              # 同一小班两次部分采伐（择伐/间伐）最小间隔
    restarts: int = 5                        # 多起点搜索次数
    rng_seed: int = 20261205                 # 确定性随机种子

    def __post_init__(self) -> None:
        if not 1 <= self.horizon_years <= 30:
            raise ValueError("规划期应在 1~30 年之间")
        if self.annual_quota_m3 <= 0:
            raise ValueError("年度限额必须为正数")
        if not 0.0 <= self.revenue_weight <= 1.0:
            raise ValueError("收益权重 revenue_weight 应在 [0,1] 区间")
        if not 0.0 < self.thinning_intensity < 1.0:
            raise ValueError("间伐强度应在 (0,1) 区间")
        if not 0.0 < self.selection_intensity < 1.0:
            raise ValueError("择伐强度应在 (0,1) 区间")


@dataclass
class HarvestEvent:
    """一次排定的采伐作业。"""

    compartment_id: str
    year: int                  # 规划年，1..horizon
    operation: Operation
    age_at_harvest: int
    harvest_volume_m3: float
    revenue_yuan: float
    remaining_volume_m3: float

    def to_dict(self) -> dict:
        return {
            "compartment_id": self.compartment_id,
            "year": self.year,
            "operation": self.operation.value,
            "age_at_harvest": self.age_at_harvest,
            "harvest_volume_m3": round(self.harvest_volume_m3, 2),
            "revenue_yuan": round(self.revenue_yuan, 1),
            "remaining_volume_m3": round(self.remaining_volume_m3, 2),
        }
