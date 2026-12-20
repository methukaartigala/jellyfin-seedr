from __future__ import annotations

from typing import Optional

import httpx

from app.models import (
    TWO_GB_BYTES,
    MovieResult,
    MovieSearchResponse,
    SearchSource,
    TorrentOption,
    build_magnet_link,
    extract_quality,
    extract_release_type,
    extract_year,
    format_bytes,
)

DEFAULT_YTS_MIRRORS = [
    "https://yts.mx",
    "https://yts.lt",
    "https://yts.am",
    "https://yts.ag",
    "https://yts.pw",
]
DEFAULT_FALLBACK_URL = "https://apibay.org"
USER_AGENT = "JellyfinSeedrBridge/1.0"


class YtsSearchClient:
    def __init__(self, http_client: httpx.AsyncClient, mirrors: Optional[list[str]] = None) -> None:
        self.http_client = http_client
        self.default_mirrors = mirrors or list(DEFAULT_YTS_MIRRORS)

    async def search(
        self,
        query: str,
        custom_mirror: Optional[str] = None,
        limit: int = 30,
    ) -> tuple[list[MovieResult], str]:
        mirrors: list[str] = []
        if custom_mirror and custom_mirror.strip():
            trimmed = custom_mirror.strip().rstrip("/")
            if not trimmed.startswith(("http://", "https://")):
                trimmed = f"https://{trimmed}"
            mirrors.append(trimmed)
        for m in self.default_mirrors:
            if m not in mirrors:
                mirrors.append(m)

        last_err: Optional[Exception] = None
        for mirror in mirrors:
            try:
                resp = await self.http_client.get(
                    f"{mirror}/api/v2/list_movies.json",
                    params={
                        "query_term": query.strip(),
                        "limit": limit,
                        "sort_by": "seeds",
                        "order_by": "desc",
                    },
                    headers={"User-Agent": USER_AGENT},
                    follow_redirects=True,
                    timeout=10.0,
                )
                resp.raise_for_status()
                payload = resp.json()
                if payload.get("status") != "ok":
                    raise ValueError(payload.get("status_message") or f"YTS status={payload.get('status')}")
                raw_movies = (payload.get("data") or {}).get("movies") or []
                movies = [m for m in (self._map_movie(dto) for dto in raw_movies) if m is not None]
                return movies, mirror
            except Exception as exc:
                last_err = exc

        raise RuntimeError(f"All YTS mirrors failed: {last_err or 'Unknown error'}")

    def _map_movie(self, dto: dict) -> Optional[MovieResult]:
        title = (dto.get("title") or "").strip()
        if not title:
            return None
        year = dto.get("year")
        torrents: list[TorrentOption] = []
        for t in dto.get("torrents") or []:
            info_hash = (t.get("hash") or "").strip().upper()
            if not info_hash:
                continue
            size_bytes = int(t.get("size_bytes") or 0)
            quality = (t.get("quality") or "").strip() or "HD"
            rel_type = (t.get("type") or "").strip() or "Release"
            label_title = f"{title} ({year}) {quality}" if year else f"{title} {quality}"
            torrents.append(
                TorrentOption(
                    hash=info_hash,
                    quality=quality,
                    type=rel_type,
                    size_bytes=size_bytes,
                    size_label=t.get("size") or format_bytes(size_bytes),
                    seeds=int(t.get("seeds") or 0),
                    peers=int(t.get("peers") or 0),
                    magnet_url=build_magnet_link(info_hash, label_title),
                    is_under_2gb=(0 < size_bytes <= TWO_GB_BYTES),
                )
            )
        if not torrents:
            return None
        # Prefer under 2 GB first if similar, then highest seeds
        torrents.sort(key=lambda x: (x.is_under_2gb, x.seeds), reverse=True)
        return MovieResult(
            id=f"yts_{dto.get('id', title)}",
            title=title,
            year=year,
            rating=dto.get("rating"),
            runtime_minutes=dto.get("runtime"),
            genres=list(dto.get("genres") or []),
            poster_url=dto.get("medium_cover_image") or dto.get("large_cover_image"),
            summary=dto.get("description_full") or dto.get("summary"),
            source=SearchSource.YTS,
            torrents=torrents,
        )


class FallbackSearchClient:
    def __init__(self, http_client: httpx.AsyncClient, base_url: str = DEFAULT_FALLBACK_URL) -> None:
        self.http_client = http_client
        self.base_url = base_url.rstrip("/")

    async def search(self, query: str, base_url_override: Optional[str] = None) -> list[MovieResult]:
        base = (base_url_override or self.base_url).rstrip("/")
        resp = await self.http_client.get(
            f"{base}/q.php",
            params={"q": query.strip(), "cat": "200"},
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
            timeout=12.0,
        )
        resp.raise_for_status()
        items = resp.json()
        if not isinstance(items, list):
            return []

        results: list[MovieResult] = []
        for dto in items:
            if not isinstance(dto, dict):
                continue
            item_id = str(dto.get("id") or "")
            name = (dto.get("name") or "").strip()
            info_hash = (dto.get("info_hash") or "").strip().upper()
            if item_id == "0" or not name or not info_hash:
                continue
            try:
                size_bytes = int(dto.get("size") or 0)
            except ValueError:
                size_bytes = 0
            try:
                seeds = int(dto.get("seeders") or 0)
            except ValueError:
                seeds = 0
            try:
                peers = int(dto.get("leechers") or 0)
            except ValueError:
                peers = 0

            results.append(
                MovieResult(
                    id=f"fb_{item_id}",
                    title=name,
                    year=extract_year(name),
                    source=SearchSource.FALLBACK,
                    torrents=[
                        TorrentOption(
                            hash=info_hash,
                            quality=extract_quality(name),
                            type=extract_release_type(name),
                            size_bytes=size_bytes,
                            size_label=format_bytes(size_bytes),
                            seeds=seeds,
                            peers=peers,
                            magnet_url=build_magnet_link(info_hash, name),
                            is_under_2gb=(0 < size_bytes <= TWO_GB_BYTES),
                        )
                    ],
                )
            )
            if len(results) >= 25:
                break
        return results


async def search_movies(
    http_client: httpx.AsyncClient,
    query: str,
    custom_yts_mirror: str = "",
    fallback_base_url: str = DEFAULT_FALLBACK_URL,
) -> MovieSearchResponse:
    cleaned = query.strip()
    if not cleaned:
        return MovieSearchResponse(query=cleaned, movies=[])

    yts = YtsSearchClient(http_client)
    fallback = FallbackSearchClient(http_client, base_url=fallback_base_url)

    fallback_reason: Optional[str] = None
    try:
        movies, used_mirror = await yts.search(cleaned, custom_mirror=custom_yts_mirror)
        if movies:
            return MovieSearchResponse(
                query=cleaned,
                movies=movies,
                used_source=SearchSource.YTS,
                used_mirror=used_mirror,
            )
        fallback_reason = "YTS returned no results"
    except Exception as exc:
        fallback_reason = str(exc)

    try:
        fb_movies = await fallback.search(cleaned, base_url_override=fallback_base_url)
        return MovieSearchResponse(
            query=cleaned,
            movies=fb_movies,
            used_source=SearchSource.FALLBACK,
            used_mirror=fallback_base_url,
            fallback_reason=fallback_reason,
        )
    except Exception as fb_exc:
        return MovieSearchResponse(
            query=cleaned,
            movies=[],
            used_source=None,
            fallback_reason=f"{fallback_reason}; fallback failed: {fb_exc}",
        )
