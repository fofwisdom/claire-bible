"""Route and JIT-role tests for Rauthy admin console gate (`/api/admin/rauthy-gate*`, `/_claire_gate/*`)."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from unittest.mock import AsyncMock

import httpx
import pytest
from starlette.testclient import TestClient

from claire.accounts import rauthy_ops
from claire.api import server
from claire.api.accounts_routes import idp, rauthy_gate
from claire.api.oidc import ExternalIdentity, IdpProviderMeta, OidcClient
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
        self.password_policy: dict[str, Any] | None = None
        self.password_policy_status = 200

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
        if path == "/auth/v1/password_policy" and request.method == "PUT":
            if self.password_policy_status != 200:
                return httpx.Response(self.password_policy_status, json={"error": "refused"})
            self.password_policy = json.loads(request.content.decode("utf-8"))
            return httpx.Response(200, json={k: v for k, v in self.password_policy.items() if v is not None})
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


def _open_and_sign_in(client: _Client, session: str) -> tuple[dict[str, Any], str]:
    """Open the gate, then follow the sign-in round trip at Rauthy back to the callback of Claire. Return the answer of the open request and the one-time handoff token of the callback redirect."""
    opened = client.request("POST", "/api/admin/rauthy-gate/open", session=session)
    assert opened.status_code == 200, opened.text
    body = opened.json()
    state_key = opened.cookies.get(idp.OIDC_COOKIE_NAME)
    next_value = opened.cookies.get(idp.OIDC_NEXT_COOKIE_NAME)
    assert state_key and next_value and next_value.startswith(f"{state_key}|gate:")
    state = body["launch_url"].split("state=", 1)[1]
    callback = client.request(
        "GET",
        f"/auth/oidc/rauthy/callback?code=mock-code&state={state}",
        session=session,
        cookies={idp.OIDC_COOKIE_NAME: state_key, idp.OIDC_NEXT_COOKIE_NAME: next_value},
    )
    assert callback.status_code == 303, callback.text
    location = callback.headers["location"]
    assert location.startswith(f"{RAUTHY_PUBLIC_BASE}/_claire_gate/enter?token=")
    return body, location.split("?token=", 1)[1]


@pytest.fixture
def gate_env(settings: Settings, monkeypatch: pytest.MonkeyPatch):
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    mock_rauthy = _MockRauthyState()
    _write_rauthy_ops_files(settings.data_dir)
    auth_db.save_idp_providers(
        settings.data_dir,
        [
            IdpProviderMeta(
                id="rauthy",
                type="oidc",
                display_name="Rauthy",
                client_id="claire",
                enabled=True,
                allow_signup=False,
                issuer=f"{RAUTHY_PUBLIC_BASE}/auth/v1",
                scopes=("openid", "email", "profile", "offline_access"),
                client_secret="claire-client-secret",
                reauth_max_age=0,
                reauth_session="same",
            )
        ],
    )
    # The OIDC client of the Rauthy IdP entry: the authorization URL, the token exchange, and the ID token check (the sign-in round trip of the gate).
    monkeypatch.setattr(OidcClient, "create_authorization_url", AsyncMock(side_effect=lambda **kw: f"{RAUTHY_PUBLIC_BASE}/auth/v1/oidc/authorize?state={kw['state']}"))
    monkeypatch.setattr(OidcClient, "exchange_code", AsyncMock(return_value={"id_token": "mock.jwt.token"}))
    monkeypatch.setattr(OidcClient, "verify_id_token", AsyncMock(return_value=ExternalIdentity(iss=f"{RAUTHY_PUBLIC_BASE}/auth/v1", sub="usr-owner", email="owner@claire.test", email_verified=True, display_name="Owner")))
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

    # e. Opening the gate grants JIT rauthy_admin role and returns the sign-in round trip at Rauthy. Its callback gives the one-time handoff URL on the Rauthy host.
    opened_body, token = _open_and_sign_in(client, fresh_admin)
    assert opened_body["open"] is True
    assert opened_body["launch_url"].startswith(f"{RAUTHY_PUBLIC_BASE}/auth/v1/oidc/authorize?")
    assert "enter_url" not in opened_body and "gate_id" not in opened_body and "session_nonce" not in opened_body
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
    _, token2 = _open_and_sign_in(client, fresh_admin)
    assert "rauthy_admin" in mock_rauthy.user["roles"]
    gate_cookie2 = client.request("GET", f"/_claire_gate/enter?token={token2}").cookies.get(gate_cookie_name)
    assert gate_cookie2
    assert client.request("GET", "/_claire_gate/check", cookies={gate_cookie_name: gate_cookie2}).status_code == 204
    logout_resp = client.request("POST", "/logout", session=fresh_admin)
    assert logout_resp.status_code == 303
    assert "rauthy_admin" not in mock_rauthy.user["roles"]
    assert client.request("GET", "/_claire_gate/check", cookies={gate_cookie_name: gate_cookie2}).status_code == 401

    # k. Expired gates revoke JIT rauthy_admin when checked.
    fresh_admin2 = _session(settings, 1)
    _, token3 = _open_and_sign_in(client, fresh_admin2)
    assert "rauthy_admin" in mock_rauthy.user["roles"]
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


def _start_only(client: _Client, session: str) -> tuple[str, str, str]:
    opened = client.request("POST", "/api/admin/rauthy-gate/open", session=session)
    assert opened.status_code == 200, opened.text
    return opened.cookies[idp.OIDC_COOKIE_NAME], opened.cookies[idp.OIDC_NEXT_COOKIE_NAME], opened.json()["launch_url"].split("state=", 1)[1]


def _callback(client: _Client, session: str | None, state_key: str, next_value: str, state: str):
    return client.request("GET", f"/auth/oidc/rauthy/callback?code=mock-code&state={state}", session=session, cookies={idp.OIDC_COOKIE_NAME: state_key, idp.OIDC_NEXT_COOKIE_NAME: next_value})


def test_rauthy_gate_sign_in_callback_refuses_other_sessions_closed_gates_and_other_identities(gate_env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    client, settings, mock_rauthy, _member_id = gate_env
    admin = _session(settings, 1)

    # a. The callback in a different administrator session gives no handoff: the gate belongs to the session that opened it.
    state_key, next_value, state = _start_only(client, admin)
    other_admin = _session(settings, 1)
    refused = _callback(client, other_admin, state_key, next_value, state)
    assert refused.status_code == 403
    assert "_claire_gate/enter" not in refused.headers.get("location", "")

    # b. A gate closed during the round trip gives no handoff.
    state_key, next_value, state = _start_only(client, admin)
    assert client.request("POST", "/api/admin/rauthy-gate/close", session=admin).status_code == 200
    assert _callback(client, admin, state_key, next_value, state).status_code == 403

    # c. An identity at Rauthy that is not the link of the account gives no handoff.
    state_key, next_value, state = _start_only(client, admin)
    monkeypatch.setattr(OidcClient, "verify_id_token", AsyncMock(return_value=ExternalIdentity(iss=f"{RAUTHY_PUBLIC_BASE}/auth/v1", sub="usr-someone-else", email="x@claire.test", email_verified=True, display_name="X")))
    assert _callback(client, admin, state_key, next_value, state).status_code == 403

    # d. A next cookie of a different state key is not a gate binding.
    monkeypatch.setattr(OidcClient, "verify_id_token", AsyncMock(return_value=ExternalIdentity(iss=f"{RAUTHY_PUBLIC_BASE}/auth/v1", sub="usr-owner", email="owner@claire.test", email_verified=True, display_name="Owner")))
    state_key, next_value, state = _start_only(client, admin)
    forged = "other-key|gate:" + next_value.split("|gate:", 1)[1]
    assert _callback(client, admin, state_key, forged, state).status_code == 400

    # e. The handoff of a successful round trip is one-time: a second callback for the same entered gate gives none.
    state_key, next_value, state = _start_only(client, admin)
    ok = _callback(client, admin, state_key, next_value, state)
    assert ok.status_code == 303
    token = ok.headers["location"].split("?token=", 1)[1]
    assert client.request("GET", f"/_claire_gate/enter?token={token}").status_code == 303
    gate_id = next_value.split("|gate:", 1)[1]
    conn = _db(settings)
    auth = _auth(settings)
    try:
        nonce = accounts_store.session_nonce(conn, admin)
        assert nonce
        assert auth_db.reissue_rauthy_admin_gate_handoff(auth, gate_id=gate_id, account_id=1, session_nonce=nonce) is None
    finally:
        auth.close()
        conn.close()


def test_rauthy_gate_open_revokes_the_grant_when_the_sign_in_cannot_start(gate_env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from claire.api.oidc import OidcDiscoveryError

    client, settings, mock_rauthy, _member_id = gate_env
    admin = _session(settings, 1)
    monkeypatch.setattr(OidcClient, "create_authorization_url", AsyncMock(side_effect=OidcDiscoveryError("discovery down")))
    resp = client.request("POST", "/api/admin/rauthy-gate/open", session=admin)
    assert resp.status_code == 502
    assert resp.json()["error"] == "idp_unavailable"
    assert "rauthy_admin" not in mock_rauthy.user["roles"]
    auth = _auth(settings)
    try:
        assert auth_db.list_active_rauthy_admin_gates(auth, account_id=1) == []
    finally:
        auth.close()


def test_rauthy_password_policy_routes_show_save_and_guard(gate_env: Any) -> None:
    client, settings, mock_rauthy, member_id = gate_env
    path = "/api/admin/rauthy-password-policy"
    admin = _session(settings, 1)
    default = rauthy_ops.DEFAULT_RAUTHY_PASSWORD_POLICY

    # A server without a record: the state and the form show the first-deployment default, with the notice.
    state = client.request("GET", path, session=admin)
    assert state.status_code == 200
    assert state.json() == {"available": True, "recorded": False, "policy": None, "default": default, "ranges": state.json()["ranges"]}
    assert state.json()["ranges"]["length_min"] == [auth_db.MIN_PASSWORD_LENGTH, 128]
    page = client.request("GET", "/admin/idp", session=admin).text
    assert 'id="admin-rauthy-password-policy"' in page
    assert 'id="admin-rauthy-password-policy-unrecorded"' in page and 'id="admin-rauthy-password-policy-unrecorded" hidden' not in page
    assert 'name="include_upper_case" class="pref-input" value="1" min="0" max="32"' in page
    assert 'name="not_recently_used" class="pref-input" value="2" min="0" max="10"' in page
    assert 'name="valid_days" class="pref-input" value="0" min="0" max="3650"' in page

    # Guards: member 404, old sign-in 401, other origin 403.
    member = _session(settings, member_id)
    assert client.request("GET", path, session=member).status_code == 404
    assert client.request("PUT", path, session=member, json={"policy": default}).status_code == 404
    stale = _session(settings, 1, authenticated_ago=STEP_UP_WINDOW_SECONDS + 60)
    assert client.request("PUT", path, session=stale, json={"policy": default}).json()["error"] == "reauth_required"
    assert client.request("PUT", path, session=admin, same_origin=False, json={"policy": default}).status_code == 403
    assert mock_rauthy.password_policy is None

    # A value out of range: 400 with the field, and no request to Rauthy.
    bad = client.request("PUT", path, session=admin, json={"policy": {**default, "not_recently_used": 11}})
    assert (bad.status_code, bad.json()) == (400, {"error": "invalid_password_policy", "field": "not_recently_used"})
    assert mock_rauthy.password_policy is None

    # A refusal of Rauthy: 502, and no record.
    mock_rauthy.password_policy_status = 400
    assert client.request("PUT", path, session=admin, json={"policy": default}).status_code == 502
    mock_rauthy.password_policy_status = 200
    assert client.request("GET", path, session=admin).json()["recorded"] is False

    # A save gives the policy to Rauthy, records it, and writes an audit row. 0 switches an optional rule off.
    wanted = {"length_min": 14, "length_max": 100, "include_lower_case": 1, "include_upper_case": 2, "include_digits": 1, "include_special": 0, "valid_days": 0, "not_recently_used": 3}
    stored = {**wanted, "include_special": None, "valid_days": None}
    saved = client.request("PUT", path, session=admin, json={"policy": wanted})
    assert saved.status_code == 200, saved.text
    assert saved.json()["ok"] is True and saved.json()["recorded"] is True and saved.json()["policy"] == stored
    assert mock_rauthy.password_policy == stored
    assert client.request("GET", path, session=admin).json()["policy"] == stored
    page = client.request("GET", "/admin/idp", session=admin).text
    assert 'id="admin-rauthy-password-policy-unrecorded" hidden' in page
    assert 'name="include_upper_case" class="pref-input" value="2"' in page
    auth = _auth(settings)
    try:
        row = auth.execute("SELECT actor_account_id, detail_json FROM admin_audit WHERE action = 'admin.rauthy_password_policy.update'").fetchone()
    finally:
        auth.close()
    assert row is not None and int(row[0]) == 1 and json.loads(row[1])["policy"] == stored
