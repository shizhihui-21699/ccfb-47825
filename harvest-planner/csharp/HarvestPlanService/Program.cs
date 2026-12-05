using System.Text.Json;
using HarvestPlanService.Services;

var builder = WebApplication.CreateBuilder(args);

builder.Services.AddSingleton<PythonOptimizer>();
builder.Services.ConfigureHttpJsonOptions(options =>
{
    options.SerializerOptions.PropertyNamingPolicy = JsonNamingPolicy.CamelCase;
    options.SerializerOptions.WriteIndented = false;
});

var app = builder.Build();

// 技术员操作台（wwwroot/index.html）
app.UseDefaultFiles();
app.UseStaticFiles();

// 服务健康检查：同时验证 Python + SciPy/HiGHS 求解环境
app.MapGet("/api/health", async (PythonOptimizer optimizer, CancellationToken ct) =>
{
    try
    {
        using var doc = await optimizer.CheckHealthAsync(ct);
        return Results.Content(doc.RootElement.GetRawText(), "application/json; charset=utf-8");
    }
    catch (Exception ex)
    {
        return Results.Json(new { ok = false, service = "HarvestPlanService", error = ex.Message },
            statusCode: StatusCodes.Status502BadGateway);
    }
});

// 虚构林场样例数据（技术员录入界面的初始数据）
app.MapGet("/api/sample", (PythonOptimizer optimizer) =>
{
    var path = optimizer.ResolveSampleDataPath();
    if (path is null)
    {
        return Results.Json(new { ok = false, error = "未找到 data/forest_farm.json" },
            statusCode: StatusCodes.Status404NotFound);
    }
    var json = File.ReadAllText(path);
    return Results.Content(json, "application/json; charset=utf-8");
});

// 完整优化：Pareto 加权扫描 + 三个预设 + 前沿各点完整方案（约 1 分钟）
app.MapPost("/api/plan", async (HttpContext context, PythonOptimizer optimizer, CancellationToken ct) =>
{
    string requestJson;
    using (var reader = new StreamReader(context.Request.Body))
    {
        requestJson = await reader.ReadToEndAsync(ct);
    }
    if (string.IsNullOrWhiteSpace(requestJson))
    {
        return Results.Json(new { ok = false, error = "请求体为空，需要采伐设计请求 JSON" },
            statusCode: StatusCodes.Status400BadRequest);
    }

    string? mode = context.Request.Query["mode"].FirstOrDefault();
    try
    {
        using var doc = JsonDocument.Parse(requestJson);
        if (mode is null && doc.RootElement.TryGetProperty("mode", out var modeEl)
            && modeEl.ValueKind == JsonValueKind.String)
        {
            mode = modeEl.GetString();
        }
    }
    catch (JsonException)
    {
        return Results.Json(new { ok = false, error = "请求 JSON 解析失败" },
            statusCode: StatusCodes.Status400BadRequest);
    }

    try
    {
        var resultJson = await optimizer.SolveAsync(requestJson, mode, null, single: false, ct);
        return Results.Content(resultJson, "application/json; charset=utf-8");
    }
    catch (OptimizerException ex)
    {
        return MapOptimizerError(ex);
    }
    catch (OperationCanceledException)
    {
        return Results.Json(new { ok = false, error = "请求已取消或等待超时" },
            statusCode: StatusCodes.Status504GatewayTimeout);
    }
});

// 单次自定义求解：指定年波动上限 ε（前端可选的“平稳度”微调）
app.MapPost("/api/plan/custom", async (HttpContext context, PythonOptimizer optimizer, CancellationToken ct) =>
{
    string requestJson;
    using (var reader = new StreamReader(context.Request.Body))
    {
        requestJson = await reader.ReadToEndAsync(ct);
    }
    if (string.IsNullOrWhiteSpace(requestJson))
    {
        return Results.Json(new { ok = false, error = "请求体为空" },
            statusCode: StatusCodes.Status400BadRequest);
    }

    double? epsilon = null;
    try
    {
        using var doc = JsonDocument.Parse(requestJson);
        if (doc.RootElement.TryGetProperty("epsilon_churn_m3", out var epsEl)
            && epsEl.ValueKind == JsonValueKind.Number)
        {
            epsilon = epsEl.GetDouble();
        }
    }
    catch (JsonException)
    {
        return Results.Json(new { ok = false, error = "请求 JSON 解析失败" },
            statusCode: StatusCodes.Status400BadRequest);
    }
    if (epsilon is null or <= 0)
    {
        return Results.Json(new { ok = false, error = "需要正的 epsilon_churn_m3（年波动上限 m³）" },
            statusCode: StatusCodes.Status400BadRequest);
    }

    try
    {
        // 从请求中移除 epsilon 字段，避免 Python 端 mode=custom 与显式参数重复
        var resultJson = await optimizer.SolveAsync(requestJson, "custom", epsilon, single: true, ct);
        return Results.Content(resultJson, "application/json; charset=utf-8");
    }
    catch (OptimizerException ex)
    {
        return MapOptimizerError(ex);
    }
    catch (OperationCanceledException)
    {
        return Results.Json(new { ok = false, error = "请求已取消或等待超时" },
            statusCode: StatusCodes.Status504GatewayTimeout);
    }
});

// 单页操作台兜底
app.MapFallbackToFile("index.html");

app.Run();

static IResult MapOptimizerError(OptimizerException ex)
{
    // Python 输入校验失败（exit=3，消息含“输入数据校验失败”）映射为 400
    var status = ex.Message.Contains("校验失败", StringComparison.Ordinal)
        ? StatusCodes.Status400BadRequest
        : ex.ExitCode == -2
            ? StatusCodes.Status504GatewayTimeout
            : StatusCodes.Status502BadGateway;
    return Results.Json(new { ok = false, error = ex.Message, exitCode = ex.ExitCode }, statusCode: status);
}
