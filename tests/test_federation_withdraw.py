"""The withdraw of a publication (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV7, claire.db version 67).

A withdraw (the 발행 취소 of the owner) is an edit: the object stays, its record is a mask, and a new publish gives the same object its content again. A retract (a privacy trigger) is a removal. The tests are on the interface between the store, the internal API that the sidecar reads, and the scheduled work of the opinions.
"""

from __future__ import annotations

import pytest

from claire.api import federation_routes
from claire.api.federation_internal import INTERNAL_PREFIX
from claire.federation import opinions as opinions_mod
from claire.federation import portable
from claire.store import accounts as accounts_store
from claire.store import client_db
from claire.store import db as dbm
from claire.store import document_renditions as renditions_store
from claire.store import federation as federation_store
from claire.store import federation_opinions as opinions_store
from claire.store import plus_ones
from tests.test_federation_opinions import CAROL, post
from tests.test_federation_rendition_objects import RENDITION_ID, _seed
from tests.test_federation_routes import ALICE_PUBLIC_ID, ALICE_THEME_ID, NOW, OBJECT_ID, SECOND_OBJECT_ID, _isolate, fixture, internal  # noqa: F401  (pytest fixtures)
from tests.typing_helpers import need

ORIGIN = "https://claire.example.com"
OBJECT = f"{ORIGIN}/ap/objects/{OBJECT_ID}"
READER = "https://remote.example/ap/actors/server"
WITHDRAWN_AT = float(NOW) + 100.0
PERMALINK = f"{ORIGIN}/silvercord/sharetkn23456abc"


def _withdraw(internal, *, now: float = WITHDRAWN_AT):  # noqa: F811
    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        task = federation_store.withdraw_object(conn, need(federation_store.get_object(conn, OBJECT_ID)), now=now)
        conn.commit()
        return task
    finally:
        conn.close()


def _update_tasks(internal) -> int:  # noqa: F811
    conn = dbm.connect_existing(internal.settings.db_file, readonly=True)
    try:
        return int(conn.execute("SELECT COUNT(*) FROM federation_outbox WHERE kind='update' AND object_public_id=?", (OBJECT_ID,)).fetchone()[0])
    finally:
        conn.close()


def test_withdraw_keeps_the_rows_and_the_marks_and_makes_one_update_task(internal):  # noqa: F811
    _seed(internal)
    # Another Claire server read the two bodies, and an account of it gave a +1 to the rendition.
    for number in (OBJECT_ID, RENDITION_ID):
        assert internal.get(f"/objects/{number}/body?signer={READER}").status_code == 200
    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        plus_ones.add(conn, RENDITION_ID, actor_iri="https://remote.example/ap/actors/9", actor_host="remote.example", activity_iri="https://remote.example/a/1", now=1.0)
        conn.commit()
    finally:
        conn.close()

    task = need(_withdraw(internal))
    assert (task.kind, task.object_public_id, task.status) == ("update", OBJECT_ID, "pending")
    # A second withdraw changes nothing and makes no task.
    assert _withdraw(internal, now=WITHDRAWN_AT + 50.0) is None
    assert _update_tasks(internal) == 1

    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        obj = need(federation_store.get_object(conn, OBJECT_ID))
        assert (obj.withdrawn_at, obj.updated_at, obj.published_at) == (WITHDRAWN_AT, WITHDRAWN_AT, 1800000310.0)
        # The object exists for each caller that asks for an object: the document object and its rendition object.
        assert need(federation_store.owning_object(conn, RENDITION_ID))[0].public_id == OBJECT_ID
        assert [(r.public_id, r.updated_at) for r in federation_store.rendition_objects_of(conn, OBJECT_ID)] == [(RENDITION_ID, WITHDRAWN_AT)]
        assert federation_store.get_tombstone(conn, OBJECT_ID) is None and federation_store.get_tombstone(conn, RENDITION_ID) is None
        assert plus_ones.counts(conn, RENDITION_ID)["total"] == 1
        # The body is not offered from now: each reader has the mark for the Delete of the knowledge outbox.
        assert sorted(tuple(r) for r in conn.execute("SELECT object_public_id, server_actor_iri, gone_at, template FROM federation_body_readers")) == [(OBJECT_ID, READER, WITHDRAWN_AT, "standard"), (RENDITION_ID, READER, WITHDRAWN_AT, "concise")]
        # It is not a publication: no list and no count of published objects has it.
        assert [o.public_id for o in federation_store.list_objects(conn, internal.alice, limit=10)] == [SECOND_OBJECT_ID]
        assert federation_store.count_objects(conn, internal.alice) == 1
        # While the object is withdrawn, a change of the document or of its renditions sends nothing and makes no rendition object.
        conn.execute("UPDATE documents SET title='A new title' WHERE id='doc-published'")
        assert federation_store.sync_object_content(conn, kb_id=ALICE_THEME_ID, document_id="doc-published", now=WITHDRAWN_AT + 60.0) is None
        renditions_store.store_additional(conn, "doc-published", ALICE_THEME_ID, template="academic", detail="= 학술\n\n본문.", lineage={}, now=WITHDRAWN_AT + 70.0)
        assert [r.template for r in federation_store.rendition_objects_of(conn, OBJECT_ID)] == ["concise"]
        conn.commit()
    finally:
        conn.close()
    assert _update_tasks(internal) == 1


