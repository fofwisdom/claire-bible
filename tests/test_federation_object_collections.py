"""Collections of an own published object: ``replies``, ``likes``, and ``shares`` (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.11 A, phase E6, contract 1.19).

The interface between Claire and the sidecar: each endpoint agrees with its contract fixture. The sidecar tests read the same files.
"""

from __future__ import annotations

from claire.api import federation_collection_routes
from claire.federation import object_collections
from claire.store import client_db
from claire.store import db as dbm
from tests.test_federation_routes import E6_FIXTURES, OBJECT_ID, _isolate, fixture, internal  # noqa: F401  (pytest fixtures)
from tests.typing_helpers import need

ORIGIN = "https://claire.example.com"
OBJECT = f"{ORIGIN}/ap/objects/{OBJECT_ID}"
SELF_REPLY, BOB_REPLY, DELETED_REPLY = 816412345678901250, 816412345678901251, 816412345678901252
CAROL_REPLY = "https://remote.example/users/carol/notes/9"


def _seed(internal) -> None:  # noqa: F811
    """One reply of ``alice`` (the author of the object), one of ``private_bob``, one deleted reply, one received post that two accounts have, one received post on a blocked domain, and two likes and one boost."""
    client = client_db.connect_client_existing(client_db.client_db_path(internal.settings.db_file))
    try:
        for public_id, account_id, deleted_at in ((SELF_REPLY, internal.alice, None), (BOB_REPLY, internal.bob, None), (DELETED_REPLY, internal.alice, 1800000400.0)):
            client.execute("INSERT INTO federation_notes (public_id, account_id, in_reply_to_iri, content_text, content_html, mentions_json, published_at, updated_at, deleted_at) VALUES (?, ?, ?, 'A reply', '<p>A reply</p>', '[]', 1800000390.0, 1800000390.0, ?)", (public_id, account_id, OBJECT, deleted_at))
        for account_id, object_iri in ((internal.alice, CAROL_REPLY), (internal.bob, CAROL_REPLY), (internal.alice, "https://blocked.example/notes/1"), (internal.alice, "https://remote.example/users/carol/notes/other")):
            reply_to = None if object_iri.endswith("/other") else OBJECT
            client.execute("INSERT INTO federation_timeline_items (account_id, object_iri, object_type, author_iri, author_json, content_html, in_reply_to_iri, received_at) VALUES (?, ?, 'Note', 'https://remote.example/users/carol', '{}', '', ?, 1800000395.0)", (account_id, object_iri, reply_to))
        for kind, actor in (("like", "https://remote.example/users/carol"), ("like", "https://remote.example/users/dan"), ("announce", "https://remote.example/users/dan")):
            client.execute("INSERT INTO federation_object_reactions (object_public_id, kind, actor_iri, account_id, activity_iri, received_at) VALUES (?, ?, ?, ?, ?, 1800000396.0)", (OBJECT_ID, kind, actor, internal.alice, f"{actor}#{kind}"))
        client.commit()
    finally:
        client.close()


def test_collection_endpoints_agree_with_the_fixtures(internal):  # noqa: F811
    _seed(internal)
    assert E6_FIXTURES == ["object_collection_replies", "object_collection_replies_page", "object_collection_likes", "object_collection_not_found"]
    for name in E6_FIXTURES:
        internal.assert_fixture(name)
    federation_collection_routes.StructuredObjectCollectionResponse.model_validate(fixture("object_collection_replies")["response"])
    # The object record has the two numbers; shares returns the structured collection count.
    record = internal.get(f"/objects/{OBJECT_ID}").json()
    assert (record["likes"], record["shares"]) == (2, 1)
    assert internal.get(f"/objects/{OBJECT_ID}/collections/shares").json() == {"items": [], "total": 1, "prev_cursor": None, "next_cursor": None}


def test_replies_have_no_deleted_note_no_blocked_domain_and_each_post_one_time(internal):  # noqa: F811
    _seed(internal)
    first = internal.get(f"/objects/{OBJECT_ID}/collections/replies").json()
    assert first["items"] == [f"{ORIGIN}/ap/objects/{SELF_REPLY}", f"{ORIGIN}/ap/objects/{BOB_REPLY}", CAROL_REPLY]
    assert first["total"] == 3 and first["prev_cursor"] is None and first["next_cursor"] is None
    page = internal.get(f"/objects/{OBJECT_ID}/collections/replies?cursor=1").json()
    assert page["items"] == [f"{ORIGIN}/ap/objects/{BOB_REPLY}", CAROL_REPLY]
    assert page["prev_cursor"] == "0" and page["next_cursor"] is None
    # An account that is not an actor now has no reply in the list.
    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        conn.execute("UPDATE accounts SET status='suspended' WHERE id=?", (internal.bob,))
        conn.commit()
    finally:
        conn.close()
    assert internal.get(f"/objects/{OBJECT_ID}/collections/replies").json()["items"] == [f"{ORIGIN}/ap/objects/{SELF_REPLY}", CAROL_REPLY]
    assert internal.get(f"/objects/{OBJECT_ID}/collections/replies?cursor=1").json()["items"] == [CAROL_REPLY]


