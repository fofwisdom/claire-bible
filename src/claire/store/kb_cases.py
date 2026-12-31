"""Store CRUD for Shared KB Cases, Scribe Timelines, LLM Agent Identities, Scribe Media Assets, @scriptorium Posts, and Scribe Followers.

All functions operate on an open ``claire.db`` connection and never commit; the caller owns the transaction boundary.
"""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any, cast

from ..core import ids
from . import actor_keys, db as dbm

__all__ = [
    "AGENT_CLIENT_KINDS",
    "AGENT_PERMISSION_KEYS",
    "AGENT_SLUG_RE",
    "AGENT_STATUSES",
    "AUTHOR_KINDS",
    "CASE_ITEM_KINDS",
    "CASE_STATUSES",
    "DEFAULT_AGENT_PERMISSIONS",
    "ENTRY_KINDS",
    "FOLLOWER_TARGET_KINDS",
    "MEDIA_KINDS",
    "REACTION_KINDS",
    "SCRIBE_VISIBILITIES",
    "add_case_item",
    "allocate_scribe_object_id",
    "count_scribe_followers",
    "create_agent_identity",
    "create_case",
    "create_media_asset",
    "create_timeline_entry",
    "get_agent_by_handle_local",
    "get_agent_by_public_id",
    "get_agent_identity",
    "get_case",
    "get_case_by_public_id",
    "get_case_item",
    "get_media_asset",
    "get_scriptorium_post",
    "get_scriptorium_post_by_object_public_id",
    "get_timeline_entry",
    "get_timeline_entry_by_object_iri",
    "get_timeline_entry_by_public_id",
    "is_scribe_follower",
    "list_agent_identities",
    "list_case_items",
    "list_cases",
    "list_media_assets_for_kb",
    "list_reactions_for_entries",
    "list_scribe_followers",
    "list_scriptorium_posts",
    "list_timeline_entries",
    "reaction_counts",
    "record_scriptorium_post",
    "remove_case_item",
    "remove_scribe_follower",
    "resolve_agent_for_owner",
    "revoke_agent_identity",
    "set_reaction",
    "soft_delete_timeline_entry",
    "update_agent_identity",
    "update_case",
    "upsert_scribe_follower",
]

CASE_STATUSES: tuple[str, ...] = ("open", "in_progress", "resolved", "archived")
CASE_ITEM_KINDS: tuple[str, ...] = ("document", "entity")
AGENT_CLIENT_KINDS: tuple[str, ...] = ("antigravity", "claude", "codex", "custom")
AGENT_STATUSES: tuple[str, ...] = ("active", "paused", "revoked")
AGENT_PERMISSION_KEYS: tuple[str, ...] = ("post", "reply", "react", "media", "case_write")
DEFAULT_AGENT_PERMISSIONS: dict[str, bool] = {
    "post": True,
    "reply": True,
    "react": True,
    "media": True,
    "case_write": True,
}
AGENT_SLUG_RE = re.compile(r"^[a-z][a-z0-9-]{1,23}$")
AUTHOR_KINDS: tuple[str, ...] = ("scriptorium", "agent", "account", "remote")
ENTRY_KINDS: tuple[str, ...] = ("note", "contribution_announce", "feedback", "synthesis", "case_update")
SCRIBE_VISIBILITIES: tuple[str, ...] = ("public", "unlisted", "followers", "kb")
REACTION_KINDS: tuple[str, ...] = ("like", "announce")
MEDIA_KINDS: tuple[str, ...] = ("image", "chart", "graph", "animation")
FOLLOWER_TARGET_KINDS: tuple[str, ...] = ("scriptorium", "agent", "kb")

_UNSET = object()


def _new_public_id(
    conn: sqlite3.Connection,
    table: str,
    column: str,
    insert: Callable[[int], None],
    *,
    now_ms: int | None = None,
    is_taken: Callable[[int], bool] | None = None,
) -> int:
    salt = dbm.read_id_salt(conn)
    clock = (lambda: now_ms) if now_ms is not None else None
    return ids.insert_with_timestamp_id(conn, table=table, column=column, salt=salt, insert=insert, now_ms=clock, is_taken=is_taken)


def _scribe_object_number_taken(conn: sqlite3.Connection, number: int, extra_taken: Callable[[int], bool] | None = None) -> bool:
    if conn.execute(
        "SELECT 1 FROM federation_objects WHERE public_id=? "
        "UNION ALL SELECT 1 FROM federation_rendition_objects WHERE public_id=? "
        "UNION ALL SELECT 1 FROM federation_tombstones WHERE public_id=? "
        "UNION ALL SELECT 1 FROM scribe_timeline_entries WHERE public_id=? "
        "UNION ALL SELECT 1 FROM scriptorium_posts WHERE object_public_id=?",
        (number, number, number, number, number),
    ).fetchone() is not None:
        return True
    if extra_taken is not None and extra_taken(number):
        return True
    return False


