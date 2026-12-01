"""``/api/me`` (설계 §8.7): 본인 계정 조회, 표시 이름 변경, 비밀번호 변경. ``PATCH /api/me``의 ``preferred_languages``(ACCOUNT_PREFERRED_LANGUAGES_DESIGN.md)와 공개 라우트 ``POST /api/locale``(I18N design Section 5.4)은 인터페이스 언어를 정한다. ``GET/HEAD /me``는 ``/account/profile``로 가는 호환용 302다(D4).

비밀번호 변경은 단계 인증(`common.require_recent_auth`)과 현재 비밀번호를 함께 요구한다. 비밀번호가 아직 없으면(설정 중 저장 실패, §8.4 복구) 단계 인증만 요구한다.

비밀번호를 바꾸면 그 계정의 다른 세션(부트스트랩 링크 포함)을 모두 지우고 지금 세션만 남긴다. 비밀번호가 새어 누군가 세션을 얻었다면 비밀번호를 바꾸는 순간 끊어야 하기 때문이다. API·MCP 토큰과 OAuth 토큰은 비밀번호에서 나온 자격증명이 아니므로 그대로 둔다(사용자가 ``/tokens``에서 따로 관리한다).
"""

from __future__ import annotations

import asyncio
import sqlite3
from dataclasses import dataclass
from typing import Any, Literal

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ...accounts.languages import InvalidLanguages, normalize_languages, server_languages
from ...accounts.username_policy import UsernameRejected
from ...core.timefmt import account_zone, valid_zone_name
from ...i18n import InvalidLocale, LocaleCode, get_locale, parse_explicit_locale, resolve_web_locale, set_locale, t
from ...ontology.label_language import parse_entity_language
from ...store import accounts as accounts_store
from ...store import auth_db
from ..principal import Principal, request_principal
from ..i18n_middleware import clear_locale_cookie, set_locale_cookie
from ..security import read_json_body
from .common import (
    AccountsContext,
    FORM_PAGE_REFERRER_POLICY,
    LOCALE_FORM_RETURN_PATHS,
    client_ip,
    cookie_session_token,
    forbidden,
    json_error,
    open_auth_db,
    open_db,
    request_session_token,
    require_recent_auth,
    retry_after_seconds,
    same_origin,
    validate_display_name,
    validate_summary,
)
from .setup import password_reason_text, username_reason_text

ME_PATH = "/me"
ME_API_PATH = "/api/me"
ME_PASSWORD_PATH = "/api/me/password"
ME_USERNAME_PATH = "/api/me/username"
ME_EMAIL_PATH = "/api/me/email"
ME_SECURITY_RAUTHY_PATH = "/api/me/security/rauthy"
ME_SECURITY_RAUTHY_PASSKEY_PATH = "/api/me/security/rauthy/passkeys/{name}"
LOCALE_API_PATH = "/api/locale"
ACCOUNT_PROFILE_PATH = "/account/profile"

EMAIL_REASON_KEYS = {reason: f"auth.email.{reason}" for reason in ("empty", "invalid_syntax", "reserved_domain", "too_long")}


def _rauthy_password_rejected_text(data_dir: Any) -> str:
    """The text for a password that Rauthy refused, with the recorded password policy of this server when there is one."""
    from ...accounts import rauthy_ops

    text = t("console.settings.account.rauthy_password_rejected")
    policy = rauthy_ops.load_recorded_rauthy_password_policy(data_dir)
    if policy is None:
        return text
    summary = t(
        "console.settings.account.rauthy_password_policy_summary",
        length_min=policy["length_min"],
        length_max=policy["length_max"],
        lower=policy["include_lower_case"] or 0,
        upper=policy["include_upper_case"] or 0,
        digits=policy["include_digits"] or 0,
        special=policy["include_special"] or 0,
        recent=policy["not_recently_used"] or 0,
    )
    return f"{text} {summary}"


def email_reason_text(reason: str | None) -> str:
    """Return the localized error message for an email validation rejection reason."""
    key = EMAIL_REASON_KEYS.get(reason or "")
    return t(key) if key else t("auth.email.invalid_syntax")


