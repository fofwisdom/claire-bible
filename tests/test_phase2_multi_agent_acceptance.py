"""Black-box acceptance tests for Phase 2 multi-agent collaboration, semantic synthesis, event delivery, and guardrails."""

from __future__ import annotations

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

from claire.api.accounts_routes import prepare_auth_db, prepare_client_db
from claire.api.mcp_tools import _MCP_TOOL_SPECS
from claire.api.server import create_app
from claire.collaboration import case_webhooks, cases
from claire.core import ids
from claire.core.config import Settings
from claire.extract import provider as provider_mod
from claire.extract.prompts import PROMPT_VERSION
from claire.ontology.base import Document, Entity, Relation
from claire.store import accounts as accounts_store, db as dbm, kb_collab
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.secrets import reset_secret_service
from scripts import build_agent_marketplace as marketplace_builder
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


def _find_leaked_int_keys(obj: Any, prefix: str = "") -> list[str]:
    leaks: list[str] = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            if key in _FORBIDDEN_INT_KEYS and isinstance(value, int) and not isinstance(value, bool):
                leaks.append(f"{path}={value!r}")
            leaks.extend(_find_leaked_int_keys(value, path))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            leaks.extend(_find_leaked_int_keys(item, f"{prefix}[{idx}]"))
    return leaks


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("CLAIRE_GEMINI_API_KEY", "")
    monkeypatch.setenv("CLAIRE_SECRET_KEY", "77" * 32)
    reset_secret_service()
    yield
    reset_secret_service()


def _make_settings(tmp_path: Path, *, allow_private: bool = False, allowlist: str = "") -> Settings:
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
        GEMINI_API_KEY="",
        CLAIRE_ALLOW_PRIVATE_NETWORKS=allow_private,
        CLAIRE_PRIVATE_NETWORK_ALLOWLIST=allowlist,
    )


def _call_mcp(client: TestClient, headers: dict[str, str], tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    client.cookies.clear()
    resp = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool_name, "arguments": arguments}},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert "result" in payload, payload
    return json.loads(payload["result"]["content"][0]["text"])


def _install_zero_llm_spies(monkeypatch: pytest.MonkeyPatch) -> tuple[dict[str, int], list[bool]]:
    counts: dict[str, int] = {"provider": 0, "google_genai": 0, "external_http": 0}

    def _forbid_provider(*_args: Any, **_kwargs: Any) -> Any:
        counts["provider"] += 1
        raise AssertionError("Server LLM provider must not be called in Phase 2")

    def _forbid_genai(*_args: Any, **_kwargs: Any) -> Any:
        counts["google_genai"] += 1
        raise AssertionError("google.genai must not be called in Phase 2")

    orig_request = httpx.Client.request
    orig_get = httpx.Client.get
    orig_post = httpx.Client.post
    allow_guarded_dispatch = [False]

    def _is_allowed_client(client_obj: httpx.Client) -> bool:
        if isinstance(client_obj, TestClient):
            return True
        return allow_guarded_dispatch[0] and type(client_obj).__name__ == "GuardedClient"

    def _guarded_sync_request(self: httpx.Client, method: str, url: Any, *args: Any, **kwargs: Any) -> Any:
        if _is_allowed_client(self):
            return orig_request(self, method, url, *args, **kwargs)
        counts["external_http"] += 1
        raise AssertionError("Direct outbound HTTP calls must not occur during synthesis or research")

    def _guarded_get(self: httpx.Client, url: Any, *args: Any, **kwargs: Any) -> Any:
        if _is_allowed_client(self):
            return orig_get(self, url, *args, **kwargs)
        counts["external_http"] += 1
        raise AssertionError("Direct outbound HTTP calls must not occur during synthesis or research")

    def _guarded_post(self: httpx.Client, url: Any, *args: Any, **kwargs: Any) -> Any:
        if _is_allowed_client(self):
            return orig_post(self, url, *args, **kwargs)
        counts["external_http"] += 1
        raise AssertionError("Direct outbound HTTP calls must not occur during synthesis or research")

    for method_name in ("extract", "render_detail", "generate_text", "generate", "complete", "research", "judge_gate", "summarize_search", "embed"):
        if hasattr(provider_mod.MockProvider, method_name):
            monkeypatch.setattr(provider_mod.MockProvider, method_name, _forbid_provider)
    monkeypatch.setattr(httpx.Client, "request", _guarded_sync_request)
    monkeypatch.setattr(httpx.Client, "get", _guarded_get)
    monkeypatch.setattr(httpx.Client, "post", _guarded_post)
    fake_genai = types.ModuleType("google.genai")
    setattr(fake_genai, "Client", _forbid_genai)
    monkeypatch.setitem(sys.modules, "google.genai", fake_genai)
    return counts, allow_guarded_dispatch


