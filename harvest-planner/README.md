# 林场采伐作业设计服务（C# + Python 优化模块）

面向林场十年采伐作业设计的演示系统：技术员录入每个小班的**树种、林龄、蓄积、坡度**
（以及水源保护带、相邻关系），服务调用 Python 优化模块（MILP，SciPy/HiGHS），
给出 **2027–2036 分年采伐安排**，并在「总收益」与「采伐蓄积年际平稳」之间给出
一条 Pareto 权衡前沿和一个均衡推荐方案。

> 全部林分、价格、成本、限额数据均为**虚构**，仅用于系统演示；落地需用真实二类
> 调查数据与当地采伐规程、采伐限额校准。

## 1. 业务约束如何进入模型

| 业务规则 | 模型表达 |
|---|---|
| 每年采伐蓄积 ≤ 上级下达限额 | 逐年约束 `Σ_p h[p,y]·x[p] ≤ quota_y`（本演示为常数 11000 m³/年） |
| 陡坡（≥25°）/ 水源保护带只能择伐，不能皆伐 | 这些小班**不生成皆伐路径**，候选只有不经营 / 抚育间伐 / 择伐 / 两次择伐 |
| 未到主伐龄不能主伐，但可抚育间伐 | 皆伐路径仅在 `林龄+规划年 ≥ 树种主伐龄` 的年份生成；间伐路径仅在 `林龄+规划年 < 主伐龄` 的年份生成 |
| 相邻皆伐小班要等前者更新造林郁闭后才能再伐 | 对每条邻接边、每对皆伐年份 `(t,u)` 加冲突行 `z[a,t]+z[b,u] ≤ 1`，间隔不足先伐树种的 `closure_years`（杉木 5 / 马尾松 6 / 栎类 8 年）即禁止 |
| 年际要平稳 | 辅助变量 `d_y ≥ |H_{y+1}-H_y|`；加权扫描目标含 `λ·Σd/C*`，或用 ε 约束 `Σd ≤ ε` 做单次自定义求解 |
| 收益与平稳没有唯一最优 | 加权标量扫描 7 个 λ + 收益锚点 + 平稳精算 → 非支配过滤 + 去重 → 归一化膝点推荐；前端可点击前沿任一点查看完整方案 |
| 平稳解不能退化为「全场不砍」 | 可选「十年总采伐 ≥ 限额总量 × 完成率」硬约束（演示数据默认 50%） |

每个小班的候选方案是一条**预先模拟好的十年经营路径**（不经营 / 间伐 / 择伐 / 皆伐 /
间伐后皆伐 / 两次择伐，含采伐强度档位），路径逐年算了采伐量、分作业类型采伐量、
年末蓄积、净收益与皆伐年份。全局模型为「每个小班恰好选一条路径」的 0-1 规划：

- 决策变量：`x[p]`（选路径，约 1300+ 条）、`z[s,y]`（小班-年皆伐指示，24×10）、
  `d[y]`（年波动绝对值辅助，9 个连续变量）；
- 约束约 3600 行，其中邻接郁闭等待冲突行约 3300 行；HiGHS 单次求解多在 1 秒内，
  带平稳权重的扫描点设 6–20s 时间上限与 2–5% 间隙，**完整一次 Pareto 扫描约 1 分钟**。

## 2. 架构

