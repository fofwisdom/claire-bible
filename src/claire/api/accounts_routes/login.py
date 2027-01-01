"""로컬 로그인 ``/login``, 로그아웃 ``/logout``, 단계 인증 ``/api/auth/reauth`` (설계 §8.5).

``/login``·``/logout``은 공개 라우트다(미들웨어가 자격증명을 검증하지 않는다). 로그인 CSRF와 강제 로그아웃을 막기 위해 핸들러가 동일 origin만 받는다(`common.same_origin`).

로그인 실패 응답은 계정 유무, 상태(정지, ``setup_required``), 비밀번호 행 유무를 구분하지 않는다. 계정이 없거나 active가 아니면 ``verify_password(None)``으로 같은 비용의 더미 계산을 한다.
"""

from __future__ import annotations

import asyncio
import hmac
import time
from dataclasses import dataclass
from typing import Literal
from urllib.parse import parse_qs, quote, urlsplit

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ...accounts.username_policy import UsernameRejected, normalize_username
from ...i18n import t
from ...store import accounts as accounts_store
from ...store import auth_db
from ...store import db as dbm
from ..namespace import account_home_path
from ..principal import request_principal
from ..security import DEFAULT_SITE_NAME, clear_oauth_tx_cookie, read_json_body, read_oauth_tx_cookie, set_oauth_tx_cookie
from .common import (
    SESSION_CHANNELS,
    AccountsContext,
    clear_session_cookie,
    client_ip,
    cookie_session_token,
    error_list,
    escape,
    forbidden,
    json_error,
    oauth_approval_needs_step_up,
    open_auth_db,
    open_db,
    render_template,
    request_session_token,
    retry_after_seconds,
    same_origin,
    session_binding_has_recent_auth,
    set_session_cookie,
)

LOGIN_PATH = "/login"
LOGOUT_PATH = "/logout"
REAUTH_PATH = "/api/auth/reauth"

# 실패 제한 키에 넣을 USERNAME 원문 길이 상한. 규칙을 벗어난 입력도 같은 방식으로 센다.
_THROTTLE_NAME_MAX = 64
# Catalog keys of the login messages (I18N design Section 4.2).
LOGIN_FAILED_KEY = "auth.login.failed"
# `GET /login?notice=<name>` shows the text of a name in this list only (external IdP completion design XI4). Another value shows nothing.
# `reauth_required`: the consent page of an OAuth client or the device page sent the browser here because the approval needs a recent sign-in (security review AUTH-2).
LOGIN_NOTICE_KEYS = {"idp_cancelled": "auth.idp.cancelled", "reauth_required": "auth.login.reauth_required"}
LOGIN_THROTTLED_KEY = "auth.login.throttled"
LOGIN_MANAGED_KEY = "auth.login.managed_by_idp"


@dataclass(frozen=True, slots=True)
class LoginOutcome:
    kind: Literal["ok", "failed", "throttled", "managed"]
    session_token: str | None = None
    retry_after: float | None = None
    redirect_path: str = "/"
    account_id: int | None = None
    # For `managed`: the display name of the IdP entry through which the account signs in (XD4).
    idp_name: str | None = None


def throttle_name(raw: str) -> str:
    """실패 제한 키의 USERNAME 부분. 정규화가 거부한 입력도 계정이 없는 이름과 똑같이 센다."""
    try:
        return normalize_username(raw)
    except UsernameRejected:
        return raw[:_THROTTLE_NAME_MAX]


