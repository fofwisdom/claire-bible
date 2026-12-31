"""Credential scopes, route capabilities, step-up, and collections (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Sections 6.6 to 6.9, 7, 11.3; unit CT-2).

- Each route declares a capability and a minimum scope (Section 6.9 rule 3).
- The scope ``write`` replaces ``collaborator``: it ingests into the personal knowledge base and gets 403 for the decisions of the person.
- A bearer credential never passes a step-up route (Section 6.8).
- No IdP claim gives a right (Section 6.7).
- Old ``collaborator`` sessions end and old ``collaborator`` tokens only read (Section 6.6 rule 2).
- The collections ``/kb``, ``/@{u}/kb``, and ``/themes`` (Section 7).
"""

from __future__ import annotations

import dataclasses
import json
import re
import sqlite3
import time
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.applications import Starlette
from starlette.routing import Mount, Route
from starlette.testclient import TestClient

from tests.kb_paths import kb_list, step_up_request
from tests.test_oidc_core import _make_jwt, _rsa_to_jwk

from claire.accounts import kb_access
from claire.api import security
from claire.api.oidc import ExternalIdentity, IdpProviderMeta, OidcClient
from claire.api.server import create_app
from claire.core.config import Settings
from claire.store import accounts as accounts_store
from claire.store import db as dbm
from claire.store import kb_collab
from claire.store import themes as themes_store
from claire.store.knowledge_base import KnowledgeBaseManager
from tests.auth_helpers import bearer_headers

PUBLIC_URL = "http://127.0.0.1:8765"


