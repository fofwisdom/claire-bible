"""Knowledge base actors of this server (KNOWLEDGE_FEDERATION_DESIGN.md Sections 9.2, 9.3, and 10.1; unit KF3).

Each shared knowledge base of this server is a ``Group`` actor (KD5). Its IRIs are those of ``collections.knowledge_base_iris``: ``{origin}/ap/kb/{number}`` with ``/inbox``, ``/outbox``, ``/followers``, and ``/documents``. A document of the knowledge base has the IRI ``{origin}/ap/kb/{number}/documents/{contribution}``; ``{contribution}`` is the public ID of its contribution, which does not change when a revision replaces the copy.

This module owns the tables ``kf_kb_followers`` (the server actors of other servers that follow an actor), ``kf_kb_actor_state`` (the record that the followers have), and ``kf_document_announcements`` (the revisions and removals that the followers have). No function here commits.

Rules:

- A follower is the server actor of a Claire server (design Section 9.2 rule 5). The table keeps the actor IRI; the sidecar reads the inbox from the actor document at the delivery.
- The actor document is the ``claire:KnowledgeBase`` of the ``/kb`` collection with the public key of the actor. It is public while the switch ``federation`` is on: another server needs it to verify a signature.
- The collections ``followers``, ``outbox``, and ``documents`` answer only a signed request of a server actor (``access.collection_access``). ``followers`` and ``outbox`` give the number of items only.
- Only a visible document leaves the server (KS5): a ``visible`` contribution whose document is not hidden and has an extraction.
- A holder never gives a remote object as its own (design Section 10.1 rule 2): a copy of a document of another server has ``origin`` (the document that was copied), the root of that document, and its credit.
- The credit of a local document (``attributedTo``) is the actor of the contributor when that account is an active federation actor (FEDERATION.md Section 3; FEDERATION_GO_LIVE_DESIGN.md decision GD8). For an inactive or deleted account, the field is absent.
- The root of a document whose root is on this server is the document itself (its own ``id``): the root document is in a personal knowledge base, which never leaves the server (KD3, KS5).
- The wire has no key for the worldview of a unit (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 13, AD12). The ``observations`` of a wire entity are the two observation lists of the stored entity together. A document of a personal knowledge base for a remote ``real`` knowledge base is the projection of design Section 9 (``personal_article``). An entity whose effective worldview is not ``real`` has no ``sameAs`` on the wire (rule I2, ``_entity_authority_maps``).
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from typing import Any

import nh3

from ...collaboration import contributions, worldview
from ...core import ids
from ...store.temporal import try_normalize_utc_instant
from ...ontology.base import normalize_name
from ...ontology.registry import classify_entity_type
from ...store import accounts as accounts_store
from ...store import federation as federation_store
from ...store import kb_collab
from .. import portable
from . import collections, remote_kbs, vocabulary

__all__ = [
    "DOCUMENTS_PAGE_SIZE",
    "SECURITY_CONTEXT",
    "TABLES",
    "account_actor_iri",
    "actor_document",
    "add_follower",
    "document_iri",
    "drop_actor",
    "knowledge_base_object",
    "local_account_of_actor",
    "personal_article",
    "personal_document_iri",
    "document_object",
    "documents_page",
    "documents_root",
    "ensure_schema",
    "followers",
    "followers_collection",
    "followed_numbers",
    "follower_count",
    "follower_count_of_quota",
    "purge_blocked_followers",
    "remove_followers_of_actor",
    "remove_followers_of_domain",
    "get_follower",
    "local_number",
    "outbox_collection",
    "record_digest",
    "record_updated_at",
    "record_updated_times",
    "remove_follower",
    "shared_kb",
]

SECURITY_CONTEXT = "https://w3id.org/security/v1"
DOCUMENTS_PAGE_SIZE = 20

SCHEMA = """
CREATE TABLE IF NOT EXISTS kf_kb_followers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kb_number INTEGER NOT NULL,
    actor_iri TEXT NOT NULL,
    domain TEXT NOT NULL,
    follow_iri TEXT NOT NULL,
    created_at REAL NOT NULL,
    UNIQUE (kb_number, actor_iri)
);
CREATE TABLE IF NOT EXISTS kf_kb_actor_state (
    kb_number INTEGER PRIMARY KEY,
    record_digest TEXT NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS kf_document_announcements (
    contribution_public_id INTEGER PRIMARY KEY,
    revised_at REAL,
    removed INTEGER NOT NULL DEFAULT 0
)
"""

# The columns that the code of this module reads, for each table. The migration (``store.db``) gives a table of a different form a new name and makes this one again.
TABLES: dict[str, tuple[str, ...]] = {
    "kf_kb_followers": ("id", "kb_number", "actor_iri", "domain", "follow_iri", "created_at"),
    "kf_kb_actor_state": ("kb_number", "record_digest", "updated_at"),
    "kf_document_announcements": ("contribution_public_id", "revised_at", "removed"),
}

_SHARED = "is_personal=0 AND account_id IS NULL AND is_public=1 AND knowledge_type IN ('real', 'fictional') AND number IS NOT NULL"
_HASH = re.compile(r"[0-9a-f]{64}")
# A reference of the HTML that starts at the root of this server (``href="/..."``, ``src="/..."``), but not a protocol-relative one.
_ROOT_REFERENCE = re.compile(r"""(\s(?:href|src)=["'])/(?!/)""")


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Make the tables when they are not there. Idempotent; the migration of ``store.db`` calls it at each start."""
    for statement in SCHEMA.split(";"):
        if statement.strip():
            conn.execute(statement)


def shared_kb(conn: sqlite3.Connection, number: int) -> sqlite3.Row | None:
    """The row ``(id, number, label, description, knowledge_type)`` of the shared knowledge base with the number, or None. A personal knowledge base is never an actor (KD3)."""
    return conn.execute(f"SELECT id, number, label, description, knowledge_type FROM knowledge_bases WHERE number=? AND {_SHARED}", (int(number),)).fetchone()


def local_number(iri: str, origin: str) -> int | None:
    """The number of the knowledge base actor of this server with the IRI, or None when the IRI is not ``{origin}/ap/kb/{number}``."""
    prefix = f"{origin}{remote_kbs.COLLECTION_PATH}/"
    if not iri.startswith(prefix):
        return None
    try:
        return ids.parse_public_id(iri[len(prefix):])
    except ValueError:
        return None


def document_iri(origin: str, number: int, contribution_public_id: int) -> str:
    return f"{collections.knowledge_base_iris(origin, int(number))['documents']}/{ids.format_public_id(int(contribution_public_id))}"


# --- followers -------------------------------------------------------------------------------------


def get_follower(conn: sqlite3.Connection, number: int, actor_iri: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT id, kb_number, actor_iri, domain, follow_iri, created_at FROM kf_kb_followers WHERE kb_number=? AND actor_iri=?", (int(number), actor_iri)).fetchone()
    return None if row is None else dict(zip(TABLES["kf_kb_followers"], tuple(row)))


def add_follower(conn: sqlite3.Connection, number: int, *, actor_iri: str, domain: str, follow_iri: str, now: float) -> bool:
    """Store the follow of one server actor. Return True for a new follower. A second ``Follow`` of the same actor keeps the first time and takes the new activity IRI."""
    current = get_follower(conn, number, actor_iri)
    if current is not None:
        conn.execute("UPDATE kf_kb_followers SET follow_iri=? WHERE id=?", (follow_iri, current["id"]))
        return False
    conn.execute("INSERT INTO kf_kb_followers (kb_number, actor_iri, domain, follow_iri, created_at) VALUES (?, ?, ?, ?, ?)", (int(number), actor_iri, domain, follow_iri, now))
    return True


def remove_follower(conn: sqlite3.Connection, number: int, actor_iri: str) -> bool:
    return conn.execute("DELETE FROM kf_kb_followers WHERE kb_number=? AND actor_iri=?", (int(number), actor_iri)).rowcount > 0


def followers(conn: sqlite3.Connection, number: int, *, deliverable_only: bool = False) -> list[dict[str, Any]]:
    """The followers of one actor, the oldest first. ``deliverable_only``: without the followers on a blocked domain (design Section 6.3)."""
    rows = [dict(zip(TABLES["kf_kb_followers"], tuple(row))) for row in conn.execute("SELECT id, kb_number, actor_iri, domain, follow_iri, created_at FROM kf_kb_followers WHERE kb_number=? ORDER BY id", (int(number),)).fetchall()]
    if deliverable_only:
        rows = [row for row in rows if federation_store.blocking_domain(conn, row["domain"]) is None]
    return rows


def follower_count(conn: sqlite3.Connection, number: int) -> int:
    """The followers of one actor (the limit ``kb_followers_limit``, KS2)."""
    return int(conn.execute("SELECT COUNT(*) FROM kf_kb_followers WHERE kb_number=?", (int(number),)).fetchone()[0])


def follower_count_of_quota(conn: sqlite3.Connection, quota: str) -> int:
    """The follows of each actor of this server by the server actors of one registrable domain (``access.quota_domain``; the limit ``remote_domain_followers_limit``, KS2)."""
    from . import access

    return sum(int(row[1]) for row in conn.execute("SELECT domain, COUNT(*) FROM kf_kb_followers GROUP BY domain").fetchall() if access.quota_domain(str(row[0])) == quota)


def purge_blocked_followers(conn: sqlite3.Connection) -> int:
    """Delete each follower on a domain that a domain block applies to (design Section 6.3: no exchange with that domain). After the block ends, that server gets the activities again only after a new ``Follow``. Return the number of deleted rows."""
    removed = 0
    for (domain,) in conn.execute("SELECT DISTINCT domain FROM kf_kb_followers").fetchall():
        if federation_store.blocking_domain(conn, str(domain)) is not None:
            removed += conn.execute("DELETE FROM kf_kb_followers WHERE domain=?", (str(domain),)).rowcount
    return removed


def remove_followers_of_actor(conn: sqlite3.Connection, actor_iri: str) -> int:
    """Delete the follows of one remote actor of each knowledge base actor (its inbox is gone, FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 7.4). Return the number of deleted rows."""
    return conn.execute("DELETE FROM kf_kb_followers WHERE actor_iri=?", (actor_iri,)).rowcount


def remove_followers_of_domain(conn: sqlite3.Connection, domain: str) -> int:
    """Delete the followers on one domain (the admin removes a known server). Return the number of deleted rows."""
    return conn.execute("DELETE FROM kf_kb_followers WHERE domain=?", (domain,)).rowcount


def followed_numbers(conn: sqlite3.Connection) -> list[int]:
    """The numbers of the knowledge base actors that have a follower."""
    return [int(row[0]) for row in conn.execute("SELECT DISTINCT kb_number FROM kf_kb_followers ORDER BY kb_number").fetchall()]


def drop_actor(conn: sqlite3.Connection, number: int) -> None:
    """Delete the followers and the state of an actor whose knowledge base is gone. The rows of ``kf_document_announcements`` stay: their contributions are gone, and the table has no knowledge base column."""
    conn.execute("DELETE FROM kf_kb_followers WHERE kb_number=?", (int(number),))
    conn.execute("DELETE FROM kf_kb_actor_state WHERE kb_number=?", (int(number),))


# --- actor document and collections ----------------------------------------------------------------


def _object(conn: sqlite3.Connection, row: sqlite3.Row, origin: str) -> dict[str, Any]:
    from ...store import themes as themes_store

    signatures = {int(sig["kb_id"]): sig for sig in themes_store.load_signatures(conn) if int(sig["kb_id"]) == int(row["id"])}
    return collections.knowledge_base_object(conn, row, origin=origin, signatures=signatures, updated=record_updated_at(conn, int(row["number"])))


def record_updated_at(conn: sqlite3.Connection, number: int) -> float | None:
    """The time of the record that the followers of the knowledge base actor have (``kf_kb_actor_state.updated_at``): ``updated`` of the ``claire:KnowledgeBase``. None when no follower got the record."""
    row = conn.execute("SELECT updated_at FROM kf_kb_actor_state WHERE kb_number=?", (int(number),)).fetchone()
    return None if row is None else float(row[0])


def record_updated_times(conn: sqlite3.Connection) -> dict[int, float]:
    """``record_updated_at`` of each knowledge base actor that has a state, by its number."""
    return {int(row[0]): float(row[1]) for row in conn.execute("SELECT kb_number, updated_at FROM kf_kb_actor_state").fetchall()}


def knowledge_base_object(conn: sqlite3.Connection, number: int, *, origin: str) -> dict[str, Any] | None:
    """The ``claire:KnowledgeBase`` of one shared knowledge base of this server, without ``@context``, or None."""
    row = shared_kb(conn, number)
    return None if row is None else _object(conn, row, origin)


def record_digest(obj: dict[str, Any]) -> str:
    """The digest of the part of the record whose change the followers get as an ``Update``: the label, the description, the knowledge type, and ``claire:acceptsAutomatic`` (the admin turned the automatic contribution of this server on or off, unit KF5). The counts and the signature change with each document; a follower gets them with its daily read of the ``/kb`` collection (design Section 8.1 rule 2)."""
    return hashlib.sha256(json.dumps([obj["name"], obj["summary"], obj[vocabulary.KNOWLEDGE_TYPE], obj.get(vocabulary.ACCEPTS_AUTOMATIC)], ensure_ascii=False).encode("utf-8")).hexdigest()


def actor_document(conn: sqlite3.Connection, number: int, *, origin: str, public_key_pem: str) -> dict[str, Any] | None:
    """The actor document of one shared knowledge base: the ``claire:KnowledgeBase`` with the public key for HTTP Signatures. None when the number is not a shared knowledge base."""
    obj = knowledge_base_object(conn, number, origin=origin)
    if obj is None:
        return None
    return {
        "@context": [*vocabulary.WIRE_CONTEXT, SECURITY_CONTEXT],
        **obj,
        # A follow of this actor needs no approval of a person: the handler of ``Follow`` answers ``Accept`` (design Section 6.1).
        "manuallyApprovesFollowers": False,
        "publicKey": {"id": f"{obj['id']}#main-key", "owner": obj["id"], "publicKeyPem": public_key_pem},
    }


def followers_collection(conn: sqlite3.Connection, number: int, *, origin: str) -> dict[str, Any]:
    """The followers collection of an actor: the number only (no address of a follower is shown)."""
    total = int(conn.execute("SELECT COUNT(*) FROM kf_kb_followers WHERE kb_number=?", (int(number),)).fetchone()[0])
    return {"@context": list(vocabulary.WIRE_CONTEXT), "id": collections.knowledge_base_iris(origin, number)["followers"], "type": "OrderedCollection", "totalItems": total}


def outbox_collection(conn: sqlite3.Connection, number: int, *, origin: str, total: int) -> dict[str, Any]:
    """The outbox collection of an actor: the number of activities that the outbox of this server keeps for it (``outbox.count_activities``). The activities go only to the followers, so the collection has no items."""
    return {"@context": list(vocabulary.WIRE_CONTEXT), "id": collections.knowledge_base_iris(origin, number)["outbox"], "type": "OrderedCollection", "totalItems": int(total)}


# --- documents -------------------------------------------------------------------------------------


def account_actor_iri(conn: sqlite3.Connection, account_id: int, origin: str) -> str | None:
    """The IRI of the federation actor of an account of this server, or None when the account is not a federation actor: the account is ``active`` and has a USERNAME (FEDERATION.md Section 3). A private profile is not a condition. The rule is the same in single mode and in network mode (design Section 15 rule 5, KD2)."""
    store = accounts_store.AccountStore(conn)
    try:
        account = store.get(int(account_id))
    except accounts_store.AccountNotFound:
        return None
    if account.status != "active" or not account.username:
        return None
    account = portable.ensure_account_portable_identity(conn, account, origin=origin)
    return portable.account_portable_actor_iri(account, origin)


def local_account_of_actor(conn: sqlite3.Connection, iri: str, origin: str) -> int | None:
    """The account of this server whose federation actor has the classic or portable IRI ``iri``, or None when the IRI is not such an actor now."""
    public_id = portable.local_actor_public_id(conn, origin, iri)
    if public_id is None:
        return None
    account = accounts_store.AccountStore(conn).find_by_public_id(public_id)
    if account is None or account.status != "active" or not account.username:
        return None
    aliases = portable.actor_iri_aliases(origin, int(account.public_id), portable_did=account.portable_did, portable_actor_path=account.portable_actor_path, gateways=account.portable_gateways)
    return int(account.id) if iri in aliases else None


def _credit(conn: sqlite3.Connection, contribution: dict[str, Any], origin: str) -> str | None:
    if contribution["remote_credit_iri"]:
        return str(contribution["remote_credit_iri"])
    if contribution["remote_source_iri"] or contribution["contributor_account_id"] is None:
        return None
    return account_actor_iri(conn, int(contribution["contributor_account_id"]), origin)


def personal_document_iri(actor_iri: str, document_id: str) -> str:
    """The IRI of a document of a personal knowledge base in a contribution to another server. It is an identifier only: a personal knowledge base has no address for other servers (KD3, KS5), so no route serves it. The same document gives the same IRI, so that the target finds a second offer of it."""
    return f"{actor_iri}/documents/{document_id}"


def personal_article(conn: sqlite3.Connection, *, kb_id: int, document_id: str, actor_iri: str, origin: str, knowledge_type: str) -> dict[str, Any] | None:
    """The ``Article`` of one document of the knowledge base ``kb_id`` of the account with its ``claire:Extraction``, for a ``claire:Contribution`` of its account (design Section 12.1 rule 2), without ``@context``. The document is its own root and has no ``origin``. None when the document is not there or has no extraction that the wire contract can have.

    ``knowledge_type`` is the ``claire:knowledgeType`` of the contribution (``real`` or ``fictional``, KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 13): for a personal knowledge base the knowledge type of the remote target, for a shared knowledge base its own knowledge type. From a personal knowledge base to a ``real`` target the wire extraction is the projection of design Section 9 (``worldview.project_extraction_for_real``); a refusal of the projection raises ``worldview.WorldviewFirewallError`` with the code ``worldview_unjudged`` or ``worldview_no_real_statement``. To a ``fictional`` target each unit goes, also a unit that is not judged.
    """
    if knowledge_type not in worldview.WORLDVIEWS:
        raise ValueError(f"invalid knowledge type of a contribution: {knowledge_type!r}")
    row = conn.execute("SELECT id, title, canonical_url, content_hash, raw_text, detail, detail_format, detail_html, fetched_at FROM documents WHERE id=? AND kb_id=? AND COALESCE(extraction_status, 'extracted')='extracted'", (document_id, int(kb_id))).fetchone()
    if row is None:
        return None
    data = _stored_extraction(conn, int(kb_id), str(row["id"]))
    if data is None:
        return None
    holder_type = worldview.kb_knowledge_type(conn, int(kb_id))
    if holder_type is not None and holder_type != knowledge_type:
        raise ValueError(f"a contribution from a shared knowledge base has its knowledge type: {holder_type!r}, not {knowledge_type!r}")
    if holder_type is None and knowledge_type == "real":
        projected = worldview.project_extraction_for_real(data)
        if projected.refusal is not None:
            raise worldview.WorldviewFirewallError(projected.refusal, target_worldview="real", operation="offer_send", message=f"the projection for a real knowledge base refused the document: {projected.refusal}")
        assert projected.content is not None  # ``ProjectionResult``: no content exactly when there is a refusal
        data = projected.content
    extraction = _wire_extraction_of(conn, int(kb_id), str(row["id"]), data, include_authority=True, holder_type=holder_type, wire_type=knowledge_type)
    if extraction is None:
        return None
    iri = personal_document_iri(actor_iri, str(row["id"]))
    doc = {**_summary(row, {"contributed_at": row["fetched_at"] if row["fetched_at"] is not None else time.time(), "revised_at": None}, iri), "content_html": _content_html(row, origin)}
    try:
        return vocabulary.build_document(doc, {"id": iri, "attributed_to": actor_iri, "origin": None, "root": iri}, extraction)
    except vocabulary.ContractError:
        return None


def _content_html(row: sqlite3.Row, origin: str) -> str:
    """The HTML of a document for another server: the compiled HTML, or the render of the source text; then the ``nh3`` allowlist sanitizer. A reference that starts at the root of this server gets the origin, so that it does not point to the server of the reader."""
    html = str(row["detail_html"] or "")
    if not html and str(row["detail"] or "").strip():
        from ...core.ports import get_document_renderer

        html = get_document_renderer().render_to_html(row["detail"], format=row["detail_format"] or "adoc") or ""
    return _ROOT_REFERENCE.sub(lambda match: f"{match.group(1)}{origin}/", nh3.clean(html))


def _entity_authority_maps(conn: sqlite3.Connection, kb_id: int, document_id: str, entities: list[dict[str, Any]], *, holder_type: worldview.Worldview | None, wire_type: str) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Read the authority identifiers (``same_as`` / ``based_on``) of the stored entities of a local document for the wire (rule I2 of KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 7).

    ``entities`` are the entities of the stored extraction (plain dicts with ``worldview`` when the document was judged). ``holder_type`` is the knowledge type of ``kb_id`` (``None`` for a personal knowledge base); ``wire_type`` is the ``claire:knowledgeType`` that goes with the document.

    - ``wire_type`` ``fictional``: no entity has ``sameAs``; each identifier of an entity goes in ``basedOn``.
    - ``wire_type`` ``real``: an entity has ``sameAs`` only when its effective worldview (``worldview.effective_unit_worldview`` with ``holder_type``) in the extraction is ``real`` and no stored entity that it matches has the effective worldview ``fictional``. Each other entity has its identifiers in ``basedOn``.
    """
    rows = conn.execute(
        "SELECT type, norm_name, aliases, sources, props, worldview FROM entities WHERE kb_id=? AND sources LIKE ? AND (props LIKE ? OR props LIKE ?)",
        (int(kb_id), f'%"{document_id}"%', '%"same_as"%', '%"based_on"%'),
    ).fetchall()
    if not rows:
        return {}, {}
    stored: list[tuple[str, set[str], list[str], list[str], str | None]] = []
    for row in rows:
        try:
            sources = json.loads(row["sources"] or "[]")
            props = json.loads(row["props"] or "{}")
            aliases = json.loads(row["aliases"] or "[]")
        except (TypeError, ValueError):
            continue
        if not isinstance(sources, list) or document_id not in [str(s) for s in sources] or not isinstance(props, dict):
            continue
        same_as = contributions.authority_ids(props.get("same_as"))
        based_on = contributions.authority_ids(props.get("based_on"))
        if not same_as and not based_on:
            continue
        name_keys = {str(row["norm_name"])}
        if isinstance(aliases, list):
            name_keys.update(normalize_name(str(a)) for a in aliases if isinstance(a, str) and a)
        stored.append((str(row["type"]), name_keys, same_as, based_on, worldview.effective_unit_worldview(holder_type, row["worldview"])))
    if not stored:
        return {}, {}
    same_as_map: dict[str, list[str]] = {}
    based_on_map: dict[str, list[str]] = {}
    for entity in entities:
        name = entity["name"]
        etype, _provisional = classify_entity_type(entity["type"])
        ekeys = {normalize_name(name), *(normalize_name(a) for a in entity.get("aliases") or [] if isinstance(a, str) and a)}
        matched = [entry for entry in stored if entry[0] == etype and (entry[1] & ekeys)] or [entry for entry in stored if entry[1] & ekeys]
        if not matched:
            continue
        found_same = contributions.authority_ids([v for entry in matched for v in entry[2]])
        found_based = contributions.authority_ids([v for entry in matched for v in entry[3]])
        real_entity = wire_type == "real" and worldview.effective_unit_worldview(holder_type, entity.get("worldview")) == "real" and not any(entry[4] == "fictional" for entry in matched)
        if real_entity:
            if found_same:
                same_as_map[name] = found_same
            if found_based:
                based_on_map[name] = found_based
        else:
            combined = contributions.authority_ids([*found_based, *found_same])
            if combined:
                based_on_map[name] = combined
    return same_as_map, based_on_map


def _stored_extraction(conn: sqlite3.Connection, kb_id: int, document_id: str) -> dict[str, Any] | None:
    """The latest stored extraction of a document as plain dicts (``extractions.raw_response``), or None when there is none or it is not a JSON object."""
    row = conn.execute("SELECT raw_response FROM extractions WHERE document_id=? AND kb_id=? ORDER BY id DESC LIMIT 1", (document_id, int(kb_id))).fetchone()
    if row is None:
        return None
    try:
        data = json.loads(row["raw_response"] or "")
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _wire_observations(entity: dict[str, Any]) -> list[str]:
    """The ``observations`` of a wire entity: the statements of ``observations`` and then of ``fictional_observations``, each text one time. The wire has no key for the worldview of a statement (design Section 13); the ``claire:knowledgeType`` of the document tells the receiver its worldview (rule U9)."""
    out: list[str] = []
    for key in ("observations", "fictional_observations"):
        for text in entity.get(key) or []:
            if isinstance(text, str) and text not in out:
                out.append(text)
    return out


def _wire_extraction(conn: sqlite3.Connection, kb_id: int, document_id: str, *, include_authority: bool, kb_worldview: str) -> dict[str, Any] | None:
    """The ``claire:Extraction`` of a document of the shared knowledge base ``kb_id`` from its stored extraction, or None when the document has no extraction that the wire contract can have. ``kb_worldview`` is the knowledge type of ``kb_id``: it is the ``claire:knowledgeType`` of the record of the knowledge base actor, thus of each of its documents."""
    data = _stored_extraction(conn, int(kb_id), document_id)
    if data is None:
        return None
    if kb_worldview not in worldview.WORLDVIEWS:
        raise ValueError(f"invalid knowledge type of a shared knowledge base: {kb_worldview!r}")
    holder_type: worldview.Worldview = "real" if kb_worldview == "real" else "fictional"
    return _wire_extraction_of(conn, int(kb_id), document_id, data, include_authority=include_authority, holder_type=holder_type, wire_type=holder_type)


def _wire_extraction_of(conn: sqlite3.Connection, kb_id: int, document_id: str, data: dict[str, Any], *, include_authority: bool, holder_type: worldview.Worldview | None, wire_type: str) -> dict[str, Any] | None:
    """The ``claire:Extraction`` of the stored extraction ``data`` of a document of ``kb_id``, or None when it is not one that the wire contract can have. A relation whose source or target is not an entity of the extraction is not sent: the merge job does not use it. ``holder_type`` and ``wire_type``: see ``_entity_authority_maps``."""
    entities = [e for e in data.get("entities") or [] if isinstance(e, dict) and isinstance(e.get("name"), str) and e["name"].strip() and isinstance(e.get("type"), str) and e["type"].strip()]
    names = {e["name"] for e in entities}
    relations = [r for r in data.get("relations") or [] if isinstance(r, dict) and r.get("source") in names and r.get("target") in names]
    def _wire_relation(r: dict[str, Any]) -> dict[str, Any]:
        item: dict[str, Any] = {
            "source": r["source"],
            "target": r["target"],
            "type": r.get("type"),
            "proposed_type": r.get("proposed_type") or None,
        }
        raw_vf = r.get("valid_from") if r.get("valid_from") is not None else r.get("valid_at")
        raw_vt = r.get("valid_to") if r.get("valid_to") is not None else r.get("invalid_at")
        norm_vf = try_normalize_utc_instant(raw_vf)
        norm_vt = try_normalize_utc_instant(raw_vt)
        if norm_vf is not None:
            item["validFrom"] = norm_vf
        if norm_vt is not None:
            item["validTo"] = norm_vt
        raw_fact = r.get("fact")
        if isinstance(raw_fact, str) and raw_fact.strip():
            item["fact"] = raw_fact.strip()
        return item

    result = {
        "summary": data.get("summary") if isinstance(data.get("summary"), str) else "",
        "key_claims": [c for c in data.get("key_claims") or [] if isinstance(c, str)],
        "entities": [{"name": e["name"], "type": e["type"], "aliases": [a for a in e.get("aliases") or [] if isinstance(a, str)], "observations": _wire_observations(e), "proposed_type": e.get("proposed_type") or None} for e in entities],
        "relations": [_wire_relation(r) for r in relations],
    }
    same_as_map: dict[str, list[str]] = {}
    based_on_map: dict[str, list[str]] = {}
    if include_authority:
        same_as_map, based_on_map = _entity_authority_maps(conn, int(kb_id), document_id, entities, holder_type=holder_type, wire_type=wire_type)
    try:
        # Remote copies never re-emit authority identifiers onward (KS4). A local document emits ``sameAs`` only for an entity whose effective worldview is ``real`` in a ``real`` document, and ``basedOn`` for all other identifiers (rule I2).
        return vocabulary.build_extraction(result, same_as_map, based_on=based_on_map)
    except vocabulary.ContractError:
        return None


def _visible_document(conn: sqlite3.Connection, kb_id: int, contribution: dict[str, Any]) -> sqlite3.Row | None:
    if contribution["state"] != "visible" or not contribution["document_id"]:
        return None
    return conn.execute(
        "SELECT id, title, canonical_url, content_hash, raw_text, detail, detail_format, detail_html, source_type FROM documents WHERE id=? AND kb_id=? AND COALESCE(hidden, 0)=0 AND COALESCE(extraction_status, 'extracted')='extracted'",
        (contribution["document_id"], int(kb_id)),
    ).fetchone()


def _summary(row: sqlite3.Row, contribution: dict[str, Any], iri: str) -> dict[str, Any]:
    """The fields of a document that the collection page and the full object have."""
    content_hash = str(row["content_hash"] or "")
    if _HASH.fullmatch(content_hash) is None:
        # A document from before the content hash has no value of the wire form: the hash of its text identifies its content.
        content_hash = hashlib.sha256(str(row["raw_text"] or "").encode("utf-8", "ignore")).hexdigest()
    url = str(row["canonical_url"] or "")
    return {"title": str(row["title"] or "").strip() or url or iri, "canonical_url": url if vocabulary.is_iri(url) else None, "content_hash": content_hash, "published": contribution["contributed_at"], "updated": contribution["revised_at"]}


def document_object(conn: sqlite3.Connection, kb: sqlite3.Row, contribution: dict[str, Any], *, origin: str) -> dict[str, Any] | None:
    """The ``Article`` of one visible document of a shared knowledge base of this server, with its ``claire:Extraction``, without ``@context``. None when the document does not leave the server: not visible, hidden, or without an extraction."""
    row = _visible_document(conn, int(kb["id"]), contribution)
    if row is None:
        return None
    is_remote_copy = bool(contribution.get("remote_source_iri")) or str(row["source_type"] or "") == "federation"
    extraction = _wire_extraction(conn, int(kb["id"]), str(row["id"]), include_authority=not is_remote_copy, kb_worldview=str(kb["knowledge_type"]))
    if extraction is None:
        return None
    iri = document_iri(origin, int(kb["number"]), int(contribution["public_id"]))
    doc = {**_summary(row, contribution, iri), "content_html": _content_html(row, origin)}
    iris = {"id": iri, "attributed_to": _credit(conn, contribution, origin), "origin": contribution["remote_source_iri"] or None, "root": contribution["remote_root_iri"] or iri}
    try:
        return vocabulary.build_document(doc, iris, extraction)
    except vocabulary.ContractError:
        return None


def documents_root(conn: sqlite3.Connection, kb: sqlite3.Row, *, origin: str) -> dict[str, Any]:
    """The root of the documents collection of a knowledge base: the number of visible documents and the address of the first page."""
    collection = collections.knowledge_base_iris(origin, int(kb["number"]))["documents"]
    return {"@context": list(vocabulary.WIRE_CONTEXT), "id": collection, "type": "OrderedCollection", "totalItems": kb_collab.count_visible_contributions(conn, int(kb["id"])), "first": f"{collection}?page=true"}


def documents_page(conn: sqlite3.Connection, kb: sqlite3.Row, *, origin: str, max_id: int | None) -> dict[str, Any]:
    """One page of the documents collection: the newest contribution first. An item has the metadata of a document (``id``, ``type``, ``name``, ``url``, ``claire:contentHash``, ``published``, ``updated``) and no content: a reader gets the document with its extraction from the ``id`` (P3)."""
    collection = collections.knowledge_base_iris(origin, int(kb["number"]))["documents"]
    rows = kb_collab.visible_contributions_page(conn, int(kb["id"]), limit=DOCUMENTS_PAGE_SIZE, max_id=max_id)
    items = []
    for contribution in rows:
        row = _visible_document(conn, int(kb["id"]), contribution)
        if row is None:
            continue
        iri = document_iri(origin, int(kb["number"]), int(contribution["public_id"]))
        doc = _summary(row, contribution, iri)
        item: dict[str, Any] = {"id": iri, "type": "Article", "name": doc["title"]}
        if doc["canonical_url"]:
            item["url"] = doc["canonical_url"]
        item[vocabulary.CONTENT_HASH] = doc["content_hash"]
        item["published"] = vocabulary.iso_time(doc["published"])
        if doc["updated"] is not None:
            item["updated"] = vocabulary.iso_time(doc["updated"])
        items.append(item)
    page: dict[str, Any] = {
        "@context": list(vocabulary.WIRE_CONTEXT),
        "id": f"{collection}?page=true" + ("" if max_id is None else f"&max_id={ids.format_public_id(int(max_id))}"),
        "type": "OrderedCollectionPage",
        "partOf": collection,
        "orderedItems": items,
    }
    if len(rows) == DOCUMENTS_PAGE_SIZE:
        page["next"] = f"{collection}?page=true&max_id={ids.format_public_id(int(rows[-1]['public_id']))}"
    return page
