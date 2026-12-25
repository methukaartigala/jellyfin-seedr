using MediaBrowser.Model.Plugins;

namespace Jellyfin.Plugin.Seedr;

public class PluginConfiguration : BasePluginConfiguration
{
    public string BridgeUrl { get; set; } = "http://jellyfin-seedr:8787";

    public bool EnableSearchInjection { get; set; } = true;

    public bool PreferUnder2Gb { get; set; } = true;

    /// <summary>
    /// "TwoCards" shows separate [Live Watch] and [Download &amp; Watch] cards (best for all Smart TVs).
    /// "SingleCard" shows one card per movie with two selectable MediaSource versions.
    /// </summary>
    public string SearchResultMode { get; set; } = "TwoCards";

    public int MaxExternalResults { get; set; } = 8;

    /// <summary>
    /// Seconds to wait for Seedr cloud caching when Play is pressed on a TV before timing out.
    /// </summary>
    public int LiveWaitSeconds { get; set; } = 25;

    /// <summary>
    /// Set to false if you already use JavaScript Injector on Jellyfin Web to avoid duplicate results there.
    /// </summary>
    public bool IncludeInWebClient { get; set; } = true;
}
