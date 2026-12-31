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
    "AGENT_PLUGIN_KINDS",
    "AGENT_PERMISSION_KEYS",
    "AGENT_SLUG_RE",
    "AGENT_STATUSES",
    "AUTHOR_KINDS",
    "BREAKER_STATES",
    "CASE_EVENTS_MAX_PER_KB",
    "CASE_EVENT_TYPES",
    "CASE_ITEM_KINDS",
    "CASE_STATUSES",
    "CASE_TURN_BUDGET_MAX",
    "CASE_WEBHOOKS_MAX_PER_KB",
    "CASE_WEBHOOK_DELIVERIES_MAX_PER_WEBHOOK",
    "DEFAULT_AGENT_PERMISSIONS",
    "ENTRY_KINDS",
    "FOLLOWER_TARGET_KINDS",
    "MEDIA_KINDS",
    "REACTION_KINDS",
    "SCRIBE_VISIBILITIES",
    "SYNTHESIS_CLAIM_KINDS",
    "SYNTHESIS_CLAIM_STATUSES",
    "SYNTHESIS_ROUND_STATUSES",
    "SYNTHESIS_STANCES",
    "WEBHOOK_DELIVERY_STATUSES",
    "ack_case_event_cursor",
    "add_case_item",
    "allocate_scribe_object_id",
    "cancel_pending_deliveries_for_webhook",
    "consume_case_turn",
    "count_case_webhooks",
    "count_scribe_followers",
    "create_agent_identity",
    "create_case",
    "create_case_webhook",
    "create_media_asset",
    "create_synthesis_claim",
    "create_synthesis_round",
    "create_timeline_entry",
    "delete_case_webhook",
    "delete_kb_collab_rows",
    "enqueue_case_webhook_delivery",
    "enqueue_matching_webhook_deliveries",
    "get_agent_by_handle_local",
    "get_agent_by_public_id",
    "get_agent_identity",
    "get_case",
    "get_case_by_public_id",
    "get_case_event",
    "get_case_event_by_public_id",
    "get_case_event_cursor",
    "get_case_item",
    "get_case_webhook",
    "get_case_webhook_by_public_id",
    "get_case_webhook_secret_material",
    "get_media_asset",
    "get_scriptorium_post",
    "get_scriptorium_post_by_object_public_id",
    "get_synthesis_claim",
    "get_synthesis_claim_by_public_id",
    "get_synthesis_round",
    "get_synthesis_round_by_number",
    "get_synthesis_round_by_public_id",
    "get_timeline_entry",
    "get_timeline_entry_by_object_iri",
    "get_timeline_entry_by_public_id",
    "get_webhook_delivery",
    "is_scribe_follower",
    "list_agent_identities",
    "list_case_events",
    "list_case_items",
    "list_case_webhooks",
    "list_cases",
    "list_due_webhook_deliveries",
    "list_media_assets_for_kb",
    "list_reactions_for_entries",
    "list_scribe_followers",
    "list_scriptorium_posts",
    "list_synthesis_claims",
    "list_synthesis_rounds",
    "list_timeline_entries",
    "list_webhook_deliveries",
    "max_case_event_id",
    "reaction_counts",
    "record_case_event",
    "record_scriptorium_post",
    "remove_case_item",
    "remove_scribe_follower",
    "resolve_agent_for_owner",
    "resolve_synthesis_claims",
    "revoke_agent_identity",
    "revoke_agents_for_purged_account",
    "rotate_case_webhook_secret",
    "set_reaction",
    "soft_delete_timeline_entry",
    "supersede_open_synthesis_rounds",
    "update_agent_identity",
    "update_case",
    "update_case_guardrails",
    "update_case_webhook",
    "update_case_webhook_delivery_stats",
    "update_synthesis_round",
    "update_webhook_delivery",
    "upsert_scribe_follower",
]

CASE_STATUSES: tuple[str, ...] = ("open", "in_progress", "resolved", "archived")
CASE_ITEM_KINDS: tuple[str, ...] = ("document", "entity")
BREAKER_STATES: tuple[str, ...] = ("closed", "open")
CASE_TURN_BUDGET_MAX: int = 100_000
SYNTHESIS_ROUND_STATUSES: tuple[str, ...] = ("open", "converged", "superseded")
SYNTHESIS_CLAIM_KINDS: tuple[str, ...] = ("consensus", "tension", "hypothesis", "evidence_link", "synthesis_summary")
SYNTHESIS_STANCES: tuple[str, ...] = ("propose", "support", "challenge", "resolve", "abstain")
SYNTHESIS_CLAIM_STATUSES: tuple[str, ...] = ("active", "resolved", "superseded", "retracted")
CASE_EVENT_TYPES: tuple[str, ...] = (
    "case.created",
    "case.updated",
    "case.item_added",
    "timeline.posted",
    "timeline.reacted",
    "research.recorded",
    "synthesis.submitted",
    "synthesis.handoff",
    "synthesis.converged",
    "guardrails.updated",
    "guardrails.paused",
    "guardrails.resumed",
    "guardrails.budget_exhausted",
)
CASE_EVENTS_MAX_PER_KB: int = 5000
CASE_WEBHOOKS_MAX_PER_KB: int = 20
CASE_WEBHOOK_DELIVERIES_MAX_PER_WEBHOOK: int = 200
WEBHOOK_DELIVERY_STATUSES: tuple[str, ...] = ("pending", "retrying", "delivered", "failed", "ssrf_blocked", "cancelled")
AGENT_PLUGIN_KINDS: tuple[str, ...] = ("antigravity", "claude", "codex", "custom")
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
_SQLITE_MAX_INT64: int = (1 << 63) - 1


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


_CASE_COLUMNS = (
    "id, public_id, kb_id, title, summary, status, created_by_account_id, created_at, updated_at, resolved_at, "
    "turn_budget_limit, turns_used, breaker_state, breaker_reason, breaker_updated_at, breaker_updated_by_account_id"
)


def _row_to_case(row: sqlite3.Row | tuple) -> dict[str, Any]:
    d = dict(row) if isinstance(row, sqlite3.Row) else dict(zip(tuple(c.strip() for c in _CASE_COLUMNS.split(",")), row))
    raw_limit = d.get("turn_budget_limit")
    limit = None if raw_limit is None else int(raw_limit)
    used = int(d.get("turns_used") or 0)
    remaining = None if limit is None else max(0, limit - used)
    raw_breaker_updated_at = d.get("breaker_updated_at")
    raw_breaker_updated_by = d.get("breaker_updated_by_account_id")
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
        "turn_budget_limit": limit,
        "turns_used": used,
        "turns_remaining": remaining,
        "breaker_state": str(d.get("breaker_state") or "closed"),
        "breaker_reason": str(d.get("breaker_reason") or ""),
        "breaker_updated_at": None if raw_breaker_updated_at is None else float(raw_breaker_updated_at),
        "breaker_updated_by_account_id": None if raw_breaker_updated_by is None else int(raw_breaker_updated_by),
    }