def me_payload(ctx: AccountsContext, principal: Principal) -> dict[str, Any]:
    if principal.account_id is None:
        raise RuntimeError("/me requires an account principal")
    conn = open_db(ctx)
    auth = open_auth_db(ctx)
    try:
        account = accounts_store.AccountStore(conn).get(principal.account_id)
        has_pw = False if ctx.config.auth_oidc_only else auth_db.has_password(auth, account.id)
        get_email_fn = getattr(auth_db, "get_account_email", None)
        email_record = get_email_fn(auth, account.id) if get_email_fn is not None else None
    finally:
        auth.close()
        conn.close()
    return {
        "public_id": str(account.public_id),
        "username": account.username,
        "display_name": account.display_name,
        "summary": account.summary,
        "email": email_record.email if email_record is not None else None,
        "email_rauthy_synced": bool(email_record.rauthy_synced) if email_record is not None else False,
        "role": account.role,
        "scope": principal.scope,
        "status": account.status,
        "has_password": has_pw,
        "profile_public": 1 if account.profile_public else 0,
        # preferred_languages: the own list (None = the account follows the server default language). languages: the list that applies; its first supported item is the interface language. effective_locale: the result of the resolution chain for this request.
        "preferred_languages": None if account.preferred_languages is None else list(account.preferred_languages),
        "languages": list(account.languages),
        "effective_locale": get_locale(),
        # entity_language: the language of the entity labels that this account sees (None = the stored main labels).
        "entity_language": account.entity_language,
        # personal_source_public: a reader other than this account sees the sources ("open source") of the documents of its personal knowledge base.
        "personal_source_public": account.personal_source_public,
        # Time zone of the account (TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.7): the selected IANA name (None = automatic), the name that a browser reported last, and the zone that applies (the selected zone, else the reported zone, else None).
        "time_zone": account.time_zone,
        "time_zone_seen": account.time_zone_seen,
        "time_zone_effective": effective_time_zone(account),
    }


def effective_time_zone(account: accounts_store.Account) -> str | None:
    """The IANA name of the zone that applies to the account, or None."""
    zone = account_zone(account)
    return None if zone is None else zone.key


def update_time_zone(ctx: AccountsContext, account_id: int, *, selected: tuple[bool, str | None], seen: str | None) -> tuple[str | None, str | None]:
    """Write the selected zone (when ``selected[0]`` is True) and the reported zone (when ``seen`` is a valid name and is new). Returns the effective zone before and after the change."""
    conn = open_db(ctx)
    try:
        store = accounts_store.AccountStore(conn)
        account = store.get(account_id)
        before = effective_time_zone(account)
        if seen is not None and seen != account.time_zone_seen:
            account = store.update_time_zone_seen(account_id, seen)
        if selected[0]:
            account = store.update_time_zone(account_id, selected[1])
        return before, effective_time_zone(account)
    finally:
        conn.close()


def send_time_zone_to_rauthy(ctx: AccountsContext, account_id: int, time_zone: str | None) -> None:
    """Send the effective zone of the account to Rauthy in a background thread (design Section 3.7). A failure does not undo the change in Claire: the next change or the next sign-in sends it again."""
    from ...accounts import rauthy_ops

    data_dir = ctx.data_dir or ctx.auth_db_file.parent.parent
    rauthy_url = getattr(ctx.current_settings(), "rauthy_internal_url", None) or None
    rauthy_ops.send_account_time_zone_in_background(auth_db_file=ctx.auth_db_file, data_dir=data_dir, account_id=account_id, time_zone=time_zone, rauthy_internal_url=rauthy_url)


def update_display_name(ctx: AccountsContext, account_id: int, display_name: str) -> None:
    conn = open_db(ctx)
    try:
        accounts_store.AccountStore(conn).update_display_name(account_id, display_name)
    finally:
        conn.close()


def update_summary(ctx: AccountsContext, account_id: int, summary: str) -> None:
    conn = open_db(ctx)
    try:
        accounts_store.AccountStore(conn).update_summary(account_id, summary)
    finally:
        conn.close()


def update_profile_public(ctx: AccountsContext, account_id: int, profile_public: int | bool) -> None:
    conn = open_db(ctx)
    try:
        accounts_store.AccountStore(conn).update_profile_public(account_id, profile_public)
    finally:
        conn.close()
    from .. import server as _server

    _server._sitemap_cache.clear()


def update_personal_source_public(ctx: AccountsContext, account_id: int, value: bool) -> None:
    conn = open_db(ctx)
    try:
        accounts_store.AccountStore(conn).update_personal_source_public(account_id, value)
    finally:
        conn.close()


