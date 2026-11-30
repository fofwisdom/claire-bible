"""Contract tests for RC4 OAuth 2.1 Authorization Server retirement and RFC 9728 Protected Resource Metadata."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from starlette.testclient import TestClient

from claire.api import server
from claire.store import db as dbm
from tests.auth_helpers import issue_oauth_token, issue_session_token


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
    oauth_issuer: str = ""
    telegram_bot_token: str = ""
    telegram_owner_chat_id: int = 0
    allowed_user_ids: set[int] | None = None

    def __post_init__(self) -> None:
        if self.allowed_user_ids is None:
            self.allowed_user_ids = set()


class StubService:
    def __init__(self) -> None:
        self.provider = SimpleNamespace(name="stub")


def _settings(tmp_path: Path, *, oauth_issuer: str = "") -> StubSettings:
    db_file = tmp_path / "test.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    conn.close()
    return StubSettings(
        db_file=db_file,
        data_dir=tmp_path / "data",
        oauth_issuer=oauth_issuer,
    )


def _app(s: StubSettings):
    return server.create_app(s, StubService())


def test_oauth_protected_resource_metadata_without_issuer(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    with TestClient(_app(s), base_url=s.public_url) as client:
        for method in ("GET", "HEAD"):
            resp = client.request(method, "/.well-known/oauth-protected-resource")
            assert resp.status_code == 200
            if method == "GET":
                data = resp.json()
                assert data["resource"] == "http://127.0.0.1:8765/mcp"
                assert data["authorization_servers"] == []
                assert data["scopes_supported"] == ["readonly", "write"]
                assert "header" in data["bearer_methods_supported"]


def test_oauth_protected_resource_metadata_advertises_external_issuer(tmp_path: Path) -> None:
    s = _settings(tmp_path, oauth_issuer="https://id.claire.example/auth/v1")
    with TestClient(_app(s), base_url=s.public_url) as client:
        resp = client.get("/.well-known/oauth-protected-resource")
        assert resp.status_code == 200
        data = resp.json()
        assert data["resource"] == "http://127.0.0.1:8765/mcp"
        assert data["authorization_servers"] == ["https://id.claire.example/auth/v1"]
        assert data["scopes_supported"] == ["readonly", "write"]


def test_mcp_unauthenticated_includes_resource_metadata(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    with TestClient(_app(s), base_url=s.public_url) as client:
        resp = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert resp.status_code == 401
        www_auth = resp.headers.get("WWW-Authenticate", "")
        assert 'resource_metadata="http://127.0.0.1:8765/.well-known/oauth-protected-resource"' in www_auth


def test_retired_oauth_authorization_server_routes_return_404(tmp_path: Path) -> None:
    s = _settings(tmp_path, oauth_issuer="https://id.claire.example/auth/v1")
    owner_session = issue_session_token(s.db_file, account_id=1, scope="owner")
    retired_calls = (
        ("GET", "/.well-known/oauth-authorization-server"),
        ("HEAD", "/.well-known/oauth-authorization-server"),
        ("POST", "/oauth/register"),
        ("GET", "/oauth/authorize"),
        ("HEAD", "/oauth/authorize"),
        ("POST", "/oauth/authorize"),
        ("POST", "/oauth/token"),
        ("POST", "/oauth/revoke"),
        ("POST", "/oauth/device_authorization"),
        ("GET", "/device"),
        ("HEAD", "/device"),
        ("POST", "/device"),
        ("GET", "/api/me/oauth/grants"),
        ("HEAD", "/api/me/oauth/grants"),
        ("POST", "/api/me/oauth/grants"),
        ("DELETE", "/api/me/oauth/grants"),
        ("GET", "/api/v1/me/oauth/grants"),
        ("HEAD", "/api/v1/me/oauth/grants"),
        ("DELETE", "/api/v1/me/oauth/grants"),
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


def test_legacy_opaque_oauth_token_rejected_when_external_issuer_configured(tmp_path: Path) -> None:
    s = _settings(tmp_path, oauth_issuer="https://id.claire.example/auth/v1")
    legacy_tok = issue_oauth_token(s.db_file, account_id=1, scope="write")
    headers = {"Authorization": f"Bearer {legacy_tok}"}
    with TestClient(_app(s), base_url=s.public_url) as client:
        mcp_resp = client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert mcp_resp.status_code == 401
        api_resp = client.post("/api/v1/kbs", headers=headers, json={"label": "Blocked KB"})
        assert api_resp.status_code == 404
