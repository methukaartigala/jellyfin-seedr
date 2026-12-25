using System.Net.Http.Json;
using System.Text.Json;

namespace Jellyfin.Plugin.Seedr;

public sealed class BridgeClient : IDisposable
{
    private readonly HttpClient _http;
    private readonly HttpClient _streamHttp;

    public BridgeClient()
    {
        _http = new HttpClient
        {
            Timeout = TimeSpan.FromSeconds(12)
        };
        _streamHttp = new HttpClient(new HttpClientHandler
        {
            AllowAutoRedirect = true
        })
        {
            Timeout = Timeout.InfiniteTimeSpan
        };
    }

    private static string GetBaseUrl()
    {
        var configured = Plugin.Instance?.Configuration?.BridgeUrl?.Trim();
        if (string.IsNullOrEmpty(configured))
        {
            configured = "http://jellyfin-seedr:8787";
        }
        return configured.TrimEnd('/');
    }

    public async Task<(bool Ok, string Message)> CheckHealthAsync(CancellationToken ct)
    {
        try
        {
            var resp = await _http.GetAsync($"{GetBaseUrl()}/api/health", ct).ConfigureAwait(false);
            var body = await resp.Content.ReadAsStringAsync(ct).ConfigureAwait(false);
            return (resp.IsSuccessStatusCode, body);
        }
        catch (Exception ex)
        {
            return (false, ex.Message);
        }
    }

    public async Task<BridgeSearchResponse?> SearchAsync(string query, CancellationToken ct)
    {
        var url = $"{GetBaseUrl()}/api/search?q={Uri.EscapeDataString(query)}";
        using var resp = await _http.GetAsync(url, ct).ConfigureAwait(false);
        if (!resp.IsSuccessStatusCode)
        {
            return null;
        }
        return await resp.Content.ReadFromJsonAsync<BridgeSearchResponse>(cancellationToken: ct).ConfigureAwait(false);
    }

    public async Task<BridgeLiveEntry?> StartLiveWatchAsync(VirtualMovieItem item, CancellationToken ct)
    {
        var payload = new BridgeActionRequest
        {
            Title = item.Title,
            Year = item.Year,
            Quality = item.SelectedTorrent.Quality,
            MagnetUrl = item.SelectedTorrent.MagnetUrl,
            PosterUrl = item.PosterUrl
        };
        using var resp = await _http.PostAsJsonAsync($"{GetBaseUrl()}/api/live", payload, ct).ConfigureAwait(false);
        if (!resp.IsSuccessStatusCode)
        {
            return null;
        }
        return await resp.Content.ReadFromJsonAsync<BridgeLiveEntry>(cancellationToken: ct).ConfigureAwait(false);
    }

    public async Task<BridgeLiveEntry?> GetLiveStatusAsync(string streamId, CancellationToken ct)
    {
        using var resp = await _http.GetAsync($"{GetBaseUrl()}/api/live/{Uri.EscapeDataString(streamId)}", ct).ConfigureAwait(false);
        if (!resp.IsSuccessStatusCode)
        {
            return null;
        }
        return await resp.Content.ReadFromJsonAsync<BridgeLiveEntry>(cancellationToken: ct).ConfigureAwait(false);
    }

    public async Task<bool> TriggerDownloadAsync(VirtualMovieItem item, CancellationToken ct)
    {
        var payload = new BridgeActionRequest
        {
            Title = item.Title,
            Year = item.Year,
            Quality = item.SelectedTorrent.Quality,
            MagnetUrl = item.SelectedTorrent.MagnetUrl,
            PosterUrl = item.PosterUrl
        };
        using var resp = await _http.PostAsJsonAsync($"{GetBaseUrl()}/api/downloads", payload, ct).ConfigureAwait(false);
        return resp.IsSuccessStatusCode;
    }

    public async Task<BridgeLiveEntry?> EnsureLiveStreamReadyAsync(
        VirtualMovieItem item,
        int waitSeconds,
        CancellationToken ct)
    {
        var entry = await StartLiveWatchAsync(item, ct).ConfigureAwait(false);
        if (entry is null || string.IsNullOrWhiteSpace(entry.Id))
        {
            return null;
        }
        if (string.Equals(entry.Status, "ready", StringComparison.OrdinalIgnoreCase))
        {
            return entry;
        }

        var deadline = DateTimeOffset.UtcNow.AddSeconds(Math.Clamp(waitSeconds, 3, 90));
        while (DateTimeOffset.UtcNow < deadline && !ct.IsCancellationRequested)
        {
            await Task.Delay(1500, ct).ConfigureAwait(false);
            var status = await GetLiveStatusAsync(entry.Id, ct).ConfigureAwait(false);
            if (status is null)
            {
                break;
            }
            if (string.Equals(status.Status, "ready", StringComparison.OrdinalIgnoreCase))
            {
                return status;
            }
            if (string.Equals(status.Status, "failed", StringComparison.OrdinalIgnoreCase) ||
                string.Equals(status.Status, "removed", StringComparison.OrdinalIgnoreCase))
            {
                return status;
            }
        }
        return entry;
    }

    public Task<HttpResponseMessage> SendStreamRequestAsync(
        string method,
        string streamId,
        string? rangeHeader,
        CancellationToken ct)
    {
        var req = new HttpRequestMessage(
            string.Equals(method, "HEAD", StringComparison.OrdinalIgnoreCase) ? HttpMethod.Head : HttpMethod.Get,
            $"{GetBaseUrl()}/api/stream/{Uri.EscapeDataString(streamId)}");
        if (!string.IsNullOrWhiteSpace(rangeHeader))
        {
            req.Headers.TryAddWithoutValidation("Range", rangeHeader);
        }
        return _streamHttp.SendAsync(req, HttpCompletionOption.ResponseHeadersRead, ct);
    }

    public Task<HttpResponseMessage> FetchPosterAsync(string posterUrl, CancellationToken ct)
    {
        var req = new HttpRequestMessage(HttpMethod.Get, posterUrl);
        req.Headers.TryAddWithoutValidation("User-Agent", "JellyfinSeedrPlugin/1.0");
        return _http.SendAsync(req, HttpCompletionOption.ResponseHeadersRead, ct);
    }

    public void Dispose()
    {
        _http.Dispose();
        _streamHttp.Dispose();
    }
}
