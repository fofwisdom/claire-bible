"""Fediverse lookup of a signed-in account (``FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`` unit ``FNU1a``; ``FEDERATION.md`` Section 30).

The account gives a handle (``@name@host``, ``name@host``, ``acct:name@host``) or an ``https`` address. The Fedify sidecar reads it with ``ctx.lookupObject`` and the key of the account, and this module makes the answer for the page:

- ``POST /api/federation/lookup`` with ``{"target": text}``.
- An actor: ``{"kind": "actor", "actor", "self", "following"}``. Nothing is stored. ``following`` is the follow of the caller for that actor (``id``, ``state``), or ``None``.
- A public post: ``{"kind": "post", "item_id", ...}``. The post becomes an item of the caller outside the home stream (``in_timeline`` 0, read), as an address of ``POST /api/federation/posts/item`` does. Each interaction of an item works on it.
- Refusals: 400 ``invalid_request``, 400 ``invalid_target``, 400 ``blocked_domain``, 404 ``not_found``, 404 ``not_public``, 404 ``unsupported_type``, 404 ``too_large``, 404 ``limited_domain``, 409 ``not_actor``, 409 ``server_unavailable``, 429 ``rate_limited``, 503 ``lookup_unavailable``.

This server has no search index of other servers: the function is a lookup of one address, not a search by words. A target on this server takes the same path (the loopback of the sidecar, RD30).
"""

from __future__ import annotations

import asyncio
import threading
import time
import urllib.parse
from collections import deque
from typing import Any, Literal, Sequence

from pydantic import Field, ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ...federation import moderation, portable
from ...store import accounts as accounts_store
from ...store import federation as federation_store
from ...store import federation_actors as actors_store
from ...store import federation_blocks as blocks_store
from ...store import federation_client as client_store
from ...store import federation_notes as notes_store
from ...store import federation_polls as polls_store
from .. import federation_internal
from .. import federation_routes
from .. import usercontent
from ..federation_routes import TimelineObject
from ..principal import request_principal
from ..security import read_json_body
from .common import AccountsContext, json_error, not_found, open_client_db, open_db
from .console_federation_panels import actor_state

__all__ = ["LOOKUP_API_PATH", "SIDECAR_LOOKUP_PATH", "LookupActor", "LookupAnswer", "LookupUnavailable", "fetch_lookup", "routes"]

LOOKUP_API_PATH = "/api/federation/lookup"
SIDECAR_LOOKUP_PATH = "/internal/lookup"
# The sidecar uses 10 seconds for the lookup and 4 seconds for the three collection totals of an actor.
LOOKUP_TIMEOUT_SECONDS = 20.0
MAX_TARGET_LENGTH = 2048
MAX_ANSWER_BYTES = 1024 * 1024
# An answer of the sidecar stays in the memory of the process for this time, for one account and one target. The page of /syndication asks again for the target that the command palette showed.
CACHE_SECONDS = 300.0
_CACHE_MAX = 256
# The largest number of lookups of one account that go to the sidecar in RATE_WINDOW_SECONDS. An answer from the memory does not count.
RATE_LIMIT = 30
RATE_WINDOW_SECONDS = 60.0
SUMMARY_TEXT_LIMIT = 1000
POST_TEXT_LIMIT = 300
_NO_STORE = {"Cache-Control": "no-store"}
_NONE_STATUS: dict[str, int] = {"not_found": 404, "not_public": 404, "unsupported_type": 404, "too_large": 404, "blocked_domain": 400, "server_unavailable": 409}

LookupReason = Literal["not_found", "blocked_domain", "server_unavailable", "not_public", "unsupported_type", "too_large"]


class LookupActorField(federation_routes._Sealed):
    """One PropertyValue field of a looked-up actor."""

    name: str = Field(max_length=256)
    value_html: str = Field(max_length=4096)


class LookupActor(federation_routes._Sealed):
    """The profile of an actor that the sidecar read. ``handle`` is ``@preferredUsername@host of the actor ID``, without a WebFinger check. ``summary_html`` is the raw HTML of the remote server. The three counts are the ``totalItems`` of the collections, or ``None`` when a collection gave no total."""

    iri: str = Field(min_length=1, max_length=2048)
    type: Literal["Person", "Group", "Service", "Application", "Organization"]
    name: str | None = Field(max_length=512)
    handle: str | None = Field(max_length=512)
    url: str | None = Field(min_length=1, max_length=2048)
    summary_html: str | None = Field(max_length=16384)
    locked: bool
    followers: int | None = Field(ge=0)
    following: int | None = Field(ge=0)
    posts: int | None = Field(ge=0)
    icon: str | None = Field(min_length=1, max_length=2048)
    image: str | None = Field(min_length=1, max_length=2048)
    fields: list[LookupActorField] = Field(max_length=4)
    indexable: bool


