"""Standalone HTTP media processing daemon using Python stdlib only."""

from __future__ import annotations

import json
import logging
import os
import re
import signal
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, cast
from urllib.parse import urlsplit

try:
    from .auth import NonceCache, load_service_key, verify_request
    from .log_setup import configure_logging
    from .transcode import (
        DEFAULT_AS_LIMIT_BYTES,
        DEFAULT_FFMPEG_TIMEOUT_SECONDS,
        DEFAULT_FFPROBE_TIMEOUT_SECONDS,
        MediaKind,
        MediaProcessingError,
        TranscodeResult,
        process_media_job,
    )
except ImportError:
    from auth import NonceCache, load_service_key, verify_request  # type: ignore[no-redef]  # ty: ignore[import-not-found]
    from log_setup import configure_logging  # type: ignore[no-redef]  # ty: ignore[import-not-found]
    from transcode import (  # type: ignore[no-redef]  # ty: ignore[import-not-found]
        DEFAULT_AS_LIMIT_BYTES,
        DEFAULT_FFMPEG_TIMEOUT_SECONDS,
        DEFAULT_FFPROBE_TIMEOUT_SECONDS,
        MediaKind,
        MediaProcessingError,
        TranscodeResult,
        process_media_job,
    )

__all__ = [
    "MAX_BODY_BYTES",
    "MAX_RETAINED_JOBS",
    "JobRecord",
    "JobRegistry",
    "MediaHttpServer",
    "create_server",
    "main",
]

MAX_BODY_BYTES = 64 * 1024
MAX_RETAINED_JOBS = 512
_JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_INPUT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SAFE_ERROR_CODES = frozenset({"unsupported_media_type", "file_too_large", "invalid_media_file", "transcode_failed", "media_processing_timeout"})


@dataclass(slots=True)
class JobRecord:
    """In-memory state of one media processing job."""

    job_id: str
    kind: MediaKind
    input_name: str
    status: str = "queued"
    output_name: str | None = None
    poster_name: str | None = None
    media_type: str | None = None
    byte_size: int | None = None
    width: int | None = None
    height: int | None = None
    duration: float | None = None
    error: str | None = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)
    active_process: subprocess.Popen[bytes] | None = field(default=None, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "status": self.status,
            "output_name": self.output_name,
            "poster_name": self.poster_name,
            "media_type": self.media_type,
            "byte_size": self.byte_size,
            "width": self.width,
            "height": self.height,
            "duration": self.duration,
            "error": self.error,
        }


JobProcessor = Callable[..., TranscodeResult]


