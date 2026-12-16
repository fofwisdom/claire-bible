"""Translation of ActivityPub notes and documents for a reader (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md unit ``FNU4``; ``FEDERATION.md`` Section 31).

Routes for an account:

- ``GET /api/translations/state``: what the page needs to show the translation controls (``available``, ``provider``, ``auto``, ``languages``, ``target_language``). A visitor without an account gets no answer (the access rule of the route), and the page shows no control.
- ``PUT /api/translations/preference`` with ``{"auto": "off" | "unlisted" | "not_first"}``: the automatic translation of the account (when the server sends a request to the service without the button). A stored translation needs no request: an automatic request gives it also with ``off``.
- ``POST /api/translations`` with ``{"object": IRI, "part": "post" | "body", "mode": "auto" | "manual"}``: the translation of one stored public object into the first preferred language of the account. The answer is ``{"translated": true, ...fields}`` or ``{"translated": false, "reason"}``. Refusals: 400 ``invalid_request``, 404 ``not_found``, 409 ``translation_not_configured``, 429 ``rate_limited`` and ``daily_limit``, 502 ``translation_failed`` (with ``code``, the code of ``translation.providers.TranslationError``).

Routes for the administrator (the body of the console section ``/admin/translation`` uses them):

- ``GET /api/admin/translation``: the settings without the API key, the use numbers, and the last test.
- ``PUT /api/admin/translation``: a partial update. A change applies at once.
- ``POST /api/admin/translation/test``: one request with a fixed sample text to the selected service.

A change of the administrator and the test need the same origin and a recent authentication. ``api.security.ROUTE_POLICY`` has the access rules.
"""

from __future__ import annotations

import asyncio
import time
from html import escape
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ...i18n import get_locale, t
from ...store import accounts as accounts_store
from ...store import auth_db
from ...store import translation_settings
from ...store import translations as translations_store
from ...store.secrets import SecretError
from ...translation import markup as translation_markup
from ...translation import service as translation_service
from ...translation import sources as translation_sources
from ...translation.providers import ProviderConfig, TranslationClient, TranslationError
from ..principal import Principal, request_principal
from ..security import read_json_body
from .admin import is_admin
from .common import AccountsContext, json_error, not_found, open_auth_db, open_client_db, open_db, require_recent_auth, same_origin
from .console_ui import console_actions, console_card, console_field, console_kv, console_result, time_html

__all__ = ["ADMIN_TRANSLATION_API_PATH", "TRANSLATIONS_API_PATH", "admin_translation_body", "routes"]

TRANSLATIONS_API_PATH = "/api/translations"
TRANSLATIONS_STATE_API_PATH = "/api/translations/state"
TRANSLATIONS_PREFERENCE_API_PATH = "/api/translations/preference"
ADMIN_TRANSLATION_API_PATH = "/api/admin/translation"
ADMIN_TRANSLATION_TEST_API_PATH = "/api/admin/translation/test"
AUDIT_UPDATE = "translation.update"
AUDIT_TEST = "translation.test"

# The sample of the test: an English sentence, or a Korean sentence when the target language is English.
TEST_SAMPLE_EN = "The translation service of this server works."
TEST_SAMPLE_KO = "이 서버의 번역 서비스가 동작합니다."

_NO_STORE = {"Cache-Control": "no-store"}
# The transport of the requests to the services. A test sets it; ``None`` is the network.
_transport: list[Any] = [None]


def set_transport_for_tests(transport: Any) -> None:
    _transport[0] = transport


def _reader_languages(account: accounts_store.Account, settings: Any) -> tuple[str, ...]:
    """The languages that the account reads, the target language first: the preferred list that applies. An account without a list (the server has no default language) reads the interface language of the request."""
    if account.languages:
        return tuple(account.languages)
    return (str(get_locale() or getattr(settings, "ui_lang", "") or "en"),)


def _is_account(principal: Principal) -> bool:
    return principal.account_id is not None and principal.scope != "anonymous"


