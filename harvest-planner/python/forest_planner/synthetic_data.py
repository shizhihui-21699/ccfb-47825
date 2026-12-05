"""生成虚构的「青川林场」采伐规划数据。

数据完全虚构：24 个小班（6 列 × 4 行网格 + 少量不规则邻接），
包含杉木 / 马尾松 / 栎类三个树种，覆盖幼龄、中龄、近熟、成熟、过熟林，
并设置沿河水源保护带与北山陡坡集群，用来压测全部约束。

运行：
    python -m forest_planner.synthetic_data --out ../../data/forest_farm.json
"""
from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

from .model import SpeciesParams

SEED = 20261206
COLS, ROWS = 6, 4

SPECIES_TABLE: dict[str, SpeciesParams] = {
    "杉木": SpeciesParams(
        key="杉木", name="杉木（人工用材林）", main_age=26, closure_years=5, mai_peak=11.0,
        price_clearcut=1150, price_selective=980, price_thinning=520,
        cost_logging_clearcut=165, cost_logging_selective=225, cost_logging_thinning=145,
        regen_cost_per_ha=2600,
    ),
    "马尾松": SpeciesParams(
        key="马尾松", name="马尾松（人工/天然）", main_age=31, closure_years=6, mai_peak=8.6,
        price_clearcut=920, price_selective=790, price_thinning=430,
        cost_logging_clearcut=175, cost_logging_selective=235, cost_logging_thinning=150,
        regen_cost_per_ha=2200,
    ),
    "栎类": SpeciesParams(
        key="栎类", name="栎类（天然阔叶）", main_age=41, closure_years=8, mai_peak=5.2,
        price_clearcut=780, price_selective=720, price_thinning=380,
        cost_logging_clearcut=200, cost_logging_selective=250, cost_logging_thinning=160,
        regen_cost_per_ha=1800,
    ),
}


def yield_volume_per_ha(species: str, age: int) -> float:
    """虚构的树种蓄积收获曲线 m³/ha（Schumacher 型，数量级参考南方林区）。"""
    a = max(age, 0)
    if species == "杉木":
        return 262.0 * (1.0 - __import__("math").exp(-0.075 * a)) ** 1.6
    if species == "马尾松":
        return 212.0 * (1.0 - __import__("math").exp(-0.060 * a)) ** 1.5
    return 172.0 * (1.0 - __import__("math").exp(-0.045 * a)) ** 1.4  # 栎类


def _coord_id(c: int, r: int) -> str:
    return f"XB-{r * COLS + c + 1:02d}"