@pytest.mark.parametrize("languages, server_lang, name", [(None, None, "Publication withdrawn"), (["ko"], None, "발행을 취소했습니다"), (None, "ko", "발행을 취소했습니다"), (["en"], "ko", "Publication withdrawn")])
def test_the_record_of_a_withdrawn_object_is_a_mask_in_the_locale_of_the_account(internal, languages, server_lang, name):  # noqa: F811
    _seed(internal)
    before = {number: internal.get(f"/objects/{number}").json() for number in (OBJECT_ID, RENDITION_ID)}
    assert before[OBJECT_ID]["body_hash"] and before[OBJECT_ID]["source_key"] and before[OBJECT_ID]["name"] != name
    store = internal.store()
    try:
        store.update_preferred_languages(internal.alice, languages)
        store.conn.commit()
    finally:
        store.conn.close()
    # The server locale (CLAIRE_LANG) applies only when the account has no supported language.
    internal.settings.ui_lang = server_lang
    _withdraw(internal)

    mask = federation_routes.WITHDRAWN_MASK_HTML
    assert mask == "<p>▒▒▒▒▒▒▒▒▒▒▒▒ ▒▒▒▒▒▒▒ ▒▒▒▒▒▒▒▒▒▒<br>▒▒▒▒▒ ▒▒▒▒▒▒▒▒ ▒▒▒▒▒▒</p>"
    for number, url in ((OBJECT_ID, PERMALINK), (RENDITION_ID, f"{PERMALINK}/renditions/concise")):
        response = internal.get(f"/objects/{number}")
        assert response.status_code == 200, number
        record = response.json()
        # The title of a withdrawn publication, the mask in place of the abstract, and the permalink, which stays.
        expected_lang = "ko" if name == "발행을 취소했습니다" else "en"
        assert (record["name"], record["summary"], record["content"], record["url"]) == (name, mask, f'{mask}<p><a href="{url}" rel="noopener noreferrer">{url}</a></p>', url)
        assert (record["name_language"], record["content_language"]) == (expected_lang, None)
        # No body and no source key: another Claire server does not show the object as a rendition.
        assert (record["body_hash"], record["source_key"], record["source_id_version"]) == (None, None, None)
        assert (record["updated_at"], record["published_at"]) == (WITHDRAWN_AT, before[number]["published_at"])
        # Each other field is the one of the published object: the shape of the record does not change.
        same = ("public_id", "actor_public_id", "type", "likes", "shares", "rendition_of", "template", "template_version", "plus_ones", "plus_one_servers", "plus_one_score")
        assert {key: record[key] for key in same} == {key: before[number][key] for key in same}
        assert set(record) == set(before[number])
        assert "Published Title" not in response.text and "Hello" not in response.text


