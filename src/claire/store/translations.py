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
    source_updated_at: float | None = None


@dataclass(frozen=True, slots=True)
class RemoteObjectTranslation:
    """One inbound FEP-22cd or language-map translation stored in ``remote_object_translations``."""

    scope_key: str
    object_iri: str
    target_language: str
    origin: str
    source_updated: str | None
    translator_iri: str | None
    name: str | None
    summary: str | None
    content_html: str
    poll_options: tuple[str, ...]
    attachment_names: tuple[str | None, ...]
    updated_at: float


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
            source_updated_at REAL,
            PRIMARY KEY (object_iri, part, target_language)
        )
        """
    )
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(stored_translations)")}
    if "source_updated_at" not in cols:
        conn.execute("ALTER TABLE stored_translations ADD COLUMN source_updated_at REAL")
    conn.execute("DROP TABLE IF EXISTS translation_cache")


def normalize_tag(tag: str) -> str:
    return tag.strip().lower().replace("_", "-")


def _tag_primary_and_script(normalized: str) -> tuple[str, str | None]:
    parts = [part for part in normalized.split("-") if part]
    if not parts:
        return "", None
    primary_subtag = parts[0]
    script = next((part for part in parts[1:] if len(part) == 4 and part.isalpha()), None)
    if script is None and primary_subtag == "zh":
        if any(part in ("cn", "sg") for part in parts[1:]):
            script = "hans"
        elif any(part in ("tw", "hk", "mo") for part in parts[1:]):
            script = "hant"
    return primary_subtag, script


def match_language_tag(requested: str, available: Sequence[str]) -> str | None:
    """Match ``requested`` against ``available``: exact lowercase BCP-47 first, then primary subtag while keeping script variants (such as ``zh-Hans`` / ``zh-Hant``) strictly separate."""
    req = normalize_tag(requested)
    if not req:
        return None
    candidates: list[tuple[str, str]] = []
    for item in available:
        norm = normalize_tag(item)
        if norm:
            candidates.append((norm, item))
    for norm, orig in candidates:
        if norm == req:
            return orig
    req_primary, req_script = _tag_primary_and_script(req)
    for norm, orig in candidates:
        avail_primary, avail_script = _tag_primary_and_script(norm)
        if avail_primary == req_primary and avail_script == req_script:
            return orig
    return None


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


def _decode_texts(raw: object, expected_len: int) -> tuple[str, ...] | None:
    try:
        stored = json.loads(str(raw))
    except ValueError:
        return None
    if not isinstance(stored, list) or len(stored) != expected_len or not all(isinstance(text, str) for text in stored):
        return None
    return tuple(stored)


def get(conn: sqlite3.Connection, object_iri: str, part: str, target_language: str, *, texts: Sequence[str], now: float | None = None) -> StoredTranslation | None:
    """The stored translation of the object for the target language, or ``None``. A row for other source texts (the object changed after the translation) gives ``None``. A read records the use. The caller commits."""
    lang = normalize_tag(target_language)
    row = conn.execute("SELECT provider, source_language, source_hash, texts_json, characters, COALESCE(source_updated_at, created_at) FROM stored_translations WHERE object_iri=? AND part=? AND target_language=?", (object_iri, part, lang)).fetchone()
    if row is None or str(row[2]) != source_hash(texts):
        return None
    stored = _decode_texts(row[3], len(texts))
    if stored is None:
        return None
    conn.execute("UPDATE stored_translations SET last_used_at=? WHERE object_iri=? AND part=? AND target_language=?", (time.time() if now is None else now, object_iri, part, lang))
    return StoredTranslation(provider=str(row[0]), target_language=lang, source_language=None if row[1] is None else str(row[1]), source_hash=str(row[2]), texts=stored, characters=int(row[4]), source_updated_at=None if row[5] is None else float(row[5]))


def list_valid(conn: sqlite3.Connection, object_iri: str, part: str, *, texts: Sequence[str]) -> list[StoredTranslation]:
    """Return all ``stored_translations`` rows for ``(object_iri, part)`` whose ``source_hash`` matches ``texts`` (read-only, ordered by ``target_language``)."""
    digest = source_hash(texts)
    rows = conn.execute(
        "SELECT target_language, provider, source_language, source_hash, texts_json, characters, COALESCE(source_updated_at, created_at) FROM stored_translations WHERE object_iri=? AND part=? AND source_hash=? ORDER BY target_language",
        (object_iri, part, digest),
    ).fetchall()
    out: list[StoredTranslation] = []
    for row in rows:
        stored = _decode_texts(row[4], len(texts))
        if stored is None:
            continue
        out.append(
            StoredTranslation(
                provider=str(row[1]),
                target_language=str(row[0]),
                source_language=None if row[2] is None else str(row[2]),
                source_hash=str(row[3]),
                texts=stored,
                characters=int(row[5]),
                source_updated_at=None if row[6] is None else float(row[6]),
            )
        )
    return out


def put(conn: sqlite3.Connection, object_iri: str, part: str, target_language: str, *, source_texts: Sequence[str], provider: str, source_language: str | None, texts: Sequence[str], characters: int, now: float | None = None, source_updated_at: float | None = None) -> StoredTranslation:
    """Store the translation of an object. A row for the same object, part, and language is replaced. The caller commits."""
    stamp = time.time() if now is None else now
    source_upd = stamp if source_updated_at is None else float(source_updated_at)
    digest = source_hash(source_texts)
    lang = normalize_tag(target_language)
    conn.execute(
        "INSERT INTO stored_translations (object_iri, part, target_language, source_hash, source_language, provider, texts_json, characters, created_at, last_used_at, source_updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(object_iri, part, target_language) DO UPDATE SET source_hash=excluded.source_hash, source_language=excluded.source_language, provider=excluded.provider, texts_json=excluded.texts_json, characters=excluded.characters, created_at=excluded.created_at, last_used_at=excluded.last_used_at, source_updated_at=excluded.source_updated_at",
        (object_iri, part, lang, digest, source_language, provider, json.dumps(list(texts), ensure_ascii=False), int(characters), stamp, stamp, source_upd),
    )
    prune(conn, now=stamp)
    return StoredTranslation(provider=provider, target_language=lang, source_language=source_language, source_hash=digest, texts=tuple(texts), characters=int(characters), source_updated_at=source_upd)


# --- Private per-account translations (non-public notes, Decision 4A) ------


def get_private(conn: sqlite3.Connection, account_id: int, object_iri: str, part: str, target_language: str, *, texts: Sequence[str], now: float | None = None) -> StoredTranslation | None:
    """Return an account-isolated stored translation from ``private_translations``, or ``None``."""
    lang = normalize_tag(target_language)
    row = conn.execute(
        "SELECT provider, source_language, source_hash, texts_json, characters, created_at FROM private_translations WHERE account_id=? AND object_iri=? AND part=? AND target_language=?",
        (int(account_id), object_iri, part, lang),
    ).fetchone()
    if row is None or str(row[2]) != source_hash(texts):
        return None
    stored = _decode_texts(row[3], len(texts))
    if stored is None:
        return None
    conn.execute(
        "UPDATE private_translations SET last_used_at=? WHERE account_id=? AND object_iri=? AND part=? AND target_language=?",
        (time.time() if now is None else now, int(account_id), object_iri, part, lang),
    )
    return StoredTranslation(
        provider="" if row[0] is None else str(row[0]),
        target_language=lang,
        source_language=None if row[1] is None else str(row[1]),
        source_hash=str(row[2]),
        texts=stored,
        characters=int(row[4]),
        source_updated_at=None if row[5] is None else float(row[5]),
    )


def put_private(conn: sqlite3.Connection, account_id: int, object_iri: str, part: str, target_language: str, *, source_texts: Sequence[str], provider: str | None, source_language: str | None, texts: Sequence[str], characters: int, now: float | None = None) -> StoredTranslation:
    """Store an account-isolated translation in ``private_translations``. The caller commits."""
    stamp = time.time() if now is None else now
    digest = source_hash(source_texts)
    lang = normalize_tag(target_language)
    conn.execute(
        "INSERT INTO private_translations (account_id, object_iri, part, target_language, source_hash, source_language, provider, texts_json, characters, created_at, last_used_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(account_id, object_iri, part, target_language) DO UPDATE SET source_hash=excluded.source_hash, source_language=excluded.source_language, provider=excluded.provider, texts_json=excluded.texts_json, characters=excluded.characters, created_at=excluded.created_at, last_used_at=excluded.last_used_at",
        (int(account_id), object_iri, part, lang, digest, source_language, provider, json.dumps(list(texts), ensure_ascii=False), int(characters), stamp, stamp),
    )
    prune(conn, now=stamp)
    return StoredTranslation(provider=provider or "", target_language=lang, source_language=source_language, source_hash=digest, texts=tuple(texts), characters=int(characters), source_updated_at=stamp)


def delete_private_note(conn: sqlite3.Connection, object_iri: str, *, account_id: int | None = None) -> int:
    """Delete ``private_translations`` rows for ``object_iri`` (optionally scoped to one ``account_id``). The caller commits."""
    if account_id is None:
        return int(conn.execute("DELETE FROM private_translations WHERE object_iri=?", (object_iri,)).rowcount)
    return int(conn.execute("DELETE FROM private_translations WHERE account_id=? AND object_iri=?", (int(account_id), object_iri)).rowcount)


def purge_account(conn: sqlite3.Connection, account_id: int) -> int:
    """Remove all per-account translation rows for ``account_id``. The caller commits."""
    aid = int(account_id)
    removed = 0
    for table in ("private_translations", "translation_usage", "translation_account_settings"):
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None:
            removed += int(conn.execute(f"DELETE FROM {table} WHERE account_id=?", (aid,)).rowcount)
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='remote_object_translations'").fetchone() is not None:
        removed += int(conn.execute("DELETE FROM remote_object_translations WHERE scope_key IN (?, ?, ?)", (str(aid), f"account:{aid}", f"acct:{aid}")).rowcount)
    return removed


# --- Remote publisher translations (FEP-22cd / langmap) -------------------


def scope_key_for(*, is_public: bool, account_id: int | None = None) -> str:
    """Return the canonical ``scope_key`` for ``remote_object_translations``."""
    if is_public:
        return "public"
    if account_id is None:
        raise ValueError("account_id is required for non-public remote translation scope")
    return f"account:{int(account_id)}"


def _row_to_remote(row: sqlite3.Row | tuple) -> RemoteObjectTranslation:
    try:
        poll_raw = json.loads(str(row[9] or "[]"))
    except ValueError:
        poll_raw = []
    try:
        att_raw = json.loads(str(row[10] or "[]"))
    except ValueError:
        att_raw = []
    poll_options = tuple(str(x) for x in poll_raw) if isinstance(poll_raw, list) else ()
    att_names = tuple((None if x is None else str(x)) for x in att_raw) if isinstance(att_raw, list) else ()
    return RemoteObjectTranslation(
        scope_key=str(row[0]),
        object_iri=str(row[1]),
        target_language=str(row[2]),
        origin=str(row[3]),
        source_updated=None if row[4] is None else str(row[4]),
        translator_iri=None if row[5] is None else str(row[5]),
        name=None if row[6] is None else str(row[6]),
        summary=None if row[7] is None else str(row[7]),
        content_html=str(row[8] or ""),
        poll_options=poll_options,
        attachment_names=att_names,
        updated_at=float(row[11]),
    )


def get_remote(conn: sqlite3.Connection, scope_key: str, object_iri: str, target_language: str) -> RemoteObjectTranslation | None:
    """Return the best language-matched publisher translation for ``(scope_key, object_iri)``, or ``None``."""
    rows = conn.execute(
        "SELECT scope_key, object_iri, target_language, origin, source_updated, translator_iri, name, summary, content_html, poll_options_json, attachment_names_json, updated_at "
        "FROM remote_object_translations WHERE scope_key=? AND object_iri=?",
        (scope_key, object_iri),
    ).fetchall()
    if not rows:
        return None
    matched = match_language_tag(target_language, [str(r[2]) for r in rows])
    if matched is None:
        return None
    row = next(r for r in rows if str(r[2]) == matched)
    return _row_to_remote(row)


def put_remote_batch(
    conn: sqlite3.Connection,
    scope_key: str,
    object_iri: str,
    translations: Sequence[dict[str, object]],
    *,
    now: float | None = None,
    prune: bool = True,
) -> int:
    """Upsert inbound publisher translations for ``(scope_key, object_iri)`` and optionally prune stale languages."""
    stamp = time.time() if now is None else now
    kept_langs: list[str] = []
    stored = 0
    for item in translations[:16]:
        raw_lang = item.get("language")
        if not isinstance(raw_lang, str):
            continue
        lang = normalize_tag(raw_lang)
        if not lang or lang in kept_langs:
            continue
        origin = item.get("origin")
        if origin not in ("fep22cd", "langmap"):
            continue
        kept_langs.append(lang)
        poll_opts = item.get("poll_options")
        att_names = item.get("attachment_names")
        conn.execute(
            "INSERT INTO remote_object_translations (scope_key, object_iri, target_language, origin, source_updated, translator_iri, name, summary, content_html, poll_options_json, attachment_names_json, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(scope_key, object_iri, target_language) DO UPDATE SET origin=excluded.origin, source_updated=excluded.source_updated, translator_iri=excluded.translator_iri, name=excluded.name, summary=excluded.summary, content_html=excluded.content_html, poll_options_json=excluded.poll_options_json, attachment_names_json=excluded.attachment_names_json, updated_at=excluded.updated_at",
            (
                scope_key,
                object_iri,
                lang,
                origin,
                None if item.get("source_updated") is None else str(item.get("source_updated")),
                None if item.get("translator_iri") is None else str(item.get("translator_iri")),
                None if item.get("name") is None else str(item.get("name")),
                None if item.get("summary") is None else str(item.get("summary")),
                str(item.get("content_html") or ""),
                json.dumps(list(poll_opts) if isinstance(poll_opts, (list, tuple)) else [], ensure_ascii=False),
                json.dumps(list(att_names) if isinstance(att_names, (list, tuple)) else [], ensure_ascii=False),
                stamp,
            ),
        )
        stored += 1
    if prune:
        if kept_langs:
            marks = ",".join("?" for _ in kept_langs)
            conn.execute(
                f"DELETE FROM remote_object_translations WHERE scope_key=? AND object_iri=? AND target_language NOT IN ({marks})",
                (scope_key, object_iri, *kept_langs),
            )
        else:
            conn.execute("DELETE FROM remote_object_translations WHERE scope_key=? AND object_iri=?", (scope_key, object_iri))
    return stored


def delete_remote(conn: sqlite3.Connection, object_iri: str, *, scope_key: str | None = None) -> int:
    """Delete ``remote_object_translations`` rows for ``object_iri`` (optionally for one ``scope_key``)."""
    if scope_key is None:
        return int(conn.execute("DELETE FROM remote_object_translations WHERE object_iri=?", (object_iri,)).rowcount)
    return int(conn.execute("DELETE FROM remote_object_translations WHERE scope_key=? AND object_iri=?", (scope_key, object_iri)).rowcount)


def sweep_remote(conn: sqlite3.Connection, *, local_prefix: str = "") -> int:
    """Delete ``remote_object_translations`` (and orphaned remote ``private_translations``) whose object no longer exists on this server."""
    removed = 0
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='remote_object_translations'").fetchone() is not None:
        removed += int(
            conn.execute(
                "DELETE FROM remote_object_translations WHERE "
                "(scope_key='public' AND NOT EXISTS (SELECT 1 FROM federation_timeline_items t WHERE t.object_iri = remote_object_translations.object_iri) "
                "AND NOT EXISTS (SELECT 1 FROM federation_opinions o WHERE o.opinion_iri = remote_object_translations.object_iri AND o.hidden_at IS NULL)) "
                "OR (scope_key LIKE 'account:%' AND NOT EXISTS (SELECT 1 FROM federation_timeline_items t WHERE t.object_iri = remote_object_translations.object_iri AND 'account:' || t.account_id = remote_object_translations.scope_key))"
            ).rowcount
        )
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='private_translations'").fetchone() is not None and local_prefix:
        removed += int(
            conn.execute(
                "DELETE FROM private_translations WHERE substr(object_iri, 1, ?) != ? "
                "AND NOT EXISTS (SELECT 1 FROM federation_timeline_items t WHERE t.object_iri = private_translations.object_iri AND t.account_id = private_translations.account_id)",
                (len(local_prefix), local_prefix),
            ).rowcount
        )
    return removed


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
