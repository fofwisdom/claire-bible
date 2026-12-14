"""Tests for FEP-ef61 and FEP-fe34 portable identity core (FNU3a, Contract 1.36)."""

from __future__ import annotations

import json
import sqlite3

import pytest

from claire.federation import portable
from claire.store import accounts as accounts_store
from claire.store import actor_keys, auth_db, client_db
from claire.store import db as dbm
from claire.store import federation as federation_store
from claire.store import federation_blocks as blocks_store
from claire.store import federation_notes as notes_store
from claire.store.secrets import SecretService
from tests.test_federation_routes import ALICE_PUBLIC_ID, ALICE_THEME_ID, NOW, _add_account, _isolate, internal  # noqa: F401


def test_auth_db_v11_migration_and_portable_did_keys(tmp_path):
    """Verify ``auth.db`` v11 rebuilds the ``alg`` constraint idempotently and derives matching ``did:key`` IDs."""
    path = tmp_path / "auth.db"
    conn = auth_db.connect_auth_db(path)
    try:
        auth_db.init_auth_db(conn)
        assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == str(auth_db.AUTH_DB_SCHEMA_VERSION)
        # Simulate an older pre-v11 CHECK constraint without portable_ed25519.
        conn.execute("ALTER TABLE actor_keys RENAME TO _actor_keys_pre_v11")
        conn.execute(
            """CREATE TABLE actor_keys (
                account_id INTEGER NOT NULL,
                alg TEXT NOT NULL CHECK (alg IN ('rsa2048', 'ed25519')),
                public_jwk TEXT NOT NULL,
                private_ciphertext BLOB NOT NULL,
                private_nonce BLOB NOT NULL,
                key_version INTEGER NOT NULL,
                created_at REAL NOT NULL,
                PRIMARY KEY (account_id, alg)
            )"""
        )
        conn.execute("INSERT INTO actor_keys SELECT * FROM _actor_keys_pre_v11")
        conn.execute("DROP TABLE _actor_keys_pre_v11")
        conn.execute("UPDATE meta SET value='10' WHERE key='schema_version'")
        conn.commit()
    finally:
        conn.close()

    migrated = auth_db.connect_auth_db(path)
    svc = SecretService(master_key=b"p" * 32)
    try:
        auth_db.init_auth_db(migrated)
        assert migrated.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == str(auth_db.AUTH_DB_SCHEMA_VERSION)
        with pytest.raises(ValueError, match="account_id >= 1"):
            actor_keys.ensure_portable_key(migrated, actor_keys.SERVER_ACTOR_ACCOUNT_ID, svc, now=NOW)
        assert actor_keys.ensure_actor_keys(migrated, 1, svc, now=NOW) is True
        did, created = actor_keys.ensure_portable_key(migrated, 1, svc, now=NOW)
        assert created is True and did.startswith("did:key:z6Mk")
        did_again, created_again = actor_keys.ensure_portable_key(migrated, 1, svc, now=NOW)
        assert (did_again, created_again) == (did, False)
        pairs = actor_keys.load_actor_keys(migrated, 1, svc)
        assert [p.alg for p in pairs] == ["rsa2048", "ed25519", "portable_ed25519"]
        assert actor_keys.portable_did_from_public_jwk(pairs[2].public_jwk) == did

        # Importing an existing Ed25519 JWK into account 2 preserves its DID.
        pub, priv = actor_keys.generate_key_pair(actor_keys.PORTABLE_KEY_ALG)
        imported_did = actor_keys.import_portable_key(migrated, 2, priv, svc, now=NOW)
        assert imported_did == actor_keys.portable_did_from_public_jwk(pub)
    finally:
        migrated.close()


