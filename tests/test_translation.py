"""Tests of the translation of ActivityPub notes and documents (``FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`` unit ``FNU4``, ``FEDERATION.md`` Section 40): the requests to the translation services (``translation.providers``), the settings store, the tables of ``client.db``, and the routes ``/api/translations*`` and ``/api/admin/translation*`` in a real app.

No test calls a real service: ``httpx.MockTransport`` answers as the services answer by their documentation.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from starlette.testclient import TestClient

from claire.api import server
from claire.api.accounts_routes import translation as translation_routes
from claire.store import client_db
from claire.store import db as dbm
from claire.store import federation_client as client_store
from claire.store import federation_notes as notes_store
from claire.store import translation_settings
from claire.store import translations as translations_store
from claire.translation.providers import ProviderConfig, TranslationClient, TranslationError, check_endpoint
from tests.test_user_home_ap import MEMBER_PUBLIC_ID, PUBLIC_URL, _isolate, _prepare, _session  # noqa: F401  (``_isolate`` is an autouse fixture)

ADMIN_ID = 1
KEY = "test-key-0123456789"
JAPANESE = "<p>こんにちは、世界。今日は良い天気ですね。</p>"


def _headers(session: str) -> dict[str, str]:
    return {"Cookie": f"claire_session={session}", "Origin": PUBLIC_URL}


class _Service:
    """A translation service for ``httpx.MockTransport``: it records each request and answers with ``answer(request)``."""

    def __init__(self, answer: Any):
        self.requests: list[httpx.Request] = []
        self._answer = answer

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._answer(request)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


def test_each_service_gets_the_documented_request_and_its_answer_is_read() -> None:
    texts = ["<p>Hello</p>", "Title &amp; more"]

    deepl = _Service(lambda _r: httpx.Response(200, json={"translations": [{"detected_source_language": "EN", "text": "<p>안녕</p>"}, {"detected_source_language": "EN", "text": "제목"}]}))
    out = _run(TranslationClient(ProviderConfig("deepl", KEY + ":fx"), transport=deepl.transport).translate(texts, target="ko", source=None))
    request = deepl.requests[0]
    assert str(request.url) == "https://api-free.deepl.com/v2/translate" and request.headers["authorization"] == f"DeepL-Auth-Key {KEY}:fx"
    assert json.loads(request.content) == {"text": texts, "target_lang": "KO", "tag_handling": "html"}
    assert [(item.text, item.source_language) for item in out] == [("<p>안녕</p>", "en"), ("제목", "en")]
    # A key of a paid plan uses the other host, a source language is sent when it is known, and English and Chinese targets have a variant.
    paid = _Service(lambda _r: httpx.Response(200, json={"translations": [{"detected_source_language": "KO", "text": "x"}]}))
    _run(TranslationClient(ProviderConfig("deepl", KEY), transport=paid.transport).translate(["가"], target="en", source="ko"))
    assert str(paid.requests[0].url) == "https://api.deepl.com/v2/translate" and json.loads(paid.requests[0].content) == {"text": ["가"], "target_lang": "EN-US", "source_lang": "KO", "tag_handling": "html"}
    _run(TranslationClient(ProviderConfig("deepl", KEY), transport=paid.transport).translate(["가"], target="zh-hant", source=None))
    assert json.loads(paid.requests[1].content)["target_lang"] == "ZH-HANT"

    google = _Service(lambda _r: httpx.Response(200, json={"data": {"translations": [{"translatedText": "<p>안녕</p>", "detectedSourceLanguage": "en"}, {"translatedText": "제목", "detectedSourceLanguage": "en"}]}}))
    out = _run(TranslationClient(ProviderConfig("google", KEY), transport=google.transport).translate(texts, target="ko", source=None))
    request = google.requests[0]
    assert str(request.url) == "https://translation.googleapis.com/language/translate/v2" and request.headers["x-goog-api-key"] == KEY and KEY not in str(request.url)
    assert json.loads(request.content) == {"q": texts, "target": "ko", "format": "html"}
    assert [(item.text, item.source_language) for item in out] == [("<p>안녕</p>", "en"), ("제목", "en")]

    azure = _Service(lambda _r: httpx.Response(200, json={"value": [{"detectedLanguage": {"language": "en", "score": 1}, "translations": [{"text": "<p>안녕</p>", "language": "ko"}]}, {"translations": [{"text": "제목", "language": "ko"}]}]}))
    out = _run(TranslationClient(ProviderConfig("azure", KEY, region="koreacentral"), transport=azure.transport).translate(texts, target="ko", source=None))
    request = azure.requests[0]
    assert str(request.url) == "https://api.cognitive.microsofttranslator.com/translate?api-version=2026-06-06"
    assert request.headers["ocp-apim-subscription-key"] == KEY and request.headers["ocp-apim-subscription-region"] == "koreacentral"
    assert json.loads(request.content) == {"inputs": [{"text": text, "textType": "html", "targets": [{"language": "ko"}]} for text in texts]}
    assert [(item.text, item.source_language) for item in out] == [("<p>안녕</p>", "en"), ("제목", None)]

    # LibreTranslate 1.10 gives one detected language for the texts of a request (measured 2026-12-13): a list for a list of texts, one object for one text.
    libre = _Service(lambda r: httpx.Response(200, json={"translatedText": ["<p>안녕</p>", "제목"], "detectedLanguage": [{"confidence": 95.0, "language": "en"}, {"confidence": 95.0, "language": "en"}]} if isinstance(json.loads(r.content)["q"], list) and len(json.loads(r.content)["q"]) == 2 else {"translatedText": "하나", "detectedLanguage": {"confidence": 90.0, "language": "en"}}))
    client = TranslationClient(ProviderConfig("libretranslate", "", endpoint="http://libretranslate:5000"), transport=libre.transport)
    out = _run(client.translate(texts, target="ko", source=None))
    request = libre.requests[0]
    assert str(request.url) == "http://libretranslate:5000/translate" and json.loads(request.content) == {"q": texts, "source": "auto", "target": "ko", "format": "html"}
    assert [(item.text, item.source_language) for item in out] == [("<p>안녕</p>", "en"), ("제목", "en")]
    # LibreTranslate reads the tags of HTML when it detects the language (measured 2026-12-13): with the plain text of the object, the adapter asks for the language first and sends it with the texts.
    detect = _Service(lambda r: httpx.Response(200, json=[{"confidence": 100.0, "language": "ja"}]) if r.url.path == "/detect" else httpx.Response(200, json={"translatedText": ["<p>안녕</p>"]}))
    out = _run(TranslationClient(ProviderConfig("libretranslate", KEY, endpoint="https://lt.example"), transport=detect.transport).translate(["<p>こんにちは</p>"], target="ko", source=None, plain_text="こんにちは"))
    assert [(str(r.url), json.loads(r.content)) for r in detect.requests] == [("https://lt.example/detect", {"q": "こんにちは", "api_key": KEY}), ("https://lt.example/translate", {"q": ["<p>こんにちは</p>"], "source": "ja", "target": "ko", "format": "html", "api_key": KEY})]
    assert [(item.text, item.source_language) for item in out] == [("<p>안녕</p>", "ja")]


def test_a_failure_of_a_service_has_a_code_and_no_key() -> None:
    def call(provider: str, response: httpx.Response, **config: str) -> TranslationError:
        service = _Service(lambda _r: response)
        with pytest.raises(TranslationError) as raised:
            _run(TranslationClient(ProviderConfig(provider, KEY, **config), transport=service.transport, retry_wait=0.0).translate(["<p>a</p>"], target="ko", source=None))
        return raised.value

    assert call("deepl", httpx.Response(403, json={"message": f"Authorization failed for {KEY}"})).code == "auth_failed"
    assert KEY not in call("deepl", httpx.Response(403, json={"message": f"Authorization failed for {KEY}"})).detail
    assert call("deepl", httpx.Response(456, json={"message": "Quota exceeded"})).code == "quota_exceeded"
    assert call("deepl", httpx.Response(413, text="too large")).code == "too_large"
    assert call("google", httpx.Response(403, json={"error": {"code": 403, "message": "Daily Limit Exceeded"}})).code == "quota_exceeded"
    assert call("google", httpx.Response(400, json={"error": {"code": 400, "message": "Invalid Value"}})).code == "rejected"
    assert call("azure", httpx.Response(401, json={"error": {"code": 401000, "message": "The request is not authorized"}})).code == "auth_failed"
    assert call("libretranslate", httpx.Response(400, json={"error": "xx is not supported"}), endpoint="https://lt.example").detail == "xx is not supported"
    # The number of translations must be the number of texts, and the shape must be the documented one.
    assert call("deepl", httpx.Response(200, json={"translations": []})).code == "bad_response"
    assert call("azure", httpx.Response(200, json={"wrong": 1})).code == "bad_response"

    # One more attempt after "too many requests", then the error.
    busy = _Service(lambda _r: httpx.Response(429, json={"message": "Too many requests"}))
    with pytest.raises(TranslationError) as raised:
        _run(TranslationClient(ProviderConfig("deepl", KEY), transport=busy.transport, retry_wait=0.0).translate(["<p>a</p>"], target="ko", source=None))
    assert raised.value.code == "rate_limited" and len(busy.requests) == 2

    def refuse(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    with pytest.raises(TranslationError) as raised:
        _run(TranslationClient(ProviderConfig("deepl", KEY), transport=httpx.MockTransport(refuse)).translate(["<p>a</p>"], target="ko", source=None))
    assert raised.value.code == "network"

    # The address of a LibreTranslate server: https for each host, http only for a host that is not public.
    assert check_endpoint("https://lt.example/") == "https://lt.example" and check_endpoint("http://libretranslate:5000") == "http://libretranslate:5000" and check_endpoint("http://127.0.0.1:5000") == "http://127.0.0.1:5000"
    for bad in ("http://lt.example", "ftp://lt.example", "https://user:pw@lt.example", "https://lt.example/?a=1", "not a url"):
        with pytest.raises(ValueError):
            check_endpoint(bad)


def test_settings_store_keeps_the_key_encrypted_and_out_of_the_view(tmp_path: Path) -> None:
    conn = dbm.connect(tmp_path / "claire.db")
    try:
        dbm.init_db(conn)
        assert translation_settings.settings_view(conn) == {"provider": "none", "endpoint": "", "region": "", "api_key_set": False, "daily_characters": translation_settings.DEFAULT_DAILY_CHARACTERS, "last_test": None}
        assert translation_settings.selected_provider(conn) is None and translation_settings.active_config(conn) is None
        # A service needs its necessary fields.
        for update, field in (({"provider": "deepl"}, "api_key"), ({"provider": "libretranslate"}, "endpoint")):
            with pytest.raises(translation_settings.TranslationSettingsError) as raised:
                translation_settings.set_admin_settings(conn, translation_settings.validate_update(update), updated_by=1)
            assert raised.value.field == field
        for bad in ({}, {"provider": "papago"}, {"api_key": ""}, {"api_key": "x", "clear_api_key": True}, {"daily_characters": -1}, {"daily_characters": "5"}, {"endpoint": "http://public.example"}, {"unknown": 1}):
            with pytest.raises(translation_settings.TranslationSettingsError):
                translation_settings.validate_update(bad)

        assert translation_settings.set_admin_settings(conn, translation_settings.validate_update({"provider": "deepl", "api_key": KEY, "daily_characters": 500}), updated_by=1) is True
        view = translation_settings.settings_view(conn)
        assert view["provider"] == "deepl" and view["api_key_set"] is True and view["daily_characters"] == 500
        stored = conn.execute("SELECT value FROM server_settings WHERE key='translation'").fetchone()[0]
        assert KEY not in stored and KEY not in json.dumps(view)
        config = translation_settings.active_config(conn)
        assert config == ProviderConfig(provider="deepl", api_key=KEY, endpoint="", region="")
        # The key belongs to one service: another service without a new key has no key.
        with pytest.raises(translation_settings.TranslationSettingsError):
            translation_settings.set_admin_settings(conn, translation_settings.validate_update({"provider": "google"}), updated_by=1)
        translation_settings.set_admin_settings(conn, translation_settings.validate_update({"provider": "libretranslate", "endpoint": "http://libretranslate:5000/"}), updated_by=1)
        assert translation_settings.settings_view(conn)["api_key_set"] is False and translation_settings.active_config(conn) == ProviderConfig(provider="libretranslate", api_key="", endpoint="http://libretranslate:5000", region="")
    finally:
        conn.close()


def test_client_db_keeps_a_translation_while_its_object_is_on_the_server() -> None:
    conn = sqlite3.connect(":memory:")
    try:
        # A development database of version 21 has the table of that version: version 23 removes it.
        conn.execute("CREATE TABLE translation_cache (cache_key TEXT PRIMARY KEY)")
        client_db.init_client_db(conn)
        client_db.init_client_db(conn)
        assert client_db.stored_client_version(conn) == client_db.CLIENT_SCHEMA_VERSION >= 23
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='translation_cache'").fetchone() is None
        translations_store.set_auto_mode(conn, 7, translations_store.AUTO_UNLISTED)
        translations_store.record_use(conn, account_id=7, provider="deepl", characters=40, now=1_800_000_000.0)
        assert translations_store.auto_mode(conn, 7) == "unlisted" and translations_store.characters_today(conn, 7, now=1_800_000_000.0) == 40
        with pytest.raises(ValueError):
            translations_store.set_auto_mode(conn, 7, "always")

        remote, gone, local = "https://remote.example/notes/1", "https://remote.example/notes/2", "https://claire.example/ap/objects/5"
        for iri in (remote, gone, local):
            translations_store.put(conn, iri, "post", "KO", source_texts=["<p>a</p>"], provider="deepl", source_language="en", texts=["<p>가</p>"], characters=8, now=1_800_000_000.0)
        found = translations_store.get(conn, remote, "post", "ko", texts=["<p>a</p>"], now=1_800_000_000.0 + 400 * 86400.0)
        # A translation has no time limit, and a reader of each service gets it.
        assert found is not None and found.texts == ("<p>가</p>",) and found.provider == "deepl" and found.source_language == "en"
        # After an edit of the object the stored translation is not used, and the next translation replaces it.
        assert translations_store.get(conn, remote, "post", "ko", texts=["<p>b</p>"]) is None
        assert translations_store.get(conn, remote, "post", "ja", texts=["<p>a</p>"]) is None and translations_store.get(conn, remote, "body", "ko", texts=["<p>a</p>"]) is None
        translations_store.put(conn, remote, "post", "ko", source_texts=["<p>b</p>"], provider="google", source_language="en", texts=["<p>나</p>"], characters=8)
        replaced = translations_store.get(conn, remote, "post", "ko", texts=["<p>b</p>"])
        assert replaced is not None and replaced.provider == "google" and conn.execute("SELECT COUNT(*) FROM stored_translations WHERE object_iri=?", (remote,)).fetchone()[0] == 1

        # A translation goes with its object: a post of another server that no timeline item and no opinion has.
        other_local = "https://other-claire.example/ap/objects/5"
        translations_store.put(conn, other_local, "post", "ko", source_texts=["<p>c</p>"], provider="deepl", source_language="en", texts=["<p>다</p>"], characters=8, now=1_800_000_000.0)
        client_store.upsert_timeline_item(conn, account_id=7, announced_by=None, in_timeline=True, now=1.0, item={"object_iri": remote, "url": None, "type": "Note", "author": {"iri": "https://remote.example/users/dan", "name": None, "handle": None}, "name": None, "summary": None, "sensitive": False, "content_html": "<p>b</p>", "language": "en", "published_at": 1.0, "updated_at": None, "attachments": [], "poll": None, "context": None, "in_reply_to": None, "quote": None, "quote_authorized": None})
        client_store.upsert_timeline_item(conn, account_id=7, announced_by=None, in_timeline=True, now=1.0, item={"object_iri": other_local, "url": None, "type": "Note", "author": {"iri": "https://other-claire.example/users/eve", "name": None, "handle": None}, "name": None, "summary": None, "sensitive": False, "content_html": "<p>c</p>", "language": "en", "published_at": 1.0, "updated_at": None, "attachments": [], "poll": None, "context": None, "in_reply_to": None, "quote": None, "quote_authorized": None})
        assert translations_store.delete_without_remote_object(conn, local_prefix="https://claire.example/") == 1
        assert translations_store.local_objects(conn, local_prefix="https://claire.example/") == [(local, "post")]
        assert {row[0] for row in conn.execute("SELECT object_iri FROM stored_translations")} == {remote, local, other_local}
        # The author deletes the post, and deleting local note 5 leaves another server's /ap/objects/5 intact.
        assert client_store.delete_timeline_items(conn, remote, "https://remote.example/users/dan") == 1
        assert translations_store.delete_local_object(conn, 5, origin="https://claire.example") == 1
        assert [row[0] for row in conn.execute("SELECT object_iri FROM stored_translations")] == [other_local]
        # Deleting an own note removes its stored translation even without a timeline item.
        note = notes_store.add_note(conn, account_id=7, salt=b"notesalt", taken=lambda _n: False, in_reply_to_iri=None, audience_iri=None, content_text="Hi", content_html="<p>Hi</p>", mentions=[], summary=None, sensitive=False, language="en", tags=[], now=1_800_000_000.0)
        note_iri = f"https://claire.example/ap/objects/{note.public_id}"
        translations_store.put(conn, note_iri, "post", "ko", source_texts=["<p>Hi</p>"], provider="deepl", source_language="en", texts=["<p>안녕</p>"], characters=9, now=1_800_000_000.0)
        notes_store.delete_note(conn, note, actor_iri="https://claire.example/ap/actors/7", object_iri=note_iri, now=1_800_000_100.0)
        assert translations_store.get(conn, note_iri, "post", "ko", texts=["<p>Hi</p>"]) is None
        conn.execute("DELETE FROM stored_translations")

        client_db.purge_account(conn, 7)
        assert translations_store.auto_mode(conn, 7) == "off" and conn.execute("SELECT COUNT(*) FROM translation_usage").fetchone()[0] == 0
    finally:
        conn.close()


def _deepl(translate: Any) -> _Service:
    """A DeepL service: ``translate(text)`` gives the translation of one text and the language that the service reports."""

    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        return httpx.Response(200, json={"translations": [dict(zip(("text", "detected_source_language"), translate(text, body), strict=True)) for text in body["text"]]})

    return _Service(answer)


def _add_note(settings: Any, member_id: int, *, text: str, html: str, language: str | None, summary: str | None = None) -> str:
    client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file))
    try:
        note = notes_store.add_note(client, account_id=member_id, salt=b"notesalt", taken=lambda _n: False, in_reply_to_iri=None, audience_iri=None, content_text=text, content_html=html, mentions=[], summary=summary, sensitive=bool(summary), language=language, tags=[], now=1700000700.0)
        client.commit()
        return f"{PUBLIC_URL}/ap/objects/{note.public_id}"
    finally:
        client.close()


def test_translation_of_a_note_for_a_reader_end_to_end(tmp_path: Path) -> None:
    """E2E of the feature in a real app: the administrator selects a service, a reader sets the preferred languages and the automatic translation, and a note of another account shows in the language of the reader."""
    settings, member_id = _prepare(tmp_path)
    japanese = _add_note(settings, member_id, text="こんにちは、世界。今日は良い天気ですね。", html=JAPANESE, language="ja", summary="ネタバレ")
    unlabelled = _add_note(settings, member_id, text="今日は映画を見ました。とても面白かったです。", html="<p>今日は映画を見ました。とても面白かったです。</p>", language=None)
    french = _add_note(settings, member_id, text="Bonjour tout le monde", html="<p>Bonjour tout le monde</p>", language=None)
    english = _add_note(settings, member_id, text="A note in English", html="<p>A note in English</p>", language="en")
    service = _deepl(lambda text, body: (text.replace("こんにちは、世界。今日は良い天気ですね。", "안녕하세요, 세계. 오늘은 날씨가 좋네요.").replace("ネタバレ", "스포일러").replace("今日は映画を見ました。とても面白かったです。", "오늘은 영화를 봤습니다. 아주 재미있었습니다.").replace("A note in English", "영어 노트").replace("Bonjour tout le monde", "여러분 안녕하세요"), body.get("source_lang") or ("FR" if "Bonjour" in text else "EN" if "English" in text else "JA")))
    translation_routes.set_transport_for_tests(service.transport)
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    admin = _headers(_session(settings, ADMIN_ID))
    try:
        with TestClient(app, base_url=PUBLIC_URL) as tc:
            # A visitor without an account gets no translation, and the state tells that.
            assert tc.get("/api/translations/state").status_code in (401, 403, 404)
            assert tc.post("/api/translations", headers={"Origin": PUBLIC_URL}, json={"object": japanese, "part": "post", "mode": "manual"}).status_code in (401, 403, 404)
            # No service is selected.
            assert tc.get("/api/translations/state", headers=admin).json()["available"] is False
            refused = tc.post("/api/translations", headers=admin, json={"object": japanese, "part": "post", "mode": "manual"})
            assert (refused.status_code, refused.json()["error"]) == (409, "translation_not_configured")

            # The administrator selects DeepL. The key is not in an answer.
            saved = tc.put("/api/admin/translation", headers=admin, json={"provider": "deepl", "api_key": KEY})
            assert saved.status_code == 200 and saved.json()["translation"]["api_key_set"] is True and KEY not in saved.text
            assert KEY not in tc.get("/admin/translation", headers=admin).text
            # A member is not the administrator.
            member = _headers(_session(settings, member_id))
            assert tc.get("/api/admin/translation", headers=member).status_code == 404 and tc.put("/api/admin/translation", headers=member, json={"provider": "none"}).status_code == 404

            assert tc.patch("/api/me", headers=admin, json={"preferred_languages": ["ko"]}).status_code == 200
            state = tc.get("/api/translations/state", headers=admin).json()
            assert state == {"available": True, "signed_in": True, "provider": "deepl", "auto": "off", "auto_modes": ["off", "unlisted", "not_first"], "languages": ["ko", "en"], "target_language": "ko"}

            for body in ({}, {"object": japanese, "part": "post"}, {"object": japanese, "part": "all", "mode": "manual"}, {"object": japanese, "part": "post", "mode": "always"}, {"object": "", "part": "post", "mode": "manual"}, {"object": japanese, "part": "post", "mode": "manual", "text": "free text"}):
                assert tc.post("/api/translations", headers=admin, json=body).json()["error"] == "invalid_request"
            # Only a stored public object has a translation.
            missing = tc.post("/api/translations", headers=admin, json={"object": "https://remote.example/notes/404", "part": "post", "mode": "manual"})
            assert (missing.status_code, missing.json()["error"]) == (404, "not_found")
            assert service.requests == []

            # The automatic translation is off: an automatic request sends nothing to the service.
            assert tc.post("/api/translations", headers=admin, json={"object": japanese, "part": "post", "mode": "auto"}).json() == {"translated": False, "reason": "auto_off", "source_language": "ja", "target_language": "ko"}
            assert service.requests == []

            # The button: the note and its content warning come back in Korean.
            done = tc.post("/api/translations", headers=admin, json={"object": japanese, "part": "post", "mode": "manual"})
            assert done.status_code == 200 and done.headers["cache-control"] == "no-store"
            assert done.json() == {
                "translated": True, "origin": "provider", "provider": "deepl", "source_language": "ja", "target_language": "ko", "detected": False, "cached": False,
                "name": None, "summary": "스포일러", "content_html": "<p>안녕하세요, 세계. 오늘은 날씨가 좋네요.</p>", "plain_text": "안녕하세요, 세계. 오늘은 날씨가 좋네요.", "segments": [[{"text": "안녕하세요, 세계. 오늘은 날씨가 좋네요."}]], "lead_mentions": [], "poll_options": [], "attachment_names": [],
            }
            sent = json.loads(service.requests[0].content)
            assert sent == {"text": [JAPANESE, "ネタバレ"], "target_lang": "KO", "source_lang": "JA", "tag_handling": "html"}
            # The server keeps the translation. A second reader with the same first language gets it without a request to the service, also without the automatic translation (the page asks with ``auto`` when the post comes into view).
            assert tc.patch("/api/me", headers=member, json={"preferred_languages": ["ko"]}).status_code == 200
            assert tc.get("/api/translations/state", headers=member).json()["auto"] == "off"
            reused = tc.post("/api/translations", headers=member, json={"object": japanese, "part": "post", "mode": "auto"})
            assert reused.status_code == 200 and reused.json()["translated"] is True and reused.json()["cached"] is True and reused.json()["content_html"] == done.json()["content_html"]
            again = tc.post("/api/translations", headers=member, json={"object": japanese, "part": "post", "mode": "manual"})
            assert again.status_code == 200 and again.json()["cached"] is True and len(service.requests) == 1
            # A note without a stored translation: a reader without the automatic translation makes no request.
            assert tc.post("/api/translations", headers=member, json={"object": unlabelled, "part": "post", "mode": "auto"}).json()["reason"] == "auto_off" and len(service.requests) == 1

            # The automatic translation for languages outside the list.
            bad = tc.put("/api/translations/preference", headers=admin, json={"auto": "always"})
            assert (bad.status_code, bad.json()["error"]) == (400, "invalid_request")
            assert tc.put("/api/translations/preference", headers=admin, json={"auto": "unlisted"}).json()["auto"] == "unlisted"
            assert tc.post("/api/translations", headers=admin, json={"object": japanese, "part": "post", "mode": "auto"}).json()["translated"] is True
            # English is in the list (each list has English): no automatic translation, and the button translates.
            assert tc.post("/api/translations", headers=admin, json={"object": english, "part": "post", "mode": "auto"}).json()["reason"] == "reader_language"
            # A note without a language whose letters are not Korean and not Latin: the service detects the language.
            detected = tc.post("/api/translations", headers=admin, json={"object": unlabelled, "part": "post", "mode": "auto"}).json()
            assert detected["translated"] is True and detected["detected"] is True and detected["source_language"] == "ja" and "source_lang" not in json.loads(service.requests[-1].content)
            # A note without a language in Latin letters can be English: no automatic request.
            count = len(service.requests)
            assert tc.post("/api/translations", headers=admin, json={"object": french, "part": "post", "mode": "auto"}).json()["reason"] == "language_unknown"
            assert len(service.requests) == count
            # "Each language that is not my first language" translates English too.
            assert tc.put("/api/translations/preference", headers=admin, json={"auto": "not_first"}).status_code == 200
            assert tc.post("/api/translations", headers=admin, json={"object": english, "part": "post", "mode": "auto"}).json()["content_html"] == "<p>영어 노트</p>"
            # The stored translations of the other notes show for the reader without the automatic translation too: the note without a language has the language that the service detected. English is in the list of that reader: its stored translation comes with the button only.
            count = len(service.requests)
            shown = tc.post("/api/translations", headers=member, json={"object": unlabelled, "part": "post", "mode": "auto"}).json()
            assert shown["translated"] is True and shown["cached"] is True and shown["source_language"] == "ja"
            assert tc.post("/api/translations", headers=member, json={"object": english, "part": "post", "mode": "auto"}).json()["reason"] == "reader_language"
            assert tc.post("/api/translations", headers=member, json={"object": english, "part": "post", "mode": "manual"}).json()["cached"] is True and len(service.requests) == count

            # The daily limit of an account: a stored answer still comes, a new request to the service does not.
            assert tc.put("/api/admin/translation", headers=admin, json={"daily_characters": 10}).status_code == 200
            assert tc.post("/api/translations", headers=admin, json={"object": english, "part": "post", "mode": "manual"}).json()["cached"] is True
            limited = tc.post("/api/translations", headers=admin, json={"object": french, "part": "post", "mode": "manual"})
            assert (limited.status_code, limited.json()["error"]) == (429, "daily_limit")
            assert tc.put("/api/admin/translation", headers=admin, json={"daily_characters": 0}).status_code == 200
            assert tc.post("/api/translations", headers=admin, json={"object": french, "part": "post", "mode": "manual"}).json()["source_language"] == "fr"

            # The numbers of the administrator, and the audit records without the key.
            usage = tc.get("/api/admin/translation", headers=admin).json()["translation"]["usage"]
            assert usage["requests_today"] == 4 and usage["stored_translations"] == 4
    finally:
        translation_routes.set_transport_for_tests(None)


def test_translation_of_a_published_document_a_remote_post_and_the_service_test(tmp_path: Path) -> None:
    settings, member_id = _prepare(tmp_path)
    conn = dbm.connect_existing(settings.db_file)
    try:
        conn.execute("UPDATE documents SET lang='ko', detail='= 알파 그래프 노트\n\n본문 문단입니다.', detail_html='<div class=\"paragraph\" id=\"p1\"><p>본문 문단입니다.</p></div><pre>code()</pre>' WHERE id='doc-uh-1'")
        object_id = int(conn.execute("SELECT public_id FROM federation_objects WHERE document_id='doc-uh-1'").fetchone()[0])
        kb_id = int(conn.execute("SELECT kb_id FROM documents WHERE id='doc-uh-1'").fetchone()[0])
        conn.execute("INSERT INTO extractions (kb_id, document_id, provider, model, prompt_version, raw_response, created_at) VALUES (?, 'doc-uh-1', 'gemini', 'm', 'v1', ?, 1.0)", (kb_id, json.dumps({"summary": "한국어 초록입니다."})))
        conn.commit()
    finally:
        conn.close()
    client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file))
    try:
        # A public post of another server in the timeline of the member: an Article with a title, and a poll.
        client_store.upsert_timeline_item(client, account_id=member_id, announced_by=None, in_timeline=True, now=1700000800.0, item={
            "object_iri": "https://remote.example/notes/1", "url": None, "type": "Question", "author": {"iri": "https://remote.example/users/dan", "name": "Dan", "handle": "@dan@remote.example"}, "name": None, "summary": None, "sensitive": False,
            "content_html": '<p><span class="h-card"><a href="https://remote.example/@eve" class="u-url mention">@<span>eve</span></a></span> どちらが好きですか？ <a href="https://remote.example/tags/猫" class="mention hashtag" rel="tag">#<span>猫</span></a></p>',
            "language": "ja", "published_at": 1700000800.0, "updated_at": None, "attachments": [{"kind": "image", "url": "https://remote.example/media/1.png", "media_type": "image/png", "name": "猫の写真", "width": 1, "height": 1, "blurhash": None, "poster_url": None, "duration": None}],
            "poll": {"multiple": False, "options": [{"title": "犬", "votes_count": 1}, {"title": "猫", "votes_count": 2}], "voters_count": 3, "closed_at": None, "closed": False}, "context": None, "in_reply_to": None, "quote": None, "quote_authorized": None,
        })
        client.commit()
    finally:
        client.close()
    words = {"どちらが好きですか？": "어느 쪽을 좋아하세요?", "犬": "개", "猫の写真": "고양이 사진", "猫": "고양이", "본문 문단입니다.": "This is a body paragraph.", "알파 그래프 노트": "Alpha graph note", "한국어 초록입니다.": "This is the Korean abstract."}

    def translate(text: str, body: dict[str, Any]) -> tuple[str, str]:
        # As a real service: an element with ``translate="no"`` stays as it is.
        import re

        parts = re.split(r'(<(a|span|pre|code)\b[^>]*translate="no"[^>]*>.*?</\2>)', text, flags=re.DOTALL)
        out = []
        for index, part in enumerate(parts):
            if index % 3 == 0:
                for source, target in words.items():
                    part = part.replace(source, target)
            if index % 3 != 2:
                out.append(part)
        return "".join(out), body.get("source_lang") or "JA"

    service = _deepl(translate)
    translation_routes.set_transport_for_tests(service.transport)
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    admin = _headers(_session(settings, ADMIN_ID))
    try:
        with TestClient(app, base_url=PUBLIC_URL) as tc:
            assert tc.put("/api/admin/translation", headers=admin, json={"provider": "deepl", "api_key": KEY}).status_code == 200

            # The test of the administrator: one request with the sample, the result is stored, and the page shows it.
            tested = tc.post("/api/admin/translation/test", headers=admin, json={})
            assert tested.status_code == 200 and tested.json()["test"]["ok"] is True and tested.json()["test"]["provider"] == "deepl"
            assert 'data-translation-test-state="ok"' in tc.get("/admin/translation", headers=admin).text

            assert tc.patch("/api/me", headers=admin, json={"preferred_languages": ["ko"]}).status_code == 200
            # A remote post of the timeline of another account is a public post: the reader gets its translation. The mention row and the hashtag stay; the poll options and the media description are translated.
            remote = tc.post("/api/translations", headers=admin, json={"object": "https://remote.example/notes/1", "part": "post", "mode": "manual"}).json()
            assert remote["translated"] is True and remote["lead_mentions"] == [{"label": "@eve", "href": "https://remote.example/@eve"}]
            assert remote["plain_text"] == "어느 쪽을 좋아하세요? #猫" and remote["poll_options"] == ["개", "고양이"] and remote["attachment_names"] == ["고양이 사진"]
            sent = json.loads(service.requests[-1].content)["text"]
            assert 'class="mention hashtag" rel="tag" translate="no"' in sent[0] and "@" not in sent[0]
            # A remote post has no body part.
            assert tc.post("/api/translations", headers=admin, json={"object": "https://remote.example/notes/1", "part": "body", "mode": "manual"}).status_code == 404

            # A published document of this server: the card (the title and the abstract) and the body. The text of a document is Korean; a reader with English first gets English.
            assert tc.patch("/api/me", headers=admin, json={"preferred_languages": ["en"]}).status_code == 200
            article = f"{PUBLIC_URL}/ap/objects/{object_id}"
            card = tc.post("/api/translations", headers=admin, json={"object": article, "part": "post", "mode": "manual"}).json()
            assert card["translated"] is True and card["name"] == "Alpha graph note" and card["plain_text"] == "This is the Korean abstract." and card["target_language"] == "en"
            body = tc.post("/api/translations", headers=admin, json={"object": article, "part": "body", "mode": "manual"}).json()
            # The page of the document: the title, the summary (the abstract card), and the body. The layout attributes of the compiled body stay, and code is not sent as prose.
            assert body["translated"] is True and body["name"] == "Alpha graph note" and body["summary"] == "This is the Korean abstract." and body["content_html"] == '<div class="paragraph" id="p1"><p>This is a body paragraph.</p></div><pre>code()</pre>' and body["segments"] == []

            # A failure of the service: the reader gets the code, not the message of the service.
            translation_routes.set_transport_for_tests(httpx.MockTransport(lambda _r: httpx.Response(456, json={"message": f"Quota exceeded for {KEY}"})))
            # A stored answer still comes.
            assert tc.patch("/api/me", headers=admin, json={"preferred_languages": ["ko"]}).status_code == 200
            stored = tc.post("/api/translations", headers=admin, json={"object": "https://remote.example/notes/1", "part": "post", "mode": "manual"})
            assert stored.status_code == 200 and stored.json()["cached"] is True
            assert tc.patch("/api/me", headers=admin, json={"preferred_languages": ["ja"]}).status_code == 200
            failed = tc.post("/api/translations", headers=admin, json={"object": article, "part": "post", "mode": "manual"})
            assert (failed.status_code, failed.json()) == (502, {"error": "translation_failed", "code": "quota_exceeded"})
            failed_test = tc.post("/api/admin/translation/test", headers=admin, json={}).json()["test"]
            assert failed_test["ok"] is False and failed_test["error_code"] == "quota_exceeded" and KEY not in json.dumps(failed_test)

            # A document whose knowledge base is not public has no translation.
            conn = dbm.connect_existing(settings.db_file)
            try:
                conn.execute("UPDATE knowledge_bases SET is_public=0")
                conn.commit()
            finally:
                conn.close()
            assert tc.post("/api/translations", headers=admin, json={"object": article, "part": "body", "mode": "manual"}).status_code == 404

            # Another service: the stored translations stay, and a reader gets them without a request to the new service.
            before = tc.get("/api/admin/translation", headers=admin).json()["translation"]["usage"]["stored_translations"]
            assert tc.put("/api/admin/translation", headers=admin, json={"provider": "libretranslate", "endpoint": "http://libretranslate:5000"}).status_code == 200
            assert before >= 3 and tc.get("/api/admin/translation", headers=admin).json()["translation"]["usage"]["stored_translations"] == before
            assert tc.patch("/api/me", headers=admin, json={"preferred_languages": ["ko"]}).status_code == 200
            kept = tc.post("/api/translations", headers=admin, json={"object": "https://remote.example/notes/1", "part": "post", "mode": "manual"}).json()
            assert kept["cached"] is True and kept["provider"] == "deepl"

            # The cleanup of the stored translations: the translations of the document go (its knowledge base is not public now), and the translation of the remote post stays while a timeline item has the post.
            from claire.translation import service as translation_service

            conn = dbm.connect_existing(settings.db_file, readonly=True)
            client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file))
            try:
                assert translation_service.sweep_stored(conn, client, origin=PUBLIC_URL, settings_lang=None) == 2
                assert [row[0] for row in client.execute("SELECT object_iri FROM stored_translations")] == ["https://remote.example/notes/1"]
                client.execute("DELETE FROM federation_timeline_items")
                assert translation_service.sweep_stored(conn, client, origin=PUBLIC_URL, settings_lang=None) == 1
            finally:
                client.close()
                conn.close()
    finally:
        translation_routes.set_transport_for_tests(None)


def test_manual_translation_without_detected_language_and_purge_cleanup(tmp_path: Path) -> None:
    settings, member_id = _prepare(tmp_path)
    unlabelled = _add_note(settings, member_id, text="こんにちは", html="<p>こんにちは</p>", language=None)
    # A service that gives no detected source language (for example Azure without detectedLanguage).
    service = _Service(lambda _r: httpx.Response(200, json={"value": [{"translations": [{"text": "<p>안녕하세요</p>", "language": "ko"}]}]}))
    translation_routes.set_transport_for_tests(service.transport)
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    admin = _headers(_session(settings, ADMIN_ID))
    member = _headers(_session(settings, member_id))
    try:
        with TestClient(app, base_url=PUBLIC_URL) as tc:
            assert tc.put("/api/admin/translation", headers=admin, json={"provider": "azure", "api_key": KEY}).status_code == 200
            assert tc.patch("/api/me", headers=admin, json={"preferred_languages": ["ko"]}).status_code == 200
            assert tc.patch("/api/me", headers=member, json={"preferred_languages": ["ko"]}).status_code == 200

            manual = tc.post("/api/translations", headers=admin, json={"object": unlabelled, "part": "post", "mode": "manual"})
            assert manual.status_code == 200 and manual.json()["translated"] is True and manual.json()["source_language"] is None and manual.json()["content_html"] == "<p>안녕하세요</p>"

            # Stored without a source language: auto with off does not show it, while the manual button reuses it.
            auto_off = tc.post("/api/translations", headers=member, json={"object": unlabelled, "part": "post", "mode": "auto"})
            assert auto_off.status_code == 200 and auto_off.json()["translated"] is False and auto_off.json()["reason"] == "auto_off"
            reused = tc.post("/api/translations", headers=member, json={"object": unlabelled, "part": "post", "mode": "manual"})
            assert reused.status_code == 200 and reused.json()["translated"] is True and reused.json()["cached"] is True and reused.json()["source_language"] is None
            assert len(service.requests) == 1
    finally:
        translation_routes.set_transport_for_tests(None)

    from claire.federation import server_purge

    conn = dbm.connect_existing(settings.db_file)
    client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file))
    try:
        translations_store.put(client, "https://purged.example/notes/1", "post", "ko", source_texts=["<p>hi</p>"], provider="deepl", source_language="en", texts=["<p>안녕</p>"], characters=9)
        translations_store.put(client, "https://kept.example/notes/1", "post", "ko", source_texts=["<p>hi</p>"], provider="deepl", source_language="en", texts=["<p>안녕</p>"], characters=9)
        client.commit()
        server_purge.purge_server(conn, client, "purged.example", now=1_800_000_000.0)
        client.commit()
        conn.commit()
        left = [row[0] for row in client.execute("SELECT object_iri FROM stored_translations ORDER BY object_iri")]
        assert "https://purged.example/notes/1" not in left and "https://kept.example/notes/1" in left
    finally:
        client.close()
        conn.close()
