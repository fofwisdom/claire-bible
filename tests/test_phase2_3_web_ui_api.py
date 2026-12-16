"""Integration tests for Phase 2/3 Web UI backend routes: canonical theme KBs, TBox reconcile, contradiction resolution, TBox schema, enriched graph edges, and console layer hosts."""

from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.testclient import TestClient

from claire.api import server
from claire.core import ids
from claire.core.config import Settings
from claire.ontology.base import Document, Entity, Relation
from claire.ontology.tbox import CLASSES, RELATIONS
from claire.store import accounts as accounts_store
from claire.store import auth_db
from claire.store import db as dbm
from claire.store import inference as tbox_inference
from claire.store import permalinks, themes as themes_store
from claire.store.knowledge_base import KnowledgeBaseInfo, KnowledgeBaseManager
from claire.store.secrets import reset_secret_service
from tests.auth_helpers import bearer_headers

PUBLIC_URL = "http://127.0.0.1:8765"
SHARED_REAL_ID = 11
SHARED_FIC_ID = 12
ALICE_PERSONAL_ID = 20
SHARED_REAL_NUM = ids.format_public_id((1 << 56) | SHARED_REAL_ID)
SHARED_FIC_NUM = ids.format_public_id((1 << 56) | SHARED_FIC_ID)
ALICE_PERSONAL_NUM = ids.format_public_id((2 << 56) | ALICE_PERSONAL_ID)


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch):
    reset_secret_service()
    for key in list(os.environ):
        if key.startswith("CLAIRE_"):
            monkeypatch.delenv(key, raising=False)
    yield
    reset_secret_service()


def _upsert_account(conn: sqlite3.Connection, account_id: int, username: str, *, role: str = "member") -> None:
    now = time.time()
    conn.execute(
        "INSERT INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) VALUES (?, ?, ?, ?, 'active', ?, 1, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET username=excluded.username, role=excluded.role, status='active'",
        (account_id, (1 << 57) + account_id, username, role, username.capitalize(), now, now, now),
    )


def _insert_kb(conn: sqlite3.Connection, kb_id: int, number: int, label: str, *, account_id: int | None, is_personal: bool, knowledge_type: str | None) -> None:
    now = time.time()
    conn.execute(
        "INSERT INTO knowledge_bases (id, seq, number, label, description, icon, is_personal, is_public, account_id, created_at, updated_at, state, knowledge_type, effective_knowledge_type) VALUES (?, ?, ?, ?, '', 'KB', ?, 1, ?, ?, ?, 'active', ?, ?)",
        (kb_id, kb_id, number, label, int(is_personal), account_id, now, now, knowledge_type, knowledge_type or "real"),
    )


