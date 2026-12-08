"""Known servers of this server (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Sections 6, 7, and 14.2, unit FS1).

A known server is a domain of an ActivityPub server that this server had a contact with, or that the admin added (owner decision SD1). A server whose request this server refused is a known server too (SD2). A Claire server is a known server with a good read: the software name is ``CLAIRE_SOFTWARE_NAME`` and the server actor is known. Only a Claire server takes part in the federation of shared knowledge.

This module owns the table ``federation_known_servers`` of ``claire.db`` (before ``claire.db`` version 76: ``kf_known_servers``). No function here commits: the caller owns the transaction.

- ``source`` keeps how the server became known the first time. A later contact does not change it.
- ``verified_at`` is the time of the first verified contact, of the admin entry, or of the default entry. It is NULL for a server that is known only from refused requests without a valid signature (decision A4): this server makes no request to such a server until the admin asks for a read.
- ``last_contact_at`` is the time of the last verified inbound contact.
- The availability is not a column. ``availability`` calculates it from the delivery columns (Section 7.1).
- The moderation rule of a server is not in this table. It is in ``federation_domain_moderation`` (``store.federation``).
- The data of a read (software, version, number of users, server actor, number of shared knowledge bases) comes from the sidecar, because only the sidecar makes requests to other servers.
- This server is not a known server of itself. The functions that record a contact do not know the host of this server: the caller records no contact of this server. ``backfill_existing_data`` gets the host and leaves it out.
"""

from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

from ..store import federation as federation_store

__all__ = [
    "BACKFILL_DONE_KEY",
    "CLAIRE_READ_INTERVAL_SECONDS",
    "CLAIRE_SOFTWARE_NAME",
    "COLUMNS",
    "DEFAULT_DOMAIN",
    "DEFAULT_DONE_KEY",
    "LOCAL_SOURCES",
    "NEW_COLUMNS_V76",
    "OTHER_READ_INTERVAL_SECONDS",
    "READ_LEASE_SECONDS",
    "REMOTE_SOURCES",
    "SCHEMA",
    "SOURCES",
    "TABLE",
    "UNAVAILABLE_FAILURE_DAYS",
    "UNVERIFIED_RETENTION_SECONDS",
    "UNVERIFIED_ROWS_PER_HOUR",
    "Availability",
    "KnownServer",
    "add_default_server",
    "availability",
    "backfill_existing_data",
    "claire_servers",
    "ensure_schema",
    "get_server",
    "is_claire",
    "lease_reads",
    "list_servers",
    "note_contact",
    "note_rejected",
    "record_delivery_results",
    "record_read",
    "record_read_error",
    "remove_server",
    "request_read",
    "restart_delivery",
    "server_view",
    "unavailable_domains",
]

Availability = Literal["available", "failing", "unavailable"]

# How a server became known (design Section 6.1). The column has no CHECK, so that a later unit can add a source without a migration; ``note_contact`` refuses a value that is not in this list.
LOCAL_SOURCES: tuple[str, ...] = ("local_follow", "local_read", "local_join", "local_curation", "local_contribution", "local_delivery")
REMOTE_SOURCES: tuple[str, ...] = ("remote_activity", "remote_contribution", "remote_curation", "remote_rejected")
SOURCES: tuple[str, ...] = ("admin", "default", "existing_data", *LOCAL_SOURCES, *REMOTE_SOURCES)

# The software name in NodeInfo of a Claire server.
CLAIRE_SOFTWARE_NAME = "claire-bible"
# The Claire server of the project (KNOWLEDGE_FEDERATION_DESIGN.md Section 6.2 rule 4).
DEFAULT_DOMAIN = "claire.bible"
# The key of ``meta`` that records that ``add_default_server`` did its work on this ``claire.db``.
DEFAULT_DONE_KEY = "kf_default_known_server_done"
# The key of ``meta`` that records that ``backfill_existing_data`` did its work on this ``claire.db``.
BACKFILL_DONE_KEY = "federation_known_servers_backfill_done"

