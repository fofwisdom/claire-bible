"""Worldview isolation, unidirectional firewall, and personal KB effective worldview core (DESIGN-WORLDVIEW-ISOLATION-20261201 Sections 2, 3, and 6).

This module provides deterministic, transaction-agnostic helpers (callers own ``conn.commit()``) for:
- checking the unidirectional ``real -> fictional`` firewall (failing closed per ``PRINCIPLES.md`` C1),
- resolving the effective worldview (``real`` or ``fictional``) of knowledge bases and documents,
- maintaining monotonic personal knowledge base effective worldviews (Invariant W1),
- validating override reasons and recording immutable ``kb_worldview_overrides`` entries.
"""

from __future__ import annotations

import re
import sqlite3
import time
from typing import Any, Literal

from ..store import kb_collab

Worldview = Literal["real", "fictional"]
DocumentWorldview = Literal["real", "fictional", "mixed"]

WORLDVIEWS: tuple[Worldview, ...] = ("real", "fictional")
DOCUMENT_WORLDVIEWS: tuple[DocumentWorldview, ...] = ("real", "fictional", "mixed")

DEFAULT_DOCUMENT_MATCH_THRESHOLD = 0.5
MAX_OVERRIDE_REASON_LENGTH = 500
FIREWALL_ERROR_CODES: tuple[str, ...] = ("worldview_firewall_blocked", "worldview_override_required", "worldview_firewall_admin_only", "reason_required")
AUTHORITY_ID_FORMS = (re.compile(r"wd:Q[1-9][0-9]{0,11}"), re.compile(r"isbn:(?:97[89])?[0-9]{9}[0-9X]"), re.compile(r"orcid:[0-9]{4}-[0-9]{4}-[0-9]{4}-[0-9]{3}[0-9X]"))
AUTHORITY_IDS_MAX = 10


def authority_ids(values: Any) -> list[str]:
    """Return validated, deduplicated authority identifiers matching ``AUTHORITY_ID_FORMS``, capped at ``AUTHORITY_IDS_MAX``."""
    out: list[str] = []
    for value in values if isinstance(values, list) else []:
        if isinstance(value, str) and value not in out and any(form.fullmatch(value) for form in AUTHORITY_ID_FORMS):
            out.append(value)
    return out[:AUTHORITY_IDS_MAX]


class WorldviewFirewallError(PermissionError):
    """Raised when a cross-worldview operation violates the unidirectional ``real -> fictional`` firewall or override policy."""

    def __init__(
        self,
        code: str = "worldview_firewall_blocked",
        *,
        status_code: int = 403,
        source_worldview: str = "",
        target_worldview: str = "",
        operation: str = "",
        message: str | None = None,
    ) -> None:
        self.code = code
        self.status_code = int(status_code)
        self.source_worldview = source_worldview
        self.target_worldview = target_worldview
        self.operation = operation
        super().__init__(message or code)

    def to_details(self) -> dict[str, str]:
        return {"source_worldview": self.source_worldview, "target_worldview": self.target_worldview, "operation": self.operation}


