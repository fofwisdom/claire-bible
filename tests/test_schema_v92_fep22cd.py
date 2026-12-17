"""Schema v92 migration tests (remote_renditions FEP-22cd columns & remote_rendition_translations) and store/translations.py CRUD + BCP-47 matching tests."""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest

from claire.federation import remote_renditions
from claire.store import client_db
from claire.store import db as dbm
from claire.store import translations as translations_store


def test_schema_v92_fresh_and_v91_migration_and_cleanup(tmp_path: Path) -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        dbm.init_db(conn)
        assert dbm.SCHEMA_VERSION >= 92
        assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION
        cols = dbm._column_names(conn, "remote_renditions")
        assert {"language", "translations_manifest_json"} <= cols
        assert dbm._table_exists(conn, "remote_rendition_translations")

        # Simulate v91 database without v92 columns/table.
        conn.execute("DROP TRIGGER IF EXISTS remote_renditions_delete_translations")
        conn.execute("DROP TABLE remote_rendition_translations")
        conn.execute("ALTER TABLE remote_renditions DROP COLUMN language")
        conn.execute("ALTER TABLE remote_renditions DROP COLUMN translations_manifest_json")
        conn.execute(
            "INSERT INTO remote_renditions (iri, domain, source_key, template, account_iri, name, body_iri, body_hash, cached_body_hash, body_html, body_source, fetched_at, expires_at) "
            "VALUES ('https://b.example/ap/objects/1', 'b.example', ?, 'standard', 'https://b.example/ap/actors/1', 'Title', 'https://b.example/ap/objects/1/body', ?, ?, '<p>Hi</p>', '= Hi', 100.0, 2000.0)",
            ("a" * 64, "b" * 64, "b" * 64),
        )
        conn.execute("UPDATE meta SET value='91' WHERE key='schema_version'")
        conn.commit()

        dbm.init_db(conn)
        dbm.init_db(conn)  # Idempotent.
        assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION
        row = conn.execute("SELECT language, translations_manifest_json FROM remote_renditions WHERE iri='https://b.example/ap/objects/1'").fetchone()
        assert row is not None and row[0] is None and row[1] == "[]"

        # Trigger cleans remote_rendition_translations on direct DELETE of remote_renditions.
        remote_renditions.put_translation(
            conn,
            iri="https://b.example/ap/objects/1",
            target_language="fr",
            body_hash="b" * 64,
            source_updated="2026-12-16T00:00:00Z",
            translator_iri="https://b.example/ap/actors/server",
            name="Titre",
            summary=None,
            body_html="<p>Salut</p>",
            fetched_at=150.0,
        )
        assert remote_renditions.get_translation(conn, "https://b.example/ap/objects/1", "fr", body_hash="b" * 64) is not None
        conn.execute("DELETE FROM remote_renditions WHERE iri='https://b.example/ap/objects/1'")
        assert conn.execute("SELECT COUNT(*) FROM remote_rendition_translations").fetchone()[0] == 0
    finally:
        conn.close()


