using ForestHarvestService.Configuration;
using ForestHarvestService.Endpoints;
using ForestHarvestService.Optimization;
using ForestHarvestService.Serialization;
using System.Text.Encodings.Web;
using System.Text.Json.Serialization;

var builder = WebApplication.CreateBuilder(args);

// 入站 JSON 采用 snake_case（与 Python 优化模块、样例数据字段风格一致），
// 中文等非 ASCII 字符不转义为 \uXXXX。
builder.Services.ConfigureHttpJsonOptions(options =>
{
    options.SerializerOptions.PropertyNamingPolicy = new SnakeCaseNamingPolicy();
    options.SerializerOptions.Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping;
    options.SerializerOptions.DefaultIgnoreCondition = JsonIgnoreCondition.Never;
});

builder.Services.AddOptions<OptimizerOptions>()
    .Bind(builder.Configuration.GetSection(OptimizerOptions.SectionName))
    .ValidateOnStart();
builder.Services.AddSingleton<PythonOptimizerClient>();

var app = builder.Build();

// 统一异常处理：优化模块异常映射为 RFC 9457 问题详情
app.UseExceptionHandler(errorApp =>
{
    errorApp.Run(async context =>
    {
        var exceptionFeature = context.Features.Get<Microsoft.AspNetCore.Diagnostics.IExceptionHandlerFeature>();
        var ex = exceptionFeature?.Error;
        var logger = context.RequestServices.GetRequiredService<ILogger<Program>>();

        int status;
        string errorCode;
        string detail;
        if (ex is OptimizerException oe)
        {
            status = oe.StatusCode;
            errorCode = oe.ErrorCode;
            detail = oe.Message;
            logger.LogWarning(oe, "优化模块调用失败 code={Code}", oe.ErrorCode);
        }
        else if (ex is BadHttpRequestException bre)
        {
            status = StatusCodes.Status400BadRequest;
            errorCode = "bad_request";
            detail = $"请求体无法解析：{bre.Message}";
        }
        else
        {
            status = StatusCodes.Status500InternalServerError;
            errorCode = "internal_error";
            detail = "服务内部错误";
            logger.LogError(ex, "未处理异常");
        }

        context.Response.StatusCode = status;
        context.Response.ContentType = "application/problem+json; charset=utf-8";
        var problem = new
        {
            type = $"https://forest.example/errors/{errorCode}",
            title = errorCode,
            status,
            detail,
            traceId = context.TraceIdentifier,
        };
        await context.Response.WriteAsJsonAsync(problem);
    });
});

// 健康检查：进程存活 + Python 优化模块可用性
app.MapGet("/health", async (PythonOptimizerClient client, CancellationToken ct) =>
{
    var (ok, detail) = await client.CheckHealthAsync(ct);
    var payload = new
    {
        status = ok ? "healthy" : "degraded",
        optimizer = new { available = ok, detail },
        checkedAt = DateTime.UtcNow.ToString("O"),
    };
    return ok ? Results.Ok(payload) : Results.Json(payload, statusCode: StatusCodes.Status503ServiceUnavailable);
});

app.MapGet("/", () => Results.Ok(new
{
    service = "林场采伐作业设计服务",
    version = "1.0.0",
    endpoints = new[]
    {
        "POST /api/v1/harvest-plans           生成分年采伐安排",
        "POST /api/v1/harvest-plans/tradeoff  收益—平稳权衡扫描",
        "GET  /api/v1/species                 查询支持的树种参数",
        "GET  /health                         健康检查",
    },
}));

app.MapHarvestEndpoints();

app.Run();

/// <summary>暴露 Program 类型供集成测试 WebApplicationFactory 使用。</summary>
public partial class Program;
