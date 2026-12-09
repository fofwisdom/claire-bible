"""Client helpers for the standalone FFmpeg media daemon (Wave 4 / FNU2c-2)."""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import httpx

from ..api.federation_internal import SIGNATURE_HEADER, TIMESTAMP_HEADER, load_service_key, service_key_path, sign_request

__all__ = [
    "AUDIO_MAX_BYTES",
    "VIDEO_MAX_BYTES",
    "MediaDaemonConfig",
    "MediaDaemonUnavailable",
    "MediaJobError",
    "cleanup_staging",
    "delete_job",
    "get_job",
    "infer_media_kind",
    "media_daemon_config",
    "submit_job",
    "validate_av_upload_input",
]

VIDEO_MAX_BYTES = 99 * 1024 * 1024
AUDIO_MAX_BYTES = 40 * 1024 * 1024

_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".avif", ".heic", ".heif"})
_VIDEO_EXTS = frozenset({".mp4", ".webm", ".mov", ".m4v"})
_AUDIO_EXTS = frozenset({".mp3", ".ogg", ".oga", ".wav", ".flac", ".opus", ".aac", ".m4a", ".3gp"})

_VIDEO_MIMES = frozenset({"video/mp4", "video/webm", "video/quicktime", "video/x-m4v"})
_AUDIO_MIMES = frozenset({"audio/mpeg", "audio/mp3", "audio/ogg", "application/ogg", "audio/wav", "audio/x-wav", "audio/wave", "audio/flac", "audio/x-flac", "audio/opus", "audio/aac", "audio/mp4", "audio/x-m4a", "audio/3gpp"})

_EXT_DEFAULT_BY_KIND: dict[Literal["video", "audio"], str] = {"video": ".mp4", "audio": ".mp3"}
_MIME_TO_EXT: dict[str, str] = {
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/quicktime": ".mov",
    "video/x-m4v": ".m4v",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/ogg": ".ogg",
    "application/ogg": ".ogg",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/wave": ".wav",
    "audio/flac": ".flac",
    "audio/x-flac": ".flac",
    "audio/opus": ".opus",
    "audio/aac": ".aac",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/3gpp": ".3gp",
}
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


class MediaDaemonUnavailable(RuntimeError):
    """Raised when the standalone media daemon is unconfigured or unreachable."""


