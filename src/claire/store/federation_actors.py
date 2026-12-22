"""Canonical cache of remote ActivityPub actor profiles in ``client.db`` (schema v24)."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from . import federation as federation_store

__all__ = [
    "RemoteActor",
    "delete_remote_actor",
    "delete_remote_actors_by_host",
    "ensure_schema",
    "find_remote_actor_by_target",
    "get_remote_actor",
    "get_remote_actors",
    "upsert_remote_actor",
]

_COLUMNS = "actor_iri, handle, name, actor_type, url, icon_url, image_url, summary_html, fields_json, locked, indexable, inbox_iri, shared_inbox_iri, fetched_at, updated_at, gateways_json"
_CHUNK = 500
_MAX_GATEWAYS = 16


@dataclass(frozen=True, slots=True)
class RemoteActor:
    actor_iri: str
    handle: str | None
    name: str | None
    actor_type: str | None
    url: str | None
    icon_url: str | None
    image_url: str | None
    summary_html: str | None
    fields: tuple[dict[str, Any], ...]
    locked: bool
    indexable: bool
    inbox_iri: str | None
    shared_inbox_iri: str | None
    fetched_at: float
    updated_at: float
    gateways: tuple[str, ...] = ()

    def to_profile_dict(self) -> dict[str, Any]:
        return {
            "iri": self.actor_iri,
            "handle": self.handle,
            "name": self.name,
            "type": self.actor_type,
            "url": self.url,
            "icon": self.icon_url,
            "image": self.image_url,
            "summary_html": self.summary_html,
            "fields": [dict(entry) for entry in self.fields],
            "locked": self.locked,
            "indexable": self.indexable,
            "inbox_iri": self.inbox_iri,
            "shared_inbox_iri": self.shared_inbox_iri,
            "fetched_at": self.fetched_at,
            "updated_at": self.updated_at,
            "gateways": list(self.gateways),
        }


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Create ``federation_remote_actors`` and its indexes if absent (idempotent)."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS federation_remote_actors (
            actor_iri TEXT PRIMARY KEY,
            handle TEXT,
            name TEXT,
            actor_type TEXT,
            url TEXT,
            icon_url TEXT,
            image_url TEXT,
            summary_html TEXT,
            fields_json TEXT NOT NULL DEFAULT '[]',
            locked INTEGER NOT NULL DEFAULT 0,
            indexable INTEGER NOT NULL DEFAULT 0,
            inbox_iri TEXT,
            shared_inbox_iri TEXT,
            fetched_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            gateways_json TEXT NOT NULL DEFAULT '[]'
        )
        """
    )
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(federation_remote_actors)")}
    if "gateways_json" not in cols:
        conn.execute("ALTER TABLE federation_remote_actors ADD COLUMN gateways_json TEXT NOT NULL DEFAULT '[]'")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_remote_actors_handle ON federation_remote_actors(handle)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_remote_actors_fetched ON federation_remote_actors(fetched_at)")


def _clean_text(value: Any, *, max_length: int = 2048) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    return text[:max_length]


def _clean_handle(value: Any) -> str | None:
    text = _clean_text(value, max_length=512)
    if text is None:
        return None
    from ..federation.notes import normalize_handle

    normalized = normalize_handle(text.removeprefix("acct:"))
    return normalized if normalized is not None else text


def _clean_fields(fields: Sequence[dict[str, Any]] | None) -> str | None:
    if fields is None:
        return None
    cleaned: list[dict[str, Any]] = []
    for entry in fields[:4]:
        if not isinstance(entry, dict):
            continue
        name = _clean_text(entry.get("name"), max_length=256)
        if name is None:
            continue
        item: dict[str, Any] = {"name": name}
        if isinstance(entry.get("value_html"), str):
            item["value_html"] = entry["value_html"][:4096]
        if isinstance(entry.get("value"), str):
            item["value"] = entry["value"][:512]
        if isinstance(entry.get("url"), str) and entry["url"].strip():
            item["url"] = entry["url"].strip()[:2048]
        cleaned.append(item)
    return json.dumps(cleaned, ensure_ascii=False)


