"""Storage core for Document Merge and Split (docs/design/DOCUMENT_MERGE_AND_SPLIT_DESIGN.md Sections 4, 5, 7, 18, 19).

A merge is a recorded assertion in ``document_merges`` and ``document_merge_members``. It changes no stored data of any member document (M1).
The cache table ``document_merge_state`` is derived from ``document_merges`` and ``document_merge_members`` and rebuilt by ``rebuild_document_merge_state`` (M2, M3).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from ..ontology.base import new_id
from . import kb_collab

MERGE_KINDS: tuple[str, ...] = ("duplicate", "compilation")
PROPOSAL_KINDS: tuple[str, ...] = ("duplicate", "compilation", "split")
CANDIDATE_STATUSES: tuple[str, ...] = ("open", "judged", "closed")
PROPOSAL_STATUSES: tuple[str, ...] = ("open", "applied", "rejected", "invalid", "expired")
VERDICTS: tuple[str, ...] = ("apply", "reject", "unsure")
SPLIT_REASONS: tuple[str, ...] = ("person", "proposal", "member_purged", "superseded")
EXCLUSION_SOURCES: tuple[str, ...] = ("reject", "split")
MERGE_ROLES: tuple[str, ...] = ("representative", "copy", "compiled", "part", "retired")
RELATIONS: tuple[str, ...] = ("duplicate", "compilation", "version", "translation", "related", "different")
RUN_TRIGGERS: tuple[str, ...] = ("schedule", "admin", "cli", "api", "manual")
RUN_STATUSES: tuple[str, ...] = ("running", "done", "error", "cooldown")

COMPILED_SOURCE_TYPE = "compilation"
NOTE_MAX = 500
DEFAULT_LSH_BANDS = 16
DEFAULT_LSH_ROWS = 4
CIRCUIT_BREAKER_THRESHOLD = 3
CIRCUIT_BREAKER_COOLDOWN_SECONDS = 600.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS document_merge_candidates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    set_key TEXT NOT NULL,
    member_ids TEXT NOT NULL,
    signals TEXT NOT NULL,
    parent_proposal_id INTEGER REFERENCES document_merge_proposals(id) ON DELETE SET NULL,
    status TEXT NOT NULL CHECK (status IN ('open', 'judged', 'closed')),
    close_reason TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_doc_merge_candidates_open_set ON document_merge_candidates(kb_id, set_key) WHERE status = 'open';
CREATE INDEX IF NOT EXISTS idx_doc_merge_candidates_kb_status ON document_merge_candidates(kb_id, status, updated_at);
CREATE INDEX IF NOT EXISTS idx_doc_merge_candidates_parent ON document_merge_candidates(parent_proposal_id);

CREATE TABLE IF NOT EXISTS document_merge_proposals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    candidate_id INTEGER REFERENCES document_merge_candidates(id) ON DELETE SET NULL,
    kind TEXT NOT NULL CHECK (kind IN ('duplicate', 'compilation', 'split')),
    member_ids TEXT NOT NULL,
    member_content_hashes TEXT NOT NULL,
    "order" TEXT,
    title TEXT,
    merge_id INTEGER,
    judgement TEXT NOT NULL,
    directional_relation TEXT,
    provider TEXT,
    model TEXT,
    prompt_version TEXT,
    status TEXT NOT NULL CHECK (status IN ('open', 'applied', 'rejected', 'invalid', 'expired')),
    created_at REAL NOT NULL,
    decided_at REAL
);
CREATE INDEX IF NOT EXISTS idx_doc_merge_proposals_kb_status ON document_merge_proposals(kb_id, status, created_at);
CREATE INDEX IF NOT EXISTS idx_doc_merge_proposals_candidate ON document_merge_proposals(candidate_id);

CREATE TABLE IF NOT EXISTS document_merge_verdicts (
    proposal_id INTEGER NOT NULL REFERENCES document_merge_proposals(id) ON DELETE CASCADE,
    account_id INTEGER NOT NULL,
    verdict TEXT NOT NULL CHECK (verdict IN ('apply', 'reject', 'unsure')),
    note TEXT CHECK (note IS NULL OR length(note) <= 500),
    created_at REAL NOT NULL,
    PRIMARY KEY (proposal_id, account_id)
);
CREATE INDEX IF NOT EXISTS idx_doc_merge_verdicts_account ON document_merge_verdicts(account_id);

CREATE TABLE IF NOT EXISTS document_merges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('duplicate', 'compilation')),
    proposal_id INTEGER REFERENCES document_merge_proposals(id) ON DELETE SET NULL,
    representative_document_id TEXT,
    compiled_document_id TEXT,
    applied_at REAL NOT NULL,
    applied_by INTEGER,
    split_at REAL,
    split_by INTEGER,
    split_reason TEXT CHECK (split_reason IS NULL OR split_reason IN ('person', 'proposal', 'member_purged', 'superseded')),
    supersedes INTEGER REFERENCES document_merges(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_doc_merges_kb_open ON document_merges(kb_id, split_at);
CREATE INDEX IF NOT EXISTS idx_doc_merges_rep ON document_merges(representative_document_id);
CREATE INDEX IF NOT EXISTS idx_doc_merges_compiled ON document_merges(compiled_document_id);
CREATE INDEX IF NOT EXISTS idx_doc_merges_supersedes ON document_merges(supersedes);

CREATE TABLE IF NOT EXISTS document_merge_members (
    merge_id INTEGER NOT NULL REFERENCES document_merges(id) ON DELETE CASCADE,
    document_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    content_hash_at_apply TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (merge_id, document_id)
);
CREATE INDEX IF NOT EXISTS idx_doc_merge_members_doc ON document_merge_members(document_id);

CREATE TABLE IF NOT EXISTS document_merge_exclusions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    set_key TEXT NOT NULL,
    member_ids TEXT NOT NULL,
    content_hashes TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('reject', 'split')),
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_doc_merge_exclusions_kb_set ON document_merge_exclusions(kb_id, set_key);

CREATE TABLE IF NOT EXISTS document_merge_state (
    document_id TEXT PRIMARY KEY,
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    merge_id INTEGER NOT NULL REFERENCES document_merges(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('representative', 'copy', 'compiled', 'part', 'retired'))
);
CREATE INDEX IF NOT EXISTS idx_doc_merge_state_kb_role ON document_merge_state(kb_id, role);
CREATE INDEX IF NOT EXISTS idx_doc_merge_state_merge ON document_merge_state(merge_id);

CREATE TABLE IF NOT EXISTS document_minhash_bands (
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    band_index INTEGER NOT NULL,
    band_hash TEXT NOT NULL,
    document_id TEXT NOT NULL,
    PRIMARY KEY (kb_id, band_index, band_hash, document_id)
);
CREATE INDEX IF NOT EXISTS idx_doc_minhash_bands_lookup ON document_minhash_bands(kb_id, band_index, band_hash);
CREATE INDEX IF NOT EXISTS idx_doc_minhash_bands_doc ON document_minhash_bands(document_id);

CREATE TABLE IF NOT EXISTS document_merge_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trigger TEXT NOT NULL CHECK (trigger IN ('schedule', 'admin', 'cli', 'api', 'manual')),
    kb_scope TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'done', 'error', 'cooldown')),
    consecutive_errors INTEGER NOT NULL DEFAULT 0,
    cooldown_until REAL,
    started_at REAL NOT NULL,
    finished_at REAL
);
CREATE INDEX IF NOT EXISTS idx_doc_merge_runs_started ON document_merge_runs(started_at DESC, id DESC);
"""


class DocumentMergeError(Exception):
    """Base error for document merge operations with HTTP status and code."""

    def __init__(self, status_code: int, code: str, message: str = "", **metadata: Any) -> None:
        super().__init__(message or code)
        self.status_code = int(status_code)
        self.code = str(code)
        self.message = message or code
        self.metadata = dict(metadata)


class ProposalStaleError(DocumentMergeError):
    """Raised when a proposal member changed or disappeared after proposal creation."""

    def __init__(self, message: str = "proposal is stale", **metadata: Any) -> None:
        super().__init__(409, "proposal_stale", message, **metadata)


