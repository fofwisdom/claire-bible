"""Security review 2026-12-14, items FILE-1, FILE-3, SSRF-4, FILE-4.

- FILE-1: only the operator CLI reads a local file. A network entry point (HTTP API, API v1, Telegram classifier, plugin ``reroute``) treats a local path or a ``file://`` URL as a text note and never reads the file. The server reads only the inbound file that it kept itself, and a refetch goes only to an http(s) URL.
- FILE-3: each ZIP member of an ODT is read with a decompressed size limit.
- SSRF-4: yt-dlp reads only a URL that the shared HTTP guard allows, with a play time limit and a size limit.
- FILE-4: an animated image has a frame limit and frame pixel limits.
"""

from __future__ import annotations

import io
import struct
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image
from starlette.testclient import TestClient

from claire.core.config import Settings
from claire.federation import media_images
from claire.federation.media_images import ImageValidationError, process_uploaded_image
from claire.ingest.fetchers import video as video_mod
from claire.ingest.fetchers.base import FetchError, bound_fetch_settings
from claire.ingest.fetchers.captions import acquire_caption
from claire.ingest.fetchers.odt import extract_odt_bytes, is_odt_bytes
from claire.ingest.fetchers.zip_limits import MAX_ZIP_XML_MEMBER_BYTES
from claire.ingest.router import classify, fetch, kept_file_fetcher, local_file_path, require_http_source
from claire.store import db as dbm
from tests.auth_helpers import bearer_headers

SECRET = "SECRET-MARKER-7f3a9c"


@pytest.fixture
def secret_file(tmp_path: Path) -> Path:
    path = tmp_path / "server-secret.txt"
    path.write_text(f"{SECRET}\nGEMINI_API_KEY=do-not-leak\n", encoding="utf-8")
    return path


def _raw_text(settings: Settings, document_id: str) -> str:
    conn = dbm.connect_existing(settings.db_file, readonly=True)
    try:
        row = conn.execute("SELECT raw_text FROM documents WHERE id=?", (document_id,)).fetchone()
        return str(row["raw_text"] or "")
    finally:
        conn.close()


# --- FILE-1: router and classifier (interfaces of the entry points) ---


def test_router_and_classifier_never_read_a_local_file(secret_file: Path) -> None:
    from claire.plugin_sdk import reroute
    from claire.telegram.bot import classify_input

    for payload in (str(secret_file), f"file://{secret_file}", "/etc/hostname", "file:///etc/hostname"):
        assert classify(payload) == "text"
        assert classify_input(payload) == "text"
        doc = fetch(payload)
        assert doc.source_type == "text"
        assert doc.raw_text == payload
        assert SECRET not in doc.raw_text
        rerouted = reroute(payload)
        assert rerouted.raw_text == payload
    # Only the CLI helper finds the local path.
    assert local_file_path(str(secret_file)) == str(secret_file)
    assert local_file_path(f"file://{secret_file}") == str(secret_file)
    assert local_file_path("a plain note") is None


def test_refetch_needs_an_http_source() -> None:
    assert require_http_source(" https://example.com/a ") == "https://example.com/a"
    for stored in ("file:///etc/hostname", "/etc/hostname", "", None):
        with pytest.raises(FetchError, match="http"):
            require_http_source(stored)


def test_kept_file_fetcher_reads_only_inside_the_raw_folder(tmp_path: Path, secret_file: Path) -> None:
    data_dir = tmp_path / "data"
    kept = data_dir / "raw" / "files" / "7_note.md"
    kept.parent.mkdir(parents=True)
    kept.write_text("# Kept note\n\nBody of the kept note.", encoding="utf-8")
    doc = kept_file_fetcher(data_dir, str(kept))(str(kept), full_content=True)
    assert "Body of the kept note." in doc.raw_text
    with pytest.raises(FetchError, match="raw folder"):
        kept_file_fetcher(data_dir, str(secret_file))(str(secret_file))
    with pytest.raises(FetchError, match="not the kept inbound file"):
        kept_file_fetcher(data_dir, str(kept))(str(secret_file))


# --- FILE-1: HTTP API (Starlette TestClient) ---


@pytest.fixture
def app_env(tmp_path: Path):
    from claire.api.server import create_app

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (tmp_path / "vault").mkdir(parents=True, exist_ok=True)
    settings = Settings(CLAIRE_DB_PATH=str(data_dir / "claire.db"), CLAIRE_PROVIDER="mock", CLAIRE_ENVIRONMENT="development", CLAIRE_FQDN="127.0.0.1:8765")
    with TestClient(create_app(settings=settings), base_url=settings.public_url) as client:
        yield client, settings