class JobRegistry:
    """Thread-safe job queue and status registry backed by bounded worker threads."""

    def __init__(
        self,
        *,
        staging_dir: Path,
        logger: logging.Logger,
        max_workers: int = 2,
        processor: JobProcessor | None = None,
        ffmpeg_bin: str = "ffmpeg",
        ffprobe_bin: str = "ffprobe",
        ffmpeg_timeout: float = DEFAULT_FFMPEG_TIMEOUT_SECONDS,
        ffprobe_timeout: float = DEFAULT_FFPROBE_TIMEOUT_SECONDS,
        as_bytes: int = DEFAULT_AS_LIMIT_BYTES,
    ) -> None:
        self.staging_dir = staging_dir.resolve()
        self.logger = logger
        self._processor = processor or process_media_job
        self._ffmpeg_bin = ffmpeg_bin
        self._ffprobe_bin = ffprobe_bin
        self._ffmpeg_timeout = ffmpeg_timeout
        self._ffprobe_timeout = ffprobe_timeout
        self._as_bytes = as_bytes
        self._lock = threading.Lock()
        self._jobs: dict[str, JobRecord] = {}
        self._executor = ThreadPoolExecutor(max_workers=max(1, min(4, max_workers)), thread_name_prefix="media-worker")

    def resolve_job_paths(self, job_id: str, input_name: str) -> tuple[Path, Path]:
        if not _JOB_ID_RE.fullmatch(job_id):
            raise MediaProcessingError("invalid_request", "invalid job_id")
        if not _INPUT_NAME_RE.fullmatch(input_name) or ".." in input_name:
            raise MediaProcessingError("invalid_request", "invalid input_name")
        job_dir = self.staging_dir / job_id
        if job_dir.is_symlink() or not job_dir.is_dir():
            raise MediaProcessingError("invalid_media_file", "staged job directory does not exist")
        resolved_dir = job_dir.resolve()
        if not resolved_dir.is_relative_to(self.staging_dir) or resolved_dir == self.staging_dir:
            raise MediaProcessingError("invalid_request", "job directory escapes staging root")
        input_path = resolved_dir / input_name
        if input_path.is_symlink() or not input_path.is_file():
            raise MediaProcessingError("invalid_media_file", "staged input file does not exist")
        return resolved_dir, input_path

    def submit(self, *, job_id: str, kind: MediaKind, input_name: str) -> JobRecord:
        resolved_dir, _input_path = self.resolve_job_paths(job_id, input_name)
        with self._lock:
            if job_id in self._jobs:
                raise MediaProcessingError("job_exists", f"job already exists: {job_id}")
            self._evict_finished_locked()
            record = JobRecord(job_id=job_id, kind=kind, input_name=input_name)
            self._jobs[job_id] = record
        self.logger.info("queued media job id=%s kind=%s input=%s", job_id, kind, input_name)
        self._executor.submit(self._run_job, record, resolved_dir)
        return record

    def get(self, job_id: str) -> dict[str, Any] | None:
        if not _JOB_ID_RE.fullmatch(job_id):
            return None
        with self._lock:
            record = self._jobs.get(job_id)
            return None if record is None else record.to_dict()

    def delete(self, job_id: str) -> bool:
        if not _JOB_ID_RE.fullmatch(job_id):
            return False
        proc: subprocess.Popen[bytes] | None = None
        with self._lock:
            record = self._jobs.pop(job_id, None)
            if record is None:
                return False
            record.cancel_event.set()
            proc = record.active_process
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
        self.logger.info("deleted media job id=%s", job_id)
        return True

    def shutdown(self) -> None:
        with self._lock:
            records = list(self._jobs.values())
        for record in records:
            record.cancel_event.set()
            proc = record.active_process
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                except OSError:
                    pass
        self._executor.shutdown(wait=True, cancel_futures=True)

    def _evict_finished_locked(self) -> None:
        if len(self._jobs) < MAX_RETAINED_JOBS:
            return
        finished = sorted(
            (r for r in self._jobs.values() if r.status in {"ready", "failed"}),
            key=lambda r: r.updated_at,
        )
        for item in finished[: max(1, len(self._jobs) - MAX_RETAINED_JOBS + 1)]:
            self._jobs.pop(item.job_id, None)

    def _run_job(self, record: JobRecord, job_dir: Path) -> None:
        if record.cancel_event.is_set():
            return
        with self._lock:
            if record.job_id not in self._jobs:
                return
            record.status = "processing"
            record.updated_at = time.time()

        def _register(proc: subprocess.Popen[bytes] | None) -> None:
            with self._lock:
                record.active_process = proc

        try:
            result = self._processor(
                job_dir=job_dir,
                kind=record.kind,
                input_name=record.input_name,
                ffmpeg_bin=self._ffmpeg_bin,
                ffprobe_bin=self._ffprobe_bin,
                ffmpeg_timeout=self._ffmpeg_timeout,
                ffprobe_timeout=self._ffprobe_timeout,
                as_bytes=self._as_bytes,
                register_process=_register,
                cancel_event=record.cancel_event,
            )
        except MediaProcessingError as exc:
            error_code = exc.code if exc.code in _SAFE_ERROR_CODES else "transcode_failed"
            with self._lock:
                if record.job_id in self._jobs:
                    record.status = "failed"
                    record.error = error_code
                    record.updated_at = time.time()
            self.logger.warning("media job failed id=%s code=%s detail=%s", record.job_id, error_code, exc)
            return
        except Exception as exc:
            with self._lock:
                if record.job_id in self._jobs:
                    record.status = "failed"
                    record.error = "transcode_failed"
                    record.updated_at = time.time()
            self.logger.error("media job crashed id=%s err=%s", record.job_id, type(exc).__name__)
            return

        with self._lock:
            if record.job_id in self._jobs and not record.cancel_event.is_set():
                record.status = "ready"
                record.output_name = result.output_name
                record.poster_name = result.poster_name
                record.media_type = result.media_type
                record.byte_size = result.byte_size
                record.width = result.width
                record.height = result.height
                record.duration = result.duration
                record.error = None
                record.updated_at = time.time()
        self.logger.info("media job ready id=%s type=%s bytes=%s duration=%s", record.job_id, result.media_type, result.byte_size, result.duration)


