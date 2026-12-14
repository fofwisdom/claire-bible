"""HMAC-SHA256 request authentication matching Claire internal federation API.

Signature input (UTF-8, lines divided by ``\\n``)::

    {audience}\\n{METHOD}\\n{request target}\\n{timestamp}\\n{nonce}\\n{SHA-256 of the body, lowercase hex}

The daemon accepts only the audience ``AUDIENCE_MEDIA_DAEMON`` and its own key (``media_service.key``). Each nonce is accepted one time while its timestamp is fresh (``NonceCache``). The signer is ``src/claire/api/federation_internal.py``.
"""

from __future__ import annotations

import hashlib
import heapq
import hmac
import re
import threading
import time
from pathlib import Path
from typing import Literal, Mapping

__all__ = [
    "AUDIENCE_MEDIA_DAEMON",
    "MAX_NONCE_CACHE_ENTRIES",
    "MAX_REQUEST_AGE_SECONDS",
    "NONCE_HEADER",
    "SERVICE_KEY_BYTES",
    "SIGNATURE_HEADER",
    "TIMESTAMP_HEADER",
    "NonceCache",
    "ServiceKeyError",
    "load_service_key",
    "sign_request",
    "verify_request",
]

TIMESTAMP_HEADER = "x-claire-timestamp"
SIGNATURE_HEADER = "x-claire-signature"
NONCE_HEADER = "x-claire-nonce"
AUDIENCE_MEDIA_DAEMON = "claire-media-daemon"
MAX_REQUEST_AGE_SECONDS = 60
# The daemon keeps each accepted nonce until the timestamp of its request is stale. With this number of fresh nonces, it refuses new requests until some nonces are stale.
MAX_NONCE_CACHE_ENTRIES = 100_000
SERVICE_KEY_BYTES = 32
_NONCE_RE = re.compile(r"[0-9a-f]{32}")
_SIGNATURE_RE = re.compile(r"[0-9a-f]{64}")


class ServiceKeyError(RuntimeError):
    """Raised when the service key file cannot be read or has an invalid length."""


def load_service_key(path: Path) -> bytes:
    """Read and validate the 32-byte HMAC service key of the media channel."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ServiceKeyError(f"service key file is not readable: {path}") from exc
    if len(raw) != SERVICE_KEY_BYTES:
        raise ServiceKeyError(f"service key file must contain {SERVICE_KEY_BYTES} bytes: {path}")
    return raw


def sign_request(key: bytes, method: str, target: str, timestamp: str, body: bytes, *, audience: str, nonce: str) -> str:
    """Compute the lowercase hex HMAC-SHA256 signature for one HTTP request to the channel ``audience``."""
    message = "\n".join((audience, method.upper(), target, timestamp, nonce, hashlib.sha256(body).hexdigest()))
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).hexdigest()


class NonceCache:
    """The nonces of the accepted requests, each until the timestamp of its request is stale. Thread safe."""

    def __init__(self, *, max_age_seconds: int = MAX_REQUEST_AGE_SECONDS, capacity: int = MAX_NONCE_CACHE_ENTRIES) -> None:
        self._max_age = max_age_seconds
        self._capacity = capacity
        self._expiry: dict[str, int] = {}
        self._heap: list[tuple[int, str]] = []
        self._lock = threading.Lock()

    def __len__(self) -> int:
        return len(self._expiry)

    def accept(self, nonce: str, timestamp: int, now: float) -> Literal["accepted", "replayed", "full"]:
        """Record ``nonce``. Return ``replayed`` when the cache has the nonce, and ``full`` when the cache has no space."""
        with self._lock:
            while self._heap and self._heap[0][0] < now:
                _expiry, old = heapq.heappop(self._heap)
                if self._expiry.get(old, -1) < now:
                    self._expiry.pop(old, None)
            if nonce in self._expiry:
                return "replayed"
            if len(self._expiry) >= self._capacity:
                return "full"
            expiry = timestamp + self._max_age
            self._expiry[nonce] = expiry
            heapq.heappush(self._heap, (expiry, nonce))
            return "accepted"


def verify_request(key: bytes, *, method: str, target: str, headers: Mapping[str, str], body: bytes, nonces: NonceCache, now: float | None = None) -> bool:
    """Verify timestamp freshness, the HMAC-SHA256 signature for ``AUDIENCE_MEDIA_DAEMON``, and that the nonce is new."""
    lowered = {k.lower(): v for k, v in headers.items()}
    raw_ts = (lowered.get(TIMESTAMP_HEADER) or "").strip()
    raw_nonce = (lowered.get(NONCE_HEADER) or "").strip()
    raw_sig = (lowered.get(SIGNATURE_HEADER) or "").strip()
    if not raw_ts.isascii() or not raw_ts.isdigit() or len(raw_ts) > 12:
        return False
    if not _NONCE_RE.fullmatch(raw_nonce) or not _SIGNATURE_RE.fullmatch(raw_sig):
        return False
    current = time.time() if now is None else now
    if abs(current - int(raw_ts)) > MAX_REQUEST_AGE_SECONDS:
        return False
    expected = sign_request(key, method, target, raw_ts, body, audience=AUDIENCE_MEDIA_DAEMON, nonce=raw_nonce)
    if not hmac.compare_digest(raw_sig, expected):
        return False
    # The nonce is recorded only after the signature is valid: only a holder of the key can fill the cache. A full cache refuses the request (fail closed).
    return nonces.accept(raw_nonce, int(raw_ts), current) == "accepted"