class MergeConflictError(DocumentMergeError):
    """Raised when a member already belongs to an open merge."""

    def __init__(self, message: str = "member is already in an open merge", **metadata: Any) -> None:
        super().__init__(409, "member_already_merged", message, **metadata)


class MergeInvariantError(DocumentMergeError):
    """Raised when a merge invariant fails."""

    def __init__(self, code: str = "merge_invariant_failed", message: str = "", **metadata: Any) -> None:
        super().__init__(409, code, message or code, **metadata)


class ProposalNotFoundError(DocumentMergeError):
    """Raised when a merge proposal does not exist."""

    def __init__(self, message: str = "proposal not found", **metadata: Any) -> None:
        super().__init__(404, "proposal_not_found", message, **metadata)


class ProposalAlreadyDecidedError(DocumentMergeError):
    """Raised when a verdict or apply targets a closed proposal."""

    def __init__(self, message: str = "proposal is already decided", **metadata: Any) -> None:
        super().__init__(409, "proposal_already_decided", message, **metadata)


class MergeNotFoundError(DocumentMergeError):
    """Raised when a document merge row does not exist."""

    def __init__(self, message: str = "merge not found", **metadata: Any) -> None:
        super().__init__(404, "merge_not_found", message, **metadata)


class MergeAlreadySplitError(DocumentMergeError):
    """Raised when a split targets an already closed merge."""

    def __init__(self, message: str = "merge is already split", **metadata: Any) -> None:
        super().__init__(409, "merge_already_split", message, **metadata)


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Create document merge tables and indexes when absent. Idempotent."""
    conn.executescript(SCHEMA)


def _loads(text: Any, empty: Any) -> Any:
    if text is None or text == "":
        return empty
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return empty


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _row_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {k: row[k] for k in row.keys()}


def _normalize_member_ids(member_ids: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for item in member_ids:
        doc_id = str(item or "").strip()
        if doc_id and doc_id not in seen:
            seen.add(doc_id)
            ordered.append(doc_id)
    return ordered


def _is_shared_kb(conn: sqlite3.Connection, kb_id: int) -> bool:
    row = conn.execute("SELECT is_personal FROM knowledge_bases WHERE id=?", (int(kb_id),)).fetchone()
    return row is not None and int(row[0] or 0) == 0


def _log_shared_moderation(conn: sqlite3.Connection, *, kb_id: int, actor_account_id: int | None, action: str, target: str, reason: str, now: float) -> None:
    if _is_shared_kb(conn, kb_id):
        kb_collab.log_moderation(conn, kb_id=int(kb_id), actor_account_id=actor_account_id, action=action, target=target, reason=reason, now=now)


def _run_in_tx(conn: sqlite3.Connection, fn: Any) -> Any:
    own_tx = not conn.in_transaction
    if own_tx:
        from .db import run_with_busy_retry

        run_with_busy_retry(lambda: conn.execute("BEGIN IMMEDIATE"))
    else:
        conn.execute("SAVEPOINT doc_merge_tx")
    try:
        result = fn()
        if own_tx:
            conn.commit()
        else:
            conn.execute("RELEASE SAVEPOINT doc_merge_tx")
        return result
    except Exception:
        if own_tx:
            conn.rollback()
        else:
            conn.execute("ROLLBACK TO SAVEPOINT doc_merge_tx")
            conn.execute("RELEASE SAVEPOINT doc_merge_tx")
        raise


def compute_set_key(member_ids: Iterable[str]) -> str:
    """Compute a deterministic SHA-256 key over sorted unique member document IDs."""
    canonical = sorted({str(doc_id) for doc_id in member_ids if str(doc_id).strip()})
    return hashlib.sha256("\x1f".join(canonical).encode("utf-8")).hexdigest()


def compute_compiled_content_hash(parts: Sequence[tuple[str, str | None, int]]) -> str:
    """Compute a deterministic composite content hash over ordered ``(document_id, content_hash, position)`` tuples."""
    ordered = sorted(((str(doc_id), str(ch or ""), int(pos)) for doc_id, ch, pos in parts), key=lambda item: (item[2], item[0]))
    payload = json.dumps([[doc_id, ch, pos] for doc_id, ch, pos in ordered], separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def build_compiled_text(parts: Sequence[Mapping[str, Any]]) -> str:
    """Build the compiled document text cache from ordered part records with part separators."""
    blocks: list[str] = []
    for idx, part in enumerate(parts, start=1):
        title = str(part.get("title") or "").strip() or str(part["id"] if "id" in part else part["document_id"])
        raw_text = str(part.get("raw_text") or "")
        blocks.append(f"--- Part {idx}: {title} ---\n{raw_text}")
    return "\n\n".join(blocks)


def _representative_sort_key(doc: Mapping[str, Any]) -> tuple[int, int, int, int, float, str]:
    fetched = doc.get("fetched_at")
    return (
        1 if doc.get("hidden") else 0,
        1 if doc.get("partial") else 0,
        -len(str(doc.get("raw_text") or "")),
        0 if fetched is not None else 1,
        float(fetched) if fetched is not None else 0.0,
        str(doc["id"]),
    )


def select_representative(docs: Sequence[Mapping[str, Any]]) -> str:
    """Select the deterministic representative document ID for a duplicate merge."""
    if not docs:
        raise ValueError("at least one document is required to select a representative")
    winner = min(docs, key=_representative_sort_key)
    return str(winner["id"])


# --- state cache (M2 / M3) ---------------------------------------------------


def rebuild_document_merge_state(conn: sqlite3.Connection, *, kb_id: int | None = None) -> int:
    """Rebuild ``document_merge_state`` purely from ``document_merges`` and ``document_merge_members``. No commit."""
    if kb_id is None:
        conn.execute("DELETE FROM document_merge_state")
        retired_rows = conn.execute("SELECT id, kb_id, compiled_document_id FROM document_merges WHERE split_at IS NOT NULL AND kind='compilation' AND compiled_document_id IS NOT NULL ORDER BY id").fetchall()
        open_merges = conn.execute("SELECT id, kb_id, kind, representative_document_id, compiled_document_id FROM document_merges WHERE split_at IS NULL ORDER BY id").fetchall()
    else:
        conn.execute("DELETE FROM document_merge_state WHERE kb_id=?", (int(kb_id),))
        retired_rows = conn.execute("SELECT id, kb_id, compiled_document_id FROM document_merges WHERE kb_id=? AND split_at IS NOT NULL AND kind='compilation' AND compiled_document_id IS NOT NULL ORDER BY id", (int(kb_id),)).fetchall()
        open_merges = conn.execute("SELECT id, kb_id, kind, representative_document_id, compiled_document_id FROM document_merges WHERE kb_id=? AND split_at IS NULL ORDER BY id", (int(kb_id),)).fetchall()

    written = 0
    for row in retired_rows:
        conn.execute(
            "INSERT INTO document_merge_state (document_id, kb_id, merge_id, role) VALUES (?, ?, ?, 'retired') "
            "ON CONFLICT(document_id) DO UPDATE SET kb_id=excluded.kb_id, merge_id=excluded.merge_id, role='retired'",
            (str(row["compiled_document_id"]), int(row["kb_id"]), int(row["id"])),
        )
        written += 1

    for merge in open_merges:
        merge_id = int(merge["id"])
        merge_kb_id = int(merge["kb_id"])
        kind = str(merge["kind"])
        members = conn.execute("SELECT document_id FROM document_merge_members WHERE merge_id=? ORDER BY position ASC, document_id ASC", (merge_id,)).fetchall()
        if kind == "duplicate":
            rep_id = str(merge["representative_document_id"] or "")
            if rep_id:
                conn.execute("INSERT INTO document_merge_state (document_id, kb_id, merge_id, role) VALUES (?, ?, ?, 'representative')", (rep_id, merge_kb_id, merge_id))
                written += 1
            for member in members:
                doc_id = str(member["document_id"])
                if doc_id == rep_id:
                    continue
                conn.execute("INSERT INTO document_merge_state (document_id, kb_id, merge_id, role) VALUES (?, ?, ?, 'copy')", (doc_id, merge_kb_id, merge_id))
                written += 1
        elif kind == "compilation":
            compiled_id = str(merge["compiled_document_id"] or "")
            if compiled_id:
                conn.execute("INSERT INTO document_merge_state (document_id, kb_id, merge_id, role) VALUES (?, ?, ?, 'compiled')", (compiled_id, merge_kb_id, merge_id))
                written += 1
            for member in members:
                doc_id = str(member["document_id"])
                conn.execute("INSERT INTO document_merge_state (document_id, kb_id, merge_id, role) VALUES (?, ?, ?, 'part')", (doc_id, merge_kb_id, merge_id))
                written += 1
    return written


def get_document_merge_state(conn: sqlite3.Connection, document_id: str) -> dict[str, Any] | None:
    """Return the cached merge state row for ``document_id``, or None."""
    row = conn.execute("SELECT document_id, kb_id, merge_id, role FROM document_merge_state WHERE document_id=?", (str(document_id),)).fetchone()
    return _row_dict(row) if row is not None else None


# --- exclusions --------------------------------------------------------------


def add_exclusion(conn: sqlite3.Connection, *, kb_id: int, member_ids: Iterable[str], content_hashes: Mapping[str, str | None], source: str, now: float | None = None) -> int:
    """Record a merge exclusion for an exact member set and its content hashes. No commit."""
    if source not in EXCLUSION_SOURCES:
        raise ValueError(f"unknown exclusion source: {source!r}")
    sorted_ids = sorted({str(x) for x in member_ids if str(x).strip()})
    if not sorted_ids:
        raise ValueError("exclusion requires at least one member")
    ts = time.time() if now is None else float(now)
    hashes = {doc_id: str(content_hashes.get(doc_id) or "") for doc_id in sorted_ids}
    cur = conn.execute(
        "INSERT INTO document_merge_exclusions (kb_id, set_key, member_ids, content_hashes, source, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (int(kb_id), compute_set_key(sorted_ids), _dumps(sorted_ids), _dumps(hashes), source, ts),
    )
    return int(cur.lastrowid or 0)


def has_active_exclusion(conn: sqlite3.Connection, *, kb_id: int, member_ids: Iterable[str], current_content_hashes: Mapping[str, str | None] | None = None) -> bool:
    """Return True when an exclusion for ``member_ids`` matches all current member content hashes."""
    sorted_ids = sorted({str(x) for x in member_ids if str(x).strip()})
    if not sorted_ids:
        return False
    rows = conn.execute("SELECT content_hashes FROM document_merge_exclusions WHERE kb_id=? AND set_key=?", (int(kb_id), compute_set_key(sorted_ids))).fetchall()
    if not rows:
        return False
    if current_content_hashes is None:
        ph = ",".join("?" for _ in sorted_ids)
        doc_rows = conn.execute(f"SELECT id, content_hash FROM documents WHERE kb_id=? AND id IN ({ph})", (int(kb_id), *sorted_ids)).fetchall()
        current_hashes = {str(r["id"]): str(r["content_hash"] or "") for r in doc_rows}
    else:
        current_hashes = {doc_id: str(current_content_hashes.get(doc_id) or "") for doc_id in sorted_ids}
    if len(current_hashes) != len(sorted_ids):
        return False
    for row in rows:
        excl_hashes = _loads(row["content_hashes"], {})
        if isinstance(excl_hashes, dict) and all(str(excl_hashes.get(doc_id) or "") == current_hashes[doc_id] for doc_id in sorted_ids):
            return True
    return False


def list_exclusions(conn: sqlite3.Connection, *, kb_id: int) -> list[dict[str, Any]]:
    """List recorded merge exclusions for one knowledge base."""
    rows = conn.execute("SELECT * FROM document_merge_exclusions WHERE kb_id=? ORDER BY id", (int(kb_id),)).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = _row_dict(r)
        item["member_ids"] = list(_loads(r["member_ids"], []))
        item["content_hashes"] = dict(_loads(r["content_hashes"], {}))
        out.append(item)
    return out


# --- invariants --------------------------------------------------------------


def _fetch_documents(conn: sqlite3.Connection, member_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
    if not member_ids:
        return {}
    ph = ",".join("?" for _ in member_ids)
    rows = conn.execute(
        f"SELECT id, kb_id, url, canonical_url, title, author, published_at, fetched_at, raw_text, source_type, content_hash, lang, partial, hidden, extraction_status FROM documents WHERE id IN ({ph})",
        tuple(member_ids),
    ).fetchall()
    return {str(r["id"]): _row_dict(r) for r in rows}


def check_merge_invariants(conn: sqlite3.Connection, *, kb_id: int, kind: str, member_ids: Sequence[str], allow_supersede: bool = False) -> tuple[bool, str | None, int | None]:
    """Check Section 6.2 hard invariants. Return ``(ok, fail_reason, supersedes_merge_id)``."""
    if kind not in MERGE_KINDS:
        return False, "invalid_kind", None
    unique_ids = _normalize_member_ids(member_ids)
    if len(unique_ids) < 2 or len(unique_ids) != len(list(member_ids)):
        return False, "invalid_member_set", None

    docs_by_id = _fetch_documents(conn, unique_ids)
    if len(docs_by_id) != len(unique_ids):
        return False, "document_not_found", None
    for doc_id in unique_ids:
        doc = docs_by_id[doc_id]
        if int(doc["kb_id"]) != int(kb_id):
            return False, "cross_kb", None
        if str(doc.get("source_type") or "") == COMPILED_SOURCE_TYPE:
            return False, "nested_compilation", None
        if str(doc.get("extraction_status") or "extracted") == "pending":
            return False, "extraction_pending", None

    if kind == "compilation":
        if any(int(docs_by_id[doc_id].get("hidden") or 0) == 1 for doc_id in unique_ids):
            return False, "hidden_part_in_compilation", None
    elif all(int(docs_by_id[doc_id].get("hidden") or 0) == 1 for doc_id in unique_ids):
        return False, "all_members_hidden", None

    current_hashes = {doc_id: str(docs_by_id[doc_id].get("content_hash") or "") for doc_id in unique_ids}
    if has_active_exclusion(conn, kb_id=int(kb_id), member_ids=unique_ids, current_content_hashes=current_hashes):
        return False, "merge_excluded", None

    ph = ",".join("?" for _ in unique_ids)
    open_rows = conn.execute(
        f"SELECT DISTINCT m.id, m.kind FROM document_merges m JOIN document_merge_members mm ON mm.merge_id = m.id WHERE m.split_at IS NULL AND mm.document_id IN ({ph})",
        tuple(unique_ids),
    ).fetchall()
    supersedes_id: int | None = None
    if open_rows:
        if not allow_supersede or len(open_rows) > 1 or str(open_rows[0]["kind"]) != kind:
            return False, "member_already_merged", None
        existing_id = int(open_rows[0]["id"])
        existing_members = {str(r[0]) for r in conn.execute("SELECT document_id FROM document_merge_members WHERE merge_id=?", (existing_id,)).fetchall()}
        if not (existing_members < set(unique_ids)):
            return False, "member_already_merged", None
        supersedes_id = existing_id

    return True, None, supersedes_id


# --- candidates --------------------------------------------------------------


def _candidate_dict(row: sqlite3.Row) -> dict[str, Any]:
    item = _row_dict(row)
    item["member_ids"] = list(_loads(row["member_ids"], []))
    item["signals"] = _loads(row["signals"], [])
    return item


def create_candidate(conn: sqlite3.Connection, *, kb_id: int, member_ids: Iterable[str], signals: Any, parent_proposal_id: int | None = None, now: float | None = None) -> int | None:
    """Insert an open merge candidate and return its ID, or None if an identical open candidate exists. No commit."""
    sorted_ids = sorted({str(x) for x in member_ids if str(x).strip()})
    if len(sorted_ids) < 2:
        raise ValueError("candidate requires at least two distinct documents")
    set_key = compute_set_key(sorted_ids)
    ts = time.time() if now is None else float(now)
    try:
        cur = conn.execute(
            "INSERT INTO document_merge_candidates (kb_id, set_key, member_ids, signals, parent_proposal_id, status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, 'open', ?, ?)",
            (int(kb_id), set_key, _dumps(sorted_ids), _dumps(signals), parent_proposal_id, ts, ts),
        )
    except sqlite3.IntegrityError as exc:
        if "UNIQUE" in str(exc).upper():
            return None
        raise
    return int(cur.lastrowid or 0)


def get_candidate(conn: sqlite3.Connection, candidate_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM document_merge_candidates WHERE id=?", (int(candidate_id),)).fetchone()
    return _candidate_dict(row) if row is not None else None


def find_open_candidate_by_set_key(conn: sqlite3.Connection, *, kb_id: int, set_key: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM document_merge_candidates WHERE kb_id=? AND set_key=? AND status='open'", (int(kb_id), set_key)).fetchone()
    return _candidate_dict(row) if row is not None else None


def list_candidates(conn: sqlite3.Connection, *, kb_id: int | None = None, status: str | None = None, open_only: bool = False, limit: int | None = None) -> list[dict[str, Any]]:
    where: list[str] = []
    params: list[Any] = []
    if kb_id is not None:
        where.append("kb_id=?")
        params.append(int(kb_id))
    if status is not None:
        where.append("status=?")
        params.append(status)
    elif open_only:
        where.append("status='open'")
    sql = "SELECT * FROM document_merge_candidates" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY created_at DESC, id DESC"
    if limit is not None and limit > 0:
        sql += f" LIMIT {int(limit)}"
    return [_candidate_dict(r) for r in conn.execute(sql, tuple(params)).fetchall()]


def set_candidate_status(conn: sqlite3.Connection, candidate_id: int, status: str, *, close_reason: str | None = None, expect: str | None = None, now: float | None = None) -> bool:
    """Update candidate status and optional close_reason. No commit."""
    if status not in CANDIDATE_STATUSES:
        raise ValueError(f"unknown candidate status: {status!r}")
    ts = time.time() if now is None else float(now)
    sets = ["status=?", "updated_at=?"]
    params: list[Any] = [status, ts]
    if close_reason is not None:
        sets.append("close_reason=?")
        params.append(close_reason)
    where = "id=?"
    params.append(int(candidate_id))
    if expect is not None:
        where += " AND status=?"
        params.append(expect)
    return conn.execute(f"UPDATE document_merge_candidates SET {', '.join(sets)} WHERE {where}", tuple(params)).rowcount > 0


# --- proposals ---------------------------------------------------------------


def _proposal_dict(row: sqlite3.Row) -> dict[str, Any]:
    item = _row_dict(row)
    item["member_ids"] = list(_loads(row["member_ids"], []))
    item["member_content_hashes"] = dict(_loads(row["member_content_hashes"], {}))
    item["order"] = list(_loads(row["order"], [])) if row["order"] is not None else None
    item["judgement"] = _loads(row["judgement"], {})
    return item


def create_proposal(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    candidate_id: int | None = None,
    kind: str,
    member_ids: Sequence[str],
    member_content_hashes: Mapping[str, str | None],
    order: Sequence[str] | None = None,
    title: str | None = None,
    merge_id: int | None = None,
    judgement: Mapping[str, Any] | None = None,
    directional_relation: str | None = None,
    provider: str | None = None,
    model: str | None = None,
    prompt_version: str | None = None,
    status: str = "open",
    now: float | None = None,
) -> int:
    """Insert a merge or split proposal row and return its ID. No commit."""
    if kind not in PROPOSAL_KINDS:
        raise ValueError(f"unknown proposal kind: {kind!r}")
    if status not in PROPOSAL_STATUSES:
        raise ValueError(f"unknown proposal status: {status!r}")
    normalized_ids = _normalize_member_ids(member_ids)
    hashes = {doc_id: str(member_content_hashes.get(doc_id) or "") for doc_id in normalized_ids}
    order_json = _dumps(list(order)) if order is not None else None
    judgement_obj = dict(judgement or {})
    dir_rel = directional_relation if directional_relation is not None else judgement_obj.get("directional_relation")
    ts = time.time() if now is None else float(now)
    decided_at = ts if status in ("applied", "rejected", "invalid", "expired") else None
    cur = conn.execute(
        'INSERT INTO document_merge_proposals (kb_id, candidate_id, kind, member_ids, member_content_hashes, "order", title, merge_id, judgement, directional_relation, provider, model, prompt_version, status, created_at, decided_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
        (int(kb_id), candidate_id, kind, _dumps(normalized_ids), _dumps(hashes), order_json, title, merge_id, _dumps(judgement_obj), dir_rel, provider, model, prompt_version, status, ts, decided_at),
    )
    return int(cur.lastrowid or 0)


def get_proposal(conn: sqlite3.Connection, proposal_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM document_merge_proposals WHERE id=?", (int(proposal_id),)).fetchone()
    return _proposal_dict(row) if row is not None else None


def list_proposals(conn: sqlite3.Connection, *, kb_id: int | None = None, status: str | None = None, kind: str | None = None, limit: int | None = None) -> list[dict[str, Any]]:
    where: list[str] = []
    params: list[Any] = []
    if kb_id is not None:
        where.append("kb_id=?")
        params.append(int(kb_id))
    if status is not None:
        where.append("status=?")
        params.append(status)
    if kind is not None:
        where.append("kind=?")
        params.append(kind)
    sql = "SELECT * FROM document_merge_proposals" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY created_at DESC, id DESC"
    if limit is not None and limit > 0:
        sql += f" LIMIT {int(limit)}"
    return [_proposal_dict(r) for r in conn.execute(sql, tuple(params)).fetchall()]


def set_proposal_status(conn: sqlite3.Connection, proposal_id: int, status: str, *, expect: str | None = None, now: float | None = None) -> bool:
    """Update proposal status and set ``decided_at`` for terminal statuses. No commit."""
    if status not in PROPOSAL_STATUSES:
        raise ValueError(f"unknown proposal status: {status!r}")
    ts = time.time() if now is None else float(now)
    decided = ts if status in ("applied", "rejected", "invalid", "expired") else None
    sets = ["status=?"]
    params: list[Any] = [status]
    if decided is not None:
        sets.append("decided_at=?")
        params.append(decided)
    where = "id=?"
    params.append(int(proposal_id))
    if expect is not None:
        where += " AND status=?"
        params.append(expect)
    return conn.execute(f"UPDATE document_merge_proposals SET {', '.join(sets)} WHERE {where}", tuple(params)).rowcount > 0


# --- merges and lifecycle ----------------------------------------------------


def _merge_dict(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    item = _row_dict(row)
    members = conn.execute("SELECT merge_id, document_id, position, content_hash_at_apply FROM document_merge_members WHERE merge_id=? ORDER BY position ASC, document_id ASC", (int(row["id"]),)).fetchall()
    item["members"] = [_row_dict(m) for m in members]
    return item


def get_merge(conn: sqlite3.Connection, merge_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM document_merges WHERE id=?", (int(merge_id),)).fetchone()
    return _merge_dict(conn, row) if row is not None else None


def list_merges(conn: sqlite3.Connection, *, kb_id: int | None = None, open_only: bool | None = None, limit: int | None = None) -> list[dict[str, Any]]:
    where: list[str] = []
    params: list[Any] = []
    if kb_id is not None:
        where.append("kb_id=?")
        params.append(int(kb_id))
    if open_only is True:
        where.append("split_at IS NULL")
    elif open_only is False:
        where.append("split_at IS NOT NULL")
    sql = "SELECT * FROM document_merges" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY applied_at DESC, id DESC"
    if limit is not None and limit > 0:
        sql += f" LIMIT {int(limit)}"
    return [_merge_dict(conn, r) for r in conn.execute(sql, tuple(params)).fetchall()]


def open_merge_for_document(conn: sqlite3.Connection, document_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT m.* FROM document_merges m JOIN document_merge_members mm ON mm.merge_id = m.id WHERE m.split_at IS NULL AND mm.document_id=? LIMIT 1",
        (str(document_id),),
    ).fetchone()
    if row is None:
        row = conn.execute("SELECT * FROM document_merges WHERE split_at IS NULL AND compiled_document_id=? LIMIT 1", (str(document_id),)).fetchone()
    return _merge_dict(conn, row) if row is not None else None


def _insert_compiled_document(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    title: str,
    part_docs: Sequence[Mapping[str, Any]],
    now: float,
    hidden: int = 0,
    supersedes_merge_id: int | None = None,
) -> tuple[str, str]:
    compiled_id = new_id("doc")
    ordered_tuples = [(str(d["id"]), str(d.get("content_hash") or ""), idx) for idx, d in enumerate(part_docs)]
    composite_hash = compute_compiled_content_hash(ordered_tuples)
    compiled_text = build_compiled_text(part_docs)
    lang = next((str(d["lang"]) for d in part_docs if d.get("lang")), None)
    meta = json.dumps({"compilation_parts": [str(d["id"]) for d in part_docs], "supersedes_merge_id": supersedes_merge_id}, ensure_ascii=False)
    conn.execute(
        "INSERT INTO documents (id, kb_id, url, canonical_url, title, author, published_at, fetched_at, raw_text, source_type, content_hash, lang, partial, meta, minhash, detail, detail_format, detail_html, seen, pinned, hidden, extraction_status, raw_chars) "
        "VALUES (?, ?, NULL, NULL, ?, NULL, NULL, ?, ?, ?, ?, ?, 0, ?, NULL, NULL, 'adoc', NULL, 1, 0, ?, 'extracted', ?)",
        (compiled_id, int(kb_id), title, now, compiled_text, COMPILED_SOURCE_TYPE, composite_hash, lang, meta, int(bool(hidden)), len(compiled_text)),
    )
    return compiled_id, composite_hash


def _insert_merge_rows(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    kind: str,
    proposal_id: int | None,
    representative_document_id: str | None,
    compiled_document_id: str | None,
    ordered_docs: Sequence[Mapping[str, Any]],
    applied_at: float,
    applied_by: int | None,
    supersedes: int | None,
) -> int:
    cur = conn.execute(
        "INSERT INTO document_merges (kb_id, kind, proposal_id, representative_document_id, compiled_document_id, applied_at, applied_by, supersedes) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (int(kb_id), kind, proposal_id, representative_document_id, compiled_document_id, applied_at, applied_by, supersedes),
    )
    merge_id = int(cur.lastrowid or 0)
    for pos, doc in enumerate(ordered_docs):
        conn.execute(
            "INSERT INTO document_merge_members (merge_id, document_id, position, content_hash_at_apply) VALUES (?, ?, ?, ?)",
            (merge_id, str(doc["id"]), pos, str(doc.get("content_hash") or "")),
        )
    try:
        if kind == "duplicate":
            assert representative_document_id is not None
            conn.execute("INSERT INTO document_merge_state (document_id, kb_id, merge_id, role) VALUES (?, ?, ?, 'representative')", (representative_document_id, int(kb_id), merge_id))
            for doc in ordered_docs:
                doc_id = str(doc["id"])
                if doc_id == representative_document_id:
                    continue
                conn.execute("INSERT INTO document_merge_state (document_id, kb_id, merge_id, role) VALUES (?, ?, ?, 'copy')", (doc_id, int(kb_id), merge_id))
        else:
            assert compiled_document_id is not None
            conn.execute("INSERT INTO document_merge_state (document_id, kb_id, merge_id, role) VALUES (?, ?, ?, 'compiled')", (compiled_document_id, int(kb_id), merge_id))
            for doc in ordered_docs:
                conn.execute("INSERT INTO document_merge_state (document_id, kb_id, merge_id, role) VALUES (?, ?, ?, 'part')", (str(doc["id"]), int(kb_id), merge_id))
    except sqlite3.IntegrityError as exc:
        raise MergeConflictError(f"member conflict enforced by document_merge_state primary key: {exc}") from exc
    return merge_id


def _retire_superseded_merge_in_tx(conn: sqlite3.Connection, old_merge_id: int, *, actor_account_id: int | None, now: float) -> None:
    old = conn.execute("SELECT id, kind, compiled_document_id FROM document_merges WHERE id=? AND split_at IS NULL", (int(old_merge_id),)).fetchone()
    if old is None:
        return
    conn.execute("UPDATE document_merges SET split_at=?, split_by=?, split_reason='superseded' WHERE id=? AND split_at IS NULL", (now, actor_account_id, int(old_merge_id)))
    if str(old["kind"]) == "compilation" and old["compiled_document_id"]:
        conn.execute(
            "UPDATE document_merge_state SET role='retired' WHERE document_id=? AND merge_id=?",
            (str(old["compiled_document_id"]), int(old_merge_id)),
        )
    conn.execute("DELETE FROM document_merge_state WHERE merge_id=? AND role != 'retired'", (int(old_merge_id),))


def apply_merge(conn: sqlite3.Connection, *, proposal_id: int, actor_account_id: int | None = None, now: float | None = None) -> dict[str, Any]:
    """Apply an open merge proposal atomically inside ``BEGIN IMMEDIATE`` (Section 7.2)."""
    ts = time.time() if now is None else float(now)

    def _op() -> dict[str, Any]:
        proposal = get_proposal(conn, proposal_id)
        if proposal is None:
            raise ProposalNotFoundError(f"proposal {proposal_id} not found")
        if proposal["status"] != "open":
            raise ProposalAlreadyDecidedError(f"proposal {proposal_id} has status {proposal['status']}")
        if proposal["kind"] == "split":
            if proposal["merge_id"] is None:
                raise MergeInvariantError("merge_invariant_failed", "split proposal has no merge_id")
            result = split_merge(conn, merge_id=int(proposal["merge_id"]), reason="proposal", actor_account_id=actor_account_id, now=ts)
            set_proposal_status(conn, proposal_id, "applied", expect="open", now=ts)
            return result

        kb_id = int(proposal["kb_id"])
        kind = str(proposal["kind"])
        member_ids = list(proposal["member_ids"])
        expected_hashes = dict(proposal["member_content_hashes"])
        docs_by_id = _fetch_documents(conn, member_ids)

        for doc_id in member_ids:
            doc = docs_by_id.get(doc_id)
            if doc is None or int(doc["kb_id"]) != kb_id:
                raise ProposalStaleError(f"proposal {proposal_id} is stale: document {doc_id} missing or moved")
            actual_hash = str(doc.get("content_hash") or "")
            expected_hash = str(expected_hashes.get(doc_id) or "")
            if actual_hash != expected_hash:
                raise ProposalStaleError(f"proposal {proposal_id} is stale: content_hash changed for {doc_id}")

        ok, fail_reason, supersedes_id = check_merge_invariants(conn, kb_id=kb_id, kind=kind, member_ids=member_ids, allow_supersede=True)
        if not ok:
            if fail_reason == "member_already_merged":
                raise MergeConflictError("one or more members already belong to an open merge")
            raise MergeInvariantError(fail_reason or "merge_invariant_failed", f"merge invariant failed: {fail_reason}")

        if supersedes_id is not None:
            _retire_superseded_merge_in_tx(conn, supersedes_id, actor_account_id=actor_account_id, now=ts)

        if kind == "duplicate":
            ordered_docs = [docs_by_id[doc_id] for doc_id in member_ids]
            rep_id = select_representative(ordered_docs)
            merge_id = _insert_merge_rows(
                conn,
                kb_id=kb_id,
                kind="duplicate",
                proposal_id=proposal_id,
                representative_document_id=rep_id,
                compiled_document_id=None,
                ordered_docs=ordered_docs,
                applied_at=ts,
                applied_by=actor_account_id,
                supersedes=supersedes_id,
            )
        else:
            order_list = proposal.get("order")
            if isinstance(order_list, list) and len(order_list) == len(member_ids) and set(order_list) == set(member_ids):
                ordered_ids = [str(x) for x in order_list]
            else:
                ordered_ids = member_ids
            ordered_docs = [docs_by_id[doc_id] for doc_id in ordered_ids]
            comp_title = str(proposal.get("title") or "").strip() or str(ordered_docs[0].get("title") or "").strip() or "Compilation"
            compiled_id, _ = _insert_compiled_document(conn, kb_id=kb_id, title=comp_title, part_docs=ordered_docs, now=ts, hidden=0, supersedes_merge_id=supersedes_id)
            merge_id = _insert_merge_rows(
                conn,
                kb_id=kb_id,
                kind="compilation",
                proposal_id=proposal_id,
                representative_document_id=None,
                compiled_document_id=compiled_id,
                ordered_docs=ordered_docs,
                applied_at=ts,
                applied_by=actor_account_id,
                supersedes=supersedes_id,
            )

        set_proposal_status(conn, proposal_id, "applied", expect="open", now=ts)
        _log_shared_moderation(conn, kb_id=kb_id, actor_account_id=actor_account_id, action="document_merge_apply", target=str(merge_id), reason=kind, now=ts)
        merge = get_merge(conn, merge_id)
        assert merge is not None
        return merge

    return _run_in_tx(conn, _op)


def split_merge(conn: sqlite3.Connection, *, merge_id: int, reason: str, actor_account_id: int | None = None, now: float | None = None) -> dict[str, Any]:
    """Close an open merge, rebuild state cache, retire any compiled document, and write exclusions only for person/proposal splits."""
    if reason not in SPLIT_REASONS:
        raise ValueError(f"unknown split reason: {reason!r}")
    ts = time.time() if now is None else float(now)

    def _op() -> dict[str, Any]:
        merge = get_merge(conn, merge_id)
        if merge is None:
            raise MergeNotFoundError(f"merge {merge_id} not found")
        if merge["split_at"] is not None:
            raise MergeAlreadySplitError(f"merge {merge_id} is already split")

        kb_id = int(merge["kb_id"])
        conn.execute("UPDATE document_merges SET split_at=?, split_by=?, split_reason=? WHERE id=? AND split_at IS NULL", (ts, actor_account_id, reason, int(merge_id)))
        rebuild_document_merge_state(conn, kb_id=kb_id)

        if reason in ("person", "proposal"):
            member_ids = [str(m["document_id"]) for m in merge["members"]]
            docs_by_id = _fetch_documents(conn, member_ids)
            hashes = {
                str(m["document_id"]): str(docs_by_id[str(m["document_id"])]["content_hash"] or "") if str(m["document_id"]) in docs_by_id else str(m["content_hash_at_apply"] or "")
                for m in merge["members"]
            }
            add_exclusion(conn, kb_id=kb_id, member_ids=member_ids, content_hashes=hashes, source="split", now=ts)

        _log_shared_moderation(conn, kb_id=kb_id, actor_account_id=actor_account_id, action="document_merge_split", target=str(merge_id), reason=reason, now=ts)
        updated = get_merge(conn, merge_id)
        assert updated is not None
        return updated

    return _run_in_tx(conn, _op)


# --- verdicts and follow-up subset candidate (Section 7.1) ------------------


def record_verdict(conn: sqlite3.Connection, *, proposal_id: int, account_id: int, verdict: str, note: str | None = None, now: float | None = None) -> dict[str, Any]:
    """Record a person's verdict on an open proposal and execute apply/reject side effects."""
    if verdict not in VERDICTS:
        raise ValueError(f"unknown verdict: {verdict!r}")
    if note is not None and len(note) > NOTE_MAX:
        raise ValueError(f"note is longer than {NOTE_MAX} characters")
    ts = time.time() if now is None else float(now)

    def _op() -> dict[str, Any]:
        proposal = get_proposal(conn, proposal_id)
        if proposal is None:
            raise ProposalNotFoundError(f"proposal {proposal_id} not found")
        if proposal["status"] != "open":
            raise ProposalAlreadyDecidedError(f"proposal {proposal_id} has status {proposal['status']}")

        conn.execute(
            "INSERT INTO document_merge_verdicts (proposal_id, account_id, verdict, note, created_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(proposal_id, account_id) DO UPDATE SET verdict=excluded.verdict, note=excluded.note, created_at=excluded.created_at",
            (int(proposal_id), int(account_id), verdict, note, ts),
        )

        if verdict == "unsure":
            return {"proposal_id": int(proposal_id), "verdict": "unsure", "status": "open", "merge": None, "followup_candidate_id": None}

        if verdict == "apply":
            merge = apply_merge(conn, proposal_id=int(proposal_id), actor_account_id=int(account_id), now=ts)
            return {"proposal_id": int(proposal_id), "verdict": "apply", "status": "applied", "merge": merge, "followup_candidate_id": None}

        # Reject verdict: close proposal, write exclusion (for merge proposals), and create at most one follow-up subset candidate when >=3 members and not already a follow-up.
        set_proposal_status(conn, int(proposal_id), "rejected", expect="open", now=ts)
        followup_id: int | None = None
        if proposal["kind"] in ("duplicate", "compilation"):
            member_ids = list(proposal["member_ids"])
            add_exclusion(conn, kb_id=int(proposal["kb_id"]), member_ids=member_ids, content_hashes=proposal["member_content_hashes"], source="reject", now=ts)
            is_followup = False
            if proposal["candidate_id"] is not None:
                cand = get_candidate(conn, int(proposal["candidate_id"]))
                if cand is not None and cand.get("parent_proposal_id") is not None:
                    is_followup = True
            already_spawned = conn.execute("SELECT 1 FROM document_merge_candidates WHERE parent_proposal_id=? LIMIT 1", (int(proposal_id),)).fetchone() is not None
            if len(member_ids) >= 3 and not is_followup and not already_spawned:
                followup_id = create_candidate(
                    conn,
                    kb_id=int(proposal["kb_id"]),
                    member_ids=member_ids,
                    signals={"followup_from_proposal_id": int(proposal_id), "rejected_members": member_ids, "verdict_note": note},
                    parent_proposal_id=int(proposal_id),
                    now=ts,
                )
        return {"proposal_id": int(proposal_id), "verdict": "reject", "status": "rejected", "merge": None, "followup_candidate_id": followup_id}

    return _run_in_tx(conn, _op)


