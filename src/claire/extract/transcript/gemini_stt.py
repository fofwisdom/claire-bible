"""Google Gemini API 기반 프로덕션 오디오 전사(STT) 프로바이더.

- The model is the selection of the server administrator (``core.stt_models.STT_MODELS``): gemini-transcribe-live-1 (Live API, default), gemini-transcribe-1 and gemini-3.5-transcribe (Interactions / File API)
- 대용량 오디오(89분+) 15분 단위 VAD/무음 청킹 분할
- Google File API 업로드 및 ACTIVE 상태 폴링 대기
- 절대 시간([HH:MM:SS]) 오프셋 리베이싱 및 완결 스티칭
- custom_vocabulary 기술 용어 주입 및 스마트 서식 정제
- 사용 후 Google Cloud 업로드 파일 즉각 삭제(Quota 보호)
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from collections.abc import Iterable
from typing import Any

from ...accounts.provider_policy import ProviderPolicyError
from .base import TranscriptProvider, TranscriptResult, TranscriptSegment
from ...core.stt_models import STT_MODEL_35, effective_stt_model, is_live_stt_model

logger = logging.getLogger(__name__)

# The STT language value that sends the preferred languages of the job as hints (ACCOUNT_PREFERRED_LANGUAGES_DESIGN.md P2).
AUTO_LANGUAGE = "auto"


def stt_language_codes(language: str | None, preferred: Iterable[str]) -> list[str]:
    """The ``language_codes`` of the transcription request (Interactions API: "hints about the languages present in the audio"). ``auto`` or empty: the preferred languages of the job in their order; one language tag: that tag only."""
    code = str(language or "").strip()
    if not code or code.lower() == AUTO_LANGUAGE:
        return [str(tag) for tag in preferred]
    return [code]


_TS_LINE_RE = re.compile(
    r"^\[?(\d{1,2}:)?(\d{1,2}):(\d{2})\]?\s*(.*)$"
)

DEFAULT_CUSTOM_VOCABULARY = [
    "VMware Cloud Foundation",
    "VCF 9.1",
    "Private AI Services",
    "vSphere",
    "vSAN",
    "Tanzu",
    "NSX",
    "RoCE",
    "MIG",
    "NVIDIA AI Enterprise",
    "Cilium",
    "GPU",
    "Kubernetes",
    "vCenter",
    "Broadcom",
]


def _parse_timestamp_to_sec(ts_match: re.Match) -> tuple[float, str]:
    """[HH:MM:SS] 또는 [MM:SS] 매칭을 초 단위 부동소수점과 텍스트로 변환."""
    hours_str, mins_str, secs_str, text = ts_match.groups()
    hours = int(hours_str.rstrip(":")) if hours_str else 0
    mins = int(mins_str)
    secs = int(secs_str)
    sec_val = float(hours * 3600 + mins * 60 + secs)
    return sec_val, text.strip()


def parse_raw_transcript_lines(raw_text: str, offset_sec: float = 0.0) -> list[TranscriptSegment]:
    """타임스탬프 텍스트 줄을 파싱하고 오프셋을 더하여 TranscriptSegment 목록 생성."""
    segments: list[TranscriptSegment] = []
    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]

    for i, line in enumerate(lines):
        m = _TS_LINE_RE.match(line)
        if m:
            sec_val, text = _parse_timestamp_to_sec(m)
            abs_sec = sec_val + offset_sec
            segments.append(
                TranscriptSegment(
                    start_sec=abs_sec,
                    end_sec=abs_sec + 5.0,
                    text=text or line,
                )
            )
        else:
            abs_sec = float(i * 5) + offset_sec
            segments.append(
                TranscriptSegment(
                    start_sec=abs_sec,
                    end_sec=abs_sec + 5.0,
                    text=line,
                )
            )

    for idx in range(len(segments) - 1):
        if segments[idx + 1].start_sec > segments[idx].start_sec:
            segments[idx].end_sec = segments[idx + 1].start_sec

    return segments


def get_audio_duration_sec(audio_file: Path, ffmpeg_bin: str = "ffmpeg") -> float:
    """ffprobe 또는 ffmpeg를 사용해 오디오 길이(초)를 측정한다."""
    try:
        from ...core.config import find_ffmpeg_executable

        ff_exec = find_ffmpeg_executable(ffmpeg_bin)
        ffprobe_exec = None
        if ff_exec:
            cand = Path(ff_exec).parent / "ffprobe"
            if cand.is_file() and os.access(cand, os.X_OK):
                ffprobe_exec = str(cand)
        if not ffprobe_exec:
            ffprobe_exec = shutil.which("ffprobe")

        if ffprobe_exec:
            res = subprocess.run(
                [
                    ffprobe_exec,
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                    str(audio_file),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                check=True,
                timeout=15,
            )
            val = float(res.stdout.strip())
            if val > 0:
                return val
    except Exception as e:
        logger.debug("ffprobe duration probe failed: %s", e)

    # ffmpeg -i stderr 파싱 폴백
    try:
        from ...core.config import find_ffmpeg_executable

        ff_exec = find_ffmpeg_executable(ffmpeg_bin) or "ffmpeg"
        res = subprocess.run(
            [ff_exec, "-i", str(audio_file)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=15,
        )
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)", res.stderr)
        if m:
            h, m_val, s = m.groups()
            return float(h) * 3600 + float(m_val) * 60 + float(s)
    except Exception as e:
        logger.debug("ffmpeg duration parse failed: %s", e)

    # 파일 크기 기반 근사 추정 (MP3 32~64kbps 기준 보수적 계산)
    size_bytes = audio_file.stat().st_size
    return size_bytes / (64 * 1024 / 8)


def split_audio_into_chunks(
    audio_path: Path,
    chunk_duration_sec: float = 900.0,
    ffmpeg_bin: str = "ffmpeg",
    tmp_dir: Path | None = None,
) -> list[tuple[Path, float]]:
    """오디오 파일을 지정된 시간 단위(기본 15분)로 분할하여 (청크파일경로, 오프셋초) 목록 반환."""
    from ...core.config import find_ffmpeg_executable

    ff_exec = find_ffmpeg_executable(ffmpeg_bin) or "ffmpeg"
    total_sec = get_audio_duration_sec(audio_path, ffmpeg_bin=ff_exec)
    base_dir = tmp_dir or audio_path.parent

    # 이미 15분 이하이고 mp3인 경우 분할 없이 그대로 사용
    if total_sec <= chunk_duration_sec and audio_path.suffix.lower() == ".mp3":
        return [(audio_path, 0.0)]

    num_chunks = max(1, math.ceil(total_sec / chunk_duration_sec))
    chunks: list[tuple[Path, float]] = []

    for idx in range(num_chunks):
        offset = idx * chunk_duration_sec
        dur = min(chunk_duration_sec, total_sec - offset)
        if dur <= 0:
            break
        chunk_file = base_dir / f"chunk_{idx:03d}_{audio_path.stem}.mp3"
        cmd = [
            ff_exec,
            "-y",
            "-ss",
            f"{offset:.2f}",
            "-t",
            f"{dur:.2f}",
            "-i",
            str(audio_path),
            "-vn",
            "-acodec",
            "libmp3lame",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-b:a",
            "64k",
            str(chunk_file),
        ]
        try:
            subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=True,
                timeout=300,
            )
            chunks.append((chunk_file, offset))
        except Exception as e:
            logger.error("Failed to split audio chunk %d at %fs: %s", idx, offset, e)
            # 분할 실패 시 원본 그대로 반환 폴백
            if not chunks:
                return [(audio_path, 0.0)]
            break

    return chunks


def _parse_retry_delay(exc: Exception, default_delay: float = 35.0) -> float:
    """Gemini API 429 에러 응답에서 retryDelay(초) 추출."""
    err_str = str(exc)
    m = re.search(r"retry in\s+([0-9.]+)s", err_str, re.IGNORECASE)
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            pass
    m = re.search(r"['\"]?retryDelay['\"]?\s*:\s*['\"]?([0-9.]+)s?['\"]?", err_str, re.IGNORECASE)
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            pass
    return default_delay


# Live API (gemini-transcribe-live-1): 16-bit little-endian mono PCM at 16 kHz, sent in frames of 100 ms.
LIVE_SAMPLE_RATE = 16000
LIVE_FRAME_BYTES = LIVE_SAMPLE_RATE * 2 // 10
LIVE_MIME_TYPE = f"audio/pcm;rate={LIVE_SAMPLE_RATE}"
# One connection streams at most 10 minutes; a chunk of the audio is one connection and stays below that limit.
LIVE_SESSION_MAX_SEC = 540.0
# The documents present the Live API for real-time audio and do not say that a client can send faster. The frames go at the speed of the audio, and some chunks go at the same time in their own connections.
LIVE_CONCURRENT_SESSIONS = 3
# After the end of the audio stream: the wait for more transcription messages after the last message, and after a turn_complete.
LIVE_DRAIN_SEC = 20.0
LIVE_DRAIN_AFTER_TURN_SEC = 2.0
LIVE_VOCABULARY_LIMIT = 1000
LIVE_MAX_ATTEMPTS = 5


def _offset_seconds(value: object) -> float | None:
    """A duration text of the API ("12.340s") as seconds; None when there is none."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return float(text.rstrip("s"))
    except ValueError:
        return None