def perform_login(
    ctx: AccountsContext,
    *,
    raw_username: str,
    password: str,
    ip: str,
    replace_token: str | None,
) -> LoginOutcome:
    """§8.5 순서: 정규화 → 실패 제한 확인과 시도 기록(한 트랜잭션) → 계정 조회 → 상태 → 비밀번호 → 성공이면 기록 정리 → 세션 발급."""
    try:
        username: str | None = normalize_username(raw_username)
    except UsernameRejected:
        username = None
    key_name = username if username is not None else throttle_name(raw_username)

    auth = open_auth_db(ctx)
    try:
        # 확인과 기록을 검증 전에 원자적으로 한다. 이 시도는 실패로 미리 세고, 성공하면 되돌린다.
        decision = auth_db.begin_login_attempt(auth, username=key_name, ip=ip)
        if not decision.allowed:
            # 거부한 시도는 실패로 세지 않는다.
            return LoginOutcome("throttled", retry_after=decision.retry_after)

        conn = open_db(ctx)
        try:
            account = None
            if username is not None:
                account = accounts_store.AccountStore(conn).find_by_username(username)
            candidate = account.id if account is not None and account.status == "active" else None
            # 계정이 없거나 active가 아니면 None으로 같은 비용의 더미 계산을 한다.
            ok = auth_db.verify_password(auth, candidate, password)
            if not ok or candidate is None:
                return LoginOutcome("failed")
            auth_db.settle_login_success(auth, username=key_name, ip=ip, prior_retry_after=decision.prior_retry_after)
            # XD4: an account that came from a trusted IdP signs in through that IdP only. The text comes only after the correct password, so a wrong password tells nothing about the account.
            managing = auth_db.managing_idp_entry(auth, ctx.data_dir or ctx.auth_db_file.parent.parent, candidate)
            if managing is not None:
                return LoginOutcome("managed", idp_name=managing.display_name)
            # 세션 고정 방지: 브라우저가 보낸 기존 세션은 지우고 새로 발급한다.
            token = accounts_store.create_account_session(
                conn, account_id=candidate, scope="owner", replace_token=replace_token
            )
            mode = accounts_store.AccountStore(conn).server_mode()
            redirect_path = account_home_path(mode, account.username if account is not None else None)
        finally:
            conn.close()
    finally:
        auth.close()
    return LoginOutcome("ok", session_token=token, redirect_path=redirect_path, account_id=candidate)


def _enabled_idp_links_html(ctx: AccountsContext, *, tx_id: str = "", next_path: str = "", reauth: bool = False) -> str:
    """Render zero-JS sign-in links for enabled external identity providers while keeping tx, device next, or step-up state."""
    data_dir = ctx.data_dir or ctx.auth_db_file.parent.parent
    providers = [p for p in auth_db.load_idp_providers(data_dir, include_secrets=False) if p.enabled]
    if reauth:
        providers = [p for p in providers if p.type == "oidc" and p.reauth_max_age is not None and p.reauth_session is not None]
    if not providers:
        return ""
    params: list[str] = []
    if tx_id:
        params.append(f"tx={quote(tx_id, safe='')}")
    elif next_path:
        params.append(f"next={quote(next_path, safe='')}")
    if reauth:
        params.append("reauth=1")
    suffix = f"?{'&'.join(params)}" if params else ""
    links = "".join(
        f'<a class="idp-btn" href="/auth/oidc/{quote(p.id, safe="")}/start{suffix}">{escape(t("console.js.admin.idp.continue_with", name=p.display_name))}</a>'
        for p in providers
    )
    return f'<div class="card idp-links">{links}</div>'


def _local_login_form_html(*, username: str, tx_id: str = "", next_path: str = "", notice: str = "", reauth: bool = False) -> str:
    hidden_parts: list[str] = []
    if tx_id:
        hidden_parts.append(f'<input type="hidden" name="tx" value="{escape(tx_id)}">')
    if next_path:
        hidden_parts.append(f'<input type="hidden" name="next" value="{escape(next_path)}">')
    if reauth or notice == "reauth_required":
        hidden_parts.append('<input type="hidden" name="notice" value="reauth_required">')
    hidden_html = "".join(hidden_parts)
    return (
        '<form class="card" method="post" action="/login" autocomplete="on">'
        f"{hidden_html}"
        f'<label for="username">{escape(t("auth.field.username"))}</label>'
        f'<input id="username" name="username" type="text" value="{escape(username)}" required maxlength="64" autocomplete="username" autocorrect="off" autocapitalize="none" spellcheck="false">'
        f'<label for="password">{escape(t("auth.field.password"))}</label>'
        '<input id="password" name="password" type="password" required autocomplete="current-password">'
        f'<button type="submit">{escape(t("auth.login.submit"))}</button>'
        "</form>"
    )


