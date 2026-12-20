from __future__ import annotations

import re
import urllib.parse
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field

TWO_GB_BYTES = 2 * 1024 * 1024 * 1024
VIDEO_EXTENSIONS = {"mp4", "mkv", "avi", "mov", "webm", "m4v", "ts"}

DEFAULT_TRACKERS = [
    "udp://open.demonii.com:1337/announce",
    "udp://tracker.openbittorrent.com:80",
    "udp://tracker.coppersurfer.tk:6969",
    "udp://glotorrents.pw:6969/announce",
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://torrent.gresille.org:80/announce",
    "udp://p4p.arenabg.com:1337",
    "udp://tracker.leechers-paradise.org:6969",
]


class SearchSource(str, Enum):
    YTS = "YTS"
    FALLBACK = "Fallback"


class TorrentOption(BaseModel):
    hash: str
    quality: str
    type: str
    size_bytes: int = 0
    size_label: str = "0 B"
    seeds: int = 0
    peers: int = 0
    magnet_url: str
    is_under_2gb: bool = False


class MovieResult(BaseModel):
    id: str
    title: str
    year: Optional[int] = None
    rating: Optional[float] = None
    runtime_minutes: Optional[int] = None
    genres: list[str] = Field(default_factory=list)
    poster_url: Optional[str] = None
    summary: Optional[str] = None
    source: SearchSource
    torrents: list[TorrentOption] = Field(default_factory=list)
    in_library: bool = False
    jellyfin_item_id: Optional[str] = None
    live_stream_id: Optional[str] = None


class MovieSearchResponse(BaseModel):
    query: str
    movies: list[MovieResult]
    used_source: Optional[SearchSource] = None
    used_mirror: Optional[str] = None
    fallback_reason: Optional[str] = None
    local_count: int = 0


class SeedrTokens(BaseModel):
    access_token: str
    refresh_token: Optional[str] = None
    expires_at_ms: int

    def is_expired(self, now_ms: int) -> bool:
        return now_ms >= (self.expires_at_ms - 60_000)


class SeedrFolderItem(BaseModel):
    id: int
    name: str
    size: int = 0
    last_update: Optional[str] = None


class SeedrFileItem(BaseModel):
    folder_file_id: int
    name: str
    size: int = 0
    play_video: bool = False


class SeedrTorrentItem(BaseModel):
    id: int
    name: str
    size: int = 0
    progress: float = 0.0
    download_rate: int = 0
    warnings: Optional[str] = None


class SeedrFolderListing(BaseModel):
    folder_id: int = 0
    name: str = "Root"
    space_used: int = 0
    space_max: int = 0
    folders: list[SeedrFolderItem] = Field(default_factory=list)
    files: list[SeedrFileItem] = Field(default_factory=list)
    torrents: list[SeedrTorrentItem] = Field(default_factory=list)


class SeedrReadyFile(BaseModel):
    folder_id: int
    folder_file_id: int
    file_name: str
    file_size: int
    download_url: str


class JobStatus(str, Enum):
    QUEUED = "queued"
    CLOUD_TRANSFERRING = "cloud_transferring"
    FETCHING_LINK = "fetching_link"
    DOWNLOADING = "downloading"
    PAUSED = "paused"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"


class DownloadJob(BaseModel):
    id: str
    title: str
    year: Optional[int] = None
    quality: Optional[str] = None
    magnet_url: str
    poster_url: Optional[str] = None
    status: JobStatus = JobStatus.QUEUED
    status_text: str = "Queued..."
    progress: float = 0.0
    cloud_progress: float = 0.0
    bytes_downloaded: int = 0
    total_bytes: int = 0
    speed_bps: int = 0
    eta_seconds: Optional[int] = None
    folder_id: Optional[int] = None
    folder_file_id: Optional[int] = None
    file_name: Optional[str] = None
    dest_path: Optional[str] = None
    direct_url: Optional[str] = None
    error: Optional[str] = None
    jellyfin_item_id: Optional[str] = None
    auto_delete_seedr: bool = True
    created_at: float = 0.0
    updated_at: float = 0.0


class LiveStreamStatus(str, Enum):
    CLOUD_TRANSFERRING = "cloud_transferring"
    READY = "ready"
    FAILED = "failed"
    REMOVED = "removed"