def update_entity_language(ctx: AccountsContext, account_id: int, entity_language: str | None) -> None:
    conn = open_db(ctx)
    try:
        accounts_store.AccountStore(conn).update_entity_language(account_id, entity_language)
    finally:
        conn.close()


def update_preferred_languages(ctx: AccountsContext, account_id: int, languages: list[Any] | None) -> accounts_store.Account:
    """Save the own list of the account, or None (follow the server default language). A list equal to the server default language is stored as None, thus the account keeps following it."""
    conn = open_db(ctx)
    try:
        store = accounts_store.AccountStore(conn)
        if languages is not None and normalize_languages(languages) == server_languages(conn):
            languages = None
        return store.update_preferred_languages(account_id, languages)
    finally:
        conn.close()


def update_locale_for_session(ctx: AccountsContext, token: str | None, locale: LocaleCode | None) -> bool:
    """``POST /api/locale`` is a public route: the middleware does not validate the credential there. This function validates the session cookie itself. For an owner session of an account that accepts credentials, it moves the locale to the first place of the preferred languages of the account (the interface uses the first supported item). Returns True when it wrote."""
    if token is None:
        return False
    conn = open_db(ctx)
    try:
        binding = accounts_store.validate_session_binding(conn, token, scopes=("owner",))
        if binding is None:
            return False
        store = accounts_store.AccountStore(conn)
        try:
            account = store.get(binding.account_id)
        except accounts_store.AccountNotFound:
            return False
        if account.status not in accounts_store.CREDENTIAL_ACCEPTING_STATUSES:
            return False
        if locale is None:
            return False
        own: list[Any] = [locale, *account.languages]
        store.update_preferred_languages(account.id, None if normalize_languages(own) == server_languages(conn) else own)
        return True
    finally:
        conn.close()


def _settings_lang(ctx: AccountsContext) -> str:
    return str(getattr(ctx.settings, "ui_lang", "") or "")


def apply_locale_choice(ctx: AccountsContext, request: Request, response: Response, locale: LocaleCode | None) -> LocaleCode:
    """Set or clear the ``claire_locale`` cookie on ``response`` and return the locale that the next request gets. After a reset the account and the cookie have no value, thus the chain starts at ``Accept-Language``."""
    if locale is None:
        clear_locale_cookie(response, secure=ctx.config.secure_cookie)
        return resolve_web_locale(account_locale=None, cookie_locale=None, accept_language=request.headers.get("accept-language"), settings_lang=_settings_lang(ctx))
    set_locale_cookie(response, locale, secure=ctx.config.secure_cookie)
    return locale


@dataclass(frozen=True, slots=True)
class UsernameChangeOutcome:
    """Result of processing a username change request."""

    kind: Literal["ok", "rejected", "not_active"]
    reason: str | None = None
    username: str = ""
    previous_username: str = ""
    changed: bool = False
    case_only: bool = False
    retired_until: float | None = None
    federation_update_queued: bool = False


def perform_username_change(ctx: AccountsContext, *, account_id: int, raw_username: str) -> UsernameChangeOutcome:
    """Validate and apply an account username change and record an audit entry without the username string."""
    conn = open_db(ctx)
    auth = open_auth_db(ctx)
    try:
        store = accounts_store.AccountStore(conn)
        try:
            result = store.change_username(account_id, raw_username, server_reserved=ctx.server_reserved)
        except UsernameRejected as exc:
            return UsernameChangeOutcome("rejected", reason=exc.reason)
        except accounts_store.AccountStateError:
            return UsernameChangeOutcome("not_active")
        if result.changed:
            auth_db.record_admin_audit(
                auth,
                actor_account_id=account_id,
                action="account.username_change",
                target_account_id=account_id,
                detail={
                    "case_only": result.case_only,
                    "federation_update_queued": result.federation_update_queued,
                },
            )
        return UsernameChangeOutcome(
            kind="ok",
            username=result.account.username or "",
            previous_username=result.previous_username,
            changed=result.changed,
            case_only=result.case_only,
            retired_until=result.retired_until,
            federation_update_queued=result.federation_update_queued,
        )
    finally:
        auth.close()
        conn.close()