def _clean_gateway_origin(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or len(text) > 2048 or any(ord(ch) <= 32 or ord(ch) == 127 for ch in text):
        return None
    try:
        parts = urlsplit(text)
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc or parts.username is not None or parts.password is not None:
        return None
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        return None
    origin = f"{parts.scheme.lower()}://{parts.netloc.lower()}"
    return origin if federation_store.iri_host(origin) is not None else None


def _clean_gateways(gateways: Sequence[str] | None) -> str | None:
    if gateways is None:
        return None
    cleaned: list[str] = []
    for entry in gateways:
        origin = _clean_gateway_origin(entry)
        if origin is not None and origin not in cleaned:
            cleaned.append(origin)
            if len(cleaned) >= _MAX_GATEWAYS:
                break
    return json.dumps(cleaned, ensure_ascii=False)


def _parse_gateways(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, str) or not raw:
        return ()
    try:
        loaded = json.loads(raw)
    except ValueError:
        return ()
    if not isinstance(loaded, list):
        return ()
    out: list[str] = []
    for item in loaded:
        origin = _clean_gateway_origin(item)
        if origin is not None and origin not in out:
            out.append(origin)
            if len(out) >= _MAX_GATEWAYS:
                break
    return tuple(out)


def _row_to_actor(row: sqlite3.Row | tuple[Any, ...]) -> RemoteActor:
    v = tuple(row)
    try:
        raw_fields = json.loads(v[8] or "[]")
    except ValueError:
        raw_fields = []
    fields = tuple(dict(entry) for entry in raw_fields if isinstance(entry, dict)) if isinstance(raw_fields, list) else ()
    gateways = _parse_gateways(v[15]) if len(v) > 15 else ()
    return RemoteActor(
        actor_iri=str(v[0]),
        handle=None if v[1] is None else str(v[1]),
        name=None if v[2] is None else str(v[2]),
        actor_type=None if v[3] is None else str(v[3]),
        url=None if v[4] is None else str(v[4]),
        icon_url=None if v[5] is None else str(v[5]),
        image_url=None if v[6] is None else str(v[6]),
        summary_html=None if v[7] is None else str(v[7]),
        fields=fields,
        locked=bool(v[9]),
        indexable=bool(v[10]),
        inbox_iri=None if v[11] is None else str(v[11]),
        shared_inbox_iri=None if v[12] is None else str(v[12]),
        fetched_at=float(v[13]),
        updated_at=float(v[14]),
        gateways=gateways,
    )


def upsert_remote_actor(
    conn: sqlite3.Connection,
    actor_iri: str,
    *,
    handle: str | None = None,
    name: str | None = None,
    actor_type: str | None = None,
    url: str | None = None,
    icon_url: str | None = None,
    image_url: str | None = None,
    summary_html: str | None = None,
    fields: Sequence[dict[str, Any]] | None = None,
    locked: bool | None = None,
    indexable: bool | None = None,
    inbox_iri: str | None = None,
    shared_inbox_iri: str | None = None,
    gateways: Sequence[str] | None = None,
    full_fetch: bool = False,
    now: float | None = None,
) -> RemoteActor:
    """Insert or update one remote actor profile, preserving non-null rich fields when incoming data is sparser. Caller owns commit."""
    iri = _clean_text(actor_iri, max_length=2048)
    if iri is None:
        raise ValueError("actor_iri must be non-empty")
    when = time.time() if now is None else float(now)
    c_handle = _clean_handle(handle)
    c_name = _clean_text(name, max_length=512)
    c_type = _clean_text(actor_type, max_length=64)
    c_url = _clean_text(url, max_length=2048)
    c_icon = _clean_text(icon_url, max_length=2048)
    c_image = _clean_text(image_url, max_length=2048)
    c_summary = None if not isinstance(summary_html, str) or not summary_html.strip() else summary_html[:16384]
    c_fields = _clean_fields(fields)
    c_inbox = _clean_text(inbox_iri, max_length=2048)
    c_shared_inbox = _clean_text(shared_inbox_iri, max_length=2048)
    c_gateways = _clean_gateways(gateways)
    locked_val = None if locked is None else (1 if locked else 0)
    indexable_val = None if indexable is None else (1 if indexable else 0)
    insert_fields = c_fields if c_fields is not None else "[]"
    insert_gateways = c_gateways if c_gateways is not None else "[]"
    insert_fetched_at = when if full_fetch else 0.0

    existing = get_remote_actor(conn, iri)
    if existing is None:
        conn.execute(
            """
            INSERT INTO federation_remote_actors (
                actor_iri, handle, name, actor_type, url, icon_url, image_url, summary_html,
                fields_json, locked, indexable, inbox_iri, shared_inbox_iri, fetched_at, updated_at, gateways_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                iri,
                c_handle,
                c_name,
                c_type,
                c_url,
                c_icon,
                c_image,
                c_summary,
                insert_fields,
                locked_val or 0,
                indexable_val or 0,
                c_inbox,
                c_shared_inbox,
                insert_fetched_at,
                when,
                insert_gateways,
            ),
        )
    else:
        next_fields = existing.fields if (c_fields is None or (not full_fetch and c_fields == "[]" and existing.fields)) else None
        fields_sql_val = json.dumps(list(next_fields), ensure_ascii=False) if next_fields is not None else c_fields
        gateways_sql_val = None if (c_gateways is None or (not full_fetch and c_gateways == "[]" and existing.gateways)) else c_gateways
        conn.execute(
            """
            UPDATE federation_remote_actors SET
                handle=COALESCE(?, handle),
                name=COALESCE(?, name),
                actor_type=COALESCE(?, actor_type),
                url=COALESCE(?, url),
                icon_url=COALESCE(?, icon_url),
                image_url=COALESCE(?, image_url),
                summary_html=COALESCE(?, summary_html),
                fields_json=?,
                locked=COALESCE(?, locked),
                indexable=COALESCE(?, indexable),
                inbox_iri=COALESCE(?, inbox_iri),
                shared_inbox_iri=COALESCE(?, shared_inbox_iri),
                fetched_at=CASE WHEN ? THEN ? ELSE fetched_at END,
                updated_at=?,
                gateways_json=COALESCE(?, gateways_json)
            WHERE actor_iri=?
            """,
            (
                c_handle,
                c_name,
                c_type,
                c_url,
                c_icon,
                c_image,
                c_summary,
                fields_sql_val,
                locked_val,
                indexable_val,
                c_inbox,
                c_shared_inbox,
                1 if full_fetch else 0,
                when,
                when,
                gateways_sql_val,
                iri,
            ),
        )
    saved = get_remote_actor(conn, iri)
    assert saved is not None
    return saved


def get_remote_actor(conn: sqlite3.Connection | None, actor_iri: str) -> RemoteActor | None:
    if conn is None or not actor_iri:
        return None
    row = conn.execute(f"SELECT {_COLUMNS} FROM federation_remote_actors WHERE actor_iri=?", (actor_iri,)).fetchone()
    return None if row is None else _row_to_actor(row)


def find_remote_actor_by_target(conn: sqlite3.Connection | None, target: str) -> RemoteActor | None:
    """Find a cached remote actor by ``actor_iri`` or normalized ``handle``."""
    text = _clean_text(target, max_length=2048)
    if conn is None or text is None:
        return None
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='federation_remote_actors'").fetchone() is None:
        return None
    found = get_remote_actor(conn, text)
    if found is not None:
        return found
    norm = _clean_handle(text)
    if norm is None:
        return None
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM federation_remote_actors WHERE handle=? ORDER BY fetched_at DESC, updated_at DESC LIMIT 1",
        (norm,),
    ).fetchone()
    if row is None:
        row = conn.execute(
            f"SELECT {_COLUMNS} FROM federation_remote_actors WHERE LOWER(handle)=LOWER(?) ORDER BY fetched_at DESC, updated_at DESC LIMIT 1",
            (norm,),
        ).fetchone()
    return None if row is None else _row_to_actor(row)


def get_remote_actors(conn: sqlite3.Connection | None, actor_iris: Sequence[str]) -> dict[str, RemoteActor]:
    """Batch-fetch remote actor profiles in chunks of 500."""
    if conn is None or not actor_iris:
        return {}
    wanted = sorted({str(iri) for iri in actor_iris if iri})
    out: dict[str, RemoteActor] = {}
    for start in range(0, len(wanted), _CHUNK):
        part = wanted[start : start + _CHUNK]
        marks = ",".join("?" for _ in part)
        for row in conn.execute(f"SELECT {_COLUMNS} FROM federation_remote_actors WHERE actor_iri IN ({marks})", part).fetchall():
            actor = _row_to_actor(row)
            out[actor.actor_iri] = actor
    return out


def delete_remote_actor(conn: sqlite3.Connection, actor_iri: str) -> bool:
    if not actor_iri:
        return False
    return conn.execute("DELETE FROM federation_remote_actors WHERE actor_iri=?", (actor_iri,)).rowcount > 0


def delete_remote_actors_by_host(conn: sqlite3.Connection, host_or_match: str | Callable[[str], bool]) -> int:
    """Delete cached remote actor rows whose ``actor_iri`` host matches ``host_or_match``. Caller owns commit."""
    if callable(host_or_match):
        match = host_or_match
    else:
        normalized = federation_store.normalize_domain(host_or_match)
        match = lambda h: h == normalized
    to_delete = [
        str(row[0])
        for row in conn.execute("SELECT actor_iri FROM federation_remote_actors").fetchall()
        if (host := federation_store.iri_host(str(row[0]))) is not None and match(host)
    ]
    deleted = 0
    for start in range(0, len(to_delete), _CHUNK):
        part = to_delete[start : start + _CHUNK]
        marks = ",".join("?" for _ in part)
        deleted += conn.execute(f"DELETE FROM federation_remote_actors WHERE actor_iri IN ({marks})", part).rowcount
    return deleted
