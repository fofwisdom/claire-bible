"""Wave 3 FEP-22cd end-to-end & unit tests:
- Outbound Lane A (Article, public Note/Question, body->post zero-cost reuse, strict public-only gate, 60s coalesced Update)
- Outbound Lane B (/body inLanguage + manifest, /body/translations/{lang} signed access & 404 without on-demand translation)
- Inbound FEP-22cd/langmap sanitization & storage in remote_object_translations
- 3-tier lookup (publisher -> cache -> provider), 0 provider calls/usage on publisher hit, non-public isolation & auto-refusal
- Silvercord language detection (no blind 'ko') & remote rendition ?lang= authenticated sandboxed frame
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from starlette.testclient import TestClient

from claire.api import federation_routes, server
from claire.api.accounts_routes import translation as translation_routes
from claire.federation import remote_renditions
from claire.ingest.source_key import source_key
from claire.store import accounts as accounts_store
from claire.store import client_db
from claire.store import db as dbm
from claire.store import document_renditions as renditions_store
from claire.store import federation as federation_store
from claire.store import federation_notes as notes_store
from claire.store import permalinks
from claire.store import translations as translations_store
from claire.translation import published as published_translations
from claire.translation import service as translation_service
from claire.translation import sources as translation_sources
from tests.test_federation_routes import ALICE_THEME_ID, OBJECT_ID, _isolate, internal  # noqa: F401
from tests.test_public_directory import _setup_network_env
from tests.test_user_home_ap import PUBLIC_URL, _prepare, _session

ADMIN_ID = 1


def _headers(session: str) -> dict[str, str]:
    return {"Cookie": f"claire_session={session}", "Origin": PUBLIC_URL}


def test_outbound_fep22cd_lane_a_body_reuse_and_strict_public_gate(internal) -> None:  # noqa: F811
    """Priority 1 & 2 outbound publishing reads ONLY stored_translations with matching source_hash, reuses part=body for part=post at 0 cost, and omits non-public notes."""
    origin = internal.settings.public_url.rstrip("/")
    conn = dbm.connect_existing(internal.settings.db_file)
    client = client_db.connect_client_existing(client_db.client_db_path(internal.settings.db_file))
    try:
        conn.execute(
            "UPDATE documents SET lang='en', detail='= English Rendition\n\nBody paragraph.', detail_html='<p>Body paragraph.</p>' WHERE id='doc-published'"
        )
        conn.execute(
            "INSERT INTO extractions (kb_id, document_id, provider, model, prompt_version, raw_response, created_at) VALUES (?, 'doc-published', 'gemini', 'm', 'v1', ?, 1.0)",
            (ALICE_THEME_ID, json.dumps({"summary": "English abstract."})),
        )
        conn.commit()
        doc_iri = f"{origin}/ap/objects/{OBJECT_ID}"
        body_src = translation_sources.object_source(conn, client, origin=origin, iri=doc_iri, part="body", reader_account_id=internal.alice, settings_lang=None)
        assert body_src is not None
        body_plan = translation_service.plan(body_src)
        assert len(body_plan.texts) == 3
        # Store ONLY part="body" translation (no part="post" row!).
        translations_store.put(
            client,
            doc_iri,
            "body",
            "fr",
            source_texts=body_plan.texts,
            provider="deepl",
            source_language="en",
            texts=["<p>Paragraphe du corps.</p>", "Version française", "Résumé en français."],
            characters=40,
            now=1800000400.0,
            source_updated_at=1800000399.0,
        )

        # Public note with poll & attachment + non-public note with stored translation attempt.
        pub_note = notes_store.add_note(
            client,
            account_id=internal.alice,
            salt=b"notesalt",
            taken=lambda _n: False,
            in_reply_to_iri=None,
            audience_iri=None,
            content_text="Choose one",
            content_html="<p>Choose one</p>",
            mentions=[],
            summary="CW",
            sensitive=True,
            language="en",
            tags=[],
            now=1800000400.0,
            poll={"multiple": False, "options": [{"title": "Yes", "votes_count": 0}, {"title": "No", "votes_count": 0}], "voters_count": 0, "closed_at": None, "closed": False},
            visibility="public",
        )
        priv_note = notes_store.add_note(
            client,
            account_id=internal.alice,
            salt=b"notesalt",
            taken=lambda _n: False,
            in_reply_to_iri=None,
            audience_iri=None,
            content_text="Secret DM",
            content_html="<p>Secret DM</p>",
            mentions=[],
            summary=None,
            sensitive=False,
            language="en",
            tags=[],
            now=1800000400.0,
            visibility="direct",
            direct_recipients=["https://remote.example/users/dan"],
        )
        pub_note_iri = f"{origin}/ap/objects/{pub_note.public_id}"
        pub_src = translation_sources.object_source(conn, client, origin=origin, iri=pub_note_iri, part="post", reader_account_id=internal.alice, settings_lang=None)
        assert pub_src is not None
        pub_plan = translation_service.plan(pub_src)
        translations_store.put(
            client,
            pub_note_iri,
            "post",
            "ko",
            source_texts=pub_plan.texts,
            provider="deepl",
            source_language="en",
            texts=["<p>하나를 선택하세요</p>", "주의", "네", "아니요"],
            characters=25,
            now=1800000410.0,
        )
        # Even if a stale stored_translations row existed for a non-public note, Decision 4A blocks publishing it.
        priv_note_iri = f"{origin}/ap/objects/{priv_note.public_id}"
        translations_store.put(
            client,
            priv_note_iri,
            "post",
            "ko",
            source_texts=["<p>Secret DM</p>"],
            provider="deepl",
            source_language="en",
            texts=["<p>비밀 DM</p>"],
            characters=9,
            now=1800000410.0,
        )
        client.commit()
    finally:
        client.close()
        conn.close()

    # Lane A Article reuses part="body" -> part="post" at zero cost.
    obj_resp = internal.get(f"/objects/{OBJECT_ID}")
    assert obj_resp.status_code == 200
    obj_json = obj_resp.json()
    assert len(obj_json["translations"]) == 1
    tr_art = obj_json["translations"][0]
    assert tr_art["language"] == "fr"
    assert tr_art["name"] == "Version française"
    assert tr_art["summary"] == "<p>Résumé en français.</p>"
    assert "<p>Résumé en français.</p>" in tr_art["content_html"]
    assert tr_art["translator_iri"] == f"{origin}/ap/actors/server"
    assert tr_art["source_updated"] == "2026-12-16T00:00:00Z" or tr_art["source_updated"].endswith("Z")
    assert tr_art["url"].endswith(f"/ap/objects/{OBJECT_ID}/body/translations/fr")

    # Lane A public Question emits translations; non-public DM note strictly omits them.
    pub_note_resp = internal.get(f"/notes/{pub_note.public_id}")
    assert pub_note_resp.status_code == 200
    assert pub_note_resp.json()["translations"][0]["poll_options"] == ["네", "아니요"]
    priv_note_resp = internal.get(f"/notes/{priv_note.public_id}")
    assert priv_note_resp.status_code == 200
    assert priv_note_resp.json()["translations"] == []

    # Withdrawn Article clears translations.
    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        obj = federation_store.get_object(conn, OBJECT_ID)
        assert obj is not None
        federation_store.withdraw_object(conn, obj, now=1800000500.0)
        conn.commit()
    finally:
        conn.close()
    assert internal.get(f"/objects/{OBJECT_ID}").json()["translations"] == []


def test_coalesced_60s_update_and_three_tier_lookup_and_non_public_isolation(tmp_path: Path) -> None:
    """Verify:
    - Decision 1A 60s coalesced Update on federation_outbox / federation_client_outbox (deduplicated)
    - Tier 1 (publisher) hits at 0 provider cost / 0 usage even with provider=none
    - Tier 1 Lane B rendition body probe verifies body_hash and sanitizes HTML
    - Non-public notes block auto mode, isolate per account in private_translations, and block cross-account _remote_source
    """
    settings, member_id = _prepare(tmp_path)
    calls: list[httpx.Request] = []

    def _mock_deepl(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        payload = json.loads(req.content)
        return httpx.Response(
            200,
            json={"translations": [{"text": f"[KO] {t}", "detected_source_language": "EN"} for t in payload["text"]]},
        )

    translation_routes.set_transport_for_tests(httpx.MockTransport(_mock_deepl))
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    admin_hdrs = _headers(_session(settings, ADMIN_ID))
    member_hdrs = _headers(_session(settings, member_id))

    # Prepare local public note, local DM note, remote public & DM timeline items, and cached remote rendition.
    conn = dbm.connect_existing(settings.db_file)
    client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file))
    try:
        doc_obj_id = int(conn.execute("SELECT public_id FROM federation_objects WHERE document_id='doc-uh-1'").fetchone()[0])
        admin_public_id = int(conn.execute("SELECT public_id FROM accounts WHERE id=?", (ADMIN_ID,)).fetchone()[0])
        conn.execute("UPDATE documents SET lang='en', detail='= English Title\n\nBody text.', detail_html='<p>Body text.</p>' WHERE id='doc-uh-1'")
        pub_note = notes_store.add_note(
            client,
            account_id=member_id,
            salt=b"salt",
            taken=lambda _n: False,
            in_reply_to_iri=None,
            audience_iri=None,
            content_text="Public English note",
            content_html="<p>Public English note</p>",
            mentions=[],
            summary=None,
            sensitive=False,
            language="en",
            tags=[],
            now=1800000000.0,
            visibility="public",
        )
        dm_note = notes_store.add_note(
            client,
            account_id=member_id,
            salt=b"salt",
            taken=lambda _n: False,
            in_reply_to_iri=None,
            audience_iri=None,
            content_text="Private DM English note",
            content_html="<p>Private DM English note</p>",
            mentions=[],
            summary=None,
            sensitive=False,
            language="en",
            tags=[],
            now=1800000000.0,
            visibility="direct",
            direct_recipients=[f"{PUBLIC_URL}/ap/actors/{admin_public_id}"],
        )
        remote_pub_iri = "https://remote.example/notes/pub-tr-1"
        remote_dm_iri = "https://remote.example/notes/dm-tr-1"
        client.execute(
            "INSERT INTO federation_timeline_items (account_id, object_iri, object_type, author_iri, author_json, content_html, language, visibility, received_at) "
            "VALUES (?, ?, 'Note', 'https://remote.example/users/dan', '{}', '<p>Bonjour</p>', 'fr', 'public', 1800000000.0)",
            (member_id, remote_pub_iri),
        )
        client.execute(
            "INSERT INTO federation_timeline_items (account_id, object_iri, object_type, author_iri, author_json, content_html, language, visibility, received_at) "
            "VALUES (?, ?, 'Note', 'https://remote.example/users/dan', '{}', '<p>Secret remote DM</p>', 'en', 'direct', 1800000000.0)",
            (member_id, remote_dm_iri),
        )
        translations_store.put_remote_batch(
            client,
            "public",
            remote_pub_iri,
            [{"language": "ko", "origin": "fep22cd", "content_html": "<p>원문 서버 안녕하세요</p><script>xss()</script>"}],
            now=1800000000.0,
        )
        client.commit()
        conn.commit()
    finally:
        client.close()
        conn.close()

    try:
        with TestClient(app, base_url=PUBLIC_URL) as tc:
            assert tc.patch("/api/me", headers=admin_hdrs, json={"preferred_languages": ["ko"]}).status_code == 200
            assert tc.patch("/api/me", headers=member_hdrs, json={"preferred_languages": ["ko"]}).status_code == 200

            # 1. Even BEFORE configuring any provider (provider=none), Tier 1 publisher translation works at 0 cost!
            pub_hit = tc.post("/api/translations", headers=admin_hdrs, json={"object": remote_pub_iri, "part": "post", "mode": "manual"})
            assert pub_hit.status_code == 200
            body_pub = pub_hit.json()
            assert body_pub["translated"] is True and body_pub["origin"] == "publisher" and body_pub["provider"] == "fep22cd"
            assert body_pub["content_html"] == "<p>원문 서버 안녕하세요</p>"
            assert "<script" not in body_pub["content_html"]
            assert calls == []

            # 2. Configure DeepL for Tier 3.
            assert tc.put("/api/admin/translation", headers=admin_hdrs, json={"provider": "deepl", "api_key": "test-key:fx"}).status_code == 200
            assert tc.put("/api/translations/preference", headers=member_hdrs, json={"auto": "unlisted"}).status_code == 200

            # 3. Non-public notes block mode="auto" (even when auto="unlisted"!).
            dm_iri = f"{PUBLIC_URL}/ap/objects/{dm_note.public_id}"
            assert tc.post("/api/translations", headers=member_hdrs, json={"object": dm_iri, "part": "post", "mode": "auto"}).json() == {"translated": False, "reason": "auto_off", "source_language": "en", "target_language": "ko"}
            assert tc.post("/api/translations", headers=member_hdrs, json={"object": remote_dm_iri, "part": "post", "mode": "auto"}).json() == {"translated": False, "reason": "auto_off", "source_language": "en", "target_language": "ko"}
            assert calls == []

            # 4. Non-public local/remote notes work with mode="manual", store in private_translations (NEVER stored_translations), and block unauthorized readers.
            dm_manual = tc.post("/api/translations", headers=member_hdrs, json={"object": dm_iri, "part": "post", "mode": "manual"})
            assert dm_manual.status_code == 200 and dm_manual.json()["origin"] == "provider"
            # Second manual call hits Tier 2 private_translations ("cache").
            dm_cached = tc.post("/api/translations", headers=member_hdrs, json={"object": dm_iri, "part": "post", "mode": "manual"})
            assert dm_cached.status_code == 200 and dm_cached.json()["origin"] == "cache" and len(calls) == 1
            # Admin is NOT in direct_recipients of remote_dm_iri -> 404 (no cross-account _remote_source leak!).
            assert tc.post("/api/translations", headers=admin_hdrs, json={"object": remote_dm_iri, "part": "post", "mode": "manual"}).status_code == 404
            # Admin IS in direct_recipients of dm_note -> gets own private translation (not member's row!), so provider runs for admin.
            dm_admin = tc.post("/api/translations", headers=admin_hdrs, json={"object": dm_iri, "part": "post", "mode": "manual"})
            assert dm_admin.status_code == 200 and dm_admin.json()["origin"] == "provider" and len(calls) == 2

            # 5. Public note & public document Tier 3 writes to stored_translations and enqueues coalesced 60s Update!
            pub_note_iri = f"{PUBLIC_URL}/ap/objects/{pub_note.public_id}"
            r_note = tc.post("/api/translations", headers=admin_hdrs, json={"object": pub_note_iri, "part": "post", "mode": "manual"})
            assert r_note.status_code == 200 and r_note.json()["origin"] == "provider"
            r_doc = tc.post("/api/translations", headers=admin_hdrs, json={"object": f"{PUBLIC_URL}/ap/objects/{doc_obj_id}", "part": "body", "mode": "manual"})
            assert r_doc.status_code == 200 and r_doc.json()["origin"] == "provider"
            # Translating into a second language while pending coalesced Update exists does NOT create a duplicate pending task.
            assert tc.patch("/api/me", headers=admin_hdrs, json={"preferred_languages": ["ja"]}).status_code == 200
            r_doc_ja = tc.post("/api/translations", headers=admin_hdrs, json={"object": f"{PUBLIC_URL}/ap/objects/{doc_obj_id}", "part": "body", "mode": "manual"})
            assert r_doc_ja.status_code == 200 and r_doc_ja.json()["origin"] == "provider"

            conn = dbm.connect_existing(settings.db_file)
            client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file))
            try:
                assert client.execute("SELECT COUNT(*) FROM stored_translations WHERE object_iri=?", (dm_iri,)).fetchone()[0] == 0
                assert client.execute("SELECT COUNT(*) FROM private_translations WHERE object_iri=?", (dm_iri,)).fetchone()[0] == 2
                note_tasks = client.execute("SELECT kind, ref_id, lease_until, created_at FROM federation_client_outbox WHERE ref_id=? AND kind='update_note' AND status='pending'", (pub_note.public_id,)).fetchall()
                assert len(note_tasks) == 1
                assert float(note_tasks[0][2]) == pytest.approx(float(note_tasks[0][3]) + 60.0, abs=0.01)
                obj_tasks = conn.execute("SELECT kind, object_public_id, lease_until, created_at FROM federation_outbox WHERE object_public_id=? AND kind='update' AND status='pending'", (doc_obj_id,)).fetchall()
                assert len(obj_tasks) == 1
                assert float(obj_tasks[0][2]) == pytest.approx(float(obj_tasks[0][3]) + 60.0, abs=0.01)
                # Not leased before 60s, leased after 60s!
                t0 = float(obj_tasks[0][3])
                assert [t for t in federation_store.lease_outbox_tasks(conn, account_ids=[member_id], now=t0 + 30.0, lease_seconds=30.0, limit=10) if t.kind == "update"] == []
                assert notes_store.lease_interaction_tasks(client, account_ids=[member_id], now=float(note_tasks[0][3]) + 30.0, lease_seconds=30.0, limit=10) == []
                assert len([t for t in federation_store.lease_outbox_tasks(conn, account_ids=[member_id], now=t0 + 61.0, lease_seconds=30.0, limit=10) if t.kind == "update"]) == 1
                assert len(notes_store.lease_interaction_tasks(client, account_ids=[member_id], now=float(note_tasks[0][3]) + 61.0, lease_seconds=30.0, limit=10)) == 1
            finally:
                client.close()
                conn.close()
    finally:
        translation_routes.set_transport_for_tests(None)


def test_tier1_remote_rendition_probe_verifies_hash_and_silvercord_lang_frame(tmp_path: Path) -> None:
    """Verify:
    - Tier 1 remote rendition probe checks body_hash, sanitizes HTML, caches in remote_rendition_translations
    - Silvercord exposes remote_renditions {body_iri, language} ONLY for signed-in viewer
    - GET /silvercord/{token}/renditions/remote/{key}?lang= requires signed-in viewer and renders inside sandboxed usercontent.remote_item_response
    """
    s, env = _setup_network_env(tmp_path)
    key = source_key("https://arxiv.org/abs/2401.00001")
    remote_iri = "https://b.example/ap/objects/9901"
    remote_body_iri = f"{remote_iri}/body"
    raw_body = "= English Rendition\n\nRemote body text."
    digest = hashlib.sha256(raw_body.encode("utf-8")).hexdigest()
    manifest = [{"inLanguage": "ko", "translator": "https://b.example/ap/actors/server", "sourceUpdated": "2026-12-16T00:00:00Z", "url": f"{remote_body_iri}/translations/ko"}]

    conn = dbm.connect_existing(env["db_file"])
    try:
        now = time.time()
        alice_session = accounts_store.create_account_session(conn, account_id=env["alice_id"], scope="owner")
        conn.execute("UPDATE documents SET source_key=?, source_id_version=1, lang='en', detail='= English Doc\n\nBody.' WHERE id='doc1'", (key,))
        renditions_store.record_primary(conn, "doc1", 10, lineage={}, now=now)
        conn.execute(
            "INSERT INTO remote_renditions (iri, domain, source_key, template, template_version, rendition_of, account_iri, account_handle, account_name, name, url, updated, body_iri, body_hash, cached_body_hash, body_html, body_source, fetched_at, expires_at, language, translations_manifest_json) "
            "VALUES (?, 'b.example', ?, 'concise', 'concise-v1', NULL, 'https://b.example/ap/actors/7001', '@bob@b.example', 'Bob', 'English Rendition', 'https://b.example/silvercord/tok/renditions/concise', '2027-01-15T08:05:20Z', ?, ?, ?, '<p>Remote body text.</p>', ?, ?, ?, 'en', ?)",
            (remote_iri, key, remote_body_iri, digest, digest, raw_body, now, now + 3600, json.dumps(manifest)),
        )
        token = permalinks.ensure_document(conn, "doc1", 10)
        conn.commit()
    finally:
        conn.close()
    client_db.connect_client_db(client_db.client_db_path(env["db_file"])).close()
    client_db.connect_client_db(client_db.client_db_path(env["db_file"])).close()

    # Probe rejection when body_hash mismatches, then success when hash matches.
    src = translation_sources.Source(
        iri=remote_iri,
        object_type="Article",
        part="body",
        language="en",
        content_html="<p>Remote body text.</p>",
        name="English Rendition",
        long=True,
        remote_body_iri=remote_body_iri,
        remote_body_hash=digest,
        remote_translations_manifest=json.dumps(manifest),
    )
    limiter = translation_service.RateLimiter()
    probe_calls: list[tuple[str, str]] = []

    def bad_hash_probe(body_iri: str, lang: str) -> dict[str, Any]:
        probe_calls.append((body_iri, lang))
        return {"status": "found", "translation": {"language": "ko", "body_hash": "0" * 64, "content_html": "<p>Tampered</p>"}}

    with pytest.raises(translation_service.TranslationNotConfigured):
        asyncio.run(
            translation_service.translate_source(
                src,
                account_id=env["alice_id"],
                languages=["ko"],
                auto_mode="off",
                request_mode="manual",
                config=None,
                open_client_db=lambda: client_db.connect_client_existing(client_db.client_db_path(env["db_file"])),
                open_db=lambda: dbm.connect_existing(env["db_file"]),
                daily_characters=0,
                limiter=limiter,
                remote_body_probe=bad_hash_probe,
            )
        )
    assert len(probe_calls) == 1

    def valid_probe(body_iri: str, lang: str) -> dict[str, Any]:
        probe_calls.append((body_iri, lang))
        return {
            "status": "found",
            "translation": {
                "language": "ko",
                "body_hash": digest,
                "source_updated": "2026-12-16T00:00:00Z",
                "translator_iri": "https://b.example/ap/actors/server",
                "name": "한국어 요약",
                "summary": None,
                "content_html": '<p onclick="evil()">원격 번역 본문.</p><script>alert(1)</script>',
            },
        }

    outcome = asyncio.run(
        translation_service.translate_source(
            src,
            account_id=env["alice_id"],
            languages=["ko"],
            auto_mode="off",
            request_mode="manual",
            config=None,
            open_client_db=lambda: client_db.connect_client_existing(client_db.client_db_path(env["db_file"])),
            open_db=lambda: dbm.connect_existing(env["db_file"]),
            daily_characters=0,
            limiter=limiter,
            remote_body_probe=valid_probe,
        )
    )
    assert outcome.translated is True and outcome.origin == "publisher" and outcome.cached is False
    assert outcome.fields is not None and outcome.fields["content_html"] == "<p>원격 번역 본문.</p>"
    assert len(probe_calls) == 2

    # Second call uses cached remote_rendition_translations without another probe.
    outcome2 = asyncio.run(
        translation_service.translate_source(
            src,
            account_id=env["alice_id"],
            languages=["ko"],
            auto_mode="off",
            request_mode="manual",
            config=None,
            open_client_db=lambda: client_db.connect_client_existing(client_db.client_db_path(env["db_file"])),
            open_db=lambda: dbm.connect_existing(env["db_file"]),
            daily_characters=0,
            limiter=limiter,
            remote_body_probe=valid_probe,
        )
    )
    assert outcome2.translated is True and outcome2.origin == "publisher" and outcome2.cached is True
    assert len(probe_calls) == 2

    # Silvercord page: anonymous sees NO body_iri/language and gets real citation_language="en"; signed-in sees body_iri & language.
    app = server.create_app(s)
    remote_key = hashlib.sha256(remote_iri.encode()).hexdigest()[:16]
    with TestClient(app, base_url=s.public_url, follow_redirects=False) as tc:
        anon_html = tc.get(f"/silvercord/{token}").text
        assert '<meta name="citation_language" content="en"/>' in anon_html
        anon_doc = json.loads(anon_html.split('<script id="docdata" type="application/json">', 1)[1].split("</script>", 1)[0])
        assert anon_doc["content_language"] == "en"
        assert "body_iri" not in anon_doc["silvercord"]["remote_renditions"][0]

        alice_html = tc.get(f"/silvercord/{token}", headers={"Cookie": f"claire_session={alice_session}"}).text
        alice_doc = json.loads(alice_html.split('<script id="docdata" type="application/json">', 1)[1].split("</script>", 1)[0])
        assert alice_doc["silvercord"]["remote_renditions"][0]["body_iri"] == remote_body_iri
        assert alice_doc["silvercord"]["remote_renditions"][0]["language"] == "en"

        # ?lang=ko requires authenticated session: anonymous gets 404; signed-in gets sandboxed translated HTML.
        assert tc.get(f"/silvercord/{token}/renditions/remote/{remote_key}?lang=ko").status_code == 404
        tr_frame = tc.get(f"/silvercord/{token}/renditions/remote/{remote_key}?lang=ko", headers={"Cookie": f"claire_session={alice_session}"})
        assert tr_frame.status_code == 200
        assert tr_frame.headers["cache-control"] == "private, no-store"
        assert "sandbox allow-popups" in tr_frame.headers["content-security-policy"]
        assert "원격 번역 본문." in tr_frame.text and "<script" not in tr_frame.text
        assert '<html lang="ko">' in tr_frame.text
        # Missing translation language -> 404.
        assert tc.get(f"/silvercord/{token}/renditions/remote/{remote_key}?lang=de", headers={"Cookie": f"claire_session={alice_session}"}).status_code == 404
        # Original frame uses real rendition language ("en").
        orig_frame = tc.get(f"/silvercord/{token}/renditions/remote/{remote_key}")
        assert orig_frame.status_code == 200 and '<html lang="en">' in orig_frame.text


def test_inbound_decide_timeline_stores_updates_and_prunes_remote_object_translations(internal) -> None:  # noqa: F811
    """_decide_timeline stores sanitized ReceivedTranslation[] into remote_object_translations (scoped 'public' vs 'account:{id}') and updates/prunes them on Update/Delete."""
    base_event = {
        "event_id": "evt-fep22cd-1",
        "type": "Create",
        "recipient_public_id": None,
        "actor": {"iri": "https://remote.example/users/dan", "inbox": "https://remote.example/users/dan/inbox", "shared_inbox": None, "profile": None},
        "announced_by": None,
        "object_iri": "https://remote.example/notes/fep-1",
        "public": True,
        "object": {
            "object_iri": "https://remote.example/notes/fep-1",
            "url": "https://remote.example/notes/fep-1",
            "type": "Note",
            "author": {"iri": "https://remote.example/users/dan", "name": "Dan", "handle": "@dan@remote.example"},
            "name": None,
            "summary": None,
            "sensitive": False,
            "content_html": "<p>Hello world</p>",
            "language": "en",
            "published_at": 1800000300.0,
            "updated_at": None,
            "attachments": [],
            "context": None,
            "in_reply_to": None,
            "quote": None,
            "quote_authorized": None,
            "poll": None,
            "visibility": "public",
            "target_kb_iri": None,
            "direct_recipients": [],
            "translations": [
                {
                    "language": "ko",
                    "origin": "fep22cd",
                    "translator_iri": "https://remote.example/ap/actors/server",
                    "source_updated": "2026-12-16T00:00:00Z",
                    "name": None,
                    "summary": None,
                    "content_html": '<p onclick="bad()">안녕하세요</p><script>x()</script>',
                    "poll_options": [],
                    "attachment_names": [],
                },
                {
                    "language": "ja",
                    "origin": "langmap",
                    "translator_iri": None,
                    "source_updated": None,
                    "name": None,
                    "summary": None,
                    "content_html": "<p>こんにちは</p>",
                    "poll_options": [],
                    "attachment_names": [],
                },
            ],
        },
        "parents": [],
        "actor_type": "Person",
        "mentioned": [],
        "in_reply_to": None,
        "relayed_by_kb_iri": None,
        "verified_by": "http-signature",
    }
    res = internal.call({"method": "POST", "path": "/internal/federation/v1/timeline-events", "body": base_event})
    assert res.status_code == 200 and res.json()["decision"] == "accepted"

    client = client_db.connect_client_existing(client_db.client_db_path(internal.settings.db_file))
    try:
        ko_row = translations_store.get_remote(client, "public", "https://remote.example/notes/fep-1", "ko")
        ja_row = translations_store.get_remote(client, "public", "https://remote.example/notes/fep-1", "ja")
        assert ko_row is not None and ko_row.origin == "fep22cd" and ko_row.content_html == "<p>안녕하세요</p>"
        assert ja_row is not None and ja_row.origin == "langmap"
    finally:
        client.close()

    # Update drops 'ja' and updates 'ko'.
    upd_event = json.loads(json.dumps(base_event))
    upd_event["event_id"] = "evt-fep22cd-2"
    upd_event["type"] = "Update"
    upd_event["object"]["updated_at"] = 1800000350.0
    upd_event["object"]["translations"] = [
        {
            "language": "ko",
            "origin": "fep22cd",
            "translator_iri": "https://remote.example/ap/actors/server",
            "source_updated": "2026-12-16T01:00:00Z",
            "name": None,
            "summary": None,
            "content_html": "<p>수정된 번역</p>",
            "poll_options": [],
            "attachment_names": [],
        }
    ]
    res_upd = internal.call({"method": "POST", "path": "/internal/federation/v1/timeline-events", "body": upd_event})
    assert res_upd.status_code == 200 and res_upd.json()["decision"] == "accepted"
    client = client_db.connect_client_existing(client_db.client_db_path(internal.settings.db_file))
    try:
        ko_row = translations_store.get_remote(client, "public", "https://remote.example/notes/fep-1", "ko")
        assert ko_row is not None and ko_row.content_html == "<p>수정된 번역</p>"
        assert translations_store.get_remote(client, "public", "https://remote.example/notes/fep-1", "ja") is None
    finally:
        client.close()

    # Non-public followers-only post scopes remote_object_translations per account_id, NOT 'public'.
    priv_event = json.loads(json.dumps(base_event))
    priv_event["event_id"] = "evt-fep22cd-3"
    priv_event["object_iri"] = "https://remote.example/notes/fep-priv-1"
    priv_event["public"] = False
    priv_event["object"]["object_iri"] = "https://remote.example/notes/fep-priv-1"
    priv_event["object"]["visibility"] = "followers"
    res_priv = internal.call({"method": "POST", "path": "/internal/federation/v1/timeline-events", "body": priv_event})
    assert res_priv.status_code == 200 and res_priv.json()["decision"] == "accepted"
    client = client_db.connect_client_existing(client_db.client_db_path(internal.settings.db_file))
    try:
        assert translations_store.get_remote(client, "public", "https://remote.example/notes/fep-priv-1", "ko") is None
        assert translations_store.get_remote(client, f"account:{internal.alice}", "https://remote.example/notes/fep-priv-1", "ko") is not None
    finally:
        client.close()
