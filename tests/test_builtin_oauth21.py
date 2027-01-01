"""Integration and contract tests for built-in MCP OAuth 2.1 AS (BO2-BO4, BO7, BO9)."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient
from starlette.types import ASGIApp, Receive, Scope, Send

from claire.api import oauth, oauth_cimd
from claire.api.principal import ANONYMOUS, PRINCIPAL_STATE_KEY, Principal
from claire.api.security import CORSPolicyMiddleware, WebRuntimeConfig
from claire.store import accounts as accounts_store
from claire.store import db as dbm

PUBLIC_ORIGIN = "https://claire.example"


def _ensure_v64_schema(conn: sqlite3.Connection) -> None:
    """Ensure v64 OAuth columns exist when running pre-merge against v63 claire.db."""
    for tbl in ("oauth_codes", "oauth_pending_requests", "oauth_tokens", "oauth_device_codes"):
        cols = {row[1] for row in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
        if "resource" not in cols:
            conn.execute(f"ALTER TABLE {tbl} ADD COLUMN resource TEXT")
        if tbl in ("oauth_codes", "oauth_tokens") and "client_name" not in cols:
            conn.execute(f"ALTER TABLE {tbl} ADD COLUMN client_name TEXT")
    conn.commit()


def _install_premerge_store_shim(monkeypatch: pytest.MonkeyPatch) -> None:
    """Provide exact store-oauth v64 helper contracts when running before store-oauth merges."""
    if hasattr(dbm, "hash_oauth_secret"):
        return

    prefix = "sha256:"

    def hash_oauth_secret(raw: str) -> str:
        return prefix + hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def verify_oauth_secret(raw: str, stored: str | None) -> bool:
        if not raw or not stored or not stored.startswith(prefix):
            return False
        import hmac as _hmac

        return _hmac.compare_digest(hash_oauth_secret(raw), stored)

    def register_oauth_client(
        conn: sqlite3.Connection,
        client_name: str,
        redirect_uris: list[str],
        *,
        confidential: bool = False,
    ) -> dict[str, Any]:
        client_id = "cb_dcr_" + secrets.token_hex(16)
        raw_secret = secrets.token_urlsafe(32) if confidential else None
        secret_hash = hash_oauth_secret(raw_secret) if raw_secret is not None else None
        now = time.time()
        conn.execute(
            "INSERT INTO oauth_clients (client_id, client_secret, client_name, redirect_uris, created_at) VALUES (?, ?, ?, ?, ?)",
            (client_id, secret_hash, client_name, json.dumps(redirect_uris), now),
        )
        conn.commit()
        return {
            "client_id": client_id,
            "client_secret": raw_secret,
            "client_name": client_name,
            "redirect_uris": list(redirect_uris),
            "created_at": now,
        }

    def create_oauth_pending_request(
        conn: sqlite3.Connection,
        client_id: str,
        redirect_uri: str,
        code_challenge: str,
        code_challenge_method: str = "S256",
        scope: str = "readonly",
        state: str | None = None,
        *,
        client_name: str | None = None,
        account_id: int | None = None,
        resource: str | None = None,
        ttl: float = 600.0,
    ) -> str:
        _ensure_v64_schema(conn)
        tx_id = secrets.token_urlsafe(24)
        now = time.time()
        conn.execute(
            "INSERT INTO oauth_pending_requests (tx_id, client_id, client_name, redirect_uri, code_challenge, code_challenge_method, scope, resource, state, account_id, created_at, expires_at, consumed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)",
            (tx_id, client_id, client_name, redirect_uri, code_challenge, code_challenge_method, dbm.parse_oauth_scope(scope), resource, state, account_id, now, now + ttl),
        )
        conn.commit()
        return tx_id

    def get_oauth_pending_request(conn: sqlite3.Connection, tx_id: str) -> dict[str, Any] | None:
        _ensure_v64_schema(conn)
        row = conn.execute(
            "SELECT * FROM oauth_pending_requests WHERE tx_id=? AND expires_at>=? AND consumed_at IS NULL",
            (tx_id, time.time()),
        ).fetchone()
        return dict(row) if row is not None else None

    def consume_oauth_pending_request(conn: sqlite3.Connection, tx_id: str) -> dict[str, Any] | None:
        _ensure_v64_schema(conn)
        now = time.time()
        row = conn.execute(
            "SELECT * FROM oauth_pending_requests WHERE tx_id=? AND expires_at>=? AND consumed_at IS NULL",
            (tx_id, now),
        ).fetchone()
        if row is None:
            return None
        cur = conn.execute(
            "UPDATE oauth_pending_requests SET consumed_at=? WHERE tx_id=? AND consumed_at IS NULL",
            (now, tx_id),
        )
        conn.commit()
        return dict(row) if cur.rowcount == 1 else None

    def create_oauth_code(
        conn: sqlite3.Connection,
        client_id: str,
        redirect_uri: str,
        code_challenge: str,
        code_challenge_method: str = "S256",
        scope: str = "readonly",
        *,
        client_name: str | None = None,
        resource: str | None = None,
        account_id: int = dbm.ADMIN_ACCOUNT_ID,
        ttl: float = 300.0,
    ) -> str:
        _ensure_v64_schema(conn)
        raw_code = secrets.token_urlsafe(32)
        canonical_scope = dbm.parse_oauth_scope(scope)
        conn.execute(
            "INSERT INTO oauth_codes (code, client_id, client_name, redirect_uri, code_challenge, code_challenge_method, scope, granted_scope, resource, account_id, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (hash_oauth_secret(raw_code), client_id, client_name, redirect_uri, code_challenge, code_challenge_method, canonical_scope, canonical_scope, resource, int(account_id), time.time() + ttl),
        )
        conn.commit()
        return raw_code

    def consume_oauth_code(conn: sqlite3.Connection, code: str, client_id: str, redirect_uri: str) -> dict[str, Any] | None:
        _ensure_v64_schema(conn)
        digest = hash_oauth_secret(code)
        row = conn.execute(
            "SELECT * FROM oauth_codes WHERE code=? AND client_id=? AND redirect_uri=? AND expires_at>=?",
            (digest, client_id, redirect_uri, time.time()),
        ).fetchone()
        if row is None:
            return None
        cur = conn.execute("DELETE FROM oauth_codes WHERE code=?", (digest,))
        conn.commit()
        return dict(row) if cur.rowcount == 1 else None

    def create_oauth_token(
        conn: sqlite3.Connection,
        client_id: str,
        scope: str = "readonly",
        *,
        client_name: str | None = None,
        resource: str | None = None,
        account_id: int = dbm.ADMIN_ACCOUNT_ID,
        token_family_id: str | None = None,
        access_ttl: float = 3600.0,
        refresh_ttl: float = 30 * 86400.0,
    ) -> tuple[str, str]:
        _ensure_v64_schema(conn)
        raw_access = secrets.token_urlsafe(32)
        raw_refresh = secrets.token_urlsafe(32)
        family_id = token_family_id or secrets.token_hex(16)
        now = time.time()
        canonical_scope = dbm.parse_oauth_scope(scope)
        conn.execute(
            "INSERT INTO oauth_tokens (token, refresh_token, client_id, client_name, scope, granted_scope, resource, token_family_id, created_at, expires_at, refresh_expires_at, account_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (hash_oauth_secret(raw_access), hash_oauth_secret(raw_refresh), client_id, client_name, canonical_scope, canonical_scope, resource, family_id, now, now + access_ttl, now + refresh_ttl, int(account_id)),
        )
        conn.commit()
        return raw_access, raw_refresh

    def refresh_oauth_token(
        conn: sqlite3.Connection,
        refresh_token: str,
        client_id: str | None = None,
        *,
        requested_scope: str | None = None,
        expected_resource: str | None = None,
        access_ttl: float = 3600.0,
    ) -> tuple[str, str, str] | None:
        _ensure_v64_schema(conn)
        now = time.time()
        row = conn.execute("SELECT * FROM oauth_tokens WHERE refresh_token=?", (hash_oauth_secret(refresh_token),)).fetchone()
        if row is None:
            return None
        if client_id and str(row["client_id"]) != client_id:
            return None
        if row["rotated_at"] is not None:
            conn.execute("UPDATE oauth_tokens SET revoked_at=? WHERE token_family_id=? AND revoked_at IS NULL", (now, row["token_family_id"]))
            conn.commit()
            return None
        if row["revoked_at"] is not None or float(row["refresh_expires_at"] or 0) < now:
            return None
        if expected_resource is not None and row["resource"] and str(row["resource"]) != expected_resource:
            raise ValueError("invalid_target")
        base_scope = dbm.parse_oauth_scope(row["granted_scope"] or row["scope"] or "readonly")
        effective_scope = base_scope
        if requested_scope is not None:
            candidate = dbm.parse_oauth_scope(requested_scope)
            if not dbm.is_oauth_scope_subset(candidate, base_scope):
                raise ValueError("invalid_scope")
            effective_scope = candidate
        raw_access = secrets.token_urlsafe(32)
        raw_refresh = secrets.token_urlsafe(32)
        conn.execute("UPDATE oauth_tokens SET rotated_at=? WHERE token=?", (now, row["token"]))
        conn.execute(
            "INSERT INTO oauth_tokens (token, refresh_token, client_id, client_name, scope, granted_scope, resource, token_family_id, created_at, expires_at, refresh_expires_at, last_used_at, account_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (hash_oauth_secret(raw_access), hash_oauth_secret(raw_refresh), row["client_id"], row["client_name"], effective_scope, effective_scope, row["resource"], row["token_family_id"], now, now + access_ttl, row["refresh_expires_at"], now, row["account_id"]),
        )
        conn.commit()
        return raw_access, raw_refresh, effective_scope

    def revoke_oauth_token(conn: sqlite3.Connection, token: str, *, client_id: str | None = None) -> bool:
        _ensure_v64_schema(conn)
        digest = hash_oauth_secret(token)
        row = conn.execute("SELECT token, client_id, token_family_id FROM oauth_tokens WHERE token=? OR refresh_token=?", (digest, digest)).fetchone()
        if row is None:
            return False
        if client_id and str(row["client_id"]) != client_id:
            return False
        now = time.time()
        cur = conn.execute("UPDATE oauth_tokens SET revoked_at=? WHERE token_family_id=? AND revoked_at IS NULL", (now, row["token_family_id"]))
        conn.commit()
        return cur.rowcount > 0

    def _norm_user_code(raw: str) -> str:
        cleaned = re.sub(r"[^A-Za-z0-9]", "", str(raw or "").strip().upper())
        return f"{cleaned[:4]}-{cleaned[4:]}" if len(cleaned) == 8 else str(raw or "").strip().upper()

    def create_oauth_device_code(
        conn: sqlite3.Connection,
        client_id: str,
        scope: str = "readonly",
        *,
        client_name: str | None = None,
        resource: str | None = None,
        ttl: float = 600.0,
        interval: int = 5,
    ) -> dict[str, Any]:
        _ensure_v64_schema(conn)
        raw_dc = secrets.token_urlsafe(32)
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        chars = "".join(secrets.choice(alphabet) for _ in range(8))
        user_code = f"{chars[:4]}-{chars[4:]}"
        now = time.time()
        expires_at = now + ttl
        canonical_scope = dbm.parse_oauth_scope(scope)
        conn.execute(
            "INSERT INTO oauth_device_codes (device_code, user_code, client_id, client_name, scope, resource, status, account_id, interval, last_poll_at, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, 'pending', NULL, ?, NULL, ?, ?)",
            (hash_oauth_secret(raw_dc), user_code, client_id, client_name, canonical_scope, resource, int(interval), now, expires_at),
        )
        conn.commit()
        return {
            "device_code": raw_dc,
            "user_code": user_code,
            "client_id": client_id,
            "client_name": client_name,
            "scope": canonical_scope,
            "resource": resource,
            "interval": int(interval),
            "expires_in": int(ttl),
            "expires_at": expires_at,
        }

    def get_oauth_device_code_by_user_code(conn: sqlite3.Connection, user_code: str) -> dict[str, Any] | None:
        _ensure_v64_schema(conn)
        row = conn.execute("SELECT * FROM oauth_device_codes WHERE user_code=?", (_norm_user_code(user_code),)).fetchone()
        return dict(row) if row is not None else None

    def get_oauth_device_code(conn: sqlite3.Connection, device_code: str) -> dict[str, Any] | None:
        _ensure_v64_schema(conn)
        row = conn.execute("SELECT * FROM oauth_device_codes WHERE device_code=?", (hash_oauth_secret(device_code),)).fetchone()
        return dict(row) if row is not None else None

    def approve_oauth_device_code(conn: sqlite3.Connection, user_code: str, account_id: int) -> bool:
        _ensure_v64_schema(conn)
        cur = conn.execute(
            "UPDATE oauth_device_codes SET status='approved', account_id=? WHERE user_code=? AND status='pending' AND expires_at>=?",
            (int(account_id), _norm_user_code(user_code), time.time()),
        )
        conn.commit()
        return cur.rowcount == 1

    def deny_oauth_device_code(conn: sqlite3.Connection, user_code: str) -> bool:
        _ensure_v64_schema(conn)
        cur = conn.execute(
            "UPDATE oauth_device_codes SET status='denied' WHERE user_code=? AND status='pending' AND expires_at>=?",
            (_norm_user_code(user_code), time.time()),
        )
        conn.commit()
        return cur.rowcount == 1

    def touch_oauth_device_code_poll(conn: sqlite3.Connection, device_code: str, *, now: float | None = None, bump_interval: int | None = None) -> None:
        _ensure_v64_schema(conn)
        ts = time.time() if now is None else now
        digest = hash_oauth_secret(device_code)
        if bump_interval is not None:
            conn.execute("UPDATE oauth_device_codes SET last_poll_at=?, interval=? WHERE device_code=?", (ts, int(bump_interval), digest))
        else:
            conn.execute("UPDATE oauth_device_codes SET last_poll_at=? WHERE device_code=?", (ts, digest))
        conn.commit()

    def consume_oauth_device_code(conn: sqlite3.Connection, device_code: str) -> dict[str, Any] | None:
        _ensure_v64_schema(conn)
        digest = hash_oauth_secret(device_code)
        now = time.time()
        row = conn.execute("SELECT * FROM oauth_device_codes WHERE device_code=? AND status='approved' AND expires_at>=?", (digest, now)).fetchone()
        if row is None:
            return None
        cur = conn.execute("UPDATE oauth_device_codes SET status='consumed' WHERE device_code=? AND status='approved'", (digest,))
        conn.commit()
        return dict(row) if cur.rowcount == 1 else None

    def list_account_oauth_grants(conn: sqlite3.Connection, account_id: int) -> list[dict[str, Any]]:
        _ensure_v64_schema(conn)
        now = time.time()
        rows = conn.execute(
            "SELECT token_family_id, client_id, client_name, granted_scope, scope, resource, created_at, expires_at, refresh_expires_at, last_used_at FROM oauth_tokens WHERE account_id=? AND revoked_at IS NULL AND rotated_at IS NULL AND COALESCE(refresh_expires_at, expires_at)>=? ORDER BY created_at DESC",
            (int(account_id), now),
        ).fetchall()
        return [
            {
                "grant_id": str(r["token_family_id"]),
                "client_id": str(r["client_id"]),
                "client_name": str(r["client_name"] or r["client_id"]),
                "scope": str(r["granted_scope"] or r["scope"] or "readonly"),
                "resource": r["resource"],
                "created_at": r["created_at"],
                "expires_at": r["expires_at"],
                "refresh_expires_at": r["refresh_expires_at"],
                "last_used_at": r["last_used_at"],
            }
            for r in rows
        ]

    def revoke_account_oauth_grants(conn: sqlite3.Connection, account_id: int, *, grant_id: str | None = None, client_id: str | None = None) -> int:
        _ensure_v64_schema(conn)
        now = time.time()
        if grant_id is not None:
            cur = conn.execute("UPDATE oauth_tokens SET revoked_at=? WHERE account_id=? AND token_family_id=? AND revoked_at IS NULL", (now, int(account_id), grant_id))
        elif client_id is not None:
            cur = conn.execute("UPDATE oauth_tokens SET revoked_at=? WHERE account_id=? AND client_id=? AND revoked_at IS NULL", (now, int(account_id), client_id))
        else:
            cur = conn.execute("UPDATE oauth_tokens SET revoked_at=? WHERE account_id=? AND revoked_at IS NULL", (now, int(account_id)))
        conn.commit()
        return int(cur.rowcount)

    monkeypatch.setattr(dbm, "OAUTH_ACCESS_TOKEN_TTL", 3600.0, raising=False)
    monkeypatch.setattr(dbm, "OAUTH_REFRESH_TOKEN_TTL", 30 * 86400.0, raising=False)
    monkeypatch.setattr(dbm, "hash_oauth_secret", hash_oauth_secret, raising=False)
    monkeypatch.setattr(dbm, "verify_oauth_secret", verify_oauth_secret, raising=False)
    monkeypatch.setattr(dbm, "register_oauth_client", register_oauth_client, raising=False)
    monkeypatch.setattr(dbm, "create_oauth_pending_request", create_oauth_pending_request, raising=False)
    monkeypatch.setattr(dbm, "get_oauth_pending_request", get_oauth_pending_request, raising=False)
    monkeypatch.setattr(dbm, "consume_oauth_pending_request", consume_oauth_pending_request, raising=False)
    monkeypatch.setattr(dbm, "create_oauth_code", create_oauth_code, raising=False)
    monkeypatch.setattr(dbm, "consume_oauth_code", consume_oauth_code, raising=False)
    monkeypatch.setattr(dbm, "create_oauth_token", create_oauth_token, raising=False)
    monkeypatch.setattr(dbm, "refresh_oauth_token", refresh_oauth_token, raising=False)
    monkeypatch.setattr(dbm, "revoke_oauth_token", revoke_oauth_token, raising=False)
    monkeypatch.setattr(dbm, "create_oauth_device_code", create_oauth_device_code, raising=False)
    monkeypatch.setattr(dbm, "get_oauth_device_code_by_user_code", get_oauth_device_code_by_user_code, raising=False)
    monkeypatch.setattr(dbm, "get_oauth_device_code", get_oauth_device_code, raising=False)
    monkeypatch.setattr(dbm, "approve_oauth_device_code", approve_oauth_device_code, raising=False)
    monkeypatch.setattr(dbm, "deny_oauth_device_code", deny_oauth_device_code, raising=False)
    monkeypatch.setattr(dbm, "touch_oauth_device_code_poll", touch_oauth_device_code_poll, raising=False)
    monkeypatch.setattr(dbm, "consume_oauth_device_code", consume_oauth_device_code, raising=False)
    monkeypatch.setattr(dbm, "list_account_oauth_grants", list_account_oauth_grants, raising=False)
    monkeypatch.setattr(dbm, "revoke_account_oauth_grants", revoke_account_oauth_grants, raising=False)


@dataclass
class _StubSettings:
    db_file: Path
    data_dir: Path
    environment: str = "production"
    public_url: str = PUBLIC_ORIGIN
    telegram_bot_token: str = ""
    telegram_owner_chat_id: int = 0
    allowed_user_ids: tuple[int, ...] = ()
    site_name: str = "Claire Bible"


class _TestPrincipalMiddleware:
    """Attach cookie or bearer principal for isolated Starlette router testing."""

    def __init__(self, app: ASGIApp, config: WebRuntimeConfig) -> None:
        self.app = app
        self.config = config

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        state = scope.setdefault("state", {})
        principal = ANONYMOUS
        hdrs = {k.lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        auth_val = hdrs.get("authorization", "")
        conn = dbm.connect_existing(self.config.db_file)
        try:
            if auth_val.lower().startswith("bearer "):
                tok = auth_val[7:].strip()
                digest = dbm.hash_oauth_secret(tok) if hasattr(dbm, "hash_oauth_secret") else tok
                row = conn.execute("SELECT account_id, granted_scope, scope FROM oauth_tokens WHERE token=? AND revoked_at IS NULL AND rotated_at IS NULL", (digest,)).fetchone()
                if row is not None and row["account_id"] is not None:
                    acc = accounts_store.AccountStore(conn).get(int(row["account_id"]))
                    eff_scope = "write" if "write" in str(row["granted_scope"] or row["scope"]).split() else "readonly"
                    principal = Principal(scope=eff_scope, channel="bearer", account_id=acc.id, server_role=acc.role, credential_id="test_bearer")
            else:
                from claire.api.security import read_session_cookie

                _present, tok = read_session_cookie(scope, secure_cookie=self.config.secure_cookie)
                if tok and dbm.plausible_session_token(tok):
                    binding = accounts_store.validate_session_binding(conn, tok)
                    if binding is not None:
                        acc = accounts_store.AccountStore(conn).get(binding.account_id)
                        principal = Principal(scope="owner", channel="cookie", account_id=acc.id, server_role=acc.role, credential_id="test_cookie", authenticated_at=binding.authenticated_at)
        finally:
            conn.close()
        state[PRINCIPAL_STATE_KEY] = principal
        await self.app(scope, receive, send)


@pytest.fixture
def oauth_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    oauth_cimd.clear_cimd_cache()
    _install_premerge_store_shim(monkeypatch)

    db_file = tmp_path / "claire.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    _ensure_v64_schema(conn)
    accounts_store.AccountStore(conn).complete_setup(1, username="alice", display_name="Alice")
    session_token = accounts_store.create_account_session(conn, account_id=1, scope="owner")
    conn.close()

    settings = _StubSettings(db_file=db_file, data_dir=tmp_path)
    config = WebRuntimeConfig.from_settings(settings)

    starlette_app = Starlette(routes=oauth.build_oauth_routes())
    starlette_app.state.runtime_config = config
    starlette_app.state.settings = settings
    wrapped = CORSPolicyMiddleware(_TestPrincipalMiddleware(starlette_app, config), config)

    client = TestClient(wrapped, base_url=PUBLIC_ORIGIN)
    cookie_hdr = {"Cookie": f"__Host-claire_session={session_token}"}
    return {
        "client": client,
        "app": starlette_app,
        "db_file": db_file,
        "session_token": session_token,
        "cookie_hdr": cookie_hdr,
        "same_origin": {"Origin": PUBLIC_ORIGIN, "Sec-Fetch-Site": "same-origin", **cookie_hdr},
    }


def _pkce_pair() -> tuple[str, str]:
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
    return verifier, challenge


def test_discovery_metadata_and_resource_validation(oauth_env: dict[str, Any]) -> None:
    client: TestClient = oauth_env["client"]

    for path in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
        resp = client.get(path)
        assert resp.status_code == 200
        assert resp.headers.get("cache-control") == "public, max-age=3600"
        data = resp.json()
        assert data["resource"] == f"{PUBLIC_ORIGIN}/mcp"
        assert data["resource_name"] == "Claire Bible MCP"
        assert data["authorization_servers"] == [PUBLIC_ORIGIN]
        assert data["scopes_supported"] == ["readonly", "write"]
        assert client.head(path).status_code == 200

    as_resp = client.get("/.well-known/oauth-authorization-server")
    assert as_resp.status_code == 200
    assert as_resp.headers.get("cache-control") == "public, max-age=3600"
    as_data = as_resp.json()
    assert as_data["issuer"] == PUBLIC_ORIGIN
    assert as_data["client_id_metadata_document_supported"] is True
    assert as_data["authorization_response_iss_parameter_supported"] is True
    assert as_data["code_challenge_methods_supported"] == ["S256"]
    assert set(as_data["grant_types_supported"]) == {"authorization_code", "refresh_token", "urn:ietf:params:oauth:grant-type:device_code"}

    assert oauth.canonical_mcp_resource(PUBLIC_ORIGIN + "/") == f"{PUBLIC_ORIGIN}/mcp"
    assert oauth.normalize_and_validate_resource(None, PUBLIC_ORIGIN) == f"{PUBLIC_ORIGIN}/mcp"
    assert oauth.normalize_and_validate_resource(PUBLIC_ORIGIN, PUBLIC_ORIGIN) == f"{PUBLIC_ORIGIN}/mcp"
    assert oauth.normalize_and_validate_resource(f"{PUBLIC_ORIGIN}/mcp", PUBLIC_ORIGIN) == f"{PUBLIC_ORIGIN}/mcp"
    for bad in ("https://other.example/mcp", "/mcp", f"{PUBLIC_ORIGIN}/mcp#frag", f"{PUBLIC_ORIGIN}/mcp?x=1", [PUBLIC_ORIGIN, f"{PUBLIC_ORIGIN}/mcp"]):
        with pytest.raises(oauth.OAuthTargetError):
            oauth.normalize_and_validate_resource(bad, PUBLIC_ORIGIN)


def test_dcr_authorization_code_pkce_resource_and_refresh_replay(oauth_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    client: TestClient = oauth_env["client"]
    write_notices: list[tuple[int, str]] = []
    monkeypatch.setattr("claire.notifications.events.agent_write_grant", lambda _db, *, account_id, client: write_notices.append((account_id, client)))

    reg = client.post(
        "/oauth/register",
        json={"client_name": "Test Confidential Agent", "redirect_uris": ["https://agent.example/cb"], "token_endpoint_auth_method": "client_secret_post"},
    )
    assert reg.status_code == 201
    reg_data = reg.json()
    client_id = reg_data["client_id"]
    client_secret = reg_data["client_secret"]
    assert client_id.startswith("cb_dcr_")
    assert client_secret

    conn = dbm.connect_existing(oauth_env["db_file"], readonly=True)
    stored_client = dbm.get_oauth_client(conn, client_id)
    conn.close()
    assert stored_client is not None
    assert stored_client["client_secret"].startswith("sha256:")
    assert stored_client["client_secret"] != client_secret

    verifier, challenge = _pkce_pair()

    # Unauthenticated authorize redirects to /login?tx=... and sets oauth_tx cookie
    unauth = client.get(
        "/oauth/authorize",
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": "https://agent.example/cb",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "scope": "readonly write",
            "resource": PUBLIC_ORIGIN,
            "state": "st1",
        },
        follow_redirects=False,
    )
    assert unauth.status_code == 303
    assert unauth.headers["location"].startswith("/login?tx=")
    assert oauth.OAUTH_TX_COOKIE_NAME in unauth.cookies

    # Authenticated authorize renders consent page with CD2/CL6 write checkbox and no BO7/step-up controls
    auth_page = client.get(
        "/oauth/authorize",
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": "https://agent.example/cb",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "scope": "readonly write",
            "resource": f"{PUBLIC_ORIGIN}/mcp",
            "state": "st1",
        },
        headers=oauth_env["cookie_hdr"],
    )
    assert auth_page.status_code == 200
    assert "Test Confidential Agent" in auth_page.text
    assert client_id in auth_page.text
    assert "alice" in auth_page.text
    assert f"{PUBLIC_ORIGIN}/mcp" in auth_page.text
    assert 'name="write_choice" value="1"' in auth_page.text
    assert 'type="checkbox" name="grant_write" value="1" checked' in auth_page.text
    assert "step_up_password" not in auth_page.text
    assert "telegram-push" not in auth_page.text

    # Cross-origin POST rejected
    cross = client.post(
        "/oauth/authorize",
        data={"action": "approve", "client_id": client_id, "redirect_uri": "https://agent.example/cb", "code_challenge": challenge, "code_challenge_method": "S256", "scope": "readonly write", "resource": f"{PUBLIC_ORIGIN}/mcp"},
        headers={"Origin": "https://evil.example", **oauth_env["cookie_hdr"]},
        follow_redirects=False,
    )
    assert cross.status_code == 403

    # Same-origin approval emits RFC 9207 iss and write notification
    approved = client.post(
        "/oauth/authorize",
        data={"action": "approve", "client_id": client_id, "redirect_uri": "https://agent.example/cb", "code_challenge": challenge, "code_challenge_method": "S256", "scope": "readonly write", "resource": f"{PUBLIC_ORIGIN}/mcp", "state": "st1"},
        headers=oauth_env["same_origin"],
        follow_redirects=False,
    )
    assert approved.status_code == 302
    parsed_cb = urlsplit(approved.headers["location"])
    cb_qs = parse_qs(parsed_cb.query)
    assert cb_qs["iss"] == [PUBLIC_ORIGIN]
    assert cb_qs["state"] == ["st1"]
    code = cb_qs["code"][0]
    assert write_notices == [(1, "Test Confidential Agent")]

    # Raw code is not stored in SQLite
    conn = dbm.connect_existing(oauth_env["db_file"], readonly=True)
    raw_code_row = conn.execute("SELECT code FROM oauth_codes WHERE code=?", (code,)).fetchone()
    hashed_code_row = conn.execute("SELECT code, resource, client_name FROM oauth_codes WHERE code=?", (dbm.hash_oauth_secret(code),)).fetchone()
    conn.close()
    assert raw_code_row is None
    assert hashed_code_row is not None
    assert hashed_code_row["resource"] == f"{PUBLIC_ORIGIN}/mcp"

    # Mismatched resource on /oauth/token fails with invalid_target before consuming or after check
    bad_target = client.post(
        "/oauth/token",
        data={"grant_type": "authorization_code", "code": code, "client_id": client_id, "client_secret": client_secret, "redirect_uri": "https://agent.example/cb", "code_verifier": verifier, "resource": "https://wrong.example/mcp"},
    )
    assert bad_target.status_code == 400
    assert bad_target.json()["error"] == "invalid_target"

    # Valid token exchange
    tok_resp = client.post(
        "/oauth/token",
        data={"grant_type": "authorization_code", "code": code, "client_id": client_id, "client_secret": client_secret, "redirect_uri": "https://agent.example/cb", "code_verifier": verifier, "resource": f"{PUBLIC_ORIGIN}/mcp"},
    )
    assert tok_resp.status_code == 200
    tok_data = tok_resp.json()
    access1 = tok_data["access_token"]
    refresh1 = tok_data["refresh_token"]
    assert tok_data["token_type"] == "Bearer"
    assert tok_data["scope"] == "readonly write"

    # Tokens stored hashed in SQLite
    conn = dbm.connect_existing(oauth_env["db_file"], readonly=True)
    assert conn.execute("SELECT 1 FROM oauth_tokens WHERE token=?", (access1,)).fetchone() is None
    assert conn.execute("SELECT 1 FROM oauth_tokens WHERE token=?", (dbm.hash_oauth_secret(access1),)).fetchone() is not None
    conn.close()

    # Refresh token rotation + scope escalation rejection + replay family revocation
    esc_resp = client.post(
        "/oauth/token",
        data={"grant_type": "refresh_token", "refresh_token": refresh1, "client_id": client_id, "client_secret": client_secret, "scope": "admin"},
    )
    assert esc_resp.status_code == 400
    assert esc_resp.json()["error"] == "invalid_scope"

    ref_resp = client.post(
        "/oauth/token",
        data={"grant_type": "refresh_token", "refresh_token": refresh1, "client_id": client_id, "client_secret": client_secret, "scope": "readonly"},
    )
    assert ref_resp.status_code == 200
    ref_data = ref_resp.json()
    refresh2 = ref_data["refresh_token"]
    assert refresh2 != refresh1
    assert ref_data["scope"] == "readonly"

    # Replay of refresh1 revokes the whole family (including refresh2)
    replay_resp = client.post(
        "/oauth/token",
        data={"grant_type": "refresh_token", "refresh_token": refresh1, "client_id": client_id, "client_secret": client_secret},
    )
    assert replay_resp.status_code == 400
    assert replay_resp.json()["error"] == "invalid_grant"

    after_replay = client.post(
        "/oauth/token",
        data={"grant_type": "refresh_token", "refresh_token": refresh2, "client_id": client_id, "client_secret": client_secret},
    )
    assert after_replay.status_code == 400
    assert after_replay.json()["error"] == "invalid_grant"


def test_cimd_end_to_end_with_loopback_port_and_grant_revocation(oauth_env: dict[str, Any]) -> None:
    client: TestClient = oauth_env["client"]
    cimd_id = "https://claude.example/oauth/client-metadata.json"

    async def _fetcher(url: str):
        return (
            200,
            {"content-type": "application/json"},
            json.dumps(
                {
                    "client_id": url,
                    "client_name": "Claude Remote MCP",
                    "redirect_uris": ["http://127.0.0.1:4000/callback"],
                    "token_endpoint_auth_method": "none",
                }
            ).encode("utf-8"),
        )

    oauth_env["app"].state.cimd_fetcher = _fetcher
    verifier, challenge = _pkce_pair()

    # Non-HTTPS CIMD rejected
    bad_http = client.get(
        "/oauth/authorize",
        params={"response_type": "code", "client_id": "http://claude.example/meta.json", "redirect_uri": "http://127.0.0.1:54321/callback", "code_challenge": challenge, "code_challenge_method": "S256"},
        headers=oauth_env["cookie_hdr"],
    )
    assert bad_http.status_code == 400
    assert bad_http.json()["error"] == "invalid_client"

    # Valid CIMD with RFC 8252 dynamic loopback port
    consent = client.get(
        "/oauth/authorize",
        params={"response_type": "code", "client_id": cimd_id, "redirect_uri": "http://127.0.0.1:54321/callback", "code_challenge": challenge, "code_challenge_method": "S256", "scope": "readonly"},
        headers=oauth_env["cookie_hdr"],
    )
    assert consent.status_code == 200
    assert "Claude Remote MCP" in consent.text
    assert "https://claude.example" in consent.text

    approved = client.post(
        "/oauth/authorize",
        data={"action": "approve", "client_id": cimd_id, "redirect_uri": "http://127.0.0.1:54321/callback", "code_challenge": challenge, "code_challenge_method": "S256", "scope": "readonly", "resource": f"{PUBLIC_ORIGIN}/mcp"},
        headers=oauth_env["same_origin"],
        follow_redirects=False,
    )
    assert approved.status_code == 302
    code = parse_qs(urlsplit(approved.headers["location"]).query)["code"][0]

    tok = client.post(
        "/oauth/token",
        data={"grant_type": "authorization_code", "code": code, "client_id": cimd_id, "redirect_uri": "http://127.0.0.1:54321/callback", "code_verifier": verifier},
    )
    assert tok.status_code == 200
    access_token = tok.json()["access_token"]

    # Retired /api/me/oauth/grants returns 404; list and revoke via /api/v1/me/oauth/grants.
    assert client.get("/api/me/oauth/grants", headers=oauth_env["cookie_hdr"]).status_code == 404

    v1_grants = client.get("/api/v1/me/oauth/grants", headers=oauth_env["cookie_hdr"])
    assert v1_grants.status_code == 200
    grants = v1_grants.json()["grants"]
    assert len(grants) == 1
    assert grants[0]["client_id"] == cimd_id
    assert grants[0]["client_name"] == "Claude Remote MCP"
    assert grants[0]["resource"] == f"{PUBLIC_ORIGIN}/mcp"

    # Revoke via /api/v1/me/oauth/grants
    del_resp = client.delete(f"/api/v1/me/oauth/grants?grant_id={grants[0]['grant_id']}", headers=oauth_env["same_origin"])
    assert del_resp.status_code == 200
    assert del_resp.json() == {"ok": True, "revoked": 1}

    # RFC 7009 revoke returns 200 {}
    rev_resp = client.post("/oauth/revoke", data={"token": access_token, "client_id": cimd_id})
    assert rev_resp.status_code == 200
    assert rev_resp.json() == {}


def test_claude_code_cimd_localhost_free_port_gives_a_token_and_a_refusal_is_logged(oauth_env: dict[str, Any], caplog: pytest.LogCaptureFixture) -> None:
    """Claude Code and Claude Desktop register loopback redirect URIs without a port and send ``http://localhost:<free port>/callback``."""
    client: TestClient = oauth_env["client"]
    cimd_id = "https://claude.ai/oauth/claude-code-client-metadata"
    redirect_uri = "http://localhost:54321/callback"

    async def _fetcher(url: str):
        body = {"client_id": url, "client_name": "Claude Code", "client_uri": "https://claude.ai", "redirect_uris": ["http://localhost/callback", "http://127.0.0.1/callback"], "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"], "token_endpoint_auth_method": "none"}
        return 200, {"content-type": "application/json"}, json.dumps(body).encode("utf-8")

    oauth_env["app"].state.cimd_fetcher = _fetcher
    verifier, challenge = _pkce_pair()
    params = {"response_type": "code", "client_id": cimd_id, "redirect_uri": redirect_uri, "code_challenge": challenge, "code_challenge_method": "S256", "scope": "readonly write", "resource": f"{PUBLIC_ORIGIN}/mcp"}

    consent = client.get("/oauth/authorize", params=params, headers=oauth_env["cookie_hdr"])
    assert consent.status_code == 200
    assert "Claude Code" in consent.text

    approved = client.post("/oauth/authorize", data={"action": "approve", **params}, headers=oauth_env["same_origin"], follow_redirects=False)
    assert approved.status_code == 302
    location = urlsplit(approved.headers["location"])
    assert f"{location.scheme}://{location.netloc}{location.path}" == redirect_uri
    code = parse_qs(location.query)["code"][0]

    tok = client.post("/oauth/token", data={"grant_type": "authorization_code", "code": code, "client_id": cimd_id, "redirect_uri": redirect_uri, "code_verifier": verifier, "resource": f"{PUBLIC_ORIGIN}/mcp"})
    assert tok.status_code == 200
    assert tok.json()["access_token"]

    # A refused request leaves the OAuth error in the log, without the code challenge or the state.
    with caplog.at_level("INFO", logger="claire.api.oauth"):
        refused = client.get("/oauth/authorize", params={**params, "redirect_uri": "http://localhost:54321/other", "state": "secret-state"}, headers=oauth_env["cookie_hdr"])
    assert refused.status_code == 400
    lines = [rec.getMessage() for rec in caplog.records if rec.name == "claire.api.oauth" and rec.getMessage().startswith("oauth refusal")]
    assert len(lines) == 1
    assert "path=/oauth/authorize status=400 error=invalid_request description='redirect_uri mismatch'" in lines[0]
    assert f"client_id='{cimd_id}' redirect_origin=http://localhost:54321" in lines[0]
    assert "secret-state" not in lines[0] and challenge not in lines[0]


