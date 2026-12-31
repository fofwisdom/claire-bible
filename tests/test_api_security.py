"""Starlette 앱 바깥의 웹 보안 계약."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from dataclasses import dataclass
from http.cookies import SimpleCookie
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from claire.api import security
from claire.store import db as dbm
from tests.auth_helpers import issue_oauth_token, issue_session_token

OWNER_TOKEN = "owner-" + "o" * 32
READONLY_TOKEN = "readonly-" + "r" * 32
DEV_HOST = "192.0.2.10:8766"
DEV_ORIGIN = "http://192.0.2.10:8766"
CROSS_ORIGIN = "http://ui.example.test:5173"


def _issue_bearers(tmp_path: Path) -> tuple[str, str]:
    db_file = tmp_path / "claire.db"
    return (
        issue_session_token(db_file, account_id=1, scope="owner"),
        issue_oauth_token(db_file, account_id=1, scope="readonly"),
    )


def _session_credential(scope: str | None):
    """`security._validate_session` 대역이 돌려줄 관리자 세션 자격증명."""
    if scope is None:
        return None
    return security._Credential(
        scope=scope,
        account_id=1,
        server_role="admin",
        credential_id=f"session:test-{scope}",
        authenticated_at=0.0,
    )


def _settings(
    tmp_path: Path,
    *,
    environment: str = "development",
    public_url: str = DEV_ORIGIN,
    cors_allowed_origins: str = CROSS_ORIGIN,
) -> SimpleNamespace:
    return SimpleNamespace(
        environment=environment,
        public_url=public_url,
        cors_allowed_origins=cors_allowed_origins,
        db_file=tmp_path / "claire.db",
    )


async def _endpoint(request: Request) -> JSONResponse:
    payload = None
    if request.url.path == "/search":
        payload = await security.read_json_body(request)
    return JSONResponse(
        {
            "scope": security.request_auth_scope(request),
            "path": request.url.path,
            "payload": payload,
        }
    )


def _inner_app() -> Starlette:
    return Starlette(
        routes=[
            Route("/", _endpoint, methods=["GET"]),
            Route("/health", _endpoint, methods=["GET"]),
            Route("/p/presentation", _endpoint, methods=["GET"]),
            Route("/image", _endpoint, methods=["GET"]),
            Route("/reference", _endpoint, methods=["GET"]),
            Route("/openapi.yaml", _endpoint, methods=["GET"]),
            Route("/graph", _endpoint, methods=["GET"]),
            Route("/whoami", _endpoint, methods=["GET"]),
            Route("/search", _endpoint, methods=["POST"]),
            Route("/ingest", _endpoint, methods=["POST"]),
            Route("/document/seen", _endpoint, methods=["POST"]),
            Route("/document/hide", _endpoint, methods=["POST"]),
            Route("/share", _endpoint, methods=["POST"]),
        ]
    )


@dataclass
class _Result:
    status: int
    headers: list[tuple[bytes, bytes]]
    body: bytes

    def header_values(self, name: str) -> list[str]:
        wanted = name.lower().encode("ascii")
        return [
            value.decode("latin-1")
            for key, value in self.headers
            if key.lower() == wanted
        ]

    def header(self, name: str) -> str | None:
        values = self.header_values(name)
        return values[-1] if values else None

    def json(self) -> dict:
        return json.loads(self.body)


async def _call(
    app,
    path: str,
    *,
    method: str = "GET",
    query: str = "",
    headers: Iterable[tuple[str, str]] = (),
    body: bytes = b"",
    default_host: bool = True,
) -> _Result:
    raw_headers = [
        (name.lower().encode("ascii"), value.encode("latin-1"))
        for name, value in headers
    ]
    if default_host and not any(name == b"host" for name, _ in raw_headers):
        raw_headers.insert(0, (b"host", DEV_HOST.encode("ascii")))
    messages: list[dict] = []
    received = False

    async def receive() -> dict:
        nonlocal received
        if not received:
            received = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        messages.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": query.encode("ascii"),
        "root_path": "",
        "headers": raw_headers,
        "client": ("198.51.100.20", 50000),
        "server": ("192.0.2.10", 8766),
        "state": {},
    }
    await app(scope, receive, send)
    start = next(message for message in messages if message["type"] == "http.response.start")
    response_body = b"".join(
        message.get("body", b"")
        for message in messages
        if message["type"] == "http.response.body"
    )
    return _Result(start["status"], list(start.get("headers", [])), response_body)


def test_runtime_config_validates_environment_url_origins_and_cookie_mode(tmp_path):
    dev = security.WebRuntimeConfig.from_settings(_settings(tmp_path))
    assert dev.environment == "development"
    assert dev.expected_authority == DEV_HOST
    assert dev.public_origin == DEV_ORIGIN
    assert dev.cors_allowed_origins == {CROSS_ORIGIN}
    assert dev.secure_cookie is False

    prod = security.WebRuntimeConfig.from_settings(
        _settings(
            tmp_path,
            environment="production",
            public_url="https://claire.example.test",
            cors_allowed_origins="https://client.example.test",
        )
    )
    assert prod.expected_authority == "claire.example.test"
    assert prod.secure_cookie is True

    default_port = security.WebRuntimeConfig.from_settings(
        _settings(
            tmp_path,
            environment="production",
            public_url="https://claire.example.test:443/",
            cors_allowed_origins="https://client.example.test:443",
        )
    )
    assert default_port.expected_authority == "claire.example.test"
    assert default_port.public_origin == "https://claire.example.test"
    assert default_port.cors_allowed_origins == {"https://client.example.test"}

    dev_test_domain = security.WebRuntimeConfig.from_settings(_settings(tmp_path, public_url="https://a.claire.test/"))
    assert dev_test_domain.expected_authority == "a.claire.test"
    assert dev_test_domain.public_origin == "https://a.claire.test"
    assert dev_test_domain.secure_cookie is False

    fqdn_settings = _settings(tmp_path, public_url="")
    fqdn_settings.fqdn = "b.claire.test"
    dev_test_fqdn = security.WebRuntimeConfig.from_settings(fqdn_settings)
    assert dev_test_fqdn.expected_authority == "b.claire.test"
    assert dev_test_fqdn.public_origin == "https://b.claire.test"
    assert dev_test_fqdn.secure_cookie is False


@pytest.mark.parametrize(
    ("change", "match"),
    [
        ({"environment": ""}, "CLAIRE_ENVIRONMENT"),
        ({"environment": "staging"}, "CLAIRE_ENVIRONMENT"),
        ({"environment": " Development "}, "canonical lowercase"),
        ({"public_url": "https://192.0.2.10"}, "development public URL"),
        ({"public_url": "http://a.claire.test/"}, "development public URL"),
        ({"public_url": "https://test/"}, "development public URL"),
        ({"public_url": "https://claire.example.com/"}, "development public URL"),
        ({"public_url": "http://192.0.2.10:0"}, "port"),
        (
            {
                "environment": "production",
                "public_url": "http://claire.example.test",
                "cors_allowed_origins": "",
            },
            "must use https",
        ),
        ({"cors_allowed_origins": "*"}, "wildcard"),
        ({"cors_allowed_origins": f"{CROSS_ORIGIN}/"}, "trailing slash"),
    ],
)
def test_runtime_config_rejects_unsafe_values(tmp_path, change, match):
    values = vars(_settings(tmp_path)).copy()
    values.update(change)
    with pytest.raises(ValueError, match=match):
        security.WebRuntimeConfig.from_settings(SimpleNamespace(**values))


def test_route_policy_is_exact_method_path_matrix_with_explicit_head():
    public_get = {
        "/health",
        # The one-time setup link of the first administrator: the token of the link is the credential.
        "/setup/link",
        "/robots.txt",
        "/ns",
        "/ns/v1",
        "/ns/v2",
        "/ns/v3",
        "/sitemap.xml",
        # Activity Intents of the home server of a visitor (FEP-3b86)
        "/api/federation/intents",
        "/media/federation/{media_id}",
        "/media/federation/{media_id}/poster",
        "/media/remote/{url_hash}",
        "/media/scribe/{media_id}",
        "/favicon.ico",
        "/favicon.svg",
        "/apple-touch-icon.png",
        "/apple-touch-icon-precomposed.png",
        "/manifest.json",
        "/site.webmanifest",
        "/browserconfig.xml",
        "/sw.js",
        "/icon",
        "/font",
        "/fonts/NotoSansKR-Regular.woff2",
        "/fonts/NotoSansKR-Bold.woff2",
        "/fonts/NotoSerifKR-Regular.woff2",
        "/fonts/NotoSerifKR-Bold.woff2",
        "/fonts/D2Coding.woff2",
        "/fonts/D2CodingBold.woff2",
        "/silvercord/{token}",
        "/silvercord/{token}/graph",
        "/silvercord/{token}/renditions/{template}",
        "/silvercord/{token}/renditions/remote/{key}",
        "/silvercord/{token}/opinions",
        "/silvercord/{token}/renditions/{template}/opinions",
        "/silvercord/{token}/opinions/{key}",
        "/silvercord/{token}/renditions/{template}/opinions/{key}",
        "/silvercord/{token}/renditions/remote/{key}/opinions",
        "/silvercord/{token}/renditions/remote/{rkey}/opinions/{key}",
        "/silvercord/{token}/workspace",
        "/silvercord/{token}/raw",
        "/silvercord/{token}/export/{format}",
        "/entity/{token}",
        "/p/presentation",
        "/image",
        "/images/{filename:path}",
        "/p/images/{filename:path}",
        "/static/locales/{path:path}",
        "/static/{path:path}",
        "/support/bundle/{token}",
        "/support/graph-bundle/{token}",
        "/openapi/v1.json",
        "/openapi.yaml",
        "/.well-known/oauth-protected-resource",
        "/.well-known/oauth-protected-resource/mcp",
        "/.well-known/oauth-authorization-server",
        "/oauth/authorize",
        "/device",
        "/login",
        "/invite/{code}",
        "/directory",
        "/tags/{tag}",
        "/about",
        "/home-profile",
        "/home-timeline",
        "/home-followers",
        "/home-following",
        "/followers",
        "/following",
        "/posts/{post_id}/thread",
        "/posts/{post_id}/thread/{key}",
        "/auth/oidc/{id}/start",
        "/auth/oidc/{id}/callback",
        "/auth/oidc/signup",
    }
    public_post = {
        "/oauth/register",
        "/oauth/authorize",
        "/oauth/token",
        "/oauth/revoke",
        "/oauth/device_authorization",
        "/device",
        "/login",
        "/logout",
        "/api/locale",
        "/api/ui-style",
        "/invite/{code}",
        "/auth/oidc/signup",
        "/auth/oidc/{id}/backchannel-logout",
    }
    read_get = {
        "/",
        "/whoami",
        "/stats",
        "/graph",
        "/entities",
        "/node",
        "/documents",
        "/document",
        "/document/presentation",
        "/document/presentation/adoc",
        "/resolution/decisions",
        "/ingest/active",
        "/mcp",
        "/kb",
        "/members",
        "/submissions",
        "/api/reputation",
        "/api/me/pair-review/items",
        "/api/me/pair-review/stats",
        "/api/auto-rule",
        "/api/seed-entities/search",
        "/api/kb/similar",
        "/api/kb/remote-grants",
        "/api/contributions",
        "/api/contribution-blocks",
        "/api/mutual-collaborations",
        "/submissions/{number}",
        "/contributions",
        "/themes",
        "/api/syndication/dispatches",
        "/api/client-extraction/spec",
        "/reference",
        "/api/accounts/search",
        "/api/me/agents",
        "/cases",
        "/cases/{case_id}",
        "/cases/{case_id}/digest",
        "/cases/{case_id}/synthesis",
        "/cases/{case_id}/guardrails",
        "/timeline",
        "/timeline/permissions",
        "/events/stream",
        "/events/inbox",
    }
    read_post = {"/search", "/mcp", "/share", "/entities/{entity_id}/share", "/api/interaction-timing"}
    # SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 6.6 route review: ``write`` replaces ``collaborator``; presentations need ``owner``.
    write_post = {
        "/ingest",
        "/submissions",
        "/contributions",
        "/contributions/{number}/retry",
        "/ingest-stream",
        "/reingest",
        "/reingest-stream",
        "/regenerate",
        "/regenerate-stream",
        "/api/syndication/dispatch",
        "/api/federation/publish",
        "/api/federation/withdraw",
        "/api/client-extraction/stage",
        "/api/client-extraction/sources/{document_id}/claim",
        "/api/client-extraction/sources/{document_id}/renew",
        "/api/client-extraction/sources/{document_id}/release",
        "/api/client-extraction/sources/{document_id}/submit",
        "/cases",
        "/cases/{case_id}/items",
        "/cases/{case_id}/research",
        "/cases/{case_id}/synthesis",
        "/timeline",
        "/timeline/media",
        "/timeline/{post_id}/react",
        "/events/ack",
    }
    write_methods = {
        ("DELETE", "/share"),
        ("DELETE", "/entities/{entity_id}/share"),
        ("DELETE", "/contributions/{number}"),
        ("GET", "/api/client-extraction/sources"),
        ("HEAD", "/api/client-extraction/sources"),
        ("GET", "/api/client-extraction/sources/{document_id}"),
        ("HEAD", "/api/client-extraction/sources/{document_id}"),
        # PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV1: the preview of a publish has the callers of the publish.
        ("GET", "/api/federation/publish-preview"),
        ("HEAD", "/api/federation/publish-preview"),
        ("PATCH", "/cases/{case_id}"),
    }
    owner_post = {
        "/api/auto-rule/dry-run",
        "/api/mutual-collaborations",
        "/document/presentation/generate",
        "/document/presentation/compose",
        "/document/presentation/compile",
        "/document/seen",
        "/document/pin",
        "/document/hide",
        "/document/title",
        "/document/purge",
        "/synthesize",
        "/research",
        "/entity/primary-label",
        "/support/graph-bundle",
        "/kb",
        "/contributions/{number}/remove",
        "/curations",
        "/membership",
        "/resolution/rollback",
        "/setup",
        "/api/auth/reauth",
        "/api/auth/reauth/oidc/{id}/start",
        "/api/me/password",
        "/api/me/username",
        "/api/me/email",
        "/api/me/agents",
        "/members/bulk",
        "/scribe-federation/terminate",
        "/webhooks",
        "/webhooks/{webhook_id}/rotate-secret",
        "/api/v1/me/oauth/grants",
    }
    owner_methods = {
        ("PUT", "/api/me/pair-review/items/{item_id}/verdict"),
        ("DELETE", "/api/me/pair-review/items/{item_id}/verdict"),
        ("PUT", "/api/auto-rule"),
        ("PUT", "/api/contribution-blocks/{document}"),
        ("DELETE", "/api/contribution-blocks/{document}"),
        ("PUT", "/api/mutual-collaborations/{account}"),
        ("DELETE", "/api/mutual-collaborations/{account}"),
        ("PUT", "/document/presentation/adoc"),
        ("PATCH", "/"),
        ("DELETE", "/"),
        ("DELETE", "/membership"),
        ("PATCH", "/members/{account}"),
        ("GET", "/moderation-log"),
        ("HEAD", "/moderation-log"),
        ("GET", "/auto-denials"),
        ("HEAD", "/auto-denials"),
        ("PUT", "/auto-denials/{account}"),
        ("DELETE", "/auto-denials/{account}"),
        ("GET", "/remote-sources"),
        ("HEAD", "/remote-sources"),
        ("GET", "/remote-collaborators"),
        ("HEAD", "/remote-collaborators"),
        ("POST", "/remote-collaborators"),
        ("DELETE", "/remote-collaborators/{grant}"),
        ("PATCH", "/contributions/{number}"),
        *(
            (method, path)
            for path in ("/setup", "/api/me", "/syndication", "/api/syndication/mediation")
            for method in ("GET", "HEAD")
        ),
        ("POST", "/api/syndication/link-preview"),
        ("PATCH", "/api/me"),
        *((method, "/api/me/provider-keys") for method in ("GET", "HEAD", "PUT", "PATCH", "DELETE")),
        ("POST", "/api/me/provider-keys/verify"),
        ("POST", "/api/me/identities/oidc/{id}/start"),
        ("GET", "/api/me/identities"),
        ("HEAD", "/api/me/identities"),
        ("DELETE", "/api/me/identities/oidc/{id}"),
        ("PATCH", "/api/me/agents/{agent_id}"),
        ("DELETE", "/api/me/agents/{agent_id}"),
        ("DELETE", "/cases/{case_id}/items/{item_kind}/{item_id}"),
        ("PATCH", "/cases/{case_id}/guardrails"),
        ("GET", "/webhooks"),
        ("HEAD", "/webhooks"),
        ("PATCH", "/webhooks/{webhook_id}"),
        ("DELETE", "/webhooks/{webhook_id}"),
        ("GET", "/webhooks/{webhook_id}/deliveries"),
        ("HEAD", "/webhooks/{webhook_id}/deliveries"),
        *((method, "/api/v1/me/oauth/grants") for method in ("GET", "HEAD", "POST", "DELETE")),
        *((method, "/api/invites") for method in ("GET", "HEAD", "POST", "PATCH")),
        # 통합 콘솔 settings/ 영역 (D1–D3)
        *(
            (method, path)
            for path in (
                "/settings",
                "/account",
                "/account/profile",
                "/account/security",
                "/account/invites",
                "/account/providers",
                "/settings/kb",
                "/settings/reader",
                "/settings/feeds",
                "/settings/tags",
                "/settings/rules",
                "/settings/opml",
                "/account/mcp",
                "/account/webmcp",
                "/account/agents",
                "/account/telegram",
                "/account/notifications",
                "/support/bundles",
                "/support/pipeline",
                "/account/backups",
                "/account/federation",
                "/api/federation/status",
                "/api/federation/followers",
                "/api/federation/following",
            )
            for method in ("GET", "HEAD")
        ),
        ("DELETE", "/api/federation/followers"),
        ("POST", "/api/federation/following"),
        ("DELETE", "/api/federation/following/{following_id}"),
        *((m, "/api/federation/timeline") for m in ("GET", "HEAD")),
        *((m, "/api/federation/timeline/{item_id}") for m in ("GET", "HEAD", "PATCH")),
        ("POST", "/api/federation/timeline/{item_id}/ingest"),
        ("POST", "/api/federation/timeline/{item_id}/context"),
        *((m, "/render/remote/{item_id}") for m in ("GET", "HEAD")),
        *((m, "/api/federation/objects") for m in ("GET", "HEAD")),
        # Outbound interactions (FP4-9)
        ("POST", "/api/federation/notes"),
        *((m, "/api/federation/notes/{note_id}") for m in ("PATCH", "DELETE")),
        *((m, "/api/federation/notes/{note_id}/pin") for m in ("POST", "DELETE")),
        *((m, "/api/federation/mention-suggestions") for m in ("GET", "HEAD")),
        *((m, "/api/federation/kb-targets") for m in ("GET", "HEAD")),
        *((m, "/api/federation/timeline/{item_id}/favourite") for m in ("POST", "DELETE")),
        ("POST", "/api/renditions/plus-one"),
        ("POST", "/api/federation/opinions/hide"),
        ("POST", "/api/federation/opinions/item"),
        ("POST", "/api/federation/objects/{object_id}/opinions"),
        *((m, "/api/federation/timeline/{item_id}/boost") for m in ("POST", "DELETE")),
        ("POST", "/api/federation/timeline/{item_id}/vote"),
        ("POST", "/api/federation/posts/states"),
        ("POST", "/api/federation/posts/item"),
        ("POST", "/api/federation/lookup"),
        # Translation of a stored public object (unit FNU4)
        *((m, "/api/translations/state") for m in ("GET", "HEAD")),
        ("PUT", "/api/translations/preference"),
        ("POST", "/api/translations"),
        # Moderation blocks and outbound reports (FNU2b)
        *((m, "/api/account/federation/blocks") for m in ("GET", "HEAD", "POST")),
        ("DELETE", "/api/account/federation/blocks/{block_id}"),
        ("GET", "/api/account/federation/portable"),
        ("HEAD", "/api/account/federation/portable"),
        ("PATCH", "/api/account/federation/portable"),
        ("POST", "/api/account/federation/portable/export"),
        ("POST", "/api/account/federation/portable/import"),
        ("POST", "/api/account/federation/portable/move"),
        ("POST", "/api/account/federation/portable/unlock"),
        ("POST", "/api/federation/reports"),
        # Profile media & note image uploads (FNU2c-1)
        *((m, "/api/account/profile") for m in ("GET", "HEAD")),
        ("PATCH", "/api/account/profile"),
        *((m, "/api/account/profile/avatar") for m in ("POST", "DELETE")),
        *((m, "/api/account/profile/header") for m in ("POST", "DELETE")),
        ("POST", "/api/federation/media"),
        *((m, "/api/federation/media/{media_id}") for m in ("GET", "HEAD", "PATCH")),
        # Quotes (FP4-9Q)
        *((m, "/api/federation/quotes") for m in ("GET", "HEAD")),
        ("PATCH", "/api/federation/quotes/{quote_id}"),
        # Lists, saved social views, direct conversations, social activity, and read markers
        *((m, "/api/federation/lists") for m in ("GET", "HEAD", "POST")),
        *((m, "/api/federation/lists/{list_id}") for m in ("GET", "HEAD", "PATCH", "DELETE")),
        *((m, "/api/federation/lists/{list_id}/members") for m in ("GET", "HEAD", "POST", "DELETE")),
        *((m, "/api/federation/saved-views") for m in ("GET", "HEAD", "POST")),
        *((m, "/api/federation/saved-views/{view_id}") for m in ("PATCH", "DELETE")),
        *((m, "/api/federation/conversations") for m in ("GET", "HEAD")),
        ("POST", "/api/federation/conversations/{conversation_id}/read"),
        ("DELETE", "/api/federation/conversations/{conversation_id}"),
        *((m, "/api/federation/activity") for m in ("GET", "HEAD")),
        *((m, "/api/federation/markers") for m in ("GET", "HEAD", "POST")),
        # 유저 단위 기능 (텔레그램 봇·서포트 번들·데이터 번들·백업)
        *((method, "/api/me/telegram") for method in ("GET", "HEAD", "PUT", "PATCH", "DELETE")),
        # Notifications and Web Push of the account (PWA_NOTIFICATION_DESIGN.md PN5)
        *((method, path) for path in ("/api/me/notifications", "/api/me/push") for method in ("GET", "HEAD")),
        ("POST", "/api/me/notifications/read"),
        ("POST", "/api/me/push/subscriptions"),
        ("DELETE", "/api/me/push/subscriptions"),
        ("PUT", "/api/me/push/kinds/{kind}"),
        ("POST", "/api/me/push/test"),
        ("GET", "/api/me/job-queue"),
        ("HEAD", "/api/me/job-queue"),
        ("POST", "/api/me/job-queue/{inbox_id}/retry"),
        ("POST", "/api/me/job-queue/{inbox_id}/cancel"),
        ("POST", "/api/me/job-queue/jobs/{job_id}/cancel"),
        ("POST", "/api/me/job-queue/renditions/{job_id}/retry"),
        ("POST", "/api/me/job-queue/renditions/{job_id}/cancel"),
        *(
            (method, path)
            for path in ("/api/me/data-bundles", "/api/me/backups")
            for method in ("GET", "HEAD", "POST", "DELETE")
        ),
        *((method, "/api/support/bundles") for method in ("GET", "HEAD", "POST")),
        ("DELETE", "/api/support/bundles/{bundle_id}"),
        *((method, "/api/me/backups/download") for method in ("GET", "HEAD")),
        ("PUT", "/api/me/backups/policy"),
        # Account feeds (FP4-F1, FP4-F2)
        *((method, "/api/feeds") for method in ("GET", "HEAD", "POST", "DELETE")),
        ("POST", "/api/feeds/poll"),
        *((method, "/api/feeds/opml") for method in ("GET", "HEAD", "POST")),
        *((method, "/api/feeds/items") for method in ("GET", "HEAD", "PATCH")),
        # Feed view (FP4-F3)
        *((method, "/api/feeds/items/{item_id}") for method in ("GET", "HEAD")),
        ("POST", "/api/feeds/items/{item_id}/ingest"),
        ("POST", "/api/feeds/discover"),
        *((method, "/render/feed/{item_id}") for method in ("GET", "HEAD")),
    }
    # §9.1: owner 범위 + 관리자 계정만. 그 밖에는 404.
    admin_methods = {
        *(
            (method, path)
            for path in ("/providers", "/limits")
            for method in ("GET", "HEAD", "POST", "PATCH")
        ),
        ("GET", "/providers/models"),
        ("HEAD", "/providers/models"),
        ("POST", "/providers/models/refresh"),
        ("POST", "/providers/test"),
        ("POST", "/providers/check"),
        *((method, "/api/admin/kb/{number}/moderators/{account}") for method in ("PUT", "DELETE")),
        ("POST", "/api/admin/kb/{number}/worldview-override"),
        *((m, "/api/admin/reputations") for m in ("GET", "HEAD")), ("PUT", "/api/admin/reputations/settings"),
        *((m, "/api/admin/expansion/shadow") for m in ("GET", "HEAD")), ("PUT", "/api/admin/expansion/shadow/{record_id}/verdict"),
        *((m, "/api/admin/pair-review/report") for m in ("GET", "HEAD")),
        *((m, "/api/admin/auto-contribution") for m in ("GET", "HEAD", "PUT")),
        *((m, "/api/admin/themes") for m in ("GET", "HEAD", "POST")), ("PUT", "/api/admin/themes/settings"), ("POST", "/api/admin/themes/judge"), ("PATCH", "/api/admin/themes/{number}"), ("DELETE", "/api/admin/themes/{number}"), ("PUT", "/api/admin/themes/{number}/knowledge-bases/{kb}"), ("PUT", "/api/admin/themes/{number}/remote-knowledge-bases/{remote_id}"), ("POST", "/api/admin/themes/{number}/merge"),
        *(
            (method, path)
            for path in (
                "/admin/accounts",
                "/api/admin/accounts",
                "/api/admin/accounts/signup-trace",
                "/admin/server",
                "/api/admin/server",
                "/api/admin/federation",
                "/api/admin/federation/reading",
                "/admin/federation",
                "/admin/idp",
                "/api/admin/idp",
            )
            for method in ("GET", "HEAD")
        ),
        ("PUT", "/api/admin/federation/reading"),
        # FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 10 (unit FS7): the known servers and their moderation rules.
        *((m, "/api/admin/federation/servers") for m in ("GET", "HEAD", "POST")),
        *((m, "/api/admin/federation/servers/{domain}") for m in ("GET", "HEAD")),
        *((m, "/api/admin/federation/servers/{domain}/moderation") for m in ("PUT", "DELETE")),
        *(("POST", "/api/admin/federation/servers/{domain}/" + action) for action in ("delivery-restart", "read", "purge")),
        *((m, "/api/admin/federation/private-allowlist") for m in ("GET", "HEAD", "POST")),
        ("POST", "/api/admin/federation/private-allowlist/discover"),
        ("DELETE", "/api/admin/federation/private-allowlist/blocked"),
        ("DELETE", "/api/admin/federation/private-allowlist/blocked/{host}"),
        *((m, "/api/admin/federation/private-allowlist/{host}") for m in ("PATCH", "DELETE")),
        *((m, "/api/admin/federation/reports") for m in ("GET", "HEAD")),
        ("POST", "/api/admin/federation/reports/{report_id}/resolve"),
        ("POST", "/api/admin/federation/reports/{report_id}/dismiss"),
        # Knowledge federation (unit KF1): the inbox journal.
        *((m, p) for p in ("/api/admin/federation/journal", "/api/admin/federation/journal/{entry_id}") for m in ("GET", "HEAD")),
        ("POST", "/api/admin/federation/journal/{entry_id}/replay"),
        ("POST", "/api/admin/server/mode"),
        ("POST", "/api/admin/server/invites"),
        ("PUT", "/api/admin/server/languages"),
        ("PUT", "/api/admin/server/log-retention"),
        *((method, "/api/admin/server/crawling") for method in ("GET", "HEAD", "PUT")),
        # LABORATORY_DESIGN.md: the laboratory area and its API.
        *((m, p) for p in ("/laboratory", "/laboratory/measurements", "/laboratory/shadows", "/api/admin/laboratory/runs", "/api/admin/laboratory/runs/{run_id}") for m in ("GET", "HEAD")),
        ("DELETE", "/api/admin/laboratory/runs/{run_id}"),
        ("POST", "/api/admin/laboratory/stt-hints"),
        *((m, "/api/admin/laboratory/decisions-shadow") for m in ("GET", "HEAD", "PUT")),
        ("PATCH", "/api/admin/accounts"),
        ("POST", "/api/admin/accounts/email"),
        ("GET", "/api/admin/usernames/retired"),
        ("HEAD", "/api/admin/usernames/retired"),
        ("POST", "/api/admin/usernames/release"),
        *((method, "/api/admin/server-tier") for method in ("GET", "HEAD", "PUT", "PATCH")),
        ("PUT", "/api/admin/idp"),
        ("PUT", "/api/admin/idp/{id}/secret"),
        ("DELETE", "/api/admin/idp/{id}/secret"),
        ("POST", "/api/admin/idp/{id}/check"),
        ("POST", "/api/admin/idp/{id}/migrate-issuer"),
        # 통합 콘솔 admin/ 영역 (D1–D3)
        *(
            (method, path)
            for path in (
                "/admin",
                "/admin/providers",
                "/admin/limits",
                "/admin/audit",
                "/admin/mcp",
                "/admin/webmcp",
                "/api/admin/mcp/telemetry",
                "/admin/backups",
                "/api/admin/account-backups",
                "/admin/storage",
                "/api/admin/storage",
                "/admin/translation",
                "/api/admin/translation",
                "/admin/graph",
                "/api/admin/graph/overview",
                "/api/admin/graph/references",
                "/api/admin/graph/tbox/schema",
                "/api/admin/alias-correction/settings",
                "/api/admin/alias-correction/report",
                "/api/admin/alias-correction/cases",
                "/api/admin/graph/document-merge/settings",
                "/api/admin/graph/document-merge/report",
                "/api/admin/graph/document-merge/proposals",
                "/admin/plugins",
                "/api/admin/plugins",
                "/api/admin/plugin-submissions",
                "/api/admin/plugin-submissions/{id}",
            )
            for method in ("GET", "HEAD")
        ),
        ("POST", "/api/admin/account-backups/restore"),
        ("PUT", "/api/admin/storage"),
        ("POST", "/api/admin/storage/test"),
        ("PUT", "/api/admin/translation"),
        ("POST", "/api/admin/translation/test"),
        ("POST", "/api/admin/graph/references/cleanup"),
        ("POST", "/api/admin/graph/tbox/reconcile"),
        ("PATCH", "/api/admin/graph/propositions/{prop_id}"),
        ("PUT", "/api/admin/alias-correction/settings"),
        ("POST", "/api/admin/alias-correction/sweep"),
        ("PUT", "/api/admin/graph/document-merge/settings"),
        ("POST", "/api/admin/graph/document-merge/sweep"),
        ("PUT", "/api/admin/plugins"),
        ("PUT", "/api/admin/plugins/{id}"),
        ("PUT", "/api/admin/server/ui-style"),
        ("DELETE", "/api/admin/plugins/{id}"),
        ("POST", "/api/admin/plugin-submissions/{id}/review"),
        ("POST", "/api/admin/plugin-submissions/{id}/approve"),
        ("POST", "/api/admin/plugin-submissions/{id}/reject"),
        ("GET", "/openapi/admin.json"),
        ("HEAD", "/openapi/admin.json"),
    }
    from claire.api.mastodon_api.routes import ROUTE_KEYS as MASTODON_API_ROUTE_KEYS
    from claire.api.v1 import V1_ROUTE_POLICY

    expected = {
        **{
            (method, path): "public"
            for path in public_get
            for method in ("GET", "HEAD")
        },
        **{("POST", path): "public" for path in public_post},
        **{
            (method, path): "read"
            for path in read_get
            for method in ("GET", "HEAD")
        },
        **{("POST", path): "read" for path in read_post},
        **{("POST", path): "write" for path in write_post},
        **{key: "write" for key in write_methods},
        **{("POST", path): "owner" for path in owner_post},
        **{key: "owner" for key in owner_methods},
        ("GET", "/openapi/account.json"): "owner",
        ("HEAD", "/openapi/account.json"): "owner",
        **{key: "admin" for key in admin_methods},
        **{key: rule.access for key, rule in V1_ROUTE_POLICY.items()},
        # The Mastodon-compatible client API (unit FNU5): public in the table, and the handler checks the token of that API. A GET route has its HEAD entry.
        **{(m, path): "public" for method, path in MASTODON_API_ROUTE_KEYS for m in ((method, "HEAD") if method == "GET" else (method,))},
    }

    assert {
        key: rule.access for key, rule in security.ROUTE_POLICY.items()
    } == expected
    assert len(security.ROUTE_POLICY) == len(expected)
    # §9.1 surfaces and modes (full table in tests/test_route_surface_contract.py). Network mode only: the routes for more than one account (invites). The key routes are in the two modes because the server administrator has a personal key (keys.py limits members to network mode). ActivityPub is the same in the two modes (KNOWLEDGE_FEDERATION_DESIGN.md Section 15 rule 5).
    network_only_keys = {
        *((m, "/invite/{code}") for m in ("GET", "HEAD", "POST")),
        *((m, "/auth/oidc/signup") for m in ("GET", "HEAD", "POST")),
        *((m, "/api/invites") for m in ("GET", "HEAD", "POST", "PATCH")),
    }
    assert {k for k, r in security.ROUTE_POLICY.items() if r.modes != security.ALL_MODES} == network_only_keys
    assert all(r.modes in (security.ALL_MODES, security.NETWORK_ONLY) for r in security.ROUTE_POLICY.values())
    surfaces = {key: rule.surface for key, rule in security.ROUTE_POLICY.items()}
    assert surfaces[("GET", "/")] == "root"
    assert surfaces[("GET", "/graph")] == "namespaced"
    assert surfaces[("GET", "/static/{path:path}")] == "system"
    assert surfaces[("GET", "/admin/accounts")] == "system"


@pytest.mark.asyncio
async def test_host_is_exact_and_forwarded_headers_are_ignored(tmp_path):
    app = security.wrap_web_app(_inner_app(), _settings(tmp_path))

    assert (await _call(app, "/health")).status == 200
    assert (
        await _call(app, "/health", headers=[("Host", "192.0.2.11:8766")])
    ).status == 421
    assert (
        await _call(
            app,
            "/health",
            headers=[
                ("Host", "192.0.2.11:8766"),
                ("X-Forwarded-Host", DEV_HOST),
            ],
        )
    ).status == 421


@pytest.mark.asyncio
async def test_missing_duplicate_and_malformed_host_are_400(tmp_path):
    app = security.wrap_web_app(_inner_app(), _settings(tmp_path))

    assert (await _call(app, "/health", default_host=False)).status == 400
    duplicate = await _call(
        app,
        "/health",
        headers=[("Host", DEV_HOST), ("Host", DEV_HOST)],
        default_host=False,
    )
    assert duplicate.status == 400
    for host in ("bad host", "user@example.test", "192.0.2.10:70000", "example.test."):
        assert (
            await _call(app, "/health", headers=[("Host", host)], default_host=False)
        ).status == 400


@pytest.mark.asyncio
async def test_public_read_and_owner_route_policy(tmp_path):
    app = security.wrap_web_app(_inner_app(), _settings(tmp_path))

    public = await _call(app, "/health")
    assert public.status == 200 and public.json()["scope"] == "public"
    anon_read = await _call(app, "/graph")
    assert anon_read.status == 200 and anon_read.json()["scope"] == "anonymous"
    assert anon_read.header("cache-control") == "no-store"
    unauthenticated_owner = await _call(app, "/syndication")
    assert unauthenticated_owner.status == 404
    assert unauthenticated_owner.header("cache-control") == "no-store"

    owner_tok, readonly_tok = _issue_bearers(tmp_path)
    owner_headers = [("Authorization", f"Bearer {owner_tok}")]
    readonly_headers = [("Authorization", f"Bearer {readonly_tok}")]
    owner_read = await _call(app, "/graph", headers=owner_headers)
    readonly_read = await _call(app, "/graph", headers=readonly_headers)
    assert owner_read.status == 200 and owner_read.json()["scope"] == "owner"
    assert readonly_read.status == 200 and readonly_read.json()["scope"] == "readonly"
    assert owner_read.header("cache-control") == "no-store"
    assert readonly_read.header("cache-control") == "no-store"
    assert public.header("cache-control") is None
    # A credential of the account whose scope is too small gets 403 on a knowledge base route (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 6.6).
    assert (await _call(app, "/ingest", method="POST", headers=readonly_headers)).status == 403
    assert (await _call(app, "/ingest", method="POST", headers=owner_headers)).status == 200
    assert (
        await _call(app, "/document/seen", method="POST", headers=owner_headers)
    ).status == 200
    assert (
        await _call(app, "/dedup/scan", method="POST", headers=owner_headers)
    ).status == 404
    assert (
        await _call(app, "/dedup/merge", method="POST", headers=owner_headers)
    ).status == 404
    assert (
        await _call(app, "/graph", headers=[("X-Token", OWNER_TOKEN)])
    ).status == 404
    assert all(path != "/auth/request" for _method, path in security.ROUTE_POLICY)
    assert all(path != "/auth/poll" for _method, path in security.ROUTE_POLICY)


@pytest.mark.asyncio
async def test_anonymous_readonly_allows_only_exact_read_pairs_same_or_no_origin(
    tmp_path,
):
    app = security.wrap_web_app(
        _inner_app(),
        _settings(tmp_path),
    )

    no_origin = await _call(app, "/graph")
    same_origin = await _call(
        app,
        "/whoami",
        headers=[("Origin", DEV_ORIGIN)],
    )
    head = await _call(app, "/graph", method="HEAD")
    search = await _call(
        app,
        "/search",
        method="POST",
        headers=[("Content-Type", "application/json")],
        body=b'{"query":"anonymous"}',
    )
    unrelated_cookie = await _call(
        app,
        "/graph",
        headers=[("Cookie", "theme=dark")],
    )

    assert no_origin.status == 200
    assert no_origin.json()["scope"] == "anonymous"
    assert no_origin.header("cache-control") == "no-store"
    assert same_origin.status == 200
    assert same_origin.json()["scope"] == "anonymous"
    assert head.status == 200
    assert head.header("cache-control") == "no-store"
    assert search.status == 200
    assert search.json()["scope"] == "anonymous"
    assert search.json()["payload"] == {"query": "anonymous"}
    assert unrelated_cookie.status == 200
    assert unrelated_cookie.json()["scope"] == "anonymous"

    assert (await _call(app, "/ingest", method="POST")).status == 404
    assert (
        await _call(app, "/document/seen", method="POST")
    ).status == 404


@pytest.mark.asyncio
async def test_anonymous_readonly_never_replaces_valid_owner_or_readonly_scope(
    tmp_path,
):
    app = security.wrap_web_app(
        _inner_app(),
        _settings(tmp_path),
    )
    owner_tok, readonly_tok = _issue_bearers(tmp_path)
    owner_headers = [("Authorization", f"Bearer {owner_tok}")]
    readonly_headers = [("Authorization", f"Bearer {readonly_tok}")]

    owner = await _call(app, "/graph", headers=owner_headers)
    readonly = await _call(app, "/graph", headers=readonly_headers)
    owner_write = await _call(
        app,
        "/ingest",
        method="POST",
        headers=owner_headers,
    )

    assert owner.status == 200 and owner.json()["scope"] == "owner"
    assert readonly.status == 200 and readonly.json()["scope"] == "readonly"
    assert owner_write.status == 200
    assert owner_write.json()["scope"] == "owner"


@pytest.mark.asyncio
async def test_anonymous_readonly_cross_origin_still_requires_valid_bearer(tmp_path):
    app = security.wrap_web_app(
        _inner_app(),
        _settings(tmp_path),
    )
    _, readonly_tok = _issue_bearers(tmp_path)
    origin = [("Origin", CROSS_ORIGIN)]

    assert (await _call(app, "/graph", headers=origin)).status == 403
    assert (
        await _call(
            app,
            "/search",
            method="POST",
            headers=[*origin, ("Content-Type", "application/json")],
            body=b'{"query":"cross"}',
        )
    ).status == 403

    bearer = await _call(
        app,
        "/graph",
        headers=[
            *origin,
            ("Authorization", f"Bearer {readonly_tok}"),
        ],
    )
    assert bearer.status == 200
    assert bearer.json()["scope"] == "readonly"
    assert bearer.header("access-control-allow-origin") == CROSS_ORIGIN

    head_preflight = await _call(
        app,
        "/graph",
        method="OPTIONS",
        headers=[
            *origin,
            ("Access-Control-Request-Method", "HEAD"),
            ("Access-Control-Request-Headers", "Authorization"),
        ],
    )
    assert head_preflight.status == 204
    assert head_preflight.header("access-control-allow-methods") == "GET, HEAD, POST"

    bearer_head = await _call(
        app,
        "/graph",
        method="HEAD",
        headers=[
            *origin,
            ("Authorization", f"Bearer {readonly_tok}"),
        ],
    )
    assert bearer_head.status == 200
    assert bearer_head.header("access-control-allow-origin") == CROSS_ORIGIN


@pytest.mark.asyncio
async def test_anonymous_readonly_does_not_fallback_from_explicit_headers_or_mixed_credentials(
    tmp_path,
    monkeypatch,
):
    async def reject_session(_config, _token):
        return None

    monkeypatch.setattr(security, "_validate_session", reject_session)
    app = security.wrap_web_app(
        _inner_app(),
        _settings(tmp_path),
    )
    unknown_bearer = "unknown-" + ("u" * 32)
    unknown_session = "s" * 43
    cases = [
        [("Authorization", f"Bearer {unknown_bearer}")],
        [("Authorization", "Basic abc")],
        [
            ("Authorization", f"Bearer {OWNER_TOKEN}"),
            ("Authorization", f"Bearer {OWNER_TOKEN}"),
        ],
        [
            ("Authorization", f"Bearer {OWNER_TOKEN}"),
            ("Cookie", f"claire_session={unknown_session}"),
        ],
        [("X-Token", OWNER_TOKEN)],
        [("X-Session", unknown_session)],
    ]

    for credential_headers in cases:
        no_origin = await _call(app, "/graph", headers=credential_headers)
        same_origin = await _call(
            app,
            "/graph",
            headers=[*credential_headers, ("Origin", DEV_ORIGIN)],
        )
        cross_origin = await _call(
            app,
            "/graph",
            headers=[*credential_headers, ("Origin", CROSS_ORIGIN)],
        )
        assert no_origin.status == 404
        assert same_origin.status == 404
        assert cross_origin.status == 403


@pytest.mark.asyncio
async def test_anonymous_readonly_fallback_and_clears_expired_or_invalid_session_cookie(
    tmp_path,
    monkeypatch,
):
    async def reject_session(_config, _token):
        return None

    monkeypatch.setattr(security, "_validate_session", reject_session)
    app = security.wrap_web_app(
        _inner_app(),
        _settings(tmp_path),
    )
    unknown_session = "s" * 43
    cookie_cases = [
        [("Cookie", "claire_session=")],
        [("Cookie", f"claire_session={unknown_session}")],
        [("Cookie", "claire_session=a; claire_session=b")],
    ]

    for credential_headers in cookie_cases:
        no_origin = await _call(app, "/graph", headers=credential_headers)
        same_origin = await _call(
            app,
            "/graph",
            headers=[*credential_headers, ("Origin", DEV_ORIGIN)],
        )
        cross_origin = await _call(
            app,
            "/graph",
            headers=[*credential_headers, ("Origin", CROSS_ORIGIN)],
        )
        assert no_origin.status == 200
        assert no_origin.json()["scope"] == "anonymous"
        assert "Max-Age=0" in (no_origin.header("set-cookie") or "")

        assert same_origin.status == 200
        assert same_origin.json()["scope"] == "anonymous"
        assert "Max-Age=0" in (same_origin.header("set-cookie") or "")

        # Cross origin with cookie is always forbidden
        assert cross_origin.status == 403

    # Writing routes (owner only) must still reject with 404 and clear cookie
    owner_write = await _call(
        app,
        "/ingest",
        method="POST",
        headers=[("Cookie", f"claire_session={unknown_session}")],
    )
    assert owner_write.status == 404
    assert "Max-Age=0" in (owner_write.header("set-cookie") or "")


@pytest.mark.asyncio
async def test_owner_route_rejects_expired_session_cookie_and_clears_cookie(
    tmp_path,
    monkeypatch,
):
    async def reject_session(_config, _token):
        return None

    monkeypatch.setattr(security, "_validate_session", reject_session)
    app = security.wrap_web_app(
        _inner_app(),
        _settings(tmp_path),
    )
    unknown_session = "s" * 43
    response = await _call(
        app,
        "/syndication",
        headers=[("Cookie", f"claire_session={unknown_session}")],
    )
    assert response.status == 404
    assert "Max-Age=0" in (response.header("set-cookie") or "")


@pytest.mark.asyncio
async def test_anonymous_readonly_bootstrap_failure_redirects_and_clears_cookie(
    tmp_path,
):
    settings = _settings(tmp_path)
    conn = dbm.connect(settings.db_file)
    dbm.init_db(conn)
    conn.close()
    app = security.wrap_web_app(
        _inner_app(),
        settings,
    )
    expired_token = "e" * 43

    # Retired /?t= login magic link query parameter is ignored and sets no session cookie.
    res = await _call(app, "/", query=f"t={expired_token}")
    assert res.status == 200
    assert res.header("set-cookie") is None

    blank_res = await _call(app, "/", query="t=")
    assert blank_res.status == 200
    assert blank_res.header("set-cookie") is None


@pytest.mark.asyncio
async def test_complete_scope_origin_read_and_owner_permission_matrix(
    tmp_path,
    monkeypatch,
):
    owner_session = "s" * 43
    readonly_session = "r" * 43
    owner_tok, readonly_tok = _issue_bearers(tmp_path)
    write_oauth_tok = issue_oauth_token(tmp_path / "claire.db", account_id=1, scope="write")

    async def validate(_config, token):
        return _session_credential(
            {
                owner_session: "owner",
                owner_tok: "owner",
                readonly_session: "readonly",
            }.get(token)
        )

    monkeypatch.setattr(security, "_validate_session", validate)
    app = security.wrap_web_app(
        _inner_app(),
        _settings(tmp_path),
    )
    credential_headers = {
        "owner_bearer": [("Authorization", f"Bearer {owner_tok}")],
        "write_oauth": [("Authorization", f"Bearer {write_oauth_tok}")],
        "readonly_bearer": [("Authorization", f"Bearer {readonly_tok}")],
        "owner_session": [("Cookie", f"claire_session={owner_session}")],
        "readonly_session": [("Cookie", f"claire_session={readonly_session}")],
        "anonymous": [],
        "invalid": [("Authorization", f"Bearer {'u' * 43}")],
    }
    origin_headers = {
        "none": [],
        "same": [("Origin", DEV_ORIGIN)],
        "cross": [("Origin", CROSS_ORIGIN)],
    }
    expected_read = {
        "owner_bearer": {"none": 200, "same": 200, "cross": 403},
        "write_oauth": {"none": 200, "same": 200, "cross": 200},
        "readonly_bearer": {"none": 200, "same": 200, "cross": 200},
        "owner_session": {"none": 200, "same": 200, "cross": 403},
        "readonly_session": {"none": 200, "same": 200, "cross": 403},
        "anonymous": {"none": 200, "same": 200, "cross": 403},
        "invalid": {"none": 404, "same": 404, "cross": 403},
    }
    expected_owner = {
        "owner_bearer": {"none": 200, "same": 200, "cross": 403},
        "write_oauth": {"none": 200, "same": 200, "cross": 200},
        "readonly_bearer": {"none": 403, "same": 403, "cross": 403},
        "owner_session": {"none": 403, "same": 200, "cross": 403},
        "readonly_session": {"none": 403, "same": 403, "cross": 403},
        "anonymous": {"none": 404, "same": 404, "cross": 403},
        "invalid": {"none": 404, "same": 404, "cross": 403},
    }
    expected_scope = {
        "owner_bearer": "owner",
        "write_oauth": "write",
        "readonly_bearer": "readonly",
        "owner_session": "owner",
        "readonly_session": "readonly",
        "anonymous": "anonymous",
    }

    for identity, credentials in credential_headers.items():
        for origin_kind, origin in origin_headers.items():
            headers = [*credentials, *origin]
            read = await _call(app, "/graph", headers=headers)
            owner = await _call(app, "/ingest", method="POST", headers=headers)
            assert read.status == expected_read[identity][origin_kind], (
                identity,
                origin_kind,
                "read",
            )
            assert owner.status == expected_owner[identity][origin_kind], (
                identity,
                origin_kind,
                "owner",
            )
            if read.status == 200:
                assert read.json()["scope"] == expected_scope[identity]
            if owner.status == 200:
                assert owner.json()["scope"] == expected_scope[identity]


@pytest.mark.asyncio
async def test_public_routes_still_ignore_credential_material(tmp_path):
    app = security.wrap_web_app(
        _inner_app(),
        _settings(tmp_path),
    )
    response = await _call(
        app,
        "/health",
        headers=[
            ("Authorization", "Basic invalid"),
            ("Cookie", "claire_session=invalid"),
            ("X-Token", "legacy"),
            ("X-Session", "legacy"),
        ],
    )

    assert response.status == 200
    assert response.json()["scope"] == "public"
    assert response.header("cache-control") is None


@pytest.mark.asyncio
async def test_unknown_method_path_pairs_fail_closed_before_routing(tmp_path):
    app = security.wrap_web_app(
        _inner_app(),
        _settings(tmp_path),
    )
    owner_tok, _ = _issue_bearers(tmp_path)
    owner = [("Authorization", f"Bearer {owner_tok}")]

    assert (await _call(app, "/health", method="POST")).status == 404
    assert (await _call(app, "/ingest", method="GET", headers=owner)).status == 404
    assert (await _call(app, "/search", method="HEAD", headers=owner)).status == 404
    assert (await _call(app, "/not-registered")).status == 404


@pytest.mark.asyncio
async def test_malformed_duplicate_and_mixed_credentials_are_rejected(
    tmp_path, monkeypatch
):
    full_session = "s" * 43

    async def validate(_config, token):
        return _session_credential("owner" if token == full_session else None)

    monkeypatch.setattr(security, "_validate_session", validate)
    app = security.wrap_web_app(_inner_app(), _settings(tmp_path))
    cookie = ("Cookie", f"claire_session={full_session}")

    malformed = await _call(
        app,
        "/graph",
        headers=[("Authorization", "Basic abc"), cookie],
    )
    assert malformed.status == 404
    duplicate = await _call(
        app,
        "/graph",
        headers=[
            ("Authorization", f"Bearer {OWNER_TOKEN}"),
            ("Authorization", f"Bearer {OWNER_TOKEN}"),
            cookie,
        ],
    )
    assert duplicate.status == 404
    mixed = await _call(
        app,
        "/graph",
        headers=[("Authorization", f"Bearer {OWNER_TOKEN}"), cookie],
    )
    assert mixed.status == 404


@pytest.mark.asyncio
async def test_cors_preflight_and_bearer_only_actual_request(tmp_path):
    app = security.wrap_web_app(_inner_app(), _settings(tmp_path))
    _, readonly_tok = _issue_bearers(tmp_path)
    preflight = await _call(
        app,
        "/graph",
        method="OPTIONS",
        headers=[
            ("Origin", CROSS_ORIGIN),
            ("Access-Control-Request-Method", "GET"),
            ("Access-Control-Request-Headers", "Authorization, Content-Type"),
        ],
    )
    assert preflight.status == 204
    assert preflight.header("access-control-allow-origin") == CROSS_ORIGIN
    assert preflight.header("access-control-allow-methods") == "GET, HEAD, POST"
    assert preflight.header("access-control-max-age") == "600"
    assert preflight.header("access-control-allow-credentials") is None

    actual = await _call(
        app,
        "/graph",
        headers=[
            ("Origin", CROSS_ORIGIN),
            ("Authorization", f"Bearer {readonly_tok}"),
        ],
    )
    assert actual.status == 200
    assert actual.header("access-control-allow-origin") == CROSS_ORIGIN
    # The answer is JSON, a compressible type: the compression middleware adds ``Accept-Encoding`` at the end of ``Vary``.
    assert actual.header_values("vary") == ["Origin, Accept-Encoding"]
    assert actual.header("access-control-allow-credentials") is None

    mixed = await _call(
        app,
        "/graph",
        headers=[
            ("Origin", CROSS_ORIGIN),
            ("Authorization", f"Bearer {OWNER_TOKEN}"),
            ("Cookie", "claire_session=ambient"),
        ],
    )
    assert mixed.status == 403
    assert mixed.header("access-control-allow-origin") == CROSS_ORIGIN


@pytest.mark.asyncio
async def test_cors_rejects_unknown_origin_method_and_headers(tmp_path):
    app = security.wrap_web_app(_inner_app(), _settings(tmp_path))
    assert (
        await _call(
            app,
            "/graph",
            headers=[
                ("Origin", "http://evil.example.test"),
                ("Authorization", f"Bearer {OWNER_TOKEN}"),
            ],
        )
    ).status == 403
    assert (
        await _call(
            app,
            "/graph",
            method="OPTIONS",
            headers=[
                ("Origin", CROSS_ORIGIN),
                ("Access-Control-Request-Method", "DELETE"),
            ],
        )
    ).status == 403
    assert (
        await _call(
            app,
            "/graph",
            method="OPTIONS",
            headers=[
                ("Origin", CROSS_ORIGIN),
                ("Access-Control-Request-Method", "GET"),
                ("Access-Control-Request-Headers", "X-Token"),
            ],
        )
    ).status == 403


@pytest.mark.asyncio
async def test_public_route_can_be_read_from_allowed_cross_origin_without_bearer(tmp_path):
    app = security.wrap_web_app(_inner_app(), _settings(tmp_path))
    response = await _call(app, "/health", headers=[("Origin", CROSS_ORIGIN)])
    assert response.status == 200
    assert response.header("access-control-allow-origin") == CROSS_ORIGIN


@pytest.mark.asyncio
async def test_cookie_post_requires_exact_same_origin(tmp_path, monkeypatch):
    full_session = "s" * 43

    async def validate(_config, token):
        return _session_credential("owner" if token == full_session else None)

    monkeypatch.setattr(security, "_validate_session", validate)
    app = security.wrap_web_app(_inner_app(), _settings(tmp_path))
    cookie = [("Cookie", f"claire_session={full_session}")]

    assert (
        await _call(app, "/document/seen", method="POST", headers=cookie)
    ).status == 403
    same_origin = await _call(
        app,
        "/document/seen",
        method="POST",
        headers=[*cookie, ("Origin", DEV_ORIGIN)],
    )
    assert same_origin.status == 200
    assert same_origin.json()["scope"] == "owner"
    assert "Max-Age=604800" in same_origin.header("set-cookie")
    assert (await _call(app, "/graph", headers=cookie)).status == 200


@pytest.mark.asyncio
async def test_magic_link_query_does_not_exchange_or_consume_sessions(tmp_path):
    """Verify GET /?t=<session_token> does not issue Set-Cookie or rotate/consume the session (RC0)."""
    dev_settings = _settings(tmp_path)
    conn = dbm.connect(dev_settings.db_file)
    dbm.init_db(conn)
    full_session = dbm.create_session(conn)
    readonly_session = dbm.create_session(conn, scope="readonly")
    conn.close()
    dev_app = security.wrap_web_app(_inner_app(), dev_settings)

    owner_res = await _call(dev_app, "/", query=f"t={full_session}")
    assert owner_res.status == 200
    assert owner_res.header("set-cookie") is None

    ro_res = await _call(dev_app, "/", query=f"t={readonly_session}")
    assert ro_res.status == 200
    assert ro_res.header("set-cookie") is None

    head_res = await _call(dev_app, "/", method="HEAD", query=f"t={full_session}")
    assert head_res.status == 200
    assert head_res.header("set-cookie") is None

    # Direct session cookie continues to authenticate without being rotated by /?t=.
    authed = await _call(dev_app, "/graph", headers=[("Cookie", f"claire_session={full_session}")])
    assert authed.status == 200
    assert "Max-Age=604800" in (authed.header("set-cookie") or "")


@pytest.mark.asyncio
async def test_json_body_helper_distinguishes_400_and_413(tmp_path):
    app = security.wrap_web_app(_inner_app(), _settings(tmp_path))
    owner_tok, _ = _issue_bearers(tmp_path)
    auth = [("Authorization", f"Bearer {owner_tok}")]

    valid = await _call(
        app,
        "/search",
        method="POST",
        headers=[*auth, ("Content-Type", "application/json")],
        body=b'{"query":"x"}',
    )
    assert valid.status == 200 and valid.json()["payload"] == {"query": "x"}
    invalid = await _call(
        app,
        "/search",
        method="POST",
        headers=[*auth, ("Content-Type", "application/json")],
        body=b"[]",
    )
    assert invalid.status == 400
    too_large = await _call(
        app,
        "/search",
        method="POST",
        headers=[
            *auth,
            ("Content-Type", "application/json"),
            ("Content-Length", str(security.MAX_REQUEST_BODY + 1)),
        ],
        body=b"{}",
    )
    assert too_large.status == 413


@pytest.mark.asyncio
async def test_413_keeps_allowed_cors_headers(tmp_path):
    app = security.wrap_web_app(_inner_app(), _settings(tmp_path))
    _, readonly_tok = _issue_bearers(tmp_path)
    response = await _call(
        app,
        "/search",
        method="POST",
        headers=[
            ("Origin", CROSS_ORIGIN),
            ("Authorization", f"Bearer {readonly_tok}"),
            ("Content-Type", "application/json"),
            ("Content-Length", str(security.MAX_REQUEST_BODY + 1)),
        ],
        body=b"{}",
    )
    assert response.status == 413
    assert response.header("access-control-allow-origin") == CROSS_ORIGIN


@pytest.mark.asyncio
async def test_chunked_body_limit_and_bodyless_route_policy(tmp_path):
    app = security.wrap_web_app(_inner_app(), _settings(tmp_path))
    owner_tok, _ = _issue_bearers(tmp_path)
    auth = [("Authorization", f"Bearer {owner_tok}")]

    bodyless = await _call(
        app,
        "/health",
        headers=[("Transfer-Encoding", "chunked")],
        body=b"x",
    )
    assert bodyless.status == 400

    bodyless_get = await _call(
        app,
        "/graph",
        method="GET",
        headers=[*auth, ("Content-Length", "2")],
        body=b"{}",
    )
    assert bodyless_get.status == 400

    chunked = await _call(
        app,
        "/search",
        method="POST",
        headers=[
            *auth,
            ("Content-Type", "application/json"),
            ("Transfer-Encoding", "chunked"),
        ],
        body=b'{"query":"' + (b"x" * security.MAX_REQUEST_BODY) + b'"}',
    )
    assert chunked.status == 413


@pytest.mark.asyncio
async def test_authentication_failure_is_generic_500_without_secret_logs(
    tmp_path,
    monkeypatch,
    caplog,
):
    secret = "private-session-diagnostic"

    async def fail_validation(_config, _token):
        raise RuntimeError(secret)

    monkeypatch.setattr(security, "_validate_session", fail_validation)
    caplog.set_level(logging.WARNING, logger="claire.api.access")
    app = security.wrap_web_app(_inner_app(), _settings(tmp_path))
    response = await _call(
        app,
        "/graph",
        headers=[("Cookie", f"claire_session={'s' * 43}")],
    )

    assert response.status == 500
    assert response.json() == {"error": "internal server error"}
    assert response.header("x-request-id")
    assert response.header("content-security-policy")
    assert secret not in caplog.text
    assert "error_type=RuntimeError" in caplog.text


@pytest.mark.asyncio
async def test_access_log_and_security_headers_never_include_secrets(
    tmp_path, caplog
):
    app = security.wrap_web_app(_inner_app(), _settings(tmp_path))
    query_secret = "share-secret-value"
    referer_secret = "referer-secret-value"
    bearer_secret = "bearer-secret-value"
    caplog.set_level(logging.INFO, logger="claire.api.access")

    response = await _call(
        app,
        "/p/presentation",
        query=f"s={query_secret}",
        headers=[
            ("Referer", f"https://outside.example/?t={referer_secret}"),
            ("Authorization", f"Bearer {bearer_secret}"),
        ],
    )
    assert response.status == 200
    text = caplog.text
    assert "path=/p/presentation" in text
    assert query_secret not in text
    assert referer_secret not in text
    assert bearer_secret not in text
    assert response.header("x-request-id")
    assert response.header("referrer-policy") == "no-referrer"
    assert response.header("x-content-type-options") == "nosniff"


@pytest.mark.asyncio
async def test_docs_and_openapi_are_publicly_accessible_without_credentials(tmp_path):
    """Verify Option A: /reference (read) and /openapi.yaml (public) are accessible without tokens."""
    app = security.wrap_web_app(_inner_app(), _settings(tmp_path))

    ref_res = await _call(app, "/reference")
    assert ref_res.status == 200
    assert ref_res.json()["scope"] == "anonymous"

    yaml_res = await _call(app, "/openapi.yaml")
    assert yaml_res.status == 200
    assert yaml_res.json()["scope"] == "public"


@pytest.mark.asyncio
async def test_docs_security_headers_and_csp(tmp_path):
    """Verify CSP header contains worker-src for Scalar and frame-ancestors is DENY."""
    app = security.wrap_web_app(_inner_app(), _settings(tmp_path))
    res = await _call(app, "/reference")

    csp = res.header("content-security-policy")
    assert csp is not None
    assert "worker-src 'self' blob:" in csp
    assert "form-action 'self' https:" in csp
    assert "frame-ancestors 'none'" in csp
    assert res.header("x-frame-options") == "DENY"
    assert res.header("x-content-type-options") == "nosniff"


@pytest.mark.asyncio
async def test_csp_form_action_adds_the_source_of_the_handler(tmp_path):
    """A handler adds one form-action source to the CSP of its own answer (the OAuth consent page with a loopback redirect target). Other answers keep the base directive."""

    async def _consent(request: Request) -> JSONResponse:
        request.scope.setdefault("state", {})[security.FORM_ACTION_SOURCE_STATE_KEY] = "http://localhost:54321"
        return JSONResponse({"ok": True})

    inner = Starlette(routes=[Route("/reference", _consent, methods=["GET"]), Route("/health", _endpoint, methods=["GET"])])
    app = security.wrap_web_app(inner, _settings(tmp_path))

    consent_csp = (await _call(app, "/reference")).header("content-security-policy")
    assert consent_csp is not None
    assert "form-action 'self' https: http://localhost:54321; " in consent_csp

    other_csp = (await _call(app, "/health")).header("content-security-policy")
    assert other_csp is not None
    assert "form-action 'self' https:; " in other_csp



@pytest.mark.asyncio
async def test_share_endpoint_allows_anonymous_and_readonly_in_public_mode(tmp_path):
    """공개 모드(anonymous_readonly=True)에서 누구나 POST /share 호출 가능."""
    app = security.wrap_web_app(
        _inner_app(),
        _settings(tmp_path),
    )

    anon_res = await _call(
        app,
        "/share",
        method="POST",
        headers=[("Content-Type", "application/json")],
        body=b'{"doc_id":"test-doc"}',
    )
    assert anon_res.status == 200
    assert anon_res.json()["scope"] == "anonymous"

    _, readonly_tok = _issue_bearers(tmp_path)
    ro_headers = [
        ("Authorization", f"Bearer {readonly_tok}"),
        ("Content-Type", "application/json"),
    ]
    ro_res = await _call(
        app,
        "/share",
        method="POST",
        headers=ro_headers,
        body=b'{"doc_id":"test-doc"}',
    )
    assert ro_res.status == 200
    assert ro_res.json()["scope"] == "readonly"



# --- 쿠키 채널의 상태 변경 메서드 (POST·PUT·PATCH·DELETE) --------------------------------


def _state_changing_app() -> Starlette:
    return Starlette(
        routes=[
            Route("/document/presentation/adoc", _endpoint, methods=["PUT"]),
            Route("/", _endpoint, methods=["PATCH", "DELETE"]),
            Route("/document/seen", _endpoint, methods=["POST"]),
        ]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/document/seen"),
        ("PUT", "/document/presentation/adoc"),
        ("PATCH", "/"),
        ("DELETE", "/"),
    ],
)
async def test_cookie_state_changing_methods_require_exact_same_origin(
    tmp_path, monkeypatch, method, path
):
    full_session = "s" * 43
    owner_tok = issue_session_token(tmp_path / "claire.db", account_id=1, scope="owner")

    async def validate(_config, token):
        return _session_credential("owner" if token in (full_session, owner_tok) else None)

    monkeypatch.setattr(security, "_validate_session", validate)
    app = security.wrap_web_app(_state_changing_app(), _settings(tmp_path))
    cookie = ("Cookie", f"claire_session={full_session}")

    # Origin 없음: 쿠키는 브라우저가 자동으로 싣기 때문에 같은 origin임을 보일 수 없으면 거부한다.
    assert (await _call(app, path, method=method, headers=[cookie])).status == 403
    # Origin: null(no-referrer 양식 제출 등)과 등록되지 않은 origin은 CORS 단계에서 거부한다.
    assert (
        await _call(app, path, method=method, headers=[cookie, ("Origin", "null")])
    ).status == 403
    ok = await _call(app, path, method=method, headers=[cookie, ("Origin", DEV_ORIGIN)])
    bearer = await _call(
        app, path, method=method, headers=[("Authorization", f"Bearer {owner_tok}")]
    )
    if security.lookup_route_rule(method, path).step_up:
        # SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 6.8: a step-up route needs a recent sign-in in a session; a bearer credential never passes.
        assert (ok.status, ok.json()["error"]) == (401, "reauth_required")
        assert (bearer.status, bearer.json()["error"]) == (403, "step_up_requires_session")
        return
    assert ok.status == 200
    assert ok.json()["scope"] == "owner"
    # bearer 채널은 Origin 없이도 된다(브라우저가 자동으로 싣는 자격증명이 아니다).
    assert bearer.status == 200


# --- 세션 쿠키 갱신이 핸들러의 Set-Cookie를 덮지 않는다 ------------------------------------


async def _rotate_cookie(request: Request) -> JSONResponse:
    response = JSONResponse({"ok": True})
    if request.url.path == "/document/seen":
        security.set_session_cookie(response, security.WebRuntimeConfig.from_settings(
            _settings(Path("/nonexistent"))), "n" * 43)
    else:
        security.clear_session_cookie(response, security.WebRuntimeConfig.from_settings(
            _settings(Path("/nonexistent"))))
    return response


@pytest.mark.asyncio
@pytest.mark.parametrize(("path", "expected"), [("/document/seen", "n" * 43), ("/ingest", "")])
async def test_session_refresh_does_not_append_when_handler_sets_or_clears_cookie(
    tmp_path, monkeypatch, path, expected
):
    old = "s" * 43

    async def validate(_config, token):
        return _session_credential("owner" if token == old else None)

    monkeypatch.setattr(security, "_validate_session", validate)
    inner = Starlette(routes=[Route(path, _rotate_cookie, methods=["POST"])])
    app = security.wrap_web_app(inner, _settings(tmp_path))
    response = await _call(
        app,
        path,
        method="POST",
        headers=[("Cookie", f"claire_session={old}"), ("Origin", DEV_ORIGIN)],
    )
    assert response.status == 200
    session_cookies = [
        raw for raw in response.header_values("set-cookie") if raw.startswith("claire_session=")
    ]
    assert len(session_cookies) == 1, session_cookies
    morsel = SimpleCookie(session_cookies[0])["claire_session"]
    assert morsel.value.strip('"') == expected
    assert old not in session_cookies[0]


@pytest.mark.asyncio
async def test_session_refresh_still_applies_when_handler_leaves_cookie_alone(
    tmp_path, monkeypatch
):
    old = "s" * 43

    async def validate(_config, token):
        return _session_credential("owner" if token == old else None)

    monkeypatch.setattr(security, "_validate_session", validate)
    app = security.wrap_web_app(_inner_app(), _settings(tmp_path))
    response = await _call(app, "/graph", headers=[("Cookie", f"claire_session={old}")])
    cookies = [c for c in response.header_values("set-cookie") if c.startswith("claire_session=")]
    assert len(cookies) == 1 and cookies[0].startswith(f"claire_session={old};")


# --- 클라이언트 IP (CLAIRE_TRUSTED_PROXIES) ------------------------------------------------


def _ip_scope(peer: str, *xff: str) -> dict:
    return {
        "type": "http",
        "client": (peer, 50000),
        "headers": [(b"x-forwarded-for", value.encode("latin-1")) for value in xff],
    }


PROXIES = security.parse_trusted_proxies("10.0.0.0/8, 192.0.2.7/32, 2001:db8::/32")


def test_client_ip_without_trusted_proxies_is_always_the_peer():
    assert security.client_ip(_ip_scope("10.0.0.5", "203.0.113.9"), ()) == "10.0.0.5"
    assert security.client_ip(_ip_scope("198.51.100.1"), ()) == "198.51.100.1"
    assert security.client_ip({"type": "http", "client": None, "headers": []}, PROXIES) == "-"


def test_client_ip_reads_forwarded_chain_from_the_right_through_trusted_proxies():
    # client → 10.1.1.1(신뢰) → 192.0.2.7(신뢰, 바로 앞 피어는 10.0.0.5)
    scope = _ip_scope("10.0.0.5", "203.0.113.9, 10.1.1.1, 192.0.2.7")
    assert security.client_ip(scope, PROXIES) == "203.0.113.9"
    v6 = _ip_scope("2001:db8::1", "2001:db8:ffff::2, 2001:db8::9")
    assert security.client_ip(v6, PROXIES) == "2001:db8:ffff::2"
    mapped_peer = _ip_scope("::ffff:10.0.0.5", "203.0.113.9")
    assert security.client_ip(mapped_peer, PROXIES) == "203.0.113.9"


def test_client_ip_ignores_spoofed_left_values():
    # 클라이언트가 직접 넣은 왼쪽 값(1.1.1.1)은 신뢰하지 않는 첫 주소(198.51.100.4) 뒤에 있어 쓰이지 않는다.
    scope = _ip_scope("10.0.0.5", "1.1.1.1, 198.51.100.4, 10.1.1.1")
    assert security.client_ip(scope, PROXIES) == "198.51.100.4"


def test_client_ip_ignores_forwarded_for_from_untrusted_peer():
    assert security.client_ip(_ip_scope("198.51.100.4", "203.0.113.9"), PROXIES) == "198.51.100.4"


def test_client_ip_falls_back_to_peer_on_ambiguous_or_malformed_header():
    peer = "10.0.0.5"
    for scope in (
        _ip_scope(peer),
        _ip_scope(peer, "203.0.113.9", "198.51.100.4"),  # 여러 줄
        _ip_scope(peer, "203.0.113.9:4711"),  # 포트
        _ip_scope(peer, "203.0.113.9,,10.1.1.1"),  # 빈 항목
        _ip_scope(peer, "unknown, 10.1.1.1"),
        _ip_scope(peer, ""),
    ):
        assert security.client_ip(scope, PROXIES) == peer
    # 모든 항목이 신뢰 대역이면 가장 왼쪽 항목이다.
    assert security.client_ip(_ip_scope(peer, "10.2.2.2, 10.1.1.1"), PROXIES) == "10.2.2.2"


def test_trusted_proxies_include_cloudflare_only_with_cloudflare_flag(tmp_path):
    plain = security.WebRuntimeConfig.from_settings(_settings(tmp_path))
    assert plain.trusted_proxies == ()
    cf_peer = _ip_scope("173.245.48.10", "203.0.113.9")
    assert security.client_ip(cf_peer, plain.trusted_proxies) == "173.245.48.10"

    cf_settings = _settings(tmp_path)
    cf_settings.cloudflare_ips_only = True
    cf_settings.trusted_proxies = "127.0.0.1/32"
    cf = security.WebRuntimeConfig.from_settings(cf_settings)
    assert set(security.CLOUDFLARE_NETWORKS) <= set(cf.trusted_proxies)
    assert security.client_ip(cf_peer, cf.trusted_proxies) == "203.0.113.9"
    # 로컬 터널(127.0.0.1) → Cloudflare 엣지 → 클라이언트
    tunnel = _ip_scope("127.0.0.1", "203.0.113.9, 173.245.48.10")
    assert security.client_ip(tunnel, cf.trusted_proxies) == "203.0.113.9"


@pytest.mark.parametrize(
    "value",
    ["10.0.0.0/33", "10.0.0.1/8", "not-a-cidr", "10.0.0.0/8,,192.0.2.0/24", "10.0.0.0/8, "],
)
def test_invalid_trusted_proxies_fail_startup(tmp_path, value):
    settings = _settings(tmp_path)
    settings.trusted_proxies = value
    with pytest.raises(ValueError, match="CLAIRE_TRUSTED_PROXIES"):
        security.WebRuntimeConfig.from_settings(settings)
    with pytest.raises(ValueError, match="CLAIRE_TRUSTED_PROXIES"):
        security.wrap_web_app(_inner_app(), settings)


def test_trusted_proxies_parse_single_addresses_and_empty():
    assert security.parse_trusted_proxies("") == ()
    assert security.parse_trusted_proxies("  ") == ()
    parsed = security.parse_trusted_proxies("192.0.2.7/32,2001:db8::1/128")
    assert [str(n) for n in parsed] == ["192.0.2.7/32", "2001:db8::1/128"]
