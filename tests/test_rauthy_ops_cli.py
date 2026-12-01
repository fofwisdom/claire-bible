"""Unit tests for `claire.accounts.rauthy_ops` and `internal-auth-*` CLI subcommands."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx
import pytest

from claire import cli
from claire.accounts import rauthy_ops
from claire.core.config import get_settings
from claire.store import accounts as accounts_store
from claire.store import auth_db
from claire.store import db as dbm
from claire.store.secrets import get_secret_service


_REAL_HTTPX_CLIENT = httpx.Client


class _FakeRauthyBackend:
    """Stateful in-process Rauthy HTTP mock compatible with `httpx.MockTransport`."""

    def __init__(self, *, base_url: str = "http://rauthy:8080", api_key: str = "claire-ops$boot-secret") -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.scopes: list[dict[str, Any]] = [{"name": "openid"}, {"name": "email"}, {"name": "profile"}, {"name": "groups"}]
        self.groups: list[dict[str, Any]] = [{"name": "user"}]
        self.users: list[dict[str, Any]] = []
        self.clients: list[dict[str, Any]] = []
        self.client_secret: str | None = None
        self.secret_rotations = 0
        self.put_user_conflict_emails: set[str] = set()
        self.put_user_calls: list[dict[str, Any]] = []
        self.password_policy: dict[str, Any] | None = None
        self.themes: dict[str, Any] = {}
        self.logos: dict[str, bytes] = {}
        self.favicons: dict[str, bytes] = {}
        self.passkeys: dict[str, list[dict[str, Any]]] = {}
        self.omit_roles_in_list = False
        self._user_seq = 0

    def add_user(self, *, user_id: str, email: str, given_name: str = "Claire", family_name: str = "Admin", language: str = "en", roles: list[str] | None = None, groups: list[str] | None = None, enabled: bool = True) -> dict[str, Any]:
        user = {
            "id": user_id,
            "email": email,
            "given_name": given_name,
            "family_name": family_name,
            "language": language,
            "roles": roles or ["user"],
            "groups": groups or ["user"],
            "enabled": enabled,
            "email_verified": True,
        }
        self.users.append(user)
        return user

    def client(self) -> httpx.Client:
        return _REAL_HTTPX_CLIENT(transport=httpx.MockTransport(self._handle))

    def _handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/auth/v1/.well-known/openid-configuration" and request.method == "GET":
            return httpx.Response(200, json={"issuer": f"{self.base_url}/auth/v1"})

        if request.headers.get("Authorization") != f"API-Key {self.api_key}":
            return httpx.Response(401, json={"error": "unauthorized"})

        if path.startswith("/auth/v1/clients/"):
            rest = path[len("/auth/v1/clients/"):]
            if rest.endswith("/logo") and request.method == "PUT":
                cid = rest[: -len("/logo")]
                self.logos[cid] = bytes(request.content)
                return httpx.Response(200, json={"id": cid})
            if rest.endswith("/favicon") and request.method == "PUT":
                cid = rest[: -len("/favicon")]
                self.favicons[cid] = bytes(request.content)
                return httpx.Response(200, json={"id": cid})

        body = json.loads(request.content.decode("utf-8")) if request.content else {}

        if path == "/auth/v1/password_policy":
            # Rauthy 0.37.2 gives 401 to GET with an API key (a session is necessary), and its PUT answer has no field with null.
            if request.method == "GET":
                return httpx.Response(401, json={"error": "Unauthorized", "message": "No valid session"})
            if request.method == "PUT":
                self.password_policy = body
                return httpx.Response(200, json={k: v for k, v in body.items() if v is not None})

        if path.startswith("/auth/v1/theme/"):
            cid = path[len("/auth/v1/theme/"):]
            if request.method == "PUT":
                self.themes[cid] = body
                return httpx.Response(200, json=body)

        if path == "/auth/v1/scopes":
            if request.method == "GET":
                return httpx.Response(200, json=self.scopes)
            if request.method == "POST":
                self.scopes.append({"name": body["scope"]})
                return httpx.Response(201, json={"name": body["scope"]})

        if path == "/auth/v1/groups":
            if request.method == "GET":
                return httpx.Response(200, json=self.groups)
            if request.method == "POST":
                self.groups.append({"name": body["group"]})
                return httpx.Response(201, json={"name": body["group"]})

        if path == "/auth/v1/clients":
            if request.method == "GET":
                return httpx.Response(200, json=self.clients)
            if request.method == "POST":
                self.clients.append(body)
                return httpx.Response(201, json=body)

        if path.startswith("/auth/v1/clients/"):
            rest = path[len("/auth/v1/clients/"):]
            if rest.endswith("/secret"):
                cid = rest[: -len("/secret")]
                if request.method == "GET":
                    if self.client_secret is None:
                        return httpx.Response(404, json={"error": "not_found"})
                    return httpx.Response(200, json={"id": cid, "confidential": True, "secret": self.client_secret})
                if request.method == "PUT":
                    self.secret_rotations += 1
                    self.client_secret = f"client-secret-{self.secret_rotations}"
                    return httpx.Response(200, json={"id": cid, "confidential": True, "secret": self.client_secret})
            elif request.method == "PUT":
                return httpx.Response(200, json={"id": rest, **body})

        if path == "/auth/v1/users":
            if request.method == "GET":
                if self.omit_roles_in_list:
                    simple = [{k: v for k, v in u.items() if k not in {"roles", "groups"}} for u in self.users]
                    return httpx.Response(200, json=simple)
                return httpx.Response(200, json=self.users)
            if request.method == "POST":
                email_l = str(body.get("email") or "").lower()
                if email_l in self.put_user_conflict_emails or any(str(u["email"]).lower() == email_l for u in self.users):
                    return httpx.Response(409, json={"error": "email_exists"})
                self._user_seq += 1
                created = {
                    "id": f"usr-{self._user_seq}",
                    "email": body["email"],
                    "given_name": body.get("given_name", ""),
                    "family_name": body.get("family_name", ""),
                    "language": body.get("language", "en"),
                    "roles": body.get("roles", ["user"]),
                    "groups": body.get("groups", ["user"]),
                    "enabled": True,
                    "email_verified": True,
                }
                self.users.append(created)
                return httpx.Response(201, json=created)

        if path.startswith("/auth/v1/users/"):
            rest = path[len("/auth/v1/users/"):]
            if "/webauthn/" in rest:
                uid, raw_name = rest.split("/webauthn/", 1)
                existing = next((u for u in self.users if u["id"] == uid), None)
                if existing is None:
                    return httpx.Response(404, json={"error": "not_found"})
                pk_name = unquote(raw_name)
                if request.method == "DELETE":
                    current = self.passkeys.get(uid, [])
                    kept = [p for p in current if p.get("name") != pk_name]
                    if len(kept) == len(current):
                        return httpx.Response(404, json={"error": "not_found"})
                    self.passkeys[uid] = kept
                    return httpx.Response(200, json={"deleted": pk_name})
            if rest.endswith("/webauthn"):
                uid = rest[: -len("/webauthn")]
                existing = next((u for u in self.users if u["id"] == uid), None)
                if existing is None:
                    return httpx.Response(404, json={"error": "not_found"})
                if request.method == "GET":
                    return httpx.Response(200, json=self.passkeys.get(uid, []))
            uid = rest
            existing = next((u for u in self.users if u["id"] == uid), None)
            if existing is None:
                return httpx.Response(404, json={"error": "not_found"})
            if request.method == "GET":
                return httpx.Response(200, json=existing)
            if request.method == "PUT":
                self.put_user_calls.append({"id": uid, **body})
                new_email = str(body.get("email") or "").lower()
                if new_email in self.put_user_conflict_emails or any(u["id"] != uid and str(u["email"]).lower() == new_email for u in self.users):
                    return httpx.Response(409, json={"error": "email_already_in_use"})
                existing.update(body)
                return httpx.Response(200, json=existing)

        return httpx.Response(404, json={"error": f"unhandled {request.method} {path}"})


def _write_bootstrap_files(data_dir: Path, *, admin_email: str = rauthy_ops.BOOTSTRAP_PENDING_EMAIL, api_key_name: str = "claire-ops", api_key_secret: str = "boot-secret") -> None:
    rauthy_auth = data_dir / "auth" / "rauthy"
    rauthy_auth.mkdir(parents=True, exist_ok=True)
    (rauthy_auth / "config.toml").write_text(
        f"[bootstrap]\nadmin_email = '{admin_email}'\npassword_plain = 'initial-plain-secret-123'\nbootstrap_dir = '/app/config/bootstrap'\n",
        encoding="utf-8",
    )
    os.chmod(rauthy_auth / "config.toml", 0o600)
    (rauthy_auth / "admin_bootstrap.json").write_text(
        json.dumps(
            {
                "admin_email": admin_email,
                "admin_password": "initial-plain-secret-123",
                "api_key_name": api_key_name,
                "api_key_secret": api_key_secret,
                "pub_url": "auth.claire.org",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    os.chmod(rauthy_auth / "admin_bootstrap.json", 0o600)


def test_load_credentials_and_scrub_plaintext_passwords(tmp_path: Path):
    data_dir = tmp_path / "data"
    assert rauthy_ops.load_rauthy_ops_credentials(data_dir) is None

    _write_bootstrap_files(data_dir)
    assert rauthy_ops.load_rauthy_ops_credentials(data_dir) == ("claire-ops", "boot-secret")

    rauthy_ops.scrub_rauthy_plaintext_passwords(data_dir)
    config_text = (data_dir / "auth" / "rauthy" / "config.toml").read_text(encoding="utf-8")
    assert "password_plain" not in config_text
    assert "admin_email = 'bootstrap-pending@claire.invalid'" in config_text

    meta = json.loads((data_dir / "auth" / "rauthy" / "admin_bootstrap.json").read_text(encoding="utf-8"))
    assert "admin_password" not in meta
    assert meta["api_key_name"] == "claire-ops"
    assert meta["api_key_secret"] == "boot-secret"
    assert meta["pub_url"] == "auth.claire.org"
    assert meta["admin_email"] == rauthy_ops.BOOTSTRAP_PENDING_EMAIL

    if os.name == "posix":
        assert stat.S_IMODE((data_dir / "auth" / "rauthy" / "config.toml").stat().st_mode) == 0o600
        assert stat.S_IMODE((data_dir / "auth" / "rauthy" / "admin_bootstrap.json").stat().st_mode) == 0o600

    # Idempotent when called again or when files are missing.
    rauthy_ops.scrub_rauthy_plaintext_passwords(data_dir)
    rauthy_ops.scrub_rauthy_plaintext_passwords(tmp_path / "missing-data")


def test_sync_account_email_to_rauthy_preserves_fields_and_aborts_on_conflict(tmp_path: Path):
    data_dir = tmp_path / "data"
    _write_bootstrap_files(data_dir)
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
    backend = _FakeRauthyBackend()
    backend.add_user(
        user_id="usr-alice",
        email="alice@claire.org",
        given_name="Alice",
        family_name="Kim",
        language="ko",
        roles=["user", "editor"],
        groups=["user", "claire-admins"],
        enabled=True,
    )
    backend.add_user(user_id="usr-bob", email="taken@claire.org")
    http_client = backend.client()
    try:
        # Unlinked account returns False without hitting Rauthy.
        auth_db.link_account_identity(auth_conn, iss="https://github.com", sub="gh-1", account_id=10, provider_id="github", created_account=False)
        assert rauthy_ops.sync_account_email_to_rauthy(data_dir=data_dir, auth_conn=auth_conn, account_id=10, new_email="ten@claire.org", http_client=http_client) is False

        # Linked to Rauthy: updates email & email_verified while preserving profile/roles/groups/enabled.
        auth_db.link_account_identity(auth_conn, iss="http://rauthy:8080/auth/v1", sub="usr-alice", account_id=2, provider_id="rauthy", created_account=False)
        auth_db.set_account_email(auth_conn, 2, "alice@claire.org", source="cutover", rauthy_synced=True)

        assert rauthy_ops.sync_account_email_to_rauthy(data_dir=data_dir, auth_conn=auth_conn, account_id=2, new_email="alice.new@claire.org", http_client=http_client) is True
        put_call = backend.put_user_calls[-1]
        assert put_call["email"] == "alice.new@claire.org"
        assert put_call["email_verified"] is True
        assert put_call["given_name"] == "Alice"
        assert put_call["family_name"] == "Kim"
        assert put_call["language"] == "ko"
        assert put_call["roles"] == ["user", "editor"]
        assert put_call["groups"] == ["user", "claire-admins"]
        assert put_call["enabled"] is True

        # Conflict returns RauthyOpsError(409, "email_already_in_use") without modifying auth.db.
        with pytest.raises(rauthy_ops.RauthyOpsError) as exc:
            rauthy_ops.sync_account_email_to_rauthy(data_dir=data_dir, auth_conn=auth_conn, account_id=2, new_email="taken@claire.org", http_client=http_client)
        assert exc.value.status_code == 409
        assert exc.value.code == "email_already_in_use"
        kept_rec = auth_db.get_account_email(auth_conn, 2)
        assert kept_rec is not None and kept_rec.email == "alice@claire.org"

        # Unavailable transport raises rauthy_unavailable.
        broken_client = httpx.Client(transport=httpx.MockTransport(lambda _req: (_ for _ in ()).throw(httpx.ConnectError("down"))))
        try:
            with pytest.raises(rauthy_ops.RauthyOpsError) as exc_down:
                rauthy_ops.sync_account_email_to_rauthy(data_dir=data_dir, auth_conn=auth_conn, account_id=2, new_email="ok@claire.org", http_client=broken_client)
            assert exc_down.value.code == "rauthy_unavailable"
        finally:
            broken_client.close()
    finally:
        http_client.close()
        auth_conn.close()


def test_cli_internal_auth_bootstrap_provisions_admin_and_scrubs_secrets(tmp_path: Path, monkeypatch, capsys):
    data_dir = tmp_path / "data"
    db_file = data_dir / "claire.db"
    _write_bootstrap_files(data_dir)
    backend = _FakeRauthyBackend()
    backend.add_user(user_id="usr-admin-1", email=rauthy_ops.BOOTSTRAP_PENDING_EMAIL)

    monkeypatch.setenv("CLAIRE_DATA_DIR", str(data_dir))
    monkeypatch.setenv("CLAIRE_DB_PATH", str(db_file))
    monkeypatch.setenv("CLAIRE_FQDN", "claire.claire.org")
    monkeypatch.setenv("CLAIRE_ENVIRONMENT", "production")
    get_settings.cache_clear()
    monkeypatch.setattr(rauthy_ops.httpx, "Client", lambda **_kwargs: backend.client())

    try:
        rc = cli.main(
            [
                "internal-auth-bootstrap",
                "--admin-username",
                "hana_kim",
                "--admin-email",
                "owner@claire.org",
                "--admin-display-name",
                "Hana Kim",
                "--scrub-secrets",
                "--json",
            ]
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["status"] == "success"
        payload = out["data"]
        assert payload["issuer"] == "http://rauthy:8080/auth/v1"
        assert payload["provider_id"] == "rauthy"
        assert payload["client_id"] == "claire"
        assert payload["admin_username"] == "hana_kim"
        assert payload["admin_email"] == "owner@claire.org"
        assert payload["admin_sub"] == "usr-admin-1"
        assert payload["status"] == "ok"
        assert len(payload["admin_password"]) == 24
        auth_db.check_password_policy(payload["admin_password"], username="hana_kim")

        # Rauthy user email replaced bootstrap-pending and gained claire-admins group.
        rauthy_admin = next(u for u in backend.users if u["id"] == "usr-admin-1")
        assert rauthy_admin["email"] == "owner@claire.org"
        assert "claire-admins" in rauthy_admin["groups"]

        # claire.db admin is active; auth.db stores email, identity, secret, and audit.
        conn = dbm.connect_existing(db_file, readonly=True)
        try:
            acct = accounts_store.AccountStore(conn).get(accounts_store.ADMIN_ACCOUNT_ID)
            assert acct.status == "active"
            assert acct.username == "hana_kim"
            assert acct.display_name == "Hana Kim"
        finally:
            conn.close()

        auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
        try:
            email_rec = auth_db.get_account_email(auth_conn, 1)
            assert email_rec is not None
            assert email_rec.email == "owner@claire.org"
            assert email_rec.source == "cli_setup"
            assert email_rec.rauthy_synced is True
            ident = auth_db.find_account_identity(auth_conn, iss="http://rauthy:8080/auth/v1", sub="usr-admin-1")
            assert ident is not None and ident.account_id == 1
            sec = get_secret_service(data_dir / "auth" / "master.key", reload=True)
            assert auth_db.get_idp_client_secret(auth_conn, "rauthy", secret_service=sec) == "client-secret-1"
            audits = auth_db.list_admin_audit(auth_conn, limit=5)
            assert audits[0]["action"] == "account.setup"
        finally:
            auth_conn.close()

        providers = auth_db.load_idp_providers(data_dir)
        assert [p.id for p in providers] == ["rauthy"]
        assert "password_plain" not in (data_dir / "auth" / "rauthy" / "config.toml").read_text(encoding="utf-8")
        assert "admin_password" not in json.loads((data_dir / "auth" / "rauthy" / "admin_bootstrap.json").read_text(encoding="utf-8"))
    finally:
        get_settings.cache_clear()


def test_cli_internal_auth_cutover_and_status_lifecycle(tmp_path: Path, monkeypatch, capsys):
    data_dir = tmp_path / "data"
    db_file = data_dir / "claire.db"
    _write_bootstrap_files(data_dir)
    backend = _FakeRauthyBackend()
    backend.add_user(user_id="usr-admin-pending", email=rauthy_ops.BOOTSTRAP_PENDING_EMAIL)

    # Seed an existing password-era server: active admin (1) + two active members (alice, bob).
    db_conn = dbm.connect(db_file)
    dbm.init_db(db_conn)
    try:
        store = accounts_store.AccountStore(db_conn)
        store.complete_setup(1, username="owner_one", display_name="Owner One")
        accounts_store.create_member_account(db_conn, username="alice", display_name="Alice", db_path=db_file)
        accounts_store.create_member_account(db_conn, username="bob", display_name="Bob", db_path=db_file)
    finally:
        db_conn.close()

    monkeypatch.setenv("CLAIRE_DATA_DIR", str(data_dir))
    monkeypatch.setenv("CLAIRE_DB_PATH", str(db_file))
    monkeypatch.setenv("CLAIRE_FQDN", "claire.claire.org")
    monkeypatch.setenv("CLAIRE_ENVIRONMENT", "production")
    monkeypatch.setenv("CLAIRE_AUTH_OIDC_ONLY", "0")
    monkeypatch.setenv("CLAIRE_OAUTH_ISSUER", "")
    get_settings.cache_clear()
    monkeypatch.setattr(rauthy_ops.httpx, "Client", lambda **_kwargs: backend.client())

    try:
        # 1. Status before cutover reports 3 active, 3 missing email, 3 unlinked.
        assert cli.main(["internal-auth-status", "--json"]) == 0
        status_before = json.loads(capsys.readouterr().out)["data"]
        assert status_before["setup_required"] is False
        assert status_before["active_accounts"] == 3
        assert status_before["missing_email_count"] == 3
        assert status_before["unlinked_count"] == 3
        assert status_before["cutover_pending"] is True

        # 1b. Strict dry-run (--no-auto-handle-emails) reports pending accounts without mutating auth.db or Rauthy.
        partial_emails = tmp_path / "partial.json"
        partial_emails.write_text(json.dumps({"alice": "alice@claire.org"}), encoding="utf-8")
        assert cli.main(["internal-auth-cutover", "--admin-email", "owner@claire.org", "--emails-json", str(partial_emails), "--no-auto-handle-emails", "--dry-run", "--json"]) == 1
        dry_out = json.loads(capsys.readouterr().out)["data"]
        assert dry_out["dry_run"] is True
        assert dry_out["cutover_ready"] is False
        assert [p["username"] for p in dry_out["pending_accounts"]] == ["bob"]
        assert [w["username"] for w in dry_out["would_provision"]] == ["owner_one", "alice"]
        assert [w["derived_from_handle"] for w in dry_out["would_provision"]] == [False, False]
        assert len(backend.users) == 1

        # 2. Strict partial cutover (missing bob's email) exits non-zero with cutover_ready=False and keeps bootstrap passwords.
        rc_fail = cli.main(
            [
                "internal-auth-cutover",
                "--admin-email",
                "owner@claire.org",
                "--emails-json",
                str(partial_emails),
                "--no-auto-handle-emails",
                "--scrub-secrets",
                "--json",
            ]
        )
        assert rc_fail == 1
        fail_out = json.loads(capsys.readouterr().out)
        assert fail_out["data"]["cutover_ready"] is False
        assert [p["username"] for p in fail_out["data"]["pending_accounts"]] == ["bob"]
        assert "password_plain" in (data_dir / "auth" / "rauthy" / "config.toml").read_text(encoding="utf-8")

        # 3. Complete cutover supplying bob's email -> succeeds, issues credential for bob, scrubs secrets, audits.
        full_emails = tmp_path / "full.json"
        full_emails.write_text(json.dumps({"bob": "bob@claire.org"}), encoding="utf-8")
        rc_ok = cli.main(
            [
                "internal-auth-cutover",
                "--emails-json",
                str(full_emails),
                "--scrub-secrets",
                "--json",
            ]
        )
        assert rc_ok == 0
        ok_out = json.loads(capsys.readouterr().out)["data"]
        assert ok_out["cutover_ready"] is True
        assert ok_out["issuer"] == "http://rauthy:8080/auth/v1"
        assert [c["username"] for c in ok_out["issued_credentials"]] == ["bob"]
        assert len(ok_out["issued_credentials"][0]["password"]) == 24
        assert "password_plain" not in (data_dir / "auth" / "rauthy" / "config.toml").read_text(encoding="utf-8")

        auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
        try:
            emails = auth_db.list_account_emails(auth_conn)
            assert {aid: rec.email for aid, rec in emails.items()} == {1: "owner@claire.org", 2: "alice@claire.org", 3: "bob@claire.org"}
            assert all(rec.source == "cutover" and rec.rauthy_synced for rec in emails.values())
            assert auth_db.list_admin_audit(auth_conn, limit=5)[0]["action"] == "auth.cutover"
        finally:
            auth_conn.close()

        # 4. After flipping OIDC-only env vars, internal-auth-status reports cutover_pending=False.
        monkeypatch.setenv("CLAIRE_AUTH_OIDC_ONLY", "1")
        monkeypatch.setenv("CLAIRE_OAUTH_ISSUER", "http://rauthy:8080/auth/v1")
        get_settings.cache_clear()
        assert cli.main(["internal-auth-status", "--json"]) == 0
        status_after = json.loads(capsys.readouterr().out)["data"]
        assert status_after["missing_email_count"] == 0
        assert status_after["unlinked_count"] == 0
        assert status_after["cutover_pending"] is False
    finally:
        get_settings.cache_clear()


def test_cli_internal_auth_cutover_autofills_activitypub_handle_emails(tmp_path: Path, monkeypatch, capsys):
    data_dir = tmp_path / "data"
    db_file = data_dir / "claire.db"
    _write_bootstrap_files(data_dir)
    backend = _FakeRauthyBackend()
    backend.add_user(user_id="usr-admin-pending", email=rauthy_ops.BOOTSTRAP_PENDING_EMAIL)

    db_conn = dbm.connect(db_file)
    dbm.init_db(db_conn)
    try:
        store = accounts_store.AccountStore(db_conn)
        store.complete_setup(1, username="owner_one", display_name="Owner One")
        accounts_store.create_member_account(db_conn, username="alice", display_name="Alice", db_path=db_file)
        accounts_store.create_member_account(db_conn, username="bob", display_name="Bob", db_path=db_file)
    finally:
        db_conn.close()

    monkeypatch.setenv("CLAIRE_DATA_DIR", str(data_dir))
    monkeypatch.setenv("CLAIRE_DB_PATH", str(db_file))
    monkeypatch.setenv("CLAIRE_FQDN", "claire.claire.org")
    monkeypatch.setenv("CLAIRE_ENVIRONMENT", "production")
    monkeypatch.setenv("CLAIRE_AUTH_OIDC_ONLY", "0")
    monkeypatch.setenv("CLAIRE_OAUTH_ISSUER", "")
    get_settings.cache_clear()
    monkeypatch.setattr(rauthy_ops.httpx, "Client", lambda **_kwargs: backend.client())

    try:
        # Dry-run with zero flags derives ActivityPub handle-format emails without touching Rauthy.
        assert cli.main(["internal-auth-cutover", "--dry-run", "--json"]) == 0
        dry_out = json.loads(capsys.readouterr().out)["data"]
        assert dry_out["cutover_ready"] is True
        assert dry_out["pending_accounts"] == []
        assert dry_out["would_provision"] == [
            {"account_id": 1, "username": "owner_one", "email": "owner_one@claire.claire.org", "derived_from_handle": True},
            {"account_id": 2, "username": "alice", "email": "alice@claire.claire.org", "derived_from_handle": True},
            {"account_id": 3, "username": "bob", "email": "bob@claire.claire.org", "derived_from_handle": True},
        ]
        assert len(backend.users) == 1

        # Zero-flag cutover fills all accounts from handle format, links identities, and scrubs plaintext secrets.
        assert cli.main(["internal-auth-cutover", "--scrub-secrets", "--json"]) == 0
        cut_out = json.loads(capsys.readouterr().out)["data"]
        assert cut_out["cutover_ready"] is True
        assert [(c["username"], c["email"]) for c in cut_out["issued_credentials"]] == [
            ("owner_one", "owner_one@claire.claire.org"),
            ("alice", "alice@claire.claire.org"),
            ("bob", "bob@claire.claire.org"),
        ]
        passwords = [c["password"] for c in cut_out["issued_credentials"]]
        assert len(set(passwords)) == 3
        assert all(len(pw) == 24 for pw in passwords)
        assert rauthy_ops.BOOTSTRAP_PENDING_EMAIL not in {u["email"] for u in backend.users}
        assert "password_plain" not in (data_dir / "auth" / "rauthy" / "config.toml").read_text(encoding="utf-8")

        auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
        try:
            emails = auth_db.list_account_emails(auth_conn)
            assert {aid: rec.email for aid, rec in emails.items()} == {
                1: "owner_one@claire.claire.org",
                2: "alice@claire.claire.org",
                3: "bob@claire.claire.org",
            }
            assert all(rec.source == "cutover" and rec.rauthy_synced for rec in emails.values())
            for aid in (1, 2, 3):
                assert auth_db.list_account_identities(auth_conn, account_id=aid)
        finally:
            auth_conn.close()
    finally:
        get_settings.cache_clear()


def test_cutover_mixed_override_and_ip_fallback_handle_email(tmp_path: Path):
    data_dir = tmp_path / "data"
    db_file = data_dir / "claire.db"
    _write_bootstrap_files(data_dir)
    backend = _FakeRauthyBackend()
    backend.add_user(user_id="usr-admin-pending", email=rauthy_ops.BOOTSTRAP_PENDING_EMAIL)

    db_conn = dbm.connect(db_file)
    dbm.init_db(db_conn)
    try:
        store = accounts_store.AccountStore(db_conn)
        store.complete_setup(1, username="owner_one", display_name="Owner One")
        accounts_store.create_member_account(db_conn, username="alice", display_name="Alice", db_path=db_file)
    finally:
        db_conn.close()

    client = backend.client()
    try:
        dry = rauthy_ops.cutover_existing_server(
            data_dir=data_dir,
            db_file=db_file,
            public_url="http://127.0.0.1:8081",
            admin_email="explicit.owner@claire.org",
            dry_run=True,
            http_client=client,
        )
        assert dry["cutover_ready"] is True
        assert dry["would_provision"] == [
            {"account_id": 1, "username": "owner_one", "email": "explicit.owner@claire.org", "derived_from_handle": False},
            {"account_id": 2, "username": "alice", "email": "alice@claire.local", "derived_from_handle": True},
        ]
    finally:
        client.close()


def test_bootstrap_rauthy_oidc_compatible_export(tmp_path: Path):
    data_dir = tmp_path / "data"
    _write_bootstrap_files(data_dir, admin_email="owner@example.test")
    backend = _FakeRauthyBackend(base_url="http://127.0.0.1:8080")
    backend.add_user(user_id="usr-admin", email="owner@example.test")
    env_file = tmp_path / ".env"
    env_file.write_text("# Keep comment\nCLAIRE_ENVIRONMENT=production\n", encoding="utf-8")
    fake_client = backend.client()
    try:
        summary = rauthy_ops.bootstrap_rauthy_oidc(
            data_dir=data_dir,
            rauthy_url="http://127.0.0.1:8080",
            public_url="https://claire.example.test",
            write_env=env_file,
            http_client=fake_client,
        )
        assert summary["issuer"] == "http://127.0.0.1:8080/auth/v1"
        assert summary["admin_email"] == "owner@example.test"
        assert "CLAIRE_AUTH_OIDC_ONLY=1" in env_file.read_text(encoding="utf-8")
    finally:
        fake_client.close()


def test_resolve_rauthy_internal_backchannel_url_matches_bootstrap_host(tmp_path: Path, monkeypatch):
    data_dir = tmp_path / "data"
    _write_bootstrap_files(data_dir)
    monkeypatch.delenv("CLAIRE_RAUTHY_INTERNAL_URL", raising=False)
    assert rauthy_ops.resolve_rauthy_internal_backchannel_url(data_dir, "https://auth.claire.org/auth/v1") is None

    monkeypatch.setenv("CLAIRE_RAUTHY_INTERNAL_URL", "http://rauthy:8080/auth/v1")
    assert rauthy_ops.resolve_rauthy_internal_backchannel_url(data_dir, "https://auth.claire.org/auth/v1") == "http://rauthy:8080"
    assert rauthy_ops.resolve_rauthy_internal_backchannel_url(data_dir, "https://accounts.google.com") is None
    assert rauthy_ops.resolve_rauthy_internal_backchannel_url(None, "https://auth.claire.org/auth/v1") is None


def test_oidc_client_and_resource_verifier_use_internal_backchannel():
    import asyncio
    from claire.api.oidc import OidcClient
    from claire.api.resource_server import ResourceServerVerifier

    seen_urls: list[str] = []
    public_issuer = "https://auth.claire.org/auth/v1"

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if request.url.path == "/auth/v1/.well-known/openid-configuration":
            return httpx.Response(
                200,
                json={
                    "issuer": public_issuer,
                    "authorization_endpoint": f"{public_issuer}/oidc/authorize",
                    "token_endpoint": f"{public_issuer}/oidc/token",
                    "jwks_uri": f"{public_issuer}/oidc/certs",
                },
            )
        if request.url.path == "/auth/v1/oidc/certs":
            return httpx.Response(200, json={"keys": []})
        if request.url.path == "/auth/v1/oidc/token":
            return httpx.Response(200, json={"access_token": "at", "id_token": "idt"})
        return httpx.Response(404, json={"error": "not_found"})

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as async_client:
            provider = auth_db.IdpProviderMeta(
                id="rauthy",
                type="oidc",
                display_name="Rauthy",
                client_id="claire",
                enabled=True,
                allow_signup=True,
                issuer=public_issuer,
            )
            oidc = OidcClient(provider, client_secret="sec", http_client=async_client, internal_base_url="http://rauthy:8080")
            auth_url = await oidc.create_authorization_url(
                redirect_uri="https://claire.org/auth/oidc/rauthy/callback",
                state="st1",
                nonce="nc1",
                code_challenge="ch1",
            )
            assert auth_url.startswith(f"{public_issuer}/oidc/authorize?")
            jwks = await oidc.get_jwks()
            assert jwks == {"keys": []}
            tok = await oidc.exchange_code(
                code="code1",
                redirect_uri="https://claire.org/auth/oidc/rauthy/callback",
                code_verifier="ver1",
            )
            assert tok["access_token"] == "at"

            verifier = ResourceServerVerifier(
                issuer=public_issuer,
                expected_audiences={"https://claire.org/mcp"},
                environment="production",
                http_client=async_client,
                internal_base_url="http://rauthy:8080",
            )
            r_jwks = await verifier.get_jwks()
            assert r_jwks == {"keys": []}

    asyncio.run(_run())
    assert seen_urls == [
        "http://rauthy:8080/auth/v1/.well-known/openid-configuration",
        "http://rauthy:8080/auth/v1/oidc/certs",
        "http://rauthy:8080/auth/v1/oidc/token",
        "http://rauthy:8080/auth/v1/.well-known/openid-configuration",
        "http://rauthy:8080/auth/v1/oidc/certs",
    ]


def test_sync_account_password_to_rauthy_and_policy_rejection(tmp_path: Path):
    data_dir = tmp_path / "data"
    _write_bootstrap_files(data_dir)
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
    backend = _FakeRauthyBackend()
    backend.add_user(
        user_id="usr-alice",
        email="alice@claire.org",
        given_name="Alice",
        family_name="Kim",
        language="ko",
        roles=["user", "editor"],
        groups=["user", "claire-admins"],
        enabled=True,
    )

    class _PasswordValidatingTransport(httpx.BaseTransport):
        def handle_request(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/auth/v1/users/usr-alice" and request.method == "PUT":
                payload = json.loads(request.content.decode("utf-8"))
                if payload.get("password") == "weakpassword!":
                    return httpx.Response(400, json={"error": "password_policy_violation"})
            return backend._handle(request)

    http_client = _REAL_HTTPX_CLIENT(transport=_PasswordValidatingTransport())
    try:
        auth_db.link_account_identity(auth_conn, iss="https://auth.claire.org/auth/v1", sub="usr-alice", account_id=2, provider_id="rauthy", created_account=False)
        assert rauthy_ops.has_rauthy_account_management(data_dir, auth_conn, 2) is True
        assert rauthy_ops.has_rauthy_account_management(data_dir, auth_conn, 99) is False

        assert rauthy_ops.sync_account_password_to_rauthy(data_dir=data_dir, auth_conn=auth_conn, account_id=2, new_password="StrongPassword2026!Ok", http_client=http_client) is True
        put_call = backend.put_user_calls[-1]
        assert put_call["password"] == "StrongPassword2026!Ok"
        assert put_call["email"] == "alice@claire.org"
        assert put_call["groups"] == ["user", "claire-admins"]
        assert put_call["roles"] == ["user", "editor"]

        with pytest.raises(rauthy_ops.RauthyOpsError) as exc:
            rauthy_ops.sync_account_password_to_rauthy(data_dir=data_dir, auth_conn=auth_conn, account_id=2, new_password="weakpassword!", http_client=http_client)
        assert exc.value.status_code == 400
        assert exc.value.code == "password_rejected"
    finally:
        http_client.close()
        auth_conn.close()


def test_sync_rauthy_branding_policy_and_generated_password(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    data_dir = tmp_path / "data"
    _write_bootstrap_files(data_dir)
    backend = _FakeRauthyBackend()
    http_client = backend.client()
    try:
        summary = rauthy_ops.sync_rauthy_branding_and_policy(data_dir=data_dir, rauthy_url="http://rauthy:8080", client_id="claire", http_client=http_client)
        assert summary["status"] == "ok"
        # A server without a recorded policy (first deployment) gets the default, and Claire records it.
        assert backend.password_policy == rauthy_ops.DEFAULT_RAUTHY_PASSWORD_POLICY
        assert backend.password_policy == {"length_min": auth_db.MIN_PASSWORD_LENGTH, "length_max": 128, "include_lower_case": 1, "include_upper_case": 1, "include_digits": 1, "include_special": 1, "valid_days": None, "not_recently_used": 2}
        assert summary["password_policy"] == rauthy_ops.DEFAULT_RAUTHY_PASSWORD_POLICY
        assert rauthy_ops.load_recorded_rauthy_password_policy(data_dir) == rauthy_ops.DEFAULT_RAUTHY_PASSWORD_POLICY
        assert set(backend.themes) == {"rauthy", "claire"}
        assert set(backend.logos) == {"rauthy", "claire"}
        assert set(backend.favicons) == {"rauthy", "claire"}
        assert backend.themes["claire"]["border_radius"] == rauthy_ops.CLAIRE_RAUTHY_THEME["border_radius"]
        assert b"claire-logo.png" in backend.logos["claire"]

        generated = rauthy_ops.generate_compliant_password(username="alice")
        auth_db.check_password_policy(generated, username="alice")
        assert any(ch.isupper() for ch in generated)
        assert any(ch.islower() for ch in generated)
        assert any(ch.isdigit() for ch in generated)
        assert any(ch in rauthy_ops._SAFE_PASSWORD_SYMBOLS for ch in generated)

        # The policy of the server administrator: a later sync gives the recorded policy again and does not go back to the default.
        admin_policy = {"length_min": 16, "length_max": 64, "include_lower_case": 2, "include_upper_case": 0, "include_digits": 3, "include_special": None, "valid_days": 90, "not_recently_used": 5}
        saved = rauthy_ops.set_rauthy_password_policy(data_dir=data_dir, policy=admin_policy, http_client=http_client)
        assert saved == {"length_min": 16, "length_max": 64, "include_lower_case": 2, "include_upper_case": None, "include_digits": 3, "include_special": None, "valid_days": 90, "not_recently_used": 5}
        assert backend.password_policy == saved
        strict = rauthy_ops.generate_compliant_password(username="alice", length=12, policy=saved)
        assert len(strict) == 16 and sum(ch.isdigit() for ch in strict) >= 3 and sum(ch.islower() for ch in strict) >= 2

        monkeypatch.setenv("CB_DATA_DIR", str(data_dir))
        monkeypatch.setenv("CLAIRE_DATA_DIR", str(data_dir))
        monkeypatch.setenv("CLAIRE_DB_PATH", str(data_dir / "claire.db"))
        get_settings.cache_clear()
        monkeypatch.setattr(rauthy_ops.httpx, "Client", lambda **_kwargs: backend.client())
        backend.password_policy = None
        assert cli.main(["internal-auth-sync", "--json"]) == 0
        out = json.loads(capsys.readouterr().out)
        assert backend.password_policy == saved
        assert out["data"]["password_policy"] == saved
        assert out["data"]["client_id"] == "claire"
        assert out["data"]["branding"]["themed_clients"] == ["rauthy", "claire"]
    finally:
        get_settings.cache_clear()
        http_client.close()


def test_rauthy_security_status_and_passkey_deletion(tmp_path: Path):
    data_dir = tmp_path / "data"
    _write_bootstrap_files(data_dir)
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
    backend = _FakeRauthyBackend()
    backend.add_user(user_id="usr-alice", email="alice@claire.org")
    backend.users[0]["webauthn_user_id"] = "wb-1"
    backend.passkeys["usr-alice"] = [
        {"name": "1Password Mac", "registered": 1700000000, "last_used": 1700000500, "user_verified": True},
        {"name": "YubiKey 5", "registered": 1700000100, "last_used": None, "user_verified": False},
    ]
    http_client = backend.client()
    try:
        not_linked = rauthy_ops.get_rauthy_account_security_status(data_dir=data_dir, auth_conn=auth_conn, account_id=2, oauth_issuer="https://auth.claire.org/auth/v1/", http_client=http_client)
        assert not_linked["available"] is False and not_linked["status"] == "not_linked"
        assert not_linked["account_url"] == "https://auth.claire.org/auth/v1/account"

        auth_db.link_account_identity(auth_conn, iss="https://auth.claire.org/auth/v1", sub="usr-alice", account_id=2, provider_id="rauthy", created_account=True)
        status = rauthy_ops.get_rauthy_account_security_status(data_dir=data_dir, auth_conn=auth_conn, account_id=2, oauth_issuer="https://auth.claire.org/auth/v1/", http_client=http_client)
        assert status["available"] is True and status["status"] == "ok"
        assert status["mfa_enabled"] is True and status["passkey_count"] == 2
        assert [p["name"] for p in status["passkeys"]] == ["1Password Mac", "YubiKey 5"]

        deleted = rauthy_ops.delete_rauthy_account_passkey(data_dir=data_dir, auth_conn=auth_conn, account_id=2, passkey_name="YubiKey 5", http_client=http_client)
        assert deleted == "YubiKey 5"
        assert [p["name"] for p in backend.passkeys["usr-alice"]] == ["1Password Mac"]

        with pytest.raises(rauthy_ops.RauthyOpsError) as missing_exc:
            rauthy_ops.delete_rauthy_account_passkey(data_dir=data_dir, auth_conn=auth_conn, account_id=2, passkey_name="MissingKey", http_client=http_client)
        assert missing_exc.value.status_code == 404 and missing_exc.value.code == "passkey_not_found"

        down_client = _REAL_HTTPX_CLIENT(transport=httpx.MockTransport(lambda _req: (_ for _ in ()).throw(httpx.ConnectError("down"))))
        try:
            degraded = rauthy_ops.get_rauthy_account_security_status(data_dir=data_dir, auth_conn=auth_conn, account_id=2, oauth_issuer="https://auth.claire.org/auth/v1/", http_client=down_client)
            assert degraded["available"] is True and degraded["status"] == "unavailable"
            assert degraded["account_url"] == "https://auth.claire.org/auth/v1/account"
        finally:
            down_client.close()
    finally:
        http_client.close()
        auth_conn.close()


def test_rauthy_jit_admin_role_and_user_list_hydration(tmp_path: Path):
    data_dir = tmp_path / "data"
    _write_bootstrap_files(data_dir)
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
    backend = _FakeRauthyBackend()
    backend.omit_roles_in_list = True
    backend.add_user(user_id="usr-owner", email="owner@claire.org", roles=["user", "rauthy_admin", "custom_role"], groups=["user", "claire-admins"])
    http_client = backend.client()
    try:
        # Upsert must hydrate roles/groups via GET /users/{id} rather than clobbering them to ["user"].
        api_client = rauthy_ops._RauthyApiClient(base_url=backend.base_url, api_key_name="claire-ops", api_key_secret="boot-secret", http_client=http_client)
        simple_list = api_client.must_api("GET", "/users")
        assert "roles" not in simple_list[0]
        upserted = rauthy_ops._upsert_rauthy_user(
            api_client,
            existing_user=simple_list[0],
            email="owner@claire.org",
            password=None,
            groups_to_ensure=("claire-admins",),
            roles_to_remove=(rauthy_ops.RAUTHY_ADMIN_ROLE,),
            default_given_name="Hana",
            default_family_name="Kim",
        )
        assert upserted["id"] == "usr-owner"
        assert "claire-admins" in backend.users[0]["groups"]
        assert "custom_role" in backend.users[0]["roles"]
        assert rauthy_ops.RAUTHY_ADMIN_ROLE not in backend.users[0]["roles"]

        # Unlinked account cannot receive JIT admin role.
        with pytest.raises(rauthy_ops.RauthyOpsError) as exc_unlinked:
            rauthy_ops.set_rauthy_account_admin_role(data_dir=data_dir, auth_conn=auth_conn, account_id=1, grant=True, http_client=http_client)
        assert exc_unlinked.value.code == "identity_not_linked"

        # Link account 1, then grant and revoke JIT rauthy_admin role while preserving unrelated roles.
        auth_db.link_account_identity(auth_conn, iss="https://auth.claire.org/auth/v1", sub="usr-owner", account_id=1, provider_id="rauthy", created_account=False)
        granted = rauthy_ops.set_rauthy_account_admin_role(data_dir=data_dir, auth_conn=auth_conn, account_id=1, grant=True, http_client=http_client)
        assert granted["rauthy_admin"] is True
        assert set(backend.users[0]["roles"]) == {"user", "custom_role", "rauthy_admin"}

        # Expired closed/expired gate triggers automatic role revocation during reconciliation.
        gate, _token = auth_db.create_rauthy_admin_gate(
            auth_conn,
            account_id=1,
            session_nonce="sess-1",
            rauthy_sub="usr-owner",
            ttl_seconds=1.0,
            now=100.0,
        )
        reconciled = rauthy_ops.reconcile_expired_rauthy_admin_roles(data_dir=data_dir, auth_conn=auth_conn, now=200.0, http_client=http_client)
        assert reconciled == 1
        assert rauthy_ops.RAUTHY_ADMIN_ROLE not in backend.users[0]["roles"]
        assert "custom_role" in backend.users[0]["roles"]
        assert auth_db.list_gates_pending_role_revocation(auth_conn, now=200.0) == []
        assert gate.id

        # If a newer gate is still active for the same Rauthy user, reconciliation keeps the role.
        _stale_gate, _ = auth_db.create_rauthy_admin_gate(auth_conn, account_id=1, session_nonce="sess-old", rauthy_sub="usr-owner", ttl_seconds=1.0, now=100.0)
        _active_gate, _ = auth_db.create_rauthy_admin_gate(auth_conn, account_id=1, session_nonce="sess-new", rauthy_sub="usr-owner", ttl_seconds=900.0, now=200.0)
        rauthy_ops.set_rauthy_account_admin_role(data_dir=data_dir, auth_conn=auth_conn, account_id=1, grant=True, http_client=http_client)
        reconciled2 = rauthy_ops.reconcile_expired_rauthy_admin_roles(data_dir=data_dir, auth_conn=auth_conn, now=250.0, http_client=http_client)
        assert reconciled2 == 0
        assert rauthy_ops.RAUTHY_ADMIN_ROLE in backend.users[0]["roles"]

        down_client = _REAL_HTTPX_CLIENT(transport=httpx.MockTransport(lambda _req: (_ for _ in ()).throw(httpx.ConnectError("down"))))
        try:
            with pytest.raises(rauthy_ops.RauthyOpsError) as exc_down:
                rauthy_ops.set_rauthy_account_admin_role(data_dir=data_dir, auth_conn=auth_conn, account_id=1, grant=True, http_client=down_client)
            assert exc_down.value.status_code == 503 and exc_down.value.code == "rauthy_unavailable"
        finally:
            down_client.close()
    finally:
        http_client.close()
        auth_conn.close()


def test_oidc_discovery_error_includes_sanitized_backchannel_url():
    import asyncio
    from claire.api.oidc import OidcClient, OidcDiscoveryError

    provider = auth_db.IdpProviderMeta(
        id="rauthy",
        type="oidc",
        display_name="Rauthy",
        client_id="claire",
        enabled=True,
        allow_signup=True,
        issuer="https://auth.claire.org/auth/v1",
    )

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _req: (_ for _ in ()).throw(httpx.ConnectError("Temporary failure in name resolution")))) as ac:
            client = OidcClient(provider, client_secret="sec", http_client=ac, internal_base_url="http://rauthy:8080")
            with pytest.raises(OidcDiscoveryError) as exc_info:
                await client.get_discovery_doc()
            assert "http://rauthy:8080/auth/v1/.well-known/openid-configuration" in str(exc_info.value)

    asyncio.run(_run())


@pytest.mark.parametrize(
    ("patch", "field"),
    [
        ({"length_min": 11}, "length_min"),
        ({"length_min": None}, "length_min"),
        ({"length_max": 129}, "length_max"),
        ({"length_min": 20, "length_max": 16}, "length_max"),
        ({"include_digits": 33}, "include_digits"),
        ({"include_special": -1}, "include_special"),
        ({"include_lower_case": "many"}, "include_lower_case"),
        ({"include_upper_case": True}, "include_upper_case"),
        ({"valid_days": 3651}, "valid_days"),
        ({"not_recently_used": 11}, "not_recently_used"),
        ({"length_min": 12, "length_max": 12, "include_lower_case": 5, "include_upper_case": 5, "include_digits": 2, "include_special": 1}, "length_max"),
    ],
)
def test_rauthy_password_policy_refuses_values_that_rauthy_or_a_password_cannot_obey(tmp_path: Path, patch: dict[str, Any], field: str):
    backend = _FakeRauthyBackend()
    data_dir = tmp_path / "data"
    _write_bootstrap_files(data_dir)
    http_client = backend.client()
    try:
        with pytest.raises(rauthy_ops.RauthyOpsError) as exc:
            rauthy_ops.set_rauthy_password_policy(data_dir=data_dir, policy={**rauthy_ops.DEFAULT_RAUTHY_PASSWORD_POLICY, **patch}, http_client=http_client)
    finally:
        http_client.close()
    assert (exc.value.code, exc.value.status_code, exc.value.field) == ("invalid_password_policy", 400, field)
    # A refused policy does not go to Rauthy and leaves no record.
    assert backend.password_policy is None
    assert rauthy_ops.load_recorded_rauthy_password_policy(data_dir) is None