def test_claire_v79_and_client_v19_portable_columns(tmp_path, _isolate):  # noqa: F811
    """Verify ``claire.db`` v79 and ``client.db`` v19 store and index custom portable paths."""
    conn = dbm.connect(tmp_path / "claire.db")
    dbm.init_db(conn)
    client = client_db.connect_client_db(tmp_path / "client.db")
    try:
        assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION
        assert client_db.stored_client_version(client) == client_db.CLIENT_SCHEMA_VERSION
        store = accounts_store.AccountStore(conn)
        acct_id = _add_account(conn, 916412345678901233, "imported_alice", display_name="Imported Alice")
        acct = store.get(acct_id)
        updated = store.set_portable_identity(
            acct.id,
            portable_did="did:key:z6MkTestImported12345",
            portable_actor_path="/users/imported_alice",
            gateways=["https://claire.example.com", "https://backup.example"],
            aliases=["https://old.example/users/alice"],
            moved_to_iri=None,
        )
        assert updated.portable_did == "did:key:z6MkTestImported12345"
        assert updated.portable_actor_path == "/users/imported_alice"
        assert updated.portable_gateways == ("https://claire.example.com", "https://backup.example")
        assert updated.aliases == ("https://old.example/users/alice",)
        assert store.find_by_portable_did("did:key:z6MkTestImported12345") == updated

        note = notes_store.add_note(client, account_id=acct.id, salt=b"s" * 16, taken=lambda _: False, in_reply_to_iri=None, audience_iri=None, content_text="Hi", content_html="<p>Hi</p>", mentions=[], summary=None, sensitive=False, language=None, tags=[], portable_path="/notes/custom-1", now=NOW)
        assert note.portable_path == "/notes/custom-1"
    finally:
        client.close()
        conn.close()


def test_empty_portable_lists_are_stored_as_empty_json_arrays(tmp_path, _isolate):  # noqa: F811
    """Verify that empty gateway and alias lists are stored as ``[]`` in the NOT NULL columns (an import of a bundle with no aliases gave an IntegrityError)."""
    conn = dbm.connect(tmp_path / "claire.db")
    dbm.init_db(conn)
    try:
        store = accounts_store.AccountStore(conn)
        acct_id = _add_account(conn, 916412345678901234, "empty_lists", display_name="Empty Lists")
        updated = store.set_portable_identity(acct_id, gateways=[], aliases=[])
        assert updated.portable_gateways == ()
        assert updated.aliases == ()
        row = conn.execute("SELECT portable_gateways_json, aliases_json FROM accounts WHERE id=?", (acct_id,)).fetchone()
        assert tuple(row) == ("[]", "[]")
    finally:
        conn.close()


def test_portable_uri_parsing_and_gateway_block_normalization(tmp_path):
    """Verify portable URI parsing and canonical ``ap://`` normalization across gateways in ``federation_blocks``."""
    did = "did:key:z6MkjiPhkzwUoc1hbLK8EsfUEX43FvYu5Uu58cnVvo5rqTLV"
    gw1 = f"https://gw1.example/.well-known/apgateway/{did}/users/alice"
    gw2 = f"https://gw2.example/.well-known/apgateway/{did}/users/alice"
    ap_uri = f"ap://{did}/users/alice"
    ef_uri = f"ap+ef61://{did}/users/alice"

    p1 = portable.parse_portable_uri(gw1)
    p2 = portable.parse_portable_uri(ap_uri)
    p3 = portable.parse_portable_uri(ef_uri)
    assert p1 == portable.PortableUriParts(did=did, path="/users/alice", gateway_origin="https://gw1.example")
    assert p2 == portable.PortableUriParts(did=did, path="/users/alice", gateway_origin=None)
    assert p3 == portable.PortableUriParts(did=did, path="/users/alice", gateway_origin=None)
    assert portable.parse_portable_uri("https://gw1.example/ap/actors/1") is None
    assert portable.parse_portable_uri("ap://not-a-did/users/alice") is None
    assert federation_store.iri_host(gw1) == "gw1.example"
    assert federation_store.iri_host(ap_uri) is None

    client = client_db.connect_client_db(tmp_path / "client.db")
    try:
        block, created = blocks_store.add_block(client, account_id=2, target=gw1, now=NOW)
        assert created is True
        assert (block.request, block.actor_iri) == (ap_uri, ap_uri)
        # Re-blocking the same DID+path under a second gateway deduplicates against canonical ap://.
        _, created_dup = blocks_store.add_block(client, account_id=2, target=gw2, now=NOW)
        assert created_dup is False
        assert blocks_store.is_actor_blocked(client, 2, gw2) is True
        assert blocks_store.is_target_blocked(client, 2, ef_uri) is True
        assert blocks_store.blocked_account_ids(client, [gw2], [2, 3]) == {2}
    finally:
        client.close()


