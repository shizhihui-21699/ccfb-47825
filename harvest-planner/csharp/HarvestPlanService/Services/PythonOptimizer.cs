using System.Diagnostics;
using System.Text;
using System.Text.Json;

namespace HarvestPlanService.Services;

/// <summary>
/// 对 Python 优化模块（python/forest_planner，SciPy/HiGHS MILP）的进程级编排。
/// C# 服务负责 HTTP API、技术员录入校验与结果透传；所有优化逻辑在 Python 侧。
/// </summary>
public sealed class PythonOptimizer
{
    private readonly ILogger<PythonOptimizer> _logger;
    private readonly string _repoRoot;
    private readonly string _pythonExe;
    private readonly string _pythonWorkDir;
    private readonly int _timeoutSeconds;
    private readonly string _cliModule;

    public PythonOptimizer(IWebHostEnvironment env, IConfiguration config, ILogger<PythonOptimizer> logger)
    {
        _logger = logger;
        _repoRoot = ResolveRepoRoot(env.ContentRootPath, AppContext.BaseDirectory, config["Optimizer:RepoRoot"]);
        _pythonWorkDir = Path.Combine(_repoRoot, "python");
        _cliModule = config["Optimizer:CliModule"] ?? "forest_planner.cli";
        _timeoutSeconds = config.GetValue<int?>("Optimizer:TimeoutSeconds") ?? 240;
        _pythonExe = ResolvePython(config["Optimizer:PythonExecutable"]);
        _logger.LogInformation("Python 优化器定位：repo={Repo} python={Py} workdir={Work}",
            _repoRoot, _pythonExe, _pythonWorkDir);
    }

    public string RepoRoot => _repoRoot;
    public string PythonExecutable => _pythonExe;

    /// <summary>虚构样例数据路径（仓库 data/ 优先，其次 ContentRoot/Data 与输出目录 Data）。</summary>
    public string? ResolveSampleDataPath()
    {
        var candidates = new[]
        {
            Path.Combine(_repoRoot, "data", "forest_farm.json"),
            Path.Combine(AppContext.BaseDirectory, "Data", "forest_farm.json"),
            Path.Combine(Directory.GetCurrentDirectory(), "Data", "forest_farm.json"),
        };
        return candidates.FirstOrDefault(File.Exists);
    }

    public async Task<JsonDocument> CheckHealthAsync(CancellationToken ct)
    {
        var (code, stdout, stderr) = await RunCliAsync(new[] { "health" }, ct);
        var text = string.IsNullOrWhiteSpace(stdout) ? stderr : stdout;
        try
        {
            return JsonDocument.Parse(text);
        }
        catch (JsonException)
        {
            return JsonDocument.Parse(JsonSerializer.Serialize(new
            {
                ok = false,
                error = $"health 输出无法解析 (exit={code})",
                stdout = stdout[..Math.Min(stdout.Length, 500)],
                stderr = stderr[..Math.Min(stderr.Length, 500)],
            }));
        }
    }

