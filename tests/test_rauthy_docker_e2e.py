"""Real Docker Rauthy v0.37.2 E2E test for Phase RC2 + RC3 cutover flows.

Gated by ``CB_RAUTHY_E2E_TEST=1`` and a running Docker daemon:
1. Boots a real ``ghcr.io/sebadob/rauthy:0.37.2`` sidecar (embedded Hiqlite).
2. Boots a real Claire ``serve-api`` process with ``CLAIRE_AUTH_OIDC_ONLY=1`` and ``CLAIRE_OAUTH_ISSUER``.
3. Verifies `/setup` OIDC bootstrap with `claire-admins` group claim (rejecting non-admin group first).
4. Verifies sealed local login/password/reauth surfaces, `/invite/{code}` OIDC-only signup, OIDC step-up reauth,
   Rauthy back-channel logout, `XD3` disable cutoff, and live Hiqlite backup/restore probe.
"""

from __future__ import annotations

import asyncio
import html
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx
import pytest

from claire.api.accounts_routes import idp_status
from claire.api.accounts_routes.common import build_context
from claire.api.security import WebRuntimeConfig
from claire.api.oidc import IdpProviderMeta
from claire.store import accounts as accounts_store
from claire.store import auth_db
from claire.store import db as dbm
from claire.store.secrets import get_secret_service
from tests.auth_bench.common import AuthBenchConfig, new_local_browser
from tests.auth_bench.rauthy_driver import ALICE_EMAIL, RauthyDriver, _extract_template
from tests.idp_stack import free_port

DOCKER = shutil.which("docker")
pytestmark = pytest.mark.skipif(
    DOCKER is None or os.environ.get("CB_RAUTHY_E2E_TEST") != "1",
    reason="requires Docker and CB_RAUTHY_E2E_TEST=1",
)

ADMIN_EMAIL = "claire-owner@rauthy.test"
HTTP_TIMEOUT = 30.0

_SERVER_LAUNCHER = """
import sys

from claire_bible.bootstrap import configure

configure()
from claire.api.accounts_routes import idp_status

idp_status.IDP_ACCOUNT_CHECK_START_DELAY_SECONDS = 86400.0
from claire_bible.cli import main

sys.exit(main(["serve-api"]))
"""


@dataclass
class _Settings:
    db_file: Path
    data_dir: Path
    public_url: str
    environment: str = "development"
    cors_allowed_origins: str = ""
    auth_oidc_only: bool = True
    admin_bootstrap_claim: str = "groups"
    admin_bootstrap_group: str = "claire-admins"


