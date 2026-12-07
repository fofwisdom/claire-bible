"""Unit and integration tests for M2.4: API v1, legacy server, admin step-up + dual audit, research guard, client extraction spec, and MCP worldview isolation."""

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
from claire.api.v1 import build_v1_openapi_yaml
from claire.api.v1.schemas import ExtractionSpecResponse, KnowledgeBaseSummary, UpdateKnowledgeBaseRequest
from claire.collaboration import worldview
from claire.core import ids
from claire.core.config import Settings
from claire.extract.prompts import PROMPT_VERSION
from claire.federation.knowledge import remote_kbs
from claire.ingest import client_extraction as ce
from claire.ontology.base import Document, Entity
from claire.store import accounts as accounts_store, auth_db, db as dbm, kb_collab, themes as themes_store
from claire.store.knowledge_base import KnowledgeBaseManager
from tests.auth_helpers import issue_oauth_token, issue_session_token

PUBLIC_URL = "http://127.0.0.1:8765"


@dataclass
class _World:
    client: TestClient
    settings: Settings
    admin_id: int
    alice_id: int
    bob_id: int
    admin_session_fresh: str
    admin_session_stale: str
    admin_oauth_write: str
    alice_session_fresh: str
    alice_oauth_write: str
    alice_oauth_readonly: str
    bob_oauth_readonly: str
    alice_personal_id: int
    alice_personal_number: str
    bob_personal_id: int
    bob_personal_number: str
    shared_real_id: int
    shared_real_number: str
    shared_fic_id: int
    shared_fic_number: str
    real_theme_id: int
    real_theme_number: str
    fic_theme_id: int
    fic_theme_number: str
    doc_alice_real_id: str
    doc_alice_fic_id: str
    doc_alice_mixed_id: str
    doc_alice_unhinted_id: str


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
    resp = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
        headers=_bearer(token),
    )
    assert resp.status_code == 200, resp.text
    return json.loads(resp.json()["result"]["content"][0]["text"])


def _seed_doc(conn: Any, *, kb_id: int, doc_id: str, title: str, url: str, worldview_hint: str | None, entity_name: str, entity_id: str) -> None:
    dbm.insert_document(
        conn,
        Document(
            id=doc_id,
            title=title,
            url=url,
            canonical_url=url,
            source_type="web",
            raw_text=f"Source text for {title}",
            content_hash=f"hash_{doc_id}",
            fetched_at=100.0,
        ),
        kb_id=kb_id,
    )
    if worldview_hint is not None:
        conn.execute("UPDATE documents SET worldview_hint=? WHERE id=? AND kb_id=?", (worldview_hint, doc_id, kb_id))
    dbm.set_document_detail(conn, doc_id, f"= {title}\n\nDetails about {entity_name}.", format="adoc", html=f"<p>{title}</p>", kb_id=kb_id)
    dbm.log_extraction(
        conn,
        document_id=doc_id,
        provider="mock",
        model="mock",
        prompt_version="extract-v10",
        raw_response=json.dumps({"summary": f"Summary of {title}"}),
        kb_id=kb_id,
    )
    dbm.upsert_entity(conn, Entity(id=entity_id, name=entity_name, type="Concept", observations=[f"Obs for {entity_name}"], sources=[doc_id]), kb_id=kb_id)


@pytest.fixture()
def wv_world(tmp_path: Path) -> Iterator[_World]:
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

        alice_kb = mgr.define_kb("Alice Personal", is_personal=True, is_public=False, account_id=alice.id)
        bob_kb = mgr.define_kb("Bob Personal", is_personal=True, is_public=False, account_id=bob.id)
        shared_real = mgr.define_kb("Real Science KB", description="Real KB", knowledge_type="real", is_public=True, account_id=alice.id, seed_entities=["Physics", "Quantum"])
        shared_fic = mgr.define_kb("Fictional Lore KB", description="Fic KB", knowledge_type="fictional", is_public=True, account_id=alice.id, seed_entities=["Eldoria", "갑"])

        real_theme = themes_store.create_theme(conn, label="Real Theme", description="Real", knowledge_type="real")
        themes_store.update_theme(conn, int(real_theme["id"]), state="active")
        themes_store.add_theme_member(conn, theme_id=int(real_theme["id"]), kb_id=shared_real.id, source="admin", pinned=True)

        fic_theme = themes_store.create_theme(conn, label="Fic Theme", description="Fictional", knowledge_type="fictional")
        themes_store.update_theme(conn, int(fic_theme["id"]), state="active")
        themes_store.add_theme_member(conn, theme_id=int(fic_theme["id"]), kb_id=shared_fic.id, source="admin", pinned=True)

        doc_real = "doc_real_000001"
        doc_fic = "doc_fic_0000002"
        doc_mixed = "doc_mix_000003"
        doc_unhinted = "doc_unh_000004"

        _seed_doc(conn, kb_id=alice_kb.id, doc_id=doc_real, title="Quantum Paper", url="https://example.com/physics", worldview_hint="real", entity_name="Physics", entity_id="ent_phys_000001")
        _seed_doc(conn, kb_id=alice_kb.id, doc_id=doc_fic, title="Chronicle of 갑", url="https://example.com/fiction/gap", worldview_hint="fictional", entity_name="갑", entity_id="ent_gap_0000002")
        _seed_doc(conn, kb_id=alice_kb.id, doc_id=doc_mixed, title="Historical Novel of 갑", url="https://example.com/mixed", worldview_hint="mixed", entity_name="Eldoria", entity_id="ent_mix_0000003")
        _seed_doc(conn, kb_id=alice_kb.id, doc_id=doc_unhinted, title="Unhinted Note", url="https://example.com/unhinted", worldview_hint=None, entity_name="Physics", entity_id="ent_unh_0000004")

        _seed_doc(conn, kb_id=shared_fic.id, doc_id="doc_shared_fic_1", title="Lore Seed", url="https://example.com/lore", worldview_hint="fictional", entity_name="갑", entity_id="ent_sfic_000001")
        _seed_doc(conn, kb_id=shared_real.id, doc_id="doc_shared_real_1", title="Real Seed", url="https://example.com/real-seed", worldview_hint="real", entity_name="Quantum", entity_id="ent_sreal_00001")
        conn.commit()
    finally:
        conn.close()

    admin_fresh = issue_session_token(s, account_id=admin.id, scope="owner", authenticated_ago=0.0)
    admin_stale = issue_session_token(s, account_id=admin.id, scope="owner", authenticated_ago=1200.0)
    admin_oauth_write = issue_oauth_token(s, account_id=admin.id, scope="write", client_id="admin-agent")
    alice_fresh = issue_session_token(s, account_id=alice.id, scope="owner", authenticated_ago=0.0)
    alice_oauth_write = issue_oauth_token(s, account_id=alice.id, scope="write", client_id="alice-agent")
    alice_oauth_readonly = issue_oauth_token(s, account_id=alice.id, scope="readonly", client_id="alice-reader")
    bob_oauth_readonly = issue_oauth_token(s, account_id=bob.id, scope="readonly", client_id="bob-reader")

    from claire.extract.provider import MockProvider

    app = server.create_app(s, SimpleNamespace(provider=MockProvider()))
    with TestClient(app, base_url=PUBLIC_URL) as client:
        yield _World(
            client=client,
            settings=s,
            admin_id=admin.id,
            alice_id=alice.id,
            bob_id=bob.id,
            admin_session_fresh=admin_fresh,
            admin_session_stale=admin_stale,
            admin_oauth_write=admin_oauth_write,
            alice_session_fresh=alice_fresh,
            alice_oauth_write=alice_oauth_write,
            alice_oauth_readonly=alice_oauth_readonly,
            bob_oauth_readonly=bob_oauth_readonly,
            alice_personal_id=alice_kb.id,
            alice_personal_number=ids.format_public_id(int(alice_kb.number or 0)),
            bob_personal_id=bob_kb.id,
            bob_personal_number=ids.format_public_id(int(bob_kb.number or 0)),
            shared_real_id=shared_real.id,
            shared_real_number=ids.format_public_id(int(shared_real.number or 0)),
            shared_fic_id=shared_fic.id,
            shared_fic_number=ids.format_public_id(int(shared_fic.number or 0)),
            real_theme_id=int(real_theme["id"]),
            real_theme_number=ids.format_public_id(int(real_theme["number"])),
            fic_theme_id=int(fic_theme["id"]),
            fic_theme_number=ids.format_public_id(int(fic_theme["number"])),
            doc_alice_real_id=doc_real,
            doc_alice_fic_id=doc_fic,
            doc_alice_mixed_id=doc_mixed,
            doc_alice_unhinted_id=doc_unhinted,
        )