def verdicts_of_proposal(conn: sqlite3.Connection, proposal_id: int) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM document_merge_verdicts WHERE proposal_id=? ORDER BY created_at ASC, account_id ASC", (int(proposal_id),)).fetchall()
    return [_row_dict(r) for r in rows]


# --- lifecycle hooks (Section 7.4) -------------------------------------------


def handle_contribution_revision(conn: sqlite3.Connection, old_copy_id: str, new_copy_id: str, *, kb_id: int | None = None, now: float | None = None) -> list[dict[str, Any]]:
    """Atomically transition open merges containing ``old_copy_id`` to a superseded successor substituting ``new_copy_id``."""
    ts = time.time() if now is None else float(now)

    def _op() -> list[dict[str, Any]]:
        sql = "SELECT m.* FROM document_merges m JOIN document_merge_members mm ON mm.merge_id = m.id WHERE m.split_at IS NULL AND mm.document_id=?"
        params: list[Any] = [str(old_copy_id)]
        if kb_id is not None:
            sql += " AND m.kb_id=?"
            params.append(int(kb_id))
        open_rows = conn.execute(sql + " ORDER BY m.id", tuple(params)).fetchall()
        if not open_rows:
            return []

        created: list[dict[str, Any]] = []
        for old_merge in open_rows:
            old_id = int(old_merge["id"])
            merge_kb_id = int(old_merge["kb_id"])
            kind = str(old_merge["kind"])
            member_rows = conn.execute("SELECT document_id, position FROM document_merge_members WHERE merge_id=? ORDER BY position ASC", (old_id,)).fetchall()
            ordered_ids = [str(new_copy_id) if str(r["document_id"]) == str(old_copy_id) else str(r["document_id"]) for r in member_rows]
            docs_by_id = _fetch_documents(conn, ordered_ids)
            if len(docs_by_id) != len(ordered_ids):
                missing = [doc_id for doc_id in ordered_ids if doc_id not in docs_by_id]
                raise MergeInvariantError("document_not_found", f"revision successor missing documents: {missing}")
            ordered_docs = [docs_by_id[doc_id] for doc_id in ordered_ids]

            _retire_superseded_merge_in_tx(conn, old_id, actor_account_id=None, now=ts)

            if kind == "duplicate":
                new_rep_id = select_representative(ordered_docs)
                new_merge_id = _insert_merge_rows(
                    conn,
                    kb_id=merge_kb_id,
                    kind="duplicate",
                    proposal_id=old_merge["proposal_id"],
                    representative_document_id=new_rep_id,
                    compiled_document_id=None,
                    ordered_docs=ordered_docs,
                    applied_at=ts,
                    applied_by=None,
                    supersedes=old_id,
                )
            else:
                old_comp_row = conn.execute("SELECT title FROM document_merges dm LEFT JOIN documents d ON d.id = dm.compiled_document_id WHERE dm.id=?", (old_id,)).fetchone()
                comp_title = str(old_comp_row["title"] or "").strip() if old_comp_row is not None else ""
                if not comp_title:
                    comp_title = str(ordered_docs[0].get("title") or "").strip() or "Compilation"
                compiled_hidden = 1 if any(int(d.get("hidden") or 0) == 1 for d in ordered_docs) else 0
                new_compiled_id, _ = _insert_compiled_document(conn, kb_id=merge_kb_id, title=comp_title, part_docs=ordered_docs, now=ts, hidden=compiled_hidden, supersedes_merge_id=old_id)
                new_merge_id = _insert_merge_rows(
                    conn,
                    kb_id=merge_kb_id,
                    kind="compilation",
                    proposal_id=old_merge["proposal_id"],
                    representative_document_id=None,
                    compiled_document_id=new_compiled_id,
                    ordered_docs=ordered_docs,
                    applied_at=ts,
                    applied_by=None,
                    supersedes=old_id,
                )

            rebuild_document_merge_state(conn, kb_id=merge_kb_id)
            _log_shared_moderation(conn, kb_id=merge_kb_id, actor_account_id=None, action="document_merge_revision", target=str(new_merge_id), reason=f"supersedes:{old_id}", now=ts)
            merge_obj = get_merge(conn, new_merge_id)
            assert merge_obj is not None
            created.append(merge_obj)
        return created

    return _run_in_tx(conn, _op)


