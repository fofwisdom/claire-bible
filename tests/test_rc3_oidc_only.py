"""Tests for Phase RC3 D2 OIDC-only cutover, /setup bootstrap, /invite/{code}, and G9 fallback removal."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

from claire.accounts import readiness
from claire.api import security, server
from claire.api.oidc import ExternalIdentity, IdpProviderMeta
from claire.core.config import Settings
from claire.store import accounts as accounts_store
from claire.store import auth_db
from claire.store import db as dbm

PUBLIC_URL = "http://127.0.0.1:8765"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for key in list(os.environ):
        if key.startswith(("CLAIRE_", "CB_")):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr("claire.api.accounts_routes.idp_status.IDP_LOGOUT_CHECK_DELAY_SECONDS", 0.0)
    yield


def _setup_oidc_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, complete_setup: bool = False):
    monkeypatch.setenv("CB_DATA_DIR", str(tmp_path))
    settings = Settings(
        db_path=str(tmp_path / "claire.db"),
        environment="development",
        fqdn="127.0.0.1:8765",
        cors_allowed_origins="",
        auth_oidc_only=True,
        admin_bootstrap_claim="groups",
        admin_bootstrap_group="claire-admins",
    )
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        if complete_setup:
            store = accounts_store.AccountStore(conn)
            store.complete_setup(1, username="admin_master", display_name="Admin Master")
            store.set_setting("mode", "network", updated_by=1)
    finally:
        conn.close()

    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(settings.data_dir))
    auth_conn.close()

    auth_db.save_idp_providers(
        settings.data_dir,
        [
            IdpProviderMeta(
                id="rauthy",
                type="oidc",
                display_name="Rauthy",
                client_id="claire",
                enabled=True,
                allow_signup=True,
                issuer="https://id.claire.test/auth/v1/",
                scopes=("openid", "email", "profile", "offline_access"),
                client_secret="mock-rauthy-secret",
                reauth_max_age=0,
                reauth_session="same",
            )
        ],
    )

    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    client = TestClient(app, base_url=PUBLIC_URL, cookies={})
    return SimpleNamespace(settings=settings, app=app, client=client)


class _FakeOidcClient:
    """Deterministic fake OidcClient yielding configurable verified ID token claims."""

    def __init__(self, identity: ExternalIdentity, *, refresh_token: str = "rt-offline-1") -> None:
        self.identity = identity
        self.refresh_token = refresh_token

    async def create_authorization_url(self, *, redirect_uri: str, state: str, nonce: str, code_challenge: str, extra_params=None) -> str:
        return f"https://id.claire.test/auth/v1/oidc/authorize?state={state}"

    async def exchange_code(self, *, code: str, redirect_uri: str, code_verifier: str) -> dict[str, object]:
        return {
            "id_token": f"fake-id-token-{code}",
            "access_token": "fake-access-token",
            "refresh_token": self.refresh_token,
            "scope": "openid email profile offline_access",
        }

    async def verify_id_token(self, id_token: str, *, expected_nonce: str) -> ExternalIdentity:
        return self.identity


def _oidc_state_for_cookie(env, cookie_key: str) -> str:
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(env.settings.data_dir))
    try:
        row = auth_conn.execute("SELECT state FROM oidc_states WHERE key = ?", (cookie_key,)).fetchone()
        assert row is not None
        return str(row[0])
    finally:
        auth_conn.close()


def test_setup_oidc_bootstrap_claim_enforcement_and_passwordless_activation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env = _setup_oidc_env(tmp_path, monkeypatch, complete_setup=False)

    # Unauthenticated GET / redirects straight to OIDC setup bootstrap.
    root_resp = env.client.get("/", follow_redirects=False)
    assert root_resp.status_code == 302
    assert root_resp.headers["location"] == "/auth/oidc/rauthy/start?purpose=setup"

    # GET /login in OIDC-only mode with one provider also skips the intermediate button page.
    login_setup_redir = env.client.get("/login", follow_redirects=False)
    assert login_setup_redir.status_code == 302
    assert login_setup_redir.headers["location"] == "/auth/oidc/rauthy/start?purpose=setup"

    # Reject user without the configured admin bootstrap group claim.
    non_admin = ExternalIdentity(
        iss="https://id.claire.test/auth/v1/",
        sub="user-nonadmin",
        email="user@claire.test",
        email_verified=True,
        display_name="Normal User",
        sid="sid-nonadmin",
        claims={"sub": "user-nonadmin", "groups": ["users"]},
    )
    with patch("claire.api.accounts_routes.idp.get_auth_client", return_value=_FakeOidcClient(non_admin)):
        start_resp = env.client.get("/auth/oidc/rauthy/start?purpose=setup", follow_redirects=False)
        assert start_resp.status_code == 302
        state_val = _oidc_state_for_cookie(env, env.client.cookies["claire_oidc_state"])
        denied = env.client.get(f"/auth/oidc/rauthy/callback?code=c1&state={state_val}", headers={"Accept": "application/json"})
        assert denied.status_code == 403 and denied.json()["error"] == "admin_bootstrap_denied"

    # Accept user carrying groups=['claire-admins'] and activate admin without local password.
    admin_identity = ExternalIdentity(
        iss="https://id.claire.test/auth/v1/",
        sub="admin-sub-1",
        email="admin@claire.test",
        email_verified=True,
        display_name="Owner Admin",
        sid="sid-admin-1",
        claims={"sub": "admin-sub-1", "groups": ["claire-admins"]},
    )
    with patch("claire.api.accounts_routes.idp.get_auth_client", return_value=_FakeOidcClient(admin_identity)):
        start_ok = env.client.get("/auth/oidc/rauthy/start?purpose=setup", follow_redirects=False)
        assert start_ok.status_code == 302
        state_ok = _oidc_state_for_cookie(env, env.client.cookies["claire_oidc_state"])
        cb_ok = env.client.get(f"/auth/oidc/rauthy/callback?code=c2&state={state_ok}", follow_redirects=False)
        assert cb_ok.status_code == 303 and cb_ok.headers["location"] == "/setup"

    setup_html = env.client.get("/setup")
    assert setup_html.status_code == 200
    assert 'type="password"' not in setup_html.text

    post_setup = env.client.post(
        "/setup",
        data={"username": "minji_park", "display_name": "Claire Owner", "ack": "1"},
        headers={"Origin": PUBLIC_URL, "Sec-Fetch-Site": "same-origin"},
        follow_redirects=False,
    )
    assert post_setup.status_code == 303, post_setup.text
    assert post_setup.headers["location"] == "/"
    assert env.client.get("/setup").status_code == 404

    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(env.settings.data_dir))
    conn = dbm.connect_existing(env.settings.db_file)
    try:
        assert not auth_db.has_password(auth_conn, 1)
        linked_admin = auth_db.find_account_identity(auth_conn, iss="https://id.claire.test/auth/v1/", sub="admin-sub-1")
        assert linked_admin is not None and linked_admin.account_id == 1
        session_row = auth_conn.execute("SELECT account_id FROM idp_sessions WHERE sid = 'sid-admin-1'").fetchone()
        assert session_row is not None and int(session_row["account_id"]) == 1
        report = readiness.check_readiness(conn, env.settings)
        g7 = next(item for item in report.items if item.id == "G7")
        assert g7.passed is True
    finally:
        conn.close()
        auth_conn.close()


def test_oidc_only_invite_signup_and_sealed_local_surfaces(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env = _setup_oidc_env(tmp_path, monkeypatch, complete_setup=True)

    # Link admin identity and log in via OIDC to create an invite and inspect console security.
    admin_id = ExternalIdentity(
        iss="https://id.claire.test/auth/v1/",
        sub="admin-sub",
        email="admin@claire.test",
        email_verified=True,
        display_name="Admin Master",
        sid="sid-admin",
        claims={"sub": "admin-sub", "groups": ["claire-admins"]},
    )
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(env.settings.data_dir))
    try:
        auth_db.link_account_identity(auth_conn, iss=admin_id.iss, sub=admin_id.sub, account_id=1, provider_id="rauthy", created_account=True)
    finally:
        auth_conn.close()

    with patch("claire.api.accounts_routes.idp.get_auth_client", return_value=_FakeOidcClient(admin_id)):
        env.client.get("/auth/oidc/rauthy/start", follow_redirects=False)
        state = _oidc_state_for_cookie(env, env.client.cookies["claire_oidc_state"])
        login_cb = env.client.get(f"/auth/oidc/rauthy/callback?code=c-admin&state={state}", follow_redirects=False)
        assert login_cb.status_code == 302

    # Single-IdP OIDC-only /login skips the "Continue with Rauthy" page and redirects directly.
    login_redir = env.client.get("/login", follow_redirects=False)
    assert login_redir.status_code == 302
    assert login_redir.headers["location"] == "/auth/oidc/rauthy/start"
    assert login_redir.headers["cache-control"] == "no-store"

    # Notice or manual query suppresses auto-redirect to prevent loops on cancellation.
    for query in ("?notice=idp_cancelled", "?manual=1"):
        login_page = env.client.get(f"/login{query}", follow_redirects=False)
        assert login_page.status_code == 200
        assert 'type="password"' not in login_page.text
        assert "/auth/oidc/rauthy/start" in login_page.text

    # Multiple enabled IdPs render the chooser page instead of auto-redirecting.
    existing_providers = auth_db.load_idp_providers(env.settings.data_dir, include_secrets=False)
    auth_db.save_idp_providers(
        env.settings.data_dir,
        [
            *existing_providers,
            IdpProviderMeta(
                id="github",
                type="github",
                display_name="GitHub",
                client_id="gh-client",
                enabled=True,
                allow_signup=False,
                issuer="",
                scopes=("read:user",),
                client_secret="mock-gh-secret",
            ),
        ],
    )
    multi_login = env.client.get("/login", follow_redirects=False)
    assert multi_login.status_code == 200
    assert "/auth/oidc/rauthy/start" in multi_login.text
    assert "/auth/oidc/github/start" in multi_login.text
    auth_db.save_idp_providers(env.settings.data_dir, existing_providers)

    assert env.client.post("/login", data={"username": "admin_master", "password": "wrong"}, headers={"Origin": PUBLIC_URL}).status_code == 404
    pw_resp = env.client.post("/api/me/password", json={"new_password": "NewPassword123!"}, headers={"Origin": PUBLIC_URL})
    assert pw_resp.status_code == 409 and pw_resp.json()["error"] == "password_managed_by_idp"
    reauth_resp = env.client.post("/api/auth/reauth", json={"password": "NewPassword123!"}, headers={"Origin": PUBLIC_URL})
    assert reauth_resp.status_code == 409 and reauth_resp.json()["error"] == "password_managed_by_idp"
    assert env.client.get("/api/me").json()["has_password"] is False
    sec_html = env.client.get("/account/security")
    assert sec_html.status_code == 200 and 'name="new_password"' not in sec_html.text

    # Admin creates invitation -> invite page hides local password form & seals POST.
    inv_resp = env.client.post("/api/invites", json={"max_uses": 1}, headers={"Origin": PUBLIC_URL, "Sec-Fetch-Site": "same-origin"})
    assert inv_resp.status_code == 201, inv_resp.text
    invite_code = inv_resp.json()["code"]

    inv_page = env.client.get(f"/invite/{invite_code}")
    assert inv_page.status_code == 200
    assert '<form method="POST"' not in inv_page.text and '<input id="password"' not in inv_page.text
    assert f"/auth/oidc/rauthy/start?invite={invite_code}" in inv_page.text
    assert env.client.post(f"/invite/{invite_code}", json={"username": "alice", "display_name": "Alice", "password": "Password123!"}, headers={"Origin": PUBLIC_URL}).status_code == 404

    # Alice signs up cleanly through OIDC + /auth/oidc/signup.
    member_client = TestClient(env.app, base_url=PUBLIC_URL, cookies={})
    alice_id = ExternalIdentity(
        iss="https://id.claire.test/auth/v1/",
        sub="alice-sub",
        email="alice@claire.test",
        email_verified=True,
        display_name="Alice",
        sid="sid-alice",
        claims={"sub": "alice-sub"},
    )
    with patch("claire.api.accounts_routes.idp.get_auth_client", return_value=_FakeOidcClient(alice_id, refresh_token="rt-alice")):
        member_client.get(f"/auth/oidc/rauthy/start?invite={invite_code}", follow_redirects=False)
        alice_state = _oidc_state_for_cookie(env, member_client.cookies["claire_oidc_state"])
        cb_alice = member_client.get(f"/auth/oidc/rauthy/callback?code=c-alice&state={alice_state}", follow_redirects=False)
        assert cb_alice.status_code == 303 and cb_alice.headers["location"] == "/auth/oidc/signup"

    complete = member_client.post(
        "/auth/oidc/signup",
        json={"username": "alice_member", "display_name": "Alice"},
        headers={"Origin": PUBLIC_URL},
    )
    assert complete.status_code == 200 and complete.json()["username"] == "alice_member"
    assert member_client.get("/api/me").json()["username"] == "alice_member"