# A Claire server is read again one time each day, each other server one time each 7 days (design Section 6.4 item 1).
CLAIRE_READ_INTERVAL_SECONDS = 86400.0
OTHER_READ_INTERVAL_SECONDS = 7 * 86400.0
# A read that the sidecar took and did not report is ready again after this time.
READ_LEASE_SECONDS = 300.0
# The number of different UTC days with a failed delivery, with no good delivery between them, that makes a server ``unavailable`` (decision A1).
UNAVAILABLE_FAILURE_DAYS = 7
# The largest number of new rows in one hour for servers that are known only from requests without a valid signature (decision A4).
UNVERIFIED_ROWS_PER_HOUR = 100
_UNVERIFIED_WINDOW_SECONDS = 3600.0
# A row that is not verified goes after this time without a refused request (``note_rejected``), so that the table does not grow without end.
UNVERIFIED_RETENTION_SECONDS = 30 * 86400.0
_MAX_ERROR_LENGTH = 200
_RESTARTED_BY_RE = re.compile(r"inbound|admin:[1-9][0-9]*")

TABLE = "federation_known_servers"

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    domain TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    added_by INTEGER,
    created_at REAL NOT NULL,
    last_contact_at REAL,
    server_actor_iri TEXT,
    software_name TEXT,
    software_version TEXT,
    shared_kb_count INTEGER,
    last_read_at REAL,
    read_lease_until REAL,
    error_count INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    last_error_at REAL,
    verified_at REAL,
    last_rejected_at REAL,
    last_rejected_reason TEXT,
    rejected_count INTEGER NOT NULL DEFAULT 0,
    user_count INTEGER,
    delivery_last_success_at REAL,
    delivery_last_failure_at REAL,
    delivery_last_error TEXT,
    delivery_failing_since REAL,
    delivery_failure_days INTEGER NOT NULL DEFAULT 0,
    delivery_last_failure_day TEXT,
    delivery_unavailable_at REAL,
    delivery_restarted_at REAL,
    delivery_restarted_by TEXT,
    read_requested_at REAL
)
"""

# The columns that ``claire.db`` version 76 adds to the table of version 29, with their declarations (design Section 6.5 and ``read_requested_at``). ``ensure_schema`` adds each one that is not there.
NEW_COLUMNS_V76: tuple[tuple[str, str], ...] = (
    ("verified_at", "REAL"),
    ("last_rejected_at", "REAL"),
    ("last_rejected_reason", "TEXT"),
    ("rejected_count", "INTEGER NOT NULL DEFAULT 0"),
    ("user_count", "INTEGER"),
    ("delivery_last_success_at", "REAL"),
    ("delivery_last_failure_at", "REAL"),
    ("delivery_last_error", "TEXT"),
    ("delivery_failing_since", "REAL"),
    ("delivery_failure_days", "INTEGER NOT NULL DEFAULT 0"),
    ("delivery_last_failure_day", "TEXT"),
    ("delivery_unavailable_at", "REAL"),
    ("delivery_restarted_at", "REAL"),
    ("delivery_restarted_by", "TEXT"),
    ("read_requested_at", "REAL"),
)

_COLUMNS = "domain, source, added_by, created_at, last_contact_at, server_actor_iri, software_name, software_version, shared_kb_count, last_read_at, read_lease_until, error_count, last_error, last_error_at, " + ", ".join(name for name, _decl in NEW_COLUMNS_V76)
# The columns that the code of this module reads.
COLUMNS: tuple[str, ...] = tuple(_COLUMNS.split(", "))


@dataclass(frozen=True, slots=True)
class KnownServer:
    domain: str
    source: str
    added_by: int | None
    created_at: float
    last_contact_at: float | None
    server_actor_iri: str | None
    software_name: str | None
    software_version: str | None
    shared_kb_count: int | None
    last_read_at: float | None
    read_lease_until: float | None
    error_count: int
    last_error: str | None
    last_error_at: float | None
    verified_at: float | None
    last_rejected_at: float | None
    last_rejected_reason: str | None
    rejected_count: int
    user_count: int | None
    delivery_last_success_at: float | None
    delivery_last_failure_at: float | None
    delivery_last_error: str | None
    delivery_failing_since: float | None
    delivery_failure_days: int
    delivery_last_failure_day: str | None
    delivery_unavailable_at: float | None
    delivery_restarted_at: float | None
    delivery_restarted_by: str | None
    read_requested_at: float | None


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in conn.execute(f'PRAGMA table_info("{table}")')}


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Make the table when it is not there, and add each column of ``NEW_COLUMNS_V76`` that a table of an older form does not have. Idempotent; the migration of ``store.db`` calls it at each start."""
    conn.execute(SCHEMA)
    present = _table_columns(conn, TABLE)
    for name, declaration in NEW_COLUMNS_V76:
        if name in present:
            continue
        try:
            conn.execute(f"ALTER TABLE {TABLE} ADD COLUMN {name} {declaration}")
        except sqlite3.OperationalError as exc:
            # More than one process can run the migration at the same time: another process added the column after the read above.
            if "duplicate column" not in str(exc).lower():
                raise