def handle_member_purge(conn: sqlite3.Connection, doc_ids: Sequence[str], reason: str, *, kb_id: int | None = None, now: float | None = None) -> list[dict[str, Any]]:
    """Update open merges before ``doc_ids`` are purged. Ignore ``contribution_revised``."""
    unique_purged = _normalize_member_ids(doc_ids)
    if not unique_purged or reason == "contribution_revised":
        return []
    ts = time.time() if now is None else float(now)
    purged_set = set(unique_purged)

    def _op() -> list[dict[str, Any]]:
        ph = ",".join("?" for _ in unique_purged)
        kb_clause = " AND m.kb_id=?" if kb_id is not None else ""
        params: list[Any] = [*unique_purged, *unique_purged]
        if kb_id is not None:
            params.append(int(kb_id))
        open_rows = conn.execute(
            f"SELECT DISTINCT m.* FROM document_merges m LEFT JOIN document_merge_members mm ON mm.merge_id = m.id "
            f"WHERE m.split_at IS NULL AND (mm.document_id IN ({ph}) OR m.compiled_document_id IN ({ph})){kb_clause} ORDER BY m.id",
            tuple(params),
        ).fetchall()

        results: list[dict[str, Any]] = []
        affected_kbs: set[int] = set()
        for merge in open_rows:
            merge_id = int(merge["id"])
            merge_kb_id = int(merge["kb_id"])
            affected_kbs.add(merge_kb_id)
            kind = str(merge["kind"])
            member_rows = conn.execute("SELECT document_id, position FROM document_merge_members WHERE merge_id=? ORDER BY position ASC, document_id ASC", (merge_id,)).fetchall()
            remaining_ids = [str(r["document_id"]) for r in member_rows if str(r["document_id"]) not in purged_set]

            if kind == "duplicate" and len(remaining_ids) >= 2 and str(merge["compiled_document_id"] or "") not in purged_set:
                docs_by_id = _fetch_documents(conn, remaining_ids)
                remaining_docs = [docs_by_id[doc_id] for doc_id in remaining_ids if doc_id in docs_by_id]
                if len(remaining_docs) >= 2:
                    _retire_superseded_merge_in_tx(conn, merge_id, actor_account_id=None, now=ts)
                    new_rep_id = select_representative(remaining_docs)
                    new_merge_id = _insert_merge_rows(
                        conn,
                        kb_id=merge_kb_id,
                        kind="duplicate",
                        proposal_id=merge["proposal_id"],
                        representative_document_id=new_rep_id,
                        compiled_document_id=None,
                        ordered_docs=remaining_docs,
                        applied_at=ts,
                        applied_by=None,
                        supersedes=merge_id,
                    )
                    _log_shared_moderation(conn, kb_id=merge_kb_id, actor_account_id=None, action="document_merge_member_purge", target=str(new_merge_id), reason=reason, now=ts)
                    results.append({"merge_id": new_merge_id, "action": "superseded", "supersedes": merge_id})
                    continue

            conn.execute("UPDATE document_merges SET split_at=?, split_by=NULL, split_reason='member_purged' WHERE id=? AND split_at IS NULL", (ts, merge_id))
            _log_shared_moderation(conn, kb_id=merge_kb_id, actor_account_id=None, action="document_merge_member_purge", target=str(merge_id), reason=reason, now=ts)
            results.append({"merge_id": merge_id, "action": "closed", "split_reason": "member_purged"})

        for affected_kb in sorted(affected_kbs):
            rebuild_document_merge_state(conn, kb_id=affected_kb)
        conn.execute(f"DELETE FROM document_merge_state WHERE document_id IN ({ph}) AND role = 'retired'", tuple(unique_purged))

        # Clean up open candidates referencing purged documents so stale candidates do not linger.
        cand_sql = "SELECT id, member_ids FROM document_merge_candidates WHERE status='open'" + (" AND kb_id=?" if kb_id is not None else "")
        cand_params = (int(kb_id),) if kb_id is not None else ()
        for crow in conn.execute(cand_sql, cand_params).fetchall():
            c_members = set(_loads(crow["member_ids"], []))
            if c_members & purged_set:
                set_candidate_status(conn, int(crow["id"]), "closed", close_reason="member_purged", expect="open", now=ts)

        return results

    return _run_in_tx(conn, _op)