def _settings(tmp_path: Path) -> Settings:
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    return Settings(
        CLAIRE_DB_PATH=str(tmp_path / "data" / "claire.db"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN=PUBLIC_URL,
    )


def _bearer(settings: Settings, scope: str, *, account_id: int = 1) -> dict[str, str]:
    return bearer_headers(settings, scope=scope, account_id=account_id)


# --- Section 6.9 rule 3: each route has a capability and a minimum scope ------------------------------------------

# (methods, path, minimum scope, capability) of each route that acts on a knowledge base. Each other route declares ``none``.
KB_ROUTES = [
    ("POST", "/document/pin", "owner", "curate"),
    ("POST", "/document/title", "owner", "curate"),
    ("DELETE", "/", "owner", "delete"),
    ("PUT", "/document/presentation/adoc", "owner", "maintain"),
    ("POST", "/document/presentation/compile", "owner", "maintain"),
    ("POST", "/document/presentation/compose", "owner", "maintain"),
    ("POST", "/document/presentation/generate", "owner", "maintain"),
    ("POST", "/entity/primary-label", "owner", "maintain"),
    ("POST", "/resolution/rollback", "owner", "maintain"),
    ("POST", "/regenerate", "write", "maintain"),
    ("POST", "/regenerate-stream", "write", "maintain"),
    ("GET|HEAD", "/p/presentation", "none", "read"),
    ("POST", "/research", "owner", "read"),
    ("POST", "/synthesize", "owner", "read"),
    ("GET|HEAD", "/", "readonly", "read"),
    ("GET|HEAD", "/document", "readonly", "read"),
    ("GET|HEAD", "/document/presentation", "readonly", "read"),
    ("GET|HEAD", "/document/presentation/adoc", "readonly", "read"),
    ("GET|HEAD", "/documents", "readonly", "read"),
    ("GET|HEAD", "/entities", "readonly", "read"),
    ("GET|HEAD", "/graph", "readonly", "read"),
    ("GET|HEAD", "/ingest/active", "readonly", "read"),
    ("GET|HEAD|POST", "/mcp", "readonly", "read"),
    ("GET|HEAD", "/node", "readonly", "read"),
    ("GET|HEAD", "/resolution/decisions", "readonly", "read"),
    ("POST", "/search", "readonly", "read"),
    ("GET|HEAD", "/stats", "readonly", "read"),
    ("GET|HEAD", "/whoami", "readonly", "read"),
    ("POST", "/document/purge", "owner", "remove"),
    ("POST", "/document/hide", "owner", "review"),
    ("POST", "/document/seen", "owner", "review"),
    ("PATCH", "/", "owner", "settings"),
    ("POST", "/support/graph-bundle", "owner", "settings"),
    ("DELETE|POST", "/membership", "owner", "join"),
    ("POST", "/contributions", "write", "contribute_direct"),
    ("GET|HEAD", "/contributions", "readonly", "read"),
    ("DELETE", "/contributions/{number}", "write", "read"),
    ("PATCH", "/contributions/{number}", "owner", "review"),
    ("POST", "/contributions/{number}/remove", "owner", "remove"),
    ("POST", "/contributions/{number}/retry", "write", "read"),
    ("POST", "/curations", "owner", "curate"),
    ("GET|HEAD", "/remote-sources", "owner", "curate"),
    ("GET|HEAD", "/remote-collaborators", "owner", "people"),
    ("POST", "/remote-collaborators", "owner", "people"),
    ("DELETE", "/remote-collaborators/{grant}", "owner", "people"),
    ("GET|HEAD", "/members", "readonly", "read"),
    ("POST", "/members/bulk", "owner", "people"),
    ("PATCH", "/members/{account}", "owner", "people"),
    ("POST", "/scribe-federation/terminate", "owner", "scribe_terminate"),
    ("GET|HEAD", "/cases", "readonly", "read"),
    ("POST", "/cases", "write", "case_participate"),
    ("GET|HEAD", "/cases/{case_id}", "readonly", "read"),
    ("PATCH", "/cases/{case_id}", "write", "case_participate"),
    ("POST", "/cases/{case_id}/items", "write", "case_participate"),
    ("DELETE", "/cases/{case_id}/items/{item_kind}/{item_id}", "owner", "curate"),
    ("GET|HEAD", "/cases/{case_id}/digest", "readonly", "read"),
    ("POST", "/cases/{case_id}/research", "write", "scribe_post"),
    ("GET|HEAD", "/cases/{case_id}/synthesis", "readonly", "read"),
    ("POST", "/cases/{case_id}/synthesis", "write", "scribe_post"),
    ("GET|HEAD", "/cases/{case_id}/guardrails", "readonly", "read"),
    ("PATCH", "/cases/{case_id}/guardrails", "owner", "settings"),
    ("GET|HEAD", "/timeline/permissions", "readonly", "read"),
    ("POST", "/timeline/media", "write", "scribe_post"),
    ("GET|HEAD", "/timeline", "readonly", "read"),
    ("POST", "/timeline", "write", "scribe_post"),
    ("POST", "/timeline/{post_id}/react", "write", "scribe_post"),
    ("GET|HEAD", "/events/stream", "readonly", "read"),
    ("GET|HEAD", "/events/inbox", "readonly", "read"),
    ("POST", "/events/ack", "write", "case_participate"),
    ("GET|HEAD", "/webhooks", "owner", "settings"),
    ("POST", "/webhooks", "owner", "settings"),
    ("PATCH", "/webhooks/{webhook_id}", "owner", "settings"),
    ("DELETE", "/webhooks/{webhook_id}", "owner", "settings"),
    ("POST", "/webhooks/{webhook_id}/rotate-secret", "owner", "settings"),
    ("GET|HEAD", "/webhooks/{webhook_id}/deliveries", "owner", "settings"),
    ("GET|HEAD", "/moderation-log", "owner", "people"),
    ("GET|HEAD", "/auto-denials", "owner", "people"),
    ("DELETE|PUT", "/auto-denials/{account}", "owner", "people"),
    ("DELETE|PUT", "/api/admin/kb/{number}/moderators/{account}", "owner", "moderators"),
    ("POST", "/api/admin/kb/{number}/worldview-override", "owner", "settings"),
    ("POST", "/share", "readonly", "share"),
    ("DELETE", "/share", "write", "share"),
    ("POST", "/entities/{entity_id}/share", "readonly", "share"),
    ("DELETE", "/entities/{entity_id}/share", "write", "share"),
    ("POST", "/api/federation/timeline/{item_id}/ingest", "owner", "write"),
    ("POST", "/api/feeds/items/{item_id}/ingest", "owner", "write"),
    ("POST", "/api/federation/publish", "write", "write"),
    ("POST", "/api/federation/withdraw", "write", "write"),
    ("POST", "/api/syndication/dispatch", "write", "write"),
    ("POST", "/ingest", "write", "write"),
    ("POST", "/ingest-stream", "write", "write"),
    ("POST", "/reingest", "write", "write"),
    ("POST", "/reingest-stream", "write", "write"),
    ("POST", "/api/client-extraction/stage", "write", "write"),
    ("GET|HEAD", "/api/client-extraction/sources", "write", "write"),
    ("POST", "/api/client-extraction/sources/{document_id}/claim", "write", "write"),
    ("POST", "/api/client-extraction/sources/{document_id}/renew", "write", "write"),
    ("POST", "/api/client-extraction/sources/{document_id}/release", "write", "write"),
    ("GET|HEAD", "/api/client-extraction/sources/{document_id}", "write", "write"),
    ("POST", "/api/client-extraction/sources/{document_id}/submit", "write", "write"),
    ("POST", "/api/v1/kbs/personal/ingest", "write", "write"),
    ("POST", "/api/v1/kbs/personal/ingest/stream", "write", "write"),
    ("POST", "/api/v1/kbs/personal/documents/{doc_id}/worldview-judgement", "write", "maintain"),
    ("POST", "/api/v1/kbs/personal/worldview-judgement", "write", "maintain"),
    ("GET|HEAD", "/api/v1/kbs/{kb}", "readonly", "read"),
    ("PATCH", "/api/v1/kbs/{kb}", "owner", "settings"),
    ("DELETE", "/api/v1/kbs/{kb}", "owner", "delete"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/documents", "readonly", "read"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/documents/{doc_id}", "readonly", "read"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/documents/{doc_id}/raw", "readonly", "read"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/documents/{doc_id}/export", "readonly", "read"),
    ("PATCH", "/api/v1/kbs/{kb}/documents/{doc_id}", "owner", "curate"),
    ("POST", "/api/v1/kbs/{kb}/documents/{doc_id}/renditions", "owner", "curate"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/documents/{doc_id}/renditions", "readonly", "read"),
    ("DELETE", "/api/v1/kbs/{kb}/documents/{doc_id}/renditions/{template}", "owner", "curate"),
    ("DELETE", "/api/v1/kbs/{kb}/documents/{doc_id}", "owner", "remove"),
    ("POST", "/api/v1/kbs/{kb}/search", "readonly", "read"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/graph", "readonly", "read"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/graph/intelligence", "readonly", "read"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/contradictions", "readonly", "read"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/entities", "readonly", "read"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/entities/{entity_id}", "readonly", "read"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/entities/{entity_id}/similarity", "readonly", "read"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/entities/{entity_id}/neighbors", "readonly", "read"),
    # WORLDVIEW_INTEGRITY_AND_CURATION_UX_DESIGN.md Section 4.4: the worldview curation of a unit, and the QuickStatements export.
    ("PATCH", "/api/v1/kbs/{kb}/entities/{entity_id}/worldview", "owner", "maintain"),
    ("PATCH", "/api/v1/kbs/{kb}/propositions/{proposition_id}/worldview", "owner", "maintain"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/entities/{entity_id}/wikidata-export", "readonly", "read"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/graph/path", "readonly", "read"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/contributions", "readonly", "read"),
    ("POST", "/api/v1/kbs/{kb}/contributions", "write", "contribute_direct"),
    ("PATCH", "/api/v1/kbs/{kb}/contributions/{number}", "owner", "review"),
    ("DELETE", "/api/v1/kbs/{kb}/contributions/{number}", "write", "read"),
    ("POST", "/api/v1/kbs/{kb}/contributions/{number}/retry", "write", "read"),
    ("POST", "/api/v1/kbs/{kb}/contributions/{number}/remove", "owner", "remove"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/members", "readonly", "read"),
    ("DELETE|POST", "/api/v1/kbs/{kb}/members", "owner", "join"),
    ("POST", "/api/v1/kbs/{kb}/members/bulk", "owner", "people"),
    ("PATCH", "/api/v1/kbs/{kb}/members/{account}", "owner", "people"),
    ("POST", "/api/v1/kbs/{kb}/scribe-federation/terminate", "owner", "scribe_terminate"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/cases", "readonly", "read"),
    ("POST", "/api/v1/kbs/{kb}/cases", "write", "case_participate"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/cases/{case_id}", "readonly", "read"),
    ("PATCH", "/api/v1/kbs/{kb}/cases/{case_id}", "write", "case_participate"),
    ("POST", "/api/v1/kbs/{kb}/cases/{case_id}/items", "write", "case_participate"),
    ("DELETE", "/api/v1/kbs/{kb}/cases/{case_id}/items/{item_kind}/{item_id}", "owner", "curate"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/cases/{case_id}/digest", "readonly", "read"),
    ("POST", "/api/v1/kbs/{kb}/cases/{case_id}/research", "write", "scribe_post"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/timeline/permissions", "readonly", "read"),
    ("POST", "/api/v1/kbs/{kb}/timeline/media", "write", "scribe_post"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/timeline", "readonly", "read"),
    ("POST", "/api/v1/kbs/{kb}/timeline", "write", "scribe_post"),
    ("POST", "/api/v1/kbs/{kb}/timeline/{post_id}/react", "write", "scribe_post"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/cases/{case_id}/synthesis", "readonly", "read"),
    ("POST", "/api/v1/kbs/{kb}/cases/{case_id}/synthesis", "write", "scribe_post"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/cases/{case_id}/guardrails", "readonly", "read"),
    ("PATCH", "/api/v1/kbs/{kb}/cases/{case_id}/guardrails", "owner", "settings"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/events/stream", "readonly", "read"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/events/inbox", "readonly", "read"),
    ("POST", "/api/v1/kbs/{kb}/events/ack", "write", "case_participate"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/webhooks", "owner", "settings"),
    ("POST", "/api/v1/kbs/{kb}/webhooks", "owner", "settings"),
    ("PATCH", "/api/v1/kbs/{kb}/webhooks/{webhook_id}", "owner", "settings"),
    ("DELETE", "/api/v1/kbs/{kb}/webhooks/{webhook_id}", "owner", "settings"),
    ("POST", "/api/v1/kbs/{kb}/webhooks/{webhook_id}/rotate-secret", "owner", "settings"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/webhooks/{webhook_id}/deliveries", "owner", "settings"),
    # ALIAS_CORRECTION_DESIGN.md Section 12.2: the cases of the alias correction for the editors of the knowledge base.
    ("GET|HEAD", "/api/v1/kbs/{kb}/alias-correction/cases", "owner", "maintain"),
    ("POST", "/api/v1/kbs/{kb}/alias-correction/cases/{case_id}/verdict", "owner", "maintain"),
    ("POST", "/api/v1/kbs/{kb}/alias-correction/actions/{action_id}/rollback", "owner", "maintain"),
    ("POST", "/api/v1/kbs/{kb}/alias-correction/actions/{action_id}/confirm", "owner", "maintain"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/document-merges/proposals", "owner", "document_merge"),
    ("POST", "/api/v1/kbs/{kb}/document-merges/proposals/{id}/verdict", "owner", "document_merge"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/document-merges", "owner", "document_merge"),
    ("POST", "/api/v1/kbs/{kb}/document-merges/{id}/split", "owner", "document_merge"),
    ("POST", "/api/v1/kbs/{kb}/document-merges/sweep", "owner", "document_merge"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/layers", "readonly", "read"),
    ("POST", "/api/v1/kbs/{kb}/layers", "owner", "curate"),
    ("PATCH", "/api/v1/kbs/{kb}/layers/{theme_number}", "owner", "curate"),
    ("DELETE", "/api/v1/kbs/{kb}/layers/{theme_number}", "owner", "curate"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/bridges", "readonly", "read"),
    ("POST", "/api/v1/kbs/{kb}/bridges", "owner", "curate"),
    ("DELETE", "/api/v1/kbs/{kb}/bridges/{bridge_id}", "owner", "curate"),
    ("GET|HEAD", "/api/v1/kbs/{kb}/bridge-suggestions", "readonly", "read"),
    ("POST", "/api/v1/kbs/{kb}/bridge-suggestions/{id}/accept", "owner", "curate"),
    ("POST", "/api/v1/kbs/{kb}/bridge-suggestions/{id}/dismiss", "owner", "curate"),
    ("POST", "/api/v1/extraction/stage", "write", "write"),
    ("GET|HEAD", "/api/v1/extraction/sources", "write", "write"),
    ("GET|HEAD", "/api/v1/extraction/sources/{document_id}", "write", "write"),
    ("POST", "/api/v1/extraction/sources/{document_id}/claim", "write", "write"),
    ("POST", "/api/v1/extraction/sources/{document_id}/renew", "write", "write"),
    ("POST", "/api/v1/extraction/sources/{document_id}/release", "write", "write"),
    ("POST", "/api/v1/extraction/sources/{document_id}/submit", "write", "write"),
    ("POST", "/api/v1/federation/publish", "write", "write"),
    ("POST", "/api/v1/federation/withdraw", "write", "write"),
    ("POST", "/api/v1/feeds/items/{item_id}/ingest", "owner", "write"),
]
STEP_UP_ROUTES = {("DELETE", "/"), ("DELETE", "/api/v1/kbs/{kb}"), ("PUT", "/api/admin/kb/{number}/moderators/{account}"), ("DELETE", "/api/admin/kb/{number}/moderators/{account}"), ("POST", "/api/admin/kb/{number}/worldview-override"), ("POST", "/scribe-federation/terminate"), ("POST", "/api/v1/kbs/{kb}/scribe-federation/terminate")}


def _mounted_keys(app) -> set[tuple[str, str]]:
    while not isinstance(app, Starlette):
        app = app.app
    keys: set[tuple[str, str]] = set()
    for route in app.routes:
        if isinstance(route, Route):
            keys.update((method, route.path) for method in route.methods or ())
        elif isinstance(route, Mount):
            keys.update((method, f"{route.path}/{{path:path}}") for method in ("GET", "HEAD"))
    return keys


def test_each_route_declares_a_capability_and_a_minimum_scope(tmp_path: Path) -> None:
    mounted = _mounted_keys(create_app(settings=_settings(tmp_path)))
    assert mounted, "no route is mounted"
    for key in sorted(mounted):
        rule = security.lookup_route_rule(*key) if "{" not in key[1] else security.ROUTE_POLICY.get(key)
        assert rule is not None, f"{key}: no route rule"
        assert rule.capability in kb_access.ROUTE_CAPABILITIES, key
        assert security.minimum_scope(rule) in ("none", "readonly", "write", "owner"), key

    declared = {
        (method, path): (security.minimum_scope(rule), rule.capability)
        for (method, path), rule in security.ROUTE_POLICY.items()
        if rule.capability != kb_access.NO_KB
    }
    expected = {(method, path): (scope, capability) for methods, path, scope, capability in KB_ROUTES for method in methods.split("|")}
    assert declared == expected
    assert {key for key, rule in security.ROUTE_POLICY.items() if rule.step_up} == STEP_UP_ROUTES


def test_route_review_of_the_old_collaborator_level() -> None:
    """Section 6.6 route review."""
    policy = security.ROUTE_POLICY
    assert not any(rule.access == "collaborator" for rule in policy.values())
    for path in ("/ingest", "/ingest-stream", "/reingest", "/reingest-stream"):
        assert (policy[("POST", path)].access, policy[("POST", path)].capability) == ("write", "write"), path
    for path in ("/regenerate", "/regenerate-stream"):
        assert (policy[("POST", path)].access, policy[("POST", path)].capability) == ("write", "maintain"), path
    for key in (("POST", "/document/presentation/generate"), ("POST", "/document/presentation/compose"), ("POST", "/document/presentation/compile"), ("PUT", "/document/presentation/adoc")):
        assert (policy[key].access, policy[key].capability) == ("owner", "maintain"), key
    # The raw file and the export moved to the address of the document; the route of each is public and decides the session itself (PERMALINK_UNIFICATION_DESIGN.md PR-D2).
    for retired in ("/document/raw", "/document/export", "/read/{doc_id}", "/graph/{entity_id}"):
        assert ("GET", retired) not in policy, retired
    for path in ("/silvercord/{token}/raw", "/silvercord/{token}/export/{format}"):
        assert (policy[("GET", path)].access, policy[("GET", path)].capability, policy[("HEAD", path)].access) == ("public", "none", "public"), path
    for path in ("/api/federation/publish", "/api/federation/withdraw", "/api/syndication/dispatch"):
        assert (policy[("POST", path)].access, policy[("POST", path)].capability) == ("write", "write"), path
    with pytest.raises(ValueError):
        security._namespaced("owner", "not-a-capability")


# --- Section 6.6: the scope ``write`` ------------------------------------------------------------------------------


def test_e2e_write_token_ingests_into_the_personal_knowledge_base_and_gets_403_for_the_decisions_of_the_person(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    with TestClient(create_app(settings=settings), base_url=PUBLIC_URL, follow_redirects=False) as client:
        owner_hdr = _bearer(settings, "owner", account_id=1)
        made = client.post("/kb", json={"label": "Cities", "knowledge_type": "real"}, headers=owner_hdr)
        assert made.status_code == 201, made.text
        shared = made.json()["knowledge_base"]
        write = _bearer(settings, "write")
        readonly = _bearer(settings, "readonly")
        assert client.get("/whoami", headers=write).json()["scope"] == "write"

        # Ingest goes to the personal knowledge base of the account of the token.
        ingested = client.post("/ingest", json={"payload": "A note about the harbor of Busan.", "extraction_mode": "provider", "renditions": []}, headers=write)
        assert ingested.status_code == 200, ingested.text
        document_id = ingested.json()["document_id"]
        conn = dbm.connect_existing(settings.db_file, readonly=True)
        try:
            row = conn.execute("SELECT d.kb_id, k.is_personal, k.account_id FROM documents d JOIN knowledge_bases k ON k.id = d.kb_id WHERE d.id=?", (document_id,)).fetchone()
        finally:
            conn.close()
        assert tuple(row) == (0, 1, 1)
        # It reads. The raw file route is at the address of the document and takes the session cookie only (404 for the bearer token of the scope).
        assert client.get("/documents", headers=write).status_code == 200
        assert client.get(f"/document/raw?id={document_id}", headers=write).status_code == 404
        # A path that pins a shared knowledge base: 403 (CT4).
        pinned = client.post(f"/kb/{shared['number']}/ingest", json={"payload": "text"}, headers=write)
        assert (pinned.status_code, pinned.json()) == (403, {"error": "kb_ingest_by_contribution"})

        # Review, curation, maintenance, settings, remove, and delete are decisions of the person: 403.
        refused = {"error": "scope_insufficient", "scope": "write", "required": "owner"}
        for method, path, body in (
            ("POST", f"/kb/{shared['number']}/document/hide", {"id": document_id, "hidden": True}),
            ("POST", f"/kb/{shared['number']}/document/pin", {"id": document_id, "pinned": True}),
            ("POST", f"/kb/{shared['number']}/entity/primary-label", {"id": "e1", "name": "x"}),
            ("POST", f"/kb/{shared['number']}/document/purge", {"id": document_id}),
            ("PATCH", f"/kb/{shared['number']}/", {"label": "x"}),
            ("DELETE", f"/kb/{shared['number']}/", None),
            ("POST", f"/kb/{shared['number']}/membership", None),
            ("PATCH", f"/kb/{shared['number']}/members/1", {"action": "ban"}),
            ("POST", "/document/hide", {"id": document_id, "hidden": True}),
            ("POST", "/document/presentation/generate", {"id": document_id}),
        ):
            response = client.request(method, path, json=body, headers=write)
            assert (response.status_code, response.json()) == (403, refused), (method, path)
        # In a shared knowledge base the scope ``write`` has no ``maintain``, also for a moderator (regeneration by hand, Section 13.1 rule 5).
        regenerate = client.post(f"/kb/{shared['number']}/regenerate", json={"doc_id": document_id}, headers=write)
        assert (regenerate.status_code, regenerate.json()) == (403, {"error": "kb_capability_required"})
        # Account and retired routes stay hidden for a smaller scope (404), as before.
        assert client.get("/account/profile", headers=write).status_code == 404

        # ``readonly`` reads and gets 403 for each write.
        assert client.get("/documents", headers=readonly).status_code == 200
        assert client.post("/ingest", json={"payload": "x"}, headers=readonly).json() == {"error": "scope_insufficient", "scope": "readonly", "required": "write"}


def test_write_scope_contributes_and_has_no_role_or_review_capability() -> None:
    """Section 6.6 table: in a shared knowledge base ``write`` has ``read``, contributions, cases, and Scribe posts, without moderation/curation/settings."""
    for membership in (("member", "active"), ("collaborator", "active"), ("moderator", "active")):
        actor = kb_access.Actor(account_id=5, scope="write", membership=membership)
        assert kb_access.shared_capabilities(actor) == {"read", "contribute_direct", "contribute_theme", "case_participate", "scribe_post", "share"}
    admin = kb_access.Actor(account_id=1, scope="write", is_admin=True)
    for capability in ("join", "review", "curate", "maintain", "document_merge", "people", "settings", "remove", "scribe_terminate", "moderators", "delete"):
        assert kb_access.decide(is_personal=False, owner_account_id=None, is_public=True, capability=capability, actor=admin) == "forbidden"
    # A non-member with ``write`` contributes to a theme, not directly (Section 6.2).
    outsider = kb_access.Actor(account_id=5, scope="write")
    assert kb_access.shared_capabilities(outsider) == {"read", "contribute_theme", "share"}


# --- Section 6.8: step-up ------------------------------------------------------------------------------------------


def test_bearer_credential_never_passes_a_step_up_route(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    with TestClient(create_app(settings=settings), base_url=PUBLIC_URL, follow_redirects=False) as client:
        owner_hdr = _bearer(settings, "owner", account_id=1)
        number = client.post("/kb", json={"label": "Cities", "knowledge_type": "real"}, headers=owner_hdr).json()["knowledge_base"]["number"]
        # The owner token of the admin has each capability, but it is a bearer credential: 403.
        for headers in (owner_hdr, _bearer(settings, "owner")):
            refused = client.request("DELETE", f"/kb/{number}/?apply=true", headers=headers)
            assert (refused.status_code, refused.json()) == (403, {"error": "step_up_requires_session"})
        # A session without a recent sign-in: 401 with the place to sign in again.
        conn = dbm.connect_existing(settings.db_file)
        try:
            old = accounts_store.create_account_session(conn, account_id=1, scope="owner", now=time.time() - 3600)
        finally:
            conn.close()
        client.cookies.clear()
        stale = client.request("DELETE", f"/kb/{number}/?apply=true", headers={"Cookie": f"claire_session={old}", "Origin": PUBLIC_URL})
        client.cookies.clear()
        assert (stale.status_code, stale.json()) == (401, {"error": "reauth_required", "reauth": "/api/auth/reauth"})
        assert [kb["number"] for kb in kb_list(client, headers=owner_hdr) if not kb["is_personal"]] == [number]
        # A session with a recent sign-in passes.
        # PRINCIPLES D3: without ``apply=true`` the answer is the plan only.
        plan = step_up_request(client, settings, "DELETE", f"/kb/{number}/")
        assert (plan.status_code, plan.json()["applied"], plan.json()["would_delete"]["members"]) == (200, False, 1)
        assert [kb["number"] for kb in kb_list(client, headers=owner_hdr) if not kb["is_personal"]] == [number]
        assert step_up_request(client, settings, "DELETE", f"/kb/{number}/?apply=true").json()["applied"] is True
        assert [kb for kb in kb_list(client, headers=owner_hdr) if not kb["is_personal"]] == []


# --- Section 6.7: no IdP claim gives a right -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_idp_group_claim_changes_no_right() -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = _rsa_to_jwk(key.public_key(), kid="k1")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/.well-known/openid-configuration":
            return httpx.Response(200, json={"issuer": "https://idp.example.com", "authorization_endpoint": "https://idp.example.com/auth", "token_endpoint": "https://idp.example.com/token", "jwks_uri": "https://idp.example.com/jwks"})
        if request.url.path == "/jwks":
            return httpx.Response(200, json={"keys": [jwk]})
        return httpx.Response(404)

    provider = IdpProviderMeta(id="idp", type="oidc", display_name="IdP", client_id="app", issuer="https://idp.example.com")
    client = OidcClient(provider=provider, client_secret="secret", http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    now = time.time()
    claims = {
        "iss": "https://idp.example.com", "sub": "user-1", "aud": "app", "exp": now + 300, "iat": now - 10, "nonce": "n1",
        "email": "user@example.com", "email_verified": True, "name": "User One",
        # Claims that an IdP administrator controls. None of them is a right in Claire.
        "groups": ["claire-admins", "kb-moderators"], "roles": ["admin", "moderator"], "role": "admin", "scope": "owner", "is_admin": True, "tenant": "ops",
    }
    identity = await client.verify_id_token(_make_jwt(claims, key, alg="RS256", kid="k1"), expected_nonce="n1")
    # The identity has the subject, the profile, and two facts of the IdP session (`sid`, `auth_time`). No such field carries a group, a role, or a scope into Claire.
    assert {f.name for f in dataclasses.fields(ExternalIdentity)} == {"iss", "sub", "email", "email_verified", "display_name", "sid", "auth_time", "claims"}
    profile = dataclasses.asdict(identity)
    assert profile.pop("claims") == claims
    assert profile == {"iss": "https://idp.example.com", "sub": "user-1", "email": "user@example.com", "email_verified": True, "display_name": "User One", "sid": None, "auth_time": None}
    # `claims` holds the verified ID token claims for one reader only: the claim filter of the trusted signup (external IdP completion design XA4) decides if a person can make a member account at the first sign-in. It gives no role, scope, or right to an active account, and no other code reads `claims`.
    source_root = Path(__file__).resolve().parents[1] / "src" / "claire"
    readers = [
        f"{path.relative_to(source_root)}: {line.strip()}"
        for path in sorted(source_root.rglob("*.py"))
        if path.name != "oidc.py"
        for line in path.read_text(encoding="utf-8").splitlines()
        if re.search(r"\.claims\b", line) and not re.search(r"\b(?:body|req)\.claims\b", line)
    ]
    assert len(readers) == 1 and readers[0].startswith("api/accounts_routes/idp.py:"), readers
    assert "signup_claim_matches(provider, identity.claims)" in readers[0], readers


# --- Sections 6.6 rule 2 and 11.3: migration of the credential stores -----------------------------------------------


def test_collaborator_sessions_end_and_the_collaborator_column_goes(tmp_path: Path) -> None:
    db_file = tmp_path / "claire.db"
    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
        # The state before this version: sessions from ``/webco`` and the column for the collaborator access.
        conn.execute("ALTER TABLE knowledge_bases ADD COLUMN is_collaborator_accessible INTEGER DEFAULT 1")
        now = time.time()
        for scope in ("owner", "collaborator", "readonly"):
            conn.execute("INSERT INTO auth_sessions (nonce, session_token, approved, created_at, expires_at, scope, account_id) VALUES (?, ?, 1, ?, ?, ?, 1)", (f"n-{scope}", f"{scope[0]}" * 43, now, now + 3600, scope))
        conn.commit()
        dbm.init_db(conn)
        conn.commit()
        assert [r[0] for r in conn.execute("SELECT scope FROM auth_sessions ORDER BY scope")] == ["owner", "readonly"]
        assert "is_collaborator_accessible" not in {r[1] for r in conn.execute("PRAGMA table_info(knowledge_bases)")}
        # A second start changes nothing.
        dbm.init_db(conn)
        assert conn.execute("SELECT COUNT(*) FROM auth_sessions").fetchone()[0] == 2
        # No code makes a session with the old scope.
        with pytest.raises(ValueError):
            accounts_store.create_account_session(conn, account_id=1, scope="collaborator")
        assert accounts_store.validate_session_binding(conn, "c" * 43) is None
    finally:
        conn.close()


def test_environment_collaborator_token_is_not_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_token = "collab-" + ("c" * 32)
    monkeypatch.setenv("CLAIRE_COLLABORATOR_TOKEN", env_token)
    settings = _settings(tmp_path)
    assert not hasattr(settings, "collaborator_token")
    with TestClient(create_app(settings=settings), base_url=PUBLIC_URL) as client:
        headers = {"Authorization": f"Bearer {env_token}"}
        assert client.get("/whoami", headers=headers).status_code == 404
        assert client.post("/ingest", json={"payload": "x"}, headers=headers).status_code == 404


# --- Section 7: collections and old links ---------------------------------------------------------------------------


def test_kb_and_themes_collections_in_single_mode(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    with TestClient(create_app(settings=settings), base_url=PUBLIC_URL, follow_redirects=False) as client:
        owner_hdr = _bearer(settings, "owner", account_id=1)
        real = client.post("/kb", json={"label": "Cities", "knowledge_type": "real"}, headers=owner_hdr).json()["knowledge_base"]
        fiction = client.post("/kb", json={"label": "Middle-earth", "knowledge_type": "fictional"}, headers=owner_hdr).json()["knowledge_base"]

        # /kb: the shared knowledge bases, newest first, for each reader.
        anonymous = client.get("/kb").json()
        assert (anonymous["type"], anonymous["totalItems"], anonymous["personal_kb"]) == ("OrderedCollection", 2, None)
        assert [kb["number"] for kb in anonymous["knowledge_bases"]] == [fiction["number"], real["number"]]
        assert all("role" not in kb and "reembed_required" not in kb for kb in anonymous["knowledge_bases"])
        assert anonymous["knowledge_bases"][0]["url"] == f"{PUBLIC_URL}/kb/{fiction['number']}/"
        # The founder sees its role and the settings view; ``personal_kb`` is the personal knowledge base of the requester.
        owner = client.get("/kb", headers=owner_hdr).json()
        assert {kb["role"] for kb in owner["knowledge_bases"]} == {"moderator"} and all("reembed_required" in kb for kb in owner["knowledge_bases"])
        assert (owner["personal_kb"]["id"], owner["personal_kb"]["is_personal"]) == (0, True)

        # ?type selects one knowledge type; ?joined=true selects the memberships of the requester.
        assert [kb["number"] for kb in client.get("/kb?knowledge_type=real").json()["knowledge_bases"]] == [real["number"]]
        assert [kb["number"] for kb in client.get("/kb?knowledge_type=fictional").json()["knowledge_bases"]] == [fiction["number"]]
        assert client.get("/kb?joined=true").json()["knowledge_bases"] == []
        assert len(client.get("/kb?joined=true", headers=owner_hdr).json()["knowledge_bases"]) == 2
        for bad in ("/kb?knowledge_type=other", "/kb?joined=yes", "/themes?knowledge_type=other"):
            assert client.get(bad).status_code == 400, bad
        # Pages of the collection.
        page = client.get("/kb?page=true&limit=1").json()
        assert (page["type"], [kb["number"] for kb in page["orderedItems"]]) == ("OrderedCollectionPage", [fiction["number"]])

        # /themes: the collection of themes (the themes of Section 8, not knowledge bases).
        assert client.get("/themes").json()["themes"] == []
        conn = dbm.connect(settings.db_file)
        try:
            theme = themes_store.create_theme(conn, label="Geography", knowledge_type="real")
            themes_store.add_theme_member(conn, theme_id=theme["id"], kb_id=real["id"], source="computed")
            conn.commit()
        finally:
            conn.close()
        listed = client.get("/themes").json()
        assert listed["totalItems"] == 1
        item = listed["themes"][0]
        assert (item["label"], item["knowledge_type"], item["knowledge_bases"], item["url"]) == ("Geography", "real", 1, f"{PUBLIC_URL}/themes/{item['number']}")
        assert client.get("/themes?knowledge_type=fictional").json()["themes"] == []

        # Retired /themes/{kb_num}/... links return 404.
        assert client.get(f"/themes/{real['number']}/documents?x=1").status_code == 404
        # A pinned knowledge base has no collection.
        assert client.get(f"/kb/{real['number']}/kb").status_code == 404


def _network_world(tmp_path: Path) -> tuple[Settings, dict[str, int]]:
    settings = _settings(tmp_path)
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        now = time.time()
        for account_id, username, role, public in ((1, "admin", "admin", 1), (2, "alice", "member", 1), (3, "bob", "member", 1), (4, "carol", "member", 0)):
            conn.execute(
                "INSERT INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, updated_at) VALUES (?, ?, ?, ?, 'active', ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET username=excluded.username, role=excluded.role, status=excluded.status, profile_public=excluded.profile_public",
                (account_id, (1 << 57) + account_id, username, role, username, public, now, now),
            )
        accounts_store.AccountStore(conn).set_setting("mode", "network", updated_by=1)
        conn.commit()
    finally:
        conn.close()
    manager = KnowledgeBaseManager(settings)
    for account_id, label in ((2, "Alice home"), (3, "Bob home")):
        manager.define_kb(label, account_id=account_id, is_personal=True, is_public=account_id == 2)
    ids_ = {
        "cities": manager.define_kb("Cities", account_id=2, knowledge_type="real").id,
        "rivers": manager.define_kb("Rivers", account_id=3, knowledge_type="real").id,
    }
    conn = dbm.connect(settings.db_file)
    try:
        kb_collab.add_membership(conn, kb_id=ids_["rivers"], account_id=2, role="member", state="active")
        kb_collab.add_membership(conn, kb_id=ids_["cities"], account_id=3, role="member", state="pending")
        conn.commit()
    finally:
        conn.close()
    return settings, ids_


def test_account_kb_collection_and_old_account_themes_link_in_network_mode(tmp_path: Path) -> None:
    settings, _ids = _network_world(tmp_path)
    with TestClient(create_app(settings=settings), base_url=PUBLIC_URL, follow_redirects=False) as client:
        alice = _bearer(settings, "readonly", account_id=2)
        bob = _bearer(settings, "owner", account_id=3)
        # /@{u}/kb: the shared knowledge bases where ``u`` is an active member, with the role of ``u`` (CT9).
        for headers in ({}, alice, bob):
            data = client.get("/@alice/kb", headers={**headers, "Accept": "application/json"}).json()
            assert sorted((kb["label"], kb["role"]) for kb in data["knowledge_bases"]) == [("Cities", "moderator"), ("Rivers", "member")]
            assert data["id"] == f"{PUBLIC_URL}/@alice/kb"
            # The personal knowledge base of alice is public: each reader gets it.
            assert data["personal_kb"]["label"] == "Default knowledge base"  # interface text (2026-12-04)
        # A pending membership is not in the collection. The private personal knowledge base of bob only goes to bob.
        visitor = client.get("/@bob/kb", headers={**alice, "Accept": "application/json"}).json()
        assert ([kb["label"] for kb in visitor["knowledge_bases"]], visitor["personal_kb"]) == (["Rivers"], None)
        own = client.get("/@bob/kb", headers={**bob, "Accept": "application/json"}).json()
        assert own["personal_kb"]["label"] == "Default knowledge base"
        # /kb?joined=true at the root: the memberships of the requester.
        assert [kb["label"] for kb in client.get("/kb?joined=true", headers=bob).json()["knowledge_bases"]] == ["Rivers"]
        assert len(client.get("/kb", headers=bob).json()["knowledge_bases"]) == 2
        # Decision GD8: an active account with a USERNAME opens its namespace collection regardless of ``profile_public``.
        carol_kb = client.get("/@carol/kb", headers={**bob, "Accept": "application/json"})
        assert carol_kb.status_code == 200
        assert carol_kb.json()["knowledge_bases"] == [] and carol_kb.json()["personal_kb"] is None
        # Retired /@{u}/themes link returns 404.
        assert client.get("/@alice/themes?page=true", headers=bob).status_code == 404
        # /themes at the root is the collection of themes, also for an anonymous reader.
        assert client.get("/themes").json()["type"] == "OrderedCollection"