def build_farm() -> dict:
    rng = random.Random(SEED)

    # 特殊立地区域（网格坐标）
    water_cells = {(c, ROWS - 1) for c in range(COLS)}          # 南缘沿河水源保护带（6 个）
    steep_cells = {(0, 0), (1, 0), (2, 0), (3, 0), (0, 1)}      # 北山陡坡集群（5 个）

    # 额外的不规则边界邻接（GIS 勾绘中共享边界的非正网格相邻）
    extra_edges = [
        ("XB-03", "XB-08"),  # 北坡沟谷边界
        ("XB-10", "XB-15"),  # 林班界交错
        ("XB-18", "XB-23"),  # 沿河折线边界
    ]

    cells = [(c, r) for r in range(ROWS) for c in range(COLS)]
    stands: list[dict] = []
    adjacency: dict[str, set[str]] = {_coord_id(c, r): set() for c, r in cells}

    # 网格边（共享边界）
    for c, r in cells:
        sid = _coord_id(c, r)
        if c + 1 < COLS:
            nxt = _coord_id(c + 1, r)
            adjacency[sid].add(nxt)
            adjacency[nxt].add(sid)
        if r + 1 < ROWS:
            nxt = _coord_id(c, r + 1)
            adjacency[sid].add(nxt)
            adjacency[nxt].add(sid)
    for a, b in extra_edges:
        adjacency[a].add(b)
        adjacency[b].add(a)

    young_force = {"XB-05", "XB-12", "XB-19", "XB-21"}  # 刻意保留的幼龄林

    for c, r in cells:
        sid = _coord_id(c, r)
        is_water = (c, r) in water_cells
        is_steep = (c, r) in steep_cells

        # 树种与立地相关
        if is_steep:
            species = rng.choices(["马尾松", "栎类"], weights=[0.65, 0.35])[0]
        elif is_water:
            species = rng.choices(["栎类", "杉木", "马尾松"], weights=[0.5, 0.35, 0.15])[0]
        else:
            species = rng.choices(["杉木", "马尾松", "栎类"], weights=[0.55, 0.25, 0.20])[0]
        sp = SPECIES_TABLE[species]

        # 林龄：围绕主伐龄分布，保证有幼/中/近/成/过熟各色小班
        if sid in young_force:
            age = rng.randint(8, 17)
        else:
            age = int(rng.uniform(sp.main_age * 0.62, sp.main_age * 1.16))
            age = max(age, 6)

        area = round(rng.uniform(18.0, 52.0), 1)
        v_ha = yield_volume_per_ha(species, age) * rng.uniform(0.88, 1.12)
        volume = round(area * v_ha, 1)

        if is_steep:
            slope = round(rng.uniform(25.6, 37.0), 1)
        elif is_water:
            slope = round(rng.uniform(8.0, 21.0), 1)
        else:
            slope = round(rng.uniform(6.0, 22.0), 1)

        zone = "水源保护带" if is_water else ("陡坡地" if is_steep else "一般用材林地")
        stands.append({
            "id": sid,
            "name": f"青川林场{sid}号小班（{zone}）",
            "species": species,
            "age": age,
            "area_ha": area,
            "volume_m3": volume,
            "slope_deg": slope,
            "water_protection": is_water,
            "adjacent": sorted(adjacency[sid]),
        })

    total_volume = sum(s["volume_m3"] for s in stands)
    total_area = sum(s["area_ha"] for s in stands)

    farm = {
        "farm_name": "青川林场（虚构演示数据）",
        "base_year": 2026,
        "horizon_years": 10,
        # 年度采伐限额：约为全场年生长量的 1.1 倍，留出权衡空间
        "annual_quota_m3": 11000.0,
        "steep_slope_deg": 25.0,
        "min_stock_ratio": 0.0,
        # 平稳方案也必须维持基本采伐强度：十年总采伐 ≥ 限额总量的 50%
        "min_total_harvest_ratio": 0.5,
        "pareto_points": 7,
        "solver_time_limit_s": 30.0,
        "species": {k: v.to_dict() for k, v in SPECIES_TABLE.items()},
        "stands": stands,
        # 以下为生成器附带的元信息，优化器会忽略未知字段
        "_meta": {
            "seed": SEED,
            "total_area_ha": round(total_area, 1),
            "total_volume_m3": round(total_volume, 1),
            "water_stands": sorted(sid for sid, cell in
                                   ((_coord_id(c, r), (c, r)) for c, r in cells) if cell in water_cells),
            "steep_stands": sorted(_coord_id(c, r) for c, r in steep_cells),
            "note": "全部数据为虚构，仅用于采伐作业设计优化演示",
        },
    }
    return farm


def main() -> None:
    parser = argparse.ArgumentParser(description="生成虚构青川林场数据")
    parser.add_argument("--out", default=None, help="输出 JSON 路径（默认 data/forest_farm.json）")
    args = parser.parse_args()

    out = Path(args.out) if args.out else Path(__file__).resolve().parents[2] / "data" / "forest_farm.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    farm = build_farm()
    out.write_text(json.dumps(farm, ensure_ascii=False, indent=2), encoding="utf-8")

    meta = farm["_meta"]
    print(f"已写出 {out}")
    print(f"小班 {len(farm['stands'])} 个，总面积 {meta['total_area_ha']} ha，"
          f"现状蓄积 {meta['total_volume_m3']} m³")
    print(f"水源保护带: {meta['water_stands']}")
    print(f"陡坡地: {meta['steep_stands']}")
    for s in farm["stands"]:
        flag = "水" if s["water_protection"] else ("陡" if s["slope_deg"] >= farm["steep_slope_deg"] else " ")
        print(f"  {s['id']} [{flag}] {s['species']:>3} 龄{s['age']:>2} "
              f"{s['area_ha']:>5.1f}ha 蓄{s['volume_m3']:>8.0f}m³ 坡{s['slope_deg']:>4.1f} "
              f"邻{len(s['adjacent'])}")


if __name__ == "__main__":
    main()
