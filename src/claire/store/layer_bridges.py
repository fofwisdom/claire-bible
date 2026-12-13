"""SQLite CRUD, deterministic CB8 canonical theme resolution, lifecycle transitions, and bounded portal subgraph queries for cross-layer bridges."""

from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, unquote

from ..core import ids
from ..ontology.base import normalize_name
from ..ontology.bridges import (
    BRIDGE_ORIGINS,
    BRIDGE_STATUSES,
    MAX_THEME_MERGE_DEPTH,
    SUBSCRIPTION_MODES,
    SUGGESTION_STATUSES,
    BridgeKind,
    BridgeWorldviewError,
    check_bridge_worldview,
    is_bridge_class_compatible,
    parse_bridge_kind,
)
from . import db as dbm

if TYPE_CHECKING:
    from ..collaboration.worldview import Worldview

DEFAULT_MAX_LAYER_SUBSCRIPTIONS_PER_KB = 12
MIN_LAYER_SUBSCRIPTIONS_LIMIT = 1
MAX_LAYER_SUBSCRIPTIONS_LIMIT = 64
MAX_PORTAL_REMOTE_LAYERS = 5
DEFAULT_PORTAL_REMOTE_LAYERS = 3
MAX_PORTAL_REMOTE_NODES = 100
DEFAULT_PORTAL_REMOTE_NODES = 48
MAX_PORTAL_SATELLITES_PER_ANCHOR = 6

_UNSET = object()

_SUBSCRIPTION_COLS = ("id", "kb_id", "target_theme_id", "target_kb_id", "preferred_kb_id", "mode", "auto_ground_ingest", "created_by_account_id", "created_at", "updated_at")
_BRIDGE_COLS = ("id", "source_kb_id", "source_entity_id", "source_document_id", "target_theme_id", "target_kb_id", "resolved_target_kb_id", "resolved_target_entity_id", "target_norm_name", "target_entity_type", "bridge_kind", "origin", "status", "confidence", "rationale", "created_at", "updated_at")
_SUGGESTION_COLS = ("id", "source_kb_id", "source_entity_id", "source_document_id", "target_theme_id", "target_kb_id", "target_entity_id", "target_norm_name", "target_entity_type", "proposed_bridge_kind", "score", "status", "created_at", "updated_at")
_THEME_SUB_COLS = ("id", "source_theme_id", "target_theme_id", "target_kb_id", "preferred_kb_id", "mode", "auto_ground_ingest", "created_by_account_id", "created_at", "updated_at")
_THEME_BRIDGE_COLS = ("id", "source_theme_id", "source_norm_name", "source_entity_type", "target_theme_id", "target_kb_id", "resolved_target_kb_id", "resolved_target_entity_id", "target_norm_name", "target_entity_type", "bridge_kind", "origin", "status", "confidence", "rationale", "created_at", "updated_at")

_NUM_ONLY_RE = re.compile(r"^[\d\s\-._/]+$")


class LayerBridgeError(ValueError):
    """Domain error for cross-layer subscription, bridge, or suggestion operations."""

    def __init__(self, code: str, *, status_code: int = 422, details: dict[str, Any] | None = None, message: str | None = None) -> None:
        self.code = code
        self.status_code = int(status_code)
        self.details = dict(details or {})
        super().__init__(message or code)


@dataclass(frozen=True, slots=True)
class CanonicalThemeResolution:
    """Result of deterministic CB8 theme canonical KB resolution."""

    requested_theme_id: int
    resolved_theme_id: int | None
    theme_number: int | None
    theme_label: str | None
    theme_knowledge_type: str | None
    theme_state: str | None
    canonical_kb_id: int | None
    resolution_source: str
    unblocked_remote_kb_ids: tuple[int, ...]


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1", (table,)).fetchone() is not None


