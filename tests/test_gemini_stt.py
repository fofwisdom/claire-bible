"""Gemini STT 프로바이더 (gemini-3.5-transcribe) 및 청킹/예산 단위 테스트."""

import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from claire.core.config import Settings, get_settings
from claire.extract.transcript.base import TranscriptResult, TranscriptSegment
from claire.extract.transcript.factory import get_transcript_provider
from claire.extract.transcript.gemini_stt import (
    GeminiTranscriptProvider,
    get_audio_duration_sec,
    parse_raw_transcript_lines,
    split_audio_into_chunks,
)
from claire.ingest.fetchers.video import fetch_video, is_valid_speech_vtt
from claire.ontology.base import Document
from google.genai import types


def test_parse_raw_transcript_lines_with_offset():
    raw = """[00:05] 안녕하세요 VMware Explore 세션입니다.
[01:10] VCF 9.1 최적화 아키텍처를 설명합니다.
[02:30] GPU 리소스 소비를 줄이는 방안입니다."""

    # 오프셋 0초
    segs = parse_raw_transcript_lines(raw, offset_sec=0.0)
    assert len(segs) == 3
    assert segs[0].start_sec == 5.0
    assert segs[0].format_timestamp() == "00:05"
    assert "VMware Explore" in segs[0].text
    assert segs[1].start_sec == 70.0
    assert segs[1].format_timestamp() == "01:10"
    assert segs[2].start_sec == 150.0

    # 오프셋 900초 (15분 청크 2번째 구간)
    segs_offset = parse_raw_transcript_lines(raw, offset_sec=900.0)
    assert len(segs_offset) == 3
    assert segs_offset[0].start_sec == 905.0
    assert segs_offset[0].format_timestamp() == "15:05"
    assert segs_offset[1].start_sec == 970.0
    assert segs_offset[1].format_timestamp() == "16:10"


def test_gemini_provider_routing(monkeypatch):
    monkeypatch.setenv("CLAIRE_ENABLE_VIDEO_TRANSCRIPTION", "1")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-fake")

    s = Settings(stt_model="gemini-3.5-transcribe")
    assert s.effective_stt_provider == "gemini"
    assert s.stt_model == "gemini-3.5-transcribe"

    provider = get_transcript_provider(s)
    assert isinstance(provider, GeminiTranscriptProvider)
    assert provider.model == "gemini-3.5-transcribe"
    assert "VCF 9.1" in provider.custom_vocabulary


def test_gemini_provider_transcribe_mocked(tmp_path, monkeypatch):
    # 가상 오디오 파일 생성
    fake_audio = tmp_path / "test.mp3"
    fake_audio.write_bytes(b"\xFF\xFB\x90\x00" * 1000)

    s = Settings(
        enable_video_transcription=True,
        stt_model="gemini-3.5-transcribe",
        gemini_api_key="fake-key",
        video_chunk_duration_sec=900,
    )

    provider = GeminiTranscriptProvider(s)

    mock_client = MagicMock()
    mock_file = MagicMock()
    mock_file.name = "files/test_audio_123"
    mock_file.state = types.FileState.ACTIVE

    mock_client.files.upload.return_value = mock_file
    mock_client.files.get.return_value = mock_file

    mock_resp = MagicMock()
    mock_resp.output_text = "[00:10] Private AI Services and GPU consumption in VCF 9.1.\n[00:45] RoCE network configuration."
    mock_resp.text = mock_resp.output_text
    mock_resp.steps = []
    mock_client.interactions.create.return_value = mock_resp
    mock_client.models.generate_content.return_value = mock_resp

    with patch.object(provider, "_get_genai_client", return_value=mock_client), \
         patch("claire.extract.transcript.gemini_stt.get_audio_duration_sec", return_value=60.0):
        result = provider.transcribe(fake_audio, language="ko")

    assert isinstance(result, TranscriptResult)
    assert result.provider == "gemini"
    assert result.model == "gemini-3.5-transcribe"
    assert len(result.segments) == 2
    assert "Private AI Services" in result.full_text
    assert mock_client.files.upload.called
    mock_client.files.delete.assert_called_with(name="files/test_audio_123")


