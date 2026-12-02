"""Unit tests for claire.db schema v64 OAuth migration, hashing, resource binding, and store interfaces."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest

from claire.ops import graph_bundle
from claire.store import accounts as accounts_store
from claire.store import db as dbm


def _make_pre_v64_db(db_path: Path) -> None:
    """Create a synthetic v63 SQLite database with legacy unhashed OAuth rows and inert tables."""
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        INSERT INTO meta (key, value) VALUES ('schema_version', '63');
        INSERT INTO meta (key, value) VALUES ('schema_lineage', 'claire-bible/common');
        CREATE TABLE knowledge_bases (id INTEGER PRIMARY KEY, seq INTEGER UNIQUE, label TEXT NOT NULL, description TEXT DEFAULT '', icon TEXT DEFAULT '📁', db_path TEXT DEFAULT '', is_personal INTEGER DEFAULT 0, is_public INTEGER DEFAULT 1, default_focus TEXT DEFAULT '', fqdn TEXT DEFAULT '', ga_measurement_id TEXT DEFAULT '', sorcerer TEXT DEFAULT '', presentation_enabled INTEGER DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL);
        CREATE TABLE accounts (id INTEGER PRIMARY KEY, public_id INTEGER UNIQUE, username TEXT UNIQUE, role TEXT NOT NULL DEFAULT 'user', status TEXT NOT NULL DEFAULT 'active', display_name TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL DEFAULT 0, updated_at REAL NOT NULL DEFAULT 0, profile_public INTEGER NOT NULL DEFAULT 0, summary TEXT NOT NULL DEFAULT '', personal_source_public INTEGER NOT NULL DEFAULT 1, preferred_languages TEXT, time_zone TEXT, time_zone_seen TEXT, entity_language TEXT);
        INSERT INTO accounts (id, public_id, username, role, status, display_name) VALUES (1, 1001, 'admin', 'admin', 'active', 'Admin');
        CREATE TABLE oauth_clients (client_id TEXT PRIMARY KEY, client_secret TEXT, client_name TEXT, redirect_uris TEXT NOT NULL, created_at REAL NOT NULL);
        CREATE TABLE oauth_codes (code TEXT PRIMARY KEY, client_id TEXT NOT NULL, redirect_uri TEXT NOT NULL, code_challenge TEXT NOT NULL, code_challenge_method TEXT DEFAULT 'S256', scope TEXT DEFAULT 'readonly', granted_scope TEXT DEFAULT 'readonly', expires_at REAL NOT NULL, account_id INTEGER);
        CREATE TABLE oauth_tokens (token TEXT PRIMARY KEY, refresh_token TEXT UNIQUE, client_id TEXT NOT NULL, scope TEXT DEFAULT 'readonly', granted_scope TEXT DEFAULT 'readonly', token_family_id TEXT, created_at REAL NOT NULL, expires_at REAL NOT NULL, refresh_expires_at REAL, rotated_at REAL, revoked_at REAL, last_used_at REAL, account_id INTEGER);
        CREATE TABLE oauth_pending_requests (tx_id TEXT PRIMARY KEY, client_id TEXT NOT NULL, client_name TEXT, redirect_uri TEXT NOT NULL, code_challenge TEXT NOT NULL, code_challenge_method TEXT NOT NULL DEFAULT 'S256', scope TEXT NOT NULL DEFAULT 'readonly', state TEXT, account_id INTEGER, created_at REAL NOT NULL, expires_at REAL NOT NULL, consumed_at REAL);
        CREATE TABLE oauth_device_codes (device_code TEXT PRIMARY KEY, user_code TEXT UNIQUE NOT NULL, client_id TEXT NOT NULL, client_name TEXT, scope TEXT NOT NULL DEFAULT 'readonly', status TEXT NOT NULL DEFAULT 'pending', account_id INTEGER, interval INTEGER NOT NULL DEFAULT 5, last_poll_at REAL, created_at REAL NOT NULL, expires_at REAL NOT NULL);
        CREATE TABLE authorized_mcp_clients (account_id INTEGER NOT NULL, client_id TEXT NOT NULL, display_name TEXT NOT NULL, approved_max_scope TEXT NOT NULL, status TEXT NOT NULL, first_seen_at REAL NOT NULL, last_seen_at REAL NOT NULL, revoked_at REAL, PRIMARY KEY (account_id, client_id));
        """
    )
    now = time.time()
    conn.execute("INSERT INTO oauth_codes (code, client_id, redirect_uri, code_challenge, expires_at, account_id) VALUES ('raw-code-1', 'c1', 'https://c.example/cb', 'ch', ?, 1)", (now + 300,))
    conn.execute("INSERT INTO oauth_pending_requests (tx_id, client_id, redirect_uri, code_challenge, created_at, expires_at) VALUES ('raw-tx-1', 'c1', 'https://c.example/cb', 'ch', ?, ?)", (now, now + 300))
    conn.execute("INSERT INTO oauth_device_codes (device_code, user_code, client_id, created_at, expires_at) VALUES ('raw-dev-1', 'ABCD-EFGH', 'c1', ?, ?)", (now, now + 300))
    conn.execute("INSERT INTO oauth_tokens (token, refresh_token, client_id, token_family_id, created_at, expires_at, account_id) VALUES ('raw-access-1', 'raw-refresh-1', 'c1', 'fam-raw', ?, ?, 1)", (now, now + 3600))
    conn.execute("INSERT INTO authorized_mcp_clients (account_id, client_id, display_name, approved_max_scope, status, first_seen_at, last_seen_at) VALUES (1, 'https://client.example/meta.json', 'Client', 'readonly', 'active', ?, ?)", (now, now))
    conn.commit()
    conn.close()


