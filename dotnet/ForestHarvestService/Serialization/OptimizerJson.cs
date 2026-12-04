using System.Text.Json;
using System.Text.Json.Serialization;

namespace ForestHarvestService.Serialization;

/// <summary>把 PascalCase/camelCase 属性名转为 Python 侧使用的 snake_case。</summary>
public sealed class SnakeCaseNamingPolicy : JsonNamingPolicy
{
    public override string ConvertName(string name)
    {
        if (string.IsNullOrEmpty(name))
        {
            return name;
        }
        var chars = new System.Text.StringBuilder(name.Length + 4);
        for (var i = 0; i < name.Length; i++)
        {
            var ch = name[i];
            if (char.IsUpper(ch))
            {
                if (i > 0)
                {
                    chars.Append('_');
                }
                chars.Append(char.ToLowerInvariant(ch));
            }
            else
            {
                chars.Append(ch);
            }
        }
        return chars.ToString();
    }
}

/// <summary>请求序列化的统一选项：snake_case、忽略 null（让 Python 侧默认值生效）。</summary>
public static class OptimizerJson
{
    public static readonly JsonSerializerOptions RequestOptions = new()
    {
        PropertyNamingPolicy = new SnakeCaseNamingPolicy(),
        DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull,
        Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
    };

    public static readonly JsonSerializerOptions ResponseOptions = new()
    {
        PropertyNamingPolicy = JsonNamingPolicy.CamelCase,
        WriteIndented = false,
        Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
    };

    public static string SerializeRequest<T>(T value) =>
        JsonSerializer.Serialize(value, RequestOptions);
}
