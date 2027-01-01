"""라우트 표면 계약 (설계 §9.1, §18.6).

- ``ROUTE_POLICY``의 모든 값은 표면별 생성 헬퍼(``_root``·``_system``·``_namespaced``·``_any``·``_collection``)로 만든다(기본값에 기대지 않는다). Each value gives the access level and the capability as literals (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 6.9 rule 3).
- 표면·모드·접근 수준이 §9.1 표와 같다.
- 경로 매개변수 키는 Starlette ``compile_path``로 정확 키 다음에 찾는다.
- ``create_app``에 마운트된 라우트(Mount 포함) 하나에 정책 항목이 정확히 하나, 모든 정책 항목이 마운트된 라우트에 대응한다.
"""

from __future__ import annotations

import ast
import inspect
import os
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.routing import Mount, Route, compile_path

from claire.api import security, server
from claire.api.mastodon_api.routes import ROUTE_KEYS as MASTODON_API_ROUTE_KEYS
from claire.api.v1 import V1_ROUTE_SPECS

SURFACE_HELPERS = {"_root": "root", "_system": "system", "_namespaced": "namespaced", "_any": "any", "_collection": "collection"}
# SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 7: ``/kb`` and ``/themes`` are collections of the server at the root and of the account under ``/@{u}/``.
COLLECTION_KEYS = {("GET", "/kb"), ("HEAD", "/kb"), ("GET", "/themes"), ("HEAD", "/themes")}

ROOT = {"/"}
ANY = {"/providers", "/providers/models", "/providers/models/refresh", "/providers/test", "/providers/check", "/limits",
       "/api/me", "/api/me/password", "/api/me/username", "/api/me/email", "/api/invites", "/api/me/provider-keys", "/api/me/provider-keys/verify",
       "/api/me/identities", "/api/me/identities/oidc/{id}/start", "/api/me/identities/oidc/{id}",
       # 유저 단위 기능(텔레그램 봇·서포트 번들·데이터 번들·백업)
       "/api/me/telegram", "/api/support/bundles", "/api/support/bundles/{bundle_id}",
       "/api/me/data-bundles",
       "/api/me/backups", "/api/me/backups/download", "/api/me/backups/policy",
       # Notifications and Web Push of the account (PWA_NOTIFICATION_DESIGN.md PN5)
       "/api/me/notifications", "/api/me/notifications/read", "/api/me/push", "/api/me/push/subscriptions", "/api/me/push/kinds/{kind}", "/api/me/push/test",
       "/api/me/job-queue", "/api/me/job-queue/{inbox_id}/retry", "/api/me/job-queue/{inbox_id}/cancel", "/api/me/job-queue/jobs/{job_id}/cancel", "/api/me/job-queue/renditions/{job_id}/retry", "/api/me/job-queue/renditions/{job_id}/cancel",
       "/api/federation/status", "/api/federation/followers", "/api/federation/following", "/api/federation/following/{following_id}", "/api/federation/publish", "/api/federation/publish-preview", "/api/federation/withdraw", "/api/account/federation/blocks", "/api/account/federation/blocks/{block_id}", "/api/account/federation/portable", "/api/account/federation/portable/export", "/api/account/federation/portable/import", "/api/account/federation/portable/move", "/api/account/federation/portable/unlock", "/api/federation/reports",
       "/api/account/profile", "/api/account/profile/avatar", "/api/account/profile/header", "/api/federation/media", "/api/federation/media/{media_id}",
       # Federation client (FP4-5)
       "/api/federation/timeline", "/api/federation/timeline/{item_id}", "/api/federation/timeline/{item_id}/ingest", "/api/federation/timeline/{item_id}/context", "/render/remote/{item_id}", "/media/remote/{url_hash}", "/api/federation/objects",
       # Outbound interactions (FP4-9)
       "/api/federation/notes", "/api/federation/notes/{note_id}", "/api/federation/notes/{note_id}/pin", "/api/federation/mention-suggestions", "/api/federation/kb-targets", "/api/renditions/plus-one", "/api/federation/opinions/hide", "/api/federation/opinions/item", "/api/federation/objects/{object_id}/opinions", "/api/federation/timeline/{item_id}/favourite", "/api/federation/timeline/{item_id}/boost", "/api/federation/timeline/{item_id}/vote",
       # Interactions with a post by its address (User Home design Section 5)
       "/api/federation/posts/states", "/api/federation/posts/item", "/api/federation/intents",
       # Fediverse lookup
       "/api/federation/lookup",
       # Translation of a stored public object (unit FNU4)
       "/api/translations", "/api/translations/state", "/api/translations/preference",
       # Quotes (FP4-9Q)
       "/api/federation/quotes", "/api/federation/quotes/{quote_id}",
       # Lists, saved social views, direct conversations, social activity, and read markers
       "/api/federation/lists", "/api/federation/lists/{list_id}", "/api/federation/lists/{list_id}/members",
       "/api/federation/saved-views", "/api/federation/saved-views/{view_id}",
       "/api/federation/conversations", "/api/federation/conversations/{conversation_id}/read", "/api/federation/conversations/{conversation_id}",
       "/api/federation/activity", "/api/federation/markers",
       # Account feeds (FP4-F1, FP4-F2)
       "/api/feeds", "/api/feeds/poll", "/api/feeds/opml", "/api/feeds/items",
       # Feed view (FP4-F3)
       "/api/feeds/items/{item_id}", "/api/feeds/items/{item_id}/ingest", "/api/feeds/discover", "/render/feed/{item_id}",
       # Contribution to a theme (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 9.2)
       "/submissions", "/submissions/{number}",
       # Grants for shared knowledge bases of other servers
       "/api/kb/remote-grants",
       # Agent-driven client extraction routes (AE5)
       "/api/client-extraction/stage", "/api/client-extraction/sources", "/api/client-extraction/sources/{document_id}/claim", "/api/client-extraction/sources/{document_id}/renew", "/api/client-extraction/sources/{document_id}/release", "/api/client-extraction/spec", "/api/client-extraction/sources/{document_id}", "/api/client-extraction/sources/{document_id}/submit"}
