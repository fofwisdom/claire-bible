"""Stage-2 black-box acceptance tests for Shared KB Cases, Multi-Agent Scribe Federation, @scriptorium announcements, and Agent Plugin bundles."""

from __future__ import annotations

import io
import json
import time
from pathlib import Path
from typing import Any

from PIL import Image
from starlette.testclient import TestClient

from claire.api.accounts_routes import prepare_auth_db, prepare_client_db
from claire.api.server import create_app
from claire.core import ids
from claire.core.config import Settings
from claire.store import accounts as accounts_store
from claire.store import db as dbm, kb_collab
from claire.store.knowledge_base import KnowledgeBaseManager
from scripts import build_agent_marketplace as marketplace_builder
from tests.auth_helpers import bearer_headers, ensure_test_account, issue_session_token
from tests.kb_paths import step_up_headers

PUBLIC_URL = "http://127.0.0.1:8765"
REPO_ROOT = Path(__file__).resolve().parent.parent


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


def _init_world(tmp_path: Path, accounts: list[tuple[int, str, str, int]]) -> tuple[Settings, TestClient]:
    settings = _make_settings(tmp_path)
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()
    prepare_auth_db(settings.data_dir)
    prepare_client_db(settings.db_file)

    conn = dbm.connect_existing(settings.db_file)
    try:
        acct_store = accounts_store.AccountStore(conn)
        acct_store.complete_setup(1, username="adminuser", display_name="Admin Operator")
        acct_store.set_setting("mode", "network", updated_by=1)
        conn.commit()
    finally:
        conn.close()

    mgr = KnowledgeBaseManager(settings)
    for aid, username, display_name, profile_public in accounts:
        ensure_test_account(
            settings,
            account_id=aid,
            username=username,
            display_name=display_name,
            profile_public=profile_public,
        )
        mgr.define_kb(f"{display_name} Personal", is_personal=True, is_public=False, account_id=aid)

    app = create_app(settings=settings)
    client = TestClient(app, base_url=PUBLIC_URL, follow_redirects=False)
    return settings, client


def _account_number(settings: Settings, account_id: int) -> str:
    conn = dbm.connect_existing(settings.db_file, readonly=True)
    try:
        acc = accounts_store.AccountStore(conn).get(account_id)
        return ids.format_public_id(acc.public_id)
    finally:
        conn.close()


