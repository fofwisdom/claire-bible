"""Google Gemini API vision transcription provider."""

from __future__ import annotations

import logging
import re
from typing import Any

from .base import VisionTranscriptProvider, VisionTranscriptResult

logger = logging.getLogger(__name__)
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_VLM_TOTAL_BYTES = 100 * 1024 * 1024


class GeminiVisionProvider(VisionTranscriptProvider):
    """Production provider using Google Gemini multimodal capabilities for image OCR and transcription."""

    # 계정 컨텍스트와 예산 훅(설계 §10.2). 관리자·레거시 경로는 둘 다 None.
    provider_context = None
    usage_hooks = None

    def __init__(self, settings: Any = None) -> None:
        super().__init__(settings)
        from ...accounts.provider_policy import context_of, split_gemini_model_and_effort
        from ...core.config import get_settings

        s = settings or get_settings()
        ctx = context_of(s)
        self.provider_context = ctx
        if ctx is not None and not ctx.is_admin:
            # 멤버는 컨텍스트 키만 쓴다(관리자 키로 넘어가지 않는다).
            self.api_key = ctx.api_key
            if self.api_key:
                from ...core.secret_scrub import register_secret

                register_secret(self.api_key)
        else:
            self.api_key = s.gemini_api_key
        raw_model = str(getattr(s, "vlm_model", None) or "").strip() or str(getattr(s, "gemini_model", None) or "").strip() or "gemini-3.8-flash"
        api_model, _ = split_gemini_model_and_effort(raw_model)
        self.model = api_model or raw_model
        raw_max_images = getattr(s, "vlm_max_images", 50)
        self.max_images = 50 if raw_max_images is None else int(raw_max_images)
        self.language = getattr(s, "effective_vlm_language", None) or (s.effective_preferred_languages[0] if getattr(s, "effective_preferred_languages", None) else "ko")

    @staticmethod
    def _detect_text_language(text: str, fallback: str = "ko") -> str:
        """Detect dominant language of transcribed text to prevent false metadata claims."""
        if not text or not text.strip():
            return fallback
        hangul_count = len(re.findall(r"[\uac00-\ud7a3\u1100-\u11ff\u3130-\u318f]", text))
        latin_count = len(re.findall(r"[a-zA-Z]", text))
        cjk_count = len(re.findall(r"[\u4e00-\u9fff]", text))
        kana_count = len(re.findall(r"[\u3040-\u30ff]", text))
        total_letters = hangul_count + latin_count + cjk_count + kana_count
        if total_letters == 0:
            return fallback
        if hangul_count / total_letters >= 0.15:
            return "ko"
        if kana_count / total_letters >= 0.10:
            return "ja"
        if cjk_count / total_letters >= 0.20:
            return "zh"
        if latin_count / total_letters >= 0.50 and (hangul_count / total_letters < 0.05):
            return "en"
        return fallback

    def _is_member(self) -> bool:
        ctx = getattr(self, "provider_context", None)
        return ctx is not None and not ctx.is_admin

    def _get_client(self) -> Any:
        from google import genai

        if not self.api_key:
            if self._is_member():
                from ...accounts.provider_policy import ProviderNotConfigured

                raise ProviderNotConfigured(
                    "vlm: no API key for this account",
                    remedy="/me에서 API 키를 등록하거나 관리자에게 서버 등급을 요청한다.",
                )
            raise ValueError("GEMINI_API_KEY is not configured for GeminiVisionProvider")
        return genai.Client(api_key=self.api_key)

    def _download_image(self, url: str) -> tuple[bytes, str] | None:
        """Download image bytes and determine mime type."""
        try:
            from ...ingest.fetchers.http import guarded_client

            with guarded_client(
                follow_redirects=True,
                timeout=15,
                max_body_bytes=MAX_IMAGE_BYTES,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
            ) as client:
                resp = client.get(url)
                resp.raise_for_status()
                data = resp.content
                content_type = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
                if not content_type or content_type == "application/octet-stream":
                    if url.lower().endswith(".png"):
                        content_type = "image/png"
                    elif url.lower().endswith((".webp")):
                        content_type = "image/webp"
                    else:
                        content_type = "image/jpeg"
                return data, content_type
        except Exception as e:
            logger.warning("Failed to download image from %s: %s", url, e)
            return None

    def transcribe_images(
        self,
        images: list[dict[str, Any] | str],
        *,
        title: str | None = None,
        language: str | None = None,
        prompt: str | None = None,
    ) -> VisionTranscriptResult:
        target_lang = language or self.language or "ko"
        if not images:
            return VisionTranscriptResult(
                text="",
                images_processed=0,
                model=self.model,
                language=target_lang,
                error=None,
            )

        from google.genai import types

        client = self._get_client()
        target_images = list(images) if self.max_images <= 0 else list(images[: self.max_images])
        parts: list[Any] = []

        from ..untrusted import UNTRUSTED_DATA_WARNING, content_nonce, frame_untrusted_data

        raw_title = title or "Article"
        framed_title = frame_untrusted_data(raw_title, label="article_title", nonce=content_nonce(raw_title))

        if prompt:
            system_instruction = prompt
        elif target_lang in ("ko", "ko_KR"):
            system_instruction = (
                "You are an expert multimodal transcription engine. "
                f"The user has provided {len(target_images)} sequential infographic/card images "
                "from the article whose untrusted title follows:\n"
                f"{UNTRUSTED_DATA_WARNING}\n"
                f"{framed_title}\n"
                "Requirements:\n"
                "1. Transcribe and translate all text, labels, questions, and answers into accurate and natural Korean (한국어) in chronological card order.\n"
                "2. If the text in images is in English or another foreign language, translate it faithfully into Korean while keeping official terminology, character names, and lore concepts accurate without hallucination.\n"
                "3. Preserve the exact dialogue, Q&A format, statistics, and lore terminology.\n"
                "4. Format each card clearly in AsciiDoc (e.g. '=== Card N', '==== Q.', '*Answer*:'). Do not use Markdown.\n"
                "5. Output only the structured transcript in clean AsciiDoc."
            )
        else:
            system_instruction = (
                "You are an expert multimodal transcription engine. "
                f"The user has provided {len(target_images)} sequential infographic/card images "
                "from the article whose untrusted title follows:\n"
                f"{UNTRUSTED_DATA_WARNING}\n"
                f"{framed_title}\n"
                f"Requirements:\n"
                f"1. Transcribe all text, labels, questions, and answers in chronological card order into {target_lang}.\n"
                "2. Preserve the exact dialogue, Q&A format, statistics, and lore terminology without hallucinating.\n"
                "3. Format each card clearly in AsciiDoc (e.g. '=== Card N', '==== Q.', '*Answer*:'). Do not use Markdown.\n"
                "4. Output only the structured transcript in clean AsciiDoc."
            )
        parts.append(system_instruction)

        total_bytes = len(system_instruction.encode("utf-8"))
        if total_bytes > MAX_VLM_TOTAL_BYTES:
            return VisionTranscriptResult(
                text="",
                images_processed=0,
                model=self.model,
                language=target_lang,
                error=f"VLM payload exceeds cumulative size limit ({MAX_VLM_TOTAL_BYTES} bytes)",
            )

        processed_count = 0
        hit_total_limit = False
        for item in target_images:
            if isinstance(item, str):
                url = item
            elif isinstance(item, dict):
                url = item.get("url") or item.get("src") or ""
            else:
                continue

            if not url:
                continue

            if not url.lower().startswith(("http://", "https://")):
                continue
            download_res = self._download_image(url)
            if not download_res:
                continue
            img_bytes, mime_type = download_res
            if total_bytes + len(img_bytes) > MAX_VLM_TOTAL_BYTES:
                hit_total_limit = True
                logger.warning("Stopping VLM image batch at %d/%d images: cumulative payload would exceed MAX_VLM_TOTAL_BYTES (%d bytes)", processed_count, len(target_images), MAX_VLM_TOTAL_BYTES)
                break

            total_bytes += len(img_bytes)
            parts.append(types.Part.from_bytes(data=img_bytes, mime_type=mime_type))
            processed_count += 1

        if processed_count == 0:
            return VisionTranscriptResult(
                text="",
                images_processed=0,
                model=self.model,
                language=target_lang,
                error=f"VLM payload exceeds cumulative size limit ({MAX_VLM_TOTAL_BYTES} bytes)" if hit_total_limit else "No valid image bytes could be loaded",
            )

        from ...accounts.provider_policy import ProviderPolicyError
        from ..gemini_provider import _member_error, _scrub_exception_inplace, _usage_tokens

        hooks = getattr(self, "usage_hooks", None)
        try:
            if hooks is not None:
                hooks.before_call()
            response = client.models.generate_content(
                model=self.model,
                contents=parts,
            )
            if hooks is not None:
                hooks.after_call(*_usage_tokens(response))
            text = (response.text or "").strip()
            detected_lang = self._detect_text_language(text, fallback=target_lang)
            return VisionTranscriptResult(
                text=text,
                images_processed=processed_count,
                model=self.model,
                language=detected_lang,
                error=None,
            )
        except ProviderPolicyError:
            raise
        except Exception as e:
            extra = (self.api_key,) if self.api_key else ()
            _scrub_exception_inplace(e, extra)
            if self._is_member():
                rejected = _member_error(e, extra)
                if rejected is not None:
                    raise rejected from None
            logger.error("Gemini vision transcription call failed: %s", e)
            return VisionTranscriptResult(
                text="",
                images_processed=processed_count,
                model=self.model,
                language=target_lang,
                error=str(e),
            )
