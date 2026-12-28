"""비디오 페처 — 메타데이터와 발행자 CC를 수집하고 필요할 때만 STT를 수행한다."""

from __future__ import annotations

import logging
import re
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ...accounts.provider_policy import ProviderPolicyError
from ...core.config import ProviderUnavailableError, Settings, find_ffmpeg_executable, get_settings
from ...extract.provider import emit_progress
from ...extract.table_budget import slice_document_text
from ...extract.transcript.factory import get_transcript_provider
from ...extract.transcript.gemini_stt import AUTO_LANGUAGE
from ...ontology.base import Document
from ..normalize import canonicalize_url, content_hash
from .base import FetchError, attach_usage_hooks, fetch_settings
from .captions import (
    CaptionAcquisition,
    acquire_caption,
    format_chapters,
    is_valid_speech_vtt,
)
from .ytdlp_proxy import harden_ytdlp_proxy, ytdlp_guarded_proxy

logger = logging.getLogger(__name__)

# Brightcove 플레이어 임베드 패턴 정규식 (여러 사이트가 쓰는 일반 플레이어; VMware Explore 전용 규칙은 project plugin claire.vmware_explore)
_BRIGHTCOVE_ACCOUNT_RE = re.compile(r"data-account=[\"'](\d+)[\"']", re.IGNORECASE)
_BRIGHTCOVE_VIDEO_RE = re.compile(r"data-video-id=[\"'](\d+)[\"']", re.IGNORECASE)
_HTML5_VIDEO_SRC_RE = re.compile(
    r"<video[^>]+src=[\"']([^\"']+)[\"']|<source[^>]+src=[\"']([^\"']+)[\"']",
    re.IGNORECASE,
)
_OG_VIDEO_RE = re.compile(
    r"<meta[^>]+property=[\"']og:video[\"'][^>]+content=[\"']([^\"']+)[\"']",
    re.IGNORECASE,
)


def resolve_video_target_url(url: str, html_text: str = "") -> str:
    """웹페이지 URL 또는 HTML 내용에서 yt-dlp가 직접 해석 가능한 표준 비디오/임베드 URL로 변환."""
    # 1. 일반 HTML 내 Brightcove 임베드 태그 탐색
    if html_text:
        acc_m = _BRIGHTCOVE_ACCOUNT_RE.search(html_text)
        vid_m = _BRIGHTCOVE_VIDEO_RE.search(html_text)
        if acc_m and vid_m:
            return f"https://players.brightcove.net/{acc_m.group(1)}/default_default/index.html?videoId={vid_m.group(1)}"

        # 2. HTML5 <video> 또는 og:video 추출
        v_src = _HTML5_VIDEO_SRC_RE.search(html_text)
        if v_src:
            src = v_src.group(1) or v_src.group(2)
            if src and src.startswith(("http://", "https://")):
                return src

        og_src = _OG_VIDEO_RE.search(html_text)
        if og_src:
            src = og_src.group(1)
            if src and src.startswith(("http://", "https://")):
                return src

    return url


def parse_ytdlp_extractor_args(args_str: str) -> dict[str, dict[str, list[str]]]:
    """'generic:impersonate,youtube:player_client=android' 등의 문자열을 yt-dlp extractor_args 딕셔너리로 변환."""
    if not args_str or not args_str.strip():
        return {}
    try:
        import yt_dlp.options

        parser = yt_dlp.options.create_parser()
        opts = parser.parse_args(["--extractor-args", args_str.strip()])[0]
        return opts.extractor_args or {}
    except Exception as e:
        logger.warning("Failed to parse extractor_args '%s': %s", args_str, e)
        return {"generic": {"impersonate": [""]}}


def _private_network_policy(settings: Any) -> tuple[bool, list[str]]:
    """The private network policy of the job (``CLAIRE_ALLOW_PRIVATE_NETWORKS``, ``CLAIRE_PRIVATE_NETWORK_ALLOWLIST``)."""
    allow_private = bool(getattr(settings, "allow_private_networks", False))
    raw_allowlist = getattr(settings, "private_network_allowlist", "") or ""
    if isinstance(raw_allowlist, str):
        allowlist = [item.strip() for item in raw_allowlist.split(",") if item.strip()]
    else:
        allowlist = [str(item).strip() for item in raw_allowlist if str(item).strip()]
    return allow_private, allowlist