@pytest.fixture
def api_env(tmp_path: Path) -> Any:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    db_file = data_dir / "claire.db"
    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
        accounts_store.AccountStore(conn).complete_setup(1, username="admin_p23", display_name="Admin")
        _upsert_account(conn, 2, "alice_p23", role="member")
        accounts_store.AccountStore(conn).set_setting("mode", "network", updated_by=1)
        _insert_kb(conn, SHARED_REAL_ID, (1 << 56) | SHARED_REAL_ID, "Real Shared Research", account_id=None, is_personal=False, knowledge_type="real")
        _insert_kb(conn, SHARED_FIC_ID, (1 << 56) | SHARED_FIC_ID, "Fictional Shared Lore", account_id=None, is_personal=False, knowledge_type="fictional")
        _insert_kb(conn, ALICE_PERSONAL_ID, (2 << 56) | ALICE_PERSONAL_ID, "Alice Personal", account_id=2, is_personal=True, knowledge_type=None)
        conn.execute("INSERT INTO kb_memberships (kb_id, account_id, public_id, role, state, requested_at, decided_at) VALUES (?, 1, 9001, 'moderator', 'active', 1, 1)", (SHARED_REAL_ID,))
        conn.execute("INSERT INTO kb_memberships (kb_id, account_id, public_id, role, state, requested_at, decided_at) VALUES (?, 1, 9002, 'moderator', 'active', 1, 1)", (SHARED_FIC_ID,))

        # Seed two themes (real and fictional, plus a merged theme).
        real_theme = themes_store.create_theme(conn, label="Real Engineering", knowledge_type="real")
        fic_theme = themes_store.create_theme(conn, label="Fantasy Lore", knowledge_type="fictional")
        merged_theme = themes_store.create_theme(conn, label="Merged Real Theme", knowledge_type="real")
        themes_store.update_theme(conn, int(merged_theme["id"]), state="merged", merged_into_theme_id=int(real_theme["id"]))
        themes_store.add_theme_member(conn, theme_id=int(real_theme["id"]), kb_id=SHARED_REAL_ID, source="admin", pinned=True)
        themes_store.add_theme_member(conn, theme_id=int(fic_theme["id"]), kb_id=SHARED_FIC_ID, source="admin", pinned=True)

        # Seed shared KB entities, relations, propositions, evidence, and permalink for contradiction + graph tests.
        dbm.insert_document(conn, Document(id="doc_r1", url="https://example.org/r1", title="Core Design Doc", raw_text="AlphaTool integrates_with BetaTool. AlphaTool part_of BetaTool.", source_type="web", content_hash="h_r1"), kb_id=SHARED_REAL_ID)
        permalinks.ensure_document(conn, "doc_r1", SHARED_REAL_ID)
        dbm.upsert_entity(conn, Entity(id="ent_alpha", type="Tool", name="AlphaTool", sources=["doc_r1"]), kb_id=SHARED_REAL_ID)
        dbm.upsert_entity(conn, Entity(id="ent_beta", type="Tool", name="BetaTool", sources=["doc_r1"]), kb_id=SHARED_REAL_ID)
        dbm.upsert_relation(conn, Relation(id="rel_int", type="integrates_with", source_id="ent_alpha", target_id="ent_beta", sources=["doc_r1"]), kb_id=SHARED_REAL_ID, origin="asserted", commit=False)
        dbm.upsert_relation(conn, Relation(id="rel_part", type="part_of", source_id="ent_alpha", target_id="ent_beta", sources=["doc_r1"]), kb_id=SHARED_REAL_ID, origin="asserted", commit=False)
        dbm.upsert_relation(conn, Relation(id="rel_comp", type="competes_with", source_id="ent_alpha", target_id="ent_beta", sources=["doc_r1"]), kb_id=SHARED_REAL_ID, origin="asserted", commit=False)
        prop_part = dbm.upsert_proposition(
            conn,
            kb_id=SHARED_REAL_ID,
            subject_entity_id="ent_alpha",
            predicate="part_of",
            object_entity_id="ent_beta",
            origin="asserted",
            confidence=0.92,
            commit=False,
        )
        dbm.add_proposition_evidence(conn, proposition_id=prop_part["id"], kb_id=SHARED_REAL_ID, document_id="doc_r1", quote="AlphaTool part_of BetaTool.", commit=False)
        prop_comp = dbm.upsert_proposition(
            conn,
            kb_id=SHARED_REAL_ID,
            subject_entity_id="ent_alpha",
            predicate="competes_with",
            object_entity_id="ent_beta",
            origin="asserted",
            confidence=0.88,
            commit=False,
        )
        dbm.add_proposition_evidence(conn, proposition_id=prop_comp["id"], kb_id=SHARED_REAL_ID, document_id="doc_r1", quote="AlphaTool competes_with BetaTool.", commit=False)

        # Seed personal KB relation for root /@{username}/graph edge metadata verification.
        dbm.insert_document(conn, Document(id="doc_admin_p", url="https://example.org/p1", title="Admin Personal Doc", raw_text="PersA integrates_with PersB", source_type="web", content_hash="h_admin_p"), kb_id=0)
        dbm.upsert_entity(conn, Entity(id="ent_pa", type="Tool", name="PersA", sources=["doc_admin_p"]), kb_id=0)
        dbm.upsert_entity(conn, Entity(id="ent_pb", type="Tool", name="PersB", sources=["doc_admin_p"]), kb_id=0)
        dbm.upsert_relation(conn, Relation(id="rel_p_int", type="integrates_with", source_id="ent_pa", target_id="ent_pb", sources=["doc_admin_p"]), kb_id=0, origin="asserted", commit=False)
        tbox_inference.reconcile_kb(conn, kb_id=0, dry_run=False, max_hops=2)

        # Seed private contradiction in Alice's personal KB to verify B4 privacy isolation.
        dbm.insert_document(conn, Document(id="doc_alice", url="https://example.org/alice", title="Alice Secret Diary", raw_text="SecretX part_of SecretY", source_type="web", content_hash="h_alice"), kb_id=ALICE_PERSONAL_ID)
        dbm.upsert_entity(conn, Entity(id="ent_sx", type="Tool", name="AliceSecretX", sources=["doc_alice"]), kb_id=ALICE_PERSONAL_ID)
        dbm.upsert_entity(conn, Entity(id="ent_sy", type="Tool", name="AliceSecretY", sources=["doc_alice"]), kb_id=ALICE_PERSONAL_ID)
        prop_alice_1 = dbm.upsert_proposition(conn, kb_id=ALICE_PERSONAL_ID, subject_entity_id="ent_sx", predicate="part_of", object_entity_id="ent_sy", origin="asserted", confidence=0.9, commit=False)
        dbm.add_proposition_evidence(conn, proposition_id=prop_alice_1["id"], kb_id=ALICE_PERSONAL_ID, document_id="doc_alice", quote="SecretX part_of SecretY", commit=False)
        prop_alice_2 = dbm.upsert_proposition(conn, kb_id=ALICE_PERSONAL_ID, subject_entity_id="ent_sx", predicate="competes_with", object_entity_id="ent_sy", origin="asserted", confidence=0.9, commit=False)
        dbm.add_proposition_evidence(conn, proposition_id=prop_alice_2["id"], kb_id=ALICE_PERSONAL_ID, document_id="doc_alice", quote="SecretX competes_with SecretY", commit=False)
        tbox_inference.detect_and_tag_contradictions(conn, kb_id=ALICE_PERSONAL_ID, dry_run=False, commit=False)
        conn.commit()
    finally:
        conn.close()

    auth_db.connect_auth_db(auth_db.auth_db_path(data_dir)).close()
    settings = Settings(_env_file=None, CLAIRE_DB_PATH=str(db_file), CLAIRE_PROVIDER="mock", CLAIRE_ENVIRONMENT="development", CLAIRE_FQDN=PUBLIC_URL)
    KnowledgeBaseManager(settings).reload()
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="mock")))
    client = TestClient(app, base_url=PUBLIC_URL)

    admin_headers = {**bearer_headers(db_file, account_id=1, scope="owner"), "Origin": PUBLIC_URL}
    alice_headers = {**bearer_headers(db_file, account_id=2, scope="owner"), "Origin": PUBLIC_URL}
    return SimpleNamespace(
        client=client,
        db_file=db_file,
        data_dir=data_dir,
        admin=admin_headers,
        alice=alice_headers,
        real_theme_number=ids.format_public_id(int(real_theme["number"])),
        fic_theme_number=ids.format_public_id(int(fic_theme["number"])),
        merged_theme_number=ids.format_public_id(int(merged_theme["number"])),
        prop_part_id=prop_part["id"],
        prop_comp_id=prop_comp["id"],
        prop_alice_id=prop_alice_1["id"],
    )


