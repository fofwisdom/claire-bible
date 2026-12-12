"""The stored translations, the use of the translation service, and the translation setting of each account (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md FNU4): three tables of ``client.db`` (version 21).

- ``translation_cache``: the answer of a translation service for one set of texts, one target language, and one service. A second reader of the same post in the same language makes no second request to the service. The key is a hash: the table has no source text and no account.
- ``translation_usage``: the number of requests and of characters that an account sent to a service on one UTC day. The daily limit of an account and the numbers on ``/admin/translation`` come from it.
- ``translation_account_settings``: the automatic translation of an account (``AUTO_MODES``). An account without a row has ``off``.

Only this module reads and writes the three tables. A row of the cache that no reader used for ``CACHE_DAYS`` goes; a day of the use record goes after ``USAGE_DAYS``.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Final

CACHE_DAYS: Final = 30
USAGE_DAYS: Final = 90
# The removal of old rows runs with a write, one time in this number of seconds at most.
PRUNE_INTERVAL_SECONDS: Final = 3600.0
_last_prune: list[float] = [0.0]
# The automatic translation of an account. ``off``: only the button translates. ``unlisted``: a post in a language that is not in the preferred languages of the account. ``not_first``: a post in each language that is not the first preferred language.
AUTO_OFF: Final = "off"
AUTO_UNLISTED: Final = "unlisted"
AUTO_NOT_FIRST: Final = "not_first"
AUTO_MODES: Final[tuple[str, ...]] = (AUTO_OFF, AUTO_UNLISTED, AUTO_NOT_FIRST)


@dataclass(frozen=True, slots=True)
class CachedTranslation:
    """A stored answer. ``texts`` are the translated HTML texts in the order of the request, as the service gave them (not cleaned)."""

    provider: str
    target_language: str
    source_language: str | None
    texts: tuple[str, ...]
    characters: int


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Make the three tables. Idempotent (A3)."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS translation_cache (
            cache_key TEXT PRIMARY KEY,
            provider TEXT NOT NULL,
            target_language TEXT NOT NULL,
            source_language TEXT,
            texts_json TEXT NOT NULL,
            characters INTEGER NOT NULL,
            created_at REAL NOT NULL,
            last_used_at REAL NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_translation_cache_used ON translation_cache(last_used_at)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS translation_usage (
            day TEXT NOT NULL,
            account_id INTEGER NOT NULL,
            provider TEXT NOT NULL,
            requests INTEGER NOT NULL DEFAULT 0,
            characters INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (day, account_id, provider)
        )
        """
    )
    modes = ", ".join(f"'{mode}'" for mode in AUTO_MODES)
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS translation_account_settings (
            account_id INTEGER PRIMARY KEY,
            auto_mode TEXT NOT NULL CHECK (auto_mode IN ({modes})),
            updated_at REAL NOT NULL
        )
        """
    )


def cache_key(provider: str, target: str, source: str | None, texts: Sequence[str]) -> str:
    """The key of one request: the service, the target language, the source language that the request names (``None``: the service detects it), and the texts."""
    digest = hashlib.sha256()
    for part in (provider, target.lower(), "" if source is None else source.lower(), str(len(texts))):
        digest.update(part.encode("utf-8"))
        digest.update(b"\x00")
    for text in texts:
        digest.update(hashlib.sha256(text.encode("utf-8")).digest())
    return digest.hexdigest()


def utc_day(now: float) -> str:
    return datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%d")


def get(conn: sqlite3.Connection, key: str, *, now: float | None = None) -> CachedTranslation | None:
    """The stored answer of a key, or ``None``. A read records the use, so that the row stays. The caller commits."""
    row = conn.execute("SELECT provider, target_language, source_language, texts_json, characters FROM translation_cache WHERE cache_key=?", (key,)).fetchone()
    if row is None:
        return None
    try:
        texts = json.loads(str(row[3]))
    except ValueError:
        return None
    if not isinstance(texts, list) or not all(isinstance(text, str) for text in texts):
        return None
    conn.execute("UPDATE translation_cache SET last_used_at=? WHERE cache_key=?", (time.time() if now is None else now, key))
    return CachedTranslation(provider=str(row[0]), target_language=str(row[1]), source_language=None if row[2] is None else str(row[2]), texts=tuple(texts), characters=int(row[4]))


def put(conn: sqlite3.Connection, key: str, *, provider: str, target_language: str, source_language: str | None, texts: Sequence[str], characters: int, now: float | None = None) -> None:
    """Store the answer of a service. The caller commits."""
    stamp = time.time() if now is None else now
    conn.execute(
        "INSERT INTO translation_cache (cache_key, provider, target_language, source_language, texts_json, characters, created_at, last_used_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(cache_key) DO UPDATE SET provider=excluded.provider, target_language=excluded.target_language, source_language=excluded.source_language, texts_json=excluded.texts_json, characters=excluded.characters, last_used_at=excluded.last_used_at",
        (key, provider, target_language, source_language, json.dumps(list(texts), ensure_ascii=False), int(characters), stamp, stamp),
    )
    prune(conn, now=stamp)


def record_use(conn: sqlite3.Connection, *, account_id: int, provider: str, characters: int, now: float | None = None) -> None:
    """Add one request with its characters to the day of the account. The caller commits."""
    stamp = time.time() if now is None else now
    conn.execute(
        "INSERT INTO translation_usage (day, account_id, provider, requests, characters) VALUES (?, ?, ?, 1, ?) "
        "ON CONFLICT(day, account_id, provider) DO UPDATE SET requests=requests+1, characters=characters+excluded.characters",
        (utc_day(stamp), int(account_id), provider, int(characters)),
    )


def characters_today(conn: sqlite3.Connection, account_id: int, *, now: float | None = None) -> int:
    """The characters that the account sent to the services on the current UTC day."""
    row = conn.execute("SELECT COALESCE(SUM(characters), 0) FROM translation_usage WHERE day=? AND account_id=?", (utc_day(time.time() if now is None else now), int(account_id))).fetchone()
    return int(row[0])


def usage_summary(conn: sqlite3.Connection, *, now: float | None = None, days: int = 30) -> dict[str, int]:
    """The sums for ``/admin/translation``: the requests and the characters of the current UTC day and of the last ``days`` days, and the number of stored translations."""
    stamp = time.time() if now is None else now
    today = utc_day(stamp)
    since = utc_day(stamp - (days - 1) * 86400.0)
    day_row = conn.execute("SELECT COALESCE(SUM(requests), 0), COALESCE(SUM(characters), 0) FROM translation_usage WHERE day=?", (today,)).fetchone()
    span_row = conn.execute("SELECT COALESCE(SUM(requests), 0), COALESCE(SUM(characters), 0) FROM translation_usage WHERE day>=?", (since,)).fetchone()
    cached = conn.execute("SELECT COUNT(*) FROM translation_cache").fetchone()
    return {"requests_today": int(day_row[0]), "characters_today": int(day_row[1]), "requests_30_days": int(span_row[0]), "characters_30_days": int(span_row[1]), "stored_translations": int(cached[0])}


def prune(conn: sqlite3.Connection, *, now: float | None = None, force: bool = False) -> None:
    """Delete the stored answers that no reader used for ``CACHE_DAYS`` and the use records older than ``USAGE_DAYS``. The caller commits."""
    stamp = time.time() if now is None else now
    if not force and stamp - _last_prune[0] < PRUNE_INTERVAL_SECONDS:
        return
    _last_prune[0] = stamp
    conn.execute("DELETE FROM translation_cache WHERE last_used_at<?", (stamp - CACHE_DAYS * 86400.0,))
    conn.execute("DELETE FROM translation_usage WHERE day<?", (utc_day(stamp - USAGE_DAYS * 86400.0),))


def clear_cache(conn: sqlite3.Connection) -> int:
    """Delete all stored answers (a change of the service makes them unused). The caller commits."""
    return int(conn.execute("DELETE FROM translation_cache").rowcount)


def auto_mode(conn: sqlite3.Connection, account_id: int) -> str:
    """The automatic translation of an account: one of ``AUTO_MODES``. ``off`` for an account that stored no value."""
    row = conn.execute("SELECT auto_mode FROM translation_account_settings WHERE account_id=?", (int(account_id),)).fetchone()
    return str(row[0]) if row is not None and row[0] in AUTO_MODES else AUTO_OFF


def set_auto_mode(conn: sqlite3.Connection, account_id: int, mode: str, *, now: float | None = None) -> None:
    """Store the automatic translation of an account. A value outside ``AUTO_MODES`` raises ``ValueError`` (C1). The caller commits."""
    if mode not in AUTO_MODES:
        raise ValueError("invalid_auto_mode")
    conn.execute(
        "INSERT INTO translation_account_settings (account_id, auto_mode, updated_at) VALUES (?, ?, ?) ON CONFLICT(account_id) DO UPDATE SET auto_mode=excluded.auto_mode, updated_at=excluded.updated_at",
        (int(account_id), mode, time.time() if now is None else now),
    )
