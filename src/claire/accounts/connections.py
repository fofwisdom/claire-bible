"""Shared batched enrichment for User Home follower and following lists."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..api import usercontent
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


def _safe_http_url(candidate: str | None) -> str | None:
    if not isinstance(candidate, str) or not candidate.strip():
        return None
    text = candidate.strip()
    try:
        parsed = urlsplit(text)
    except ValueError:
        return None
    if parsed.scheme in ("http", "https") and federation_store.iri_host(text) is not None:
        return text
    return None


def _safe_actor_url(profile_url: str | None, actor_iri: str | None, local: accounts_store.Account | None, *, origin: str) -> str | None:
    if local is not None:
        return f"{origin.rstrip('/')}/@{local.username}/"
    return _safe_http_url(profile_url) or _safe_http_url(actor_iri)


def _db_file_from_conn(conn: sqlite3.Connection, explicit: Path | None) -> Path | None:
    if explicit is not None:
        return explicit
    main_file = next((row[2] for row in conn.execute("PRAGMA database_list").fetchall() if row[1] == "main" and row[2]), None)
    return None if not main_file else Path(str(main_file))


def _local_avatar_urls(conn: sqlite3.Connection, local_accounts: Sequence[accounts_store.Account], *, origin: str) -> dict[int, str]:
    ids = sorted({acc.id for acc in local_accounts})
    if not ids:
        return {}
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='federation_profile_media'").fetchone() is None:
        return {}
    base = origin.rstrip("/")
    out: dict[int, str] = {}
    for start in range(0, len(ids), 500):
        part = ids[start : start + 500]
        marks = ",".join("?" for _ in part)
        for account_id, media_id in conn.execute(
            f"SELECT account_id, media_id FROM federation_profile_media WHERE slot='avatar' AND account_id IN ({marks})",
            part,
        ).fetchall():
            out[int(account_id)] = f"{base}/media/federation/{media_id}"
    return out


def _proxy_avatar_map(
    db_file: Path | None,
    *,
    token_account_id: int,
    profiles: dict[str, dict[str, Any]],
    origin: str,
    media_base: str,
    secret_service: Any,
) -> dict[str, str | None]:
    local_prefix = f"{origin.rstrip('/')}/media/federation/"
    raw_urls: list[str] = []
    for prof in profiles.values():
        icon = prof.get("icon")
        if isinstance(icon, str) and icon.strip():
            text = icon.strip()
            if not text.startswith(local_prefix) and _safe_http_url(text) is not None:
                raw_urls.append(text)
    if not raw_urls:
        return {}
    unique_urls = list(dict.fromkeys(raw_urls))
    attachments = [{"url": u, "media_type": "image/*"} for u in unique_urls]
    proxy_fn = usercontent.remote_media_urls(
        db_file,
        account_id=token_account_id,
        content_html="",
        attachments=attachments,
        media_base=media_base,
        secret_service=secret_service,
    )
    return {u: proxy_fn(u) for u in unique_urls}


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
    media_base: str = "",
    secret_service: Any = None,
    db_file: Path | None = None,
) -> list[dict[str, Any]]:
    """Build enriched follower item dictionaries using batched DB queries."""
    if not rows:
        return []
    norm_origin = origin.rstrip("/")
    local_prefix = f"{norm_origin}/media/federation/"
    iris = [row.actor_iri for row in rows]
    local_map, aliases_map = _resolve_local_accounts(conn, norm_origin, iris)
    local_avatars = _local_avatar_urls(conn, list(local_map.values()), origin=norm_origin)
    remote_iris = [iri for iri in iris if iri not in local_map]
    profiles = client_store.stored_actor_profiles(client_conn, account_id, remote_iris, include_follows=not visitor)
    avatar_proxy = _proxy_avatar_map(
        _db_file_from_conn(conn, db_file),
        token_account_id=0 if visitor else account_id,
        profiles=profiles,
        origin=norm_origin,
        media_base=media_base,
        secret_service=secret_service,
    )

    query_iris = list(remote_iris)
    for prof in profiles.values():
        prof_handle = _safe_handle(prof.get("handle"))
        if prof_handle:
            query_iris.append(prof_handle)
    for alias_set in aliases_map.values():
        query_iris.extend(alias_set)
    following_by_iri = client_store.following_by_actor_iris(client_conn, account_id, query_iris)

    hosts = {h for iri in iris if (h := federation_store.iri_host(iri)) is not None}
    software_map = _software_by_host(conn, hosts, origin=norm_origin)

    items: list[dict[str, Any]] = []
    for row in rows:
        iri = row.actor_iri
        local = local_map.get(iri)
        profile = profiles.get(iri)
        follow = following_by_iri.get(iri)
        if follow is None and profile is not None:
            prof_handle = _safe_handle(profile.get("handle"))
            if prof_handle and prof_handle in following_by_iri:
                follow = following_by_iri[prof_handle]
        if follow is None and iri in aliases_map:
            candidates = [following_by_iri[alias] for alias in aliases_map[iri] if alias in following_by_iri]
            if candidates:
                follow = max(candidates, key=lambda f: f.id)
        if visitor and follow is not None and follow.state != "accepted":
            follow = None
        host = federation_store.iri_host(iri)
        software = software_map.get(host) if host is not None else None
        if local is not None:
            name: str | None = local.display_name or str(local.username)
            handle: str | None = f"@{local.username}@{handle_host}"
            actor_type: str | None = "Person"
            avatar_url: str | None = local_avatars.get(local.id)
            safe_url = _safe_actor_url(None, iri, local, origin=norm_origin)
            locked = False
        else:
            raw_name = (profile.get("name") if profile else None) or (follow.display_name if follow else None)
            name = str(raw_name) if raw_name else None
            raw_handle = (profile.get("handle") if profile else None) or (None if visitor or follow is None else _safe_handle(follow.request))
            handle = _safe_handle(raw_handle) if raw_handle else None
            actor_type = (profile.get("type") if profile else None) or (follow.actor_type if follow is not None else None)
            raw_icon = str(profile.get("icon") or "").strip() if profile else ""
            avatar_url = raw_icon if raw_icon.startswith(local_prefix) else avatar_proxy.get(raw_icon)
            safe_url = _safe_actor_url(profile.get("url") if profile else None, iri, None, origin=norm_origin)
            locked = bool(profile.get("locked")) if profile else False

        if visitor:
            items.append({
                "id": str(row.public_id),
                "actor_iri": iri,
                "name": name,
                "handle": handle,
                "type": actor_type,
                "host": host,
                "software": software,
                "url": safe_url,
                "avatar_url": avatar_url,
                "locked": locked,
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
                "url": safe_url,
                "avatar_url": avatar_url,
                "locked": locked,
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
    media_base: str = "",
    secret_service: Any = None,
    db_file: Path | None = None,
) -> list[dict[str, Any]]:
    """Build enriched following item dictionaries using batched DB queries."""
    if not rows:
        return []
    norm_origin = origin.rstrip("/")
    local_prefix = f"{norm_origin}/media/federation/"
    iris = [f.actor_iri for f in rows if f.actor_iri]
    local_map, aliases_map = _resolve_local_accounts(conn, norm_origin, iris)
    local_avatars = _local_avatar_urls(conn, list(local_map.values()), origin=norm_origin)
    remote_iris = [iri for iri in iris if iri not in local_map]
    profiles = client_store.stored_actor_profiles(client_conn, account_id, remote_iris, include_follows=False)
    avatar_proxy = _proxy_avatar_map(
        _db_file_from_conn(conn, db_file),
        token_account_id=0 if visitor else account_id,
        profiles=profiles,
        origin=norm_origin,
        media_base=media_base,
        secret_service=secret_service,
    )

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
            avatar_url: str | None = local_avatars.get(local.id)
            safe_url = _safe_actor_url(None, iri, local, origin=norm_origin)
            locked = False
        else:
            raw_name = f.display_name or (profile.get("name") if profile else None)
            name = str(raw_name) if raw_name else None
            raw_handle = (profile.get("handle") if profile else None) or _safe_handle(f.request)
            handle = _safe_handle(raw_handle) if raw_handle else None
            actor_type = f.actor_type or (profile.get("type") if profile else None)
            raw_icon = str(profile.get("icon") or "").strip() if profile else ""
            avatar_url = raw_icon if raw_icon.startswith(local_prefix) else avatar_proxy.get(raw_icon)
            safe_url = _safe_actor_url(profile.get("url") if profile else None, iri, None, origin=norm_origin)
            locked = bool(profile.get("locked")) if profile else False

        if visitor:
            items.append({
                "id": str(f.id),
                "actor_iri": iri,
                "name": name,
                "handle": handle,
                "type": actor_type,
                "host": host,
                "software": software,
                "url": safe_url,
                "avatar_url": avatar_url,
                "locked": locked,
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
                "actor_type": actor_type,
                "display_name": f.display_name,
                "state": f.state,
                "created_at": f.created_at,
                "updated_at": f.updated_at,
                "name": name,
                "handle": handle,
                "host": host,
                "software": software,
                "url": safe_url,
                "avatar_url": avatar_url,
                "locked": locked,
                "mutual": is_mutual,
            })
    return items