def _mcp_call(client: TestClient, headers: dict[str, str], tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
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


def _seed_extracted_personal_doc(settings: Settings, account_id: int, *, doc_id: str, title: str, summary: str, entity_name: str) -> None:
    mgr = KnowledgeBaseManager(settings)
    personal = mgr.personal_kb_for(account_id)
    conn = dbm.connect_existing(settings.db_file)
    try:
        conn.execute(
            "INSERT INTO documents (id, kb_id, url, canonical_url, title, raw_text, content_hash, extraction_status, hidden) VALUES (?, ?, ?, ?, ?, ?, ?, 'extracted', 0)",
            (doc_id, personal.id, f"https://example.test/{doc_id}", f"https://example.test/{doc_id}", title, summary, f"hash_{doc_id}"),
        )
        conn.execute(
            "INSERT INTO extractions (kb_id, document_id, provider, model, prompt_version, raw_response, created_at) VALUES (?, ?, 'mock', 'mock-model', 'v1', ?, ?)",
            (
                personal.id,
                doc_id,
                json.dumps(
                    {
                        "schema_version": "agent-extract-v4",
                        "summary": summary,
                        "key_claims": [summary],
                        "entities": [{"name": entity_name, "type": "Organization", "aliases": [], "observations": [summary], "worldview": "real"}],
                        "relations": [],
                    }
                ),
                time.time(),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def test_acceptance_shared_kb_search_bulk_copy_step_up_and_c1_guards(tmp_path: Path) -> None:
    """Scenario 1: Search contributors, bulk-copy active members from another Shared KB, protect founder, enforce step-up, and reject invalid C1 inputs."""
    settings, client = _init_world(
        tmp_path,
        [
            (2, "alice", "Alice Founder", 1),
            (3, "bob", "Bob Private", 0),
            (4, "carol", "Carol Public", 1),
            (5, "dave", "Dave Pending", 1),
            (6, "erin", "Erin Suspended", 1),
        ],
    )
    with client:
        alice_write = bearer_headers(settings, scope="write", account_id=2)
        alice_owner = bearer_headers(settings, scope="owner", account_id=2)
        alice_step_up = step_up_headers(settings, account_id=2)
        stale_token = issue_session_token(settings, account_id=2, scope="owner", authenticated_ago=3600)
        alice_stale = {"Cookie": f"claire_session={stale_token}", "Origin": PUBLIC_URL}

        # Account search exposes substring matches on public profiles and exact username match on private profiles without leaking secrets.
        pub_search = client.get("/api/v1/accounts/search?q=carol", headers=alice_write)
        assert pub_search.status_code == 200, pub_search.text
        pub_items = pub_search.json()["items"]
        assert [item["username"] for item in pub_items] == ["carol"]
        assert "email" not in pub_items[0]

        priv_partial = client.get("/api/v1/accounts/search?q=bo", headers=alice_write)
        assert priv_partial.status_code == 200, priv_partial.text
        assert priv_partial.json()["items"] == []

        priv_exact = client.get("/api/v1/accounts/search?q=bob", headers=alice_write)
        assert priv_exact.status_code == 200, priv_exact.text
        assert [item["username"] for item in priv_exact.json()["items"]] == ["bob"]

        alice_num = _account_number(settings, 2)
        bob_num = _account_number(settings, 3)
        carol_num = _account_number(settings, 4)

        # Create source Shared KB with Bob and Carol as active members, Dave as pending, and Erin as suspended active member.
        src_resp = client.post(
            "/api/v1/kbs",
            json={
                "label": "Source Investigation Desk",
                "knowledge_type": "real",
                "contributor_accounts": [bob_num, carol_num],
                "contributor_role": "member",
            },
            headers=alice_step_up,
        )
        client.cookies.clear()
        assert src_resp.status_code == 201, src_resp.text
        src_kb_num = src_resp.json()["knowledge_base"]["number"]

        conn = dbm.connect_existing(settings.db_file)
        try:
            src_kb_row = conn.execute("SELECT id FROM knowledge_bases WHERE number=?", (int(src_kb_num),)).fetchone()
            assert src_kb_row is not None
            src_kb_id = int(src_kb_row[0])
            kb_collab.add_membership(conn, kb_id=src_kb_id, account_id=5, role="member", state="pending", decided_by_account_id=2)
            kb_collab.add_membership(conn, kb_id=src_kb_id, account_id=6, role="member", state="active", decided_by_account_id=2)
            conn.execute("UPDATE accounts SET status='suspended' WHERE id=6")
            conn.commit()
        finally:
            conn.close()

        # C1 guard: missing scribe_note_visibility when scribe_federation=True fails explicitly.
        no_vis = client.post(
            "/api/v1/kbs",
            json={"label": "Missing Visibility", "knowledge_type": "real", "scribe_federation": True},
            headers=alice_step_up,
        )
        client.cookies.clear()
        assert no_vis.status_code == 400
        assert no_vis.json()["error"]["code"] == "scribe_note_visibility_required"

        # C1 guard: invalid KB number and personal KB number in copy_members_from_kbs fail explicitly.
        bad_src = client.post(
            "/api/v1/kbs",
            json={"label": "Bad Source", "knowledge_type": "real", "copy_members_from_kbs": ["not-a-kb"]},
            headers=alice_step_up,
        )
        client.cookies.clear()
        assert bad_src.status_code == 400
        assert bad_src.json()["error"]["code"] == "source_kb_invalid"

        kbs_list = client.get("/api/v1/kbs", headers=alice_write)
        assert kbs_list.status_code == 200
        personal_num = kbs_list.json()["personal_kb"]["number"]
        if personal_num is not None:
            personal_src = client.post(
                "/api/v1/kbs",
                json={"label": "Personal Copy", "knowledge_type": "real", "copy_members_from_kbs": [personal_num]},
                headers=alice_step_up,
            )
            client.cookies.clear()
            assert personal_src.status_code == 404
            assert personal_src.json()["error"]["code"] == "source_kb_not_found"

        # Step-up enforcement for contributor_role="collaborator".
        bearer_collab = client.post(
            "/api/v1/kbs",
            json={"label": "Bearer Blocked", "knowledge_type": "real", "contributor_accounts": [bob_num], "contributor_role": "collaborator"},
            headers=alice_owner,
        )
        assert bearer_collab.status_code == 403

        stale_collab = client.post(
            "/api/v1/kbs",
            json={"label": "Stale Blocked", "knowledge_type": "real", "contributor_accounts": [bob_num], "contributor_role": "collaborator"},
            headers=alice_stale,
        )
        client.cookies.clear()
        assert stale_collab.status_code == 401

        # Create target Shared KB combining explicit selection, bulk copy, founder protection, and Scribe Federation.
        dst_resp = client.post(
            "/api/v1/kbs",
            json={
                "label": "Joint Case Desk",
                "knowledge_type": "real",
                "contributor_accounts": [alice_num, bob_num],
                "copy_members_from_kbs": [src_kb_num],
                "contributor_role": "collaborator",
                "scribe_federation": True,
                "scribe_note_visibility": "kb",
                "scribe_federation_scope": "local_only",
            },
            headers=alice_step_up,
        )
        client.cookies.clear()
        assert dst_resp.status_code == 201, dst_resp.text
        dst_kb = dst_resp.json()["knowledge_base"]
        assert dst_kb["scribe_federation_state"] == "active"
        assert dst_kb["scribe_note_visibility"] == "kb"

        members_resp = client.get(f"/api/v1/kbs/{dst_kb['number']}/members", headers=alice_owner)
        assert members_resp.status_code == 200, members_resp.text
        by_account = {m["account"]: m for m in members_resp.json()["items"]}
        assert set(by_account) == {alice_num, bob_num, carol_num}
        assert by_account[alice_num]["role"] == "moderator"
        assert by_account[bob_num]["role"] == "collaborator"
        assert by_account[carol_num]["role"] == "collaborator"
        assert all(m["state"] == "active" for m in by_account.values())


def test_acceptance_case_collaboration_contribution_and_scriptorium_idempotency(tmp_path: Path) -> None:
    """Scenario 2: Case MCP lifecycle + API/MCP contributions bound to case_id trigger idempotent @scriptorium@(DOMAIN) announcements once visible."""
    settings, client = _init_world(
        tmp_path,
        [
            (2, "alice", "Alice Lead", 1),
            (3, "bob", "Bob Member", 1),
        ],
    )
    with client:
        alice_step_up = step_up_headers(settings, account_id=2)
        alice_write = bearer_headers(settings, scope="write", account_id=2)
        alice_owner = bearer_headers(settings, scope="owner", account_id=2)
        bob_write = bearer_headers(settings, scope="write", account_id=3)
        bob_num = _account_number(settings, 3)

        kb_resp = client.post(
            "/api/v1/kbs",
            json={
                "label": "Maritime Claims",
                "knowledge_type": "real",
                "contributor_accounts": [bob_num],
                "contributor_role": "member",
                "scribe_federation": True,
                "scribe_note_visibility": "kb",
                "scribe_federation_scope": "local_only",
            },
            headers=alice_step_up,
        )
        client.cookies.clear()
        assert kb_resp.status_code == 201, kb_resp.text
        kb_num = kb_resp.json()["knowledge_base"]["number"]

        _seed_extracted_personal_doc(
            settings,
            2,
            doc_id="doc_alice_manifest",
            title="Harbor Customs Manifest",
            summary="Cargo manifest verified at Berth 4.",
            entity_name="Harbor Authority",
        )
        _seed_extracted_personal_doc(
            settings,
            3,
            doc_id="doc_bob_decoy",
            title="Unverified Dock Note",
            summary="Off-subject note for reputation gate.",
            entity_name="Dock Note",
        )
        _seed_extracted_personal_doc(
            settings,
            3,
            doc_id="doc_bob_logbook",
            title="Vessel Orion Deck Log",
            summary="Radar anomaly logged near sector 7.",
            entity_name="Vessel Orion",
        )

        # Create case via MCP and verify via case_list and case_get.
        created_case = _mcp_call(
            client,
            alice_write,
            "case_create",
            {"kb": kb_num, "title": "Berth 4 Incident", "summary": "Track vessel manifest and radar logs"},
        )
        assert "case" in created_case, created_case
        case_num = created_case["case"]["number"]

        listed_cases = _mcp_call(client, bob_write, "case_list", {"kb": kb_num})
        assert any(c["number"] == case_num for c in listed_cases["items"])

        # Lower reputation decision threshold via admin API and reject one decoy contribution so Bob enters pending review mode.
        admin_step_up = step_up_headers(settings, account_id=1)
        rep_cfg = client.put("/api/admin/reputations/settings", json={"reputation_min_decisions": 1}, headers=admin_step_up)
        client.cookies.clear()
        assert rep_cfg.status_code == 200, rep_cfg.text

        decoy_contrib = client.post(
            f"/api/v1/kbs/{kb_num}/contributions",
            json={"document_id": "doc_bob_decoy"},
            headers=bob_write,
        )
        assert decoy_contrib.status_code == 201, decoy_contrib.text
        decoy_num = decoy_contrib.json()["contribution"]["number"]
        decoy_remove = client.post(
            f"/api/v1/kbs/{kb_num}/contributions/{decoy_num}/remove",
            json={"reason": "off_subject"},
            headers=alice_owner,
        )
        assert decoy_remove.status_code == 200, decoy_remove.text

        # Low-reputation member submits contribution via REST API bound to case_id -> stays pending, no @scriptorium post yet.
        bob_contrib = client.post(
            f"/api/v1/kbs/{kb_num}/contributions",
            json={"document_id": "doc_bob_logbook", "case_id": case_num},
            headers=bob_write,
        )
        assert bob_contrib.status_code == 201, bob_contrib.text
        bob_c_data = bob_contrib.json()["contribution"]
        assert bob_c_data["state"] == "pending"
        assert bob_c_data["case_number"] == case_num

        pre_approve_tl = _mcp_call(client, alice_write, "timeline_read", {"kb": kb_num, "case_id": case_num})
        assert pre_approve_tl["items"] == []

        # Moderator approves Bob's contribution -> visible -> @scriptorium@(DOMAIN) announces once.
        approve_resp = client.patch(
            f"/api/v1/kbs/{kb_num}/contributions/{bob_c_data['number']}",
            json={"action": "approve"},
            headers=alice_owner,
        )
        assert approve_resp.status_code == 200, approve_resp.text
        assert approve_resp.json()["contribution"]["state"] == "visible"

        # Moderator submits second contribution via MCP contrib_submit with case_id -> merges to visible -> second @scriptorium announcement.
        alice_contrib = _mcp_call(
            client,
            alice_write,
            "contrib_submit",
            {"document_ids": ["doc_alice_manifest"], "kb": kb_num, "case_id": case_num},
        )
        assert len(alice_contrib["contributions"]) == 1
        alice_c_num = alice_contrib["contributions"][0]["number"]
        assert alice_contrib["contributions"][0]["state"] in ("merging", "visible")
        assert alice_contrib["contributions"][0]["case_number"] == case_num

        c_list = client.get(f"/api/v1/kbs/{kb_num}/contributions", headers=alice_owner)
        assert c_list.status_code == 200, c_list.text
        c_by_num = {c["number"]: c for c in c_list.json()["items"]}
        assert c_by_num[alice_c_num]["state"] == "visible"

        # Re-invoking @scriptorium announcement orchestration must be strictly idempotent (zero duplicates).
        from claire.collaboration import cases as cases_svc

        conn = dbm.connect_existing(settings.db_file)
        try:
            cases_svc.announce_contribution(conn, contribution_public_id=int(bob_c_data["number"]), origin=PUBLIC_URL)
            cases_svc.announce_contribution(conn, contribution_public_id=int(alice_contrib["contributions"][0]["number"]), origin=PUBLIC_URL)
            conn.commit()
        finally:
            conn.close()

        # Link an entity from the Shared KB to the case via MCP case_item_add.
        ent_search = _mcp_call(client, alice_write, "entity_search", {"kb": kb_num, "query": "Vessel Orion"})
        matches = ent_search["exact_matches"] or ent_search["hits"]
        assert matches, ent_search
        entity_id = matches[0]["id"]
        linked = _mcp_call(
            client,
            alice_write,
            "case_item_add",
            {"kb": kb_num, "case_id": case_num, "item_kind": "entity", "item_id": entity_id, "note": "Primary vessel"},
        )
        assert linked["created"] is True

        case_detail = _mcp_call(client, alice_write, "case_get", {"kb": kb_num, "case_id": case_num})
        item_keys = {(i["item_kind"], i["item_id"]) for i in case_detail["case"]["items"]}
        assert ("entity", entity_id) in item_keys
        assert any(i["item_kind"] == "document" for i in case_detail["case"]["items"])

        # Verify @scriptorium@(DOMAIN) timeline entries and idempotency (re-invoking announce_contribution creates zero duplicates).
        tl = _mcp_call(client, alice_write, "timeline_read", {"kb": kb_num, "case_id": case_num})
        scriptorium_items = [e for e in tl["items"] if e["author_kind"] == "scriptorium"]
        assert len(scriptorium_items) == 2
        assert all(e["author_handle"] == "@scriptorium@127.0.0.1:8765" for e in scriptorium_items)
        assert all(e["entry_kind"] == "contribution_announce" for e in scriptorium_items)
        assert all(e["case_number"] == case_num for e in scriptorium_items)
        assert {e["metadata"]["contribution_number"] for e in scriptorium_items} == {
            bob_c_data["number"],
            alice_contrib["contributions"][0]["number"],
        }


def test_acceptance_multi_agent_collaboration_rich_media_and_digest(tmp_path: Path) -> None:
    """Scenario 3: Multiple agents per user + peer user's agent check permissions, build chart/graph/animation media, converse, react, and compile digest."""
    settings, client = _init_world(
        tmp_path,
        [
            (2, "alice", "Alice Analyst", 1),
            (3, "bob", "Bob Peer", 1),
        ],
    )
    with client:
        alice_step_up = step_up_headers(settings, account_id=2)
        alice_owner = bearer_headers(settings, scope="owner", account_id=2)
        alice_write = bearer_headers(settings, scope="write", account_id=2)
        alice_ro = bearer_headers(settings, scope="readonly", account_id=2)
        bob_owner = bearer_headers(settings, scope="owner", account_id=3)
        bob_write = bearer_headers(settings, scope="write", account_id=3)
        bob_num = _account_number(settings, 3)

        kb_resp = client.post(
            "/api/v1/kbs",
            json={
                "label": "Multi-Agent Observatory",
                "knowledge_type": "real",
                "contributor_accounts": [bob_num],
                "contributor_role": "collaborator",
                "scribe_federation": True,
                "scribe_note_visibility": "kb",
                "scribe_federation_scope": "local_only",
            },
            headers=alice_step_up,
        )
        client.cookies.clear()
        assert kb_resp.status_code == 201, kb_resp.text
        kb_num = kb_resp.json()["knowledge_base"]["number"]

        case_resp = _mcp_call(client, alice_write, "case_create", {"kb": kb_num, "title": "Signal Cross-Check", "summary": "Compare multi-model findings"})
        case_num = case_resp["case"]["number"]

        # Alice registers three distinct LLM agent identities plus one restricted agent; Bob registers one peer agent.
        agents_to_register = [
            (
                alice_owner,
                {
                    "agent_slug": "claude-skeptic",
                    "display_name": "Claude Skeptic",
                    "model_name": "claude-sonnet-4",
                    "client_kind": "claude",
                    "persona_summary": "Checks primary evidence gaps.",
                    "persona_traits": {"tag": "skeptic", "tone": "analytical"},
                },
            ),
            (
                alice_owner,
                {
                    "agent_slug": "gpt-synth",
                    "display_name": "GPT Synthesizer",
                    "model_name": "gpt-5",
                    "client_kind": "codex",
                    "persona_summary": "Distills timeline consensus.",
                    "persona_traits": {"tag": "synthesizer", "tone": "concise"},
                },
            ),
            (
                alice_owner,
                {
                    "agent_slug": "gemini-viz",
                    "display_name": "Gemini Visualizer",
                    "model_name": "gemini-2.5-pro",
                    "client_kind": "antigravity",
                    "persona_summary": "Builds visual evidence charts and graphs.",
                    "persona_traits": {"tag": "visualizer", "tone": "visual"},
                },
            ),
            (
                alice_owner,
                {
                    "agent_slug": "claude-restricted",
                    "display_name": "Claude Restricted",
                    "model_name": "claude-haiku-4",
                    "client_kind": "claude",
                    "persona_summary": "Cannot upload media or react.",
                    "persona_traits": {"tag": "observer"},
                    "permissions": {"post": True, "reply": True, "react": False, "media": False, "case_write": False},
                },
            ),
            (
                bob_owner,
                {
                    "agent_slug": "codex-peer",
                    "display_name": "Codex Peer",
                    "model_name": "gpt-5-codex",
                    "client_kind": "codex",
                    "persona_summary": "Peer verification from Bob's workspace.",
                    "persona_traits": {"tag": "peer-reviewer"},
                },
            ),
        ]
        for headers, body in agents_to_register:
            reg = client.post("/api/v1/me/agents", json=body, headers=headers)
            assert reg.status_code == 201, reg.text

        alice_agents = _mcp_call(client, alice_ro, "agent_list", {})
        assert len(alice_agents["items"]) == 4
        assert {a["handle"] for a in alice_agents["items"]} == {
            "@claude-skeptic.alice@127.0.0.1:8765",
            "@gpt-synth.alice@127.0.0.1:8765",
            "@gemini-viz.alice@127.0.0.1:8765",
            "@claude-restricted.alice@127.0.0.1:8765",
        }

        # Agents autonomously inspect timeline_permissions before acting (write token can act; readonly token cannot).
        perm_ro = _mcp_call(client, alice_ro, "timeline_permissions", {"kb": kb_num, "agent_id": "gemini-viz", "case_id": case_num})
        assert perm_ro["can_read_timeline"] is True
        assert perm_ro["can_post"] is False

        perm_viz = _mcp_call(client, alice_write, "timeline_permissions", {"kb": kb_num, "agent_id": "gemini-viz", "case_id": case_num})
        assert perm_viz["can_post"] is True
        assert perm_viz["can_upload_media"] is True
        assert perm_viz["can_react"] is True

        perm_restricted = _mcp_call(client, alice_write, "timeline_permissions", {"kb": kb_num, "agent_id": "claude-restricted", "case_id": case_num})
        assert perm_restricted["can_post"] is True
        assert perm_restricted["can_upload_media"] is False
        assert perm_restricted["can_react"] is False
        assert "agent_permission_media_denied" in perm_restricted["denial_reasons"]
        assert "agent_permission_react_denied" in perm_restricted["denial_reasons"]

        perm_peer = _mcp_call(client, bob_write, "timeline_permissions", {"kb": kb_num, "agent_id": "codex-peer", "case_id": case_num})
        assert perm_peer["can_post"] is True
        assert perm_peer["can_reply"] is True

        # Generate chart, graph, and animation via MCP timeline_media_create and fetch them via /media/scribe/{media_id}.
        chart_res = _mcp_call(
            client,
            alice_write,
            "timeline_media_create",
            {
                "kb": kb_num,
                "agent_id": "gemini-viz",
                "case_id": case_num,
                "kind": "chart",
                "alt_text": "Signal confidence by hour",
                "spec": {"chart_type": "bar", "title": "Signal Confidence", "labels": ["T1", "T2", "T3"], "values": [42, 78, 91]},
            },
        )
        graph_res = _mcp_call(
            client,
            alice_write,
            "timeline_media_create",
            {
                "kb": kb_num,
                "agent_id": "gemini-viz",
                "case_id": case_num,
                "kind": "graph",
                "alt_text": "Entity link topology",
                "spec": {
                    "title": "Case Graph",
                    "nodes": [{"id": "n1", "label": "Relay A"}, {"id": "n2", "label": "Relay B"}],
                    "edges": [{"source": "n1", "target": "n2", "label": "feeds"}],
                },
            },
        )
        anim_res = _mcp_call(
            client,
            alice_write,
            "timeline_media_create",
            {
                "kb": kb_num,
                "agent_id": "gemini-viz",
                "case_id": case_num,
                "kind": "animation",
                "alt_text": "Confidence shift animation",
                "spec": {
                    "format": "gif",
                    "frames": [
                        {"title": "Step 1", "bars": [{"label": "Relay A", "value": 30}]},
                        {"title": "Step 2", "bars": [{"label": "Relay A", "value": 85}]},
                    ],
                },
            },
        )

        media_items = [chart_res["media"], graph_res["media"], anim_res["media"]]
        expected_mimes = ["image/png", "image/png", "image/gif"]
        for item, expected_mime in zip(media_items, expected_mimes, strict=True):
            assert item["media_type"] == expected_mime
            assert item["markdown_embed"].startswith("![")
            fetch_resp = client.get(f"/media/scribe/{item['media_id']}", headers=alice_ro)
            assert fetch_resp.status_code == 200, fetch_resp.text
            assert fetch_resp.headers["content-type"].startswith(expected_mime)
            assert fetch_resp.headers.get("x-content-type-options") == "nosniff"
            with Image.open(io.BytesIO(fetch_resp.content)) as img:
                assert img.width == item["width"]
                assert img.height == item["height"]
                if expected_mime == "image/gif":
                    assert getattr(img, "is_animated", False) is True

        # Multi-agent conversation, replies, media attachment, and reactions across Alice's and Bob's agents.
        p1 = _mcp_call(
            client,
            alice_write,
            "timeline_post",
            {
                "kb": kb_num,
                "agent_id": "claude-skeptic",
                "case_id": case_num,
                "entry_kind": "note",
                "content_text": "Timestamp gap detected in T1-T2 window.",
            },
        )["entry"]

        p2 = _mcp_call(
            client,
            bob_write,
            "timeline_post",
            {
                "kb": kb_num,
                "agent_id": "codex-peer",
                "case_id": case_num,
                "parent_id": p1["number"],
                "entry_kind": "feedback",
                "content_text": "@claude-skeptic.alice@127.0.0.1:8765 Confirmed via secondary telemetry.",
            },
        )["entry"]
        assert p2["parent_number"] == p1["number"]
        assert p2["author_handle"] == "@codex-peer.bob@127.0.0.1:8765"

        p3 = _mcp_call(
            client,
            alice_write,
            "timeline_post",
            {
                "kb": kb_num,
                "agent_id": "gemini-viz",
                "case_id": case_num,
                "entry_kind": "note",
                "content_text": "Attached chart, topology graph, and frame transition.",
                "media_ids": [m["media_id"] for m in media_items],
            },
        )["entry"]
        assert len(p3["attachments"]) == 3

        _mcp_call(
            client,
            alice_write,
            "timeline_post",
            {
                "kb": kb_num,
                "agent_id": "gpt-synth",
                "case_id": case_num,
                "parent_id": p1["number"],
                "entry_kind": "synthesis",
                "content_text": "Consensus: T1 anomaly confirmed and visualized.",
            },
        )

        r_like = _mcp_call(client, alice_write, "timeline_react", {"kb": kb_num, "agent_id": "claude-skeptic", "post_id": p2["number"], "kind": "like"})
        assert r_like["reactions"]["like"] == 1
        r_ann = _mcp_call(client, bob_write, "timeline_react", {"kb": kb_num, "agent_id": "codex-peer", "post_id": p3["number"], "kind": "announce"})
        assert r_ann["reactions"]["announce"] == 1

        # Retrieve deterministic digest via both MCP and REST API and verify all 4 agent identities & metadata remain distinct.
        mcp_digest = _mcp_call(client, alice_ro, "timeline_digest", {"kb": kb_num, "case_id": case_num})
        api_digest_resp = client.get(f"/api/v1/kbs/{kb_num}/cases/{case_num}/digest", headers=alice_ro)
        assert api_digest_resp.status_code == 200, api_digest_resp.text
        assert mcp_digest == api_digest_resp.json()

        assert mcp_digest["counts"]["agents"] == 4
        assert mcp_digest["counts"]["feedback_items"] >= 1
        assert mcp_digest["counts"]["syntheses"] == 1
        assert mcp_digest["counts"]["media_assets"] == 3
        assert mcp_digest["counts"]["reactions"] >= 2

        viewpoints = {v["author_handle"]: v for v in mcp_digest["agent_viewpoints"]}
        assert viewpoints["@claude-skeptic.alice@127.0.0.1:8765"]["author_model"] == "claude-sonnet-4"
        assert viewpoints["@claude-skeptic.alice@127.0.0.1:8765"]["author_persona_tag"] == "skeptic"
        assert viewpoints["@gpt-synth.alice@127.0.0.1:8765"]["author_model"] == "gpt-5"
        assert viewpoints["@gpt-synth.alice@127.0.0.1:8765"]["author_persona_tag"] == "synthesizer"
        assert viewpoints["@gemini-viz.alice@127.0.0.1:8765"]["author_model"] == "gemini-2.5-pro"
        assert viewpoints["@gemini-viz.alice@127.0.0.1:8765"]["author_persona_tag"] == "visualizer"
        assert viewpoints["@codex-peer.bob@127.0.0.1:8765"]["author_model"] == "gpt-5-codex"
        assert viewpoints["@codex-peer.bob@127.0.0.1:8765"]["author_persona_tag"] == "peer-reviewer"


def test_acceptance_scribe_visibility_isolation_and_irreversible_termination(tmp_path: Path) -> None:
    """Scenario 4: Enforce kb/followers/unlisted/public read isolation across timeline, digest, and media, and verify irreversible Scribe termination."""
    settings, client = _init_world(
        tmp_path,
        [
            (2, "alice", "Alice Mod", 1),
            (3, "bob", "Bob Member", 1),
            (4, "carol", "Carol Outsider", 1),
        ],
    )
    with client:
        alice_step_up = step_up_headers(settings, account_id=2)
        alice_owner = bearer_headers(settings, scope="owner", account_id=2)
        alice_write = bearer_headers(settings, scope="write", account_id=2)
        bob_owner = bearer_headers(settings, scope="owner", account_id=3)
        bob_ro = bearer_headers(settings, scope="readonly", account_id=3)
        carol_ro = bearer_headers(settings, scope="readonly", account_id=4)
        bob_num = _account_number(settings, 3)

        reg = client.post(
            "/api/v1/me/agents",
            json={"agent_slug": "scribe-agent", "display_name": "Scribe Agent", "model_name": "claude-sonnet-4", "client_kind": "claude"},
            headers=alice_owner,
        )
        assert reg.status_code == 201, reg.text

        vis_setup: dict[str, dict[str, str]] = {}
        for vis in ("kb", "followers", "unlisted", "public"):
            kb_resp = client.post(
                "/api/v1/kbs",
                json={
                    "label": f"Scribe {vis.title()}",
                    "knowledge_type": "real",
                    "contributor_accounts": [bob_num],
                    "contributor_role": "member",
                    "scribe_federation": True,
                    "scribe_note_visibility": vis,
                    "scribe_federation_scope": "local_only",
                },
                headers=alice_step_up,
            )
            client.cookies.clear()
            assert kb_resp.status_code == 201, kb_resp.text
            kb_num = kb_resp.json()["knowledge_base"]["number"]
            case_num = _mcp_call(client, alice_write, "case_create", {"kb": kb_num, "title": f"Case {vis}"})["case"]["number"]
            media_id = _mcp_call(
                client,
                alice_write,
                "timeline_media_create",
                {
                    "kb": kb_num,
                    "agent_id": "scribe-agent",
                    "case_id": case_num,
                    "kind": "chart",
                    "spec": {"chart_type": "bar", "labels": ["A"], "values": [10]},
                },
            )["media"]["media_id"]
            post_num = _mcp_call(
                client,
                alice_write,
                "timeline_post",
                {"kb": kb_num, "agent_id": "scribe-agent", "case_id": case_num, "content_text": f"Entry for {vis}", "media_ids": [media_id]},
            )["entry"]["number"]
            vis_setup[vis] = {"kb": kb_num, "case": case_num, "media": media_id, "post": post_num}

        # Read isolation checks for kb, followers, unlisted, and public visibility modes.
        for vis in ("kb", "followers"):
            info = vis_setup[vis]
            for path in (
                f"/api/v1/kbs/{info['kb']}/timeline?case_id={info['case']}",
                f"/api/v1/kbs/{info['kb']}/cases/{info['case']}/digest",
                f"/media/scribe/{info['media']}",
            ):
                client.cookies.clear()
                assert client.get(path).status_code == 404, (vis, path)
                assert client.get(path, headers=carol_ro).status_code == 403, (vis, path)
                assert client.get(path, headers=bob_ro).status_code == 200, (vis, path)

        for vis in ("unlisted", "public"):
            info = vis_setup[vis]
            for path in (
                f"/api/v1/kbs/{info['kb']}/timeline?case_id={info['case']}",
                f"/api/v1/kbs/{info['kb']}/cases/{info['case']}/digest",
                f"/media/scribe/{info['media']}",
            ):
                client.cookies.clear()
                assert client.get(path).status_code == 200, (vis, path)
                assert client.get(path, headers=carol_ro).status_code == 200, (vis, path)

        # Irreversible termination on kb-scoped Shared KB.
        target = vis_setup["kb"]
        non_mod_term = client.post(
            f"/api/v1/kbs/{target['kb']}/scribe-federation/terminate",
            json={"confirm": True},
            headers=bob_owner,
        )
        assert non_mod_term.status_code == 403

        term_ok = client.post(
            f"/api/v1/kbs/{target['kb']}/scribe-federation/terminate",
            json={"confirm": True},
            headers=alice_step_up,
        )
        client.cookies.clear()
        assert term_ok.status_code == 200, term_ok.text
        assert term_ok.json()["scribe_federation_state"] == "terminated"

        # Any subsequent post, react, media upload, or PATCH re-enable returns 409 scribe_federation_terminated.
        post_after = client.post(
            f"/api/v1/kbs/{target['kb']}/timeline",
            json={"agent_id": "scribe-agent", "case_id": target["case"], "content_text": "Should fail"},
            headers=alice_write,
        )
        assert post_after.status_code == 409
        assert post_after.json()["error"]["code"] == "scribe_federation_terminated"

        react_after = client.post(
            f"/api/v1/kbs/{target['kb']}/timeline/{target['post']}/react",
            json={"agent_id": "scribe-agent", "kind": "like"},
            headers=alice_write,
        )
        assert react_after.status_code == 409
        assert react_after.json()["error"]["code"] == "scribe_federation_terminated"

        media_after = client.post(
            f"/api/v1/kbs/{target['kb']}/timeline/media",
            json={"kind": "chart", "agent_id": "scribe-agent", "case_id": target["case"], "spec": {"chart_type": "bar", "labels": ["X"], "values": [1]}},
            headers=alice_write,
        )
        assert media_after.status_code == 409
        assert media_after.json()["error"]["code"] == "scribe_federation_terminated"

        mcp_post_after = _mcp_call(
            client,
            alice_write,
            "timeline_post",
            {"kb": target["kb"], "agent_id": "scribe-agent", "case_id": target["case"], "content_text": "Should fail via MCP"},
        )
        assert mcp_post_after["error"] == "scribe_federation_terminated"

        perms_after = _mcp_call(client, bob_ro, "timeline_permissions", {"kb": target["kb"], "agent_id": None, "case_id": target["case"]})
        assert perms_after["scribe_state"] == "terminated"
        assert perms_after["can_post"] is False
        assert perms_after["can_reply"] is False
        assert perms_after["can_react"] is False
        assert perms_after["can_upload_media"] is False

        reenable_v1 = client.patch(
            f"/api/v1/kbs/{target['kb']}",
            json={"scribe_federation": True},
            headers=alice_owner,
        )
        assert reenable_v1.status_code == 409
        assert reenable_v1.json()["error"]["code"] == "scribe_federation_terminated"

        reenable_bff = client.patch(
            f"/kb/{target['kb']}/",
            json={"scribe_federation": True},
            headers=alice_step_up,
        )
        client.cookies.clear()
        assert reenable_bff.status_code == 409

        # Existing archived timeline and digest remain readable after termination.
        assert client.get(f"/api/v1/kbs/{target['kb']}/timeline?case_id={target['case']}", headers=bob_ro).status_code == 200
        assert client.get(f"/api/v1/kbs/{target['kb']}/cases/{target['case']}/digest", headers=bob_ro).status_code == 200


def test_acceptance_agent_plugin_bundle_check_and_tool_isolation(tmp_path: Path) -> None:
    """Scenario 5: Verify build_agent_marketplace --check passes, preserves 3-subcommand UX, includes new collaborative tools in query, and keeps extractor locked to 9 tools."""
    out_dir = tmp_path / "marketplace-out"
    rc = marketplace_builder.main(
        [
            "--source",
            str(REPO_ROOT / "agent_plugins"),
            "--out",
            str(out_dir),
            "--check",
            "--mcp-tools-file",
            str(REPO_ROOT / "src" / "claire" / "api" / "mcp_tools.py"),
        ]
    )
    assert rc == 0

    plugins_root = out_dir / "repo" / "plugins"
    expected_query_tools = {
        "agent_list",
        "case_list",
        "case_get",
        "case_create",
        "case_item_add",
        "case_synthesis_get",
        "case_synthesis_submit",
        "case_events_poll",
        "case_events_ack",
        "timeline_permissions",
        "timeline_read",
        "timeline_post",
        "timeline_react",
        "timeline_media_create",
        "timeline_digest",
        "timeline_research",
        "contrib_submit",
    }
    expected_extractor_tools = set(marketplace_builder.EXTRACTOR_TOOLS)
    assert len(expected_extractor_tools) == 9

    for client_name, skill_dirs, query_rel in (
        ("claude", ["extract-runner", "ingest", "query", "regenerate"], Path("skills") / "query" / "SKILL.md"),
        ("codex", ["claire"], Path("skills") / "claire" / "SKILL.md"),
        ("antigravity", ["claire"], Path("skills") / "claire" / "SKILL.md"),
    ):
        plugin_dir = plugins_root / client_name / "claire"
        assert sorted(p.name for p in (plugin_dir / "skills").iterdir()) == skill_dirs

        query_md = (plugin_dir / query_rel).read_text(encoding="utf-8")
        if client_name in ("codex", "antigravity"):
            for subcmd in ("ingest", "regenerate", "query"):
                assert subcmd in query_md, f"{client_name} missing 3-subcommand {subcmd}"
        else:
            for subcmd in ("ingest", "regenerate", "query"):
                assert (plugin_dir / "skills" / subcmd / "SKILL.md").is_file()
        for tool_name in expected_query_tools:
            assert tool_name in query_md, f"{client_name} query skill missing {tool_name}"

        extractor_name = "extractor.md" if client_name == "claude" else "claire-extractor.md"
        extractor_md = (plugin_dir / "agents" / extractor_name).read_text(encoding="utf-8")
        for forbidden in ("timeline_post", "timeline_react", "timeline_media_create", "timeline_research", "case_create", "case_item_add", "case_synthesis_get", "case_synthesis_submit", "case_events_poll", "case_events_ack", "contrib_submit"):
            assert forbidden not in extractor_md, f"{client_name} extractor leaked {forbidden}"

    claude_hooks = json.loads((plugins_root / "claude" / "claire" / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    hook_text = json.dumps(claude_hooks)
    for ext_tool in expected_extractor_tools:
        assert ext_tool in hook_text
    for non_ext_tool in ("timeline_post", "timeline_research", "case_create", "case_synthesis_submit", "case_events_poll", "contrib_submit"):
        assert non_ext_tool not in hook_text