```
浏览器操作台 (csharp/HarvestPlanService/wwwroot/index.html, 原生 JS + 内联 SVG)
   │  POST /api/plan            （录入表 JSON + 参数）
   │  POST /api/plan/custom     （指定 ε 波动上限的单次求解）
   │  GET  /api/sample          （虚构数据 data/forest_farm.json）
   │  GET  /api/health         （Python + SciPy/HiGHS 环境）
   ▼
C# ASP.NET Core 服务 (csharp/HarvestPlanService)
   ├── Program.cs                端点、静态页面、错误码映射
   └── Services/PythonOptimizer.cs
          定位仓库 .venv/bin/python 或 HARVEST_PYTHON；以子进程执行
          `python -m forest_planner.cli solve --input req.json --output result.json ...`
          临时目录隔离、超时（默认 240s）、退出码/ stderr 映射、结果 JSON 透传
   │  子进程（stdin/文件契约 = snake_case JSON）
   ▼
Python 优化模块 (python/forest_planner)
   ├── model.py            数据契约 / 请求校验（兼容 camelCase）
   ├── synthetic_data.py   虚构青川林场：24 小班、6×4 网格+不规则邻接、
   │                       6 个沿河水源带、5 个北山陡坡、3 树种参数
   ├── growth.py           生长/收益模拟 + 小班级候选路径枚举
   ├── optimizer.py        SciPy milp(HiGHS) 建模、加权 Pareto 扫描、膝点选方案
   ├── validate.py         独立复算 7 类硬约束（不信任求解器）
   ├── report.py           写出 JSON / 3 个 CSV / Markdown 报告
   └── cli.py              health / solve 命令行入口
```

C# 与 Python 之间是**文件式 JSON 契约**（字段 snake_case，C# 端原样透传，
前端按同一契约渲染），Python 模块也可脱离 C# 单独使用。

## 3. 目录

```
harvest-planner/
├── README.md
├── run_demo.sh                 # 一键：建 venv、装依赖、生成数据、优化、自检、编译 C#
├── data/forest_farm.json       # 虚构林场数据（24 小班，C# 与 Python 共用）
├── python/
│   ├── requirements.txt       # numpy / scipy
│   ├── forest_planner/         # 优化包（见上）
│   └── tests/test_constraints.py  # 端到端约束自检（退出码 0/1）
├── csharp/HarvestPlanService/  # ASP.NET Core (.NET 11) 服务 + wwwroot 操作台
└── outputs/                    # 运行产物：plan_result.json、CSV、设计方案报告.md、test_result.json
```

## 4. 快速开始

### 方式 A：一键脚本（macOS / Linux，需要 python3.13+ 与 dotnet SDK）

```bash
cd harvest-planner
./run_demo.sh
```

脚本会：创建 `.venv` 并安装 SciPy → 生成虚构数据 → 运行完整 Pareto 优化并写出
`outputs/` 报告 → 跑约束自检 → `dotnet build` 编译 C# 服务。

### 方式 B：分步

```bash
# 1) Python 环境
cd python
/opt/homebrew/bin/python3.13 -m venv ../.venv      # 或 python3 -m venv ../.venv
../.venv/bin/pip install -r requirements.txt

# 2) 生成虚构数据（已随仓库提供，可跳过）
../.venv/bin/python -m forest_planner.synthetic_data --out ../data/forest_farm.json

# 3) 求解（完整权衡扫描，产物写到 ../outputs/）
../.venv/bin/python -m forest_planner.cli solve \
    --input ../data/forest_farm.json \
    --output ../outputs/plan_result.json --mode balanced

# 4) 约束自检
../.venv/bin/python tests/test_constraints.py

# 5) 启动 C# 服务
cd ../csharp/HarvestPlanService
dotnet run
# 浏览器打开 http://127.0.0.1:5180 （页面会自动载入虚构数据并求解一次）
```

Python 解释器位置可用环境变量覆盖：`HARVEST_PYTHON=/path/to/python`、
`HARVEST_REPO_ROOT=/path/to/harvest-planner`；C# 配置节 `Optimizer` 也可设置
`PythonExecutable` / `RepoRoot` / `TimeoutSeconds`。

### 调用 API

```bash
curl -s http://127.0.0.1:5180/api/health
curl -s http://127.0.0.1:5180/api/sample -o sample.json
curl -s -X POST http://127.0.0.1:5180/api/plan \
     -H 'Content-Type: application/json' \
     --data @data/forest_farm.json -o result.json
# 自定义平稳度（年波动上限 1000 m³，单次求解）
python3 -c "import json;d=json.load(open('data/forest_farm.json'));d['epsilon_churn_m3']=1000;print(json.dumps(d,ensure_ascii=False))" \
  | curl -s -X POST http://127.0.0.1:5180/api/plan/custom \
      -H 'Content-Type: application/json' --data-binary @- -o custom.json
```

