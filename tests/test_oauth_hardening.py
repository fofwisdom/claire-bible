"""OAuth hardening of the security review of 2026-12-14 (items RATE-3, AUTH-2, AUTH-5, AUTH-6).

- RATE-3: the limits of ``POST /oauth/register`` (redirect address length, body size, daily cap) and the sweep of registered clients without a grant.
- AUTH-2: a grant with write access needs a recent sign-in (the consent page and the device page send the browser to ``/login`` and back), a password change ends the OAuth access of the account, and a token of the Mastodon-compatible client API has an end time.
- AUTH-5: the consent page warns about a client that registered itself, and the device page tells the person to approve only a code that they started.
- AUTH-6: a second use of an authorization code revokes the tokens of the first use; in production the OAuth transaction cookie has only the ``__Host-`` name.
"""

from __future__ import annotations

import base64
import hashlib
import json
import time
from dataclasses import dataclass
from http.cookies import SimpleCookie
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import pytest
from starlette.testclient import TestClient

from claire.api import server  # noqa: I001 - first: `claire.api.oauth` alone has a circular import through `accounts_routes`
from claire.api import oauth, oauth_cimd, security
from claire.store import accounts as accounts_store
from claire.store import auth_db
from claire.store import db as dbm

PUBLIC_URL = "http://127.0.0.1:8765"
USERNAME = "oauth_owner"
PASSWORD = "correct-horse-battery-77"
REGISTERED_REDIRECT = "http://127.0.0.1/callback"
REDIRECT = "http://127.0.0.1:9911/callback"
VERIFIER = "track-f-verifier-0123456789-abcdefghijklmnopqrstuv"
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode("ascii")).digest()).decode("ascii").rstrip("=")
STALE = 3600.0


@dataclass
class _Settings:
    db_file: Path
    data_dir: Path
    environment: str = "development"
    public_url: str = PUBLIC_URL
    cors_allowed_origins: str = ""
    telegram_bot_token: str = ""
    telegram_owner_chat_id: int = 0
    allowed_user_ids: tuple[int, ...] = ()


@pytest.fixture(autouse=True)
def _reset_oauth_rate_windows() -> None:
    with oauth._RATE_LOCK:
        oauth._PUBLIC_ENDPOINT_WINDOWS.clear()


@pytest.fixture
def settings(tmp_path: Path) -> _Settings:
    return _Settings(db_file=tmp_path / "claire.db", data_dir=tmp_path)


@pytest.fixture
def client(settings: _Settings):
    app = server.create_app(cast(Any, settings), SimpleNamespace(provider=SimpleNamespace(name="stub")))
    with TestClient(app, base_url=PUBLIC_URL) as tc:
        yield tc


def _request(tc: TestClient, method: str, path: str, *, cookies: dict[str, str] | None = None, **kwargs: Any):
    headers = dict(kwargs.pop("headers", {}) or {})
    if cookies:
        headers["Cookie"] = "; ".join(f"{name}={value}" for name, value in cookies.items())
    if method not in {"GET", "HEAD"}:
        headers.setdefault("Origin", PUBLIC_URL)
    tc.cookies.clear()
    response = tc.request(method, path, headers=headers, follow_redirects=False, **kwargs)
    tc.cookies.clear()
    return response


def _set_cookie(response, name: str) -> str | None:
    for raw in response.headers.get_list("set-cookie"):
        cookie = SimpleCookie()
        cookie.load(raw)
        morsel = cookie.get(name)
        if morsel is not None and morsel.value:
            return morsel.value
    return None


def _activate_owner(settings: _Settings) -> None:
    conn = dbm.connect_existing(settings.db_file)
    auth = auth_db.connect_auth_db(auth_db.auth_db_path(settings.data_dir))
    try:
        accounts_store.AccountStore(conn).complete_setup(1, username=USERNAME, display_name="Owner")
        auth_db.set_password(auth, 1, PASSWORD, username=USERNAME)
    finally:
        auth.close()
        conn.close()


def _session(settings: _Settings, *, authenticated_ago: float = 0.0, account_id: int = 1) -> str:
    conn = dbm.connect_existing(settings.db_file)
    try:
        return accounts_store.create_account_session(conn, account_id=account_id, scope="owner", now=time.time() - authenticated_ago)
    finally:
        conn.close()


def _register(tc: TestClient, **extra: Any) -> str:
    response = _request(tc, "POST", "/oauth/register", json={"client_name": "Track F client", "redirect_uris": [REGISTERED_REDIRECT], "token_endpoint_auth_method": "none", **extra})
    assert response.status_code == 201, response.text
    return str(response.json()["client_id"])


def _authorize_query(client_id: str, scope: str) -> str:
    return "/oauth/authorize?" + urlencode({"response_type": "code", "client_id": client_id, "redirect_uri": REDIRECT, "code_challenge": CHALLENGE, "code_challenge_method": "S256", "scope": scope, "state": "s1"})