def handle_member_hidden_change(conn: sqlite3.Connection, doc_id: str, hidden: bool, *, kb_id: int | None = None, now: float | None = None) -> list[dict[str, Any]]:
    """Update open merges when a member's ``hidden`` flag changes (Section 7.4)."""
    is_hidden = 1 if hidden else 0
    ts = time.time() if now is None else float(now)

    def _op() -> list[dict[str, Any]]:
        sql = "SELECT m.* FROM document_merges m JOIN document_merge_members mm ON mm.merge_id = m.id WHERE m.split_at IS NULL AND mm.document_id=?"
        params: list[Any] = [str(doc_id)]
        if kb_id is not None:
            sql += " AND m.kb_id=?"
            params.append(int(kb_id))
        open_rows = conn.execute(sql + " ORDER BY m.id", tuple(params)).fetchall()
        if not open_rows:
            return []

        outcomes: list[dict[str, Any]] = []
        for merge in open_rows:
            merge_id = int(merge["id"])
            merge_kb_id = int(merge["kb_id"])
            kind = str(merge["kind"])
            member_rows = conn.execute("SELECT document_id FROM document_merge_members WHERE merge_id=? ORDER BY position ASC, document_id ASC", (merge_id,)).fetchall()
            member_ids = [str(r["document_id"]) for r in member_rows]
            docs_by_id = _fetch_documents(conn, member_ids)
            if str(doc_id) in docs_by_id:
                docs_by_id[str(doc_id)]["hidden"] = is_hidden
            ordered_docs = [docs_by_id[m_id] for m_id in member_ids if m_id in docs_by_id]
            if not ordered_docs:
                continue

            if kind == "duplicate":
                rep_id = str(merge["representative_document_id"] or "")
                rep_doc = docs_by_id.get(rep_id)
                rep_hidden = int(rep_doc.get("hidden") or 0) == 1 if rep_doc is not None else True
                has_visible = any(int(d.get("hidden") or 0) == 0 for d in ordered_docs)
                if rep_hidden and has_visible:
                    _retire_superseded_merge_in_tx(conn, merge_id, actor_account_id=None, now=ts)
                    new_rep_id = select_representative(ordered_docs)
                    new_merge_id = _insert_merge_rows(
                        conn,
                        kb_id=merge_kb_id,
                        kind="duplicate",
                        proposal_id=merge["proposal_id"],
                        representative_document_id=new_rep_id,
                        compiled_document_id=None,
                        ordered_docs=ordered_docs,
                        applied_at=ts,
                        applied_by=None,
                        supersedes=merge_id,
                    )
                    rebuild_document_merge_state(conn, kb_id=merge_kb_id)
                    outcomes.append({"merge_id": new_merge_id, "action": "representative_changed", "representative_document_id": new_rep_id, "supersedes": merge_id})
            else:
                compiled_id = str(merge["compiled_document_id"] or "")
                if compiled_id:
                    any_part_hidden = 1 if any(int(d.get("hidden") or 0) == 1 for d in ordered_docs) else 0
                    conn.execute("UPDATE documents SET hidden=? WHERE id=? AND kb_id=?", (any_part_hidden, compiled_id, merge_kb_id))
                    outcomes.append({"merge_id": merge_id, "action": "compiled_hidden_updated", "compiled_document_id": compiled_id, "hidden": bool(any_part_hidden)})
        return outcomes

    return _run_in_tx(conn, _op)


