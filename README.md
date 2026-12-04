# 林场采伐作业设计服务

技术员录入小班的 **树种、林龄、蓄积、坡度**，服务给出未来十年的 **分年采伐安排**
（皆伐 / 择伐 / 抚育间伐），并在 **总收益** 与 **年际蓄积稳定** 之间提供可解释的权衡方案。

- **C# / ASP.NET Core Minimal API**：HTTP 服务、输入校验、进程编排、错误映射
- **Python 优化模块（纯标准库，零第三方依赖）**：生长模型 + GRASP 多起点启发式 + 局部搜索 + 独立约束复核

---

## 1. 业务约束如何建模

| 业务规则 | 建模方式 | 性质 |
| --- | --- | --- |
| 皆伐小班的相邻小班，须等前者更新造林郁闭后才能再伐 | 相邻小班皆伐年份间隔必须 `> greenup_years`（默认 4 年），即绿带约束 | 硬约束 |
| 每年采伐蓄积不超过上级限额 | 每年合计采伐量 `≤ annual_quota_m3` | 硬约束 |
| 坡度过陡 / 水源保护带只能择伐不能皆伐 | `slope_deg > steep_slope_deg` 或 `is_water_protection` 的小班禁止皆伐，只安排择伐（未成熟时兜底为间伐） | 硬约束 |
| 未到主伐龄不能主伐，但可抚育间伐 | 林龄 `< rotation_age` 禁止皆伐；达到 `thinning_min_age` 可间伐，达到成熟龄可择伐 | 硬约束 |
| 同一小班两次部分采伐不能太密集 | 两次择伐/间伐间隔 `≥ rest_years_partial`（默认 4 年） | 硬约束 |
| 年际采伐量要平稳 | 平均绝对偏差率 `MAD` 作为软目标；也可设 `stability_tolerance` 变成硬约束（不可行会显式报 `infeasible`） | 软/硬可选 |
| 总收益最大化 | 出材量 × 树种单价 × 作业类型折算系数 | 软目标 |

### 为什么没有唯一最优

总收益与年际平稳天然冲突：把成熟林集中在价高年份皆伐收益高但年度波动大；
摊平到每年则牺牲部分收益。系统不假装存在唯一最优，而是：

1. 用权重 `alpha = revenue_weight`（0=纯平稳，1=纯收益）合成单一打分；
2. `/tradeoff` 端点在一组 alpha 上分别求解，输出 **Pareto 非支配前沿**，由决策者按偏好选点。

### 林分生长模型

采用 Chapman–Richards 曲线 `V_ha(age) = θ·(1−e^(−k·age))^p`，
并按每个小班录入的（当前林龄, 当前蓄积）做等比例标定，保证基准年与录入值完全一致；
皆伐更新后的林分按未标定的树种通用曲线从林龄 0 重新生长。

---

## 2. 目录结构

```
.
├── python/                         # Python 优化模块（纯标准库）
│   ├── forest_cli.py               # CLI 入口：solve / tradeoff / species
│   ├── forest_optimizer/
│   │   ├── models.py               # 数据模型与规划参数
│   │   ├── growth.py               # 树种参数表 + 生长模型
│   │   ├── solver.py               # GRASP 构造 + 局部搜索求解器
│   │   ├── validator.py            # 独立约束复核（与求解逻辑分离）
│   │   ├── tradeoff.py             # 收益—平稳权衡扫描 + Pareto 前沿
│   │   ├── io_utils.py             # JSON 解析/序列化/输入校验
│   │   └── data/species.json       # 树种经济与生长参数
│   ├── scripts/generate_sample_data.py
│   └── tests/test_solver.py        # 20 个 unittest 用例
├── dotnet/
│   ├── ForestHarvest.slnx
│   ├── ForestHarvestService/       # ASP.NET Core 服务（主项目零外部包）
│   └── ForestHarvestService.Tests/ # xUnit + Mvc.Testing（16 个用例，含真实 Python 联调）
├── sample_data/sample_request.json # 虚构的 48 小班样例（6×8 网格）
└── scripts/                        # 数据生成与冒烟测试脚本
```

---

## 3. 运行环境

- .NET SDK 11（`net11.0`）
- Python 3.13+（开发验证使用 3.15），**无需 pip 安装任何包**
- 全程可离线运行（NuGet 包使用本地缓存）

---

## 4. 快速开始

### 4.1 生成虚构样例数据

```bash
./scripts/generate-sample.sh
# 生成 sample_data/sample_request.json：48 个小班、含邻接/陡坡/水源保护带
```

### 4.2 直接运行 Python 模块