def _tx_from_login_location(location: str) -> str:
    parts = urlsplit(location)
    assert parts.path == "/login"
    query = parse_qs(parts.query)
    assert query["notice"] == ["reauth_required"]
    return query["tx"][0]


# --- RATE-3: registration limits and the sweep ---------------------------------------------------


def test_registration_refuses_a_long_redirect_uri_and_a_large_body(client) -> None:
    long_uri = "https://client.example/" + "a" * oauth_cimd.MAX_REDIRECT_URI_LENGTH
    refused = _request(client, "POST", "/oauth/register", json={"client_name": "Long", "redirect_uris": [long_uri]})
    assert refused.status_code == 400 and refused.json()["error"] == "invalid_redirect_uri"
    at_limit = "https://client.example/" + "a" * (oauth_cimd.MAX_REDIRECT_URI_LENGTH - len("https://client.example/"))
    assert _request(client, "POST", "/oauth/register", json={"client_name": "At limit", "redirect_uris": [at_limit]}).status_code == 201

    body = json.dumps({"client_name": "Big", "redirect_uris": [REGISTERED_REDIRECT], "padding": "x" * oauth.DCR_MAX_BODY_BYTES}).encode("utf-8")
    too_large = _request(client, "POST", "/oauth/register", content=body, headers={"Content-Type": "application/json"})
    assert too_large.status_code == 413 and too_large.json()["error"] == "invalid_client_metadata"