`POST /api/plan` 返回的信封关键字段：

- `plan`：按请求 `mode`（profit/balanced/stable）选中的完整方案（含 `annual`、
  `stand_plans[].yearly`、`constraint_checks`、`summary`）；
- `presets`：三个预设的完整方案；
- `frontier[]`：非支配权衡点，每个点内嵌 `plan`（前端点图切换无需再次求解）；
- `model_stats`：规模与耗时；`warnings`：受限立地 / 幼龄林提示。

## 5. 虚构数据上的验证结果（种子 20261206）

24 个小班、883.7 ha、现状蓄积 129,102 m³；年度限额 11,000 m³；
11 个小班为陡坡/水源带（仅择伐），6 个小班规划期内始终未达主伐龄。

完整扫描得到 4 个非劣方案，**全部通过 `validate.py` 的 7 项独立校验**
（限额 / 立地限制 / 主伐龄 / 邻接郁闭等待 / 汇总一致 / 年份完整 / 覆盖）：

| 方案 | 十年净收益 | 十年采伐 | 年波动 Σ\|ΔH\| | 最大摆动 | 最低蓄积比 |
|---|---:|---:|---:|---:|---:|
| 收益优先 | 8,166 万元 | 106,916 m³ | 3,018 m³ | 641 m³ | ~65% |
| 权衡点 | 8,160 万元 | — | 1,575 m³ | — | — |
| **⭐ 均衡推荐** | **8,125 万元** | **106,227 m³** | **829 m³** | **~490 m³** | ~64% |
| 平稳优先 | 8,024 万元 | 104,321 m³ | 664 m³ | ~360 m³ | ~65% |

均衡方案的年度采伐保持在约 10.4k–10.9k m³（限额使用率 95–99%），
7 个皆伐小班在 10 年内空间错峰，任意相邻皆伐间隔都满足对应树种的郁闭等待期；
11 个受限小班全部安排择伐 / 两次择伐 / 抚育，无一皆伐；幼龄小班（如 XB-05 杉木 12 龄、
XB-12 杉木 8 龄）只安排抚育间伐。详细分年表与小班矩阵见
`outputs/设计方案报告.md`、`outputs/annual_schedule.csv`、`outputs/stand_schedule.csv`、
`outputs/pareto_frontier.csv`。

> 说明：扫描中带平稳权重的求解使用了时间上限（6–20s）与 2–5% 相对间隙，
> 返回的是高质量可行解而非严格最优证明；收益端锚点为 HiGHS 最优。
> 对规划设计场景，方案均经独立约束复算，可行性是确定的。

## 6. 接入真实林场数据

- 替换 `data/forest_farm.json`（或让技术员在页面表格中录入后提交）：
  `stands[].adjacent` 需给出共享边界的小班 ID（系统会归一化无向边并校验存在性）；
  `species` 可扩展树种及其 `main_age / closure_years / mai_peak / 价格 / 成本`；
- 若限额分年不同，可把 `model.py` 的 `annual_quota_m3` 扩展为 `quota_by_year`
  （optimizer 第 3 类约束按年取值即可）；
- 规模放大到数百个小班时，路径枚举与 MILP 仍可承受（路径数随「年份×强度档」
  线性增长）；必要时减少强度档位、对扫描点并行或放宽间隙；
- C# 侧可继续加：认证与多林场租户、方案版本管理与审批流、把结果写入数据库 /
  推送到 GIS、导出采伐许可证台账等——Python 模块的 JSON 契约保持不变。

## 7. 技术栈

- Python 3.13 + NumPy + SciPy（`scipy.optimize.milp` → HiGHS），无其他重依赖；
- C# / ASP.NET Core minimal API（.NET 11），`Process` 子进程编排，无 NuGet 包；
- 前端为单文件原生 HTML/CSS/JS + 内联 SVG 图表，无外部 CDN，离线可用。