@dataclass(frozen=True, slots=True)
class EmailUpdateOutcome:
    """Result of validating, syncing with Rauthy, and saving an account email address."""

    kind: Literal["ok", "invalid_email", "not_active", "rauthy_error"]
    reason: str | None = None
    email: str = ""
    rauthy_synced: bool = False
    status_code: int = 200
    error_code: str = ""


def apply_account_email_update(
    ctx: AccountsContext,
    *,
    auth_conn: sqlite3.Connection,
    actor_account_id: int,
    target_account_id: int,
    raw_email: str,
    source: str,
    audit_action: str,
) -> EmailUpdateOutcome:
    """Validate an email address, sync to Rauthy before writing auth.db, and persist account_emails + audit."""
    normalize_fn = getattr(auth_db, "normalize_and_validate_email", None)
    if normalize_fn is None:
        raise RuntimeError("auth_db.normalize_and_validate_email is unavailable")
    email_err_cls = getattr(auth_db, "EmailValidationError", ValueError)
    try:
        email = str(normalize_fn(raw_email))
    except Exception as exc:
        if isinstance(exc, email_err_cls):
            return EmailUpdateOutcome("invalid_email", reason=str(getattr(exc, "reason", "invalid_syntax")))
        raise

    from ...accounts import rauthy_ops

    data_dir = ctx.data_dir or ctx.auth_db_file.parent.parent
    rauthy_url = getattr(ctx.current_settings(), "rauthy_internal_url", None) or None
    try:
        synced = bool(
            rauthy_ops.sync_account_email_to_rauthy(
                data_dir=data_dir,
                auth_conn=auth_conn,
                account_id=target_account_id,
                new_email=email,
                rauthy_internal_url=rauthy_url,
            )
        )
    except rauthy_ops.RauthyOpsError as exc:
        status_code = 409 if exc.code == "email_already_in_use" else (exc.status_code or 502)
        return EmailUpdateOutcome("rauthy_error", status_code=status_code, error_code=exc.code or "rauthy_error")

    set_email_fn = getattr(auth_db, "set_account_email", None)
    if set_email_fn is None:
        raise RuntimeError("auth_db.set_account_email is unavailable")
    set_email_fn(auth_conn, target_account_id, email, source=source, rauthy_synced=synced)
    auth_db.record_admin_audit(
        auth_conn,
        actor_account_id=actor_account_id,
        action=audit_action,
        target_account_id=target_account_id,
        detail={"rauthy_synced": synced},
    )
    return EmailUpdateOutcome("ok", email=email, rauthy_synced=synced)


def perform_self_email_update(ctx: AccountsContext, *, account_id: int, raw_email: str) -> EmailUpdateOutcome:
    """Validate and update the caller's own email address if the account is active."""
    conn = open_db(ctx)
    auth = open_auth_db(ctx)
    try:
        try:
            account = accounts_store.AccountStore(conn).get(account_id)
        except accounts_store.AccountNotFound:
            return EmailUpdateOutcome("not_active")
        if account.status != "active":
            return EmailUpdateOutcome("not_active")
        return apply_account_email_update(
            ctx,
            auth_conn=auth,
            actor_account_id=account_id,
            target_account_id=account_id,
            raw_email=raw_email,
            source="self_update",
            audit_action="account.email_update",
        )
    finally:
        auth.close()
        conn.close()


@dataclass(frozen=True, slots=True)
class PasswordChangeOutcome:
    kind: Literal["ok", "throttled", "invalid_password", "rejected", "not_active", "managed"]
    reason: str | None = None
    retry_after: float | None = None
    other_sessions_revoked: int = 0


