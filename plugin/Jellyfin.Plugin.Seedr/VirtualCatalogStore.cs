using System.Collections.Concurrent;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using MediaBrowser.Common.Configuration;

namespace Jellyfin.Plugin.Seedr;

public sealed class VirtualCatalogStore
{
    private readonly ConcurrentDictionary<string, VirtualMovieItem> _items = new(StringComparer.OrdinalIgnoreCase);
    private readonly string _cachePath;
    private readonly object _saveLock = new();

    public VirtualCatalogStore(IApplicationPaths appPaths)
    {
        var dir = Path.Combine(appPaths.PluginConfigurationsPath, "Jellyfin.Plugin.Seedr");
        Directory.CreateDirectory(dir);
        _cachePath = Path.Combine(dir, "virtual_items.json");
        LoadFromDisk();
    }

    public static string NormalizeId(string rawId) => rawId.Replace("-", string.Empty, StringComparison.Ordinal).ToLowerInvariant();

    public static string BuildDeterministicId(string mode, string title, int? year, string infoHash)
    {
        var seed = $"seedr-plugin:{mode}:{title.Trim().ToLowerInvariant()}:{year ?? 0}:{infoHash.Trim().ToUpperInvariant()}";
        var hash = SHA256.HashData(Encoding.UTF8.GetBytes(seed));
        Span<byte> guidBytes = stackalloc byte[16];
        hash.AsSpan(0, 16).CopyTo(guidBytes);
        // Mark version 4 / variant bits for RFC-compatible UUID
        guidBytes[6] = (byte)((guidBytes[6] & 0x0F) | 0x40);
        guidBytes[8] = (byte)((guidBytes[8] & 0x3F) | 0x80);
        return new Guid(guidBytes).ToString("N");
    }

    public VirtualMovieItem UpsertFromMovie(BridgeMovie movie, BridgeTorrent torrent, string mode)
    {
        var id = BuildDeterministicId(mode, movie.Title, movie.Year, torrent.Hash);
        var suffix = mode switch
        {
            "live" => $" [Live Watch • {torrent.Quality}]",
            "download" => $" [Download & Watch • {torrent.Quality}]",
            _ => string.Empty
        };

        var item = new VirtualMovieItem
        {
            Id = id,
            Mode = mode,
            Title = movie.Title,
            DisplayName = $"{movie.Title}{suffix}",
            Year = movie.Year,
            Rating = movie.Rating,
            RuntimeMinutes = movie.RuntimeMinutes,
            Genres = movie.Genres ?? [],
            PosterUrl = movie.PosterUrl,
            Summary = movie.Summary,
            Source = movie.Source,
            SelectedTorrent = torrent,
            CachedLiveStreamId = movie.LiveStreamId,
            UpdatedUnixSeconds = DateTimeOffset.UtcNow.ToUnixTimeSeconds()
        };

        _items.AddOrUpdate(id, item, (_, existing) =>
        {
            if (string.IsNullOrEmpty(item.CachedLiveStreamId))
            {
                item.CachedLiveStreamId = existing.CachedLiveStreamId;
            }
            return item;
        });

        TrimAndSave();
        return item;
    }

    public bool TryGet(string rawId, out VirtualMovieItem? item)
    {
        return _items.TryGetValue(NormalizeId(rawId), out item);
    }

    public void UpdateStreamId(string rawId, string streamId)
    {
        var key = NormalizeId(rawId);
        if (_items.TryGetValue(key, out var item))
        {
            item.CachedLiveStreamId = streamId;
            item.UpdatedUnixSeconds = DateTimeOffset.UtcNow.ToUnixTimeSeconds();
            TrimAndSave();
        }
    }

    private void LoadFromDisk()
    {
        try
        {
            if (!File.Exists(_cachePath))
            {
                return;
            }
            var json = File.ReadAllText(_cachePath);
            var list = JsonSerializer.Deserialize<List<VirtualMovieItem>>(json);
            if (list is null)
            {
                return;
            }
            foreach (var item in list)
            {
                if (!string.IsNullOrWhiteSpace(item.Id))
                {
                    _items[NormalizeId(item.Id)] = item;
                }
            }
        }
        catch
        {
            // Ignore corrupt cache; it repopulates on next search.
        }
    }

    private void TrimAndSave()
    {
        lock (_saveLock)
        {
            try
            {
                if (_items.Count > 500)
                {
                    var oldest = _items.Values
                        .OrderBy(i => i.UpdatedUnixSeconds)
                        .Take(_items.Count - 400)
                        .Select(i => i.Id)
                        .ToList();
                    foreach (var key in oldest)
                    {
                        _items.TryRemove(key, out _);
                    }
                }
                var tmp = _cachePath + ".tmp";
                File.WriteAllText(tmp, JsonSerializer.Serialize(_items.Values.ToList()));
                File.Move(tmp, _cachePath, overwrite: true);
            }
            catch
            {
                // Non-fatal persistence error.
            }
        }
    }
}