def _resolve_bridge_gateway_ip() -> str:
    res = subprocess.run(
        ["docker", "network", "inspect", "bridge", "-f", "{{(index .IPAM.Config 0).Gateway}}"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    gw = res.stdout.strip() if res.returncode == 0 else ""
    return gw or "172.17.0.1"


def _rauthy_authorize_submit(driver: RauthyDriver, idp_browser: Any, auth_url: str, *, email: str, password: str) -> str:
    """Follow an OIDC authorize URL at Rauthy, submit email+password+PoW if prompted, and return the RP callback URL."""
    get_resp = idp_browser.get(auth_url)
    if get_resp.status_code in (301, 302, 303, 307, 308):
        return get_resp.headers["location"]
    assert get_resp.status_code == 200, get_resp.text[:300]

    csrf_token = _extract_template(get_resp.text, "tpl_csrf_token")
    login_action = _extract_template(get_resp.text, "tpl_login_action")
    params = dict(parse_qsl(urlsplit(auth_url).query))
    scopes = [part for part in params.get("scope", "openid").split() if part]
    base_payload: dict[str, Any] = {
        "client_id": params["client_id"],
        "redirect_uri": params["redirect_uri"],
        "scopes": scopes,
        "state": params.get("state", ""),
        "nonce": params.get("nonce", ""),
        "code_challenge": params.get("code_challenge", ""),
        "code_challenge_method": params.get("code_challenge_method", "S256"),
    }
    if login_action == "Refresh":
        resp = idp_browser.post(
            f"{driver.base_url}/auth/v1/oidc/authorize/refresh",
            json=base_payload,
            headers={"x-csrf-token": csrf_token, "Origin": driver.base_url},
        )
    else:
        pow_sol = driver._solve_pow_challenge(idp_browser)
        resp = idp_browser.post(
            f"{driver.base_url}/auth/v1/oidc/authorize",
            json={"email": email, "password": password, "pow": pow_sol, **base_payload},
            headers={"x-csrf-token": csrf_token, "Origin": driver.base_url},
        )
    assert resp.status_code == 202, f"Rauthy authorize failed ({resp.status_code}): {resp.text[:300]}"
    return str(resp.headers["location"])


def _start_claire_server(data_dir: Path, *, port: int, authority: str, issuer: str, rauthy_internal_url: str | None = None) -> subprocess.Popen[str]:
    clean_env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAIRE_", "CB_"))}
    if rauthy_internal_url:
        # The Rauthy admin API of the JIT gate (rauthy_ops.set_rauthy_account_admin_role).
        clean_env["CLAIRE_RAUTHY_INTERNAL_URL"] = rauthy_internal_url
    clean_env.update(
        CLAIRE_APP_ROOT=str(data_dir.parent),
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_PROVIDER="mock",
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CB_DATA_DIR=str(data_dir),
        CLAIRE_INJECT_HOST="0.0.0.0",
        CLAIRE_INJECT_PORT=str(port),
        CLAIRE_FQDN=authority,
        CLAIRE_PUBLIC_URL=f"http://{authority}/",
        CLAIRE_AUTH_OIDC_ONLY="1",
        CLAIRE_ADMIN_BOOTSTRAP_CLAIM="groups",
        CLAIRE_ADMIN_BOOTSTRAP_GROUP="claire-admins",
        CLAIRE_OAUTH_ISSUER=issuer,
        PYTHONDONTWRITEBYTECODE="1",
    )
    mig = subprocess.run([sys.executable, "-m", "claire_bible.cli", "migrate"], cwd=data_dir.parent, env=clean_env, capture_output=True, text=True, timeout=60)
    assert mig.returncode == 0, mig.stdout + mig.stderr

    proc = subprocess.Popen(
        [sys.executable, "-c", _SERVER_LAUNCHER],
        cwd=data_dir.parent,
        env=clean_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        assert proc.poll() is None, (proc.stdout.read() if proc.stdout else "")
        try:
            r = httpx.get(f"http://{authority}/health", timeout=2.0, trust_env=False)
            if r.status_code in (200, 404, 503):
                return proc
        except Exception:
            pass
        time.sleep(0.25)
    proc.terminate()
    raise AssertionError("Claire server did not become ready in time")


def _stop_claire_server(proc: subprocess.Popen[str] | None) -> None:
    if proc is None:
        return
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def test_real_rauthy_docker_rc3_oidc_only_lifecycle(tmp_path: Path):
    run_dir = tmp_path / "rauthy-bench"
    claire_root = tmp_path / "claire-app"
    claire_data = claire_root / "data"
    claire_data.mkdir(parents=True, exist_ok=True)
    gw_ip = _resolve_bridge_gateway_ip()
    claire_port = free_port()
    claire_authority = f"{gw_ip}:{claire_port}"
    claire_origin = f"http://{claire_authority}"

    bench_cfg = AuthBenchConfig(run_dir=run_dir, project=f"cb-e2e-{claire_port}")
    driver = RauthyDriver(config=bench_cfg, allow_private_cimd=True)
    claire_proc: subprocess.Popen[str] | None = None
    try:
        from claire.accounts import rauthy_ops

        driver.start()
        admin_pw = "OwnerRauthyPass123!"
        created_owner = driver._api(
            "POST",
            "/users",
            json={
                "email": ADMIN_EMAIL,
                "given_name": "Claire",
                "family_name": "Owner",
                "language": "en",
                "roles": ["user"],
                "groups": ["user"],
            },
        ).json()
        driver._api(
            "PUT",
            f"/users/{created_owner['id']}",
            json={
                "email": ADMIN_EMAIL,
                "given_name": "Claire",
                "family_name": "Owner",
                "language": "en",
                "password": admin_pw,
                "roles": ["user"],
                "groups": ["user"],
                "enabled": True,
                "email_verified": True,
            },
        )

        # Provision Rauthy scopes, `claire-admins` group membership, `claire` confidential OIDC client,
        # and Claire IdP config idempotently via `rauthy_ops.bootstrap_rauthy_oidc`.
        bootstrap_summary = rauthy_ops.bootstrap_rauthy_oidc(
            data_dir=claire_data,
            rauthy_url=driver.base_url,
            public_url=claire_origin,
            admin_email=ADMIN_EMAIL,
            api_key_name=driver._api_key_name,
            api_key_secret=driver._api_key_secret,
            wait_seconds=10,
        )
        assert bootstrap_summary["issuer"] == str(driver.discovery()["issuer"])
        assert bootstrap_summary["admin_group"] == "claire-admins"
        # Ensure second run stays idempotent.
        assert rauthy_ops.bootstrap_rauthy_oidc(
            data_dir=claire_data,
            rauthy_url=driver.base_url,
            public_url=claire_origin,
            admin_email=ADMIN_EMAIL,
            api_key_name=driver._api_key_name,
            api_key_secret=driver._api_key_secret,
            wait_seconds=10,
        )["issuer"] == bootstrap_summary["issuer"]

        post_logout_uri = f"{claire_origin}/login"
        # The ops credentials of the JIT Rauthy admin gate, as `cb-manuscript` writes them.
        rauthy_ops._atomic_write_private(
            rauthy_ops._bootstrap_meta_path(claire_data),
            json.dumps({"admin_email": ADMIN_EMAIL, "api_key_name": driver._api_key_name, "api_key_secret": driver._api_key_secret}),
        )
        # Password policy with a real Rauthy. The first bootstrap gave the first-deployment default and recorded it. Rauthy gives 401 to a read with an API key, thus the record of Claire is the source.
        assert rauthy_ops.load_recorded_rauthy_password_policy(claire_data) == rauthy_ops.DEFAULT_RAUTHY_PASSWORD_POLICY
        policy_read = httpx.get(f"{driver.base_url}/auth/v1/password_policy", headers={"Authorization": f"API-Key {driver._api_key_name}${driver._api_key_secret}"}, timeout=HTTP_TIMEOUT, trust_env=False)
        assert policy_read.status_code == 401, policy_read.text[:300]

        def _put_owner_password(password: str) -> int:
            with rauthy_ops._RauthyApiClient(base_url=driver.base_url, api_key_name=driver._api_key_name, api_key_secret=driver._api_key_secret) as ops_client:
                status, _body = ops_client.api(
                    "PUT",
                    f"/users/{created_owner['id']}",
                    {"email": ADMIN_EMAIL, "given_name": "Claire", "family_name": "Owner", "language": "en", "password": password, "roles": ["user"], "groups": ["user", "claire-admins"], "enabled": True, "email_verified": True},
                )
                return status

        # The default needs one uppercase letter: Rauthy refuses a password without one.
        no_upper_pw = "owner-rauthy-pass-123!"
        assert _put_owner_password(no_upper_pw) == 400
        # The policy of the server administrator (no uppercase rule, no history rule) stays after a later bootstrap, and Rauthy then accepts the same password.
        admin_policy = rauthy_ops.set_rauthy_password_policy(
            data_dir=claire_data,
            policy={**rauthy_ops.DEFAULT_RAUTHY_PASSWORD_POLICY, "include_upper_case": 0, "not_recently_used": 0, "valid_days": 365},
            rauthy_internal_url=driver.base_url,
        )
        assert admin_policy["include_upper_case"] is None and admin_policy["not_recently_used"] is None and admin_policy["valid_days"] == 365
        rauthy_ops.bootstrap_rauthy_oidc(
            data_dir=claire_data,
            rauthy_url=driver.base_url,
            public_url=claire_origin,
            admin_email=ADMIN_EMAIL,
            api_key_name=driver._api_key_name,
            api_key_secret=driver._api_key_secret,
            wait_seconds=10,
        )
        assert rauthy_ops.load_recorded_rauthy_password_policy(claire_data) == admin_policy
        assert _put_owner_password(no_upper_pw) == 200
        assert _put_owner_password(admin_pw) == 200

        claire_proc = _start_claire_server(claire_data, port=claire_port, authority=claire_authority, issuer=str(driver.discovery()["issuer"]), rauthy_internal_url=driver.base_url)
        real_issuer = str(bootstrap_summary["issuer"])
        existing_scopes = {s["name"] for s in driver._api("GET", "/scopes").json()}

        # 1. Verify /setup OIDC bootstrap rejects non-admin Alice and accepts claire-admins Owner.
        admin_claire = httpx.Client(base_url=claire_origin, timeout=HTTP_TIMEOUT, follow_redirects=False, trust_env=False)
        alice_idp_browser = new_local_browser()
        owner_idp_browser = new_local_browser()
        alice_claire = httpx.Client(base_url=claire_origin, timeout=HTTP_TIMEOUT, follow_redirects=False, trust_env=False)
        try:
            start_non_admin = admin_claire.get("/auth/oidc/rauthy/start?purpose=setup")
            assert start_non_admin.status_code == 302
            non_admin_cb = _rauthy_authorize_submit(driver, alice_idp_browser, start_non_admin.headers["location"], email=ALICE_EMAIL, password=driver._users[ALICE_EMAIL]["password"])
            denied_setup = admin_claire.get(non_admin_cb, headers={"Accept": "application/json"})
            if denied_setup.status_code != 403:
                _stop_claire_server(claire_proc)
                logs = claire_proc.stdout.read() if (claire_proc and claire_proc.stdout) else ""
                pytest.fail(f"Expected 403, got {denied_setup.status_code} {denied_setup.text}\nClaire logs:\n{logs[-3000:]}")
            assert denied_setup.json()["error"] == "admin_bootstrap_denied", f"{denied_setup.status_code} {denied_setup.text}"

            start_admin = admin_claire.get("/auth/oidc/rauthy/start?purpose=setup")
            assert start_admin.status_code == 302
            owner_cb = _rauthy_authorize_submit(driver, owner_idp_browser, start_admin.headers["location"], email=ADMIN_EMAIL, password=admin_pw)
            cb_res = admin_claire.get(owner_cb, headers={"Accept": "application/json"})
            assert cb_res.status_code == 303 and cb_res.headers["location"] == "/setup", f"{cb_res.status_code} {cb_res.text} scopes={driver._api('GET', '/scopes').json()}"

            setup_page = admin_claire.get("/setup")
            assert setup_page.status_code == 200 and 'type="password"' not in setup_page.text
            done_setup = admin_claire.post(
                "/setup",
                data={"username": "rauthy_kim", "display_name": "Rauthy Owner", "ack": "1"},
                headers={"Origin": claire_origin, "Sec-Fetch-Site": "same-origin"},
            )
            assert done_setup.status_code == 303 and done_setup.headers["location"] == "/"

            # JIT Rauthy admin gate: Rauthy copies the roles into its browser session only at a sign-in, so the gate sends the browser through one sign-in at Rauthy after the grant. The owner's Rauthy session is from the setup sign-in (no rauthy_admin).
            def _rauthy_session_roles() -> str:
                info = owner_idp_browser.get(f"{driver.base_url}/auth/v1/oidc/sessioninfo")
                assert info.status_code == 200, info.text[:300]
                return str(info.json().get("roles") or "")

            assert "rauthy_admin" not in _rauthy_session_roles()
            gate_open = admin_claire.post("/api/admin/rauthy-gate/open", headers={"Origin": claire_origin, "Sec-Fetch-Site": "same-origin"})
            assert gate_open.status_code == 200, gate_open.text
            owner_rauthy_id = created_owner["id"]
            assert "rauthy_admin" in driver._api("GET", f"/users/{owner_rauthy_id}").json()["roles"]
            gate_cb = _rauthy_authorize_submit(driver, owner_idp_browser, gate_open.json()["launch_url"], email=ADMIN_EMAIL, password=admin_pw)
            # The single sign-on round trip put the granted role into the existing Rauthy session.
            assert "rauthy_admin" in _rauthy_session_roles().split(",")
            gate_cb_res = admin_claire.get(gate_cb)
            assert gate_cb_res.status_code == 303, gate_cb_res.text
            enter_url = gate_cb_res.headers["location"]
            assert enter_url.startswith(f"{driver.base_url}/_claire_gate/enter?token=")
            # No edge in this test: the handoff path of the Rauthy host goes to Claire directly.
            gate_enter = admin_claire.get(f"/_claire_gate/enter?token={enter_url.split('?token=', 1)[1]}")
            assert gate_enter.status_code == 303 and gate_enter.headers["location"] == "/auth/v1/admin"
            gate_cookie = next(v for k, v in gate_enter.cookies.items() if "claire_rauthy_gate" in k)
            gate_cookie_name = next(k for k in gate_enter.cookies.keys() if "claire_rauthy_gate" in k)
            check_client = httpx.Client(base_url=claire_origin, timeout=HTTP_TIMEOUT, trust_env=False)
            try:
                assert check_client.get("/_claire_gate/check", headers={"Cookie": f"{gate_cookie_name}={gate_cookie}"}).status_code == 204
                gate_close = admin_claire.post("/api/admin/rauthy-gate/close", headers={"Origin": claire_origin, "Sec-Fetch-Site": "same-origin"})
                assert gate_close.status_code == 200 and gate_close.json()["open"] is False
                assert check_client.get("/_claire_gate/check", headers={"Cookie": f"{gate_cookie_name}={gate_cookie}"}).status_code == 401
            finally:
                check_client.close()
            assert "rauthy_admin" not in driver._api("GET", f"/users/{owner_rauthy_id}").json()["roles"]

            # Switch to network mode and verify invite-based OIDC signup for Alice.
            mode_conn = dbm.connect_existing(claire_data / "claire.db")
            try:
                accounts_store.AccountStore(mode_conn).set_setting("mode", "network", updated_by=1)
            finally:
                mode_conn.close()

            inv = admin_claire.post(
                "/api/invites",
                json={"max_uses": 1},
                headers={"Origin": claire_origin, "Sec-Fetch-Site": "same-origin"},
            )
            assert inv.status_code == 201
            invite_code = inv.json()["code"]
            assert '<form method="POST"' not in admin_claire.get(f"/invite/{invite_code}").text
            assert admin_claire.post(f"/invite/{invite_code}", json={"username": "x", "display_name": "X", "password": "Password123!"}, headers={"Origin": claire_origin, "Sec-Fetch-Site": "same-origin"}).status_code == 404

            # Alice starts OIDC signup using her active Rauthy SSO browser session (Refresh flow).
            alice_start = alice_claire.get(f"/auth/oidc/rauthy/start?invite={invite_code}")
            assert alice_start.status_code == 302
            alice_cb = _rauthy_authorize_submit(driver, alice_idp_browser, alice_start.headers["location"], email=ALICE_EMAIL, password=driver._users[ALICE_EMAIL]["password"])
            cb_alice = alice_claire.get(alice_cb)
            assert cb_alice.status_code == 303 and cb_alice.headers["location"] == "/auth/oidc/signup"

            alice_signup = alice_claire.post(
                "/auth/oidc/signup",
                json={"username": "alice_rauthy", "display_name": "Alice Rauthy"},
                headers={"Origin": claire_origin, "Sec-Fetch-Site": "same-origin"},
            )
            assert alice_signup.status_code == 200 and alice_signup.json()["username"] == "alice_rauthy"
            alice_me = alice_claire.get("/api/me").json()
            assert alice_me["username"] == "alice_rauthy" and alice_me["has_password"] is False

            # 2. Step-up reauth via Rauthy (prompt=login).
            reauth_start = alice_claire.post(
                "/api/auth/reauth/oidc/rauthy/start",
                json={"return_to": "/account/security"},
                headers={"Origin": claire_origin, "Sec-Fetch-Site": "same-origin"},
            )
            assert reauth_start.status_code == 200
            reauth_cb = _rauthy_authorize_submit(driver, alice_idp_browser, reauth_start.json()["authorization_url"], email=ALICE_EMAIL, password=driver._users[ALICE_EMAIL]["password"])
            reauth_done = alice_claire.get(reauth_cb)
            assert reauth_done.status_code == 303 and "reauth=done" in reauth_done.headers["location"]

            # 2b. RC4 Resource Server + OAuth AS retirement E2E against live Rauthy.
            for retired_method, retired_path in (
                ("GET", "/.well-known/oauth-authorization-server"),
                ("POST", "/oauth/register"),
                ("GET", "/oauth/authorize"),
                ("POST", "/oauth/token"),
                ("POST", "/oauth/revoke"),
                ("POST", "/oauth/device_authorization"),
                ("GET", "/device"),
                ("GET", "/api/me/oauth/grants"),
                ("GET", "/api/v1/me/oauth/grants"),
            ):
                retired_res = alice_claire.request(retired_method, retired_path)
                assert retired_res.status_code == 404, f"{retired_method} {retired_path} returned {retired_res.status_code}"

            prm_res = admin_claire.get("/.well-known/oauth-protected-resource")
            assert prm_res.status_code == 200
            prm_body = prm_res.json()
            assert prm_body["resource"] == f"{claire_origin}/mcp"
            assert prm_body["authorization_servers"] == [real_issuer.rstrip("/")]

            for custom_scope in ("readonly", "write"):
                if custom_scope not in existing_scopes:
                    driver._api("POST", "/scopes", json={"scope": custom_scope})
                    existing_scopes.add(custom_scope)
            mcp_client_id = "mcp-thirdparty-client"
            mcp_redirect_uri = "http://127.0.0.1/mcp-cb"
            mcp_client_secret = driver._ensure_confidential_client(
                client_id=mcp_client_id,
                name="Third-Party MCP Client",
                redirect_uris=[mcp_redirect_uri],
                post_logout_redirect_uris=[],
                flows_enabled=["authorization_code", "refresh_token"],
                scopes=["openid", "email", "profile", "readonly", "write"],
                default_scopes=["openid"],
                allowed_resources=[f"{claire_origin}/mcp", claire_origin],
                backchannel_logout_uri=None,
                claims=None,
            )

            mcp_http = httpx.Client(base_url=claire_origin, timeout=HTTP_TIMEOUT, follow_redirects=False, trust_env=False)
            try:
                ro_flow = driver._run_authorize_flow(
                    alice_idp_browser,
                    client_id=mcp_client_id,
                    client_secret=mcp_client_secret,
                    redirect_uri=mcp_redirect_uri,
                    scopes=("openid", "readonly"),
                    resource=f"{claire_origin}/mcp",
                    username=ALICE_EMAIL,
                    password=driver._users[ALICE_EMAIL]["password"],
                )
                assert ro_flow.get("ok") and ro_flow.get("access_token"), ro_flow
                ro_jwt = str(ro_flow["access_token"])
                ro_kbs = mcp_http.get("/api/v1/kbs", headers={"Authorization": f"Bearer {ro_jwt}"})
                assert ro_kbs.status_code == 200, ro_kbs.text
                ro_mcp = mcp_http.post(
                    "/mcp",
                    headers={"Authorization": f"Bearer {ro_jwt}"},
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                )
                assert ro_mcp.status_code == 200, ro_mcp.text

                write_flow = driver._run_authorize_flow(
                    alice_idp_browser,
                    client_id=mcp_client_id,
                    client_secret=mcp_client_secret,
                    redirect_uri=mcp_redirect_uri,
                    scopes=("openid", "readonly", "write"),
                    resource=f"{claire_origin}/mcp",
                    username=ALICE_EMAIL,
                    password=driver._users[ALICE_EMAIL]["password"],
                )
                assert write_flow.get("ok") and write_flow.get("access_token"), write_flow
                write_jwt = str(write_flow["access_token"])

                # Issue #1738: third-party client write scope is downgraded/blocked until owner approves on /account/mcp.
                blocked_rest = mcp_http.post(
                    "/api/v1/extraction/stage",
                    headers={"Authorization": f"Bearer {write_jwt}"},
                    json={"text": "RC4 Rauthy blocked write note"},
                )
                assert blocked_rest.status_code == 403, blocked_rest.text
                assert blocked_rest.json()["error"] == "client_write_approval_required"
                assert "insufficient_scope" in blocked_rest.headers.get("www-authenticate", "")
                blocked_mcp = mcp_http.post(
                    "/mcp",
                    headers={"Authorization": f"Bearer {write_jwt}"},
                    json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "extract_stage", "arguments": {"text": "RC4 Rauthy blocked mcp note"}}},
                )
                assert blocked_mcp.status_code == 200 and "client_write_approval_required" in blocked_mcp.text, blocked_mcp.text
                clients_list = alice_claire.get("/api/me/mcp/clients")
                assert clients_list.status_code == 200
                matched_clients = [c for c in clients_list.json()["clients"] if c["client_id"] == mcp_client_id]
                assert matched_clients and matched_clients[0]["status"] == "pending_write", matched_clients

                approve_res = alice_claire.post(
                    "/api/me/mcp/clients/approve",
                    json={"client_id": mcp_client_id},
                    headers={"Origin": claire_origin, "Sec-Fetch-Site": "same-origin"},
                )
                assert approve_res.status_code == 200, approve_res.text

                allowed_kbs = mcp_http.get("/api/v1/kbs", headers={"Authorization": f"Bearer {write_jwt}"})
                assert allowed_kbs.status_code == 200, allowed_kbs.text
                allowed_stage = mcp_http.post(
                    "/api/v1/extraction/stage",
                    headers={"Authorization": f"Bearer {write_jwt}"},
                    json={"text": "RC4 Rauthy approved write note"},
                )
                assert allowed_stage.status_code in (200, 201), allowed_stage.text
                allowed_mcp = mcp_http.post(
                    "/mcp",
                    headers={"Authorization": f"Bearer {write_jwt}"},
                    json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "kb_list", "arguments": {}}},
                )
                assert allowed_mcp.status_code == 200, allowed_mcp.text

                revoke_res = alice_claire.delete(
                    f"/api/me/mcp/clients?client_id={mcp_client_id}",
                    headers={"Origin": claire_origin, "Sec-Fetch-Site": "same-origin"},
                )
                assert revoke_res.status_code == 200 and revoke_res.json()["revoked"] == 1
                revoked_mcp = mcp_http.post(
                    "/mcp",
                    headers={"Authorization": f"Bearer {write_jwt}"},
                    json={"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "kb_list", "arguments": {}}},
                )
                assert revoked_mcp.status_code == 401, revoked_mcp.text
            finally:
                mcp_http.close()

            # 3. Back-channel logout from Rauthy invalidates Alice's Claire session.
            check_auth = auth_db.connect_auth_db(auth_db.auth_db_path(claire_data))
            try:
                alice_id_tok_row = check_auth.execute("SELECT id_token FROM idp_sessions ORDER BY created_at DESC LIMIT 1").fetchone()
                alice_id_token = str(alice_id_tok_row[0]) if alice_id_tok_row else ""
            finally:
                check_auth.close()
            assert alice_id_token
            logout_q = urlencode({"id_token_hint": alice_id_token, "post_logout_redirect_uri": post_logout_uri})
            logout_get = alice_idp_browser.get(
                f"{driver.base_url}/auth/v1/oidc/logout?{logout_q}",
                headers={"Sec-Fetch-Site": "none", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"},
            )
            if logout_get.status_code == 200 and "location" not in logout_get.headers:
                l_csrf = _extract_template(logout_get.text, "tpl_csrf_token")
                logout_post = alice_idp_browser.post(
                    f"{driver.base_url}/auth/v1/oidc/logout",
                    data={"id_token_hint": alice_id_token, "post_logout_redirect_uri": post_logout_uri},
                    headers={"x-csrf-token": l_csrf, "Origin": driver.base_url},
                )
                assert logout_post.status_code in (200, 202, 302, 303), logout_post.text[:200]
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline:
                if alice_claire.get("/api/me").status_code == 404:
                    break
                time.sleep(0.25)
            assert alice_claire.get("/api/me").status_code == 404

            # 4. XD3 disable cutoff: disable Alice in Rauthy -> status check suspends Claire account immediately.
            driver.disable_user(ALICE_EMAIL)
            settings = _Settings(db_file=claire_data / "claire.db", data_dir=claire_data, public_url=f"{claire_origin}/")
            ctx = build_context(settings, WebRuntimeConfig.from_settings(settings))
            conn = dbm.connect_existing(claire_data / "claire.db")
            try:
                alice_acct = accounts_store.AccountStore(conn).find_by_username("alice_rauthy")
                assert alice_acct is not None
            finally:
                conn.close()
            result = asyncio.run(idp_status.check_account(ctx, alice_acct.id))
            assert result == "invalid_grant"
            verify_conn = dbm.connect_existing(claire_data / "claire.db")
            try:
                suspended_acct = accounts_store.AccountStore(verify_conn).get(alice_acct.id)
                assert suspended_acct.status == "suspended"
            finally:
                verify_conn.close()

            # 5. Live Rauthy Hiqlite backup/restore probe succeeds.
            backup_probe = driver.backup_and_restore_probe()
            assert backup_probe.supported and backup_probe.backup_ok and backup_probe.restore_ok, backup_probe.notes
        finally:
            admin_claire.close()
            alice_claire.close()
            alice_idp_browser.close()
            owner_idp_browser.close()
    finally:
        _stop_claire_server(claire_proc)
        driver.stop()