@pytest.mark.parametrize(("language", "explicit", "codes"), [("auto", None, ["ko", "ja", "en"]), ("", None, ["ko", "ja", "en"]), ("ko", None, ["ko"]), ("ja-JP", None, ["ja-JP"]), ("auto", [], None), ("auto", ["ko", "en"], ["ko", "en"])])
def test_gemini_transcription_request_sends_the_preferred_languages_as_hints(tmp_path, language, explicit, codes):
    """ACCOUNT_PREFERRED_LANGUAGES_DESIGN.md P2: the STT language "auto" sends the preferred languages of the job as ``language_codes`` (hints); one tag sends that tag only; the laboratory gives the hints itself (an empty list: no hints, Google detects the language)."""
    fake_audio = tmp_path / "test.mp3"
    fake_audio.write_bytes(b"\xFF\xFB\x90\x00" * 1000)
    s = Settings(enable_video_transcription=True, stt_model="gemini-3.5-transcribe", gemini_api_key="fake-key", video_chunk_duration_sec=900, preferred_languages="ko,ja")
    provider = GeminiTranscriptProvider(s)
    mock_client = MagicMock()
    mock_file = MagicMock()
    mock_file.name = "files/test_audio_lang"
    mock_file.state = types.FileState.ACTIVE
    mock_client.files.upload.return_value = mock_file
    mock_client.files.get.return_value = mock_file
    mock_resp = MagicMock()
    mock_resp.output_text = "[00:01] Hello world from the speaker of this test."
    mock_resp.text = mock_resp.output_text
    mock_resp.steps = []
    mock_client.interactions.create.return_value = mock_resp
    with patch.object(provider, "_get_genai_client", return_value=mock_client), \
         patch("claire.extract.transcript.gemini_stt.get_audio_duration_sec", return_value=60.0):
        provider.transcribe(fake_audio, language=language, language_codes=explicit)
    trans_cfg = mock_client.interactions.create.call_args.kwargs["generation_config"]["transcription_config"]
    assert trans_cfg.get("language_codes") == codes


def test_is_valid_speech_vtt():
    assert is_valid_speech_vtt("") is False
    assert is_valid_speech_vtt("sprite.jpg#xywh=0,0,160,90") is False
    assert is_valid_speech_vtt("thumbnails.vtt#xywh=10,20,30,40") is False
    valid_text = "WEBVTT\n\n00:00:01.000 --> 00:00:04.000\nWelcome to VMware Cloud Foundation session."
    assert is_valid_speech_vtt(valid_text) is True


def test_video_character_budget_protection(monkeypatch):
    monkeypatch.setenv("CLAIRE_RAW_CHAR_BUDGET", "500")
    monkeypatch.setenv("CLAIRE_VIDEO_MAX_EXTRACT_CHARS", "10000")
    from claire.extract.table_budget import slice_document_text

    long_transcript = "가" * 5000  # 5,000자
    # 일반 웹 문서는 500자에서 잘림
    web_text, web_trunc, _, _ = slice_document_text(long_transcript, 500)
    assert web_trunc is True
    assert len(web_text) < 1000

    # 비디오 문서는 video_max_extract_chars(10,000자) 적용 시 원본 5,000자 100% 보존
    vid_text, vid_trunc, _, _ = slice_document_text(long_transcript, 10000)
    assert vid_trunc is False
    assert len(vid_text) == 5000


def test_parse_retry_delay():
    from claire.extract.transcript.gemini_stt import _parse_retry_delay

    err1 = Exception("429 RESOURCE_EXHAUSTED. Please retry in 29.191573879s.")
    assert abs(_parse_retry_delay(err1) - 29.191573879) < 0.01

    err2 = Exception("details: [{'@type': '...RetryInfo', 'retryDelay': '45s'}]")
    assert _parse_retry_delay(err2) == 45.0

    err3 = Exception("Unknown 429 error")
    assert _parse_retry_delay(err3, default_delay=30.0) == 30.0


