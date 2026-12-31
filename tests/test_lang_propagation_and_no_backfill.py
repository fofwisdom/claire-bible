"""Integration tests for content language propagation, mechanical auto-detection, and strict zero-backfill migrations (v99 / client v28)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from claire.accounts.user_home import _build_reply_to
from claire.api import security, server, usercontent
from claire.api.v1.schemas import DocumentDetailResponse, EntitySourceDocument, FeedItemSummary
from claire.ontology.base import Document
from claire.feeds.parse import parse_feed
from claire.ingest.client_extraction import _run_store_transaction
from claire.ingest.service import IngestService
from claire.store import accounts as accounts_store
from claire.store import client_db
from claire.store import db as dbm
from claire.store import document_renditions as renditions_store
from claire.store import federation_opinions as opinions_store
from claire.store import feeds as feeds_store
from claire.store import queries as store_queries
from tests.test_federation_console import PUBLIC_URL, _Client, _db, _isolate, _prepare, _session  # noqa: F401
from claire.core.config import Settings
from claire.store.secrets import SecretService
from claire.federation.media_proxy import verify_media_token  # noqa: F401
from tests.test_usercontent_security import TEST_MASTER_KEY, UC_HOST, _call_asgi, _create_settings, _init_db


def test_zero_backfill_migration_from_pre_v99_and_pre_v28(tmp_path: Path) -> None:
    """Pre-existing NULL language rows across claire.db and client.db stay NULL after v99/v28 migration and render lang=\"\"."""
    db_path = tmp_path / "claire.db"
    conn = dbm.connect(db_path)
    try:
        dbm.init_db(conn)
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, account_id, visibility_epoch, is_public, created_at, updated_at) VALUES (1, 1, 'Pub', 1, 1, 1, 100.0, 100.0)")
        # Simulate pre-v99 schema with NULL language values.
        conn.execute(
            "INSERT INTO documents (id, kb_id, url, title, raw_text, source_type, content_hash, lang, summary_lang, detail_lang, detail, detail_format, detail_html, fetched_at, extraction_status, hidden) "
            "VALUES ('old-ko-doc', 1, 'https://example.com/ko', '한국어 옛 문서', '이 문서는 한국어로 작성된 기존 저장 문서입니다.', 'web', 'hko', NULL, NULL, NULL, '기존 한국어 본문입니다.', 'adoc', '<p>기존 한국어 본문입니다.</p>', 100.0, 'extracted', 0)"
        )
        conn.execute(
            "INSERT INTO extractions (kb_id, document_id, provider, model, prompt_version, raw_response, created_at) "
            "VALUES (1, 'old-ko-doc', 'gemini', 'm', 'v1', ?, 100.0)",
            (json.dumps({"summary": "한국어로 작성된 기존 초록입니다."}),),
        )
        conn.execute(
            "INSERT INTO document_renditions (document_id, kb_id, template, template_version, detail, detail_html, model_lineage, language, created_at, updated_at) "
            "VALUES ('old-ko-doc', 1, 'concise', 'concise-v1', '기존 간결 한국어 본문입니다.', '<p>기존 간결 한국어 본문입니다.</p>', '{}', NULL, 100.0, 100.0)"
        )
        conn.execute("UPDATE meta SET value='98' WHERE key='schema_version'")
        conn.commit()
    finally:
        conn.close()

    # Rebuild a true pre-v99 DB lacking summary_lang/detail_lang/document_renditions.language and migrate it.
    pre_v99_path = tmp_path / "pre_v99.db"
    raw = sqlite3.connect(pre_v99_path)
    try:
        src = sqlite3.connect(db_path)
        try:
            src.backup(raw)
        finally:
            src.close()
        raw.execute("ALTER TABLE documents DROP COLUMN summary_lang")
        raw.execute("ALTER TABLE documents DROP COLUMN detail_lang")
        raw.execute("ALTER TABLE document_renditions DROP COLUMN language")
        raw.execute("UPDATE meta SET value='98' WHERE key='schema_version'")
        raw.commit()
    finally:
        raw.close()

    migrated = dbm.connect(pre_v99_path)
    try:
        dbm.init_db(migrated)
        assert dbm.stored_schema_version(migrated) == dbm.SCHEMA_VERSION
        row = migrated.execute("SELECT lang, summary_lang, detail_lang FROM documents WHERE id='old-ko-doc'").fetchone()
        assert tuple(row) == (None, None, None)
        rrow = migrated.execute("SELECT language FROM document_renditions WHERE document_id='old-ko-doc' AND template='concise'").fetchone()
        assert tuple(rrow) == (None,)
        detail = store_queries.document_detail(migrated, "old-ko-doc", kb_id=1)
        assert detail is not None
        assert (detail["lang"], detail["summary_language"], detail["content_language"]) == (None, None, None)
        concise = renditions_store.get_rendition(migrated, "old-ko-doc", 1, "concise")
        assert concise is not None and concise.language is None
    finally:
        migrated.close()

    # Rebuild a true pre-v28 client.db lacking feed_items.language and containing NULL rows across notes/timeline/opinions/feeds.
    cpath = tmp_path / "client.db"
    cdb = client_db.connect_client_db(cpath)
    try:
        feed, _ = feeds_store.add_feed(cdb, 1, "https://example.com/old.xml", now=100.0)
        cdb.execute("INSERT INTO feed_items (account_id, feed_id, item_key, title, summary, content, fetched_at) VALUES (1, ?, 'old-feed-1', '한국어 피드', '기존 피드 요약입니다.', '<p>기존 피드 본문입니다.</p>', 100.0)", (feed["id"],))
        cdb.execute(
            "INSERT INTO federation_notes (public_id, account_id, content_text, content_html, language, published_at, updated_at) "
            "VALUES (9001, 1, '기존에 저장된 한국어 노트 본문입니다.', '<p>기존에 저장된 한국어 노트 본문입니다.</p>', NULL, 100.0, 100.0)"
        )
        cdb.execute(
            "INSERT INTO federation_timeline_items (account_id, object_iri, object_type, author_iri, author_json, content_html, language, in_timeline, published_at, received_at) "
            "VALUES (1, 'https://remote.example/old/1', 'Note', 'https://remote.example/u/a', '{}', '<p>기존에 저장된 영어 타임라인 게시물입니다.</p>', NULL, 1, 100.0, 100.0)"
        )
        opinions_store.ensure_schema(cdb)
        cdb.execute(
            "INSERT INTO federation_opinions (object_iri, opinion_iri, parent_iri, kind, source, author_iri, author_name, author_handle, content_html, language, published, fetched_at) "
            "VALUES ('https://local.example/doc/1', 'https://remote.example/op/1', 'https://local.example/doc/1', 'reply', 'fetched', 'https://remote.example/u/b', 'B', '@b@remote.example', '<p>기존에 저장된 한국어 의견입니다.</p>', NULL, 100.0, 100.0)"
        )
        cdb.execute("ALTER TABLE feed_items DROP COLUMN language")
        cdb.execute("UPDATE client_meta SET value='27' WHERE key='schema_version'")
        cdb.commit()
    finally:
        cdb.close()

    migrated_c = client_db.connect_client_db(cpath)
    try:
        assert migrated_c.execute("SELECT value FROM client_meta WHERE key='schema_version'").fetchone()[0] == "28"
        assert tuple(migrated_c.execute("SELECT language FROM feed_items WHERE item_key='old-feed-1'").fetchone()) == (None,)
        assert tuple(migrated_c.execute("SELECT language FROM federation_notes WHERE public_id=9001").fetchone()) == (None,)
        assert tuple(migrated_c.execute("SELECT language FROM federation_timeline_items WHERE object_iri='https://remote.example/old/1'").fetchone()) == (None,)
        assert tuple(migrated_c.execute("SELECT language FROM federation_opinions WHERE opinion_iri='https://remote.example/op/1'").fetchone()) == (None,)
    finally:
        migrated_c.close()