def _login_page(
    *,
    username: str = "",
    message: str | None = None,
    status_code: int = 200,
    headers: dict[str, str] | None = None,
    tx_id: str = "",
    oauth_client_name: str = "",
    next_path: str = "",
    idp_links_html: str = "",
    notice: str = "",
    server: str = DEFAULT_SITE_NAME,
    reauth: bool = False,
) -> Response:
    banner_html = ""
    notice_key = LOGIN_NOTICE_KEYS.get(notice)
    if notice_key:
        banner_html = f'<p class="notice" role="status" data-login-notice="{escape(notice)}">{escape(t(notice_key))}</p>'
    if oauth_client_name:
        banner_html += f'<p class="notice" role="status">{escape(t("auth.login.oauth_banner", client=oauth_client_name))}</p>'
    local_form = _local_login_form_html(username=username, tx_id=tx_id, next_path=next_path, notice=notice, reauth=reauth)
    return render_template(
        "login.html",
        text={"server": server},
        markup={"errors": error_list([message] if message else []), "login_notice_banner": banner_html, "local_login_form": local_form, "idp_links": idp_links_html},
        status_code=status_code,
        headers=headers,
    )


@dataclass(frozen=True, slots=True)
class ReauthOutcome:
    kind: Literal["ok", "failed", "throttled", "no_password", "no_session", "managed"]
    authenticated_at: float | None = None
    retry_after: float | None = None


def perform_reauth(
    ctx: AccountsContext, *, account_id: int, token: str, password: str, ip: str
) -> ReauthOutcome:
    """세션 주인의 비밀번호를 다시 확인하고 ``authenticated_at``을 갱신한다. 로그인과 같은 실패 제한을 쓴다."""
    conn = open_db(ctx)
    auth = open_auth_db(ctx)
    try:
        account = accounts_store.AccountStore(conn).get(account_id)
        key_name = account.username.lower() if account.username is not None else f"#account:{account.id}"
        if auth_db.managing_idp_entry(auth, ctx.data_dir or ctx.auth_db_file.parent.parent, account_id) is not None:
            # XD4: the password of an account that a trusted IdP entry manages is not usable. The step-up goes through the IdP.
            return ReauthOutcome("managed")
        if not auth_db.has_password(auth, account_id):
            # 검증할 것이 없으므로 시도로 세지 않는다. 세션 주인 자신의 계정이라 숨길 것도 없다.
            return ReauthOutcome("no_password")
        decision = auth_db.begin_login_attempt(auth, username=key_name, ip=ip)
        if not decision.allowed:
            return ReauthOutcome("throttled", retry_after=decision.retry_after)
        if not auth_db.verify_password(auth, account_id, password):
            return ReauthOutcome("failed")
        auth_db.settle_login_success(auth, username=key_name, ip=ip, prior_retry_after=decision.prior_retry_after)
        now = time.time()
        if not accounts_store.mark_session_authenticated(conn, token, now=now):
            return ReauthOutcome("no_session")
        return ReauthOutcome("ok", authenticated_at=now)
    finally:
        auth.close()
        conn.close()


def safe_device_next(raw_next: str | None) -> str:
    """Validate optional /device post-login redirect target."""
    val = str(raw_next or "").strip()
    if not val or len(val) > 512:
        return ""
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in val):
        return ""
    parsed = urlsplit(val)
    if parsed.scheme or parsed.netloc or parsed.path != "/device":
        return ""
    return val


