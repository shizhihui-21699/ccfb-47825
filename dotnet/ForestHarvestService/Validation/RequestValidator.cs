using ForestHarvestService.Models;

namespace ForestHarvestService.Validation;

/// <summary>
/// C# 侧输入预校验：在调用 Python 前拦截格式、范围与邻接一致性问题。
/// Python 侧仍会独立做权威校验，这里只负责快速失败与友好提示。
/// </summary>
public static class RequestValidator
{
    public static List<string> Validate(HarvestPlanRequest request)
    {
        var errors = new List<string>();

        if (request.Compartments is null || request.Compartments.Count == 0)
        {
            errors.Add("compartments 必须为非空数组");
            return errors;
        }

        var ids = new HashSet<string>();
        foreach (var c in request.Compartments)
        {
            if (string.IsNullOrWhiteSpace(c.Id))
            {
                errors.Add("存在缺少 id 的小班");
                continue;
            }
            if (!ids.Add(c.Id))
            {
                errors.Add($"小班 id 重复：{c.Id}");
            }
            if (string.IsNullOrWhiteSpace(c.Species))
            {
                errors.Add($"小班 {c.Id} 缺少树种 species");
            }
            if (c.Age < 0)
            {
                errors.Add($"小班 {c.Id} 林龄不能为负");
            }
            if (c.AreaHa <= 0)
            {
                errors.Add($"小班 {c.Id} 面积必须为正数");
            }
            if (c.VolumeM3 < 0)
            {
                errors.Add($"小班 {c.Id} 蓄积不能为负");
            }
            if (c.SlopeDeg < 0 || c.SlopeDeg > 90)
            {
                errors.Add($"小班 {c.Id} 坡度应在 0~90 度之间");
            }
        }

        // 邻接关系：引用存在性 + 双向一致性
        var byId = request.Compartments.ToDictionary(c => c.Id, c => c);
        foreach (var c in request.Compartments)
        {
            if (string.IsNullOrWhiteSpace(c.Id))
            {
                continue;
            }
            var neighborSet = new HashSet<string>(c.Neighbors ?? new List<string>());
            foreach (var n in neighborSet)
            {
                if (!ids.Contains(n))
                {
                    errors.Add($"小班 {c.Id} 引用了不存在的相邻小班 {n}");
                    continue;
                }
                var reverse = byId[n].Neighbors ?? new List<string>();
                if (!reverse.Contains(c.Id))
                {
                    errors.Add($"邻接关系不是双向的：小班 {c.Id} 登记了 {n}，但反向缺失");
                }
            }
        }

        var st = request.Settings;
        if (st is not null)
        {
            if (st.HorizonYears is < 1 or > 30)
            {
                errors.Add("settings.horizonYears 应在 1~30 之间");
            }
            if (st.AnnualQuotaM3 is <= 0)
            {
                errors.Add("settings.annualQuotaM3 必须为正数");
            }
            if (st.RevenueWeight is < 0 or > 1)
            {
                errors.Add("settings.revenueWeight 应在 [0,1] 区间");
            }
            if (st.GreenupYears is < 0)
            {
                errors.Add("settings.greenupYears 不能为负");
            }
            if (st.ThinningIntensity is <= 0 or >= 1)
            {
                errors.Add("settings.thinningIntensity 应在 (0,1) 区间");
            }
            if (st.SelectionIntensity is <= 0 or >= 1)
            {
                errors.Add("settings.selectionIntensity 应在 (0,1) 区间");
            }
            if (st.StabilityTolerance is <= 0 or > 1)
            {
                errors.Add("settings.stabilityTolerance 应在 (0,1] 区间（或留空表示软目标）");
            }
            if (st.Restarts is < 1 or > 50)
            {
                errors.Add("settings.restarts 应在 1~50 之间");
            }
            if (st.TradeoffAlphas is not null)
            {
                if (st.TradeoffAlphas.Count == 0)
                {
                    errors.Add("settings.tradeoffAlphas 不能为空数组");
                }
                else if (st.TradeoffAlphas.Any(a => a < 0 || a > 1))
                {
                    errors.Add("settings.tradeoffAlphas 中每个权重都应在 [0,1] 区间");
                }
            }
        }

        return errors;
    }
}