class LookupAnswer(federation_routes._Sealed):
    """The answer of ``GET /internal/lookup`` of the sidecar. Exactly one of ``actor`` (result ``actor``), ``object`` (result ``object``), and ``reason`` (result ``none``) has a value."""

    result: Literal["actor", "object", "none"]
    reason: LookupReason | None
    actor: LookupActor | None
    object: TimelineObject | None


class LookupUnavailable(Exception):
    """The sidecar gave no usable answer. ``code``: ``lookup_unavailable`` or ``invalid_target``."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def fetch_lookup(target: str, actor_public_id: str, *, sidecar_url: str, service_key: bytes, skip_counts: bool = False, now: float | None = None) -> LookupAnswer:
    """Ask the Fedify sidecar for one lookup (``ctx.lookupObject`` with the key of the actor) over the HMAC-signed ``GET /internal/lookup``. Raises ``LookupUnavailable``. The sidecar decides if the text is a target (status 400: ``invalid_target``)."""
    path = f"{SIDECAR_LOOKUP_PATH}?target={urllib.parse.quote(target, safe='')}&actor={urllib.parse.quote(actor_public_id, safe='')}"
    if skip_counts:
        path += "&skip_counts=1"
    try:
        status, body = federation_internal.sidecar_get(path, sidecar_url=sidecar_url, service_key=service_key, timeout=LOOKUP_TIMEOUT_SECONDS, max_bytes=MAX_ANSWER_BYTES, now=now)
    except federation_internal.SidecarUnavailable as exc:
        raise LookupUnavailable("lookup_unavailable") from exc
    if status != 200:
        raise LookupUnavailable("invalid_target" if status == 400 else "lookup_unavailable")
    try:
        answer = LookupAnswer.model_validate_json(body)
    except ValidationError as exc:
        raise LookupUnavailable("lookup_unavailable") from exc
    if (answer.result == "actor") != (answer.actor is not None) or (answer.result == "object") != (answer.object is not None) or (answer.result == "none") != (answer.reason is not None):
        raise LookupUnavailable("lookup_unavailable")
    return answer


class _Memory:
    """The answers of the sidecar and the times of the requests of each account, in the memory of the process."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._answers: dict[tuple[int, str], tuple[float, LookupAnswer]] = {}
        self._requests: dict[int, deque[float]] = {}

    def answer(self, key: tuple[int, str], now: float) -> LookupAnswer | None:
        with self._lock:
            cached = self._answers.get(key)
            return cached[1] if cached is not None and now - cached[0] < CACHE_SECONDS else None

    def keep(self, key: tuple[int, str], answer: LookupAnswer, now: float) -> None:
        with self._lock:
            if len(self._answers) >= _CACHE_MAX:
                self._answers.clear()
            self._answers[key] = (now, answer)

    def permit(self, account_id: int, now: float) -> bool:
        """Record one request of the account. ``False`` when the account is at the limit."""
        with self._lock:
            times = self._requests.setdefault(account_id, deque())
            while times and now - times[0] >= RATE_WINDOW_SECONDS:
                times.popleft()
            if len(times) >= RATE_LIMIT:
                return False
            times.append(now)
            return True


