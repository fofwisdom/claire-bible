"""CC 우선 비디오 적재의 언어 선택·다운로드·STT 차단 회귀 테스트."""

from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from claire.core.config import Settings
from claire.ingest.fetchers import http as http_mod
from claire.ingest.fetchers.base import FetchError
from claire.ingest.fetchers.captions import (
    acquire_caption,
    normalize_language_tag,
    select_caption_candidates,
)
from claire.ingest.fetchers.video import fetch_video


@pytest.fixture(autouse=True)
def _media_guard_without_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    """The media URL guard (``video.check_media_url``) resolves host names. These tests use fake hosts and no network: the guard has its own tests in ``tests/test_ingest_local_file_and_media_limits.py``."""
    monkeypatch.setattr("claire.ingest.fetchers.http.check_url_safety", lambda *_args, **_kwargs: None)


VALID_VTT = """WEBVTT

00:03.160 --> 00:07.140
Welcome to the VMware Cloud Foundation session.

00:08.120 --> 00:11.420
This caption is provided by the publisher.
"""



def test_language_normalization_and_direct_https_manual_caption_selection():
    info = {
        "subtitles": {
            "en-US": [
                {
                    "url": "http://cdn.example/captions/rendition.m3u8?token=same",
                    "ext": "vtt",
                    "protocol": "m3u8_native",
                },
                {
                    "url": "http://cdn.example/captions/text.vtt?token=same",
                    "ext": "vtt",
                },
                {
                    "url": "https://cdn.example/captions/text.vtt?token=same",
                    "ext": "vtt",
                },
            ]
        },
        "automatic_captions": {
            "en-US": [{"data": VALID_VTT, "ext": "vtt"}],
        },
    }

    candidates = select_caption_candidates(info, ["ko", "en"])

    assert normalize_language_tag("EN_us") == "en-us"
    assert candidates[0].language == "en-US"
    assert candidates[0].source == "manual_caption"
    assert candidates[0].track["url"].startswith("https://")
    assert sum("text.vtt" in str(c.track.get("url")) for c in candidates) == 1


def test_creator_manual_caption_precedes_automatic_caption():
    info = {
        "subtitles": {"en-US": [{"data": VALID_VTT, "ext": "vtt"}]},
        "automatic_captions": {
            "ko-KR": [{"data": VALID_VTT.replace("Welcome", "환영합니다"), "ext": "vtt"}]
        },
    }

    candidates = select_caption_candidates(info, ["ko", "en"])

    assert candidates[0].language == "en-US"
    assert candidates[0].source == "manual_caption"
    assert candidates[1].language == "ko-KR"
    assert candidates[1].source == "automatic_caption"


def test_inline_caption_is_used_without_downloader():
    ydl = Mock()
    info = {"subtitles": {"en-US": [{"data": VALID_VTT, "ext": "vtt"}]}}

    result = acquire_caption(info, ["en"], ydl)

    assert result.status == "available"
    assert result.source == "manual_caption"
    assert result.language == "en-US"
    assert result.content_hash
    ydl.dl.assert_not_called()


def _mock_guarded_caption_client(monkeypatch: pytest.MonkeyPatch, handler) -> None:
    real_guarded = http_mod.guarded_client
    monkeypatch.setattr(
        http_mod,
        "guarded_client",
        lambda **kw: real_guarded(transport=httpx.MockTransport(handler), **kw),
    )


def test_url_caption_uses_guarded_client_and_parent_headers(monkeypatch):
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        return httpx.Response(200, content=VALID_VTT.encode("utf-8"))

    _mock_guarded_caption_client(monkeypatch, handler)
    ydl = Mock()

    info = {
        "http_headers": {"Referer": "https://video.example/"},
        "subtitles": {
            "en-US": [
                {
                    "url": "https://cdn.example/text.vtt?fastly_token=secret",
                    "ext": "vtt",
                }
            ]
        },
    }

    result = acquire_caption(info, ["en"], ydl)

    assert result.status == "available"
    assert result.text.startswith("WEBVTT")
    assert captured["url"] == "https://cdn.example/text.vtt?fastly_token=secret"
    assert captured["headers"]["referer"] == "https://video.example/"
    ydl.dl.assert_not_called()


