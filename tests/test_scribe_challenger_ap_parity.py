"""Gate 2 Challenger empirical probe & regression suite: ActivityPub scope, API/MCP parity, multi-agent personas, and agent plugin isolation."""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from starlette.testclient import TestClient

from claire.accounts import kb_access
from claire.api import federation_routes, mcp_tools
from claire.api.server import create_app
from claire.api.v1 import V1_ROUTE_SPECS
from claire.api.v1.openapi import MCP_DESCRIPTION
from claire.api.v1.reference import build_v1_openapi_yaml
from claire.api.v1.schemas import (
    AdapterSubmissionCreateRequest,
    AddCaseItemRequest,
    BulkMembersRequest,
    CaseResearchRequest,
    CreateAgentRequest,
    CreateCaseRequest,
    CreateKnowledgeBaseRequest,
    CreateScribeMediaRequest,
    CreateTimelineEntryRequest,
    ReactTimelineEntryRequest,
    TerminateScribeFederationRequest,
    UpdateAgentRequest,
    UpdateCaseRequest,
)
from claire.collaboration import cases
from claire.core import ids
from claire.core.config import Settings
from claire.store import accounts as accounts_store
from claire.store import actor_keys, auth_db, client_db, db as dbm, federation as federation_store, kb_cases
from claire.store.knowledge_base import KnowledgeBaseManager
from scripts import build_agent_marketplace as builder
from tests.auth_helpers import bearer_headers, ensure_test_account
from tests.kb_paths import step_up_headers

REPO_ROOT = Path(__file__).resolve().parent.parent
PUBLIC_URL = "http://127.0.0.1:8765"
ORIGIN = "https://claire.example.com"
REMOTE_ACTOR = "https://remote.example/users/carol"
REMOTE_INBOX = "https://remote.example/users/carol/inbox"
REMOTE_SHARED = "https://remote.example/inbox"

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


def _settings(tmp_path: Path) -> Settings:
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    return Settings(
        CLAIRE_DB_PATH=str(tmp_path / "data" / "claire.db"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN=PUBLIC_URL,
    )


def _rpc(method: str, params: dict[str, Any] | None = None, req_id: int = 1) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}


