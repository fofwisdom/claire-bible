"""Unit tests for auth.db schema v9 (`account_emails`), email validation, and purge cleanup."""

from __future__ import annotations

import sqlite3

import pytest

from claire.store import auth_db as adb

T0 = 1_800_000_000.0


def test_v9_migration_from_v8_adds_account_emails_idempotently(tmp_path):
    path = adb.auth_db_path(tmp_path)
    conn = adb.connect_auth_db(path)
    try:
        conn.executescript("DROP TABLE account_emails;")
        conn.execute("UPDATE meta SET value='8' WHERE key='schema_version'")
        adb.set_password(conn, 1, "CorrectHorse#2026", username=None)
        conn.commit()
    finally:
        conn.close()

    upgraded = adb.connect_auth_db(path)
    try:
        assert upgraded.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == str(adb.AUTH_DB_SCHEMA_VERSION)
        cols = {str(r[1]) for r in upgraded.execute("PRAGMA table_info(account_emails)")}
        assert cols == {"account_id", "email", "source", "rauthy_synced", "updated_at"}
        assert adb.has_password(upgraded, 1) is True
        adb.init_auth_db(upgraded)
        assert upgraded.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == str(adb.AUTH_DB_SCHEMA_VERSION)
    finally:
        upgraded.close()


def test_normalize_and_validate_email_accepts_and_rejects_expected_cases():
    assert adb.normalize_and_validate_email("  Alice.Smith+tag@Claire.Org  ") == "alice.smith+tag@claire.org"

    for empty_raw in ("", "   \t\n  "):
        with pytest.raises(adb.EmailValidationError) as exc:
            adb.normalize_and_validate_email(empty_raw)
        assert exc.value.reason == "empty"

    too_long = ("a" * 64) + "@" + ("b" * 186) + ".org"
    assert len(too_long) == 255
    with pytest.raises(adb.EmailValidationError) as exc:
        adb.normalize_and_validate_email(too_long)
    assert exc.value.reason == "too_long"

    for bad_syntax in (
        "no-at-sign.org",
        "two@at@claire.org",
        "alice@nodot",
        "üser@claire.org",
        ".leadingdot@claire.org",
        "trailingdot.@claire.org",
        "double..dot@claire.org",
        "alice@-bad.org",
        "alice@bad-.org",
        "alice@127.0.0.1",
        "alice@claire.a",
        "alice@claire.org.",
    ):
        with pytest.raises(adb.EmailValidationError) as exc:
            adb.normalize_and_validate_email(bad_syntax)
        assert exc.value.reason == "invalid_syntax", bad_syntax

    for reserved in (
        "bootstrap-pending@claire.invalid",
        "user@foo.example",
        "alice@example.com",
        "bob@sub.example.org",
        "carol@example.net",
        "admin@localhost",
        "admin@sub.localhost",
    ):
        with pytest.raises(adb.EmailValidationError) as exc:
            adb.normalize_and_validate_email(reserved)
        assert exc.value.reason == "reserved_domain", reserved

    assert adb.normalize_and_validate_email("bootstrap-pending@claire.invalid", allow_reserved_invalid=True) == "bootstrap-pending@claire.invalid"
    assert adb.normalize_and_validate_email("alice@example.com", allow_example_domains=True) == "alice@example.com"
    assert adb.normalize_and_validate_email("bob@example.org", allow_example_domains=True) == "bob@example.org"
    with pytest.raises(adb.EmailValidationError) as exc:
        adb.normalize_and_validate_email("bootstrap-pending@claire.invalid", allow_example_domains=True)
    assert exc.value.reason == "reserved_domain"


def test_account_email_crud_and_purge_cleanup(tmp_path):
    conn = adb.connect_auth_db(adb.auth_db_path(tmp_path))
    try:
        assert adb.get_account_email(conn, 1) is None
        assert adb.list_account_emails(conn) == {}

        rec1 = adb.set_account_email(conn, 1, "  Owner@Claire.Org ", source="cli_setup", rauthy_synced=True, now=T0)
        assert rec1 == adb.AccountEmailRecord(account_id=1, email="owner@claire.org", source="cli_setup", rauthy_synced=True, updated_at=T0)
        rec2 = adb.set_account_email(conn, 2, "alice@claire.org", source="self_update", rauthy_synced=False, now=T0 + 10)
        assert adb.get_account_email(conn, 1) == rec1
        assert adb.list_account_emails(conn) == {1: rec1, 2: rec2}

        updated2 = adb.set_account_email(conn, 2, "alice2@claire.org", source="admin_update", rauthy_synced=True, now=T0 + 20)
        assert updated2.email == "alice2@claire.org"
        assert updated2.rauthy_synced is True

        # Only account 2 has an email row; list_sign_in_account_ids and delete_account_sign_in_rows cover account_emails.
        assert 2 in adb.list_sign_in_account_ids(conn)
        adb.delete_account_sign_in_rows(conn, 2)
        assert adb.get_account_email(conn, 2) is None
        assert 2 not in adb.list_sign_in_account_ids(conn)
        assert adb.get_account_email(conn, 1) == rec1

        adb.delete_account_email(conn, 1)
        assert adb.get_account_email(conn, 1) is None
    finally:
        conn.close()