def test_note_auto_detect_explicit_override_clear_and_patch_redetection(tmp_path: Path) -> None:
    """Note POST/PATCH uses deterministic detection with no preferred_languages fallback."""
    settings, alpha, _beta = _prepare(tmp_path)
    _db(settings, lambda conn: conn.execute("UPDATE accounts SET profile_public=1, preferred_languages='[\"ko\",\"en\"]' WHERE id=?", (alpha,)))
    app = server.create_app(cast(Any, settings), SimpleNamespace(provider=SimpleNamespace(name="stub")))
    with TestClient(app, base_url=PUBLIC_URL) as tc:
        client = _Client(tc)
        sess = _session(cast(Any, settings), alpha)

        # Auto-detect Japanese despite Korean/English preferred_languages.
        ja_res = client.request("POST", "/api/federation/notes", session=sess, json={"content": "今日はとても良い天気ですね。"})
        assert ja_res.status_code == 201, ja_res.text
        ja_note = ja_res.json()["note"]
        assert ja_note["language"] == "ja"

        # Explicit override is stored verbatim (valid BCP-47 tag).
        ex_res = client.request("POST", "/api/federation/notes", session=sess, json={"content": "This is clearly an English paragraph about testing.", "language": "de"})
        assert ex_res.status_code == 201, ex_res.text
        assert ex_res.json()["note"]["language"] == "de"

        # Indeterminate note stays None (never falls back to preferred_languages).
        ind_res = client.request("POST", "/api/federation/notes", session=sess, json={"content": "OK 2026 !!"})
        assert ind_res.status_code == 201, ind_res.text
        assert ind_res.json()["note"]["language"] is None

        # PATCH with omitted language and changed content re-detects mechanically.
        p1 = client.request("PATCH", f"/api/federation/notes/{ja_note['id']}", session=sess, json={"content": "This note has been rewritten in clear English prose."})
        assert p1.status_code == 200, p1.text
        assert p1.json()["note"]["language"] == "en"

        # PATCH with omitted language and unchanged content preserves explicit/current language.
        p2 = client.request("PATCH", f"/api/federation/notes/{ex_res.json()['note']['id']}", session=sess, json={"sensitive": True})
        assert p2.status_code == 200, p2.text
        assert p2.json()["note"]["language"] == "de"

        # PATCH with language: null or "" clears to None.
        p3 = client.request("PATCH", f"/api/federation/notes/{ja_note['id']}", session=sess, json={"language": None})
        assert p3.status_code == 200, p3.text
        assert p3.json()["note"]["language"] is None

        p4 = client.request("PATCH", f"/api/federation/notes/{ex_res.json()['note']['id']}", session=sess, json={"language": ""})
        assert p4.status_code == 200, p4.text
        assert p4.json()["note"]["language"] is None