def test_a_withdrawn_object_is_in_no_list_and_keeps_its_collections_and_its_reactions(internal):  # noqa: F811
    _seed(internal)
    source_path = fixture("source_index")["request"]["path"].removeprefix(INTERNAL_PREFIX)
    items = internal.get(source_path).json()["document"]["orderedItems"]
    # The account has a portable identity (FNU3a): the lists give the address of the object through the gateway.
    conn = dbm.connect_existing(internal.settings.db_file, readonly=True)
    try:
        portable_did = need(need(accounts_store.AccountStore(conn).get(internal.alice)).portable_did)
    finally:
        conn.close()
    assert portable.object_portable_iri(ORIGIN, OBJECT_ID, portable_did=portable_did) in items
    _withdraw(internal)

    # Published lists: the outbox collection, the source index, the body route, and the collection of the renditions.
    outbox = internal.get(f"/actors/{ALICE_PUBLIC_ID}/outbox").json()
    assert (outbox["total"], [item["id"] for item in outbox["items"]]) == (1, [str(SECOND_OBJECT_ID)])
    assert internal.get(source_path).json()["document"]["orderedItems"] == []
    for number in (OBJECT_ID, RENDITION_ID):
        assert internal.get(f"/objects/{number}/body?signer={READER}").status_code == 404, number
    renditions = internal.get(f"/objects/{OBJECT_ID}/collections/renditions")
    assert (renditions.status_code, renditions.json()["document"]["totalItems"], renditions.json()["document"]["orderedItems"]) == (200, 0, [])

    # The object exists: its replies, likes, shares, and +1 collections answer, and a new Like is accepted as before.
    for name in ("replies", "likes", "shares", "plus-ones"):
        assert internal.get(f"/objects/{OBJECT_ID}/collections/{name}").status_code == 200, name
    like = fixture("inbox_event_like")["request"]
    answer = internal.call(like)
    assert (answer.status_code, answer.json()["decision"]) == (200, "accepted")
    assert internal.get(f"/objects/{OBJECT_ID}").json()["likes"] == 1
    # A +1 of another Claire server needs a published rendition.
    from claire.federation.knowledge import handlers, journal

    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        with pytest.raises(journal.HandlerRefusal, match="not_a_rendition"):
            handlers._own_rendition(journal.HandlerContext(conn=conn, origin=ORIGIN, now=WITHDRAWN_AT + 1.0), OBJECT)
    finally:
        conn.close()


def test_the_run_keeps_the_opinions_of_a_withdrawn_object_and_the_daily_refresh_continues(internal):  # noqa: F811
    client = client_db.connect_client_existing(client_db.client_db_path(internal.settings.db_file))
    try:
        assert opinions_store.store_objects(client, OBJECT, [post(CAROL, in_reply_to=OBJECT)], quoting=set(), delivered=set(), now=NOW) == 1
        client.execute("INSERT INTO federation_timeline_items (account_id, object_iri, object_type, author_iri, author_json, content_html, in_reply_to_iri, received_at) VALUES (?, ?, 'Note', 'https://remote.example/users/carol', '{}', '', ?, ?)", (internal.alice, CAROL, OBJECT, WITHDRAWN_AT + 10.0))
        client.commit()
    finally:
        client.close()
    _withdraw(internal)
    conn = dbm.connect_existing(internal.settings.db_file)
    client = client_db.connect_client_existing(client_db.client_db_path(internal.settings.db_file))
    try:
        assert opinions_mod.purge_gone_objects(conn, client, origin=ORIGIN) == 0
        assert [o.opinion_iri for o in opinions_store.opinions_of(client, OBJECT)] == [CAROL]
        # A reply that came after the withdraw makes the object active: the daily refresh asks for its opinions.
        assert [iri for iri, _published in opinions_mod.active_objects(conn, client, origin=ORIGIN, now=WITHDRAWN_AT + 20.0)] == [OBJECT]
        # A privacy trigger is a removal: then the opinions go away.
        federation_store.retract_objects(conn, kb_id=ALICE_THEME_ID, document_ids=["doc-published"], now=WITHDRAWN_AT + 30.0)
        conn.commit()
        assert opinions_mod.purge_gone_objects(conn, client, origin=ORIGIN) == 1
    finally:
        client.close()
        conn.close()


def test_a_new_publish_gives_the_same_object_its_content_again(internal):  # noqa: F811
    _seed(internal)
    before = {number: internal.get(f"/objects/{number}").json() for number in (OBJECT_ID, RENDITION_ID)}
    _withdraw(internal)
    again = WITHDRAWN_AT + 500.0
    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        # A rendition that the owner made while the object was withdrawn gets its object with the new publish.
        renditions_store.store_additional(conn, "doc-published", ALICE_THEME_ID, template="academic", detail="= 학술\n\n본문.", lineage={}, now=WITHDRAWN_AT + 70.0)
        obj, task, created = federation_store.publish_document(conn, account_id=internal.alice, kb_id=ALICE_THEME_ID, document_id="doc-published", published_by_account_id=internal.alice, salt=accounts_store.AccountStore(conn).id_salt(), now=again)
        conn.commit()
        assert (obj.public_id, obj.published_at, obj.updated_at, obj.withdrawn_at, created) == (OBJECT_ID, 1800000310.0, again, None, False)
        assert (task.kind, task.object_public_id) == ("update", OBJECT_ID)
        assert [(r.template, r.public_id == RENDITION_ID) for r in federation_store.rendition_objects_of(conn, OBJECT_ID)] == [("concise", True), ("academic", False)]
        assert [o.public_id for o in federation_store.list_objects(conn, internal.alice, limit=10)] == [SECOND_OBJECT_ID, OBJECT_ID]
        # The stored digest is the one of the content that the followers get now: the same content sends nothing more.
        assert federation_store.sync_object_content(conn, kb_id=ALICE_THEME_ID, document_id="doc-published", now=again + 1.0) is None
    finally:
        conn.close()
    for number in (OBJECT_ID, RENDITION_ID):
        record = internal.get(f"/objects/{number}").json()
        assert {**record, "updated_at": None} == {**before[number], "updated_at": None}, number
        assert record["updated_at"] == again
    assert internal.get(f"/objects/{OBJECT_ID}/body?signer={READER}").status_code == 200
    assert len(internal.get(f"/objects/{OBJECT_ID}/collections/renditions").json()["document"]["orderedItems"]) == 3
    assert internal.get(f"/actors/{ALICE_PUBLIC_ID}/outbox").json()["total"] == 2


