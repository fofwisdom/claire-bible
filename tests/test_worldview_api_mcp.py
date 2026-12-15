"""Integration tests of the unit worldview in API v1, the legacy server routes, MCP, and the client extraction spec (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md): the knowledge type of a personal knowledge base, the worldview and "mixed" of entities, the statement counts of documents, the firewall of contributions, and the administrator override with step-up and dual audit."""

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
from claire.api.v1.schemas import ExtractionSpecResponse, KnowledgeBaseSummary, UpdateDocumentRequest, UpdateKnowledgeBaseRequest
from claire.collaboration import worldview
from claire.core import ids
from claire.core.config import Settings
from claire.extract.prompts import PROMPT_VERSION
from claire.federation.knowledge import remote_kbs
from claire.ingest import client_extraction as ce
from claire.ontology.base import Document, Entity
from claire.store import accounts as accounts_store, auth_db, db as dbm, themes as themes_store
from claire.store.knowledge_base import KnowledgeBaseManager
from tests.auth_helpers import issue_oauth_token, issue_session_token

PUBLIC_URL = "http://127.0.0.1:8765"

# The four documents of the personal knowledge base of Alice: one entity each, with its real and fictional statements (rule U6: the evidence row holds the judgement of the document).
_ALICE_DOCS: dict[str, dict[str, Any]] = {
    "real": {"doc_id": "doc_real_000001", "title": "Quantum Paper", "url": "https://example.com/physics", "entity_id": "ent_phys_000001", "name": "Physics", "worldview": "real", "observations": ["Physics studies matter and energy."], "fictional_observations": []},
    "fictional": {"doc_id": "doc_fic_0000002", "title": "Chronicle of 갑", "url": "https://example.com/fiction/gap", "entity_id": "ent_gap_0000002", "name": "갑", "worldview": "fictional", "observations": [], "fictional_observations": ["갑 rules the kingdom of Eldoria."]},
    "mixed": {"doc_id": "doc_mix_0000003", "title": "Historical Novel of London", "url": "https://example.com/mixed", "entity_id": "ent_lon_0000003", "name": "London", "worldview": "real", "observations": ["London is the capital of England."], "fictional_observations": ["The hero of the novel lives in London."]},
    "unjudged": {"doc_id": "doc_unj_0000004", "title": "Unjudged Note", "url": "https://example.com/unjudged", "entity_id": "ent_opt_0000004", "name": "Optics", "worldview": None, "observations": ["Optics studies light."], "fictional_observations": []},
}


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
    doc_alice_unjudged_id: str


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


def _seed_doc(conn: Any, *, kb_id: int, doc_id: str, title: str, url: str, entity_id: str, name: str, worldview: str | None, observations: list[str], fictional_observations: list[str]) -> None:
    """Write one extracted document with one entity: the stored extraction, the entity, and one observation proposition for each statement with the evidence row of the document."""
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
    dbm.set_document_detail(conn, doc_id, f"= {title}\n\nDetails about {name}.", format="adoc", html=f"<p>{title}</p>", kb_id=kb_id)
    entity: dict[str, Any] = {"name": name, "type": "Concept", "observations": observations, "fictional_observations": fictional_observations, "aliases": []}
    if worldview is not None:
        entity["worldview"] = worldview
    dbm.log_extraction(
        conn,
        document_id=doc_id,
        provider="mock",
        model="mock",
        prompt_version=PROMPT_VERSION,
        raw_response=json.dumps({"summary": f"Summary of {title}", "entities": [entity], "relations": []}, ensure_ascii=False),
        kb_id=kb_id,
    )
    dbm.upsert_entity(conn, Entity(id=entity_id, name=name, type="Concept", observations=[*observations, *fictional_observations], sources=[doc_id], worldview=worldview), kb_id=kb_id, commit=False)
    statements = [(text, "real" if worldview is not None else None) for text in observations] + [(text, "fictional") for text in fictional_observations]
    for text, evidence_worldview in statements:
        prop = dbm.upsert_proposition(conn, kb_id=kb_id, subject_entity_id=entity_id, predicate="observation", literal_text=text, commit=False)
        dbm.add_proposition_evidence(conn, proposition_id=prop["id"], kb_id=kb_id, document_id=doc_id, worldview=evidence_worldview, commit=False)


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
        shared_real = mgr.define_kb(
            "Real Science KB",
            description="Real KB",
            knowledge_type="real",
            is_public=True,
            account_id=alice.id,
            seed_entities=[{"type": "Concept", "name": name} for name in ("Physics", "Quantum", "London", "Optics")],
        )
        shared_fic = mgr.define_kb(
            "Fictional Lore KB",
            description="Fic KB",
            knowledge_type="fictional",
            is_public=True,
            account_id=alice.id,
            seed_entities=[{"type": "Concept", "name": name} for name in ("Eldoria", "갑")],
        )

        real_theme = themes_store.create_theme(conn, label="Real Theme", description="Real", knowledge_type="real")
        themes_store.update_theme(conn, int(real_theme["id"]), state="active")
        themes_store.add_theme_member(conn, theme_id=int(real_theme["id"]), kb_id=shared_real.id, source="admin", pinned=True)

        fic_theme = themes_store.create_theme(conn, label="Fic Theme", description="Fictional", knowledge_type="fictional")
        themes_store.update_theme(conn, int(fic_theme["id"]), state="active")
        themes_store.add_theme_member(conn, theme_id=int(fic_theme["id"]), kb_id=shared_fic.id, source="admin", pinned=True)

        for spec in _ALICE_DOCS.values():
            _seed_doc(conn, kb_id=alice_kb.id, **spec)
        # The units of the two shared knowledge bases are not judged: each one has the knowledge type of its knowledge base (rule U9).
        _seed_doc(conn, kb_id=shared_fic.id, doc_id="doc_shared_fic_1", title="Lore Seed", url="https://example.com/lore", entity_id="ent_sfic_000001", name="갑", worldview=None, observations=["갑 is the king of Eldoria."], fictional_observations=[])
        _seed_doc(conn, kb_id=shared_real.id, doc_id="doc_shared_real_1", title="Real Seed", url="https://example.com/real-seed", entity_id="ent_sreal_00001", name="Quantum", worldview=None, observations=["Quantum mechanics describes atoms."], fictional_observations=[])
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
            doc_alice_real_id=_ALICE_DOCS["real"]["doc_id"],
            doc_alice_fic_id=_ALICE_DOCS["fictional"]["doc_id"],
            doc_alice_mixed_id=_ALICE_DOCS["mixed"]["doc_id"],
            doc_alice_unjudged_id=_ALICE_DOCS["unjudged"]["doc_id"],
        )