def perform_password_change(
    ctx: AccountsContext,
    *,
    account_id: int,
    keep_token: str | None,
    current_password: str | None,
    new_password: str,
    ip: str,
) -> PasswordChangeOutcome:
    if ctx.config.auth_oidc_only:
        return PasswordChangeOutcome("managed")
    conn = open_db(ctx)
    auth = open_auth_db(ctx)
    try:
        account = accounts_store.AccountStore(conn).get(account_id)
        if account.status != "active":
            return PasswordChangeOutcome("not_active")
        if auth_db.managing_idp_entry(auth, ctx.data_dir or ctx.auth_db_file.parent.parent, account_id) is not None:
            # XD4: an account that came from a trusted IdP cannot have a local password while that IdP entry is trusted.
            return PasswordChangeOutcome("managed")
        key_name = account.username.lower() if account.username is not None else f"#account:{account.id}"
        if auth_db.has_password(auth, account_id):
            decision = auth_db.begin_login_attempt(auth, username=key_name, ip=ip)
            if not decision.allowed:
                return PasswordChangeOutcome("throttled", retry_after=decision.retry_after)
            if current_password is None or not auth_db.verify_password(auth, account_id, current_password):
                return PasswordChangeOutcome("invalid_password")
            auth_db.settle_login_success(auth, username=key_name, ip=ip)
        try:
            auth_db.set_password(auth, account_id, new_password, username=account.username)
        except auth_db.PasswordRejected as exc:
            return PasswordChangeOutcome("rejected", reason=exc.reason)
        revoked = accounts_store.revoke_other_sessions(conn, account_id, keep_token=keep_token)
        auth_db.record_admin_audit(
            auth,
            actor_account_id=account_id,
            action="account.password_change",
            target_account_id=account_id,
            detail={"other_sessions_revoked": revoked},
        )
        return PasswordChangeOutcome("ok", other_sessions_revoked=revoked)
    finally:
        auth.close()
        conn.close()


