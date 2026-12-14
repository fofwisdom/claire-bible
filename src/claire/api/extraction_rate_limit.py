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
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from .principal import Principal

__all__ = [
    "EXTRACTION_ACCOUNT_RATE_LIMITS",
    "EXTRACTION_RATE_LIMITS",
    "EXTRACTION_RATE_WINDOW_SECONDS",
    "EXTRACT_ACCOUNT_READ_LIMIT_PER_WINDOW",
    "EXTRACT_ACCOUNT_STAGE_LIMIT_PER_WINDOW",
    "EXTRACT_ACCOUNT_SUBMIT_LIMIT_PER_WINDOW",
    "EXTRACT_READ_LIMIT_PER_WINDOW",
    "EXTRACT_STAGE_LIMIT_PER_WINDOW",
    "EXTRACT_SUBMIT_LIMIT_PER_WINDOW",
    "ExtractionBucket",
    "ExtractionRateLimited",
    "ExtractionRateLimiter",
    "MAX_TRACKED_KEYS",
    "check_extraction_rate",
    "extraction_rate_limiter",
    "grant_key",
    "oauth_client_of",
]

ExtractionBucket = Literal["stage", "read", "submit"]

# The length of the sliding window, in seconds.
EXTRACTION_RATE_WINDOW_SECONDS = 3600
# Maximum number of tracked (bucket, key) entries retained in memory (LRU-evicted after expired entries).
MAX_TRACKED_KEYS = 8192
# Server fetches (URL, file, re-open) for one grant in one window.
EXTRACT_STAGE_LIMIT_PER_WINDOW = 120
# Reads of staged text for one grant in one window (a long document needs some reads).
EXTRACT_READ_LIMIT_PER_WINDOW = 1200
# Dry runs and commits for one grant in one window (each dry run can compute embeddings).
EXTRACT_SUBMIT_LIMIT_PER_WINDOW = 600
# Aggregate per-account hourly ceilings across all grants of the same account.
EXTRACT_ACCOUNT_STAGE_LIMIT_PER_WINDOW = 240
EXTRACT_ACCOUNT_READ_LIMIT_PER_WINDOW = 2400
EXTRACT_ACCOUNT_SUBMIT_LIMIT_PER_WINDOW = 1200

EXTRACTION_RATE_LIMITS: dict[ExtractionBucket, int] = {
    "stage": EXTRACT_STAGE_LIMIT_PER_WINDOW,
    "read": EXTRACT_READ_LIMIT_PER_WINDOW,
    "submit": EXTRACT_SUBMIT_LIMIT_PER_WINDOW,
}

EXTRACTION_ACCOUNT_RATE_LIMITS: dict[ExtractionBucket, int] = {
    "stage": EXTRACT_ACCOUNT_STAGE_LIMIT_PER_WINDOW,
    "read": EXTRACT_ACCOUNT_READ_LIMIT_PER_WINDOW,
    "submit": EXTRACT_ACCOUNT_SUBMIT_LIMIT_PER_WINDOW,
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
    """Sliding-window counters for each (bucket, grant) and (bucket, account). Thread safe; the state is in the memory of the API process (one worker)."""

    def __init__(
        self,
        *,
        limits: dict[ExtractionBucket, int] = EXTRACTION_RATE_LIMITS,
        account_limits: dict[ExtractionBucket, int] = EXTRACTION_ACCOUNT_RATE_LIMITS,
        window_seconds: int = EXTRACTION_RATE_WINDOW_SECONDS,
        max_tracked_keys: int = MAX_TRACKED_KEYS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._limits = dict(limits)
        self._account_limits = dict(account_limits)
        self._window = int(window_seconds)
        self._max_keys = max(2, int(max_tracked_keys))
        self._clock = clock
        self._calls: OrderedDict[tuple[str, tuple[str, ...]], deque[float]] = OrderedDict()
        self._lock = threading.Lock()

    @staticmethod
    def _prune(calls: deque[float], cutoff: float) -> None:
        while calls and calls[0] <= cutoff:
            calls.popleft()

    def _evict(self, cutoff: float) -> None:
        """Remove expired entries first, then oldest LRU entries until at most ``_max_keys`` remain."""
        if len(self._calls) <= self._max_keys:
            return
        for key in [k for k, calls in self._calls.items() if not calls or calls[-1] <= cutoff]:
            del self._calls[key]
        while len(self._calls) > self._max_keys:
            self._calls.popitem(last=False)

    def check(self, bucket: ExtractionBucket, principal: Principal, *, oauth_client_id: str | None) -> ExtractionRateLimited | None:
        """Count one call in both the grant bucket and the account bucket. Return ``None`` when both are within limit, or the refusal when either bucket is full (the refused call is not counted in either)."""
        grant_limit = self._limits[bucket]
        account_limit = self._account_limits[bucket]
        g_key = (bucket, grant_key(principal, oauth_client_id=oauth_client_id))
        a_key = (bucket, ("account", str(principal.account_id)))
        now = self._clock()
        cutoff = now - self._window
        with self._lock:
            grant_calls = self._calls.get(g_key)
            if grant_calls is not None:
                self._prune(grant_calls, cutoff)
                self._calls.move_to_end(g_key)
            account_calls = self._calls.get(a_key)
            if account_calls is not None:
                self._prune(account_calls, cutoff)
                self._calls.move_to_end(a_key)
            if grant_limit <= 0:
                return ExtractionRateLimited(bucket=bucket, limit=grant_limit, window_seconds=self._window, retry_after_seconds=self._window)
            if grant_calls is not None and len(grant_calls) >= grant_limit:
                retry = max(1, math.ceil(grant_calls[0] + self._window - now))
                self._evict(cutoff)
                return ExtractionRateLimited(bucket=bucket, limit=grant_limit, window_seconds=self._window, retry_after_seconds=retry)
            if account_limit <= 0:
                return ExtractionRateLimited(bucket=bucket, limit=account_limit, window_seconds=self._window, retry_after_seconds=self._window)
            if account_calls is not None and len(account_calls) >= account_limit:
                retry = max(1, math.ceil(account_calls[0] + self._window - now))
                self._evict(cutoff)
                return ExtractionRateLimited(bucket=bucket, limit=account_limit, window_seconds=self._window, retry_after_seconds=retry)
            if grant_calls is None:
                grant_calls = deque()
                self._calls[g_key] = grant_calls
            if account_calls is None:
                account_calls = deque()
                self._calls[a_key] = account_calls
            grant_calls.append(now)
            account_calls.append(now)
            self._calls.move_to_end(g_key)
            self._calls.move_to_end(a_key)
            self._evict(cutoff)
            return None

    def reset(self) -> None:
        with self._lock:
            self._calls.clear()


extraction_rate_limiter = ExtractionRateLimiter()


def check_extraction_rate(bucket: ExtractionBucket, principal: Principal, *, db_file: str | Path) -> ExtractionRateLimited | None:
    """Count one call of ``bucket`` for the grant of ``principal`` on the process limiter. ``db_file`` is the main database, which has ``oauth_tokens``."""
    return extraction_rate_limiter.check(bucket, principal, oauth_client_id=oauth_client_of(principal, db_file=db_file))