def test_e2e_portable_resolution_imported_paths_and_timeline_inbox(internal):  # noqa: F811
    """Verify Compatible Identifier keys, custom imported paths on ``/portable``, ``410`` tombstones, and inbound reply/flag matching."""
    origin = "https://claire.example.com"
    actor_resp = internal.get(f"/actors/{ALICE_PUBLIC_ID}")
    assert actor_resp.status_code == 200
    actor = actor_resp.json()
    alice_did = actor["portable_did"]
    assert alice_did and alice_did.startswith("did:key:z6Mk")
    assert actor["portable_actor_path"] == f"/ap/actors/{ALICE_PUBLIC_ID}"
    assert origin in actor["gateways"]

    keys_resp = internal.get(f"/actors/{ALICE_PUBLIC_ID}/keys")
    assert keys_resp.status_code == 200
    portable_keys = [k for k in keys_resp.json()["keys"] if k["alg"] == "portable_ed25519"]
    assert len(portable_keys) == 1
    assert actor_keys.portable_did_from_public_jwk(portable_keys[0]["public_jwk"]) == alice_did

    # Server actor never receives a portable key or portable identity.
    server_keys = internal.get("/actors/server/keys")
    assert server_keys.status_code == 200
    assert [k["alg"] for k in server_keys.json()["keys"]] == ["rsa2048", "ed25519"]

    # Seed an imported account with custom portable actor/object/note paths, plus deleted note + tombstoned object.
    imported_did = "did:key:z6MkImportedActorExample123456789"
    custom_actor_path = "/users/migrated_carl"
    custom_obj_path = "/articles/migrated-42"
    custom_note_path = "/notes/migrated-99"
    deleted_note_path = "/notes/migrated-gone"
    tomb_obj_path = "/articles/migrated-tomb"
    conn = dbm.connect_existing(internal.settings.db_file)
    client = client_db.connect_client_existing(client_db.client_db_path(internal.settings.db_file))
    try:
        st = accounts_store.AccountStore(conn)
        carl_id = _add_account(conn, 956412345678901234, "carl_imported", display_name="Carl")
        carl = st.get(carl_id)
        st.set_portable_identity(carl.id, portable_did=imported_did, portable_actor_path=custom_actor_path, gateways=[origin])
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, created_at, updated_at, account_id, number) VALUES (44, 44, 'carl kb', 1, 1, 1, 1, ?, 516412345678901244)", (carl.id,))
        conn.execute("INSERT INTO documents (id, kb_id, title, detail, detail_format, hidden, fetched_at) VALUES ('doc-carl', 44, 'Carl Title', 'Body', 'md', 0, 1)")
        conn.execute("INSERT INTO documents (id, kb_id, title, detail, detail_format, hidden, fetched_at) VALUES ('doc-carl-hidden', 44, 'Hidden Title', 'Secret', 'md', 1, 1)")
        conn.execute("INSERT INTO documents (id, kb_id, title, detail, detail_format, hidden, fetched_at) VALUES ('doc-carl-tomb', 44, 'Tomb Title', 'Gone', 'md', 0, 1)")
        conn.execute("INSERT INTO federation_objects (public_id, account_id, kb_id, document_id, published_by_account_id, published_at, updated_at, portable_path) VALUES (816412345678901401, ?, 44, 'doc-carl', ?, ?, ?, ?)", (carl.id, carl.id, NOW, NOW, custom_obj_path))
        conn.execute("INSERT INTO federation_objects (public_id, account_id, kb_id, document_id, published_by_account_id, published_at, updated_at, portable_path) VALUES (816412345678901402, ?, 44, 'doc-carl-hidden', ?, ?, ?, '/articles/hidden')", (carl.id, carl.id, NOW, NOW))
        conn.execute("INSERT INTO federation_objects (public_id, account_id, kb_id, document_id, published_by_account_id, published_at, updated_at, portable_path) VALUES (816412345678901403, ?, 44, 'doc-carl-tomb', ?, ?, ?, ?)", (carl.id, carl.id, NOW, NOW, tomb_obj_path))
        federation_store.add_tombstone(conn, 816412345678901403, "object", gone_at=NOW + 5.0)
        client.execute(
            "INSERT INTO federation_notes (public_id, account_id, content_text, content_html, published_at, updated_at, portable_path) VALUES (816412345678901410, ?, 'Carl note', '<p>Carl note</p>', ?, ?, ?)",
            (carl.id, NOW, NOW, custom_note_path),
        )
        client.execute(
            "INSERT INTO federation_notes (public_id, account_id, content_text, content_html, published_at, updated_at, deleted_at, portable_path) VALUES (816412345678901411, ?, 'Old', '<p>Old</p>', ?, ?, ?, ?)",
            (carl.id, NOW, NOW, NOW + 9.0, deleted_note_path),
        )
        conn.commit()
        client.commit()
    finally:
        client.close()
        conn.close()

    # /portable resolves actor, custom note, custom object, 410 gone, and 404 hidden/missing.
    r_actor = internal.get(f"/portable?did={imported_did}&path={custom_actor_path}")
    assert (r_actor.status_code, r_actor.json()) == (200, {"kind": "actor", "public_id": str(carl.public_id), "actor_public_id": str(carl.public_id)})

    r_note = internal.get(f"/portable?did={imported_did}&path={custom_note_path}")
    assert (r_note.status_code, r_note.json()) == (200, {"kind": "note", "public_id": "816412345678901410", "actor_public_id": str(carl.public_id)})
    note_record = internal.get("/notes/816412345678901410").json()
    assert (note_record["portable_did"], note_record["portable_path"]) == (imported_did, custom_note_path)

    r_obj = internal.get(f"/portable?did={imported_did}&path={custom_obj_path}")
    assert (r_obj.status_code, r_obj.json()) == (200, {"kind": "object", "public_id": "816412345678901401", "actor_public_id": str(carl.public_id)})
    obj_record = internal.get("/objects/816412345678901401").json()
    assert (obj_record["portable_did"], obj_record["portable_path"]) == (imported_did, custom_obj_path)

    r_gone_note = internal.get(f"/portable?did={imported_did}&path={deleted_note_path}")
    assert (r_gone_note.status_code, r_gone_note.json()) == (410, {"error": "gone", "gone_at": NOW + 9.0})
    r_gone_obj = internal.get(f"/portable?did={imported_did}&path={tomb_obj_path}")
    assert (r_gone_obj.status_code, r_gone_obj.json()) == (410, {"error": "gone", "gone_at": NOW + 5.0})
    assert internal.get(f"/portable?did={imported_did}&path=/articles/hidden").status_code == 404
    assert internal.get(f"/portable?did={imported_did}&path=/nope").status_code == 404

    # Inbound timeline reply targeting Carl's Compatible Identifier note forwards to Carl and records an opinion.
    carl_compat_note = portable.compatible_uri(origin, imported_did, custom_note_path)
    carl_compat_actor = portable.compatible_uri(origin, imported_did, custom_actor_path)
    reply_resp = internal.call(
        {
            "method": "POST",
            "path": "/internal/federation/v1/timeline-events",
            "body": {
                "event_id": "https://remote.example/activities/reply-portable-1",
                "type": "Create",
                "public": True,
                "actor": {"iri": "https://remote.example/users/dan", "inbox": "https://remote.example/users/dan/inbox", "shared_inbox": None},
                "actor_type": "Person",
                "recipient_public_id": str(carl.public_id),
                "object_iri": "https://remote.example/notes/reply-portable-1",
                "mentioned": [carl_compat_actor],
                "in_reply_to": carl_compat_note,
                "object": {
                    "object_iri": "https://remote.example/notes/reply-portable-1",
                    "url": "https://remote.example/notes/reply-portable-1",
                    "type": "Note",
                    "author": {"iri": "https://remote.example/users/dan", "name": "Dan", "handle": "@dan@remote.example"},
                    "name": None,
                    "summary": None,
                    "sensitive": False,
                    "content_html": "<p>Reply to portable note</p>",
                    "language": "en",
                    "published_at": NOW + 20.0,
                    "updated_at": None,
                    "attachments": [],
                    "in_reply_to": carl_compat_note,
                    "quote": None,
                    "quote_authorized": None,
                    "context": None,
                    "poll": None,
                },
                "parents": [],
                "announced_by": None,
                "verified_by": "http-signature",
            },
        }
    )
    assert reply_resp.status_code == 200
    assert reply_resp.json()["decision"] == "accepted"
    assert str(carl.public_id) in reply_resp.json()["forward_actor_public_ids"]

    # Inbound Flag targeting Alice's Compatible Identifier actor URI is accepted.
    alice_compat_actor = portable.compatible_uri(origin, alice_did, f"/ap/actors/{ALICE_PUBLIC_ID}")
    flag_resp = internal.call(
        {
            "method": "POST",
            "path": "/internal/federation/v1/inbox-events",
            "body": {
                "event_id": "https://remote.example/flags/portable-1",
                "type": "Flag",
                "object_type": "Person",
                "recipient_public_id": str(ALICE_PUBLIC_ID),
                "actor": {"iri": "https://remote.example/users/dan", "inbox": "https://remote.example/users/dan/inbox", "shared_inbox": None},
                "object_iri": alice_compat_actor,
                "object_iris": [alice_compat_actor],
                "target_iri": None,
                "report_content": "Report on portable actor",
                "verified_by": "http-signature",
                "vote_option": None,
            },
        }
    )
    assert flag_resp.status_code == 200 and flag_resp.json()["decision"] == "accepted"