def test_caption_download_failure_exposes_only_error_type(monkeypatch):
    def handler(_request: httpx.Request) -> httpx.Response:
        raise RuntimeError("https://cdn.example/text.vtt?fastly_token=do-not-store")

    _mock_guarded_caption_client(monkeypatch, handler)

    info = {
        "subtitles": {
            "en-US": [
                {
                    "url": "https://cdn.example/text.vtt?fastly_token=do-not-store",
                    "ext": "vtt",
                }
            ]
        }
    }

    result = acquire_caption(info, ["en"], Mock())

    assert result.status == "download_failed"
    assert result.error == "RuntimeError"
    assert "fastly_token" not in (result.error or "")


def test_downloaded_invalid_caption_remains_an_stt_fallback(monkeypatch):
    def handler(_request: httpx.Request) -> httpx.Response:
        raise TimeoutError("signed URL must not escape")

    _mock_guarded_caption_client(monkeypatch, handler)

    info = {
        "subtitles": {
            "en-US": [
                {"data": "WEBVTT\n\nthumbnail.jpg#xywh=0,0,160,90", "ext": "vtt"},
                {"url": "https://cdn.example/caption.vtt?token=secret", "ext": "vtt"},
            ]
        }
    }

    result = acquire_caption(info, ["en"], Mock())

    assert result.status == "invalid"
    assert result.error is None


def test_fetch_video_uses_url_caption_and_never_enters_stt(monkeypatch):
    class FakeYDL:
        def __init__(self, _options):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def extract_info(self, _url, download=False):
            assert download is False
            return {
                "title": "Captioned session",
                "duration": 2475.0,
                "subtitles": {
                    "en-US": [
                        {
                            "url": "https://cdn.example/text.vtt?fastly_token=secret",
                            "ext": "vtt",
                        }
                    ]
                },
            }

        def dl(self, *_args, **_kwargs):
            raise AssertionError("ydl.dl must not be called")

    _mock_guarded_caption_client(monkeypatch, lambda _req: httpx.Response(200, content=VALID_VTT.encode("utf-8")))
    monkeypatch.setitem(sys.modules, "yt_dlp", SimpleNamespace(YoutubeDL=FakeYDL))
    stt_provider = Mock(side_effect=AssertionError("STT must not run when CC is available"))
    ffmpeg_lookup = Mock(side_effect=AssertionError("ffmpeg must not be inspected when CC is available"))
    monkeypatch.setattr("claire.ingest.fetchers.video.get_transcript_provider", stt_provider)
    monkeypatch.setattr("claire.ingest.fetchers.video.find_ffmpeg_executable", ffmpeg_lookup)

    settings = Settings(
        _env_file=None,
        enable_video_transcription=True,
        ytdlp_extractor_args="",
        preferred_languages="ko",
    )
    doc = fetch_video(
        "https://www.vmware.com/explore/video/6403820644112",
        settings=settings,
    )

    assert doc.meta["has_transcript"] is True
    assert doc.meta["is_stt"] is False
    assert doc.meta["transcript_source"] == "manual_caption"
    assert doc.meta["caption_status"] == "available"
    assert doc.meta["caption_language"] == "en-US"
    assert "fastly_token" not in str(doc.meta)
    assert VALID_VTT.strip() in doc.raw_text
    stt_provider.assert_not_called()
    ffmpeg_lookup.assert_not_called()


def test_fetch_video_does_not_hide_advertised_caption_download_failure(monkeypatch):
    class FailingYDL:
        def __init__(self, _options):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def extract_info(self, _url, download=False):
            return {
                "title": "Captioned session",
                "subtitles": {
                    "en-US": [
                        {
                            "url": "https://cdn.example/text.vtt?fastly_token=secret",
                            "ext": "vtt",
                        }
                    ]
                },
            }

    def handler(_request: httpx.Request) -> httpx.Response:
        raise TimeoutError("https://cdn.example/text.vtt?fastly_token=secret")

    _mock_guarded_caption_client(monkeypatch, handler)
    monkeypatch.setitem(sys.modules, "yt_dlp", SimpleNamespace(YoutubeDL=FailingYDL))
    stt_provider = Mock(side_effect=AssertionError("caption failure must remain recoverable"))
    monkeypatch.setattr("claire.ingest.fetchers.video.get_transcript_provider", stt_provider)
    settings = Settings(
        _env_file=None,
        enable_video_transcription=True,
        ytdlp_extractor_args="",
        preferred_languages="en",
    )

    with pytest.raises(FetchError) as exc_info:
        fetch_video("https://www.vmware.com/explore/video/6403820644112", settings=settings)

    assert "TimeoutError" in str(exc_info.value)
    assert "fastly_token" not in str(exc_info.value)
    stt_provider.assert_not_called()