SYSTEM = {
    "/health", "/robots.txt", "/ns", "/ns/v1", "/ns/v2", "/ns/v3", "/sitemap.xml", "/favicon.ico", "/favicon.svg", "/apple-touch-icon.png",
    "/apple-touch-icon-precomposed.png", "/manifest.json", "/site.webmanifest", "/browserconfig.xml",
    "/sw.js",
    "/icon", "/font", "/fonts/NotoSansKR-Regular.woff2", "/fonts/NotoSansKR-Bold.woff2",
    "/fonts/NotoSerifKR-Regular.woff2", "/fonts/NotoSerifKR-Bold.woff2", "/fonts/D2Coding.woff2",
    "/fonts/D2CodingBold.woff2", "/silvercord/{token}", "/silvercord/{token}/graph", "/silvercord/{token}/workspace", "/silvercord/{token}/raw", "/silvercord/{token}/export/{format}", "/silvercord/{token}/renditions/{template}", "/silvercord/{token}/renditions/remote/{key}", "/silvercord/{token}/opinions", "/silvercord/{token}/renditions/{template}/opinions", "/silvercord/{token}/opinions/{key}", "/silvercord/{token}/renditions/{template}/opinions/{key}", "/silvercord/{token}/renditions/remote/{key}/opinions", "/silvercord/{token}/renditions/remote/{rkey}/opinions/{key}", "/entity/{token}", "/p/presentation", "/image", "/images/{filename:path}",
    "/p/images/{filename:path}", "/media/federation/{media_id}", "/media/federation/{media_id}/poster", "/media/scribe/{media_id}", "/static/locales/{path:path}", "/static/{path:path}", "/reference", "/openapi/v1.json", "/openapi/account.json", "/openapi/admin.json", "/openapi.yaml",
    "/api/accounts/search", "/api/me/agents", "/api/me/agents/{agent_id}",
    *(spec.path for spec in V1_ROUTE_SPECS),
    # The Mastodon-compatible client API (unit FNU5): system routes, the token check is in the handler.
    *(path for _method, path in MASTODON_API_ROUTE_KEYS),
    "/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp",
    "/.well-known/oauth-authorization-server", "/oauth/register", "/oauth/authorize", "/oauth/token", "/oauth/revoke",
    "/oauth/device_authorization", "/device", "/api/v1/me/oauth/grants",
    "/mcp", "/support/bundle/{token}", "/support/graph-bundle/{token}", "/setup", "/setup/link", "/login", "/logout", "/api/auth/reauth", "/api/locale", "/api/interaction-timing", "/api/ui-style",
    "/admin/accounts", "/api/admin/accounts", "/api/admin/accounts/email", "/api/admin/accounts/signup-trace",
    "/api/admin/usernames/retired", "/api/admin/usernames/release",
    "/invite/{code}",
    # The public account directory, in both modes (KNOWLEDGE_FEDERATION_DESIGN.md Section 8.3 rule 2)
    "/directory", "/tags/{tag}", "/about",
    "/admin/server", "/api/admin/server", "/api/admin/server/mode", "/api/admin/server/invites", "/api/admin/server/languages", "/api/admin/server/log-retention", "/api/admin/server/crawling", "/api/admin/server/ui-style",
    "/api/admin/server-tier", "/api/admin/federation", "/api/admin/federation/reading", "/admin/federation",
    # The known servers and their moderation rules (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 10, unit FS7)
    "/api/admin/federation/servers", "/api/admin/federation/servers/{domain}", "/api/admin/federation/servers/{domain}/moderation", "/api/admin/federation/servers/{domain}/delivery-restart", "/api/admin/federation/servers/{domain}/read", "/api/admin/federation/servers/{domain}/purge",
    # Private network federation allowlist (PRIVATE_NETWORK_FEDERATION_DESIGN.md Section 6.1)
    "/api/admin/federation/private-allowlist", "/api/admin/federation/private-allowlist/discover", "/api/admin/federation/private-allowlist/blocked", "/api/admin/federation/private-allowlist/blocked/{host}", "/api/admin/federation/private-allowlist/{host}",
    "/api/admin/federation/reports", "/api/admin/federation/reports/{report_id}/resolve", "/api/admin/federation/reports/{report_id}/dismiss",
    # Knowledge federation (KNOWLEDGE_FEDERATION_DESIGN.md Section 13, unit KF1)
    "/api/admin/federation/journal", "/api/admin/federation/journal/{entry_id}", "/api/admin/federation/journal/{entry_id}/replay",
    "/auth/oidc/{id}/start", "/auth/oidc/{id}/callback", "/auth/oidc/{id}/backchannel-logout", "/auth/oidc/signup", "/api/auth/reauth/oidc/{id}/start", "/admin/idp", "/api/admin/idp", "/api/admin/idp/{id}/secret", "/api/admin/idp/{id}/check", "/api/admin/idp/{id}/migrate-issuer",
    "/admin", "/admin/providers", "/admin/limits", "/admin/audit",
    "/api/admin/mcp/telemetry",
    "/admin/backups", "/api/admin/account-backups", "/api/admin/account-backups/restore",
    "/admin/storage", "/api/admin/storage", "/api/admin/storage/test",
    # The translation service of the server (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md unit FNU4)
    "/admin/translation", "/api/admin/translation", "/api/admin/translation/test",
    # The graph maintenance (ALIAS_CORRECTION_DESIGN.md Section 12.2): the server administrator only.
    "/admin/graph", "/api/admin/graph/overview", "/api/admin/graph/references", "/api/admin/graph/references/cleanup",
    "/api/admin/graph/tbox/reconcile", "/api/admin/graph/propositions/{prop_id}", "/api/admin/graph/tbox/schema",
    "/api/admin/alias-correction/settings", "/api/admin/alias-correction/sweep", "/api/admin/alias-correction/report", "/api/admin/alias-correction/cases",
    "/api/admin/graph/document-merge/settings", "/api/admin/graph/document-merge/sweep", "/api/admin/graph/document-merge/report", "/api/admin/graph/document-merge/proposals",
    # The laboratory (LABORATORY_DESIGN.md): the server administrator only.
    "/laboratory", "/laboratory/measurements", "/laboratory/shadows", "/api/admin/laboratory/runs", "/api/admin/laboratory/runs/{run_id}", "/api/admin/laboratory/stt-hints", "/api/admin/laboratory/decisions-shadow",
    "/admin/plugins", "/api/admin/plugins", "/api/admin/plugins/{id}",
    "/api/admin/plugin-submissions", "/api/admin/plugin-submissions/{id}", "/api/admin/plugin-submissions/{id}/review", "/api/admin/plugin-submissions/{id}/approve", "/api/admin/plugin-submissions/{id}/reject",
    "/account/telegram", "/account/notifications", "/account/backups", "/account/federation", "/account/agents",
    "/support/bundles",
    # The steps of one document and the AI of each step, for each account.
    "/support/pipeline",
    "/settings", "/account", "/account/profile", "/account/security", "/account/invites", "/account/providers", "/settings/kb",
    "/settings/reader", "/settings/feeds", "/settings/tags", "/settings/rules",
    "/settings/opml", "/account/mcp",
    "/syndication",
    "/api/syndication/dispatch",
    "/api/syndication/dispatches",
    "/api/syndication/link-preview", "/api/syndication/mediation",
    # Reputation of the account of the credential (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 8.6)
    "/api/reputation",
    # Automatic contribution and mutual collaboration (Sections 9.9, 9.10)
    "/api/kb/similar", "/api/seed-entities/search", "/api/auto-rule", "/api/auto-rule/dry-run", "/api/contributions", "/api/contribution-blocks", "/api/contribution-blocks/{document}",
    "/api/mutual-collaborations", "/api/mutual-collaborations/{account}", "/api/admin/auto-contribution",
    "/api/me/pair-review/items", "/api/me/pair-review/items/{item_id}/verdict", "/api/me/pair-review/stats",
}
# The admin gives and removes the role ``moderator`` of a shared knowledge base (design Section 10.2), and reviews the shadow records of the same-subject source merge (EXPANSION.md §3.1).
SYSTEM_KEYS = {*((m, "/api/admin/reputations") for m in ("GET", "HEAD")), ("PUT", "/api/admin/reputations/settings"), *((m, "/api/admin/expansion/shadow") for m in ("GET", "HEAD")), ("PUT", "/api/admin/expansion/shadow/{record_id}/verdict"), *((m, "/api/admin/pair-review/report") for m in ("GET", "HEAD")), ("PUT", "/api/admin/kb/{number}/moderators/{account}"), ("DELETE", "/api/admin/kb/{number}/moderators/{account}"), ("POST", "/api/admin/kb/{number}/worldview-override"), *((m, "/api/admin/themes") for m in ("GET", "HEAD", "POST")), ("PUT", "/api/admin/themes/settings"), ("POST", "/api/admin/themes/judge"), ("PATCH", "/api/admin/themes/{number}"), ("DELETE", "/api/admin/themes/{number}"), ("PUT", "/api/admin/themes/{number}/knowledge-bases/{kb}"), ("PUT", "/api/admin/themes/{number}/remote-knowledge-bases/{remote_id}"), ("POST", "/api/admin/themes/{number}/merge")}
ADMIN_KEYS = {
    *((m, "/api/admin/auto-contribution") for m in ("GET", "HEAD", "PUT")),
    *((m, p) for p in ("/providers", "/limits") for m in ("GET", "HEAD", "POST", "PATCH")),
    ("GET", "/providers/models"),
    ("HEAD", "/providers/models"),
    ("POST", "/providers/models/refresh"),
    ("POST", "/providers/test"),
    ("POST", "/providers/check"),
    *SYSTEM_KEYS,
    *((m, p) for p in ("/admin/accounts", "/api/admin/accounts", "/api/admin/accounts/signup-trace", "/admin/server", "/api/admin/server") for m in ("GET", "HEAD")),
    ("PATCH", "/api/admin/accounts"),
    ("POST", "/api/admin/accounts/email"),
    ("GET", "/api/admin/usernames/retired"),
    ("HEAD", "/api/admin/usernames/retired"),
    ("POST", "/api/admin/usernames/release"),
    ("POST", "/api/admin/server/mode"),
    ("POST", "/api/admin/server/invites"),
    ("PUT", "/api/admin/server/languages"),
    ("PUT", "/api/admin/server/log-retention"),
    ("PUT", "/api/admin/server/ui-style"),
    *((m, "/api/admin/server/crawling") for m in ("GET", "HEAD", "PUT")),
    # LABORATORY_DESIGN.md: the laboratory area and its API.
    *((m, p) for p in ("/laboratory", "/laboratory/measurements", "/laboratory/shadows", "/api/admin/laboratory/runs", "/api/admin/laboratory/runs/{run_id}") for m in ("GET", "HEAD")),
    ("DELETE", "/api/admin/laboratory/runs/{run_id}"),
    ("POST", "/api/admin/laboratory/stt-hints"),
    *((m, "/api/admin/laboratory/decisions-shadow") for m in ("GET", "HEAD", "PUT")),
    *((m, "/api/admin/server-tier") for m in ("GET", "HEAD", "PUT", "PATCH")),
    *((m, "/api/admin/federation") for m in ("GET", "HEAD")),
    *((m, "/api/admin/federation/reading") for m in ("GET", "HEAD", "PUT")),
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
    *((m, p) for p in ("/api/admin/federation/journal", "/api/admin/federation/journal/{entry_id}") for m in ("GET", "HEAD")),
    ("POST", "/api/admin/federation/journal/{entry_id}/replay"),
    *((m, "/admin/federation") for m in ("GET", "HEAD")),
    *((m, "/admin/idp") for m in ("GET", "HEAD")),
    *((m, "/api/admin/idp") for m in ("GET", "HEAD", "PUT")),
    *((m, "/api/admin/idp/{id}/secret") for m in ("PUT", "DELETE")),
    ("POST", "/api/admin/idp/{id}/check"),
    ("POST", "/api/admin/idp/{id}/migrate-issuer"),
    *((m, p) for p in ("/admin", "/admin/providers", "/admin/limits", "/admin/audit", "/api/admin/mcp/telemetry") for m in ("GET", "HEAD")),
    *((m, p) for p in ("/admin/backups", "/api/admin/account-backups") for m in ("GET", "HEAD")),
    ("POST", "/api/admin/account-backups/restore"),
    *((m, p) for p in ("/admin/storage", "/api/admin/storage") for m in ("GET", "HEAD")),
    ("PUT", "/api/admin/storage"),
    ("POST", "/api/admin/storage/test"),
    *((m, p) for p in ("/admin/translation", "/api/admin/translation") for m in ("GET", "HEAD")),
    ("PUT", "/api/admin/translation"),
    ("POST", "/api/admin/translation/test"),
    # ALIAS_CORRECTION_DESIGN.md Section 12.2: the graph maintenance.
    *((m, p) for p in ("/admin/graph", "/api/admin/graph/overview", "/api/admin/graph/references", "/api/admin/graph/tbox/schema", "/api/admin/alias-correction/settings", "/api/admin/alias-correction/report", "/api/admin/alias-correction/cases") for m in ("GET", "HEAD")),
    ("POST", "/api/admin/graph/references/cleanup"),
    ("POST", "/api/admin/graph/tbox/reconcile"),
    ("PATCH", "/api/admin/graph/propositions/{prop_id}"),
    ("PUT", "/api/admin/alias-correction/settings"),
    ("POST", "/api/admin/alias-correction/sweep"),
    *((m, p) for p in ("/api/admin/graph/document-merge/settings", "/api/admin/graph/document-merge/report", "/api/admin/graph/document-merge/proposals") for m in ("GET", "HEAD")),
    ("PUT", "/api/admin/graph/document-merge/settings"),
    ("POST", "/api/admin/graph/document-merge/sweep"),
    *((m, p) for p in ("/admin/plugins", "/api/admin/plugins", "/api/admin/plugin-submissions", "/api/admin/plugin-submissions/{id}") for m in ("GET", "HEAD")),
    ("PUT", "/api/admin/plugins"),
    ("PUT", "/api/admin/plugins/{id}"),
    ("DELETE", "/api/admin/plugins/{id}"),
    ("POST", "/api/admin/plugin-submissions/{id}/review"),
    ("POST", "/api/admin/plugin-submissions/{id}/approve"),
    ("POST", "/api/admin/plugin-submissions/{id}/reject"),
    ("GET", "/openapi/admin.json"),
    ("HEAD", "/openapi/admin.json"),
    ("DELETE", "/api/v1/kbs/{kb}"),
}
# Network mode only: the routes for more than one account (invites). The key routes are in the two modes because the server administrator has a personal key. ActivityPub is the same in the two modes (KNOWLEDGE_FEDERATION_DESIGN.md Section 15 rule 5).
NETWORK_ONLY_KEYS: set[tuple[str, str]] = {
    *((m, "/invite/{code}") for m in ("GET", "HEAD", "POST")),
    *((m, "/api/invites") for m in ("GET", "HEAD", "POST", "PATCH")),
    *((m, "/auth/oidc/signup") for m in ("GET", "HEAD", "POST")),
}