def test_rfc8628_device_flow_end_to_end(oauth_env: dict[str, Any]) -> None:
    client: TestClient = oauth_env["client"]
    reg = client.post("/oauth/register", json={"client_name": "Headless CLI", "redirect_uris": ["http://127.0.0.1:8080/cb"]})
    assert reg.status_code == 201
    client_id = reg.json()["client_id"]

    da = client.post("/oauth/device_authorization", data={"client_id": client_id, "scope": "readonly", "resource": PUBLIC_ORIGIN})
    assert da.status_code == 200
    da_data = da.json()
    device_code = da_data["device_code"]
    user_code = da_data["user_code"]
    assert da_data["verification_uri"] == f"{PUBLIC_ORIGIN}/device"

    pending = client.post("/oauth/token", data={"grant_type": "urn:ietf:params:oauth:grant-type:device_code", "device_code": device_code, "client_id": client_id})
    assert pending.status_code == 400
    assert pending.json()["error"] == "authorization_pending"

    slow = client.post("/oauth/token", data={"grant_type": "urn:ietf:params:oauth:grant-type:device_code", "device_code": device_code, "client_id": client_id})
    assert slow.status_code == 400
    assert slow.json()["error"] == "slow_down"

    unauth_dev = client.get(f"/device?user_code={user_code}", follow_redirects=False)
    assert unauth_dev.status_code == 303
    assert unauth_dev.headers["location"].startswith("/login?next=")

    dev_page = client.get(f"/device?user_code={user_code}", headers=oauth_env["cookie_hdr"])
    assert dev_page.status_code == 200
    assert "Headless CLI" in dev_page.text
    assert user_code in dev_page.text
    assert "step_up_password" not in dev_page.text

    approve = client.post("/device", data={"user_code": user_code, "action": "approve"}, headers=oauth_env["same_origin"])
    assert approve.status_code == 200

    tok = client.post("/oauth/token", data={"grant_type": "urn:ietf:params:oauth:grant-type:device_code", "device_code": device_code, "client_id": client_id})
    assert tok.status_code == 200
    assert tok.json()["token_type"] == "Bearer"
    assert tok.json()["scope"] == "readonly"