# --- LSH MinHash bands -------------------------------------------------------


def compute_minhash_bands(signature: Sequence[int], *, num_bands: int = DEFAULT_LSH_BANDS, rows_per_band: int = DEFAULT_LSH_ROWS) -> list[tuple[int, str]]:
    """Slice a MinHash signature into ``(band_index, band_hash)`` tuples."""
    if len(signature) < num_bands * rows_per_band:
        return []
    bands: list[tuple[int, str]] = []
    for band_idx in range(num_bands):
        start = band_idx * rows_per_band
        chunk = ",".join(str(int(x)) for x in signature[start : start + rows_per_band])
        band_hash = hashlib.sha256(f"{band_idx}:{chunk}".encode("ascii")).hexdigest()[:32]
        bands.append((band_idx, band_hash))
    return bands


def upsert_minhash_bands(conn: sqlite3.Connection, *, kb_id: int, document_id: str, signature: Sequence[int] | None, num_bands: int = DEFAULT_LSH_BANDS, rows_per_band: int = DEFAULT_LSH_ROWS) -> int:
    """Replace LSH bands for ``document_id`` in ``kb_id``. No commit."""
    conn.execute("DELETE FROM document_minhash_bands WHERE kb_id=? AND document_id=?", (int(kb_id), str(document_id)))
    if not signature:
        return 0
    bands = compute_minhash_bands(signature, num_bands=num_bands, rows_per_band=rows_per_band)
    if not bands:
        return 0
    conn.executemany(
        "INSERT OR IGNORE INTO document_minhash_bands (kb_id, band_index, band_hash, document_id) VALUES (?, ?, ?, ?)",
        [(int(kb_id), idx, bhash, str(document_id)) for idx, bhash in bands],
    )
    return len(bands)


