from __future__ import annotations

import asyncio
import time
import uuid
from pathlib import Path
from typing import Optional

import httpx

from app.jellyfin_client import JellyfinClient
from app.models import (
    DownloadJob,
    JobStatus,
    build_movie_folder_name,
    sanitize_filename,
)
from app.seedr_client import SeedrApiError, SeedrClient
from app.storage import SecureStore

BACKOFF_DELAYS = [2.0, 4.0, 8.0, 16.0, 30.0]
EXPIRED_LINK_CODES = {401, 403, 404, 410}
CHUNK_SIZE = 256 * 1024


class DownloadManager:
    """Resumable HTTP Range downloader into MOVIES_DIR with auto-reconnect & CDN refresh."""

    def __init__(
        self,
        http_client: httpx.AsyncClient,
        store: SecureStore,
        seedr: SeedrClient,
        jellyfin: JellyfinClient,
        movies_dir: str,
        on_movie_completed=None,
    ) -> None:
        self.http_client = http_client
        self.store = store
        self.seedr = seedr
        self.jellyfin = jellyfin
        self.movies_dir = Path(movies_dir)
        self.on_movie_completed = on_movie_completed

        self.jobs: dict[str, DownloadJob] = store.load_jobs()
        self._tasks: dict[str, asyncio.Task] = {}
        self._pause_events: dict[str, asyncio.Event] = {}
        self._cancel_events: dict[str, asyncio.Event] = {}

        # Any jobs that were mid-flight before container restart become PAUSED so user can resume
        changed = False
        for job in self.jobs.values():
            if job.status in (JobStatus.QUEUED, JobStatus.CLOUD_TRANSFERRING, JobStatus.FETCHING_LINK, JobStatus.DOWNLOADING):
                job.status = JobStatus.PAUSED
                job.status_text = "Paused after server restart — click Resume"
                job.speed_bps = 0
                job.eta_seconds = None
                changed = True
        if changed:
            self._persist()

    def _persist(self) -> None:
        self.store.save_jobs(self.jobs)

    def list_jobs(self) -> list[DownloadJob]:
        return sorted(self.jobs.values(), key=lambda j: j.created_at, reverse=True)

    def get_job(self, job_id: str) -> Optional[DownloadJob]:
        return self.jobs.get(job_id)

    def start_download(
        self,
        title: str,
        magnet_url: str,
        year: Optional[int] = None,
        quality: Optional[str] = None,
        poster_url: Optional[str] = None,
        auto_delete_seedr: Optional[bool] = None,
    ) -> DownloadJob:
        settings = self.store.load_settings()
        now = time.time()
        job_id = uuid.uuid4().hex[:12]
        job = DownloadJob(
            id=job_id,
            title=title.strip(),
            year=year,
            quality=quality,
            magnet_url=magnet_url,
            poster_url=poster_url,
            status=JobStatus.QUEUED,
            status_text="Starting...",
            auto_delete_seedr=(
                settings.auto_delete_seedr_after_download
                if auto_delete_seedr is None
                else auto_delete_seedr
            ),
            created_at=now,
            updated_at=now,
        )
        self.jobs[job_id] = job
        self._persist()
        self._spawn_worker(job_id)
        return job

    def pause_job(self, job_id: str) -> Optional[DownloadJob]:
        job = self.jobs.get(job_id)
        if not job:
            return None
        ev = self._pause_events.get(job_id)
        if ev:
            ev.set()
        if job.status in (JobStatus.QUEUED, JobStatus.CLOUD_TRANSFERRING, JobStatus.FETCHING_LINK, JobStatus.DOWNLOADING):
            job.status = JobStatus.PAUSED
            job.status_text = "Paused"
            job.speed_bps = 0
            job.eta_seconds = None
            job.updated_at = time.time()
            self._persist()
        return job

    def resume_job(self, job_id: str) -> Optional[DownloadJob]:
        job = self.jobs.get(job_id)
        if not job:
            return None
        if job.status in (JobStatus.PAUSED, JobStatus.FAILED):
            job.error = None
            job.status = JobStatus.QUEUED
            job.status_text = "Resuming..."
            job.updated_at = time.time()
            self._persist()
            self._spawn_worker(job_id)
        return job

    def cancel_job(self, job_id: str) -> Optional[DownloadJob]:
        job = self.jobs.get(job_id)
        if not job:
            return None
        ev = self._cancel_events.get(job_id)
        if ev:
            ev.set()
        task = self._tasks.get(job_id)
        if task and not task.done():
            task.cancel()
        job.status = JobStatus.CANCELLED
        job.status_text = "Cancelled"
        job.speed_bps = 0
        job.eta_seconds = None
        job.updated_at = time.time()
        if job.dest_path:
            part = Path(job.dest_path + ".part")
            part.unlink(missing_ok=True)
        self._persist()
        return job

    def remove_job(self, job_id: str) -> bool:
        if job_id not in self.jobs:
            return False
        self.cancel_job(job_id)
        self.jobs.pop(job_id, None)
        self._persist()
        return True

    def _spawn_worker(self, job_id: str) -> None:
        old = self._tasks.get(job_id)
        if old and not old.done():
            return
        pause_ev = asyncio.Event()
        cancel_ev = asyncio.Event()
        self._pause_events[job_id] = pause_ev
        self._cancel_events[job_id] = cancel_ev
        self._tasks[job_id] = asyncio.create_task(self._run_job(job_id, pause_ev, cancel_ev))

    async def _run_job(
        self,
        job_id: str,
        pause_ev: asyncio.Event,
        cancel_ev: asyncio.Event,
    ) -> None:
        job = self.jobs.get(job_id)
        if not job:
            return

        try:
            # Phase 1: Ensure file is ready in Seedr cloud and we have a direct CDN link
            if not job.folder_file_id:
                job.status = JobStatus.CLOUD_TRANSFERRING
                job.updated_at = time.time()
                self._persist()

                async def _on_cloud(pct: float, status_text: str) -> None:
                    if pause_ev.is_set():
                        raise _PauseSignal()
                    job.cloud_progress = pct
                    job.status_text = status_text
                    job.updated_at = time.time()

                ready = await self.seedr.transfer_magnet_and_fetch_video(
                    job.magnet_url,
                    on_progress=_on_cloud,
                    cancel_event=cancel_ev,
                )
                job.folder_id = ready.folder_id
                job.folder_file_id = ready.folder_file_id
                job.file_name = sanitize_filename(ready.file_name)
                job.total_bytes = ready.file_size
                job.direct_url = ready.download_url
                folder_name = build_movie_folder_name(job.title, job.year)
                dest_dir = self.movies_dir / folder_name
                dest_dir.mkdir(parents=True, exist_ok=True)
                job.dest_path = str(dest_dir / job.file_name)
                self._persist()
            elif not job.direct_url:
                job.status = JobStatus.FETCHING_LINK
                job.status_text = "Refreshing Seedr link..."
                self._persist()
                fresh_url, _ = await self.seedr.fetch_file_url(job.folder_file_id)
                job.direct_url = fresh_url
                self._persist()

            # Phase 2: Resumable HTTP Range download with reconnect backoff + link refresh
            assert job.dest_path is not None
            dest_path = Path(job.dest_path)
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            part_path = Path(job.dest_path + ".part")

            job.status = JobStatus.DOWNLOADING
            job.status_text = "Downloading to Jellyfin library..."
            self._persist()

            retry_idx = 0
            while True:
                if cancel_ev.is_set():
                    raise asyncio.CancelledError()
                if pause_ev.is_set():
                    raise _PauseSignal()

                existing_bytes = part_path.stat().st_size if part_path.exists() else 0
                job.bytes_downloaded = existing_bytes
                headers = {"User-Agent": "JellyfinSeedrBridge/1.0"}
                if existing_bytes > 0:
                    headers["Range"] = f"bytes={existing_bytes}-"

                try:
                    async with self.http_client.stream(
                        "GET",
                        job.direct_url,
                        headers=headers,
                        follow_redirects=True,
                        timeout=httpx.Timeout(connect=20.0, read=60.0, write=30.0, pool=20.0),
                    ) as resp:
                        if resp.status_code in EXPIRED_LINK_CODES and job.folder_file_id:
                            job.status_text = "Seedr link expired — refreshing..."
                            fresh_url, _ = await self.seedr.fetch_file_url(job.folder_file_id)
                            job.direct_url = fresh_url
                            self._persist()
                            continue

                        if resp.status_code == 416 and job.total_bytes > 0 and existing_bytes >= job.total_bytes:
                            break

                        if resp.status_code not in (200, 206):
                            raise RuntimeError(f"Download server returned HTTP {resp.status_code}")

                        mode = "ab" if resp.status_code == 206 else "wb"
                        if resp.status_code == 200 and existing_bytes > 0:
                            existing_bytes = 0
                            job.bytes_downloaded = 0

                        content_len = resp.headers.get("content-length")
                        if content_len and content_len.isdigit():
                            expected_total = existing_bytes + int(content_len)
                            if expected_total > job.total_bytes:
                                job.total_bytes = expected_total

                        retry_idx = 0
                        downloaded = existing_bytes
                        last_sample_time = time.monotonic()
                        last_sample_bytes = downloaded
                        last_persist = last_sample_time
                        ema_speed = float(job.speed_bps or 0)

                        with open(part_path, mode) as fh:
                            async for chunk in resp.aiter_bytes(CHUNK_SIZE):
                                if cancel_ev.is_set():
                                    raise asyncio.CancelledError()
                                if pause_ev.is_set():
                                    raise _PauseSignal()
                                if not chunk:
                                    continue
                                fh.write(chunk)
                                downloaded += len(chunk)
                                job.bytes_downloaded = downloaded

                                now_mono = time.monotonic()
                                dt = now_mono - last_sample_time
                                if dt >= 0.5:
                                    inst_speed = (downloaded - last_sample_bytes) / dt
                                    ema_speed = inst_speed if ema_speed <= 0 else (0.3 * inst_speed + 0.7 * ema_speed)
                                    job.speed_bps = int(ema_speed)
                                    if job.total_bytes > 0:
                                        job.progress = min(99.9, (downloaded / job.total_bytes) * 100.0)
                                        remaining = max(0, job.total_bytes - downloaded)
                                        job.eta_seconds = int(remaining / ema_speed) if ema_speed > 100 else None
                                    job.status_text = "Downloading to Jellyfin library..."
                                    job.updated_at = time.time()
                                    last_sample_time = now_mono
                                    last_sample_bytes = downloaded

                                if now_mono - last_persist >= 3.0:
                                    self._persist()
                                    last_persist = now_mono

                    # Check if transfer finished completely
                    final_size = part_path.stat().st_size if part_path.exists() else 0
                    if job.total_bytes > 0 and final_size < job.total_bytes:
                        raise RuntimeError("Connection closed before full file was received")
                    break

                except (_PauseSignal, asyncio.CancelledError):
                    raise
                except SeedrApiError as exc:
                    if exc.is_auth_error:
                        raise
                    raise
                except Exception as net_exc:
                    if retry_idx >= len(BACKOFF_DELAYS):
                        raise RuntimeError(f"Download failed after retries: {net_exc}") from net_exc
                    delay = BACKOFF_DELAYS[retry_idx]
                    retry_idx += 1
                    job.status_text = f"Connection lost — reconnecting in {int(delay)}s..."
                    job.speed_bps = 0
                    job.updated_at = time.time()
                    self._persist()
                    # Wait with interruptibility for pause/cancel
                    for _ in range(int(delay * 2)):
                        if cancel_ev.is_set():
                            raise asyncio.CancelledError()
                        if pause_ev.is_set():
                            raise _PauseSignal()
                        await asyncio.sleep(0.5)

            # Atomic rename .part -> final video file
            part_path.replace(dest_path)
            job.progress = 100.0
            job.speed_bps = 0
            job.eta_seconds = 0
            job.bytes_downloaded = dest_path.stat().st_size
            job.total_bytes = job.bytes_downloaded
            job.status = JobStatus.COMPLETED
            job.status_text = "Saved to Jellyfin Movies — scanning library..."
            job.updated_at = time.time()
            self._persist()

            # Remove matching _SeedrLive .strm stub if present
            if self.on_movie_completed:
                try:
                    await self.on_movie_completed(job.title, job.year)
                except Exception:
                    pass

            # Optional Seedr cleanup to preserve the 2 GB free quota
            if job.auto_delete_seedr and job.folder_id and job.folder_id > 0:
                try:
                    await self.seedr.delete_folder(job.folder_id)
                except Exception:
                    pass

            # Trigger Jellyfin library refresh and briefly look up item ID
            scanned = await self.jellyfin.trigger_library_scan()
            if scanned:
                for _ in range(12):
                    await asyncio.sleep(2.0)
                    item_id = await self.jellyfin.find_item_id(
                        job.title,
                        job.year,
                        include_live_strm=False,
                    )
                    if item_id:
                        job.jellyfin_item_id = item_id
                        job.status_text = "Ready to watch in Jellyfin!"
                        job.updated_at = time.time()
                        self._persist()
                        break
            if not job.jellyfin_item_id:
                job.status_text = (
                    "Saved to Jellyfin Movies!"
                    if scanned
                    else "Saved to Movies folder! (Scan library in Jellyfin or add API key in Settings)"
                )
                job.updated_at = time.time()
                self._persist()

        except _PauseSignal:
            job.status = JobStatus.PAUSED
            job.status_text = "Paused"
            job.speed_bps = 0
            job.eta_seconds = None
            job.updated_at = time.time()
            self._persist()
        except asyncio.CancelledError:
            if job.status != JobStatus.CANCELLED:
                job.status = JobStatus.CANCELLED
                job.status_text = "Cancelled"
                job.speed_bps = 0
                job.eta_seconds = None
                job.updated_at = time.time()
                self._persist()
        except Exception as exc:
            job.status = JobStatus.FAILED
            job.error = str(exc)
            job.status_text = f"Failed: {exc}"
            job.speed_bps = 0
            job.eta_seconds = None
            job.updated_at = time.time()
            self._persist()
        finally:
            self._tasks.pop(job_id, None)
            self._pause_events.pop(job_id, None)
            self._cancel_events.pop(job_id, None)


class _PauseSignal(Exception):
    pass
