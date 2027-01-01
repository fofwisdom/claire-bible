"""최초 관리자 설정 ``/setup`` (설계 §8.4)와 ``GET /``의 설정 리다이렉트.

열리는 조건: 주체가 관리자 계정(1)의 ``owner`` 범위이고 채널이 cookie이며, 계정 상태가 ``setup_required``. 그 밖(미인증, bearer, 이미 active)은 모두 404다. 존재를 숨기고 재설정을 막는다.

The session for that condition comes from the one-time setup link (``GET /setup/link?token=…``, ``accounts.setup_link``): a new server has no other credential. The host command ``claire setup-link`` makes the link.

두 DB 순서(claire.db의 ``complete_setup`` → auth.db의 ``set_password``):

- 입력 검사(USERNAME 규칙·퇴역·중복, 비밀번호 정책·확인)를 쓰기 전에 모두 끝낸다. 그래서 두 번째 쓰기에 남는 실패는 auth.db 입출력 오류뿐이다.
- ``complete_setup``은 조건부 UPDATE 한 번이라 동시 확정 중 하나만 이긴다. 이긴 요청만 비밀번호를 쓴다. 순서를 거꾸로 하면 진 요청의 비밀번호가 이긴 요청의 USERNAME에 덮어써질 수 있다(계정은 a, 비밀번호는 B).
- 비밀번호 저장이 실패하면 계정은 ``active``이고 비밀번호가 없다. 이 상태는 로그인만 막고(로그인은 비밀번호 행이 없으면 실패한다), 관리자는 세션으로 ``/me``에서 비밀번호를 설정한다(비밀번호가 없으면 현재 비밀번호 없이 단계 인증만 요구한다). 세션을 잃어도 텔레그램 승인·호스트 CLI 매직 링크(§8.5 복구 수단)로 새 세션을 얻는다. 확정을 되돌리는 보정 코드는 두지 않는다(C1).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Literal
from urllib.parse import quote

from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route

from ...accounts import setup_link
from ...accounts.username_policy import UsernameRejected, validate_username
from ...i18n import t
from ...store import accounts as accounts_store
from ...store import auth_db
from ..namespace import account_home_path
from ..principal import Principal, request_principal
from ..security import DEFAULT_SITE_NAME
from .common import (
    AccountsContext,
    error_list,
    escape,
    not_found,
    open_auth_db,
    open_db,
    render_template,
    request_session_token,
    set_session_cookie,
    validate_display_name,
)

log = logging.getLogger("claire.api.accounts")

SETUP_PATH = "/setup"

# Reason code to catalog key (I18N design Section 4.2). The reason codes are wire values and do not change with the locale.
USERNAME_REASON_KEYS = {reason: f"auth.username.{reason}" for reason in ("syntax", "reserved", "retired", "taken")}
PASSWORD_REASON_KEYS = {reason: f"auth.password.{reason}" for reason in ("invalid_characters", "too_short", "contains_username", "mismatch")}
FORM_REASON_KEYS = {reason: f"auth.form.{reason}" for reason in ("display_name", "ack")}
# The value of the placeholder {password_chars} in the setup page hint.
PASSWORD_SPECIAL_CHARACTERS = "!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"


def password_reason_text(reason: str | None) -> str:
    """The message for a password rejection reason in the active locale. An unknown reason gives the empty string."""
    key = PASSWORD_REASON_KEYS.get(reason or "")
    return t(key, min_password_length=auth_db.MIN_PASSWORD_LENGTH) if key else ""


def username_reason_text(reason: str | None) -> str:
    """Return the localized error message for a username rejection reason."""
    key = USERNAME_REASON_KEYS.get(reason or "")
    return t(key) if key else ""


def _is_setup_principal(principal: Principal) -> bool:
    return (
        principal.account_id == accounts_store.ADMIN_ACCOUNT_ID
        and principal.server_role == "admin"
        and principal.scope == "owner"
        and principal.channel == "cookie"
    )


def _account_status(ctx: AccountsContext, account_id: int) -> str | None:
    conn = open_db(ctx)
    try:
        return accounts_store.AccountStore(conn).get(account_id).status
    except accounts_store.AccountNotFound:
        return None
    finally:
        conn.close()


async def setup_pending(request: Request, ctx: AccountsContext) -> bool:
    """이 요청이 ``/setup``을 열 수 있는가(§8.4-2·3)."""
    principal = request_principal(request)
    if not _is_setup_principal(principal):
        return False
    status = await asyncio.to_thread(_account_status, ctx, principal.account_id)  # type: ignore[arg-type]
    return status == "setup_required"


async def setup_redirect(request: Request, ctx: AccountsContext) -> Response | None:
    """Redirect GET / to /setup for an authenticated pending admin."""
    if await setup_pending(request, ctx):
        response = RedirectResponse(SETUP_PATH, status_code=302)
        response.headers["Cache-Control"] = "no-store"
        return response
    return None


def exchange_setup_link(ctx: AccountsContext, token: str) -> str | None:
    """Use the one-time setup link of ``token`` and return a new owner session of the administrator account, or None.

    The link is used before the account status is read: a request with a valid token uses the link also when the setup is complete, and then gets None. The session has a fixed maximum age; the completion of ``/setup`` replaces it.
    """
    data_dir = ctx.data_dir or ctx.auth_db_file.parent.parent
    if not setup_link.consume(data_dir, token):
        return None
    account_id = accounts_store.ADMIN_ACCOUNT_ID
    conn = open_db(ctx)
    try:
        try:
            status = accounts_store.AccountStore(conn).get(account_id).status
        except accounts_store.AccountNotFound:
            return None
        if status != "setup_required":
            return None
        session_token = accounts_store.create_account_session(conn, account_id=account_id, scope="owner", max_age_seconds=setup_link.SETUP_SESSION_MAX_AGE_SECONDS)
    finally:
        conn.close()
    auth = open_auth_db(ctx)
    try:
        auth_db.record_admin_audit(auth, actor_account_id=account_id, action="account.setup_link", target_account_id=account_id)
    finally:
        auth.close()
    return session_token


@dataclass(frozen=True, slots=True)
class SetupOutcome:
    kind: Literal["ok", "rejected", "closed", "password_failed"]
    session_token: str | None = None
    reasons: tuple[str, ...] = ()
    redirect_path: str = "/"


def validate_setup_input(
    ctx: AccountsContext,
    *,
    raw_username: str,
    display_name: str,
    password: str,
    password_confirm: str,
    acknowledged: bool,
    require_password: bool = True,
) -> tuple[str | None, list[str]]:
    """DB를 쓰기 전 검사. (정규화한 USERNAME 또는 None, 사유 코드 목록)."""
    reasons: list[str] = []
    username: str | None = None
    try:
        username = validate_username(raw_username, server_reserved=ctx.server_reserved)
    except UsernameRejected as exc:
        reasons.append(f"username:{exc.reason}")
    if username is not None:
        conn = open_db(ctx)
        try:
            store = accounts_store.AccountStore(conn)
            if store.is_username_retired(username):
                reasons.append("username:retired")
            else:
                taken = store.find_by_username(username)
                if taken is not None and taken.id != accounts_store.ADMIN_ACCOUNT_ID:
                    reasons.append("username:taken")
        finally:
            conn.close()
    if validate_display_name(display_name) is None:
        reasons.append("form:display_name")
    if require_password:
        if password != password_confirm:
            reasons.append("password:mismatch")
        else:
            try:
                auth_db.check_password_policy(password, username=username or raw_username)
            except auth_db.PasswordRejected as exc:
                reasons.append(f"password:{exc.reason}")
    if not acknowledged:
        reasons.append("form:ack")
    return username, reasons


def perform_setup(
    ctx: AccountsContext,
    *,
    principal: Principal,
    replace_token: str | None,
    raw_username: str,
    display_name: str,
    password: str,
    password_confirm: str,
    acknowledged: bool,
) -> SetupOutcome:
    """Validate inputs, activate the admin account, store local password, rotate session, and log audit."""
    username, reasons = validate_setup_input(
        ctx,
        raw_username=raw_username,
        display_name=display_name,
        password=password,
        password_confirm=password_confirm,
        acknowledged=acknowledged,
        require_password=True,
    )
    if reasons or username is None:
        return SetupOutcome("rejected", reasons=tuple(reasons))
    account_id = accounts_store.ADMIN_ACCOUNT_ID

    conn = open_db(ctx)
    try:
        try:
            accounts_store.AccountStore(conn).complete_setup(
                account_id, username=username, display_name=display_name
            )
        except UsernameRejected as exc:
            # 검사와 확정 사이에 다른 요청이 이름을 가져갔거나 퇴역시켰다.
            return SetupOutcome("rejected", reasons=(f"username:{exc.reason}",))
        except accounts_store.AccountStateError:
            # 동시 확정에서 졌거나 이미 active다. 존재를 숨기는 404와 같다.
            return SetupOutcome("closed")
        # The setup is complete: a setup link that is not used has no function.
        setup_link.discard(ctx.data_dir or ctx.auth_db_file.parent.parent)

        password_saved = True
        old_nonce = accounts_store.session_nonce(conn, replace_token) if replace_token else None
        auth = open_auth_db(ctx)
        try:
            try:
                auth_db.set_password(auth, account_id, password, username=username)
            except Exception:  # noqa: BLE001  # 입출력 오류. 확정은 되돌리지 않는다(모듈 설명)
                log.exception("setup: account %s activated but password could not be stored", account_id)
                password_saved = False
            # Prevent session fixation by rotating the pre-setup session token.
            token = accounts_store.create_account_session(
                conn,
                account_id=account_id,
                scope="owner",
                replace_token=replace_token,
            )
            new_nonce = accounts_store.session_nonce(conn, token)
            if old_nonce is not None and new_nonce is not None:
                auth_db.transfer_idp_session_nonce(auth, old_nonce, new_nonce)
            auth_db.record_admin_audit(
                auth,
                actor_account_id=account_id,
                action="account.setup",
                target_account_id=account_id,
                detail={
                    "channel": principal.channel,
                    "credential_id": principal.credential_id,
                    "password_saved": password_saved,
                },
            )
            mode = accounts_store.AccountStore(conn).server_mode()
            redirect_path = account_home_path(mode, username)
        finally:
            auth.close()
    finally:
        conn.close()
    return SetupOutcome("ok" if password_saved else "password_failed", session_token=token, redirect_path=redirect_path)


def _reason_messages(reasons: tuple[str, ...] | list[str]) -> list[str]:
    messages = []
    for code in reasons:
        kind, _, reason = code.partition(":")
        table = {"username": USERNAME_REASON_KEYS, "password": PASSWORD_REASON_KEYS, "form": FORM_REASON_KEYS}[kind]
        messages.append(f"{t(table[reason], min_password_length=auth_db.MIN_PASSWORD_LENGTH)} ({reason})")
    return messages


def _password_fields_html() -> str:
    min_len = auth_db.MIN_PASSWORD_LENGTH
    pw_hint = escape(t("auth.setup.password_hint", min_password_length=min_len, password_chars=PASSWORD_SPECIAL_CHARACTERS))
    return (
        f'<label for="password">{escape(t("auth.field.password"))}</label>\n'
        f'<input id="password" name="password" type="password" required minlength="{min_len}" autocomplete="new-password" aria-describedby="password-hint">\n'
        f'<p class="hint" id="password-hint">{pw_hint}</p>\n'
        f'<label for="password_confirm">{escape(t("auth.setup.password_confirm"))}</label>\n'
        f'<input id="password_confirm" name="password_confirm" type="password" required minlength="{min_len}" autocomplete="new-password">\n'
    )


def _setup_page(
    *,
    username: str = "",
    display_name: str = "",
    reasons: tuple[str, ...] | list[str] = (),
    status_code: int = 200,
    server: str = DEFAULT_SITE_NAME,
) -> Response:
    return render_template(
        "setup.html",
        text={
            "username": username,
            "display_name": display_name,
            "server": server,
        },
        markup={
            "errors": error_list(_reason_messages(reasons)),
            "password_fields_html": _password_fields_html(),
        },
        status_code=status_code,
    )


def routes(ctx: AccountsContext) -> list[Route]:
    async def setup_get(request: Request) -> Response:
        if not await setup_pending(request, ctx):
            return not_found()
        return _setup_page(server=ctx.config.site_name)

    async def setup_post(request: Request) -> Response:
        if not await setup_pending(request, ctx):
            return not_found()
        principal = request_principal(request)
        form = await request.form()
        fields = {k: form.get(k) for k in ("username", "display_name", "password", "password_confirm", "ack")}
        if any(v is not None and not isinstance(v, str) for v in fields.values()):
            return _setup_page(status_code=400, server=ctx.config.site_name)
        raw_username = fields["username"] or ""
        display_name = fields["display_name"] or ""
        outcome = await asyncio.to_thread(
            perform_setup,
            ctx,
            principal=principal,
            replace_token=request_session_token(request, principal, secure_cookie=ctx.config.secure_cookie),
            raw_username=raw_username,
            display_name=display_name,
            password=fields["password"] or "",
            password_confirm=fields["password_confirm"] or "",
            acknowledged=fields["ack"] == "1",
        )
        if outcome.kind == "rejected":
            return _setup_page(
                username=raw_username, display_name=display_name, reasons=outcome.reasons, status_code=400, server=ctx.config.site_name
            )
        if outcome.kind == "closed":
            return not_found()
        if outcome.session_token is None:
            raise RuntimeError("setup completed without a session token")
        # 비밀번호 저장만 실패했으면 확정은 끝났으므로 /account/security로 보내 그 사실과 설정 양식을 보여 준다.
        location = outcome.redirect_path if outcome.kind == "ok" else "/account/security?notice=password_not_saved"
        response = Response(status_code=303, headers={"Location": location, "Cache-Control": "no-store"})
        set_session_cookie(response, ctx, outcome.session_token)
        return response

    async def setup_link_get(request: Request) -> Response:
        # A HEAD request (a link check) does not use the link.
        if request.method != "GET":
            return not_found()
        session_token = await asyncio.to_thread(exchange_setup_link, ctx, request.query_params.get("token") or "")
        if session_token is None:
            return not_found()
        response = Response(status_code=303, headers={"Location": SETUP_PATH, "Cache-Control": "no-store"})
        set_session_cookie(response, ctx, session_token)
        return response

    return [
        Route(setup_link.SETUP_LINK_PATH, setup_link_get, methods=["GET"]),
        Route(SETUP_PATH, setup_get, methods=["GET"]),
        Route(SETUP_PATH, setup_post, methods=["POST"]),
    ]