def test_document_ingest_client_extraction_renditions_feeds_reply_to_and_api_v1(tmp_path: Path) -> None:
    """Verify lang/summary_language/content_language/language propagation across stores, client extraction, feeds, reply_to, and API v1."""
    # Use a real Settings instance for /api/v1/* routes.
    from claire.store import auth_db

    data_dir = tmp_path / "v1data"
    data_dir.mkdir(parents=True, exist_ok=True)
    plugins_dir = tmp_path / "v1plugins"
    plugins_dir.mkdir(parents=True, exist_ok=True)
    settings = Settings(
        _env_file=None,
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN=PUBLIC_URL,
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PLUGINS_DIR=str(plugins_dir),
    )
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        store = accounts_store.AccountStore(conn)
        store.complete_setup(1, username="admin_v1", display_name="Admin")
        store.set_setting("mode", "network", updated_by=1)
        alpha = 1
        conn.commit()
    finally:
        conn.close()
    auth = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
    auth.close()
    app = server.create_app(cast(Any, settings), SimpleNamespace(provider=SimpleNamespace(name="stub")))
    with TestClient(app, base_url=PUBLIC_URL) as tc:
        client = _Client(tc)
        sess = _session(cast(Any, settings), alpha)

        conn = dbm.connect_existing(settings.db_file)
        try:
            row = conn.execute("SELECT id, number FROM knowledge_bases WHERE account_id=? AND is_personal=1", (alpha,)).fetchone()
            if row is None:
                kb_num = "100000000000000001"
                cur = conn.execute(
                    "INSERT INTO knowledge_bases (seq, label, account_id, number, is_personal, visibility_epoch, is_public, created_at, updated_at) VALUES (10, '', ?, ?, 1, 1, 1, 100.0, 100.0)",
                    (alpha, int(kb_num)),
                )
                assert cur.lastrowid is not None
                kb_id = int(cur.lastrowid)
                conn.commit()
            else:
                kb_id, kb_num = int(row[0]), str(row[1])
            doc = Document(
                id="doc-xling-1",
                url="https://example.com/en-source",
                title="Cross-lingual technical report",
                raw_text="This is a full English source document discussing distributed storage protocols and determinism.",
                source_type="web",
                content_hash="hx1",
                lang="en",
            )
            dbm.insert_document(conn, doc, kb_id=kb_id)
            dbm.set_document_detail(conn, doc.id, "이 문서는 분산 저장소 프로토콜에 대한 한국어 상세 정리본입니다.", format="adoc", html="<p>이 문서는 분산 저장소 프로토콜에 대한 한국어 상세 정리본입니다.</p>", kb_id=kb_id)
            dbm.set_document_summary_lang(conn, doc.id, "ko", kb_id=kb_id)
            dbm.log_extraction(conn, document_id=doc.id, kb_id=kb_id, provider="gemini", model="m", prompt_version="v1", raw_response=json.dumps({"summary": "한국어 요약 초록입니다."}))
            renditions_store.store_additional(conn, doc.id, kb_id, template="concise", detail="This concise rendition is written in English prose for international readers.", lineage={"provider": "stub"})
            conn.commit()

            detail = store_queries.document_detail(conn, doc.id, kb_id=kb_id)
            assert detail is not None
            assert (detail["lang"], detail["summary_language"], detail["content_language"]) == ("en", "ko", "ko")
            concise = renditions_store.get_rendition(conn, doc.id, kb_id, "concise")
            assert concise is not None and concise.language == "en"

            # Verify SealedModel validation for API v1 schemas.
            validated_src = EntitySourceDocument.model_validate({
                "id": doc.id,
                "title": doc.title,
                "summary": detail["summary"],
                "lang": detail["lang"],
                "summary_language": detail["summary_language"],
                "content_language": detail["content_language"],
            })
            assert (validated_src.lang, validated_src.summary_language, validated_src.content_language) == ("en", "ko", "ko")
            validated_feed = FeedItemSummary.model_validate({"id": 1, "feed_id": 1, "title": "Feed", "text": "Bonjour", "fetched_at": 1.0, "unread": True, "starred": False, "language": "fr"})
            assert validated_feed.language == "fr"
            assert "lang" in DocumentDetailResponse.model_fields
            assert "summary_language" in DocumentDetailResponse.model_fields
            assert "content_language" in DocumentDetailResponse.model_fields
        finally:
            conn.close()

        # Verify API v1 PATCH /api/v1/kbs/{kb}/documents/{doc_id} lang normalize, clear, and 400 invalid_lang.
        bad = client.request("PATCH", f"/api/v1/kbs/{kb_num}/documents/doc-xling-1", session=sess, json={"lang": "invalid_tag_123"})
        assert bad.status_code == 400 and bad.json()["error"]["code"] == "invalid_lang"

        ok = client.request("PATCH", f"/api/v1/kbs/{kb_num}/documents/doc-xling-1", session=sess, json={"lang": "zh-hans"})
        assert ok.status_code == 200, ok.text
        assert ok.json()["lang"] == "zh-Hans"

        cleared = client.request("PATCH", f"/api/v1/kbs/{kb_num}/documents/doc-xling-1", session=sess, json={"lang": ""})
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["lang"] is None

        # Verify API v1 document detail & renditions carry language fields.
        got = client.request("GET", f"/api/v1/kbs/{kb_num}/documents/doc-xling-1", session=sess)
        assert got.status_code == 200, got.text
        assert got.json()["summary_language"] == "ko"
        assert got.json()["content_language"] == "ko"
        rends = client.request("GET", f"/api/v1/kbs/{kb_num}/documents/doc-xling-1/renditions", session=sess)
        assert rends.status_code == 200, rends.text
        by_tpl = {r["template"]: r["language"] for r in rends.json()["renditions"]}
        assert by_tpl["concise"] == "en"

        # Verify IngestService.regenerate_components preserves summary_lang detection helper presence.
        assert hasattr(IngestService, "regenerate_components")
        assert callable(_run_store_transaction)

        # Verify reply_to helper propagates language from timeline fallback.
        main_conn = dbm.connect_existing(settings.db_file, readonly=True)
        cdb = client_db.connect_client_existing(client_db.client_db_path(settings.db_file))
        try:
            acct = accounts_store.AccountStore(main_conn).get(alpha)
            assert acct is not None
            feed, _ = feeds_store.add_feed(cdb, alpha, "https://example.com/fr.xml", now=100.0)
            parsed = parse_feed(b'<rss version="2.0"><channel><title>FR</title><language>fr</language><item><guid>g1</guid><title>Titre</title><description>Bonjour tout le monde, ceci est un article en francais.</description></item></channel></rss>')
            feeds_store.store_items(cdb, account_id=alpha, feed_id=feed["id"], items=list(parsed.items), now=200.0)
            items = feeds_store.list_items(cdb, alpha, limit=10)
            assert items[0]["language"] == "fr"

            cdb.execute(
                "INSERT INTO federation_timeline_items (account_id, object_iri, object_type, author_iri, author_json, content_html, language, in_timeline, published_at, received_at) "
                "VALUES (?, 'https://remote.example/p/1', 'Note', 'https://remote.example/u/1', ?, '<p>Bonjour</p>', 'fr', 1, 100.0, 100.0)",
                (alpha, json.dumps({"iri": "https://remote.example/u/1", "name": "U", "handle": "@u@remote.example"})),
            )
            cdb.commit()
            reply_to = _build_reply_to(
                main_conn,
                cdb,
                account=acct,
                object_iri="https://example.org/reply/1",
                in_reply_to_iri="https://remote.example/p/1",
                origin=PUBLIC_URL,
                handle_host="claire.example",
                claire_hosts=set(),
            )
            assert reply_to is not None and reply_to["language"] == "fr"
        finally:
            cdb.close()
            main_conn.close()