# ``POST /kb`` makes a shared knowledge base for the account of the credential (design Section 10.1); the prefix is ignored.
ANY_KEYS = {("POST", "/kb")}
# ``PATCH /`` and ``DELETE /`` act on the knowledge base that the path selects; only ``GET /`` and ``HEAD /`` have the surface ``root``.
NAMESPACED_ROOT_KEYS = {("PATCH", "/"), ("DELETE", "/")}


def _expected_surface(path: str, method: str = "") -> str:
    if (method, path) in COLLECTION_KEYS:
        return "collection"
    if (method, path) in ANY_KEYS:
        return "any"
    if (method, path) in NAMESPACED_ROOT_KEYS:
        return "namespaced"
    if (method, path) in SYSTEM_KEYS:
        return "system"
    if path in ROOT:
        return "root"
    if path in ANY:
        return "any"
    if path in SYSTEM:
        return "system"
    return "namespaced"


def _policy_dict_node() -> ast.Dict:
    tree = ast.parse(inspect.getsource(security))
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", None) == "ROUTE_POLICY":
            assert isinstance(node.value, ast.Dict)
            return node.value
    raise AssertionError("ROUTE_POLICY literal not found")


def test_every_policy_value_uses_an_explicit_surface_helper():
    node = _policy_dict_node()
    assert len(node.keys) == len(security.ROUTE_POLICY)
    for key, value in zip(node.keys, node.values, strict=True):
        label = ast.unparse(key)
        assert isinstance(value, ast.Call) and isinstance(value.func, ast.Name), label
        assert value.func.id in SURFACE_HELPERS, label
        assert len(value.args) == 2 and all(isinstance(arg, ast.Constant) for arg in value.args), label
        for keyword in value.keywords:
            if keyword.arg == "step_up":
                assert value.func.id in ("_namespaced", "_system") and ast.literal_eval(keyword.value) is True, label
                continue
            assert keyword.arg == "modes" and ast.unparse(keyword.value) in {"ALL_MODES", "NETWORK_ONLY"}, label


