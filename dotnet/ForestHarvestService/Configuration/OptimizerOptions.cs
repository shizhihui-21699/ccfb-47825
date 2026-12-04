namespace ForestHarvestService.Configuration;

/// <summary>Python 优化模块的进程级配置（appsettings.json / 环境变量均可覆盖）。</summary>
public sealed class OptimizerOptions
{
    public const string SectionName = "Optimizer";

    /// <summary>Python 可执行文件（可用绝对路径或 PATH 中的 python3）。</summary>
    public string PythonExecutable { get; set; } = "python3";

    /// <summary>forest_cli.py 的绝对路径或相对工作目录的路径。</summary>
    public string ScriptPath { get; set; } = "";

    /// <summary>调用超时（秒）。权衡扫描较慢，默认放宽到 120 秒。</summary>
    public int TimeoutSeconds { get; set; } = 120;

    /// <summary>进程输出的单条消息上限（字节），防止异常输出撑爆内存。</summary>
    public int MaxOutputBytes { get; set; } = 32 * 1024 * 1024;
}