@pytest.mark.asyncio
async def test_usercontent_routes_emit_cb_prose_and_exact_lang_without_ko_guess(tmp_path: Path) -> None:
    """render_doc_route, render_feed_route, render_remote_rendition_route, and remote_item_response emit .cb-prose and explicit lang or lang=\"\"."""
    settings = _create_settings(tmp_path)
    _init_db(settings.db_file)
    now = time.time()
    rr_iri = "https://peer.example/renditions/1"
    rr_key = hashlib.sha256(rr_iri.encode("utf-8")).hexdigest()[:16]
    rr_null_iri = "https://peer.example/renditions/null"
    rr_null_key = hashlib.sha256(rr_null_iri.encode("utf-8")).hexdigest()[:16]

    conn = dbm.connect(settings.db_file)
    try:
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, account_id, visibility_epoch, is_public, created_at, updated_at) VALUES (1, 1, 'Pub', 1, 1, 1, 100.0, 100.0)")
        conn.execute("INSERT INTO documents (id, kb_id, url, title, raw_text, detail_lang, detail_html, hidden) VALUES ('42', 1, 'https://example.com/ja', 'JA Doc', 'ja', 'ja', '<p>日本語の本文です。</p>', 0)")
        conn.execute("INSERT INTO documents (id, kb_id, url, title, raw_text, lang, summary_lang, detail_lang, detail_html, hidden) VALUES ('43', 1, 'https://example.com/null', 'Null Doc', '한국어 원문입니다.', NULL, NULL, NULL, '<p>한국어 본문입니다.</p>', 0)")
        conn.execute(
            "INSERT INTO remote_renditions (iri, domain, source_key, template, account_iri, name, body_iri, body_hash, cached_body_hash, body_html, language, fetched_at, expires_at) "
            "VALUES (?, 'peer.example', 'src1', 'concise', 'https://peer.example/a', 'EN', 'https://peer.example/b1', 'h1', 'h1', '<p>English rendition.</p>', 'en', ?, ?)",
            (rr_iri, now, now + 3600),
        )
        conn.execute(
            "INSERT INTO remote_renditions (iri, domain, source_key, template, account_iri, name, body_iri, body_hash, cached_body_hash, body_html, language, fetched_at, expires_at) "
            "VALUES (?, 'peer.example', 'src2', 'concise', 'https://peer.example/a', 'KO', 'https://peer.example/b2', 'h2', 'h2', '<p>한국어 원격 정리본입니다.</p>', NULL, ?, ?)",
            (rr_null_iri, now, now + 3600),
        )
        conn.commit()
    finally:
        conn.close()

    cdb = client_db.connect_client_db(client_db.client_db_path(settings.db_file))
    try:
        feed, _ = feeds_store.add_feed(cdb, 1, "https://example.com/feed.xml", now=now)
        cdb.execute("INSERT INTO feed_items (account_id, feed_id, item_key, title, content, language, fetched_at) VALUES (1, ?, 'f1', 'Title', '<p>Bonjour le monde.</p>', 'fr', ?)", (feed["id"], now))
        feed_item_id = int(cdb.execute("SELECT id FROM feed_items WHERE item_key='f1'").fetchone()[0])
        cdb.commit()
    finally:
        cdb.close()

    sec = SecretService(master_key=TEST_MASTER_KEY)
    app = security.wrap_web_app(Starlette(), settings, secret_service=sec)

    # render_doc_route with explicit lang="ja".
    st, _h, body = await _call_asgi(app, "/render/doc/42")
    text = body.decode("utf-8")
    assert st == 200
    assert '<html lang="ja">' in text
    assert '<link rel="stylesheet" href="/static/css/prose.css">' in text
    assert '<article class="cb-document-content doc-content cb-prose" lang="ja">' in text

    # render_doc_route with NULL language stays lang="" (never guesses "ko").
    st, _h, body = await _call_asgi(app, "/render/doc/43")
    text = body.decode("utf-8")
    assert st == 200
    assert '<html lang="">' in text
    assert '<article class="cb-document-content doc-content cb-prose" lang="">' in text

    # render_feed_route passes item["language"] = "fr".
    ftok = usercontent.create_remote_token(1, feed_item_id, secret_service=sec, now=now, kind=usercontent.FEED_TOKEN_KIND)
    st, _h, body = await _call_asgi(app, f"/render/feed/{feed_item_id}", host=UC_HOST, query=f"t={ftok}")
    text = body.decode("utf-8")
    assert st == 200
    assert '<body class="cb-prose" lang="fr">' in text
    assert ".cb-prose:is(:lang(ko), :lang(ja))" in text
    assert "word-break: keep-all" in text
    assert "@container cb-prose (max-inline-size: 20em)" in text
    assert "hanging-punctuation: allow-end" in text

    # render_remote_rendition_route preserves "en" and keeps NULL as lang="" (no "ko" guess).
    tok_en = usercontent.create_public_render_token("remote_rendition", rr_key, secret_service=sec, now=now)
    st, _h, body = await _call_asgi(app, f"/render/remote-rendition/{rr_key}", host=UC_HOST, query=f"t={tok_en}")
    assert st == 200 and '<body class="cb-prose" lang="en">' in body.decode("utf-8")

    tok_null = usercontent.create_public_render_token("remote_rendition", rr_null_key, secret_service=sec, now=now)
    st, _h, body = await _call_asgi(app, f"/render/remote-rendition/{rr_null_key}", host=UC_HOST, query=f"t={tok_null}")
    assert st == 200 and '<body class="cb-prose" lang="">' in body.decode("utf-8")

    # remote_item_response normalizes invalid/"und" tags to lang="".
    resp = usercontent.remote_item_response(content_html="<p>Text</p>", attachments=[], language="und", frame_ancestors=PUBLIC_URL)
    assert '<body class="cb-prose" lang="">' in bytes(resp.body).decode("utf-8")


