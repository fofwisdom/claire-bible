"""Rate limits of the agent extraction calls for each credential grant (security review LLM-2).

The calls are the same on each entry point: MCP (``extract_stage``, ``extract_read``, ``extract_submit``), the v1 API (``/api/v1/extraction/...``), and the web API (``/api/client-extraction/...``). All entry points count in the same buckets.

- ``stage``: the server fetches a URL, reads a file, or re-opens a document.
- ``read``: the server reads staged text.
- ``submit``: a dry run computes entity embeddings on the embedding provider; a commit writes the graph.

The key of a bucket is the grant of the caller: the account and the OAuth client of the access token (``Principal.client_id``, or the ``client_id`` of the token row in ``oauth_tokens``). Thus a new access token of the same grant (refresh) does not reset the count. A principal without an OAuth client (a browser session, or an account session token) uses the account and its credential (``Principal.credential_id``).

The window is a sliding window of ``EXTRACTION_RATE_WINDOW_SECONDS``. This limit is separate from the judgement protocol of the dry run, which has no round limit (``API_HTTP_CONTRACT.md``): a long run of dry rounds waits until the window has space.
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from .principal import Principal

__all__ = [
    "EXTRACTION_RATE_LIMITS",
    "EXTRACTION_RATE_WINDOW_SECONDS",
    "EXTRACT_READ_LIMIT_PER_WINDOW",
    "EXTRACT_STAGE_LIMIT_PER_WINDOW",
    "EXTRACT_SUBMIT_LIMIT_PER_WINDOW",
    "ExtractionBucket",
    "ExtractionRateLimited",
    "ExtractionRateLimiter",
    "check_extraction_rate",
    "extraction_rate_limiter",
    "grant_key",
    "oauth_client_of",
]

ExtractionBucket = Literal["stage", "read", "submit"]

# The length of the sliding window, in seconds.
EXTRACTION_RATE_WINDOW_SECONDS = 3600
# Server fetches (URL, file, re-open) for one grant in one window.
EXTRACT_STAGE_LIMIT_PER_WINDOW = 120
# Reads of staged text for one grant in one window (a long document needs some reads).
EXTRACT_READ_LIMIT_PER_WINDOW = 1200
# Dry runs and commits for one grant in one window (each dry run can compute embeddings).
EXTRACT_SUBMIT_LIMIT_PER_WINDOW = 600

EXTRACTION_RATE_LIMITS: dict[ExtractionBucket, int] = {
    "stage": EXTRACT_STAGE_LIMIT_PER_WINDOW,
    "read": EXTRACT_READ_LIMIT_PER_WINDOW,
    "submit": EXTRACT_SUBMIT_LIMIT_PER_WINDOW,
}


@dataclass(frozen=True, slots=True)
class ExtractionRateLimited:
    """The answer for a call over the limit of its bucket."""

    bucket: ExtractionBucket
    limit: int
    window_seconds: int
    retry_after_seconds: int

    @property
    def message(self) -> str:
        return f"Too many {self.bucket} calls for this grant: the limit is {self.limit} calls in {self.window_seconds} seconds. Try again after {self.retry_after_seconds} seconds."

    def to_dict(self) -> dict[str, Any]:
        return {"ok": False, "error": "rate_limited", "message": self.message, "bucket": self.bucket, "limit": self.limit, "window_seconds": self.window_seconds, "retry_after_seconds": self.retry_after_seconds}


def grant_key(principal: Principal, *, oauth_client_id: str | None) -> tuple[str, ...]:
    """The key of the grant of ``principal`` (see the module text). ``oauth_client_id`` is the OAuth client of the access token, or ``None`` when the credential is not an OAuth access token. The principal must have an account."""
    if principal.account_id is None:
        raise ValueError("an extraction rate limit needs an account")
    client = principal.client_id or oauth_client_id
    if client:
        return ("client", str(principal.account_id), str(client))
    return ("credential", str(principal.account_id), principal.channel, str(principal.credential_id))


_CLIENT_CACHE_MAX = 4096
_client_cache: dict[tuple[str, int, str], str | None] = {}
_client_cache_lock = threading.Lock()


def oauth_client_of(principal: Principal, *, db_file: str | Path) -> str | None:
    """The OAuth client of the bearer credential of ``principal`` from ``oauth_tokens`` in ``db_file``, or ``None`` (a cookie, an account session token, or no row)."""
    if principal.account_id is None or principal.channel != "bearer" or not principal.credential_id:
        return None
    if principal.client_id:
        return principal.client_id
    key = (str(db_file), int(principal.account_id), str(principal.credential_id))
    with _client_cache_lock:
        if key in _client_cache:
            return _client_cache[key]
    from ..ingest.client_extraction import resolve_oauth_client_id
    from ..store import db as dbm

    if not Path(db_file).is_file():
        return None
    conn = dbm.connect_existing(db_file, readonly=True)
    try:
        client = resolve_oauth_client_id(conn, account_id=int(principal.account_id), credential_id=principal.credential_id, credential_kind="bearer")
    finally:
        conn.close()
    with _client_cache_lock:
        if len(_client_cache) >= _CLIENT_CACHE_MAX:
            _client_cache.clear()
        _client_cache[key] = client
    return client


class ExtractionRateLimiter:
    """Sliding-window counters for each (bucket, grant). Thread safe; the state is in the memory of the API process (one worker)."""

    def __init__(self, *, limits: dict[ExtractionBucket, int] = EXTRACTION_RATE_LIMITS, window_seconds: int = EXTRACTION_RATE_WINDOW_SECONDS, clock: Callable[[], float] = time.monotonic) -> None:
        self._limits = dict(limits)
        self._window = int(window_seconds)
        self._clock = clock
        self._calls: dict[tuple[str, tuple[str, ...]], deque[float]] = {}
        self._lock = threading.Lock()

    def check(self, bucket: ExtractionBucket, principal: Principal, *, oauth_client_id: str | None) -> ExtractionRateLimited | None:
        """Count one call. Return ``None`` when the call is in the limit, or the refusal when the bucket is full (the refused call is not counted)."""
        limit = self._limits[bucket]
        key = (bucket, grant_key(principal, oauth_client_id=oauth_client_id))
        now = self._clock()
        with self._lock:
            calls = self._calls.setdefault(key, deque())
            while calls and calls[0] <= now - self._window:
                calls.popleft()
            if len(calls) >= limit:
                retry = max(1, math.ceil(calls[0] + self._window - now))
                return ExtractionRateLimited(bucket=bucket, limit=limit, window_seconds=self._window, retry_after_seconds=retry)
            calls.append(now)
            self._sweep(now)
            return None

    def _sweep(self, now: float) -> None:
        """Remove the keys whose calls are all out of the window, so the memory does not grow with old grants."""
        if len(self._calls) < 4096:
            return
        for key in [k for k, calls in self._calls.items() if not calls or calls[-1] <= now - self._window]:
            del self._calls[key]

    def reset(self) -> None:
        with self._lock:
            self._calls.clear()


extraction_rate_limiter = ExtractionRateLimiter()


def check_extraction_rate(bucket: ExtractionBucket, principal: Principal, *, db_file: str | Path) -> ExtractionRateLimited | None:
    """Count one call of ``bucket`` for the grant of ``principal`` on the process limiter. ``db_file`` is the main database, which has ``oauth_tokens``."""
    return extraction_rate_limiter.check(bucket, principal, oauth_client_id=oauth_client_of(principal, db_file=db_file))
