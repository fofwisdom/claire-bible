"""The text of an ActivityPub object for a translation (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md FNU4, item TR3).

A reader names an object by its address (IRI). ``object_source`` finds the text that this server has for the address, in this order:

1. An object of this server: a published document (``Article``; also one of its rendition objects) or a note of an account that is an actor. The object must be public now, by the rule of the object path (``federation_quote_routes.quoted_object``).
2. A post of another server that this server stored: an opinion (a reply, a quote, or an ancestor of a thread) that is not hidden, or a timeline item. The row of the reader comes first; a row of another account has the same public post.

The server never translates a text that a request gives: only a stored public object has a translation. Thus a translation service gets only text that is public on the network (``RD11``), and an account cannot use the service of the server for other text.

``part`` selects the text of an object of this server: ``post`` is the text of the card (the title and the abstract of a document, or the note), ``body`` is the text of the page of a published document (``/silvercord/{token}``): its title, its summary, and its compiled body. A post of another server has only ``post``.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from typing import Any, Final

from ..federation import portable, remote_renditions
from ..store import accounts as accounts_store
from ..store import db as dbm
from ..store import document_renditions as renditions_store
from ..store import federation as federation_store
from ..store import federation_blocks as blocks_store
from ..store import federation_notes as notes_store
from ..store.document_renditions import PRIMARY_RENDITION_TEMPLATE

PART_POST: Final = "post"
PART_BODY: Final = "body"
PARTS: Final[tuple[str, ...]] = (PART_POST, PART_BODY)
IRI_MAX_CHARS: Final = 2048


@dataclass(frozen=True, slots=True)
class Source:
    """The text of one object. ``name`` (a title), ``summary`` (a content warning; for the part ``body`` the summary of the document), the poll options, and the media descriptions are plain text; ``content_html`` is HTML. ``language`` is the language that the object names, or ``None``."""

    iri: str
    object_type: str
    # ``post`` or ``body``: with the address, it names the stored translation of the text.
    part: str
    language: str | None
    content_html: str
    name: str | None = None
    summary: str | None = None
    poll_options: tuple[str, ...] = ()
    attachment_names: tuple[str | None, ...] = ()
    # The body of a document is long: the service gets it in parts.
    long: bool = False
    visibility: str = "public"
    local_public_id: int | None = None
    local_kind: str | None = None
    local_account_id: int | None = None
    remote_body_iri: str | None = None
    remote_body_hash: str | None = None
    remote_translations_manifest: str = "[]"


def _poll_options(poll: Any) -> tuple[str, ...]:
    if not isinstance(poll, dict) or not isinstance(poll.get("options"), list):
        return ()
    return tuple(str(option.get("title") or "") for option in poll["options"] if isinstance(option, dict))


def _attachment_names(attachments: Any) -> tuple[str | None, ...]:
    if not isinstance(attachments, list):
        return ()
    return tuple((str(item["name"]) if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"].strip() else None) for item in attachments)


def _actor_account_ids(conn: sqlite3.Connection) -> list[int]:
    return [int(row[0]) for row in conn.execute("SELECT id FROM accounts WHERE status='active' AND username IS NOT NULL")]


def _reader_authorized_for_local_note(
    conn: sqlite3.Connection,
    client: sqlite3.Connection,
    *,
    origin: str,
    note: notes_store.Note,
    reader_account_id: int,
    canonical_iri: str,
) -> bool:
    if reader_account_id <= 0:
        return False
    if reader_account_id == note.account_id:
        return True
    try:
        reader = accounts_store.AccountStore(conn).get(int(reader_account_id))
    except accounts_store.AccountNotFound:
        return False
    if reader.status != "active" or not reader.username:
        return False
    reader_aliases = portable.actor_iri_aliases(
        origin,
        reader.public_id,
        portable_did=reader.portable_did,
        portable_actor_path=reader.portable_actor_path,
        gateways=reader.portable_gateways,
    )
    if any(blocks_store.is_actor_blocked(client, note.account_id, alias) for alias in reader_aliases):
        return False
    try:
        author = accounts_store.AccountStore(conn).get(note.account_id)
        portable_iri = portable.object_portable_iri(origin, note.public_id, portable_did=author.portable_did, portable_path=note.portable_path)
    except accounts_store.AccountNotFound:
        portable_iri = canonical_iri
    if (
        client.execute(
            "SELECT 1 FROM federation_timeline_items WHERE account_id=? AND object_iri IN (?, ?) LIMIT 1",
            (int(reader_account_id), canonical_iri, portable_iri),
        ).fetchone()
        is not None
    ):
        return True
    if note.visibility == "followers":
        for (follower_iri,) in conn.execute("SELECT actor_iri FROM federation_followers WHERE account_id=?", (note.account_id,)).fetchall():
            if any(portable.same_actor_id(str(follower_iri), alias, conn=conn, origin=origin) for alias in reader_aliases):
                return True
        for mention in note.mentions:
            miri = mention.get("iri") if isinstance(mention, dict) else None
            if miri and any(portable.same_actor_id(str(miri), alias, conn=conn, origin=origin) for alias in reader_aliases):
                return True
        return False
    if note.visibility == "direct":
        return any(portable.same_actor_id(r, alias, conn=conn, origin=origin) for r in note.direct_recipients for alias in reader_aliases)
    if note.visibility == "kb" and note.target_kb_id is not None:
        return (
            conn.execute(
                "SELECT 1 FROM kb_memberships WHERE kb_id=? AND account_id=? AND state='active' LIMIT 1",
                (note.target_kb_id, int(reader_account_id)),
            ).fetchone()
            is not None
        )
    return False


def _local_source(
    conn: sqlite3.Connection,
    client: sqlite3.Connection,
    *,
    origin: str,
    iri: str,
    public_id: int,
    part: str,
    reader_account_id: int,
    settings_lang: str | None,
) -> Source | None:
    from ..api import federation_routes
    from ..api.federation_quote_routes import quoted_object

    actor_ids = _actor_account_ids(conn)
    if quoted_object(conn, client, public_id, actor_ids=actor_ids) is not None:
        owning = federation_store.owning_object(conn, public_id)
        if owning is not None:
            obj, rendition_object = owning
            if obj.withdrawn_at is not None:
                return None
            template = PRIMARY_RENDITION_TEMPLATE if rendition_object is None else rendition_object.template
            name, summary_html, _content = federation_routes.published_object_text(conn, obj, template=template, share_url=None, settings_lang=settings_lang)
            language = federation_routes.published_object_content_language(conn, obj, template=template, summary=summary_html, settings_lang=settings_lang)
            local_kind = "object" if rendition_object is None else None
            local_pid = int(public_id) if rendition_object is None else None
            if part == PART_BODY:
                document = dbm.get_document_row(conn, obj.document_id, kb_id=obj.kb_id)
                rendition = renditions_store.get_rendition(conn, obj.document_id, obj.kb_id, template)
                if document is None:
                    return None
                compiled = (document["detail_html"] if rendition is None or rendition.primary else rendition.detail_html) or ""
                if not compiled.strip():
                    return None
                # The compiled body is HTML that this server made. The translated HTML is cleaned before the page gets it (``service.build_fields``).
                # The page of the document shows the title, the summary of the latest extraction (the abstract card), and the body.
                return Source(
                    iri=iri,
                    object_type="Article",
                    part=PART_BODY,
                    language=language,
                    content_html=compiled,
                    name=name or None,
                    summary=dbm.latest_extraction_summary(conn, obj.document_id, kb_id=obj.kb_id) or None,
                    long=True,
                    visibility="public",
                    local_public_id=local_pid,
                    local_kind=local_kind,
                    local_account_id=obj.account_id,
                )
            # The card of a document: the title and the abstract. The link to the share page is not text for a translation.
            return Source(
                iri=iri,
                object_type="Article",
                part=PART_POST,
                language=language,
                content_html=summary_html or "",
                name=name or None,
                visibility="public",
                local_public_id=local_pid,
                local_kind=local_kind,
                local_account_id=obj.account_id,
            )
        if part != PART_POST:
            return None
        note = notes_store.get_note(client, public_id)
        if note is None or note.deleted_at is not None:
            return None
        return Source(
            iri=iri,
            object_type="Question" if note.poll else "Note",
            part=PART_POST,
            language=note.language,
            content_html=note.content_html,
            summary=note.summary,
            poll_options=_poll_options(note.poll),
            attachment_names=_attachment_names(note.attachments),
            visibility="public",
            local_public_id=int(public_id),
            local_kind="note",
            local_account_id=note.account_id,
        )

    # Non-public local note: enforce actor status, audience authorization, and part="post".
    if part != PART_POST:
        return None
    note = notes_store.get_note(client, public_id)
    if note is None or note.deleted_at is not None or note.visibility == "public" or note.account_id not in set(actor_ids):
        return None
    if not _reader_authorized_for_local_note(conn, client, origin=origin, note=note, reader_account_id=reader_account_id, canonical_iri=iri):
        return None
    return Source(
        iri=iri,
        object_type="Question" if note.poll else "Note",
        part=PART_POST,
        language=note.language,
        content_html=note.content_html,
        summary=note.summary,
        poll_options=_poll_options(note.poll),
        attachment_names=_attachment_names(note.attachments),
        visibility=note.visibility,
        local_public_id=int(public_id),
        local_kind="note",
        local_account_id=note.account_id,
    )


def _timeline_row_to_source(iri: str, row: sqlite3.Row | tuple) -> Source:
    object_type = str(row[0])
    try:
        attachments = json.loads(row[5] or "[]")
    except ValueError:
        attachments = []
    try:
        poll = json.loads(row[6]) if row[6] else None
    except ValueError:
        poll = None
    visibility = str(row[7] or "public")
    return Source(
        iri=iri,
        object_type=object_type,
        part=PART_POST,
        language=row[4],
        content_html=str(row[3] or ""),
        name=row[1],
        summary=None if object_type == "Article" else row[2],
        poll_options=_poll_options(poll),
        attachment_names=_attachment_names(attachments),
        visibility=visibility,
    )


def _remote_source(conn: sqlite3.Connection, client: sqlite3.Connection, *, iri: str, part: str, reader_account_id: int) -> Source | None:
    if part == PART_BODY:
        rendition = remote_renditions.by_body_iri(conn, iri, now=time.time())
        if rendition is None:
            return None
        return Source(
            iri=rendition.iri,
            object_type="Article",
            part=PART_BODY,
            language=rendition.language,
            content_html=rendition.body_html,
            name=rendition.name or None,
            summary=None,
            long=True,
            visibility="public",
            remote_body_iri=rendition.body_iri,
            remote_body_hash=rendition.body_hash,
            remote_translations_manifest=rendition.translations_manifest_json,
        )
    # Reader's own timeline item (any visibility the reader holds).
    if reader_account_id > 0:
        own_row = client.execute(
            "SELECT object_type, name, summary, content_html, language, attachments_json, poll_json, visibility FROM federation_timeline_items WHERE object_iri=? AND account_id=? LIMIT 1",
            (iri, int(reader_account_id)),
        ).fetchone()
        if own_row is not None:
            return _timeline_row_to_source(iri, own_row)
    # Cross-account fallback is strictly restricted to public posts (never non-public items!).
    public_row = client.execute(
        "SELECT object_type, name, summary, content_html, language, attachments_json, poll_json, visibility FROM federation_timeline_items WHERE object_iri=? AND visibility='public' ORDER BY id LIMIT 1",
        (iri,),
    ).fetchone()
    if public_row is not None:
        return _timeline_row_to_source(iri, public_row)
    opinion = client.execute(
        "SELECT summary, content_html, language, attachments_json FROM federation_opinions WHERE opinion_iri=? AND hidden_at IS NULL ORDER BY fetched_at DESC LIMIT 1",
        (iri,),
    ).fetchone()
    if opinion is None:
        return None
    try:
        attachments = json.loads(opinion[3] or "[]")
    except ValueError:
        attachments = []
    return Source(
        iri=iri,
        object_type="Note",
        part=PART_POST,
        language=opinion[2],
        content_html=str(opinion[1] or ""),
        summary=opinion[0],
        attachment_names=_attachment_names(attachments),
        visibility="public",
    )


def object_source(conn: sqlite3.Connection, client: sqlite3.Connection, *, origin: str, iri: str, part: str, reader_account_id: int, settings_lang: str | None) -> Source | None:
    """The text of the object with the address ``iri`` for the reader, or ``None`` when this server has no accessible text for it."""
    if part not in PARTS or not iri or len(iri) > IRI_MAX_CHARS:
        return None
    public_id = portable.local_object_public_id(conn, origin, iri, client_conn=client)
    if public_id is not None:
        # One address for an object of this server (the classic object path), also when the request has its portable address: the stored translation of the object has this address.
        return _local_source(
            conn,
            client,
            origin=origin,
            iri=f"{origin.rstrip('/')}/ap/objects/{public_id}",
            public_id=public_id,
            part=part,
            reader_account_id=reader_account_id,
            settings_lang=settings_lang,
        )
    return _remote_source(conn, client, iri=iri, part=part, reader_account_id=reader_account_id)