def test_sha256_multibase_and_v80_v20_migrations(tmp_path, _isolate):  # noqa: F811
    """Verify SHA-256 multibase matches Fedify ``computeDigestMultibase`` and ``claire.db`` v80 / ``client.db`` v20 migrate cleanly."""
    digest = portable.sha256_multibase(b"hello")
    assert digest == "zQmRN6wdp1S2A5EtjW9A3M1vKSBuQQGcgvuhoMUoEz4iiT5"
    assert portable.is_valid_sha256_multibase(digest) is True
    assert portable.is_valid_sha256_multibase("uEiC...") is False
    assert portable.is_valid_sha256_multibase("z1234") is False
    assert portable.is_valid_sha256_multibase(None) is False

    claire_path = tmp_path / "claire.db"
    c_conn = dbm.connect(claire_path)
    dbm.init_db(c_conn)
    c_conn.execute("ALTER TABLE federation_profile_media RENAME TO _fpm_v79")
    c_conn.execute(
        """CREATE TABLE federation_profile_media (
            media_id TEXT PRIMARY KEY,
            account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
            slot TEXT NOT NULL CHECK (slot IN ('avatar', 'header')),
            store_key TEXT NOT NULL,
            media_type TEXT NOT NULL,
            byte_size INTEGER NOT NULL,
            width INTEGER NOT NULL,
            height INTEGER NOT NULL,
            blurhash TEXT NOT NULL,
            created_at REAL NOT NULL,
            UNIQUE (account_id, slot)
        )"""
    )
    c_conn.execute("INSERT INTO federation_profile_media SELECT media_id, account_id, slot, store_key, media_type, byte_size, width, height, blurhash, created_at FROM _fpm_v79")
    c_conn.execute("DROP TABLE _fpm_v79")
    c_conn.execute("UPDATE meta SET value='79' WHERE key='schema_version'")
    c_conn.commit()
    dbm.init_db(c_conn)
    assert dbm.stored_schema_version(c_conn) == dbm.SCHEMA_VERSION >= 80
    pm_cols = {str(r[1]) for r in c_conn.execute("PRAGMA table_info(federation_profile_media)")}
    assert "digest_multibase" in pm_cols
    c_conn.close()

    client_path = tmp_path / "client.db"
    cl_conn = client_db.connect_client_db(client_path)
    cl_conn.execute("ALTER TABLE federation_media_uploads RENAME TO _fmu_v19")
    cl_conn.execute(
        """CREATE TABLE federation_media_uploads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            public_id TEXT NOT NULL UNIQUE,
            account_id INTEGER NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('image', 'video', 'audio')),
            status TEXT NOT NULL CHECK (status IN ('queued', 'processing', 'ready', 'failed')),
            store_key TEXT,
            poster_key TEXT,
            media_type TEXT,
            byte_size INTEGER,
            width INTEGER,
            height INTEGER,
            duration_seconds REAL,
            blurhash TEXT,
            alt_text TEXT NOT NULL DEFAULT '',
            focal_x REAL,
            focal_y REAL,
            note_public_id INTEGER,
            error_code TEXT,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )"""
    )
    cl_conn.execute("DROP TABLE _fmu_v19")
    cl_conn.execute("UPDATE client_meta SET value='19' WHERE key='schema_version'")
    cl_conn.commit()
    client_db.init_client_db(cl_conn)
    assert client_db.stored_client_version(cl_conn) == client_db.CLIENT_SCHEMA_VERSION >= 20
    up_cols = {str(r[1]) for r in cl_conn.execute("PRAGMA table_info(federation_media_uploads)")}
    assert {"digest_multibase", "poster_digest_multibase"} <= up_cols
    cl_conn.close()
