using System.Text.Json.Serialization;

namespace Jellyfin.Plugin.Seedr;

public sealed class BridgeSearchResponse
{
    [JsonPropertyName("query")]
    public string Query { get; set; } = string.Empty;

    [JsonPropertyName("movies")]
    public List<BridgeMovie> Movies { get; set; } = [];

    [JsonPropertyName("used_source")]
    public string? UsedSource { get; set; }
}

public sealed class BridgeMovie
{
    [JsonPropertyName("id")]
    public string Id { get; set; } = string.Empty;

    [JsonPropertyName("title")]
    public string Title { get; set; } = string.Empty;

    [JsonPropertyName("year")]
    public int? Year { get; set; }

    [JsonPropertyName("rating")]
    public double? Rating { get; set; }

    [JsonPropertyName("runtime_minutes")]
    public int? RuntimeMinutes { get; set; }

    [JsonPropertyName("genres")]
    public List<string> Genres { get; set; } = [];

    [JsonPropertyName("poster_url")]
    public string? PosterUrl { get; set; }

    [JsonPropertyName("summary")]
    public string? Summary { get; set; }

    [JsonPropertyName("source")]
    public string Source { get; set; } = "YTS";

    [JsonPropertyName("torrents")]
    public List<BridgeTorrent> Torrents { get; set; } = [];

    [JsonPropertyName("in_library")]
    public bool InLibrary { get; set; }

    [JsonPropertyName("live_stream_id")]
    public string? LiveStreamId { get; set; }
}

public sealed class BridgeTorrent
{
    [JsonPropertyName("hash")]
    public string Hash { get; set; } = string.Empty;

    [JsonPropertyName("quality")]
    public string Quality { get; set; } = "HD";

    [JsonPropertyName("type")]
    public string Type { get; set; } = "Release";

    [JsonPropertyName("size_bytes")]
    public long SizeBytes { get; set; }

    [JsonPropertyName("size_label")]
    public string SizeLabel { get; set; } = "0 B";

    [JsonPropertyName("seeds")]
    public int Seeds { get; set; }

    [JsonPropertyName("magnet_url")]
    public string MagnetUrl { get; set; } = string.Empty;

    [JsonPropertyName("is_under_2gb")]
    public bool IsUnder2Gb { get; set; }
}

public sealed class BridgeLiveEntry
{
    [JsonPropertyName("id")]
    public string Id { get; set; } = string.Empty;

    [JsonPropertyName("status")]
    public string Status { get; set; } = string.Empty;

    [JsonPropertyName("status_text")]
    public string StatusText { get; set; } = string.Empty;

    [JsonPropertyName("cloud_progress")]
    public double CloudProgress { get; set; }

    [JsonPropertyName("file_size")]
    public long FileSize { get; set; }

    [JsonPropertyName("file_name")]
    public string? FileName { get; set; }

    [JsonPropertyName("error")]
    public string? Error { get; set; }
}

public sealed class BridgeActionRequest
{
    [JsonPropertyName("title")]
    public string Title { get; set; } = string.Empty;

    [JsonPropertyName("year")]
    public int? Year { get; set; }

    [JsonPropertyName("quality")]
    public string? Quality { get; set; }

    [JsonPropertyName("magnet_url")]
    public string MagnetUrl { get; set; } = string.Empty;

    [JsonPropertyName("poster_url")]
    public string? PosterUrl { get; set; }
}

public sealed class VirtualMovieItem
{
    public string Id { get; set; } = string.Empty; // 32-char lowercase hex GUID (no hyphens)

    public string Mode { get; set; } = "live"; // "live", "download", or "both"

    public string Title { get; set; } = string.Empty;

    public string DisplayName { get; set; } = string.Empty;

    public int? Year { get; set; }

    public double? Rating { get; set; }

    public int? RuntimeMinutes { get; set; }

    public List<string> Genres { get; set; } = [];

    public string? PosterUrl { get; set; }

    public string? Summary { get; set; }

    public string Source { get; set; } = "YTS";

    public BridgeTorrent SelectedTorrent { get; set; } = new();

    public string? CachedLiveStreamId { get; set; }

    public long UpdatedUnixSeconds { get; set; }
}
