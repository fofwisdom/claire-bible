"""Built-in OAuth 2.1 authorization server and discovery endpoints for MCP clients.

Supports:
- RFC 9728: OAuth 2.0 Protected Resource Metadata (/.well-known/oauth-protected-resource)
- RFC 8414: OAuth 2.0 Authorization Server Metadata (/.well-known/oauth-authorization-server)
- CIMD: Client ID Metadata Document (draft-ietf-oauth-client-id-metadata-document)
- RFC 7591: Dynamic Client Registration (/oauth/register)
- RFC 6749 / RFC 7636: Authorization Code Grant with S256 PKCE (/oauth/authorize, /oauth/token)
- RFC 8707: Resource Indicators (/oauth/authorize, /oauth/token, /oauth/device_authorization)
- RFC 9207: Authorization Server Issuer Identification (iss parameter on authorize redirects)
- RFC 7009: OAuth 2.0 Token Revocation (/oauth/revoke)
- RFC 8628: OAuth 2.0 Device Authorization Grant (/oauth/device_authorization, /device)
"""

from __future__ import annotations

import base64
from collections import OrderedDict, deque
from collections.abc import Sequence
from dataclasses import dataclass
import hashlib
import hmac
import html as _html
from http.cookies import SimpleCookie
import json
import logging
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import httpx
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from ..core.config import get_settings
from ..core.ports import RendererNotConfiguredError, get_web_ui_renderer
from ..i18n import get_locale, t
from ..ops.notify import push_locale
from ..store import accounts as accounts_store
from ..store import auth_db
from ..store import db as dbm
from ..store import telegram_bots
from ..store.secrets import get_secret_service
from . import oauth_cimd, security
from .mastodon_api import redirects as app_redirects
from .mastodon_api import scopes as mastodon_scopes
from .accounts_routes.common import oauth_approval_needs_step_up, same_origin
from .oauth_cimd import CimdError, _is_safe_redirect_uri, _redirect_uri_matches, _sanitize_client_name, is_cimd_client_id
from .principal import Principal, has_recent_auth, request_principal
from .security import DEFAULT_SITE_NAME, WebRuntimeConfig, client_ip, mcp_display_name, read_session_cookie

log = logging.getLogger("claire.api.oauth")

OAUTH_TX_COOKIE_NAME = "__Host-claire_oauth_tx"
LEGACY_OAUTH_TX_COOKIE_NAME = "claire_oauth_tx"
_DCR_MAX_REDIRECT_URIS = 16
# The largest body of an RFC 7591 registration request. The stored metadata is the client name (``oauth_cimd.CIMD_MAX_CLIENT_NAME_LENGTH``) and at most ``_DCR_MAX_REDIRECT_URIS`` addresses of at most ``oauth_cimd.MAX_REDIRECT_URI_LENGTH`` characters; the other metadata fields are not stored. A larger body is refused with 413 before the JSON parse (security review RATE-3).
DCR_MAX_BODY_BYTES = 16 * 1024
# The most registrations of ``/oauth/register`` that the server accepts in 24 hours, for all clients together (the IP limit alone does not stop many addresses). The count is the number of ``mcp`` clients that ``oauth_clients`` has from the last 24 hours (``dbm.count_recent_oauth_client_registrations``); a client without a grant goes after ``dbm.OAUTH_UNUSED_CLIENT_TTL`` (``dbm.prune_unused_oauth_clients``).
DCR_DAILY_REGISTRATION_CAP = 1000
_DCR_RATE_LIMIT_WINDOW_SECONDS = 60.0
_DCR_RATE_LIMIT_MAX_REQUESTS = 60
_AUTHORIZE_RATE_LIMIT_MAX_REQUESTS = 60
_TOKEN_RATE_LIMIT_MAX_REQUESTS = 120
_DEVICE_RATE_LIMIT_MAX_REQUESTS = 60
_DEVICE_VERIFY_RATE_LIMIT_MAX_REQUESTS = 30
_OAUTH_MAX_STATE_LENGTH = 512
_OAUTH_MAX_PKCE_CHALLENGE_LENGTH = 128
_TRANSIENT_PRUNE_INTERVAL_SECONDS = 300.0
_RATE_LOCK = threading.Lock()
_last_transient_prune_at = 0.0
# The request times of each ``{bucket}:{IP group}`` key, least recently used first. A key without a time in the window is removed (security review RATE-3).
_PUBLIC_ENDPOINT_WINDOWS: OrderedDict[str, deque[float]] = OrderedDict()
# The most keys that the map keeps. When a new key comes and the map is full, the least recently used key goes: an attacker with many addresses cannot grow the memory without bound, and the other clients are not refused because the map is full.
_PUBLIC_ENDPOINT_MAX_KEYS = 10_000
# The last full sweep of expired keys (``time.monotonic``). The limiter sweeps at most one time in each window.
_public_endpoint_last_sweep = 0.0

# The Mastodon-compatible client API is the API of an ActivityPub actor. An account without a USERNAME is not an actor (FEDERATION.md Section 3), so it gets no code for an application of that API.
_NOT_AN_ACTOR = "This account has no USERNAME, so it is not an ActivityPub actor. Set a USERNAME in the account settings, then sign in again."

_OAUTH_PAGE_CSS = """
:root { color-scheme: light dark; --bg: #f7f7f5; --fg: #1d1d1b; --muted: #5d5d58; --card: #ffffff; --line: #d9d9d4; --accent: #2f5d8a; --danger: #a3261d; --danger-bg: #fdeceb; }
@media (prefers-color-scheme: dark) { :root { --bg: #161615; --fg: #ececea; --muted: #a5a5a0; --card: #20201e; --line: #3a3a37; --accent: #8db6e0; --danger: #f08a80; --danger-bg: #3b1c1a; } }
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--fg); font: 16px/1.6 system-ui, -apple-system, "Noto Sans KR", sans-serif; display: flex; justify-content: center; padding: 2rem 1rem 3rem; }
main { max-width: 32rem; width: 100%; }
.card { background: var(--card); border: 1px solid var(--line); border-radius: 12px; padding: 1.5rem; margin-bottom: 1rem; }
.head { display: flex; align-items: center; gap: .75rem; margin-bottom: 1rem; }
.head h1 { margin: 0; font-size: 1.35rem; }
.hint { color: var(--muted); font-size: .9rem; margin: .25rem 0 .75rem; }
.meta { background: var(--bg); border: 1px solid var(--line); border-radius: 8px; padding: 1rem; margin: 1rem 0; }
.meta dt { font-size: .8rem; color: var(--muted); text-transform: uppercase; letter-spacing: .04em; margin-top: .5rem; }
.meta dt:first-child { margin-top: 0; }
.meta dd { margin: .15rem 0 0; font-weight: 600; overflow-wrap: anywhere; }
.badge { display: inline-flex; align-items: center; gap: .35rem; border: 1px solid var(--line); border-radius: 6px; padding: .15rem .5rem; font-size: .8rem; font-weight: 600; margin-top: .25rem; }
.scope-badge { display: inline-flex; align-items: center; gap: .4rem; border: 1px solid var(--line); border-radius: 6px; padding: .25rem .6rem; font-size: .85rem; font-weight: 600; margin: .35rem .35rem 0 0; }
.scope-write { border-color: var(--danger); color: var(--danger); background: var(--danger-bg); }
.callout { border-left: 3px solid var(--danger); background: var(--danger-bg); color: var(--danger); padding: .75rem; border-radius: 6px; font-size: .9rem; margin: .75rem 0; display: flex; gap: .5rem; align-items: flex-start; }
.errors { border-left: 3px solid var(--danger); background: var(--danger-bg); color: var(--danger); padding: .75rem; border-radius: 6px; font-size: .9rem; margin: 0 0 1rem; display: flex; gap: .5rem; align-items: center; }
label { display: block; font-weight: 600; margin: .75rem 0 .25rem; }
label.choice { display: flex; gap: .6rem; align-items: flex-start; font-weight: 400; border: 1px solid var(--line); border-radius: 8px; padding: .75rem; margin: 0 0 .75rem; }
label.choice input { margin-top: .3rem; }
label.choice .hint { margin: 0; }
input[type=text] { width: 100%; padding: .55rem .65rem; font: inherit; color: inherit; background: var(--bg); border: 1px solid var(--line); border-radius: 6px; }
button, a.btn { display: inline-flex; align-items: center; justify-content: center; gap: .45rem; width: 100%; padding: .65rem 1rem; font: inherit; font-weight: 600; border-radius: 8px; cursor: pointer; text-decoration: none; border: 1px solid transparent; margin-top: .65rem; }
button.primary, a.btn.primary { background: var(--accent); color: #fff; }
button.secondary { background: transparent; color: var(--fg); border-color: var(--line); }
"""


class OAuthTargetError(ValueError):
    """Raised when an RFC 8707 resource parameter fails validation."""

    def __init__(self, description: str) -> None:
        super().__init__(description)
        self.error = "invalid_target"
        self.description = description


class ClientCredentialConflictError(ValueError):
    """Raised when OAuth client credentials in Basic authorization and request parameters conflict or are malformed."""


@dataclass(frozen=True, slots=True)
class _ResolvedClient:
    client_id: str
    client_name: str
    redirect_uris: tuple[str, ...]
    is_cimd: bool
    origin: str
    client_secret_hash: str | None
    token_endpoint_auth_method: str
    # The API family of the client (``dbm.OAUTH_CLIENT_APIS``). A CIMD client and a client of ``/oauth/register`` are ``mcp``; an application of ``POST /api/v1/apps`` is ``mastodon``.
    api: str = "mcp"
    # The scopes that an application of the Mastodon-compatible client API registered. ``None`` for an ``mcp`` client.
    scopes: str | None = None


def canonical_mcp_resource(public_origin: str) -> str:
    """Return the canonical RFC 8707 resource URI for this server's MCP endpoint."""
    return f"{public_origin.rstrip('/')}/mcp"


def normalize_and_validate_resource(raw_values: Sequence[str] | str | None, public_origin: str) -> str:
    """Validate optional RFC 8707 resource indicator(s) and return the canonical MCP resource URI."""
    target = canonical_mcp_resource(public_origin)
    if raw_values is None:
        return target
    if isinstance(raw_values, str):
        values = [raw_values]
    else:
        values = list(raw_values)
    if not values:
        return target

    orig_parts = urlsplit(public_origin.rstrip("/"))
    orig_scheme = orig_parts.scheme.lower()
    orig_netloc = orig_parts.netloc.lower()

    for raw in values:
        if not isinstance(raw, str) or not raw:
            raise OAuthTargetError("Invalid empty resource parameter")
        if any(ord(ch) <= 0x20 or ord(ch) >= 0x7F for ch in raw) or "#" in raw or "?" in raw:
            raise OAuthTargetError("Resource must be an absolute URI without query or fragment")
        try:
            parsed = urlsplit(raw)
        except ValueError as exc:
            raise OAuthTargetError("Malformed resource URI") from exc
        if parsed.scheme.lower() != orig_scheme or parsed.netloc.lower() != orig_netloc:
            raise OAuthTargetError("Resource origin does not match this server")
        if parsed.username is not None or parsed.password is not None:
            raise OAuthTargetError("Resource URI must not contain userinfo")
        if parsed.path not in ("", "/", "/mcp"):
            raise OAuthTargetError("Unsupported resource path")

    if len(set(values)) > 1:
        raise OAuthTargetError("Conflicting resource parameters")
    return target


def _oauth_tx_cookie_name(config: WebRuntimeConfig) -> str:
    return OAUTH_TX_COOKIE_NAME if config.secure_cookie else LEGACY_OAUTH_TX_COOKIE_NAME


def _set_oauth_tx_cookie(response: Response, config: WebRuntimeConfig, tx_id: str) -> None:
    fn = getattr(security, "set_oauth_tx_cookie", None)
    if fn is not None:
        fn(response, config, tx_id)
        return
    response.set_cookie(
        _oauth_tx_cookie_name(config),
        tx_id,
        max_age=600,
        path="/",
        secure=config.secure_cookie,
        httponly=True,
        samesite="lax",
    )


def _clear_oauth_tx_cookie(response: Response, config: WebRuntimeConfig) -> None:
    fn = getattr(security, "clear_oauth_tx_cookie", None)
    if fn is not None:
        fn(response, config)
        return
    response.delete_cookie(_oauth_tx_cookie_name(config), path="/", secure=config.secure_cookie, httponly=True, samesite="lax")
    if config.secure_cookie:
        response.delete_cookie(LEGACY_OAUTH_TX_COOKIE_NAME, path="/", secure=True, httponly=True, samesite="lax")