def routes(ctx: AccountsContext) -> list[Route]:
    origin = ctx.config.public_origin.rstrip("/")
    memory = _Memory()

    def _proxy_urls(account_id: int, items: Sequence[tuple[str, str | None]]) -> dict[str, str | None]:
        local_prefix = f"{origin}/media/federation/"
        remote_atts = [{"url": u, "media_type": mt} for u, mt in items if u and not u.startswith(local_prefix)]
        roles = ctx.config.host_roles
        media_base = "" if roles is None else (roles.origin("media") or "")
        fn = usercontent.remote_media_urls(ctx.db_file, account_id=account_id, content_html="", attachments=remote_atts, media_base=media_base, secret_service=getattr(ctx.settings, "secret_service", None)) if remote_atts else (lambda _u: None)
        return {u: (u if u.startswith(local_prefix) else fn(u)) for u, _mt in items if u}

    def _actor_view(account_id: int, actor: LookupActor) -> dict[str, Any]:
        media_items = [(u, "image/*") for u in (actor.icon, actor.image) if u]
        proxied = _proxy_urls(account_id, media_items) if media_items else {}
        fields_out: list[dict[str, Any]] = []
        for entry in actor.fields[:4]:
            links = usercontent.extract_external_links(entry.value_html or "")
            fields_out.append({"name": entry.name[:128], "value": usercontent.remote_item_text(entry.value_html or "", 512), "url": links[0]["url"] if links else None})
        return {
            "iri": actor.iri,
            "type": actor.type,
            "name": actor.name,
            "handle": actor.handle,
            "url": actor.url,
            # Plain text: the tags are removed on the server, as for the text of an item.
            "summary": usercontent.remote_item_text(actor.summary_html or "", SUMMARY_TEXT_LIMIT),
            "locked": actor.locked,
            "followers": actor.followers,
            "following": actor.following,
            "posts": actor.posts,
            "icon": None if not actor.icon else proxied.get(actor.icon),
            "image": None if not actor.image else proxied.get(actor.image),
            "fields": fields_out,
            "indexable": bool(actor.indexable),
        }

    def _actor_answer(client: Any, account: accounts_store.Account, target: str, actor: LookupActor) -> tuple[int, dict[str, Any]]:
        following = client_store.following_of_actor(client, account.id, actor.iri, requests=tuple(dict.fromkeys(text for text in (target, actor.iri, actor.handle) if text)))
        return 200, {
            "kind": "actor",
            "actor": _actor_view(account.id, actor),
            "self": actor.iri == f"{origin}/ap/actors/{account.public_id}",
            "following": None if following is None else {"id": str(following.id), "state": following.state},
        }

    def _post_answer(conn: Any, client: Any, account: accounts_store.Account, obj: TimelineObject) -> tuple[int, dict[str, Any]]:
        def note_owner(public_id: int | None) -> int | None:
            note = None if public_id is None else notes_store.get_note(client, public_id)
            return None if note is None or note.deleted_at is not None else note.account_id

        refusal = federation_routes.object_refusal(conn, origin, obj, note_owner=note_owner)
        if refusal is not None:
            return (400, {"error": "blocked_domain"}) if refusal == "blocked_domain" else (404, {"error": "too_large" if refusal == "too_large" else "not_found"})
        query = "SELECT id FROM federation_timeline_items WHERE account_id=? AND object_iri=?"
        row = client.execute(query, (account.id, obj.object_iri)).fetchone()
        created = row is None
        if row is None:
            # The severity ``limit``: a post of an author that the account does not follow does not show (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 8.3). An item that the account has already stays.
            if moderation.limit_hides(conn, client, account_id=account.id, author_iri=obj.author.iri):
                return 404, {"error": "limited_domain"}
            client_store.upsert_timeline_item(client, account_id=account.id, item=obj.model_dump(mode="json"), announced_by=None, in_timeline=False, now=time.time())
            if portable.local_actor_public_id(conn, origin, obj.author.iri) is None:
                actors_store.upsert_remote_actor(
                    client,
                    obj.author.iri,
                    handle=obj.author.handle,
                    name=obj.author.name,
                    actor_type=obj.author.type,
                    url=obj.author.url,
                    icon_url=obj.author.icon,
                    locked=obj.author.locked,
                    full_fetch=False,
                    now=time.time(),
                )
            # The caller reads the post in the view that opens it.
            client.execute("UPDATE federation_timeline_items SET unread=0 WHERE account_id=? AND object_iri=?", (account.id, obj.object_iri))
            row = client.execute(query, (account.id, obj.object_iri)).fetchone()
            client.commit()
        warned = obj.sensitive or (bool(obj.summary) and obj.type != "Article")
        att_items: list[tuple[str, str | None]] = []
        for att in obj.attachments:
            if att.url:
                att_items.append((att.url, att.media_type))
            if att.poster_url:
                att_items.append((att.poster_url, "image/jpeg"))
        proxied_media = _proxy_urls(account.id, att_items) if att_items else {}
        media_list = [
            {
                "kind": att.kind,
                "url": proxied_media.get(att.url),
                "poster_url": None if not att.poster_url else proxied_media.get(att.poster_url),
                "duration": att.duration,
                "media_type": att.media_type,
                "name": att.name,
                "width": att.width,
                "height": att.height,
                "blurhash": att.blurhash,
            }
            for att in obj.attachments
        ]
        own_actor_iri = f"{origin}/ap/actors/{account.public_id}"
        own_votes = polls_store.own_votes_map(client, account.id, [obj.object_iri], own_actor_iri).get(obj.object_iri, []) if obj.poll is not None else []
        poll_view = None if obj.poll is None else polls_store.normalize_poll_view(obj.poll.model_dump(mode="json"), own_votes=own_votes)
        return 200, {
            "kind": "post",
            "item_id": str(row[0]),
            "created": created,
            "object_iri": obj.object_iri,
            "url": obj.url,
            "type": obj.type,
            "author": obj.author.model_dump(mode="json"),
            "name": obj.name,
            "summary": obj.summary,
            "sensitive": obj.sensitive,
            # A post with a content warning gives no text (FEDERATION_REMOTE_READING_DESIGN.md Section 8 rule 4).
            "text": "" if warned else usercontent.remote_item_text(obj.content_html, POST_TEXT_LIMIT),
            "media": media_list,
            "poll": poll_view,
        }

    async def lookup_post(request: Request) -> Response:
        # Same-origin rule for a cookie request: ``AuthenticationMiddleware``.
        principal = request_principal(request)
        if principal.scope != "owner" or principal.account_id is None:
            return not_found()
        account_id = principal.account_id
        body = await read_json_body(request)
        if not isinstance(body, dict) or set(body) != {"target"} or not isinstance(body.get("target"), str) or not body["target"].strip() or len(body["target"]) > MAX_TARGET_LENGTH:
            return json_error(400, "invalid_request", fields=["target"])
        target = body["target"].strip()
        # The host for the rules of this server, as for a follow. The sidecar decides the other parts of the form.
        host = federation_store.address_host(target)
        if host is None:
            return json_error(400, "invalid_target", detail="Give a handle (@name@host) or an https address")

        def _execute() -> tuple[int, dict[str, Any]] | None:
            conn = open_db(ctx)
            try:
                try:
                    account = accounts_store.AccountStore(conn).get(account_id)
                except accounts_store.AccountNotFound:
                    return None
                # The fetches have the signature of the actor of the account: only an account that is an actor can look up.
                if actor_state(account) != "active":
                    return 409, {"error": "not_actor"}
                if federation_store.blocking_domain(conn, host) is not None:
                    return 400, {"error": "blocked_domain"}
                client = open_client_db(ctx)
                try:
                    if blocks_store.is_target_blocked(client, account_id, target):
                        return 403, {"error": "blocked_actor"}
                finally:
                    client.close()
                key = (account_id, target)
                now = time.time()
                answer = memory.answer(key, now)
                if answer is None:
                    sidecar = federation_internal.sidecar_endpoint(ctx.data_dir if ctx.data_dir is not None else ctx.db_file.parent)
                    if sidecar is None:
                        return 503, {"error": "lookup_unavailable"}
                    if not memory.permit(account_id, now):
                        return 429, {"error": "rate_limited"}
                    try:
                        answer = fetch_lookup(target, str(account.public_id), sidecar_url=sidecar[0], service_key=sidecar[1])
                    except LookupUnavailable as exc:
                        return (400 if exc.code == "invalid_target" else 503), {"error": exc.code}
                    # An answer without a result can change soon (a new post, a repaired server): only a result stays in the memory.
                    if answer.result != "none":
                        memory.keep(key, answer, now)
                if answer.reason is not None:
                    return _NONE_STATUS[answer.reason], {"error": answer.reason}
                # The rules of this server apply to the addresses that the remote server gave, not only to the target.
                hosts = [federation_store.iri_host(answer.actor.iri)] if answer.actor is not None else []
                if any(found is None for found in hosts):
                    return 404, {"error": "not_found"}
                if any(federation_store.blocking_domain(conn, found) is not None for found in hosts if found is not None):
                    return 400, {"error": "blocked_domain"}
                client = open_client_db(ctx)
                try:
                    if answer.actor is not None:
                        resolved_actor_iri = answer.actor.iri
                    else:
                        assert answer.object is not None
                        resolved_actor_iri = answer.object.author.iri
                    if blocks_store.is_actor_blocked(client, account_id, resolved_actor_iri):
                        return 403, {"error": "blocked_actor"}
                    if answer.actor is not None:
                        if portable.local_actor_public_id(conn, origin, answer.actor.iri) is None:
                            stored_fields = []
                            for entry in answer.actor.fields[:4]:
                                links = usercontent.extract_external_links(entry.value_html or "")
                                stored_fields.append(
                                    {
                                        "name": entry.name[:128],
                                        "value": usercontent.remote_item_text(entry.value_html or "", 512),
                                        "value_html": entry.value_html or "",
                                        "url": links[0]["url"] if links else None,
                                    }
                                )
                            actors_store.upsert_remote_actor(
                                client,
                                answer.actor.iri,
                                handle=answer.actor.handle,
                                name=answer.actor.name,
                                actor_type=answer.actor.type,
                                url=answer.actor.url,
                                icon_url=answer.actor.icon,
                                image_url=answer.actor.image,
                                summary_html=answer.actor.summary_html,
                                fields=stored_fields,
                                locked=answer.actor.locked,
                                indexable=answer.actor.indexable,
                                full_fetch=True,
                                now=now,
                            )
                            client.commit()
                        return _actor_answer(client, account, target, answer.actor)
                    assert answer.object is not None
                    return _post_answer(conn, client, account, answer.object)
                finally:
                    client.close()
            finally:
                conn.close()

        result = await asyncio.to_thread(_execute)
        if result is None:
            return not_found()
        headers = dict(_NO_STORE)
        if result[0] == 429:
            headers["Retry-After"] = str(int(RATE_WINDOW_SECONDS))
        return JSONResponse(result[1], status_code=result[0], headers=headers)

    return [Route(LOOKUP_API_PATH, lookup_post, methods=["POST"])]
