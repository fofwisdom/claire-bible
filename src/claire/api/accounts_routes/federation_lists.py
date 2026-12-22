"""Owner BFF routes for ActivityPub lists, saved social views, direct conversations, social activity, and read markers.

All routes require scope ``owner`` (``surface="any"``) and return ``Cache-Control: no-store``.
Foreign or unknown record IDs fail closed with HTTP 404.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ...accounts import connections
from ...federation import portable
from ...store import accounts as accounts_store
from ...store import federation as federation_store
from ...store import federation_client as client_store
from ...store import federation_lists as lists_store
from ...store import mastodon_api as mastodon_store
from ..principal import request_principal
from ..security import read_json_body
from . import federation as federation_account_routes
from .common import AccountsContext, json_error, not_found, open_client_db, open_db

FEDERATION_LISTS_API_PATH = "/api/federation/lists"
FEDERATION_SAVED_VIEWS_API_PATH = "/api/federation/saved-views"
FEDERATION_CONVERSATIONS_API_PATH = "/api/federation/conversations"
FEDERATION_ACTIVITY_API_PATH = "/api/federation/activity"
FEDERATION_MARKERS_API_PATH = "/api/federation/markers"

_NO_STORE = {"Cache-Control": "no-store"}
_PAGE_DEFAULT = 40
_PAGE_MAX = 80
_ACTIVITY_TYPES = ("mention", "favourite", "reblog", "follow")
_LIST_FIELDS = {"title", "replies_policy", "exclusive"}
_VIEW_CREATE_FIELDS = {"title", "view_kind", "config", "position"}
_VIEW_PATCH_FIELDS = {"title", "config", "position"}
_MEMBER_BATCH_MAX = 100


def _digits(raw: str | None, *, max_len: int = 18) -> int | None:
    if raw is None or not (raw.isascii() and raw.isdigit() and raw[0] != "0" and len(raw) <= max_len):
        return None
    return int(raw)


def _activity_id(ts: float, row_id: int, tag: int) -> int:
    return (max(0, int(ts * 1000.0)) << 20) | ((row_id & 0x3FFFF) << 2) | tag


def _canonical_actor(conn: Any, origin: str, iri: str) -> str:
    pid = portable.local_actor_public_id(conn, origin.rstrip("/"), iri)
    return iri if pid is None else f"{origin.rstrip('/')}/ap/actors/{pid}"


def _enrich_actors(
    ctx: AccountsContext,
    conn: Any,
    client: Any,
    account_id: int,
    actor_iris: list[str],
) -> dict[str, dict[str, Any]]:
    """Build compact enriched actor views (``iri``, ``handle``, ``name``, ``avatar_url``, ``profile_url``, ``local``)."""
    unique = list(dict.fromkeys(iri for iri in actor_iris if iri))
    if not unique:
        return {}
    origin = ctx.config.public_origin.rstrip("/")
    handle_host = ctx.config.handle_host
    roles = ctx.config.host_roles
    media_base = (None if roles is None else roles.origin("media")) or ""
    secret_service = getattr(ctx.settings, "secret_service", None)

    local_map, _aliases = connections._resolve_local_accounts(conn, origin, unique)
    local_avatars = connections._local_avatar_urls(conn, list(local_map.values()), origin=origin)
    remote_iris = [iri for iri in unique if iri not in local_map]
    profiles = client_store.stored_actor_profiles(client, account_id, remote_iris, include_follows=True) if remote_iris else {}
    proxied = connections._proxy_avatar_map(
        ctx.db_file,
        token_account_id=account_id,
        profiles=profiles,
        origin=origin,
        media_base=media_base,
        secret_service=secret_service,
    ) if profiles else {}
    local_media_prefix = f"{origin}/media/federation/"

    out: dict[str, dict[str, Any]] = {}
    for iri in unique:
        local = local_map.get(iri)
        if local is not None:
            handle = f"@{local.username}@{handle_host}"
            out[iri] = {
                "iri": iri,
                "handle": handle,
                "name": local.display_name or local.username,
                "avatar_url": local_avatars.get(local.id),
                "profile_url": f"{origin}/@{local.username}/",
                "local": True,
            }
            continue
        prof = profiles.get(iri) or {}
        raw_icon = prof.get("icon")
        avatar_url: str | None = None
        if isinstance(raw_icon, str) and raw_icon.strip():
            icon_text = raw_icon.strip()
            avatar_url = icon_text if icon_text.startswith(local_media_prefix) else proxied.get(icon_text)
        handle = connections._safe_handle(prof.get("handle"))
        display_name = str(prof.get("name") or "").strip() or handle or iri
        out[iri] = {
            "iri": iri,
            "handle": handle,
            "name": display_name,
            "avatar_url": avatar_url,
            "profile_url": connections._safe_actor_url(prof.get("url"), iri, None, origin=origin),
            "local": False,
        }
    return out


def _group_direct_conversations(
    conn: Any,
    client: Any,
    *,
    account_id: int,
    own_actor_iri: str,
    origin: str,
) -> list[tuple[int, tuple[str, ...], list[client_store.TimelineItem]]]:
    """Group ``visibility='direct'`` items of ``account_id`` by canonical peer set, newest first."""
    rows = client.execute(
        f"SELECT {client_store._TIMELINE_COLUMNS} FROM federation_timeline_items WHERE account_id=? AND visibility='direct' ORDER BY id DESC",
        (account_id,),
    ).fetchall()
    if not rows:
        return []
    own_canonical = _canonical_actor(conn, origin, own_actor_iri)
    groups: dict[tuple[str, ...], list[client_store.TimelineItem]] = {}
    for row in rows:
        item = client_store._timeline_item(row)
        peers = tuple(
            sorted(
                {
                    _canonical_actor(conn, origin, p)
                    for p in (item.author_iri, *item.direct_recipients)
                    if p and _canonical_actor(conn, origin, p) != own_canonical
                }
            )
        )
        key = peers if peers else (own_canonical,)
        groups.setdefault(key, []).append(item)
    out = [(items[0].id, key, items) for key, items in groups.items()]
    out.sort(key=lambda entry: entry[0], reverse=True)
    return out


def routes(ctx: AccountsContext) -> list[Route]:
    origin = ctx.config.public_origin.rstrip("/")

    def _owner_account_id(request: Request) -> int | None:
        principal = request_principal(request)
        return principal.account_id if principal.scope == "owner" and principal.account_id is not None else None

    def _own_actor_iri(conn: Any, account_id: int) -> str | None:
        try:
            acc = accounts_store.AccountStore(conn).get(account_id)
        except accounts_store.AccountNotFound:
            return None
        return f"{origin}/ap/actors/{acc.public_id}"

    def _list_view(row: lists_store.FederationList, *, member_count: int, unread_count: int) -> dict[str, Any]:
        return {
            "id": str(row.id),
            "title": row.title,
            "replies_policy": row.replies_policy,
            "exclusive": row.exclusive,
            "member_count": member_count,
            "unread_count": unread_count,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }

    def _saved_view_dict(row: lists_store.SavedView) -> dict[str, Any]:
        return {
            "id": str(row.id),
            "title": row.title,
            "view_kind": row.view_kind,
            "config": dict(row.config),
            "position": row.position,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }

    def _matched_followed_actor_iri(conn: Any, client: Any, account_id: int, raw_iri: str) -> str | None:
        """Return the canonical stored actor IRI if ``account_id`` follows ``raw_iri`` (accepted or pending), else ``None``."""
        canonical = _canonical_actor(conn, origin, raw_iri)
        local_pid = portable.local_actor_public_id(conn, origin, canonical)
        if local_pid is not None:
            try:
                acc = accounts_store.AccountStore(conn).find_by_public_id(local_pid)
            except Exception:
                acc = None
            aliases = (
                portable.actor_iri_aliases(origin, acc.public_id, portable_did=acc.portable_did, portable_actor_path=acc.portable_actor_path, gateways=acc.portable_gateways)
                if acc is not None
                else {canonical}
            )
            marks = ",".join("?" for _ in aliases)
            row = client.execute(
                f"SELECT actor_iri FROM federation_following WHERE account_id=? AND state IN ('accepted', 'pending') AND actor_iri IN ({marks}) ORDER BY id DESC LIMIT 1",
                (account_id, *sorted(aliases)),
            ).fetchone()
            return None if row is None else canonical
        row = client.execute(
            "SELECT actor_iri FROM federation_following WHERE account_id=? AND state IN ('accepted', 'pending') AND actor_iri=? ORDER BY id DESC LIMIT 1",
            (account_id, canonical),
        ).fetchone()
        return None if row is None else str(row[0])

    # --- Lists CRUD ----------------------------------------------------------

    async def lists_get(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        member = request.query_params.get("member")
        if member is not None and (not member.startswith(("https://", "http://")) or len(member) > 2048):
            return json_error(400, "invalid_request")

        def _work() -> dict[str, Any]:
            conn = open_db(ctx)
            client = open_client_db(ctx)
            try:
                member_iri = None if member is None else _canonical_actor(conn, origin, member)
                rows = lists_store.list_lists(client, account_id, member_actor_iri=member_iri)
                ids_list = [r.id for r in rows]
                member_counts = lists_store.count_list_members(client, account_id, ids_list)
                unread_counts = lists_store.count_list_unread(client, account_id, rows, own_actor_iri=_own_actor_iri(conn, account_id))
                return {
                    "lists": [_list_view(r, member_count=member_counts.get(r.id, 0), unread_count=unread_counts.get(r.id, 0)) for r in rows],
                    "max_lists": lists_store.LIST_MAX_PER_ACCOUNT,
                }
            finally:
                client.close()
                conn.close()

        return JSONResponse(await asyncio.to_thread(_work), headers=_NO_STORE)

    async def lists_post(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        body = await read_json_body(request)
        if not body or set(body) - _LIST_FIELDS or "title" not in body:
            return json_error(400, "invalid_request", fields=sorted(_LIST_FIELDS))

        def _work() -> tuple[int, dict[str, Any]]:
            client = open_client_db(ctx)
            try:
                try:
                    created = lists_store.create_list(
                        client,
                        account_id=account_id,
                        title=body["title"],
                        replies_policy=body.get("replies_policy", "list"),
                        exclusive=body.get("exclusive", False),
                        now=time.time(),
                    )
                except ValueError as exc:
                    code = str(exc)
                    return (409 if code == "max_lists_reached" else 400), {"error": code}
                client.commit()
                return 201, {"list": _list_view(created, member_count=0, unread_count=0)}
            finally:
                client.close()

        status, data = await asyncio.to_thread(_work)
        return JSONResponse(data, status_code=status, headers=_NO_STORE)

    async def list_item_get(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        list_id = _digits(request.path_params.get("list_id"))
        if list_id is None:
            return json_error(404, "list_not_found")

        def _work() -> tuple[int, dict[str, Any]]:
            conn = open_db(ctx)
            client = open_client_db(ctx)
            try:
                found = lists_store.get_list(client, account_id, list_id)
                if found is None:
                    return 404, {"error": "list_not_found"}
                m_cnt = lists_store.count_list_members(client, account_id, [found.id]).get(found.id, 0)
                u_cnt = lists_store.count_list_unread(client, account_id, [found], own_actor_iri=_own_actor_iri(conn, account_id)).get(found.id, 0)
                return 200, {"list": _list_view(found, member_count=m_cnt, unread_count=u_cnt)}
            finally:
                client.close()
                conn.close()

        status, data = await asyncio.to_thread(_work)
        return JSONResponse(data, status_code=status, headers=_NO_STORE)

    async def list_item_patch(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        list_id = _digits(request.path_params.get("list_id"))
        if list_id is None:
            return json_error(404, "list_not_found")
        body = await read_json_body(request)
        if not body or set(body) - _LIST_FIELDS:
            return json_error(400, "invalid_request", fields=sorted(_LIST_FIELDS))

        def _work() -> tuple[int, dict[str, Any]]:
            conn = open_db(ctx)
            client = open_client_db(ctx)
            try:
                try:
                    updated = lists_store.update_list(
                        client,
                        account_id,
                        list_id,
                        title=body["title"] if "title" in body else None,
                        replies_policy=body["replies_policy"] if "replies_policy" in body else None,
                        exclusive=body["exclusive"] if "exclusive" in body else None,
                        now=time.time(),
                    )
                except ValueError as exc:
                    return 400, {"error": str(exc)}
                if updated is None:
                    return 404, {"error": "list_not_found"}
                client.commit()
                m_cnt = lists_store.count_list_members(client, account_id, [updated.id]).get(updated.id, 0)
                u_cnt = lists_store.count_list_unread(client, account_id, [updated], own_actor_iri=_own_actor_iri(conn, account_id)).get(updated.id, 0)
                return 200, {"list": _list_view(updated, member_count=m_cnt, unread_count=u_cnt)}
            finally:
                client.close()
                conn.close()

        status, data = await asyncio.to_thread(_work)
        return JSONResponse(data, status_code=status, headers=_NO_STORE)

    async def list_item_delete(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        list_id = _digits(request.path_params.get("list_id"))
        if list_id is None:
            return json_error(404, "list_not_found")

        def _work() -> tuple[int, dict[str, Any]]:
            client = open_client_db(ctx)
            try:
                if not lists_store.delete_list(client, account_id, list_id):
                    return 404, {"error": "list_not_found"}
                client.commit()
                return 200, {"deleted": True, "id": str(list_id)}
            finally:
                client.close()

        status, data = await asyncio.to_thread(_work)
        return JSONResponse(data, status_code=status, headers=_NO_STORE)

    async def list_members_get(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        list_id = _digits(request.path_params.get("list_id"))
        if list_id is None:
            return json_error(404, "list_not_found")
        raw_limit = request.query_params.get("limit", str(_PAGE_DEFAULT))
        raw_offset = request.query_params.get("offset", "0")
        if not (raw_limit.isascii() and raw_limit.isdigit()) or not (raw_offset.isascii() and raw_offset.isdigit()):
            return json_error(400, "invalid_request")
        limit = int(raw_limit)
        offset = int(raw_offset)
        if limit == 0:
            limit = lists_store.LIST_MAX_MEMBERS
        elif not (1 <= limit <= _PAGE_MAX):
            return json_error(400, "invalid_request")
        if offset > lists_store.LIST_MAX_MEMBERS:
            return json_error(400, "invalid_request")

        def _work() -> tuple[int, dict[str, Any]]:
            conn = open_db(ctx)
            client = open_client_db(ctx)
            try:
                if lists_store.get_list(client, account_id, list_id) is None:
                    return 404, {"error": "list_not_found"}
                total = lists_store.count_list_members(client, account_id, [list_id]).get(list_id, 0)
                members = lists_store.list_members(client, account_id, list_id, limit=limit, offset=offset)
                iris = [m.actor_iri for m in members]
                enriched = _enrich_actors(ctx, conn, client, account_id, iris)
                follows = client_store.following_by_actor_iris(client, account_id, iris)
                items = []
                for m in members:
                    info = enriched.get(m.actor_iri) or {"iri": m.actor_iri, "handle": None, "name": m.actor_iri, "avatar_url": None, "profile_url": m.actor_iri, "local": False}
                    follow = follows.get(m.actor_iri)
                    items.append({
                        "actor_iri": m.actor_iri,
                        "handle": info["handle"],
                        "display_name": info["name"],
                        "avatar_url": info["avatar_url"],
                        "profile_url": info["profile_url"],
                        "local": info["local"],
                        "following_state": None if follow is None else follow.state,
                        "added_at": m.added_at,
                    })
                next_offset = offset + len(items) if offset + len(items) < total else None
                return 200, {"list_id": str(list_id), "total": total, "items": items, "next_offset": next_offset}
            finally:
                client.close()
                conn.close()

        status, data = await asyncio.to_thread(_work)
        return JSONResponse(data, status_code=status, headers=_NO_STORE)

    async def list_members_post(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        list_id = _digits(request.path_params.get("list_id"))
        if list_id is None:
            return json_error(404, "list_not_found")
        body = await read_json_body(request)
        raw_iris = body.get("actor_iris") if set(body) == {"actor_iris"} else None
        if not isinstance(raw_iris, list) or not raw_iris or len(raw_iris) > _MEMBER_BATCH_MAX or any(not isinstance(v, str) or not v.strip() for v in raw_iris):
            return json_error(400, "invalid_request", fields=["actor_iris"])

        def _work() -> tuple[int, dict[str, Any]]:
            conn = open_db(ctx)
            client = open_client_db(ctx)
            try:
                if lists_store.get_list(client, account_id, list_id) is None:
                    return 404, {"error": "list_not_found"}
                resolved: list[str] = []
                for raw in raw_iris:
                    iri = raw.strip()
                    if not iri.startswith(("https://", "http://")) or len(iri) > 2048:
                        return 400, {"error": "invalid_actor"}
                    matched = _matched_followed_actor_iri(conn, client, account_id, iri)
                    if matched is None:
                        return 422, {"error": "actor_not_followed", "actor_iri": iri}
                    resolved.append(matched)
                try:
                    added = lists_store.add_list_members(client, account_id, list_id, resolved, now=time.time())
                except ValueError as exc:
                    code = str(exc)
                    return (409 if code == "max_list_members_reached" else 400), {"error": code}
                client.commit()
                count = lists_store.count_list_members(client, account_id, [list_id]).get(list_id, 0)
                return 200, {"added": added, "member_count": count}
            finally:
                client.close()
                conn.close()

        status, data = await asyncio.to_thread(_work)
        return JSONResponse(data, status_code=status, headers=_NO_STORE)

    async def list_members_delete(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        list_id = _digits(request.path_params.get("list_id"))
        if list_id is None:
            return json_error(404, "list_not_found")
        body = await read_json_body(request)
        raw_iris = body.get("actor_iris") if set(body) == {"actor_iris"} else None
        if not isinstance(raw_iris, list) or not raw_iris or len(raw_iris) > _MEMBER_BATCH_MAX or any(not isinstance(v, str) or not v.strip() for v in raw_iris):
            return json_error(400, "invalid_request", fields=["actor_iris"])

        def _work() -> tuple[int, dict[str, Any]]:
            conn = open_db(ctx)
            client = open_client_db(ctx)
            try:
                if lists_store.get_list(client, account_id, list_id) is None:
                    return 404, {"error": "list_not_found"}
                canonical_iris: list[str] = []
                for raw in raw_iris:
                    iri = raw.strip()
                    if not iri.startswith(("https://", "http://")) or len(iri) > 2048:
                        return 400, {"error": "invalid_actor"}
                    canonical_iris.append(_canonical_actor(conn, origin, iri))
                try:
                    removed = lists_store.remove_list_members(client, account_id, list_id, canonical_iris, now=time.time())
                except ValueError as exc:
                    return 400, {"error": str(exc)}
                client.commit()
                count = lists_store.count_list_members(client, account_id, [list_id]).get(list_id, 0)
                return 200, {"removed": removed, "member_count": count}
            finally:
                client.close()
                conn.close()

        status, data = await asyncio.to_thread(_work)
        return JSONResponse(data, status_code=status, headers=_NO_STORE)

    # --- Saved Social Views CRUD ---------------------------------------------

    async def saved_views_get(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()

        def _work() -> dict[str, Any]:
            client = open_client_db(ctx)
            try:
                rows = lists_store.list_saved_views(client, account_id)
                return {"views": [_saved_view_dict(r) for r in rows], "max_views": lists_store.SAVED_VIEW_MAX_PER_ACCOUNT}
            finally:
                client.close()

        return JSONResponse(await asyncio.to_thread(_work), headers=_NO_STORE)

    async def saved_views_post(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        body = await read_json_body(request)
        if not body or set(body) - _VIEW_CREATE_FIELDS or not {"title", "view_kind", "config"} <= set(body):
            return json_error(400, "invalid_request", fields=sorted(_VIEW_CREATE_FIELDS))

        def _work() -> tuple[int, dict[str, Any]]:
            client = open_client_db(ctx)
            try:
                cfg = body["config"]
                if body.get("view_kind") == "filter" and isinstance(cfg, dict) and cfg.get("list_id") is not None:
                    lid = _digits(str(cfg["list_id"]))
                    if lid is None or lists_store.get_list(client, account_id, lid) is None:
                        return 404, {"error": "list_not_found"}
                try:
                    created = lists_store.create_saved_view(
                        client,
                        account_id=account_id,
                        title=body["title"],
                        view_kind=body["view_kind"],
                        config=cfg,
                        position=body.get("position"),
                        now=time.time(),
                    )
                except ValueError as exc:
                    code = str(exc)
                    return (409 if code == "max_saved_views_reached" else 400), {"error": code}
                client.commit()
                return 201, {"view": _saved_view_dict(created)}
            finally:
                client.close()

        status, data = await asyncio.to_thread(_work)
        return JSONResponse(data, status_code=status, headers=_NO_STORE)

    async def saved_view_patch(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        view_id = _digits(request.path_params.get("view_id"))
        if view_id is None:
            return json_error(404, "saved_view_not_found")
        body = await read_json_body(request)
        if not body or set(body) - _VIEW_PATCH_FIELDS:
            return json_error(400, "invalid_request", fields=sorted(_VIEW_PATCH_FIELDS))

        def _work() -> tuple[int, dict[str, Any]]:
            client = open_client_db(ctx)
            try:
                existing = lists_store.get_saved_view(client, account_id, view_id)
                if existing is None:
                    return 404, {"error": "saved_view_not_found"}
                cfg = body.get("config")
                if existing.view_kind == "filter" and isinstance(cfg, dict) and cfg.get("list_id") is not None:
                    lid = _digits(str(cfg["list_id"]))
                    if lid is None or lists_store.get_list(client, account_id, lid) is None:
                        return 404, {"error": "list_not_found"}
                try:
                    updated = lists_store.update_saved_view(
                        client,
                        account_id,
                        view_id,
                        title=body["title"] if "title" in body else None,
                        config=body["config"] if "config" in body else None,
                        position=body["position"] if "position" in body else None,
                        now=time.time(),
                    )
                except ValueError as exc:
                    return 400, {"error": str(exc)}
                assert updated is not None
                client.commit()
                return 200, {"view": _saved_view_dict(updated)}
            finally:
                client.close()

        status, data = await asyncio.to_thread(_work)
        return JSONResponse(data, status_code=status, headers=_NO_STORE)

    async def saved_view_delete(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        view_id = _digits(request.path_params.get("view_id"))
        if view_id is None:
            return json_error(404, "saved_view_not_found")

        def _work() -> tuple[int, dict[str, Any]]:
            client = open_client_db(ctx)
            try:
                if not lists_store.delete_saved_view(client, account_id, view_id):
                    return 404, {"error": "saved_view_not_found"}
                client.commit()
                return 200, {"deleted": True, "id": str(view_id)}
            finally:
                client.close()

        status, data = await asyncio.to_thread(_work)
        return JSONResponse(data, status_code=status, headers=_NO_STORE)

    # --- Direct Conversations ------------------------------------------------

    def _serialize_conversations(
        conn: Any,
        client: Any,
        account_id: int,
        groups: list[tuple[int, tuple[str, ...], list[client_store.TimelineItem]]],
    ) -> list[dict[str, Any]]:
        if not groups:
            return []
        peer_iris = sorted({iri for _cid, peers, _items in groups for iri in peers})
        actors = _enrich_actors(ctx, conn, client, account_id, peer_iris)
        last_items = [items[0] for _cid, _peers, items in groups]
        serialized = federation_account_routes.serialize_timeline_items(ctx, conn, client, account_id, last_items)
        out: list[dict[str, Any]] = []
        for (conv_id, peers, items), last_view in zip(groups, serialized):
            out.append({
                "id": str(conv_id),
                "unread": any(item.unread for item in items),
                "unread_count": sum(1 for item in items if item.unread),
                "message_count": len(items),
                "accounts": [
                    {
                        "iri": iri,
                        "handle": (actors.get(iri) or {}).get("handle"),
                        "name": (actors.get(iri) or {}).get("name") or iri,
                        "avatar_url": (actors.get(iri) or {}).get("avatar_url"),
                    }
                    for iri in peers
                ],
                "last_item": last_view,
            })
        return out

    async def conversations_get(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        raw_limit = request.query_params.get("limit", str(_PAGE_DEFAULT))
        raw_max = request.query_params.get("max_id")
        if not (raw_limit.isascii() and raw_limit.isdigit() and 1 <= int(raw_limit) <= _PAGE_MAX):
            return json_error(400, "invalid_request")
        max_id = None if raw_max is None or raw_max == "" else _digits(raw_max)
        if raw_max is not None and raw_max != "" and max_id is None:
            return json_error(400, "invalid_request")
        limit = int(raw_limit)

        def _work() -> dict[str, Any]:
            conn = open_db(ctx)
            client = open_client_db(ctx)
            try:
                own_iri = _own_actor_iri(conn, account_id)
                if own_iri is None:
                    return {"conversations": [], "next_max_id": None}
                groups = _group_direct_conversations(conn, client, account_id=account_id, own_actor_iri=own_iri, origin=origin)
                if max_id is not None:
                    groups = [entry for entry in groups if entry[0] < max_id]
                has_more = len(groups) > limit
                page = groups[:limit]
                serialized = _serialize_conversations(conn, client, account_id, page)
                return {"conversations": serialized, "next_max_id": serialized[-1]["id"] if has_more and serialized else None}
            finally:
                client.close()
                conn.close()

        return JSONResponse(await asyncio.to_thread(_work), headers=_NO_STORE)

    async def conversation_read_post(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        conv_id = _digits(request.path_params.get("conversation_id"))
        if conv_id is None:
            return json_error(404, "conversation_not_found")

        def _work() -> tuple[int, dict[str, Any]]:
            conn = open_db(ctx)
            client = open_client_db(ctx)
            try:
                own_iri = _own_actor_iri(conn, account_id)
                if own_iri is None:
                    return 404, {"error": "conversation_not_found"}
                groups = _group_direct_conversations(conn, client, account_id=account_id, own_actor_iri=own_iri, origin=origin)
                matched = next((entry for entry in groups if any(item.id == conv_id for item in entry[2])), None)
                if matched is None:
                    return 404, {"error": "conversation_not_found"}
                item_ids = [item.id for item in matched[2]]
                marks = ",".join("?" for _ in item_ids)
                client.execute(f"UPDATE federation_timeline_items SET unread=0 WHERE account_id=? AND id IN ({marks})", (account_id, *item_ids))
                client.commit()
                refreshed_groups = _group_direct_conversations(conn, client, account_id=account_id, own_actor_iri=own_iri, origin=origin)
                refreshed_entry = next((entry for entry in refreshed_groups if entry[0] == matched[0]), None)
                if refreshed_entry is None:
                    return 404, {"error": "conversation_not_found"}
                return 200, {"conversation": _serialize_conversations(conn, client, account_id, [refreshed_entry])[0]}
            finally:
                client.close()
                conn.close()

        status, data = await asyncio.to_thread(_work)
        return JSONResponse(data, status_code=status, headers=_NO_STORE)

    async def conversation_delete(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        conv_id = _digits(request.path_params.get("conversation_id"))
        if conv_id is None:
            return json_error(404, "conversation_not_found")

        def _work() -> tuple[int, dict[str, Any]]:
            conn = open_db(ctx)
            client = open_client_db(ctx)
            try:
                own_iri = _own_actor_iri(conn, account_id)
                if own_iri is None:
                    return 404, {"error": "conversation_not_found"}
                groups = _group_direct_conversations(conn, client, account_id=account_id, own_actor_iri=own_iri, origin=origin)
                matched = next((entry for entry in groups if any(item.id == conv_id for item in entry[2])), None)
                if matched is None:
                    return 404, {"error": "conversation_not_found"}
                item_ids = [item.id for item in matched[2]]
                marks = ",".join("?" for _ in item_ids)
                client.execute(f"DELETE FROM federation_timeline_items WHERE account_id=? AND visibility='direct' AND id IN ({marks})", (account_id, *item_ids))
                client.commit()
                return 200, {"deleted": True, "id": str(matched[0])}
            finally:
                client.close()
                conn.close()

        status, data = await asyncio.to_thread(_work)
        return JSONResponse(data, status_code=status, headers=_NO_STORE)

    # --- ActivityPub Social Activity Feed ------------------------------------

    async def activity_get(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        params = request.query_params
        raw_limit = params.get("limit", str(_PAGE_DEFAULT))
        raw_max = params.get("max_id")
        if not (raw_limit.isascii() and raw_limit.isdigit() and 1 <= int(raw_limit) <= _PAGE_MAX):
            return json_error(400, "invalid_request")
        max_id = None if raw_max is None or raw_max == "" else _digits(raw_max, max_len=19)
        if raw_max is not None and raw_max != "" and max_id is None:
            return json_error(400, "invalid_request")
        raw_types: list[str] = []
        for val in params.getlist("types") + params.getlist("types[]"):
            for part in val.split(","):
                cleaned = part.strip()
                if cleaned:
                    raw_types.append(cleaned)
        if any(kind not in _ACTIVITY_TYPES for kind in raw_types):
            return json_error(400, "invalid_request")
        enabled = set(raw_types) if raw_types else set(_ACTIVITY_TYPES)
        limit = int(raw_limit)

        def _work() -> dict[str, Any]:
            conn = open_db(ctx)
            client = open_client_db(ctx)
            try:
                events: list[tuple[int, str, float, str, Any]] = []
                if "mention" in enabled:
                    m_rows = client.execute(
                        f"SELECT {client_store._TIMELINE_COLUMNS} FROM federation_timeline_items WHERE account_id=? AND mention=1 AND visibility!='kb' ORDER BY received_at DESC, id DESC",
                        (account_id,),
                    ).fetchall()
                    for row in m_rows:
                        item = client_store._timeline_item(row)
                        events.append((_activity_id(item.received_at, item.id, 0), "mention", item.received_at, item.author_iri, item))
                if "favourite" in enabled or "reblog" in enabled:
                    rx_kinds: list[str] = []
                    if "favourite" in enabled:
                        rx_kinds.append("like")
                    if "reblog" in enabled:
                        rx_kinds.append("announce")
                    marks = ",".join("?" for _ in rx_kinds)
                    r_rows = client.execute(
                        f"SELECT rowid, object_public_id, kind, actor_iri, received_at FROM federation_object_reactions WHERE account_id=? AND kind IN ({marks}) ORDER BY received_at DESC, rowid DESC",
                        (account_id, *rx_kinds),
                    ).fetchall()
                    for row in r_rows:
                        rowid = int(row[0])
                        obj_pid = int(row[1])
                        r_kind = str(row[2])
                        n_kind = "favourite" if r_kind == "like" else "reblog"
                        tag = 1 if r_kind == "like" else 2
                        ts = float(row[4])
                        events.append((_activity_id(ts, rowid, tag), n_kind, ts, str(row[3]), obj_pid))
                if "follow" in enabled:
                    f_rows = conn.execute(
                        "SELECT rowid, actor_iri, created_at FROM federation_followers WHERE account_id=? ORDER BY created_at DESC, rowid DESC",
                        (account_id,),
                    ).fetchall()
                    for row in f_rows:
                        rowid = int(row[0])
                        ts = float(row[2])
                        events.append((_activity_id(ts, rowid, 3), "follow", ts, str(row[1]), None))

                if max_id is not None:
                    events = [ev for ev in events if ev[0] < max_id]
                events.sort(key=lambda ev: ev[0], reverse=True)
                has_more = len(events) > limit
                selected = events[:limit]
                if not selected:
                    return {"items": [], "next_max_id": None}

                mention_items = [ev[4] for ev in selected if ev[1] == "mention"]
                reaction_pids = sorted({int(ev[4]) for ev in selected if ev[1] in ("favourite", "reblog")})
                reaction_iris = [f"{origin}/ap/objects/{pid}" for pid in reaction_pids]
                reaction_items_by_iri = client_store.items_by_object_iris(client, account_id, reaction_iris) if reaction_iris else {}
                all_items = [*mention_items, *reaction_items_by_iri.values()]
                serialized_items = federation_account_routes.serialize_timeline_items(ctx, conn, client, account_id, all_items)
                item_map = {item.id: view for item, view in zip(all_items, serialized_items)}
                actor_iris = [ev[3] for ev in selected]
                actors = _enrich_actors(ctx, conn, client, account_id, actor_iris)

                out: list[dict[str, Any]] = []
                for nid, kind, ts, actor_iri, payload in selected:
                    actor = actors.get(actor_iri) or {"iri": actor_iri, "handle": None, "name": actor_iri, "avatar_url": None}
                    account_view = {"iri": actor_iri, "handle": actor.get("handle"), "name": actor.get("name"), "avatar_url": actor.get("avatar_url")}
                    if kind == "mention":
                        out.append({
                            "id": str(nid),
                            "type": "mention",
                            "created_at": ts,
                            "account": account_view,
                            "item": item_map.get(payload.id),
                            "object_id": None,
                            "object_url": payload.object_iri,
                        })
                    elif kind in ("favourite", "reblog"):
                        pid = int(payload)
                        obj_url = f"{origin}/ap/objects/{pid}"
                        matched_item = reaction_items_by_iri.get(obj_url)
                        out.append({
                            "id": str(nid),
                            "type": kind,
                            "created_at": ts,
                            "account": account_view,
                            "item": None if matched_item is None else item_map.get(matched_item.id),
                            "object_id": str(pid),
                            "object_url": obj_url,
                        })
                    else:
                        out.append({
                            "id": str(nid),
                            "type": "follow",
                            "created_at": ts,
                            "account": account_view,
                            "item": None,
                            "object_id": None,
                            "object_url": None,
                        })
                return {"items": out, "next_max_id": out[-1]["id"] if has_more and out else None}
            finally:
                client.close()
                conn.close()

        return JSONResponse(await asyncio.to_thread(_work), headers=_NO_STORE)

    # --- Read Position Markers -----------------------------------------------

    def _marker_views(found: dict[str, tuple[int, int, float]]) -> dict[str, dict[str, Any]]:
        return {name: {"last_read_id": str(val[0]), "version": val[1], "updated_at": val[2]} for name, val in found.items()}

    async def markers_get(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        params = request.query_params
        names: list[str] = []
        for raw in params.getlist("timeline") + params.getlist("timeline[]") + params.getlist("timelines"):
            for part in raw.split(","):
                cleaned = part.strip()
                if cleaned:
                    names.append(cleaned)
        if names and any(name not in mastodon_store.MARKER_TIMELINES for name in names):
            return json_error(400, "invalid_request")
        wanted = names or list(mastodon_store.MARKER_TIMELINES)

        def _work() -> dict[str, Any]:
            client = open_client_db(ctx)
            try:
                return {"markers": _marker_views(mastodon_store.markers(client, account_id, wanted))}
            finally:
                client.close()

        return JSONResponse(await asyncio.to_thread(_work), headers=_NO_STORE)

    async def markers_post(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        body = await read_json_body(request)
        if not body or set(body) - set(mastodon_store.MARKER_TIMELINES):
            return json_error(400, "invalid_request", fields=list(mastodon_store.MARKER_TIMELINES))
        wanted: dict[str, int] = {}
        for name, entry in body.items():
            if not isinstance(entry, dict) or set(entry) != {"last_read_id"}:
                return json_error(400, "invalid_request")
            raw = entry["last_read_id"]
            if isinstance(raw, bool) or not isinstance(raw, (str, int)):
                return json_error(400, "invalid_request")
            text = str(raw)
            if not (text.isascii() and text.isdigit() and len(text) <= 19):
                return json_error(400, "invalid_request")
            wanted[name] = int(text)

        def _work() -> dict[str, Any]:
            client = open_client_db(ctx)
            try:
                now = time.time()
                for name, last_read_id in wanted.items():
                    mastodon_store.save_marker(client, account_id, name, last_read_id, now=now)
                client.commit()
                return {"markers": _marker_views(mastodon_store.markers(client, account_id, list(wanted)))}
            finally:
                client.close()

        return JSONResponse(await asyncio.to_thread(_work), headers=_NO_STORE)

    return [
        Route(FEDERATION_LISTS_API_PATH, lists_get, methods=["GET"]),
        Route(FEDERATION_LISTS_API_PATH, lists_post, methods=["POST"]),
        Route(FEDERATION_LISTS_API_PATH + "/{list_id}", list_item_get, methods=["GET"]),
        Route(FEDERATION_LISTS_API_PATH + "/{list_id}", list_item_patch, methods=["PATCH"]),
        Route(FEDERATION_LISTS_API_PATH + "/{list_id}", list_item_delete, methods=["DELETE"]),
        Route(FEDERATION_LISTS_API_PATH + "/{list_id}/members", list_members_get, methods=["GET"]),
        Route(FEDERATION_LISTS_API_PATH + "/{list_id}/members", list_members_post, methods=["POST"]),
        Route(FEDERATION_LISTS_API_PATH + "/{list_id}/members", list_members_delete, methods=["DELETE"]),
        Route(FEDERATION_SAVED_VIEWS_API_PATH, saved_views_get, methods=["GET"]),
        Route(FEDERATION_SAVED_VIEWS_API_PATH, saved_views_post, methods=["POST"]),
        Route(FEDERATION_SAVED_VIEWS_API_PATH + "/{view_id}", saved_view_patch, methods=["PATCH"]),
        Route(FEDERATION_SAVED_VIEWS_API_PATH + "/{view_id}", saved_view_delete, methods=["DELETE"]),
        Route(FEDERATION_CONVERSATIONS_API_PATH, conversations_get, methods=["GET"]),
        Route(FEDERATION_CONVERSATIONS_API_PATH + "/{conversation_id}/read", conversation_read_post, methods=["POST"]),
        Route(FEDERATION_CONVERSATIONS_API_PATH + "/{conversation_id}", conversation_delete, methods=["DELETE"]),
        Route(FEDERATION_ACTIVITY_API_PATH, activity_get, methods=["GET"]),
        Route(FEDERATION_MARKERS_API_PATH, markers_get, methods=["GET"]),
        Route(FEDERATION_MARKERS_API_PATH, markers_post, methods=["POST"]),
    ]