_EXPECTED_COUNTS = {
    "real": {"real": 1, "fictional": 0, "unjudged": 0},
    "fictional": {"real": 0, "fictional": 1, "unjudged": 0},
    "mixed": {"real": 1, "fictional": 1, "unjudged": 0},
    "unjudged": {"real": 0, "fictional": 0, "unjudged": 1},
}


def test_schemas_and_openapi_yaml_list_the_unit_worldview_fields() -> None:
    with pytest.raises(ValidationError):
        UpdateKnowledgeBaseRequest.model_validate({"label": "X", "unknown_extra": 1})
    req = UpdateKnowledgeBaseRequest.model_validate({"knowledge_type": "real", "worldview_override": True, "reason": "Verified archive"})
    assert req.worldview_override is True and req.reason == "Verified archive"
    # The document worldview hint is removed (rule U1): the sealed request refuses it.
    with pytest.raises(ValidationError):
        UpdateDocumentRequest.model_validate({"worldview_hint": "real"})

    # One extraction specification for each personal knowledge base: the agent judges each unit (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 5).
    spec = ce.get_extraction_spec()
    validated = ExtractionSpecResponse.model_validate(spec)
    assert "worldview" not in validated.ontology
    with pytest.raises(ValidationError):
        ExtractionSpecResponse.model_validate({**spec, "extra_top_field": True})
    personal_summary = {
        "number": None,
        "label": "L",
        "description": "",
        "is_personal": True,
        "is_shared": False,
        "is_public": False,
        "knowledge_type": None,
        "effective_knowledge_type": None,
        "join_policy": "approval",
        "state": "active",
        "presentation_enabled": False,
        "stats": {"documents": 0, "entities": 0, "relations": 0},
        "created_at": 1.0,
        "updated_at": 1.0,
    }
    assert KnowledgeBaseSummary.model_validate(personal_summary).effective_knowledge_type is None
    with pytest.raises(ValidationError):
        KnowledgeBaseSummary.model_validate({**personal_summary, "unexpected": 1})

    yaml_text = build_v1_openapi_yaml()
    for present in ("effective_knowledge_type", "worldview_override", "/api/v1/extraction/spec", "statement_counts", "observation_worldviews", "relation_worldview", "mixed"):
        assert present in yaml_text, present
    for absent in ("worldview_hint", "effective_worldview", "contribution_worldview_reason", "worldview_reason", "fiction_share", "fiction_like_documents"):
        assert absent not in yaml_text, absent


def test_v1_kb_summary_gives_no_knowledge_type_to_a_personal_kb_and_enforces_firewall_and_audit(wv_world: _World) -> None:
    w = wv_world
    r_list = w.client.get("/api/v1/kbs", headers=_bearer(w.alice_oauth_readonly))
    assert r_list.status_code == 200, r_list.text
    list_body = r_list.json()
    # Rule U1: a personal knowledge base has no knowledge type, also when it holds fictional units.
    assert list_body["personal_kb"]["knowledge_type"] is None
    assert list_body["personal_kb"]["effective_knowledge_type"] is None
    by_num = {item["number"]: item for item in list_body["items"]}
    assert by_num[w.shared_real_number]["effective_knowledge_type"] == "real"
    assert by_num[w.shared_fic_number]["effective_knowledge_type"] == "fictional"

    r_get = w.client.get("/api/v1/kbs/personal", headers=_bearer(w.alice_oauth_readonly))
    assert r_get.status_code == 200
    # The detail response leaves out a null value.
    assert r_get.json()["knowledge_base"].get("knowledge_type") is None
    assert r_get.json()["knowledge_base"].get("effective_knowledge_type") is None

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


def test_v1_contributions_apply_the_projection_for_a_real_kb(wv_world: _World) -> None:
    w = wv_world
    # Personal -> shared real: the projection refuses a document that has a unit that is not judged, or no real statement (design Section 9, row 1).
    for doc_id, code in ((w.doc_alice_fic_id, worldview.REFUSAL_NO_REAL_STATEMENT), (w.doc_alice_unjudged_id, worldview.REFUSAL_UNJUDGED)):
        resp = w.client.post(f"/api/v1/kbs/{w.shared_real_number}/contributions", json={"document_id": doc_id}, headers=_bearer(w.alice_oauth_write))
        assert resp.status_code == 403, resp.text
        err = resp.json()["error"]
        assert err["code"] == code
        assert err["details"] == {"target_worldview": "real", "operation": "contribute"}

    # A document with a real statement and a fictional statement goes in with the real statement only.
    mixed = w.client.post(f"/api/v1/kbs/{w.shared_real_number}/contributions", json={"document_id": w.doc_alice_mixed_id}, headers=_bearer(w.alice_oauth_write))
    assert mixed.status_code == 201, mixed.text
    assert (mixed.json()["kept_statements"], mixed.json()["dropped_statements"]) == (1, 1)

    # Personal -> shared fictional: each unit passes (design Section 9, row 2).
    fic = w.client.post(f"/api/v1/kbs/{w.shared_fic_number}/contributions", json={"document_id": w.doc_alice_fic_id}, headers=_bearer(w.alice_oauth_write))
    assert fic.status_code == 201, fic.text
    assert (fic.json()["kept_statements"], fic.json()["dropped_statements"]) == (1, 0)