def _server(row: sqlite3.Row | tuple) -> KnownServer:
    return KnownServer(*tuple(row))


def get_server(conn: sqlite3.Connection, domain: str) -> KnownServer | None:
    """Return the known server with this normalized domain, or ``None``."""
    row = conn.execute(f"SELECT {_COLUMNS} FROM {TABLE} WHERE domain=?", (domain,)).fetchone()
    return None if row is None else _server(row)


def list_servers(conn: sqlite3.Connection) -> list[KnownServer]:
    """Return all known servers in the order of the domain."""
    return [_server(row) for row in conn.execute(f"SELECT {_COLUMNS} FROM {TABLE} ORDER BY domain").fetchall()]


def is_claire(server: KnownServer) -> bool:
    """Return ``True`` for a Claire server: a good read gave the software name ``CLAIRE_SOFTWARE_NAME`` and the server actor (design Section 5). The value is calculated; it is not a column."""
    return server.software_name == CLAIRE_SOFTWARE_NAME and server.server_actor_iri is not None


def claire_servers(conn: sqlite3.Connection) -> list[KnownServer]:
    """Return the Claire servers in the order of the domain. A moderation rule is not a part of this decision: the caller applies it."""
    return [_server(row) for row in conn.execute(f"SELECT {_COLUMNS} FROM {TABLE} WHERE software_name=? AND server_actor_iri IS NOT NULL ORDER BY domain", (CLAIRE_SOFTWARE_NAME,)).fetchall()]


def availability(server: KnownServer) -> Availability:
    """Return the delivery state of a server (design Section 7.1): ``unavailable`` when ``delivery_unavailable_at`` has a value, else ``failing`` when ``delivery_failing_since`` has a value, else ``available``."""
    if server.delivery_unavailable_at is not None:
        return "unavailable"
    return "available" if server.delivery_failing_since is None else "failing"


def unavailable_domains(conn: sqlite3.Connection) -> list[str]:
    """Return the domains of the servers that are ``unavailable``, in the order of the domain. This server makes no delivery to them (design Section 7.3)."""
    return [str(row[0]) for row in conn.execute(f"SELECT domain FROM {TABLE} WHERE delivery_unavailable_at IS NOT NULL ORDER BY domain").fetchall()]


def _end_unavailable(conn: sqlite3.Connection, domain: str, *, by: str, now: float) -> bool:
    """End the state ``unavailable`` of a server (design Section 7.1 items 4 and 5): clear the four columns of the failure state and record the time and the cause. Return ``False`` when the server is not ``unavailable``. A server that is ``failing`` does not change."""
    return (
        conn.execute(
            f"UPDATE {TABLE} SET delivery_failing_since=NULL, delivery_failure_days=0, delivery_last_failure_day=NULL, delivery_unavailable_at=NULL, delivery_restarted_at=?, delivery_restarted_by=? WHERE domain=? AND delivery_unavailable_at IS NOT NULL",
            (now, by, domain),
        ).rowcount
        > 0
    )


