"""Interactions of a signed-in account with a post that a page shows by its address (USER_HOME_ACTIVITYPUB_DESIGN.md Section 5).

A page that shows an ActivityPub timeline (the User Home, and later stage 1 of ``/syndication``) knows a post by its object address, not by an item of the account. These routes connect the address to the federation client of the caller, so that the favourite, the boost, the quote, and the bookmark of Sections 25 and 26 of ``FEDERATION.md`` work on it. No route here makes an activity: the routes of the item do that, through the sidecar (owner decision RD30: an account of this server is a peer as an account of another server).

- ``POST /api/federation/posts/states`` with ``{"objects": [address, ...]}`` (100 at most): the state of the caller for each address. The answer is ``{"actor", "states"}``. ``actor`` tells if the caller is an actor (the favourite, the boost, and the quote need one). ``states`` has one entry for each address that is an item of the caller or an own object of the caller: ``item_id`` (or ``null``), ``favourited``, ``boosted``, ``starred``, and ``own``. The route makes no item.
- ``POST /api/federation/posts/item`` with ``{"object": address}``: the item of the caller for the address. An address without an item gets one when it is a public post of this server: a published document object or a rendition object of a public personal knowledge base, or a note that is not deleted, of an account that is an actor. The new item is not in the home stream (``in_timeline`` 0) and is read. The answer has the keys of one state. Refusal: 404 ``object_not_found``. The route needs no actor: a bookmark is private data of the account.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ...store import accounts as accounts_store
from ...store import db as dbm
from ...store import federation as federation_store
from ...store import federation_client as client_store
from ...store import federation_notes as notes_store
from ...store import permalinks
from ..principal import request_principal
from ..security import read_json_body
from .common import AccountsContext, json_error, not_found, open_client_db, open_db
from .console_federation_panels import actor_state

__all__ = ["POST_ITEM_PATH", "POST_STATES_PATH", "routes"]

POST_STATES_PATH = "/api/federation/posts/states"
POST_ITEM_PATH = "/api/federation/posts/item"
_NO_STORE = {"Cache-Control": "no-store"}
_MAX_IRI = 2048
_MAX_OBJECTS = 100


def routes(ctx: AccountsContext) -> list[Route]:
    origin = ctx.config.public_origin.rstrip("/")
    prefix = f"{origin}/ap/objects/"

    def _number(object_iri: str) -> int | None:
        number = object_iri[len(prefix):] if object_iri.startswith(prefix) else ""
        return int(number) if number.isascii() and number.isdigit() and len(number) <= 19 else None

    def _account(conn: Any, account_id: int) -> accounts_store.Account | None:
        try:
            return accounts_store.AccountStore(conn).get(account_id)
        except accounts_store.AccountNotFound:
            return None

    def _author(account: accounts_store.Account) -> dict[str, Any]:
        return {"iri": f"{origin}/ap/actors/{account.public_id}", "name": account.display_name or None, "handle": f"@{account.username}@{ctx.config.expected_authority}"}

    def _local_owner(conn: Any, client: Any, number: int) -> int | None:
        """The account that owns the object of a number of this server: a published object, or a note that is not deleted."""
        owning = federation_store.owning_object(conn, number)
        if owning is not None:
            return int(owning[0].account_id)
        note = notes_store.get_note(client, number)
        return None if note is None or note.deleted_at is not None else int(note.account_id)

    def _local_post(conn: Any, client: Any, number: int, object_iri: str) -> dict[str, Any] | None:
        """The normal form of a public post of this server for ``upsert_timeline_item``, or ``None`` when the number is not a public post now."""
        owning = federation_store.owning_object(conn, number)
        if owning is not None:
            from ..federation_routes import _published_object_content

            obj, rendition = owning
            author = _account(conn, obj.account_id)
            if author is None or actor_state(author) != "active":
                return None
            document = conn.execute("SELECT d.title FROM knowledge_bases k JOIN documents d ON d.kb_id=k.id WHERE k.id=? AND k.is_public=1 AND d.id=? AND COALESCE(d.hidden, 0)=0", (obj.kb_id, obj.document_id)).fetchone()
            if document is None:
                return None
            token = permalinks.token_of(conn, "document", obj.document_id)
            url = None if token is None else permalinks.permalink_url(origin, token) + ("" if rendition is None else f"/renditions/{rendition.template}")
            title = str(document[0] or "")
            published_at = obj.published_at if rendition is None else rendition.created_at
            updated_at = obj.updated_at if rendition is None else rendition.updated_at
            content_html = _published_object_content(dbm.latest_extraction_summary(conn, obj.document_id, kb_id=obj.kb_id), title, url)
            return {"object_iri": object_iri, "url": url, "type": "Article", "author": _author(author), "name": title, "summary": None, "sensitive": False, "content_html": content_html, "language": None, "attachments": [], "context": None, "in_reply_to": None, "quote": None, "published_at": published_at, "updated_at": updated_at}
        note = notes_store.get_note(client, number)
        if note is None or note.deleted_at is not None:
            return None
        author = _account(conn, note.account_id)
        if author is None or actor_state(author) != "active":
            return None
        return notes_store.note_timeline_item(note, object_iri=object_iri, author=_author(author), context_iri=None)

    def _state(row: Any, own_actor: str) -> dict[str, Any]:
        return {"item_id": str(row[1]), "favourited": bool(row[2]), "boosted": bool(row[3]), "starred": bool(row[4]), "own": str(row[5]) == own_actor}

    _STATE_COLUMNS = "object_iri, id, favourited, boosted, starred, author_iri"

    async def states_post(request: Request) -> Response:
        principal = request_principal(request)
        if principal.scope != "owner" or principal.account_id is None:
            return not_found()
        account_id = principal.account_id
        body = await read_json_body(request)
        objects = body.get("objects") if isinstance(body, dict) else None
        if not isinstance(body, dict) or set(body) != {"objects"} or not isinstance(objects, list) or len(objects) > _MAX_OBJECTS or any(not isinstance(iri, str) or not iri or len(iri) > _MAX_IRI for iri in objects):
            return json_error(400, "invalid_request")
        iris = list(dict.fromkeys(objects))

        def _execute() -> dict[str, Any] | None:
            conn = open_db(ctx)
            client = open_client_db(ctx)
            try:
                account = _account(conn, account_id)
                if account is None:
                    return None
                own_actor = f"{origin}/ap/actors/{account.public_id}"
                states: dict[str, dict[str, Any]] = {}
                if iris:
                    for row in client.execute(f"SELECT {_STATE_COLUMNS} FROM federation_timeline_items WHERE account_id=? AND object_iri IN ({', '.join('?' for _ in iris)})", (account_id, *iris)).fetchall():
                        states[str(row[0])] = _state(row, own_actor)
                # An own object without an item: the page shows no favourite, boost, and quote control for it.
                for iri in iris:
                    number = None if iri in states else _number(iri)
                    if number is not None and _local_owner(conn, client, number) == account_id:
                        states[iri] = {"item_id": None, "favourited": False, "boosted": False, "starred": False, "own": True}
                return {"actor": actor_state(account) == "active", "states": states}
            finally:
                client.close()
                conn.close()

        payload = await asyncio.to_thread(_execute)
        return not_found() if payload is None else JSONResponse(payload, headers=_NO_STORE)

    async def item_post(request: Request) -> Response:
        principal = request_principal(request)
        if principal.scope != "owner" or principal.account_id is None:
            return not_found()
        account_id = principal.account_id
        body = await read_json_body(request)
        if not isinstance(body, dict) or set(body) != {"object"} or not isinstance(body.get("object"), str) or not body["object"] or len(body["object"]) > _MAX_IRI:
            return json_error(400, "invalid_request")
        object_iri = str(body["object"])

        def _execute() -> tuple[int, dict[str, Any]] | None:
            conn = open_db(ctx)
            client = open_client_db(ctx)
            try:
                account = _account(conn, account_id)
                if account is None:
                    return None
                own_actor = f"{origin}/ap/actors/{account.public_id}"
                query = f"SELECT {_STATE_COLUMNS} FROM federation_timeline_items WHERE account_id=? AND object_iri=?"
                row = client.execute(query, (account_id, object_iri)).fetchone()
                if row is None:
                    number = _number(object_iri)
                    post = None if number is None else _local_post(conn, client, number, object_iri)
                    if post is None:
                        return 404, {"error": "object_not_found"}
                    client_store.upsert_timeline_item(client, account_id=account_id, item=post, announced_by=None, in_timeline=False, now=time.time())
                    # The caller reads the post on the page that asks for the item.
                    client.execute("UPDATE federation_timeline_items SET unread=0 WHERE account_id=? AND object_iri=?", (account_id, object_iri))
                    row = client.execute(query, (account_id, object_iri)).fetchone()
                    client.commit()
                return 200, _state(row, own_actor)
            finally:
                client.close()
                conn.close()

        result = await asyncio.to_thread(_execute)
        return not_found() if result is None else JSONResponse(result[1], status_code=result[0], headers=_NO_STORE)

    return [Route(POST_STATES_PATH, states_post, methods=["POST"]), Route(POST_ITEM_PATH, item_post, methods=["POST"])]