def test_authorize_deny_basic_auth_tx_handoff_and_suspended_account(oauth_env: dict[str, Any]) -> None:
    client: TestClient = oauth_env["client"]
    reg = client.post(
        "/oauth/register",
        json={"client_name": "Basic Client", "redirect_uris": ["https://basic.example/cb"], "token_endpoint_auth_method": "client_secret_basic"},
    )
    assert reg.status_code == 201
    client_id = reg.json()["client_id"]
    client_secret = reg.json()["client_secret"]
    verifier, challenge = _pkce_pair()

    # Deny emits access_denied + iss + state
    deny = client.post(
        "/oauth/authorize",
        data={"action": "deny", "client_id": client_id, "redirect_uri": "https://basic.example/cb", "state": "deny1"},
        headers=oauth_env["same_origin"],
        follow_redirects=False,
    )
    assert deny.status_code == 302
    deny_qs = parse_qs(urlsplit(deny.headers["location"]).query)
    assert deny_qs["error"] == ["access_denied"]
    assert deny_qs["state"] == ["deny1"]
    assert deny_qs["iss"] == [PUBLIC_ORIGIN]

    # Pending tx handoff with oauth_tx cookie
    unauth = client.get(
        "/oauth/authorize",
        params={"response_type": "code", "client_id": client_id, "redirect_uri": "https://basic.example/cb", "code_challenge": challenge, "code_challenge_method": "S256", "state": "txs"},
        follow_redirects=False,
    )
    tx_id = unauth.headers["location"].split("tx=", 1)[1]
    tx_cookie = unauth.cookies[oauth.OAUTH_TX_COOKIE_NAME]
    tx_headers = {"Cookie": f"__Host-claire_session={oauth_env['session_token']}; {oauth.OAUTH_TX_COOKIE_NAME}={tx_cookie}", "Origin": PUBLIC_ORIGIN, "Sec-Fetch-Site": "same-origin"}

    tx_get = client.get(f"/oauth/authorize?tx={tx_id}", headers=tx_headers)
    assert tx_get.status_code == 200
    assert "Basic Client" in tx_get.text

    tx_post = client.post("/oauth/authorize", data={"tx": tx_id, "action": "approve"}, headers=tx_headers, follow_redirects=False)
    assert tx_post.status_code == 302
    code = parse_qs(urlsplit(tx_post.headers["location"]).query)["code"][0]

    # Conflicting Basic header and body client_id fails 401 invalid_client
    basic_hdr = base64.b64encode(f"{client_id}:{client_secret}".encode("ascii")).decode("ascii")
    conflict = client.post(
        "/oauth/token",
        data={"grant_type": "authorization_code", "code": code, "client_id": "cb_dcr_other", "redirect_uri": "https://basic.example/cb", "code_verifier": verifier},
        headers={"Authorization": f"Basic {basic_hdr}"},
    )
    assert conflict.status_code == 401
    assert conflict.json()["error"] == "invalid_client"

    # Valid Basic auth succeeds
    ok_tok = client.post(
        "/oauth/token",
        data={"grant_type": "authorization_code", "code": code, "redirect_uri": "https://basic.example/cb", "code_verifier": verifier},
        headers={"Authorization": f"Basic {basic_hdr}"},
    )
    assert ok_tok.status_code == 200
    refresh_tok = ok_tok.json()["refresh_token"]

    # Cross-origin cookie grant revoke is 403; revoke_all succeeds
    cross_rev = client.post("/api/v1/me/oauth/grants", json={"revoke_all": True}, headers={"Origin": "https://evil.example", **oauth_env["cookie_hdr"]})
    assert cross_rev.status_code == 403

    all_rev = client.post("/api/v1/me/oauth/grants", json={"revoke_all": True}, headers=oauth_env["same_origin"])
    assert all_rev.status_code == 200
    assert all_rev.json() == {"ok": True, "revoked": 1}

    # Suspended account cannot exchange refresh token
    conn = dbm.connect_existing(oauth_env["db_file"])
    conn.execute("UPDATE accounts SET status='suspended' WHERE id=1")
    conn.commit()
    conn.close()
    susp_ref = client.post(
        "/oauth/token",
        data={"grant_type": "refresh_token", "refresh_token": refresh_tok},
        headers={"Authorization": f"Basic {basic_hdr}"},
    )
    assert susp_ref.status_code == 400
    assert susp_ref.json()["error"] == "invalid_grant"


