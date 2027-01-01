"""Contract tests for built-in OAuth 2.1 Authorization Server and RFC 9728 Protected Resource Metadata."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from starlette.testclient import TestClient

from claire.api import server
from claire.store import db as dbm
from tests.auth_helpers import issue_session_token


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
    telegram_bot_token: str = ""
    telegram_owner_chat_id: int = 0
    allowed_user_ids: set[int] | None = None
    site_name: str = "Claire Bible"

    def __post_init__(self) -> None:
        if self.allowed_user_ids is None:
            self.allowed_user_ids = set()


class StubService:
    def __init__(self) -> None:
        self.provider = SimpleNamespace(name="stub")


def _settings(tmp_path: Path) -> StubSettings:
    db_file = tmp_path / "test.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    conn.close()
    return StubSettings(
        db_file=db_file,
        data_dir=tmp_path / "data",
    )


def _app(s: StubSettings):
    return server.create_app(s, StubService())


def test_oauth_protected_resource_metadata_advertises_builtin_as(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    with TestClient(_app(s), base_url=s.public_url) as client:
        for path in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
            for method in ("GET", "HEAD"):
                resp = client.request(method, path)
                assert resp.status_code == 200
                if method == "GET":
                    data = resp.json()
                    assert data["resource"] == "http://127.0.0.1:8765/mcp"
                    assert data["resource_name"] == "Claire Bible MCP"
                    assert data["authorization_servers"] == ["http://127.0.0.1:8765"]
                    assert data["scopes_supported"] == ["readonly", "write"]
                    assert "header" in data["bearer_methods_supported"]


def test_oauth_protected_resource_metadata_uses_custom_site_name(tmp_path: Path) -> None:
    s = _settings(tmp_path / "custom")
    s.site_name = "  Acme Knowledge  "
    with TestClient(_app(s), base_url=s.public_url) as client:
        for path in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
            resp = client.get(path)
            assert resp.status_code == 200
            assert resp.json()["resource_name"] == "Acme Knowledge MCP"

    s_mcp = _settings(tmp_path / "already_mcp")
    s_mcp.site_name = "Acme MCP"
    with TestClient(_app(s_mcp), base_url=s_mcp.public_url) as client:
        for path in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
            resp = client.get(path)
            assert resp.status_code == 200
            assert resp.json()["resource_name"] == "Acme MCP"


def test_oauth_authorization_server_metadata_mounted(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    with TestClient(_app(s), base_url=s.public_url) as client:
        resp = client.get("/.well-known/oauth-authorization-server")
        assert resp.status_code == 200
        data = resp.json()
        assert data["issuer"] == "http://127.0.0.1:8765"
        assert data["authorization_endpoint"] == "http://127.0.0.1:8765/oauth/authorize"
        assert data["token_endpoint"] == "http://127.0.0.1:8765/oauth/token"
        assert data["client_id_metadata_document_supported"] is True


def test_mcp_unauthenticated_includes_resource_metadata(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    with TestClient(_app(s), base_url=s.public_url) as client:
        resp = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert resp.status_code == 401
        www_auth = resp.headers.get("WWW-Authenticate", "")
        assert 'resource_metadata="http://127.0.0.1:8765/.well-known/oauth-protected-resource"' in www_auth


def test_builtin_oauth_routes_mounted_and_retired_routes_return_404(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    owner_session = issue_session_token(s.db_file, account_id=1, scope="owner")
    retired_calls = (
        ("GET", "/_claire_gate/enter"),
        ("GET", "/_claire_gate/check"),
        ("GET", "/api/admin/rauthy-gate"),
        ("POST", "/api/admin/rauthy-gate/open"),
        ("POST", "/api/admin/rauthy-gate/close"),
        ("GET", "/api/admin/rauthy-password-policy"),
        ("PUT", "/api/admin/rauthy-password-policy"),
        ("GET", "/api/me/security/rauthy"),
        ("GET", "/api/me/mcp/clients"),
        ("POST", "/api/me/mcp/clients/approve"),
        ("POST", "/oauth/authorize/telegram-push"),
        ("GET", "/oauth/authorize/poll"),
        ("HEAD", "/oauth/authorize/poll"),
        ("GET", "/account/tokens"),
        ("GET", "/admin/tokens"),
        ("GET", "/settings/tokens"),
    )
    with TestClient(_app(s), base_url=s.public_url) as client:
        client.cookies.set("claire_session", owner_session)
        for method, path in retired_calls:
            resp = client.request(method, path, headers={"Origin": "http://127.0.0.1:8765", "Sec-Fetch-Site": "same-origin"}, follow_redirects=False)
            assert resp.status_code == 404, f"{method} {path} returned {resp.status_code}"
        grants_resp = client.get("/api/v1/me/oauth/grants")
        assert grants_resp.status_code == 200
        assert grants_resp.json()["grants"] == []
