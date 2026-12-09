"""FFmpeg/FFprobe media validation and LGPL transcoding runner."""

from __future__ import annotations

import json
import math
import os
import resource
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Literal

__all__ = [
    "ALLOWED_AUDIO_EXTENSIONS",
    "ALLOWED_VIDEO_EXTENSIONS",
    "AUDIO_MAX_BYTES",
    "DEFAULT_AS_LIMIT_BYTES",
    "DEFAULT_FFMPEG_TIMEOUT_SECONDS",
    "DEFAULT_FFPROBE_TIMEOUT_SECONDS",
    "MAX_OUTPUT_FSIZE_BYTES",
    "VIDEO_MAX_BYTES",
    "MediaProcessingError",
    "ProbeInfo",
    "TranscodeResult",
    "max_bytes_for_kind",
    "process_media_job",
    "probe_media",
]

MediaKind = Literal["video", "audio"]

VIDEO_MAX_BYTES = 99 * 1024 * 1024
AUDIO_MAX_BYTES = 40 * 1024 * 1024
MAX_OUTPUT_FSIZE_BYTES = 104 * 1024 * 1024
DEFAULT_FFPROBE_TIMEOUT_SECONDS = 15.0
DEFAULT_FFMPEG_TIMEOUT_SECONDS = 120.0
DEFAULT_AS_LIMIT_BYTES = 1536 * 1024 * 1024
_MAX_STDIO_BYTES = 1024 * 1024

ALLOWED_VIDEO_EXTENSIONS = frozenset({".mp4", ".webm", ".mov", ".m4v"})
ALLOWED_AUDIO_EXTENSIONS = frozenset({".mp3", ".ogg", ".oga", ".wav", ".flac", ".opus", ".aac", ".m4a", ".3gp"})

_ALLOWED_VIDEO_FORMAT_TOKENS = frozenset({"mov", "mp4", "m4a", "3gp", "3g2", "mj2", "matroska", "webm"})
_ALLOWED_AUDIO_FORMAT_TOKENS = frozenset({"mp3", "ogg", "wav", "flac", "aac", "mov", "mp4", "m4a", "3gp", "3g2", "mj2", "matroska", "webm"})
_ALLOWED_VIDEO_CODECS = frozenset({"h264", "hevc", "vp8", "vp9", "av1", "mpeg4", "theora", "mjpeg"})
_ALLOWED_AUDIO_CODECS = frozenset({"mp3", "vorbis", "opus", "aac", "flac", "alac", "amr_nb", "amr_wb"})


