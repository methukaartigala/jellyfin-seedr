from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from app.downloader import DownloadManager
from app.jellyfin_client import JellyfinClient
from app.live_streams import LiveStreamManager
from app.models import AppSettings, MovieSearchResponse
from app.search import search_movies
from app.seedr_client import SeedrApiError, SeedrClient
from app.storage import SecureStore

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"
DATA_DIR = os.getenv("DATA_DIR", str(BASE_DIR / "data"))
MOVIES_DIR = os.getenv("MOVIES_DIR", str(BASE_DIR / "movies"))


class LoginRequest(BaseModel):
    email: str
    password: str
    remember: bool = True


class ActionRequest(BaseModel):
    title: str
    magnet_url: str
    year: Optional[int] = None
    quality: Optional[str] = None
    poster_url: Optional[str] = None
    auto_delete_seedr: Optional[bool] = None


class SettingsUpdateRequest(BaseModel):
    under_2gb_default: Optional[bool] = None
    auto_delete_seedr_after_download: Optional[bool] = None
    custom_yts_mirror: Optional[str] = None
    fallback_base_url: Optional[str] = None
    jellyfin_url: Optional[str] = None
    jellyfin_api_key: Optional[str] = None
    clear_jellyfin_api_key: bool = False
    stream_base_url: Optional[str] = None
    live_subdir: Optional[str] = None


class AppState:
    http_client: httpx.AsyncClient
    store: SecureStore
    seedr: SeedrClient
    jellyfin: JellyfinClient
    live: LiveStreamManager
    downloader: DownloadManager


state = AppState()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    state.http_client = httpx.AsyncClient(
        timeout=httpx.Timeout(connect=20.0, read=None, write=30.0, pool=20.0),
        limits=httpx.Limits(max_connections=40, max_keepalive_connections=20),
    )
    state.store = SecureStore(DATA_DIR)
    state.seedr = SeedrClient(state.http_client, state.store)
    state.jellyfin = JellyfinClient(state.http_client, state.store, MOVIES_DIR)
    state.live = LiveStreamManager(
        state.http_client, state.store, state.seedr, state.jellyfin, MOVIES_DIR
    )
    state.downloader = DownloadManager(
        state.http_client,
        state.store,
        state.seedr,
        state.jellyfin,
        MOVIES_DIR,
        on_movie_completed=state.live.remove_matching_strm,
    )
    # Best-effort silent restore of saved Seedr session
    await state.seedr.try_restore_session()
    try:
        yield
    finally:
        await state.http_client.aclose()


app = FastAPI(title="Jellyfin Seedr Bridge", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Range", "Content-Length", "Accept-Ranges"],
)


@app.middleware("http")
async def private_network_headers(request: Request, call_next):
    if request.method == "OPTIONS" and request.headers.get("access-control-request-private-network"):
        response = await call_next(request)
        response.headers["Access-Control-Allow-Private-Network"] = "true"
        return response
    response = await call_next(request)
    response.headers["Access-Control-Allow-Private-Network"] = "true"
    return response


@app.exception_handler(SeedrApiError)
async def seedr_error_handler(_request: Request, exc: SeedrApiError):
    status = 401 if exc.is_auth_error else 400
    return JSONResponse(status_code=status, content={"detail": str(exc), "auth_error": exc.is_auth_error})


# ---- Health & static UI ----
@app.get("/api/health")
async def health():
    settings = state.store.load_settings()
    return {
        "status": "ok",
        "seedr_connected": state.seedr.has_active_session(),
        "seedr_email": state.seedr.get_current_email(),
        "jellyfin_api_configured": bool(settings.jellyfin_api_key.strip()),
        "movies_dir": MOVIES_DIR,
    }


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html", media_type="text/html")