def note_contact(conn: sqlite3.Connection, domain: str, *, source: str, now: float, verified: bool = True, inbound: bool = False, added_by: int | None = None) -> tuple[KnownServer, bool]:
    """Record a contact with ``domain``. Return the row and ``True`` when this call made the row.

    - ``domain`` is a host name; ``federation_store.normalize_domain`` gives its stored form and raises ``ValueError`` for a value that is not a host name.
    - A row that exists keeps its ``source`` and ``added_by``: they tell how the server became known.
    - ``verified``: the contact has a valid signature, or it is an action of this server or of the admin. It sets ``verified_at`` when that column is NULL.
    - ``inbound`` and ``verified``: a request from the server with a valid signature. It sets ``last_contact_at`` and ends the state ``unavailable`` with ``delivery_restarted_by = 'inbound'`` (design Section 7.1 item 4, decision A3). It does not change the state ``failing``.
    - A suspended domain can be a known server.
    - The limit of decision A4 is in ``note_rejected``, which records a refused request. This function has no limit.
    """
    if source not in SOURCES:
        raise ValueError(f"unknown source of a known server: {source!r}")
    if (source == "admin") != (added_by is not None):
        raise ValueError("added_by is the admin account of the source 'admin' and of no other source")
    normalized = federation_store.normalize_domain(domain)
    contact = now if inbound and verified else None
    made = conn.execute(f"INSERT INTO {TABLE} (domain, source, added_by, created_at, last_contact_at, verified_at) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(domain) DO NOTHING", (normalized, source, added_by, now, contact, now if verified else None)).rowcount > 0
    if not made and verified:
        conn.execute(f"UPDATE {TABLE} SET verified_at=? WHERE domain=? AND verified_at IS NULL", (now, normalized))
    if not made and contact is not None:
        conn.execute(f"UPDATE {TABLE} SET last_contact_at=? WHERE domain=?", (contact, normalized))
        _end_unavailable(conn, normalized, by="inbound", now=now)
    server = get_server(conn, normalized)
    assert server is not None
    return server, made


def _delete_old_unverified(conn: sqlite3.Connection, *, now: float) -> int:
    """Delete the rows that are not verified and had no refused request for ``UNVERIFIED_RETENTION_SECONDS`` (a row without a refused request: from its ``created_at``). Return the number of deleted rows.

    A row stays when the admin added it, when a moderation rule of its own domain exists, when the admin asked for a read, or when it has a delivery state that this server uses: the state ``unavailable``, or a failed delivery in the same time. The step runs in ``note_rejected``, in the transaction of the caller: no operator action and no step at the start are necessary.
    """
    cutoff = now - UNVERIFIED_RETENTION_SECONDS
    return conn.execute(
        f"DELETE FROM {TABLE} WHERE verified_at IS NULL AND source != 'admin' AND added_by IS NULL AND read_requested_at IS NULL AND COALESCE(last_rejected_at, created_at) < ? "
        f"AND delivery_unavailable_at IS NULL AND (delivery_last_failure_at IS NULL OR delivery_last_failure_at < ?) AND domain NOT IN (SELECT domain FROM federation_domain_moderation)",
        (cutoff, cutoff),
    ).rowcount


def note_rejected(conn: sqlite3.Connection, domain: str, *, reason: str, verified: bool, count: int, now: float) -> bool:
    """Record ``count`` inbound requests of ``domain`` that this server refused (design Section 6.2, owner decision SD2). Return ``False`` when the limit of decision A4 stops a new row; then nothing is stored.

    - The call sets ``last_rejected_at`` and ``last_rejected_reason`` and adds ``count`` to ``rejected_count``. It makes a row with the source ``remote_rejected`` when there is none.
    - ``verified``: the signature of the requests was valid (a refusal because of a rule). It sets ``verified_at`` when that column is NULL.
    - A row from requests that are not verified has ``verified_at`` NULL. At most ``UNVERIFIED_ROWS_PER_HOUR`` such rows are made in one hour; the count is from the table. A row that exists is always changed.
    - Before such a new row is made or refused, the old rows that are not verified go (``_delete_old_unverified``).
    - A verified refusal ends the state ``unavailable`` (design Section 7.1 item 4) only when no rule with ``suspend`` applies to the domain. It does not set ``last_contact_at``: a refused request is not an exchange.
    """
    if count < 1:
        raise ValueError("count must be 1 or more")
    normalized = federation_store.normalize_domain(domain)
    if get_server(conn, normalized) is None:
        if not verified:
            _delete_old_unverified(conn, now=now)
            recent = int(conn.execute(f"SELECT COUNT(*) FROM {TABLE} WHERE verified_at IS NULL AND created_at > ?", (now - _UNVERIFIED_WINDOW_SECONDS,)).fetchone()[0])
            if recent >= UNVERIFIED_ROWS_PER_HOUR:
                return False
        conn.execute(f"INSERT INTO {TABLE} (domain, source, created_at, verified_at) VALUES (?, 'remote_rejected', ?, ?)", (normalized, now, now if verified else None))
    conn.execute(f"UPDATE {TABLE} SET last_rejected_at=?, last_rejected_reason=?, rejected_count=rejected_count+? WHERE domain=?", (now, reason[:_MAX_ERROR_LENGTH], count, normalized))
    if verified:
        conn.execute(f"UPDATE {TABLE} SET verified_at=? WHERE domain=? AND verified_at IS NULL", (now, normalized))
        if federation_store.blocking_domain(conn, normalized) is None:
            _end_unavailable(conn, normalized, by="inbound", now=now)
    return True