@pytest.mark.parametrize("helper", sorted(SURFACE_HELPERS))
def test_surface_helpers_pass_surface_and_modes_explicitly(helper):
    func = getattr(security, helper)
    tree = ast.parse(inspect.getsource(func))
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "RouteRule"]
    assert len(calls) == 1
    keywords = {k.arg: k.value for k in calls[0].keywords}
    assert set(keywords) - {"step_up"} == {"access", "capability", "surface", "modes"}
    assert ast.literal_eval(keywords["surface"]) == SURFACE_HELPERS[helper]
    rule = func("read", "read")
    assert rule.surface == SURFACE_HELPERS[helper] and rule.modes == security.ALL_MODES and rule.step_up is False
    assert func("read", "read", modes=security.NETWORK_ONLY).modes == security.NETWORK_ONLY
    with pytest.raises(ValueError):
        func("read", "unknown-capability")


def test_built_in_oauth_and_retired_routes_in_policy():
    assert security.lookup_route_rule("POST", "/oauth/authorize/telegram-push") is None
    assert security.lookup_route_rule("GET", "/oauth/authorize/poll") is None
    assert security.lookup_route_rule("HEAD", "/oauth/authorize/poll") is None
    for builtin_method, builtin_path in (
        ("GET", "/.well-known/oauth-protected-resource"),
        ("HEAD", "/.well-known/oauth-protected-resource"),
        ("GET", "/.well-known/oauth-protected-resource/mcp"),
        ("HEAD", "/.well-known/oauth-protected-resource/mcp"),
        ("GET", "/.well-known/oauth-authorization-server"),
        ("HEAD", "/.well-known/oauth-authorization-server"),
        ("POST", "/oauth/register"),
        ("GET", "/oauth/authorize"),
        ("HEAD", "/oauth/authorize"),
        ("POST", "/oauth/authorize"),
        ("POST", "/oauth/token"),
        ("POST", "/oauth/revoke"),
        ("POST", "/oauth/device_authorization"),
        ("GET", "/device"),
        ("HEAD", "/device"),
        ("POST", "/device"),
        ("GET", "/api/v1/me/oauth/grants"),
        ("HEAD", "/api/v1/me/oauth/grants"),
        ("POST", "/api/v1/me/oauth/grants"),
        ("DELETE", "/api/v1/me/oauth/grants"),
    ):
        assert security.lookup_route_rule(builtin_method, builtin_path) is not None
    for retired_method, retired_path in (
        ("GET", "/api/me/oauth/grants"),
        ("HEAD", "/api/me/oauth/grants"),
        ("POST", "/api/me/oauth/grants"),
        ("DELETE", "/api/me/oauth/grants"),
        ("GET", "/_claire_gate/enter"),
        ("GET", "/_claire_gate/check"),
        ("GET", "/api/admin/rauthy-gate"),
        ("POST", "/api/admin/rauthy-gate/open"),
        ("POST", "/api/admin/rauthy-gate/close"),
        ("GET", "/api/admin/rauthy-password-policy"),
        ("PUT", "/api/admin/rauthy-password-policy"),
        ("GET", "/api/me/security/rauthy"),
        ("DELETE", "/api/me/security/rauthy/passkeys/pk1"),
        ("GET", "/api/me/mcp/clients"),
        ("DELETE", "/api/me/mcp/clients"),
        ("POST", "/api/me/mcp/clients/approve"),
        ("GET", "/admin/mcp"),
        ("HEAD", "/admin/mcp"),
        ("GET", "/admin/webmcp"),
        ("HEAD", "/admin/webmcp"),
        ("GET", "/account/webmcp"),
        ("HEAD", "/account/webmcp"),
    ):
        assert security.lookup_route_rule(retired_method, retired_path) is None


