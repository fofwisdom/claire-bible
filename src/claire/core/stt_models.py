"""The speech-to-text (STT) models that the server administrator can select on /admin/providers.

- ``gemini-transcribe-live-1``: Live API (WebSocket, 16 kHz mono PCM, at most 10 minutes for each connection, utterance timestamps). The default model.
- ``gemini-transcribe-1``: Interactions API with an uploaded file (word timestamps). The same request as ``gemini-3.5-transcribe``.
- ``gemini-3.5-transcribe``: Interactions API, the model of earlier releases (10K input tokens for each minute).
"""

from __future__ import annotations

from collections.abc import Iterable
import re
from typing import Final

STT_MODEL_LIVE: Final = "gemini-transcribe-live-1"
STT_MODEL_FILE: Final = "gemini-transcribe-1"
STT_MODEL_35: Final = "gemini-3.5-transcribe"

# The display order of the selection; the first model is the default model.
STT_MODELS: Final[tuple[str, ...]] = (STT_MODEL_LIVE, STT_MODEL_FILE, STT_MODEL_35)
DEFAULT_STT_MODEL: Final = STT_MODEL_LIVE

LIVE_STT_MODELS: Final[frozenset[str]] = frozenset({STT_MODEL_LIVE})
INTERACTIONS_STT_MODELS: Final[frozenset[str]] = frozenset({STT_MODEL_FILE, STT_MODEL_35})
_GEMINI_STT_MODEL_RE: Final = re.compile(r"^gemini-[a-z0-9][a-z0-9._-]{1,80}$")


def is_gemini_transcribe_model_id(model: str) -> bool:
    """Return True when ``model`` is a well-formed Gemini transcribe model identifier."""
    clean = str(model or "").strip().lower()
    return bool(_GEMINI_STT_MODEL_RE.match(clean)) and "transcribe" in clean


def is_live_stt_model(model: str) -> bool:
    """Return True when ``model`` uses the Gemini Live WebSocket transcription protocol."""
    clean = str(model or "").strip()
    return clean in LIVE_STT_MODELS or "live" in clean.lower()


def is_supported_stt_model(model: str, *, extra_allowed: Iterable[str] = ()) -> bool:
    """Return True when ``model`` is in ``STT_MODELS`` or in dynamically discovered ``extra_allowed`` transcribe models."""
    clean = str(model or "").strip()
    if not clean:
        return False
    if clean in STT_MODELS:
        return True
    extra = {str(m).strip() for m in extra_allowed if str(m or "").strip()}
    return clean in extra and is_gemini_transcribe_model_id(clean)


def effective_stt_model(value: object, *, extra_allowed: Iterable[str] = ()) -> str:
    """Return the validated STT model for a stored value (empty means default)."""
    model = str(value or "").strip() or DEFAULT_STT_MODEL
    if not is_supported_stt_model(model, extra_allowed=extra_allowed):
        if is_gemini_transcribe_model_id(model):
            return model
        supported = list(STT_MODELS)
        for item in extra_allowed:
            clean = str(item or "").strip()
            if clean and clean not in supported and is_gemini_transcribe_model_id(clean):
                supported.append(clean)
        raise ValueError(f"unsupported STT model '{model}'; supported: {', '.join(supported)}")
    return model