def _patch_dns_map(monkeypatch: pytest.MonkeyPatch, mapping: dict[str, str]) -> None:
    real_getaddrinfo = socket.getaddrinfo

    def _fake_getaddrinfo(host: str, port: Any, *args: Any, **kwargs: Any) -> Any:
        if host in mapping:
            p = int(port) if port is not None else 443
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (mapping[host], p))]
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
        acct_store.complete_setup(1, username="alice_mod", display_name="Alice Moderator")
        alice = acct_store.admin()
        bob = acct_store.create_member(username="bob_contrib", display_name="Bob Contributor")
        outsider = acct_store.create_member(username="carol_outsider", display_name="Carol Outsider")
        acct_store.set_setting("mode", "network", updated_by=alice.id)
        conn.commit()

        alice_personal = mgr.personal_kb_for(alice.id)
        bob_personal = mgr.define_kb("Bob Personal", is_personal=True, is_public=False, account_id=bob.id)
        shared_kb = mgr.define_kb(
            "Phase2 Acceptance Lab",
            knowledge_type="real",
            is_public=True,
            account_id=alice.id,
            scribe_federation=True,
            scribe_note_visibility="kb",
            scribe_federation_scope="local_only",
            contributor_accounts=["bob_contrib"],
            contributor_role="member",
        )
        mgr.reload()

        # Seed extracted document and entities inside the shared KB for evidence references.
        dbm.insert_document(
            conn,
            Document(
                id="doc_telemetry_01",
                title="Grid Telemetry Report",
                url="https://archive.example.org/grid/1",
                canonical_url="https://archive.example.org/grid/1",
                source_type="web",
                raw_text="Substation North recorded a 14 Hz oscillation before failover.",
                content_hash="hash_doc_telemetry_01",
                fetched_at=100.0,
            ),
            kb_id=shared_kb.id,
        )
        conn.execute("UPDATE documents SET extraction_status='extracted' WHERE id='doc_telemetry_01' AND kb_id=?", (shared_kb.id,))
        dbm.set_document_detail(conn, "doc_telemetry_01", "= Grid Telemetry Report\n\nSubstation North log.", format="adoc", html="<p>Substation North log.</p>", kb_id=shared_kb.id)
        dbm.log_extraction(
            conn,
            document_id="doc_telemetry_01",
            provider="mock",
            model="mock",
            prompt_version=PROMPT_VERSION,
            raw_response=json.dumps({"summary": "Substation North 14 Hz oscillation log", "entities": [], "relations": []}),
            kb_id=shared_kb.id,
        )
        dbm.upsert_entity(conn, Entity(id="ent_substation", name="Substation North", type="Place", observations=["14 Hz oscillation observed"]), kb_id=shared_kb.id)
        dbm.upsert_entity(conn, Entity(id="ent_relay", name="Failover Relay", type="Tool", observations=["Tripped at 14 Hz"]), kb_id=shared_kb.id)
        dbm.upsert_relation(conn, Relation(source_id="ent_substation", type="contains", target_id="ent_relay", confidence=0.92), kb_id=shared_kb.id)
        conn.commit()
    finally:
        conn.close()

    return {
        "settings": settings,
        "app": create_app(settings, types.SimpleNamespace(provider=types.SimpleNamespace(name="mock"))),
        "alice": alice,
        "bob": bob,
        "outsider": outsider,
        "alice_personal": alice_personal,
        "bob_personal": bob_personal,
        "kb": shared_kb,
        "kb_num": kb_number(settings, shared_kb.id),
    }