def _resolve_oauth_client_name(ctx: AccountsContext, request: Request, tx: str) -> str:
    """Resolve active OAuth client label only when tx matches the browser oauth_tx cookie."""
    if not tx:
        return ""
    cookie_tx = read_oauth_tx_cookie(request.scope, secure_cookie=ctx.config.secure_cookie)
    if not cookie_tx or not hmac.compare_digest(cookie_tx, tx):
        return ""
    conn = open_db(ctx)
    try:
        pending = dbm.get_oauth_pending_request(conn, tx)
    finally:
        conn.close()
    if pending is None:
        return ""
    return str(pending.get("client_name") or pending.get("client_id") or "")


def _url_origin(raw_url: str) -> str | None:
    try:
        parts = urlsplit(raw_url.strip())
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        return None
    if parts.username is not None or parts.password is not None:
        return None
    if parts.hostname is None:
        return None
    if port is not None and port < 1:
        return None
    host = parts.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    default_port = 80 if scheme == "http" else 443
    if port is None or port == default_port:
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


def _expected_origin(request: Request, ctx: AccountsContext) -> str:
    raw = ctx.config.public_origin.rstrip("/") if ctx.config.public_origin else str(request.base_url).rstrip("/")
    return _url_origin(raw) or raw.lower()


def _can_adopt_oauth_tx(request: Request, ctx: AccountsContext) -> bool:
    """Allow adopting an unbound pending OAuth transaction only on a direct or same-origin top-level GET document navigation."""
    if request.method != "GET":
        return False
    expected = _expected_origin(request, ctx)
    raw_origin = request.headers.get("origin")
    if raw_origin is not None:
        origin_val = raw_origin.strip()
        if origin_val.lower() == "null" or _url_origin(origin_val) != expected:
            return False
    raw_site = request.headers.get("sec-fetch-site")
    if raw_site is not None and raw_site.strip().lower() not in ("none", "same-origin"):
        return False
    raw_mode = request.headers.get("sec-fetch-mode")
    if raw_mode is not None and raw_mode.strip().lower() != "navigate":
        return False
    raw_dest = request.headers.get("sec-fetch-dest")
    if raw_dest is not None and raw_dest.strip().lower() != "document":
        return False
    if raw_site is None:
        raw_referer = request.headers.get("referer")
        if raw_referer is not None and raw_referer.strip() and _url_origin(raw_referer) != expected:
            return False
    return True


def _load_login_state(
    ctx: AccountsContext,
    tx: str,
    session_token: str | None,
    *,
    device_user_code: str = "",
) -> tuple[dict | None, accounts_store.Account | None, accounts_store.CredentialBinding | None, dict | None]:
    """Load an active pending OAuth transaction or device code and resolve the active cookie session account in one DB connection."""
    conn = open_db(ctx, readonly=True)
    try:
        pending = dbm.get_oauth_pending_request(conn, tx) if tx else None
        device_record = dbm.get_oauth_device_code_by_user_code(conn, device_user_code) if device_user_code else None
        authed_acc: accounts_store.Account | None = None
        binding: accounts_store.CredentialBinding | None = None
        if session_token:
            cand_binding = accounts_store.validate_session_binding(conn, session_token, readonly=True)
            if cand_binding is not None:
                try:
                    cand_acc = accounts_store.AccountStore(conn).get(cand_binding.account_id)
                except accounts_store.AccountNotFound:
                    cand_acc = None
                if cand_acc is not None and cand_acc.status in accounts_store.CREDENTIAL_ACCEPTING_STATUSES:
                    authed_acc = cand_acc
                    binding = cand_binding
        return pending, authed_acc, binding, device_record
    finally:
        conn.close()


