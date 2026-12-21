"""Unit tests for ``claire reset-password``, retired ``internal-auth-*`` commands, and ``cmd_migrate`` Rauthy retirement."""

from __future__ import annotations

import io
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from claire import cli
from claire.store import accounts as accounts_store
from claire.store import auth_db
from claire.store import db as dbm


def _make_primary_db(db_file: Path, *, username: str = "alice_admin", status: str = "active") -> int:
    conn = sqlite3.connect(db_file)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE server_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_by INTEGER,
            updated_at REAL
        );
        CREATE TABLE accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            public_id INTEGER NOT NULL UNIQUE,
            username TEXT UNIQUE,
            role TEXT NOT NULL DEFAULT 'member',
            status TEXT NOT NULL DEFAULT 'active',
            display_name TEXT NOT NULL DEFAULT '',
            bio TEXT NOT NULL DEFAULT '',
            summary TEXT NOT NULL DEFAULT '',
            preferred_languages TEXT,
            entity_language TEXT,
            personal_source_public INTEGER NOT NULL DEFAULT 1,
            profile_public INTEGER NOT NULL DEFAULT 0,
            time_zone TEXT,
            time_zone_seen TEXT,
            avatar_media_key TEXT,
            header_media_key TEXT,
            profile_fields_json TEXT NOT NULL DEFAULT '[]',
            indexable INTEGER NOT NULL DEFAULT 1,
            created_at REAL NOT NULL DEFAULT 0,
            activated_at REAL,
            delete_after REAL,
            updated_at REAL NOT NULL DEFAULT 0,
            portable_did TEXT,
            portable_actor_path TEXT,
            portable_gateways_json TEXT NOT NULL DEFAULT '[]',
            aliases_json TEXT NOT NULL DEFAULT '[]',
            moved_to_iri TEXT,
            hide_collections INTEGER NOT NULL DEFAULT 0,
            moved_locked INTEGER NOT NULL DEFAULT 0,
            ui_style TEXT
        );
        CREATE TABLE auth_sessions (
            nonce TEXT PRIMARY KEY,
            session_token TEXT UNIQUE NOT NULL,
            approved INTEGER NOT NULL DEFAULT 1,
            created_at REAL NOT NULL DEFAULT 0,
            expires_at REAL NOT NULL DEFAULT 9999999999,
            scope TEXT NOT NULL DEFAULT 'owner',
            account_id INTEGER NOT NULL,
            authenticated_at REAL NOT NULL DEFAULT 0
        );
        CREATE TABLE oauth_clients (
            client_id TEXT PRIMARY KEY,
            client_name TEXT NOT NULL DEFAULT '',
            redirect_uris TEXT NOT NULL DEFAULT '[]',
            created_at REAL NOT NULL DEFAULT 0
        );
        CREATE TABLE oauth_tokens (
            token TEXT PRIMARY KEY,
            refresh_token TEXT,
            client_id TEXT NOT NULL,
            scope TEXT NOT NULL DEFAULT 'write',
            granted_scope TEXT NOT NULL DEFAULT 'write',
            token_family_id TEXT NOT NULL DEFAULT 'fam',
            account_id INTEGER NOT NULL,
            created_at REAL NOT NULL DEFAULT 0,
            expires_at REAL NOT NULL DEFAULT 9999999999,
            refresh_expires_at REAL NOT NULL DEFAULT 9999999999,
            revoked_at REAL,
            last_used_at REAL
        );
        """
    )
    conn.execute(
        "INSERT INTO accounts (id, public_id, username, role, status, display_name) VALUES (1, 100001, ?, 'admin', ?, 'Alice')",
        (username, status),
    )
    conn.execute(
        "INSERT INTO auth_sessions (nonce, session_token, account_id) VALUES ('n1', 'sess_tok_1', 1)"
    )
    conn.execute(
        "INSERT INTO oauth_clients (client_id, client_name) VALUES ('https://agent.example/c.json', 'Agent')"
    )
    conn.execute(
        "INSERT INTO oauth_tokens (token, refresh_token, client_id, account_id) VALUES ('oauth_tok_1', 'rt_1', 'https://agent.example/c.json', 1)"
    )
    conn.commit()
    conn.close()
    return 1


def _fake_settings(tmp_path: Path) -> SimpleNamespace:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_file = data_dir / "claire.db"
    return SimpleNamespace(
        data_dir=data_dir,
        db_file=db_file,
        effective_plugin_store_dir=data_dir / "plugins",
    )


def test_parser_exposes_reset_password_and_removes_internal_auth_commands() -> None:
    parser = cli.build_parser()
    parsed = parser.parse_args(["reset-password", "--username", "alice", "--generate", "--keep-sessions", "--json"])
    assert parsed.func is cli.cmd_reset_password
    assert parsed.username == "alice"
    assert parsed.generate is True
    assert parsed.keep_sessions is True
    assert parsed.json is True

    for retired in (
        "internal-auth-bootstrap",
        "internal-auth-cutover",
        "internal-auth-status",
        "internal-auth-sync",
    ):
        with pytest.raises(SystemExit) as exc:
            parser.parse_args([retired])
        assert exc.value.code == 2


def test_reset_password_generate_revokes_sessions_and_oauth_tokens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    settings = _fake_settings(tmp_path)
    _make_primary_db(settings.db_file, username="alice_admin")
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(settings.data_dir))
    auth_conn.close()

    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    rc = cli.cmd_reset_password(
        SimpleNamespace(username="alice_admin", generate=True, password_stdin=False, keep_sessions=False, json=True)
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["username"] == "alice_admin"
    assert out["kept_sessions"] is False
    assert out["revoked_sessions"] == 1
    assert out["revoked_oauth_tokens"] == 1
    generated = out["password"]
    assert isinstance(generated, str) and len(generated) >= 24

    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(settings.data_dir))
    try:
        assert auth_db.verify_password(auth_conn, 1, generated) is True
        audits = auth_db.list_admin_audit(auth_conn, limit=10)
        assert audits[0]["action"] == "cli.reset_password"
        assert audits[0]["actor_account_id"] == 0
        assert audits[0]["target_account_id"] == 1
        assert audits[0]["detail"] == {
            "source": "cli",
            "generated": True,
            "kept_sessions": False,
            "revoked_sessions": 1,
            "revoked_oauth_tokens": 1,
        }
    finally:
        auth_conn.close()

    conn = dbm.connect_existing(settings.db_file)
    try:
        assert conn.execute("SELECT COUNT(*) FROM auth_sessions WHERE account_id=1").fetchone()[0] == 0
        row = conn.execute("SELECT revoked_at FROM oauth_tokens WHERE token='oauth_tok_1'").fetchone()
        assert row is not None and row[0] is not None
    finally:
        conn.close()


def test_reset_password_stdin_with_keep_sessions_and_rejections(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    settings = _fake_settings(tmp_path)
    _make_primary_db(settings.db_file, username="alice_admin")
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(settings.data_dir))
    auth_conn.close()
    monkeypatch.setattr(cli, "get_settings", lambda: settings)

    # Weak password fails policy without touching credentials.
    monkeypatch.setattr("sys.stdin", io.StringIO("short\n"))
    rc_bad = cli.cmd_reset_password(
        SimpleNamespace(username="alice_admin", generate=False, password_stdin=True, keep_sessions=False, json=False)
    )
    assert rc_bad == 1
    assert "password rejected" in capsys.readouterr().err

    # Valid password with --keep-sessions leaves sessions and OAuth tokens intact.
    valid_pw = "CorrectHorseBattery2026!"
    monkeypatch.setattr("sys.stdin", io.StringIO(f"{valid_pw}\n"))
    rc_ok = cli.cmd_reset_password(
        SimpleNamespace(username="alice_admin", generate=False, password_stdin=True, keep_sessions=True, json=False)
    )
    assert rc_ok == 0
    assert "revoked_sessions=0 revoked_oauth_tokens=0" in capsys.readouterr().out

    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(settings.data_dir))
    try:
        assert auth_db.verify_password(auth_conn, 1, valid_pw) is True
    finally:
        auth_conn.close()

    conn = dbm.connect_existing(settings.db_file)
    try:
        assert conn.execute("SELECT COUNT(*) FROM auth_sessions WHERE account_id=1").fetchone()[0] == 1
        assert conn.execute("SELECT revoked_at FROM oauth_tokens WHERE token='oauth_tok_1'").fetchone()[0] is None
    finally:
        conn.close()

    # Unknown user and non-recoverable statuses fail cleanly.
    rc_missing = cli.cmd_reset_password(
        SimpleNamespace(username="missing_user", generate=True, password_stdin=False, keep_sessions=False, json=False)
    )
    assert rc_missing == 1

    conn = dbm.connect_existing(settings.db_file)
    try:
        conn.execute("UPDATE accounts SET status='purged' WHERE id=1")
        conn.commit()
    finally:
        conn.close()
    rc_purged = cli.cmd_reset_password(
        SimpleNamespace(username="alice_admin", generate=True, password_stdin=False, keep_sessions=False, json=False)
    )
    assert rc_purged == 1


def test_cmd_migrate_retires_rauthy_auth_state_and_prints_recovery_passwords(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from claire.store import client_db
    from claire.store.knowledge_base import KnowledgeBaseManager

    settings = _fake_settings(tmp_path)
    _make_primary_db(settings.db_file, username="alice_admin")

    retire_calls: list[tuple[Path, bool, bool]] = []

    def _fake_retire(data_dir: Path, auth_conn: sqlite3.Connection, claire_conn: sqlite3.Connection) -> dict[str, object]:
        retire_calls.append((data_dir, auth_conn is not None, claire_conn is not None))
        return {
            "rauthy_removed": True,
            "recovery_passwords": [
                {"account_id": 1, "username": "alice_admin", "password": "RecoveryOneTimePassword!1"},
            ],
        }

    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(dbm, "init_db", lambda _conn: None)
    monkeypatch.setattr(client_db, "connect_client_db", lambda _p: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(KnowledgeBaseManager, "__init__", lambda _self, _s: None)
    monkeypatch.setattr(KnowledgeBaseManager, "active_kb_settings", lambda _self, _s: [])
    monkeypatch.setattr(cli, "_migrate_plugin_store", lambda _settings: 0)
    monkeypatch.setattr(auth_db, "retire_rauthy_auth_state", _fake_retire, raising=False)

    rc = cli.cmd_migrate(SimpleNamespace())
    assert rc == 0
    assert retire_calls == [(settings.data_dir, True, True)]
    out = capsys.readouterr().out
    assert "rauthy_retired: removed=True recovery_passwords=1" in out
    assert "ONE-TIME RECOVERY PASSWORDS" in out
    assert "account_id=1 username=alice_admin password=RecoveryOneTimePassword!1" in out
    assert isinstance(accounts_store.AccountStore, type)
