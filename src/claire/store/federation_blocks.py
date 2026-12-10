"""Store functions for per-account ActivityPub actor blocks in ``client.db``."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from . import federation as federation_store
from ..federation import portable

__all__ = [
    "AccountBlock",
    "add_block",
    "blocked_account_ids",
    "canonical_block_target",
    "cleanup_blocked_following",
    "count_blocks",
    "get_block",
    "is_actor_blocked",
    "is_target_blocked",
    "list_blocks",
    "remove_block",
    "resolve_block",
]

_COLUMNS = "id, account_id, request, actor_iri, display_name, created_at"


@dataclass(frozen=True, slots=True)
class AccountBlock:
    id: int
    account_id: int
    request: str
    actor_iri: str | None
    display_name: str | None
    created_at: float


def _row_to_block(row: sqlite3.Row | tuple) -> AccountBlock:
    v = tuple(row)
    return AccountBlock(
        id=int(v[0]),
        account_id=int(v[1]),
        request=str(v[2]),
        actor_iri=None if v[3] is None else str(v[3]),
        display_name=None if v[4] is None else str(v[4]),
        created_at=float(v[5]),
    )


def canonical_block_target(target: str) -> tuple[str, str | None]:
    """Normalize a block target string into ``(canonical_request, actor_iri_or_none)``."""
    text = (target or "").strip()
    if not text or any(ord(ch) < 32 for ch in text):
        raise ValueError("target must be a handle or an actor IRI without control characters")
    parts = portable.parse_portable_uri(text)
    if parts is not None:
        canonical = portable.canonical_ap_uri(parts.did, parts.path)
        return canonical, canonical
    host = federation_store.address_host(text)
    if host is None:
        raise ValueError("target must have a valid host")
    lower = text.lower()
    if lower.startswith(("https://", "http://")):
        return text, text
    handle = text.removeprefix("acct:").lstrip("@")
    user_part, _domain = handle.rsplit("@", 1)
    return f"@{user_part}@{host}", None


def add_block(conn: sqlite3.Connection, *, account_id: int, target: str, now: float) -> tuple[AccountBlock, bool]:
    """Insert a block row for ``account_id`` and return ``(block, created)``. Caller commits."""
    request, actor_iri = canonical_block_target(target)
    if actor_iri is not None:
        existing = conn.execute(f"SELECT {_COLUMNS} FROM federation_account_blocks WHERE account_id=? AND actor_iri=?", (account_id, actor_iri)).fetchone()
        if existing is not None:
            return _row_to_block(existing), False
    existing_req = conn.execute(f"SELECT {_COLUMNS} FROM federation_account_blocks WHERE account_id=? AND request=?", (account_id, request)).fetchone()
    if existing_req is not None:
        return _row_to_block(existing_req), False
    cur = conn.execute("INSERT INTO federation_account_blocks (account_id, request, actor_iri, display_name, created_at) VALUES (?, ?, ?, NULL, ?)", (account_id, request, actor_iri, now))
    assert cur.lastrowid is not None
    found = get_block(conn, account_id, int(cur.lastrowid))
    assert found is not None
    return found, True


def get_block(conn: sqlite3.Connection, account_id: int, block_id: int) -> AccountBlock | None:
    """Return one block row owned by ``account_id``, or None."""
    row = conn.execute(f"SELECT {_COLUMNS} FROM federation_account_blocks WHERE id=? AND account_id=?", (block_id, account_id)).fetchone()
    return None if row is None else _row_to_block(row)


def count_blocks(conn: sqlite3.Connection, account_id: int) -> int:
    """Return total blocked actors for ``account_id``."""
    return int(conn.execute("SELECT COUNT(*) FROM federation_account_blocks WHERE account_id=?", (account_id,)).fetchone()[0])


def list_blocks(conn: sqlite3.Connection, account_id: int, *, limit: int, max_id: int | None = None) -> list[AccountBlock]:
    """Return blocks for ``account_id``, newest first."""
    if limit < 1:
        raise ValueError("limit must be more than 0")
    if max_id is None:
        rows = conn.execute(f"SELECT {_COLUMNS} FROM federation_account_blocks WHERE account_id=? ORDER BY id DESC LIMIT ?", (account_id, limit)).fetchall()
    else:
        rows = conn.execute(f"SELECT {_COLUMNS} FROM federation_account_blocks WHERE account_id=? AND id<? ORDER BY id DESC LIMIT ?", (account_id, max_id, limit)).fetchall()
    return [_row_to_block(r) for r in rows]


def remove_block(conn: sqlite3.Connection, account_id: int, block_id: int) -> AccountBlock | None:
    """Delete one block row owned by ``account_id`` and return it, or None when absent. Caller commits."""
    found = get_block(conn, account_id, block_id)
    if found is not None:
        conn.execute("DELETE FROM federation_account_blocks WHERE id=?", (block_id,))
    return found


def resolve_block(conn: sqlite3.Connection, block_id: int, *, actor_iri: str, display_name: str | None) -> bool:
    """Record the resolved ``actor_iri`` and ``display_name`` for a pending block row. Return False if another row already holds that ``actor_iri``."""
    row = conn.execute("SELECT account_id FROM federation_account_blocks WHERE id=?", (block_id,)).fetchone()
    if row is None:
        return False
    account_id = int(row[0])
    dup = conn.execute("SELECT 1 FROM federation_account_blocks WHERE account_id=? AND actor_iri=? AND id!=?", (account_id, actor_iri, block_id)).fetchone()
    if dup is not None:
        return False
    conn.execute("UPDATE federation_account_blocks SET actor_iri=?, display_name=? WHERE id=?", (actor_iri, display_name, block_id))
    return True


def is_actor_blocked(conn: sqlite3.Connection, account_id: int, actor_iri: str) -> bool:
    """Return True if ``account_id`` has a block matching ``actor_iri``."""
    if not actor_iri:
        return False
    canonical = portable.canonical_actor_block_iri(actor_iri)
    candidates = tuple(dict.fromkeys([actor_iri, canonical]))
    marks = ",".join("?" for _ in candidates)
    row = conn.execute(f"SELECT 1 FROM federation_account_blocks WHERE account_id=? AND (actor_iri IN ({marks}) OR request IN ({marks})) LIMIT 1", (account_id, *candidates, *candidates)).fetchone()
    return row is not None


def is_target_blocked(conn: sqlite3.Connection, account_id: int, target: str) -> bool:
    """Return True if ``account_id`` blocks ``target`` (handle or actor IRI)."""
    try:
        request, actor_iri = canonical_block_target(target)
    except ValueError:
        return False
    if actor_iri is not None:
        return is_actor_blocked(conn, account_id, actor_iri)
    return conn.execute("SELECT 1 FROM federation_account_blocks WHERE account_id=? AND request=? LIMIT 1", (account_id, request)).fetchone() is not None


def blocked_account_ids(conn: sqlite3.Connection, actor_iris: tuple[str, ...] | list[str], account_ids: list[int]) -> set[int]:
    """Return account IDs from ``account_ids`` that block at least one actor IRI in ``actor_iris``."""
    cleaned = list(dict.fromkeys(candidate for iri in actor_iris if iri for candidate in (iri, portable.canonical_actor_block_iri(iri))))
    if not cleaned or not account_ids:
        return set()
    acc_marks = ",".join("?" for _ in account_ids)
    iri_marks = ",".join("?" for _ in cleaned)
    rows = conn.execute(
        f"SELECT DISTINCT account_id FROM federation_account_blocks WHERE account_id IN ({acc_marks}) AND (actor_iri IN ({iri_marks}) OR request IN ({iri_marks}))",
        (*account_ids, *cleaned, *cleaned),
    ).fetchall()
    return {int(r[0]) for r in rows}


def cleanup_blocked_following(conn: sqlite3.Connection, *, account_id: int, actor_iri: str, now: float, enqueue_undo: bool = True) -> bool:
    """Remove any existing following row for a newly blocked ``actor_iri`` and optionally enqueue ``undo_follow``. Caller commits."""
    from . import federation_client as client_store

    row = conn.execute("SELECT id, state FROM federation_following WHERE account_id=? AND actor_iri=?", (account_id, actor_iri)).fetchone()
    if row is None:
        return False
    following_id, state = int(row[0]), str(row[1])
    removed = client_store.remove_following(conn, account_id, following_id)
    if removed is not None and enqueue_undo and state != "rejected":
        client_store.add_client_task(conn, account_id=account_id, kind="undo_follow", target_iri=actor_iri, ref_id=following_id, now=now)
    return True