```bash
# 单次求解（JSON 经 stdin/stdout）
python3 -I python/forest_cli.py solve < sample_data/sample_request.json

# 收益—平稳权衡扫描
python3 -I python/forest_cli.py tradeoff < sample_data/sample_request.json

# 查看树种参数表
python3 -I python/forest_cli.py species
```

> 始终以隔离模式 `-I` 调用，避免脚本目录/当前目录下的同名模块（如伪造的 `json.py`）被注入。

### 4.3 启动 C# 服务

```bash
dotnet run --project dotnet/ForestHarvestService
# 默认监听 http://localhost:5080（见 Properties/launchSettings.json）
```

### 4.4 一键冒烟测试

```bash
./scripts/smoke-test.sh
```

---

## 5. HTTP API

### `POST /api/v1/harvest-plans` — 生成分年采伐安排

请求体：

```json
{
  "compartments": [
    {
      "id": "XB-01-01",
      "species": "杉木",
      "age": 22,
      "area_ha": 8.5,
      "volume_m3": 920.0,
      "slope_deg": 18.0,
      "is_water_protection": false,
      "neighbors": ["XB-01-02", "XB-02-01"]
    }
  ],
  "settings": {
    "horizon_years": 10,
    "annual_quota_m3": 5600.0,
    "greenup_years": 4,
    "steep_slope_deg": 25.0,
    "revenue_weight": 0.5,
    "restarts": 3
  }
}
```

响应关键字段：

- `status`：`ok`（满足全部硬约束）/ `infeasible`（硬约束不可行，见 `violations`）
- `objectives`：总收益、总采伐、`stability_mad_ratio`（越小越平稳）、限额利用率、综合得分
- `annual_plan`：每年采伐量、收益、限额占用率
- `compartment_schedule`：每个小班每次作业的年份、类型、林龄、采伐量、收益
- `violations`：独立约束复核发现的问题（正常为空）

### `POST /api/v1/harvest-plans/tradeoff` — 权衡扫描

请求体同上，可在 `settings.tradeoff_alphas` 自定义权重列表（默认 `[0, .25, .5, .75, 1]`）。
返回每个权重点的方案与 `pareto_front_alphas`（非支配方案）。

### `GET /api/v1/species` — 树种参数表

### `GET /health` — 健康检查（含 Python 模块可用性探测）

### 错误响应

统一为 RFC 9457 问题详情（`application/problem+json`）：

| HTTP | error code | 含义 |
| --- | --- | --- |
| 400 | `validation_error` / 校验问题 | 输入不合法（C# 预校验或 Python 权威校验） |
| 502 | `optimizer_bad_response` / `optimizer_error` | Python 返回异常或不可解析 |
| 503 | `optimizer_unavailable` | Python 进程无法启动 / 脚本缺失 |
| 504 | `optimizer_timeout` | 超过 `TimeoutSeconds` |

---

## 6. 求解算法

问题本质是带绿带约束的多年度组合优化（类似空间收获调度），属于 NP 难。在无第三方求解器
（ortools/pulp 均不可用）的约束下，采用：

1. **GRASP 随机构造**：按价值密度 + 随机化优先级，为皆伐准入小班生成满足绿带约束的年份安排；
2. **平衡式部分采伐调度**：对择伐/间伐，按“约束最紧优先 + alpha 混合评分（单位收益 vs 年份负载）
   + 尾部年限惩罚”逐作业落位，显式响应收益/平稳权重；
3. **局部搜索**：在皆伐年份安排上做移动 / 插入 / 剔除 / 成对交换四类邻域的最陡下降；
4. **多起点**：`restarts` 个独立随机起点取最优，默认确定性种子保证结果可复现；
5. **独立复核**：`validator.py` 从原始输入重放林分状态，逐条核对硬约束，避免求解器“自证正确”。

---

## 7. 运行测试

```bash
# Python（20 个）
python3 -I python/tests/test_solver.py

# C#（16 个，集成测试会真实启动服务并调用 Python）
dotnet test dotnet/ForestHarvestService.Tests
```

---

## 8. 关键配置（appsettings.json → Optimizer）

| 键 | 说明 | 默认 |
| --- | --- | --- |
| `PythonExecutable` | Python 可执行文件 | `python3` |
| `ScriptPath` | `forest_cli.py` 路径（相对路径会自动向上查找） | `python/forest_cli.py` |
| `TimeoutSeconds` | 单次调用超时 | `120` |
| `MaxOutputBytes` | 进程输出大小上限 | `32 MiB` |

也可用环境变量覆盖，例如 `Optimizer__PythonExecutable=/usr/bin/python3`。