def test_registration_stops_at_the_daily_cap(client, settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(oauth, "DCR_DAILY_REGISTRATION_CAP", 2)
    _register(client)
    _register(client)
    refused = _request(client, "POST", "/oauth/register", json={"client_name": "Third", "redirect_uris": [REGISTERED_REDIRECT]})
    assert refused.status_code == 429 and refused.json()["error"] == "invalid_client_metadata"
    conn = dbm.connect_existing(settings.db_file)
    try:
        # A registration older than 24 hours does not count.
        conn.execute("UPDATE oauth_clients SET created_at = created_at - 90000")
        conn.commit()
    finally:
        conn.close()
    assert _request(client, "POST", "/oauth/register", json={"client_name": "Next day", "redirect_uris": [REGISTERED_REDIRECT]}).status_code == 201


def test_sweep_deletes_only_old_registered_clients_without_a_grant(tmp_path: Path) -> None:
    conn = dbm.connect(tmp_path / "claire.db")
    dbm.init_db(conn)
    try:
        now = time.time()
        old = now - dbm.OAUTH_UNUSED_CLIENT_TTL - 60
        unused = dbm.register_oauth_client(conn, "Unused", [REGISTERED_REDIRECT])["client_id"]
        granted = dbm.register_oauth_client(conn, "Granted", [REGISTERED_REDIRECT])["client_id"]
        open_tx = dbm.register_oauth_client(conn, "Open transaction", [REGISTERED_REDIRECT])["client_id"]
        ended_tx = dbm.register_oauth_client(conn, "Ended transaction", [REGISTERED_REDIRECT])["client_id"]
        recent = dbm.register_oauth_client(conn, "Recent", [REGISTERED_REDIRECT])["client_id"]
        application = dbm.register_oauth_application(conn, "Mastodon app", ["https://app.example/cb"], scopes="read", website=None)["client_id"]
        granted_app = dbm.register_oauth_application(conn, "Granted app", ["https://app.example/cb"], scopes="read", website=None)["client_id"]
        conn.execute("UPDATE oauth_clients SET created_at=? WHERE client_id<>?", (old, recent))
        dbm.create_oauth_token(conn, granted, account_id=1)
        dbm.create_oauth_application_token(conn, granted_app, "read", client_name="Granted app", resource=f"{PUBLIC_URL}/api/mastodon", account_id=1, token_family_id="fam-granted-app")
        dbm.revoke_account_oauth_grants(conn, 1)
        dbm.create_oauth_pending_request(conn, client_id=open_tx, redirect_uri=REDIRECT, code_challenge=CHALLENGE)
        dbm.create_oauth_pending_request(conn, client_id=ended_tx, redirect_uri=REDIRECT, code_challenge=CHALLENGE, ttl=-1.0)
        conn.commit()

        assert dbm.count_recent_oauth_client_registrations(conn, since=now - 86400.0, api="mcp") == 1
        assert dbm.count_recent_oauth_client_registrations(conn, since=now - 86400.0, api="mastodon") == 0
        assert dbm.prune_unused_oauth_clients(conn, api="mcp") == 2
        left = {r[0] for r in conn.execute("SELECT client_id FROM oauth_clients")}
        assert left == {granted, open_tx, recent, application, granted_app}
        assert unused not in left and ended_tx not in left
        assert conn.execute("SELECT COUNT(*) FROM oauth_pending_requests WHERE client_id=?", (ended_tx,)).fetchone()[0] == 0
        assert dbm.prune_unused_oauth_clients(conn, api="mcp") == 0
        assert dbm.prune_unused_oauth_clients(conn) == 1
        assert {r[0] for r in conn.execute("SELECT client_id FROM oauth_clients")} == {granted, open_tx, recent, granted_app}
    finally:
        conn.close()


# --- AUTH-2: step-up for an approval with write access (end-to-end through the sign-in page) ------


def test_e2e_write_approval_with_an_old_sign_in_goes_through_the_sign_in_page_and_back(client, settings) -> None:
    _activate_owner(settings)
    client_id = _register(client)
    stale = _session(settings, authenticated_ago=STALE)

    # A read-only request needs no new sign-in.
    readonly = _request(client, "GET", _authorize_query(client_id, "readonly"), cookies={"claire_session": stale})
    assert readonly.status_code == 200 and 'name="action" value="approve"' in readonly.text

    # A write request sends the browser to the sign-in page with a transaction.
    first = _request(client, "GET", _authorize_query(client_id, "readonly write"), cookies={"claire_session": stale})
    assert first.status_code == 303
    tx = _tx_from_login_location(first.headers["location"])
    assert _set_cookie(first, "claire_oauth_tx") == tx

    login_page = _request(client, "GET", first.headers["location"], cookies={"claire_session": stale, "claire_oauth_tx": tx})
    assert login_page.status_code == 200 and 'data-login-notice="reauth_required"' in login_page.text

    signed_in = _request(client, "POST", "/login", cookies={"claire_session": stale, "claire_oauth_tx": tx}, data={"username": USERNAME, "password": PASSWORD, "tx": tx})
    assert signed_in.status_code == 303 and signed_in.headers["location"] == f"/oauth/authorize?tx={quote(tx, safe='')}"
    fresh = _set_cookie(signed_in, "claire_session")
    assert fresh and fresh != stale

    consent = _request(client, "GET", signed_in.headers["location"], cookies={"claire_session": fresh, "claire_oauth_tx": tx})
    assert consent.status_code == 200
    # AUTH-5: the client registered itself, so the page warns.
    assert "data-oauth-unverified-client" in consent.text and 'name="grant_write"' in consent.text

    approved = _request(client, "POST", "/oauth/authorize", cookies={"claire_session": fresh, "claire_oauth_tx": tx}, data={"tx": tx, "action": "approve", "write_choice": "1", "grant_write": "1"})
    assert approved.status_code == 302, approved.text
    code = parse_qs(urlsplit(approved.headers["location"]).query)["code"][0]

    token_form = {"grant_type": "authorization_code", "code": code, "client_id": client_id, "redirect_uri": REDIRECT, "code_verifier": VERIFIER}
    issued = _request(client, "POST", "/oauth/token", data=token_form)
    assert issued.status_code == 200 and issued.json()["scope"] == "readonly write"
    access = issued.json()["access_token"]
    conn = dbm.connect_existing(settings.db_file)
    try:
        assert accounts_store.validate_oauth_binding(conn, access) is not None
    finally:
        conn.close()

    # AUTH-6: the second use of the code fails and revokes the tokens of the first use.
    reused = _request(client, "POST", "/oauth/token", data=token_form)
    assert reused.status_code == 400 and reused.json()["error"] == "invalid_grant"
    conn = dbm.connect_existing(settings.db_file)
    try:
        assert accounts_store.validate_oauth_binding(conn, access) is None
        assert dbm.refresh_oauth_token(conn, issued.json()["refresh_token"], client_id) is None
    finally:
        conn.close()


def test_write_approval_post_with_an_old_sign_in_is_sent_to_the_sign_in_page(client, settings) -> None:
    _activate_owner(settings)
    client_id = _register(client)
    stale = _session(settings, authenticated_ago=STALE)
    form = {"client_id": client_id, "redirect_uri": REDIRECT, "resource": f"{PUBLIC_URL}/mcp", "state": "s1", "code_challenge": CHALLENGE, "code_challenge_method": "S256", "scope": "readonly write", "action": "approve", "write_choice": "1", "grant_write": "1"}
    response = _request(client, "POST", "/oauth/authorize", cookies={"claire_session": stale}, data=form)
    assert response.status_code == 303
    tx = _tx_from_login_location(response.headers["location"])
    conn = dbm.connect_existing(settings.db_file)
    try:
        pending = dbm.get_oauth_pending_request(conn, tx)
        assert pending is not None and pending["scope"] == "readonly write"
        assert conn.execute("SELECT COUNT(*) FROM oauth_codes").fetchone()[0] == 0
    finally:
        conn.close()

    # With the write box cleared the grant is read-only: no new sign-in is necessary.
    readonly_form = {key: value for key, value in form.items() if key != "grant_write"}
    narrowed = _request(client, "POST", "/oauth/authorize", cookies={"claire_session": stale}, data=readonly_form)
    assert narrowed.status_code == 302 and "code=" in narrowed.headers["location"]


def test_device_approval_with_write_scope_needs_a_recent_sign_in(client, settings) -> None:
    _activate_owner(settings)
    client_id = _register(client)
    started = _request(client, "POST", "/oauth/device_authorization", data={"client_id": client_id, "scope": "readonly write"})
    assert started.status_code == 200, started.text
    user_code = started.json()["user_code"]

    stale = _session(settings, authenticated_ago=STALE)
    sent = _request(client, "GET", f"/device?user_code={quote(user_code)}", cookies={"claire_session": stale})
    assert sent.status_code == 303
    location = urlsplit(sent.headers["location"])
    assert location.path == "/login" and parse_qs(location.query)["next"] == [f"/device?user_code={user_code}"] and parse_qs(location.query)["notice"] == ["reauth_required"]
    approve = _request(client, "POST", "/device", cookies={"claire_session": stale}, data={"user_code": user_code, "action": "approve"})
    assert approve.status_code == 303
    conn = dbm.connect_existing(settings.db_file)
    try:
        record = dbm.get_oauth_device_code_by_user_code(conn, user_code)
        assert record is not None and record["status"] == "pending"
    finally:
        conn.close()

    fresh = _session(settings)
    page = _request(client, "GET", f"/device?user_code={quote(user_code)}", cookies={"claire_session": fresh})
    assert page.status_code == 200
    # AUTH-5: the notice against a code that someone else sent, and the warning for a client that registered itself.
    assert "data-device-own-code" in page.text and "data-oauth-unverified-client" in page.text
    assert "data-device-own-code" in _request(client, "GET", "/device", cookies={"claire_session": fresh}).text
    done = _request(client, "POST", "/device", cookies={"claire_session": fresh}, data={"user_code": user_code, "action": "approve"})
    assert done.status_code == 200


# --- AUTH-2: the end of the OAuth access at a password change, and the end time of a token of the Mastodon-compatible client API


def test_end_account_oauth_access_revokes_tokens_and_deletes_open_codes(tmp_path: Path) -> None:
    conn = dbm.connect(tmp_path / "claire.db")
    dbm.init_db(conn)
    try:
        now = time.time()
        conn.execute("INSERT INTO accounts (id, public_id, username, role, status, created_at, updated_at) VALUES (2, ?, 'other_one', 'member', 'active', ?, ?)", ((1 << 57) + 2, now, now))
        conn.commit()
        mine, _refresh = dbm.create_oauth_token(conn, "cb_dcr_a", scope="write", account_id=1)
        app_token = dbm.create_oauth_application_token(conn, "cb_app_a", "read", client_name="App", resource=f"{PUBLIC_URL}/api/mastodon", account_id=1, token_family_id="fam-app")
        other, _ = dbm.create_oauth_token(conn, "cb_dcr_b", scope="readonly", account_id=2)
        dbm.create_oauth_code(conn, client_id="cb_dcr_a", redirect_uri=REDIRECT, code_challenge=CHALLENGE, account_id=1)
        device = dbm.create_oauth_device_code(conn, client_id="cb_dcr_a", scope="write")
        dbm.approve_oauth_device_code(conn, device["user_code"], 1)
        tx = dbm.create_oauth_pending_request(conn, client_id="cb_dcr_a", redirect_uri=REDIRECT, code_challenge=CHALLENGE, account_id=1)

        assert dbm.end_account_oauth_access(conn, 1) == 2
        assert accounts_store.validate_oauth_binding(conn, mine) is None
        assert dbm.read_oauth_access_token(conn, app_token, resource=f"{PUBLIC_URL}/api/mastodon") is None
        assert accounts_store.validate_oauth_binding(conn, other) is not None
        assert conn.execute("SELECT COUNT(*) FROM oauth_codes WHERE account_id=1").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM oauth_device_codes WHERE account_id=1").fetchone()[0] == 0
        assert dbm.get_oauth_pending_request(conn, tx) is None
    finally:
        conn.close()


def test_password_change_ends_the_oauth_access_of_the_account(client, settings) -> None:
    _activate_owner(settings)
    current = _session(settings)
    conn = dbm.connect_existing(settings.db_file)
    try:
        access, _refresh = dbm.create_oauth_token(conn, "cb_dcr_x", scope="write", account_id=1)
    finally:
        conn.close()
    changed = _request(client, "POST", "/api/me/password", cookies={"claire_session": current}, json={"current_password": PASSWORD, "new_password": "another-good-passphrase-9"})
    assert changed.status_code == 200 and changed.json()["oauth_tokens_revoked"] == 1
    conn = dbm.connect_existing(settings.db_file)
    try:
        assert accounts_store.validate_oauth_binding(conn, access) is None
    finally:
        conn.close()
    auth = auth_db.connect_auth_db(auth_db.auth_db_path(settings.data_dir))
    try:
        entry = next(e for e in auth_db.list_admin_audit(auth) if e["action"] == "account.password_change")
    finally:
        auth.close()
    assert entry["detail"]["oauth_tokens_revoked"] == 1


def test_a_token_of_the_mastodon_compatible_api_has_an_end_time(tmp_path: Path) -> None:
    conn = dbm.connect(tmp_path / "claire.db")
    dbm.init_db(conn)
    try:
        resource = f"{PUBLIC_URL}/api/mastodon"
        before = time.time()
        token = dbm.create_oauth_application_token(conn, "cb_app_x", "read", client_name="App", resource=resource, account_id=1, token_family_id="fam-x")
        row = conn.execute("SELECT expires_at, refresh_token, token_family_id FROM oauth_tokens WHERE token=?", (dbm.hash_oauth_secret(token),)).fetchone()
        assert before + dbm.OAUTH_APPLICATION_TOKEN_TTL <= row["expires_at"] <= time.time() + dbm.OAUTH_APPLICATION_TOKEN_TTL
        assert row["expires_at"] < dbm.OAUTH_NO_EXPIRY and row["refresh_token"] is None and row["token_family_id"] == "fam-x"
        assert dbm.read_oauth_access_token(conn, token, resource=resource) is not None
        conn.execute("UPDATE oauth_tokens SET expires_at=? WHERE token=?", (time.time() - 1, dbm.hash_oauth_secret(token)))
        conn.commit()
        assert dbm.read_oauth_access_token(conn, token, resource=resource) is None
    finally:
        conn.close()


# --- AUTH-6: the transaction cookie in production ------------------------------------------------


def test_production_reads_only_the_host_prefixed_transaction_cookie() -> None:
    legacy = {"type": "http", "headers": [(b"cookie", f"{security.LEGACY_OAUTH_TX_COOKIE_NAME}=tx-legacy".encode("latin-1"))]}
    host = {"type": "http", "headers": [(b"cookie", f"{security.OAUTH_TX_COOKIE_NAME}=tx-host".encode("latin-1"))]}
    assert security.read_oauth_tx_cookie(legacy, secure_cookie=True) is None
    assert security.read_oauth_tx_cookie(legacy, secure_cookie=False) == "tx-legacy"
    assert security.read_oauth_tx_cookie(host, secure_cookie=True) == "tx-host"
    assert security.read_oauth_tx_cookie(host, secure_cookie=False) == "tx-host"


def test_concurrent_authorization_code_reuse_never_leaves_unrevoked_tokens(client, settings) -> None:
    import threading

    _activate_owner(settings)
    client_id = _register(client)
    fresh = _session(settings)
    approved = _request(client, "POST", "/oauth/authorize", cookies={"claire_session": fresh}, data={"client_id": client_id, "redirect_uri": REDIRECT, "resource": f"{PUBLIC_URL}/mcp", "state": "s1", "code_challenge": CHALLENGE, "code_challenge_method": "S256", "scope": "readonly", "action": "approve"})
    assert approved.status_code == 302
    code = parse_qs(urlsplit(approved.headers["location"]).query)["code"][0]

    barrier = threading.Barrier(2)
    results: list[tuple[int, dict[str, Any]]] = []
    lock = threading.Lock()

    def _exchange() -> None:
        worker_app = server.create_app(cast(Any, settings), SimpleNamespace(provider=SimpleNamespace(name="stub")))
        with TestClient(worker_app, base_url=PUBLIC_URL) as tc:
            barrier.wait()
            resp = tc.post("/oauth/token", data={"grant_type": "authorization_code", "code": code, "client_id": client_id, "redirect_uri": REDIRECT, "code_verifier": VERIFIER})
            with lock:
                results.append((resp.status_code, resp.json()))

    threads = [threading.Thread(target=_exchange) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    statuses = sorted(status for status, _ in results)
    assert statuses == [200, 400], results
    conn = dbm.connect_existing(settings.db_file)
    try:
        issued_token = next(payload["access_token"] for status, payload in results if status == 200)
        assert accounts_store.validate_oauth_binding(conn, issued_token) is None
        unrevoked = conn.execute("SELECT COUNT(*) FROM oauth_tokens WHERE revoked_at IS NULL").fetchone()[0]
        assert unrevoked == 0
    finally:
        conn.close()


def test_cli_reset_password_ends_all_oauth_access_and_open_codes(settings, monkeypatch: pytest.MonkeyPatch) -> None:
    from claire import cli as claire_cli

    init_conn = dbm.connect(settings.db_file)
    dbm.init_db(init_conn)
    init_conn.close()
    _activate_owner(settings)
    conn = dbm.connect_existing(settings.db_file)
    try:
        access, _refresh = dbm.create_oauth_token(conn, "cb_dcr_cli", scope="write", account_id=1)
        dbm.create_oauth_code(conn, client_id="cb_dcr_cli", redirect_uri=REDIRECT, code_challenge=CHALLENGE, account_id=1)
        device = dbm.create_oauth_device_code(conn, client_id="cb_dcr_cli", scope="write")
        dbm.approve_oauth_device_code(conn, device["user_code"], 1)
        tx = dbm.create_oauth_pending_request(conn, client_id="cb_dcr_cli", redirect_uri=REDIRECT, code_challenge=CHALLENGE, account_id=1)
    finally:
        conn.close()

    monkeypatch.setattr(claire_cli, "get_settings", lambda: settings)
    assert claire_cli.main(["reset-password", "--username", USERNAME, "--generate", "--json"]) == 0
    conn = dbm.connect_existing(settings.db_file)
    try:
        assert accounts_store.validate_oauth_binding(conn, access) is None
        assert conn.execute("SELECT COUNT(*) FROM oauth_codes WHERE account_id=1").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM oauth_device_codes WHERE account_id=1").fetchone()[0] == 0
        assert dbm.get_oauth_pending_request(conn, tx) is None
    finally:
        conn.close()


# --- Cross-browser OAuth login transaction handoff -----------------------------------------------


_DIRECT_NAV_HEADERS = {"Sec-Fetch-Site": "none", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}


def _tx_from_location(location: str) -> str:
    parts = urlsplit(location)
    assert parts.path == "/login"
    return parse_qs(parts.query)["tx"][0]


def test_cross_browser_unauthenticated_to_logged_in_fresh_browser_completes_oauth(client, settings) -> None:
    _activate_owner(settings)
    client_id = _register(client)
    fresh = _session(settings)

    # Browser A (unauthenticated) opens /oauth/authorize and receives /login?tx=... + cookie in Browser A only.
    browser_a = _request(client, "GET", _authorize_query(client_id, "readonly write"))
    assert browser_a.status_code == 303
    login_loc = browser_a.headers["location"]
    tx = _tx_from_location(login_loc)
    assert _set_cookie(browser_a, "claire_oauth_tx") == tx

    # Browser B (logged in with fresh session, no oauth_tx cookie) pastes the /login?tx=... URL.
    browser_b_login = _request(client, "GET", login_loc, cookies={"claire_session": fresh}, headers=_DIRECT_NAV_HEADERS)
    assert browser_b_login.status_code == 303
    assert browser_b_login.headers["location"] == f"/oauth/authorize?tx={quote(tx, safe='')}"
    assert _set_cookie(browser_b_login, "claire_oauth_tx") == tx

    # Browser B follows the redirect to the consent page and approves.
    consent = _request(client, "GET", browser_b_login.headers["location"], cookies={"claire_session": fresh, "claire_oauth_tx": tx})
    assert consent.status_code == 200 and USERNAME in consent.text and 'name="grant_write"' in consent.text
    approved = _request(client, "POST", "/oauth/authorize", cookies={"claire_session": fresh, "claire_oauth_tx": tx}, data={"tx": tx, "action": "approve", "write_choice": "1", "grant_write": "1"})
    assert approved.status_code == 302
    code = parse_qs(urlsplit(approved.headers["location"]).query)["code"][0]

    issued = _request(client, "POST", "/oauth/token", data={"grant_type": "authorization_code", "code": code, "client_id": client_id, "redirect_uri": REDIRECT, "code_verifier": VERIFIER})
    assert issued.status_code == 200 and issued.json()["scope"] == "readonly write"

    # Browser A cannot reuse the consumed transaction.
    reused = _request(client, "GET", login_loc, cookies={"claire_oauth_tx": tx})
    assert reused.status_code == 400 and _set_cookie(reused, "claire_oauth_tx") is None


def test_cross_browser_stale_reauth_url_copied_to_fresh_browser_goes_straight_to_consent(client, settings) -> None:
    _activate_owner(settings)
    client_id = _register(client)
    stale_a = _session(settings, authenticated_ago=STALE)
    fresh_b = _session(settings)

    # Browser A has a stale session and receives /login?tx=...&notice=reauth_required.
    browser_a = _request(client, "GET", _authorize_query(client_id, "readonly write"), cookies={"claire_session": stale_a})
    assert browser_a.status_code == 303
    login_loc = browser_a.headers["location"]
    tx = _tx_from_login_location(login_loc)

    # Browser B has a fresh session (and even an abandoned prior oauth_tx cookie) and pastes the URL.
    browser_b = _request(client, "GET", login_loc, cookies={"claire_session": fresh_b, "claire_oauth_tx": "abandoned-old-tx"}, headers=_DIRECT_NAV_HEADERS)
    assert browser_b.status_code == 303
    assert browser_b.headers["location"] == f"/oauth/authorize?tx={quote(tx, safe='')}"
    assert _set_cookie(browser_b, "claire_oauth_tx") == tx

    consent = _request(client, "GET", browser_b.headers["location"], cookies={"claire_session": fresh_b, "claire_oauth_tx": tx})
    assert consent.status_code == 200 and 'name="action" value="approve"' in consent.text


def test_cross_browser_copied_to_stale_browser_routes_by_scope_and_enforces_step_up(client, settings) -> None:
    _activate_owner(settings)
    client_id = _register(client)
    stale_b = _session(settings, authenticated_ago=STALE)

    # Readonly tx copied from unauthenticated Browser A to stale Browser B needs no step-up.
    ro_a = _request(client, "GET", _authorize_query(client_id, "readonly"))
    assert ro_a.status_code == 303
    tx_ro = _tx_from_location(ro_a.headers["location"])
    ro_b = _request(client, "GET", ro_a.headers["location"], cookies={"claire_session": stale_b}, headers=_DIRECT_NAV_HEADERS)
    assert ro_b.status_code == 303 and ro_b.headers["location"] == f"/oauth/authorize?tx={quote(tx_ro, safe='')}"
    assert _set_cookie(ro_b, "claire_oauth_tx") == tx_ro

    # Write tx (no notice=reauth_required in URL) copied from unauthenticated Browser A to stale Browser B enforces step-up.
    w_a = _request(client, "GET", _authorize_query(client_id, "readonly write"))
    assert w_a.status_code == 303 and "reauth_required" not in w_a.headers["location"]
    tx_w = _tx_from_location(w_a.headers["location"])
    w_b = _request(client, "GET", w_a.headers["location"], cookies={"claire_session": stale_b}, headers=_DIRECT_NAV_HEADERS)
    assert w_b.status_code == 200
    assert _set_cookie(w_b, "claire_oauth_tx") == tx_w
    assert 'data-login-notice="reauth_required"' in w_b.text
    assert '<input type="hidden" name="notice" value="reauth_required">' in w_b.text

    # Re-authenticating in Browser B refreshes the session and returns to consent.
    reauthed = _request(client, "POST", "/login", cookies={"claire_session": stale_b, "claire_oauth_tx": tx_w}, data={"username": USERNAME, "password": PASSWORD, "tx": tx_w, "notice": "reauth_required"})
    assert reauthed.status_code == 303 and reauthed.headers["location"] == f"/oauth/authorize?tx={quote(tx_w, safe='')}"
    fresh_b = _set_cookie(reauthed, "claire_session")
    assert fresh_b and fresh_b != stale_b
    consent = _request(client, "GET", reauthed.headers["location"], cookies={"claire_session": fresh_b, "claire_oauth_tx": tx_w})
    assert consent.status_code == 200 and 'name="action" value="approve"' in consent.text


def test_cross_browser_reauth_url_copied_to_unauthenticated_browser_renders_normal_login(client, settings) -> None:
    _activate_owner(settings)
    client_id = _register(client)
    stale_a = _session(settings, authenticated_ago=STALE)

    browser_a = _request(client, "GET", _authorize_query(client_id, "readonly write"), cookies={"claire_session": stale_a})
    assert browser_a.status_code == 303
    login_loc = browser_a.headers["location"]
    tx = _tx_from_login_location(login_loc)

    # Browser B has no session at all: adopts cookie and renders normal login without stale reauth notice.
    browser_b = _request(client, "GET", login_loc, headers=_DIRECT_NAV_HEADERS)
    assert browser_b.status_code == 200
    assert _set_cookie(browser_b, "claire_oauth_tx") == tx
    assert 'data-login-notice="reauth_required"' not in browser_b.text
    assert 'name="notice" value="reauth_required"' not in browser_b.text

    signed_in = _request(client, "POST", "/login", cookies={"claire_oauth_tx": tx}, data={"username": USERNAME, "password": PASSWORD, "tx": tx})
    assert signed_in.status_code == 303 and signed_in.headers["location"] == f"/oauth/authorize?tx={quote(tx, safe='')}"
    fresh_b = _set_cookie(signed_in, "claire_session")
    assert fresh_b
    approved = _request(client, "POST", "/oauth/authorize", cookies={"claire_session": fresh_b, "claire_oauth_tx": tx}, data={"tx": tx, "action": "approve", "write_choice": "1", "grant_write": "1"})
    assert approved.status_code == 302 and "code=" in approved.headers["location"]


def test_cross_browser_adoption_security_guards_and_bound_tx_isolation(client, settings) -> None:
    _activate_owner(settings)
    conn = dbm.connect_existing(settings.db_file)
    try:
        now = time.time()
        conn.execute("INSERT INTO accounts (id, public_id, username, role, status, created_at, updated_at) VALUES (2, ?, 'second_user', 'member', 'active', ?, ?)", ((1 << 57) + 2, now, now))
        conn.commit()
    finally:
        conn.close()

    client_id = _register(client)
    fresh_1 = _session(settings, account_id=1)
    fresh_2 = _session(settings, account_id=2)

    started = _request(client, "GET", _authorize_query(client_id, "readonly write"))
    assert started.status_code == 303
    login_loc = started.headers["location"]
    tx = _tx_from_location(login_loc)

    # Reject HEAD, cross-site, same-site (subdomain), non-navigate, non-document, and cross-origin Referer without setting cookie.
    assert _request(client, "HEAD", login_loc, cookies={"claire_session": fresh_1}).status_code == 400
    for bad_headers in (
        {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"},
        {"Sec-Fetch-Site": "same-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"},
        {"Sec-Fetch-Site": "none", "Sec-Fetch-Mode": "no-cors", "Sec-Fetch-Dest": "image"},
        {"Sec-Fetch-Site": "none", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "iframe"},
        {"Referer": "https://evil.example/phish"},
    ):
        refused = _request(client, "GET", login_loc, cookies={"claire_session": fresh_1}, headers=bad_headers)
        assert refused.status_code == 400, bad_headers
        assert _set_cookie(refused, "claire_oauth_tx") is None, bad_headers

    # Unknown/expired tx is rejected with no cookie.
    unknown = _request(client, "GET", "/login?tx=nonexistent-tx-token", cookies={"claire_session": fresh_1}, headers=_DIRECT_NAV_HEADERS)
    assert unknown.status_code == 400 and _set_cookie(unknown, "claire_oauth_tx") is None

    # Direct POST /login, GET /oauth/authorize?tx=..., and POST /oauth/authorize without cookie remain rejected.
    assert _request(client, "POST", "/login", data={"username": USERNAME, "password": PASSWORD, "tx": tx}).status_code == 403
    assert _request(client, "GET", f"/oauth/authorize?tx={quote(tx, safe='')}", cookies={"claire_session": fresh_1}).status_code == 400
    assert _request(client, "POST", "/oauth/authorize", cookies={"claire_session": fresh_1}, data={"tx": tx, "action": "approve"}).status_code == 400

    # Once Account 1 signs in and binds tx, Browser B (Account 2) cannot adopt, rebind, or consume it.
    signed_in = _request(client, "POST", "/login", cookies={"claire_oauth_tx": tx}, data={"username": USERNAME, "password": PASSWORD, "tx": tx})
    assert signed_in.status_code == 303
    hijack = _request(client, "GET", login_loc, cookies={"claire_session": fresh_2}, headers=_DIRECT_NAV_HEADERS)
    assert hijack.status_code == 400 and _set_cookie(hijack, "claire_oauth_tx") is None
    conn = dbm.connect_existing(settings.db_file)
    try:
        assert dbm.bind_oauth_pending_request_account(conn, tx, 2) is False
        assert dbm.consume_oauth_pending_request(conn, tx, account_id=2) is None
        pending = dbm.get_oauth_pending_request(conn, tx)
        assert pending is not None and int(pending["account_id"]) == 1
    finally:
        conn.close()


def test_url_origin_normalization_and_device_next_cross_browser_routing(client, settings) -> None:
    from claire.api.accounts_routes import login as login_routes

    # Default ports stripped, userinfo rejected, IPv6 bracketed.
    assert login_routes._url_origin("https://claire.bible:443/login") == "https://claire.bible"
    assert login_routes._url_origin("http://127.0.0.1:80/login") == "http://127.0.0.1"
    assert login_routes._url_origin("http://[::1]:8765/login") == "http://[::1]:8765"
    assert login_routes._url_origin("http://[::1]:80/login") == "http://[::1]"
    assert login_routes._url_origin("https://user:pass@claire.bible/login") is None
    assert login_routes._url_origin("javascript:alert(1)") is None

    _activate_owner(settings)
    client_id = _register(client)
    started = _request(client, "POST", "/oauth/device_authorization", data={"client_id": client_id, "scope": "readonly write"})
    assert started.status_code == 200
    user_code = started.json()["user_code"]
    target = f"/device?user_code={user_code}"
    next_url = f"/login?next={quote(target, safe='')}"

    fresh = _session(settings)
    stale = _session(settings, authenticated_ago=STALE)

    # Logged-in fresh browser visiting /login?next=/device?user_code=... (without notice) redirects directly to /device.
    fresh_resp = _request(client, "GET", next_url, cookies={"claire_session": fresh})
    assert fresh_resp.status_code == 303 and fresh_resp.headers["location"] == target

    # Logged-in stale browser visiting /login?next=/device?user_code=... for a write device code requires step-up.
    stale_resp = _request(client, "GET", next_url, cookies={"claire_session": stale})
    assert stale_resp.status_code == 200
    assert 'data-login-notice="reauth_required"' in stale_resp.text
    assert '<input type="hidden" name="notice" value="reauth_required">' in stale_resp.text

    # Unauthenticated browser visiting /login?next=/device?user_code=...&notice=reauth_required strips reauth_required.
    unauth_resp = _request(client, "GET", f"{next_url}&notice=reauth_required")
    assert unauth_resp.status_code == 200
    assert 'data-login-notice="reauth_required"' not in unauth_resp.text
    assert 'name="notice" value="reauth_required"' not in unauth_resp.text
