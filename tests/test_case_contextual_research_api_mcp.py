"""Black-box acceptance and API/MCP parity tests for non-admin Shared KB Case contextual research (Milestone M4)."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from typing import Any

import httpx
import pytest
from starlette.testclient import TestClient

from claire.accounts import kb_access
from claire.api.accounts_routes import prepare_auth_db, prepare_client_db
from claire.api.server import create_app
from claire.collaboration import cases
from claire.core import ids
from claire.core.config import Settings
from claire.extract import provider as provider_mod
from claire.extract.prompts import PROMPT_VERSION
from claire.ontology.base import Document, Entity, Relation
from claire.store import accounts as accounts_store
from claire.store import db as dbm, kb_cases, kb_collab, permalinks
from claire.store.knowledge_base import KnowledgeBaseManager
from tests.auth_helpers import bearer_headers, issue_session_token
from tests.kb_paths import kb_number, step_up_headers

PUBLIC_URL = "http://127.0.0.1:8765"

_INTERNAL_INT_ID_KEYS = frozenset({
    "id",
    "kb_id",
    "case_id",
    "account_id",
    "owner_account_id",
    "created_by_account_id",
    "added_by_account_id",
    "author_account_id",
    "author_agent_id",
    "parent_entry_id",
    "key_slot",
    "scribe_terminated_by_account_id",
})


def _find_leaked_internal_int_keys(obj: Any, prefix: str = "") -> list[str]:
    leaks: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            path = f"{prefix}.{k}" if prefix else str(k)
            if k in _INTERNAL_INT_ID_KEYS and isinstance(v, int) and not isinstance(v, bool):
                if k == "id" and prefix.startswith(("kb_evidence.", "sources")):
                    pass
                else:
                    leaks.append(f"{path}={v!r}")
            leaks.extend(_find_leaked_internal_int_keys(v, path))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            leaks.extend(_find_leaked_internal_int_keys(item, f"{prefix}[{idx}]"))
    return leaks


def _make_settings(tmp_path: Path, *, gemini_api_key: str = "") -> Settings:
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
        CLAIRE_PROVIDER="mock",
        GEMINI_API_KEY=gemini_api_key,
    )


def _rpc(method: str, params: dict[str, Any] | None = None, req_id: int = 1) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}


def _call_mcp(client: TestClient, headers: dict[str, str], tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    client.cookies.clear()
    resp = client.post("/mcp", json=_rpc("tools/call", {"name": tool_name, "arguments": arguments}), headers=headers)
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert "result" in payload, payload
    return json.loads(payload["result"]["content"][0]["text"])


def _seed_doc_with_entity(
    conn: Any,
    *,
    kb_id: int,
    doc_id: str,
    title: str,
    url: str,
    entity_id: str,
    name: str,
    entity_type: str = "Concept",
    aliases: list[str] | None = None,
    observations: list[str] | None = None,
    hidden: bool = False,
    extraction_status: str = "extracted",
) -> None:
    obs = observations or [f"Observation about {name}."]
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
    conn.execute(
        "UPDATE documents SET hidden=?, extraction_status=? WHERE id=? AND kb_id=?",
        (1 if hidden else 0, extraction_status, doc_id, kb_id),
    )
    dbm.set_document_detail(conn, doc_id, f"= {title}\n\nDetails about {name}.", format="adoc", html=f"<p>{title}</p>", kb_id=kb_id)
    dbm.log_extraction(
        conn,
        document_id=doc_id,
        provider="mock",
        model="mock",
        prompt_version=PROMPT_VERSION,
        raw_response=json.dumps({"summary": f"Summary of {title}", "entities": [], "relations": []}, ensure_ascii=False),
        kb_id=kb_id,
    )
    dbm.upsert_entity(
        conn,
        Entity(
            id=entity_id,
            name=name,
            type=entity_type,
            aliases=aliases or [],
            observations=obs,
            sources=[doc_id],
            worldview=None,
        ),
        kb_id=kb_id,
        commit=False,
    )
    for text in obs:
        prop = dbm.upsert_proposition(conn, kb_id=kb_id, subject_entity_id=entity_id, predicate="observation", literal_text=text, commit=False)
        dbm.add_proposition_evidence(conn, proposition_id=prop["id"], kb_id=kb_id, document_id=doc_id, worldview=None, commit=False)
    permalinks.ensure_document(conn, doc_id, kb_id)
    permalinks.ensure_entity(conn, entity_id)


def _install_zero_llm_and_search_spies(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Fail immediately and count any attempted server LLM or external HTTP search call while keeping ASGI TestClient functional."""
    calls: dict[str, int] = {"provider": 0, "google_genai": 0, "external_http": 0}

    def _forbid_provider(*_args: Any, **_kwargs: Any) -> Any:
        calls["provider"] += 1
        raise AssertionError("Server LLM / provider method must not be invoked by Case contextual research")

    for method_name in ("research", "judge_gate", "summarize_search", "embed"):
        if hasattr(provider_mod.MockProvider, method_name):
            monkeypatch.setattr(provider_mod.MockProvider, method_name, _forbid_provider)

    orig_request = httpx.Client.request
    orig_async_send = httpx.AsyncClient.send

    def _guarded_sync_request(self: httpx.Client, method: str, url: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(self, TestClient):
            return orig_request(self, method, url, *args, **kwargs)
        calls["external_http"] += 1
        raise AssertionError(f"External synchronous HTTP request must not be made: {method} {url}")

    async def _guarded_async_send(self: httpx.AsyncClient, request: httpx.Request, *args: Any, **kwargs: Any) -> Any:
        if request.url.host in ("127.0.0.1", "localhost", "testserver"):
            return await orig_async_send(self, request, *args, **kwargs)
        calls["external_http"] += 1
        raise AssertionError(f"External asynchronous HTTP request must not be made: {request.method} {request.url}")

    monkeypatch.setattr(httpx.Client, "request", _guarded_sync_request)
    monkeypatch.setattr(httpx.AsyncClient, "send", _guarded_async_send)

    def _forbid_genai(*_args: Any, **_kwargs: Any) -> Any:
        calls["google_genai"] += 1
        raise AssertionError("google.genai must not be invoked by Case contextual research")

    fake_genai = types.ModuleType("google.genai")
    setattr(fake_genai, "Client", _forbid_genai)
    monkeypatch.setitem(sys.modules, "google.genai", fake_genai)
    return calls


def _setup_world(tmp_path: Path, *, gemini_api_key: str = "") -> dict[str, Any]:
    settings = _make_settings(tmp_path, gemini_api_key=gemini_api_key)
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()
    prepare_auth_db(settings.data_dir)
    prepare_client_db(settings.db_file)

    mgr = KnowledgeBaseManager(settings)
    conn = dbm.connect_existing(settings.db_file)
    try:
        acct_store = accounts_store.AccountStore(conn)
        acct_store.complete_setup(1, username="adminuser", display_name="Admin")
        admin = acct_store.admin()
        acct_store.set_setting("mode", "network", updated_by=admin.id)

        alice = acct_store.create_member(username="alice", display_name="Alice Moderator")
        bob = acct_store.create_member(username="bob", display_name="Bob Member")
        assert bob.username is not None
        carol = acct_store.create_member(username="carol", display_name="Carol Collaborator")
        dave = acct_store.create_member(username="dave", display_name="Dave Pending")
        eve = acct_store.create_member(username="eve", display_name="Eve Banned")
        frank = acct_store.create_member(username="frank", display_name="Frank Outsider")
        conn.commit()

        bob_personal = mgr.define_kb("Bob Personal", is_personal=True, is_public=False, account_id=bob.id)

        real_kb = mgr.define_kb(
            "Shared Maritime Desk",
            description="Shared real KB for case research",
            knowledge_type="real",
            is_public=True,
            account_id=alice.id,
            scribe_federation=True,
            scribe_note_visibility="kb",
            scribe_federation_scope="local_only",
            contributor_accounts=[bob.username],
            contributor_role="member",
        )
        fic_kb = mgr.define_kb(
            "Shared Fictional Lore",
            description="Shared fictional KB",
            knowledge_type="fictional",
            is_public=True,
            account_id=alice.id,
            scribe_federation=True,
            scribe_note_visibility="public",
            scribe_federation_scope="local_only",
            contributor_accounts=[bob.username],
            contributor_role="member",
        )
        disabled_kb = mgr.define_kb(
            "Disabled Scribe KB",
            description="Scribe federation disabled",
            knowledge_type="real",
            is_public=True,
            account_id=alice.id,
            scribe_federation=False,
            contributor_accounts=[bob.username],
            contributor_role="member",
        )
        terminated_kb = mgr.define_kb(
            "Terminated Scribe KB",
            description="Scribe federation will be terminated",
            knowledge_type="real",
            is_public=True,
            account_id=alice.id,
            scribe_federation=True,
            scribe_note_visibility="kb",
            scribe_federation_scope="local_only",
            contributor_accounts=[bob.username],
            contributor_role="member",
        )
        archived_kb = mgr.define_kb(
            "Archived Scribe KB",
            description="Archived KB",
            knowledge_type="real",
            is_public=True,
            account_id=alice.id,
            scribe_federation=True,
            scribe_note_visibility="kb",
            scribe_federation_scope="local_only",
            contributor_accounts=[bob.username],
            contributor_role="member",
        )
        other_kb = mgr.define_kb(
            "Frank Isolated KB",
            description="Cross-KB isolation target",
            knowledge_type="real",
            is_public=True,
            account_id=frank.id,
            scribe_federation=True,
            scribe_note_visibility="kb",
            scribe_federation_scope="local_only",
        )

        kb_collab.add_membership(conn, kb_id=real_kb.id, account_id=carol.id, role="collaborator", state="active", decided_by_account_id=alice.id)
        kb_collab.add_membership(conn, kb_id=real_kb.id, account_id=dave.id, role="member", state="pending", decided_by_account_id=alice.id)
        kb_collab.add_membership(conn, kb_id=real_kb.id, account_id=eve.id, role="member", state="banned", decided_by_account_id=alice.id)

        _seed_doc_with_entity(
            conn,
            kb_id=real_kb.id,
            doc_id="doc_real_1",
            title="Vessel Orion Harbor Manifest",
            url="https://maritime.example.org/orion",
            entity_id="ent_orion",
            name="Vessel Orion",
            entity_type="Ship",
            aliases=["Orion-IV"],
            observations=["Docked at Pier 4.", "Cleared customs inspection."],
            hidden=False,
        )
        _seed_doc_with_entity(
            conn,
            kb_id=real_kb.id,
            doc_id="doc_real_2",
            title="Pier 4 Telemetry",
            url="https://maritime.example.org/pier4",
            entity_id="ent_pier4",
            name="Pier 4",
            entity_type="Facility",
            observations=["Pier 4 handles northern cargo."],
            hidden=False,
        )
        _seed_doc_with_entity(
            conn,
            kb_id=real_kb.id,
            doc_id="doc_real_hidden",
            title="Classified Orion Signal",
            url="https://maritime.example.org/secret-orion",
            entity_id="ent_hidden_orion",
            name="Secret Orion Beacon",
            entity_type="Device",
            observations=["Classified signal reading."],
            hidden=True,
        )
        dbm.upsert_relation(
            conn,
            Relation(source_id="ent_orion", type="docked_at", target_id="ent_pier4", sources=["doc_real_1"]),
            kb_id=real_kb.id,
            commit=False,
        )
        _seed_doc_with_entity(
            conn,
            kb_id=fic_kb.id,
            doc_id="doc_fic_1",
            title="Chronicles of Eldoria",
            url="http://lore.example.org/eldoria",
            entity_id="ent_eldoria",
            name="Eldoria",
            entity_type="Realm",
            observations=["Eldoria lies across the Silver Sea."],
            hidden=False,
        )

        # Register agents for non-admin members via direct domain call (no admin privilege).
        bob_agent = cases.register_agent(
            conn,
            owner_account_id=bob.id,
            agent_slug="bob-researcher",
            display_name="Bob Researcher",
            model_name="claude-sonnet-4",
            client_kind="claude",
            persona_summary="Non-admin member case researcher",
            now=1000.0,
        )
        bob_paused = cases.register_agent(
            conn,
            owner_account_id=bob.id,
            agent_slug="bob-paused",
            display_name="Bob Paused",
            now=1000.0,
        )
        cases.update_agent(conn, owner_account_id=bob.id, agent_ref=bob_paused["agent_id"], status="paused", now=1001.0)
        bob_revoked = cases.register_agent(
            conn,
            owner_account_id=bob.id,
            agent_slug="bob-revoked",
            display_name="Bob Revoked",
            now=1000.0,
        )
        cases.revoke_agent(conn, owner_account_id=bob.id, agent_ref=bob_revoked["agent_id"], now=1001.0)
        assert fic_kb.number is not None
        bob_restricted_kb = cases.register_agent(
            conn,
            owner_account_id=bob.id,
            agent_slug="bob-fic-only",
            display_name="Bob Fic Only",
            allowed_kb_numbers=[fic_kb.number],
            now=1000.0,
        )
        carol_agent = cases.register_agent(
            conn,
            owner_account_id=carol.id,
            agent_slug="carol-reviewer",
            display_name="Carol Reviewer",
            client_kind="codex",
            now=1000.0,
        )
        frank_agent = cases.register_agent(
            conn,
            owner_account_id=frank.id,
            agent_slug="frank-outsider",
            display_name="Frank Outsider",
            now=1000.0,
        )

        bob_actor = kb_access.Actor(account_id=bob.id, scope="write", is_admin=False, membership=("member", "active"))
        alice_actor = kb_access.Actor(account_id=alice.id, scope="owner", is_admin=False, membership=("moderator", "active"))
        frank_actor = kb_access.Actor(account_id=frank.id, scope="write", is_admin=False, membership=("moderator", "active"))

        case_real_1 = cases.create_case(
            conn,
            kb=real_kb,
            actor=bob_actor,
            title="Berth 4 Inquiry",
            summary="Verify Orion manifest",
            initial_items=[
                {"item_kind": "document", "item_id": "doc_real_1"},
                {"item_kind": "entity", "item_id": "ent_orion"},
            ],
            now=1000.0,
        )
        case_real_2 = cases.create_case(
            conn,
            kb=real_kb,
            actor=bob_actor,
            title="Pier Telemetry Follow-up",
            summary="Second case in same Shared KB",
            now=1001.0,
        )
        case_fic = cases.create_case(
            conn,
            kb=fic_kb,
            actor=bob_actor,
            title="Eldoria Canon Check",
            summary="Verify fictional world lore",
            initial_items=[{"item_kind": "document", "item_id": "doc_fic_1"}],
            now=1002.0,
        )
        case_disabled = cases.create_case(conn, kb=disabled_kb, actor=bob_actor, title="Disabled Scribe Case", now=1003.0)
        case_terminated = cases.create_case(conn, kb=terminated_kb, actor=bob_actor, title="Terminated Scribe Case", now=1004.0)
        case_archived = cases.create_case(conn, kb=archived_kb, actor=bob_actor, title="Archived Scribe Case", now=1005.0)
        case_other = cases.create_case(conn, kb=other_kb, actor=frank_actor, title="Frank Case", now=1006.0)

        cases.terminate_scribe_federation(conn, kb=terminated_kb, actor_account_id=alice.id, confirm=True, now=1010.0)
        conn.commit()
    finally:
        conn.close()

    mgr.update_kb(archived_kb.id, state="archived")
    mgr.reload()

    app = create_app(settings=settings)
    return {
        "settings": settings,
        "app": app,
        "alice": alice,
        "bob": bob,
        "carol": carol,
        "dave": dave,
        "eve": eve,
        "frank": frank,
        "bob_personal": bob_personal,
        "real_kb": real_kb,
        "fic_kb": fic_kb,
        "disabled_kb": disabled_kb,
        "terminated_kb": terminated_kb,
        "archived_kb": archived_kb,
        "other_kb": other_kb,
        "bob_agent": bob_agent,
        "bob_paused": bob_paused,
        "bob_revoked": bob_revoked,
        "bob_restricted_kb": bob_restricted_kb,
        "carol_agent": carol_agent,
        "frank_agent": frank_agent,
        "case_real_1": case_real_1,
        "case_real_2": case_real_2,
        "case_fic": case_fic,
        "case_disabled": case_disabled,
        "case_terminated": case_terminated,
        "case_archived": case_archived,
        "case_other": case_other,
    }


def test_non_admin_contextual_research_rest_mcp_parity_ct4_zero_llm_and_schema_100(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Non-admin Shared KB member (write OAuth 2.1) runs contextual research via REST v1 & MCP with 0 server LLM/HTTP calls, B5 parity, CT4 preservation, and SCHEMA_VERSION == 101."""
    fx = _setup_world(tmp_path, gemini_api_key="invalid-server-key-do-not-use")
    spies = _install_zero_llm_and_search_spies(monkeypatch)
    settings = fx["settings"]

    bob_write_oauth = bearer_headers(settings, account_id=fx["bob"].id, scope="write", oauth=True, client_id="bob-claude-client")
    bob_ro_oauth = bearer_headers(settings, account_id=fx["bob"].id, scope="readonly", oauth=True, client_id="bob-ro-client")

    real_kb_num = kb_number(settings, fx["real_kb"].id)
    case1_num = fx["case_real_1"]["number"]
    case2_num = fx["case_real_2"]["number"]

    conn_check = dbm.connect_existing(settings.db_file, readonly=True)
    try:
        assert dbm.SCHEMA_VERSION == 102
        assert dbm.stored_schema_version(conn_check) == 102
        counts_before = {
            tbl: int(conn_check.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
            for tbl in ("documents", "entities", "relations", "propositions", "extractions", "raw_inbox")
        }
    finally:
        conn_check.close()

    with TestClient(fx["app"], base_url=PUBLIC_URL, follow_redirects=False) as client:
        # 1. Non-admin member discovers own agent via agent_list and calls REST v1 contextual research.
        agents = _call_mcp(client, bob_ro_oauth, "agent_list", {})
        assert any(a["agent_id"] == fx["bob_agent"]["agent_id"] for a in agents["items"])

        req_payload = {
            "agent_id": fx["bob_agent"]["agent_id"],
            "query": "Vessel Orion",
            "interpretation": "Verify harbor berth and customs clearance",
            "sources": [
                {"kind": "external", "title": "Port Authority Notice", "url": "https://port.example.org/notice/42", "snippet": "Berth 4 confirmed"},
            ],
        }

        rest_resp = client.post(
            f"/api/v1/kbs/{real_kb_num}/cases/{case1_num}/research",
            json=req_payload,
            headers=bob_write_oauth,
        )
        assert rest_resp.status_code == 201, rest_resp.text
        rest_body = rest_resp.json()
        assert _find_leaked_internal_int_keys(rest_body) == []

        # 2. Same non-admin member calls MCP timeline_research with identical arguments -> B5 parity.
        mcp_body = _call_mcp(
            client,
            bob_write_oauth,
            "timeline_research",
            {"kb": real_kb_num, "case_id": case1_num, **req_payload},
        )
        assert "error" not in mcp_body, mcp_body
        assert _find_leaked_internal_int_keys(mcp_body) == []

        for body in (rest_body, mcp_body):
            assert body["kb_number"] == real_kb_num
            assert body["case_number"] == case1_num
            assert body["query"] == "Vessel Orion"
            assert body["context_focus"] == "Vessel Orion Harbor Manifest"
            assert body["worldview"] == "real"
            assert body["interpretation"] == "Verify harbor berth and customs clearance"
            assert body["added"] is False
            assert body["ct4_contribution_required"] is True
            assert body["verdict"] == "recorded_on_timeline"
            assert "Matched KB Entities:" in body["report"]
            assert any(s["kind"] == "external" and s["url"] == "https://port.example.org/notice/42" for s in body["sources"])
            assert any(s["kind"] == "document" and s["id"] == "doc_real_1" for s in body["sources"])
            assert any(e["id"] == "ent_orion" for e in body["kb_evidence"]["matched_entities"])
            assert any(d["id"] == "doc_real_1" for d in body["kb_evidence"]["matched_documents"])
            assert all(d["id"] != "doc_real_hidden" for d in body["kb_evidence"]["matched_documents"])
            assert all(e["id"] != "ent_hidden_orion" for e in body["kb_evidence"]["matched_entities"])
            assert body["timeline_entry"]["entry_kind"] == "note"
            assert body["timeline_entry"]["case_number"] == case1_num
            assert body["timeline_entry"]["metadata"]["kind"] == "contextual_research"
            assert body["timeline_entry"]["metadata"]["added_to_kb"] is False
            assert body["timeline_entry"]["metadata"]["ct4_contribution_required"] is True
            assert body["timeline_entry"]["metadata"]["verdict"] == "recorded_on_timeline"

        for parity_key in ("kb_number", "case_number", "query", "context_focus", "worldview", "interpretation", "report", "sources", "kb_evidence", "added", "ct4_contribution_required", "verdict"):
            assert rest_body[parity_key] == mcp_body[parity_key], parity_key
        for entry_key in ("kb_number", "case_number", "author_kind", "author_handle", "author_model", "entry_kind", "visibility", "content_text", "metadata"):
            assert rest_body["timeline_entry"][entry_key] == mcp_body["timeline_entry"][entry_key], entry_key

        # 3. Second Case in the same Shared KB works cleanly (multi-case preservation).
        case2_resp = client.post(
            f"/api/v1/kbs/{real_kb_num}/cases/{case2_num}/research",
            json={"agent_id": fx["bob_agent"]["agent_id"], "query": "Pier 4"},
            headers=bob_write_oauth,
        )
        assert case2_resp.status_code == 201, case2_resp.text
        case2_body = case2_resp.json()
        assert case2_body["case_number"] == case2_num
        assert case2_body["context_focus"] == "Pier Telemetry Follow-up"

        # 4. Timeline and Digest reflect the persisted research entries.
        tl = client.get(f"/api/v1/kbs/{real_kb_num}/timeline?case_id={case1_num}", headers=bob_ro_oauth).json()
        assert len(tl["items"]) == 2
        assert all(item["metadata"]["kind"] == "contextual_research" for item in tl["items"])

        digest = _call_mcp(client, bob_ro_oauth, "timeline_digest", {"kb": real_kb_num, "case_id": case1_num})
        assert digest["counts"]["entries"] == 2

    # 5. Zero LLM / external search calls, DB schema 101, scribe_timeline_entries & outbox persisted, CT4 tables unchanged.
    assert spies == {"provider": 0, "google_genai": 0, "external_http": 0}
    conn_after = dbm.connect_existing(settings.db_file, readonly=True)
    try:
        assert dbm.stored_schema_version(conn_after) == 102
        counts_after = {
            tbl: int(conn_after.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
            for tbl in ("documents", "entities", "relations", "propositions", "extractions", "raw_inbox")
        }
        assert counts_after == counts_before

        for entry_num in (rest_body["timeline_entry"]["number"], mcp_body["timeline_entry"]["number"]):
            row = conn_after.execute("SELECT metadata_json FROM scribe_timeline_entries WHERE public_id=?", (int(entry_num),)).fetchone()
            assert row is not None
            meta = json.loads(row["metadata_json"])
            assert meta["kind"] == "contextual_research"
            outbox = conn_after.execute("SELECT kind FROM federation_outbox WHERE object_public_id=?", (int(entry_num),)).fetchone()
            assert outbox is not None and outbox["kind"] == "create"

        assert len(kb_cases.list_cases(conn_after, fx["real_kb"].id)) == 2
    finally:
        conn_after.close()


def test_fictional_kb_guardrail_and_internal_url_distinction_across_rest_and_mcp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fictional Shared KB holds external http(s) grounding (held_fictional_web_grounding) while recording on timeline, without falsely flagging internal KB http:// URLs."""
    fx = _setup_world(tmp_path)
    spies = _install_zero_llm_and_search_spies(monkeypatch)
    settings = fx["settings"]

    bob_write = bearer_headers(settings, account_id=fx["bob"].id, scope="write", oauth=True)
    fic_kb_num = kb_number(settings, fx["fic_kb"].id)
    case_fic_num = fx["case_fic"]["number"]

    with TestClient(fx["app"], base_url=PUBLIC_URL, follow_redirects=False) as client:
        # 1. No caller external sources -> internal doc url (`http://lore.example.org/eldoria`) must NOT trigger held_fictional_web_grounding.
        internal_rest = client.post(
            f"/api/v1/kbs/{fic_kb_num}/cases/{case_fic_num}/research",
            json={"agent_id": fx["bob_agent"]["agent_id"], "query": "Eldoria", "sources": []},
            headers=bob_write,
        )
        assert internal_rest.status_code == 201, internal_rest.text
        internal_data = internal_rest.json()
        assert internal_data["worldview"] == "fictional"
        assert internal_data["verdict"] == "recorded_on_timeline"
        assert internal_data["added"] is False
        assert internal_data["ct4_contribution_required"] is True
        assert any(s["kind"] == "document" and s["url"] == "http://lore.example.org/eldoria" for s in internal_data["sources"])

        # 2. Caller supplies external http(s) source via REST -> held_fictional_web_grounding, added == False, recorded on timeline.
        ext_rest = client.post(
            f"/api/v1/kbs/{fic_kb_num}/cases/{case_fic_num}/research",
            json={
                "agent_id": fx["bob_agent"]["agent_id"],
                "query": "Eldoria",
                "sources": [{"title": "Fan Wiki", "url": "https://fandom.example.org/eldoria"}],
            },
            headers=bob_write,
        )
        assert ext_rest.status_code == 201, ext_rest.text
        assert ext_rest.json()["verdict"] == "held_fictional_web_grounding"
        assert ext_rest.json()["added"] is False

        # 3. Caller sets allow_fictional_web_ingest=True via MCP -> held_fictional_web_grounding, added == False, recorded on timeline.
        flag_mcp = _call_mcp(
            client,
            bob_write,
            "timeline_research",
            {
                "kb": fic_kb_num,
                "case_id": case_fic_num,
                "agent_id": fx["bob_agent"]["agent_id"],
                "query": "Eldoria",
                "allow_fictional_web_ingest": True,
            },
        )
        assert flag_mcp["verdict"] == "held_fictional_web_grounding"
        assert flag_mcp["added"] is False
        assert flag_mcp["timeline_entry"]["metadata"]["verdict"] == "held_fictional_web_grounding"

    assert spies == {"provider": 0, "google_genai": 0, "external_http": 0}
    conn = dbm.connect_existing(settings.db_file, readonly=True)
    try:
        assert conn.execute("SELECT COUNT(*) FROM documents WHERE kb_id=?", (fx["fic_kb"].id,)).fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM scribe_timeline_entries WHERE kb_id=?", (fx["fic_kb"].id,)).fetchone()[0] == 3
    finally:
        conn.close()


def test_fail_closed_access_agent_visibility_and_validation_across_rest_and_mcp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify fail-closed access, Scribe lifecycle, agent ownership/allowlist, hidden doc masking, URL validation, and malformed MCP arguments."""
    fx = _setup_world(tmp_path)
    spies = _install_zero_llm_and_search_spies(monkeypatch)
    settings = fx["settings"]

    bob_write = bearer_headers(settings, account_id=fx["bob"].id, scope="write", oauth=True)
    bob_ro = bearer_headers(settings, account_id=fx["bob"].id, scope="readonly", oauth=True)
    carol_write = bearer_headers(settings, account_id=fx["carol"].id, scope="write", oauth=True)
    carol_owner = bearer_headers(settings, account_id=fx["carol"].id, scope="owner")
    dave_write = bearer_headers(settings, account_id=fx["dave"].id, scope="write", oauth=True)
    eve_write = bearer_headers(settings, account_id=fx["eve"].id, scope="write", oauth=True)
    frank_write = bearer_headers(settings, account_id=fx["frank"].id, scope="write", oauth=True)

    real_kb_num = kb_number(settings, fx["real_kb"].id)
    disabled_kb_num = kb_number(settings, fx["disabled_kb"].id)
    terminated_kb_num = kb_number(settings, fx["terminated_kb"].id)
    archived_kb_num = kb_number(settings, fx["archived_kb"].id)
    other_kb_num = kb_number(settings, fx["other_kb"].id)
    bob_personal_num = kb_number(settings, fx["bob_personal"].id)

    case_real_num = fx["case_real_1"]["number"]
    case_disabled_num = fx["case_disabled"]["number"]
    case_terminated_num = fx["case_terminated"]["number"]
    case_archived_num = fx["case_archived"]["number"]
    case_other_num = fx["case_other"]["number"]
    bob_agent_id = fx["bob_agent"]["agent_id"]

    with TestClient(fx["app"], base_url=PUBLIC_URL, follow_redirects=False) as client:
        # Anonymous -> 404/401 on REST, 401 on /mcp
        anon_rest = client.post(f"/api/v1/kbs/{real_kb_num}/cases/{case_real_num}/research", json={"agent_id": bob_agent_id, "query": "Orion"})
        assert anon_rest.status_code in (401, 404)
        anon_mcp = client.post("/mcp", json=_rpc("tools/call", {"name": "timeline_research", "arguments": {"kb": real_kb_num, "case_id": case_real_num, "agent_id": bob_agent_id, "query": "Orion"}}))
        assert anon_mcp.status_code == 401

        # Scribe Federation disabled -> 409 scribe_federation_not_active
        dis_rest = client.post(f"/api/v1/kbs/{disabled_kb_num}/cases/{case_disabled_num}/research", json={"agent_id": bob_agent_id, "query": "Orion"}, headers=bob_write)
        assert (dis_rest.status_code, dis_rest.json()["error"]["code"]) == (409, "scribe_federation_not_active")
        dis_mcp = _call_mcp(client, bob_write, "timeline_research", {"kb": disabled_kb_num, "case_id": case_disabled_num, "agent_id": bob_agent_id, "query": "Orion"})
        assert dis_mcp["error"] == "scribe_federation_not_active"

        # Scribe Federation terminated -> 409 scribe_federation_terminated
        term_rest = client.post(f"/api/v1/kbs/{terminated_kb_num}/cases/{case_terminated_num}/research", json={"agent_id": bob_agent_id, "query": "Orion"}, headers=bob_write)
        assert (term_rest.status_code, term_rest.json()["error"]["code"]) == (409, "scribe_federation_terminated")
        term_mcp = _call_mcp(client, bob_write, "timeline_research", {"kb": terminated_kb_num, "case_id": case_terminated_num, "agent_id": bob_agent_id, "query": "Orion"})
        assert term_mcp["error"] == "scribe_federation_terminated"

        # readonly scope -> 403 / scope_insufficient
        ro_rest = client.post(f"/api/v1/kbs/{real_kb_num}/cases/{case_real_num}/research", json={"agent_id": bob_agent_id, "query": "Orion"}, headers=bob_ro)
        assert ro_rest.status_code == 403
        ro_mcp = _call_mcp(client, bob_ro, "timeline_research", {"kb": real_kb_num, "case_id": case_real_num, "agent_id": bob_agent_id, "query": "Orion"})
        assert ro_mcp["error"] == "scope_insufficient"

        # Non-member, pending, banned, and cross-KB member -> 403 kb_capability_required
        for bad_hdrs in (frank_write, dave_write, eve_write):
            r_mem = client.post(f"/api/v1/kbs/{real_kb_num}/cases/{case_real_num}/research", json={"agent_id": fx["frank_agent"]["agent_id"], "query": "Orion"}, headers=bad_hdrs)
            assert (r_mem.status_code, r_mem.json()["error"]["code"]) == (403, "kb_capability_required")
            m_mem = _call_mcp(client, bad_hdrs, "timeline_research", {"kb": real_kb_num, "case_id": case_real_num, "agent_id": fx["frank_agent"]["agent_id"], "query": "Orion"})
            assert m_mem["error"] == "kb_capability_required"

        cross_kb_rest = client.post(f"/api/v1/kbs/{other_kb_num}/cases/{case_other_num}/research", json={"agent_id": bob_agent_id, "query": "Orion"}, headers=bob_write)
        assert (cross_kb_rest.status_code, cross_kb_rest.json()["error"]["code"]) == (403, "kb_capability_required")
        cross_kb_mcp = _call_mcp(client, bob_write, "timeline_research", {"kb": other_kb_num, "case_id": case_other_num, "agent_id": bob_agent_id, "query": "Orion"})
        assert cross_kb_mcp["error"] == "kb_capability_required"

        # Personal KB ("personal" and personal number) -> 404 shared_kb_not_found / kb_not_found
        for pk in ("personal", bob_personal_num):
            p_rest = client.post(f"/api/v1/kbs/{pk}/cases/{case_real_num}/research", json={"agent_id": bob_agent_id, "query": "Orion"}, headers=bob_write)
            assert p_rest.status_code == 404
            p_mcp = _call_mcp(client, bob_write, "timeline_research", {"kb": pk, "case_id": case_real_num, "agent_id": bob_agent_id, "query": "Orion"})
            assert p_mcp["error"] == "kb_not_found"

        # Archived KB -> 403 kb_archived
        arch_rest = client.post(f"/api/v1/kbs/{archived_kb_num}/cases/{case_archived_num}/research", json={"agent_id": bob_agent_id, "query": "Orion"}, headers=bob_write)
        assert (arch_rest.status_code, arch_rest.json()["error"]["code"]) == (403, "kb_archived")
        arch_mcp = _call_mcp(client, bob_write, "timeline_research", {"kb": archived_kb_num, "case_id": case_archived_num, "agent_id": bob_agent_id, "query": "Orion"})
        assert arch_mcp["error"] == "kb_archived"

        # Missing / empty agent_id
        empty_ag_rest = client.post(f"/api/v1/kbs/{real_kb_num}/cases/{case_real_num}/research", json={"agent_id": "", "query": "Orion"}, headers=bob_write)
        assert empty_ag_rest.status_code == 422
        empty_ag_mcp = _call_mcp(client, bob_write, "timeline_research", {"kb": real_kb_num, "case_id": case_real_num, "agent_id": "", "query": "Orion"})
        assert empty_ag_mcp["error"] == "agent_id_required"

        # Paused, revoked, cross-owner, and KB-excluded agent_id
        for bad_agent, expected_status, expected_code in (
            (fx["bob_paused"]["agent_id"], 403, "agent_not_active"),
            (fx["bob_revoked"]["agent_id"], 403, "agent_not_active"),
            (fx["carol_agent"]["agent_id"], 404, "agent_not_found"),
            (fx["bob_restricted_kb"]["agent_id"], 403, "agent_kb_not_allowed"),
        ):
            r_ag = client.post(f"/api/v1/kbs/{real_kb_num}/cases/{case_real_num}/research", json={"agent_id": bad_agent, "query": "Orion"}, headers=bob_write)
            assert (r_ag.status_code, r_ag.json()["error"]["code"]) == (expected_status, expected_code)
            m_ag = _call_mcp(client, bob_write, "timeline_research", {"kb": real_kb_num, "case_id": case_real_num, "agent_id": bad_agent, "query": "Orion"})
            assert m_ag["error"] == expected_code

        # Hidden doc_id and excluded node_id fail closed with 404 for non-reviewer member Bob, while reviewer Carol can access hidden doc_id.
        hdoc_rest = client.post(f"/api/v1/kbs/{real_kb_num}/cases/{case_real_num}/research", json={"agent_id": bob_agent_id, "query": "Orion", "doc_id": "doc_real_hidden"}, headers=bob_write)
        assert (hdoc_rest.status_code, hdoc_rest.json()["error"]["code"]) == (404, "document_not_found")
        hdoc_mcp = _call_mcp(client, bob_write, "timeline_research", {"kb": real_kb_num, "case_id": case_real_num, "agent_id": bob_agent_id, "query": "Orion", "doc_id": "doc_real_hidden"})
        assert hdoc_mcp["error"] == "document_not_found"

        hnode_rest = client.post(f"/api/v1/kbs/{real_kb_num}/cases/{case_real_num}/research", json={"agent_id": bob_agent_id, "query": "Orion", "node_id": "ent_hidden_orion"}, headers=bob_write)
        assert (hnode_rest.status_code, hnode_rest.json()["error"]["code"]) == (404, "entity_not_found")
        hnode_mcp = _call_mcp(client, bob_write, "timeline_research", {"kb": real_kb_num, "case_id": case_real_num, "agent_id": bob_agent_id, "query": "Orion", "node_id": "ent_hidden_orion"})
        assert hnode_mcp["error"] == "entity_not_found"

        # Collaborator with write scope lacks review capability -> 404; collaborator with owner scope can target hidden doc_id.
        rev_write_denied = client.post(f"/api/v1/kbs/{real_kb_num}/cases/{case_real_num}/research", json={"agent_id": fx["carol_agent"]["agent_id"], "query": "Orion", "doc_id": "doc_real_hidden"}, headers=carol_write)
        assert (rev_write_denied.status_code, rev_write_denied.json()["error"]["code"]) == (404, "document_not_found")

        rev_ok = client.post(f"/api/v1/kbs/{real_kb_num}/cases/{case_real_num}/research", json={"agent_id": fx["carol_agent"]["agent_id"], "query": "Orion", "doc_id": "doc_real_hidden"}, headers=carol_owner)
        assert rev_ok.status_code == 201
        assert rev_ok.json()["context_focus"] == "Classified Orion Signal"

        # Unsafe source URL schemes -> 400 invalid_source_url
        for unsafe_url in ("javascript:alert(1)", "data:text/html,<script>", "file:///etc/passwd"):
            u_rest = client.post(f"/api/v1/kbs/{real_kb_num}/cases/{case_real_num}/research", json={"agent_id": bob_agent_id, "query": "Orion", "sources": [{"url": unsafe_url}]}, headers=bob_write)
            assert (u_rest.status_code, u_rest.json()["error"]["code"]) == (400, "invalid_source_url")
            u_mcp = _call_mcp(client, bob_write, "timeline_research", {"kb": real_kb_num, "case_id": case_real_num, "agent_id": bob_agent_id, "query": "Orion", "sources": [{"url": unsafe_url}]})
            assert u_mcp["error"] == "invalid_source_url"

        # Malformed MCP arguments return structured {"error": ...} instead of crashing.
        empty_query_mcp = _call_mcp(client, bob_write, "timeline_research", {"kb": real_kb_num, "case_id": case_real_num, "agent_id": bob_agent_id, "query": ""})
        assert empty_query_mcp["error"] == "validation_error"

        ws_query_mcp = _call_mcp(client, bob_write, "timeline_research", {"kb": real_kb_num, "case_id": case_real_num, "agent_id": bob_agent_id, "query": "   "})
        assert ws_query_mcp["error"] == "invalid_research_query"

        extra_src_mcp = _call_mcp(client, bob_write, "timeline_research", {"kb": real_kb_num, "case_id": case_real_num, "agent_id": bob_agent_id, "query": "Orion", "sources": [{"unexpected": 1}]})
        assert extra_src_mcp["error"] == "validation_error"

        bad_kind_mcp = _call_mcp(client, bob_write, "timeline_research", {"kb": real_kb_num, "case_id": case_real_num, "agent_id": bob_agent_id, "query": "Orion", "entry_kind": "contribution_announce"})
        assert bad_kind_mcp["error"] == "validation_error"

        bad_case_mcp = _call_mcp(client, bob_write, "timeline_research", {"kb": real_kb_num, "case_id": "not-a-case", "agent_id": bob_agent_id, "query": "Orion"})
        assert bad_case_mcp["error"] == "case_not_found"

    assert spies == {"provider": 0, "google_genai": 0, "external_http": 0}


def test_bff_kb_case_research_route_non_admin_and_fail_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify WebUI BFF POST /kb/{number}/cases/{case_id}/research works for non-admin Shared KB member and fails closed for non-members."""
    fx = _setup_world(tmp_path)
    spies = _install_zero_llm_and_search_spies(monkeypatch)
    settings = fx["settings"]

    bob_tok = issue_session_token(settings, account_id=fx["bob"].id, scope="write")
    frank_tok = issue_session_token(settings, account_id=fx["frank"].id, scope="write")
    real_kb_num = kb_number(settings, fx["real_kb"].id)
    case1_num = fx["case_real_1"]["number"]

    with TestClient(fx["app"], base_url=PUBLIC_URL, follow_redirects=False) as client:
        ok_resp = client.post(
            f"/kb/{real_kb_num}/cases/{case1_num}/research",
            json={
                "agent_id": fx["bob_agent"]["agent_id"],
                "query": "Vessel Orion",
                "doc_id": "doc_real_1",
                "sources": [{"kind": "external", "url": "https://example.org/bff-check", "title": "BFF Ref"}],
            },
            headers={"Cookie": f"claire_session={bob_tok}", "Origin": PUBLIC_URL},
        )
        assert ok_resp.status_code == 201, ok_resp.text
        data = ok_resp.json()
        assert data["kb_number"] == real_kb_num
        assert data["case_number"] == case1_num
        assert data["added"] is False
        assert data["ct4_contribution_required"] is True
        assert data["verdict"] == "recorded_on_timeline"
        assert data["timeline_entry"]["metadata"]["kind"] == "contextual_research"

        client.cookies.clear()
        deny_resp = client.post(
            f"/kb/{real_kb_num}/cases/{case1_num}/research",
            json={"agent_id": fx["frank_agent"]["agent_id"], "query": "Vessel Orion"},
            headers={"Cookie": f"claire_session={frank_tok}", "Origin": PUBLIC_URL},
        )
        assert deny_resp.status_code == 403

    assert spies == {"provider": 0, "google_genai": 0, "external_http": 0}
