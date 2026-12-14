"""Schema v15: 계정, 테마·자격증명 귀속 (설계 §8.2–§8.4, §13.1, §18.6)."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest

from claire.core import ids
from claire.store import db as dbm


def _memory_database() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    dbm.init_db(conn)
    return conn


def _make_v14_database(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """현재 코드에서 v15 블록만 빼고 초기화한 v14 DB."""
    with monkeypatch.context() as m:
        m.setattr(dbm, "SCHEMA_VERSION", 14)
        m.setattr(dbm, "_migrate_v15_accounts", lambda conn: None)
        m.setattr(dbm, "_migrate_v16_themes", lambda conn: None)
        m.setattr(dbm, "_migrate_v26_account_entity_language", lambda conn: None)
        conn = dbm.connect(path)
        try:
            dbm.init_db(conn)
            assert dbm.stored_schema_version(conn) == 14
            assert "account_id" not in dbm._column_names(conn, "knowledge_bases")
            now = time.time()
            conn.execute(
                "INSERT INTO knowledge_bases (id, seq, label, is_personal, created_at, updated_at) VALUES (1, 1, 'one', 0, ?, ?)",
                (now, now),
            )
            conn.execute(
                "INSERT INTO auth_sessions (nonce, session_token, approved, created_at, expires_at, scope) "
                "VALUES ('n-legacy', 'legacy-session-token-aaaaaaaaaaaaaaaaaaaaaa', 1, ?, ?, 'owner')",
                (now, now + 3600),
            )
            conn.execute(
                "INSERT INTO oauth_codes (code, client_id, redirect_uri, code_challenge, expires_at) "
                "VALUES ('c1', 'cli', 'https://x/cb', 'ch', ?)",
                (now + 300,),
            )
            conn.execute(
                "INSERT INTO oauth_tokens (token, refresh_token, client_id, created_at, expires_at) "
                "VALUES ('legacy-oauth-access-token-xx', 'r1', 'cli', ?, ?)",
                (now, now + 3600),
            )
            conn.execute(
                "INSERT INTO oauth_auth_requests (nonce, client_id, redirect_uri, code_challenge, created_at, expires_at) "
                "VALUES ('a1', 'cli', 'https://x/cb', 'ch', ?, ?)",
                (now, now + 600),
            )
            conn.commit()
        finally:
            conn.close()


def _dump(conn: sqlite3.Connection) -> list[str]:
    return list(conn.iterdump())


def test_fresh_database_declares_v15_objects() -> None:
    conn = _memory_database()
    assert dbm.require_current_schema(conn) == dbm.SCHEMA_VERSION
    names = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master")}
    assert {
        "accounts",
        "username_tombstones",
        "server_settings",
        "idx_accounts_single_admin",
        "accounts_username_not_null",
        "idx_accounts_username_ci",
        "idx_knowledge_bases_account_personal",
    } <= names
    assert "users" not in names  # v28 retires the v14 table users (no reader)
    assert "account_id" in dbm._column_names(conn, "knowledge_bases")
    assert {"account_id", "authenticated_at"} <= dbm._column_names(conn, "auth_sessions")
    for tbl in ("oauth_codes", "oauth_tokens", "oauth_auth_requests"):
        assert "account_id" in dbm._column_names(conn, tbl)


def test_admin_row_and_salt() -> None:
    conn = _memory_database()
    rows = conn.execute("SELECT * FROM accounts").fetchall()
    assert len(rows) == 1
    admin = rows[0]
    assert admin["id"] == dbm.ADMIN_ACCOUNT_ID == 1
    assert admin["role"] == "admin"
    assert admin["status"] == "setup_required"
    assert admin["username"] is None
    salt_hex = conn.execute("SELECT value FROM server_settings WHERE key='id_salt'").fetchone()["value"]
    salt = bytes.fromhex(salt_hex)
    assert len(salt) == 32
    assert admin["public_id"] == ids.legacy_timestamp_id(
        "accounts", salt=salt, unix_ms=dbm.ADMIN_LEGACY_PUBLIC_ID_UNIX_MS, row_id=1
    )
    assert admin["public_id"] > ids.MIN_CURRENT_NUMBER
    # 기본 테마 0은 관리자 것이다.
    assert conn.execute("SELECT account_id FROM knowledge_bases WHERE id=0").fetchone()["account_id"] == 1


def test_migration_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "claire.db"
    conn = dbm.connect(path)
    try:
        dbm.init_db(conn)
        first = _dump(conn)
        dbm.init_db(conn)
        dbm.init_db(conn)
        assert _dump(conn) == first
    finally:
        conn.close()


def test_existing_salt_is_kept() -> None:
    conn = _memory_database()
    before = conn.execute("SELECT value FROM server_settings WHERE key='id_salt'").fetchone()["value"]
    dbm.init_db(conn)
    after = conn.execute("SELECT value FROM server_settings WHERE key='id_salt'").fetchone()["value"]
    assert before == after


def test_v14_database_upgrades_and_binds_rows_to_admin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "claire.db"
    _make_v14_database(path, monkeypatch)

    conn = dbm.connect(path)
    try:
        dbm.init_db(conn)
        assert dbm.require_current_schema(conn) == dbm.SCHEMA_VERSION
        # v15 binds each row to the admin; v28 then converts the knowledge base that is not personal to a shared one (no owner, the admin made it).
        themes = conn.execute("SELECT id, account_id, created_by_account_id FROM knowledge_bases ORDER BY id").fetchall()
        assert [(r["id"], r["account_id"], r["created_by_account_id"]) for r in themes] == [(0, 1, None), (1, None, 1)]
        session = conn.execute("SELECT account_id, authenticated_at FROM auth_sessions").fetchone()
        assert session["account_id"] == 1
        # 이관은 사람 인증 시각을 만들어 내지 않는다.
        assert session["authenticated_at"] is None
        # v15 binds legacy rows to admin; v64 removes unhashed oauth_codes and revokes unhashed oauth_tokens.
        assert conn.execute("SELECT COUNT(*) FROM oauth_codes").fetchone()[0] == 0
        for tbl in ("oauth_tokens", "oauth_auth_requests"):
            assert {r["account_id"] for r in conn.execute(f"SELECT account_id FROM {tbl}")} == {1}
        assert conn.execute("SELECT revoked_at FROM oauth_tokens").fetchone()["revoked_at"] is not None
        # v28 retires the v14 table users: without rows it is dropped.
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='users'").fetchone() is None
        # 기존 세션은 그대로 유효하다(E1).
        assert dbm.validate_session(conn, "legacy-session-token-aaaaaaaaaaaaaaaaaaaaaa")
        first = _dump(conn)
        dbm.init_db(conn)
        assert _dump(conn) == first
    finally:
        conn.close()


def test_multiple_default_themes_fail_migration_without_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "claire.db"
    _make_v14_database(path, monkeypatch)
    conn = dbm.connect(path)
    try:
        conn.execute("UPDATE knowledge_bases SET is_personal=1 WHERE id=1")
        conn.commit()
        with pytest.raises(RuntimeError, match=r"more than one default theme.*knowledge_bases\.id=\[0,1\]"):
            dbm.init_db(conn)
        conn.rollback()
        assert dbm.stored_schema_version(conn) == 14
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='accounts'").fetchone() is None
    finally:
        conn.close()


def test_username_is_immutable_once_set() -> None:
    """Verify usernames can be updated while remaining case-insensitively unique and non-null."""
    conn = _memory_database()
    conn.execute("UPDATE accounts SET username='Alice' WHERE id=1")
    conn.execute("UPDATE accounts SET username='alice' WHERE id=1")
    conn.execute("UPDATE accounts SET username='AliceDev' WHERE id=1")
    conn.execute("INSERT INTO accounts (id, public_id, username, role, status, created_at, updated_at) VALUES (2, 2002, 'Bob', 'member', 'active', 1.0, 1.0)")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE accounts SET username='alicedev' WHERE id=2")
    with pytest.raises(sqlite3.IntegrityError, match="username cannot be cleared"):
        conn.execute("UPDATE accounts SET username=NULL WHERE id=1")


def test_only_one_admin() -> None:
    conn = _memory_database()
    now = time.time()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO accounts (public_id, username, role, status, created_at, updated_at) VALUES (?, 'second_admin', 'admin', 'active', ?, ?)",
            (1 << 57, now, now),
        )
    conn.execute(
        "INSERT INTO accounts (public_id, username, role, status, created_at, updated_at) VALUES (?, 'member_one', 'member', 'active', ?, ?)",
        (1 << 57, now, now),
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO accounts (public_id, role, status, created_at, updated_at) VALUES (?, 'owner', 'active', ?, ?)",
            ((1 << 57) + 1, now, now),
        )


def test_one_default_theme_per_account() -> None:
    conn = _memory_database()
    now = time.time()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO knowledge_bases (id, seq, label, is_personal, created_at, updated_at, account_id) "
            "VALUES (5, 5, 'x', 1, ?, ?, 1)",
            (now, now),
        )


def test_admin_row_with_wrong_role_fails_migration() -> None:
    conn = _memory_database()
    conn.execute("UPDATE accounts SET role='member' WHERE id=1")
    conn.commit()
    with pytest.raises(RuntimeError, match="must be the admin account"):
        dbm.init_db(conn)


def test_new_credentials_record_admin_account() -> None:
    conn = _memory_database()
    before = time.time()
    tok = dbm.create_session(conn, scope="owner")
    row = conn.execute("SELECT account_id, authenticated_at FROM auth_sessions WHERE session_token=?", (dbm.hash_session_token(tok),)).fetchone()
    assert row["account_id"] == 1
    assert row["authenticated_at"] >= before

    conn.execute("UPDATE auth_sessions SET authenticated_at=NULL")
    exchanged = dbm.exchange_session_token(conn, tok)
    assert exchanged is not None
    row = conn.execute(
        "SELECT account_id, authenticated_at FROM auth_sessions WHERE session_token=?", (dbm.hash_session_token(exchanged[1]),)
    ).fetchone()
    assert row["account_id"] == 1
    assert row["authenticated_at"] is not None

    req = dbm.create_oauth_auth_request(conn, "cli", "https://x/cb", "ch")
    code = dbm.approve_oauth_auth_request(conn, req)
    assert code
    assert conn.execute("SELECT account_id FROM oauth_auth_requests WHERE nonce=?", (req,)).fetchone()[0] == 1
    consumed = dbm.consume_oauth_code(conn, code, "cli", "https://x/cb")
    assert consumed is not None and consumed["account_id"] == 1

    access, refresh = dbm.create_oauth_token(conn, "cli")
    assert conn.execute("SELECT account_id FROM oauth_tokens WHERE token=?", (dbm.hash_oauth_secret(access),)).fetchone()[0] == 1
    rotated = dbm.refresh_oauth_token(conn, refresh)
    assert rotated is not None
    assert conn.execute("SELECT account_id FROM oauth_tokens WHERE token=?", (dbm.hash_oauth_secret(rotated[0]),)).fetchone()[0] == 1


def test_create_session_only_replaces_same_account_same_scope() -> None:
    conn = _memory_database()
    now = time.time()
    conn.execute(
        "INSERT INTO accounts (id, public_id, username, role, status, created_at, updated_at) VALUES (2, ?, 'member_two', 'member', 'active', ?, ?)",
        (1 << 57, now, now),
    )
    other = "member-session-token-bbbbbbbbbbbbbbbbbbbbbb"
    conn.execute(
        "INSERT INTO auth_sessions (nonce, session_token, approved, created_at, expires_at, scope, account_id) "
        "VALUES (?, ?, 1, ?, ?, 'owner', 2)",
        (dbm.hash_session_token(other), dbm.hash_session_token(other), now, now + 3600),
    )
    conn.commit()
    first = dbm.create_session(conn)
    second = dbm.create_session(conn)
    assert not dbm.validate_session(conn, first)
    assert dbm.validate_session(conn, second)
    assert dbm.validate_session(conn, other)


def test_theme_registry_account_id(tmp_path: Path) -> None:
    import json

    from claire.core.config import Settings
    from claire.store.knowledge_base import KnowledgeBaseInfo, KnowledgeBaseManager

    # §13.1: themes.json 항목에 account_id가 없으면 v15 이전 관리자 테마(1)다.
    assert KnowledgeBaseInfo.from_legacy_registry_entry({"id": 3, "label": "x"}).account_id == 1
    assert KnowledgeBaseInfo.from_legacy_registry_entry({"id": 3, "label": "x", "account_id": 2}).account_id == 2
    with pytest.raises(ValueError):
        KnowledgeBaseInfo.from_legacy_registry_entry({"id": 3, "label": "x", "account_id": None})

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    # v15 이전 형식의 레지스트리: account_id가 없다.
    (data_dir / "themes.json").write_text(
        json.dumps(
            {
                "version": 1,
                "next_seq": 2,
                "default_theme_id": 0,
                "themes": [
                    {"id": 0, "seq": 0, "label": "기본", "is_default": True},
                    {"id": 1, "seq": 1, "label": "legacy"},
                ],
            }
        ),
        encoding="utf-8",
    )
    settings = Settings(
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PROVIDER="mock",
    )
    manager = KnowledgeBaseManager(base_settings=settings)
    # The entry without account_id is of the admin; version 28 converts it to a shared knowledge base that the admin made.
    assert {t.id: (t.account_id, t.created_by_account_id) for t in manager.list_kbs(include_private=True)} == {0: (1, None), 1: (None, 1)}
    manager.define_kb("new one", knowledge_type="real")
    # v27: the file is retired after its entries are in the database.
    assert not (data_dir / "themes.json").exists()
    assert (data_dir / "themes.json.retired").is_file()
    conn = dbm.connect(data_dir / "claire.db")
    try:
        # The personal knowledge base has the admin as owner; the shared ones (version 28) have no owner and the admin as founder.
        assert {(r["account_id"], r["created_by_account_id"]) for r in conn.execute("SELECT account_id, created_by_account_id FROM knowledge_bases")} == {(1, None), (None, 1)}
    finally:
        conn.close()


def test_an_account_without_a_username_exists_only_before_the_setup() -> None:
    """Schema v44: the triggers refuse an account without a USERNAME in each status other than ``setup_required``."""
    conn = _memory_database()
    now = time.time()
    assert conn.execute("SELECT username, status FROM accounts WHERE id=1").fetchone()[:] == (None, "setup_required")
    with pytest.raises(sqlite3.IntegrityError, match="username required"):
        conn.execute("INSERT INTO accounts (public_id, role, status, created_at, updated_at) VALUES (?, 'member', 'active', ?, ?)", (1 << 57, now, now))
    with pytest.raises(sqlite3.IntegrityError, match="username required"):
        conn.execute("UPDATE accounts SET status='active' WHERE id=1")
    conn.execute("UPDATE accounts SET username='owner1', status='active' WHERE id=1")
    conn.execute("INSERT INTO accounts (public_id, username, role, status, created_at, updated_at) VALUES (?, 'member_one', 'member', 'active', ?, ?)", (1 << 57, now, now))
