"""Route and JIT-role tests for Rauthy admin console gate (`/api/admin/rauthy-gate*`, `/_claire_gate/*`)."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from starlette.testclient import TestClient

from claire.accounts import rauthy_ops
from claire.api import server
from claire.api.accounts_routes import rauthy_gate
from claire.api.principal import STEP_UP_WINDOW_SECONDS
from claire.core.config import Settings
from claire.store import accounts as accounts_store
from claire.store import auth_db
from claire.store import db as dbm
from claire.store.secrets import reset_secret_service

PUBLIC_URL = "http://127.0.0.1:8765"
RAUTHY_INTERNAL_URL = "http://rauthy:8080"
RAUTHY_PUBLIC_BASE = "https://auth.claire.test"
PASSWORD = "correct-horse-battery-99!"


class _Client:
    def __init__(self, client: TestClient) -> None:
        self.client = client

    def request(self, method: str, path: str, *, session: str | None = None, cookies: dict[str, str] | None = None, same_origin: bool = True, **kwargs: Any):
        headers = dict(kwargs.pop("headers", {}) or {})
        cookie_pairs: list[str] = []
        if session is not None:
            cookie_pairs.append(f"claire_session={session}")
        for name, value in (cookies or {}).items():
            cookie_pairs.append(f"{name}={value}")
        if cookie_pairs:
            headers["Cookie"] = "; ".join(cookie_pairs)
        if method not in {"GET", "HEAD"} and same_origin:
            headers.setdefault("Origin", PUBLIC_URL)
            headers.setdefault("Sec-Fetch-Site", "same-origin")
        self.client.cookies.clear()
        response = self.client.request(method, path, headers=headers, follow_redirects=False, **kwargs)
        self.client.cookies.clear()
        return response


@pytest.fixture(autouse=True)
def _clean_secret_service():
    reset_secret_service()
    yield
    reset_secret_service()


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.delenv("CLAIRE_DB_PATH", raising=False)
    monkeypatch.delenv("CLAIRE_FQDN", raising=False)
    monkeypatch.delenv("CLAIRE_OAUTH_ISSUER", raising=False)
    return Settings(
        CLAIRE_DB_PATH=str(tmp_path / "claire.db"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN=PUBLIC_URL,
        CLAIRE_OAUTH_ISSUER=f"{RAUTHY_PUBLIC_BASE}/auth/v1",
    )


def _write_rauthy_ops_files(data_dir: Path) -> None:
    rauthy_dir = data_dir / "auth" / "rauthy"
    rauthy_dir.mkdir(parents=True, exist_ok=True)
    (rauthy_dir / "config.toml").write_text("[access]\nadmin_button_hide = true\n", encoding="utf-8")
    (rauthy_dir / "admin_bootstrap.json").write_text(
        json.dumps(
            {
                "admin_email": "owner@claire.test",
                "api_key_name": "claire-ops",
                "api_key_secret": "boot-secret-123",
                "pub_url": RAUTHY_PUBLIC_BASE,
            }
        ),
        encoding="utf-8",
    )


class _MockRauthyState:
    def __init__(self) -> None:
        self.user: dict[str, Any] = {
            "id": "usr-owner",
            "email": "owner@claire.test",
            "given_name": "Claire",
            "family_name": "Owner",
            "language": "en",
            "roles": ["user"],
            "groups": ["user", "claire-admins"],
            "enabled": True,
            "email_verified": True,
        }
        self.put_calls: list[dict[str, Any]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("Authorization") != "API-Key claire-ops$boot-secret-123":
            return httpx.Response(401, json={"error": "unauthorized"})
        path = request.url.path
        if path == "/auth/v1/users/usr-owner" and request.method == "GET":
            return httpx.Response(200, json=self.user)
        if path == "/auth/v1/users/usr-owner" and request.method == "PUT":
            body = json.loads(request.content.decode("utf-8"))
            self.put_calls.append(body)
            self.user.update(body)
            return httpx.Response(200, json=self.user)
        return httpx.Response(404, json={"error": f"unhandled {request.method} {path}"})

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))


def _db(settings: Settings) -> sqlite3.Connection:
    return dbm.connect_existing(settings.db_file)


def _auth(settings: Settings) -> sqlite3.Connection:
    return auth_db.connect_auth_db(auth_db.auth_db_path(settings.data_dir))


def _session(settings: Settings, account_id: int = 1, *, authenticated_ago: float = 0.0, scope: str = "owner") -> str:
    conn = _db(settings)
    try:
        return accounts_store.create_account_session(conn, account_id=account_id, scope=scope, now=time.time() - authenticated_ago)
    finally:
        conn.close()


@pytest.fixture
def gate_env(settings: Settings, monkeypatch: pytest.MonkeyPatch):
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    mock_rauthy = _MockRauthyState()
    _write_rauthy_ops_files(settings.data_dir)
    real_client_cls = httpx.Client
    monkeypatch.setattr(rauthy_ops.httpx, "Client", lambda **_kwargs: real_client_cls(transport=httpx.MockTransport(mock_rauthy.handler)))

    conn = _db(settings)
    auth = _auth(settings)
    try:
        accounts_store.AccountStore(conn).complete_setup(1, username="owner_one", display_name="Owner One")
        auth_db.set_password(auth, 1, PASSWORD, username="owner_one")
        auth_db.link_account_identity(
            auth,
            iss=f"{RAUTHY_PUBLIC_BASE}/auth/v1",
            sub="usr-owner",
            account_id=1,
            provider_id="rauthy",
            created_account=False,
        )
        cur = conn.execute(
            "INSERT INTO accounts (public_id, username, role, status, display_name, created_at, updated_at) VALUES (?, ?, 'member', 'active', ?, 100.0, 100.0)",
            (9002001, "alice_m", "Alice"),
        )
        conn.commit()
        assert cur.lastrowid is not None
        member_id = int(cur.lastrowid)
    finally:
        auth.close()
        conn.close()

    with TestClient(app, base_url=PUBLIC_URL) as tc:
        yield _Client(tc), settings, mock_rauthy, member_id


def test_rauthy_admin_gate_access_handoff_and_jit_revocation(gate_env: Any) -> None:
    client, settings, mock_rauthy, member_id = gate_env
    gate_cookie_name = rauthy_gate.gate_cookie_name(False)

    # a. Check endpoint fails closed without a valid gate cookie.
    assert client.request("GET", "/_claire_gate/check").status_code == 401
    assert client.request("GET", "/_claire_gate/check", cookies={gate_cookie_name: "bogus-token"}).status_code == 401

    # b. Non-admin member sees 404 on admin gate management APIs.
    member_session = _session(settings, member_id)
    assert client.request("GET", "/api/admin/rauthy-gate", session=member_session).status_code == 404
    assert client.request("POST", "/api/admin/rauthy-gate/open", session=member_session).status_code == 404
    assert client.request("POST", "/api/admin/rauthy-gate/close", session=member_session).status_code == 404

    # c. Stale admin session requires recent step-up auth before opening the gate.
    stale_admin = _session(settings, 1, authenticated_ago=STEP_UP_WINDOW_SECONDS + 60)
    stale_resp = client.request("POST", "/api/admin/rauthy-gate/open", session=stale_admin)
    assert stale_resp.status_code == 401
    assert stale_resp.json()["error"] == "reauth_required"
    assert "rauthy_admin" not in mock_rauthy.user["roles"]

    # d. Cross-origin POST is rejected with 403.
    fresh_admin = _session(settings, 1)
    assert client.request("POST", "/api/admin/rauthy-gate/open", session=fresh_admin, same_origin=False).status_code == 403

    # Verify GET /admin/idp renders cleanly while the gate is closed.
    closed_page = client.request("GET", "/admin/idp", session=fresh_admin)
    assert closed_page.status_code == 200
    assert 'id="admin-rauthy-gate-launch" hidden' in closed_page.text

    # e. Opening the gate grants JIT rauthy_admin role and returns a one-time handoff URL.
    opened = client.request("POST", "/api/admin/rauthy-gate/open", session=fresh_admin)
    assert opened.status_code == 200
    opened_body = opened.json()
    assert opened_body["open"] is True
    assert opened_body["enter_url"].startswith(f"{RAUTHY_PUBLIC_BASE}/_claire_gate/enter?token=")
    assert opened_body["admin_url"] == f"{RAUTHY_PUBLIC_BASE}/auth/v1/admin"
    assert "rauthy_admin" in mock_rauthy.user["roles"]

    status_open = client.request("GET", "/api/admin/rauthy-gate", session=fresh_admin)
    assert status_open.status_code == 200 and status_open.json()["open"] is True
    assert status_open.json()["admin_url"] == f"{RAUTHY_PUBLIC_BASE}/auth/v1/admin"

    # Verify GET /admin/idp renders cleanly while the gate is open.
    open_page = client.request("GET", "/admin/idp", session=fresh_admin)
    assert open_page.status_code == 200
    assert f'id="admin-rauthy-gate-launch" href="{RAUTHY_PUBLIC_BASE}/auth/v1/admin"' in open_page.text

    # f. Redeeming the handoff token sets the HTTP-only gate cookie and redirects to /auth/v1/admin.
    token = opened_body["enter_url"].split("?token=", 1)[1]
    enter_resp = client.request("GET", f"/_claire_gate/enter?token={token}")
    assert enter_resp.status_code == 303
    assert enter_resp.headers["location"] == "/auth/v1/admin"
    assert enter_resp.headers["cache-control"] == "no-store"
    assert enter_resp.headers["referrer-policy"] == "no-referrer"
    gate_cookie = enter_resp.cookies.get(gate_cookie_name)
    assert gate_cookie

    # g. Replaying the one-time handoff token is rejected with 404.
    assert client.request("GET", f"/_claire_gate/enter?token={token}").status_code == 404

    # h. Internal check endpoint accepts the valid gate cookie.
    assert client.request("GET", "/_claire_gate/check", cookies={gate_cookie_name: gate_cookie}).status_code == 204

    # i. Closing the gate revokes both the gate cookie validity and the JIT rauthy_admin role.
    closed = client.request("POST", "/api/admin/rauthy-gate/close", session=fresh_admin)
    assert closed.status_code == 200
    assert closed.json()["open"] is False
    assert "rauthy_admin" not in mock_rauthy.user["roles"]
    assert client.request("GET", "/_claire_gate/check", cookies={gate_cookie_name: gate_cookie}).status_code == 401

    # j. Logging out revokes any active gate bound to that admin session and strips JIT rauthy_admin.
    opened2 = client.request("POST", "/api/admin/rauthy-gate/open", session=fresh_admin)
    assert opened2.status_code == 200 and "rauthy_admin" in mock_rauthy.user["roles"]
    token2 = opened2.json()["enter_url"].split("?token=", 1)[1]
    gate_cookie2 = client.request("GET", f"/_claire_gate/enter?token={token2}").cookies.get(gate_cookie_name)
    assert gate_cookie2
    assert client.request("GET", "/_claire_gate/check", cookies={gate_cookie_name: gate_cookie2}).status_code == 204
    logout_resp = client.request("POST", "/logout", session=fresh_admin)
    assert logout_resp.status_code == 303
    assert "rauthy_admin" not in mock_rauthy.user["roles"]
    assert client.request("GET", "/_claire_gate/check", cookies={gate_cookie_name: gate_cookie2}).status_code == 401

    # k. Expired gates revoke JIT rauthy_admin when checked.
    fresh_admin2 = _session(settings, 1)
    opened3 = client.request("POST", "/api/admin/rauthy-gate/open", session=fresh_admin2)
    assert opened3.status_code == 200 and "rauthy_admin" in mock_rauthy.user["roles"]
    token3 = opened3.json()["enter_url"].split("?token=", 1)[1]
    gate_cookie3 = client.request("GET", f"/_claire_gate/enter?token={token3}").cookies.get(gate_cookie_name)
    assert gate_cookie3
    auth = _auth(settings)
    try:
        auth.execute("UPDATE rauthy_admin_gates SET expires_at = 1.0")
        auth.commit()
    finally:
        auth.close()
    assert client.request("GET", "/_claire_gate/check", cookies={gate_cookie_name: gate_cookie3}).status_code == 401
    assert "rauthy_admin" not in mock_rauthy.user["roles"]