def check_media_url(url: str, settings: Any) -> None:
    """Check a URL before yt-dlp reads it, with the shared guard of the HTTP fetchers (``http.check_url_safety``): only http(s), and no address that the private network policy refuses. Raise ``FetchError``."""
    from . import http as http_module

    allow_private, allowlist = _private_network_policy(settings)
    http_module.check_url_safety(url, allow_private=allow_private, allowlist=allowlist)


class _MediaDownloadLimits:
    """The limits of one yt-dlp media download for STT: play time, live streams, file size, and the addresses of the format URLs. ``reason`` keeps the first refusal."""

    def __init__(self, settings: Any) -> None:
        self.settings = settings
        self.max_duration_sec = int(settings.video_max_duration_sec)
        self.max_bytes = int(settings.video_max_download_bytes)
        self.reason: str | None = None
        self._checked_hosts: set[str] = set()

    def refuse(self, reason: str) -> str:
        if self.reason is None:
            self.reason = reason
        return reason

    def duration_reason(self, duration_sec: float | None, *, is_live: bool = False) -> str | None:
        if is_live:
            return "media download refused: the media is a live stream"
        if duration_sec is not None and duration_sec > self.max_duration_sec:
            return f"media download refused: play time {duration_sec:.0f} s exceeds CLAIRE_VIDEO_MAX_DURATION_SEC ({self.max_duration_sec} s)"
        return None

    def match_filter(self, info: dict[str, Any], *, incomplete: bool = False) -> str | None:
        """yt-dlp ``match_filter``: a text skips the download."""
        if incomplete:
            return None
        duration = info.get("duration")
        reason = self.duration_reason(float(duration) if isinstance(duration, (int, float)) else None, is_live=bool(info.get("is_live")))
        if reason:
            return self.refuse(reason)
        urls: list[Any] = [info.get("url"), info.get("manifest_url"), info.get("fragment_base_url")]
        for frag in info.get("fragments") or []:
            if isinstance(frag, dict):
                urls.append(frag.get("url"))
        for fmt in info.get("formats") or []:
            if isinstance(fmt, dict):
                urls.extend((fmt.get("url"), fmt.get("manifest_url"), fmt.get("fragment_base_url")))
                for frag in fmt.get("fragments") or []:
                    if isinstance(frag, dict):
                        urls.append(frag.get("url"))
        for media_url in urls:
            if media_url is None:
                continue
            if not isinstance(media_url, str) or not media_url.strip():
                continue
            if not media_url.lower().startswith(("http://", "https://")):
                return self.refuse(f"media download refused: non-http(s) URL {media_url!r}")
            host = urlsplit(media_url).hostname or ""
            if host in self._checked_hosts:
                continue
            try:
                check_media_url(media_url, self.settings)
            except FetchError as exc:
                return self.refuse(f"media download refused: {exc}")
            self._checked_hosts.add(host)
        return None

    def progress_hook(self, status: dict[str, Any]) -> None:
        """yt-dlp progress hook: stop a download that grows past the size limit (also without ``Content-Length``)."""
        downloaded = status.get("downloaded_bytes")
        if isinstance(downloaded, (int, float)) and downloaded > self.max_bytes:
            raise FetchError(self.refuse(f"media download refused: the file exceeds CLAIRE_VIDEO_MAX_DOWNLOAD_BYTES ({self.max_bytes} bytes)"))

    def apply(self, opts: dict[str, Any]) -> dict[str, Any]:
        opts["max_filesize"] = self.max_bytes
        opts["match_filter"] = self.match_filter
        opts["progress_hooks"] = [*opts.get("progress_hooks", []), self.progress_hook]
        opts["noplaylist"] = True
        opts["playlistend"] = 1
        return opts


