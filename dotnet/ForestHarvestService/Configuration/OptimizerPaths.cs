namespace ForestHarvestService.Configuration;

/// <summary>
/// 解析 Python 脚本路径。相对路径会依次相对当前目录、内容根、程序集基目录，
/// 并向上逐级查找，兼容 dotnet run、测试宿主与发布后的不同工作目录。
/// </summary>
public static class OptimizerPaths
{
    public static string ResolveScriptPath(string configured, string contentRootPath, string baseDirectory)
    {
        if (Path.IsPathRooted(configured) && File.Exists(configured))
        {
            return configured;
        }
        if (Path.IsPathRooted(configured))
        {
            return configured; // 绝对路径即使不存在也原样返回，便于报错定位
        }

        var roots = new[] { Directory.GetCurrentDirectory(), contentRootPath, baseDirectory }
            .Where(r => !string.IsNullOrWhiteSpace(r))
            .Distinct()
            .ToList();

        foreach (var root in roots)
        {
            var direct = Path.GetFullPath(Path.Combine(root, configured));
            if (File.Exists(direct))
            {
                return direct;
            }

            var dir = new DirectoryInfo(root);
            for (var i = 0; i < 8 && dir is not null; i++)
            {
                var candidate = Path.GetFullPath(Path.Combine(dir.FullName, configured));
                if (File.Exists(candidate))
                {
                    return candidate;
                }
                dir = dir.Parent!;
            }
        }

        // 找不到时返回相对当前目录的完整路径，让健康检查/错误信息给出可定位的绝对路径
        return Path.GetFullPath(configured);
    }
}
