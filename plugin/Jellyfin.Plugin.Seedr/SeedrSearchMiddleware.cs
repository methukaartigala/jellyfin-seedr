using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;
using MediaBrowser.Controller;
using Microsoft.AspNetCore.Http;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.Seedr;

public sealed partial class SeedrSearchMiddleware
{
    private readonly RequestDelegate _next;
    private readonly VirtualCatalogStore _catalog;
    private readonly BridgeClient _bridge;
    private readonly IServerApplicationHost _appHost;
    private readonly ILogger<SeedrSearchMiddleware> _logger;

    private static readonly JsonSerializerOptions JsonOptions = new()
    {
        WriteIndented = false
    };

    public SeedrSearchMiddleware(
        RequestDelegate next,
        VirtualCatalogStore catalog,
        BridgeClient bridge,
        IServerApplicationHost appHost,
        ILogger<SeedrSearchMiddleware> logger)
    {
        _next = next;
        _catalog = catalog;
        _bridge = bridge;
        _appHost = appHost;
        _logger = logger;
    }

    public async Task InvokeAsync(HttpContext context)
    {
        var path = context.Request.Path.Value ?? string.Empty;

        // 1. Health endpoint for Dashboard config page
        if (path.Equals("/SeedrPlugin/Health", StringComparison.OrdinalIgnoreCase))
        {
            var (ok, message) = await _bridge.CheckHealthAsync(context.RequestAborted).ConfigureAwait(false);
            context.Response.StatusCode = ok ? StatusCodes.Status200OK : StatusCodes.Status502BadGateway;
            context.Response.ContentType = "application/json";
            await context.Response.WriteAsync(
                JsonSerializer.Serialize(new { ok, detail = message }),
                context.RequestAborted).ConfigureAwait(false);
            return;
        }

        // 2. Stream proxy for Smart TV playback (supports HEAD + GET + Range seeking)
        var streamMatch = StreamRouteRegex().Match(path);
        if (streamMatch.Success)
        {
            await HandleStreamProxyAsync(context, streamMatch.Groups[1].Value).ConfigureAwait(false);
            return;
        }

        // 3. Poster image proxy for virtual items
        var imageMatch = ImageRouteRegex().Match(path);
        if (imageMatch.Success && _catalog.TryGet(imageMatch.Groups[1].Value, out var imgItem) && imgItem is not null)
        {
            await HandlePosterProxyAsync(context, imgItem).ConfigureAwait(false);
            return;
        }

        // 4. PlaybackInfo for virtual items (triggers Seedr Live Watch or Download & Watch!)
        var playbackMatch = PlaybackInfoRouteRegex().Match(path);
        if (playbackMatch.Success && _catalog.TryGet(playbackMatch.Groups[1].Value, out var pbItem) && pbItem is not null)
        {
            await HandlePlaybackInfoAsync(context, pbItem).ConfigureAwait(false);
            return;
        }

        // 5. Item details for virtual items
        var detailMatch = ItemDetailRouteRegex().Match(path);
        if (detailMatch.Success && _catalog.TryGet(detailMatch.Groups[1].Value, out var detailItem) && detailItem is not null)
        {
            var dto = BuildBaseItemDto(detailItem, includeMediaSources: true, context);
            context.Response.StatusCode = StatusCodes.Status200OK;
            context.Response.ContentType = "application/json; charset=utf-8";
            await context.Response.WriteAsync(dto.ToJsonString(JsonOptions), context.RequestAborted).ConfigureAwait(false);
            return;
        }

        // 6. Search interception (/Items, /Users/{uid}/Items, /Search/Hints)
        var config = Plugin.Instance?.Configuration;
        if (config is null || !config.EnableSearchInjection)
        {
            await _next(context).ConfigureAwait(false);
            return;
        }

        var isItemsSearch = ItemsSearchRouteRegex().IsMatch(path);
        var isHintsSearch = path.Equals("/Search/Hints", StringComparison.OrdinalIgnoreCase);

        if ((isItemsSearch || isHintsSearch) &&
            HttpMethods.IsGet(context.Request.Method) &&
            ShouldInterceptSearch(context, config))
        {
            var searchTerm = context.Request.Query["searchTerm"].ToString().Trim();
            if (searchTerm.Length >= 2)
            {
                await InterceptSearchAsync(context, searchTerm, isHintsSearch, config).ConfigureAwait(false);
                return;
            }
        }

        await _next(context).ConfigureAwait(false);
    }