def test_mark_bare_url_links_tags_only_bare_urls() -> None:
    src = (
        '<p>'
        '<a href="https://www.yna.co.kr/view/AKR20261217068500009">https://www.yna.co.kr/view/AKR20261217068500009</a> '
        '<a href="https://example.org/docs/guide" rel="noopener">example.org/docs/guide</a> '
        '<a href="https://www.example.org/page" class="ext">www.example.org/page</a> '
        '<a href="https://github.com/mastodon/mastodon/releases">GitHub releases page</a> '
        '<a href="https://a.example/users/alice" class="u-url mention">@alice@a.example</a> '
        '<a href="https://a.example/tags/news" class="mention hashtag" rel="tag">#news</a> '
        '<a href="https://a.example/ref" class="xref">example.org/ref</a>'
        '</p>'
    )
    out = usercontent.mark_bare_url_links(src)
    assert '<a href="https://www.yna.co.kr/view/AKR20261217068500009" class="cb-prose-url">https://www.yna.co.kr/view/AKR20261217068500009</a>' in out
    assert '<a href="https://example.org/docs/guide" rel="noopener" class="cb-prose-url">example.org/docs/guide</a>' in out
    assert '<a href="https://www.example.org/page" class="ext cb-prose-url">www.example.org/page</a>' in out
    assert '<a href="https://github.com/mastodon/mastodon/releases">GitHub releases page</a>' in out
    assert '<a href="https://a.example/users/alice" class="u-url mention">@alice@a.example</a>' in out
    assert '<a href="https://a.example/tags/news" class="mention hashtag" rel="tag">#news</a>' in out
    assert '<a href="https://a.example/ref" class="xref">example.org/ref</a>' in out