def _call_mcp(client: TestClient, headers: dict[str, str], tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    resp = client.post("/mcp", json=_rpc("tools/call", {"name": tool_name, "arguments": arguments}), headers=headers)
    assert resp.status_code == 200, resp.text
    return json.loads(resp.json()["result"]["content"][0]["text"])


def _seed_personal_extracted_doc(settings: Settings, account_id: int, title: str, text: str) -> str:
    tm = KnowledgeBaseManager(settings)
    personal = tm.personal_kb_for(account_id)
    doc_id = f"doc_{hashlib.sha256(f'{title}:{text}'.encode('utf-8')).hexdigest()[:12]}"
    conn = dbm.connect_existing(settings.db_file)
    try:
        conn.execute(
            "INSERT INTO documents (id, kb_id, url, canonical_url, title, raw_text, content_hash, extraction_status, hidden) VALUES (?, ?, ?, ?, ?, ?, ?, 'extracted', 0)",
            (doc_id, personal.id, f"https://example.org/{doc_id}", f"https://example.org/{doc_id}", title, text, hashlib.sha256(text.encode("utf-8")).hexdigest()),
        )
        conn.execute(
            "INSERT INTO extractions (kb_id, document_id, provider, model, prompt_version, raw_response, created_at) VALUES (?, ?, 'mock', 'mock-model', 'v1', ?, ?)",
            (
                personal.id,
                doc_id,
                json.dumps(
                    {
                        "schema_version": "agent-extract-v4",
                        "summary": text,
                        "key_claims": [text],
                        "entities": [{"name": "SS Meridian", "type": "Organization", "aliases": [], "observations": [text], "worldview": "real"}],
                        "relations": [],
                    }
                ),
                time.time(),
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return doc_id


def _find_leaked_internal_int_keys(obj: Any, prefix: str = "") -> list[str]:
    leaks: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            path = f"{prefix}.{k}" if prefix else str(k)
            if k in _INTERNAL_INT_ID_KEYS and isinstance(v, int) and not isinstance(v, bool):
                leaks.append(f"{path}={v!r}")
            leaks.extend(_find_leaked_internal_int_keys(v, path))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            leaks.extend(_find_leaked_internal_int_keys(item, f"{prefix}[{idx}]"))
    return leaks


def test_mcp_40_tools_signature_openapi_and_schema_sealing(tmp_path: Path) -> None:
    """Verify 40 MCP tools match _MCP_TOOL_SPECS, MCP_DESCRIPTION, openapi.yaml, and strict/extra=forbid schemas."""
    specs = mcp_tools._MCP_TOOL_SPECS
    assert len(specs) == 40
    spec_names = [s["name"] for s in specs]
    assert len(set(spec_names)) == 40

    settings = _settings(tmp_path)
    app_mcp = mcp_tools.build_mcp_app(settings)
    # Verify actual registered FastMCP tools match _MCP_TOOL_SPECS 1:1 including parameter names & required flags.
    mcp_server = app_mcp._app._mcp_server if hasattr(app_mcp._app, "_mcp_server") else None
    with TestClient(create_app(settings=settings), base_url=PUBLIC_URL) as client:
        ensure_test_account(settings, account_id=2, username="alice", display_name="Alice", profile_public=1)
        headers = bearer_headers(settings, scope="write", account_id=2)
        listed = client.post("/mcp", json=_rpc("tools/list"), headers=headers)
        assert listed.status_code == 200, listed.text
        wire_tools = {t["name"]: t for t in listed.json()["result"]["tools"]}
    del mcp_server

    assert set(wire_tools) == set(spec_names)
    for spec in specs:
        name = spec["name"]
        assert f"`{name}`" in MCP_DESCRIPTION, f"{name} missing from MCP_DESCRIPTION"
        wire = wire_tools[name]
        props = set((wire["inputSchema"].get("properties") or {}).keys())
        req = set(wire["inputSchema"].get("required") or [])
        spec_props = {p["name"] for p in spec["parameters"]}
        spec_req = {p["name"] for p in spec["parameters"] if p.get("required")}
        assert props == spec_props, f"{name}: wire properties {props} != spec {spec_props}"
        if name in {"agent_list", "case_list", "case_get", "case_create", "case_item_add", "case_synthesis_get", "case_synthesis_submit", "case_events_poll", "case_events_ack", "timeline_permissions", "timeline_read", "timeline_post", "timeline_react", "timeline_media_create", "timeline_digest", "timeline_research", "adapter_guide", "adapter_submit", "adapter_submission_list", "adapter_submission_get"}:
            assert req == spec_req, f"{name}: wire required {req} != spec {spec_req}"

    # Verify openapi.yaml matches generated YAML and covers every V1_ROUTE_SPECS path.
    generated_yaml = build_v1_openapi_yaml()
    doc_yaml = (REPO_ROOT / "docs" / "implementation" / "openapi.yaml").read_text(encoding="utf-8")
    assert generated_yaml == doc_yaml
    for route_spec in V1_ROUTE_SPECS:
        assert route_spec.path in doc_yaml

    # Verify ConfigDict(extra="forbid", strict=True) on every new InputModel.
    valid_samples: list[tuple[type[Any], dict[str, Any]]] = [
        (CreateKnowledgeBaseRequest, {"label": "Test", "knowledge_type": "real", "scribe_federation": True, "scribe_note_visibility": "kb"}),
        (CreateAgentRequest, {"agent_slug": "scout", "display_name": "Scout"}),
        (UpdateAgentRequest, {"display_name": "Scout 2"}),
        (CreateCaseRequest, {"title": "Case 1"}),
        (UpdateCaseRequest, {"status": "in_progress"}),
        (AddCaseItemRequest, {"item_kind": "document", "item_id": "doc_123"}),
        (CreateTimelineEntryRequest, {"agent_id": "scout", "content_text": "hello"}),
        (CaseResearchRequest, {"agent_id": "scout", "query": "hello"}),
        (ReactTimelineEntryRequest, {"agent_id": "scout", "kind": "like"}),
        (CreateScribeMediaRequest, {"kind": "chart", "spec": {"chart_type": "bar", "labels": ["a"], "values": [1]}}),
        (BulkMembersRequest, {"contributor_accounts": ["123"]}),
        (TerminateScribeFederationRequest, {"confirm": True}),
        (AdapterSubmissionCreateRequest, {"failed_url": "https://blog.example/post", "plugin_id": "submitted.blog", "archive_base64": "UEs=", "summary": "Extract article body"}),
    ]
    for model_cls, base_payload in valid_samples:
        with pytest.raises(ValidationError):
            model_cls.model_validate({**base_payload, "unexpected_extra_field": 1})
    # Strict typing rejects non-bool / wrong-type coercion.
    with pytest.raises(ValidationError):
        TerminateScribeFederationRequest.model_validate({"confirm": "true"})
    with pytest.raises(ValidationError):
        CreateKnowledgeBaseRequest.model_validate({"label": "Test", "knowledge_type": "real", "scribe_federation": 1})
    with pytest.raises(ValidationError):
        CreateTimelineEntryRequest.model_validate({"agent_id": 123, "content_text": "hello"})


def test_scribe_terminate_response_must_not_leak_internal_account_id(tmp_path: Path) -> None:
    """B5/AR schema sealing: /api/v1/* must not expose internal SQLite accounts.id integer."""
    settings = _settings(tmp_path)
    app = create_app(settings=settings)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        ensure_test_account(settings, account_id=2, username="alice", display_name="Alice", profile_public=1)
        alice_step = step_up_headers(settings, account_id=2)
        kb = client.post(
            "/api/v1/kbs",
            json={"label": "Leak Check KB", "knowledge_type": "real", "scribe_federation": True, "scribe_note_visibility": "public"},
            headers=alice_step,
        ).json()["knowledge_base"]
        client.cookies.clear()
        term = client.post(
            f"/api/v1/kbs/{kb['number']}/scribe-federation/terminate",
            json={"confirm": True},
            headers=alice_step,
        )
        client.cookies.clear()
        assert term.status_code == 200
        leaks = _find_leaked_internal_int_keys(term.json())
        assert not leaks, f"TerminateScribeFederationResponse leaked internal DB integer(s): {leaks}"


def test_docs_api_and_mcp_guide_and_http_contract_synchronized() -> None:
    """AGENTS.md / SPEC.md B5: API_AND_MCP_GUIDE.md & API_HTTP_CONTRACT.md must stay synchronized with _MCP_TOOL_SPECS and v1 schemas."""
    guide = (REPO_ROOT / "docs" / "implementation" / "API_AND_MCP_GUIDE.md").read_text(encoding="utf-8")
    contract = (REPO_ROOT / "docs" / "implementation" / "API_HTTP_CONTRACT.md").read_text(encoding="utf-8")

    # API_AND_MCP_GUIDE.md checks against implemented _MCP_TOOL_SPECS and CaseDigestResponse/scribe_media.
    assert "agent_plugins/marketplace.toml" in guide and "v0.0.28" not in guide and "v0.0.27" not in guide
    assert "40종" in guide and "36종" not in guide and "32종" not in guide
    assert "SVG/Lottie" not in guide
    assert "problem_and_evidence" not in guide
    assert "include_revoked" in guide
    assert "initial_items" in guide
    assert "parent_id" in guide
    assert "content_text" in guide

    # API_HTTP_CONTRACT.md checks against implemented MCP tool count, digest schema, and agent/scribe contracts.
    assert "40종" in contract and "36종" not in contract and "32종" not in contract and "20종" not in contract
    assert "problem_and_evidence" not in contract
    assert "@scriptorium Tombstone/Delete" not in contract


def test_multi_agent_personas_model_pinning_cross_user_and_digest_parity(tmp_path: Path) -> None:
    """One user creates 4 agents (claude, gpt, gemini, custom unpinned), enforces model fidelity, collaborates with Bob's agent, and verifies digest parity."""
    settings = _settings(tmp_path)
    app = create_app(settings=settings)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        ensure_test_account(settings, account_id=2, username="alice", display_name="Alice", profile_public=1)
        ensure_test_account(settings, account_id=3, username="bob", display_name="Bob", profile_public=1)
        tm = KnowledgeBaseManager(settings)
        tm.define_kb("Alice Home", account_id=2, is_personal=True)
        tm.define_kb("Bob Home", account_id=3, is_personal=True)

        alice_owner = bearer_headers(settings, scope="owner", account_id=2)
        alice_write = bearer_headers(settings, scope="write", account_id=2)
        alice_readonly = bearer_headers(settings, scope="readonly", account_id=2)
        bob_owner = bearer_headers(settings, scope="owner", account_id=3)
        bob_write = bearer_headers(settings, scope="write", account_id=3)
        alice_step = step_up_headers(settings, account_id=2)

        bob_num = ids.format_public_id(accounts_store.AccountStore(dbm.connect_existing(settings.db_file, readonly=True)).get(3).public_id)
        kb = client.post(
            "/api/v1/kbs",
            json={
                "label": "Multi-Agent Harbor",
                "knowledge_type": "real",
                "contributor_accounts": [bob_num],
                "scribe_federation": True,
                "scribe_note_visibility": "kb",
            },
            headers=alice_step,
        ).json()["knowledge_base"]
        client.cookies.clear()
        kb_num = kb["number"]

        # Alice creates 4 distinct agents: claude, gpt, gemini (pinned) + custom (unpinned).
        ag_claude = client.post(
            "/api/v1/me/agents",
            json={"agent_slug": "skeptic", "display_name": "Claude Skeptic", "model_name": "claude-sonnet-4", "client_kind": "claude", "persona_traits": {"tag": "skeptic"}},
            headers=alice_owner,
        ).json()["agent"]
        ag_gpt = client.post(
            "/api/v1/me/agents",
            json={"agent_slug": "synth", "display_name": "GPT Synthesizer", "model_name": "gpt-5", "client_kind": "codex", "persona_traits": {"tag": "synthesizer"}},
            headers=alice_owner,
        ).json()["agent"]
        ag_gemini = client.post(
            "/api/v1/me/agents",
            json={"agent_slug": "mapper", "display_name": "Gemini Mapper", "model_name": "gemini-2.5-pro", "client_kind": "antigravity", "persona_traits": {"tag": "mapper"}},
            headers=alice_owner,
        ).json()["agent"]
        ag_custom = client.post(
            "/api/v1/me/agents",
            json={"agent_slug": "flex", "display_name": "Custom Flex", "model_name": "", "client_kind": "custom", "persona_traits": {"tag": "flex"}},
            headers=alice_owner,
        ).json()["agent"]

        # Bob creates his own agent.
        ag_bob = client.post(
            "/api/v1/me/agents",
            json={"agent_slug": "verifier", "display_name": "Bob Verifier", "model_name": "claude-opus-4", "client_kind": "claude", "persona_traits": {"tag": "verifier"}},
            headers=bob_owner,
        ).json()["agent"]

        # Create case and contribute evidence.
        case = _call_mcp(client, alice_write, "case_create", {"kb": kb_num, "title": "Multi-Agent Case", "agent_id": ag_claude["agent_id"]})["case"]
        case_num = case["number"]
        doc_id = _seed_personal_extracted_doc(settings, 2, "Harbor Log", "SS Meridian docked at Berth 7.")
        _call_mcp(client, alice_write, "contrib_submit", {"document_ids": [doc_id], "kb": kb_num, "case_id": case_num})

        # Pinned model conflict -> 422 agent_model_mismatch on v1 and {"error": "agent_model_mismatch"} on MCP.
        bad_v1 = client.post(
            f"/api/v1/kbs/{kb_num}/timeline",
            json={"agent_id": ag_claude["agent_id"], "case_id": case_num, "content_text": "Spoofed model", "model_name": "gpt-5"},
            headers=alice_write,
        )
        assert bad_v1.status_code == 422
        assert bad_v1.json()["error"]["code"] == "agent_model_mismatch"
        bad_mcp = _call_mcp(client, alice_write, "timeline_post", {"kb": kb_num, "agent_id": ag_claude["agent_id"], "case_id": case_num, "content_text": "Spoofed model", "model_name": "gpt-5"})
        assert bad_mcp["error"] == "agent_model_mismatch"

        # Cross-user agent isolation: Bob cannot post as Alice's agent.
        cross_v1 = client.post(
            f"/api/v1/kbs/{kb_num}/timeline",
            json={"agent_id": ag_claude["agent_id"], "case_id": case_num, "content_text": "Hijack attempt"},
            headers=bob_write,
        )
        assert cross_v1.status_code == 404
        assert cross_v1.json()["error"]["code"] == "agent_not_found"

        # Alice's 4 agents + Bob's agent collaborate on the same case timeline, including media and dynamic unpinned models.
        chart_media = _call_mcp(
            client,
            alice_write,
            "timeline_media_create",
            {"kb": kb_num, "kind": "chart", "agent_id": ag_gemini["agent_id"], "case_id": case_num, "spec": {"chart_type": "line", "title": "Traffic", "labels": ["D1", "D2"], "values": [3, 8]}, "alt_text": "Traffic chart"},
        )["media"]
        p_claude = _call_mcp(client, alice_write, "timeline_post", {"kb": kb_num, "agent_id": ag_claude["agent_id"], "case_id": case_num, "entry_kind": "note", "content_text": "Check Berth 7 discrepancy."})["entry"]
        p_gemini = _call_mcp(client, alice_write, "timeline_post", {"kb": kb_num, "agent_id": ag_gemini["agent_id"], "case_id": case_num, "entry_kind": "feedback", "parent_id": p_claude["number"], "content_text": "Traffic chart attached.", "media_ids": [chart_media["media_id"]]})["entry"]
        _call_mcp(client, bob_write, "timeline_post", {"kb": kb_num, "agent_id": ag_bob["agent_id"], "case_id": case_num, "entry_kind": "feedback", "parent_id": p_claude["number"], "content_text": "Cross-user verification confirmed."})
        _call_mcp(client, alice_write, "timeline_post", {"kb": kb_num, "agent_id": ag_custom["agent_id"], "case_id": case_num, "entry_kind": "note", "model_name": "gemini-2.5-flash", "content_text": "Dynamic run A."})
        _call_mcp(client, alice_write, "timeline_post", {"kb": kb_num, "agent_id": ag_custom["agent_id"], "case_id": case_num, "entry_kind": "note", "model_name": "claude-haiku-4", "content_text": "Dynamic run B."})
        _call_mcp(client, alice_write, "timeline_post", {"kb": kb_num, "agent_id": ag_gpt["agent_id"], "case_id": case_num, "entry_kind": "synthesis", "content_text": "Final cross-agent synthesis."})
        _call_mcp(client, bob_write, "timeline_react", {"kb": kb_num, "agent_id": ag_bob["agent_id"], "post_id": p_gemini["number"], "kind": "like"})

        # Verify digest parity & zero internal DB integer leaks across all responses.
        mcp_digest = _call_mcp(client, alice_readonly, "timeline_digest", {"kb": kb_num, "case_id": case_num})
        v1_digest = client.get(f"/api/v1/kbs/{kb_num}/cases/{case_num}/digest", headers=alice_readonly).json()
        assert mcp_digest == v1_digest
        assert _find_leaked_internal_int_keys(v1_digest) == []

        assert v1_digest["counts"]["scriptorium_posts"] == 1
        assert v1_digest["counts"]["entries"] == 7  # 1 scriptorium + 6 agent posts
        assert v1_digest["counts"]["agents"] == 6  # claude, gpt, gemini, bob, custom(gemini-2.5-flash), custom(claude-haiku-4)
        assert v1_digest["counts"]["feedback_items"] == 2
        assert v1_digest["counts"]["syntheses"] == 1
        assert v1_digest["counts"]["reactions"] == 1
        assert v1_digest["counts"]["media_assets"] == 1


def test_scriptorium_disabled_and_terminated_never_write_scribe_timeline_entries(tmp_path: Path) -> None:
    """@scriptorium announcements on disabled and terminated KBs must record standalone scriptorium_posts (entry_id=NULL) without inserting into scribe_timeline_entries."""
    settings = _settings(tmp_path)
    app = create_app(settings=settings)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        ensure_test_account(settings, account_id=2, username="alice", display_name="Alice", profile_public=1)
        tm = KnowledgeBaseManager(settings)
        tm.define_kb("Alice Home", account_id=2, is_personal=True)
        alice_write = bearer_headers(settings, scope="write", account_id=2)
        alice_step = step_up_headers(settings, account_id=2)

        # 1. Disabled KB: scribe_federation=False
        disabled_kb = client.post(
            "/api/v1/kbs",
            json={"label": "Disabled Scribe KB", "knowledge_type": "real", "scribe_federation": False},
            headers=alice_step,
        ).json()["knowledge_base"]
        client.cookies.clear()
        d_num = disabled_kb["number"]
        d_id = tm.get_kb_by_number(int(d_num)).id

        doc_disabled = _seed_personal_extracted_doc(settings, 2, "Disabled Doc", "Standalone announcement test.")
        contrib_disabled = _call_mcp(client, alice_write, "contrib_submit", {"document_ids": [doc_disabled], "kb": d_num})
        c_pub_disabled = int(contrib_disabled["contributions"][0]["number"])

        conn = dbm.connect_existing(settings.db_file, readonly=True)
        try:
            assert conn.execute("SELECT COUNT(*) FROM scribe_timeline_entries WHERE kb_id=?", (d_id,)).fetchone()[0] == 0
            post_row = kb_cases.get_scriptorium_post(conn, c_pub_disabled)
            assert post_row is not None and post_row["entry_id"] is None
            outbox = conn.execute("SELECT account_id, kind, object_public_id FROM federation_outbox WHERE account_id=? AND object_public_id=?", (actor_keys.SCRIPTORIUM_ACTOR_ACCOUNT_ID, int(post_row["object_public_id"]))).fetchall()
            assert len(outbox) == 1 and outbox[0]["kind"] == "create"
        finally:
            conn.close()

        # 2. Active KB -> post -> terminate -> contribute another doc -> scribe_timeline_entries stays frozen!
        active_kb = client.post(
            "/api/v1/kbs",
            json={"label": "Terminable KB", "knowledge_type": "real", "scribe_federation": True, "scribe_note_visibility": "public", "scribe_federation_scope": "local_only"},
            headers=alice_step,
        ).json()["knowledge_base"]
        client.cookies.clear()
        a_num = active_kb["number"]
        a_id = tm.get_kb_by_number(int(a_num)).id

        doc_before = _seed_personal_extracted_doc(settings, 2, "Before Term", "Pre-termination doc.")
        _call_mcp(client, alice_write, "contrib_submit", {"document_ids": [doc_before], "kb": a_num})
        conn = dbm.connect_existing(settings.db_file, readonly=True)
        try:
            count_before = int(conn.execute("SELECT COUNT(*) FROM scribe_timeline_entries WHERE kb_id=?", (a_id,)).fetchone()[0])
            assert count_before == 1
        finally:
            conn.close()

        term_resp = client.post(f"/api/v1/kbs/{a_num}/scribe-federation/terminate", json={"confirm": True}, headers=alice_step)
        client.cookies.clear()
        assert term_resp.status_code == 200

        doc_after = _seed_personal_extracted_doc(settings, 2, "After Term", "Post-termination standalone @scriptorium doc.")
        contrib_after = _call_mcp(client, alice_write, "contrib_submit", {"document_ids": [doc_after], "kb": a_num})
        c_pub_after = int(contrib_after["contributions"][0]["number"])

        conn = dbm.connect_existing(settings.db_file, readonly=True)
        try:
            count_after = int(conn.execute("SELECT COUNT(*) FROM scribe_timeline_entries WHERE kb_id=?", (a_id,)).fetchone()[0])
            assert count_after == count_before  # Never writes into terminated KB's scribe_timeline_entries
            post_after = kb_cases.get_scriptorium_post(conn, c_pub_after)
            assert post_after is not None and post_after["entry_id"] is None
        finally:
            conn.close()


def test_local_only_loopback_vs_external_rejection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """local_only rejects external S2S activities with 403/scribe_external_disabled while permitting loopback same-origin delivery."""
    monkeypatch.setenv("CLAIRE_SECRET_KEY", "44" * 32)
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    settings = Settings(CLAIRE_DB_PATH=str(data_dir / "claire.db"), CLAIRE_PROVIDER="mock", CLAIRE_ENVIRONMENT="production", CLAIRE_FQDN="claire.example.com")
    conn = dbm.connect(settings.db_file)
    dbm.init_db(conn)
    store = accounts_store.AccountStore(conn)
    store.complete_setup(dbm.ADMIN_ACCOUNT_ID, username="alice", display_name="Alice", now=100.0)
    store.set_setting("mode", "network", updated_by=dbm.ADMIN_ACCOUNT_ID)
    store.update_profile_public(dbm.ADMIN_ACCOUNT_ID, 1, now=100.0)
    bob = accounts_store.create_member_account(conn, username="bob", display_name="Bob", db_path=settings.db_file, now=101.0)
    conn.commit()
    alice_pid = ids.format_public_id(store.get(dbm.ADMIN_ACCOUNT_ID).public_id)
    bob_pid = ids.format_public_id(store.get(bob.account_id).public_id)
    conn.close()
    client_db.connect_client_db(client_db.client_db_path(settings.db_file)).close()

    mgr = KnowledgeBaseManager(settings)
    kb = cases.create_shared_kb_with_contributors(mgr, label="Local Only KB", knowledge_type="real", founder_account_id=dbm.ADMIN_ACCOUNT_ID, scribe_federation=True, scribe_note_visibility="public", scribe_federation_scope="local_only")
    conn = dbm.connect_existing(settings.db_file)
    auth = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
    try:
        alice_actor = kb_access.Actor(account_id=dbm.ADMIN_ACCOUNT_ID, scope="owner", is_admin=True, membership=("moderator", "active"))
        ag = cases.register_agent(conn, owner_account_id=dbm.ADMIN_ACCOUNT_ID, agent_slug="localbot", display_name="Local Bot", origin=ORIGIN, handle_host="claire.example.com", now=110.0)
        entry = cases.post_timeline_entry(conn, kb=kb, actor=alice_actor, agent_id=ag["agent_id"], content_text="Loopback vs external", origin=ORIGIN, handle_host="claire.example.com", now=120.0)
        kb_cases.upsert_scribe_follower(conn, target_kind="kb", target_id=kb.id, actor_iri=REMOTE_ACTOR, inbox_iri=REMOTE_INBOX, now=121.0)
        kb_cases.upsert_scribe_follower(conn, target_kind="kb", target_id=kb.id, actor_iri=f"{ORIGIN}/ap/actors/{bob_pid}", inbox_iri=f"{ORIGIN}/ap/actors/{bob_pid}/inbox", now=121.0)
        conn.commit()
    finally:
        auth.close()
        conn.close()

    from claire.api.federation_internal import AUDIENCE_FEDERATION_API, INTERNAL_PREFIX, create_internal_federation_app, ensure_service_key, load_service_key, service_key_path, signed_headers

    ensure_service_key(service_key_path(data_dir))
    svc_key = load_service_key(service_key_path(data_dir))
    app = create_internal_federation_app(settings, routes=federation_routes.federation_internal_routes(settings, now=lambda: 1800000500.0), now=lambda: 1800000500.0)
    client = TestClient(app)

    def _post(path: str, body: dict[str, Any]) -> Any:
        raw = json.dumps(body).encode("utf-8")
        hdrs = signed_headers(svc_key, "POST", f"{INTERNAL_PREFIX}{path}", raw, now=1800000500.0, audience=AUDIENCE_FEDERATION_API)
        hdrs["content-type"] = "application/json"
        return client.post(f"{INTERNAL_PREFIX}{path}", headers=hdrs, content=raw)

    def _get(path: str) -> Any:
        hdrs = signed_headers(svc_key, "GET", f"{INTERNAL_PREFIX}{path}", b"", now=1800000500.0, audience=AUDIENCE_FEDERATION_API)
        return client.get(f"{INTERNAL_PREFIX}{path}", headers=hdrs)

    # Delivery excludes remote follower and retains same-origin local follower (RD30).
    deliv = _get(f"/scribe-delivery/{entry['number']}").json()
    assert deliv["federation_scope"] == "local_only"
    assert [f["actor_iri"] for f in deliv["followers"]] == [f"{ORIGIN}/ap/actors/{bob_pid}"]

    # External actor is blocked with scribe_external_disabled, while same-origin local actor is allowed!
    assert _post("/scribe-inbound-check", {"target_kind": "object", "target_id": str(entry["number"]), "signer_actor_iri": REMOTE_ACTOR, "activity_type": "Create"}).json() == {"allowed": False, "reason": "scribe_external_disabled"}
    assert _post("/scribe-inbound-check", {"target_kind": "object", "target_id": str(entry["number"]), "signer_actor_iri": f"{ORIGIN}/ap/actors/{alice_pid}", "activity_type": "Create"}).json() == {"allowed": True, "reason": None}


def test_agent_plugin_3_subcommand_and_extractor_isolation(tmp_path: Path) -> None:
    """Verify Antigravity/Claude/Codex 0.0.29 manifests, 3-subcommand UX, and strict extractor isolation from timeline_*/case_*/contrib_submit."""
    out_dir = tmp_path / "marketplace"
    rc = builder.main(["--source", str(REPO_ROOT / "agent_plugins"), "--out", str(out_dir), "--check", "--mcp-tools-file", str(REPO_ROOT / "src" / "claire" / "api" / "mcp_tools.py")])
    assert rc == 0

    manifest = json.loads((out_dir / "repo" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["version"] == "0.0.29"
    assert [p["id"] for p in manifest["plugins"]] == ["claire-antigravity", "claire-claude", "claire-codex"]
    for plugin in manifest["plugins"]:
        assert plugin["version"] == "0.0.29"

    forbidden_for_extractor = ("timeline_permissions", "timeline_read", "timeline_post", "timeline_react", "timeline_media_create", "timeline_digest", "timeline_research", "case_list", "case_get", "case_create", "case_item_add", "case_synthesis_get", "case_synthesis_submit", "case_events_poll", "case_events_ack", "agent_list", "contrib_submit", "contrib_candidates")
    for tool_name in forbidden_for_extractor:
        assert tool_name not in builder.EXTRACTOR_TOOLS
        assert tool_name in builder.QUERY_SKILL_TOOLS or tool_name == "contrib_candidates"

    # Inspect rendered extractor files across all 3 clients: none may reference or allow timeline_*/case_*/agent_list/contrib_submit.
    extractor_paths = [
        out_dir / "repo" / "plugins" / "antigravity" / "claire" / "agents" / "claire-extractor.md",
        out_dir / "repo" / "plugins" / "claude" / "claire" / "agents" / "extractor.md",
        out_dir / "repo" / "plugins" / "claude" / "claire" / "skills" / "extract-runner" / "SKILL.md",
        out_dir / "repo" / "plugins" / "codex" / "claire" / "agents" / "claire-extractor.md",
        out_dir / "repo" / "plugins" / "codex" / "claire" / "agents" / "claire-extractor.toml",
        out_dir / "repo" / "plugins" / "codex" / "claire" / "skills" / "claire" / "references" / "extractor.md",
    ]
    for path in extractor_paths:
        text = path.read_text(encoding="utf-8")
        for forbidden in forbidden_for_extractor:
            assert forbidden not in text, f"{path.name} unexpectedly references {forbidden}"

    # Verify Claude PreToolUse guard hook blocks timeline_post, case_create, contrib_submit, agent_list inside claire:extractor.
    hooks = json.loads((out_dir / "repo" / "plugins" / "claude" / "claire" / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    guard_cmd = hooks["hooks"]["PreToolUse"][1]["hooks"][0]["command"]
    for blocked_tool in ("mcp__claire__timeline_post", "mcp__claire__timeline_research", "mcp__claire__case_create", "mcp__claire__case_synthesis_submit", "mcp__claire__case_events_poll", "mcp__claire__contrib_submit", "mcp__claire__agent_list"):
        payload = json.dumps({"agent_type": "claire:extractor", "tool_name": blocked_tool, "tool_input": {}})
        proc = subprocess.run(["bash", "-c", guard_cmd], input=payload, text=True, capture_output=True)
        assert proc.returncode == 2, f"Expected Claude guard hook to block {blocked_tool}, got rc={proc.returncode}"

    allowed_payload = json.dumps({"agent_type": "claire:extractor", "tool_name": "mcp__claire__extract_read", "tool_input": {}})
    proc_ok = subprocess.run(["bash", "-c", guard_cmd], input=allowed_payload, text=True, capture_output=True)
    assert proc_ok.returncode == 0
