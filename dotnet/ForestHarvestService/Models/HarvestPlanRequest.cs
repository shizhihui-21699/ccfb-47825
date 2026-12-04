namespace ForestHarvestService.Models;

/// <summary>技术员录入的小班数据（请求体）。</summary>
public sealed record CompartmentRequest
{
    public string Id { get; init; } = "";
    public string Species { get; init; } = "";
    public int Age { get; init; }
    public double AreaHa { get; init; }
    public double VolumeM3 { get; init; }
    public double SlopeDeg { get; init; }
    public bool IsWaterProtection { get; init; }
    public List<string> Neighbors { get; init; } = new();
}

/// <summary>规划参数；全部可选，缺省时由 Python 侧 PlanSettings 提供默认值。</summary>
public sealed class PlanSettingsRequest
{
    public int? HorizonYears { get; init; }
    public double? AnnualQuotaM3 { get; init; }
    public double? SteepSlopeDeg { get; init; }
    public int? GreenupYears { get; init; }
    public double? StabilityTolerance { get; init; }
    public double? RevenueWeight { get; init; }
    public double? ThinningIntensity { get; init; }
    public double? SelectionIntensity { get; init; }
    public double? ThinningRevenueRatio { get; init; }
    public double? SelectionRevenueRatio { get; init; }
    public int? RestYearsPartial { get; init; }
    public int? Restarts { get; init; }
    public int? RngSeed { get; init; }
    public List<double>? TradeoffAlphas { get; init; }
}

/// <summary>采伐作业设计请求。</summary>
public sealed class HarvestPlanRequest
{
    public List<CompartmentRequest> Compartments { get; init; } = new();
    public PlanSettingsRequest? Settings { get; init; }
}
