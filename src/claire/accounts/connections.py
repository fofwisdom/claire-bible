"""Shared batched enrichment for User Home follower and following lists."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlsplit

from ..federation import notes as note_text
from ..federation import portable
from ..federation.known_servers import CLAIRE_SOFTWARE_NAME
from ..store import accounts as accounts_store
from ..store import federation as federation_store
from ..store import federation_client as client_store

__all__ = ["follower_items", "following_items"]


def _safe_handle(raw: str | None) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    return note_text.normalize_handle(raw.strip().removeprefix("acct:"))


def _safe_actor_url(actor_iri: str | None, local: accounts_store.Account | None, *, origin: str) -> str | None:
    if local is not None:
        return f"{origin.rstrip('/')}/@{local.username}/"
    if not actor_iri:
        return None
    try:
        parsed = urlsplit(actor_iri)
    except ValueError:
        return None
    if parsed.scheme in ("http", "https") and federation_store.iri_host(actor_iri) is not None:
        return actor_iri
    return None


def _resolve_local_accounts(conn: sqlite3.Connection, origin: str, iris: Sequence[str]) -> tuple[dict[str, accounts_store.Account], dict[str, set[str]]]:
    """Resolve local active actor accounts and all IRI aliases for ``iris`` in batched queries."""
    iri_to_pid: dict[str, int] = {}
    for iri in iris:
        if iri and iri not in iri_to_pid:
            pid = portable.local_actor_public_id(conn, origin, iri)
            if pid is not None:
                iri_to_pid[iri] = pid
    if not iri_to_pid:
        return {}, {}
    unique_pids = sorted(set(iri_to_pid.values()))
    by_pid: dict[int, accounts_store.Account] = {}
    store = accounts_store.AccountStore(conn)
    for start in range(0, len(unique_pids), 500):
        part = unique_pids[start : start + 500]
        marks = ",".join("?" for _ in part)
        rows = conn.execute(
            f"SELECT {accounts_store._ACCOUNT_COLUMNS} FROM accounts WHERE status='active' AND username IS NOT NULL AND public_id IN ({marks})",
            part,
        ).fetchall()
        for row in rows:
            acc = accounts_store._row_to_account(row)
            by_pid[acc.public_id] = acc
    _ = store  # Keep AccountStore imported for consistent schema expectations.
    local_map: dict[str, accounts_store.Account] = {}
    aliases_map: dict[str, set[str]] = {}
    for iri, pid in iri_to_pid.items():
        acc = by_pid.get(pid)
        if acc is not None:
            local_map[iri] = acc
            aliases_map[iri] = portable.actor_iri_aliases(
                origin,
                acc.public_id,
                portable_did=acc.portable_did,
                portable_actor_path=acc.portable_actor_path,
                gateways=acc.portable_gateways,
            )
    return local_map, aliases_map


def _software_by_host(conn: sqlite3.Connection, hosts: set[str], *, origin: str) -> dict[str, str | None]:
    """Return ``{host: software_name}`` from ``federation_known_servers`` plus ``own_host``."""
    own_host = federation_store.iri_host(origin)
    result: dict[str, str | None] = {}
    remote_hosts = sorted(h for h in hosts if h and h != own_host)
    if own_host and own_host in hosts:
        result[own_host] = CLAIRE_SOFTWARE_NAME
    for start in range(0, len(remote_hosts), 500):
        part = remote_hosts[start : start + 500]
        marks = ",".join("?" for _ in part)
        for domain, software_name in conn.execute(
            f"SELECT domain, software_name FROM federation_known_servers WHERE domain IN ({marks})",
            part,
        ).fetchall():
            result[str(domain)] = None if software_name is None else str(software_name)
    return result


def _follower_iri_set(conn: sqlite3.Connection, account_id: int, candidate_iris: set[str]) -> set[str]:
    if not candidate_iris:
        return set()
    wanted = sorted(candidate_iris)
    present: set[str] = set()
    for start in range(0, len(wanted), 500):
        part = wanted[start : start + 500]
        marks = ",".join("?" for _ in part)
        for row in conn.execute(
            f"SELECT actor_iri FROM federation_followers WHERE account_id=? AND actor_iri IN ({marks})",
            (account_id, *part),
        ).fetchall():
            present.add(str(row[0]))
    return present


def follower_items(
    conn: sqlite3.Connection,
    client_conn: sqlite3.Connection | None,
    *,
    account_id: int,
    rows: Sequence[federation_store.Follower],
    origin: str,
    handle_host: str,
    visitor: bool = False,
) -> list[dict[str, Any]]:
    """Build enriched follower item dictionaries using batched DB queries."""
    if not rows:
        return []
    norm_origin = origin.rstrip("/")
    iris = [row.actor_iri for row in rows]
    local_map, aliases_map = _resolve_local_accounts(conn, norm_origin, iris)
    remote_iris = [iri for iri in iris if iri not in local_map]
    profiles = client_store.stored_actor_profiles(client_conn, account_id, remote_iris, include_follows=not visitor)

    query_iris = list(remote_iris)
    for alias_set in aliases_map.values():
        query_iris.extend(alias_set)
    following_by_iri = client_store.following_by_actor_iris(client_conn, account_id, query_iris)

    hosts = {h for iri in iris if (h := federation_store.iri_host(iri)) is not None}
    software_map = _software_by_host(conn, hosts, origin=norm_origin)

    items: list[dict[str, Any]] = []
    for row in rows:
        iri = row.actor_iri
        local = local_map.get(iri)
        follow = following_by_iri.get(iri)
        if follow is None and iri in aliases_map:
            candidates = [following_by_iri[alias] for alias in aliases_map[iri] if alias in following_by_iri]
            if candidates:
                follow = max(candidates, key=lambda f: f.id)
        if visitor and follow is not None and follow.state != "accepted":
            follow = None
        profile = profiles.get(iri)
        host = federation_store.iri_host(iri)
        software = software_map.get(host) if host is not None else None
        if local is not None:
            name = local.display_name or str(local.username)
            handle = f"@{local.username}@{handle_host}"
            actor_type: str | None = "Person"
        else:
            raw_name = (profile.get("name") if profile else None) or (follow.display_name if follow else None)
            name = str(raw_name) if raw_name else None
            raw_handle = (profile.get("handle") if profile else None) or (None if visitor or follow is None else _safe_handle(follow.request))
            handle = _safe_handle(raw_handle) if raw_handle else None
            actor_type = follow.actor_type if follow is not None else None

        if visitor:
            items.append({
                "id": str(row.public_id),
                "actor_iri": iri,
                "name": name,
                "handle": handle,
                "type": actor_type,
                "host": host,
                "software": software,
                "url": _safe_actor_url(iri, local, origin=norm_origin),
            })
        else:
            following_state = follow.state if follow is not None else None
            items.append({
                "id": str(row.public_id),
                "actor_iri": iri,
                "created_at": row.created_at,
                "name": name,
                "handle": handle,
                "type": actor_type,
                "host": host,
                "software": software,
                "mutual": following_state == "accepted",
                "following_state": following_state,
            })
    return items


def following_items(
    conn: sqlite3.Connection,
    client_conn: sqlite3.Connection | None,
    *,
    account_id: int,
    rows: Sequence[client_store.Following],
    origin: str,
    handle_host: str,
    visitor: bool = False,
) -> list[dict[str, Any]]:
    """Build enriched following item dictionaries using batched DB queries."""
    if not rows:
        return []
    norm_origin = origin.rstrip("/")
    iris = [f.actor_iri for f in rows if f.actor_iri]
    local_map, aliases_map = _resolve_local_accounts(conn, norm_origin, iris)
    remote_iris = [iri for iri in iris if iri not in local_map]
    profiles = client_store.stored_actor_profiles(client_conn, account_id, remote_iris, include_follows=False)

    follower_iris: set[str] = set()
    if not visitor and iris:
        candidate_iris = set(iris)
        for alias_set in aliases_map.values():
            candidate_iris.update(alias_set)
        follower_iris = _follower_iri_set(conn, account_id, candidate_iris)

    row_hosts: list[str | None] = []
    hosts: set[str] = set()
    for f in rows:
        host = federation_store.iri_host(f.actor_iri) if f.actor_iri else federation_store.address_host(f.request)
        row_hosts.append(host)
        if host is not None:
            hosts.add(host)
    software_map = _software_by_host(conn, hosts, origin=norm_origin)

    items: list[dict[str, Any]] = []
    for f, host in zip(rows, row_hosts, strict=True):
        iri = f.actor_iri
        local = local_map.get(iri) if iri else None
        profile = profiles.get(iri) if iri else None
        software = software_map.get(host) if host is not None else None
        if local is not None:
            name: str | None = local.display_name or str(local.username)
            handle: str | None = f"@{local.username}@{handle_host}"
            actor_type: str | None = "Person"
        else:
            raw_name = f.display_name or (profile.get("name") if profile else None)
            name = str(raw_name) if raw_name else None
            raw_handle = (profile.get("handle") if profile else None) or _safe_handle(f.request)
            handle = _safe_handle(raw_handle) if raw_handle else None
            actor_type = f.actor_type

        if visitor:
            items.append({
                "id": str(f.id),
                "actor_iri": iri,
                "name": name,
                "handle": handle,
                "type": actor_type,
                "host": host,
                "software": software,
                "url": _safe_actor_url(iri, local, origin=norm_origin),
            })
        else:
            is_mutual = False
            if iri:
                if iri in follower_iris:
                    is_mutual = True
                elif iri in aliases_map:
                    is_mutual = bool(aliases_map[iri] & follower_iris)
            items.append({
                "id": str(f.id),
                "request": f.request,
                "actor_iri": iri,
                "actor_type": f.actor_type,
                "display_name": f.display_name,
                "state": f.state,
                "created_at": f.created_at,
                "updated_at": f.updated_at,
                "name": name,
                "handle": handle,
                "host": host,
                "software": software,
                "mutual": is_mutual,
            })
    return items
