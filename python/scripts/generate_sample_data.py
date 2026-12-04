"""虚构示例林场数据生成器（确定性随机，可复现）。

生成 6 行 × 8 列共 48 个小班：
* 四邻接网格（东西南北），自动构造双向 neighbors；
* 中部一条“河谷”为水源保护带（只能择伐）；
* 西北片区为陡坡（>25°，只能择伐）；
* 树种、林龄、面积、蓄积按树种生长曲线标定后加噪声生成；
* 输出可直接作为 forest_cli.py solve 请求体的 JSON。
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from forest_optimizer.growth import GrowthModel, load_species_catalog

ROWS = 6
COLS = 8
SPECIES_CYCLE = ["杉木", "马尾松", "阔叶树", "桉树"]


def generate(seed: int = 20261205) -> dict:
    rng = random.Random(seed)
    catalog = load_species_catalog()
    growth = GrowthModel(catalog)
    compartments = []

    for r in range(ROWS):
        for c in range(COLS):
            cid = f"XB-{r + 1:02d}-{c + 1:02d}"
            species = SPECIES_CYCLE[(r * COLS + c + rng.randrange(2)) % len(SPECIES_CYCLE)]
            sp = catalog[species]
            # 林龄：覆盖幼龄到过熟，桉树轮伐短单独给区间
            if species == "桉树":
                age = rng.randint(2, 11)
            else:
                age = rng.randint(8, int(sp.rotation_age * 1.5))
            area = round(rng.uniform(4.0, 12.0), 1)
            # 水源保护带：第 4 行（0-based r==3）整行
            is_water = (r == 3)
            # 陡坡：左上 2x3 片区
            is_steep_zone = (r <= 1 and c <= 2)
            if is_water:
                slope = round(rng.uniform(8.0, 20.0), 1)
            elif is_steep_zone:
                slope = round(rng.uniform(27.0, 36.0), 1)
            else:
                slope = round(rng.uniform(6.0, 24.0), 1)
            # 蓄积：理论曲线 × 面积 × 立地噪声（0.75~1.2）
            per_ha = growth.volume_per_ha(species, age, 1.0)
            volume = round(per_ha * area * rng.uniform(0.75, 1.2), 1)
            neighbors = []
            if r > 0:
                neighbors.append(f"XB-{r:02d}-{c + 1:02d}")
            if r < ROWS - 1:
                neighbors.append(f"XB-{r + 2:02d}-{c + 1:02d}")
            if c > 0:
                neighbors.append(f"XB-{r + 1:02d}-{c:02d}")
            if c < COLS - 1:
                neighbors.append(f"XB-{r + 1:02d}-{c + 2:02d}")
            compartments.append(
                {
                    "id": cid,
                    "species": species,
                    "age": age,
                    "area_ha": area,
                    "volume_m3": volume,
                    "slope_deg": slope,
                    "is_water_protection": is_water,
                    "neighbors": neighbors,
                }
            )

    total = sum(c["volume_m3"] for c in compartments)
    # 年限额取总蓄积的约 1/12，使十年总量适度偏紧、约束真正起作用
    quota = round(total / 12.0 / 100.0) * 100.0
    return {
        "compartments": compartments,
        "settings": {
            "horizon_years": 10,
            "annual_quota_m3": quota,
            "steep_slope_deg": 25.0,
            "greenup_years": 4,
            "revenue_weight": 0.5,
            "stability_tolerance": None,
            "restarts": 3,
            "rng_seed": seed,
        },
        "_meta": {
            "rows": ROWS,
            "cols": COLS,
            "compartment_count": len(compartments),
            "total_volume_m3": round(total, 1),
            "water_protection_count": sum(1 for c in compartments if c["is_water_protection"]),
            "steep_count": sum(1 for c in compartments if c["slope_deg"] > 25.0),
            "clearcut_eligible_count": sum(
                1
                for c in compartments
                if not c["is_water_protection"] and c["slope_deg"] <= 25.0
            ),
        },
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="生成虚构林场示例数据")
    ap.add_argument("--seed", type=int, default=20261205)
    ap.add_argument("--out", type=str, default=None)
    args = ap.parse_args()
    payload = generate(args.seed)
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
        print(f"已写入 {args.out}（{payload['_meta']['compartment_count']} 个小班，"
              f"年限额 {payload['settings']['annual_quota_m3']:.0f}m³）")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