def _read_oauth_tx_cookie(request: Request, config: WebRuntimeConfig) -> str | None:
    fn = getattr(security, "read_oauth_tx_cookie", None)
    if fn is not None:
        return fn(request.scope, secure_cookie=config.secure_cookie)
    raw_headers = [val for key, val in request.scope.get("headers", []) if key.lower() == b"cookie"]
    if not raw_headers:
        return None
    cookie = SimpleCookie()
    for hdr in raw_headers:
        try:
            cookie.load(hdr.decode("latin-1"))
        except Exception:
            return None
    names = (OAUTH_TX_COOKIE_NAME,) if config.secure_cookie else (OAUTH_TX_COOKIE_NAME, LEGACY_OAUTH_TX_COOKIE_NAME)
    for name in names:
        morsel = cookie.get(name)
        if morsel is not None:
            return morsel.value
    return None


def _sweep_public_rate_windows(cutoff: float) -> None:
    """Remove each key whose times are all at or before ``cutoff``. The caller holds ``_RATE_LOCK``."""
    for key in [key for key, window in _PUBLIC_ENDPOINT_WINDOWS.items() if not window or window[-1] <= cutoff]:
        del _PUBLIC_ENDPOINT_WINDOWS[key]


def _check_public_rate_limit(bucket: str, ip: str, limit: int) -> bool:
    """Return True if the request is within the rate window of its IP group (``auth_db.rate_limit_address_group``: an IPv6 address counts as its /64), False if throttled."""
    global _public_endpoint_last_sweep
    if not ip or ip == "-":
        return True
    key = f"{bucket}:{auth_db.rate_limit_address_group(ip)}"
    now = time.monotonic()
    cutoff = now - _DCR_RATE_LIMIT_WINDOW_SECONDS
    with _RATE_LOCK:
        if now - _public_endpoint_last_sweep >= _DCR_RATE_LIMIT_WINDOW_SECONDS:
            _sweep_public_rate_windows(cutoff)
            _public_endpoint_last_sweep = now
        window = _PUBLIC_ENDPOINT_WINDOWS.get(key)
        if window is None:
            while len(_PUBLIC_ENDPOINT_WINDOWS) >= _PUBLIC_ENDPOINT_MAX_KEYS:
                _PUBLIC_ENDPOINT_WINDOWS.popitem(last=False)
            window = deque()
            _PUBLIC_ENDPOINT_WINDOWS[key] = window
        else:
            _PUBLIC_ENDPOINT_WINDOWS.move_to_end(key)
        while window and window[0] <= cutoff:
            window.popleft()
        if len(window) >= limit:
            return False
        window.append(now)
        return True


def _svg_icon(name: str) -> str:
    """Render a small monochrome currentColor SVG icon (PRINCIPLES.md G1)."""
    paths = {
        "shield": '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>',
        "alert": '<path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/>',
        "check": '<polyline points="20 6 9 17 4 12"/>',
        "book": '<path d="M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2z"/><path d="M22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z"/>',
        "device": '<rect x="2" y="3" width="20" height="14" rx="2" ry="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="17" x2="12" y2="21"/>',
    }
    inner = paths.get(name, paths["shield"])
    return f'<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="flex-shrink:0;vertical-align:text-bottom;" aria-hidden="true">{inner}</svg>'


def _h(value: Any) -> str:
    """Escape value for HTML text and quoted attributes."""
    return _html.escape("" if value is None else str(value), quote=True)


def _favicon_tags() -> str:
    """Render favicon head tags when the web UI renderer port is configured."""
    try:
        return get_web_ui_renderer().render_favicon_head_tags(include_pwa_register=False)
    except RendererNotConfiguredError:
        return '<link rel="icon" href="/favicon.svg" type="image/svg+xml">'


def _extract_client_credentials(request: Request, params: dict[str, Any]) -> tuple[str | None, str | None]:
    """Extract client_id and client_secret from Basic Authorization header or body parameters."""
    req_client_id = str(params.get("client_id") or "").strip() or None
    req_secret = str(params.get("client_secret") or "").strip() or None
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("basic "):
        raw_b64 = auth_header[6:].strip()
        try:
            decoded = base64.b64decode(raw_b64.encode("ascii"), validate=True).decode("latin-1")
        except Exception as exc:
            raise ClientCredentialConflictError("Invalid HTTP Basic authorization header") from exc
        if ":" not in decoded:
            raise ClientCredentialConflictError("Invalid HTTP Basic authorization header")
        basic_id, basic_secret = decoded.split(":", 1)
        if not basic_id:
            raise ClientCredentialConflictError("Missing client_id in HTTP Basic authorization header")
        if req_client_id and req_client_id != basic_id:
            raise ClientCredentialConflictError("Conflicting client_id in Authorization header and request parameters")
        if req_secret and basic_secret and req_secret != basic_secret:
            raise ClientCredentialConflictError("Conflicting client_secret in Authorization header and request parameters")
        if not req_client_id:
            req_client_id = basic_id
        if not req_secret and basic_secret:
            req_secret = basic_secret
    return req_client_id, req_secret


def _resolve_client_credentials(request: Request, params: dict[str, Any]) -> tuple[str | None, str | None, JSONResponse | None]:
    """Resolve client credentials or return an invalid_client JSON response on conflicting Basic and body inputs."""
    try:
        req_cid, req_secret = _extract_client_credentials(request, params)
    except ClientCredentialConflictError as exc:
        return None, None, JSONResponse({"error": "invalid_client", "error_description": str(exc)}, status_code=401, headers={"Cache-Control": "no-store"})
    return req_cid, req_secret, None


def _verify_pkce(code_verifier: str, code_challenge: str, method: str = "S256") -> bool:
    """Verify PKCE S256 code_verifier against code_challenge (OAuth 2.1 requires S256)."""
    if method != "S256" or not code_verifier or not code_challenge:
        return False
    try:
        digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    except UnicodeEncodeError:
        return False
    computed = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return hmac.compare_digest(computed, code_challenge.rstrip("="))


def _resolve_session_account(conn: Any, cookie_token: str | None) -> tuple[accounts_store.Account, Any] | tuple[None, None]:
    """Validate cookie session token and return active (account, binding) or (None, None)."""
    if not cookie_token or not dbm.plausible_session_token(cookie_token):
        return None, None
    binding = accounts_store.validate_session_binding(conn, cookie_token)
    if binding is None:
        return None, None
    try:
        acc = accounts_store.AccountStore(conn).get(binding.account_id)
    except accounts_store.AccountNotFound:
        return None, None
    if acc.status not in accounts_store.CREDENTIAL_ACCEPTING_STATUSES:
        return None, None
    return acc, binding


# The text name (``LOGIN_NOTICE_KEYS`` of ``accounts_routes.login``) that the sign-in page shows when an approval needs a new sign-in.
_STEP_UP_LOGIN_NOTICE = "reauth_required"


def _approval_needs_step_up(api: str, scope: str) -> bool:
    """A grant with write access and each grant of the Mastodon-compatible client API need a recent sign-in (security review AUTH-2): a session that a thief took cannot give a client such access without the password or the IdP."""
    sentinel_origin = "https://oauth.invalid"
    resource = mastodon_scopes.api_resource(sentinel_origin) if api == "mastodon" else ""
    return oauth_approval_needs_step_up(resource, scope, origin=sentinel_origin)


def _session_recently_authenticated(binding: accounts_store.CredentialBinding) -> bool:
    """The step-up check of the session of the browser (``principal.has_recent_auth``, ``STEP_UP_WINDOW_SECONDS``)."""
    return has_recent_auth(
        Principal(
            account_id=binding.account_id,
            server_role=None,
            scope="owner",
            channel="cookie",
            credential_id=binding.credential_id,
            authenticated_at=binding.authenticated_at,
        )
    )


def _authorize_step_up_response(
    conn: Any,
    config: WebRuntimeConfig,
    *,
    tx_id: str,
    client_id: str,
    redirect_uri: str,
    code_challenge: str,
    scope: str,
    state: str,
    client_name: str,
    resource: str,
    api: str,
) -> Response:
    """Send the browser to the sign-in page with the transaction of this request; after the new sign-in the sign-in page sends it back to the consent page (``/oauth/authorize?tx=``). The transaction stays open."""
    tx = tx_id or dbm.create_oauth_pending_request(
        conn,
        client_id=client_id,
        redirect_uri=redirect_uri,
        code_challenge=code_challenge,
        code_challenge_method="S256",
        scope=scope,
        state=state or None,
        client_name=client_name,
        resource=resource,
        scope_parser=_scope_parser(api),
    )
    resp = Response(status_code=303, headers={"Location": f"/login?tx={quote(tx, safe='')}&notice={_STEP_UP_LOGIN_NOTICE}", "Referrer-Policy": "same-origin", "Cache-Control": "no-store"})
    _set_oauth_tx_cookie(resp, config, tx)
    return resp


def _device_step_up_response(user_code: str) -> Response:
    """Send the browser to the sign-in page; after the new sign-in it comes back to the device page with the same code."""
    target = "/device" + (f"?user_code={quote(user_code, safe='')}" if user_code else "")
    return Response(status_code=303, headers={"Location": f"/login?next={quote(target, safe='')}&notice={_STEP_UP_LOGIN_NOTICE}", "Referrer-Policy": "same-origin", "Cache-Control": "no-store"})


async def _parse_request_params(request: Request) -> tuple[dict[str, Any], Sequence[str] | str | None]:
    """Parse JSON or form parameters and preserve repeated RFC 8707 resource values."""
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    raw_body = await request.body()
    if not raw_body:
        return {}, None
    if content_type == "application/json" or content_type.endswith("+json"):
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except Exception:
            return {}, None
        if not isinstance(payload, dict):
            return {}, None
        raw_res = payload.get("resource")
        if isinstance(raw_res, list):
            res_values: Sequence[str] | str | None = [str(v) for v in raw_res]
        elif raw_res is not None:
            res_values = str(raw_res)
        else:
            res_values = None
        return payload, res_values
    if content_type == "application/x-www-form-urlencoded":
        parsed = parse_qs(raw_body.decode("utf-8"), keep_blank_values=True)
        flat = {k: (v[-1] if v else "") for k, v in parsed.items()}
        res_list = parsed.get("resource")
        return flat, res_list
    try:
        form = await request.form()
        flat = {k: str(v) for k, v in form.items()}
        res_list = [str(v) for v in form.getlist("resource")] if "resource" in form else None
        return flat, res_list
    except Exception:
        return {}, None


async def _resolve_oauth_client(
    request: Request,
    conn: Any,
    client_id: str,
    *,
    redirect_uri: str | None = None,
    unknown_status: int = 400,
) -> tuple[_ResolvedClient | None, tuple[str, str, int] | None]:
    """Resolve either a CIMD URL client or a registered DCR client."""
    config: WebRuntimeConfig = request.app.state.runtime_config
    allow_http = bool(getattr(request.app.state, "allow_http_cimd_for_tests", False))
    fetcher = getattr(request.app.state, "cimd_fetcher", None)
    req_ip = client_ip(request.scope, config.trusted_proxies)

    if client_id.startswith("http://") and not allow_http:
        return None, ("invalid_client", "CIMD client_id must use the https scheme", unknown_status)

    if is_cimd_client_id(client_id, allow_http_for_tests=allow_http):
        try:
            meta = await oauth_cimd.fetch_cimd_metadata(
                client_id,
                client_ip=req_ip,
                allow_http_for_tests=allow_http,
                fetcher=fetcher,
            )
        except CimdError as exc:
            status = 429 if exc.status_code == 429 else unknown_status
            return None, (exc.error, exc.description, status)
        if redirect_uri is not None and not oauth_cimd.verify_cimd_redirect_uri(meta, redirect_uri):
            return None, ("invalid_request", "redirect_uri mismatch", 400)
        return (
            _ResolvedClient(
                client_id=meta.client_id,
                client_name=meta.client_name,
                redirect_uris=meta.redirect_uris,
                is_cimd=True,
                origin=meta.origin,
                client_secret_hash=None,
                token_endpoint_auth_method=meta.token_endpoint_auth_method,
            ),
            None,
        )

    client = dbm.get_oauth_client(conn, client_id)
    if not client:
        return None, ("invalid_client", "Unknown or unregistered client_id", unknown_status)
    redirect_uris = tuple(str(u) for u in (client.get("redirect_uris") or []))
    api = "mastodon" if client.get("api") == "mastodon" else "mcp"
    if redirect_uri is not None:
        matches = app_redirects.redirect_uri_registered(redirect_uris, redirect_uri) if api == "mastodon" else any(_redirect_uri_matches(reg, redirect_uri) for reg in redirect_uris)
        if not redirect_uris or not matches:
            return None, ("invalid_request", "redirect_uri mismatch", 400)
    secret_hash = client.get("client_secret")
    auth_method = "client_secret_post" if secret_hash else "none"
    return (
        _ResolvedClient(
            client_id=str(client["client_id"]),
            client_name=str(client.get("client_name") or "External MCP Client"),
            redirect_uris=redirect_uris,
            is_cimd=False,
            origin="",
            client_secret_hash=str(secret_hash) if secret_hash else None,
            token_endpoint_auth_method=auth_method,
            api=api,
            scopes=str(client.get("scopes") or mastodon_scopes.DEFAULT_SCOPE) if api == "mastodon" else None,
        ),
        None,
    )


