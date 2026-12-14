"""claire.db version 58 (EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md Section 12.1): `auth_sessions.max_expires_at`, the fixed maximum age of a session from an IdP sign-in."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from claire.store import accounts as accounts_store
from claire.store import db as dbm


def _session_row(conn: sqlite3.Connection, token: str) -> sqlite3.Row:
    return conn.execute("SELECT created_at, expires_at, max_expires_at FROM auth_sessions WHERE session_token = ?", (dbm.hash_session_token(token),)).fetchone()


def test_v58_adds_the_column_to_a_database_of_version_57_and_keeps_the_sessions(tmp_path: Path) -> None:
    db_path = tmp_path / "claire.db"
    conn = dbm.connect(db_path)
    dbm.init_db(conn)
    accounts_store.AccountStore(conn).complete_setup(1, username="admin_master", display_name="Admin")
    token = accounts_store.create_account_session(conn, account_id=1)
    # The state of version 57: no column, and the old version number.
    conn.execute("ALTER TABLE auth_sessions DROP COLUMN max_expires_at")
    conn.execute("UPDATE meta SET value='57' WHERE key='schema_version'")
    conn.commit()
    conn.close()

    conn = dbm.connect(db_path)
    dbm.init_db(conn)
    assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION >= 58
    row = _session_row(conn, token)
    assert row is not None and row["max_expires_at"] is None
    assert accounts_store.validate_session_binding(conn, token) is not None
    conn.close()


def test_renewal_stops_at_the_maximum_age(tmp_path: Path) -> None:
    conn = dbm.connect(tmp_path / "claire.db")
    dbm.init_db(conn)
    accounts_store.AccountStore(conn).complete_setup(1, username="admin_master", display_name="Admin")
    max_age = 12 * 3600.0

    capped = accounts_store.create_account_session(conn, account_id=1, max_age_seconds=max_age)
    free = accounts_store.create_account_session(conn, account_id=1)
    capped_row = _session_row(conn, capped)
    # The maximum age is shorter than the session lifetime, so the first expiry is the maximum.
    assert capped_row["max_expires_at"] == capped_row["created_at"] + max_age == capped_row["expires_at"]
    assert _session_row(conn, free)["max_expires_at"] is None

    # A session near its expiry gets a renewal. With a maximum, the renewal stops there; with no maximum, it goes to now + SESSION_TTL.
    for token in (capped, free):
        conn.execute("UPDATE auth_sessions SET expires_at = created_at + 60 WHERE session_token = ?", (dbm.hash_session_token(token),))
    conn.commit()
    assert accounts_store.validate_session_binding(conn, capped) is not None
    assert accounts_store.validate_session_binding(conn, free) is not None
    assert _session_row(conn, capped)["expires_at"] == capped_row["max_expires_at"]
    free_row = _session_row(conn, free)
    assert free_row["expires_at"] > free_row["created_at"] + dbm.SESSION_TTL - 60

    # The older scope check renews in the same way.
    conn.execute("UPDATE auth_sessions SET expires_at = created_at + 60 WHERE session_token = ?", (dbm.hash_session_token(capped),))
    conn.commit()
    assert dbm.validate_session_scope(conn, capped) == "owner"
    assert _session_row(conn, capped)["expires_at"] == capped_row["max_expires_at"]

    # After the maximum age the session is not valid.
    conn.execute("UPDATE auth_sessions SET expires_at = ?, max_expires_at = ? WHERE session_token = ?", (capped_row["created_at"] - 1, capped_row["created_at"] - 1, dbm.hash_session_token(capped)))
    conn.commit()
    assert accounts_store.validate_session_binding(conn, capped) is None
    conn.close()


def test_a_session_with_a_maximum_age_cannot_use_the_token_exchange(tmp_path: Path) -> None:
    """The exchange of a sign-in link (`GET /?t=`) gives a new lifetime and a new authentication time. A session from an IdP sign-in is not a sign-in link: the exchange refuses it, and a session past its maximum is not valid whatever `expires_at` says."""
    conn = dbm.connect(tmp_path / "claire.db")
    dbm.init_db(conn)
    accounts_store.AccountStore(conn).complete_setup(1, username="admin_master", display_name="Admin")
    capped = accounts_store.create_account_session(conn, account_id=1, max_age_seconds=12 * 3600.0)
    free = accounts_store.create_account_session(conn, account_id=1)

    assert dbm.exchange_session_token(conn, capped) is None
    assert _session_row(conn, capped) is not None
    exchanged = dbm.exchange_session_token(conn, free)
    assert exchanged is not None and exchanged[0] == "owner"

    # A writer that moves `expires_at` past the maximum does not make the session live longer.
    conn.execute("UPDATE auth_sessions SET expires_at = created_at + 7 * 86400, max_expires_at = created_at - 1 WHERE session_token = ?", (dbm.hash_session_token(capped),))
    conn.commit()
    assert accounts_store.validate_session_binding(conn, capped) is None
    assert dbm.validate_session_scope(conn, capped) is None
    conn.close()