def _run_coroutine(coro: Any) -> Any:
    """Run a coroutine from synchronous code, also in a thread that already runs an event loop (the Telegram bot)."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def pcm_of_audio(audio_file: Path, ffmpeg_bin: str = "ffmpeg") -> bytes:
    """The audio of a file as 16-bit little-endian mono PCM at 16 kHz (the input of the Live API)."""
    from ...core.config import find_ffmpeg_executable

    ff_exec = find_ffmpeg_executable(ffmpeg_bin) or "ffmpeg"
    res = subprocess.run(
        [ff_exec, "-v", "error", "-i", str(audio_file), "-vn", "-f", "s16le", "-acodec", "pcm_s16le", "-ac", "1", "-ar", str(LIVE_SAMPLE_RATE), "-"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
        timeout=300,
    )
    return res.stdout


class GeminiTranscriptProvider(TranscriptProvider):
    """Google Gemini API 전용 STT 프로바이더 (the selected model of ``core.stt_models.STT_MODELS``)."""

    name = "gemini"
    # 계정 컨텍스트와 예산 훅(설계 §10.2). 관리자·레거시 경로는 둘 다 None.
    provider_context = None
    usage_hooks = None

    def __init__(self, settings: Any = None):
        from ...accounts.provider_policy import context_of

        self.settings = settings
        self.provider_context = context_of(settings) if settings is not None else None
        self.model = effective_stt_model(getattr(settings, "stt_model", "") or "")
        self.language = getattr(settings, "stt_language", AUTO_LANGUAGE) or AUTO_LANGUAGE
        self.timeout = float(getattr(settings, "stt_timeout", 600.0))
        self.chunk_duration = float(getattr(settings, "video_chunk_duration_sec", 240.0))
        user_vocab = getattr(settings, "stt_custom_vocabulary", [])
        if isinstance(user_vocab, list) and user_vocab:
            self.custom_vocabulary = list(user_vocab)
        else:
            self.custom_vocabulary = list(DEFAULT_CUSTOM_VOCABULARY)

    def _is_member(self) -> bool:
        ctx = getattr(self, "provider_context", None)
        return ctx is not None and not ctx.is_admin

    def _api_key(self) -> str:
        """멤버는 컨텍스트 키만 쓴다(관리자 키·환경변수로 넘어가지 않는다). 관리자는 지금과 같다."""
        if self._is_member():
            return str(self.provider_context.api_key or "")
        return str(
            getattr(self.settings, "gemini_api_key", None)
            or os.environ.get("GEMINI_API_KEY", "")
        )

    def _get_genai_client(self) -> Any:
        from google import genai

        api_key = self._api_key()
        if not api_key:
            if self._is_member():
                from ...accounts.provider_policy import ProviderNotConfigured

                raise ProviderNotConfigured(
                    "stt: no API key for this account",
                    remedy="/me에서 API 키를 등록하거나 관리자에게 서버 등급을 요청한다.",
                )
            raise ValueError("GEMINI_API_KEY is not configured for GeminiTranscriptProvider")
        if self._is_member():
            from ...core.secret_scrub import register_secret

            register_secret(api_key)
        return genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})

    def _invoke(self, fn: Any) -> Any:
        """모델 호출 하나를 ``usage_hooks``로 감싼다(호출 전 ``before_call``, 성공 뒤 ``after_call``)."""
        from ..gemini_provider import _usage_tokens

        hooks = getattr(self, "usage_hooks", None)
        if hooks is not None:
            hooks.before_call()
        resp = fn()
        if hooks is not None:
            hooks.after_call(*_usage_tokens(resp))
        return resp

    def _clean_error(self, err: BaseException) -> BaseException | None:
        """비밀을 지우고, 멤버 컨텍스트의 키 거부·할당량 소진이면 ``ProviderKeyRejected``를 돌려준다."""
        from ..gemini_provider import _member_error, _scrub_exception_inplace

        key = self._api_key()
        extra = (key,) if key else ()
        _scrub_exception_inplace(err, extra)
        return _member_error(err, extra) if self._is_member() else None

    def _transcribe_single_file(
        self,
        client: Any,
        audio_file: Path,
        target_lang: str,
        offset_sec: float,
        language_codes: list[str] | None = None,
    ) -> list[TranscriptSegment]:
        from google.genai import types

        logger.info(
            "Uploading audio chunk %s (offset %.1fs) to Gemini File API...",
            audio_file.name,
            offset_sec,
        )
        uploaded = client.files.upload(file=str(audio_file))

        try:
            # 1. ACTIVE 상태 대기 (PROCESSING 에러 방지)
            poll_start = time.time()
            poll_interval = 2.0
            while True:
                finfo = client.files.get(name=uploaded.name)
                if finfo.state == types.FileState.ACTIVE:
                    break
                if finfo.state == types.FileState.FAILED:
                    raise RuntimeError(f"Gemini File API processing failed for {uploaded.name}")
                if time.time() - poll_start > 180:
                    raise TimeoutError(f"Gemini File API processing timed out for {uploaded.name}")
                time.sleep(poll_interval)

            # 2. 모델 호출 (gemini-transcribe-1 and gemini-3.5-transcribe: Interactions API with the same request)
            model_name = self.model
            max_retries = 5

            for attempt in range(1, max_retries + 1):
                try:
                    # The transcription models use the Interactions API.
                    # verbatim 모드 + word 타임스탬프로 단어/문장별 정확한 타임스탬프 획득.
                    # 주의: custom_vocabulary는 timestamps 옵션과 비호환(400 에러)되므로 단독 사용.
                    trans_cfg: dict[str, Any] = {
                        "mode": {
                            "type": "verbatim",
                            "timestamp_granularities": ["word"],
                        }
                    }
                    if language_codes:
                        trans_cfg["language_codes"] = list(language_codes)

                    try:
                        interaction = self._invoke(lambda: client.interactions.create(
                            model=model_name,
                            input=[{
                                "type": "audio",
                                "uri": uploaded.uri,
                                "mime_type": uploaded.mime_type or "audio/mp3",
                            }],
                            generation_config={
                                "transcription_config": trans_cfg,
                            },
                        ))
                    except Exception as inter_err:
                        if "400" in str(inter_err) and not self._is_member_key_error(inter_err):
                            # 타임스탬프 비호환 언어 또는 옵션 충돌 시 smart 모드 단독 폴백
                            self._clean_error(inter_err)
                            logger.warning("Gemini STT %s returned 400; falling back to smart mode: %s", model_name, inter_err)
                            interaction = self._invoke(lambda: client.interactions.create(
                                model=model_name,
                                input=[{
                                    "type": "audio",
                                    "uri": uploaded.uri,
                                    "mime_type": uploaded.mime_type or "audio/mp3",
                                }],
                                generation_config={
                                    "transcription_config": {
                                        "mode": {"type": "smart"},
                                    },
                                },
                            ))
                        else:
                            raise

                    # interaction.steps 내 word annotations 파싱하여 타임스탬프 문장 목록 추출
                    annotations = []
                    for step in (getattr(interaction, "steps", None) or []):
                        for c in (getattr(step, "content", None) or []):
                            for a in (getattr(c, "annotations", None) or []):
                                if getattr(a, "type", None) == "word_info":
                                    annotations.append(a)

                    if annotations:
                        segments: list[TranscriptSegment] = []
                        curr_words: list[str] = []
                        curr_start: float | None = None
                        curr_end: float = 0.0
                        for w in annotations:
                            start_f = float(str(w.start_offset).rstrip("s"))
                            end_f = float(str(w.end_offset).rstrip("s"))
                            if curr_start is None:
                                curr_start = start_f
                            curr_end = end_f
                            curr_words.append(w.text)
                            if any(w.text.endswith(p) for p in [".", "?", "!", "\n"]) or len(curr_words) >= 20:
                                segments.append(
                                    TranscriptSegment(
                                        start_sec=curr_start + offset_sec,
                                        end_sec=curr_end + offset_sec,
                                        text=" ".join(curr_words),
                                    )
                                )
                                curr_words = []
                                curr_start = None
                        if curr_words:
                            segments.append(
                                TranscriptSegment(
                                    start_sec=(curr_start or 0.0) + offset_sec,
                                    end_sec=curr_end + offset_sec,
                                    text=" ".join(curr_words),
                                )
                            )
                        return segments

                    chunk_text = getattr(interaction, "output_text", None) or ""
                    return parse_raw_transcript_lines(chunk_text, offset_sec=offset_sec)

                except ProviderPolicyError:
                    raise
                except Exception as call_err:
                    rejected = self._clean_error(call_err)
                    if rejected is not None:
                        raise rejected from None
                    err_str = str(call_err).lower()
                    is_429 = "429" in err_str or "resource_exhausted" in err_str or "quota" in err_str

                    if is_429:
                        delay = _parse_retry_delay(call_err, default_delay=35.0)
                        wait_sec = min(delay + 2.0, 120.0)
                        logger.warning(
                            "Gemini 429 rate limit (10k TPM limit) on model '%s' (attempt %d/%d). "
                            "Waiting %.1fs before retry...",
                            model_name,
                            attempt,
                            max_retries,
                            wait_sec,
                        )
                        if attempt < max_retries:
                            time.sleep(wait_sec)
                            continue
                        else:
                            logger.error(
                                "Model '%s' quota exceeded after %d retries: %s",
                                model_name,
                                max_retries,
                                call_err,
                            )
                            raise

                    raise

        finally:
            # 3. 사용 완료한 클라우드 파일 즉각 삭제
            try:
                client.files.delete(name=uploaded.name)
            except Exception as del_err:
                logger.debug("Failed to delete temporary Gemini file %s: %s", uploaded.name, del_err)

    # --- Live API (gemini-transcribe-live-1) ----------------------------------------------

    async def _live_session(self, client: Any, pcm: bytes, offset_sec: float, language_codes: list[str] | None) -> tuple[list[TranscriptSegment], tuple[int, int]]:
        """One Live API connection for one chunk: the frames go at the speed of the audio, then ``audio_stream_end``. Each final ``input_transcription`` is one segment. Its time is ``start_offset``/``end_offset`` of the message when the API gives them, else the position of the audio that was sent before the message."""
        from google.genai import types

        transcription = types.AudioTranscriptionConfig(
            language_codes=list(language_codes) if language_codes else None,
            custom_vocabulary=list(self.custom_vocabulary[:LIVE_VOCABULARY_LIMIT]) or None,
        )
        config = types.LiveConnectConfig(response_modalities=[types.Modality.TEXT], input_audio_transcription=transcription)
        segments: list[TranscriptSegment] = []
        usage = [0, 0]
        sent = [0.0]
        last_end = 0.0
        queue: asyncio.Queue[Any] = asyncio.Queue()

        async with client.aio.live.connect(model=self.model, config=config) as session:
            if getattr(session, "setup_complete", None) is None:
                raise RuntimeError(f"Gemini Live API session of {self.model} did not complete its setup")

            async def _send() -> None:
                started = time.monotonic()
                for pos in range(0, len(pcm), LIVE_FRAME_BYTES):
                    frame = pcm[pos:pos + LIVE_FRAME_BYTES]
                    await session.send_realtime_input(audio=types.Blob(data=frame, mime_type=LIVE_MIME_TYPE))
                    sent[0] = (pos + len(frame)) / (LIVE_SAMPLE_RATE * 2)
                    delay = started + sent[0] - time.monotonic()
                    if delay > 0:
                        await asyncio.sleep(delay)
                await session.send_realtime_input(audio_stream_end=True)

            async def _read() -> None:
                try:
                    while True:
                        async for message in session.receive():
                            await queue.put(message)
                except Exception as exc:  # noqa: BLE001 - the main loop raises it
                    await queue.put(exc)

            sender = asyncio.create_task(_send())
            reader = asyncio.create_task(_read())
            try:
                idle = 0.0
                limit = LIVE_DRAIN_SEC
                while True:
                    send_error = sender.exception() if sender.done() else None
                    if send_error is not None:
                        raise send_error
                    try:
                        item = await asyncio.wait_for(queue.get(), timeout=0.5)
                    except TimeoutError:
                        if sender.done():
                            idle += 0.5
                            if idle >= limit:
                                break
                        continue
                    idle = 0.0
                    if isinstance(item, BaseException):
                        if sender.done() and getattr(item, "code", None) == 1000:
                            # The server closed the connection normally (WebSocket code 1000) after the end of the stream. The SDK gives the close as an APIError.
                            break
                        raise item
                    meta = getattr(item, "usage_metadata", None)
                    if meta is not None:
                        usage[0] = max(usage[0], int(getattr(meta, "prompt_token_count", 0) or 0))
                        usage[1] = max(usage[1], int(getattr(meta, "response_token_count", 0) or 0))
                    content = getattr(item, "server_content", None)
                    if content is None:
                        continue
                    final = getattr(content, "input_transcription", None)
                    text = str(getattr(final, "text", "") or "").strip() if final is not None else ""
                    if text:
                        start = _offset_seconds(getattr(final, "start_offset", None))
                        end = _offset_seconds(getattr(final, "end_offset", None))
                        start = last_end if start is None else start
                        end = max(start, sent[0]) if end is None else end
                        segments.append(TranscriptSegment(start_sec=start + offset_sec, end_sec=end + offset_sec, text=text))
                        last_end = end
                    if sender.done() and getattr(content, "turn_complete", False):
                        limit = LIVE_DRAIN_AFTER_TURN_SEC
            finally:
                for task in (sender, reader):
                    task.cancel()
                await asyncio.gather(sender, reader, return_exceptions=True)
        return segments, (usage[0], usage[1])

    def _live_chunk_with_retries(self, client: Any, pcm: bytes, offset_sec: float, language_codes: list[str] | None) -> Any:
        """The coroutine of one chunk: a quota error (429) waits for the delay of the API and starts the connection again."""

        async def _run() -> list[TranscriptSegment]:
            hooks = getattr(self, "usage_hooks", None)
            for attempt in range(1, LIVE_MAX_ATTEMPTS + 1):
                if hooks is not None:
                    hooks.before_call()
                try:
                    segments, (tin, tout) = await self._live_session(client, pcm, offset_sec, language_codes)
                except ProviderPolicyError:
                    raise
                except Exception as err:  # noqa: BLE001
                    rejected = self._clean_error(err)
                    if rejected is not None:
                        raise rejected from None
                    text = str(err).lower()
                    if ("429" in text or "resource_exhausted" in text or "quota" in text) and attempt < LIVE_MAX_ATTEMPTS:
                        wait_sec = min(_parse_retry_delay(err, default_delay=35.0) + 2.0, 120.0)
                        logger.warning("Gemini Live API quota error on model '%s' (attempt %d/%d); waiting %.1fs", self.model, attempt, LIVE_MAX_ATTEMPTS, wait_sec)
                        await asyncio.sleep(wait_sec)
                        continue
                    raise
                if hooks is not None:
                    hooks.after_call(tin, tout)
                return segments
            raise RuntimeError("unreachable")

        return _run()

    def _transcribe_live(self, client: Any, chunks: list[tuple[Path, float]], language_codes: list[str] | None, ffmpeg_bin: str) -> list[TranscriptSegment]:
        """Each chunk in its own Live API connection, ``LIVE_CONCURRENT_SESSIONS`` connections at the same time."""

        async def _all() -> list[list[TranscriptSegment]]:
            gate = asyncio.Semaphore(LIVE_CONCURRENT_SESSIONS)

            async def _one(index: int, chunk_file: Path, offset: float) -> list[TranscriptSegment]:
                async with gate:
                    logger.info("Streaming audio chunk %d/%d (offset %.1fs) to the Gemini Live API (%s)...", index + 1, len(chunks), offset, self.model)
                    pcm = await asyncio.to_thread(pcm_of_audio, chunk_file, ffmpeg_bin)
                    return await self._live_chunk_with_retries(client, pcm, offset, language_codes)

            return list(await asyncio.gather(*(_one(i, f, o) for i, (f, o) in enumerate(chunks))))

        out: list[TranscriptSegment] = []
        for part in _run_coroutine(_all()):
            out.extend(part)
        return out

    def _is_member_key_error(self, err: BaseException) -> bool:
        from ..gemini_provider import _is_key_rejection

        return self._is_member() and _is_key_rejection(err)

    def transcribe(
        self,
        audio_path: str | Path,
        *,
        language: str | None = None,
        timestamps: bool = True,
        language_codes: list[str] | None = None,
    ) -> TranscriptResult:
        """``language_codes`` (the laboratory measurement): the hints of the request as given, also an empty list (no hints); else ``stt_language_codes`` of ``language`` and the preferred languages of the job."""
        try:
            return self._transcribe(audio_path, language=language, timestamps=timestamps, language_codes=language_codes)
        except ProviderPolicyError:
            raise
        except Exception as err:
            rejected = self._clean_error(err)
            if rejected is not None:
                raise rejected from None
            raise

    def _transcribe(
        self,
        audio_path: str | Path,
        *,
        language: str | None = None,
        timestamps: bool = True,
        language_codes: list[str] | None = None,
    ) -> TranscriptResult:
        p = Path(audio_path).resolve()
        if not p.is_file():
            raise FileNotFoundError(f"Audio file not found: {p}")

        target_lang = language or self.language or AUTO_LANGUAGE
        codes = list(language_codes) if language_codes is not None else stt_language_codes(target_lang, getattr(self.settings, "effective_preferred_languages", None) or ())
        client = self._get_genai_client()

        # 오디오 길이 측정
        ff_bin = getattr(self.settings, "ffmpeg_bin", "ffmpeg")
        total_duration = get_audio_duration_sec(p, ffmpeg_bin=ff_bin)

        # gemini-3.5-transcribe는 분당 입력 토큰 한도가 10,000(10K TPM)으로 엄격함.
        # 오디오 1초 = 약 25.2토큰이므로, 240초(4분) 청크는 약 6,000토큰으로 10K 한도 내에 안전하게 안착.
        effective_chunk_duration = self.chunk_duration
        if self.model == STT_MODEL_35:
            effective_chunk_duration = min(self.chunk_duration, 240.0)
        elif is_live_stt_model(self.model):
            effective_chunk_duration = min(self.chunk_duration, LIVE_SESSION_MAX_SEC)

        # 청킹 분할
        with tempfile.TemporaryDirectory(prefix="claire_gemini_chunks_") as tmp_dir_str:
            tmp_dir = Path(tmp_dir_str)
            chunks = split_audio_into_chunks(
                p,
                chunk_duration_sec=effective_chunk_duration,
                ffmpeg_bin=ff_bin,
                tmp_dir=tmp_dir,
            )

            all_segments: list[TranscriptSegment] = []
            last_request_start = 0.0
            if is_live_stt_model(self.model):
                all_segments.extend(self._transcribe_live(client, chunks, codes, ff_bin))
                chunks = []

            for chunk_idx, (chunk_file, offset) in enumerate(chunks):
                # gemini-3.5-transcribe 10k TPM 분당 할당량 초과 방지를 위한 윈도우 페이싱
                if self.model == STT_MODEL_35 and last_request_start > 0:
                    elapsed = time.time() - last_request_start
                    if elapsed < 62.0:
                        pace_sleep = 62.0 - elapsed
                        logger.info(
                            "gemini-3.5-transcribe 10k TPM pacing: waiting %.1fs before chunk %d/%d...",
                            pace_sleep,
                            chunk_idx + 1,
                            len(chunks),
                        )
                        time.sleep(pace_sleep)

                last_request_start = time.time()
                segs = self._transcribe_single_file(
                    client=client,
                    audio_file=chunk_file,
                    target_lang=target_lang,
                    offset_sec=offset,
                    language_codes=codes,
                )
                all_segments.extend(segs)

        # 시간 순으로 정렬
        all_segments.sort(key=lambda s: s.start_sec)

        # 포맷팅된 전체 본문 조합
        formatted_lines: list[str] = []
        for s in all_segments:
            ts = s.format_timestamp()
            formatted_lines.append(f"[{ts}] {s.text}")

        full_text = "\n".join(formatted_lines)

        return TranscriptResult(
            full_text=full_text,
            segments=all_segments,
            language=target_lang,
            duration_sec=total_duration,
            provider="gemini",
            model=self.model,
        )
