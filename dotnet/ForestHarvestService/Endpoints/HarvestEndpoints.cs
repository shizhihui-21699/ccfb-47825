using System.Text.Json;
using ForestHarvestService.Models;
using ForestHarvestService.Optimization;
using ForestHarvestService.Serialization;
using ForestHarvestService.Validation;
using Microsoft.AspNetCore.Http;

namespace ForestHarvestService.Endpoints;

/// <summary>采伐作业设计相关的 Minimal API 端点。</summary>
public static class HarvestEndpoints
{
    public static void MapHarvestEndpoints(this IEndpointRouteBuilder app)
    {
        var group = app.MapGroup("/api/v1");

        group.MapPost("/harvest-plans", Solve)
            .WithName("CreateHarvestPlan")
            .WithDisplayName("生成分年采伐安排");

        group.MapPost("/harvest-plans/tradeoff", Tradeoff)
            .WithName("CreateTradeoff")
            .WithDisplayName("收益—平稳权衡扫描");

        group.MapGet("/species", Species)
            .WithName("ListSpecies")
            .WithDisplayName("查询支持的树种参数");
    }

    private static IResult? ValidateOrNull(HarvestPlanRequest request)
    {
        var validationErrors = RequestValidator.Validate(request);
        if (validationErrors.Count == 0)
        {
            return null;
        }
        var errors = new Dictionary<string, string[]>
        {
            ["request"] = validationErrors.ToArray(),
        };
        return Results.ValidationProblem(errors, title: "输入数据校验失败");
    }

    private static async Task<IResult> Solve(
        HarvestPlanRequest request,
        PythonOptimizerClient client,
        CancellationToken ct)
    {
        var bad = ValidateOrNull(request);
        if (bad is not null)
        {
            return bad;
        }

        var json = OptimizerJson.SerializeRequest(request);
        using var doc = await client.SolveAsync(json, ct);
        return Results.Ok(doc.RootElement.Clone());
    }

    private static async Task<IResult> Tradeoff(
        HarvestPlanRequest request,
        PythonOptimizerClient client,
        CancellationToken ct)
    {
        var bad = ValidateOrNull(request);
        if (bad is not null)
        {
            return bad;
        }

        var json = OptimizerJson.SerializeRequest(request);
        using var doc = await client.TradeoffAsync(json, ct);
        return Results.Ok(doc.RootElement.Clone());
    }

    private static async Task<IResult> Species(PythonOptimizerClient client, CancellationToken ct)
    {
        using var doc = await client.SpeciesAsync(ct);
        return Results.Ok(doc.RootElement.Clone());
    }
}