def test_gemini_provider_429_retry_success(tmp_path):
    fake_audio = tmp_path / "test.mp3"
    fake_audio.write_bytes(b"dummy")

    s = Settings(
        enable_video_transcription=True,
        stt_model="gemini-3.5-transcribe",
        gemini_api_key="fake-key",
    )
    provider = GeminiTranscriptProvider(s)

    mock_client = MagicMock()
    mock_file = MagicMock()
    mock_file.name = "files/test_audio"
    mock_file.state = types.FileState.ACTIVE
    mock_client.files.upload.return_value = mock_file
    mock_client.files.get.return_value = mock_file

    mock_resp = MagicMock()
    mock_resp.output_text = "[00:01] Hello from retry"
    mock_resp.text = mock_resp.output_text
    mock_resp.steps = []

    # 1회차 429 오류, 2회차 성공
    err_429 = Exception("429 RESOURCE_EXHAUSTED. Please retry in 1.5s.")
    mock_client.interactions.create.side_effect = [err_429, mock_resp]
    mock_client.models.generate_content.side_effect = [err_429, mock_resp]

    with (
        patch.object(provider, "_get_genai_client", return_value=mock_client),
        patch("claire.extract.transcript.gemini_stt.get_audio_duration_sec", return_value=30.0),
        patch("time.sleep") as mock_sleep,
    ):
        res = provider.transcribe(fake_audio)
        assert res.full_text == "[00:01] Hello from retry"
        # 1.5s + 2.0s = 3.5s sleep 호출 확인
        mock_sleep.assert_called_with(3.5)


def test_gemini_provider_429_max_retries_exhausted_raises(tmp_path):
    fake_audio = tmp_path / "test.mp3"
    fake_audio.write_bytes(b"dummy")

    s = Settings(
        enable_video_transcription=True,
        stt_model="gemini-3.5-transcribe",
        gemini_api_key="fake-key",
    )
    provider = GeminiTranscriptProvider(s)

    mock_client = MagicMock()
    mock_file = MagicMock()
    mock_file.name = "files/test_audio"
    mock_file.state = types.FileState.ACTIVE
    mock_client.files.upload.return_value = mock_file
    mock_client.files.get.return_value = mock_file

    err_429 = Exception("429 RESOURCE_EXHAUSTED. Please retry in 1s.")
    mock_client.interactions.create.side_effect = err_429
    mock_client.models.generate_content.side_effect = err_429

    with (
        patch.object(provider, "_get_genai_client", return_value=mock_client),
        patch("claire.extract.transcript.gemini_stt.get_audio_duration_sec", return_value=30.0),
        patch("time.sleep"),
    ):
        with pytest.raises(Exception) as exc_info:
            provider.transcribe(fake_audio)
        assert "RESOURCE_EXHAUSTED" in str(exc_info.value)
        # 5회 재시도 모두 gemini-3.5-transcribe 모델로만 호출되었는지 확인
        assert mock_client.interactions.create.call_count == 5
        for call_args in mock_client.interactions.create.call_args_list:
            assert call_args[1]["model"] == "gemini-3.5-transcribe"


def test_gemini_stt_client_uses_v1beta_api_version(monkeypatch):
    """GeminiTranscriptProvider._get_genai_client() must pass http_options={'api_version': 'v1beta'} for gemini-3.5-transcribe."""
    import google.genai as genai_pkg

    captured: dict[str, object] = {}

    def fake_client(*, api_key=None, http_options=None, **kwargs):
        captured["api_key"] = api_key
        captured["http_options"] = http_options
        captured["kwargs"] = kwargs
        return MagicMock()

    monkeypatch.setattr(genai_pkg, "Client", fake_client)
    s = Settings(enable_video_transcription=True, stt_model="gemini-3.5-transcribe", gemini_api_key="fake-key")
    provider = GeminiTranscriptProvider(s)
    provider._get_genai_client()

    assert captured["api_key"] == "fake-key"
    assert captured["http_options"] == {"api_version": "v1beta"}




class _FakeLiveSession:
    """A Live API session of the SDK (``client.aio.live.connect``): it records the frames, and after ``audio_stream_end`` it gives the messages, then a normal close (code 1000)."""

    setup_complete = object()

    def __init__(self, messages):
        self.messages = messages
        self.frames: list[types.Blob] = []
        self.ended = None

    async def send_realtime_input(self, *, audio=None, audio_stream_end=None):
        import asyncio

        if audio is not None:
            self.frames.append(audio)
        if audio_stream_end:
            self.ended = asyncio.Event()
            self.ended.set()

    async def receive(self):
        import asyncio

        from google.genai import errors

        while self.ended is None:
            await asyncio.sleep(0.01)
        if not self.messages:
            raise errors.APIError(1000, {"message": "closed"}, None)
        while self.messages:
            yield self.messages.pop(0)


