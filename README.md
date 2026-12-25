# Jellyfin Seedr Bridge

Adds **[seedrmovie-android](https://github.com/methukaartigala/seedrmovie-android)** features directly into **Jellyfin 10.11.x Web Search** (using a lightweight Docker bridge + the `File Transformation` and `JavaScript Injector` Jellyfin plugins — no patching of Jellyfin core files required).

## Features

- **Unified Search inside Jellyfin:** Typing in Jellyfin Search also searches **YTS** (multi-mirror with redirect support) and falls back automatically to **ApiBay** if YTS is unreachable or returns no results.
- **Local Library Deduplication:** Movies already in your Jellyfin Movies folder (or Jellyfin DB when an API key is configured) are tagged **In Library** and collapsed below missing movies.
- **Two Actions for Missing Movies:**
  - **Live Watch:** Sends the magnet to Seedr cloud, tracks caching %, writes a `.strm` under `Movies/_SeedrLive/`, and streams via an HTTP `Range` proxy (`/api/stream/{id}`) that transparently refreshes expired Seedr CDN links (`401`/`403`/`404`/`410`). Includes an in-page HTML5 player modal fallback.
  - **Download & Watch:** Resumable HTTP `Range` downloader (pause/resume/cancel, speed, ETA, exponential backoff reconnect, CDN link refresh) saving directly into `Movies/<Title (Year)>/`, optional auto-delete from Seedr cloud after completion (ideal for the 2 GB free limit), automatic cleanup of matching `.strm` stubs, and Jellyfin library scan trigger.
- **Under 2 GB Filter:** Highlights and prioritizes releases under 2 GB by default (toggleable for Seedr Pro).
- **Seedr Account & Cloud Browser:** OAuth login with token refresh, **Fernet-encrypted** credentials/tokens stored on disk, storage quota bar, active transfers, and delete controls.
- **Standalone Web UI:** Also usable directly at `http://<server-ip>:8787/`.

## Quick Start

### 1. Start the Bridge Container

```bash
git clone https://github.com/methukaartigala/jellyfin-seedr.git
cd jellyfin-seedr
cp docker-compose.example.yml docker-compose.yml
```

Edit `docker-compose.yml` to match:
- `/path/to/jellyfin-seedr-config:/data` — persistent encrypted config & state
- `/path/to/jellyfin/media/Movies:/movies` — the same Movies folder mounted in Jellyfin
- `YOUR_JELLYFIN_DOCKER_NETWORK` — your Jellyfin Docker network (check with `docker network ls`)
- `user: "1000:1000"` — UID/GID that owns your Movies folder
- `JELLYFIN_URL` / `STREAM_BASE_URL` — container hostnames reachable on that Docker network

Then build and start:

```bash
docker compose up -d --build
```

Verify it is running at `http://<server-ip>:8787/` (or `http://localhost:8787/`).

### 2. Connect It to Jellyfin Web Search

1. Open **Jellyfin Dashboard → Plugins → Repositories → `+`** and add:
   - **File Transformation:** `https://www.iamparadox.dev/jellyfin/plugins/manifest.json`
   - **JavaScript Injector:** `https://raw.githubusercontent.com/n00bcodr/jellyfin-plugins/main/manifest.json`
2. Refresh the catalog (**Dashboard → Scheduled Tasks → Update Plugins → Run**, or restart Jellyfin).
3. Go to **Plugins → Available**, install both **File Transformation** and **JavaScript Injector**, then **restart Jellyfin**.
4. Open **Dashboard → Plugins → JavaScript Injector**, click **Add Custom JavaScript** (check **Enabled**), paste this loader, and click **Save**:

```javascript
(function () {
  if (window.__JF_SEEDR_LOADER__) return;
  window.__JF_SEEDR_LOADER__ = true;
  var s = document.createElement('script');
  s.src = location.protocol + '//' + location.hostname + ':8787/jellyfin-seedr.js?v=' + Date.now();
  document.head.appendChild(s);
})();
```

5. Hard-refresh Jellyfin (`Ctrl+Shift+R`). You'll see the floating **Seedr** button in the bottom-right corner and online results right below local results whenever you search.

### 3. Sign In & Enable Auto Library Scan

1. Click the floating **Seedr** button → **Seedr Cloud** → sign in (enable **Remember credentials**).
2. *(Recommended)* In **Jellyfin Dashboard → API Keys**, create an API key (e.g., `jellyfin-seedr`).
3. Paste it into **Seedr → Settings → Jellyfin API Key** and click **Save Settings**.

This enables exact database matching (**Play Local**), automatic library refreshes after downloads or `.strm` creation, and one-click **Watch in Jellyfin**.

## Project Layout

| Path | Purpose |
| --- | --- |
| `app/main.py` | FastAPI server, CORS/PNA headers, REST endpoints, static UI serving |
| `app/search.py` | Multi-mirror YTS API v2 search + ApiBay fallback |
| `app/seedr_client.py` | Async Seedr OAuth client, token refresh, cloud polling & file link fetch |
| `app/downloader.py` | Resumable HTTP `Range` downloader with backoff & CDN link refresh |
| `app/live_streams.py` | Live Watch `.strm` writer + Range-forwarding stream proxy |
| `app/jellyfin_client.py` | Local Movies matcher, Jellyfin API lookup & library scan trigger |
| `app/storage.py` | Fernet-encrypted credentials/tokens & persistent JSON state |
| `static/jellyfin-seedr.js` | Jellyfin Web Search injection script + Seedr drawer & player modal |
| `static/index.html` | Standalone web dashboard |
| `tests/test_core.py` | Unit tests |

## Running Tests

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -v
node --check static/jellyfin-seedr.js
```

## Smart TV & Mobile Apps (Native C# Jellyfin Plugin)

Native Jellyfin TV and mobile apps (Android TV, Google TV, Roku, Apple TV, Samsung Tizen, LG webOS) do not execute injected Web JS. The **`Seedr Smart TV`** C# plugin intercepts Jellyfin's backend search API (`/Items`, `/Search/Hints`) so missing movies appear natively inside the TV app as **`[Live Watch]`** and **`[Download & Watch]`** cards (or a single card with version selection), with poster proxying and Range-seeking stream playback (`/SeedrPlugin/Stream/{id}`).

### Install the Plugin via Repository Manifest

1. Ensure the `jellyfin-seedr` Docker bridge is running on the same Docker network as Jellyfin.
2. Open **Jellyfin Dashboard → Plugins → Repositories → `+`** and add:
   - **Name:** `Seedr Smart TV`
   - **URL:** `https://raw.githubusercontent.com/methukaartigala/jellyfin-seedr/main/manifest.json`
3. Refresh the catalog (**Dashboard → Scheduled Tasks → Update Plugins → Run** or restart Jellyfin).
4. Go to **Plugins → Available**, install **Seedr Smart TV**, and **restart Jellyfin**.
5. Open **Dashboard → Plugins → Seedr Smart TV**, verify the **Bridge URL** (default `http://jellyfin-seedr:8787`), and click **Test Bridge Connection**.

> **Tip for Jellyfin Web users:** If you also use `JavaScript Injector` on Jellyfin Web, uncheck **Also include results in Jellyfin Web** in the plugin settings to avoid showing duplicate results in the browser.

### Building the Plugin from Source

No local .NET SDK required (builds with Docker):

```bash
docker run --rm -v "$(pwd)/plugin/Jellyfin.Plugin.Seedr:/src" -w /src \
  mcr.microsoft.com/dotnet/sdk:9.0 dotnet publish -c Release -o /src/dist
```

## Notes

- **Disclaimer:** Only download or stream content you have the right to access. You are responsible for how you use this tool.