def fetch_video(
    url: str,
    *,
    full_content: bool = False,
    preferred_languages: list[str] | None = None,
    settings: Settings | None = None,
    media_url: str | None = None,
) -> Document:
    """비디오 URL에서 메타데이터와 CC 또는 STT를 추출하여 Document를 생성한다.

    The media service of the core (``claire.plugin_sdk.fetch_media``). ``media_url`` is the URL that yt-dlp reads when a plugin knows it (for example a Brightcove player URL); the document keeps ``url``.
    """
    settings = fetch_settings(settings, get_settings)
    target_langs = (
        preferred_languages
        if preferred_languages is not None
        else settings.effective_preferred_languages
    )

    emit_progress("발행자 CC 확인 및 필요 시 STT 처리 중…")
    resolved_url = media_url or resolve_video_target_url(url)
    # yt-dlp reads only an http(s) URL that the private network policy allows (SSRF guard of the HTTP fetchers).
    check_media_url(resolved_url, settings)

    ext_args = parse_ytdlp_extractor_args(
        getattr(settings, "ytdlp_extractor_args", "generic:impersonate")
    )

    # 1. yt-dlp 라이브러리 사용 시도
    info: dict[str, Any] = {}
    has_ytdlp = False
    caption = CaptionAcquisition()
    try:
        import yt_dlp

        has_ytdlp = True
        ydl_opts = {
            "quiet": True,
            "noprogress": True,
            "no_warnings": True,
            "skip_download": True,
            "writesubtitles": True,
            "writeautomaticsub": True,
            "subtitleslangs": target_langs,
            "noplaylist": True,
            "playlistend": 1,
        }
        if ext_args:
            ydl_opts["extractor_args"] = ext_args

        with ytdlp_guarded_proxy(settings) as proxy_url:
            ydl_opts["proxy"] = proxy_url
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                harden_ytdlp_proxy(ydl, proxy_url)
                try:
                    info = ydl.extract_info(resolved_url, download=False) or {}
                except Exception as e:
                    logger.warning("yt-dlp metadata extraction failed for %s: %s", resolved_url, e)
                    # 원본 URL로 재시도
                    if resolved_url != url:
                        try:
                            check_media_url(url, settings)
                            info = ydl.extract_info(url, download=False) or {}
                        except Exception:  # noqa: BLE001
                            pass
                if info:
                    caption = acquire_caption(info, target_langs, ydl)
    except ImportError:
        logger.info("yt-dlp is not installed, falling back to minimal video fetch")

    if caption.status == "download_failed":
        raise FetchError(
            "Advertised caption download failed "
            f"({caption.error or 'unknown caption download error'})"
        )

    title = resolve_media_title(url, str(info.get("title") or ""))
    uploader = str(info.get("uploader") or info.get("channel") or "").strip()
    description = str(info.get("description") or "").strip()
    duration_val = info.get("duration")
    duration_sec = float(duration_val) if duration_val is not None else 0.0
    tags = info.get("tags") or info.get("categories") or []
    chapters = info.get("chapters") or []
    formatted_chapters = format_chapters(chapters)

    transcript_text = caption.text
    segments_data: list[dict] = []

    # 2. 유효한 CC가 없고 전사 활성화(CLAIRE_ENABLE_VIDEO_TRANSCRIPTION=1) 시 오디오 STT 실행
    stt_error_msg: str | None = None
    cached_used: bool = False
    cached_saved: bool = False
    is_stt: bool = False
    stt_language: str | None = None
    if not transcript_text and settings.enable_video_transcription:
        from ...store.video_cache import (
            delete_cached_video_file,
            get_cached_video_file,
            save_video_file_to_cache,
        )

        effective_data_dir = getattr(settings, "data_dir", None)
        cached_file: Path | None = None
        if effective_data_dir:
            cached_file = get_cached_video_file(
                effective_data_dir,
                url,
                canonical_url=resolved_url,
                max_age_sec=getattr(settings, "video_cache_ttl_sec", 259200),
            )
            if cached_file:
                logger.info("Using cached video media file: %s for %s", cached_file, url)
                cached_used = True

        ffmpeg_exec = find_ffmpeg_executable(settings.ffmpeg_bin)
        if not ffmpeg_exec:
            stt_error_msg = f"ffmpeg binary not found ({settings.ffmpeg_bin})"
            logger.info("ffmpeg binary not found (%s), skipping audio extraction", settings.ffmpeg_bin)
        else:
            if cached_file:
                # 1. 캐시된 미디어가 있으면 다운로드 없이 즉시 STT 실행 시도
                try:
                    stt_provider = get_transcript_provider(settings)
                    attach_usage_hooks(stt_provider, settings)
                    lang_code = str(settings.stt_language or "").strip() or AUTO_LANGUAGE
                    stt_result = stt_provider.transcribe(
                        cached_file, language=lang_code, timestamps=True
                    )
                    transcript_text = stt_result.full_text
                    segments_data = [s.model_dump() for s in stt_result.segments]
                    if not transcript_text:
                        stt_error_msg = "Cached STT returned empty transcript"
                        if effective_data_dir:
                            delete_cached_video_file(effective_data_dir, url, canonical_url=resolved_url)
                        cached_file = None
                    else:
                        is_stt = True
                        stt_language = lang_code
                        # 전사 성공 시 사용 완료된 캐시 정리
                        if effective_data_dir:
                            delete_cached_video_file(effective_data_dir, url, canonical_url=resolved_url)
                except (ProviderUnavailableError, ProviderPolicyError):
                    raise
                except Exception as e:
                    stt_error_msg = f"{type(e).__name__}: {e}"
                    logger.warning("Cached audio STT transcription failed for %s: %s", url, e)
                    # 손상되었거나 전사에 실패한 캐시 파일은 즉시 정리
                    if effective_data_dir:
                        delete_cached_video_file(effective_data_dir, url, canonical_url=resolved_url)
                    cached_file = None

            # 2. 캐시가 없거나 캐시 STT가 실패한 경우, yt-dlp로 원격 스트림 다운로드 진행
            limits = _MediaDownloadLimits(settings)
            limit_reason = limits.duration_reason(duration_sec or None, is_live=bool(info.get("is_live"))) if not transcript_text and has_ytdlp else None
            if limit_reason:
                stt_error_msg = limit_reason
                logger.info("Audio download skipped for %s: %s", url, limit_reason)
            elif not transcript_text and has_ytdlp:
                with tempfile.TemporaryDirectory(prefix="claire_audio_") as tmp_dir:
                    tmp_out = Path(tmp_dir) / "audio.%(ext)s"
                    audio_opts = limits.apply({
                        "format": "ba[protocol!*=dash]/ba/b[height<=360]/b[height<=480]/b",
                        "outtmpl": str(tmp_out),
                        "ffmpeg_location": ffmpeg_exec,
                        "quiet": True,
                        "no_warnings": True,
                        "retries": 5,
                        "fragment_retries": 10,
                    })
                    if ext_args:
                        audio_opts["extractor_args"] = ext_args
                    downloaded_file: Path | None = None
                    try:
                        import yt_dlp

                        with ytdlp_guarded_proxy(settings) as proxy_url:
                            audio_opts["proxy"] = proxy_url
                            audio_opts["hls_prefer_native"] = True
                            try:
                                with yt_dlp.YoutubeDL(audio_opts) as ydl:
                                    harden_ytdlp_proxy(ydl, proxy_url)
                                    ydl.download([resolved_url])
                            except Exception as dl_err:
                                if limits.reason:
                                    raise FetchError(limits.reason) from dl_err
                                logger.debug("Primary audio format download failed, trying fallback: %s", dl_err)
                                fallback_opts = dict(audio_opts)
                                fallback_opts["format"] = "ba/b[height<=360]/b"
                                fallback_opts["proxy"] = proxy_url
                                fallback_opts["hls_prefer_native"] = True
                                with yt_dlp.YoutubeDL(fallback_opts) as ydl:
                                    harden_ytdlp_proxy(ydl, proxy_url)
                                    ydl.download([resolved_url])
                        if limits.reason:
                            raise FetchError(limits.reason)

                        # 다운로드된 오디오 파일 탐색 (.mp3, .m4a, .mp4 등)
                        audio_candidates = [
                            p for p in Path(tmp_dir).glob("audio.*")
                            if p.is_file() and not p.name.endswith((".part", ".ytdl"))
                        ]
                        if audio_candidates:
                            downloaded_file = audio_candidates[0]
                            stt_provider = get_transcript_provider(settings)
                            attach_usage_hooks(stt_provider, settings)
                            lang_code = str(settings.stt_language or "").strip() or AUTO_LANGUAGE
                            stt_result = stt_provider.transcribe(
                                downloaded_file, language=lang_code, timestamps=True
                            )
                            transcript_text = stt_result.full_text
                            segments_data = [s.model_dump() for s in stt_result.segments]
                            if not duration_sec and stt_result.duration_sec:
                                duration_sec = stt_result.duration_sec
                            if not transcript_text:
                                stt_error_msg = "STT provider returned empty transcript"
                            else:
                                is_stt = True
                                stt_language = lang_code
                                # 적재 성공 시 기존 캐시가 있다면 정리
                                if effective_data_dir:
                                    delete_cached_video_file(effective_data_dir, url, canonical_url=resolved_url)
                    except (ProviderUnavailableError, ProviderPolicyError):
                        raise
                    except Exception as e:
                        stt_error_msg = f"{type(e).__name__}: {e}"
                        logger.warning("Audio extraction & STT failed for %s: %s", url, e)
                    finally:
                        # 다운로드는 성공했으나 STT 또는 처리가 실패한 경우 사흘(3일)간 캐시 저장!
                        if not transcript_text and downloaded_file and downloaded_file.is_file() and effective_data_dir:
                            saved_path = save_video_file_to_cache(
                                effective_data_dir,
                                url,
                                downloaded_file,
                                canonical_url=resolved_url,
                            )
                            if saved_path:
                                cached_saved = True
                                logger.info("Saved downloaded video media to 3-day cache: %s", saved_path)

    transcript_source = caption.source if caption.status == "available" else None
    if is_stt:
        transcript_source = "stt"

    # 3. 텍스트 본문 결합 구성
    sections: list[str] = []
    if duration_sec > 0:
        mins = int(duration_sec // 60)
        secs = int(duration_sec % 60)
        sections.append(f"재생 시간: {mins}분 {secs}초 ({duration_sec:.1f}초)")

    if formatted_chapters:
        sections.append(f"[영상 챕터]\n{formatted_chapters}")

    if transcript_text:
        header = "[영상 음성 전사 (STT)]" if is_stt else "[영상 자막]"
        sections.append(f"{header}\n{transcript_text}")
    if not transcript_text:
        if not settings.enable_video_transcription:
            sections.append("[영상 자막]\n(비디오 음성 전사 기능이 비활성화되어 있습니다. CLAIRE_ENABLE_VIDEO_TRANSCRIPTION=1 설정 시 생성됩니다.)")
        elif stt_error_msg:
            cached_notice = " (다운로드된 영상 미디어는 사흘간 로컬 캐시로 안전하게 보관되며, 재적재 시 즉시 재사용됩니다.)" if cached_saved else ""
            sections.append(f"[영상 자막]\n(음성 전사 처리 중 오류가 발생했습니다: {stt_error_msg}{cached_notice})")
        else:
            sections.append("[영상 자막]\n(추출된 자막이 없거나 음성 추출이 지원되지 않는 스트림입니다.)")

    if description:
        sections.append(f"[영상 설명]\n{description}")

    if tags and isinstance(tags, list):
        sections.append(f"[태그]\n{', '.join(str(t) for t in tags if t)}")

    full_text_blob = "\n\n".join(sections).strip()
    if not full_text_blob:
        raise FetchError(f"Failed to extract video details for {url}")

    video_budget = getattr(settings, "video_max_extract_chars", 200000)
    budget = 0 if full_content else video_budget
    raw_text, is_truncated, orig_chars, raw_chars = slice_document_text(
        full_text_blob, budget, strategy=settings.slicing_strategy
    )

    canonical = canonicalize_url(info.get("webpage_url") or url)

    # STT 절단 여부 판정: 글자 수 상한 슬라이싱 또는 120초 이상의 전사 구간 누락
    stt_duration_gap = False
    if is_stt and duration_sec > 0 and segments_data:
        last_seg_end = float(segments_data[-1].get("end_sec", 0.0))
        if (duration_sec - last_seg_end) > 120.0:
            stt_duration_gap = True
    stt_truncated = bool(is_stt and (is_truncated or stt_duration_gap))

    doc = Document(
        url=url,
        canonical_url=canonical,
        title=title,
        author=None,
        raw_text=raw_text,
        source_type="video",
        content_hash=content_hash(full_text_blob),
        partial=bool(not transcript_text or is_truncated),
        meta={
            "video_channel": uploader or None,
            "duration_sec": duration_sec,
            "chapters": [
                {
                    "title": ch.get("title"),
                    "start_time": ch.get("start_time"),
                    "end_time": ch.get("end_time"),
                }
                for ch in chapters
                if isinstance(ch, dict)
            ]
            if chapters
            else [],
            "has_transcript": bool(transcript_text),
            "transcript_segments": segments_data,
            "resolved_stream_url": resolved_url if resolved_url != url else None,
            "raw_truncated": is_truncated,
            "orig_chars": orig_chars,
            "raw_chars": raw_chars,
            "stt_error": stt_error_msg,
            "video_cached": cached_saved or cached_used,
            "video_cache_used": cached_used,
            "is_stt": is_stt,
            "stt": is_stt,
            "stt_language": stt_language,
            "stt_truncated": stt_truncated,
            "stt_orig_chars": orig_chars if is_stt else None,
            "stt_raw_chars": raw_chars if is_stt else None,
            "stt_duration_gap": stt_duration_gap,
            "transcript_source": transcript_source,
            "caption_status": caption.status,
            "caption_language": caption.language,
            "caption_format": caption.format,
            "caption_content_hash": caption.content_hash,
            "caption_error": caption.error,
        },
    )
    return doc

MEDIA_EXTENSIONS = (
    # Video
    ".mp4", ".m3u8", ".mpd", ".webm", ".mov", ".mkv", ".avi", ".ts", ".m4v", ".flv",
    # Audio
    ".mp3", ".m4a", ".wav", ".aac", ".flac", ".ogg", ".opus", ".wma",
)


def is_video_or_audio_url(url: str) -> bool:
    """비디오 또는 오디오 미디어 URL인지 판별 (경로 및 쿼리 파라미터 파일명 포함)."""
    if not url:
        return False
    from urllib.parse import parse_qsl, unquote, urlsplit
    from ..hosts import host_matches_any, url_host

    try:
        parsed = urlsplit(url)
        host = url_host(url)
        path = (parsed.path or "").lower()
        if host_matches_any(host, ("brightcove.net", "*.brightcove.net")):
            return True
        # Media host hints: hosts for which yt-dlp is the complete fetcher (INGEST_ADAPTER_PLUGIN_DESIGN.md PL-D2). Naver Clip has its own project plugin (claire.naver_clip).
        if host_matches_any(host, ("vimeo.com", "*.vimeo.com", "tiktok.com", "*.tiktok.com", "chzzk.naver.com")):
            return True
        if host_matches_any(host, ("instagram.com", "*.instagram.com")) and "/reel" in path:
            return True
        # 1. 경로 확장자 검사
        if any(path.endswith(ext) for ext in MEDIA_EXTENSIONS):
            return True
        # 2. 쿼리 파라미터 검사 (MinIO, S3, CDN download 링크 등)
        if parsed.query:
            for _, val in parse_qsl(parsed.query, keep_blank_values=True):
                v_clean = unquote(val).lower().split("?")[0].split("#")[0].strip()
                if any(v_clean.endswith(ext) for ext in MEDIA_EXTENSIONS):
                    return True
        return False
    except Exception:
        return False


def resolve_media_title(url: str, raw_title: str | None = None) -> str:
    """영상/오디오 제목이 'download'나 빈 값 등 무의미한 generic 단어일 경우 파일명 기반으로 보정."""
    title = (raw_title or "").strip()
    generic_titles = {"download", "video", "media", "audio", "untitled", "default", "stream", "index"}
    if title and title.lower() not in generic_titles:
        return title

    from urllib.parse import parse_qsl, unquote, urlsplit
    try:
        parsed = urlsplit(url)
        # 1. 쿼리 파라미터 탐색 (prefix, filename, file, key 등)
        if parsed.query:
            q_dict = dict(parse_qsl(parsed.query, keep_blank_values=True))
            for candidate_key in ("filename", "file", "prefix", "key", "name", "object", "path"):
                if candidate_key in q_dict:
                    val = unquote(q_dict[candidate_key]).strip().split("?")[0].split("#")[0]
                    cand_stem = Path(val).stem
                    if cand_stem and cand_stem.lower() not in generic_titles:
                        return cand_stem
            for _, val in parse_qsl(parsed.query, keep_blank_values=True):
                val_unquoted = unquote(val).strip().split("?")[0].split("#")[0]
                cand_stem = Path(val_unquoted).stem
                if cand_stem and cand_stem.lower() not in generic_titles:
                    if any(val_unquoted.lower().endswith(ext) for ext in MEDIA_EXTENSIONS):
                        return cand_stem

        # 2. 경로 stem 탐색
        path_stem = Path(parsed.path).stem
        if path_stem and path_stem.lower() not in generic_titles:
            return path_stem
    except Exception:
        pass

    return title or "Video"


from .base import BaseFetcher


class VideoFetcher(BaseFetcher):
    @classmethod
    def can_handle(cls, url: str) -> bool:
        return is_video_or_audio_url(url)

    @classmethod
    def name(cls) -> str:
        return "video"

    @classmethod
    def fetch(cls, url: str, **kwargs) -> Document:
        return fetch_video(url, **kwargs)
