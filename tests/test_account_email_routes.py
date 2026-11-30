"""Route and module-interface tests for account email management, admin email cutover status, and OIDC signup email capture."""

from __future__ import annotations

import importlib
import json
import re
import sqlite3
import sys
import time
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.testclient import TestClient

from claire.api import server
from claire.api.accounts_routes import idp as idp_routes
from claire.api.accounts_routes.common import build_context
from claire.api.principal import STEP_UP_WINDOW_SECONDS
from claire.api.security import WebRuntimeConfig
from claire.core.config import Settings
from claire.store import accounts as accounts_store
from claire.store import auth_db
from claire.store import db as dbm
from claire.store.secrets import reset_secret_service
from tests.auth_helpers import issue_oauth_token, issue_session_token

PUBLIC_URL = "http://127.0.0.1:8765"
ORIGIN = PUBLIC_URL
PASSWORD = "correct-horse-battery"


class _Client:
    def __init__(self, client: TestClient) -> None:
        self.client = client

    def request(self, method: str, path: str, *, session: str | None = None, bearer: str | None = None, same_origin: bool = True, **kwargs: Any):
        headers = dict(kwargs.pop("headers", {}) or {})
        if session is not None:
            headers["Cookie"] = f"claire_session={session}"
        if bearer is not None:
            headers["Authorization"] = f"Bearer {bearer}"
        if method not in {"GET", "HEAD"} and same_origin:
            headers.setdefault("Origin", ORIGIN)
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
def email_contracts(monkeypatch: pytest.MonkeyPatch):
    """Use real auth_db v9 and rauthy_ops when merged; provide exact-contract shims when running pre-merge."""
    if not hasattr(auth_db, "get_account_email"):
        from dataclasses import dataclass

        class _EmailValidationError(ValueError):
            def __init__(self, reason: str) -> None:
                super().__init__(reason)
                self.reason = reason

        @dataclass(frozen=True, slots=True)
        class _AccountEmailRecord:
            account_id: int
            email: str
            source: str
            rauthy_synced: bool
            updated_at: float

        def _ensure_table(conn: sqlite3.Connection) -> None:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS account_emails (account_id INTEGER PRIMARY KEY, email TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'self_update', rauthy_synced INTEGER NOT NULL DEFAULT 0, updated_at REAL NOT NULL)"
            )

        def _normalize_and_validate_email(raw: str, *, allow_reserved_invalid: bool = False, allow_example_domains: bool = False) -> str:
            val = raw.strip().lower()
            if not val:
                raise _EmailValidationError("empty")
            if len(val) > 254:
                raise _EmailValidationError("too_long")
            if not val.isascii() or val.count("@") != 1:
                raise _EmailValidationError("invalid_syntax")
            local, domain = val.split("@", 1)
            if not re.fullmatch(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]+", local) or local.startswith(".") or local.endswith(".") or ".." in local:
                raise _EmailValidationError("invalid_syntax")
            if "." not in domain or not re.fullmatch(r"[a-z0-9.-]+", domain) or any(not lbl or lbl.startswith("-") or lbl.endswith("-") for lbl in domain.split(".")):
                raise _EmailValidationError("invalid_syntax")
            if not allow_reserved_invalid:
                if domain == "localhost" or domain.endswith(".localhost") or domain.endswith(".invalid"):
                    raise _EmailValidationError("reserved_domain")
                if not allow_example_domains and (domain.endswith(".example") or domain in {"example.com", "example.org", "example.net"}):
                    raise _EmailValidationError("reserved_domain")
            return val

        def _get_account_email(conn: sqlite3.Connection, account_id: int) -> _AccountEmailRecord | None:
            _ensure_table(conn)
            row = conn.execute("SELECT account_id, email, source, rauthy_synced, updated_at FROM account_emails WHERE account_id = ?", (account_id,)).fetchone()
            if row is None:
                return None
            return _AccountEmailRecord(int(row[0]), str(row[1]), str(row[2]), bool(row[3]), float(row[4]))

        def _list_account_emails(conn: sqlite3.Connection) -> dict[int, _AccountEmailRecord]:
            _ensure_table(conn)
            rows = conn.execute("SELECT account_id, email, source, rauthy_synced, updated_at FROM account_emails").fetchall()
            return {int(r[0]): _AccountEmailRecord(int(r[0]), str(r[1]), str(r[2]), bool(r[3]), float(r[4])) for r in rows}

        def _set_account_email(conn: sqlite3.Connection, account_id: int, email: str, *, source: str, rauthy_synced: bool = False, now: float | None = None, allow_reserved_invalid: bool = False, allow_example_domains: bool = False) -> _AccountEmailRecord:
            email = _normalize_and_validate_email(email, allow_reserved_invalid=allow_reserved_invalid, allow_example_domains=allow_example_domains)
            _ensure_table(conn)
            ts = time.time() if now is None else float(now)
            with conn:
                conn.execute(
                    "INSERT INTO account_emails (account_id, email, source, rauthy_synced, updated_at) VALUES (?, ?, ?, ?, ?) ON CONFLICT(account_id) DO UPDATE SET email = excluded.email, source = excluded.source, rauthy_synced = excluded.rauthy_synced, updated_at = excluded.updated_at",
                    (account_id, email, source, 1 if rauthy_synced else 0, ts),
                )
            return _AccountEmailRecord(account_id, email, source, bool(rauthy_synced), ts)

        monkeypatch.setattr(auth_db, "EmailValidationError", _EmailValidationError, raising=False)
        monkeypatch.setattr(auth_db, "AccountEmailRecord", _AccountEmailRecord, raising=False)
        monkeypatch.setattr(auth_db, "normalize_and_validate_email", _normalize_and_validate_email, raising=False)
        monkeypatch.setattr(auth_db, "get_account_email", _get_account_email, raising=False)
        monkeypatch.setattr(auth_db, "list_account_emails", _list_account_emails, raising=False)
        monkeypatch.setattr(auth_db, "set_account_email", _set_account_email, raising=False)

    try:
        rauthy_ops: Any = importlib.import_module("claire.accounts.rauthy_ops")
    except ImportError:
        rauthy_ops = types.ModuleType("claire.accounts.rauthy_ops")

        class _RauthyOpsError(RuntimeError):
            def __init__(self, message: str = "", *, status_code: int | None = None, code: str = "rauthy_error") -> None:
                super().__init__(message or code)
                self.status_code = status_code
                self.code = code

        def _default_sync(*, data_dir: Path, auth_conn: sqlite3.Connection, account_id: int, new_email: str, rauthy_internal_url: str | None = None, http_client: Any = None) -> bool:
            return False

        setattr(rauthy_ops, "RauthyOpsError", _RauthyOpsError)
        setattr(rauthy_ops, "DEFAULT_RAUTHY_PROVIDER_ID", "rauthy")
        setattr(rauthy_ops, "DEFAULT_RAUTHY_INTERNAL_URL", "http://rauthy:8080")
        setattr(rauthy_ops, "sync_account_email_to_rauthy", _default_sync)
        monkeypatch.setitem(sys.modules, "claire.accounts.rauthy_ops", rauthy_ops)
        import claire.accounts as accounts_pkg

        monkeypatch.setattr(accounts_pkg, "rauthy_ops", rauthy_ops, raising=False)
    return rauthy_ops


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.delenv("CLAIRE_DB_PATH", raising=False)
    monkeypatch.delenv("CLAIRE_FQDN", raising=False)
    return Settings(
        CLAIRE_DB_PATH=str(tmp_path / "claire.db"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN=PUBLIC_URL,
    )


@pytest.fixture
def client(settings: Settings, email_contracts: Any):
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    with TestClient(app, base_url=PUBLIC_URL) as tc:
        yield _Client(tc)


def _db(settings: Settings) -> sqlite3.Connection:
    return dbm.connect_existing(settings.db_file)


def _auth(settings: Settings) -> sqlite3.Connection:
    return auth_db.connect_auth_db(auth_db.auth_db_path(settings.data_dir))


def _activate_admin(settings: Settings, *, username: str = "admin_one") -> int:
    conn = _db(settings)
    auth = _auth(settings)
    try:
        accounts_store.AccountStore(conn).complete_setup(1, username=username, display_name="Admin")
        auth_db.set_password(auth, 1, PASSWORD, username=username)
        return 1
    finally:
        auth.close()
        conn.close()


def _add_member(settings: Settings, *, username: str, public_id: int, status: str = "active") -> int:
    conn = _db(settings)
    try:
        cur = conn.execute(
            "INSERT INTO accounts (public_id, username, role, status, display_name, created_at, updated_at) VALUES (?, ?, 'member', ?, ?, 100.0, 100.0)",
            (public_id, username, status, username.capitalize()),
        )
        conn.commit()
        assert cur.lastrowid is not None
        return int(cur.lastrowid)
    finally:
        conn.close()


def _session(settings: Settings, account_id: int = 1, *, authenticated_ago: float = 0.0, scope: str = "owner") -> str:
    conn = _db(settings)
    try:
        return accounts_store.create_account_session(conn, account_id=account_id, scope=scope, now=time.time() - authenticated_ago)
    finally:
        conn.close()


def test_me_email_auth_origin_validation_and_rauthy_sync(client: _Client, settings: Settings, email_contracts: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _activate_admin(settings)
    member_id = _add_member(settings, username="alice_m", public_id=9001001)
    fresh = _session(settings, member_id)
    stale = _session(settings, member_id, authenticated_ago=STEP_UP_WINDOW_SECONDS + 60)
    bearer = issue_session_token(settings, account_id=member_id, scope="owner")

    assert client.request("POST", "/api/me/email", json={"email": "alice@claire.test"}).status_code == 404
    assert client.request("POST", "/api/me/email", bearer=bearer, json={"email": "alice@claire.test"}).status_code == 403
    assert client.request("POST", "/api/me/email", session=stale, json={"email": "alice@claire.test"}).status_code == 401
    assert client.request("POST", "/api/me/email", session=fresh, same_origin=False, json={"email": "alice@claire.test"}).status_code == 403
    assert client.request("POST", "/api/me/email", session=fresh, json={"email": 123}).status_code == 400
    assert client.request("POST", "/api/me/email", session=fresh, json={"email": "alice@claire.test", "extra": "x"}).status_code == 400

    for bad_email, expected_reason in (("", "empty"), ("not-an-email", "invalid_syntax"), ("a@example.com", "reserved_domain"), ("a@claire.invalid", "reserved_domain")):
        bad = client.request("POST", "/api/me/email", session=fresh, json={"email": bad_email})
        assert bad.status_code == 400
        assert bad.json()["error"] == "invalid_email"
        assert bad.json()["reason"] == expected_reason

    def _raise_conflict(**_kwargs: Any) -> bool:
        raise email_contracts.RauthyOpsError("conflict", status_code=409, code="email_already_in_use")

    monkeypatch.setattr(email_contracts, "sync_account_email_to_rauthy", _raise_conflict)
    conflict = client.request("POST", "/api/me/email", session=fresh, json={"email": "Alice@Claire.Test"})
    assert conflict.status_code == 409
    assert conflict.json() == {"error": "email_already_in_use"}

    auth = _auth(settings)
    try:
        get_email = getattr(auth_db, "get_account_email")
        assert get_email(auth, member_id) is None
    finally:
        auth.close()

    def _raise_unavailable(**_kwargs: Any) -> bool:
        raise email_contracts.RauthyOpsError("down", status_code=503, code="rauthy_unavailable")

    monkeypatch.setattr(email_contracts, "sync_account_email_to_rauthy", _raise_unavailable)
    unavailable = client.request("POST", "/api/me/email", session=fresh, json={"email": "alice@claire.test"})
    assert unavailable.status_code == 503
    assert unavailable.json() == {"error": "rauthy_unavailable"}

    sync_calls: list[dict[str, Any]] = []

    def _sync_false(**kwargs: Any) -> bool:
        sync_calls.append(kwargs)
        return False

    monkeypatch.setattr(email_contracts, "sync_account_email_to_rauthy", _sync_false)
    ok_local = client.request("POST", "/api/me/email", session=fresh, json={"email": "  Alice@Claire.Test  "})
    assert ok_local.status_code == 200
    body_local = ok_local.json()
    assert body_local["ok"] is True
    assert body_local["email"] == "alice@claire.test"
    assert body_local["rauthy_synced"] is False
    assert body_local["account"]["email"] == "alice@claire.test"
    assert body_local["account"]["email_rauthy_synced"] is False
    assert len(sync_calls) == 1 and sync_calls[0]["new_email"] == "alice@claire.test"

    def _sync_true(**kwargs: Any) -> bool:
        sync_calls.append(kwargs)
        return True

    monkeypatch.setattr(email_contracts, "sync_account_email_to_rauthy", _sync_true)
    ok_synced = client.request("POST", "/api/me/email", session=fresh, json={"email": "alice2@claire.test"})
    assert ok_synced.status_code == 200
    assert ok_synced.json()["rauthy_synced"] is True
    assert ok_synced.json()["account"]["email_rauthy_synced"] is True

    me_res = client.request("GET", "/api/me", session=fresh)
    assert me_res.status_code == 200
    assert me_res.json()["email"] == "alice2@claire.test"
    assert me_res.json()["email_rauthy_synced"] is True

    profile_html = client.request("GET", "/account/profile", session=fresh).text
    assert "alice2@claire.test" in profile_html
    assert 'id="settings-email"' in profile_html
    assert 'data-account-email-sync="synced"' in profile_html

    auth = _auth(settings)
    try:
        actions = [entry["action"] for entry in auth_db.list_admin_audit(auth)]
    finally:
        auth.close()
    assert actions.count("account.email_update") == 2


def test_admin_accounts_email_and_cutover_status(client: _Client, settings: Settings, email_contracts: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    admin_id = _activate_admin(settings)
    bob_id = _add_member(settings, username="bob_m", public_id=9002001)
    purged_id = _add_member(settings, username="gone_m", public_id=9002002, status="purged")
    deleting_id = _add_member(settings, username="del_m", public_id=9002003, status="deleting")

    admin_fresh = _session(settings, admin_id)
    admin_stale = _session(settings, admin_id, authenticated_ago=STEP_UP_WINDOW_SECONDS + 60)
    bob_session = _session(settings, bob_id)
    ro_bearer = issue_oauth_token(settings, account_id=admin_id, scope="readonly")

    assert client.request("POST", "/api/admin/accounts/email", json={"account_id": bob_id, "email": "bob@claire.test"}).status_code == 404
    assert client.request("POST", "/api/admin/accounts/email", session=bob_session, json={"account_id": bob_id, "email": "bob@claire.test"}).status_code == 404
    assert client.request("POST", "/api/admin/accounts/email", bearer=ro_bearer, json={"account_id": bob_id, "email": "bob@claire.test"}).status_code == 404
    assert client.request("POST", "/api/admin/accounts/email", session=admin_stale, json={"account_id": bob_id, "email": "bob@claire.test"}).status_code == 401
    assert client.request("POST", "/api/admin/accounts/email", session=admin_fresh, same_origin=False, json={"account_id": bob_id, "email": "bob@claire.test"}).status_code == 403

    assert client.request("POST", "/api/admin/accounts/email", session=admin_fresh, json={"email": "bob@claire.test"}).status_code == 400
    assert client.request("POST", "/api/admin/accounts/email", session=admin_fresh, json={"account_id": bob_id, "public_id": "9002001", "email": "bob@claire.test"}).status_code == 400
    assert client.request("POST", "/api/admin/accounts/email", session=admin_fresh, json={"account_id": True, "email": "bob@claire.test"}).status_code == 400
    assert client.request("POST", "/api/admin/accounts/email", session=admin_fresh, json={"account_id": 999999, "email": "bob@claire.test"}).status_code == 404
    assert client.request("POST", "/api/admin/accounts/email", session=admin_fresh, json={"account_id": purged_id, "email": "gone@claire.test"}).status_code == 409
    assert client.request("POST", "/api/admin/accounts/email", session=admin_fresh, json={"account_id": deleting_id, "email": "del@claire.test"}).status_code == 409

    monkeypatch.setattr(email_contracts, "sync_account_email_to_rauthy", lambda **_kw: True)
    res_bob = client.request("POST", "/api/admin/accounts/email", session=admin_fresh, json={"account_id": bob_id, "email": "Bob@Claire.Test"})
    assert res_bob.status_code == 200
    assert res_bob.json() == {"ok": True, "public_id": "9002001", "account_id": bob_id, "email": "bob@claire.test", "rauthy_synced": True}

    conn = _db(settings)
    try:
        admin_public_id = str(accounts_store.AccountStore(conn).get(1).public_id)
    finally:
        conn.close()

    res_admin = client.request("POST", "/api/admin/accounts/email", session=admin_fresh, json={"public_id": admin_public_id, "email": "admin@claire.test"})
    assert res_admin.status_code == 200, res_admin.text
    assert res_admin.json()["account_id"] == 1
    assert res_admin.json()["email"] == "admin@claire.test"

    list_before = client.request("GET", "/api/admin/accounts", session=admin_fresh).json()
    assert list_before["cutover_status"] == {"missing_email_count": 0, "unlinked_count": 2, "cutover_pending": True}
    by_user = {row["username"]: row for row in list_before["accounts"]}
    assert by_user["bob_m"]["email"] == "bob@claire.test"
    assert by_user["bob_m"]["has_idp_identity"] is False

    page_pending = client.request("GET", "/admin/accounts", session=admin_fresh).text
    assert 'id="admin-accounts-cutover-banner"' in page_pending
    assert "bob@claire.test" in page_pending
    assert "admin@claire.test" in page_pending

    auth = _auth(settings)
    try:
        auth_db.link_account_identity(auth, iss="https://auth.claire.test/auth/v1/", sub="sub-1", account_id=1, provider_id="rauthy", created_account=True)
        auth_db.link_account_identity(auth, iss="https://auth.claire.test/auth/v1/", sub="sub-2", account_id=bob_id, provider_id="rauthy", created_account=False)
    finally:
        auth.close()

    list_ready = client.request("GET", "/api/admin/accounts", session=admin_fresh).json()
    assert list_ready["cutover_status"] == {"missing_email_count": 0, "unlinked_count": 0, "cutover_pending": False}
    page_ready = client.request("GET", "/admin/accounts", session=admin_fresh).text
    assert 'id="admin-accounts-cutover-banner"' not in page_ready


def test_oidc_signup_captures_email_from_idp_or_form(client: _Client, settings: Settings, email_contracts: Any) -> None:
    _activate_admin(settings)
    conn = _db(settings)
    auth = _auth(settings)
    try:
        accounts_store.AccountStore(conn).set_setting("mode", "network", updated_by=1)
        rauthy_entry = auth_db.IdpProviderMeta(
            id="rauthy",
            type="oidc",
            display_name="Rauthy",
            client_id="claire",
            enabled=True,
            allow_signup=True,
            issuer="https://id.claire.test/auth/v1/",
            scopes=("openid", "email", "profile", "offline_access"),
            trusted_signup=True,
            reauth_max_age=0,
            reauth_session="same",
        )
        auth_db.save_idp_providers(settings.data_dir, [rauthy_entry])
        inv1 = auth_db.create_invitation(auth, max_uses=1, expires_in=3600, created_by=1)
        inv2 = auth_db.create_invitation(auth, max_uses=1, expires_in=3600, created_by=1)
        pending1 = "pend_1"
        pending2 = "pend_2"
        from claire.store.secrets import get_secret_service

        sec = get_secret_service(settings.data_dir / "auth" / "master.key")
        auth_db.save_pending_signup(auth, pending1, {"id_token": "tok1", "sid": "s1", "grant": "g1"}, expires_at=time.time() + 600, secret_service=sec)
        auth_db.save_pending_signup(auth, pending2, {"id_token": "tok2", "sid": "s2", "grant": "g2"}, expires_at=time.time() + 600, secret_service=sec)
    finally:
        auth.close()
        conn.close()

    ctx = build_context(settings, WebRuntimeConfig.from_settings(settings))
    digest = idp_routes.signup_entry_digest(rauthy_entry)

    tok_with_email = idp_routes.create_signup_token(
        ctx,
        invitation_id=inv1.id,
        provider_id="rauthy",
        iss="https://id.claire.test/auth/v1/",
        sub="rauthy-sub-1",
        email="UserOne@Example.Com",
        display_name="User One",
        pending_key=pending1,
        entry_digest=digest,
    )
    tc1 = TestClient(client.client.app, base_url=PUBLIC_URL)
    tc1.cookies.set("claire_oidc_signup", tok_with_email, domain="127.0.0.1", path="/auth/oidc/signup")
    form1 = tc1.get("/auth/oidc/signup")
    assert form1.status_code == 200
    assert 'name="email"' not in form1.text
    res1 = tc1.post("/auth/oidc/signup", json={"username": "carol_member", "display_name": "User One"}, headers={"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"})
    assert res1.status_code == 200, res1.text
    acc1 = res1.json()["account_id"]

    tok_no_email = idp_routes.create_signup_token(
        ctx,
        invitation_id=inv2.id,
        provider_id="rauthy",
        iss="https://id.claire.test/auth/v1/",
        sub="rauthy-sub-2",
        email="bootstrap-pending@claire.invalid",
        display_name="User Two",
        pending_key=pending2,
        entry_digest=digest,
    )
    tc2 = TestClient(client.client.app, base_url=PUBLIC_URL)
    tc2.cookies.set("claire_oidc_signup", tok_no_email, domain="127.0.0.1", path="/auth/oidc/signup")
    form2 = tc2.get("/auth/oidc/signup")
    assert form2.status_code == 200
    assert 'name="email"' in form2.text

    bad_res = tc2.post("/auth/oidc/signup", data={"username": "dave_member", "display_name": "User Two", "email": "bad@example.com"}, headers={"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"}, follow_redirects=False)
    assert bad_res.status_code == 400
    assert 'value="bad@example.com"' in bad_res.text

    ok_res = tc2.post("/auth/oidc/signup", data={"username": "dave_member", "display_name": "User Two", "email": "UserTwo@Claire.Test"}, headers={"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"}, follow_redirects=False)
    assert ok_res.status_code == 303

    conn = _db(settings)
    auth = _auth(settings)
    try:
        acc2 = accounts_store.AccountStore(conn).find_by_username("dave_member")
        assert acc2 is not None
        get_email = getattr(auth_db, "get_account_email")
        rec1 = get_email(auth, acc1)
        rec2 = get_email(auth, acc2.id)
        assert rec1 is not None and rec1.email == "userone@example.com" and rec1.source == "oidc_signup" and rec1.rauthy_synced is True
        assert rec2 is not None and rec2.email == "usertwo@claire.test" and rec2.source == "oidc_signup" and rec2.rauthy_synced is True
    finally:
        auth.close()
        conn.close()


def test_rauthy_oidc_only_security_password_change_and_reauth_login_hint(client: _Client, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    _ = client
    _activate_admin(settings)
    rauthy_dir = settings.data_dir / "auth" / "rauthy"
    rauthy_dir.mkdir(parents=True, exist_ok=True)
    (rauthy_dir / "admin_bootstrap.json").write_text(
        json.dumps({"api_key_name": "claire-ops", "api_key_secret": "ops-sec", "pub_url": "auth.claire.test"}),
        encoding="utf-8",
    )

    auth = _auth(settings)
    try:
        rauthy_entry = auth_db.IdpProviderMeta(
            id="rauthy",
            type="oidc",
            display_name="Rauthy",
            client_id="claire",
            enabled=True,
            allow_signup=True,
            issuer="https://id.claire.test/auth/v1/",
            scopes=("openid", "email", "profile", "offline_access"),
            reauth_max_age=0,
            reauth_session="same",
        )
        auth_db.save_idp_providers(settings.data_dir, [rauthy_entry])
        auth_db.link_account_identity(auth, iss="https://id.claire.test/auth/v1/", sub="admin-rauthy-sub", account_id=1, provider_id="rauthy", created_account=False)
        auth_db.set_account_email(auth, 1, "owner@claire.test", source="cutover", rauthy_synced=True, allow_example_domains=True)
    finally:
        auth.close()

    oidc_settings = settings.model_copy(update={"auth_oidc_only": True})
    app = server.create_app(oidc_settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    with TestClient(app, base_url=PUBLIC_URL) as tc:
        oidc_client = _Client(tc)
        fresh = _session(settings, 1)

        sec_html = oidc_client.request("GET", "/account/security", session=fresh).text
        assert 'name="new_password"' in sec_html
        assert 'data-rauthy-password="1"' in sec_html
        assert 'data-account-managed' not in sec_html

        from claire.accounts import rauthy_ops

        sync_calls: list[dict[str, Any]] = []

        def _fake_sync_pw(**kwargs: Any) -> bool:
            sync_calls.append(kwargs)
            return True

        monkeypatch.setattr(rauthy_ops, "sync_account_password_to_rauthy", _fake_sync_pw)

        pw_res = oidc_client.request(
            "POST",
            "/api/me/password",
            session=fresh,
            json={"new_password": "ValidRauthyPassword2026!"},
        )
        assert pw_res.status_code == 200, pw_res.text
        assert pw_res.json() == {"ok": True, "rauthy_synced": True, "other_sessions_revoked": 0}
        assert len(sync_calls) == 1 and sync_calls[0]["new_password"] == "ValidRauthyPassword2026!"

        class _FakeReauthOidcClient:
            async def create_authorization_url(self, *, redirect_uri: str, state: str, nonce: str, code_challenge: str, extra_params: dict[str, str] | None = None) -> str:
                from urllib.parse import urlencode

                q = urlencode({"redirect_uri": redirect_uri, "state": state, "nonce": nonce, "code_challenge": code_challenge, **(extra_params or {})})
                return f"https://id.claire.test/auth/v1/oidc/authorize?{q}"

        monkeypatch.setattr(idp_routes, "get_auth_client", lambda *_a, **_kw: _FakeReauthOidcClient())
        reauth_start = oidc_client.request(
            "POST",
            "/api/auth/reauth/oidc/rauthy/start",
            session=fresh,
            json={"return_to": "/account/security"},
        )
        assert reauth_start.status_code == 200, reauth_start.text
        assert "login_hint=owner%40claire.test" in reauth_start.json()["authorization_url"]

        assert 'id="settings-rauthy-security"' in sec_html
        assert 'href="https://id.claire.test/auth/v1/account"' in sec_html
        assert "1Password" in sec_html

        monkeypatch.setattr(
            rauthy_ops,
            "get_rauthy_account_security_status",
            lambda **_kw: {
                "available": True,
                "status": "ok",
                "account_url": "https://id.claire.test/auth/v1/account",
                "mfa_enabled": True,
                "webauthn_enabled": True,
                "email_verified": True,
                "passkey_count": 1,
                "passkeys": [{"name": "TouchID", "registered_at": 1700000000, "last_used_at": 1700000100, "user_verified": True}],
            },
        )
        sec_status = oidc_client.request("GET", "/api/me/security/rauthy", session=fresh)
        assert sec_status.status_code == 200
        assert sec_status.json()["passkeys"][0]["name"] == "TouchID"

        stale = _session(settings, 1, authenticated_ago=3600)
        stale_del = oidc_client.request("DELETE", "/api/me/security/rauthy/passkeys/TouchID", session=stale)
        assert stale_del.status_code == 401 and stale_del.json()["error"] == "reauth_required"

        deleted_names: list[str] = []
        monkeypatch.setattr(rauthy_ops, "delete_rauthy_account_passkey", lambda **kw: deleted_names.append(kw["passkey_name"]) or kw["passkey_name"])
        ok_del = oidc_client.request("DELETE", "/api/me/security/rauthy/passkeys/TouchID", session=fresh)
        assert ok_del.status_code == 200 and ok_del.json() == {"ok": True, "deleted": "TouchID"}
        assert deleted_names == ["TouchID"]
