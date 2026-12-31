"""Unit and CLI-surface tests for ``claire idp-migrate-issuer``."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from claire import cli
from claire.store import accounts as accounts_store
from claire.store import auth_db
from claire.store import db as dbm


OLD_ISSUER = "https://old-idp.example/realms/main"
NEW_ISSUER = "https://new-idp.example/realms/main"
OLD_SESSION_NONCE = auth_db.session_nonce_digest("n-old-1")
OTHER_SESSION_NONCE = auth_db.session_nonce_digest("n-other")


def _make_primary_db(db_file: Path) -> None:
    conn = sqlite3.connect(db_file)
    conn.executescript(
        """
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
        """
    )
    conn.execute(
        "INSERT INTO auth_sessions (nonce, session_token, account_id) VALUES (?, 'tok-old-1', 10)",
        (OLD_SESSION_NONCE,),
    )
    conn.execute(
        "INSERT INTO auth_sessions (nonce, session_token, account_id) VALUES (?, 'tok-other', 10)",
        (OTHER_SESSION_NONCE,),
    )
    conn.commit()
    conn.close()


def _make_settings(tmp_path: Path) -> SimpleNamespace:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_file = data_dir / "claire.db"
    _make_primary_db(db_file)
    return SimpleNamespace(data_dir=data_dir, db_file=db_file)


def _save_provider(data_dir: Path, entry_id: str, issuer: str, *, enabled: bool = True) -> None:
    entry = auth_db.IdpProviderMeta(
        id=entry_id,
        type="oidc",
        display_name=f"IdP {entry_id}",
        client_id="claire-client",
        enabled=enabled,
        allow_signup=True,
        issuer=issuer,
        scopes=("openid", "profile", "email", "offline_access"),
        trusted_signup=True,
        reauth_max_age=0,
        reauth_session="same",
    )
    existing = auth_db.load_idp_providers(data_dir, include_secrets=False)
    auth_db.save_idp_providers(data_dir, [*existing, entry])


def _seed_auth_data(data_dir: Path) -> None:
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
    try:
        auth_db.link_account_identity(
            auth_conn,
            iss=OLD_ISSUER,
            sub="sub-active",
            account_id=10,
            provider_id="old-idp",
            created_account=True,
        )
        auth_db.link_account_identity(
            auth_conn,
            iss=OLD_ISSUER + "/",
            sub="sub-suspended",
            account_id=11,
            provider_id="old-idp",
            created_account=True,
        )
        auth_db.record_idp_session(
            auth_conn,
            session_nonce=OLD_SESSION_NONCE,
            account_id=10,
            provider_id="old-idp",
            iss=OLD_ISSUER,
            sub="sub-active",
            sid="sid-1",
            id_token="id-tok-1",
            expires_at=9999999999.0,
        )
        with auth_conn:
            auth_conn.execute(
                """
                INSERT INTO idp_account_grants (
                    account_id, provider_id, iss, sub, ciphertext, nonce, key_version,
                    updated_at, last_check_at, last_check_result, suspended_by_idp_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (10, "old-idp", OLD_ISSUER, "sub-active", b"ct1", b"nc1", 1, 100.0, 100.0, "ok", None),
            )
            auth_conn.execute(
                """
                INSERT INTO idp_account_grants (
                    account_id, provider_id, iss, sub, ciphertext, nonce, key_version,
                    updated_at, last_check_at, last_check_result, suspended_by_idp_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (11, "old-idp", OLD_ISSUER + "/", "sub-suspended", b"ct2", b"nc2", 1, 100.0, 100.0, "invalid_grant", 200.0),
            )
    finally:
        auth_conn.close()


def test_parser_exposes_idp_migrate_issuer() -> None:
    parser = cli.build_parser()
    parsed = parser.parse_args(
        ["idp-migrate-issuer", "--from-issuer", OLD_ISSUER, "--to-entry", "main", "--apply", "--json"]
    )
    assert parsed.func is cli.cmd_idp_migrate_issuer
    assert parsed.from_issuer == OLD_ISSUER
    assert parsed.to_entry == "main"
    assert parsed.apply is True
    assert parsed.json is True

    orphan_args = parser.parse_args(["idp-migrate-issuer", "--list-orphans", "--json"])
    assert orphan_args.list_orphans is True
    assert orphan_args.apply is False


def test_idp_migrate_issuer_list_orphans_and_dry_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = _make_settings(tmp_path)
    _save_provider(settings.data_dir, "main", NEW_ISSUER)
    _seed_auth_data(settings.data_dir)
    monkeypatch.setattr(cli, "get_settings", lambda: settings)

    assert cli.main(["idp-migrate-issuer", "--list-orphans", "--json"]) == 0
    envelope = json.loads(capsys.readouterr().out)
    assert envelope["status"] == "success"
    data = envelope["data"]
    assert data["ok"] is True
    assert len(data["orphaned_issuers"]) == 1
    assert data["orphaned_issuers"][0]["linked_accounts"] == 2
    assert data["orphaned_issuers"][0]["identities"] == 2
    assert data["configured_entries"][0]["id"] == "main"

    # Default mode without --apply is dry-run and modifies nothing.
    monkeypatch.setenv("CLAIRE_EXECUTION_SURFACE", "cb-manuscript-app")
    assert cli.cmd_idp_migrate_issuer(
        SimpleNamespace(list_orphans=False, from_issuer=OLD_ISSUER, to_entry="main", apply=False, dry_run=False, json=False)
    ) == 0
    out_text = capsys.readouterr().out
    assert "./cb-manuscript app --advanced idp-migrate-issuer --from-issuer" in out_text
    assert "--apply" in out_text
    assert "migrated_identities=2" in out_text

    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(settings.data_dir))
    try:
        assert auth_db.list_admin_audit(auth_conn, limit=10) == []
        assert auth_conn.execute("SELECT COUNT(*) FROM idp_sessions").fetchone()[0] == 1
        assert auth_conn.execute("SELECT COUNT(*) FROM idp_account_grants").fetchone()[0] == 2
    finally:
        auth_conn.close()

    conn = dbm.connect_existing(settings.db_file)
    try:
        assert conn.execute("SELECT COUNT(*) FROM auth_sessions").fetchone()[0] == 2
    finally:
        conn.close()


def test_idp_migrate_issuer_apply_updates_db_sessions_and_audit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = _make_settings(tmp_path)
    _save_provider(settings.data_dir, "main", NEW_ISSUER)
    _seed_auth_data(settings.data_dir)
    monkeypatch.setattr(cli, "get_settings", lambda: settings)

    assert cli.main(
        ["idp-migrate-issuer", "--from-issuer", OLD_ISSUER, "--to-entry", "main", "--apply", "--json"]
    ) == 0
    envelope = json.loads(capsys.readouterr().out)
    assert envelope["status"] == "success"
    data = envelope["data"]
    assert data["ok"] is True
    assert data["dry_run"] is False
    assert data["provider_id"] == "main"
    assert data["migrated_identities"] == 2
    assert data["affected_accounts"] == 2
    assert data["cleared_grants"] == 1
    assert data["updated_suspended_grants"] == 1
    assert data["ended_sessions"] == 1

    conn = dbm.connect_existing(settings.db_file)
    try:
        nonces = [row[0] for row in conn.execute("SELECT nonce FROM auth_sessions ORDER BY nonce")]
        assert nonces == [OTHER_SESSION_NONCE]
    finally:
        conn.close()

    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(settings.data_dir))
    try:
        rows = auth_conn.execute("SELECT iss, sub, provider_id FROM account_identities ORDER BY account_id").fetchall()
        assert [(r[0], r[1], r[2]) for r in rows] == [
            (NEW_ISSUER, "sub-active", "main"),
            (NEW_ISSUER, "sub-suspended", "main"),
        ]
        assert auth_conn.execute("SELECT COUNT(*) FROM idp_sessions").fetchone()[0] == 0
        grants = auth_conn.execute(
            "SELECT account_id, provider_id, iss, last_check_result, suspended_by_idp_at FROM idp_account_grants"
        ).fetchall()
        assert len(grants) == 1
        assert grants[0]["account_id"] == 11
        assert grants[0]["provider_id"] == "main"
        assert grants[0]["iss"] == NEW_ISSUER
        assert grants[0]["last_check_result"] is None
        assert grants[0]["suspended_by_idp_at"] == 200.0

        audits = auth_db.list_admin_audit(auth_conn, limit=10)
        assert audits[0]["action"] == "idp.issuer_migrate"
        assert audits[0]["actor_account_id"] == accounts_store.ADMIN_ACCOUNT_ID
        assert audits[0]["detail"] == {
            "provider": "main",
            "from_issuer": OLD_ISSUER,
            "to_issuer": NEW_ISSUER,
            "migrated_identities": 2,
            "affected_accounts": 2,
            "cleared_grants": 1,
            "updated_suspended_grants": 1,
            "ended_sessions": 1,
            "via": "cli",
        }
    finally:
        auth_conn.close()

    # Running again finds no linked identities and exits cleanly with 0.
    assert cli.main(
        ["idp-migrate-issuer", "--from-issuer", OLD_ISSUER, "--to-entry", "main", "--apply", "--json"]
    ) == 0
    second = json.loads(capsys.readouterr().out)
    assert second["status"] == "success"
    assert second["data"]["migrated_identities"] == 0


def test_idp_migrate_issuer_conflict_and_validation_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = _make_settings(tmp_path)
    _save_provider(settings.data_dir, "main", NEW_ISSUER)
    _seed_auth_data(settings.data_dir)
    monkeypatch.setattr(cli, "get_settings", lambda: settings)

    # Missing target entry fails cleanly.
    assert cli.main(["idp-migrate-issuer", "--from-issuer", OLD_ISSUER, "--to-entry", "missing", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["error"] == "entry_not_found"

    # Same issuer as target fails cleanly.
    assert cli.main(["idp-migrate-issuer", "--from-issuer", NEW_ISSUER + "/", "--to-entry", "main", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["error"] == "same_issuer"

    # Create subject conflict under target issuer.
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(settings.data_dir))
    try:
        auth_db.link_account_identity(
            auth_conn,
            iss=NEW_ISSUER,
            sub="sub-active",
            account_id=99,
            provider_id="main",
            created_account=False,
        )
    finally:
        auth_conn.close()

    assert cli.main(
        ["idp-migrate-issuer", "--from-issuer", OLD_ISSUER, "--to-entry", "main", "--apply", "--json"]
    ) == 1
    conflict_env = json.loads(capsys.readouterr().out)
    assert conflict_env["error"] == "issuer_migration_conflict"
    assert conflict_env["data"]["conflict_count"] == 1

    # Conflict leaves auth_sessions and admin_audit untouched.
    conn = dbm.connect_existing(settings.db_file)
    try:
        assert conn.execute("SELECT COUNT(*) FROM auth_sessions").fetchone()[0] == 2
    finally:
        conn.close()
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(settings.data_dir))
    try:
        assert auth_db.list_admin_audit(auth_conn, limit=10) == []
    finally:
        auth_conn.close()

    # Old issuer still configured fails cleanly with issuer_still_configured.
    _save_provider(settings.data_dir, "legacy", OLD_ISSUER + "/")
    assert cli.main(
        ["idp-migrate-issuer", "--from-issuer", OLD_ISSUER, "--to-entry", "main", "--json"]
    ) == 1
    assert json.loads(capsys.readouterr().out)["error"] == "issuer_still_configured"