def routes(ctx: AccountsContext) -> list[Route]:
    async def me_page(request: Request) -> Response:
        # D4: /me는 호환용 302다. 화면은 /account/profile이 그린다. 위치에 USERNAME을 넣지 않는다(S9).
        return Response(
            status_code=302,
            headers={
                "Location": ACCOUNT_PROFILE_PATH,
                "Cache-Control": "no-store",
                "Referrer-Policy": FORM_PAGE_REFERRER_POLICY,
            },
        )

    async def me_get(request: Request) -> Response:
        return JSONResponse(await asyncio.to_thread(me_payload, ctx, request_principal(request)))

    async def me_patch(request: Request) -> Response:
        principal = request_principal(request)
        body = await read_json_body(request)
        if not body or not (set(body) <= {"display_name", "summary", "profile_public", "preferred_languages", "entity_language", "personal_source_public", "time_zone", "time_zone_seen"}):
            return json_error(400, "invalid_request", fields=["display_name", "summary", "profile_public", "preferred_languages", "entity_language", "personal_source_public", "time_zone", "time_zone_seen"])
        display_name: str | None = None
        if "display_name" in body:
            display_name = validate_display_name(body["display_name"])
            if display_name is None:
                return json_error(400, "invalid_display_name")
        summary: str | None = None
        if "summary" in body:
            summary = validate_summary(body["summary"])
            if summary is None:
                return json_error(400, "invalid_summary")
        profile_public: int | None = None
        if "profile_public" in body:
            raw_pp = body["profile_public"]
            if raw_pp is True:
                profile_public = 1
            elif raw_pp is False:
                profile_public = 0
            elif isinstance(raw_pp, int) and raw_pp in (0, 1):
                profile_public = raw_pp
            else:
                return json_error(400, "invalid_profile_public")
        source_public = body.get("personal_source_public")
        if "personal_source_public" in body and not isinstance(source_public, bool):
            return json_error(400, "invalid_personal_source_public")
        languages: list[Any] | None = None
        if "preferred_languages" in body:
            raw_languages = body["preferred_languages"]
            if raw_languages is not None and not (isinstance(raw_languages, list) and all(isinstance(item, str) for item in raw_languages)):
                return json_error(400, "invalid_languages")
            if raw_languages is not None:
                try:
                    normalize_languages(raw_languages)
                except InvalidLanguages:
                    return json_error(400, "invalid_languages")
                languages = list(raw_languages)
        entity_language: str | None = None
        if "entity_language" in body:
            try:
                entity_language = parse_entity_language(body["entity_language"])
            except ValueError:
                return json_error(400, "invalid_entity_language")
        selected_zone: tuple[bool, str | None] = (False, None)
        if "time_zone" in body:
            raw_zone = body["time_zone"]
            if raw_zone is None:
                selected_zone = (True, None)
            else:
                zone_name = valid_zone_name(raw_zone)
                if zone_name is None:
                    return json_error(400, "invalid_time_zone")
                selected_zone = (True, zone_name)
        # A browser report (design Section 3.7): a name that ``zoneinfo`` refuses is ignored, not refused.
        seen_zone = valid_zone_name(body.get("time_zone_seen")) if "time_zone_seen" in body else None
        if principal.account_id is None:
            raise RuntimeError("/api/me requires an account principal")
        if selected_zone[0] or seen_zone is not None:
            zone_before, zone_after = await asyncio.to_thread(update_time_zone, ctx, principal.account_id, selected=selected_zone, seen=seen_zone)
            if zone_before != zone_after:
                await asyncio.to_thread(send_time_zone_to_rauthy, ctx, principal.account_id, zone_after)
        # A change of ``profile_public`` needs no recent authentication (FEDERATION_GO_LIVE_DESIGN.md decision GD6; FD11 is withdrawn): the switch shows or hides the content of the account, and the account is an actor in the two states.
        if display_name is not None:
            await asyncio.to_thread(update_display_name, ctx, principal.account_id, display_name)
        if summary is not None:
            await asyncio.to_thread(update_summary, ctx, principal.account_id, summary)
        if profile_public is not None:
            await asyncio.to_thread(update_profile_public, ctx, principal.account_id, profile_public)
        if "entity_language" in body:
            await asyncio.to_thread(update_entity_language, ctx, principal.account_id, entity_language)
        if isinstance(source_public, bool):
            await asyncio.to_thread(update_personal_source_public, ctx, principal.account_id, source_public)
        if "preferred_languages" not in body:
            return JSONResponse(await asyncio.to_thread(me_payload, ctx, principal))
        # The preferred languages need no recent authentication (as the interface locale before, I18N design Section 5.4). The interface language of the response and the cookie (for the pages after a logout) follow the new list.
        account = await asyncio.to_thread(update_preferred_languages, ctx, principal.account_id, languages)
        cookie_carrier = Response()
        set_locale(apply_locale_choice(ctx, request, cookie_carrier, account.locale))
        response = JSONResponse(await asyncio.to_thread(me_payload, ctx, principal))
        response.raw_headers.extend(h for h in cookie_carrier.raw_headers if h[0] == b"set-cookie")
        return response

    async def locale_post(request: Request) -> Response:
        if not same_origin(request):
            return forbidden()
        # The login and setup pages have no JavaScript. Their language switch is an HTML form: fields ``locale`` and ``next``, answer 303 to ``next``.
        content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        return_path: str | None = None
        if content_type == "application/x-www-form-urlencoded":
            form = await request.form()
            raw_locale = form.get("locale")
            return_path = form.get("next")  # type: ignore[assignment]
            if set(form.keys()) != {"locale", "next"} or return_path not in LOCALE_FORM_RETURN_PATHS.values():
                return json_error(400, "invalid_request", fields=["locale", "next"])
        else:
            body = await read_json_body(request)
            if set(body) != {"locale"}:
                return json_error(400, "invalid_request", fields=["locale"])
            raw_locale = body["locale"]
        try:
            locale = parse_explicit_locale(raw_locale)
        except InvalidLocale:
            return json_error(400, "invalid_locale")
        await asyncio.to_thread(update_locale_for_session, ctx, cookie_session_token(request, secure_cookie=ctx.config.secure_cookie), locale)
        cookie_carrier = Response()
        effective = apply_locale_choice(ctx, request, cookie_carrier, locale)
        if return_path is not None:
            response: Response = Response(status_code=303, headers={"Location": return_path, "Cache-Control": "no-store"})
        else:
            response = JSONResponse({"locale": locale, "effective_locale": effective})
        response.raw_headers.extend(h for h in cookie_carrier.raw_headers if h[0] == b"set-cookie")
        return response

    async def me_password(request: Request) -> Response:
        principal = request_principal(request)
        denied = require_recent_auth(principal)
        if denied is not None:
            return denied
        if principal.account_id is None:
            raise RuntimeError("/api/me/password requires an account principal")
        body = await read_json_body(request)
        if not set(body) <= {"current_password", "new_password"} or "new_password" not in body:
            return json_error(400, "invalid_request")
        current = body.get("current_password")
        new = body["new_password"]
        if not isinstance(new, str) or (current is not None and not isinstance(current, str)):
            return json_error(400, "invalid_request")
        keep_token = request_session_token(request, principal, secure_cookie=ctx.config.secure_cookie)
        account_id_val = principal.account_id

        if ctx.config.auth_oidc_only:
            from ...accounts import rauthy_ops

            data_dir = ctx.data_dir or ctx.auth_db_file.parent.parent

            def _apply_rauthy_password() -> tuple[int, dict[str, Any]]:
                conn = open_db(ctx)
                auth_conn = open_auth_db(ctx)
                try:
                    if not rauthy_ops.has_rauthy_account_management(data_dir, auth_conn, account_id_val):
                        return 409, {"error": "password_managed_by_idp"}
                    try:
                        account = accounts_store.AccountStore(conn).get(account_id_val)
                    except accounts_store.AccountNotFound:
                        return 409, {"error": "account_not_active"}
                    if account.status != "active":
                        return 409, {"error": "account_not_active"}
                    try:
                        auth_db.check_password_policy(new, username=account.username)
                    except auth_db.PasswordRejected as exc:
                        return 400, {"error": "password_rejected", "reason": exc.reason, "message": password_reason_text(exc.reason)}
                    try:
                        rauthy_ops.sync_account_password_to_rauthy(data_dir=data_dir, auth_conn=auth_conn, account_id=account_id_val, new_password=new)
                    except rauthy_ops.RauthyOpsError as exc:
                        if exc.code == "password_rejected":
                            return 400, {"error": "password_rejected", "reason": "policy", "message": _rauthy_password_rejected_text(data_dir)}
                        return (exc.status_code or 502), {"error": exc.code}
                    revoked = accounts_store.revoke_other_sessions(conn, account_id=account_id_val, keep_token=keep_token)
                    auth_db.record_admin_audit(auth_conn, actor_account_id=account_id_val, action="account.password_change", target_account_id=account_id_val, detail={"rauthy_synced": True})
                    return 200, {"ok": True, "rauthy_synced": True, "other_sessions_revoked": revoked}
                finally:
                    auth_conn.close()
                    conn.close()

            status_code, payload = await asyncio.to_thread(_apply_rauthy_password)
            return JSONResponse(payload, status_code=status_code)

        outcome = await asyncio.to_thread(
            perform_password_change,
            ctx,
            account_id=account_id_val,
            keep_token=keep_token,
            current_password=current,
            new_password=new,
            ip=client_ip(request, ctx),
        )
        if outcome.kind == "throttled":
            return JSONResponse(
                {"error": "too_many_attempts"},
                status_code=429,
                headers={"Retry-After": str(retry_after_seconds(outcome.retry_after))},
            )
        if outcome.kind == "invalid_password":
            return json_error(403, "invalid_password")
        if outcome.kind == "rejected":
            return json_error(
                400, "password_rejected", reason=outcome.reason,
                message=password_reason_text(outcome.reason),
            )
        if outcome.kind == "not_active":
            return json_error(409, "account_not_active")
        if outcome.kind == "managed":
            return json_error(409, "password_managed_by_idp")
        return JSONResponse({"ok": True, "other_sessions_revoked": outcome.other_sessions_revoked})

    async def me_username(request: Request) -> Response:
        principal = request_principal(request)
        denied = require_recent_auth(principal)
        if denied is not None:
            return denied
        body = await read_json_body(request)
        if set(body) != {"username"} or not isinstance(body.get("username"), str):
            return json_error(400, "invalid_request", fields=["username"])
        if principal.account_id is None:
            raise RuntimeError("/api/me/username requires an account principal")
        outcome = await asyncio.to_thread(
            perform_username_change,
            ctx,
            account_id=principal.account_id,
            raw_username=body["username"],
        )
        if outcome.kind == "rejected":
            return json_error(
                400,
                "username_rejected",
                reason=outcome.reason,
                message=username_reason_text(outcome.reason),
            )
        if outcome.kind == "not_active":
            return json_error(409, "account_not_active")
        account_data = await asyncio.to_thread(me_payload, ctx, principal)
        return JSONResponse(
            {
                "ok": True,
                "changed": outcome.changed,
                "username": outcome.username,
                "previous_username": outcome.previous_username,
                "case_only": outcome.case_only,
                "retired_until": outcome.retired_until,
                "federation_update_queued": outcome.federation_update_queued,
                "home_url": f"/@{outcome.username}/",
                "account": account_data,
            }
        )

    async def me_email(request: Request) -> Response:
        principal = request_principal(request)
        denied = require_recent_auth(principal)
        if denied is not None:
            return denied
        if not same_origin(request):
            return forbidden()
        body = await read_json_body(request)
        if set(body) != {"email"} or not isinstance(body.get("email"), str):
            return json_error(400, "invalid_request", fields=["email"])
        if principal.account_id is None:
            raise RuntimeError("/api/me/email requires an account principal")
        outcome = await asyncio.to_thread(
            perform_self_email_update,
            ctx,
            account_id=principal.account_id,
            raw_email=body["email"],
        )
        if outcome.kind == "invalid_email":
            return json_error(
                400,
                "invalid_email",
                reason=outcome.reason,
                message=email_reason_text(outcome.reason),
            )
        if outcome.kind == "not_active":
            return json_error(409, "account_not_active")
        if outcome.kind == "rauthy_error":
            return json_error(outcome.status_code, outcome.error_code)
        account_data = await asyncio.to_thread(me_payload, ctx, principal)
        return JSONResponse(
            {
                "ok": True,
                "email": outcome.email,
                "rauthy_synced": outcome.rauthy_synced,
                "account": account_data,
            }
        )

    async def me_security_rauthy_get(request: Request) -> Response:
        principal = request_principal(request)
        if principal.account_id is None:
            raise RuntimeError("/api/me/security/rauthy requires an account principal")
        from ...accounts import rauthy_ops

        data_dir = ctx.data_dir or ctx.auth_db_file.parent.parent
        account_id_val = principal.account_id

        def _load_status() -> dict[str, Any]:
            auth_conn = open_auth_db(ctx)
            try:
                return rauthy_ops.get_rauthy_account_security_status(
                    data_dir=data_dir,
                    auth_conn=auth_conn,
                    account_id=account_id_val,
                    oauth_issuer=ctx.config.oauth_issuer,
                    environment=ctx.config.environment,
                )
            finally:
                auth_conn.close()

        status_payload = await asyncio.to_thread(_load_status)
        return JSONResponse(status_payload, headers={"Cache-Control": "no-store"})

    async def me_security_rauthy_passkey_delete(request: Request) -> Response:
        principal = request_principal(request)
        denied = require_recent_auth(principal)
        if denied is not None:
            return denied
        if not same_origin(request):
            return forbidden()
        if principal.account_id is None:
            raise RuntimeError("/api/me/security/rauthy/passkeys requires an account principal")
        from ...accounts import rauthy_ops

        raw_name = str(request.path_params.get("name") or "")
        data_dir = ctx.data_dir or ctx.auth_db_file.parent.parent
        account_id_val = principal.account_id

        def _delete_passkey() -> tuple[int, dict[str, Any]]:
            auth_conn = open_auth_db(ctx)
            try:
                try:
                    clean_name = rauthy_ops.delete_rauthy_account_passkey(
                        data_dir=data_dir,
                        auth_conn=auth_conn,
                        account_id=account_id_val,
                        passkey_name=raw_name,
                    )
                except rauthy_ops.RauthyOpsError as exc:
                    return (exc.status_code or 502), {"error": exc.code}
                auth_db.record_admin_audit(
                    auth_conn,
                    actor_account_id=account_id_val,
                    action="account.passkey_delete",
                    target_account_id=account_id_val,
                    detail={"passkey_name": clean_name},
                )
                return 200, {"ok": True, "deleted": clean_name}
            finally:
                auth_conn.close()

        status_code, payload = await asyncio.to_thread(_delete_passkey)
        if status_code >= 400:
            return json_error(status_code, str(payload.get("error") or "rauthy_error"))
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    return [
        Route(ME_PATH, me_page, methods=["GET"]),
        Route(ME_API_PATH, me_get, methods=["GET"]),
        Route(ME_API_PATH, me_patch, methods=["PATCH"]),
        Route(ME_PASSWORD_PATH, me_password, methods=["POST"]),
        Route(ME_USERNAME_PATH, me_username, methods=["POST"]),
        Route(ME_EMAIL_PATH, me_email, methods=["POST"]),
        Route(ME_SECURITY_RAUTHY_PATH, me_security_rauthy_get, methods=["GET"]),
        Route(ME_SECURITY_RAUTHY_PASSKEY_PATH, me_security_rauthy_passkey_delete, methods=["DELETE"]),
        Route(LOCALE_API_PATH, locale_post, methods=["POST"]),
    ]