def test_oauth_consent_grant_write_checkbox_and_scope_narrowing(oauth_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify CD2 / CL6 consent checkbox renders for write scope, clearing it issues readonly without write notice, and keeping/omitting marker preserves requested scope."""
    client: TestClient = oauth_env["client"]
    write_notices: list[tuple[int, str]] = []
    monkeypatch.setattr("claire.notifications.events.agent_write_grant", lambda _db, *, account_id, client: write_notices.append((account_id, client)))

    reg = client.post("/oauth/register", json={"client_name": "Chat Connector", "redirect_uris": ["https://chat.example/cb"]})
    assert reg.status_code == 201
    client_id = reg.json()["client_id"]
    verifier, challenge = _pkce_pair()

    # (a) Consent page renders grant_write checkbox only when write is requested.
    write_consent = client.get(
        "/oauth/authorize",
        params={"response_type": "code", "client_id": client_id, "redirect_uri": "https://chat.example/cb", "code_challenge": challenge, "code_challenge_method": "S256", "scope": "readonly write", "state": "cw"},
        headers=oauth_env["cookie_hdr"],
    )
    assert write_consent.status_code == 200
    assert 'name="write_choice" value="1"' in write_consent.text
    assert 'type="checkbox" name="grant_write" value="1" checked' in write_consent.text
    assert "Allow write access" in write_consent.text

    ro_consent = client.get(
        "/oauth/authorize",
        params={"response_type": "code", "client_id": client_id, "redirect_uri": "https://chat.example/cb", "code_challenge": challenge, "code_challenge_method": "S256", "scope": "readonly", "state": "cr"},
        headers=oauth_env["cookie_hdr"],
    )
    assert ro_consent.status_code == 200
    assert 'name="write_choice"' not in ro_consent.text
    assert 'name="grant_write"' not in ro_consent.text

    # (b) Clearing grant_write (write_choice=1, no grant_write) narrows scope to readonly and triggers NO write notification.
    narrowed = client.post(
        "/oauth/authorize",
        data={"action": "approve", "client_id": client_id, "redirect_uri": "https://chat.example/cb", "code_challenge": challenge, "code_challenge_method": "S256", "scope": "readonly write", "state": "narrow", "write_choice": "1"},
        headers=oauth_env["same_origin"],
        follow_redirects=False,
    )
    assert narrowed.status_code == 302
    assert write_notices == []
    narrow_code = parse_qs(urlsplit(narrowed.headers["location"]).query)["code"][0]
    narrow_tok = client.post(
        "/oauth/token",
        data={"grant_type": "authorization_code", "code": narrow_code, "client_id": client_id, "redirect_uri": "https://chat.example/cb", "code_verifier": verifier},
    )
    assert narrow_tok.status_code == 200
    assert narrow_tok.json()["scope"] == "readonly"
    escalate = client.post(
        "/oauth/token",
        data={"grant_type": "refresh_token", "refresh_token": narrow_tok.json()["refresh_token"], "client_id": client_id, "scope": "readonly write"},
    )
    assert escalate.status_code == 400
    assert escalate.json()["error"] == "invalid_scope"

    # (b2) Pending tx flow with cleared grant_write also narrows scope to readonly and skips write notification.
    unauth = client.get(
        "/oauth/authorize",
        params={"response_type": "code", "client_id": client_id, "redirect_uri": "https://chat.example/cb", "code_challenge": challenge, "code_challenge_method": "S256", "scope": "readonly write", "state": "txnarrow"},
        follow_redirects=False,
    )
    tx_id = unauth.headers["location"].split("tx=", 1)[1]
    tx_cookie = unauth.cookies[oauth.OAUTH_TX_COOKIE_NAME]
    tx_headers = {"Cookie": f"__Host-claire_session={oauth_env['session_token']}; {oauth.OAUTH_TX_COOKIE_NAME}={tx_cookie}", "Origin": PUBLIC_ORIGIN, "Sec-Fetch-Site": "same-origin"}
    tx_narrow = client.post("/oauth/authorize", data={"tx": tx_id, "action": "approve", "write_choice": "1"}, headers=tx_headers, follow_redirects=False)
    assert tx_narrow.status_code == 302
    assert write_notices == []
    tx_code = parse_qs(urlsplit(tx_narrow.headers["location"]).query)["code"][0]
    tx_tok = client.post(
        "/oauth/token",
        data={"grant_type": "authorization_code", "code": tx_code, "client_id": client_id, "redirect_uri": "https://chat.example/cb", "code_verifier": verifier},
    )
    assert tx_tok.status_code == 200
    assert tx_tok.json()["scope"] == "readonly"

    # (c) Leaving grant_write=1 or omitting write_choice keeps requested scope and emits write notification.
    kept = client.post(
        "/oauth/authorize",
        data={"action": "approve", "client_id": client_id, "redirect_uri": "https://chat.example/cb", "code_challenge": challenge, "code_challenge_method": "S256", "scope": "readonly write", "state": "kept", "write_choice": "1", "grant_write": "1"},
        headers=oauth_env["same_origin"],
        follow_redirects=False,
    )
    assert kept.status_code == 302
    assert write_notices == [(1, "Chat Connector")]
    kept_code = parse_qs(urlsplit(kept.headers["location"]).query)["code"][0]
    kept_tok = client.post(
        "/oauth/token",
        data={"grant_type": "authorization_code", "code": kept_code, "client_id": client_id, "redirect_uri": "https://chat.example/cb", "code_verifier": verifier},
    )
    assert kept_tok.status_code == 200
    assert kept_tok.json()["scope"] == "readonly write"

    no_marker = client.post(
        "/oauth/authorize",
        data={"action": "approve", "client_id": client_id, "redirect_uri": "https://chat.example/cb", "code_challenge": challenge, "code_challenge_method": "S256", "scope": "write", "state": "nomarker"},
        headers=oauth_env["same_origin"],
        follow_redirects=False,
    )
    assert no_marker.status_code == 302
    assert write_notices == [(1, "Chat Connector"), (1, "Chat Connector")]
    nm_code = parse_qs(urlsplit(no_marker.headers["location"]).query)["code"][0]
    nm_tok = client.post(
        "/oauth/token",
        data={"grant_type": "authorization_code", "code": nm_code, "client_id": client_id, "redirect_uri": "https://chat.example/cb", "code_verifier": verifier},
    )
    assert nm_tok.status_code == 200
    assert nm_tok.json()["scope"] == "write"


def test_custom_site_name_branding_in_prm_consent_device_and_notify(oauth_env: dict[str, Any]) -> None:
    from claire.i18n import t, use_locale

    app: Starlette = oauth_env["app"]
    client: TestClient = oauth_env["client"]
    settings = app.state.settings
    settings.site_name = "  Acme Knowledge  "
    app.state.runtime_config = WebRuntimeConfig.from_settings(settings)
    assert app.state.runtime_config.site_name == "Acme Knowledge"

    for path in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
        prm = client.get(path)
        assert prm.status_code == 200
        assert prm.json()["resource_name"] == "Acme Knowledge MCP"

    reg = client.post(
        "/oauth/register",
        json={"client_name": "Demo Client", "redirect_uris": ["https://demo.example/cb"], "token_endpoint_auth_method": "none"},
    )
    assert reg.status_code == 201
    client_id = reg.json()["client_id"]
    _verifier, challenge = _pkce_pair()

    consent = client.get(
        "/oauth/authorize",
        params={"response_type": "code", "client_id": client_id, "redirect_uri": "https://demo.example/cb", "code_challenge": challenge, "code_challenge_method": "S256", "scope": "readonly", "state": "s1"},
        headers=oauth_env["cookie_hdr"],
    )
    assert consent.status_code == 200
    assert "<title>Authorize Application · Acme Knowledge</title>" in consent.text
    assert 'alt="Acme Knowledge"' in consent.text
    assert "Acme Knowledge did not verify this client." in consent.text
    assert "{server}" not in consent.text

    with use_locale("ko"):
        consent_ko = client.get(
            "/oauth/authorize",
            params={"response_type": "code", "client_id": client_id, "redirect_uri": "https://demo.example/cb", "code_challenge": challenge, "code_challenge_method": "S256", "scope": "readonly", "state": "s2"},
            headers=oauth_env["cookie_hdr"],
        )
    assert consent_ko.status_code == 200
    assert "<title>앱 연결 승인 · Acme Knowledge</title>" in consent_ko.text
    assert "Acme Knowledge에서 확인하지 않은 클라이언트입니다." in consent_ko.text
    assert "{server}" not in consent_ko.text

    device_page = client.get("/device", headers=oauth_env["cookie_hdr"])
    assert device_page.status_code == 200
    assert "<title>Device Authorization · Acme Knowledge</title>" in device_page.text
    assert 'alt="Acme Knowledge"' in device_page.text
    assert "{server}" not in device_page.text

    assert "Acme Knowledge MCP connection approval request" in t("notify.oauth.request", locale="en", server="Acme Knowledge", client="Claude")
    assert "Acme Knowledge MCP 연결 승인 요청" in t("notify.oauth.request", locale="ko", server="Acme Knowledge", client="Claude")
    assert "{server}" not in t("notify.oauth.request", locale="en", server="Acme Knowledge", client="Claude")
    assert "{server}" not in t("notify.oauth.request", locale="ko", server="Acme Knowledge", client="Claude")