class _FakeLiveConnect:
    def __init__(self, sessions):
        self.sessions = sessions
        self.calls: list[dict] = []

    def connect(self, *, model, config):
        import contextlib

        self.calls.append({"model": model, "config": config})
        session = self.sessions.pop(0)

        @contextlib.asynccontextmanager
        async def _cm():
            if isinstance(session, BaseException):
                raise session
            yield session

        return _cm()


def _live_message(text=None, *, start=None, end=None, turn_complete=None, prompt=0, response=0):
    content = types.LiveServerContent(input_transcription=types.Transcription(text=text, start_offset=start, end_offset=end) if text else None, turn_complete=turn_complete)
    usage = types.UsageMetadata(prompt_token_count=prompt, response_token_count=response) if prompt or response else None
    return types.LiveServerMessage(server_content=content, usage_metadata=usage)


def _live_client(sessions):
    client = MagicMock()
    client.aio.live = _FakeLiveConnect(sessions)
    return client


@pytest.fixture
def fast_live(monkeypatch):
    import claire.extract.transcript.gemini_stt as stt

    monkeypatch.setattr(stt, "LIVE_DRAIN_AFTER_TURN_SEC", 0.5)
    monkeypatch.setattr(stt, "LIVE_DRAIN_SEC", 1.0)
    return stt


def test_the_default_stt_model_is_the_live_model_and_an_unknown_model_is_refused():
    from claire.core.stt_models import STT_MODELS, effective_stt_model

    assert STT_MODELS == ("gemini-transcribe-live-1", "gemini-transcribe-1", "gemini-3.5-transcribe")
    assert effective_stt_model("") == "gemini-transcribe-live-1"
    assert GeminiTranscriptProvider(Settings(gemini_api_key="fake-key")).model == "gemini-transcribe-live-1"
    with pytest.raises(ValueError, match="unsupported STT model 'gemini-2.5-flash'"):
        GeminiTranscriptProvider(Settings(gemini_api_key="fake-key", stt_model="gemini-2.5-flash"))
    # The status of the server shows the cause; the factory gives no provider that would use another model.
    bad = Settings(enable_video_transcription=True, gemini_api_key="fake-key", stt_model="gemini-2.5-flash")
    assert "unsupported STT model" in (bad.provider_unavailable_reason("stt") or "")
    assert not isinstance(get_transcript_provider(bad), GeminiTranscriptProvider)


def test_live_model_streams_pcm_frames_and_makes_segments_from_the_input_transcription(tmp_path, fast_live):
    """gemini-transcribe-live-1: 16 kHz mono PCM in frames of 100 ms with the MIME type of the rate, then ``audio_stream_end``; each final ``input_transcription`` is one segment at its offsets plus the offset of the chunk; the token use goes to the budget hooks."""
    fake_audio = tmp_path / "talk.mp3"
    fake_audio.write_bytes(b"\xFF\xFB\x90\x00" * 100)
    s = Settings(enable_video_transcription=True, stt_model="gemini-transcribe-live-1", gemini_api_key="fake-key", preferred_languages="ko,en")
    provider = GeminiTranscriptProvider(s)
    hooks = MagicMock()
    provider.usage_hooks = hooks
    session = _FakeLiveSession([
        _live_message("First sentence about VCF 9.1.", start="0.2s", end="1.5s", prompt=40, response=10),
        _live_message("Second sentence.", start="1.6s", end="2.9s", prompt=80, response=20),
        _live_message(turn_complete=True),
    ])
    client = _live_client([session])
    pcm = b"\x00\x01" * 4000  # 0.25 s of audio: three frames
    with (
        patch.object(provider, "_get_genai_client", return_value=client),
        patch("claire.extract.transcript.gemini_stt.get_audio_duration_sec", return_value=0.25),
        patch("claire.extract.transcript.gemini_stt.pcm_of_audio", return_value=pcm),
    ):
        result = provider.transcribe(fake_audio, language="auto")
    assert result.model == "gemini-transcribe-live-1"
    assert [(seg.start_sec, seg.end_sec, seg.text) for seg in result.segments] == [(0.2, 1.5, "First sentence about VCF 9.1."), (1.6, 2.9, "Second sentence.")]
    assert result.full_text == "[00:00] First sentence about VCF 9.1.\n[00:01] Second sentence."
    assert [len(f.data or b"") for f in session.frames] == [3200, 3200, 1600]
    assert {f.mime_type for f in session.frames} == {"audio/pcm;rate=16000"}
    call = client.aio.live.calls[0]
    assert call["model"] == "gemini-transcribe-live-1"
    assert call["config"].response_modalities == [types.Modality.TEXT]
    assert call["config"].input_audio_transcription.language_codes == ["ko", "en"]
    assert "VCF 9.1" in call["config"].input_audio_transcription.custom_vocabulary
    hooks.before_call.assert_called_once()
    hooks.after_call.assert_called_once_with(80, 20)
    # The Live model sends no file to the Files API.
    assert not client.files.upload.called