def test_api_ingest_of_a_local_path_does_not_read_the_file(app_env, secret_file: Path) -> None:
    client, settings = app_env
    owner = bearer_headers(settings, scope="owner")
    for payload in (str(secret_file), f"file://{secret_file}", "/etc/hostname", "file:///etc/hostname"):
        resp = client.post("/ingest", json={"payload": payload, "extraction_mode": "client", "renditions": []}, headers=owner)
        assert resp.status_code == 200, resp.text
        assert SECRET not in resp.text
        raw = _raw_text(settings, resp.json()["document_id"])
        assert raw == payload
        assert SECRET not in raw

    v1 = client.post("/api/v1/kbs/personal/ingest", json={"payload": f"file://{secret_file}", "extraction_mode": "client", "renditions": []}, headers=owner)
    assert v1.status_code == 200, v1.text
    assert SECRET not in v1.text
    assert SECRET not in _raw_text(settings, v1.json()["document_id"])


# --- FILE-1: IngestService (kept inbound file, replay, refresh) ---


@pytest.fixture
def service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from claire.ingest.service import IngestService

    monkeypatch.setenv("CLAIRE_DB_PATH", str(tmp_path / "svc" / "claire.db"))
    monkeypatch.setenv("CLAIRE_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("CLAIRE_PROVIDER", "mock")
    (tmp_path / "svc").mkdir()
    return IngestService(Settings())


def test_service_reads_only_the_kept_inbound_file(service, tmp_path: Path, secret_file: Path) -> None:
    upload = tmp_path / "upload.md"
    upload.write_text("# Telegram note\n\nThe text of the uploaded note.", encoding="utf-8")
    kept = service.save_inbound_file(41, upload, "upload.md")
    rep = service.ingest(kept, source="telegram", inbox_kind="document", file_ref=kept, file_name="upload.md", extraction_mode="client")
    assert rep.error is None, rep.error
    assert "The text of the uploaded note." in _raw_text(service.s, rep.document_id)

    # A file_ref outside data_dir/raw is not read.
    outside = service.ingest(str(secret_file), source="replay-failed", inbox_kind="document", file_ref=str(secret_file), extraction_mode="client")
    assert outside.error and "raw folder" in outside.error
    # A replay of a "file" row with no kept copy (a local file of the CLI) does not read the path again.
    replay = service.ingest(str(secret_file), source="replay-failed", inbox_kind="file", extraction_mode="client")
    assert replay.error and "keeps no copy" in replay.error
    # The same path from a network entry point is a text note.
    note = service.ingest(str(secret_file), source="api", extraction_mode="client")
    assert note.error is None, note.error
    assert _raw_text(service.s, note.document_id) == str(secret_file)

    # A refresh with a stored file:// source does not read the file.
    refreshed = service.refresh_document(note.document_id, f"file://{secret_file}")
    assert refreshed["status"] == "error" and "http" in refreshed["error"]
    assert SECRET not in _raw_text(service.s, note.document_id)


# --- FILE-1: the CLI still reads a local file ---


def test_cli_ingest_reads_a_local_file(service, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from claire.cli import build_parser, cmd_ingest

    local = tmp_path / "operator-notes.md"
    local.write_text("# Operator notes\n\nThe operator ingests this local file from the host.", encoding="utf-8")
    monkeypatch.setattr("claire.cli.get_effective_settings", lambda args, doc_target=None: (service.s, None))
    rc = cmd_ingest(build_parser().parse_args(["ingest", "--extraction-mode", "client", "--no-expand", str(local)]))
    assert rc == 0, capsys.readouterr().out
    conn = dbm.connect_existing(service.s.db_file, readonly=True)
    try:
        rows = conn.execute("SELECT d.raw_text, i.kind FROM documents d JOIN raw_inbox i ON i.document_id = d.id WHERE i.payload = ?", (str(local),)).fetchall()
    finally:
        conn.close()
    assert len(rows) == 1
    assert "The operator ingests this local file from the host." in rows[0]["raw_text"]
    assert rows[0]["kind"] == "file"


# --- FILE-3: ODT zip bomb ---


def _odt(content_xml: bytes, *, mimetype: bytes = b"application/vnd.oasis.opendocument.text") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(zipfile.ZipInfo("mimetype"), mimetype, compress_type=zipfile.ZIP_STORED)
        zf.writestr("content.xml", content_xml, compress_type=zipfile.ZIP_DEFLATED)
    return buf.getvalue()


def test_odt_member_read_stops_at_the_limit() -> None:
    bomb = _odt(b"<a>" + b" " * (MAX_ZIP_XML_MEMBER_BYTES + 1) + b"</a>")
    assert len(bomb) < 200_000  # a small archive that expands past the limit
    result = extract_odt_bytes(bomb)
    assert result[4] is not None and "exceeds" in result[4] and str(MAX_ZIP_XML_MEMBER_BYTES) in result[4]

    small = _odt(b"<a>" + b" " * 4096 + b"</a>")
    limited = extract_odt_bytes(small, max_xml_bytes=1024)
    assert limited[4] is not None and "exceeds" in limited[4]


def test_is_odt_bytes_does_not_expand_a_large_mimetype_member() -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", b"x" * (5 * 1024 * 1024), compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("other.xml", b"<a/>")
    assert is_odt_bytes(buf.getvalue()) is False


# --- SSRF-4: yt-dlp guard and limits (mock yt-dlp, no network) ---


def _video_settings(tmp_path: Path, *, max_duration_sec: int = 14400, max_download_bytes: int = 1073741824) -> Settings:
    return Settings(
        _env_file=None,
        CLAIRE_DB_PATH=str(tmp_path / "video" / "claire.db"),
        enable_video_transcription=True,
        ytdlp_extractor_args="",
        preferred_languages="en",
        allow_private_networks=False,
        private_network_allowlist="",
        video_max_duration_sec=max_duration_sec,
        video_max_download_bytes=max_download_bytes,
    )


class _NeverYDL:
    def __init__(self, _options: dict[str, Any]) -> None:
        raise AssertionError("yt-dlp must not run for a refused URL")


def test_fetch_video_refuses_a_private_or_local_url_before_ytdlp(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setitem(sys.modules, "yt_dlp", SimpleNamespace(YoutubeDL=_NeverYDL))
    for url in ("http://127.0.0.1/stream.mp4", "http://169.254.169.254/latest/meta.mp4", "file:///etc/hostname.mp4"):
        with pytest.raises(FetchError):
            video_mod.fetch_video(url, settings=_video_settings(tmp_path))


def _fake_guard(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A guard without DNS: hosts under ``internal.test`` are private."""
    seen: list[str] = []

    def _check(url: str, *, allow_private: bool, allowlist: Any) -> None:
        seen.append(url)
        from urllib.parse import urlsplit

        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            raise FetchError(f"SSRF policy violation: scheme {parts.scheme!r} is not allowed")
        if (parts.hostname or "").endswith("internal.test") and not allow_private:
            raise FetchError("SSRF policy violation: private address")

    monkeypatch.setattr("claire.ingest.fetchers.http.check_url_safety", _check)
    return seen


def _stt_must_not_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("claire.ingest.fetchers.video.find_ffmpeg_executable", lambda _name: "/usr/bin/ffmpeg")
    monkeypatch.setattr("claire.ingest.fetchers.video.get_transcript_provider", lambda *_a, **_k: pytest.fail("STT must not run"))


def test_fetch_video_skips_a_download_longer_than_the_limit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _fake_guard(monkeypatch)
    _stt_must_not_run(monkeypatch)

    class LongYDL:
        def __init__(self, options: dict[str, Any]) -> None:
            assert options.get("skip_download") is True, "only the metadata call may construct yt-dlp"

        def __enter__(self):
            return self

        def __exit__(self, *_args: Any) -> bool:
            return False

        def extract_info(self, _url: str, download: bool = False) -> dict[str, Any]:
            return {"title": "Long talk", "duration": 7200}

    monkeypatch.setitem(sys.modules, "yt_dlp", SimpleNamespace(YoutubeDL=LongYDL))
    doc = video_mod.fetch_video("https://video.example.test/talk.mp4", settings=_video_settings(tmp_path, max_duration_sec=3600))
    assert "CLAIRE_VIDEO_MAX_DURATION_SEC" in str(doc.meta["stt_error"])
    assert doc.meta["has_transcript"] is False


def test_fetch_video_download_has_size_limit_and_format_guard(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _fake_guard(monkeypatch)
    _stt_must_not_run(monkeypatch)
    downloads: list[dict[str, Any]] = []

    class GrowingYDL:
        def __init__(self, options: dict[str, Any]) -> None:
            self.options = options

        def __enter__(self):
            return self

        def __exit__(self, *_args: Any) -> bool:
            return False

        def extract_info(self, _url: str, download: bool = False) -> dict[str, Any]:
            return {"title": "Talk", "duration": 60}

        def download(self, _urls: list[str]) -> None:
            downloads.append(self.options)
            # The filter refuses a format URL on a private host, and a download that grows past the limit stops.
            assert self.options["match_filter"]({"duration": 60, "formats": [{"url": "https://cdn.internal.test/a.m4a"}]}) is not None
            for hook in self.options["progress_hooks"]:
                hook({"status": "downloading", "downloaded_bytes": self.options["max_filesize"] + 1})

    monkeypatch.setitem(sys.modules, "yt_dlp", SimpleNamespace(YoutubeDL=GrowingYDL))
    settings = _video_settings(tmp_path, max_download_bytes=4096)
    doc = video_mod.fetch_video("https://video.example.test/talk.mp4", settings=settings)
    assert len(downloads) == 1, "a refused download must not try the fallback format"
    options = downloads[0]
    assert options["max_filesize"] == 4096
    assert options["noplaylist"] is True and options["playlistend"] == 1
    assert "media download refused" in str(doc.meta["stt_error"])


def test_media_download_limits_match_filter(tmp_path: Path) -> None:
    limits = video_mod._MediaDownloadLimits(_video_settings(tmp_path, max_duration_sec=100))
    assert limits.match_filter({"duration": 50}, incomplete=True) is None
    assert limits.match_filter({"duration": 101}) is not None
    assert video_mod._MediaDownloadLimits(_video_settings(tmp_path)).match_filter({"is_live": True}) is not None


def test_caption_track_on_a_private_address_is_not_downloaded(tmp_path: Path) -> None:
    class NoDownloadYDL:
        def dl(self, *_args: Any, **_kwargs: Any) -> None:
            raise AssertionError("yt-dlp must not download a refused caption URL")

    info = {"subtitles": {"en": [{"url": "http://127.0.0.1:9/captions.vtt", "ext": "vtt"}]}}
    with bound_fetch_settings(_video_settings(tmp_path)):
        result = acquire_caption(info, ["en"], NoDownloadYDL())
    assert result.status == "download_failed"


# --- FILE-4: animated image bombs ---


def _gif_bomb(width: int, height: int, frames: int) -> bytes:
    """A GIF with a large logical screen and ``frames`` frames of one pixel each: a few hundred bytes."""
    out = bytearray(b"GIF89a")
    out += struct.pack("<HHBBB", width, height, 0x80, 0, 0)
    out += b"\x00\x00\x00\xff\xff\xff"
    out += b"!\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00"
    for i in range(frames):
        out += b"!\xf9\x04\x00\x0a\x00\x00\x00"
        out += b"," + struct.pack("<HHHHB", i % width, 0, 1, 1, 0)
        out += b"\x02\x02\x44\x01\x00"
    out += b";"
    return bytes(out)


def test_gif_frame_bomb_is_refused_before_the_frames_are_decoded() -> None:
    bomb = _gif_bomb(4000, 4000, 7)  # 7 frames x 16,000,000 canvas pixels > MAX_ANIMATED_INPUT_PIXELS
    assert len(bomb) < 1024
    with pytest.raises(ImageValidationError, match="frame pixel limit") as exc:
        process_uploaded_image(bomb, purpose="note")
    assert exc.value.code == "invalid_image"


def _small_animation(frames: int, size: int = 16) -> bytes:
    images = [Image.new("RGB", (size, size), (i * 20 % 256, 0, 0)) for i in range(frames)]
    buf = io.BytesIO()
    images[0].save(buf, format="GIF", save_all=True, append_images=images[1:], duration=50, loop=0)
    return buf.getvalue()


def test_animation_frame_count_and_output_pixel_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    ok = process_uploaded_image(_small_animation(3), purpose="note")
    assert ok.media_type == "image/gif" and (ok.width, ok.height) == (16, 16)

    monkeypatch.setattr(media_images, "MAX_ANIMATED_FRAMES", 4)
    with pytest.raises(ImageValidationError, match="too many frames"):
        process_uploaded_image(_small_animation(5), purpose="note")

    monkeypatch.setattr(media_images, "MAX_ANIMATED_FRAMES", 500)
    monkeypatch.setattr(media_images, "MAX_ANIMATED_OUTPUT_PIXELS", 16 * 16 * 2)
    with pytest.raises(ImageValidationError, match="output pixel limit"):
        process_uploaded_image(_small_animation(3), purpose="note")