def check_worldview_firewall(source_worldview: str, target_worldview: str, *, operation: str = "", allow_override: bool = False) -> None:
    """Enforce the unidirectional ``real -> fictional`` firewall (Design Section 3.1).

    Allows ``real -> real``, ``fictional -> fictional``, ``real -> fictional``, and ``mixed -> fictional``.
    Blocks ``fictional -> real`` and ``mixed -> real`` unless ``allow_override=True``.
    Invalid or unknown worldview strings ALWAYS fail closed (``PRINCIPLES.md`` C1), even when ``allow_override=True``.
    """
    if not isinstance(source_worldview, str) or source_worldview not in DOCUMENT_WORLDVIEWS or not isinstance(target_worldview, str) or target_worldview not in WORLDVIEWS:
        raise WorldviewFirewallError(
            "worldview_firewall_blocked",
            status_code=403,
            source_worldview=str(source_worldview),
            target_worldview=str(target_worldview),
            operation=operation,
            message=f"invalid worldview transition {source_worldview!r} -> {target_worldview!r}",
        )
    if target_worldview == "fictional":
        return None
    if source_worldview == "real":
        return None
    if allow_override:
        return None
    op_suffix = f" during {operation}" if operation else ""
    raise WorldviewFirewallError(
        "worldview_firewall_blocked",
        status_code=403,
        source_worldview=source_worldview,
        target_worldview=target_worldview,
        operation=operation,
        message=f"worldview firewall blocked {source_worldview} -> {target_worldview}{op_suffix}",
    )


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _column_names(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _document_match_threshold(conn: sqlite3.Connection) -> float:
    if not _table_exists(conn, "server_settings"):
        return DEFAULT_DOCUMENT_MATCH_THRESHOLD
    row = conn.execute("SELECT value FROM server_settings WHERE key='document_match_threshold'").fetchone()
    if row is None:
        return DEFAULT_DOCUMENT_MATCH_THRESHOLD
    try:
        value = float(row[0])
    except (TypeError, ValueError):
        raise RuntimeError(f"server_settings.document_match_threshold is not a number: {row[0]!r}") from None
    if not 0.0 <= value <= 1.0:
        raise RuntimeError(f"server_settings.document_match_threshold is out of range: {value!r}")
    return value


def _has_fictional_document_match(conn: sqlite3.Connection, kb_id: int, document_id: str | None = None) -> bool:
    if not _table_exists(conn, "kb_document_matches") or not _table_exists(conn, "documents"):
        return False
    threshold = _document_match_threshold(conn)
    sql = (
        "SELECT 1 FROM kb_document_matches m "
        "JOIN documents d ON d.id = m.document_id AND d.kb_id = m.kb_id "
        "WHERE COALESCE(d.hidden, 0) = 0 "
        "AND m.kb_id = ? "
        "AND m.theme_id IS NOT NULL "
        "AND m.knowledge_type = 'fictional' "
        "AND (m.score IS NULL OR m.score >= ?)"
    )
    args: list[Any] = [int(kb_id), threshold]
    if _table_exists(conn, "purged_tombstones"):
        sql += " AND NOT EXISTS (SELECT 1 FROM purged_tombstones pt WHERE pt.id = d.id AND pt.kb_id = d.kb_id)"
    # DESIGN-CROSS-LAYER-BRIDGE-20261206 Section 4.3: explicit worldview_hint='real' with Mention bridges does not promote a real document or personal KB to fictional.
    if _table_exists(conn, "cross_layer_bridges") and "worldview_hint" in _column_names(conn, "documents"):
        sql += (
            " AND NOT ("
            "COALESCE(d.worldview_hint, '') = 'real' "
            "AND EXISTS ("
            "SELECT 1 FROM cross_layer_bridges b "
            "WHERE b.source_kb_id = d.kb_id "
            "AND b.source_document_id = d.id "
            "AND b.status IN ('active', 'stale') "
            "AND b.bridge_kind IN ('about_work', 'discusses_fictional')"
            ")"
            ")"
        )
    if document_id is not None:
        sql += " AND d.id = ?"
        args.append(document_id)
    return conn.execute(sql + " LIMIT 1", args).fetchone() is not None


def personal_has_fictional_hint(conn: sqlite3.Connection, kb_id: int) -> bool:
    """Return True when a personal KB has any visible non-purged document with ``worldview_hint`` in ``('fictional', 'mixed')``."""
    if not _table_exists(conn, "documents") or "worldview_hint" not in _column_names(conn, "documents"):
        return False
    sql = "SELECT 1 FROM documents d WHERE d.kb_id = ? AND COALESCE(d.hidden, 0) = 0 AND d.worldview_hint IN ('fictional', 'mixed')"
    if _table_exists(conn, "purged_tombstones"):
        sql += " AND NOT EXISTS (SELECT 1 FROM purged_tombstones pt WHERE pt.id = d.id AND pt.kb_id = d.kb_id)"
    return conn.execute(sql + " LIMIT 1", (int(kb_id),)).fetchone() is not None


def _personal_has_fictional_signals(conn: sqlite3.Connection, kb_id: int) -> bool:
    if personal_has_fictional_hint(conn, int(kb_id)):
        return True
    return _has_fictional_document_match(conn, int(kb_id))


def sync_personal_worldviews_from_hints(conn: sqlite3.Connection, *, now: float | None = None) -> list[int]:
    """Promote personal KBs with visible non-purged ``worldview_hint IN ('fictional', 'mixed')`` to ``effective_knowledge_type = 'fictional'``."""
    if not _table_exists(conn, "knowledge_bases") or "effective_knowledge_type" not in _column_names(conn, "knowledge_bases"):
        return []
    if not _table_exists(conn, "documents") or "worldview_hint" not in _column_names(conn, "documents"):
        return []
    tombstone_clause = "AND NOT EXISTS (SELECT 1 FROM purged_tombstones pt WHERE pt.id = d.id AND pt.kb_id = d.kb_id)" if _table_exists(conn, "purged_tombstones") else ""
    rows = conn.execute(
        f"SELECT kb.id FROM knowledge_bases kb WHERE COALESCE(kb.is_personal, 0) = 1 AND COALESCE(kb.effective_knowledge_type, 'real') != 'fictional' "
        f"AND EXISTS (SELECT 1 FROM documents d WHERE d.kb_id = kb.id AND COALESCE(d.hidden, 0) = 0 {tombstone_clause} AND d.worldview_hint IN ('fictional', 'mixed')) ORDER BY kb.id"
    ).fetchall()
    kb_ids = [int(r[0]) for r in rows]
    if not kb_ids:
        return []
    ts = time.time() if now is None else float(now)
    marks = ",".join("?" for _ in kb_ids)
    conn.execute(f"UPDATE knowledge_bases SET effective_knowledge_type='fictional', worldview_updated_at=? WHERE id IN ({marks})", (ts, *kb_ids))
    return kb_ids


def effective_worldview(conn: sqlite3.Connection, kb_id: int) -> Worldview:
    """Resolve the effective worldview (``real`` or ``fictional``) of a knowledge base."""
    cols = _column_names(conn, "knowledge_bases")
    if "effective_knowledge_type" in cols:
        row = conn.execute("SELECT is_personal, knowledge_type, effective_knowledge_type FROM knowledge_bases WHERE id=?", (int(kb_id),)).fetchone()
        if row is None:
            raise KeyError(f"knowledge base {kb_id} not found")
        is_personal, knowledge_type, effective = int(row[0] or 0), row[1], row[2]
    else:
        row = conn.execute("SELECT is_personal, knowledge_type FROM knowledge_bases WHERE id=?", (int(kb_id),)).fetchone()
        if row is None:
            raise KeyError(f"knowledge base {kb_id} not found")
        is_personal, knowledge_type, effective = int(row[0] or 0), row[1], None

    if effective == "real":
        return "real"
    if effective == "fictional":
        return "fictional"
    if effective is not None:
        raise ValueError(f"invalid effective_knowledge_type on knowledge base {kb_id}: {effective!r}")

    if is_personal == 1:
        return "fictional" if _personal_has_fictional_signals(conn, int(kb_id)) else "real"
    if knowledge_type == "real":
        return "real"
    if knowledge_type == "fictional":
        return "fictional"
    raise ValueError(f"knowledge base {kb_id} has invalid knowledge_type: {knowledge_type!r}")


def explain_document_worldview(conn: sqlite3.Connection, kb_id: int, document_id: str) -> tuple[DocumentWorldview, str]:
    """Resolve the worldview and deterministic explanation reason of a document within a knowledge base (Design Section 2.2 rule 4)."""
    kb_row = conn.execute("SELECT is_personal FROM knowledge_bases WHERE id=?", (int(kb_id),)).fetchone()
    if kb_row is None:
        raise KeyError(f"knowledge base {kb_id} not found")
    if "worldview_hint" in _column_names(conn, "documents"):
        doc_row = conn.execute("SELECT worldview_hint FROM documents WHERE id=? AND kb_id=?", (document_id, int(kb_id))).fetchone()
        if doc_row is None:
            raise KeyError(f"document {document_id!r} not found in knowledge base {kb_id}")
        hint = doc_row[0]
    else:
        doc_row = conn.execute("SELECT 1 FROM documents WHERE id=? AND kb_id=?", (document_id, int(kb_id))).fetchone()
        if doc_row is None:
            raise KeyError(f"document {document_id!r} not found in knowledge base {kb_id}")
        hint = None

    kb_wv = effective_worldview(conn, int(kb_id))
    if hint == "mixed":
        return "mixed", "document_worldview_hint"
    if hint == "fictional":
        return "fictional", "document_worldview_hint"
    if hint is not None and hint != "real":
        return "fictional", "document_worldview_hint"

    is_personal = int(kb_row[0] or 0)
    if is_personal == 0:
        if kb_wv == "fictional":
            return "fictional", "source_kb_fictional"
        if _has_fictional_document_match(conn, int(kb_id), document_id):
            return "fictional", "fictional_theme_match"
        return "real", "real"

    if _has_fictional_document_match(conn, int(kb_id), document_id):
        return "fictional", "fictional_theme_match"
    if hint == "real":
        return "real", "real"
    if kb_wv == "fictional":
        return "fictional", "unverified_personal_document"
    return "real", "real"


def document_worldview(conn: sqlite3.Connection, kb_id: int, document_id: str) -> DocumentWorldview:
    """Resolve the worldview of a document within a knowledge base (Design Section 2.2 rule 4)."""
    return explain_document_worldview(conn, kb_id, document_id)[0]


def _prune_mismatched_worldview_theme_data(conn: sqlite3.Connection, kb_id: int, target: Worldview) -> None:
    from ..store import themes as themes_store

    if _table_exists(conn, "theme_knowledge_bases") and _table_exists(conn, "themes"):
        themes_store.delete_mismatched_worldview_members(conn, int(kb_id), target)
    if _table_exists(conn, "kb_signatures"):
        themes_store.delete_mismatched_worldview_signatures(conn, int(kb_id), target)


def recompute_personal_worldview(conn: sqlite3.Connection, kb_id: int, *, now: float | None = None, allow_downgrade_to_real: bool = False) -> Worldview:
    """Recompute and persist ``effective_knowledge_type`` for a personal knowledge base (Invariant W1, monotonic by default).

    Does not commit; the caller owns the transaction boundary.
    """
    row = conn.execute("SELECT is_personal, effective_knowledge_type FROM knowledge_bases WHERE id=?", (int(kb_id),)).fetchone()
    if row is None:
        raise KeyError(f"knowledge base {kb_id} not found")
    if int(row[0] or 0) != 1:
        raise ValueError("kb_personal_only")
    current = row[1]
    if current == "fictional" and not allow_downgrade_to_real:
        _prune_mismatched_worldview_theme_data(conn, int(kb_id), "fictional")
        return "fictional"

    target: Worldview = "fictional" if _personal_has_fictional_signals(conn, int(kb_id)) else "real"
    if current == "fictional" and target == "real" and not allow_downgrade_to_real:
        target = "fictional"

    if current != target:
        ts = time.time() if now is None else float(now)
        conn.execute("UPDATE knowledge_bases SET effective_knowledge_type=?, worldview_updated_at=? WHERE id=?", (target, ts, int(kb_id)))
    if current != target or target == "fictional":
        _prune_mismatched_worldview_theme_data(conn, int(kb_id), target)
    return target


def validate_override_reason(reason: str | None) -> str:
    """Validate and strip an admin worldview override reason (1..500 chars after stripping)."""
    if not isinstance(reason, str):
        raise WorldviewFirewallError("reason_required", status_code=422, message="a non-empty reason between 1 and 500 characters is required")
    cleaned = reason.strip()
    if not cleaned or len(cleaned) > MAX_OVERRIDE_REASON_LENGTH:
        raise WorldviewFirewallError("reason_required", status_code=422, message="a non-empty reason between 1 and 500 characters is required")
    return cleaned


def record_worldview_override(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    actor_account_id: int,
    operation: str,
    from_worldview: str,
    to_worldview: str,
    reason: str | None,
    source_kb_id: int | None = None,
    document_id: str | None = None,
    now: float | None = None,
) -> int:
    """Validate override fields and insert an immutable row into ``kb_worldview_overrides`` without committing."""
    if from_worldview not in WORLDVIEWS or to_worldview not in WORLDVIEWS:
        raise ValueError(f"invalid override worldview transition: {from_worldview!r} -> {to_worldview!r}")
    op = str(operation or "").strip()
    if not op:
        raise ValueError("override operation is required")
    try:
        cleaned_reason = validate_override_reason(reason)
    except WorldviewFirewallError as exc:
        raise WorldviewFirewallError(exc.code, status_code=exc.status_code, source_worldview=from_worldview, target_worldview=to_worldview, operation=op, message=str(exc)) from None
    return kb_collab.record_worldview_override(
        conn,
        kb_id=int(kb_id),
        actor_account_id=int(actor_account_id),
        operation=op,
        from_worldview=from_worldview,
        to_worldview=to_worldview,
        reason=cleaned_reason,
        source_kb_id=source_kb_id,
        document_id=document_id,
        now=now,
    )


def list_worldview_overrides(conn: sqlite3.Connection, kb_id: int) -> list[dict[str, Any]]:
    """Return immutable ``kb_worldview_overrides`` rows for ``kb_id`` ordered by ``id``."""
    return kb_collab.list_worldview_overrides(conn, int(kb_id))
