"""HMAC-SHA256 request authentication matching Claire internal federation API."""

from __future__ import annotations

import hashlib
import hmac
import time
from pathlib import Path
from typing import Mapping

__all__ = [
    "MAX_REQUEST_AGE_SECONDS",
    "SERVICE_KEY_BYTES",
    "SIGNATURE_HEADER",
    "TIMESTAMP_HEADER",
    "ServiceKeyError",
    "load_service_key",
    "sign_request",
    "verify_request",
]

TIMESTAMP_HEADER = "x-claire-timestamp"
SIGNATURE_HEADER = "x-claire-signature"
MAX_REQUEST_AGE_SECONDS = 60
SERVICE_KEY_BYTES = 32


class ServiceKeyError(RuntimeError):
    """Raised when the service key file cannot be read or has an invalid length."""


def load_service_key(path: Path) -> bytes:
    """Read and validate the 32-byte shared HMAC service key."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ServiceKeyError(f"service key file is not readable: {path}") from exc
    if len(raw) != SERVICE_KEY_BYTES:
        raise ServiceKeyError(f"service key file must contain {SERVICE_KEY_BYTES} bytes: {path}")
    return raw


def sign_request(key: bytes, method: str, target: str, timestamp: str, body: bytes) -> str:
    """Compute the lowercase hex HMAC-SHA256 signature for one HTTP request."""
    message = "\n".join((method.upper(), target, timestamp, hashlib.sha256(body).hexdigest()))
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_request(key: bytes, *, method: str, target: str, headers: Mapping[str, str], body: bytes, now: float | None = None) -> bool:
    """Verify timestamp freshness and HMAC-SHA256 signature."""
    lowered = {k.lower(): v for k, v in headers.items()}
    raw_ts = (lowered.get(TIMESTAMP_HEADER) or "").strip()
    raw_sig = (lowered.get(SIGNATURE_HEADER) or "").strip().lower()
    if not raw_ts or not raw_sig or not raw_ts.isdigit():
        return False
    current = time.time() if now is None else now
    if abs(current - int(raw_ts)) > MAX_REQUEST_AGE_SECONDS:
        return False
    expected = sign_request(key, method, target, raw_ts, body)
    return hmac.compare_digest(raw_sig, expected)