def test_v1_and_legacy_extraction_spec_is_one_specification(wv_world: _World) -> None:
    """One extraction specification (`agent-extract-v4`) serves each personal knowledge base: the agent judges the worldview of each unit (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 5)."""
    w = wv_world
    for prefix in ("/api/v1/extraction/spec", "/api/client-extraction/spec"):
        r_anon = w.client.get(prefix)
        assert r_anon.status_code == 200, r_anon.text
        spec = r_anon.json()
        assert spec["schema_version"] == "agent-extract-v4" and spec["prompt_version"] == PROMPT_VERSION
        assert "worldview" not in spec["ontology"]
        assert "WORLDVIEW OF AN ENTITY" in spec["prompts"]["extract_system_prompt"]
        r_auth = w.client.get(f"{prefix}?kb=personal", headers=_bearer(w.alice_oauth_readonly))
        assert r_auth.status_code == 200, r_auth.text
        assert r_auth.json() == spec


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

    # Flip back to fictional before subsequent checks.
    w.client.cookies.clear()
    assert w.client.patch(f"/kb/{w.shared_fic_number}/", json={"knowledge_type": "fictional"}, headers=_cookie(w.alice_session_fresh)).status_code == 200

    # 3. POST /kb/{number}/forks retired
    w.client.cookies.clear()
    for target in (f"/kb/{w.shared_real_number}/forks", f"/kb/{w.shared_fic_number}/forks", f"/kb/{w.alice_personal_number}/forks"):
        r_retired = w.client.post(target, json={}, headers=_cookie(w.alice_session_fresh))
        assert r_retired.status_code in (404, 405), (target, r_retired.status_code)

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


def test_mcp_tools_knowledge_types_spec_and_contribution_firewall(wv_world: _World) -> None:
    w = wv_world
    conn = dbm.connect_existing(w.settings.db_file)
    try:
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

    # 1. kb_list and kb_overview: a personal knowledge base has no knowledge type (rule U1).
    listed = _mcp(w.client, w.alice_oauth_readonly, "kb_list", {})
    by_kb = {item["kb"]: item for item in listed["knowledge_bases"]}
    assert by_kb[w.alice_personal_number]["knowledge_type"] is None
    assert by_kb[w.alice_personal_number]["effective_knowledge_type"] is None
    assert by_kb[w.shared_real_number]["effective_knowledge_type"] == "real"
    assert by_kb[w.shared_fic_number]["effective_knowledge_type"] == "fictional"

    ov_pers = _mcp(w.client, w.alice_oauth_readonly, "kb_overview", {"kb": "personal"})
    assert ov_pers["knowledge_type"] is None and ov_pers["effective_knowledge_type"] is None
    ov_real = _mcp(w.client, w.alice_oauth_readonly, "kb_overview", {"kb": w.shared_real_number})
    assert ov_real["effective_knowledge_type"] == "real"

    # 2. extract_spec gives one specification (`agent-extract-v4`) and checks the access to `kb`
    spec = _mcp(w.client, w.alice_oauth_readonly, "extract_spec", {})
    assert spec["schema_version"] == "agent-extract-v4" and "worldview" not in spec["ontology"]
    assert _mcp(w.client, w.alice_oauth_readonly, "extract_spec", {"kb": "personal"})["schema_version"] == "agent-extract-v4"
    assert _mcp(w.client, w.alice_oauth_readonly, "extract_spec", {"kb": "0"})["error"] == "invalid_kb"
    assert _mcp(w.client, w.alice_oauth_readonly, "extract_spec", {"kb": w.bob_personal_number})["error"] == "kb_not_found"

    # 3. contrib_candidates gives the preview of the firewall for each document of a target (design Section 9).
    cands = _mcp(w.client, w.alice_oauth_readonly, "contrib_candidates", {"kb": w.shared_real_number})
    assert [t["kb"] for t in cands["targets"]] == [w.shared_real_number]
    real_target = cands["targets"][0]
    assert real_target["effective_knowledge_type"] == "real"
    # The score of a document comes from the signature of the target; this world has no signature, thus the list can be empty. Each listed document has the preview.
    by_doc = {d["document"]: d for d in real_target["documents"]}
    for doc_id, preview in by_doc.items():
        assert set(preview) >= {"refusal", "kept_statements", "dropped_statements"}, doc_id
    if w.doc_alice_real_id in by_doc:
        assert (by_doc[w.doc_alice_real_id]["refusal"], by_doc[w.doc_alice_real_id]["kept_statements"], by_doc[w.doc_alice_real_id]["dropped_statements"]) == (None, 1, 0)
    if w.doc_alice_mixed_id in by_doc:
        assert (by_doc[w.doc_alice_mixed_id]["refusal"], by_doc[w.doc_alice_mixed_id]["kept_statements"], by_doc[w.doc_alice_mixed_id]["dropped_statements"]) == (None, 1, 1)
    if w.doc_alice_unjudged_id in by_doc:
        assert by_doc[w.doc_alice_unjudged_id]["refusal"] == worldview.REFUSAL_UNJUDGED

    # 4. contrib_submit: the target of the real theme skips the fictional document with the reason of the firewall.
    sub_theme = _mcp(w.client, w.alice_oauth_write, "contrib_submit", {"document_ids": [w.doc_alice_fic_id], "theme": w.real_theme_number})
    assert "error" not in sub_theme, sub_theme
    [item] = sub_theme["items"]
    assert item["document"] == w.doc_alice_fic_id
    assert [(t["kb"], t["state"], t.get("reason")) for t in item["targets"]] == [(w.shared_real_number, "skipped", worldview.REFUSAL_NO_REAL_STATEMENT)]
    assert _mcp(w.client, w.alice_oauth_write, "contrib_submit", {"document_ids": [w.doc_alice_fic_id], "remote_kb": 999_999})["error"] == "kb_not_found"

    # 5. extract_submit in a fictional knowledge base never stores same_as. based_on is not a field of the agent schema (PO1 (a) of EXTRACTION_PATH_PARITY_DESIGN.md): a payload that sends it gets the normal schema error.
    staged = _mcp(w.client, w.alice_oauth_write, "extract_stage", {"text": "Fictional chronicle of 갑 modeled on wd:Q999999.", "title": "Chronicle II"})
    doc_id = staged["document_id"]
    claimed = _mcp(w.client, w.alice_oauth_write, "extract_claim", {"document_id": doc_id})
    payload = {
        "schema_version": "agent-extract-v4",
        "model": "gemini-3.8-flash",
        "summary": "Chronicle II depicts the fictional figure 갑 inspired by a historical archive.",
        "detail": "= Chronicle II\n\n== Overview\n\nChronicle II depicts the fictional figure 갑 inspired by a historical archive.",
        "key_claims": ["갑 appears in Chronicle II."],
        "entities": [
            {
                "name": "갑",
                "type": "Person",
                "worldview": "fictional",
                "observations": ["Fictional character in Chronicle II."],
                "aliases": [],
            }
        ],
        "relations": [],
    }
    with_based_on = {**payload, "entities": [{**payload["entities"][0], "based_on": ["wd:Q999999"]}]}
    refused = _mcp(w.client, w.alice_oauth_write, "extract_submit", {"document_id": doc_id, "claim_token": claimed["claim_token"], "expected_content_hash": claimed["expected_content_hash"], "payload": with_based_on, "dry_run": True})
    assert refused["ok"] is False and [(e["code"], e["field"]) for e in refused["errors"]] == [("schema_validation_error", "entities.0.based_on")], refused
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
        assert "based_on" not in props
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


