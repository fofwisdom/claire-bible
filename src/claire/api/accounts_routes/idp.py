"""External Identity Provider (IdP) authentication and account routes (design §12, §13.3).

This module implements OpenID Connect and GitHub OAuth authentication flows:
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
import re
import secrets
import sqlite3
import threading
import time
from typing import Any
from urllib.parse import quote, urlencode, urlsplit, urlunsplit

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
from ...api.principal import Principal, request_principal
from ...api.security import read_json_body, read_oauth_tx_cookie
from ...store import accounts as accounts_store
from ...store import auth_db
from ...store import db as dbm
from ...store.secrets import get_secret_service
from ..namespace import account_home_path
from ..oidc import (
    LOGOUT_TOKEN_IAT_WINDOW,
    LOGOUT_TOKEN_LEEWAY,
    ExternalIdentity,
    GitHubAdapter,
    IdpProviderMeta,
    OidcClient,
    OidcDiscoveryError,
    OidcError,
    OidcUnsupportedAlgorithmError,
    OidcVerificationError,
    generate_pkce_pair,
)
from ...i18n import t
from .common import (
    SESSION_CHANNELS,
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
    prototype_badge,
    prototype_note,
    render_template,
    t_code,
    require_recent_auth,
    retry_after_seconds,
    same_origin,
    set_session_cookie,
    validate_display_name,
)
from .console_ui import (
    console_card,
    console_field,
    console_kv,
    console_notice,
    console_pill,
    console_result,
    console_table,
    console_toggle_row,
)
from .console import ADMIN_SPEC_BY_SLUG, _render_console_section
from .login import safe_device_next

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
REAUTH_RETURN_PREFIXES = ("/account/", "/admin/", "/settings/", "/moderation/", "/laboratory/", "/support/")
REAUTH_RETURN_DEFAULT = "/account/security"


def reauth_return_path(raw: Any) -> str:
    """The path to which a step-up through the IdP returns: a same-origin path of a console page, with its query. Each other value becomes `/account/security`."""
    value = raw if isinstance(raw, str) else ""
    if not value or len(value) > 512 or any(ord(ch) < 0x21 or ord(ch) == 0x7F for ch in value) or "\\" in value or "|" in value:
        return REAUTH_RETURN_DEFAULT
    parts = urlsplit(value)
    if parts.scheme or parts.netloc or parts.fragment or not value.startswith("/") or value.startswith("//"):
        return REAUTH_RETURN_DEFAULT
    if "/../" in parts.path or parts.path.endswith("/..") or "/./" in parts.path:
        return REAUTH_RETURN_DEFAULT
    if not any(parts.path == prefix.rstrip("/") or parts.path.startswith(prefix) for prefix in REAUTH_RETURN_PREFIXES):
        return REAUTH_RETURN_DEFAULT
    return value


def _decode_reauth_return(raw_value: str | None, cookie_key: str) -> str:
    """The return path of a step-up from the OIDC next cookie, only when its key prefix matches `cookie_key`."""
    prefix = f"{cookie_key}|return:"
    if not isinstance(raw_value, str) or not raw_value.startswith(prefix):
        return REAUTH_RETURN_DEFAULT
    return reauth_return_path(raw_value[len(prefix):])


def _with_query(path: str, param: str) -> str:
    return f"{path}{'&' if '?' in path else '?'}{param}"


def _decode_oidc_next_cookie(raw_value: str | None, cookie_key: str) -> tuple[str | None, str | None]:
    """Decode (tx_id, next_path) from the OIDC next cookie only when its key prefix matches cookie_key."""
    if not isinstance(raw_value, str) or not raw_value.startswith(f"{cookie_key}|"):
        return None, None
    payload = raw_value[len(cookie_key) + 1:]
    if payload.startswith("tx:"):
        tx_val = payload[3:].strip()
        return (tx_val or None), None
    if payload.startswith("next:"):
        return None, safe_device_next(payload[5:]) or None
    return None, safe_device_next(payload) or None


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
    """The sign-in page as a next step. It keeps the OAuth `tx` or the `/device` destination of the flow that failed."""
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
    return (provider.type, provider.display_name, provider.client_id, provider.enabled, provider.allow_signup, provider.issuer, provider.scopes, provider.hosted_domain, provider.tenant_id, secret_hash)


def get_auth_client(provider: IdpProviderMeta) -> OidcClient | GitHubAdapter:
    if provider.type == "github":
        return GitHubAdapter(provider, client_secret=provider.client_secret or "")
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
        if entry_type not in ("oidc", "github"):
            raise IdpEntryError("invalid_idp_type", index)
        display_name = item.get("display_name")
        if validate_display_name(display_name) is None or not display_name.strip():
            raise IdpEntryError("invalid_display_name", index)
        client_id = item.get("client_id")
        if not isinstance(client_id, str) or not client_id or len(client_id) > IDP_CLIENT_ID_MAX_LENGTH:
            raise IdpEntryError("invalid_client_id", index)
        issuer = item.get("issuer")
        if entry_type == "github":
            if issuer not in (None, ""):
                raise IdpEntryError("invalid_issuer", index)
            issuer = ""
        elif not isinstance(issuer, str) or not _valid_issuer(issuer, environment=environment):
            raise IdpEntryError("invalid_issuer", index)
        scopes = item.get("scopes")
        if not isinstance(scopes, list) or any(not isinstance(scope, str) or not scope or any(ch.isspace() for ch in scope) for scope in scopes):
            raise IdpEntryError("invalid_scopes", index)
        if entry_type == "oidc" and "openid" not in scopes:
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
        hosted_domain = item.get("hosted_domain")
        tenant_id = item.get("tenant_id")
        if not (hosted_domain is None or isinstance(hosted_domain, str)) or not (tenant_id is None or isinstance(tenant_id, str)):
            raise IdpEntryError("invalid_request", index)
        entries.append(
            IdpProviderMeta(
                id=entry_id,
                type=entry_type,
                display_name=display_name,
                client_id=client_id,
                enabled=enabled,
                allow_signup=allow_signup,
                issuer=issuer,
                scopes=tuple(scopes),
                hosted_domain=hosted_domain or None,
                tenant_id=tenant_id or None,
                trusted_signup=trusted_signup,
                signup_claim=signup_claim,
                signup_claim_values=tuple(signup_claim_values),
            )
        )
    return entries


def signup_claim_matches(entry: IdpProviderMeta, claims: dict[str, Any]) -> bool:
    """The claim filter of the trusted signup (XA4). No filter accepts every person that the IdP authenticated. With a filter, the ID token claim (a string or a list of strings) must contain one of the accepted values. Claire reads the claim only from the verified ID token."""
    if entry.signup_claim is None:
        return True
    claim = claims.get(entry.signup_claim)
    present = {claim} if isinstance(claim, str) else {value for value in claim if isinstance(value, str)} if isinstance(claim, list) else set()
    return bool(present & set(entry.signup_claim_values))


def idp_entry_payload(entry: IdpProviderMeta, *, origin: str, linked: dict[str, set[int]]) -> dict[str, Any]:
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
        "issuer": entry.issuer,
        "scopes": list(entry.scopes),
        "hosted_domain": entry.hosted_domain,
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
        orphans.append({"id": entry.id, "change": change, "linked_accounts": len(accounts)})
        orphaned_accounts |= accounts
    return orphans, len(orphaned_accounts)


# One save of the IdP entry list at a time in this process: the orphan check and the file write are one step.
_IDP_SAVE_LOCK = threading.Lock()


def _render_admin_idp_cards(providers: list[IdpProviderMeta]) -> str:
    if not providers:
        return console_notice(escape(t("console.admin.idp.cards_empty")))
    cards = []
    for p in providers:
        status_badge = console_pill(t("console.admin.idp.badge.enabled"), tone="ok") if p.enabled else console_pill(t("console.admin.idp.badge.disabled"), tone="danger")
        signup_badge = console_pill(t("console.admin.idp.badge.signup"), tone="ok") if p.allow_signup else console_pill(t("console.admin.idp.badge.no_signup"), tone="neutral")
        secret_badge = console_pill(t("console.admin.idp.badge.secret"), tone="ok") if p.secret_configured else console_pill(t("console.admin.idp.badge.no_secret"), tone="warn")
        kv_html = console_kv(
            [
                (t("console.admin.idp.field.type"), p.type.upper()),
                (t("console.settings.account.display_name"), p.display_name),
                (t("console.admin.idp.field.client_id"), p.client_id),
                {"label": t("console.common.status"), "value_html": f"{status_badge} {signup_badge} {secret_badge}"},
                (t("console.admin.idp.field.issuer"), p.issuer or "-"),
                (t("console.admin.idp.field.scopes"), ", ".join(p.scopes)),
                (t("console.admin.idp.field.hosted_domain"), p.hosted_domain or "-"),
                (t("console.admin.idp.field.tenant"), p.tenant_id or "-"),
            ]
        )
        cards.append(console_card(f"{escape(p.display_name)} ({escape(p.id)})", kv_html, icon="id", aria_label=p.display_name))
    return "".join(cards)


def _render_admin_idp_section_html(providers: list[IdpProviderMeta], public_origin: str) -> str:
    cards = _render_admin_idp_cards(providers)
    trs: list[str] = []
    for p in providers:
        callback = f"{public_origin.rstrip('/')}/auth/oidc/{p.id}/callback"
        trs.append(
            f'<tr data-idp-id="{escape(p.id)}">'
            f'<td><input type="checkbox" switch data-idp-toggle="{escape(p.id)}"{" checked" if p.enabled else ""} aria-label="{escape(t("console.admin.idp.toggle_label", name=p.display_name))}"/></td>'
            f"<td><strong>{escape(p.display_name)}</strong> (<code>{escape(p.id)}</code>)</td>"
            f'<td><span class="pref-mono">{escape(p.issuer or "https://github.com")}</span><br/><span style="color:var(--muted);font-size:11px">{escape(p.type.upper())}</span></td>'
            f'<td><code class="pref-mono">{escape(p.client_id)}</code></td>'
            f'<td><code class="pref-mono" style="white-space:normal">{escape(callback)}</code></td>'
            f'<td><input type="checkbox" switch data-idp-signup="{escape(p.id)}"{" checked" if p.allow_signup else ""} aria-label="{escape(t("console.admin.idp.signup_label", name=p.display_name))}"/></td>'
            f'<td><button type="button" class="pref-btn pref-btn-sm" data-idp-remove="{escape(p.id)}">{escape(t("common.action.delete"))}</button></td>'
            f"</tr>"
        )
    tbody = (
        "".join(trs)
        if trs
        else f'<tr><td colspan="7" style="color:var(--muted);text-align:center;">{escape(t("console.admin.idp.table_empty"))}</td></tr>'
    )

    summary_card = console_card(
        escape(t("console.admin.idp.summary_title")),
        "",
        id="admin-idp-summary",
        icon="shield",
        hint_html=t_code("console.admin.idp.summary_hint", variable="CLAIRE_OIDC_<ID>_CLIENT_SECRET"),
        aria_label=t("console.admin.idp.summary_label"),
    )
    cards_host = f'<div class="console-host" id="admin-idp-cards">{cards}</div>'

    registry_table = console_table(
        [
            t("console.admin.idp.col_use"),
            t("console.settings.account.identities_col_provider"),
            t("console.admin.idp.col_issuer"),
            "client_id",
            t("console.admin.idp.col_redirect"),
            t("console.admin.idp.badge.signup"),
            t("console.common.manage"),
        ],
        tbody,
        tbody_id="pref-idp-tbody",
    )
    add_form = (
        '<form id="pref-idp-add-form" class="pref-idp-form">'
        + console_field(
            t("console.admin.idp.new_id"),
            f'<input id="new-idp-id" name="id" type="text" class="pref-input" placeholder="{escape(t("console.admin.idp.new_id_placeholder"))}" required/>',
            for_id="new-idp-id",
        )
        + console_field(
            t("console.admin.idp.field.type"),
            '<select id="new-idp-type" name="type" class="pref-select"><option value="oidc">OIDC (Google · Keycloak · Entra)</option><option value="github">GitHub OAuth 2.0</option></select>',
            for_id="new-idp-type",
        )
        + console_field(
            t("console.settings.account.display_name"),
            f'<input id="new-idp-name" name="display_name" type="text" class="pref-input" placeholder="{escape(t("console.admin.idp.new_name_placeholder"))}"/>',
            for_id="new-idp-name",
        )
        + console_field(
            "issuer URL",
            '<input id="new-idp-issuer" name="issuer" type="text" class="pref-input" placeholder="https://sso.example.org/realms/claire"/>',
            for_id="new-idp-issuer",
        )
        + console_field(
            "client_id",
            '<input id="new-idp-client" name="client_id" type="text" class="pref-input" placeholder="claire-bible" required/>',
            for_id="new-idp-client",
        )
        + f'<button type="submit" class="pref-btn pref-btn-accent">{escape(t("console.admin.idp.new_submit"))}</button>'
        + "</form>"
    )
    registry_card = console_card(
        t_code("console.admin.idp.registry_title", endpoint="/api/admin/idp"),
        registry_table + add_form + console_result(id="admin-idp-result", attrs={"data-idp-result": True}) + '<pre id="pref-idp-discovery" class="pref-code" hidden></pre>',
        icon="link",
        aria_label=t("console.admin.idp.registry_label"),
    )

    policy_body = (
        prototype_note("admin-idp-login-policy", t("console.admin.idp.policy_note"))
        + '<div class="pref-row"><div class="pref-row-label">'
        + f'<strong>{escape(t("console.admin.idp.policy_mode"))}</strong>'
        + f'<span>{t_code("console.admin.idp.policy_mode_desc", pair="(iss, sub)")}</span>'
        + "</div>"
        + f'<select id="pref-idp-mode" class="pref-select" aria-label="{escape(t("console.admin.idp.policy_mode"))}">'
        + f'<option value="telegram_only">{escape(t("console.admin.idp.policy_mode_local"))}</option>'
        + f'<option value="telegram_and_idp" selected>{escape(t("console.admin.idp.policy_mode_idp"))}</option>'
        + "</select></div>"
        + '<div class="pref-row"><div class="pref-row-label">'
        + f'<strong>{escape(t("console.admin.idp.policy_provisioning"))}</strong>'
        + f'<span>{escape(t("console.admin.idp.policy_provisioning_desc"))}</span>'
        + "</div>"
        + f'<select id="pref-idp-provisioning" class="pref-select" aria-label="{escape(t("console.admin.idp.policy_provisioning_label"))}">'
        + f'<option value="invite" selected>{escape(t("console.admin.idp.policy_provisioning_invite"))}</option>'
        + f'<option value="approval">{escape(t("console.admin.idp.policy_provisioning_approval"))}</option>'
        + f'<option value="auto">{escape(t("console.admin.idp.policy_provisioning_auto"))}</option>'
        + "</select></div>"
        + '<div class="pref-row"><div class="pref-row-label">'
        + f'<label for="pref-idp-domains"><strong>{escape(t("console.admin.idp.policy_domains"))}</strong></label>'
        + f'<span>{t_code("console.admin.idp.policy_domains_desc", claim="hd")}</span>'
        + "</div>"
        + f'<input id="pref-idp-domains" type="text" class="pref-input" style="min-width:260px" value="example.ac.kr, example.org" aria-label="{escape(t("console.admin.idp.policy_domains"))}"/>'
        + "</div>"
        + '<div class="pref-row"><div class="pref-row-label">'
        + f'<label for="pref-idp-verified"><strong>{t_code("console.admin.idp.policy_verified", claim="email_verified=true")}</strong></label>'
        + f'<span>{escape(t("console.admin.idp.policy_verified_desc"))}</span>'
        + "</div>"
        + f'<input id="pref-idp-verified" type="checkbox" switch checked aria-label="{escape(t("console.admin.idp.policy_verified_label"))}"/>'
        + "</div>"
        + console_toggle_row(
            t("console.admin.idp.policy_backchannel"),
            "pref-idp-bcl",
            desc_html=escape(t("console.admin.idp.policy_backchannel_desc")),
            checked=True,
            attrs={"aria-label": "Back-Channel Logout"},
        )
    )
    policy_card = console_card(
        escape(t("console.admin.idp.policy_title")),
        policy_body,
        icon="clipboard",
        badge_html=prototype_badge("admin-idp-login-policy", "prototype"),
        aria_label=t("console.admin.idp.policy_label"),
    )

    sim_body = (
        prototype_note("admin-idp-login-simulator", t("console.admin.idp.sim_note"))
        + f'<p class="hint">{escape(t("console.admin.idp.sim_hint"))}</p>'
        + '<div class="pref-sim">'
        + '<div id="pref-idp-login-preview" class="pref-login"></div>'
        + '<div style="display:flex;flex-direction:column;gap:8px">'
        + console_field(t("console.admin.idp.sim_persona"), '<select id="pref-idp-persona" class="pref-select"></select>', for_id="pref-idp-persona")
        + f'<button type="button" id="btn-idp-sim-run" class="pref-btn pref-btn-accent" style="align-self:flex-start"><span data-icon="play"></span> {escape(t("console.admin.idp.sim_run"))}</button>'
        + '<div id="pref-idp-sim-output" style="display:flex;flex-direction:column;gap:6px"></div>'
        + "</div></div>"
    )
    sim_card = console_card(
        escape(t("console.admin.idp.sim_title")),
        sim_body,
        icon="play",
        badge_html=prototype_badge("admin-idp-login-simulator", "simulation"),
        aria_label=t("console.admin.idp.sim_label"),
    )
    return summary_card + cards_host + registry_card + policy_card + sim_card


async def rp_logout_url(ctx: AccountsContext, session_token: str, *, origin: str) -> str | None:
    """End the IdP side of a Claire logout (RP-initiated logout, XA8). Delete the IdP session record of the browser session and return the end-session URL of its IdP entry, with `id_token_hint`, `post_logout_redirect_uri`, and `client_id`. None when the session did not come from an IdP sign-in, or its IdP entry has no `end_session_endpoint` (GitHub): then the logout is the normal one."""

    def _take() -> auth_db.IdpSessionRecord | None:
        conn = open_db(ctx)
        try:
            nonce = accounts_store.session_nonce(conn, session_token)
        finally:
            conn.close()
        if nonce is None:
            return None
        auth_conn = open_auth_db(ctx)
        try:
            return auth_db.take_idp_session(auth_conn, nonce)
        finally:
            auth_conn.close()

    record = await asyncio.to_thread(_take)
    if record is None:
        return None
    provider = await asyncio.to_thread(find_provider, ctx, record.provider_id, include_secrets=True)
    if provider is None or not provider.enabled or provider.type != "oidc":
        return None
    client = get_auth_client(provider)
    if isinstance(client, GitHubAdapter):
        return None
    try:
        endpoint = await client.get_end_session_endpoint()
    except OidcError as exc:
        log.warning("IdP entry %s: the logout at the IdP did not start (the discovery document is not readable): %s", provider.id, log_text(exc))
        return None
    if endpoint is None:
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


def _signup_form(*, username: str, display_name: str, idp_name: str, identity_label: str, reserved_username: str | None = None, message: str | None = None, status_code: int = 200) -> Response:
    """The form that completes an IdP signup. It names the IdP entry and the identity that the account will get, so a person sees for which identity the form is. With `message`, it shows the error above the fields and keeps the typed values (completion design XI4)."""
    reserved_html = f'<p class="hint" data-signup-reserved>{escape(t("auth.invite.reserved", username="@" + reserved_username))}</p>' if reserved_username else ""
    return render_template(
        "idp_signup.html",
        text={"username": reserved_username or username, "display_name": display_name, "idp": idp_name, "identity": identity_label},
        markup={"errors": error_list([message] if message else []), "username_attrs": " readonly" if reserved_username else " autofocus", "reserved_html": reserved_html},
        status_code=status_code,
        headers=_SIGNUP_FORM_HEADERS,
    )


def routes(ctx: AccountsContext) -> list[Route]:
    def _set_state_cookie(resp: Response, cookie_key: str) -> None:
        resp.set_cookie(OIDC_COOKIE_NAME, cookie_key, max_age=int(OIDC_STATE_TTL), path=OIDC_COOKIE_PATH, httponly=True, samesite="lax", secure=ctx.config.secure_cookie)

    async def _begin_authorization(request: Request, provider: IdpProviderMeta, *, purpose: auth_db.OidcPurpose, invitation_id: int | None = None, account_id: int | None = None, extra_params: dict[str, str] | None = None) -> tuple[str, str]:
        """Build the authorization URL of one IdP flow, then save its state. Return the URL and the key of the state cookie. Raise `OidcError` when the IdP cannot give the authorization endpoint: then no state row stays."""
        verifier, challenge = generate_pkce_pair()
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        cookie_key = secrets.token_urlsafe(32)
        redirect_uri = callback_url(request, ctx, provider.id)
        client = get_auth_client(provider)
        if isinstance(client, GitHubAdapter):
            auth_url = client.create_authorization_url(redirect_uri=redirect_uri, state=state)
        else:
            auth_url = await client.create_authorization_url(redirect_uri=redirect_uri, state=state, nonce=nonce, code_challenge=challenge, extra_params=extra_params)
        auth_conn = open_auth_db(ctx)
        try:
            auth_db.save_oidc_state(auth_conn, key=cookie_key, provider_id=provider.id, state=state, nonce=nonce, code_verifier=verifier, purpose=purpose, invitation_id=invitation_id, account_id=account_id, expires_at=time.time() + OIDC_STATE_TTL)
        finally:
            auth_conn.close()
        return auth_url, cookie_key

    async def oidc_start(request: Request) -> Response:
        provider_id = request.path_params.get("id", "")
        provider = await asyncio.to_thread(find_provider, ctx, provider_id, include_secrets=True)
        if provider is None or not provider.enabled:
            return not_found()

        raw_invite = request.query_params.get("invite")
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
            if not validate_invite_code_syntax(norm_code):
                auth_conn = open_auth_db(ctx)
                try:
                    auth_db.record_invite_failure(auth_conn, ip=ip)
                finally:
                    auth_conn.close()
                return not_found()

            auth_conn = open_auth_db(ctx)
            try:
                decision = auth_db.check_invite_throttle(auth_conn, ip=ip)
                if not decision.allowed:
                    delay = retry_after_seconds(decision.retry_after)
                    return idp_failure(request, 429, "too_many_attempts", "auth.idp.error.throttled", next_step=NEXT_LOGIN, headers={"Retry-After": str(delay)})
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

        tx_param = request.query_params.get("tx", "").strip() if purpose == "login" else ""
        next_path = safe_device_next(request.query_params.get("next")) if (purpose == "login" and not tx_param) else ""
        if tx_param:
            cookie_tx = read_oauth_tx_cookie(request.scope)
            if not cookie_tx or not hmac.compare_digest(cookie_tx, tx_param):
                return idp_failure(request, 400, "invalid_oauth_tx", "auth.login.oauth_tx_invalid", next_step=NEXT_LOGIN)

            def _has_pending_tx() -> bool:
                db_conn = open_db(ctx)
                try:
                    return dbm.get_oauth_pending_request(db_conn, tx_param) is not None
                finally:
                    db_conn.close()

            if not await asyncio.to_thread(_has_pending_tx):
                return idp_failure(request, 400, "invalid_oauth_tx", "auth.login.oauth_tx_invalid", next_step=NEXT_LOGIN)
        if purpose == "login":
            next_step = login_next_step(tx_id=tx_param, next_path=next_path)

        try:
            auth_url, cookie_key = await _begin_authorization(request, provider, purpose=purpose, invitation_id=invitation_id)
        except OidcError as exc:
            log.warning("IdP entry %s: the authorization request could not start: %s", provider.id, log_text(exc))
            return idp_failure(request, 502, "idp_unavailable", "auth.idp.error.unavailable", next_step=next_step)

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

        try:
            auth_url, cookie_key = await _begin_authorization(request, provider, purpose="link", account_id=principal.account_id)
        except OidcError as exc:
            log.warning("IdP entry %s: the authorization request of a link could not start: %s", provider.id, log_text(exc))
            return json_error(502, "idp_unavailable")

        resp = JSONResponse({"authorization_url": auth_url})
        _set_state_cookie(resp, cookie_key)
        return resp

    def _secret_service() -> Any:
        return get_secret_service((ctx.data_dir or ctx.auth_db_file.parent.parent) / "auth" / "master.key")

    def _issue_idp_session(conn: sqlite3.Connection, auth_conn: sqlite3.Connection, request: Request, *, account_id: int, provider: IdpProviderMeta, iss: str, sub: str, sid: str | None, id_token: str) -> str:
        """Make the owner session of a sign-in through an IdP: it has the fixed maximum age of XA5, and auth.db records its IdP side (`idp_sessions`) for the logout in the two directions (XD3)."""
        now = time.time()
        session_token = accounts_store.create_account_session(conn, account_id=account_id, scope="owner", replace_token=cookie_session_token(request), now=now, max_age_seconds=IDP_SESSION_MAX_AGE_SECONDS)
        auth_db.record_idp_session(auth_conn, session_nonce=session_token, account_id=account_id, provider_id=provider.id, iss=iss, sub=sub, sid=sid, id_token=id_token, expires_at=now + IDP_SESSION_MAX_AGE_SECONDS, now=now)
        return session_token

    def _signup_redirect(auth_conn: sqlite3.Connection, provider: IdpProviderMeta, identity: ExternalIdentity, *, invitation_id: int | None, id_token: str) -> Response:
        """Send a verified identity with no account to the signup form: the signup token goes in the cookie, and the tokens of the IdP sign-in stay on the server until the submit."""
        pending_key = secrets.token_urlsafe(32)
        auth_db.save_pending_signup(auth_conn, pending_key, {"id_token": id_token, "sid": identity.sid}, expires_at=time.time() + SIGNUP_TOKEN_TTL, secret_service=_secret_service())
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
        )
        resp = RedirectResponse(SIGNUP_PATH, status_code=303)
        set_signup_cookie(resp, ctx, signup_token)
        return resp

    async def reauth_oidc_start(request: Request) -> Response:
        """Start a step-up through the IdP (completion design Section 12.3): the IdP asks the person to sign in again, and the callback marks the session as authenticated now."""
        principal = request_principal(request)
        account_id = principal.account_id
        if principal.channel not in SESSION_CHANNELS or account_id is None or principal.scope != "owner":
            return json_error(403, "step_up_requires_session")
        body = await read_json_body(request)
        return_path = reauth_return_path(body.get("return_to"))

        provider_id = request.path_params.get("id", "")
        provider = await asyncio.to_thread(find_provider, ctx, provider_id, include_secrets=True)
        if provider is None or not provider.enabled:
            return not_found()
        if provider.type != "oidc":
            # GitHub has no `prompt=login`, `max_age`, or `auth_time` (XA11).
            return json_error(400, "reauth_not_supported")

        entry_issuer = auth_db.issuer_key(provider.issuer or "")

        def _has_link() -> bool:
            auth_conn = open_auth_db(ctx)
            try:
                return any(auth_db.issuer_key(identity.iss) == entry_issuer for identity in auth_db.list_account_identities(auth_conn, account_id=account_id))
            finally:
                auth_conn.close()

        if not await asyncio.to_thread(_has_link):
            return json_error(409, "identity_not_linked")

        try:
            auth_url, cookie_key = await _begin_authorization(request, provider, purpose="reauth", account_id=account_id, extra_params={"prompt": "login", "max_age": "0"})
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
                    cancel_param = "reauth=cancelled" if state_record.purpose == "reauth" else "notice=idp_cancelled"
                    return _clear_oidc_cookies(RedirectResponse(_with_query(next_step[0], cancel_param), status_code=303))
                return _fail(400, "idp_error", "auth.idp.error.idp_error", next_step=next_step)
            if not query_code:
                return _fail(400, "invalid_callback_parameters", "auth.idp.error.session", next_step=next_step)

            redirect_uri = callback_url(request, ctx, provider.id)
            client = get_auth_client(provider)

            # The ID token of this sign-in: the `id_token_hint` of a later RP-initiated logout. GitHub has none.
            id_token = ""
            try:
                if isinstance(client, GitHubAdapter):
                    identity = await client.exchange_code_and_get_identity(code=query_code, redirect_uri=redirect_uri)
                else:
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
            except OidcUnsupportedAlgorithmError as exc:
                # Authentik without a signing key signs with HS256 (finding XF8): the page tells the cause.
                log.warning("IdP entry %s: the ID token has the algorithm %s, which Claire does not accept. Select a signing key (RS256 or ES256) in the IdP.", provider.id, log_text(exc.alg, 40))
                return _fail(400, "unsupported_id_token_algorithm", "auth.idp.error.signing_key", next_step=next_step, detail_key="auth.idp.error.signing_key_detail")
            except OidcDiscoveryError as exc:
                log.warning("IdP entry %s: Claire cannot read the discovery document or the keys of the IdP: %s", provider.id, log_text(exc))
                return _fail(502, "idp_unavailable", "auth.idp.error.unavailable", next_step=next_step)
            except OidcError as exc:
                log.warning("IdP entry %s: OIDC authentication failure: %s", provider.id, log_text(exc))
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
                    return _clear_oidc_cookies(_signup_redirect(auth_conn, provider, identity, invitation_id=None, id_token=id_token))

                if expected_tx:
                    cookie_tx = read_oauth_tx_cookie(request.scope)
                    if not cookie_tx or not hmac.compare_digest(cookie_tx, expected_tx):
                        return _fail(403, "invalid_oauth_tx", "auth.login.oauth_tx_invalid", next_step=NEXT_LOGIN)

                conn = open_db(ctx)
                try:
                    store = accounts_store.AccountStore(conn)
                    try:
                        account = store.get(existing.account_id)
                    except Exception:
                        account = None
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
                    session_token = _issue_idp_session(conn, auth_conn, request, account_id=account.id, provider=provider, iss=identity.iss, sub=identity.sub, sid=identity.sid, id_token=id_token)
                finally:
                    conn.close()

                resp = RedirectResponse(redirect_path, status_code=status_code)
                set_session_cookie(resp, ctx, session_token)
                return _clear_oidc_cookies(resp)

            elif state_record.purpose == "reauth":
                # Step-up through the IdP (Section 12.3): the same identity, the same account, the same browser session, and a new authentication at the IdP.
                if state_record.account_id is None:
                    return _fail(400, "missing_account_binding", "auth.idp.error.session", next_step=next_step)
                existing = auth_db.find_account_identity(auth_conn, iss=identity.iss, sub=identity.sub)
                if existing is None or existing.account_id != state_record.account_id:
                    return _fail(403, "reauth_identity_mismatch", "auth.idp.error.reauth_identity", next_step=next_step)
                state_created_at = state_record.expires_at - OIDC_STATE_TTL
                if identity.auth_time is None or identity.auth_time < state_created_at - REAUTH_AUTH_TIME_LEEWAY:
                    log.warning("IdP entry %s: step-up refused: auth_time %r is not after the start of the request. The IdP did not make the person sign in again.", provider.id, identity.auth_time)
                    return _fail(403, "reauth_not_fresh", "auth.idp.error.reauth_not_fresh", next_step=next_step)
                session_token = cookie_session_token(request)
                conn = open_db(ctx)
                try:
                    binding = accounts_store.validate_session_binding(conn, session_token, scopes=("owner",)) if session_token else None
                    if binding is None or binding.account_id != state_record.account_id or session_token is None or not accounts_store.mark_session_authenticated(conn, session_token):
                        return _fail(403, "step_up_requires_session", "auth.idp.error.reauth_session", next_step=NEXT_LOGIN)
                finally:
                    conn.close()
                return _clear_oidc_cookies(RedirectResponse(_with_query(reauth_return, "reauth=done"), status_code=303))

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

                return _clear_oidc_cookies(_signup_redirect(auth_conn, provider, identity, invitation_id=state_record.invitation_id, id_token=id_token))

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
        return _signup_form(username="", display_name=str(payload.get("display_name") or ""), idp_name=idp_name, identity_label=identity_label, reserved_username=inv.reserved_username if inv is not None else None)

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
        username = ("" if raw_username is None else str(raw_username)).strip()
        display_name = ("" if raw_display_name is None else str(raw_display_name)).strip()

        inv = await asyncio.to_thread(_signup_invitation, payload)
        reserved_username = inv.reserved_username if inv is not None else None
        idp_name, identity_label = await asyncio.to_thread(_signup_identity, payload)

        def _form_error(code: str, message: str) -> Response:
            """An error of a form field: a JSON client gets the code; a browser gets the form again with the message and the typed values."""
            if wants_json:
                return json_error(400, code)
            return _signup_form(username=username, display_name=display_name, idp_name=idp_name, identity_label=identity_label, reserved_username=reserved_username, message=message, status_code=400)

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
        if not with_invitation:
            # The trusted path has no invitation: the IdP entry must still be trusted at the time of the submit.
            entry_now = await asyncio.to_thread(find_provider, ctx, entry_id, include_secrets=False)
            if entry_now is None or not entry_now.enabled or not entry_now.allow_signup or not entry_now.trusted_signup:
                return _flow_failure(403, "invite_required", "auth.invite.required", next_step=NEXT_LOGIN)

        auth_conn = open_auth_db(ctx)
        try:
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
                # The audit record has the account ID and the IdP entry, never the USERNAME (rule K4 of `record_admin_audit`).
                auth_db.record_admin_audit(auth_conn, actor_account_id=account_id, action="identity.signup", target_account_id=account_id, detail={"provider": entry_id, "invitation": with_invitation})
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
            # The session of the new account is a session from an IdP sign-in: the tokens of that sign-in waited on the server since the callback.
            pending_key = payload.get("pending")
            pending = auth_db.read_pending_signup(auth_conn, pending_key, secret_service=_secret_service()) if isinstance(pending_key, str) else None
            if isinstance(pending_key, str):
                auth_db.delete_pending_signup(auth_conn, pending_key)
            pending_sid = pending.get("sid") if pending else None
            pending_id_token = pending.get("id_token") if pending else None
            session_entry = await asyncio.to_thread(find_provider, ctx, entry_id, include_secrets=False)
            conn = open_db(ctx)
            try:
                if session_entry is None:
                    # The IdP entry went away after the account commit: a session with the same maximum age, and no IdP side.
                    session_token = accounts_store.create_account_session(conn, account_id=account_id, scope="owner", replace_token=cookie_session_token(request), max_age_seconds=IDP_SESSION_MAX_AGE_SECONDS)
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

    def _admin_entries(request: Request) -> tuple[list[IdpProviderMeta], list[dict[str, Any]], str]:
        """The stored IdP entries, their payloads for the administrator, and the public origin."""
        data_dir = ctx.data_dir or ctx.auth_db_file.parent.parent
        entries = auth_db.load_idp_providers(data_dir, include_secrets=False)
        origin = ctx.config.public_origin.rstrip("/") if ctx.config.public_origin else str(request.base_url).rstrip("/")
        auth_conn = open_auth_db(ctx)
        try:
            linked = auth_db.linked_account_ids_by_issuer(auth_conn)
        finally:
            auth_conn.close()
        return entries, [idp_entry_payload(entry, origin=origin, linked=linked) for entry in entries], origin

    async def admin_idp_page(request: Request) -> Response:
        principal = request_principal(request)
        if not _is_admin(principal):
            return not_found()
        raw_theme = request.query_params.get("kb") if "kb" in request.query_params else None
        providers, providers_payload, origin = await asyncio.to_thread(_admin_entries, request)
        body_html = _render_admin_idp_section_html(providers, origin)
        return await asyncio.to_thread(
            _render_console_section,
            ctx,
            spec=ADMIN_SPEC_BY_SLUG["idp"],
            principal=principal,
            raw_theme=raw_theme,
            custom_body_html=body_html,
            extra_bootstrap={"idp_providers": providers_payload, "origin": origin},
        )

    async def admin_idp_get(request: Request) -> Response:
        principal = request_principal(request)
        if not _is_admin(principal):
            return not_found()
        _entries, payload, _origin = await asyncio.to_thread(_admin_entries, request)
        return JSONResponse({"providers": payload})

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
        try:
            entries = parse_idp_entries(items, environment=ctx.config.environment)
        except IdpEntryError as exc:
            return json_error(400, exc.code, index=exc.index)

        data_dir = ctx.data_dir or ctx.auth_db_file.parent.parent

        def _check_and_save() -> tuple[list[dict[str, Any]], int] | None:
            auth_conn = open_auth_db(ctx)
            try:
                with _IDP_SAVE_LOCK:
                    current = auth_db.load_idp_providers(data_dir, include_secrets=False)
                    orphans, orphaned_accounts = orphaned_idp_entries(current, entries, auth_db.linked_account_ids_by_issuer(auth_conn))
                    if orphans and not confirm_orphans:
                        return orphans, orphaned_accounts
                    auth_db.save_idp_providers(data_dir, entries)
                    # A removed IdP entry keeps no secret for a later entry with the same ID.
                    auth_db.delete_idp_client_secrets_except(auth_conn, [entry.id for entry in entries])
                    auth_db.record_admin_audit(
                        auth_conn,
                        actor_account_id=actor_account_id,
                        action="idp.update",
                        detail={"count": len(entries), "orphaned": [orphan["id"] for orphan in orphans]},
                    )
                return None
            finally:
                auth_conn.close()

        refused = await asyncio.to_thread(_check_and_save)
        if refused is not None:
            return json_error(409, "idp_entry_has_links", linked_accounts=refused[1], entries=refused[0])
        return JSONResponse({"ok": True, "count": len(entries)})

    async def backchannel_logout(request: Request) -> Response:
        """Back-channel logout from the IdP server (OpenID Connect Back-Channel Logout 1.0; decision XD3, revised XA6). The request has no cookie and no `Origin`: the signed logout token is its proof."""
        no_store = {"Cache-Control": "no-store"}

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
        if isinstance(client, GitHubAdapter):
            return _invalid()
        try:
            claims = await client.verify_logout_token(logout_token)
        except OidcError as exc:
            log.warning("IdP entry %s: logout token refused: %s", provider.id, log_text(exc))
            return _invalid()
        except Exception:
            log.exception("IdP entry %s: the logout token check failed with an error that was not expected", provider.id)
            return _invalid()

        def _apply() -> bool:
            auth_conn = open_auth_db(ctx)
            try:
                # Replay check: one `jti` of one issuer acts one time. The record stays as long as the token can pass the time check.
                jti_expires_at = max(claims.exp or 0.0, claims.iat + LOGOUT_TOKEN_IAT_WINDOW + LOGOUT_TOKEN_LEEWAY) + LOGOUT_TOKEN_LEEWAY
                if not auth_db.register_logout_jti(auth_conn, iss=auth_db.issuer_key(claims.iss), jti=claims.jti, expires_at=jti_expires_at):
                    log.warning("IdP entry %s: logout token refused: the jti was used before", provider.id)
                    return False
                link = auth_db.find_account_identity(auth_conn, iss=claims.iss, sub=claims.sub) if claims.sub is not None else None
                if claims.sid is not None:
                    # A logout of one IdP session: the Claire sessions that this IdP session made.
                    by = "sid"
                    taken = auth_db.take_idp_session_nonces(auth_conn, provider_id=provider.id, sid=claims.sid)
                elif link is not None:
                    # A logout with no session ID: all Claire sessions of the linked account that came from a sign-in through this IdP entry.
                    by = "sub"
                    taken = auth_db.take_idp_session_nonces(auth_conn, provider_id=provider.id, account_id=link.account_id)
                else:
                    by = "sub"
                    taken = []
                deleted = 0
                if taken:
                    conn = open_db(ctx)
                    try:
                        deleted = accounts_store.delete_sessions_by_nonce(conn, [nonce for nonce, _account_id in taken])
                    finally:
                        conn.close()
                account_ids = sorted({account_id for _nonce, account_id in taken} | ({link.account_id} if link is not None else set()))
                # A logout is not a removal (revised XA6): the OAuth tokens of the account stay. The status check at the IdP (XA13) stops an account that the IdP removed.
                for account_id in account_ids:
                    auth_db.record_admin_audit(auth_conn, actor_account_id=account_id, action="idp.backchannel_logout", target_account_id=account_id, detail={"provider": provider.id, "by": by, "sessions": sum(1 for _nonce, owner in taken if owner == account_id), "oauth_revoked": False})
                log.info("IdP entry %s: back-channel logout by %s ended %d session(s)", provider.id, by, deleted)
                return True
            finally:
                auth_conn.close()

        if not await asyncio.to_thread(_apply):
            return _invalid()
        return Response(status_code=200, headers=no_store)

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
            secret = body.get("client_secret")
            if set(body) != {"client_secret"} or not isinstance(secret, str) or not secret.strip() or len(secret) > IDP_CLIENT_SECRET_MAX_LENGTH or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in secret):
                return json_error(400, "invalid_client_secret")
        data_dir = ctx.data_dir or ctx.auth_db_file.parent.parent

        def _apply() -> bool | None:
            if all(entry.id != entry_id for entry in auth_db.load_idp_providers(data_dir, include_secrets=False)):
                return None
            auth_conn = open_auth_db(ctx)
            try:
                if secret is not None:
                    auth_db.set_idp_client_secret(auth_conn, entry_id, secret, secret_service=get_secret_service(data_dir / "auth" / "master.key"))
                    changed = True
                else:
                    changed = auth_db.delete_idp_client_secret(auth_conn, entry_id)
                auth_db.record_admin_audit(auth_conn, actor_account_id=actor_account_id, action="idp.secret_set" if secret is not None else "idp.secret_clear", detail={"provider": entry_id})
                return changed
            finally:
                auth_conn.close()

        changed = await asyncio.to_thread(_apply)
        if changed is None:
            return not_found()
        return JSONResponse({"ok": True, "secret_configured": secret is not None}, headers={"Cache-Control": "no-store"})

    return [
        Route("/api/admin/idp/{id}/secret", admin_idp_secret, methods=["PUT", "DELETE"]),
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