def test_refusals_of_the_collection_route(internal):  # noqa: F811
    _seed(internal)
    base = f"/objects/{OBJECT_ID}/collections"
    for path, status in ((f"{base}/followers", 404), (f"{base}/likes?cursor=1", 404), (f"{base}/replies?page=true", 400), (f"{base}/replies?page=1", 400), (f"{base}/replies?cursor=x", 400), (f"{base}/replies?other=1", 400), (f"{base}/replies?cursor=21", 404), ("/objects/abc/collections/replies", 404)):
        assert internal.get(path).status_code == status, path
    # A note is an own object too: it has collections. A deleted note has none.
    assert internal.get(f"/objects/{SELF_REPLY}/collections/replies").json() == {"items": [], "total": 0, "prev_cursor": None, "next_cursor": None}
    assert internal.get(f"/objects/{DELETED_REPLY}/collections/replies").status_code == 404


def test_lane_b_collection_helpers_build_plus_ones_and_source_index():
    plus_ones = object_collections.plus_ones_collection(f"{OBJECT}/plus-ones", {"total": 4, "servers": 2, "score": 3})
    assert (plus_ones["type"], plus_ones["totalItems"]) == ("Collection", 4)
    index = object_collections.source_index(f"{ORIGIN}/ap/sources/{'a' * 64}", [f"{OBJECT}"])
    assert index["totalItems"] == 1 and index["orderedItems"] == [OBJECT]


def test_lane_b_body_manifest_and_body_translation_endpoint(internal):  # noqa: F811
    from claire.store import translations as translations_store
    from claire.translation import service as translation_service
    from claire.translation import sources as translation_sources

    conn = dbm.connect_existing(internal.settings.db_file)
    client = client_db.connect_client_existing(client_db.client_db_path(internal.settings.db_file))
    try:
        conn.execute("UPDATE documents SET lang='en', detail='= English Doc\n\nBody text.', detail_html='<p>Body text.</p>' WHERE id='doc-published'")
        conn.commit()
        src = translation_sources.object_source(conn, client, origin=ORIGIN, iri=OBJECT, part="body", reader_account_id=internal.alice, settings_lang=None)
        assert src is not None
        made = translation_service.plan(src)
        translations_store.put(
            client,
            OBJECT,
            "body",
            "ko",
            source_texts=made.texts,
            provider="deepl",
            source_language="en",
            texts=["<p>본문 텍스트.</p>", "한국어 제목"],
            characters=20,
            now=1800000400.0,
            source_updated_at=1800000400.0,
        )
        client.commit()
    finally:
        client.close()
        conn.close()

    from tests.test_federation_routes import _store_fixture_keys

    _store_fixture_keys(internal, internal.alice, "actor_keys")
    signer = "https://remote.example/ap/actors/server"
    body_res = internal.get(f"/objects/{OBJECT_ID}/body?signer={signer}")
    assert body_res.status_code == 200
    body_doc = body_res.json()["document"]
    assert "https://w3id.org/fep/22cd" in body_doc["@context"]
    assert body_doc["inLanguage"] == "en"
    assert len(body_doc["translations"]) == 1
    assert body_doc["translations"][0]["inLanguage"] == "ko"
    assert body_doc["translations"][0]["url"].endswith(f"/ap/objects/{OBJECT_ID}/body/translations/ko")

    # Unsigned or unknown signer -> 404; missing language -> 404 (NEVER translates on demand).
    assert internal.get(f"/objects/{OBJECT_ID}/body/translations/ko").status_code == 404
    assert internal.get(f"/objects/{OBJECT_ID}/body/translations/ko?signer=https://remote.example/users/dan").status_code == 404
    assert internal.get(f"/objects/{OBJECT_ID}/body/translations/fr?signer={signer}").status_code == 404

    tr_res = internal.get(f"/objects/{OBJECT_ID}/body/translations/ko?signer={signer}")
    assert tr_res.status_code == 200
    tr_doc = tr_res.json()["document"]
    assert tr_doc["type"] == "claire:RenditionBodyTranslation"
    assert tr_doc["inLanguage"] == "ko"
    assert tr_doc["name"] == "한국어 제목"
    assert tr_doc["content"] == "<p>본문 텍스트.</p>"
    assert tr_doc["translator"] == [f"{ORIGIN}/ap/actors/server"]
    assert tr_doc["claire:bodyHash"] == body_doc["claire:bodyHash"]
