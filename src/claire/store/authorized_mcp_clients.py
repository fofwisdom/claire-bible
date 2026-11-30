"""Per-account authorized MCP client registry for Resource Server Issue #1738 mitigation."""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlparse

ClientApprovedScope = Literal["readonly", "write"]
ClientStatus = Literal["active", "pending_write", "revoked"]


@dataclass(frozen=True, slots=True)
class AuthorizedMcpClient:
    """Stored authorization state for one `(account_id, client_id)` pair."""

    account_id: int
    client_id: str
    display_name: str
    approved_max_scope: ClientApprovedScope
    status: ClientStatus
    first_seen_at: float
    last_seen_at: float
    revoked_at: float | None = None

    def to_dict(self) -> dict[str, object]:
        """Serialize record into JSON-safe dictionary for API and UI responses."""
        return {
            "account_id": self.account_id,
            "client_id": self.client_id,
            "display_name": self.display_name,
            "approved_max_scope": self.approved_max_scope,
            "status": self.status,
            "first_seen_at": self.first_seen_at,
            "last_seen_at": self.last_seen_at,
            "revoked_at": self.revoked_at,
        }


@dataclass(frozen=True, slots=True)
class ClientAccessDecision:
    """Decision returned when enforcing Issue #1738 checks on an incoming token."""

    allowed: bool
    effective_scope: ClientApprovedScope
    write_approval_pending: bool
    revoked: bool
    record: AuthorizedMcpClient


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Create `authorized_mcp_clients` table and status index if absent."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS authorized_mcp_clients (
            account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
            client_id TEXT NOT NULL,
            display_name TEXT NOT NULL,
            approved_max_scope TEXT NOT NULL CHECK (approved_max_scope IN ('readonly', 'write')),
            status TEXT NOT NULL CHECK (status IN ('active', 'pending_write', 'revoked')),
            first_seen_at REAL NOT NULL,
            last_seen_at REAL NOT NULL,
            revoked_at REAL,
            PRIMARY KEY (account_id, client_id)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_authorized_mcp_clients_account_status ON authorized_mcp_clients(account_id, status, last_seen_at DESC)"
    )


def default_client_display_name(client_id: str) -> str:
    """Derive a concise readable name from a CIMD URL or plain client identifier."""
    cleaned = str(client_id or "").strip()
    if not cleaned:
        return "MCP Client"
    parsed = urlparse(cleaned)
    if parsed.scheme and parsed.netloc:
        tail = parsed.path.strip("/").split("/")[-1] if parsed.path.strip("/") else ""
        return f"{parsed.netloc}/{tail}" if tail else parsed.netloc
    return cleaned[:96]


def _row_to_record(row: sqlite3.Row | tuple[Any, ...]) -> AuthorizedMcpClient:
    approved_raw = str(row[3])
    status_raw = str(row[4])
    approved_scope: ClientApprovedScope = "write" if approved_raw == "write" else "readonly"
    status: ClientStatus = status_raw if status_raw in ("active", "pending_write", "revoked") else "active"  # type: ignore[assignment]
    return AuthorizedMcpClient(
        account_id=int(row[0]),
        client_id=str(row[1]),
        display_name=str(row[2]),
        approved_max_scope=approved_scope,
        status=status,
        first_seen_at=float(row[5]),
        last_seen_at=float(row[6]),
        revoked_at=float(row[7]) if row[7] is not None else None,
    )


def _fetch_row(conn: sqlite3.Connection, account_id: int, client_id: str) -> AuthorizedMcpClient | None:
    row = conn.execute(
        "SELECT account_id, client_id, display_name, approved_max_scope, status, first_seen_at, last_seen_at, revoked_at FROM authorized_mcp_clients WHERE account_id = ? AND client_id = ?",
        (int(account_id), client_id),
    ).fetchone()
    return _row_to_record(row) if row is not None else None