def _latest_audit(data_dir: Path, action: str) -> dict[str, Any] | None:
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
    try:
        rows = auth_db.list_admin_audit(auth_conn, limit=50)
        return next((r for r in rows if r["action"] == action), None)
    finally:
        auth_conn.close()


def test_theme_canonical_kb_set_clear_and_fail_closed_guards(api_env: Any) -> None:
    c = api_env.client
    th_num = api_env.real_theme_number

    # Non-admin caller receives 404.
    assert c.patch(f"/api/admin/themes/{th_num}", headers=api_env.alice, json={"canonical_kb_number": SHARED_REAL_NUM}).status_code == 404

    # Initial GET includes canonical_kb_number: None.
    list_res = c.get("/api/admin/themes", headers=api_env.admin)
    assert list_res.status_code == 200
    real_th = next(t for t in list_res.json()["themes"] if t["number"] == th_num)
    assert real_th["canonical_kb_number"] is None

    # Fail-closed checks: bad format, internal ID, personal KB, missing KB, worldview mismatch, merged theme.
    assert c.patch(f"/api/admin/themes/{th_num}", headers=api_env.admin, json={"canonical_kb_number": "not-a-number"}).json()["error"] == "invalid_canonical_kb"
    assert c.patch(f"/api/admin/themes/{th_num}", headers=api_env.admin, json={"canonical_kb_number": str(SHARED_REAL_ID)}).json()["error"] == "invalid_canonical_kb"
    assert c.patch(f"/api/admin/themes/{th_num}", headers=api_env.admin, json={"canonical_kb_number": ALICE_PERSONAL_NUM}).json()["error"] == "invalid_canonical_kb"
    assert c.patch(f"/api/admin/themes/{th_num}", headers=api_env.admin, json={"canonical_kb_number": ids.format_public_id((9 << 56) | 999)}).status_code == 404
    mismatch = c.patch(f"/api/admin/themes/{th_num}", headers=api_env.admin, json={"canonical_kb_number": SHARED_FIC_NUM})
    assert mismatch.status_code == 422
    assert mismatch.json()["error"] == "canonical_kb_worldview_mismatch"
    merged_res = c.patch(f"/api/admin/themes/{api_env.merged_theme_number}", headers=api_env.admin, json={"canonical_kb_number": SHARED_REAL_NUM})
    assert merged_res.status_code == 409
    assert merged_res.json()["error"] == "theme_merged"

    # Valid set succeeds, updates GET output, and records admin_audit.
    set_res = c.patch(f"/api/admin/themes/{th_num}", headers=api_env.admin, json={"canonical_kb_number": SHARED_REAL_NUM})
    assert set_res.status_code == 200
    assert set_res.json()["canonical_kb_number"] == SHARED_REAL_NUM
    assert set_res.json()["theme"]["canonical_kb_number"] == SHARED_REAL_NUM
    audit_entry = _latest_audit(api_env.data_dir, "theme_canonical_kb")
    assert audit_entry is not None
    assert audit_entry["detail"]["canonical_kb_number"] == SHARED_REAL_NUM

    # Clear with null resets canonical_kb_number to None.
    clr_res = c.patch(f"/api/admin/themes/{th_num}", headers=api_env.admin, json={"canonical_kb_number": None})
    assert clr_res.status_code == 200
    assert clr_res.json()["canonical_kb_number"] is None


