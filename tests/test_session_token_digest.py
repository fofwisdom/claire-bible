"""Session tokens are stored as digests, and each session has an absolute maximum age (security review 2026-12-14, item AUTH-4; claire.db v89, auth.db v12)."""

from __future__ import annotations

import hashlib
import sqlite3
import time
from pathlib import Path

from claire.store import accounts as accounts_store
from claire.store import auth_db
from claire.store import db as dbm

DAY = 86400.0


def _db(tmp_path: Path) -> sqlite3.Connection:
    conn = dbm.connect(tmp_path / "claire.db")
    dbm.init_db(conn)
    return conn


def _row_values(conn: sqlite3.Connection) -> list[str]:
    return [str(value) for row in conn.execute("SELECT * FROM auth_sessions").fetchall() for value in tuple(row) if value is not None]


def test_a_new_session_keeps_only_the_digest_of_its_token(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    try:
        token = accounts_store.create_account_session(conn, account_id=1, scope="owner")
        assert token not in _row_values(conn)
        row = conn.execute("SELECT nonce, session_token FROM auth_sessions").fetchone()
        assert row["session_token"] == row["nonce"] == dbm.hash_session_token(token) == "sha256:" + hashlib.sha256(token.encode()).hexdigest()
        binding = accounts_store.validate_session_binding(conn, token)
        assert binding is not None and binding.account_id == 1
        assert binding.credential_id == hashlib.sha256(token.encode()).hexdigest()[:16]
        assert accounts_store.session_nonce(conn, token) == dbm.hash_session_token(token)
        # The digest itself is not a token: a request that sends the stored value finds nothing.
        assert accounts_store.validate_session_binding(conn, row["session_token"][7:]) is None
        assert accounts_store.mark_session_authenticated(conn, token)
        assert accounts_store.delete_session(conn, token) == 1
        assert accounts_store.validate_session_binding(conn, token) is None
    finally:
        conn.close()


def test_the_legacy_session_functions_use_the_digest(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    try:
        token = dbm.create_session(conn, scope="owner")
        assert token not in _row_values(conn)
        assert dbm.validate_session_scope(conn, token) == "owner"
        exchanged = dbm.exchange_session_token(conn, token)
        assert exchanged is not None and exchanged[1] not in _row_values(conn)
        assert dbm.validate_session_scope(conn, exchanged[1]) == "owner"
        assert dbm.validate_session_scope(conn, token) is None
    finally:
        conn.close()


def test_revoke_other_sessions_keeps_the_session_of_the_request(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    try:
        keep = accounts_store.create_account_session(conn, account_id=1)
        other = accounts_store.create_account_session(conn, account_id=1)
        assert accounts_store.revoke_other_sessions(conn, 1, keep_token=keep) == 1
        assert accounts_store.validate_session_binding(conn, keep) is not None
        assert accounts_store.validate_session_binding(conn, other) is None
    finally:
        conn.close()


def test_a_session_ends_at_its_absolute_maximum_age(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    try:
        now = time.time()
        token = accounts_store.create_account_session(conn, account_id=1)
        digest = dbm.hash_session_token(token)
        # Each use renews the session, but the renewal stops at created_at + SESSION_ABSOLUTE_MAX_AGE.
        created = now - dbm.SESSION_ABSOLUTE_MAX_AGE + 2 * DAY
        conn.execute("UPDATE auth_sessions SET created_at=?, expires_at=? WHERE session_token=?", (created, now + 60, digest))
        conn.commit()
        assert accounts_store.validate_session_binding(conn, token) is not None
        expires = conn.execute("SELECT expires_at FROM auth_sessions WHERE session_token=?", (digest,)).fetchone()[0]
        assert abs(expires - (created + dbm.SESSION_ABSOLUTE_MAX_AGE)) < 1.0
        assert dbm.validate_session_scope(conn, token) == "owner"

        # Past the absolute maximum age the session is refused, whatever expires_at says.
        conn.execute("UPDATE auth_sessions SET created_at=?, expires_at=? WHERE session_token=?", (now - dbm.SESSION_ABSOLUTE_MAX_AGE - 1, now + DAY, digest))
        conn.commit()
        assert accounts_store.validate_session_binding(conn, token) is None
        assert dbm.validate_session_scope(conn, token) is None
        assert not accounts_store.mark_session_authenticated(conn, token)

        # A row without created_at is refused (C1): v89 gives each such row a value.
        conn.execute("UPDATE auth_sessions SET created_at=NULL WHERE session_token=?", (digest,))
        conn.commit()
        assert accounts_store.validate_session_binding(conn, token) is None
    finally:
        conn.close()


def test_v89_hashes_the_stored_sessions_and_keeps_them_valid(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    try:
        now = time.time()
        clear = "legacy-session-token-0123456789abcdefABCDEF"
        pending_nonce = "pending-nonce-of-an-old-approval-flow-00"
        old_credential = hashlib.sha256(clear.encode()).hexdigest()[:16]
        conn.execute("INSERT INTO auth_sessions (nonce, session_token, approved, created_at, expires_at, scope, account_id, authenticated_at) VALUES (?, ?, 1, ?, ?, 'owner', 1, ?)", (clear, clear, now - DAY, now + DAY, now - DAY))
        conn.execute("INSERT INTO auth_sessions (nonce, session_token, approved, created_at, expires_at, scope, account_id) VALUES (?, NULL, 0, NULL, ?, 'owner', 1)", (pending_nonce, now + 600))
        conn.execute("INSERT INTO oauth_tokens (token, refresh_token, client_id, scope, granted_scope, resource, token_family_id, created_at, expires_at, account_id) VALUES ('sha256:app', NULL, 'cb_app_old', 'read', 'read', 'https://x/api/mastodon', 'fam', ?, ?, 1)", (now - 10 * DAY, dbm.OAUTH_NO_EXPIRY))
        conn.execute("UPDATE meta SET value='88' WHERE key='schema_version'")
        conn.commit()

        dbm.init_db(conn)
        assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION == 89
        assert clear not in _row_values(conn) and pending_nonce not in _row_values(conn)
        binding = accounts_store.validate_session_binding(conn, clear)
        assert binding is not None and binding.account_id == 1
        # The audit identifier and the session reference of a push subscription do not change.
        assert binding.credential_id == old_credential
        pending = conn.execute("SELECT nonce, session_token, created_at FROM auth_sessions WHERE approved=0").fetchone()
        assert pending["nonce"] == dbm.hash_session_token(pending_nonce) and pending["session_token"] is None and pending["created_at"] is not None
        app_end = conn.execute("SELECT created_at, expires_at FROM oauth_tokens WHERE token='sha256:app'").fetchone()
        assert app_end["expires_at"] == app_end["created_at"] + dbm.OAUTH_APPLICATION_TOKEN_TTL

        snapshot = [tuple(r) for r in conn.execute("SELECT * FROM auth_sessions ORDER BY nonce")]
        dbm.init_db(conn)
        assert [tuple(r) for r in conn.execute("SELECT * FROM auth_sessions ORDER BY nonce")] == snapshot
    finally:
        conn.close()


def test_auth_db_v12_hashes_the_idp_session_links(tmp_path: Path) -> None:
    path = auth_db.auth_db_path(tmp_path)
    auth = auth_db.connect_auth_db(path)
    try:
        clear = "browser-session-token-0123456789abcdefABCD"
        auth.execute("INSERT INTO idp_sessions (session_nonce, account_id, provider_id, iss, sub, sid, id_token, created_at, expires_at) VALUES (?, 1, 'kc', 'https://idp', 'sub-1', 'sid-1', '', ?, ?)", (clear, time.time(), time.time() + DAY))
        auth.execute("UPDATE meta SET value='11' WHERE key='schema_version'")
        auth.commit()
    finally:
        auth.close()

    auth = auth_db.connect_auth_db(path)
    try:
        assert auth.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == str(auth_db.AUTH_DB_SCHEMA_VERSION) == "12"
        assert [r[0] for r in auth.execute("SELECT session_nonce FROM idp_sessions")] == [dbm.hash_session_token(clear)]
        # The two databases use the same function.
        assert auth_db.session_nonce_digest(clear) == dbm.hash_session_token(clear)
        auth_db.init_auth_db(auth)
        assert [r[0] for r in auth.execute("SELECT session_nonce FROM idp_sessions")] == [dbm.hash_session_token(clear)]
    finally:
        auth.close()


def test_a_logout_token_ends_the_browser_session_through_the_digest_link(tmp_path: Path) -> None:
    conn = _db(tmp_path)
    auth = auth_db.connect_auth_db(auth_db.auth_db_path(tmp_path))
    try:
        token = accounts_store.create_account_session(conn, account_id=1, max_age_seconds=3600)
        nonce = accounts_store.session_nonce(conn, token)
        assert nonce == dbm.hash_session_token(token)
        auth_db.record_idp_session(auth, session_nonce=nonce, account_id=1, provider_id="kc", iss="https://idp", sub="sub-1", sid="sid-1", id_token="", expires_at=time.time() + 3600)
        assert auth_db.get_idp_session(auth, nonce) is not None
        def _delete(nonces: list[str]) -> None:
            accounts_store.delete_sessions_by_nonce(conn, nonces)

        ended = auth_db.apply_logout_token(auth, provider_id="kc", iss="https://idp", jti="jti-1", jti_expires_at=time.time() + 600, sid="sid-1", sub="sub-1", linked_account_id=1, delete_sessions=_delete)
        assert ended == [(nonce, 1)]
        assert accounts_store.validate_session_binding(conn, token) is None
    finally:
        auth.close()
        conn.close()