def test_v63_to_v64_migration_and_idempotency(tmp_path: Path) -> None:
    """Verify v64 adds resource and client_name columns, cleans legacy unhashed rows, keeps inert tables, and is idempotent."""
    db_path = tmp_path / "claire.db"
    _make_pre_v64_db(db_path)

    # Initialize a fresh DB to verify schema_version 64, then downgrade it to v63 layout and re-upgrade via init_db.
    full_path = tmp_path / "full.db"
    full_conn = dbm.connect(str(full_path))
    try:
        dbm.init_db(full_conn)
        assert dbm.stored_schema_version(full_conn) == dbm.SCHEMA_VERSION >= 64
        full_conn.execute("UPDATE meta SET value='63' WHERE key='schema_version'")
        for tbl in ("oauth_codes", "oauth_pending_requests", "oauth_tokens", "oauth_device_codes"):
            full_conn.execute(f"ALTER TABLE {tbl} DROP COLUMN resource")
        for tbl in ("oauth_codes", "oauth_tokens"):
            full_conn.execute(f"ALTER TABLE {tbl} DROP COLUMN client_name")
        now = time.time()
        full_conn.execute("INSERT INTO oauth_codes (code, client_id, redirect_uri, code_challenge, expires_at, account_id) VALUES ('raw-code', 'c1', 'https://c.example/cb', 'ch', ?, 1)", (now + 300,))
        full_conn.execute("INSERT INTO oauth_tokens (token, refresh_token, client_id, token_family_id, created_at, expires_at, account_id) VALUES ('raw-tok', 'raw-ref', 'c1', 'fam-1', ?, ?, 1)", (now, now + 3600))
        full_conn.commit()
    finally:
        full_conn.close()

    upgraded = dbm.connect(str(full_path))
    try:
        dbm.init_db(upgraded)
        assert dbm.stored_schema_version(upgraded) == dbm.SCHEMA_VERSION >= 64
        assert upgraded.execute("SELECT COUNT(*) FROM oauth_codes").fetchone()[0] == 0
        rev_row = upgraded.execute("SELECT revoked_at FROM oauth_tokens WHERE token='raw-tok'").fetchone()
        assert rev_row is not None and rev_row["revoked_at"] is not None
    finally:
        upgraded.close()

    # Run _migrate_v64_oauth_resource_and_hash directly on the minimal v63 DB and test full init_db upgrade.
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        dbm._migrate_v64_oauth_resource_and_hash(conn)
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM oauth_codes").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM oauth_pending_requests").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM oauth_device_codes").fetchone()[0] == 0
        tok_row = conn.execute("SELECT revoked_at FROM oauth_tokens WHERE token='raw-access-1'").fetchone()
        assert tok_row is not None and tok_row["revoked_at"] is not None
        assert conn.execute("SELECT COUNT(*) FROM authorized_mcp_clients").fetchone()[0] == 1
        for tbl in ("oauth_codes", "oauth_pending_requests", "oauth_tokens", "oauth_device_codes"):
            cols = {r[1] for r in conn.execute(f"PRAGMA table_info({tbl})")}
            assert "resource" in cols
        for tbl in ("oauth_codes", "oauth_tokens"):
            cols = {r[1] for r in conn.execute(f"PRAGMA table_info({tbl})")}
            assert "client_name" in cols

        # Insert valid hashed v64 records and run migration again to verify idempotency.
        access_tok, _refresh_tok = dbm.create_oauth_token(conn, "c1", "readonly", client_name="App", resource="https://claire.example/mcp", account_id=1)
        tx_id = dbm.create_oauth_pending_request(conn, "c1", "https://c.example/cb", "ch", client_name="App", resource="https://claire.example/mcp")
        code = dbm.create_oauth_code(conn, "c1", "https://c.example/cb", "ch", client_name="App", resource="https://claire.example/mcp", account_id=1)
        dev = dbm.create_oauth_device_code(conn, "c1", "readonly", client_name="App", resource="https://claire.example/mcp")

        dbm._migrate_v64_oauth_resource_and_hash(conn)
        conn.commit()
        assert dbm.validate_oauth_token(conn, access_tok, expected_resource="https://claire.example/mcp") == "readonly"
        assert dbm.get_oauth_pending_request(conn, tx_id) is not None
        assert dbm.consume_oauth_code(conn, code, "c1", "https://c.example/cb") is not None
        assert dbm.get_oauth_device_code(conn, dev["device_code"]) is not None
    finally:
        conn.close()


