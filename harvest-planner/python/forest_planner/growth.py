"""林分生长 / 收益模拟与小班级备选经营路径生成。

建模思路（路径法 / unit-level alternatives）：
- 每个小班在规划期内枚举若干条具体的十年经营路径（不经营、抚育间伐、
  择伐、皆伐、间伐后皆伐、两次择伐等）；
- 每条路径预先用逐年生长模型算出每年采伐量、年末蓄积、净收益、皆伐年份；
- 全局 MILP 只为每个小班选且仅选一条路径，空间邻接、限额、平稳性
  等全局约束在路径向量上线性表达。

所有生物学/经济参数均为虚构的规划演示参数。
"""
from __future__ import annotations

from dataclasses import dataclass

from .model import PlanRequest, SpeciesParams, Stand

OP_CN = {
    "none": "不经营",
    "thinning": "抚育间伐",
    "selective": "择伐",
    "clearcut": "皆伐",
}


@dataclass(frozen=True)
class Event:
    year: int                 # 规划年内序号 1..T（对应 base_year+year）
    op: str                   # thinning | selective | clearcut
    intensity: float          # 采伐占当年生长后蓄积的比例（皆伐=1.0）


@dataclass
class PathOption:
    id: str
    stand_id: str
    kind: str                                  # none/thinning/selective/clearcut/thin_clear/double_selective
    label: str
    events: tuple[Event, ...]
    h: list[float]                             # h[y]：第 y 年总采伐 m³，y=1..T（下标 0 不用）
    h_by_op: dict[str, list[float]]            # 分作业类型采伐量
    stock_end: list[float]                     # stock_end[y]：第 y 年末蓄积 m³
    rev_by_year: list[float]                    # 第 y 年净收益（万元）
    revenue_wan: float                         # 十年净收益合计（万元）
    harvest_total: float
    cc_year: int | None = None                 # 皆伐发生年份序号
    cc_calendar: int | None = None

    def event_in_year(self, y: int) -> Event | None:
        for e in self.events:
            if e.year == y:
                return e
        return None


def annual_increment(sp: SpeciesParams, age: int) -> float:
    """连年生长量 m³/ha/年：幼龄上升、近熟达峰、过熟缓慢下降的简化曲线。"""
    r = sp.main_age
    p = sp.mai_peak
    x = max(age, 0) / r
    if x <= 0.5:
        g = p * (x / 0.5) ** 0.9 if x > 0 else 0.2
    elif x <= 1.0:
        g = p * (1.0 - 0.12 * (x - 0.5) / 0.5)
    else:
        g = p * 0.88 * max(0.5, 1.0 - 0.01 * (age - r))
    return max(g, 0.2)


def _unit_margin(sp: SpeciesParams, op: str) -> float:
    if op == "clearcut":
        return sp.margin_clearcut
    if op == "selective":
        return sp.margin_selective
    if op == "thinning":
        return sp.margin_thinning
    return 0.0


def _classify(events: tuple[Event, ...]) -> str:
    ops = [e.op for e in events]
    if not ops:
        return "none"
    if ops.count("clearcut") == 1 and "thinning" in ops:
        return "thin_clear"
    if ops.count("clearcut") == 1:
        return "clearcut"
    if ops.count("selective") >= 2:
        return "double_selective"
    if "selective" in ops:
        return "selective"
    if "thinning" in ops:
        return "thinning"
    return "other"


def _label(events: tuple[Event, ...], base_year: int) -> str:
    if not events:
        return "十年不经营"
    parts = []
    for e in sorted(events, key=lambda x: x.year):
        cy = base_year + e.year
        if e.op == "clearcut":
            parts.append(f"{cy}年皆伐")
        elif e.op == "thinning":
            parts.append(f"{cy}年抚育间伐({e.intensity:.0%})")
        else:
            parts.append(f"{cy}年择伐({e.intensity:.0%})")
    return " + ".join(parts)


