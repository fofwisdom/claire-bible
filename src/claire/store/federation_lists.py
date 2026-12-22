"""Store functions for curated federation lists and saved social views in ``client.db`` (v27).

All tables belong to ``client.db`` (account-scoped communication data, RD27):
- ``federation_lists``: curated actor lists with Mastodon-compatible ``replies_policy`` and ``exclusive`` flags.
- ``federation_list_members``: canonical actor IRIs belonging to each list.
- ``federation_saved_views``: social timeline presets pinned to User Home (``filter``, ``tag``, or ``actor``).

No function in this module commits. The caller owns the transaction.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from ..federation import notes as note_text

__all__ = [
    "LIST_MAX_MEMBERS",
    "LIST_MAX_PER_ACCOUNT",
    "LIST_REPLIES_POLICIES",
    "LIST_TITLE_MAX_CHARS",
    "SAVED_VIEW_KINDS",
    "SAVED_VIEW_MAX_PER_ACCOUNT",
    "SAVED_VIEW_TITLE_MAX_CHARS",
    "FederationList",
    "ListMember",
    "SavedView",
    "add_list_members",
    "count_list_members",
    "count_list_unread",
    "create_list",
    "create_saved_view",
    "delete_list",
    "delete_saved_view",
    "ensure_schema",
    "exclusive_actor_iris",
    "get_list",
    "get_saved_view",
    "list_lists",
    "list_member_iris",
    "list_members",
    "list_saved_views",
    "lists_for_member",
    "remove_list_members",
    "update_list",
    "update_saved_view",
    "validate_list_title",
    "validate_replies_policy",
    "validate_saved_view_config",
    "validate_saved_view_title",
]

RepliesPolicy = Literal["followed", "list", "none"]
SavedViewKind = Literal["filter", "tag", "actor"]

LIST_REPLIES_POLICIES: tuple[str, ...] = ("followed", "list", "none")
LIST_TITLE_MAX_CHARS = 100
LIST_MAX_PER_ACCOUNT = 50
LIST_MAX_MEMBERS = 500

SAVED_VIEW_KINDS: tuple[str, ...] = ("filter", "tag", "actor")
SAVED_VIEW_TITLE_MAX_CHARS = 100
SAVED_VIEW_MAX_PER_ACCOUNT = 30

_TIMELINE_KINDS = frozenset({"all", "note", "article", "poll", "media", "reply", "boost", "quote"})
_SOCIAL_VISIBILITIES = frozenset({"public", "unlisted", "followers", "direct"})
_FILTER_CONFIG_KEYS = frozenset({"kind", "visibility", "unread", "starred", "mention", "favourited", "boosted", "author", "list_id", "tag"})
_IRI_MAX_CHARS = 2048

_LIST_COLUMNS = "id, account_id, title, replies_policy, exclusive, created_at, updated_at"
_MEMBER_COLUMNS = "list_id, account_id, actor_iri, added_at"
_VIEW_COLUMNS = "id, account_id, title, view_kind, config_json, position, created_at, updated_at"


@dataclass(frozen=True, slots=True)
class FederationList:
    id: int
    account_id: int
    title: str
    replies_policy: RepliesPolicy
    exclusive: bool
    created_at: float
    updated_at: float


@dataclass(frozen=True, slots=True)
class ListMember:
    list_id: int
    account_id: int
    actor_iri: str
    added_at: float


@dataclass(frozen=True, slots=True)
class SavedView:
    id: int
    account_id: int
    title: str
    view_kind: SavedViewKind
    config: dict[str, Any]
    position: int
    created_at: float
    updated_at: float


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Create the tables and indexes for lists and saved views if they do not exist."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS federation_lists (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            replies_policy TEXT NOT NULL DEFAULT 'list' CHECK (replies_policy IN ('followed', 'list', 'none')),
            exclusive INTEGER NOT NULL DEFAULT 0 CHECK (exclusive IN (0, 1)),
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_lists_account ON federation_lists(account_id, id)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS federation_list_members (
            list_id INTEGER NOT NULL REFERENCES federation_lists(id) ON DELETE CASCADE,
            account_id INTEGER NOT NULL,
            actor_iri TEXT NOT NULL,
            added_at REAL NOT NULL,
            PRIMARY KEY (list_id, actor_iri)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_list_members_account ON federation_list_members(account_id, actor_iri)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS federation_saved_views (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            view_kind TEXT NOT NULL CHECK (view_kind IN ('filter', 'tag', 'actor')),
            config_json TEXT NOT NULL DEFAULT '{}',
            position INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_federation_saved_views_account ON federation_saved_views(account_id, position, id)")


def _clean_title(raw: Any, *, max_chars: int, error_code: str) -> str:
    if not isinstance(raw, str):
        raise ValueError(error_code)
    cleaned = " ".join(ch for ch in raw.strip().splitlines() if ch.strip()).strip()
    if not cleaned or len(cleaned) > max_chars or any(ord(c) < 32 or 0x7F <= ord(c) <= 0x9F for c in cleaned):
        raise ValueError(error_code)
    return cleaned


def validate_list_title(raw: Any) -> str:
    """Validate and normalize a list title."""
    return _clean_title(raw, max_chars=LIST_TITLE_MAX_CHARS, error_code="invalid_title")


def validate_replies_policy(raw: Any) -> RepliesPolicy:
    """Validate a list replies policy."""
    if not isinstance(raw, str) or raw not in LIST_REPLIES_POLICIES:
        raise ValueError("invalid_replies_policy")
    return raw  # type: ignore[return-value]


def validate_saved_view_title(raw: Any) -> str:
    """Validate and normalize a saved view title."""
    return _clean_title(raw, max_chars=SAVED_VIEW_TITLE_MAX_CHARS, error_code="invalid_title")


def _valid_http_iri(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > _IRI_MAX_CHARS or not text.startswith(("https://", "http://")):
        return None
    if any(ord(c) <= 32 or 0x7F <= ord(c) <= 0x9F for c in text):
        return None
    return text


def _valid_hashtag(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    raw = value.strip().lstrip("#\uff03")
    if not raw or len(raw) > note_text.NOTE_HASHTAG_MAX_CHARS or any(ord(c) <= 32 for c in raw):
        return None
    norm = note_text.normalize_hashtag(raw)
    if not norm or not any(ch.isalpha() for ch in norm):
        return None
    return norm


def validate_saved_view_config(view_kind: str, config: Any) -> dict[str, Any]:
    """Validate and normalize the configuration object for one social saved view."""
    if view_kind not in SAVED_VIEW_KINDS:
        raise ValueError("invalid_view_kind")
    if not isinstance(config, dict):
        raise ValueError("invalid_config")
    if view_kind == "tag":
        if set(config) != {"tag"}:
            raise ValueError("invalid_config")
        tag = _valid_hashtag(config.get("tag"))
        if tag is None:
            raise ValueError("invalid_tag")
        return {"tag": tag}
    if view_kind == "actor":
        if not config or set(config) - {"actor_iri", "label", "handle"}:
            raise ValueError("invalid_config")
        iri = _valid_http_iri(config.get("actor_iri"))
        if iri is None:
            raise ValueError("invalid_actor")
        out: dict[str, Any] = {"actor_iri": iri}
        for key in ("label", "handle"):
            if key in config and config[key] is not None:
                val = str(config[key]).strip()
                if len(val) > 200 or any(ord(c) < 32 for c in val):
                    raise ValueError("invalid_config")
                if val:
                    out[key] = val
        return out
    # view_kind == "filter"
    if not config or set(config) - _FILTER_CONFIG_KEYS:
        raise ValueError("invalid_config")
    cleaned: dict[str, Any] = {}
    if "kind" in config and config["kind"] is not None:
        kind = str(config["kind"])
        if kind not in _TIMELINE_KINDS:
            raise ValueError("invalid_config")
        cleaned["kind"] = kind
    if "visibility" in config and config["visibility"] is not None:
        vis = str(config["visibility"])
        if vis not in _SOCIAL_VISIBILITIES:
            raise ValueError("invalid_config")
        cleaned["visibility"] = vis
    for flag in ("unread", "starred", "mention", "favourited", "boosted"):
        if flag in config and config[flag] is not None:
            val = config[flag]
            if not isinstance(val, bool):
                raise ValueError("invalid_config")
            if val:
                cleaned[flag] = True
    if "author" in config and config["author"] is not None:
        iri = _valid_http_iri(config["author"])
        if iri is None:
            raise ValueError("invalid_config")
        cleaned["author"] = iri
    if "list_id" in config and config["list_id"] is not None:
        raw_lid = str(config["list_id"])
        if not (raw_lid.isascii() and raw_lid.isdigit() and raw_lid[0] != "0" and len(raw_lid) <= 18):
            raise ValueError("invalid_config")
        cleaned["list_id"] = raw_lid
    if "tag" in config and config["tag"] is not None:
        tag = _valid_hashtag(config["tag"])
        if tag is None:
            raise ValueError("invalid_tag")
        cleaned["tag"] = tag
    if not cleaned:
        raise ValueError("invalid_config")
    return cleaned


def _list_row(row: sqlite3.Row | tuple[Any, ...]) -> FederationList:
    v = tuple(row)
    return FederationList(
        id=int(v[0]),
        account_id=int(v[1]),
        title=str(v[2]),
        replies_policy=str(v[3]),  # type: ignore[arg-type]
        exclusive=bool(v[4]),
        created_at=float(v[5]),
        updated_at=float(v[6]),
    )


def _member_row(row: sqlite3.Row | tuple[Any, ...]) -> ListMember:
    v = tuple(row)
    return ListMember(list_id=int(v[0]), account_id=int(v[1]), actor_iri=str(v[2]), added_at=float(v[3]))


def _view_row(row: sqlite3.Row | tuple[Any, ...]) -> SavedView:
    v = tuple(row)
    try:
        parsed = json.loads(str(v[4]))
    except ValueError:
        parsed = {}
    return SavedView(
        id=int(v[0]),
        account_id=int(v[1]),
        title=str(v[2]),
        view_kind=str(v[3]),  # type: ignore[arg-type]
        config=parsed if isinstance(parsed, dict) else {},
        position=int(v[5]),
        created_at=float(v[6]),
        updated_at=float(v[7]),
    )


# --- Lists CRUD --------------------------------------------------------------


def create_list(
    conn: sqlite3.Connection,
    *,
    account_id: int,
    title: str,
    replies_policy: str = "list",
    exclusive: bool = False,
    now: float,
) -> FederationList:
    """Create a curated actor list for the account."""
    clean_title = validate_list_title(title)
    clean_policy = validate_replies_policy(replies_policy)
    if not isinstance(exclusive, bool):
        raise ValueError("invalid_exclusive")
    existing_count = int(conn.execute("SELECT COUNT(*) FROM federation_lists WHERE account_id=?", (account_id,)).fetchone()[0])
    if existing_count >= LIST_MAX_PER_ACCOUNT:
        raise ValueError("max_lists_reached")
    cur = conn.execute(
        "INSERT INTO federation_lists (account_id, title, replies_policy, exclusive, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
        (account_id, clean_title, clean_policy, 1 if exclusive else 0, now, now),
    )
    created = get_list(conn, account_id, int(cur.lastrowid or 0))
    assert created is not None
    return created


def get_list(conn: sqlite3.Connection, account_id: int, list_id: int) -> FederationList | None:
    """Return one list owned by ``account_id``, or ``None``."""
    row = conn.execute(f"SELECT {_LIST_COLUMNS} FROM federation_lists WHERE id=? AND account_id=?", (list_id, account_id)).fetchone()
    return None if row is None else _list_row(row)


def list_lists(conn: sqlite3.Connection, account_id: int, *, member_actor_iri: str | None = None) -> list[FederationList]:
    """Return all lists of ``account_id`` ordered by ID, optionally filtered to those containing ``member_actor_iri``."""
    if member_actor_iri is not None:
        rows = conn.execute(
            f"SELECT l.id, l.account_id, l.title, l.replies_policy, l.exclusive, l.created_at, l.updated_at "
            f"FROM federation_lists l JOIN federation_list_members m ON m.list_id = l.id "
            f"WHERE l.account_id=? AND m.account_id=? AND m.actor_iri=? ORDER BY l.id ASC",
            (account_id, account_id, member_actor_iri),
        ).fetchall()
    else:
        rows = conn.execute(f"SELECT {_LIST_COLUMNS} FROM federation_lists WHERE account_id=? ORDER BY id ASC", (account_id,)).fetchall()
    return [_list_row(r) for r in rows]


def lists_for_member(conn: sqlite3.Connection, account_id: int, actor_iri: str) -> list[FederationList]:
    """Return all lists of ``account_id`` that include ``actor_iri``."""
    return list_lists(conn, account_id, member_actor_iri=actor_iri)


def update_list(
    conn: sqlite3.Connection,
    account_id: int,
    list_id: int,
    *,
    title: str | None = None,
    replies_policy: str | None = None,
    exclusive: bool | None = None,
    now: float,
) -> FederationList | None:
    """Update fields of a list owned by ``account_id``. Return ``None`` when not found."""
    existing = get_list(conn, account_id, list_id)
    if existing is None:
        return None
    next_title = existing.title if title is None else validate_list_title(title)
    next_policy = existing.replies_policy if replies_policy is None else validate_replies_policy(replies_policy)
    if exclusive is not None and not isinstance(exclusive, bool):
        raise ValueError("invalid_exclusive")
    next_exclusive = existing.exclusive if exclusive is None else exclusive
    conn.execute(
        "UPDATE federation_lists SET title=?, replies_policy=?, exclusive=?, updated_at=? WHERE id=? AND account_id=?",
        (next_title, next_policy, 1 if next_exclusive else 0, now, list_id, account_id),
    )
    return get_list(conn, account_id, list_id)


def delete_list(conn: sqlite3.Connection, account_id: int, list_id: int) -> bool:
    """Delete one list and its memberships. Return ``True`` when deleted."""
    conn.execute("DELETE FROM federation_list_members WHERE list_id=? AND account_id=?", (list_id, account_id))
    return conn.execute("DELETE FROM federation_lists WHERE id=? AND account_id=?", (list_id, account_id)).rowcount == 1


def count_list_members(conn: sqlite3.Connection, account_id: int, list_ids: Sequence[int]) -> dict[int, int]:
    """Return member count for each list ID."""
    counts = {int(lid): 0 for lid in list_ids}
    if not counts:
        return counts
    marks = ",".join("?" for _ in counts)
    for lid, cnt in conn.execute(
        f"SELECT list_id, COUNT(*) FROM federation_list_members WHERE account_id=? AND list_id IN ({marks}) GROUP BY list_id",
        (account_id, *counts),
    ).fetchall():
        counts[int(lid)] = int(cnt)
    return counts


def count_list_unread(conn: sqlite3.Connection, account_id: int, lists: Sequence[FederationList], *, own_actor_iri: str | None = None) -> dict[int, int]:
    """Return unread timeline item count for each list, respecting ``replies_policy``."""
    out = {entry.id: 0 for entry in lists}
    for entry in lists:
        params: list[Any] = [account_id, entry.id, account_id]
        reply_clause = ""
        if entry.replies_policy == "none":
            reply_clause = " AND t.in_reply_to_iri IS NULL"
        elif entry.replies_policy == "list":
            if own_actor_iri:
                reply_clause = (
                    " AND (t.in_reply_to_iri IS NULL OR EXISTS ("
                    "SELECT 1 FROM federation_timeline_items p WHERE p.account_id=? AND p.object_iri=t.in_reply_to_iri "
                    "AND (p.author_iri=t.author_iri OR p.author_iri=? OR p.author_iri IN (SELECT actor_iri FROM federation_list_members WHERE list_id=? AND account_id=?))"
                    "))"
                )
                params.extend([account_id, own_actor_iri, entry.id, account_id])
            else:
                reply_clause = (
                    " AND (t.in_reply_to_iri IS NULL OR EXISTS ("
                    "SELECT 1 FROM federation_timeline_items p WHERE p.account_id=? AND p.object_iri=t.in_reply_to_iri "
                    "AND (p.author_iri=t.author_iri OR p.author_iri IN (SELECT actor_iri FROM federation_list_members WHERE list_id=? AND account_id=?))"
                    "))"
                )
                params.extend([account_id, entry.id, account_id])
        row = conn.execute(
            f"SELECT COUNT(*) FROM federation_timeline_items t "
            f"WHERE t.account_id=? AND t.in_timeline=1 AND t.unread=1 AND t.visibility!='kb' "
            f"AND COALESCE(t.announced_by_iri, t.author_iri) IN (SELECT actor_iri FROM federation_list_members WHERE list_id=? AND account_id=?)"
            f"{reply_clause}",
            params,
        ).fetchone()
        out[entry.id] = int(row[0]) if row else 0
    return out


# --- List members ------------------------------------------------------------


def list_members(conn: sqlite3.Connection, account_id: int, list_id: int, *, limit: int | None = None, offset: int = 0) -> list[ListMember]:
    """Return members of a list ordered by newest addition first."""
    sql = f"SELECT {_MEMBER_COLUMNS} FROM federation_list_members WHERE list_id=? AND account_id=? ORDER BY added_at DESC, actor_iri ASC"
    params: list[Any] = [list_id, account_id]
    if limit is not None:
        sql += " LIMIT ? OFFSET ?"
        params.extend([limit, max(0, offset)])
    return [_member_row(r) for r in conn.execute(sql, params).fetchall()]


def list_member_iris(conn: sqlite3.Connection, account_id: int, list_id: int) -> list[str]:
    """Return all actor IRIs belonging to ``list_id``."""
    return [str(r[0]) for r in conn.execute("SELECT actor_iri FROM federation_list_members WHERE list_id=? AND account_id=? ORDER BY added_at DESC, actor_iri ASC", (list_id, account_id)).fetchall()]


def add_list_members(conn: sqlite3.Connection, account_id: int, list_id: int, actor_iris: Sequence[str], *, now: float) -> list[str]:
    """Add canonical actor IRIs to a list owned by ``account_id``. Return newly added IRIs."""
    unique: list[str] = []
    seen: set[str] = set()
    for raw in actor_iris:
        iri = _valid_http_iri(raw)
        if iri is None:
            raise ValueError("invalid_actor")
        if iri not in seen:
            seen.add(iri)
            unique.append(iri)
    if not unique:
        return []
    current = set(list_member_iris(conn, account_id, list_id))
    to_add = [iri for iri in unique if iri not in current]
    if len(current) + len(to_add) > LIST_MAX_MEMBERS:
        raise ValueError("max_list_members_reached")
    for iri in to_add:
        conn.execute(
            "INSERT OR IGNORE INTO federation_list_members (list_id, account_id, actor_iri, added_at) VALUES (?, ?, ?, ?)",
            (list_id, account_id, iri, now),
        )
    if to_add:
        conn.execute("UPDATE federation_lists SET updated_at=? WHERE id=? AND account_id=?", (now, list_id, account_id))
    return to_add


def remove_list_members(conn: sqlite3.Connection, account_id: int, list_id: int, actor_iris: Sequence[str], *, now: float | None = None) -> list[str]:
    """Remove canonical actor IRIs from a list owned by ``account_id``. Return removed IRIs."""
    removed: list[str] = []
    for raw in actor_iris:
        iri = _valid_http_iri(raw)
        if iri is None:
            raise ValueError("invalid_actor")
        if conn.execute("DELETE FROM federation_list_members WHERE list_id=? AND account_id=? AND actor_iri=?", (list_id, account_id, iri)).rowcount == 1:
            removed.append(iri)
    if removed and now is not None:
        conn.execute("UPDATE federation_lists SET updated_at=? WHERE id=? AND account_id=?", (now, list_id, account_id))
    return removed


def exclusive_actor_iris(conn: sqlite3.Connection, account_id: int) -> list[str]:
    """Return distinct actor IRIs that belong to at least one ``exclusive`` list of ``account_id``."""
    rows = conn.execute(
        "SELECT DISTINCT m.actor_iri FROM federation_list_members m JOIN federation_lists l ON l.id = m.list_id WHERE l.account_id=? AND l.exclusive=1 ORDER BY m.actor_iri",
        (account_id,),
    ).fetchall()
    return [str(r[0]) for r in rows]


# --- Saved social views CRUD -------------------------------------------------


def list_saved_views(conn: sqlite3.Connection, account_id: int) -> list[SavedView]:
    """Return all saved social views of ``account_id`` ordered by position and ID."""
    rows = conn.execute(f"SELECT {_VIEW_COLUMNS} FROM federation_saved_views WHERE account_id=? ORDER BY position ASC, id ASC", (account_id,)).fetchall()
    return [_view_row(r) for r in rows]


def get_saved_view(conn: sqlite3.Connection, account_id: int, view_id: int) -> SavedView | None:
    """Return one saved view owned by ``account_id``, or ``None``."""
    row = conn.execute(f"SELECT {_VIEW_COLUMNS} FROM federation_saved_views WHERE id=? AND account_id=?", (view_id, account_id)).fetchone()
    return None if row is None else _view_row(row)


def create_saved_view(
    conn: sqlite3.Connection,
    *,
    account_id: int,
    title: str,
    view_kind: str,
    config: dict[str, Any],
    position: int | None = None,
    now: float,
) -> SavedView:
    """Create a saved social view for ``account_id``."""
    clean_title = validate_saved_view_title(title)
    clean_config = validate_saved_view_config(view_kind, config)
    count_row = conn.execute("SELECT COUNT(*), COALESCE(MAX(position), -1) FROM federation_saved_views WHERE account_id=?", (account_id,)).fetchone()
    if int(count_row[0]) >= SAVED_VIEW_MAX_PER_ACCOUNT:
        raise ValueError("max_saved_views_reached")
    if position is None:
        pos = int(count_row[1]) + 1
    else:
        if isinstance(position, bool) or not isinstance(position, int) or position < 0 or position > 10000:
            raise ValueError("invalid_position")
        pos = position
    cur = conn.execute(
        "INSERT INTO federation_saved_views (account_id, title, view_kind, config_json, position, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (account_id, clean_title, view_kind, json.dumps(clean_config, ensure_ascii=False, sort_keys=True), pos, now, now),
    )
    created = get_saved_view(conn, account_id, int(cur.lastrowid or 0))
    assert created is not None
    return created


def update_saved_view(
    conn: sqlite3.Connection,
    account_id: int,
    view_id: int,
    *,
    title: str | None = None,
    config: dict[str, Any] | None = None,
    position: int | None = None,
    now: float,
) -> SavedView | None:
    """Update a saved social view owned by ``account_id``. Return ``None`` when not found."""
    existing = get_saved_view(conn, account_id, view_id)
    if existing is None:
        return None
    next_title = existing.title if title is None else validate_saved_view_title(title)
    next_config = existing.config if config is None else validate_saved_view_config(existing.view_kind, config)
    if position is None:
        next_pos = existing.position
    else:
        if isinstance(position, bool) or not isinstance(position, int) or position < 0 or position > 10000:
            raise ValueError("invalid_position")
        next_pos = position
    conn.execute(
        "UPDATE federation_saved_views SET title=?, config_json=?, position=?, updated_at=? WHERE id=? AND account_id=?",
        (next_title, json.dumps(next_config, ensure_ascii=False, sort_keys=True), next_pos, now, view_id, account_id),
    )
    return get_saved_view(conn, account_id, view_id)


def delete_saved_view(conn: sqlite3.Connection, account_id: int, view_id: int) -> bool:
    """Delete a saved social view owned by ``account_id``. Return ``True`` when deleted."""
    return conn.execute("DELETE FROM federation_saved_views WHERE id=? AND account_id=?", (view_id, account_id)).rowcount == 1
