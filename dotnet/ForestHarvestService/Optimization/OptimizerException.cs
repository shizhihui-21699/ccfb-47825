namespace ForestHarvestService.Optimization;

/// <summary>Python 优化模块调用失败的统一异常，由全局处理器映射为 HTTP 响应。</summary>
public sealed class OptimizerException : Exception
{
    /// <summary>建议的 HTTP 状态码。</summary>
    public int StatusCode { get; }

    /// <summary>面向调用方的稳定错误代码（英文短标识）。</summary>
    public string ErrorCode { get; }

    public OptimizerException(string message, int statusCode, string errorCode, Exception? inner = null)
        : base(message, inner)
    {
        StatusCode = statusCode;
        ErrorCode = errorCode;
    }

    public static OptimizerException Validation(string message) =>
        new(message, StatusCodes.Status400BadRequest, "validation_error");

    public static OptimizerException Timeout(int seconds) =>
        new($"优化模块在 {seconds} 秒内未返回结果", StatusCodes.Status504GatewayTimeout, "optimizer_timeout");

    public static OptimizerException BadResponse(string detail) =>
        new($"优化模块返回了无法解析的响应：{detail}", StatusCodes.Status502BadGateway, "optimizer_bad_response");

    public static OptimizerException FailedToStart(string detail) =>
        new($"无法启动 Python 优化进程：{detail}", StatusCodes.Status503ServiceUnavailable, "optimizer_unavailable");

    public static OptimizerException RuntimeError(string detail) =>
        new($"优化模块运行出错：{detail}", StatusCodes.Status502BadGateway, "optimizer_error");
}
