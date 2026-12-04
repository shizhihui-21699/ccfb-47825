using System.Net;
using System.Text.Json;
using Microsoft.AspNetCore.Mvc.Testing;
using Xunit;

namespace ForestHarvestService.Tests;

/// <summary>
/// 端到端集成测试：真实启动服务并调用 Python 优化模块。
/// 依赖本机 python3 与仓库内 python/forest_cli.py。
/// </summary>
public sealed class ApiIntegrationTests : IClassFixture<WebApplicationFactory<Program>>
{
    private readonly WebApplicationFactory<Program> _factory;

    public ApiIntegrationTests(WebApplicationFactory<Program> factory)
    {
        _factory = factory;
    }

    private const string ValidRequest = """
    {
      "compartments": [
        {"id":"A","species":"杉木","age":30,"area_ha":6.0,"volume_m3":700.0,"slope_deg":15.0,"neighbors":["B","C"]},
        {"id":"B","species":"马尾松","age":35,"area_ha":7.0,"volume_m3":750.0,"slope_deg":18.0,"neighbors":["A","D"]},
        {"id":"C","species":"杉木","age":18,"area_ha":5.0,"volume_m3":350.0,"slope_deg":30.0,"neighbors":["A","D"]},
        {"id":"D","species":"阔叶树","age":45,"area_ha":8.0,"volume_m3":900.0,"slope_deg":12.0,"is_water_protection":true,"neighbors":["B","C"]}
      ],
      "settings": { "horizon_years": 10, "annual_quota_m3": 1200.0, "greenup_years": 4, "restarts": 2, "rng_seed": 7 }
    }
    """;

    private static StringContent Json(string body) =>
        new(body, System.Text.Encoding.UTF8, "application/json");

    [Fact]
    public async Task Health_ReportsHealthy()
    {
        using var client = _factory.CreateClient();
        using var resp = await client.GetAsync("/health");
        Assert.Equal(HttpStatusCode.OK, resp.StatusCode);
        using var doc = JsonDocument.Parse(await resp.Content.ReadAsStringAsync());
        Assert.Equal("healthy", doc.RootElement.GetProperty("status").GetString());
        Assert.True(doc.RootElement.GetProperty("optimizer").GetProperty("available").GetBoolean());
    }

    [Fact]
    public async Task Species_ListsFourCatalogEntries()
    {
        using var client = _factory.CreateClient();
        using var resp = await client.GetAsync("/api/v1/species");
        resp.EnsureSuccessStatusCode();
        using var doc = JsonDocument.Parse(await resp.Content.ReadAsStringAsync());
        Assert.Equal(4, doc.RootElement.GetProperty("species").GetArrayLength());
    }

    [Fact]
    public async Task Solve_ValidRequest_ReturnsFeasibleTenYearPlanWithinQuota()
    {
        using var client = _factory.CreateClient();
        using var resp = await client.PostAsync("/api/v1/harvest-plans", Json(ValidRequest));
        resp.EnsureSuccessStatusCode();
        using var doc = JsonDocument.Parse(await resp.Content.ReadAsStringAsync());
        var root = doc.RootElement;

        Assert.Equal("ok", root.GetProperty("status").GetString());
        Assert.Equal(0, root.GetProperty("violations").GetArrayLength());

        var annual = root.GetProperty("annual_plan");
        Assert.Equal(10, annual.GetArrayLength());
        foreach (var year in annual.EnumerateArray())
        {
            var used = year.GetProperty("quota_used_ratio").GetDouble();
            Assert.True(used <= 1.0001, $"年限额被突破：{used}");
        }

        // 陡坡 C 与水源保护带 D 不得出现皆伐
        foreach (var ev in root.GetProperty("compartment_schedule").EnumerateArray())
        {
            if (ev.GetProperty("operation").GetString() == "clearcut")
            {
                var cid = ev.GetProperty("compartment_id").GetString();
                Assert.DoesNotContain(cid, new[] { "C", "D" });
            }
        }
    }

    [Fact]
    public async Task Solve_NegativeArea_ReturnsValidationProblem()
    {
        using var client = _factory.CreateClient();
        var body = """{"compartments":[{"id":"A","species":"杉木","age":30,"area_ha":-1,"volume_m3":300,"slope_deg":10,"neighbors":[]}]}""";
        using var resp = await client.PostAsync("/api/v1/harvest-plans", Json(body));
        Assert.Equal(HttpStatusCode.BadRequest, resp.StatusCode);
        using var doc = JsonDocument.Parse(await resp.Content.ReadAsStringAsync());
        Assert.True(doc.RootElement.TryGetProperty("errors", out _));
    }

    [Fact]
    public async Task Solve_UnknownSpecies_ReturnsValidationErrorFromPython()
    {
        using var client = _factory.CreateClient();
        var body = """{"compartments":[{"id":"A","species":"火星松","age":30,"area_ha":5,"volume_m3":300,"slope_deg":10,"neighbors":[]}]}""";
        using var resp = await client.PostAsync("/api/v1/harvest-plans", Json(body));
        Assert.Equal(HttpStatusCode.BadRequest, resp.StatusCode);
        using var doc = JsonDocument.Parse(await resp.Content.ReadAsStringAsync());
        Assert.Equal("validation_error", doc.RootElement.GetProperty("title").GetString());
    }

    [Fact]
    public async Task Solve_MalformedJson_ReturnsBadRequest()
    {
        using var client = _factory.CreateClient();
        using var resp = await client.PostAsync("/api/v1/harvest-plans", Json("{not json"));
        Assert.Equal(HttpStatusCode.BadRequest, resp.StatusCode);
    }

    [Fact]
    public async Task Tradeoff_ReturnsParetoFront()
    {
        using var client = _factory.CreateClient();
        using var resp = await client.PostAsync("/api/v1/harvest-plans/tradeoff", Json(ValidRequest));
        resp.EnsureSuccessStatusCode();
        using var doc = JsonDocument.Parse(await resp.Content.ReadAsStringAsync());
        var points = doc.RootElement.GetProperty("tradeoff_points");
        Assert.True(points.GetArrayLength() >= 3);
        Assert.True(doc.RootElement.GetProperty("pareto_front_alphas").GetArrayLength() >= 1);
    }
}