class MediaJobError(ValueError):
    """Raised when a media upload or job request is refused with a machine error code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class MediaDaemonConfig:
    url: str
    key: bytes
    staging_dir: Path


def _base_mime(content_type: str | None) -> str:
    return (content_type or "").split(";", 1)[0].strip().lower()


def _safe_ext(filename: str | None) -> str:
    if not filename:
        return ""
    return Path(filename).suffix.lower()


def infer_media_kind(filename: str | None, content_type: str | None) -> Literal["image", "video", "audio"] | None:
    """Infer media kind from upload filename extension or Content-Type header."""
    mime = _base_mime(content_type)
    if mime.startswith("image/"):
        return "image"
    if mime in _VIDEO_MIMES or mime.startswith("video/"):
        return "video"
    if mime in _AUDIO_MIMES or mime.startswith("audio/"):
        return "audio"
    ext = _safe_ext(filename)
    if ext in _IMAGE_EXTS:
        return "image"
    if ext in _VIDEO_EXTS:
        return "video"
    if ext in _AUDIO_EXTS:
        return "audio"
    return None


def validate_av_upload_input(raw: bytes, *, kind: Literal["video", "audio"], filename: str | None, content_type: str | None) -> str:
    """Validate uploaded video or audio bytes and return a safe staging filename."""
    max_bytes = VIDEO_MAX_BYTES if kind == "video" else AUDIO_MAX_BYTES
    if not raw:
        raise MediaJobError("invalid_media_file", "Media payload is empty")
    if len(raw) > max_bytes:
        raise MediaJobError("file_too_large", f"Media exceeds maximum byte size {max_bytes}")
    ext = _safe_ext(filename)
    mime = _base_mime(content_type)
    allowed_exts = _VIDEO_EXTS if kind == "video" else _AUDIO_EXTS
    allowed_mimes = _VIDEO_MIMES if kind == "video" else _AUDIO_MIMES
    ext_ok = ext in allowed_exts
    mime_ok = mime in allowed_mimes
    if ext and not ext_ok:
        raise MediaJobError("unsupported_media_type", f"Unsupported {kind} file extension: {ext}")
    if mime and mime != "application/octet-stream" and not mime_ok:
        raise MediaJobError("unsupported_media_type", f"Unsupported {kind} media type: {mime}")
    if not ext_ok and not mime_ok:
        raise MediaJobError("unsupported_media_type", f"Cannot verify supported {kind} format")
    chosen_ext = ext if ext_ok else _MIME_TO_EXT.get(mime, _EXT_DEFAULT_BY_KIND[kind])
    return f"input{chosen_ext}"


def media_daemon_config(data_dir: str | Path) -> MediaDaemonConfig:
    """Load media daemon endpoint URL, HMAC key, and staging directory, or raise MediaDaemonUnavailable."""
    raw_url = os.environ.get("CLAIRE_MEDIA_DAEMON_URL", "").strip()
    if not raw_url:
        raise MediaDaemonUnavailable("CLAIRE_MEDIA_DAEMON_URL is not configured")
    raw_key_file = os.environ.get("CLAIRE_MEDIA_KEY_FILE", "").strip()
    key_path = Path(raw_key_file) if raw_key_file else service_key_path(data_dir)
    try:
        key = load_service_key(key_path)
    except Exception as exc:
        raise MediaDaemonUnavailable(f"Media daemon key unavailable: {exc}") from exc
    raw_staging = os.environ.get("CLAIRE_MEDIA_STAGING_DIR", "").strip()
    staging_dir = Path(raw_staging) if raw_staging else (Path(data_dir) / "media_staging")
    staging_dir.mkdir(parents=True, exist_ok=True)
    return MediaDaemonConfig(url=raw_url.rstrip("/"), key=key, staging_dir=staging_dir)


def _validate_token(value: str, pattern: re.Pattern[str], label: str) -> str:
    if not pattern.fullmatch(value):
        raise ValueError(f"Invalid {label}: {value!r}")
    return value


def _job_dir(config: MediaDaemonConfig, job_id: str) -> Path:
    safe_id = _validate_token(job_id, _SAFE_ID_RE, "job_id")
    return config.staging_dir / safe_id


def _signed_headers(key: bytes, method: str, target: str, body: bytes) -> dict[str, str]:
    import time

    ts = str(int(time.time()))
    headers = {TIMESTAMP_HEADER: ts, SIGNATURE_HEADER: sign_request(key, method, target, ts, body)}
    if body:
        headers["Content-Type"] = "application/json"
    return headers


def _request_json(config: MediaDaemonConfig, method: str, target: str, payload: dict[str, Any] | None = None, *, timeout: float = 10.0) -> tuple[int, dict[str, Any]]:
    import json

    body = b"" if payload is None else json.dumps(payload, separators=(",", ":")).encode("utf-8")
    headers = _signed_headers(config.key, method, target, body)
    try:
        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            resp = client.request(method, f"{config.url}{target}", content=body if body else None, headers=headers)
    except httpx.HTTPError as exc:
        raise MediaDaemonUnavailable(str(exc)) from exc
    try:
        data = resp.json() if resp.content else {}
    except ValueError:
        data = {}
    return resp.status_code, data if isinstance(data, dict) else {}


def submit_job(config: MediaDaemonConfig, *, job_id: str, kind: Literal["video", "audio"], raw_bytes: bytes, input_name: str) -> dict[str, Any]:
    """Write uploaded bytes to shared staging and submit a processing job to the media daemon."""
    safe_name = _validate_token(input_name, _SAFE_NAME_RE, "input_name")
    job_path = _job_dir(config, job_id)
    job_path.mkdir(parents=True, exist_ok=True)
    input_path = job_path / safe_name
    input_path.write_bytes(raw_bytes)
    try:
        status, data = _request_json(config, "POST", "/jobs", {"job_id": job_id, "kind": kind, "input_name": safe_name})
    except Exception:
        cleanup_staging(config, job_id)
        raise
    if status >= 500:
        cleanup_staging(config, job_id)
        raise MediaDaemonUnavailable(f"Media daemon returned {status}")
    if status >= 400:
        cleanup_staging(config, job_id)
        raise MediaJobError(str(data.get("error") or "invalid_media_file"), "Media daemon rejected job")
    return data


def get_job(config: MediaDaemonConfig, job_id: str) -> dict[str, Any]:
    """Fetch current job state from the media daemon."""
    safe_id = _validate_token(job_id, _SAFE_ID_RE, "job_id")
    status, data = _request_json(config, "GET", f"/jobs/{safe_id}")
    if status >= 500:
        raise MediaDaemonUnavailable(f"Media daemon returned {status}")
    if status == 404:
        raise MediaJobError("media_not_found", "Media processing job no longer exists")
    if status >= 400:
        raise MediaJobError(str(data.get("error") or "transcode_failed"), "Media daemon job error")
    return data


def delete_job(config: MediaDaemonConfig, job_id: str) -> None:
    """Cancel or remove a job record on the media daemon without raising if absent."""
    safe_id = _validate_token(job_id, _SAFE_ID_RE, "job_id")
    try:
        _request_json(config, "DELETE", f"/jobs/{safe_id}", timeout=5.0)
    except MediaDaemonUnavailable:
        pass


def cleanup_staging(config: MediaDaemonConfig, job_id: str) -> None:
    """Remove the transient staging directory for a finished or failed job."""
    try:
        shutil.rmtree(_job_dir(config, job_id), ignore_errors=True)
    except ValueError:
        pass
