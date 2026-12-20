from __future__ import annotations

import asyncio
import shutil
import time
import uuid
from pathlib import Path
from typing import AsyncIterator, Optional

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import Response, StreamingResponse

from app.jellyfin_client import JellyfinClient
from app.models import (
    LiveStreamEntry,
    LiveStreamStatus,
    build_movie_folder_name,
    normalize_title_for_match,
)
from app.seedr_client import SeedrClient
from app.storage import SecureStore

EXPIRED_LINK_CODES = {401, 403, 404, 410}


class LiveStreamManager:
    """
    Handles 'Live Watch':
    1. Sends magnet to Seedr cloud and polls until ready.
    2. Writes a .strm file under MOVIES_DIR/_SeedrLive/<Title (Year)>/<Title (Year)>.strm
       pointing to this bridge's /api/stream/{id} proxy.
    3. Proxies HTTP Range requests to Seedr CDN with automatic fresh link refresh on expiry.
    """

    def __init__(
        self,
        http_client: httpx.AsyncClient,
        store: SecureStore,
        seedr: SeedrClient,
        jellyfin: JellyfinClient,
        movies_dir: str,
    ) -> None:
        self.http_client = http_client
        self.store = store
        self.seedr = seedr
        self.jellyfin = jellyfin
        self.movies_dir = Path(movies_dir)
        self.streams: dict[str, LiveStreamEntry] = store.load_streams()
        self._tasks: dict[str, asyncio.Task] = {}
        self._cancel_events: dict[str, asyncio.Event] = {}

    def _persist(self) -> None:
        self.store.save_streams(self.streams)

    def list_streams(self) -> list[LiveStreamEntry]:
        return sorted(self.streams.values(), key=lambda s: s.created_at, reverse=True)

    def get_stream(self, stream_id: str) -> Optional[LiveStreamEntry]:
        return self.streams.get(stream_id)

    def find_ready_stream(self, title: str, year: Optional[int]) -> Optional[str]:
        target = normalize_title_for_match(title)
        if not target:
            return None
        for entry in self.streams.values():
            if entry.status != LiveStreamStatus.READY:
                continue
            if normalize_title_for_match(entry.title) == target:
                if year and entry.year and abs(year - entry.year) > 1:
                    continue
                return entry.id
        return None

    def start_live_watch(
        self,
        title: str,
        magnet_url: str,
        year: Optional[int] = None,
        quality: Optional[str] = None,
        poster_url: Optional[str] = None,
    ) -> LiveStreamEntry:
        # Reuse existing ready stream for same magnet if still active
        for existing in self.streams.values():
            if existing.magnet_url == magnet_url and existing.status in (
                LiveStreamStatus.CLOUD_TRANSFERRING,
                LiveStreamStatus.READY,
            ):
                return existing

        now = time.time()
        stream_id = uuid.uuid4().hex[:12]
        entry = LiveStreamEntry(
            id=stream_id,
            title=title.strip(),
            year=year,
            quality=quality,
            magnet_url=magnet_url,
            poster_url=poster_url,
            status=LiveStreamStatus.CLOUD_TRANSFERRING,
            status_text="Sending torrent to Seedr cloud...",
            created_at=now,
            updated_at=now,
        )
        self.streams[stream_id] = entry
        self._persist()

        cancel_ev = asyncio.Event()
        self._cancel_events[stream_id] = cancel_ev
        self._tasks[stream_id] = asyncio.create_task(self._prepare_stream(stream_id, cancel_ev))
        return entry

    async def _prepare_stream(self, stream_id: str, cancel_ev: asyncio.Event) -> None:
        entry = self.streams.get(stream_id)
        if not entry:
            return
        try:
            async def _on_progress(pct: float, status_text: str) -> None:
                entry.cloud_progress = pct
                entry.status_text = status_text
                entry.updated_at = time.time()

            ready = await self.seedr.transfer_magnet_and_fetch_video(
                entry.magnet_url,
                on_progress=_on_progress,
                cancel_event=cancel_ev,
            )
            entry.folder_id = ready.folder_id
            entry.folder_file_id = ready.folder_file_id
            entry.file_name = ready.file_name
            entry.file_size = ready.file_size
            entry.download_url = ready.download_url

            # Write .strm file so Jellyfin can play/transcode it natively
            settings = self.store.load_settings()
            folder_name = build_movie_folder_name(entry.title, entry.year)
            strm_dir = self.movies_dir / settings.live_subdir / folder_name
            strm_dir.mkdir(parents=True, exist_ok=True)
            strm_path = strm_dir / f"{folder_name}.strm"
            stream_base = settings.stream_base_url.rstrip("/")
            strm_path.write_text(f"{stream_base}/api/stream/{stream_id}\n", encoding="utf-8")
            entry.strm_path = str(strm_path)
            entry.cloud_progress = 100.0
            entry.status = LiveStreamStatus.READY
            entry.status_text = "Ready to Live Watch!"
            entry.updated_at = time.time()
            self._persist()

            # Trigger Jellyfin scan and attempt to resolve item ID for native player redirect
            scanned = await self.jellyfin.trigger_library_scan()
            if scanned:
                for _ in range(10):
                    await asyncio.sleep(2.0)
                    item_id = await self.jellyfin.find_item_id(
                        entry.title,
                        entry.year,
                        include_live_strm=True,
                    )
                    if item_id:
                        entry.jellyfin_item_id = item_id
                        entry.updated_at = time.time()
                        self._persist()
                        break

        except asyncio.CancelledError:
            entry.status = LiveStreamStatus.REMOVED
            entry.status_text = "Cancelled"
            entry.updated_at = time.time()
            self._persist()
        except Exception as exc:
            entry.status = LiveStreamStatus.FAILED
            entry.error = str(exc)
            entry.status_text = f"Live Watch failed: {exc}"
            entry.updated_at = time.time()
            self._persist()
        finally:
            self._tasks.pop(stream_id, None)
            self._cancel_events.pop(stream_id, None)

    async def remove_matching_strm(self, title: str, year: Optional[int]) -> None:
        target = normalize_title_for_match(title)
        to_remove = [
            sid
            for sid, entry in self.streams.items()
            if normalize_title_for_match(entry.title) == target
            and (not year or not entry.year or abs(year - entry.year) <= 1)
        ]
        for sid in to_remove:
            await self.remove_stream(sid, delete_seedr=False)

    async def remove_stream(self, stream_id: str, delete_seedr: bool = False) -> bool:
        entry = self.streams.get(stream_id)
        if not entry:
            return False
        ev = self._cancel_events.get(stream_id)
        if ev:
            ev.set()
        task = self._tasks.get(stream_id)
        if task and not task.done():
            task.cancel()

        if entry.strm_path:
            p = Path(entry.strm_path)
            p.unlink(missing_ok=True)
            if p.parent.exists():
                try:
                    shutil.rmtree(p.parent, ignore_errors=True)
                except OSError:
                    pass

        if delete_seedr and entry.folder_id and entry.folder_id > 0:
            try:
                await self.seedr.delete_folder(entry.folder_id)
            except Exception:
                pass

        self.streams.pop(stream_id, None)
        self._persist()
        await self.jellyfin.trigger_library_scan()
        return True

    async def _refresh_url(self, entry: LiveStreamEntry) -> str:
        if not entry.folder_file_id:
            raise HTTPException(status_code=404, detail="Stream file ID missing")
        fresh_url, _ = await self.seedr.fetch_file_url(entry.folder_file_id)
        entry.download_url = fresh_url
        entry.updated_at = time.time()
        self._persist()
        return fresh_url

    async def proxy_stream(self, stream_id: str, request: Request) -> Response:
        entry = self.streams.get(stream_id)
        if not entry or entry.status != LiveStreamStatus.READY:
            raise HTTPException(status_code=404, detail="Live stream not found or not ready")

        target_url = entry.download_url
        if not target_url:
            target_url = await self._refresh_url(entry)

        forward_headers = {"User-Agent": "JellyfinSeedrBridge/1.0"}
        range_header = request.headers.get("range")
        if range_header:
            forward_headers["Range"] = range_header

        method = request.method.upper()
        if method == "HEAD":
            resp = await self.http_client.head(target_url, headers=forward_headers, follow_redirects=True, timeout=20.0)
            if resp.status_code in EXPIRED_LINK_CODES:
                target_url = await self._refresh_url(entry)
                resp = await self.http_client.head(target_url, headers=forward_headers, follow_redirects=True, timeout=20.0)
            out_headers = self._filter_response_headers(resp.headers)
            return Response(status_code=resp.status_code, headers=out_headers)

        # Open streaming request (with one transparent link refresh if CDN link expired)
        client_req = self.http_client.build_request("GET", target_url, headers=forward_headers)
        upstream = await self.http_client.send(client_req, stream=True, follow_redirects=True)
        if upstream.status_code in EXPIRED_LINK_CODES:
            await upstream.aclose()
            target_url = await self._refresh_url(entry)
            client_req = self.http_client.build_request("GET", target_url, headers=forward_headers)
            upstream = await self.http_client.send(client_req, stream=True, follow_redirects=True)

        if upstream.status_code not in (200, 206):
            status = upstream.status_code
            await upstream.aclose()
            raise HTTPException(status_code=status, detail=f"Seedr CDN returned HTTP {status}")

        out_headers = self._filter_response_headers(upstream.headers)

        async def _iter_bytes() -> AsyncIterator[bytes]:
            try:
                async for chunk in upstream.aiter_bytes(256 * 1024):
                    yield chunk
            finally:
                await upstream.aclose()

        return StreamingResponse(
            _iter_bytes(),
            status_code=upstream.status_code,
            headers=out_headers,
            media_type=upstream.headers.get("content-type", "video/mp4"),
        )

    @staticmethod
    def _filter_response_headers(headers: httpx.Headers) -> dict[str, str]:
        keep = {
            "content-type",
            "content-length",
            "content-range",
            "accept-ranges",
            "etag",
            "last-modified",
        }
        filtered = {k: v for k, v in headers.items() if k.lower() in keep}
        filtered.setdefault("Accept-Ranges", "bytes")
        return filtered
