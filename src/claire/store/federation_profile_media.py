"""Store functions for actor profile media (avatar, header) in ``claire.db``."""

from __future__ import annotations

import secrets
import sqlite3
from dataclasses import dataclass
from typing import Literal

from . import federation as federation_store

__all__ = [
    "ProfileMedia",
    "clear_profile_media",
    "find_public_profile_media_by_digest",
    "get_profile_media",
    "get_profile_media_by_id",
    "list_account_profile_media",
    "set_profile_media",
]

ProfileSlot = Literal["avatar", "header"]
_COLUMNS = "media_id, account_id, slot, store_key, media_type, byte_size, width, height, blurhash, created_at, digest_multibase"


@dataclass(frozen=True, slots=True)
class ProfileMedia:
    media_id: str
    account_id: int
    slot: ProfileSlot
    store_key: str
    media_type: str
    byte_size: int
    width: int
    height: int
    blurhash: str
    created_at: float
    digest_multibase: str | None = None


def _row_to_media(row: sqlite3.Row | tuple) -> ProfileMedia:
    v = tuple(row)
    return ProfileMedia(
        media_id=str(v[0]),
        account_id=int(v[1]),
        slot="avatar" if str(v[2]) == "avatar" else "header",
        store_key=str(v[3]),
        media_type=str(v[4]),
        byte_size=int(v[5]),
        width=int(v[6]),
        height=int(v[7]),
        blurhash=str(v[8]),
        created_at=float(v[9]),
        digest_multibase=None if len(v) < 11 or v[10] is None else str(v[10]),
    )


def get_profile_media(conn: sqlite3.Connection, account_id: int, slot: ProfileSlot) -> ProfileMedia | None:
    """Return profile media metadata for one account and slot, or None."""
    row = conn.execute(f"SELECT {_COLUMNS} FROM federation_profile_media WHERE account_id=? AND slot=?", (account_id, slot)).fetchone()
    return None if row is None else _row_to_media(row)


def get_profile_media_by_id(conn: sqlite3.Connection, media_id: str) -> ProfileMedia | None:
    """Return profile media metadata by opaque public media_id, or None."""
    row = conn.execute(f"SELECT {_COLUMNS} FROM federation_profile_media WHERE media_id=?", (media_id,)).fetchone()
    return None if row is None else _row_to_media(row)


def find_public_profile_media_by_digest(conn: sqlite3.Connection, digest_multibase: str) -> ProfileMedia | None:
    """Return active actor profile media matching a SHA-256 multibase digest, or None."""
    prefixed = ", ".join(f"m.{col.strip()}" for col in _COLUMNS.split(","))
    row = conn.execute(
        f"SELECT {prefixed} FROM federation_profile_media m JOIN accounts a ON a.id = m.account_id WHERE m.digest_multibase=? AND a.status='active' AND a.username IS NOT NULL LIMIT 1",
        (digest_multibase,),
    ).fetchone()
    return None if row is None else _row_to_media(row)


def list_account_profile_media(conn: sqlite3.Connection, account_id: int) -> dict[ProfileSlot, ProfileMedia]:
    """Return existing avatar and header records keyed by slot for an account."""
    rows = conn.execute(f"SELECT {_COLUMNS} FROM federation_profile_media WHERE account_id=?", (account_id,)).fetchall()
    out: dict[ProfileSlot, ProfileMedia] = {}
    for row in rows:
        item = _row_to_media(row)
        out[item.slot] = item
    return out


def set_profile_media(conn: sqlite3.Connection, *, account_id: int, slot: ProfileSlot, media_id: str | None = None, store_key: str, media_type: str, byte_size: int, width: int, height: int, blurhash: str, digest_multibase: str | None = None, now: float) -> tuple[ProfileMedia, str | None]:
    """Save profile media metadata for avatar or header and queue update_actor if active. Return (record, previous_store_key). Caller commits."""
    existing = get_profile_media(conn, account_id, slot)
    old_key = existing.store_key if existing is not None else None
    new_id = media_id or f"pm_{secrets.token_urlsafe(12)}"
    conn.execute("DELETE FROM federation_profile_media WHERE account_id=? AND slot=?", (account_id, slot))
    conn.execute(
        "INSERT INTO federation_profile_media (media_id, account_id, slot, store_key, media_type, byte_size, width, height, blurhash, created_at, digest_multibase) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (new_id, account_id, slot, store_key, media_type, byte_size, width, height, blurhash, now, digest_multibase),
    )
    col = "avatar_media_key" if slot == "avatar" else "header_media_key"
    conn.execute(f"UPDATE accounts SET {col}=?, updated_at=? WHERE id=?", (store_key, now, account_id))
    acc = conn.execute("SELECT status, username FROM accounts WHERE id=?", (account_id,)).fetchone()
    if acc is not None and acc["status"] == "active" and acc["username"]:
        federation_store.add_outbox_task(conn, account_id=account_id, kind="update_actor", object_public_id=None, now=now)
    record = get_profile_media(conn, account_id, slot)
    assert record is not None
    return record, old_key


def clear_profile_media(conn: sqlite3.Connection, *, account_id: int, slot: ProfileSlot, now: float) -> str | None:
    """Clear avatar or header for an account and queue update_actor if active. Return removed store_key, or None. Caller commits."""
    existing = get_profile_media(conn, account_id, slot)
    if existing is None:
        return None
    conn.execute("DELETE FROM federation_profile_media WHERE account_id=? AND slot=?", (account_id, slot))
    col = "avatar_media_key" if slot == "avatar" else "header_media_key"
    conn.execute(f"UPDATE accounts SET {col}=NULL, updated_at=? WHERE id=?", (now, account_id))
    acc = conn.execute("SELECT status, username FROM accounts WHERE id=?", (account_id,)).fetchone()
    if acc is not None and acc["status"] == "active" and acc["username"]:
        federation_store.add_outbox_task(conn, account_id=account_id, kind="update_actor", object_public_id=None, now=now)
    return existing.store_key
