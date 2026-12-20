/* Jellyfin Seedr Search Integration (YTS + Fallback + Live Watch + Download & Watch) */
(function () {
  "use strict";

  if (window.__JF_SEEDR_LOADED__) return;
  window.__JF_SEEDR_LOADED__ = true;

  function detectBridgeUrl() {
    if (window.SEEDR_BRIDGE_URL) return String(window.SEEDR_BRIDGE_URL).replace(/\/+$/, "");
    const script = document.currentScript || document.querySelector('script[src*="jellyfin-seedr.js"]');
    if (script && script.src) {
      try {
        const u = new URL(script.src);
        return u.origin;
      } catch (_e) {}
    }
    return `${location.protocol}//${location.hostname}:8787`;
  }

  const BRIDGE = detectBridgeUrl();

  const state = {
    query: "",
    searchResp: null,
    searching: false,
    searchError: null,
    under2gb: true,
    showLocal: false,
    seedr: { connected: false, email: null, listing: null },
    downloads: [],
    live: [],
    settings: null,
    drawerOpen: false,
    activeTab: "active",
    pollTimer: null,
    searchTimer: null,
    lastSearchSeq: 0,
    player: null, // { title, url, jellyfinItemId }
  };

  // ---- Utilities ----
  function esc(str) {
    return String(str == null ? "" : str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function fmtBytes(bytes) {
    const n = Number(bytes) || 0;
    if (n <= 0) return "0 B";
    const kb = 1024;
    const mb = kb * 1024;
    const gb = mb * 1024;
    if (n >= gb) return `${(n / gb).toFixed(2)} GB`;
    if (n >= mb) return `${(n / mb).toFixed(1)} MB`;
    if (n >= kb) return `${Math.round(n / kb)} KB`;
    return `${n} B`;
  }

  function fmtSpeed(bps) {
    const n = Number(bps) || 0;
    if (n <= 0) return "0 KB/s";
    return `${fmtBytes(n)}/s`;
  }

  function fmtEta(sec) {
    if (sec == null || sec < 0) return "--";
    const s = Math.floor(sec);
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const r = s % 60;
    if (h > 0) return `${h}h ${String(m).padStart(2, "0")}m`;
    if (m > 0) return `${m}m ${String(r).padStart(2, "0")}s`;
    return `${r}s`;
  }

  async function api(path, opts) {
    const res = await fetch(`${BRIDGE}${path}`, {
      headers: { "Content-Type": "application/json", ...(opts && opts.headers) },
      ...opts,
    });
    const text = await res.text();
    let data = null;
    try {
      data = text ? JSON.parse(text) : null;
    } catch (_e) {}
    if (!res.ok) {
      const msg = (data && data.detail) || `HTTP ${res.status}`;
      const err = new Error(msg);
      err.status = res.status;
      throw err;
    }
    return data;
  }

  function toast(msg, isErr) {
    let el = document.getElementById("jfs-toast");
    if (!el) {
      el = document.createElement("div");
      el.id = "jfs-toast";
      document.body.appendChild(el);
    }
    el.textContent = msg;
    el.className = isErr ? "jfs-toast jfs-toast-err show" : "jfs-toast show";
    clearTimeout(toast._t);
    toast._t = setTimeout(() => el.classList.remove("show"), 3600);
  }

  function openInJellyfin(itemId) {
    if (!itemId) return;
    if (window.Emby && window.Emby.Page && typeof window.Emby.Page.showItem === "function") {
      window.Emby.Page.showItem(itemId);
      return;
    }
    location.hash = `#/details?id=${encodeURIComponent(itemId)}`;
  }

  // ---- CSS ----
  function injectStyles() {
    if (document.getElementById("jfs-styles")) return;
    const style = document.createElement("style");
    style.id = "jfs-styles";
    style.textContent = `
      .jfs-section {
        margin: 24px 3.3% 80px;
        padding: 18px 20px;
        background: rgba(16, 18, 28, 0.88);
        border: 1px solid rgba(170, 92, 195, 0.28);
        border-radius: 14px;
        color: #f1f5f9;
        font-family: inherit;
        box-shadow: 0 12px 32px rgba(0, 0, 0, 0.35);
      }
      .jfs-header {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: 12px;
        margin-bottom: 14px;
      }
      .jfs-title {
        font-size: 1.15rem;
        font-weight: 600;
        display: flex;
        align-items: center;
        gap: 8px;
      }
      .jfs-badge {
        font-size: 0.72rem;
        padding: 2px 8px;
        border-radius: 999px;
        background: rgba(0, 164, 220, 0.2);
        color: #5fd2ff;
        border: 1px solid rgba(0, 164, 220, 0.35);
        font-weight: 600;
      }
      .jfs-badge-ok { background: rgba(34, 197, 94, 0.18); color: #86efac; border-color: rgba(34, 197, 94, 0.35); }
      .jfs-badge-warn { background: rgba(234, 179, 8, 0.16); color: #fde047; border-color: rgba(234, 179, 8, 0.32); }
      .jfs-badge-fb { background: rgba(170, 92, 195, 0.2); color: #e9b9ff; border-color: rgba(170, 92, 195, 0.38); }
      .jfs-controls { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; font-size: 0.86rem; }
      .jfs-toggle { display: inline-flex; align-items: center; gap: 6px; cursor: pointer; color: #cbd5e1; user-select: none; }
      .jfs-grid {
        display: grid;
        grid-template-columns: repeat(auto-fill, minmax(290px, 1fr));
        gap: 14px;
      }
      .jfs-card {
        display: flex;
        gap: 12px;
        background: rgba(255, 255, 255, 0.04);
        border: 1px solid rgba(255, 255, 255, 0.08);
        border-radius: 12px;
        padding: 10px;
        transition: border-color 0.15s, background 0.15s;
      }
      .jfs-card:hover { border-color: rgba(0, 164, 220, 0.5); background: rgba(255, 255, 255, 0.065); }
      .jfs-card-local { opacity: 0.78; }
      .jfs-poster {
        width: 82px;
        height: 122px;
        border-radius: 8px;
        object-fit: cover;
        background: #1e2436;
        flex-shrink: 0;
      }
      .jfs-poster-empty {
        display: flex; align-items: center; justify-content: center;
        color: #64748b; font-size: 0.75rem; text-align: center; padding: 6px;
      }
      .jfs-body { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 6px; }
      .jfs-movie-title { font-size: 0.96rem; font-weight: 600; color: #f8fafc; line-height: 1.25; overflow: hidden; text-overflow: ellipsis; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; }
      .jfs-meta { font-size: 0.78rem; color: #94a3b8; display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
      .jfs-select {
        width: 100%;
        background: #111625;
        color: #e2e8f0;
        border: 1px solid rgba(255, 255, 255, 0.16);
        border-radius: 8px;
        padding: 5px 8px;
        font-size: 0.8rem;
      }
      .jfs-actions { display: flex; gap: 6px; flex-wrap: wrap; margin-top: auto; }
      .jfs-btn {
        appearance: none;
        border: 0;
        border-radius: 8px;
        padding: 6px 10px;
        font-size: 0.78rem;
        font-weight: 600;
        cursor: pointer;
        transition: filter 0.15s, transform 0.08s;
        color: #fff;
        display: inline-flex;
        align-items: center;
        gap: 5px;
      }
      .jfs-btn:hover { filter: brightness(1.1); }
      .jfs-btn:active { transform: translateY(1px); }
      .jfs-btn:disabled { opacity: 0.5; cursor: not-allowed; }
      .jfs-btn-live { background: linear-gradient(135deg, #00a4dc, #2563eb); flex: 1; justify-content: center; }
      .jfs-btn-dl { background: linear-gradient(135deg, #aa5cc3, #7c3aed); flex: 1; justify-content: center; }
      .jfs-btn-ghost { background: rgba(255, 255, 255, 0.1); color: #e2e8f0; }
      .jfs-btn-danger { background: rgba(220, 38, 38, 0.8); }
      .jfs-btn-ok { background: rgba(22, 163, 74, 0.85); }
      .jfs-empty { color: #94a3b8; font-size: 0.9rem; padding: 8px 0; }
      .jfs-local-toggle { margin-top: 14px; font-size: 0.84rem; color: #94a3b8; cursor: pointer; background: none; border: 0; padding: 4px 0; text-decoration: underline; }

      /* Floating pill & drawer */
      #jfs-fab {
        position: fixed;
        right: 18px;
        bottom: 18px;
        z-index: 9998;
        background: linear-gradient(135deg, #00a4dc, #aa5cc3);
        color: #fff;
        border: 0;
        border-radius: 999px;
        padding: 10px 16px;
        font-size: 0.86rem;
        font-weight: 600;
        cursor: pointer;
        box-shadow: 0 8px 24px rgba(0, 0, 0, 0.45);
        display: flex;
        align-items: center;
        gap: 8px;
      }
      #jfs-fab .jfs-count {
        background: rgba(15, 23, 42, 0.85);
        padding: 1px 7px;
        border-radius: 999px;
        font-size: 0.74rem;
      }
      #jfs-drawer {
        position: fixed;
        right: 18px;
        bottom: 68px;
        width: min(440px, calc(100vw - 28px));
        max-height: min(74vh, 640px);
        z-index: 9999;
        background: #0f1320;
        border: 1px solid rgba(255, 255, 255, 0.14);
        border-radius: 16px;
        box-shadow: 0 20px 50px rgba(0, 0, 0, 0.6);
        color: #f1f5f9;
        display: none;
        flex-direction: column;
        overflow: hidden;
        font-family: inherit;
      }
      #jfs-drawer.open { display: flex; }
      .jfs-d-head {
        display: flex; align-items: center; justify-content: space-between;
        padding: 12px 16px; border-bottom: 1px solid rgba(255, 255, 255, 0.08);
        font-weight: 600;
      }
      .jfs-tabs { display: flex; border-bottom: 1px solid rgba(255, 255, 255, 0.08); }
      .jfs-tab {
        flex: 1; padding: 9px 6px; background: none; border: 0; color: #94a3b8;
        font-size: 0.82rem; font-weight: 600; cursor: pointer;
        border-bottom: 2px solid transparent;
      }
      .jfs-tab.active { color: #5fd2ff; border-bottom-color: #00a4dc; }
      .jfs-d-body { padding: 12px 14px; overflow-y: auto; display: flex; flex-direction: column; gap: 10px; }
      .jfs-item {
        background: rgba(255, 255, 255, 0.04);
        border: 1px solid rgba(255, 255, 255, 0.08);
        border-radius: 10px;
        padding: 10px;
        display: flex;
        flex-direction: column;
        gap: 6px;
      }
      .jfs-item-top { display: flex; justify-content: space-between; gap: 8px; font-size: 0.88rem; font-weight: 600; }
      .jfs-item-sub { font-size: 0.76rem; color: #94a3b8; }
      .jfs-bar { width: 100%; height: 6px; background: rgba(255, 255, 255, 0.1); border-radius: 999px; overflow: hidden; }
      .jfs-bar > div { height: 100%; background: linear-gradient(90deg, #00a4dc, #aa5cc3); transition: width 0.25s; }
      .jfs-input {
        width: 100%; box-sizing: border-box;
        background: #171d30; color: #f8fafc;
        border: 1px solid rgba(255, 255, 255, 0.14);
        border-radius: 8px; padding: 7px 10px; font-size: 0.84rem;
      }
      .jfs-field { display: flex; flex-direction: column; gap: 4px; font-size: 0.78rem; color: #cbd5e1; }
      .jfs-toast {
        position: fixed; left: 50%; bottom: 26px; transform: translateX(-50%) translateY(16px);
        background: #111827; color: #f8fafc; border: 1px solid rgba(0, 164, 220, 0.5);
        padding: 9px 16px; border-radius: 10px; font-size: 0.85rem; font-weight: 500;
        opacity: 0; pointer-events: none; transition: opacity 0.2s, transform 0.2s; z-index: 10002;
      }
      .jfs-toast.show { opacity: 1; transform: translateX(-50%) translateY(0); }
      .jfs-toast-err { border-color: rgba(239, 68, 68, 0.7); background: #2b1116; }

      /* Player modal */
      #jfs-player-modal {
        position: fixed; inset: 0; z-index: 10001;
        background: rgba(0, 0, 0, 0.86);
        display: none; align-items: center; justify-content: center; padding: 20px;
      }
      #jfs-player-modal.open { display: flex; }
      .jfs-player-box {
        width: min(1040px, 96vw); background: #0b0e17; border-radius: 14px;
        border: 1px solid rgba(255, 255, 255, 0.15); overflow: hidden;
      }
      .jfs-player-head {
        display: flex; align-items: center; justify-content: space-between;
        padding: 10px 16px; color: #f8fafc; font-weight: 600;
        border-bottom: 1px solid rgba(255, 255, 255, 0.08);
      }
      .jfs-player-box video { width: 100%; max-height: 75vh; background: #000; display: block; }
    `;
    document.head.appendChild(style);
  }

  // ---- Search injection into Jellyfin Search page ----
  function isOnSearchPage() {
    const h = (location.hash || "").toLowerCase();
    return h.includes("search") || Boolean(document.getElementById("searchTextInput"));
  }

  function findSearchInput() {
    return (
      document.getElementById("searchTextInput") ||
      document.querySelector('#searchPage input[type="search"], #searchPage input[type="text"], .searchFields input')
    );
  }

  function findSearchAnchor() {
    const visibleResults = Array.from(document.querySelectorAll(".searchResults")).find(
      (el) => el.offsetParent !== null
    );
    if (visibleResults) return { el: visibleResults, mode: "after" };
    const page = document.querySelector("#searchPage .padded-bottom-page, #searchPage, .page:not(.hide)");
    if (page && isOnSearchPage()) return { el: page, mode: "append" };
    return null;
  }

  function getQueryFromHash() {
    const h = location.hash || "";
    const idx = h.indexOf("?");
    if (idx === -1) return "";
    const params = new URLSearchParams(h.slice(idx + 1));
    return (params.get("query") || params.get("q") || "").trim();
  }

  function ensureResultsContainer() {
    let container = document.getElementById("jf-seedr-results");
    if (!isOnSearchPage() || !state.query) {
      if (container) container.style.display = "none";
      return null;
    }
    const anchor = findSearchAnchor();
    if (!anchor) return null;
    if (!container) {
      container = document.createElement("section");
      container.id = "jf-seedr-results";
      container.className = "jfs-section";
      container.addEventListener("click", onResultsClick);
    }
    container.style.display = "block";
    if (anchor.mode === "after") {
      if (container.previousElementSibling !== anchor.el) {
        anchor.el.insertAdjacentElement("afterend", container);
      }
    } else if (!anchor.el.contains(container)) {
      anchor.el.appendChild(container);
    }
    return container;
  }

  function triggerSearch(q) {
    const cleaned = (q || "").trim();
    if (cleaned === state.query && (state.searching || state.searchResp)) {
      renderResults();
      return;
    }
    state.query = cleaned;
    clearTimeout(state.searchTimer);
    if (!cleaned || cleaned.length < 2) {
      state.searchResp = null;
      state.searching = false;
      state.searchError = null;
      renderResults();
      return;
    }
    state.searching = true;
    state.searchError = null;
    renderResults();

    const seq = ++state.lastSearchSeq;
    state.searchTimer = setTimeout(async () => {
      try {
        const resp = await api(`/api/search?q=${encodeURIComponent(cleaned)}`);
        if (seq !== state.lastSearchSeq) return;
        state.searchResp = resp;
        state.searching = false;
        renderResults();
      } catch (err) {
        if (seq !== state.lastSearchSeq) return;
        state.searching = false;
        state.searchError = err.message || "Search failed";
        renderResults();
      }
    }, 380);
  }

  function filterTorrents(torrents) {
    if (!Array.isArray(torrents) || torrents.length === 0) return [];
    if (!state.under2gb) return torrents;
    const under = torrents.filter((t) => t.is_under_2gb);
    return under.length > 0 ? under : torrents;
  }

  function renderMovieCard(movie) {
    const opts = filterTorrents(movie.torrents);
    const hasUnder2 = movie.torrents.some((t) => t.is_under_2gb);
    const selectId = `jfs-sel-${movie.id}`;
    const posterHtml = movie.poster_url
      ? `<img class="jfs-poster" src="${esc(movie.poster_url)}" alt="${esc(movie.title)}" loading="lazy" />`
      : `<div class="jfs-poster jfs-poster-empty">${esc(movie.source)}</div>`;

    const metaBits = [];
    if (movie.year) metaBits.push(`<span>${esc(movie.year)}</span>`);
    if (movie.rating) metaBits.push(`<span>★ ${esc(Number(movie.rating).toFixed(1))}</span>`);
    if (movie.runtime_minutes) metaBits.push(`<span>${esc(movie.runtime_minutes)}m</span>`);
    metaBits.push(`<span class="jfs-badge ${movie.source === "Fallback" ? "jfs-badge-fb" : ""}">${esc(movie.source)}</span>`);
    if (movie.in_library) metaBits.push(`<span class="jfs-badge jfs-badge-ok">In Library</span>`);
    else if (state.under2gb && !hasUnder2) metaBits.push(`<span class="jfs-badge jfs-badge-warn">&gt;2 GB only</span>`);

    const optionsHtml = opts
      .map((t, i) => {
        const mark = t.is_under_2gb ? " • ≤2GB" : "";
        return `<option value="${i}">${esc(t.quality)} ${esc(t.type)} — ${esc(t.size_label)}${mark} (${t.seeds} seeds)</option>`;
      })
      .join("");

    let actionsHtml = "";
    if (movie.in_library && movie.jellyfin_item_id) {
      actionsHtml = `<button class="jfs-btn jfs-btn-ok" data-action="open-local" data-item-id="${esc(movie.jellyfin_item_id)}">▶ Play Local</button>`;
    } else {
      const encodedMovie = esc(JSON.stringify({ id: movie.id, title: movie.title, year: movie.year, poster_url: movie.poster_url, torrents: opts }));
      actionsHtml = `
        <button class="jfs-btn jfs-btn-live" data-action="live" data-select="${esc(selectId)}" data-movie="${encodedMovie}">▶ Live Watch</button>
        <button class="jfs-btn jfs-btn-dl" data-action="download" data-select="${esc(selectId)}" data-movie="${encodedMovie}">⬇ Download &amp; Watch</button>
      `;
    }

    return `
      <div class="jfs-card ${movie.in_library ? "jfs-card-local" : ""}">
        ${posterHtml}
        <div class="jfs-body">
          <div class="jfs-movie-title" title="${esc(movie.title)}">${esc(movie.title)}</div>
          <div class="jfs-meta">${metaBits.join("")}</div>
          ${movie.in_library ? "" : `<select id="${esc(selectId)}" class="jfs-select">${optionsHtml}</select>`}
          <div class="jfs-actions">${actionsHtml}</div>
        </div>
      </div>
    `;
  }

  function renderResults() {
    const container = ensureResultsContainer();
    if (!container) return;

    const resp = state.searchResp;
    const sourceBadge =
      resp && resp.used_source
        ? `<span class="jfs-badge ${resp.used_source === "Fallback" ? "jfs-badge-fb" : ""}">${esc(resp.used_source)}</span>`
        : "";
    const statusRight = state.seedr.connected
      ? `<span class="jfs-badge jfs-badge-ok">Seedr Connected</span>`
      : `<button class="jfs-btn jfs-btn-ghost" data-action="open-cloud">Sign in to Seedr</button>`;

    let bodyHtml = "";
    if (state.searching) {
      bodyHtml = `<div class="jfs-empty">Searching YTS &amp; fallback sources for "${esc(state.query)}"...</div>`;
    } else if (state.searchError) {
      bodyHtml = `<div class="jfs-empty">Could not reach Seedr bridge (${esc(BRIDGE)}): ${esc(state.searchError)}</div>`;
    } else if (resp) {
      const missing = resp.movies.filter((m) => !m.in_library);
      const local = resp.movies.filter((m) => m.in_library);
      if (resp.fallback_reason && resp.used_source === "Fallback") {
        bodyHtml += `<div class="jfs-empty" style="margin-bottom:8px;">Using fallback source (${esc(resp.fallback_reason)}).</div>`;
      }
      if (missing.length === 0 && local.length === 0) {
        bodyHtml += `<div class="jfs-empty">No online matches found for "${esc(state.query)}".</div>`;
      } else if (missing.length === 0) {
        bodyHtml += `<div class="jfs-empty">All matching results are already in your local Jellyfin library!</div>`;
      } else {
        bodyHtml += `<div class="jfs-grid">${missing.map(renderMovieCard).join("")}</div>`;
      }
      if (local.length > 0) {
        bodyHtml += `<button class="jfs-local-toggle" data-action="toggle-local">${state.showLocal ? "Hide" : "Show"} ${local.length} movie(s) already in your local library</button>`;
        if (state.showLocal) {
          bodyHtml += `<div class="jfs-grid" style="margin-top:10px;">${local.map(renderMovieCard).join("")}</div>`;
        }
      }
    }

    container.innerHTML = `
      <div class="jfs-header">
        <div class="jfs-title">Online Results — YTS / Seedr ${sourceBadge}</div>
        <div class="jfs-controls">
          <label class="jfs-toggle">
            <input type="checkbox" data-action="toggle-2gb" ${state.under2gb ? "checked" : ""} />
            Highlight ≤ 2 GB
          </label>
          ${statusRight}
        </div>
      </div>
      ${bodyHtml}
    `;
  }

  async function onResultsClick(ev) {
    const toggle2 = ev.target.closest('[data-action="toggle-2gb"]');
    if (toggle2) {
      state.under2gb = toggle2.checked;
      renderResults();
      return;
    }
    const btn = ev.target.closest("[data-action]");
    if (!btn) return;
    const action = btn.getAttribute("data-action");

    if (action === "open-cloud") {
      state.activeTab = "cloud";
      setDrawerOpen(true);
      return;
    }
    if (action === "toggle-local") {
      state.showLocal = !state.showLocal;
      renderResults();
      return;
    }
    if (action === "open-local") {
      openInJellyfin(btn.getAttribute("data-item-id"));
      return;
    }
    if (action === "live" || action === "download") {
      if (!state.seedr.connected) {
        toast("Please sign in to Seedr first", true);
        state.activeTab = "cloud";
        setDrawerOpen(true);
        return;
      }
      const movie = JSON.parse(btn.getAttribute("data-movie"));
      const sel = document.getElementById(btn.getAttribute("data-select"));
      const torrent = movie.torrents[Number(sel ? sel.value : 0)] || movie.torrents[0];
      if (!torrent) return;

      btn.disabled = true;
      try {
        const endpoint = action === "live" ? "/api/live" : "/api/downloads";
        await api(endpoint, {
          method: "POST",
          body: JSON.stringify({
            title: movie.title,
            year: movie.year,
            quality: torrent.quality,
            magnet_url: torrent.magnet_url,
            poster_url: movie.poster_url,
          }),
        });
        toast(
          action === "live"
            ? `Preparing Live Watch: ${movie.title}`
            : `Started Download: ${movie.title}`
        );
        state.activeTab = "active";
        setDrawerOpen(true);
        refreshActivity();
      } catch (err) {
        toast(err.message || "Request failed", true);
      } finally {
        btn.disabled = false;
      }
    }
  }

  // ---- Floating Pill, Drawer & Player Modal ----
  function mountOverlay() {
    if (document.getElementById("jfs-fab")) return;

    const fab = document.createElement("button");
    fab.id = "jfs-fab";
    fab.innerHTML = `<span>Seedr</span><span class="jfs-count" id="jfs-fab-count">0</span>`;
    fab.addEventListener("click", () => setDrawerOpen(!state.drawerOpen));
    document.body.appendChild(fab);

    const drawer = document.createElement("div");
    drawer.id = "jfs-drawer";
    drawer.innerHTML = `
      <div class="jfs-d-head">
        <span>Seedr Movie Manager</span>
        <button class="jfs-btn jfs-btn-ghost" id="jfs-close-drawer">✕</button>
      </div>
      <div class="jfs-tabs">
        <button class="jfs-tab active" data-tab="active">Active</button>
        <button class="jfs-tab" data-tab="cloud">Seedr Cloud</button>
        <button class="jfs-tab" data-tab="settings">Settings</button>
      </div>
      <div class="jfs-d-body" id="jfs-d-body"></div>
    `;
    document.body.appendChild(drawer);

    drawer.querySelector("#jfs-close-drawer").addEventListener("click", () => setDrawerOpen(false));
    drawer.querySelectorAll(".jfs-tab").forEach((t) => {
      t.addEventListener("click", () => {
        state.activeTab = t.getAttribute("data-tab");
        renderDrawer();
      });
    });
    drawer.querySelector("#jfs-d-body").addEventListener("click", onDrawerClick);
    drawer.querySelector("#jfs-d-body").addEventListener("submit", onDrawerSubmit);

    const modal = document.createElement("div");
    modal.id = "jfs-player-modal";
    modal.innerHTML = `
      <div class="jfs-player-box">
        <div class="jfs-player-head">
          <span id="jfs-player-title">Live Watch</span>
          <div style="display:flex;gap:8px;">
            <button class="jfs-btn jfs-btn-ok" id="jfs-player-jf" style="display:none;">Open in Jellyfin</button>
            <button class="jfs-btn jfs-btn-ghost" id="jfs-player-close">✕ Close</button>
          </div>
        </div>
        <video id="jfs-video" controls autoplay playsinline></video>
      </div>
    `;
    document.body.appendChild(modal);
    modal.querySelector("#jfs-player-close").addEventListener("click", closePlayer);
    modal.addEventListener("click", (e) => {
      if (e.target === modal) closePlayer();
    });
  }

  function openPlayer(title, url, jellyfinItemId) {
    const modal = document.getElementById("jfs-player-modal");
    const video = document.getElementById("jfs-video");
    const jfBtn = document.getElementById("jfs-player-jf");
    document.getElementById("jfs-player-title").textContent = title;
    video.src = url;
    if (jellyfinItemId) {
      jfBtn.style.display = "inline-flex";
      jfBtn.onclick = () => {
        closePlayer();
        openInJellyfin(jellyfinItemId);
      };
    } else {
      jfBtn.style.display = "none";
    }
    modal.classList.add("open");
  }

  function closePlayer() {
    const modal = document.getElementById("jfs-player-modal");
    const video = document.getElementById("jfs-video");
    video.pause();
    video.removeAttribute("src");
    video.load();
    modal.classList.remove("open");
  }

  function setDrawerOpen(open) {
    state.drawerOpen = open;
    const drawer = document.getElementById("jfs-drawer");
    if (!drawer) return;
    drawer.classList.toggle("open", open);
    if (open) {
      renderDrawer();
      refreshActivity();
      if (state.activeTab === "cloud") refreshSeedrStatus();
      if (state.activeTab === "settings") refreshSettings();
    }
  }

  function updateFabBadge() {
    const el = document.getElementById("jfs-fab-count");
    if (!el) return;
    const activeDl = state.downloads.filter((j) =>
      ["queued", "cloud_transferring", "fetching_link", "downloading"].includes(j.status)
    ).length;
    const activeLive = state.live.filter((s) => s.status === "cloud_transferring").length;
    el.textContent = String(activeDl + activeLive);
  }

  function renderDrawer() {
    const drawer = document.getElementById("jfs-drawer");
    if (!drawer || !state.drawerOpen) return;
    drawer.querySelectorAll(".jfs-tab").forEach((t) => {
      t.classList.toggle("active", t.getAttribute("data-tab") === state.activeTab);
    });
    const body = drawer.querySelector("#jfs-d-body");

    if (state.activeTab === "active") {
      let html = "";
      if (state.live.length > 0) {
        html += `<div class="jfs-item-sub" style="font-weight:600;color:#5fd2ff;">Live Watch</div>`;
        html += state.live
          .map((s) => {
            const pct = s.status === "ready" ? 100 : Math.round(s.cloud_progress || 0);
            const actions = [];
            if (s.status === "ready") {
              if (s.jellyfin_item_id) {
                actions.push(`<button class="jfs-btn jfs-btn-ok" data-dact="open-jf" data-id="${esc(s.jellyfin_item_id)}">▶ Jellyfin Player</button>`);
              }
              actions.push(`<button class="jfs-btn jfs-btn-live" data-dact="play-live" data-id="${esc(s.id)}" data-title="${esc(s.title)}" data-jf="${esc(s.jellyfin_item_id || "")}">▶ Play Here</button>`);
            }
            actions.push(`<button class="jfs-btn jfs-btn-danger" data-dact="del-live" data-id="${esc(s.id)}">Remove</button>`);
            return `
              <div class="jfs-item">
                <div class="jfs-item-top"><span>${esc(s.title)} ${s.quality ? `(${esc(s.quality)})` : ""}</span><span>${pct}%</span></div>
                <div class="jfs-bar"><div style="width:${pct}%"></div></div>
                <div class="jfs-item-sub">${esc(s.status_text)}</div>
                <div class="jfs-actions">${actions.join("")}</div>
              </div>
            `;
          })
          .join("");
      }

      html += `<div class="jfs-item-sub" style="font-weight:600;color:#e9b9ff;margin-top:4px;">Downloads</div>`;
      if (state.downloads.length === 0) {
        html += `<div class="jfs-empty">No downloads yet. Search for a movie in Jellyfin to start.</div>`;
      } else {
        html += state.downloads
          .map((j) => {
            const isCloud = j.status === "cloud_transferring";
            const pct = isCloud ? Math.round(j.cloud_progress || 0) : Math.round(j.progress || 0);
            const meta =
              j.status === "downloading"
                ? `${fmtBytes(j.bytes_downloaded)} / ${fmtBytes(j.total_bytes)} • ${fmtSpeed(j.speed_bps)} • ETA ${fmtEta(j.eta_seconds)}`
                : j.status_text;
            const actions = [];
            if (["queued", "cloud_transferring", "fetching_link", "downloading"].includes(j.status)) {
              actions.push(`<button class="jfs-btn jfs-btn-ghost" data-dact="pause-dl" data-id="${esc(j.id)}">Pause</button>`);
            }
            if (["paused", "failed"].includes(j.status)) {
              actions.push(`<button class="jfs-btn jfs-btn-live" data-dact="resume-dl" data-id="${esc(j.id)}">Resume</button>`);
            }
            if (j.status === "completed" && j.jellyfin_item_id) {
              actions.push(`<button class="jfs-btn jfs-btn-ok" data-dact="open-jf" data-id="${esc(j.jellyfin_item_id)}">▶ Watch in Jellyfin</button>`);
            }
            actions.push(`<button class="jfs-btn jfs-btn-danger" data-dact="del-dl" data-id="${esc(j.id)}">${["completed", "cancelled", "failed"].includes(j.status) ? "Clear" : "Cancel"}</button>`);
            return `
              <div class="jfs-item">
                <div class="jfs-item-top"><span>${esc(j.title)} ${j.quality ? `(${esc(j.quality)})` : ""}</span><span>${pct}%</span></div>
                <div class="jfs-bar"><div style="width:${pct}%"></div></div>
                <div class="jfs-item-sub">${esc(meta)}</div>
                <div class="jfs-actions">${actions.join("")}</div>
              </div>
            `;
          })
          .join("");
      }
      body.innerHTML = html;
      return;
    }

    if (state.activeTab === "cloud") {
      if (!state.seedr.connected) {
        body.innerHTML = `
          <form id="jfs-login-form" class="jfs-item">
            <div class="jfs-item-top"><span>Connect Seedr Account</span></div>
            <label class="jfs-field">Email<input class="jfs-input" name="email" type="email" required value="${esc(state.seedr.email || "")}" /></label>
            <label class="jfs-field">Password<input class="jfs-input" name="password" type="password" required /></label>
            <label class="jfs-toggle"><input type="checkbox" name="remember" checked /> Remember credentials (encrypted on server)</label>
            <button class="jfs-btn jfs-btn-live" type="submit">Sign In</button>
          </form>
        `;
        return;
      }
      const listing = state.seedr.listing;
      const used = listing ? listing.space_used : 0;
      const max = listing ? listing.space_max : 0;
      const pct = max > 0 ? Math.min(100, Math.round((used / max) * 100)) : 0;
      let html = `
        <div class="jfs-item">
          <div class="jfs-item-top"><span>${esc(state.seedr.email || "Connected")}</span><span>${fmtBytes(used)} / ${fmtBytes(max)}</span></div>
          <div class="jfs-bar"><div style="width:${pct}%"></div></div>
          <div class="jfs-actions">
            <button class="jfs-btn jfs-btn-ghost" data-dact="refresh-cloud">Refresh</button>
            <button class="jfs-btn jfs-btn-danger" data-dact="logout">Sign Out</button>
          </div>
        </div>
      `;
      if (listing && listing.torrents.length > 0) {
        html += `<div class="jfs-item-sub" style="font-weight:600;color:#5fd2ff;">Active Seedr Transfers</div>`;
        html += listing.torrents
          .map(
            (t) => `
          <div class="jfs-item">
            <div class="jfs-item-top"><span>${esc(t.name)}</span><span>${Math.round(t.progress)}%</span></div>
            <div class="jfs-bar"><div style="width:${Math.min(100, Math.round(t.progress))}%"></div></div>
            <div class="jfs-actions"><button class="jfs-btn jfs-btn-danger" data-dact="del-seedr-torrent" data-id="${t.id}">Delete</button></div>
          </div>`
          )
          .join("");
      }
      if (listing && listing.folders.length > 0) {
        html += `<div class="jfs-item-sub" style="font-weight:600;color:#e9b9ff;">Cloud Folders</div>`;
        html += listing.folders
          .map(
            (f) => `
          <div class="jfs-item">
            <div class="jfs-item-top"><span>${esc(f.name)}</span><span>${fmtBytes(f.size)}</span></div>
            <div class="jfs-actions"><button class="jfs-btn jfs-btn-danger" data-dact="del-seedr-folder" data-id="${f.id}">Delete</button></div>
          </div>`
          )
          .join("");
      } else {
        html += `<div class="jfs-empty">Seedr cloud storage is empty.</div>`;
      }
      body.innerHTML = html;
      return;
    }

    if (state.activeTab === "settings") {
      const s = state.settings || {};
      body.innerHTML = `
        <form id="jfs-settings-form" class="jfs-item">
          <label class="jfs-toggle"><input type="checkbox" name="under_2gb_default" ${s.under_2gb_default !== false ? "checked" : ""} /> Default to ≤ 2 GB filter (Seedr Free)</label>
          <label class="jfs-toggle"><input type="checkbox" name="auto_delete_seedr_after_download" ${s.auto_delete_seedr_after_download !== false ? "checked" : ""} /> Auto-delete from Seedr after download completes</label>
          <label class="jfs-field">Custom YTS Mirror (optional)<input class="jfs-input" name="custom_yts_mirror" placeholder="https://yts.mx" value="${esc(s.custom_yts_mirror || "")}" /></label>
          <label class="jfs-field">Jellyfin URL (inside Docker)<input class="jfs-input" name="jellyfin_url" value="${esc(s.jellyfin_url || "http://jellyfin:8096")}" /></label>
          <label class="jfs-field">Jellyfin API Key (${s.jellyfin_api_key_set ? "saved" : "optional — enables auto scan & instant play"})<input class="jfs-input" name="jellyfin_api_key" type="password" placeholder="${s.jellyfin_api_key_set ? "Leave blank to keep saved key" : "Paste API key from Dashboard > API Keys"}" /></label>
          <label class="jfs-field">Stream Base URL (for .strm files)<input class="jfs-input" name="stream_base_url" value="${esc(s.stream_base_url || "http://jellyfin-seedr:8787")}" /></label>
          <div class="jfs-actions">
            <button class="jfs-btn jfs-btn-live" type="submit">Save Settings</button>
            <button class="jfs-btn jfs-btn-ghost" type="button" data-dact="scan-jf">Scan Library</button>
          </div>
        </form>
      `;
    }
  }

  async function onDrawerClick(ev) {
    const btn = ev.target.closest("[data-dact]");
    if (!btn) return;
    const act = btn.getAttribute("data-dact");
    const id = btn.getAttribute("data-id");
    try {
      if (act === "open-jf") {
        setDrawerOpen(false);
        openInJellyfin(id);
      } else if (act === "play-live") {
        openPlayer(btn.getAttribute("data-title"), `${BRIDGE}/api/stream/${encodeURIComponent(id)}`, btn.getAttribute("data-jf") || null);
      } else if (act === "del-live") {
        await api(`/api/live/${encodeURIComponent(id)}`, { method: "DELETE" });
        await refreshActivity();
      } else if (act === "pause-dl") {
        await api(`/api/downloads/${encodeURIComponent(id)}/pause`, { method: "POST" });
        await refreshActivity();
      } else if (act === "resume-dl") {
        await api(`/api/downloads/${encodeURIComponent(id)}/resume`, { method: "POST" });
        await refreshActivity();
      } else if (act === "del-dl") {
        await api(`/api/downloads/${encodeURIComponent(id)}`, { method: "DELETE" });
        await refreshActivity();
      } else if (act === "refresh-cloud") {
        await refreshSeedrStatus();
      } else if (act === "logout") {
        await api(`/api/seedr/logout`, { method: "POST" });
        state.seedr = { connected: false, email: null, listing: null };
        renderDrawer();
        renderResults();
      } else if (act === "del-seedr-folder") {
        await api(`/api/seedr/folder/${encodeURIComponent(id)}`, { method: "DELETE" });
        await refreshSeedrStatus();
      } else if (act === "del-seedr-torrent") {
        await api(`/api/seedr/torrent/${encodeURIComponent(id)}`, { method: "DELETE" });
        await refreshSeedrStatus();
      } else if (act === "scan-jf") {
        const res = await api(`/api/jellyfin/scan`, { method: "POST" });
        toast(res.triggered ? "Jellyfin library scan triggered!" : "Add a Jellyfin API key first to auto-scan", !res.triggered);
      }
    } catch (err) {
      toast(err.message || "Action failed", true);
    }
  }

  async function onDrawerSubmit(ev) {
    ev.preventDefault();
    const form = ev.target;
    if (form.id === "jfs-login-form") {
      try {
        const res = await api("/api/seedr/login", {
          method: "POST",
          body: JSON.stringify({
            email: form.email.value,
            password: form.password.value,
            remember: form.remember.checked,
          }),
        });
        state.seedr = res;
        toast("Connected to Seedr!");
        renderDrawer();
        renderResults();
      } catch (err) {
        toast(err.message || "Login failed", true);
      }
    } else if (form.id === "jfs-settings-form") {
      try {
        const payload = {
          under_2gb_default: form.under_2gb_default.checked,
          auto_delete_seedr_after_download: form.auto_delete_seedr_after_download.checked,
          custom_yts_mirror: form.custom_yts_mirror.value.trim(),
          jellyfin_url: form.jellyfin_url.value.trim(),
          stream_base_url: form.stream_base_url.value.trim(),
        };
        if (form.jellyfin_api_key.value.trim()) {
          payload.jellyfin_api_key = form.jellyfin_api_key.value.trim();
        }
        state.settings = await api("/api/settings", { method: "PUT", body: JSON.stringify(payload) });
        state.under2gb = state.settings.under_2gb_default;
        toast("Settings saved!");
        renderDrawer();
        renderResults();
      } catch (err) {
        toast(err.message || "Failed to save settings", true);
      }
    }
  }

  async function refreshSeedrStatus() {
    try {
      state.seedr = await api("/api/seedr/status");
      if (state.drawerOpen && state.activeTab === "cloud") renderDrawer();
      renderResults();
    } catch (_e) {}
  }

  async function refreshSettings() {
    try {
      state.settings = await api("/api/settings");
      state.under2gb = state.settings.under_2gb_default !== false;
      if (state.drawerOpen && state.activeTab === "settings") renderDrawer();
    } catch (_e) {}
  }

  async function refreshActivity() {
    try {
      const [downloads, live] = await Promise.all([api("/api/downloads"), api("/api/live")]);
      state.downloads = downloads || [];
      state.live = live || [];
      updateFabBadge();
      if (state.drawerOpen && state.activeTab === "active") renderDrawer();
    } catch (_e) {}
  }

  function bindSearchHooks() {
    document.addEventListener("input", (ev) => {
      const input = findSearchInput();
      if (input && ev.target === input) {
        triggerSearch(input.value);
      }
    });

    const syncFromPage = () => {
      if (!isOnSearchPage()) {
        const el = document.getElementById("jf-seedr-results");
        if (el) el.style.display = "none";
        return;
      }
      const input = findSearchInput();
      const q = (input && input.value.trim()) || getQueryFromHash();
      if (q) triggerSearch(q);
      else ensureResultsContainer();
    };

    window.addEventListener("hashchange", () => setTimeout(syncFromPage, 250));
    window.addEventListener("popstate", () => setTimeout(syncFromPage, 250));

    // Re-attach section if Jellyfin SPA rerenders .searchResults
    const observer = new MutationObserver(() => {
      if (isOnSearchPage() && state.query) {
        ensureResultsContainer();
      }
    });
    observer.observe(document.body, { childList: true, subtree: true });

    setTimeout(syncFromPage, 400);
  }

  function init() {
    injectStyles();
    mountOverlay();
    bindSearchHooks();
    refreshSettings();
    refreshSeedrStatus();
    refreshActivity();
    state.pollTimer = setInterval(refreshActivity, 2500);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
