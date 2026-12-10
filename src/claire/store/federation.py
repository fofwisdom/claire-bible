"""Store functions for the federation tables of ``claire.db`` (Fedify sidecar design Section 10.1, units FP2-1 and FP3-1).

Tables of version 17: ``federation_followers``, ``federation_tombstones``. Tables of version 18: ``federation_objects``, ``federation_outbox``. Tables of version 76: ``federation_domain_moderation`` (before that version: ``federation_domain_blocks``), ``federation_server_purges``. The migrations are in ``store.db``.

- The follower key is ``(account_id, actor_iri)``. ``public_id`` is a time-ordered number (``claire.core.ids``) and is the collection cursor.
- A tombstone has no USERNAME and no foreign key to ``accounts``, because the row must stay after the purge.
- A moderation rule is the decision of the admin for a domain (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 8.2): a severity (``none``, ``limit``, ``suspend``) and three options. The domain is lowercase ASCII (punycode). A rule applies to its domain and to each subdomain; when more than one rule applies to a host, the highest severity applies, and each option of one of the rules applies. A rule with ``suspend`` is a block: no exchange with that domain.
- A published object is one document of one theme. Its ``public_id`` is the object ID and the outbox cursor. A deleted object is a tombstone, and its row is deleted in the same transaction.
- Two operations end a publication, and they are different (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV7). A **withdraw** (``withdraw_object``, the 발행 취소 of the owner) is an edit: the row stays with ``withdrawn_at``, the followers get an ``Update``, and a new publish gives the same object its content again. A **retract** (``retract_object``, the privacy triggers only) is a removal: a tombstone, no row, and a ``Delete``.
- Each outbox task has an account. No function has a default account (design Section 8.3 item 5).
- A task is ready when its status is ``pending`` and it has no lease that is in effect. A lease that the sidecar does not acknowledge ends at ``lease_until``, and the task is ready again.

No function in this module commits. The caller owns the transaction.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import sqlite3
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

from ..core import ids

__all__ = [
    "forget_body_readers",
    "gone_body_readers",
    "record_body_reader",
    "DOCUMENT_QUOTE_POLICY",
    "FederationObject",
    "Follower",
    "ModerationRule",
    "OutboxKind",
    "OutboxTask",
    "PUBLIC_COMMENT_MAX_LENGTH",
    "RenditionObject",
    "SERVER_PURGE_KEEP_SECONDS",
    "SEVERITIES",
    "SPECIAL_USE_SUFFIXES",
    "Severity",
    "Tombstone",
    "TombstoneKind",
    "ack_outbox_task",
    "add_outbox_task",
    "add_tombstone",
    "blocking_domain",
    "count_followers",
    "count_objects",
    "count_pending_tasks",
    "get_follower",
    "get_moderation_rule",
    "get_object",
    "get_object_for_document",
    "get_outbox_task",
    "get_rendition_object",
    "get_tombstone",
    "address_host",
    "iri_host",
    "lease_outbox_tasks",
    "limiting_domain",
    "list_followers",
    "list_moderation_rules",
    "list_objects",
    "moderation_rule",
    "normalize_domain",
    "obfuscated_domain",
    "owning_object",
    "publish_document",
    "recent_server_purges",
    "record_server_purge",
    "rejects_media",
    "rejects_reports",
    "remove_follower",
    "remove_followers_of_actor",
    "remove_moderation_rule",
    "rendition_objects_of",
    "retract_object",
    "server_rules",
    "server_rules_etag",
    "set_moderation_rule",
    "special_use_suffix",
    "sync_rendition_objects",
    "update_follower_inboxes",
    "upsert_follower",
    "withdraw_object",
]

TombstoneKind = Literal["actor", "object"]
Severity = Literal["none", "limit", "suspend"]

_FOLLOWERS_TABLE = "federation_followers"
_FOLLOWER_COLUMNS = "public_id, account_id, actor_iri, inbox_iri, shared_inbox_iri, created_at, updated_at"
_MAX_DOMAIN_LENGTH = 253
_DOMAIN_RE = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*")


@dataclass(frozen=True, slots=True)
class Follower:
    public_id: int
    account_id: int
    actor_iri: str
    inbox_iri: str
    shared_inbox_iri: str | None
    created_at: float
    updated_at: float


@dataclass(frozen=True, slots=True)
class Tombstone:
    public_id: int
    kind: TombstoneKind
    gone_at: float


@dataclass(frozen=True, slots=True)
class ModerationRule:
    """The moderation rule of one domain (``federation_domain_moderation``). ``note`` is private text of the admin; ``public_comment`` is the reason for a public list."""

    domain: str
    severity: Severity
    reject_media: bool
    reject_reports: bool
    obfuscate: bool
    note: str
    public_comment: str
    created_at: float
    created_by: int
    updated_at: float
    updated_by: int


# --- Followers ---------------------------------------------------------------


def _follower(row: sqlite3.Row | tuple) -> Follower:
    public_id, account_id, actor_iri, inbox_iri, shared_inbox_iri, created_at, updated_at = tuple(row)
    return Follower(int(public_id), int(account_id), str(actor_iri), str(inbox_iri), None if shared_inbox_iri is None else str(shared_inbox_iri), float(created_at), float(updated_at))


def get_follower(conn: sqlite3.Connection, account_id: int, actor_iri: str) -> Follower | None:
    row = conn.execute(f"SELECT {_FOLLOWER_COLUMNS} FROM {_FOLLOWERS_TABLE} WHERE account_id=? AND actor_iri=?", (account_id, actor_iri)).fetchone()
    return None if row is None else _follower(row)


def upsert_follower(conn: sqlite3.Connection, *, account_id: int, actor_iri: str, inbox_iri: str, shared_inbox_iri: str | None, salt: bytes, now: float) -> tuple[Follower, bool]:
    """Store one follower. Return the row and ``True`` when this call made the row.

    A second call with the same ``(account_id, actor_iri)`` keeps the row and its ``public_id``. It replaces the inbox addresses if they are different.
    """
    existing = get_follower(conn, account_id, actor_iri)
    if existing is None:

        def _insert(public_id: int) -> None:
            conn.execute(
                f"INSERT INTO {_FOLLOWERS_TABLE} (public_id, account_id, actor_iri, inbox_iri, shared_inbox_iri, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (public_id, account_id, actor_iri, inbox_iri, shared_inbox_iri, now, now),
            )

        try:
            ids.insert_with_timestamp_id(conn, table=_FOLLOWERS_TABLE, column="public_id", salt=salt, insert=_insert, now_ms=lambda: int(now * 1000))
        except sqlite3.IntegrityError:
            # A different connection stored the same follower after the read above. A different constraint failure has no row here.
            existing = get_follower(conn, account_id, actor_iri)
            if existing is None:
                raise
        else:
            made = get_follower(conn, account_id, actor_iri)
            assert made is not None
            return made, True
    if (existing.inbox_iri, existing.shared_inbox_iri) != (inbox_iri, shared_inbox_iri):
        conn.execute(f"UPDATE {_FOLLOWERS_TABLE} SET inbox_iri=?, shared_inbox_iri=?, updated_at=? WHERE account_id=? AND actor_iri=?", (inbox_iri, shared_inbox_iri, now, account_id, actor_iri))
        updated = get_follower(conn, account_id, actor_iri)
        assert updated is not None
        return updated, False
    return existing, False


def remove_follower(conn: sqlite3.Connection, account_id: int, actor_iri: str) -> bool:
    """Delete one follower. Return ``True`` when a row was deleted."""
    return conn.execute(f"DELETE FROM {_FOLLOWERS_TABLE} WHERE account_id=? AND actor_iri=?", (account_id, actor_iri)).rowcount > 0


def remove_followers_of_actor(conn: sqlite3.Connection, actor_iri: str) -> int:
    """Delete a remote actor from the followers of all accounts. Return the number of deleted rows."""
    return int(conn.execute(f"DELETE FROM {_FOLLOWERS_TABLE} WHERE actor_iri=?", (actor_iri,)).rowcount)


def update_follower_inboxes(conn: sqlite3.Connection, actor_iri: str, *, inbox_iri: str, shared_inbox_iri: str | None, now: float) -> int:
    """Replace the inbox addresses of a remote actor in all rows that are different. Return the number of changed rows."""
    return int(
        conn.execute(
            f"UPDATE {_FOLLOWERS_TABLE} SET inbox_iri=?, shared_inbox_iri=?, updated_at=? WHERE actor_iri=? AND (inbox_iri IS NOT ? OR shared_inbox_iri IS NOT ?)",
            (inbox_iri, shared_inbox_iri, now, actor_iri, inbox_iri, shared_inbox_iri),
        ).rowcount
    )


def migrate_follower_actor(conn: sqlite3.Connection, *, old_actor_iri: str, new_actor_iri: str, now: float) -> int:
    """Move follower rows from old_actor_iri to new_actor_iri on an accepted Move. Caller commits."""
    if old_actor_iri == new_actor_iri:
        return 0
    migrated = 0
    for (account_id,) in conn.execute(f"SELECT account_id FROM {_FOLLOWERS_TABLE} WHERE actor_iri=?", (old_actor_iri,)).fetchall():
        aid = int(account_id)
        if get_follower(conn, aid, new_actor_iri) is not None:
            conn.execute(f"DELETE FROM {_FOLLOWERS_TABLE} WHERE account_id=? AND actor_iri=?", (aid, old_actor_iri))
        else:
            conn.execute(f"UPDATE {_FOLLOWERS_TABLE} SET actor_iri=?, updated_at=? WHERE account_id=? AND actor_iri=?", (new_actor_iri, now, aid, old_actor_iri))
        migrated += 1
    return migrated


def count_followers(conn: sqlite3.Connection, account_id: int) -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM {_FOLLOWERS_TABLE} WHERE account_id=?", (account_id,)).fetchone()[0])


def follower_servers(conn: sqlite3.Connection, account_id: int, *, own_host: str | None, software_name: str) -> tuple[int, int]:
    """Count the servers of the followers that get a delivery (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV3): ``(servers, claire_servers)``.

    A server is the host of the follower actor. A follower is not counted when the host of its actor, its inbox, or its shared inbox is blocked: the sidecar sends it nothing (``Sidecar.deliveryRecipients``). A Claire server is this server (``own_host``: accounts of this server follow through the same path, RD30) or a known server (``federation_known_servers``) whose software is ``software_name``. A Claire server that this server does not know counts only as a server.
    """
    servers: set[str] = set()
    for actor_iri, inbox_iri, shared_inbox_iri in conn.execute(f"SELECT actor_iri, inbox_iri, shared_inbox_iri FROM {_FOLLOWERS_TABLE} WHERE account_id=?", (account_id,)):
        host = iri_host(str(actor_iri))
        if host is None:
            continue
        hosts = {host, *(h for h in (iri_host(str(iri)) for iri in (inbox_iri, shared_inbox_iri) if iri) if h is not None)}
        if any(blocking_domain(conn, h) is not None for h in hosts):
            continue
        servers.add(host)
    known = {str(row[0]) for row in conn.execute("SELECT domain FROM federation_known_servers WHERE software_name=?", (software_name,))}
    if own_host is not None:
        known.add(own_host)
    return len(servers), len(servers & known)


def list_followers(conn: sqlite3.Connection, account_id: int, *, limit: int, max_id: int | None = None, min_id: int | None = None, since_id: int | None = None) -> list[Follower]:
    """Return one cursor page of followers, newest first.

    The cursors agree with the collection contract (multi-account design Section 7.4): ``max_id`` gives rows below the number, ``since_id`` gives the newest rows above the number, and ``min_id`` gives the rows immediately above the number.
    """
    if limit < 1:
        raise ValueError("limit must be 1 or more")
    sql = f"SELECT {_FOLLOWER_COLUMNS} FROM {_FOLLOWERS_TABLE} WHERE account_id=?"
    params: list[object] = [account_id]
    if max_id is not None:
        sql += " AND public_id < ?"
        params.append(max_id)
    if min_id is not None:
        sql += " AND public_id > ?"
        params.append(min_id)
    if since_id is not None:
        sql += " AND public_id > ?"
        params.append(since_id)
    sql += f" ORDER BY public_id {'ASC' if min_id is not None else 'DESC'} LIMIT ?"
    params.append(limit)
    rows = [_follower(row) for row in conn.execute(sql, params).fetchall()]
    if min_id is not None:
        rows.reverse()
    return rows


# --- Tombstones --------------------------------------------------------------


def add_tombstone(conn: sqlite3.Connection, public_id: int, kind: TombstoneKind, *, gone_at: float) -> bool:
    """Record that an actor or an object is gone. Return ``True`` when this call made the row. An existing row keeps its time."""
    return conn.execute("INSERT INTO federation_tombstones (public_id, kind, gone_at) VALUES (?, ?, ?) ON CONFLICT(public_id) DO NOTHING", (public_id, kind, gone_at)).rowcount > 0


def get_tombstone(conn: sqlite3.Connection, public_id: int) -> Tombstone | None:
    row = conn.execute("SELECT public_id, kind, gone_at FROM federation_tombstones WHERE public_id=?", (public_id,)).fetchone()
    return None if row is None else Tombstone(int(row[0]), row[1], float(row[2]))


# --- Domains and moderation rules --------------------------------------------


def _is_ip_address(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def normalize_domain(raw: str) -> str:
    """Return the stored form of a host name: lowercase ASCII (punycode), no trailing dot. An IPv4 address is permitted.

    Raise ``ValueError`` for a value that is not a host name (a scheme, a port, a path, a space, an empty label).
    """
    if not isinstance(raw, str):
        raise ValueError("domain must be a string")
    value = raw.strip().lower().removesuffix(".")
    if not value:
        raise ValueError("domain is empty")
    try:
        value = value.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise ValueError(f"domain is not valid: {raw!r}") from exc
    if len(value) > _MAX_DOMAIN_LENGTH or _DOMAIN_RE.fullmatch(value) is None:
        raise ValueError(f"domain is not valid: {raw!r}")
    return value


# The special-use names (RFC 2606, RFC 6761, RFC 6762): the public DNS does not resolve a host that is one of them or below one of them.
SPECIAL_USE_SUFFIXES: tuple[str, ...] = ("test", "example", "invalid", "localhost", "local")


def special_use_suffix(host: str) -> str | None:
    """Return the special-use name that ``host`` is or is below, or ``None``. Other servers cannot resolve such a host."""
    value = host.lower()
    for suffix in SPECIAL_USE_SUFFIXES:
        if value == suffix or value.endswith(f".{suffix}"):
            return suffix
    return None


def iri_host(iri: str) -> str | None:
    """Return the normalized host of an ``http`` or ``https`` IRI, or ``None`` when there is no valid host. The port is not part of the result."""
    try:
        parts = urlsplit(iri)
        host = parts.hostname
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not host:
        return None
    try:
        return normalize_domain(host)
    except ValueError:
        return None


def address_host(text: str) -> str | None:
    """Return the normalized host of the address of an actor or an object: a handle (``@name@host``, ``name@host``, ``acct:name@host``) or an ``http`` or ``https`` IRI. ``None`` when the text has neither form. The sidecar has the same rule (``actorAddressHost``)."""
    value = text.strip()
    if value.startswith(("https://", "http://")):
        return iri_host(value)
    parts = value.lstrip("@").split("@")
    if len(parts) == 2 and parts[0] and parts[1]:
        try:
            return normalize_domain(parts[1])
        except ValueError:
            return None
    return None


SEVERITIES: tuple[Severity, ...] = ("none", "limit", "suspend")
# The largest length of ``public_comment`` (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 8.2).
PUBLIC_COMMENT_MAX_LENGTH = 200
# The record of a purge of a known server stays for this time: the sidecar reads it in ``server_rules`` and deletes its own data of the host.
SERVER_PURGE_KEEP_SECONDS = 86400.0

_MODERATION_TABLE = "federation_domain_moderation"
_MODERATION_COLUMNS = "domain, severity, reject_media, reject_reports, obfuscate, note, public_comment, created_at, created_by, updated_at, updated_by"
_PURGES_TABLE = "federation_server_purges"
# The table of the known servers (``federation.known_servers`` owns it). That module imports this one, so the name is here for the one query of ``server_rules``.
_KNOWN_SERVERS_TABLE = "federation_known_servers"


def _rule(row: sqlite3.Row | tuple) -> ModerationRule:
    domain, severity, reject_media, reject_reports, obfuscate, note, public_comment, created_at, created_by, updated_at, updated_by = tuple(row)
    return ModerationRule(str(domain), severity, bool(reject_media), bool(reject_reports), bool(obfuscate), str(note), str(public_comment), float(created_at), int(created_by), float(updated_at), int(updated_by))


def get_moderation_rule(conn: sqlite3.Connection, domain: str) -> ModerationRule | None:
    """Return the rule that is stored for this normalized domain, or ``None``. A rule of a parent domain is not in the answer (``moderation_rule`` gives the rule that applies)."""
    row = conn.execute(f"SELECT {_MODERATION_COLUMNS} FROM {_MODERATION_TABLE} WHERE domain=?", (domain,)).fetchone()
    return None if row is None else _rule(row)


def list_moderation_rules(conn: sqlite3.Connection) -> list[ModerationRule]:
    """Return all rules in the order of the domain."""
    return [_rule(row) for row in conn.execute(f"SELECT {_MODERATION_COLUMNS} FROM {_MODERATION_TABLE} ORDER BY domain").fetchall()]


def _applicable_rules(conn: sqlite3.Connection, host: str) -> list[ModerationRule]:
    """Return each rule of ``host`` and of its parent domains, the most specific one (the longest domain) first. An IP address has an exact comparison only."""
    candidates = [host]
    if not _is_ip_address(host):
        labels = host.split(".")
        candidates += [".".join(labels[i:]) for i in range(1, len(labels))]
    marks = ",".join("?" for _ in candidates)
    return [_rule(row) for row in conn.execute(f"SELECT {_MODERATION_COLUMNS} FROM {_MODERATION_TABLE} WHERE domain IN ({marks}) ORDER BY LENGTH(domain) DESC", candidates).fetchall()]


_SEVERITY_RANK = {"none": 0, "limit": 1, "suspend": 2}


def moderation_rule(conn: sqlite3.Connection, host: str) -> ModerationRule | None:
    """Return the rule that decides the severity of ``host``, or ``None``. ``host`` must be a normalized host (``iri_host``).

    A rule applies to its domain and to each subdomain. When more than one rule applies, the rule with the highest severity is the answer; with equal severities, the most specific one (the longest domain). Thus a weaker rule of a subdomain does not end the ``suspend`` of a parent domain. The options come from each rule that applies (``rejects_media``, ``rejects_reports``).
    """
    rules = _applicable_rules(conn, host)
    return max(rules, key=lambda rule: _SEVERITY_RANK[rule.severity], default=None)


def blocking_domain(conn: sqlite3.Connection, host: str) -> str | None:
    """Return the domain of the rule with ``suspend`` that applies to ``host``, or ``None``. ``host`` must be a normalized host (``iri_host``). There is no exchange with a host that has such a rule."""
    rule = moderation_rule(conn, host)
    return rule.domain if rule is not None and rule.severity == "suspend" else None


def limiting_domain(conn: sqlite3.Connection, host: str) -> str | None:
    """Return the domain of the rule with ``limit`` that applies to ``host``, or ``None``. ``None`` also when a rule with ``suspend`` applies."""
    rule = moderation_rule(conn, host)
    return rule.domain if rule is not None and rule.severity == "limit" else None


def rejects_media(conn: sqlite3.Connection, host: str) -> bool:
    """Return ``True`` when a rule that applies to ``host`` has the option "reject media files". ``False`` with ``suspend``: the option has no added effect there."""
    rules = _applicable_rules(conn, host)
    return any(rule.reject_media for rule in rules) and all(rule.severity != "suspend" for rule in rules)


def rejects_reports(conn: sqlite3.Connection, host: str) -> bool:
    """Return ``True`` when a rule that applies to ``host`` has the option "reject reports". ``False`` with ``suspend``: the option has no added effect there."""
    rules = _applicable_rules(conn, host)
    return any(rule.reject_reports for rule in rules) and all(rule.severity != "suspend" for rule in rules)


def set_moderation_rule(conn: sqlite3.Connection, domain: str, *, severity: Severity, reject_media: bool, reject_reports: bool, obfuscate: bool, note: str, public_comment: str, by: int, now: float) -> tuple[ModerationRule | None, ModerationRule | None]:
    """Store the rule of a domain. Return the rule before and the rule after the call.

    - ``domain`` gets its stored form from ``normalize_domain``, which raises ``ValueError`` for a value that is not a host name. A severity that is not in ``SEVERITIES`` and a ``public_comment`` of more than ``PUBLIC_COMMENT_MAX_LENGTH`` characters raise ``ValueError`` too.
    - A rule with the severity ``none`` and none of the three options is not stored: the row is deleted, and the rule after the call is ``None``.
    - A new row has ``by`` and ``now`` as its maker and as its last change. A row that exists keeps ``created_at`` and ``created_by``. A call that changes no value changes no row.
    - This function changes only the rule. The caller does the effects of a new ``suspend`` or of a new "reject media files" (``federation.server_purge``).
    """
    if severity not in SEVERITIES:
        raise ValueError(f"unknown severity of a moderation rule: {severity!r}")
    if len(public_comment) > PUBLIC_COMMENT_MAX_LENGTH:
        raise ValueError(f"public_comment is longer than {PUBLIC_COMMENT_MAX_LENGTH} characters")
    normalized = normalize_domain(domain)
    before = get_moderation_rule(conn, normalized)
    if severity == "none" and not (reject_media or reject_reports or obfuscate):
        conn.execute(f"DELETE FROM {_MODERATION_TABLE} WHERE domain=?", (normalized,))
        return before, None
    values = (severity, int(reject_media), int(reject_reports), int(obfuscate), note, public_comment)
    if before is None:
        conn.execute(f"INSERT INTO {_MODERATION_TABLE} ({_MODERATION_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (normalized, *values, now, by, now, by))
    elif (before.severity, int(before.reject_media), int(before.reject_reports), int(before.obfuscate), before.note, before.public_comment) != values:
        conn.execute(f"UPDATE {_MODERATION_TABLE} SET severity=?, reject_media=?, reject_reports=?, obfuscate=?, note=?, public_comment=?, updated_at=?, updated_by=? WHERE domain=?", (*values, now, by, normalized))
    return before, get_moderation_rule(conn, normalized)


def remove_moderation_rule(conn: sqlite3.Connection, domain: str) -> bool:
    """Delete the rule of a domain. Return ``True`` when a row was deleted. No data that a ``suspend`` deleted comes back."""
    return conn.execute(f"DELETE FROM {_MODERATION_TABLE} WHERE domain=?", (normalize_domain(domain),)).rowcount > 0


def obfuscated_domain(domain: str) -> str:
    """Return the form of a domain for a public list of the rules (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 8.4): each label keeps its first character, and each other character of a label that is not the last label becomes ``*``. ``social.example.org`` gives ``s*****.e******.org``."""
    labels = domain.split(".")
    return ".".join([label[:1] + "*" * (len(label) - 1) for label in labels[:-1]] + labels[-1:])


def record_server_purge(conn: sqlite3.Connection, domain: str, *, now: float) -> None:
    """Record that the data of a known server was purged at ``now`` (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 9). ``domain`` is the normalized host. A second purge of the same host replaces its time. Each record that is older than ``SERVER_PURGE_KEEP_SECONDS`` is deleted."""
    conn.execute(f"DELETE FROM {_PURGES_TABLE} WHERE purged_at <= ?", (now - SERVER_PURGE_KEEP_SECONDS,))
    conn.execute(f"INSERT INTO {_PURGES_TABLE} (domain, purged_at) VALUES (?, ?) ON CONFLICT(domain) DO UPDATE SET purged_at=excluded.purged_at", (domain, now))


def recent_server_purges(conn: sqlite3.Connection, *, now: float) -> list[tuple[str, float]]:
    """Return the purges of the last ``SERVER_PURGE_KEEP_SECONDS`` as (host, time), in the order of the host. An older record is not in the answer; the next ``record_server_purge`` deletes it."""
    return [(str(domain), float(at)) for domain, at in conn.execute(f"SELECT domain, purged_at FROM {_PURGES_TABLE} WHERE purged_at > ? ORDER BY domain", (now - SERVER_PURGE_KEEP_SECONDS,)).fetchall()]


def server_rules(conn: sqlite3.Connection) -> dict[str, list]:
    """Return the answer of the internal route ``GET /server-rules`` (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 14.3, PRIVATE_NETWORK_FEDERATION_DESIGN.md Section 5.1). Each list is in the order of the domain.

    - ``suspended``: the domains of the rules with ``suspend``. ``reject_media``: the domains of the other rules with the option "reject media files". The reader applies a domain of these two lists to its subdomains too.
    - ``unavailable``: the hosts of the known servers that get no delivery (exact hosts).
    - ``purged``: the records of ``federation_server_purges`` as ``{"host", "at"}`` (exact hosts). The function has no clock: the list has each record that ``record_server_purge`` did not delete.
    - ``private_allowlist``: admin-configured private network FQDN entries as ``{"host", "include_subdomains"}`` sorted by host ascending.
    """
    from ..federation import private_network

    rules = list_moderation_rules(conn)
    return {
        "suspended": [rule.domain for rule in rules if rule.severity == "suspend"],
        "unavailable": [str(row[0]) for row in conn.execute(f"SELECT domain FROM {_KNOWN_SERVERS_TABLE} WHERE delivery_unavailable_at IS NOT NULL ORDER BY domain").fetchall()],
        "reject_media": [rule.domain for rule in rules if rule.reject_media and rule.severity != "suspend"],
        "purged": [{"host": str(domain), "at": float(at)} for domain, at in conn.execute(f"SELECT domain, purged_at FROM {_PURGES_TABLE} ORDER BY domain").fetchall()],
        "private_allowlist": private_network.server_rules_private_allowlist(conn),
    }


def server_rules_etag(conn: sqlite3.Connection) -> str:
    """Return a strong entity tag for ``server_rules``. It changes when a list changes."""
    digest = hashlib.sha256(json.dumps(server_rules(conn), sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    return f'"{digest[:32]}"'


# --- Published objects and the outbox (version 18) ---------------------------

OutboxKind = Literal["create", "update", "delete", "update_actor", "delete_actor", "move"]
OutboxStatus = Literal["pending", "handed_off", "rejected"]

_OBJECTS_TABLE = "federation_objects"
_OBJECT_COLUMNS = "public_id, account_id, kb_id, document_id, published_by_account_id, published_at, updated_at, withdrawn_at, portable_path"
# A published document is always quotable (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.7, ``claire.db`` version 49): the policy is not data.
DOCUMENT_QUOTE_POLICY = "public"
_TASK_COLUMNS = "id, account_id, kind, object_public_id, status, lease_until, error_code, created_at, handed_off_at"


@dataclass(frozen=True, slots=True)
class FederationObject:
    public_id: int
    account_id: int
    kb_id: int
    document_id: str
    published_by_account_id: int
    published_at: float
    updated_at: float
    # The time of the withdraw (``claire.db`` version 67), or ``None`` for an object that is published now. A withdrawn object exists (its ID, its opinions, its reactions), but it is not published: no list has it and its body is not offered.
    withdrawn_at: float | None
    portable_path: str | None = None


@dataclass(frozen=True, slots=True)
class RenditionObject:
    """The object of a rendition that is not the 대표 정리본 (``claire.db`` version 52). ``parent_public_id`` is the document object."""

    public_id: int
    parent_public_id: int
    template: str
    created_at: float
    updated_at: float


_RENDITION_OBJECTS_TABLE = "federation_rendition_objects"
_RENDITION_OBJECT_COLUMNS = "public_id, parent_public_id, template, created_at, updated_at"


@dataclass(frozen=True, slots=True)
class OutboxTask:
    id: int
    account_id: int
    kind: OutboxKind
    object_public_id: int | None
    status: OutboxStatus
    lease_until: float | None
    error_code: str | None
    created_at: float
    handed_off_at: float | None


def _object(row: sqlite3.Row | tuple) -> FederationObject:
    v = tuple(row)
    return FederationObject(int(v[0]), int(v[1]), int(v[2]), str(v[3]), int(v[4]), float(v[5]), float(v[6]), None if v[7] is None else float(v[7]), None if len(v) < 9 or v[8] is None else str(v[8]))


def _task(row: sqlite3.Row | tuple) -> OutboxTask:
    task_id, account_id, kind, object_public_id, status, lease_until, error_code, created_at, handed_off_at = tuple(row)
    return OutboxTask(int(task_id), int(account_id), kind, None if object_public_id is None else int(object_public_id), status, None if lease_until is None else float(lease_until), error_code, float(created_at), None if handed_off_at is None else float(handed_off_at))


def get_object(conn: sqlite3.Connection, public_id: int) -> FederationObject | None:
    row = conn.execute(f"SELECT {_OBJECT_COLUMNS} FROM {_OBJECTS_TABLE} WHERE public_id=?", (public_id,)).fetchone()
    return None if row is None else _object(row)


def _rendition_object(row: sqlite3.Row | tuple) -> RenditionObject:
    public_id, parent, template, created_at, updated_at = tuple(row)
    return RenditionObject(int(public_id), int(parent), str(template), float(created_at), float(updated_at))


def get_rendition_object(conn: sqlite3.Connection, public_id: int) -> RenditionObject | None:
    """The rendition object with this number, or ``None``."""
    row = conn.execute(f"SELECT {_RENDITION_OBJECT_COLUMNS} FROM {_RENDITION_OBJECTS_TABLE} WHERE public_id=?", (public_id,)).fetchone()
    return None if row is None else _rendition_object(row)


def rendition_objects_of(conn: sqlite3.Connection, parent_public_id: int) -> list[RenditionObject]:
    """The rendition objects of a document object in the template order."""
    from ..extract.rendition_templates import RENDITION_TEMPLATE_IDS

    order = {template: index for index, template in enumerate(RENDITION_TEMPLATE_IDS)}
    rows = conn.execute(f"SELECT {_RENDITION_OBJECT_COLUMNS} FROM {_RENDITION_OBJECTS_TABLE} WHERE parent_public_id=?", (parent_public_id,)).fetchall()
    return sorted((_rendition_object(row) for row in rows), key=lambda r: order.get(r.template, len(order)))


def owning_object(conn: sqlite3.Connection, public_id: int) -> tuple[FederationObject, RenditionObject | None] | None:
    """The document object of a number of an own published object: (the document object, ``None``) for a document object, (its document object, the rendition object) for a rendition object, else ``None``. A withdrawn object is in the answer: it exists. A caller that needs a publication reads ``withdrawn_at``."""
    obj = get_object(conn, public_id)
    if obj is not None:
        return obj, None
    rendition = get_rendition_object(conn, public_id)
    if rendition is None:
        return None
    parent = get_object(conn, rendition.parent_public_id)
    return None if parent is None else (parent, rendition)


def _id_salt(conn: sqlite3.Connection) -> bytes:
    row = conn.execute("SELECT value FROM server_settings WHERE key='id_salt'").fetchone()
    if row is None or not row[0]:
        raise RuntimeError("server_settings.id_salt is missing")
    return bytes.fromhex(str(row[0]))


def record_body_reader(conn: sqlite3.Connection, object_public_id: int, server_actor_iri: str, *, now: float) -> None:
    """Record that the server actor of another server read the body of an own rendition object (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.4 rule 4). The caller commits."""
    conn.execute(
        "INSERT INTO federation_body_readers (object_public_id, server_actor_iri, first_read_at, last_read_at) VALUES (?, ?, ?, ?) ON CONFLICT(object_public_id, server_actor_iri) DO UPDATE SET last_read_at=excluded.last_read_at",
        (object_public_id, server_actor_iri, now, now),
    )


def _mark_readers_gone(conn: sqlite3.Connection, object_public_id: int, *, template: str, account_id: int, now: float) -> None:
    """The body of the object is not offered from now: its readers get the mark that the knowledge outbox reads (one ``Delete`` to these readers only)."""
    conn.execute("UPDATE federation_body_readers SET gone_at=?, template=?, account_id=? WHERE object_public_id=? AND gone_at IS NULL", (now, template, account_id, object_public_id))


def _readers_gone(conn: sqlite3.Connection, object_public_id: int, *, template: str, account_id: int, now: float) -> None:
    """The object is gone: its readers get the mark of ``_mark_readers_gone``, and its +1 marks go away (Section 5.12 rule 14)."""
    from . import plus_ones

    plus_ones.delete_for_object(conn, object_public_id)
    _mark_readers_gone(conn, object_public_id, template=template, account_id=account_id, now=now)


def gone_body_readers(conn: sqlite3.Connection) -> list[tuple[int, str, int, list[str]]]:
    """The gone objects with readers: (number, template, account, the server actors). The knowledge outbox sends one ``Delete`` for each, then calls ``forget_body_readers``."""
    grouped: dict[tuple[int, str, int], list[str]] = {}
    for public_id, actor, template, account_id in conn.execute("SELECT object_public_id, server_actor_iri, template, account_id FROM federation_body_readers WHERE gone_at IS NOT NULL ORDER BY object_public_id, server_actor_iri"):
        grouped.setdefault((int(public_id), str(template), int(account_id)), []).append(str(actor))
    return [(public_id, template, account_id, actors) for (public_id, template, account_id), actors in grouped.items()]


def forget_body_readers(conn: sqlite3.Connection, object_public_id: int) -> None:
    conn.execute("DELETE FROM federation_body_readers WHERE object_public_id=? AND gone_at IS NOT NULL", (object_public_id,))


def _number_taken(conn: sqlite3.Connection, number: int) -> bool:
    return conn.execute(f"SELECT 1 FROM {_OBJECTS_TABLE} WHERE public_id=? UNION ALL SELECT 1 FROM {_RENDITION_OBJECTS_TABLE} WHERE public_id=? UNION ALL SELECT 1 FROM federation_tombstones WHERE public_id=?", (number, number, number)).fetchone() is not None


def sync_rendition_objects(conn: sqlite3.Connection, *, kb_id: int, document_id: str, now: float) -> None:
    """Make the rendition objects of a published document match its renditions (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.5): a new rendition gets an object, a changed rendition changes ``updated_at``, and an object without its rendition gets a tombstone. A document that is not published has no rendition objects. A withdrawn object keeps its rendition objects as they are; the next publish makes them match. No activity goes to followers (Section 5.4 rule 2: pull first). The caller commits."""
    obj = get_object_for_document(conn, kb_id=kb_id, document_id=document_id)
    if obj is None or obj.withdrawn_at is not None:
        return
    from ..extract.rendition_templates import PRIMARY_RENDITION_TEMPLATE
    from . import document_renditions as renditions_store

    renditions = {r.template: r for r in renditions_store.list_renditions(conn, document_id, kb_id) if r.template != PRIMARY_RENDITION_TEMPLATE}
    existing = {r.template: r for r in rendition_objects_of(conn, obj.public_id)}
    for template, rendition_object in existing.items():
        rendition = renditions.get(template)
        if rendition is None:
            add_tombstone(conn, rendition_object.public_id, "object", gone_at=now)
            conn.execute(f"DELETE FROM {_RENDITION_OBJECTS_TABLE} WHERE public_id=?", (rendition_object.public_id,))
            _readers_gone(conn, rendition_object.public_id, template=rendition_object.template, account_id=obj.account_id, now=now)
        elif rendition.updated_at > rendition_object.updated_at:
            conn.execute(f"UPDATE {_RENDITION_OBJECTS_TABLE} SET updated_at=? WHERE public_id=?", (rendition.updated_at, rendition_object.public_id))
    for template, rendition in renditions.items():
        if template in existing:
            continue

        def _insert(public_id: int, template: str = template, at: float = max(now, rendition.updated_at)) -> None:
            conn.execute(f"INSERT INTO {_RENDITION_OBJECTS_TABLE} (public_id, parent_public_id, template, created_at, updated_at) VALUES (?, ?, ?, ?, ?)", (public_id, obj.public_id, template, at, at))

        # The objects of the documents and the renditions share one number space (``/ap/objects/{public_id}``), and a number with a tombstone is not used again.
        ids.insert_with_timestamp_id(conn, table=_RENDITION_OBJECTS_TABLE, column="public_id", salt=_id_salt(conn), insert=_insert, now_ms=lambda: int(now * 1000), is_taken=lambda number: _number_taken(conn, number))


def get_object_for_document(conn: sqlite3.Connection, *, kb_id: int, document_id: str) -> FederationObject | None:
    """The object of a document, or ``None``. A withdrawn object is in the answer (``withdrawn_at``): the caller decides if it needs an object or a publication."""
    row = conn.execute(f"SELECT {_OBJECT_COLUMNS} FROM {_OBJECTS_TABLE} WHERE kb_id=? AND document_id=?", (kb_id, document_id)).fetchone()
    return None if row is None else _object(row)


def add_outbox_task(conn: sqlite3.Connection, *, account_id: int, kind: OutboxKind, object_public_id: int | None, now: float) -> OutboxTask:
    """Add one task with the status ``pending``. ``account_id`` is the account whose actor sends the activity."""
    if isinstance(account_id, bool) or not isinstance(account_id, int):
        raise TypeError("account_id must be an int")
    cur = conn.execute("INSERT INTO federation_outbox (account_id, kind, object_public_id, status, created_at) VALUES (?, ?, ?, 'pending', ?)", (account_id, kind, object_public_id, now))
    task = get_outbox_task(conn, int(cur.lastrowid))
    assert task is not None
    return task


def get_outbox_task(conn: sqlite3.Connection, task_id: int) -> OutboxTask | None:
    row = conn.execute(f"SELECT {_TASK_COLUMNS} FROM federation_outbox WHERE id=?", (task_id,)).fetchone()
    return None if row is None else _task(row)


def publish_document(conn: sqlite3.Connection, *, account_id: int, kb_id: int, document_id: str, published_by_account_id: int, salt: bytes, now: float) -> tuple[FederationObject, OutboxTask, bool]:
    """Publish one document, or publish it again. Return the object, the task, and ``True`` when this call made the object.

    The first call makes the object row and a ``create`` task. A later call changes ``updated_at`` and makes an ``update`` task. The caller commits: the object row and the task row must be in one transaction (design Section 9.3 item 1).

    A publish of a withdrawn object (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV7) is such a later call: it clears ``withdrawn_at``, so the same object (the same ID, the same ``published_at``) shows its content again, and its rendition objects change with it.
    """
    existing = get_object_for_document(conn, kb_id=kb_id, document_id=document_id)
    if existing is None:

        def _insert(public_id: int) -> None:
            conn.execute(
                f"INSERT INTO {_OBJECTS_TABLE} (public_id, account_id, kb_id, document_id, published_by_account_id, published_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (public_id, account_id, kb_id, document_id, published_by_account_id, now, now),
            )

        public_id = ids.insert_with_timestamp_id(conn, table=_OBJECTS_TABLE, column="public_id", salt=salt, insert=_insert, now_ms=lambda: int(now * 1000), is_taken=lambda number: _number_taken(conn, number))
        made = get_object(conn, public_id)
        assert made is not None
        _store_content_digest(conn, made)
        sync_rendition_objects(conn, kb_id=kb_id, document_id=document_id, now=now)
        return made, add_outbox_task(conn, account_id=account_id, kind="create", object_public_id=public_id, now=now), True
    if existing.account_id != account_id:
        raise ValueError("the object is of a different account")
    conn.execute(f"UPDATE {_OBJECTS_TABLE} SET updated_at=?, withdrawn_at=NULL WHERE public_id=?", (now, existing.public_id))
    if existing.withdrawn_at is not None:
        # The record of each rendition object changes from the mask to its content.
        conn.execute(f"UPDATE {_RENDITION_OBJECTS_TABLE} SET updated_at=? WHERE parent_public_id=?", (now, existing.public_id))
    updated = get_object(conn, existing.public_id)
    assert updated is not None
    _store_content_digest(conn, updated)
    sync_rendition_objects(conn, kb_id=kb_id, document_id=document_id, now=now)
    return updated, add_outbox_task(conn, account_id=account_id, kind="update", object_public_id=existing.public_id, now=now), False


def summary_paragraphs(text: str | None) -> list[str]:
    """The paragraphs of a summary as plain text. A blank line (empty, or with only spaces) separates two paragraphs. In a paragraph, each run of spaces and tabs becomes one space, and a single line break stays as ``\n``. Empty when the text has no visible character. The object of a published document (``federation_routes.published_abstract_paragraphs``) and ``object_content_digest`` use this one rule."""
    paragraphs: list[str] = []
    lines: list[str] = []
    for raw in (text or "").splitlines():
        line = " ".join(raw.split())
        if line:
            lines.append(line)
        elif lines:
            paragraphs.append("\n".join(lines))
            lines = []
    if lines:
        paragraphs.append("\n".join(lines))
    return paragraphs


def object_content_digest(conn: sqlite3.Connection, obj: FederationObject, *, now: float) -> str:
    """The digest of the parts of a published document that are in its object (design Section 5.5): the first line (the title of the 대표 정리본 body, else the document title; PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV5), the summary in its paragraphs (``summary_paragraphs``; else that first line), and the token of the share page. The rest of the body is not a part. A change of the paragraph breaks or of the line breaks of the summary changes the digest."""
    from . import db as dbm
    from .document_renditions import published_title

    row = conn.execute("SELECT title, detail FROM documents WHERE id=? AND kb_id=?", (obj.document_id, obj.kb_id)).fetchone()
    name = published_title(row[0] if row else "", row[1] if row else "")
    summary = "\n\n".join(summary_paragraphs(dbm.latest_extraction_summary(conn, obj.document_id, kb_id=obj.kb_id))) or name
    from . import permalinks

    token = permalinks.token_of(conn, "document", obj.document_id)
    return hashlib.sha256(f"{name}\x00{summary}\x00{token or ''}".encode("utf-8")).hexdigest()


def _store_content_digest(conn: sqlite3.Connection, obj: FederationObject) -> None:
    conn.execute(f"UPDATE {_OBJECTS_TABLE} SET content_digest=? WHERE public_id=?", (object_content_digest(conn, obj, now=obj.updated_at), obj.public_id))


def sync_object_content(conn: sqlite3.Connection, *, kb_id: int, document_id: str, now: float) -> OutboxTask | None:
    """Compare the object content of a published document with the content that the followers got last. A change of the first line, of the summary, or of the share link makes an ``update`` task (design Section 5.5 rule 5); another change of the body makes none. An object without a stored digest (from before ``claire.db`` version 23) only gets its digest (rule 7). A withdrawn object shows no content of the document, so it gets no task; the next publish stores its digest. The caller commits."""
    obj = get_object_for_document(conn, kb_id=kb_id, document_id=document_id)
    if obj is None or obj.withdrawn_at is not None:
        return None
    digest = object_content_digest(conn, obj, now=now)
    stored = conn.execute(f"SELECT content_digest FROM {_OBJECTS_TABLE} WHERE public_id=?", (obj.public_id,)).fetchone()[0]
    if stored == digest:
        return None
    conn.execute(f"UPDATE {_OBJECTS_TABLE} SET content_digest=?, updated_at=? WHERE public_id=?", (digest, obj.updated_at if stored is None else now, obj.public_id))
    if stored is None:
        return None
    return add_outbox_task(conn, account_id=obj.account_id, kind="update", object_public_id=obj.public_id, now=now)


def withdraw_object(conn: sqlite3.Connection, obj: FederationObject, *, now: float) -> OutboxTask | None:
    """Withdraw one published object (the 발행 취소 of the owner, PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV7): set ``withdrawn_at`` and make an ``update`` task. Return the task, or ``None`` for an object that is withdrawn (nothing changes). The caller commits: the changes must be in one transaction.

    A withdraw is an edit, not a removal. The object row, the rendition object rows, the +1 marks, the reactions, and the opinions stay, and the object ID gives the object (its record has the title of a withdrawn publication and a mask in place of its text). The body is not offered while the object is withdrawn: the readers of each body get the mark for the ``Delete`` of the knowledge outbox, as for ``retract_object``.
    """
    if obj.withdrawn_at is not None:
        return None
    for rendition_object in rendition_objects_of(conn, obj.public_id):
        _mark_readers_gone(conn, rendition_object.public_id, template=rendition_object.template, account_id=obj.account_id, now=now)
    _mark_readers_gone(conn, obj.public_id, template="standard", account_id=obj.account_id, now=now)
    # The record of each rendition object changes to the mask at this time.
    conn.execute(f"UPDATE {_RENDITION_OBJECTS_TABLE} SET updated_at=? WHERE parent_public_id=?", (now, obj.public_id))
    conn.execute(f"UPDATE {_OBJECTS_TABLE} SET withdrawn_at=?, updated_at=? WHERE public_id=?", (now, now, obj.public_id))
    return add_outbox_task(conn, account_id=obj.account_id, kind="update", object_public_id=obj.public_id, now=now)


def retract_object(conn: sqlite3.Connection, obj: FederationObject, *, now: float) -> OutboxTask:
    """Delete one published object: write its tombstone, delete its row, and make a ``delete`` task. The caller commits: the three changes must be in one transaction.

    This is the removal of the privacy triggers (``retract_objects``). The 발행 취소 of the owner is ``withdraw_object``, which removes nothing. A withdrawn object is removed in the same way as a published one.

    The rendition objects of the document get their tombstones too. No ``Delete`` of a rendition object goes to followers, because no ``Create`` went to them (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.4 rule 2); the delete list of the body readers comes with phase E5.
    """
    for rendition_object in rendition_objects_of(conn, obj.public_id):
        add_tombstone(conn, rendition_object.public_id, "object", gone_at=now)
        conn.execute(f"DELETE FROM {_RENDITION_OBJECTS_TABLE} WHERE public_id=?", (rendition_object.public_id,))
        _readers_gone(conn, rendition_object.public_id, template=rendition_object.template, account_id=obj.account_id, now=now)
    # The document object is its 대표 정리본: the readers of its body get the Delete too.
    _readers_gone(conn, obj.public_id, template="standard", account_id=obj.account_id, now=now)
    add_tombstone(conn, obj.public_id, "object", gone_at=now)
    conn.execute(f"DELETE FROM {_OBJECTS_TABLE} WHERE public_id=?", (obj.public_id,))
    return add_outbox_task(conn, account_id=obj.account_id, kind="delete", object_public_id=obj.public_id, now=now)


def retract_objects(conn: sqlite3.Connection, *, kb_id: int, document_ids: list[str] | None = None, now: float) -> list[OutboxTask]:
    """Delete the objects of a theme, or of some documents of that theme, with ``retract_object``: the published ones and the withdrawn ones. Return the ``delete`` tasks.

    This is the privacy trigger of design Section 9.4: the caller uses it in the transaction that makes the theme private, purges the documents, or deletes the theme. The caller commits.
    """
    sql = f"SELECT {_OBJECT_COLUMNS} FROM {_OBJECTS_TABLE} WHERE kb_id=?"
    params: list[object] = [kb_id]
    if document_ids is not None:
        if not document_ids:
            return []
        sql += f" AND document_id IN ({','.join('?' for _ in document_ids)})"
        params += list(document_ids)
    return [retract_object(conn, _object(row), now=now) for row in conn.execute(sql + " ORDER BY public_id", params).fetchall()]


def purge_account_federation(conn: sqlite3.Connection, *, account_id: int, public_id: int, was_actor: bool, send_delete: bool, now: float) -> OutboxTask | None:
    """Apply the purge of an account to the federation data (design Section 8.1). Return the ``delete_actor`` task, or ``None`` when there is none. The caller commits.

    - Each published object of the account and each of its rendition objects gets a tombstone, loses its +1 marks, and is deleted. If ``send_delete`` is true, its body readers are marked gone for ``delete_rendition``; otherwise its body-reader rows are deleted. No ``delete`` task is made for followers: the ``Delete`` of the actor removes the objects on a remote server.
    - Each ``pending`` task of the account gets the result ``rejected`` with the code ``account_purged``.
    - ``was_actor``: the actor ID gets a tombstone, and it returns 410 from then on.
    - ``send_delete`` and one follower or more: a ``delete_actor`` task is made, and the followers stay until the acknowledgement of that task (``finish_delete_actor``). If not, the followers are deleted now.
    """
    from . import plus_ones

    def _retire_object(obj_public_id: int, template: str) -> None:
        add_tombstone(conn, obj_public_id, "object", gone_at=now)
        if send_delete:
            _readers_gone(conn, obj_public_id, template=template, account_id=account_id, now=now)
        else:
            plus_ones.delete_for_object(conn, obj_public_id)
            conn.execute("DELETE FROM federation_body_readers WHERE object_public_id=?", (obj_public_id,))

    for row in conn.execute(f"SELECT public_id FROM {_OBJECTS_TABLE} WHERE account_id=?", (account_id,)).fetchall():
        doc_public_id = int(row[0])
        for r in rendition_objects_of(conn, doc_public_id):
            _retire_object(r.public_id, r.template)
            conn.execute(f"DELETE FROM {_RENDITION_OBJECTS_TABLE} WHERE public_id=?", (r.public_id,))
        _retire_object(doc_public_id, "standard")
    conn.execute(f"DELETE FROM {_OBJECTS_TABLE} WHERE account_id=?", (account_id,))
    conn.execute("UPDATE federation_outbox SET status='rejected', error_code='account_purged', lease_until=NULL WHERE account_id=? AND status='pending'", (account_id,))
    if was_actor:
        add_tombstone(conn, public_id, "actor", gone_at=now)
    if was_actor and send_delete and count_followers(conn, account_id) > 0:
        return add_outbox_task(conn, account_id=account_id, kind="delete_actor", object_public_id=None, now=now)
    conn.execute("DELETE FROM federation_followers WHERE account_id=?", (account_id,))
    return None


def has_pending_delete_actor(conn: sqlite3.Connection, account_id: int) -> bool:
    """Return ``True`` while the account has a ``delete_actor`` task that the sidecar did not acknowledge. In that time the sidecar can read the keys and the followers of the purged account."""
    return conn.execute("SELECT 1 FROM federation_outbox WHERE account_id=? AND kind='delete_actor' AND status='pending' LIMIT 1", (account_id,)).fetchone() is not None


def finish_delete_actor(conn: sqlite3.Connection, account_id: int) -> int:
    """Delete the followers of a purged account after the acknowledgement of its ``delete_actor`` task. Return the number of deleted rows. The caller commits and deletes the keys in ``auth.db``."""
    return conn.execute("DELETE FROM federation_followers WHERE account_id=?", (account_id,)).rowcount


def requeue_handed_off_tasks(conn: sqlite3.Connection, *, since: float) -> int:
    """Set the tasks with the status ``handed_off`` and a handoff time at or after ``since`` to ``pending`` again. Return the number of tasks. The caller commits.

    This is the recovery for a lost sidecar database (design Section 9.4): the deliveries that were in the queue of the sidecar are lost, and a second handoff makes the same activities.
    """
    return conn.execute("UPDATE federation_outbox SET status='pending', lease_until=NULL, handed_off_at=NULL WHERE status='handed_off' AND handed_off_at >= ?", (since,)).rowcount


_PUBLIC_THEMES_ONLY = " AND kb_id IN (SELECT id FROM knowledge_bases WHERE is_public=1)"
# A withdrawn object is not published: no list and no count of published objects has it.
_PUBLISHED_NOW = " AND withdrawn_at IS NULL"


def count_objects(conn: sqlite3.Connection, account_id: int, *, public_themes_only: bool = False) -> int:
    """Return the number of published objects of an account, without the withdrawn ones. ``public_themes_only`` leaves out the objects of a theme that is not public now."""
    return int(conn.execute(f"SELECT COUNT(*) FROM {_OBJECTS_TABLE} WHERE account_id=?{_PUBLISHED_NOW}{_PUBLIC_THEMES_ONLY if public_themes_only else ''}", (account_id,)).fetchone()[0])


def list_objects(conn: sqlite3.Connection, account_id: int, *, limit: int, max_id: int | None = None, min_id: int | None = None, since_id: int | None = None, public_themes_only: bool = False) -> list[FederationObject]:
    """Return one cursor page of the published objects of an account, newest first, without the withdrawn ones. The cursors are those of ``list_followers``. ``public_themes_only`` leaves out the objects of a theme that is not public now."""
    if limit < 1:
        raise ValueError("limit must be 1 or more")
    sql = f"SELECT {_OBJECT_COLUMNS} FROM {_OBJECTS_TABLE} WHERE account_id=?{_PUBLISHED_NOW}{_PUBLIC_THEMES_ONLY if public_themes_only else ''}"
    params: list[object] = [account_id]
    if max_id is not None:
        sql += " AND public_id < ?"
        params.append(max_id)
    for value in (min_id, since_id):
        if value is not None:
            sql += " AND public_id > ?"
            params.append(value)
    sql += f" ORDER BY public_id {'ASC' if min_id is not None else 'DESC'} LIMIT ?"
    params.append(limit)
    rows = [_object(row) for row in conn.execute(sql, params).fetchall()]
    if min_id is not None:
        rows.reverse()
    return rows


def count_pending_tasks(conn: sqlite3.Connection, account_id: int) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM federation_outbox WHERE account_id=? AND status='pending'", (account_id,)).fetchone()[0])


def lease_outbox_tasks(conn: sqlite3.Connection, *, account_ids: list[int], actor_account_ids: list[int] | None = None, now: float, lease_seconds: float, limit: int, include_delete_actor: bool = False) -> list[OutboxTask]:
    """Give a lease on the oldest ready tasks and return them.

    - ``account_ids``: the active accounts with a USERNAME (each kind of task of these accounts is given).
    - ``actor_account_ids``: optional additional actor accounts limited to ``update_actor`` and ``delete`` tasks.
    - ``include_delete_actor`` adds the ``delete_actor`` tasks of all accounts: the account of such a task is purged and is in no list of actors.

    A task is ready when its status is ``pending`` and its lease is absent or ended. Thus a task that was not acknowledged is given again after its lease. The caller commits.
    """
    if limit < 1 or lease_seconds <= 0:
        raise ValueError("limit and lease_seconds must be more than 0")
    conditions: list[str] = []
    values: list[int] = []
    if account_ids:
        conditions.append(f"account_id IN ({','.join('?' for _ in account_ids)})")
        values.extend(account_ids)
    if actor_account_ids:
        conditions.append(f"(kind IN ('update_actor', 'delete', 'move') AND account_id IN ({','.join('?' for _ in actor_account_ids)}))")
        values.extend(actor_account_ids)
    if include_delete_actor:
        conditions.append("kind='delete_actor'")
    if not conditions:
        return []
    rows = conn.execute(
        f"SELECT id FROM federation_outbox WHERE status='pending' AND (lease_until IS NULL OR lease_until <= ?) AND ({' OR '.join(conditions)}) ORDER BY id LIMIT ?",
        (now, *values, limit),
    ).fetchall()
    leased: list[OutboxTask] = []
    for row in rows:
        # The condition is in the UPDATE again: a different connection can take the task between the two statements.
        changed = conn.execute("UPDATE federation_outbox SET lease_until=? WHERE id=? AND status='pending' AND (lease_until IS NULL OR lease_until <= ?)", (now + lease_seconds, int(row[0]), now)).rowcount
        if changed:
            task = get_outbox_task(conn, int(row[0]))
            assert task is not None
            leased.append(task)
    return leased


def ack_outbox_task(conn: sqlite3.Connection, task_id: int, *, result: Literal["handed_off", "rejected"], error_code: str | None, now: float) -> OutboxTask | None:
    """Record the result of the handoff of a task. Return the task, or ``None`` when there is no such task.

    A ``pending`` task gets the result. A task that has a result is not changed: a second acknowledgement returns the first result.
    """
    task = get_outbox_task(conn, task_id)
    if task is None:
        return None
    if task.status == "pending":
        conn.execute(
            "UPDATE federation_outbox SET status=?, error_code=?, lease_until=NULL, handed_off_at=? WHERE id=? AND status='pending'",
            (result, error_code, now if result == "handed_off" else None, task_id),
        )
        task = get_outbox_task(conn, task_id)
    return task

