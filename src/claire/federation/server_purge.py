"""Deletion of the data of a federated server (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Sections 8.3, 8.4, 9, and 14.2; units FS5 and FS6).

The caller owns the transactions of the two databases, and deletes the media files of ``PurgeResult.media_store_keys`` after the two commits.

- ``suspend_cleanup`` covers the domain and each subdomain (a rule applies to its subdomains). ``purge_server`` covers the exact host only: ``a.example.org`` is not a part of the purge of ``example.org``.
- A host comes from the parsed address (``store.federation.iri_host``), never from a search in the text: ``notexample.org`` is not ``example.org``.
- No function here makes an activity: the purged or suspended server gets no ``Undo`` and no ``Delete``.
- Each deletion selects its rows again from the data. Thus a run that stopped in the middle can start again, and a second run deletes nothing.
- One exception to the transaction of the caller: ``purge_server`` deletes the copies of the documents of the server (decision OP1) with the deletion functions of a document (``collaboration.contributions``). These functions commit ``claire.db`` after each copy and delete the files of the copy in the data directory (the directory of the ``claire.db`` file). The purge deletes the copies first, so that the other deletions of ``claire.db`` stay one transaction of the caller.
- ``suspend_cleanup`` and ``purge_server`` (after the copies) scan and delete the rows of ``client.db`` first, and change ``claire.db`` last. Thus no write transaction of ``claire.db`` is open during the long scans of ``client.db``, and the other writers of ``claire.db`` do not wait. ``server_counts`` and ``suspend_counts`` only read.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..store import federation as federation_store
from ..store import federation_media as media_store
from ..store import federation_opinions as opinions_store
from ..store import kb_collab
from ..store import notifications as notifications_store
from ..store import themes as themes_store
from . import known_servers

__all__ = ["DELETED_KEYS", "PurgeResult", "delete_media_files", "purge_server", "reject_media_cleanup", "server_counts", "suspend_cleanup", "suspend_counts"]

log = logging.getLogger(__name__)

DELETED_KEYS: tuple[str, ...] = ("followers", "following", "timeline_items", "opinions", "reactions", "quote_authorizations", "notifications", "media_entries", "client_tasks", "knowledge_bases", "listed_documents", "kb_followers", "kb_follows", "offers", "grants", "outbox_tasks", "journal_rows", "renditions", "document_copies", "server")

_CHUNK = 500


@dataclass
class PurgeResult:
    """The number of deleted rows of each kind (each key of ``DELETED_KEYS``), and the store keys of the media files that the caller deletes after the commits."""

    deleted: dict[str, int] = field(default_factory=lambda: dict.fromkeys(DELETED_KEYS, 0))
    media_store_keys: list[str] = field(default_factory=list)


HostMatch = Callable[[str], bool]


def _matcher(domain: str, *, subdomains: bool) -> HostMatch:
    """A test of a normalized host: the domain itself, and with ``subdomains`` each host below it (a label boundary)."""

    def match(host: str) -> bool:
        return host == domain or (subdomains and host.endswith(f".{domain}"))

    return match


def _host(value: Any) -> str | None:
    """The normalized host of an address (``https://host/...``) or of a handle (``@name@host``, ``name@host``, ``acct:name@host``), or ``None``."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.lower().startswith(("http://", "https://")):
        return federation_store.iri_host(text)
    handle = text.removeprefix("acct:").lstrip("@")
    if "@" not in handle:
        return None
    try:
        return federation_store.normalize_domain(handle.rsplit("@", 1)[1])
    except ValueError:
        return None


def _rowids(db: sqlite3.Connection, table: str, columns: tuple[str, ...], match: HostMatch, *, where: str = "1=1", args: tuple[Any, ...] = ()) -> list[int]:
    """The rows of ``table`` in which the host of one of ``columns`` matches."""
    found = []
    for row in db.execute(f"SELECT rowid, {', '.join(columns)} FROM {table} WHERE {where} ORDER BY rowid", args).fetchall():
        hosts = (_host(value) for value in tuple(row)[1:])
        if any(host is not None and match(host) for host in hosts):
            found.append(int(row[0]))
    return found


def _domain_rowids(db: sqlite3.Connection, table: str, column: str, domain: str) -> list[int]:
    """The rows of ``table`` whose column ``column`` (a normalized host) is the domain."""
    return [int(row[0]) for row in db.execute(f"SELECT rowid FROM {table} WHERE {column}=? ORDER BY rowid", (domain,)).fetchall()]


def _delete_rowids(db: sqlite3.Connection, table: str, rowids: list[int], *, apply: bool) -> int:
    if apply:
        for start in range(0, len(rowids), _CHUNK):
            part = rowids[start:start + _CHUNK]
            db.execute(f"DELETE FROM {table} WHERE rowid IN ({','.join('?' for _ in part)})", part)
    return len(rowids)


def _has_table(db: sqlite3.Connection, table: str) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


# --- The account federation (Section 8.3 column ``suspend``, Section 9) ------------------------------------


def _followers(conn: sqlite3.Connection, match: HostMatch, *, apply: bool) -> int:
    return _delete_rowids(conn, "federation_followers", _rowids(conn, "federation_followers", ("actor_iri",), match), apply=apply)


def _following(client: sqlite3.Connection, match: HostMatch, *, apply: bool) -> int:
    """The follows of the actors that match. The actor address gives the host of a resolved follow. The request keeps the handle that the account typed, and the host of that handle (the WebFinger domain) can be different from the host of the actor: thus only a follow that the sidecar did not resolve (no actor address) uses its request."""
    found = []
    for rowid, actor_iri, request in client.execute("SELECT rowid, actor_iri, request FROM federation_following ORDER BY rowid").fetchall():
        host = _host(request) if actor_iri is None else _host(actor_iri)
        if host is not None and match(host):
            found.append(int(rowid))
    return _delete_rowids(client, "federation_following", found, apply=apply)


def _timeline_items(client: sqlite3.Connection, match: HostMatch, *, apply: bool) -> tuple[int, set[str]]:
    """Delete the items whose author or announcer matches. Return the number and the hashes of the media that only these items used."""
    gone: list[int] = []
    gone_media: set[str] = set()
    kept_media: set[str] = set()
    for rowid, author, announcer, content_html, attachments_json in client.execute("SELECT rowid, author_iri, announced_by_iri, content_html, attachments_json FROM federation_timeline_items ORDER BY rowid").fetchall():
        hosts = (_host(author), _host(announcer))
        hashes = {media_store.url_hash(url) for url in media_store.item_row_urls(content_html, attachments_json)}
        if any(host is not None and match(host) for host in hosts):
            gone.append(int(rowid))
            gone_media |= hashes
        else:
            kept_media |= hashes
    return _delete_rowids(client, "federation_timeline_items", gone, apply=apply), gone_media - kept_media


def _opinions(client: sqlite3.Connection, match: HostMatch, *, objects_too: bool, apply: bool) -> int:
    """Delete the opinions whose author matches; the replies under such an opinion move to the object (``federation_opinions.forget``). With ``objects_too``, also each opinion and the fetch of an object whose address matches (an object of that server)."""
    count = 0
    if objects_too:
        for object_iri in opinions_store.object_iris(client):
            host = _host(object_iri)
            if host is None or not match(host):
                continue
            if apply:
                count += opinions_store.delete_for_object(client, object_iri)
            else:
                count += int(client.execute("SELECT COUNT(*) FROM federation_opinions WHERE object_iri=?", (object_iri,)).fetchone()[0])
    by_object: dict[str, list[str]] = {}
    for object_iri, opinion_iri, author_iri in client.execute("SELECT object_iri, opinion_iri, author_iri FROM federation_opinions ORDER BY object_iri, opinion_iri").fetchall():
        host = _host(author_iri)
        if host is not None and match(host):
            by_object.setdefault(str(object_iri), []).append(str(opinion_iri))
    for object_iri, opinion_iris in by_object.items():
        count += opinions_store.forget(client, object_iri, opinion_iris) if apply else len(opinion_iris)
    return count


def _client_reactions(client: sqlite3.Connection, match: HostMatch, *, apply: bool) -> int:
    """The likes, boosts, and quotes of the actors that match (``client.db``)."""
    return _delete_rowids(client, "federation_object_reactions", _rowids(client, "federation_object_reactions", ("actor_iri",), match), apply=apply)


def _claire_reactions(conn: sqlite3.Connection, match: HostMatch, *, marks_of_accounts: bool, apply: bool) -> int:
    """The +1 marks of the actors that match on the renditions of this server (``claire.db``). With ``marks_of_accounts``, also the +1 marks of the accounts of this server on renditions of that server."""
    count = 0
    if _has_table(conn, "rendition_plus_ones"):
        count += _delete_rowids(conn, "rendition_plus_ones", _rowids(conn, "rendition_plus_ones", ("actor_iri",), match), apply=apply)
    if marks_of_accounts and _has_table(conn, "account_plus_ones"):
        count += _delete_rowids(conn, "account_plus_ones", _rowids(conn, "account_plus_ones", ("rendition_iri", "author_iri"), match), apply=apply)
    return count


def _quote_authorizations(client: sqlite3.Connection, match: HostMatch, *, apply: bool) -> int:
    return _delete_rowids(client, "federation_quote_authorizations", _rowids(client, "federation_quote_authorizations", ("quoting_actor_iri",), match), apply=apply)


def _notifications(client: sqlite3.Connection, match: HostMatch, *, apply: bool) -> int:
    ids = notifications_store.notifications_naming_hosts(client, match)
    return notifications_store.delete_notifications(client, ids) if apply else len(ids)


def _media(client: sqlite3.Connection, match: HostMatch, extra_hashes: set[str], *, apply: bool) -> tuple[int, list[str], int]:
    """The media entries whose URL host matches, and the entries of ``extra_hashes`` (media that only deleted items used). Return the number, the store keys of the deleted entries, and the bytes of the stored files."""
    entries = {entry.url_hash: entry for entry in media_store.entries_of_hosts(client, match)}
    for hash_value in sorted(extra_hashes - set(entries)):
        entry = media_store.get_entry(client, hash_value)
        if entry is not None:
            entries[hash_value] = entry
    hashes = sorted(entries)
    size = sum(int(entries[h].byte_size or 0) for h in hashes if entries[h].state == "stored")
    if not apply:
        return len(hashes), [], size
    return len(hashes), media_store.delete_entries(client, hashes), size


def _client_account_federation(client: sqlite3.Connection, match: HostMatch, result: PurgeResult, *, purge: bool, apply: bool) -> int:
    """The deletions of the account federation in ``client.db`` that ``suspend`` and the purge have in common, and with ``purge`` also the tasks, fills, and automatic replies of the purge. Return the bytes of the stored media files. No step reads or changes ``claire.db``."""
    deleted = result.deleted
    deleted["following"] += _following(client, match, apply=apply)
    items, item_media = _timeline_items(client, match, apply=apply)
    deleted["timeline_items"] += items
    deleted["opinions"] += _opinions(client, match, objects_too=purge, apply=apply)
    if apply and _has_table(client, "stored_translations"):
        _delete_rowids(client, "stored_translations", _rowids(client, "stored_translations", ("object_iri",), match), apply=True)
    if apply and _has_table(client, "private_translations"):
        _delete_rowids(client, "private_translations", _rowids(client, "private_translations", ("object_iri",), match), apply=True)
    if apply and _has_table(client, "remote_object_translations"):
        _delete_rowids(client, "remote_object_translations", _rowids(client, "remote_object_translations", ("object_iri", "translator_iri"), match), apply=True)
    deleted["reactions"] += _client_reactions(client, match, apply=apply)
    deleted["quote_authorizations"] += _quote_authorizations(client, match, apply=apply)
    deleted["notifications"] += _notifications(client, match, apply=apply)
    if apply and _has_table(client, "federation_remote_actors"):
        _delete_rowids(client, "federation_remote_actors", _rowids(client, "federation_remote_actors", ("actor_iri",), match), apply=True)
    if apply and _has_table(client, "federation_list_members"):
        _delete_rowids(client, "federation_list_members", _rowids(client, "federation_list_members", ("actor_iri",), match), apply=True)
    if apply and _has_table(client, "federation_saved_views"):
        import json

        saved_rowids: list[int] = []
        for rowid, view_kind, raw_cfg in client.execute("SELECT rowid, view_kind, config_json FROM federation_saved_views ORDER BY rowid").fetchall():
            try:
                cfg = json.loads(str(raw_cfg or "{}"))
            except ValueError:
                continue
            if not isinstance(cfg, dict):
                continue
            actor_val = cfg.get("actor_iri") if str(view_kind) == "actor" else cfg.get("author")
            host = _host(actor_val)
            if host is not None and match(host):
                saved_rowids.append(int(rowid))
        _delete_rowids(client, "federation_saved_views", saved_rowids, apply=True)
    count, keys, size = _media(client, match, item_media, apply=apply)
    deleted["media_entries"] += count
    result.media_store_keys.extend(keys)
    if purge:
        deleted["client_tasks"] += _delete_rowids(client, "federation_client_outbox", _rowids(client, "federation_client_outbox", ("target_iri",), match), apply=apply)
        if apply:
            # Rows that the table of Section 9 names without a key of ``DELETED_KEYS``: they go, and the numbers do not show them.
            _delete_rowids(client, "federation_fills", _rowids(client, "federation_fills", ("actor_iri",), match), apply=True)
            _delete_rowids(client, "federation_auto_replies", _rowids(client, "federation_auto_replies", ("sender_iri",), match), apply=True)
            if _has_table(client, "federation_account_blocks"):
                _delete_rowids(client, "federation_account_blocks", _rowids(client, "federation_account_blocks", ("actor_iri", "request"), match), apply=True)
            # The account numbers that the Mastodon-compatible client API gave to the actors of the server (unit FNU5, ``store.mastodon_api``).
            if _has_table(client, "mastodon_api_actors"):
                _delete_rowids(client, "mastodon_api_actors", _rowids(client, "mastodon_api_actors", ("actor_iri",), match), apply=True)
    return size


def _claire_account_federation(conn: sqlite3.Connection, match: HostMatch, result: PurgeResult, *, purge: bool, apply: bool) -> None:
    """The deletions of the account federation in ``claire.db`` that ``suspend`` and the purge have in common."""
    result.deleted["followers"] += _followers(conn, match, apply=apply)
    result.deleted["reactions"] += _claire_reactions(conn, match, marks_of_accounts=purge, apply=apply)


def _blocked_counts(conn: sqlite3.Connection, match: HostMatch, deleted: dict[str, int]) -> None:
    """The numbers of the three deletions of the knowledge federation of ``suspend_cleanup`` (the ``purge_blocked`` functions), with no change: the rows of the hosts that match, and the rows of each host that a rule with ``suspend`` blocks now."""

    def blocked(host: str | None) -> bool:
        return host is not None and (match(host) or federation_store.blocking_domain(conn, host) is not None)

    deleted["listed_documents"] += sum(1 for (kb_iri,) in conn.execute("SELECT kb_iri FROM kf_remote_documents").fetchall() if blocked(federation_store.iri_host(str(kb_iri))))
    deleted["knowledge_bases"] += sum(1 for (domain,) in conn.execute("SELECT domain FROM kf_remote_knowledge_bases").fetchall() if blocked(str(domain)))
    deleted["kb_followers"] += sum(1 for (domain,) in conn.execute("SELECT domain FROM kf_kb_followers").fetchall() if blocked(str(domain)))


def suspend_cleanup(conn: sqlite3.Connection, client: sqlite3.Connection, domain: str, *, now: float) -> PurgeResult:
    """Delete the data that a rule with ``suspend`` removes (design Section 8.3), for the domain and its subdomains.

    - ``claire.db``: the followers of the accounts of this server on these hosts, and the +1 marks of their actors.
    - ``client.db``: the follows of these hosts, the timeline items of their authors and announcers, their opinions, likes, boosts, quotes, and quote authorizations, the notifications that name them, and the media entries of these hosts and of the deleted items.
    - The knowledge federation has no exchange with a suspended domain (KNOWLEDGE_FEDERATION_DESIGN.md Section 6.3, as a domain block before the rules): the records of its shared knowledge bases with their theme memberships and read state, the lists of their documents, and its followers of the knowledge base actors of this server go. These three deletions use the rules that apply at the call, so the caller sets the rule first.
    - The copies of documents in knowledge bases, the offers, and the grants stay (decision A6). No activity is made: the rule is active, so no delivery to these hosts is permitted.
    - The scans and deletions of ``client.db`` are first, and the deletions of ``claire.db`` are last: thus the write transaction of ``claire.db`` does not stay open during the scans, and the other writers of ``claire.db`` (inbox, sidecar reports, outbox leases) do not wait.
    """
    from .knowledge import actors as kf_actors
    from .knowledge import remote_documents, remote_kbs

    del now  # The deletions need no time; the parameter is in the pinned signature of Section 14.2.
    normalized = federation_store.normalize_domain(domain)
    match = _matcher(normalized, subdomains=True)
    result = PurgeResult()
    _client_account_federation(client, match, result, purge=False, apply=True)
    _claire_account_federation(conn, match, result, purge=False, apply=True)
    # The lists go before the records: a list row has no record after the next line.
    result.deleted["listed_documents"] += remote_documents.purge_blocked(conn)
    result.deleted["knowledge_bases"] += remote_kbs.purge_blocked(conn)
    result.deleted["kb_followers"] += kf_actors.purge_blocked_followers(conn)
    return result


def suspend_counts(conn: sqlite3.Connection, client: sqlite3.Connection, domain: str) -> dict[str, int]:
    """Give the numbers of the rows that ``suspend_cleanup`` deletes for the domain and its subdomains, with no change of data: the keys of ``DELETED_KEYS`` (the keys of the result of ``suspend_cleanup``), and ``media_bytes`` (the bytes of the stored media files). The numbers of the knowledge federation also count the rows of each host that a rule with ``suspend`` blocks now, because ``suspend_cleanup`` deletes them too."""
    normalized = federation_store.normalize_domain(domain)
    match = _matcher(normalized, subdomains=True)
    result = PurgeResult()
    media_bytes = _client_account_federation(client, match, result, purge=False, apply=False)
    _claire_account_federation(conn, match, result, purge=False, apply=False)
    _blocked_counts(conn, match, result.deleted)
    return {**result.deleted, "media_bytes": media_bytes}


def reject_media_cleanup(client: sqlite3.Connection, domain: str) -> PurgeResult:
    """Delete the media cache entries of the hosts in the domain (design Section 8.4): the domain and each subdomain. ``media_store_keys`` has the keys of their files."""
    normalized = federation_store.normalize_domain(domain)
    result = PurgeResult()
    count, keys, _size = _media(client, _matcher(normalized, subdomains=True), set(), apply=True)
    result.deleted["media_entries"] = count
    result.media_store_keys.extend(keys)
    return result


# --- The purge (Section 9) -----------------------------------------------------------------------------------


def _data_dir(conn: sqlite3.Connection) -> Path:
    """The data directory of the server: the directory of the ``claire.db`` file (``Settings.data_dir``)."""
    main_file = next((row[2] for row in conn.execute("PRAGMA database_list").fetchall() if row[1] == "main" and row[2]), None)
    if not main_file:
        raise RuntimeError("the purge of a server needs a claire.db file: the copies of documents have files in its directory")
    return Path(main_file).parent


def _copy_contributions(conn: sqlite3.Connection, domain: str) -> list[dict[str, Any]]:
    """The contributions of this server that are copies of a document of the domain (the source document is on the domain)."""
    if not _has_table(conn, "kb_contributions"):
        return []
    rows = conn.execute("SELECT public_id, kb_id, document_id, remote_source_iri FROM kb_contributions WHERE remote_source_iri IS NOT NULL ORDER BY public_id").fetchall()
    return [{"public_id": int(r[0]), "kb_id": int(r[1]), "document_id": r[2]} for r in rows if _host(r[3]) == domain]


def _document_copies(conn: sqlite3.Connection, domain: str, *, apply: bool) -> int:
    """Delete the copies of the documents of the domain in the knowledge bases of this server (decision OP1): each copy document of the contribution and of its revisions with its graph sources, embeddings, rows, and files (``contributions._purge_copy``, which commits), and then the contribution row with its revisions. The row goes last: a purge that stopped before the row went finds the row again and completes. The function commits ``claire.db`` after each contribution and leaves no transaction open."""
    from ..collaboration import contributions

    copies = _copy_contributions(conn, domain)
    if not apply:
        return len(copies)
    data_dir = _data_dir(conn)
    for row in copies:
        # The revisions that wait for their merge job close, so that their jobs do nothing. The copies of all revisions go: a revision that an earlier run closed is not a waiting revision now.
        contributions._waiting_revision_copies(conn, row["public_id"])
        documents = [str(revision["document_id"]) for revision in kb_collab.list_revisions(conn, row["public_id"]) if revision["document_id"]]
        if row["document_id"]:
            documents.append(str(row["document_id"]))
        conn.commit()
        for document_id in dict.fromkeys(documents):
            if conn.execute("SELECT 1 FROM documents WHERE id=? AND kb_id=?", (document_id, row["kb_id"])).fetchone() is not None:
                contributions._purge_copy(conn, data_dir, kb_id=row["kb_id"], document_id=document_id, tombstone=False, reason="federated_server_purge")
        conn.execute("DELETE FROM kf_document_announcements WHERE contribution_public_id=?", (row["public_id"],))
        kb_collab.delete_contribution(conn, row["public_id"])
        conn.commit()
    return len(copies)


def _clear_credits(conn: sqlite3.Connection, domain: str) -> None:
    """The credit of an actor of the domain on another copy goes, as after a ``Delete`` of that actor."""
    credits = [int(r[0]) for r in conn.execute("SELECT public_id, remote_credit_iri FROM kb_contributions WHERE remote_credit_iri IS NOT NULL").fetchall() if _host(r[1]) == domain] if _has_table(conn, "kb_contributions") else []
    for start in range(0, len(credits), _CHUNK):
        part = credits[start:start + _CHUNK]
        conn.execute(f"UPDATE kb_contributions SET remote_credit_iri=NULL WHERE public_id IN ({','.join('?' for _ in part)})", part)


def _knowledge_bases(conn: sqlite3.Connection, domain: str, *, apply: bool) -> int:
    """The records of the shared knowledge bases of the domain with their memberships in local themes, and the read state of the domain."""
    ids = _domain_rowids(conn, "kf_remote_knowledge_bases", "domain", domain)
    if apply:
        themes_store.delete_remote_kb_rows(conn, ids)
        _delete_rowids(conn, "kf_remote_kb_reads", _domain_rowids(conn, "kf_remote_kb_reads", "domain", domain), apply=True)
    return _delete_rowids(conn, "kf_remote_knowledge_bases", ids, apply=apply)


def _listed_documents(conn: sqlite3.Connection, domain: str, match: HostMatch, *, apply: bool) -> int:
    """The document lists of the knowledge bases of the domain, and each read of the domain (also a read that waits)."""
    if apply:
        _delete_rowids(conn, "kf_remote_reads", _domain_rowids(conn, "kf_remote_reads", "domain", domain), apply=True)
    return _delete_rowids(conn, "kf_remote_documents", _rowids(conn, "kf_remote_documents", ("kb_iri",), match), apply=apply)


def _outbox_tasks(conn: sqlite3.Connection, domain: str, *, apply: bool) -> int:
    """Each task of the outbox of the knowledge federation for the domain, also a finished one, and the activities that no task uses after that."""
    rows = conn.execute("SELECT rowid, activity_iri FROM kf_outbox WHERE recipient_domain=? ORDER BY rowid", (domain,)).fetchall()
    count = _delete_rowids(conn, "kf_outbox", [int(r[0]) for r in rows], apply=apply)
    if apply:
        for activity_iri in sorted({str(r[1]) for r in rows}):
            conn.execute("DELETE FROM kf_outbox_activities WHERE activity_iri=? AND NOT EXISTS (SELECT 1 FROM kf_outbox WHERE activity_iri=?)", (activity_iri, activity_iri))
    return count


def _purge(conn: sqlite3.Connection, client: sqlite3.Connection, domain: str, *, apply: bool) -> tuple[PurgeResult, int]:
    match = _matcher(domain, subdomains=False)
    result = PurgeResult()
    deleted = result.deleted
    # The copies first: their deletion functions commit ``claire.db`` (see the module text).
    deleted["document_copies"] = _document_copies(conn, domain, apply=apply)
    # Then the scans and deletions of ``client.db``, while no write transaction of ``claire.db`` is open.
    media_bytes = _client_account_federation(client, match, result, purge=True, apply=apply)
    # The deletions of ``claire.db`` are last: its write transaction is short.
    _claire_account_federation(conn, match, result, purge=True, apply=apply)
    if apply:
        _clear_credits(conn, domain)
    deleted["knowledge_bases"] = _knowledge_bases(conn, domain, apply=apply)
    deleted["listed_documents"] = _listed_documents(conn, domain, match, apply=apply)
    deleted["kb_followers"] = _delete_rowids(conn, "kf_kb_followers", _domain_rowids(conn, "kf_kb_followers", "domain", domain), apply=apply)
    deleted["kb_follows"] = _delete_rowids(conn, "kf_follows", _domain_rowids(conn, "kf_follows", "domain", domain), apply=apply)
    deleted["offers"] = sum(_delete_rowids(conn, table, _domain_rowids(conn, table, "domain", domain), apply=apply) for table in ("kf_inbound_offers", "kf_outbound_offers"))
    deleted["grants"] = sum(_delete_rowids(conn, table, _domain_rowids(conn, table, "domain", domain), apply=apply) for table in ("kf_grants", "kf_received_grants"))
    deleted["outbox_tasks"] = _outbox_tasks(conn, domain, apply=apply)
    deleted["journal_rows"] = _delete_rowids(conn, "kf_inbox_journal", _domain_rowids(conn, "kf_inbox_journal", "actor_domain", domain), apply=apply)
    deleted["renditions"] = sum(_delete_rowids(conn, table, _domain_rowids(conn, table, "domain", domain), apply=apply) for table in ("remote_renditions", "remote_rendition_indexes"))
    if apply:
        # Rows that the table of Section 9 names without a key of ``DELETED_KEYS``, and tables that keep data of the server: they go, and the numbers do not show them.
        _delete_rowids(conn, "federation_body_readers", _rowids(conn, "federation_body_readers", ("server_actor_iri",), match), apply=True)
        if _has_table(conn, "federation_reports"):
            _delete_rowids(conn, "federation_reports", _domain_rowids(conn, "federation_reports", "reporter_host", domain), apply=True)
        deleted["server"] = 1 if known_servers.remove_server(conn, domain) else 0
    else:
        deleted["server"] = 1 if known_servers.get_server(conn, domain) is not None else 0
    return result, media_bytes


def purge_server(conn: sqlite3.Connection, client: sqlite3.Connection, domain: str, *, now: float) -> PurgeResult:
    """Delete all data of the server (design Section 9), for the domain only, and record the purge for the sidecar.

    The moderation rule of the domain stays. No activity is made for the purged server. The server becomes known again at its next contact, with a new row. See the module text for the copies of documents, whose deletion commits ``claire.db``.
    """
    normalized = federation_store.normalize_domain(domain)
    result, _media_bytes = _purge(conn, client, normalized, apply=True)
    federation_store.record_server_purge(conn, normalized, now=now)
    return result


def server_counts(conn: sqlite3.Connection, client: sqlite3.Connection, domain: str) -> dict[str, int]:
    """Give the numbers of the data of the domain that a purge deletes: the keys of ``DELETED_KEYS`` without ``server``, and ``media_bytes`` (the bytes of the stored media files). No row changes."""
    normalized = federation_store.normalize_domain(domain)
    result, media_bytes = _purge(conn, client, normalized, apply=False)
    counts = {key: value for key, value in result.deleted.items() if key != "server"}
    counts["media_bytes"] = media_bytes
    return counts


def delete_media_files(settings: Any, store_keys: list[str]) -> int:
    """Delete the files of the media store with these keys, after the commits of the caller. Give the number of deleted files. A file that is not there is not an error.

    The function runs the deletions of the media store in its own event loop: call it from a thread without a running event loop (the admin routes call it in ``asyncio.to_thread``). A file that the store cannot delete stays; the log has its key.
    """
    from .media_proxy import cleanup_proxy

    keys = list(dict.fromkeys(store_keys))
    if not keys:
        return 0
    store = cleanup_proxy(settings).store
    return asyncio.run(_delete_files(store, keys))


async def _delete_files(store: Any, keys: Iterable[str]) -> int:
    from ..store.media import MediaStoreError

    deleted = 0
    for key in keys:
        try:
            # The stores give no answer that tells if a file was there: the head request tells it.
            if await store.head(key) is None:
                continue
            await store.delete(key)
            deleted += 1
        except (MediaStoreError, ValueError) as exc:
            log.warning("The file of a deleted media entry stays in the store: %s (%s)", key, exc)
    return deleted