class LiveStreamEntry(BaseModel):
    id: str
    title: str
    year: Optional[int] = None
    quality: Optional[str] = None
    magnet_url: str
    poster_url: Optional[str] = None
    status: LiveStreamStatus = LiveStreamStatus.CLOUD_TRANSFERRING
    status_text: str = "Sending torrent to Seedr cloud..."
    cloud_progress: float = 0.0
    folder_id: Optional[int] = None
    folder_file_id: Optional[int] = None
    file_name: Optional[str] = None
    file_size: int = 0
    download_url: Optional[str] = None
    strm_path: Optional[str] = None
    jellyfin_item_id: Optional[str] = None
    error: Optional[str] = None
    created_at: float = 0.0
    updated_at: float = 0.0


class AppSettings(BaseModel):
    under_2gb_default: bool = True
    auto_delete_seedr_after_download: bool = True
    custom_yts_mirror: str = ""
    fallback_base_url: str = "https://apibay.org"
    jellyfin_url: str = "http://jellyfin:8096"
    jellyfin_api_key: str = ""
    stream_base_url: str = "http://jellyfin-seedr:8787"
    live_subdir: str = "_SeedrLive"


def build_magnet_link(info_hash: str, title: str) -> str:
    clean_hash = info_hash.strip()
    encoded_title = urllib.parse.quote_plus(title)
    trackers = "".join(
        f"&tr={urllib.parse.quote_plus(tracker)}" for tracker in DEFAULT_TRACKERS
    )
    return f"magnet:?xt=urn:btih:{clean_hash}&dn={encoded_title}{trackers}"


def format_bytes(size: int) -> str:
    if size <= 0:
        return "0 B"
    kb = 1024.0
    mb = kb * 1024.0
    gb = mb * 1024.0
    if size >= gb:
        return f"{size / gb:.2f} GB"
    if size >= mb:
        return f"{size / mb:.1f} MB"
    if size >= kb:
        return f"{size / kb:.0f} KB"
    return f"{size} B"


def sanitize_filename(raw_name: str, fallback: str = "movie.mp4") -> str:
    cleaned = re.sub(r'[\\/:*?"<>|]+', "_", raw_name).strip().strip(".")
    return cleaned or fallback


def build_movie_folder_name(title: str, year: Optional[int] = None) -> str:
    base = sanitize_filename(title, fallback="Movie")
    if year:
        return sanitize_filename(f"{base} ({year})", fallback=base)
    return base


def normalize_title_for_match(raw: str) -> str:
    """Strip release tags, bracketed info, year, punctuation for fuzzy local matching."""
    text = raw.lower()
    # Remove file extension if present
    text = re.sub(r"\.(mp4|mkv|avi|mov|webm|m4v|ts|strm)$", "", text)
    # Remove bracketed/parenthesized tags
    text = re.sub(r"\[[^\]]*\]", " ", text)
    text = re.sub(r"\([^)]*\)", " ", text)
    # Cut off at common release tags
    text = re.sub(
        r"\b(2160p|4k|1080p|720p|480p|bluray|bdrip|brrip|web-?dl|webrip|hdrip|dvdrip|x264|x265|hevc|yts|yify|rarbg|aac|dts|hdr|remux|proper|repack|remastered|extended|unrated|internal|imax|dual|multi)\b.*$",
        " ",
        text,
    )
    # Strip standalone 4-digit year
    text = re.sub(r"\b(19\d{2}|20\d{2})\b", " ", text)
    # Replace non-alphanumeric with single space
    text = re.sub(r"[^a-z0-9]+", " ", text).strip()
    return text


def extract_year(name: str) -> Optional[int]:
    match = re.search(r"\b(19\d{2}|20\d{2})\b", name)
    if match:
        try:
            return int(match.group(1))
        except ValueError:
            return None
    return None


def extract_quality(name: str) -> str:
    lower = name.lower()
    if "2160p" in lower or "4k" in lower:
        return "2160p"
    if "1080p" in lower:
        return "1080p"
    if "720p" in lower:
        return "720p"
    if "480p" in lower:
        return "480p"
    return "SD"


def extract_release_type(name: str) -> str:
    lower = name.lower()
    if any(k in lower for k in ("bluray", "bdrip", "brrip")):
        return "BluRay"
    if "web-dl" in lower or "webdl" in lower:
        return "WEB-DL"
    if "webrip" in lower:
        return "WEBRip"
    if "hdrip" in lower:
        return "HDRip"
    return "Release"