def routes(ctx: AccountsContext) -> list[Route]:
    async def login_get(request: Request) -> Response:
        tx = (request.query_params.get("tx") or request.query_params.get("oauth_tx") or "").strip()
        next_path = safe_device_next(request.query_params.get("next"))
        notice = request.query_params.get("notice", "")
        session_token = cookie_session_token(request, secure_cookie=ctx.config.secure_cookie)
        if not tx:
            effective_notice = notice
            is_reauth = False
            if next_path:
                user_codes = parse_qs(urlsplit(next_path).query).get("user_code") or []
                device_user_code = user_codes[0] if user_codes else ""
                _pending, authed_acc, binding, device_record = await asyncio.to_thread(
                    _load_login_state, ctx, "", session_token, device_user_code=device_user_code
                )
                device_needs_step_up = (
                    ("write" in str(device_record.get("scope") or "").split())
                    if device_record is not None
                    else (notice == "reauth_required" and not device_user_code)
                )
                if authed_acc is not None and binding is not None:
                    if not device_needs_step_up or session_binding_has_recent_auth(binding):
                        return Response(status_code=303, headers={"Location": next_path, "Referrer-Policy": "same-origin", "Cache-Control": "no-store"})
                    is_reauth = True
                    effective_notice = "idp_cancelled" if notice == "idp_cancelled" else "reauth_required"
                else:
                    effective_notice = "idp_cancelled" if notice == "idp_cancelled" else ""
            idp_html = await asyncio.to_thread(_enabled_idp_links_html, ctx, next_path=next_path, reauth=is_reauth)
            return _login_page(next_path=next_path, idp_links_html=idp_html, notice=effective_notice, server=ctx.config.site_name, reauth=is_reauth)

        cookie_tx = read_oauth_tx_cookie(request.scope, secure_cookie=ctx.config.secure_cookie)
        cookie_matches = bool(cookie_tx and hmac.compare_digest(cookie_tx, tx))
        pending, authed_acc, binding, _device = await asyncio.to_thread(_load_login_state, ctx, tx, session_token)
        if pending is None:
            idp_html = await asyncio.to_thread(_enabled_idp_links_html, ctx)
            return _login_page(message=t("auth.login.oauth_tx_invalid"), status_code=400, idp_links_html=idp_html, server=ctx.config.site_name)

        pending_account_id = pending.get("account_id")
        if pending_account_id is not None:
            if not cookie_matches or (authed_acc is not None and int(pending_account_id) != int(authed_acc.id)):
                idp_html = await asyncio.to_thread(_enabled_idp_links_html, ctx)
                return _login_page(message=t("auth.login.oauth_tx_invalid"), status_code=400, idp_links_html=idp_html, server=ctx.config.site_name)
        elif not cookie_matches:
            if not _can_adopt_oauth_tx(request, ctx):
                idp_html = await asyncio.to_thread(_enabled_idp_links_html, ctx)
                return _login_page(message=t("auth.login.oauth_tx_invalid"), status_code=400, idp_links_html=idp_html, server=ctx.config.site_name)

        origin = ctx.config.public_origin.rstrip("/") if ctx.config.public_origin else str(request.base_url).rstrip("/")
        needs_step_up = oauth_approval_needs_step_up(pending.get("resource"), pending.get("scope"), origin=origin)
        if authed_acc is not None and binding is not None:
            if not needs_step_up or session_binding_has_recent_auth(binding):
                resp = Response(
                    status_code=303,
                    headers={"Location": f"/oauth/authorize?tx={quote(tx, safe='')}", "Referrer-Policy": "same-origin", "Cache-Control": "no-store"},
                )
                if not cookie_matches:
                    set_oauth_tx_cookie(resp, ctx.config, tx)
                return resp
            is_reauth = True
            effective_notice = "idp_cancelled" if notice == "idp_cancelled" else "reauth_required"
        else:
            is_reauth = False
            effective_notice = "idp_cancelled" if notice == "idp_cancelled" else ""

        client_label = str(pending.get("client_name") or pending.get("client_id") or "")
        idp_html = await asyncio.to_thread(_enabled_idp_links_html, ctx, tx_id=tx, next_path=next_path, reauth=is_reauth)
        resp = _login_page(tx_id=tx, oauth_client_name=client_label, next_path=next_path, idp_links_html=idp_html, notice=effective_notice, server=ctx.config.site_name, reauth=is_reauth)
        if not cookie_matches:
            set_oauth_tx_cookie(resp, ctx.config, tx)
        return resp

    async def login_post(request: Request) -> Response:
        if not same_origin(request):
            return forbidden()
        form = await request.form()
        raw_username = form.get("username")
        password = form.get("password")
        raw_tx = form.get("tx")
        tx = raw_tx.strip() if isinstance(raw_tx, str) else (request.query_params.get("tx") or request.query_params.get("oauth_tx") or "").strip()
        raw_next = form.get("next")
        next_path = safe_device_next(raw_next if isinstance(raw_next, str) else request.query_params.get("next"))
        raw_notice = form.get("notice")
        notice = raw_notice.strip() if isinstance(raw_notice, str) else request.query_params.get("notice", "")
        if notice != "reauth_required":
            notice = ""
        is_reauth = notice == "reauth_required" and bool(tx or next_path)
        if tx:
            cookie_tx = read_oauth_tx_cookie(request.scope, secure_cookie=ctx.config.secure_cookie)
            if not cookie_tx or not hmac.compare_digest(cookie_tx, tx):
                idp_html = await asyncio.to_thread(_enabled_idp_links_html, ctx)
                return _login_page(username=raw_username if isinstance(raw_username, str) else "", message=t("auth.login.oauth_tx_invalid"), status_code=403, idp_links_html=idp_html, server=ctx.config.site_name)
        if not isinstance(raw_username, str) or not isinstance(password, str):
            client_label = await asyncio.to_thread(_resolve_oauth_client_name, ctx, request, tx)
            idp_html = await asyncio.to_thread(_enabled_idp_links_html, ctx, tx_id=tx, next_path=next_path, reauth=is_reauth)
            return _login_page(message=t(LOGIN_FAILED_KEY), status_code=400, tx_id=tx, oauth_client_name=client_label, next_path=next_path, idp_links_html=idp_html, notice=notice, server=ctx.config.site_name)
        outcome = await asyncio.to_thread(
            perform_login,
            ctx,
            raw_username=raw_username,
            password=password,
            ip=client_ip(request, ctx),
            replace_token=cookie_session_token(request, secure_cookie=ctx.config.secure_cookie),
        )
        if outcome.kind == "throttled":
            client_label = await asyncio.to_thread(_resolve_oauth_client_name, ctx, request, tx)
            idp_html = await asyncio.to_thread(_enabled_idp_links_html, ctx, tx_id=tx, next_path=next_path, reauth=is_reauth)
            return _login_page(
                username=raw_username,
                message=t(LOGIN_THROTTLED_KEY),
                status_code=429,
                headers={"Retry-After": str(retry_after_seconds(outcome.retry_after))},
                tx_id=tx,
                oauth_client_name=client_label,
                next_path=next_path,
                idp_links_html=idp_html,
                notice=notice,
                server=ctx.config.site_name,
            )
        if outcome.kind in ("failed", "managed"):
            client_label = await asyncio.to_thread(_resolve_oauth_client_name, ctx, request, tx)
            idp_html = await asyncio.to_thread(_enabled_idp_links_html, ctx, tx_id=tx, next_path=next_path, reauth=is_reauth)
            message = t(LOGIN_MANAGED_KEY, idp=outcome.idp_name or "") if outcome.kind == "managed" else t(LOGIN_FAILED_KEY)
            return _login_page(username=raw_username, message=message, status_code=401, tx_id=tx, oauth_client_name=client_label, next_path=next_path, idp_links_html=idp_html, notice=notice, server=ctx.config.site_name)
        if outcome.session_token is None or outcome.account_id is None:
            raise RuntimeError("login succeeded without a session token")
        location = next_path or outcome.redirect_path
        if tx:
            cookie_tx = read_oauth_tx_cookie(request.scope, secure_cookie=ctx.config.secure_cookie)
            if not cookie_tx or not hmac.compare_digest(cookie_tx, tx):
                idp_html = await asyncio.to_thread(_enabled_idp_links_html, ctx)
                return _login_page(username=raw_username, message=t("auth.login.oauth_tx_invalid"), status_code=403, idp_links_html=idp_html, server=ctx.config.site_name)

            def _bind_tx() -> bool:
                conn = open_db(ctx)
                try:
                    return dbm.bind_oauth_pending_request_account(conn, tx, outcome.account_id)  # type: ignore[arg-type]
                finally:
                    conn.close()

            bound = await asyncio.to_thread(_bind_tx)
            if not bound:
                idp_html = await asyncio.to_thread(_enabled_idp_links_html, ctx)
                return _login_page(username=raw_username, message=t("auth.login.oauth_tx_invalid"), status_code=400, idp_links_html=idp_html, server=ctx.config.site_name)
            location = f"/oauth/authorize?tx={quote(tx, safe='')}"
        response = Response(status_code=303, headers={"Location": location, "Cache-Control": "no-store"})
        set_session_cookie(response, ctx, outcome.session_token)
        return response

    async def logout_post(request: Request) -> Response:
        if not same_origin(request):
            return forbidden()
        token = cookie_session_token(request, secure_cookie=ctx.config.secure_cookie)
        location = LOGIN_PATH
        if token is not None:
            # A session from an IdP sign-in also ends at the IdP (RP-initiated logout, external IdP completion design XD3 and XA8): the browser goes to the end-session endpoint, and the IdP returns it to `/login`.
            from .idp import rp_logout_url

            origin = ctx.config.public_origin.rstrip("/") if ctx.config.public_origin else str(request.base_url).rstrip("/")
            location = await rp_logout_url(ctx, token, origin=origin) or LOGIN_PATH

            def _delete() -> None:
                conn = open_db(ctx)
                try:
                    accounts_store.delete_session(conn, token)
                finally:
                    conn.close()

            await asyncio.to_thread(_delete)
        response = Response(status_code=303, headers={"Location": location, "Cache-Control": "no-store", "Clear-Site-Data": '"cookies", "storage", "cache"'})
        clear_session_cookie(response, ctx)
        clear_oauth_tx_cookie(response, ctx.config)
        return response

    async def reauth_post(request: Request) -> Response:
        principal = request_principal(request)
        if principal.channel not in SESSION_CHANNELS or principal.account_id is None:
            return json_error(403, "step_up_requires_session")
        token = request_session_token(request, principal, secure_cookie=ctx.config.secure_cookie)
        if token is None:
            return json_error(403, "step_up_requires_session")
        body = await read_json_body(request)
        password = body.get("password")
        if not isinstance(password, str) or set(body) != {"password"}:
            return json_error(400, "invalid_request")
        outcome = await asyncio.to_thread(
            perform_reauth,
            ctx,
            account_id=principal.account_id,
            token=token,
            password=password,
            ip=client_ip(request, ctx),
        )
        if outcome.kind == "throttled":
            return JSONResponse(
                {"error": "too_many_attempts"},
                status_code=429,
                headers={"Retry-After": str(retry_after_seconds(outcome.retry_after))},
            )
        if outcome.kind == "managed":
            return json_error(409, "password_managed_by_idp")
        if outcome.kind == "no_password":
            return json_error(409, "password_not_set")
        if outcome.kind == "failed":
            return json_error(403, "invalid_password")
        if outcome.kind == "no_session":
            return json_error(403, "step_up_requires_session")
        return JSONResponse({"ok": True, "authenticated_at": outcome.authenticated_at})

    return [
        Route(LOGIN_PATH, login_get, methods=["GET"]),
        Route(LOGIN_PATH, login_post, methods=["POST"]),
        Route(LOGOUT_PATH, logout_post, methods=["POST"]),
        Route(REAUTH_PATH, reauth_post, methods=["POST"]),
    ]
