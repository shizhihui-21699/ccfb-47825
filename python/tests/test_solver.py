"""求解器与校验器的约束正确性测试（纯标准库 unittest）。"""

from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from forest_optimizer.growth import GrowthModel, load_species_catalog
from forest_optimizer.io_utils import InputError, parse_compartments, parse_settings
from forest_optimizer.models import Compartment, Operation, PlanSettings
from forest_optimizer.solver import HarvestScheduler
from forest_optimizer.validator import ConstraintValidator

CATALOG = load_species_catalog()


def make_settings(**over) -> PlanSettings:
    base = dict(
        horizon_years=10,
        annual_quota_m3=1000.0,
        greenup_years=4,
        steep_slope_deg=25.0,
        restarts=2,
        rng_seed=42,
    )
    base.update(over)
    return PlanSettings(**base)


def comp(cid, species="杉木", age=30, area=5.0, volume=500.0, slope=15.0,
         water=False, neighbors=None) -> Compartment:
    return Compartment(
        id=cid, species=species, age=age, area_ha=area, volume_m3=volume,
        slope_deg=slope, is_water_protection=water, neighbors=list(neighbors or []),
    )


class GrowthTests(unittest.TestCase):
    def test_calibration_matches_recorded_volume(self):
        c = comp("A", age=20, volume=600.0, area=5.0)
        gm = GrowthModel(CATALOG)
        calib = gm.calibration_factor(c)
        # 基准年模型值必须与录入蓄积一致
        self.assertAlmostEqual(gm.stand_volume(c, 0, calib=calib), 600.0, places=4)

    def test_volume_increases_with_age(self):
        c = comp("A", age=15)
        gm = GrowthModel(CATALOG)
        calib = gm.calibration_factor(c)
        v1 = gm.stand_volume(c, 1, calib=calib)
        v5 = gm.stand_volume(c, 5, calib=calib)
        self.assertGreater(v5, v1)

    def test_reset_stand_grows_from_zero(self):
        c = comp("A")
        gm = GrowthModel(CATALOG)
        v0 = gm.stand_volume(c, 1, reset_age=0)
        v3 = gm.stand_volume(c, 4, reset_age=3)
        self.assertAlmostEqual(v0, 0.0, places=6)
        self.assertGreater(v3, 0.0)


class ConstraintTests(unittest.TestCase):
    def _solve_and_validate(self, comps, settings):
        sch = HarvestScheduler(comps, settings, CATALOG)
        res = sch.solve()
        violations = ConstraintValidator(comps, settings, CATALOG).validate(res.events)
        return res, violations

    def test_quota_never_exceeded(self):
        comps = [comp(f"A{i}", volume=800.0, age=30) for i in range(6)]
        settings = make_settings(annual_quota_m3=900.0)
        res, violations = self._solve_and_validate(comps, settings)
        for yi, v in enumerate(res.annual_profile):
            self.assertLessEqual(v, settings.annual_quota_m3 + 1e-6,
                                 f"第{yi+1}年超限额")
        self.assertEqual(violations, [])

    def test_steep_and_water_compartments_never_clearcut(self):
        comps = [
            comp("STEEP", slope=32.0, age=30, neighbors=["FLAT"]),
            comp("WATER", water=True, age=30, neighbors=["FLAT"]),
            comp("FLAT", slope=12.0, age=30),
        ]
        # 补双向邻接
        comps[2].neighbors = ["STEEP", "WATER"]
        settings = make_settings()
        res, _ = self._solve_and_validate(comps, settings)
        for e in res.events:
            if e.operation is Operation.CLEARCUT:
                self.assertNotIn(e.compartment_id, ("STEEP", "WATER"))

    def test_under_rotation_age_not_clearcut(self):
        # 杉木主伐龄 26，给一个 15 龄的平缓小班
        comps = [comp("YOUNG", age=15, volume=300.0)]
        settings = make_settings()
        res, violations = self._solve_and_validate(comps, settings)
        for e in res.events:
            if e.compartment_id == "YOUNG":
                self.assertNotEqual(e.operation, Operation.CLEARCUT)
        self.assertEqual(violations, [])

    def test_greenup_between_adjacent_clearcuts(self):
        # 两个相邻、皆伐准入、林龄足够的小班
        comps = [
            comp("N1", age=30, volume=400.0, neighbors=["N2"]),
            comp("N2", age=30, volume=400.0, neighbors=["N1"]),
        ]
        settings = make_settings(greenup_years=4, annual_quota_m3=2000.0)
        res, violations = self._solve_and_validate(comps, settings)
        cc = {e.compartment_id: e.year for e in res.events
              if e.operation is Operation.CLEARCUT}
        if "N1" in cc and "N2" in cc:
            self.assertGreater(abs(cc["N1"] - cc["N2"]), settings.greenup_years)
        self.assertEqual(violations, [])

    def test_partial_harvest_rest_interval(self):
        comps = [comp("P1", age=20, volume=600.0)]
        settings = make_settings(rest_years_partial=4)
        res, violations = self._solve_and_validate(comps, settings)
        years = sorted(e.year for e in res.events
                       if e.operation in (Operation.SELECTION, Operation.THINNING))
        for a, b in zip(years, years[1:]):
            self.assertGreaterEqual(b - a, settings.rest_years_partial)
        self.assertEqual(violations, [])

    def test_hard_stability_tolerance_reported_when_infeasible(self):
        # 极小限额 + 严格容差，构造不可行场景，校验器必须报告
        comps = [comp(f"B{i}", age=30, volume=900.0) for i in range(8)]
        settings = make_settings(annual_quota_m3=500.0, stability_tolerance=0.05)
        res, violations = self._solve_and_validate(comps, settings)
        # 求解器自身或独立校验器至少有一方报告稳定违约
        reported = set(res.violations) | set(violations)
        self.assertTrue(any("稳定" in v or "偏差" in v for v in reported),
                        f"未报告稳定约束违约: {reported}")

    def test_no_clearcut_twice_for_same_compartment(self):
        comps = [comp(f"C{i}", age=30, volume=700.0) for i in range(5)]
        settings = make_settings()
        res, violations = self._solve_and_validate(comps, settings)
        cc = [e.compartment_id for e in res.events if e.operation is Operation.CLEARCUT]
        self.assertEqual(len(cc), len(set(cc)))
        self.assertEqual(violations, [])