def test_store_translations_v25_crud_and_bcp47_script_matching() -> None:
    conn = sqlite3.connect(":memory:")
    try:
        client_db.init_client_db(conn)

        # stored_translations.source_updated_at defaults to created_at and accepts explicit value.
        st1 = translations_store.put(
            conn,
            "https://claire.example/ap/objects/1",
            "post",
            "FR",
            source_texts=["<p>Hello</p>"],
            provider="deepl",
            source_language="en",
            texts=["<p>Bonjour</p>"],
            characters=12,
            now=1000.0,
        )
        assert st1.source_updated_at == 1000.0
        st2 = translations_store.put(
            conn,
            "https://claire.example/ap/objects/1",
            "post",
            "de",
            source_texts=["<p>Hello</p>"],
            provider="deepl",
            source_language="en",
            texts=["<p>Hallo</p>"],
            characters=12,
            now=1005.0,
            source_updated_at=990.0,
        )
        assert st2.source_updated_at == 990.0
        listed = translations_store.list_valid(conn, "https://claire.example/ap/objects/1", "post", texts=["<p>Hello</p>"])
        assert [(item.target_language, item.source_updated_at) for item in listed] == [("de", 990.0), ("fr", 1000.0)]

        # private_translations CRUD + per-account isolation + delete_private_note + purge_account.
        translations_store.put_private(
            conn,
            10,
            "https://claire.example/ap/objects/9",
            "post",
            "ko",
            source_texts=["<p>Secret</p>"],
            provider="deepl",
            source_language="en",
            texts=["<p>비밀</p>"],
            characters=13,
            now=1000.0,
        )
        assert translations_store.get_private(conn, 10, "https://claire.example/ap/objects/9", "post", "ko", texts=["<p>Secret</p>"]) is not None
        assert translations_store.get_private(conn, 11, "https://claire.example/ap/objects/9", "post", "ko", texts=["<p>Secret</p>"]) is None
        assert translations_store.delete_private_note(conn, "https://claire.example/ap/objects/9", account_id=10) == 1
        assert translations_store.get_private(conn, 10, "https://claire.example/ap/objects/9", "post", "ko", texts=["<p>Secret</p>"]) is None

        # remote_object_translations CRUD + BCP-47 matching (zh-Hans vs zh-Hant strictly separate).
        iri = "https://remote.example/notes/42"
        translations_store.put_remote_batch(
            conn,
            "public",
            iri,
            [
                {"language": "en", "origin": "fep22cd", "content_html": "<p>English</p>", "name": None, "summary": None, "poll_options": [], "attachment_names": []},
                {"language": "zh-Hans", "origin": "fep22cd", "content_html": "<p>简体</p>", "name": None, "summary": None, "poll_options": [], "attachment_names": []},
                {"language": "sr-Latn", "origin": "langmap", "content_html": "<p>Zdravo</p>", "name": None, "summary": None, "poll_options": [], "attachment_names": []},
            ],
            now=1000.0,
            prune=True,
        )
        assert translations_store.get_remote(conn, "public", iri, "en-US") is not None
        assert translations_store.get_remote(conn, "public", iri, "zh-Hans-CN") is not None
        assert translations_store.get_remote(conn, "public", iri, "zh-Hant") is None
        assert translations_store.get_remote(conn, "public", iri, "zh-TW") is None
        assert translations_store.get_remote(conn, "public", iri, "sr-Cyrl") is None
        assert translations_store.get_remote(conn, "public", iri, "sr-Latn") is not None

        # Prune on update removes dropped languages.
        translations_store.put_remote_batch(
            conn,
            "public",
            iri,
            [{"language": "en", "origin": "fep22cd", "content_html": "<p>Updated EN</p>"}],
            now=1010.0,
            prune=True,
        )
        assert translations_store.get_remote(conn, "public", iri, "zh-Hans") is None
        en_row = translations_store.get_remote(conn, "public", iri, "en")
        assert en_row is not None and en_row.content_html == "<p>Updated EN</p>"

        # Account purge cleans private_translations and account-scoped remote_object_translations.
        translations_store.put_private(conn, 20, "https://remote.example/dm/1", "post", "ko", source_texts=["<p>DM</p>"], provider="deepl", source_language="en", texts=["<p>디엠</p>"], characters=9)
        translations_store.put_remote_batch(conn, translations_store.scope_key_for(is_public=False, account_id=20), "https://remote.example/dm/1", [{"language": "ko", "origin": "fep22cd", "content_html": "<p>디엠</p>"}])
        assert translations_store.purge_account(conn, 20) >= 2
        assert translations_store.get_private(conn, 20, "https://remote.example/dm/1", "post", "ko", texts=["<p>DM</p>"]) is None
        assert translations_store.get_remote(conn, "account:20", "https://remote.example/dm/1", "ko") is None
        assert translations_store.get_remote(conn, "public", iri, "en") is not None

        # sweep_remote removes orphaned public and account-scoped entries.
        assert translations_store.sweep_remote(conn, local_prefix="https://claire.example/") >= 1
        assert translations_store.get_remote(conn, "public", iri, "en") is None
    finally:
        conn.close()
