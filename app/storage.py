from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken

from app.models import AppSettings, DownloadJob, LiveStreamEntry, SeedrTokens


class SecureStore:
    """Encrypted credential/token store + persistent JSON state in DATA_DIR."""

    def __init__(self, data_dir: str) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._key_file = self.data_dir / "secret.key"
        self._creds_file = self.data_dir / "seedr_creds.enc"
        self._tokens_file = self.data_dir / "seedr_tokens.enc"
        self._settings_file = self.data_dir / "settings.json"
        self._jobs_file = self.data_dir / "downloads.json"
        self._streams_file = self.data_dir / "live_streams.json"
        self._fernet = self._init_fernet()

    def _init_fernet(self) -> Fernet:
        if self._key_file.exists():
            key = self._key_file.read_bytes().strip()
        else:
            key = Fernet.generate_key()
            self._key_file.write_bytes(key)
            try:
                os.chmod(self._key_file, 0o600)
            except OSError:
                pass
        return Fernet(key)

    def _write_encrypted(self, path: Path, payload: dict) -> None:
        raw = json.dumps(payload).encode("utf-8")
        encrypted = self._fernet.encrypt(raw)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(encrypted)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        tmp.replace(path)

    def _read_encrypted(self, path: Path) -> Optional[dict]:
        if not path.exists():
            return None
        try:
            decrypted = self._fernet.decrypt(path.read_bytes())
            return json.loads(decrypted.decode("utf-8"))
        except (InvalidToken, json.JSONDecodeError, OSError):
            return None

    def _write_json(self, path: Path, data: object) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(path)

    def _read_json(self, path: Path) -> Optional[object]:
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None

    # ---- Credentials & tokens ----
    def save_credentials(self, email: str, password: str, remember: bool) -> None:
        if remember:
            self._write_encrypted(self._creds_file, {"email": email, "password": password})
        elif self._creds_file.exists():
            self._creds_file.unlink(missing_ok=True)

    def load_credentials(self) -> Optional[tuple[str, str]]:
        data = self._read_encrypted(self._creds_file)
        if not data:
            return None
        email = data.get("email")
        password = data.get("password")
        if isinstance(email, str) and isinstance(password, str) and email and password:
            return email, password
        return None

    def save_tokens(self, tokens: SeedrTokens) -> None:
        self._write_encrypted(self._tokens_file, tokens.model_dump())

    def load_tokens(self) -> Optional[SeedrTokens]:
        data = self._read_encrypted(self._tokens_file)
        if not data:
            return None
        try:
            return SeedrTokens.model_validate(data)
        except Exception:
            return None

    def clear_tokens(self) -> None:
        self._tokens_file.unlink(missing_ok=True)

    def clear_all_auth(self, forget_credentials: bool = True) -> None:
        self._tokens_file.unlink(missing_ok=True)
        if forget_credentials:
            self._creds_file.unlink(missing_ok=True)

    # ---- Settings ----
    def load_settings(self) -> AppSettings:
        raw = self._read_json(self._settings_file)
        settings = AppSettings()
        if isinstance(raw, dict):
            try:
                settings = AppSettings.model_validate(raw)
            except Exception:
                settings = AppSettings()
        # Allow env defaults on first run (when settings file doesn't exist yet)
        if not self._settings_file.exists():
            settings.jellyfin_url = os.getenv("JELLYFIN_URL", settings.jellyfin_url)
            settings.jellyfin_api_key = os.getenv("JELLYFIN_API_KEY", settings.jellyfin_api_key)
            settings.stream_base_url = os.getenv("STREAM_BASE_URL", settings.stream_base_url)
        return settings

    def save_settings(self, settings: AppSettings) -> None:
        self._write_json(self._settings_file, settings.model_dump())

    # ---- Download jobs ----
    def load_jobs(self) -> dict[str, DownloadJob]:
        raw = self._read_json(self._jobs_file)
        jobs: dict[str, DownloadJob] = {}
        if isinstance(raw, list):
            for item in raw:
                try:
                    job = DownloadJob.model_validate(item)
                    jobs[job.id] = job
                except Exception:
                    continue
        return jobs

    def save_jobs(self, jobs: dict[str, DownloadJob]) -> None:
        self._write_json(self._jobs_file, [job.model_dump() for job in jobs.values()])

    # ---- Live streams ----
    def load_streams(self) -> dict[str, LiveStreamEntry]:
        raw = self._read_json(self._streams_file)
        streams: dict[str, LiveStreamEntry] = {}
        if isinstance(raw, list):
            for item in raw:
                try:
                    entry = LiveStreamEntry.model_validate(item)
                    streams[entry.id] = entry
                except Exception:
                    continue
        return streams

    def save_streams(self, streams: dict[str, LiveStreamEntry]) -> None:
        self._write_json(self._streams_file, [s.model_dump() for s in streams.values()])
