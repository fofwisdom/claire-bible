"""Unit and I/O tests for the standalone media processing daemon."""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from claire.api.federation_internal import AUDIENCE_BOT_API, AUDIENCE_FEDERATION_API, AUDIENCE_FEDIFY_INTERNAL, AUDIENCE_MEDIA_DAEMON, NONCE_HEADER, signed_headers
from sidecar.media.auth import NonceCache, load_service_key, verify_request
from sidecar.media.log_setup import configure_logging
from sidecar.media.server import create_server
from sidecar.media.transcode import AUDIO_MAX_BYTES, VIDEO_MAX_BYTES, MediaProcessingError, TranscodeResult, process_media_job


_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _request_json(url: str, *, method: str = "GET", headers: dict[str, str] | None = None, body: bytes | None = None) -> tuple[int, dict]:
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    try:
        with _DIRECT_OPENER.open(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _signed_headers(key: bytes, method: str, target: str, body: bytes = b"", *, ts: str | None = None, audience: str = AUDIENCE_MEDIA_DAEMON) -> dict[str, str]:
    return {**signed_headers(key, method, target, body, audience=audience, now=None if ts is None else float(ts)), "Content-Type": "application/json"}


def test_hmac_auth_matches_claire_federation_internal_signer(tmp_path: Path) -> None:
    key_path = tmp_path / "media_service.key"
    raw_key = secrets.token_bytes(32)
    key_path.write_bytes(raw_key)
    loaded = load_service_key(key_path)
    assert loaded == raw_key

    now = 1_760_000_000.0
    body = b'{"job_id":"job1","kind":"video","input_name":"clip.mp4"}'
    headers = _signed_headers(loaded, "POST", "/jobs", body, ts=str(int(now)))
    assert not verify_request(loaded, method="POST", target="/jobs", headers=headers, body=body + b" ", nonces=NonceCache(), now=now)
    assert not verify_request(loaded, method="POST", target="/jobs", headers=headers, body=body, nonces=NonceCache(), now=now + 120.0)
    nonces = NonceCache()
    assert verify_request(loaded, method="POST", target="/jobs", headers=headers, body=body, nonces=nonces, now=now)
    # The same request again is a replay.
    assert not verify_request(loaded, method="POST", target="/jobs", headers=headers, body=body, nonces=nonces, now=now + 1.0)
    # A request without a nonce is refused.
    without = {name: value for name, value in headers.items() if name != NONCE_HEADER}
    assert not verify_request(loaded, method="POST", target="/jobs", headers=without, body=body, nonces=NonceCache(), now=now)


def test_media_daemon_refuses_requests_signed_for_other_channels_or_with_other_keys(tmp_path: Path) -> None:
    media_key = secrets.token_bytes(32)
    federation_key = secrets.token_bytes(32)
    now = 1_760_000_000.0
    body = b'{"job_id":"job1","kind":"video","input_name":"clip.mp4"}'
    for audience in (AUDIENCE_FEDERATION_API, AUDIENCE_FEDIFY_INTERNAL, AUDIENCE_BOT_API):
        headers = _signed_headers(media_key, "POST", "/jobs", body, ts=str(int(now)), audience=audience)
        assert not verify_request(media_key, method="POST", target="/jobs", headers=headers, body=body, nonces=NonceCache(), now=now)
    # The key of the internal federation API does not open the media daemon.
    headers = _signed_headers(federation_key, "POST", "/jobs", body, ts=str(int(now)))
    assert not verify_request(media_key, method="POST", target="/jobs", headers=headers, body=body, nonces=NonceCache(), now=now)


def test_media_nonce_cache_forgets_stale_nonces_and_refuses_when_full() -> None:
    cache = NonceCache(max_age_seconds=60, capacity=1)
    assert cache.accept("a" * 32, 1000, 1000.0) == "accepted"
    assert cache.accept("a" * 32, 1000, 1060.0) == "replayed"
    assert cache.accept("b" * 32, 1000, 1000.0) == "full"
    assert cache.accept("b" * 32, 1061, 1061.0) == "accepted"


def test_media_daemon_http_lifecycle_and_security_guards(tmp_path: Path) -> None:
    staging = tmp_path / "staging"
    staging.mkdir()
    log_path = tmp_path / "logs" / "media.log"
    key = secrets.token_bytes(32)
    logger = configure_logging("media.daemon.test", log_file=str(log_path))

    def fake_processor(*, job_dir: Path, kind: str, input_name: str, **_kwargs) -> TranscodeResult:
        if input_name == "bad.mp4":
            raise MediaProcessingError("invalid_media_file", "corrupt stream")
        (job_dir / "output.mp4").write_bytes(b"mp4data")
        if kind == "video":
            (job_dir / "poster.jpg").write_bytes(b"jpgdata")
            return TranscodeResult(output_name="output.mp4", poster_name="poster.jpg", media_type="video/mp4", byte_size=7, width=640, height=360, duration=4.25)
        return TranscodeResult(output_name="output.m4a", poster_name=None, media_type="audio/mp4", byte_size=7, width=None, height=None, duration=8.5)

    server = create_server(host="127.0.0.1", port=0, staging_dir=staging, service_key=key, logger=logger, processor=fake_processor)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        status, health = _request_json(f"{base}/healthz")
        assert status == 200 and health == {"ok": True}

        unauth_status, unauth_body = _request_json(f"{base}/jobs/job1")
        assert unauth_status == 401 and unauth_body == {"error": "unauthorized"}

        job_dir = staging / "job1"
        job_dir.mkdir()
        (job_dir / "clip.mp4").write_bytes(b"raw")

        # Reject path traversal on job_id and input_name.
        bad_body = json.dumps({"job_id": "../etc", "kind": "video", "input_name": "clip.mp4"}).encode("utf-8")
        st_bad, _ = _request_json(f"{base}/jobs", method="POST", headers=_signed_headers(key, "POST", "/jobs", bad_body), body=bad_body)
        assert st_bad == 400

        # Submit valid video job and poll until ready.
        req_body = json.dumps({"job_id": "job1", "kind": "video", "input_name": "clip.mp4"}).encode("utf-8")
        st_post, post_json = _request_json(f"{base}/jobs", method="POST", headers=_signed_headers(key, "POST", "/jobs", req_body), body=req_body)
        assert st_post == 202 and post_json == {"job_id": "job1", "status": "queued"}

        # The same signed request again is a replay and is refused.
        replay_headers = _signed_headers(key, "GET", "/jobs/job1")
        assert _request_json(f"{base}/jobs/job1", headers=replay_headers)[0] == 200
        assert _request_json(f"{base}/jobs/job1", headers=replay_headers) == (401, {"error": "unauthorized"})

        job_state: dict = {}
        for _ in range(40):
            st_get, job_state = _request_json(f"{base}/jobs/job1", headers=_signed_headers(key, "GET", "/jobs/job1"))
            assert st_get == 200
            if job_state["status"] in {"ready", "failed"}:
                break
            time.sleep(0.02)
        assert job_state == {
            "job_id": "job1",
            "status": "ready",
            "output_name": "output.mp4",
            "poster_name": "poster.jpg",
            "media_type": "video/mp4",
            "byte_size": 7,
            "width": 640,
            "height": 360,
            "duration": 4.25,
            "error": None,
        }

        # Failed job reports structured error code.
        fail_dir = staging / "job_fail"
        fail_dir.mkdir()
        (fail_dir / "bad.mp4").write_bytes(b"corrupt")
        fail_body = json.dumps({"job_id": "job_fail", "kind": "video", "input_name": "bad.mp4"}).encode("utf-8")
        st_fail, _ = _request_json(f"{base}/jobs", method="POST", headers=_signed_headers(key, "POST", "/jobs", fail_body), body=fail_body)
        assert st_fail == 202
        fail_state: dict = {}
        for _ in range(40):
            _, fail_state = _request_json(f"{base}/jobs/job_fail", headers=_signed_headers(key, "GET", "/jobs/job_fail"))
            if fail_state["status"] == "failed":
                break
            time.sleep(0.02)
        assert fail_state["status"] == "failed" and fail_state["error"] == "invalid_media_file"

        # Delete cleans up job state.
        st_del, del_json = _request_json(f"{base}/jobs/job1", method="DELETE", headers=_signed_headers(key, "DELETE", "/jobs/job1"))
        assert st_del == 200 and del_json == {"deleted": True}
        st_missing, _ = _request_json(f"{base}/jobs/job1", headers=_signed_headers(key, "GET", "/jobs/job1"))
        assert st_missing == 404
    finally:
        server.shutdown()
        server.registry.shutdown()
        server.server_close()
        thread.join(timeout=2)
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()

    assert log_path.is_file()
    log_text = log_path.read_text(encoding="utf-8")
    assert "queued media job id=job1" in log_text and "media job ready id=job1" in log_text


def test_transcode_validation_rejects_oversized_empty_and_bad_extensions(tmp_path: Path) -> None:
    job_dir = tmp_path / "j"
    job_dir.mkdir()

    empty = job_dir / "empty.mp4"
    empty.write_bytes(b"")
    with pytest.raises(MediaProcessingError) as exc_empty:
        process_media_job(job_dir=job_dir, kind="video", input_name="empty.mp4")
    assert exc_empty.value.code == "invalid_media_file"

    bad_ext = job_dir / "video.avi"
    bad_ext.write_bytes(b"data")
    with pytest.raises(MediaProcessingError) as exc_ext:
        process_media_job(job_dir=job_dir, kind="video", input_name="video.avi")
    assert exc_ext.value.code == "unsupported_media_type"

    big_video = job_dir / "big.mp4"
    with big_video.open("wb") as handle:
        handle.truncate(VIDEO_MAX_BYTES + 1)
    with pytest.raises(MediaProcessingError) as exc_big_v:
        process_media_job(job_dir=job_dir, kind="video", input_name="big.mp4")
    assert exc_big_v.value.code == "file_too_large"

    big_audio = job_dir / "big.mp3"
    with big_audio.open("wb") as handle:
        handle.truncate(AUDIO_MAX_BYTES + 1)
    with pytest.raises(MediaProcessingError) as exc_big_a:
        process_media_job(job_dir=job_dir, kind="audio", input_name="big.mp3")
    assert exc_big_a.value.code == "file_too_large"


def test_transcode_invokes_openh264_faststart_and_maps_timeouts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    job_dir = tmp_path / "job_cmd"
    job_dir.mkdir()
    src = job_dir / "in.mov"
    src.write_bytes(b"fake-mov-data")

    calls: list[list[str]] = []

    def fake_run(argv: list[str], **_kwargs) -> tuple[int, bytes, bytes]:
        calls.append(argv)
        if argv[0] == "ffprobe":
            return 0, json.dumps({"format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": "5.0"}, "streams": [{"codec_type": "video", "codec_name": "h264", "width": 1280, "height": 720}, {"codec_type": "audio", "codec_name": "aac"}]}).encode("utf-8"), b""
        out_path = Path(argv[-1])
        out_path.write_bytes(b"encoded-bytes")
        return 0, b"", b""

    monkeypatch.setattr("sidecar.media.transcode._run_bounded", fake_run)
    result = process_media_job(job_dir=job_dir, kind="video", input_name="in.mov")
    assert result.output_name == "output.mp4"
    assert result.poster_name == "poster.jpg"
    assert result.media_type == "video/mp4"
    assert (job_dir / "output.mp4").is_file() and (job_dir / "poster.jpg").is_file()

    transcode_cmd = calls[1]
    assert "libopenh264" in transcode_cmd
    assert "libx264" not in transcode_cmd
    assert "+faststart" in transcode_cmd

    def timeout_run(argv: list[str], **_kwargs) -> tuple[int, bytes, bytes]:
        if argv[0] == "ffprobe":
            return 0, json.dumps({"format": {"format_name": "mp3", "duration": "3.0"}, "streams": [{"codec_type": "audio", "codec_name": "mp3"}]}).encode("utf-8"), b""
        raise MediaProcessingError("media_processing_timeout", "timed out")

    audio_src = job_dir / "in.mp3"
    audio_src.write_bytes(b"fake-mp3")
    monkeypatch.setattr("sidecar.media.transcode._run_bounded", timeout_run)
    with pytest.raises(MediaProcessingError) as exc_to:
        process_media_job(job_dir=job_dir, kind="audio", input_name="in.mp3")
    assert exc_to.value.code == "media_processing_timeout"
    assert not (job_dir / "output.tmp.m4a").exists()