class MediaHttpServer(ThreadingHTTPServer):
    """Threaded HTTP server carrying the shared registry, key, nonce cache, and logger."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], *, registry: JobRegistry, service_key: bytes, logger: logging.Logger) -> None:
        self.registry = registry
        self.service_key = service_key
        self.nonces = NonceCache()
        self.logger = logger
        super().__init__(server_address, _MediaRequestHandler)


class _MediaRequestHandler(BaseHTTPRequestHandler):
    @property
    def _media_server(self) -> MediaHttpServer:
        return cast(MediaHttpServer, self.server)

    def log_message(self, format: str, *args: object) -> None:
        return

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _read_body(self) -> bytes | None:
        raw_len = self.headers.get("Content-Length")
        if not raw_len:
            return b""
        try:
            length = int(raw_len)
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_request"})
            return None
        if length < 0:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_request"})
            return None
        if length > MAX_BODY_BYTES:
            self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "payload_too_large"})
            return None
        return self.rfile.read(length) if length > 0 else b""

    def _authorize(self, method: str, target: str, body: bytes) -> bool:
        if verify_request(self._media_server.service_key, method=method, target=target, headers=dict(self.headers.items()), body=body, nonces=self._media_server.nonces):
            return True
        self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
        return False

    def _path(self) -> str:
        return urlsplit(self.path).path

    def do_GET(self) -> None:
        path = self._path()
        if path == "/healthz":
            self._send_json(HTTPStatus.OK, {"ok": True})
            return
        if not self._authorize("GET", self.path, b""):
            return
        if path.startswith("/jobs/"):
            job_id = path[len("/jobs/") :]
            if "/" in job_id or not _JOB_ID_RE.fullmatch(job_id):
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "job_not_found"})
                return
            job = self._media_server.registry.get(job_id)
            if job is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "job_not_found"})
                return
            self._send_json(HTTPStatus.OK, job)
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

    def do_POST(self) -> None:
        path = self._path()
        body = self._read_body()
        if body is None:
            return
        if not self._authorize("POST", self.path, body):
            return
        if path != "/jobs":
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
            return
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_request"})
            return
        if not isinstance(payload, dict):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_request"})
            return
        job_id = payload.get("job_id")
        kind = payload.get("kind")
        input_name = payload.get("input_name")
        if not isinstance(job_id, str) or kind not in ("video", "audio") or not isinstance(input_name, str):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_request"})
            return
        try:
            record = self._media_server.registry.submit(job_id=job_id, kind=kind, input_name=input_name)
        except MediaProcessingError as exc:
            status = HTTPStatus.CONFLICT if exc.code == "job_exists" else HTTPStatus.BAD_REQUEST
            self._send_json(status, {"error": exc.code})
            return
        self._send_json(HTTPStatus.ACCEPTED, {"job_id": record.job_id, "status": "queued"})

    def do_DELETE(self) -> None:
        path = self._path()
        if not self._authorize("DELETE", self.path, b""):
            return
        if path.startswith("/jobs/"):
            job_id = path[len("/jobs/") :]
            if "/" in job_id or not _JOB_ID_RE.fullmatch(job_id):
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "job_not_found"})
                return
            if not self._media_server.registry.delete(job_id):
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "job_not_found"})
                return
            self._send_json(HTTPStatus.OK, {"deleted": True})
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})


def create_server(
    *,
    host: str,
    port: int,
    staging_dir: Path,
    service_key: bytes,
    logger: logging.Logger,
    max_workers: int = 2,
    processor: JobProcessor | None = None,
    ffmpeg_bin: str = "ffmpeg",
    ffprobe_bin: str = "ffprobe",
    ffmpeg_timeout: float = DEFAULT_FFMPEG_TIMEOUT_SECONDS,
    ffprobe_timeout: float = DEFAULT_FFPROBE_TIMEOUT_SECONDS,
    as_bytes: int = DEFAULT_AS_LIMIT_BYTES,
) -> MediaHttpServer:
    """Construct the HTTP server and job registry without starting the serve loop."""
    registry = JobRegistry(
        staging_dir=staging_dir,
        logger=logger,
        max_workers=max_workers,
        processor=processor,
        ffmpeg_bin=ffmpeg_bin,
        ffprobe_bin=ffprobe_bin,
        ffmpeg_timeout=ffmpeg_timeout,
        ffprobe_timeout=ffprobe_timeout,
        as_bytes=as_bytes,
    )
    return MediaHttpServer((host, port), registry=registry, service_key=service_key, logger=logger)


def main() -> int:
    """Run the media daemon using environment configuration."""
    logger = configure_logging()
    host = os.environ.get("CLAIRE_MEDIA_HOST", "0.0.0.0").strip() or "0.0.0.0"
    port = int(os.environ.get("CLAIRE_MEDIA_PORT", "8792"))
    staging_dir = Path(os.environ.get("CLAIRE_MEDIA_STAGING_DIR", "/staging"))
    key_file = Path(os.environ.get("CLAIRE_MEDIA_KEY_FILE", "/data/auth/media_service.key"))
    max_workers = int(os.environ.get("CLAIRE_MEDIA_WORKERS", "2"))
    ffmpeg_bin = os.environ.get("CLAIRE_MEDIA_FFMPEG_BIN", "ffmpeg").strip() or "ffmpeg"
    ffprobe_bin = os.environ.get("CLAIRE_MEDIA_FFPROBE_BIN", "ffprobe").strip() or "ffprobe"
    ffmpeg_timeout = float(os.environ.get("CLAIRE_MEDIA_FFMPEG_TIMEOUT", str(DEFAULT_FFMPEG_TIMEOUT_SECONDS)))
    ffprobe_timeout = float(os.environ.get("CLAIRE_MEDIA_FFPROBE_TIMEOUT", str(DEFAULT_FFPROBE_TIMEOUT_SECONDS)))
    as_bytes = int(os.environ.get("CLAIRE_MEDIA_SUBPROCESS_AS_BYTES", str(DEFAULT_AS_LIMIT_BYTES)))

    if not staging_dir.is_dir():
        logger.error("staging directory is missing: %s", staging_dir)
        return 1
    service_key = load_service_key(key_file)
    server = create_server(
        host=host,
        port=port,
        staging_dir=staging_dir,
        service_key=service_key,
        logger=logger,
        max_workers=max_workers,
        ffmpeg_bin=ffmpeg_bin,
        ffprobe_bin=ffprobe_bin,
        ffmpeg_timeout=ffmpeg_timeout,
        ffprobe_timeout=ffprobe_timeout,
        as_bytes=as_bytes,
    )

    def _stop(_signum: int, _frame: object) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    logger.info("media daemon listening on %s:%s staging=%s", host, port, staging_dir)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.registry.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
