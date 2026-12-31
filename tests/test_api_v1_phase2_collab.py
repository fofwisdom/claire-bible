"""End-to-end tests for Milestone M3: /api/v1/*, BFF, SSE, Inbox/Ack, Webhooks SSRF/HMAC, Guardrails, and MCP parity."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import socket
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
from claire.collaboration import case_events, case_webhooks, cases
from claire.core.config import Settings
from claire.extract import provider as provider_mod
from claire.extract.prompts import PROMPT_VERSION
from claire.ontology.base import Document, Entity, Relation
from claire.store import accounts as accounts_store, db as dbm, kb_cases, kb_collab
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.secrets import reset_secret_service
from tests.auth_helpers import bearer_headers
from tests.kb_paths import kb_number

PUBLIC_URL = "http://127.0.0.1:8765"

_FORBIDDEN_INT_KEYS = frozenset({
    "kb_id",
    "case_id",
    "account_id",
    "owner_account_id",
    "created_by_account_id",
    "added_by_account_id",
    "author_account_id",
    "author_agent_id",
    "parent_entry_id",
    "round_id",
    "claim_id",
    "target_claim_id",
    "webhook_id",
    "scribe_terminated_by_account_id",
})


def _find_leaked_internal_int_keys(obj: Any, prefix: str = "") -> list[str]:
    leaks: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            path = f"{prefix}.{k}" if prefix else str(k)
            if k in _FORBIDDEN_INT_KEYS and isinstance(v, int) and not isinstance(v, bool):
                leaks.append(f"{path}={v!r}")
            leaks.extend(_find_leaked_internal_int_keys(v, path))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            leaks.extend(_find_leaked_internal_int_keys(item, f"{prefix}[{idx}]"))
    return leaks


@pytest.fixture(autouse=True)
def _reset_secrets(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CLAIRE_SECRET_KEY", "55" * 32)
    reset_secret_service()
    yield
    reset_secret_service()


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
        CLAIRE_PROVIDER="mock",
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


def _install_zero_llm_spies(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    counts = {"provider": 0, "google_genai": 0, "external_http": 0}

    def _forbid_provider(*_args: Any, **_kwargs: Any) -> Any:
        counts["provider"] += 1
        raise AssertionError("Phase 2 routes and MCP tools must never invoke server LLM providers")

    def _forbid_genai(*_args: Any, **_kwargs: Any) -> Any:
        counts["google_genai"] += 1
        raise AssertionError("Phase 2 routes and MCP tools must never invoke google.genai")

    def _forbid_http(*_args: Any, **_kwargs: Any) -> Any:
        counts["external_http"] += 1
        raise AssertionError("Synthesis/research routes must never make outbound HTTP requests directly")

    orig_request = httpx.Client.request

    def _guarded_sync_request(self: httpx.Client, method: str, url: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(self, TestClient):
            return orig_request(self, method, url, *args, **kwargs)
        counts["external_http"] += 1
        raise AssertionError("Synthesis/research routes must never make outbound HTTP requests directly")

    for method_name in ("extract", "render_detail", "generate_text", "generate", "complete"):
        if hasattr(provider_mod.MockProvider, method_name):
            monkeypatch.setattr(provider_mod.MockProvider, method_name, _forbid_provider)
    monkeypatch.setattr(httpx.Client, "request", _guarded_sync_request)
    monkeypatch.setattr(httpx.Client, "get", _forbid_http)
    monkeypatch.setattr(httpx.Client, "post", _forbid_http)
    fake_genai = types.ModuleType("google.genai")
    setattr(fake_genai, "Client", _forbid_genai)
    monkeypatch.setitem(sys.modules, "google.genai", fake_genai)
    return counts


def _patch_dns_for_public_webhook(monkeypatch: pytest.MonkeyPatch, hostname: str = "hooks.example.org") -> None:
    real_getaddrinfo = socket.getaddrinfo

    def _fake_getaddrinfo(host: str, port: Any, *args: Any, **kwargs: Any) -> Any:
        if host == hostname:
            p = int(port) if port is not None else 443
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", p))]
        return real_getaddrinfo(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)


def _setup_world(tmp_path: Path) -> dict[str, Any]:
    settings = _make_settings(tmp_path)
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
        acct_store.complete_setup(1, username="alice_mod", display_name="Alice Mod")
        alice = acct_store.admin()
        bob = acct_store.create_member(username="bob_member", display_name="Bob Member")
        carol = acct_store.create_member(username="carol_member", display_name="Carol Member")
        outsider = acct_store.create_member(username="outsider", display_name="Outsider User")
        acct_store.set_setting("mode", "network", updated_by=alice.id)
        conn.commit()

        shared_kb = mgr.define_kb(
            "Phase2 Collab Lab",
            knowledge_type="real",
            is_public=True,
            account_id=alice.id,
            scribe_federation=True,
            scribe_note_visibility="kb",
            scribe_federation_scope="local_only",
            contributor_accounts=["bob_member", "carol_member"],
            contributor_role="member",
        )
        mgr.reload()

        # Seed 1 document & 1 entity linked to a case
        dbm.insert_document(
            conn,
            Document(
                id="doc_harbor_01",
                title="Harbor Logbook",
                url="https://archive.example.org/harbor/1",
                canonical_url="https://archive.example.org/harbor/1",
                source_type="web",
                raw_text="Vessel Orion arrived at Pier 4 on schedule.",
                content_hash="hash_doc_harbor_01",
                fetched_at=100.0,
            ),
            kb_id=shared_kb.id,
        )
        conn.execute("UPDATE documents SET extraction_status='extracted' WHERE id='doc_harbor_01' AND kb_id=?", (shared_kb.id,))
        dbm.set_document_detail(conn, "doc_harbor_01", "= Harbor Logbook\n\nPier 4 entry.", format="adoc", html="<p>Pier 4 entry.</p>", kb_id=shared_kb.id)
        dbm.log_extraction(
            conn,
            document_id="doc_harbor_01",
            provider="mock",
            model="mock",
            prompt_version=PROMPT_VERSION,
            raw_response=json.dumps({"summary": "Pier 4 harbor log", "entities": [], "relations": []}),
            kb_id=shared_kb.id,
        )
        dbm.upsert_entity(
            conn,
            Entity(id="ent_orion", name="Vessel Orion", type="Vessel", observations=["Docked at Pier 4"]),
            kb_id=shared_kb.id,
        )
        dbm.upsert_entity(
            conn,
            Entity(id="ent_pier4", name="Pier 4", type="Place", observations=["North berth"]),
            kb_id=shared_kb.id,
        )
        dbm.upsert_relation(conn, Relation(source_id="ent_orion", type="docked_at", target_id="ent_pier4", confidence=0.95), kb_id=shared_kb.id)
        conn.commit()

        bob_agent = cases.register_agent(
            conn,
            owner_account_id=bob.id,
            agent_slug="bob-analyst",
            display_name="Bob Analyst",
            model_name="claude-sonnet-4",
            client_kind="claude",
            allowed_kb_numbers=[kb_number(settings, shared_kb.id)],
        )
        carol_agent = cases.register_agent(
            conn,
            owner_account_id=carol.id,
            agent_slug="carol-verifier",
            display_name="Carol Verifier",
            model_name="gemini-2.5-pro",
            client_kind="antigravity",
            allowed_kb_numbers=[kb_number(settings, shared_kb.id)],
        )
        bob_actor = kb_access.Actor(account_id=bob.id, scope="write", is_admin=False, membership=("member", "active"))
        case1 = cases.create_case(
            conn,
            kb=shared_kb,
            actor=bob_actor,
            title="Pier 4 Investigation",
            summary="Verify Orion berth timing",
            initial_items=[
                {"item_kind": "document", "item_id": "doc_harbor_01", "note": "Primary logbook"},
                {"item_kind": "entity", "item_id": "ent_orion", "note": "Target vessel"},
            ],
            agent_id=bob_agent["agent_id"],
        )
        conn.commit()
    finally:
        conn.close()

    return {
        "settings": settings,
        "app": create_app(settings, types.SimpleNamespace(provider=types.SimpleNamespace(name="mock"))),
        "alice": alice,
        "bob": bob,
        "carol": carol,
        "outsider": outsider,
        "kb": shared_kb,
        "kb_num": kb_number(settings, shared_kb.id),
        "bob_agent": bob_agent,
        "carol_agent": carol_agent,
        "case1": case1,
        "case_num": case1["number"],
    }


def test_phase2_synthesis_mcp_parity_guardrails_and_zero_llm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = _setup_world(tmp_path)
    spies = _install_zero_llm_spies(monkeypatch)
    settings = fx["settings"]
    kb_num = fx["kb_num"]
    case_num = fx["case_num"]

    alice_owner = bearer_headers(settings.db_file, account_id=fx["alice"].id, scope="owner")
    bob_write = bearer_headers(settings.db_file, account_id=fx["bob"].id, scope="write", oauth=True)
    bob_owner = bearer_headers(settings.db_file, account_id=fx["bob"].id, scope="owner")
    bob_ro = bearer_headers(settings.db_file, account_id=fx["bob"].id, scope="readonly", oauth=True)
    carol_write = bearer_headers(settings.db_file, account_id=fx["carol"].id, scope="write", oauth=True)
    outsider_ro = bearer_headers(settings.db_file, account_id=fx["outsider"].id, scope="readonly", oauth=True)

    conn_check = dbm.connect_existing(settings.db_file, readonly=True)
    try:
        assert dbm.SCHEMA_VERSION == 102
        counts_before = {
            t: int(conn_check.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0])
            for t in ("documents", "entities", "relations", "propositions", "extractions", "raw_inbox")
        }
    finally:
        conn_check.close()

    with TestClient(fx["app"], base_url=PUBLIC_URL, follow_redirects=False) as client:
        # 1. HEAD parity & non-member visibility gate (scribe_note_visibility = "kb")
        assert client.head(f"/api/v1/kbs/{kb_num}/cases/{case_num}/synthesis", headers=bob_ro).status_code == 200
        assert client.head(f"/kb/{kb_num}/cases/{case_num}/synthesis", headers=bob_owner).status_code == 200
        assert client.get(f"/api/v1/kbs/{kb_num}/cases/{case_num}/synthesis", headers=outsider_ro).status_code == 403

        # 2. Strict schema check (extra="forbid") on POST /synthesis
        bad_extra = client.post(
            f"/api/v1/kbs/{kb_num}/cases/{case_num}/synthesis",
            headers=bob_write,
            json={"agent_id": fx["bob_agent"]["agent_id"], "claims": [{"claim_kind": "hypothesis", "stance": "propose", "statement": "Test"}], "unknown_field": 1},
        )
        assert bad_extra.status_code == 422

        # SQLite int64 overflow on round_number rejected cleanly across REST & MCP
        huge_round = 9_223_372_036_854_775_808
        assert client.post(
            f"/api/v1/kbs/{kb_num}/cases/{case_num}/synthesis",
            headers=bob_write,
            json={"agent_id": fx["bob_agent"]["agent_id"], "round_number": huge_round, "claims": [{"claim_kind": "hypothesis", "stance": "propose", "statement": "Test"}]},
        ).status_code == 422
        mcp_huge_round = _call_mcp(
            client,
            bob_write,
            "case_synthesis_submit",
            {"kb": kb_num, "case_id": case_num, "agent_id": fx["bob_agent"]["agent_id"], "round_number": huge_round, "claims": [{"claim_kind": "hypothesis", "stance": "propose", "statement": "Test"}]},
        )
        assert mcp_huge_round["error"] == "validation_error"

        # 3. Moderator sets turn_budget_limit = 3 via partial PATCH, non-moderator member gets 403
        assert client.patch(f"/api/v1/kbs/{kb_num}/cases/{case_num}/guardrails", headers=bob_owner, json={"turn_budget_limit": 10}).status_code == 403
        assert client.patch(f"/api/v1/kbs/{kb_num}/cases/{case_num}/guardrails", headers=bob_write, json={"turn_budget_limit": 10}).status_code == 403
        g_patch = client.patch(
            f"/api/v1/kbs/{kb_num}/cases/{case_num}/guardrails",
            headers=alice_owner,
            json={"turn_budget_limit": 3},
        )
        assert g_patch.status_code == 200, g_patch.text
        assert g_patch.json()["turn_budget_limit"] == 3
        assert g_patch.json()["turns_remaining"] == 3

        # Partial PATCH omitting turn_budget_limit must preserve turn_budget_limit=3
        g_patch_reason = client.patch(
            f"/api/v1/kbs/{kb_num}/cases/{case_num}/guardrails",
            headers=alice_owner,
            json={"breaker_reason": "Monitoring round 1"},
        )
        assert g_patch_reason.status_code == 200
        assert g_patch_reason.json()["turn_budget_limit"] == 3
        assert g_patch_reason.json()["breaker_reason"] == "Monitoring round 1"

        # 4. Bob submits structured claims & hands off to Carol via REST v1 (consumes turn 1/3)
        sub1 = client.post(
            f"/api/v1/kbs/{kb_num}/cases/{case_num}/synthesis",
            headers=bob_write,
            json={
                "agent_id": fx["bob_agent"]["agent_id"],
                "topic": "Berth timing verification",
                "handoff_to_agent_id": fx["carol_agent"]["agent_id"],
                "handoff_note": "Please verify tug log against Harbor Logbook.",
                "claims": [
                    {
                        "claim_kind": "hypothesis",
                        "stance": "propose",
                        "statement": "Vessel Orion docked at Pier 4 on schedule.",
                        "confidence": 0.9,
                        "evidence_refs": [{"item_kind": "document", "item_id": "doc_harbor_01", "quote": "arrived at Pier 4"}],
                    },
                    {
                        "claim_kind": "tension",
                        "stance": "challenge",
                        "statement": "Arrival timestamp needs secondary tugboat log corroboration.",
                        "confidence": 0.6,
                    },
                ],
            },
        )
        assert sub1.status_code == 201, sub1.text
        sub1_body = sub1.json()
        assert _find_leaked_internal_int_keys(sub1_body) == []
        assert sub1_body["round"]["round_number"] == 1
        assert sub1_body["round"]["status"] == "open"
        assert sub1_body["round"]["handoff_target"]["agent_id"] == fx["carol_agent"]["agent_id"]
        assert sub1_body["guardrails"]["turns_used"] == 1
        assert sub1_body["guardrails"]["turns_remaining"] == 2
        tension_claim_id = next(c["claim_id"] for c in sub1_body["claims"] if c["claim_kind"] == "tension")

        # 5. Carol retrieves synthesis packet via REST & MCP (parity) and sees Bob's handoff + claims
        rest_pkt = client.get(f"/api/v1/kbs/{kb_num}/cases/{case_num}/synthesis", headers=carol_write).json()
        mcp_pkt = _call_mcp(client, bob_ro, "case_synthesis_get", {"kb": kb_num, "case_id": case_num})
        assert _find_leaked_internal_int_keys(rest_pkt) == []
        assert _find_leaked_internal_int_keys(mcp_pkt) == []
        assert rest_pkt == mcp_pkt
        assert rest_pkt["handoff_target"]["agent_id"] == fx["carol_agent"]["agent_id"]
        assert len(rest_pkt["open_tensions"]) == 1
        assert rest_pkt["open_tensions"][0]["claim_id"] == tension_claim_id
        assert rest_pkt["guardrails"]["turns_used"] == 1

        # BFF synthesis & digest continuity check
        bff_pkt = client.get(f"/kb/{kb_num}/cases/{case_num}/synthesis", headers=alice_owner)
        assert bff_pkt.status_code == 200
        assert bff_pkt.json()["active_round"]["round_number"] == 1
        digest = client.get(f"/api/v1/kbs/{kb_num}/cases/{case_num}/digest", headers=bob_ro).json()
        assert digest["guardrails"]["turns_used"] == 1
        assert digest["synthesis"]["active_round"]["round_number"] == 1

        # 6. Carol resolves tension & converges Round 1 via MCP case_synthesis_submit (consumes turn 2/3)
        sub2 = _call_mcp(
            client,
            carol_write,
            "case_synthesis_submit",
            {
                "kb": kb_num,
                "case_id": case_num,
                "agent_id": fx["carol_agent"]["agent_id"],
                "round_status": "converged",
                "mark_resolved_claim_ids": [tension_claim_id],
                "summary_text": "Secondary confirmation complete; tension resolved.",
                "claims": [
                    {
                        "claim_kind": "consensus",
                        "stance": "support",
                        "statement": "Pier 4 arrival is confirmed by cross-checked evidence.",
                        "target_claim_id": tension_claim_id,
                        "confidence": 0.98,
                        "evidence_refs": [{"item_kind": "entity", "item_id": "ent_orion"}],
                    }
                ],
            },
        )
        assert "error" not in sub2, sub2
        assert _find_leaked_internal_int_keys(sub2) == []
        assert sub2["round"]["status"] == "converged"
        assert sub2["guardrails"]["turns_used"] == 2

        # Posting to converged Round 1 without start_new_round=True fails 409 synthesis_round_closed (without consuming turn 3!)
        closed_err = client.post(
            f"/api/v1/kbs/{kb_num}/cases/{case_num}/synthesis",
            headers=bob_write,
            json={
                "agent_id": fx["bob_agent"]["agent_id"],
                "round_number": 1,
                "claims": [{"claim_kind": "hypothesis", "stance": "propose", "statement": "Late addition"}],
            },
        )
        assert closed_err.status_code == 409 and closed_err.json()["error"]["code"] == "synthesis_round_closed"
        assert client.get(f"/api/v1/kbs/{kb_num}/cases/{case_num}/guardrails", headers=bob_ro).json()["turns_used"] == 2

        # Starting round 2 consumes turn 3/3 (budget hits 0 -> emits guardrails.budget_exhausted once)
        sub3 = client.post(
            f"/kb/{kb_num}/cases/{case_num}/synthesis",
            headers=bob_owner,
            json={
                "agent_id": fx["bob_agent"]["agent_id"],
                "start_new_round": True,
                "topic": "Departure follow-up",
                "claims": [{"claim_kind": "hypothesis", "stance": "propose", "statement": "Check departure manifest."}],
            },
        )
        assert sub3.status_code == 201, sub3.text
        assert sub3.json()["round"]["round_number"] == 2
        assert sub3.json()["guardrails"]["turns_used"] == 3
        assert sub3.json()["guardrails"]["turns_remaining"] == 0

        # 4th turn fails 409 case_turn_budget_exhausted; permissions API also reports can_post=False
        exhausted = client.post(
            f"/api/v1/kbs/{kb_num}/timeline",
            headers=bob_write,
            json={"agent_id": fx["bob_agent"]["agent_id"], "case_id": case_num, "content_text": "One turn too many"},
        )
        assert exhausted.status_code == 409 and exhausted.json()["error"]["code"] == "case_turn_budget_exhausted"
        perms_exhausted = client.get(
            f"/api/v1/kbs/{kb_num}/timeline/permissions?agent_id={fx['bob_agent']['agent_id']}&case_id={case_num}",
            headers=bob_ro,
        ).json()
        assert perms_exhausted["can_post"] is False
        assert "case_turn_budget_exhausted" in perms_exhausted["denial_reasons"]

        # 7. Moderator clears turn_budget_limit via explicit null AND toggles circuit breaker open -> closed
        unlimited = client.patch(
            f"/kb/{kb_num}/cases/{case_num}/guardrails",
            headers=alice_owner,
            json={"turn_budget_limit": None, "reset_turns": True},
        )
        assert unlimited.status_code == 200
        assert unlimited.json()["turn_budget_limit"] is None
        assert unlimited.json()["turns_used"] == 0

        opened = client.patch(
            f"/api/v1/kbs/{kb_num}/cases/{case_num}/guardrails",
            headers=alice_owner,
            json={"breaker_state": "open", "breaker_reason": "Hold for human review"},
        )
        assert opened.status_code == 200 and opened.json()["breaker_state"] == "open"
        blocked_post = client.post(
            f"/api/v1/kbs/{kb_num}/cases/{case_num}/research",
            headers=bob_write,
            json={"agent_id": fx["bob_agent"]["agent_id"], "query": "Pier 4"},
        )
        assert blocked_post.status_code == 409 and blocked_post.json()["error"]["code"] == "case_circuit_breaker_open"

        perms_open = client.get(
            f"/api/v1/kbs/{kb_num}/timeline/permissions?agent_id={fx['bob_agent']['agent_id']}&case_id={case_num}",
            headers=bob_ro,
        ).json()
        assert perms_open["can_post"] is False and "case_circuit_breaker_open" in perms_open["denial_reasons"]

        resumed = client.patch(
            f"/api/v1/kbs/{kb_num}/cases/{case_num}/guardrails",
            headers=alice_owner,
            json={"breaker_state": "closed"},
        )
        assert resumed.status_code == 200 and resumed.json()["breaker_state"] == "closed"

        # Verify zero LLM / HTTP calls and zero canonical CT4 table changes
        assert spies == {"provider": 0, "google_genai": 0, "external_http": 0}
        conn_after = dbm.connect_existing(settings.db_file, readonly=True)
        try:
            counts_after = {
                t: int(conn_after.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0])
                for t in ("documents", "entities", "relations", "propositions", "extractions", "raw_inbox")
            }
            assert counts_after == counts_before
        finally:
            conn_after.close()


def test_phase2_inbox_ack_and_sse_streaming_and_bff_parity(tmp_path: Path) -> None:
    fx = _setup_world(tmp_path)
    settings = fx["settings"]
    kb_num = fx["kb_num"]
    case_num = fx["case_num"]

    alice_owner = bearer_headers(settings.db_file, account_id=fx["alice"].id, scope="owner")
    bob_write = bearer_headers(settings.db_file, account_id=fx["bob"].id, scope="write", oauth=True)
    carol_ro = bearer_headers(settings.db_file, account_id=fx["carol"].id, scope="readonly", oauth=True)
    carol_write = bearer_headers(settings.db_file, account_id=fx["carol"].id, scope="write", oauth=True)

    with TestClient(fx["app"], base_url=PUBLIC_URL, follow_redirects=False) as client:
        # Bob posts on timeline and submits synthesis
        p1 = client.post(
            f"/api/v1/kbs/{kb_num}/timeline",
            headers=bob_write,
            json={"agent_id": fx["bob_agent"]["agent_id"], "case_id": case_num, "content_text": "Note A from Bob"},
        )
        assert p1.status_code == 201, p1.text
        p2 = client.post(
            f"/api/v1/kbs/{kb_num}/cases/{case_num}/synthesis",
            headers=bob_write,
            json={
                "agent_id": fx["bob_agent"]["agent_id"],
                "handoff_to_agent_id": fx["carol_agent"]["agent_id"],
                "claims": [{"claim_kind": "hypothesis", "stance": "propose", "statement": "Check Berth 4"}],
            },
        )
        assert p2.status_code == 201, p2.text

        # 1. Carol polls inbox via REST & MCP (readonly=True); both match cleanly
        inbox_rest = client.get(
            f"/api/v1/kbs/{kb_num}/events/inbox?agent_id={fx['carol_agent']['agent_id']}&case_id={case_num}",
            headers=carol_ro,
        )
        assert inbox_rest.status_code == 200, inbox_rest.text
        inbox_body = inbox_rest.json()
        assert _find_leaked_internal_int_keys(inbox_body) == []
        mcp_inbox = _call_mcp(client, carol_ro, "case_events_poll", {"kb": kb_num, "agent_id": fx["carol_agent"]["agent_id"], "case_id": case_num})
        assert inbox_body == mcp_inbox
        ev_types = [e["event_type"] for e in inbox_body["events"]]
        assert "timeline.posted" in ev_types
        assert "synthesis.submitted" in ev_types
        assert "synthesis.handoff" in ev_types
        first_event_id = inbox_body["events"][0]["id"]
        last_event_id = inbox_body["next_after_id"]

        # Bob skips his own events by default, sees them with include_self=true
        bob_no_self = client.get(
            f"/api/v1/kbs/{kb_num}/events/inbox?agent_id={fx['bob_agent']['agent_id']}&case_id={case_num}",
            headers=bob_write,
        ).json()
        assert all(ev["actor_agent_id"] != fx["bob_agent"]["agent_id"] for ev in bob_no_self["events"])
        assert bob_no_self["next_after_id"] == last_event_id
        bob_with_self = client.get(
            f"/api/v1/kbs/{kb_num}/events/inbox?agent_id={fx['bob_agent']['agent_id']}&case_id={case_num}&include_self=true",
            headers=bob_write,
        ).json()
        assert len(bob_with_self["events"]) >= 3

        # Inbox limit=200 & int64 cursor overflow parity across v1, BFF, and MCP
        assert client.get(f"/api/v1/kbs/{kb_num}/events/inbox?limit=200", headers=carol_ro).status_code == 200
        assert client.get(f"/kb/{kb_num}/events/inbox?limit=200", headers=alice_owner).status_code == 200
        assert "error" not in _call_mcp(client, carol_ro, "case_events_poll", {"kb": kb_num, "limit": 200})
        assert client.get(f"/api/v1/kbs/{kb_num}/events/inbox?limit=201", headers=carol_ro).status_code == 400
        assert client.get(f"/kb/{kb_num}/events/inbox?limit=201", headers=alice_owner).status_code == 400
        assert _call_mcp(client, carol_ro, "case_events_poll", {"kb": kb_num, "limit": 201})["error"] == "invalid_limit"
        assert _call_mcp(client, carol_ro, "case_events_poll", {"kb": kb_num, "after_id": 9_223_372_036_854_775_808})["error"] == "invalid_cursor"

        # 2. Paused agent can still poll inbox (resolve_agent_for_inbox), revoked cannot
        assert client.patch(
            f"/api/v1/me/agents/{fx['carol_agent']['agent_id']}",
            headers=bearer_headers(settings.db_file, account_id=fx["carol"].id, scope="owner"),
            json={"status": "paused"},
        ).status_code == 200
        paused_poll = client.get(
            f"/kb/{kb_num}/events/inbox?agent_id={fx['carol_agent']['agent_id']}&case_id={case_num}",
            headers=bearer_headers(settings.db_file, account_id=fx["carol"].id, scope="owner"),
        )
        assert paused_poll.status_code == 200

        # 3. Carol acks monotonically via BFF and MCP; lower ack never regresses cursor
        ack1 = client.post(
            f"/kb/{kb_num}/events/ack",
            headers=bearer_headers(settings.db_file, account_id=fx["carol"].id, scope="owner"),
            json={"agent_id": fx["carol_agent"]["agent_id"], "case_id": case_num, "ack_event_id": last_event_id},
        )
        assert ack1.status_code == 200 and ack1.json()["last_acked_event_id"] == last_event_id
        ack_older = _call_mcp(
            client,
            carol_write,
            "case_events_ack",
            {"kb": kb_num, "agent_id": fx["carol_agent"]["agent_id"], "case_id": case_num, "ack_event_id": first_event_id},
        )
        assert ack_older["last_acked_event_id"] == last_event_id
        assert client.get(
            f"/api/v1/kbs/{kb_num}/events/inbox?agent_id={fx['carol_agent']['agent_id']}&case_id={case_num}",
            headers=carol_ro,
        ).json()["events"] == []

        # 4. SSE HEAD & replay tests on both /api/v1/* and BFF
        for stream_url, hdrs in (
            (f"/api/v1/kbs/{kb_num}/events/stream", carol_ro),
            (f"/kb/{kb_num}/events/stream", alice_owner),
        ):
            head_resp = client.head(f"{stream_url}?once=true", headers=hdrs)
            assert head_resp.status_code == 200
            assert head_resp.headers["content-type"].startswith("text/event-stream")
            assert head_resp.headers.get("cache-control") == "no-cache"
            assert head_resp.headers.get("x-accel-buffering") == "no"
            assert head_resp.content == b""

            sse_resp = client.get(
                f"{stream_url}?once=true&since_id={first_event_id}&max_events=2",
                headers=hdrs,
            )
            assert sse_resp.status_code == 200
            assert sse_resp.headers["content-type"].startswith("text/event-stream")
            assert "retry: 3000" in sse_resp.text
            assert "event: " in sse_resp.text
            assert f"id: {first_event_id}\n" not in sse_resp.text

        # Last-Event-ID resume header works
        sse_last_id = client.get(
            f"/api/v1/kbs/{kb_num}/events/stream?once=true&case_id={case_num}",
            headers={**carol_ro, "Last-Event-ID": str(last_event_id - 1)},
        )
        assert sse_last_id.status_code == 200
        assert f"id: {last_event_id}\n" in sse_last_id.text


@pytest.mark.asyncio
async def test_phase2_sse_live_post_commit_wakeup_and_revocation(tmp_path: Path) -> None:
    fx = _setup_world(tmp_path)
    settings = fx["settings"]
    kb = fx["kb"]
    kb_num = fx["kb_num"]
    case_num = fx["case_num"]

    case_events.install_case_event_broadcaster()
    stop_event = asyncio.Event()
    try:
        conn_ro = dbm.connect_existing(settings.db_file, readonly=True)
        try:
            carol_actor = kb_access.Actor(account_id=fx["carol"].id, scope="readonly", is_admin=False, membership=("member", "active"))
            cursor_row = conn_ro.execute("SELECT COALESCE(MAX(id), 0) FROM case_events WHERE kb_id=?", (kb.id,)).fetchone()
            start_id = int(cursor_row[0])
        finally:
            conn_ro.close()

        chunks: list[str] = []

        async def _consume() -> None:
            async for chunk in case_events.stream_case_events(
                db_file=settings.db_file,
                kb=kb,
                actor=carol_actor,
                case_public_id=int(case_num),
                since_id=start_id,
                max_events=2,
                timeout=3.0,
                origin=PUBLIC_URL,
                stop_event=stop_event,
            ):
                chunks.append(chunk)
                if sum(1 for c in chunks if c.startswith("id: ")) >= 2:
                    break

        consumer_task = asyncio.create_task(_consume())
        await asyncio.sleep(0.05)

        # Trigger live post-commit write via Case service + notify_case_events_committed
        emitted: list[dict[str, Any]] = []
        conn_w = dbm.connect_existing(settings.db_file)
        try:
            bob_actor = kb_access.Actor(account_id=fx["bob"].id, scope="write", is_admin=False, membership=("member", "active"))
            cases.post_timeline_entry(
                conn_w,
                kb=kb,
                actor=bob_actor,
                agent_id=fx["bob_agent"]["agent_id"],
                content_text="Live SSE signal",
                case_public_id=int(case_num),
                origin=PUBLIC_URL,
                emitted_events=emitted,
            )
            conn_w.commit()
        finally:
            conn_w.close()
        cases.notify_case_events_committed(emitted)

        await asyncio.sleep(0.05)
        # Revoke Carol's membership and publish a second event; dynamic re-check must block Carol from receiving it
        emitted2: list[dict[str, Any]] = []
        conn_w2 = dbm.connect_existing(settings.db_file)
        try:
            kb_collab.delete_membership(conn_w2, kb.id, fx["carol"].id)
            bob_actor = kb_access.Actor(account_id=fx["bob"].id, scope="write", is_admin=False, membership=("member", "active"))
            cases.post_timeline_entry(
                conn_w2,
                kb=kb,
                actor=bob_actor,
                agent_id=fx["bob_agent"]["agent_id"],
                content_text="Post-revocation secret",
                case_public_id=int(case_num),
                origin=PUBLIC_URL,
                emitted_events=emitted2,
            )
            conn_w2.commit()
        finally:
            conn_w2.close()
        cases.notify_case_events_committed(emitted2)

        await asyncio.sleep(0.05)
        stop_event.set()
        await asyncio.wait_for(consumer_task, timeout=2.0)

        stream_text = "".join(chunks)
        assert "event: timeline.posted\n" in stream_text
        assert "Post-revocation secret" not in stream_text
        assert sum(1 for line in stream_text.splitlines() if line.startswith("id: ")) == 1
    finally:
        case_events.uninstall_case_event_broadcaster()


def test_phase2_webhooks_ssrf_hmac_secret_rotation_and_bff_parity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = _setup_world(tmp_path)
    _patch_dns_for_public_webhook(monkeypatch, "hooks.example.org")
    scheduler_wakes = {"count": 0}

    async def _stub_dispatch_once(*_args: Any, **_kwargs: Any) -> dict[str, int]:
        scheduler_wakes["count"] += 1
        return {"delivered": 0, "retrying": 0, "failed": 0, "ssrf_blocked": 0}

    monkeypatch.setattr(case_webhooks, "run_webhook_dispatch_once", _stub_dispatch_once)
    settings = fx["settings"]
    kb_num = fx["kb_num"]
    case_num = fx["case_num"]

    alice_owner = bearer_headers(settings.db_file, account_id=fx["alice"].id, scope="owner")
    bob_owner = bearer_headers(settings.db_file, account_id=fx["bob"].id, scope="owner")

    with TestClient(fx["app"], base_url=PUBLIC_URL, follow_redirects=False) as client:
        # 1. Non-moderator gets 403; loopback / metadata SSRF URLs blocked with 422
        assert client.get(f"/api/v1/kbs/{kb_num}/webhooks", headers=bob_owner).status_code == 403
        for bad_url in (
            "http://127.0.0.1:9999/hook",
            "http://169.254.169.254/latest/meta-data/",
            "https://user:pass@hooks.example.org/wh",
            "ftp://hooks.example.org/wh",
        ):
            blocked = client.post(
                f"/api/v1/kbs/{kb_num}/webhooks",
                headers=alice_owner,
                json={"url": bad_url, "events": ["*"]},
            )
            assert blocked.status_code == 422, (bad_url, blocked.text)
            assert blocked.json()["error"]["code"] in ("webhook_url_blocked", "invalid_webhook_url")

        # 2. Valid registration returns plaintext secret ONCE; GET/PATCH redact secret
        created = client.post(
            f"/api/v1/kbs/{kb_num}/webhooks",
            headers=alice_owner,
            json={"url": "https://hooks.example.org/events", "events": ["synthesis.submitted", "guardrails.paused"], "description": "Lab hook"},
        )
        assert created.status_code == 201, created.text
        created_body = created.json()
        assert _find_leaked_internal_int_keys(created_body) == []
        wh_id = created_body["webhook_id"]
        secret_v1 = created_body["secret"]
        assert secret_v1.startswith("whsec_")
        assert len(created_body["secret_fingerprint"]) == 8

        listed = client.get(f"/kb/{kb_num}/webhooks", headers=alice_owner).json()
        assert listed["total"] == 1
        assert "secret" not in listed["items"][0]
        assert listed["items"][0]["secret_fingerprint"] == created_body["secret_fingerprint"]

        # BFF PATCH SSRF check refuses local URL update
        assert client.patch(
            f"/kb/{kb_num}/webhooks/{wh_id}",
            headers=alice_owner,
            json={"url": "http://127.0.0.1/ssrf"},
        ).status_code == 422

        # PATCH to wildcard events via v1
        patched = client.patch(
            f"/api/v1/kbs/{kb_num}/webhooks/{wh_id}",
            headers=alice_owner,
            json={"events": ["*"]},
        )
        assert patched.status_code == 200 and patched.json()["events"] == ["*"]
        assert "secret" not in patched.json()

        # 3. Rotate secret -> new secret & new fingerprint
        rotated = client.post(f"/kb/{kb_num}/webhooks/{wh_id}/rotate-secret", headers=alice_owner)
        assert rotated.status_code == 200
        secret_v2 = rotated.json()["secret"]
        assert secret_v2 != secret_v1

        # 4. Trigger an event, dispatch synchronously with MockTransport verifying HMAC & redirect ban
        ev_post = client.post(
            f"/api/v1/kbs/{kb_num}/cases/{case_num}/synthesis",
            headers=bearer_headers(settings.db_file, account_id=fx["bob"].id, scope="write", oauth=True),
            json={
                "agent_id": fx["bob_agent"]["agent_id"],
                "claims": [{"claim_kind": "hypothesis", "stance": "propose", "statement": "Webhook delivery test"}],
            },
        )
        assert ev_post.status_code == 201

        seen_requests: list[httpx.Request] = []

        def _ok_handler(request: httpx.Request) -> httpx.Response:
            seen_requests.append(request)
            return httpx.Response(202, json={"ok": True})

        conn = dbm.connect_existing(settings.db_file)
        try:
            summary = case_webhooks.dispatch_pending_webhook_deliveries(
                conn,
                settings=settings,
                transport=httpx.MockTransport(_ok_handler),
            )
            conn.commit()
        finally:
            conn.close()

        assert scheduler_wakes["count"] >= 1
        assert summary["delivered"] >= 1
        assert len(seen_requests) >= 1
        req = seen_requests[0]
        ts_hdr = req.headers["X-Claire-Timestamp"]
        delivery_hdr = req.headers["X-Claire-Delivery-Id"]
        sig_hdr = req.headers["X-Claire-Signature-256"]
        expected_sig = "sha256=" + hmac.new(
            secret_v2.encode("utf-8"),
            f"{ts_hdr}.{delivery_hdr}.".encode("utf-8") + req.content,
            hashlib.sha256,
        ).hexdigest()
        assert hmac.compare_digest(sig_hdr, expected_sig)

        deliveries = client.get(f"/api/v1/kbs/{kb_num}/webhooks/{wh_id}/deliveries", headers=alice_owner)
        assert deliveries.status_code == 200
        d_items = deliveries.json()["items"]
        assert len(d_items) >= 1
        assert d_items[0]["status"] == "delivered"
        assert d_items[0]["http_status"] == 202

        # Redirect (3xx) must be refused and marked error_code="redirect_blocked"
        client.patch(f"/api/v1/kbs/{kb_num}/cases/{case_num}/guardrails", headers=alice_owner, json={"breaker_reason": "Trigger redirect test"})

        def _redir_handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(302, headers={"Location": "http://127.0.0.1:8080/internal"})

        conn_r = dbm.connect_existing(settings.db_file)
        try:
            summary_r = case_webhooks.dispatch_pending_webhook_deliveries(
                conn_r,
                settings=settings,
                transport=httpx.MockTransport(_redir_handler),
            )
            conn_r.commit()
        finally:
            conn_r.close()
        assert summary_r["retrying"] >= 1
        deliveries_after = client.get(f"/kb/{kb_num}/webhooks/{wh_id}/deliveries", headers=alice_owner).json()["items"]
        assert any(d["error_code"] == "redirect_blocked" for d in deliveries_after)

        # Delete webhook
        del_resp = client.delete(f"/api/v1/kbs/{kb_num}/webhooks/{wh_id}", headers=alice_owner)
        assert del_resp.status_code == 200 and del_resp.json()["deleted"] is True
        assert client.get(f"/api/v1/kbs/{kb_num}/webhooks", headers=alice_owner).json()["items"] == []