def _registered_api(conn: Any, client_id: str) -> str:
    """The API family of a ``client_id``: ``mastodon`` for a registered application of the Mastodon-compatible client API, else ``mcp`` (a CIMD address, a client of ``/oauth/register``, or an unknown value, which the client lookup refuses later)."""
    if client_id.startswith(("http://", "https://")):
        return "mcp"
    client = dbm.get_oauth_client(conn, client_id)
    return "mastodon" if client is not None and client.get("api") == "mastodon" else "mcp"


def _resource_api(resource: str, origin: str) -> str:
    """The API family of a stored resource (the audience of a transaction, a code, or a token)."""
    return "mastodon" if resource == mastodon_scopes.api_resource(origin) else "mcp"


def _redirect_uri_allowed(api: str, redirect_uri: str) -> bool:
    """The form rule of a redirect address for the API family (the match with the registered addresses is in ``_resolve_oauth_client``)."""
    return app_redirects.is_application_redirect_uri(redirect_uri) if api == "mastodon" else _is_safe_redirect_uri(redirect_uri)


def _scope_parser(api: str) -> Any:
    return mastodon_scopes.parse_scope if api == "mastodon" else dbm.parse_oauth_scope


def _application_request(params: Any, resolved: _ResolvedClient, origin: str) -> tuple[str, str] | tuple[None, tuple[str, str]]:
    """Check the scope, the PKCE values, and the resource of an authorization request of an application of the Mastodon-compatible client API. Return ``(scope, resource)``, or ``(None, (error, description))``.

    PKCE is not necessary for such an application (the documentation of the Mastodon API makes it optional, and the application proves itself with its secret at the token endpoint), but a request with a challenge must use ``S256``, and the token request must then give the verifier. The scope must be in the scopes that the application registered.
    """
    challenge = str(params.get("code_challenge") or "")
    method = str(params.get("code_challenge_method") or "")
    if (challenge or method) and (method != "S256" or not challenge):
        return None, ("invalid_request", "PKCE needs code_challenge with the method S256")
    try:
        scope = mastodon_scopes.parse_scope(params.get("scope"))
    except mastodon_scopes.MastodonScopeError as exc:
        return None, ("invalid_scope", str(exc))
    if not mastodon_scopes.covered_by(scope, resolved.scopes or mastodon_scopes.DEFAULT_SCOPE):
        return None, ("invalid_scope", "The application did not register the requested scope")
    resource = mastodon_scopes.api_resource(origin)
    raw_resources = params.getlist("resource") if "resource" in params else []
    if any(str(value) != resource for value in raw_resources):
        return None, ("invalid_target", "Resource does not match the API of the application")
    return scope, resource


def _permit_consent_form_redirect(request: Request, redirect_uri: str) -> None:
    """Let the consent form of this answer go to an ``http`` loopback redirect_uri (CSP ``form-action``, see ``oauth_cimd.loopback_form_action_source``) or to an address with an own scheme of an application (``mastodon_api.redirects.form_action_source``)."""
    source = oauth_cimd.loopback_form_action_source(redirect_uri) or app_redirects.form_action_source(redirect_uri)
    if source is not None:
        request.scope.setdefault("state", {})[security.FORM_ACTION_SOURCE_STATE_KEY] = source


def _redirect_origin_for_log(redirect_uri: str) -> str:
    """Return scheme, host, and port of a redirect_uri for a log line, without path and query."""
    try:
        parsed = urlsplit(redirect_uri)
    except ValueError:
        return "-"
    return f"{parsed.scheme}://{parsed.netloc}"[:200] if parsed.scheme and parsed.netloc else "-"