def _usage(ctx: AccountsContext) -> dict[str, int]:
    client = open_client_db(ctx)
    try:
        return translations_store.usage_summary(client)
    finally:
        client.close()


def _admin_view(ctx: AccountsContext) -> dict[str, Any]:
    conn = open_db(ctx)
    try:
        view = translation_settings.settings_view(conn)
    finally:
        conn.close()
    view["usage"] = _usage(ctx)
    return view


def _test_state_html(last_test: dict[str, Any] | None) -> str:
    if not last_test:
        return f'<span data-translation-test-state="none">{escape(t("console.translation.test.none"))}</span>'
    tested_at = last_test.get("tested_at")
    when = time_html(float(tested_at)) if isinstance(tested_at, (int, float)) else "-"
    if last_test.get("ok"):
        return f'<span class="badge badge-enabled" data-translation-test-state="ok">{escape(t("console.translation.test.ok"))}</span> {when}'
    text = t("console.translation.test.failed", code=str(last_test.get("error_code") or "-"), detail=str(last_test.get("detail") or ""))
    return f'<span class="badge badge-disabled" data-translation-test-state="failed">{escape(text)}</span> {when}'


def admin_translation_body(ctx: AccountsContext) -> tuple[str, dict[str, Any]]:
    """Return the body and the bootstrap data of ``/admin/translation``. ``console_admin.js`` sends the changes."""
    view = _admin_view(ctx)
    usage = view["usage"]
    provider_options = "".join(f'<option value="{name}"{" selected" if view["provider"] == name else ""}>{escape(t(f"console.translation.provider.{name}"))}</option>' for name in translation_settings.PROVIDER_CHOICES)
    key_placeholder = t("console.translation.api_key.set") if view["api_key_set"] else ""
    messages = " ".join(f'data-msg-{name}="{escape(t(f"console.translation.msg.{name}"))}"' for name in ("saved", "nochange", "failed", "testing", "test_ok", "test_failed", "not_configured", "reauth", "network"))
    messages += f' data-msg-passed="{escape(t("console.translation.test.ok"))}"'
    state_kv = console_kv(
        [
            {"label": t("console.translation.state.active"), "value_html": f'<span class="badge {"badge-enabled" if view["provider"] != translation_settings.NO_PROVIDER else "badge-disabled"}" data-translation-field="provider">{escape(t("console.translation.provider." + str(view["provider"])))}</span>'},
            {"label": t("console.translation.state.last_test"), "value_html": _test_state_html(view["last_test"]), "attrs": {"id": "admin-translation-test-state"}},
            (t("console.translation.usage.today"), t("console.translation.usage.value", requests=usage["requests_today"], characters=usage["characters_today"])),
            (t("console.translation.usage.month"), t("console.translation.usage.value", requests=usage["requests_30_days"], characters=usage["characters_30_days"])),
            (t("console.translation.usage.stored"), str(usage["stored_translations"])),
        ]
    )
    state_card = console_card(
        escape(t("console.translation.state.title")),
        state_kv + f'<p class="hint">{escape(t("console.translation.state.hint"))}</p>',
        id="admin-translation-state",
        icon="globe",
        aria_label=t("console.translation.state.title"),
    )

    def _field(name: str, value: str, *, input_type: str = "text", placeholder: str = "", hint: bool = True) -> str:
        return console_field(
            t(f"console.translation.field.{name}"),
            f'<input type="{input_type}" name="{name}" class="pref-input" value="{escape(value)}" placeholder="{escape(placeholder)}" data-translation-initial="{escape(value)}" autocomplete="off" spellcheck="false"/>',
            hint_html=escape(t(f"console.translation.field.{name}_hint")) if hint else "",
        )

    form_fields = (
        '<div class="console-form-grid" style="margin-bottom:12px">'
        + console_field(t("console.translation.field.provider"), f'<select name="provider" class="pref-input" data-translation-initial="{escape(str(view["provider"]))}">{provider_options}</select>', hint_html=escape(t("console.translation.field.provider_hint")))
        + _field("api_key", "", input_type="password", placeholder=key_placeholder)
        + _field("endpoint", view["endpoint"], input_type="url", placeholder="https://libretranslate.example")
        + _field("region", view["region"], placeholder="koreacentral")
        + _field("daily_characters", str(view["daily_characters"]), input_type="number")
        + "</div>"
    )
    settings_form = (
        f'<form id="admin-translation-form" {messages}>'
        + form_fields
        + console_actions(
            f'<button type="submit" class="pref-btn pref-btn-accent">{escape(t("common.action.save"))}</button>'
            f'<button type="button" class="pref-btn" id="admin-translation-test">{escape(t("console.translation.test.run"))}</button>'
        )
        + "</form>"
        + console_result(id="admin-translation-result")
    )
    settings_card = console_card(
        escape(t("console.translation.form.title")),
        settings_form,
        id="admin-translation-settings",
        icon="settings",
        hint_html=escape(t("console.translation.form.hint")),
        aria_label=t("console.translation.form.title"),
    )
    return state_card + settings_card, {"provider": view["provider"]}


