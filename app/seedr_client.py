from __future__ import annotations

import asyncio
import json
import time
from typing import Awaitable, Callable, Optional

import httpx

from app.models import (
    VIDEO_EXTENSIONS,
    SeedrFileItem,
    SeedrFolderItem,
    SeedrFolderListing,
    SeedrReadyFile,
    SeedrTokens,
    SeedrTorrentItem,
)
from app.storage import SecureStore

DEFAULT_SEEDR_BASE_URL = "https://www.seedr.cc"
CLIENT_ID = "seedr_chrome"
USER_AGENT = "JellyfinSeedrBridge/1.0"


class SeedrApiError(RuntimeError):
    def __init__(self, message: str, is_auth_error: bool = False) -> None:
        super().__init__(message)
        self.is_auth_error = is_auth_error


class SeedrClient:
    def __init__(
        self,
        http_client: httpx.AsyncClient,
        store: SecureStore,
        base_url: str = DEFAULT_SEEDR_BASE_URL,
    ) -> None:
        self.http_client = http_client
        self.store = store
        self.base_url = base_url.rstrip("/")
        self._auth_lock = asyncio.Lock()
        self._in_memory_email: Optional[str] = None
        self._in_memory_password: Optional[str] = None
        self._cached_tokens: Optional[SeedrTokens] = store.load_tokens()

    def has_active_session(self) -> bool:
        return (self._cached_tokens or self.store.load_tokens()) is not None or self.store.load_credentials() is not None

    def get_current_email(self) -> Optional[str]:
        if self._in_memory_email:
            return self._in_memory_email
        creds = self.store.load_credentials()
        return creds[0] if creds else None

    async def login(self, email: str, password: str, remember: bool = True) -> SeedrFolderListing:
        clean_email = email.strip()
        tokens = await self._request_password_token(clean_email, password)
        async with self._auth_lock:
            self._in_memory_email = clean_email
            self._in_memory_password = password
            self._cached_tokens = tokens
            self.store.save_tokens(tokens)
            self.store.save_credentials(clean_email, password, remember)
        return await self.get_folder(0)

    async def logout(self, forget_credentials: bool = True) -> None:
        async with self._auth_lock:
            self._cached_tokens = None
            self._in_memory_email = None
            self._in_memory_password = None
            self.store.clear_all_auth(forget_credentials=forget_credentials)

    async def try_restore_session(self) -> Optional[SeedrFolderListing]:
        creds = self.store.load_credentials()
        if creds:
            self._in_memory_email, self._in_memory_password = creds
        if not self.has_active_session():
            return None
        try:
            return await self.get_folder(0)
        except Exception:
            if creds:
                try:
                    return await self.login(creds[0], creds[1], remember=True)
                except Exception:
                    return None
            return None

    async def get_folder(self, folder_id: int = 0) -> SeedrFolderListing:
        async def _op(token: str) -> SeedrFolderListing:
            path = "/api/folder" if folder_id <= 0 else f"/api/folder/{folder_id}"
            resp = await self.http_client.get(
                f"{self.base_url}{path}",
                params={"access_token": token},
                headers={"User-Agent": USER_AGENT},
                timeout=20.0,
            )
            if resp.status_code == 401:
                raise SeedrApiError("Seedr session expired", is_auth_error=True)
            if not resp.is_success:
                raise SeedrApiError(f"Seedr folder error (HTTP {resp.status_code})")
            dto = resp.json()
            if dto.get("error"):
                err = str(dto["error"])
                is_auth = "token" in err.lower() or "auth" in err.lower()
                raise SeedrApiError(dto.get("error_description") or err, is_auth_error=is_auth)
            return SeedrFolderListing(
                folder_id=int(dto.get("folder_id") or 0),
                name=str(dto.get("name") or "Root"),
                space_used=int(dto.get("space_used") or 0),
                space_max=int(dto.get("space_max") or 0),
                folders=[
                    SeedrFolderItem(
                        id=int(f.get("id") or 0),
                        name=str(f.get("name") or ""),
                        size=int(f.get("size") or 0),
                        last_update=f.get("last_update"),
                    )
                    for f in dto.get("folders") or []
                ],
                files=[
                    SeedrFileItem(
                        folder_file_id=int(f.get("folder_file_id") or 0),
                        name=str(f.get("name") or ""),
                        size=int(f.get("size") or 0),
                        play_video=bool(f.get("play_video")),
                    )
                    for f in dto.get("files") or []
                ],
                torrents=[
                    SeedrTorrentItem(
                        id=int(t.get("id") or 0),
                        name=str(t.get("name") or ""),
                        size=int(t.get("size") or 0),
                        progress=float(t.get("progress") or 0.0),
                        download_rate=int(t.get("download_rate") or 0),
                        warnings=t.get("warnings"),
                    )
                    for t in dto.get("torrents") or []
                ],
            )

        return await self._with_valid_token(_op)

    async def add_magnet(self, magnet_url: str) -> Optional[int]:
        async def _op(token: str) -> Optional[int]:
            resp = await self.http_client.post(
                f"{self.base_url}/oauth_test/resource.php",
                data={
                    "access_token": token,
                    "func": "add_torrent",
                    "torrent_magnet": magnet_url,
                },
                headers={"User-Agent": USER_AGENT},
                timeout=20.0,
            )
            if resp.status_code == 401:
                raise SeedrApiError("Seedr session expired", is_auth_error=True)
            dto = resp.json()
            if dto.get("result") is not True and dto.get("error"):
                raise SeedrApiError(self._map_error(dto.get("error"), dto.get("error_description")))
            if dto.get("result") is False:
                raise SeedrApiError(dto.get("error_description") or "Seedr rejected the torrent")
            tid = dto.get("user_torrent_id")
            return int(tid) if tid is not None else None

        return await self._with_valid_token(_op)

    async def fetch_file_url(self, folder_file_id: int) -> tuple[str, Optional[str]]:
        async def _op(token: str) -> tuple[str, Optional[str]]:
            resp = await self.http_client.post(
                f"{self.base_url}/oauth_test/resource.php",
                data={
                    "access_token": token,
                    "func": "fetch_file",
                    "folder_file_id": str(folder_file_id),
                },
                headers={"User-Agent": USER_AGENT},
                timeout=20.0,
            )
            if resp.status_code == 401:
                raise SeedrApiError("Seedr session expired", is_auth_error=True)
            dto = resp.json()
            if dto.get("error"):
                raise SeedrApiError(self._map_error(dto.get("error"), dto.get("error_description")))
            url = (dto.get("url") or "").strip()
            if not url:
                raise SeedrApiError("Seedr did not return a download link")
            return url, dto.get("name")

        return await self._with_valid_token(_op)

    async def delete_folder(self, folder_id: int) -> None:
        await self._delete_item("folder", folder_id)

    async def delete_torrent(self, torrent_id: int) -> None:
        await self._delete_item("torrent", torrent_id)

    async def _delete_item(self, item_type: str, item_id: int) -> None:
        async def _op(token: str) -> None:
            delete_arr = json.dumps([{"type": item_type, "id": item_id}])
            resp = await self.http_client.post(
                f"{self.base_url}/oauth_test/resource.php",
                data={
                    "access_token": token,
                    "func": "delete",
                    "delete_arr": delete_arr,
                },
                headers={"User-Agent": USER_AGENT},
                timeout=20.0,
            )
            if resp.status_code == 401:
                raise SeedrApiError("Seedr session expired", is_auth_error=True)
            if not resp.is_success:
                raise SeedrApiError(f"Failed to delete Seedr {item_type} (HTTP {resp.status_code})")

        await self._with_valid_token(_op)

    async def transfer_magnet_and_fetch_video(
        self,
        magnet_url: str,
        on_progress: Callable[[float, str], Awaitable[None]],
        cancel_event: Optional[asyncio.Event] = None,
        max_attempts: int = 180,
    ) -> SeedrReadyFile:
        before_root = await self.get_folder(0)
        existing_folder_ids = {f.id for f in before_root.folders}
        existing_file_ids = {f.folder_file_id for f in before_root.files}

        await on_progress(0.0, "Sending torrent to Seedr cloud...")
        added_torrent_id = await self.add_magnet(magnet_url)

        for _ in range(max_attempts):
            if cancel_event and cancel_event.is_set():
                raise asyncio.CancelledError("Cancelled")

            try:
                root = await self.get_folder(0)
                active_torrent = next(
                    (
                        t
                        for t in root.torrents
                        if added_torrent_id is None or t.id == added_torrent_id
                    ),
                    None,
                )
                if active_torrent is not None:
                    pct = max(0.0, min(99.0, float(active_torrent.progress)))
                    await on_progress(
                        pct,
                        f"Seedr cloud caching: {active_torrent.name} ({pct:.0f}%)",
                    )
                else:
                    new_folder = next(
                        (f for f in root.folders if f.id not in existing_folder_ids),
                        None,
                    )
                    if new_folder is None and root.folders:
                        # Fallback: newest folder only if we don't see an active torrent anymore
                        # and it has been created recently — prefer exact diff first
                        candidate = max(root.folders, key=lambda f: f.id)
                        if candidate.id not in existing_folder_ids:
                            new_folder = candidate

                    if new_folder is not None:
                        listing = await self.get_folder(new_folder.id)
                        video = self.pick_main_video_file(listing.files)
                        if video is not None:
                            await on_progress(100.0, "Fetching direct Seedr stream link...")
                            direct_url, fetched_name = await self.fetch_file_url(video.folder_file_id)
                            return SeedrReadyFile(
                                folder_id=new_folder.id,
                                folder_file_id=video.folder_file_id,
                                file_name=fetched_name or video.name,
                                file_size=video.size,
                                download_url=direct_url,
                            )

                    new_root_files = [
                        f for f in root.files if f.folder_file_id not in existing_file_ids
                    ]
                    new_root_video = self.pick_main_video_file(new_root_files)
                    if new_root_video is not None:
                        await on_progress(100.0, "Fetching direct Seedr stream link...")
                        direct_url, fetched_name = await self.fetch_file_url(new_root_video.folder_file_id)
                        return SeedrReadyFile(
                            folder_id=0,
                            folder_file_id=new_root_video.folder_file_id,
                            file_name=fetched_name or new_root_video.name,
                            file_size=new_root_video.size,
                            download_url=direct_url,
                        )
            except asyncio.CancelledError:
                raise
            except SeedrApiError as exc:
                if exc.is_auth_error:
                    raise

            await asyncio.sleep(2.0)

        raise SeedrApiError("Timed out waiting for Seedr cloud transfer to complete")

    @staticmethod
    def pick_main_video_file(files: list[SeedrFileItem]) -> Optional[SeedrFileItem]:
        if not files:
            return None
        videos = [
            f
            for f in files
            if f.play_video or f.name.rsplit(".", 1)[-1].lower() in VIDEO_EXTENSIONS
        ]
        pool = videos if videos else files
        return max(pool, key=lambda f: f.size)

    async def _with_valid_token(self, op):
        token = await self._ensure_token()
        try:
            return await op(token)
        except SeedrApiError as exc:
            if not exc.is_auth_error:
                raise
            refreshed = await self._force_refresh_token()
            return await op(refreshed)

    async def _ensure_token(self) -> str:
        async with self._auth_lock:
            current = self._cached_tokens or self.store.load_tokens()
            now_ms = int(time.time() * 1000)
            if current and not current.is_expired(now_ms):
                self._cached_tokens = current
                return current.access_token
            return await self._refresh_or_relogin_locked()

    async def _force_refresh_token(self) -> str:
        async with self._auth_lock:
            return await self._refresh_or_relogin_locked()

    async def _refresh_or_relogin_locked(self) -> str:
        current = self._cached_tokens or self.store.load_tokens()
        if current and current.refresh_token:
            try:
                refreshed = await self._request_refresh_token(current.refresh_token)
                self._cached_tokens = refreshed
                self.store.save_tokens(refreshed)
                return refreshed.access_token
            except Exception:
                pass

        creds = self.store.load_credentials()
        email = self._in_memory_email or (creds[0] if creds else None)
        password = self._in_memory_password or (creds[1] if creds else None)
        if email and password:
            fresh = await self._request_password_token(email, password)
            self._cached_tokens = fresh
            self.store.save_tokens(fresh)
            return fresh.access_token

        raise SeedrApiError("Not signed in to Seedr. Please connect your account.", is_auth_error=True)

    async def _request_password_token(self, email: str, password: str) -> SeedrTokens:
        resp = await self.http_client.post(
            f"{self.base_url}/oauth_test/token.php",
            data={
                "grant_type": "password",
                "client_id": CLIENT_ID,
                "type": "login",
                "username": email,
                "password": password,
            },
            headers={"User-Agent": USER_AGENT},
            timeout=20.0,
        )
        dto = resp.json()
        access = dto.get("access_token")
        if not resp.is_success or not access:
            raise SeedrApiError(
                dto.get("error_description") or dto.get("error") or "Invalid Seedr email or password",
                is_auth_error=True,
            )
        expires_in = int(dto.get("expires_in") or 3600)
        return SeedrTokens(
            access_token=access,
            refresh_token=dto.get("refresh_token"),
            expires_at_ms=int(time.time() * 1000) + expires_in * 1000,
        )

    async def _request_refresh_token(self, refresh_token: str) -> SeedrTokens:
        resp = await self.http_client.post(
            f"{self.base_url}/oauth_test/token.php",
            data={
                "grant_type": "refresh_token",
                "client_id": CLIENT_ID,
                "refresh_token": refresh_token,
            },
            headers={"User-Agent": USER_AGENT},
            timeout=20.0,
        )
        dto = resp.json()
        access = dto.get("access_token")
        if not resp.is_success or not access:
            raise SeedrApiError(
                dto.get("error_description") or "Seedr token refresh failed",
                is_auth_error=True,
            )
        expires_in = int(dto.get("expires_in") or 3600)
        return SeedrTokens(
            access_token=access,
            refresh_token=dto.get("refresh_token") or refresh_token,
            expires_at_ms=int(time.time() * 1000) + expires_in * 1000,
        )

    @staticmethod
    def _map_error(error: Optional[str], description: Optional[str]) -> str:
        mapping = {
            "not_enough_space_added_to_wishlist": (
                "Not enough space in your Seedr account. Delete an existing folder or pick a release under 2 GB."
            ),
            "not_enough_space_wishlist_full": (
                "Seedr storage and wishlist are full. Free up space in Seedr Cloud."
            ),
            "queue_full_added_to_wishlist": (
                "Seedr active queue is full. Free up an active slot and retry."
            ),
        }
        if error in mapping:
            return mapping[error]
        return description or error or "Seedr request failed"