    /// <summary>
    /// 调用 CLI 求解。requestJson 为技术员录入/编辑后的完整请求；
    /// 返回 Python 写出的结果信封原始 JSON 字符串。
    /// </summary>
    public async Task<string> SolveAsync(string requestJson, string? mode, double? epsilon,
                                         bool single, CancellationToken ct)
    {
        var workDir = Path.Combine(Path.GetTempPath(), "harvest-plan-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(workDir);
        var reqPath = Path.Combine(workDir, "request.json");
        var resultPath = Path.Combine(workDir, "result.json");
        try
        {
            await File.WriteAllTextAsync(reqPath, requestJson, new UTF8Encoding(false), ct);

            var args = new List<string> { "solve", "--input", reqPath, "--output", resultPath };
            if (!string.IsNullOrWhiteSpace(mode))
            {
                args.AddRange(new[] { "--mode", mode.Trim().ToLowerInvariant() });
            }
            if (epsilon.HasValue)
            {
                args.Add("--epsilon");
                args.Add(epsilon.Value.ToString("0.###", System.Globalization.CultureInfo.InvariantCulture));
            }
            if (single)
            {
                args.Add("--single");
            }

            var (code, stdout, stderr) = await RunCliAsync(args, ct);

            if (!File.Exists(resultPath))
            {
                throw new OptimizerException(
                    $"Python 优化器未生成结果文件（exit={code}）。{Truncate(stderr, 800)} {Truncate(stdout, 400)}",
                    code);
            }

            var json = await File.ReadAllTextAsync(resultPath, Encoding.UTF8, ct);
            using var doc = JsonDocument.Parse(json);
            if (doc.RootElement.TryGetProperty("ok", out var okEl) && okEl.ValueKind == JsonValueKind.False)
            {
                string? error = doc.RootElement.TryGetProperty("error", out var e) ? e.GetString() : "优化器返回失败";
                string? details = doc.RootElement.TryGetProperty("errors", out var errs)
                    ? errs.GetRawText() : null;
                throw new OptimizerException($"{error} {details}", code);
            }

            _logger.LogInformation("Python 求解完成 exit={Code}，结果 {Bytes} 字节", code, json.Length);
            return json;
        }
        finally
        {
            try { Directory.Delete(workDir, recursive: true); }
            catch (Exception ex) { _logger.LogDebug(ex, "清理临时目录失败 {Dir}", workDir); }
        }
    }

    private async Task<(int ExitCode, string Stdout, string Stderr)> RunCliAsync(
        IReadOnlyList<string> cliArgs, CancellationToken ct)
    {
        var psi = new ProcessStartInfo
        {
            FileName = _pythonExe,
            WorkingDirectory = _pythonWorkDir,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            UseShellExecute = false,
            CreateNoWindow = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8,
        };
        psi.Environment["PYTHONIOENCODING"] = "utf-8";
        psi.Environment["PYTHONUNBUFFERED"] = "1";
        psi.ArgumentList.Add("-m");
        psi.ArgumentList.Add(_cliModule);
        foreach (var a in cliArgs)
        {
            psi.ArgumentList.Add(a);
        }

        using var proc = new Process { StartInfo = psi };
        if (!proc.Start())
        {
            throw new OptimizerException($"无法启动 Python 解释器：{_pythonExe}", -1);
        }

        var stdoutTask = proc.StandardOutput.ReadToEndAsync(ct);
        var stderrTask = proc.StandardError.ReadToEndAsync(ct);

        using var timeoutCts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        timeoutCts.CancelAfter(TimeSpan.FromSeconds(_timeoutSeconds));
        try
        {
            await proc.WaitForExitAsync(timeoutCts.Token);
        }
        catch (OperationCanceledException) when (!ct.IsCancellationRequested)
        {
            try { proc.Kill(entireProcessTree: true); } catch { /* ignore */ }
            throw new OptimizerException($"Python 优化超过 {_timeoutSeconds}s 时限被终止", -2);
        }

        var stdout = await stdoutTask;
        var stderr = await stderrTask;
        if (proc.ExitCode != 0)
        {
            _logger.LogWarning("Python CLI 退出码 {Code}: {Stderr}", proc.ExitCode, Truncate(stderr, 1000));
        }
        return (proc.ExitCode, stdout, stderr);
    }

    private static string ResolveRepoRoot(string contentRoot, string baseDir, string? configured)
    {
        if (!string.IsNullOrWhiteSpace(configured) && Directory.Exists(configured))
        {
            return Path.GetFullPath(configured);
        }
        var envRoot = Environment.GetEnvironmentVariable("HARVEST_REPO_ROOT");
        if (!string.IsNullOrWhiteSpace(envRoot) && Directory.Exists(envRoot))
        {
            return Path.GetFullPath(envRoot);
        }

        foreach (var start in new[] { contentRoot, baseDir })
        {
            var dir = new DirectoryInfo(start);
            while (dir is not null)
            {
                if (File.Exists(Path.Combine(dir.FullName, "python", "forest_planner", "cli.py")))
                {
                    return dir.FullName;
                }
                dir = dir.Parent;
            }
        }
        return contentRoot;
    }

    private string ResolvePython(string? configured)
    {
        if (!string.IsNullOrWhiteSpace(configured))
        {
            return configured;
        }
        var envPy = Environment.GetEnvironmentVariable("HARVEST_PYTHON");
        if (!string.IsNullOrWhiteSpace(envPy))
        {
            return envPy;
        }
        var venvUnix = Path.Combine(_repoRoot, ".venv", "bin", "python");
        var venvWin = Path.Combine(_repoRoot, ".venv", "Scripts", "python.exe");
        if (File.Exists(venvUnix))
        {
            return venvUnix;
        }
        if (File.Exists(venvWin))
        {
            return venvWin;
        }
        return OperatingSystem.IsWindows() ? "python" : "python3";
    }

    private static string Truncate(string? s, int max) =>
        string.IsNullOrEmpty(s) ? "" : (s.Length <= max ? s : s[..max] + "…");
}

public sealed class OptimizerException : Exception
{
    public int ExitCode { get; }
    public OptimizerException(string message, int exitCode) : base(message) => ExitCode = exitCode;
}