def _utc_day(at: float) -> str:
    return datetime.fromtimestamp(at, tz=timezone.utc).strftime("%Y-%m-%d")


def _record_failure(conn: sqlite3.Connection, domain: str, *, at: float, error: str | None) -> None:
    """One failed delivery (design Section 7.1 items 1 and 2). The count of days does not change while the server is ``unavailable``.

    - A failure at a time that is not later than the last good delivery has no effect: the good delivery ended that failure state.
    - Only a UTC day that is later than the last counted day of a failure is a new day. Reports can come out of order: a failure of an earlier day is not counted again.
    - ``delivery_last_failure_at`` and ``delivery_last_error`` keep the newest failure.
    """
    server = get_server(conn, domain)
    assert server is not None
    if server.delivery_last_success_at is not None and at <= server.delivery_last_success_at:
        return
    day = _utc_day(at)
    failing_since = at if server.delivery_failing_since is None else server.delivery_failing_since
    days, last_day, unavailable_at = server.delivery_failure_days, server.delivery_last_failure_day, server.delivery_unavailable_at
    if unavailable_at is None and (last_day is None or day > last_day):
        days, last_day = days + 1, day
        if days >= UNAVAILABLE_FAILURE_DAYS:
            unavailable_at = at
    newest = server.delivery_last_failure_at is None or at >= server.delivery_last_failure_at
    last_failure_at = at if newest else server.delivery_last_failure_at
    last_error = (None if error is None else error[:_MAX_ERROR_LENGTH]) if newest else server.delivery_last_error
    conn.execute(
        f"UPDATE {TABLE} SET delivery_last_failure_at=?, delivery_last_error=?, delivery_failing_since=?, delivery_failure_days=?, delivery_last_failure_day=?, delivery_unavailable_at=? WHERE domain=?",
        (last_failure_at, last_error, failing_since, days, last_day, unavailable_at, domain),
    )


def _record_success(conn: sqlite3.Connection, domain: str, *, at: float) -> None:
    """One good delivery (design Section 7.1 item 3). It does not end the state ``unavailable``: only an inbound request or the admin does."""
    conn.execute(f"UPDATE {TABLE} SET delivery_last_success_at=?, delivery_failing_since=NULL, delivery_failure_days=0, delivery_last_failure_day=NULL WHERE domain=?", (at, domain))


def record_delivery_results(conn: sqlite3.Connection, domain: str, *, succeeded: int, failed: int, last_success_at: float | None, last_failure_at: float | None, last_error: str | None, now: float) -> KnownServer:
    """Apply the delivery results of one report of the sidecar for ``domain`` (design Sections 7.1 items 1 to 3 and 7.2). Return the row after the changes.

    - A domain that is not a known server gets a row with the source ``local_delivery``. The row is verified only when the report has a good delivery (``succeeded`` more than 0): a failed delivery proves nothing about the host. A later report with a good delivery sets ``verified_at``.
    - The limit of decision A4 (``note_rejected``) does not refuse this row: this server itself made the delivery, and ``note_contact`` has no limit. As each server that is not verified, the sidecar reads it only when the admin asks (``lease_reads``).
    - ``failed`` more than 0 is one failure at ``last_failure_at``; ``succeeded`` more than 0 is one success at ``last_success_at``. A time that the report does not give is ``now``.
    - The two results are applied in the order of their times. With equal times the failure is first, then the success.
    - A failed delivery is an attempt without an HTTP 2xx answer (decision A2). The seventh different UTC day with a failure and no success between them makes the server ``unavailable`` (decision A1).
    """
    if succeeded < 0 or failed < 0:
        raise ValueError("succeeded and failed must be 0 or more")
    server, _made = note_contact(conn, domain, source="local_delivery", now=now, verified=succeeded > 0)
    events: list[tuple[float, int]] = []
    if failed > 0:
        events.append((now if last_failure_at is None else last_failure_at, 0))
    if succeeded > 0:
        events.append((now if last_success_at is None else last_success_at, 1))
    for at, kind in sorted(events):
        if kind == 0:
            _record_failure(conn, server.domain, at=at, error=last_error)
        else:
            _record_success(conn, server.domain, at=at)
    after = get_server(conn, server.domain)
    assert after is not None
    return after


