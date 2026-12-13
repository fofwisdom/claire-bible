"""The stored translations, the use of the translation service, and the translation setting of each account (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md FNU4): three tables of ``client.db`` (versions 21 and 23).

- ``stored_translations``: the translation of one object (its address and its part) into one language. The server keeps it while the object is on this server (owner instruction 2026-12-13): each reader with that target language gets it without a new request to a service, also a reader without the automatic translation. A row has the hash of the source texts: after an edit of the object the hash is different, the row is not used, and the next translation replaces it. The table has no source text and no account.
- ``translation_usage``: the number of requests and of characters that an account sent to a service on one UTC day. The daily limit of an account and the numbers on ``/admin/translation`` come from it.
- ``translation_account_settings``: the automatic translation of an account (``AUTO_MODES``). An account without a row has ``off``.

Only this module reads and writes the three tables. A stored translation goes when its object is not on this server (``delete_without_remote_object``, ``delete_object``); it has no time limit. A day of the use record goes after ``USAGE_DAYS``.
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

USAGE_DAYS: Final = 90
# The removal of old use records runs with a write, one time in this number of seconds at most.
PRUNE_INTERVAL_SECONDS: Final = 3600.0
_last_prune: list[float] = [0.0]
# The automatic translation of an account: when the server sends a request to the service without the button. ``off``: never (only the button). ``unlisted``: for a post in a language that is not in the preferred languages of the account. ``not_first``: for a post in each language that is not the first preferred language. A stored translation needs no request, thus ``off`` shows it as ``unlisted`` does.
AUTO_OFF: Final = "off"
AUTO_UNLISTED: Final = "unlisted"
AUTO_NOT_FIRST: Final = "not_first"
AUTO_MODES: Final[tuple[str, ...]] = (AUTO_OFF, AUTO_UNLISTED, AUTO_NOT_FIRST)


@dataclass(frozen=True, slots=True)
class StoredTranslation:
    """A stored translation. ``texts`` are the translated HTML texts in the order of the request, as the service gave them (not cleaned). ``source_hash`` is ``source_hash`` of the texts that went to the service."""

    provider: str
    target_language: str
    source_language: str | None
    source_hash: str
    texts: tuple[str, ...]
    characters: int


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Make the tables of version 21 without the table that version 23 replaces. Idempotent (A3)."""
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


def ensure_stored_schema(conn: sqlite3.Connection) -> None:
    """Version 23: make ``stored_translations`` and remove ``translation_cache``, the table of version 21 that was only in development databases. Its rows were answers without the address of their object, thus they cannot become stored translations; a reader gets a new translation. Idempotent (A3)."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS stored_translations (
            object_iri TEXT NOT NULL,
            part TEXT NOT NULL,
            target_language TEXT NOT NULL,
            source_hash TEXT NOT NULL,
            source_language TEXT,
            provider TEXT NOT NULL,
            texts_json TEXT NOT NULL,
            characters INTEGER NOT NULL,
            created_at REAL NOT NULL,
            last_used_at REAL NOT NULL,
            PRIMARY KEY (object_iri, part, target_language)
        )
        """
    )
    conn.execute("DROP TABLE IF EXISTS translation_cache")


def source_hash(texts: Sequence[str]) -> str:
    """The hash of the texts of one request, in their order."""
    digest = hashlib.sha256()
    digest.update(str(len(texts)).encode("utf-8"))
    for text in texts:
        digest.update(b"\x00")
        digest.update(hashlib.sha256(text.encode("utf-8")).digest())
    return digest.hexdigest()


def utc_day(now: float) -> str:
    return datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%d")


def get(conn: sqlite3.Connection, object_iri: str, part: str, target_language: str, *, texts: Sequence[str], now: float | None = None) -> StoredTranslation | None:
    """The stored translation of the object for the target language, or ``None``. A row for other source texts (the object changed after the translation) gives ``None``. A read records the use. The caller commits."""
    row = conn.execute("SELECT provider, source_language, source_hash, texts_json, characters FROM stored_translations WHERE object_iri=? AND part=? AND target_language=?", (object_iri, part, target_language.lower())).fetchone()
    if row is None or str(row[2]) != source_hash(texts):
        return None
    try:
        stored = json.loads(str(row[3]))
    except ValueError:
        return None
    if not isinstance(stored, list) or len(stored) != len(texts) or not all(isinstance(text, str) for text in stored):
        return None
    conn.execute("UPDATE stored_translations SET last_used_at=? WHERE object_iri=? AND part=? AND target_language=?", (time.time() if now is None else now, object_iri, part, target_language.lower()))
    return StoredTranslation(provider=str(row[0]), target_language=target_language.lower(), source_language=None if row[1] is None else str(row[1]), source_hash=str(row[2]), texts=tuple(stored), characters=int(row[4]))