def delete_minhash_bands(conn: sqlite3.Connection, *, document_id: str, kb_id: int | None = None) -> int:
    """Remove LSH bands for ``document_id``. No commit."""
    if kb_id is None:
        return conn.execute("DELETE FROM document_minhash_bands WHERE document_id=?", (str(document_id),)).rowcount
    return conn.execute("DELETE FROM document_minhash_bands WHERE kb_id=? AND document_id=?", (int(kb_id), str(document_id))).rowcount


def find_lsh_candidates(conn: sqlite3.Connection, *, kb_id: int, signature: Sequence[int], exclude_document_id: str | None = None, num_bands: int = DEFAULT_LSH_BANDS, rows_per_band: int = DEFAULT_LSH_ROWS) -> list[str]:
    """Return sorted document IDs in ``kb_id`` that share at least one LSH band with ``signature``."""
    bands = compute_minhash_bands(signature, num_bands=num_bands, rows_per_band=rows_per_band)
    if not bands:
        return []
    matches: set[str] = set()
    for band_idx, band_hash in bands:
        rows = conn.execute(
            "SELECT document_id FROM document_minhash_bands WHERE kb_id=? AND band_index=? AND band_hash=?",
            (int(kb_id), band_idx, band_hash),
        ).fetchall()
        for r in rows:
            doc_id = str(r[0])
            if exclude_document_id and doc_id == exclude_document_id:
                continue
            matches.add(doc_id)
    return sorted(matches)