def record_or_check_client(
    conn: sqlite3.Connection,
    *,
    account_id: int,
    client_id: str,
    display_name: str | None = None,
    requested_write: bool,
    trusted_write: bool = False,
    now: float | None = None,
) -> ClientAccessDecision:
    """Register a client on first sight, update last_seen_at, and enforce Issue #1738 write/revocation rules."""
    ensure_schema(conn)
    clean_client_id = str(client_id or "").strip()
    if not clean_client_id:
        raise ValueError("client_id must be non-empty")
    ts = time.time() if now is None else float(now)
    fallback_name = default_client_display_name(clean_client_id)
    provided_name = str(display_name or "").strip()[:120]
    chosen_name = provided_name or fallback_name

    existing = _fetch_row(conn, account_id, clean_client_id)
    if existing is None:
        if trusted_write:
            init_scope: ClientApprovedScope = "write"
            init_status: ClientStatus = "active"
            effective: ClientApprovedScope = "write" if requested_write else "readonly"
            pending = False
        elif requested_write:
            init_scope = "readonly"
            init_status = "pending_write"
            effective = "readonly"
            pending = True
        else:
            init_scope = "readonly"
            init_status = "active"
            effective = "readonly"
            pending = False
        with conn:
            conn.execute(
                "INSERT INTO authorized_mcp_clients (account_id, client_id, display_name, approved_max_scope, status, first_seen_at, last_seen_at, revoked_at) VALUES (?, ?, ?, ?, ?, ?, ?, NULL)",
                (int(account_id), clean_client_id, chosen_name, init_scope, init_status, ts, ts),
            )
        inserted = _fetch_row(conn, account_id, clean_client_id)
        assert inserted is not None
        return ClientAccessDecision(
            allowed=True,
            effective_scope=effective,
            write_approval_pending=pending,
            revoked=False,
            record=inserted,
        )

    if existing.status == "revoked":
        return ClientAccessDecision(
            allowed=False,
            effective_scope="readonly",
            write_approval_pending=False,
            revoked=True,
            record=existing,
        )

    next_name = existing.display_name
    if provided_name and existing.display_name == fallback_name and provided_name != fallback_name:
        next_name = provided_name

    next_scope: ClientApprovedScope = existing.approved_max_scope
    next_status: ClientStatus = existing.status
    if requested_write:
        if existing.approved_max_scope == "write":
            effective = "write"
            pending = False
            next_status = "active"
        elif trusted_write:
            next_scope = "write"
            next_status = "active"
            effective = "write"
            pending = False
        else:
            next_status = "pending_write"
            effective = "readonly"
            pending = True
    else:
        effective = "readonly"
        pending = False

    with conn:
        conn.execute(
            "UPDATE authorized_mcp_clients SET display_name = ?, approved_max_scope = ?, status = ?, last_seen_at = ? WHERE account_id = ? AND client_id = ?",
            (next_name, next_scope, next_status, ts, int(account_id), clean_client_id),
        )
    updated = _fetch_row(conn, account_id, clean_client_id)
    assert updated is not None
    return ClientAccessDecision(
        allowed=True,
        effective_scope=effective,
        write_approval_pending=pending,
        revoked=False,
        record=updated,
    )


def list_clients(conn: sqlite3.Connection, account_id: int) -> list[AuthorizedMcpClient]:
    """List registered MCP clients for `account_id` ordered by pending approval, active, then revoked."""
    ensure_schema(conn)
    rows = conn.execute(
        """
        SELECT account_id, client_id, display_name, approved_max_scope, status, first_seen_at, last_seen_at, revoked_at
        FROM authorized_mcp_clients
        WHERE account_id = ?
        ORDER BY CASE status WHEN 'pending_write' THEN 0 WHEN 'active' THEN 1 ELSE 2 END, last_seen_at DESC, client_id ASC
        """,
        (int(account_id),),
    ).fetchall()
    return [_row_to_record(r) for r in rows]


def approve_client_write(
    conn: sqlite3.Connection,
    account_id: int,
    client_id: str,
    *,
    now: float | None = None,
) -> AuthorizedMcpClient | None:
    """Approve an existing non-revoked (or unrevoked) client row for write access and return the updated record."""
    ensure_schema(conn)
    clean_client_id = str(client_id or "").strip()
    if not clean_client_id:
        return None
    ts = time.time() if now is None else float(now)
    with conn:
        cur = conn.execute(
            "UPDATE authorized_mcp_clients SET approved_max_scope = 'write', status = 'active', revoked_at = NULL, last_seen_at = ? WHERE account_id = ? AND client_id = ?",
            (ts, int(account_id), clean_client_id),
        )
    if cur.rowcount <= 0:
        return None
    return _fetch_row(conn, account_id, clean_client_id)


def revoke_client(
    conn: sqlite3.Connection,
    account_id: int,
    client_id: str,
    *,
    now: float | None = None,
) -> bool:
    """Immediately revoke one `(account_id, client_id)` authorization and return True when changed."""
    ensure_schema(conn)
    clean_client_id = str(client_id or "").strip()
    if not clean_client_id:
        return False
    ts = time.time() if now is None else float(now)
    with conn:
        cur = conn.execute(
            "UPDATE authorized_mcp_clients SET status = 'revoked', approved_max_scope = 'readonly', revoked_at = ? WHERE account_id = ? AND client_id = ? AND status != 'revoked'",
            (ts, int(account_id), clean_client_id),
        )
    return int(cur.rowcount) > 0


def revoke_all_clients(
    conn: sqlite3.Connection,
    account_id: int,
    *,
    now: float | None = None,
) -> int:
    """Revoke every non-revoked MCP client belonging to `account_id`."""
    ensure_schema(conn)
    ts = time.time() if now is None else float(now)
    with conn:
        cur = conn.execute(
            "UPDATE authorized_mcp_clients SET status = 'revoked', approved_max_scope = 'readonly', revoked_at = ? WHERE account_id = ? AND status != 'revoked'",
            (ts, int(account_id)),
        )
    return int(cur.rowcount)


def has_approved_write_client(conn: sqlite3.Connection, account_id: int) -> bool:
    """Return True when the account has at least one active MCP client approved for write scope."""
    ensure_schema(conn)
    row = conn.execute(
        "SELECT 1 FROM authorized_mcp_clients WHERE account_id = ? AND status = 'active' AND approved_max_scope = 'write' LIMIT 1",
        (int(account_id),),
    ).fetchone()
    return row is not None