def restart_delivery(conn: sqlite3.Connection, domain: str, *, by: str, now: float) -> bool:
    """End the state ``unavailable`` of a server (design Section 7.1 item 5). Return ``False`` when the domain is not a known server or the server is not ``unavailable``.

    ``by`` is the stored cause: ``admin:{account_id}`` for the admin action, or ``inbound``. If the next deliveries fail, the count of days starts again at 1.
    """
    if _RESTARTED_BY_RE.fullmatch(by) is None:
        raise ValueError(f"unknown cause of a delivery restart: {by!r}")
    return _end_unavailable(conn, domain, by=by, now=now)


def add_default_server(conn: sqlite3.Connection, *, own_host: str | None, environment: str, now: float) -> KnownServer | None:
    """Make ``DEFAULT_DOMAIN`` a known server, one time for each ``claire.db`` (KNOWLEDGE_FEDERATION_DESIGN.md Section 6.2 rule 4). Return the row when this call made it, else ``None``. The caller commits.

    - The step is for a server that other servers can resolve: the environment ``production`` and a public host that is not below a special-use name. On each other server the step does nothing and stays open, so that a later start with a public name does it.
    - The key ``DEFAULT_DONE_KEY`` of ``meta`` records that the step is done. Thus a server that the admin removed stays removed.
    - The server ``DEFAULT_DOMAIN`` gets no row: a server is not a known server of itself.
    - A row of ``DEFAULT_DOMAIN`` that exists stays as it is.
    """
    if environment != "production" or own_host is None or federation_store.special_use_suffix(own_host) is not None:
        return None
    if conn.execute("SELECT 1 FROM meta WHERE key=?", (DEFAULT_DONE_KEY,)).fetchone() is not None:
        return None
    server, made = (None, False) if own_host == DEFAULT_DOMAIN else note_contact(conn, DEFAULT_DOMAIN, source="default", now=now)
    conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES (?, ?)", (DEFAULT_DONE_KEY, str(now)))
    return server if made else None


def _existing_hosts(conn: sqlite3.Connection, table: str, column: str, time_column: str, *, iri: bool) -> list[tuple[str, float | None]]:
    """The hosts of one column of one table with the oldest time of their rows. Empty when the table or the column is not there. The time is ``None`` when the time column is not there or has no value. A value that gives no host is ignored."""
    columns = _table_columns(conn, table)
    if column not in columns:
        return []
    oldest_sql = f"MIN({time_column})" if time_column in columns else "NULL"
    hosts: list[tuple[str, float | None]] = []
    for value, oldest in conn.execute(f"SELECT {column}, {oldest_sql} FROM {table} WHERE {column} IS NOT NULL GROUP BY {column}").fetchall():
        if iri:
            host = federation_store.iri_host(str(value))
        else:
            try:
                host = federation_store.normalize_domain(str(value))
            except ValueError:
                host = None
        if host is not None:
            hosts.append((host, None if oldest is None else float(oldest)))
    return hosts