def test_surfaces_modes_and_admin_access_match_design_table():
    surfaces = {key: rule.surface for key, rule in security.ROUTE_POLICY.items()}
    assert surfaces == {key: _expected_surface(key[1], key[0]) for key in security.ROUTE_POLICY}
    assert {key for key, rule in security.ROUTE_POLICY.items() if rule.modes != security.ALL_MODES} == NETWORK_ONLY_KEYS
    assert all(rule.modes <= security.ALL_MODES and rule.modes for rule in security.ROUTE_POLICY.values())
    assert {key for key, rule in security.ROUTE_POLICY.items() if rule.access == "admin"} == ADMIN_KEYS
    # /setup은 admin이 아니다(설정 전 관리자는 setup_required 상태로 owner 세션을 쓴다).
    assert security.ROUTE_POLICY[("GET", "/setup")].access == "owner"
    # 루트 GET /는 root 표면 하나뿐이다.
    assert {k for k, r in security.ROUTE_POLICY.items() if r.surface == "root"} == {("GET", "/"), ("HEAD", "/")}


@pytest.mark.parametrize(
    ("method", "path", "key"),
    [
        ("GET", "/images/a/b.png", ("GET", "/images/{filename:path}")),
        ("HEAD", "/images/x.png", ("HEAD", "/images/{filename:path}")),
        ("GET", "/p/images/x.png", ("GET", "/p/images/{filename:path}")),
        ("GET", "/static/css/app.css", ("GET", "/static/{path:path}")),
        ("head", "/static/app.js", ("HEAD", "/static/{path:path}")),
        ("GET", "/graph", ("GET", "/graph")),
        ("GET", "/entities", ("GET", "/entities")),
        ("GET", "/documents", ("GET", "/documents")),
    ],
)
def test_path_parameter_keys_are_compiled(method, path, key):
    assert security.lookup_route_rule(method, path) is security.ROUTE_POLICY[key]