    private static bool ShouldInterceptSearch(HttpContext context, PluginConfiguration config)
    {
        if (!config.IncludeInWebClient)
        {
            var auth = context.Request.Headers.Authorization.ToString();
            var embyAuth = context.Request.Headers["X-Emby-Authorization"].ToString();
            var clientHeader = auth + " " + embyAuth;
            if (clientHeader.Contains("Client=\"Jellyfin Web\"", StringComparison.OrdinalIgnoreCase))
            {
                return false;
            }
        }

        // Skip pagination follow-ups past page 0
        if (int.TryParse(context.Request.Query["startIndex"], out var startIdx) && startIdx > 0)
        {
            return false;
        }

        // Only inject when Movie results are requested (or no type filter is specified)
        var includeTypes = context.Request.Query["includeItemTypes"].ToString();
        if (!string.IsNullOrWhiteSpace(includeTypes) &&
            !includeTypes.Contains("Movie", StringComparison.OrdinalIgnoreCase))
        {
            return false;
        }

        var mediaTypes = context.Request.Query["mediaTypes"].ToString();
        if (!string.IsNullOrWhiteSpace(mediaTypes) &&
            !mediaTypes.Contains("Video", StringComparison.OrdinalIgnoreCase))
        {
            return false;
        }

        return true;
    }