def test_documents_carry_statement_counts_and_the_worldview_hint_is_closed(wv_world: _World) -> None:
    w = wv_world
    expected = {spec["doc_id"]: _EXPECTED_COUNTS[key] for key, spec in _ALICE_DOCS.items()}

    # 1. GET /documents: each document has its statement counts; no worldview hint, and no knowledge type for the personal knowledge base.
    w.client.cookies.clear()
    r_pers_docs = w.client.get("/documents", headers=_cookie(w.alice_session_fresh))
    assert r_pers_docs.status_code == 200, r_pers_docs.text
    pers_body = r_pers_docs.json()
    assert "effective_knowledge_type" not in pers_body
    by_id = {d["id"]: d for d in pers_body["documents"]}
    for doc_id, counts in expected.items():
        assert by_id[doc_id]["statement_counts"] == counts, doc_id
        assert "worldview_hint" not in by_id[doc_id]

    # 2. API v1 list and detail.
    w.client.cookies.clear()
    r_v1_list = w.client.get("/api/v1/kbs/personal/documents", headers=_bearer(w.alice_oauth_readonly))
    assert r_v1_list.status_code == 200, r_v1_list.text
    v1_by_id = {d["id"]: d for d in r_v1_list.json()["items"]}
    for doc_id, counts in expected.items():
        assert v1_by_id[doc_id]["statement_counts"] == counts, doc_id
    r_v1_detail = w.client.get(f"/api/v1/kbs/personal/documents/{w.doc_alice_mixed_id}", headers=_bearer(w.alice_oauth_readonly))
    assert r_v1_detail.status_code == 200, r_v1_detail.text
    detail = r_v1_detail.json()
    assert detail["statement_counts"] == {"real": 1, "fictional": 1, "unjudged": 0}
    assert "worldview_hint" not in detail and "effective_worldview" not in detail
    [london] = [e for e in detail["entities"] if e["id"] == _ALICE_DOCS["mixed"]["entity_id"]]
    assert (london["worldview"], london["mixed"]) == ("real", True)

    # 3. MCP doc_list and doc_get.
    mcp_list = _mcp(w.client, w.alice_oauth_readonly, "doc_list", {"kb": "personal"})
    mcp_by_id = {d["id"]: d for d in mcp_list["documents"]}
    for doc_id, counts in expected.items():
        assert mcp_by_id[doc_id]["statement_counts"] == counts, doc_id
    mcp_doc = _mcp(w.client, w.alice_oauth_readonly, "doc_get", {"kb": "personal", "document_id": w.doc_alice_unjudged_id})
    assert mcp_doc["statement_counts"] == {"real": 0, "fictional": 0, "unjudged": 1}

    # 4. PATCH with worldview_hint is a validation error, in a personal and in a shared knowledge base.
    for kb_ref, doc_id in (("personal", w.doc_alice_unjudged_id), (w.shared_real_number, "doc_shared_real_1")):
        w.client.cookies.clear()
        r_patch = w.client.patch(f"/api/v1/kbs/{kb_ref}/documents/{doc_id}", json={"worldview_hint": "real"}, headers=_cookie(w.alice_session_fresh))
        assert r_patch.status_code == 422, r_patch.text
        assert r_patch.json()["error"]["code"] == "validation_error"

    # 5. Legacy POST /kb/{number}/contributions: the refusal has the code of the projection and no worldview_reason; a copy gives the counts of the projection.
    w.client.cookies.clear()
    r_leg_unj = w.client.post(f"/kb/{w.shared_real_number}/contributions", json={"document": w.doc_alice_unjudged_id}, headers=_cookie(w.alice_session_fresh))
    assert r_leg_unj.status_code == 403, r_leg_unj.text
    assert r_leg_unj.json() == {"error": worldview.REFUSAL_UNJUDGED, "target_worldview": "real", "operation": "contribute"}
    r_leg_mixed = w.client.post(f"/kb/{w.shared_real_number}/contributions", json={"document": w.doc_alice_mixed_id}, headers=_cookie(w.alice_session_fresh))
    assert r_leg_mixed.status_code == 201, r_leg_mixed.text
    assert (r_leg_mixed.json()["kept_statements"], r_leg_mixed.json()["dropped_statements"]) == (1, 1)