def _log_oauth_refusal(request: Request, response: Response, params: Any) -> None:
    """Write the OAuth error code and description of a refused request to the log. The access log has the status only, so a support bundle could not show the cause."""
    if response.status_code < 400 or not isinstance(response, JSONResponse):
        return
    try:
        payload = json.loads(bytes(response.body).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return
    if not isinstance(payload, dict) or not payload.get("error"):
        return
    # The device flow gives these two answers to each poll before the user decides (RFC 8628 Section 3.5).
    if payload["error"] in ("authorization_pending", "slow_down"):
        return
    log.info(
        "oauth refusal method=%s path=%s status=%d error=%s description=%r client_id=%r redirect_origin=%s",
        request.method,
        request.url.path,
        response.status_code,
        payload["error"],
        str(payload.get("error_description") or "")[:200],
        str(params.get("client_id") or "")[:200],
        _redirect_origin_for_log(str(params.get("redirect_uri") or "")),
    )


def _verify_client_secret(resolved: _ResolvedClient, req_secret: str | None) -> bool:
    """Verify confidential DCR client secret or ensure public/CIMD clients present no secret."""
    if resolved.client_secret_hash is not None:
        if not req_secret:
            return False
        return dbm.verify_oauth_secret(req_secret, resolved.client_secret_hash)
    return req_secret is None


def _client_badge_text(client_id: str, *, allow_http: bool = False, origin: str = "") -> str:
    """Return display badge text indicating CIMD origin or registered DCR client."""
    if is_cimd_client_id(client_id, allow_http_for_tests=allow_http):
        resolved_origin = origin or f"{urlsplit(client_id).scheme}://{urlsplit(client_id).netloc}"
        return t("auth.oauth.client_origin_badge", origin=resolved_origin)
    return t("auth.oauth.client_dcr_badge")


def _scope_summary_html(scope: str) -> str:
    tokens = str(scope or "readonly").strip().split()
    badges: list[str] = []
    if "write" in tokens:
        badges.append(f'<span class="scope-badge scope-write">{_svg_icon("alert")} write</span>')
    if "readonly" in tokens or not badges:
        label = "readonly" if ("readonly" in tokens or not tokens) else _h(scope)
        badges.append(f'<span class="scope-badge">{_svg_icon("book")} {label}</span>')
    details = f'<p class="hint">{_h(t("auth.oauth.scope_readonly"))}</p>'
    if "write" in tokens:
        details += f'<div class="callout" role="alert">{_svg_icon("alert")}<span>{_h(t("auth.oauth.scope_write"))}</span></div>'
    return "".join(badges) + details


def _application_scope_summary_html(scope: str) -> str:
    """The scope part of the consent page for an application of the Mastodon-compatible client API: each requested scope name, then what the scopes permit and what they never permit."""
    names = scope.split()
    acts = any(name == "follow" or name == "write" or name.startswith("write:") for name in names)
    reads = any(name == "read" or name.startswith("read:") or name == "follow" for name in names)
    badges = "".join(f'<span class="scope-badge{" scope-write" if name == "follow" or name.startswith("write") else ""}">{_h(name)}</span>' for name in names)
    details = ""
    if reads:
        details += f'<p class="hint">{_h(t("auth.oauth.app.scope_read"))}</p>'
    elif "profile" in names:
        details += f'<p class="hint">{_h(t("auth.oauth.app.scope_profile"))}</p>'
    if acts:
        details += f'<div class="callout" role="alert">{_svg_icon("alert")}<span>{_h(t("auth.oauth.app.scope_write"))}</span></div>'
    details += f'<p class="hint">{_h(t("auth.oauth.app.no_kb"))}</p>'
    return badges + details


def _render_code_page(*, client_name: str, code: str | None, site_name: str = DEFAULT_SITE_NAME) -> str:
    """The page for the redirect address ``urn:ietf:wg:oauth:2.0:oob``: the authorization code for a copy into the application, or the text of a refusal when ``code`` is ``None``. No script."""
    body = (
        f'<p class="hint">{_h(t("auth.oauth.code.denied", client=client_name))}</p>'
        if code is None
        else f'<p class="hint">{_h(t("auth.oauth.code.hint"))}</p><input type="text" readonly value="{_h(code)}" aria-label="{_h(t("auth.oauth.code.title", client=client_name))}">'
    )
    return f"""<!doctype html>
<html lang="{_h(get_locale())}">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="robots" content="noindex, nofollow">
    <title>{_h(t("auth.oauth.page_title", server=site_name))}</title>
    {_favicon_tags()}
    <style>{_OAUTH_PAGE_CSS}</style>
</head>
<body>
    <main>
        <div class="card">
            <div class="head">
                <img src="/favicon.svg" alt="{_h(site_name)}" width="32" height="32">
                <h1>{_h(t("auth.oauth.code.title", client=client_name))}</h1>
            </div>
            {body}
        </div>
    </main>
</body>
</html>
"""


def _render_authorize_page(
    *,
    client_name: str,
    client_id: str,
    client_badge: str,
    redirect_uri: str,
    resource: str,
    state: str,
    code_challenge: str,
    code_challenge_method: str,
    scope: str,
    has_valid_cookie: bool,
    error_msg: str | None = None,
    tx_id: str = "",
    account_name: str = "",
    api: str = "mcp",
    unverified_client: bool,
    site_name: str = DEFAULT_SITE_NAME,
) -> str:
    """Render zero-JS HTML OAuth 2.1 consent page with monochrome SVG icons and i18n. ``api`` is the API family of the client: an application of the Mastodon-compatible client API gets the text of an ActivityPub account, its scope names, and no write choice. ``unverified_client``: the client registered itself (``/oauth/register`` or ``POST /api/v1/apps``), so its name is not verified, and the page shows a warning (security review AUTH-5)."""
    esc_client_name = _h(client_name)
    esc_client_id = _h(client_id)
    esc_badge = _h(t("auth.oauth.app.badge") if api == "mastodon" else client_badge)
    esc_redirect_uri = _h(redirect_uri)
    esc_resource = _h(resource)
    esc_state = _h(state)
    esc_challenge = _h(code_challenge)
    # A request without PKCE (an application of the Mastodon-compatible client API) has no method in the form: a method without a challenge is not a valid request.
    esc_method = _h(code_challenge_method if code_challenge else "")
    esc_scope = _h(scope)
    esc_tx = _h(tx_id)
    locale = _h(get_locale())
    error_html = f'<div class="errors" role="alert">{_svg_icon("alert")}<span>{_h(error_msg)}</span></div>' if error_msg else ""
    unverified_html = f'<div class="callout" role="note" data-oauth-unverified-client>{_svg_icon("alert")}<span>{_h(t("auth.oauth.unverified_client", server=site_name))}</span></div>' if unverified_client else ""

    hidden_tx = f'<input type="hidden" name="tx" value="{esc_tx}">' if tx_id else ""
    subtitle = _h(t("auth.oauth.app.subtitle" if api == "mastodon" else "auth.oauth.subtitle", account=account_name)) if (has_valid_cookie and account_name) else _h(t("auth.oauth.session_required"))
    account_meta_html = f"<dt>{_h(t('auth.field.username'))}</dt><dd>{_h(account_name)}</dd>" if (has_valid_cookie and account_name) else ""
    write_choice_html = ""
    if has_valid_cookie and api == "mcp" and "write" in scope.split():
        write_choice_html = (
            '<input type="hidden" name="write_choice" value="1">'
            '<label class="choice"><input type="checkbox" name="grant_write" value="1" checked>'
            f'<span><strong>{_h(t("auth.oauth.grant_write_label"))}</strong><br><span class="hint">{_h(t("auth.oauth.grant_write_hint"))}</span></span></label>'
        )

    if has_valid_cookie:
        action_buttons = f"""
        <form method="post" action="/oauth/authorize">
            {hidden_tx}
            <input type="hidden" name="client_id" value="{esc_client_id}">
            <input type="hidden" name="redirect_uri" value="{esc_redirect_uri}">
            <input type="hidden" name="resource" value="{esc_resource}">
            <input type="hidden" name="state" value="{esc_state}">
            <input type="hidden" name="code_challenge" value="{esc_challenge}">
            <input type="hidden" name="code_challenge_method" value="{esc_method}">
            <input type="hidden" name="scope" value="{esc_scope}">
            <input type="hidden" name="action" value="approve">
            {write_choice_html}
            <button type="submit" class="primary">{_svg_icon("check")} {_h(t("auth.oauth.approve"))}</button>
        </form>
        <form method="post" action="/oauth/authorize">
            {hidden_tx}
            <input type="hidden" name="client_id" value="{esc_client_id}">
            <input type="hidden" name="redirect_uri" value="{esc_redirect_uri}">
            <input type="hidden" name="resource" value="{esc_resource}">
            <input type="hidden" name="state" value="{esc_state}">
            <input type="hidden" name="action" value="deny">
            <button type="submit" class="secondary">{_h(t("auth.oauth.deny"))}</button>
        </form>
        """
    else:
        login_href = f"/login?tx={quote(tx_id, safe='')}" if tx_id else "/login"
        action_buttons = f'<a class="btn primary" href="{_h(login_href)}">{_svg_icon("shield")} {_h(t("auth.oauth.sign_in_continue"))}</a>'

    return f"""<!doctype html>
<html lang="{locale}">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="robots" content="noindex, nofollow">
    <title>{_h(t("auth.oauth.page_title", server=site_name))}</title>
    {_favicon_tags()}
    <style>{_OAUTH_PAGE_CSS}</style>
</head>
<body>
    <main>
        <div class="card">
            <div class="head">
                <img src="/favicon.svg" alt="{_h(site_name)}" width="32" height="32">
                <h1>{_h(t("auth.oauth.title", client=client_name))}</h1>
            </div>
            <p class="hint">{subtitle}</p>
            {error_html}
            {unverified_html}
            <dl class="meta">
                {account_meta_html}
                <dt>{_h(t("auth.oauth.client_label"))}</dt>
                <dd>{esc_client_name}<br><span class="badge">{esc_badge}</span></dd>
                <dt>{_h(t("auth.oauth.client_id_label"))}</dt>
                <dd><code>{esc_client_id}</code></dd>
                <dt>{_h(t("auth.oauth.resource_label"))}</dt>
                <dd><code>{esc_resource}</code></dd>
                <dt>{_h(t("auth.oauth.redirect_label"))}</dt>
                <dd>{esc_redirect_uri}</dd>
                <dt>{_h(t("auth.oauth.scope_label"))}</dt>
                <dd>{_application_scope_summary_html(scope) if api == "mastodon" else _scope_summary_html(scope)}</dd>
            </dl>
            {action_buttons}
        </div>
    </main>
</body>
</html>
"""


def _render_device_page(
    *,
    user_code: str = "",
    record: dict[str, Any] | None = None,
    account_name: str = "",
    client_badge: str = "",
    resource: str = "",
    error_msg: str | None = None,
    status_msg: str | None = None,
    unverified_client: bool = False,
    site_name: str = DEFAULT_SITE_NAME,
) -> str:
    """Render zero-JS RFC 8628 /device verification and consent HTML. The code form and the consent part tell the person to approve only a code that they started (RFC 8628 Section 5.4, security review AUTH-5). ``unverified_client``: the client of the code registered itself, and the consent part shows the warning of the consent page."""
    locale = _h(get_locale())
    own_code_html = f'<div class="callout" role="note" data-device-own-code>{_svg_icon("alert")}<span>{_h(t("auth.device.own_code_only"))}</span></div>'
    unverified_html = f'<div class="callout" role="note" data-oauth-unverified-client>{_svg_icon("alert")}<span>{_h(t("auth.oauth.unverified_client", server=site_name))}</span></div>' if unverified_client else ""
    error_html = f'<div class="errors" role="alert">{_svg_icon("alert")}<span>{_h(error_msg)}</span></div>' if error_msg else ""
    status_html = f'<div class="callout" style="border-color:var(--accent);color:var(--fg);background:var(--bg);" role="status">{_svg_icon("check")}<span>{_h(status_msg)}</span></div>' if status_msg else ""

    if status_msg:
        body_inner = status_html
    elif record is not None:
        client_id = str(record["client_id"])
        client_name = str(record.get("client_name") or client_id)
        scope = str(record.get("scope") or "readonly")
        esc_code = _h(record["user_code"])
        resolved_resource = str(record.get("resource") or resource)
        subtitle = _h(t("auth.oauth.subtitle", account=account_name)) if account_name else _h(t("auth.device.subtitle"))
        account_meta_html = f"<dt>{_h(t('auth.field.username'))}</dt><dd>{_h(account_name)}</dd>" if account_name else ""
        body_inner = f"""
        <p class="hint">{subtitle}</p>
        {error_html}
        {own_code_html}
        {unverified_html}
        <dl class="meta">
            {account_meta_html}
            <dt>{_h(t("auth.oauth.client_label"))}</dt>
            <dd>{_h(client_name)}<br><span class="badge">{_h(client_badge)}</span></dd>
            <dt>{_h(t("auth.oauth.client_id_label"))}</dt>
            <dd><code>{_h(client_id)}</code></dd>
            <dt>{_h(t("auth.oauth.resource_label"))}</dt>
            <dd><code>{_h(resolved_resource)}</code></dd>
            <dt>{_h(t("auth.device.code_label"))}</dt>
            <dd><code>{esc_code}</code></dd>
            <dt>{_h(t("auth.oauth.scope_label"))}</dt>
            <dd>{_scope_summary_html(scope)}</dd>
        </dl>
        <form method="post" action="/device">
            <input type="hidden" name="user_code" value="{esc_code}">
            <input type="hidden" name="action" value="approve">
            <button type="submit" class="primary">{_svg_icon("check")} {_h(t("auth.oauth.approve"))}</button>
        </form>
        <form method="post" action="/device">
            <input type="hidden" name="user_code" value="{esc_code}">
            <input type="hidden" name="action" value="deny">
            <button type="submit" class="secondary">{_h(t("auth.oauth.deny"))}</button>
        </form>
        """
    else:
        body_inner = f"""
        <p class="hint">{_h(t("auth.device.subtitle"))}</p>
        {error_html}
        {own_code_html}
        <form method="post" action="/device">
            <input type="hidden" name="action" value="lookup">
            <label for="user_code">{_h(t("auth.device.code_label"))}</label>
            <input id="user_code" name="user_code" type="text" value="{_h(user_code)}" required autocomplete="off" autocapitalize="characters" spellcheck="false" placeholder="ABCD-EFGH">
            <p class="hint">{_h(t("auth.device.code_hint"))}</p>
            <button type="submit" class="primary">{_svg_icon("device")} {_h(t("auth.device.lookup"))}</button>
        </form>
        """

    return f"""<!doctype html>
<html lang="{locale}">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="robots" content="noindex, nofollow">
    <title>{_h(t("auth.device.page_title", server=site_name))}</title>
    {_favicon_tags()}
    <style>{_OAUTH_PAGE_CSS}</style>
</head>
<body>
    <main>
        <div class="card">
            <div class="head">
                <img src="/favicon.svg" alt="{_h(site_name)}" width="32" height="32">
                <h1>{_h(t("auth.device.title"))}</h1>
            </div>
            {body_inner}
        </div>
    </main>
</body>
</html>
"""


async def _maybe_notify_write_grant(request: Request, conn: Any, account_id: int, client_name: str) -> None:
    """Notify the account after approving a write OAuth grant."""
    try:
        settings = getattr(request.app.state, "settings", None) or get_settings()
        from ..notifications import events as notification_events

        notification_events.agent_write_grant(settings.db_file, account_id=account_id, client=client_name)
        config = getattr(request.app.state, "runtime_config", None)
        account = accounts_store.AccountStore(conn).get(account_id)
        deliveries: list[tuple[str, int]] = []
        seen: set[tuple[str, int]] = set()

        def _add_delivery(token_val: str, chat_id: int) -> None:
            if not token_val or chat_id <= 0:
                return
            pair = (token_val, chat_id)
            if pair not in seen:
                seen.add(pair)
                deliveries.append(pair)

        data_dir = (getattr(config, "data_dir", None) if config else None) or getattr(settings, "data_dir", None) or (Path(config.db_file).parent if (config and getattr(config, "db_file", None)) else None)
        if data_dir is not None:
            auth_file = auth_db.auth_db_path(data_dir)
            if auth_file.is_file():
                auth_conn = sqlite3.connect(auth_file.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
                try:
                    has_table = auth_conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='account_telegram_bots'").fetchone()
                    if has_table is not None:
                        has_enabled = auth_conn.execute("SELECT 1 FROM account_telegram_bots WHERE account_id=? AND enabled=1", (account_id,)).fetchone()
                        if has_enabled is not None:
                            profiles, _errors = telegram_bots.load_enabled_bots(
                                auth_conn,
                                account_ids=[account_id],
                                secret_service=get_secret_service(Path(data_dir) / "auth" / "master.key"),
                            )
                            for profile in profiles:
                                for uid in profile.allowed_user_ids:
                                    _add_delivery(profile.token, int(uid))
                finally:
                    auth_conn.close()

        bot_token = getattr(settings, "telegram_bot_token", "") or ""
        if account.role == "admin" and bot_token:
            owner_chat_id = getattr(settings, "telegram_owner_chat_id", 0)
            if owner_chat_id:
                _add_delivery(bot_token, int(owner_chat_id))
            for uid in (getattr(settings, "allowed_user_ids", None) or ()):
                _add_delivery(bot_token, int(uid))

        if not deliveries:
            return
        target_locale = push_locale(account.locale, settings)
        msg_text = t("notify.oauth.write_grant", locale=target_locale, client=_html.escape(str(client_name), quote=False))
        async with httpx.AsyncClient(timeout=3.0) as client_http:
            for token_val, chat_id in deliveries:
                try:
                    await client_http.post(
                        f"https://api.telegram.org/bot{token_val}/sendMessage",
                        json={
                            "chat_id": chat_id,
                            "text": msg_text,
                            "parse_mode": "HTML",
                            "disable_web_page_preview": True,
                        },
                    )
                except Exception:
                    log.debug("Optional Telegram write-grant notice target failed", exc_info=True)
    except Exception:
        log.debug("Optional Telegram write-grant notice skipped", exc_info=True)


async def handle_protected_resource_metadata(request: Request) -> Response:
    """GET / HEAD /.well-known/oauth-protected-resource (RFC 9728)."""
    config: WebRuntimeConfig = request.app.state.runtime_config
    origin = config.public_origin.rstrip("/")
    payload = {
        "resource": canonical_mcp_resource(origin),
        "resource_name": mcp_display_name(config.site_name),
        "authorization_servers": [origin],
        "scopes_supported": ["readonly", "write"],
        "bearer_methods_supported": ["header"],
    }
    return JSONResponse(payload, headers={"Cache-Control": "public, max-age=3600"})


async def handle_authorization_server_metadata(request: Request) -> Response:
    """GET / HEAD /.well-known/oauth-authorization-server (RFC 8414)."""
    config: WebRuntimeConfig = request.app.state.runtime_config
    origin = config.public_origin.rstrip("/")
    payload = {
        "issuer": origin,
        "authorization_endpoint": f"{origin}/oauth/authorize",
        "token_endpoint": f"{origin}/oauth/token",
        "registration_endpoint": f"{origin}/oauth/register",
        "revocation_endpoint": f"{origin}/oauth/revoke",
        "device_authorization_endpoint": f"{origin}/oauth/device_authorization",
        "scopes_supported": ["readonly", "write"],
        "response_types_supported": ["code"],
        "grant_types_supported": [
            "authorization_code",
            "refresh_token",
            "urn:ietf:params:oauth:grant-type:device_code",
        ],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": [
            "none",
            "client_secret_basic",
            "client_secret_post",
        ],
        "client_id_metadata_document_supported": True,
        "authorization_response_iss_parameter_supported": True,
    }
    return JSONResponse(payload, headers={"Cache-Control": "public, max-age=3600"})


def _maybe_prune_oauth_transient(conn: sqlite3.Connection, *, force: bool = False) -> None:
    """Prune expired OAuth pending requests, device codes, and codes at most once per interval unless forced."""
    global _last_transient_prune_at
    now_mono = time.monotonic()
    with _RATE_LOCK:
        if not force and _last_transient_prune_at > 0.0 and (now_mono - _last_transient_prune_at) < _TRANSIENT_PRUNE_INTERVAL_SECONDS:
            return
        _last_transient_prune_at = now_mono
    dbm.prune_expired_oauth_transient_rows(conn)


def _is_valid_pkce_challenge(value: str) -> bool:
    """Accept printable ASCII PKCE challenges without whitespace up to 128 characters."""
    return bool(value) and len(value) <= _OAUTH_MAX_PKCE_CHALLENGE_LENGTH and all(0x21 <= ord(ch) <= 0x7E for ch in value)


async def handle_register(request: Request) -> Response:
    """POST /oauth/register (RFC 7591 Dynamic Client Registration)."""
    config: WebRuntimeConfig = request.app.state.runtime_config
    req_ip = client_ip(request.scope, config.trusted_proxies)
    if not _check_public_rate_limit("dcr", req_ip, _DCR_RATE_LIMIT_MAX_REQUESTS):
        return JSONResponse({"error": "invalid_client_metadata", "error_description": "Too many client registration requests"}, status_code=429, headers={"Cache-Control": "no-store"})

    raw_body = bytearray()
    async for chunk in request.stream():
        raw_body.extend(chunk)
        if len(raw_body) > DCR_MAX_BODY_BYTES:
            return JSONResponse({"error": "invalid_client_metadata", "error_description": f"Registration request body is larger than {DCR_MAX_BODY_BYTES} bytes"}, status_code=413, headers={"Cache-Control": "no-store"})
    try:
        data = json.loads(bytes(raw_body).decode("utf-8"))
    except Exception:
        return JSONResponse({"error": "invalid_client_metadata", "error_description": "JSON object body is required"}, status_code=400, headers={"Cache-Control": "no-store"})
    if not isinstance(data, dict):
        return JSONResponse({"error": "invalid_client_metadata", "error_description": "JSON object body is required"}, status_code=400, headers={"Cache-Control": "no-store"})

    raw_redirects = data.get("redirect_uris")
    if isinstance(raw_redirects, str):
        raw_redirects = [raw_redirects]
    if not isinstance(raw_redirects, list) or not raw_redirects or len(raw_redirects) > _DCR_MAX_REDIRECT_URIS:
        return JSONResponse({"error": "invalid_redirect_uri", "error_description": "redirect_uris must contain 1 to 16 entries"}, status_code=400, headers={"Cache-Control": "no-store"})

    redirect_uris: list[str] = []
    for uri in raw_redirects:
        if isinstance(uri, str) and len(uri) > oauth_cimd.MAX_REDIRECT_URI_LENGTH:
            return JSONResponse({"error": "invalid_redirect_uri", "error_description": f"Each redirect_uri must have at most {oauth_cimd.MAX_REDIRECT_URI_LENGTH} characters"}, status_code=400, headers={"Cache-Control": "no-store"})
        if not isinstance(uri, str) or not _is_safe_redirect_uri(uri):
            return JSONResponse({"error": "invalid_redirect_uri", "error_description": "redirect_uris must use https or loopback http without fragments"}, status_code=400, headers={"Cache-Control": "no-store"})
        redirect_uris.append(uri)

    raw_auth_method = data.get("token_endpoint_auth_method")
    auth_method = "none" if raw_auth_method is None else raw_auth_method
    if not isinstance(auth_method, str) or auth_method not in ("none", "client_secret_basic", "client_secret_post"):
        return JSONResponse({"error": "invalid_client_metadata", "error_description": "Unsupported token_endpoint_auth_method"}, status_code=400, headers={"Cache-Control": "no-store"})

    confidential = auth_method in ("client_secret_basic", "client_secret_post")
    raw_name = data.get("client_name")
    client_name = _sanitize_client_name(raw_name, "https://external.mcp.client/") if isinstance(raw_name, str) and raw_name.strip() else "External MCP Client"

    conn = dbm.connect_existing(config.db_file)
    try:
        now = time.time()
        dbm.prune_unused_oauth_clients(conn, older_than=now - dbm.OAUTH_UNUSED_CLIENT_TTL, now=now, api="mcp")
        if dbm.count_recent_oauth_client_registrations(conn, since=now - 86400.0, api="mcp") >= DCR_DAILY_REGISTRATION_CAP:
            log.warning("oauth registration refused: the server has %d MCP client registrations in the last 24 hours (DCR_DAILY_REGISTRATION_CAP)", DCR_DAILY_REGISTRATION_CAP)
            return JSONResponse({"error": "invalid_client_metadata", "error_description": "The server has too many client registrations in the last 24 hours. Try again later."}, status_code=429, headers={"Cache-Control": "no-store", "Retry-After": "3600"})
        reg = dbm.register_oauth_client(conn, client_name, redirect_uris, confidential=confidential)
    finally:
        conn.close()

    resp_payload: dict[str, Any] = {
        "client_id": reg["client_id"],
        "client_name": reg["client_name"],
        "redirect_uris": reg["redirect_uris"],
        "grant_types": ["authorization_code", "refresh_token", "urn:ietf:params:oauth:grant-type:device_code"],
        "response_types": ["code"],
        "token_endpoint_auth_method": auth_method,
    }
    if reg.get("client_secret"):
        resp_payload["client_secret"] = reg["client_secret"]

    return JSONResponse(resp_payload, status_code=201, headers={"Cache-Control": "no-store"})


async def handle_authorize(request: Request) -> Response:
    """GET / HEAD / POST /oauth/authorize (OAuth 2.1 with S256 PKCE, CIMD, RFC 8707, and RFC 9207)."""
    response = await _handle_authorize(request)
    if response.status_code >= 400:
        _log_oauth_refusal(request, response, request.query_params if request.method in ("GET", "HEAD") else await request.form())
    return response


async def _handle_authorize(request: Request) -> Response:
    config: WebRuntimeConfig = request.app.state.runtime_config
    no_store_headers = {"Referrer-Policy": "same-origin", "Cache-Control": "no-store"}
    allow_http = bool(getattr(request.app.state, "allow_http_cimd_for_tests", False))
    origin = config.public_origin.rstrip("/")

    if request.method in ("GET", "HEAD"):
        params = request.query_params
        tx_param = (params.get("tx") or params.get("oauth_tx") or "").strip()
        _cookie_present, cookie_token = read_session_cookie(request.scope, secure_cookie=config.secure_cookie)

        conn = dbm.connect_existing(config.db_file)
        try:
            authed_acc, get_binding = _resolve_session_account(conn, cookie_token)
            if tx_param:
                cookie_tx = _read_oauth_tx_cookie(request, config)
                if not cookie_tx or not hmac.compare_digest(cookie_tx, tx_param):
                    return JSONResponse({"error": "invalid_request", "error_description": "Invalid OAuth transaction cookie"}, status_code=400, headers=no_store_headers)
                pending = dbm.get_oauth_pending_request(conn, tx_param)
                if pending is None:
                    return JSONResponse({"error": "invalid_request", "error_description": "Invalid or expired OAuth transaction"}, status_code=400, headers=no_store_headers)
                if pending.get("account_id") is not None and authed_acc is not None and int(pending["account_id"]) != int(authed_acc.id):
                    return JSONResponse({"error": "access_denied", "error_description": "Transaction belongs to another account"}, status_code=403, headers=no_store_headers)
                client_id = str(pending["client_id"])
                client_name = str(pending.get("client_name") or "External MCP Client")
                redirect_uri = str(pending["redirect_uri"])
                state = str(pending.get("state") or "")
                code_challenge = str(pending["code_challenge"])
                code_challenge_method = str(pending["code_challenge_method"])
                scope = str(pending["scope"])
                resource = str(pending.get("resource") or canonical_mcp_resource(origin))
                api = _resource_api(resource, origin)
                client_badge = _client_badge_text(client_id, allow_http=allow_http)
            else:
                req_ip = client_ip(request.scope, config.trusted_proxies)
                if not _check_public_rate_limit("oauth_authorize", req_ip, _AUTHORIZE_RATE_LIMIT_MAX_REQUESTS):
                    return JSONResponse({"error": "invalid_request", "error_description": "Too many authorization requests"}, status_code=429, headers={**no_store_headers, "Retry-After": "60"})
                client_id = params.get("client_id", "")
                redirect_uri = params.get("redirect_uri", "")
                response_type = params.get("response_type", "")
                code_challenge = params.get("code_challenge", "")
                code_challenge_method = params.get("code_challenge_method", "")
                state = params.get("state", "")
                if len(state) > _OAUTH_MAX_STATE_LENGTH:
                    return JSONResponse({"error": "invalid_request", "error_description": "state parameter is too long"}, status_code=400, headers=no_store_headers)
                if response_type != "code":
                    return JSONResponse({"error": "unsupported_response_type"}, status_code=400, headers=no_store_headers)
                if not client_id or not redirect_uri:
                    return JSONResponse({"error": "invalid_request", "error_description": "Missing client_id or redirect_uri"}, status_code=400, headers=no_store_headers)
                api = _registered_api(conn, client_id)
                if not _redirect_uri_allowed(api, redirect_uri):
                    return JSONResponse({"error": "invalid_request", "error_description": "Invalid redirect_uri scheme or origin"}, status_code=400, headers=no_store_headers)
                resolved_client, err = await _resolve_oauth_client(request, conn, client_id, redirect_uri=redirect_uri, unknown_status=400)
                if err is not None:
                    return JSONResponse({"error": err[0], "error_description": err[1]}, status_code=err[2], headers=no_store_headers)
                assert resolved_client is not None
                client_name = resolved_client.client_name
                client_badge = _client_badge_text(client_id, allow_http=allow_http, origin=resolved_client.origin)
                if api == "mastodon":
                    checked = _application_request(params, resolved_client, origin)
                    if checked[0] is None:
                        return JSONResponse({"error": checked[1][0], "error_description": checked[1][1]}, status_code=400, headers=no_store_headers)
                    scope, resource = checked
                else:
                    if code_challenge_method != "S256" or not _is_valid_pkce_challenge(code_challenge):
                        return JSONResponse({"error": "invalid_request", "error_description": "PKCE S256 code_challenge is required"}, status_code=400, headers=no_store_headers)
                    try:
                        scope = dbm.parse_oauth_scope(params.get("scope"))
                    except ValueError as exc:
                        return JSONResponse({"error": "invalid_scope", "error_description": str(exc)}, status_code=400, headers=no_store_headers)
                    try:
                        raw_resources = params.getlist("resource") if "resource" in params else None
                        resource = normalize_and_validate_resource(raw_resources, origin)
                    except OAuthTargetError as exc:
                        return JSONResponse({"error": exc.error, "error_description": exc.description}, status_code=400, headers=no_store_headers)

            if authed_acc is None:
                if not tx_param:
                    _maybe_prune_oauth_transient(conn)
                    if dbm.count_active_oauth_pending_requests(conn) >= dbm.OAUTH_MAX_ACTIVE_PENDING_REQUESTS:
                        _maybe_prune_oauth_transient(conn, force=True)
                        if dbm.count_active_oauth_pending_requests(conn) >= dbm.OAUTH_MAX_ACTIVE_PENDING_REQUESTS:
                            return JSONResponse({"error": "invalid_request", "error_description": "Too many pending authorization requests"}, status_code=429, headers={**no_store_headers, "Retry-After": "60"})
                tx_id = tx_param or dbm.create_oauth_pending_request(
                    conn,
                    client_id=client_id,
                    redirect_uri=redirect_uri,
                    code_challenge=code_challenge,
                    code_challenge_method="S256",
                    scope=scope,
                    state=state or None,
                    client_name=client_name,
                    resource=resource,
                    scope_parser=_scope_parser(api),
                )
                resp = Response(status_code=303, headers={"Location": f"/login?tx={quote(tx_id, safe='')}", **no_store_headers})
                _set_oauth_tx_cookie(resp, config, tx_id)
                return resp

            if api == "mastodon" and not authed_acc.username:
                return JSONResponse({"error": "access_denied", "error_description": _NOT_AN_ACTOR}, status_code=403, headers=no_store_headers)
            if get_binding is not None and _approval_needs_step_up(api, scope) and not _session_recently_authenticated(get_binding):
                return _authorize_step_up_response(conn, config, tx_id=tx_param, client_id=client_id, redirect_uri=redirect_uri, code_challenge=code_challenge, scope=scope, state=state, client_name=client_name, resource=resource, api=api)
            account_label = authed_acc.username or authed_acc.display_name or f"account:{authed_acc.id}"
            _permit_consent_form_redirect(request, redirect_uri)
            html = _render_authorize_page(
                client_name=client_name,
                client_id=client_id,
                client_badge=client_badge,
                redirect_uri=redirect_uri,
                resource=resource,
                state=state,
                code_challenge=code_challenge,
                code_challenge_method="S256",
                scope=scope,
                has_valid_cookie=True,
                tx_id=tx_param,
                account_name=account_label,
                api=api,
                unverified_client=not is_cimd_client_id(client_id, allow_http_for_tests=allow_http),
                site_name=config.site_name,
            )
            return HTMLResponse(html, headers=no_store_headers)
        finally:
            conn.close()

    _cookie_present, cookie_token = read_session_cookie(request.scope, secure_cookie=config.secure_cookie)
    if _cookie_present or request.headers.get("origin") or request.headers.get("sec-fetch-site"):
        if not same_origin(request):
            return JSONResponse({"error": "access_denied", "error_description": "Cross-origin request rejected"}, status_code=403, headers=no_store_headers)

    req_ip = client_ip(request.scope, config.trusted_proxies)
    if not _check_public_rate_limit("device_verify", req_ip, _DEVICE_VERIFY_RATE_LIMIT_MAX_REQUESTS):
        return JSONResponse({"error": "invalid_request", "error_description": "Too many device verification requests"}, status_code=429, headers={**no_store_headers, "Retry-After": "60"})

    form = await request.form()
    action = str(form.get("action") or "").strip().lower()
    tx_id = str(form.get("tx") or "").strip()

    conn = dbm.connect_existing(config.db_file)
    try:
        authed_acc, binding = _resolve_session_account(conn, cookie_token)
        if tx_id:
            cookie_tx = _read_oauth_tx_cookie(request, config)
            if not cookie_tx or not hmac.compare_digest(cookie_tx, tx_id):
                return JSONResponse({"error": "invalid_request", "error_description": "Invalid OAuth transaction cookie"}, status_code=400, headers=no_store_headers)
            pending = dbm.get_oauth_pending_request(conn, tx_id)
            if pending is None:
                return JSONResponse({"error": "invalid_request", "error_description": "Invalid or expired OAuth transaction"}, status_code=400, headers=no_store_headers)
            if pending.get("account_id") is not None and authed_acc is not None and int(pending["account_id"]) != int(authed_acc.id):
                return JSONResponse({"error": "access_denied", "error_description": "Transaction belongs to another account"}, status_code=403, headers=no_store_headers)
            client_id = str(pending["client_id"])
            client_name = str(pending.get("client_name") or "External MCP Client")
            redirect_uri = str(pending["redirect_uri"])
            state = str(pending.get("state") or "")
            code_challenge = str(pending["code_challenge"])
            code_challenge_method = str(pending["code_challenge_method"])
            scope = str(pending["scope"])
            resource = str(pending.get("resource") or canonical_mcp_resource(origin))
            api = _resource_api(resource, origin)
            client_badge = _client_badge_text(client_id, allow_http=allow_http)
        else:
            client_id = str(form.get("client_id") or "")
            redirect_uri = str(form.get("redirect_uri") or "")
            state = str(form.get("state") or "")
            code_challenge = str(form.get("code_challenge") or "")
            code_challenge_method = str(form.get("code_challenge_method") or "")
            api = _registered_api(conn, client_id)
            if not _redirect_uri_allowed(api, redirect_uri):
                return JSONResponse({"error": "invalid_request", "error_description": "Invalid redirect_uri scheme or origin"}, status_code=400, headers=no_store_headers)
            resolved_client, err = await _resolve_oauth_client(request, conn, client_id, redirect_uri=redirect_uri, unknown_status=400)
            if err is not None:
                return JSONResponse({"error": err[0], "error_description": err[1]}, status_code=err[2], headers=no_store_headers)
            assert resolved_client is not None
            client_name = resolved_client.client_name
            client_badge = _client_badge_text(client_id, allow_http=allow_http, origin=resolved_client.origin)
            if api == "mastodon" and action == "deny":
                # A denial needs the client and its redirect address only: the deny form of the consent page has no scope field.
                scope, resource = mastodon_scopes.DEFAULT_SCOPE, mastodon_scopes.api_resource(origin)
            elif api == "mastodon":
                checked = _application_request(form, resolved_client, origin)
                if checked[0] is None:
                    return JSONResponse({"error": checked[1][0], "error_description": checked[1][1]}, status_code=400, headers=no_store_headers)
                scope, resource = checked
            else:
                try:
                    scope = dbm.parse_oauth_scope(str(form.get("scope") or "readonly"))
                except ValueError as exc:
                    return JSONResponse({"error": "invalid_scope", "error_description": str(exc)}, status_code=400, headers=no_store_headers)
                try:
                    raw_resources = [str(v) for v in form.getlist("resource")] if "resource" in form else None
                    resource = normalize_and_validate_resource(raw_resources, origin)
                except OAuthTargetError as exc:
                    return JSONResponse({"error": exc.error, "error_description": exc.description}, status_code=400, headers=no_store_headers)

        if not _redirect_uri_allowed(api, redirect_uri):
            return JSONResponse({"error": "invalid_request", "error_description": "Invalid redirect_uri scheme or origin"}, status_code=400, headers=no_store_headers)

        if action not in ("approve", "deny"):
            return JSONResponse({"error": "invalid_request", "error_description": "Unsupported authorize action"}, status_code=400, headers=no_store_headers)

        if authed_acc is None or binding is None or cookie_token is None:
            html = _render_authorize_page(
                client_name=client_name,
                client_id=client_id,
                client_badge=client_badge,
                redirect_uri=redirect_uri,
                resource=resource,
                state=state,
                code_challenge=code_challenge,
                code_challenge_method="S256",
                scope=scope,
                has_valid_cookie=False,
                tx_id=tx_id,
                error_msg=t("auth.oauth.session_required"),
                api=api,
                unverified_client=not is_cimd_client_id(client_id, allow_http_for_tests=allow_http),
                site_name=config.site_name,
            )
            return HTMLResponse(html, status_code=401, headers=no_store_headers)

        if api == "mastodon" and action == "approve" and not authed_acc.username:
            return JSONResponse({"error": "access_denied", "error_description": _NOT_AN_ACTOR}, status_code=403, headers=no_store_headers)

        if action == "deny":
            if tx_id:
                consumed = dbm.consume_oauth_pending_request(conn, tx_id, account_id=authed_acc.id)
                if consumed is None:
                    return JSONResponse({"error": "invalid_request", "error_description": "Transaction already consumed or expired"}, status_code=400, headers=no_store_headers)
            if redirect_uri == app_redirects.OOB_REDIRECT_URI:
                resp = HTMLResponse(_render_code_page(client_name=client_name, code=None, site_name=config.site_name), headers=no_store_headers)
                _clear_oauth_tx_cookie(resp, config)
                return resp
            delim = "&" if "?" in redirect_uri else "?"
            deny_params: dict[str, str] = {"error": "access_denied", "iss": origin}
            if state:
                deny_params["state"] = state
            resp = RedirectResponse(f"{redirect_uri}{delim}{urlencode(deny_params)}", status_code=302)
            _clear_oauth_tx_cookie(resp, config)
            return resp

        # An ``mcp`` client must use PKCE. An application of the Mastodon-compatible client API can come without it; with a challenge the method is ``S256`` (``_application_request``).
        if api == "mastodon":
            if code_challenge and code_challenge_method != "S256":
                return JSONResponse({"error": "invalid_request", "error_description": "PKCE needs code_challenge with the method S256"}, status_code=400, headers=no_store_headers)
        elif code_challenge_method != "S256" or not code_challenge:
            return JSONResponse({"error": "invalid_request", "error_description": "PKCE S256 code_challenge is required"}, status_code=400, headers=no_store_headers)

        # Scope narrowing (RFC 6749 Section 3.3): the consent form offers the write choice with the marker "write_choice".
        # A form without the marker keeps the requested scope.
        requested_scope = scope
        if api == "mcp" and "write" in scope.split() and str(form.get("write_choice") or "") == "1" and str(form.get("grant_write") or "") != "1":
            scope = "readonly"

        # The approval of write access or of an application of the Mastodon-compatible client API needs a recent sign-in. The transaction keeps the requested scope, so the consent page offers the same choice after the new sign-in.
        if _approval_needs_step_up(api, scope) and not _session_recently_authenticated(binding):
            return _authorize_step_up_response(conn, config, tx_id=tx_id, client_id=client_id, redirect_uri=redirect_uri, code_challenge=code_challenge, scope=requested_scope, state=state, client_name=client_name, resource=resource, api=api)

        if tx_id:
            consumed = dbm.consume_oauth_pending_request(conn, tx_id, account_id=authed_acc.id)
            if consumed is None:
                return JSONResponse({"error": "invalid_request", "error_description": "Transaction already consumed or expired"}, status_code=400, headers=no_store_headers)

        code = dbm.create_oauth_code(
            conn,
            client_id=client_id,
            redirect_uri=redirect_uri,
            code_challenge=code_challenge,
            code_challenge_method="S256",
            scope=scope,
            client_name=client_name,
            resource=resource,
            account_id=authed_acc.id,
            scope_parser=_scope_parser(api),
        )
        # The notice is the notice of an agent plugin with write access to the knowledge bases; an application of the Mastodon-compatible client API has no such access.
        if api == "mcp" and "write" in scope.split():
            await _maybe_notify_write_grant(request, conn, authed_acc.id, client_name)
    finally:
        conn.close()

    if redirect_uri == app_redirects.OOB_REDIRECT_URI:
        # The documented form of the Mastodon API for a client without a redirect: the page shows the code.
        resp = HTMLResponse(_render_code_page(client_name=client_name, code=code, site_name=config.site_name), headers=no_store_headers)
        _clear_oauth_tx_cookie(resp, config)
        return resp
    delim = "&" if "?" in redirect_uri else "?"
    ok_params: dict[str, str] = {"code": code, "iss": origin}
    if state:
        ok_params["state"] = state
    resp = RedirectResponse(f"{redirect_uri}{delim}{urlencode(ok_params)}", status_code=302)
    _clear_oauth_tx_cookie(resp, config)
    return resp


async def handle_token(request: Request) -> Response:
    """POST /oauth/token (OAuth 2.1 authorization_code, refresh_token, and RFC 8628 device_code)."""
    response = await _handle_token(request)
    if response.status_code >= 400:
        params, _resources = await _parse_request_params(request)
        _log_oauth_refusal(request, response, params)
    return response


async def _handle_token(request: Request) -> Response:
    config: WebRuntimeConfig = request.app.state.runtime_config
    origin = config.public_origin.rstrip("/")
    no_store = {"Cache-Control": "no-store", "Pragma": "no-cache"}
    req_ip = client_ip(request.scope, config.trusted_proxies)
    if not _check_public_rate_limit("oauth_token", req_ip, _TOKEN_RATE_LIMIT_MAX_REQUESTS):
        return JSONResponse({"error": "invalid_request", "error_description": "Too many token requests"}, status_code=429, headers={**no_store, "Retry-After": "60"})
    params, raw_resources = await _parse_request_params(request)
    grant_type = str(params.get("grant_type") or "")

    # 1. Authorization Code Grant
    if grant_type == "authorization_code":
        code = str(params.get("code") or "")
        req_cid, req_secret, cred_err = _resolve_client_credentials(request, params)
        if cred_err is not None:
            return cred_err
        client_id = str(req_cid or "")
        redirect_uri = str(params.get("redirect_uri") or "")
        code_verifier = str(params.get("code_verifier") or "")

        if not code or not client_id or not redirect_uri:
            return JSONResponse({"error": "invalid_request", "error_description": "Missing required parameters"}, status_code=400, headers=no_store)

        conn = dbm.connect_existing(config.db_file)
        try:
            # The ``resource`` of a token request must be the audience of the API family of the client: the MCP resource, or the resource of the Mastodon-compatible client API for an application.
            if _registered_api(conn, client_id) == "mastodon":
                given = [raw_resources] if isinstance(raw_resources, str) else list(raw_resources or [])
                if any(str(value) != mastodon_scopes.api_resource(origin) for value in given):
                    return JSONResponse({"error": "invalid_target", "error_description": "Resource does not match the API of the application"}, status_code=400, headers=no_store)
                submitted_resource = mastodon_scopes.api_resource(origin) if given else None
            else:
                try:
                    submitted_resource = normalize_and_validate_resource(raw_resources, origin) if raw_resources is not None else None
                except OAuthTargetError as exc:
                    return JSONResponse({"error": exc.error, "error_description": exc.description}, status_code=400, headers=no_store)
            resolved_client, err = await _resolve_oauth_client(request, conn, client_id, redirect_uri=redirect_uri, unknown_status=401)
            if err is not None:
                err_code, err_desc, err_status = err
                if err_code == "invalid_request":
                    return JSONResponse({"error": "invalid_grant", "error_description": err_desc}, status_code=400, headers=no_store)
                return JSONResponse({"error": err_code, "error_description": err_desc}, status_code=err_status, headers=no_store)
            assert resolved_client is not None
            if not _verify_client_secret(resolved_client, req_secret):
                return JSONResponse({"error": "invalid_client", "error_description": "Client authentication failed"}, status_code=401, headers=no_store)

            in_tx = conn.in_transaction
            if not in_tx:
                conn.execute("BEGIN IMMEDIATE")
            try:
                code_data = dbm.consume_oauth_code(conn, code, client_id, redirect_uri)
                if not code_data:
                    if not in_tx and conn.in_transaction:
                        conn.commit()
                    return JSONResponse({"error": "invalid_grant", "error_description": "Invalid, expired, or consumed code"}, status_code=400, headers=no_store)

                stored_resource = code_data.get("resource")
                # The audience of the code and the API family of the client must agree: a code never gives a token of the other family.
                if _resource_api(str(stored_resource or canonical_mcp_resource(origin)), origin) != resolved_client.api:
                    if not in_tx and conn.in_transaction:
                        conn.commit()
                    return JSONResponse({"error": "invalid_grant", "error_description": "Code does not belong to the API of the client"}, status_code=400, headers=no_store)
                if submitted_resource is not None and stored_resource and submitted_resource != stored_resource:
                    if not in_tx and conn.in_transaction:
                        conn.commit()
                    return JSONResponse({"error": "invalid_target", "error_description": "Resource does not match authorization grant"}, status_code=400, headers=no_store)

                challenge = str(code_data["code_challenge"])
                method = str(code_data.get("code_challenge_method") or "")
                # A code without a challenge exists only for an application of the Mastodon-compatible client API (``_application_request``); its token request must then have no verifier.
                if resolved_client.api == "mastodon" and not challenge:
                    if code_verifier:
                        if not in_tx and conn.in_transaction:
                            conn.commit()
                        return JSONResponse({"error": "invalid_grant", "error_description": "PKCE verification failed"}, status_code=400, headers=no_store)
                elif not _verify_pkce(code_verifier, challenge, method):
                    if not in_tx and conn.in_transaction:
                        conn.commit()
                    return JSONResponse({"error": "invalid_grant", "error_description": "PKCE verification failed"}, status_code=400, headers=no_store)

                code_account_id = code_data.get("account_id")
                if code_account_id is not None:
                    try:
                        acc = accounts_store.AccountStore(conn).get(int(code_account_id))
                        if acc.status not in accounts_store.CREDENTIAL_ACCEPTING_STATUSES:
                            if not in_tx and conn.in_transaction:
                                conn.commit()
                            return JSONResponse({"error": "invalid_grant", "error_description": f"Account is {acc.status}"}, status_code=400, headers=no_store)
                    except accounts_store.AccountNotFound:
                        if not in_tx and conn.in_transaction:
                            conn.commit()
                        return JSONResponse({"error": "invalid_grant", "error_description": "Account not found"}, status_code=400, headers=no_store)

                if resolved_client.api == "mastodon":
                    if code_account_id is None:
                        if not in_tx and conn.in_transaction:
                            conn.commit()
                        return JSONResponse({"error": "invalid_grant", "error_description": "Code has no account"}, status_code=400, headers=no_store)
                    app_scope = mastodon_scopes.parse_scope(code_data.get("granted_scope") or code_data.get("scope"))
                    app_token = dbm.create_oauth_application_token(
                        conn,
                        client_id=client_id,
                        scope=app_scope,
                        client_name=str(code_data.get("client_name") or resolved_client.client_name),
                        resource=mastodon_scopes.api_resource(origin),
                        account_id=int(code_account_id),
                        token_family_id=str(code_data["token_family_id"]),
                    )
                    if not in_tx and conn.in_transaction:
                        conn.commit()
                    # The token answer of the documentation of the Mastodon API: no refresh token. The token ends after ``dbm.OAUTH_APPLICATION_TOKEN_TTL``; the answer does not name the end, as the documented answer has no ``expires_in``.
                    return JSONResponse({"access_token": app_token, "token_type": "Bearer", "scope": app_scope, "created_at": int(time.time())}, headers=no_store)

                granted_scope = dbm.parse_oauth_scope(code_data.get("granted_scope") or code_data.get("scope") or "readonly")
                effective_name = str(code_data.get("client_name") or resolved_client.client_name)
                effective_resource = str(stored_resource or canonical_mcp_resource(origin))
                access_token, refresh_token = dbm.create_oauth_token(
                    conn,
                    client_id=client_id,
                    scope=granted_scope,
                    client_name=effective_name,
                    resource=effective_resource,
                    account_id=int(code_account_id) if code_account_id is not None else dbm.ADMIN_ACCOUNT_ID,
                    token_family_id=str(code_data["token_family_id"]),
                )
                if not in_tx and conn.in_transaction:
                    conn.commit()
            except BaseException:
                if not in_tx and conn.in_transaction:
                    conn.rollback()
                raise
        finally:
            conn.close()

        return JSONResponse(
            {
                "access_token": access_token,
                "token_type": "Bearer",
                "expires_in": int(dbm.OAUTH_ACCESS_TOKEN_TTL),
                "refresh_token": refresh_token,
                "scope": granted_scope,
            },
            headers=no_store,
        )

    # 2. Refresh Token Grant
    if grant_type == "refresh_token":
        refresh_token = str(params.get("refresh_token") or "")
        req_cid, req_secret, cred_err = _resolve_client_credentials(request, params)
        if cred_err is not None:
            return cred_err
        client_id = str(req_cid or "")
        raw_req_scope = params.get("scope")

        if not refresh_token:
            return JSONResponse({"error": "invalid_request", "error_description": "Missing refresh_token"}, status_code=400, headers=no_store)

        try:
            expected_resource = normalize_and_validate_resource(raw_resources, origin) if raw_resources is not None else None
        except OAuthTargetError as exc:
            return JSONResponse({"error": exc.error, "error_description": exc.description}, status_code=400, headers=no_store)

        refresh_digest = dbm.hash_oauth_secret(refresh_token)
        conn = dbm.connect_existing(config.db_file)
        try:
            row = conn.execute(
                "SELECT token, refresh_token, client_id, scope, granted_scope, token_family_id, expires_at, account_id, resource FROM oauth_tokens WHERE refresh_token=?",
                (refresh_digest,),
            ).fetchone()
            if row is None:
                return JSONResponse({"error": "invalid_grant", "error_description": "Invalid or expired refresh_token"}, status_code=400, headers=no_store)
            row_client_id = str(row["client_id"])
            if client_id and row_client_id != client_id:
                return JSONResponse({"error": "invalid_grant", "error_description": "Client ID mismatch"}, status_code=400, headers=no_store)

            dcr_client = dbm.get_oauth_client(conn, row_client_id)
            if dcr_client is not None:
                secret_hash = dcr_client.get("client_secret")
                if secret_hash is not None:
                    if not req_secret or not dbm.verify_oauth_secret(req_secret, str(secret_hash)):
                        return JSONResponse({"error": "invalid_client", "error_description": "Client authentication failed"}, status_code=401, headers=no_store)
                elif req_secret is not None:
                    return JSONResponse({"error": "invalid_client", "error_description": "Client authentication failed"}, status_code=401, headers=no_store)
            elif req_secret is not None:
                return JSONResponse({"error": "invalid_client", "error_description": "Client authentication failed"}, status_code=401, headers=no_store)

            token_account_id = row["account_id"]
            if token_account_id is not None:
                try:
                    acc = accounts_store.AccountStore(conn).get(int(token_account_id))
                    if acc.status not in accounts_store.CREDENTIAL_ACCEPTING_STATUSES:
                        return JSONResponse({"error": "invalid_grant", "error_description": f"Account is {acc.status}"}, status_code=400, headers=no_store)
                except accounts_store.AccountNotFound:
                    return JSONResponse({"error": "invalid_grant", "error_description": "Account not found"}, status_code=400, headers=no_store)

            try:
                res = dbm.refresh_oauth_token(
                    conn,
                    refresh_token,
                    client_id if client_id else None,
                    requested_scope=str(raw_req_scope) if raw_req_scope is not None else None,
                    expected_resource=expected_resource,
                )
            except ValueError as exc:
                err_name = "invalid_target" if "invalid_target" in str(exc) else "invalid_scope"
                return JSONResponse({"error": err_name, "error_description": str(exc)}, status_code=400, headers=no_store)
            if not res:
                return JSONResponse({"error": "invalid_grant", "error_description": "Invalid, expired, revoked, or reused refresh_token"}, status_code=400, headers=no_store)
            new_access, new_refresh, scope = res
        finally:
            conn.close()

        return JSONResponse(
            {
                "access_token": new_access,
                "token_type": "Bearer",
                "expires_in": int(dbm.OAUTH_ACCESS_TOKEN_TTL),
                "refresh_token": new_refresh,
                "scope": scope,
            },
            headers=no_store,
        )

    # 3. RFC 8628 Device Code Grant
    if grant_type == "urn:ietf:params:oauth:grant-type:device_code":
        device_code = str(params.get("device_code") or "")
        req_cid, req_secret, cred_err = _resolve_client_credentials(request, params)
        if cred_err is not None:
            return cred_err
        client_id = str(req_cid or "")
        if not device_code or not client_id:
            return JSONResponse({"error": "invalid_request", "error_description": "Missing device_code or client_id"}, status_code=400, headers=no_store)

        try:
            submitted_resource = normalize_and_validate_resource(raw_resources, origin) if raw_resources is not None else None
        except OAuthTargetError as exc:
            return JSONResponse({"error": exc.error, "error_description": exc.description}, status_code=400, headers=no_store)

        conn = dbm.connect_existing(config.db_file)
        try:
            resolved_client, err = await _resolve_oauth_client(request, conn, client_id, unknown_status=401)
            if err is not None:
                return JSONResponse({"error": err[0], "error_description": err[1]}, status_code=err[2], headers=no_store)
            assert resolved_client is not None
            if not _verify_client_secret(resolved_client, req_secret):
                return JSONResponse({"error": "invalid_client", "error_description": "Client authentication failed"}, status_code=401, headers=no_store)

            record = dbm.get_oauth_device_code(conn, device_code)
            if record is None or str(record["client_id"]) != client_id:
                return JSONResponse({"error": "invalid_grant", "error_description": "Unknown device_code"}, status_code=400, headers=no_store)
            stored_resource = record.get("resource")
            if submitted_resource is not None and stored_resource and submitted_resource != stored_resource:
                return JSONResponse({"error": "invalid_target", "error_description": "Resource does not match device authorization"}, status_code=400, headers=no_store)

            now = time.time()
            if float(record["expires_at"]) < now:
                return JSONResponse({"error": "expired_token", "error_description": "Device code expired"}, status_code=400, headers=no_store)
            status = str(record["status"])
            if status == "denied":
                return JSONResponse({"error": "access_denied", "error_description": "User denied device authorization"}, status_code=400, headers=no_store)
            if status == "consumed":
                return JSONResponse({"error": "invalid_grant", "error_description": "Device code already consumed"}, status_code=400, headers=no_store)
            if status == "pending":
                last_poll = record.get("last_poll_at")
                interval = int(record.get("interval") or 5)
                if last_poll is not None and (now - float(last_poll)) < float(interval):
                    new_interval = interval + 5
                    dbm.touch_oauth_device_code_poll(conn, device_code, now=now, bump_interval=new_interval)
                    return JSONResponse({"error": "slow_down", "interval": new_interval}, status_code=400, headers=no_store)
                dbm.touch_oauth_device_code_poll(conn, device_code, now=now)
                return JSONResponse({"error": "authorization_pending"}, status_code=400, headers=no_store)

            consumed = dbm.consume_oauth_device_code(conn, device_code)
            if consumed is None:
                return JSONResponse({"error": "invalid_grant", "error_description": "Device code already consumed or expired"}, status_code=400, headers=no_store)
            acct_id = consumed.get("account_id")
            if acct_id is not None:
                try:
                    acc = accounts_store.AccountStore(conn).get(int(acct_id))
                    if acc.status not in accounts_store.CREDENTIAL_ACCEPTING_STATUSES:
                        return JSONResponse({"error": "invalid_grant", "error_description": f"Account is {acc.status}"}, status_code=400, headers=no_store)
                except accounts_store.AccountNotFound:
                    return JSONResponse({"error": "invalid_grant", "error_description": "Account not found"}, status_code=400, headers=no_store)
            granted_scope = dbm.parse_oauth_scope(consumed.get("scope") or "readonly")
            effective_name = str(consumed.get("client_name") or resolved_client.client_name)
            effective_resource = str(consumed.get("resource") or canonical_mcp_resource(origin))
            access_token, refresh_token = dbm.create_oauth_token(
                conn,
                client_id=client_id,
                scope=granted_scope,
                client_name=effective_name,
                resource=effective_resource,
                account_id=int(acct_id) if acct_id is not None else dbm.ADMIN_ACCOUNT_ID,
            )
        finally:
            conn.close()

        return JSONResponse(
            {
                "access_token": access_token,
                "token_type": "Bearer",
                "expires_in": int(dbm.OAUTH_ACCESS_TOKEN_TTL),
                "refresh_token": refresh_token,
                "scope": granted_scope,
            },
            headers=no_store,
        )

    return JSONResponse({"error": "unsupported_grant_type", "error_description": f"Unsupported grant_type: {grant_type}"}, status_code=400, headers=no_store)


async def handle_revoke(request: Request) -> Response:
    """POST /oauth/revoke (RFC 7009 token revocation)."""
    config: WebRuntimeConfig = request.app.state.runtime_config
    no_store = {"Cache-Control": "no-store"}
    params, _raw_resources = await _parse_request_params(request)
    token_value = str(params.get("token") or "").strip()
    if not token_value:
        return JSONResponse({"error": "invalid_request", "error_description": "Missing token"}, status_code=400, headers=no_store)
    req_cid, req_secret, cred_err = _resolve_client_credentials(request, params)
    if cred_err is not None:
        return cred_err
    if req_secret and not req_cid:
        return JSONResponse({"error": "invalid_client", "error_description": "client_id is required with client_secret"}, status_code=401, headers=no_store)

    conn = dbm.connect_existing(config.db_file)
    try:
        if req_cid:
            client = dbm.get_oauth_client(conn, req_cid)
            if client is not None and client.get("client_secret") is not None:
                if not req_secret or not dbm.verify_oauth_secret(req_secret, str(client["client_secret"])):
                    return JSONResponse({"error": "invalid_client", "error_description": "Client authentication failed"}, status_code=401, headers=no_store)
            elif req_secret is not None:
                return JSONResponse({"error": "invalid_client", "error_description": "Client authentication failed"}, status_code=401, headers=no_store)
        dbm.revoke_oauth_token(conn, token_value, client_id=req_cid)
    finally:
        conn.close()
    return JSONResponse({}, status_code=200, headers=no_store)


async def handle_device_authorization(request: Request) -> Response:
    """POST /oauth/device_authorization (RFC 8628 Device Authorization Grant)."""
    config: WebRuntimeConfig = request.app.state.runtime_config
    origin = config.public_origin.rstrip("/")
    no_store = {"Cache-Control": "no-store", "Pragma": "no-cache"}
    req_ip = client_ip(request.scope, config.trusted_proxies)
    if not _check_public_rate_limit("device_auth", req_ip, _DEVICE_RATE_LIMIT_MAX_REQUESTS):
        return JSONResponse({"error": "invalid_request", "error_description": "Too many device authorization requests"}, status_code=429, headers=no_store)

    params, raw_resources = await _parse_request_params(request)
    req_cid, req_secret, cred_err = _resolve_client_credentials(request, params)
    if cred_err is not None:
        return cred_err
    client_id = str(req_cid or "")
    if not client_id:
        return JSONResponse({"error": "invalid_request", "error_description": "Missing client_id"}, status_code=400, headers=no_store)

    try:
        scope = dbm.parse_oauth_scope(str(params.get("scope") or "readonly"))
    except ValueError as exc:
        return JSONResponse({"error": "invalid_scope", "error_description": str(exc)}, status_code=400, headers=no_store)

    try:
        resource = normalize_and_validate_resource(raw_resources, origin)
    except OAuthTargetError as exc:
        return JSONResponse({"error": exc.error, "error_description": exc.description}, status_code=400, headers=no_store)

    conn = dbm.connect_existing(config.db_file)
    try:
        resolved_client, err = await _resolve_oauth_client(request, conn, client_id, unknown_status=401)
        if err is not None:
            return JSONResponse({"error": err[0], "error_description": err[1]}, status_code=err[2], headers=no_store)
        assert resolved_client is not None
        if not _verify_client_secret(resolved_client, req_secret):
            return JSONResponse({"error": "invalid_client", "error_description": "Client authentication failed"}, status_code=401, headers=no_store)
        # The device flow gives a token of the MCP resource. An application of the Mastodon-compatible client API cannot get one.
        if resolved_client.api != "mcp":
            return JSONResponse({"error": "unauthorized_client", "error_description": "The client cannot use the device flow"}, status_code=400, headers=no_store)

        _maybe_prune_oauth_transient(conn)
        if dbm.count_active_oauth_device_codes(conn) >= dbm.OAUTH_MAX_ACTIVE_DEVICE_CODES:
            _maybe_prune_oauth_transient(conn, force=True)
            if dbm.count_active_oauth_device_codes(conn) >= dbm.OAUTH_MAX_ACTIVE_DEVICE_CODES:
                return JSONResponse({"error": "invalid_request", "error_description": "Too many active device authorization requests"}, status_code=429, headers={**no_store, "Retry-After": "60"})

        dc = dbm.create_oauth_device_code(
            conn,
            client_id=client_id,
            scope=scope,
            client_name=resolved_client.client_name,
            resource=resource,
            interval=5,
            ttl=600.0,
        )
    finally:
        conn.close()

    verification_uri = f"{origin}/device"
    user_code = str(dc["user_code"])
    return JSONResponse(
        {
            "device_code": dc["device_code"],
            "user_code": user_code,
            "verification_uri": verification_uri,
            "verification_uri_complete": f"{verification_uri}?user_code={quote(user_code, safe='')}",
            "expires_in": int(dc["expires_in"]),
            "interval": int(dc["interval"]),
        },
        status_code=200,
        headers=no_store,
    )


async def handle_device_verification(request: Request) -> Response:
    """GET / HEAD / POST /device (RFC 8628 browser verification UI)."""
    config: WebRuntimeConfig = request.app.state.runtime_config
    origin = config.public_origin.rstrip("/")
    allow_http = bool(getattr(request.app.state, "allow_http_cimd_for_tests", False))
    no_store_headers = {"Referrer-Policy": "same-origin", "Cache-Control": "no-store"}
    _cookie_present, cookie_token = read_session_cookie(request.scope, secure_cookie=config.secure_cookie)

    if request.method in ("GET", "HEAD"):
        raw_code = "".join(c for c in request.query_params.get("user_code", "") if c.isalnum() or c == "-")[:16]
        if raw_code:
            req_ip = client_ip(request.scope, config.trusted_proxies)
            if not _check_public_rate_limit("device_verify", req_ip, _DEVICE_VERIFY_RATE_LIMIT_MAX_REQUESTS):
                return JSONResponse({"error": "invalid_request", "error_description": "Too many device verification requests"}, status_code=429, headers={**no_store_headers, "Retry-After": "60"})
        conn = dbm.connect_existing(config.db_file)
        try:
            authed_acc, device_binding = _resolve_session_account(conn, cookie_token)
            if authed_acc is None:
                target = "/device" + (f"?user_code={quote(raw_code, safe='')}" if raw_code else "")
                return Response(status_code=303, headers={"Location": f"/login?next={quote(target, safe='')}", **no_store_headers})

            record = None
            error_msg = None
            badge = ""
            if raw_code:
                cand = dbm.get_oauth_device_code_by_user_code(conn, raw_code)
                if cand is None or float(cand["expires_at"]) < time.time() or str(cand["status"]) != "pending":
                    error_msg = t("auth.device.not_found")
                else:
                    record = cand
                    badge = _client_badge_text(str(cand["client_id"]), allow_http=allow_http)
                    if device_binding is not None and _approval_needs_step_up("mcp", str(cand.get("scope") or "readonly")) and not _session_recently_authenticated(device_binding):
                        return _device_step_up_response(str(cand["user_code"]))
            account_label = authed_acc.username or authed_acc.display_name or f"account:{authed_acc.id}"
            html = _render_device_page(
                user_code=raw_code,
                record=record,
                account_name=account_label,
                client_badge=badge,
                resource=canonical_mcp_resource(origin),
                error_msg=error_msg,
                unverified_client=record is not None and not is_cimd_client_id(str(record["client_id"]), allow_http_for_tests=allow_http),
                site_name=config.site_name,
            )
            return HTMLResponse(html, headers=no_store_headers)
        finally:
            conn.close()

    if _cookie_present or request.headers.get("origin") or request.headers.get("sec-fetch-site"):
        if not same_origin(request):
            return JSONResponse({"error": "access_denied", "error_description": "Cross-origin request rejected"}, status_code=403, headers=no_store_headers)

    req_ip = client_ip(request.scope, config.trusted_proxies)
    if not _check_public_rate_limit("device_verify", req_ip, _DEVICE_VERIFY_RATE_LIMIT_MAX_REQUESTS):
        return JSONResponse({"error": "invalid_request", "error_description": "Too many device verification requests"}, status_code=429, headers={**no_store_headers, "Retry-After": "60"})

    form = await request.form()
    user_code = str(form.get("user_code") or "").strip()
    action = str(form.get("action") or "lookup").strip().lower()

    conn = dbm.connect_existing(config.db_file)
    try:
        authed_acc, binding = _resolve_session_account(conn, cookie_token)
        if authed_acc is None or binding is None or cookie_token is None:
            return HTMLResponse(_render_device_page(user_code=user_code, error_msg=t("auth.oauth.session_required"), site_name=config.site_name), status_code=401, headers=no_store_headers)
        account_label = authed_acc.username or authed_acc.display_name or f"account:{authed_acc.id}"
        cand = dbm.get_oauth_device_code_by_user_code(conn, user_code) if user_code else None
        if cand is None or float(cand["expires_at"]) < time.time() or str(cand["status"]) != "pending":
            return HTMLResponse(_render_device_page(user_code=user_code, error_msg=t("auth.device.not_found"), site_name=config.site_name), status_code=400, headers=no_store_headers)

        scope_str = str(cand.get("scope") or "readonly")
        badge = _client_badge_text(str(cand["client_id"]), allow_http=allow_http)
        # The device flow gives a token of the MCP resource: write access needs a recent sign-in (security review AUTH-2).
        if action in ("", "lookup", "approve") and _approval_needs_step_up("mcp", scope_str) and not _session_recently_authenticated(binding):
            return _device_step_up_response(str(cand["user_code"]))
        if action in ("", "lookup"):
            return HTMLResponse(
                _render_device_page(
                    user_code=cand["user_code"],
                    record=cand,
                    account_name=account_label,
                    client_badge=badge,
                    resource=canonical_mcp_resource(origin),
                    unverified_client=not is_cimd_client_id(str(cand["client_id"]), allow_http_for_tests=allow_http),
                    site_name=config.site_name,
                ),
                headers=no_store_headers,
            )

        if action == "deny":
            dbm.deny_oauth_device_code(conn, cand["user_code"])
            return HTMLResponse(_render_device_page(status_msg=t("auth.device.denied"), site_name=config.site_name), headers=no_store_headers)

        if action == "approve":
            decided = dbm.approve_oauth_device_code(conn, cand["user_code"], authed_acc.id)
            if not decided:
                return HTMLResponse(_render_device_page(user_code=user_code, error_msg=t("auth.device.not_found"), site_name=config.site_name), status_code=400, headers=no_store_headers)
            if "write" in scope_str.split():
                await _maybe_notify_write_grant(request, conn, authed_acc.id, str(cand.get("client_name") or cand["client_id"]))
            return HTMLResponse(_render_device_page(status_msg=t("auth.device.approved"), site_name=config.site_name), headers=no_store_headers)

        return HTMLResponse(_render_device_page(user_code=user_code, error_msg=t("auth.device.not_found"), site_name=config.site_name), status_code=400, headers=no_store_headers)
    finally:
        conn.close()


async def handle_list_oauth_grants(request: Request) -> Response:
    """GET / HEAD /api/me/oauth/grants: list active OAuth grants for caller account."""
    config: WebRuntimeConfig = request.app.state.runtime_config
    principal = request_principal(request)
    if principal.account_id is None:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    conn = dbm.connect_existing(config.db_file, readonly=True)
    try:
        grants = dbm.list_account_oauth_grants(conn, principal.account_id)
    finally:
        conn.close()
    return JSONResponse({"grants": grants}, headers={"Cache-Control": "no-store", "Vary": "Authorization, Cookie"})


async def handle_revoke_oauth_grants(request: Request) -> Response:
    """POST / DELETE /api/me/oauth/grants: revoke one grant, client grants, or all grants."""
    config: WebRuntimeConfig = request.app.state.runtime_config
    principal = request_principal(request)
    if principal.account_id is None:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    if principal.channel == "cookie" and not same_origin(request):
        return JSONResponse({"error": "access_denied", "error_description": "Cross-origin request rejected"}, status_code=403)
    params, _raw_resources = await _parse_request_params(request)
    grant_id = str(params.get("grant_id") or request.query_params.get("grant_id") or "").strip() or None
    client_id = str(params.get("client_id") or request.query_params.get("client_id") or "").strip() or None
    raw_all = params.get("revoke_all")
    revoke_all = (
        (raw_all is True or (isinstance(raw_all, str) and raw_all.strip().lower() in ("1", "true", "yes")))
        or request.query_params.get("all", "").strip().lower() in ("1", "true")
    )
    if grant_id is None and client_id is None and not revoke_all:
        return JSONResponse({"error": "invalid_request", "error_description": "Specify grant_id, client_id, or revoke_all"}, status_code=400)

    conn = dbm.connect_existing(config.db_file)
    try:
        revoked = dbm.revoke_account_oauth_grants(
            conn,
            principal.account_id,
            grant_id=None if revoke_all else grant_id,
            client_id=None if revoke_all else client_id,
        )
    finally:
        conn.close()
    return JSONResponse({"ok": True, "revoked": revoked}, headers={"Cache-Control": "no-store", "Vary": "Authorization, Cookie"})


def build_oauth_routes() -> list[Route]:
    """Return Starlette routes for built-in OAuth 2.1 AS, PRM, Device Flow, and grant management."""
    return [
        Route("/.well-known/oauth-protected-resource", handle_protected_resource_metadata, methods=["GET", "HEAD"]),
        Route("/.well-known/oauth-protected-resource/mcp", handle_protected_resource_metadata, methods=["GET", "HEAD"]),
        Route("/.well-known/oauth-authorization-server", handle_authorization_server_metadata, methods=["GET", "HEAD"]),
        Route("/oauth/register", handle_register, methods=["POST"]),
        Route("/oauth/authorize", handle_authorize, methods=["GET", "HEAD", "POST"]),
        Route("/oauth/token", handle_token, methods=["POST"]),
        Route("/oauth/revoke", handle_revoke, methods=["POST"]),
        Route("/oauth/device_authorization", handle_device_authorization, methods=["POST"]),
        Route("/device", handle_device_verification, methods=["GET", "HEAD", "POST"]),
        Route("/api/v1/me/oauth/grants", handle_list_oauth_grants, methods=["GET", "HEAD"]),
        Route("/api/v1/me/oauth/grants", handle_revoke_oauth_grants, methods=["POST", "DELETE"]),
    ]