def backfill_existing_data(conn: sqlite3.Connection, client: sqlite3.Connection | None, *, own_host: str | None, now: float) -> int | None:
    """Make a known server of each host in the data that this server has, one time for each ``claire.db`` (design Section 6.3 item 3). Return the number of rows that this call made, or ``None`` when the step did not run. The caller commits ``conn``; the step only reads ``client``.

    - The step runs at the start of the ``api`` process and not in the migration of ``store.db``, because the migration does not know the host of this server, and this server gets no row of itself. With ``own_host`` ``None`` the step does nothing and stays open.
    - The key ``BACKFILL_DONE_KEY`` of ``meta`` records that the step is done. Thus a server that the admin removed later stays removed.
    - Sources of ``claire.db``: ``federation_followers.actor_iri``, ``kf_kb_followers.domain``, ``kf_follows.domain``, ``kf_remote_knowledge_bases.domain``. Sources of ``client.db`` (``client``; ``None`` when there is no file): ``federation_following.actor_iri``, ``federation_timeline_items.author_iri``. A table or a column that is not there is not a source.
    - A new row has the source ``existing_data``. Its ``created_at`` is the oldest time of the rows of that host (``now`` when no row of the host has a time), and it is verified from that time. A row that exists does not change.
    """
    if own_host is None:
        return None
    if conn.execute("SELECT 1 FROM meta WHERE key=?", (BACKFILL_DONE_KEY,)).fetchone() is not None:
        return None
    found: list[tuple[str, float | None]] = []
    found += _existing_hosts(conn, "federation_followers", "actor_iri", "created_at", iri=True)
    found += _existing_hosts(conn, "kf_kb_followers", "domain", "created_at", iri=False)
    found += _existing_hosts(conn, "kf_follows", "domain", "created_at", iri=False)
    found += _existing_hosts(conn, "kf_remote_knowledge_bases", "domain", "first_seen_at", iri=False)
    if client is not None:
        found += _existing_hosts(client, "federation_following", "actor_iri", "created_at", iri=True)
        found += _existing_hosts(client, "federation_timeline_items", "author_iri", "received_at", iri=True)
    oldest: dict[str, float] = {}
    for host, at in found:
        if host == own_host:
            continue
        value = now if at is None else at
        oldest[host] = min(oldest.get(host, value), value)
    made = 0
    for host, at in sorted(oldest.items()):
        made += conn.execute(f"INSERT INTO {TABLE} (domain, source, created_at, verified_at) VALUES (?, 'existing_data', ?, ?) ON CONFLICT(domain) DO NOTHING", (host, at, at)).rowcount
    conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES (?, ?)", (BACKFILL_DONE_KEY, str(now)))
    return made


def lease_reads(conn: sqlite3.Connection, *, now: float, limit: int, lease_seconds: float = READ_LEASE_SECONDS) -> list[KnownServer]:
    """Return the known servers that are due for a read, and give a lease on each one (design Section 6.4).

    - A server is read only when it is verified or the admin asked for a read (``read_requested_at``), no rule with ``suspend`` applies to it, and it is not ``unavailable``. A server with a lease that did not end is not due.
    - A server that the admin asked a read for is due at once. Each other server is due when it has no read and no error, or when its last read or error is one interval old: ``CLAIRE_READ_INTERVAL_SECONDS`` for a Claire server, ``OTHER_READ_INTERVAL_SECONDS`` for each other server.
    - The order is: the servers that the admin asked for, then the oldest read first.
    """
    rows = conn.execute(
        f"SELECT {_COLUMNS} FROM {TABLE} WHERE (read_lease_until IS NULL OR read_lease_until <= ?) AND delivery_unavailable_at IS NULL AND (verified_at IS NOT NULL OR read_requested_at IS NOT NULL) ORDER BY read_requested_at IS NULL, COALESCE(last_read_at, 0), domain",
        (now,),
    ).fetchall()
    due: list[KnownServer] = []
    for row in rows:
        server = _server(row)
        if server.read_requested_at is None:
            interval = CLAIRE_READ_INTERVAL_SECONDS if is_claire(server) else OTHER_READ_INTERVAL_SECONDS
            if max(server.last_read_at or 0.0, server.last_error_at or 0.0) > now - interval:
                continue
        if federation_store.blocking_domain(conn, server.domain) is not None:
            continue
        conn.execute(f"UPDATE {TABLE} SET read_lease_until=? WHERE domain=?", (now + lease_seconds, server.domain))
        due.append(server)
        if len(due) >= limit:
            break
    return due


