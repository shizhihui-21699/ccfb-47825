"""把优化结果落盘为 CSV 与 Markdown 设计报告。"""
from __future__ import annotations

import csv
import json
from pathlib import Path


def write_annual_csv(result: dict, path: Path) -> None:
    plan = result["plan"]
    cols = ["year", "year_index", "harvest_m3", "quota_m3", "quota_usage_ratio",
            "revenue_wan", "stock_end_m3", "thinning_m3", "selective_m3",
            "clearcut_m3", "clearcut_count"]
    headers = ["年份", "规划年序", "采伐蓄积m3", "年限额m3", "限额使用率",
               "净收益万元", "年末蓄积m3", "间伐m3", "择伐m3", "皆伐m3", "皆伐小班数"]
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(headers)
        for r in plan["annual"]:
            w.writerow([r[c] for c in cols])


def write_stand_csv(result: dict, path: Path) -> None:
    cols = ["stand_id", "name", "species", "age", "area_ha", "volume_m3",
            "slope_deg", "water_protection", "restricted_site", "operation_cn",
            "cc_year", "path_label", "harvest_total_m3", "revenue_wan", "path_id"]
    headers = ["小班ID", "名称", "树种", "林龄", "面积ha", "现状蓄积m3",
               "坡度", "水源保护带", "受限立地", "作业类型", "皆伐年份", "经营路径",
               "十年采伐m3", "净收益万元", "路径ID"]
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(headers)
        for sp in result["plan"]["stand_plans"]:
            w.writerow([sp.get(c, "") for c in cols])


def write_frontier_csv(result: dict, path: Path) -> None:
    cols = ["label", "kind", "total_net_revenue_wan", "total_harvest_m3",
            "annual_churn_m3", "max_year_swing_m3", "min_stock_ratio"]
    headers = ["方案", "类型", "总净收益万元", "总采伐m3", "年波动合计m3",
               "最大年际摆动m3", "最低蓄积比"]
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(headers + [f"年采伐_{y}" for y in range(1, result["horizon_years"] + 1)])
        for p in result.get("frontier", []):
            row = [p.get(c, "") for c in cols]
            row += p.get("annual_harvest_m3", [])
            w.writerow(row)


def _md_table(headers: list[str], rows: list[list]) -> str:
    out = ["| " + " | ".join(headers) + " |",
           "|" + "|".join(["---"] * len(headers)) + "|"]
    for r in rows:
        out.append("| " + " | ".join(str(x) for x in r) + " |")
    return "\n".join(out)