def test_live_model_retries_a_quota_error_and_adds_the_chunk_offset(tmp_path, fast_live, monkeypatch):
    fake_audio = tmp_path / "talk.mp3"
    fake_audio.write_bytes(b"dummy")
    provider = GeminiTranscriptProvider(Settings(enable_video_transcription=True, gemini_api_key="fake-key"))
    waits: list[float] = []
    real_sleep = fast_live.asyncio.sleep

    async def _sleep(delay, *args, **kwargs):
        if delay > 1:
            waits.append(delay)
            return None
        return await real_sleep(delay, *args, **kwargs)

    monkeypatch.setattr(fast_live.asyncio, "sleep", _sleep)
    quota = Exception("429 RESOURCE_EXHAUSTED. Please retry in 3s.")
    session = _FakeLiveSession([_live_message("Text without offsets."), _live_message(turn_complete=True)])
    client = _live_client([quota, session])
    with (
        patch.object(provider, "_get_genai_client", return_value=client),
        patch("claire.extract.transcript.gemini_stt.split_audio_into_chunks", return_value=[(fake_audio, 540.0)]),
        patch("claire.extract.transcript.gemini_stt.get_audio_duration_sec", return_value=541.0),
        patch("claire.extract.transcript.gemini_stt.pcm_of_audio", return_value=b"\x00\x00" * 1600),
    ):
        result = provider.transcribe(fake_audio)
    assert waits == [5.0]
    assert len(client.aio.live.calls) == 2
    # Without offsets in the message: from the end of the last segment to the audio that was sent.
    assert [(seg.start_sec, seg.end_sec, seg.text) for seg in result.segments] == [(540.0, 540.1, "Text without offsets.")]


def test_live_model_raises_an_abnormal_close(tmp_path, fast_live):
    from google.genai import errors

    fake_audio = tmp_path / "talk.mp3"
    fake_audio.write_bytes(b"dummy")
    provider = GeminiTranscriptProvider(Settings(enable_video_transcription=True, gemini_api_key="fake-key"))

    class _Broken(_FakeLiveSession):
        async def receive(self):
            raise errors.APIError(1011, {"message": "internal error"}, None)
            yield  # pragma: no cover

    client = _live_client([_Broken([])])
    with (
        patch.object(provider, "_get_genai_client", return_value=client),
        patch("claire.extract.transcript.gemini_stt.get_audio_duration_sec", return_value=0.1),
        patch("claire.extract.transcript.gemini_stt.pcm_of_audio", return_value=b"\x00\x00" * 1600),
        pytest.raises(errors.APIError, match="internal error"),
    ):
        provider.transcribe(fake_audio)


def test_transcribe_1_uses_the_interactions_request_of_an_uploaded_file(tmp_path):
    fake_audio = tmp_path / "talk.mp3"
    fake_audio.write_bytes(b"dummy")
    provider = GeminiTranscriptProvider(Settings(enable_video_transcription=True, stt_model="gemini-transcribe-1", gemini_api_key="fake-key"))
    client = MagicMock()
    uploaded = MagicMock()
    uploaded.name = "files/talk"
    uploaded.state = types.FileState.ACTIVE
    client.files.upload.return_value = uploaded
    client.files.get.return_value = uploaded
    resp = MagicMock()
    resp.output_text = "[00:03] Hello from the file model."
    resp.text = resp.output_text
    resp.steps = []
    client.interactions.create.return_value = resp
    with (
        patch.object(provider, "_get_genai_client", return_value=client),
        patch("claire.extract.transcript.gemini_stt.get_audio_duration_sec", return_value=30.0),
    ):
        result = provider.transcribe(fake_audio)
    assert client.interactions.create.call_args.kwargs["model"] == "gemini-transcribe-1"
    assert result.model == "gemini-transcribe-1" and result.segments[0].start_sec == 3.0
    assert not client.aio.live.connect.called