def request_read(conn: sqlite3.Connection, domain: str, *, now: float | None = None) -> bool:
    """Record that the admin asked for a read of a known server now (design Section 6.4 item 4). Return ``False`` when the domain is not a known server. The next ``lease_reads`` gives the server, also when it is not verified; the result of the read removes the request.

    ``now`` is the time of the request. A caller that has no clock of its own gives none, and the time is that of the system clock.
    """
    return conn.execute(f"UPDATE {TABLE} SET read_requested_at=?, read_lease_until=NULL WHERE domain=?", (time.time() if now is None else now, domain)).rowcount > 0


def record_read(conn: sqlite3.Connection, domain: str, *, server_actor_iri: str | None, software_name: str, software_version: str, shared_kb_count: int | None, user_count: int | None, now: float) -> bool:
    """Store the result of a good read of NodeInfo and, for a Claire server, of the server actor. Return ``False`` when the domain is not a known server.

    ``server_actor_iri`` is ``None`` for a server of another software: the sidecar reads the server actor only of a Claire server (design Section 6.4 item 2). ``shared_kb_count`` and ``user_count`` are ``None`` when the read did not give the number. A good read removes the error state and the request of the admin.
    """
    return conn.execute(
        f"UPDATE {TABLE} SET server_actor_iri=?, software_name=?, software_version=?, shared_kb_count=?, user_count=?, last_read_at=?, read_lease_until=NULL, read_requested_at=NULL, error_count=0, last_error=NULL, last_error_at=NULL WHERE domain=?",
        (server_actor_iri, software_name, software_version, shared_kb_count, user_count, now, domain),
    ).rowcount > 0


def record_read_error(conn: sqlite3.Connection, domain: str, *, error: str, now: float) -> bool:
    """Store a failed read: the error code, its time, and the number of failed reads in sequence. Return ``False`` when the domain is not a known server. The data of the last good read stays. A failed read is not a failed delivery: the availability does not change (design Section 6.4 item 3)."""
    return conn.execute(
        f"UPDATE {TABLE} SET read_lease_until=NULL, read_requested_at=NULL, error_count=error_count+1, last_error=?, last_error_at=? WHERE domain=?",
        (error[:_MAX_ERROR_LENGTH], now, domain),
    ).rowcount > 0


def remove_server(conn: sqlite3.Connection, domain: str) -> bool:
    """Delete the row of one known server. Return ``False`` when the domain is not a known server. A later contact or an admin entry makes it known again, with a new row."""
    return conn.execute(f"DELETE FROM {TABLE} WHERE domain=?", (domain,)).rowcount > 0


def server_view(conn: sqlite3.Connection, server: KnownServer) -> dict[str, Any]:
    """Return the API form of one known server: the columns of the row, and the calculated values ``status`` (``blocked`` when a rule with ``suspend`` applies, else ``active``), ``blocked_by``, ``verified``, ``claire``, and ``availability``."""
    blocked_by = federation_store.blocking_domain(conn, server.domain)
    return {
        "domain": server.domain,
        "status": "active" if blocked_by is None else "blocked",
        "blocked_by": blocked_by,
        "source": server.source,
        "created_at": server.created_at,
        "verified": server.verified_at is not None,
        "verified_at": server.verified_at,
        "last_contact_at": server.last_contact_at,
        "last_rejected_at": server.last_rejected_at,
        "last_rejected_reason": server.last_rejected_reason,
        "rejected_count": server.rejected_count,
        "claire": is_claire(server),
        "server_actor": server.server_actor_iri,
        "software_name": server.software_name,
        "software_version": server.software_version,
        "user_count": server.user_count,
        "kb_count": server.shared_kb_count,
        "last_read_at": server.last_read_at,
        "read_requested_at": server.read_requested_at,
        "error_count": server.error_count,
        "last_error": server.last_error,
        "last_error_at": server.last_error_at,
        "availability": availability(server),
        "delivery_last_success_at": server.delivery_last_success_at,
        "delivery_last_failure_at": server.delivery_last_failure_at,
        "delivery_last_error": server.delivery_last_error,
        "delivery_failing_since": server.delivery_failing_since,
        "delivery_failure_days": server.delivery_failure_days,
        "delivery_last_failure_day": server.delivery_last_failure_day,
        "delivery_unavailable_at": server.delivery_unavailable_at,
        "delivery_restarted_at": server.delivery_restarted_at,
        "delivery_restarted_by": server.delivery_restarted_by,
    }