class MediaProcessingError(RuntimeError):
    """Structured processing error with stable API error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class ProbeInfo:
    """Validated ffprobe metadata for one media file."""

    format_tokens: frozenset[str]
    duration: float
    width: int | None
    height: int | None
    has_video: bool
    has_audio: bool
    video_codec: str | None
    audio_codec: str | None


@dataclass(frozen=True, slots=True)
class TranscodeResult:
    """Output artifact metadata written inside a job staging directory."""

    output_name: str
    poster_name: str | None
    media_type: str
    byte_size: int
    width: int | None
    height: int | None
    duration: float


def max_bytes_for_kind(kind: MediaKind) -> int:
    """Return the Mastodon 4.3+ maximum upload size in bytes for video or audio."""
    return VIDEO_MAX_BYTES if kind == "video" else AUDIO_MAX_BYTES


def _subprocess_env() -> dict[str, str]:
    env = {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "TZ": "UTC", "MALLOC_ARENA_MAX": "2"}
    ld_path = os.environ.get("LD_LIBRARY_PATH", "")
    if ld_path:
        env["LD_LIBRARY_PATH"] = ld_path
    return env


def _make_preexec(cpu_seconds: int, as_bytes: int, fsize_bytes: int) -> Callable[[], None]:
    def _apply_limits() -> None:
        resource.setrlimit(resource.RLIMIT_FSIZE, (fsize_bytes, fsize_bytes))
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
        if as_bytes > 0:
            resource.setrlimit(resource.RLIMIT_AS, (as_bytes, as_bytes))

    return _apply_limits


def _run_bounded(
    argv: list[str],
    *,
    timeout: float,
    as_bytes: int,
    fsize_bytes: int,
    register_process: Callable[[subprocess.Popen[bytes] | None], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> tuple[int, bytes, bytes]:
    cpu_limit = max(5, int(math.ceil(timeout)) + 5)
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_subprocess_env(),
        preexec_fn=_make_preexec(cpu_limit, as_bytes, fsize_bytes),
    )
    if register_process is not None:
        register_process(proc)
    try:
        if cancel_event is not None and cancel_event.is_set():
            proc.terminate()
        stdout_raw, stderr_raw = proc.communicate(timeout=timeout)
        return proc.returncode, stdout_raw[:_MAX_STDIO_BYTES], stderr_raw[:_MAX_STDIO_BYTES]
    except subprocess.TimeoutExpired as exc:
        proc.kill()
        proc.communicate()
        raise MediaProcessingError("media_processing_timeout", f"{argv[0]} exceeded timeout of {timeout}s") from exc
    finally:
        if register_process is not None:
            register_process(None)


def _parse_positive_float(raw: object) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value <= 0.0:
        return None
    return value


def _parse_positive_int(raw: object) -> int | None:
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def probe_media(
    input_path: Path,
    *,
    ffprobe_bin: str = "ffprobe",
    timeout: float = DEFAULT_FFPROBE_TIMEOUT_SECONDS,
    as_bytes: int = DEFAULT_AS_LIMIT_BYTES,
    register_process: Callable[[subprocess.Popen[bytes] | None], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> ProbeInfo:
    """Inspect a media file with ffprobe and return validated stream and format fields."""
    argv = [ffprobe_bin, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(input_path)]
    code, stdout_raw, stderr_raw = _run_bounded(argv, timeout=timeout, as_bytes=as_bytes, fsize_bytes=MAX_OUTPUT_FSIZE_BYTES, register_process=register_process, cancel_event=cancel_event)
    if code != 0:
        detail = stderr_raw.decode("utf-8", errors="replace").strip() or f"ffprobe exit {code}"
        raise MediaProcessingError("invalid_media_file", detail)
    try:
        payload = json.loads(stdout_raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MediaProcessingError("invalid_media_file", "invalid ffprobe JSON output") from exc

    fmt = payload.get("format") or {}
    format_name = str(fmt.get("format_name") or "").strip().lower()
    format_tokens = frozenset(part.strip() for part in format_name.split(",") if part.strip())
    streams = payload.get("streams") or []

    video_stream: dict | None = None
    audio_stream: dict | None = None
    for stream in streams:
        codec_type = str(stream.get("codec_type") or "").lower()
        disposition = stream.get("disposition") or {}
        if codec_type == "video" and not disposition.get("attached_pic") and video_stream is None:
            video_stream = stream
        elif codec_type == "audio" and audio_stream is None:
            audio_stream = stream

    duration = _parse_positive_float(fmt.get("duration"))
    if duration is None and video_stream is not None:
        duration = _parse_positive_float(video_stream.get("duration"))
    if duration is None and audio_stream is not None:
        duration = _parse_positive_float(audio_stream.get("duration"))
    if duration is None:
        raise MediaProcessingError("invalid_media_file", "media duration is missing or zero")

    width = _parse_positive_int(video_stream.get("width")) if video_stream is not None else None
    height = _parse_positive_int(video_stream.get("height")) if video_stream is not None else None
    video_codec = str(video_stream.get("codec_name") or "").lower() or None if video_stream is not None else None
    audio_codec = str(audio_stream.get("codec_name") or "").lower() or None if audio_stream is not None else None

    return ProbeInfo(
        format_tokens=format_tokens,
        duration=duration,
        width=width,
        height=height,
        has_video=video_stream is not None,
        has_audio=audio_stream is not None,
        video_codec=video_codec,
        audio_codec=audio_codec,
    )


def _validate_input(kind: MediaKind, input_path: Path, probe: ProbeInfo) -> None:
    if kind == "video":
        if not (probe.format_tokens & _ALLOWED_VIDEO_FORMAT_TOKENS):
            raise MediaProcessingError("unsupported_media_type", "unsupported video container format")
        if not probe.has_video or probe.width is None or probe.height is None:
            raise MediaProcessingError("invalid_media_file", "missing valid video stream")
        if probe.video_codec not in _ALLOWED_VIDEO_CODECS:
            raise MediaProcessingError("unsupported_media_type", f"unsupported video codec: {probe.video_codec}")
        if probe.audio_codec is not None and not _is_allowed_audio_codec(probe.audio_codec):
            raise MediaProcessingError("unsupported_media_type", f"unsupported audio codec in video: {probe.audio_codec}")
        return

    if not (probe.format_tokens & _ALLOWED_AUDIO_FORMAT_TOKENS):
        raise MediaProcessingError("unsupported_media_type", "unsupported audio container format")
    if not probe.has_audio:
        raise MediaProcessingError("invalid_media_file", "missing valid audio stream")
    if probe.audio_codec is None or not _is_allowed_audio_codec(probe.audio_codec):
        raise MediaProcessingError("unsupported_media_type", f"unsupported audio codec: {probe.audio_codec}")


def _is_allowed_audio_codec(codec: str) -> bool:
    return codec in _ALLOWED_AUDIO_CODECS or codec.startswith("pcm_")


def _cleanup_temp(paths: tuple[Path, ...]) -> None:
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def process_media_job(
    *,
    job_dir: Path,
    kind: MediaKind,
    input_name: str,
    ffmpeg_bin: str = "ffmpeg",
    ffprobe_bin: str = "ffprobe",
    ffmpeg_timeout: float = DEFAULT_FFMPEG_TIMEOUT_SECONDS,
    ffprobe_timeout: float = DEFAULT_FFPROBE_TIMEOUT_SECONDS,
    as_bytes: int = DEFAULT_AS_LIMIT_BYTES,
    register_process: Callable[[subprocess.Popen[bytes] | None], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> TranscodeResult:
    """Validate and transcode one staged video or audio file into Mastodon-safe output."""
    input_path = job_dir / input_name
    if input_path.is_symlink() or not input_path.is_file():
        raise MediaProcessingError("invalid_media_file", "staged input file does not exist")

    ext = input_path.suffix.lower()
    allowed_exts = ALLOWED_VIDEO_EXTENSIONS if kind == "video" else ALLOWED_AUDIO_EXTENSIONS
    if ext not in allowed_exts:
        raise MediaProcessingError("unsupported_media_type", f"unsupported {kind} extension: {ext or '(none)'}")

    max_bytes = max_bytes_for_kind(kind)
    size = input_path.stat().st_size
    if size <= 0:
        raise MediaProcessingError("invalid_media_file", "uploaded file is empty")
    if size > max_bytes:
        raise MediaProcessingError("file_too_large", f"{kind} exceeds {max_bytes} byte limit")

    probe = probe_media(input_path, ffprobe_bin=ffprobe_bin, timeout=ffprobe_timeout, as_bytes=as_bytes, register_process=register_process, cancel_event=cancel_event)
    _validate_input(kind, input_path, probe)

    if kind == "video":
        return _transcode_video(job_dir=job_dir, input_path=input_path, probe=probe, ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin, ffmpeg_timeout=ffmpeg_timeout, ffprobe_timeout=ffprobe_timeout, as_bytes=as_bytes, register_process=register_process, cancel_event=cancel_event)
    return _transcode_audio(job_dir=job_dir, input_path=input_path, ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin, ffmpeg_timeout=ffmpeg_timeout, ffprobe_timeout=ffprobe_timeout, as_bytes=as_bytes, register_process=register_process, cancel_event=cancel_event)


def _transcode_video(
    *,
    job_dir: Path,
    input_path: Path,
    probe: ProbeInfo,
    ffmpeg_bin: str,
    ffprobe_bin: str,
    ffmpeg_timeout: float,
    ffprobe_timeout: float,
    as_bytes: int,
    register_process: Callable[[subprocess.Popen[bytes] | None], None] | None,
    cancel_event: threading.Event | None,
) -> TranscodeResult:
    tmp_out = job_dir / "output.tmp.mp4"
    tmp_poster = job_dir / "poster.tmp.jpg"
    final_out = job_dir / "output.mp4"
    final_poster = job_dir / "poster.jpg"
    _cleanup_temp((tmp_out, tmp_poster))

    vf_filter = "scale='min(1920,iw)':'min(1080,ih)':force_original_aspect_ratio=decrease,scale=trunc(iw/2)*2:trunc(ih/2)*2"
    argv = [ffmpeg_bin, "-y", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(input_path), "-map_metadata", "-1", "-sn", "-dn", "-vf", vf_filter, "-c:v", "libopenh264", "-b:v", "2000k", "-maxrate", "3000k", "-bufsize", "6000k", "-pix_fmt", "yuv420p"]
    if probe.has_audio:
        argv += ["-c:a", "aac", "-b:a", "128k", "-ac", "2"]
    else:
        argv += ["-an"]
    argv += ["-movflags", "+faststart", "-threads", "2", "-f", "mp4", str(tmp_out)]

    try:
        code, _stdout, stderr = _run_bounded(argv, timeout=ffmpeg_timeout, as_bytes=as_bytes, fsize_bytes=MAX_OUTPUT_FSIZE_BYTES, register_process=register_process, cancel_event=cancel_event)
        if code != 0 or not tmp_out.is_file() or tmp_out.stat().st_size <= 0:
            detail = stderr.decode("utf-8", errors="replace").strip() or f"ffmpeg exit {code}"
            raise MediaProcessingError("transcode_failed", detail)

        out_size = tmp_out.stat().st_size
        if out_size > VIDEO_MAX_BYTES:
            raise MediaProcessingError("file_too_large", "transcoded video exceeds 99 MiB limit")

        seek_sec = round(min(1.0, max(0.0, probe.duration * 0.1)), 3) if probe.duration >= 0.2 else 0.0
        poster_ok = _extract_poster(ffmpeg_bin=ffmpeg_bin, source_video=tmp_out, poster_path=tmp_poster, seek_sec=seek_sec, timeout=ffprobe_timeout, as_bytes=as_bytes, register_process=register_process, cancel_event=cancel_event)
        if not poster_ok and seek_sec > 0.0:
            poster_ok = _extract_poster(ffmpeg_bin=ffmpeg_bin, source_video=tmp_out, poster_path=tmp_poster, seek_sec=0.0, timeout=ffprobe_timeout, as_bytes=as_bytes, register_process=register_process, cancel_event=cancel_event)
        if not poster_ok:
            raise MediaProcessingError("transcode_failed", "failed to extract video poster frame")

        out_probe = probe_media(tmp_out, ffprobe_bin=ffprobe_bin, timeout=ffprobe_timeout, as_bytes=as_bytes, register_process=register_process, cancel_event=cancel_event)
        os.replace(tmp_out, final_out)
        os.replace(tmp_poster, final_poster)
        return TranscodeResult(
            output_name=final_out.name,
            poster_name=final_poster.name,
            media_type="video/mp4",
            byte_size=out_size,
            width=out_probe.width,
            height=out_probe.height,
            duration=round(out_probe.duration, 3),
        )
    except Exception:
        _cleanup_temp((tmp_out, tmp_poster))
        raise


def _extract_poster(
    *,
    ffmpeg_bin: str,
    source_video: Path,
    poster_path: Path,
    seek_sec: float,
    timeout: float,
    as_bytes: int,
    register_process: Callable[[subprocess.Popen[bytes] | None], None] | None,
    cancel_event: threading.Event | None,
) -> bool:
    argv = [ffmpeg_bin, "-y", "-nostdin", "-hide_banner", "-loglevel", "error", "-ss", f"{seek_sec:.3f}", "-i", str(source_video), "-frames:v", "1", "-q:v", "3", "-an", "-sn", "-dn", "-map_metadata", "-1", "-f", "image2", str(poster_path)]
    code, _stdout, _stderr = _run_bounded(argv, timeout=timeout, as_bytes=as_bytes, fsize_bytes=MAX_OUTPUT_FSIZE_BYTES, register_process=register_process, cancel_event=cancel_event)
    return code == 0 and poster_path.is_file() and poster_path.stat().st_size > 0


def _transcode_audio(
    *,
    job_dir: Path,
    input_path: Path,
    ffmpeg_bin: str,
    ffprobe_bin: str,
    ffmpeg_timeout: float,
    ffprobe_timeout: float,
    as_bytes: int,
    register_process: Callable[[subprocess.Popen[bytes] | None], None] | None,
    cancel_event: threading.Event | None,
) -> TranscodeResult:
    tmp_out = job_dir / "output.tmp.m4a"
    final_out = job_dir / "output.m4a"
    _cleanup_temp((tmp_out,))

    argv = [ffmpeg_bin, "-y", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(input_path), "-map_metadata", "-1", "-vn", "-sn", "-dn", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-threads", "2", "-f", "mp4", str(tmp_out)]
    try:
        code, _stdout, stderr = _run_bounded(argv, timeout=ffmpeg_timeout, as_bytes=as_bytes, fsize_bytes=MAX_OUTPUT_FSIZE_BYTES, register_process=register_process, cancel_event=cancel_event)
        if code != 0 or not tmp_out.is_file() or tmp_out.stat().st_size <= 0:
            detail = stderr.decode("utf-8", errors="replace").strip() or f"ffmpeg exit {code}"
            raise MediaProcessingError("transcode_failed", detail)

        out_size = tmp_out.stat().st_size
        if out_size > AUDIO_MAX_BYTES:
            raise MediaProcessingError("file_too_large", "transcoded audio exceeds 40 MiB limit")

        out_probe = probe_media(tmp_out, ffprobe_bin=ffprobe_bin, timeout=ffprobe_timeout, as_bytes=as_bytes, register_process=register_process, cancel_event=cancel_event)
        os.replace(tmp_out, final_out)
        return TranscodeResult(
            output_name=final_out.name,
            poster_name=None,
            media_type="audio/mp4",
            byte_size=out_size,
            width=None,
            height=None,
            duration=round(out_probe.duration, 3),
        )
    except Exception:
        _cleanup_temp((tmp_out,))
        raise