def test_tbox_reconcile_overview_and_proposition_resolution_endpoints(api_env: Any) -> None:
    c = api_env.client

    # Non-admin and cross-origin CSRF guards.
    assert c.get("/api/admin/graph/tbox/schema", headers=api_env.alice).status_code == 404
    assert c.post("/api/admin/graph/tbox/reconcile", headers=api_env.alice, json={"kb": "all"}).status_code == 404
    assert c.patch(f"/api/admin/graph/propositions/{api_env.prop_part_id}", headers=api_env.alice, json={"kb": SHARED_REAL_NUM, "action": "retract"}).status_code == 404
    assert c.post("/api/admin/graph/tbox/reconcile", headers={**api_env.admin, "Origin": "https://evil.example"}, json={"kb": "all"}).status_code == 403
    assert c.patch(f"/api/admin/graph/propositions/{api_env.prop_part_id}", headers={**api_env.admin, "Origin": "https://evil.example"}, json={"kb": SHARED_REAL_NUM, "action": "retract"}).status_code == 403

    # TBox schema exposes all 19 classes and 14 relations.
    head_schema = c.head("/api/admin/graph/tbox/schema", headers=api_env.admin)
    assert head_schema.status_code == 200
    schema_res = c.get("/api/admin/graph/tbox/schema", headers=api_env.admin)
    assert schema_res.status_code == 200
    schema = schema_res.json()
    assert schema["version"] == "tbox-v2"
    assert len(schema["classes"]) == len(CLASSES) == 19
    assert len(schema["relations"]) == len(RELATIONS) == 14
    agent_cls = next(cls for cls in schema["classes"] if cls["name"] == "Agent")
    assert "Work" in agent_cls["disjoint_with"]
    part_of_rel = next(rel for rel in schema["relations"] if rel["name"] == "part_of")
    assert part_of_rel["transitive"] is True
    assert "competes_with" in part_of_rel["disjoint_with"]

    # Fail-closed checks on tbox/reconcile.
    assert c.post("/api/admin/graph/tbox/reconcile", headers=api_env.admin, json={"kb": ALICE_PERSONAL_NUM, "dry_run": True}).status_code == 404
    assert c.post("/api/admin/graph/tbox/reconcile", headers=api_env.admin, json={"kb": SHARED_REAL_NUM, "max_hops": 4}).status_code == 400

    # Dry-run reconcile writes no changes and records no audit entry.
    dry_res = c.post("/api/admin/graph/tbox/reconcile", headers=api_env.admin, json={"kb": SHARED_REAL_NUM, "max_hops": 2, "dry_run": True})
    assert dry_res.status_code == 200
    dry_json = dry_res.json()
    assert dry_json["dry_run"] is True
    assert dry_json["applied"] is False
    assert dry_json["symmetry_added"] >= 1
    assert dry_json["contradictions_found"] >= 1
    assert _latest_audit(api_env.data_dir, "graph_tbox_reconcile") is None

    # Apply reconcile for all KBs: B4 privacy filter hides Alice's personal KB from per_kb, and audit logs execution.
    apply_all = c.post("/api/admin/graph/tbox/reconcile", headers=api_env.admin, json={"kb": "all", "max_hops": 3, "dry_run": False})
    assert apply_all.status_code == 200
    apply_json = apply_all.json()
    assert apply_json["applied"] is True
    assert apply_json["max_hops"] == 3
    assert all(int(item["kb_id"]) != ALICE_PERSONAL_ID for item in apply_json["per_kb"])
    assert _latest_audit(api_env.data_dir, "graph_tbox_reconcile") is not None

    # Overview includes enriched contradiction evidence with /silvercord/{token} URL, and never leaks Alice's private data.
    ov_res = c.get("/api/admin/graph/overview", headers=api_env.admin)
    assert ov_res.status_code == 200
    assert "AliceSecretX" not in ov_res.text
    ov = ov_res.json()
    shared_groups = [g for g in ov["contradictions"] if g["kb"] == SHARED_REAL_NUM]
    assert len(shared_groups) >= 1
    group = shared_groups[0]
    assert group["kb_label"] == "Real Shared Research"
    assert group["kb_url"].endswith(f"/kb/{SHARED_REAL_NUM}/")
    prop_part_item = next(p for p in group["propositions"] if p["id"] == api_env.prop_part_id)
    assert prop_part_item["subject"] == "AlphaTool"
    assert prop_part_item["object"] == "BetaTool"
    assert prop_part_item["evidence"][0]["document_title"] == "Core Design Doc"
    assert prop_part_item["evidence"][0]["document_url"].startswith("/silvercord/")

    # Personal KB /@admin_p23/graph also includes inferred edge metadata and sources.
    pers_graph = c.get("/@admin_p23/graph", headers=api_env.admin)
    assert pers_graph.status_code == 200
    pers_edges = pers_graph.json()["edges"]
    pers_sym = next(e for e in pers_edges if e["from"] == "ent_pb" and e["to"] == "ent_pa" and e["label"] == "integrates_with")
    assert pers_sym["inferred"] is True
    assert pers_sym["origin"] == "rule_inferred"
    assert pers_sym["rule_id"] == "RULE_SYMMETRY"
    assert isinstance(pers_sym["sources"], list)

    # Workspace /kb/{num}/graph includes inferred edge metadata and sources.
    ws_graph = c.get(f"/kb/{SHARED_REAL_NUM}/graph", headers=api_env.admin)
    assert ws_graph.status_code == 200
    edges = ws_graph.json()["edges"]
    sym_edge = next(e for e in edges if e["from"] == "ent_beta" and e["to"] == "ent_alpha" and e["label"] == "integrates_with")
    assert sym_edge["inferred"] is True
    assert sym_edge["origin"] == "rule_inferred"
    assert sym_edge["rule_id"] == "RULE_SYMMETRY"
    assert isinstance(sym_edge["sources"], list)
    part_edge = next(e for e in edges if e["from"] == "ent_alpha" and e["to"] == "ent_beta" and e["label"] == "part_of")
    assert part_edge["inferred"] is False
    assert part_edge["contradiction_group_id"] is not None
    assert "doc_r1" in part_edge["sources"]

    # Fail-closed temporal validation (invalid string, reversed bounds, other KB, unknown action, kb="all").
    assert c.patch(f"/api/admin/graph/propositions/{api_env.prop_part_id}", headers=api_env.admin, json={"kb": SHARED_REAL_NUM, "action": "update_temporal", "valid_from": "bad-date", "valid_to": None}).json()["error"] == "invalid_temporal_bounds"
    assert c.patch(f"/api/admin/graph/propositions/{api_env.prop_part_id}", headers=api_env.admin, json={"kb": SHARED_REAL_NUM, "action": "update_temporal", "valid_from": "2025-01-01", "valid_to": "2024-01-01"}).json()["error"] == "invalid_temporal_bounds"
    assert c.patch(f"/api/admin/graph/propositions/{api_env.prop_alice_id}", headers=api_env.admin, json={"kb": ALICE_PERSONAL_NUM, "action": "retract"}).status_code == 404
    assert c.patch(f"/api/admin/graph/propositions/{api_env.prop_part_id}", headers=api_env.admin, json={"kb": "all", "action": "retract"}).status_code == 400
    assert c.patch(f"/api/admin/graph/propositions/{api_env.prop_part_id}", headers=api_env.admin, json={"kb": SHARED_REAL_NUM, "action": "delete"}).status_code == 400

    # Set non-overlapping temporal intervals to resolve contradiction without deleting propositions.
    p1 = c.patch(f"/api/admin/graph/propositions/{api_env.prop_part_id}", headers=api_env.admin, json={"kb": SHARED_REAL_NUM, "action": "update_temporal", "valid_from": "2020-01-01", "valid_to": "2021-12-31"})
    assert p1.status_code == 200
    p2 = c.patch(f"/api/admin/graph/propositions/{api_env.prop_comp_id}", headers=api_env.admin, json={"kb": SHARED_REAL_NUM, "action": "update_temporal", "valid_from": "2022-01-01", "valid_to": "2023-12-31"})
    assert p2.status_code == 200
    assert p2.json()["remaining_contradictions"] == 0
    assert p2.json()["proposition"]["contradiction_group_id"] is None
    assert _latest_audit(api_env.data_dir, "graph_proposition_update") is not None

    # Retract is non-destructive (A1): sets superseded_at, keeps row, and refuses repeat retract with 404.
    ret_res = c.patch(f"/api/admin/graph/propositions/{api_env.prop_comp_id}", headers=api_env.admin, json={"kb": SHARED_REAL_NUM, "action": "retract"})
    assert ret_res.status_code == 200
    assert ret_res.json()["proposition"]["superseded_at"] is not None
    assert c.patch(f"/api/admin/graph/propositions/{api_env.prop_comp_id}", headers=api_env.admin, json={"kb": SHARED_REAL_NUM, "action": "retract"}).status_code == 404


def test_console_layers_host_markup_wired_on_personal_and_shared_pages(api_env: Any) -> None:
    c = api_env.client

    personal_html = c.get("/settings/kb", headers=api_env.alice)
    assert personal_html.status_code == 200
    assert 'data-layers-park="settings-kb-layers-host"' in personal_html.text
    assert 'id="settings-kb-layers-host"' in personal_html.text
    assert 'data-layers-scope="personal"' in personal_html.text
    assert '/static/js/console_layers.js' in personal_html.text

    from bible.web.pages import inline_bundles

    assert c.get(f"/moderation/kb/{SHARED_REAL_NUM}", headers=api_env.admin).status_code == 404
    shared_html = c.get(f"/syndication?stage=contribute&tab=kb_manage&kb={SHARED_REAL_NUM}", headers=api_env.admin)
    assert shared_html.status_code == 200
    assert 'data-layers-park="settings-kb-manage-layers-host"' in shared_html.text
    assert 'id="settings-kb-manage-layers-host"' in shared_html.text
    assert 'data-layers-scope="shared"' in shared_html.text
    assert 'data-console-host="layers-bridges"' in shared_html.text
    assert "claire:layers-kb" in inline_bundles(shared_html.text)
