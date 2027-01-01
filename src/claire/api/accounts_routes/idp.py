"""External Identity Provider (IdP) authentication and account routes (design §12, §13.3).

This module implements OpenID Connect (OIDC) authentication flows:
- GET /auth/oidc/{id}/start: Initiate login or invite-based signup.
- GET /auth/oidc/{id}/callback: Exchange code, verify ID token, link or login.
- POST /api/me/identities/oidc/{id}/start: Initiate account linking with step-up authentication.
- GET /api/me/identities: List linked external identities for the current account.
- DELETE /api/me/identities/oidc/{id}: Unlink an external identity.
- GET /auth/oidc/signup: Render the form that completes an IdP signup (USERNAME and display name). The signup token is in an HttpOnly cookie.
- POST /auth/oidc/signup: Atomically redeem the invitation, create the account, and link the identity.
- GET /admin/idp & GET/PUT /api/admin/idp: Administrator IdP configuration management.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import math
import re
import secrets
import sqlite3
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit, urlunsplit

import httpx
from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from ...accounts.invites import (
    InviteInactiveError,
    InviteNotFoundError,
    normalize_invite_code,
    validate_invite_code_syntax,
)
from ...accounts.username_policy import UsernameRejected, validate_username
from ...api.principal import Principal, has_recent_auth, request_principal
from ..mastodon_api import scopes as mastodon_scopes
from ...api.security import DEFAULT_SITE_NAME, read_json_body, read_oauth_tx_cookie
from ...store import accounts as accounts_store
from ...store import auth_db
from ...store import db as dbm
from ...store.secrets import get_secret_service
from ..namespace import account_home_path
from ..oidc import (
    LOGOUT_TOKEN_IAT_WINDOW,
    LOGOUT_TOKEN_LEEWAY,
    ExternalIdentity,
    IdpProviderMeta,
    OidcClient,
    OidcDiscoveryError,
    OidcError,
    OidcUnsupportedAlgorithmError,
    OidcVerificationError,
    generate_pkce_pair,
    oidc_ssl_context,
)
from ...i18n import t
from .common import (
    AccountsContext,
    client_ip,
    cookie_session_token,
    error_list,
    escape,
    forbidden,
    json_error,
    not_found,
    open_auth_db,
    open_db,
    render_template,
    require_recent_auth,
    retry_after_seconds,
    same_origin,
    set_session_cookie,
    t_code,
    validate_display_name,
)
from . import idp_status
from .console_ui import console_card, console_host
from .console import ADMIN_SPEC_BY_SLUG, _render_console_section
from .login import safe_device_next
from .me import email_reason_text

log = logging.getLogger("claire.api.idp")

OIDC_COOKIE_NAME = "claire_oidc_state"
OIDC_NEXT_COOKIE_NAME = "claire_oidc_next"
OIDC_COOKIE_PATH = "/auth/oidc"
OIDC_STATE_TTL = 600.0  # 10 minutes
# A logout token is a small signed token: a longer value is not one.
LOGOUT_TOKEN_MAX_LENGTH = 16384
# The fixed maximum age of a browser session that came from a sign-in through an IdP (XA5): 12 hours. The session does not renew past it; the person signs in through the IdP again.
IDP_SESSION_MAX_AGE_SECONDS = 43200.0
# A step-up through the IdP needs an `auth_time` that is not earlier than the start of the request minus this leeway (clock difference between Claire and the IdP).
REAUTH_AUTH_TIME_LEEWAY = 60.0
SIGNUP_TOKEN_AAD = b"claire:signup_token"
SIGNUP_TOKEN_TTL = 600.0  # 10 minutes
# The signup token goes in an HttpOnly cookie that the browser sends only to the signup route (completion design XA9, finding XF11): not in a URL, so not in the browser history or an access log.
SIGNUP_PATH = "/auth/oidc/signup"
SIGNUP_COOKIE_NAME = "claire_oidc_signup"


def _encode_oidc_next_cookie(cookie_key: str, *, tx_id: str = "", next_path: str = "", return_path: str = "") -> str | None:
    """Encode a post-callback OAuth tx, /device next destination, or step-up return path bound to the OIDC state cookie key."""
    if tx_id:
        return f"{cookie_key}|tx:{tx_id}"
    if next_path:
        return f"{cookie_key}|next:{next_path}"
    if return_path:
        return f"{cookie_key}|return:{return_path}"
    return None


# A step-up through the IdP returns only to a console page (completion design Section 12.3).
REAUTH_RETURN_PREFIXES = ("/account/", "/admin/", "/settings/", "/syndication", "/laboratory/", "/support/")
REAUTH_RETURN_DEFAULT = "/account/security"


def reauth_return_path(raw: Any) -> str:
    """The path to which a step-up through the IdP returns: a same-origin path of a console page, with its query. Each other value becomes `/account/security`."""
    value = raw if isinstance(raw, str) else ""
    # Printable ASCII only (a browser sends the path percent-encoded), and no character that has a meaning in the cookie (`|`), in a URL (`#`, `\\`), or in a header.
    if not value or len(value) > 512 or any(ord(ch) < 0x21 or ord(ch) > 0x7E for ch in value) or any(ch in value for ch in "\\|#"):
        return REAUTH_RETURN_DEFAULT
    parts = urlsplit(value)
    if parts.scheme or parts.netloc or not value.startswith("/") or value.startswith("//"):
        return REAUTH_RETURN_DEFAULT
    # A dot segment, also in its percent-encoded form, lets a browser leave the console prefix.
    if any(unquote(segment) in (".", "..") or "/" in unquote(segment) or "\\" in unquote(segment) for segment in parts.path.split("/")):
        return REAUTH_RETURN_DEFAULT
    if not any(parts.path == prefix.rstrip("/") or parts.path.startswith(prefix) for prefix in REAUTH_RETURN_PREFIXES):
        return REAUTH_RETURN_DEFAULT
    return value


def _decode_oidc_next_cookie(raw_value: str | None, cookie_key: str) -> tuple[str | None, str | None]:
    """Decode (tx_id, next_path) from the OIDC next cookie only when its key prefix matches cookie_key."""
    if not isinstance(raw_value, str) or not raw_value.startswith(f"{cookie_key}|"):
        return None, None
    payload = raw_value[len(cookie_key) + 1:]
    if payload.startswith("tx:"):
        tx_val = payload[3:].strip()
        return (tx_val if tx_val and len(tx_val) <= 128 else None), None
    if payload.startswith("next:"):
        next_val = safe_device_next(payload[5:])
        return None, (next_val or None)
    return None, None


def _decode_reauth_return(raw_value: str | None, cookie_key: str) -> str:
    """The return path of a step-up from the OIDC next cookie, only when its key prefix matches `cookie_key`."""
    prefix = f"{cookie_key}|return:"
    if not isinstance(raw_value, str) or not raw_value.startswith(prefix):
        return REAUTH_RETURN_DEFAULT
    return reauth_return_path(raw_value[len(prefix):])


def _with_query(path: str, param: str) -> str:
    return f"{path}{'&' if '?' in path else '?'}{param}"


def _is_admin(principal: Principal) -> bool:
    return principal.server_role == "admin" and principal.scope == "owner" and principal.account_id is not None


def _is_network_mode(ctx: AccountsContext) -> bool:
    conn = open_db(ctx)
    try:
        return accounts_store.AccountStore(conn).server_mode() == "network"
    finally:
        conn.close()


def _wants_json(request: Request) -> bool:
    if request.query_params.get("json") == "1":
        return True
    accept = request.headers.get("accept", "").lower()
    return "application/json" in accept and "text/html" not in accept


# The next step that a failure page of an IdP flow offers: (path, catalog key of the link text).
NEXT_LOGIN = ("/login", "auth.idp.next.login")
NEXT_SECURITY = ("/account/security", "auth.idp.next.security")
# The pages do not go into a cache or a search index, and the referrer does not leave the origin.
_FAILURE_HEADERS = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow", "Referrer-Policy": "same-origin"}


def log_text(value: Any, limit: int = 500) -> str:
    """A text from the IdP or from an exception, for a log line: cut to `limit` characters and shown with `repr`, so a line break or a control character in it cannot make a second log line."""
    return repr(str(value)[:limit])


def login_next_step(*, tx_id: str | None = None, next_path: str | None = None) -> tuple[str, str]:
    """Return the sign-in page as a next step while keeping tx or /device state."""
    if tx_id:
        return (f"/login?tx={quote(tx_id, safe='')}", "auth.idp.next.login")
    if next_path:
        return (f"/login?next={quote(next_path, safe='')}", "auth.idp.next.login")
    return NEXT_LOGIN


def invitation_next_step(code: str) -> tuple[str, str]:
    return (f"/invite/{quote(code, safe='')}", "auth.idp.next.invitation")


def idp_failure(request: Request, status_code: int, code: str, message_key: str, *, next_step: tuple[str, str], detail_key: str | None = None, headers: dict[str, str] | None = None, wants_json: bool | None = None, **json_extra: Any) -> Response:
    """The answer for a failure of an IdP flow (completion design XI4): a localized HTML page with a next step for a browser, and `{"error": code}` for a request that asks for JSON.

    The answer never holds the error text of the IdP or of the token check: that text goes to the log only.
    """
    # A handler that read a JSON body gives `wants_json=True`: such a client gets JSON for each answer, also without an `Accept` header.
    if _wants_json(request) if wants_json is None else wants_json:
        return JSONResponse({"error": code, **json_extra}, status_code=status_code, headers={"Cache-Control": "no-store", **(headers or {})})
    next_href, next_label_key = next_step
    detail_html = f'<p class="hint">{escape(t(detail_key))}</p>' if detail_key else ""
    return render_template(
        "auth_message.html",
        text={"title": t("auth.idp.error.page_title"), "code": code, "message": t(message_key), "next_href": next_href, "next_label": t(next_label_key)},
        markup={"detail_html": detail_html},
        status_code=status_code,
        headers={**_FAILURE_HEADERS, **(headers or {})},
    )


def _invitation_inactive_key(reason: str) -> str:
    return f"auth.invite.inactive.{reason}" if reason in ("expired", "exhausted", "revoked") else "auth.invite.inactive.other"


def callback_url(request: Request, ctx: AccountsContext, provider_id: str) -> str:
    origin = ctx.config.public_origin.rstrip("/") if ctx.config.public_origin else str(request.base_url).rstrip("/")
    return f"{origin}/auth/oidc/{provider_id}/callback"


def find_provider(ctx: AccountsContext, provider_id: str, *, include_secrets: bool = True) -> IdpProviderMeta | None:
    data_dir = ctx.data_dir or ctx.auth_db_file.parent.parent
    providers = auth_db.load_idp_providers(data_dir, include_secrets=include_secrets)
    for p in providers:
        if p.id == provider_id:
            return p
    return None


# One OIDC client object for each IdP entry, so that the discovery document (24 hours) and the JWKS (1 hour) stay in memory between requests (finding XF12). The key is the entry content and a hash of the client secret: a changed entry or secret gets a new client.
_OIDC_CLIENTS: dict[str, tuple[tuple[Any, ...], OidcClient]] = {}
_OIDC_CLIENTS_LOCK = threading.Lock()


def _client_cache_key(provider: IdpProviderMeta) -> tuple[Any, ...]:
    secret_hash = hashlib.sha256((provider.client_secret or "").encode("utf-8")).hexdigest()
    return (provider.type, provider.display_name, provider.client_id, provider.enabled, provider.allow_signup, provider.issuer, provider.scopes, provider.tenant_id, secret_hash)


def forget_auth_client(entry_id: str) -> None:
    """Drop the cached client of one IdP entry: the next request makes a new one and reads the discovery document again."""
    with _OIDC_CLIENTS_LOCK:
        _OIDC_CLIENTS.pop(entry_id, None)


def get_auth_client(provider: IdpProviderMeta, *, data_dir: Path | None = None) -> OidcClient:
    _ = data_dir
    key = _client_cache_key(provider)
    with _OIDC_CLIENTS_LOCK:
        cached = _OIDC_CLIENTS.get(provider.id)
        if cached is not None and cached[0] == key:
            return cached[1]
        client = OidcClient(provider, client_secret=provider.client_secret or "")
        _OIDC_CLIENTS[provider.id] = (key, client)
        return client


def create_signup_token(
    ctx: AccountsContext,
    *,
    invitation_id: int | None,
    provider_id: str,
    iss: str,
    sub: str,
    email: str | None,
    display_name: str | None,
    pending_key: str | None,
    entry_digest: str | None,
    now: float | None = None,
) -> str:
    """The encrypted signup token of the cookie `claire_oidc_signup`. `pending_key` names the row of `idp_pending_signups` that holds the tokens of the IdP sign-in (None: no such row)."""
    current_ts = time.time() if now is None else now
    payload = {
        "invitation_id": invitation_id,
        "provider_id": provider_id,
        "iss": iss,
        "sub": sub,
        "email": email,
        "display_name": display_name,
        "pending": pending_key,
        # `signup_entry_digest` of the IdP entry at the time of the callback.
        "entry": entry_digest,
        "exp": current_ts + SIGNUP_TOKEN_TTL,
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    data_dir = ctx.data_dir or ctx.auth_db_file.parent.parent
    sec = get_secret_service(data_dir / "auth" / "master.key")
    encrypted = sec.encrypt(raw, aad=SIGNUP_TOKEN_AAD)
    token_bytes = encrypted.nonce + encrypted.ciphertext
    return base64.urlsafe_b64encode(token_bytes).decode("ascii").rstrip("=")


def decode_signup_token(ctx: AccountsContext, token: str) -> dict[str, Any] | None:
    """The content of a signup token that this server made, also after its 10 minutes. Each other value gives None."""
    if not token or not isinstance(token, str):
        return None
    try:
        padded = token + "=" * ((4 - len(token) % 4) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        if len(raw) < 13:
            return None
        data_dir = ctx.data_dir or ctx.auth_db_file.parent.parent
        sec = get_secret_service(data_dir / "auth" / "master.key")
        payload = json.loads(sec.decrypt(raw[12:], raw[:12], aad=SIGNUP_TOKEN_AAD).decode("utf-8"))
        return payload if isinstance(payload, dict) else None
    except Exception:
        return None


def verify_signup_token(
    ctx: AccountsContext,
    token: str,
    now: float | None = None,
) -> dict[str, Any] | None:
    """The content of a signup token that is valid now, or None."""
    payload = decode_signup_token(ctx, token)
    if payload is None:
        return None
    current_ts = time.time() if now is None else now
    try:
        expires_at = float(payload.get("exp", 0))
    except (TypeError, ValueError):
        return None
    return payload if expires_at >= current_ts else None


IDP_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
IDP_CLIENT_ID_MAX_LENGTH = 255


class IdpEntryError(ValueError):
    """One IdP entry of a `PUT /api/admin/idp` body breaks a rule of the entry check (completion design Section 12.4)."""

    def __init__(self, code: str, index: int) -> None:
        super().__init__(code)
        self.code = code
        self.index = index


IDP_ISSUER_MAX_LENGTH = 512
IDP_SIGNUP_CLAIM_MAX_LENGTH = 64
IDP_SIGNUP_CLAIM_MAX_VALUES = 20
IDP_SIGNUP_CLAIM_VALUE_MAX_LENGTH = 255


def _valid_issuer(value: str, *, environment: str) -> bool:
    """An OIDC issuer is an absolute `https` URL without user information, query, or fragment. `http` is valid only in the development environment."""
    if not value or len(value) > IDP_ISSUER_MAX_LENGTH or any(ch.isspace() or ord(ch) < 0x21 or ord(ch) == 0x7F for ch in value):
        return False
    try:
        parts = urlsplit(value)
        parts.port  # A port that is not a number in 0 to 65535 raises ValueError.
    except ValueError:
        return False
    if parts.scheme != "https" and not (parts.scheme == "http" and environment == "development"):
        return False
    if not parts.hostname or parts.username is not None or parts.password is not None or "?" in value or "#" in value:
        return False
    return True


def _valid_check_url(value: str, *, environment: str) -> bool:
    """The rule for a URL that the entry check reads from a discovery document (`jwks_uri`): `https` (or `http` in the development environment), a host, no user information. A query is permitted."""
    if not value or len(value) > 2048 or any(ch.isspace() or ord(ch) < 0x21 or ord(ch) == 0x7F for ch in value):
        return False
    try:
        parts = urlsplit(value)
        parts.port
    except ValueError:
        return False
    if parts.scheme != "https" and not (parts.scheme == "http" and environment == "development"):
        return False
    return bool(parts.hostname) and parts.username is None and parts.password is None


def parse_idp_entries(items: list[Any], *, environment: str) -> list[IdpProviderMeta]:
    """Check each IdP entry of the full list and return the entries. One error raises `IdpEntryError`, so a bad request changes nothing."""
    entries: list[IdpProviderMeta] = []
    seen: set[str] = set()
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise IdpEntryError("invalid_request", index)
        entry_id = item.get("id")
        if not isinstance(entry_id, str) or IDP_ID_RE.fullmatch(entry_id) is None:
            raise IdpEntryError("invalid_idp_id", index)
        if entry_id in seen:
            raise IdpEntryError("duplicate_idp_id", index)
        seen.add(entry_id)
        entry_type = item.get("type")
        if entry_type != "oidc":
            raise IdpEntryError("invalid_idp_type", index)
        display_name = item.get("display_name")
        if validate_display_name(display_name) is None or not display_name.strip():
            raise IdpEntryError("invalid_display_name", index)
        client_id = item.get("client_id")
        if not isinstance(client_id, str) or not client_id or len(client_id) > IDP_CLIENT_ID_MAX_LENGTH:
            raise IdpEntryError("invalid_client_id", index)
        issuer = item.get("issuer")
        if not isinstance(issuer, str) or not _valid_issuer(issuer, environment=environment):
            raise IdpEntryError("invalid_issuer", index)
        scopes = item.get("scopes")
        if not isinstance(scopes, list) or any(not isinstance(scope, str) or not scope or any(ch.isspace() for ch in scope) for scope in scopes):
            raise IdpEntryError("invalid_scopes", index)
        if "openid" not in scopes:
            raise IdpEntryError("invalid_scopes", index)
        enabled = item.get("enabled")
        allow_signup = item.get("allow_signup")
        trusted_signup = item.get("trusted_signup")
        if not isinstance(enabled, bool) or not isinstance(allow_signup, bool) or not isinstance(trusted_signup, bool) or (trusted_signup and not allow_signup):
            raise IdpEntryError("invalid_flags", index)
        signup_claim = item.get("signup_claim")
        signup_claim_values = item.get("signup_claim_values")
        if signup_claim is None and signup_claim_values in (None, []):
            signup_claim_values = []
        elif (
            not isinstance(signup_claim, str)
            or not (1 <= len(signup_claim) <= IDP_SIGNUP_CLAIM_MAX_LENGTH)
            or any(ch.isspace() or ord(ch) < 0x21 or ord(ch) == 0x7F for ch in signup_claim)
            or not isinstance(signup_claim_values, list)
            or not (1 <= len(signup_claim_values) <= IDP_SIGNUP_CLAIM_MAX_VALUES)
            or any(not isinstance(value, str) or not value or len(value) > IDP_SIGNUP_CLAIM_VALUE_MAX_LENGTH for value in signup_claim_values)
        ):
            raise IdpEntryError("invalid_signup_claim", index)
        tenant_id = item.get("tenant_id")
        if not (tenant_id is None or isinstance(tenant_id, str)):
            raise IdpEntryError("invalid_request", index)
        # The step-up settings have no default (owner principle OP4): the administrator gives the two values for an `oidc` entry.
        reauth_max_age = item.get("reauth_max_age")
        reauth_session = item.get("reauth_session")
        if not isinstance(reauth_max_age, int) or isinstance(reauth_max_age, bool) or not (0 <= reauth_max_age <= auth_db.IDP_REAUTH_MAX_AGE_LIMIT) or reauth_session not in auth_db.IDP_REAUTH_SESSION_MODES:
            raise IdpEntryError("invalid_reauth", index)
        entries.append(
            IdpProviderMeta(
                id=entry_id,
                type="oidc",
                display_name=display_name,
                client_id=client_id,
                enabled=enabled,
                allow_signup=allow_signup,
                issuer=issuer,
                scopes=tuple(scopes),
                tenant_id=tenant_id or None,
                trusted_signup=trusted_signup,
                signup_claim=signup_claim,
                signup_claim_values=tuple(signup_claim_values),
                reauth_max_age=reauth_max_age,
                reauth_session=reauth_session,
            )
        )
    return entries


def idp_entry_warnings(entry: IdpProviderMeta, entries: list[IdpProviderMeta]) -> list[str]:
    """The warnings of one IdP entry for the administrator (completion design Section 8.2, owner principle OP6): Claire permits each of these configurations and tells the risk."""
    warnings: list[str] = []
    if entry.trusted_signup and entry.signup_claim is None:
        # Each person that the IdP authenticates can make an account. With a public IdP, that is each person.
        warnings.append("trusted_no_filter")
    if entry.trusted_signup and not entry.enabled:
        # The accounts that this entry manages cannot sign in while the entry is off.
        warnings.append("trusted_disabled")
    if any(other.id != entry.id and auth_db.served_issuer(other) == auth_db.served_issuer(entry) for other in entries):
        # A link belongs to its issuer: the entries with one issuer share their links, and the trust of one applies to the accounts of the other.
        warnings.append("issuer_shared")
    if entry.type == "oidc" and entry.allow_signup and "offline_access" not in entry.scopes:
        # A signup needs an offline grant (XA14): without the scope, the signup through this entry makes no account.
        warnings.append("signup_without_offline_access")
    if entry.enabled and not entry.secret_configured:
        warnings.append("enabled_without_secret")
    return warnings


def signup_entry_digest(entry: IdpProviderMeta) -> str:
    """A digest of the parts of an IdP entry that decide a signup: the issuer that it serves, the signup switches, and the claim filter. The signup token holds the digest of the callback time; the submit compares it with the entry of that time, so a token does not complete after the administrator changed one of these parts."""
    parts = [auth_db.served_issuer(entry), str(entry.enabled), str(entry.allow_signup), str(entry.trusted_signup), entry.signup_claim or "", *entry.signup_claim_values]
    return hashlib.sha256(json.dumps(parts).encode("utf-8")).hexdigest()


def signup_claim_matches(entry: IdpProviderMeta, claims: dict[str, Any]) -> bool:
    """The claim filter of the trusted signup (XA4). No filter accepts every person that the IdP authenticated. With a filter, the ID token claim (a string or a list of strings) must contain one of the accepted values. Claire reads the claim only from the verified ID token."""
    if entry.signup_claim is None:
        return True
    claim = claims.get(entry.signup_claim)
    present = {claim} if isinstance(claim, str) else {value for value in claim if isinstance(value, str)} if isinstance(claim, list) else set()
    return bool(present & set(entry.signup_claim_values))


def idp_entry_payload(entry: IdpProviderMeta, *, origin: str, linked: dict[str, set[int]], entries: list[IdpProviderMeta]) -> dict[str, Any]:
    """One IdP entry for `GET /api/admin/idp` and the `/admin/idp` bootstrap: the stored fields (never the secret), the number of linked accounts, and the three URLs that the administrator copies into the IdP."""
    base = origin.rstrip("/")
    return {
        "id": entry.id,
        "type": entry.type,
        "display_name": entry.display_name,
        "client_id": entry.client_id,
        "enabled": entry.enabled,
        "allow_signup": entry.allow_signup,
        "trusted_signup": entry.trusted_signup,
        "signup_claim": entry.signup_claim,
        "signup_claim_values": list(entry.signup_claim_values),
        "reauth_max_age": entry.reauth_max_age,
        "reauth_session": entry.reauth_session,
        "warnings": idp_entry_warnings(entry, entries),
        "issuer": entry.issuer,
        "scopes": list(entry.scopes),
        "tenant_id": entry.tenant_id,
        "secret_configured": entry.secret_configured,
        "linked_accounts": len(linked.get(auth_db.served_issuer(entry), set())),
        "callback_url": f"{base}/auth/oidc/{entry.id}/callback",
        "backchannel_logout_url": f"{base}/auth/oidc/{entry.id}/backchannel-logout",
        "post_logout_redirect_url": f"{base}/login",
    }


def _is_managed_link(identity: auth_db.AccountIdentityRecord, managing: IdpProviderMeta | None) -> bool:
    """True for the origin link of an account that the IdP entry `managing` manages (XD4)."""
    return managing is not None and identity.created_account and auth_db.issuer_key(identity.iss) == auth_db.served_issuer(managing)


def orphaned_idp_entries(old: list[IdpProviderMeta], new: list[IdpProviderMeta], linked: dict[str, set[int]]) -> tuple[list[dict[str, Any]], int]:
    """Return the IdP entries whose links no entry of the new list serves, and the number of accounts that have such a link.

    A sign-in finds a link by `(iss, sub)`. So a link is orphaned when the old list has an entry for its issuer and the new list has none: the entry was removed, or its `issuer` or `type` changed. A rename of the entry ID with the same issuer orphans nothing.
    """
    new_issuers = {auth_db.served_issuer(entry) for entry in new}
    new_by_id = {entry.id: entry for entry in new}
    orphans: list[dict[str, Any]] = []
    orphaned_accounts: set[int] = set()
    for entry in old:
        issuer = auth_db.served_issuer(entry)
        accounts = linked.get(issuer, set())
        if not accounts or issuer in new_issuers:
            continue
        replacement = new_by_id.get(entry.id)
        change = "removed" if replacement is None else ("type" if replacement.type != entry.type else "issuer")
        orphan_item: dict[str, Any] = {"id": entry.id, "change": change, "linked_accounts": len(accounts), "old_issuer": entry.issuer}
        if change == "issuer" and replacement is not None:
            orphan_item["new_issuer"] = replacement.issuer
        orphans.append(orphan_item)
        orphaned_accounts |= accounts
    return orphans, len(orphaned_accounts)


# One save of the IdP entry list at a time in this process: the orphan check and the file write are one step.
_IDP_SAVE_LOCK = threading.Lock()


def _render_admin_idp_section_html() -> str:
    """The server part of `/admin/idp`: summary card and IdP host."""
    summary_card = console_card(
        escape(t("console.admin.idp.summary_title")),
        "",
        id="admin-idp-summary",
        icon="shield",
        hint_html=t_code("console.admin.idp.summary_hint", variable="CLAIRE_OIDC_<ID>_CLIENT_SECRET"),
        aria_label=t("console.admin.idp.summary_label"),
    )
    return summary_card + console_host("admin-idp-host", loading_text=t("console.admin.idp.loading"), panel_host="admin:idp")


# The time limit of each request of the entry check (`POST /api/admin/idp/{id}/check`).
IDP_CHECK_TIMEOUT_SECONDS = 10.0
# The signature algorithms that Claire accepts for an ID token and a logout token.
ACCEPTED_SIGNING_ALGORITHMS = ("RS256", "ES256")


# The largest answer body that the entry check reads (a discovery document or a JWKS is a few kilobytes).
IDP_CHECK_MAX_BODY_BYTES = 1024 * 1024


async def check_idp_entry(entry: IdpProviderMeta, *, environment: str) -> dict[str, Any]:
    """Read the discovery document and the JWKS of an `oidc` IdP entry now, with no cache, and report what Claire needs from them (completion design Section 12.2). The answer holds no secret and no error text of the IdP.

    Each of the two requests has a 10-second limit for the full request, follows no redirect, and reads 1 MB at most. The `jwks_uri` of the discovery document must pass the rule of an issuer URL (`https`, or `http` only in the development environment; no user information): the check sends no request to another URL.
    """
    report: dict[str, Any] = {"id": entry.id, "type": entry.type, "secret_configured": entry.secret_configured}
    if entry.type != "oidc":
        return report
    report["discovery"] = {"reachable": False, "error": None}
    configured = auth_db.issuer_key(entry.issuer or "")

    async def _get_json(client: httpx.AsyncClient, url: str) -> tuple[dict[str, Any] | None, str | None]:
        try:
            async with asyncio.timeout(IDP_CHECK_TIMEOUT_SECONDS):
                async with client.stream("GET", url, headers={"Accept": "application/json"}) as resp:
                    if resp.status_code != 200:
                        return None, f"http_{resp.status_code}"
                    body = bytearray()
                    async for chunk in resp.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > IDP_CHECK_MAX_BODY_BYTES:
                            return None, "too_large"
        except TimeoutError:
            return None, "timeout"
        except httpx.InvalidURL:
            return None, "invalid_url"
        except httpx.HTTPError as exc:
            log.info("IdP entry %s check: %s is not reachable: %s", entry.id, log_text(url, 200), log_text(exc, 200))
            return None, "unreachable"
        try:
            data = json.loads(bytes(body))
        except (ValueError, RecursionError):
            return None, "not_json"
        return (data, None) if isinstance(data, dict) else (None, "not_json")

    async with httpx.AsyncClient(timeout=IDP_CHECK_TIMEOUT_SECONDS, trust_env=False, follow_redirects=False, verify=oidc_ssl_context()) as client:
        doc, error = await _get_json(client, f"{configured}/.well-known/openid-configuration")
        if doc is None:
            report["discovery"] = {"reachable": False, "error": error}
            return report
        report["discovery"] = {"reachable": True, "error": None}
        doc_issuer = doc.get("issuer") if isinstance(doc.get("issuer"), str) else None
        report["issuer"] = {"configured": entry.issuer, "document": doc_issuer, "match": doc_issuer is not None and auth_db.issuer_key(doc_issuer) == configured}
        report["endpoints"] = {name: (doc.get(name) if isinstance(doc.get(name), str) else None) for name in ("authorization_endpoint", "token_endpoint", "jwks_uri", "end_session_endpoint")}
        report["backchannel_logout_supported"] = doc.get("backchannel_logout_supported") is True
        report["backchannel_logout_session_supported"] = doc.get("backchannel_logout_session_supported") is True
        supported = [alg for alg in doc.get("id_token_signing_alg_values_supported") or [] if isinstance(alg, str)] if isinstance(doc.get("id_token_signing_alg_values_supported"), list) else []
        report["signing_algorithms"] = {"supported": supported, "accepted": [alg for alg in supported if alg in ACCEPTED_SIGNING_ALGORITHMS]}
        scopes_supported = [scope for scope in doc.get("scopes_supported") or [] if isinstance(scope, str)] if isinstance(doc.get("scopes_supported"), list) else []
        report["offline_access_listed"] = "offline_access" in scopes_supported
        jwks_uri = report["endpoints"]["jwks_uri"]
        if jwks_uri is None:
            report["jwks"] = {"reachable": False, "error": "no_jwks_uri", "key_types": []}
            return report
        if not _valid_check_url(jwks_uri, environment=environment):
            report["jwks"] = {"reachable": False, "error": "not_https", "key_types": []}
            return report
        jwks, error = await _get_json(client, jwks_uri)
        keys = [key for key in jwks.get("keys", []) if isinstance(key, dict)] if jwks is not None and isinstance(jwks.get("keys"), list) else []
        report["jwks"] = {"reachable": jwks is not None, "error": error, "key_types": sorted({str(key.get("kty")) for key in keys if key.get("kty")})}
    return report


async def rp_logout_url(ctx: AccountsContext, session_token: str, *, origin: str) -> str | None:
    """End the IdP side of a Claire logout (RP-initiated logout, XA8). Delete the browser session and its IdP session record, and return the end-session URL of its IdP entry, with `id_token_hint`, `post_logout_redirect_uri`, and `client_id`. None when the session did not come from an IdP sign-in, or its IdP entry has no `end_session_endpoint` (GitHub): then the logout is the normal one."""

    def _end_session() -> auth_db.IdpSessionRecord | None:
        # The browser session goes first, then its IdP record: a failure between the two leaves a record with no session, not a session that no logout token can find.
        conn = open_db(ctx)
        try:
            nonce = accounts_store.session_nonce(conn, session_token)
            if nonce is None:
                return None
            auth_conn = open_auth_db(ctx)
            try:
                found = auth_db.get_idp_session(auth_conn, nonce)
                if found is None:
                    return None
                accounts_store.delete_session(conn, session_token)
                auth_db.delete_idp_session(auth_conn, nonce)
                return found
            finally:
                auth_conn.close()
        finally:
            conn.close()

    record = await asyncio.to_thread(_end_session)
    if record is None:
        return None
    provider = await asyncio.to_thread(find_provider, ctx, record.provider_id, include_secrets=True)
    if provider is None or not provider.enabled or provider.type != "oidc":
        return None
    client = get_auth_client(provider)
    try:
        endpoint = await client.get_end_session_endpoint()
    except OidcError as exc:
        log.warning("IdP entry %s: the logout at the IdP did not start (the discovery document is not readable): %s", provider.id, log_text(exc))
        return None
    # The endpoint goes into a `Location` header: only an `http(s)` URL of printable ASCII characters.
    if endpoint is None or urlsplit(endpoint).scheme not in ("https", "http") or any(ord(ch) < 0x21 or ord(ch) > 0x7E for ch in endpoint):
        return None
    params = {"post_logout_redirect_uri": f"{origin.rstrip('/')}/login", "client_id": provider.client_id}
    if record.id_token:
        params["id_token_hint"] = record.id_token
    parts = urlsplit(endpoint)
    return urlunsplit(parts._replace(query="&".join(part for part in (parts.query, urlencode(params)) if part)))


def set_signup_cookie(response: Response, ctx: AccountsContext, token: str) -> None:
    response.set_cookie(SIGNUP_COOKIE_NAME, token, max_age=int(SIGNUP_TOKEN_TTL), path=SIGNUP_PATH, httponly=True, samesite="lax", secure=ctx.config.secure_cookie)


def clear_signup_cookie(response: Response) -> None:
    response.delete_cookie(SIGNUP_COOKIE_NAME, path=SIGNUP_PATH)


# The headers of the signup form: no cache, no search index, no referrer to another origin.
_SIGNUP_FORM_HEADERS = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow", "Referrer-Policy": "same-origin"}


def _validated_payload_email(payload: Mapping[str, Any]) -> str | None:
    """Validate an IdP-supplied email from a signup token, accepting example domains in tests while rejecting .invalid."""
    raw = payload.get("email")
    if not isinstance(raw, str) or not raw.strip():
        return None
    normalize_fn = getattr(auth_db, "normalize_and_validate_email", None)
    if normalize_fn is None:
        return None
    try:
        return str(normalize_fn(raw, allow_example_domains=True))
    except ValueError:
        return None


def _signup_form(
    *,
    username: str,
    display_name: str,
    idp_name: str,
    identity_label: str,
    email: str = "",
    show_email_field: bool = False,
    reserved_username: str | None = None,
    message: str | None = None,
    status_code: int = 200,
    server: str = DEFAULT_SITE_NAME,
) -> Response:
    """The form that completes an IdP signup. It names the IdP entry and the identity that the account will get, so a person sees for which identity the form is. With `message`, it shows the error above the fields and keeps the typed values (completion design XI4)."""
    reserved_html = f'<p class="hint" data-signup-reserved>{escape(t("auth.invite.reserved", username="@" + reserved_username))}</p>' if reserved_username else ""
    email_field_html = (
        f'<label for="email">{escape(t("auth.signup.email"))}</label>'
        f'<input id="email" name="email" type="email" value="{escape(email)}" maxlength="254" autocomplete="email" autocorrect="off" autocapitalize="none" spellcheck="false" aria-describedby="email-hint">'
        f'<p class="hint" id="email-hint">{escape(t("auth.signup.email_hint"))}</p>'
        if show_email_field
        else ""
    )
    return render_template(
        "idp_signup.html",
        text={"username": reserved_username or username, "display_name": display_name, "idp": idp_name, "identity": identity_label, "server": server},
        markup={"errors": error_list([message] if message else []), "username_attrs": " readonly" if reserved_username else " autofocus", "reserved_html": reserved_html, "email_field_html": email_field_html},
        status_code=status_code,
        headers=_SIGNUP_FORM_HEADERS,
    )


def set_oidc_state_cookie(resp: Response, ctx: AccountsContext, cookie_key: str) -> None:
    resp.set_cookie(OIDC_COOKIE_NAME, cookie_key, max_age=int(OIDC_STATE_TTL), path=OIDC_COOKIE_PATH, httponly=True, samesite="lax", secure=ctx.config.secure_cookie)


async def begin_oidc_authorization(request: Request, ctx: AccountsContext, provider: IdpProviderMeta, *, purpose: auth_db.OidcPurpose, invitation_id: int | None = None, account_id: int | None = None, extra_params: dict[str, str] | None = None) -> tuple[str, str]:
    """Build the authorization URL of one IdP flow, then save its state. Return the URL and the key of the state cookie. Raise `OidcError` when the IdP cannot give the authorization endpoint: then no state row stays."""
    verifier, challenge = generate_pkce_pair()
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    cookie_key = secrets.token_urlsafe(32)
    redirect_uri = callback_url(request, ctx, provider.id)
    client = get_auth_client(provider)
    auth_url = await client.create_authorization_url(redirect_uri=redirect_uri, state=state, nonce=nonce, code_challenge=challenge, extra_params=extra_params)
    auth_conn = open_auth_db(ctx)
    try:
        auth_db.save_oidc_state(auth_conn, key=cookie_key, provider_id=provider.id, state=state, nonce=nonce, code_verifier=verifier, purpose=purpose, invitation_id=invitation_id, account_id=account_id, expires_at=time.time() + OIDC_STATE_TTL)
    finally:
        auth_conn.close()
    return auth_url, cookie_key


def routes(ctx: AccountsContext) -> list[Route]:
    def _set_state_cookie(resp: Response, cookie_key: str) -> None:
        set_oidc_state_cookie(resp, ctx, cookie_key)

    async def _begin_authorization(request: Request, provider: IdpProviderMeta, *, purpose: auth_db.OidcPurpose, invitation_id: int | None = None, account_id: int | None = None, extra_params: dict[str, str] | None = None) -> tuple[str, str]:
        return await begin_oidc_authorization(request, ctx, provider, purpose=purpose, invitation_id=invitation_id, account_id=account_id, extra_params=extra_params)

    def _active_cookie_binding(request: Request) -> accounts_store.CredentialBinding | None:
        session_token = cookie_session_token(request, secure_cookie=ctx.config.secure_cookie)
        if not session_token:
            return None
        db_conn = open_db(ctx, readonly=True)
        try:
            binding = accounts_store.validate_session_binding(db_conn, session_token, scopes=("owner", "write", "readonly"), readonly=True)
            if binding is None:
                return None
            try:
                acc = accounts_store.AccountStore(db_conn).get(binding.account_id)
            except accounts_store.AccountNotFound:
                return None
            return binding if acc.status == "active" else None
        finally:
            db_conn.close()

    def _binding_has_recent_auth(binding: accounts_store.CredentialBinding) -> bool:
        return has_recent_auth(
            Principal(
                account_id=binding.account_id,
                server_role=None,
                scope="owner" if binding.scope == "owner" else "readonly",
                channel="cookie",
                credential_id=binding.credential_id,
                authenticated_at=binding.authenticated_at,
            )
        )

    def _is_fresh_auth_time(identity: ExternalIdentity, state_created_at: float) -> bool:
        return (
            identity.auth_time is not None
            and math.isfinite(identity.auth_time)
            and state_created_at - REAUTH_AUTH_TIME_LEEWAY <= identity.auth_time <= time.time() + REAUTH_AUTH_TIME_LEEWAY
        )

    async def oidc_start(request: Request) -> Response:
        from .. import oauth

        if not oauth._check_public_rate_limit("oidc_start", client_ip(request, ctx), 60):
            return idp_failure(request, 429, "too_many_attempts", "auth.idp.error.throttled", next_step=NEXT_LOGIN, headers={"Retry-After": "60"})
        provider_id = request.path_params.get("id", "")
        provider = await asyncio.to_thread(find_provider, ctx, provider_id, include_secrets=True)
        if provider is None or not provider.enabled:
            return not_found()

        raw_invite = request.query_params.get("invite")
        reauth_requested = request.query_params.get("reauth") == "1"
        if raw_invite and reauth_requested:
            return idp_failure(request, 400, "invalid_request", "auth.idp.error.session", next_step=NEXT_LOGIN)

        purpose: auth_db.OidcPurpose = "login"
        invitation_id: int | None = None
        # The next step of a failure page: the page where the person started.
        next_step = NEXT_LOGIN

        if raw_invite:
            is_net = await asyncio.to_thread(_is_network_mode, ctx)
            if not is_net:
                return not_found()

            ip = client_ip(request, ctx)
            norm_code = normalize_invite_code(raw_invite)
            auth_conn = open_auth_db(ctx)
            try:
                decision = auth_db.check_invite_throttle(auth_conn, ip=ip)
                if not decision.allowed:
                    delay = retry_after_seconds(decision.retry_after)
                    return idp_failure(request, 429, "too_many_attempts", "auth.idp.error.throttled", next_step=NEXT_LOGIN, headers={"Retry-After": str(delay)})
                if not validate_invite_code_syntax(norm_code):
                    auth_db.record_invite_failure(auth_conn, ip=ip)
                    return not_found()
                inv = auth_db.get_invitation_by_code(auth_conn, norm_code, check_active=True)
                purpose = "signup"
                invitation_id = inv.id
                next_step = invitation_next_step(norm_code)
            except InviteNotFoundError:
                auth_db.record_invite_failure(auth_conn, ip=ip)
                return not_found()
            except InviteInactiveError as exc:
                return idp_failure(request, 410, f"invitation_{exc.reason}", _invitation_inactive_key(exc.reason), next_step=NEXT_LOGIN, reason=exc.reason)
            finally:
                auth_conn.close()
            if not provider.allow_signup:
                return idp_failure(request, 403, "signup_disabled_for_provider", "auth.idp.error.signup_disabled", next_step=next_step)

        tx_param = (request.query_params.get("tx") or request.query_params.get("oauth_tx") or "").strip() if purpose == "login" else ""
        next_path = safe_device_next(request.query_params.get("next")) if (purpose == "login" and not tx_param) else ""
        pending_tx: dict[str, Any] | None = None
        if tx_param:
            cookie_tx = read_oauth_tx_cookie(request.scope, secure_cookie=ctx.config.secure_cookie)
            if not cookie_tx or not hmac.compare_digest(cookie_tx, tx_param):
                return idp_failure(request, 400, "invalid_oauth_tx", "auth.login.oauth_tx_invalid", next_step=NEXT_LOGIN)

            def _load_pending_tx() -> dict[str, Any] | None:
                db_conn = open_db(ctx, readonly=True)
                try:
                    return dbm.get_oauth_pending_request(db_conn, tx_param)
                finally:
                    db_conn.close()

            pending_tx = await asyncio.to_thread(_load_pending_tx)
            if pending_tx is None:
                return idp_failure(request, 400, "invalid_oauth_tx", "auth.login.oauth_tx_invalid", next_step=NEXT_LOGIN)
        if purpose == "login":
            next_step = login_next_step(tx_id=tx_param, next_path=next_path)

        account_id: int | None = None
        extra_params: dict[str, str] | None = None
        if reauth_requested:
            binding = await asyncio.to_thread(_active_cookie_binding, request)
            if binding is None or binding.scope != "owner":
                return idp_failure(request, 403, "step_up_requires_session", "auth.idp.error.reauth_session", next_step=next_step)
            if pending_tx is not None and pending_tx.get("account_id") is not None and int(pending_tx["account_id"]) != binding.account_id:
                return idp_failure(request, 403, "access_denied", "auth.idp.error.reauth_identity", next_step=NEXT_LOGIN)
            if provider.type != "oidc" or provider.reauth_max_age is None or provider.reauth_session is None:
                return idp_failure(request, 400, "reauth_not_supported", "auth.idp.error.session", next_step=next_step)
            entry_issuer = auth_db.issuer_key(provider.issuer or "")

            def _load_reauth_link_and_email() -> tuple[bool, str | None]:
                auth_conn = open_auth_db(ctx)
                try:
                    linked = any(auth_db.issuer_key(identity.iss) == entry_issuer for identity in auth_db.list_account_identities(auth_conn, account_id=binding.account_id))
                    email_rec = auth_db.get_account_email(auth_conn, binding.account_id) if linked else None
                    return linked, (email_rec.email if email_rec is not None else None)
                finally:
                    auth_conn.close()

            has_link, hint_email = await asyncio.to_thread(_load_reauth_link_and_email)
            if not has_link:
                return idp_failure(request, 409, "identity_not_linked", "auth.idp.error.reauth_identity", next_step=next_step)
            purpose = "reauth"
            account_id = binding.account_id
            extra_params = {"prompt": "login", "max_age": str(provider.reauth_max_age)}
            if hint_email:
                extra_params["login_hint"] = hint_email
        elif purpose == "login":
            existing_binding = await asyncio.to_thread(_active_cookie_binding, request)
            if existing_binding is not None and not _binding_has_recent_auth(existing_binding):
                origin = ctx.config.public_origin.rstrip("/") if ctx.config.public_origin else str(request.base_url).rstrip("/")
                tx_needs_step_up = False
                if pending_tx is not None:
                    pending_resource = str(pending_tx.get("resource") or "")
                    pending_scope = str(pending_tx.get("scope") or "")
                    tx_needs_step_up = ("write" in pending_scope.split()) or (pending_resource == mastodon_scopes.api_resource(origin))
                next_needs_step_up = False
                if next_path:
                    def _device_needs_step_up() -> bool:
                        user_codes = parse_qs(urlsplit(next_path).query).get("user_code") or []
                        if not user_codes:
                            return True
                        db_conn = open_db(ctx, readonly=True)
                        try:
                            cand = dbm.get_oauth_device_code_by_user_code(db_conn, user_codes[0])
                        finally:
                            db_conn.close()
                        return cand is not None and "write" in str(cand.get("scope") or "").split()

                    next_needs_step_up = await asyncio.to_thread(_device_needs_step_up)
                if tx_needs_step_up or next_needs_step_up:
                    return idp_failure(request, 403, "reauth_required", "auth.login.reauth_required", next_step=next_step)

        try:
            auth_url, cookie_key = await _begin_authorization(request, provider, purpose=purpose, invitation_id=invitation_id, account_id=account_id, extra_params=extra_params)
        except OidcError as exc:
            log.warning("IdP entry %s: the authorization request could not start: %s", provider.id, log_text(exc))
            return idp_failure(request, 502, "idp_unavailable", "auth.idp.error.unavailable", next_step=next_step)

        if purpose == "reauth":
            next_cookie_val = _encode_oidc_next_cookie(cookie_key, tx_id=tx_param, next_path=next_path, return_path="" if (tx_param or next_path) else REAUTH_RETURN_DEFAULT)
        else:
            next_cookie_val = _encode_oidc_next_cookie(cookie_key, tx_id=tx_param, next_path=next_path)
        resp = RedirectResponse(auth_url, status_code=302)
        _set_state_cookie(resp, cookie_key)
        if next_cookie_val:
            resp.set_cookie(OIDC_NEXT_COOKIE_NAME, next_cookie_val, max_age=int(OIDC_STATE_TTL), path=OIDC_COOKIE_PATH, httponly=True, samesite="lax", secure=ctx.config.secure_cookie)
        else:
            resp.delete_cookie(OIDC_NEXT_COOKIE_NAME, path=OIDC_COOKIE_PATH)
        return resp

    async def me_link_start(request: Request) -> Response:
        principal = request_principal(request)
        denied = require_recent_auth(principal)
        if denied is not None:
            return denied
        if principal.account_id is None:
            return json_error(401, "unauthorized")

        provider_id = request.path_params.get("id", "")
        provider = await asyncio.to_thread(find_provider, ctx, provider_id, include_secrets=True)
        if provider is None or not provider.enabled:
            return not_found()

        def _link_hint_email() -> str | None:
            if provider.type != "oidc" or principal.account_id is None:
                return None
            auth_conn = open_auth_db(ctx)
            try:
                rec = auth_db.get_account_email(auth_conn, principal.account_id)
                return rec.email if rec is not None else None
            finally:
                auth_conn.close()

        link_hint_email = await asyncio.to_thread(_link_hint_email)
        link_extra = {"login_hint": link_hint_email} if link_hint_email else None

        try:
            auth_url, cookie_key = await _begin_authorization(request, provider, purpose="link", account_id=principal.account_id, extra_params=link_extra)
        except OidcError as exc:
            log.warning("IdP entry %s: the authorization request of a link could not start: %s", provider.id, log_text(exc))
            return json_error(502, "idp_unavailable")

        resp = JSONResponse({"authorization_url": auth_url})
        _set_state_cookie(resp, cookie_key)
        return resp

    def _secret_service() -> Any:
        return get_secret_service((ctx.data_dir or ctx.auth_db_file.parent.parent) / "auth" / "master.key")

    def _issue_idp_session(conn: sqlite3.Connection, auth_conn: sqlite3.Connection, request: Request, *, account_id: int, provider: IdpProviderMeta, iss: str, sub: str, sid: str | None, id_token: str, preserve_authenticated_at: bool = False, preserved_authenticated_at: float | None = None) -> str:
        """Make the owner session of a sign-in through an IdP: it has the fixed maximum age of XA5, and auth.db records its IdP side (`idp_sessions`) for the logout in the two directions (XD3)."""
        now = time.time()
        replaced_token = cookie_session_token(request, secure_cookie=ctx.config.secure_cookie)
        replaced_nonce = accounts_store.session_nonce(conn, replaced_token) if replaced_token else None
        session_token = accounts_store.create_account_session(conn, account_id=account_id, scope="owner", replace_token=replaced_token, now=now, max_age_seconds=IDP_SESSION_MAX_AGE_SECONDS)
        if preserve_authenticated_at:
            conn.execute("UPDATE auth_sessions SET authenticated_at=? WHERE session_token=?", (preserved_authenticated_at, dbm.hash_session_token(session_token)))
            conn.commit()
        if replaced_nonce is not None:
            # The session of the cookie is gone now, so its IdP record goes also: a late logout token for the old `sid` must not count a session that does not exist.
            auth_db.delete_idp_session(auth_conn, replaced_nonce)
        # The link is the nonce of the new row (a digest of the token, v89), never the token.
        auth_db.record_idp_session(auth_conn, session_nonce=dbm.hash_session_token(session_token), account_id=account_id, provider_id=provider.id, iss=iss, sub=sub, sid=sid, id_token=id_token, expires_at=now + IDP_SESSION_MAX_AGE_SECONDS, now=now)
        return session_token

    def _signup_redirect(auth_conn: sqlite3.Connection, provider: IdpProviderMeta, identity: ExternalIdentity, *, invitation_id: int | None, id_token: str, grant_token: str | None) -> Response:
        """Send a verified identity with no account to the signup form: the signup token goes in the cookie, and the tokens of the IdP sign-in stay on the server until the submit."""
        pending_key = secrets.token_urlsafe(32)
        auth_db.save_pending_signup(auth_conn, pending_key, {"id_token": id_token, "sid": identity.sid, "grant": grant_token}, expires_at=time.time() + SIGNUP_TOKEN_TTL, secret_service=_secret_service())
        signup_token = create_signup_token(
            ctx,
            invitation_id=invitation_id,
            provider_id=provider.id,
            iss=identity.iss,
            sub=identity.sub,
            email=identity.email,
            # A name claim that is not a valid display name (too long, control characters) does not go into the token: the person types a name.
            display_name=identity.display_name if validate_display_name(identity.display_name) is not None else None,
            pending_key=pending_key,
            entry_digest=signup_entry_digest(provider),
        )
        resp = RedirectResponse(SIGNUP_PATH, status_code=303)
        set_signup_cookie(resp, ctx, signup_token)
        return resp

    async def reauth_oidc_start(request: Request) -> Response:
        """Start a step-up through the IdP (completion design Section 12.3): the IdP asks the person to sign in again, and the callback marks the session as authenticated now, or makes a new session when the entry setting `reauth_session` is `new`."""
        principal = request_principal(request)
        account_id = principal.account_id
        # The callback marks the session of the browser cookie, or sets a new session cookie, so only a cookie session can start the flow.
        if principal.channel != "cookie" or account_id is None or principal.scope != "owner":
            return json_error(403, "step_up_requires_session")
        body = await read_json_body(request)
        return_path = reauth_return_path(body.get("return_to"))

        provider_id = request.path_params.get("id", "")
        provider = await asyncio.to_thread(find_provider, ctx, provider_id, include_secrets=True)
        if provider is None or not provider.enabled:
            return not_found()
        if provider.type != "oidc" or provider.reauth_max_age is None or provider.reauth_session is None:
            # GitHub has no `prompt=login`, `max_age`, or `auth_time` (XA11). An `oidc` entry needs its step-up settings (XM4, XM5).
            return json_error(400, "reauth_not_supported")

        entry_issuer = auth_db.issuer_key(provider.issuer or "")

        def _load_link_and_email() -> tuple[bool, str | None]:
            auth_conn = open_auth_db(ctx)
            try:
                linked = any(auth_db.issuer_key(identity.iss) == entry_issuer for identity in auth_db.list_account_identities(auth_conn, account_id=account_id))
                email_rec = auth_db.get_account_email(auth_conn, account_id) if linked else None
                return linked, (email_rec.email if email_rec is not None else None)
            finally:
                auth_conn.close()

        has_link, hint_email = await asyncio.to_thread(_load_link_and_email)
        if not has_link:
            return json_error(409, "identity_not_linked")

        reauth_extra: dict[str, str] = {"prompt": "login", "max_age": str(provider.reauth_max_age)}
        if hint_email:
            reauth_extra["login_hint"] = hint_email

        try:
            auth_url, cookie_key = await _begin_authorization(request, provider, purpose="reauth", account_id=account_id, extra_params=reauth_extra)
        except OidcError as exc:
            log.warning("IdP entry %s: the authorization request of a step-up could not start: %s", provider.id, log_text(exc))
            return json_error(502, "idp_unavailable")

        resp = JSONResponse({"authorization_url": auth_url}, headers={"Cache-Control": "no-store"})
        _set_state_cookie(resp, cookie_key)
        next_cookie_val = _encode_oidc_next_cookie(cookie_key, return_path=return_path)
        if next_cookie_val:
            resp.set_cookie(OIDC_NEXT_COOKIE_NAME, next_cookie_val, max_age=int(OIDC_STATE_TTL), path=OIDC_COOKIE_PATH, httponly=True, samesite="lax", secure=ctx.config.secure_cookie)
        return resp

    async def oidc_callback(request: Request) -> Response:
        def _clear_oidc_cookies(resp: Response) -> Response:
            resp.delete_cookie(OIDC_COOKIE_NAME, path=OIDC_COOKIE_PATH)
            resp.delete_cookie(OIDC_NEXT_COOKIE_NAME, path=OIDC_COOKIE_PATH)
            return resp

        def _fail(status_code: int, code: str, message_key: str, *, next_step: tuple[str, str], detail_key: str | None = None, **json_extra: Any) -> Response:
            return _clear_oidc_cookies(idp_failure(request, status_code, code, message_key, next_step=next_step, detail_key=detail_key, **json_extra))

        provider_id = request.path_params.get("id", "")
        provider = await asyncio.to_thread(find_provider, ctx, provider_id, include_secrets=True)
        if provider is None or not provider.enabled:
            # The 404 that hides which IdP entries exist. A flow that the administrator disabled in its middle leaves no cookie.
            return _clear_oidc_cookies(not_found())

        def _no_offline_grant(next_step: tuple[str, str]) -> Response:
            # XA14: Claire cannot check an account without an offline grant, so it makes none. The page tells the cause for the administrator.
            log.warning("IdP entry %s: the sign-in gave no offline grant (a refresh token with the scope offline_access). Put offline_access into the scopes of the IdP entry and allow offline access for this client in the IdP.", provider.id)
            return _fail(403, "offline_access_required", "auth.idp.error.offline_access", next_step=next_step, detail_key="auth.idp.error.offline_access_detail")

        cookie_key = request.cookies.get(OIDC_COOKIE_NAME)
        raw_next_cookie = request.cookies.get(OIDC_NEXT_COOKIE_NAME)
        query_state = request.query_params.get("state")
        query_code = request.query_params.get("code")
        idp_error = request.query_params.get("error")

        if not cookie_key or not query_state or not (query_code or idp_error):
            return _fail(400, "invalid_callback_parameters", "auth.idp.error.session", next_step=NEXT_LOGIN)

        auth_conn = open_auth_db(ctx)
        try:
            try:
                state_record = auth_db.consume_oidc_state(auth_conn, key=cookie_key, state=query_state)
            except auth_db.OidcStateError as exc:
                log.info("IdP entry %s: callback with a state that is not valid: %s", provider.id, exc)
                return _fail(400, "invalid_oidc_state", "auth.idp.error.session", next_step=NEXT_LOGIN)

            if state_record.provider_id != provider.id:
                return _fail(400, "provider_mismatch", "auth.idp.error.session", next_step=NEXT_LOGIN)

            # The next step of a failure page: the page where the person started this flow. A sign-in keeps its OAuth `tx` or `/device` destination.
            expected_tx, expected_next = _decode_oidc_next_cookie(raw_next_cookie, cookie_key)
            next_step = login_next_step(tx_id=expected_tx, next_path=expected_next)
            reauth_return = REAUTH_RETURN_DEFAULT
            if state_record.purpose == "link":
                next_step = NEXT_SECURITY
            elif state_record.purpose == "reauth":
                if expected_tx or expected_next:
                    next_step = login_next_step(tx_id=expected_tx, next_path=expected_next)
                else:
                    reauth_return = _decode_reauth_return(raw_next_cookie, cookie_key)
                    next_step = (reauth_return, "auth.idp.next.console")
            elif state_record.purpose == "signup" and state_record.invitation_id is not None:
                inv_for_next = auth_db.get_invitation_by_id(auth_conn, state_record.invitation_id)
                if inv_for_next is not None and inv_for_next.code:
                    next_step = invitation_next_step(inv_for_next.code)

            if idp_error:
                # The error text of the IdP goes to the log only (finding XF6).
                log.warning("IdP entry %s returned error=%s description=%s (purpose %s)", provider.id, log_text(idp_error, 200), log_text(request.query_params.get("error_description") or ""), state_record.purpose)
                if idp_error == "access_denied":
                    # The person cancelled at the IdP, or the IdP refused the request: back to the page of the start, with a notice.
                    if _wants_json(request):
                        return _fail(400, "idp_cancelled", "auth.idp.cancelled", next_step=next_step)
                    # A console page shows the result of a step-up from the `reauth` parameter; the other pages read `notice`.
                    cancel_param = "reauth=cancelled" if (state_record.purpose == "reauth" and not expected_tx and not expected_next) else "notice=idp_cancelled"
                    return _clear_oidc_cookies(RedirectResponse(_with_query(next_step[0], cancel_param), status_code=303))
                return _fail(400, "idp_error", "auth.idp.error.idp_error", next_step=next_step)
            if not query_code:
                return _fail(400, "invalid_callback_parameters", "auth.idp.error.session", next_step=next_step)

            redirect_uri = callback_url(request, ctx, provider.id)
            client = get_auth_client(provider)

            # The ID token of this sign-in: the `id_token_hint` of a later RP-initiated logout.
            id_token = ""
            # The grant of this sign-in for the status check at the IdP (XA13): the offline refresh token. None: this sign-in gave no such grant.
            grant_token: str | None = None
            try:
                token_data = await client.exchange_code(
                    code=query_code,
                    redirect_uri=redirect_uri,
                    code_verifier=state_record.code_verifier,
                )
                raw_id_token = token_data.get("id_token")
                if not isinstance(raw_id_token, str) or not raw_id_token:
                    raise OidcVerificationError("Missing id_token in token response")
                identity = await client.verify_id_token(raw_id_token, expected_nonce=state_record.nonce)
                id_token = raw_id_token
                grant_token = idp_status.offline_grant_token(token_data, tuple(provider.scopes))
            except OidcUnsupportedAlgorithmError as exc:
                # Authentik without a signing key signs with HS256 (finding XF8): the page tells the cause.
                log.warning("IdP entry %s: the ID token has the algorithm %s, which Claire does not accept. Select a signing key (RS256 or ES256) in the IdP.", provider.id, log_text(exc.alg, 40))
                return _fail(400, "unsupported_id_token_algorithm", "auth.idp.error.signing_key", next_step=next_step, detail_key="auth.idp.error.signing_key_detail")
            except OidcDiscoveryError as exc:
                log.warning("IdP entry %s: Claire cannot read the discovery document or the keys of the IdP: %s", provider.id, log_text(exc))
                return _fail(502, "idp_unavailable", "auth.idp.error.unavailable", next_step=next_step)
            except OidcError as exc:
                log.warning("IdP entry %s: OIDC authentication failure: %s", provider.id, log_text(exc))
                # The IdP can have new endpoints or keys: the next request reads its discovery document again.
                forget_auth_client(provider.id)
                return _fail(400, "oidc_verification_failed", "auth.idp.error.verification", next_step=next_step)
            except Exception:
                # A malformed answer of the IdP that the token check did not expect: the person still gets a page, and the log has the cause.
                log.exception("IdP entry %s: the token exchange or the ID token check failed with an error that was not expected", provider.id)
                return _fail(400, "oidc_verification_failed", "auth.idp.error.verification", next_step=next_step)

            if state_record.purpose == "link":
                if state_record.account_id is None:
                    return _fail(400, "missing_account_binding", "auth.idp.error.session", next_step=next_step)
                # The account that started the link flow can be suspended or purged before the callback: such an account gets no new link.
                link_conn = open_db(ctx, readonly=True)
                try:
                    link_status = link_conn.execute("SELECT status FROM accounts WHERE id = ?", (state_record.account_id,)).fetchone()
                finally:
                    link_conn.close()
                if link_status is None or link_status[0] != "active":
                    return _fail(403, "account_not_active", "auth.idp.error.account_not_active", next_step=NEXT_LOGIN)

                existing = auth_db.find_account_identity(auth_conn, iss=identity.iss, sub=identity.sub)
                if existing is not None:
                    if existing.account_id != state_record.account_id:
                        return _fail(409, "identity_already_linked", "auth.idp.error.linked_to_other", next_step=next_step)
                    # Already linked to this account
                    return _clear_oidc_cookies(RedirectResponse("/account/security?notice=already_linked", status_code=302))

                try:
                    auth_db.link_account_identity(
                        auth_conn,
                        iss=identity.iss,
                        sub=identity.sub,
                        account_id=state_record.account_id,
                        provider_id=provider.id,
                        created_account=False,
                    )
                except auth_db.IdentityAlreadyLinkedError:
                    return _fail(409, "identity_already_linked", "auth.idp.error.linked_to_other", next_step=next_step)
                auth_db.record_admin_audit(
                    auth_conn,
                    actor_account_id=state_record.account_id,
                    action="identity.link",
                    detail={"iss": identity.iss, "provider": provider.id},
                )
                return _clear_oidc_cookies(RedirectResponse("/account/security?notice=identity_linked", status_code=302))

            elif state_record.purpose == "login":
                existing = auth_db.find_account_identity(auth_conn, iss=identity.iss, sub=identity.sub)
                if existing is None:
                    # Trusted signup (XD1, XA4): on a trusted IdP entry whose claim filter matches, the first sign-in of a person goes to the signup form, with no invitation. Each other unlinked identity needs an invitation.
                    trusted = provider.trusted_signup and provider.allow_signup and signup_claim_matches(provider, identity.claims) and await asyncio.to_thread(_is_network_mode, ctx)
                    if not trusted:
                        if provider.trusted_signup:
                            log.info("IdP entry %s: an unlinked identity did not pass the trusted signup (claim filter %s)", provider.id, provider.signup_claim)
                        return _fail(403, "invite_required", "auth.invite.required", next_step=next_step, detail_key="auth.invite.required_detail", message=t("auth.invite.required"))
                    if provider.type == "oidc" and grant_token is None:
                        return _no_offline_grant(next_step)
                    return _clear_oidc_cookies(_signup_redirect(auth_conn, provider, identity, invitation_id=None, id_token=id_token, grant_token=grant_token))

                if expected_tx:
                    cookie_tx = read_oauth_tx_cookie(request.scope, secure_cookie=ctx.config.secure_cookie)
                    if not cookie_tx or not hmac.compare_digest(cookie_tx, expected_tx):
                        return _fail(403, "invalid_oauth_tx", "auth.login.oauth_tx_invalid", next_step=NEXT_LOGIN)

                conn = open_db(ctx)
                try:
                    store = accounts_store.AccountStore(conn)
                    try:
                        account = store.get(existing.account_id)
                    except Exception:
                        account = None
                    if account is not None and account.status == "suspended" and existing.created_account:
                        # XA16: Claire suspended this account because the IdP refused its grant, and the same identity signs in again with success. That is the proof that the IdP accepts the person again. An account that the administrator suspended has no such mark and stays suspended.
                        suspended_grant = auth_db.get_idp_account_grant(auth_conn, account.id, secret_service=None)
                        if suspended_grant is not None and suspended_grant.suspended_by_idp_at is not None:
                            if provider.type == "oidc" and grant_token is None:
                                # A return without a new grant would be suspended again by the next check.
                                return _no_offline_grant(next_step)
                            if grant_token is not None:
                                # The new grant goes in before the account is active again: the status check must never use the refused grant for an active account.
                                idp_status.store_grant(ctx, auth_conn, account_id=account.id, provider_id=provider.id, iss=identity.iss, sub=identity.sub, token=grant_token)
                            try:
                                account = store.resume(account.id)
                            except accounts_store.AccountStateError:
                                return _fail(403, "account_not_active", "auth.idp.error.account_not_active", next_step=next_step)
                            auth_db.set_idp_grant_suspended(auth_conn, account.id, None)
                            auth_db.record_admin_audit(auth_conn, actor_account_id=account.id, action="account.resume_idp", target_account_id=account.id, detail={"provider": provider.id})
                            log.info("IdP entry %s: account %d returns by a new sign-in after the suspension by the IdP status check", provider.id, account.id)
                    if account is None or account.status != "active":
                        return _fail(403, "account_not_active", "auth.idp.error.account_not_active", next_step=next_step)

                    mode = store.server_mode()
                    redirect_path = account_home_path(mode, account.username)
                    status_code = 302
                    if expected_tx:
                        if not dbm.bind_oauth_pending_request_account(conn, expected_tx, account.id):
                            return _fail(400, "invalid_oauth_tx", "auth.login.oauth_tx_invalid", next_step=NEXT_LOGIN)
                        redirect_path = f"/oauth/authorize?tx={quote(expected_tx, safe='')}"
                        status_code = 303
                    elif expected_next:
                        redirect_path = expected_next
                        status_code = 303

                    auth_db.record_identity_login(auth_conn, iss=identity.iss, sub=identity.sub)
                    if existing.created_account and grant_token is not None:
                        # Each sign-in of an account created through this IdP replaces the stored grant (XA14).
                        idp_status.store_grant(ctx, auth_conn, account_id=account.id, provider_id=provider.id, iss=identity.iss, sub=identity.sub, token=grant_token)
                    replaced_token = cookie_session_token(request, secure_cookie=ctx.config.secure_cookie)
                    replaced_binding = accounts_store.validate_session_binding(conn, replaced_token, scopes=("owner", "write", "readonly"), readonly=True) if replaced_token else None
                    state_created_at = state_record.expires_at - OIDC_STATE_TTL
                    preserve_auth_time = replaced_binding is not None and replaced_binding.account_id == account.id and not _is_fresh_auth_time(identity, state_created_at)
                    session_token = _issue_idp_session(conn, auth_conn, request, account_id=account.id, provider=provider, iss=identity.iss, sub=identity.sub, sid=identity.sid, id_token=id_token, preserve_authenticated_at=preserve_auth_time, preserved_authenticated_at=replaced_binding.authenticated_at if replaced_binding is not None else None)
                finally:
                    conn.close()

                resp = RedirectResponse(redirect_path, status_code=status_code)
                set_session_cookie(resp, ctx, session_token)
                return _clear_oidc_cookies(resp)

            elif state_record.purpose == "reauth":
                # Step-up through the IdP (Section 12.3): the same identity, the same account, and a new authentication at the IdP. The entry setting `reauth_session` tells if the browser session stays (`same`) or the callback makes a new one (`new`, XM5).
                if state_record.account_id is None:
                    return _fail(400, "missing_account_binding", "auth.idp.error.session", next_step=next_step)
                if expected_tx:
                    cookie_tx = read_oauth_tx_cookie(request.scope, secure_cookie=ctx.config.secure_cookie)
                    if not cookie_tx or not hmac.compare_digest(cookie_tx, expected_tx):
                        return _fail(403, "invalid_oauth_tx", "auth.login.oauth_tx_invalid", next_step=NEXT_LOGIN)
                if provider.type != "oidc" or provider.reauth_max_age is None or provider.reauth_session is None:
                    # The step-up settings of the entry went away after the start. No setting is no step-up: the callback does not choose a mode.
                    return _fail(400, "reauth_not_supported", "auth.idp.error.session", next_step=next_step)
                existing = auth_db.find_account_identity(auth_conn, iss=identity.iss, sub=identity.sub)
                if existing is None or existing.account_id != state_record.account_id:
                    return _fail(403, "reauth_identity_mismatch", "auth.idp.error.reauth_identity", next_step=next_step)
                state_created_at = state_record.expires_at - OIDC_STATE_TTL
                # `auth_time` must be a real time between the start of this request and now, with the leeway on the two sides.
                if not _is_fresh_auth_time(identity, state_created_at):
                    log.warning("IdP entry %s: step-up refused: auth_time %r is not after the start of the request. The IdP did not make the person sign in again.", provider.id, identity.auth_time)
                    return _fail(403, "reauth_not_fresh", "auth.idp.error.reauth_not_fresh", next_step=next_step)
                session_token = cookie_session_token(request, secure_cookie=ctx.config.secure_cookie)
                if expected_tx:
                    reauth_target = f"/oauth/authorize?tx={quote(expected_tx, safe='')}"
                elif expected_next:
                    reauth_target = expected_next
                else:
                    reauth_target = _with_query(reauth_return, "reauth=done")
                reauth_resp = RedirectResponse(reauth_target, status_code=303)
                conn = open_db(ctx)
                try:
                    reauth_status = conn.execute("SELECT status FROM accounts WHERE id = ?", (state_record.account_id,)).fetchone()
                    if reauth_status is None or reauth_status[0] != "active":
                        return _fail(403, "account_not_active", "auth.idp.error.account_not_active", next_step=NEXT_LOGIN)
                    if expected_tx:
                        pending = dbm.get_oauth_pending_request(conn, expected_tx)
                        if pending is None or (pending.get("account_id") is not None and int(pending["account_id"]) != state_record.account_id):
                            return _fail(400, "invalid_oauth_tx", "auth.login.oauth_tx_invalid", next_step=NEXT_LOGIN)
                        if pending.get("account_id") is None:
                            dbm.bind_oauth_pending_request_account(conn, expected_tx, state_record.account_id)
                    if provider.reauth_session == "new":
                        # This IdP makes a new IdP session at a re-authentication and sends a logout token for the old one (XM5). Claire applies that token at once, so the session that started the step-up can be gone now. The fresh authentication of the same identity, bound to the account of the state and to the state cookie of this browser, makes a new owner session, as a sign-in does.
                        new_token = _issue_idp_session(conn, auth_conn, request, account_id=state_record.account_id, provider=provider, iss=identity.iss, sub=identity.sub, sid=identity.sid, id_token=id_token)
                        set_session_cookie(reauth_resp, ctx, new_token)
                    else:
                        binding = accounts_store.validate_session_binding(conn, session_token, scopes=("owner",)) if session_token else None
                        if binding is None or binding.account_id != state_record.account_id or session_token is None or not accounts_store.mark_session_authenticated(conn, session_token):
                            return _fail(403, "step_up_requires_session", "auth.idp.error.reauth_session", next_step=NEXT_LOGIN)
                finally:
                    conn.close()
                if existing.created_account and grant_token is not None:
                    idp_status.store_grant(ctx, auth_conn, account_id=state_record.account_id, provider_id=provider.id, iss=identity.iss, sub=identity.sub, token=grant_token)
                return _clear_oidc_cookies(reauth_resp)

            elif state_record.purpose == "signup":
                if state_record.invitation_id is None:
                    return _fail(400, "missing_invitation_binding", "auth.idp.error.session", next_step=NEXT_LOGIN)

                existing = auth_db.find_account_identity(auth_conn, iss=identity.iss, sub=identity.sub)
                if existing is not None:
                    return _fail(409, "identity_already_linked", "auth.idp.error.has_account", next_step=NEXT_LOGIN)

                inv = auth_db.get_invitation_by_id(auth_conn, state_record.invitation_id)
                if inv is None:
                    return _clear_oidc_cookies(not_found())
                if inv.status != "active":
                    return _fail(410, f"invitation_{inv.status}", _invitation_inactive_key(inv.status), next_step=NEXT_LOGIN, reason=inv.status)

                if provider.type == "oidc" and grant_token is None:
                    return _no_offline_grant(next_step)
                return _clear_oidc_cookies(_signup_redirect(auth_conn, provider, identity, invitation_id=state_record.invitation_id, id_token=id_token, grant_token=grant_token))

            else:
                return _fail(400, "unsupported_purpose", "auth.idp.error.session", next_step=NEXT_LOGIN)

        finally:
            auth_conn.close()

    def _signup_invitation(payload: dict[str, Any]):
        """The invitation of a signup token, or None when the token has no invitation or the invitation does not exist."""
        invitation_id = payload.get("invitation_id")
        if invitation_id is None:
            return None
        auth_conn = open_auth_db(ctx)
        try:
            return auth_db.get_invitation_by_id(auth_conn, int(invitation_id))
        finally:
            auth_conn.close()

    def _signup_next_step(inv: Any) -> tuple[str, str]:
        """The next step of a signup failure: the invitation page when the signup has one, else the sign-in page."""
        return invitation_next_step(inv.code) if inv is not None and inv.code else NEXT_LOGIN

    def _signup_token_failure(request: Request, *, wants_json: bool | None = None) -> Response:
        # The token is from this server also after its 10 minutes, so its invitation tells where the person can start again.
        stale = decode_signup_token(ctx, request.cookies.get(SIGNUP_COOKIE_NAME, ""))
        resp = idp_failure(request, 400, "invalid_or_expired_signup_token", "auth.idp.error.session", next_step=_signup_next_step(_signup_invitation(stale) if stale else None), wants_json=wants_json)
        clear_signup_cookie(resp)
        return resp

    def _signup_identity(payload: dict[str, Any]) -> tuple[str, str]:
        """The name of the IdP entry and a label of the identity (email, else the name claim, else the subject) for the form."""
        entry = find_provider(ctx, str(payload.get("provider_id") or ""), include_secrets=False)
        return (entry.display_name if entry is not None else str(payload.get("provider_id") or ""), str(payload.get("email") or payload.get("display_name") or payload.get("sub") or ""))

    async def signup_get(request: Request) -> Response:
        is_net = await asyncio.to_thread(_is_network_mode, ctx)
        if not is_net:
            return not_found()

        payload = verify_signup_token(ctx, request.cookies.get(SIGNUP_COOKIE_NAME, ""))
        if payload is None:
            return await asyncio.to_thread(_signup_token_failure, request)
        if request.method == "HEAD":
            return Response(status_code=200, headers=_SIGNUP_FORM_HEADERS)
        inv = await asyncio.to_thread(_signup_invitation, payload)
        idp_name, identity_label = await asyncio.to_thread(_signup_identity, payload)
        idp_email = _validated_payload_email(payload)
        return _signup_form(
            username="",
            display_name=str(payload.get("display_name") or ""),
            email="",
            show_email_field=(idp_email is None),
            idp_name=idp_name,
            identity_label=identity_label,
            reserved_username=inv.reserved_username if inv is not None else None,
            server=ctx.config.site_name,
        )

    async def signup_post(request: Request) -> Response:
        is_net = await asyncio.to_thread(_is_network_mode, ctx)
        if not is_net:
            return not_found()
        if not same_origin(request):
            return forbidden()

        content_type = request.headers.get("content-type", "")
        is_json_request = "application/json" in content_type.lower()
        wants_json = is_json_request or _wants_json(request)
        if is_json_request:
            try:
                body = await request.json()
            except Exception:
                return json_error(400, "invalid_json_body")
            if not isinstance(body, dict):
                return json_error(400, "invalid_json_body")
        else:
            form = await request.form()
            body = dict(form)

        payload = verify_signup_token(ctx, request.cookies.get(SIGNUP_COOKIE_NAME, ""))
        if payload is None:
            return await asyncio.to_thread(_signup_token_failure, request, wants_json=wants_json)

        raw_username = body.get("username")
        raw_display_name = body.get("display_name")
        raw_form_email = body.get("email")
        username = ("" if raw_username is None else str(raw_username)).strip()
        display_name = ("" if raw_display_name is None else str(raw_display_name)).strip()
        form_email = ("" if raw_form_email is None else str(raw_form_email)).strip()
        idp_email = _validated_payload_email(payload)

        inv = await asyncio.to_thread(_signup_invitation, payload)
        reserved_username = inv.reserved_username if inv is not None else None
        idp_name, identity_label = await asyncio.to_thread(_signup_identity, payload)

        def _form_error(code: str, message: str) -> Response:
            """An error of a form field: a JSON client gets the code; a browser gets the form again with the message and the typed values."""
            if wants_json:
                return json_error(400, code)
            return _signup_form(username=username, display_name=display_name, email=form_email, show_email_field=(idp_email is None), idp_name=idp_name, identity_label=identity_label, reserved_username=reserved_username, message=message, status_code=400, server=ctx.config.site_name)

        def _username_error(reason: str) -> Response:
            return _form_error(f"username_{reason}", t(f"auth.username.{reason}"))

        def _flow_failure(status_code: int, code: str, message_key: str, *, next_step: tuple[str, str], **json_extra: Any) -> Response:
            """A failure that the form cannot repair: the signup token is of no more use."""
            resp = idp_failure(request, status_code, code, message_key, next_step=next_step, wants_json=wants_json, **json_extra)
            clear_signup_cookie(resp)
            return resp

        def _invitation_gone() -> Response:
            # The 404 that hides which invitations exist, as `/invite/{code}` gives it. The token is of no more use.
            resp = not_found()
            clear_signup_cookie(resp)
            return resp

        if payload.get("invitation_id") is not None and inv is None:
            return _invitation_gone()

        def _identity_has_account() -> bool:
            check_conn = open_auth_db(ctx)
            try:
                return auth_db.find_account_identity(check_conn, iss=payload["iss"], sub=payload["sub"]) is not None
            finally:
                check_conn.close()

        # An identity that has an account (a second submit of the same form, for example) gets that answer before each form check.
        if await asyncio.to_thread(_identity_has_account):
            return _flow_failure(409, "identity_already_linked", "auth.idp.error.has_account", next_step=NEXT_LOGIN)

        if validate_display_name(display_name) is None:
            return _form_error("invalid_display_name", t("auth.form.display_name"))
        signup_email: str | None = idp_email
        if signup_email is None and form_email:
            normalize_fn = getattr(auth_db, "normalize_and_validate_email", None)
            if normalize_fn is not None:
                email_err_cls = getattr(auth_db, "EmailValidationError", ValueError)
                try:
                    signup_email = str(normalize_fn(form_email, allow_reserved_invalid=False))
                except Exception as exc:
                    if isinstance(exc, email_err_cls):
                        return _form_error("invalid_email", email_reason_text(getattr(exc, "reason", "invalid_syntax")))
                    raise
        if reserved_username and (not username.isascii() or username.lower() != reserved_username.lower()):
            return _form_error("reserved_username_mismatch", t("auth.invite.reserved", username="@" + reserved_username))

        conn = open_db(ctx)
        try:
            store = accounts_store.AccountStore(conn)
            taken_usernames = {a.username.lower() for a in store.list_accounts() if a.username}
            if store.is_username_retired(username):
                return _username_error("retired")
        finally:
            conn.close()

        if username.isascii() and username.lower() in taken_usernames:
            return _username_error("taken")

        try:
            username = validate_username(username, server_reserved=ctx.server_reserved)
        except UsernameRejected as exc:
            return _username_error(exc.reason)

        entry_id = str(payload["provider_id"])

        def _create_account_and_link() -> int:
            # The account commits in claire.db first, then the link goes into auth.db: no link points to an account ID that claire.db did not keep (XI3, finding XF3).
            if auth_db.find_account_identity(auth_conn, iss=payload["iss"], sub=payload["sub"]) is not None:
                # The usual conflict makes no account. The check after the account commit stays for two signups at the same time.
                raise auth_db.IdentityAlreadyLinkedError("the identity has an account")
            c_conn = open_db(ctx)
            try:
                new_account = accounts_store.create_member_account(c_conn, username=username, display_name=display_name, db_path=ctx.db_file)
                try:
                    auth_db.link_account_identity(auth_conn, iss=payload["iss"], sub=payload["sub"], account_id=new_account.account_id, provider_id=entry_id, created_account=True)
                except BaseException:
                    try:
                        accounts_store.discard_new_member_account(c_conn, new_account)
                    except Exception:
                        # The account stays with no way to sign in. The log names it for the administrator; the first error decides the answer.
                        log.exception("IdP signup: the link of account %d failed and the delete of that new account also failed. The account has no way to sign in: purge it.", new_account.account_id)
                    raise
                return new_account.account_id
            finally:
                c_conn.close()

        with_invitation = payload.get("invitation_id") is not None
        # The IdP entry must permit this signup also at the time of the submit: it is there, it is on, it permits the signup (and, with no invitation, the trusted signup), and its issuer, switches, and claim filter are those of the callback.
        entry_now = await asyncio.to_thread(find_provider, ctx, entry_id, include_secrets=False)
        entry_open = entry_now is not None and entry_now.enabled and entry_now.allow_signup and (with_invitation or entry_now.trusted_signup)
        if not entry_open or entry_now is None or payload.get("entry") != signup_entry_digest(entry_now):
            if with_invitation:
                return _flow_failure(403, "signup_disabled_for_provider", "auth.idp.error.signup_disabled", next_step=_signup_next_step(inv))
            return _flow_failure(403, "invite_required", "auth.invite.required", next_step=NEXT_LOGIN)

        auth_conn = open_auth_db(ctx)
        try:
            # The tokens of the IdP sign-in waited on the server since the callback.
            pending_key = payload.get("pending")
            pending = auth_db.read_pending_signup(auth_conn, pending_key, secret_service=_secret_service()) if isinstance(pending_key, str) else None
            pending_grant = pending.get("grant") if pending else None
            if not (isinstance(pending_grant, str) and pending_grant):
                # XA14: no account without a grant that the status check can use. An `oidc` entry gave no offline grant; for another entry the kept tokens of the sign-in are gone, and the person starts again.
                if entry_now.type == "oidc":
                    return _flow_failure(403, "offline_access_required", "auth.idp.error.offline_access", next_step=_signup_next_step(inv))
                return _flow_failure(400, "invalid_or_expired_signup_token", "auth.idp.error.session", next_step=_signup_next_step(inv))
            try:
                if with_invitation:
                    account_id = auth_db.redeem_invitation_atomic(
                        auth_conn,
                        int(payload["invitation_id"]),
                        method=f"oidc:{entry_id}",
                        account_callback=_create_account_and_link,
                    )
                else:
                    account_id = _create_account_and_link()
                if signup_email is not None:
                    set_email_fn = getattr(auth_db, "set_account_email", None)
                    if set_email_fn is not None:
                        set_email_fn(auth_conn, account_id, signup_email, source="oidc_signup", rauthy_synced=False, allow_example_domains=(idp_email is not None))
                # The audit record has the account ID and the IdP entry, never the USERNAME (rule K4 of `record_admin_audit`). The account exists now: an error of this write must not stop the sign-in of the person.
                try:
                    auth_db.record_admin_audit(auth_conn, actor_account_id=account_id, action="identity.signup", target_account_id=account_id, detail={"provider": entry_id, "invitation": with_invitation})
                except sqlite3.Error:
                    log.exception("IdP signup: the audit record of account %d was not written", account_id)
            except auth_db.IdentityAlreadyLinkedError:
                return _flow_failure(409, "identity_already_linked", "auth.idp.error.has_account", next_step=NEXT_LOGIN)
            except InviteInactiveError as exc:
                return _flow_failure(410, f"invitation_{exc.reason}", _invitation_inactive_key(exc.reason), next_step=NEXT_LOGIN, reason=exc.reason)
            except InviteNotFoundError:
                return _invitation_gone()
            except UsernameRejected as exc:
                return _username_error(exc.reason)
            except sqlite3.IntegrityError as exc:
                if accounts_store.is_username_unique_violation(exc):
                    return _username_error("taken")
                raise
            # The session of the new account is a session from an IdP sign-in.
            if isinstance(pending_key, str):
                auth_db.delete_pending_signup(auth_conn, pending_key)
            pending_sid = pending.get("sid") if pending else None
            pending_id_token = pending.get("id_token") if pending else None
            if isinstance(pending_grant, str) and pending_grant:
                # The grant of the IdP sign-in that made this account: the status check uses it from now (XA13).
                idp_status.store_grant(ctx, auth_conn, account_id=account_id, provider_id=entry_id, iss=payload["iss"], sub=payload["sub"], token=pending_grant)
            session_entry = await asyncio.to_thread(find_provider, ctx, entry_id, include_secrets=False)
            conn = open_db(ctx)
            try:
                if session_entry is None:
                    # The IdP entry went away after the account commit: a session with the same maximum age, and no IdP side.
                    session_token = accounts_store.create_account_session(conn, account_id=account_id, scope="owner", replace_token=cookie_session_token(request, secure_cookie=ctx.config.secure_cookie), max_age_seconds=IDP_SESSION_MAX_AGE_SECONDS)
                else:
                    session_token = _issue_idp_session(conn, auth_conn, request, account_id=account_id, provider=session_entry, iss=payload["iss"], sub=payload["sub"], sid=pending_sid if isinstance(pending_sid, str) else None, id_token=pending_id_token if isinstance(pending_id_token, str) else "")
            finally:
                conn.close()
        finally:
            auth_conn.close()

        redirect_url = f"/@{username}/"
        if wants_json:
            resp: Response = JSONResponse({"ok": True, "account_id": account_id, "username": username, "redirect_url": redirect_url})
        else:
            resp = RedirectResponse(redirect_url, status_code=303)
        resp.headers["Cache-Control"] = "no-store"
        set_session_cookie(resp, ctx, session_token)
        clear_signup_cookie(resp)
        return resp

    async def me_identities_get(request: Request) -> Response:
        principal = request_principal(request)
        if principal.account_id is None:
            return json_error(401, "unauthorized")

        data_dir = ctx.data_dir or ctx.auth_db_file.parent.parent
        auth_conn = open_auth_db(ctx)
        try:
            identities = auth_db.list_account_identities(auth_conn, account_id=principal.account_id)
            managing = auth_db.managing_idp_entry(auth_conn, data_dir, principal.account_id)
        finally:
            auth_conn.close()

        return JSONResponse([
            {
                "provider_id": ident.provider_id,
                "iss": ident.iss,
                "sub": ident.sub,
                "linked_at": ident.linked_at,
                "last_login_at": ident.last_login_at,
                # The origin link of an account that a trusted IdP entry manages (XD4): the person cannot remove it (XA3).
                "managed": _is_managed_link(ident, managing),
            }
            for ident in identities
        ])

    async def me_identities_delete(request: Request) -> Response:
        principal = request_principal(request)
        denied = require_recent_auth(principal)
        if denied is not None:
            return denied
        if principal.account_id is None:
            return json_error(401, "unauthorized")

        provider_id = request.path_params.get("id", "")
        auth_conn = open_auth_db(ctx)
        try:
            identities = auth_db.list_account_identities(auth_conn, account_id=principal.account_id)
            matching = [i for i in identities if i.provider_id == provider_id]
            if not matching:
                return not_found()

            sub_param = request.query_params.get("sub")
            if sub_param:
                target = next((i for i in matching if i.sub == sub_param), None)
                if target is None:
                    return not_found()
            else:
                target = matching[0]

            # An unlink of the origin link would end the IdP control of a managed account and make its password usable again (XA3).
            data_dir = ctx.data_dir or ctx.auth_db_file.parent.parent
            if _is_managed_link(target, auth_db.managing_idp_entry(auth_conn, data_dir, principal.account_id)):
                return json_error(409, "identity_managed_by_idp")
            try:
                removed = auth_db.unlink_account_identity(
                    auth_conn,
                    account_id=principal.account_id,
                    provider_id=target.provider_id,
                    iss=target.iss,
                    sub=target.sub,
                )
            except auth_db.IdentityUnlinkForbiddenError as exc:
                return json_error(400, "cannot_unlink_last_credential", detail=str(exc))
            if removed:
                auth_db.record_admin_audit(auth_conn, actor_account_id=principal.account_id, action="identity.unlink", detail={"iss": target.iss, "provider": target.provider_id})
        finally:
            auth_conn.close()

        return JSONResponse({"ok": True})

    def _delete_sessions(nonces: list[str]) -> None:
        conn = open_db(ctx)
        try:
            accounts_store.delete_sessions_by_nonce(conn, nonces)
        finally:
            conn.close()

    def _admin_entries(request: Request) -> tuple[list[IdpProviderMeta], list[dict[str, Any]], str, list[dict[str, Any]]]:
        """The stored IdP entries, their payloads for the administrator, the public origin, and orphaned issuer summaries."""
        data_dir = ctx.data_dir or ctx.auth_db_file.parent.parent
        entries = auth_db.load_idp_providers(data_dir, include_secrets=False)
        origin = ctx.config.public_origin.rstrip("/") if ctx.config.public_origin else str(request.base_url).rstrip("/")
        auth_conn = open_auth_db(ctx)
        try:
            linked = auth_db.linked_account_ids_by_issuer(auth_conn)
            orphaned_issuers = auth_db.orphaned_issuer_summaries(auth_conn, entries)
        finally:
            auth_conn.close()
        return entries, [idp_entry_payload(entry, origin=origin, linked=linked, entries=entries) for entry in entries], origin, orphaned_issuers

    async def admin_idp_page(request: Request) -> Response:
        principal = request_principal(request)
        if not _is_admin(principal) or principal.account_id is None:
            return not_found()

        raw_theme = request.query_params.get("kb") if "kb" in request.query_params else None
        _entries, providers_payload, _origin, orphaned_issuers = await asyncio.to_thread(_admin_entries, request)
        body_html = _render_admin_idp_section_html()
        return await asyncio.to_thread(
            _render_console_section,
            ctx,
            spec=ADMIN_SPEC_BY_SLUG["idp"],
            principal=principal,
            raw_theme=raw_theme,
            custom_body_html=body_html,
            extra_bootstrap={
                "idp_providers": providers_payload,
                "idp_status_check": await asyncio.to_thread(idp_status.status_report, ctx),
                "idp_orphaned_issuers": orphaned_issuers,
            },
        )

    async def admin_idp_get(request: Request) -> Response:
        principal = request_principal(request)
        if not _is_admin(principal):
            return not_found()
        _entries, payload, _origin, orphaned_issuers = await asyncio.to_thread(_admin_entries, request)
        return JSONResponse({"providers": payload, "status_check": await asyncio.to_thread(idp_status.status_report, ctx), "orphaned_issuers": orphaned_issuers})

    async def admin_idp_put(request: Request) -> Response:
        principal = request_principal(request)
        actor_account_id = principal.account_id
        if not _is_admin(principal) or actor_account_id is None:
            return not_found()
        denied = require_recent_auth(principal)
        if denied is not None:
            return denied
        body = await read_json_body(request)
        items = body.get("providers") if isinstance(body, dict) else None
        if not isinstance(items, list):
            return json_error(400, "invalid_request", detail="Expected {'providers': [...]}")
        confirm_orphans = body.get("confirm_orphans", False)
        if not isinstance(confirm_orphans, bool):
            return json_error(400, "invalid_request", detail="confirm_orphans must be a JSON boolean")
        migrate_issuers = body.get("migrate_issuers", False)
        if not isinstance(migrate_issuers, bool):
            return json_error(400, "invalid_request", detail="migrate_issuers must be a JSON boolean")
        try:
            entries = parse_idp_entries(items, environment=ctx.config.environment)
        except IdpEntryError as exc:
            return json_error(400, exc.code, index=exc.index)

        data_dir = ctx.data_dir or ctx.auth_db_file.parent.parent

        def _check_and_save() -> tuple[str, dict[str, Any]]:
            auth_conn = open_auth_db(ctx)
            try:
                with _IDP_SAVE_LOCK:
                    current = auth_db.load_idp_providers(data_dir, include_secrets=False)
                    linked = auth_db.linked_account_ids_by_issuer(auth_conn)
                    orphans, orphaned_accounts = orphaned_idp_entries(current, entries, linked)
                    issuer_orphans: list[dict[str, Any]] = []
                    remaining_orphans = orphans
                    if migrate_issuers:
                        issuer_orphans = [orphan for orphan in orphans if orphan["change"] == "issuer"]
                        remaining_orphans = [orphan for orphan in orphans if orphan["change"] != "issuer"]
                    if remaining_orphans and not confirm_orphans:
                        if migrate_issuers:
                            remaining_accounts: set[int] = set()
                            current_by_id = {entry.id: entry for entry in current}
                            for orphan in remaining_orphans:
                                old_entry = current_by_id.get(orphan["id"])
                                if old_entry is not None:
                                    remaining_accounts |= linked.get(auth_db.served_issuer(old_entry), set())
                            return "orphans", {"linked_accounts": len(remaining_accounts), "entries": remaining_orphans}
                        return "orphans", {"linked_accounts": orphaned_accounts, "entries": orphans}
                    if issuer_orphans:
                        deduped_orphans: list[dict[str, Any]] = []
                        target_by_old_key: dict[str, str] = {}
                        for orphan in issuer_orphans:
                            old_key = auth_db.issuer_key(orphan["old_issuer"])
                            new_key = auth_db.issuer_key(orphan["new_issuer"])
                            seen_target = target_by_old_key.get(old_key)
                            if seen_target is None:
                                target_by_old_key[old_key] = new_key
                                deduped_orphans.append(orphan)
                            elif seen_target != new_key:
                                return "conflict", {"conflict_count": 1, "entry_id": orphan["id"]}
                        issuer_orphans = deduped_orphans
                    migrated_identities = 0
                    ended_sessions = 0
                    cleared_grants = 0
                    migrated_results: list[auth_db.IdpIssuerMigrationResult] = []
                    pending_nonces: list[str] = []
                    if issuer_orphans:
                        auth_conn.execute("BEGIN IMMEDIATE")
                        try:
                            for orphan in issuer_orphans:
                                try:
                                    result = auth_db.migrate_idp_issuer(
                                        auth_conn,
                                        from_issuer=orphan["old_issuer"],
                                        to_issuer=orphan["new_issuer"],
                                        target_provider_id=orphan["id"],
                                        delete_sessions=pending_nonces.extend,
                                        dry_run=False,
                                    )
                                except auth_db.IdpIssuerMigrationConflictError as exc:
                                    auth_conn.rollback()
                                    return "conflict", {"conflict_count": exc.conflict_count, "entry_id": orphan["id"]}
                                migrated_results.append(result)
                                migrated_identities += result.migrated_identities
                                ended_sessions += result.ended_sessions
                                cleared_grants += result.cleared_grants
                            auth_db.save_idp_providers(data_dir, entries)
                            if pending_nonces:
                                _delete_sessions(list(dict.fromkeys(pending_nonces)))
                            auth_conn.commit()
                        except BaseException:
                            if auth_conn.in_transaction:
                                auth_conn.rollback()
                            raise
                    else:
                        auth_db.save_idp_providers(data_dir, entries)
                    # A stored client secret stays only with the same IdP: an entry that is removed, that is new under an ID, or whose issuer or type changes keeps no secret, so Claire never sends the secret of one IdP to another. The administrator sets the secret again.
                    current_by_id = {entry.id: entry for entry in current}
                    same_idp = [entry.id for entry in entries if entry.id in current_by_id and current_by_id[entry.id].type == entry.type and auth_db.served_issuer(current_by_id[entry.id]) == auth_db.served_issuer(entry)]
                    auth_db.delete_idp_client_secrets_except(auth_conn, same_idp)
                    for entry_id in {entry.id for entry in current} | {entry.id for entry in entries}:
                        forget_auth_client(entry_id)
                    for result in migrated_results:
                        if result.migrated_identities == 0:
                            continue
                        auth_db.record_admin_audit(
                            auth_conn,
                            actor_account_id=actor_account_id,
                            action="idp.issuer_migrate",
                            detail={
                                "provider": result.provider_id,
                                "from_issuer": result.from_issuer,
                                "to_issuer": result.to_issuer,
                                "migrated_identities": result.migrated_identities,
                                "affected_accounts": result.affected_accounts,
                                "cleared_grants": result.cleared_grants,
                                "updated_suspended_grants": result.updated_suspended_grants,
                                "ended_sessions": result.ended_sessions,
                            },
                        )
                    auth_db.record_admin_audit(
                        auth_conn,
                        actor_account_id=actor_account_id,
                        action="idp.update",
                        detail={"count": len(entries), "orphaned": [orphan["id"] for orphan in remaining_orphans]},
                    )
                if migrate_issuers:
                    return "ok", {
                        "ok": True,
                        "count": len(entries),
                        "migrated_identities": migrated_identities,
                        "ended_sessions": ended_sessions,
                        "cleared_grants": cleared_grants,
                    }
                return "ok", {"ok": True, "count": len(entries)}
            finally:
                auth_conn.close()

        outcome, result_payload = await asyncio.to_thread(_check_and_save)
        if outcome == "orphans":
            return json_error(409, "idp_entry_has_links", linked_accounts=result_payload["linked_accounts"], entries=result_payload["entries"])
        if outcome == "conflict":
            return json_error(409, "issuer_migration_conflict", conflict_count=result_payload["conflict_count"], entry_id=result_payload["entry_id"])
        return JSONResponse(result_payload)

    async def admin_idp_migrate_issuer(request: Request) -> Response:
        """Migrate stored identities, suspended grants, and sessions from an orphaned issuer URL to an existing OIDC entry."""
        principal = request_principal(request)
        actor_account_id = principal.account_id
        if not _is_admin(principal) or actor_account_id is None:
            return not_found()
        denied = require_recent_auth(principal)
        if denied is not None:
            return denied
        entry_id = request.path_params.get("id", "")
        initial_target = await asyncio.to_thread(find_provider, ctx, entry_id, include_secrets=False)
        if initial_target is None or initial_target.type != "oidc":
            return not_found()
        body = await read_json_body(request)
        if not isinstance(body, dict):
            return json_error(400, "invalid_request")
        raw_from_issuer = body.get("from_issuer")
        if (
            not isinstance(raw_from_issuer, str)
            or not raw_from_issuer
            or len(raw_from_issuer) > IDP_ISSUER_MAX_LENGTH
            or any(ch.isspace() or ord(ch) < 0x21 or ord(ch) == 0x7F for ch in raw_from_issuer)
        ):
            return json_error(400, "invalid_request", detail="from_issuer must be a non-empty URL string")
        dry_run = body.get("dry_run", False)
        if not isinstance(dry_run, bool):
            return json_error(400, "invalid_request", detail="dry_run must be a JSON boolean")

        data_dir = ctx.data_dir or ctx.auth_db_file.parent.parent
        no_store = {"Cache-Control": "no-store"}

        def _migrate() -> tuple[str, dict[str, Any]]:
            auth_conn = open_auth_db(ctx)
            try:
                with _IDP_SAVE_LOCK:
                    current = auth_db.load_idp_providers(data_dir, include_secrets=False)
                    target = next((entry for entry in current if entry.id == entry_id and entry.type == "oidc"), None)
                    if target is None:
                        return "not_found", {}
                    from_key = auth_db.issuer_key(raw_from_issuer)
                    if not from_key:
                        return "invalid_request", {}
                    if from_key == auth_db.served_issuer(target):
                        return "same_issuer", {}
                    if any(auth_db.served_issuer(entry) == from_key for entry in current):
                        return "issuer_still_configured", {}
                    try:
                        result = auth_db.migrate_idp_issuer(
                            auth_conn,
                            from_issuer=raw_from_issuer,
                            to_issuer=target.issuer,
                            target_provider_id=target.id,
                            delete_sessions=_delete_sessions,
                            dry_run=dry_run,
                        )
                    except auth_db.IdpIssuerMigrationConflictError as exc:
                        return "conflict", {"conflict_count": exc.conflict_count}
                    except ValueError as exc:
                        code = "same_issuer" if str(exc) == "same_issuer" else "invalid_request"
                        return code, {}
                    if result.migrated_identities == 0:
                        return "no_links_for_issuer", {}
                    if not dry_run:
                        auth_db.record_admin_audit(
                            auth_conn,
                            actor_account_id=actor_account_id,
                            action="idp.issuer_migrate",
                            detail={
                                "provider": target.id,
                                "from_issuer": result.from_issuer,
                                "to_issuer": result.to_issuer,
                                "migrated_identities": result.migrated_identities,
                                "affected_accounts": result.affected_accounts,
                                "cleared_grants": result.cleared_grants,
                                "updated_suspended_grants": result.updated_suspended_grants,
                                "ended_sessions": result.ended_sessions,
                            },
                        )
                    return "ok", {
                        "ok": True,
                        "dry_run": result.dry_run,
                        "provider_id": target.id,
                        "from_issuer": result.from_issuer,
                        "to_issuer": result.to_issuer,
                        "migrated_identities": result.migrated_identities,
                        "affected_accounts": result.affected_accounts,
                        "cleared_grants": result.cleared_grants,
                        "updated_suspended_grants": result.updated_suspended_grants,
                        "ended_sessions": result.ended_sessions,
                    }
            finally:
                auth_conn.close()

        outcome, result_payload = await asyncio.to_thread(_migrate)
        if outcome == "not_found":
            return not_found()
        if outcome == "invalid_request":
            return json_error(400, "invalid_request", headers=no_store)
        if outcome == "same_issuer":
            return json_error(400, "same_issuer", headers=no_store)
        if outcome == "issuer_still_configured":
            return json_error(409, "issuer_still_configured", headers=no_store)
        if outcome == "conflict":
            return json_error(409, "issuer_migration_conflict", conflict_count=result_payload["conflict_count"], headers=no_store)
        if outcome == "no_links_for_issuer":
            return json_error(404, "no_links_for_issuer", headers=no_store)
        return JSONResponse(result_payload, status_code=200, headers=no_store)

    async def admin_idp_check(request: Request) -> Response:
        """Check one stored IdP entry against its IdP now: discovery, issuer, endpoints, logout support, signing algorithms, keys (Section 12.2)."""
        principal = request_principal(request)
        if not _is_admin(principal):
            return not_found()
        entry = await asyncio.to_thread(find_provider, ctx, request.path_params.get("id", ""), include_secrets=False)
        if entry is None:
            return not_found()
        return JSONResponse(await check_idp_entry(entry, environment=ctx.config.environment), headers={"Cache-Control": "no-store"})

    async def backchannel_logout(request: Request) -> Response:
        """Back-channel logout from the IdP server (OpenID Connect Back-Channel Logout 1.0; decision XD3, revised XA6). The request has no cookie and no `Origin`: the signed logout token is its proof."""
        from .. import oauth

        no_store = {"Cache-Control": "no-store"}
        if not oauth._check_public_rate_limit("oidc_backchannel_logout", client_ip(request, ctx), 60):
            return JSONResponse({"error": "too_many_requests"}, status_code=429, headers={**no_store, "Retry-After": "60"})

        def _invalid() -> Response:
            return JSONResponse({"error": "invalid_request"}, status_code=400, headers=no_store)

        provider_id = request.path_params.get("id", "")
        provider = await asyncio.to_thread(find_provider, ctx, provider_id, include_secrets=True)
        if provider is None or not provider.enabled or provider.type != "oidc":
            return _invalid()
        try:
            form = await request.form()
        except Exception:
            return _invalid()
        logout_token = form.get("logout_token")
        if not isinstance(logout_token, str) or not logout_token or len(logout_token) > LOGOUT_TOKEN_MAX_LENGTH:
            return _invalid()
        client = get_auth_client(provider)
        try:
            claims = await client.verify_logout_token(logout_token)
        except OidcError as exc:
            # The route is public: a refused token is not a warning of this server.
            log.info("IdP entry %s: logout token refused: %s", provider.id, log_text(exc))
            return _invalid()
        except Exception:
            log.exception("IdP entry %s: the logout token check failed with an error that was not expected", provider.id)
            return _invalid()

        by = "sid" if claims.sid is not None else "sub"

        def _apply() -> dict[int, int] | None:
            """Apply the logout token and write its audit records. Return the number of ended sessions for each account of the logout, or None for a token that was used before."""
            auth_conn = open_auth_db(ctx)
            try:
                link = auth_db.find_account_identity(auth_conn, iss=claims.iss, sub=claims.sub) if claims.sub is not None else None

                def _delete_sessions(nonces: list[str]) -> None:
                    conn = open_db(ctx)
                    try:
                        accounts_store.delete_sessions_by_nonce(conn, nonces)
                    finally:
                        conn.close()

                # Replay check: one `jti` of one issuer acts one time. The record stays as long as the token can pass the time check.
                jti_expires_at = max(claims.exp or 0.0, claims.iat + LOGOUT_TOKEN_IAT_WINDOW + LOGOUT_TOKEN_LEEWAY) + LOGOUT_TOKEN_LEEWAY
                # A logout with `sid` ends the Claire sessions that this IdP session made, and those of the same `sub` with no recorded `sid` (XM11). A logout with no `sid` ends all Claire sessions of this identity and of its linked account that came from a sign-in through this IdP entry. The browser sessions go first, inside the auth.db transaction: a failure leaves the records and the `jti`, so the IdP can send the token again.
                ended = auth_db.apply_logout_token(auth_conn, provider_id=provider.id, iss=auth_db.issuer_key(claims.iss), jti=claims.jti, jti_expires_at=jti_expires_at, sid=claims.sid, sub=claims.sub, linked_account_id=link.account_id if link is not None else None, delete_sessions=_delete_sessions)
                if ended is None:
                    log.info("IdP entry %s: logout token refused: the jti was used before", provider.id)
                    return None
                account_ids = sorted({account_id for _nonce, account_id in ended} | ({link.account_id} if link is not None else set()))
                # A logout is not a removal (revised XA6): the OAuth tokens of the account stay, so `oauth_revoked` is false. When the status check below suspends the account, that is the record `account.suspend_idp` with the trigger `logout_token`.
                sessions = {account_id: sum(1 for _nonce, owner in ended if owner == account_id) for account_id in account_ids}
                for account_id in account_ids:
                    try:
                        auth_db.record_admin_audit(auth_conn, actor_account_id=account_id, action="idp.backchannel_logout", target_account_id=account_id, detail={"provider": provider.id, "by": by, "sessions": sessions[account_id], "oauth_revoked": False})
                    except sqlite3.Error:
                        log.exception("IdP entry %s: the audit record of a back-channel logout was not written", provider.id)
                log.info("IdP entry %s: back-channel logout by %s ended %d session(s)", provider.id, by, len(ended))
                return sessions
            finally:
                auth_conn.close()

        try:
            applied = await asyncio.to_thread(_apply)
        except Exception:
            # OpenID Connect Back-Channel Logout 1.0 Section 2.8: a logout that failed answers 400, and the IdP can send the token again.
            log.exception("IdP entry %s: the back-channel logout failed", provider.id)
            return _invalid()
        if applied is None:
            return _invalid()

        async def _check_accounts() -> None:
            # The logout can be the sign of a removal, so an account created through an IdP gets its status check now (XA13); the check suspends the account when the IdP refuses its grant (XA15). It runs after the answer to the IdP: the IdP does not wait for it, and a failure here changes nothing of the logout.
            await asyncio.sleep(idp_status.IDP_LOGOUT_CHECK_DELAY_SECONDS)
            for account_id in applied:
                try:
                    await idp_status.check_account(ctx, account_id, trigger="logout_token")
                except Exception:
                    log.exception("IdP entry %s: the status check after a back-channel logout failed for account %d", provider.id, account_id)

        return Response(status_code=200, headers=no_store, background=BackgroundTask(_check_accounts))

    IDP_CLIENT_SECRET_MAX_LENGTH = 4096

    async def admin_idp_secret(request: Request) -> Response:
        """Set (`PUT`) or remove (`DELETE`) the client secret of one IdP entry (XD2). The secret is write-only: no answer returns it."""
        principal = request_principal(request)
        actor_account_id = principal.account_id
        if not _is_admin(principal) or actor_account_id is None:
            return not_found()
        denied = require_recent_auth(principal)
        if denied is not None:
            return denied
        entry_id = request.path_params.get("id", "")
        secret: str | None = None
        if request.method == "PUT":
            body = await read_json_body(request)
            raw_secret = body.get("client_secret")
            # A pasted value can have a space or a line break at its ends: they are not part of the secret (the one-time import removes them too).
            secret = raw_secret.strip() if isinstance(raw_secret, str) else None
            if set(body) != {"client_secret"} or not secret or len(secret) > IDP_CLIENT_SECRET_MAX_LENGTH or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in secret):
                return json_error(400, "invalid_client_secret")
        data_dir = ctx.data_dir or ctx.auth_db_file.parent.parent

        def _apply() -> bool | None:
            # The same lock as the save of the entry list: the entry cannot go away between the check and the write.
            with _IDP_SAVE_LOCK:
                if all(entry.id != entry_id for entry in auth_db.load_idp_providers(data_dir, include_secrets=False)):
                    return None
                auth_conn = open_auth_db(ctx)
                try:
                    if secret is not None:
                        auth_db.set_idp_client_secret(auth_conn, entry_id, secret, secret_service=get_secret_service(data_dir / "auth" / "master.key"))
                        changed = True
                    else:
                        changed = auth_db.delete_idp_client_secret(auth_conn, entry_id)
                    if changed:
                        auth_db.record_admin_audit(auth_conn, actor_account_id=actor_account_id, action="idp.secret_set" if secret is not None else "idp.secret_clear", detail={"provider": entry_id})
                    forget_auth_client(entry_id)
                    return changed
                finally:
                    auth_conn.close()

        changed = await asyncio.to_thread(_apply)
        if changed is None:
            return not_found()
        return JSONResponse({"ok": True, "secret_configured": secret is not None}, headers={"Cache-Control": "no-store"})

    return [
        Route("/api/admin/idp/{id}/secret", admin_idp_secret, methods=["PUT", "DELETE"]),
        Route("/api/admin/idp/{id}/check", admin_idp_check, methods=["POST"]),
        Route("/api/admin/idp/{id}/migrate-issuer", admin_idp_migrate_issuer, methods=["POST"]),
        Route("/auth/oidc/{id}/backchannel-logout", backchannel_logout, methods=["POST"]),
        Route("/auth/oidc/{id}/start", oidc_start, methods=["GET"]),
        Route("/auth/oidc/{id}/callback", oidc_callback, methods=["GET"]),
        Route("/api/auth/reauth/oidc/{id}/start", reauth_oidc_start, methods=["POST"]),
        Route("/api/me/identities/oidc/{id}/start", me_link_start, methods=["POST"]),
        Route("/api/me/identities", me_identities_get, methods=["GET"]),
        Route("/api/me/identities/oidc/{id}", me_identities_delete, methods=["DELETE"]),
        Route(SIGNUP_PATH, signup_get, methods=["GET"]),
        Route(SIGNUP_PATH, signup_post, methods=["POST"]),
        Route("/admin/idp", admin_idp_page, methods=["GET"]),
        Route("/api/admin/idp", admin_idp_get, methods=["GET"]),
        Route("/api/admin/idp", admin_idp_put, methods=["PUT"]),
    ]
