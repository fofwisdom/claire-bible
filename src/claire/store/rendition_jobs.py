"""Persistent queue and status tracking for additional document rendition jobs (concise, academic)."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Sequence
from dataclasses import dataclass

from ..core.secret_scrub import scrub_text
from ..extract.rendition_templates import ADDITIONAL_RENDITION_TEMPLATES
from . import document_renditions as renditions_store

RENDITION_JOB_STATUSES: frozenset[str] = frozenset(
    {"waiting_parent", "queued", "running", "done", "error", "failed", "cancelled"}
)
ACTIVE_RENDITION_JOB_STATUSES: tuple[str, ...] = ("queued", "running")
PENDING_PARENT_STATUSES: tuple[str, ...] = ("waiting_parent", "queued")


@dataclass(frozen=True, slots=True)
class RenditionJob:
    id: int
    kb_id: int
    parent_inbox_id: int | None
    document_id: str | None
    template: str
    effort: str | None
    source: str
    status: str
    error: str | None
    attempts: int
    created_at: float
    started_at: float | None
    updated_at: float
    completed_at: float | None


def _row_to_job(row: sqlite3.Row) -> RenditionJob:
    return RenditionJob(
        id=int(row["id"]),
        kb_id=int(row["kb_id"]),
        parent_inbox_id=int(row["parent_inbox_id"]) if row["parent_inbox_id"] is not None else None,
        document_id=str(row["document_id"]) if row["document_id"] is not None else None,
        template=str(row["template"]),
        effort=str(row["effort"]) if row["effort"] is not None else None,
        source=str(row["source"] or "web"),
        status=str(row["status"]),
        error=str(row["error"]) if row["error"] is not None else None,
        attempts=int(row["attempts"] or 0),
        created_at=float(row["created_at"]),
        started_at=float(row["started_at"]) if row["started_at"] is not None else None,
        updated_at=float(row["updated_at"]),
        completed_at=float(row["completed_at"]) if row["completed_at"] is not None else None,
    )


def _validate_template(template: str) -> str:
    clean = str(template or "").strip()
    if clean not in ADDITIONAL_RENDITION_TEMPLATES:
        raise ValueError(f"invalid rendition template: {template!r}")
    return clean


def create_waiting_jobs(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    parent_inbox_id: int,
    templates: Sequence[str],
    effort: str | None = None,
    source: str = "web",
    now: float | None = None,
) -> list[int]:
    """Create ``waiting_parent`` rendition jobs linked to ``parent_inbox_id`` idempotently."""
    if not templates:
        return []
    ts = time.time() if now is None else float(now)
    ids: list[int] = []
    for raw_tpl in templates:
        tpl = _validate_template(raw_tpl)
        existing = conn.execute(
            "SELECT id FROM rendition_jobs WHERE kb_id=? AND parent_inbox_id=? AND template=? AND status IN ('waiting_parent', 'queued', 'running', 'done') ORDER BY id DESC LIMIT 1",
            (int(kb_id), int(parent_inbox_id), tpl),
        ).fetchone()
        if existing is not None:
            ids.append(int(existing[0]))
            continue
        cur = conn.execute(
            "INSERT INTO rendition_jobs (kb_id, parent_inbox_id, document_id, template, effort, source, status, error, attempts, created_at, started_at, updated_at, completed_at) "
            "VALUES (?, ?, NULL, ?, ?, ?, 'waiting_parent', NULL, 0, ?, NULL, ?, NULL)",
            (int(kb_id), int(parent_inbox_id), tpl, effort, str(source or "web"), ts, ts),
        )
        assert cur.lastrowid is not None
        ids.append(int(cur.lastrowid))
    return ids


def create_or_get_queued_job(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    document_id: str,
    template: str,
    effort: str | None = None,
    source: str = "api",
    parent_inbox_id: int | None = None,
    now: float | None = None,
) -> tuple[int, bool]:
    """Create a ``queued`` rendition job for ``(kb_id, document_id, template)`` or return the active one."""
    tpl = _validate_template(template)
    ts = time.time() if now is None else float(now)
    existing = conn.execute(
        "SELECT id FROM rendition_jobs WHERE kb_id=? AND document_id=? AND template=? AND status IN ('queued', 'running') ORDER BY id DESC LIMIT 1",
        (int(kb_id), str(document_id), tpl),
    ).fetchone()
    if existing is not None:
        return int(existing[0]), False
    try:
        cur = conn.execute(
            "INSERT INTO rendition_jobs (kb_id, parent_inbox_id, document_id, template, effort, source, status, error, attempts, created_at, started_at, updated_at, completed_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 'queued', NULL, 0, ?, NULL, ?, NULL)",
            (int(kb_id), int(parent_inbox_id) if parent_inbox_id is not None else None, str(document_id), tpl, effort, str(source or "api"), ts, ts),
        )
        assert cur.lastrowid is not None
        return int(cur.lastrowid), True
    except sqlite3.IntegrityError:
        row = conn.execute(
            "SELECT id FROM rendition_jobs WHERE kb_id=? AND document_id=? AND template=? AND status IN ('queued', 'running') ORDER BY id DESC LIMIT 1",
            (int(kb_id), str(document_id), tpl),
        ).fetchone()
        if row is not None:
            return int(row[0]), False
        raise


def promote_parent_jobs(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    parent_inbox_id: int,
    document_id: str,
    now: float | None = None,
) -> tuple[list[int], list[str]]:
    """Promote ``waiting_parent`` rows after the parent document is extracted/resolved.

    Returns ``(queued_job_ids, existing_templates)``.
    """
    ts = time.time() if now is None else float(now)
    existing_templates_set = {r.template for r in renditions_store.list_renditions(conn, str(document_id), int(kb_id))}
    rows = conn.execute(
        "SELECT id, template FROM rendition_jobs WHERE kb_id=? AND parent_inbox_id=? AND status='waiting_parent' ORDER BY id ASC",
        (int(kb_id), int(parent_inbox_id)),
    ).fetchall()
    queued_ids: list[int] = []
    existing_templates: list[str] = []
    for row in rows:
        jid = int(row["id"])
        tpl = str(row["template"])
        if tpl in existing_templates_set:
            conn.execute(
                "UPDATE rendition_jobs SET document_id=?, status='done', error=NULL, updated_at=?, completed_at=? WHERE id=?",
                (str(document_id), ts, ts, jid),
            )
            existing_templates.append(tpl)
            continue
        active = conn.execute(
            "SELECT id FROM rendition_jobs WHERE kb_id=? AND document_id=? AND template=? AND status IN ('queued', 'running') AND id != ? LIMIT 1",
            (int(kb_id), str(document_id), tpl, jid),
        ).fetchone()
        if active is not None:
            conn.execute(
                "UPDATE rendition_jobs SET document_id=?, status='cancelled', error=NULL, updated_at=?, completed_at=? WHERE id=?",
                (str(document_id), ts, ts, jid),
            )
            queued_ids.append(int(active[0]))
            continue
        conn.execute(
            "UPDATE rendition_jobs SET document_id=?, status='queued', error=NULL, updated_at=? WHERE id=?",
            (str(document_id), ts, jid),
        )
        queued_ids.append(jid)
    return queued_ids, existing_templates


def cancel_parent_waiting_jobs(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    parent_inbox_id: int,
    now: float | None = None,
) -> int:
    """Cancel ``waiting_parent`` rendition rows when the parent ingest is cancelled."""
    ts = time.time() if now is None else float(now)
    cur = conn.execute(
        "UPDATE rendition_jobs SET status='cancelled', updated_at=?, completed_at=? WHERE kb_id=? AND parent_inbox_id=? AND status='waiting_parent'",
        (ts, ts, int(kb_id), int(parent_inbox_id)),
    )
    return int(cur.rowcount or 0)


def get_job(conn: sqlite3.Connection, job_id: int) -> RenditionJob | None:
    row = conn.execute("SELECT * FROM rendition_jobs WHERE id=?", (int(job_id),)).fetchone()
    return _row_to_job(row) if row is not None else None


def list_jobs_by_parent(conn: sqlite3.Connection, *, kb_id: int, parent_inbox_id: int) -> list[RenditionJob]:
    rows = conn.execute(
        "SELECT * FROM rendition_jobs WHERE kb_id=? AND parent_inbox_id=? ORDER BY id ASC",
        (int(kb_id), int(parent_inbox_id)),
    ).fetchall()
    return [_row_to_job(r) for r in rows]


def mark_running(conn: sqlite3.Connection, job_id: int, *, now: float | None = None) -> bool:
    ts = time.time() if now is None else float(now)
    cur = conn.execute(
        "UPDATE rendition_jobs SET status='running', error=NULL, started_at=COALESCE(started_at, ?), updated_at=? WHERE id=? AND status IN ('queued', 'running')",
        (ts, ts, int(job_id)),
    )
    return int(cur.rowcount or 0) > 0


def mark_done(conn: sqlite3.Connection, job_id: int, *, now: float | None = None) -> bool:
    ts = time.time() if now is None else float(now)
    cur = conn.execute(
        "UPDATE rendition_jobs SET status='done', error=NULL, updated_at=?, completed_at=? WHERE id=?",
        (ts, ts, int(job_id)),
    )
    return int(cur.rowcount or 0) > 0


def mark_error(conn: sqlite3.Connection, job_id: int, error: str, *, now: float | None = None) -> bool:
    ts = time.time() if now is None else float(now)
    safe_err = scrub_text(error)[:1000] if error else "rendition failed"
    cur = conn.execute(
        "UPDATE rendition_jobs SET status='error', error=?, attempts=attempts+1, updated_at=?, completed_at=NULL WHERE id=? AND status IN ('queued', 'running', 'waiting_parent', 'error')",
        (safe_err, ts, int(job_id)),
    )
    return int(cur.rowcount or 0) > 0


def mark_cancelled(conn: sqlite3.Connection, job_id: int, *, now: float | None = None) -> bool:
    ts = time.time() if now is None else float(now)
    cur = conn.execute(
        "UPDATE rendition_jobs SET status='cancelled', updated_at=?, completed_at=? WHERE id=? AND status IN ('waiting_parent', 'queued', 'running', 'error', 'failed')",
        (ts, ts, int(job_id)),
    )
    return int(cur.rowcount or 0) > 0


def requeue_for_retry(conn: sqlite3.Connection, job_id: int, *, now: float | None = None) -> bool:
    """Move an ``error``/``failed`` rendition job back to ``queued`` when no sibling active job exists."""
    ts = time.time() if now is None else float(now)
    row = conn.execute("SELECT kb_id, document_id, template, status FROM rendition_jobs WHERE id=?", (int(job_id),)).fetchone()
    if row is None or str(row["status"]) not in ("error", "failed"):
        return False
    if row["document_id"]:
        dup = conn.execute(
            "SELECT 1 FROM rendition_jobs WHERE kb_id=? AND document_id=? AND template=? AND status IN ('queued', 'running') AND id != ? LIMIT 1",
            (int(row["kb_id"]), str(row["document_id"]), str(row["template"]), int(job_id)),
        ).fetchone()
        if dup is not None:
            return False
    cur = conn.execute(
        "UPDATE rendition_jobs SET status='queued', error=NULL, started_at=NULL, completed_at=NULL, updated_at=? WHERE id=? AND status IN ('error', 'failed')",
        (ts, int(job_id)),
    )
    return int(cur.rowcount or 0) > 0


def recover_stale_running(conn: sqlite3.Connection, *, active_rendition_job_ids: set[int], now: float | None = None) -> int:
    """Transition orphaned ``running`` rendition jobs not tracked in ``active_jobs`` back to ``error``."""
    ts = time.time() if now is None else float(now)
    rows = conn.execute("SELECT id FROM rendition_jobs WHERE status='running'").fetchall()
    recovered = 0
    for row in rows:
        jid = int(row["id"])
        if jid in active_rendition_job_ids:
            continue
        cur = conn.execute(
            "UPDATE rendition_jobs SET status='error', error='interrupted_by_restart', updated_at=? WHERE id=? AND status='running'",
            (ts, jid),
        )
        recovered += int(cur.rowcount or 0)
    return recovered


def list_queue_jobs(
    conn: sqlite3.Connection,
    *,
    statuses: Sequence[str],
    kb_ids: Sequence[int] | None = None,
    order_sql: str = "created_at ASC, id ASC",
    limit: int | None = None,
) -> list[sqlite3.Row]:
    if not statuses:
        return []
    status_marks = ",".join("?" for _ in statuses)
    params: list[object] = [*statuses]
    where = f"status IN ({status_marks})"
    if kb_ids is not None:
        if not kb_ids:
            return []
        kb_marks = ",".join("?" for _ in kb_ids)
        where = f"kb_id IN ({kb_marks}) AND {where}"
        params = [*kb_ids, *statuses]
    sql = f"SELECT * FROM rendition_jobs WHERE {where} ORDER BY {order_sql}"
    if limit is not None:
        sql += " LIMIT ?"
        params.append(int(limit))
    return conn.execute(sql, tuple(params)).fetchall()


def _table_exists(conn: sqlite3.Connection) -> bool:
    """Return True when the ``rendition_jobs`` table is present on ``conn``."""
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='rendition_jobs' LIMIT 1"
    ).fetchone()
    return row is not None


__all__ = [
    "ACTIVE_RENDITION_JOB_STATUSES",
    "PENDING_PARENT_STATUSES",
    "RENDITION_JOB_STATUSES",
    "RenditionJob",
    "_table_exists",
    "cancel_parent_waiting_jobs",
    "create_or_get_queued_job",
    "create_waiting_jobs",
    "get_job",
    "list_jobs_by_parent",
    "list_queue_jobs",
    "mark_cancelled",
    "mark_done",
    "mark_error",
    "mark_running",
    "promote_parent_jobs",
    "recover_stale_running",
    "requeue_for_retry",
]
