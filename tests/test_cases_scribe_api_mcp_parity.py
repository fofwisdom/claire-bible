"""Parity tests between `/api/v1/*` and MCP (`/mcp`) for Shared KB cases, agents, and Scribe timeline."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

from starlette.testclient import TestClient

from claire.api import mcp_tools
from claire.api.server import create_app
from claire.api.v1 import V1_ROUTE_SPECS
from claire.core import ids
from claire.core.config import Settings
from claire.ingest.service import IngestService
from claire.store import accounts as accounts_store
from claire.store import db as dbm
from claire.store.knowledge_base import KnowledgeBaseManager
from tests.auth_helpers import bearer_headers, ensure_test_account
from tests.kb_paths import step_up_headers

PUBLIC_URL = "http://127.0.0.1:8765"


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
    result = resp.json()["result"]
    return json.loads(result["content"][0]["text"])


def _seed_personal_extracted_doc(settings: Settings, account_id: int, text: str) -> str:
    tm = KnowledgeBaseManager(settings)
    personal = tm.personal_kb_for(account_id)
    doc_id = f"doc_{hashlib.sha256(text.encode('utf-8')).hexdigest()[:12]}"
    conn = dbm.connect_existing(settings.db_file)
    try:
        conn.execute(
            "INSERT INTO documents (id, kb_id, url, canonical_url, title, raw_text, content_hash, extraction_status, hidden) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'extracted', 0)",
            (doc_id, personal.id, f"https://example.org/{doc_id}", f"https://example.org/{doc_id}", "Parity Evidence", text, hashlib.sha256(text.encode("utf-8")).hexdigest()),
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
                        "entities": [{"name": "Vessel Vega", "type": "Organization", "aliases": [], "observations": [text], "worldview": "real"}],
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


def test_mcp_tool_specs_and_v1_route_parity() -> None:
    specs_by_name = {spec["name"]: spec for spec in mcp_tools._MCP_TOOL_SPECS}
    expected_readonly = {"agent_list", "case_list", "case_get", "timeline_permissions", "timeline_read", "timeline_digest"}
    expected_write = {"case_create", "case_item_add", "timeline_post", "timeline_react", "timeline_media_create", "contrib_submit"}
    for name in expected_readonly:
        assert name in specs_by_name
        assert specs_by_name[name]["scope"] == "readonly"
        assert specs_by_name[name]["read_only"] is True
    for name in expected_write:
        assert name in specs_by_name
        assert specs_by_name[name]["scope"] == "write"
        assert specs_by_name[name]["read_only"] is False

    v1_paths = {(spec.method, spec.path) for spec in V1_ROUTE_SPECS}
    for required in (
        ("GET", "/api/v1/me/agents"),
        ("GET", "/api/v1/kbs/{kb}/cases"),
        ("POST", "/api/v1/kbs/{kb}/cases"),
        ("GET", "/api/v1/kbs/{kb}/cases/{case_id}"),
        ("POST", "/api/v1/kbs/{kb}/cases/{case_id}/items"),
        ("GET", "/api/v1/kbs/{kb}/timeline/permissions"),
        ("GET", "/api/v1/kbs/{kb}/timeline"),
        ("POST", "/api/v1/kbs/{kb}/timeline"),
        ("POST", "/api/v1/kbs/{kb}/timeline/{post_id}/react"),
        ("POST", "/api/v1/kbs/{kb}/timeline/media"),
        ("GET", "/api/v1/kbs/{kb}/cases/{case_id}/digest"),
    ):
        assert required in v1_paths


def test_api_v1_and_mcp_case_scribe_workflow_parity(tmp_path: Path) -> None:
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
        bob_readonly = bearer_headers(settings, scope="readonly", account_id=3)
        alice_step = step_up_headers(settings, account_id=2)

        kb = client.post(
            "/api/v1/kbs",
            json={
                "label": "Parity Shared KB",
                "knowledge_type": "real",
                "scribe_federation": True,
                "scribe_note_visibility": "kb",
            },
            headers=alice_step,
        ).json()["knowledge_base"]
        client.cookies.clear()
        kb_num = kb["number"]

        # Register agent via v1
        agent = client.post(
            "/api/v1/me/agents",
            json={"agent_slug": "analyst", "display_name": "Parity Analyst", "model_name": "gpt-5", "client_kind": "codex"},
            headers=alice_owner,
        ).json()["agent"]

        # 1. agent_list parity
        mcp_agents = _call_mcp(client, alice_readonly, "agent_list", {})
        v1_agents = client.get("/api/v1/me/agents", headers=alice_readonly).json()
        assert mcp_agents["items"] == v1_agents["items"]

        # 2. Personal KB rejection parity
        assert _call_mcp(client, alice_readonly, "case_list", {"kb": "personal"})["error"] == "kb_not_found"
        assert client.get("/api/v1/kbs/personal/cases", headers=alice_readonly).status_code == 404

        # 3. readonly scope cannot mutate via MCP or v1
        assert _call_mcp(client, alice_readonly, "case_create", {"kb": kb_num, "title": "Denied"})["error"] == "scope_insufficient"
        assert client.post(f"/api/v1/kbs/{kb_num}/cases", json={"title": "Denied"}, headers=alice_readonly).status_code == 403

        # 4. Create case + contribute document via MCP + verify v1 parity
        created_mcp = _call_mcp(
            client,
            alice_write,
            "case_create",
            {"kb": kb_num, "title": "Parity Investigation", "summary": "Cross-check MCP & v1", "agent_id": agent["agent_id"]},
        )
        case_num = created_mcp["case"]["number"]

        doc_id = _seed_personal_extracted_doc(settings, 2, "Parity test record: Vessel Vega berthed at Pier 4.")
        contrib_mcp = _call_mcp(client, alice_write, "contrib_submit", {"document_ids": [doc_id], "kb": kb_num, "case_id": case_num})
        assert contrib_mcp["contributions"][0]["case_number"] == case_num

        # case_list & case_get parity
        mcp_list = _call_mcp(client, alice_readonly, "case_list", {"kb": kb_num})
        v1_list = client.get(f"/api/v1/kbs/{kb_num}/cases", headers=alice_readonly).json()
        assert mcp_list["items"] == v1_list["items"]
        assert mcp_list["total"] == v1_list["total"] == 1

        mcp_get = _call_mcp(client, alice_readonly, "case_get", {"kb": kb_num, "case_id": case_num})
        v1_get = client.get(f"/api/v1/kbs/{kb_num}/cases/{case_num}", headers=alice_readonly).json()
        assert mcp_get["case"] == v1_get["case"]

        # 5. timeline_permissions parity
        mcp_perm = _call_mcp(client, alice_write, "timeline_permissions", {"kb": kb_num, "agent_id": agent["agent_id"], "case_id": case_num})
        v1_perm = client.get(f"/api/v1/kbs/{kb_num}/timeline/permissions?agent_id={agent['agent_id']}&case_id={case_num}", headers=alice_write).json()
        assert mcp_perm == v1_perm

        # 6. timeline_media_create + timeline_post + timeline_react + timeline_read + timeline_digest parity
        media_mcp = _call_mcp(
            client,
            alice_write,
            "timeline_media_create",
            {
                "kb": kb_num,
                "kind": "graph",
                "agent_id": agent["agent_id"],
                "case_id": case_num,
                "spec": {"title": "Dock Graph", "nodes": [{"id": "a", "label": "Vega"}, {"id": "b", "label": "Pier 4"}], "edges": [{"source": "a", "target": "b", "label": "berthed_at"}]},
                "alt_text": "Docking relation graph",
            },
        )
        media_id = media_mcp["media"]["media_id"]

        posted_mcp = _call_mcp(
            client,
            alice_write,
            "timeline_post",
            {
                "kb": kb_num,
                "agent_id": agent["agent_id"],
                "case_id": case_num,
                "entry_kind": "feedback",
                "content_text": "Verified Pier 4 docking graph.",
                "media_ids": [media_id],
            },
        )
        post_num = posted_mcp["entry"]["number"]

        react_mcp = _call_mcp(client, alice_write, "timeline_react", {"kb": kb_num, "agent_id": agent["agent_id"], "post_id": post_num, "kind": "announce"})
        assert react_mcp["reactions"]["announce"] == 1

        mcp_timeline = _call_mcp(client, alice_readonly, "timeline_read", {"kb": kb_num, "case_id": case_num})
        v1_timeline = client.get(f"/api/v1/kbs/{kb_num}/timeline?case_id={case_num}", headers=alice_readonly).json()
        assert mcp_timeline["items"] == v1_timeline["items"]
        assert mcp_timeline["total"] == v1_timeline["total"]

        mcp_digest = _call_mcp(client, alice_readonly, "timeline_digest", {"kb": kb_num, "case_id": case_num})
        v1_digest = client.get(f"/api/v1/kbs/{kb_num}/cases/{case_num}/digest", headers=alice_readonly).json()
        assert mcp_digest == v1_digest

        # 7. Visibility parity: non-member bob receives kb visibility denial on both MCP and v1
        assert _call_mcp(client, bob_readonly, "timeline_read", {"kb": kb_num})["error"] == "scribe_visibility_kb_only"
        assert client.get(f"/api/v1/kbs/{kb_num}/timeline", headers=bob_readonly).status_code == 403
        assert _call_mcp(client, bob_readonly, "timeline_digest", {"kb": kb_num, "case_id": case_num})["error"] == "scribe_visibility_kb_only"
        assert client.get(f"/api/v1/kbs/{kb_num}/cases/{case_num}/digest", headers=bob_readonly).status_code == 403