def test_c4_schemas_and_openapi_yaml_include_worldview_fields() -> None:
    with pytest.raises(ValidationError):
        UpdateKnowledgeBaseRequest.model_validate({"label": "X", "unknown_extra": 1})
    req = UpdateKnowledgeBaseRequest.model_validate({"knowledge_type": "real", "worldview_override": True, "reason": "Verified archive"})
    assert req.worldview_override is True and req.reason == "Verified archive"

    spec = ce.get_extraction_spec("fictional")
    assert spec["ontology"]["worldview"] == "fictional"
    validated = ExtractionSpecResponse.model_validate(spec)
    assert validated.ontology["worldview"] == "fictional"
    with pytest.raises(ValidationError):
        ExtractionSpecResponse.model_validate({**spec, "extra_top_field": True})
    with pytest.raises(ValidationError):
        KnowledgeBaseSummary.model_validate(
            {
                "number": None,
                "label": "L",
                "description": "",
                "icon": "K",
                "is_personal": True,
                "is_shared": False,
                "is_public": False,
                "knowledge_type": None,
                "effective_knowledge_type": "real",
                "join_policy": "approval",
                "state": "active",
                "presentation_enabled": False,
                "stats": {"documents": 0, "entities": 0, "relations": 0},
                "created_at": 1.0,
                "updated_at": 1.0,
                "unexpected": 1,
            }
        )

    yaml_text = build_v1_openapi_yaml()
    assert "effective_knowledge_type" in yaml_text
    assert "worldview_override" in yaml_text
    assert "/api/v1/extraction/spec" in yaml_text