def write_markdown_report(result: dict, path: Path) -> None:
    plan = result["plan"]
    s = plan["summary"]
    stats = result.get("model_stats", {})
    checks = plan.get("constraint_checks", [])

    lines: list[str] = []
    lines.append(f"# {result['farm_name']} 十年采伐作业设计方案（优化计算报告）\n")
    lines.append(f"- 规划期：{result['base_year'] + 1}–{result['base_year'] + result['horizon_years']} "
                 f"（{result['horizon_years']} 年）")
    lines.append(f"- 推荐方案模式：**{plan.get('label') or result['mode']}**")
    lines.append(f"- 求解器：{result['generated_by']}；状态：{plan['solve_status']}；"
                 f"单次方案求解耗时 {plan.get('solve_seconds')}s")
    lines.append(f"- 模型规模：候选经营路径 {stats.get('path_count')} 条，"
                 f"0/1 变量 {stats.get('binary_variables')} 个，"
                 f"约束行 {stats.get('constraint_rows')} 行；"
                 f"邻接边 {stats.get('adjacency_edges')} 条，"
                 f"郁闭等待冲突约束 {stats.get('adjacency_conflict_rows')} 行；"
                 f"Pareto 扫描总耗时 {stats.get('elapsed_seconds_total')}s\n")

    lines.append("## 一、推荐方案总体指标\n")
    lines.append(_md_table(
        ["指标", "数值"],
        [
            ["十年总净收益", f"{s['total_net_revenue_wan']:,.1f} 万元"],
            ["十年总采伐蓄积", f"{s['total_harvest_m3']:,.0f} m³"
             f"（限额总量 {s['quota_total_m3']:,.0f}，使用率 {s['ten_year_quota_usage_ratio']:.1%}）"],
            ["年度采伐波动合计 Σ|ΔH|", f"{s['annual_churn_m3']:,.0f} m³"],
            ["最大相邻年度摆动", f"{s['max_year_swing_m3']:,.0f} m³"],
            ["期初 / 期末总蓄积", f"{s['initial_stock_m3']:,.0f} / {s['final_stock_m3']:,.0f} m³"],
            ["规划期最低年末蓄积比", f"{s['min_stock_ratio']:.1%}（相对期初）"],
            ["作业小班数", f"{s['stands_treated']}/{s['stands_total']}"
             f"（皆伐 {s['clearcut_stands']}，间伐 {s['thinning_stands']}，择伐 {s['selective_stands']}）"],
        ],
    ))
    lines.append("")

    lines.append("## 二、分年度采伐安排\n")
    rows = []
    for r in plan["annual"]:
        rows.append([
            r["year"], f"{r['harvest_m3']:,.0f}", f"{r['quota_m3']:,.0f}",
            f"{r['quota_usage_ratio']:.0%}", f"{r['revenue_wan']:,.1f}",
            f"{r['stock_end_m3']:,.0f}", f"{r['thinning_m3']:,.0f}",
            f"{r['selective_m3']:,.0f}", f"{r['clearcut_m3']:,.0f}", r["clearcut_count"],
        ])
    lines.append(_md_table(
        ["年份", "采伐m³", "限额m³", "限额使用", "净收益万元", "年末蓄积m³",
         "间伐m³", "择伐m³", "皆伐m³", "皆伐小班"], rows))
    lines.append("")

    lines.append("## 三、小班作业设计\n")
    rows = []
    for sp in plan["stand_plans"]:
        rows.append([
            sp["stand_id"], sp["species"], sp["age"], f"{sp['area_ha']:.1f}",
            f"{sp['volume_m3']:,.0f}", f"{sp['slope_deg']:.1f}",
            "是" if sp["water_protection"] else "",
            sp["operation_cn"], sp["cc_year"] or "—",
            sp["path_label"], f"{sp['harvest_total_m3']:,.0f}", f"{sp['revenue_wan']:,.1f}",
        ])
    lines.append(_md_table(
        ["小班", "树种", "林龄", "面积ha", "蓄积m³", "坡度°", "水源带",
         "作业", "皆伐年", "经营路径", "采伐m³", "净收益万元"], rows))
    lines.append("")

    lines.append("## 四、约束校验（独立复算）\n")
    for c in checks:
        mark = "✅ 通过" if c["passed"] else "❌ 未通过"
        lines.append(f"- **{mark}｜{c['name']}**：{c['detail']}")
    lines.append("")

    lines.append("## 五、收益—平稳权衡（Pareto 前沿）\n")
    method = result.get("tradeoff_method",
                        "加权标量扫描（min -R/R* + λ·C/C*）+ 非支配过滤 + 归一化膝点")
    lines.append(f"方法：{method}。扫描得到一组非劣方案；"
                 "`均衡推荐` 为归一化后距理想点（收益最大、波动最小）最近的膝点；"
                 "`平稳优先` 取前沿中年度波动最低的方案。\n")
    prows = []
    for p in result.get("frontier", []):
        tag = "⭐均衡" if p.get("kind") == "balanced" else {
            "profit": "收益优先", "stable": "平稳优先"}.get(p.get("kind"), p.get("label", ""))
        prows.append([tag, f"{p['total_net_revenue_wan']:,.1f}",
                      f"{p['total_harvest_m3']:,.0f}", f"{p['annual_churn_m3']:,.0f}",
                      f"{p['max_year_swing_m3']:,.0f}", f"{p['min_stock_ratio']:.1%}"])
    lines.append(_md_table(
        ["方案", "总净收益万元", "总采伐m³", "波动合计m³", "最大摆动m³", "最低蓄积比"], prows))
    lines.append("")

    if result.get("warnings"):
        lines.append("## 六、说明与提示\n")
        for w in result["warnings"]:
            lines.append(f"- {w}")
        lines.append("- 本方案数据为虚构，生长、价格、成本与郁闭年限均为规划演示参数，"
                     "落地前需用林场真实二类调查数据与当地采伐规程校准。")
        lines.append("- 邻接等待按「先皆伐小班树种的更新郁闭年限」计；"
                     "实际作业还需考虑道路、集材方式、生态红线与行政审批限额。\n")

    path.write_text("\n".join(lines), encoding="utf-8")


def write_all_outputs(result: dict, out_dir: Path, stem: str = "plan_result") -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    json_path = out_dir / f"{stem}.json"
    json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    written.append(json_path)
    write_annual_csv(result, out_dir / "annual_schedule.csv")
    write_stand_csv(result, out_dir / "stand_schedule.csv")
    write_frontier_csv(result, out_dir / "pareto_frontier.csv")
    write_markdown_report(result, out_dir / "设计方案报告.md")
    written.extend([
        out_dir / "annual_schedule.csv",
        out_dir / "stand_schedule.csv",
        out_dir / "pareto_frontier.csv",
        out_dir / "设计方案报告.md",
    ])
    return written
