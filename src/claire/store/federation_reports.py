"""Store functions for inbound federation Flag moderation reports in ``claire.db``."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Literal, cast

__all__ = [
    "REPORT_STATUSES",
    "ReportDecision",
    "FederationReport",
    "count_reports",
    "create_report",
    "decide_report",
    "get_report",
    "list_reports",
]

REPORT_STATUSES: tuple[str, ...] = ("open", "resolved", "dismissed")
ReportStatus = Literal["open", "resolved", "dismissed"]
ReportDecision = Literal["resolved", "dismissed"]
_COLUMNS = "id, reporter_actor_iri, reporter_host, target_actor_iri, object_iris_json, content, status, created_at, resolved_at, resolved_by, resolution_note"


@dataclass(frozen=True, slots=True)
class FederationReport:
    id: int
    reporter_actor_iri: str
    reporter_host: str
    target_actor_iri: str
    object_iris: tuple[str, ...]
    content: str
    status: ReportStatus
    created_at: float
    resolved_at: float | None
    resolved_by: int | None
    resolution_note: str


def _row_to_report(row: sqlite3.Row | tuple) -> FederationReport:
    v = tuple(row)
    raw_iris = json.loads(str(v[4]))
    iris = tuple(str(item) for item in raw_iris) if isinstance(raw_iris, list) else ()
    return FederationReport(
        id=int(v[0]),
        reporter_actor_iri=str(v[1]),
        reporter_host=str(v[2]),
        target_actor_iri=str(v[3]),
        object_iris=iris,
        content=str(v[5]),
        status=cast(ReportStatus, str(v[6])),
        created_at=float(v[7]),
        resolved_at=None if v[8] is None else float(v[8]),
        resolved_by=None if v[9] is None else int(v[9]),
        resolution_note=str(v[10]),
    )


def create_report(conn: sqlite3.Connection, *, reporter_actor_iri: str, reporter_host: str, target_actor_iri: str, object_iris: list[str] | tuple[str, ...], content: str, now: float) -> FederationReport:
    """Insert one open inbound moderation report and return it. Caller commits."""
    cleaned_iris = [str(item) for item in object_iris]
    cur = conn.execute(
        "INSERT INTO federation_reports (reporter_actor_iri, reporter_host, target_actor_iri, object_iris_json, content, status, created_at) VALUES (?, ?, ?, ?, ?, 'open', ?)",
        (reporter_actor_iri, reporter_host, target_actor_iri, json.dumps(cleaned_iris, ensure_ascii=False), content, now),
    )
    assert cur.lastrowid is not None
    created = get_report(conn, int(cur.lastrowid))
    assert created is not None
    return created


def get_report(conn: sqlite3.Connection, report_id: int) -> FederationReport | None:
    """Return one report by primary key, or None when absent."""
    row = conn.execute(f"SELECT {_COLUMNS} FROM federation_reports WHERE id=?", (report_id,)).fetchone()
    return None if row is None else _row_to_report(row)


def count_reports(conn: sqlite3.Connection, *, domain: str | None = None) -> dict[str, int]:
    """Return report totals for all, open, resolved, and dismissed statuses."""
    counts = {"all": 0, "open": 0, "resolved": 0, "dismissed": 0}
    if domain is None:
        rows = conn.execute("SELECT status, COUNT(*) FROM federation_reports GROUP BY status").fetchall()
    else:
        rows = conn.execute("SELECT status, COUNT(*) FROM federation_reports WHERE reporter_host=? GROUP BY status", (domain,)).fetchall()
    for status_val, total in rows:
        key = str(status_val)
        n = int(total)
        if key in counts:
            counts[key] = n
            counts["all"] += n
    return counts


def list_reports(conn: sqlite3.Connection, *, status: str | None = "open", domain: str | None = None, cursor: int | None = None, limit: int = 50) -> list[FederationReport]:
    """Return moderation reports newest first, filtered by optional status, reporter host, and descending cursor."""
    if limit < 1:
        raise ValueError("limit must be more than 0")
    clauses: list[str] = []
    args: list[object] = []
    if status is not None and status != "all":
        if status not in REPORT_STATUSES:
            raise ValueError(f"invalid status: {status!r}")
        clauses.append("status=?")
        args.append(status)
    if domain is not None:
        clauses.append("reporter_host=?")
        args.append(domain)
    if cursor is not None:
        clauses.append("id<?")
        args.append(cursor)
    where = " AND ".join(clauses) if clauses else "1=1"
    rows = conn.execute(f"SELECT {_COLUMNS} FROM federation_reports WHERE {where} ORDER BY id DESC LIMIT ?", (*args, limit)).fetchall()
    return [_row_to_report(r) for r in rows]


def decide_report(conn: sqlite3.Connection, report_id: int, *, status: ReportDecision, by: int, note: str, now: float) -> tuple[FederationReport | None, bool]:
    """Move an open report to resolved or dismissed. Return (report, changed). Caller commits."""
    if status not in ("resolved", "dismissed"):
        raise ValueError(f"invalid decision status: {status!r}")
    row = get_report(conn, report_id)
    if row is None:
        return None, False
    if row.status != "open":
        return row, False
    updated = conn.execute(
        "UPDATE federation_reports SET status=?, resolved_at=?, resolved_by=?, resolution_note=? WHERE id=? AND status='open'",
        (status, now, by, note, report_id),
    ).rowcount == 1
    after = get_report(conn, report_id)
    return after, updated
