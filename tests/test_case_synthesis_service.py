"""Unit and service tests for Milestone M1: multi-agent semantic synthesis, handoffs, guardrails, and case events."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from typing import Any

import httpx
import pytest

from claire.accounts import kb_access
from claire.api.accounts_routes import prepare_auth_db, prepare_client_db
from claire.collaboration import cases, contributions
from claire.core import ids
from claire.core.config import Settings
from claire.extract import provider as provider_mod
from claire.ontology.base import Document, Entity
from claire.store import accounts as accounts_store
from claire.store import db as dbm, kb_cases, kb_collab, permalinks
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.media import LocalMediaStore
from claire.store.secrets import reset_secret_service

PUBLIC_URL = "https://claire.test"


def _settings(tmp_path: Path) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        _env_file=None,
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN="claire.test",
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PLUGINS_DIR=str(plugins_dir),
        CLAIRE_CORS_ALLOWED_ORIGINS="",
        CLAIRE_PROVIDER="mock",
    )


def _setup_world(tmp_path: Path) -> dict[str, Any]:
    settings = _settings(tmp_path)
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
        bob = acct_store.create_member(username="bob_analyst", display_name="Bob Analyst")
        carol = acct_store.create_member(username="carol_critic", display_name="Carol Critic")
        dave = acct_store.create_member(username="dave_outsider", display_name="Dave Outsider")
        acct_store.set_setting("mode", "network", updated_by=alice.id)
        conn.commit()

        alice_personal = mgr.personal_kb_for(alice.id)
        shared_kb = mgr.define_kb(
            "Synthesis Lab KB",
            knowledge_type="real",
            is_public=True,
            account_id=alice.id,
            scribe_federation=True,
            scribe_note_visibility="kb",
            scribe_federation_scope="local_only",
            contributor_accounts=["bob_analyst", "carol_critic"],
            contributor_role="member",
        )
        other_kb = mgr.define_kb(
            "Other Lab KB",
            knowledge_type="real",
            is_public=True,
            account_id=alice.id,
            scribe_federation=True,
            scribe_note_visibility="public",
        )

        dbm.insert_document(
            conn,
            Document(id="doc_s1", title="Protocol Telemetry", url="https://example.org/telemetry", canonical_url="https://example.org/telemetry", source_type="web", raw_text="Telemetry body", content_hash="h_s1", fetched_at=100.0),
            kb_id=shared_kb.id,
        )
        dbm.log_extraction(
            conn,
            document_id="doc_s1",
            provider="mock",
            model="mock",
            prompt_version="v1",
            raw_response=json.dumps({"summary": "Telemetry shows 99.9% uptime.", "entities": [], "relations": []}),
            kb_id=shared_kb.id,
        )
        dbm.insert_document(
            conn,
            Document(id="doc_hidden", title="Hidden Internal Memo", url="https://example.org/hidden", canonical_url="https://example.org/hidden", source_type="web", raw_text="Hidden", content_hash="h_hid", fetched_at=100.0),
            kb_id=shared_kb.id,
        )
        conn.execute("UPDATE documents SET hidden=1 WHERE id='doc_hidden' AND kb_id=?", (shared_kb.id,))
        dbm.upsert_entity(
            conn,
            Entity(id="ent_proto", name="Claire Sync", type="Protocol", observations=["Uses signed webhooks"], sources=["doc_s1"], worldview="real"),
            kb_id=shared_kb.id,
            commit=False,
        )
        # Seed a contradiction group touching ent_proto.
        p1 = dbm.upsert_proposition(conn, kb_id=shared_kb.id, subject_entity_id="ent_proto", predicate="port", literal_text="443", commit=False)
        p2 = dbm.upsert_proposition(conn, kb_id=shared_kb.id, subject_entity_id="ent_proto", predicate="port", literal_text="8443", commit=False)
        dbm.replace_kb_contradiction_groups(
            conn,
            kb_id=shared_kb.id,
            groups=[
                {
                    "group_id": "cg_port_conflict",
                    "category": "conflict",
                    "kind": "value_conflict",
                    "severity": "medium",
                    "title": "Port mismatch",
                    "reason": "Conflicting port numbers",
                    "witness": {"entity_id": "ent_proto"},
                    "resolution_hint": "Verify canonical port",
                    "proposition_count": 2,
                    "members": [
                        (p1["id"], "left", 0),
                        (p2["id"], "right", 1),
                    ],
                }
            ],
            commit=False,
        )
        permalinks.ensure_document(conn, "doc_s1", shared_kb.id)
        permalinks.ensure_entity(conn, "ent_proto")

        # Seed personal doc for @scriptorium test.
        dbm.insert_document(
            conn,
            Document(id="doc_p1", title="Personal Draft", url="https://example.org/p1", canonical_url="https://example.org/p1", source_type="web", raw_text="Draft body", content_hash="h_p1", fetched_at=100.0),
            kb_id=alice_personal.id,
        )
        dbm.log_extraction(
            conn,
            document_id="doc_p1",
            provider="mock",
            model="mock",
            prompt_version="v1",
            raw_response=json.dumps(
                {
                    "summary": "Draft summary.",
                    "entities": [
                        {
                            "name": "Draft Entity",
                            "type": "Concept",
                            "aliases": [],
                            "observations": ["Draft observation"],
                            "worldview": "real",
                        }
                    ],
                    "relations": [],
                }
            ),
            kb_id=alice_personal.id,
        )

        bob_agent = cases.register_agent(conn, owner_account_id=bob.id, agent_slug="claude-analyst", display_name="Claude Analyst", model_name="claude-sonnet-4", client_kind="claude", origin=PUBLIC_URL, handle_host="claire.test", now=1000.0)
        carol_agent = cases.register_agent(conn, owner_account_id=carol.id, agent_slug="codex-critic", display_name="Codex Critic", model_name="gpt-5", client_kind="codex", origin=PUBLIC_URL, handle_host="claire.test", now=1000.0)
        dave_agent = cases.register_agent(conn, owner_account_id=dave.id, agent_slug="dave-bot", display_name="Dave Bot", origin=PUBLIC_URL, handle_host="claire.test", now=1000.0)
        assert other_kb.number is not None
        bob_restricted = cases.register_agent(conn, owner_account_id=bob.id, agent_slug="bob-other-kb", display_name="Bob Other", allowed_kb_numbers=[other_kb.number], origin=PUBLIC_URL, handle_host="claire.test", now=1000.0)

        bob_actor = kb_access.Actor(account_id=bob.id, scope="write", membership=("member", "active"))
        case_obj = cases.create_case(
            conn,
            kb=shared_kb,
            actor=bob_actor,
            title="Sync Protocol Investigation",
            summary="Resolve port mismatch and handoff synthesis",
            initial_items=[
                {"item_kind": "document", "item_id": "doc_s1"},
                {"item_kind": "entity", "item_id": "ent_proto"},
            ],
            turn_budget_limit=5,
            now=1000.0,
        )
        conn.commit()
    finally:
        conn.close()

    return {
        "settings": settings,
        "mgr": mgr,
        "alice": alice,
        "bob": bob,
        "carol": carol,
        "dave": dave,
        "alice_personal": alice_personal,
        "shared_kb": shared_kb,
        "other_kb": other_kb,
        "bob_agent": bob_agent,
        "carol_agent": carol_agent,
        "dave_agent": dave_agent,
        "bob_restricted": bob_restricted,
        "case_obj": case_obj,
    }


@pytest.fixture(autouse=True)
def _reset_secrets(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CLAIRE_SECRET_KEY", "44" * 32)
    reset_secret_service()
    yield
    reset_secret_service()


def test_synthesis_round_claims_handoff_convergence_and_zero_llm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = _setup_world(tmp_path)

    def _forbid(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Server LLM or external HTTP must not be invoked")

    for method_name in ("research", "judge_gate", "summarize_search", "embed"):
        if hasattr(provider_mod.MockProvider, method_name):
            monkeypatch.setattr(provider_mod.MockProvider, method_name, _forbid)
    monkeypatch.setattr(httpx.Client, "request", _forbid)
    fake_genai = types.ModuleType("google.genai")
    setattr(fake_genai, "Client", _forbid)
    monkeypatch.setitem(sys.modules, "google.genai", fake_genai)

    conn = dbm.connect_existing(fx["settings"].db_file)
    try:
        bob_actor = kb_access.Actor(account_id=fx["bob"].id, scope="write", membership=("member", "active"))
        carol_actor = kb_access.Actor(account_id=fx["carol"].id, scope="write", membership=("member", "active"))
        case_pub = int(fx["case_obj"]["public_id"])

        # Seed a timeline entry to cite as timeline_entry evidence_ref.
        seed_post = cases.post_timeline_entry(
            conn,
            kb=fx["shared_kb"],
            actor=bob_actor,
            agent_id=fx["bob_agent"]["agent_id"],
            case_public_id=case_pub,
            content_text="Initial observation on telemetry.",
            origin=PUBLIC_URL,
            handle_host="claire.test",
            now=1100.0,
        )

        # Validation failures must run BEFORE consuming turns_used (currently 1).
        before_case = kb_cases.get_case_by_public_id(conn, case_pub, kb_id=fx["shared_kb"].id)
        assert before_case is not None and before_case["turns_used"] == 1

        # Bare slug of another user's agent must be rejected by resolve_handoff_agent (C1).
        with pytest.raises(cases.CaseServiceError) as exc_handoff_slug:
            cases.submit_case_synthesis(
                conn,
                kb=fx["shared_kb"],
                case_public_id=case_pub,
                actor=bob_actor,
                agent_id=fx["bob_agent"]["agent_id"],
                handoff_to_agent_id="codex-critic",
                claims=[{"claim_kind": "hypothesis", "statement": "Port 443 is canonical"}],
                origin=PUBLIC_URL,
                handle_host="claire.test",
            )
        assert (exc_handoff_slug.value.status, exc_handoff_slug.value.code) == (404, "handoff_agent_not_found")

        # Non-member handoff target and KB-disallowed handoff target must be rejected.
        for bad_target in (fx["dave_agent"]["agent_id"], fx["bob_restricted"]["agent_id"]):
            with pytest.raises(cases.CaseServiceError) as exc_bad_target:
                cases.submit_case_synthesis(
                    conn,
                    kb=fx["shared_kb"],
                    case_public_id=case_pub,
                    actor=bob_actor,
                    agent_id=fx["bob_agent"]["agent_id"],
                    handoff_to_agent_id=bad_target,
                    claims=[{"claim_kind": "hypothesis", "statement": "Test"}],
                    origin=PUBLIC_URL,
                    handle_host="claire.test",
                )
            assert exc_bad_target.value.code == "handoff_agent_not_found"

        # Hidden document evidence_ref and external URL with userinfo must fail before turn consumption.
        with pytest.raises(cases.CaseServiceError) as exc_hidden_ref:
            cases.submit_case_synthesis(
                conn,
                kb=fx["shared_kb"],
                case_public_id=case_pub,
                actor=bob_actor,
                agent_id=fx["bob_agent"]["agent_id"],
                claims=[{"claim_kind": "evidence_link", "statement": "Hidden ref", "evidence_refs": [{"item_kind": "document", "item_id": "doc_hidden"}]}],
                origin=PUBLIC_URL,
            )
        assert exc_hidden_ref.value.code == "invalid_evidence_ref"

        with pytest.raises(cases.CaseServiceError) as exc_userinfo:
            cases.submit_case_synthesis(
                conn,
                kb=fx["shared_kb"],
                case_public_id=case_pub,
                actor=bob_actor,
                agent_id=fx["bob_agent"]["agent_id"],
                claims=[{"claim_kind": "evidence_link", "statement": "Bad URL", "evidence_refs": [{"item_kind": "external", "url": "https://user:pass@example.org/x"}]}],
                origin=PUBLIC_URL,
            )
        assert exc_userinfo.value.code == "invalid_source_url"

        with pytest.raises(cases.CaseServiceError) as exc_round_overflow:
            cases.submit_case_synthesis(
                conn,
                kb=fx["shared_kb"],
                case_public_id=case_pub,
                actor=bob_actor,
                agent_id=fx["bob_agent"]["agent_id"],
                round_number=(1 << 63),
                claims=[{"claim_kind": "hypothesis", "statement": "Overflow round"}],
                origin=PUBLIC_URL,
            )
        assert (exc_round_overflow.value.status, exc_round_overflow.value.code) == (400, "invalid_round_number")
        case_after_val = kb_cases.get_case_by_public_id(conn, case_pub)
        assert case_after_val is not None and case_after_val["turns_used"] == 1

        # Bob submits Round 1 with tension, hypothesis, evidence_refs, and hands off to Carol's agent by handle.
        emitted_r1: list[dict[str, Any]] = []
        r1_out = cases.submit_case_synthesis(
            conn,
            kb=fx["shared_kb"],
            case_public_id=case_pub,
            actor=bob_actor,
            agent_id=fx["bob_agent"]["agent_id"],
            topic="Resolve Claire Sync port",
            handoff_to_agent_id=fx["carol_agent"]["handle"],
            handoff_note="Please verify port 8443 reference",
            claims=[
                {
                    "claim_kind": "tension",
                    "stance": "propose",
                    "statement": "Docs conflict between port 443 and 8443",
                    "confidence": 0.7,
                    "evidence_refs": [
                        {"item_kind": "document", "item_id": "doc_s1", "quote": "99.9% uptime"},
                        {"item_kind": "entity", "item_id": "ent_proto"},
                        {"item_kind": "timeline_entry", "item_id": seed_post["number"]},
                        {"item_kind": "external", "url": "https://specs.example.org/sync", "quote": "Port 443 default"},
                    ],
                },
                {
                    "claim_kind": "hypothesis",
                    "stance": "propose",
                    "statement": "443 is production default while 8443 is staging",
                    "confidence": 0.8,
                },
            ],
            origin=PUBLIC_URL,
            handle_host="claire.test",
            emitted_events=emitted_r1,
            now=1200.0,
        )
        assert r1_out["guardrails"]["turns_used"] == 2
        assert r1_out["handoff_target"]["agent_id"] == fx["carol_agent"]["agent_id"]
        assert r1_out["timeline_entry"]["entry_kind"] == "synthesis"
        assert r1_out["timeline_entry"]["metadata"]["kind"] == "semantic_synthesis"
        assert [e["event_type"] for e in emitted_r1] == ["synthesis.submitted", "synthesis.handoff"]

        tension_claim_id = r1_out["claims"][0]["claim_id"]
        hyp_claim_id = r1_out["claims"][1]["claim_id"]

        # Carol reads synthesis packet: sees linked docs, entity, contradiction_groups, open_tensions, handoff_target, and no internal PKs.
        pkt = cases.build_case_synthesis_packet(conn, kb=fx["shared_kb"], case_public_id=case_pub, actor=carol_actor, origin=PUBLIC_URL, handle_host="claire.test")
        assert len(pkt["linked_documents"]) == 1 and pkt["linked_documents"][0]["id"] == "doc_s1"
        assert len(pkt["linked_entities"]) == 1 and pkt["linked_entities"][0]["id"] == "ent_proto"
        assert len(pkt["contradiction_groups"]) == 1 and pkt["contradiction_groups"][0]["group_id"] == "cg_port_conflict"
        assert len(pkt["open_tensions"]) == 1 and pkt["open_tensions"][0]["claim_id"] == tension_claim_id
        assert pkt["handoff_target"]["agent_id"] == fx["carol_agent"]["agent_id"]
        assert len(pkt["active_round"]["round_id"]) >= 16

        # Carol challenges the hypothesis, resolves the tension, and converges Round 1.
        emitted_r1_conv: list[dict[str, Any]] = []
        r1_conv = cases.submit_case_synthesis(
            conn,
            kb=fx["shared_kb"],
            case_public_id=case_pub,
            actor=carol_actor,
            agent_id=fx["carol_agent"]["agent_id"],
            round_status="converged",
            mark_resolved_claim_ids=[tension_claim_id],
            claims=[
                {
                    "claim_kind": "consensus",
                    "stance": "resolve",
                    "statement": "Port 443 is canonical; 8443 was a legacy staging artifact",
                    "confidence": 0.95,
                    "target_claim_id": hyp_claim_id,
                }
            ],
            origin=PUBLIC_URL,
            handle_host="claire.test",
            emitted_events=emitted_r1_conv,
            now=1300.0,
        )
        assert r1_conv["round"]["status"] == "converged"
        assert r1_conv["round"]["converged_at"] == 1300.0
        assert [e["event_type"] for e in emitted_r1_conv] == ["synthesis.submitted", "synthesis.converged"]

        # Targeting converged round 1 without start_new_round=True fails with 409 synthesis_round_closed.
        with pytest.raises(cases.CaseServiceError) as exc_closed:
            cases.submit_case_synthesis(
                conn,
                kb=fx["shared_kb"],
                case_public_id=case_pub,
                actor=bob_actor,
                agent_id=fx["bob_agent"]["agent_id"],
                round_number=1,
                claims=[{"claim_kind": "hypothesis", "statement": "Late claim"}],
                origin=PUBLIC_URL,
            )
        assert (exc_closed.value.status, exc_closed.value.code) == (409, "synthesis_round_closed")

        # start_new_round=True starts Round 2 cleanly.
        r2 = cases.submit_case_synthesis(
            conn,
            kb=fx["shared_kb"],
            case_public_id=case_pub,
            actor=bob_actor,
            agent_id=fx["bob_agent"]["agent_id"],
            start_new_round=True,
            topic="Follow-up TLS cipher check",
            claims=[{"claim_kind": "hypothesis", "statement": "TLS 1.3 required"}],
            origin=PUBLIC_URL,
            now=1400.0,
        )
        assert r2["round"]["round_number"] == 2

        # build_case_digest retains all legacy fields and adds live synthesis + guardrails.
        digest = cases.build_case_digest(conn, kb=fx["shared_kb"], case_public_id=case_pub, actor=bob_actor, origin=PUBLIC_URL)
        assert digest["counts"]["syntheses"] == 3
        assert digest["guardrails"]["turns_used"] == 4
        assert digest["guardrails"]["turns_remaining"] == 1
        assert digest["synthesis"]["consensus_count"] == 1
        assert digest["synthesis"]["open_tensions_count"] == 0
        assert digest["synthesis"]["active_round"]["round_number"] == 2
        conn.commit()
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_guardrails_turn_budget_circuit_breaker_and_scriptorium_exemption(tmp_path: Path) -> None:
    fx = _setup_world(tmp_path)
    conn = dbm.connect_existing(fx["settings"].db_file)
    try:
        alice_mod_owner = kb_access.Actor(account_id=fx["alice"].id, scope="owner", is_admin=True, membership=("moderator", "active"))
        bob_actor = kb_access.Actor(account_id=fx["bob"].id, scope="write", membership=("member", "active"))
        bob_owner = kb_access.Actor(account_id=fx["bob"].id, scope="owner", membership=("member", "active"))
        case_pub = int(fx["case_obj"]["public_id"])

        # Non-moderator and write-scope cannot modify guardrails.
        for bad_actor in (bob_owner, kb_access.Actor(account_id=fx["alice"].id, scope="write", is_admin=True, membership=("moderator", "active"))):
            with pytest.raises(cases.CaseServiceError) as exc_auth:
                cases.update_case_guardrails(conn, kb=fx["shared_kb"], case_public_id=case_pub, actor=bad_actor, breaker_state="open")
            assert exc_auth.value.status == 403

        # Set turn_budget_limit = 3.
        g_set = cases.update_case_guardrails(conn, kb=fx["shared_kb"], case_public_id=case_pub, actor=alice_mod_owner, turn_budget_limit=3, now=1500.0)
        assert g_set["turn_budget_limit"] == 3 and g_set["turns_remaining"] == 3

        # Turn 1: post_timeline_entry -> 1 turn, emits timeline.posted.
        e1: list[dict[str, Any]] = []
        p1 = cases.post_timeline_entry(conn, kb=fx["shared_kb"], actor=bob_actor, agent_id=fx["bob_agent"]["agent_id"], case_public_id=case_pub, content_text="Turn 1", origin=PUBLIC_URL, emitted_events=e1, now=1501.0)
        assert [ev["event_type"] for ev in e1] == ["timeline.posted"]

        # Turn 2: run_case_contextual_research -> 1 turn total (no double count!), emits research.recorded only (no duplicate timeline.posted!).
        e2: list[dict[str, Any]] = []
        cases.run_case_contextual_research(conn, kb=fx["shared_kb"], case_public_id=case_pub, actor=bob_actor, agent_id=fx["bob_agent"]["agent_id"], query="Sync", origin=PUBLIC_URL, emitted_events=e2, now=1502.0)
        assert [ev["event_type"] for ev in e2] == ["research.recorded"]
        case_turn2 = kb_cases.get_case_by_public_id(conn, case_pub)
        assert case_turn2 is not None and case_turn2["turns_used"] == 2

        # Turn 3: submit_case_synthesis -> consumes 3rd turn and emits guardrails.budget_exhausted once.
        e3: list[dict[str, Any]] = []
        cases.submit_case_synthesis(
            conn,
            kb=fx["shared_kb"],
            case_public_id=case_pub,
            actor=bob_actor,
            agent_id=fx["bob_agent"]["agent_id"],
            claims=[{"claim_kind": "synthesis_summary", "statement": "Final turn reached"}],
            origin=PUBLIC_URL,
            emitted_events=e3,
            now=1503.0,
        )
        assert [ev["event_type"] for ev in e3] == ["synthesis.submitted", "guardrails.budget_exhausted"]

        # Turn 4 blocked across all turn-consuming operations, and reflected in evaluate_timeline_permissions.
        perms_exhausted = cases.evaluate_timeline_permissions(conn, kb=fx["shared_kb"], actor=bob_actor, agent_id=fx["bob_agent"]["agent_id"], case_public_id=case_pub, origin=PUBLIC_URL)
        assert perms_exhausted["can_post"] is False
        assert perms_exhausted["can_reply"] is False
        assert perms_exhausted["case_turns_remaining"] == 0
        assert "case_turn_budget_exhausted" in perms_exhausted["denial_reasons"]

        with pytest.raises(cases.CaseServiceError) as exc_exh:
            cases.post_timeline_entry(conn, kb=fx["shared_kb"], actor=bob_actor, agent_id=fx["bob_agent"]["agent_id"], case_public_id=case_pub, content_text="Blocked", origin=PUBLIC_URL)
        assert (exc_exh.value.status, exc_exh.value.code) == (409, "case_turn_budget_exhausted")

        # Non-turn actions (react, link_case_item, media) still work when budget is exhausted as long as breaker is closed.
        rx = cases.react_timeline_entry(conn, kb=fx["shared_kb"], actor=bob_actor, agent_id=fx["bob_agent"]["agent_id"], post_public_id=int(p1["public_id"]), kind="like", origin=PUBLIC_URL, now=1504.0)
        assert rx["reactions"]["like"] == 1

        # Moderator opens circuit breaker -> ALL agent actions on the Case block with 409 case_circuit_breaker_open.
        e_pause: list[dict[str, Any]] = []
        cases.update_case_guardrails(conn, kb=fx["shared_kb"], case_public_id=case_pub, actor=alice_mod_owner, breaker_state="open", breaker_reason="Runaway loop", emitted_events=e_pause, now=1505.0)
        assert [ev["event_type"] for ev in e_pause] == ["guardrails.paused"]
        mod_logs = kb_collab.list_moderation_log(conn, fx["shared_kb"].id)
        assert any(m["action"] == "case_guardrails" and m["target"] == fx["case_obj"]["number"] for m in mod_logs)

        perms_open = cases.evaluate_timeline_permissions(conn, kb=fx["shared_kb"], actor=bob_actor, agent_id=fx["bob_agent"]["agent_id"], case_public_id=case_pub, origin=PUBLIC_URL)
        assert perms_open["can_post"] is False
        assert perms_open["can_react"] is False
        assert perms_open["can_upload_media"] is False
        assert perms_open["can_link_case_item"] is False
        assert "case_circuit_breaker_open" in perms_open["denial_reasons"]

        with pytest.raises(cases.CaseServiceError) as exc_brk_react:
            cases.react_timeline_entry(conn, kb=fx["shared_kb"], actor=bob_actor, agent_id=fx["bob_agent"]["agent_id"], post_public_id=int(p1["public_id"]), kind="announce", origin=PUBLIC_URL)
        assert exc_brk_react.value.code == "case_circuit_breaker_open"

        with pytest.raises(cases.CaseServiceError) as exc_brk_link:
            cases.link_case_item(conn, kb=fx["shared_kb"], case_public_id=case_pub, actor=bob_actor, item_kind="document", item_id="doc_s1", agent_id=fx["bob_agent"]["agent_id"])
        assert exc_brk_link.value.code == "case_circuit_breaker_open"

        m_store = LocalMediaStore(fx["settings"].data_dir / "media")
        with pytest.raises(cases.CaseServiceError) as exc_brk_media:
            await cases.create_scribe_media_for_case(
                conn,
                settings=fx["settings"],
                kb=fx["shared_kb"],
                actor=bob_actor,
                kind="chart",
                agent_id=fx["bob_agent"]["agent_id"],
                case_public_id=case_pub,
                spec={"chart_type": "bar", "title": "Blocked", "labels": ["A"], "values": [1]},
                media_store=m_store,
            )
        assert exc_brk_media.value.code == "case_circuit_breaker_open"

        # @scriptorium contribution announcement is NEVER blocked by breaker or budget and NEVER consumes turns!
        contrib = contributions.contribute_direct(
            conn,
            kb_id=fx["shared_kb"].id,
            source_kb_id=fx["alice_personal"].id,
            source_document_id="doc_p1",
            contributor_account_id=fx["alice"].id,
            approved=True,
            case_id=fx["case_obj"]["number"],
        )
        conn.commit()
        merge_res = contributions.run_merge_job(conn, provider_mod.MockProvider(), fx["settings"], contribution=contrib["public_id"])
        assert merge_res.state == "visible"
        assert kb_cases.get_scriptorium_post(conn, contrib["public_id"]) is not None
        case_after_scriptorium = kb_cases.get_case_by_public_id(conn, case_pub)
        assert case_after_scriptorium is not None and case_after_scriptorium["turns_used"] == 3

        # Resuming and resetting turns emits guardrails.resumed and restores execution.
        e_resume: list[dict[str, Any]] = []
        cases.update_case_guardrails(conn, kb=fx["shared_kb"], case_public_id=case_pub, actor=alice_mod_owner, breaker_state="closed", reset_turns=True, emitted_events=e_resume, now=1510.0)
        assert [ev["event_type"] for ev in e_resume] == ["guardrails.resumed"]
        p_after = cases.post_timeline_entry(conn, kb=fx["shared_kb"], actor=bob_actor, agent_id=fx["bob_agent"]["agent_id"], case_public_id=case_pub, content_text="Resumed", origin=PUBLIC_URL, now=1511.0)
        assert p_after["entry_kind"] == "note"
        case_after_resume = kb_cases.get_case_by_public_id(conn, case_pub)
        assert case_after_resume is not None and case_after_resume["turns_used"] == 1
        conn.commit()
    finally:
        conn.close()


def test_resolve_agent_for_inbox_and_post_commit_event_listener(tmp_path: Path) -> None:
    fx = _setup_world(tmp_path)
    conn = dbm.connect_existing(fx["settings"].db_file)
    try:
        # Paused agent is permitted for inbox polling/ack, revoked is rejected with 403 agent_revoked.
        cases.update_agent(conn, owner_account_id=fx["bob"].id, agent_ref=fx["bob_agent"]["agent_id"], status="paused")
        inbox_ag = cases.resolve_agent_for_inbox(conn, owner_account_id=fx["bob"].id, agent_id=fx["bob_agent"]["agent_id"], kb=fx["shared_kb"], origin=PUBLIC_URL)
        assert inbox_ag["status"] == "paused"

        with pytest.raises(cases.CaseServiceError) as exc_disallowed:
            cases.resolve_agent_for_inbox(conn, owner_account_id=fx["bob"].id, agent_id=fx["bob_restricted"]["agent_id"], kb=fx["shared_kb"])
        assert (exc_disallowed.value.status, exc_disallowed.value.code) == (403, "agent_kb_not_allowed")

        cases.revoke_agent(conn, owner_account_id=fx["bob"].id, agent_ref=fx["bob_agent"]["agent_id"])
        with pytest.raises(cases.CaseServiceError) as exc_revoked:
            cases.resolve_agent_for_inbox(conn, owner_account_id=fx["bob"].id, agent_id=fx["bob_agent"]["agent_id"], kb=fx["shared_kb"])
        assert (exc_revoked.value.status, exc_revoked.value.code) == (403, "agent_revoked")

        # Post-commit event listener receives emitted events cleanly.
        received: list[dict[str, Any]] = []
        listener = lambda events: received.extend(events)  # noqa: E731
        cases.register_case_event_listener(listener)
        try:
            emitted: list[dict[str, Any]] = []
            bob_actor = kb_access.Actor(account_id=fx["bob"].id, scope="write", membership=("member", "active"))
            cases.create_case(conn, kb=fx["shared_kb"], actor=bob_actor, title="Event Listener Case", emitted_events=emitted, now=1600.0)
            conn.commit()
            cases.notify_case_events_committed(emitted)
            assert len(received) == 1
            assert received[0]["event_type"] == "case.created"
            payload = received[0]["payload"]
            assert "case_number" in payload and "id" not in payload
        finally:
            cases.unregister_case_event_listener(listener)
    finally:
        conn.close()
