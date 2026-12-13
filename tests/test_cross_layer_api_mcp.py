"""Integration and contract tests for CL3 cross-layer REST API v1, C4 sealed schemas, B1 isolation, portal graph budgets, and MCP tools."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError
from starlette.testclient import TestClient

from claire.api import server
from claire.api.accounts_routes import prepare_auth_db, prepare_client_db
from claire.api.mcp_tools import get_mcp_tools_metadata
from claire.api.v1.schemas import (
    AcceptBridgeSuggestionRequest,
    BridgeListResponse,
    BridgeSuggestionListResponse,
    CreateBridgeRequest,
    CreateLayerSubscriptionRequest,
    EntityDetailResponse,
    GraphResponse,
    LayerSubscriptionListResponse,
    UpdateLayerSubscriptionRequest,
)
from claire.core import ids
from claire.core.config import Settings
from claire.ontology.base import Document, Entity, Relation
from claire.store import accounts as accounts_store, db as dbm, kb_collab, layer_bridges, themes as themes_store
from claire.store.knowledge_base import KnowledgeBaseManager
from tests.auth_helpers import issue_oauth_token, issue_session_token

PUBLIC_URL = "http://127.0.0.1:8765"


@dataclass
class _CrossLayerWorld:
    client: TestClient
    settings: Settings
    admin_id: int
    alice_id: int
    bob_id: int
    alice_session: str
    alice_readonly_bearer: str
    alice_write_bearer: str
    bob_session: str
    bob_readonly_bearer: str
    alice_personal_id: int
    alice_personal_number: str
    shared_real_id: int
    shared_real_number: str
    shared_fic_id: int
    shared_fic_number: str
    shared_fic_alt_id: int
    shared_fic_alt_number: str
    fic_theme_id: int
    fic_theme_number: str
    real_theme_id: int
    real_theme_number: str


def _make_settings(tmp_path: Path) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        _env_file=None,
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN=PUBLIC_URL,
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PLUGINS_DIR=str(plugins_dir),
        CLAIRE_CORS_ALLOWED_ORIGINS="",
        CLAIRE_DATA_LIFECYCLE="purgeable",
        CLAIRE_PROVIDER="mock",
    )


def _cookie(token: str) -> dict[str, str]:
    return {"Cookie": f"claire_session={token}", "Origin": PUBLIC_URL}


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _mcp(client: TestClient, token: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    client.cookies.clear()
    resp = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
        headers=_bearer(token),
    )
    assert resp.status_code == 200, resp.text
    return json.loads(resp.json()["result"]["content"][0]["text"])


def _call(client: TestClient, method: str, path: str, *, headers: dict[str, str] | None = None, json_body: Any = None) -> Any:
    client.cookies.clear()
    return client.request(method, path, headers=headers, json=json_body)


@pytest.fixture()
def cl_world(tmp_path: Path) -> Iterator[_CrossLayerWorld]:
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
        conn.commit()
    finally:
        conn.close()

    alice_personal = mgr.define_kb("Alice Personal", is_personal=True, is_public=False, account_id=alice.id)
    mgr.define_kb("Bob Personal", is_personal=True, is_public=False, account_id=bob.id)
    shared_real = mgr.define_kb("Industry News", is_personal=False, is_public=True, account_id=alice.id, knowledge_type="real")
    shared_fic = mgr.define_kb("Chronicle 1999 Wiki", is_personal=False, is_public=True, account_id=admin.id, knowledge_type="fictional")
    shared_fic_alt = mgr.define_kb("Chronicle 1999 Alt", is_personal=False, is_public=True, account_id=admin.id, knowledge_type="fictional")

    conn = dbm.connect_existing(s.db_file)
    try:
        # Bob is a regular non-moderator member on shared_real; Alice is founding moderator.
        kb_collab.add_membership(conn, kb_id=shared_real.id, account_id=bob.id, role="member", state="active", decided_by_account_id=alice.id)

        fic_theme = themes_store.create_theme(conn, label="Chronicle 1999 Lore", description="Fictional game world", knowledge_type="fictional")
        real_theme = themes_store.create_theme(conn, label="Animation Studios", description="Real animation studios", knowledge_type="real")
        themes_store.add_theme_member(conn, theme_id=int(fic_theme["id"]), kb_id=shared_fic.id, source="admin")
        themes_store.add_theme_member(conn, theme_id=int(fic_theme["id"]), kb_id=shared_fic_alt.id, source="admin")
        conn.execute("UPDATE themes SET canonical_kb_id=? WHERE id=?", (shared_fic.id, int(fic_theme["id"])))
        themes_store.add_theme_member(conn, theme_id=int(real_theme["id"]), kb_id=shared_real.id, source="admin")

        # Seed Alice personal real KB: Chronicle 1999 (Work/Tool), Vesper (Person), Apple (Org), Studio Azure (Org).
        dbm.insert_document(
            conn,
            Document(
                id="doc_p1",
                url="https://example.com/interview/chronicle-1999",
                canonical_url="https://example.com/interview/chronicle-1999",
                title="Studio Azure Producer Interview on Chronicle 1999",
                raw_text="Studio Azure discussed Chronicle 1999, Vesper, and Apple technology hardware.",
                source_type="web",
                content_hash="hash_p1",
                fetched_at=100.0,
            ),
            kb_id=alice_personal.id,
        )
        # The real interview mentions each entity: each is judged real (the source worldview of a bridge is the worldview of its source entity).
        dbm.upsert_entity(conn, Entity(id="ent_p_work", type="Tool", name="Chronicle 1999", observations=["Released by Studio Azure"], sources=["doc_p1"], worldview="real"), kb_id=alice_personal.id, commit=False)
        dbm.upsert_entity(conn, Entity(id="ent_p_vesper", type="Person", name="Vesper", observations=["Protagonist discussed in producer interview"], sources=["doc_p1"], worldview="real"), kb_id=alice_personal.id, commit=False)
        dbm.upsert_entity(conn, Entity(id="ent_p_apple_org", type="Org", name="Apple", observations=["Technology company mentioned in hardware notes"], sources=["doc_p1"], worldview="real"), kb_id=alice_personal.id, commit=False)
        dbm.upsert_entity(conn, Entity(id="ent_p_studio", type="Org", name="Studio Azure", observations=["Animation and game studio"], sources=["doc_p1"], worldview="real"), kb_id=alice_personal.id, commit=False)
        dbm.upsert_relation(conn, Relation(id="rel_p1", type="authored_by", source_id="ent_p_work", target_id="ent_p_studio", sources=["doc_p1"]), kb_id=alice_personal.id, commit=False)

        # Seed shared real KB (Industry News).
        dbm.insert_document(conn, Document(id="doc_sr1", url="https://example.com/sr1", title="Studio Azure Profile", raw_text="Studio Azure real profile", source_type="web", content_hash="hash_sr1", fetched_at=100.0), kb_id=shared_real.id)
        dbm.upsert_entity(conn, Entity(id="ent_sr_studio", type="Org", name="Studio Azure", observations=["Independent studio founded in 2020"], sources=["doc_sr1"]), kb_id=shared_real.id, commit=False)
        dbm.upsert_entity(conn, Entity(id="ent_sr_work", type="Tool", name="Chronicle 1999", observations=["Commercial title by Studio Azure"], sources=["doc_sr1"]), kb_id=shared_real.id, commit=False)

        # Seed shared fictional KB (Chronicle 1999 Wiki) with anchor + 1-hop intra-layer neighbors + homonym Apple (Person).
        dbm.insert_document(conn, Document(id="doc_sf1", url="https://example.com/sf1", title="Chronicle 1999 Lore Compendium", raw_text="Vesper wields Starlight Blade in Silver Harbor.", source_type="web", content_hash="hash_sf1", fetched_at=100.0), kb_id=shared_fic.id)
        dbm.upsert_entity(conn, Entity(id="ent_f_work", type="Tool", name="Chronicle 1999", observations=["Fictional RPG set in Silver Harbor"], sources=["doc_sf1"]), kb_id=shared_fic.id, commit=False)
        dbm.upsert_entity(conn, Entity(id="ent_f_vesper", type="Person", name="Vesper", aliases=["베스퍼"], observations=["Main protagonist of Chronicle 1999"], sources=["doc_sf1"]), kb_id=shared_fic.id, commit=False)
        dbm.upsert_entity(conn, Entity(id="ent_f_harbor", type="Concept", name="Silver Harbor", observations=["Port city in Chronicle 1999"], sources=["doc_sf1"]), kb_id=shared_fic.id, commit=False)
        dbm.upsert_entity(conn, Entity(id="ent_f_blade", type="Tool", name="Starlight Blade", observations=["Signature sword carried by Vesper"], sources=["doc_sf1"]), kb_id=shared_fic.id, commit=False)
        dbm.upsert_entity(conn, Entity(id="ent_f_apple_char", type="Person", name="Apple", observations=["Fictional baker character"], sources=["doc_sf1"]), kb_id=shared_fic.id, commit=False)
        dbm.upsert_relation(conn, Relation(id="rel_f1", type="uses", source_id="ent_f_vesper", target_id="ent_f_blade", sources=["doc_sf1"]), kb_id=shared_fic.id, commit=False)
        dbm.upsert_relation(conn, Relation(id="rel_f2", type="part_of", source_id="ent_f_vesper", target_id="ent_f_harbor", sources=["doc_sf1"]), kb_id=shared_fic.id, commit=False)

        # Seed alternate fictional KB in same theme.
        dbm.insert_document(conn, Document(id="doc_alt1", url="https://example.com/alt1", title="Alt Wiki", raw_text="Alt Vesper lore", source_type="web", content_hash="hash_alt1", fetched_at=100.0), kb_id=shared_fic_alt.id)
        dbm.upsert_entity(conn, Entity(id="ent_alt_vesper", type="Person", name="Vesper", observations=["Alternate wiki entry for Vesper"], sources=["doc_alt1"]), kb_id=shared_fic_alt.id, commit=False)

        conn.commit()
    finally:
        conn.close()

    from claire.extract.provider import MockProvider

    svc = SimpleNamespace(provider=MockProvider())
    app = server.create_app(s, svc)
    with TestClient(app, base_url=PUBLIC_URL) as client:
        yield _CrossLayerWorld(
            client=client,
            settings=s,
            admin_id=admin.id,
            alice_id=alice.id,
            bob_id=bob.id,
            alice_session=issue_session_token(s, account_id=alice.id, scope="owner"),
            alice_readonly_bearer=issue_oauth_token(s, account_id=alice.id, scope="readonly", client_id="cl3-ro"),
            alice_write_bearer=issue_oauth_token(s, account_id=alice.id, scope="write", client_id="cl3-write"),
            bob_session=issue_session_token(s, account_id=bob.id, scope="owner"),
            bob_readonly_bearer=issue_oauth_token(s, account_id=bob.id, scope="readonly", client_id="cl3-bob-ro"),
            alice_personal_id=alice_personal.id,
            alice_personal_number=ids.format_public_id(int(alice_personal.number or 0)),
            shared_real_id=shared_real.id,
            shared_real_number=ids.format_public_id(int(shared_real.number or 0)),
            shared_fic_id=shared_fic.id,
            shared_fic_number=ids.format_public_id(int(shared_fic.number or 0)),
            shared_fic_alt_id=shared_fic_alt.id,
            shared_fic_alt_number=ids.format_public_id(int(shared_fic_alt.number or 0)),
            fic_theme_id=int(fic_theme["id"]),
            fic_theme_number=ids.format_public_id(int(fic_theme["number"])),
            real_theme_id=int(real_theme["id"]),
            real_theme_number=ids.format_public_id(int(real_theme["number"])),
        )


def test_c4_sealed_models_reject_extra_and_non_strict_fields() -> None:
    with pytest.raises(ValidationError):
        CreateLayerSubscriptionRequest.model_validate({"target_theme_number": "123", "extra_field": 1})
    with pytest.raises(ValidationError):
        CreateLayerSubscriptionRequest.model_validate({"target_theme_number": 123})
    with pytest.raises(ValidationError):
        UpdateLayerSubscriptionRequest.model_validate({"auto_ground_ingest": "true"})
    with pytest.raises(ValidationError):
        CreateBridgeRequest.model_validate(
            {
                "source_entity_id": "e1",
                "target_theme_number": "123",
                "bridge_kind": "about_work",
                "unknown": True,
            }
        )
    with pytest.raises(ValidationError):
        AcceptBridgeSuggestionRequest.model_validate({"subscribe": "yes"})

    for model_cls in (
        LayerSubscriptionListResponse,
        BridgeListResponse,
        BridgeSuggestionListResponse,
        GraphResponse,
        EntityDetailResponse,
    ):
        assert model_cls.model_config.get("extra") == "forbid"
        assert model_cls.model_config.get("strict") is True


def test_layer_subscriptions_crud_capability_quota_and_cb8_resolution(cl_world: _CrossLayerWorld) -> None:
    w = cl_world
    alice_hdrs = _cookie(w.alice_session)
    bob_hdrs = _cookie(w.bob_session)

    # 1. List layers on Alice's personal KB before subscribing.
    r_list = w.client.get("/api/v1/kbs/personal/layers", headers=_bearer(w.alice_readonly_bearer))
    assert r_list.status_code == 200, r_list.text
    list_body = LayerSubscriptionListResponse.model_validate(r_list.json()).model_dump()
    assert list_body["subscriptions"] == []
    assert list_body["max_subscriptions"] == 12
    fic_avail = next(t for t in list_body["available_themes"] if t["theme_number"] == w.fic_theme_number)
    assert fic_avail["canonical_kb_number"] == w.shared_fic_number
    assert fic_avail["subscribed"] is False

    # 2. Bob (non-moderator member of shared_real) receives 403 kb_capability_required on shared KB mutations.
    r_bob_shared = w.client.post(
        f"/api/v1/kbs/{w.shared_real_number}/layers",
        json={"target_theme_number": w.fic_theme_number},
        headers=bob_hdrs,
    )
    assert r_bob_shared.status_code == 403
    assert r_bob_shared.json()["error"]["code"] == "kb_capability_required"

    # Readonly bearer receives 403 scope_insufficient on layer mutations.
    r_ro = _call(
        w.client,
        "POST",
        "/api/v1/kbs/personal/layers",
        json_body={"target_theme_number": w.fic_theme_number},
        headers=_bearer(w.alice_readonly_bearer),
    )
    assert r_ro.status_code == 403

    # 3. Subscribe Alice's personal KB with preferred_kb_number pinned to shared_fic_alt.
    r_sub = w.client.post(
        "/api/v1/kbs/personal/layers",
        json={
            "target_theme_number": w.fic_theme_number,
            "preferred_kb_number": w.shared_fic_alt_number,
            "mode": "active",
            "auto_ground_ingest": True,
        },
        headers=alice_hdrs,
    )
    assert r_sub.status_code == 201, r_sub.text
    sub_data = r_sub.json()["subscription"]
    assert sub_data["theme_number"] == w.fic_theme_number
    assert sub_data["preferred_kb_number"] == w.shared_fic_alt_number
    assert sub_data["canonical_kb_number"] == w.shared_fic_alt_number
    assert sub_data["resolution_source"] == "preferred"

    # 4. PATCH clears preferred_kb_number (falls back to themes.canonical_kb_id = shared_fic) and toggles pause.
    r_patch = w.client.patch(
        f"/api/v1/kbs/personal/layers/{w.fic_theme_number}",
        json={"preferred_kb_number": None, "mode": "paused", "auto_ground_ingest": False},
        headers=alice_hdrs,
    )
    assert r_patch.status_code == 200, r_patch.text
    patched = r_patch.json()["subscription"]
    assert patched["preferred_kb_number"] is None
    assert patched["canonical_kb_number"] == w.shared_fic_number
    assert patched["resolution_source"] == "theme_canonical"
    assert patched["mode"] == "paused"
    assert patched["auto_ground_ingest"] is False

    # Re-activate subscription.
    r_reactivate = w.client.patch(
        f"/api/v1/kbs/personal/layers/{w.fic_theme_number}",
        json={"mode": "active", "auto_ground_ingest": True},
        headers=alice_hdrs,
    )
    assert r_reactivate.status_code == 200

    # 5. Enforce max_layer_subscriptions_per_kb -> 409 layer_subscription_limit_reached.
    conn = dbm.connect_existing(w.settings.db_file)
    try:
        conn.execute("UPDATE server_settings SET value='1' WHERE key='max_layer_subscriptions_per_kb'")
        conn.commit()
    finally:
        conn.close()
    r_limit = w.client.post(
        "/api/v1/kbs/personal/layers",
        json={"target_theme_number": w.real_theme_number},
        headers=alice_hdrs,
    )
    assert r_limit.status_code == 409
    assert r_limit.json()["error"]["code"] == "layer_subscription_limit_reached"

    # 6. Create a bridge and test DELETE /layers/{theme} marks it stale when purge_bridges=false.
    r_br = w.client.post(
        "/api/v1/kbs/personal/bridges",
        json={
            "source_entity_id": "ent_p_vesper",
            "target_theme_number": w.fic_theme_number,
            "target_entity_id": "ent_f_vesper",
            "bridge_kind": "discusses_fictional",
            "source_document_id": "doc_p1",
        },
        headers=alice_hdrs,
    )
    assert r_br.status_code == 201, r_br.text

    r_del = w.client.delete(f"/api/v1/kbs/personal/layers/{w.fic_theme_number}", headers=alice_hdrs)
    assert r_del.status_code == 200
    assert r_del.json()["deleted"] is True
    assert r_del.json()["bridges_purged"] is False

    r_bridges = w.client.get("/api/v1/kbs/personal/bridges?status=stale", headers=alice_hdrs)
    assert r_bridges.status_code == 200
    assert len(r_bridges.json()["items"]) == 1
    assert r_bridges.json()["items"][0]["status"] == "stale"


def test_bridges_worldview_cb7_homonym_and_suggestions_lifecycle(cl_world: _CrossLayerWorld) -> None:
    w = cl_world
    alice_hdrs = _cookie(w.alice_session)

    # 1. Invalid worldview matrix rejected with 422 bridge_kind_worldview_mismatch.
    r_bad_wv = w.client.post(
        f"/api/v1/kbs/{w.shared_fic_number}/bridges",
        json={
            "source_entity_id": "ent_f_vesper",
            "target_theme_number": w.real_theme_number,
            "target_entity_id": "ent_sr_studio",
            "bridge_kind": "same_subject_cross_layer",
        },
        headers=_cookie(issue_session_token(w.settings, account_id=w.admin_id, scope="owner")),
    )
    assert r_bad_wv.status_code == 422
    assert r_bad_wv.json()["error"]["code"] == "bridge_kind_worldview_mismatch"

    # 1b. A not-judged entity of a personal KB has no source worldview: 422 bridge_source_unjudged with the remedy (rule U10).
    conn = dbm.connect_existing(w.settings.db_file)
    try:
        dbm.upsert_entity(conn, Entity(id="ent_p_unjudged", type="Tool", name="Chronicle 1999 Remaster", sources=["doc_p1"]), kb_id=w.alice_personal_id)
    finally:
        conn.close()
    r_unjudged = w.client.post(
        "/api/v1/kbs/personal/bridges",
        json={"source_entity_id": "ent_p_unjudged", "target_theme_number": w.fic_theme_number, "target_entity_id": "ent_f_work", "bridge_kind": "about_work", "source_document_id": "doc_p1"},
        headers=alice_hdrs,
    )
    assert r_unjudged.status_code == 422, r_unjudged.text
    assert r_unjudged.json()["error"]["code"] == "bridge_source_unjudged"
    assert r_unjudged.json()["error"]["details"] == {"source_entity_id": "ent_p_unjudged"}
    assert "Remedy" in r_unjudged.json()["error"]["message"]

    # 2. CB7 homonym guard blocks Apple (Org) -> Apple (Person) with 422 bridge_homonym_disjoint_blocked.
    r_homonym = w.client.post(
        "/api/v1/kbs/personal/bridges",
        json={
            "source_entity_id": "ent_p_apple_org",
            "target_theme_number": w.fic_theme_number,
            "target_entity_id": "ent_f_apple_char",
            "bridge_kind": "discusses_fictional",
            "source_document_id": "doc_p1",
        },
        headers=alice_hdrs,
    )
    assert r_homonym.status_code == 422
    assert r_homonym.json()["error"]["code"] == "bridge_homonym_disjoint_blocked"

    # 3. Valid manual bridge succeeds and filters work on GET /bridges.
    r_ok = w.client.post(
        "/api/v1/kbs/personal/bridges",
        json={
            "source_entity_id": "ent_p_work",
            "target_theme_number": w.fic_theme_number,
            "target_entity_id": "ent_f_work",
            "bridge_kind": "about_work",
            "source_document_id": "doc_p1",
            "rationale": "Producer interview discusses Chronicle 1999",
        },
        headers=alice_hdrs,
    )
    assert r_ok.status_code == 201, r_ok.text
    created_id = r_ok.json()["bridge"]["id"]

    r_get_filtered = w.client.get(
        f"/api/v1/kbs/personal/bridges?entity_id=ent_p_work&target_theme={w.fic_theme_number}&bridge_kind=about_work&status=active",
        headers=alice_hdrs,
    )
    assert r_get_filtered.status_code == 200
    assert [b["id"] for b in r_get_filtered.json()["items"]] == [created_id]

    # 4. Reject via DELETE ?reject=true, then delete.
    r_reject = w.client.delete(f"/api/v1/kbs/personal/bridges/{created_id}?reject=true", headers=alice_hdrs)
    assert r_reject.status_code == 200
    assert r_reject.json()["status"] == "rejected"

    r_delete = w.client.delete(f"/api/v1/kbs/personal/bridges/{created_id}", headers=alice_hdrs)
    assert r_delete.status_code == 200
    assert r_delete.json()["deleted"] is True

    # 5. Seed pending suggestions and test list, accept (subscribe=true), and dismiss.
    conn = dbm.connect_existing(w.settings.db_file)
    try:
        sug_ok = layer_bridges.upsert_suggestion(
            conn,
            source_kb_id=w.alice_personal_id,
            source_entity_id="ent_p_vesper",
            source_document_id="doc_p1",
            target_theme_id=w.fic_theme_id,
            target_kb_id=w.shared_fic_id,
            target_entity_id="ent_f_vesper",
            target_norm_name="vesper",
            target_entity_type="Person",
            proposed_bridge_kind="discusses_fictional",
            score=0.92,
        )
        sug_dis = layer_bridges.upsert_suggestion(
            conn,
            source_kb_id=w.alice_personal_id,
            source_entity_id="ent_p_studio",
            source_document_id="doc_p1",
            target_theme_id=w.real_theme_id,
            target_kb_id=w.shared_real_id,
            target_entity_id="ent_sr_studio",
            target_norm_name="studio azure",
            target_entity_type="Org",
            proposed_bridge_kind="same_subject_cross_layer",
            score=0.88,
        )
        conn.commit()
    finally:
        conn.close()

    r_sugs = w.client.get("/api/v1/kbs/personal/bridge-suggestions", headers=alice_hdrs)
    assert r_sugs.status_code == 200
    assert len(r_sugs.json()["items"]) == 2

    r_acc = w.client.post(f"/api/v1/kbs/personal/bridge-suggestions/{sug_ok['id']}/accept?subscribe=true", headers=alice_hdrs)
    assert r_acc.status_code == 200, r_acc.text
    assert r_acc.json()["suggestion"]["status"] == "accepted"
    assert r_acc.json()["bridge"]["origin"] == "suggestion_accepted"

    # Accepting auto-subscribed fic_theme.
    r_subs = w.client.get("/api/v1/kbs/personal/layers", headers=alice_hdrs)
    assert [s["theme_number"] for s in r_subs.json()["subscriptions"]] == [w.fic_theme_number]

    r_dismiss = w.client.post(f"/api/v1/kbs/personal/bridge-suggestions/{sug_dis['id']}/dismiss", headers=alice_hdrs)
    assert r_dismiss.status_code == 200
    assert r_dismiss.json()["suggestion"]["status"] == "dismissed"


def test_b1_isolation_graph_layers_budget_and_entity_include_bridges(cl_world: _CrossLayerWorld) -> None:
    w = cl_world
    alice_hdrs = _cookie(w.alice_session)

    # Subscribe and add active bridges on Alice's personal KB.
    w.client.post("/api/v1/kbs/personal/layers", json={"target_theme_number": w.fic_theme_number}, headers=alice_hdrs)
    w.client.post("/api/v1/kbs/personal/layers", json={"target_theme_number": w.real_theme_number}, headers=alice_hdrs)
    w.client.post(
        "/api/v1/kbs/personal/bridges",
        json={
            "source_entity_id": "ent_p_vesper",
            "target_theme_number": w.fic_theme_number,
            "target_entity_id": "ent_f_vesper",
            "bridge_kind": "discusses_fictional",
            "source_document_id": "doc_p1",
        },
        headers=alice_hdrs,
    )
    w.client.post(
        "/api/v1/kbs/personal/bridges",
        json={
            "source_entity_id": "ent_p_studio",
            "target_theme_number": w.real_theme_number,
            "target_entity_id": "ent_sr_studio",
            "bridge_kind": "same_subject_cross_layer",
            "source_document_id": "doc_p1",
        },
        headers=alice_hdrs,
    )

    # 1. Private personal KB hides all layer/bridge endpoints from anonymous & Bob (404).
    for path in (
        f"/api/v1/kbs/{w.alice_personal_number}/layers",
        f"/api/v1/kbs/{w.alice_personal_number}/bridges",
        f"/api/v1/kbs/{w.alice_personal_number}/bridge-suggestions",
        f"/api/v1/kbs/{w.alice_personal_number}/graph?layers=1",
    ):
        assert _call(w.client, "GET", path).status_code == 404
        assert _call(w.client, "GET", path, headers=_bearer(w.bob_readonly_bearer)).status_code == 404

    # 2. Even if Alice's personal KB is toggled public, anonymous/Bob NEVER see personal subscriptions, bridges, or suggestions.
    conn = dbm.connect_existing(w.settings.db_file)
    try:
        conn.execute("UPDATE knowledge_bases SET is_public=1 WHERE id=?", (w.alice_personal_id,))
        conn.commit()
    finally:
        conn.close()
    try:
        assert _call(w.client, "GET", f"/api/v1/kbs/{w.alice_personal_number}/layers").status_code == 404
        assert _call(w.client, "GET", f"/api/v1/kbs/{w.alice_personal_number}/bridges").status_code == 404
        assert _call(w.client, "GET", f"/api/v1/kbs/{w.alice_personal_number}/bridge-suggestions").status_code == 404
        assert _call(w.client, "GET", f"/api/v1/kbs/{w.alice_personal_number}/layers", headers=_bearer(w.bob_readonly_bearer)).status_code == 403

        r_pub_g = _call(w.client, "GET", f"/api/v1/kbs/{w.alice_personal_number}/graph?layers=1")
        assert r_pub_g.status_code == 200
        assert r_pub_g.json()["layers"] == []
        assert r_pub_g.json()["bridges"] == []

        r_pub_e = _call(w.client, "GET", f"/api/v1/kbs/{w.alice_personal_number}/entities/ent_p_vesper?include_bridges=true")
        assert r_pub_e.status_code == 200
        assert r_pub_e.json()["bridges"] == []
    finally:
        conn = dbm.connect_existing(w.settings.db_file)
        try:
            conn.execute("UPDATE knowledge_bases SET is_public=0 WHERE id=?", (w.alice_personal_id,))
            conn.commit()
        finally:
            conn.close()

    # 3. Default GET /graph (layers=0) omits layers and bridges for backward compatibility.
    r_g0 = w.client.get("/api/v1/kbs/personal/graph", headers=alice_hdrs)
    assert r_g0.status_code == 200
    assert "layers" not in r_g0.json()
    assert "bridges" not in r_g0.json()

    # 4. GET /graph?layers=1 returns sealed remote layers (fictional z<0, real z>0) and 1-hop neighbors.
    r_g1 = w.client.get("/api/v1/kbs/personal/graph?layers=1&max_remote_layers=3&max_remote_nodes=48", headers=alice_hdrs)
    assert r_g1.status_code == 200, r_g1.text
    g1 = GraphResponse.model_validate(r_g1.json()).model_dump()
    assert len(g1["layers"]) == 2
    assert len(g1["bridges"]) == 2
    fic_layer = next(L for L in g1["layers"] if L["theme_number"] == w.fic_theme_number)
    real_layer = next(L for L in g1["layers"] if L["theme_number"] == w.real_theme_number)
    assert fic_layer["z"] < 0
    assert real_layer["z"] > 0
    fic_node_ids = {n["id"] for n in fic_layer["nodes"]}
    assert {"ent_f_vesper", "ent_f_blade", "ent_f_harbor"} <= fic_node_ids

    # Portal budget caps: max_remote_layers=1 and max_remote_nodes=2.
    r_capped = w.client.get("/api/v1/kbs/personal/graph?layers=1&max_remote_layers=1&max_remote_nodes=2", headers=alice_hdrs)
    assert r_capped.status_code == 200
    assert len(r_capped.json()["layers"]) == 1
    assert len(r_capped.json()["layers"][0]["nodes"]) <= 2

    # Out-of-bounds portal parameters rejected with 400.
    assert w.client.get("/api/v1/kbs/personal/graph?layers=2", headers=alice_hdrs).status_code == 400
    assert w.client.get("/api/v1/kbs/personal/graph?layers=1&max_remote_layers=6", headers=alice_hdrs).status_code == 400
    assert w.client.get("/api/v1/kbs/personal/graph?layers=1&max_remote_nodes=101", headers=alice_hdrs).status_code == 400

    # 5. GET /entities/{id}?include_bridges=false vs true.
    r_ent0 = w.client.get("/api/v1/kbs/personal/entities/ent_p_vesper", headers=alice_hdrs)
    assert r_ent0.status_code == 200
    assert "bridges" not in r_ent0.json()

    r_ent1 = w.client.get("/api/v1/kbs/personal/entities/ent_p_vesper?include_bridges=true", headers=alice_hdrs)
    assert r_ent1.status_code == 200, r_ent1.text
    ent1 = EntityDetailResponse.model_validate(r_ent1.json()).model_dump(exclude_none=True)
    assert len(ent1["bridges"]) == 1
    br = ent1["bridges"][0]
    assert br["target_theme_label"] == "Chronicle 1999 Lore"
    assert br["target_worldview"] == "fictional"
    assert br["canonical_kb_number"] == w.shared_fic_number
    assert "Main protagonist of Chronicle 1999" in br["target_summary"]


def test_mcp_layer_list_bridge_list_include_bridges_and_extract_read_lexicon(cl_world: _CrossLayerWorld) -> None:
    w = cl_world
    alice_hdrs = _cookie(w.alice_session)

    # Subscribe Alice's personal KB to fic_theme and add a bridge on Vesper.
    w.client.post("/api/v1/kbs/personal/layers", json={"target_theme_number": w.fic_theme_number}, headers=alice_hdrs)
    w.client.post(
        "/api/v1/kbs/personal/bridges",
        json={
            "source_entity_id": "ent_p_vesper",
            "target_theme_number": w.fic_theme_number,
            "target_entity_id": "ent_f_vesper",
            "bridge_kind": "discusses_fictional",
            "source_document_id": "doc_p1",
        },
        headers=alice_hdrs,
    )

    # 1. Verify MCP metadata exposes layer_list & bridge_list (readonly) and include_bridges params.
    meta = {m["name"]: m for m in get_mcp_tools_metadata()}
    assert meta["layer_list"]["scope"] == "readonly"
    assert meta["bridge_list"]["scope"] == "readonly"
    assert "include_bridges" in {p["name"] for p in meta["entity_get"]["parameters"]}
    assert "include_bridges" in {p["name"] for p in meta["graph_context"]["parameters"]}

    # 2. layer_list and bridge_list work with readonly scope.
    layers_res = _mcp(w.client, w.alice_readonly_bearer, "layer_list", {"kb": "personal"})
    assert [s["theme_number"] for s in layers_res["subscriptions"]] == [w.fic_theme_number]
    assert layers_res["subscriptions"][0]["canonical_kb_number"] == w.shared_fic_number

    bridges_res = _mcp(w.client, w.alice_readonly_bearer, "bridge_list", {"kb": "personal", "entity_id": "ent_p_vesper"})
    assert bridges_res["total"] == 1
    assert bridges_res["bridges"][0]["target_name"] == "Vesper"
    assert "[Reference Layer: Chronicle 1999 Lore (fictional)]" in bridges_res["reference_layers_text"]

    # Bob's readonly token cannot inspect Alice's personal KB via MCP (B1 existence-hiding).
    assert _mcp(w.client, w.bob_readonly_bearer, "layer_list", {"kb": w.alice_personal_number}) == {"error": "kb_not_found"}

    # 3. entity_get and graph_context with include_bridges=False vs True.
    eg_default = _mcp(w.client, w.alice_readonly_bearer, "entity_get", {"kb": "personal", "entity_id": "ent_p_vesper"})
    assert "bridges" not in eg_default

    eg_bridged = _mcp(w.client, w.alice_readonly_bearer, "entity_get", {"kb": "personal", "entity_id": "ent_p_vesper", "include_bridges": True})
    assert len(eg_bridged["bridges"]) == 1
    assert "[Reference Layer: Chronicle 1999 Lore (fictional)]" in eg_bridged["reference_layers_text"]

    gc_default = _mcp(w.client, w.alice_readonly_bearer, "graph_context", {"kb": "personal", "entity_ids": ["ent_p_vesper"]})
    assert "[Reference Layer:" not in gc_default["context"]

    gc_bridged = _mcp(w.client, w.alice_readonly_bearer, "graph_context", {"kb": "personal", "entity_ids": ["ent_p_vesper"], "include_bridges": True})
    assert "[Reference Layer: Chronicle 1999 Lore (fictional)]" in gc_bridged["context"]
    assert "Vesper" in gc_bridged["context"]
    assert len(gc_bridged["bridges"]) == 1

    # 4. extract_read returns reference_lexicon at offset == 0 and omits it at offset > 0.
    staged = _mcp(
        w.client,
        w.alice_write_bearer,
        "extract_stage",
        {
            "text": "Studio Azure producer interview discussing Vesper and Chronicle 1999.",
            "title": "Chronicle 1999 Followup",
        },
    )
    doc_id = staged["document_id"]
    claimed = _mcp(w.client, w.alice_write_bearer, "extract_claim", {"document_id": doc_id})
    read_0 = _mcp(w.client, w.alice_write_bearer, "extract_read", {"document_id": doc_id, "claim_token": claimed["claim_token"], "offset": 0, "limit": 20})
    assert "reference_lexicon" in read_0
    assert "Chronicle 1999" in read_0["reference_lexicon"]
    assert "Vesper" in read_0["reference_lexicon"]

    read_1 = _mcp(w.client, w.alice_write_bearer, "extract_read", {"document_id": doc_id, "claim_token": claimed["claim_token"], "offset": 20, "limit": 20})
    assert "reference_lexicon" not in read_1


def test_direct_kb_layers_api_available_kbs_cb4_b1_and_delete(cl_world: _CrossLayerWorld) -> None:
    w = cl_world
    alice_hdrs = _cookie(w.alice_session)

    # Create two brand-new KBs with ZERO themes attached: Reverse: 1999 (fictional) and 제과 (real), owned/moderated by Alice.
    r_rev = _call(w.client, "POST", "/api/v1/kbs", headers=alice_hdrs, json_body={"label": "Reverse: 1999", "knowledge_type": "fictional", "is_public": True})
    assert r_rev.status_code == 201, r_rev.text
    rev_num = r_rev.json()["knowledge_base"]["number"]

    r_pastry = _call(w.client, "POST", "/api/v1/kbs", headers=alice_hdrs, json_body={"label": "제과", "knowledge_type": "real", "is_public": True})
    assert r_pastry.status_code == 201, r_pastry.text
    pastry_num = r_pastry.json()["knowledge_base"]["number"]

    # Seed one entity in Reverse: 1999 and Sachertorte in 제과, and look up Bob's private personal KB number for B1 check.
    conn = dbm.connect_existing(w.settings.db_file)
    try:
        rev_kb_id = int(conn.execute("SELECT id FROM knowledge_bases WHERE number=?", (ids.parse_public_id(rev_num),)).fetchone()["id"])
        pastry_kb_id = int(conn.execute("SELECT id FROM knowledge_bases WHERE number=?", (ids.parse_public_id(pastry_num),)).fetchone()["id"])
        bob_pkb_num = ids.format_public_id(int(conn.execute("SELECT number FROM knowledge_bases WHERE account_id=? AND is_personal=1", (w.bob_id,)).fetchone()["number"]))

        dbm.insert_document(conn, Document(id="doc_rev_api", url="https://example.com/rev-api", title="Vienna Scene", raw_text="Sachertorte clue", source_type="web", content_hash="h_rev_api", fetched_at=100.0), kb_id=rev_kb_id)
        dbm.upsert_entity(conn, Entity(id="ent_rev_clue", type="Concept", name="Sachertorte Clue", observations=["Fictional clue"], sources=["doc_rev_api"]), kb_id=rev_kb_id, commit=False)
        dbm.insert_document(conn, Document(id="doc_pastry_api", url="https://example.com/pastry-api", title="Sachertorte", raw_text="Real Viennese cake", source_type="web", content_hash="h_pastry_api", fetched_at=100.0), kb_id=pastry_kb_id)
        dbm.upsert_entity(conn, Entity(id="ent_pastry_sacher", type="Concept", name="Sachertorte", observations=["Real 1832 Viennese chocolate cake"], sources=["doc_pastry_api"]), kb_id=pastry_kb_id, commit=False)
        conn.commit()
    finally:
        conn.close()

    # 1. GET /api/v1/kbs/{rev_num}/layers returns available_kbs including 제과, excluding self and Bob's private personal KB.
    r_list = _call(w.client, "GET", f"/api/v1/kbs/{rev_num}/layers", headers=alice_hdrs)
    assert r_list.status_code == 200, r_list.text
    list_body = LayerSubscriptionListResponse.model_validate(r_list.json())
    avail_nums = {kb.kb_number for kb in list_body.available_kbs}
    assert pastry_num in avail_nums
    assert rev_num not in avail_nums
    assert bob_pkb_num not in avail_nums

    # 2. Self-subscription (422) and subscribing to Bob's private personal KB (B1: 403/404) are blocked.
    r_self = _call(w.client, "POST", f"/api/v1/kbs/{rev_num}/layers", headers=alice_hdrs, json_body={"target_kb_number": rev_num})
    assert r_self.status_code == 422, r_self.text
    r_b1 = _call(w.client, "POST", f"/api/v1/kbs/{rev_num}/layers", headers=alice_hdrs, json_body={"target_kb_number": bob_pkb_num})
    assert r_b1.status_code in (403, 404), r_b1.text

    # 3. Direct KB subscription Reverse: 1999 -> 제과 succeeds (target_kind="kb").
    r_sub = _call(w.client, "POST", f"/api/v1/kbs/{rev_num}/layers", headers=alice_hdrs, json_body={"target_kb_number": pastry_num, "auto_ground_ingest": True})
    assert r_sub.status_code == 201, r_sub.text
    sub_item = r_sub.json()["subscription"]
    assert sub_item["target_kind"] == "kb"
    assert sub_item["target_kb_number"] == pastry_num
    assert sub_item["target_theme_number"] is None

    # 4. based_on_real bridge succeeds (201); same_subject_cross_layer blocked by CB4 (422).
    r_bad_br = _call(w.client, "POST", f"/api/v1/kbs/{rev_num}/bridges", headers=alice_hdrs, json_body={"source_entity_id": "ent_rev_clue", "target_kb_number": pastry_num, "target_entity_id": "ent_pastry_sacher", "bridge_kind": "same_subject_cross_layer", "source_document_id": "doc_rev_api"})
    assert r_bad_br.status_code == 422, r_bad_br.text
    assert r_bad_br.json()["error"]["code"] == "bridge_kind_worldview_mismatch"

    r_br = _call(w.client, "POST", f"/api/v1/kbs/{rev_num}/bridges", headers=alice_hdrs, json_body={"source_entity_id": "ent_rev_clue", "target_kb_number": pastry_num, "target_entity_id": "ent_pastry_sacher", "bridge_kind": "based_on_real", "source_document_id": "doc_rev_api"})
    assert r_br.status_code == 201, r_br.text
    assert r_br.json()["bridge"]["target_kind"] == "kb"
    assert r_br.json()["bridge"]["target_kb_number"] == pastry_num

    # 5. Graph ?layers=1 renders direct-KB portal layer cleanly.
    r_graph = _call(w.client, "GET", f"/api/v1/kbs/{rev_num}/graph?layers=1", headers=alice_hdrs)
    assert r_graph.status_code == 200, r_graph.text
    g_body = GraphResponse.model_validate(r_graph.json()).model_dump()
    portal_layers = g_body.get("layers") or []
    assert any(layer.get("target_kind") == "kb" and layer.get("target_kb_number") == pastry_num and layer.get("layer_key") == f"kb:{pastry_num}" for layer in portal_layers)

    # 6. DELETE /api/v1/kbs/{rev_num}/layers/{pastry_num} deletes direct-KB subscription cleanly.
    r_del = _call(w.client, "DELETE", f"/api/v1/kbs/{rev_num}/layers/{pastry_num}", headers=alice_hdrs)
    assert r_del.status_code == 200, r_del.text
    assert r_del.json()["deleted"] is True and r_del.json()["target_kind"] == "kb" and r_del.json()["target_kb_number"] == pastry_num

    r_after = _call(w.client, "GET", f"/api/v1/kbs/{rev_num}/layers", headers=alice_hdrs)
    assert r_after.status_code == 200 and r_after.json()["subscriptions"] == []


def test_phase4_global_auto_theme_graph_theme_scope_and_fork_retirement(cl_world: _CrossLayerWorld) -> None:
    w = cl_world
    alice_hdrs = _cookie(w.alice_session)

    # Create a fictional KB subscribed to nothing & a sibling fictional KB in fic_theme, plus a public real KB.
    r_fic_a = _call(w.client, "POST", "/api/v1/kbs", headers=alice_hdrs, json_body={"label": "Phase4 Lore A", "knowledge_type": "fictional", "is_public": True})
    assert r_fic_a.status_code == 201, r_fic_a.text
    fic_a_num = r_fic_a.json()["knowledge_base"]["number"]

    r_fic_b = _call(w.client, "POST", "/api/v1/kbs", headers=alice_hdrs, json_body={"label": "Phase4 Lore B", "knowledge_type": "fictional", "is_public": True})
    assert r_fic_b.status_code == 201, r_fic_b.text
    fic_b_num = r_fic_b.json()["knowledge_base"]["number"]

    conn = dbm.connect_existing(w.settings.db_file)
    try:
        fic_a_id = int(conn.execute("SELECT id FROM knowledge_bases WHERE number=?", (ids.parse_public_id(fic_a_num),)).fetchone()["id"])
        fic_b_id = int(conn.execute("SELECT id FROM knowledge_bases WHERE number=?", (ids.parse_public_id(fic_b_num),)).fetchone()["id"])
        themes_store.add_theme_member(conn, theme_id=w.fic_theme_id, kb_id=fic_a_id, source="admin")
        themes_store.add_theme_member(conn, theme_id=w.fic_theme_id, kb_id=fic_b_id, source="admin")

        dbm.insert_document(conn, Document(id="doc_p4_real", url="https://example.com/p4r", title="Sacher Canon", raw_text="Sachertorte"), kb_id=w.shared_real_id)
        dbm.upsert_entity(conn, Entity(id="ent_p4_r_sacher", type="Concept", name="Sachertorte", observations=["Real 1832 Viennese chocolate cake."], sources=["doc_p4_real"]), kb_id=w.shared_real_id, commit=False)
        dbm.upsert_entity(conn, Entity(id="ent_p4_r_arch", type="Concept", name="Flying Buttress", observations=["Real Gothic arch."], sources=["doc_p4_real"]), kb_id=w.shared_real_id, commit=False)

        dbm.insert_document(conn, Document(id="doc_p4_a", url="https://example.com/p4a", title="Lore A", raw_text="Sachertorte and Flying Buttress"), kb_id=fic_a_id)
        dbm.upsert_entity(conn, Entity(id="ent_p4_a_sacher", type="Concept", name="Sachertorte", observations=["Fic clue"], sources=["doc_p4_a"]), kb_id=fic_a_id, commit=False)
        dbm.upsert_entity(conn, Entity(id="ent_p4_a_arch", type="Concept", name="Buttress Clue", observations=["Fic arch clue"], sources=["doc_p4_a"]), kb_id=fic_a_id, commit=False)

        dbm.insert_document(conn, Document(id="doc_p4_b", url="https://example.com/p4b", title="Lore B", raw_text="Flying Buttress"), kb_id=fic_b_id)
        dbm.upsert_entity(conn, Entity(id="ent_p4_b_arch", type="Concept", name="Buttress Clue", observations=["Sibling arch clue"], sources=["doc_p4_b"]), kb_id=fic_b_id, commit=False)
        conn.commit()
    finally:
        conn.close()

    # 1. GET /api/v1/kbs/{fic_a_num}/graph?layers=1 returns global_real_auto bridge with 0 manual setup.
    r_g1 = _call(w.client, "GET", f"/api/v1/kbs/{fic_a_num}/graph?layers=1", headers=alice_hdrs)
    assert r_g1.status_code == 200, r_g1.text
    g1_bridges = GraphResponse.model_validate(r_g1.json()).model_dump()["bridges"]
    auto_br = next((b for b in g1_bridges if b["origin"] == "global_real_auto" and b["resolved_target_entity_id"] == "ent_p4_r_sacher"), None)
    assert auto_br is not None

    # 2. POST /api/v1/kbs/{fic_a_num}/bridges with scope="theme" creates 1 theme_layer_bridge row and projects to sibling fic_b.
    r_th_br = _call(w.client, "POST", f"/api/v1/kbs/{fic_a_num}/bridges", headers=alice_hdrs, json_body={"source_entity_id": "ent_p4_a_arch", "target_kb_number": w.shared_real_number, "target_entity_id": "ent_p4_r_arch", "bridge_kind": "based_on_real", "source_document_id": "doc_p4_a", "scope": "theme"})
    assert r_th_br.status_code == 201, r_th_br.text
    assert r_th_br.json()["bridge"]["id"].startswith("tbr_")

    r_gb = _call(w.client, "GET", f"/api/v1/kbs/{fic_b_num}/graph?layers=1", headers=alice_hdrs)
    assert r_gb.status_code == 200, r_gb.text
    gb_bridges = GraphResponse.model_validate(r_gb.json()).model_dump()["bridges"]
    assert any(b["origin"] == "theme_inherited" and b["source_entity_id"] == "ent_p4_b_arch" and b["resolved_target_entity_id"] == "ent_p4_r_arch" for b in gb_bridges)

    # 3. GET /api/v1/themes/{fic_theme_number}/graph?layers=1 includes layers and bridges.
    r_tg = _call(w.client, "GET", f"/api/v1/themes/{w.fic_theme_number}/graph?layers=1", headers=alice_hdrs)
    assert r_tg.status_code == 200, r_tg.text
    tg_json = r_tg.json()
    assert len(tg_json.get("layers") or []) >= 1
    assert any(b["resolved_target_entity_id"] == "ent_p4_r_sacher" for b in (tg_json.get("bridges") or []))

    # 4. DELETE /api/v1/kbs/{fic_a_num}/bridges/{virtual_id}?reject=true hides the virtual bridge.
    r_rej = _call(w.client, "DELETE", f"/api/v1/kbs/{fic_a_num}/bridges/{auto_br['id']}?reject=true", headers=alice_hdrs)
    assert r_rej.status_code == 200, r_rej.text
    r_g2 = _call(w.client, "GET", f"/api/v1/kbs/{fic_a_num}/graph?layers=1", headers=alice_hdrs)
    assert r_g2.status_code == 200
    assert not any(b["id"] == auto_br["id"] for b in (r_g2.json().get("bridges") or []))

    # 5. Retired POST /kb/{number}/forks returns 404/405.
    r_fork = _call(w.client, "POST", f"/kb/{fic_a_num}/forks", headers=alice_hdrs, json_body={})
    assert r_fork.status_code in (404, 405)


def test_mcp_layer_list_supports_direct_kb_subscriptions(cl_world: _CrossLayerWorld) -> None:
    """layer_list serializes direct-KB subscriptions alongside theme subscriptions without crashing on target_theme_id=None."""
    w = cl_world
    alice_hdrs = _cookie(w.alice_session)
    r_sub = _call(w.client, "POST", "/api/v1/kbs/personal/layers", headers=alice_hdrs, json_body={"target_theme_number": w.fic_theme_number})
    assert r_sub.status_code == 201, r_sub.text
    assert w.client.post("/api/v1/kbs/personal/layers", json={"target_kb_number": w.shared_real_number, "auto_ground_ingest": True}, headers=alice_hdrs).status_code == 201

    res = _mcp(w.client, w.alice_readonly_bearer, "layer_list", {"kb": "personal"})
    subs = res["subscriptions"]
    assert len(subs) == 2
    by_kind = {s["target_kind"]: s for s in subs}
    assert by_kind["theme"]["theme_number"] == w.fic_theme_number
    assert by_kind["theme"]["canonical_kb_number"] == w.shared_fic_number
    assert by_kind["kb"]["theme_number"] is None
    assert by_kind["kb"]["target_kb_number"] == w.shared_real_number
    assert by_kind["kb"]["canonical_kb_number"] == w.shared_real_number
    assert by_kind["kb"]["resolution_source"] == "direct_kb"
    assert by_kind["kb"]["auto_ground_ingest"] is True


def test_extract_submit_real_entity_commits_a_mention_bridge(cl_world: _CrossLayerWorld) -> None:
    """A `real` entity of a personal KB passes the dry run and commits a Mention bridge via extract_submit: the source worldview of a bridge is the worldview of its source entity (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 12)."""
    w = cl_world
    alice_hdrs = _cookie(w.alice_session)
    conn = dbm.connect_existing(w.settings.db_file)
    try:
        conn.execute("UPDATE knowledge_bases SET effective_knowledge_type='fictional' WHERE id=?", (w.alice_personal_id,))
        conn.commit()
    finally:
        conn.close()

    r_sub = _call(w.client, "POST", "/api/v1/kbs/personal/layers", headers=alice_hdrs, json_body={"target_theme_number": w.fic_theme_number})
    assert r_sub.status_code == 201, r_sub.text
    staged = _mcp(w.client, w.alice_write_bearer, "extract_stage", {"text": "Real-world developer commentary analyzing Vesper in Chronicle 1999.", "title": "Vesper Commentary"})
    doc_id = staged["document_id"]
    claimed = _mcp(w.client, w.alice_write_bearer, "extract_claim", {"document_id": doc_id})
    payload = {
        "schema_version": "agent-extract-v4",
        "model": "gemini-3.8-flash",
        "summary": "Real-world developer commentary on Vesper from Chronicle 1999.",
        "detail": "= Vesper Commentary\n\n== Overview\n\nReal-world developer commentary analyzing Vesper in Chronicle 1999.",
        "key_claims": ["The developer commentary discusses Vesper."],
        "entities": [
            {
                "name": "Vesper Analysis",
                "type": "Concept",
                "worldview": "real",
                "observations": ["Commentary analyzing the fictional character Vesper."],
                "aliases": [],
                "bridge_targets": [
                    {
                        "bridge_kind": "discusses_fictional",
                        "target_theme_number": w.fic_theme_number,
                        "target_entity_id": "ent_f_vesper",
                    }
                ],
            }
        ],
        "relations": [],
    }

    dry = _mcp(w.client, w.alice_write_bearer, "extract_submit", {"document_id": doc_id, "claim_token": claimed["claim_token"], "expected_content_hash": claimed["expected_content_hash"], "payload": payload, "dry_run": True})
    assert dry["ok"] is True, dry

    committed = _mcp(w.client, w.alice_write_bearer, "extract_submit", {"document_id": doc_id, "claim_token": claimed["claim_token"], "expected_content_hash": claimed["expected_content_hash"], "payload": payload, "dry_run": False})
    assert committed["ok"] is True and committed["committed"] is True, committed

    bridges = _mcp(w.client, w.alice_readonly_bearer, "bridge_list", {"kb": "personal"})
    assert any(b["bridge_kind"] == "discusses_fictional" and b["target_entity_id"] == "ent_f_vesper" for b in bridges["bridges"])