def test_v1_kb_summary_reads_fresh_effective_knowledge_type_and_enforces_firewall_and_audit(wv_world: _World) -> None:
    w = wv_world
    # Flip Alice's personal KB in DB directly (simulating post-commit personal KB flip without theme_mgr.reload()).
    conn = dbm.connect_existing(w.settings.db_file)
    try:
        worldview.recompute_personal_worldview(conn, w.alice_personal_id)
        conn.commit()
    finally:
        conn.close()

    r_list = w.client.get("/api/v1/kbs", headers=_bearer(w.alice_oauth_readonly))
    assert r_list.status_code == 200, r_list.text
    list_body = r_list.json()
    assert list_body["personal_kb"]["knowledge_type"] is None
    assert list_body["personal_kb"]["effective_knowledge_type"] == "fictional"
    by_num = {item["number"]: item for item in list_body["items"]}
    assert by_num[w.shared_real_number]["effective_knowledge_type"] == "real"
    assert by_num[w.shared_fic_number]["effective_knowledge_type"] == "fictional"

    r_get = w.client.get("/api/v1/kbs/personal", headers=_bearer(w.alice_oauth_readonly))
    assert r_get.status_code == 200
    assert r_get.json()["knowledge_base"]["effective_knowledge_type"] == "fictional"

    # Empty updatable fields rejected even when override control fields are provided.
    w.client.cookies.clear()
    r_empty = w.client.patch(
        f"/api/v1/kbs/{w.shared_fic_number}",
        json={"worldview_override": True, "reason": "Only control fields"},
        headers=_cookie(w.admin_session_fresh),
    )
    assert r_empty.status_code == 400
    assert r_empty.json()["error"]["code"] == "invalid_request"

    # Non-admin moderator cannot move fictional -> real (403 worldview_firewall_blocked / worldview_firewall_admin_only).
    w.client.cookies.clear()
    r_mod_blocked = w.client.patch(
        f"/api/v1/kbs/{w.shared_fic_number}",
        json={"knowledge_type": "real"},
        headers=_cookie(w.alice_session_fresh),
    )
    assert r_mod_blocked.status_code == 403
    assert r_mod_blocked.json()["error"]["code"] == "worldview_firewall_blocked"
    assert r_mod_blocked.json()["error"]["details"] == {"source_worldview": "fictional", "target_worldview": "real", "operation": "update_kb"}

    r_mod_override = w.client.patch(
        f"/api/v1/kbs/{w.shared_fic_number}",
        json={"knowledge_type": "real", "worldview_override": True, "reason": "Mod attempt"},
        headers=_cookie(w.alice_session_fresh),
    )
    assert r_mod_override.status_code == 403
    assert r_mod_override.json()["error"]["code"] == "worldview_firewall_admin_only"

    # Admin without worldview_override=True -> 409 worldview_override_required.
    w.client.cookies.clear()
    r_no_flag = w.client.patch(
        f"/api/v1/kbs/{w.shared_fic_number}",
        json={"knowledge_type": "real"},
        headers=_cookie(w.admin_session_fresh),
    )
    assert r_no_flag.status_code == 409
    assert r_no_flag.json()["error"]["code"] == "worldview_override_required"

    # Admin via Bearer -> 403 step_up_requires_session.
    w.client.cookies.clear()
    r_bearer = w.client.patch(
        f"/api/v1/kbs/{w.shared_fic_number}",
        json={"knowledge_type": "real", "worldview_override": True, "reason": "Bearer override"},
        headers=_bearer(w.admin_session_fresh),
    )
    assert r_bearer.status_code == 403
    assert r_bearer.json()["error"]["code"] == "step_up_requires_session"

    # Admin with stale cookie -> 401 reauth_required.
    w.client.cookies.clear()
    r_stale = w.client.patch(
        f"/api/v1/kbs/{w.shared_fic_number}",
        json={"knowledge_type": "real", "worldview_override": True, "reason": "Stale override"},
        headers=_cookie(w.admin_session_stale),
    )
    assert r_stale.status_code == 401
    assert r_stale.json()["error"]["code"] == "reauth_required"

    # Admin with fresh cookie + blank or >500-char reason -> 422 reason_required.
    for bad_reason in ("", "   ", "x" * 501):
        w.client.cookies.clear()
        r_bad_reason = w.client.patch(
            f"/api/v1/kbs/{w.shared_fic_number}",
            json={"knowledge_type": "real", "worldview_override": True, "reason": bad_reason},
            headers=_cookie(w.admin_session_fresh),
        )
        assert r_bad_reason.status_code == 422
        assert r_bad_reason.json()["error"]["code"] == "reason_required"

    # Admin with fresh cookie + worldview_override=True + valid reason -> 200 + dual audit (no username).
    w.client.cookies.clear()
    r_ok = w.client.patch(
        f"/api/v1/kbs/{w.shared_fic_number}",
        json={"knowledge_type": "real", "worldview_override": True, "reason": "Verified archival documentary KB"},
        headers=_cookie(w.admin_session_fresh),
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["knowledge_base"]["effective_knowledge_type"] == "real"

    conn = dbm.connect_existing(w.settings.db_file, readonly=True)
    try:
        overrides = worldview.list_worldview_overrides(conn, w.shared_fic_id)
        assert len(overrides) == 1
        assert (overrides[0]["from_worldview"], overrides[0]["to_worldview"], overrides[0]["operation"], overrides[0]["reason"]) == (
            "fictional",
            "real",
            "update_kb",
            "Verified archival documentary KB",
        )
        mod_rows = conn.execute("SELECT action, target, reason FROM kb_moderation_log WHERE kb_id=? ORDER BY id DESC", (w.shared_fic_id,)).fetchall()
        assert any(r["action"] == "worldview_override" and r["target"] == "fictional->real" and r["reason"] == "Verified archival documentary KB" for r in mod_rows)
    finally:
        conn.close()

    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(w.settings.data_dir))
    try:
        audit_rows = auth_conn.execute("SELECT action, detail_json FROM admin_audit WHERE action='kb_worldview_override' ORDER BY id DESC").fetchall()
        assert len(audit_rows) == 1
        detail = json.loads(audit_rows[0]["detail_json"])
        assert detail["kb_number"] == w.shared_fic_number
        assert detail["from_worldview"] == "fictional"
        assert detail["to_worldview"] == "real"
        assert detail["operation"] == "update_kb"
        assert detail["reason"] == "Verified archival documentary KB"
        assert "username" not in json.dumps(detail).lower()
    finally:
        auth_conn.close()

    # Moderator can transition real -> fictional freely (200).
    w.client.cookies.clear()
    r_down = w.client.patch(
        f"/api/v1/kbs/{w.shared_fic_number}",
        json={"knowledge_type": "fictional"},
        headers=_cookie(w.alice_session_fresh),
    )
    assert r_down.status_code == 200, r_down.text
    assert r_down.json()["knowledge_base"]["effective_knowledge_type"] == "fictional"


def test_v1_contributions_preserve_firewall_details_for_fictional_mixed_and_unhinted(wv_world: _World) -> None:
    w = wv_world
    conn = dbm.connect_existing(w.settings.db_file)
    try:
        worldview.recompute_personal_worldview(conn, w.alice_personal_id)
        conn.commit()
    finally:
        conn.close()

    for doc_id, expected_src in (
        (w.doc_alice_fic_id, "fictional"),
        (w.doc_alice_mixed_id, "mixed"),
        (w.doc_alice_unhinted_id, "fictional"),
    ):
        resp = w.client.post(
            f"/api/v1/kbs/{w.shared_real_number}/contributions",
            json={"document_id": doc_id},
            headers=_bearer(w.alice_oauth_write),
        )
        assert resp.status_code == 403, resp.text
        err = resp.json()["error"]
        assert err["code"] == "worldview_firewall_blocked"
        assert err["details"] == {"source_worldview": expected_src, "target_worldview": "real", "operation": "contribute"}