def test_path_parameter_lookup_is_fail_closed():
    assert security.lookup_route_rule("POST", "/static/app.js") is None
    assert security.lookup_route_rule("GET", "/static") is None
    assert security.lookup_route_rule("GET", "/imagesx/a.png") is None
    assert security.lookup_route_rule("GET", "/nope") is None
    assert security.lookup_route_rule("GET", "/read") is None
    # 매개변수 키 문자열 자체는 정확 키 표에 없다(매개변수 표에서만 찾는다).
    assert ("GET", "/images/{filename:path}") not in security._EXACT_ROUTE_POLICY
    param_keys = {(m, p) for (m, p) in security.ROUTE_POLICY if "{" in p}
    assert {(m, r.pattern) for m, r, _ in security._PARAM_ROUTE_POLICY} == {
        (m, compile_path(p)[0].pattern) for m, p in param_keys
    }


# --- 마운트된 라우트와 1:1 -------------------------------------------------------


@dataclass
class _Settings:
    db_file: Path
    data_dir: Path
    environment: str = "development"
    public_url: str = "http://127.0.0.1:8765"
    cors_allowed_origins: str = ""


@pytest.fixture
def mounted_app(tmp_path: Path, monkeypatch) -> Starlette:
    for name in list(os.environ):
        if name.startswith("CLAIRE_"):
            monkeypatch.delenv(name, raising=False)
    service = SimpleNamespace(provider=SimpleNamespace(name="stub"))
    app = server.create_app(_Settings(db_file=tmp_path / "claire.db", data_dir=tmp_path), service)
    while not isinstance(app, Starlette):
        app = app.app
    yield app


def _mounted_keys(app: Starlette) -> list[tuple[str, str]]:
    keys: list[tuple[str, str]] = []
    for route in app.routes:
        if isinstance(route, Route):
            keys.extend((method, route.path) for method in sorted(route.methods or ()))
        elif isinstance(route, Mount):
            keys.extend((method, f"{route.path}/{{path:path}}") for method in ("GET", "HEAD"))
        else:  # pragma: no cover - 새 라우트 종류가 생기면 계약을 다시 정한다
            raise AssertionError(f"unexpected route type: {route!r}")
    return keys


def test_each_mounted_route_has_exactly_one_policy_entry(mounted_app):
    keys = _mounted_keys(mounted_app)
    # 같은 (method, path)가 두 번 마운트되지 않는다(정책 항목 하나 = 라우트 하나).
    assert len(keys) == len(set(keys))
    assert set(keys) == set(security.ROUTE_POLICY)
    for route in mounted_app.routes:
        if isinstance(route, Mount):
            sample = f"{route.path}/x/y.css"
            assert security.lookup_route_rule("GET", sample) is security.ROUTE_POLICY[("GET", f"{route.path}/{{path:path}}")]
