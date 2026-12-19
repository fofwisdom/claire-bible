"""Schema v94 (`accounts.moved_locked`) and client.db v26 (`unlisted`, `pinned_at`, `fallback_gateways_json`, `gateways_json`) tests for FNU7."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from claire.store import accounts as accounts_store
from claire.store import client_db
from claire.store import db as dbm
from claire.store import federation_actors as actors_store


def test_schema_v94_fresh_and_v93_migration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "claire.db"
    with monkeypatch.context() as m:
        m.setattr(dbm, "SCHEMA_VERSION", 93)
        m.setattr(dbm, "_migrate_v94_moved_locked", lambda conn: None)
        conn = dbm.connect(db_file)
        try:
            dbm.init_db(conn)
            assert dbm.stored_schema_version(conn) == 93
            assert "moved_locked" not in dbm._column_names(conn, "accounts")
            conn.execute(
                "INSERT INTO accounts (public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) "
                "VALUES (916412345678901201, 'alice', 'member', 'active', 'Alice', 1, 100.0, 100.0, 100.0)"
            )
            conn.commit()
        finally:
            conn.close()

    for _ in range(2):
        conn = dbm.connect(db_file)
        try:
            dbm.init_db(conn)
            assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION >= 94
            assert "moved_locked" in dbm._column_names(conn, "accounts")
            store = accounts_store.AccountStore(conn)
            alice = store.find_by_username("alice")
            assert alice is not None and alice.moved_locked is False
        finally:
            conn.close()

    conn = dbm.connect(db_file)
    try:
        store = accounts_store.AccountStore(conn)
        alice = store.find_by_username("alice")
        assert alice is not None
        locked = store.set_portable_identity(alice.id, moved_to_iri="https://new.example/users/alice", moved_locked=True, touch_updated_at=True, now=200.0)
        assert locked.moved_locked is True and locked.moved_to_iri == "https://new.example/users/alice"
        unlocked = store.set_portable_identity(alice.id, moved_to_iri=None, moved_locked=False, touch_updated_at=True, now=201.0)
        assert unlocked.moved_locked is False and unlocked.moved_to_iri is None
    finally:
        conn.close()


def test_client_db_v26_fresh_and_v25_upgrade_and_remote_actor_gateways(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "claire.db"
    dbm.connect(db_file).close()
    cpath = client_db.client_db_path(db_file)

    with monkeypatch.context() as m:
        m.setattr(client_db, "CLIENT_SCHEMA_VERSION", 25)
        m.setattr(client_db, "_migrate_v26", lambda conn: None)
        c_old = client_db.connect_client_db(cpath)
        try:
            c_old.execute("DROP TABLE federation_notes")
            c_old.execute(
                """
                CREATE TABLE federation_notes (
                    public_id INTEGER PRIMARY KEY,
                    account_id INTEGER NOT NULL,
                    in_reply_to_iri TEXT,
                    audience_iri TEXT,
                    content_text TEXT NOT NULL,
                    content_html TEXT NOT NULL,
                    mentions_json TEXT NOT NULL DEFAULT '[]',
                    summary TEXT,
                    sensitive INTEGER NOT NULL DEFAULT 0,
                    language TEXT,
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    edited_at REAL,
                    published_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    deleted_at REAL,
                    quote_of_iri TEXT,
                    quote_author_iri TEXT,
                    quote_state TEXT CHECK (quote_state IS NULL OR quote_state IN ('pending', 'approved', 'refused', 'revoked')),
                    quote_authorization_iri TEXT,
                    quote_policy TEXT NOT NULL DEFAULT 'public' CHECK (quote_policy IN ('public', 'followers', 'manual', 'nobody')),
                    attachments_json TEXT NOT NULL DEFAULT '[]',
                    poll_json TEXT,
                    portable_path TEXT,
                    visibility TEXT NOT NULL DEFAULT 'public' CHECK (visibility IN ('public','followers','direct','kb')),
                    target_kb_id INTEGER,
                    target_kb_iri TEXT,
                    direct_recipients_json TEXT NOT NULL DEFAULT '[]'
                )
                """
            )
            c_old.execute("DROP TABLE federation_timeline_items")
            c_old.execute(
                """
                CREATE TABLE federation_timeline_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id INTEGER NOT NULL,
                    object_iri TEXT NOT NULL,
                    url TEXT,
                    object_type TEXT NOT NULL,
                    author_iri TEXT NOT NULL,
                    author_json TEXT NOT NULL,
                    announced_by_iri TEXT,
                    announced_by_json TEXT,
                    name TEXT,
                    summary TEXT,
                    sensitive INTEGER NOT NULL DEFAULT 0,
                    content_html TEXT NOT NULL,
                    language TEXT,
                    attachments_json TEXT NOT NULL DEFAULT '[]',
                    context_iri TEXT,
                    in_reply_to_iri TEXT,
                    in_timeline INTEGER NOT NULL DEFAULT 1,
                    published_at REAL,
                    updated_at REAL,
                    received_at REAL NOT NULL,
                    unread INTEGER NOT NULL DEFAULT 1,
                    starred INTEGER NOT NULL DEFAULT 0,
                    linked_kb_id INTEGER,
                    linked_doc_id TEXT,
                    mention INTEGER NOT NULL DEFAULT 0,
                    quote_of_iri TEXT,
                    favourited INTEGER NOT NULL DEFAULT 0,
                    boosted INTEGER NOT NULL DEFAULT 0,
                    filled INTEGER NOT NULL DEFAULT 0,
                    quote_authorized INTEGER CHECK (quote_authorized IS NULL OR quote_authorized IN (0, 1)),
                    poll_json TEXT,
                    visibility TEXT NOT NULL DEFAULT 'public' CHECK (visibility IN ('public','followers','direct','kb')),
                    target_kb_iri TEXT,
                    direct_recipients_json TEXT NOT NULL DEFAULT '[]',
                    UNIQUE (account_id, object_iri)
                )
                """
            )
            c_old.execute("ALTER TABLE federation_media_cache DROP COLUMN fallback_gateways_json")
            c_old.execute("ALTER TABLE federation_remote_actors DROP COLUMN gateways_json")
            c_old.execute("INSERT INTO federation_notes (public_id, account_id, content_text, content_html, published_at, updated_at, visibility) VALUES (501, 1, 'old note', '<p>old</p>', 10.0, 10.0, 'public')")
            c_old.execute("INSERT INTO federation_timeline_items (account_id, object_iri, object_type, author_iri, author_json, content_html, received_at, visibility) VALUES (1, 'https://r.example/1', 'Note', 'https://r.example/u/a', '{}', '<p>tl</p>', 10.0, 'followers')")
            c_old.execute("INSERT INTO federation_media_cache (url_hash, remote_url, state, last_access_at) VALUES ('" + ("a" * 64) + "', 'https://r.example/m.png', 'new', 10.0)")
            c_old.execute("INSERT INTO federation_remote_actors (actor_iri, fetched_at, updated_at) VALUES ('https://r.example/u/a', 10.0, 10.0)")
            with pytest.raises(sqlite3.IntegrityError):
                c_old.execute("INSERT INTO federation_notes (public_id, account_id, content_text, content_html, published_at, updated_at, visibility) VALUES (502, 1, 'u', '<p>u</p>', 10.0, 10.0, 'unlisted')")
            c_old.commit()
        finally:
            c_old.close()

    for _ in range(2):
        c_new = client_db.connect_client_db(cpath)
        try:
            assert client_db.stored_client_version(c_new) == client_db.CLIENT_SCHEMA_VERSION == 26
            note_cols = {r[1] for r in c_new.execute("PRAGMA table_info(federation_notes)")}
            assert {"visibility", "pinned_at"} <= note_cols
            media_cols = {r[1] for r in c_new.execute("PRAGMA table_info(federation_media_cache)")}
            assert "fallback_gateways_json" in media_cols
            actor_cols = {r[1] for r in c_new.execute("PRAGMA table_info(federation_remote_actors)")}
            assert "gateways_json" in actor_cols
            idx_names = {r[0] for r in c_new.execute("SELECT name FROM sqlite_master WHERE type='index'")}
            assert {
                "idx_federation_notes_pinned",
                "idx_federation_notes_reply",
                "idx_federation_notes_portable_path",
                "idx_federation_timeline_visibility",
                "idx_federation_timeline_kb",
                "idx_federation_timeline_reply",
            } <= idx_names
            assert tuple(c_new.execute("SELECT content_text, visibility, pinned_at FROM federation_notes WHERE public_id=501").fetchone()) == ("old note", "public", None)
            assert tuple(c_new.execute("SELECT visibility FROM federation_timeline_items WHERE object_iri='https://r.example/1'").fetchone()) == ("followers",)
            assert c_new.execute("SELECT fallback_gateways_json FROM federation_media_cache WHERE url_hash=?", ("a" * 64,)).fetchone()[0] == "[]"
            assert c_new.execute("SELECT gateways_json FROM federation_remote_actors WHERE actor_iri='https://r.example/u/a'").fetchone()[0] == "[]"
        finally:
            c_new.close()

    c_new = client_db.connect_client_db(cpath)
    try:
        c_new.execute("INSERT INTO federation_notes (public_id, account_id, content_text, content_html, published_at, updated_at, visibility, pinned_at) VALUES (503, 1, 'unlisted', '<p>u</p>', 20.0, 20.0, 'unlisted', 25.0)")
        c_new.execute("INSERT INTO federation_timeline_items (account_id, object_iri, object_type, author_iri, author_json, content_html, received_at, visibility) VALUES (1, 'https://r.example/2', 'Note', 'https://r.example/u/a', '{}', '<p>u</p>', 20.0, 'unlisted')")
        saved = actors_store.upsert_remote_actor(
            c_new,
            "https://r.example/u/a",
            name="Alice",
            gateways=["https://gw1.example/", "invalid-gw", "https://gw2.example", "https://gw1.example"],
            full_fetch=True,
            now=30.0,
        )
        assert saved.gateways == ("https://gw1.example", "https://gw2.example")
        assert saved.to_profile_dict()["gateways"] == ["https://gw1.example", "https://gw2.example"]
        # Sparse update preserves existing gateways.
        sparse = actors_store.upsert_remote_actor(c_new, "https://r.example/u/a", handle="@a@r.example", full_fetch=False, now=31.0)
        assert sparse.gateways == ("https://gw1.example", "https://gw2.example")
        c_new.commit()
    finally:
        c_new.close()