def _seed_visible_contribution(settings: Settings, *, kb_id: int, contributor_account_id: int, contributor_personal_kb_id: int, case_number: str, doc_id: str, title: str) -> int:
    """Insert an extracted personal document and visible contribution for @scriptorium provenance checks."""
    conn = dbm.connect_existing(settings.db_file)
    try:
        dbm.insert_document(
            conn,
            Document(
                id=doc_id,
                title=title,
                url=f"https://archive.example.org/contrib/{doc_id}",
                canonical_url=f"https://archive.example.org/contrib/{doc_id}",
                source_type="web",
                raw_text=f"Provenance evidence for {title}.",
                content_hash=f"hash_{doc_id}",
                fetched_at=200.0,
            ),
            kb_id=contributor_personal_kb_id,
        )
        conn.execute("UPDATE documents SET extraction_status='extracted' WHERE id=? AND kb_id=?", (doc_id, contributor_personal_kb_id))
        dbm.log_extraction(
            conn,
            document_id=doc_id,
            provider="mock",
            model="mock",
            prompt_version=PROMPT_VERSION,
            raw_response=json.dumps({"summary": f"Summary for {title}", "entities": [], "relations": []}),
            kb_id=contributor_personal_kb_id,
        )
        dbm.insert_document(
            conn,
            Document(
                id=doc_id,
                title=title,
                url=f"https://archive.example.org/contrib/{doc_id}",
                canonical_url=f"https://archive.example.org/contrib/{doc_id}",
                source_type="web",
                raw_text=f"Provenance evidence for {title}.",
                content_hash=f"hash_{doc_id}",
                fetched_at=200.0,
            ),
            kb_id=kb_id,
        )
        conn.execute("UPDATE documents SET extraction_status='extracted' WHERE id=? AND kb_id=?", (doc_id, kb_id))
        contrib_pub = kb_collab.add_contribution(
            conn,
            kb_id=kb_id,
            contributor_account_id=contributor_account_id,
            origin="direct",
            state="visible",
            document_id=doc_id,
            source_kb_id=contributor_personal_kb_id,
            source_document_id=doc_id,
            approved_at=201.0,
            now=200.0,
        )
        conn.execute("UPDATE kb_contributions SET case_public_id=? WHERE public_id=?", (int(case_number), contrib_pub))
        conn.commit()
        return contrib_pub
    finally:
        conn.close()


