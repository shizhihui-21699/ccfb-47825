"""树种参数表与林分生长模型。

生长模型采用 Chapman-Richards 形曲线：

    V_ha(age) = theta * (1 - exp(-k * age)) ** p          （立方米/公顷）

每个小班的理论曲线按其录入的 (当前林龄, 当前蓄积) 做一次等比例标定，
保证规划基准年（age=当前林龄）模型值与技术员录入蓄积完全一致。
皆伐后萌生/更新林分按未标定的树种通用曲线（从 age=0 起）重新生长。
"""

from __future__ import annotations

import json
from pathlib import Path

from .models import Compartment, GrowthParams, SpeciesParams

_DATA_DIR = Path(__file__).with_name("data")


def load_species_catalog(path: str | Path | None = None) -> dict[str, SpeciesParams]:
    """加载树种参数表，返回 {树种名: SpeciesParams}。"""
    p = Path(path) if path else _DATA_DIR / "species.json"
    with p.open("r", encoding="utf-8") as f:
        raw = json.load(f)
    catalog: dict[str, SpeciesParams] = {}
    for item in raw:
        g = item["growth"]
        catalog[item["species"]] = SpeciesParams(
            species=item["species"],
            rotation_age=int(item["rotation_age"]),
            maturity_age=int(item["maturity_age"]),
            thinning_min_age=int(item["thinning_min_age"]),
            price_yuan_per_m3=float(item["price_yuan_per_m3"]),
            growth=GrowthParams(
                theta_m3_per_ha=float(g["theta_m3_per_ha"]),
                k=float(g["k"]),
                p=float(g["p"]),
            ),
        )
    return catalog


class GrowthModel:
    """按树种曲线 + 小班标定系数推算任意林龄的单位面积蓄积。"""

    def __init__(self, catalog: dict[str, SpeciesParams]):
        self.catalog = catalog

    @staticmethod
    def _curve(g: GrowthParams, age: int) -> float:
        if age <= 0:
            return 0.0
        return g.theta_m3_per_ha * (1.0 - pow(2.718281828459045, -g.k * age)) ** g.p

    def calibration_factor(self, c: Compartment) -> float:
        """标定系数 = 录入单位面积蓄积 / 当前林龄理论单位面积蓄积。"""
        sp = self.catalog[c.species]
        theoretical = self._curve(sp.growth, c.age)
        if theoretical <= 0:
            # 林龄过小理论值接近 0 时不做标定，直接采用通用曲线
            return 1.0
        current_per_ha = c.volume_m3 / c.area_ha
        return current_per_ha / theoretical

    def volume_per_ha(self, species: str, age: int, calib: float = 1.0) -> float:
        sp = self.catalog[species]
        return calib * self._curve(sp.growth, age)

    def stand_volume(
        self,
        c: Compartment,
        years_from_now: int,
        calib: float | None = None,
        reset_age: int | None = None,
    ) -> float:
        """推算规划年（years_from_now=0 为基准年）的小班活立木蓄积。

        reset_age 不为 None 时，表示该小班在基准年后经过皆伐更新，
        当前按更新后林龄 reset_age 的通用（未标定）曲线计算。
        """
        if reset_age is not None:
            return self.volume_per_ha(c.species, max(0, reset_age), 1.0) * c.area_ha
        if calib is None:
            calib = self.calibration_factor(c)
        return self.volume_per_ha(c.species, c.age + years_from_now, calib) * c.area_ha