def test_oauth_secret_hashing_and_dcr_client_storage(tmp_path: Path) -> None:
    """Verify SHA-256 secret hashing, constant-time verification, and DCR client secret storage."""
    conn = dbm.connect(str(tmp_path / "claire.db"))
    try:
        dbm.init_db(conn)
        digest = dbm.hash_oauth_secret("secret-value")
        assert digest.startswith("sha256:")
        assert len(digest) == len("sha256:") + 64
        assert dbm.verify_oauth_secret("secret-value", digest) is True
        assert dbm.verify_oauth_secret("wrong-value", digest) is False
        assert dbm.verify_oauth_secret(digest, digest) is False
        assert dbm.verify_oauth_secret("secret-value", "secret-value") is False
        assert dbm.verify_oauth_secret("", digest) is False

        pub_client = dbm.register_oauth_client(conn, "Public MCP", ["https://client.example/cb"], confidential=False)
        assert pub_client["client_id"].startswith("cb_dcr_")
        assert pub_client["client_secret"] is None
        stored_pub = dbm.get_oauth_client(conn, pub_client["client_id"])
        assert stored_pub is not None and stored_pub["client_secret"] is None

        conf_client = dbm.register_oauth_client(conn, "Conf MCP", ["http://127.0.0.1:8080/cb"], confidential=True)
        assert conf_client["client_id"].startswith("cb_dcr_")
        raw_secret = conf_client["client_secret"]
        assert isinstance(raw_secret, str) and len(raw_secret) >= 20
        stored_conf = dbm.get_oauth_client(conn, conf_client["client_id"])
        assert stored_conf is not None
        assert stored_conf["client_secret"] != raw_secret
        assert str(stored_conf["client_secret"]).startswith("sha256:")
        assert dbm.verify_oauth_secret(raw_secret, stored_conf["client_secret"]) is True
        assert dbm.verify_oauth_secret("bad-secret", stored_conf["client_secret"]) is False
    finally:
        conn.close()


