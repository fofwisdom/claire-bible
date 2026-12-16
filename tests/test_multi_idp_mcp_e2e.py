"""Integrated E2E tests for multi-IdP OAuth 2.1 MCP flows and Rauthy production rollback."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import secrets
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.testclient import TestClient

from claire import cli
from claire.api import oauth, server
from claire.api.accounts_routes import idp_status
from claire.api.accounts_routes.common import build_context
from claire.api.oidc import ExternalIdentity, OidcClient, OidcInvalidGrantError
from claire.api.security import WebRuntimeConfig
from claire.core.config import Settings
from claire.store import accounts as accounts_store
from claire.store import auth_db
from claire.store import db as dbm
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.secrets import get_secret_service, reset_secret_service

PUBLIC_ORIGIN = "http://127.0.0.1:8765"
SAME_ORIGIN = {"Origin": PUBLIC_ORIGIN, "Sec-Fetch-Site": "same-origin"}


@pytest.fixture(autouse=True)
def _reset_secrets():
    reset_secret_service()
    yield
    reset_secret_service()


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(32)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _settings(data_dir: Path, *, environment: str = "development", extra_env: dict[str, str] | None = None) -> Settings:
    data_dir.mkdir(parents=True, exist_ok=True)
    plugins_dir = data_dir.parent / "plugins"
    plugins_dir.mkdir(parents=True, exist_ok=True)
    kwargs: dict[str, Any] = {
        "_env_file": None,
        "CLAIRE_ENVIRONMENT": environment,
        "CLAIRE_FQDN": PUBLIC_ORIGIN,
        "CLAIRE_DB_PATH": str(data_dir / "claire.db"),
        "CLAIRE_PLUGINS_DIR": str(plugins_dir),
        "CLAIRE_CORS_ALLOWED_ORIGINS": "",
        "CLAIRE_DATA_LIFECYCLE": "purgeable",
        "CLAIRE_PROVIDER": "mock",
    }
    if extra_env:
        kwargs.update(extra_env)
    return Settings(**kwargs)


def _seed_keycloak(data_dir: Path) -> None:
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
    try:
        sec = get_secret_service(data_dir / "auth" / "master.key")
        auth_db.save_idp_providers(
            data_dir,
            [
                auth_db.IdpProviderMeta(
                    id="keycloak",
                    type="oidc",
                    display_name="Campus Keycloak",
                    client_id="claire-kc-client",
                    enabled=True,
                    allow_signup=True,
                    issuer="https://keycloak.example/realms/main",
                    scopes=("openid", "email", "profile", "offline_access"),
                    trusted_signup=True,
                    reauth_max_age=0,
                    reauth_session="same",
                )
            ],
        )
        auth_db.set_idp_client_secret(auth_conn, "keycloak", "kc-secret-1", secret_service=sec)
    finally:
        auth_conn.close()


def _mcp_call(client: TestClient, token: str | None, method: str, params: dict | None = None, req_id: int = 1):
    headers = {"Accept": "application/json, text/event-stream"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    body: dict[str, object] = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        body["params"] = params
    return client.post("/mcp", headers=headers, json=body)


def test_external_oidc_user_cimd_mcp_grants_and_xd3_cutoff(tmp_path: Path) -> None:
    """Verify external OIDC login -> CIMD OAuth 2.1 -> MCP -> /api/me/oauth/grants -> XD3 immediate cutoff."""
    data_dir = tmp_path / "data"
    settings = _settings(data_dir)
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="mock")))

    conn = dbm.connect_existing(settings.db_file)
    try:
        store = accounts_store.AccountStore(conn)
        store.complete_setup(1, username="owner_admin", display_name="Owner Admin")
        store.set_setting("mode", "network", updated_by=1)
        bob = store.create_member(username="bob_suspended", display_name="Bob Suspended")
    finally:
        conn.close()

    _seed_keycloak(data_dir)
    KnowledgeBaseManager(settings).define_kb("Bob Personal", is_personal=True, is_public=False, account_id=bob.id)

    cimd_client_id = "https://claude.example/oauth/client.json"
    redirect_uri = "http://127.0.0.1:4100/callback"

    async def _cimd_fetcher(url: str):
        return (
            200,
            {"content-type": "application/json"},
            json.dumps({"client_id": url, "client_name": "Claude Desktop", "redirect_uris": ["http://127.0.0.1:4000/callback"], "token_endpoint_auth_method": "none"}).encode("utf-8"),
        )

    def _unwrap_starlette(asgi_app):
        cur = asgi_app
        while not hasattr(cur, "state") and hasattr(cur, "app"):
            cur = cur.app
        return cur

    _unwrap_starlette(app).state.cimd_fetcher = _cimd_fetcher

    with TestClient(app, base_url=PUBLIC_ORIGIN) as client:
        # 1. Unauthenticated /mcp returns 401 + RFC 9728 PRM challenge; discovery advertises built-in Claire AS.
        unauth_mcp = _mcp_call(client, None, "tools/list")
        assert unauth_mcp.status_code == 401
        assert f'resource_metadata="{PUBLIC_ORIGIN}/.well-known/oauth-protected-resource"' in unauth_mcp.headers["WWW-Authenticate"]
        prm = client.get("/.well-known/oauth-protected-resource").json()
        assert prm["resource"] == f"{PUBLIC_ORIGIN}/mcp"
        assert prm["authorization_servers"] == [PUBLIC_ORIGIN]
        asm = client.get("/.well-known/oauth-authorization-server").json()
        assert asm["issuer"] == PUBLIC_ORIGIN
        assert asm["client_id_metadata_document_supported"] is True
        assert asm["authorization_response_iss_parameter_supported"] is True

        # 2. First OIDC user signs up through trusted Keycloak entry with offline_access grant.
        with patch.object(OidcClient, "create_authorization_url", new_callable=AsyncMock, return_value="https://keycloak.example/auth?state=s1"):
            assert client.get("/auth/oidc/keycloak/start", follow_redirects=False).status_code == 302
        auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
        try:
            signup_state = str(auth_conn.execute("SELECT state FROM oidc_states WHERE key = ?", (client.cookies.get("claire_oidc_state"),)).fetchone()["state"])
        finally:
            auth_conn.close()

        alice_identity = ExternalIdentity(iss="https://keycloak.example/realms/main", sub="kc-alice-sub", email="alice@example.org", display_name="Alice KC", claims={})
        with patch.object(OidcClient, "exchange_code", new_callable=AsyncMock, return_value={"id_token": "id-tok-1", "refresh_token": "kc-refresh-1"}), patch.object(OidcClient, "verify_id_token", new_callable=AsyncMock, return_value=alice_identity):
            cb = client.get(f"/auth/oidc/keycloak/callback?state={signup_state}&code=c1", follow_redirects=False)
        assert cb.status_code == 303 and cb.headers["location"] == "/auth/oidc/signup"

        signup_resp = client.post("/auth/oidc/signup", data={"username": "alice_kc", "display_name": "Alice KC"}, headers=SAME_ORIGIN, follow_redirects=False)
        assert signup_resp.status_code == 303 and signup_resp.headers["location"] == "/@alice_kc/"

        conn = dbm.connect_existing(settings.db_file, readonly=True)
        try:
            alice_acc = accounts_store.AccountStore(conn).find_by_username("alice_kc")
            assert alice_acc is not None
            alice_id = alice_acc.id
        finally:
            conn.close()

        # 3. Simulate logged-out browser starting CIMD /oauth/authorize, signing in via Keycloak OIDC callback, and resuming consent.
        mcp_browser = TestClient(app, base_url=PUBLIC_ORIGIN)
        verifier, challenge = _pkce_pair()
        auth_start = mcp_browser.get(
            "/oauth/authorize",
            params={
                "response_type": "code",
                "client_id": cimd_client_id,
                "redirect_uri": redirect_uri,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "scope": "write",
                "resource": f"{PUBLIC_ORIGIN}/mcp",
                "state": "oidc-cimd-state",
            },
            follow_redirects=False,
        )
        assert auth_start.status_code == 303
        login_loc = urlsplit(auth_start.headers["location"])
        assert login_loc.path == "/login"
        tx_id = parse_qs(login_loc.query)["tx"][0]

        with patch.object(OidcClient, "create_authorization_url", new_callable=AsyncMock, return_value="https://keycloak.example/auth?state=s2"):
            oidc_start = mcp_browser.get(f"/auth/oidc/keycloak/start?tx={tx_id}", follow_redirects=False)
        assert oidc_start.status_code == 302

        auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
        try:
            login_state = str(auth_conn.execute("SELECT state FROM oidc_states WHERE key = ?", (mcp_browser.cookies.get("claire_oidc_state"),)).fetchone()["state"])
        finally:
            auth_conn.close()

        with patch.object(OidcClient, "exchange_code", new_callable=AsyncMock, return_value={"id_token": "id-tok-2", "refresh_token": "kc-refresh-2"}), patch.object(OidcClient, "verify_id_token", new_callable=AsyncMock, return_value=alice_identity):
            oidc_cb = mcp_browser.get(f"/auth/oidc/keycloak/callback?state={login_state}&code=c2", follow_redirects=False)
        assert oidc_cb.status_code == 303
        assert oidc_cb.headers["location"] == f"/oauth/authorize?tx={tx_id}"

        consent_get = mcp_browser.get(oidc_cb.headers["location"])
        assert consent_get.status_code == 200
        assert "Claude Desktop" in consent_get.text
        assert "alice_kc" in consent_get.text

        consent_post = mcp_browser.post("/oauth/authorize", data={"tx": tx_id, "action": "approve"}, headers=SAME_ORIGIN, follow_redirects=False)
        assert consent_post.status_code == 302
        redir = urlsplit(consent_post.headers["location"])
        redir_qs = parse_qs(redir.query)
        assert redir.scheme == "http" and redir.netloc == "127.0.0.1:4100"
        assert redir_qs["state"] == ["oidc-cimd-state"]
        assert redir_qs["iss"] == [PUBLIC_ORIGIN]
        auth_code = redir_qs["code"][0]

        # 4. Token exchange with PKCE S256 + RFC 8707 resource, plus sha256 DB verification.
        mcp_client = TestClient(app, base_url=PUBLIC_ORIGIN)
        tok_resp = mcp_client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": auth_code,
                "client_id": cimd_client_id,
                "redirect_uri": redirect_uri,
                "code_verifier": verifier,
                "resource": f"{PUBLIC_ORIGIN}/mcp",
            },
        )
        assert tok_resp.status_code == 200
        tok_json = tok_resp.json()
        access_tok = tok_json["access_token"]
        refresh_tok = tok_json["refresh_token"]
        assert tok_json["scope"] == "write"

        conn = dbm.connect_existing(settings.db_file, readonly=True)
        try:
            assert conn.execute("SELECT 1 FROM oauth_tokens WHERE token = ?", (access_tok,)).fetchone() is None
            stored_row = conn.execute("SELECT token, refresh_token, resource, client_name FROM oauth_tokens WHERE token = ?", (dbm.hash_oauth_secret(access_tok),)).fetchone()
            assert stored_row is not None
            assert stored_row["refresh_token"].startswith("sha256:")
            assert stored_row["resource"] == f"{PUBLIC_ORIGIN}/mcp"
            assert stored_row["client_name"] == "Claude Desktop"
        finally:
            conn.close()

        # 5. Access MCP endpoint with opaque bearer token.
        tools_resp = _mcp_call(mcp_client, access_tok, "tools/list")
        assert tools_resp.status_code == 200
        kb_resp = _mcp_call(mcp_client, access_tok, "tools/call", {"name": "kb_list", "arguments": {}}, req_id=2)
        assert kb_resp.status_code == 200
        kb_payload = json.loads(kb_resp.json()["result"]["content"][0]["text"])
        assert kb_payload["personal_kb"] is not None
        assert any(kb["kb"] == kb_payload["personal_kb"] for kb in kb_payload["knowledge_bases"])

        # 6. Manage and revoke grant on /api/v1/me/oauth/grants (retired /api/me/oauth/grants is 404), then re-issue a fresh token for XD3 check.
        assert mcp_browser.get("/api/me/oauth/grants").status_code == 404
        grants_list = mcp_browser.get("/api/v1/me/oauth/grants")
        assert grants_list.status_code == 200
        assert len(grants_list.json()["grants"]) == 1
        grant_id = grants_list.json()["grants"][0]["grant_id"]
        revoke_resp = mcp_browser.delete(f"/api/v1/me/oauth/grants?grant_id={grant_id}", headers=SAME_ORIGIN)
        assert revoke_resp.status_code == 200 and revoke_resp.json() == {"ok": True, "revoked": 1}
        assert _mcp_call(mcp_client, access_tok, "tools/list", req_id=3).status_code == 401
        assert mcp_client.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": refresh_tok, "client_id": cimd_client_id}).status_code == 400

        # Mint a second CIMD grant for Alice to verify XD3 IdP-disable cutoff.
        v2, c2 = _pkce_pair()
        app_res = mcp_browser.post(
            "/oauth/authorize",
            data={"action": "approve", "client_id": cimd_client_id, "redirect_uri": redirect_uri, "code_challenge": c2, "code_challenge_method": "S256", "scope": "readonly", "resource": f"{PUBLIC_ORIGIN}/mcp"},
            headers=SAME_ORIGIN,
            follow_redirects=False,
        )
        code2 = parse_qs(urlsplit(app_res.headers["location"]).query)["code"][0]
        tok2_json = mcp_client.post("/oauth/token", data={"grant_type": "authorization_code", "code": code2, "client_id": cimd_client_id, "redirect_uri": redirect_uri, "code_verifier": v2}).json()
        alice_tok2 = tok2_json["access_token"]
        alice_ref2 = tok2_json["refresh_token"]
        assert _mcp_call(mcp_client, alice_tok2, "tools/list", req_id=4).status_code == 200

        # 7a. XD3: IdP disables Alice -> offline_access check suspends account and immediately revokes active MCP tokens.
        ctx = build_context(settings, WebRuntimeConfig.from_settings(settings))
        with patch.object(OidcClient, "refresh", new_callable=AsyncMock, side_effect=OidcInvalidGrantError("disabled")):
            check_result = asyncio.run(idp_status.check_account(ctx, alice_id))
        assert check_result == "invalid_grant"
        assert _mcp_call(mcp_client, alice_tok2, "tools/list", req_id=5).status_code == 401
        assert mcp_client.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": alice_ref2, "client_id": cimd_client_id}).status_code == 400

        # 7b. XD3: Admin suspends Bob via AccountStore.suspend -> immediately clears Bob's active MCP tokens.
        bob_conn = dbm.connect_existing(settings.db_file)
        try:
            bob_tok, bob_ref = dbm.create_oauth_token(bob_conn, cimd_client_id, "readonly", client_name="Claude Desktop", resource=f"{PUBLIC_ORIGIN}/mcp", account_id=bob.id)
            assert _mcp_call(mcp_client, bob_tok, "tools/list", req_id=6).status_code == 200
            accounts_store.AccountStore(bob_conn).suspend(bob.id)
            row = bob_conn.execute("SELECT 1 FROM oauth_tokens WHERE token = ?", (dbm.hash_oauth_secret(bob_tok),)).fetchone()
            assert row is None
        finally:
            bob_conn.close()
        assert _mcp_call(mcp_client, bob_tok, "tools/list", req_id=7).status_code == 401
        assert mcp_client.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": bob_ref, "client_id": cimd_client_id}).status_code == 400


def test_rauthy_production_rollback_e2e_zero_lockout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Verify Rauthy-era production DB + idp_providers.json converges via cmd_migrate + cmd_reset_password with zero lockout."""
    data_dir = tmp_path / "data"
    settings = _settings(
        data_dir,
        extra_env={
            "CLAIRE_AUTH_OIDC_ONLY": "1",
            "CLAIRE_OAUTH_ISSUER": "https://auth.claire.example/auth/v1",
        },
    )

    # 1. Seed a Rauthy-era claire.db (v63) and auth.db + idp_providers.json covering Cases A, B, C, and D.
    conn = dbm.connect(settings.db_file)
    dbm.init_db(conn)
    store = accounts_store.AccountStore(conn)
    admin = store.complete_setup(1, username="case_a_admin", display_name="Case A Admin")
    store.set_setting("mode", "network", updated_by=admin.id)
    case_b = store.create_member(username="case_b_sso", display_name="Case B OIDC")
    case_c = store.create_member(username="case_c_rauthy", display_name="Case C Rauthy")
    case_d = store.create_member(username="case_d_forgot", display_name="Case D Forgot")

    # Insert pre-v64 unhashed OAuth rows and legacy inert authorized_mcp_clients row, then downgrade schema_version to 63.
    conn.execute("INSERT INTO oauth_clients (client_id, client_name, redirect_uris, created_at) VALUES ('legacy_cli', 'Legacy CLI', '[\"http://127.0.0.1:9000/cb\"]', 1.0)")
    conn.execute("INSERT INTO oauth_codes (code, client_id, redirect_uri, code_challenge, code_challenge_method, scope, granted_scope, expires_at, account_id) VALUES ('raw_legacy_code', 'legacy_cli', 'http://127.0.0.1:9000/cb', 'ch', 'S256', 'readonly', 'readonly', 9999999999.0, ?)", (admin.id,))
    conn.execute("INSERT INTO oauth_tokens (token, refresh_token, client_id, scope, granted_scope, token_family_id, created_at, expires_at, account_id) VALUES ('raw_legacy_access_token_12345', 'raw_legacy_refresh_12345', 'legacy_cli', 'write', 'write', 'fam_legacy', 1.0, 9999999999.0, ?)", (admin.id,))
    conn.execute("INSERT INTO authorized_mcp_clients (account_id, client_id, display_name, approved_max_scope, status, first_seen_at, last_seen_at) VALUES (?, 'legacy_mcp', 'Legacy MCP', 'write', 'active', 1.0, 1.0)", (admin.id,))
    conn.execute("UPDATE meta SET value='63' WHERE key='schema_version'")
    conn.commit()
    conn.close()

    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
    try:
        sec = get_secret_service(data_dir / "auth" / "master.key")
        # Case A: local password + Rauthy identity + open Rauthy admin gate.
        auth_db.set_password(auth_conn, admin.id, "CaseA-LocalPass#2026", username="case_a_admin")
        auth_db.link_account_identity(auth_conn, iss="https://auth.claire.example/auth/v1", sub="rauthy-a", account_id=admin.id, provider_id="rauthy", created_account=False)
        auth_db.create_rauthy_admin_gate(auth_conn, account_id=admin.id, session_nonce="gate-1", rauthy_sub="rauthy-a")

        # Case B: Rauthy identity + surviving Keycloak OIDC identity.
        auth_db.link_account_identity(auth_conn, iss="https://auth.claire.example/auth/v1", sub="rauthy-b", account_id=case_b.id, provider_id="rauthy", created_account=False)
        auth_db.link_account_identity(auth_conn, iss="https://keycloak.example/realms/main", sub="kc-b-sub", account_id=case_b.id, provider_id="keycloak", created_account=True)

        # Case C: Rauthy-only account with stored email and no local password or surviving OIDC link.
        auth_db.link_account_identity(auth_conn, iss="https://auth.claire.example/auth/v1", sub="rauthy-c", account_id=case_c.id, provider_id="rauthy", created_account=True)
        auth_db.set_account_email(auth_conn, case_c.id, "case_c@claire.test.org", source="oidc_signup", rauthy_synced=True)

        # Case D: Rauthy-era account whose operator will reset password via cmd_reset_password.
        auth_db.link_account_identity(auth_conn, iss="https://auth.claire.example/auth/v1", sub="rauthy-d", account_id=case_d.id, provider_id="rauthy", created_account=True)

        auth_db.save_idp_providers(
            data_dir,
            [
                auth_db.IdpProviderMeta(id="rauthy", type="oidc", display_name="Rauthy", client_id="claire-rauthy", enabled=True, allow_signup=True, issuer="https://auth.claire.example/auth/v1", scopes=("openid", "email", "profile")),
                auth_db.IdpProviderMeta(id="keycloak", type="oidc", display_name="Campus Keycloak", client_id="claire-kc", enabled=True, allow_signup=True, issuer="https://keycloak.example/realms/main", scopes=("openid", "email", "profile", "offline_access"), reauth_max_age=0, reauth_session="same"),
            ],
        )
        # Inject legacy hosted_domain + github entry into idp_providers.json.
        idp_path = data_dir / "auth" / "idp_providers.json"
        raw_idp = json.loads(idp_path.read_text(encoding="utf-8"))
        raw_idp["providers"][1]["hosted_domain"] = "legacy.example"
        raw_idp["providers"].append({"id": "github", "type": "github", "display_name": "GitHub", "client_id": "gh-old"})
        idp_path.write_text(json.dumps(raw_idp), encoding="utf-8")
        auth_db.set_idp_client_secret(auth_conn, "rauthy", "rauthy-secret", secret_service=sec)
        auth_db.set_idp_client_secret(auth_conn, "keycloak", "kc-secret", secret_service=sec)
    finally:
        auth_conn.close()

    # 2. Run cmd_migrate (upgrades claire.db to v64 and runs retire_rauthy_auth_state).
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    assert cli.cmd_migrate(SimpleNamespace()) == 0
    migrate_out = capsys.readouterr().out
    assert f"schema_version={dbm.SCHEMA_VERSION}" in migrate_out
    assert "case_c_rauthy" in migrate_out
    assert "case_d_forgot" in migrate_out

    # Extract recovery password printed for Case C.
    case_c_password = None
    for line in migrate_out.splitlines():
        if "username=case_c_rauthy " in line and "password=" in line:
            case_c_password = line.split("password=", 1)[1].strip()
            break
    assert case_c_password is not None and len(case_c_password) == 24

    # 3. Run cmd_reset_password for Case D.
    case_d_password = "CaseD-OperatorReset#2026"
    monkeypatch.setattr("sys.stdin", io.StringIO(f"{case_d_password}\n"))
    assert cli.cmd_reset_password(SimpleNamespace(username="case_d_forgot", generate=False, password_stdin=True, keep_sessions=False, json=True)) == 0
    reset_out = json.loads(capsys.readouterr().out)
    assert reset_out["ok"] is True and reset_out["username"] == "case_d_forgot"

    # Verify DB convergence: v64, unhashed code deleted, unhashed token revoked, inert table kept, Keycloak kept.
    conn = dbm.connect_existing(settings.db_file, readonly=True)
    try:
        assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION >= 64
        assert conn.execute("SELECT COUNT(*) FROM oauth_codes WHERE code='raw_legacy_code'").fetchone()[0] == 0
        tok_row = conn.execute("SELECT revoked_at FROM oauth_tokens WHERE token='raw_legacy_access_token_12345'").fetchone()
        assert tok_row is not None and tok_row["revoked_at"] is not None
        assert conn.execute("SELECT COUNT(*) FROM authorized_mcp_clients").fetchone()[0] == 1
    finally:
        conn.close()

    # 4. Boot live Starlette server and verify all 4 accounts (Cases A–D) + built-in OAuth 2.1 work cleanly.
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="mock")))
    KnowledgeBaseManager(settings).define_kb("Case B KB", is_personal=True, is_public=False, account_id=case_b.id)

    with TestClient(app, base_url=PUBLIC_ORIGIN) as client:
        # Legacy Rauthy token gets 401 with PRM header pointing to Claire built-in AS.
        stale_mcp = _mcp_call(client, "raw_legacy_access_token_12345", "tools/list")
        assert stale_mcp.status_code == 401
        assert f'resource_metadata="{PUBLIC_ORIGIN}/.well-known/oauth-protected-resource"' in stale_mcp.headers["WWW-Authenticate"]

        # Case A, C, D local password logins succeed.
        for uname, pw in (("case_a_admin", "CaseA-LocalPass#2026"), ("case_c_rauthy", case_c_password), ("case_d_forgot", case_d_password)):
            c_local = TestClient(app, base_url=PUBLIC_ORIGIN)
            resp = c_local.post("/login", data={"username": uname, "password": pw}, headers=SAME_ORIGIN, follow_redirects=False)
            assert resp.status_code == 303, (uname, resp.status_code, resp.text)
            assert c_local.get("/api/me").status_code == 200

        # Case B Keycloak OIDC login succeeds and can authorize built-in OAuth 2.1 + access /mcp.
        c_oidc = TestClient(app, base_url=PUBLIC_ORIGIN)
        with patch.object(OidcClient, "create_authorization_url", new_callable=AsyncMock, return_value="https://keycloak.example/auth?state=rb"):
            assert c_oidc.get("/auth/oidc/keycloak/start", follow_redirects=False).status_code == 302
        auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
        try:
            rb_state = str(auth_conn.execute("SELECT state FROM oidc_states WHERE key = ?", (c_oidc.cookies.get("claire_oidc_state"),)).fetchone()["state"])
        finally:
            auth_conn.close()
        case_b_id = ExternalIdentity(iss="https://keycloak.example/realms/main", sub="kc-b-sub", email="case_b@example.org", display_name="Case B OIDC", claims={})
        with patch.object(OidcClient, "exchange_code", new_callable=AsyncMock, return_value={"id_token": "id-b", "refresh_token": "rt-b"}), patch.object(OidcClient, "verify_id_token", new_callable=AsyncMock, return_value=case_b_id):
            cb_b = c_oidc.get(f"/auth/oidc/keycloak/callback?state={rb_state}&code=cb", follow_redirects=False)
        assert cb_b.status_code == 302 and cb_b.headers["location"] == "/@case_b_sso/"

        reg = client.post("/oauth/register", json={"client_name": "Post-Rollback Client", "redirect_uris": ["http://127.0.0.1:4200/cb"]})
        assert reg.status_code == 201
        cid = reg.json()["client_id"]
        v_b, ch_b = _pkce_pair()
        auth_b = c_oidc.post(
            "/oauth/authorize",
            data={"action": "approve", "client_id": cid, "redirect_uri": "http://127.0.0.1:4200/cb", "code_challenge": ch_b, "code_challenge_method": "S256", "scope": "readonly", "resource": f"{PUBLIC_ORIGIN}/mcp"},
            headers=SAME_ORIGIN,
            follow_redirects=False,
        )
        assert auth_b.status_code == 302
        code_b = parse_qs(urlsplit(auth_b.headers["location"]).query)["code"][0]
        tok_b = client.post("/oauth/token", data={"grant_type": "authorization_code", "code": code_b, "client_id": cid, "redirect_uri": "http://127.0.0.1:4200/cb", "code_verifier": v_b}).json()["access_token"]
        assert _mcp_call(client, tok_b, "tools/list").status_code == 200