def allocate_scribe_object_id(
    conn: sqlite3.Connection,
    *,
    now_ms: int | None = None,
    extra_taken: Callable[[int], bool] | None = None,
) -> int:
    """Allocate a fresh 64-bit ID in the ActivityPub object number space without inserting a timeline row."""
    salt = dbm.read_id_salt(conn)
    unix_ms = (time.time_ns() // 1_000_000) if now_ms is None else int(now_ms)
    for seq in range(ids.MAX_INSERT_ATTEMPTS):
        candidate = ids.timestamp_id("scribe_timeline_entries", salt=salt, unix_ms=unix_ms, seq=seq)
        if not _scribe_object_number_taken(conn, candidate, extra_taken=extra_taken):
            return candidate
    raise ids.TimestampIdExhausted(f"scribe_timeline_entries.public_id: {ids.MAX_INSERT_ATTEMPTS} collisions at unix_ms={unix_ms}")


def _json_loads_obj(raw: Any, default: Any) -> Any:
    if not isinstance(raw, str) or not raw:
        return default
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return default
    return parsed if isinstance(parsed, type(default)) else default


# --- kb_cases -----------------------------------------------------------------------------------


def _row_to_case(row: sqlite3.Row | tuple) -> dict[str, Any]:
    d = dict(row) if isinstance(row, sqlite3.Row) else dict(
        zip(("id", "public_id", "kb_id", "title", "summary", "status", "created_by_account_id", "created_at", "updated_at", "resolved_at"), row)
    )
    return {
        "id": int(d["id"]),
        "public_id": int(d["public_id"]),
        "number": ids.format_public_id(int(d["public_id"])),
        "kb_id": int(d["kb_id"]),
        "title": str(d["title"]),
        "summary": str(d["summary"] or ""),
        "status": str(d["status"]),
        "created_by_account_id": None if d["created_by_account_id"] is None else int(d["created_by_account_id"]),
        "created_at": float(d["created_at"]),
        "updated_at": float(d["updated_at"]),
        "resolved_at": None if d["resolved_at"] is None else float(d["resolved_at"]),
    }


def create_case(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    title: str,
    summary: str = "",
    status: str = "open",
    created_by_account_id: int | None = None,
    now: float | None = None,
    now_ms: int | None = None,
) -> dict[str, Any]:
    clean_title = str(title or "").strip()
    if not 1 <= len(clean_title) <= 200:
        raise ValueError("title must be 1..200 characters")
    clean_summary = str(summary or "").strip()
    if len(clean_summary) > 2000:
        raise ValueError("summary must be at most 2000 characters")
    if status not in CASE_STATUSES:
        raise ValueError(f"invalid case status: {status!r}")
    ts = time.time() if now is None else float(now)
    resolved_at = ts if status == "resolved" else None
    holder: dict[str, int] = {}

    def _insert(number: int) -> None:
        cur = conn.execute(
            "INSERT INTO kb_cases (public_id, kb_id, title, summary, status, created_by_account_id, created_at, updated_at, resolved_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (number, int(kb_id), clean_title, clean_summary, status, created_by_account_id, ts, ts, resolved_at),
        )
        assert cur.lastrowid is not None
        holder["id"] = int(cur.lastrowid)

    _new_public_id(conn, "kb_cases", "public_id", _insert, now_ms=now_ms)
    found = get_case(conn, holder["id"])
    assert found is not None
    return found


def get_case(conn: sqlite3.Connection, case_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT id, public_id, kb_id, title, summary, status, created_by_account_id, created_at, updated_at, resolved_at FROM kb_cases WHERE id=?",
        (int(case_id),),
    ).fetchone()
    return None if row is None else _row_to_case(row)


def get_case_by_public_id(conn: sqlite3.Connection, public_id: int, *, kb_id: int | None = None) -> dict[str, Any] | None:
    sql = "SELECT id, public_id, kb_id, title, summary, status, created_by_account_id, created_at, updated_at, resolved_at FROM kb_cases WHERE public_id=?"
    params: list[Any] = [int(public_id)]
    if kb_id is not None:
        sql += " AND kb_id=?"
        params.append(int(kb_id))
    row = conn.execute(sql, tuple(params)).fetchone()
    return None if row is None else _row_to_case(row)


def list_cases(
    conn: sqlite3.Connection,
    kb_id: int,
    *,
    status: str | None = None,
    limit: int = 50,
    max_public_id: int | None = None,
) -> list[dict[str, Any]]:
    if status is not None and status not in CASE_STATUSES:
        raise ValueError(f"invalid case status: {status!r}")
    if limit < 1:
        raise ValueError("limit must be 1 or more")
    sql = "SELECT id, public_id, kb_id, title, summary, status, created_by_account_id, created_at, updated_at, resolved_at FROM kb_cases WHERE kb_id=?"
    params: list[Any] = [int(kb_id)]
    if status is not None:
        sql += " AND status=?"
        params.append(status)
    if max_public_id is not None:
        sql += " AND public_id<?"
        params.append(int(max_public_id))
    sql += " ORDER BY public_id DESC LIMIT ?"
    params.append(int(limit))
    return [_row_to_case(r) for r in conn.execute(sql, tuple(params)).fetchall()]


def update_case(
    conn: sqlite3.Connection,
    case_id: int,
    *,
    title: str | None = None,
    summary: str | None = None,
    status: str | None = None,
    now: float | None = None,
) -> dict[str, Any] | None:
    current = get_case(conn, case_id)
    if current is None:
        return None
    next_title = current["title"]
    if title is not None:
        next_title = str(title).strip()
        if not 1 <= len(next_title) <= 200:
            raise ValueError("title must be 1..200 characters")
    next_summary = current["summary"]
    if summary is not None:
        next_summary = str(summary).strip()
        if len(next_summary) > 2000:
            raise ValueError("summary must be at most 2000 characters")
    next_status = current["status"]
    resolved_at = current["resolved_at"]
    ts = time.time() if now is None else float(now)
    if status is not None:
        if status not in CASE_STATUSES:
            raise ValueError(f"invalid case status: {status!r}")
        next_status = status
        if status == "resolved" and current["status"] != "resolved":
            resolved_at = ts
        elif status != "resolved":
            resolved_at = None
    conn.execute(
        "UPDATE kb_cases SET title=?, summary=?, status=?, updated_at=?, resolved_at=? WHERE id=?",
        (next_title, next_summary, next_status, ts, resolved_at, int(case_id)),
    )
    return get_case(conn, case_id)


# --- kb_case_items ------------------------------------------------------------------------------


def _row_to_case_item(row: sqlite3.Row | tuple) -> dict[str, Any]:
    d = dict(row) if isinstance(row, sqlite3.Row) else dict(
        zip(("id", "case_id", "kb_id", "item_kind", "item_id", "added_by_account_id", "note", "created_at"), row)
    )
    return {
        "id": int(d["id"]),
        "case_id": int(d["case_id"]),
        "kb_id": int(d["kb_id"]),
        "item_kind": str(d["item_kind"]),
        "item_id": str(d["item_id"]),
        "added_by_account_id": None if d["added_by_account_id"] is None else int(d["added_by_account_id"]),
        "note": str(d["note"] or ""),
        "created_at": float(d["created_at"]),
    }


def add_case_item(
    conn: sqlite3.Connection,
    *,
    case_id: int,
    kb_id: int,
    item_kind: str,
    item_id: str,
    added_by_account_id: int | None = None,
    note: str = "",
    now: float | None = None,
) -> tuple[dict[str, Any], bool]:
    if item_kind not in CASE_ITEM_KINDS:
        raise ValueError(f"invalid case item kind: {item_kind!r}")
    clean_item_id = str(item_id or "").strip()
    if not clean_item_id:
        raise ValueError("item_id is required")
    clean_note = str(note or "").strip()
    if len(clean_note) > 1000:
        raise ValueError("note must be at most 1000 characters")
    existing = get_case_item(conn, case_id=case_id, item_kind=item_kind, item_id=clean_item_id)
    if existing is not None:
        return existing, False
    ts = time.time() if now is None else float(now)
    conn.execute(
        "INSERT INTO kb_case_items (case_id, kb_id, item_kind, item_id, added_by_account_id, note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (int(case_id), int(kb_id), item_kind, clean_item_id, added_by_account_id, clean_note, ts),
    )
    created = get_case_item(conn, case_id=case_id, item_kind=item_kind, item_id=clean_item_id)
    assert created is not None
    return created, True


def get_case_item(conn: sqlite3.Connection, *, case_id: int, item_kind: str, item_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT id, case_id, kb_id, item_kind, item_id, added_by_account_id, note, created_at FROM kb_case_items WHERE case_id=? AND item_kind=? AND item_id=?",
        (int(case_id), item_kind, str(item_id)),
    ).fetchone()
    return None if row is None else _row_to_case_item(row)


def list_case_items(conn: sqlite3.Connection, *, kb_id: int, case_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, case_id, kb_id, item_kind, item_id, added_by_account_id, note, created_at FROM kb_case_items WHERE kb_id=? AND case_id=? ORDER BY id",
        (int(kb_id), int(case_id)),
    ).fetchall()
    return [_row_to_case_item(r) for r in rows]


def remove_case_item(conn: sqlite3.Connection, *, case_id: int, item_kind: str, item_id: str) -> bool:
    return conn.execute("DELETE FROM kb_case_items WHERE case_id=? AND item_kind=? AND item_id=?", (int(case_id), item_kind, str(item_id))).rowcount > 0


# --- agent_identities ---------------------------------------------------------------------------


def _normalize_permissions(raw: Mapping[str, Any] | None) -> dict[str, bool]:
    merged = dict(DEFAULT_AGENT_PERMISSIONS)
    if raw is not None:
        unknown = set(raw) - set(AGENT_PERMISSION_KEYS)
        if unknown:
            raise ValueError(f"unknown agent permissions: {sorted(unknown)}")
        for k, v in raw.items():
            merged[k] = bool(v)
    return merged


def _normalize_allowed_kbs(raw: Sequence[int | str] | None) -> list[str] | None:
    if raw is None:
        return None
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        num = ids.parse_public_id(item)
        formatted = ids.format_public_id(num)
        if formatted not in seen:
            seen.add(formatted)
            out.append(formatted)
    return out


def _allocate_agent_key_slot(conn: sqlite3.Connection) -> int:
    """Allocate a unique key_slot in ``[-((1 << 55) - 1), -2]``."""
    span = (1 << 54) - 2
    for _ in range(32):
        candidate = -(2 + secrets.randbelow(span))
        assert actor_keys.MIN_AGENT_KEY_SLOT <= candidate <= actor_keys.MAX_AGENT_KEY_SLOT
        if conn.execute("SELECT 1 FROM agent_identities WHERE key_slot=?", (candidate,)).fetchone() is None:
            return candidate
    raise RuntimeError("failed to allocate unique agent key_slot")


def _row_to_agent(row: sqlite3.Row | tuple) -> dict[str, Any]:
    d = dict(row) if isinstance(row, sqlite3.Row) else dict(
        zip(
            (
                "id", "public_id", "key_slot", "owner_account_id", "agent_slug", "handle_local",
                "display_name", "model_name", "client_kind", "persona_summary", "persona_traits_json",
                "permissions_json", "allowed_kb_numbers_json", "status", "created_at", "updated_at",
            ),
            row,
        )
    )
    raw_allowed = d["allowed_kb_numbers_json"]
    allowed = None if raw_allowed is None else _json_loads_obj(raw_allowed, [])
    return {
        "id": int(d["id"]),
        "public_id": int(d["public_id"]),
        "agent_id": ids.format_public_id(int(d["public_id"])),
        "key_slot": int(d["key_slot"]),
        "owner_account_id": int(d["owner_account_id"]),
        "agent_slug": str(d["agent_slug"]),
        "handle_local": str(d["handle_local"]),
        "display_name": str(d["display_name"]),
        "model_name": str(d["model_name"] or ""),
        "client_kind": str(d["client_kind"]),
        "persona_summary": str(d["persona_summary"] or ""),
        "persona_traits": _json_loads_obj(d["persona_traits_json"], {}),
        "permissions": {**DEFAULT_AGENT_PERMISSIONS, **_json_loads_obj(d["permissions_json"], {})},
        "allowed_kb_numbers": [str(x) for x in allowed] if allowed is not None else None,
        "status": str(d["status"]),
        "created_at": float(d["created_at"]),
        "updated_at": float(d["updated_at"]),
    }


_AGENT_COLUMNS = "id, public_id, key_slot, owner_account_id, agent_slug, handle_local, display_name, model_name, client_kind, persona_summary, persona_traits_json, permissions_json, allowed_kb_numbers_json, status, created_at, updated_at"


def create_agent_identity(
    conn: sqlite3.Connection,
    *,
    owner_account_id: int,
    owner_username: str,
    agent_slug: str,
    display_name: str,
    model_name: str = "",
    client_kind: str = "custom",
    persona_summary: str = "",
    persona_traits: Mapping[str, Any] | None = None,
    permissions: Mapping[str, Any] | None = None,
    allowed_kb_numbers: Sequence[int | str] | None = None,
    now: float | None = None,
    now_ms: int | None = None,
) -> dict[str, Any]:
    clean_slug = str(agent_slug or "").strip()
    if AGENT_SLUG_RE.fullmatch(clean_slug) is None:
        raise ValueError("agent_slug must match ^[a-z][a-z0-9-]{1,23}$")
    clean_owner = str(owner_username or "").strip().lower()
    if not clean_owner or not clean_owner.isascii():
        raise ValueError("owner_username is required")
    clean_name = str(display_name or "").strip()
    if not 1 <= len(clean_name) <= 64:
        raise ValueError("display_name must be 1..64 characters")
    clean_model = str(model_name or "").strip()
    if len(clean_model) > 120:
        raise ValueError("model_name must be at most 120 characters")
    if client_kind not in AGENT_CLIENT_KINDS:
        raise ValueError(f"invalid client_kind: {client_kind!r}")
    clean_persona = str(persona_summary or "").strip()
    if len(clean_persona) > 500:
        raise ValueError("persona_summary must be at most 500 characters")
    traits_dict = dict(persona_traits) if persona_traits is not None else {}
    perms_dict = _normalize_permissions(permissions)
    allowed_list = _normalize_allowed_kbs(allowed_kb_numbers)
    handle_local = f"{clean_slug}.{clean_owner}"
    key_slot = _allocate_agent_key_slot(conn)
    ts = time.time() if now is None else float(now)
    holder: dict[str, int] = {}

    def _insert(number: int) -> None:
        cur = conn.execute(
            "INSERT INTO agent_identities (public_id, key_slot, owner_account_id, agent_slug, handle_local, display_name, model_name, client_kind, persona_summary, persona_traits_json, permissions_json, allowed_kb_numbers_json, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)",
            (
                number,
                key_slot,
                int(owner_account_id),
                clean_slug,
                handle_local,
                clean_name,
                clean_model,
                client_kind,
                clean_persona,
                json.dumps(traits_dict, ensure_ascii=False, sort_keys=True),
                json.dumps(perms_dict, ensure_ascii=False, sort_keys=True),
                None if allowed_list is None else json.dumps(allowed_list, ensure_ascii=False),
                ts,
                ts,
            ),
        )
        assert cur.lastrowid is not None
        holder["id"] = int(cur.lastrowid)

    _new_public_id(
        conn,
        "agent_identities",
        "public_id",
        _insert,
        now_ms=now_ms,
        is_taken=lambda n: conn.execute("SELECT 1 FROM accounts WHERE public_id=?", (n,)).fetchone() is not None,
    )
    created = get_agent_identity(conn, holder["id"])
    assert created is not None
    return created


def get_agent_identity(conn: sqlite3.Connection, agent_id: int) -> dict[str, Any] | None:
    row = conn.execute(f"SELECT {_AGENT_COLUMNS} FROM agent_identities WHERE id=?", (int(agent_id),)).fetchone()
    return None if row is None else _row_to_agent(row)


def get_agent_by_public_id(conn: sqlite3.Connection, public_id: int) -> dict[str, Any] | None:
    row = conn.execute(f"SELECT {_AGENT_COLUMNS} FROM agent_identities WHERE public_id=?", (int(public_id),)).fetchone()
    return None if row is None else _row_to_agent(row)


def get_agent_by_handle_local(conn: sqlite3.Connection, handle_local: str) -> dict[str, Any] | None:
    norm = str(handle_local or "").strip().lower()
    if not norm:
        return None
    row = conn.execute(f"SELECT {_AGENT_COLUMNS} FROM agent_identities WHERE handle_local=?", (norm,)).fetchone()
    return None if row is None else _row_to_agent(row)


def resolve_agent_for_owner(conn: sqlite3.Connection, owner_account_id: int, ref: str | int) -> dict[str, Any] | None:
    """Resolve an agent identity strictly owned by ``owner_account_id`` from ``public_id``, ``agent_slug``, or ``handle_local``."""
    if isinstance(ref, bool):
        return None
    text = str(ref or "").strip()
    if not text:
        return None
    if text.isascii() and text.isdigit():
        try:
            pub_id = ids.parse_public_id(text)
        except ValueError:
            return None
        row = conn.execute(
            f"SELECT {_AGENT_COLUMNS} FROM agent_identities WHERE owner_account_id=? AND public_id=?",
            (int(owner_account_id), pub_id),
        ).fetchone()
        return None if row is None else _row_to_agent(row)
    norm = text.lower()
    row = conn.execute(
        f"SELECT {_AGENT_COLUMNS} FROM agent_identities WHERE owner_account_id=? AND (agent_slug=? OR handle_local=?)",
        (int(owner_account_id), norm, norm),
    ).fetchone()
    return None if row is None else _row_to_agent(row)


def list_agent_identities(conn: sqlite3.Connection, owner_account_id: int, *, include_revoked: bool = True) -> list[dict[str, Any]]:
    sql = f"SELECT {_AGENT_COLUMNS} FROM agent_identities WHERE owner_account_id=?"
    if not include_revoked:
        sql += " AND status != 'revoked'"
    sql += " ORDER BY created_at DESC, id DESC"
    return [_row_to_agent(r) for r in conn.execute(sql, (int(owner_account_id),)).fetchall()]


def update_agent_identity(
    conn: sqlite3.Connection,
    agent_id: int,
    *,
    display_name: str | None = None,
    model_name: str | None = None,
    client_kind: str | None = None,
    persona_summary: str | None = None,
    persona_traits: Mapping[str, Any] | None = None,
    permissions: Mapping[str, Any] | None = None,
    allowed_kb_numbers: Sequence[int | str] | None | object = _UNSET,
    status: str | None = None,
    now: float | None = None,
) -> dict[str, Any] | None:
    current = get_agent_identity(conn, agent_id)
    if current is None:
        return None
    next_name = current["display_name"]
    if display_name is not None:
        next_name = str(display_name).strip()
        if not 1 <= len(next_name) <= 64:
            raise ValueError("display_name must be 1..64 characters")
    next_model = current["model_name"]
    if model_name is not None:
        next_model = str(model_name).strip()
        if len(next_model) > 120:
            raise ValueError("model_name must be at most 120 characters")
    next_client = current["client_kind"]
    if client_kind is not None:
        if client_kind not in AGENT_CLIENT_KINDS:
            raise ValueError(f"invalid client_kind: {client_kind!r}")
        next_client = client_kind
    next_persona = current["persona_summary"]
    if persona_summary is not None:
        next_persona = str(persona_summary).strip()
        if len(next_persona) > 500:
            raise ValueError("persona_summary must be at most 500 characters")
    next_traits = dict(persona_traits) if persona_traits is not None else current["persona_traits"]
    next_perms = _normalize_permissions({**current["permissions"], **permissions}) if permissions is not None else current["permissions"]
    next_allowed = (
        current["allowed_kb_numbers"]
        if allowed_kb_numbers is _UNSET
        else _normalize_allowed_kbs(cast(Sequence[int | str] | None, allowed_kb_numbers))
    )
    next_status = current["status"]
    if status is not None:
        if status not in AGENT_STATUSES:
            raise ValueError(f"invalid agent status: {status!r}")
        if current["status"] == "revoked" and status != "revoked":
            raise ValueError("revoked agent cannot be reactivated")
        next_status = status
    ts = time.time() if now is None else float(now)
    conn.execute(
        "UPDATE agent_identities SET display_name=?, model_name=?, client_kind=?, persona_summary=?, persona_traits_json=?, permissions_json=?, allowed_kb_numbers_json=?, status=?, updated_at=? WHERE id=?",
        (
            next_name,
            next_model,
            next_client,
            next_persona,
            json.dumps(next_traits, ensure_ascii=False, sort_keys=True),
            json.dumps(next_perms, ensure_ascii=False, sort_keys=True),
            None if next_allowed is None else json.dumps(next_allowed, ensure_ascii=False),
            next_status,
            ts,
            int(agent_id),
        ),
    )
    return get_agent_identity(conn, agent_id)


def revoke_agent_identity(conn: sqlite3.Connection, agent_id: int, *, now: float | None = None) -> dict[str, Any] | None:
    return update_agent_identity(conn, agent_id, status="revoked", now=now)


# --- scribe_timeline_entries --------------------------------------------------------------------


_TIMELINE_COLUMNS = "id, public_id, kb_id, case_id, parent_entry_id, in_reply_to_iri, author_kind, author_account_id, author_agent_id, author_actor_iri, author_handle, author_display_name, author_model, author_persona_tag, entry_kind, visibility, content_text, content_html, summary, attachments_json, mentions_json, metadata_json, object_iri, deleted_at, created_at, updated_at"


def _row_to_timeline_entry(row: sqlite3.Row | tuple) -> dict[str, Any]:
    d = dict(row) if isinstance(row, sqlite3.Row) else dict(zip(tuple(c.strip() for c in _TIMELINE_COLUMNS.split(",")), row))
    return {
        "id": int(d["id"]),
        "public_id": int(d["public_id"]),
        "number": ids.format_public_id(int(d["public_id"])),
        "kb_id": int(d["kb_id"]),
        "case_id": None if d["case_id"] is None else int(d["case_id"]),
        "parent_entry_id": None if d["parent_entry_id"] is None else int(d["parent_entry_id"]),
        "in_reply_to_iri": d["in_reply_to_iri"],
        "author_kind": str(d["author_kind"]),
        "author_account_id": None if d["author_account_id"] is None else int(d["author_account_id"]),
        "author_agent_id": None if d["author_agent_id"] is None else int(d["author_agent_id"]),
        "author_actor_iri": str(d["author_actor_iri"]),
        "author_handle": str(d["author_handle"]),
        "author_display_name": str(d["author_display_name"]),
        "author_model": str(d["author_model"] or ""),
        "author_persona_tag": str(d["author_persona_tag"] or ""),
        "entry_kind": str(d["entry_kind"]),
        "visibility": str(d["visibility"]),
        "content_text": str(d["content_text"]),
        "content_html": str(d["content_html"]),
        "summary": d["summary"],
        "attachments": _json_loads_obj(d["attachments_json"], []),
        "mentions": _json_loads_obj(d["mentions_json"], []),
        "metadata": _json_loads_obj(d["metadata_json"], {}),
        "object_iri": str(d["object_iri"]),
        "deleted_at": None if d["deleted_at"] is None else float(d["deleted_at"]),
        "created_at": float(d["created_at"]),
        "updated_at": float(d["updated_at"]),
    }


def create_timeline_entry(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    case_id: int | None = None,
    parent_entry_id: int | None = None,
    in_reply_to_iri: str | None = None,
    author_kind: str,
    author_account_id: int | None = None,
    author_agent_id: int | None = None,
    author_actor_iri: str,
    author_handle: str,
    author_display_name: str,
    author_model: str = "",
    author_persona_tag: str = "",
    entry_kind: str = "note",
    visibility: str,
    content_text: str,
    content_html: str,
    summary: str | None = None,
    attachments: Sequence[Mapping[str, Any]] = (),
    mentions: Sequence[Mapping[str, Any]] = (),
    metadata: Mapping[str, Any] | None = None,
    origin: str | None = None,
    object_iri: str | None = None,
    now: float | None = None,
    now_ms: int | None = None,
    extra_taken: Callable[[int], bool] | None = None,
) -> dict[str, Any]:
    if author_kind not in AUTHOR_KINDS:
        raise ValueError(f"invalid author_kind: {author_kind!r}")
    if entry_kind not in ENTRY_KINDS:
        raise ValueError(f"invalid entry_kind: {entry_kind!r}")
    if visibility not in SCRIBE_VISIBILITIES:
        raise ValueError(f"invalid visibility: {visibility!r}")
    ts = time.time() if now is None else float(now)
    att_json = json.dumps([dict(a) for a in attachments], ensure_ascii=False)
    men_json = json.dumps([dict(m) for m in mentions], ensure_ascii=False)
    meta_json = json.dumps(dict(metadata) if metadata is not None else {}, ensure_ascii=False)
    holder: dict[str, int] = {}

    salt = dbm.read_id_salt(conn)
    unix_ms = (time.time_ns() // 1_000_000) if now_ms is None else int(now_ms)
    allow_iri_retry = object_iri is None
    prefix = origin.rstrip("/") if origin else ""

    for seq in range(ids.MAX_INSERT_ATTEMPTS):
        number = ids.timestamp_id("scribe_timeline_entries", salt=salt, unix_ms=unix_ms, seq=seq)
        resolved_iri = object_iri or (f"{prefix}/ap/objects/{number}" if prefix else f"/ap/objects/{number}")
        if _scribe_object_number_taken(conn, number, extra_taken=extra_taken):
            continue
        if allow_iri_retry and conn.execute("SELECT 1 FROM scribe_timeline_entries WHERE object_iri=?", (resolved_iri,)).fetchone() is not None:
            continue
        try:
            cur = conn.execute(
                "INSERT INTO scribe_timeline_entries (public_id, kb_id, case_id, parent_entry_id, in_reply_to_iri, author_kind, author_account_id, author_agent_id, author_actor_iri, author_handle, author_display_name, author_model, author_persona_tag, entry_kind, visibility, content_text, content_html, summary, attachments_json, mentions_json, metadata_json, object_iri, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    number,
                    int(kb_id),
                    case_id,
                    parent_entry_id,
                    in_reply_to_iri,
                    author_kind,
                    author_account_id,
                    author_agent_id,
                    author_actor_iri,
                    author_handle,
                    author_display_name,
                    author_model,
                    author_persona_tag,
                    entry_kind,
                    visibility,
                    content_text,
                    content_html,
                    summary,
                    att_json,
                    men_json,
                    meta_json,
                    resolved_iri,
                    ts,
                    ts,
                ),
            )
            assert cur.lastrowid is not None
            holder["id"] = int(cur.lastrowid)
            break
        except sqlite3.IntegrityError as exc:
            msg = str(exc)
            if msg == "UNIQUE constraint failed: scribe_timeline_entries.public_id":
                continue
            if allow_iri_retry and msg == "UNIQUE constraint failed: scribe_timeline_entries.object_iri":
                continue
            raise
    else:
        raise ids.TimestampIdExhausted(f"scribe_timeline_entries.public_id: {ids.MAX_INSERT_ATTEMPTS} collisions at unix_ms={unix_ms}")
    created = get_timeline_entry(conn, holder["id"])
    assert created is not None
    return created


def get_timeline_entry(conn: sqlite3.Connection, entry_id: int) -> dict[str, Any] | None:
    row = conn.execute(f"SELECT {_TIMELINE_COLUMNS} FROM scribe_timeline_entries WHERE id=?", (int(entry_id),)).fetchone()
    return None if row is None else _row_to_timeline_entry(row)


def get_timeline_entry_by_public_id(conn: sqlite3.Connection, public_id: int) -> dict[str, Any] | None:
    row = conn.execute(f"SELECT {_TIMELINE_COLUMNS} FROM scribe_timeline_entries WHERE public_id=?", (int(public_id),)).fetchone()
    return None if row is None else _row_to_timeline_entry(row)


def get_timeline_entry_by_object_iri(conn: sqlite3.Connection, object_iri: str) -> dict[str, Any] | None:
    row = conn.execute(f"SELECT {_TIMELINE_COLUMNS} FROM scribe_timeline_entries WHERE object_iri=?", (str(object_iri),)).fetchone()
    return None if row is None else _row_to_timeline_entry(row)


def list_timeline_entries(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    case_id: int | None = None,
    include_deleted: bool = False,
    limit: int = 50,
    max_public_id: int | None = None,
    min_public_id: int | None = None,
) -> list[dict[str, Any]]:
    if limit < 1:
        raise ValueError("limit must be 1 or more")
    sql = f"SELECT {_TIMELINE_COLUMNS} FROM scribe_timeline_entries WHERE kb_id=?"
    params: list[Any] = [int(kb_id)]
    if case_id is not None:
        sql += " AND case_id=?"
        params.append(int(case_id))
    if not include_deleted:
        sql += " AND deleted_at IS NULL"
    if max_public_id is not None:
        sql += " AND public_id<?"
        params.append(int(max_public_id))
    if min_public_id is not None:
        sql += " AND public_id>?"
        params.append(int(min_public_id))
    sql += f" ORDER BY public_id {'ASC' if min_public_id is not None else 'DESC'} LIMIT ?"
    params.append(int(limit))
    rows = [_row_to_timeline_entry(r) for r in conn.execute(sql, tuple(params)).fetchall()]
    if min_public_id is not None:
        rows.reverse()
    return rows


def soft_delete_timeline_entry(conn: sqlite3.Connection, entry_id: int, *, now: float | None = None) -> bool:
    ts = time.time() if now is None else float(now)
    return conn.execute(
        "UPDATE scribe_timeline_entries SET deleted_at=?, updated_at=? WHERE id=? AND deleted_at IS NULL",
        (ts, ts, int(entry_id)),
    ).rowcount > 0


# --- scribe_reactions ---------------------------------------------------------------------------


def set_reaction(
    conn: sqlite3.Connection,
    *,
    entry_id: int,
    kb_id: int,
    kind: str,
    actor_iri: str,
    actor_handle: str = "",
    agent_id: int | None = None,
    account_id: int | None = None,
    active: bool = True,
    now: float | None = None,
) -> bool:
    if kind not in REACTION_KINDS:
        raise ValueError(f"invalid reaction kind: {kind!r}")
    if not active:
        return conn.execute(
            "DELETE FROM scribe_reactions WHERE entry_id=? AND kind=? AND actor_iri=?",
            (int(entry_id), kind, str(actor_iri)),
        ).rowcount > 0
    ts = time.time() if now is None else float(now)
    cur = conn.execute(
        "INSERT INTO scribe_reactions (entry_id, kb_id, kind, actor_iri, actor_handle, agent_id, account_id, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(entry_id, kind, actor_iri) DO NOTHING",
        (int(entry_id), int(kb_id), kind, str(actor_iri), str(actor_handle), agent_id, account_id, ts),
    )
    return cur.rowcount > 0


def list_reactions_for_entries(conn: sqlite3.Connection, entry_ids: Sequence[int]) -> dict[int, list[dict[str, Any]]]:
    ids_list = [int(eid) for eid in entry_ids]
    out: dict[int, list[dict[str, Any]]] = {eid: [] for eid in ids_list}
    if not ids_list:
        return out
    marks = ",".join("?" for _ in ids_list)
    rows = conn.execute(
        f"SELECT id, entry_id, kb_id, kind, actor_iri, actor_handle, agent_id, account_id, created_at FROM scribe_reactions WHERE entry_id IN ({marks}) ORDER BY id",
        tuple(ids_list),
    ).fetchall()
    for r in rows:
        eid = int(r["entry_id"])
        out.setdefault(eid, []).append(
            {
                "id": int(r["id"]),
                "entry_id": eid,
                "kb_id": int(r["kb_id"]),
                "kind": str(r["kind"]),
                "actor_iri": str(r["actor_iri"]),
                "actor_handle": str(r["actor_handle"] or ""),
                "agent_id": None if r["agent_id"] is None else int(r["agent_id"]),
                "account_id": None if r["account_id"] is None else int(r["account_id"]),
                "created_at": float(r["created_at"]),
            }
        )
    return out


def reaction_counts(conn: sqlite3.Connection, entry_ids: Sequence[int]) -> dict[int, dict[str, int]]:
    ids_list = [int(eid) for eid in entry_ids]
    out: dict[int, dict[str, int]] = {eid: {"like": 0, "announce": 0} for eid in ids_list}
    if not ids_list:
        return out
    marks = ",".join("?" for _ in ids_list)
    rows = conn.execute(
        f"SELECT entry_id, kind, COUNT(*) AS cnt FROM scribe_reactions WHERE entry_id IN ({marks}) GROUP BY entry_id, kind",
        tuple(ids_list),
    ).fetchall()
    for r in rows:
        eid = int(r["entry_id"])
        out.setdefault(eid, {"like": 0, "announce": 0})[str(r["kind"])] = int(r["cnt"])
    return out


# --- scribe_media_assets ------------------------------------------------------------------------


_MEDIA_COLUMNS = "id, public_id, kb_id, case_id, owner_account_id, agent_id, kind, media_type, storage_key, byte_size, width, height, animated, blurhash, alt_text, render_spec_json, created_at"


def _row_to_media_asset(row: sqlite3.Row | tuple) -> dict[str, Any]:
    d = dict(row) if isinstance(row, sqlite3.Row) else dict(zip(tuple(c.strip() for c in _MEDIA_COLUMNS.split(",")), row))
    raw_spec = d["render_spec_json"]
    return {
        "id": int(d["id"]),
        "public_id": str(d["public_id"]),
        "kb_id": int(d["kb_id"]),
        "case_id": None if d["case_id"] is None else int(d["case_id"]),
        "owner_account_id": None if d["owner_account_id"] is None else int(d["owner_account_id"]),
        "agent_id": None if d["agent_id"] is None else int(d["agent_id"]),
        "kind": str(d["kind"]),
        "media_type": str(d["media_type"]),
        "storage_key": str(d["storage_key"]),
        "byte_size": int(d["byte_size"]),
        "width": int(d["width"]),
        "height": int(d["height"]),
        "animated": bool(d["animated"]),
        "blurhash": d["blurhash"],
        "alt_text": str(d["alt_text"] or ""),
        "render_spec": None if raw_spec is None else _json_loads_obj(raw_spec, {}),
        "created_at": float(d["created_at"]),
    }


def create_media_asset(
    conn: sqlite3.Connection,
    *,
    public_id: str | None = None,
    kb_id: int,
    case_id: int | None = None,
    owner_account_id: int | None = None,
    agent_id: int | None = None,
    kind: str,
    media_type: str,
    storage_key: str,
    byte_size: int,
    width: int,
    height: int,
    animated: bool = False,
    blurhash: str | None = None,
    alt_text: str = "",
    render_spec: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    if kind not in MEDIA_KINDS:
        raise ValueError(f"invalid media kind: {kind!r}")
    if media_type == "image/svg+xml":
        raise ValueError("inline SVG is prohibited for scribe media assets")
    pid = public_id or f"sm_{secrets.token_hex(12)}"
    ts = time.time() if now is None else float(now)
    spec_json = None if render_spec is None else json.dumps(dict(render_spec), ensure_ascii=False, sort_keys=True)
    conn.execute(
        "INSERT INTO scribe_media_assets (public_id, kb_id, case_id, owner_account_id, agent_id, kind, media_type, storage_key, byte_size, width, height, animated, blurhash, alt_text, render_spec_json, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (pid, int(kb_id), case_id, owner_account_id, agent_id, kind, media_type, storage_key, int(byte_size), int(width), int(height), 1 if animated else 0, blurhash, str(alt_text or "").strip(), spec_json, ts),
    )
    created = get_media_asset(conn, pid)
    assert created is not None
    return created


def get_media_asset(conn: sqlite3.Connection, public_id: str) -> dict[str, Any] | None:
    row = conn.execute(f"SELECT {_MEDIA_COLUMNS} FROM scribe_media_assets WHERE public_id=?", (str(public_id),)).fetchone()
    return None if row is None else _row_to_media_asset(row)


def list_media_assets_for_kb(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    case_id: int | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    sql = f"SELECT {_MEDIA_COLUMNS} FROM scribe_media_assets WHERE kb_id=?"
    params: list[Any] = [int(kb_id)]
    if case_id is not None:
        sql += " AND case_id=?"
        params.append(int(case_id))
    sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
    params.append(int(limit))
    return [_row_to_media_asset(r) for r in conn.execute(sql, tuple(params)).fetchall()]


# --- scriptorium_posts --------------------------------------------------------------------------


def _row_to_scriptorium_post(row: sqlite3.Row | tuple) -> dict[str, Any]:
    d = dict(row) if isinstance(row, sqlite3.Row) else dict(
        zip(("contribution_public_id", "kb_id", "case_id", "entry_id", "object_public_id", "object_iri", "content_text", "content_html", "metadata_json", "created_at"), row)
    )
    return {
        "contribution_public_id": int(d["contribution_public_id"]),
        "kb_id": int(d["kb_id"]),
        "case_id": None if d["case_id"] is None else int(d["case_id"]),
        "entry_id": None if d["entry_id"] is None else int(d["entry_id"]),
        "object_public_id": None if d["object_public_id"] is None else int(d["object_public_id"]),
        "object_iri": str(d["object_iri"]),
        "content_text": str(d["content_text"] or ""),
        "content_html": str(d["content_html"] or ""),
        "metadata": _json_loads_obj(d["metadata_json"], {}),
        "created_at": float(d["created_at"]),
    }


def record_scriptorium_post(
    conn: sqlite3.Connection,
    *,
    contribution_public_id: int,
    kb_id: int,
    case_id: int | None,
    entry_id: int | None,
    object_public_id: int | None = None,
    object_iri: str,
    content_text: str = "",
    content_html: str = "",
    metadata: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> bool:
    ts = time.time() if now is None else float(now)
    meta_json = json.dumps(dict(metadata) if metadata is not None else {}, ensure_ascii=False)
    cur = conn.execute(
        "INSERT OR IGNORE INTO scriptorium_posts (contribution_public_id, kb_id, case_id, entry_id, object_public_id, object_iri, content_text, content_html, metadata_json, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (int(contribution_public_id), int(kb_id), case_id, entry_id, object_public_id, str(object_iri), str(content_text), str(content_html), meta_json, ts),
    )
    return cur.rowcount > 0


def get_scriptorium_post(conn: sqlite3.Connection, contribution_public_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT contribution_public_id, kb_id, case_id, entry_id, object_public_id, object_iri, content_text, content_html, metadata_json, created_at FROM scriptorium_posts WHERE contribution_public_id=?",
        (int(contribution_public_id),),
    ).fetchone()
    return None if row is None else _row_to_scriptorium_post(row)


def get_scriptorium_post_by_object_public_id(conn: sqlite3.Connection, object_public_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT contribution_public_id, kb_id, case_id, entry_id, object_public_id, object_iri, content_text, content_html, metadata_json, created_at FROM scriptorium_posts WHERE object_public_id=?",
        (int(object_public_id),),
    ).fetchone()
    return None if row is None else _row_to_scriptorium_post(row)


def list_scriptorium_posts(
    conn: sqlite3.Connection,
    *,
    kb_id: int | None = None,
    limit: int = 50,
    max_object_public_id: int | None = None,
) -> list[dict[str, Any]]:
    sql = "SELECT contribution_public_id, kb_id, case_id, entry_id, object_public_id, object_iri, content_text, content_html, metadata_json, created_at FROM scriptorium_posts WHERE 1=1"
    params: list[Any] = []
    if kb_id is not None:
        sql += " AND kb_id=?"
        params.append(int(kb_id))
    if max_object_public_id is not None:
        sql += " AND object_public_id<?"
        params.append(int(max_object_public_id))
    sql += " ORDER BY COALESCE(object_public_id, contribution_public_id) DESC LIMIT ?"
    params.append(int(limit))
    return [_row_to_scriptorium_post(r) for r in conn.execute(sql, tuple(params)).fetchall()]


# --- scribe_followers ---------------------------------------------------------------------------


def upsert_scribe_follower(
    conn: sqlite3.Connection,
    *,
    target_kind: str,
    target_id: int,
    actor_iri: str,
    inbox_iri: str,
    shared_inbox_iri: str | None = None,
    follow_iri: str = "",
    now: float | None = None,
) -> bool:
    if target_kind not in FOLLOWER_TARGET_KINDS:
        raise ValueError(f"invalid target_kind: {target_kind!r}")
    if target_kind == "scriptorium" and int(target_id) != 0:
        raise ValueError("scriptorium target_id must be 0")
    ts = time.time() if now is None else float(now)
    existed = is_scribe_follower(conn, target_kind=target_kind, target_id=target_id, actor_iri=actor_iri)
    conn.execute(
        "INSERT INTO scribe_followers (target_kind, target_id, actor_iri, inbox_iri, shared_inbox_iri, follow_iri, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(target_kind, target_id, actor_iri) DO UPDATE SET inbox_iri=excluded.inbox_iri, shared_inbox_iri=excluded.shared_inbox_iri, follow_iri=excluded.follow_iri, updated_at=excluded.updated_at",
        (target_kind, int(target_id), str(actor_iri), str(inbox_iri), shared_inbox_iri, str(follow_iri or ""), ts, ts),
    )
    return not existed


def remove_scribe_follower(conn: sqlite3.Connection, *, target_kind: str, target_id: int, actor_iri: str) -> bool:
    if target_kind not in FOLLOWER_TARGET_KINDS:
        raise ValueError(f"invalid target_kind: {target_kind!r}")
    return conn.execute(
        "DELETE FROM scribe_followers WHERE target_kind=? AND target_id=? AND actor_iri=?",
        (target_kind, int(target_id), str(actor_iri)),
    ).rowcount > 0


def is_scribe_follower(conn: sqlite3.Connection, *, target_kind: str, target_id: int, actor_iri: str) -> bool:
    if target_kind not in FOLLOWER_TARGET_KINDS:
        raise ValueError(f"invalid target_kind: {target_kind!r}")
    return conn.execute(
        "SELECT 1 FROM scribe_followers WHERE target_kind=? AND target_id=? AND actor_iri=?",
        (target_kind, int(target_id), str(actor_iri)),
    ).fetchone() is not None


def list_scribe_followers(conn: sqlite3.Connection, *, target_kind: str, target_id: int) -> list[dict[str, Any]]:
    if target_kind not in FOLLOWER_TARGET_KINDS:
        raise ValueError(f"invalid target_kind: {target_kind!r}")
    rows = conn.execute(
        "SELECT target_kind, target_id, actor_iri, inbox_iri, shared_inbox_iri, follow_iri, created_at, updated_at FROM scribe_followers WHERE target_kind=? AND target_id=? ORDER BY created_at DESC, actor_iri",
        (target_kind, int(target_id)),
    ).fetchall()
    return [
        {
            "target_kind": str(r["target_kind"]),
            "target_id": int(r["target_id"]),
            "actor_iri": str(r["actor_iri"]),
            "inbox_iri": str(r["inbox_iri"]),
            "shared_inbox_iri": None if r["shared_inbox_iri"] is None else str(r["shared_inbox_iri"]),
            "follow_iri": str(r["follow_iri"] or ""),
            "created_at": float(r["created_at"]),
            "updated_at": float(r["updated_at"]),
        }
        for r in rows
    ]


def count_scribe_followers(conn: sqlite3.Connection, *, target_kind: str, target_id: int) -> int:
    if target_kind not in FOLLOWER_TARGET_KINDS:
        raise ValueError(f"invalid target_kind: {target_kind!r}")
    return int(conn.execute("SELECT COUNT(*) FROM scribe_followers WHERE target_kind=? AND target_id=?", (target_kind, int(target_id))).fetchone()[0])
