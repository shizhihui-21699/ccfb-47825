using ForestHarvestService.Configuration;
using ForestHarvestService.Models;
using ForestHarvestService.Serialization;
using ForestHarvestService.Validation;
using Xunit;

namespace ForestHarvestService.Tests;

/// <summary>不依赖网络/Python 的纯单元测试：命名策略、校验器、路径解析。</summary>
public sealed class CoreLogicTests
{
    [Theory]
    [InlineData("AreaHa", "area_ha")]
    [InlineData("VolumeM3", "volume_m3")]
    [InlineData("IsWaterProtection", "is_water_protection")]
    [InlineData("Id", "id")]
    [InlineData("AnnualQuotaM3", "annual_quota_m3")]
    public void SnakeCasePolicy_ConvertsNames(string input, string expected)
    {
        var policy = new Serialization.SnakeCaseNamingPolicy();
        Assert.Equal(expected, policy.ConvertName(input));
    }

    [Fact]
    public void Validator_AcceptsWellFormedRequest()
    {
        var req = new Models.HarvestPlanRequest
        {
            Compartments = new()
            {
                new() { Id = "A", Species = "杉木", Age = 30, AreaHa = 5, VolumeM3 = 400, SlopeDeg = 15, Neighbors = new() { "B" } },
                new() { Id = "B", Species = "杉木", Age = 30, AreaHa = 5, VolumeM3 = 400, SlopeDeg = 15, Neighbors = new() { "A" } },
            },
        };
        Assert.Empty(Validation.RequestValidator.Validate(req));
    }

    [Fact]
    public void Validator_RejectsNegativeAreaAndNonReciprocalNeighbor()
    {
        var req = new Models.HarvestPlanRequest
        {
            Compartments = new()
            {
                new() { Id = "A", Species = "杉木", Age = 30, AreaHa = -1, VolumeM3 = 400, SlopeDeg = 15, Neighbors = new() { "B" } },
                new() { Id = "B", Species = "杉木", Age = 30, AreaHa = 5, VolumeM3 = 400, SlopeDeg = 15, Neighbors = new() },
            },
        };
        var errors = Validation.RequestValidator.Validate(req);
        Assert.Contains(errors, e => e.Contains("面积"));
        Assert.Contains(errors, e => e.Contains("双向"));
    }

    [Fact]
    public void Validator_RejectsOutOfRangeWeight()
    {
        var req = new Models.HarvestPlanRequest
        {
            Compartments = new()
            {
                new() { Id = "A", Species = "杉木", Age = 30, AreaHa = 5, VolumeM3 = 400, SlopeDeg = 15 },
            },
            Settings = new() { RevenueWeight = 1.5 },
        };
        Assert.Contains(Validation.RequestValidator.Validate(req), e => e.Contains("revenueWeight"));
    }

    [Fact]
    public void PathResolver_FindsScriptByWalkingUp()
    {
        // 从测试程序集目录向上应能定位仓库中的 python/forest_cli.py
        var resolved = Configuration.OptimizerPaths.ResolveScriptPath(
            "python/forest_cli.py",
            AppContext.BaseDirectory,
            AppContext.BaseDirectory);
        Assert.True(File.Exists(resolved), $"未能解析到脚本，实际得到：{resolved}");
        Assert.EndsWith("forest_cli.py", resolved);
    }
}
