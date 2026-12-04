using System.Diagnostics;
using System.Text.Json;
using ForestHarvestService.Configuration;
using Microsoft.Extensions.Options;

namespace ForestHarvestService.Optimization;

/// <summary>
/// 以子进程 + JSON(stdin/stdout) 方式调用 Python 优化模块。
/// 始终以隔离模式 <c>-I</c> 启动，避免脚本目录/当前目录下的同名模块注入。
/// </summary>
public sealed class PythonOptimizerClient
{
    private readonly OptimizerOptions _options;
    private readonly ILogger<PythonOptimizerClient> _logger;
    private readonly string _scriptPath;

    public PythonOptimizerClient(
        IOptions<OptimizerOptions> options,
        IWebHostEnvironment env,
        ILogger<PythonOptimizerClient> logger)
    {
        _options = options.Value;
        _logger = logger;
        _scriptPath = OptimizerPaths.ResolveScriptPath(
            _options.ScriptPath,
            env.ContentRootPath,
            AppContext.BaseDirectory);
    }

    /// <summary>轻量健康探测：确认 Python 可执行文件与 CLI 脚本都可用。结果短时缓存。</summary>
    private (bool Ok, string Detail)? _healthCache;
    private DateTime _healthCacheUntil = DateTime.MinValue;

    public async Task<(bool Ok, string Detail)> CheckHealthAsync(CancellationToken ct = default)
    {
        if (_healthCache is { } cached && DateTime.UtcNow < _healthCacheUntil)
        {
            return cached;
        }
        if (!File.Exists(_scriptPath))
        {
            var miss = $"找不到优化脚本：{_scriptPath}";
            _healthCache = (false, miss);
            _healthCacheUntil = DateTime.UtcNow.AddSeconds(10);
            return _healthCache.Value;
        }
        try
        {
            var (exit, stdout, _) = await RunProcessAsync(
                new List<string> { "-c", "import sys; print(sys.version.split()[0])" },
                "", TimeSpan.FromSeconds(15), ct);
            var ok = exit == 0 && !string.IsNullOrWhiteSpace(stdout);
            var detail = ok ? $"python {stdout.Trim()}" : "Python 版本探测失败";
            _healthCache = (ok, detail);
            _healthCacheUntil = DateTime.UtcNow.AddSeconds(30);
            return _healthCache.Value;
        }
        catch (OptimizerException ex)
        {
            _healthCache = (false, ex.Message);
            _healthCacheUntil = DateTime.UtcNow.AddSeconds(10);
            return _healthCache.Value;
        }
    }

    /// <summary>调用 solve 子命令。</summary>
    public Task<JsonDocument> SolveAsync(string requestJson, CancellationToken ct = default)
        => InvokeCliAsync("solve", requestJson, ct);

    /// <summary>调用 tradeoff 子命令。</summary>
    public Task<JsonDocument> TradeoffAsync(string requestJson, CancellationToken ct = default)
        => InvokeCliAsync("tradeoff", requestJson, ct);

    /// <summary>调用 species 子命令（无请求体）。</summary>
    public Task<JsonDocument> SpeciesAsync(CancellationToken ct = default)
        => InvokeCliAsync("species", "", ct);

