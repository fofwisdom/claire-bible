"""API 서버(server.py) MCP 엔드포인트(/mcp) 통합 테스트.

- 표준 MCP HTTP 사양: 미인증/무효 토큰 요청 시 401 Unauthorized + WWW-Authenticate: Bearer
- Bearer 토큰 및 동일 출처 세션 쿠키 인증 (X-Session 헤더 차단)
- tools/list 12종 툴 노출 및 tools/call JSON-RPC 통신
- 세션 재발급 시 이전 세션 토큰 즉시 무효화
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from starlette.testclient import TestClient

from tests.auth_helpers import bearer_headers
from tests.kb_paths import kb_number

from claire.api import server
from claire.store import db as dbm


@dataclass
class StubSettings:
    db_file: Path
    data_dir: Path
    environment: str = "development"
    public_url: str = "http://127.0.0.1:8765"
    inject_host: str = "127.0.0.1"
    inject_port: int = 8765
    cors_allowed_origins: str = ""
    effective_provider: str = "mock"
    site_name: str = "Claire Bible"


class StubService:
    def __init__(self) -> None:
        self.provider = SimpleNamespace(name="stub")


def _settings(tmp_path: Path) -> StubSettings:
    return StubSettings(
        db_file=tmp_path / "test.db",
        data_dir=tmp_path / "data",
    )


def _app(s: StubSettings):
    return server.create_app(s, StubService())


def _mint_session(s: Any, scope: str) -> str:
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    try:
        return dbm.create_session(conn, scope=scope)
    finally:
        conn.close()


def _rpc(method: str, params: dict | None = None, req_id: int = 1) -> dict:
    body = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        body["params"] = params
    return body


def test_mcp_no_session_returns_401(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    app = _app(s)
    with TestClient(app, base_url=s.public_url) as client:
        resp = client.post(
            "/mcp",
            json=_rpc(
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1.0"},
                },
            ),
        )
        assert resp.status_code == 401
        assert "WWW-Authenticate" in resp.headers
        assert resp.headers["WWW-Authenticate"].startswith("Bearer")
        assert resp.headers["content-type"].startswith("application/json")
        body = resp.json()
        assert body["error"] == "invalid_token"


def test_mcp_invalid_session_returns_401(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    app = _app(s)
    with TestClient(app, base_url=s.public_url) as client:
        resp = client.post(
            "/mcp",
            json=_rpc("tools/list"),
            headers={"X-Session": "not-a-real-session-token"},
        )
        assert resp.status_code == 401
        assert "WWW-Authenticate" in resp.headers
        assert resp.headers["WWW-Authenticate"].startswith("Bearer")
        assert resp.headers["content-type"].startswith("application/json")
        body = resp.json()
        assert body["error"] == "invalid_token"


def test_mcp_invalid_bearer_token_returns_401(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    app = _app(s)
    with TestClient(app, base_url=s.public_url) as client:
        resp = client.post(
            "/mcp",
            json=_rpc("tools/list"),
            headers={"Authorization": "Bearer invalid-token"},
        )
        assert resp.status_code == 401
        assert "WWW-Authenticate" in resp.headers
        assert resp.headers["WWW-Authenticate"].startswith("Bearer")


def test_mcp_readonly_session_tools_list_and_call(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    tok = _mint_session(s, "readonly")
    app = _app(s)
    with TestClient(app, base_url=s.public_url) as client:
        # Even a valid auth_sessions token in X-Session is rejected on /mcp.
        x_resp = client.post(
            "/mcp",
            json=_rpc("tools/list"),
            headers={"X-Session": tok},
        )
        assert x_resp.status_code == 401
        assert x_resp.json()["error"] == "invalid_token"

        init_resp = client.post(
            "/mcp",
            json=_rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "test", "version": "1.0"}}, req_id=0),
            headers={"Authorization": f"Bearer {tok}"},
        )
        assert init_resp.status_code == 200
        init_res = init_resp.json()["result"]
        assert init_res["serverInfo"]["name"] == "Claire Bible MCP"
        assert init_res["serverInfo"]["title"] == "Claire Bible MCP"
        assert "kb_list" in init_res["instructions"]
        assert "extract_spec" in init_res["instructions"]
        assert "extract_release" in init_res["instructions"]
        assert "force=True" in init_res["instructions"]
        assert "agent-extract-v4" not in init_res["instructions"]

        resp = client.post(
            "/mcp",
            json=_rpc("tools/list"),
            headers={"Authorization": f"Bearer {tok}"},
        )
        assert resp.status_code == 200
        body = resp.json()
        tools = body["result"]["tools"]
        names = {t["name"] for t in tools}
        assert {
            "kb_list",
            "kb_overview",
            "entity_search",
            "entity_get",
            "graph_neighbors",
            "graph_path",
            "graph_context",
            "doc_list",
            "doc_get",
        } <= names
        by_name = {t["name"]: t for t in tools}
        assert by_name["kb_list"]["annotations"]["readOnlyHint"] is True
        assert by_name["extract_stage"]["annotations"]["readOnlyHint"] is False
        assert by_name["extract_stage"]["annotations"]["openWorldHint"] is True

        resp2 = client.post(
            "/mcp",
            json=_rpc("tools/call", {"name": "kb_overview", "arguments": {"kb": kb_number(s, 0)}}, req_id=2),
            headers={"Authorization": f"Bearer {tok}"},
        )
        assert resp2.status_code == 200
        body2 = resp2.json()
        payload = json.loads(body2["result"]["content"][0]["text"])
        assert "documents" in payload["stats"] and "entities" in payload["stats"]


def test_mcp_owner_bearer_tools_list_and_call(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    app = _app(s)
    owner_hdr = bearer_headers(s.db_file, account_id=1, scope="owner")
    with TestClient(app, base_url=s.public_url) as client:
        resp = client.post(
            "/mcp",
            json=_rpc("tools/list"),
            headers=owner_hdr,
        )
        assert resp.status_code == 200
        body = resp.json()
        names = {t["name"] for t in body["result"]["tools"]}
        assert len(names) == 36 and {
            "kb_list",
            "kb_overview",
            "layer_list",
            "bridge_list",
            "entity_search",
            "entity_get",
            "graph_neighbors",
            "graph_path",
            "graph_context",
            "doc_list",
            "doc_get",
            "contrib_candidates",
            "contrib_submit",
            "agent_list",
            "case_list",
            "case_get",
            "case_create",
            "case_item_add",
            "timeline_permissions",
            "timeline_read",
            "timeline_post",
            "timeline_react",
            "timeline_media_create",
            "timeline_digest",
            "timeline_research",
            "case_synthesis_get",
            "case_synthesis_submit",
            "case_events_poll",
            "case_events_ack",
            "extract_spec",
            "extract_stage",
            "extract_queue",
            "extract_claim",
            "extract_release",
            "extract_read",
            "extract_submit",
        } == names


def test_mcp_session_regeneration_invalidates_previous_token(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    tok1 = _mint_session(s, "readonly")
    app = _app(s)
    with TestClient(app, base_url=s.public_url) as client:
        resp1 = client.post(
            "/mcp",
            json=_rpc("tools/list"),
            headers={"Authorization": f"Bearer {tok1}"},
        )
        assert resp1.status_code == 200

        # 같은 scope로 새 세션 발급 시 이전 토큰 무효화
        _mint_session(s, "readonly")

        resp2 = client.post(
            "/mcp",
            json=_rpc("tools/list"),
            headers={"Authorization": f"Bearer {tok1}"},
        )
        assert resp2.status_code == 401
        assert "WWW-Authenticate" in resp2.headers


def test_mcp_telemetry_recording(tmp_path: Path) -> None:
    from claire.store.telemetry import query_mcp_telemetry

    s = _settings(tmp_path)
    app = _app(s)
    oauth_hdr = bearer_headers(s.db_file, account_id=1, scope="write", oauth=True, client_id="mcp_telemetry_client")
    with TestClient(app, base_url=s.public_url) as client:
        # 1. 미인증 호출 (HTTP 401) -> http_mcp UNAUTHORIZED 계측
        resp1 = client.post("/mcp", json=_rpc("tools/list"))
        assert resp1.status_code == 401

        # 2. tools/call 호출 (kb_overview) -> tool_call SUCCESS 계측
        resp2 = client.post(
            "/mcp",
            json=_rpc("tools/call", {"name": "kb_overview", "arguments": {"kb": kb_number(s, 0)}}),
            headers=oauth_hdr,
        )
        assert resp2.status_code == 200

    # 3. telemetry.db 검증
    records = query_mcp_telemetry(s.data_dir)
    assert len(records) >= 2
    types = [r["call_type"] for r in records]
    assert "http_mcp" in types
    assert "tool_call" in types
    tool_rec = next(r for r in records if r["call_type"] == "tool_call")
    assert tool_rec["tool_name"] == "kb_overview"
    assert tool_rec["client_id"] == "oauth:mcp_telemetry_client"
    assert tool_rec["status"] == "SUCCESS"
    assert tool_rec["duration_ms"] is not None


def test_mcp_server_info_uses_mcp_display_name_with_default_fallback(tmp_path: Path) -> None:
    from claire.api.security import mcp_display_name

    assert mcp_display_name(None) == "Claire Bible MCP"
    assert mcp_display_name("   ") == "Claire Bible MCP"
    assert mcp_display_name("Claire Bible") == "Claire Bible MCP"
    assert mcp_display_name("Claire Bible MCP") == "Claire Bible MCP"
    assert mcp_display_name("  Acme Knowledge  ") == "Acme Knowledge MCP"
    assert mcp_display_name("Acme MCP") == "Acme MCP"
    assert mcp_display_name("Acme mcp") == "Acme mcp"
    assert mcp_display_name("MCP") == "MCP"

    custom = _settings(tmp_path / "custom")
    custom.site_name = "  Acme Knowledge  "
    tok = _mint_session(custom, "readonly")
    with TestClient(_app(custom), base_url=custom.public_url) as client:
        init_resp = client.post(
            "/mcp",
            json=_rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "test", "version": "1.0"}}, req_id=0),
            headers={"Authorization": f"Bearer {tok}"},
        )
        assert init_resp.status_code == 200
        info = init_resp.json()["result"]["serverInfo"]
        assert info["name"] == "Acme Knowledge MCP"
        assert info["title"] == "Acme Knowledge MCP"

    already_mcp = _settings(tmp_path / "already_mcp")
    already_mcp.site_name = "Acme MCP"
    tok_already = _mint_session(already_mcp, "readonly")
    with TestClient(_app(already_mcp), base_url=already_mcp.public_url) as client:
        init_resp = client.post(
            "/mcp",
            json=_rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "test", "version": "1.0"}}, req_id=0),
            headers={"Authorization": f"Bearer {tok_already}"},
        )
        assert init_resp.status_code == 200
        info = init_resp.json()["result"]["serverInfo"]
        assert info["name"] == "Acme MCP"
        assert info["title"] == "Acme MCP"

    blank = _settings(tmp_path / "blank")
    blank.site_name = "   "
    tok_blank = _mint_session(blank, "readonly")
    with TestClient(_app(blank), base_url=blank.public_url) as client:
        init_resp = client.post(
            "/mcp",
            json=_rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "test", "version": "1.0"}}, req_id=0),
            headers={"Authorization": f"Bearer {tok_blank}"},
        )
        assert init_resp.status_code == 200
        info = init_resp.json()["result"]["serverInfo"]
        assert info["name"] == "Claire Bible MCP"
        assert info["title"] == "Claire Bible MCP"