def test_oauth_token_lifecycle_resource_binding_and_account_store(tmp_path: Path) -> None:
    """Verify hashed DB persistence across pending tx, auth code, token rotation, replay revocation, and accounts.validate_oauth_binding."""
    conn = dbm.connect(str(tmp_path / "claire.db"))
    try:
        dbm.init_db(conn)
        store = accounts_store.AccountStore(conn)
        alice = store.create_member(username="alice", display_name="Alice")
        target = "https://claire.example/mcp"
        other_target = "https://other.example/mcp"

        # Pending request lifecycle stores sha256 digest and binds resource.
        tx_id = dbm.create_oauth_pending_request(conn, "https://client.example/meta.json", "https://client.example/cb", "challenge-1", scope="write", state="st-1", client_name="Example Client", resource=target)
        raw_tx_rows = conn.execute("SELECT tx_id FROM oauth_pending_requests").fetchall()
        assert len(raw_tx_rows) == 1 and str(raw_tx_rows[0]["tx_id"]).startswith("sha256:") and raw_tx_rows[0]["tx_id"] != tx_id
        assert dbm.bind_oauth_pending_request_account(conn, tx_id, alice.id) is True
        pending = dbm.get_oauth_pending_request(conn, tx_id)
        assert pending is not None and pending["account_id"] == alice.id and pending["resource"] == target
        consumed_tx = dbm.consume_oauth_pending_request(conn, tx_id)
        assert consumed_tx is not None and consumed_tx["tx_id"] == tx_id
        assert dbm.consume_oauth_pending_request(conn, tx_id) is None

        # Auth code stores sha256 digest and preserves client_name and resource.
        code = dbm.create_oauth_code(conn, "https://client.example/meta.json", "https://client.example/cb", "challenge-1", scope="write", client_name="Example Client", resource=target, account_id=alice.id)
        raw_code_rows = conn.execute("SELECT code FROM oauth_codes").fetchall()
        assert len(raw_code_rows) == 1 and str(raw_code_rows[0]["code"]).startswith("sha256:") and raw_code_rows[0]["code"] != code
        code_data = dbm.consume_oauth_code(conn, code, "https://client.example/meta.json", "https://client.example/cb")
        assert code_data is not None and code_data["client_name"] == "Example Client" and code_data["resource"] == target
        assert dbm.consume_oauth_code(conn, code, "https://client.example/meta.json", "https://client.example/cb") is None

        # Token issuance stores sha256 digests and enforces resource in validate_oauth_token and validate_oauth_binding.
        access_tok, refresh_tok = dbm.create_oauth_token(conn, "https://client.example/meta.json", "write", client_name="Example Client", resource=target, account_id=alice.id)
        tok_row = conn.execute("SELECT token, refresh_token FROM oauth_tokens WHERE account_id=?", (alice.id,)).fetchone()
        assert tok_row is not None
        assert str(tok_row["token"]).startswith("sha256:") and tok_row["token"] != access_tok
        assert str(tok_row["refresh_token"]).startswith("sha256:") and tok_row["refresh_token"] != refresh_tok

        assert dbm.validate_oauth_token(conn, access_tok, expected_resource=target) == "write"
        assert dbm.validate_oauth_token(conn, access_tok, expected_resource=other_target) is None
        assert dbm.validate_oauth_token(conn, str(tok_row["token"]), expected_resource=target) is None

        binding = accounts_store.validate_oauth_binding(conn, access_tok, expected_resource=target)
        assert binding is not None and binding.account_id == alice.id and binding.scope == "write"
        assert binding.credential_id == accounts_store._credential_id(dbm.hash_oauth_secret(access_tok))
        assert accounts_store.validate_oauth_binding(conn, access_tok, expected_resource=other_target) is None

        # Refresh enforces resource and scope bounds, rotates atomically, and revokes family on replay.
        with pytest.raises(ValueError, match="invalid_target"):
            dbm.refresh_oauth_token(conn, refresh_tok, expected_resource=other_target)
        rotated = dbm.refresh_oauth_token(conn, refresh_tok, requested_scope="readonly", expected_resource=target)
        assert rotated is not None
        new_access, new_refresh, eff_scope = rotated
        assert eff_scope == "readonly"
        assert dbm.validate_oauth_token(conn, new_access, expected_resource=target) == "readonly"
        with pytest.raises(ValueError, match="invalid_scope"):
            dbm.refresh_oauth_token(conn, new_refresh, requested_scope="write", expected_resource=target)

        grants = dbm.list_account_oauth_grants(conn, alice.id)
        assert len(grants) == 1
        assert grants[0]["client_name"] == "Example Client"
        assert grants[0]["resource"] == target
        assert {"grant_id", "client_id", "client_name", "scope", "resource", "created_at", "expires_at", "refresh_expires_at", "last_used_at"} <= set(grants[0])

        # Active refresh token keeps grant visible even after 1 h access token expires.
        conn.execute("UPDATE oauth_tokens SET expires_at=? WHERE token=?", (time.time() - 10.0, dbm.hash_oauth_secret(new_access)))
        conn.commit()
        assert len(dbm.list_account_oauth_grants(conn, alice.id)) == 1

        # Replaying rotated refresh token revokes the active token in the family.
        assert dbm.refresh_oauth_token(conn, refresh_tok, expected_resource=target) is None
        assert accounts_store.validate_oauth_binding(conn, new_access, expected_resource=target) is None

        # Account suspension clears OAuth credentials immediately.
        tok2, _ = dbm.create_oauth_token(conn, "https://client.example/meta.json", "readonly", client_name="Example Client", resource=target, account_id=alice.id)
        assert dbm.revoke_oauth_token(conn, tok2, client_id="https://client.example/meta.json") is True
        assert dbm.validate_oauth_token(conn, tok2, expected_resource=target) is None
        tok3, _ = dbm.create_oauth_token(conn, "https://client.example/meta.json", "readonly", client_name="Example Client", resource=target, account_id=alice.id)
        store.suspend(alice.id)
        assert accounts_store.validate_oauth_binding(conn, tok3, expected_resource=target) is None
    finally:
        conn.close()