def simulate(stand: Stand, sp: SpeciesParams, t: int,
             events: tuple[Event, ...], base_year: int) -> PathOption:
    """按事件序列逐年模拟一个小班的蓄积动态、采伐量与净收益。

    年龄口径：录入 age 为基准年（base_year，如 2026）林龄；规划第 y 年
    （日历年 base_year+y）内林龄按 age+y 计。皆伐后重新造林，次年起按
    新生林龄 1 年生推进。
    """
    h = [0.0] * (t + 1)
    h_by_op = {op: [0.0] * (t + 1) for op in ("thinning", "selective", "clearcut")}
    stock_end = [0.0] * (t + 1)
    rev_by_year = [0.0] * (t + 1)
    ev_map = {e.year: e for e in events}

    v = stand.volume_m3
    age = stand.age + 1  # 第 1 规划年的林龄
    cc_year: int | None = None
    revenue = 0.0

    for y in range(1, t + 1):
        grown = v + stand.area_ha * annual_increment(sp, age)
        ev = ev_map.get(y)
        v_end = grown
        rev_y = 0.0
        if ev is not None:
            if ev.op == "clearcut":
                cut = grown  # 皆伐采伐全部现存蓄积
                rev_y = (cut * sp.margin_clearcut
                         - stand.area_ha * sp.regen_cost_per_ha) / 10000.0
                v_end = 0.0  # 伐后更新，幼林可计量蓄积近似 0
                cc_year = y
                age = 1      # 新造幼林，下一规划年按 1 年生
            elif ev.op == "thinning":
                cut = grown * min(max(ev.intensity, 0.0), 1.0)
                rev_y = cut * sp.margin_thinning / 10000.0
                v_end = grown - cut
                age += 1
            else:  # selective
                cut = grown * min(max(ev.intensity, 0.0), 1.0)
                rev_y = cut * sp.margin_selective / 10000.0
                v_end = grown - cut
                age += 1
            h[y] += cut
            h_by_op[ev.op][y] += cut
        else:
            age += 1
        rev_by_year[y] = rev_y
        revenue += rev_y
        stock_end[y] = max(v_end, 0.0)
        v = stock_end[y]

    return PathOption(
        id="",
        stand_id=stand.id,
        kind=_classify(events),
        label=_label(events, base_year),
        events=tuple(sorted(events, key=lambda e: e.year)),
        h=h,
        h_by_op=h_by_op,
        stock_end=stock_end,
        rev_by_year=rev_by_year,
        revenue_wan=revenue,
        harvest_total=sum(h),
        cc_year=cc_year,
        cc_calendar=(base_year + cc_year if cc_year else None),
    )


def generate_paths(req: PlanRequest, stand: Stand) -> list[PathOption]:
    """为单个小班枚举全部候选经营路径（数量有界、覆盖全部合规作业）。"""
    t = req.horizon_years
    sp = req.species[stand.species]
    restricted = stand.restricted_by_site(req.steep_slope_deg)
    paths: list[PathOption] = []
    seq = 0

    def add(events: tuple[Event, ...]) -> None:
        nonlocal seq
        p = simulate(stand, sp, t, events, req.base_year)
        seq += 1
        p.id = f"{stand.id}__P{seq:03d}"
        paths.append(p)

    # 0) 不经营
    add(())

    # 1) 抚育间伐：仅在尚未达到主伐龄的年份（未到主伐龄不能主伐，但可抚育间伐）
    for y in range(1, t + 1):
        if stand.age + y < sp.main_age:
            for alpha in (0.15, 0.25):
                add((Event(y, "thinning", alpha),))

    # 2) 择伐：
    #    - 陡坡 / 水源保护带：择伐是唯一允许的采伐方式，不限年龄窗口
    #      （数据中这些小班多为中近熟以上；对偏幼的受限小班，择伐同时承担抚育性质）；
    #    - 一般立地：仅在达到主伐龄后提供择伐路径（成熟林的非皆伐替代）；
    #      未达主伐龄的普通小班只能走上面的抚育间伐路径。
    sel_years = [y for y in range(1, t + 1)
                 if restricted or stand.age + y >= sp.main_age]
    for y in sel_years:
        for alpha in (0.20, 0.30, 0.40):
            add((Event(y, "selective", alpha),))

    # 2b) 两次择伐（受限立地十年内分摊采伐），间隔至少 3 年
    if restricted:
        for i, y1 in enumerate(sel_years):
            for y2 in sel_years[i + 1:]:
                if y2 - y1 >= 3:
                    add((Event(y1, "selective", 0.25), Event(y2, "selective", 0.25)))

    # 3) 皆伐；4) 间伐后皆伐：仅立地允许且年份达到主伐龄
    if not restricted:
        cc_years = [c for c in range(1, t + 1) if stand.age + c >= sp.main_age]
        for c in cc_years:
            add((Event(c, "clearcut", 1.0),))
            # 皆伐前的一次抚育间伐（间伐年份仍须未达主伐龄）
            for tau in range(1, c):
                if stand.age + tau < sp.main_age:
                    add((Event(tau, "thinning", 0.20), Event(c, "clearcut", 1.0)))

    return paths


def build_all_paths(req: PlanRequest) -> dict[str, list[PathOption]]:
    missing = [s.id for s in req.stands if s.species not in req.species]
    if missing:
        raise ValueError(f"缺少树种参数: {missing}")
    return {s.id: generate_paths(req, s) for s in req.stands}