class InputValidationTests(unittest.TestCase):
    def test_unknown_species_rejected(self):
        payload = {
            "compartments": [{
                "id": "X", "species": "火星松", "age": 20, "area_ha": 5.0,
                "volume_m3": 300.0, "slope_deg": 10.0, "neighbors": [],
            }]
        }
        from forest_optimizer.io_utils import check_species
        comps = parse_compartments(payload)
        with self.assertRaises(InputError):
            check_species(comps, CATALOG)

    def test_duplicate_id_rejected(self):
        payload = {"compartments": [
            {"id": "X", "species": "杉木", "age": 20, "area_ha": 5.0,
             "volume_m3": 300.0, "slope_deg": 10.0},
            {"id": "X", "species": "杉木", "age": 20, "area_ha": 5.0,
             "volume_m3": 300.0, "slope_deg": 10.0},
        ]}
        with self.assertRaises(InputError):
            parse_compartments(payload)

    def test_non_reciprocal_neighbors_rejected(self):
        payload = {"compartments": [
            {"id": "A", "species": "杉木", "age": 20, "area_ha": 5.0,
             "volume_m3": 300.0, "slope_deg": 10.0, "neighbors": ["B"]},
            {"id": "B", "species": "杉木", "age": 20, "area_ha": 5.0,
             "volume_m3": 300.0, "slope_deg": 10.0, "neighbors": []},
        ]}
        with self.assertRaises(InputError):
            parse_compartments(payload)

    def test_unknown_settings_field_rejected(self):
        payload = {"settings": {"horizon_years": 10, "bogus": 1}}
        with self.assertRaises(InputError):
            parse_settings(payload)

    def test_bad_weight_rejected(self):
        # PlanSettings 直接构造抛 ValueError；经 parse_settings 会包装为 InputError
        with self.assertRaises(ValueError):
            PlanSettings(revenue_weight=1.5)
        with self.assertRaises(InputError):
            parse_settings({"settings": {"revenue_weight": 1.5}})


class DeterminismTests(unittest.TestCase):
    def test_same_seed_same_plan(self):
        comps = [comp(f"D{i}", age=28, volume=600.0) for i in range(6)]
        settings = make_settings(restarts=3, rng_seed=7)
        r1 = HarvestScheduler(comps, settings, CATALOG).solve()
        r2 = HarvestScheduler(comps, copy.deepcopy(settings), CATALOG).solve()
        self.assertEqual(
            [(e.compartment_id, e.year, e.operation.value) for e in r1.events],
            [(e.compartment_id, e.year, e.operation.value) for e in r2.events],
        )


class TradeoffCliTests(unittest.TestCase):
    def _payload(self, alphas):
        return {
            "compartments": [
                {
                    "id": "A", "species": "杉木", "age": 30, "area_ha": 5.0,
                    "volume_m3": 500.0, "slope_deg": 15.0, "neighbors": [],
                }
            ],
            "settings": {"restarts": 1, "tradeoff_alphas": alphas},
        }

    def test_custom_alphas_are_used(self):
        from forest_optimizer.tradeoff import run_tradeoff
        from forest_cli import cmd_tradeoff
        result = cmd_tradeoff(self._payload([0.1, 0.9]), CATALOG)
        self.assertEqual([p["alpha"] for p in result["tradeoff_points"]], [0.1, 0.9])

    def test_out_of_range_alpha_rejected(self):
        from forest_cli import cmd_tradeoff
        from forest_optimizer.io_utils import InputError as IE
        with self.assertRaises(IE):
            cmd_tradeoff(self._payload([0.5, 1.5]), CATALOG)

    def test_non_numeric_alpha_rejected(self):
        from forest_cli import cmd_tradeoff
        from forest_optimizer.io_utils import InputError as IE
        with self.assertRaises(IE):
            cmd_tradeoff(self._payload([0.5, "高"]), CATALOG)

    def test_pareto_front_subset_of_points(self):
        from forest_cli import cmd_tradeoff
        result = cmd_tradeoff(self._payload([0.0, 0.5, 1.0]), CATALOG)
        alphas = {p["alpha"] for p in result["tradeoff_points"]}
        self.assertTrue(set(result["pareto_front_alphas"]).issubset(alphas))


if __name__ == "__main__":
    unittest.main(verbosity=2)