def test_oauth_device_code_and_bundle_exclusions(tmp_path: Path) -> None:
    """Verify hashed device code storage, approval/denial helpers, and graph-bundle exclusions."""
    conn = dbm.connect(str(tmp_path / "claire.db"))
    try:
        dbm.init_db(conn)
        target = "https://claire.example/mcp"
        created = dbm.create_oauth_device_code(conn, "cb_dcr_test", "readonly", client_name="CLI", resource=target)
        raw_dev = created["device_code"]
        user_code = created["user_code"]
        stored = conn.execute("SELECT device_code FROM oauth_device_codes WHERE user_code=?", (user_code,)).fetchone()
        assert stored is not None and str(stored["device_code"]).startswith("sha256:") and stored["device_code"] != raw_dev

        dbm.touch_oauth_device_code_poll(conn, raw_dev, now=1234.0)
        fetched = dbm.get_oauth_device_code(conn, raw_dev)
        assert fetched is not None and fetched["last_poll_at"] == 1234.0 and fetched["resource"] == target
        by_user = dbm.get_oauth_device_code_by_user_code(conn, user_code.lower().replace("-", ""))
        assert by_user is not None and by_user["user_code"] == user_code

        assert dbm.approve_oauth_device_code(conn, user_code, 1) is True
        consumed = dbm.consume_oauth_device_code(conn, raw_dev)
        assert consumed is not None and consumed["account_id"] == 1 and consumed["resource"] == target
        assert dbm.consume_oauth_device_code(conn, raw_dev) is None

        denied_dev = dbm.create_oauth_device_code(conn, "cb_dcr_test", "readonly", client_name="CLI", resource=target)
        assert dbm.deny_oauth_device_code(conn, denied_dev["user_code"]) is True
        assert dbm.consume_oauth_device_code(conn, denied_dev["device_code"]) is None

        default_counts = dbm.counts(conn)
        assert "oauth_tokens" not in default_counts
        assert {"oauth_clients", "oauth_tokens", "oauth_codes", "oauth_auth_requests", "oauth_pending_requests", "oauth_device_codes", "auth_sessions"} <= graph_bundle._EXCLUDED_TABLES
    finally:
        conn.close()
