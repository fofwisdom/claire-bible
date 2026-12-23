"""Federation routes of the public listener (Fedify sidecar design Sections 8.3 item 6, 9.2, 11, and 12, units FP1-6, FP2-4, and FP3-1).

Admin routes. Other principals get the same 404 as for the other admin routes.

- ``GET /api/admin/federation``: the switch state, the server mode, the readiness checks GF1 to GF7, and the last sidecar heartbeat.
- ``POST /api/admin/federation``: set the switch. The change to ``on`` requires that all readiness checks pass. The change to ``off`` has no readiness condition.
- ``GET /admin/federation``: the console section.

Account routes, for the owner of the account, in both server modes.

- ``GET /api/federation/status``: handle, actor ID, actor state, and follower count of the account of the caller.
- ``GET /api/federation/followers``: one cursor page of the followers of the account of the caller.
- ``DELETE /api/federation/followers``: remove one follower of the account of the caller. The route deletes the row only. ``Reject(Follow)`` needs the outbox of phase FP3.

Publishing routes, for a credential of the account with the scope `owner` or `write`, in both server modes (design Sections 8.3 item 4, 9.1 to 9.3).

- ``POST /api/federation/publish``: publish one document of a public theme, or publish it again. The object row and the outbox task are in one transaction.
- ``POST /api/federation/withdraw``: withdraw one published object (발행 취소, PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV7). The object stays; the mark ``withdrawn_at`` and the ``update`` task are in one transaction. A removal with a tombstone and a ``Delete`` (a retract) is only for the privacy triggers and has no route.

The account of each task is the account of the caller, and the theme must be of that account. No route has a default account, and the admin cannot publish for a member (K5).

Federation client routes, for the owner of the account, in both server modes (FEDERATION_REMOTE_READING_DESIGN.md Sections 5.3 and 8, unit FP4-5).

- ``GET /api/federation/timeline``: one cursor page of the timeline of the caller, with the counts of the stage bar. The list has plain text only, no remote HTML. A reply has ``reply_to``: the author and the first plain text of its parent when the caller has an item of the parent.
- ``GET /api/federation/timeline/{item_id}``: one item with its thread, the render URL of each body, and the body paragraphs (``segments``) of each entry for the thread view.
- ``PATCH /api/federation/timeline/{item_id}``: ``unread`` and ``starred``.
- ``POST /api/federation/timeline/{item_id}/context``: ask for a fetch of the thread of an item from the remote server (Section 6.5 rule 4, unit FP4-6).
- ``GET /api/federation/objects``: one cursor page of the published documents of the caller (stage 3 of the stage bar).
- ``GET /render/remote/{item_id}``: the body of an item on the app origin, only when the server has no ``usercontent`` host (Section 8 rule 5).

``POST /api/federation/timeline/{item_id}/ingest`` is in ``server``, because it uses the ingest service of a theme.

The console section ``/account/federation`` is in ``console``.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, cast

from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ...core import ids
from ...accounts import connections, federation_readiness
from ...extract.rendition_templates import PRIMARY_RENDITION_TEMPLATE
from ...federation import moderation as federation_moderation
from ...federation import notes as note_text
from ...federation import portable
from ...federation.lead_mentions import split_lead_mentions
from ...federation.opinions import text_segments
from ...store import accounts as accounts_store
from ...store import auth_db
from ...store import db as dbm
from ...store import federation as federation_store
from ...store import federation_actors as actors_store
from ...store import federation_client as federation_client_store
from ...store import federation_lists as federation_lists_store
from ...store import federation_opinions as federation_opinions_store
from ...store import federation_polls as polls_store
from ...store import federation_quotes as federation_quotes_store
from ...store import plus_ones as plus_ones_store
from ...store import feeds as feeds_store
from .. import federation_internal
from .. import federation_routes
from .. import usercontent
from ..collections import parse_collection_query
from ..principal import Principal, request_principal
from ..security import read_json_body, resolve_optional_session_principal
from .admin import is_admin
from .common import AccountsContext, json_error, not_found, open_auth_db, open_client_db, open_db, require_recent_auth, same_origin
from .console import ADMIN_SPEC_BY_SLUG, _render_console_section
from . import federation_notes
from .console_federation_panels import account_federation_status, actor_state, admin_federation_body

ADMIN_FEDERATION_API_PATH = "/api/admin/federation"
ADMIN_FEDERATION_PATH = "/admin/federation"
FEDERATION_STATUS_API_PATH = "/api/federation/status"
FEDERATION_FOLLOWERS_API_PATH = "/api/federation/followers"
FEDERATION_PUBLISH_API_PATH = "/api/federation/publish"
# PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV1: what a publish sends, for the publish view of /syndication.
FEDERATION_PUBLISH_PREVIEW_API_PATH = "/api/federation/publish-preview"
FEDERATION_WITHDRAW_API_PATH = "/api/federation/withdraw"
# FP4-2 (FEDERATION_REMOTE_READING_DESIGN.md Section 10): the reading settings of the server. The retention of received posts is a right of the server admin only (owner decision 2026-11-18): an account has no retention value.
ADMIN_FEDERATION_READING_API_PATH = "/api/admin/federation/reading"
# FP4-3 (FEDERATION_REMOTE_READING_DESIGN.md Sections 5.1 and 5.3): follows of the own account.
FEDERATION_FOLLOWING_API_PATH = "/api/federation/following"
FOLLOWING_PAGE_MAX = 80
# FP4-5 (FEDERATION_REMOTE_READING_DESIGN.md Sections 5.3 and 8): the timeline of the own account.
FEDERATION_TIMELINE_API_PATH = "/api/federation/timeline"
FEDERATION_OBJECTS_API_PATH = "/api/federation/objects"
REMOTE_RENDER_PATH = "/render/remote"
# FP4-7 (Section 9.1): the media proxy on the app origin, for a server without a media host.
REMOTE_MEDIA_PATH = "/media/remote"
TIMELINE_PAGE_MAX = 80
TIMELINE_FILTERS = ("unread", "starred", "mention")
READING_AUDIT_ACTION = "federation.reading.update"
DOCUMENT_ID_MAX_LENGTH = 200
ACTOR_IRI_MAX_LENGTH = 2048

_NO_STORE = {"Cache-Control": "no-store"}
# The keys of the heartbeat in the admin status view. ``diagnostics`` (contract 1.26: the delivery journal and the inbound records, up to some hundred KiB) is not in the view: the Support Bundle reads it.
_HEARTBEAT_KEYS = ("received_at", "contract_version", "sidecar_version", "queue_depth", "marker", "public_host", "self_check", "knowledge_self_check", "loops", "traffic")


def _heartbeat_view(data_dir: Any) -> dict[str, Any] | None:
    """Return the known fields of the last heartbeat record, or ``None`` when there is no record."""
    record = federation_routes.read_heartbeat(data_dir)
    if record is None:
        return None
    return {key: record.get(key) for key in _HEARTBEAT_KEYS}


def _is_account_owner(principal: Principal) -> bool:
    return principal.scope == "owner" and principal.account_id is not None


def serialize_timeline_items(
    ctx: AccountsContext,
    conn: Any,
    client: Any,
    account_id: int,
    items: list[Any],
    *,
    detail: bool = False,
) -> list[dict[str, Any]]:
    """Serialize ``TimelineItem`` rows into the canonical BFF timeline item view."""
    if not items:
        return []
    roles = ctx.config.host_roles
    media_origin = (None if roles is None else roles.origin("media")) or ""
    usercontent_origin = None if roles is None else roles.origin("usercontent")
    origin = ctx.config.public_origin.rstrip("/")
    local_prefix = f"{origin}/media/federation/"

    def _media_views(item_account_id: int, attachments: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not attachments:
            return []
        remote_atts: list[dict[str, Any]] = []
        for att in attachments:
            if not isinstance(att, dict):
                continue
            raw_url = att.get("url")
            if isinstance(raw_url, str) and raw_url and not raw_url.startswith(local_prefix):
                remote_atts.append(att)
            raw_poster = att.get("poster_url")
            if isinstance(raw_poster, str) and raw_poster and not raw_poster.startswith(local_prefix):
                remote_atts.append({"url": raw_poster, "media_type": "image/jpeg"})
        media_url = usercontent.remote_media_urls(ctx.db_file, account_id=item_account_id, content_html="", attachments=remote_atts, media_base=media_origin, secret_service=getattr(ctx.settings, "secret_service", None)) if remote_atts else (lambda _u: None)
        out: list[dict[str, Any]] = []
        for att in attachments:
            if not isinstance(att, dict):
                continue
            raw_url = att.get("url")
            if not isinstance(raw_url, str) or not raw_url:
                continue
            raw_poster = att.get("poster_url")
            poster_url = None if not isinstance(raw_poster, str) or not raw_poster else (raw_poster if raw_poster.startswith(local_prefix) else media_url(raw_poster))
            media_type = str(att.get("media_type") or "")
            kind = att.get("kind") or ("video" if media_type.startswith("video/") else "audio" if media_type.startswith("audio/") else "image")
            out.append({
                "kind": kind,
                "url": raw_url if raw_url.startswith(local_prefix) else media_url(raw_url),
                "poster_url": poster_url,
                "duration": att.get("duration"),
                "media_type": att.get("media_type"),
                "name": att.get("name"),
                "width": att.get("width"),
                "height": att.get("height"),
                "blurhash": att.get("blurhash"),
            })
        return out

    kb_labels: dict[str, str] = {}
    kb_iris = sorted({item.target_kb_iri for item in items if getattr(item, "target_kb_iri", None)})
    if kb_iris:
        kb_prefix = f"{origin}/ap/kb/"
        local_nums: dict[int, str] = {}
        remote_iris: list[str] = []
        for iri in kb_iris:
            if iri.startswith(kb_prefix):
                tail = iri[len(kb_prefix) :].rstrip("/")
                if tail.isascii() and tail.isdigit():
                    local_nums[int(tail)] = iri
                    continue
            remote_iris.append(iri)
        if local_nums:
            marks = ",".join("?" for _ in local_nums)
            for num, label in conn.execute(f"SELECT number, label FROM knowledge_bases WHERE is_personal=0 AND number IN ({marks})", tuple(local_nums)).fetchall():
                if int(num) in local_nums:
                    kb_labels[local_nums[int(num)]] = str(label)
        if remote_iris:
            marks = ",".join("?" for _ in remote_iris)
            for iri, label in conn.execute(f"SELECT iri, label FROM kf_remote_knowledge_bases WHERE iri IN ({marks})", tuple(remote_iris)).fetchall():
                if label:
                    kb_labels[str(iri)] = str(label)

    extras = federation_notes.item_extras(client, account_id, [item.id for item in items], origin=ctx.config.public_origin)
    parents = federation_client_store.items_by_object_iris(client, account_id, [item.in_reply_to_iri for item in items if item.in_reply_to_iri])
    poll_iris = [item.object_iri for item in items if getattr(item, "poll", None) is not None]
    votes_map: dict[str, list[int]] = {}
    if poll_iris:
        try:
            public_id = accounts_store.AccountStore(conn).get(account_id).public_id
        except accounts_store.AccountNotFound:
            public_id = None
        if public_id is not None:
            votes_map = polls_store.own_votes_map(client, account_id, poll_iris, f"{origin}/ap/actors/{public_id}")

    out: list[dict[str, Any]] = []
    for item in items:
        warned = item.sensitive or (bool(item.summary) and item.object_type != "Article")
        view: dict[str, Any] = {
            "id": str(item.id),
            "object_iri": item.object_iri,
            "url": item.url,
            "type": item.object_type,
            "author": item.author,
            "announced_by": item.announced_by,
            "name": item.name,
            "summary": item.summary,
            "sensitive": item.sensitive,
            **({"text": "", "lead_mentions": usercontent.remote_item_list_fields(item.content_html)["lead_mentions"]} if warned else usercontent.remote_item_list_fields(item.content_html)),
            "language": item.language,
            "tags": list(getattr(item, "tags", ())),
            "visibility": item.visibility,
            "target_kb_iri": item.target_kb_iri,
            "target_kb_label": kb_labels.get(item.target_kb_iri) if item.target_kb_iri else None,
            "direct_recipients": list(item.direct_recipients),
            "attachments": len(item.attachments),
            "media": _media_views(item.account_id, item.attachments),
            "poll": polls_store.normalize_poll_view(getattr(item, "poll", None), own_votes=votes_map.get(item.object_iri)),
            "in_reply_to": item.in_reply_to_iri,
            "in_timeline": item.in_timeline,
            "published_at": item.published_at,
            "updated_at": item.updated_at,
            "received_at": item.received_at,
            "unread": item.unread,
            "starred": item.starred,
            "mention": item.mention,
            "filled": item.filled,
            "quote_authorized": item.quote_authorized,
            "linked": None if item.linked_doc_id is None else {"kb_id": item.linked_kb_id, "document_id": item.linked_doc_id},
        }
        if detail:
            token = usercontent.create_remote_token(item.account_id, item.id, secret_service=getattr(ctx.settings, "secret_service", None))
            view["render_url"] = f"{usercontent_origin or ''}{REMOTE_RENDER_PATH}/{item.id}?t={token}"
            view["links"] = usercontent.extract_external_links(item.content_html or "")
            view["segments"] = text_segments(split_lead_mentions(item.content_html or "")[1])
        if item.in_reply_to_iri:
            parent = parents.get(item.in_reply_to_iri)
            if parent is None:
                view["reply_to"] = {"iri": item.in_reply_to_iri, "author": None, "text": "", "summary": None, "language": None}
            else:
                p_warned = parent.sensitive or (bool(parent.summary) and parent.object_type != "Article")
                p_text = "" if p_warned else usercontent.remote_item_list_fields(parent.content_html, 200)["text"]
                view["reply_to"] = {"iri": item.in_reply_to_iri, "author": parent.author, "text": p_text, "summary": (parent.summary or "") if p_warned else None, "language": parent.language}
        view.update(extras.get(item.id, {}))
        out.append(view)
    return out


def routes(ctx: AccountsContext) -> list[Route]:
    def _wake_sidecar_now() -> None:
        federation_internal.trigger_sidecar_wake(ctx.data_dir if ctx.data_dir is not None else ctx.db_file.parent)

    def _admin_change_denied(request: Request, principal: Principal) -> Response | None:
        """Guards of an admin change: admin, same origin, recent authentication, in this sequence."""
        if not is_admin(principal):
            return not_found()
        if not same_origin(request):
            return json_error(403, "forbidden")
        return require_recent_auth(principal)

    async def admin_federation_get(request: Request) -> Response:
        principal = request_principal(request)
        if not is_admin(principal):
            return not_found()

        def _fetch() -> dict[str, Any]:
            conn = open_db(ctx)
            try:
                store = accounts_store.AccountStore(conn)
                report = federation_readiness.check_federation_readiness(conn, ctx.settings)
                return {
                    "mode": store.server_mode(),
                    "readiness": report.to_dict(),
                    "heartbeat": _heartbeat_view(ctx.data_dir),
                }
            finally:
                conn.close()

        # The readiness checks read files and send one HTTP request. They must not stop the event loop.
        data = await asyncio.to_thread(_fetch)
        return JSONResponse(data, headers=_NO_STORE)

    # --- Reading settings (FEDERATION_REMOTE_READING_DESIGN.md Section 10, FP4-2) ---

    async def admin_reading_get(request: Request) -> Response:
        if not is_admin(request_principal(request)):
            return not_found()

        def _fetch() -> dict[str, Any]:
            conn = open_db(ctx)
            try:
                return {"settings": federation_client_store.get_reading_settings(conn), "defaults": dict(federation_client_store.READING_DEFAULTS)}
            finally:
                conn.close()

        return JSONResponse(await asyncio.to_thread(_fetch), headers=_NO_STORE)

    async def admin_reading_put(request: Request) -> Response:
        principal = request_principal(request)
        denied = _admin_change_denied(request, principal)
        if denied is not None:
            return denied
        body = await read_json_body(request)
        try:
            update = federation_client_store.validate_reading_update(body)
        except federation_client_store.ReadingSettingsError as exc:
            return json_error(400, "invalid_request", detail=str(exc))

        def _execute() -> dict[str, Any]:
            conn = open_db(ctx)
            try:
                values = federation_client_store.set_reading_settings(conn, update, updated_by=principal.account_id)
                auth_conn = open_auth_db(ctx)
                try:
                    auth_db.record_admin_audit(auth_conn, actor_account_id=principal.account_id, action=READING_AUDIT_ACTION, detail=update)
                finally:
                    auth_conn.close()
                return {"settings": values}
            finally:
                conn.close()

        return JSONResponse(await asyncio.to_thread(_execute), headers=_NO_STORE)

    # --- Console section /admin/federation ---

    async def admin_federation_page(request: Request) -> Response:
        principal = request_principal(request)
        if not is_admin(principal):
            return not_found()
        raw_theme = request.query_params.get("kb") if "kb" in request.query_params else None

        def _render() -> Response:
            return _render_console_section(ctx, spec=ADMIN_SPEC_BY_SLUG["federation"], principal=principal, raw_theme=raw_theme, custom_body_html=admin_federation_body(ctx))

        return await asyncio.to_thread(_render)

    # --- Account routes (design Sections 9.2 and 11 item 2) ---

    def _owner_account_id(request: Request) -> int | None:
        """Return the account of the caller, or ``None`` when the caller is not the owner of an account."""
        principal = request_principal(request)
        return principal.account_id if _is_account_owner(principal) else None

    async def federation_status_get(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()

        def _fetch() -> dict[str, Any] | None:
            conn = open_db(ctx)
            try:
                return account_federation_status(ctx, conn, account_id)
            finally:
                conn.close()

        data = await asyncio.to_thread(_fetch)
        return not_found() if data is None else JSONResponse(data, headers=_NO_STORE)

    async def federation_followers_get(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        try:
            query = parse_collection_query(request.query_params)
        except HTTPException as exc:
            return json_error(400, "invalid_request", detail=str(exc.detail))

        def _fetch() -> tuple[dict[str, Any], list[str], str] | None:
            from ...federation import actor_hydrate, portable

            conn = open_db(ctx)
            client = open_client_db(ctx) if ctx.client_db_file.exists() else None
            try:
                total = federation_store.count_followers(conn, account_id)
                rows = federation_store.list_followers(conn, account_id, limit=query.limit + 1, max_id=query.max_id, min_id=query.min_id, since_id=query.since_id)
                has_more = len(rows) > query.limit
                page_rows = (rows[-query.limit:] if has_more else rows) if query.min_id is not None else rows[:query.limit]
                items = connections.follower_items(
                    conn,
                    client,
                    account_id=account_id,
                    rows=page_rows,
                    origin=ctx.config.public_origin,
                    handle_host=ctx.config.handle_host,
                    visitor=False,
                    media_base=_media_origin() or "",
                    secret_service=getattr(ctx.settings, "secret_service", None),
                    db_file=ctx.db_file,
                )
                norm_origin = ctx.config.public_origin.rstrip("/")
                remote_iris = [row.actor_iri for row in page_rows if portable.local_actor_public_id(conn, norm_origin, row.actor_iri) is None]
                to_hydrate = actor_hydrate.unhydrated_iris(client, remote_iris)
                acc = accounts_store.AccountStore(conn).find_by_id(account_id) if hasattr(accounts_store.AccountStore, "find_by_id") else None
                if acc is None:
                    row_pid = conn.execute("SELECT public_id, status, username FROM accounts WHERE id=?", (account_id,)).fetchone()
                    actor_pid = str(row_pid[0]) if row_pid is not None and row_pid[1] == "active" and row_pid[2] else "server"
                else:
                    actor_pid = str(acc.public_id) if actor_state(acc) == "active" else "server"
            finally:
                if client is not None:
                    client.close()
                conn.close()
            payload = {
                "total": total,
                # Newest first. The inbox addresses are not in the result: the owner does not need them.
                "items": items,
                # The ``max_id`` of the next page, or ``None`` when there are no older rows.
                "next_max_id": str(page_rows[-1].public_id) if has_more and page_rows else None,
            }
            return payload, to_hydrate, actor_pid

        fetched = await asyncio.to_thread(_fetch)
        if fetched is None:
            return not_found()
        data, to_hydrate, actor_pid = fetched
        from ...federation import actor_hydrate

        data_dir = ctx.data_dir if ctx.data_dir is not None else ctx.db_file.parent
        data["hydrating"] = actor_hydrate.schedule_hydration(db_file=ctx.db_file, data_dir=data_dir, iris=to_hydrate, actor_public_id=actor_pid) if to_hydrate else False
        return JSONResponse(data, headers=_NO_STORE)

    async def federation_followers_delete(request: Request) -> Response:
        # The same-origin rule for a cookie request is in ``AuthenticationMiddleware``, as for the other account routes (``PATCH /api/me``). The handler adds no second rule.
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()

        body = await read_json_body(request)
        actor_iri = body.get("actor_iri")
        if set(body) != {"actor_iri"} or not isinstance(actor_iri, str) or not actor_iri or len(actor_iri) > ACTOR_IRI_MAX_LENGTH:
            return json_error(400, "invalid_request", fields=["actor_iri"])

        def _execute() -> tuple[bool, int] | None:
            conn = open_db(ctx)
            try:
                # The key has the account of the caller. Thus the route cannot delete a follower of a different account.
                removed = federation_store.remove_follower(conn, account_id, actor_iri)
                conn.commit()
                total = federation_store.count_followers(conn, account_id)
            finally:
                conn.close()
            if removed:
                # FP4-3 (Section 5.2): the removed follower gets Reject(Follow), so that its server stops sending to this actor.
                client = open_client_db(ctx)
                try:
                    federation_client_store.add_client_task(client, account_id=account_id, kind="reject_follow", target_iri=actor_iri, ref_id=None, now=time.time())
                    client.commit()
                finally:
                    client.close()
            return removed, total

        result = await asyncio.to_thread(_execute)
        if result is None:
            return not_found()
        removed, total = result
        if not removed:
            return json_error(404, "follower_not_found")
        _wake_sidecar_now()
        return JSONResponse({"removed": True, "followers": {"total": total}}, headers=_NO_STORE)

    # --- Follows of the own account (FEDERATION_REMOTE_READING_DESIGN.md Sections 5.1 and 5.3, FP4-3) ---

    def _following_view(f: Any, *, locked: bool | None = None) -> dict[str, Any]:
        return {"id": str(f.id), "request": f.request, "actor_iri": f.actor_iri, "actor_type": f.actor_type, "display_name": f.display_name, "state": f.state, "locked": locked, "created_at": f.created_at, "updated_at": f.updated_at}

    async def federation_following_get(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        raw_max = request.query_params.get("max_id")
        raw_limit = request.query_params.get("limit", "40")
        if (raw_max is not None and not (raw_max.isascii() and raw_max.isdigit() and raw_max[0] != "0" and len(raw_max) <= 18)) or not (raw_limit.isascii() and raw_limit.isdigit() and 1 <= int(raw_limit) <= FOLLOWING_PAGE_MAX):
            return json_error(400, "invalid_request")
        raw_state = request.query_params.get("state")
        if "state" in request.query_params and raw_state not in federation_client_store.FOLLOWING_STATES:
            return json_error(400, "invalid_request")
        state_filter: federation_client_store.FollowingState | None = cast(federation_client_store.FollowingState, raw_state) if raw_state in federation_client_store.FOLLOWING_STATES else None
        limit = int(raw_limit)

        def _fetch() -> tuple[dict[str, Any], list[str], str] | None:
            from ...federation import actor_hydrate, portable

            conn = open_db(ctx)
            client = open_client_db(ctx)
            try:
                following_limit = int(federation_client_store.get_reading_settings(conn)["following_limit"])
                rows = federation_client_store.list_following(client, account_id, limit=limit + 1, max_id=None if raw_max is None else int(raw_max), state=state_filter)
                has_more = len(rows) > limit
                page_rows = rows[:limit]
                total = federation_client_store.count_following(client, account_id, state=state_filter)
                items = connections.following_items(
                    conn,
                    client,
                    account_id=account_id,
                    rows=page_rows,
                    origin=ctx.config.public_origin,
                    handle_host=ctx.config.handle_host,
                    visitor=False,
                    media_base=_media_origin() or "",
                    secret_service=getattr(ctx.settings, "secret_service", None),
                    db_file=ctx.db_file,
                )
                norm_origin = ctx.config.public_origin.rstrip("/")
                remote_iris = [f.actor_iri for f in page_rows if f.actor_iri and portable.local_actor_public_id(conn, norm_origin, f.actor_iri) is None]
                to_hydrate = actor_hydrate.unhydrated_iris(client, remote_iris)
                row_pid = conn.execute("SELECT public_id, status, username FROM accounts WHERE id=?", (account_id,)).fetchone()
                actor_pid = str(row_pid[0]) if row_pid is not None and row_pid[1] == "active" and row_pid[2] else "server"
            finally:
                client.close()
                conn.close()
            payload = {"total": total, "limit": following_limit, "items": items, "next_max_id": str(page_rows[-1].id) if has_more and page_rows else None}
            return payload, to_hydrate, actor_pid

        fetched = await asyncio.to_thread(_fetch)
        if fetched is None:
            return not_found()
        data, to_hydrate, actor_pid = fetched
        from ...federation import actor_hydrate

        data_dir = ctx.data_dir if ctx.data_dir is not None else ctx.db_file.parent
        data["hydrating"] = actor_hydrate.schedule_hydration(db_file=ctx.db_file, data_dir=data_dir, iris=to_hydrate, actor_public_id=actor_pid) if to_hydrate else False
        return JSONResponse(data, headers=_NO_STORE)

    async def federation_following_post(request: Request) -> Response:
        # Same-origin rule for a cookie request: ``AuthenticationMiddleware``.
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        body = await read_json_body(request)
        target = body.get("target")
        if set(body) != {"target"} or not isinstance(target, str) or not target.strip() or len(target) > ACTOR_IRI_MAX_LENGTH:
            return json_error(400, "invalid_request", fields=["target"])
        host = federation_store.address_host(target)
        if host is None:
            return json_error(400, "invalid_target", detail="Give a handle (@name@host) or an actor IRI")

        def _execute() -> tuple[int, dict[str, Any], bool] | None:
            local_target_iri: str | None = None
            local_target_locked: bool | None = None
            norm_origin = ctx.config.public_origin.rstrip("/")
            conn = open_db(ctx)
            try:
                store = accounts_store.AccountStore(conn)
                account = store.get(account_id)
                # Section 5.1 rule 1 (RD4): only an account that is an actor can follow.
                if actor_state(account) != "active":
                    return 409, {"error": "not_actor"}, False
                if bool(getattr(account, "moved_locked", False)):
                    return 409, {"error": "account_moved"}, False
                if federation_store.blocking_domain(conn, host) is not None:
                    return 400, {"error": "blocked_domain"}, False
                following_limit = int(federation_client_store.get_reading_settings(conn)["following_limit"])
                target_clean = target.strip()
                target_acc = None
                pid = portable.local_actor_public_id(conn, norm_origin, target_clean)
                if pid is not None:
                    target_acc = store.find_by_public_id(pid)
                else:
                    norm_handle = note_text.normalize_handle(target_clean.removeprefix("acct:"))
                    if norm_handle is not None:
                        local_hosts = {ctx.config.handle_host.lower()}
                        own_host = federation_store.iri_host(norm_origin)
                        if own_host is not None:
                            local_hosts.add(own_host.lower())
                        target_user, target_host = norm_handle[1:].split("@", 1)
                        if target_host in local_hosts:
                            target_acc = store.find_by_username(target_user)
                if target_acc is not None and actor_state(target_acc) == "active":
                    local_target_iri = portable.account_portable_actor_iri(target_acc, norm_origin)
                    local_target_locked = False
            finally:
                conn.close()
            client = open_client_db(ctx)
            try:
                cached_actor_iri = local_target_iri
                target_locked = local_target_locked
                if cached_actor_iri is None:
                    cached_remote = actors_store.find_remote_actor_by_target(client, target)
                    if cached_remote is not None:
                        cached_actor_iri = cached_remote.actor_iri
                        target_locked = cached_remote.locked
                existing = federation_client_store.active_following_for_target(client, account_id, target)
                if existing is None and cached_actor_iri is not None:
                    existing = federation_client_store.active_following_for_target(client, account_id, cached_actor_iri)
                if existing is not None:
                    if target_locked is None and existing.actor_iri is not None:
                        existing_remote = actors_store.get_remote_actor(client, existing.actor_iri)
                        if existing_remote is not None:
                            target_locked = existing_remote.locked
                    return 200, {"following": _following_view(existing, locked=target_locked), "created": False}, False
                if federation_client_store.count_following(client, account_id) >= following_limit:
                    return 409, {"error": "following_limit", "limit": following_limit}, False
                when = time.time()
                following, created = federation_client_store.add_following(client, account_id=account_id, request=target, now=when)
                if created:
                    # Keep actor_iri unset on federation_following until ack so UNIQUE(account_id, actor_iri) and undo_follow stay authoritative.
                    # The follow and its task are in one transaction (DATA_STORE_LAYOUT_DESIGN.md Section 3 rule 2).
                    federation_client_store.add_client_task(client, account_id=account_id, kind="follow", target_iri=cached_actor_iri, ref_id=following.id, now=when)
                client.commit()
                return (202 if created else 200), {"following": _following_view(following, locked=target_locked), "created": created}, created
            except ValueError:
                return 400, {"error": "invalid_target"}, False
            finally:
                client.close()

        result = await asyncio.to_thread(_execute)
        if result is None:
            return not_found()
        status_code, data, should_wake = result
        if should_wake:
            _wake_sidecar_now()
        return JSONResponse(data, status_code=status_code, headers=_NO_STORE)

    async def federation_following_delete(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        raw_id = request.path_params["following_id"]
        if not (raw_id.isascii() and raw_id.isdigit() and raw_id[0] != "0" and len(raw_id) <= 18):
            return json_error(404, "following_not_found")

        def _execute() -> tuple[int, dict[str, Any]] | bool | None:
            conn = open_db(ctx)
            try:
                account = accounts_store.AccountStore(conn).get(account_id)
                if bool(getattr(account, "moved_locked", False)):
                    return 409, {"error": "account_moved"}
            finally:
                conn.close()
            client = open_client_db(ctx)
            try:
                removed = federation_client_store.remove_following(client, account_id, int(raw_id))
                if removed is None:
                    return False
                # Section 5.1 rule 6: Undo(Follow) when the remote server got the Follow. The received items stay.
                if removed.actor_iri is not None and removed.state != "rejected":
                    federation_client_store.add_client_task(client, account_id=account_id, kind="undo_follow", target_iri=removed.actor_iri, ref_id=removed.id, now=time.time())
                client.commit()
                return True
            finally:
                client.close()

        result = await asyncio.to_thread(_execute)
        if result is None:
            return not_found()
        if isinstance(result, tuple):
            status_code, data = result
            return JSONResponse(data, status_code=status_code, headers=_NO_STORE)
        if not result:
            return json_error(404, "following_not_found")
        _wake_sidecar_now()
        return JSONResponse({"removed": True}, headers=_NO_STORE)

    # --- Publishing routes (design Sections 9.1 to 9.3, unit FP3-1) ---

    def _publisher(request: Request) -> Principal | None:
        """Return the principal when it can cause an outbound activity: the scope ``owner`` or ``write`` with an account. A ``readonly`` credential cannot (design Section 8.3 item 4; SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 6.6)."""
        principal = request_principal(request)
        return principal if principal.scope in ("owner", "write") and principal.account_id is not None else None

    def _own_theme(conn: Any, principal: Principal, *, kb_id: int | None = None, number: int | None = None) -> Any:
        """Return the row of the personal knowledge base of the caller. A publish or a withdraw takes only documents of that knowledge base (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 6.6 route review). All other conditions give ``None``, so that the response does not show that a knowledge base of a different account exists."""
        if kb_id is not None:
            row = conn.execute("SELECT id, account_id, is_public, is_personal FROM knowledge_bases WHERE id=?", (kb_id,)).fetchone()
        else:
            row = conn.execute("SELECT id, account_id, is_public, is_personal FROM knowledge_bases WHERE number=?", (number,)).fetchone()
        if row is None or row["account_id"] != principal.account_id or not row["is_personal"]:
            return None
        return row

    def _object_view(obj: federation_store.FederationObject) -> dict[str, Any]:
        return {"id": str(obj.public_id), "url": f"{ctx.config.public_origin}/ap/objects/{obj.public_id}", "published_at": obj.published_at, "updated_at": obj.updated_at}

    async def federation_publish_post(request: Request) -> Response:
        principal = _publisher(request)
        if principal is None:
            return not_found()
        account_id = principal.account_id
        assert account_id is not None
        body = await read_json_body(request)
        document_id = body.get("document_id")
        if set(body) != {"kb", "document_id"} or not isinstance(document_id, str) or not document_id or len(document_id) > DOCUMENT_ID_MAX_LENGTH:
            return json_error(400, "invalid_request", fields=["kb", "document_id"])
        try:
            number = ids.parse_public_id(body["kb"]) if isinstance(body["kb"], str) else None
        except ValueError:
            number = None
        if number is None:
            return json_error(400, "invalid_request", fields=["kb", "document_id"])

        def _execute() -> tuple[int, dict[str, Any]] | None:
            conn = open_db(ctx)
            try:
                store = accounts_store.AccountStore(conn)
                theme = _own_theme(conn, principal, number=number)
                if theme is None:
                    return 404, {"error": "theme_not_found"}
                account = store.get(account_id)
                state = actor_state(account)
                if state != "active":
                    return 409, {"error": "not_an_actor", "actor_state": state}
                # Only a document of a public knowledge base can be published (design Section 9.1, decision GD8).
                if not theme["is_public"]:
                    return 409, {"error": "theme_not_public"}
                document = dbm.get_document_row(conn, document_id, kb_id=int(theme["id"]))
                if document is None:
                    return 404, {"error": "document_not_found"}
                if document["hidden"]:
                    return 409, {"error": "document_not_public"}
                if "extraction_status" in document.keys() and str(document["extraction_status"] or "extracted") != "extracted":
                    return 409, {"error": "document_not_extracted"}
                if not (document["detail"] or "").strip() and not (document["detail_html"] or "").strip():
                    return 409, {"error": "document_has_no_body"}
                # The public page of the document is its share page. This call commits, so it comes before the transaction of the object and the task.
                dbm.create_doc_share(conn, document_id, kb_id=int(theme["id"]))
                try:
                    obj, task, created = federation_store.publish_document(conn, account_id=account_id, kb_id=int(theme["id"]), document_id=document_id, published_by_account_id=account_id, salt=store.id_salt(), now=time.time())
                    conn.commit()
                except BaseException:
                    conn.rollback()
                    raise
                return 202, {"object": _object_view(obj), "task": {"id": task.id, "kind": task.kind}, "created": created}
            finally:
                conn.close()

        result = await asyncio.to_thread(_execute)
        if result is None:
            return not_found()
        if result[0] == 202:
            _wake_sidecar_now()
        return JSONResponse(result[1], status_code=result[0], headers=_NO_STORE)

    async def federation_publish_preview_get(request: Request) -> Response:
        """``GET /api/federation/publish-preview?kb=&document_id=``: the first line, the abstract, the permalink, the link card, and the renditions that a publish of the document sends (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV1). The values come from the functions of the object path and of the share page. The route changes nothing: a document without a permalink gets ``url`` null, and the publish makes the permalink."""
        principal = _publisher(request)
        if principal is None:
            return not_found()
        document_id = request.query_params.get("document_id") or ""
        if set(request.query_params) != {"kb", "document_id"} or len(document_id) > DOCUMENT_ID_MAX_LENGTH:
            return json_error(400, "invalid_request", fields=["kb", "document_id"])
        try:
            number = ids.parse_public_id(request.query_params["kb"])
        except ValueError:
            return json_error(400, "invalid_request", fields=["kb", "document_id"])

        def _execute() -> tuple[int, dict[str, Any]]:
            from ...core.ports import get_web_ui_renderer
            from ...store import document_renditions, permalinks
            from ...store.queries import document_detail

            conn = open_db(ctx)
            try:
                theme = _own_theme(conn, principal, number=number)
                if theme is None:
                    return 404, {"error": "theme_not_found"}
                kb_id = int(theme["id"])
                document = dbm.get_document_row(conn, document_id, kb_id=kb_id)
                if document is None:
                    return 404, {"error": "document_not_found"}
                name = document_renditions.published_title(document["title"], document["detail"])
                # Plain text: two line breaks between paragraphs, one line break for a single break in a paragraph. The publish view makes the paragraphs from it.
                abstract = "\n\n".join(federation_routes.published_abstract_paragraphs(dbm.latest_extraction_summary(conn, document_id, kb_id=kb_id)))
                token = permalinks.token_of(conn, "document", document_id)
                origin = ctx.config.public_origin
                detail = document_detail(conn, document_id, include_hidden=True, kb_id=kb_id) or {}
                card = get_web_ui_renderer().link_preview_card(detail, base_url=origin)
                obj = federation_store.get_object_for_document(conn, kb_id=kb_id, document_id=document_id)
                # A withdrawn object is not a publication (PV7): the document shows as not published, and a publish gives the object its content again.
                published = None if obj is None or obj.withdrawn_at is not None else obj
                return 200, {
                    "name": name,
                    "summary": abstract or None,
                    "text": abstract or "\n\n".join(federation_routes.published_abstract_paragraphs(name)),
                    "url": None if token is None else permalinks.permalink_url(origin, token),
                    "card": {"title": card["title"], "description": card["description"], "image": card["image"], "large": card["card"] == "summary_large_image"},
                    "renditions": [r.template for r in document_renditions.list_renditions(conn, document_id, kb_id)],
                    "published": published is not None,
                    # The number of the object, for a withdraw (POST /api/federation/withdraw).
                    "object_id": None if published is None else str(published.public_id),
                }
            finally:
                conn.close()

        status, data = await asyncio.to_thread(_execute)
        return JSONResponse(data, status_code=status, headers=_NO_STORE)

    async def federation_withdraw_post(request: Request) -> Response:
        """``POST /api/federation/withdraw``: the 발행 취소 of the owner (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV7). The object stays with ``withdrawn_at``, and the followers get an ``Update`` to the title of a withdrawn publication and a mask. An object that is withdrawn gives the same answer as no object: the route takes a published object."""
        principal = _publisher(request)
        if principal is None:
            return not_found()
        body = await read_json_body(request)
        try:
            object_id = ids.parse_public_id(body["object_id"]) if set(body) == {"object_id"} and isinstance(body["object_id"], str) else None
        except ValueError:
            object_id = None
        if object_id is None:
            return json_error(400, "invalid_request", fields=["object_id"])

        def _execute() -> tuple[int, dict[str, Any]] | None:
            conn = open_db(ctx)
            try:
                obj = federation_store.get_object(conn, object_id)
                # An object of a different account gives the same answer as no object.
                if obj is None or obj.account_id != principal.account_id or _own_theme(conn, principal, kb_id=obj.kb_id) is None:
                    return 404, {"error": "object_not_found"}
                try:
                    task = federation_store.withdraw_object(conn, obj, now=time.time())
                    conn.commit()
                except BaseException:
                    conn.rollback()
                    raise
                if task is None:
                    return 404, {"error": "object_not_found"}
                return 202, {"withdrawn": True, "object_id": str(obj.public_id), "task": {"id": task.id, "kind": task.kind}}
            finally:
                conn.close()

        result = await asyncio.to_thread(_execute)
        if result is None:
            return not_found()
        if result[0] == 202:
            _wake_sidecar_now()
        return JSONResponse(result[1], status_code=result[0], headers=_NO_STORE)

    # --- Timeline of the own account (FEDERATION_REMOTE_READING_DESIGN.md Sections 5.3 and 8, FP4-5) ---

    def _usercontent_origin() -> str | None:
        roles = ctx.config.host_roles
        return None if roles is None else roles.origin("usercontent")

    def _render_url(account_id: int, item_id: int) -> str:
        """The address of the body of an item for a sandbox ``iframe``: the ``usercontent`` origin, or this origin when the server has no such host (development, Section 8 rule 5). The token binds the account and the item."""
        token = usercontent.create_remote_token(account_id, item_id, secret_service=getattr(ctx.settings, "secret_service", None))
        return f"{_usercontent_origin() or ''}{REMOTE_RENDER_PATH}/{item_id}?t={token}"

    def _media_views(item_account_id: int, attachments: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not attachments:
            return []
        local_prefix = f"{ctx.config.public_origin.rstrip('/')}/media/federation/"
        remote_atts: list[dict[str, Any]] = []
        for att in attachments:
            if not isinstance(att, dict):
                continue
            raw_url = att.get("url")
            if isinstance(raw_url, str) and raw_url and not raw_url.startswith(local_prefix):
                remote_atts.append(att)
            raw_poster = att.get("poster_url")
            if isinstance(raw_poster, str) and raw_poster and not raw_poster.startswith(local_prefix):
                remote_atts.append({"url": raw_poster, "media_type": "image/jpeg"})
        media_url = usercontent.remote_media_urls(ctx.db_file, account_id=item_account_id, content_html="", attachments=remote_atts, media_base=_media_origin() or "", secret_service=getattr(ctx.settings, "secret_service", None)) if remote_atts else (lambda _u: None)
        out: list[dict[str, Any]] = []
        for att in attachments:
            if not isinstance(att, dict):
                continue
            raw_url = att.get("url")
            if not isinstance(raw_url, str) or not raw_url:
                continue
            raw_poster = att.get("poster_url")
            poster_url = None if not isinstance(raw_poster, str) or not raw_poster else (raw_poster if raw_poster.startswith(local_prefix) else media_url(raw_poster))
            media_type = str(att.get("media_type") or "")
            kind = att.get("kind") or ("video" if media_type.startswith("video/") else "audio" if media_type.startswith("audio/") else "image")
            out.append({
                "kind": kind,
                "url": raw_url if raw_url.startswith(local_prefix) else media_url(raw_url),
                "poster_url": poster_url,
                "duration": att.get("duration"),
                "media_type": att.get("media_type"),
                "name": att.get("name"),
                "width": att.get("width"),
                "height": att.get("height"),
                "blurhash": att.get("blurhash"),
            })
        return out

    def _kb_labels(conn: Any, items: list[Any]) -> dict[str, str]:
        iris = sorted({item.target_kb_iri for item in items if getattr(item, "target_kb_iri", None)})
        if not iris:
            return {}
        labels: dict[str, str] = {}
        local_prefix = f"{ctx.config.public_origin.rstrip('/')}/ap/kb/"
        local_nums: dict[int, str] = {}
        remote_iris: list[str] = []
        for iri in iris:
            if iri.startswith(local_prefix):
                tail = iri[len(local_prefix):].rstrip("/")
                if tail.isascii() and tail.isdigit():
                    local_nums[int(tail)] = iri
                    continue
            remote_iris.append(iri)
        if local_nums:
            marks = ",".join("?" for _ in local_nums)
            for num, label in conn.execute(f"SELECT number, label FROM knowledge_bases WHERE is_personal=0 AND number IN ({marks})", tuple(local_nums)).fetchall():
                if int(num) in local_nums:
                    labels[local_nums[int(num)]] = str(label)
        if remote_iris:
            marks = ",".join("?" for _ in remote_iris)
            for iri, label in conn.execute(f"SELECT iri, label FROM kf_remote_knowledge_bases WHERE iri IN ({marks})", tuple(remote_iris)).fetchall():
                if label:
                    labels[str(iri)] = str(label)
        return labels

    def _item_view(item: Any, *, detail: bool = False, extras: dict[int, dict[str, Any]] | None = None, own_votes_map: dict[str, list[int]] | None = None, parents: dict[str, Any] | None = None, kb_labels: dict[str, str] | None = None) -> dict[str, Any]:
        # Section 8 rule 4: an item with a content warning shows the summary first. Its text is not in the list. The summary of an ``Article`` is its abstract, not a warning (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV4).
        warned = item.sensitive or (bool(item.summary) and item.object_type != "Article")
        view = {
            "id": str(item.id),
            "object_iri": item.object_iri,
            "url": item.url,
            "type": item.object_type,
            "author": item.author,
            "announced_by": item.announced_by,
            "name": item.name,
            "summary": item.summary,
            "sensitive": item.sensitive,
            # Plain text: the tags are removed on the server (Section 8 rule 1). The mentions at the start of the first paragraph are ``lead_mentions``, and ``text`` starts after them (FEDERATION.md Section 25.7). A warned item has no text, but its ``lead_mentions``: the row shows above the closed warning (owner decision 2026-12-02).
            **({"text": "", "lead_mentions": usercontent.remote_item_list_fields(item.content_html)["lead_mentions"]} if warned else usercontent.remote_item_list_fields(item.content_html)),
            "language": item.language,
            "tags": list(getattr(item, "tags", ())),
            "visibility": item.visibility,
            "target_kb_iri": item.target_kb_iri,
            "target_kb_label": (kb_labels or {}).get(item.target_kb_iri) if item.target_kb_iri else None,
            "direct_recipients": list(item.direct_recipients),
            "attachments": len(item.attachments),
            "media": _media_views(item.account_id, item.attachments),
            "poll": polls_store.normalize_poll_view(getattr(item, "poll", None), own_votes=(own_votes_map or {}).get(item.object_iri)),
            "in_reply_to": item.in_reply_to_iri,
            "in_timeline": item.in_timeline,
            "published_at": item.published_at,
            "updated_at": item.updated_at,
            "received_at": item.received_at,
            "unread": item.unread,
            "starred": item.starred,
            "mention": item.mention,
            "filled": item.filled,
            "quote_authorized": item.quote_authorized,
            "linked": None if item.linked_doc_id is None else {"kb_id": item.linked_kb_id, "document_id": item.linked_doc_id},
        }
        if detail:
            view["render_url"] = _render_url(item.account_id, item.id)
            view["links"] = usercontent.extract_external_links(item.content_html or "")
            # The paragraphs of the body for the thread view, after the lead mentions: plain text segments and ``http``/``https`` links only (the shape of the User Home thread, ``opinions.text_segments``). A warned item has them too: the reader shows them after a click.
            view["segments"] = text_segments(split_lead_mentions(item.content_html or "")[1])
        if parents is not None and item.in_reply_to_iri:
            view["reply_to"] = _reply_to_view(item.in_reply_to_iri, parents.get(item.in_reply_to_iri))
        # Outbound interactions (unit FP4-9): ``favourited``, ``boosted``, and ``note`` (the own note of the item, or ``None``).
        view.update((extras or {}).get(item.id, {}))
        return view

    def _reply_to_view(iri: str, parent: Any) -> dict[str, Any]:
        """The parent of a reply for the reply line of a row: ``iri``, ``author`` (``None`` when the account has no item of the parent), ``text`` (the first 200 characters of the plain text; empty for a warned parent), ``summary`` (the content warning of a warned parent), and ``language``."""
        if parent is None:
            return {"iri": iri, "author": None, "text": "", "summary": None, "language": None}
        warned = parent.sensitive or (bool(parent.summary) and parent.object_type != "Article")
        text = "" if warned else usercontent.remote_item_list_fields(parent.content_html, 200)["text"]
        return {"iri": iri, "author": parent.author, "text": text, "summary": (parent.summary or "") if warned else None, "language": parent.language}

    def _parents(client: Any, account_id: int, items: list[Any]) -> dict[str, Any]:
        return federation_client_store.items_by_object_iris(client, account_id, [item.in_reply_to_iri for item in items if item.in_reply_to_iri])

    def _extras(client: Any, account_id: int, items: list[Any]) -> dict[int, dict[str, Any]]:
        return federation_notes.item_extras(client, account_id, [item.id for item in items], origin=ctx.config.public_origin)

    def _own_votes(client: Any, account_id: int, items: list[Any]) -> dict[str, list[int]]:
        poll_iris = [item.object_iri for item in items if getattr(item, "poll", None) is not None]
        if not poll_iris:
            return {}
        conn = open_db(ctx)
        try:
            public_id = accounts_store.AccountStore(conn).get(account_id).public_id
        except accounts_store.AccountNotFound:
            return {}
        finally:
            conn.close()
        actor_iri = f"{ctx.config.public_origin.rstrip('/')}/ap/actors/{public_id}"
        return polls_store.own_votes_map(client, account_id, poll_iris, actor_iri)

    def _item_id(request: Request) -> int | None:
        raw = request.path_params["item_id"]
        return int(raw) if raw.isascii() and raw.isdigit() and raw[0] != "0" and len(raw) <= 18 else None

    async def federation_timeline_get(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        params = request.query_params
        raw_max, raw_limit = params.get("max_id"), params.get("limit", "40")
        if (raw_max is not None and not (raw_max.isascii() and raw_max.isdigit() and len(raw_max) <= 18)) or not (raw_limit.isascii() and raw_limit.isdigit() and 1 <= int(raw_limit) <= TIMELINE_PAGE_MAX):
            return json_error(400, "invalid_request")
        if any(params.get(name) not in (None, "0", "1") for name in (*TIMELINE_FILTERS, "favourited", "boosted", "include_exclusive")):
            return json_error(400, "invalid_request")
        filters = tuple(name for name in TIMELINE_FILTERS if params.get(name) == "1")
        limit = int(raw_limit)
        author = params.get("author")
        if author is not None and (len(author) > 2048 or not author.startswith(("https://", "http://"))):
            return json_error(400, "invalid_request")
        visibility = params.get("visibility")
        if visibility is not None and visibility not in ("public", "unlisted", "followers", "direct", "kb"):
            return json_error(400, "invalid_request")
        kind = params.get("kind")
        if kind is not None and kind not in federation_client_store.TIMELINE_KINDS:
            return json_error(400, "invalid_request")
        raw_favourited = params.get("favourited")
        favourited = None if raw_favourited is None else (raw_favourited == "1")
        raw_boosted = params.get("boosted")
        boosted = None if raw_boosted is None else (raw_boosted == "1")
        raw_list_id = params.get("list_id")
        list_id: int | None = None
        if raw_list_id is not None and raw_list_id != "":
            if not (raw_list_id.isascii() and raw_list_id.isdigit() and raw_list_id[0] != "0" and len(raw_list_id) <= 18):
                return json_error(400, "invalid_request")
            list_id = int(raw_list_id)
        if author is not None and list_id is not None:
            return json_error(400, "invalid_request")
        raw_tag = params.get("tag")
        tag: str | None = None
        if raw_tag is not None and raw_tag != "":
            cleaned_tag = raw_tag.strip().lstrip("#\uff03")
            if not cleaned_tag or len(cleaned_tag) > note_text.NOTE_HASHTAG_MAX_CHARS or any(ord(c) <= 32 for c in cleaned_tag):
                return json_error(400, "invalid_request")
            tag = cleaned_tag
        include_exclusive = params.get("include_exclusive") == "1"
        exclude_exclusive = (
            not include_exclusive
            and list_id is None
            and author is None
            and visibility != "direct"
            and "starred" not in filters
            and "mention" not in filters
            and favourited is not True
            and tag is None
        )

        def _fetch() -> tuple[int, dict[str, Any]] | None:
            conn = open_db(ctx)
            client = open_client_db(ctx)
            try:
                if list_id is not None and federation_lists_store.get_list(client, account_id, list_id) is None:
                    return 404, {"error": "list_not_found"}
                own_actor_iri: str | None = None
                try:
                    own_acc = accounts_store.AccountStore(conn).get(account_id)
                    own_actor_iri = f"{ctx.config.public_origin.rstrip('/')}/ap/actors/{own_acc.public_id}"
                except accounts_store.AccountNotFound:
                    own_actor_iri = None
                published = federation_store.count_objects(conn, account_id)
                if author is not None:
                    resolved_author = author
                    local_pid = portable.local_actor_public_id(conn, ctx.config.public_origin.rstrip("/"), author)
                    if local_pid is not None:
                        resolved_author = f"{ctx.config.public_origin.rstrip('/')}/ap/actors/{local_pid}"
                    fetched = federation_client_store.list_author_items(
                        client,
                        account_id,
                        resolved_author,
                        limit=limit + 1,
                        max_id=None if raw_max is None else int(raw_max),
                        filters=filters,
                        visibility=visibility,
                        kind=kind,
                        favourited=favourited,
                        boosted=boosted,
                        tag=tag,
                    )
                    has_more = len(fetched) > limit
                    rows = fetched[:limit]
                    next_max_id = str(rows[-1].id) if has_more and rows else None
                else:
                    rows = federation_client_store.list_timeline(
                        client,
                        account_id,
                        limit=limit,
                        max_id=None if raw_max is None else int(raw_max),
                        filters=filters,
                        visibility=visibility,
                        kind=kind,
                        favourited=favourited,
                        boosted=boosted,
                        tag=tag,
                        list_id=list_id,
                        own_actor_iri=own_actor_iri,
                        exclude_exclusive_lists=exclude_exclusive,
                    )
                    next_max_id = str(rows[-1].id) if len(rows) == limit else None
                kb_labels = _kb_labels(conn, rows)
                counts = federation_client_store.count_timeline(client, account_id)
                extras = _extras(client, account_id, rows)
                votes_map = _own_votes(client, account_id, rows)
                parents = _parents(client, account_id, rows)
            finally:
                client.close()
                conn.close()
            return 200, {"items": [_item_view(item, extras=extras, own_votes_map=votes_map, parents=parents, kb_labels=kb_labels) for item in rows], "next_max_id": next_max_id, "counts": {**counts, "published": published}}

        result = await asyncio.to_thread(_fetch)
        if result is None:
            return not_found()
        return JSONResponse(result[1], status_code=result[0], headers=_NO_STORE)

    async def federation_timeline_item_get(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        item_id = _item_id(request)
        if item_id is None:
            return json_error(404, "item_not_found")

        def _fetch() -> dict[str, Any] | None | bool:
            conn = open_db(ctx)
            client = open_client_db(ctx)
            try:
                item = federation_client_store.get_timeline_item(client, account_id, item_id)
                if item is None:
                    return False
                thread = federation_client_store.timeline_thread(client, account_id, item_id)
                all_items = [item, *thread]
                kb_labels = _kb_labels(conn, all_items)
                extras = _extras(client, account_id, all_items)
                votes_map = _own_votes(client, account_id, all_items)
                parents = _parents(client, account_id, [item])
            finally:
                client.close()
                conn.close()
            return {"item": _item_view(item, detail=True, extras=extras, own_votes_map=votes_map, parents=parents, kb_labels=kb_labels), "thread": [_item_view(entry, detail=True, extras=extras, own_votes_map=votes_map, kb_labels=kb_labels) for entry in thread]}

        data = await asyncio.to_thread(_fetch)
        if data is None:
            return not_found()
        return json_error(404, "item_not_found") if data is False else JSONResponse(data, headers=_NO_STORE)

    async def federation_timeline_item_patch(request: Request) -> Response:
        # Same-origin rule for a cookie request: ``AuthenticationMiddleware``.
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        item_id = _item_id(request)
        if item_id is None:
            return json_error(404, "item_not_found")
        body = await read_json_body(request)
        if not body or set(body) - {"unread", "starred"} or any(not isinstance(value, bool) for value in body.values()):
            return json_error(400, "invalid_request", fields=["unread", "starred"])

        def _execute() -> dict[str, Any] | None | bool:
            client = open_client_db(ctx)
            try:
                item = federation_client_store.set_timeline_flags(client, account_id, item_id, unread=body.get("unread"), starred=body.get("starred"))
                if item is not None:
                    # Merge by URL (unit FP4-F3): a feed item with the address of this post gets the same state.
                    feeds_store.mark_items_by_url(client, account_id, [item.url, item.object_iri], unread=body.get("unread"), starred=body.get("starred"))
                client.commit()
                counts = federation_client_store.count_timeline(client, account_id)
                extras = {} if item is None else _extras(client, account_id, [item])
                votes_map = {} if item is None else _own_votes(client, account_id, [item])
            finally:
                client.close()
            return False if item is None else {"item": _item_view(item, extras=extras, own_votes_map=votes_map), "counts": counts}

        data = await asyncio.to_thread(_execute)
        if data is None:
            return not_found()
        return json_error(404, "item_not_found") if data is False else JSONResponse(data, headers=_NO_STORE)

    async def federation_timeline_context_post(request: Request) -> Response:
        """Thread fetch (Section 6.5 rules 4 and 6, unit FP4-6): make the ``fetch_context`` task for the thread of an item. ``state`` is ``queued`` (a new task, 202), ``recent`` (a task of the thread waits, or one was made less than ``context_refetch_minutes`` ago), or ``off`` (the admin set ``context_fetch`` to ``off`` or the limit to 0, or the account is not an actor). ``pending`` is true while a task of the thread waits for the sidecar."""
        # Same-origin rule for a cookie request: ``AuthenticationMiddleware``.
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        item_id = _item_id(request)
        if item_id is None:
            return json_error(404, "item_not_found")

        def _execute() -> dict[str, Any] | None | bool:
            conn = open_db(ctx)
            try:
                store = accounts_store.AccountStore(conn)
                reading = federation_client_store.get_reading_settings(conn)
                # The sidecar takes only the tasks of an account that is an actor: a task of another account would wait without an end.
                off = reading["context_fetch"] != "on" or int(reading["context_max_items"]) < 1 or actor_state(store.get(account_id)) != "active"
            finally:
                conn.close()
            client = open_client_db(ctx)
            try:
                if off:
                    return False if federation_client_store.get_timeline_item(client, account_id, item_id) is None else {"state": "off", "pending": False}
                found = federation_client_store.request_thread_fetch(client, account_id=account_id, item_id=item_id, refetch_seconds=int(reading["context_refetch_minutes"]) * 60.0, now=time.time())
                client.commit()
            finally:
                client.close()
            return False if found is None else {"state": found[0], "pending": found[1]}

        data = await asyncio.to_thread(_execute)
        if data is None:
            return not_found()
        if data is False:
            return json_error(404, "item_not_found")
        return JSONResponse(data, status_code=202 if data["state"] == "queued" else 200, headers=_NO_STORE)

    async def federation_objects_get(request: Request) -> Response:
        """The published documents of the caller, newest first. The knowledge base view uses the list for its filter of published and unpublished documents (design Section 1.3 rule 6)."""
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        try:
            query = parse_collection_query(request.query_params)
        except HTTPException:
            return json_error(400, "invalid_request")

        def _fetch() -> dict[str, Any] | None:
            conn = open_db(ctx)
            try:
                total = federation_store.count_objects(conn, account_id)
                rows = federation_store.list_objects(conn, account_id, limit=query.limit, max_id=query.max_id, min_id=query.min_id, since_id=query.since_id)
                # Count the +1 score of the primary document object and each published rendition object in template order.
                rendition_rows = {row.public_id: federation_store.rendition_objects_of(conn, row.public_id) for row in rows}
                all_public_ids = [pid for row in rows for pid in (row.public_id, *(r.public_id for r in rendition_rows[row.public_id]))]
                scores = {pid: plus_ones_store.counts(conn, pid)["score"] for pid in all_public_ids}
                # The counters of the reactions of remote actors (Section 6.6 rules 3 and 4, FP4-8).
                client = open_client_db(ctx)
                try:
                    reactions = federation_client_store.count_object_reactions(client, [row.public_id for row in rows])
                    # The approved quotes of each document (unit FP4-9Q).
                    quotes = federation_quotes_store.count_approved_quotes(client, [row.public_id for row in rows])
                    # The count is for the account that reads the list: it does not count an opinion that the severity ``limit`` hides from that account (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 8.3).
                    local_prefix = f"{ctx.config.public_origin.rstrip('/')}/"
                    opinions = federation_opinions_store.count_visible_opinions(client, all_public_ids, origin=ctx.config.public_origin, hides_author=lambda author: not author.startswith(local_prefix) and federation_moderation.limit_hides(conn, client, account_id=account_id, author_iri=author))
                finally:
                    client.close()
            finally:
                conn.close()
            items: list[dict[str, Any]] = []
            for row in rows:
                renditions = [{"template": PRIMARY_RENDITION_TEMPLATE, "public_id": str(row.public_id), "score": scores[row.public_id], "opinions": opinions[row.public_id]}] + [{"template": r.template, "public_id": str(r.public_id), "score": scores[r.public_id], "opinions": opinions[r.public_id]} for r in rendition_rows[row.public_id]]
                plus_ones = [{"template": item["template"], "score": item["score"]} for item in renditions]
                items.append({"id": str(row.public_id), "kb_id": row.kb_id, "document_id": row.document_id, "published_at": row.published_at, "updated_at": row.updated_at, "likes": reactions[row.public_id]["like"], "announces": reactions[row.public_id]["announce"], "quotes": quotes[row.public_id], "plus_ones": plus_ones, "renditions": renditions, "opinions": sum(int(item["opinions"]) for item in renditions)})
            return {
                "total": total,
                "items": items,
                "next_max_id": str(rows[-1].public_id) if len(rows) == query.limit else None,
            }

        data = await asyncio.to_thread(_fetch)
        return not_found() if data is None else JSONResponse(data, headers=_NO_STORE)

    async def remote_render_fallback(request: Request) -> Response:
        """The body of an item on the app origin (Section 8 rule 5). With a ``usercontent`` host this path does not exist here: the body renders on that origin only."""
        account_id = _owner_account_id(request)
        item_id = _item_id(request)
        if account_id is None or item_id is None or _usercontent_origin() is not None:
            return not_found()
        item = await asyncio.to_thread(usercontent.load_remote_item, ctx.db_file, item_id)
        token = request.query_params.get("t", "")
        if item is None or item["account_id"] != account_id or not usercontent.verify_remote_token(token, account_id, item_id, secret_service=getattr(ctx.settings, "secret_service", None)):
            return not_found()
        # Section 9.1 rule 1: the media comes from the media host, or from this origin when the server has no media host (development).
        media_origin = _media_origin()
        media_url = usercontent.remote_media_urls(ctx.db_file, account_id=account_id, content_html=item["content_html"], attachments=item["attachments"], media_base=media_origin or "", secret_service=getattr(ctx.settings, "secret_service", None))
        return usercontent.remote_item_response(content_html=item["content_html"], attachments=item["attachments"], language=item["language"], frame_ancestors="'self'", extra_headers={"x-frame-options": "SAMEORIGIN"}, media_url=media_url, media_source=media_origin or "'self'")

    def _media_origin() -> str | None:
        roles = ctx.config.host_roles
        return None if roles is None else roles.origin("media")

    _proxy_holder: list[Any] = []

    def _media_proxy() -> Any:
        if not _proxy_holder:
            from ...federation.media_proxy import MediaProxy
            from ...store.media import get_media_store

            _proxy_holder.append(MediaProxy(ctx.settings, get_media_store(ctx.settings)))
        return _proxy_holder[0]

    async def remote_media_fallback(request: Request) -> Response:
        """Remote media on the app origin (Section 9.1), only for a server without a media host. With a media host this path does not exist here. Public capability tokens (account_id=0) are allowed publicly; account-scoped tokens require the matching owner session."""
        from ...federation.media_proxy import proxy_response, verify_media_token

        url_hash = request.path_params.get("url_hash", "")
        if _media_origin() is not None:
            return not_found()
        token_acct = verify_media_token(request.query_params.get("t", ""), url_hash, secret_service=getattr(ctx.settings, "secret_service", None))
        if token_acct is None:
            return not_found()
        if token_acct > 0:
            owner_principal = await resolve_optional_session_principal(ctx.config, request.scope)
            if owner_principal is None or owner_principal.scope != "owner" or owner_principal.account_id != token_acct:
                return not_found()
        return proxy_response(await _media_proxy().serve(url_hash, request.headers.get("range")))

    return [
        Route(FEDERATION_TIMELINE_API_PATH, federation_timeline_get, methods=["GET"]),
        Route(FEDERATION_TIMELINE_API_PATH + "/{item_id}", federation_timeline_item_get, methods=["GET"]),
        Route(FEDERATION_TIMELINE_API_PATH + "/{item_id}", federation_timeline_item_patch, methods=["PATCH"]),
        Route(FEDERATION_TIMELINE_API_PATH + "/{item_id}/context", federation_timeline_context_post, methods=["POST"]),
        Route(FEDERATION_OBJECTS_API_PATH, federation_objects_get, methods=["GET"]),
        Route(REMOTE_RENDER_PATH + "/{item_id}", remote_render_fallback, methods=["GET"]),
        Route(REMOTE_MEDIA_PATH + "/{url_hash}", remote_media_fallback, methods=["GET", "HEAD"]),
        Route(FEDERATION_PUBLISH_API_PATH, federation_publish_post, methods=["POST"]),
        Route(FEDERATION_PUBLISH_PREVIEW_API_PATH, federation_publish_preview_get, methods=["GET"]),
        Route(FEDERATION_WITHDRAW_API_PATH, federation_withdraw_post, methods=["POST"]),
        Route(ADMIN_FEDERATION_API_PATH, admin_federation_get, methods=["GET"]),
        Route(ADMIN_FEDERATION_READING_API_PATH, admin_reading_get, methods=["GET"]),
        Route(ADMIN_FEDERATION_READING_API_PATH, admin_reading_put, methods=["PUT"]),
        Route(FEDERATION_FOLLOWING_API_PATH, federation_following_get, methods=["GET"]),
        Route(FEDERATION_FOLLOWING_API_PATH, federation_following_post, methods=["POST"]),
        Route(FEDERATION_FOLLOWING_API_PATH + "/{following_id}", federation_following_delete, methods=["DELETE"]),
        Route(ADMIN_FEDERATION_PATH, admin_federation_page, methods=["GET"]),
        Route(FEDERATION_STATUS_API_PATH, federation_status_get, methods=["GET"]),
        Route(FEDERATION_FOLLOWERS_API_PATH, federation_followers_get, methods=["GET"]),
        Route(FEDERATION_FOLLOWERS_API_PATH, federation_followers_delete, methods=["DELETE"]),
    ]