def put(conn: sqlite3.Connection, object_iri: str, part: str, target_language: str, *, source_texts: Sequence[str], provider: str, source_language: str | None, texts: Sequence[str], characters: int, now: float | None = None) -> StoredTranslation:
    """Store the translation of an object. A row for the same object, part, and language is replaced. The caller commits."""
    stamp = time.time() if now is None else now
    digest = source_hash(source_texts)
    conn.execute(
        "INSERT INTO stored_translations (object_iri, part, target_language, source_hash, source_language, provider, texts_json, characters, created_at, last_used_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(object_iri, part, target_language) DO UPDATE SET source_hash=excluded.source_hash, source_language=excluded.source_language, provider=excluded.provider, texts_json=excluded.texts_json, characters=excluded.characters, created_at=excluded.created_at, last_used_at=excluded.last_used_at",
        (object_iri, part, target_language.lower(), digest, source_language, provider, json.dumps(list(texts), ensure_ascii=False), int(characters), stamp, stamp),
    )
    prune(conn, now=stamp)
    return StoredTranslation(provider=provider, target_language=target_language.lower(), source_language=source_language, source_hash=digest, texts=tuple(texts), characters=int(characters))


def delete_object(conn: sqlite3.Connection, object_iri: str) -> int:
    """Delete the stored translations of one object (each part and each language). The caller commits."""
    return int(conn.execute("DELETE FROM stored_translations WHERE object_iri=?", (object_iri,)).rowcount)


def delete_local_object(conn: sqlite3.Connection, public_id: int, *, origin: str) -> int:
    """Delete the stored translations of an object of this server by its public ID and server origin. The caller commits."""
    return delete_object(conn, f"{origin.rstrip('/')}/ap/objects/{int(public_id)}")


def delete_without_remote_object(conn: sqlite3.Connection, *, local_prefix: str) -> int:
    """Delete the stored translations of the posts of other servers that this server has no more: no timeline item and no opinion has the address (the author deleted the post, the retention removed it, or its server was purged). ``local_prefix`` is the start of the addresses of this server (``{origin}/``): their rows stay here, and ``local_objects`` gives them to the caller. The caller commits."""
    return int(
        conn.execute(
            "DELETE FROM stored_translations WHERE substr(object_iri, 1, ?) != ? "
            "AND NOT EXISTS (SELECT 1 FROM federation_timeline_items t WHERE t.object_iri = stored_translations.object_iri) "
            "AND NOT EXISTS (SELECT 1 FROM federation_opinions o WHERE o.opinion_iri = stored_translations.object_iri AND o.hidden_at IS NULL)",
            (len(local_prefix), local_prefix),
        ).rowcount
    )


def local_objects(conn: sqlite3.Connection, *, local_prefix: str) -> list[tuple[str, str]]:
    """The addresses of this server that have a stored translation, each with its part."""
    rows = conn.execute("SELECT DISTINCT object_iri, part FROM stored_translations WHERE substr(object_iri, 1, ?) = ?", (len(local_prefix), local_prefix)).fetchall()
    return [(str(row[0]), str(row[1])) for row in rows]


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
    cached = conn.execute("SELECT COUNT(*) FROM stored_translations").fetchone()
    return {"requests_today": int(day_row[0]), "characters_today": int(day_row[1]), "requests_30_days": int(span_row[0]), "characters_30_days": int(span_row[1]), "stored_translations": int(cached[0])}


def prune(conn: sqlite3.Connection, *, now: float | None = None, force: bool = False) -> None:
    """Delete the use records older than ``USAGE_DAYS``. The caller commits."""
    stamp = time.time() if now is None else now
    if not force and stamp - _last_prune[0] < PRUNE_INTERVAL_SECONDS:
        return
    _last_prune[0] = stamp
    conn.execute("DELETE FROM translation_usage WHERE day<?", (utc_day(stamp - USAGE_DAYS * 86400.0),))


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