def test_entity_and_graph_views_carry_the_unit_worldview_and_mixed(wv_world: _World) -> None:
    w = wv_world
    mixed_spec = _ALICE_DOCS["mixed"]

    # 1. Entity detail: the worldview, "mixed" (rule U5), and the worldview of each observation in the order of the observations.
    r_entity = w.client.get(f"/api/v1/kbs/personal/entities/{mixed_spec['entity_id']}", headers=_bearer(w.alice_oauth_readonly))
    assert r_entity.status_code == 200, r_entity.text
    entity = r_entity.json()
    assert (entity["worldview"], entity["mixed"]) == ("real", True)
    assert entity["observations"] == [*mixed_spec["observations"], *mixed_spec["fictional_observations"]]
    assert entity["observation_worldviews"] == ["real", "fictional"]
    assert {p["worldview"] for p in entity.get("propositions", []) if p.get("predicate") == "observation"} <= {"real", "fictional"}

    mcp_entity = _mcp(w.client, w.alice_oauth_readonly, "entity_get", {"kb": "personal", "entity_id": mixed_spec["entity_id"]})
    assert (mcp_entity["worldview"], mcp_entity["mixed"], mcp_entity["observation_worldviews"]) == ("real", True, ["real", "fictional"])

    # 2. Graph of the personal knowledge base: a unit that is not judged stays not judged (rule U9 does not apply to a personal knowledge base).
    r_graph = w.client.get("/api/v1/kbs/personal/graph", headers=_bearer(w.alice_oauth_readonly))
    assert r_graph.status_code == 200, r_graph.text
    nodes = {n["id"]: n for n in r_graph.json()["entities"]}
    assert (nodes[_ALICE_DOCS["real"]["entity_id"]]["worldview"], nodes[_ALICE_DOCS["real"]["entity_id"]]["mixed"]) == ("real", False)
    assert nodes[_ALICE_DOCS["fictional"]["entity_id"]]["worldview"] == "fictional"
    assert nodes[mixed_spec["entity_id"]]["mixed"] is True
    assert nodes[_ALICE_DOCS["unjudged"]["entity_id"]]["worldview"] is None

    # 3. Graph of a shared fictional knowledge base: a unit that is not judged has the knowledge type of the knowledge base (rule U9).
    r_fic_graph = w.client.get(f"/api/v1/kbs/{w.shared_fic_number}/graph", headers=_bearer(w.alice_oauth_readonly))
    assert r_fic_graph.status_code == 200, r_fic_graph.text
    fic_nodes = r_fic_graph.json()["entities"]
    assert fic_nodes and all(n["worldview"] == "fictional" and n["mixed"] is False for n in fic_nodes)


def test_http_e2e_agent_extraction_with_judged_statements_reaches_views_and_real_contribution(wv_world: _World) -> None:
    w = wv_world
    # Step 1: Stage, claim, and submit a document whose entity is real and has one real and one fictional statement.
    staged = _mcp(w.client, w.alice_oauth_write, "extract_stage", {"text": "A report about the Port of Busan, and a novel scene set there.", "title": "Busan Report 2026"})
    doc_id = staged["document_id"]
    claimed = _mcp(w.client, w.alice_oauth_write, "extract_claim", {"document_id": doc_id})
    payload = {
        "schema_version": "agent-extract-v4",
        "model": "gemini-3.8-flash",
        "summary": "A report about the Port of Busan with a scene of a novel.",
        "detail": "= Busan Report 2026\n\n== Port\n\nThe Port of Busan is the largest port of Korea.",
        "key_claims": ["The Port of Busan is the largest port of Korea."],
        "entities": [
            {
                "name": "Port of Busan",
                "type": "Place",
                "worldview": "real",
                "observations": ["The Port of Busan is the largest port of Korea."],
                "fictional_observations": ["The detective of the novel hides in the Port of Busan."],
                "aliases": [],
            }
        ],
        "relations": [],
    }
    submitted = _mcp(w.client, w.alice_oauth_write, "extract_submit", {"document_id": doc_id, "claim_token": claimed["claim_token"], "expected_content_hash": claimed["expected_content_hash"], "payload": payload, "dry_run": False})
    assert submitted["ok"] is True and submitted["committed"] is True, submitted

    # Step 2: The document list and the document detail show one real and one fictional statement.
    w.client.cookies.clear()
    docs = w.client.get("/documents", headers=_cookie(w.alice_session_fresh))
    assert docs.status_code == 200, docs.text
    assert next(d for d in docs.json()["documents"] if d["id"] == doc_id)["statement_counts"] == {"real": 1, "fictional": 1, "unjudged": 0}
    w.client.cookies.clear()
    detail = w.client.get(f"/api/v1/kbs/personal/documents/{doc_id}", headers=_bearer(w.alice_oauth_readonly))
    assert detail.status_code == 200, detail.text
    assert detail.json()["statement_counts"] == {"real": 1, "fictional": 1, "unjudged": 0}
    [port] = [e for e in detail.json()["entities"] if e["name"] == "Port of Busan"]
    assert (port["worldview"], port["mixed"]) == ("real", True)

    # Step 3: The entity detail gives the worldview of each observation.
    entity = w.client.get(f"/api/v1/kbs/personal/entities/{port['id']}", headers=_bearer(w.alice_oauth_readonly))
    assert entity.status_code == 200, entity.text
    worldview_by_text = dict(zip(entity.json()["observations"], entity.json()["observation_worldviews"], strict=True))
    assert worldview_by_text["The Port of Busan is the largest port of Korea."] == "real"
    assert worldview_by_text["The detective of the novel hides in the Port of Busan."] == "fictional"

    # Step 4: A contribution to the real shared knowledge base keeps the real statement and drops the fictional statement.
    contributed = w.client.post(f"/kb/{w.shared_real_number}/contributions", json={"document": doc_id}, headers=_cookie(w.alice_session_fresh))
    assert contributed.status_code == 201, contributed.text
    assert contributed.json()["contribution"]["document"] is not None
    assert (contributed.json()["kept_statements"], contributed.json()["dropped_statements"]) == (1, 1)


