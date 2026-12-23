"""Internal federation API: the collections of an own published object (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.11 A, phase E6; contract 1.19).

``GET /objects/{public_id}/collections/{name}``: ``name`` is ``replies``, ``likes``, or ``shares``. The answer has the ActivityStreams document; the sidecar gives it at ``/ap/objects/{public_id}/{name}`` as it is. Only an object that is public now has collections (a published document or an own note, the rule of ``quoted_object``); each other case gives the same 404.

``replies`` lists the public replies that this server knows: the notes of the accounts of this server (``federation_notes``) and the received posts (``federation_timeline_items``) whose reply target is the object. The replies of the author of the object are first (the form of Mastodon). A reply on a blocked domain is not listed. ``?page=true`` with an optional ``cursor`` gives a page after the first page.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import BaseRoute, Route

import hashlib
import re
import time

import nh3

from ..core import ids
from ..extract.rendition_templates import PRIMARY_RENDITION_TEMPLATE
from ..federation import object_collections, portable
from ..federation.knowledge import access as knowledge_access
from ..store import accounts as accounts_store
from ..store import db as dbm
from ..store import document_renditions as renditions_store
from ..store import plus_ones as plus_ones_store
from ..store import federation as federation_store
from ..store import federation_client as client_store
from ..store import federation_notes as notes_store
from ..translation import published as published_translations
from .federation_quote_routes import quoted_object
from .federation_routes import _document_language, _error, _json, _not_found, _remote_host, _row_lang, _Sealed, _verified_text_language, rendition_body_text
from ..translation.detect import normalize_bcp47

__all__ = ["ObjectCollectionResponse", "StructuredObjectCollectionResponse", "collection_internal_routes", "known_replies"]

# The source index (Section 5.4 rule 3): a source key, and the documents of one answer (the newest publications first).
_SOURCE_KEY_RE = re.compile(r"[0-9a-f]{64}")
_LANG_TAG_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,3}$")
SOURCE_INDEX_DOCUMENTS_MAX = 50

# The largest cursor of a page: the offset of replies before the page.
_CURSOR_MAX_DIGITS = 6


class ObjectCollectionResponse(_Sealed):
    """One Lane B JSON-LD collection document (``renditions``, ``plus-ones``, ``body``, or ``sources``)."""

    document: dict[str, Any]


class StructuredObjectCollectionResponse(_Sealed):
    """Structured collection page for Fedify ``setOrderedCollectionDispatcher`` (``replies``, ``likes``, ``shares``, contract 1.30)."""

    items: list[str]
    total: int
    prev_cursor: str | None
    next_cursor: str | None


def _object_target_iris(conn: Any, client: Any, *, origin: str, public_id: int, author_account_id: int) -> list[str]:
    classic_iri = f"{origin}/ap/objects/{public_id}"
    try:
        author = accounts_store.AccountStore(conn).get(int(author_account_id))
        author_did = author.portable_did
    except accounts_store.AccountNotFound:
        author_did = None
    if not author_did:
        return [classic_iri]
    obj = federation_store.get_object(conn, public_id)
    portable_path = obj.portable_path if obj is not None else None
    if obj is None:
        note = notes_store.get_note(client, public_id)
        portable_path = None if note is None else note.portable_path
    portable_iri = portable.object_portable_iri(origin, public_id, portable_did=author_did, portable_path=portable_path)
    return list(dict.fromkeys([classic_iri, portable_iri]))


def known_replies(
    conn: Any,
    client: Any,
    *,
    origin: str,
    public_id: int,
    author_account_id: int,
    actor_ids: list[int],
) -> tuple[list[str], list[str]]:
    """The public replies to the own object ``public_id`` that this server knows: (replies of the author of the object, replies of other actors).

    A note of this server is a reply while it is not deleted and its account is an actor now. A received post is a reply while its host is a permitted remote address that is not blocked.
    """
    target_iris = _object_target_iris(conn, client, origin=origin, public_id=public_id, author_account_id=author_account_id)
    own: list[str] = []
    others: list[str] = []
    # An opinion that the owner or the admin hid is not listed (Section 5.11 D5), also a reply of this server (RD30: it is an opinion as a post of another server).
    placeholders = ",".join("?" for _ in target_iris)
    hidden = {str(row[0]) for row in client.execute(f"SELECT opinion_iri FROM federation_opinions WHERE object_iri IN ({placeholders}) AND hidden_at IS NOT NULL", tuple(target_iris))}
    owner_dids: dict[int, str | None] = {}
    seen_notes: set[int] = set()
    for target_iri in target_iris:
        for note_id, account_id in notes_store.reply_notes(client, target_iri):
            if note_id in seen_notes or account_id not in actor_ids:
                continue
            seen_notes.add(note_id)
            if account_id not in owner_dids:
                try:
                    owner = accounts_store.AccountStore(conn).get(int(account_id))
                    owner_dids[account_id] = owner.portable_did
                except accounts_store.AccountNotFound:
                    owner_dids[account_id] = None
            note_obj = notes_store.get_note(client, note_id)
            note_iri = portable.object_portable_iri(origin, note_id, portable_did=owner_dids[account_id], portable_path=None if note_obj is None else note_obj.portable_path)
            if f"{origin}/ap/objects/{note_id}" in hidden or note_iri in hidden:
                continue
            (own if account_id == author_account_id else others).append(note_iri)
    # The posts of other servers: delivered (the timeline) and fetched (the opinions, phase E7a).
    remote_candidates: list[str] = []
    for target_iri in target_iris:
        fetched = [str(row[0]) for row in client.execute("SELECT opinion_iri FROM federation_opinions WHERE object_iri=? AND parent_iri=? AND kind='reply' AND hidden_at IS NULL ORDER BY COALESCE(published, fetched_at)", (target_iri, target_iri))]
        remote_candidates.extend(client_store.received_reply_iris(client, target_iri))
        remote_candidates.extend(fetched)
    for iri in dict.fromkeys(remote_candidates):
        host = _remote_host(iri, origin)
        if host is not None and iri not in hidden and federation_store.blocking_domain(conn, host) is None:
            others.append(iri)
    return own, others


def collection_internal_routes(
    *,
    origin: Callable[[], str],
    open_store: Callable[[], Any],
    open_client: Callable[[], Any],
    actor_account_ids: Callable[[Any], list[int]],
    open_writer: Callable[[], Any],
    ensure_portable_identity: Callable[[accounts_store.Account], accounts_store.Account] | None = None,
) -> list[BaseRoute]:
    """The routes of this module. The callables are the helpers of ``federation_internal_routes``; ``open_writer`` gives a connection that can write (the readers of a body)."""

    def _owner_account(store: accounts_store.AccountStore, account_id: int) -> accounts_store.Account:
        account = store.get(int(account_id))
        return ensure_portable_identity(account) if ensure_portable_identity is not None else account

    def object_collection(request: Request) -> Response:
        name = request.path_params["name"]
        if name not in object_collections.COLLECTION_NAMES:
            return _not_found()
        try:
            public_id = ids.parse_public_id(request.path_params["public_id"])
        except ValueError:
            return _not_found()
        query = request.query_params
        cursor = query.get("cursor")
        if set(query) - {"cursor"} or (cursor is not None and not (cursor.isascii() and cursor.isdigit() and len(cursor) <= _CURSOR_MAX_DIGITS)):
            return _error(400, "invalid_request")
        if cursor is not None and name != "replies":
            return _not_found()
        store = open_store()
        client = open_client()
        try:
            actor_ids = actor_account_ids(store)
            target = quoted_object(store.conn, client, public_id, actor_ids=actor_ids)
            if target is None:
                return _not_found()
            iri = f"{origin()}/ap/objects/{public_id}/{name}"
            if name == "plus-ones":
                # The +1 counts of a rendition object (phase E9a); a note has none.
                if federation_store.owning_object(store.conn, public_id) is None:
                    return _not_found()
                return _json(ObjectCollectionResponse(document=object_collections.plus_ones_collection(iri, plus_ones_store.counts(store.conn, public_id))))
            if name == "renditions":
                # Only a document object has the collection of its renditions (phase E4b).
                obj = federation_store.get_object(store.conn, public_id)
                if obj is None:
                    return _not_found()
                canonical = origin()
                owner = _owner_account(store, obj.account_id)
                doc_iri = portable.object_portable_iri(canonical, public_id, portable_did=owner.portable_did, portable_path=obj.portable_path)
                # A withdrawn object (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV7) offers no rendition: its collection, which its record names, has no item.
                items = [] if obj.withdrawn_at is not None else [doc_iri] + [portable.object_portable_iri(canonical, r.public_id, portable_did=owner.portable_did) for r in federation_store.rendition_objects_of(store.conn, public_id)]
                return _json(ObjectCollectionResponse(document=object_collections.renditions_collection(f"{doc_iri}/renditions", items)))
            if name != "replies":
                counts = client_store.count_object_reactions(client, [public_id])[public_id]
                return _json(StructuredObjectCollectionResponse(items=[], total=counts["like" if name == "likes" else "announce"], prev_cursor=None, next_cursor=None))
            own, others = known_replies(store.conn, client, origin=origin(), public_id=public_id, author_account_id=target[0], actor_ids=actor_ids)
        finally:
            client.close()
            store.conn.close()
        all_items = [*own, *others]
        page_size = object_collections.REPLIES_PAGE_SIZE
        if cursor is None:
            return _json(StructuredObjectCollectionResponse(items=all_items[:page_size], total=len(all_items), prev_cursor=None, next_cursor=str(page_size) if len(all_items) > page_size else None))
        offset = int(cursor)
        if offset < 0 or (offset > 0 and offset >= len(all_items)):
            return _not_found()
        page_items = all_items[offset : offset + page_size]
        prev_cursor = str(max(0, offset - page_size)) if offset > 0 else None
        next_cursor = str(offset + page_size) if offset + page_size < len(all_items) else None
        return _json(StructuredObjectCollectionResponse(items=page_items, total=len(all_items), prev_cursor=prev_cursor, next_cursor=next_cursor))

    def rendition_body(request: Request) -> Response:
        """``GET /objects/{public_id}/body?signer=...``: the body of a rendition for the server actor of another Claire server (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.5, KS1). ``signer`` is the actor whose HTTP signature the sidecar verified; each refusal is the same 404."""
        try:
            public_id = ids.parse_public_id(request.path_params["public_id"])
        except ValueError:
            return _not_found()
        query = request.query_params
        signer = query.get("signer")
        if set(query) - {"signer"} or (signer is not None and not 0 < len(signer) <= 2048):
            return _error(400, "invalid_request")
        canonical = origin()
        store = open_store()
        client = open_client()
        try:
            decision = knowledge_access.collection_access(store.conn, signer=signer, origin=canonical)
            if not decision.allowed:
                return _not_found()
            if quoted_object(store.conn, client, public_id, actor_ids=actor_account_ids(store)) is None:
                return _not_found()
            owning = federation_store.owning_object(store.conn, public_id)
            # The body of a withdrawn object is not offered (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV7).
            if owning is None or owning[0].withdrawn_at is not None:
                return _not_found()
            obj, rendition_object = owning
            owner = _owner_account(store, obj.account_id)
            rendition_path = obj.portable_path if rendition_object is None else None
            object_iri = portable.object_portable_iri(canonical, public_id, portable_did=owner.portable_did, portable_path=rendition_path)
            template = PRIMARY_RENDITION_TEMPLATE if rendition_object is None else rendition_object.template
            rendition = renditions_store.get_rendition(store.conn, obj.document_id, obj.kb_id, template)
            document = dbm.get_document_row(store.conn, obj.document_id, kb_id=obj.kb_id)
            source = rendition_body_text(document, rendition)
            if document is None or not source:
                return _not_found()
            compiled = (document["detail_html"] if rendition is None or rendition.primary else rendition.detail_html) or ""
            rend_lang = normalize_bcp47(rendition.language) if rendition is not None and rendition.language else None
            body_lang = rend_lang or _row_lang(document, "detail_lang") or _verified_text_language(source, _document_language(document))
            body_translations = published_translations.published_object_translations(store.conn, client, origin=canonical, public_id=public_id, part="body")
            manifest = [
                {
                    "type": "Translation",
                    "inLanguage": tr["language"],
                    "translator": [tr["translator_iri"]],
                    "sourceUpdated": tr["source_updated"],
                    "url": tr["url"],
                }
                for tr in body_translations
            ]
        finally:
            client.close()
            store.conn.close()
        # The reader goes to the exact delete list of the object (Section 5.4 rule 4).
        assert signer is not None
        writer = open_writer()
        try:
            federation_store.record_body_reader(writer, public_id, signer, now=time.time())
            writer.commit()
        finally:
            writer.close()
        body = object_collections.rendition_body_document(
            f"{object_iri}/body",
            object_iri,
            html=nh3.clean(compiled),
            source=source,
            body_hash=hashlib.sha256(source.encode("utf-8")).hexdigest(),
            language=body_lang,
            translations=manifest,
        )
        return _json(ObjectCollectionResponse(document=body))

    def rendition_body_translation(request: Request) -> Response:
        """``GET /objects/{public_id}/body/translations/{lang}?signer=...``: a stored translated rendition body for another Claire server (FNU6 Lane B, contract 1.41). Never translates on demand."""
        try:
            public_id = ids.parse_public_id(request.path_params["public_id"])
        except ValueError:
            return _not_found()
        raw_lang = str(request.path_params.get("lang", ""))
        if not _LANG_TAG_RE.fullmatch(raw_lang):
            return _not_found()
        query = request.query_params
        signer = query.get("signer")
        if set(query) - {"signer"} or (signer is not None and not 0 < len(signer) <= 2048):
            return _error(400, "invalid_request")
        canonical = origin()
        store = open_store()
        client = open_client()
        try:
            if not knowledge_access.collection_access(store.conn, signer=signer, origin=canonical).allowed:
                return _not_found()
            if quoted_object(store.conn, client, public_id, actor_ids=actor_account_ids(store)) is None:
                return _not_found()
            owning = federation_store.owning_object(store.conn, public_id)
            if owning is None or owning[0].withdrawn_at is not None:
                return _not_found()
            obj, rendition_object = owning
            owner = _owner_account(store, obj.account_id)
            rendition_path = obj.portable_path if rendition_object is None else None
            object_iri = portable.object_portable_iri(canonical, public_id, portable_did=owner.portable_did, portable_path=rendition_path)
            template = PRIMARY_RENDITION_TEMPLATE if rendition_object is None else rendition_object.template
            rendition = renditions_store.get_rendition(store.conn, obj.document_id, obj.kb_id, template)
            document = dbm.get_document_row(store.conn, obj.document_id, kb_id=obj.kb_id)
            source = rendition_body_text(document, rendition)
            if document is None or not source:
                return _not_found()
            found_tr = published_translations.published_body_translation(store.conn, client, origin=canonical, public_id=public_id, target_language=raw_lang)
            if found_tr is None:
                return _not_found()
            body_hash = hashlib.sha256(source.encode("utf-8")).hexdigest()
            doc = object_collections.rendition_body_translation_document(
                f"{object_iri}/body/translations/{found_tr['language']}",
                object_iri,
                language=str(found_tr["language"]),
                body_hash=body_hash,
                translator_iri=str(found_tr["translator_iri"]),
                source_updated=str(found_tr["source_updated"]),
                html=str(found_tr["content_html"]),
                name=found_tr["name"],
                summary=found_tr["summary"],
            )
            return _json(ObjectCollectionResponse(document=doc))
        finally:
            client.close()
            store.conn.close()

    def source_index(request: Request) -> Response:
        """``GET /sources/{source_key}?signer=...``: the source index of this server for the server actor of another Claire server (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.4 rule 3, KS1): an ``OrderedCollection`` of the published rendition objects (document objects and rendition objects) of the documents with this source key. A withdrawn object is not published and is not in the index. Each refusal is the same 404."""
        key = request.path_params["source_key"]
        query = request.query_params
        signer = query.get("signer")
        if set(query) - {"signer"} or (signer is not None and not 0 < len(signer) <= 2048):
            return _error(400, "invalid_request")
        if not _SOURCE_KEY_RE.fullmatch(key):
            return _not_found()
        canonical = origin()
        store = open_store()
        client = open_client()
        try:
            if not knowledge_access.collection_access(store.conn, signer=signer, origin=canonical).allowed:
                return _not_found()
            actor_ids = actor_account_ids(store)
            rows = store.conn.execute(
                "SELECT o.public_id, o.account_id, o.portable_path FROM federation_objects o JOIN documents d ON d.id = o.document_id AND d.kb_id = o.kb_id WHERE d.source_key=? AND o.withdrawn_at IS NULL ORDER BY o.published_at DESC LIMIT ?",
                (key, SOURCE_INDEX_DOCUMENTS_MAX),
            ).fetchall()
            items: list[str] = []
            owners: dict[int, accounts_store.Account] = {}
            for public_id, account_id, portable_path in rows:
                pid = int(public_id)
                if quoted_object(store.conn, client, pid, actor_ids=actor_ids) is None:
                    continue
                aid = int(account_id)
                if aid not in owners:
                    owners[aid] = _owner_account(store, aid)
                owner = owners[aid]
                items.append(portable.object_portable_iri(canonical, pid, portable_did=owner.portable_did, portable_path=None if portable_path is None else str(portable_path)))
                items += [portable.object_portable_iri(canonical, r.public_id, portable_did=owner.portable_did) for r in federation_store.rendition_objects_of(store.conn, pid)]
        finally:
            client.close()
            store.conn.close()
        return _json(ObjectCollectionResponse(document=object_collections.source_index(f"{canonical}/ap/sources/{key}", items)))

    return [
        Route("/objects/{public_id}/collections/{name}", object_collection, methods=["GET"]),
        Route("/objects/{public_id}/body", rendition_body, methods=["GET"]),
        Route("/objects/{public_id}/body/translations/{lang}", rendition_body_translation, methods=["GET"]),
        Route("/sources/{source_key}", source_index, methods=["GET"]),
    ]