def _column_names(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _row_dict(cols: tuple[str, ...], row: sqlite3.Row | tuple[Any, ...]) -> dict[str, Any]:
    return dict(zip(cols, tuple(row)))


def _loads_list(raw: Any) -> list[Any]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return []
    return parsed if isinstance(parsed, list) else []


def _format_number(number: Any) -> str | None:
    if number is None:
        return None
    try:
        return ids.format_public_id(int(number))
    except (TypeError, ValueError):
        return None


def _preview_observation(raw_observations: Any, *, max_chars: int = 160) -> str:
    items = _loads_list(raw_observations)
    for item in items:
        text = " ".join(str(item).split()).strip()
        if text:
            return text[:max_chars]
    return ""


# The worldview of a bridge (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 12, rules U9 and U10). The source worldview is the effective worldview of the source entity. The target worldview is the knowledge type of the target theme or of the shared target knowledge base; a personal target knowledge base has no knowledge type, thus the target worldview is the worldview of the target entity.

BRIDGE_SOURCE_UNJUDGED = "bridge_source_unjudged"
BRIDGE_TARGET_UNJUDGED = "bridge_target_unjudged"
BRIDGE_SOURCE_UNJUDGED_MESSAGE = "The source entity of the bridge is not judged (it has no worldview), thus the bridge cannot be validated. Remedy: judge the worldview of a document of the entity, or regenerate a document of the entity. Then create the bridge again."
BRIDGE_TARGET_UNJUDGED_MESSAGE = "The target entity of the bridge is in a personal knowledge base and is not judged (it has no worldview), thus the bridge cannot be validated. Remedy: the owner of that knowledge base judges the worldview of a document of the entity, or regenerates a document of the entity. Then create the bridge again."


def layer_kb_worldview(conn: sqlite3.Connection, kb_id: int) -> Worldview | None:
    """Return the knowledge type of a knowledge base for a layer or a bridge: ``real`` or ``fictional`` for a shared knowledge base, ``None`` for a personal knowledge base.

    ``None`` is also the value for a knowledge base that does not exist or that has no valid knowledge type: a caller that must validate refuses ``None``, and a view shows no value.
    """
    from ..collaboration import worldview

    try:
        return worldview.kb_knowledge_type(conn, int(kb_id))
    except (LookupError, ValueError):
        return None


def entity_effective_worldview(conn: sqlite3.Connection, kb_id: int, entity_id: str) -> Worldview | None:
    """Return the effective worldview of an entity (rule U9): its own worldview, else the knowledge type of its shared knowledge base. ``None`` when the entity is not judged in a personal knowledge base, or when the entity does not exist."""
    from ..collaboration import worldview

    row = conn.execute("SELECT worldview FROM entities WHERE id=? AND kb_id=?", (str(entity_id), int(kb_id))).fetchone()
    if row is None:
        return None
    return worldview.effective_unit_worldview(layer_kb_worldview(conn, int(kb_id)), row[0])


def require_source_entity_worldview(conn: sqlite3.Connection, source_kb_id: int, source_entity_id: str) -> Worldview:
    """Return the source worldview of a bridge: the effective worldview of its source entity. Raise ``LayerBridgeError`` (``bridge_source_unjudged``, 422) when the entity is not judged in a personal knowledge base (rule U10)."""
    wv = entity_effective_worldview(conn, int(source_kb_id), source_entity_id)
    if wv is None:
        raise LayerBridgeError(BRIDGE_SOURCE_UNJUDGED, status_code=422, details={"source_entity_id": str(source_entity_id)}, message=BRIDGE_SOURCE_UNJUDGED_MESSAGE)
    return wv


def direct_target_worldview(conn: sqlite3.Connection, target_kb_id: int, target_entity_id: str | None) -> Worldview | None:
    """Return the target worldview of a bridge to a knowledge base (not to a theme).

    For a shared target knowledge base it is the knowledge type. A personal target knowledge base has no knowledge type: the value is the worldview of the target entity. ``None`` when the target entity is not judged or not given, or when the knowledge base does not exist.
    """
    from ..collaboration import worldview

    row = conn.execute("SELECT is_personal FROM knowledge_bases WHERE id=?", (int(target_kb_id),)).fetchone()
    if row is None:
        return None
    if int(row[0] or 0) != 1:
        return layer_kb_worldview(conn, int(target_kb_id))
    if not target_entity_id:
        return None
    erow = conn.execute("SELECT worldview FROM entities WHERE id=? AND kb_id=?", (str(target_entity_id), int(target_kb_id))).fetchone()
    return worldview.effective_unit_worldview(None, erow[0]) if erow is not None else None


def require_direct_target_worldview(conn: sqlite3.Connection, target_kb_id: int, target_entity_id: str | None) -> Worldview:
    """Return ``direct_target_worldview`` or raise ``LayerBridgeError`` (``bridge_target_unjudged``, 422) when it is ``None`` (rule U10)."""
    wv = direct_target_worldview(conn, int(target_kb_id), target_entity_id)
    if wv is None:
        raise LayerBridgeError(BRIDGE_TARGET_UNJUDGED, status_code=422, details={"target_entity_id": target_entity_id}, message=BRIDGE_TARGET_UNJUDGED_MESSAGE)
    return wv


def max_layer_subscriptions_per_kb(conn: sqlite3.Connection) -> int:
    """Read the server layer subscription quota clamped to 1..64."""
    if not _table_exists(conn, "server_settings"):
        return DEFAULT_MAX_LAYER_SUBSCRIPTIONS_PER_KB
    row = conn.execute("SELECT value FROM server_settings WHERE key='max_layer_subscriptions_per_kb'").fetchone()
    if row is None:
        return DEFAULT_MAX_LAYER_SUBSCRIPTIONS_PER_KB
    try:
        parsed = int(str(row[0]).strip())
    except (TypeError, ValueError):
        return DEFAULT_MAX_LAYER_SUBSCRIPTIONS_PER_KB
    return max(MIN_LAYER_SUBSCRIPTIONS_LIMIT, min(MAX_LAYER_SUBSCRIPTIONS_LIMIT, parsed))


def resolve_active_theme(conn: sqlite3.Connection, theme_id: int) -> dict[str, Any] | None:
    """Follow merged_into_theme_id up to MAX_THEME_MERGE_DEPTH hops with cycle guard."""
    if not _table_exists(conn, "themes"):
        return None
    has_canonical = "canonical_kb_id" in _column_names(conn, "themes")
    canonical_expr = "canonical_kb_id" if has_canonical else "NULL AS canonical_kb_id"
    visited: set[int] = set()
    current_id = int(theme_id)
    for _ in range(MAX_THEME_MERGE_DEPTH + 1):
        if current_id in visited:
            return None
        visited.add(current_id)
        row = conn.execute(
            f"SELECT id, number, label, knowledge_type, state, merged_into_theme_id, {canonical_expr} FROM themes WHERE id=?",
            (current_id,),
        ).fetchone()
        if row is None:
            return None
        theme = {
            "id": int(row[0]),
            "number": int(row[1]),
            "label": str(row[2]),
            "knowledge_type": str(row[3]),
            "state": str(row[4]),
            "merged_into_theme_id": int(row[5]) if row[5] is not None else None,
            "canonical_kb_id": int(row[6]) if row[6] is not None else None,
        }
        if theme["state"] != "merged":
            return theme
        if theme["merged_into_theme_id"] is None:
            return None
        current_id = theme["merged_into_theme_id"]
    return None


def _candidate_local_shared_kb_ids(conn: sqlite3.Connection, theme_id: int, knowledge_type: str) -> list[int]:
    if not _table_exists(conn, "theme_knowledge_bases") or not _table_exists(conn, "knowledge_bases"):
        return []
    kb_cols = _column_names(conn, "knowledge_bases")
    eff_clause = "AND COALESCE(kb.effective_knowledge_type, kb.knowledge_type) = ?" if "effective_knowledge_type" in kb_cols else ""
    args: list[Any] = [int(theme_id), knowledge_type]
    if eff_clause:
        args.append(knowledge_type)
    rows = conn.execute(
        f"""
        SELECT tkb.kb_id
        FROM theme_knowledge_bases tkb
        JOIN knowledge_bases kb ON kb.id = tkb.kb_id
        WHERE tkb.theme_id = ?
          AND COALESCE(tkb.excluded, 0) = 0
          AND COALESCE(kb.is_personal, 0) = 0
          AND COALESCE(kb.state, 'active') = 'active'
          AND kb.knowledge_type = ?
          {eff_clause}
        ORDER BY tkb.kb_id ASC
        """,
        tuple(args),
    ).fetchall()
    return [int(r[0]) for r in rows]


def _unblocked_remote_kb_ids(conn: sqlite3.Connection, theme_id: int, knowledge_type: str) -> tuple[int, ...]:
    if not _table_exists(conn, "theme_remote_knowledge_bases") or not _table_exists(conn, "kf_remote_knowledge_bases"):
        return ()
    rk_cols = _column_names(conn, "kf_remote_knowledge_bases")
    fw_clause = "AND COALESCE(rk.firewall_blocked, 0) = 0" if "firewall_blocked" in rk_cols else ""
    rows = conn.execute(
        f"""
        SELECT tr.remote_kb_id
        FROM theme_remote_knowledge_bases tr
        JOIN kf_remote_knowledge_bases rk ON rk.id = tr.remote_kb_id
        WHERE tr.theme_id = ?
          AND COALESCE(tr.excluded, 0) = 0
          AND rk.knowledge_type = ?
          {fw_clause}
        ORDER BY tr.remote_kb_id ASC
        """,
        (int(theme_id), knowledge_type),
    ).fetchall()
    return tuple(int(r[0]) for r in rows)


def _kb_corroboration_key(conn: sqlite3.Connection, kb_id: int) -> tuple[int, int, int]:
    tombstone_clause = " AND NOT EXISTS (SELECT 1 FROM purged_tombstones pt WHERE pt.id = d.id AND pt.kb_id = d.kb_id)" if _table_exists(conn, "purged_tombstones") else ""
    vis_row = conn.execute(
        f"SELECT COUNT(*) FROM documents d WHERE d.kb_id = ? AND COALESCE(d.hidden, 0) = 0{tombstone_clause}",
        (int(kb_id),),
    ).fetchone()
    visible_documents = int(vis_row[0]) if vis_row is not None else 0
    total_entity_sources = 0
    if _table_exists(conn, "entities"):
        for row in conn.execute("SELECT sources FROM entities WHERE kb_id = ?", (int(kb_id),)).fetchall():
            total_entity_sources += len(_loads_list(row[0]))
    return (visible_documents, total_entity_sources, -int(kb_id))


def resolve_theme_canonical(conn: sqlite3.Connection, target_theme_id: int, *, preferred_kb_id: int | None = None) -> CanonicalThemeResolution:
    """Resolve the active target theme and deterministic canonical shared KB per CB8."""
    theme = resolve_active_theme(conn, int(target_theme_id))
    if theme is None:
        return CanonicalThemeResolution(
            requested_theme_id=int(target_theme_id),
            resolved_theme_id=None,
            theme_number=None,
            theme_label=None,
            theme_knowledge_type=None,
            theme_state=None,
            canonical_kb_id=None,
            resolution_source="none",
            unblocked_remote_kb_ids=(),
        )
    resolved_id = theme["id"]
    ktype = theme["knowledge_type"]
    remote_ids = _unblocked_remote_kb_ids(conn, resolved_id, ktype) if theme["state"] == "active" else ()
    if theme["state"] != "active":
        return CanonicalThemeResolution(
            requested_theme_id=int(target_theme_id),
            resolved_theme_id=resolved_id,
            theme_number=theme["number"],
            theme_label=theme["label"],
            theme_knowledge_type=ktype,
            theme_state=theme["state"],
            canonical_kb_id=None,
            resolution_source="none",
            unblocked_remote_kb_ids=remote_ids,
        )

    candidates = _candidate_local_shared_kb_ids(conn, resolved_id, ktype)
    candidate_set = set(candidates)
    if preferred_kb_id is not None and int(preferred_kb_id) in candidate_set:
        return CanonicalThemeResolution(
            requested_theme_id=int(target_theme_id),
            resolved_theme_id=resolved_id,
            theme_number=theme["number"],
            theme_label=theme["label"],
            theme_knowledge_type=ktype,
            theme_state=theme["state"],
            canonical_kb_id=int(preferred_kb_id),
            resolution_source="preferred",
            unblocked_remote_kb_ids=remote_ids,
        )
    theme_canon = theme["canonical_kb_id"]
    if theme_canon is not None and int(theme_canon) in candidate_set:
        return CanonicalThemeResolution(
            requested_theme_id=int(target_theme_id),
            resolved_theme_id=resolved_id,
            theme_number=theme["number"],
            theme_label=theme["label"],
            theme_knowledge_type=ktype,
            theme_state=theme["state"],
            canonical_kb_id=int(theme_canon),
            resolution_source="theme_canonical",
            unblocked_remote_kb_ids=remote_ids,
        )
    if candidates:
        best_kb_id = max(candidates, key=lambda cid: _kb_corroboration_key(conn, cid))
        return CanonicalThemeResolution(
            requested_theme_id=int(target_theme_id),
            resolved_theme_id=resolved_id,
            theme_number=theme["number"],
            theme_label=theme["label"],
            theme_knowledge_type=ktype,
            theme_state=theme["state"],
            canonical_kb_id=best_kb_id,
            resolution_source="corroboration",
            unblocked_remote_kb_ids=remote_ids,
        )
    return CanonicalThemeResolution(
        requested_theme_id=int(target_theme_id),
        resolved_theme_id=resolved_id,
        theme_number=theme["number"],
        theme_label=theme["label"],
        theme_knowledge_type=ktype,
        theme_state=theme["state"],
        canonical_kb_id=None,
        resolution_source="none",
        unblocked_remote_kb_ids=remote_ids,
    )


def resolve_theme_canonical_kb(conn: sqlite3.Connection, target_theme_id: int, *, preferred_kb_id: int | None = None) -> int | None:
    """Return the deterministic canonical local shared KB ID for a theme per CB8."""
    return resolve_theme_canonical(conn, int(target_theme_id), preferred_kb_id=preferred_kb_id).canonical_kb_id


def resolve_subscription_target(conn: sqlite3.Connection, sub: Mapping[str, Any]) -> dict[str, Any]:
    """Resolve either a theme-anchored or direct-KB layer subscription into its target KB and its knowledge type.

    ``worldview`` is the knowledge type of the target theme or of the shared target knowledge base. It is ``None`` for a personal target knowledge base (it has no knowledge type; the worldview of each of its entities applies), and for a target that does not exist.
    """
    target_theme_id = sub.get("target_theme_id")
    target_kb_id = sub.get("target_kb_id")
    if target_kb_id is not None and target_theme_id is None:
        tkb_id = int(target_kb_id)
        row = conn.execute("SELECT id, number, label, knowledge_type, state, is_personal, account_id FROM knowledge_bases WHERE id=?", (tkb_id,)).fetchone()
        if row is None:
            return {
                "target_kind": "kb",
                "target_theme_id": None,
                "target_kb_id": tkb_id,
                "resolved_kb_id": None,
                "theme_number": None,
                "theme_label": "",
                "kb_number": None,
                "kb_label": "",
                "worldview": None,
                "state": "missing",
                "is_personal": False,
                "account_id": None,
                "active": False,
                "resolution_source": "none",
                "theme_resolution": None,
            }
        state = str(row[4] or "active")
        is_active = state == "active"
        return {
            "target_kind": "kb",
            "target_theme_id": None,
            "target_kb_id": tkb_id,
            "resolved_kb_id": tkb_id if is_active else None,
            "theme_number": None,
            "theme_label": "",
            "kb_number": _format_number(row[1]),
            "kb_label": str(row[2] or ""),
            "worldview": layer_kb_worldview(conn, tkb_id),
            "state": state,
            "is_personal": bool(int(row[5] or 0) == 1),
            "account_id": int(row[6]) if row[6] is not None else None,
            "active": is_active,
            "resolution_source": "direct_kb" if is_active else "none",
            "theme_resolution": None,
        }

    assert target_theme_id is not None
    pref_id = int(sub["preferred_kb_id"]) if sub.get("preferred_kb_id") is not None else None
    res = resolve_theme_canonical(conn, int(target_theme_id), preferred_kb_id=pref_id)
    kb_num: str | None = None
    kb_lbl = ""
    if res.canonical_kb_id is not None:
        krow = conn.execute("SELECT number, label FROM knowledge_bases WHERE id=?", (int(res.canonical_kb_id),)).fetchone()
        if krow is not None:
            kb_num = _format_number(krow[0])
            kb_lbl = str(krow[1] or "")
    is_active = bool(res.resolved_theme_id is not None and res.theme_state == "active" and res.canonical_kb_id is not None)
    return {
        "target_kind": "theme",
        "target_theme_id": res.resolved_theme_id,
        "target_kb_id": None,
        "resolved_kb_id": res.canonical_kb_id,
        "theme_number": _format_number(res.theme_number),
        "theme_label": res.theme_label or "",
        "kb_number": kb_num,
        "kb_label": kb_lbl,
        "worldview": res.theme_knowledge_type,
        "state": res.theme_state or "empty",
        "is_personal": False,
        "account_id": None,
        "active": is_active,
        "resolution_source": res.resolution_source,
        "theme_resolution": res,
    }


def get_subscription(conn: sqlite3.Connection, kb_id: int, target_theme_id: int | None = None, *, target_kb_id: int | None = None) -> dict[str, Any] | None:
    """Return one layer subscription row by (kb_id, target_theme_id) or (kb_id, target_kb_id)."""
    if target_theme_id is not None:
        row = conn.execute(
            f"SELECT {', '.join(_SUBSCRIPTION_COLS)} FROM kb_layer_subscriptions WHERE kb_id=? AND target_theme_id=?",
            (int(kb_id), int(target_theme_id)),
        ).fetchone()
    elif target_kb_id is not None:
        row = conn.execute(
            f"SELECT {', '.join(_SUBSCRIPTION_COLS)} FROM kb_layer_subscriptions WHERE kb_id=? AND target_kb_id=?",
            (int(kb_id), int(target_kb_id)),
        ).fetchone()
    else:
        return None
    return None if row is None else _row_dict(_SUBSCRIPTION_COLS, row)


def list_subscriptions(conn: sqlite3.Connection, kb_id: int, *, mode: str | None = None, auto_ground_only: bool = False) -> list[dict[str, Any]]:
    """List layer subscriptions for a knowledge base ordered by id."""
    if mode is not None and mode not in SUBSCRIPTION_MODES:
        raise LayerBridgeError("invalid_subscription_mode", status_code=422, details={"mode": mode})
    sql = f"SELECT {', '.join(_SUBSCRIPTION_COLS)} FROM kb_layer_subscriptions WHERE kb_id=?"
    args: list[Any] = [int(kb_id)]
    if mode is not None:
        sql += " AND mode=?"
        args.append(mode)
    if auto_ground_only:
        sql += " AND auto_ground_ingest=1"
    sql += " ORDER BY id ASC"
    return [_row_dict(_SUBSCRIPTION_COLS, r) for r in conn.execute(sql, tuple(args)).fetchall()]


def create_subscription(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    target_theme_id: int | None = None,
    target_kb_id: int | None = None,
    preferred_kb_id: int | None = None,
    mode: str = "active",
    auto_ground_ingest: bool = True,
    created_by_account_id: int | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Create or update a theme-anchored or direct-KB layer subscription with quota and target validation."""
    if mode not in SUBSCRIPTION_MODES:
        raise LayerBridgeError("invalid_subscription_mode", status_code=422, details={"mode": mode})
    if (target_theme_id is None) == (target_kb_id is None):
        raise LayerBridgeError("invalid_subscription_target", status_code=422, message="Exactly one of target_theme_id or target_kb_id must be specified")
    if conn.execute("SELECT 1 FROM knowledge_bases WHERE id=?", (int(kb_id),)).fetchone() is None:
        raise LayerBridgeError("kb_not_found", status_code=404, details={"kb_id": int(kb_id)})

    ts = time.time() if now is None else float(now)
    auto_int = 1 if auto_ground_ingest else 0
    acct_val = int(created_by_account_id) if created_by_account_id is not None else None

    if target_kb_id is not None:
        tkb_id = int(target_kb_id)
        if tkb_id == int(kb_id):
            raise LayerBridgeError("self_layer_subscription", status_code=422, details={"kb_id": int(kb_id), "target_kb_id": tkb_id}, message="A knowledge base cannot subscribe to itself as a reference layer")
        if preferred_kb_id is not None and int(preferred_kb_id) != tkb_id:
            raise LayerBridgeError("preferred_kb_not_supported_for_direct_kb", status_code=422, details={"target_kb_id": tkb_id, "preferred_kb_id": int(preferred_kb_id)})
        trow = conn.execute("SELECT id, state FROM knowledge_bases WHERE id=?", (tkb_id,)).fetchone()
        if trow is None:
            raise LayerBridgeError("target_kb_not_found", status_code=404, details={"target_kb_id": tkb_id})
        if str(trow[1] or "active") != "active":
            raise LayerBridgeError("target_kb_not_active", status_code=422, details={"target_kb_id": tkb_id, "state": str(trow[1])})

        existing = get_subscription(conn, int(kb_id), target_kb_id=tkb_id)
        if existing is None:
            count_row = conn.execute("SELECT COUNT(*) FROM kb_layer_subscriptions WHERE kb_id=?", (int(kb_id),)).fetchone()
            current_count = int(count_row[0]) if count_row is not None else 0
            limit = max_layer_subscriptions_per_kb(conn)
            if current_count >= limit:
                raise LayerBridgeError("layer_subscription_limit_reached", status_code=409, details={"kb_id": int(kb_id), "limit": limit})
            conn.execute(
                """
                INSERT INTO kb_layer_subscriptions (kb_id, target_theme_id, target_kb_id, preferred_kb_id, mode, auto_ground_ingest, created_by_account_id, created_at, updated_at)
                VALUES (?, NULL, ?, NULL, ?, ?, ?, ?, ?)
                """,
                (int(kb_id), tkb_id, mode, auto_int, acct_val, ts, ts),
            )
        else:
            conn.execute(
                "UPDATE kb_layer_subscriptions SET mode=?, auto_ground_ingest=?, updated_at=? WHERE id=?",
                (mode, auto_int, ts, int(existing["id"])),
            )
        sub = get_subscription(conn, int(kb_id), target_kb_id=tkb_id)
        assert sub is not None
        return sub

    assert target_theme_id is not None
    theme = resolve_active_theme(conn, int(target_theme_id))
    if theme is None:
        raise LayerBridgeError("theme_not_found", status_code=404, details={"target_theme_id": int(target_theme_id)})
    if theme["state"] != "active":
        raise LayerBridgeError("theme_not_active", status_code=422, details={"target_theme_id": theme["id"], "state": theme["state"]})
    resolved_theme_id = theme["id"]

    if preferred_kb_id is not None:
        candidates = set(_candidate_local_shared_kb_ids(conn, resolved_theme_id, theme["knowledge_type"]))
        if int(preferred_kb_id) not in candidates:
            raise LayerBridgeError("preferred_kb_not_in_theme", status_code=422, details={"target_theme_id": resolved_theme_id, "preferred_kb_id": int(preferred_kb_id)})

    existing = get_subscription(conn, int(kb_id), resolved_theme_id)
    pref_val = int(preferred_kb_id) if preferred_kb_id is not None else None
    if existing is None:
        count_row = conn.execute("SELECT COUNT(*) FROM kb_layer_subscriptions WHERE kb_id=?", (int(kb_id),)).fetchone()
        current_count = int(count_row[0]) if count_row is not None else 0
        limit = max_layer_subscriptions_per_kb(conn)
        if current_count >= limit:
            raise LayerBridgeError("layer_subscription_limit_reached", status_code=409, details={"kb_id": int(kb_id), "limit": limit})
        conn.execute(
            """
            INSERT INTO kb_layer_subscriptions (kb_id, target_theme_id, target_kb_id, preferred_kb_id, mode, auto_ground_ingest, created_by_account_id, created_at, updated_at)
            VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?)
            """,
            (int(kb_id), resolved_theme_id, pref_val, mode, auto_int, acct_val, ts, ts),
        )
    else:
        conn.execute(
            "UPDATE kb_layer_subscriptions SET preferred_kb_id=?, mode=?, auto_ground_ingest=?, updated_at=? WHERE id=?",
            (pref_val, mode, auto_int, ts, int(existing["id"])),
        )
    sub = get_subscription(conn, int(kb_id), resolved_theme_id)
    assert sub is not None
    return sub


def update_subscription(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    target_theme_id: int | None = None,
    target_kb_id: int | None = None,
    preferred_kb_id: Any = _UNSET,
    mode: str | None = None,
    auto_ground_ingest: bool | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Update preferred_kb_id, mode, or auto_ground_ingest on an existing theme or direct-KB layer subscription."""
    if (target_theme_id is None) == (target_kb_id is None):
        raise LayerBridgeError("invalid_subscription_target", status_code=422, message="Exactly one of target_theme_id or target_kb_id must be specified")

    if target_kb_id is not None:
        tkb_id = int(target_kb_id)
        existing = get_subscription(conn, int(kb_id), target_kb_id=tkb_id)
        if existing is None:
            raise LayerBridgeError("subscription_not_found", status_code=404, details={"kb_id": int(kb_id), "target_kb_id": tkb_id})
        updates: dict[str, Any] = {}
        if mode is not None:
            if mode not in SUBSCRIPTION_MODES:
                raise LayerBridgeError("invalid_subscription_mode", status_code=422, details={"mode": mode})
            updates["mode"] = mode
        if auto_ground_ingest is not None:
            updates["auto_ground_ingest"] = 1 if auto_ground_ingest else 0
        if preferred_kb_id is not _UNSET and preferred_kb_id is not None and int(preferred_kb_id) != tkb_id:
            raise LayerBridgeError("preferred_kb_not_supported_for_direct_kb", status_code=422, details={"target_kb_id": tkb_id, "preferred_kb_id": int(preferred_kb_id)})
        if updates:
            ts = time.time() if now is None else float(now)
            updates["updated_at"] = ts
            cols = sorted(updates)
            set_sql = ", ".join(f"{col}=?" for col in cols)
            conn.execute(
                f"UPDATE kb_layer_subscriptions SET {set_sql} WHERE id=?",
                (*(updates[col] for col in cols), int(existing["id"])),
            )
        sub = get_subscription(conn, int(kb_id), target_kb_id=tkb_id)
        assert sub is not None
        return sub

    assert target_theme_id is not None
    existing = get_subscription(conn, int(kb_id), int(target_theme_id))
    resolved_theme_id = int(target_theme_id)
    if existing is None:
        theme = resolve_active_theme(conn, int(target_theme_id))
        if theme is not None:
            resolved_theme_id = theme["id"]
            existing = get_subscription(conn, int(kb_id), resolved_theme_id)
    if existing is None:
        raise LayerBridgeError("subscription_not_found", status_code=404, details={"kb_id": int(kb_id), "target_theme_id": int(target_theme_id)})

    theme_updates: dict[str, Any] = {}
    if mode is not None:
        if mode not in SUBSCRIPTION_MODES:
            raise LayerBridgeError("invalid_subscription_mode", status_code=422, details={"mode": mode})
        theme_updates["mode"] = mode
    if auto_ground_ingest is not None:
        theme_updates["auto_ground_ingest"] = 1 if auto_ground_ingest else 0
    if preferred_kb_id is not _UNSET:
        if preferred_kb_id is None:
            theme_updates["preferred_kb_id"] = None
        else:
            theme = resolve_active_theme(conn, resolved_theme_id)
            if theme is None or theme["state"] != "active":
                raise LayerBridgeError("theme_not_active", status_code=422, details={"target_theme_id": resolved_theme_id})
            candidates = set(_candidate_local_shared_kb_ids(conn, resolved_theme_id, theme["knowledge_type"]))
            if int(preferred_kb_id) not in candidates:
                raise LayerBridgeError("preferred_kb_not_in_theme", status_code=422, details={"target_theme_id": resolved_theme_id, "preferred_kb_id": int(preferred_kb_id)})
            theme_updates["preferred_kb_id"] = int(preferred_kb_id)

    if theme_updates:
        ts = time.time() if now is None else float(now)
        theme_updates["updated_at"] = ts
        cols = sorted(theme_updates)
        set_sql = ", ".join(f"{col}=?" for col in cols)
        conn.execute(
            f"UPDATE kb_layer_subscriptions SET {set_sql} WHERE kb_id=? AND target_theme_id=?",
            (*(theme_updates[col] for col in cols), int(kb_id), resolved_theme_id),
        )
    sub = get_subscription(conn, int(kb_id), resolved_theme_id)
    assert sub is not None
    return sub


def delete_subscription(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    target_theme_id: int | None = None,
    target_kb_id: int | None = None,
    mark_bridges_stale: bool = True,
    purge_bridges: bool = False,
    now: float | None = None,
) -> bool:
    """Remove a theme or direct-KB layer subscription and either purge or mark active bridges as stale."""
    if (target_theme_id is None) == (target_kb_id is None):
        raise LayerBridgeError("invalid_subscription_target", status_code=422, message="Exactly one of target_theme_id or target_kb_id must be specified")
    if target_kb_id is not None:
        tkb_id = int(target_kb_id)
        cur = conn.execute("DELETE FROM kb_layer_subscriptions WHERE kb_id=? AND target_kb_id=?", (int(kb_id), tkb_id))
        deleted = cur.rowcount > 0
        if purge_bridges:
            conn.execute("DELETE FROM cross_layer_bridges WHERE source_kb_id=? AND target_theme_id IS NULL AND target_kb_id=?", (int(kb_id), tkb_id))
        elif mark_bridges_stale and deleted:
            ts = time.time() if now is None else float(now)
            conn.execute(
                "UPDATE cross_layer_bridges SET status='stale', updated_at=? WHERE source_kb_id=? AND target_theme_id IS NULL AND target_kb_id=? AND status='active'",
                (ts, int(kb_id), tkb_id),
            )
        return deleted

    assert target_theme_id is not None
    cur = conn.execute("DELETE FROM kb_layer_subscriptions WHERE kb_id=? AND target_theme_id=?", (int(kb_id), int(target_theme_id)))
    deleted = cur.rowcount > 0
    if purge_bridges:
        conn.execute("DELETE FROM cross_layer_bridges WHERE source_kb_id=? AND target_theme_id=?", (int(kb_id), int(target_theme_id)))
    elif mark_bridges_stale and deleted:
        ts = time.time() if now is None else float(now)
        conn.execute(
            "UPDATE cross_layer_bridges SET status='stale', updated_at=? WHERE source_kb_id=? AND target_theme_id=? AND status='active'",
            (ts, int(kb_id), int(target_theme_id)),
        )
    return deleted


def delete_subscription_by_target(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    target_theme_id: int | None = None,
    target_kb_id: int | None = None,
    mark_bridges_stale: bool = True,
    purge_bridges: bool = False,
    now: float | None = None,
) -> bool:
    """Remove a layer subscription identified by either target_theme_id or target_kb_id."""
    return delete_subscription(
        conn,
        kb_id=kb_id,
        target_theme_id=target_theme_id,
        target_kb_id=target_kb_id,
        mark_bridges_stale=mark_bridges_stale,
        purge_bridges=purge_bridges,
        now=now,
    )


def get_bridge(conn: sqlite3.Connection, bridge_id: str) -> dict[str, Any] | None:
    """Return one cross-layer bridge by ID."""
    row = conn.execute(f"SELECT {', '.join(_BRIDGE_COLS)} FROM cross_layer_bridges WHERE id=?", (bridge_id,)).fetchone()
    return None if row is None else _row_dict(_BRIDGE_COLS, row)


def list_bridges(
    conn: sqlite3.Connection,
    *,
    source_kb_id: int | None = None,
    source_entity_id: str | None = None,
    target_theme_id: int | None = None,
    target_kb_id: int | None = None,
    bridge_kind: str | None = None,
    status: str | None = None,
) -> list[dict[str, Any]]:
    """Query cross-layer bridges with optional filters."""
    sql = f"SELECT {', '.join(_BRIDGE_COLS)} FROM cross_layer_bridges WHERE 1=1"
    args: list[Any] = []
    if source_kb_id is not None:
        sql += " AND source_kb_id=?"
        args.append(int(source_kb_id))
    if source_entity_id is not None:
        sql += " AND source_entity_id=?"
        args.append(source_entity_id)
    if target_theme_id is not None:
        sql += " AND target_theme_id=?"
        args.append(int(target_theme_id))
    if target_kb_id is not None:
        sql += " AND target_kb_id=?"
        args.append(int(target_kb_id))
    if bridge_kind is not None:
        sql += " AND bridge_kind=?"
        args.append(parse_bridge_kind(bridge_kind).value)
    if status is not None:
        if status not in BRIDGE_STATUSES:
            raise LayerBridgeError("invalid_bridge_status", status_code=422, details={"status": status})
        sql += " AND status=?"
        args.append(status)
    sql += " ORDER BY created_at ASC, id ASC"
    return [_row_dict(_BRIDGE_COLS, r) for r in conn.execute(sql, tuple(args)).fetchall()]


def upsert_bridge(
    conn: sqlite3.Connection,
    *,
    source_kb_id: int,
    source_entity_id: str,
    source_document_id: str | None = None,
    target_theme_id: int | None = None,
    target_kb_id: int | None = None,
    resolved_target_kb_id: int | None = None,
    resolved_target_entity_id: str | None = None,
    target_norm_name: str,
    target_entity_type: str,
    bridge_kind: str | BridgeKind,
    origin: str = "manual",
    status: str = "active",
    confidence: float = 1.0,
    rationale: str = "",
    bridge_id: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Validate worldview rules and insert or update a theme-anchored or direct-KB cross-layer bridge.

    The source worldview is the effective worldview of the source entity (``require_source_entity_worldview``); the target worldview is the knowledge type of the target theme or ``require_direct_target_worldview``. ``source_document_id`` is only stored: it does not select a worldview.
    """
    if origin not in BRIDGE_ORIGINS:
        raise LayerBridgeError("invalid_bridge_origin", status_code=422, details={"origin": origin})
    if status not in BRIDGE_STATUSES:
        raise LayerBridgeError("invalid_bridge_status", status_code=422, details={"status": status})
    conf = float(confidence)
    if not 0.0 <= conf <= 1.0:
        raise LayerBridgeError("invalid_bridge_confidence", status_code=422, details={"confidence": conf})

    kind = parse_bridge_kind(bridge_kind)
    ent_row = conn.execute("SELECT kb_id FROM entities WHERE id=? AND kb_id=?", (source_entity_id, int(source_kb_id))).fetchone()
    if ent_row is None:
        raise LayerBridgeError("source_entity_not_found", status_code=404, details={"source_kb_id": int(source_kb_id), "source_entity_id": source_entity_id})

    if target_theme_id is None and target_kb_id is None and resolved_target_kb_id is not None:
        target_kb_id = int(resolved_target_kb_id)
    if target_theme_id is None and target_kb_id is None:
        raise LayerBridgeError("invalid_bridge_target", status_code=422, message="Either target_theme_id or target_kb_id is required")

    source_wv = require_source_entity_worldview(conn, int(source_kb_id), source_entity_id)
    resolved_theme_id: int | None = None
    stored_target_kb_id: int | None = None
    effective_target_kb_id: int | None = int(resolved_target_kb_id) if resolved_target_kb_id is not None else None

    if target_theme_id is not None:
        theme = resolve_active_theme(conn, int(target_theme_id))
        if theme is None:
            raise LayerBridgeError("theme_not_found", status_code=404, details={"target_theme_id": int(target_theme_id)})
        resolved_theme_id = theme["id"]
        target_wv = theme["knowledge_type"]
        check_bridge_worldview(source_wv, target_wv, kind)
        sub = get_subscription(conn, int(source_kb_id), resolved_theme_id)
        preferred_kb_id = sub["preferred_kb_id"] if sub is not None else None
        if effective_target_kb_id is None and theme["state"] == "active":
            effective_target_kb_id = resolve_theme_canonical_kb(conn, resolved_theme_id, preferred_kb_id=preferred_kb_id)
        if target_kb_id is not None:
            stored_target_kb_id = int(target_kb_id)
    else:
        assert target_kb_id is not None
        tkb_id = int(target_kb_id)
        if tkb_id == int(source_kb_id):
            raise LayerBridgeError("self_layer_bridge", status_code=422, details={"source_kb_id": int(source_kb_id), "target_kb_id": tkb_id}, message="A knowledge base cannot create a cross-layer bridge to itself")
        trow = conn.execute("SELECT id FROM knowledge_bases WHERE id=?", (tkb_id,)).fetchone()
        if trow is None:
            raise LayerBridgeError("target_kb_not_found", status_code=404, details={"target_kb_id": tkb_id})
        target_wv = require_direct_target_worldview(conn, tkb_id, resolved_target_entity_id)
        check_bridge_worldview(source_wv, target_wv, kind)
        stored_target_kb_id = tkb_id
        if effective_target_kb_id is None:
            effective_target_kb_id = tkb_id

    norm_name = normalize_name(target_norm_name) or target_norm_name.strip().casefold()
    dedup_key = resolved_target_entity_id if resolved_target_entity_id is not None else norm_name
    ts = time.time() if now is None else float(now)

    existing = conn.execute(
        """
        SELECT id FROM cross_layer_bridges
        WHERE source_kb_id=? AND source_entity_id=? AND COALESCE(target_theme_id, 0)=? AND COALESCE(target_kb_id, 0)=? AND COALESCE(resolved_target_entity_id, target_norm_name)=? AND bridge_kind=?
        """,
        (int(source_kb_id), source_entity_id, resolved_theme_id or 0, stored_target_kb_id or 0, dedup_key, kind.value),
    ).fetchone()

    if existing is not None:
        existing_id = str(existing[0])
        conn.execute(
            """
            UPDATE cross_layer_bridges
            SET source_document_id=COALESCE(?, source_document_id),
                target_kb_id=?,
                resolved_target_kb_id=?,
                resolved_target_entity_id=?,
                target_norm_name=?,
                target_entity_type=?,
                origin=?,
                status=?,
                confidence=?,
                rationale=?,
                updated_at=?
            WHERE id=?
            """,
            (source_document_id, stored_target_kb_id, effective_target_kb_id, resolved_target_entity_id, norm_name, target_entity_type, origin, status, conf, rationale, ts, existing_id),
        )
        out = get_bridge(conn, existing_id)
        assert out is not None
        return out

    new_bridge_id = bridge_id or f"brg_{uuid.uuid4().hex[:12]}"
    conn.execute(
        """
        INSERT INTO cross_layer_bridges (
            id, source_kb_id, source_entity_id, source_document_id, target_theme_id, target_kb_id,
            resolved_target_kb_id, resolved_target_entity_id, target_norm_name, target_entity_type,
            bridge_kind, origin, status, confidence, rationale, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (new_bridge_id, int(source_kb_id), source_entity_id, source_document_id, resolved_theme_id, stored_target_kb_id, effective_target_kb_id, resolved_target_entity_id, norm_name, target_entity_type, kind.value, origin, status, conf, rationale, ts, ts),
    )
    out = get_bridge(conn, new_bridge_id)
    assert out is not None
    return out


create_or_update_bridge = upsert_bridge


def update_bridge_status(conn: sqlite3.Connection, bridge_id: str, *, status: str, now: float | None = None) -> dict[str, Any] | None:
    """Update status of an existing bridge."""
    if status not in BRIDGE_STATUSES:
        raise LayerBridgeError("invalid_bridge_status", status_code=422, details={"status": status})
    ts = time.time() if now is None else float(now)
    cur = conn.execute("UPDATE cross_layer_bridges SET status=?, updated_at=? WHERE id=?", (status, ts, bridge_id))
    if cur.rowcount <= 0:
        return None
    return get_bridge(conn, bridge_id)


def delete_bridge(conn: sqlite3.Connection, bridge_id: str, *, source_kb_id: int | None = None) -> bool:
    """Delete one cross-layer bridge by ID."""
    if source_kb_id is not None:
        cur = conn.execute("DELETE FROM cross_layer_bridges WHERE id=? AND source_kb_id=?", (bridge_id, int(source_kb_id)))
    else:
        cur = conn.execute("DELETE FROM cross_layer_bridges WHERE id=?", (bridge_id,))
    return cur.rowcount > 0


def _find_norm_name_entity_in_kb(conn: sqlite3.Connection, kb_id: int, target_norm_name: str, preferred_type: str | None = None) -> str | None:
    rows = conn.execute(
        "SELECT id, type FROM entities WHERE kb_id=? AND norm_name=? ORDER BY id ASC",
        (int(kb_id), target_norm_name),
    ).fetchall()
    if not rows:
        return None
    if preferred_type:
        for row in rows:
            if str(row[1]) == preferred_type:
                return str(row[0])
    return str(rows[0][0])


def _retarget_bridge_to_fallback(conn: sqlite3.Connection, bridge_row: sqlite3.Row | Mapping[str, Any], fallback_kb_id: int | None, *, ts: float) -> tuple[bool, bool]:
    """Rebind one bridge to fallback_kb_id or mark it stale; return (rebound, staled)."""
    bridge_id = str(bridge_row["id"])
    source_kb_id = int(bridge_row["source_kb_id"])
    source_entity_id = str(bridge_row["source_entity_id"])
    target_theme_id = int(bridge_row["target_theme_id"]) if bridge_row["target_theme_id"] is not None else 0
    raw_target_kb_id = bridge_row["target_kb_id"] if "target_kb_id" in bridge_row.keys() else None
    target_kb_id = int(raw_target_kb_id) if raw_target_kb_id is not None else 0
    bridge_kind = str(bridge_row["bridge_kind"])
    target_norm_name = str(bridge_row["target_norm_name"])
    target_entity_type = str(bridge_row["target_entity_type"])

    if fallback_kb_id is None:
        conn.execute(
            "UPDATE cross_layer_bridges SET resolved_target_kb_id=NULL, resolved_target_entity_id=NULL, status='stale', updated_at=? WHERE id=?",
            (ts, bridge_id),
        )
        return False, True

    matched_ent_id = _find_norm_name_entity_in_kb(conn, fallback_kb_id, target_norm_name, preferred_type=target_entity_type)
    if matched_ent_id is None:
        conn.execute(
            "UPDATE cross_layer_bridges SET resolved_target_kb_id=?, resolved_target_entity_id=NULL, status='stale', updated_at=? WHERE id=?",
            (fallback_kb_id, ts, bridge_id),
        )
        return False, True

    conflict = conn.execute(
        """
        SELECT id FROM cross_layer_bridges
        WHERE id != ? AND source_kb_id=? AND source_entity_id=? AND COALESCE(target_theme_id, 0)=? AND COALESCE(target_kb_id, 0)=? AND COALESCE(resolved_target_entity_id, target_norm_name)=? AND bridge_kind=?
        """,
        (bridge_id, source_kb_id, source_entity_id, target_theme_id, target_kb_id, matched_ent_id, bridge_kind),
    ).fetchone()
    if conflict is not None:
        conn.execute("UPDATE cross_layer_bridges SET status='active', updated_at=? WHERE id=? AND status='stale'", (ts, str(conflict[0])))
        conn.execute("DELETE FROM cross_layer_bridges WHERE id=?", (bridge_id,))
        return True, False

    conn.execute(
        "UPDATE cross_layer_bridges SET resolved_target_kb_id=?, resolved_target_entity_id=?, status='active', updated_at=? WHERE id=?",
        (fallback_kb_id, matched_ent_id, ts, bridge_id),
    )
    return True, False


def snapshot_preserved_outbound_bridges(conn: sqlite3.Connection, kb_id: int) -> list[dict[str, Any]]:
    """Snapshot manual and accepted outbound bridges for one knowledge base before graph reset."""
    if not _table_exists(conn, "cross_layer_bridges"):
        return []
    rows = conn.execute(
        """
        SELECT e.norm_name, e.type, b.source_document_id, b.target_theme_id, b.target_kb_id, b.resolved_target_kb_id, b.resolved_target_entity_id, b.target_norm_name, b.target_entity_type, b.bridge_kind, b.origin, b.status, b.confidence, b.rationale
        FROM cross_layer_bridges b
        JOIN entities e ON e.id = b.source_entity_id AND e.kb_id = b.source_kb_id
        WHERE b.source_kb_id = ? AND b.origin IN ('manual', 'suggestion_accepted') AND b.status != 'rejected'
        ORDER BY b.created_at ASC, b.id ASC
        """,
        (int(kb_id),),
    ).fetchall()
    cols = ("source_norm_name", "source_entity_type", "source_document_id", "target_theme_id", "target_kb_id", "resolved_target_kb_id", "resolved_target_entity_id", "target_norm_name", "target_entity_type", "bridge_kind", "origin", "status", "confidence", "rationale")
    return [_row_dict(cols, r) for r in rows]


def restore_preserved_outbound_bridges(conn: sqlite3.Connection, kb_id: int, snapshots: list[dict[str, Any]], *, now: float | None = None) -> dict[str, int]:
    """Restore snapshotted manual or accepted outbound bridges onto rebuilt entities.

    The rebuilt entity has the worldview of the new extraction. A bridge that the worldview rules now refuse (a source or target that is not judged, or a pair outside the bridge matrix) is not restored and is counted in ``refused``.
    """
    counts = {"restored": 0, "unmatched": 0, "refused": 0}
    if not snapshots:
        return counts
    if not _table_exists(conn, "cross_layer_bridges"):
        counts["unmatched"] = len(snapshots)
        return counts
    ts = time.time() if now is None else float(now)
    source_kb = int(kb_id)
    for snap in snapshots:
        matched_ent_id = _find_norm_name_entity_in_kb(conn, source_kb, str(snap["source_norm_name"]), preferred_type=snap.get("source_entity_type"))
        if matched_ent_id is None:
            counts["unmatched"] += 1
            continue
        try:
            upsert_bridge(
                conn,
                source_kb_id=source_kb,
                source_entity_id=matched_ent_id,
                source_document_id=snap.get("source_document_id"),
                target_theme_id=int(snap["target_theme_id"]) if snap.get("target_theme_id") is not None else None,
                target_kb_id=int(snap["target_kb_id"]) if snap.get("target_kb_id") is not None else None,
                resolved_target_kb_id=snap.get("resolved_target_kb_id"),
                resolved_target_entity_id=snap.get("resolved_target_entity_id"),
                target_norm_name=str(snap["target_norm_name"]),
                target_entity_type=str(snap["target_entity_type"]),
                bridge_kind=str(snap["bridge_kind"]),
                origin=str(snap["origin"]),
                status=str(snap["status"]),
                confidence=float(snap["confidence"]),
                rationale=str(snap.get("rationale") or ""),
                now=ts,
            )
        except BridgeWorldviewError:
            counts["refused"] += 1
            continue
        except LayerBridgeError as exc:
            if exc.code not in (BRIDGE_SOURCE_UNJUDGED, BRIDGE_TARGET_UNJUDGED):
                raise
            counts["refused"] += 1
            continue
        counts["restored"] += 1
    return counts


def rebind_inbound_bridges_for_target_kb(conn: sqlite3.Connection, target_kb_id: int, *, now: float | None = None) -> dict[str, int]:
    """Rebind active or stale inbound bridges to rebuilt target entities and clear pending target suggestions."""
    counts = {"rebound": 0, "staled": 0, "suggestions_cleared": 0}
    ts = time.time() if now is None else float(now)
    tgt_kb = int(target_kb_id)
    if _table_exists(conn, "cross_layer_bridges"):
        cols = ("id", "source_kb_id", "source_entity_id", "target_theme_id", "target_kb_id", "resolved_target_kb_id", "resolved_target_entity_id", "target_norm_name", "target_entity_type", "bridge_kind", "status")
        rows = conn.execute(
            f"SELECT {', '.join(cols)} FROM cross_layer_bridges WHERE resolved_target_kb_id=? AND status IN ('active', 'stale') ORDER BY created_at ASC, id ASC",
            (tgt_kb,),
        ).fetchall()
        for row in rows:
            brow = _row_dict(cols, row)
            rebound, staled = _retarget_bridge_to_fallback(conn, brow, tgt_kb, ts=ts)
            if rebound:
                counts["rebound"] += 1
            if staled:
                counts["staled"] += 1
    if _table_exists(conn, "cross_layer_bridge_suggestions"):
        cur = conn.execute("DELETE FROM cross_layer_bridge_suggestions WHERE target_kb_id=? AND status='pending'", (tgt_kb,))
        counts["suggestions_cleared"] = cur.rowcount if cur.rowcount > 0 else 0
    return counts


def on_theme_merged(conn: sqlite3.Connection, *, source_theme_id: int, target_theme_id: int, now: float | None = None) -> dict[str, int]:
    """Migrate subscriptions, bridges, and suggestions when theme A merges into theme B (Section 4.2)."""
    counts = {"subscriptions_migrated": 0, "subscriptions_deduped": 0, "bridges_migrated": 0, "bridges_deduped": 0, "bridges_staled": 0, "suggestions_migrated": 0}
    if not _table_exists(conn, "kb_layer_subscriptions"):
        return counts
    ts = time.time() if now is None else float(now)
    src_id = int(source_theme_id)
    tgt_id = int(target_theme_id)

    for row in conn.execute("SELECT id, kb_id FROM kb_layer_subscriptions WHERE target_theme_id=?", (src_id,)).fetchall():
        sub_id, kb_id = int(row[0]), int(row[1])
        existing_tgt = conn.execute("SELECT id FROM kb_layer_subscriptions WHERE kb_id=? AND target_theme_id=?", (kb_id, tgt_id)).fetchone()
        if existing_tgt is not None:
            conn.execute("DELETE FROM kb_layer_subscriptions WHERE id=?", (sub_id,))
            counts["subscriptions_deduped"] += 1
        else:
            conn.execute("UPDATE kb_layer_subscriptions SET target_theme_id=?, updated_at=? WHERE id=?", (tgt_id, ts, sub_id))
            counts["subscriptions_migrated"] += 1

    if _table_exists(conn, "cross_layer_bridges"):
        sub_prefs: dict[int, int | None] = {
            int(r[0]): (int(r[1]) if r[1] is not None else None)
            for r in conn.execute("SELECT kb_id, preferred_kb_id FROM kb_layer_subscriptions WHERE target_theme_id=?", (tgt_id,)).fetchall()
        }
        bridge_rows = conn.execute(
            "SELECT id, source_kb_id, source_entity_id, target_theme_id, target_kb_id, resolved_target_kb_id, resolved_target_entity_id, target_norm_name, target_entity_type, bridge_kind, status FROM cross_layer_bridges WHERE target_theme_id=?",
            (src_id,),
        ).fetchall()
        for brow in bridge_rows:
            bid = str(brow["id"])
            dedup_key = brow["resolved_target_entity_id"] if brow["resolved_target_entity_id"] is not None else brow["target_norm_name"]
            dup = conn.execute(
                """
                SELECT id FROM cross_layer_bridges
                WHERE source_kb_id=? AND source_entity_id=? AND COALESCE(target_theme_id, 0)=? AND COALESCE(target_kb_id, 0)=? AND COALESCE(resolved_target_entity_id, target_norm_name)=? AND bridge_kind=?
                """,
                (int(brow["source_kb_id"]), str(brow["source_entity_id"]), tgt_id, int(brow["target_kb_id"]) if brow["target_kb_id"] is not None else 0, dedup_key, str(brow["bridge_kind"])),
            ).fetchone()
            if dup is not None:
                conn.execute("DELETE FROM cross_layer_bridges WHERE id=?", (bid,))
                counts["bridges_deduped"] += 1
                continue
            conn.execute("UPDATE cross_layer_bridges SET target_theme_id=?, updated_at=? WHERE id=?", (tgt_id, ts, bid))
            counts["bridges_migrated"] += 1
            if brow["status"] == "active":
                pref = sub_prefs.get(int(brow["source_kb_id"]))
                canon_kb = resolve_theme_canonical_kb(conn, tgt_id, preferred_kb_id=pref)
                if canon_kb != brow["resolved_target_kb_id"]:
                    moved_row = conn.execute(
                        "SELECT id, source_kb_id, source_entity_id, target_theme_id, target_kb_id, resolved_target_kb_id, resolved_target_entity_id, target_norm_name, target_entity_type, bridge_kind, status FROM cross_layer_bridges WHERE id=?",
                        (bid,),
                    ).fetchone()
                    if moved_row is not None:
                        _, staled = _retarget_bridge_to_fallback(conn, moved_row, canon_kb, ts=ts)
                        if staled:
                            counts["bridges_staled"] += 1

    if _table_exists(conn, "cross_layer_bridge_suggestions"):
        for srow in conn.execute("SELECT id, source_kb_id, source_entity_id, target_kb_id, target_entity_id, proposed_bridge_kind FROM cross_layer_bridge_suggestions WHERE target_theme_id=?", (src_id,)).fetchall():
            sid = int(srow[0])
            dup = conn.execute(
                """
                SELECT id FROM cross_layer_bridge_suggestions
                WHERE source_kb_id=? AND source_entity_id=? AND COALESCE(target_theme_id, 0)=? AND target_kb_id=? AND target_entity_id=? AND proposed_bridge_kind=?
                """,
                (int(srow[1]), str(srow[2]), tgt_id, int(srow[3]), str(srow[4]), str(srow[5])),
            ).fetchone()
            if dup is not None:
                conn.execute("DELETE FROM cross_layer_bridge_suggestions WHERE id=?", (sid,))
            else:
                conn.execute("UPDATE cross_layer_bridge_suggestions SET target_theme_id=?, updated_at=? WHERE id=?", (tgt_id, ts, sid))
                counts["suggestions_migrated"] += 1
    return counts


def on_theme_state_changed(conn: sqlite3.Connection, *, theme_id: int, new_state: str, now: float | None = None) -> dict[str, int]:
    """Mark subscriptions and bridges stale when a theme becomes empty (Section 4.2)."""
    counts = {"subscriptions_staled": 0, "bridges_staled": 0}
    if new_state != "empty":
        return counts
    ts = time.time() if now is None else float(now)
    if _table_exists(conn, "kb_layer_subscriptions"):
        cur_sub = conn.execute(
            "UPDATE kb_layer_subscriptions SET mode='stale', updated_at=? WHERE target_theme_id=? AND mode='active'",
            (ts, int(theme_id)),
        )
        counts["subscriptions_staled"] = cur_sub.rowcount if cur_sub.rowcount > 0 else 0
    if _table_exists(conn, "theme_layer_subscriptions"):
        conn.execute(
            "UPDATE theme_layer_subscriptions SET mode='stale', updated_at=? WHERE (source_theme_id=? OR target_theme_id=?) AND mode='active'",
            (ts, int(theme_id), int(theme_id)),
        )
    if _table_exists(conn, "cross_layer_bridges"):
        cur_br = conn.execute(
            "UPDATE cross_layer_bridges SET status='stale', updated_at=? WHERE target_theme_id=? AND status='active'",
            (ts, int(theme_id)),
        )
        counts["bridges_staled"] = cur_br.rowcount if cur_br.rowcount > 0 else 0
    if _table_exists(conn, "theme_layer_bridges"):
        conn.execute(
            "UPDATE theme_layer_bridges SET status='stale', updated_at=? WHERE (source_theme_id=? OR target_theme_id=?) AND status='active'",
            (ts, int(theme_id), int(theme_id)),
        )
    return counts


def on_theme_deleted_or_merged_theme_layers(
    conn: sqlite3.Connection,
    *,
    theme_id: int,
    merged_into_theme_id: int | None = None,
    now: float | None = None,
) -> dict[str, int]:
    """Cascade or re-anchor theme-level subscriptions, bridges, and KB references on theme delete or merge (v74)."""
    tid = int(theme_id)
    ts = time.time() if now is None else float(now)
    counts = {"deleted": 0, "migrated": 0}
    if merged_into_theme_id is not None:
        counts.update(on_theme_merged(conn, source_theme_id=tid, target_theme_id=int(merged_into_theme_id), now=ts))
        tgt = int(merged_into_theme_id)
        if _table_exists(conn, "theme_layer_subscriptions"):
            for r in conn.execute(f"SELECT {', '.join(_THEME_SUB_COLS)} FROM theme_layer_subscriptions WHERE source_theme_id=? OR target_theme_id=?", (tid, tid)).fetchall():
                d = _row_dict(_THEME_SUB_COLS, r)
                new_src = tgt if int(d["source_theme_id"]) == tid else int(d["source_theme_id"])
                new_tgt_th = tgt if d["target_theme_id"] is not None and int(d["target_theme_id"]) == tid else d["target_theme_id"]
                if new_tgt_th is not None and int(new_tgt_th) == new_src:
                    conn.execute("DELETE FROM theme_layer_subscriptions WHERE id=?", (int(d["id"]),))
                    continue
                if new_tgt_th is not None:
                    dup = conn.execute("SELECT id FROM theme_layer_subscriptions WHERE source_theme_id=? AND target_theme_id=? AND id != ?", (new_src, int(new_tgt_th), int(d["id"]))).fetchone()
                else:
                    dup = conn.execute("SELECT id FROM theme_layer_subscriptions WHERE source_theme_id=? AND target_kb_id=? AND id != ?", (new_src, int(d["target_kb_id"]), int(d["id"]))).fetchone()
                if dup is not None:
                    conn.execute("DELETE FROM theme_layer_subscriptions WHERE id=?", (int(d["id"]),))
                else:
                    conn.execute("UPDATE theme_layer_subscriptions SET source_theme_id=?, target_theme_id=?, updated_at=? WHERE id=?", (new_src, new_tgt_th, ts, int(d["id"])))
                    counts["migrated"] += 1
        if _table_exists(conn, "theme_layer_bridges"):
            for r in conn.execute(f"SELECT {', '.join(_THEME_BRIDGE_COLS)} FROM theme_layer_bridges WHERE source_theme_id=? OR target_theme_id=?", (tid, tid)).fetchall():
                d = _row_dict(_THEME_BRIDGE_COLS, r)
                new_src = tgt if int(d["source_theme_id"]) == tid else int(d["source_theme_id"])
                new_tgt_th = tgt if d["target_theme_id"] is not None and int(d["target_theme_id"]) == tid else d["target_theme_id"]
                if new_tgt_th is not None and int(new_tgt_th) == new_src:
                    conn.execute("DELETE FROM theme_layer_bridges WHERE id=?", (str(d["id"]),))
                    continue
                dedup_key = d["resolved_target_entity_id"] if d["resolved_target_entity_id"] is not None else d["target_norm_name"]
                dup = conn.execute(
                    "SELECT id FROM theme_layer_bridges WHERE id != ? AND source_theme_id=? AND source_norm_name=? AND COALESCE(target_theme_id, 0)=? AND COALESCE(target_kb_id, 0)=? AND COALESCE(resolved_target_entity_id, target_norm_name)=? AND bridge_kind=?",
                    (str(d["id"]), new_src, str(d["source_norm_name"]), int(new_tgt_th or 0), int(d["target_kb_id"] or 0), dedup_key, str(d["bridge_kind"])),
                ).fetchone()
                if dup is not None:
                    conn.execute("DELETE FROM theme_layer_bridges WHERE id=?", (str(d["id"]),))
                else:
                    conn.execute("UPDATE theme_layer_bridges SET source_theme_id=?, target_theme_id=?, updated_at=? WHERE id=?", (new_src, new_tgt_th, ts, str(d["id"])))
                    counts["migrated"] += 1
        return counts

    for sql, params in (
        ("DELETE FROM theme_layer_subscriptions WHERE source_theme_id=? OR target_theme_id=?", (tid, tid)),
        ("DELETE FROM theme_layer_bridges WHERE source_theme_id=? OR target_theme_id=?", (tid, tid)),
        ("DELETE FROM kb_layer_subscriptions WHERE target_theme_id=?", (tid,)),
        ("DELETE FROM cross_layer_bridge_suggestions WHERE target_theme_id=?", (tid,)),
        ("DELETE FROM cross_layer_bridges WHERE target_theme_id=?", (tid,)),
    ):
        tbl = sql.split()[2]
        if _table_exists(conn, tbl):
            cur = conn.execute(sql, params)
            counts["deleted"] += cur.rowcount if cur.rowcount > 0 else 0
    return counts


def on_kb_removed_or_archived(conn: sqlite3.Connection, *, kb_id: int, theme_id: int | None = None, now: float | None = None) -> dict[str, int]:
    """Clear pinned preferred_kb_id and themes.canonical_kb_id, stale direct-KB subscriptions, fall back via CB8, and mark unmatched bridges stale."""
    counts = {"subscriptions_unpinned": 0, "themes_unpinned": 0, "bridges_rebound": 0, "bridges_staled": 0}
    ts = time.time() if now is None else float(now)
    target_kb = int(kb_id)

    if _table_exists(conn, "kb_layer_subscriptions"):
        sql = "UPDATE kb_layer_subscriptions SET preferred_kb_id=NULL, updated_at=? WHERE preferred_kb_id=?"
        args: list[Any] = [ts, target_kb]
        if theme_id is not None:
            sql += " AND target_theme_id=?"
            args.append(int(theme_id))
        cur = conn.execute(sql, tuple(args))
        counts["subscriptions_unpinned"] = cur.rowcount if cur.rowcount > 0 else 0
        if theme_id is None and "target_kb_id" in _column_names(conn, "kb_layer_subscriptions"):
            conn.execute("UPDATE kb_layer_subscriptions SET mode='stale', updated_at=? WHERE target_kb_id=? AND mode='active'", (ts, target_kb))
    if _table_exists(conn, "theme_layer_subscriptions"):
        conn.execute("UPDATE theme_layer_subscriptions SET preferred_kb_id=NULL, updated_at=? WHERE preferred_kb_id=?", (ts, target_kb))
        if theme_id is None:
            conn.execute("UPDATE theme_layer_subscriptions SET mode='stale', updated_at=? WHERE target_kb_id=? AND mode='active'", (ts, target_kb))
    if _table_exists(conn, "theme_layer_bridges"):
        conn.execute("UPDATE theme_layer_bridges SET status='stale', updated_at=? WHERE (resolved_target_kb_id=? OR target_kb_id=?) AND status='active'", (ts, target_kb, target_kb))

    if _table_exists(conn, "themes") and "canonical_kb_id" in _column_names(conn, "themes"):
        sql = "UPDATE themes SET canonical_kb_id=NULL, updated_at=? WHERE canonical_kb_id=?"
        args = [ts, target_kb]
        if theme_id is not None:
            sql += " AND id=?"
            args.append(int(theme_id))
        cur = conn.execute(sql, tuple(args))
        counts["themes_unpinned"] = cur.rowcount if cur.rowcount > 0 else 0

    if _table_exists(conn, "cross_layer_bridges"):
        sql = "SELECT id, source_kb_id, source_entity_id, target_theme_id, target_kb_id, resolved_target_kb_id, resolved_target_entity_id, target_norm_name, target_entity_type, bridge_kind, status FROM cross_layer_bridges WHERE (resolved_target_kb_id=? OR target_kb_id=?) AND status='active'"
        args = [target_kb, target_kb]
        if theme_id is not None:
            sql += " AND target_theme_id=?"
            args.append(int(theme_id))
        rows = conn.execute(sql, tuple(args)).fetchall()
        for brow in rows:
            if brow["target_theme_id"] is None:
                fallback_kb = None
            else:
                sub = get_subscription(conn, int(brow["source_kb_id"]), int(brow["target_theme_id"]))
                pref = sub["preferred_kb_id"] if sub is not None else None
                fallback_kb = resolve_theme_canonical_kb(conn, int(brow["target_theme_id"]), preferred_kb_id=pref)
                if fallback_kb == target_kb:
                    fallback_kb = None
            rebound, staled = _retarget_bridge_to_fallback(conn, brow, fallback_kb, ts=ts)
            if rebound:
                counts["bridges_rebound"] += 1
            if staled:
                counts["bridges_staled"] += 1
    return counts


def on_worldview_changed(conn: sqlite3.Connection, *, kb_id: int | None = None, theme_id: int | None = None, now: float | None = None) -> dict[str, int]:
    """Re-validate theme and direct-KB bridges against check_bridge_worldview and mark violating rows rejected (Section 4.2).

    The source worldview is the effective worldview of the source entity, and the target worldview is the knowledge type of the target theme or ``direct_target_worldview``. A bridge whose target theme or target knowledge base does not exist is rejected. A bridge whose source entity or personal target entity is not judged cannot be validated: it does not change, and it is counted in ``bridges_unjudged`` (rule U10).
    """
    counts = {"bridges_rejected": 0, "bridges_unjudged": 0}
    if not _table_exists(conn, "cross_layer_bridges"):
        return counts
    ts = time.time() if now is None else float(now)
    sql = "SELECT id, source_kb_id, source_entity_id, target_theme_id, target_kb_id, resolved_target_entity_id, bridge_kind FROM cross_layer_bridges WHERE status != 'rejected'"
    args: list[Any] = []
    if kb_id is not None:
        sql += " AND (source_kb_id=? OR target_kb_id=? OR resolved_target_kb_id=?)"
        args.extend((int(kb_id), int(kb_id), int(kb_id)))
    if theme_id is not None:
        sql += " AND target_theme_id=?"
        args.append(int(theme_id))

    for row in conn.execute(sql, tuple(args)).fetchall():
        bid = str(row["id"])
        target_missing = False
        target_wv: str | None = None
        if row["target_theme_id"] is not None:
            theme = resolve_active_theme(conn, int(row["target_theme_id"]))
            if theme is None:
                target_missing = True
            else:
                target_wv = str(theme["knowledge_type"])
        elif row["target_kb_id"] is not None:
            if conn.execute("SELECT 1 FROM knowledge_bases WHERE id=?", (int(row["target_kb_id"]),)).fetchone() is None:
                target_missing = True
            else:
                target_wv = direct_target_worldview(conn, int(row["target_kb_id"]), row["resolved_target_entity_id"])
        else:
            target_missing = True
        if target_missing:
            conn.execute("UPDATE cross_layer_bridges SET status='rejected', updated_at=? WHERE id=?", (ts, bid))
            counts["bridges_rejected"] += 1
            continue
        source_wv = entity_effective_worldview(conn, int(row["source_kb_id"]), str(row["source_entity_id"]))
        if source_wv is None or target_wv is None:
            counts["bridges_unjudged"] += 1
            continue
        try:
            check_bridge_worldview(source_wv, target_wv, str(row["bridge_kind"]))
        except BridgeWorldviewError:
            conn.execute("UPDATE cross_layer_bridges SET status='rejected', updated_at=? WHERE id=?", (ts, bid))
            counts["bridges_rejected"] += 1
    return counts


def get_suggestion(conn: sqlite3.Connection, suggestion_id: int, *, source_kb_id: int | None = None) -> dict[str, Any] | None:
    """Return one bridge suggestion by ID."""
    sql = f"SELECT {', '.join(_SUGGESTION_COLS)} FROM cross_layer_bridge_suggestions WHERE id=?"
    args: list[Any] = [int(suggestion_id)]
    if source_kb_id is not None:
        sql += " AND source_kb_id=?"
        args.append(int(source_kb_id))
    row = conn.execute(sql, tuple(args)).fetchone()
    return None if row is None else _row_dict(_SUGGESTION_COLS, row)


def list_suggestions(conn: sqlite3.Connection, source_kb_id: int, *, status: str | None = "pending", limit: int = 100) -> list[dict[str, Any]]:
    """List cross-layer bridge suggestions for source_kb_id ordered by score descending."""
    if status is not None and status not in SUGGESTION_STATUSES:
        raise LayerBridgeError("invalid_suggestion_status", status_code=422, details={"status": status})
    sql = f"SELECT {', '.join(_SUGGESTION_COLS)} FROM cross_layer_bridge_suggestions WHERE source_kb_id=?"
    args: list[Any] = [int(source_kb_id)]
    if status is not None:
        sql += " AND status=?"
        args.append(status)
    sql += " ORDER BY score DESC, id ASC LIMIT ?"
    args.append(max(1, int(limit)))
    return [_row_dict(_SUGGESTION_COLS, r) for r in conn.execute(sql, tuple(args)).fetchall()]


def upsert_suggestion(
    conn: sqlite3.Connection,
    *,
    source_kb_id: int,
    source_entity_id: str,
    source_document_id: str | None,
    target_theme_id: int | None = None,
    target_kb_id: int,
    target_entity_id: str,
    target_norm_name: str,
    target_entity_type: str,
    proposed_bridge_kind: str | BridgeKind,
    score: float,
    status: str = "pending",
    now: float | None = None,
) -> dict[str, Any]:
    """Insert or update a post-ingest deterministic bridge suggestion for a theme or direct-KB target."""
    if status not in SUGGESTION_STATUSES:
        raise LayerBridgeError("invalid_suggestion_status", status_code=422, details={"status": status})
    sc = float(score)
    if not 0.0 <= sc <= 1.0:
        raise LayerBridgeError("invalid_suggestion_score", status_code=422, details={"score": sc})
    kind = parse_bridge_kind(proposed_bridge_kind)
    norm_name = normalize_name(target_norm_name) or target_norm_name.strip().casefold()
    ts = time.time() if now is None else float(now)
    theme_val = int(target_theme_id) if target_theme_id is not None else None
    tkb_val = int(target_kb_id)

    existing = conn.execute(
        """
        SELECT id, status FROM cross_layer_bridge_suggestions
        WHERE source_kb_id=? AND source_entity_id=? AND COALESCE(target_theme_id, 0)=? AND target_kb_id=? AND target_entity_id=? AND proposed_bridge_kind=?
        """,
        (int(source_kb_id), source_entity_id, theme_val or 0, tkb_val, target_entity_id, kind.value),
    ).fetchone()
    if existing is not None:
        sid = int(existing[0])
        conn.execute(
            """
            UPDATE cross_layer_bridge_suggestions
            SET source_document_id=COALESCE(?, source_document_id),
                target_kb_id=?,
                target_norm_name=?,
                target_entity_type=?,
                score=?,
                updated_at=?
            WHERE id=?
            """,
            (source_document_id, tkb_val, norm_name, target_entity_type, sc, ts, sid),
        )
        out = get_suggestion(conn, sid)
        assert out is not None
        return out

    cur = conn.execute(
        """
        INSERT INTO cross_layer_bridge_suggestions (
            source_kb_id, source_entity_id, source_document_id, target_theme_id, target_kb_id,
            target_entity_id, target_norm_name, target_entity_type, proposed_bridge_kind,
            score, status, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (int(source_kb_id), source_entity_id, source_document_id, theme_val, tkb_val, target_entity_id, norm_name, target_entity_type, kind.value, sc, status, ts, ts),
    )
    assert cur.lastrowid is not None
    out = get_suggestion(conn, int(cur.lastrowid))
    assert out is not None
    return out


record_bridge_suggestion = upsert_suggestion


def update_suggestion_status(conn: sqlite3.Connection, suggestion_id: int, *, status: str, source_kb_id: int | None = None, now: float | None = None) -> dict[str, Any] | None:
    """Update status of a bridge suggestion."""
    if status not in SUGGESTION_STATUSES:
        raise LayerBridgeError("invalid_suggestion_status", status_code=422, details={"status": status})
    ts = time.time() if now is None else float(now)
    sql = "UPDATE cross_layer_bridge_suggestions SET status=?, updated_at=? WHERE id=?"
    args: list[Any] = [status, ts, int(suggestion_id)]
    if source_kb_id is not None:
        sql += " AND source_kb_id=?"
        args.append(int(source_kb_id))
    cur = conn.execute(sql, tuple(args))
    if cur.rowcount <= 0:
        return None
    return get_suggestion(conn, int(suggestion_id), source_kb_id=source_kb_id)


def accept_suggestion(
    conn: sqlite3.Connection,
    suggestion_id: int,
    *,
    source_kb_id: int,
    subscribe: bool = True,
    actor_account_id: int | None = None,
    now: float | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Accept a pending theme or direct-KB suggestion, optionally subscribing to its target, and create the bridge."""
    sug = get_suggestion(conn, int(suggestion_id), source_kb_id=int(source_kb_id))
    if sug is None:
        raise LayerBridgeError("suggestion_not_found", status_code=404, details={"suggestion_id": int(suggestion_id)})
    ts = time.time() if now is None else float(now)

    if sug["target_theme_id"] is None:
        target_kb_id = int(sug["target_kb_id"])
        trow = conn.execute("SELECT id, state FROM knowledge_bases WHERE id=?", (target_kb_id,)).fetchone()
        if trow is None or str(trow[1] or "active") != "active":
            raise LayerBridgeError("target_kb_not_active", status_code=422, details={"target_kb_id": target_kb_id})
        if subscribe and get_subscription(conn, int(source_kb_id), target_kb_id=target_kb_id) is None:
            create_subscription(
                conn,
                kb_id=int(source_kb_id),
                target_kb_id=target_kb_id,
                created_by_account_id=actor_account_id,
                now=ts,
            )
        bridge = upsert_bridge(
            conn,
            source_kb_id=int(source_kb_id),
            source_entity_id=str(sug["source_entity_id"]),
            source_document_id=sug["source_document_id"],
            target_theme_id=None,
            target_kb_id=target_kb_id,
            resolved_target_kb_id=target_kb_id,
            resolved_target_entity_id=str(sug["target_entity_id"]),
            target_norm_name=str(sug["target_norm_name"]),
            target_entity_type=str(sug["target_entity_type"]),
            bridge_kind=str(sug["proposed_bridge_kind"]),
            origin="suggestion_accepted",
            status="active",
            confidence=float(sug["score"]),
            now=ts,
        )
        updated_sug = update_suggestion_status(conn, int(suggestion_id), status="accepted", source_kb_id=int(source_kb_id), now=ts)
        assert updated_sug is not None
        return updated_sug, bridge

    theme = resolve_active_theme(conn, int(sug["target_theme_id"]))
    if theme is None or theme["state"] != "active":
        raise LayerBridgeError("theme_not_active", status_code=422, details={"target_theme_id": int(sug["target_theme_id"])})

    if subscribe and get_subscription(conn, int(source_kb_id), theme["id"]) is None:
        create_subscription(
            conn,
            kb_id=int(source_kb_id),
            target_theme_id=theme["id"],
            created_by_account_id=actor_account_id,
            now=ts,
        )

    canon_kb = resolve_theme_canonical_kb(conn, theme["id"])
    target_kb_id = canon_kb if canon_kb is not None else int(sug["target_kb_id"])
    target_entity_id = str(sug["target_entity_id"])
    if canon_kb is not None and canon_kb != int(sug["target_kb_id"]):
        rebound = _find_norm_name_entity_in_kb(conn, canon_kb, str(sug["target_norm_name"]), preferred_type=str(sug["target_entity_type"]))
        if rebound is not None:
            target_entity_id = rebound
        else:
            target_kb_id = int(sug["target_kb_id"])

    bridge = upsert_bridge(
        conn,
        source_kb_id=int(source_kb_id),
        source_entity_id=str(sug["source_entity_id"]),
        source_document_id=sug["source_document_id"],
        target_theme_id=theme["id"],
        resolved_target_kb_id=target_kb_id,
        resolved_target_entity_id=target_entity_id,
        target_norm_name=str(sug["target_norm_name"]),
        target_entity_type=str(sug["target_entity_type"]),
        bridge_kind=str(sug["proposed_bridge_kind"]),
        origin="suggestion_accepted",
        status="active",
        confidence=float(sug["score"]),
        now=ts,
    )
    updated_sug = update_suggestion_status(conn, int(suggestion_id), status="accepted", source_kb_id=int(source_kb_id), now=ts)
    assert updated_sug is not None
    return updated_sug, bridge


accept_bridge_suggestion = accept_suggestion


def dismiss_suggestion(conn: sqlite3.Connection, suggestion_id: int, *, source_kb_id: int, now: float | None = None) -> dict[str, Any] | None:
    """Dismiss a pending bridge suggestion."""
    return update_suggestion_status(conn, int(suggestion_id), status="dismissed", source_kb_id=int(source_kb_id), now=now)


def _hidden_doc_ids_for_kb(conn: sqlite3.Connection, kb_id: int, include_hidden: bool) -> set[str]:
    if include_hidden:
        return set()
    return dbm.hidden_document_ids(conn, kb_id=int(kb_id)) | dbm.pending_document_ids(conn, kb_id=int(kb_id))


def _entity_visible(sources_raw: Any, hidden_docs: set[str]) -> bool:
    if not hidden_docs:
        return True
    sources = _loads_list(sources_raw)
    return not sources or any(str(src) not in hidden_docs for src in sources)


def _is_eligible_auto_norm(norm_name: str) -> bool:
    """Apply minimum length and non-numeric guards for automatic global real-knowledge matching (CB7)."""
    s = normalize_name(str(norm_name or ""))
    if not s or _NUM_ONLY_RE.fullmatch(s) or not any(ch.isalnum() for ch in s):
        return False
    if s.isascii():
        return len(s) >= 3
    return len(s) >= 2


def make_auto_bridge_id(source_kb_id: int, source_entity_id: str, target_kb_id: int, target_entity_id: str) -> str:
    """Build deterministic virtual bridge ID for Tier 1 global real auto-reference."""
    return f"auto:{int(source_kb_id)}:{quote(str(source_entity_id), safe='-_.~')}:{int(target_kb_id)}:{quote(str(target_entity_id), safe='-_.~')}"


def make_theme_inherited_bridge_id(source_kind_tag: str, source_theme_id: int, ref_bridge_id: str, source_entity_id: str) -> str:
    """Build deterministic virtual bridge ID for Tier 2 theme-inherited projection."""
    tag = "t" if source_kind_tag == "t" else "s"
    return f"thbr:{tag}:{int(source_theme_id)}:{quote(str(ref_bridge_id), safe='-_.~')}:{quote(str(source_entity_id), safe='-_.~')}"


def parse_virtual_bridge_id(bridge_id: str) -> dict[str, Any] | None:
    """Decode virtual bridge IDs (auto:... or thbr:...) for opt-out rejection tombstones."""
    raw = str(bridge_id or "").strip()
    parts = raw.split(":")
    if len(parts) == 5 and parts[0] == "auto":
        try:
            src_kb = int(parts[1])
            tgt_kb = int(parts[3])
        except ValueError:
            return None
        return {
            "kind": "auto",
            "source_kb_id": src_kb,
            "source_entity_id": unquote(parts[2]),
            "target_kb_id": tgt_kb,
            "target_entity_id": unquote(parts[4]),
        }
    if len(parts) == 5 and parts[0] == "thbr" and parts[1] in ("t", "s"):
        try:
            src_theme_id = int(parts[2])
        except ValueError:
            return None
        return {
            "kind": "theme_inherited",
            "source_tag": parts[1],
            "source_theme_id": src_theme_id,
            "ref_bridge_id": unquote(parts[3]),
            "source_entity_id": unquote(parts[4]),
        }
    return None


# --- Tier 2 theme-level subscriptions & bridges (zero row duplication across member KBs) --------------------------

def list_theme_subscriptions(conn: sqlite3.Connection, source_theme_id: int, *, mode: str | None = None) -> list[dict[str, Any]]:
    if not _table_exists(conn, "theme_layer_subscriptions"):
        return []
    sql = f"SELECT {', '.join(_THEME_SUB_COLS)} FROM theme_layer_subscriptions WHERE source_theme_id=?"
    args: list[Any] = [int(source_theme_id)]
    if mode is not None:
        sql += " AND mode=?"
        args.append(mode)
    sql += " ORDER BY created_at ASC, id ASC"
    return [_row_dict(_THEME_SUB_COLS, r) for r in conn.execute(sql, tuple(args)).fetchall()]


def get_theme_subscription(conn: sqlite3.Connection, source_theme_id: int, *, target_theme_id: int | None = None, target_kb_id: int | None = None) -> dict[str, Any] | None:
    if not _table_exists(conn, "theme_layer_subscriptions"):
        return None
    if target_theme_id is not None:
        row = conn.execute(
            f"SELECT {', '.join(_THEME_SUB_COLS)} FROM theme_layer_subscriptions WHERE source_theme_id=? AND target_theme_id=?",
            (int(source_theme_id), int(target_theme_id)),
        ).fetchone()
        return _row_dict(_THEME_SUB_COLS, row) if row is not None else None
    if target_kb_id is not None:
        row = conn.execute(
            f"SELECT {', '.join(_THEME_SUB_COLS)} FROM theme_layer_subscriptions WHERE source_theme_id=? AND target_kb_id=?",
            (int(source_theme_id), int(target_kb_id)),
        ).fetchone()
        return _row_dict(_THEME_SUB_COLS, row) if row is not None else None
    return None


def create_theme_subscription(
    conn: sqlite3.Connection,
    *,
    source_theme_id: int,
    target_theme_id: int | None = None,
    target_kb_id: int | None = None,
    preferred_kb_id: int | None = None,
    mode: str = "active",
    auto_ground_ingest: bool = True,
    created_by_account_id: int | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    if mode not in ("active", "paused"):
        raise LayerBridgeError("invalid_subscription_mode", status_code=422, details={"mode": mode})
    if (target_theme_id is None) == (target_kb_id is None):
        raise LayerBridgeError("invalid_subscription_target", status_code=422, message="Provide exactly one of target_theme_id or target_kb_id")
    src_theme = resolve_active_theme(conn, int(source_theme_id))
    if src_theme is None:
        raise LayerBridgeError("theme_not_found", status_code=404, details={"source_theme_id": int(source_theme_id)})
    src_tid = int(src_theme["id"])
    ts = time.time() if now is None else float(now)

    if target_kb_id is not None:
        tkb_id = int(target_kb_id)
        trow = conn.execute("SELECT id, state, is_personal FROM knowledge_bases WHERE id=?", (tkb_id,)).fetchone()
        if trow is None:
            raise LayerBridgeError("kb_not_found", status_code=404, details={"target_kb_id": tkb_id})
        if str(trow[1] or "active") != "active":
            raise LayerBridgeError("kb_not_active", status_code=422, details={"target_kb_id": tkb_id})
        if int(trow[2] or 0) == 1:
            raise LayerBridgeError("kb_capability_required", status_code=403, message="A shared theme cannot subscribe to a personal KB")
        existing = get_theme_subscription(conn, src_tid, target_kb_id=tkb_id)
        if existing is None:
            conn.execute(
                "INSERT INTO theme_layer_subscriptions (source_theme_id, target_theme_id, target_kb_id, preferred_kb_id, mode, auto_ground_ingest, created_by_account_id, created_at, updated_at) VALUES (?, NULL, ?, NULL, ?, ?, ?, ?, ?)",
                (src_tid, tkb_id, mode, 1 if auto_ground_ingest else 0, created_by_account_id, ts, ts),
            )
        else:
            conn.execute(
                "UPDATE theme_layer_subscriptions SET mode=?, auto_ground_ingest=?, updated_at=? WHERE id=?",
                (mode, 1 if auto_ground_ingest else 0, ts, int(existing["id"])),
            )
        out = get_theme_subscription(conn, src_tid, target_kb_id=tkb_id)
        assert out is not None
        return out

    assert target_theme_id is not None
    tgt_theme = resolve_active_theme(conn, int(target_theme_id))
    if tgt_theme is None:
        raise LayerBridgeError("theme_not_found", status_code=404, details={"target_theme_id": int(target_theme_id)})
    if int(tgt_theme["id"]) == src_tid:
        raise LayerBridgeError("self_layer_subscription", status_code=422, message="A theme cannot subscribe to itself")
    existing = get_theme_subscription(conn, src_tid, target_theme_id=int(tgt_theme["id"]))
    if existing is None:
        conn.execute(
            "INSERT INTO theme_layer_subscriptions (source_theme_id, target_theme_id, target_kb_id, preferred_kb_id, mode, auto_ground_ingest, created_by_account_id, created_at, updated_at) VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?)",
            (src_tid, int(tgt_theme["id"]), preferred_kb_id, mode, 1 if auto_ground_ingest else 0, created_by_account_id, ts, ts),
        )
    else:
        conn.execute(
            "UPDATE theme_layer_subscriptions SET preferred_kb_id=?, mode=?, auto_ground_ingest=?, updated_at=? WHERE id=?",
            (preferred_kb_id, mode, 1 if auto_ground_ingest else 0, ts, int(existing["id"])),
        )
    out = get_theme_subscription(conn, src_tid, target_theme_id=int(tgt_theme["id"]))
    assert out is not None
    return out


def delete_theme_subscription(conn: sqlite3.Connection, source_theme_id: int, *, target_theme_id: int | None = None, target_kb_id: int | None = None, purge_bridges: bool = False, now: float | None = None) -> bool:
    if not _table_exists(conn, "theme_layer_subscriptions"):
        return False
    ts = time.time() if now is None else float(now)
    if target_kb_id is not None:
        cur = conn.execute("DELETE FROM theme_layer_subscriptions WHERE source_theme_id=? AND target_kb_id=?", (int(source_theme_id), int(target_kb_id)))
        if _table_exists(conn, "theme_layer_bridges"):
            if purge_bridges:
                conn.execute("DELETE FROM theme_layer_bridges WHERE source_theme_id=? AND target_theme_id IS NULL AND target_kb_id=?", (int(source_theme_id), int(target_kb_id)))
            else:
                conn.execute("UPDATE theme_layer_bridges SET status='stale', updated_at=? WHERE source_theme_id=? AND target_theme_id IS NULL AND target_kb_id=? AND status='active'", (ts, int(source_theme_id), int(target_kb_id)))
        return cur.rowcount > 0
    if target_theme_id is not None:
        cur = conn.execute("DELETE FROM theme_layer_subscriptions WHERE source_theme_id=? AND target_theme_id=?", (int(source_theme_id), int(target_theme_id)))
        if _table_exists(conn, "theme_layer_bridges"):
            if purge_bridges:
                conn.execute("DELETE FROM theme_layer_bridges WHERE source_theme_id=? AND target_theme_id=?", (int(source_theme_id), int(target_theme_id)))
            else:
                conn.execute("UPDATE theme_layer_bridges SET status='stale', updated_at=? WHERE source_theme_id=? AND target_theme_id=? AND status='active'", (ts, int(source_theme_id), int(target_theme_id)))
        return cur.rowcount > 0
    return False


def get_theme_bridge(conn: sqlite3.Connection, bridge_id: str) -> dict[str, Any] | None:
    if not _table_exists(conn, "theme_layer_bridges"):
        return None
    row = conn.execute(f"SELECT {', '.join(_THEME_BRIDGE_COLS)} FROM theme_layer_bridges WHERE id=?", (bridge_id,)).fetchone()
    return _row_dict(_THEME_BRIDGE_COLS, row) if row is not None else None


def list_theme_bridges(conn: sqlite3.Connection, *, source_theme_id: int | None = None, status: str | None = "active") -> list[dict[str, Any]]:
    if not _table_exists(conn, "theme_layer_bridges"):
        return []
    sql = f"SELECT {', '.join(_THEME_BRIDGE_COLS)} FROM theme_layer_bridges WHERE 1=1"
    args: list[Any] = []
    if source_theme_id is not None:
        sql += " AND source_theme_id=?"
        args.append(int(source_theme_id))
    if status is not None:
        sql += " AND status=?"
        args.append(status)
    sql += " ORDER BY created_at DESC, id ASC"
    return [_row_dict(_THEME_BRIDGE_COLS, r) for r in conn.execute(sql, tuple(args)).fetchall()]


def upsert_theme_bridge(
    conn: sqlite3.Connection,
    *,
    source_theme_id: int,
    source_norm_name: str,
    source_entity_type: str = "",
    target_theme_id: int | None = None,
    target_kb_id: int | None = None,
    resolved_target_kb_id: int | None = None,
    resolved_target_entity_id: str | None = None,
    target_norm_name: str,
    target_entity_type: str,
    bridge_kind: str | BridgeKind,
    origin: str = "manual",
    status: str = "active",
    confidence: float = 1.0,
    rationale: str = "",
    now: float | None = None,
) -> dict[str, Any]:
    """Insert or update 1 theme-level bridge row (zero row duplication across member KBs).

    The source worldview is the knowledge type of the source theme: a theme bridge has no source entity, and it applies to each member knowledge base of the theme. The target worldview is the knowledge type of the target theme or of the shared target knowledge base.
    """
    from ..collaboration import worldview

    if origin not in BRIDGE_ORIGINS:
        raise LayerBridgeError("invalid_bridge_origin", status_code=422, details={"origin": origin})
    if status not in BRIDGE_STATUSES:
        raise LayerBridgeError("invalid_bridge_status", status_code=422, details={"status": status})
    conf = float(confidence)
    if not 0.0 <= conf <= 1.0:
        raise LayerBridgeError("invalid_bridge_confidence", status_code=422, details={"confidence": conf})

    src_theme = resolve_active_theme(conn, int(source_theme_id))
    if src_theme is None:
        raise LayerBridgeError("theme_not_found", status_code=404, details={"source_theme_id": int(source_theme_id)})
    src_tid = int(src_theme["id"])
    src_wv = str(src_theme["knowledge_type"])
    kind = parse_bridge_kind(bridge_kind)

    if target_theme_id is None and target_kb_id is None and resolved_target_kb_id is not None:
        target_kb_id = int(resolved_target_kb_id)
    if target_theme_id is None and target_kb_id is None:
        raise LayerBridgeError("invalid_bridge_target", status_code=422, message="Either target_theme_id or target_kb_id is required")

    resolved_tgt_tid: int | None = None
    stored_tgt_kb_id: int | None = None
    eff_tgt_kb_id: int | None = int(resolved_target_kb_id) if resolved_target_kb_id is not None else None

    if target_theme_id is not None:
        tgt_theme = resolve_active_theme(conn, int(target_theme_id))
        if tgt_theme is None:
            raise LayerBridgeError("theme_not_found", status_code=404, details={"target_theme_id": int(target_theme_id)})
        resolved_tgt_tid = int(tgt_theme["id"])
        check_bridge_worldview(src_wv, str(tgt_theme["knowledge_type"]), kind)
        if eff_tgt_kb_id is None and tgt_theme["state"] == "active":
            eff_tgt_kb_id = resolve_theme_canonical_kb(conn, resolved_tgt_tid)
        if target_kb_id is not None:
            stored_tgt_kb_id = int(target_kb_id)
    else:
        assert target_kb_id is not None
        tkb_id = int(target_kb_id)
        trow = conn.execute("SELECT id, is_personal FROM knowledge_bases WHERE id=?", (tkb_id,)).fetchone()
        if trow is None:
            raise LayerBridgeError("target_kb_not_found", status_code=404, details={"target_kb_id": tkb_id})
        if int(trow[1] or 0) == 1:
            raise LayerBridgeError("kb_capability_required", status_code=403, message="A shared theme bridge cannot target a private personal KB")
        # A shared knowledge base always has a knowledge type; ``kb_knowledge_type`` raises ``ValueError`` for a stored value that is not valid.
        target_wv = worldview.kb_knowledge_type(conn, tkb_id)
        assert target_wv is not None
        check_bridge_worldview(src_wv, target_wv, kind)
        stored_tgt_kb_id = tkb_id
        if eff_tgt_kb_id is None:
            eff_tgt_kb_id = tkb_id

    s_norm = normalize_name(source_norm_name) or source_norm_name.strip().casefold()
    t_norm = normalize_name(target_norm_name) or target_norm_name.strip().casefold()
    dedup_key = resolved_target_entity_id if resolved_target_entity_id is not None else t_norm
    ts = time.time() if now is None else float(now)

    existing = conn.execute(
        "SELECT id FROM theme_layer_bridges WHERE source_theme_id=? AND source_norm_name=? AND COALESCE(target_theme_id, 0)=? AND COALESCE(target_kb_id, 0)=? AND COALESCE(resolved_target_entity_id, target_norm_name)=? AND bridge_kind=?",
        (src_tid, s_norm, resolved_tgt_tid or 0, stored_tgt_kb_id or 0, dedup_key, kind.value),
    ).fetchone()
    if existing is not None:
        eid = str(existing[0])
        conn.execute(
            "UPDATE theme_layer_bridges SET source_entity_type=?, resolved_target_kb_id=?, resolved_target_entity_id=?, target_norm_name=?, target_entity_type=?, origin=?, status=?, confidence=?, rationale=?, updated_at=? WHERE id=?",
            (source_entity_type, eff_tgt_kb_id, resolved_target_entity_id, t_norm, target_entity_type, origin, status, conf, rationale, ts, eid),
        )
        out = get_theme_bridge(conn, eid)
        assert out is not None
        return out

    new_id = f"tbr_{uuid.uuid4().hex[:12]}"
    conn.execute(
        "INSERT INTO theme_layer_bridges (id, source_theme_id, source_norm_name, source_entity_type, target_theme_id, target_kb_id, resolved_target_kb_id, resolved_target_entity_id, target_norm_name, target_entity_type, bridge_kind, origin, status, confidence, rationale, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (new_id, src_tid, s_norm, source_entity_type, resolved_tgt_tid, stored_tgt_kb_id, eff_tgt_kb_id, resolved_target_entity_id, t_norm, target_entity_type, kind.value, origin, status, conf, rationale, ts, ts),
    )
    out = get_theme_bridge(conn, new_id)
    assert out is not None
    return out


def reject_virtual_bridge(
    conn: sqlite3.Connection,
    *,
    source_kb_id: int,
    bridge_id: str,
    rationale: str = "",
    now: float | None = None,
) -> dict[str, Any] | None:
    """Persist a single status='rejected' opt-out tombstone in cross_layer_bridges for a virtual auto or theme-inherited bridge."""
    parsed = parse_virtual_bridge_id(bridge_id)
    if parsed is None:
        return None
    if parsed["kind"] == "auto":
        if int(parsed["source_kb_id"]) != int(source_kb_id):
            return None
        src_eid = str(parsed["source_entity_id"])
        tgt_kb_id = int(parsed["target_kb_id"])
        tgt_eid = str(parsed["target_entity_id"])
        trow = conn.execute("SELECT name, norm_name, type FROM entities WHERE id=? AND kb_id=?", (tgt_eid, tgt_kb_id)).fetchone()
        t_norm = str(trow[1] or normalize_name(str(trow[0])) or tgt_eid) if trow is not None else tgt_eid
        t_type = str(trow[2] or "Concept") if trow is not None else "Concept"
        return upsert_bridge(
            conn,
            source_kb_id=int(source_kb_id),
            source_entity_id=src_eid,
            target_theme_id=None,
            target_kb_id=tgt_kb_id,
            resolved_target_kb_id=tgt_kb_id,
            resolved_target_entity_id=tgt_eid,
            target_norm_name=t_norm,
            target_entity_type=t_type,
            bridge_kind=BridgeKind.BASED_ON_REAL,
            origin="manual",
            status="rejected",
            confidence=1.0,
            rationale=rationale,
            now=now,
        )

    src_eid = str(parsed["source_entity_id"])
    ref_id = str(parsed["ref_bridge_id"])
    if parsed["source_tag"] == "t":
        ref_row = get_theme_bridge(conn, ref_id)
    else:
        ref_row = get_bridge(conn, ref_id)
    if ref_row is None:
        return None
    return upsert_bridge(
        conn,
        source_kb_id=int(source_kb_id),
        source_entity_id=src_eid,
        target_theme_id=int(ref_row["target_theme_id"]) if ref_row.get("target_theme_id") is not None else None,
        target_kb_id=int(ref_row["target_kb_id"]) if ref_row.get("target_kb_id") is not None else None,
        resolved_target_kb_id=int(ref_row["resolved_target_kb_id"]) if ref_row.get("resolved_target_kb_id") is not None else None,
        resolved_target_entity_id=str(ref_row["resolved_target_entity_id"]) if ref_row.get("resolved_target_entity_id") else None,
        target_norm_name=str(ref_row["target_norm_name"]),
        target_entity_type=str(ref_row["target_entity_type"]),
        bridge_kind=str(ref_row["bridge_kind"]),
        origin="manual",
        status="rejected",
        confidence=float(ref_row.get("confidence") or 1.0),
        rationale=rationale,
        now=now,
    )


def list_virtual_bridges_for_kb(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    visible_source_entity_ids: set[str] | None = None,
    include_hidden: bool = False,
    viewer_account_id: int | None = None,
) -> list[dict[str, Any]]:
    """Compute Tier 2 (theme-inherited) and Tier 1 (global public real auto-reference) virtual bridges for kb_id with zero DB row duplication.

    The source worldview of each virtual bridge is the effective worldview of its source entity (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 12, rule U9). An entity that is not judged (in a personal knowledge base) gets no virtual bridge (rule U10). Tier 1 applies to each ``fictional`` entity, in a personal or a shared knowledge base.
    """
    from ..collaboration import worldview

    del viewer_account_id
    if not _table_exists(conn, "entities") or not _table_exists(conn, "knowledge_bases"):
        return []
    kb_row = conn.execute("SELECT id, is_personal, state FROM knowledge_bases WHERE id=?", (int(kb_id),)).fetchone()
    if kb_row is None or str(kb_row[2] or "active") != "active":
        return []
    src_is_personal = int(kb_row[1] or 0) == 1
    src_kb_type = layer_kb_worldview(conn, int(kb_id))

    hidden_src_docs = _hidden_doc_ids_for_kb(conn, int(kb_id), include_hidden)
    local_entities: list[dict[str, Any]] = []
    norm_to_local_ents: dict[str, list[dict[str, Any]]] = {}
    for er in conn.execute("SELECT id, type, name, norm_name, aliases, sources, worldview FROM entities WHERE kb_id=? ORDER BY id ASC", (int(kb_id),)).fetchall():
        eid = str(er[0])
        if visible_source_entity_ids is not None and eid not in visible_source_entity_ids:
            continue
        if not include_hidden and not _entity_visible(er[5], hidden_src_docs):
            continue
        aliases = [str(a) for a in _loads_list(er[4]) if str(a).strip()]
        seen_n: set[str] = set()
        norms: list[str] = []
        for raw_n in [str(er[3] or ""), str(er[2] or ""), *aliases]:
            nv = normalize_name(raw_n)
            if nv and nv not in seen_n:
                seen_n.add(nv)
                norms.append(nv)
        if not norms:
            continue
        ent_wv = worldview.effective_unit_worldview(src_kb_type, er[6])
        if ent_wv is None:
            continue
        ent_info = {"id": eid, "type": str(er[1] or "Concept"), "name": str(er[2] or eid), "norm_name": norms[0], "norms": norms, "worldview": ent_wv}
        local_entities.append(ent_info)
        for nv in norms:
            norm_to_local_ents.setdefault(nv, []).append(ent_info)

    if not local_entities:
        return []

    explicit_targets: set[tuple[str, int, str]] = set()
    rejected_targets: set[tuple[str, int, str]] = set()
    rejected_norms: set[tuple[str, int, str]] = set()
    active_based_on_real_norms: set[tuple[str, str]] = set()
    if _table_exists(conn, "cross_layer_bridges"):
        for r in conn.execute(
            "SELECT source_entity_id, target_kb_id, resolved_target_kb_id, resolved_target_entity_id, target_norm_name, bridge_kind, status FROM cross_layer_bridges WHERE source_kb_id=?",
            (int(kb_id),),
        ).fetchall():
            seid = str(r[0])
            tkb = int(r[2]) if r[2] is not None else (int(r[1]) if r[1] is not None else 0)
            teid = str(r[3] or "")
            tnorm = str(r[4] or "")
            bkind = str(r[5] or "")
            st = str(r[6] or "")
            if st == "rejected":
                if tkb and teid:
                    rejected_targets.add((seid, tkb, teid))
                if tkb and tnorm:
                    rejected_norms.add((seid, tkb, tnorm))
            elif st == "active":
                if tkb and teid:
                    explicit_targets.add((seid, tkb, teid))
                if bkind == BridgeKind.BASED_ON_REAL.value and tnorm:
                    active_based_on_real_norms.add((seid, tnorm))

    out: list[dict[str, Any]] = []
    emitted_keys: set[tuple[str, int, str, str]] = set()
    covered_real_norms: set[tuple[str, str]] = set(active_based_on_real_norms)
    hidden_cache: dict[int, set[str]] = {}
    resolutions: dict[int, CanonicalThemeResolution] = {}
    kb_wv_cache: dict[int, tuple[Worldview | None, bool, bool]] = {}

    def _kb_state(tkb_id: int) -> tuple[Worldview | None, bool, bool]:
        """Return (knowledge type, active, personal) of a target knowledge base. The knowledge type is ``None`` for a personal or a missing knowledge base."""
        if tkb_id not in kb_wv_cache:
            kr = conn.execute("SELECT state, is_personal FROM knowledge_bases WHERE id=?", (tkb_id,)).fetchone()
            if kr is None or str(kr[0] or "active") != "active":
                kb_wv_cache[tkb_id] = (None, False, False)
            else:
                kb_wv_cache[tkb_id] = (layer_kb_worldview(conn, tkb_id), True, int(kr[1] or 0) == 1)
        return kb_wv_cache[tkb_id]

    def _target_ent_visible(tkb_id: int, teid: str) -> sqlite3.Row | None:
        erow = conn.execute("SELECT id, name, type, norm_name, sources FROM entities WHERE id=? AND kb_id=?", (teid, tkb_id)).fetchone()
        if erow is None:
            return None
        hdocs = hidden_cache.setdefault(tkb_id, _hidden_doc_ids_for_kb(conn, tkb_id, include_hidden))
        if not _entity_visible(erow[4], hdocs):
            return None
        return erow

    # --- Tier 2: Theme-shared bridges & sibling shared-KB inheritance (shared KBs in active themes) ---
    if not src_is_personal and _table_exists(conn, "theme_knowledge_bases") and _table_exists(conn, "themes"):
        my_theme_ids = [
            int(r[0])
            for r in conn.execute(
                "SELECT m.theme_id FROM theme_knowledge_bases m JOIN themes t ON t.id = m.theme_id WHERE m.kb_id=? AND COALESCE(m.excluded,0)=0 AND t.state='active' ORDER BY m.theme_id ASC",
                (int(kb_id),),
            ).fetchall()
        ]
        if my_theme_ids:
            marks = ",".join("?" for _ in my_theme_ids)
            theme_candidates: list[tuple[str, int, dict[str, Any], list[str]]] = []
            if _table_exists(conn, "theme_layer_bridges"):
                for tr in conn.execute(
                    f"SELECT {', '.join(_THEME_BRIDGE_COLS)} FROM theme_layer_bridges WHERE source_theme_id IN ({marks}) AND status='active' ORDER BY created_at ASC, id ASC",
                    tuple(my_theme_ids),
                ).fetchall():
                    d = _row_dict(_THEME_BRIDGE_COLS, tr)
                    sn = normalize_name(str(d["source_norm_name"] or ""))
                    if sn:
                        theme_candidates.append(("t", int(d["source_theme_id"]), d, [sn]))
            if _table_exists(conn, "cross_layer_bridges"):
                sib_kbs = [
                    int(r[0])
                    for r in conn.execute(
                        f"SELECT DISTINCT m.kb_id FROM theme_knowledge_bases m JOIN knowledge_bases k ON k.id = m.kb_id WHERE m.theme_id IN ({marks}) AND COALESCE(m.excluded,0)=0 AND COALESCE(k.is_personal,0)=0 AND COALESCE(k.state,'active')='active' AND m.kb_id != ?",
                        (*my_theme_ids, int(kb_id)),
                    ).fetchall()
                ]
                if sib_kbs:
                    kb_marks = ",".join("?" for _ in sib_kbs)
                    sib_theme_map: dict[int, int] = {}
                    for tr in conn.execute(
                        f"SELECT kb_id, MIN(theme_id) FROM theme_knowledge_bases WHERE theme_id IN ({marks}) AND COALESCE(excluded,0)=0 AND kb_id IN ({kb_marks}) GROUP BY kb_id",
                        (*my_theme_ids, *sib_kbs),
                    ).fetchall():
                        sib_theme_map[int(tr[0])] = int(tr[1])
                    for br in conn.execute(
                        f"SELECT {', '.join(_BRIDGE_COLS)} FROM cross_layer_bridges WHERE source_kb_id IN ({kb_marks}) AND status='active' AND bridge_kind='based_on_real' ORDER BY created_at ASC, id ASC",
                        tuple(sib_kbs),
                    ).fetchall():
                        d = _row_dict(_BRIDGE_COLS, br)
                        serow = conn.execute("SELECT name, norm_name, aliases FROM entities WHERE id=? AND kb_id=?", (str(d["source_entity_id"]), int(d["source_kb_id"]))).fetchone()
                        if serow is None:
                            continue
                        s_norms: list[str] = []
                        for raw_n in [str(serow[1] or ""), str(serow[0] or ""), *(str(a) for a in _loads_list(serow[2]))]:
                            nv = normalize_name(raw_n)
                            if nv and nv not in s_norms:
                                s_norms.append(nv)
                        if s_norms:
                            theme_candidates.append(("s", sib_theme_map.get(int(d["source_kb_id"]), my_theme_ids[0]), d, s_norms))

            for tag, src_tid, rule, s_norms in theme_candidates:
                tgt_tid = int(rule["target_theme_id"]) if rule.get("target_theme_id") is not None else None
                raw_tkb = int(rule["resolved_target_kb_id"]) if rule.get("resolved_target_kb_id") is not None else (int(rule["target_kb_id"]) if rule.get("target_kb_id") is not None else None)
                if tgt_tid is not None:
                    if tgt_tid not in resolutions:
                        resolutions[tgt_tid] = resolve_theme_canonical(conn, tgt_tid)
                    res = resolutions[tgt_tid]
                    if res.resolved_theme_id is None or res.theme_state != "active" or res.canonical_kb_id is None:
                        continue
                    resolved_kb_id = raw_tkb if raw_tkb is not None else int(res.canonical_kb_id)
                elif raw_tkb is not None:
                    resolved_kb_id = raw_tkb
                else:
                    continue
                if resolved_kb_id == int(kb_id):
                    continue
                tgt_wv, tgt_active, tgt_personal = _kb_state(resolved_kb_id)
                if not tgt_active or tgt_personal or tgt_wv is None:
                    continue
                teid = str(rule.get("resolved_target_entity_id") or "")
                if not teid:
                    continue
                terow = _target_ent_visible(resolved_kb_id, teid)
                if terow is None:
                    continue
                bkind = str(rule["bridge_kind"])
                t_type = str(terow[2] or rule.get("target_entity_type") or "Concept")
                t_norm = str(rule.get("target_norm_name") or terow[3] or normalize_name(str(terow[1])))
                for sn in s_norms:
                    for lent in norm_to_local_ents.get(sn, []):
                        leid = lent["id"]
                        if (leid, resolved_kb_id, teid) in explicit_targets or (leid, resolved_kb_id, teid) in rejected_targets or (leid, resolved_kb_id, t_norm) in rejected_norms:
                            continue
                        try:
                            check_bridge_worldview(lent["worldview"], tgt_wv, bkind)
                        except BridgeWorldviewError:
                            continue
                        if not is_bridge_class_compatible(lent["type"], t_type, bkind):
                            continue
                        dedup = (leid, resolved_kb_id, teid, bkind)
                        if dedup in emitted_keys:
                            continue
                        emitted_keys.add(dedup)
                        if bkind == BridgeKind.BASED_ON_REAL.value:
                            covered_real_norms.add((leid, sn))
                            covered_real_norms.add((leid, t_norm))
                        out.append(
                            {
                                "id": make_theme_inherited_bridge_id(tag, src_tid, str(rule["id"]), leid),
                                "source_kb_id": int(kb_id),
                                "source_entity_id": leid,
                                "source_document_id": None,
                                "target_theme_id": tgt_tid,
                                "target_kb_id": int(rule["target_kb_id"]) if rule.get("target_kb_id") is not None else (None if tgt_tid is not None else resolved_kb_id),
                                "resolved_target_kb_id": resolved_kb_id,
                                "resolved_target_entity_id": teid,
                                "target_norm_name": t_norm,
                                "target_entity_type": t_type,
                                "bridge_kind": bkind,
                                "origin": "theme_inherited",
                                "status": "active",
                                "confidence": float(rule.get("confidence") or 1.0),
                                "rationale": str(rule.get("rationale") or ""),
                                "created_at": float(rule.get("created_at") or 0.0),
                                "updated_at": float(rule.get("updated_at") or 0.0),
                            }
                        )

    # --- Tier 1: Global public real shared KB auto-reference for fictional entities (0 stored rows) ---
    fictional_entities = [lent for lent in local_entities if lent["worldview"] == "fictional"]
    if fictional_entities:
        eligible_norms = sorted({nv for lent in fictional_entities for nv in lent["norms"] if _is_eligible_auto_norm(nv)})
        if eligible_norms:
            real_kb_rows = conn.execute(
                "SELECT id FROM knowledge_bases WHERE COALESCE(is_public, 0)=1 AND COALESCE(is_personal, 0)=0 AND COALESCE(state, 'active')='active' AND COALESCE(effective_knowledge_type, knowledge_type)='real' AND id != ? ORDER BY id ASC",
                (int(kb_id),),
            ).fetchall()
            real_kb_ids = [int(r[0]) for r in real_kb_rows]
            if real_kb_ids:
                all_subs = list_subscriptions(conn, int(kb_id), mode="active")
                sub_kb_ids = {int(s["target_kb_id"]) for s in all_subs if s.get("target_kb_id") is not None}
                sub_theme_kbs: set[int] = set()
                for s in all_subs:
                    if s.get("target_theme_id") is not None:
                        tid_s = int(s["target_theme_id"])
                        res_s = resolutions.setdefault(tid_s, resolve_theme_canonical(conn, tid_s, preferred_kb_id=s.get("preferred_kb_id")))
                        if res_s.canonical_kb_id is not None:
                            sub_theme_kbs.add(int(res_s.canonical_kb_id))
                canonical_real_kbs: set[int] = set()
                if _table_exists(conn, "themes") and "canonical_kb_id" in _column_names(conn, "themes"):
                    canonical_real_kbs = {int(r[0]) for r in conn.execute("SELECT canonical_kb_id FROM themes WHERE state='active' AND canonical_kb_id IS NOT NULL").fetchall()}

                real_candidates_by_norm: dict[str, list[dict[str, Any]]] = {}
                seen_real_ent: set[tuple[int, str, str]] = set()
                kb_marks = ",".join("?" for _ in real_kb_ids)
                for chunk_start in range(0, len(eligible_norms), 300):
                    chunk = eligible_norms[chunk_start : chunk_start + 300]
                    n_marks = ",".join("?" for _ in chunk)
                    erows = conn.execute(
                        f"SELECT id, kb_id, type, name, norm_name, aliases, sources FROM entities WHERE kb_id IN ({kb_marks}) AND norm_name IN ({n_marks})",
                        (*real_kb_ids, *chunk),
                    ).fetchall()
                    for er in erows:
                        tkb = int(er[1])
                        teid = str(er[0])
                        hdocs = hidden_cache.setdefault(tkb, _hidden_doc_ids_for_kb(conn, tkb, include_hidden))
                        if not _entity_visible(er[6], hdocs):
                            continue
                        nv = normalize_name(str(er[4] or er[3] or ""))
                        if not nv or (tkb, teid, nv) in seen_real_ent:
                            continue
                        seen_real_ent.add((tkb, teid, nv))
                        srcs = [s for s in _loads_list(er[6]) if str(s) not in hdocs]
                        real_candidates_by_norm.setdefault(nv, []).append(
                            {"id": teid, "kb_id": tkb, "type": str(er[2] or "Concept"), "norm_name": nv, "support": len(srcs), "exact": True}
                        )

                # Also match non-empty aliases in public real shared KBs so cross-script aliases (e.g. Sachertorte <-> 자허토르테) connect automatically.
                eligible_set = set(eligible_norms)
                alias_rows = conn.execute(
                    f"SELECT id, kb_id, type, name, norm_name, aliases, sources FROM entities WHERE kb_id IN ({kb_marks}) AND aliases IS NOT NULL AND aliases != '' AND aliases != '[]'",
                    tuple(real_kb_ids),
                ).fetchall()
                for er in alias_rows:
                    tkb = int(er[1])
                    teid = str(er[0])
                    hdocs = hidden_cache.setdefault(tkb, _hidden_doc_ids_for_kb(conn, tkb, include_hidden))
                    if not _entity_visible(er[6], hdocs):
                        continue
                    srcs = [s for s in _loads_list(er[6]) if str(s) not in hdocs]
                    primary_norm = normalize_name(str(er[4] or er[3] or ""))
                    for raw_a in _loads_list(er[5]):
                        anorm = normalize_name(str(raw_a))
                        if anorm in eligible_set and (tkb, teid, anorm) not in seen_real_ent:
                            seen_real_ent.add((tkb, teid, anorm))
                            real_candidates_by_norm.setdefault(anorm, []).append(
                                {"id": teid, "kb_id": tkb, "type": str(er[2] or "Concept"), "norm_name": primary_norm or anorm, "support": len(srcs), "exact": False}
                            )

                for lent in fictional_entities:
                    leid = lent["id"]
                    for nv in lent["norms"]:
                        if not _is_eligible_auto_norm(nv) or (leid, nv) in covered_real_norms:
                            continue
                        cands = real_candidates_by_norm.get(nv)
                        if not cands:
                            continue
                        valid_cands: list[tuple[tuple[int, int, int, int, int, str], dict[str, Any]]] = []
                        for c in cands:
                            tkb = int(c["kb_id"])
                            teid = str(c["id"])
                            if (leid, tkb, teid) in explicit_targets or (leid, tkb, teid) in rejected_targets or (leid, tkb, str(c["norm_name"])) in rejected_norms:
                                continue
                            if not is_bridge_class_compatible(lent["type"], c["type"], BridgeKind.BASED_ON_REAL):
                                continue
                            rank = (
                                1 if (tkb in sub_kb_ids or tkb in sub_theme_kbs) else 0,
                                1 if tkb in canonical_real_kbs else 0,
                                int(c["support"]),
                                1 if c["exact"] else 0,
                                -tkb,
                                teid,
                            )
                            valid_cands.append((rank, c))
                        if not valid_cands:
                            continue
                        valid_cands.sort(key=lambda item: (-item[0][0], -item[0][1], -item[0][2], -item[0][3], -item[0][4], item[0][5]))
                        best = valid_cands[0][1]
                        tkb = int(best["kb_id"])
                        teid = str(best["id"])
                        dedup = (leid, tkb, teid, BridgeKind.BASED_ON_REAL.value)
                        if dedup in emitted_keys:
                            continue
                        emitted_keys.add(dedup)
                        covered_real_norms.add((leid, nv))
                        out.append(
                            {
                                "id": make_auto_bridge_id(int(kb_id), leid, tkb, teid),
                                "source_kb_id": int(kb_id),
                                "source_entity_id": leid,
                                "source_document_id": None,
                                "target_theme_id": None,
                                "target_kb_id": tkb,
                                "resolved_target_kb_id": tkb,
                                "resolved_target_entity_id": teid,
                                "target_norm_name": str(best["norm_name"]),
                                "target_entity_type": str(best["type"]),
                                "bridge_kind": BridgeKind.BASED_ON_REAL.value,
                                "origin": "global_real_auto",
                                "status": "active",
                                "confidence": 0.85,
                                "rationale": "",
                                "created_at": 0.0,
                                "updated_at": 0.0,
                            }
                        )
    return out


def query_portal_subgraph(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    max_remote_layers: int = DEFAULT_PORTAL_REMOTE_LAYERS,
    max_remote_nodes: int = DEFAULT_PORTAL_REMOTE_NODES,
    max_satellites_per_anchor: int = MAX_PORTAL_SATELLITES_PER_ANCHOR,
    visible_source_entity_ids: set[str] | None = None,
    include_hidden: bool = False,
    viewer_account_id: int | None = None,
) -> dict[str, Any]:
    """Return bounded remote portal layers (explicit, theme-inherited, and global public real auto) and cross-layer bridges for GET /api/v1/kbs/{kb}/graph?layers=1 (CB10).

    ``knowledge_type`` of a layer is the knowledge type of its target theme or of its shared target knowledge base, and ``None`` for a personal target knowledge base. Each node has ``worldview``: the effective worldview of the entity in its knowledge base (rule U9), ``None`` when it is not judged in a personal knowledge base. Each bridge has ``source_worldview`` (the effective worldview of its source entity) and ``target_worldview`` (the knowledge type of the layer, else the worldview of the target entity); each is ``None`` when it is not known.
    """
    from ..collaboration import worldview

    layer_cap = max(1, min(MAX_PORTAL_REMOTE_LAYERS, int(max_remote_layers)))
    node_cap = max(1, min(MAX_PORTAL_REMOTE_NODES, int(max_remote_nodes)))
    sat_cap = max(0, int(max_satellites_per_anchor))

    stored_rows: list[dict[str, Any]] = []
    if _table_exists(conn, "cross_layer_bridges"):
        raw_stored = conn.execute(
            f"SELECT {', '.join(_BRIDGE_COLS)} FROM cross_layer_bridges WHERE source_kb_id=? AND status='active' ORDER BY created_at ASC, id ASC",
            (int(kb_id),),
        ).fetchall()
        stored_rows = [_row_dict(_BRIDGE_COLS, r) for r in raw_stored]

    virtual_rows = list_virtual_bridges_for_kb(
        conn,
        kb_id=int(kb_id),
        visible_source_entity_ids=visible_source_entity_ids,
        include_hidden=include_hidden,
        viewer_account_id=viewer_account_id,
    )
    all_rows = stored_rows + virtual_rows
    if not all_rows:
        return {"layers": [], "bridges": []}

    src_kb_row = conn.execute("SELECT is_personal, account_id FROM knowledge_bases WHERE id=?", (int(kb_id),)).fetchone()
    src_is_personal = bool(src_kb_row is not None and int(src_kb_row[0] or 0) == 1)
    src_account_id = int(src_kb_row[1]) if src_kb_row is not None and src_kb_row[1] is not None else None

    all_subs = list_subscriptions(conn, int(kb_id))
    subs_by_theme: dict[int, dict[str, Any]] = {int(s["target_theme_id"]): s for s in all_subs if s.get("target_theme_id") is not None}
    subs_by_kb: dict[int, dict[str, Any]] = {int(s["target_kb_id"]): s for s in all_subs if s.get("target_kb_id") is not None}

    grouped: dict[str, tuple[dict[str, Any], list[dict[str, Any]]]] = {}
    resolutions: dict[int, CanonicalThemeResolution] = {}
    kb_meta_cache: dict[int, dict[str, Any] | None] = {}
    hidden_cache: dict[int, set[str]] = {}

    def _kb_meta(target_kb_id: int) -> dict[str, Any] | None:
        if target_kb_id not in kb_meta_cache:
            r = conn.execute("SELECT id, number, label, state, is_personal, account_id FROM knowledge_bases WHERE id=?", (target_kb_id,)).fetchone()
            if r is None:
                kb_meta_cache[target_kb_id] = None
            else:
                kb_meta_cache[target_kb_id] = {
                    "id": int(r[0]),
                    "number": _format_number(r[1]),
                    "label": str(r[2] or ""),
                    "state": str(r[3] or "active"),
                    "worldview": layer_kb_worldview(conn, int(r[0])),
                    "is_personal": bool(int(r[4] or 0) == 1),
                    "account_id": int(r[5]) if r[5] is not None else None,
                }
        return kb_meta_cache[target_kb_id]

    src_kb_type = layer_kb_worldview(conn, int(kb_id))
    source_wv_cache: dict[str, Worldview | None] = {}

    def _source_wv(source_entity_id: str) -> Worldview | None:
        if source_entity_id not in source_wv_cache:
            srow = conn.execute("SELECT worldview FROM entities WHERE id=? AND kb_id=?", (source_entity_id, int(kb_id))).fetchone()
            source_wv_cache[source_entity_id] = worldview.effective_unit_worldview(src_kb_type, srow[0]) if srow is not None else None
        return source_wv_cache[source_entity_id]

    for bridge in all_rows:
        if visible_source_entity_ids is not None and bridge["source_entity_id"] not in visible_source_entity_ids:
            continue

        if bridge["target_theme_id"] is not None:
            req_theme_id = int(bridge["target_theme_id"])
            sub = subs_by_theme.get(req_theme_id)
            if sub is not None and sub["mode"] in ("paused", "stale"):
                continue
            pref_kb = int(sub["preferred_kb_id"]) if sub is not None and sub["preferred_kb_id"] is not None else None
            if req_theme_id not in resolutions:
                resolutions[req_theme_id] = resolve_theme_canonical(conn, req_theme_id, preferred_kb_id=pref_kb)
            res = resolutions[req_theme_id]
            if res.resolved_theme_id is None or res.theme_state != "active" or res.canonical_kb_id is None:
                continue
            resolved_sub = subs_by_theme.get(res.resolved_theme_id)
            if resolved_sub is not None and resolved_sub["mode"] in ("paused", "stale"):
                continue
            target_kb_id = int(bridge["resolved_target_kb_id"]) if bridge["resolved_target_kb_id"] is not None else res.canonical_kb_id
            kb_info = _kb_meta(target_kb_id)
            if kb_info is None or kb_info["state"] != "active":
                target_kb_id = res.canonical_kb_id
                kb_info = _kb_meta(target_kb_id)
            if kb_info is None or kb_info["state"] != "active":
                continue
            theme_num = _format_number(res.theme_number)
            layer_key = f"theme:{theme_num or res.resolved_theme_id}"
            layer_meta = {
                "layer_key": layer_key,
                "target_kind": "theme",
                "theme_id": res.resolved_theme_id,
                "theme_number": theme_num,
                "theme_label": res.theme_label or "",
                "target_kb_number": kb_info["number"],
                "target_kb_label": kb_info["label"],
                "knowledge_type": res.theme_knowledge_type,
                "sort_tie": (0, int(res.resolved_theme_id)),
            }
        else:
            raw_tkb = bridge["target_kb_id"] if bridge["target_kb_id"] is not None else bridge["resolved_target_kb_id"]
            if raw_tkb is None:
                continue
            target_kb_id = int(raw_tkb)
            sub = subs_by_kb.get(target_kb_id)
            if sub is not None and sub["mode"] in ("paused", "stale"):
                continue
            kb_info = _kb_meta(target_kb_id)
            if kb_info is None or kb_info["state"] != "active":
                continue
            if kb_info["is_personal"]:
                owner_ok = (viewer_account_id is not None and kb_info["account_id"] is not None and int(viewer_account_id) == int(kb_info["account_id"])) or (src_is_personal and src_account_id is not None and kb_info["account_id"] is not None and src_account_id == int(kb_info["account_id"]))
                if not owner_ok:
                    continue
            layer_key = f"kb:{kb_info['number'] or target_kb_id}"
            layer_meta = {
                "layer_key": layer_key,
                "target_kind": "kb",
                "theme_id": None,
                "theme_number": None,
                "theme_label": kb_info["label"],
                "target_kb_number": kb_info["number"],
                "target_kb_label": kb_info["label"],
                "knowledge_type": kb_info["worldview"],
                "sort_tie": (1, target_kb_id),
            }

        target_ent_id = bridge["resolved_target_entity_id"]
        if not target_ent_id:
            continue
        ent_row = conn.execute("SELECT id, sources FROM entities WHERE id=? AND kb_id=?", (str(target_ent_id), target_kb_id)).fetchone()
        if ent_row is None:
            continue
        hidden_docs = hidden_cache.setdefault(target_kb_id, _hidden_doc_ids_for_kb(conn, target_kb_id, include_hidden))
        if not _entity_visible(ent_row[1], hidden_docs):
            continue

        bucket = grouped.setdefault(layer_key, (layer_meta, []))
        bridge["resolved_target_kb_id"] = target_kb_id
        bucket[1].append(bridge)

    if not grouped:
        return {"layers": [], "bridges": []}

    def _layer_rank_key(lk: str) -> tuple[int, int, tuple[int, int]]:
        meta, blist = grouped[lk]
        has_explicit_or_theme = any(b.get("origin") != "global_real_auto" for b in blist)
        return (0 if has_explicit_or_theme else 1, -len(blist), meta["sort_tie"])

    ranked_layer_keys = sorted(grouped.keys(), key=_layer_rank_key)[:layer_cap]

    fic_z = -1
    real_z = 1
    layers_out: list[dict[str, Any]] = []
    bridges_out: list[dict[str, Any]] = []

    for lkey in ranked_layer_keys:
        lmeta, layer_bridges_list = grouped[lkey]
        # A fictional layer goes below the primary plane. Each other layer goes above it: a real layer, and a layer of a personal target knowledge base, which has no knowledge type (its ``knowledge_type`` stays ``None``).
        if lmeta["knowledge_type"] == "fictional":
            layer_z = fic_z
            fic_z -= 1
        else:
            layer_z = real_z
            real_z += 1

        target_kb_id = int(layer_bridges_list[0]["resolved_target_kb_id"])
        kb_info = _kb_meta(target_kb_id)
        assert kb_info is not None
        hidden_docs = hidden_cache.setdefault(target_kb_id, _hidden_doc_ids_for_kb(conn, target_kb_id, include_hidden))
        target_kb_type: Worldview | None = kb_info["worldview"]

        nodes_by_id: dict[str, dict[str, Any]] = {}
        anchor_pairs: list[tuple[str, str]] = []
        included_bridges: list[dict[str, Any]] = []

        for br in layer_bridges_list:
            ent_id = str(br["resolved_target_entity_id"])
            if ent_id not in nodes_by_id:
                if len(nodes_by_id) >= node_cap:
                    continue
                erow = conn.execute(
                    "SELECT id, name, type, observations, sources, worldview FROM entities WHERE id=? AND kb_id=?",
                    (ent_id, target_kb_id),
                ).fetchone()
                if erow is None or not _entity_visible(erow["sources"], hidden_docs):
                    continue
                nodes_by_id[ent_id] = {
                    "id": str(erow["id"]),
                    "name": str(erow["name"]),
                    "type": str(erow["type"]),
                    "worldview": worldview.effective_unit_worldview(target_kb_type, erow["worldview"]),
                    "layer_z": layer_z,
                    "is_anchor": True,
                    "anchor_entity_id": str(br["source_entity_id"]),
                    "observation_preview": _preview_observation(erow["observations"]),
                    "kb_id": target_kb_id,
                    "theme_id": lmeta["theme_id"],
                }
                anchor_pairs.append((ent_id, str(br["source_entity_id"])))
            if ent_id in nodes_by_id:
                enriched = dict(br)
                enriched["layer_key"] = lkey
                enriched["target_kind"] = lmeta["target_kind"]
                enriched["target_theme_id"] = lmeta["theme_id"]
                enriched["target_theme_number"] = lmeta["theme_number"]
                enriched["target_theme_label"] = lmeta["theme_label"] if lmeta["target_kind"] == "theme" else ""
                enriched["target_kb_number"] = kb_info["number"]
                enriched["target_kb_label"] = kb_info["label"]
                enriched["source_worldview"] = _source_wv(str(br["source_entity_id"]))
                # The target worldview of a bridge to a personal knowledge base is the worldview of its target entity (``direct_target_worldview``).
                enriched["target_worldview"] = lmeta["knowledge_type"] if lmeta["knowledge_type"] is not None else nodes_by_id[ent_id]["worldview"]
                enriched["resolved_target_kb_number"] = kb_info["number"]
                enriched["layer_z"] = layer_z
                included_bridges.append(enriched)

        if sat_cap > 0 and len(nodes_by_id) < node_cap:
            for anchor_id, primary_id in anchor_pairs:
                if len(nodes_by_id) >= node_cap:
                    break
                added_sats = 0
                rel_rows = conn.execute(
                    "SELECT source_id, target_id FROM relations WHERE kb_id=? AND (source_id=? OR target_id=?) AND COALESCE(superseded_at, 0)=0 ORDER BY id ASC",
                    (target_kb_id, anchor_id, anchor_id),
                ).fetchall()
                for rrow in rel_rows:
                    if added_sats >= sat_cap or len(nodes_by_id) >= node_cap:
                        break
                    nbr_id = str(rrow[1]) if str(rrow[0]) == anchor_id else str(rrow[0])
                    if nbr_id in nodes_by_id:
                        continue
                    nrow = conn.execute(
                        "SELECT id, name, type, observations, sources, worldview FROM entities WHERE id=? AND kb_id=?",
                        (nbr_id, target_kb_id),
                    ).fetchone()
                    if nrow is None or not _entity_visible(nrow["sources"], hidden_docs):
                        continue
                    nodes_by_id[nbr_id] = {
                        "id": str(nrow["id"]),
                        "name": str(nrow["name"]),
                        "type": str(nrow["type"]),
                        "worldview": worldview.effective_unit_worldview(target_kb_type, nrow["worldview"]),
                        "layer_z": layer_z,
                        "is_anchor": False,
                        "anchor_entity_id": primary_id,
                        "observation_preview": _preview_observation(nrow["observations"]),
                        "kb_id": target_kb_id,
                        "theme_id": lmeta["theme_id"],
                    }
                    added_sats += 1

        node_ids = sorted(nodes_by_id.keys())
        edges_out: list[dict[str, Any]] = []
        if len(node_ids) >= 2:
            marks = ",".join("?" for _ in node_ids)
            edge_rows = conn.execute(
                f"SELECT id, source_id, target_id, type FROM relations WHERE kb_id=? AND COALESCE(superseded_at, 0)=0 AND source_id IN ({marks}) AND target_id IN ({marks}) ORDER BY id ASC",
                (target_kb_id, *node_ids, *node_ids),
            ).fetchall()
            for er in edge_rows:
                edges_out.append({"id": str(er[0]), "source_id": str(er[1]), "target_id": str(er[2]), "type": str(er[3])})

        layers_out.append(
            {
                "layer_key": lkey,
                "target_kind": lmeta["target_kind"],
                "theme_id": lmeta["theme_id"],
                "theme_number": lmeta["theme_number"],
                "theme_label": lmeta["theme_label"],
                "target_kb_number": kb_info["number"],
                "target_kb_label": kb_info["label"],
                "knowledge_type": lmeta["knowledge_type"],
                "z": layer_z,
                "canonical_kb_id": target_kb_id,
                "canonical_kb_number": kb_info["number"],
                "canonical_kb_label": kb_info["label"],
                "nodes": list(nodes_by_id.values()),
                "edges": edges_out,
            }
        )
        bridges_out.extend(included_bridges)

    return {"layers": layers_out, "bridges": bridges_out}


def query_theme_portal_subgraph(
    conn: sqlite3.Connection,
    *,
    theme_id: int,
    visible_source_entities_by_kb: dict[int, set[str]],
    max_remote_layers: int = DEFAULT_PORTAL_REMOTE_LAYERS,
    max_remote_nodes: int = DEFAULT_PORTAL_REMOTE_NODES,
    viewer_account_id: int | None = None,
) -> dict[str, Any]:
    """Aggregate bounded cross-layer remote layers and bridges across active local shared member KBs of a theme (v74)."""
    layer_cap = max(1, min(MAX_PORTAL_REMOTE_LAYERS, int(max_remote_layers)))
    node_cap = max(1, min(MAX_PORTAL_REMOTE_NODES, int(max_remote_nodes)))
    if not visible_source_entities_by_kb:
        return {"layers": [], "bridges": []}

    merged_layers: dict[str, dict[str, Any]] = {}
    node_maps: dict[str, dict[str, dict[str, Any]]] = {}
    edge_maps: dict[str, dict[str, dict[str, Any]]] = {}
    all_bridges: list[dict[str, Any]] = []
    seen_bridge_ids: set[str] = set()

    for member_kb_id in sorted(visible_source_entities_by_kb.keys()):
        ent_ids = visible_source_entities_by_kb.get(member_kb_id) or set()
        if not ent_ids:
            continue
        portal = query_portal_subgraph(
            conn,
            kb_id=int(member_kb_id),
            max_remote_layers=layer_cap,
            max_remote_nodes=node_cap,
            visible_source_entity_ids=ent_ids,
            include_hidden=False,
            viewer_account_id=viewer_account_id,
        )
        layer_z_by_key: dict[str, int] = {}
        for L in portal.get("layers") or []:
            lkey = str(L["layer_key"])
            if lkey not in merged_layers:
                merged_layers[lkey] = {
                    "layer_key": lkey,
                    "target_kind": L["target_kind"],
                    "theme_id": L.get("theme_id"),
                    "theme_number": L.get("theme_number"),
                    "theme_label": L.get("theme_label") or "",
                    "target_kb_number": L.get("target_kb_number"),
                    "target_kb_label": L.get("target_kb_label") or "",
                    "knowledge_type": L["knowledge_type"],
                    "canonical_kb_id": L.get("canonical_kb_id"),
                    "canonical_kb_number": L.get("canonical_kb_number"),
                    "canonical_kb_label": L.get("canonical_kb_label") or "",
                    "_score": 0,
                    "_explicit": 0,
                }
                node_maps[lkey] = {}
                edge_maps[lkey] = {}
            nmap = node_maps[lkey]
            for rn in L.get("nodes") or []:
                nid = str(rn["id"])
                if nid not in nmap and len(nmap) < node_cap:
                    nmap[nid] = dict(rn)
                elif nid in nmap and rn.get("is_anchor") and not nmap[nid].get("is_anchor"):
                    nmap[nid]["is_anchor"] = True
            emap = edge_maps[lkey]
            for re_item in L.get("edges") or []:
                eid = str(re_item["id"])
                if eid not in emap and str(re_item["source_id"]) in nmap and str(re_item["target_id"]) in nmap:
                    emap[eid] = dict(re_item)
            layer_z_by_key[lkey] = int(L["z"])

        for br in portal.get("bridges") or []:
            lkey = str(br.get("layer_key") or "")
            if lkey not in merged_layers:
                continue
            merged_layers[lkey]["_score"] += 1
            if br.get("origin") != "global_real_auto":
                merged_layers[lkey]["_explicit"] = 1
            bid = str(br["id"])
            if bid not in seen_bridge_ids:
                seen_bridge_ids.add(bid)
                all_bridges.append(dict(br))

    if not merged_layers:
        return {"layers": [], "bridges": []}

    ranked_keys = sorted(
        merged_layers.keys(),
        key=lambda k: (-int(merged_layers[k]["_explicit"]), -int(merged_layers[k]["_score"]), k),
    )[:layer_cap]
    ranked_set = set(ranked_keys)

    fic_z = -1
    real_z = 1
    z_assign: dict[str, int] = {}
    layers_out: list[dict[str, Any]] = []
    for k in ranked_keys:
        L = merged_layers[k]
        if L["knowledge_type"] == "fictional":
            z = fic_z
            fic_z -= 1
        else:
            z = real_z
            real_z += 1
        z_assign[k] = z
        nodes = list(node_maps[k].values())
        for n in nodes:
            n["layer_z"] = z
        layers_out.append(
            {
                "layer_key": L["layer_key"],
                "target_kind": L["target_kind"],
                "theme_id": L["theme_id"],
                "theme_number": L["theme_number"],
                "theme_label": L["theme_label"],
                "target_kb_number": L["target_kb_number"],
                "target_kb_label": L["target_kb_label"],
                "knowledge_type": L["knowledge_type"],
                "z": z,
                "canonical_kb_id": L["canonical_kb_id"],
                "canonical_kb_number": L["canonical_kb_number"],
                "canonical_kb_label": L["canonical_kb_label"],
                "nodes": nodes,
                "edges": list(edge_maps[k].values()),
            }
        )

    bridges_out = [b for b in all_bridges if str(b.get("layer_key") or "") in ranked_set]
    for b in bridges_out:
        b["layer_z"] = z_assign[str(b["layer_key"])]
    return {"layers": layers_out, "bridges": bridges_out}