@app.get("/jellyfin-seedr.js")
async def injected_script():
    return FileResponse(
        STATIC_DIR / "jellyfin-seedr.js",
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


# ---- Search (YTS + Fallback + local library dedup) ----
@app.get("/api/search", response_model=MovieSearchResponse)
async def api_search(q: str = Query(..., min_length=1)):
    settings = state.store.load_settings()
    result = await search_movies(
        state.http_client,
        q,
        custom_yts_mirror=settings.custom_yts_mirror,
        fallback_base_url=settings.fallback_base_url,
    )

    fs_entries = state.jellyfin.scan_local_movies_fs()
    jf_items = await state.jellyfin.lookup_jellyfin_movies(q)
    local_count = 0

    for movie in result.movies:
        jf_id = state.jellyfin.match_in_jellyfin_items(movie.title, movie.year, jf_items)
        in_fs = state.jellyfin.match_in_fs(movie.title, movie.year, fs_entries)
        if jf_id or in_fs:
            movie.in_library = True
            movie.jellyfin_item_id = jf_id
            local_count += 1
        movie.live_stream_id = state.live.find_ready_stream(movie.title, movie.year)

    # Show movies NOT in library first so user immediately sees what they can stream/download
    result.movies.sort(key=lambda m: m.in_library)
    result.local_count = local_count
    return result


# ---- Seedr account & cloud browser ----
@app.get("/api/seedr/status")
async def seedr_status():
    if not state.seedr.has_active_session():
        return {"connected": False, "email": None, "listing": None}
    try:
        listing = await state.seedr.get_folder(0)
        return {
            "connected": True,
            "email": state.seedr.get_current_email(),
            "listing": listing.model_dump(),
        }
    except SeedrApiError as exc:
        return {
            "connected": False,
            "email": state.seedr.get_current_email(),
            "error": str(exc),
            "listing": None,
        }


@app.post("/api/seedr/login")
async def seedr_login(req: LoginRequest):
    listing = await state.seedr.login(req.email, req.password, remember=req.remember)
    return {
        "connected": True,
        "email": state.seedr.get_current_email(),
        "listing": listing.model_dump(),
    }


@app.post("/api/seedr/logout")
async def seedr_logout(forget: bool = True):
    await state.seedr.logout(forget_credentials=forget)
    return {"connected": False}


@app.get("/api/seedr/folder/{folder_id}")
async def seedr_folder(folder_id: int):
    return await state.seedr.get_folder(folder_id)


@app.delete("/api/seedr/folder/{folder_id}")
async def seedr_delete_folder(folder_id: int):
    await state.seedr.delete_folder(folder_id)
    return {"ok": True}


@app.delete("/api/seedr/torrent/{torrent_id}")
async def seedr_delete_torrent(torrent_id: int):
    await state.seedr.delete_torrent(torrent_id)
    return {"ok": True}


# ---- Download & Watch ----
@app.get("/api/downloads")
async def list_downloads():
    return [j.model_dump() for j in state.downloader.list_jobs()]


@app.get("/api/downloads/{job_id}")
async def get_download(job_id: str):
    job = state.downloader.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Download job not found")
    return job.model_dump()


@app.post("/api/downloads")
async def start_download(req: ActionRequest):
    if not state.seedr.has_active_session():
        raise HTTPException(status_code=401, detail="Please sign in to Seedr first.")
    job = state.downloader.start_download(
        title=req.title,
        magnet_url=req.magnet_url,
        year=req.year,
        quality=req.quality,
        poster_url=req.poster_url,
        auto_delete_seedr=req.auto_delete_seedr,
    )
    return job.model_dump()


@app.post("/api/downloads/{job_id}/pause")
async def pause_download(job_id: str):
    job = state.downloader.pause_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Download job not found")
    return job.model_dump()


@app.post("/api/downloads/{job_id}/resume")
async def resume_download(job_id: str):
    job = state.downloader.resume_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Download job not found")
    return job.model_dump()


@app.post("/api/downloads/{job_id}/cancel")
async def cancel_download(job_id: str):
    job = state.downloader.cancel_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Download job not found")
    return job.model_dump()


@app.delete("/api/downloads/{job_id}")
async def delete_download(job_id: str):
    ok = state.downloader.remove_job(job_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Download job not found")
    return {"ok": True}


# ---- Live Watch (.strm + Range proxy with auto-refresh) ----
@app.get("/api/live")
async def list_live():
    return [s.model_dump() for s in state.live.list_streams()]


@app.get("/api/live/{stream_id}")
async def get_live(stream_id: str):
    entry = state.live.get_stream(stream_id)
    if not entry:
        raise HTTPException(status_code=404, detail="Live stream not found")
    return entry.model_dump()


@app.post("/api/live")
async def start_live(req: ActionRequest):
    if not state.seedr.has_active_session():
        raise HTTPException(status_code=401, detail="Please sign in to Seedr first.")
    entry = state.live.start_live_watch(
        title=req.title,
        magnet_url=req.magnet_url,
        year=req.year,
        quality=req.quality,
        poster_url=req.poster_url,
    )
    return entry.model_dump()


@app.delete("/api/live/{stream_id}")
async def delete_live(stream_id: str, delete_seedr: bool = False):
    ok = await state.live.remove_stream(stream_id, delete_seedr=delete_seedr)
    if not ok:
        raise HTTPException(status_code=404, detail="Live stream not found")
    return {"ok": True}


@app.api_route("/api/stream/{stream_id}", methods=["GET", "HEAD"])
async def stream_video(stream_id: str, request: Request):
    return await state.live.proxy_stream(stream_id, request)


# ---- Settings ----
def _public_settings(s: AppSettings) -> dict:
    data = s.model_dump()
    has_key = bool(data.pop("jellyfin_api_key", "").strip())
    data["jellyfin_api_key_set"] = has_key
    return data


@app.get("/api/settings")
async def get_settings():
    return _public_settings(state.store.load_settings())


@app.put("/api/settings")
async def update_settings(req: SettingsUpdateRequest):
    current = state.store.load_settings()
    if req.under_2gb_default is not None:
        current.under_2gb_default = req.under_2gb_default
    if req.auto_delete_seedr_after_download is not None:
        current.auto_delete_seedr_after_download = req.auto_delete_seedr_after_download
    if req.custom_yts_mirror is not None:
        current.custom_yts_mirror = req.custom_yts_mirror.strip()
    if req.fallback_base_url is not None and req.fallback_base_url.strip():
        current.fallback_base_url = req.fallback_base_url.strip()
    if req.jellyfin_url is not None and req.jellyfin_url.strip():
        current.jellyfin_url = req.jellyfin_url.strip()
    if req.clear_jellyfin_api_key:
        current.jellyfin_api_key = ""
    elif req.jellyfin_api_key is not None and req.jellyfin_api_key.strip():
        current.jellyfin_api_key = req.jellyfin_api_key.strip()
    if req.stream_base_url is not None and req.stream_base_url.strip():
        current.stream_base_url = req.stream_base_url.strip()
    if req.live_subdir is not None and req.live_subdir.strip():
        current.live_subdir = req.live_subdir.strip().strip("/")
    state.store.save_settings(current)
    return _public_settings(current)


@app.post("/api/jellyfin/scan")
async def trigger_scan():
    ok = await state.jellyfin.trigger_library_scan()
    return {"triggered": ok}