def test_v1_and_legacy_extraction_spec_kb_and_worldview_selection(wv_world: _World) -> None:
    w = wv_world
    conn = dbm.connect_existing(w.settings.db_file)
    try:
        worldview.recompute_personal_worldview(conn, w.alice_personal_id)
        conn.commit()
    finally:
        conn.close()

    for prefix in ("/api/v1/extraction/spec", "/api/client-extraction/spec"):
        # Anonymous default -> real
        r_def = w.client.get(prefix)
        assert r_def.status_code == 200, r_def.text
        assert r_def.json()["ontology"]["worldview"] == "real"
        assert r_def.json()["prompt_version"] == PROMPT_VERSION

        # Explicit fictional worldview -> fictional prompt without real-world memory backfill
        r_fic = w.client.get(f"{prefix}?worldview=fictional")
        assert r_fic.status_code == 200, r_fic.text
        assert r_fic.json()["ontology"]["worldview"] == "fictional"
        assert "established real-world facts" not in r_fic.json()["prompts"]["extract_system_prompt"]

        # Invalid worldview -> 400 invalid_worldview
        r_bad_wv = w.client.get(f"{prefix}?worldview=bogus")
        assert r_bad_wv.status_code == 400
        err_code = r_bad_wv.json()["error"]["code"] if prefix.startswith("/api/v1") else r_bad_wv.json()["error"]
        assert err_code == "invalid_worldview"

        # Anonymous ?kb=personal -> 404
        r_anon_p = w.client.get(f"{prefix}?kb=personal")
        assert r_anon_p.status_code == 404

        # Authenticated ?kb=personal (flipped to fictional) -> 200 fictional spec
        r_auth_p = w.client.get(f"{prefix}?kb=personal", headers=_bearer(w.alice_oauth_readonly))
        assert r_auth_p.status_code == 200, r_auth_p.text
        assert r_auth_p.json()["ontology"]["worldview"] == "fictional"

        # Bob's private personal KB hidden from Alice -> 404
        r_other_p = w.client.get(f"{prefix}?kb={w.bob_personal_number}", headers=_bearer(w.alice_oauth_readonly))
        assert r_other_p.status_code == 404

        # Invalid kb=0 -> 400 invalid_kb
        r_bad_kb = w.client.get(f"{prefix}?kb=0", headers=_bearer(w.alice_oauth_readonly))
        assert r_bad_kb.status_code == 400
        bad_kb_code = r_bad_kb.json()["error"]["code"] if prefix.startswith("/api/v1") else r_bad_kb.json()["error"]
        assert bad_kb_code == "invalid_kb"

        # Conflicting ?kb=<fictional>&worldview=real -> 400 worldview_mismatch
        r_mismatch = w.client.get(f"{prefix}?kb={w.shared_fic_number}&worldview=real", headers=_bearer(w.alice_oauth_readonly))
        assert r_mismatch.status_code == 400
        mismatch_code = r_mismatch.json()["error"]["code"] if prefix.startswith("/api/v1") else r_mismatch.json()["error"]
        assert mismatch_code == "worldview_mismatch"


