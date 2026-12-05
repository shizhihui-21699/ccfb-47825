"""对求解出的方案做独立约束校验（不依赖 MILP 矩阵，直接从方案明细反算）。

校验项对应林场的全部硬性规则：
- 每年采伐蓄积 ≤ 上级限额；
- 陡坡 / 水源保护带不得皆伐（只能择伐/抚育）；
- 未达主伐龄不得主伐（皆伐）；抚育间伐仅安排在未达主伐龄年份；
- 相邻皆伐小班必须满足先伐小班更新郁闭等待期；
- 明细汇总与年度汇总一致、年份完整。
"""
from __future__ import annotations

from .model import PlanRequest

TOL = 1.0  # m³，容忍结果四舍五入


def _check(cid: str, name: str, passed: bool, detail: str) -> dict:
    return {"id": cid, "name": name, "passed": bool(passed), "detail": detail}


def validate_plan(req: PlanRequest, detail: dict) -> list[dict]:
    checks: list[dict] = []
    t = req.horizon_years
    plans = {sp["stand_id"]: sp for sp in detail.get("stand_plans", [])}
    stands = {s.id: s for s in req.stands}

    # 0) 小班覆盖完整
    missing = [s.id for s in req.stands if s.id not in plans]
    checks.append(_check(
        "coverage", "小班方案覆盖完整",
        not missing and len(plans) == len(req.stands),
        f"共 {len(req.stands)} 个小班，方案覆盖 {len(plans)} 个"
        + (f"；缺失 {missing}" if missing else "。"),
    ))

    # 1) 年度限额
    quota_violations = []
    for row in detail.get("annual", []):
        if row["harvest_m3"] > req.annual_quota_m3 + TOL:
            quota_violations.append(
                f"{row['year']} 年采伐 {row['harvest_m3']:.1f} > 限额 {req.annual_quota_m3:.1f}")
    checks.append(_check(
        "annual_quota", "年度采伐蓄积不超过限额",
        not quota_violations,
        "各年度均满足限额" if not quota_violations else "；".join(quota_violations),
    ))

    # 2) 立地限制：陡坡/水源带不得皆伐
    site_violations = []
    for sid, sp in plans.items():
        st = stands.get(sid)
        if st is None:
            continue
        if sp.get("cc_year") is not None and st.restricted_by_site(req.steep_slope_deg):
            site_violations.append(
                f"{sid}（坡度 {st.slope_deg}°/水源保护={st.water_protection}）"
                f"在 {sp['cc_year']} 年被安排皆伐")
    checks.append(_check(
        "site_restriction", "陡坡与水源保护带只择伐不皆伐",
        not site_violations,
        "受限立地小班均未安排皆伐" if not site_violations else "；".join(site_violations),
    ))

    # 3) 主伐年龄
    age_violations = []
    for sid, sp in plans.items():
        st = stands.get(sid)
        if st is None or st.species not in req.species:
            continue
        main_age = req.species[st.species].main_age
        for ev in sp.get("events", []):
            y = ev["year_index"]
            age_in_year = st.age + y
            if ev["op"] == "clearcut" and age_in_year < main_age:
                age_violations.append(
                    f"{sid} {ev['year']} 年皆伐时林龄 {age_in_year} < 主伐龄 {main_age}")
            if ev["op"] == "thinning" and age_in_year >= main_age:
                age_violations.append(
                    f"{sid} {ev['year']} 年间伐时林龄 {age_in_year} 已达主伐龄 {main_age}")
    checks.append(_check(
        "main_age", "主伐年龄与抚育间伐年龄规则",
        not age_violations,
        "皆伐均达到主伐龄、间伐均在主伐龄前" if not age_violations
        else "；".join(age_violations),
    ))

    # 4) 邻接郁闭等待
    cc_year_index: dict[str, int] = {}
    for sid, sp in plans.items():
        if sp.get("cc_year") is not None:
            cc_year_index[sid] = int(sp["cc_year"] - req.base_year)

    edge_violations = []
    seen_edges: set[tuple[str, str]] = set()
    for st in req.stands:
        for nb in st.adjacent:
            edge = tuple(sorted((st.id, nb)))
            if edge in seen_edges:
                continue
            seen_edges.add(edge)
            a, b = edge
            if a in cc_year_index and b in cc_year_index:
                ta, tb = cc_year_index[a], cc_year_index[b]
                if ta == tb:
                    edge_violations.append(f"相邻小班 {a}/{b} 同在第 {ta} 年皆伐")
                elif ta < tb:
                    wait = req.species[stands[a].species].closure_years
                    if tb - ta < wait:
                        edge_violations.append(
                            f"{a} 第{ta}年皆伐后，相邻 {b} 第{tb}年即皆伐，"
                            f"间隔 {tb - ta} 年 < 郁闭等待 {wait} 年（{a} 树种）")
                else:
                    wait = req.species[stands[b].species].closure_years
                    if ta - tb < wait:
                        edge_violations.append(
                            f"{b} 第{tb}年皆伐后，相邻 {a} 第{ta}年即皆伐，"
                            f"间隔 {ta - tb} 年 < 郁闭等待 {wait} 年（{b} 树种）")
    checks.append(_check(
        "adjacency_greenup", "相邻皆伐满足更新郁闭等待期",
        not edge_violations,
        f"检查 {len(seen_edges)} 条邻接边、{len(cc_year_index)} 个皆伐小班，全部满足"
        if not edge_violations else "；".join(edge_violations),
    ))

    # 5) 年度汇总与小班明细一致
    agg_violations = []
    for row in detail.get("annual", []):
        y = row["year_index"]
        s_harvest = sum(sp["yearly"][y - 1]["harvest_m3"] for sp in plans.values())
        if abs(s_harvest - row["harvest_m3"]) > max(TOL, row["harvest_m3"] * 0.005):
            agg_violations.append(
                f"{row['year']} 年明细合计 {s_harvest:.1f} 与年度表 {row['harvest_m3']:.1f} 不一致")
    checks.append(_check(
        "aggregation", "小班明细与年度汇总一致",
        not agg_violations,
        "十年年度汇总均可由小班明细复算" if not agg_violations else "；".join(agg_violations),
    ))

    # 6) 年份序列完整
    years_ok = [r["year"] for r in detail.get("annual", [])] == [req.base_year + y for y in range(1, t + 1)]
    checks.append(_check(
        "year_sequence", "规划年份覆盖未来十年",
        years_ok,
        f"年份 {req.base_year + 1}..{req.base_year + t}" if years_ok else "年份序列不完整",
    ))

    # 7) 蓄积底线（若设置）
    if req.min_stock_ratio > 0:
        stock0 = sum(s.volume_m3 for s in req.stands)
        bad = [r["year"] for r in detail.get("annual", [])
               if r["stock_end_m3"] < req.min_stock_ratio * stock0 - TOL]
        checks.append(_check(
            "stock_floor", f"年末总蓄积不低于期初 {req.min_stock_ratio:.0%}",
            not bad, "各年末均满足蓄积底线" if not bad else f"未达标年份: {bad}",
        ))

    return checks