def test_v1_worldview_curation_endpoints_auth_and_dispute_resolution(wv_world: _World) -> None:
    w = wv_world
    bob_fresh = issue_session_token(w.settings, account_id=w.bob_id, scope="owner", authenticated_ago=0.0)
    db_conn = dbm.connect_existing(w.settings.db_file)
    try:
        alice_kb_id = w.alice_personal_id
        # Seed a real entity with wd:Q937, a target real entity with wd:Q5, and a conflicting cross-doc proposition.
        db_conn.execute(
            "INSERT INTO entities (id, kb_id, type, name, norm_name, aliases, props, observations, sources, provisional, created_at, updated_at, worldview, worldview_source) VALUES (?, ?, 'Person', 'Albert Einstein', 'albert einstein', '[]', ?, ?, ?, 0, 1.0, 1.0, 'real', 'extracted')",
            ("ent_einstein", alice_kb_id, json.dumps({"same_as": ["wd:Q937"]}), json.dumps(["Einstein published relativity."]), json.dumps([w.doc_alice_real_id])),
        )
        db_conn.execute(
            "INSERT INTO entities (id, kb_id, type, name, norm_name, aliases, props, observations, sources, provisional, created_at, updated_at, worldview, worldview_source) VALUES (?, ?, 'Place', 'Ulm', 'ulm', '[]', ?, ?, ?, 0, 1.0, 1.0, 'real', 'extracted')",
            ("ent_ulm", alice_kb_id, json.dumps({"same_as": ["wd:Q3012"]}), json.dumps(["Ulm is a German city."]), json.dumps([w.doc_alice_real_id])),
        )
        obs_prop = dbm.upsert_proposition(
            db_conn,
            kb_id=alice_kb_id,
            subject_entity_id="ent_einstein",
            predicate="observation",
            literal_text="Einstein published relativity.",
            worldview="real",
            worldview_source="extracted",
            commit=False,
        )
        dbm.add_proposition_evidence(
            db_conn,
            proposition_id=obs_prop["id"],
            kb_id=alice_kb_id,
            document_id=w.doc_alice_real_id,
            quote="Einstein published relativity.",
            worldview="real",
            worldview_source="extracted",
            commit=False,
        )
        # Disputed relation proposition: real evidence in doc_real vs fictional evidence in doc_mixed.
        rel_prop = dbm.upsert_proposition(
            db_conn,
            kb_id=alice_kb_id,
            subject_entity_id="ent_einstein",
            predicate="located_in",
            object_entity_id="ent_ulm",
            worldview="real",
            worldview_source="extracted",
            commit=False,
        )
        dbm.add_proposition_evidence(
            db_conn,
            proposition_id=rel_prop["id"],
            kb_id=alice_kb_id,
            document_id=w.doc_alice_real_id,
            quote="Born in Ulm.",
            worldview="real",
            worldview_source="extracted",
            commit=False,
        )
        dbm.add_proposition_evidence(
            db_conn,
            proposition_id=rel_prop["id"],
            kb_id=alice_kb_id,
            document_id=w.doc_alice_mixed_id,
            quote="Fictional retelling.",
            worldview="fictional",
            worldview_source="extracted",
            commit=False,
        )
        dbm.sync_proposition_worldview(db_conn, [obs_prop["id"], rel_prop["id"]], commit=False)
        db_conn.execute(
            "INSERT INTO relations (id, kb_id, type, source_id, target_id, props, sources, confidence, provisional, created_at, origin, worldview) VALUES ('rel_einstein_ulm', ?, 'located_in', 'ent_einstein', 'ent_ulm', '{}', ?, 1.0, 0, 1.0, 'asserted', 'real')",
            (alice_kb_id, json.dumps([w.doc_alice_real_id])),
        )
        db_conn.commit()
    finally:
        db_conn.close()

    # 1) Auth checks on personal KB: non-owner (Bob) is refused; readonly/write token is refused by access="owner"; owner (Alice) passes.
    w.client.cookies.clear()
    r_non_owner = w.client.patch(
        f"/api/v1/kbs/{w.alice_personal_number}/entities/ent_einstein/worldview",
        json={"worldview": "fictional"},
        headers=_cookie(bob_fresh),
    )
    assert r_non_owner.status_code in (403, 404)

    r_write_token = w.client.patch(
        "/api/v1/kbs/personal/entities/ent_einstein/worldview",
        json={"worldview": "fictional"},
        headers=_bearer(w.alice_oauth_write),
    )
    assert r_write_token.status_code in (403, 404)

    # 2) Enriched GET /entity & GET /graph expose worldview_source, worldview_disputed, can_edit_worldview, proposition_id, and wikidata_qid.
    w.client.cookies.clear()
    ent_before = w.client.get("/api/v1/kbs/personal/entities/ent_einstein", headers=_cookie(w.alice_session_fresh))
    assert ent_before.status_code == 200, ent_before.text
    eb = ent_before.json()
    assert eb["can_edit_worldview"] is True
    assert eb["worldview_source"] == "extracted"
    assert eb["wikidata_qid"] == "Q937"
    assert eb["observation_proposition_ids"] == [obs_prop["id"]]
    assert eb["relations"][0]["proposition_id"] == rel_prop["id"]
    assert eb["relations"][0]["worldview_disputed"] is True
    assert eb["propositions"][1]["worldview_disputed"] is True or any(p["id"] == rel_prop["id"] and p["worldview_disputed"] is True for p in eb["propositions"])

    graph_before = w.client.get("/api/v1/kbs/personal/graph", headers=_cookie(w.alice_session_fresh))
    assert graph_before.status_code == 200, graph_before.text
    gb = graph_before.json()
    assert gb["can_edit_worldview"] is True
    assert any(r.get("proposition_id") == rel_prop["id"] and r.get("worldview_disputed") is True for r in gb["relations"])

    # 3) Wikidata QuickStatements export succeeds for real entity with wd:Q937.
    qs_resp = w.client.get("/api/v1/kbs/personal/entities/ent_einstein/wikidata-export", headers=_cookie(w.alice_session_fresh))
    assert qs_resp.status_code == 200, qs_resp.text
    assert qs_resp.json()["qid"] == "Q937"
    assert "Q937\tP276\tQ3012" in qs_resp.json()["quickstatements"]

    # 4) Resolve disputed proposition via PATCH -> clears worldview_disputed, sets worldview_source='human_curated', invalidates graph cache.
    prop_patch = w.client.patch(
        f"/api/v1/kbs/personal/propositions/{rel_prop['id']}/worldview",
        json={"worldview": "real", "reason": "Confirmed biography"},
        headers=_cookie(w.alice_session_fresh),
    )
    assert prop_patch.status_code == 200, prop_patch.text
    assert prop_patch.json() == {
        "proposition_id": rel_prop["id"],
        "worldview": "real",
        "worldview_source": "human_curated",
        "worldview_disputed": False,
        "subject_entity_id": "ent_einstein",
        "object_entity_id": "ent_ulm",
        "subject_mixed": False,
        "object_mixed": False,
    }
    graph_after_prop = w.client.get("/api/v1/kbs/personal/graph", headers=_cookie(w.alice_session_fresh))
    assert any(r.get("proposition_id") == rel_prop["id"] and r.get("worldview_disputed") is False and r.get("worldview_source") == "human_curated" for r in graph_after_prop.json()["relations"])

    # 5) Curate entity to fictional -> strips same_as wd:Q937 and Wikidata export returns 422.
    ent_patch = w.client.patch(
        "/api/v1/kbs/personal/entities/ent_einstein/worldview",
        json={"worldview": "fictional", "reason": "Reclassified"},
        headers=_cookie(w.alice_session_fresh),
    )
    assert ent_patch.status_code == 200, ent_patch.text
    assert ent_patch.json() == {
        "entity_id": "ent_einstein",
        "worldview": "fictional",
        "worldview_source": "human_curated",
        "mixed": False,
        "same_as_stripped": True,
    }
    qs_refused = w.client.get("/api/v1/kbs/personal/entities/ent_einstein/wikidata-export", headers=_cookie(w.alice_session_fresh))
    assert qs_refused.status_code == 422
    assert qs_refused.json()["error"]["code"] == "wikidata_export_ineligible"

    # 6) Shared KB auth check: Bob joins as active regular member (forbidden, 403); Alice (moderator) succeeds (200).
    w.client.cookies.clear()
    r_open = w.client.patch(f"/api/v1/kbs/{w.shared_real_number}", json={"join_policy": "open"}, headers=_cookie(w.alice_session_fresh))
    assert r_open.status_code == 200, r_open.text
    w.client.cookies.clear()
    r_bob_join = w.client.post(f"/api/v1/kbs/{w.shared_real_number}/members", headers=_cookie(bob_fresh))
    assert r_bob_join.status_code == 201, r_bob_join.text
    assert r_bob_join.json()["membership"]["state"] == "active"
    w.client.cookies.clear()
    r_mem_deny = w.client.patch(
        f"/api/v1/kbs/{w.shared_real_number}/entities/ent_sreal_00001/worldview",
        json={"worldview": "fictional"},
        headers=_cookie(bob_fresh),
    )
    assert r_mem_deny.status_code == 403
    r_mod_ok = w.client.patch(
        f"/api/v1/kbs/{w.shared_real_number}/entities/ent_sreal_00001/worldview",
        json={"worldview": "real", "reason": "Verified real physics topic"},
        headers=_cookie(w.alice_session_fresh),
    )
    assert r_mod_ok.status_code == 200, r_mod_ok.text
    assert r_mod_ok.json()["worldview_source"] == "human_curated"


