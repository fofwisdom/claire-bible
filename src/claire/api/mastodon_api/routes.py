"""Routes of the Mastodon-compatible client API (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md unit ``FNU5``; current state: ``FEDERATION.md`` Section 41).

A client application of the Mastodon kind (the one that was observed is Flare) signs in with the OAuth server of Claire (``oauth.py``) and then uses these routes with its access token. The paths and the shapes are those of the documentation of the Mastodon API.

Rules of this module:

- **Token.** Each route with data of an account needs ``Authorization: Bearer`` with an access token whose audience is this API (``scopes.api_resource``). A token of the MCP resource and a session cookie are not valid here, and a token of this API is not valid on any other route of Claire (``security._validate_oauth_token`` checks the MCP resource). The routes are ``public`` in ``security.ROUTE_POLICY``; the check is here, because the answers of a refusal have the form of the Mastodon API (401 and 403 with ``{"error"}``), not the 404 of the Claire routes.
- **Scope.** Each route names the scope that it needs. A token without it gets 403.
- **One code path for a change.** A route that changes data calls the route function of Claire that the pages use (``_internal``): the note, the favourite, the boost, the bookmark, the follow, the vote, and the media upload have one set of rules, one set of tasks for the sidecar, and one path for an account of this server and an account of another server (RD30). This module makes no activity and no request to another server.
- **Reads** come from the stores of the federation client (``entities.Builder``).
- **No guess.** A function that Claire does not have is a route that does not exist (404), or an empty list when the list is really empty for each account (custom emojis, filters, lists, announcements).
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import json
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from starlette.datastructures import FormData, UploadFile
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Match, Route

from ...federation import media_daemon, media_images
from ...federation import notes as note_text
from ...store import accounts as accounts_store
from ...store import db as dbm
from ...store import federation as federation_store
from ...store import federation_blocks as blocks_store
from ...store import federation_client as client_store
from ...store import federation_lists as lists_store
from ...store import federation_notes as notes_store
from ...store import federation_polls as polls_store
from ...store import mastodon_api as api_store
from .. import federation_routes
from ..accounts_routes import federation as federation_account_routes
from ..accounts_routes import federation_lists as federation_list_routes
from ..accounts_routes import federation_lookup, federation_moderation, federation_notes, federation_profile
from ..accounts_routes.common import AccountsContext, open_client_db, open_db
from ..accounts_routes.console_federation_panels import actor_state
from ..oauth_cimd import _sanitize_client_name
from ..principal import PRINCIPAL_STATE_KEY, Principal
from ..security import client_ip
from . import redirects, scopes
from .entities import Builder, iso_time, item_id_of

__all__ = ["MASTODON_API_VERSION", "ROUTE_KEYS", "routes"]

_NO_STORE = {"Cache-Control": "no-store"}
_BEARER_RE = re.compile(r"Bearer[ \t]+([^ \t,]+)\Z", re.IGNORECASE)
# The form of the ID of a media upload in a path. A value of another form names no upload.
_MEDIA_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
_PAGE_DEFAULT = 20
_PAGE_MAX = 40
_APP_NAME_MAX = 120
_APP_WEBSITE_MAX = 2048
_APP_MAX_REDIRECT_URIS = 16
_APP_RATE_LIMIT = 60
# The version of the Mastodon API whose documented shapes these routes have. A client application reads it from ``/api/v1/instance`` and ``/api/v2/instance`` to select its requests; the software of this server is in the same text and in NodeInfo.
MASTODON_API_VERSION = "4.3.0"
_IDEMPOTENCY_SECONDS = 3600.0
_INSTANCE_SECONDS = 30.0
_IDEMPOTENCY_MAX = 2048


class _FormRequest(Request):
    """A request whose form is given: the upload route of Claire reads the file of a media upload of this API under its own field names."""

    def __init__(self, scope: Any, receive: Any, form: FormData) -> None:
        super().__init__(scope, receive)
        self._given_form = form

    async def form(self, **_kwargs: Any) -> FormData:  # ty: ignore[incompatible-method-override]
        # The route function awaits ``request.form()``. The method of Starlette returns an object that is awaitable and a context manager; this one is awaitable only.
        return self._given_form


class _Refused(Exception):
    def __init__(self, status: int, error: str) -> None:
        super().__init__(error)
        self.status, self.error = status, error


@dataclass(frozen=True, slots=True)
class _Caller:
    account: accounts_store.Account
    scope: str
    client_id: str
    client_name: str | None
    # The audit identifier of the token: the form of ``accounts._credential_id`` for an OAuth token (no token value).
    credential_id: str


def _error(status: int, error: str) -> JSONResponse:
    headers = dict(_NO_STORE)
    if status == 401:
        headers["WWW-Authenticate"] = 'Bearer realm="Mastodon-compatible client API", error="invalid_token"'
    return JSONResponse({"error": error}, status_code=status, headers=headers)


def _size_meta(width: Any, height: Any) -> dict[str, Any]:
    """The ``meta.original`` values of a media file with a known size, else an empty dict."""
    if not (isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0):
        return {}
    return {"width": width, "height": height, "size": f"{width}x{height}", "aspect": width / height}


def _flag(value: Any) -> bool:
    return value is True or (isinstance(value, str) and value.strip().lower() in ("1", "true", "t", "yes", "on"))


def _limit(raw: Any) -> int:
    text = str(raw or "")
    if not text:
        return _PAGE_DEFAULT
    if not (text.isascii() and text.isdigit()) or int(text) < 1:
        raise _Refused(400, "invalid_limit")
    return min(int(text), _PAGE_MAX)


def _cursor(raw: Any) -> int | None:
    """An item ID of a cursor parameter (``max_id``, ``since_id``, ``min_id``), in one of the two forms of a status ID."""
    if raw is None or raw == "":
        return None
    parsed = item_id_of(str(raw))
    if parsed is None:
        raise _Refused(400, "invalid_cursor")
    return parsed[0]


def _notif_cursor(raw: Any) -> int | None:
    """A monotonic numeric cursor ID for notifications."""
    if raw is None or raw == "":
        return None
    text = str(raw)
    if not (text.isascii() and text.isdigit() and text[0] != "0" and len(text) <= 19):
        raise _Refused(400, "invalid_cursor")
    return int(text)


def _notif_id(ts: float, row_id: int, tag: int) -> int:
    return (max(0, int(ts * 1000.0)) << 20) | ((row_id & 0x3FFFF) << 2) | tag


# Path templates and methods of this module, for ``security.ROUTE_POLICY`` (each is a public system route; the token check is in the handler).
ROUTE_KEYS: tuple[tuple[str, str], ...] = (
    ("GET", "/api/v1/instance"),
    ("GET", "/api/v2/instance"),
    ("GET", "/api/v1/custom_emojis"),
    ("POST", "/api/v1/apps"),
    ("GET", "/api/v1/apps/verify_credentials"),
    ("GET", "/api/v1/accounts/verify_credentials"),
    ("PATCH", "/api/v1/accounts/update_credentials"),
    ("GET", "/api/v1/accounts/relationships"),
    ("GET", "/api/v1/accounts/lookup"),
    ("GET", "/api/v1/blocks"),
    ("GET", "/api/v1/accounts/{account_id}"),
    ("GET", "/api/v1/accounts/{account_id}/statuses"),
    ("GET", "/api/v1/accounts/{account_id}/followers"),
    ("GET", "/api/v1/accounts/{account_id}/following"),
    ("GET", "/api/v1/accounts/{account_id}/lists"),
    ("POST", "/api/v1/accounts/{account_id}/follow"),
    ("POST", "/api/v1/accounts/{account_id}/unfollow"),
    ("POST", "/api/v1/accounts/{account_id}/block"),
    ("POST", "/api/v1/accounts/{account_id}/unblock"),
    ("GET", "/api/v1/timelines/home"),
    ("GET", "/api/v1/timelines/list/{list_id}"),
    ("GET", "/api/v1/timelines/tag/{hashtag}"),
    ("GET", "/api/v1/conversations"),
    ("POST", "/api/v1/conversations/{conversation_id}/read"),
    ("DELETE", "/api/v1/conversations/{conversation_id}"),
    ("GET", "/api/v1/markers"),
    ("POST", "/api/v1/markers"),
    ("GET", "/api/v1/notifications"),
    ("GET", "/api/v1/bookmarks"),
    ("GET", "/api/v1/favourites"),
    ("GET", "/api/v1/filters"),
    ("GET", "/api/v2/filters"),
    ("GET", "/api/v1/lists"),
    ("POST", "/api/v1/lists"),
    ("GET", "/api/v1/lists/{list_id}"),
    ("PUT", "/api/v1/lists/{list_id}"),
    ("DELETE", "/api/v1/lists/{list_id}"),
    ("GET", "/api/v1/lists/{list_id}/accounts"),
    ("POST", "/api/v1/lists/{list_id}/accounts"),
    ("DELETE", "/api/v1/lists/{list_id}/accounts"),
    ("GET", "/api/v1/announcements"),
    ("GET", "/api/v1/follow_requests"),
    ("GET", "/api/v2/suggestions"),
    ("GET", "/api/v1/trends/tags"),
    ("GET", "/api/v1/trends/statuses"),
    ("GET", "/api/v1/trends/links"),
    ("GET", "/api/v1/preferences"),
    ("GET", "/api/v2/search"),
    ("POST", "/api/v1/statuses"),
    ("GET", "/api/v1/statuses/{status_id}"),
    ("PUT", "/api/v1/statuses/{status_id}"),
    ("DELETE", "/api/v1/statuses/{status_id}"),
    ("GET", "/api/v1/statuses/{status_id}/context"),
    ("POST", "/api/v1/statuses/{status_id}/favourite"),
    ("POST", "/api/v1/statuses/{status_id}/unfavourite"),
    ("POST", "/api/v1/statuses/{status_id}/reblog"),
    ("POST", "/api/v1/statuses/{status_id}/unreblog"),
    ("POST", "/api/v1/statuses/{status_id}/bookmark"),
    ("POST", "/api/v1/statuses/{status_id}/unbookmark"),
    ("POST", "/api/v1/statuses/{status_id}/pin"),
    ("POST", "/api/v1/statuses/{status_id}/unpin"),
    ("GET", "/api/v1/polls/{status_id}"),
    ("POST", "/api/v1/polls/{status_id}/votes"),
    ("POST", "/api/v1/media"),
    ("POST", "/api/v2/media"),
    ("GET", "/api/v1/media/{media_id}"),
    ("PUT", "/api/v1/media/{media_id}"),
)


def routes(ctx: AccountsContext) -> list[Route]:
    origin = ctx.config.public_origin.rstrip("/")
    resource = scopes.api_resource(origin)
    host = ctx.config.handle_host
    idempotency: OrderedDict[tuple[int, str], tuple[float, int]] = OrderedDict()
    idempotency_lock = threading.Lock()

    # --- Caller -------------------------------------------------------------------------------------

    async def _caller(request: Request, *needed: str) -> _Caller:
        """The account of the access token of the request. ``needed``: the token must have one of these scopes (no name: each token of this API passes)."""
        match = _BEARER_RE.match(request.headers.get("authorization", "").strip())
        if match is None:
            raise _Refused(401, "The access token is invalid")
        token = match.group(1)

        def _read() -> _Caller | None:
            conn = open_db(ctx)
            try:
                row = dbm.read_oauth_access_token(conn, token, resource=resource)
                if row is None:
                    return None
                try:
                    account = accounts_store.AccountStore(conn).get(int(row["account_id"]))
                except accounts_store.AccountNotFound:
                    return None
                if account.status not in accounts_store.CREDENTIAL_ACCEPTING_STATUSES:
                    return None
                return _Caller(account=account, scope=str(row["scope"]), client_id=str(row["client_id"]), client_name=row["client_name"], credential_id=hashlib.sha256(str(row["token_hash"]).encode("utf-8")).hexdigest()[:16])
            finally:
                conn.close()

        caller = await asyncio.to_thread(_read)
        if caller is None:
            raise _Refused(401, "The access token is invalid")
        if needed and not any(scopes.allows(caller.scope, name) for name in needed):
            raise _Refused(403, "This action is outside the authorized scopes")
        return caller

    def _handler(work: Any) -> Any:
        async def handler(request: Request) -> Response:
            try:
                return await work(request)
            except _Refused as refused:
                return _error(refused.status, refused.error)

        return handler

    async def _read(caller: _Caller, work: Any) -> Any:
        """Run ``work(builder)`` in a thread with the two database connections. ``client.db`` is committed: an answer can give a number to a new actor."""

        def _run() -> Any:
            conn = open_db(ctx)
            client = open_client_db(ctx)
            try:
                result = work(Builder(ctx, conn, client, caller.account))
                client.commit()
                return result
            finally:
                client.close()
                conn.close()

        return await asyncio.to_thread(_run)

    async def _params(request: Request) -> dict[str, Any]:
        """The parameters of a request from the query and from the body (form or JSON, the two forms of the Mastodon API). A name with ``[]`` gives a list under the name without it."""
        out: dict[str, Any] = {}
        for key in request.query_params.keys():
            values = request.query_params.getlist(key)
            if key.endswith("[]"):
                out[key[:-2]] = values
            else:
                out[key] = values[-1]
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if content_type == "application/json" or content_type.endswith("+json"):
                try:
                    body = json.loads((await request.body()) or b"{}")
                except (json.JSONDecodeError, UnicodeDecodeError):
                    raise _Refused(400, "invalid_json") from None
                if not isinstance(body, dict):
                    raise _Refused(400, "invalid_json")
                out.update(body)
            elif content_type in ("application/x-www-form-urlencoded", "multipart/form-data"):
                form = await request.form()
                for key in form.keys():
                    values = [value for value in form.getlist(key) if isinstance(value, str)]
                    if not values:
                        continue
                    if "[" in key[:-2] and key.endswith("]"):
                        # ``poll[options][]``, ``poll[expires_in]``, ``fields_attributes[0][name]``: one or two levels of nesting.
                        outer, inner = key[:-1].split("[", 1)
                        nested = out.setdefault(outer, {})
                        if isinstance(nested, dict):
                            if "][" in inner:
                                mid, leaf = inner.split("][", 1)
                                sub = nested.setdefault(mid, {})
                                if isinstance(sub, dict):
                                    if leaf == "":
                                        nested[mid] = values
                                    else:
                                        sub[leaf] = values[-1]
                            elif inner.endswith("]["):
                                nested[inner[:-2]] = values
                            else:
                                nested[inner] = values[-1]
                    elif key.endswith("[]"):
                        out[key[:-2]] = values
                    else:
                        out[key] = values[-1]
        return out

    async def _internal(request: Request, caller: _Caller, method: str, path: str, *, body: dict[str, Any] | None = None, form: FormData | None = None) -> tuple[int, dict[str, Any]]:
        """Call the route function of Claire for ``method`` and ``path`` as the owner of the account of the caller, and return its status and its JSON answer. ``body`` is the JSON body; ``form`` is the form of a media upload."""
        account = caller.account
        principal = Principal(account_id=account.id, server_role=account.role, scope="owner", channel="bearer", credential_id=caller.credential_id, locale=account.locale, entity_language=account.entity_language, time_zone=account.time_zone, time_zone_seen=account.time_zone_seen, client_id=caller.client_id)
        scope = dict(request.scope)
        scope.update({"method": method, "path": path, "raw_path": path.encode("ascii"), "query_string": b"", "headers": [(b"content-type", b"application/json")], "state": {**request.scope.get("state", {}), PRINCIPAL_STATE_KEY: principal}})
        endpoint = None
        for route in request.app.router.routes:
            if isinstance(route, Route):
                found, child = route.matches(scope)
                if found is Match.FULL:
                    scope.update(child)
                    endpoint = route.endpoint
                    break
        if endpoint is None:
            raise RuntimeError(f"no route of Claire for {method} {path}")
        payload = json.dumps(body or {}).encode("utf-8")

        async def receive() -> dict[str, Any]:
            return {"type": "http.request", "body": payload, "more_body": False}

        response = await endpoint(Request(scope, receive) if form is None else _FormRequest(scope, receive, form))
        raw = bytes(getattr(response, "body", b"") or b"")
        try:
            data = json.loads(raw) if raw else {}
        except (json.JSONDecodeError, UnicodeDecodeError):
            data = {}
        return int(response.status_code), data if isinstance(data, dict) else {}

    def _checked(result: tuple[int, dict[str, Any]], *ok: int) -> dict[str, Any]:
        """The answer of an internal call, or the refusal of Claire in the form of this API (the same status, and the error code of Claire as the text)."""
        status, data = result
        if status in (ok or (200, 201, 202)):
            return data
        raise _Refused(status if 400 <= status < 600 else 500, str(data.get("error") or "request_failed"))

    def _item(builder: Builder, raw_id: str) -> tuple[client_store.TimelineItem, str]:
        """The item of a status ID of a path and the form of the ID (``entities.item_id_of``). The form ``inner`` exists only for an item that a boost brought, and the form ``own_boost`` only for an item that the caller boosted."""
        parsed = item_id_of(raw_id)
        item = None if parsed is None else client_store.get_timeline_item(builder.client, builder.account.id, parsed[0])
        if item is None or parsed is None or item.visibility == "kb":
            raise _Refused(404, "Record not found")
        if parsed[1] == "inner" and item.announced_by_iri is None:
            raise _Refused(404, "Record not found")
        if parsed[1] == "own_boost" and not notes_store.item_flags(builder.client, builder.account.id, [item.id])[item.id]["boosted"]:
            raise _Refused(404, "Record not found")
        return item, parsed[1]

    def _status_of(builder: Builder, item: client_store.TimelineItem, form: str) -> dict[str, Any]:
        """The status entity of an item for the form of the ID that the request had."""
        return builder.own_boost(item) if form == "own_boost" else builder.status(item, plain=form == "inner")

    def _page(request: Request, entities: list[dict[str, Any]]) -> JSONResponse:
        """A list answer with the ``Link`` header of the Mastodon API: ``next`` gives the older entries, ``prev`` the newer ones. The cursor is the ``id`` of the last and of the first entry. A list without entries has no header."""
        headers = dict(_NO_STORE)
        if entities:
            base = f"{origin}{request.url.path}"
            kept = [(key, value) for key, value in request.query_params.multi_items() if key not in ("max_id", "since_id", "min_id")]
            headers["Link"] = f'<{base}?{urlencode([*kept, ("max_id", entities[-1]["id"])])}>; rel="next", <{base}?{urlencode([*kept, ("min_id", entities[0]["id"])])}>; rel="prev"'
        return JSONResponse(entities, headers=headers)

    # --- Server ------------------------------------------------------------------------------------

    instance_cache: dict[str, Any] = {}

    def _instance_data() -> dict[str, Any]:
        """The two values of the server data that come from the database, read one time in ``_INSTANCE_SECONDS`` at most: Flare asks for the server data for almost each character that a person types in its composer (observed, FEDERATION.md Section 41.1)."""
        now = time.monotonic()
        if instance_cache and now - instance_cache["at"] < _INSTANCE_SECONDS:
            return instance_cache["data"]
        conn = open_db(ctx)
        try:
            reading = client_store.get_reading_settings(conn)
            users = int(conn.execute("SELECT COUNT(*) FROM accounts WHERE status='active' AND username IS NOT NULL").fetchone()[0])
        finally:
            conn.close()
        data = {"note_max_chars": int(reading["note_max_chars"]), "users": users}
        instance_cache.update({"at": now, "data": data})
        return data

    def _version() -> str:
        return f"{MASTODON_API_VERSION} (compatible; {federation_routes.SOFTWARE_NAME} {federation_routes.software_version()})"

    def _media_limits() -> dict[str, Any]:
        return {
            "supported_mime_types": ["image/jpeg", "image/png", "image/gif", "image/webp", "image/avif", "image/heic", "image/heif", "video/mp4", "video/webm", "video/quicktime", "audio/mpeg", "audio/ogg", "audio/wav", "audio/flac", "audio/opus", "audio/aac", "audio/mp4"],
            "image_size_limit": media_images.NOTE_IMAGE_MAX_BYTES, "image_matrix_limit": media_images.MAX_IMAGE_PIXELS, "video_size_limit": media_daemon.VIDEO_MAX_BYTES, "video_frame_rate_limit": 120, "video_matrix_limit": 8_294_400,
        }

    def _poll_limits() -> dict[str, Any]:
        return {"max_options": polls_store.POLL_MAX_OPTIONS, "max_characters_per_option": polls_store.POLL_OPTION_MAX_CHARS, "min_expiration": polls_store.POLL_MIN_EXPIRY_SECONDS, "max_expiration": polls_store.POLL_MAX_EXPIRY_SECONDS}

    async def instance_v2(request: Request) -> Response:
        data = await asyncio.to_thread(_instance_data)
        site = str(getattr(ctx.settings, "site_name", "") or host)
        return JSONResponse({
            "domain": host, "title": site, "version": _version(), "source_url": f"https://github.com/{getattr(ctx.settings, 'github_repository', '') or 'fofwisdom/claire-bible'}", "description": "",
            "usage": {"users": {"active_month": data["users"]}}, "thumbnail": {"url": f"{origin}/static/icons/android-chrome-512x512.png"}, "icon": [{"src": f"{origin}/static/icons/android-chrome-192x192.png", "size": "192x192"}], "languages": [],
            "configuration": {
                # This server has no streaming endpoint. The address is the documented place of one, and a connection to it gets 404.
                "urls": {"streaming": f"wss://{ctx.config.expected_authority}"}, "vapid": {"public_key": ""}, "accounts": {"max_featured_tags": 0, "max_pinned_statuses": 5},
                "statuses": {"max_characters": data["note_max_chars"], "max_media_attachments": 4, "characters_reserved_per_url": 23},
                "media_attachments": _media_limits(), "polls": _poll_limits(), "translation": {"enabled": False},
            },
            "registrations": {"enabled": False, "approval_required": False, "message": None}, "api_versions": {"mastodon": 2}, "contact": {"email": "", "account": None}, "rules": [],
        }, headers={"Cache-Control": "public, max-age=300"})

    async def instance_v1(request: Request) -> Response:
        data = await asyncio.to_thread(_instance_data)
        site = str(getattr(ctx.settings, "site_name", "") or host)
        return JSONResponse({
            "uri": host, "title": site, "short_description": "", "description": "", "email": "", "version": _version(), "urls": {"streaming_api": f"wss://{ctx.config.expected_authority}"},
            "stats": {"user_count": data["users"], "status_count": 0, "domain_count": 0}, "thumbnail": f"{origin}/static/icons/android-chrome-512x512.png", "languages": [], "registrations": False, "approval_required": False, "invites_enabled": False,
            "configuration": {"accounts": {"max_featured_tags": 0}, "statuses": {"max_characters": data["note_max_chars"], "max_media_attachments": 4, "characters_reserved_per_url": 23}, "media_attachments": _media_limits(), "polls": _poll_limits()},
            "contact_account": None, "rules": [],
        }, headers={"Cache-Control": "public, max-age=300"})

    async def empty_list(request: Request) -> Response:
        """A list that is empty for each account of this server: Claire has no custom emojis, no filters, no announcements, no follow requests (a follow of an account of this server needs no approval), no follow suggestions, and no trends."""
        if request.url.path != "/api/v1/custom_emojis":
            await _caller(request)
        return JSONResponse([], headers=_NO_STORE)

    # --- Applications ------------------------------------------------------------------------------

    def _application(client: dict[str, Any], *, secret: str | None) -> dict[str, Any]:
        entity = {"id": str(client["client_id"]), "name": client["client_name"], "website": client.get("website"), "scopes": str(client.get("scopes") or scopes.DEFAULT_SCOPE).split(), "redirect_uri": "\n".join(client["redirect_uris"]), "redirect_uris": list(client["redirect_uris"])}
        if secret is not None:
            entity.update({"client_id": client["client_id"], "client_secret": secret, "client_secret_expires_at": 0, "vapid_key": ""})
        return entity

    async def apps_post(request: Request) -> Response:
        """``POST /api/v1/apps``: register an application. Public, with a limit for each client address (the limit of ``/oauth/register``)."""
        from .. import oauth

        if not oauth._check_public_rate_limit("mastodon_apps", client_ip(request.scope, ctx.config.trusted_proxies), _APP_RATE_LIMIT):
            raise _Refused(429, "Too many application registrations")
        raw_body = bytearray()
        async for chunk in request.stream():
            raw_body.extend(chunk)
            if len(raw_body) > oauth.DCR_MAX_BODY_BYTES:
                raise _Refused(413, "Request body is too large")
        body_bytes = bytes(raw_body)

        async def receive() -> dict[str, Any]:
            return {"type": "http.request", "body": body_bytes, "more_body": False}

        params = await _params(Request(request.scope, receive))
        raw_name = params.get("client_name")
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise _Refused(422, "Validation failed: Application name can't be blank")
        name = _sanitize_client_name(raw_name, "https://application/")[:_APP_NAME_MAX]
        raw_uris = params.get("redirect_uris")
        uris = [line.strip() for line in raw_uris.splitlines() if line.strip()] if isinstance(raw_uris, str) else [str(value) for value in raw_uris] if isinstance(raw_uris, list) else []
        if not uris or len(uris) > _APP_MAX_REDIRECT_URIS or any(not redirects.is_application_redirect_uri(uri) for uri in uris):
            raise _Refused(422, "Validation failed: Redirect URI must be an https address, a loopback http address, an address with an own scheme of the application, or urn:ietf:wg:oauth:2.0:oob")
        try:
            scope = scopes.parse_scope(params.get("scopes") if isinstance(params.get("scopes"), str) else None)
        except scopes.MastodonScopeError as exc:
            raise _Refused(422, f"Validation failed: {exc}") from None
        website = params.get("website")
        if website is not None and (not isinstance(website, str) or len(website) > _APP_WEBSITE_MAX or not website.startswith(("https://", "http://")) or any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in website)):
            raise _Refused(422, "Validation failed: Website must be an http or https address")

        def _register() -> dict[str, Any]:
            now = time.time()
            conn = open_db(ctx)
            try:
                dbm.prune_unused_oauth_clients(conn, older_than=now - dbm.OAUTH_UNUSED_CLIENT_TTL, now=now, api="mastodon")
                if dbm.count_recent_oauth_client_registrations(conn, since=now - 86400.0, api="mastodon") >= oauth.DCR_DAILY_REGISTRATION_CAP:
                    raise _Refused(429, "Too many application registrations")
                return dbm.register_oauth_application(conn, name, uris, scopes=scope, website=website or None)
            finally:
                conn.close()

        client = await asyncio.to_thread(_register)
        return JSONResponse(_application(client, secret=client["client_secret"]), headers=_NO_STORE)

    async def apps_verify(request: Request) -> Response:
        caller = await _caller(request)

        def _client() -> dict[str, Any] | None:
            conn = open_db(ctx)
            try:
                return dbm.get_oauth_client(conn, caller.client_id)
            finally:
                conn.close()

        client = await asyncio.to_thread(_client)
        if client is None:
            raise _Refused(401, "The access token is invalid")
        return JSONResponse(_application(client, secret=None), headers=_NO_STORE)

    # --- Accounts ----------------------------------------------------------------------------------

    def _actor_of(builder: Builder, raw_id: str) -> str:
        iri = builder.actor_of_number(int(raw_id)) if raw_id.isascii() and raw_id.isdigit() and len(raw_id) <= 18 else None
        if iri is None:
            raise _Refused(404, "Record not found")
        return iri

    async def verify_credentials(request: Request) -> Response:
        caller = await _caller(request, "profile", "read:accounts")
        if actor_state(caller.account) != "active":
            # The account has no USERNAME: it is not an ActivityPub actor, and this API has no account entity for it.
            raise _Refused(403, "This account is not an ActivityPub actor: it has no USERNAME")
        return JSONResponse(await _read(caller, lambda builder: builder.credential_account()), headers=_NO_STORE)

    async def update_credentials(request: Request) -> Response:
        caller = await _caller(request, "write:accounts")
        if actor_state(caller.account) != "active":
            raise _Refused(403, "This account is not an ActivityPub actor: it has no USERNAME")
        content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        avatar_upload: UploadFile | None = None
        header_upload: UploadFile | None = None
        clear_avatar = False
        clear_header = False
        if content_type in ("application/x-www-form-urlencoded", "multipart/form-data"):
            form = await request.form()
            raw_av = form.get("avatar")
            if isinstance(raw_av, UploadFile):
                avatar_upload = raw_av
            elif isinstance(raw_av, str) and raw_av == "":
                clear_avatar = True
            raw_hd = form.get("header")
            if isinstance(raw_hd, UploadFile):
                header_upload = raw_hd
            elif isinstance(raw_hd, str) and raw_hd == "":
                clear_header = True

            async def _noop_receive() -> dict[str, Any]:
                return {"type": "http.request", "body": b"", "more_body": False}

            params = await _params(_FormRequest(request.scope, _noop_receive, form))
        else:
            params = await _params(request)
            if "avatar" in params and params["avatar"] in ("", None):
                clear_avatar = True
            if "header" in params and params["header"] in ("", None):
                clear_header = True

        profile_body: dict[str, Any] = {}
        if "display_name" in params:
            profile_body["display_name"] = str(params["display_name"] or "")
        if "note" in params:
            profile_body["summary"] = str(params["note"] or "")
        if "discoverable" in params:
            profile_body["profile_public"] = _flag(params["discoverable"])
        if "indexable" in params:
            profile_body["indexable"] = _flag(params["indexable"])
        if "fields_attributes" in params:
            raw_fields = params["fields_attributes"]
            rows: list[Any]
            if isinstance(raw_fields, dict):
                rows = [raw_fields[k] for k in sorted(raw_fields, key=lambda key: (0, int(key)) if str(key).isascii() and str(key).isdigit() else (1, str(key)))]
            elif isinstance(raw_fields, list):
                rows = raw_fields
            else:
                raise _Refused(422, "invalid_fields")
            cleaned_fields: list[dict[str, str]] = []
            for entry in rows:
                if not isinstance(entry, dict):
                    raise _Refused(422, "invalid_fields")
                f_name = str(entry.get("name") or "")
                f_val = str(entry.get("value") or "")
                if not f_name.strip() and not f_val.strip():
                    continue
                cleaned_fields.append({"name": f_name, "value": f_val})
            profile_body["fields"] = cleaned_fields

        if profile_body:
            _checked(await _internal(request, caller, "PATCH", federation_profile.ACCOUNT_PROFILE_API_PATH, body=profile_body))
        if avatar_upload is not None:
            _checked(await _internal(request, caller, "POST", f"{federation_profile.ACCOUNT_PROFILE_API_PATH}/avatar", form=FormData([("file", avatar_upload)])))
        elif clear_avatar:
            _checked(await _internal(request, caller, "DELETE", f"{federation_profile.ACCOUNT_PROFILE_API_PATH}/avatar"))
        if header_upload is not None:
            _checked(await _internal(request, caller, "POST", f"{federation_profile.ACCOUNT_PROFILE_API_PATH}/header", form=FormData([("file", header_upload)])))
        elif clear_header:
            _checked(await _internal(request, caller, "DELETE", f"{federation_profile.ACCOUNT_PROFILE_API_PATH}/header"))

        def _fresh_credential(builder: Builder) -> dict[str, Any]:
            fresh = accounts_store.AccountStore(builder.conn).get(builder.account.id)
            return Builder(ctx, builder.conn, builder.client, fresh).credential_account()

        return JSONResponse(await _read(caller, _fresh_credential), headers=_NO_STORE)

    async def account_get(request: Request) -> Response:
        """One account. An actor of another server is read now through the fediverse lookup (the profile view of a page does the same, FEDERATION.md Section 30), so that the answer has its profile data. When the lookup gives no actor (a refusal of a rule, the limit of lookups, no sidecar), the answer has the stored data of the actor only: its name and its handle."""
        caller = await _caller(request, "read:accounts")
        raw_id = request.path_params["account_id"]
        iri, is_local = await _read(caller, lambda builder: (lambda actor: (actor, builder.local_account(actor) is not None))(_actor_of(builder, raw_id)))
        found = None
        if not is_local:
            try:
                found = await _lookup(request, caller, iri)
            except _Refused:
                found = None
        if found is not None and found.get("kind") == "actor" and isinstance(found.get("actor"), dict) and str(found["actor"].get("iri")) == iri:
            return JSONResponse(await _read(caller, lambda builder: _looked_up_account(builder, found["actor"])), headers=_NO_STORE)
        return JSONResponse(await _read(caller, lambda builder: builder.account_entity(iri, client_store.stored_actor_profile(builder.client, builder.account.id, iri))), headers=_NO_STORE)

    async def account_statuses(request: Request) -> Response:
        caller = await _caller(request, "read:statuses")
        raw_id = request.path_params["account_id"]
        params = request.query_params
        limit = _limit(params.get("limit"))
        if params.get("max_id"):
            return JSONResponse([], headers=_NO_STORE)
        pinned_only = _flag(params.get("pinned"))

        def _work(builder: Builder) -> list[dict[str, Any]]:
            iri = _actor_of(builder, raw_id)
            target = builder.local_account(iri)
            if pinned_only:
                if target is None:
                    return []
                pinned_notes = notes_store.list_pinned_notes(builder.client, target.id, limit=min(limit, 5))
                if not pinned_notes:
                    return []
                object_iris = [f"{origin}/ap/objects/{note.public_id}" for note in pinned_notes]
                by_iri = client_store.items_by_object_iris(builder.client, builder.account.id, object_iris)
                items = [by_iri[obj_iri] for obj_iri in object_iris if obj_iri in by_iri]
            else:
                public_only = target is None or target.id != builder.account.id
                # An item of an account of this server can have one of the other addresses of that actor as its author.
                found = [item for address in builder.actor_addresses(iri) for item in client_store.list_author_items(builder.client, builder.account.id, address, limit=limit, public_only=public_only, exclude_kb=True)]
                items = sorted(found, key=lambda item: (item.published_at if item.published_at is not None else item.received_at, item.id), reverse=True)[:limit]
            if _flag(params.get("exclude_replies")):
                items = [item for item in items if item.in_reply_to_iri is None]
            if _flag(params.get("only_media")):
                items = [item for item in items if item.attachments]
            return builder.statuses(items)

        return JSONResponse(await _read(caller, _work), headers=_NO_STORE)

    async def account_relationships(request: Request) -> Response:
        caller = await _caller(request, "read:follows")
        raw_ids = request.query_params.getlist("id[]") or request.query_params.getlist("id")
        if len(raw_ids) > _PAGE_MAX * 2:
            raise _Refused(400, "too_many_ids")

        def _work(builder: Builder) -> list[dict[str, Any]]:
            out = []
            for raw_id in raw_ids:
                iri = builder.actor_of_number(int(raw_id)) if raw_id.isascii() and raw_id.isdigit() and len(raw_id) <= 18 else None
                if iri is not None:
                    out.append(builder.relationship(iri))
            return out

        return JSONResponse(await _read(caller, _work), headers=_NO_STORE)

    async def account_connections(request: Request) -> Response:
        """``followers`` and ``following`` of a local actor, respecting ``hide_collections`` for callers other than the account itself."""
        caller = await _caller(request, "read:accounts")
        raw_id = request.path_params["account_id"]
        which = request.url.path.rsplit("/", 1)[-1]
        limit = _limit(request.query_params.get("limit"))
        raw_max = request.query_params.get("max_id")
        if raw_max is not None and not (raw_max.isascii() and raw_max.isdigit() and len(raw_max) <= 19):
            raise _Refused(400, "invalid_cursor")
        max_id = None if raw_max is None else int(raw_max)

        def _work(builder: Builder) -> tuple[list[dict[str, Any]], int | None]:
            iri = _actor_of(builder, raw_id)
            target = builder.local_account(iri)
            if target is None or (target.id != builder.account.id and bool(getattr(target, "hide_collections", False))):
                return [], None
            is_self = target.id == builder.account.id
            if which == "followers":
                rows = federation_store.list_followers(builder.conn, target.id, limit=limit + 1, max_id=max_id)
                has_more = len(rows) > limit
                page_rows = rows[:limit]
                profiles = client_store.stored_actor_profiles(builder.client, builder.account.id, [row.actor_iri for row in page_rows], include_follows=is_self)
                builder.actor_numbers([row.actor_iri for row in page_rows])
                return [builder.account_entity(row.actor_iri, profiles.get(row.actor_iri)) for row in page_rows], (page_rows[-1].public_id if has_more and page_rows else None)
            follows = client_store.list_following(builder.client, target.id, limit=limit + 1, max_id=max_id, state="accepted", resolved_only=True)
            has_more = len(follows) > limit
            page_follows = follows[:limit]
            cached = client_store.stored_actor_profiles(builder.client, builder.account.id, [f.actor_iri for f in page_follows if f.actor_iri], include_follows=is_self)
            profiles: dict[str, dict[str, Any]] = {}
            for f in page_follows:
                if f.actor_iri:
                    entry = dict(cached.get(f.actor_iri) or {})
                    if not entry.get("name") and f.display_name:
                        entry["name"] = f.display_name
                    if is_self and not entry.get("handle") and f.request.startswith("@"):
                        entry["handle"] = f.request
                    entry.setdefault("iri", f.actor_iri)
                    profiles[f.actor_iri] = entry
            builder.actor_numbers([f.actor_iri for f in page_follows if f.actor_iri])
            return [builder.account_entity(f.actor_iri, profiles.get(f.actor_iri)) for f in page_follows if f.actor_iri], (page_follows[-1].id if has_more and page_follows else None)

        entities, next_max = await _read(caller, _work)
        headers = dict(_NO_STORE)
        if next_max is not None:
            headers["Link"] = f'<{origin}{request.url.path}?{urlencode({"limit": limit, "max_id": next_max})}>; rel="next"'
        return JSONResponse(entities, headers=headers)

    async def _follow_state(request: Request, caller: _Caller, raw_id: str, *, follow: bool) -> Response:
        # A follow of this API has the actor address as its request text, so a follow that the sidecar did not resolve yet is found by that text.
        def _existing(builder: Builder) -> tuple[str, Any]:
            actor = _actor_of(builder, raw_id)
            follows = [client_store.following_of_actor(builder.client, builder.account.id, address, requests=(address,)) for address in builder.actor_addresses(actor)]
            return actor, max((follow for follow in follows if follow is not None), key=lambda follow: follow.id, default=None)

        iri, existing = await _read(caller, _existing)
        if follow:
            _checked(await _internal(request, caller, "POST", federation_account_routes.FEDERATION_FOLLOWING_API_PATH, body={"target": iri}))
        elif existing is not None:
            _checked(await _internal(request, caller, "DELETE", f"{federation_account_routes.FEDERATION_FOLLOWING_API_PATH}/{existing.id}"), 200, 404)
        # A new follow is ``requested``: the task of the sidecar and the answer of the other server make it ``following`` (FEDERATION.md Section 17).
        return JSONResponse(await _read(caller, lambda builder: builder.relationship(iri)), headers=_NO_STORE)

    async def account_follow(request: Request) -> Response:
        caller = await _caller(request, "write:follows")
        return await _follow_state(request, caller, request.path_params["account_id"], follow=True)

    async def account_unfollow(request: Request) -> Response:
        caller = await _caller(request, "write:follows")
        return await _follow_state(request, caller, request.path_params["account_id"], follow=False)

    async def account_block(request: Request) -> Response:
        caller = await _caller(request, "write:blocks")
        iri = await _read(caller, lambda builder: _actor_of(builder, request.path_params["account_id"]))
        _checked(await _internal(request, caller, "POST", federation_moderation.ACCOUNT_BLOCKS_API_PATH, body={"target": iri}))
        return JSONResponse(await _read(caller, lambda builder: builder.relationship(iri)), headers=_NO_STORE)

    async def account_unblock(request: Request) -> Response:
        caller = await _caller(request, "write:blocks")
        from ...federation import portable as _portable

        def _find_block(builder: Builder) -> tuple[str, int | None]:
            iri = _actor_of(builder, request.path_params["account_id"])
            candidates = set(builder.actor_addresses(iri)) | {_portable.canonical_actor_block_iri(iri)}
            for block in blocks_store.list_blocks(builder.client, builder.account.id, limit=100_000):
                if (block.actor_iri and block.actor_iri in candidates) or block.request in candidates:
                    return iri, block.id
            return iri, None

        iri, block_id = await _read(caller, _find_block)
        if block_id is not None:
            _checked(await _internal(request, caller, "DELETE", f"{federation_moderation.ACCOUNT_BLOCKS_API_PATH}/{block_id}"), 200, 404)
        return JSONResponse(await _read(caller, lambda builder: builder.relationship(iri)), headers=_NO_STORE)

    async def blocks_get(request: Request) -> Response:
        caller = await _caller(request, "read:blocks")
        limit = _limit(request.query_params.get("limit"))
        raw_max = request.query_params.get("max_id")
        if raw_max is not None and not (raw_max.isascii() and raw_max.isdigit() and len(raw_max) <= 19):
            raise _Refused(400, "invalid_cursor")
        max_id = None if raw_max is None else int(raw_max)

        def _work(builder: Builder) -> tuple[list[dict[str, Any]], int | None]:
            rows = blocks_store.list_blocks(builder.client, builder.account.id, limit=limit + 1, max_id=max_id)
            has_more = len(rows) > limit
            page_rows = rows[:limit]
            iris = [b.actor_iri or b.request for b in page_rows]
            cached = client_store.stored_actor_profiles(builder.client, builder.account.id, iris, include_follows=True)
            builder.actor_numbers(iris)
            entities: list[dict[str, Any]] = []
            for block, iri in zip(page_rows, iris):
                profile = dict(cached.get(iri) or {})
                if not profile.get("name") and block.display_name:
                    profile["name"] = block.display_name
                if not profile.get("handle") and block.request.startswith("@"):
                    profile["handle"] = block.request
                entities.append(builder.account_entity(iri, profile))
            return entities, (page_rows[-1].id if has_more and page_rows else None)

        entities, next_max = await _read(caller, _work)
        headers = dict(_NO_STORE)
        if next_max is not None:
            headers["Link"] = f'<{origin}{request.url.path}?{urlencode({"limit": limit, "max_id": next_max})}>; rel="next"'
        return JSONResponse(entities, headers=headers)

    # --- Lookup of one address (the fediverse lookup of unit FNU1a) -----------------------------------------

    async def _lookup(request: Request, caller: _Caller, target: str) -> dict[str, Any] | None:
        """One lookup through ``POST /api/federation/lookup`` (the sidecar reads the address). ``None`` when the address gives nothing; a refusal of a rule stays a refusal."""
        status, data = await _internal(request, caller, "POST", federation_lookup.LOOKUP_API_PATH, body={"target": target})
        if status == 200:
            return data
        if status in (400, 404):
            return None
        raise _Refused(status, str(data.get("error") or "lookup_failed"))

    def _looked_up_account(builder: Builder, actor: dict[str, Any]) -> dict[str, Any]:
        """The ``Account`` of an actor from the actor view of the lookup route. For an actor of another server, the lookup read the actor document now: its profile data (the summary as plain text, the proxied avatar and header, the fields, and the numbers of its collections) are in the answer. They are not stored."""
        iri = str(actor["iri"])
        entity = builder.account_entity(iri, {"iri": iri, "name": actor.get("name"), "handle": actor.get("handle")})
        if builder.local_account(iri) is not None:
            return entity

        def _absolute(address: Any) -> str | None:
            return None if not isinstance(address, str) or not address else (address if address.startswith(("https://", "http://")) else f"{origin}{address}")

        summary = str(actor.get("summary") or "")
        entity.update({
            "note": "".join(f"<p>{html.escape(block, quote=False)}</p>" for block in summary.split("\n") if block.strip()), "url": str(actor.get("url") or iri), "locked": bool(actor.get("locked")), "indexable": bool(actor.get("indexable")),
            "followers_count": int(actor.get("followers") or 0), "following_count": int(actor.get("following") or 0), "statuses_count": int(actor.get("posts") or 0), "bot": actor.get("type") in ("Service", "Application"), "group": actor.get("type") == "Group",
            "fields": [{"name": str(field.get("name") or ""), "value": html.escape(str(field.get("value") or ""), quote=False), "verified_at": None} for field in (actor.get("fields") or []) if isinstance(field, dict)],
        })
        for key, address in (("avatar", _absolute(actor.get("icon"))), ("header", _absolute(actor.get("image")))):
            if address is not None:
                entity[key] = entity[f"{key}_static"] = address
        return entity

    def _lookup_entities(builder: Builder, found: dict[str, Any] | None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        if found is None:
            return [], []
        if found.get("kind") == "actor" and isinstance(found.get("actor"), dict):
            return [_looked_up_account(builder, found["actor"])], []
        if found.get("kind") == "post" and found.get("item_id"):
            item = client_store.get_timeline_item(builder.client, builder.account.id, int(found["item_id"]))
            return [], ([] if item is None or item.visibility == "kb" else [builder.status(item, plain=True)])
        return [], []

    def _local_accounts(builder: Builder, query: str, limit: int) -> list[dict[str, Any]]:
        """The accounts of this server with a public profile (``profile_public`` controls discovery, FEDERATION.md Section 3.1) whose USERNAME or name starts with the text."""
        text = query.lstrip("@").split("@", 1)[0].lower()
        if not text:
            return []
        rows = builder.conn.execute("SELECT id, username, display_name FROM accounts WHERE status='active' AND username IS NOT NULL AND profile_public=1 ORDER BY id").fetchall()
        out: list[dict[str, Any]] = []
        for account_id, username, display_name in rows:
            if len(out) >= limit:
                break
            if str(username).lower().startswith(text) or str(display_name or "").lower().startswith(text):
                out.append(builder.local_account_entity(accounts_store.AccountStore(builder.conn).get(int(account_id))))
        return out

    async def search_v2(request: Request) -> Response:
        """``GET /api/v2/search``. This server has no search index of posts and of other servers (unit FNU1a). The answer has the accounts of this server with a public profile that the text names, and, for a text that is one full handle (``name@host``) or one ``https`` address, the result of the fediverse lookup of that one target."""
        caller = await _caller(request, "read:search")
        params = request.query_params
        query = str(params.get("q") or "").strip()
        limit = _limit(params.get("limit"))
        wanted = params.get("type")
        raw_offset = str(params.get("offset") or "0")
        if not (raw_offset.isascii() and raw_offset.isdigit() and len(raw_offset) <= 9):
            raise _Refused(400, "invalid_offset")
        first_page = int(raw_offset) == 0
        bare = query.lstrip("@")
        is_target = len(query) <= 2048 and " " not in query and (query.startswith("https://") or (bare.count("@") == 1 and "." in bare.split("@", 1)[1] and not bare.endswith(".")))
        found = await _lookup(request, caller, query) if is_target and first_page else None

        def _work(builder: Builder) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
            accounts, statuses = _lookup_entities(builder, found)
            if not is_target and wanted in (None, "", "accounts") and first_page:
                accounts = _local_accounts(builder, query, limit)
            return accounts, statuses

        accounts, statuses = await _read(caller, _work)
        return JSONResponse({"accounts": accounts if wanted in (None, "", "accounts") else [], "statuses": statuses if wanted in (None, "", "statuses") else [], "hashtags": []}, headers=_NO_STORE)

    async def account_lookup(request: Request) -> Response:
        caller = await _caller(request, "read:accounts")
        acct = str(request.query_params.get("acct") or "").strip().lstrip("@")
        if not acct or len(acct) > 512:
            raise _Refused(404, "Record not found")
        found = await _lookup(request, caller, acct if "@" in acct else f"{acct}@{host}")
        accounts, _statuses = await _read(caller, lambda builder: _lookup_entities(builder, found))
        if not accounts:
            raise _Refused(404, "Record not found")
        return JSONResponse(accounts[0], headers=_NO_STORE)

    # --- Timelines and statuses --------------------------------------------------------------------

    async def _timeline(request: Request, *, scope: str, filters: tuple[str, ...], exclude_exclusive_lists: bool = False) -> Response:
        caller = await _caller(request, scope)
        params = request.query_params
        limit, max_id, since_id, min_id = _limit(params.get("limit")), _cursor(params.get("max_id")), _cursor(params.get("since_id")), _cursor(params.get("min_id"))
        entities = await _read(
            caller,
            lambda builder: builder.statuses(
                client_store.list_timeline(
                    builder.client,
                    builder.account.id,
                    limit=limit,
                    max_id=max_id,
                    since_id=since_id,
                    min_id=min_id,
                    filters=filters,
                    exclude_kb=True,
                    exclude_exclusive_lists=exclude_exclusive_lists,
                )
            ),
        )
        return _page(request, entities)

    async def timeline_home(request: Request) -> Response:
        return await _timeline(request, scope="read:statuses", filters=(), exclude_exclusive_lists=True)

    async def timeline_list(request: Request) -> Response:
        caller = await _caller(request, "read:lists")
        raw_id = request.path_params["list_id"]
        if not (raw_id.isascii() and raw_id.isdigit() and raw_id[0] != "0" and len(raw_id) <= 18):
            raise _Refused(404, "Record not found")
        list_id = int(raw_id)
        params = request.query_params
        limit, max_id, since_id, min_id = _limit(params.get("limit")), _cursor(params.get("max_id")), _cursor(params.get("since_id")), _cursor(params.get("min_id"))

        def _work(builder: Builder) -> list[dict[str, Any]]:
            if lists_store.get_list(builder.client, builder.account.id, list_id) is None:
                raise _Refused(404, "Record not found")
            items = client_store.list_timeline(
                builder.client,
                builder.account.id,
                limit=limit,
                max_id=max_id,
                since_id=since_id,
                min_id=min_id,
                exclude_kb=True,
                list_id=list_id,
                own_actor_iri=builder.own_actor,
            )
            return builder.statuses(items)

        return _page(request, await _read(caller, _work))

    async def timeline_tag(request: Request) -> Response:
        caller = await _caller(request, "read:statuses")
        raw_tag = str(request.path_params.get("hashtag") or "").strip().lstrip("#\uff03")
        if not raw_tag or len(raw_tag) > note_text.NOTE_HASHTAG_MAX_CHARS or any(ord(c) <= 32 for c in raw_tag):
            raise _Refused(400, "invalid_hashtag")
        params = request.query_params
        limit, max_id, since_id, min_id = _limit(params.get("limit")), _cursor(params.get("max_id")), _cursor(params.get("since_id")), _cursor(params.get("min_id"))
        entities = await _read(
            caller,
            lambda builder: builder.statuses(
                client_store.list_timeline(
                    builder.client,
                    builder.account.id,
                    limit=limit,
                    max_id=max_id,
                    since_id=since_id,
                    min_id=min_id,
                    exclude_kb=True,
                    tag=raw_tag,
                )
            ),
        )
        return _page(request, entities)

    # --- Lists -------------------------------------------------------------------------------------

    def _list_entity(row: lists_store.FederationList) -> dict[str, Any]:
        return {"id": str(row.id), "title": row.title, "replies_policy": row.replies_policy, "exclusive": bool(row.exclusive)}

    def _list_id_param(request: Request) -> int:
        raw_id = request.path_params["list_id"]
        if not (raw_id.isascii() and raw_id.isdigit() and raw_id[0] != "0" and len(raw_id) <= 18):
            raise _Refused(404, "Record not found")
        return int(raw_id)

    async def lists_get(request: Request) -> Response:
        caller = await _caller(request, "read:lists")
        entities = await _read(caller, lambda builder: [_list_entity(row) for row in lists_store.list_lists(builder.client, builder.account.id)])
        return JSONResponse(entities, headers=_NO_STORE)

    async def list_get(request: Request) -> Response:
        caller = await _caller(request, "read:lists")
        list_id = _list_id_param(request)

        def _work(builder: Builder) -> dict[str, Any]:
            found = lists_store.get_list(builder.client, builder.account.id, list_id)
            if found is None:
                raise _Refused(404, "Record not found")
            return _list_entity(found)

        return JSONResponse(await _read(caller, _work), headers=_NO_STORE)

    async def lists_post(request: Request) -> Response:
        caller = await _caller(request, "write:lists")
        params = await _params(request)
        title = params.get("title")
        if not isinstance(title, str) or not title.strip():
            raise _Refused(422, "Validation failed: Title can't be blank")
        body: dict[str, Any] = {"title": title}
        if "replies_policy" in params and params["replies_policy"] is not None:
            body["replies_policy"] = str(params["replies_policy"])
        if "exclusive" in params and params["exclusive"] is not None:
            body["exclusive"] = _flag(params["exclusive"])
        created = _checked(await _internal(request, caller, "POST", federation_list_routes.FEDERATION_LISTS_API_PATH, body=body), 200, 201)
        item = created.get("list") or {}
        return JSONResponse({"id": str(item["id"]), "title": item["title"], "replies_policy": item["replies_policy"], "exclusive": bool(item["exclusive"])}, headers=_NO_STORE)

    async def list_put(request: Request) -> Response:
        caller = await _caller(request, "write:lists")
        list_id = _list_id_param(request)
        params = await _params(request)
        body: dict[str, Any] = {}
        if "title" in params and params["title"] is not None:
            body["title"] = str(params["title"])
        if "replies_policy" in params and params["replies_policy"] is not None:
            body["replies_policy"] = str(params["replies_policy"])
        if "exclusive" in params and params["exclusive"] is not None:
            body["exclusive"] = _flag(params["exclusive"])
        if not body:
            raise _Refused(422, "Validation failed: At least one field is required")
        updated = _checked(await _internal(request, caller, "PATCH", f"{federation_list_routes.FEDERATION_LISTS_API_PATH}/{list_id}", body=body))
        item = updated.get("list") or {}
        return JSONResponse({"id": str(item["id"]), "title": item["title"], "replies_policy": item["replies_policy"], "exclusive": bool(item["exclusive"])}, headers=_NO_STORE)

    async def list_delete(request: Request) -> Response:
        caller = await _caller(request, "write:lists")
        list_id = _list_id_param(request)
        _checked(await _internal(request, caller, "DELETE", f"{federation_list_routes.FEDERATION_LISTS_API_PATH}/{list_id}"))
        return JSONResponse({}, headers=_NO_STORE)

    async def list_accounts_get(request: Request) -> Response:
        caller = await _caller(request, "read:lists")
        list_id = _list_id_param(request)
        raw_limit = request.query_params.get("limit")
        if raw_limit == "0":
            limit = lists_store.LIST_MAX_MEMBERS
        else:
            limit = _limit(raw_limit)
        max_id = _cursor(request.query_params.get("max_id"))
        since_id = _cursor(request.query_params.get("since_id"))
        min_id = _cursor(request.query_params.get("min_id"))

        def _work(builder: Builder) -> list[dict[str, Any]]:
            if lists_store.get_list(builder.client, builder.account.id, list_id) is None:
                raise _Refused(404, "Record not found")
            member_iris = lists_store.list_member_iris(builder.client, builder.account.id, list_id)
            if not member_iris:
                return []
            builder.actor_numbers(member_iris)
            profiles = client_store.stored_actor_profiles(builder.client, builder.account.id, member_iris, include_follows=True)
            entries = [(builder.actor_number(iri), iri) for iri in member_iris]
            entries = [
                (aid, iri)
                for aid, iri in entries
                if (max_id is None or aid < max_id) and (since_id is None or aid > since_id) and (min_id is None or aid > min_id)
            ]
            if min_id is not None:
                entries.sort(key=lambda pair: pair[0])
                selected = entries[:limit][::-1]
            else:
                entries.sort(key=lambda pair: pair[0], reverse=True)
                selected = entries[:limit]
            return [builder.account_entity(iri, profiles.get(iri)) for _aid, iri in selected]

        return _page(request, await _read(caller, _work))

    async def _list_accounts_change(request: Request, *, method: str) -> Response:
        caller = await _caller(request, "write:lists")
        list_id = _list_id_param(request)
        params = await _params(request)
        raw_ids = params.get("account_ids")
        if isinstance(raw_ids, str):
            raw_ids = [raw_ids]
        if not isinstance(raw_ids, list) or not raw_ids:
            raise _Refused(422, "Validation failed: account_ids can't be blank")

        def _resolve(builder: Builder) -> list[str]:
            if lists_store.get_list(builder.client, builder.account.id, list_id) is None:
                raise _Refused(404, "Record not found")
            return [_actor_of(builder, str(aid)) for aid in raw_ids]

        iris = await _read(caller, _resolve)
        _checked(await _internal(request, caller, method, f"{federation_list_routes.FEDERATION_LISTS_API_PATH}/{list_id}/members", body={"actor_iris": iris}))
        return JSONResponse({}, headers=_NO_STORE)

    async def list_accounts_post(request: Request) -> Response:
        return await _list_accounts_change(request, method="POST")

    async def list_accounts_delete(request: Request) -> Response:
        return await _list_accounts_change(request, method="DELETE")

    async def account_lists_get(request: Request) -> Response:
        caller = await _caller(request, "read:lists")
        raw_id = request.path_params["account_id"]

        def _work(builder: Builder) -> list[dict[str, Any]]:
            iri = _actor_of(builder, raw_id)
            return [_list_entity(row) for row in lists_store.lists_for_member(builder.client, builder.account.id, builder.canonical_actor(iri))]

        return JSONResponse(await _read(caller, _work), headers=_NO_STORE)

    async def bookmarks(request: Request) -> Response:
        return await _timeline(request, scope="read:bookmarks", filters=("starred",))

    async def favourites(request: Request) -> Response:
        caller = await _caller(request, "read:favourites")
        params = request.query_params
        limit, max_id, since_id, min_id = _limit(params.get("limit")), _cursor(params.get("max_id")), _cursor(params.get("since_id")), _cursor(params.get("min_id"))

        def _work(builder: Builder) -> list[dict[str, Any]]:
            # The cursors of ``federation_client.list_timeline``: ``min_id`` gives the page directly above the cursor.
            clauses, values = "", []
            for clause, value in ((" AND id<?", max_id), (" AND id>?", since_id), (" AND id>?", min_id)):
                if value is not None:
                    clauses += clause
                    values.append(value)
            rows = builder.client.execute(f"SELECT id FROM federation_timeline_items WHERE account_id=? AND favourited=1 AND visibility!='kb'{clauses} ORDER BY id {'ASC' if min_id is not None else 'DESC'} LIMIT ?", (builder.account.id, *values, limit)).fetchall()
            items = [client_store.get_timeline_item(builder.client, builder.account.id, int(row[0])) for row in (rows[::-1] if min_id is not None else rows)]
            return builder.statuses([item for item in items if item is not None])

        entities = await _read(caller, _work)
        return _page(request, entities)

    async def status_get(request: Request) -> Response:
        caller = await _caller(request, "read:statuses")
        raw_id = request.path_params["status_id"]
        return JSONResponse(await _read(caller, lambda builder: _status_of(builder, *_item(builder, raw_id))), headers=_NO_STORE)

    async def status_context(request: Request) -> Response:
        """The stored thread of a status. The route also asks for the thread fetch of the item, as the thread view of the pages does (FEDERATION.md Section 24): a later request has the posts that the sidecar read."""
        caller = await _caller(request, "read:statuses")
        raw_id = request.path_params["status_id"]

        def _work(builder: Builder) -> tuple[int, dict[str, Any]]:
            item, _form = _item(builder, raw_id)
            thread = [entry for entry in client_store.timeline_thread(builder.client, builder.account.id, item.id) if entry.visibility != "kb"]
            by_iri = {entry.object_iri: entry for entry in thread}
            ancestors: list[client_store.TimelineItem] = []
            cursor, seen = item, {item.object_iri}
            while cursor.in_reply_to_iri and cursor.in_reply_to_iri in by_iri and cursor.in_reply_to_iri not in seen:
                cursor = by_iri[cursor.in_reply_to_iri]
                seen.add(cursor.object_iri)
                ancestors.append(cursor)
            below = {item.object_iri}
            descendants = []
            for entry in thread:
                if entry.in_reply_to_iri in below and entry.object_iri not in below:
                    below.add(entry.object_iri)
                    descendants.append(entry)
            ids = {entry.id for entry in (*ancestors, *descendants)}
            return item.id, {"ancestors": builder.statuses(ancestors[::-1], plain_ids=ids), "descendants": builder.statuses(descendants, plain_ids=ids)}

        item_id, context = await _read(caller, _work)
        # The answer does not wait for the fetch, and a refusal of the fetch (the setting is off, the account is not an actor) changes nothing here.
        await _internal(request, caller, "POST", f"{federation_account_routes.FEDERATION_TIMELINE_API_PATH}/{item_id}/context")
        return JSONResponse(context, headers=_NO_STORE)

    async def _status_after(caller: _Caller, item_id: int, *, form: str = "item") -> dict[str, Any]:
        """The status of an item after a change. ``form`` is the form of the entity: ``item`` (as a timeline has it), ``inner`` (the post itself), or ``own_boost`` (the boost of the caller)."""

        def _work(builder: Builder) -> dict[str, Any]:
            item = client_store.get_timeline_item(builder.client, builder.account.id, item_id)
            if item is None or item.visibility == "kb":
                raise _Refused(404, "Record not found")
            return _status_of(builder, item, form)

        return await _read(caller, _work)

    def _interaction(scope: str, method: str, suffix: str | None, *, body: dict[str, Any] | None = None) -> Any:
        async def handler(request: Request) -> Response:
            caller = await _caller(request, scope)
            await _read(caller, lambda builder: _item(builder, request.path_params["status_id"]))
            parsed = item_id_of(request.path_params["status_id"])
            if parsed is None:
                raise _Refused(404, "Record not found")
            item_id = parsed[0]
            path = f"{federation_account_routes.FEDERATION_TIMELINE_API_PATH}/{item_id}" + ("" if suffix is None else f"/{suffix}")
            _checked(await _internal(request, caller, method, path, body=body))
            # The answer of a boost is the status of the boost with the post in ``reblog``. Each other answer is the post itself.
            return JSONResponse(await _status_after(caller, item_id, form="own_boost" if suffix == "boost" and method == "POST" else "inner"), headers=_NO_STORE)

        return handler

    def _note_body(params: dict[str, Any], *, create: bool) -> dict[str, Any]:
        """The body of ``POST`` or ``PATCH /api/federation/notes`` from the parameters of a status request of the Mastodon API."""
        _MASTODON_VISIBILITY_MAP = {"public": "public", "unlisted": "unlisted", "private": "followers", "direct": "direct"}
        raw_visibility = params.get("visibility")
        if raw_visibility in (None, ""):
            mapped_visibility = "public"
        elif isinstance(raw_visibility, str) and raw_visibility in _MASTODON_VISIBILITY_MAP:
            mapped_visibility = _MASTODON_VISIBILITY_MAP[raw_visibility]
        else:
            # Mastodon API maps public/unlisted/private/direct and refuses any other visibility (never exposes kb).
            raise _Refused(422, "Validation failed: Visibility is not valid")
        if params.get("scheduled_at"):
            raise _Refused(422, "Validation failed: this server has no scheduled posts")
        body: dict[str, Any] = {}
        if create:
            body["visibility"] = mapped_visibility
        if "status" in params or create:
            if not isinstance(params.get("status", ""), str):
                raise _Refused(422, "Validation failed: Text is not valid")
            body["content"] = params.get("status", "")
        if create and mapped_visibility == "direct":
            try:
                body["direct_recipients"] = list(note_text.render_note(str(body.get("content") or ""), origin=origin).mentions)
            except note_text.NoteTextError as exc:
                raise _Refused(422, f"Validation failed: {exc.code}") from exc
        if "spoiler_text" in params:
            body["summary"] = str(params.get("spoiler_text") or "") or None
        if "sensitive" in params:
            body["sensitive"] = _flag(params.get("sensitive"))
        if params.get("language"):
            body["language"] = str(params["language"])
        if "media_ids" in params:
            raw_ids = params.get("media_ids")
            body["media_ids"] = [str(value) for value in raw_ids] if isinstance(raw_ids, list) else []
        if create and isinstance(params.get("poll"), dict):
            poll = params["poll"]
            expires = poll.get("expires_in")
            if isinstance(expires, str) and expires.isascii() and expires.isdigit():
                expires = int(expires)
            body["poll"] = {"options": poll.get("options"), "multiple": _flag(poll.get("multiple")), **({} if expires is None else {"expires_in": expires})}
        for name, target in (("in_reply_to_id", "in_reply_to"), ("quoted_status_id", "quote_of")):
            if create and params.get(name):
                parsed = item_id_of(str(params[name]))
                if parsed is None:
                    raise _Refused(404, "Record not found")
                body[target] = str(parsed[0])
        return body

    async def status_post(request: Request) -> Response:
        caller = await _caller(request, "write:statuses")
        params = await _params(request)
        key = request.headers.get("idempotency-key", "").strip()[:256]
        now = time.time()
        if key:
            with idempotency_lock:
                known = idempotency.get((caller.account.id, key))
            if known is not None and now - known[0] < _IDEMPOTENCY_SECONDS:
                return JSONResponse(await _status_after(caller, known[1]), headers=_NO_STORE)
        data = _checked(await _internal(request, caller, "POST", federation_notes.FEDERATION_NOTES_API_PATH, body=_note_body(params, create=True)), 201)
        item_id = int(data["item_id"])
        if key:
            with idempotency_lock:
                idempotency[(caller.account.id, key)] = (now, item_id)
                while len(idempotency) > _IDEMPOTENCY_MAX:
                    idempotency.popitem(last=False)
        return JSONResponse(await _status_after(caller, item_id), headers=_NO_STORE)

    def _own_note_id(builder: Builder, raw_id: str) -> tuple[client_store.TimelineItem, int]:
        """The own note of a status ID that is not deleted: the item and the number of the note. A status of another author is not found for this purpose."""
        item, _form = _item(builder, raw_id)
        prefix = f"{origin}/ap/objects/"
        number = item.object_iri[len(prefix):] if item.object_iri.startswith(prefix) else ""
        note = notes_store.get_note(builder.client, int(number)) if number.isascii() and number.isdigit() else None
        if note is None or note.account_id != builder.account.id or note.deleted_at is not None:
            raise _Refused(404, "Record not found")
        return item, note.public_id

    async def status_put(request: Request) -> Response:
        caller = await _caller(request, "write:statuses")
        params = await _params(request)
        item, note_id = await _read(caller, lambda builder: _own_note_id(builder, request.path_params["status_id"]))
        _checked(await _internal(request, caller, "PATCH", f"{federation_notes.FEDERATION_NOTES_API_PATH}/{note_id}", body=_note_body(params, create=False)))
        return JSONResponse(await _status_after(caller, item.id), headers=_NO_STORE)

    async def status_delete(request: Request) -> Response:
        caller = await _caller(request, "write:statuses")
        parsed = item_id_of(request.path_params["status_id"])
        if parsed is not None and parsed[1] == "own_boost":
            # The deletion of the own boost of a post is the end of the boost (the documented way of a client application).
            before = await _read(caller, lambda builder: _status_of(builder, *_item(builder, request.path_params["status_id"])))
            _checked(await _internal(request, caller, "DELETE", f"{federation_account_routes.FEDERATION_TIMELINE_API_PATH}/{parsed[0]}/boost"))
            return JSONResponse(before, headers=_NO_STORE)

        def _before(builder: Builder) -> tuple[dict[str, Any], int, str]:
            item, note_id = _own_note_id(builder, request.path_params["status_id"])
            note = notes_store.get_note(builder.client, note_id)
            return builder.status(item), note_id, "" if note is None else note.content_text

        status, note_id, text = await _read(caller, _before)
        _checked(await _internal(request, caller, "DELETE", f"{federation_notes.FEDERATION_NOTES_API_PATH}/{note_id}"))
        # The documented answer of a deletion: the status with its source text, for "delete and write again".
        return JSONResponse({**status, "text": text}, headers=_NO_STORE)

    def _status_pin(pinned: bool) -> Any:
        async def handler(request: Request) -> Response:
            caller = await _caller(request, "write:accounts")
            item, note_id = await _read(caller, lambda builder: _own_note_id(builder, request.path_params["status_id"]))
            _checked(await _internal(request, caller, "POST" if pinned else "DELETE", f"{federation_notes.FEDERATION_NOTES_API_PATH}/{note_id}/pin"))
            return JSONResponse(await _status_after(caller, item.id), headers=_NO_STORE)

        return handler

    # --- Direct conversations -----------------------------------------------------------------------

    def _conversation_groups(builder: Builder) -> list[tuple[int, tuple[str, ...], list[client_store.TimelineItem]]]:
        rows = builder.client.execute(
            f"SELECT {client_store._TIMELINE_COLUMNS} FROM federation_timeline_items WHERE account_id=? AND visibility='direct' ORDER BY id DESC",
            (builder.account.id,),
        ).fetchall()
        if not rows:
            return []
        own_canonical = builder.canonical_actor(builder.own_actor)
        groups: dict[tuple[str, ...], list[client_store.TimelineItem]] = {}
        for row in rows:
            item = client_store._timeline_item(row)
            peers = tuple(sorted({builder.canonical_actor(p) for p in (item.author_iri, *item.direct_recipients) if p and builder.canonical_actor(p) != own_canonical}))
            key = peers if peers else (own_canonical,)
            groups.setdefault(key, []).append(item)
        out = [(items[0].id, key, items) for key, items in groups.items()]
        out.sort(key=lambda entry: entry[0], reverse=True)
        return out

    def _conversation_entities(builder: Builder, groups: list[tuple[int, tuple[str, ...], list[client_store.TimelineItem]]]) -> list[dict[str, Any]]:
        if not groups:
            return []
        peer_iris = sorted({iri for _cid, peers, _items in groups for iri in peers})
        profiles = client_store.stored_actor_profiles(builder.client, builder.account.id, peer_iris, include_follows=True)
        builder.actor_numbers(peer_iris)
        last_items = [items[0] for _cid, _peers, items in groups]
        statuses = builder.statuses(last_items, plain_ids={item.id for item in last_items})
        return [
            {
                "id": str(conv_id),
                "unread": any(item.unread for item in items),
                "accounts": [builder.account_entity(iri, profiles.get(iri)) for iri in peers],
                "last_status": status,
            }
            for (conv_id, peers, items), status in zip(groups, statuses)
        ]

    async def conversations_get(request: Request) -> Response:
        caller = await _caller(request, "read:statuses")
        params = request.query_params
        limit, max_id, since_id, min_id = _limit(params.get("limit")), _cursor(params.get("max_id")), _cursor(params.get("since_id")), _cursor(params.get("min_id"))

        def _work(builder: Builder) -> list[dict[str, Any]]:
            groups = _conversation_groups(builder)
            filtered = [
                entry for entry in groups
                if (max_id is None or entry[0] < max_id) and (since_id is None or entry[0] > since_id) and (min_id is None or entry[0] > min_id)
            ]
            if min_id is not None:
                filtered = list(reversed(filtered))[:limit][::-1]
            else:
                filtered = filtered[:limit]
            return _conversation_entities(builder, filtered)

        return _page(request, await _read(caller, _work))

    async def conversation_read(request: Request) -> Response:
        caller = await _caller(request, "write:statuses")
        conv_id = _cursor(request.path_params["conversation_id"])
        if conv_id is None:
            raise _Refused(404, "Record not found")

        def _work(builder: Builder) -> dict[str, Any]:
            groups = _conversation_groups(builder)
            matched = next((entry for entry in groups if any(item.id == conv_id for item in entry[2])), None)
            if matched is None:
                raise _Refused(404, "Record not found")
            item_ids = [item.id for item in matched[2]]
            marks = ",".join("?" for _ in item_ids)
            builder.client.execute(f"UPDATE federation_timeline_items SET unread=0 WHERE account_id=? AND id IN ({marks})", (builder.account.id, *item_ids))
            refreshed = _conversation_entities(builder, _conversation_groups(builder))
            found = next((c for c in refreshed if c["id"] == str(matched[0])), None)
            assert found is not None
            return found

        return JSONResponse(await _read(caller, _work), headers=_NO_STORE)

    async def conversation_delete(request: Request) -> Response:
        caller = await _caller(request, "write:statuses")
        conv_id = _cursor(request.path_params["conversation_id"])
        if conv_id is None:
            raise _Refused(404, "Record not found")

        def _work(builder: Builder) -> dict[str, Any]:
            groups = _conversation_groups(builder)
            matched = next((entry for entry in groups if any(item.id == conv_id for item in entry[2])), None)
            if matched is None:
                raise _Refused(404, "Record not found")
            item_ids = [item.id for item in matched[2]]
            marks = ",".join("?" for _ in item_ids)
            builder.client.execute(f"DELETE FROM federation_timeline_items WHERE account_id=? AND visibility='direct' AND id IN ({marks})", (builder.account.id, *item_ids))
            return {}

        return JSONResponse(await _read(caller, _work), headers=_NO_STORE)

    async def poll_get(request: Request) -> Response:
        caller = await _caller(request, "read:statuses")

        def _work(builder: Builder) -> dict[str, Any]:
            item, _form = _item(builder, request.path_params["status_id"])
            poll = builder.status(item, plain=True)["poll"]
            if poll is None:
                raise _Refused(404, "Record not found")
            return poll

        return JSONResponse(await _read(caller, _work), headers=_NO_STORE)

    async def poll_vote(request: Request) -> Response:
        caller = await _caller(request, "write:statuses")
        params = await _params(request)
        await _read(caller, lambda builder: _item(builder, request.path_params["status_id"]))
        parsed = item_id_of(request.path_params["status_id"])
        if parsed is None:
            raise _Refused(404, "Record not found")
        raw_choices = params.get("choices")
        choices = [int(value) if isinstance(value, str) and value.isascii() and value.isdigit() else value for value in raw_choices] if isinstance(raw_choices, list) else raw_choices
        _checked(await _internal(request, caller, "POST", f"{federation_account_routes.FEDERATION_TIMELINE_API_PATH}/{parsed[0]}/vote", body={"choices": choices}))
        status = await _status_after(caller, parsed[0], form="inner")
        return JSONResponse(status["poll"], headers=_NO_STORE)

    # --- Notifications and markers -------------------------------------------------------------------

    async def notifications(request: Request) -> Response:
        """Mentions, favourites, boosts/reblogs, and follows ordered by monotonic cursor ID."""
        caller = await _caller(request, "read:notifications")
        params = request.query_params
        limit = _limit(params.get("limit"))
        max_id = _notif_cursor(params.get("max_id"))
        since_id = _notif_cursor(params.get("since_id"))
        min_id = _notif_cursor(params.get("min_id"))
        wanted = set(params.getlist("types[]") or params.getlist("types"))
        excluded = set(params.getlist("exclude_types[]") or params.getlist("exclude_types"))
        supported = ("mention", "favourite", "reblog", "follow")
        enabled = {kind for kind in supported if (not wanted or kind in wanted) and kind not in excluded}
        if not enabled:
            return JSONResponse([], headers=_NO_STORE)

        def _work(builder: Builder) -> list[dict[str, Any]]:
            # Each event entry: (nid, kind, ts, actor_iri, payload)
            events: list[tuple[int, str, float, str, Any]] = []
            if "mention" in enabled:
                m_rows = builder.client.execute(
                    f"SELECT {client_store._TIMELINE_COLUMNS} FROM federation_timeline_items WHERE account_id=? AND mention=1 AND visibility!='kb' ORDER BY received_at DESC, id DESC",
                    (builder.account.id,),
                ).fetchall()
                for row in m_rows:
                    item = client_store._timeline_item(row)
                    nid = _notif_id(item.received_at, item.id, 0)
                    events.append((nid, "mention", item.received_at, item.author_iri, item))
            if "favourite" in enabled or "reblog" in enabled:
                reaction_kinds: list[str] = []
                if "favourite" in enabled:
                    reaction_kinds.append("like")
                if "reblog" in enabled:
                    reaction_kinds.append("announce")
                marks = ",".join("?" for _ in reaction_kinds)
                r_rows = builder.client.execute(
                    f"SELECT rowid, object_public_id, kind, actor_iri, received_at FROM federation_object_reactions WHERE account_id=? AND kind IN ({marks}) ORDER BY received_at DESC, rowid DESC",
                    (builder.account.id, *reaction_kinds),
                ).fetchall()
                for row in r_rows:
                    rowid = int(row[0])
                    obj_pid = int(row[1])
                    r_kind = str(row[2])
                    n_kind = "favourite" if r_kind == "like" else "reblog"
                    tag = 1 if r_kind == "like" else 2
                    ts = float(row[4])
                    events.append((_notif_id(ts, rowid, tag), n_kind, ts, str(row[3]), obj_pid))
            if "follow" in enabled:
                f_rows = builder.conn.execute(
                    "SELECT rowid, actor_iri, created_at FROM federation_followers WHERE account_id=? ORDER BY created_at DESC, rowid DESC",
                    (builder.account.id,),
                ).fetchall()
                for row in f_rows:
                    rowid = int(row[0])
                    ts = float(row[2])
                    events.append((_notif_id(ts, rowid, 3), "follow", ts, str(row[1]), None))

            filtered = [
                ev for ev in events
                if (max_id is None or ev[0] < max_id) and (since_id is None or ev[0] > since_id) and (min_id is None or ev[0] > min_id)
            ]
            if min_id is not None:
                filtered.sort(key=lambda ev: ev[0])
                selected = list(reversed(filtered[:limit]))
            else:
                filtered.sort(key=lambda ev: ev[0], reverse=True)
                selected = filtered[:limit]
            if not selected:
                return []

            mention_items = [ev[4] for ev in selected if ev[1] == "mention"]
            reaction_pids = sorted({int(ev[4]) for ev in selected if ev[1] in ("favourite", "reblog")})
            reaction_iris = [f"{origin}/ap/objects/{pid}" for pid in reaction_pids]
            reaction_items_by_iri = client_store.items_by_object_iris(builder.client, builder.account.id, reaction_iris) if reaction_iris else {}
            all_status_items = [*mention_items, *reaction_items_by_iri.values()]
            status_map = {item.id: status for item, status in zip(all_status_items, builder.statuses(all_status_items, plain_ids={item.id for item in all_status_items}))}

            actor_iris = sorted({ev[3] for ev in selected if ev[1] != "mention"})
            profiles = client_store.stored_actor_profiles(builder.client, builder.account.id, actor_iris, include_follows=True) if actor_iris else {}
            if actor_iris:
                builder.actor_numbers(actor_iris)

            out: list[dict[str, Any]] = []
            for nid, kind, ts, actor_iri, payload in selected:
                if kind == "mention":
                    status = status_map[payload.id]
                    out.append({"id": str(nid), "type": "mention", "created_at": iso_time(ts), "account": status["account"], "status": status})
                elif kind in ("favourite", "reblog"):
                    item = reaction_items_by_iri.get(f"{origin}/ap/objects/{int(payload)}")
                    account = builder.account_entity(actor_iri, profiles.get(actor_iri))
                    entry: dict[str, Any] = {"id": str(nid), "type": kind, "created_at": iso_time(ts), "account": account}
                    if item is not None:
                        entry["status"] = status_map[item.id]
                    out.append(entry)
                else:
                    out.append({"id": str(nid), "type": "follow", "created_at": iso_time(ts), "account": builder.account_entity(actor_iri, profiles.get(actor_iri))})
            return out

        entities = await _read(caller, _work)
        return _page(request, entities)

    def _marker_entities(found: dict[str, tuple[int, int, float]]) -> dict[str, Any]:
        return {name: {"last_read_id": str(value[0]), "version": value[1], "updated_at": iso_time(value[2])} for name, value in found.items()}

    async def markers(request: Request) -> Response:
        """The read positions that a client application saved (``store.mastodon_api``). A timeline without a saved position is not in the answer."""
        caller = await _caller(request, "read:statuses")
        names = request.query_params.getlist("timeline[]") or request.query_params.getlist("timeline")
        return JSONResponse(_marker_entities(await _read(caller, lambda builder: api_store.markers(builder.client, builder.account.id, names))), headers=_NO_STORE)

    async def markers_post(request: Request) -> Response:
        caller = await _caller(request, "write:statuses")
        params = await _params(request)
        wanted: dict[str, int] = {}
        for name in api_store.MARKER_TIMELINES:
            entry = params.get(name)
            raw = entry.get("last_read_id") if isinstance(entry, dict) else None
            if raw is None:
                continue
            if not (isinstance(raw, (str, int)) and not isinstance(raw, bool) and str(raw).isascii() and str(raw).isdigit() and len(str(raw)) <= 18):
                raise _Refused(422, "Validation failed: last_read_id is not a number")
            wanted[name] = int(raw)

        def _work(builder: Builder) -> dict[str, tuple[int, int, float]]:
            for name, last_read in wanted.items():
                api_store.save_marker(builder.client, builder.account.id, name, last_read, now=builder.now)
            return api_store.markers(builder.client, builder.account.id, list(wanted))

        return JSONResponse(_marker_entities(await _read(caller, _work)), headers=_NO_STORE)

    async def preferences(request: Request) -> Response:
        caller = await _caller(request, "read:accounts")
        languages = caller.account.languages
        return JSONResponse({"posting:default:visibility": "public", "posting:default:sensitive": False, "posting:default:language": languages[0] if languages else None, "reading:expand:media": "default", "reading:expand:spoilers": False}, headers=_NO_STORE)

    # --- Media ---------------------------------------------------------------------------------------

    def _media_view(answer: dict[str, Any]) -> dict[str, Any]:
        """The upload view in an answer of ``/api/federation/media`` (``{"media": view}``)."""
        view = answer.get("media")
        if not isinstance(view, dict):
            raise _Refused(500, "request_failed")
        return view

    def _media_entity(view: dict[str, Any]) -> dict[str, Any]:
        """The ``MediaAttachment`` of an upload from the view of ``/api/federation/media``. A file that the media service still processes has no ``url`` (the documented form; the client asks again with ``GET /api/v1/media/{id}``)."""
        ready = view.get("status") == "ready"
        size = _size_meta(view.get("width"), view.get("height"))
        return {
            "id": str(view.get("id")), "type": str(view.get("kind") or "image"), "url": view.get("url") if ready else None, "preview_url": (view.get("poster_url") or (view.get("url") if view.get("kind") == "image" else None)) if ready else None, "remote_url": None,
            "meta": {"original": size} if size else {}, "description": view.get("alt_text") or None, "blurhash": view.get("blurhash"),
        }

    async def media_post(request: Request) -> Response:
        """A media upload goes to the upload route of Claire: ``file`` as it is, ``description`` as the alternative text, and ``focus`` as the focal point. An image is ready at once (200); a video or an audio file waits for the media service (202)."""
        caller = await _caller(request, "write:media")
        try:
            given = await request.form()
        except Exception:
            raise _Refused(422, "Validation failed: File can't be blank") from None
        upload = given.get("file")
        if not isinstance(upload, UploadFile):
            raise _Refused(422, "Validation failed: File can't be blank")
        fields: list[tuple[str, Any]] = [("file", upload)]
        if isinstance(given.get("description"), str):
            fields.append(("alt_text", given["description"]))
        if isinstance(given.get("focus"), str) and given["focus"]:
            fields.append(("focal_point", given["focus"]))
        view = _checked(await _internal(request, caller, "POST", federation_profile.FEDERATION_MEDIA_API_PATH, form=FormData(fields)), 200, 201, 202)
        entity = _media_entity(_media_view(view))
        return JSONResponse(entity, status_code=200 if entity["url"] is not None or request.url.path == "/api/v1/media" else 202, headers=_NO_STORE)

    def _media_path(request: Request) -> str:
        media_id = request.path_params["media_id"]
        if _MEDIA_ID_RE.match(media_id) is None:
            raise _Refused(404, "Record not found")
        return f"{federation_profile.FEDERATION_MEDIA_API_PATH}/{media_id}"

    async def media_get(request: Request) -> Response:
        caller = await _caller(request, "write:media")
        view = _checked(await _internal(request, caller, "GET", _media_path(request)))
        if _media_view(view).get("status") == "failed":
            raise _Refused(422, "The media file could not be processed")
        entity = _media_entity(_media_view(view))
        return JSONResponse(entity, status_code=200 if entity["url"] is not None else 206, headers=_NO_STORE)

    async def media_put(request: Request) -> Response:
        caller = await _caller(request, "write:media")
        params = await _params(request)
        body: dict[str, Any] = {}
        if "description" in params:
            body["alt_text"] = str(params.get("description") or "")
        if params.get("focus"):
            body["focal_point"] = str(params["focus"])
        view = _checked(await _internal(request, caller, "PATCH", _media_path(request), body=body))
        return JSONResponse(_media_entity(_media_view(view)), headers=_NO_STORE)

    handlers: dict[tuple[str, str], Any] = {
        ("GET", "/api/v1/instance"): instance_v1,
        ("GET", "/api/v2/instance"): instance_v2,
        ("GET", "/api/v1/custom_emojis"): empty_list,
        ("POST", "/api/v1/apps"): apps_post,
        ("GET", "/api/v1/apps/verify_credentials"): apps_verify,
        ("GET", "/api/v1/accounts/verify_credentials"): verify_credentials,
        ("PATCH", "/api/v1/accounts/update_credentials"): update_credentials,
        ("GET", "/api/v1/accounts/relationships"): account_relationships,
        ("GET", "/api/v1/accounts/lookup"): account_lookup,
        ("GET", "/api/v1/blocks"): blocks_get,
        ("GET", "/api/v1/accounts/{account_id}"): account_get,
        ("GET", "/api/v1/accounts/{account_id}/statuses"): account_statuses,
        ("GET", "/api/v1/accounts/{account_id}/followers"): account_connections,
        ("GET", "/api/v1/accounts/{account_id}/following"): account_connections,
        ("GET", "/api/v1/accounts/{account_id}/lists"): account_lists_get,
        ("POST", "/api/v1/accounts/{account_id}/follow"): account_follow,
        ("POST", "/api/v1/accounts/{account_id}/unfollow"): account_unfollow,
        ("POST", "/api/v1/accounts/{account_id}/block"): account_block,
        ("POST", "/api/v1/accounts/{account_id}/unblock"): account_unblock,
        ("GET", "/api/v1/timelines/home"): timeline_home,
        ("GET", "/api/v1/timelines/list/{list_id}"): timeline_list,
        ("GET", "/api/v1/timelines/tag/{hashtag}"): timeline_tag,
        ("GET", "/api/v1/conversations"): conversations_get,
        ("POST", "/api/v1/conversations/{conversation_id}/read"): conversation_read,
        ("DELETE", "/api/v1/conversations/{conversation_id}"): conversation_delete,
        ("GET", "/api/v1/markers"): markers,
        ("POST", "/api/v1/markers"): markers_post,
        ("GET", "/api/v1/notifications"): notifications,
        ("GET", "/api/v1/bookmarks"): bookmarks,
        ("GET", "/api/v1/favourites"): favourites,
        ("GET", "/api/v1/filters"): empty_list,
        ("GET", "/api/v2/filters"): empty_list,
        ("GET", "/api/v1/lists"): lists_get,
        ("POST", "/api/v1/lists"): lists_post,
        ("GET", "/api/v1/lists/{list_id}"): list_get,
        ("PUT", "/api/v1/lists/{list_id}"): list_put,
        ("DELETE", "/api/v1/lists/{list_id}"): list_delete,
        ("GET", "/api/v1/lists/{list_id}/accounts"): list_accounts_get,
        ("POST", "/api/v1/lists/{list_id}/accounts"): list_accounts_post,
        ("DELETE", "/api/v1/lists/{list_id}/accounts"): list_accounts_delete,
        ("GET", "/api/v1/announcements"): empty_list,
        ("GET", "/api/v1/follow_requests"): empty_list,
        ("GET", "/api/v2/suggestions"): empty_list,
        ("GET", "/api/v1/trends/tags"): empty_list,
        ("GET", "/api/v1/trends/statuses"): empty_list,
        ("GET", "/api/v1/trends/links"): empty_list,
        ("GET", "/api/v1/preferences"): preferences,
        ("GET", "/api/v2/search"): search_v2,
        ("POST", "/api/v1/statuses"): status_post,
        ("GET", "/api/v1/statuses/{status_id}"): status_get,
        ("PUT", "/api/v1/statuses/{status_id}"): status_put,
        ("DELETE", "/api/v1/statuses/{status_id}"): status_delete,
        ("GET", "/api/v1/statuses/{status_id}/context"): status_context,
        ("POST", "/api/v1/statuses/{status_id}/favourite"): _interaction("write:favourites", "POST", "favourite"),
        ("POST", "/api/v1/statuses/{status_id}/unfavourite"): _interaction("write:favourites", "DELETE", "favourite"),
        ("POST", "/api/v1/statuses/{status_id}/reblog"): _interaction("write:statuses", "POST", "boost"),
        ("POST", "/api/v1/statuses/{status_id}/unreblog"): _interaction("write:statuses", "DELETE", "boost"),
        ("POST", "/api/v1/statuses/{status_id}/bookmark"): _interaction("write:bookmarks", "PATCH", None, body={"starred": True}),
        ("POST", "/api/v1/statuses/{status_id}/unbookmark"): _interaction("write:bookmarks", "PATCH", None, body={"starred": False}),
        ("POST", "/api/v1/statuses/{status_id}/pin"): _status_pin(True),
        ("POST", "/api/v1/statuses/{status_id}/unpin"): _status_pin(False),
        ("GET", "/api/v1/polls/{status_id}"): poll_get,
        ("POST", "/api/v1/polls/{status_id}/votes"): poll_vote,
        ("POST", "/api/v1/media"): media_post,
        ("POST", "/api/v2/media"): media_post,
        ("GET", "/api/v1/media/{media_id}"): media_get,
        ("PUT", "/api/v1/media/{media_id}"): media_put,
    }
    assert set(handlers) == set(ROUTE_KEYS)
    return [Route(path, _handler(handlers[(method, path)]), methods=[method]) for method, path in ROUTE_KEYS]