    private async Task<JsonDocument> InvokeCliAsync(string subcommand, string requestJson, CancellationToken ct)
    {
        var (exitCode, stdout, stderr) = await RunProcessAsync(
            new List<string> { "-I", _scriptPath, subcommand },
            requestJson, TimeSpan.FromSeconds(_options.TimeoutSeconds), ct);

        if (string.IsNullOrWhiteSpace(stdout))
        {
            _logger.LogError("Python {Sub} 无标准输出，exit={Exit}，stderr={Err}", subcommand, exitCode, stderr);
            throw OptimizerException.BadResponse(stderr.Trim().Length > 0 ? stderr.Trim() : "空输出");
        }

        JsonDocument doc;
        try
        {
            doc = JsonDocument.Parse(stdout);
        }
        catch (JsonException ex)
        {
            throw OptimizerException.BadResponse(ex.Message);
        }

        if (!doc.RootElement.TryGetProperty("status", out var statusEl))
        {
            throw OptimizerException.BadResponse("响应缺少 status 字段");
        }
        var status = statusEl.GetString() ?? "";
        switch (status)
        {
            case "ok":
            case "infeasible":
                return doc;
            case "validation_error":
                throw OptimizerException.Validation(
                    doc.RootElement.TryGetProperty("error", out var err) ? err.GetString() ?? "输入校验失败" : "输入校验失败");
            case "error":
                throw OptimizerException.RuntimeError(
                    doc.RootElement.TryGetProperty("error", out var e2) ? e2.GetString() ?? "未知错误" : "未知错误");
            default:
                throw OptimizerException.BadResponse($"未知状态：{status}");
        }
    }

    /// <summary>通用进程执行：参数显式传入，请求体经 stdin 传入，JSON 经 stdout 返回。</summary>
    private async Task<(int ExitCode, string StdOut, string StdErr)> RunProcessAsync(
        IReadOnlyList<string> arguments, string stdinText,
        TimeSpan timeout, CancellationToken ct)
    {
        var psi = new ProcessStartInfo
        {
            FileName = _options.PythonExecutable,
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            UseShellExecute = false,
            CreateNoWindow = true,
        };
        foreach (var a in arguments)
        {
            psi.ArgumentList.Add(a);
        }

        Process? process;
        try
        {
            process = Process.Start(psi);
            if (process is null)
            {
                throw OptimizerException.FailedToStart("Process.Start 返回 null");
            }
        }
        catch (System.ComponentModel.Win32Exception ex)
        {
            throw OptimizerException.FailedToStart(ex.Message);
        }

        using (process)
        using (var timeoutCts = new CancellationTokenSource(timeout))
        using (var linked = CancellationTokenSource.CreateLinkedTokenSource(ct, timeoutCts.Token))
        {
            var stdoutTask = ReadBoundedAsync(process.StandardOutput, linked.Token);
            var stderrTask = ReadBoundedAsync(process.StandardError, linked.Token);

            try
            {
                if (!string.IsNullOrEmpty(stdinText))
                {
                    await process.StandardInput.WriteAsync(stdinText.AsMemory(), linked.Token);
                    process.StandardInput.Close();
                }
                else
                {
                    process.StandardInput.Close();
                }
            }
            catch (Exception ex) when (ex is OperationCanceledException or IOException)
            {
                // 写入阶段被超时/取消打断，下面统一收口
            }

            try
            {
                await process.WaitForExitAsync(linked.Token);
            }
            catch (OperationCanceledException)
            {
                if (timeoutCts.IsCancellationRequested && !ct.IsCancellationRequested)
                {
                    try { process.Kill(entireProcessTree: true); } catch { /* 忽略 */ }
                    throw OptimizerException.Timeout(_options.TimeoutSeconds);
                }
                throw;
            }

            var stdout = await stdoutTask;
            var stderr = await stderrTask;
            return (process.ExitCode, stdout, stderr);
        }
    }

    /// <summary>读取流并施加大小上限，避免异常输出无限制占用内存。</summary>
    private async Task<string> ReadBoundedAsync(StreamReader reader, CancellationToken ct)
    {
        var buffer = new char[4096];
        var builder = new System.Text.StringBuilder();
        try
        {
            while (true)
            {
                var n = await reader.ReadAsync(buffer.AsMemory(0, buffer.Length), ct);
                if (n <= 0)
                {
                    break;
                }
                builder.Append(buffer, 0, n);
                if (builder.Length > _options.MaxOutputBytes)
                {
                    builder.Append("\n…[输出超过上限被截断]");
                    break;
                }
            }
        }
        catch (OperationCanceledException)
        {
            // 超时场景下返回已读到的内容供日志记录
        }
        return builder.ToString();
    }
}
