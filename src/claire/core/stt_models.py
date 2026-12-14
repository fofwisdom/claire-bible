"""The speech-to-text (STT) models that the server administrator can select on /admin/providers.

- ``gemini-transcribe-live-1``: Live API (WebSocket, 16 kHz mono PCM, at most 10 minutes for each connection, utterance timestamps). The default model.
- ``gemini-transcribe-1``: Interactions API with an uploaded file (word timestamps). The same request as ``gemini-3.5-transcribe``.
- ``gemini-3.5-transcribe``: Interactions API, the model of earlier releases (10K input tokens for each minute).
"""

from __future__ import annotations

from typing import Final

STT_MODEL_LIVE: Final = "gemini-transcribe-live-1"
STT_MODEL_FILE: Final = "gemini-transcribe-1"
STT_MODEL_35: Final = "gemini-3.5-transcribe"

# The display order of the selection; the first model is the default model.
STT_MODELS: Final[tuple[str, ...]] = (STT_MODEL_LIVE, STT_MODEL_FILE, STT_MODEL_35)
DEFAULT_STT_MODEL: Final = STT_MODEL_LIVE

LIVE_STT_MODELS: Final[frozenset[str]] = frozenset({STT_MODEL_LIVE})
INTERACTIONS_STT_MODELS: Final[frozenset[str]] = frozenset({STT_MODEL_FILE, STT_MODEL_35})


def effective_stt_model(value: object) -> str:
    """The STT model of a stored value: an empty value is the default model. A value that is not in ``STT_MODELS`` raises ``ValueError`` (no other model is used in its place)."""
    model = str(value or "").strip() or DEFAULT_STT_MODEL
    if model not in STT_MODELS:
        raise ValueError(f"unsupported STT model '{model}'; supported: {', '.join(STT_MODELS)}")
    return model