    private async Task InterceptSearchAsync(
        HttpContext context,
        string searchTerm,
        bool isHints,
        PluginConfiguration config)
    {
        // Kick off bridge search in parallel while Jellyfin runs its local search!
        var bridgeTask = SafeSearchBridgeAsync(searchTerm, context.RequestAborted);

        var originalBody = context.Response.Body;
        using var buffer = new MemoryStream();
        context.Response.Body = buffer;

        try
        {
            await _next(context).ConfigureAwait(false);
        }
        finally
        {
            context.Response.Body = originalBody;
        }

        var responseBytes = buffer.ToArray();
        var contentType = context.Response.ContentType ?? string.Empty;

        if (context.Response.StatusCode != StatusCodes.Status200OK ||
            !contentType.Contains("json", StringComparison.OrdinalIgnoreCase))
        {
            context.Response.ContentLength = responseBytes.Length;
            await originalBody.WriteAsync(responseBytes, context.RequestAborted).ConfigureAwait(false);
            return;
        }

        BridgeSearchResponse? searchResp = null;
        try
        {
            searchResp = await bridgeTask.ConfigureAwait(false);
        }
        catch (Exception ex)
        {
            _logger.LogDebug(ex, "Seedr bridge search failed for '{Query}'", searchTerm);
        }

        if (searchResp is null || searchResp.Movies.Count == 0)
        {
            context.Response.ContentLength = responseBytes.Length;
            await originalBody.WriteAsync(responseBytes, context.RequestAborted).ConfigureAwait(false);
            return;
        }

        try
        {
            var root = JsonNode.Parse(responseBytes)?.AsObject();
            if (root is null)
            {
                context.Response.ContentLength = responseBytes.Length;
                await originalBody.WriteAsync(responseBytes, context.RequestAborted).ConfigureAwait(false);
                return;
            }

            var virtualItems = BuildVirtualItems(searchResp.Movies, config);
            if (virtualItems.Count == 0)
            {
                context.Response.ContentLength = responseBytes.Length;
                await originalBody.WriteAsync(responseBytes, context.RequestAborted).ConfigureAwait(false);
                return;
            }

            if (isHints)
            {
                var hints = root["SearchHints"]?.AsArray() ?? new JsonArray();
                foreach (var v in virtualItems)
                {
                    hints.Add(BuildSearchHintDto(v, searchTerm));
                }
                root["SearchHints"] = hints;
                root["TotalRecordCount"] = (root["TotalRecordCount"]?.GetValue<int>() ?? 0) + virtualItems.Count;
            }
            else
            {
                var items = root["Items"]?.AsArray() ?? new JsonArray();
                foreach (var v in virtualItems)
                {
                    items.Add(BuildBaseItemDto(v, includeMediaSources: false, context));
                }
                root["Items"] = items;
                root["TotalRecordCount"] = (root["TotalRecordCount"]?.GetValue<int>() ?? 0) + virtualItems.Count;
            }

            var modified = Encoding.UTF8.GetBytes(root.ToJsonString(JsonOptions));
            context.Response.ContentLength = modified.Length;
            await originalBody.WriteAsync(modified, context.RequestAborted).ConfigureAwait(false);
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "Failed to merge Seedr search results into Jellyfin response");
            context.Response.ContentLength = responseBytes.Length;
            await originalBody.WriteAsync(responseBytes, context.RequestAborted).ConfigureAwait(false);
        }
    }

    private async Task<BridgeSearchResponse?> SafeSearchBridgeAsync(string query, CancellationToken ct)
    {
        try
        {
            using var timeoutCts = CancellationTokenSource.CreateLinkedTokenSource(ct);
            timeoutCts.CancelAfter(TimeSpan.FromSeconds(5));
            return await _bridge.SearchAsync(query, timeoutCts.Token).ConfigureAwait(false);
        }
        catch
        {
            return null;
        }
    }

    private List<VirtualMovieItem> BuildVirtualItems(List<BridgeMovie> movies, PluginConfiguration config)
    {
        var maxMovies = Math.Clamp(config.MaxExternalResults, 1, 25);
        var singleCard = string.Equals(config.SearchResultMode, "SingleCard", StringComparison.OrdinalIgnoreCase);
        var results = new List<VirtualMovieItem>();

        foreach (var movie in movies.Where(m => !m.InLibrary && m.Torrents.Count > 0).Take(maxMovies))
        {
            var torrent = PickTorrent(movie.Torrents, config.PreferUnder2Gb);
            if (singleCard)
            {
                results.Add(_catalog.UpsertFromMovie(movie, torrent, "both"));
            }
            else
            {
                results.Add(_catalog.UpsertFromMovie(movie, torrent, "live"));
                results.Add(_catalog.UpsertFromMovie(movie, torrent, "download"));
            }
        }
        return results;
    }

    private static BridgeTorrent PickTorrent(List<BridgeTorrent> torrents, bool preferUnder2Gb)
    {
        if (preferUnder2Gb)
        {
            var under = torrents.Where(t => t.IsUnder2Gb).OrderByDescending(t => t.Seeds).FirstOrDefault();
            if (under is not null)
            {
                return under;
            }
        }
        return torrents.OrderByDescending(t => t.Seeds).First();
    }

    private async Task HandlePlaybackInfoAsync(HttpContext context, VirtualMovieItem item)
    {
        var config = Plugin.Instance?.Configuration ?? new PluginConfiguration();
        var reqMediaSourceId = context.Request.Query["mediaSourceId"].ToString();
        if (string.IsNullOrWhiteSpace(reqMediaSourceId) && HttpMethods.IsPost(context.Request.Method))
        {
            try
            {
                context.Request.EnableBuffering();
                using var reader = new StreamReader(context.Request.Body, Encoding.UTF8, leaveOpen: true);
                var body = await reader.ReadToEndAsync(context.RequestAborted).ConfigureAwait(false);
                if (!string.IsNullOrWhiteSpace(body))
                {
                    var obj = JsonNode.Parse(body)?.AsObject();
                    reqMediaSourceId = obj?["MediaSourceId"]?.ToString() ?? string.Empty;
                }
            }
            catch
            {
                // Ignore malformed body.
            }
        }

        var wantsDownload =
            string.Equals(item.Mode, "download", StringComparison.OrdinalIgnoreCase) ||
            reqMediaSourceId.StartsWith("dl_", StringComparison.OrdinalIgnoreCase);

        if (wantsDownload)
        {
            // Trigger resumable download into Movies/ in the background
            _ = _bridge.TriggerDownloadAsync(item, CancellationToken.None);
        }

        // Also ensure Seedr live stream is ready so the TV can start watching immediately!
        var liveEntry = await _bridge.EnsureLiveStreamReadyAsync(
            item,
            config.LiveWaitSeconds,
            context.RequestAborted).ConfigureAwait(false);

        if (liveEntry is not null && string.Equals(liveEntry.Status, "ready", StringComparison.OrdinalIgnoreCase))
        {
            _catalog.UpdateStreamId(item.Id, liveEntry.Id);
            var streamUrl = $"{context.Request.Scheme}://{context.Request.Host}/SeedrPlugin/Stream/{liveEntry.Id}";
            var source = BuildMediaSourceDto(item, streamUrl, liveEntry.FileSize, reqMediaSourceId);
            var payload = new JsonObject
            {
                ["MediaSources"] = new JsonArray { source },
                ["PlaySessionId"] = Guid.NewGuid().ToString("N")
            };
            context.Response.StatusCode = StatusCodes.Status200OK;
            context.Response.ContentType = "application/json; charset=utf-8";
            await context.Response.WriteAsync(payload.ToJsonString(JsonOptions), context.RequestAborted).ConfigureAwait(false);
            return;
        }

        // Still caching on Seedr cloud or failed — return Jellyfin-friendly error JSON
        var msg = liveEntry?.Error ??
            $"Seedr is still caching this movie ({Math.Round(liveEntry?.CloudProgress ?? 0)}%). Please press Play again in a moment.";
        context.Response.StatusCode = StatusCodes.Status503ServiceUnavailable;
        context.Response.ContentType = "application/json; charset=utf-8";
        await context.Response.WriteAsync(
            JsonSerializer.Serialize(new { detail = msg }),
            context.RequestAborted).ConfigureAwait(false);
    }

    private async Task HandleStreamProxyAsync(HttpContext context, string streamId)
    {
        var range = context.Request.Headers.Range.ToString();
        using var upstream = await _bridge.SendStreamRequestAsync(
            context.Request.Method,
            streamId,
            range,
            context.RequestAborted).ConfigureAwait(false);

        context.Response.StatusCode = (int)upstream.StatusCode;
        CopyHeaderIfPresent(upstream, context.Response, "Content-Type");
        CopyHeaderIfPresent(upstream, context.Response, "Content-Length");
        CopyHeaderIfPresent(upstream, context.Response, "Content-Range");
        CopyHeaderIfPresent(upstream, context.Response, "Accept-Ranges");
        if (!context.Response.Headers.ContainsKey("Accept-Ranges"))
        {
            context.Response.Headers.AcceptRanges = "bytes";
        }

        if (HttpMethods.IsHead(context.Request.Method))
        {
            return;
        }

        await using var stream = await upstream.Content.ReadAsStreamAsync(context.RequestAborted).ConfigureAwait(false);
        await stream.CopyToAsync(context.Response.Body, 256 * 1024, context.RequestAborted).ConfigureAwait(false);
    }

    private async Task HandlePosterProxyAsync(HttpContext context, VirtualMovieItem item)
    {
        if (string.IsNullOrWhiteSpace(item.PosterUrl))
        {
            context.Response.StatusCode = StatusCodes.Status404NotFound;
            return;
        }

        try
        {
            using var upstream = await _bridge.FetchPosterAsync(item.PosterUrl, context.RequestAborted).ConfigureAwait(false);
            if (!upstream.IsSuccessStatusCode)
            {
                context.Response.StatusCode = StatusCodes.Status404NotFound;
                return;
            }
            context.Response.StatusCode = StatusCodes.Status200OK;
            context.Response.ContentType = upstream.Content.Headers.ContentType?.ToString() ?? "image/jpeg";
            context.Response.Headers.CacheControl = "public, max-age=86400";
            await upstream.Content.CopyToAsync(context.Response.Body, context.RequestAborted).ConfigureAwait(false);
        }
        catch
        {
            context.Response.StatusCode = StatusCodes.Status404NotFound;
        }
    }

    private static void CopyHeaderIfPresent(HttpResponseMessage upstream, HttpResponse response, string headerName)
    {
        if (upstream.Headers.TryGetValues(headerName, out var vals))
        {
            response.Headers[headerName] = string.Join(", ", vals);
        }
        else if (upstream.Content.Headers.TryGetValues(headerName, out var contentVals))
        {
            response.Headers[headerName] = string.Join(", ", contentVals);
        }
    }

    private JsonObject BuildSearchHintDto(VirtualMovieItem item, string matchedTerm)
    {
        var obj = new JsonObject
        {
            ["ItemId"] = item.Id,
            ["Id"] = item.Id,
            ["Name"] = item.DisplayName,
            ["MatchedTerm"] = matchedTerm,
            ["Type"] = "Movie",
            ["MediaType"] = "Video",
            ["IsFolder"] = false,
            ["ProductionYear"] = item.Year,
            ["RunTimeTicks"] = item.RuntimeMinutes.HasValue ? item.RuntimeMinutes.Value * 600_000_000L : null
        };
        if (!string.IsNullOrWhiteSpace(item.PosterUrl))
        {
            obj["PrimaryImageTag"] = "seedr1";
        }
        return obj;
    }

    private JsonObject BuildBaseItemDto(VirtualMovieItem item, bool includeMediaSources, HttpContext context)
    {
        var dto = new JsonObject
        {
            ["Name"] = item.DisplayName,
            ["ServerId"] = _appHost.SystemId,
            ["Id"] = item.Id,
            ["Type"] = "Movie",
            ["MediaType"] = "Video",
            ["IsFolder"] = false,
            ["LocationType"] = "FileSystem",
            ["ProductionYear"] = item.Year,
            ["Overview"] = string.IsNullOrWhiteSpace(item.Summary)
                ? $"[{item.Source}] {item.SelectedTorrent.Quality} • {item.SelectedTorrent.SizeLabel} • {item.SelectedTorrent.Seeds} seeds"
                : item.Summary,
            ["CommunityRating"] = item.Rating,
            ["RunTimeTicks"] = item.RuntimeMinutes.HasValue ? item.RuntimeMinutes.Value * 600_000_000L : null,
            ["Genres"] = new JsonArray(item.Genres.Select(g => (JsonNode)JsonValue.Create(g)!).ToArray()),
            ["CanDelete"] = false,
            ["CanDownload"] = false,
            ["BackdropImageTags"] = new JsonArray(),
            ["ImageTags"] = string.IsNullOrWhiteSpace(item.PosterUrl)
                ? new JsonObject()
                : new JsonObject { ["Primary"] = "seedr1" },
            ["UserData"] = new JsonObject
            {
                ["PlaybackPositionTicks"] = 0L,
                ["PlayCount"] = 0,
                ["IsFavorite"] = false,
                ["Played"] = false,
                ["Key"] = item.Id
            }
        };

        if (includeMediaSources)
        {
            var placeholderUrl = !string.IsNullOrWhiteSpace(item.CachedLiveStreamId)
                ? $"{context.Request.Scheme}://{context.Request.Host}/SeedrPlugin/Stream/{item.CachedLiveStreamId}"
                : $"{context.Request.Scheme}://{context.Request.Host}/SeedrPlugin/Stream/pending";

            if (string.Equals(item.Mode, "both", StringComparison.OrdinalIgnoreCase))
            {
                dto["MediaSources"] = new JsonArray
                {
                    BuildMediaSourceDto(item, placeholderUrl, item.SelectedTorrent.SizeBytes, $"live_{item.Id}", $"Live Watch — {item.SelectedTorrent.Quality} ({item.SelectedTorrent.SizeLabel})"),
                    BuildMediaSourceDto(item, placeholderUrl, item.SelectedTorrent.SizeBytes, $"dl_{item.Id}", $"Download & Watch — {item.SelectedTorrent.Quality} ({item.SelectedTorrent.SizeLabel})")
                };
            }
            else
            {
                var prefix = string.Equals(item.Mode, "download", StringComparison.OrdinalIgnoreCase) ? "dl" : "live";
                var label = string.Equals(item.Mode, "download", StringComparison.OrdinalIgnoreCase)
                    ? $"Download & Watch — {item.SelectedTorrent.Quality} ({item.SelectedTorrent.SizeLabel})"
                    : $"Live Watch — {item.SelectedTorrent.Quality} ({item.SelectedTorrent.SizeLabel})";
                dto["MediaSources"] = new JsonArray
                {
                    BuildMediaSourceDto(item, placeholderUrl, item.SelectedTorrent.SizeBytes, $"{prefix}_{item.Id}", label)
                };
            }
        }

        return dto;
    }

    private static JsonObject BuildMediaSourceDto(
        VirtualMovieItem item,
        string streamUrl,
        long sizeBytes,
        string? sourceIdOverride = null,
        string? labelOverride = null)
    {
        var sourceId = string.IsNullOrWhiteSpace(sourceIdOverride) ? item.Id : sourceIdOverride;
        var label = labelOverride ?? item.DisplayName;
        var relPath = new Uri(streamUrl).PathAndQuery;
        return new JsonObject
        {
            ["Protocol"] = "Http",
            ["Id"] = sourceId,
            ["Path"] = streamUrl,
            ["DirectStreamUrl"] = relPath,
            ["Type"] = "Default",
            ["Container"] = "mp4",
            ["Size"] = sizeBytes > 0 ? sizeBytes : item.SelectedTorrent.SizeBytes,
            ["Name"] = label,
            ["IsRemote"] = true,
            ["ReadAtNativeFramerate"] = false,
            ["IgnoreDts"] = false,
            ["IgnoreIndex"] = false,
            ["GenPtsInput"] = false,
            ["SupportsTranscoding"] = false,
            ["SupportsDirectStream"] = true,
            ["SupportsDirectPlay"] = true,
            ["IsInfiniteStream"] = false,
            ["RequiresOpening"] = false,
            ["RequiresClosing"] = false,
            ["RequiresLooping"] = false,
            ["SupportsProbing"] = false,
            ["RequiredHttpHeaders"] = new JsonObject(),
            ["RunTimeTicks"] = item.RuntimeMinutes.HasValue ? item.RuntimeMinutes.Value * 600_000_000L : null,
            ["MediaStreams"] = new JsonArray
            {
                new JsonObject
                {
                    ["Type"] = "Video",
                    ["Codec"] = "h264",
                    ["Index"] = 0,
                    ["IsDefault"] = true
                },
                new JsonObject
                {
                    ["Type"] = "Audio",
                    ["Codec"] = "aac",
                    ["Index"] = 1,
                    ["IsDefault"] = true
                }
            }
        };
    }

    [GeneratedRegex(@"^/(?:Users/[^/]+/)?Items/?$", RegexOptions.IgnoreCase)]
    private static partial Regex ItemsSearchRouteRegex();

    [GeneratedRegex(@"^/(?:Users/[^/]+/)?Items/([0-9a-fA-F\-]{32,36})/?$", RegexOptions.IgnoreCase)]
    private static partial Regex ItemDetailRouteRegex();

    [GeneratedRegex(@"^/Items/([0-9a-fA-F\-]{32,36})/PlaybackInfo/?$", RegexOptions.IgnoreCase)]
    private static partial Regex PlaybackInfoRouteRegex();

    [GeneratedRegex(@"^/Items/([0-9a-fA-F\-]{32,36})/Images/Primary(?:/\d+)?/?$", RegexOptions.IgnoreCase)]
    private static partial Regex ImageRouteRegex();

    [GeneratedRegex(@"^/SeedrPlugin/Stream/([^/]+)/?$", RegexOptions.IgnoreCase)]
    private static partial Regex StreamRouteRegex();
}