# --- runs and circuit breaker ------------------------------------------------


def start_run(conn: sqlite3.Connection, *, trigger: str, kb_scope: str, now: float | None = None) -> int:
    """Insert a running sweep entry and return its ID. No commit."""
    if trigger not in RUN_TRIGGERS:
        raise ValueError(f"unknown run trigger: {trigger!r}")
    ts = time.time() if now is None else float(now)
    cur = conn.execute(
        "INSERT INTO document_merge_runs (trigger, kb_scope, status, consecutive_errors, cooldown_until, started_at) VALUES (?, ?, 'running', 0, NULL, ?)",
        (trigger, str(kb_scope), ts),
    )
    return int(cur.lastrowid or 0)


def finish_run(conn: sqlite3.Connection, run_id: int, *, status: str, consecutive_errors: int = 0, cooldown_until: float | None = None, now: float | None = None) -> None:
    """Finish a sweep run with status and circuit-breaker state. No commit."""
    if status not in RUN_STATUSES or status == "running":
        raise ValueError(f"invalid finished run status: {status!r}")
    ts = time.time() if now is None else float(now)
    conn.execute(
        "UPDATE document_merge_runs SET status=?, consecutive_errors=?, cooldown_until=?, finished_at=? WHERE id=?",
        (status, int(consecutive_errors), cooldown_until, ts, int(run_id)),
    )


def latest_run(conn: sqlite3.Connection, *, kb_scope: str | None = None) -> dict[str, Any] | None:
    if kb_scope is None:
        row = conn.execute("SELECT * FROM document_merge_runs ORDER BY started_at DESC, id DESC LIMIT 1").fetchone()
    else:
        row = conn.execute("SELECT * FROM document_merge_runs WHERE kb_scope=? ORDER BY started_at DESC, id DESC LIMIT 1", (str(kb_scope),)).fetchone()
    return _row_dict(row) if row is not None else None


def is_circuit_breaker_open(conn: sqlite3.Connection, *, kb_scope: str | None = None, now: float | None = None) -> tuple[bool, float | None]:
    """Return ``(True, cooldown_until)`` when the circuit breaker is active for ``kb_scope``."""
    ts = time.time() if now is None else float(now)
    row = latest_run(conn, kb_scope=kb_scope)
    if row is None or row.get("cooldown_until") is None:
        return False, None
    until = float(row["cooldown_until"])
    if until > ts:
        return True, until
    return False, None


def record_run_outcome(
    conn: sqlite3.Connection,
    run_id: int,
    *,
    error: bool,
    threshold: int = CIRCUIT_BREAKER_THRESHOLD,
    cooldown_seconds: float = CIRCUIT_BREAKER_COOLDOWN_SECONDS,
    now: float | None = None,
) -> dict[str, Any]:
    """Update a run as done or error/cooldown using the prior consecutive error streak. No commit."""
    ts = time.time() if now is None else float(now)
    current = conn.execute("SELECT * FROM document_merge_runs WHERE id=?", (int(run_id),)).fetchone()
    if current is None:
        raise ValueError(f"run {run_id} not found")
    prev = conn.execute(
        "SELECT consecutive_errors FROM document_merge_runs WHERE kb_scope=? AND id < ? AND finished_at IS NOT NULL ORDER BY id DESC LIMIT 1",
        (str(current["kb_scope"]), int(run_id)),
    ).fetchone()
    prev_errors = int(prev[0]) if prev is not None else 0
    if error:
        new_errors = prev_errors + 1
        if new_errors >= int(threshold):
            finish_run(conn, int(run_id), status="cooldown", consecutive_errors=new_errors, cooldown_until=ts + float(cooldown_seconds), now=ts)
        else:
            finish_run(conn, int(run_id), status="error", consecutive_errors=new_errors, cooldown_until=None, now=ts)
    else:
        finish_run(conn, int(run_id), status="done", consecutive_errors=0, cooldown_until=None, now=ts)
    updated = conn.execute("SELECT * FROM document_merge_runs WHERE id=?", (int(run_id),)).fetchone()
    assert updated is not None
    return _row_dict(updated)