def create_case(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    title: str,
    summary: str = "",
    status: str = "open",
    created_by_account_id: int | None = None,
    turn_budget_limit: int | None = None,
    breaker_state: str = "closed",
    breaker_reason: str = "",
    breaker_updated_by_account_id: int | None = None,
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
    if turn_budget_limit is not None:
        if isinstance(turn_budget_limit, bool) or not isinstance(turn_budget_limit, int) or not 0 <= turn_budget_limit <= CASE_TURN_BUDGET_MAX:
            raise ValueError(f"turn_budget_limit must be an integer between 0 and {CASE_TURN_BUDGET_MAX}")
    if breaker_state not in BREAKER_STATES:
        raise ValueError(f"invalid breaker_state: {breaker_state!r}")
    clean_reason = str(breaker_reason or "").strip()
    if len(clean_reason) > 500:
        raise ValueError("breaker_reason must be at most 500 characters")
    ts = time.time() if now is None else float(now)
    resolved_at = ts if status == "resolved" else None
    breaker_updated_at = ts if (breaker_state != "closed" or clean_reason or breaker_updated_by_account_id is not None) else None
    holder: dict[str, int] = {}

    def _insert(number: int) -> None:
        cur = conn.execute(
            "INSERT INTO kb_cases (public_id, kb_id, title, summary, status, created_by_account_id, created_at, updated_at, resolved_at, turn_budget_limit, turns_used, breaker_state, breaker_reason, breaker_updated_at, breaker_updated_by_account_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?)",
            (
                number,
                int(kb_id),
                clean_title,
                clean_summary,
                status,
                created_by_account_id,
                ts,
                ts,
                resolved_at,
                turn_budget_limit,
                breaker_state,
                clean_reason,
                breaker_updated_at,
                breaker_updated_by_account_id,
            ),
        )
        assert cur.lastrowid is not None
        holder["id"] = int(cur.lastrowid)

    _new_public_id(conn, "kb_cases", "public_id", _insert, now_ms=now_ms)
    found = get_case(conn, holder["id"])
    assert found is not None
    return found


def get_case(conn: sqlite3.Connection, case_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        f"SELECT {_CASE_COLUMNS} FROM kb_cases WHERE id=?",
        (int(case_id),),
    ).fetchone()
    return None if row is None else _row_to_case(row)


def get_case_by_public_id(conn: sqlite3.Connection, public_id: int, *, kb_id: int | None = None) -> dict[str, Any] | None:
    sql = f"SELECT {_CASE_COLUMNS} FROM kb_cases WHERE public_id=?"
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
    sql = f"SELECT {_CASE_COLUMNS} FROM kb_cases WHERE kb_id=?"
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


def consume_case_turn(
    conn: sqlite3.Connection,
    case_id: int,
    *,
    now: float | None = None,
) -> tuple[bool, dict[str, Any] | None, bool]:
    """Atomically increment ``turns_used`` if breaker is closed and turn budget allows. Returns ``(consumed, case_row, budget_just_exhausted)``."""
    ts = time.time() if now is None else float(now)
    cur = conn.execute(
        "UPDATE kb_cases SET turns_used = turns_used + 1, updated_at = ? "
        "WHERE id = ? AND breaker_state = 'closed' AND (turn_budget_limit IS NULL OR turns_used < turn_budget_limit)",
        (ts, int(case_id)),
    )
    case_row = get_case(conn, case_id)
    if cur.rowcount != 1 or case_row is None:
        return False, case_row, False
    just_exhausted = (
        case_row["turn_budget_limit"] is not None
        and int(case_row["turns_used"]) == int(case_row["turn_budget_limit"])
    )
    return True, case_row, just_exhausted


def update_case_guardrails(
    conn: sqlite3.Connection,
    case_id: int,
    *,
    breaker_state: str | None = None,
    breaker_reason: str | None = None,
    turn_budget_limit: int | None | object = _UNSET,
    reset_turns: bool = False,
    updated_by_account_id: int | None = None,
    now: float | None = None,
) -> dict[str, Any] | None:
    """Update execution guardrails (breaker state/reason, turn budget, optional turn reset) on a Case."""
    current = get_case(conn, case_id)
    if current is None:
        return None
    next_breaker = current["breaker_state"]
    if breaker_state is not None:
        if breaker_state not in BREAKER_STATES:
            raise ValueError(f"invalid breaker_state: {breaker_state!r}")
        next_breaker = breaker_state
    next_reason = current["breaker_reason"]
    if breaker_reason is not None:
        next_reason = str(breaker_reason).strip()
        if len(next_reason) > 500:
            raise ValueError("breaker_reason must be at most 500 characters")
    elif breaker_state == "closed" and current["breaker_state"] == "open":
        next_reason = ""
    next_limit = current["turn_budget_limit"]
    if turn_budget_limit is not _UNSET:
        if turn_budget_limit is not None:
            if isinstance(turn_budget_limit, bool) or not isinstance(turn_budget_limit, int) or not 0 <= turn_budget_limit <= CASE_TURN_BUDGET_MAX:
                raise ValueError(f"turn_budget_limit must be an integer between 0 and {CASE_TURN_BUDGET_MAX}")
        next_limit = turn_budget_limit
    next_turns_used = 0 if reset_turns else int(current["turns_used"])
    ts = time.time() if now is None else float(now)
    conn.execute(
        "UPDATE kb_cases SET breaker_state=?, breaker_reason=?, turn_budget_limit=?, turns_used=?, breaker_updated_at=?, breaker_updated_by_account_id=?, updated_at=? WHERE id=?",
        (next_breaker, next_reason, next_limit, next_turns_used, ts, updated_by_account_id, ts, int(case_id)),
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
    if client_kind not in AGENT_PLUGIN_KINDS:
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
        if client_kind not in AGENT_PLUGIN_KINDS:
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


# --- Purge & KB Deletion Cleanup ----------------------------------------------------------------


def revoke_agents_for_purged_account(
    conn: sqlite3.Connection,
    account_id: int,
    *,
    auth_conn: sqlite3.Connection | None = None,
    now: float | None = None,
) -> list[int]:
    """Revoke all non-revoked agent identities of a purged account and optionally delete their actor keys."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_identities' LIMIT 1").fetchone() is None:
        return []
    rows = conn.execute(
        "SELECT id, key_slot FROM agent_identities WHERE owner_account_id=? AND status != 'revoked'",
        (int(account_id),),
    ).fetchall()
    if not rows:
        return []
    ts = time.time() if now is None else float(now)
    conn.execute(
        "UPDATE agent_identities SET status='revoked', updated_at=? WHERE owner_account_id=? AND status != 'revoked'",
        (ts, int(account_id)),
    )
    slots = [int(r["key_slot"]) for r in rows]
    if auth_conn is not None:
        for slot in slots:
            actor_keys.delete_agent_actor_keys(auth_conn, slot)
    return slots


def delete_kb_collab_rows(conn: sqlite3.Connection, kb_id: int) -> None:
    """Explicitly delete Case, Scribe, synthesis, event, cursor, and webhook rows for a deleted KB."""
    kid = int(kb_id)
    for tbl in (
        "case_webhook_deliveries",
        "case_webhooks",
        "case_event_cursors",
        "case_events",
        "case_synthesis_claims",
        "case_synthesis_rounds",
        "scribe_reactions",
        "scribe_media_assets",
        "scriptorium_posts",
        "scribe_timeline_entries",
        "kb_case_items",
        "kb_cases",
    ):
        try:
            conn.execute(f"DELETE FROM {tbl} WHERE kb_id=?", (kid,))
        except sqlite3.OperationalError:
            pass
    try:
        conn.execute("DELETE FROM scribe_followers WHERE target_kind='kb' AND target_id=?", (kid,))
    except sqlite3.OperationalError:
        pass


# --- case_synthesis_rounds & case_synthesis_claims ----------------------------------------------


_SYNTHESIS_ROUND_COLUMNS = (
    "id, public_id, kb_id, case_id, round_number, topic, status, "
    "initiated_by_account_id, initiated_by_agent_id, handoff_to_agent_id, handoff_note, summary_entry_id, "
    "created_at, updated_at, converged_at"
)


def _row_to_synthesis_round(row: sqlite3.Row | tuple) -> dict[str, Any]:
    d = dict(row) if isinstance(row, sqlite3.Row) else dict(zip(tuple(c.strip() for c in _SYNTHESIS_ROUND_COLUMNS.split(",")), row))
    return {
        "id": int(d["id"]),
        "public_id": int(d["public_id"]),
        "round_id": ids.format_public_id(int(d["public_id"])),
        "kb_id": int(d["kb_id"]),
        "case_id": int(d["case_id"]),
        "round_number": int(d["round_number"]),
        "topic": str(d["topic"] or ""),
        "status": str(d["status"]),
        "initiated_by_account_id": None if d["initiated_by_account_id"] is None else int(d["initiated_by_account_id"]),
        "initiated_by_agent_id": None if d["initiated_by_agent_id"] is None else int(d["initiated_by_agent_id"]),
        "handoff_to_agent_id": None if d["handoff_to_agent_id"] is None else int(d["handoff_to_agent_id"]),
        "handoff_note": str(d["handoff_note"] or ""),
        "summary_entry_id": None if d["summary_entry_id"] is None else int(d["summary_entry_id"]),
        "created_at": float(d["created_at"]),
        "updated_at": float(d["updated_at"]),
        "converged_at": None if d["converged_at"] is None else float(d["converged_at"]),
    }


def create_synthesis_round(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    case_id: int,
    round_number: int,
    topic: str = "",
    status: str = "open",
    initiated_by_account_id: int | None = None,
    initiated_by_agent_id: int | None = None,
    handoff_to_agent_id: int | None = None,
    handoff_note: str = "",
    summary_entry_id: int | None = None,
    now: float | None = None,
    now_ms: int | None = None,
) -> dict[str, Any]:
    if isinstance(round_number, bool) or not isinstance(round_number, int) or not 1 <= round_number <= _SQLITE_MAX_INT64:
        raise ValueError("round_number must be between 1 and 9223372036854775807")
    if status not in SYNTHESIS_ROUND_STATUSES:
        raise ValueError(f"invalid synthesis round status: {status!r}")
    clean_topic = str(topic or "").strip()
    if len(clean_topic) > 500:
        raise ValueError("topic must be at most 500 characters")
    clean_note = str(handoff_note or "").strip()
    if len(clean_note) > 1000:
        raise ValueError("handoff_note must be at most 1000 characters")
    ts = time.time() if now is None else float(now)
    converged_at = ts if status == "converged" else None
    holder: dict[str, int] = {}

    def _insert(number: int) -> None:
        cur = conn.execute(
            "INSERT INTO case_synthesis_rounds (public_id, kb_id, case_id, round_number, topic, status, initiated_by_account_id, initiated_by_agent_id, handoff_to_agent_id, handoff_note, summary_entry_id, created_at, updated_at, converged_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                number,
                int(kb_id),
                int(case_id),
                int(round_number),
                clean_topic,
                status,
                initiated_by_account_id,
                initiated_by_agent_id,
                handoff_to_agent_id,
                clean_note,
                summary_entry_id,
                ts,
                ts,
                converged_at,
            ),
        )
        assert cur.lastrowid is not None
        holder["id"] = int(cur.lastrowid)

    _new_public_id(conn, "case_synthesis_rounds", "public_id", _insert, now_ms=now_ms)
    found = get_synthesis_round(conn, holder["id"])
    assert found is not None
    return found


def get_synthesis_round(conn: sqlite3.Connection, round_id: int) -> dict[str, Any] | None:
    row = conn.execute(f"SELECT {_SYNTHESIS_ROUND_COLUMNS} FROM case_synthesis_rounds WHERE id=?", (int(round_id),)).fetchone()
    return None if row is None else _row_to_synthesis_round(row)


def get_synthesis_round_by_public_id(conn: sqlite3.Connection, public_id: int, *, case_id: int | None = None) -> dict[str, Any] | None:
    sql = f"SELECT {_SYNTHESIS_ROUND_COLUMNS} FROM case_synthesis_rounds WHERE public_id=?"
    params: list[Any] = [int(public_id)]
    if case_id is not None:
        sql += " AND case_id=?"
        params.append(int(case_id))
    row = conn.execute(sql, tuple(params)).fetchone()
    return None if row is None else _row_to_synthesis_round(row)


def get_synthesis_round_by_number(conn: sqlite3.Connection, *, case_id: int, round_number: int) -> dict[str, Any] | None:
    if isinstance(round_number, bool) or not isinstance(round_number, int) or not 1 <= round_number <= _SQLITE_MAX_INT64:
        raise ValueError("round_number must be between 1 and 9223372036854775807")
    row = conn.execute(
        f"SELECT {_SYNTHESIS_ROUND_COLUMNS} FROM case_synthesis_rounds WHERE case_id=? AND round_number=?",
        (int(case_id), int(round_number)),
    ).fetchone()
    return None if row is None else _row_to_synthesis_round(row)


def list_synthesis_rounds(conn: sqlite3.Connection, *, kb_id: int, case_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        f"SELECT {_SYNTHESIS_ROUND_COLUMNS} FROM case_synthesis_rounds WHERE kb_id=? AND case_id=? ORDER BY round_number ASC, id ASC",
        (int(kb_id), int(case_id)),
    ).fetchall()
    return [_row_to_synthesis_round(r) for r in rows]


def update_synthesis_round(
    conn: sqlite3.Connection,
    round_id: int,
    *,
    status: str | None = None,
    topic: str | None = None,
    handoff_to_agent_id: int | None | object = _UNSET,
    handoff_note: str | None = None,
    summary_entry_id: int | None | object = _UNSET,
    now: float | None = None,
) -> dict[str, Any] | None:
    current = get_synthesis_round(conn, round_id)
    if current is None:
        return None
    next_status = current["status"]
    converged_at = current["converged_at"]
    ts = time.time() if now is None else float(now)
    if status is not None:
        if status not in SYNTHESIS_ROUND_STATUSES:
            raise ValueError(f"invalid synthesis round status: {status!r}")
        next_status = status
        if status == "converged" and current["status"] != "converged":
            converged_at = ts
        elif status != "converged":
            converged_at = None
    next_topic = current["topic"]
    if topic is not None:
        next_topic = str(topic).strip()
        if len(next_topic) > 500:
            raise ValueError("topic must be at most 500 characters")
    next_handoff_agent = current["handoff_to_agent_id"] if handoff_to_agent_id is _UNSET else cast(int | None, handoff_to_agent_id)
    next_handoff_note = current["handoff_note"]
    if handoff_note is not None:
        next_handoff_note = str(handoff_note).strip()
        if len(next_handoff_note) > 1000:
            raise ValueError("handoff_note must be at most 1000 characters")
    next_summary_entry = current["summary_entry_id"] if summary_entry_id is _UNSET else cast(int | None, summary_entry_id)
    conn.execute(
        "UPDATE case_synthesis_rounds SET status=?, topic=?, handoff_to_agent_id=?, handoff_note=?, summary_entry_id=?, updated_at=?, converged_at=? WHERE id=?",
        (next_status, next_topic, next_handoff_agent, next_handoff_note, next_summary_entry, ts, converged_at, int(round_id)),
    )
    return get_synthesis_round(conn, round_id)


def supersede_open_synthesis_rounds(conn: sqlite3.Connection, *, case_id: int, now: float | None = None) -> int:
    ts = time.time() if now is None else float(now)
    cur = conn.execute(
        "UPDATE case_synthesis_rounds SET status='superseded', updated_at=? WHERE case_id=? AND status='open'",
        (ts, int(case_id)),
    )
    return int(cur.rowcount)


_SYNTHESIS_CLAIM_COLUMNS = (
    "id, public_id, kb_id, case_id, round_id, author_account_id, author_agent_id, timeline_entry_id, "
    "claim_kind, stance, statement, confidence, target_claim_id, status, evidence_refs_json, created_at, updated_at"
)


def _row_to_synthesis_claim(row: sqlite3.Row | tuple) -> dict[str, Any]:
    d = dict(row) if isinstance(row, sqlite3.Row) else dict(zip(tuple(c.strip() for c in _SYNTHESIS_CLAIM_COLUMNS.split(",")), row))
    raw_conf = d.get("confidence")
    return {
        "id": int(d["id"]),
        "public_id": int(d["public_id"]),
        "claim_id": ids.format_public_id(int(d["public_id"])),
        "kb_id": int(d["kb_id"]),
        "case_id": int(d["case_id"]),
        "round_id": int(d["round_id"]),
        "author_account_id": None if d["author_account_id"] is None else int(d["author_account_id"]),
        "author_agent_id": None if d["author_agent_id"] is None else int(d["author_agent_id"]),
        "timeline_entry_id": None if d["timeline_entry_id"] is None else int(d["timeline_entry_id"]),
        "claim_kind": str(d["claim_kind"]),
        "stance": str(d["stance"]),
        "statement": str(d["statement"]),
        "confidence": None if raw_conf is None else float(raw_conf),
        "target_claim_id": None if d["target_claim_id"] is None else int(d["target_claim_id"]),
        "status": str(d["status"]),
        "evidence_refs": _json_loads_obj(d["evidence_refs_json"], []),
        "created_at": float(d["created_at"]),
        "updated_at": float(d["updated_at"]),
    }


def create_synthesis_claim(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    case_id: int,
    round_id: int,
    author_account_id: int | None = None,
    author_agent_id: int | None = None,
    timeline_entry_id: int | None = None,
    claim_kind: str,
    stance: str = "propose",
    statement: str,
    confidence: float | None = None,
    target_claim_id: int | None = None,
    status: str = "active",
    evidence_refs: Sequence[Mapping[str, Any]] = (),
    now: float | None = None,
    now_ms: int | None = None,
) -> dict[str, Any]:
    if claim_kind not in SYNTHESIS_CLAIM_KINDS:
        raise ValueError(f"invalid claim_kind: {claim_kind!r}")
    if stance not in SYNTHESIS_STANCES:
        raise ValueError(f"invalid stance: {stance!r}")
    if status not in SYNTHESIS_CLAIM_STATUSES:
        raise ValueError(f"invalid claim status: {status!r}")
    clean_statement = str(statement or "").strip()
    if not 1 <= len(clean_statement) <= 2000:
        raise ValueError("statement must be 1..2000 characters")
    if confidence is not None:
        if isinstance(confidence, bool) or not 0.0 <= float(confidence) <= 1.0:
            raise ValueError("confidence must be between 0.0 and 1.0")
        conf_val: float | None = float(confidence)
    else:
        conf_val = None
    refs_json = json.dumps([dict(r) for r in evidence_refs], ensure_ascii=False)
    ts = time.time() if now is None else float(now)
    holder: dict[str, int] = {}

    def _insert(number: int) -> None:
        cur = conn.execute(
            "INSERT INTO case_synthesis_claims (public_id, kb_id, case_id, round_id, author_account_id, author_agent_id, timeline_entry_id, claim_kind, stance, statement, confidence, target_claim_id, status, evidence_refs_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                number,
                int(kb_id),
                int(case_id),
                int(round_id),
                author_account_id,
                author_agent_id,
                timeline_entry_id,
                claim_kind,
                stance,
                clean_statement,
                conf_val,
                target_claim_id,
                status,
                refs_json,
                ts,
                ts,
            ),
        )
        assert cur.lastrowid is not None
        holder["id"] = int(cur.lastrowid)

    _new_public_id(conn, "case_synthesis_claims", "public_id", _insert, now_ms=now_ms)
    found = get_synthesis_claim(conn, holder["id"])
    assert found is not None
    return found


def get_synthesis_claim(conn: sqlite3.Connection, claim_id: int) -> dict[str, Any] | None:
    row = conn.execute(f"SELECT {_SYNTHESIS_CLAIM_COLUMNS} FROM case_synthesis_claims WHERE id=?", (int(claim_id),)).fetchone()
    return None if row is None else _row_to_synthesis_claim(row)


def get_synthesis_claim_by_public_id(conn: sqlite3.Connection, public_id: int, *, case_id: int | None = None) -> dict[str, Any] | None:
    sql = f"SELECT {_SYNTHESIS_CLAIM_COLUMNS} FROM case_synthesis_claims WHERE public_id=?"
    params: list[Any] = [int(public_id)]
    if case_id is not None:
        sql += " AND case_id=?"
        params.append(int(case_id))
    row = conn.execute(sql, tuple(params)).fetchone()
    return None if row is None else _row_to_synthesis_claim(row)


def list_synthesis_claims(conn: sqlite3.Connection, *, kb_id: int, case_id: int, round_id: int | None = None) -> list[dict[str, Any]]:
    sql = f"SELECT {_SYNTHESIS_CLAIM_COLUMNS} FROM case_synthesis_claims WHERE kb_id=? AND case_id=?"
    params: list[Any] = [int(kb_id), int(case_id)]
    if round_id is not None:
        sql += " AND round_id=?"
        params.append(int(round_id))
    sql += " ORDER BY id ASC"
    return [_row_to_synthesis_claim(r) for r in conn.execute(sql, tuple(params)).fetchall()]


def resolve_synthesis_claims(conn: sqlite3.Connection, *, case_id: int, claim_ids: Sequence[int], status: str = "resolved", now: float | None = None) -> int:
    if status not in SYNTHESIS_CLAIM_STATUSES:
        raise ValueError(f"invalid claim status: {status!r}")
    uniq = sorted({int(cid) for cid in claim_ids})
    if not uniq:
        return 0
    ts = time.time() if now is None else float(now)
    marks = ",".join("?" for _ in uniq)
    cur = conn.execute(
        f"UPDATE case_synthesis_claims SET status=?, updated_at=? WHERE case_id=? AND id IN ({marks}) AND status='active'",
        (status, ts, int(case_id), *uniq),
    )
    return int(cur.rowcount)


# --- case_events & case_event_cursors -----------------------------------------------------------


_CASE_EVENT_COLUMNS = "id, public_id, kb_id, case_id, event_type, visibility, actor_account_id, actor_agent_id, payload_json, created_at"


def _row_to_case_event(row: sqlite3.Row | tuple) -> dict[str, Any]:
    d = dict(row) if isinstance(row, sqlite3.Row) else dict(zip(tuple(c.strip() for c in _CASE_EVENT_COLUMNS.split(",")), row))
    return {
        "id": int(d["id"]),
        "public_id": int(d["public_id"]),
        "number": ids.format_public_id(int(d["public_id"])),
        "kb_id": int(d["kb_id"]),
        "case_id": None if d["case_id"] is None else int(d["case_id"]),
        "event_type": str(d["event_type"]),
        "visibility": str(d["visibility"]),
        "actor_account_id": None if d["actor_account_id"] is None else int(d["actor_account_id"]),
        "actor_agent_id": None if d["actor_agent_id"] is None else int(d["actor_agent_id"]),
        "payload": _json_loads_obj(d["payload_json"], {}),
        "created_at": float(d["created_at"]),
    }


def record_case_event(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    case_id: int | None = None,
    event_type: str,
    visibility: str,
    actor_account_id: int | None = None,
    actor_agent_id: int | None = None,
    payload: Mapping[str, Any],
    max_per_kb: int = CASE_EVENTS_MAX_PER_KB,
    now: float | None = None,
    now_ms: int | None = None,
) -> dict[str, Any]:
    if event_type not in CASE_EVENT_TYPES:
        raise ValueError(f"invalid event_type: {event_type!r}")
    if visibility not in SCRIBE_VISIBILITIES:
        raise ValueError(f"invalid visibility: {visibility!r}")
    if max_per_kb < 1:
        raise ValueError("max_per_kb must be >= 1")
    ts = time.time() if now is None else float(now)
    payload_json = json.dumps(dict(payload), ensure_ascii=False, sort_keys=True)
    holder: dict[str, int] = {}

    def _insert(number: int) -> None:
        cur = conn.execute(
            "INSERT INTO case_events (public_id, kb_id, case_id, event_type, visibility, actor_account_id, actor_agent_id, payload_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (number, int(kb_id), case_id, event_type, visibility, actor_account_id, actor_agent_id, payload_json, ts),
        )
        assert cur.lastrowid is not None
        holder["id"] = int(cur.lastrowid)

    _new_public_id(conn, "case_events", "public_id", _insert, now_ms=now_ms)

    count = int(conn.execute("SELECT COUNT(*) FROM case_events WHERE kb_id=?", (int(kb_id),)).fetchone()[0])
    if count > max_per_kb:
        conn.execute(
            "DELETE FROM case_events "
            "WHERE kb_id = ? "
            "  AND id NOT IN (SELECT id FROM case_events WHERE kb_id = ? ORDER BY id DESC LIMIT ?) "
            "  AND id NOT IN (SELECT event_id FROM case_webhook_deliveries WHERE kb_id = ? AND status IN ('pending', 'retrying'))",
            (int(kb_id), int(kb_id), int(max_per_kb), int(kb_id)),
        )

    created = get_case_event(conn, holder["id"])
    assert created is not None
    return created


def get_case_event(conn: sqlite3.Connection, event_id: int) -> dict[str, Any] | None:
    row = conn.execute(f"SELECT {_CASE_EVENT_COLUMNS} FROM case_events WHERE id=?", (int(event_id),)).fetchone()
    return None if row is None else _row_to_case_event(row)


def get_case_event_by_public_id(conn: sqlite3.Connection, public_id: int, *, kb_id: int | None = None) -> dict[str, Any] | None:
    sql = f"SELECT {_CASE_EVENT_COLUMNS} FROM case_events WHERE public_id=?"
    params: list[Any] = [int(public_id)]
    if kb_id is not None:
        sql += " AND kb_id=?"
        params.append(int(kb_id))
    row = conn.execute(sql, tuple(params)).fetchone()
    return None if row is None else _row_to_case_event(row)


def list_case_events(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    case_id: int | None = None,
    after_id: int = 0,
    limit: int = 100,
) -> list[dict[str, Any]]:
    if limit < 1:
        raise ValueError("limit must be 1 or more")
    sql = f"SELECT {_CASE_EVENT_COLUMNS} FROM case_events WHERE kb_id=? AND id>?"
    params: list[Any] = [int(kb_id), int(after_id)]
    if case_id is not None:
        sql += " AND case_id=?"
        params.append(int(case_id))
    sql += " ORDER BY id ASC LIMIT ?"
    params.append(int(limit))
    return [_row_to_case_event(r) for r in conn.execute(sql, tuple(params)).fetchall()]


def max_case_event_id(conn: sqlite3.Connection, *, kb_id: int) -> int:
    row = conn.execute("SELECT COALESCE(MAX(id), 0) FROM case_events WHERE kb_id=?", (int(kb_id),)).fetchone()
    return int(row[0]) if row is not None else 0


def get_case_event_cursor(conn: sqlite3.Connection, *, kb_id: int, case_scope_id: int = 0, consumer_key: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT kb_id, case_scope_id, consumer_key, last_acked_event_id, updated_at FROM case_event_cursors WHERE kb_id=? AND case_scope_id=? AND consumer_key=?",
        (int(kb_id), int(case_scope_id), str(consumer_key)),
    ).fetchone()
    if row is None:
        return None
    return {
        "kb_id": int(row["kb_id"]),
        "case_scope_id": int(row["case_scope_id"]),
        "consumer_key": str(row["consumer_key"]),
        "last_acked_event_id": int(row["last_acked_event_id"]),
        "updated_at": float(row["updated_at"]),
    }


def ack_case_event_cursor(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    case_scope_id: int = 0,
    consumer_key: str,
    ack_event_id: int,
    now: float | None = None,
) -> dict[str, Any]:
    if isinstance(ack_event_id, bool) or not isinstance(ack_event_id, int) or not 0 <= ack_event_id <= _SQLITE_MAX_INT64:
        raise ValueError("ack_event_id must be a non-negative 64-bit signed integer")
    clean_key = str(consumer_key or "").strip()
    if not clean_key:
        raise ValueError("consumer_key is required")
    existing = get_case_event_cursor(conn, kb_id=kb_id, case_scope_id=case_scope_id, consumer_key=clean_key)
    prev_acked = int(existing["last_acked_event_id"]) if existing is not None else 0
    changed = ack_event_id > prev_acked
    ts = time.time() if now is None else float(now)
    conn.execute(
        "INSERT INTO case_event_cursors (kb_id, case_scope_id, consumer_key, last_acked_event_id, updated_at) "
        "VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(kb_id, case_scope_id, consumer_key) DO UPDATE SET "
        "last_acked_event_id = CASE WHEN excluded.last_acked_event_id > case_event_cursors.last_acked_event_id THEN excluded.last_acked_event_id ELSE case_event_cursors.last_acked_event_id END, "
        "updated_at = CASE WHEN excluded.last_acked_event_id > case_event_cursors.last_acked_event_id THEN excluded.updated_at ELSE case_event_cursors.updated_at END",
        (int(kb_id), int(case_scope_id), clean_key, int(ack_event_id), ts),
    )
    current = get_case_event_cursor(conn, kb_id=kb_id, case_scope_id=case_scope_id, consumer_key=clean_key)
    assert current is not None
    return {**current, "changed": changed}


# --- case_webhooks & case_webhook_deliveries ----------------------------------------------------


_WEBHOOK_PUBLIC_COLUMNS = (
    "id, public_id, kb_id, created_by_account_id, url, description, events_json, "
    "secret_fingerprint, active, consecutive_failures, last_delivery_at, last_status_code, last_error, created_at, updated_at"
)


def _row_to_webhook(row: sqlite3.Row | tuple) -> dict[str, Any]:
    d = dict(row) if isinstance(row, sqlite3.Row) else dict(zip(tuple(c.strip() for c in _WEBHOOK_PUBLIC_COLUMNS.split(",")), row))
    return {
        "id": int(d["id"]),
        "public_id": int(d["public_id"]),
        "webhook_id": ids.format_public_id(int(d["public_id"])),
        "kb_id": int(d["kb_id"]),
        "created_by_account_id": None if d["created_by_account_id"] is None else int(d["created_by_account_id"]),
        "url": str(d["url"]),
        "description": str(d["description"] or ""),
        "events": [str(e) for e in _json_loads_obj(d["events_json"], ["*"])],
        "secret_fingerprint": str(d["secret_fingerprint"]),
        "active": bool(d["active"]),
        "consecutive_failures": int(d["consecutive_failures"] or 0),
        "last_delivery_at": None if d["last_delivery_at"] is None else float(d["last_delivery_at"]),
        "last_status_code": None if d["last_status_code"] is None else int(d["last_status_code"]),
        "last_error": str(d["last_error"] or ""),
        "created_at": float(d["created_at"]),
        "updated_at": float(d["updated_at"]),
    }


def create_case_webhook(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    created_by_account_id: int | None,
    url: str,
    description: str = "",
    events: Sequence[str] = ("*",),
    secret_ciphertext: bytes,
    secret_nonce: bytes,
    secret_key_version: int = 1,
    secret_fingerprint: str,
    public_id: int | None = None,
    active: bool = True,
    now: float | None = None,
    now_ms: int | None = None,
) -> dict[str, Any]:
    clean_url = str(url or "").strip()
    if not clean_url or len(clean_url) > 2048:
        raise ValueError("url must be 1..2048 characters")
    clean_desc = str(description or "").strip()
    if len(clean_desc) > 500:
        raise ValueError("description must be at most 500 characters")
    ev_list = [str(e).strip() for e in events if str(e).strip()]
    if not ev_list:
        raise ValueError("events must be non-empty")
    ts = time.time() if now is None else float(now)
    ev_json = json.dumps(list(dict.fromkeys(ev_list)), ensure_ascii=False)
    holder: dict[str, int] = {}

    def _insert(number: int) -> None:
        cur = conn.execute(
            "INSERT INTO case_webhooks (public_id, kb_id, created_by_account_id, url, description, events_json, secret_ciphertext, secret_nonce, secret_key_version, secret_fingerprint, active, consecutive_failures, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
            (
                number,
                int(kb_id),
                created_by_account_id,
                clean_url,
                clean_desc,
                ev_json,
                bytes(secret_ciphertext),
                bytes(secret_nonce),
                int(secret_key_version),
                str(secret_fingerprint),
                1 if active else 0,
                ts,
                ts,
            ),
        )
        assert cur.lastrowid is not None
        holder["id"] = int(cur.lastrowid)

    if public_id is not None:
        _insert(int(public_id))
    else:
        _new_public_id(conn, "case_webhooks", "public_id", _insert, now_ms=now_ms)
    created = get_case_webhook(conn, holder["id"])
    assert created is not None
    return created


def get_case_webhook(conn: sqlite3.Connection, webhook_id: int) -> dict[str, Any] | None:
    row = conn.execute(f"SELECT {_WEBHOOK_PUBLIC_COLUMNS} FROM case_webhooks WHERE id=?", (int(webhook_id),)).fetchone()
    return None if row is None else _row_to_webhook(row)


def get_case_webhook_by_public_id(conn: sqlite3.Connection, public_id: int, *, kb_id: int | None = None) -> dict[str, Any] | None:
    sql = f"SELECT {_WEBHOOK_PUBLIC_COLUMNS} FROM case_webhooks WHERE public_id=?"
    params: list[Any] = [int(public_id)]
    if kb_id is not None:
        sql += " AND kb_id=?"
        params.append(int(kb_id))
    row = conn.execute(sql, tuple(params)).fetchone()
    return None if row is None else _row_to_webhook(row)


def get_case_webhook_secret_material(conn: sqlite3.Connection, webhook_id: int) -> dict[str, Any] | None:
    """Return encrypted secret material for webhook signing (never return over API/MCP)."""
    row = conn.execute(
        "SELECT id, public_id, kb_id, url, active, consecutive_failures, secret_ciphertext, secret_nonce, secret_key_version, secret_fingerprint "
        "FROM case_webhooks WHERE id=?",
        (int(webhook_id),),
    ).fetchone()
    if row is None:
        return None
    return {
        "id": int(row["id"]),
        "public_id": int(row["public_id"]),
        "kb_id": int(row["kb_id"]),
        "url": str(row["url"]),
        "active": bool(row["active"]),
        "consecutive_failures": int(row["consecutive_failures"] or 0),
        "secret_ciphertext": bytes(row["secret_ciphertext"]),
        "secret_nonce": bytes(row["secret_nonce"]),
        "secret_key_version": int(row["secret_key_version"]),
        "secret_fingerprint": str(row["secret_fingerprint"]),
    }


def list_case_webhooks(conn: sqlite3.Connection, *, kb_id: int, active_only: bool = False) -> list[dict[str, Any]]:
    sql = f"SELECT {_WEBHOOK_PUBLIC_COLUMNS} FROM case_webhooks WHERE kb_id=?"
    params: list[Any] = [int(kb_id)]
    if active_only:
        sql += " AND active=1"
    sql += " ORDER BY id DESC"
    return [_row_to_webhook(r) for r in conn.execute(sql, tuple(params)).fetchall()]


def count_case_webhooks(conn: sqlite3.Connection, *, kb_id: int) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM case_webhooks WHERE kb_id=?", (int(kb_id),)).fetchone()[0])


def update_case_webhook(
    conn: sqlite3.Connection,
    webhook_id: int,
    *,
    url: str | None = None,
    description: str | None = None,
    events: Sequence[str] | None = None,
    active: bool | None = None,
    now: float | None = None,
) -> dict[str, Any] | None:
    current = get_case_webhook(conn, webhook_id)
    if current is None:
        return None
    next_url = current["url"]
    if url is not None:
        next_url = str(url).strip()
        if not next_url or len(next_url) > 2048:
            raise ValueError("url must be 1..2048 characters")
    next_desc = current["description"]
    if description is not None:
        next_desc = str(description).strip()
        if len(next_desc) > 500:
            raise ValueError("description must be at most 500 characters")
    next_events = current["events"]
    if events is not None:
        ev_list = [str(e).strip() for e in events if str(e).strip()]
        if not ev_list:
            raise ValueError("events must be non-empty")
        next_events = list(dict.fromkeys(ev_list))
    next_active = current["active"] if active is None else bool(active)
    ts = time.time() if now is None else float(now)
    conn.execute(
        "UPDATE case_webhooks SET url=?, description=?, events_json=?, active=?, updated_at=? WHERE id=?",
        (next_url, next_desc, json.dumps(next_events, ensure_ascii=False), 1 if next_active else 0, ts, int(webhook_id)),
    )
    return get_case_webhook(conn, webhook_id)


def rotate_case_webhook_secret(
    conn: sqlite3.Connection,
    webhook_id: int,
    *,
    secret_ciphertext: bytes,
    secret_nonce: bytes,
    secret_key_version: int = 1,
    secret_fingerprint: str,
    now: float | None = None,
) -> dict[str, Any] | None:
    ts = time.time() if now is None else float(now)
    cur = conn.execute(
        "UPDATE case_webhooks SET secret_ciphertext=?, secret_nonce=?, secret_key_version=?, secret_fingerprint=?, updated_at=? WHERE id=?",
        (bytes(secret_ciphertext), bytes(secret_nonce), int(secret_key_version), str(secret_fingerprint), ts, int(webhook_id)),
    )
    if cur.rowcount == 0:
        return None
    return get_case_webhook(conn, webhook_id)


def update_case_webhook_delivery_stats(
    conn: sqlite3.Connection,
    webhook_id: int,
    *,
    consecutive_failures: int,
    last_delivery_at: float | None = None,
    last_status_code: int | None = None,
    last_error: str = "",
    now: float | None = None,
) -> None:
    ts = time.time() if now is None else float(now)
    conn.execute(
        "UPDATE case_webhooks SET consecutive_failures=?, last_delivery_at=?, last_status_code=?, last_error=?, updated_at=? WHERE id=?",
        (int(consecutive_failures), last_delivery_at, last_status_code, str(last_error or "")[:500], ts, int(webhook_id)),
    )


def delete_case_webhook(conn: sqlite3.Connection, webhook_id: int, *, kb_id: int | None = None) -> bool:
    sql = "DELETE FROM case_webhooks WHERE id=?"
    params: list[Any] = [int(webhook_id)]
    if kb_id is not None:
        sql += " AND kb_id=?"
        params.append(int(kb_id))
    return conn.execute(sql, tuple(params)).rowcount > 0


_WEBHOOK_DELIVERY_COLUMNS = (
    "id, delivery_id, webhook_id, kb_id, event_id, event_type, payload_json, "
    "status, attempt_count, max_attempts, next_attempt_at, http_status, error_code, created_at, updated_at, delivered_at"
)


def _row_to_webhook_delivery(row: sqlite3.Row | tuple) -> dict[str, Any]:
    d = dict(row) if isinstance(row, sqlite3.Row) else dict(zip(tuple(c.strip() for c in _WEBHOOK_DELIVERY_COLUMNS.split(",")), row))
    return {
        "id": int(d["id"]),
        "delivery_id": str(d["delivery_id"]),
        "webhook_id": int(d["webhook_id"]),
        "kb_id": int(d["kb_id"]),
        "event_id": int(d["event_id"]),
        "event_type": str(d["event_type"]),
        "payload_json": str(d["payload_json"]),
        "status": str(d["status"]),
        "attempt_count": int(d["attempt_count"] or 0),
        "max_attempts": int(d["max_attempts"] or 5),
        "next_attempt_at": float(d["next_attempt_at"]),
        "http_status": None if d["http_status"] is None else int(d["http_status"]),
        "error_code": str(d["error_code"] or ""),
        "created_at": float(d["created_at"]),
        "updated_at": float(d["updated_at"]),
        "delivered_at": None if d["delivered_at"] is None else float(d["delivered_at"]),
    }


def enqueue_case_webhook_delivery(
    conn: sqlite3.Connection,
    *,
    delivery_id: str | None = None,
    webhook_id: int,
    kb_id: int,
    event_id: int,
    event_type: str,
    payload: Mapping[str, Any] | str,
    max_attempts: int = 5,
    next_attempt_at: float | None = None,
    max_per_webhook: int = CASE_WEBHOOK_DELIVERIES_MAX_PER_WEBHOOK,
    now: float | None = None,
) -> dict[str, Any] | None:
    if max_per_webhook < 1:
        raise ValueError("max_per_webhook must be >= 1")
    ts = time.time() if now is None else float(now)
    next_at = ts if next_attempt_at is None else float(next_attempt_at)
    did = delivery_id or f"whd_{secrets.token_hex(12)}"
    payload_str = payload if isinstance(payload, str) else json.dumps(dict(payload), ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    cur = conn.execute(
        "INSERT INTO case_webhook_deliveries (delivery_id, webhook_id, kb_id, event_id, event_type, payload_json, status, attempt_count, max_attempts, next_attempt_at, error_code, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?, '', ?, ?) "
        "ON CONFLICT(webhook_id, event_id) DO NOTHING",
        (did, int(webhook_id), int(kb_id), int(event_id), str(event_type), payload_str, int(max_attempts), next_at, ts, ts),
    )
    if cur.rowcount == 0:
        return None
    count = int(conn.execute("SELECT COUNT(*) FROM case_webhook_deliveries WHERE webhook_id=?", (int(webhook_id),)).fetchone()[0])
    if count > max_per_webhook:
        conn.execute(
            "DELETE FROM case_webhook_deliveries "
            "WHERE webhook_id = ? "
            "  AND status NOT IN ('pending', 'retrying') "
            "  AND id NOT IN (SELECT id FROM case_webhook_deliveries WHERE webhook_id = ? ORDER BY id DESC LIMIT ?)",
            (int(webhook_id), int(webhook_id), int(max_per_webhook)),
        )
    return get_webhook_delivery(conn, did)


def enqueue_matching_webhook_deliveries(
    conn: sqlite3.Connection,
    *,
    event: Mapping[str, Any],
    kb_number: str,
    case_number: str | None = None,
    now: float | None = None,
) -> list[dict[str, Any]]:
    """Enqueue deliveries for every active KB webhook subscribed to ``event['event_type']``."""
    kb_id = int(event["kb_id"])
    event_id = int(event["id"])
    event_type = str(event["event_type"])
    ts = time.time() if now is None else float(now)
    webhooks = list_case_webhooks(conn, kb_id=kb_id, active_only=True)
    created: list[dict[str, Any]] = []
    for wh in webhooks:
        subscribed = wh["events"]
        if "*" not in subscribed and event_type not in subscribed:
            continue
        delivery_id = f"whd_{secrets.token_hex(12)}"
        body = {
            "delivery_id": delivery_id,
            "event_id": event_id,
            "event_number": str(event["number"]),
            "event_type": event_type,
            "kb_number": str(kb_number),
            "case_number": None if case_number is None else str(case_number),
            "created_at": float(event["created_at"]),
            "data": dict(event["payload"]),
        }
        payload_json = json.dumps(body, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        row = enqueue_case_webhook_delivery(
            conn,
            delivery_id=delivery_id,
            webhook_id=int(wh["id"]),
            kb_id=kb_id,
            event_id=event_id,
            event_type=event_type,
            payload=payload_json,
            next_attempt_at=ts,
            now=ts,
        )
        if row is not None:
            created.append(row)
    return created


def get_webhook_delivery(conn: sqlite3.Connection, delivery_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        f"SELECT {_WEBHOOK_DELIVERY_COLUMNS} FROM case_webhook_deliveries WHERE delivery_id=?",
        (str(delivery_id),),
    ).fetchone()
    return None if row is None else _row_to_webhook_delivery(row)


def list_due_webhook_deliveries(conn: sqlite3.Connection, *, now: float | None = None, limit: int = 50) -> list[dict[str, Any]]:
    if limit < 1:
        raise ValueError("limit must be 1 or more")
    ts = time.time() if now is None else float(now)
    rows = conn.execute(
        f"SELECT {_WEBHOOK_DELIVERY_COLUMNS} FROM case_webhook_deliveries "
        "WHERE status IN ('pending', 'retrying') AND next_attempt_at <= ? "
        "ORDER BY next_attempt_at ASC, id ASC LIMIT ?",
        (ts, int(limit)),
    ).fetchall()
    return [_row_to_webhook_delivery(r) for r in rows]


def list_webhook_deliveries(conn: sqlite3.Connection, *, webhook_id: int, kb_id: int | None = None, limit: int = 50) -> list[dict[str, Any]]:
    if limit < 1:
        raise ValueError("limit must be 1 or more")
    sql = f"SELECT {_WEBHOOK_DELIVERY_COLUMNS} FROM case_webhook_deliveries WHERE webhook_id=?"
    params: list[Any] = [int(webhook_id)]
    if kb_id is not None:
        sql += " AND kb_id=?"
        params.append(int(kb_id))
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(int(limit))
    return [_row_to_webhook_delivery(r) for r in conn.execute(sql, tuple(params)).fetchall()]


def update_webhook_delivery(
    conn: sqlite3.Connection,
    delivery_id: str,
    *,
    status: str,
    attempt_count: int | None = None,
    next_attempt_at: float | None = None,
    http_status: int | None | object = _UNSET,
    error_code: str | None = None,
    delivered_at: float | None = None,
    now: float | None = None,
) -> dict[str, Any] | None:
    if status not in WEBHOOK_DELIVERY_STATUSES:
        raise ValueError(f"invalid webhook delivery status: {status!r}")
    current = get_webhook_delivery(conn, delivery_id)
    if current is None:
        return None
    ts = time.time() if now is None else float(now)
    next_attempts = current["attempt_count"] if attempt_count is None else int(attempt_count)
    next_retry = current["next_attempt_at"] if next_attempt_at is None else float(next_attempt_at)
    next_http = current["http_status"] if http_status is _UNSET else cast(int | None, http_status)
    next_err = current["error_code"] if error_code is None else str(error_code)[:200]
    next_delivered = delivered_at if delivered_at is not None else (ts if status == "delivered" and current["delivered_at"] is None else current["delivered_at"])
    conn.execute(
        "UPDATE case_webhook_deliveries SET status=?, attempt_count=?, next_attempt_at=?, http_status=?, error_code=?, updated_at=?, delivered_at=? WHERE delivery_id=?",
        (status, next_attempts, next_retry, next_http, next_err, ts, next_delivered, str(delivery_id)),
    )
    return get_webhook_delivery(conn, delivery_id)


def cancel_pending_deliveries_for_webhook(conn: sqlite3.Connection, webhook_id: int, *, now: float | None = None) -> int:
    ts = time.time() if now is None else float(now)
    cur = conn.execute(
        "UPDATE case_webhook_deliveries SET status='cancelled', updated_at=? WHERE webhook_id=? AND status IN ('pending', 'retrying')",
        (ts, int(webhook_id)),
    )
    return int(cur.rowcount)