def routes(ctx: AccountsContext) -> list[Route]:
    origin = ctx.config.public_origin.rstrip("/")
    limiter = translation_service.RateLimiter()

    def _secret_service() -> Any:
        return translation_settings.secret_service_for(ctx.settings)

    def _account_state(account_id: int) -> tuple[accounts_store.Account, str | None, str] | None:
        """The account, the selected service (``None``: no service), and the automatic translation of the account."""
        conn = open_db(ctx)
        try:
            try:
                account = accounts_store.AccountStore(conn).get(account_id)
            except accounts_store.AccountNotFound:
                return None
            provider = translation_settings.selected_provider(conn)
        finally:
            conn.close()
        client = open_client_db(ctx)
        try:
            mode = translations_store.auto_mode(client, account_id)
        finally:
            client.close()
        return account, provider, mode

    def _state_view(account: accounts_store.Account, provider: str | None, mode: str) -> dict[str, Any]:
        languages = _reader_languages(account, ctx.settings)
        return {"available": provider is not None, "signed_in": True, "provider": provider, "auto": mode, "auto_modes": list(translations_store.AUTO_MODES), "languages": list(languages), "target_language": languages[0]}

    async def state_get(request: Request) -> Response:
        principal = request_principal(request)
        if not _is_account(principal):
            return JSONResponse({"available": False, "signed_in": False}, headers=_NO_STORE)
        assert principal.account_id is not None
        found = await asyncio.to_thread(_account_state, principal.account_id)
        if found is None:
            return JSONResponse({"available": False, "signed_in": False}, headers=_NO_STORE)
        return JSONResponse(_state_view(*found), headers=_NO_STORE)

    async def preference_put(request: Request) -> Response:
        principal = request_principal(request)
        if not _is_account(principal):
            return not_found()
        if not same_origin(request):
            return json_error(403, "forbidden")
        assert principal.account_id is not None
        account_id = principal.account_id
        body = await read_json_body(request)
        if not isinstance(body, dict) or set(body) != {"auto"} or body["auto"] not in translations_store.AUTO_MODES:
            return json_error(400, "invalid_request", fields=["auto"])

        def _execute() -> dict[str, Any] | None:
            client = open_client_db(ctx)
            try:
                translations_store.set_auto_mode(client, account_id, body["auto"])
                client.commit()
            finally:
                client.close()
            found = _account_state(account_id)
            return None if found is None else _state_view(*found)

        view = await asyncio.to_thread(_execute)
        return not_found() if view is None else JSONResponse(view, headers=_NO_STORE)

    async def translate_post(request: Request) -> Response:
        principal = request_principal(request)
        if not _is_account(principal):
            return not_found()
        if not same_origin(request):
            return json_error(403, "forbidden")
        assert principal.account_id is not None
        account_id = principal.account_id
        body = await read_json_body(request)
        if (
            not isinstance(body, dict)
            or set(body) != {"object", "part", "mode"}
            or not isinstance(body.get("object"), str)
            or not body["object"].strip()
            or len(body["object"]) > translation_sources.IRI_MAX_CHARS
            or body.get("part") not in translation_sources.PARTS
            or body.get("mode") not in translation_service.REQUEST_MODES
        ):
            return json_error(400, "invalid_request", fields=["object", "part", "mode"])
        iri = body["object"].strip()

        def _prepare() -> tuple[int, dict[str, Any]] | tuple[translation_sources.Source, tuple[str, ...], str, ProviderConfig | None, int]:
            conn = open_db(ctx)
            try:
                try:
                    account = accounts_store.AccountStore(conn).get(account_id)
                except accounts_store.AccountNotFound:
                    return 404, {"error": "not_found"}
                try:
                    config = translation_settings.active_config(conn, secret_service=_secret_service())
                except (RuntimeError, SecretError, ValueError, KeyError):
                    config = None
                daily = translation_settings.daily_characters(conn)
                client = open_client_db(ctx)
                try:
                    mode = translations_store.auto_mode(client, account_id)
                    source = translation_sources.object_source(conn, client, origin=origin, iri=iri, part=body["part"], reader_account_id=account_id, settings_lang=getattr(ctx.settings, "ui_lang", "") or None)
                finally:
                    client.close()
                if source is None:
                    return 404, {"error": "not_found"}
                return source, _reader_languages(account, ctx.settings), mode, config, daily
            finally:
                conn.close()

        prepared = await asyncio.to_thread(_prepare)
        if isinstance(prepared[0], int):
            return JSONResponse(prepared[1], status_code=prepared[0], headers=_NO_STORE)
        source, languages, auto_mode, config, daily = prepared  # type: ignore[misc]
        try:
            outcome = await translation_service.translate_source(
                source,
                account_id=account_id,
                languages=languages,
                auto_mode=auto_mode,
                request_mode=body["mode"],
                config=config,
                open_client_db=lambda: open_client_db(ctx),
                daily_characters=daily,
                limiter=limiter,
                transport=_transport[0],
                open_db=lambda: open_db(ctx),
                data_dir=ctx.data_dir if ctx.data_dir is not None else ctx.db_file.parent,
            )
        except translation_service.TranslationNotConfigured:
            return JSONResponse({"error": "translation_not_configured"}, status_code=409, headers=_NO_STORE)
        except translation_service.TranslationRefused as exc:
            headers = dict(_NO_STORE)
            if exc.code == "rate_limited":
                headers["Retry-After"] = str(int(translation_service.RATE_WINDOW_SECONDS))
            return JSONResponse({"error": exc.code}, status_code=429, headers=headers)
        except TranslationError as exc:
            # The detail of the service is for the administrator (the test on /admin/translation): a reader gets the code only.
            return JSONResponse({"error": "translation_failed", "code": exc.code}, status_code=502, headers=_NO_STORE)
        if not outcome.translated:
            return JSONResponse({"translated": False, "reason": outcome.reason, "source_language": outcome.source_language, "target_language": outcome.target_language}, headers=_NO_STORE)
        return JSONResponse(
            {"translated": True, "origin": outcome.origin, "provider": outcome.provider, "source_language": outcome.source_language, "target_language": outcome.target_language, "detected": outcome.detected, "cached": outcome.cached, **(outcome.fields or {})},
            headers=_NO_STORE,
        )

    def _change_denied(request: Request) -> Response | None:
        principal = request_principal(request)
        if not is_admin(principal):
            return not_found()
        if not same_origin(request):
            return json_error(403, "forbidden")
        return require_recent_auth(principal)

    def _audit(principal: Any, action: str, detail: dict[str, Any]) -> None:
        auth_conn = open_auth_db(ctx)
        try:
            auth_db.record_admin_audit(auth_conn, actor_account_id=principal.account_id, action=action, detail=detail)
        finally:
            auth_conn.close()

    async def admin_get(request: Request) -> Response:
        if not is_admin(request_principal(request)):
            return not_found()
        return JSONResponse({"translation": await asyncio.to_thread(_admin_view, ctx)}, headers=_NO_STORE)

    async def admin_put(request: Request) -> Response:
        denied = _change_denied(request)
        if denied is not None:
            return denied
        principal = request_principal(request)
        body = await read_json_body(request)
        try:
            update = translation_settings.validate_update(body)
        except translation_settings.TranslationSettingsError as exc:
            return json_error(400, "invalid_request", field=exc.field, detail=str(exc))

        def _execute() -> tuple[int, dict[str, Any]]:
            conn = open_db(ctx)
            try:
                try:
                    # The stored translations stay after a change of the service: a translation of an object is good for each reader, with each service (owner instruction 2026-12-13).
                    translation_settings.set_admin_settings(conn, update, secret_service=_secret_service(), updated_by=principal.account_id)
                except translation_settings.TranslationSettingsError as exc:
                    return 400, {"error": "invalid_request", "field": exc.field, "detail": str(exc)}
            finally:
                conn.close()
            # The audit record has the names of the changed settings, and never the API key.
            _audit(principal, AUDIT_UPDATE, {"changed": sorted(update), **({"provider": update["provider"]} if "provider" in update else {})})
            return 200, {"translation": _admin_view(ctx)}

        status_code, data = await asyncio.to_thread(_execute)
        return JSONResponse(data, status_code=status_code, headers=_NO_STORE)

    async def admin_test_post(request: Request) -> Response:
        denied = _change_denied(request)
        if denied is not None:
            return denied
        principal = request_principal(request)
        assert principal.account_id is not None
        admin_id = principal.account_id

        def _load() -> tuple[ProviderConfig | None, str] | None:
            conn = open_db(ctx)
            try:
                account = accounts_store.AccountStore(conn).get(admin_id)
                return translation_settings.active_config(conn, secret_service=_secret_service()), _reader_languages(account, ctx.settings)[0]
            except (RuntimeError, SecretError, ValueError, KeyError, accounts_store.AccountNotFound):
                return None
            finally:
                conn.close()

        loaded = await asyncio.to_thread(_load)
        if loaded is None:
            return json_error(409, "translation_settings_unreadable")
        config, target = loaded
        if config is None:
            return json_error(409, "translation_not_configured")
        english_target = translation_service.primary(target) == "en"
        sample, sample_language = (TEST_SAMPLE_KO, "ko") if english_target else (TEST_SAMPLE_EN, "en")
        result: dict[str, Any] = {"ok": False, "provider": config.provider, "source_language": sample_language, "target_language": target, "sample": sample, "translated": "", "error_code": None, "detail": "", "tested_at": time.time()}
        try:
            answer = await TranslationClient(config, transport=_transport[0]).translate([translation_markup.plain_to_html(sample)], target=target, source=sample_language)
            result.update(ok=True, translated=translation_markup.html_to_plain(answer[0].text)[:1000])
        except TranslationError as exc:
            result.update(error_code=exc.code, detail=exc.detail[:300])

        def _record() -> None:
            conn = open_db(ctx)
            try:
                translation_settings.record_test_result(conn, result, updated_by=principal.account_id)
            finally:
                conn.close()
            _audit(principal, AUDIT_TEST, {"ok": bool(result["ok"]), "provider": config.provider, "error_code": result["error_code"]})

        await asyncio.to_thread(_record)
        return JSONResponse({"test": result}, headers=_NO_STORE)

    return [
        Route(TRANSLATIONS_STATE_API_PATH, state_get, methods=["GET"]),
        Route(TRANSLATIONS_PREFERENCE_API_PATH, preference_put, methods=["PUT"]),
        Route(TRANSLATIONS_API_PATH, translate_post, methods=["POST"]),
        Route(ADMIN_TRANSLATION_API_PATH, admin_get, methods=["GET"]),
        Route(ADMIN_TRANSLATION_API_PATH, admin_put, methods=["PUT"]),
        Route(ADMIN_TRANSLATION_TEST_API_PATH, admin_test_post, methods=["POST"]),
    ]
