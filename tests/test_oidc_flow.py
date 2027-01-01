"""Comprehensive test suite for OIDC IdP authentication flows (design §12, §13.3).

Tests:
1. Login with linked identity succeeds.
2. Login with unlinked identity fails with "invite required" / 403 without creating account.
3. Account linking via POST /api/me/identities/oidc/{id}/start with step-up auth -> identity is linked and can log in.
4. Unlink identity -> verify safety check prevents removing last credential.
5. Invite signup: /auth/oidc/{id}/start?invite={code} -> callback validates invite without decrementing uses_count -> /auth/oidc/signup final submission atomically decrements uses_count, creates account, links identity, and logs in.
6. Simultaneous invite completion: ensure atomic protection works.
7. Admin IdP management: GET/PUT /api/admin/idp and HTML page.
8. End-to-end (E2E) lifecycle test: invite signup, login, secondary IdP link with step-up, logout, and login via secondary IdP.
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, patch

import pytest
from starlette.testclient import TestClient

from claire.api import security, server
from claire.api.oidc import ExternalIdentity, IdpProviderMeta, OidcClient
from claire.store import accounts as accounts_store
from claire.store import auth_db
from claire.store import db as dbm

PUBLIC_URL = "http://127.0.0.1:8765"
ADMIN_PASSWORD = "AdminPassword123!"
MEMBER_PASSWORD = "MemberPassword123!"


@dataclass
class _Settings:
    db_file: Path
    data_dir: Path
    environment: str = "development"
    public_url: str = PUBLIC_URL
    cors_allowed_origins: str = ""


@pytest.fixture(autouse=True)
def _clean_oidc_env(monkeypatch):
    for key in list(os.environ):
        if key.startswith("CLAIRE_"):
            monkeypatch.delenv(key, raising=False)
    # The status check that a logout token starts waits for the IdP in production; a mocked IdP needs no wait.
    monkeypatch.setattr("claire.api.accounts_routes.idp_status.IDP_LOGOUT_CHECK_DELAY_SECONDS", 0.0)
    from claire.api import oauth

    with oauth._RATE_LOCK:
        oauth._PUBLIC_ENDPOINT_WINDOWS.clear()
    yield


@pytest.fixture
def test_env(tmp_path: Path):
    settings = _Settings(db_file=tmp_path / "claire.db", data_dir=tmp_path)

    # Initialize claire.db
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        store = accounts_store.AccountStore(conn)
        store.complete_setup(1, username="admin_master", display_name="Admin Master")
        store.set_setting("mode", "network", updated_by=1)
    finally:
        conn.close()

    # Initialize auth.db
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(settings.data_dir))
    try:
        auth_db.set_password(auth_conn, 1, ADMIN_PASSWORD, username="admin_master")
    finally:
        auth_conn.close()

    # Save IdP providers
    auth_db.save_idp_providers(
        settings.data_dir,
        [
            IdpProviderMeta(
                id="google",
                type="oidc",
                display_name="Google Workspace",
                client_id="mock-google-client-id",
                enabled=True,
                allow_signup=True,
                issuer="https://accounts.google.com",
                scopes=("openid", "email", "profile"),
                client_secret="mock-google-secret",
                reauth_max_age=0,
                reauth_session="same",
            ),
            IdpProviderMeta(
                id="keycloak",
                type="oidc",
                display_name="Company Keycloak",
                client_id="mock-keycloak-client-id",
                enabled=True,
                allow_signup=True,
                issuer="https://keycloak.example.com/realms/claire",
                scopes=("openid", "email", "profile"),
                client_secret="mock-keycloak-secret",
            ),
        ],
    )

    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    client = TestClient(app, base_url=PUBLIC_URL, cookies={})
    return SimpleNamespace(settings=settings, app=app, client=client)


def _google_digest() -> str:
    """The `signup_entry_digest` of the `google` IdP entry of the fixture: the value that the callback puts into a signup token."""
    from claire.api.accounts_routes.idp import signup_entry_digest

    return signup_entry_digest(IdpProviderMeta(id="google", type="oidc", display_name="Google Workspace", client_id="mock-google-client-id", enabled=True, allow_signup=True, issuer="https://accounts.google.com"))


# The part of a token response that makes it an offline grant (XA14, XM6): a refresh token, and `offline_access` in the granted scopes.
_OFFLINE = {"refresh_token": "offline-refresh-token", "scope": "openid email profile offline_access"}


def _pending_grant(settings, grant: str | None = "offline-refresh-token") -> str:
    """Keep the tokens of an IdP sign-in on the server, as the callback does, and return the key for the signup token."""
    from claire.store.secrets import get_secret_service

    key = secrets.token_urlsafe(16)
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(settings.data_dir))
    try:
        auth_db.save_pending_signup(auth_conn, key, {"id_token": "", "sid": None, "grant": grant}, expires_at=time.time() + 600, secret_service=get_secret_service(Path(settings.data_dir) / "auth" / "master.key"))
    finally:
        auth_conn.close()
    return key


def _post_signup(client, token: str, body: Any):
    """Submit the IdP signup form as a JSON client. The signup token goes in the cookie `claire_oidc_signup`, as the callback sets it."""
    client.cookies.set("claire_oidc_signup", token)
    return client.post("/auth/oidc/signup", json=body, headers={"Origin": PUBLIC_URL, "Sec-Fetch-Site": "same-origin", "Accept": "application/json"}, follow_redirects=False)


def _login_admin(env) -> str:
    resp = env.client.post(
        "/login",
        data={"username": "admin_master", "password": ADMIN_PASSWORD},
        headers={"Origin": PUBLIC_URL, "Sec-Fetch-Site": "same-origin"},
        follow_redirects=False,
    )
    assert resp.status_code in (302, 303)
    return env.client.cookies.get("claire_session", "")


# 1. Login with linked identity succeeds -----------------------------------------


def test_login_with_linked_identity_succeeds(test_env):
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        auth_db.link_account_identity(
            auth_conn,
            iss="https://accounts.google.com",
            sub="google_sub_101",
            account_id=1,
            provider_id="google",
            created_account=False,
        )
    finally:
        auth_conn.close()

    with patch.object(OidcClient, "create_authorization_url", new_callable=AsyncMock) as mock_auth_url, \
         patch.object(OidcClient, "exchange_code", new_callable=AsyncMock) as mock_exchange, \
         patch.object(OidcClient, "verify_id_token", new_callable=AsyncMock) as mock_verify:

        mock_auth_url.return_value = "https://accounts.google.com/o/oauth2/v2/auth?state=mock_state"
        mock_exchange.return_value = {"id_token": "mock.jwt.token", **_OFFLINE}
        mock_verify.return_value = ExternalIdentity(
            iss="https://accounts.google.com",
            sub="google_sub_101",
            email="admin@example.com",
            email_verified=True,
            display_name="Admin Master",
        )

        # 1. Start login
        resp_start = test_env.client.get("/auth/oidc/google/start", follow_redirects=False)
        assert resp_start.status_code == 302
        assert resp_start.headers["location"] == "https://accounts.google.com/o/oauth2/v2/auth?state=mock_state"
        state_cookie = test_env.client.cookies.get("claire_oidc_state")
        assert state_cookie is not None

        # Extract state parameter from auth_db
        auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
        row = auth_conn.execute("SELECT state FROM oidc_states WHERE key = ?", (state_cookie,)).fetchone()
        auth_conn.close()
        saved_state = row["state"]

        # 2. Callback
        resp_cb = test_env.client.get(
            f"/auth/oidc/google/callback?state={saved_state}&code=mock_code",
            follow_redirects=False,
        )
        assert resp_cb.status_code == 302
        assert resp_cb.headers["location"] == "/@admin_master/"
        session_cookie = test_env.client.cookies.get("claire_session")
        assert session_cookie is not None

        # 3. Verify logged-in principal
        resp_me = test_env.client.get("/api/me")
        assert resp_me.status_code == 200
        assert resp_me.json()["username"] == "admin_master"


# 2. Login with unlinked identity fails with invite required ---------------------


def test_login_with_unlinked_identity_fails_with_invite_required(test_env):
    with patch.object(OidcClient, "create_authorization_url", new_callable=AsyncMock) as mock_auth_url, \
         patch.object(OidcClient, "exchange_code", new_callable=AsyncMock) as mock_exchange, \
         patch.object(OidcClient, "verify_id_token", new_callable=AsyncMock) as mock_verify:

        mock_auth_url.return_value = "https://accounts.google.com/o/oauth2/v2/auth?state=mock_state"
        mock_exchange.return_value = {"id_token": "mock.jwt.token", **_OFFLINE}
        mock_verify.return_value = ExternalIdentity(
            iss="https://accounts.google.com",
            sub="unlinked_sub_999",
            email="stranger@example.com",
            email_verified=True,
            display_name="Stranger",
        )

        resp_start = test_env.client.get("/auth/oidc/google/start", follow_redirects=False)
        assert resp_start.status_code == 302
        state_cookie = test_env.client.cookies.get("claire_oidc_state")

        auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
        row = auth_conn.execute("SELECT state FROM oidc_states WHERE key = ?", (state_cookie,)).fetchone()
        auth_conn.close()
        saved_state = row["state"]

        resp_cb = test_env.client.get(
            f"/auth/oidc/google/callback?state={saved_state}&code=mock_code",
            follow_redirects=False,
        )
        assert resp_cb.status_code == 403
        assert "초대가 필요합니다" in resp_cb.text or "invite required" in resp_cb.text

        # Verify no account created
        conn = dbm.connect_existing(test_env.settings.db_file)
        store = accounts_store.AccountStore(conn)
        accounts = store.list_accounts()
        conn.close()
        assert len(accounts) == 1  # Only admin_master


# 3. Account linking with step-up auth -------------------------------------------


def test_account_linking_with_step_up_auth(test_env):
    _login_admin(test_env)

    # 1. Step-up auth required: reauth first
    resp_reauth = test_env.client.post(
        "/api/auth/reauth",
        json={"password": ADMIN_PASSWORD},
        headers={"Origin": PUBLIC_URL, "Sec-Fetch-Site": "same-origin"},
    )
    assert resp_reauth.status_code == 200

    with patch.object(OidcClient, "create_authorization_url", new_callable=AsyncMock) as mock_auth_url, \
         patch.object(OidcClient, "exchange_code", new_callable=AsyncMock) as mock_exchange, \
         patch.object(OidcClient, "verify_id_token", new_callable=AsyncMock) as mock_verify:

        mock_auth_url.return_value = "https://accounts.google.com/o/oauth2/v2/auth?state=mock_state"
        mock_exchange.return_value = {"id_token": "mock.jwt.token", **_OFFLINE}
        mock_verify.return_value = ExternalIdentity(
            iss="https://accounts.google.com",
            sub="google_sub_linked_202",
            email="admin@google.test",
            email_verified=True,
            display_name="Admin Linked",
        )

        resp_start = test_env.client.post(
            "/api/me/identities/oidc/google/start",
            headers={"Origin": PUBLIC_URL, "Sec-Fetch-Site": "same-origin"},
        )
        assert resp_start.status_code == 200
        data = resp_start.json()
        assert "authorization_url" in data
        state_cookie = test_env.client.cookies.get("claire_oidc_state")
        assert state_cookie is not None

        auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
        row = auth_conn.execute("SELECT state, purpose, account_id FROM oidc_states WHERE key = ?", (state_cookie,)).fetchone()
        auth_conn.close()
        assert row["purpose"] == "link"
        assert row["account_id"] == 1
        saved_state = row["state"]

        # Callback executes linking
        resp_cb = test_env.client.get(
            f"/auth/oidc/google/callback?state={saved_state}&code=mock_code",
            follow_redirects=False,
        )
        assert resp_cb.status_code == 302
        assert "/account/security?notice=identity_linked" in resp_cb.headers["location"]

        # Check listed identities
        resp_identities = test_env.client.get("/api/me/identities")
        assert resp_identities.status_code == 200
        identities = resp_identities.json()
        assert len(identities) == 1
        assert identities[0]["iss"] == "https://accounts.google.com"
        assert identities[0]["sub"] == "google_sub_linked_202"

        # Logout
        test_env.client.post("/logout", headers={"Origin": PUBLIC_URL, "Sec-Fetch-Site": "same-origin"})

        # Login via newly linked Google IdP
        resp_login_start = test_env.client.get("/auth/oidc/google/start", follow_redirects=False)
        new_state_cookie = test_env.client.cookies.get("claire_oidc_state")
        auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
        row2 = auth_conn.execute("SELECT state FROM oidc_states WHERE key = ?", (new_state_cookie,)).fetchone()
        auth_conn.close()

        resp_login_cb = test_env.client.get(
            f"/auth/oidc/google/callback?state={row2['state']}&code=mock_code",
            follow_redirects=False,
        )
        assert resp_login_cb.status_code == 302
        assert resp_login_cb.headers["location"] == "/@admin_master/"


# 4. Unlink identity and last credential safety ----------------------------------


def test_unlink_identity_and_last_credential_safety(test_env):
    _login_admin(test_env)
    test_env.client.post("/api/auth/reauth", json={"password": ADMIN_PASSWORD}, headers={"Origin": PUBLIC_URL, "Sec-Fetch-Site": "same-origin"})

    # Link an identity
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        auth_db.link_account_identity(
            auth_conn,
            iss="https://accounts.google.com",
            sub="sub_to_unlink",
            account_id=1,
            provider_id="google",
            created_account=False,
        )
    finally:
        auth_conn.close()

    # Admin has password, so unlinking should succeed
    resp_del = test_env.client.delete(
        "/api/me/identities/oidc/google",
        headers={"Origin": PUBLIC_URL, "Sec-Fetch-Site": "same-origin"},
    )
    assert resp_del.status_code == 200
    assert resp_del.json()["ok"] is True

    # Now create a member account with NO password and ONE linked identity
    conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        cur = conn.execute(
            "INSERT INTO accounts (public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) "
            "VALUES (123456789, 'nopw_user', 'member', 'active', 'No PW', 0, 1000, 1000, 1000)"
        )
        member_id = int(cur.lastrowid)
        session_token = accounts_store.create_account_session(conn, account_id=member_id, scope="owner")
    finally:
        conn.close()

    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        auth_db.link_account_identity(
            auth_conn,
            iss="https://accounts.google.com",
            sub="only_credential_sub",
            account_id=member_id,
            provider_id="google",
            created_account=False,
        )
    finally:
        auth_conn.close()

    # Member client with session cookie
    member_client = TestClient(test_env.app, base_url=PUBLIC_URL, cookies={"claire_session": session_token})

    # Member tries to unlink the only authentication credential
    resp_del_only = member_client.delete(
        "/api/me/identities/oidc/google",
        headers={"Origin": PUBLIC_URL, "Sec-Fetch-Site": "same-origin"},
    )
    assert resp_del_only.status_code == 400
    assert resp_del_only.json()["error"] == "cannot_unlink_last_credential"


# 5. Invite signup flow ----------------------------------------------------------


def test_invite_signup_flow(test_env):
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        inv = auth_db.create_invitation(auth_conn, code="TESTCODE", max_uses=1, expires_in=3600, created_by=1)
    finally:
        auth_conn.close()

    with patch.object(OidcClient, "create_authorization_url", new_callable=AsyncMock) as mock_auth_url, \
         patch.object(OidcClient, "exchange_code", new_callable=AsyncMock) as mock_exchange, \
         patch.object(OidcClient, "verify_id_token", new_callable=AsyncMock) as mock_verify:

        mock_auth_url.return_value = "https://accounts.google.com/o/oauth2/v2/auth?state=mock_state"
        mock_exchange.return_value = {"id_token": "mock.jwt.token", **_OFFLINE}
        mock_verify.return_value = ExternalIdentity(
            iss="https://accounts.google.com",
            sub="new_google_sub_303",
            email="newbie@example.com",
            email_verified=True,
            display_name="Newbie User",
        )

        # 1. Start signup with invite code
        resp_start = test_env.client.get("/auth/oidc/google/start?invite=TESTCODE", follow_redirects=False)
        assert resp_start.status_code == 302
        state_cookie = test_env.client.cookies.get("claire_oidc_state")
        assert state_cookie is not None

        # Verify invitation uses_count is still 0
        auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
        check_inv = auth_db.get_invitation_by_id(auth_conn, inv.id)
        assert check_inv.uses_count == 0

        row = auth_conn.execute("SELECT state, purpose, invitation_id FROM oidc_states WHERE key = ?", (state_cookie,)).fetchone()
        assert row["purpose"] == "signup"
        assert row["invitation_id"] == inv.id
        saved_state = row["state"]
        auth_conn.close()

        # 2. Callback
        resp_cb = test_env.client.get(
            f"/auth/oidc/google/callback?state={saved_state}&code=mock_code",
            follow_redirects=False,
        )
        # XI5 (XA9, XF11): the signup token is in an HttpOnly cookie for the signup route, not in the URL.
        assert resp_cb.status_code == 303
        assert resp_cb.headers["location"] == "/auth/oidc/signup"
        signup_cookie = next(h for h in resp_cb.headers.get_list("set-cookie") if h.startswith("claire_oidc_signup="))
        assert "HttpOnly" in signup_cookie and "Path=/auth/oidc/signup" in signup_cookie and "SameSite=lax" in signup_cookie
        signup_token = signup_cookie.split(";", 1)[0].split("=", 1)[1]

        # Verify uses_count is STILL 0 (Rev. 2.3 safety)
        auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
        check_inv = auth_db.get_invitation_by_id(auth_conn, inv.id)
        assert check_inv.uses_count == 0
        auth_conn.close()

        # 3. GET /auth/oidc/signup renders the form (the cookie of the callback is in the client)
        resp_form = test_env.client.get("/auth/oidc/signup")
        assert resp_form.status_code == 200
        assert "Newbie User" in resp_form.text and "data-idp-signup-form" in resp_form.text
        assert signup_token not in resp_form.text

        # 3a. XI4: an error of a form field shows the form again with the message and the typed values
        resp_bad = test_env.client.post("/auth/oidc/signup", data={"username": "admin_master", "display_name": "Typed Name"}, headers={"Origin": PUBLIC_URL, "Sec-Fetch-Site": "same-origin"}, follow_redirects=False)
        assert resp_bad.status_code == 400
        assert "data-idp-signup-form" in resp_bad.text and 'class="errors"' in resp_bad.text
        assert 'value="admin_master"' in resp_bad.text and 'value="Typed Name"' in resp_bad.text
        # 3b. A request from another origin is refused, also with a JSON body
        assert test_env.client.post("/auth/oidc/signup", json={"username": "memberone"}, headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"}, follow_redirects=False).status_code == 403
        # 3c. The old route is gone, with no alias
        assert test_env.client.get(f"/invite/complete?token={signup_token}", follow_redirects=False).status_code == 404

        # 4. POST /auth/oidc/signup submits the USERNAME
        resp_submit = _post_signup(test_env.client, signup_token, {"username": "memberone", "display_name": "Newbie User"})
        assert resp_submit.status_code == 200
        session_cookie = test_env.client.cookies.get("claire_session")
        assert session_cookie is not None

        # Verify invitation uses_count is now 1 (consumed)
        auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
        check_inv = auth_db.get_invitation_by_id(auth_conn, inv.id)
        assert check_inv.uses_count == 1

        # Verify identity linked
        ident = auth_db.find_account_identity(auth_conn, iss="https://accounts.google.com", sub="new_google_sub_303")
        assert ident is not None
        assert ident.provider_id == "google"
        auth_conn.close()

        # Verify user logged in
        resp_me = test_env.client.get("/api/me")
        assert resp_me.status_code == 200
        assert resp_me.json()["username"] == "memberone"


# 6. Simultaneous invite completion atomic protection ----------------------------


def test_simultaneous_invite_completion_atomic_protection(test_env):
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        inv = auth_db.create_invitation(auth_conn, code="7KQ2M9XA", max_uses=1, expires_in=3600, created_by=1)
    finally:
        auth_conn.close()

    # Generate two valid tokens for the same invitation
    from claire.api.accounts_routes.idp import create_signup_token
    from claire.api.accounts_routes.common import build_context
    from claire.api.security import WebRuntimeConfig

    config = WebRuntimeConfig.from_settings(test_env.settings)
    ctx = build_context(test_env.settings, config)

    token_a = create_signup_token(
        ctx,
        invitation_id=inv.id,
        provider_id="google",
        iss="https://accounts.google.com",
        sub="concurrent_sub_a",
        email="a@example.com",
        display_name="User A",
        pending_key=_pending_grant(test_env.settings),
        entry_digest=_google_digest(),
    )
    token_b = create_signup_token(
        ctx,
        invitation_id=inv.id,
        provider_id="google",
        iss="https://accounts.google.com",
        sub="concurrent_sub_b",
        email="b@example.com",
        display_name="User B",
        pending_key=_pending_grant(test_env.settings),
        entry_digest=_google_digest(),
    )

    def _submit(token: str, username: str):
        c = TestClient(test_env.app, base_url=PUBLIC_URL)
        return _post_signup(c, token, {"username": username, "display_name": username})

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        f_a = executor.submit(_submit, token_a, "concur_alpha")
        f_b = executor.submit(_submit, token_b, "concur_beta")
        resp_a = f_a.result()
        resp_b = f_b.result()

    statuses = [resp_a.status_code, resp_b.status_code]
    # Exactly one must succeed (200 or 302), other must fail with 410 (exhausted)
    assert 200 in statuses or 302 in statuses
    assert 410 in statuses

    # Verify invitation uses_count is exactly 1
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    check_inv = auth_db.get_invitation_by_id(auth_conn, inv.id)
    assert check_inv.uses_count == 1
    auth_conn.close()


def test_oidc_revoked_invite_rejected_at_all_stages(test_env):
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        inv_stage1 = auth_db.create_invitation(auth_conn, code="REVSTG1A", max_uses=2, expires_in=3600, created_by=1)
        assert auth_db.revoke_invitation(auth_conn, inv_stage1.id, revoked_by=1) is True
        inv_stage2 = auth_db.create_invitation(auth_conn, code="REVSTG2B", max_uses=2, expires_in=3600, created_by=1)
        inv_stage3 = auth_db.create_invitation(auth_conn, code="REVSTG3C", max_uses=2, expires_in=3600, created_by=1)
    finally:
        auth_conn.close()

    with patch.object(OidcClient, "create_authorization_url", new_callable=AsyncMock) as mock_auth_url, \
         patch.object(OidcClient, "exchange_code", new_callable=AsyncMock) as mock_exchange, \
         patch.object(OidcClient, "verify_id_token", new_callable=AsyncMock) as mock_verify:

        mock_auth_url.return_value = "https://accounts.google.com/o/oauth2/v2/auth?state=mock_state"
        mock_exchange.return_value = {"id_token": "mock.jwt.token", **_OFFLINE}

        # Stage 1: revoked invite rejected at /start
        resp_start_revoked = test_env.client.get("/auth/oidc/google/start?invite=REVSTG1A", follow_redirects=False)
        assert resp_start_revoked.status_code == 410
        assert 'data-auth-message="invitation_revoked"' in resp_start_revoked.text
        resp_start_revoked_json = test_env.client.get("/auth/oidc/google/start?invite=REVSTG1A", headers={"Accept": "application/json"}, follow_redirects=False)
        assert resp_start_revoked_json.status_code == 410
        assert resp_start_revoked_json.json()["error"] == "invitation_revoked"

        # Stage 2: start active invite, revoke before /callback
        resp_start_2 = test_env.client.get("/auth/oidc/google/start?invite=REVSTG2B", follow_redirects=False)
        assert resp_start_2.status_code == 302
        cookie_2 = test_env.client.cookies.get("claire_oidc_state")
        assert cookie_2 is not None
        auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
        try:
            row_2 = auth_conn.execute("SELECT state FROM oidc_states WHERE key = ?", (cookie_2,)).fetchone()
            assert row_2 is not None
            saved_state_2 = row_2["state"]
            assert auth_db.revoke_invitation(auth_conn, inv_stage2.id, revoked_by=1) is True
        finally:
            auth_conn.close()

        mock_verify.return_value = ExternalIdentity(
            iss="https://accounts.google.com",
            sub="revoked_sub_stage2",
            email="revoked2@example.com",
            email_verified=True,
            display_name="Revoked Two",
        )
        resp_cb_2 = test_env.client.get(f"/auth/oidc/google/callback?state={saved_state_2}&code=mock_code", headers={"Accept": "application/json"}, follow_redirects=False)
        assert resp_cb_2.status_code == 410
        assert resp_cb_2.json()["error"] == "invitation_revoked"
        assert any("claire_oidc_state=" in h for h in resp_cb_2.headers.get_list("set-cookie"))

        # Stage 3: complete /callback while active, revoke before POST /auth/oidc/signup
        resp_start_3 = test_env.client.get("/auth/oidc/google/start?invite=REVSTG3C", follow_redirects=False)
        assert resp_start_3.status_code == 302
        cookie_3 = test_env.client.cookies.get("claire_oidc_state")
        assert cookie_3 is not None
        auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
        try:
            row_3 = auth_conn.execute("SELECT state FROM oidc_states WHERE key = ?", (cookie_3,)).fetchone()
            assert row_3 is not None
            saved_state_3 = row_3["state"]
        finally:
            auth_conn.close()

        mock_verify.return_value = ExternalIdentity(
            iss="https://accounts.google.com",
            sub="revoked_sub_stage3",
            email="revoked3@example.com",
            email_verified=True,
            display_name="Revoked Three",
        )
        resp_cb_3 = test_env.client.get(f"/auth/oidc/google/callback?state={saved_state_3}&code=mock_code", follow_redirects=False)
        assert resp_cb_3.status_code == 303
        signup_token = test_env.client.cookies.get("claire_oidc_signup")

        auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
        try:
            assert auth_db.revoke_invitation(auth_conn, inv_stage3.id, revoked_by=1) is True
        finally:
            auth_conn.close()

        resp_complete = _post_signup(test_env.client, signup_token, {"username": "revokeduser3", "display_name": "Revoked Three"})
        assert resp_complete.status_code == 410
        assert resp_complete.json()["error"] == "invitation_revoked"

        conn = dbm.connect_existing(test_env.settings.db_file)
        try:
            assert accounts_store.AccountStore(conn).find_by_username("revokeduser3") is None
        finally:
            conn.close()
        auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
        try:
            assert auth_db.find_account_identity(auth_conn, iss="https://accounts.google.com", sub="revoked_sub_stage3") is None
        finally:
            auth_conn.close()


# 7. Admin IdP management --------------------------------------------------------


def test_admin_idp_management(test_env):
    # Non-admin rejected
    resp_anon = test_env.client.get("/api/admin/idp")
    assert resp_anon.status_code in (403, 404)

    _login_admin(test_env)

    # Admin GET HTML
    resp_html = test_env.client.get("/admin/idp")
    assert resp_html.status_code == 200
    assert "External IdPs" in resp_html.text
    assert "Google Workspace" in resp_html.text
    assert 'data-active-area="admin"' in resp_html.text
    assert 'data-active-section="idp"' in resp_html.text
    # XI12: the page has the host of the client panel and no prototype card. The entries are in the bootstrap value.
    assert 'id="admin-idp-host"' in resp_html.text and "console-host" in resp_html.text
    assert "data-prototype" not in resp_html.text and "admin-idp-login-policy" not in resp_html.text
    assert "style=" not in resp_html.text.split('id="console-section-body"', 1)[1].split('<script id="console-bootstrap"', 1)[0]
    page_bootstrap = json.loads(resp_html.text.split('<script id="console-bootstrap" type="application/json">', 1)[1].split("</script>", 1)[0])
    assert [p["id"] for p in page_bootstrap["idp_providers"]] == ["google", "keycloak"]
    assert page_bootstrap["idp_providers"][0]["callback_url"] == f"{PUBLIC_URL}/auth/oidc/google/callback"

    # Admin GET JSON
    resp_json = test_env.client.get("/api/admin/idp")
    assert resp_json.status_code == 200
    providers = resp_json.json()["providers"]
    assert len(providers) == 2
    assert providers[0]["id"] == "google"

    # Admin PUT updates IdP list
    updated_payload = [
        {
            "id": "keycloak",
            "type": "oidc",
            "display_name": "Company Keycloak",
            "client_id": "kc-client",
            "enabled": True,
            "allow_signup": True,
            "trusted_signup": False,
            "reauth_max_age": 0,
            "reauth_session": "same",
            "issuer": "https://auth.company.test/realms/master",
            "scopes": ["openid", "email"],
        }
    ]
    resp_put = test_env.client.put(
        "/api/admin/idp",
        json={"providers": updated_payload},
        headers={"Origin": PUBLIC_URL, "Sec-Fetch-Site": "same-origin"},
    )
    assert resp_put.status_code == 200
    assert resp_put.json()["ok"] is True

    # Re-fetch and check
    resp_get2 = test_env.client.get("/api/admin/idp")
    providers2 = resp_get2.json()["providers"]
    assert len(providers2) == 1
    assert providers2[0]["id"] == "keycloak"


_SAME_ORIGIN = {"Origin": PUBLIC_URL, "Sec-Fetch-Site": "same-origin"}


def _entry(**changes: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {"id": "google", "type": "oidc", "display_name": "Google Workspace", "client_id": "mock-google-client-id", "enabled": True, "allow_signup": True, "trusted_signup": False, "issuer": "https://accounts.google.com", "scopes": ["openid", "email", "profile"], "reauth_max_age": 0, "reauth_session": "same"}
    entry.update(changes)
    return {key: value for key, value in entry.items() if value is not ...}


def _keycloak_entry(**changes: Any) -> dict[str, Any]:
    return _entry(
        id="keycloak",
        display_name="Company Keycloak",
        client_id="mock-keycloak-client-id",
        issuer="https://keycloak.example.com/realms/claire",
        reauth_max_age=0,
        reauth_session="same",
        **changes,
    )


def _expire_step_up(env) -> None:
    conn = dbm.connect(env.settings.db_file)
    try:
        conn.execute("UPDATE auth_sessions SET authenticated_at = authenticated_at - 3600")
        conn.commit()
    finally:
        conn.close()


def test_admin_idp_put_needs_step_up(test_env):
    """XI1 (XF1): a change of the IdP entries needs a recent authentication."""
    _login_admin(test_env)
    _expire_step_up(test_env)
    resp = test_env.client.put("/api/admin/idp", json={"providers": [_entry()]}, headers=_SAME_ORIGIN)
    assert resp.status_code == 401
    assert resp.json()["error"] == "reauth_required"
    assert [p["id"] for p in test_env.client.get("/api/admin/idp").json()["providers"]] == ["google", "keycloak"]


@pytest.mark.parametrize(
    ("entries", "error", "index"),
    [
        ([_entry(id="Bad_ID")], "invalid_idp_id", 0),
        ([_entry(id="a" * 33)], "invalid_idp_id", 0),
        ([_entry(id=7)], "invalid_idp_id", 0),
        ([_entry(), _entry()], "duplicate_idp_id", 1),
        ([_entry(type="saml")], "invalid_idp_type", 0),
        ([_entry(type="github")], "invalid_idp_type", 0),
        ([_entry(display_name="")], "invalid_display_name", 0),
        ([_entry(display_name="x" * 65)], "invalid_display_name", 0),
        ([_entry(client_id="")], "invalid_client_id", 0),
        ([_entry(client_id="c" * 256)], "invalid_client_id", 0),
        ([_entry(issuer="ftp://accounts.google.com")], "invalid_issuer", 0),
        ([_entry(issuer="https://accounts.google.com/?x=1")], "invalid_issuer", 0),
        ([_entry(issuer="https://accounts.google.com/#frag")], "invalid_issuer", 0),
        ([_entry(issuer="accounts.google.com")], "invalid_issuer", 0),
        ([_entry(issuer=" https://accounts.google.com")], "invalid_issuer", 0),
        ([_entry(issuer="https://accounts.google.com/\nrealms/a")], "invalid_issuer", 0),
        ([_entry(issuer="https://user:pw@accounts.google.com")], "invalid_issuer", 0),
        ([_entry(issuer="https://accounts.google.com:99999")], "invalid_issuer", 0),
        ([_entry(issuer="https://accounts.google.com/" + "a" * 600)], "invalid_issuer", 0),
        ([_entry(scopes="openid email")], "invalid_scopes", 0),
        ([_entry(scopes=["openid email"])], "invalid_scopes", 0),
        ([_entry(scopes=["email"])], "invalid_scopes", 0),
        ([_entry(scopes=...)], "invalid_scopes", 0),
        ([_entry(enabled="yes")], "invalid_flags", 0),
        ([_entry(allow_signup=...)], "invalid_flags", 0),
        ([_entry(trusted_signup=...)], "invalid_flags", 0),
        ([_entry(trusted_signup="true")], "invalid_flags", 0),
        ([_entry(allow_signup=False, trusted_signup=True)], "invalid_flags", 0),
        ([_entry(signup_claim="groups")], "invalid_signup_claim", 0),
        ([_entry(signup_claim="groups", signup_claim_values=[])], "invalid_signup_claim", 0),
        ([_entry(signup_claim=None, signup_claim_values=["claire-users"])], "invalid_signup_claim", 0),
        ([_entry(signup_claim="", signup_claim_values=["claire-users"])], "invalid_signup_claim", 0),
        ([_entry(signup_claim="g" * 65, signup_claim_values=["claire-users"])], "invalid_signup_claim", 0),
        ([_entry(signup_claim="groups", signup_claim_values=["a"] * 21)], "invalid_signup_claim", 0),
        ([_entry(signup_claim="groups", signup_claim_values=["ok", ""])], "invalid_signup_claim", 0),
        ([_entry(signup_claim="groups", signup_claim_values="claire-users")], "invalid_signup_claim", 0),
        ([_entry(tenant_id=5)], "invalid_request", 0),
        ([_entry(reauth_max_age=...)], "invalid_reauth", 0),
        ([_entry(reauth_session=...)], "invalid_reauth", 0),
        ([_entry(reauth_max_age=301)], "invalid_reauth", 0),
        ([_entry(reauth_max_age=True)], "invalid_reauth", 0),
        ([_entry(reauth_max_age="0")], "invalid_reauth", 0),
        ([_entry(reauth_session="other")], "invalid_reauth", 0),
        ([_entry(), "not-an-object"], "invalid_request", 1),
    ],
)
def test_admin_idp_put_entry_check_changes_nothing(test_env, entries, error, index):
    """XI1 (XF7): each rule of the entry check gives its error code, and a request with an error changes nothing."""
    _login_admin(test_env)
    resp = test_env.client.put("/api/admin/idp", json={"providers": entries}, headers=_SAME_ORIGIN)
    assert resp.status_code == 400
    assert resp.json()["error"] == error
    assert resp.json()["index"] == index
    assert [p["id"] for p in test_env.client.get("/api/admin/idp").json()["providers"]] == ["google", "keycloak"]


def test_admin_idp_put_http_issuer_only_in_development(test_env, tmp_path):
    """XI1: an `http` issuer is valid in the development environment and not valid on a production server."""
    http_entry = _entry(issuer="http://127.0.0.1:8080/realms/claire")
    _login_admin(test_env)
    assert test_env.client.put("/api/admin/idp", json={"providers": [http_entry]}, headers=_SAME_ORIGIN).status_code == 200

    prod_url = "https://claire.example.org"
    prod_dir = tmp_path / "prod"
    prod_dir.mkdir()
    settings = _Settings(db_file=prod_dir / "claire.db", data_dir=prod_dir, environment="production", public_url=prod_url)
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        accounts_store.AccountStore(conn).complete_setup(1, username="admin_master", display_name="Admin Master")
    finally:
        conn.close()
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(settings.data_dir))
    try:
        auth_db.set_password(auth_conn, 1, ADMIN_PASSWORD, username="admin_master")
    finally:
        auth_conn.close()
    prod = TestClient(server.create_app(cast(Any, settings), SimpleNamespace(provider=SimpleNamespace(name="stub"))), base_url=prod_url, cookies={})
    prod_headers = {"Origin": prod_url, "Sec-Fetch-Site": "same-origin"}
    assert prod.post("/login", data={"username": "admin_master", "password": ADMIN_PASSWORD}, headers=prod_headers, follow_redirects=False).status_code in (302, 303)
    resp = prod.put("/api/admin/idp", json={"providers": [http_entry]}, headers=prod_headers)
    assert resp.status_code == 400
    assert resp.json() == {"error": "invalid_issuer", "index": 0}
    assert prod.put("/api/admin/idp", json={"providers": [_entry()]}, headers=prod_headers).status_code == 200


def _audit_details(env, action: str) -> list[dict[str, Any]]:
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(env.settings.data_dir))
    try:
        return [row["detail"] for row in auth_db.list_admin_audit(auth_conn, limit=100) if row["action"] == action]
    finally:
        auth_conn.close()


def test_admin_idp_put_orphan_change_needs_confirmation(test_env):
    """XI1: a change that leaves links without an IdP entry for their issuer (removal or a change of issuer) needs `confirm_orphans`."""
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        auth_db.link_account_identity(auth_conn, iss="https://accounts.google.com", sub="google_sub_orphan", account_id=1, provider_id="google", created_account=False)
        auth_db.link_account_identity(auth_conn, iss="https://keycloak.example.com/realms/claire", sub="4242", account_id=1, provider_id="keycloak", created_account=False)
    finally:
        auth_conn.close()
    _login_admin(test_env)
    kc = _keycloak_entry()

    def _put(entries: list[dict[str, Any]], **extra: Any):
        return test_env.client.put("/api/admin/idp", json={"providers": entries, **extra}, headers=_SAME_ORIGIN)

    def _stored() -> list[tuple[str, str]]:
        return [(p["id"], p["issuer"]) for p in test_env.client.get("/api/admin/idp").json()["providers"]]

    # No confirmation: a change that keeps issuer and type, an issuer that differs only by the `/` at the end, and a new entry ID for the same issuer.
    assert _put([_entry(display_name="Google"), kc]).status_code == 200
    assert _put([_entry(issuer="https://accounts.google.com/"), kc]).status_code == 200
    assert _put([_entry(id="google2"), kc]).status_code == 200
    assert _stored() == [("google2", "https://accounts.google.com"), ("keycloak", "https://keycloak.example.com/realms/claire")]

    # The link of the issuer follows the entry with the new ID: a change of that entry needs the confirmation.
    for change, entries in (("removed", [kc]), ("issuer", [_entry(id="google2", issuer="https://other.example.org"), kc])):
        resp = _put(entries)
        assert resp.status_code == 409, change
        body = resp.json()
        assert body["error"] == "idp_entry_has_links"
        assert body["linked_accounts"] == 1
        expected_entry: dict[str, Any] = {"id": "google2", "change": change, "linked_accounts": 1, "old_issuer": "https://accounts.google.com"}
        if change == "issuer":
            expected_entry["new_issuer"] = "https://other.example.org"
        assert body["entries"] == [expected_entry]
        assert _stored() == [("google2", "https://accounts.google.com"), ("keycloak", "https://keycloak.example.com/realms/claire")]

    # Two orphaned entries with links of the same account: the total is the number of accounts.
    resp_both = _put([])
    assert resp_both.status_code == 409
    assert resp_both.json()["linked_accounts"] == 1
    assert [entry["id"] for entry in resp_both.json()["entries"]] == ["google2", "keycloak"]

    assert _put([], confirm_orphans="yes").status_code == 400
    assert _put([kc], confirm_orphans=True).status_code == 200
    assert _stored() == [("keycloak", "https://keycloak.example.com/realms/claire")]
    assert _audit_details(test_env, "idp.update")[0] == {"count": 1, "orphaned": ["google2"]}


def _insert_member(env, username: str, public_id: int) -> int:
    conn = dbm.connect_existing(env.settings.db_file)
    try:
        cur = conn.execute("INSERT INTO accounts (public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) VALUES (?, ?, 'member', 'active', ?, 0, 1000, 1000, 1000)", (public_id, username, username))
        conn.commit()
        assert cur.lastrowid is not None
        return int(cur.lastrowid)
    finally:
        conn.close()


def _link_and_password(env, account_id: int, sub: str) -> None:
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(env.settings.data_dir))
    try:
        auth_db.link_account_identity(auth_conn, iss="https://accounts.google.com", sub=sub, account_id=account_id, provider_id="google", created_account=False)
        auth_db.set_password(auth_conn, account_id, MEMBER_PASSWORD, username=None)
    finally:
        auth_conn.close()


def _sign_in_rows(env) -> set[int]:
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(env.settings.data_dir))
    try:
        return auth_db.list_sign_in_account_ids(auth_conn)
    finally:
        auth_conn.close()


def test_purge_deletes_the_links_and_the_password_of_the_account(test_env):
    """XI2 (XF2): after a purge, auth.db holds no link and no password of the account, so the same IdP identity is free again."""
    purged_id = _insert_member(test_env, "purge_me", 222222201)
    kept_id = _insert_member(test_env, "keep_me", 222222202)
    _link_and_password(test_env, purged_id, "sub-purged")
    _link_and_password(test_env, kept_id, "sub-kept")
    _login_admin(test_env)

    resp = test_env.client.patch("/api/admin/accounts", json={"username": "purge_me", "action": "purge"}, headers=_SAME_ORIGIN)
    assert resp.status_code == 200, resp.text
    assert resp.json()["account"]["status"] == "purged"
    assert _sign_in_rows(test_env) == {1, kept_id}


def test_start_deletes_the_sign_in_rows_of_purged_accounts(test_env):
    """XI2: a purge of an earlier version left the rows in auth.db. The start step deletes them and keeps the rows of other accounts."""
    from claire.api.accounts_routes import clean_purged_account_sign_in_rows

    purged_id = _insert_member(test_env, "old_purge", 222222203)
    suspended_id = _insert_member(test_env, "suspended_one", 222222204)
    _link_and_password(test_env, purged_id, "sub-old-purged")
    _link_and_password(test_env, suspended_id, "sub-suspended")
    conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        # The store purge alone does not write auth.db: this is the state that an earlier version left.
        store = accounts_store.AccountStore(conn)
        store.purge(purged_id, data_dir=test_env.settings.data_dir, skip_federated_delete=True)
        store.suspend(suspended_id)
    finally:
        conn.close()

    assert clean_purged_account_sign_in_rows(test_env.settings.db_file, test_env.settings.data_dir) == 1
    assert _sign_in_rows(test_env) == {1, suspended_id}
    assert clean_purged_account_sign_in_rows(test_env.settings.db_file, test_env.settings.data_dir) == 0


def test_app_start_cleans_a_purged_account_also_after_the_release_of_its_username(test_env):
    """XI2: the release of the USERNAME deletes the purged row of claire.db. The start of the app still finds the account through its tombstone and deletes its sign-in rows."""
    released_id = _insert_member(test_env, "released_one", 222222205)
    kept_id = _insert_member(test_env, "kept_two", 222222206)
    _link_and_password(test_env, released_id, "sub-released")
    _link_and_password(test_env, kept_id, "sub-kept-two")
    conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        store = accounts_store.AccountStore(conn)
        store.purge(released_id, data_dir=test_env.settings.data_dir, skip_federated_delete=True)
        store.release_username("released_one", released_by=1)
        assert conn.execute("SELECT 1 FROM accounts WHERE id = ?", (released_id,)).fetchone() is None
    finally:
        conn.close()
    assert released_id in _sign_in_rows(test_env)

    server.create_app(test_env.settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    assert _sign_in_rows(test_env) == {1, kept_id}


def test_purge_stops_a_link_flow_that_the_account_started(test_env):
    """XI2: a link flow of an account does not write a link after the purge of that account."""
    member_id = _insert_member(test_env, "link_then_purge", 222222207)
    conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        token = accounts_store.create_account_session(conn, account_id=member_id, scope="owner")
    finally:
        conn.close()
    member = TestClient(test_env.app, base_url=PUBLIC_URL, cookies={"claire_session": token})
    with patch.object(OidcClient, "create_authorization_url", new_callable=AsyncMock, return_value="https://accounts.google.com/o/oauth2/v2/auth?state=mock_state"):
        assert member.post("/api/me/identities/oidc/google/start", headers=_SAME_ORIGIN).status_code == 200
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        state = str(auth_conn.execute("SELECT state FROM oidc_states WHERE account_id = ?", (member_id,)).fetchone()["state"])
    finally:
        auth_conn.close()

    _login_admin(test_env)
    assert test_env.client.patch("/api/admin/accounts", json={"username": "link_then_purge", "action": "purge"}, headers=_SAME_ORIGIN).status_code == 200

    with patch.object(OidcClient, "exchange_code", new_callable=AsyncMock, return_value={"id_token": "x.y.z", **_OFFLINE}), patch.object(OidcClient, "verify_id_token", new_callable=AsyncMock, return_value=ExternalIdentity(iss="https://accounts.google.com", sub="late-link")):
        resp = member.get(f"/auth/oidc/google/callback?state={state}&code=c", follow_redirects=False)
    assert resp.status_code == 400
    assert member_id not in _sign_in_rows(test_env)


# 8. E2E complete user lifecycle ------------------------------------------------


def test_e2e_oidc_invite_signup_and_login_lifecycle(test_env):
    # 1. Admin creates invite
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    inv = auth_db.create_invitation(auth_conn, code="E2ECODE1", max_uses=1, expires_in=3600, created_by=1)
    auth_conn.close()

    # 2. User signs up via Google IdP
    with patch.object(OidcClient, "create_authorization_url", new_callable=AsyncMock) as mock_auth_url, \
         patch.object(OidcClient, "exchange_code", new_callable=AsyncMock) as mock_exchange, \
         patch.object(OidcClient, "verify_id_token", new_callable=AsyncMock) as mock_verify:

        mock_auth_url.return_value = "https://accounts.google.com/o/oauth2/v2/auth?state=mock_state"
        mock_exchange.return_value = {"id_token": "mock.jwt.token", **_OFFLINE}
        mock_verify.return_value = ExternalIdentity(
            iss="https://accounts.google.com",
            sub="e2e_google_sub_888",
            email="e2e_user@example.com",
            email_verified=True,
            display_name="E2E User",
        )

        user_client = TestClient(test_env.app, base_url=PUBLIC_URL, cookies={})
        resp_start = user_client.get("/auth/oidc/google/start?invite=E2ECODE1", follow_redirects=False)
        assert resp_start.status_code == 302
        state_cookie = user_client.cookies.get("claire_oidc_state")

        auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
        row = auth_conn.execute("SELECT state FROM oidc_states WHERE key = ?", (state_cookie,)).fetchone()
        saved_state = row["state"]
        auth_conn.close()

        resp_cb = user_client.get(
            f"/auth/oidc/google/callback?state={saved_state}&code=mock_code",
            follow_redirects=False,
        )
        assert resp_cb.status_code == 303
        signup_token = user_client.cookies.get("claire_oidc_signup")
        assert signup_token is not None

        resp_finish = _post_signup(user_client, signup_token, {"username": "e2e_member", "display_name": "E2E Member"})
        assert resp_finish.status_code in (200, 302)
        assert user_client.cookies.get("claire_session") is not None

        # 3. User links secondary Keycloak OIDC IdP
        with patch.object(OidcClient, "create_authorization_url", new_callable=AsyncMock) as mock_kc_url, \
             patch.object(OidcClient, "exchange_code", new_callable=AsyncMock) as mock_kc_exchange, \
             patch.object(OidcClient, "verify_id_token", new_callable=AsyncMock) as mock_kc_identity:

            mock_kc_url.return_value = "https://keycloak.example.com/realms/claire/protocol/openid-connect/auth?state=mock_kc_state"
            mock_kc_exchange.return_value = {"id_token": "mock.kc.id_token"}
            mock_kc_identity.return_value = ExternalIdentity(
                iss="https://keycloak.example.com/realms/claire",
                sub="e2e_keycloak_sub_777",
                email="e2e_user@keycloak.test",
                email_verified=True,
                display_name="E2E Keycloak",
            )

            # Start Keycloak link
            resp_link_start = user_client.post(
                "/api/me/identities/oidc/keycloak/start",
                headers={"Origin": PUBLIC_URL, "Sec-Fetch-Site": "same-origin"},
            )
            assert resp_link_start.status_code == 200
            kc_state_cookie = user_client.cookies.get("claire_oidc_state")

            auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
            kc_row = auth_conn.execute("SELECT state FROM oidc_states WHERE key = ?", (kc_state_cookie,)).fetchone()
            kc_state = kc_row["state"]
            auth_conn.close()

            # Callback links Keycloak
            resp_kc_cb = user_client.get(
                f"/auth/oidc/keycloak/callback?state={kc_state}&code=mock_kc_code",
                follow_redirects=False,
            )
            assert resp_kc_cb.status_code == 302
            assert "/account/security?notice=identity_linked" in resp_kc_cb.headers["location"]

            # User logs out
            user_client.post("/logout", headers={"Origin": PUBLIC_URL, "Sec-Fetch-Site": "same-origin"})

            # User logs in with Keycloak
            resp_kc_login_start = user_client.get("/auth/oidc/keycloak/start", follow_redirects=False)
            assert resp_kc_login_start.status_code == 302
            kc_login_cookie = user_client.cookies.get("claire_oidc_state")

            auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
            kc_login_row = auth_conn.execute("SELECT state FROM oidc_states WHERE key = ?", (kc_login_cookie,)).fetchone()
            kc_login_state = kc_login_row["state"]
            auth_conn.close()

            resp_kc_login_cb = user_client.get(
                f"/auth/oidc/keycloak/callback?state={kc_login_state}&code=mock_kc_code",
                follow_redirects=False,
            )
            assert resp_kc_login_cb.status_code == 302
            assert resp_kc_login_cb.headers["location"] == "/@e2e_member/"

            # Verify authenticated as e2e_member
            resp_me = user_client.get("/api/me")
            assert resp_me.status_code == 200
            assert resp_me.json()["username"] == "e2e_member"


# 9. OIDC /auth/oidc/signup M2 robustness & concurrency regressions ----------------


def test_idp_signup_rejects_non_dict_json_and_null_fields(test_env):
    from claire.api.accounts_routes.idp import create_signup_token
    from claire.api.accounts_routes.common import build_context
    from claire.api.security import WebRuntimeConfig

    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        inv = auth_db.create_invitation(auth_conn, code="NONDC78A", max_uses=2, expires_in=3600, created_by=1)
    finally:
        auth_conn.close()

    ctx = build_context(test_env.settings, WebRuntimeConfig.from_settings(test_env.settings))
    signup_token = create_signup_token(
        ctx,
        invitation_id=inv.id,
        provider_id="google",
        iss="https://accounts.google.com",
        sub="nondict_sub",
        email="nd@example.com",
        display_name="ND",
        pending_key=_pending_grant(test_env.settings),
        entry_digest=_google_digest(),
    )

    for bad_payload in (["bad"], "bad", 123, None):
        resp = test_env.client.post(
            "/auth/oidc/signup",
            content=json.dumps(bad_payload),
            headers={"Content-Type": "application/json", "Origin": PUBLIC_URL, "Sec-Fetch-Site": "same-origin"},
            follow_redirects=False,
        )
        assert resp.status_code == 400
        assert resp.json()["error"] == "invalid_json_body"

    resp_null_fields = _post_signup(test_env.client, signup_token, {"username": None, "display_name": None})
    assert resp_null_fields.status_code == 400
    conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        assert accounts_store.AccountStore(conn).find_by_username("None") is None
    finally:
        conn.close()


def test_concurrent_multi_use_oidc_invite_completion_no_500(test_env):
    from claire.api.accounts_routes.idp import create_signup_token
    from claire.api.accounts_routes.common import build_context
    from claire.api.security import WebRuntimeConfig

    ctx = build_context(test_env.settings, WebRuntimeConfig.from_settings(test_env.settings))

    # Seed a theme number matching the very next candidate so theme-number skip check is exercised too.
    for round_idx in range(4):
        workers = 5
        auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
        try:
            inv = auth_db.create_invitation(auth_conn, max_uses=workers, expires_in=3600, created_by=1)
        finally:
            auth_conn.close()

        tokens = [
            create_signup_token(
                ctx,
                invitation_id=inv.id,
                provider_id="google",
                iss="https://accounts.google.com",
                sub=f"multi_sub_{round_idx}_{w}",
                email=f"m{round_idx}_{w}@example.com",
                display_name=f"Multi {round_idx} {w}",
                pending_key=_pending_grant(test_env.settings),
                entry_digest=_google_digest(),
            )
            for w in range(workers)
        ]

        barrier = threading.Barrier(workers)

        def _submit(w: int):
            c = TestClient(test_env.app, base_url=PUBLIC_URL)
            barrier.wait()
            return _post_signup(c, tokens[w], {"username": f"alpha_{round_idx}_{w}", "display_name": f"Multi {round_idx} {w}"})

        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
            results = list(ex.map(_submit, range(workers)))

        assert all(r.status_code == 200 for r in results), [(r.status_code, r.text) for r in results]

    conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        acc_rows = conn.execute("SELECT public_id, username FROM accounts WHERE username LIKE 'alpha_%'").fetchall()
        assert len(acc_rows) == 20
        assert len({int(r["public_id"]) for r in acc_rows}) == 20
        kb_rows = conn.execute("SELECT id, seq, number FROM knowledge_bases").fetchall()
        assert len({int(r["id"]) for r in kb_rows}) == len(kb_rows)
        assert len({int(r["seq"]) for r in kb_rows}) == len(kb_rows)
        assert len({int(r["number"]) for r in kb_rows}) == len(kb_rows)
    finally:
        conn.close()


def test_concurrent_oidc_invite_duplicate_username_returns_400_and_rolls_back(test_env):
    from claire.api.accounts_routes.idp import create_signup_token
    from claire.api.accounts_routes.common import build_context
    from claire.api.security import WebRuntimeConfig

    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        inv = auth_db.create_invitation(auth_conn, max_uses=2, expires_in=3600, created_by=1)
    finally:
        auth_conn.close()

    ctx = build_context(test_env.settings, WebRuntimeConfig.from_settings(test_env.settings))
    tok_a = create_signup_token(ctx, invitation_id=inv.id, provider_id="google", iss="https://accounts.google.com", sub="dup_u_sub_a", email="a@example.com", display_name="Dup A", pending_key=_pending_grant(test_env.settings), entry_digest=_google_digest())
    tok_b = create_signup_token(ctx, invitation_id=inv.id, provider_id="google", iss="https://accounts.google.com", sub="dup_u_sub_b", email="b@example.com", display_name="Dup B", pending_key=_pending_grant(test_env.settings), entry_digest=_google_digest())

    barrier = threading.Barrier(2)

    def _submit(tok: str):
        c = TestClient(test_env.app, base_url=PUBLIC_URL)
        barrier.wait()
        return _post_signup(c, tok, {"username": "same_member", "display_name": "Same User"})

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
        resps = list(ex.map(_submit, (tok_a, tok_b)))

    statuses = sorted(r.status_code for r in resps)
    assert statuses == [200, 400], [(r.status_code, r.text) for r in resps]
    loser = next(r for r in resps if r.status_code == 400)
    assert loser.json()["error"] == "username_taken"

    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        check_inv = auth_db.get_invitation_by_id(auth_conn, inv.id)
        assert check_inv.uses_count == 1
        linked = [
            auth_db.find_account_identity(auth_conn, iss="https://accounts.google.com", sub="dup_u_sub_a"),
            auth_db.find_account_identity(auth_conn, iss="https://accounts.google.com", sub="dup_u_sub_b"),
        ]
        assert sum(1 for x in linked if x is not None) == 1
    finally:
        auth_conn.close()


def test_concurrent_oidc_invite_duplicate_identity_returns_409_and_rolls_back_account(test_env):
    from claire.api.accounts_routes.idp import create_signup_token
    from claire.api.accounts_routes.common import build_context
    from claire.api.security import WebRuntimeConfig

    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        inv = auth_db.create_invitation(auth_conn, max_uses=2, expires_in=3600, created_by=1)
    finally:
        auth_conn.close()

    ctx = build_context(test_env.settings, WebRuntimeConfig.from_settings(test_env.settings))
    tok_a = create_signup_token(ctx, invitation_id=inv.id, provider_id="google", iss="https://accounts.google.com", sub="shared_dup_sub", email="a@example.com", display_name="Dup Id A", pending_key=_pending_grant(test_env.settings), entry_digest=_google_digest())
    tok_b = create_signup_token(ctx, invitation_id=inv.id, provider_id="google", iss="https://accounts.google.com", sub="shared_dup_sub", email="b@example.com", display_name="Dup Id B", pending_key=_pending_grant(test_env.settings), entry_digest=_google_digest())

    barrier = threading.Barrier(2)

    def _submit(args: tuple[str, str]):
        tok, uname = args
        c = TestClient(test_env.app, base_url=PUBLIC_URL)
        barrier.wait()
        return _post_signup(c, tok, {"username": uname, "display_name": uname})

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
        resps = list(ex.map(_submit, ((tok_a, "dupid_a"), (tok_b, "dupid_b"))))

    statuses = sorted(r.status_code for r in resps)
    assert statuses == [200, 409], [(r.status_code, r.text) for r in resps]
    loser = next(r for r in resps if r.status_code == 409)
    assert loser.json()["error"] == "identity_already_linked"

    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        assert auth_db.get_invitation_by_id(auth_conn, inv.id).uses_count == 1
    finally:
        auth_conn.close()

    conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        rows = conn.execute("SELECT id, username FROM accounts WHERE username IN ('dupid_a', 'dupid_b')").fetchall()
        assert len(rows) == 1
        check_auth = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
        try:
            identity = auth_db.find_account_identity(check_auth, iss="https://accounts.google.com", sub="shared_dup_sub")
            assert identity is not None
            assert identity.account_id == int(rows[0]["id"])
        finally:
            check_auth.close()
        kb_rows = conn.execute("SELECT id FROM knowledge_bases WHERE account_id = ?", (int(rows[0]["id"]),)).fetchall()
        assert len(kb_rows) == 1
        all_kbs = conn.execute("SELECT kb.id FROM knowledge_bases kb LEFT JOIN accounts a ON a.id = kb.account_id WHERE kb.account_id IS NOT NULL AND a.id IS NULL").fetchall()
        assert len(all_kbs) == 0
    finally:
        conn.close()



def _signup_token(env, invitation_id: int, sub: str) -> str:
    from claire.api.accounts_routes.common import build_context
    from claire.api.accounts_routes.idp import create_signup_token
    from claire.api.security import WebRuntimeConfig

    ctx = build_context(env.settings, WebRuntimeConfig.from_settings(env.settings))
    return create_signup_token(ctx, invitation_id=invitation_id, provider_id="google", iss="https://accounts.google.com", sub=sub, email=None, display_name="Signup Person", pending_key=_pending_grant(env.settings), entry_digest=_google_digest())


class _FailingCommit(sqlite3.Connection):
    """A claire.db connection whose commit fails, as a disk error does: the transaction rolls back."""

    def commit(self) -> None:
        self.rollback()
        raise sqlite3.OperationalError("disk I/O error")


def test_idp_signup_writes_the_link_after_the_account_commit(test_env, monkeypatch):
    """XI3 (XF3, XF13): a failed claire.db commit leaves no link, no account, and gives the invitation use back. A good signup marks the link as the origin link and records the method `oidc:<entry id>`."""
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        inv = auth_db.create_invitation(auth_conn, max_uses=1, expires_in=3600, created_by=1)
    finally:
        auth_conn.close()
    real_create = accounts_store.create_member_account

    def _create_with_failing_commit(conn, **kwargs):
        # The real function runs, with all its SQL. Only the commit of claire.db fails.
        failing_conn = sqlite3.connect(test_env.settings.db_file, factory=_FailingCommit, timeout=30.0)
        failing_conn.row_factory = sqlite3.Row
        try:
            return real_create(failing_conn, **kwargs)
        finally:
            failing_conn.close()

    with monkeypatch.context() as patched:
        patched.setattr(accounts_store, "create_member_account", _create_with_failing_commit)
        failing = TestClient(test_env.app, base_url=PUBLIC_URL, raise_server_exceptions=False)
        resp_fail = _post_signup(failing, _signup_token(test_env, inv.id, "xi3_sub"), {"username": "xi3_person", "display_name": "XI3"})
    assert resp_fail.status_code == 500

    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        assert auth_conn.execute("SELECT COUNT(*) FROM account_identities WHERE sub = 'xi3_sub'").fetchone()[0] == 0
        inv_after = auth_db.get_invitation_by_id(auth_conn, inv.id)
        assert inv_after is not None
        assert inv_after.uses_count == 0
    finally:
        auth_conn.close()
    conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        assert accounts_store.AccountStore(conn).find_by_username("xi3_person") is None
    finally:
        conn.close()

    resp_ok = _post_signup(test_env.client, _signup_token(test_env, inv.id, "xi3_sub"), {"username": "xi3_person", "display_name": "XI3"})
    assert resp_ok.status_code == 200, resp_ok.text
    account_id = resp_ok.json()["account_id"]

    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        link = auth_db.find_account_identity(auth_conn, iss="https://accounts.google.com", sub="xi3_sub")
        assert link is not None and link.account_id == account_id and link.created_account is True
        assert [tuple(r) for r in auth_conn.execute("SELECT method, status FROM invitation_redemptions WHERE account_id = ?", (account_id,))] == [("oidc:google", "completed")]
        assert auth_db.list_completed_redemptions_by_invitations(auth_conn, [inv.id])[inv.id][0]["method"] == "oidc"
        assert auth_db.list_completed_redemptions_by_invitations(auth_conn, [inv.id])[inv.id][0]["idp_entry"] == "google"
    finally:
        auth_conn.close()


# XI4: failure pages of the callback ------------------------------------------------


def _start_flow(env, path: str = "/auth/oidc/google/start") -> str:
    """Start an IdP flow with a mocked authorization URL and return the saved `state`."""
    with patch.object(OidcClient, "create_authorization_url", new_callable=AsyncMock) as mock_auth_url:
        mock_auth_url.return_value = "https://accounts.google.com/o/oauth2/v2/auth?state=mock_state"
        resp = env.client.get(path, follow_redirects=False)
    assert resp.status_code == 302, resp.text
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(env.settings.data_dir))
    try:
        return str(auth_conn.execute("SELECT state FROM oidc_states WHERE key = ?", (env.client.cookies.get("claire_oidc_state"),)).fetchone()["state"])
    finally:
        auth_conn.close()


def test_callback_cancel_at_the_idp_returns_to_login_with_a_notice(test_env):
    """XI4 (XF6): `error=access_denied` is a cancel by the person. Claire returns to `/login` and shows a notice from its catalog."""
    state = _start_flow(test_env)
    resp = test_env.client.get(f"/auth/oidc/google/callback?state={state}&error=access_denied&error_description=SECRET-IDP-TEXT", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login?notice=idp_cancelled"
    page = test_env.client.get("/login?notice=idp_cancelled")
    assert page.status_code == 200
    assert 'data-login-notice="idp_cancelled"' in page.text
    assert "data-login-notice" not in test_env.client.get("/login?notice=not_in_the_list").text


def test_callback_failures_show_a_page_without_the_idp_text(test_env, caplog):
    """XI4 (XF6, XF8): a browser gets a localized page with a next step; the error text of the IdP and of the token check goes to the log only; a JSON client gets the error code."""
    from claire.api.oidc import OidcUnsupportedAlgorithmError, OidcVerificationError

    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        auth_db.create_invitation(auth_conn, code="XK4CDE2M", max_uses=2, expires_in=3600, created_by=1)
    finally:
        auth_conn.close()

    # 1. An error of the IdP that is not a cancel.
    state = _start_flow(test_env)
    with caplog.at_level("WARNING", logger="claire.api.idp"):
        resp = test_env.client.get(f"/auth/oidc/google/callback?state={state}&error=server_error&error_description=SECRET-IDP-TEXT", follow_redirects=False)
    assert resp.status_code == 400
    assert 'data-auth-message="idp_error"' in resp.text and 'href="/login"' in resp.text
    assert "SECRET-IDP-TEXT" not in resp.text
    assert "SECRET-IDP-TEXT" in caplog.text
    assert any("claire_oidc_state=" in h for h in resp.headers.get_list("set-cookie"))

    # 2. An HS256 ID token (Authentik without a signing key), in a signup flow: the page tells the cause and returns to the invitation.
    state = _start_flow(test_env, "/auth/oidc/google/start?invite=XK4CDE2M")
    with patch.object(OidcClient, "exchange_code", new_callable=AsyncMock, return_value={"id_token": "x.y.z", **_OFFLINE}), patch.object(OidcClient, "verify_id_token", new_callable=AsyncMock, side_effect=OidcUnsupportedAlgorithmError("HS256")):
        resp = test_env.client.get(f"/auth/oidc/google/callback?state={state}&code=c", follow_redirects=False)
    assert resp.status_code == 400
    assert 'data-auth-message="unsupported_id_token_algorithm"' in resp.text
    assert "RS256" in resp.text and 'href="/invite/XK4CDE2M"' in resp.text

    # 3. A failed token check: no text of the exception on the page; the JSON answer has the code only.
    for headers, expect_json in (({}, False), ({"Accept": "application/json"}, True)):
        state = _start_flow(test_env)
        with patch.object(OidcClient, "exchange_code", new_callable=AsyncMock, return_value={"id_token": "x.y.z", **_OFFLINE}), patch.object(OidcClient, "verify_id_token", new_callable=AsyncMock, side_effect=OidcVerificationError("Nonce mismatch: SECRET-CHECK-TEXT")):
            resp = test_env.client.get(f"/auth/oidc/google/callback?state={state}&code=c", headers=headers, follow_redirects=False)
        assert resp.status_code == 400
        assert "SECRET-CHECK-TEXT" not in resp.text
        if expect_json:
            assert resp.json() == {"error": "oidc_verification_failed"}
        else:
            assert 'data-auth-message="oidc_verification_failed"' in resp.text

    # 4. A callback without the state cookie.
    test_env.client.cookies.delete("claire_oidc_state")
    resp = test_env.client.get("/auth/oidc/google/callback?state=unknown&code=c", follow_redirects=False)
    assert resp.status_code == 400
    assert 'data-auth-message="invalid_callback_parameters"' in resp.text


def test_invitation_page_has_one_button_for_each_idp_entry_that_permits_signup(test_env):
    """XI5 (XF4): `/invite/{code}` links to the IdP signup of each enabled IdP entry with `allow_signup`, and to no other entry."""
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        auth_db.create_invitation(auth_conn, code="BTNCDE2K", max_uses=1, expires_in=3600, created_by=1)
    finally:
        auth_conn.close()
    page = test_env.client.get("/invite/BTNCDE2K")
    assert page.status_code == 200
    assert 'data-invite-idp="google" href="/auth/oidc/google/start?invite=BTNCDE2K"' in page.text
    assert 'data-invite-idp="keycloak"' in page.text

    auth_db.save_idp_providers(
        test_env.settings.data_dir,
        [
            IdpProviderMeta(id="google", type="oidc", display_name="Google Workspace", client_id="c", enabled=True, allow_signup=False, issuer="https://accounts.google.com"),
            IdpProviderMeta(id="keycloak", type="oidc", display_name="Company Keycloak", client_id="c", enabled=False, allow_signup=True, issuer="https://keycloak.example.com/realms/claire"),
        ],
    )
    page = test_env.client.get("/invite/BTNCDE2K")
    assert page.status_code == 200
    assert "data-invite-idp" not in page.text


def test_idp_signup_link_conflict_keeps_its_answer_when_the_account_delete_fails(test_env, monkeypatch, caplog):
    """XI3: on a link conflict after the account commit, the answer stays 409 also when the delete of the new account fails, and the log names the account that stays."""
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        inv = auth_db.create_invitation(auth_conn, max_uses=2, expires_in=3600, created_by=1)
    finally:
        auth_conn.close()
    real_create = accounts_store.create_member_account

    def _create_then_other_signup_links(conn, **kwargs):
        # Another signup with the same identity writes its link between the check and the account commit of this signup.
        new_account = real_create(conn, **kwargs)
        other = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
        try:
            auth_db.link_account_identity(other, iss="https://accounts.google.com", sub="xi3_race_sub", account_id=1, provider_id="google", created_account=False)
        finally:
            other.close()
        return new_account

    def _discard_fails(conn, new_account):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(accounts_store, "create_member_account", _create_then_other_signup_links)
    monkeypatch.setattr(accounts_store, "discard_new_member_account", _discard_fails)
    with caplog.at_level("ERROR", logger="claire.api.idp"):
        resp = _post_signup(test_env.client, _signup_token(test_env, inv.id, "xi3_race_sub"), {"username": "xi3_racer", "display_name": "Racer"})
    assert resp.status_code == 409
    assert resp.json()["error"] == "identity_already_linked"
    conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        stays = accounts_store.AccountStore(conn).find_by_username("xi3_racer")
    finally:
        conn.close()
    assert stays is not None
    assert f"account {stays.id}" in caplog.text
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        identity = auth_db.find_account_identity(auth_conn, iss="https://accounts.google.com", sub="xi3_race_sub")
        assert identity is not None
        assert identity.account_id == 1
        inv_after = auth_db.get_invitation_by_id(auth_conn, inv.id)
        assert inv_after is not None
        assert inv_after.uses_count == 0
    finally:
        auth_conn.close()


def test_idp_flow_failures_keep_the_place_of_the_start(test_env):
    """XI4: the next step of a failure is the page where the person started; a cancel shows a notice there; a JSON client gets a code; a start that cannot reach the IdP leaves no state row."""
    from claire.api.oidc import OidcDiscoveryError

    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        auth_db.create_invitation(auth_conn, code="NXTCDE2K", max_uses=2, expires_in=3600, created_by=1)
    finally:
        auth_conn.close()

    def _state_rows() -> int:
        conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
        try:
            return int(conn.execute("SELECT COUNT(*) FROM oidc_states").fetchone()[0])
        finally:
            conn.close()

    # 1. The IdP is not reachable at the start of a signup: 502 page with the link back to the invitation, and no state row.
    with patch.object(OidcClient, "create_authorization_url", new_callable=AsyncMock, side_effect=OidcDiscoveryError("connection refused\nFAKE LOG LINE")):
        resp = test_env.client.get("/auth/oidc/google/start?invite=NXTCDE2K", follow_redirects=False)
    assert resp.status_code == 502
    assert 'data-auth-message="idp_unavailable"' in resp.text and 'href="/invite/NXTCDE2K"' in resp.text
    assert _state_rows() == 0

    # 2. A cancel in a signup returns to the invitation, which shows the notice.
    state = _start_flow(test_env, "/auth/oidc/google/start?invite=NXTCDE2K")
    resp = test_env.client.get(f"/auth/oidc/google/callback?state={state}&error=access_denied", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/invite/NXTCDE2K?notice=idp_cancelled"
    assert any(h.startswith("claire_oidc_state=") for h in resp.headers.get_list("set-cookie"))
    assert _state_rows() == 0
    assert 'data-invite-notice="idp_cancelled"' in test_env.client.get("/invite/NXTCDE2K?notice=idp_cancelled").text
    assert "data-invite-notice" not in test_env.client.get("/invite/NXTCDE2K?notice=other").text

    # 3. A JSON client gets an error code for a cancel, not a redirect.
    state = _start_flow(test_env)
    resp = test_env.client.get(f"/auth/oidc/google/callback?state={state}&error=access_denied", headers={"Accept": "application/json"}, follow_redirects=False)
    assert resp.status_code == 400
    assert resp.json() == {"error": "idp_cancelled"}

    # 4. An error of the token check that is not an OIDC error still gives the page, and the IdP not reachable in the callback gives 502.
    for side_effect, status, code in ((AttributeError("'list' object has no attribute 'get'"), 400, "oidc_verification_failed"), (OidcDiscoveryError("timeout"), 502, "idp_unavailable")):
        state = _start_flow(test_env)
        with patch.object(OidcClient, "exchange_code", new_callable=AsyncMock, side_effect=side_effect):
            resp = test_env.client.get(f"/auth/oidc/google/callback?state={state}&code=c", follow_redirects=False)
        assert resp.status_code == status
        assert f'data-auth-message="{code}"' in resp.text
        assert "pwa-register" not in resp.text

    # 6. The start of a link when the IdP is not reachable: a JSON error for the console, not a 500.
    _login_admin(test_env)
    with patch.object(OidcClient, "create_authorization_url", new_callable=AsyncMock, side_effect=OidcDiscoveryError("timeout")):
        resp = test_env.client.post("/api/me/identities/oidc/google/start", headers=_SAME_ORIGIN)
    assert resp.status_code == 502
    assert resp.json() == {"error": "idp_unavailable"}


# XI6: step-up through the IdP ------------------------------------------------------


def _reauth_member(env, username: str, sub: str) -> tuple[int, TestClient]:
    """A member with no password, one link to the `google` entry, and a browser session whose step-up time is old."""
    conn = dbm.connect_existing(env.settings.db_file)
    try:
        member_id = accounts_store.create_member_account(conn, username=username, display_name=username, db_path=env.settings.db_file).account_id
    finally:
        conn.close()
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(env.settings.data_dir))
    try:
        auth_db.link_account_identity(auth_conn, iss="https://accounts.google.com", sub=sub, account_id=member_id, provider_id="google", created_account=True)
    finally:
        auth_conn.close()
    conn = dbm.connect_existing(env.settings.db_file)
    try:
        token = accounts_store.create_account_session(conn, account_id=member_id, scope="owner")
        conn.execute("UPDATE auth_sessions SET authenticated_at = authenticated_at - 3600 WHERE session_token = ?", (dbm.hash_session_token(token),))
        conn.commit()
    finally:
        conn.close()
    client = TestClient(env.app, base_url=PUBLIC_URL)
    # The cookie has the domain of the server, so a session cookie that the server sets again replaces it in the client and makes no second cookie.
    client.cookies.set("claire_session", token, domain="127.0.0.1", path="/")
    return member_id, client


def _start_reauth(env, client: TestClient, return_to: Any) -> tuple[str, dict[str, Any]]:
    """Start the step-up with a mocked authorization URL. Return the saved `state` and the keyword arguments that the client got."""
    with patch.object(OidcClient, "create_authorization_url", new_callable=AsyncMock, return_value="https://accounts.google.com/o/oauth2/v2/auth?state=mock_state") as mock_auth_url:
        resp = client.post("/api/auth/reauth/oidc/google/start", json={"return_to": return_to}, headers=_SAME_ORIGIN)
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"authorization_url": "https://accounts.google.com/o/oauth2/v2/auth?state=mock_state"}
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(env.settings.data_dir))
    try:
        row = auth_conn.execute("SELECT state, purpose FROM oidc_states WHERE key = ?", (client.cookies.get("claire_oidc_state"),)).fetchone()
    finally:
        auth_conn.close()
    assert row["purpose"] == "reauth"
    return str(row["state"]), dict(mock_auth_url.call_args.kwargs)


def _finish_reauth(client: TestClient, state: str, identity: ExternalIdentity):
    with patch.object(OidcClient, "exchange_code", new_callable=AsyncMock, return_value={"id_token": "x.y.z", **_OFFLINE}), patch.object(OidcClient, "verify_id_token", new_callable=AsyncMock, return_value=identity):
        return client.get(f"/auth/oidc/google/callback?state={state}&code=c", follow_redirects=False)


def test_step_up_through_the_idp(test_env):
    """XI6 (XF5): an account with no password confirms its identity at its linked IdP. The request asks the IdP for a new sign-in, and the callback needs the same identity and an `auth_time` after the start."""
    member_id, member = _reauth_member(test_env, "reauth_one", "reauth-sub-1")
    assert member.post("/api/me/username", json={"username": "reauth_renamed"}, headers=_SAME_ORIGIN).status_code == 401

    # The console bootstrap tells the dialogs: no password field, one IdP button.
    page = member.get("/account/security")
    assert page.status_code == 200
    bootstrap = json.loads(page.text.split('<script id="console-bootstrap" type="application/json">', 1)[1].split("</script>", 1)[0])
    assert bootstrap["reauth"] == {"password": False, "idps": [{"id": "google", "display_name": "Google Workspace"}]}
    assert "data-reauth-idps" in page.text

    state, kwargs = _start_reauth(test_env, member, "/settings/reader?kb=1")
    assert kwargs["extra_params"] == {"prompt": "login", "max_age": "0"}
    resp = _finish_reauth(member, state, ExternalIdentity(iss="https://accounts.google.com", sub="reauth-sub-1", auth_time=time.time()))
    assert resp.status_code == 303
    assert resp.headers["location"] == "/settings/reader?kb=1&reauth=done"
    assert member.post("/api/me/username", json={"username": "reauth_renamed"}, headers=_SAME_ORIGIN).status_code == 200

    # A return path that is not a console page becomes the security page.
    for bad in ("https://evil.example/account/x", "//evil.example/account/", "/login", "/account/../login", None, 7):
        state, _kwargs = _start_reauth(test_env, member, bad)
        resp = _finish_reauth(member, state, ExternalIdentity(iss="https://accounts.google.com", sub="reauth-sub-1", auth_time=time.time()))
        assert resp.headers["location"] == "/account/security?reauth=done", bad


def test_step_up_through_the_idp_refusals(test_env):
    """XI6: the callback refuses an old `auth_time`, a missing `auth_time`, another identity, and another browser session. The start refuses an entry that is not `oidc`, an entry with no link, and a credential that is not a browser session."""
    member_id, member = _reauth_member(test_env, "reauth_two", "reauth-sub-2")
    other_id, other = _reauth_member(test_env, "reauth_other", "reauth-sub-other")

    def _step_up_is_old() -> bool:
        return member.post("/api/me/username", json={"username": "reauth_two_new"}, headers=_SAME_ORIGIN).status_code == 401

    for identity, code in (
        (ExternalIdentity(iss="https://accounts.google.com", sub="reauth-sub-2", auth_time=time.time() - 3600), "reauth_not_fresh"),
        (ExternalIdentity(iss="https://accounts.google.com", sub="reauth-sub-2"), "reauth_not_fresh"),
        (ExternalIdentity(iss="https://accounts.google.com", sub="reauth-sub-other", auth_time=time.time()), "reauth_identity_mismatch"),
        (ExternalIdentity(iss="https://accounts.google.com", sub="not-linked", auth_time=time.time()), "reauth_identity_mismatch"),
    ):
        state, _kwargs = _start_reauth(test_env, member, "/account/security")
        resp = _finish_reauth(member, state, identity)
        assert resp.status_code == 403, code
        assert f'data-auth-message="{code}"' in resp.text and 'href="/account/security"' in resp.text
        assert _step_up_is_old()

    # The callback arrives in a browser whose session is of another account.
    state, _kwargs = _start_reauth(test_env, member, "/account/security")
    other_session = other.cookies.get("claire_session")
    assert other_session is not None
    member.cookies.set("claire_session", other_session, domain="127.0.0.1", path="/")
    resp = _finish_reauth(member, state, ExternalIdentity(iss="https://accounts.google.com", sub="reauth-sub-2", auth_time=time.time()))
    assert resp.status_code == 403
    assert 'data-auth-message="step_up_requires_session"' in resp.text
    assert other.post("/api/me/username", json={"username": "reauth_other_new"}, headers=_SAME_ORIGIN).status_code == 401

    # A cancel at the IdP returns to the console page with the result parameter.
    _member_id, fresh = _reauth_member(test_env, "reauth_three", "reauth-sub-3")
    state, _kwargs = _start_reauth(test_env, fresh, "/account/security")
    resp = fresh.get(f"/auth/oidc/google/callback?state={state}&error=access_denied", follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"] == "/account/security?reauth=cancelled"

    # Start refusals.
    assert fresh.post("/api/auth/reauth/oidc/keycloak/start", json={}, headers=_SAME_ORIGIN).status_code == 400
    assert fresh.post("/api/auth/reauth/oidc/unknown/start", json={}, headers=_SAME_ORIGIN).status_code == 404
    _login_admin(test_env)
    resp = test_env.client.post("/api/auth/reauth/oidc/google/start", json={}, headers=_SAME_ORIGIN)
    assert resp.status_code == 409 and resp.json()["error"] == "identity_not_linked"
    assert TestClient(test_env.app, base_url=PUBLIC_URL).post("/api/auth/reauth/oidc/google/start", json={}, headers=_SAME_ORIGIN).status_code in (401, 403, 404)


def test_one_oidc_client_for_each_idp_entry(test_env):
    """XI6 (XF12): two requests for the same IdP entry use one client object, so its discovery cache lives between requests. A changed entry gets a new client."""
    from dataclasses import replace

    from claire.api.accounts_routes.idp import get_auth_client

    entry = IdpProviderMeta(id="cache-test", type="oidc", display_name="Cache", client_id="c", issuer="https://cache.example.org", client_secret="s1")
    first = get_auth_client(entry)
    assert get_auth_client(replace(entry)) is first
    assert get_auth_client(replace(entry, client_secret="s2")) is not first
    assert get_auth_client(replace(entry, issuer="https://cache2.example.org")) is not get_auth_client(entry)


def test_idp_signup_route_answers_and_cookie_life(test_env):
    """XI5: the signup route refuses a request that does not prove the same origin; a client that sends JSON gets JSON for each answer; the signup cookie goes away at each end; a reserved USERNAME holds on the IdP path; a browser gets the form with the identity and a 303 at the end."""
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        inv = auth_db.create_invitation(auth_conn, code="RSVCDE2K", max_uses=1, expires_in=3600, created_by=1, reserved_username="Reserved_One")
    finally:
        auth_conn.close()
    token = _signup_token(test_env, inv.id, "xi5_sub")

    def _client(with_token: str | None = token) -> TestClient:
        client = TestClient(test_env.app, base_url=PUBLIC_URL)
        if with_token is not None:
            client.cookies.set("claire_oidc_signup", with_token, domain="127.0.0.1", path="/auth/oidc/signup")
        return client

    def _cookie_cleared(resp) -> bool:
        return any(h.startswith('claire_oidc_signup="";') or h.startswith("claire_oidc_signup=;") for h in resp.headers.get_list("set-cookie"))

    # The handler checks the origin for each body type: no `Origin` and no `Sec-Fetch-Site`, and `same-site`, are refused.
    assert _client().post("/auth/oidc/signup", json={"username": "Reserved_One"}).status_code == 403
    assert _client().post("/auth/oidc/signup", data={"username": "Reserved_One"}, headers={"Origin": PUBLIC_URL, "Sec-Fetch-Site": "same-site"}).status_code == 403

    # No cookie: GET, HEAD, and POST give the failure answer. A JSON body with no `Accept` header still gets JSON.
    bare = _client(None)
    assert bare.get("/auth/oidc/signup").status_code == 400
    assert bare.head("/auth/oidc/signup").status_code == 400
    resp = bare.post("/auth/oidc/signup", json={"username": "x"}, headers=_SAME_ORIGIN)
    assert resp.status_code == 400 and resp.json() == {"error": "invalid_or_expired_signup_token"}

    # A token after its 10 minutes: the page sends the person back to the invitation, and the cookie goes away.
    from claire.api.accounts_routes import idp as idp_routes
    from claire.api.accounts_routes.common import build_context
    from claire.api.security import WebRuntimeConfig

    ctx = build_context(test_env.settings, WebRuntimeConfig.from_settings(test_env.settings))
    old_token = idp_routes.create_signup_token(ctx, invitation_id=inv.id, provider_id="google", iss="https://accounts.google.com", sub="xi5_old", email=None, display_name=None, now=time.time() - 3600, pending_key=_pending_grant(test_env.settings), entry_digest=_google_digest())
    resp = _client(old_token).get("/auth/oidc/signup")
    assert resp.status_code == 400 and 'href="/invite/RSVCDE2K"' in resp.text and _cookie_cleared(resp)

    # The form names the IdP entry and the identity, and holds the reserved USERNAME.
    browser = _client()
    form = browser.get("/auth/oidc/signup")
    assert form.status_code == 200
    assert "Google Workspace" in form.text and "Signup Person" in form.text and "data-signup-reserved" in form.text
    assert 'value="Reserved_One"' in form.text and " readonly" in form.text and "autofocus" not in form.text
    assert browser.head("/auth/oidc/signup").status_code == 200
    resp = browser.post("/auth/oidc/signup", data={"username": "another_name", "display_name": "X"}, headers=_SAME_ORIGIN, follow_redirects=False)
    assert resp.status_code == 400 and 'value="Reserved_One"' in resp.text and not _cookie_cleared(resp)
    resp = browser.post("/auth/oidc/signup", json={"username": "another_name"}, headers=_SAME_ORIGIN)
    assert resp.status_code == 400 and resp.json() == {"error": "reserved_username_mismatch"}

    # The browser success: 303 to the home of the account, a session, and no signup cookie.
    resp = browser.post("/auth/oidc/signup", data={"username": "Reserved_One", "display_name": ""}, headers=_SAME_ORIGIN, follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"] == "/@Reserved_One/"
    assert any(h.startswith("claire_session=") for h in resp.headers.get_list("set-cookie")) and _cookie_cleared(resp)

    # The same token again: the identity has an account now. A JSON body gets JSON, and the cookie goes away.
    resp = _client().post("/auth/oidc/signup", json={"username": "Reserved_One"}, headers=_SAME_ORIGIN)
    assert resp.status_code == 409 and resp.json() == {"error": "identity_already_linked"} and _cookie_cleared(resp)


# XI8: trusted signup -----------------------------------------------------------------


def _set_trusted(env, **changes: Any) -> None:
    """Make the `google` entry a trusted IdP entry through the administrator API."""
    _login_admin(env)
    resp = env.client.put("/api/admin/idp", json={"providers": [_entry(trusted_signup=True, **changes), _keycloak_entry()]}, headers=_SAME_ORIGIN)
    assert resp.status_code == 200, resp.text


def _first_sign_in(env, client: TestClient, sub: str, claims: dict[str, Any], *, display_name: str | None = "Trusted Person", token: dict[str, Any] | None = None):
    """A sign-in (no invitation) through the `google` entry, with a mocked IdP. `token` is the token response (default: an ID token with an offline grant)."""
    with patch.object(OidcClient, "create_authorization_url", new_callable=AsyncMock, return_value="https://accounts.google.com/o/oauth2/v2/auth?state=mock_state"):
        assert client.get("/auth/oidc/google/start", follow_redirects=False).status_code == 302
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(env.settings.data_dir))
    try:
        state = str(auth_conn.execute("SELECT state FROM oidc_states WHERE key = ?", (client.cookies.get("claire_oidc_state"),)).fetchone()["state"])
    finally:
        auth_conn.close()
    identity = ExternalIdentity(iss="https://accounts.google.com", sub=sub, email=f"{sub}@example.org", display_name=display_name, claims=claims)
    with patch.object(OidcClient, "exchange_code", new_callable=AsyncMock, return_value={"id_token": "x.y.z", **_OFFLINE} if token is None else token), patch.object(OidcClient, "verify_id_token", new_callable=AsyncMock, return_value=identity):
        return client.get(f"/auth/oidc/google/callback?state={state}&code=c", follow_redirects=False)


def test_trusted_signup_with_a_claim_filter(test_env):
    """XI8 (XD1, XA4, XA12): on a trusted IdP entry, a person whose ID token claim matches the filter makes an account at the first sign-in, with no invitation. A person who does not match needs an invitation."""
    _set_trusted(test_env, signup_claim="groups", signup_claim_values=["claire-users", "staff"])
    listed = next(p for p in test_env.client.get("/api/admin/idp").json()["providers"] if p["id"] == "google")
    assert (listed["trusted_signup"], listed["signup_claim"], listed["signup_claim_values"], listed["linked_accounts"]) == (True, "groups", ["claire-users", "staff"], 0)
    assert listed["callback_url"] == f"{PUBLIC_URL}/auth/oidc/google/callback"
    assert listed["backchannel_logout_url"] == f"{PUBLIC_URL}/auth/oidc/google/backchannel-logout"
    assert listed["post_logout_redirect_url"] == f"{PUBLIC_URL}/login"

    # bob is not in an accepted group: the invitation page stays, and nothing is made.
    for claims in ({"groups": ["other"]}, {"groups": "other"}, {}, {"groups": [7, None]}, {"groups": {"claire-users": True}}):
        bob = TestClient(test_env.app, base_url=PUBLIC_URL)
        resp = _first_sign_in(test_env, bob, "bob-sub", claims)
        assert resp.status_code == 403, claims
        assert 'data-auth-message="invite_required"' in resp.text
        assert not any(h.startswith("claire_oidc_signup=") and "Max-Age=600" in h for h in resp.headers.get_list("set-cookie"))

    # alice is in an accepted group (a list claim; a string claim also matches).
    alice = TestClient(test_env.app, base_url=PUBLIC_URL)
    resp = _first_sign_in(test_env, alice, "alice-sub", {"groups": ["x", "claire-users"]})
    assert resp.status_code == 303 and resp.headers["location"] == "/auth/oidc/signup"
    form = alice.get("/auth/oidc/signup")
    assert form.status_code == 200 and "alice-sub@example.org" in form.text and "Trusted Person" in form.text
    resp = alice.post("/auth/oidc/signup", data={"username": "alice_trusted", "display_name": "Alice"}, headers=_SAME_ORIGIN, follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"] == "/@alice_trusted/"

    conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        alice_account = accounts_store.AccountStore(conn).find_by_username("alice_trusted")
        assert alice_account is not None
        alice_id = alice_account.id
    finally:
        conn.close()
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        link = auth_db.find_account_identity(auth_conn, iss="https://accounts.google.com", sub="alice-sub")
        assert link is not None and link.account_id == alice_id and link.created_account is True
        assert auth_conn.execute("SELECT COUNT(*) FROM invitation_redemptions").fetchone()[0] == 0
        assert not auth_db.has_password(auth_conn, alice_id)
    finally:
        auth_conn.close()
    assert _audit_details(test_env, "identity.signup")[0] == {"provider": "google", "invitation": False}

    # The signup trace shows the origin `idp` with the IdP entry.
    node = next(n for n in test_env.client.get("/api/admin/accounts/signup-trace").json()["accounts"] if n["username"] == "alice_trusted")
    assert (node["origin"], node["signup_method"], node["signup_idp_entry"]) == ("idp", "oidc", "google")

    # The second sign-in of alice is a normal sign-in.
    again = TestClient(test_env.app, base_url=PUBLIC_URL)
    resp = _first_sign_in(test_env, again, "alice-sub", {"groups": []})
    assert resp.status_code == 302 and any(h.startswith("claire_session=") for h in resp.headers.get_list("set-cookie"))

    string_claim = TestClient(test_env.app, base_url=PUBLIC_URL)
    assert _first_sign_in(test_env, string_claim, "carol-sub", {"groups": "staff"}).status_code == 303


def test_trusted_signup_limits(test_env):
    """XI8: no filter accepts each person of the IdP; an entry that is not trusted keeps the invitation rule; trust that the administrator removed before the submit stops the signup; single mode has no signup."""
    # Not trusted: the invitation rule.
    stranger = TestClient(test_env.app, base_url=PUBLIC_URL)
    assert _first_sign_in(test_env, stranger, "dave-sub", {"groups": ["claire-users"]}).status_code == 403

    # Trusted with no filter: each person that the IdP authenticates. A name claim that is not a valid display name is not put in the form.
    _set_trusted(test_env)
    dave = TestClient(test_env.app, base_url=PUBLIC_URL)
    resp = _first_sign_in(test_env, dave, "dave-sub", {}, display_name="x" * 200)
    assert resp.status_code == 303
    assert "x" * 65 not in dave.get("/auth/oidc/signup").text

    # The administrator removes the trust before dave submits the form.
    assert test_env.client.put("/api/admin/idp", json={"providers": [_entry(), _keycloak_entry()]}, headers=_SAME_ORIGIN).status_code == 200
    resp = dave.post("/auth/oidc/signup", data={"username": "dave_trusted", "display_name": "Dave"}, headers=_SAME_ORIGIN, follow_redirects=False)
    assert resp.status_code == 403 and 'data-auth-message="invite_required"' in resp.text
    conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        store = accounts_store.AccountStore(conn)
        assert store.find_by_username("dave_trusted") is None
        # Single mode: the trusted entry makes no account.
        store.set_setting("mode", "single", updated_by=1)
    finally:
        conn.close()
    _set_trusted(test_env)
    erin = TestClient(test_env.app, base_url=PUBLIC_URL)
    assert _first_sign_in(test_env, erin, "erin-sub", {}).status_code == 403


def test_admin_sets_and_removes_the_idp_client_secret(test_env, monkeypatch):
    """XI9 (XD2): the administrator sets the client secret with step-up; no answer returns it; the token exchange uses it; the removal of the IdP entry removes it."""
    _login_admin(test_env)
    secret = "console-secret-value-123"

    def _configured() -> dict[str, bool]:
        return {p["id"]: p["secret_configured"] for p in test_env.client.get("/api/admin/idp").json()["providers"]}

    assert _configured() == {"google": False, "keycloak": False}
    for body in ({}, {"client_secret": ""}, {"client_secret": "   "}, {"client_secret": 7}, {"client_secret": "x", "other": 1}, {"client_secret": "a\nb"}):
        assert test_env.client.put("/api/admin/idp/google/secret", json=body, headers=_SAME_ORIGIN).status_code == 400, body
    assert test_env.client.put("/api/admin/idp/unknown/secret", json={"client_secret": secret}, headers=_SAME_ORIGIN).status_code == 404

    resp = test_env.client.put("/api/admin/idp/google/secret", json={"client_secret": secret}, headers=_SAME_ORIGIN)
    assert resp.status_code == 200 and resp.json() == {"ok": True, "secret_configured": True}
    assert _configured() == {"google": True, "keycloak": False}
    assert secret not in test_env.client.get("/api/admin/idp").text
    assert secret not in test_env.client.get("/admin/idp").text
    assert secret not in (test_env.settings.data_dir / "auth" / "idp_providers.json").read_text(encoding="utf-8")
    assert _audit_details(test_env, "idp.secret_set") == [{"provider": "google"}]

    # The token exchange of the entry gets the stored secret.
    from claire.api.accounts_routes.idp import find_provider, get_auth_client
    from claire.api.accounts_routes.common import build_context
    from claire.api.security import WebRuntimeConfig

    ctx = build_context(test_env.settings, WebRuntimeConfig.from_settings(test_env.settings))
    provider = find_provider(ctx, "google", include_secrets=True)
    assert provider is not None
    assert get_auth_client(provider).client_secret == secret

    # Step-up: an old authentication gets 401 and changes nothing.
    _expire_step_up(test_env)
    assert test_env.client.delete("/api/admin/idp/google/secret", headers=_SAME_ORIGIN).status_code == 401
    assert _configured()["google"] is True
    _login_admin(test_env)
    resp = test_env.client.delete("/api/admin/idp/google/secret", headers=_SAME_ORIGIN)
    assert resp.status_code == 200 and resp.json() == {"ok": True, "secret_configured": False}
    assert _configured()["google"] is False
    assert _audit_details(test_env, "idp.secret_clear") == [{"provider": "google"}]

    # The removal of an IdP entry removes its secret: a later entry with the same ID starts with no secret.
    assert test_env.client.put("/api/admin/idp/keycloak/secret", json={"client_secret": secret}, headers=_SAME_ORIGIN).status_code == 200
    assert test_env.client.put("/api/admin/idp", json={"providers": [_entry()]}, headers=_SAME_ORIGIN).status_code == 200
    assert test_env.client.put("/api/admin/idp", json={"providers": [_entry(), _keycloak_entry()]}, headers=_SAME_ORIGIN).status_code == 200
    assert _configured() == {"google": False, "keycloak": False}

    # A member cannot reach the routes.
    assert TestClient(test_env.app, base_url=PUBLIC_URL).put("/api/admin/idp/google/secret", json={"client_secret": secret}, headers=_SAME_ORIGIN).status_code in (401, 403, 404)


def test_app_start_imports_the_idp_client_secret_one_time(test_env, monkeypatch):
    """XI9 (XA10): the first start after the upgrade imports the variable of an IdP entry that has no stored secret. A later start does not import again."""
    # The state before the upgrade: auth.db has no record of the import.
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        auth_conn.execute("DELETE FROM meta WHERE key = ?", (auth_db.IDP_SECRET_IMPORT_DONE_KEY,))
        auth_conn.commit()
    finally:
        auth_conn.close()
    monkeypatch.setenv("CLAIRE_OIDC_GOOGLE_CLIENT_SECRET", "start-import-secret")
    server.create_app(test_env.settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    by_id = {entry.id: entry for entry in auth_db.load_idp_providers(test_env.settings.data_dir, include_secrets=True)}
    assert by_id["google"].client_secret == "start-import-secret" and by_id["keycloak"].secret_configured is False

    monkeypatch.setenv("CLAIRE_OIDC_KEYCLOAK_CLIENT_SECRET", "too-late")
    server.create_app(test_env.settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    assert {entry.id: entry.secret_configured for entry in auth_db.load_idp_providers(test_env.settings.data_dir)} == {"google": True, "keycloak": False}


# XI10: session end -------------------------------------------------------------------


def _idp_sign_in(env, sub: str, *, sid: str | None, entry: str = "google") -> tuple[TestClient, str]:
    """Sign in a linked identity through an IdP entry with a mocked IdP. Return the client and the session token."""
    client = TestClient(env.app, base_url=PUBLIC_URL)
    with patch.object(OidcClient, "create_authorization_url", new_callable=AsyncMock, return_value="https://accounts.google.com/o/oauth2/v2/auth?state=mock_state"):
        assert client.get(f"/auth/oidc/{entry}/start", follow_redirects=False).status_code == 302
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(env.settings.data_dir))
    try:
        state = str(auth_conn.execute("SELECT state FROM oidc_states WHERE key = ?", (client.cookies.get("claire_oidc_state"),)).fetchone()["state"])
    finally:
        auth_conn.close()
    identity = ExternalIdentity(iss="https://accounts.google.com", sub=sub, sid=sid)
    with patch.object(OidcClient, "exchange_code", new_callable=AsyncMock, return_value={"id_token": f"id-token-of-{sub}-{sid}"}), patch.object(OidcClient, "verify_id_token", new_callable=AsyncMock, return_value=identity):
        resp = client.get(f"/auth/oidc/{entry}/callback?state={state}&code=c", follow_redirects=False)
    assert resp.status_code == 302, resp.text
    return client, str(client.cookies.get("claire_session"))


def _session_alive(env, token: str) -> bool:
    conn = dbm.connect_existing(env.settings.db_file)
    try:
        return conn.execute("SELECT 1 FROM auth_sessions WHERE session_token = ?", (dbm.hash_session_token(token),)).fetchone() is not None
    finally:
        conn.close()


def _post_logout_token(env, claims):
    from claire.api.oidc import LogoutClaims

    assert isinstance(claims, LogoutClaims)
    with patch.object(OidcClient, "verify_logout_token", new_callable=AsyncMock, return_value=claims):
        # The request of the IdP server: no cookie, no `Origin`.
        return TestClient(env.app, base_url=PUBLIC_URL).post("/auth/oidc/google/backchannel-logout", data={"logout_token": "signed.logout.token"})


def test_idp_session_has_a_maximum_age_and_an_idp_record(test_env):
    """XI10 (XA5, XA7): a session from an IdP sign-in ends 12 hours after the sign-in at the latest, and auth.db records its IdP side. A password session has no maximum."""
    member_id = _insert_member(test_env, "max_age_one", 222222401)
    _link_and_password(test_env, member_id, "max-age-sub")
    _client, token = _idp_sign_in(test_env, "max-age-sub", sid="sid-1")
    admin_token = _login_admin(test_env)
    conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        row = conn.execute("SELECT created_at, expires_at, max_expires_at FROM auth_sessions WHERE session_token = ?", (dbm.hash_session_token(token),)).fetchone()
        assert row["max_expires_at"] == row["created_at"] + 43200 == row["expires_at"]
        assert conn.execute("SELECT max_expires_at FROM auth_sessions WHERE session_token = ?", (dbm.hash_session_token(admin_token),)).fetchone()[0] is None
    finally:
        conn.close()
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        record = auth_conn.execute("SELECT account_id, provider_id, iss, sub, sid, id_token, expires_at FROM idp_sessions WHERE session_nonce = ?", (dbm.hash_session_token(token),)).fetchone()
    finally:
        auth_conn.close()
    assert tuple(record)[:6] == (member_id, "google", "https://accounts.google.com", "max-age-sub", "sid-1", "id-token-of-max-age-sub-sid-1")
    assert record["expires_at"] == row["max_expires_at"]


def test_backchannel_logout_by_sid_and_by_sub(test_env):
    """XI10 (XD3, revised XA6): a logout token with `sid` ends the Claire sessions of that IdP session; a logout token with `sub` only ends all sessions of the account that came from this IdP entry. A password session and the OAuth tokens of the account stay. A used `jti` and a token that is not valid get 400."""
    from claire.api.oidc import LogoutClaims, OidcVerificationError

    member_id = _insert_member(test_env, "bcl_one", 222222402)
    other_id = _insert_member(test_env, "bcl_other", 222222403)
    _link_and_password(test_env, member_id, "bcl-sub")
    _link_and_password(test_env, other_id, "bcl-other-sub")
    _c1, session_a = _idp_sign_in(test_env, "bcl-sub", sid="sid-A")
    _c2, session_a2 = _idp_sign_in(test_env, "bcl-sub", sid="sid-A")
    _c3, session_b = _idp_sign_in(test_env, "bcl-sub", sid="sid-B")
    _c4, session_other = _idp_sign_in(test_env, "bcl-other-sub", sid="sid-C")
    conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        password_session = accounts_store.create_account_session(conn, account_id=member_id, scope="owner")
        conn.execute("INSERT INTO oauth_tokens (token, refresh_token, client_id, created_at, expires_at, account_id) VALUES ('oauth-access-token-of-bcl', 'oauth-refresh-token-of-bcl', 'client', ?, ?, ?)", (time.time(), time.time() + 3600, member_id))
        conn.commit()
    finally:
        conn.close()
    now = time.time()

    # By `sid`: the two sessions of IdP session A go. The answer is 200 with an empty body and `no-store`.
    resp = _post_logout_token(test_env, LogoutClaims(iss="https://accounts.google.com", sub="bcl-sub", sid="sid-A", jti="jti-1", iat=now, exp=now + 120))
    assert (resp.status_code, resp.content, resp.headers["cache-control"]) == (200, b"", "no-store")
    assert [_session_alive(test_env, t) for t in (session_a, session_a2, session_b, session_other, password_session)] == [False, False, True, True, True]
    assert _audit_details(test_env, "idp.backchannel_logout")[0] == {"provider": "google", "by": "sid", "sessions": 2, "oauth_revoked": False}

    # The same `jti` again: refused, and nothing changes.
    resp = _post_logout_token(test_env, LogoutClaims(iss="https://accounts.google.com", sub="bcl-sub", sid="sid-B", jti="jti-1", iat=now, exp=now + 120))
    assert resp.status_code == 400 and resp.json() == {"error": "invalid_request"}
    assert _session_alive(test_env, session_b)

    # By `sub` only: each session of the account from this IdP entry goes. The password session, the other account, and the OAuth token stay.
    _c5, session_d = _idp_sign_in(test_env, "bcl-sub", sid=None)
    resp = _post_logout_token(test_env, LogoutClaims(iss="https://accounts.google.com", sub="bcl-sub", sid=None, jti="jti-2", iat=now, exp=None))
    assert resp.status_code == 200
    assert [_session_alive(test_env, t) for t in (session_b, session_d, session_other, password_session)] == [False, False, True, True]
    assert _audit_details(test_env, "idp.backchannel_logout")[0] == {"provider": "google", "by": "sub", "sessions": 2, "oauth_revoked": False}
    conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        assert conn.execute("SELECT COUNT(*) FROM oauth_tokens WHERE account_id = ? AND revoked_at IS NULL", (member_id,)).fetchone()[0] == 1
    finally:
        conn.close()
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        assert [r[0] for r in auth_conn.execute("SELECT session_nonce FROM idp_sessions ORDER BY session_nonce")] == [dbm.hash_session_token(session_other)]
    finally:
        auth_conn.close()

    # A logout token for an identity with no link is valid and changes nothing.
    assert _post_logout_token(test_env, LogoutClaims(iss="https://accounts.google.com", sub="nobody", sid=None, jti="jti-3", iat=now, exp=None)).status_code == 200

    # A token that the check refuses, a missing form field, and an unknown IdP entry: 400.
    bare = TestClient(test_env.app, base_url=PUBLIC_URL)
    with patch.object(OidcClient, "verify_logout_token", new_callable=AsyncMock, side_effect=OidcVerificationError("Logout token: issuer mismatch")):
        resp = bare.post("/auth/oidc/google/backchannel-logout", data={"logout_token": "x.y.z"})
    assert resp.status_code == 400 and resp.json() == {"error": "invalid_request"} and resp.headers["cache-control"] == "no-store"
    assert bare.post("/auth/oidc/google/backchannel-logout", data={}).status_code == 400
    assert bare.post("/auth/oidc/unknown/backchannel-logout", data={"logout_token": "x.y.z"}).status_code == 400
    assert _session_alive(test_env, session_other)


def test_claire_logout_ends_the_idp_session(test_env):
    """XI10 (XA8): the logout of a session from an IdP sign-in goes to the end-session endpoint of the IdP with `id_token_hint`, `post_logout_redirect_uri`, and `client_id`. A password session and an IdP with no end-session endpoint use the normal logout."""
    from urllib.parse import parse_qs, urlsplit as _urlsplit

    member_id = _insert_member(test_env, "rp_logout_one", 222222404)
    _link_and_password(test_env, member_id, "rp-sub")

    client, token = _idp_sign_in(test_env, "rp-sub", sid="sid-rp")
    with patch.object(OidcClient, "get_end_session_endpoint", new_callable=AsyncMock, return_value="https://accounts.google.com/logout?realm=a"):
        resp = client.post("/logout", headers=_SAME_ORIGIN, follow_redirects=False)
    assert resp.status_code == 303
    target = _urlsplit(resp.headers["location"])
    assert (target.scheme, target.netloc, target.path) == ("https", "accounts.google.com", "/logout")
    assert parse_qs(target.query) == {"realm": ["a"], "id_token_hint": ["id-token-of-rp-sub-sid-rp"], "post_logout_redirect_uri": [f"{PUBLIC_URL}/login"], "client_id": ["mock-google-client-id"]}
    assert resp.headers["clear-site-data"] == '"cookies", "storage", "cache"'
    assert not _session_alive(test_env, token)
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        assert auth_conn.execute("SELECT COUNT(*) FROM idp_sessions").fetchone()[0] == 0
    finally:
        auth_conn.close()

    # An IdP with no end-session endpoint, and an IdP that Claire cannot reach: the normal logout.
    from claire.api.oidc import OidcDiscoveryError

    for mock_factory in (lambda: AsyncMock(return_value=None), lambda: AsyncMock(side_effect=OidcDiscoveryError("timeout"))):
        client, token = _idp_sign_in(test_env, "rp-sub", sid="sid-rp2")
        with patch.object(OidcClient, "get_end_session_endpoint", new_callable=mock_factory):
            resp = client.post("/logout", headers=_SAME_ORIGIN, follow_redirects=False)
        assert (resp.status_code, resp.headers["location"]) == (303, "/login")
        assert not _session_alive(test_env, token)

    # A password session: the normal logout, and no call to the IdP.
    _login_admin(test_env)
    with patch.object(OidcClient, "get_end_session_endpoint", new_callable=AsyncMock, return_value="https://accounts.google.com/logout") as end_session:
        resp = test_env.client.post("/logout", headers=_SAME_ORIGIN, follow_redirects=False)
    assert (resp.status_code, resp.headers["location"]) == (303, "/login")
    end_session.assert_not_called()


# XI11: password rule of an account that came from a trusted IdP ------------------------


def test_account_from_a_trusted_idp_has_no_usable_password(test_env):
    """XI11 (XD4, XA1 to XA3): while the IdP entry is trusted, an account that its signup created signs in through the IdP only. The password sign-in, the password step-up, the password change, and the unlink of the origin link are refused. The rule ends when the administrator turns the trust off. An account from `/setup` that links the trusted entry keeps its password."""
    _set_trusted(test_env)
    alice = TestClient(test_env.app, base_url=PUBLIC_URL)
    assert _first_sign_in(test_env, alice, "managed-sub", {}).status_code == 303
    assert alice.post("/auth/oidc/signup", data={"username": "managed_alice", "display_name": "Alice"}, headers=_SAME_ORIGIN, follow_redirects=False).status_code == 303
    conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        alice_account = accounts_store.AccountStore(conn).find_by_username("managed_alice")
        assert alice_account is not None
        alice_id = alice_account.id
    finally:
        conn.close()
    # A password row that exists (XA2: Claire does not delete it; the rule applies at use time).
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        auth_db.set_password(auth_conn, alice_id, MEMBER_PASSWORD, username="managed_alice")
        # XA1: the administrator (made by `/setup`) links the trusted entry later. That link is not an origin link.
        auth_db.link_account_identity(auth_conn, iss="https://accounts.google.com", sub="admin-google-sub", account_id=1, provider_id="google", created_account=False)
    finally:
        auth_conn.close()

    def _password_login(username: str, password: str):
        return TestClient(test_env.app, base_url=PUBLIC_URL).post("/login", data={"username": username, "password": password}, headers=_SAME_ORIGIN, follow_redirects=False)

    # Sign-in: the correct password gets the text with the IdP name and no session. A wrong password gets the one failure text.
    resp = _password_login("managed_alice", MEMBER_PASSWORD)
    assert resp.status_code == 401 and "Google Workspace" in resp.text
    assert not any(h.startswith("claire_session=") for h in resp.headers.get_list("set-cookie"))
    wrong = _password_login("managed_alice", "WrongPassword123!")
    assert wrong.status_code == 401 and "Google Workspace" not in wrong.text.split("idp-links")[0]
    assert _password_login("admin_master", ADMIN_PASSWORD).status_code == 303

    # The session of alice comes from the signup (a fresh authentication).
    assert alice.post("/api/auth/reauth", json={"password": MEMBER_PASSWORD}, headers=_SAME_ORIGIN).json() == {"error": "password_managed_by_idp"}
    resp = alice.post("/api/me/password", json={"current_password": MEMBER_PASSWORD, "new_password": "AnotherPassword123!"}, headers=_SAME_ORIGIN)
    assert resp.status_code == 409 and resp.json() == {"error": "password_managed_by_idp"}
    identities = alice.get("/api/me/identities").json()
    assert [(i["sub"], i["managed"]) for i in identities] == [("managed-sub", True)]
    resp = alice.delete("/api/me/identities/oidc/google?sub=managed-sub", headers=_SAME_ORIGIN)
    assert resp.status_code == 409 and resp.json() == {"error": "identity_managed_by_idp"}

    page = alice.get("/account/security")
    assert page.status_code == 200
    assert "data-account-managed" in page.text and 'data-settings-form="password"' not in page.text
    bootstrap = json.loads(page.text.split('<script id="console-bootstrap" type="application/json">', 1)[1].split("</script>", 1)[0])
    assert bootstrap["reauth"] == {"password": False, "idps": [{"id": "google", "display_name": "Google Workspace"}]}
    assert bootstrap["settings_account"]["managed_by_idp"] == "Google Workspace"

    # The administrator account is not managed: its identity list has no managed link.
    _login_admin(test_env)
    assert [i["managed"] for i in test_env.client.get("/api/me/identities").json()] == [False]

    # The administrator turns the trust off: the rule ends (XA2), and the password works again.
    assert test_env.client.put("/api/admin/idp", json={"providers": [_entry(), _keycloak_entry()]}, headers=_SAME_ORIGIN).status_code == 200
    assert _password_login("managed_alice", MEMBER_PASSWORD).status_code == 303
    assert alice.post("/api/auth/reauth", json={"password": MEMBER_PASSWORD}, headers=_SAME_ORIGIN).status_code == 200
    assert 'data-settings-form="password"' in alice.get("/account/security").text
    resp = alice.delete("/api/me/identities/oidc/google?sub=managed-sub", headers=_SAME_ORIGIN)
    assert resp.status_code == 200
    assert _audit_details(test_env, "identity.unlink")[0] == {"iss": "https://accounts.google.com", "provider": "google"}


# XI12: check of an IdP entry -----------------------------------------------------------


def test_admin_idp_entry_check(test_env, monkeypatch):
    """XI12 (XG5): the check reads the discovery document and the JWKS of the IdP now and reports what Claire needs. The answer holds no text of the IdP error."""
    import ssl

    import httpx

    from claire.api.accounts_routes import idp as idp_routes

    documents: dict[str, Any] = {
        "https://accounts.google.com/.well-known/openid-configuration": {
            "issuer": "https://accounts.google.com/",
            "authorization_endpoint": "https://accounts.google.com/auth",
            "token_endpoint": "https://accounts.google.com/token",
            "jwks_uri": "https://accounts.google.com/jwks",
            "end_session_endpoint": "https://accounts.google.com/logout",
            "backchannel_logout_supported": True,
            "backchannel_logout_session_supported": True,
            "id_token_signing_alg_values_supported": ["HS256", "RS256", "PS256"],
            "scopes_supported": ["openid", "offline_access"],
        },
        "https://accounts.google.com/jwks": {"keys": [{"kty": "RSA", "kid": "a"}, {"kty": "EC", "kid": "b"}, "not-an-object"]},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        document = documents.get(str(request.url))
        return httpx.Response(200, json=document) if document is not None else httpx.Response(503, text="SECRET-IDP-ERROR-TEXT")

    real_client = httpx.AsyncClient

    def fake_client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        assert kwargs.get("timeout") == idp_routes.IDP_CHECK_TIMEOUT_SECONDS
        assert kwargs.get("trust_env") is False
        assert kwargs.get("follow_redirects") is False
        assert isinstance(kwargs.get("verify"), ssl.SSLContext)
        return real_client(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(idp_routes.httpx, "AsyncClient", fake_client)
    assert test_env.client.post("/api/admin/idp/google/check", headers=_SAME_ORIGIN).status_code in (401, 403, 404)
    _login_admin(test_env)

    resp = test_env.client.post("/api/admin/idp/google/check", headers=_SAME_ORIGIN)
    assert resp.headers["cache-control"] == "no-store"
    report = resp.json()
    assert report["discovery"] == {"reachable": True, "error": None}
    assert report["issuer"] == {"configured": "https://accounts.google.com", "document": "https://accounts.google.com/", "match": True}
    assert report["endpoints"]["end_session_endpoint"] == "https://accounts.google.com/logout"
    assert (report["backchannel_logout_supported"], report["backchannel_logout_session_supported"], report["offline_access_listed"]) == (True, True, True)
    assert report["signing_algorithms"] == {"supported": ["HS256", "RS256", "PS256"], "accepted": ["RS256"]}
    assert report["jwks"] == {"reachable": True, "error": None, "key_types": ["EC", "RSA"]}
    assert report["secret_configured"] is False
    assert test_env.client.put("/api/admin/idp/google/secret", json={"client_secret": "check-secret"}, headers=_SAME_ORIGIN).status_code == 200
    assert test_env.client.post("/api/admin/idp/google/check", headers=_SAME_ORIGIN).json()["secret_configured"] is True

    # A `jwks_uri` that is not an `https` URL, or not a URL: the check sends no request to it and gives no server error.
    good_jwks_uri = documents["https://accounts.google.com/.well-known/openid-configuration"]["jwks_uri"]
    # (The test server runs in the development environment, where an `http` URL is valid; a production server also refuses `http`.)
    for bad_uri, error in (("https://example.com:abc/jwks", "not_https"), ("file:///etc/passwd", "not_https"), ("gopher://169.254.169.254/x", "not_https"), ("https://user:pw@accounts.google.com/jwks", "not_https")):
        documents["https://accounts.google.com/.well-known/openid-configuration"]["jwks_uri"] = bad_uri
        resp = test_env.client.post("/api/admin/idp/google/check", headers=_SAME_ORIGIN)
        assert resp.status_code == 200 and resp.json()["jwks"] == {"reachable": False, "error": error, "key_types": []}, bad_uri
    documents["https://accounts.google.com/.well-known/openid-configuration"]["jwks_uri"] = good_jwks_uri

    # Another issuer in the document, and a JWKS that is not readable.
    documents["https://accounts.google.com/.well-known/openid-configuration"]["issuer"] = "https://other.example.org"
    del documents["https://accounts.google.com/jwks"]
    resp = test_env.client.post("/api/admin/idp/google/check", headers=_SAME_ORIGIN)
    assert resp.json()["issuer"]["match"] is False and resp.json()["jwks"] == {"reachable": False, "error": "http_503", "key_types": []}
    assert "SECRET-IDP-ERROR-TEXT" not in resp.text

    # No discovery document, and an entry that does not exist.
    documents.clear()
    assert test_env.client.post("/api/admin/idp/google/check", headers=_SAME_ORIGIN).json()["discovery"] == {"reachable": False, "error": "http_503"}
    assert test_env.client.post("/api/admin/idp/unknown/check", headers=_SAME_ORIGIN).status_code == 404


def test_step_up_through_the_idp_limits(test_env):
    """XI6 (review): the return path cannot leave the console in an encoded form; `auth_time` must be a real time near now; only a cookie session of scope `owner` starts and finishes the flow; the return path is bound to the state of this browser."""
    from claire.api.accounts_routes.idp import reauth_return_path

    for bad in ("/account/%2e%2e/login", "/account/.%2e/logout", "/account/x#frag", "/account/한글", "/account/a%2f..%2fb/../c", "/account/x|tx:1", "/accountx/y"):
        assert reauth_return_path(bad) == "/account/security", bad
    for good in ("/account", "/account/security?notice=x", "/admin/idp", "/support/bundles?kb=1&reauth=done"):
        assert reauth_return_path(good) == good

    member_id, member = _reauth_member(test_env, "reauth_limits", "reauth-limits-sub")
    for auth_time in (time.time() + 3600, float("inf"), float("nan"), time.time() - 600):
        state, _kwargs = _start_reauth(test_env, member, "/account/security")
        resp = _finish_reauth(member, state, ExternalIdentity(iss="https://accounts.google.com", sub="reauth-limits-sub", auth_time=auth_time))
        assert resp.status_code == 403 and 'data-auth-message="reauth_not_fresh"' in resp.text, auth_time

    # The return path of another state key is not used.
    state, _kwargs = _start_reauth(test_env, member, "/settings/reader")
    member.cookies.set("claire_oidc_next", "another-state-key|return:/admin/idp", domain="127.0.0.1", path="/auth/oidc")
    resp = _finish_reauth(member, state, ExternalIdentity(iss="https://accounts.google.com", sub="reauth-limits-sub", auth_time=time.time()))
    assert resp.status_code == 303 and resp.headers["location"] == "/account/security?reauth=done"

    # A session with the scope `readonly` of the same account cannot finish the flow of the owner session.
    state, _kwargs = _start_reauth(test_env, member, "/account/security")
    conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        readonly_token = accounts_store.create_account_session(conn, account_id=member_id, scope="readonly")
    finally:
        conn.close()
    member.cookies.set("claire_session", readonly_token, domain="127.0.0.1", path="/")
    resp = _finish_reauth(member, state, ExternalIdentity(iss="https://accounts.google.com", sub="reauth-limits-sub", auth_time=time.time()))
    assert resp.status_code == 403 and 'data-auth-message="step_up_requires_session"' in resp.text
    # A session that is not a cookie session of scope `owner` cannot start the flow.
    assert member.post("/api/auth/reauth/oidc/google/start", json={}, headers=_SAME_ORIGIN).status_code in (403, 404)


def test_step_up_places_for_an_account_with_no_password(test_env):
    """XI6 (review): each step-up form of a page has the place of the IdP buttons, and the hint of an account with no password and a linked IdP tells to use the IdP."""
    _member_id, member = _reauth_member(test_env, "reauth_places", "reauth-places-sub")
    security = member.get("/account/security").text
    assert security.count("data-reauth-idps") >= 2  # the card of the page and the dialog of the shell
    assert "Confirm your identity with the external IdP button" in security
    profile = member.get("/account/profile").text
    assert 'data-reauth-mode="idp"' in profile

    # The forms of the administrator pages that ask for the password also have the place.
    _login_admin(test_env)
    server_page = test_env.client.get("/admin/server").text
    assert "data-mode-switch-reauth" in server_page and server_page.split("data-mode-switch-reauth", 1)[1].split("</form>", 1)[0].count("data-reauth-idps") == 1
    assert 'data-reauth-mode="password"' in test_env.client.get("/account/profile").text
    css = test_env.client.get("/static/css/console_ui.css").text
    assert "[data-reauth-password][hidden], [data-reauth-idps][hidden] { display: none !important; }" in css


# Review of XI8 and XI9 -----------------------------------------------------------------


def _write_entries_file(env, providers: Any) -> None:
    """Write the entry file as a person with an editor does: a list of entries, or the full text of the file."""
    text = providers if isinstance(providers, str) else json.dumps({"version": 2, "providers": providers})
    (env.settings.data_dir / "auth" / "idp_providers.json").write_text(text, encoding="utf-8")


def test_hand_edited_entry_file_never_opens_the_trusted_signup(test_env):
    """XI8 (review): a stored entry whose signup filter is not readable is not trusted, and a file with a wrong shape gives no entry. The read does not raise, and the start of the app does not stop."""
    base = {"id": "google", "type": "oidc", "display_name": "Google Workspace", "client_id": "c", "enabled": True, "allow_signup": True, "trusted_signup": True, "issuer": "https://accounts.google.com", "scopes": ["openid"]}
    for bad_filter in ({"signup_claim": ["groups"], "signup_claim_values": ["staff"]}, {"signup_claim": "", "signup_claim_values": ["staff"]}, {"signup_claim_values": ["staff"]}, {"signup_claim": "groups", "signup_claim_values": "admin"}, {"signup_claim": "groups", "signup_claim_values": 5}, {"signup_claim": "groups"}, {"signup_claim": "groups", "signup_claim_values": ["ok", 7]}):
        _write_entries_file(test_env, [{**base, **bad_filter}])
        entry = auth_db.load_idp_providers(test_env.settings.data_dir)[0]
        assert (entry.trusted_signup, entry.signup_claim, entry.signup_claim_values) == (False, None, ()), bad_filter
        stranger = TestClient(test_env.app, base_url=PUBLIC_URL)
        assert _first_sign_in(test_env, stranger, "edited-file-sub", {"groups": ["a"]}).status_code == 403, bad_filter

    # A trusted flag without the signup flag, and flags that are not JSON booleans, are off.
    _write_entries_file(test_env, [{**base, "allow_signup": False}, {**base, "id": "two", "enabled": "yes", "allow_signup": 1, "trusted_signup": "true"}])
    assert [(e.enabled, e.allow_signup, e.trusted_signup) for e in auth_db.load_idp_providers(test_env.settings.data_dir)] == [(True, False, False), (False, False, False)]

    # A good filter stays a filter.
    _write_entries_file(test_env, [{**base, "signup_claim": "groups", "signup_claim_values": ["staff"]}])
    assert auth_db.load_idp_providers(test_env.settings.data_dir)[0].signup_claim_values == ("staff",)

    # Wrong shapes of the file or of an entry: no entry, no exception, and the app starts.
    for text in ("[]", '{"providers": null}', "not json", json.dumps({"providers": ["x", {"id": 5}, {"id": "a", "type": "saml"}, {**base, "scopes": 5}]})):
        _write_entries_file(test_env, text)
        entries = auth_db.load_idp_providers(test_env.settings.data_dir, include_secrets=True)
        assert [e.id for e in entries] in ([], ["google"]), text
        assert all(e.scopes == () for e in entries)
        server.create_app(test_env.settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
        assert test_env.client.get("/login").status_code == 200


def test_signup_token_ends_when_the_idp_entry_changes(test_env):
    """XI8 (review): a signup token does not complete after the administrator changed the issuer, the signup switches, or the claim filter of its IdP entry."""
    _set_trusted(test_env)
    kc = _keycloak_entry()

    def _token_then_change(sub: str, changed_entry: dict[str, Any]) -> Any:
        person = TestClient(test_env.app, base_url=PUBLIC_URL)
        assert _first_sign_in(test_env, person, sub, {"groups": ["staff"]}).status_code == 303
        _login_admin(test_env)
        assert test_env.client.put("/api/admin/idp", json={"providers": [changed_entry, kc]}, headers=_SAME_ORIGIN).status_code == 200
        resp = person.post("/auth/oidc/signup", data={"username": sub.replace("-", "_"), "display_name": "P"}, headers=_SAME_ORIGIN, follow_redirects=False)
        _set_trusted(test_env)
        return resp

    # The administrator adds a filter, changes the issuer, or turns the entry off: the token of before does not make an account.
    for sub, changed in (("digest-filter", _entry(trusted_signup=True, signup_claim="groups", signup_claim_values=["other"])), ("digest-issuer", _entry(trusted_signup=True, issuer="https://other.example.org")), ("digest-off", _entry(trusted_signup=True, enabled=False))):
        resp = _token_then_change(sub, changed)
        assert resp.status_code == 403 and 'data-auth-message="invite_required"' in resp.text, sub
    conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        assert all(accounts_store.AccountStore(conn).find_by_username(name) is None for name in ("digest_filter", "digest_issuer", "digest_off"))
    finally:
        conn.close()

    # An invitation signup needs the entry to permit the signup also at the submit.
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        inv = auth_db.create_invitation(auth_conn, max_uses=1, expires_in=3600, created_by=1)
    finally:
        auth_conn.close()
    token = _signup_token(test_env, inv.id, "digest-invite")
    _login_admin(test_env)
    assert test_env.client.put("/api/admin/idp", json={"providers": [_entry(allow_signup=False), kc]}, headers=_SAME_ORIGIN).status_code == 200
    resp = _post_signup(TestClient(test_env.app, base_url=PUBLIC_URL), token, {"username": "digest_person", "display_name": "P"})
    assert (resp.status_code, resp.json()) == (403, {"error": "signup_disabled_for_provider"})


def test_stored_secret_stays_only_with_the_same_idp(test_env):
    """XI9 (review): a change of the issuer of an IdP entry removes its stored secret; a secret is bound to its entry ID; a member cannot reach the secret routes; a removal with nothing stored writes no audit record."""
    from claire.store.secrets import get_secret_service

    _login_admin(test_env)
    kc = _keycloak_entry()

    def _configured() -> dict[str, bool]:
        return {p["id"]: p["secret_configured"] for p in test_env.client.get("/api/admin/idp").json()["providers"]}

    def _set(entry_id: str) -> None:
        assert test_env.client.put(f"/api/admin/idp/{entry_id}/secret", json={"client_secret": "  secret-of-idp-a\n"}, headers=_SAME_ORIGIN).status_code == 200

    _set("google")
    # The value is stored without the spaces at its ends.
    assert auth_db.load_idp_providers(test_env.settings.data_dir, include_secrets=True)[0].client_secret == "secret-of-idp-a"

    # A change that keeps the IdP keeps the secret; a new issuer removes it.
    assert test_env.client.put("/api/admin/idp", json={"providers": [_entry(display_name="Renamed", client_id="other-client"), kc]}, headers=_SAME_ORIGIN).status_code == 200
    assert _configured()["google"] is True
    assert test_env.client.put("/api/admin/idp", json={"providers": [_entry(issuer="https://idp-b.example.org"), kc]}, headers=_SAME_ORIGIN).status_code == 200
    assert _configured()["google"] is False

    # The ciphertext of one entry does not decrypt for another entry ID.
    _set("keycloak")
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        auth_conn.execute("UPDATE idp_client_secrets SET provider_id = 'google' WHERE provider_id = 'keycloak'")
        auth_conn.commit()
        sec = get_secret_service(test_env.settings.data_dir / "auth" / "master.key")
        assert auth_db.get_idp_client_secret(auth_conn, "google", secret_service=sec) is None
        auth_conn.execute("DELETE FROM idp_client_secrets")
        auth_conn.commit()
    finally:
        auth_conn.close()

    # A removal with nothing stored: 200 and no audit record.
    before = len(_audit_details(test_env, "idp.secret_clear"))
    assert test_env.client.delete("/api/admin/idp/keycloak/secret", headers=_SAME_ORIGIN).status_code == 200
    assert len(_audit_details(test_env, "idp.secret_clear")) == before

    # A member session gets the 404 of the handler.
    member_id = _insert_member(test_env, "secret_member", 222222501)
    conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        member_token = accounts_store.create_account_session(conn, account_id=member_id, scope="owner")
    finally:
        conn.close()
    member = TestClient(test_env.app, base_url=PUBLIC_URL)
    member.cookies.set("claire_session", member_token, domain="127.0.0.1", path="/")
    assert member.put("/api/admin/idp/keycloak/secret", json={"client_secret": "x"}, headers=_SAME_ORIGIN).status_code == 404
    assert member.post("/api/admin/idp/keycloak/check", headers=_SAME_ORIGIN).status_code == 404
    assert _configured()["keycloak"] is False


# Review of XI10 and XI11 ---------------------------------------------------------------


def test_session_end_review_points(test_env, monkeypatch):
    """XI10 (review): the session after a signup is an IdP session with the tokens of the sign-in; a logout by `sub` also ends the sessions of an identity that is not linked now; a failure in claire.db keeps the IdP records and the `jti` for a second try; a disabled IdP entry gets 400; a token that is too long is not checked."""
    from claire.api.oidc import LogoutClaims

    # 1. Signup: the session has the maximum age, and its IdP record has the ID token and the `sid` of the sign-in.
    _set_trusted(test_env)
    person = TestClient(test_env.app, base_url=PUBLIC_URL)
    with patch.object(OidcClient, "create_authorization_url", new_callable=AsyncMock, return_value="https://accounts.google.com/o/oauth2/v2/auth?state=mock_state"):
        assert person.get("/auth/oidc/google/start", follow_redirects=False).status_code == 302
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        state = str(auth_conn.execute("SELECT state FROM oidc_states WHERE key = ?", (person.cookies.get("claire_oidc_state"),)).fetchone()["state"])
    finally:
        auth_conn.close()
    with patch.object(OidcClient, "exchange_code", new_callable=AsyncMock, return_value={"id_token": "id-token-of-the-signup", **_OFFLINE}), patch.object(OidcClient, "verify_id_token", new_callable=AsyncMock, return_value=ExternalIdentity(iss="https://accounts.google.com", sub="signup-session-sub", sid="sid-signup")):
        assert person.get(f"/auth/oidc/google/callback?state={state}&code=c", follow_redirects=False).status_code == 303
    assert person.post("/auth/oidc/signup", data={"username": "signup_session", "display_name": "S"}, headers=_SAME_ORIGIN, follow_redirects=False).status_code == 303
    token = str(person.cookies.get("claire_session"))
    conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        row = conn.execute("SELECT created_at, max_expires_at FROM auth_sessions WHERE session_token = ?", (dbm.hash_session_token(token),)).fetchone()
        assert row["max_expires_at"] == row["created_at"] + 43200
        # The token exchange of a sign-in link refuses this session.
        assert dbm.exchange_session_token(conn, token) is None
    finally:
        conn.close()
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        assert tuple(auth_conn.execute("SELECT sub, sid, id_token FROM idp_sessions WHERE session_nonce = ?", (dbm.hash_session_token(token),)).fetchone()) == ("signup-session-sub", "sid-signup", "id-token-of-the-signup")
        assert auth_conn.execute("SELECT COUNT(*) FROM idp_pending_signups").fetchone()[0] == 0
        # 2. The person has no link now (the trust is off and the link is removed): a logout by `sub` still finds the session by its IdP record.
        auth_conn.execute("DELETE FROM account_identities WHERE sub = 'signup-session-sub'")
        auth_conn.commit()
    finally:
        auth_conn.close()
    now = time.time()

    # 3. claire.db fails: the answer is 400, the session and its record stay, and the same token works at the second try.
    real_delete = accounts_store.delete_sessions_by_nonce

    def _fail(conn, nonces):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(accounts_store, "delete_sessions_by_nonce", _fail)
    claims = LogoutClaims(iss="https://accounts.google.com", sub="signup-session-sub", sid=None, jti="jti-review-1", iat=now, exp=None)
    assert _post_logout_token(test_env, claims).status_code == 400
    assert _session_alive(test_env, token)
    monkeypatch.setattr(accounts_store, "delete_sessions_by_nonce", real_delete)
    assert _post_logout_token(test_env, claims).status_code == 200
    assert not _session_alive(test_env, token)

    # 4. A disabled IdP entry: 400, also with a token that the check would accept.
    _login_admin(test_env)
    kc = _keycloak_entry()
    assert test_env.client.put("/api/admin/idp", json={"providers": [_entry(enabled=False), kc]}, headers=_SAME_ORIGIN).status_code == 200
    assert _post_logout_token(test_env, LogoutClaims(iss="https://accounts.google.com", sub="x", sid=None, jti="jti-review-2", iat=now, exp=None)).status_code == 400
    # A token that is too long is not checked at all.
    assert test_env.client.put("/api/admin/idp", json={"providers": [_entry(), kc]}, headers=_SAME_ORIGIN).status_code == 200
    with patch.object(OidcClient, "verify_logout_token", new_callable=AsyncMock) as verify:
        assert TestClient(test_env.app, base_url=PUBLIC_URL).post("/auth/oidc/google/backchannel-logout", data={"logout_token": "x" * 20000}).status_code == 400
    verify.assert_not_called()


def test_managed_account_review_points(test_env):
    """XI11 (review): a managed account refuses password reauth; an IdP entry file that is not readable keeps the account managed."""
    _set_trusted(test_env)
    alice = TestClient(test_env.app, base_url=PUBLIC_URL)
    assert _first_sign_in(test_env, alice, "managed-review-sub", {}).status_code == 303
    assert alice.post("/auth/oidc/signup", data={"username": "managed_review", "display_name": "A"}, headers=_SAME_ORIGIN, follow_redirects=False).status_code == 303
    conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        alice_account = accounts_store.AccountStore(conn).find_by_username("managed_review")
        assert alice_account is not None
        alice_id = alice_account.id
    finally:
        conn.close()
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        auth_db.set_password(auth_conn, alice_id, MEMBER_PASSWORD, username="managed_review")
    finally:
        auth_conn.close()

    # The password of a managed account is refused on reauth and login; admin still passes.
    reauth_resp = alice.post("/api/auth/reauth", json={"password": MEMBER_PASSWORD}, headers=_SAME_ORIGIN)
    assert reauth_resp.status_code == 409 and reauth_resp.json()["error"] == "password_managed_by_idp"
    _login_admin(test_env)

    # The entry file is damaged: the account stays managed, and its password stays not usable.
    (test_env.settings.data_dir / "auth" / "idp_providers.json").write_text("not json", encoding="utf-8")
    resp = TestClient(test_env.app, base_url=PUBLIC_URL).post("/login", data={"username": "managed_review", "password": MEMBER_PASSWORD}, headers=_SAME_ORIGIN, follow_redirects=False)
    assert resp.status_code == 401 and not any(h.startswith("claire_session=") for h in resp.headers.get_list("set-cookie"))
    assert alice.delete("/api/me/identities/oidc/google?sub=managed-review-sub", headers=_SAME_ORIGIN).status_code == 409
    assert TestClient(test_env.app, base_url=PUBLIC_URL).post("/login", data={"username": "admin_master", "password": ADMIN_PASSWORD}, headers=_SAME_ORIGIN, follow_redirects=False).status_code == 303


# XI14: step-up settings of an IdP entry, entry warnings, logout of sessions with no `sid` -----------


def test_step_up_settings_of_the_idp_entry(test_env):
    """XI14 (XM4, XM5): the step-up request uses the `max_age` of the entry. With `reauth_session = new`, the callback makes a new owner session from the fresh authentication, also when the logout token of the IdP ended the session that started the step-up. An entry with no step-up settings gives no step-up."""
    from claire.api.oidc import LogoutClaims

    kc = _keycloak_entry()
    _login_admin(test_env)
    assert test_env.client.put("/api/admin/idp", json={"providers": [_entry(reauth_max_age=1, reauth_session="new"), kc]}, headers=_SAME_ORIGIN).status_code == 200
    stored = next(p for p in test_env.client.get("/api/admin/idp").json()["providers"] if p["id"] == "google")
    assert (stored["reauth_max_age"], stored["reauth_session"]) == (1, "new")

    member_id = _insert_member(test_env, "reauth_new", 222222601)
    _link_and_password(test_env, member_id, "reauth-new-sub")
    member, old_token = _idp_sign_in(test_env, "reauth-new-sub", sid="sid-old")
    conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        conn.execute("UPDATE auth_sessions SET authenticated_at = authenticated_at - 3600 WHERE session_token = ?", (dbm.hash_session_token(old_token),))
        conn.commit()
    finally:
        conn.close()
    state, kwargs = _start_reauth(test_env, member, "/account/security")
    assert kwargs["extra_params"] == {"prompt": "login", "max_age": "1"}

    # The IdP (as Authentik does) sends a logout token for the old session before the browser comes back: Claire applies it at once.
    assert _post_logout_token(test_env, LogoutClaims(iss="https://accounts.google.com", sub="reauth-new-sub", sid="sid-old", jti="jti-reauth-new", iat=time.time(), exp=None)).status_code == 200
    assert not _session_alive(test_env, old_token)

    # The callback makes a new session with the new `sid` and a fresh authentication time.
    with patch.object(OidcClient, "exchange_code", new_callable=AsyncMock, return_value={"id_token": "id-token-after-reauth", **_OFFLINE}), patch.object(OidcClient, "verify_id_token", new_callable=AsyncMock, return_value=ExternalIdentity(iss="https://accounts.google.com", sub="reauth-new-sub", sid="sid-new", auth_time=time.time())):
        resp = member.get(f"/auth/oidc/google/callback?state={state}&code=c", follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"] == "/account/security?reauth=done"
    new_token = str(member.cookies.get("claire_session"))
    assert new_token != old_token and _session_alive(test_env, new_token)
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        assert tuple(auth_conn.execute("SELECT account_id, sid, id_token FROM idp_sessions WHERE session_nonce = ?", (dbm.hash_session_token(new_token),)).fetchone()) == (member_id, "sid-new", "id-token-after-reauth")
    finally:
        auth_conn.close()
    assert member.post("/api/me/username", json={"username": "reauth_new_name"}, headers=_SAME_ORIGIN).status_code == 200

    # A step-up whose starting session is still alive at the callback: the new session replaces it, and the IdP record of the old session goes with it.
    state, _kwargs = _start_reauth(test_env, member, "/account/security")
    resp = _finish_reauth(member, state, ExternalIdentity(iss="https://accounts.google.com", sub="reauth-new-sub", sid="sid-newer", auth_time=time.time()))
    assert resp.status_code == 303
    newer_token = str(member.cookies.get("claire_session"))
    assert newer_token != new_token and _session_alive(test_env, newer_token) and not _session_alive(test_env, new_token)
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        assert [row[0] for row in auth_conn.execute("SELECT sid FROM idp_sessions WHERE account_id = ? ORDER BY created_at", (member_id,))] == ["sid-newer"]
    finally:
        auth_conn.close()

    # The same checks stay: another identity, an old `auth_time`, and an account that is not active get no session.
    for identity, code in ((ExternalIdentity(iss="https://accounts.google.com", sub="someone-else", sid="s", auth_time=time.time()), "reauth_identity_mismatch"), (ExternalIdentity(iss="https://accounts.google.com", sub="reauth-new-sub", sid="s", auth_time=time.time() - 3600), "reauth_not_fresh")):
        state, _kwargs = _start_reauth(test_env, member, "/account/security")
        resp = _finish_reauth(member, state, identity)
        assert resp.status_code == 403 and f'data-auth-message="{code}"' in resp.text
        assert not any(h.startswith("claire_session=") for h in resp.headers.get_list("set-cookie"))
    state, _kwargs = _start_reauth(test_env, member, "/account/security")
    conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        accounts_store.AccountStore(conn).suspend(member_id)
    finally:
        conn.close()
    resp = _finish_reauth(member, state, ExternalIdentity(iss="https://accounts.google.com", sub="reauth-new-sub", sid="s", auth_time=time.time()))
    assert resp.status_code == 403 and 'data-auth-message="account_not_active"' in resp.text
    assert not any(h.startswith("claire_session=") and "Max-Age=0" not in h for h in resp.headers.get_list("set-cookie"))

    # An `oidc` entry with no step-up settings in the stored file: no IdP button, and the start is refused. A flow that started before the settings went away is refused at the callback: the callback does not choose a mode.
    _other_id, other = _reauth_member(test_env, "reauth_unset", "reauth-unset-sub")
    state, _kwargs = _start_reauth(test_env, other, "/account/security")
    path = test_env.settings.data_dir / "auth" / "idp_providers.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    for item in data["providers"]:
        item["reauth_max_age"], item["reauth_session"] = None, None
    path.write_text(json.dumps(data), encoding="utf-8")
    resp = _finish_reauth(other, state, ExternalIdentity(iss="https://accounts.google.com", sub="reauth-unset-sub", sid="s", auth_time=time.time()))
    assert resp.status_code == 400 and 'data-auth-message="reauth_not_supported"' in resp.text
    assert other.post("/api/auth/reauth/oidc/google/start", json={}, headers=_SAME_ORIGIN).json() == {"error": "reauth_not_supported"}
    bootstrap = json.loads(other.get("/account/security").text.split('<script id="console-bootstrap" type="application/json">', 1)[1].split("</script>", 1)[0])
    assert bootstrap["reauth"] == {"password": False, "idps": []}


def test_logout_with_sid_also_ends_sessions_with_no_recorded_sid(test_env):
    """XI14 (XM11, owner principle OP5): a logout token with `sid` and `sub` ends the sessions of that IdP session and the sessions of the same identity that have no recorded `sid`. The sessions of the identity with another `sid` stay."""
    from claire.api.oidc import LogoutClaims

    member_id = _insert_member(test_env, "xm11_one", 222222602)
    other_id = _insert_member(test_env, "xm11_other", 222222603)
    _link_and_password(test_env, member_id, "xm11-sub")
    _link_and_password(test_env, other_id, "xm11-other-sub")
    _c1, with_sid = _idp_sign_in(test_env, "xm11-sub", sid="sid-1")
    _c2, no_sid = _idp_sign_in(test_env, "xm11-sub", sid=None)
    _c3, another_sid = _idp_sign_in(test_env, "xm11-sub", sid="sid-2")
    _c4, other_no_sid = _idp_sign_in(test_env, "xm11-other-sub", sid=None)
    assert _post_logout_token(test_env, LogoutClaims(iss="https://accounts.google.com", sub="xm11-sub", sid="sid-1", jti="jti-xm11", iat=time.time(), exp=None)).status_code == 200
    assert [_session_alive(test_env, t) for t in (with_sid, no_sid, another_sid, other_no_sid)] == [False, False, True, True]

    # A token with `sid` and no `sub` names no identity: it ends only the sessions with that `sid`.
    _c5, later_no_sid = _idp_sign_in(test_env, "xm11-sub", sid=None)
    assert _post_logout_token(test_env, LogoutClaims(iss="https://accounts.google.com", sub=None, sid="sid-2", jti="jti-xm11-sid-only", iat=time.time(), exp=None)).status_code == 200
    assert [_session_alive(test_env, t) for t in (another_sid, later_no_sid, other_no_sid)] == [False, True, True]


def test_idp_entry_warnings(test_env):
    """XI14 (XM12, XM13, owner principle OP6): Claire permits a configuration with a risk and tells the risk as a warning of the entry."""
    _login_admin(test_env)

    def _warnings(entries: list[dict[str, Any]]) -> dict[str, list[str]]:
        assert test_env.client.put("/api/admin/idp", json={"providers": entries}, headers=_SAME_ORIGIN).status_code == 200
        return {p["id"]: p["warnings"] for p in test_env.client.get("/api/admin/idp").json()["providers"]}

    kc = _keycloak_entry(allow_signup=False, scopes=["openid", "offline_access"])
    # The entries of the fixture: signup with no `offline_access` scope, and no secret.
    assert _warnings([_entry(), kc]) == {"google": ["signup_without_offline_access", "enabled_without_secret"], "keycloak": ["enabled_without_secret"]}
    quiet = _entry(scopes=["openid", "offline_access"], allow_signup=False, enabled=False)
    assert _warnings([quiet]) == {"google": []}
    assert _warnings([_entry(scopes=["openid", "offline_access"], trusted_signup=True, enabled=False)])["google"] == ["trusted_no_filter", "trusted_disabled"]
    assert _warnings([_entry(scopes=["openid", "offline_access"], trusted_signup=True, signup_claim="groups", signup_claim_values=["a"], enabled=False)])["google"] == ["trusted_disabled"]
    assert _warnings([quiet, _entry(id="google2", scopes=["openid"], allow_signup=False, enabled=False, issuer="https://accounts.google.com/")]) == {"google": ["issuer_shared"], "google2": ["issuer_shared"]}


# --- XI13: the status check at the IdP (XA13 to XA17) ---------------------------


def _trusted_account(env, sub: str, username: str) -> tuple[TestClient, int]:
    """A person who made an account by the trusted signup of the `google` entry. Return the client (signed in) and the account ID."""
    client = TestClient(env.app, base_url=PUBLIC_URL)
    resp = _first_sign_in(env, client, sub, {})
    assert resp.status_code == 303 and resp.headers["location"] == "/auth/oidc/signup", resp.text
    resp = client.post("/auth/oidc/signup", data={"username": username, "display_name": "Checked Person"}, headers=_SAME_ORIGIN, follow_redirects=False)
    assert resp.status_code == 303, resp.text
    conn = dbm.connect_existing(env.settings.db_file)
    try:
        return client, int(conn.execute("SELECT id FROM accounts WHERE username = ?", (username,)).fetchone()[0])
    finally:
        conn.close()


def _status_ctx(env):
    from claire.api.accounts_routes.common import build_context
    from claire.api.security import WebRuntimeConfig

    return build_context(env.settings, WebRuntimeConfig.from_settings(env.settings))


def _check_account(env, account_id: int, refresh: Any) -> str:
    """Run the status check of one account. `refresh` is the answer of the token endpoint of the IdP: a token response, or an exception."""
    import asyncio

    from claire.api.accounts_routes import idp_status

    mock = {"side_effect": refresh} if isinstance(refresh, Exception) else {"return_value": refresh}
    with patch.object(OidcClient, "refresh", new_callable=AsyncMock, **mock):
        return asyncio.run(idp_status.check_account(_status_ctx(env), account_id))


def _grant(env, account_id: int):
    from claire.store.secrets import get_secret_service

    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(env.settings.data_dir))
    try:
        return auth_db.get_idp_account_grant(auth_conn, account_id, secret_service=get_secret_service(Path(env.settings.data_dir) / "auth" / "master.key"))
    finally:
        auth_conn.close()


def _account_status(env, account_id: int) -> str:
    conn = dbm.connect_existing(env.settings.db_file)
    try:
        return str(conn.execute("SELECT status FROM accounts WHERE id = ?", (account_id,)).fetchone()[0])
    finally:
        conn.close()


def _status_check(env) -> dict[str, Any]:
    _login_admin(env)
    return env.client.get("/api/admin/idp").json()["status_check"]


def _signup_digest_now(env) -> str:
    """The `signup_entry_digest` of the stored `google` entry."""
    from claire.api.accounts_routes.idp import signup_entry_digest

    return signup_entry_digest(next(e for e in auth_db.load_idp_providers(env.settings.data_dir) if e.id == "google"))


def test_status_check_suspends_a_refused_account_and_the_person_returns(test_env):
    """XI13 (XA13, XA15, XA16, OP1): `invalid_grant` suspends the account at once, with its sessions. A network error changes nothing. The person returns by a new sign-in through the IdP."""
    from claire.api.oidc import OidcInvalidGrantError, OidcTokenError

    _set_trusted(test_env)
    alice, alice_id = _trusted_account(test_env, "check-alice", "check_alice")
    session = str(alice.cookies.get("claire_session"))
    grant = _grant(test_env, alice_id)
    assert grant is not None and (grant.token, grant.provider_id, grant.iss, grant.sub) == ("offline-refresh-token", "google", "https://accounts.google.com", "check-alice")
    assert _status_check(test_env) == {"interval_seconds": 900, "checked_accounts": 1, "outside_check": [], "failures": [], "suspended_by_idp": []}

    # The IdP accepts the person: Claire stores the new refresh token (Authentik gives a single-use token, XM3).
    assert _check_account(test_env, alice_id, {"refresh_token": "rotated-token"}) == "ok"
    grant = _grant(test_env, alice_id)
    assert grant is not None and (grant.token, grant.last_check_result) == ("rotated-token", "ok")

    # A failure that tells nothing about the person changes no account, and `/admin/idp` shows it with its time.
    assert _check_account(test_env, alice_id, OidcTokenError("no route", code="network")) == "error:network"
    assert _account_status(test_env, alice_id) == "active" and _session_alive(test_env, session)
    failures = _status_check(test_env)["failures"]
    assert [(f["username"], f["entry"], f["result"]) for f in failures] == [("check_alice", "google", "error:network")] and failures[0]["at"] > 0

    # The IdP refuses the grant: the account is suspended at once, and its sessions are gone.
    assert _check_account(test_env, alice_id, OidcInvalidGrantError("refused")) == "invalid_grant"
    assert _account_status(test_env, alice_id) == "suspended" and not _session_alive(test_env, session)
    assert _audit_details(test_env, "account.suspend_idp") == [{"provider": "google", "trigger": "scheduler"}]
    report = _status_check(test_env)
    assert [(a["username"], a["entry"]) for a in report["suspended_by_idp"]] == [("check_alice", "google")] and report["failures"] == []
    # A suspended account is not checked.
    assert _check_account(test_env, alice_id, {"refresh_token": "not-used"}) == "skipped"

    # A return with no offline grant would be suspended again by the next check: the account stays suspended.
    again = TestClient(test_env.app, base_url=PUBLIC_URL)
    resp = _first_sign_in(test_env, again, "check-alice", {}, token={"id_token": "x.y.z"})
    assert resp.status_code == 403 and 'data-auth-message="offline_access_required"' in resp.text
    assert _account_status(test_env, alice_id) == "suspended"

    # The IdP accepts the person again: the sign-in resumes the account and stores the new grant.
    resp = _first_sign_in(test_env, again, "check-alice", {}, token={"id_token": "x.y.z", "refresh_token": "token-of-the-return", "scope": "openid offline_access"})
    assert resp.status_code == 302, resp.text
    assert _account_status(test_env, alice_id) == "active" and _session_alive(test_env, str(again.cookies.get("claire_session")))
    assert _audit_details(test_env, "account.resume_idp") == [{"provider": "google"}]
    grant = _grant(test_env, alice_id)
    assert grant is not None and (grant.token, grant.suspended_by_idp_at) == ("token-of-the-return", None)
    assert _status_check(test_env)["suspended_by_idp"] == []


def test_administrator_suspension_does_not_return_by_an_idp_sign_in(test_env):
    """XI13 (XA16): only a suspension by the status check ends with a new sign-in. A suspension by the administrator stays, also when the administrator suspends an account that the check suspended before."""
    from claire.api.oidc import OidcInvalidGrantError

    _set_trusted(test_env)
    _bob, bob_id = _trusted_account(test_env, "check-bob", "check_bob")
    _carol, carol_id = _trusted_account(test_env, "check-carol", "check_carol")

    def _admin(username: str, action: str) -> int:
        _login_admin(test_env)
        return test_env.client.patch("/api/admin/accounts", json={"username": username, "action": action}, headers=_SAME_ORIGIN).status_code

    def _sign_in(sub: str):
        return _first_sign_in(test_env, TestClient(test_env.app, base_url=PUBLIC_URL), sub, {})

    # bob: the administrator suspends an active account.
    assert _admin("check_bob", "suspend") == 200
    resp = _sign_in("check-bob")
    assert resp.status_code == 403 and 'data-auth-message="account_not_active"' in resp.text
    assert _account_status(test_env, bob_id) == "suspended"

    # carol: the check suspends, then the administrator makes it a suspension of the administrator.
    assert _check_account(test_env, carol_id, OidcInvalidGrantError("refused")) == "invalid_grant"
    assert _admin("check_carol", "suspend") == 200
    grant = _grant(test_env, carol_id)
    assert grant is not None and grant.suspended_by_idp_at is None
    assert _sign_in("check-carol").status_code == 403 and _account_status(test_env, carol_id) == "suspended"
    assert _audit_details(test_env, "account.resume_idp") == []

    # The administrator resumes: the account is active, and the check runs for it again.
    assert _admin("check_carol", "resume") == 200
    assert _account_status(test_env, carol_id) == "active"
    assert _check_account(test_env, carol_id, {"refresh_token": "next-token"}) == "ok"


def test_idp_signup_needs_an_offline_grant(test_env):
    """XI13 (XA14, XM6): a signup through an `oidc` IdP entry makes an account only with an offline grant: a refresh token, and `offline_access` in the granted scopes."""
    _set_trusted(test_env)

    def _accounts() -> int:
        conn = dbm.connect_existing(test_env.settings.db_file)
        try:
            return int(conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0])
        finally:
            conn.close()

    before = _accounts()
    # No refresh token; a refresh token of the browser session (Keycloak gives one also without `offline_access`); a `scope` that is not text; no `scope` in the answer and no `offline_access` in the scopes of the request.
    for token in ({"id_token": "x.y.z"}, {"id_token": "x.y.z", "refresh_token": "session-token", "scope": "openid email profile"}, {"id_token": "x.y.z", "refresh_token": "token", "scope": 7}, {"id_token": "x.y.z", "refresh_token": "token"}):
        client = TestClient(test_env.app, base_url=PUBLIC_URL)
        resp = _first_sign_in(test_env, client, "no-grant", {}, token=token)
        assert resp.status_code == 403 and 'data-auth-message="offline_access_required"' in resp.text, token
        assert not any(h.startswith("claire_oidc_signup=") and "Max-Age=600" in h for h in resp.headers.get_list("set-cookie"))

    # The signup through an invitation has the same rule.
    _login_admin(test_env)
    code = test_env.client.post("/api/invites", json={"max_uses": 1}, headers=_SAME_ORIGIN).json()["code"]
    invited = TestClient(test_env.app, base_url=PUBLIC_URL)
    with patch.object(OidcClient, "create_authorization_url", new_callable=AsyncMock, return_value="https://accounts.google.com/o/oauth2/v2/auth?state=mock_state"):
        assert invited.get(f"/auth/oidc/google/start?invite={code}", follow_redirects=False).status_code == 302
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        row = auth_conn.execute("SELECT state, purpose, invitation_id FROM oidc_states WHERE key = ?", (invited.cookies.get("claire_oidc_state"),)).fetchone()
    finally:
        auth_conn.close()
    assert row["purpose"] == "signup"
    inv_id = int(row["invitation_id"])
    with patch.object(OidcClient, "exchange_code", new_callable=AsyncMock, return_value={"id_token": "x.y.z"}), patch.object(OidcClient, "verify_id_token", new_callable=AsyncMock, return_value=ExternalIdentity(iss="https://accounts.google.com", sub="invited-no-grant")):
        resp = invited.get(f"/auth/oidc/google/callback?state={row['state']}&code=c", follow_redirects=False)
    assert resp.status_code == 403 and 'data-auth-message="offline_access_required"' in resp.text

    # The submit checks again: a signup token whose kept tokens have no grant (or are gone) makes no account and uses no invitation.
    from claire.api.accounts_routes.idp import create_signup_token

    for pending_key in (_pending_grant(test_env.settings, grant=None), None):
        token = create_signup_token(_status_ctx(test_env), invitation_id=inv_id, provider_id="google", iss="https://accounts.google.com", sub="invited-no-grant", email=None, display_name="No Grant", pending_key=pending_key, entry_digest=_signup_digest_now(test_env))
        resp = _post_signup(TestClient(test_env.app, base_url=PUBLIC_URL), token, {"username": "no_grant_person", "display_name": "No Grant"})
        assert resp.status_code == 403 and resp.json()["error"] == "offline_access_required"
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        invitation = auth_db.get_invitation_by_id(auth_conn, inv_id)
        assert invitation is not None and invitation.uses_count == 0
    finally:
        auth_conn.close()
    assert _accounts() == before

    # No `scope` in the answer: the scopes of the request count (RFC 6749 Section 5.1).
    _set_trusted(test_env, scopes=["openid", "email", "offline_access"])
    client = TestClient(test_env.app, base_url=PUBLIC_URL)
    resp = _first_sign_in(test_env, client, "grant-by-request", {}, token={"id_token": "x.y.z", "refresh_token": "token"})
    assert resp.status_code == 303 and resp.headers["location"] == "/auth/oidc/signup"


def test_upgrade_step_ends_the_sessions_of_idp_accounts_with_no_grant(test_env):
    """XI13 (XA17): an account that an IdP signup created before the status check has no grant. The start ends its browser sessions one time, and `/admin/idp` lists it as an account outside the check."""
    from claire.api.accounts_routes import idp_status

    _set_trusted(test_env)
    _with_grant, _with_grant_id = _trusted_account(test_env, "upgrade-new", "upgrade_new")
    with_grant_session = str(_with_grant.cookies.get("claire_session"))
    old_id = _insert_member(test_env, "upgrade_old", 222222701)
    plain_id = _insert_member(test_env, "upgrade_plain", 222222702)
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        auth_db.link_account_identity(auth_conn, iss="https://accounts.google.com", sub="upgrade-old", account_id=old_id, provider_id="google", created_account=True)
        auth_db.link_account_identity(auth_conn, iss="https://accounts.google.com", sub="upgrade-plain", account_id=plain_id, provider_id="google", created_account=False)
        # The start of the fixture did the step for this auth.db: take the mark away, as on a server before the upgrade.
        auth_conn.execute("DELETE FROM meta WHERE key = ?", (idp_status.IDP_GRANT_UPGRADE_DONE_KEY,))
        auth_conn.commit()
    finally:
        auth_conn.close()

    def _new_session(account_id: int) -> str:
        conn = dbm.connect_existing(test_env.settings.db_file)
        try:
            return accounts_store.create_account_session(conn, account_id=account_id, scope="owner")
        finally:
            conn.close()

    old_session, plain_session = _new_session(old_id), _new_session(plain_id)
    assert idp_status.end_sessions_of_accounts_without_grant(test_env.settings.db_file, test_env.settings.data_dir) == 1
    assert [_session_alive(test_env, t) for t in (old_session, plain_session, with_grant_session)] == [False, True, True]

    # One time: a later start does not sign the account out again.
    later_session = _new_session(old_id)
    assert idp_status.end_sessions_of_accounts_without_grant(test_env.settings.db_file, test_env.settings.data_dir) == 0
    assert _session_alive(test_env, later_session)

    report = _status_check(test_env)
    assert report["checked_accounts"] == 1
    assert [(a["username"], a["entry"], a["status"]) for a in report["outside_check"]] == [("upgrade_old", "google", "active")]

    # The next sign-in through the IdP with an offline grant puts the account into the check.
    resp = _first_sign_in(test_env, TestClient(test_env.app, base_url=PUBLIC_URL), "upgrade-old", {})
    assert resp.status_code == 302
    grant = _grant(test_env, old_id)
    assert grant is not None and grant.token == "offline-refresh-token"
    assert _status_check(test_env)["outside_check"] == []
    # A sign-in of an account that the IdP did not create stores no grant.
    assert _first_sign_in(test_env, TestClient(test_env.app, base_url=PUBLIC_URL), "upgrade-plain", {}).status_code == 302
    assert _grant(test_env, plain_id) is None


def test_logout_token_starts_the_status_check_of_an_idp_account(test_env):
    """XI13 (revised XA6, XM10): a logout token ends browser sessions only (`oauth_revoked` is false). For an account created through an IdP it also starts the status check at once; a suspension by that check has its own audit record with the trigger `logout_token`."""
    from claire.api.oidc import LogoutClaims, OidcInvalidGrantError

    _set_trusted(test_env)
    dave, dave_id = _trusted_account(test_env, "logout-dave", "logout_dave")
    first_session = str(dave.cookies.get("claire_session"))

    # A logout of a person whom the IdP still accepts: the sessions end, the account stays.
    with patch.object(OidcClient, "refresh", new_callable=AsyncMock, return_value={"refresh_token": "after-logout"}) as refresh:
        assert _post_logout_token(test_env, LogoutClaims(iss="https://accounts.google.com", sub="logout-dave", sid=None, jti="jti-dave-1", iat=time.time(), exp=None)).status_code == 200
    refresh.assert_awaited_once_with("offline-refresh-token")
    assert not _session_alive(test_env, first_session) and _account_status(test_env, dave_id) == "active"
    grant = _grant(test_env, dave_id)
    assert grant is not None and grant.token == "after-logout"
    assert [(d["sessions"], d["oauth_revoked"]) for d in _audit_details(test_env, "idp.backchannel_logout")] == [(1, False)]

    # A logout that is the sign of a removal: the IdP refuses the grant, and the account is suspended at once.
    with patch.object(OidcClient, "refresh", new_callable=AsyncMock, side_effect=OidcInvalidGrantError("refused")):
        assert _post_logout_token(test_env, LogoutClaims(iss="https://accounts.google.com", sub="logout-dave", sid=None, jti="jti-dave-2", iat=time.time(), exp=None)).status_code == 200
    assert _account_status(test_env, dave_id) == "suspended"
    assert [d["oauth_revoked"] for d in _audit_details(test_env, "idp.backchannel_logout")] == [False, False]
    assert _audit_details(test_env, "account.suspend_idp") == [{"provider": "google", "trigger": "logout_token"}]

    # An error of the check does not change the answer to the IdP.
    with patch("claire.api.accounts_routes.idp_status.check_account", new_callable=AsyncMock, side_effect=RuntimeError("check failed")):
        assert _post_logout_token(test_env, LogoutClaims(iss="https://accounts.google.com", sub="logout-dave", sid=None, jti="jti-dave-3", iat=time.time(), exp=None)).status_code == 200


def test_status_check_uses_the_idp_entry_of_the_grant(test_env):
    """XI13 review (XM12): two IdP entries can serve one issuer with different clients. The check sends the grant with the client of the entry that got it; another client would get `invalid_grant` for an accepted person."""
    from claire.api.accounts_routes import idp_status
    from claire.api.oidc import OidcInvalidGrantError

    _set_trusted(test_env)
    _erin, erin_id = _trusted_account(test_env, "entry-erin", "entry_erin")
    kc = _keycloak_entry()
    second = _entry(id="second", display_name="Second client", client_id="client-B", trusted_signup=True)
    _login_admin(test_env)
    assert test_env.client.put("/api/admin/idp", json={"providers": [_entry(trusted_signup=True), second, kc]}, headers=_SAME_ORIGIN).status_code == 200
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        # The grant of this account came through the second entry.
        auth_conn.execute("UPDATE idp_account_grants SET provider_id = 'second' WHERE account_id = ?", (erin_id,))
        auth_conn.commit()
    finally:
        auth_conn.close()

    used: list[str] = []

    async def _refresh(self, refresh_token: str) -> dict[str, Any]:
        used.append(self.provider.client_id)
        if len(used) > 1:
            raise OidcInvalidGrantError("refused")
        return {"refresh_token": "next-token"}

    import asyncio

    with patch.object(OidcClient, "refresh", _refresh):
        assert asyncio.run(idp_status.check_account(_status_ctx(test_env), erin_id)) == "ok"
        grant = _grant(test_env, erin_id)
        assert grant is not None and (grant.provider_id, grant.token) == ("second", "next-token")
        assert asyncio.run(idp_status.check_account(_status_ctx(test_env), erin_id)) == "invalid_grant"
    assert used == ["client-B", "client-B"]
    assert _audit_details(test_env, "account.suspend_idp") == [{"provider": "second", "trigger": "scheduler"}]


def test_status_check_of_secondary_oidc_link_does_not_unsuspend_suspended_account(test_env):
    """XI13 review: an account that the check suspended at its origin IdP does not return through a secondary OIDC link that is not its origin link."""
    from claire.api.oidc import OidcInvalidGrantError

    def _keycloak_sign_in(sub: str):
        client = TestClient(test_env.app, base_url=PUBLIC_URL)
        with patch.object(OidcClient, "create_authorization_url", new_callable=AsyncMock, return_value="https://keycloak.example.com/auth?state=s"):
            assert client.get("/auth/oidc/keycloak/start", follow_redirects=False).status_code == 302
        state_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
        try:
            state = str(state_conn.execute("SELECT state FROM oidc_states WHERE key = ?", (client.cookies.get("claire_oidc_state"),)).fetchone()["state"])
        finally:
            state_conn.close()
        identity = ExternalIdentity(iss="https://keycloak.example.com/realms/claire", sub=sub)
        with (
            patch.object(OidcClient, "exchange_code", new_callable=AsyncMock, return_value={"id_token": "x.y.z", "refresh_token": f"kc_rt_of_{sub}"}),
            patch.object(OidcClient, "verify_id_token", new_callable=AsyncMock, return_value=identity),
        ):
            return client.get(f"/auth/oidc/keycloak/callback?state={state}&code=c", follow_redirects=False)

    # An account of the `google` entry with a second link to `keycloak`: after the suspension by the check, a secondary sign-in is not the proof that the origin IdP accepts the person.
    _set_trusted(test_env)
    _frank, frank_id = _trusted_account(test_env, "link-frank", "link_frank")
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        auth_db.link_account_identity(auth_conn, iss="https://keycloak.example.com/realms/claire", sub="kc-frank", account_id=frank_id, provider_id="keycloak", created_account=False)
    finally:
        auth_conn.close()
    assert _check_account(test_env, frank_id, OidcInvalidGrantError("refused")) == "invalid_grant"
    resp = _keycloak_sign_in("kc-frank")
    assert resp.status_code == 403 and 'data-auth-message="account_not_active"' in resp.text
    assert _account_status(test_env, frank_id) == "suspended"
    grant = _grant(test_env, frank_id)
    assert grant is not None and grant.token == "offline-refresh-token" and grant.suspended_by_idp_at is not None


def test_status_check_runs_one_at_a_time_and_skips_an_idp_that_is_down(test_env):
    """XI13 review (XM3, XA13): two checks of one account never use one refresh token together, the step-up stores its grant, and a cycle does not wait for each account of an IdP that does not answer."""
    import asyncio

    from claire.api.accounts_routes import idp_status
    from claire.api.oidc import OidcTokenError

    _set_trusted(test_env, reauth_max_age=0, reauth_session="same")
    gina, gina_id = _trusted_account(test_env, "lock-gina", "lock_gina")
    _hugo, hugo_id = _trusted_account(test_env, "lock-hugo", "lock_hugo")

    # The step-up of an account created through the IdP stores the grant of that authorization.
    state, _kwargs = _start_reauth(test_env, gina, "/account/security")
    with patch.object(OidcClient, "exchange_code", new_callable=AsyncMock, return_value={"id_token": "x.y.z", "refresh_token": "grant-of-the-step-up", "scope": "openid offline_access"}), patch.object(OidcClient, "verify_id_token", new_callable=AsyncMock, return_value=ExternalIdentity(iss="https://accounts.google.com", sub="lock-gina", sid="s", auth_time=time.time())):
        assert gina.get(f"/auth/oidc/google/callback?state={state}&code=c", follow_redirects=False).status_code == 303
    grant = _grant(test_env, gina_id)
    assert grant is not None and grant.token == "grant-of-the-step-up"

    # Two checks at the same time (the scheduler and a logout token): the second one waits and uses the token that the first one stored.
    seen: list[str] = []
    running = 0
    most = 0

    async def _refresh(self, refresh_token: str) -> dict[str, Any]:
        nonlocal running, most
        running += 1
        most = max(most, running)
        seen.append(refresh_token)
        await asyncio.sleep(0.05)
        running -= 1
        return {"refresh_token": f"rotated-{len(seen)}"}

    async def _two_checks() -> list[str]:
        ctx = _status_ctx(test_env)
        return list(await asyncio.gather(idp_status.check_account(ctx, gina_id), idp_status.check_account(ctx, gina_id, trigger="logout_token")))

    with patch.object(OidcClient, "refresh", _refresh):
        assert asyncio.run(_two_checks()) == ["ok", "ok"]
    assert most == 1 and seen == ["grant-of-the-step-up", "rotated-1"]

    # The IdP does not answer: the cycle asks for the first account of the entry and leaves the other for the next cycle.
    with patch.object(OidcClient, "refresh", new_callable=AsyncMock, side_effect=OidcTokenError("no route", code="network")) as refresh:
        assert asyncio.run(idp_status.run_cycle(_status_ctx(test_env))) == {"error": 1, "skipped": 1}
    assert refresh.await_count == 1
    assert _account_status(test_env, gina_id) == "active" and _account_status(test_env, hugo_id) == "active"
    with patch.object(OidcClient, "refresh", new_callable=AsyncMock, return_value={}) as refresh:
        assert asyncio.run(idp_status.run_cycle(_status_ctx(test_env))) == {"ok": 2}


def test_oauth_and_device_step_up_through_login_uses_oidc_reauth_and_blocks_silent_bypass(test_env):
    """AUTH-2: /login?notice=reauth_required points IdP links to reauth=1, omits non-reauth providers, enforces auth_time, and blocks silent purpose='login' bypasses."""
    import base64
    import hashlib
    from urllib.parse import parse_qs, quote, urlencode, urlsplit

    member_id, member = _reauth_member(test_env, "oauth_reauth_user", "oauth-reauth-sub")

    # Configure one reauth-capable OIDC provider (google) and one non-reauth OIDC provider (keycloak without reauth settings).
    path = test_env.settings.data_dir / "auth" / "idp_providers.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    kc_no_reauth = _keycloak_entry()
    kc_no_reauth["reauth_max_age"] = None
    kc_no_reauth["reauth_session"] = None
    data["providers"] = [p for p in data["providers"] if p["id"] == "google"] + [kc_no_reauth]
    path.write_text(json.dumps(data), encoding="utf-8")

    # Register an MCP client and request a write grant with the stale IdP session.
    dcr = member.post("/oauth/register", json={"client_name": "OIDC Step-up Client", "redirect_uris": ["http://127.0.0.1:9912/cb"], "token_endpoint_auth_method": "none"})
    assert dcr.status_code == 201
    client_id = dcr.json()["client_id"]
    verifier = "oidc-step-up-verifier-0123456789-abcdefghijklmnopqr"
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
    auth_resp = member.get("/oauth/authorize", params={"response_type": "code", "client_id": client_id, "redirect_uri": "http://127.0.0.1:9912/cb", "code_challenge": challenge, "code_challenge_method": "S256", "scope": "readonly write", "state": "st1"}, follow_redirects=False)
    assert auth_resp.status_code == 303
    login_loc = auth_resp.headers["location"]
    tx = parse_qs(urlsplit(login_loc).query)["tx"][0]

    login_page = member.get(login_loc)
    assert login_page.status_code == 200
    assert f'/auth/oidc/google/start?tx={quote(tx, safe="")}&reauth=1' in login_page.text
    assert "/auth/oidc/keycloak/start" not in login_page.text

    # Direct access to non-reauth provider with reauth=1 fails explicitly.
    non_reauth = member.get(f"/auth/oidc/keycloak/start?tx={quote(tx, safe='')}&reauth=1", follow_redirects=False)
    assert non_reauth.status_code == 400 and 'data-auth-message="reauth_not_supported"' in non_reauth.text

    # Stripping &reauth=1 with a stale session on a step-up-gated tx is rejected.
    silent_tx = member.get(f"/auth/oidc/google/start?tx={quote(tx, safe='')}", follow_redirects=False)
    assert silent_tx.status_code == 403 and 'data-auth-message="reauth_required"' in silent_tx.text

    # Plain purpose="login" (no tx) with an existing stale session and silent SSO (auth_time=None) does NOT refresh authenticated_at.
    with patch.object(OidcClient, "create_authorization_url", new_callable=AsyncMock, return_value="https://accounts.google.com/o/oauth2/v2/auth?state=s_plain"):
        assert member.get("/auth/oidc/google/start", follow_redirects=False).status_code == 302
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        plain_state = str(auth_conn.execute("SELECT state FROM oidc_states WHERE key = ?", (member.cookies.get("claire_oidc_state"),)).fetchone()["state"])
    finally:
        auth_conn.close()
    with patch.object(OidcClient, "exchange_code", new_callable=AsyncMock, return_value={"id_token": "x.y.z", **_OFFLINE}), patch.object(OidcClient, "verify_id_token", new_callable=AsyncMock, return_value=ExternalIdentity(iss="https://accounts.google.com", sub="oauth-reauth-sub")):
        assert member.get(f"/auth/oidc/google/callback?state={plain_state}&code=c", follow_redirects=False).status_code == 302
    still_stale = member.get(f"/oauth/authorize?tx={quote(tx, safe='')}", follow_redirects=False)
    assert still_stale.status_code == 303 and "notice=reauth_required" in still_stale.headers["location"]

    # Completing OIDC step-up via reauth=1 prompts login, checks auth_time, and returns cleanly to /oauth/authorize?tx=...
    with patch.object(OidcClient, "create_authorization_url", new_callable=AsyncMock, return_value="https://accounts.google.com/o/oauth2/v2/auth?state=s_reauth") as mock_auth_url:
        start_reauth = member.get(f"/auth/oidc/google/start?tx={quote(tx, safe='')}&reauth=1", follow_redirects=False)
    assert start_reauth.status_code == 302
    assert mock_auth_url.call_args.kwargs["extra_params"]["prompt"] == "login"
    assert mock_auth_url.call_args.kwargs["extra_params"]["max_age"] == "0"
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        reauth_state = str(auth_conn.execute("SELECT state FROM oidc_states WHERE key = ?", (member.cookies.get("claire_oidc_state"),)).fetchone()["state"])
    finally:
        auth_conn.close()
    cb = _finish_reauth(member, reauth_state, ExternalIdentity(iss="https://accounts.google.com", sub="oauth-reauth-sub", auth_time=time.time()))
    assert cb.status_code == 303 and cb.headers["location"] == f"/oauth/authorize?tx={quote(tx, safe='')}"
    consent = member.get(cb.headers["location"], follow_redirects=False)
    assert consent.status_code == 200 and 'name="action" value="approve"' in consent.text

    # Device flow step-up via /login?next=/device?...&notice=reauth_required -> reauth=1 -> /device?...
    conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        conn.execute("UPDATE auth_sessions SET authenticated_at = authenticated_at - 3600 WHERE account_id = ?", (member_id,))
        conn.commit()
    finally:
        conn.close()
    dev_started = member.post("/oauth/device_authorization", data={"client_id": client_id, "scope": "readonly write"})
    assert dev_started.status_code == 200
    user_code = dev_started.json()["user_code"]
    dev_redir = member.get(f"/device?user_code={quote(user_code, safe='')}", follow_redirects=False)
    assert dev_redir.status_code == 303 and "notice=reauth_required" in dev_redir.headers["location"]
    dev_login = member.get(dev_redir.headers["location"])
    expected_next = quote(f"/device?user_code={user_code}", safe="")
    assert f"/auth/oidc/google/start?next={expected_next}&reauth=1" in dev_login.text
    with patch.object(OidcClient, "create_authorization_url", new_callable=AsyncMock, return_value="https://accounts.google.com/o/oauth2/v2/auth?state=s_dev"):
        assert member.get(f"/auth/oidc/google/start?next={expected_next}&reauth=1", follow_redirects=False).status_code == 302
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        dev_state = str(auth_conn.execute("SELECT state FROM oidc_states WHERE key = ?", (member.cookies.get("claire_oidc_state"),)).fetchone()["state"])
    finally:
        auth_conn.close()
    dev_cb = _finish_reauth(member, dev_state, ExternalIdentity(iss="https://accounts.google.com", sub="oauth-reauth-sub", auth_time=time.time()))
    assert dev_cb.status_code == 303 and dev_cb.headers["location"] == f"/device?user_code={user_code}"
    assert member.get(dev_cb.headers["location"], follow_redirects=False).status_code == 200


def test_admin_idp_get_reports_orphaned_issuers(test_env):
    """GET /api/admin/idp includes orphaned_issuers for identities whose issuer is no longer configured."""
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        auth_db.link_account_identity(auth_conn, iss="https://old-kc.example.org/realms/claire", sub="sub-1", account_id=1, provider_id="old-kc", created_account=False)
        auth_db.link_account_identity(auth_conn, iss="https://accounts.google.com", sub="sub-active", account_id=1, provider_id="google", created_account=False)
    finally:
        auth_conn.close()
    _login_admin(test_env)
    resp = test_env.client.get("/api/admin/idp")
    assert resp.status_code == 200
    assert resp.json()["orphaned_issuers"] == [
        {"issuer": "https://old-kc.example.org/realms/claire", "linked_accounts": 1, "identities": 1, "provider_ids": ["old-kc"]},
    ]


def test_admin_idp_migrate_issuer_endpoint_and_login(test_env):
    """POST /api/admin/idp/{id}/migrate-issuer enforces auth/step-up, checks conflicts, migrates cleanly, and lets users sign in via the new issuer."""
    from claire.store.secrets import SecretService

    old_issuer = "https://old-kc.example.org/realms/claire"
    new_issuer = "https://keycloak.example.com/realms/claire"

    # Unauthenticated request returns 401/404.
    anon_resp = test_env.client.post("/api/admin/idp/keycloak/migrate-issuer", json={"from_issuer": old_issuer}, headers=_SAME_ORIGIN)
    assert anon_resp.status_code in (401, 404)

    _login_admin(test_env)

    # Stale session is rejected by step-up check.
    conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        conn.execute("UPDATE auth_sessions SET authenticated_at = authenticated_at - 3600 WHERE account_id = 1")
        conn.commit()
    finally:
        conn.close()
    stale_resp = test_env.client.post("/api/admin/idp/keycloak/migrate-issuer", json={"from_issuer": old_issuer}, headers=_SAME_ORIGIN)
    assert stale_resp.status_code == 401 and stale_resp.json()["error"] == "reauth_required"

    _login_admin(test_env)
    member_id = _insert_member(test_env, "migrated_user", 222222291)
    sec = SecretService(key_path=test_env.settings.data_dir / "auth" / "master.key")
    member_conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        member_session_token = accounts_store.create_account_session(member_conn, account_id=member_id, scope="owner", max_age_seconds=43200.0)
        member_nonce = accounts_store.session_nonce(member_conn, member_session_token)
        assert member_nonce is not None
    finally:
        member_conn.close()

    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        auth_db.link_account_identity(auth_conn, iss=old_issuer, sub="sub-mig-1", account_id=member_id, provider_id="keycloak-old", created_account=True)
        auth_db.store_idp_account_grant(auth_conn, account_id=member_id, provider_id="keycloak-old", iss=old_issuer, sub="sub-mig-1", token="old-rt", secret_service=sec)
        auth_db.record_idp_session(auth_conn, session_nonce=member_nonce, account_id=member_id, provider_id="keycloak-old", iss=old_issuer, sub="sub-mig-1", sid="sid-old", id_token="tok", expires_at=time.time() + 3600)
    finally:
        auth_conn.close()

    # Ensure target keycloak entry exists.
    assert test_env.client.put("/api/admin/idp", json={"providers": [_entry(), _keycloak_entry()]}, headers=_SAME_ORIGIN).status_code == 200

    # Validation and guard errors.
    assert test_env.client.post("/api/admin/idp/missing/migrate-issuer", json={"from_issuer": old_issuer}, headers=_SAME_ORIGIN).status_code == 404
    assert test_env.client.post("/api/admin/idp/keycloak/migrate-issuer", json={"from_issuer": "   "}, headers=_SAME_ORIGIN).status_code == 400
    assert test_env.client.post("/api/admin/idp/keycloak/migrate-issuer", json={"from_issuer": old_issuer, "dry_run": "yes"}, headers=_SAME_ORIGIN).status_code == 400
    same_resp = test_env.client.post("/api/admin/idp/keycloak/migrate-issuer", json={"from_issuer": new_issuer + "/"}, headers=_SAME_ORIGIN)
    assert same_resp.status_code == 400 and same_resp.json()["error"] == "same_issuer"
    still_resp = test_env.client.post("/api/admin/idp/keycloak/migrate-issuer", json={"from_issuer": "https://accounts.google.com/"}, headers=_SAME_ORIGIN)
    assert still_resp.status_code == 409 and still_resp.json()["error"] == "issuer_still_configured"
    none_resp = test_env.client.post("/api/admin/idp/keycloak/migrate-issuer", json={"from_issuer": "https://absent.example.org"}, headers=_SAME_ORIGIN)
    assert none_resp.status_code == 404 and none_resp.json()["error"] == "no_links_for_issuer"

    # Conflict returns 409 with conflict_count and leaves DB untouched.
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        auth_db.link_account_identity(auth_conn, iss=new_issuer, sub="sub-mig-1", account_id=1, provider_id="keycloak", created_account=False)
    finally:
        auth_conn.close()
    conflict_resp = test_env.client.post("/api/admin/idp/keycloak/migrate-issuer", json={"from_issuer": old_issuer}, headers=_SAME_ORIGIN)
    assert conflict_resp.status_code == 409 and conflict_resp.json()["error"] == "issuer_migration_conflict" and conflict_resp.json()["conflict_count"] == 1
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        auth_conn.execute("DELETE FROM account_identities WHERE iss = ? AND sub = ?", (new_issuer, "sub-mig-1"))
        auth_conn.commit()
    finally:
        auth_conn.close()

    # Dry-run succeeds with counts and no session deletion.
    dry_resp = test_env.client.post("/api/admin/idp/keycloak/migrate-issuer", json={"from_issuer": old_issuer, "dry_run": True}, headers=_SAME_ORIGIN)
    assert dry_resp.status_code == 200
    assert dry_resp.headers["cache-control"] == "no-store"
    assert dry_resp.json() == {
        "ok": True,
        "dry_run": True,
        "provider_id": "keycloak",
        "from_issuer": old_issuer,
        "to_issuer": new_issuer,
        "migrated_identities": 1,
        "affected_accounts": 1,
        "cleared_grants": 1,
        "updated_suspended_grants": 0,
        "ended_sessions": 1,
    }
    member_conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        assert accounts_store.validate_session_binding(member_conn, member_session_token, scopes=("owner",), readonly=True) is not None
    finally:
        member_conn.close()

    # Apply migrates, clears active grant, ends session, and records audit without username.
    apply_resp = test_env.client.post("/api/admin/idp/keycloak/migrate-issuer", json={"from_issuer": old_issuer}, headers=_SAME_ORIGIN)
    assert apply_resp.status_code == 200
    assert apply_resp.json()["dry_run"] is False and apply_resp.json()["migrated_identities"] == 1 and apply_resp.json()["ended_sessions"] == 1
    member_conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        assert accounts_store.validate_session_binding(member_conn, member_session_token, scopes=("owner",), readonly=True) is None
    finally:
        member_conn.close()
    assert _audit_details(test_env, "idp.issuer_migrate")[0] == {
        "provider": "keycloak",
        "from_issuer": old_issuer,
        "to_issuer": new_issuer,
        "migrated_identities": 1,
        "affected_accounts": 1,
        "cleared_grants": 1,
        "updated_suspended_grants": 0,
        "ended_sessions": 1,
    }

    # User logs in via new issuer without hitting signup prompt.
    with patch.object(OidcClient, "create_authorization_url", new_callable=AsyncMock, return_value=f"{new_issuer}/auth?state=s"):
        start = test_env.client.get("/auth/oidc/keycloak/start", follow_redirects=False)
    assert start.status_code == 302
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        state_val = str(auth_conn.execute("SELECT state FROM oidc_states WHERE key = ?", (test_env.client.cookies.get("claire_oidc_state"),)).fetchone()["state"])
    finally:
        auth_conn.close()
    with patch.object(OidcClient, "exchange_code", new_callable=AsyncMock, return_value={"id_token": "new.id.tok", **_OFFLINE}), patch.object(OidcClient, "verify_id_token", new_callable=AsyncMock, return_value=ExternalIdentity(iss=new_issuer, sub="sub-mig-1")):
        cb = test_env.client.get(f"/auth/oidc/keycloak/callback?state={state_val}&code=abc", follow_redirects=False)
    assert cb.status_code == 302 and cb.headers["location"] == "/@migrated_user/"


def test_admin_idp_put_migrate_issuers_atomic_and_conflict(test_env):
    """PUT /api/admin/idp with migrate_issuers=True aborts before saving on conflict and migrates cleanly otherwise."""
    old_kc = "https://keycloak.example.com/realms/claire"
    new_kc = "https://keycloak-new.example.com/realms/claire"
    member_id = _insert_member(test_env, "put_mig_user", 222222292)

    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        auth_db.link_account_identity(auth_conn, iss=old_kc, sub="sub-put-1", account_id=member_id, provider_id="keycloak", created_account=False)
        auth_db.link_account_identity(auth_conn, iss=new_kc, sub="sub-put-1", account_id=1, provider_id="other", created_account=False)
    finally:
        auth_conn.close()
    _login_admin(test_env)

    # Bad type for migrate_issuers returns 400.
    assert test_env.client.put("/api/admin/idp", json={"providers": [_entry()], "migrate_issuers": "yes"}, headers=_SAME_ORIGIN).status_code == 400

    # Conflict aborts cleanly without changing idp_providers.json.
    conflict_resp = test_env.client.put("/api/admin/idp", json={"providers": [_entry(), {**_keycloak_entry(), "issuer": new_kc}], "migrate_issuers": True}, headers=_SAME_ORIGIN)
    assert conflict_resp.status_code == 409
    assert conflict_resp.json()["error"] == "issuer_migration_conflict"
    assert conflict_resp.json()["conflict_count"] == 1
    assert conflict_resp.json()["entry_id"] == "keycloak"
    stored_issuers = {p["id"]: p["issuer"] for p in test_env.client.get("/api/admin/idp").json()["providers"]}
    assert stored_issuers["keycloak"] == old_kc

    # Clear conflict and migrate on save.
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        auth_conn.execute("DELETE FROM account_identities WHERE iss = ? AND sub = ?", (new_kc, "sub-put-1"))
        auth_conn.commit()
    finally:
        auth_conn.close()
    ok_resp = test_env.client.put("/api/admin/idp", json={"providers": [_entry(), {**_keycloak_entry(), "issuer": new_kc}], "migrate_issuers": True}, headers=_SAME_ORIGIN)
    assert ok_resp.status_code == 200
    assert ok_resp.json() == {"ok": True, "count": 2, "migrated_identities": 1, "ended_sessions": 0, "cleared_grants": 0}
    stored_issuers = {p["id"]: p["issuer"] for p in test_env.client.get("/api/admin/idp").json()["providers"]}
    assert stored_issuers["keycloak"] == new_kc
    assert _audit_details(test_env, "idp.issuer_migrate")[0]["to_issuer"] == new_kc
    assert _audit_details(test_env, "idp.update")[0] == {"count": 2, "orphaned": []}


def test_admin_idp_put_migrate_issuers_cross_orphan_conflict_and_shared_old_issuer(test_env):
    """Cross-orphan sub collisions and ambiguous shared old-issuer splits abort atomically without modifying auth.db, sessions, or idp_providers.json."""
    old_g = "https://accounts.google.com"
    old_kc = "https://keycloak.example.com/realms/claire"
    shared_new = "https://unified.example.com/realms/claire"
    member_a = _insert_member(test_env, "cross_mig_a", 222222293)
    member_b = _insert_member(test_env, "cross_mig_b", 222222294)

    member_conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        token_a = accounts_store.create_account_session(member_conn, account_id=member_a, scope="owner", max_age_seconds=43200.0)
        nonce_a = accounts_store.session_nonce(member_conn, token_a)
        assert nonce_a is not None
    finally:
        member_conn.close()

    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        auth_db.link_account_identity(auth_conn, iss=old_g, sub="shared-sub", account_id=member_a, provider_id="google", created_account=False)
        auth_db.link_account_identity(auth_conn, iss=old_kc, sub="shared-sub", account_id=member_b, provider_id="keycloak", created_account=False)
        auth_db.record_idp_session(auth_conn, session_nonce=nonce_a, account_id=member_a, provider_id="google", iss=old_g, sub="shared-sub", sid="sid-a", id_token="tok-a", expires_at=time.time() + 3600)
    finally:
        auth_conn.close()

    _login_admin(test_env)
    resp = test_env.client.put(
        "/api/admin/idp",
        json={"providers": [_entry(issuer=shared_new), {**_keycloak_entry(), "issuer": shared_new}], "migrate_issuers": True},
        headers=_SAME_ORIGIN,
    )
    assert resp.status_code == 409
    assert resp.json()["error"] == "issuer_migration_conflict"
    assert resp.json()["conflict_count"] == 1

    # Neither auth.db, claire.db sessions, nor idp_providers.json was modified.
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        assert auth_db.find_account_identity(auth_conn, iss=old_g, sub="shared-sub") is not None
        assert auth_db.find_account_identity(auth_conn, iss=old_kc, sub="shared-sub") is not None
        assert auth_db.find_account_identity(auth_conn, iss=shared_new, sub="shared-sub") is None
        assert auth_db.get_idp_session(auth_conn, nonce_a) is not None
    finally:
        auth_conn.close()
    member_conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        assert accounts_store.validate_session_binding(member_conn, token_a, scopes=("owner",), readonly=True) is not None
    finally:
        member_conn.close()
    stored_issuers = {p["id"]: p["issuer"] for p in test_env.client.get("/api/admin/idp").json()["providers"]}
    assert stored_issuers == {"google": old_g, "keycloak": old_kc}

    # Ambiguous split of two entries sharing old_issuer to different targets returns 409 without mutating anything.
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        auth_conn.execute("DELETE FROM account_identities WHERE iss = ? AND sub = ?", (old_kc, "shared-sub"))
        auth_conn.commit()
    finally:
        auth_conn.close()
    assert test_env.client.put("/api/admin/idp", json={"providers": [_entry(issuer=old_g), {**_keycloak_entry(), "issuer": old_g}]}, headers=_SAME_ORIGIN).status_code == 200
    split_resp = test_env.client.put(
        "/api/admin/idp",
        json={"providers": [_entry(issuer="https://split-a.example.com"), {**_keycloak_entry(), "issuer": "https://split-b.example.com"}], "migrate_issuers": True},
        headers=_SAME_ORIGIN,
    )
    assert split_resp.status_code == 409 and split_resp.json()["error"] == "issuer_migration_conflict"
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        assert auth_db.find_account_identity(auth_conn, iss=old_g, sub="shared-sub") is not None
    finally:
        auth_conn.close()

    # Shared old_issuer migrating both entries to the same new target deduplicates cleanly and writes one audit row.
    dedup_resp = test_env.client.put(
        "/api/admin/idp",
        json={"providers": [_entry(issuer=shared_new), {**_keycloak_entry(), "issuer": shared_new}], "migrate_issuers": True},
        headers=_SAME_ORIGIN,
    )
    assert dedup_resp.status_code == 200
    assert dedup_resp.json() == {"ok": True, "count": 2, "migrated_identities": 1, "ended_sessions": 1, "cleared_grants": 0}
    assert len(_audit_details(test_env, "idp.issuer_migrate")) == 1


def test_cross_browser_oidc_login_and_step_up_on_copied_tx(test_env):
    """Cross-browser copied /login?tx= aligns OIDC reauth=1 with the destination browser session, including after idp_cancelled."""
    import base64
    import hashlib
    from urllib.parse import parse_qs, quote, urlsplit

    member_id, stale_browser = _reauth_member(test_env, "cross_oidc_user", "cross-oidc-sub")
    unauth_browser = TestClient(test_env.app, base_url=PUBLIC_URL)
    nav_headers = {"Sec-Fetch-Site": "none", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}

    path = test_env.settings.data_dir / "auth" / "idp_providers.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    kc_no_reauth = _keycloak_entry()
    kc_no_reauth["reauth_max_age"] = None
    kc_no_reauth["reauth_session"] = None
    data["providers"] = [p for p in data["providers"] if p["id"] == "google"] + [kc_no_reauth]
    path.write_text(json.dumps(data), encoding="utf-8")

    dcr = stale_browser.post("/oauth/register", json={"client_name": "Cross OIDC Client", "redirect_uris": ["http://127.0.0.1:9913/cb"], "token_endpoint_auth_method": "none"})
    assert dcr.status_code == 201
    client_id = dcr.json()["client_id"]
    verifier = "cross-oidc-verifier-0123456789-abcdefghijklmnopqrstu"
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
    auth_params = {"response_type": "code", "client_id": client_id, "redirect_uri": "http://127.0.0.1:9913/cb", "code_challenge": challenge, "code_challenge_method": "S256", "scope": "readonly write", "state": "s_cross"}

    # 1. Stale Browser A -> /login?tx=...&notice=reauth_required copied into unauthenticated Browser B:
    #    Browser B adopts tx and renders normal OIDC login links (NO reauth=1, non-reauth provider still listed).
    from_stale = stale_browser.get("/oauth/authorize", params=auth_params, follow_redirects=False)
    assert from_stale.status_code == 303 and "notice=reauth_required" in from_stale.headers["location"]
    tx1 = parse_qs(urlsplit(from_stale.headers["location"]).query)["tx"][0]

    unauth_page = unauth_browser.get(from_stale.headers["location"], headers=nav_headers, follow_redirects=False)
    assert unauth_page.status_code == 200
    assert unauth_browser.cookies.get("claire_oauth_tx") == tx1
    assert f'/auth/oidc/google/start?tx={quote(tx1, safe="")}"' in unauth_page.text
    assert f'/auth/oidc/keycloak/start?tx={quote(tx1, safe="")}"' in unauth_page.text
    assert "reauth=1" not in unauth_page.text

    with patch.object(OidcClient, "create_authorization_url", new_callable=AsyncMock, return_value="https://accounts.google.com/o/oauth2/v2/auth?state=s_cross_login"):
        assert unauth_browser.get(f"/auth/oidc/google/start?tx={quote(tx1, safe='')}", follow_redirects=False).status_code == 302
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        st1 = str(auth_conn.execute("SELECT state FROM oidc_states WHERE key = ?", (unauth_browser.cookies.get("claire_oidc_state"),)).fetchone()["state"])
    finally:
        auth_conn.close()
    with patch.object(OidcClient, "exchange_code", new_callable=AsyncMock, return_value={"id_token": "x.y.z", **_OFFLINE}), patch.object(OidcClient, "verify_id_token", new_callable=AsyncMock, return_value=ExternalIdentity(iss="https://accounts.google.com", sub="cross-oidc-sub", auth_time=time.time())):
        cb1 = unauth_browser.get(f"/auth/oidc/google/callback?state={st1}&code=c1", follow_redirects=False)
    assert cb1.status_code == 303 and cb1.headers["location"] == f"/oauth/authorize?tx={quote(tx1, safe='')}"
    assert unauth_browser.get(cb1.headers["location"], follow_redirects=False).status_code == 200

    # 2. Unauthenticated Browser A -> /login?tx=... (no notice) copied into stale Browser B:
    #    Browser B adopts tx, shows reauth_required with reauth=1 OIDC links, and keeps reauth=1 even after idp_cancelled.
    unauth_browser2 = TestClient(test_env.app, base_url=PUBLIC_URL)
    from_unauth = unauth_browser2.get("/oauth/authorize", params=auth_params, follow_redirects=False)
    assert from_unauth.status_code == 303 and "reauth_required" not in from_unauth.headers["location"]
    tx2 = parse_qs(urlsplit(from_unauth.headers["location"]).query)["tx"][0]

    stale_browser.cookies.delete("claire_oauth_tx")
    stale_page = stale_browser.get(from_unauth.headers["location"], headers=nav_headers, follow_redirects=False)
    assert stale_page.status_code == 200
    assert stale_browser.cookies.get("claire_oauth_tx") == tx2
    assert 'data-login-notice="reauth_required"' in stale_page.text
    assert f'/auth/oidc/google/start?tx={quote(tx2, safe="")}&reauth=1' in stale_page.text
    assert "/auth/oidc/keycloak/start" not in stale_page.text

    cancelled_page = stale_browser.get(f"/login?tx={quote(tx2, safe='')}&notice=idp_cancelled", follow_redirects=False)
    assert cancelled_page.status_code == 200
    assert 'data-login-notice="idp_cancelled"' in cancelled_page.text
    assert f'/auth/oidc/google/start?tx={quote(tx2, safe="")}&reauth=1' in cancelled_page.text

    with patch.object(OidcClient, "create_authorization_url", new_callable=AsyncMock, return_value="https://accounts.google.com/o/oauth2/v2/auth?state=s_cross_reauth"):
        assert stale_browser.get(f"/auth/oidc/google/start?tx={quote(tx2, safe='')}&reauth=1", follow_redirects=False).status_code == 302
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(test_env.settings.data_dir))
    try:
        st2 = str(auth_conn.execute("SELECT state FROM oidc_states WHERE key = ?", (stale_browser.cookies.get("claire_oidc_state"),)).fetchone()["state"])
    finally:
        auth_conn.close()
    cb2 = _finish_reauth(stale_browser, st2, ExternalIdentity(iss="https://accounts.google.com", sub="cross-oidc-sub", auth_time=time.time()))
    assert cb2.status_code == 303 and cb2.headers["location"] == f"/oauth/authorize?tx={quote(tx2, safe='')}"
    assert stale_browser.get(cb2.headers["location"], follow_redirects=False).status_code == 200

    # 3. Device flow /login?next=/device?user_code=...&notice=idp_cancelled on stale session keeps reauth=1 on OIDC links.
    conn = dbm.connect_existing(test_env.settings.db_file)
    try:
        conn.execute("UPDATE auth_sessions SET authenticated_at = authenticated_at - 3600 WHERE account_id = ?", (member_id,))
        conn.commit()
    finally:
        conn.close()
    dev_started = stale_browser.post("/oauth/device_authorization", data={"client_id": client_id, "scope": "readonly write"})
    assert dev_started.status_code == 200
    dev_code = dev_started.json()["user_code"]
    dev_next = quote(f"/device?user_code={dev_code}", safe="")
    dev_cancelled = stale_browser.get(f"/login?next={dev_next}&notice=idp_cancelled", follow_redirects=False)
    assert dev_cancelled.status_code == 200
    assert 'data-login-notice="idp_cancelled"' in dev_cancelled.text
    assert f"/auth/oidc/google/start?next={dev_next}&reauth=1" in dev_cancelled.text
    assert "/auth/oidc/keycloak/start" not in dev_cancelled.text
    assert member_id > 0
