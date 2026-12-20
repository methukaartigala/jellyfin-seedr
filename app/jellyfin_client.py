from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

import httpx

from app.models import VIDEO_EXTENSIONS, extract_year, normalize_title_for_match
from app.storage import SecureStore


class JellyfinClient:
    """Matches search results against local Movies + Jellyfin API and triggers library scans."""

    def __init__(
        self,
        http_client: httpx.AsyncClient,
        store: SecureStore,
        movies_dir: str,
    ) -> None:
        self.http_client = http_client
        self.store = store
        self.movies_dir = Path(movies_dir)

    def _headers(self) -> dict[str, str]:
        settings = self.store.load_settings()
        headers = {"Accept": "application/json"}
        if settings.jellyfin_api_key.strip():
            headers["X-Emby-Token"] = settings.jellyfin_api_key.strip()
        return headers

    def scan_local_movies_fs(self) -> list[tuple[str, Optional[int]]]:
        """Scan /movies directory directly (works even without a Jellyfin API key)."""
        settings = self.store.load_settings()
        skip_dirs = {"downloads", settings.live_subdir.lower(), ".recycle", "@eadir"}
        entries: list[tuple[str, Optional[int]]] = []
        if not self.movies_dir.exists():
            return entries

        try:
            for child in self.movies_dir.iterdir():
                if child.name.lower() in skip_dirs or child.name.startswith("."):
                    continue
                if child.is_dir():
                    norm = normalize_title_for_match(child.name)
                    if norm:
                        entries.append((norm, extract_year(child.name)))
                    # Also check one level deeper for multi-movie collection folders
                    try:
                        for sub in child.iterdir():
                            if sub.is_file() and sub.suffix.lstrip(".").lower() in VIDEO_EXTENSIONS:
                                sub_norm = normalize_title_for_match(sub.name)
                                if sub_norm and sub_norm != norm:
                                    entries.append((sub_norm, extract_year(sub.name)))
                    except OSError:
                        pass
                elif child.is_file() and child.suffix.lstrip(".").lower() in VIDEO_EXTENSIONS:
                    norm = normalize_title_for_match(child.name)
                    if norm:
                        entries.append((norm, extract_year(child.name)))
        except OSError:
            pass
        return entries

    async def lookup_jellyfin_movies(self, query: str) -> list[dict]:
        """Query Jellyfin API for matching local movies if an API key is configured."""
        settings = self.store.load_settings()
        if not settings.jellyfin_api_key.strip() or not settings.jellyfin_url.strip():
            return []
        base = settings.jellyfin_url.rstrip("/")
        try:
            resp = await self.http_client.get(
                f"{base}/Items",
                params={
                    "SearchTerm": query,
                    "IncludeItemTypes": "Movie",
                    "Recursive": "true",
                    "Fields": "Path,ProductionYear",
                    "Limit": 25,
                },
                headers=self._headers(),
                timeout=6.0,
            )
            if not resp.is_success:
                return []
            return list((resp.json() or {}).get("Items") or [])
        except Exception:
            return []

    def match_in_fs(
        self,
        title: str,
        year: Optional[int],
        fs_entries: list[tuple[str, Optional[int]]],
    ) -> bool:
        target = normalize_title_for_match(title)
        if not target:
            return False
        for norm, entry_year in fs_entries:
            if norm == target:
                if year and entry_year and abs(year - entry_year) > 1:
                    continue
                return True
        return False

    def match_in_jellyfin_items(
        self,
        title: str,
        year: Optional[int],
        jf_items: list[dict],
    ) -> Optional[str]:
        target = normalize_title_for_match(title)
        if not target:
            return None
        for item in jf_items:
            name = str(item.get("Name") or "")
            item_norm = normalize_title_for_match(name)
            item_year = item.get("ProductionYear")
            if item_norm == target:
                if year and item_year and abs(int(year) - int(item_year)) > 1:
                    continue
                # Skip _SeedrLive .strm items when checking "real local movie"
                item_path = str(item.get("Path") or "")
                settings = self.store.load_settings()
                if settings.live_subdir and f"/{settings.live_subdir}/" in item_path.replace("\\", "/"):
                    continue
                item_id = item.get("Id")
                if item_id:
                    return str(item_id)
        return None

    async def find_item_id(
        self,
        title: str,
        year: Optional[int] = None,
        include_live_strm: bool = True,
    ) -> Optional[str]:
        settings = self.store.load_settings()
        if not settings.jellyfin_api_key.strip() or not settings.jellyfin_url.strip():
            return None
        items = await self.lookup_jellyfin_movies(title)
        target = normalize_title_for_match(title)
        for item in items:
            name = str(item.get("Name") or "")
            item_norm = normalize_title_for_match(name)
            item_year = item.get("ProductionYear")
            item_path = str(item.get("Path") or "").replace("\\", "/")
            is_live = bool(settings.live_subdir and f"/{settings.live_subdir}/" in item_path)
            if not include_live_strm and is_live:
                continue
            if item_norm == target:
                if year and item_year and abs(int(year) - int(item_year)) > 1:
                    continue
                if item.get("Id"):
                    return str(item["Id"])
        return None

    async def trigger_library_scan(self) -> bool:
        settings = self.store.load_settings()
        if not settings.jellyfin_api_key.strip() or not settings.jellyfin_url.strip():
            return False
        base = settings.jellyfin_url.rstrip("/")
        try:
            resp = await self.http_client.post(
                f"{base}/Library/Refresh",
                headers=self._headers(),
                timeout=8.0,
            )
            return resp.is_success
        except Exception:
            return False
