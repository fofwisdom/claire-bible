"""Integration and E2E tests for `API-3` `/api/v1/*` endpoints via Starlette + `wrap_web_app`."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from claire.api import security
from claire.api.accounts_routes import prepare_auth_db, prepare_client_db
from claire.api.v1 import V1_ROUTE_SPECS, build_v1_routes, generate_v1_openapi_json, generate_v1_openapi_spec, generate_v1_openapi_yaml
from claire.api.v1.errors import v1_exception_handlers
from claire.core import ids
from claire.core.config import Settings
from claire.extract.provider import get_provider
from claire.ingest.pipeline import IngestReport
from claire.ontology.base import Document
from claire.store import accounts as accounts_store, client_db, db as dbm, feeds as feeds_store, permalinks
from claire.store.knowledge_base import KnowledgeBaseManager
from tests.auth_helpers import issue_oauth_token, issue_session_token


class _FakeIngestService:
    def __init__(self, settings: Settings) -> None:
        self.s = settings
        self.provider = get_provider(settings)
        self.provider_context = None
        self.provider_error = None
        self.ingest_calls: list[tuple[str, dict[str, Any]]] = []

    def ingest(self, payload: str, **kwargs: Any) -> IngestReport:
        self.ingest_calls.append((payload, dict(kwargs)))
        mode = kwargs.get("extraction_mode", "provider")
        return IngestReport(
            document_id="doc_feed_ingest1",
            title=f"Feed: {payload[:32]}",
            source_type="feed",
            summary="Feed summary",
            entities_created=1,
            staged=(mode == "client"),
            extraction_status="pending" if mode == "client" else "extracted",
            raw_chars=len(payload),
        )


class _FakeServicePool:
    def __init__(self, svc: _FakeIngestService) -> None:
        self._svc = svc
        self.shared_provider = svc.provider

    def get_service(self, _kb_id: int, *, acting_account_id: int | None = None) -> _FakeIngestService:
        del acting_account_id
        return self._svc


@dataclass
class _ExtWorld:
    client: TestClient
    settings: Settings
    fake_svc: _FakeIngestService
    admin_session: str
    alice_session: str
    alice_stale_session: str
    bob_session: str
    alice_oauth_write: str
    alice_oauth_readonly: str
    bob_oauth_write: str
    alice_public_id: str
    bob_public_id: str
    alice_personal_number: str
    bob_personal_number: str
    shared_public_number: str
    alice_doc_id: str
    bob_doc_id: str
    feed_item_id: int


def _make_settings(tmp_path: Path) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        _env_file=None,
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN="http://127.0.0.1:8765",
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PLUGINS_DIR=str(plugins_dir),
        CLAIRE_CORS_ALLOWED_ORIGINS="",
        CLAIRE_DATA_LIFECYCLE="purgeable",
        CLAIRE_PROVIDER="mock",
    )


@pytest.fixture()
def ext_world(tmp_path: Path) -> Iterator[_ExtWorld]:
    s = _make_settings(tmp_path)

    conn = dbm.connect(s.db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()
    prepare_auth_db(s.data_dir)
    prepare_client_db(s.db_file)

    mgr = KnowledgeBaseManager(s)
    conn = dbm.connect_existing(s.db_file)
    try:
        acct_store = accounts_store.AccountStore(conn)
        acct_store.complete_setup(1, username="adminuser", display_name="Admin")
        admin = acct_store.admin()
        alice = acct_store.create_member(username="alice", display_name="Alice")
        bob = acct_store.create_member(username="bob", display_name="Bob")
        acct_store.set_setting("mode", "network", updated_by=admin.id)

        admin_id = admin.id
        alice_id = alice.id
        bob_id = bob.id

        alice_kb = mgr.define_kb("Alice Personal", is_personal=True, is_public=True, account_id=alice.id)
        bob_kb = mgr.define_kb("Bob Personal", is_personal=True, is_public=False, account_id=bob.id)
        shared_kb = mgr.define_kb("Shared Collab", description="Shared", knowledge_type="real", is_public=True, account_id=alice.id)

        alice_doc = "doc_aaaaaaaaaaaa"
        bob_doc = "doc_bbbbbbbbbbbb"
        for did, title, kb_id in (
            (alice_doc, "Alice Public Article", alice_kb.id),
            (bob_doc, "Bob Private Article", bob_kb.id),
        ):
            dbm.insert_document(
                conn,
                Document(
                    id=did,
                    title=title,
                    url=f"https://example.test/{did}",
                    canonical_url=f"https://example.test/{did}",
                    source_type="web",
                    raw_text=f"Source content for {title}.",
                    fetched_at=150.0,
                ),
                kb_id=kb_id,
            )
            dbm.set_document_detail(conn, did, f"= {title}\n\nPublished body text.", format="adoc", html=f"<p>{title}</p>", kb_id=kb_id)
            dbm.log_extraction(
                conn,
                document_id=did,
                provider="mock",
                model="mock",
                prompt_version="v1",
                raw_response=json.dumps({"summary": f"Summary of {title}", "key_claims": [], "entities": [{"name": title, "type": "Concept", "worldview": "real", "aliases": [], "observations": [f"{title} is a test page."]}], "relations": []}),
                kb_id=kb_id,
            )
            permalinks.ensure_document(conn, did, kb_id)
        conn.commit()
    finally:
        conn.close()

    cconn = client_db.connect_client_existing(client_db.client_db_path(s.db_file))
    try:
        feed, _ = feeds_store.add_feed(cconn, alice.id, "https://example.test/feed.xml", title="Example Feed", folder="Tech", now=100.0)
        cconn.execute(
            "INSERT INTO feed_items (account_id, feed_id, item_key, url, title, summary, fetched_at, unread, starred) VALUES (?, ?, ?, ?, ?, ?, ?, 1, 0)",
            (alice.id, int(feed["id"]), "guid-1", "https://example.test/post-1", "Feed Post 1", "Summary 1", 101.0),
        )
        feed_item_id = int(cconn.execute("SELECT last_insert_rowid()").fetchone()[0])
        cconn.commit()
    finally:
        cconn.close()

    admin_session = issue_session_token(s, account_id=admin_id, scope="owner")
    alice_session = issue_session_token(s, account_id=alice_id, scope="owner")
    alice_stale_session = issue_session_token(s, account_id=alice_id, scope="owner", authenticated_ago=3600.0)
    bob_session = issue_session_token(s, account_id=bob_id, scope="owner")
    alice_oauth_write = issue_oauth_token(s, account_id=alice_id, scope="write", client_id="agent-client-1")
    alice_oauth_readonly = issue_oauth_token(s, account_id=alice_id, scope="readonly", client_id="reader-client-1")
    bob_oauth_write = issue_oauth_token(s, account_id=bob_id, scope="write", client_id="agent-client-2")

    from claire.api import oauth

    fake_svc = _FakeIngestService(s)
    fake_pool = _FakeServicePool(fake_svc)
    v1_routes = build_v1_routes(s, service=fake_svc, theme_manager=mgr, service_pool=fake_pool)
    grant_routes = [route for route in oauth.build_oauth_routes() if route.path == "/api/v1/me/oauth/grants"]
    inner = Starlette(routes=[*v1_routes, *grant_routes], exception_handlers=v1_exception_handlers())
    inner.state.runtime_config = security.WebRuntimeConfig.from_settings(s)
    wrapped = security.wrap_web_app(inner, s, theme_manager=mgr)
    client = TestClient(wrapped, base_url="http://127.0.0.1:8765")
    yield _ExtWorld(
        client=client,
        settings=s,
        fake_svc=fake_svc,
        admin_session=admin_session,
        alice_session=alice_session,
        alice_stale_session=alice_stale_session,
        bob_session=bob_session,
        alice_oauth_write=alice_oauth_write,
        alice_oauth_readonly=alice_oauth_readonly,
        bob_oauth_write=bob_oauth_write,
        alice_public_id=ids.format_public_id(alice.public_id),
        bob_public_id=ids.format_public_id(bob.public_id),
        alice_personal_number=ids.format_public_id(int(alice_kb.number or 0)),
        bob_personal_number=ids.format_public_id(int(bob_kb.number or 0)),
        shared_public_number=ids.format_public_id(int(shared_kb.number or 0)),
        alice_doc_id=alice_doc,
        bob_doc_id=bob_doc,
        feed_item_id=feed_item_id,
    )


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _cookie(token: str) -> dict[str, str]:
    return {"Cookie": f"claire_session={token}", "Origin": "http://127.0.0.1:8765"}


def test_shared_kb_collaboration_members_contributions_and_step_up(ext_world: _ExtWorld) -> None:
    kb = ext_world.shared_public_number

    # Collaboration routes reject personal KBs with 404.
    r_pers = ext_world.client.get("/api/v1/kbs/personal/contributions", headers=_bearer(ext_world.alice_oauth_readonly))
    assert r_pers.status_code == 404

    # Bob requests to join (approval policy -> 201 pending).
    r_join = ext_world.client.post(f"/api/v1/kbs/{kb}/members", headers=_cookie(ext_world.bob_session))
    assert r_join.status_code == 201
    assert r_join.json()["membership"]["state"] == "pending"

    # Bob cannot contribute yet while pending (403).
    ext_world.client.cookies.clear()
    r_denied_contrib = ext_world.client.post(
        f"/api/v1/kbs/{kb}/contributions",
        json={"document_id": ext_world.bob_doc_id},
        headers=_bearer(ext_world.bob_oauth_write),
    )
    assert r_denied_contrib.status_code == 403

    # Alice (moderator) approves Bob's membership.
    r_approve = ext_world.client.patch(
        f"/api/v1/kbs/{kb}/members/{ext_world.bob_public_id}",
        json={"action": "approve"},
        headers=_cookie(ext_world.alice_session),
    )
    assert r_approve.status_code == 200
    assert r_approve.json()["member"]["state"] == "active"

    # Role change requires recent session sign-in (step-up). Stale session fails with 401 reauth_required.
    ext_world.client.cookies.clear()
    r_stale = ext_world.client.patch(
        f"/api/v1/kbs/{kb}/members/{ext_world.bob_public_id}",
        json={"role": "collaborator"},
        headers=_cookie(ext_world.alice_stale_session),
    )
    assert r_stale.status_code == 401
    assert r_stale.json()["error"]["code"] == "reauth_required"

    # Fresh session succeeds in promoting Bob to collaborator.
    ext_world.client.cookies.clear()
    r_promote = ext_world.client.patch(
        f"/api/v1/kbs/{kb}/members/{ext_world.bob_public_id}",
        json={"role": "collaborator", "reason": "trusted_editor"},
        headers=_cookie(ext_world.alice_session),
    )
    assert r_promote.status_code == 200
    assert r_promote.json()["member"]["role"] == "collaborator"

    # Alice lists members (moderator sees full list with pagination).
    r_members = ext_world.client.get(f"/api/v1/kbs/{kb}/members?limit=1", headers=_cookie(ext_world.alice_session))
    assert r_members.status_code == 200
    assert r_members.json()["total"] == 2
    assert r_members.json()["next_cursor"] is not None

    # Bob contributes his personal document using OAuth 2.1 write scope.
    ext_world.client.cookies.clear()
    r_contrib = ext_world.client.post(
        f"/api/v1/kbs/{kb}/contributions",
        json={"document_id": ext_world.bob_doc_id},
        headers=_bearer(ext_world.bob_oauth_write),
    )
    assert r_contrib.status_code == 201
    c_num = r_contrib.json()["contribution"]["number"]

    # List contributions.
    r_list_c = ext_world.client.get(f"/api/v1/kbs/{kb}/contributions", headers=_bearer(ext_world.alice_oauth_readonly))
    assert r_list_c.status_code == 200
    assert r_list_c.json()["total"] >= 1

    # Moderator hides then removes contribution; last moderator cannot leave (409).
    r_hide = ext_world.client.patch(
        f"/api/v1/kbs/{kb}/contributions/{c_num}",
        json={"action": "hide"},
        headers=_cookie(ext_world.alice_session),
    )
    assert r_hide.status_code == 200
    assert r_hide.json()["contribution"]["state"] == "hidden"

    r_remove = ext_world.client.post(
        f"/api/v1/kbs/{kb}/contributions/{c_num}/remove",
        json={"reason": "off_subject"},
        headers=_cookie(ext_world.alice_session),
    )
    assert r_remove.status_code == 200
    assert r_remove.json()["removed"] is True

    r_mod_leave = ext_world.client.delete(f"/api/v1/kbs/{kb}/members", headers=_cookie(ext_world.alice_session))
    assert r_mod_leave.status_code == 409
    assert r_mod_leave.json()["error"]["code"] == "last_moderator"

    # Bob leaves cleanly.
    ext_world.client.cookies.clear()
    r_bob_leave = ext_world.client.delete(f"/api/v1/kbs/{kb}/members", headers=_cookie(ext_world.bob_session))
    assert r_bob_leave.status_code == 200
    assert r_bob_leave.json()["left"] is True


def test_client_extraction_ct4_isolation_and_lifecycle(ext_world: _ExtWorld) -> None:
    # Public spec requires no credentials.
    r_spec = ext_world.client.get("/api/v1/extraction/spec")
    assert r_spec.status_code == 200
    assert r_spec.json()["schema_version"] == "agent-extract-v4"

    # Readonly token cannot access write-only extraction stage (403 scope_insufficient via ROUTE_POLICY).
    r_ro = ext_world.client.post(
        "/api/v1/extraction/stage",
        json={"url_or_text": "Note for staging"},
        headers=_bearer(ext_world.alice_oauth_readonly),
    )
    assert r_ro.status_code == 403

    # CT4: attempting to stage into a shared KB is rejected with 403 kb_ingest_by_contribution.
    r_foreign_shared = ext_world.client.post(
        f"/api/v1/extraction/stage?kb={ext_world.shared_public_number}",
        json={"url_or_text": "Should fail"},
        headers=_bearer(ext_world.alice_oauth_write),
    )
    assert r_foreign_shared.status_code == 403
    assert r_foreign_shared.json()["error"]["code"] == "kb_ingest_by_contribution"

    # CT4: attempting to stage into Bob's personal KB is hidden as 404.
    r_foreign_pers = ext_world.client.post(
        f"/api/v1/extraction/stage?kb={ext_world.bob_personal_number}",
        json={"url_or_text": "Should fail"},
        headers=_bearer(ext_world.alice_oauth_write),
    )
    assert r_foreign_pers.status_code == 404

    # Stage text in Alice's personal KB.
    r_stage = ext_world.client.post(
        "/api/v1/extraction/stage",
        json={"url_or_text": "Kubernetes uses etcd for cluster state storage.", "title": "K8s Storage"},
        headers=_bearer(ext_world.alice_oauth_write),
    )
    assert r_stage.status_code == 200
    staged_doc = r_stage.json()["document_id"]
    content_hash = r_stage.json()["content_hash"]

    # List staged sources.
    r_list = ext_world.client.get("/api/v1/extraction/sources?status=pending", headers=_bearer(ext_world.alice_oauth_write))
    assert r_list.status_code == 200
    assert any(item["document_id"] == staged_doc for item in r_list.json()["items"])

    # Claim, renew, read nonce-framed content, dry-run submit, and commit submit.
    r_claim = ext_world.client.post(
        f"/api/v1/extraction/sources/{staged_doc}/claim",
        json={"client_id": "agent-1", "lease_seconds": 120},
        headers=_bearer(ext_world.alice_oauth_write),
    )
    assert r_claim.status_code == 200
    claim_token = r_claim.json()["claim_token"]

    r_renew = ext_world.client.post(
        f"/api/v1/extraction/sources/{staged_doc}/renew",
        json={"claim_token": claim_token, "lease_seconds": 240},
        headers=_bearer(ext_world.alice_oauth_write),
    )
    assert r_renew.status_code == 200

    r_src = ext_world.client.get(
        f"/api/v1/extraction/sources/{staged_doc}?claim_token={claim_token}",
        headers=_bearer(ext_world.alice_oauth_write),
    )
    assert r_src.status_code == 200
    assert "<untrusted_source_document" in r_src.json()["framed_content"]

    extraction_payload = {
        "schema_version": "agent-extract-v4",
        "summary": "Kubernetes stores cluster state in etcd.",
        "detail": "= K8s Storage\n\nKubernetes uses etcd for distributed state.",
        "entities": [
            {"name": "Kubernetes", "type": "Tool", "worldview": "real", "aliases": ["K8s"], "observations": ["Container orchestrator"]},
            {"name": "etcd", "type": "Tool", "worldview": "real", "aliases": [], "observations": ["Distributed key-value store"]},
        ],
        "relations": [{"source": "Kubernetes", "target": "etcd", "type": "uses", "worldview": "real"}],
        "model": "gemini-3.8-flash",
    }
    r_dry = ext_world.client.post(
        f"/api/v1/extraction/sources/{staged_doc}/submit",
        json={"claim_token": claim_token, "expected_content_hash": content_hash, "dry_run": True, "payload": extraction_payload},
        headers=_bearer(ext_world.alice_oauth_write),
    )
    assert r_dry.status_code == 200
    assert r_dry.json()["dry_run"] is True
    assert r_dry.json()["warnings"] == []
    # Each warning is an object, the same object as in MCP `extract_submit` and the legacy route (not a text form of the object).
    r_dry_no_model = ext_world.client.post(
        f"/api/v1/extraction/sources/{staged_doc}/submit",
        json={"claim_token": claim_token, "expected_content_hash": content_hash, "dry_run": True, "payload": {k: v for k, v in extraction_payload.items() if k != "model"}},
        headers=_bearer(ext_world.alice_oauth_write),
    )
    assert r_dry_no_model.status_code == 200, r_dry_no_model.text
    [warning] = r_dry_no_model.json()["warnings"]
    assert (warning["field"], warning["code"]) == ("model", "model_missing") and set(warning) == {"field", "code", "message"} and warning["message"]

    r_commit = ext_world.client.post(
        f"/api/v1/extraction/sources/{staged_doc}/submit",
        json={"claim_token": claim_token, "expected_content_hash": content_hash, "dry_run": False, "payload": extraction_payload},
        headers=_bearer(ext_world.alice_oauth_write),
    )
    assert r_commit.status_code == 200
    assert r_commit.json()["committed"] is True
    assert r_commit.json()["extraction_origin"] == "agent_client"
    # An extraction result has no `notices` (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 11).
    assert "notices" not in r_commit.json()


def test_federation_and_feeds_endpoints(ext_world: _ExtWorld) -> None:
    # Federation status requires owner scope.
    r_write_status = ext_world.client.get("/api/v1/federation/status", headers=_bearer(ext_world.alice_oauth_write))
    assert r_write_status.status_code == 404

    r_status = ext_world.client.get("/api/v1/federation/status", headers=_cookie(ext_world.alice_session))
    assert r_status.status_code == 200
    assert r_status.json()["handle"] == "@alice@127.0.0.1:8765"
    assert r_status.json()["is_actor"] is True

    # Publish personal public KB document, withdraw it (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV7: the object stays), and publish it again: the same object.
    ext_world.client.cookies.clear()
    r_pub = ext_world.client.post(
        "/api/v1/federation/publish",
        json={"kb": "personal", "document_id": ext_world.alice_doc_id},
        headers=_bearer(ext_world.alice_oauth_write),
    )
    assert r_pub.status_code == 202
    obj_id = r_pub.json()["object"]["id"]

    r_withdraw = ext_world.client.post(
        "/api/v1/federation/withdraw",
        json={"object_id": obj_id},
        headers=_bearer(ext_world.alice_oauth_write),
    )
    assert r_withdraw.status_code == 202
    assert r_withdraw.json() == {"withdrawn": True, "object_id": obj_id, "task": {"id": r_withdraw.json()["task"]["id"], "kind": "update"}}
    # An object that is withdrawn gives the same answer as no object, and the old route does not exist.
    for path in ("/api/v1/federation/withdraw", "/api/v1/federation/retract"):
        assert ext_world.client.post(path, json={"object_id": obj_id}, headers=_bearer(ext_world.alice_oauth_write)).status_code == 404, path
    r_again = ext_world.client.post(
        "/api/v1/federation/publish",
        json={"kb": "personal", "document_id": ext_world.alice_doc_id},
        headers=_bearer(ext_world.alice_oauth_write),
    )
    assert r_again.status_code == 202
    assert (r_again.json()["object"]["id"], r_again.json()["created"], r_again.json()["task"]["kind"]) == (obj_id, False, "update")

    # Feeds CRUD, items list/patch, and feed item ingest.
    r_feeds = ext_world.client.get("/api/v1/feeds", headers=_cookie(ext_world.alice_session))
    assert r_feeds.status_code == 200
    assert r_feeds.json()["total"] == 1

    r_add_feed = ext_world.client.post(
        "/api/v1/feeds",
        json={"url": "https://example.test/rss.xml", "title": "Second Feed", "folder": "News"},
        headers=_cookie(ext_world.alice_session),
    )
    assert r_add_feed.status_code == 201
    new_feed_id = r_add_feed.json()["feed"]["id"]

    r_items = ext_world.client.get("/api/v1/feeds/items?unread=true", headers=_cookie(ext_world.alice_session))
    assert r_items.status_code == 200
    assert len(r_items.json()["items"]) == 1

    r_mark = ext_world.client.patch(
        "/api/v1/feeds/items",
        json={"item_ids": [ext_world.feed_item_id], "starred": True},
        headers=_cookie(ext_world.alice_session),
    )
    assert r_mark.status_code == 200
    assert r_mark.json()["changed"] == 1

    # Ingest feed item with extraction_mode="client".
    r_ingest = ext_world.client.post(
        f"/api/v1/feeds/items/{ext_world.feed_item_id}/ingest",
        json={"extraction_mode": "client"},
        headers=_cookie(ext_world.alice_session),
    )
    assert r_ingest.status_code == 200
    assert r_ingest.json()["report"]["staged"] is True
    assert r_ingest.json()["linked"]["document_id"] == "doc_feed_ingest1"

    r_del_feed = ext_world.client.delete(
        f"/api/v1/feeds?feed_id={new_feed_id}",
        headers=_cookie(ext_world.alice_session),
    )
    assert r_del_feed.status_code == 200
    assert r_del_feed.json()["removed"] is True


def test_oauth_grants_support_bundles_and_full_openapi_parity(ext_world: _ExtWorld) -> None:
    # Account support bundles: Alice can manage account bundles, gets 404 for server bundles.
    r_srv_forbidden = ext_world.client.post(
        "/api/v1/support/bundles",
        json={"scope": "server", "days": 1},
        headers=_cookie(ext_world.alice_session),
    )
    assert r_srv_forbidden.status_code == 404

    r_acct_bundle = ext_world.client.post(
        "/api/v1/support/bundles",
        json={"scope": "account", "days": 1},
        headers=_cookie(ext_world.alice_session),
    )
    assert r_acct_bundle.status_code == 201
    acct_bid = r_acct_bundle.json()["bundle"]["bundle_id"]

    r_list_bundles = ext_world.client.get("/api/v1/support/bundles", headers=_cookie(ext_world.alice_session))
    assert r_list_bundles.status_code == 200
    assert r_list_bundles.json()["scopes"] == ["account"]
    assert r_list_bundles.json()["max_days"] == 30
    assert any(b["bundle_id"] == acct_bid for b in r_list_bundles.json()["items"])

    r_del_bundle = ext_world.client.delete(
        f"/api/v1/support/bundles/{acct_bid}",
        headers=_cookie(ext_world.alice_session),
    )
    assert r_del_bundle.status_code == 200
    assert r_del_bundle.json()["deleted"] is True

    # Admin can create and delete a server-scope support bundle, and sees server scope first.
    ext_world.client.cookies.clear()
    r_admin_list = ext_world.client.get("/api/v1/support/bundles", headers=_cookie(ext_world.admin_session))
    assert r_admin_list.status_code == 200
    assert r_admin_list.json()["scopes"] == ["server", "account"]
    assert r_admin_list.json()["max_days"] == 30
    r_srv_bundle = ext_world.client.post(
        "/api/v1/support/bundles",
        json={"scope": "server", "days": 7},
        headers=_cookie(ext_world.admin_session),
    )
    assert r_srv_bundle.status_code == 201
    assert r_srv_bundle.json()["bundle"]["days_covered"] == 7
    srv_bid = r_srv_bundle.json()["bundle"]["bundle_id"]
    assert ext_world.client.delete(f"/api/v1/support/bundles/{srv_bid}", headers=_cookie(ext_world.admin_session)).status_code == 200

    # Built-in OAuth grants route lists Alice's grants and revokes them on DELETE.
    ext_world.client.cookies.clear()
    r_grants = ext_world.client.get("/api/v1/me/oauth/grants", headers=_cookie(ext_world.alice_session))
    assert r_grants.status_code == 200
    assert {g["client_id"] for g in r_grants.json()["grants"]} == {"agent-client-1", "reader-client-1"}
    assert ext_world.client.delete("/api/v1/me/oauth/grants?all=1", headers=_cookie(ext_world.alice_session)).status_code == 200
    assert ext_world.client.get("/api/v1/me/oauth/grants", headers=_cookie(ext_world.alice_session)).json() == {"grants": []}

    # Verify full OpenAPI 3.1 parity across all API-1/2/3 routes + system PyYAML validity.
    spec = generate_v1_openapi_spec()
    ops = [op for path_item in spec["paths"].values() for op in path_item.values()]
    assert len(ops) == len(V1_ROUTE_SPECS)
    assert all(bool(op.get("tags")) for op in ops)

    yaml_text = generate_v1_openapi_yaml()
    json_text = generate_v1_openapi_json()
    repo_root = str(Path(__file__).resolve().parents[1])
    yaml_python = "/usr/bin/python3" if Path("/usr/bin/python3").is_file() else sys.executable
    proc = subprocess.run(
        [yaml_python, "-c", "import json, sys, yaml; print(json.dumps(yaml.safe_load(sys.stdin.read()), sort_keys=True))"],
        input=yaml_text,
        text=True,
        capture_output=True,
        check=True,
        cwd=repo_root,
    )
    assert json.loads(proc.stdout) == json.loads(json_text)


def test_extraction_v1_force_takeover_release_and_cross_account_guards(ext_world: _ExtWorld) -> None:
    """HTTP v1 coverage for Cases A, B, C, and D: spec fields, same-account force=True takeover, explicit/CAS/idempotent release, non-pending 409, cross-account 404, and readonly 403."""
    from claire.ingest import client_extraction as ce
    from claire.ontology.base import Entity

    # Case D: v1 spec exposes the 4 consolidated R1 keys and omits detail_rules.
    spec = ext_world.client.get("/api/v1/extraction/spec").json()
    assert "detail_rules" not in spec
    assert spec["lease_policy"]["default_ttl_seconds"] == 600.0
    assert spec["conflict_recovery"]["explicit_release"]["http_v1_call"] == "POST /api/v1/extraction/sources/{document_id}/release"
    assert spec["staging_limits"]["max_stage_file_bytes"] == ce.MAX_STAGE_FILE_BYTES
    assert spec["workflow"]["personal_kb_only"] is True

    # Seed an existing entity in Alice's personal KB so dry_run issues a same_entity judgement request.
    alice_kb_id = KnowledgeBaseManager(ext_world.settings).personal_kb_for(2).id
    conn = dbm.connect_existing(ext_world.settings.db_file)
    try:
        dbm.upsert_entity(conn, Entity(id="ent_k8s_seed", type="Tool", name="Kubernetes Cluster", aliases=[], observations=["Container orchestrator"], sources=["doc_seed"]), kb_id=alice_kb_id)
        conn.commit()
    finally:
        conn.close()

    def _payload() -> dict[str, Any]:
        return {
            "schema_version": ce.CLIENT_EXTRACTION_SCHEMA_VERSION,
            "summary": "Kubernetes stores cluster state in etcd.",
            "detail": "= K8s Lease Test\n\nKubernetes uses etcd for distributed state.",
            "entities": [{"name": "Kubernetes", "type": "Tool", "worldview": "real", "aliases": ["K8s"], "observations": ["Container orchestrator"]}],
            "relations": [],
            "model": "gemini-3.8-flash",
        }

    # --- Case A (doc_6bbb14ff310a): validation retry -> judgements -> force=False 409 -> force=True takeover -> old token 409 -> commit ---
    r_stage_a = ext_world.client.post("/api/v1/extraction/stage", json={"url_or_text": "Kubernetes uses etcd for state (Case A).", "title": "V1 Case A"}, headers=_bearer(ext_world.alice_oauth_write))
    assert r_stage_a.status_code == 200
    doc_a = r_stage_a.json()["document_id"]
    hash_a = r_stage_a.json()["content_hash"]

    c1_a = ext_world.client.post(f"/api/v1/extraction/sources/{doc_a}/claim", json={"client_id": "v1-session-1"}, headers=_bearer(ext_world.alice_oauth_write))
    assert c1_a.status_code == 200
    tok1_a = c1_a.json()["claim_token"]

    r_bad_dry = ext_world.client.post(f"/api/v1/extraction/sources/{doc_a}/submit", json={"claim_token": tok1_a, "expected_content_hash": hash_a, "dry_run": True, "payload": {**_payload(), "extra_bad": 1}}, headers=_bearer(ext_world.alice_oauth_write))
    assert r_bad_dry.status_code == 422

    r_dry_a = ext_world.client.post(f"/api/v1/extraction/sources/{doc_a}/submit", json={"claim_token": tok1_a, "expected_content_hash": hash_a, "dry_run": True, "payload": _payload()}, headers=_bearer(ext_world.alice_oauth_write))
    assert r_dry_a.status_code == 200 and len(r_dry_a.json()["judgement_requests"]) >= 1

    # force=False conflicts.
    r_conflict_a = ext_world.client.post(f"/api/v1/extraction/sources/{doc_a}/claim", json={"client_id": "v1-session-2", "force": False}, headers=_bearer(ext_world.alice_oauth_write))
    assert r_conflict_a.status_code == 409 and r_conflict_a.json()["error"]["code"] == "claim_conflict"

    # Case C: Bob cross-account force=True takeover & release denied (404 document_not_found, Alice's claim untouched).
    r_bob_take = ext_world.client.post(f"/api/v1/extraction/sources/{doc_a}/claim", json={"client_id": "bob-agent", "force": True}, headers=_bearer(ext_world.bob_oauth_write))
    assert r_bob_take.status_code == 404 and r_bob_take.json()["error"]["code"] == "document_not_found"
    r_bob_rel = ext_world.client.post(f"/api/v1/extraction/sources/{doc_a}/release", json={}, headers=_bearer(ext_world.bob_oauth_write))
    assert r_bob_rel.status_code == 404 and r_bob_rel.json()["error"]["code"] == "document_not_found"
    r_ro_rel = ext_world.client.post(f"/api/v1/extraction/sources/{doc_a}/release", json={}, headers=_bearer(ext_world.alice_oauth_readonly))
    assert r_ro_rel.status_code == 403

    # Alice session 2 force=True takeover succeeds without claim_token and supersedes tok1_a + clears judgements.
    c2_a = ext_world.client.post(f"/api/v1/extraction/sources/{doc_a}/claim", json={"client_id": "v1-session-2", "force": True}, headers=_bearer(ext_world.alice_oauth_write))
    assert c2_a.status_code == 200
    tok2_a = c2_a.json()["claim_token"]
    assert tok2_a != tok1_a and c2_a.json()["claimed_by_client_id"] == "v1-session-2"

    conn_check = dbm.connect_existing(ext_world.settings.db_file, readonly=True)
    try:
        assert dbm.issued_client_judgement_requests(conn_check, doc_a, tok1_a) == {}
    finally:
        conn_check.close()

    assert ext_world.client.get(f"/api/v1/extraction/sources/{doc_a}?claim_token={tok1_a}", headers=_bearer(ext_world.alice_oauth_write)).status_code == 409
    assert ext_world.client.post(f"/api/v1/extraction/sources/{doc_a}/renew", json={"claim_token": tok1_a}, headers=_bearer(ext_world.alice_oauth_write)).status_code == 409
    assert ext_world.client.post(f"/api/v1/extraction/sources/{doc_a}/submit", json={"claim_token": tok1_a, "expected_content_hash": hash_a, "dry_run": True, "payload": _payload()}, headers=_bearer(ext_world.alice_oauth_write)).status_code == 409

    # Session 2 completes dry-run and commits.
    assert ext_world.client.post(f"/api/v1/extraction/sources/{doc_a}/submit", json={"claim_token": tok2_a, "expected_content_hash": hash_a, "dry_run": True, "payload": _payload()}, headers=_bearer(ext_world.alice_oauth_write)).status_code == 200
    r_commit_a = ext_world.client.post(f"/api/v1/extraction/sources/{doc_a}/submit", json={"claim_token": tok2_a, "expected_content_hash": hash_a, "dry_run": False, "payload": _payload()}, headers=_bearer(ext_world.alice_oauth_write))
    assert r_commit_a.status_code == 200 and r_commit_a.json()["committed"] is True

    # Releasing an extracted document returns 409 document_not_pending.
    r_rel_extracted = ext_world.client.post(f"/api/v1/extraction/sources/{doc_a}/release", headers=_bearer(ext_world.alice_oauth_write))
    assert r_rel_extracted.status_code == 409 and r_rel_extracted.json()["error"]["code"] == "document_not_pending"

    # --- Case B (doc_c4e886138cba): release without token -> claim(force=False) -> idempotent release -> CAS check ---
    r_stage_b = ext_world.client.post("/api/v1/extraction/stage", json={"url_or_text": "Kubernetes uses etcd for state (Case B).", "title": "V1 Case B"}, headers=_bearer(ext_world.alice_oauth_write))
    doc_b = r_stage_b.json()["document_id"]
    c1_b = ext_world.client.post(f"/api/v1/extraction/sources/{doc_b}/claim", json={"client_id": "v1-silent"}, headers=_bearer(ext_world.alice_oauth_write))
    assert c1_b.status_code == 200

    assert ext_world.client.post(f"/api/v1/extraction/sources/{doc_b}/claim", json={"client_id": "v1-new", "force": False}, headers=_bearer(ext_world.alice_oauth_write)).status_code == 409

    # Release without body/claim_token succeeds.
    r_rel_b = ext_world.client.post(f"/api/v1/extraction/sources/{doc_b}/release", headers=_bearer(ext_world.alice_oauth_write))
    assert r_rel_b.status_code == 200
    rel_body = r_rel_b.json()
    assert rel_body["ok"] is True and rel_body["released"] is True and rel_body["was_claimed"] is True and rel_body["extraction_status"] == "pending"

    # Idempotent release when unclaimed.
    r_rel_idle = ext_world.client.post(f"/api/v1/extraction/sources/{doc_b}/release", json={}, headers=_bearer(ext_world.alice_oauth_write))
    assert r_rel_idle.status_code == 200 and r_rel_idle.json()["released"] is False and r_rel_idle.json()["was_claimed"] is False

    # force=False claim now succeeds; CAS wrong token returns 409; matching token releases.
    c2_b = ext_world.client.post(f"/api/v1/extraction/sources/{doc_b}/claim", json={"client_id": "v1-new", "force": False}, headers=_bearer(ext_world.alice_oauth_write))
    assert c2_b.status_code == 200
    tok2_b = c2_b.json()["claim_token"]

    r_cas_bad = ext_world.client.post(f"/api/v1/extraction/sources/{doc_b}/release", json={"claim_token": "wrong-token"}, headers=_bearer(ext_world.alice_oauth_write))
    assert r_cas_bad.status_code == 409 and r_cas_bad.json()["error"]["code"] == "claim_mismatch"

    r_cas_ok = ext_world.client.post(f"/api/v1/extraction/sources/{doc_b}/release", json={"claim_token": tok2_b}, headers=_bearer(ext_world.alice_oauth_write))
    assert r_cas_ok.status_code == 200 and r_cas_ok.json()["released"] is True and r_cas_ok.json()["was_claimed"] is True