def test_legacy_admin_worldview_override_and_kb_settings_and_forks_and_research(wv_world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    w = wv_world

    # 1. POST /api/admin/kb/{number}/worldview-override
    # Non-admin -> 404
    w.client.cookies.clear()
    r_non_admin = w.client.post(
        f"/api/admin/kb/{w.shared_fic_number}/worldview-override",
        json={"target_worldview": "real", "reason": "Non-admin attempt"},
        headers=_cookie(w.alice_session_fresh),
    )
    assert r_non_admin.status_code == 404

    # Admin bearer -> 403 step_up_requires_session
    r_adm_bearer = w.client.post(
        f"/api/admin/kb/{w.shared_fic_number}/worldview-override",
        json={"target_worldview": "real", "reason": "Bearer attempt"},
        headers=_bearer(w.admin_session_fresh),
    )
    assert r_adm_bearer.status_code == 403
    assert r_adm_bearer.json()["error"] == "step_up_requires_session"

    # Admin stale cookie -> 401 reauth_required
    w.client.cookies.clear()
    r_adm_stale = w.client.post(
        f"/api/admin/kb/{w.shared_fic_number}/worldview-override",
        json={"target_worldview": "real", "reason": "Stale attempt"},
        headers=_cookie(w.admin_session_stale),
    )
    assert r_adm_stale.status_code == 401
    assert r_adm_stale.json()["error"] == "reauth_required"

    # Admin fresh cookie + personal KB -> 404
    w.client.cookies.clear()
    r_adm_pers = w.client.post(
        f"/api/admin/kb/{w.alice_personal_number}/worldview-override",
        json={"target_worldview": "real", "reason": "Personal KB"},
        headers=_cookie(w.admin_session_fresh),
    )
    assert r_adm_pers.status_code == 404

    # Admin fresh cookie + blank/>500 reason -> 422 reason_required
    for bad_reason in ("", "   ", "r" * 501):
        w.client.cookies.clear()
        r_bad_r = w.client.post(
            f"/api/admin/kb/{w.shared_fic_number}/worldview-override",
            json={"target_worldview": "real", "reason": bad_reason},
            headers=_cookie(w.admin_session_fresh),
        )
        assert r_bad_r.status_code == 422
        assert r_bad_r.json()["error"] == "reason_required"

    # Admin fresh cookie + invalid target_worldview -> 400
    w.client.cookies.clear()
    r_bad_wv = w.client.post(
        f"/api/admin/kb/{w.shared_fic_number}/worldview-override",
        json={"target_worldview": "invalid", "reason": "Check"},
        headers=_cookie(w.admin_session_fresh),
    )
    assert r_bad_wv.status_code == 400

    # Admin fresh cookie + valid reason -> 200 + dual audit (no username)
    w.client.cookies.clear()
    r_adm_ok = w.client.post(
        f"/api/admin/kb/{w.shared_fic_number}/worldview-override",
        json={"target_worldview": "real", "reason": "Confirmed factual archive"},
        headers=_cookie(w.admin_session_fresh),
    )
    assert r_adm_ok.status_code == 200, r_adm_ok.text
    assert r_adm_ok.json()["knowledge_base"]["knowledge_type"] == "real"
    assert r_adm_ok.json()["knowledge_base"]["effective_knowledge_type"] == "real"

    # Flip back to fictional via PATCH /kb/{number}/ (moderator allowed real -> fictional).
    w.client.cookies.clear()
    r_patch_fic = w.client.patch(
        f"/kb/{w.shared_fic_number}/",
        json={"knowledge_type": "fictional"},
        headers=_cookie(w.alice_session_fresh),
    )
    assert r_patch_fic.status_code == 200, r_patch_fic.text
    assert r_patch_fic.json()["knowledge_base"]["effective_knowledge_type"] == "fictional"

    # 2. PATCH /kb/{number}/ firewall checks
    r_patch_mod_blk = w.client.patch(
        f"/kb/{w.shared_fic_number}/",
        json={"knowledge_type": "real"},
        headers=_cookie(w.alice_session_fresh),
    )
    assert r_patch_mod_blk.status_code == 403
    assert r_patch_mod_blk.json()["error"] == "worldview_firewall_blocked"

    r_patch_mod_ov = w.client.patch(
        f"/kb/{w.shared_fic_number}/",
        json={"knowledge_type": "real", "worldview_override": True, "reason": "Mod attempt"},
        headers=_cookie(w.alice_session_fresh),
    )
    assert r_patch_mod_ov.status_code == 403
    assert r_patch_mod_ov.json()["error"] == "worldview_firewall_admin_only"

    w.client.cookies.clear()
    r_patch_adm_req = w.client.patch(
        f"/kb/{w.shared_fic_number}/",
        json={"knowledge_type": "real"},
        headers=_cookie(w.admin_session_fresh),
    )
    assert r_patch_adm_req.status_code == 409
    assert r_patch_adm_req.json()["error"] == "worldview_override_required"

    w.client.cookies.clear()
    r_patch_bearer = w.client.patch(
        f"/kb/{w.shared_fic_number}/",
        json={"knowledge_type": "real", "worldview_override": True, "reason": "Bearer"},
        headers=_bearer(w.admin_session_fresh),
    )
    assert r_patch_bearer.status_code == 403
    assert r_patch_bearer.json()["error"] == "step_up_requires_session"

    w.client.cookies.clear()
    r_patch_stale = w.client.patch(
        f"/kb/{w.shared_fic_number}/",
        json={"knowledge_type": "real", "worldview_override": True, "reason": "Stale"},
        headers=_cookie(w.admin_session_stale),
    )
    assert r_patch_stale.status_code == 401
    assert r_patch_stale.json()["error"] == "reauth_required"

    w.client.cookies.clear()
    r_patch_blank = w.client.patch(
        f"/kb/{w.shared_fic_number}/",
        json={"knowledge_type": "real", "worldview_override": True, "reason": "  "},
        headers=_cookie(w.admin_session_fresh),
    )
    assert r_patch_blank.status_code == 422
    assert r_patch_blank.json()["error"] == "reason_required"

    w.client.cookies.clear()
    r_patch_ok = w.client.patch(
        f"/kb/{w.shared_fic_number}/",
        json={"knowledge_type": "real", "worldview_override": True, "reason": "Legacy PATCH override"},
        headers=_cookie(w.admin_session_fresh),
    )
    assert r_patch_ok.status_code == 200, r_patch_ok.text
    assert r_patch_ok.json()["knowledge_base"]["effective_knowledge_type"] == "real"

    # Flip back to fictional for subsequent fork tests.
    w.client.cookies.clear()
    assert w.client.patch(f"/kb/{w.shared_fic_number}/", json={"knowledge_type": "fictional"}, headers=_cookie(w.alice_session_fresh)).status_code == 200

    # 3. POST /kb/{number}/forks
    w.client.cookies.clear()
    r_fork_real_to_fic = w.client.post(
        f"/kb/{w.shared_real_number}/forks",
        json={"knowledge_type": "fictional"},
        headers=_cookie(w.alice_session_fresh),
    )
    assert r_fork_real_to_fic.status_code == 201, r_fork_real_to_fic.text
    assert r_fork_real_to_fic.json()["knowledge_base"]["effective_knowledge_type"] == "fictional"

    r_fork_fic_default = w.client.post(
        f"/kb/{w.shared_fic_number}/forks",
        json={},
        headers=_cookie(w.alice_session_fresh),
    )
    assert r_fork_fic_default.status_code == 201, r_fork_fic_default.text
    assert r_fork_fic_default.json()["knowledge_base"]["effective_knowledge_type"] == "fictional"

    r_fork_fic_to_real = w.client.post(
        f"/kb/{w.shared_fic_number}/forks",
        json={"knowledge_type": "real"},
        headers=_cookie(w.alice_session_fresh),
    )
    assert r_fork_fic_to_real.status_code == 403
    assert r_fork_fic_to_real.json()["error"] == "worldview_firewall_blocked"

    r_fork_personal = w.client.post(
        f"/kb/{w.alice_personal_number}/forks",
        json={},
        headers=_cookie(w.alice_session_fresh),
    )
    assert r_fork_personal.status_code == 403
    assert r_fork_personal.json()["error"] == "kb_fork_shared_only"

    # 4. POST /kb/{number}/research guard
    seen_calls: list[dict[str, Any]] = []
    import claire.retrieval.research as research_mod

    orig_research = research_mod.contextual_research

    def _spy_research(settings: Any, provider: Any, **kwargs: Any) -> dict[str, Any]:
        seen_calls.append(dict(kwargs))
        if kwargs.get("allow_fictional_web_ingest") is True:
            return {"query": kwargs["query"], "added": True, "verdict": "added_by_caller"}
        return orig_research(settings, provider, **kwargs)

    monkeypatch.setattr(research_mod, "contextual_research", _spy_research)
    # Give the mock provider research & judge_gate methods via a lightweight monkeypatch on server's service_pool or mock provider.
    w.client.cookies.clear()
    r_bad_flag = w.client.post(
        f"/kb/{w.shared_fic_number}/research",
        json={"query": "Eldoria", "doc_id": "doc_shared_fic_1", "allow_fictional_web_ingest": "yes"},
        headers=_cookie(w.admin_session_fresh),
    )
    assert r_bad_flag.status_code == 400
    assert r_bad_flag.json()["error"] == "allow_fictional_web_ingest_invalid"

    r_allow = w.client.post(
        f"/kb/{w.shared_fic_number}/research",
        json={"query": "Eldoria", "doc_id": "doc_shared_fic_1", "allow_fictional_web_ingest": True},
        headers=_cookie(w.admin_session_fresh),
    )
    assert r_allow.status_code == 200
    lines = [json.loads(line) for line in r_allow.text.strip().splitlines() if line.strip()]
    assert lines[-1]["done"] is True
    assert seen_calls[-1]["allow_fictional_web_ingest"] is True

    # Test fail-closed default when omitted on a fictional KB with a stubbed provider.
    monkeypatch.setattr(research_mod, "contextual_research", orig_research)
    seen_calls.clear()
    from claire.extract.provider import MockProvider

    monkeypatch.setattr(MockProvider, "research", lambda self, q, ctx, worldview="real": {"report": "Fictional lore report", "sources": ["https://example.com/lore"]}, raising=False)
    monkeypatch.setattr(MockProvider, "judge_gate", lambda self, q, ctx, rep, worldview="real": {"relevance": 0.9, "quality": 0.9, "worldview_aligned": True, "interpretation": "Lore", "reason": "Matches"}, raising=False)
    r_default_hold = w.client.post(
        f"/kb/{w.shared_fic_number}/research",
        json={"query": "Eldoria", "doc_id": "doc_shared_fic_1"},
        headers=_cookie(w.admin_session_fresh),
    )
    assert r_default_hold.status_code == 200
    hold_events = [json.loads(line) for line in r_default_hold.text.strip().splitlines() if line.strip()]
    assert hold_events[-1]["done"] is True
    assert hold_events[-1]["result"]["added"] is False
    assert hold_events[-1]["result"]["verdict"] == "held_fictional_web_grounding"


def test_mcp_tools_worldview_metadata_spec_and_contribution_firewall(wv_world: _World) -> None:
    w = wv_world
    # Flip Alice's personal KB in DB directly without reloading theme_mgr.
    conn = dbm.connect_existing(w.settings.db_file)
    try:
        worldview.recompute_personal_worldview(conn, w.alice_personal_id)
        conn.execute(
            "INSERT INTO kf_remote_knowledge_bases (iri, domain, url, label, description, knowledge_type, document_count, entity_count, relation_count, signature, payload, first_seen_at, seen_at, changed_at) VALUES (?, ?, ?, ?, ?, ?, 1, 1, 0, ?, ?, 100.0, 100.0, 100.0)",
            (
                "https://remote.example/kbs/real-1",
                "remote.example",
                "https://remote.example/kb/1",
                "Remote Real KB",
                "Remote real",
                "real",
                json.dumps({"entities": [["Concept", "quantum", 1.0]]}),
                json.dumps({"id": "https://remote.example/kbs/real-1", "type": "KnowledgeBase"}),
            ),
        )
        remote_real = remote_kbs.get_by_iri(conn, "https://remote.example/kbs/real-1")
        assert remote_real is not None
        conn.commit()
    finally:
        conn.close()

    # 1. kb_list & kb_overview return DB-fresh effective_knowledge_type
    listed = _mcp(w.client, w.alice_oauth_readonly, "kb_list", {})
    by_kb = {item["kb"]: item for item in listed["knowledge_bases"]}
    assert by_kb[w.alice_personal_number]["knowledge_type"] is None
    assert by_kb[w.alice_personal_number]["effective_knowledge_type"] == "fictional"
    assert by_kb[w.shared_real_number]["effective_knowledge_type"] == "real"
    assert by_kb[w.shared_fic_number]["effective_knowledge_type"] == "fictional"

    ov_pers = _mcp(w.client, w.alice_oauth_readonly, "kb_overview", {"kb": "personal"})
    assert ov_pers["effective_knowledge_type"] == "fictional"
    ov_real = _mcp(w.client, w.alice_oauth_readonly, "kb_overview", {"kb": w.shared_real_number})
    assert ov_real["effective_knowledge_type"] == "real"

    # 2. extract_spec supports worldview, kb, and mismatch checks
    assert _mcp(w.client, w.alice_oauth_readonly, "extract_spec", {})["ontology"]["worldview"] == "real"
    assert _mcp(w.client, w.alice_oauth_readonly, "extract_spec", {"worldview": "fictional"})["ontology"]["worldview"] == "fictional"
    assert _mcp(w.client, w.alice_oauth_readonly, "extract_spec", {"worldview": "bogus"})["error"] == "invalid_worldview"
    assert _mcp(w.client, w.alice_oauth_readonly, "extract_spec", {"kb": "personal"})["ontology"]["worldview"] == "fictional"
    assert _mcp(w.client, w.alice_oauth_readonly, "extract_spec", {"kb": "0"})["error"] == "invalid_kb"
    assert _mcp(w.client, w.alice_oauth_readonly, "extract_spec", {"kb": w.bob_personal_number})["error"] == "kb_not_found"
    assert _mcp(w.client, w.alice_oauth_readonly, "extract_spec", {"kb": w.shared_fic_number, "worldview": "real"})["error"] == "worldview_mismatch"

    # 3. contrib_candidates supports kb='personal' and omits empty real targets when personal KB is fictional
    cands = _mcp(w.client, w.alice_oauth_readonly, "contrib_candidates", {"kb": "personal"})
    target_kbs = {t["kb"] for t in cands["targets"] if t["kb"] is not None}
    assert w.shared_fic_number in target_kbs
    # Empty real target with no eligible candidates is excluded when personal KB is fictional, while real-hinted doc_alice_real_id may match shared_real if scored; confirm fictional docs never appear in real targets.
    for target in cands["targets"]:
        if target.get("effective_knowledge_type") == "real":
            doc_ids = {d["document"] for d in target["documents"]}
            assert w.doc_alice_fic_id not in doc_ids
            assert w.doc_alice_mixed_id not in doc_ids
            assert w.doc_alice_unhinted_id not in doc_ids

    # If personal KB only has fictional docs (no real docs match), real shared KB is completely omitted from kb='personal'.
    conn = dbm.connect_existing(w.settings.db_file)
    try:
        conn.execute("UPDATE documents SET hidden=1 WHERE id=? AND kb_id=?", (w.doc_alice_real_id, w.alice_personal_id))
        conn.commit()
    finally:
        conn.close()
    cands_after_hide = _mcp(w.client, w.alice_oauth_readonly, "contrib_candidates", {"kb": "personal"})
    assert w.shared_real_number not in {t["kb"] for t in cands_after_hide["targets"]}

    # 4. contrib_submit rejects explicit fictional -> real theme or remote_kb with worldview_firewall_blocked
    sub_theme = _mcp(w.client, w.alice_oauth_write, "contrib_submit", {"document_ids": [w.doc_alice_fic_id], "theme": w.real_theme_number})
    assert sub_theme["error"] == "worldview_firewall_blocked"
    assert sub_theme["target_worldview"] == "real"
    assert sub_theme["operation"] == "contrib_submit"

    sub_remote = _mcp(w.client, w.alice_oauth_write, "contrib_submit", {"document_ids": [w.doc_alice_fic_id], "remote_kb": remote_real.id})
    assert sub_remote["error"] == "worldview_firewall_blocked"
    assert sub_remote["target_worldview"] == "real"
    assert sub_remote["operation"] == "contrib_submit"

    # 5. extract_submit preserves fictional effective_knowledge_type (stores based_on, never same_as)
    staged = _mcp(w.client, w.alice_oauth_write, "extract_stage", {"text": "Fictional chronicle of 갑 modeled on wd:Q999999.", "title": "Chronicle II"})
    doc_id = staged["document_id"]
    claimed = _mcp(w.client, w.alice_oauth_write, "extract_claim", {"document_id": doc_id})
    payload = {
        "schema_version": "agent-extract-v1",
        "model": "gemini-3.8-flash",
        "summary": "Chronicle II depicts the fictional figure 갑 inspired by a historical archive.",
        "detail": "= Chronicle II\n\n== Overview\n\nChronicle II depicts the fictional figure 갑 inspired by a historical archive.",
        "key_claims": ["갑 appears in Chronicle II."],
        "entities": [
            {
                "name": "갑",
                "type": "Person",
                "observations": ["Fictional character in Chronicle II."],
                "aliases": [],
                "based_on": ["wd:Q999999"],
            }
        ],
        "relations": [],
    }
    dry = _mcp(
        w.client,
        w.alice_oauth_write,
        "extract_submit",
        {
            "document_id": doc_id,
            "claim_token": claimed["claim_token"],
            "expected_content_hash": claimed["expected_content_hash"],
            "payload": payload,
            "dry_run": True,
        },
    )
    assert dry["ok"] is True, dry
    committed = _mcp(
        w.client,
        w.alice_oauth_write,
        "extract_submit",
        {
            "document_id": doc_id,
            "claim_token": claimed["claim_token"],
            "expected_content_hash": claimed["expected_content_hash"],
            "payload": payload,
            "dry_run": False,
        },
    )
    assert committed["ok"] is True and committed["committed"] is True, committed
    conn = dbm.connect_existing(w.settings.db_file, readonly=True)
    try:
        rows = conn.execute("SELECT props FROM entities WHERE kb_id=? AND name='갑'", (w.alice_personal_id,)).fetchall()
        assert len(rows) == 1
        props = json.loads(rows[0]["props"] or "{}")
        assert "same_as" not in props
        assert props.get("based_on") == ["wd:Q999999"]
    finally:
        conn.close()


def test_ns_v3_context_and_ui_locale_keys_present(wv_world: _World) -> None:
    resp = wv_world.client.get("/ns/v3")
    assert resp.status_code == 200
    body = resp.json()
    assert "claire:basedOn" in body["@context"]
    for locale_code in ("en", "ko"):
        data = json.loads((Path(__file__).resolve().parents[1] / "src" / "claire" / "i18n" / "locales" / f"{locale_code}.json").read_text(encoding="utf-8"))
        for key in (
            "kb.err.worldview_firewall_blocked",
            "kb.err.worldview_override_required",
            "kb.err.worldview_firewall_admin_only",
            "kb.err.reason_required",
            "kb.knowledge_type.override_warn",
            "kb.knowledge_type.override_reason",
            "console.js.kb.log_action.worldview_override",
        ):
            assert key in data and data[key].strip()


def test_document_worldview_hint_patch_legacy_reasons_and_documents_list(wv_world: _World) -> None:
    w = wv_world
    conn = dbm.connect_existing(w.settings.db_file)
    try:
        worldview.recompute_personal_worldview(conn, w.alice_personal_id)
        _seed_doc(conn, kb_id=w.alice_personal_id, doc_id="doc_unh_v1_0005", title="Second Unhinted Note", url="https://example.com/unhinted-v1", worldview_hint=None, entity_name="Optics", entity_id="ent_unh_0000005")
        conn.commit()
    finally:
        conn.close()

    # 1. GET /documents returns worldview_hint per document and effective_knowledge_type on personal KB only.
    w.client.cookies.clear()
    r_pers_docs = w.client.get("/documents", headers=_cookie(w.alice_session_fresh))
    assert r_pers_docs.status_code == 200, r_pers_docs.text
    pers_body = r_pers_docs.json()
    assert pers_body["effective_knowledge_type"] == "fictional"
    by_id = {d["id"]: d for d in pers_body["documents"]}
    assert by_id[w.doc_alice_real_id]["worldview_hint"] == "real"
    assert by_id[w.doc_alice_fic_id]["worldview_hint"] == "fictional"
    assert by_id[w.doc_alice_mixed_id]["worldview_hint"] == "mixed"
    assert by_id[w.doc_alice_unhinted_id]["worldview_hint"] is None

    r_shared_docs = w.client.get(f"/kb/{w.shared_real_number}/documents", headers=_cookie(w.alice_session_fresh))
    assert r_shared_docs.status_code == 200, r_shared_docs.text
    assert "effective_knowledge_type" not in r_shared_docs.json()

    # 2. Legacy POST /kb/{number}/contributions returns worldview_reason on 403 worldview_firewall_blocked.
    r_leg_unh = w.client.post(f"/kb/{w.shared_real_number}/contributions", json={"document": w.doc_alice_unhinted_id}, headers=_cookie(w.alice_session_fresh))
    assert r_leg_unh.status_code == 403, r_leg_unh.text
    leg_unh_body = r_leg_unh.json()
    assert leg_unh_body["error"] == "worldview_firewall_blocked"
    assert leg_unh_body["source_worldview"] == "fictional"
    assert leg_unh_body["target_worldview"] == "real"
    assert leg_unh_body["operation"] == "contribute"
    assert leg_unh_body["worldview_reason"] == "unverified_personal_document"

    r_leg_fic = w.client.post(f"/kb/{w.shared_real_number}/contributions", json={"document": w.doc_alice_fic_id}, headers=_cookie(w.alice_session_fresh))
    assert r_leg_fic.status_code == 403, r_leg_fic.text
    assert r_leg_fic.json()["worldview_reason"] == "document_worldview_hint"

    # v1 POST /api/v1/kbs/{kb}/contributions keeps details strictly 3 keys.
    w.client.cookies.clear()
    r_v1_unh = w.client.post(f"/api/v1/kbs/{w.shared_real_number}/contributions", json={"document_id": "doc_unh_v1_0005"}, headers=_bearer(w.alice_oauth_write))
    assert r_v1_unh.status_code == 403, r_v1_unh.text
    assert r_v1_unh.json()["error"]["details"] == {"source_worldview": "fictional", "target_worldview": "real", "operation": "contribute"}

    # MCP contrib_submit includes worldview_reason == "unverified_personal_document" for unhinted doc.
    mcp_unh = _mcp(w.client, w.alice_oauth_write, "contrib_submit", {"document_ids": [w.doc_alice_unhinted_id], "theme": w.real_theme_number})
    assert mcp_unh["error"] == "worldview_firewall_blocked"
    assert mcp_unh["worldview_reason"] == "unverified_personal_document"

    # 3. Shared KB PATCH worldview_hint returns 403 kb_personal_only.
    r_shared_patch = w.client.patch(f"/api/v1/kbs/{w.shared_real_number}/documents/doc_shared_real_1", json={"worldview_hint": "fictional"}, headers=_cookie(w.alice_session_fresh))
    assert r_shared_patch.status_code == 403, r_shared_patch.text
    assert r_shared_patch.json()["error"]["code"] == "kb_personal_only"

    # 4. PATCH /api/v1/kbs/personal/documents/{doc_id} worldview_hint='real' unblocks BOTH legacy and v1 contributions while keeping personal KB fictional (W1).
    r_patch_leg = w.client.patch(f"/api/v1/kbs/personal/documents/{w.doc_alice_unhinted_id}", json={"worldview_hint": "real"}, headers=_cookie(w.alice_session_fresh))
    assert r_patch_leg.status_code == 200, r_patch_leg.text
    assert r_patch_leg.json()["worldview_hint"] == "real"
    assert r_patch_leg.json()["effective_worldview"] == "real"

    r_leg_ok = w.client.post(f"/kb/{w.shared_real_number}/contributions", json={"document": w.doc_alice_unhinted_id}, headers=_cookie(w.alice_session_fresh))
    assert r_leg_ok.status_code == 201, r_leg_ok.text

    w.client.cookies.clear()
    r_patch_v1 = w.client.patch("/api/v1/kbs/personal/documents/doc_unh_v1_0005", json={"worldview_hint": "real"}, headers=_cookie(w.alice_session_fresh))
    assert r_patch_v1.status_code == 200, r_patch_v1.text
    assert r_patch_v1.json()["worldview_hint"] == "real"
    assert r_patch_v1.json()["effective_worldview"] == "real"

    w.client.cookies.clear()
    r_v1_ok = w.client.post(f"/api/v1/kbs/{w.shared_real_number}/contributions", json={"document_id": "doc_unh_v1_0005"}, headers=_bearer(w.alice_oauth_write))
    assert r_v1_ok.status_code == 201, r_v1_ok.text

    r_pkb_after = w.client.get("/api/v1/kbs/personal", headers=_bearer(w.alice_oauth_readonly))
    assert r_pkb_after.status_code == 200
    assert r_pkb_after.json()["knowledge_base"]["effective_knowledge_type"] == "fictional"


def test_http_e2e_unverified_personal_doc_verify_as_real_and_contribute(wv_world: _World) -> None:
    w = wv_world
    conn = dbm.connect_existing(w.settings.db_file)
    try:
        worldview.recompute_personal_worldview(conn, w.alice_personal_id)
        conn.commit()
    finally:
        conn.close()

    # Step 1: Stage, claim, and submit a brand-new unhinted document in Alice's mixed personal KB.
    staged = _mcp(w.client, w.alice_oauth_write, "extract_stage", {"text": "Real-world distributed systems benchmark report from 2026.", "title": "Distributed Benchmark 2026"})
    doc_id = staged["document_id"]
    claimed = _mcp(w.client, w.alice_oauth_write, "extract_claim", {"document_id": doc_id})
    payload = {
        "schema_version": "agent-extract-v1",
        "model": "gemini-3.8-flash",
        "summary": "Benchmark report comparing consensus latency across three clusters.",
        "detail": "= Distributed Benchmark 2026\n\n== Results\n\nLatency stayed under 4ms.",
        "key_claims": ["Consensus latency stayed under 4ms."],
        "entities": [{"name": "Consensus Benchmark", "type": "Concept", "observations": ["Real-world benchmark."], "aliases": []}],
        "relations": [],
    }
    submitted = _mcp(w.client, w.alice_oauth_write, "extract_submit", {"document_id": doc_id, "claim_token": claimed["claim_token"], "expected_content_hash": claimed["expected_content_hash"], "payload": payload, "dry_run": False})
    assert submitted["ok"] is True and submitted["committed"] is True

    # Step 2: GET /documents shows worldview_hint=None and effective_knowledge_type='fictional'.
    w.client.cookies.clear()
    docs_before = w.client.get("/documents", headers=_cookie(w.alice_session_fresh))
    assert docs_before.status_code == 200
    assert docs_before.json()["effective_knowledge_type"] == "fictional"
    doc_item_before = next(d for d in docs_before.json()["documents"] if d["id"] == doc_id)
    assert doc_item_before["worldview_hint"] is None

    # Step 3: Direct contribution to real shared KB is blocked with unverified_personal_document.
    blocked = w.client.post(f"/kb/{w.shared_real_number}/contributions", json={"document": doc_id}, headers=_cookie(w.alice_session_fresh))
    assert blocked.status_code == 403
    assert blocked.json()["error"] == "worldview_firewall_blocked"
    assert blocked.json()["worldview_reason"] == "unverified_personal_document"

    # Step 4: User verifies document as real via PATCH /api/v1/kbs/personal/documents/{doc_id}.
    patched = w.client.patch(f"/api/v1/kbs/personal/documents/{doc_id}", json={"worldview_hint": "real"}, headers=_cookie(w.alice_session_fresh))
    assert patched.status_code == 200, patched.text
    assert patched.json()["worldview_hint"] == "real"
    assert patched.json()["effective_worldview"] == "real"

    # Step 5: GET /documents and GET /api/v1/kbs/personal/documents/{doc_id} reflect the verified real hint.
    docs_after = w.client.get("/documents", headers=_cookie(w.alice_session_fresh))
    assert docs_after.status_code == 200
    assert docs_after.json()["effective_knowledge_type"] == "fictional"
    doc_item_after = next(d for d in docs_after.json()["documents"] if d["id"] == doc_id)
    assert doc_item_after["worldview_hint"] == "real"

    w.client.cookies.clear()
    detail_after = w.client.get(f"/api/v1/kbs/personal/documents/{doc_id}", headers=_bearer(w.alice_oauth_readonly))
    assert detail_after.status_code == 200
    assert detail_after.json()["worldview_hint"] == "real"
    assert detail_after.json()["effective_worldview"] == "real"

    # Step 6: Retry direct contribution -> succeeds with 201 Created.
    succeeded = w.client.post(f"/kb/{w.shared_real_number}/contributions", json={"document": doc_id}, headers=_cookie(w.alice_session_fresh))
    assert succeeded.status_code == 201, succeeded.text
    assert succeeded.json()["contribution"]["document"] is not None
