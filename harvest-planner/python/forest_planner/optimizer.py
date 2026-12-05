"""采伐安排多目标 MILP 优化器（SciPy + HiGHS）。

决策结构
--------
每个小班枚举若干条十年经营路径（见 growth.py），全局选择变量：

- x[p] ∈ {0,1}：是否为小班选择路径 p；每个小班恰好选一条（含“不经营”）。
- z[s,t] ∈ {0,1}：小班 s 是否在规划第 t 年皆伐（由所选路径的皆伐年份链接）。
- d[k] ≥ 0：相邻年度采伐量之差的绝对值辅助变量，用于年际平稳目标/约束。

约束
----
1. 路径选择：每个小班 Σ_p x[p] = 1。
2. 皆伐指示链接：z[s,t] = Σ_{p: cc_year(p)=t} x[p]。
3. 年度限额：Σ_p h[p,t] x[p] ≤ annual_quota_m3（每年）。
4. 平稳线性化：d[k] ≥ |H_{k+1} - H_k|。
5. 邻接更新郁闭等待（核心空间约束）：
   相邻小班 a、b，若 a 在 t 年皆伐、b 在 u 年皆伐：
   - t == u：禁止；
   - t < u（a 先伐）：必须 u - t ≥ closure(a 树种)；
   - u < t（b 先伐）：必须 t - u ≥ closure(b 树种)。
   以两两冲突行 z[a,t] + z[b,u] ≤ 1 表达。
6. 可选蓄积底线：年末全场总蓄积 ≥ min_stock_ratio × 期初蓄积。

权衡
----
收益最大与波动最小没有唯一最优。用 ε-约束扫描 Pareto 前沿：
先求“收益优先”锚点与“波动最小”锚点，再对年波动上限 ε 取若干值
最大化净收益；归一化后取折中（膝点）作为 balanced 推荐方案。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_matrix

from .growth import PathOption, build_all_paths
from .model import PlanRequest, Stand
from .validate import validate_plan


@dataclass
class SolveOutcome:
    chosen: dict[str, PathOption]
    revenue_wan: float
    harvest_m3: float
    churn_m3: float
    max_swing_m3: float
    stock_min_ratio: float
    status: str
    message: str
    solve_seconds: float
    mip_gap: float | None = None


@dataclass
class ModelBundle:
    req: PlanRequest
    paths: list[PathOption]                      # 全局路径展平
    path_idx_by_stand: dict[str, list[int]]
    stand_index: dict[str, int]
    n_x: int
    z_base: int
    d_base: int
    n_vars: int
    A: object                                    # csr_matrix
    lb: np.ndarray
    ub: np.ndarray
    eps_row: int
    d_index: dict[int, int]                      # 过渡年 y(1..T-1) -> d 列号


def _build_edges(req: PlanRequest) -> list[tuple[str, str]]:
    """从各小班 adjacent 字段归一化出无向边（去重、校验对称）。"""
    edges: set[tuple[str, str]] = set()
    ids = {s.id for s in req.stands}
    for s in req.stands:
        for n in s.adjacent:
            if n not in ids:
                raise ValueError(f"小班 {s.id} 邻接不存在的小班 {n}")
            a, b = sorted((s.id, n))
            edges.add((a, b))
    return sorted(edges)


def build_model(req: PlanRequest, paths_by_stand: dict[str, list[PathOption]]) -> ModelBundle:
    t = req.horizon_years
    stands = req.stands
    stand_index = {s.id: i for i, s in enumerate(stands)}

    paths: list[PathOption] = []
    path_idx_by_stand: dict[str, list[int]] = {}
    for s in stands:
        ps = paths_by_stand[s.id]
        path_idx_by_stand[s.id] = []
        for p in ps:
            path_idx_by_stand[s.id].append(len(paths))
            paths.append(p)

    n_x = len(paths)
    n_z = len(stands) * t
    z_base = n_x
    d_base = z_base + n_z
    n_d = max(t - 1, 0)
    n_vars = d_base + n_d
    d_index = {y: d_base + (y - 1) for y in range(1, t)}  # y: 过渡 H_y -> H_{y+1}

    rows: list[tuple[list[tuple[int, float]], float, float]] = []

    def add_row(coeffs: dict[int, float] | list[tuple[int, float]],
                lb: float = -np.inf, ub: float = np.inf) -> int:
        if isinstance(coeffs, dict):
            coeff_list = list(coeffs.items())
        else:
            coeff_list = list(coeffs)
        rows.append((coeff_list, lb, ub))
        return len(rows) - 1

    z_col = lambda si, y: z_base + si * t + (y - 1)  # y 从 1 开始

    # 1) 每个小班恰好选择一条路径
    for s in stands:
        add_row({pi: 1.0 for pi in path_idx_by_stand[s.id]}, lb=1.0, ub=1.0)

    # 2) 皆伐指示链接 z[s,t] = Σ_{p: cc_year=t} x[p]
    for s in stands:
        si = stand_index[s.id]
        for y in range(1, t + 1):
            coeffs: dict[int, float] = {z_col(si, y): 1.0}
            for pi in path_idx_by_stand[s.id]:
                if paths[pi].cc_year == y:
                    coeffs[pi] = -1.0
            add_row(coeffs, lb=0.0, ub=0.0)

    # 3) 年度采伐限额
    for y in range(1, t + 1):
        add_row({pi: p.h[y] for pi, p in enumerate(paths) if p.h[y] > 1e-9},
                lb=-np.inf, ub=req.annual_quota_m3)

    # 4) 年际波动线性化：d_{y-1} >= |H_{y+1}-H_y|
    for y in range(1, t):
        dc = d_index[y]
        # d - (H_{y+1} - H_y) >= 0  -> d + Σ (h_y - h_{y+1}) x >= 0
        add_row([(dc, 1.0)] + [(pi, p.h[y] - p.h[y + 1]) for pi, p in enumerate(paths)],
                lb=0.0, ub=np.inf)
        # d + (H_{y+1} - H_y) >= 0  -> d + Σ (h_{y+1} - h_y) x >= 0
        add_row([(dc, 1.0)] + [(pi, p.h[y + 1] - p.h[y]) for pi, p in enumerate(paths)],
                lb=0.0, ub=np.inf)

    # 5) 邻接小班皆伐郁闭等待冲突约束
    edges = _build_edges(req)
    closure = {s.id: req.species[s.species].closure_years for s in stands}
    n_conflict_rows = 0
    for a_id, b_id in edges:
        ia, ib = stand_index[a_id], stand_index[b_id]
        ca, cb = closure[a_id], closure[b_id]
        for ta in range(1, t + 1):       # a 的皆伐年
            for ub_year in range(1, t + 1):  # b 的皆伐年
                conflict = False
                if ta == ub_year:
                    conflict = True
                elif ta < ub_year:
                    # a 先皆伐，b 必须等 a 的更新郁闭
                    if ub_year - ta < ca:
                        conflict = True
                else:
                    # b 先皆伐，a 必须等 b 的更新郁闭
                    if ta - ub_year < cb:
                        conflict = True
                if conflict:
                    add_row([(z_col(ia, ta), 1.0), (z_col(ib, ub_year), 1.0)],
                            lb=-np.inf, ub=1.0)
                    n_conflict_rows += 1

    # 6) 可选全场蓄积底线
    if req.min_stock_ratio > 0:
        stock0 = sum(s.volume_m3 for s in stands)
        floor = req.min_stock_ratio * stock0
        for y in range(1, t + 1):
            add_row({pi: p.stock_end[y] for pi, p in enumerate(paths)
                     if p.stock_end[y] > 1e-9}, lb=floor, ub=np.inf)

    # 6b) 十年总采伐完成度下限：防止“最平稳”解退化为全场不经营
    if req.min_total_harvest_ratio > 0:
        harvest_floor = req.min_total_harvest_ratio * req.annual_quota_m3 * t
        add_row({pi: p.harvest_total for pi, p in enumerate(paths)
                 if p.harvest_total > 1e-9}, lb=harvest_floor, ub=np.inf)

    # 7) ε 波动上限行（每次求解时改 ub）
    eps_coeffs = [(d_index[y], 1.0) for y in range(1, t)]
    eps_row = add_row(eps_coeffs, lb=0.0, ub=np.inf)

    # 组装稀疏矩阵
    row_idx: list[int] = []
    col_idx: list[int] = []
    data: list[float] = []
    lb = np.empty(len(rows))
    ub = np.empty(len(rows))
    for r, (coeffs, lo, hi) in enumerate(rows):
        lb[r] = lo
        ub[r] = hi
        for c, v in coeffs:
            if abs(v) < 1e-12:
                continue
            row_idx.append(r)
            col_idx.append(c)
            data.append(v)
    A = coo_matrix((np.array(data, dtype=float),
                    (np.array(row_idx), np.array(col_idx))),
                   shape=(len(rows), n_vars)).tocsr()

    # 变量界：x、z 为 0/1；d 非负连续
    var_lb = np.zeros(n_vars)
    var_ub = np.full(n_vars, np.inf)
    var_ub[:n_x] = 1.0
    var_ub[z_base:d_base] = 1.0

    bundle = ModelBundle(
        req=req, paths=paths, path_idx_by_stand=path_idx_by_stand,
        stand_index=stand_index, n_x=n_x, z_base=z_base, d_base=d_base,
        n_vars=n_vars, A=A, lb=lb, ub=ub, eps_row=eps_row, d_index=d_index,
    )
    bundle.n_conflict_rows = n_conflict_rows  # type: ignore[attr-defined]
    bundle.n_edges = len(edges)               # type: ignore[attr-defined]
    return bundle


def _extract_chosen(model: ModelBundle, x: np.ndarray) -> dict[str, PathOption]:
    chosen: dict[str, PathOption] = {}
    for s in model.req.stands:
        pis = model.path_idx_by_stand[s.id]
        best = max(pis, key=lambda pi: x[pi])
        chosen[s.id] = model.paths[best]
    return chosen


def _outcome_from_x(model: ModelBundle, x: np.ndarray, status: str, message: str,
                    seconds: float, gap: float | None) -> SolveOutcome:
    chosen = _extract_chosen(model, x)
    req = model.req
    t = req.horizon_years
    h_year = np.zeros(t + 1)
    stock_year = np.zeros(t + 1)
    revenue = 0.0
    for p in chosen.values():
        revenue += p.revenue_wan
        for y in range(1, t + 1):
            h_year[y] += p.h[y]
            stock_year[y] += p.stock_end[y]
    churn = float(sum(abs(h_year[y + 1] - h_year[y]) for y in range(1, t)))
    max_swing = float(max((abs(h_year[y + 1] - h_year[y]) for y in range(1, t)), default=0.0))
    stock0 = sum(s.volume_m3 for s in req.stands)
    min_ratio = float(min(stock_year[1:]) / stock0) if stock0 > 0 else 1.0
    return SolveOutcome(
        chosen=chosen, revenue_wan=float(revenue), harvest_m3=float(sum(h_year[1:])),
        churn_m3=churn, max_swing_m3=max_swing, stock_min_ratio=min_ratio,
        status=status, message=message, solve_seconds=seconds, mip_gap=gap,
    )


def solve_once(model: ModelBundle, objective: str = "revenue",
               eps_churn: float | None = None,
               time_limit_s: float | None = None) -> SolveOutcome:
    """求解一次 MILP。

    objective='revenue'：最大化净收益（d 上带极小惩罚以保证辅助变量取紧值）。
    objective='churn'  ：最小化年波动 Σd（平稳锚点）。
    eps_churn 非空时附加 Σd ≤ eps 的 ε 约束。
    """
    req = model.req
    n = model.n_vars
    c = np.zeros(n)
    if objective == "revenue":
        for pi, p in enumerate(model.paths):
            c[pi] = -p.revenue_wan          # milp 求最小
        for y in range(1, req.horizon_years):
            c[model.d_index[y]] = 1e-6     # 数值性紧化惩罚，不影响方案选择
    elif objective == "churn":
        for y in range(1, req.horizon_years):
            c[model.d_index[y]] = 1.0
    else:
        raise ValueError(objective)

    integrality = np.zeros(n, dtype=int)
    integrality[:model.n_x] = 1
    integrality[model.z_base:model.d_base] = 1

    ub = model.ub.copy()
    if eps_churn is not None:
        ub[model.eps_row] = float(eps_churn)
    else:
        ub[model.eps_row] = np.inf

    options = {"disp": False, "mip_rel_gap": 0.01}
    if time_limit_s is not None:
        options["time_limit"] = float(time_limit_s)

    t0 = time.perf_counter()
    res = milp(
        c=c,
        integrality=integrality,
        bounds=Bounds(np.zeros(n), _var_ub(model)),
        constraints=LinearConstraint(model.A, model.lb, ub),
        options=options,
    )
    seconds = time.perf_counter() - t0

    if res.x is None:
        raise RuntimeError(f"MILP 求解失败（objective={objective}, eps={eps_churn}）: {res.message}")

    status = "optimal" if res.status == 0 else ("time_limit_feasible" if res.status == 1 else f"status_{res.status}")
    gap = getattr(res, "mip_gap", None)
    return _outcome_from_x(model, res.x, status, str(res.message), seconds, gap)


def _var_ub(model: ModelBundle) -> np.ndarray:
    ub = np.full(model.n_vars, np.inf)
    ub[:model.n_x] = 1.0
    ub[model.z_base:model.d_base] = 1.0
    return ub


def solve_weighted(model: ModelBundle, lam: float, r_scale: float, c_scale: float,
                   time_limit_s: float | None = None,
                   mip_rel_gap: float = 0.02) -> SolveOutcome:
    """加权标量求解：min  -R/r_scale + λ * C/c_scale。

    λ=0 即收益优先；λ 越大越偏向年际平稳。归一化尺度使 λ 具有可比性，
    软权重不像硬 ε 约束那样形成可行性悬崖，求解通常很快且稳定。
    """
    req = model.req
    n = model.n_vars
    c = np.zeros(n)
    for pi, p in enumerate(model.paths):
        c[pi] = -p.revenue_wan / max(r_scale, 1e-9)
    for y in range(1, req.horizon_years):
        c[model.d_index[y]] = lam / max(c_scale, 1e-9)
    # 极小紧化惩罚，保证 λ=0 时 d 取到 |ΔH|
    if lam == 0.0:
        for y in range(1, req.horizon_years):
            c[model.d_index[y]] = 1e-6

    integrality = np.zeros(n, dtype=int)
    integrality[:model.n_x] = 1
    integrality[model.z_base:model.d_base] = 1

    ub = model.ub.copy()
    ub[model.eps_row] = np.inf  # 加权模式不用 ε 硬约束

    options = {"disp": False, "mip_rel_gap": mip_rel_gap}
    if time_limit_s is not None:
        options["time_limit"] = float(time_limit_s)

    t0 = time.perf_counter()
    res = milp(
        c=c,
        integrality=integrality,
        bounds=Bounds(np.zeros(n), _var_ub(model)),
        constraints=LinearConstraint(model.A, model.lb, ub),
        options=options,
    )
    seconds = time.perf_counter() - t0
    if res.x is None:
        raise RuntimeError(f"加权求解失败（λ={lam}）: {res.message}")
    status = "optimal" if res.status == 0 else ("time_limit_feasible" if res.status == 1 else f"status_{res.status}")
    return _outcome_from_x(model, res.x, status, str(res.message), seconds,
                           getattr(res, "mip_gap", None))


# ---------------------------------------------------------------------------
# 方案详情与 Pareto 扫描
# ---------------------------------------------------------------------------

def annual_vectors(outcome: SolveOutcome, req: PlanRequest) -> dict:
    t = req.horizon_years
    h = {op: [0.0] * (t + 1) for op in ("thinning", "selective", "clearcut")}
    h_total = [0.0] * (t + 1)
    rev = [0.0] * (t + 1)
    stock = [0.0] * (t + 1)
    cc_count = [0] * (t + 1)
    for p in outcome.chosen.values():
        for y in range(1, t + 1):
            h_total[y] += p.h[y]
            rev[y] += p.rev_by_year[y]
            stock[y] += p.stock_end[y]
            for op in h:
                h[op][y] += p.h_by_op[op][y]
            if p.cc_year == y:
                cc_count[y] += 1
    return {"h_total": h_total, "h_by_op": h, "rev": rev, "stock": stock, "cc_count": cc_count}


def build_plan_detail(req: PlanRequest, outcome: SolveOutcome, mode: str,
                      label: str = "") -> dict:
    t = req.horizon_years
    years = [req.base_year + y for y in range(1, t + 1)]
    vec = annual_vectors(outcome, req)
    stock0 = sum(s.volume_m3 for s in req.stands)

    annual_rows = []
    for y in range(1, t + 1):
        quota = req.annual_quota_m3
        annual_rows.append({
            "year": years[y - 1],
            "year_index": y,
            "harvest_m3": round(vec["h_total"][y], 1),
            "quota_m3": round(quota, 1),
            "quota_usage_ratio": round(vec["h_total"][y] / quota, 4) if quota else 0.0,
            "revenue_wan": round(vec["rev"][y], 2),
            "stock_end_m3": round(vec["stock"][y], 1),
            "thinning_m3": round(vec["h_by_op"]["thinning"][y], 1),
            "selective_m3": round(vec["h_by_op"]["selective"][y], 1),
            "clearcut_m3": round(vec["h_by_op"]["clearcut"][y], 1),
            "clearcut_count": vec["cc_count"][y],
        })

    stand_rows = []
    n_treated = n_cc = n_thin = n_sel = 0
    for s in req.stands:
        p = outcome.chosen[s.id]
        if p.kind != "none":
            n_treated += 1
        if p.cc_year is not None:
            n_cc += 1
        if any(e.op == "thinning" for e in p.events):
            n_thin += 1
        if any(e.op == "selective" for e in p.events):
            n_sel += 1
        yearly = []
        for y in range(1, t + 1):
            ev = p.event_in_year(y)
            yearly.append({
                "year_index": y,
                "year": years[y - 1],
                "op": ev.op if ev else "none",
                "op_cn": {"none": "—", "thinning": "间伐", "selective": "择伐",
                          "clearcut": "皆伐"}[ev.op] if ev else "—",
                "intensity": ev.intensity if ev else 0.0,
                "harvest_m3": round(p.h[y], 1),
                "stock_end_m3": round(p.stock_end[y], 1),
                "revenue_wan": round(p.rev_by_year[y], 2),
            })
        events_out = [{
            "year_index": e.year,
            "year": req.base_year + e.year,
            "op": e.op,
            "op_cn": {"thinning": "抚育间伐", "selective": "择伐", "clearcut": "皆伐"}[e.op],
            "intensity": e.intensity,
        } for e in p.events]
        stand_rows.append({
            "stand_id": s.id,
            "name": s.name or s.id,
            "species": s.species,
            "age": s.age,
            "area_ha": s.area_ha,
            "volume_m3": s.volume_m3,
            "slope_deg": s.slope_deg,
            "water_protection": s.water_protection,
            "restricted_site": s.restricted_by_site(req.steep_slope_deg),
            "adjacent": list(s.adjacent),
            "path_id": p.id,
            "path_kind": p.kind,
            "path_label": p.label,
            "operation": p.events[0].op if p.events else "none",
            "operation_cn": {"none": "不经营", "thinning": "抚育间伐", "selective": "择伐",
                             "clearcut": "皆伐", "thin_clear": "间伐+皆伐",
                             "double_selective": "两次择伐"}[p.kind],
            "cc_year": p.cc_calendar,
            "harvest_total_m3": round(p.harvest_total, 1),
            "revenue_wan": round(p.revenue_wan, 2),
            "events": events_out,
            "yearly": yearly,
        })

    detail = {
        "mode": mode,
        "label": label,
        "solve_status": outcome.status,
        "solve_message": outcome.message,
        "solve_seconds": round(outcome.solve_seconds, 2),
        "summary": {
            "total_net_revenue_wan": round(outcome.revenue_wan, 2),
            "total_harvest_m3": round(outcome.harvest_m3, 1),
            "annual_churn_m3": round(outcome.churn_m3, 1),
            "max_year_swing_m3": round(outcome.max_swing_m3, 1),
            "initial_stock_m3": round(stock0, 1),
            "final_stock_m3": round(vec["stock"][t], 1),
            "min_stock_ratio": round(outcome.stock_min_ratio, 4),
            "annual_quota_m3": req.annual_quota_m3,
            "quota_total_m3": round(req.annual_quota_m3 * t, 1),
            "ten_year_quota_usage_ratio": round(outcome.harvest_m3 / (req.annual_quota_m3 * t), 4)
            if req.annual_quota_m3 > 0 else 0.0,
            "stands_total": len(req.stands),
            "stands_treated": n_treated,
            "clearcut_stands": n_cc,
            "thinning_stands": n_thin,
            "selective_stands": n_sel,
        },
        "years": years,
        "annual": annual_rows,
        "stand_plans": stand_rows,
    }
    checks = validate_plan(req, detail)
    detail["constraint_checks"] = checks
    detail["all_checks_passed"] = all(c["passed"] for c in checks)
    return detail


def _frontier_point(req: PlanRequest, outcome: SolveOutcome, label: str,
                    kind: str) -> dict:
    vec = annual_vectors(outcome, req)
    return {
        "label": label,
        "kind": kind,  # profit | stable | tradeoff | balanced
        "total_net_revenue_wan": round(outcome.revenue_wan, 2),
        "total_harvest_m3": round(outcome.harvest_m3, 1),
        "annual_churn_m3": round(outcome.churn_m3, 1),
        "max_year_swing_m3": round(outcome.max_swing_m3, 1),
        "min_stock_ratio": round(outcome.stock_min_ratio, 4),
        "annual_harvest_m3": [round(vec["h_total"][y], 1) for y in range(1, req.horizon_years + 1)],
        "annual_revenue_wan": [round(vec["rev"][y], 2) for y in range(1, req.horizon_years + 1)],
    }


def _knee_index(points: list[dict]) -> int:
    """归一化收益/波动后，等权折中（距理想点最近）的膝点。"""
    if len(points) == 1:
        return 0
    revs = [p["total_net_revenue_wan"] for p in points]
    churns = [p["annual_churn_m3"] for p in points]
    r_lo, r_hi = min(revs), max(revs)
    c_lo, c_hi = min(churns), max(churns)
    r_span = max(r_hi - r_lo, 1e-9)
    c_span = max(c_hi - c_lo, 1e-9)
    best_i, best_d = 0, float("inf")
    for i, p in enumerate(points):
        nr = (p["total_net_revenue_wan"] - r_lo) / r_span
        nc = (p["annual_churn_m3"] - c_lo) / c_span
        d = (1 - nr) ** 2 + nc ** 2  # 距（收益最大、波动最小）理想点
        if d < best_d:
            best_d, best_i = d, i
    return best_i


def _dominance_filter(entries: list[dict]) -> list[int]:
    """对扫描结果做非支配过滤（收益越大越好、波动越小越好）。

    entries 已按 churn 升序排列；返回保留项的下标。允许 1% 的求解间隙噪声，
    收益没有实质提升、波动却更大的点视为被支配。
    """
    kept: list[int] = []
    best_rev = -np.inf
    for i, e in enumerate(entries):
        rev = e["point"]["total_net_revenue_wan"]
        if not kept or rev >= best_rev * 0.99 - 1e-9:
            kept.append(i)
            best_rev = max(best_rev, rev)
    return kept


def optimize(req: PlanRequest) -> dict:
    """完整流程：建模 -> 收益锚点 -> 加权 λ 扫描 -> 平稳精算 -> 支配过滤 -> 膝点推荐 -> 校验。

    加权标量 min -R/R* + λ·C/C* 中 R*、C* 取收益锚点的指标做归一化；
    每个求解带时间上限与相对间隙，保证服务调用有界返回。扫描点经非支配
    过滤后构成收益—平稳权衡前沿，归一化膝点作为 balanced 推荐。
    """
    paths_by = build_all_paths(req)
    model = build_model(req, paths_by)
    t_start = time.perf_counter()
    tlim = max(5.0, float(req.solver_time_limit_s))

    # 1) 收益优先锚点（λ=0，纯收益最大化，通常 1s 内最优）
    profit_out = solve_once(model, objective="revenue", time_limit_s=min(20.0, tlim))
    r_scale = max(profit_out.revenue_wan, 1.0)
    c_scale = max(profit_out.churn_m3, 1.0)

    # 2) 加权扫描（λ 越大越平稳）
    n_grid = max(5, min(9, int(req.pareto_points)))
    lambdas = np.linspace(0.06, 0.8, n_grid)
    # entries: {"point": 指标dict, "outcome": SolveOutcome, "tag": str, "anchor": bool}
    entries: list[dict] = [
        {"point": _frontier_point(req, profit_out, "收益优先", "profit"),
         "outcome": profit_out, "tag": "profit", "anchor": True},
    ]
    errors: list[dict] = []
    grid_cap = min(6.0, tlim)
    for i, lam in enumerate(lambdas):
        try:
            out = solve_weighted(model, float(lam), r_scale, c_scale,
                                 time_limit_s=grid_cap, mip_rel_gap=0.05)
            entries.append({
                "point": _frontier_point(req, out, f"权衡点{i + 1}", "tradeoff"),
                "outcome": out, "tag": f"lam_{lam:.2f}", "anchor": False,
            })
        except RuntimeError as exc:
            errors.append({"label": f"权衡点{i + 1}", "error": str(exc)[:200]})

    # 3) 平稳优先精算（较大 λ + 较长时间，争取最低波动的可采伐方案）
    stable_out = None
    try:
        stable_out = solve_weighted(model, 1.3, r_scale, c_scale,
                                     time_limit_s=min(20.0, tlim), mip_rel_gap=0.03)
        entries.append({
            "point": _frontier_point(req, stable_out, "平稳优先", "stable"),
            "outcome": stable_out, "tag": "stable", "anchor": True,
        })
    except RuntimeError as exc:
        errors.append({"label": "平稳优先", "error": str(exc)[:200]})
        # 退化为网格中波动最小的点
        grid_outs = [e for e in entries if not e["anchor"]]
        if grid_outs:
            fallback = min(grid_outs, key=lambda e: e["outcome"].churn_m3)
            fallback["point"]["label"] = "平稳优先（近似）"
            fallback["point"]["kind"] = "stable"
            stable_out = fallback["outcome"]

    # 4) 按波动排序 + 非支配过滤（两个锚点强制保留）
    entries.sort(key=lambda e: e["point"]["annual_churn_m3"])
    kept_idx = set(_dominance_filter(entries))
    for i, e in enumerate(entries):
        if e["anchor"]:
            kept_idx.add(i)
    frontier_entries = [entries[i] for i in sorted(kept_idx,
                                                   key=lambda i: entries[i]["point"]["annual_churn_m3"])]

    # 4b) 去重：不同 λ / 锚点可能收敛到同一个方案（指标完全一致），
    #     保留求解耗时更短的那条记录
    deduped: list[dict] = []
    seen: dict[tuple, int] = {}
    for e in frontier_entries:
        p = e["point"]
        sig = (round(p["annual_churn_m3"], 1), round(p["total_net_revenue_wan"], 2))
        if sig in seen:
            j = seen[sig]
            if e["outcome"].solve_seconds < deduped[j]["outcome"].solve_seconds:
                deduped[j] = e
            continue
        seen[sig] = len(deduped)
        deduped.append(e)
    frontier_entries = deduped

    # 5) 膝点（均衡推荐）
    points = [e["point"] for e in frontier_entries]
    knee_local = _knee_index(points)
    knee_entry = frontier_entries[knee_local]
    knee_entry["point"]["kind"] = "balanced"
    knee_entry["point"]["label"] = "均衡推荐"
    balanced_out = knee_entry["outcome"]

    # 6) 为前沿每个点构建完整方案明细（前端点击图表即可切换，无需再次求解）
    frontier = []
    for e in frontier_entries:
        p = e["point"]
        detail = build_plan_detail(req, e["outcome"], "frontier", p["label"])
        p["plan"] = detail
        frontier.append(p)

    # 7) 三个预设：收益优先=λ=0 锚点；均衡=膝点；平稳=前沿中波动最低
    #    （波动并列时取收益更高者，规避时间上限下的求解噪声）
    stable_i = min(range(len(frontier)),
                   key=lambda i: (frontier[i]["annual_churn_m3"],
                                  -frontier[i]["total_net_revenue_wan"]))
    stable_detail = frontier[stable_i]["plan"]
    stable_detail["mode"] = "stable"
    stable_detail["label"] = "年际波动最小（满足采伐完成度约束）"
    knee_detail = knee_entry["point"]["plan"]
    knee_detail["mode"] = "balanced"
    profit_detail = build_plan_detail(req, profit_out, "profit",
                                      "收益优先（不限制年际波动）")
    presets = {
        "profit": profit_detail,
        "balanced": knee_detail,
        "stable": stable_detail,
    }

    mode = req.mode if req.mode in presets else "balanced"
    plan = presets[mode]

    result = {
        "farm_name": req.farm_name,
        "base_year": req.base_year,
        "horizon_years": req.horizon_years,
        "mode": mode,
        "tradeoff_method": "加权标量扫描 (min -R/R* + λ·C/C*) + 非支配过滤 + 归一化膝点",
        "generated_by": "forest-planner Python MILP (SciPy/HiGHS)",
        "model_stats": {
            "path_count": model.n_x,
            "binary_variables": model.n_x + len(req.stands) * req.horizon_years,
            "continuous_variables": max(req.horizon_years - 1, 0),
            "constraint_rows": int(model.A.shape[0]),
            "adjacency_edges": int(getattr(model, "n_edges", 0)),
            "adjacency_conflict_rows": int(getattr(model, "n_conflict_rows", 0)),
            "sweep_points": len(frontier),
            "elapsed_seconds_total": round(time.perf_counter() - t_start, 2),
        },
        "frontier": frontier,
        "frontier_failed_points": errors,
        "recommended": "balanced",
        "plan": plan,
        "presets": presets,
        "warnings": _warnings(req, presets),
    }
    return result


def solve_custom(req: PlanRequest, epsilon_churn: float | None = None,
                 objective: str = "revenue") -> dict:
    """单次 ε-约束求解（C# 自定义平稳度滑块使用），返回与 optimize 同构的信封。"""
    paths_by = build_all_paths(req)
    model = build_model(req, paths_by)
    eps = req.epsilon_churn_m3 if epsilon_churn is None else epsilon_churn
    out = solve_once(model, objective=objective, eps_churn=eps,
                     time_limit_s=max(5.0, float(req.solver_time_limit_s)))
    label = f"自定义（年波动上限 {eps:.0f} m³）" if eps is not None else "单次求解"
    plan = build_plan_detail(req, out, req.mode if req.mode != "custom" else "custom", label)
    return {
        "farm_name": req.farm_name,
        "base_year": req.base_year,
        "horizon_years": req.horizon_years,
        "mode": req.mode,
        "generated_by": "forest-planner Python MILP (SciPy/HiGHS)",
        "model_stats": {
            "path_count": model.n_x,
            "binary_variables": model.n_x + len(req.stands) * req.horizon_years,
            "continuous_variables": max(req.horizon_years - 1, 0),
            "constraint_rows": int(model.A.shape[0]),
            "adjacency_edges": int(getattr(model, "n_edges", 0)),
            "adjacency_conflict_rows": int(getattr(model, "n_conflict_rows", 0)),
        },
        "frontier": [],
        "plan": plan,
        "presets": {},
        "warnings": _warnings(req, {"plan": plan}),
    }


def _warnings(req: PlanRequest, presets: dict) -> list[str]:
    warns: list[str] = []
    restricted = [s.id for s in req.stands if s.restricted_by_site(req.steep_slope_deg)]
    if restricted:
        warns.append(f"陡坡/水源保护带小班 {len(restricted)} 个（{', '.join(restricted)}）"
                     f" 已按仅择伐/抚育处理，不生成皆伐路径。")
    young = [s.id for s in req.stands
             if all(s.age + y < req.species[s.species].main_age for y in range(1, req.horizon_years + 1))]
    if young:
        warns.append(f"规划期内始终未达主伐龄的小班 {len(young)} 个（{', '.join(young)}）"
                     f"：不安排皆伐；一般立地仅安排抚育间伐，受限立地可安排择伐/抚育。")
    return warns