def test_moderation_list_exposes_worldview_projection_and_rejections(wv_world: _World) -> None:
    w = wv_world
    bob_fresh = issue_session_token(w.settings, account_id=w.bob_id, scope="owner", authenticated_ago=0.0)
    # Seed two documents in Bob's personal KB: one fictional-only (to get wrong_knowledge_type rejection) and one mixed (to get worldview_projection).
    db_conn = dbm.connect_existing(w.settings.db_file)
    try:
        _seed_doc(
            db_conn,
            kb_id=w.bob_personal_id,
            doc_id="doc_bob_fic_1",
            title="Bob Pure Fiction",
            url="https://example.com/bob-fic",
            entity_id="ent_bob_fic_1",
            name="Unicorn Lore",
            worldview="fictional",
            observations=[],
            fictional_observations=["Unicorns guard the forest."],
        )
        _seed_doc(
            db_conn,
            kb_id=w.bob_personal_id,
            doc_id="doc_bob_mix_1",
            title="Bob Mixed History",
            url="https://example.com/bob-mix",
            entity_id="ent_bob_mix_1",
            name="Paris",
            worldview="real",
            observations=["Paris is the capital of France."],
            fictional_observations=["A phantom lives beneath Paris."],
        )
        db_conn.commit()
    finally:
        db_conn.close()

    # Bob contributes to shared_fic first? No, contribute mixed doc to shared_real -> pending with worldview_projection!
    # Also create a pending contribution from Bob on shared_fic (or another real doc on shared_real) and reject it with wrong_knowledge_type.
    w.client.cookies.clear()
    _seed_doc_conn = dbm.connect_existing(w.settings.db_file)
    try:
        _seed_doc(
            _seed_doc_conn,
            kb_id=w.bob_personal_id,
            doc_id="doc_bob_real_rej",
            title="Bob Disputed Submission",
            url="https://example.com/bob-rej",
            entity_id="ent_bob_real_rej",
            name="Lyon",
            worldview="real",
            observations=["Lyon is a French city."],
            fictional_observations=[],
        )
        _seed_doc_conn.commit()
    finally:
        _seed_doc_conn.close()

    # Bob joins shared_real as an active member so his contributions land in the pending moderation queue.
    w.client.cookies.clear()
    r_open = w.client.patch(f"/api/v1/kbs/{w.shared_real_number}", json={"join_policy": "open"}, headers=_cookie(w.alice_session_fresh))
    assert r_open.status_code == 200, r_open.text
    w.client.cookies.clear()
    r_join = w.client.post(f"/api/v1/kbs/{w.shared_real_number}/members", headers=_cookie(bob_fresh))
    assert r_join.status_code == 201, r_join.text
    assert r_join.json()["membership"]["state"] == "active"

    # Submit doc_bob_real_rej via theme so the copy lands in the pending moderation queue.
    w.client.cookies.clear()
    r_sub_rej = w.client.post("/submissions", json={"documents": ["doc_bob_real_rej"], "theme": w.real_theme_number}, headers=_cookie(bob_fresh))
    assert r_sub_rej.status_code == 201, r_sub_rej.text
    rej_targets = r_sub_rej.json()["submission"]["items"][0]["targets"]
    rej_num = next(t["contribution"] for t in rej_targets if t["knowledge_base"] == w.shared_real_number)

    # Moderator Alice rejects rej_num with wrong_knowledge_type.
    w.client.cookies.clear()
    r_reject = w.client.patch(
        f"/api/v1/kbs/{w.shared_real_number}/contributions/{rej_num}",
        json={"action": "reject", "reason": "wrong_knowledge_type"},
        headers=_cookie(w.alice_session_fresh),
    )
    assert r_reject.status_code == 200, r_reject.text

    # Bob now submits doc_bob_mix_1 via theme -> pending in shared_real with kept=1, dropped=1 -> worldview_projection.
    w.client.cookies.clear()
    r_sub_mix = w.client.post("/submissions", json={"documents": ["doc_bob_mix_1"], "theme": w.real_theme_number}, headers=_cookie(bob_fresh))
    assert r_sub_mix.status_code == 201, r_sub_mix.text
    mix_targets = r_sub_mix.json()["submission"]["items"][0]["targets"]
    mix_num = next(t["contribution"] for t in mix_targets if t["knowledge_base"] == w.shared_real_number)

    # Both v1 moderation list and server /kb/{number}/contributions list expose worldview_projection & worldview_rejections == 1.
    w.client.cookies.clear()
    v1_list = w.client.get(f"/api/v1/kbs/{w.shared_real_number}/contributions?include=review_help", headers=_cookie(w.alice_session_fresh))
    assert v1_list.status_code == 200, v1_list.text
    mix_item = next(c for c in v1_list.json()["items"] if c["number"] == mix_num)
    assert mix_item["worldview_projection"] == {"projected": True, "kept_statements": 1, "dropped_statements": 1, "requires_text_review": True}
    assert mix_item["contributor_reputation"]["worldview_rejections"] == 1

    legacy_list = w.client.get(f"/kb/{w.shared_real_number}/contributions?review_help=1", headers=_cookie(w.alice_session_fresh))
    assert legacy_list.status_code == 200, legacy_list.text
    legacy_mix = next(c for c in legacy_list.json()["contributions"] if c["number"] == mix_num)
    assert legacy_mix["worldview_projection"] == {"projected": True, "kept_statements": 1, "dropped_statements": 1, "requires_text_review": True}
    assert legacy_mix["contributor_reputation"]["worldview_rejections"] == 1