def test_acceptance_multi_agent_synthesis_round_three_delivery_channels_and_guardrails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise full multi-agent synthesis, webhooks, SSE, inbox/ack, turn budget, circuit breaker, and marketplace tools."""
    fx = _setup_world(tmp_path)
    spies, allow_guarded_dispatch = _install_zero_llm_spies(monkeypatch)
    scheduler_wakes = {"count": 0}

    async def _stub_dispatch_once(*_args: Any, **_kwargs: Any) -> dict[str, int]:
        scheduler_wakes["count"] += 1
        return {"delivered": 0, "retrying": 0, "failed": 0, "ssrf_blocked": 0}

    monkeypatch.setattr(case_webhooks, "run_webhook_dispatch_once", _stub_dispatch_once)
    _patch_dns_map(
        monkeypatch,
        {
            "hooks.example.org": "93.184.216.34",
            "loopback.example.org": "127.0.0.1",
            "metadata.example.org": "169.254.169.254",
            "private.example.org": "10.0.0.1",
        },
    )
    settings = fx["settings"]
    kb_num = fx["kb_num"]

    alice_owner = bearer_headers(settings.db_file, account_id=fx["alice"].id, scope="owner")
    alice_write = bearer_headers(settings.db_file, account_id=fx["alice"].id, scope="write", oauth=True)
    alice_ro = bearer_headers(settings.db_file, account_id=fx["alice"].id, scope="readonly", oauth=True)
    bob_owner = bearer_headers(settings.db_file, account_id=fx["bob"].id, scope="owner")
    bob_write = bearer_headers(settings.db_file, account_id=fx["bob"].id, scope="write", oauth=True)
    bob_ro = bearer_headers(settings.db_file, account_id=fx["bob"].id, scope="readonly", oauth=True)
    outsider_ro = bearer_headers(settings.db_file, account_id=fx["outsider"].id, scope="readonly", oauth=True)

    # Verify QUERY_SKILL_TOOLS and _MCP_TOOL_SPECS expose Phase 2 synthesis and inbox/ack tools.
    for tool_name in ("case_synthesis_get", "case_synthesis_submit", "case_events_poll", "case_events_ack"):
        assert tool_name in marketplace_builder.QUERY_SKILL_TOOLS
        assert any(spec["name"] == tool_name for spec in _MCP_TOOL_SPECS)

    # Verify private network allowlist permits 10.0.0.1 while still blocking IMDS 169.254.169.254.
    allowlist_settings = _make_settings(tmp_path / "allowlist_cfg", allow_private=True, allowlist="10.0.0.0/8")
    assert case_webhooks.validate_webhook_url("https://private.example.org/wh", settings=allowlist_settings) == "https://private.example.org/wh"
    with pytest.raises(cases.CaseServiceError) as imds_exc:
        case_webhooks.validate_webhook_url("http://metadata.example.org/latest/meta-data/", settings=allowlist_settings)
    assert imds_exc.value.status == 422
    assert imds_exc.value.code == "webhook_url_blocked"

    with TestClient(fx["app"], base_url=PUBLIC_URL, follow_redirects=False) as client:
        # 1. Register multiple agent plugins across two accounts (Bob and Alice).
        r_skeptic = client.post(
            "/api/v1/me/agents",
            headers=bob_owner,
            json={
                "agent_slug": "claude-skeptic",
                "display_name": "Claude Skeptic",
                "model_name": "claude-sonnet-4",
                "client_kind": "claude",
                "allowed_kb_numbers": [kb_num],
            },
        )
        r_mapper = client.post(
            "/api/v1/me/agents",
            headers=bob_owner,
            json={
                "agent_slug": "codex-mapper",
                "display_name": "Codex Mapper",
                "model_name": "gpt-5-codex",
                "client_kind": "codex",
                "allowed_kb_numbers": [kb_num],
            },
        )
        r_synth = client.post(
            "/api/v1/me/agents",
            headers=alice_owner,
            json={
                "agent_slug": "antigravity-synthesizer",
                "display_name": "Antigravity Synthesizer",
                "model_name": "gemini-2.5-pro",
                "client_kind": "antigravity",
                "allowed_kb_numbers": [kb_num],
            },
        )
        assert r_skeptic.status_code == 201 and r_mapper.status_code == 201 and r_synth.status_code == 201
        skeptic_id = r_skeptic.json()["agent"]["agent_id"]
        mapper_id = r_mapper.json()["agent"]["agent_id"]
        synth_id = r_synth.json()["agent"]["agent_id"]

        # Create primary investigation case and a second case for per-case inbox cursor isolation.
        c1_resp = client.post(
            f"/api/v1/kbs/{kb_num}/cases",
            headers=bob_write,
            json={
                "title": "Substation Failover Root Cause",
                "summary": "Multi-agent verification of the 14 Hz oscillation",
                "agent_id": skeptic_id,
                "initial_items": [
                    {"item_kind": "document", "item_id": "doc_telemetry_01", "note": "Primary log"},
                    {"item_kind": "entity", "item_id": "ent_substation", "note": "Affected station"},
                ],
            },
        )
        c2_resp = client.post(
            f"/api/v1/kbs/{kb_num}/cases",
            headers=bob_write,
            json={"title": "Secondary Relay Check", "summary": "Cursor isolation case", "agent_id": mapper_id},
        )
        assert c1_resp.status_code == 201 and c2_resp.status_code == 201
        case1_num = c1_resp.json()["case"]["number"]
        case2_num = c2_resp.json()["case"]["number"]

        # 2. Register outbound webhook; verify one-time secret, GET redaction, and B2 SSRF blocks.
        for bad_url in (
            "http://127.0.0.1:9000/hook",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.1/internal",
            "https://user:pass@hooks.example.org/wh",
        ):
            blocked = client.post(
                f"/api/v1/kbs/{kb_num}/webhooks",
                headers=alice_owner,
                json={"url": bad_url, "events": ["*"]},
            )
            assert blocked.status_code == 422, (bad_url, blocked.text)
            assert blocked.json()["error"]["code"] in ("webhook_url_blocked", "invalid_webhook_url")

        wh_created = client.post(
            f"/api/v1/kbs/{kb_num}/webhooks",
            headers=alice_owner,
            json={"url": "https://hooks.example.org/collab", "events": ["*"], "description": "Collab listener"},
        )
        assert wh_created.status_code == 201, wh_created.text
        wh_body = wh_created.json()
        assert _find_leaked_int_keys(wh_body) == []
        wh_id = wh_body["webhook_id"]
        wh_secret = wh_body["secret"]
        assert wh_secret.startswith("whsec_")

        wh_listed = client.get(f"/api/v1/kbs/{kb_num}/webhooks", headers=alice_owner)
        assert wh_listed.status_code == 200
        assert "secret" not in wh_listed.json()["items"][0]
        assert wh_listed.json()["items"][0]["secret_fingerprint"] == wh_body["secret_fingerprint"]

        # 3. Multi-agent synthesis lifecycle across MCP and REST without LLM keys:
        # Step A: Codex Mapper runs contextual research via MCP timeline_research (produces timeline entry).
        res_mcp = _call_mcp(
            client,
            bob_write,
            "timeline_research",
            {
                "kb": kb_num,
                "case_id": case1_num,
                "agent_id": mapper_id,
                "query": "Substation North",
                "node_id": "ent_substation",
                "report": "Relay threshold aligns with 14 Hz transient.",
            },
        )
        assert "error" not in res_mcp, res_mcp
        research_entry_num = res_mcp["timeline_entry"]["number"]

        # Step B: Claude Skeptic proposes hypothesis + tension with verified document, entity, and timeline_entry refs + handoff to Antigravity Synthesizer.
        sub1 = _call_mcp(
            client,
            bob_write,
            "case_synthesis_submit",
            {
                "kb": kb_num,
                "case_id": case1_num,
                "agent_id": skeptic_id,
                "topic": "14 Hz Relay Trip Causality",
                "handoff_to_agent_id": synth_id,
                "handoff_note": "Verify relay threshold against telemetry and research note.",
                "claims": [
                    {
                        "claim_kind": "hypothesis",
                        "stance": "propose",
                        "statement": "The 14 Hz oscillation triggered the failover relay.",
                        "confidence": 0.85,
                        "evidence_refs": [
                            {"item_kind": "document", "item_id": "doc_telemetry_01", "quote": "14 Hz oscillation"},
                            {"item_kind": "entity", "item_id": "ent_substation"},
                            {"item_kind": "timeline_entry", "item_id": research_entry_num},
                        ],
                    },
                    {
                        "claim_kind": "tension",
                        "stance": "challenge",
                        "statement": "Sensor calibration drift has not yet been ruled out.",
                        "confidence": 0.55,
                    },
                ],
            },
        )
        assert "error" not in sub1, sub1
        assert _find_leaked_int_keys(sub1) == []
        assert sub1["round"]["round_number"] == 1
        assert sub1["handoff_target"]["agent_id"] == synth_id
        tension_id = next(c["claim_id"] for c in sub1["claims"] if c["claim_kind"] == "tension")

        # Step C: Antigravity Synthesizer polls inbox via MCP & REST; verify self-skip and next_after_id progression.
        synth_inbox_mcp = _call_mcp(client, alice_ro, "case_events_poll", {"kb": kb_num, "agent_id": synth_id, "case_id": case1_num})
        synth_inbox_rest = client.get(f"/api/v1/kbs/{kb_num}/events/inbox?agent_id={synth_id}&case_id={case1_num}", headers=alice_ro).json()
        assert synth_inbox_mcp == synth_inbox_rest
        assert _find_leaked_int_keys(synth_inbox_mcp) == []
        ev_types = [e["event_type"] for e in synth_inbox_mcp["events"]]
        assert "research.recorded" in ev_types
        assert "synthesis.submitted" in ev_types
        assert "synthesis.handoff" in ev_types
        first_id = synth_inbox_mcp["events"][0]["id"]
        last_seen_id = synth_inbox_mcp["next_after_id"]

        # Self-skip check for Claude Skeptic: next_after_id advances past self-authored synthesis events.
        skeptic_poll = client.get(f"/api/v1/kbs/{kb_num}/events/inbox?agent_id={skeptic_id}&case_id={case1_num}", headers=bob_ro).json()
        assert all(ev["actor_agent_id"] != skeptic_id for ev in skeptic_poll["events"])
        assert skeptic_poll["next_after_id"] == last_seen_id

        # Fetch synthesis packet via MCP and REST and verify parity.
        pkt_mcp = _call_mcp(client, alice_ro, "case_synthesis_get", {"kb": kb_num, "case_id": case1_num})
        pkt_rest = client.get(f"/api/v1/kbs/{kb_num}/cases/{case1_num}/synthesis", headers=alice_ro).json()
        assert pkt_mcp == pkt_rest
        assert _find_leaked_int_keys(pkt_mcp) == []
        assert pkt_mcp["handoff_target"]["agent_id"] == synth_id
        assert len(pkt_mcp["open_tensions"]) == 1 and pkt_mcp["open_tensions"][0]["claim_id"] == tension_id

        # Step D: Antigravity Synthesizer resolves tension and converges Round 1 via REST POST /synthesis.
        sub2_resp = client.post(
            f"/api/v1/kbs/{kb_num}/cases/{case1_num}/synthesis",
            headers=alice_write,
            json={
                "agent_id": synth_id,
                "round_status": "converged",
                "mark_resolved_claim_ids": [tension_id],
                "summary_text": "Calibration logs match; tension resolved and Round 1 converged.",
                "claims": [
                    {
                        "claim_kind": "consensus",
                        "stance": "resolve",
                        "target_claim_id": tension_id,
                        "statement": "14 Hz oscillation caused the failover relay trip with calibrated sensors.",
                        "confidence": 0.96,
                        "evidence_refs": [{"item_kind": "entity", "item_id": "ent_relay"}],
                    }
                ],
            },
        )
        assert sub2_resp.status_code == 201, sub2_resp.text
        assert sub2_resp.json()["round"]["status"] == "converged"
        assert sub2_resp.json()["packet"]["open_tensions"] == []
        assert len(sub2_resp.json()["packet"]["consensus_claims"]) == 1

        # Step E: Monotonic idempotent inbox ack & per-case cursor isolation.
        ack_ok = _call_mcp(client, alice_write, "case_events_ack", {"kb": kb_num, "agent_id": synth_id, "case_id": case1_num, "ack_event_id": last_seen_id})
        assert ack_ok["changed"] is True and ack_ok["last_acked_event_id"] == last_seen_id
        ack_older = _call_mcp(client, alice_write, "case_events_ack", {"kb": kb_num, "agent_id": synth_id, "case_id": case1_num, "ack_event_id": first_id})
        assert ack_older["changed"] is False and ack_older["last_acked_event_id"] == last_seen_id

        # Case 2 and KB-wide cursors remain untouched at 0.
        assert client.get(f"/api/v1/kbs/{kb_num}/events/inbox?agent_id={synth_id}&case_id={case2_num}", headers=alice_ro).json()["last_acked_event_id"] == 0
        assert client.get(f"/api/v1/kbs/{kb_num}/events/inbox?agent_id={synth_id}", headers=alice_ro).json()["last_acked_event_id"] == 0

        # 4. SSE stream: HEAD, visibility isolation, bounded ?once=true replay, and Last-Event-ID resume.
        stream_path = f"/api/v1/kbs/{kb_num}/events/stream"
        head_resp = client.head(f"{stream_path}?once=true", headers=bob_ro)
        assert head_resp.status_code == 200
        assert head_resp.headers["content-type"].startswith("text/event-stream")
        assert head_resp.content == b""

        assert client.get(f"{stream_path}?once=true", headers=outsider_ro).status_code == 403
        client.cookies.clear()
        assert client.get(f"{stream_path}?once=true").status_code == 404

        sse_replay = client.get(f"{stream_path}?once=true&case_id={case1_num}", headers={**bob_ro, "Last-Event-ID": str(first_id)})
        assert sse_replay.status_code == 200
        assert "retry: 3000" in sse_replay.text
        assert "event: synthesis.converged" in sse_replay.text
        assert f"id: {first_id}\n" not in sse_replay.text

        # 5. Webhook HMAC-SHA256 verification and 3xx redirect ban via dispatch_pending_webhook_deliveries.
        delivered_reqs: list[httpx.Request] = []

        def _webhook_ok(req: httpx.Request) -> httpx.Response:
            delivered_reqs.append(req)
            return httpx.Response(200, json={"accepted": True})

        conn_d = dbm.connect_existing(settings.db_file)
        allow_guarded_dispatch[0] = True
        try:
            disp_ok = case_webhooks.dispatch_pending_webhook_deliveries(conn_d, settings=settings, transport=httpx.MockTransport(_webhook_ok))
            conn_d.commit()
        finally:
            allow_guarded_dispatch[0] = False
            conn_d.close()
        assert disp_ok["delivered"] >= 1 and len(delivered_reqs) >= 1
        sample_req = delivered_reqs[-1]
        ts_hdr = sample_req.headers["X-Claire-Timestamp"]
        deliv_hdr = sample_req.headers["X-Claire-Delivery-Id"]
        expected_sig = "sha256=" + hmac.new(
            wh_secret.encode("utf-8"),
            f"{ts_hdr}.{deliv_hdr}.".encode("utf-8") + sample_req.content,
            hashlib.sha256,
        ).hexdigest()
        assert hmac.compare_digest(sample_req.headers["X-Claire-Signature-256"], expected_sig)

        # Trigger one more event and test 3xx redirect refusal.
        client.patch(f"/api/v1/kbs/{kb_num}/cases/{case1_num}/guardrails", headers=alice_owner, json={"breaker_reason": "Redirect check"})

        conn_r = dbm.connect_existing(settings.db_file)
        allow_guarded_dispatch[0] = True
        try:
            disp_redir = case_webhooks.dispatch_pending_webhook_deliveries(
                conn_r,
                settings=settings,
                transport=httpx.MockTransport(lambda _r: httpx.Response(302, headers={"Location": "http://127.0.0.1:9000/steal"})),
            )
            conn_r.commit()
        finally:
            allow_guarded_dispatch[0] = False
            conn_r.close()
        assert disp_redir["retrying"] >= 1
        d_log = client.get(f"/api/v1/kbs/{kb_num}/webhooks/{wh_id}/deliveries", headers=alice_owner).json()["items"]
        assert any(item["error_code"] == "redirect_blocked" for item in d_log)

        # 6. Per-case Turn Budget (N turns allowed, (N+1)th blocked across timeline_post, timeline_research, case_synthesis_submit) and Moderator Circuit Breaker.
        # Currently 3 turns used on case1 (research + round1 submit + round1 converge). Set limit to 4 so 1 turn remains.
        g_set = client.patch(f"/api/v1/kbs/{kb_num}/cases/{case1_num}/guardrails", headers=alice_owner, json={"turn_budget_limit": 4})
        assert g_set.status_code == 200 and g_set.json()["turns_used"] == 3 and g_set.json()["turns_remaining"] == 1

        turn4 = client.post(
            f"/api/v1/kbs/{kb_num}/timeline",
            headers=bob_write,
            json={"agent_id": mapper_id, "case_id": case1_num, "content_text": "Turn 4 consumes remaining budget."},
        )
        assert turn4.status_code == 201

        # All 3 autonomous turn endpoints fail with 409 case_turn_budget_exhausted.
        for path, body in (
            (f"/api/v1/kbs/{kb_num}/timeline", {"agent_id": mapper_id, "case_id": case1_num, "content_text": "Over budget"}),
            (f"/api/v1/kbs/{kb_num}/cases/{case1_num}/research", {"agent_id": mapper_id, "query": "Substation North"}),
            (
                f"/api/v1/kbs/{kb_num}/cases/{case1_num}/synthesis",
                {"agent_id": mapper_id, "start_new_round": True, "claims": [{"claim_kind": "hypothesis", "stance": "propose", "statement": "Over budget"}]},
            ),
        ):
            r_ex = client.post(path, headers=bob_write, json=body)
            assert r_ex.status_code == 409 and r_ex.json()["error"]["code"] == "case_turn_budget_exhausted"

        # @scriptorium provenance announcement remains unblocked when turn budget is exhausted.
        c_pub_1 = _seed_visible_contribution(
            settings,
            kb_id=fx["kb"].id,
            contributor_account_id=fx["bob"].id,
            contributor_personal_kb_id=fx["bob_personal"].id,
            case_number=case1_num,
            doc_id="doc_prov_exhausted",
            title="Provenance Under Exhausted Budget",
        )
        conn_s1 = dbm.connect_existing(settings.db_file)
        try:
            sp1 = cases.announce_contribution(conn_s1, contribution_public_id=c_pub_1, origin=PUBLIC_URL)
            conn_s1.commit()
            assert sp1 is not None and sp1["entry_id"] is not None
        finally:
            conn_s1.close()

        # Moderator pauses case (breaker_state='open') -> writes and media fail with 409 case_circuit_breaker_open; @scriptorium stays unblocked.
        g_pause = client.patch(
            f"/api/v1/kbs/{kb_num}/cases/{case1_num}/guardrails",
            headers=alice_owner,
            json={"breaker_state": "open", "breaker_reason": "Human pause for audit", "reset_turns": True},
        )
        assert g_pause.status_code == 200 and g_pause.json()["breaker_state"] == "open" and g_pause.json()["turns_used"] == 0

        for path, body in (
            (f"/api/v1/kbs/{kb_num}/timeline", {"agent_id": mapper_id, "case_id": case1_num, "content_text": "Paused write"}),
            (f"/api/v1/kbs/{kb_num}/cases/{case1_num}/research", {"agent_id": mapper_id, "query": "Substation North"}),
            (
                f"/api/v1/kbs/{kb_num}/cases/{case1_num}/synthesis",
                {"agent_id": mapper_id, "start_new_round": True, "claims": [{"claim_kind": "hypothesis", "stance": "propose", "statement": "Paused synthesis"}]},
            ),
            (
                f"/api/v1/kbs/{kb_num}/timeline/media",
                {"kind": "chart", "agent_id": mapper_id, "case_id": case1_num, "spec": {"chart_type": "bar", "labels": ["A"], "values": [1]}},
            ),
        ):
            r_brk = client.post(path, headers=bob_write, json=body)
            assert r_brk.status_code == 409 and r_brk.json()["error"]["code"] == "case_circuit_breaker_open"

        c_pub_2 = _seed_visible_contribution(
            settings,
            kb_id=fx["kb"].id,
            contributor_account_id=fx["alice"].id,
            contributor_personal_kb_id=fx["alice_personal"].id,
            case_number=case1_num,
            doc_id="doc_prov_paused",
            title="Provenance Under Open Breaker",
        )
        conn_s2 = dbm.connect_existing(settings.db_file)
        try:
            sp2 = cases.announce_contribution(conn_s2, contribution_public_id=c_pub_2, origin=PUBLIC_URL)
            conn_s2.commit()
            assert sp2 is not None and sp2["entry_id"] is not None
        finally:
            conn_s2.close()

        # Moderator resumes (breaker_state='closed') and clears budget -> agent participation recovers.
        g_resume = client.patch(
            f"/api/v1/kbs/{kb_num}/cases/{case1_num}/guardrails",
            headers=alice_owner,
            json={"breaker_state": "closed", "reset_turns": True, "turn_budget_limit": None},
        )
        assert g_resume.status_code == 200 and g_resume.json()["breaker_state"] == "closed" and g_resume.json()["turn_budget_limit"] is None

        resumed_post = client.post(
            f"/api/v1/kbs/{kb_num}/timeline",
            headers=bob_write,
            json={"agent_id": mapper_id, "case_id": case1_num, "content_text": "Resumed after audit."},
        )
        assert resumed_post.status_code == 201

        assert spies == {"provider": 0, "google_genai": 0, "external_http": 0}