def test_a_privacy_trigger_removes_a_withdrawn_object(internal):  # noqa: F811
    _seed(internal)
    _withdraw(internal)
    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        plus_ones.add(conn, RENDITION_ID, actor_iri="https://remote.example/ap/actors/9", actor_host="remote.example", activity_iri="https://remote.example/a/1", now=1.0)
        tasks = federation_store.retract_objects(conn, kb_id=ALICE_THEME_ID, now=WITHDRAWN_AT + 30.0)
        conn.commit()
        assert sorted((t.kind, t.object_public_id) for t in tasks) == [("delete", OBJECT_ID), ("delete", SECOND_OBJECT_ID)]
        assert federation_store.get_object(conn, OBJECT_ID) is None and federation_store.rendition_objects_of(conn, OBJECT_ID) == []
        assert plus_ones.counts(conn, RENDITION_ID)["total"] == 0
    finally:
        conn.close()
    for number in (OBJECT_ID, RENDITION_ID):
        gone = internal.get(f"/objects/{number}")
        assert (gone.status_code, gone.json()) == (410, {"error": "gone", "gone_at": WITHDRAWN_AT + 30.0}), number


def test_v66_database_gets_the_column_and_keeps_its_objects(tmp_path, monkeypatch):
    """The migration of version 67 completes by itself on a database of version 66: it adds the column, changes no row, and a second start changes nothing."""
    path = tmp_path / "claire.db"
    with monkeypatch.context() as m:
        m.setattr(dbm, "SCHEMA_VERSION", 66)
        m.setattr(dbm, "_migrate_v67_object_withdrawn_at", lambda conn: None)
        conn = dbm.connect(path)
        dbm.init_db(conn)
        assert dbm.stored_schema_version(conn) == 66
        assert "withdrawn_at" not in {row[1] for row in conn.execute("PRAGMA table_info(federation_objects)")}
        kb_id = int(conn.execute("SELECT id FROM knowledge_bases WHERE account_id=1 AND is_personal=1").fetchone()[0])
        conn.execute("INSERT INTO documents (id, kb_id, title, detail, detail_format, hidden, fetched_at) VALUES ('doc-old', ?, 'Old', 'Body', 'md', 0, 1)", (kb_id,))
        conn.execute("INSERT INTO federation_objects (public_id, account_id, kb_id, document_id, published_by_account_id, published_at, updated_at, content_digest) VALUES (?, 1, ?, 'doc-old', 1, 100.0, 200.0, 'digest')", (OBJECT_ID, kb_id))
        conn.commit()
        conn.close()
    conn = dbm.connect(path)
    try:
        dbm.init_db(conn)
        assert dbm.require_current_schema(conn) == dbm.SCHEMA_VERSION >= 67
        # An object from before this version is published: the step changes no row.
        obj = need(federation_store.get_object(conn, OBJECT_ID))
        assert (obj.document_id, obj.published_at, obj.updated_at, obj.withdrawn_at) == ("doc-old", 100.0, 200.0, None)
        assert conn.execute("SELECT content_digest FROM federation_objects WHERE public_id=?", (OBJECT_ID,)).fetchone()[0] == "digest"
        assert need(federation_store.withdraw_object(conn, obj, now=300.0)).kind == "update"
        conn.commit()
        first = list(conn.iterdump())
        dbm.init_db(conn)
        dbm.init_db(conn)
        assert list(conn.iterdump()) == first
        assert need(federation_store.get_object(conn, OBJECT_ID)).withdrawn_at == 300.0
    finally:
        conn.close()
