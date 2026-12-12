"""Opinions of published objects (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.11 B, C, and E, phases E7a, E7c, and E8, contract 1.23, client.db version 11).

The interface between Claire and the sidecar (each endpoint agrees with its contract fixture; the sidecar tests read the same files), the rules of the store (which posts are opinions, and what a 404 does), the remote ``Delete`` of an opinion, and the scheduled run (the opinions of a gone object, and the daily refresh).
"""

from __future__ import annotations

from typing import Any

from claire.federation import opinions as opinions_mod
from claire.store import client_db
from claire.store import federation_opinions as opinions_store
from claire.store import db as dbm
from tests.test_federation_routes import GONE_OBJECT_ID, NOW, OBJECT_ID, _isolate, internal  # noqa: F401  (pytest fixtures)
from tests.typing_helpers import need

ORIGIN = "https://claire.example.com"
OBJECT = f"{ORIGIN}/ap/objects/{OBJECT_ID}"
CAROL = "https://remote.example/users/carol/notes/9"
ERIN = "https://other.example/users/erin/notes/3"
DAN_QUOTE = "https://remote.example/users/dan/notes/5"
OUTSIDE = "https://other.example/users/erin/notes/4"
FIXTURES = ["opinion_tasks", "opinion_objects"]


def post(iri: str, *, in_reply_to: str | None = None, quote: str | None = None, text: str = "A reply", published: float = NOW - 100.0, role: str | None = None) -> dict[str, Any]:
    """A post in the normal form of the timeline (FEDERATION_REMOTE_READING_DESIGN.md Section 6.3)."""
    author = iri.rsplit("/notes/", 1)[0]
    data: dict[str, Any] = {"object_iri": iri, "url": iri, "type": "Note", "author": {"iri": author, "name": author.rsplit("/", 1)[1].title(), "handle": f"@{author.rsplit('/', 1)[1]}@{author.split('/')[2]}"}, "name": None, "summary": None, "sensitive": False, "content_html": f"<p>{text} <a href=\"https://example.org/x\">link</a></p><script>x</script>", "language": "en", "published_at": published, "updated_at": None, "attachments": [], "context": None, "in_reply_to": in_reply_to, "quote": quote, "quote_authorized": None}
    if role is not None:
        data["role"] = role
    return data


def _client(internal):  # noqa: F811
    return client_db.connect_client_existing(client_db.client_db_path(internal.settings.db_file))


def _seed(internal) -> None:  # noqa: F811
    """A delivered reply of carol, an approved quote of dan, and a fetch that waits."""
    client = _client(internal)
    try:
        client.execute("INSERT INTO federation_timeline_items (account_id, object_iri, object_type, author_iri, author_json, content_html, in_reply_to_iri, received_at) VALUES (?, ?, 'Note', 'https://remote.example/users/carol', '{}', '', ?, ?)", (internal.alice, CAROL, OBJECT, NOW - 200.0))
        client.execute("INSERT INTO federation_quote_authorizations (account_id, object_public_id, quoting_object_iri, quoting_actor_iri, request_iri, state, created_at, updated_at) VALUES (?, ?, ?, 'https://remote.example/users/dan', 'https://remote.example/requests/1', 'approved', ?, ?)", (internal.alice, OBJECT_ID, DAN_QUOTE, NOW - 150.0, NOW - 150.0))
        assert opinions_store.request_fetch(client, OBJECT, own=True, object_published=NOW - 3600.0, now=NOW - 10.0) is not None
        client.commit()
    finally:
        client.close()


def test_opinion_endpoints_agree_with_the_fixtures_and_store_the_opinions(internal):  # noqa: F811
    _seed(internal)
    for name in FIXTURES:
        internal.assert_fixture(name)
    client = _client(internal)
    try:
        stored = opinions_store.opinions_of(client, OBJECT)
        assert [(o.opinion_iri, o.parent_iri, o.kind, o.source) for o in stored] == [(CAROL, OBJECT, "reply", "delivered"), (DAN_QUOTE, OBJECT, "quote", "fetched"), (ERIN, CAROL, "reply", "fetched")]
        fetch = need(opinions_store.get_fetch(client, OBJECT))
        assert (fetch.status, fetch.result_count) == ("finished", 3)
    finally:
        client.close()
    # The replies collection lists the fetched direct reply once, and no post that is not an opinion of the object.
    page = internal.get(f"/objects/{OBJECT_ID}/collections/replies").json()
    assert page["total"] == 1 and page["items"] == [CAROL]
    # A later call for a fetch that does not wait has no answer.
    assert internal.call({"method": "POST", "path": "/internal/federation/v1/opinion-objects", "body": {"task_id": 1, "objects": [], "gone": [], "done": True}}).status_code == 404


def test_a_gone_opinion_is_forgotten_its_replies_stay_and_a_hidden_one_is_not_listed(internal):  # noqa: F811
    _seed(internal)
    client = _client(internal)
    try:
        assert opinions_store.store_objects(client, OBJECT, [post(CAROL, in_reply_to=OBJECT), post(ERIN, in_reply_to=CAROL)], quoting=set(), delivered=set(), now=NOW) == 2
        # A post that replies to no opinion of the object, and a post that quotes another object, are not opinions.
        assert opinions_store.store_objects(client, OBJECT, [post(OUTSIDE, in_reply_to="https://other.example/x"), post(DAN_QUOTE, quote="https://other.example/y")], quoting=set(), delivered=set(), now=NOW) == 0
        # A quote post of the object is an opinion; a reply to the quote post is not (Section 5.11 B4).
        assert opinions_store.store_objects(client, OBJECT, [post(DAN_QUOTE, quote=OBJECT), post(OUTSIDE, in_reply_to=DAN_QUOTE)], quoting=set(), delivered=set(), now=NOW) == 1
        assert opinions_store.forget(client, OBJECT, [DAN_QUOTE]) == 1
        # A second read of the same post changes its row and makes no new one.
        assert opinions_store.store_objects(client, OBJECT, [post(CAROL, in_reply_to=OBJECT, text="Changed")], quoting=set(), delivered=set(), now=NOW + 1) == 0
        assert "Changed" in next(o for o in opinions_store.opinions_of(client, OBJECT) if o.opinion_iri == CAROL).content_html
        # A 404 of carol: her row goes away and the reply of erin hangs under the object.
        assert opinions_store.forget(client, OBJECT, [CAROL]) == 1
        assert [(o.opinion_iri, o.parent_iri) for o in opinions_store.opinions_of(client, OBJECT)] == [(ERIN, OBJECT)]
        assert opinions_store.hide(client, OBJECT, ERIN, hidden_by=1, hidden=True, now=NOW) is True
        assert opinions_store.opinions_of(client, OBJECT) == []
        client.commit()
    finally:
        client.close()
    # erin hangs under the object now, but she is hidden: not listed. The delivered reply of carol stays in the timeline until its Delete comes.
    assert internal.get(f"/objects/{OBJECT_ID}/collections/replies").json()["items"] == [CAROL]


def test_a_fetch_is_due_only_for_an_object_older_than_five_minutes_and_after_fifteen_minutes(internal):  # noqa: F811
    client = _client(internal)
    try:
        assert opinions_store.request_fetch(client, OBJECT, own=True, object_published=NOW - 60.0, now=NOW) is None
        first = need(opinions_store.request_fetch(client, OBJECT, own=True, object_published=NOW - 600.0, now=NOW))
        # A fetch that waits is the answer of the next request; no second row.
        assert need(opinions_store.request_fetch(client, OBJECT, own=True, object_published=NOW - 600.0, now=NOW + 5)).id == first.id
        opinions_store.finish(client, first.id, result_count=0, now=NOW + 10)
        assert opinions_store.request_fetch(client, OBJECT, own=True, object_published=NOW - 600.0, now=NOW + 60) is None
        again = need(opinions_store.request_fetch(client, OBJECT, own=True, object_published=NOW - 600.0, now=NOW + opinions_store.FETCH_INTERVAL_SECONDS + 1))
        assert again.status == "pending"
        # A fetch that the sidecar leased three times without an end fails.
        for step in range(opinions_store.MAX_ATTEMPTS):
            assert len(opinions_store.lease(client, now=NOW + 2000 + step * 400, limit=5)) == 1
        assert opinions_store.lease(client, now=NOW + 4000, limit=5) == []
        assert need(opinions_store.get_fetch(client, OBJECT)).status == "failed"
    finally:
        client.close()


def test_the_text_of_a_remote_post_is_text_and_links_only() -> None:
    """Section 5.11 D2: no markup, image, or style of a remote server enters the page."""
    html = '<p>Hello <b>bold</b> <a href="https://a.example/x" onclick="x()">site</a><br>next line</p><p><img src="https://a.example/i.png"> <a href="javascript:alert(1)">bad</a><script>alert(1)</script></p><ul><li>one</li><li>two</li></ul>'
    assert opinions_mod.text_segments(html) == [
        [{"text": "Hello bold "}, {"text": "site", "href": "https://a.example/x"}, {"text": "\n"}, {"text": "next line"}],
        [{"text": " bad"}],
        [{"text": "one"}],
        [{"text": "two"}],
    ]


def _delete_event(actor: str, object_iri: str) -> dict[str, Any]:
    """The timeline event of a remote ``Delete`` (the form of the fixture ``timeline_event_delete``)."""
    return {"method": "POST", "path": "/internal/federation/v1/timeline-events", "body": {"event_id": f"{actor}#delete/1", "type": "Delete", "recipient_public_id": None, "actor": {"iri": actor, "inbox": f"{actor}/inbox", "shared_inbox": None}, "announced_by": None, "object_iri": object_iri, "public": None, "object": None, "parents": [], "actor_type": "Person", "mentioned": [], "in_reply_to": None, "verified_by": "http-signature"}}


def test_a_remote_delete_of_the_author_removes_the_opinion_and_keeps_its_replies(internal):  # noqa: F811
    client = _client(internal)
    try:
        assert opinions_store.store_objects(client, OBJECT, [post(CAROL, in_reply_to=OBJECT), post(ERIN, in_reply_to=CAROL)], quoting=set(), delivered=set(), now=NOW) == 2
        client.commit()
    finally:
        client.close()
    # Only the author deletes: a Delete of another actor changes nothing.
    assert internal.call(_delete_event("https://remote.example/users/dan", CAROL)).json()["decision"] == "ignored"
    answer = internal.call(_delete_event("https://remote.example/users/carol", CAROL)).json()
    assert (answer["decision"], answer["items"]) == ("accepted", 1)
    client = _client(internal)
    try:
        assert [(o.opinion_iri, o.parent_iri) for o in opinions_store.opinions_of(client, OBJECT)] == [(ERIN, OBJECT)]
    finally:
        client.close()


def test_the_run_deletes_the_opinions_of_a_gone_object_only(internal):  # noqa: F811
    from claire.federation import opinion_scheduler

    gone = f"{ORIGIN}/ap/objects/{GONE_OBJECT_ID}"
    client = _client(internal)
    try:
        assert opinions_store.store_objects(client, OBJECT, [post(CAROL, in_reply_to=OBJECT)], quoting=set(), delivered=set(), now=NOW) == 1
        assert opinions_store.store_objects(client, gone, [post(ERIN, in_reply_to=gone)], quoting=set(), delivered=set(), now=NOW) == 1
        assert opinions_store.request_fetch(client, gone, own=True, object_published=NOW - 3600.0, now=NOW) is not None
        client.commit()
    finally:
        client.close()
    assert opinion_scheduler.run_once(internal.settings, now=NOW)["removed"] == 1
    client = _client(internal)
    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        assert opinions_store.object_iris(client) == [OBJECT]
        assert opinions_mod.purge_gone_objects(conn, client, origin=ORIGIN) == 0
    finally:
        conn.close()
        client.close()


def test_the_daily_refresh_asks_for_the_objects_with_activity_in_seven_days(internal):  # noqa: F811
    from claire.federation import opinion_scheduler
    from tests.test_federation_routes import SECOND_OBJECT_ID

    # Three days after the publication: a delivered reply to the object two days ago, and a like of the second object eight days ago.
    at = NOW + 3 * 86400
    client = _client(internal)
    try:
        client.execute("INSERT INTO federation_timeline_items (account_id, object_iri, object_type, author_iri, author_json, content_html, in_reply_to_iri, received_at) VALUES (?, ?, 'Note', 'https://remote.example/users/carol', '{}', '', ?, ?)", (internal.alice, CAROL, OBJECT, at - 2 * 86400))
        client.execute("INSERT INTO federation_object_reactions (object_public_id, kind, actor_iri, activity_iri, account_id, received_at) VALUES (?, 'like', 'https://remote.example/users/dan', 'https://remote.example/likes/1', ?, ?)", (SECOND_OBJECT_ID, internal.alice, at - 8 * 86400))
        client.commit()
    finally:
        client.close()
    assert opinion_scheduler.run_once(internal.settings, now=at) == {"removed": 0, "refreshed": 1}
    client = _client(internal)
    try:
        assert [(f.object_iri, f.status, f.own) for f in (opinions_store.get_fetch(client, iri) for iri in (OBJECT, f"{ORIGIN}/ap/objects/{SECOND_OBJECT_ID}")) if f is not None] == [(OBJECT, "pending", True)]
        opinions_store.finish(client, need(opinions_store.get_fetch(client, OBJECT)).id, result_count=0, now=at + 60)
        client.commit()
    finally:
        client.close()
    # One refresh in one day: a run one hour later asks for nothing, a run one day later asks again.
    assert opinion_scheduler.run_once(internal.settings, now=at + 3600)["refreshed"] == 0
    assert opinion_scheduler.run_once(internal.settings, now=at + 86400)["refreshed"] == 1


def test_version_12_adds_the_attachments_to_a_table_of_version_11(tmp_path):
    import sqlite3

    conn = sqlite3.connect(tmp_path / "client.db")
    try:
        # The table of version 11, with one row.
        conn.execute("CREATE TABLE federation_opinions (object_iri TEXT NOT NULL, opinion_iri TEXT NOT NULL, parent_iri TEXT NOT NULL, kind TEXT NOT NULL, source TEXT NOT NULL, author_iri TEXT NOT NULL, author_name TEXT, author_handle TEXT, url TEXT, content_html TEXT NOT NULL, language TEXT, summary TEXT, sensitive INTEGER NOT NULL DEFAULT 0, published REAL, updated REAL, fetched_at REAL NOT NULL, hidden_at REAL, hidden_by INTEGER, PRIMARY KEY (object_iri, opinion_iri))")
        conn.execute("INSERT INTO federation_opinions (object_iri, opinion_iri, parent_iri, kind, source, author_iri, content_html, fetched_at) VALUES (?, ?, ?, 'reply', 'fetched', 'https://remote.example/users/carol', '<p>x</p>', 1.0)", (OBJECT, CAROL, OBJECT))
        opinions_store.add_attachments_column(conn)
        opinions_store.add_attachments_column(conn)
        assert [o.attachments for o in opinions_store.opinions_of(conn, OBJECT)] == [[]]
    finally:
        conn.close()


def test_opinions_view_includes_multi_hop_local_replies_up_to_depth_eight(internal):  # noqa: F811
    client = _client(internal)
    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        parent = OBJECT
        for hop in range(1, 11):
            pub = 7000 + hop
            client.execute("INSERT INTO federation_notes (public_id, account_id, in_reply_to_iri, content_text, content_html, mentions_json, published_at, updated_at) VALUES (?, ?, ?, ?, ?, '[]', ?, ?)", (pub, internal.alice, parent, f"Hop {hop}", f"<p>Hop {hop}</p>", NOW + hop, NOW + hop))
            parent = f"{ORIGIN}/ap/objects/{pub}"
        # Hide an opinion and add a local reply to it: the hidden child must stay hidden.
        opinions_store.store_objects(client, OBJECT, [post(CAROL, in_reply_to=OBJECT)], quoting=set(), delivered=set(), now=NOW)
        opinions_store.hide(client, OBJECT, CAROL, hidden_by=internal.alice, hidden=True, now=NOW)
        client.execute("INSERT INTO federation_notes (public_id, account_id, in_reply_to_iri, content_text, content_html, mentions_json, published_at, updated_at) VALUES (7099, ?, ?, 'Under hidden', '<p>Under hidden</p>', '[]', ?, ?)", (internal.alice, CAROL, NOW + 99, NOW + 99))
        client.commit()
        view = opinions_mod.opinions_view(conn, client, object_iri=OBJECT, object_public_id=OBJECT_ID, origin=ORIGIN, actor_ids={internal.alice}, now=NOW + 200, reader_account_id=None)
        iris = [item["iri"] for item in view["opinions"]]
        assert iris == [f"{ORIGIN}/ap/objects/{7000 + h}" for h in range(1, 9)]
        assert f"{ORIGIN}/ap/objects/7099" not in iris
    finally:
        conn.close()
        client.close()


def test_rendition_replies_and_self_or_hidden_reactions(internal):  # noqa: F811
    from claire.store import document_renditions as renditions_store
    from claire.store import federation as federation_store
    from tests.test_federation_routes import ALICE_IRI, ALICE_THEME_ID, BOB_IRI, SECOND_OBJECT_ID

    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        renditions_store.record_primary(conn, "doc-published", ALICE_THEME_ID, lineage={}, now=NOW - 100)
        renditions_store.store_additional(conn, "doc-published", ALICE_THEME_ID, template="concise", detail="= 간결\n\nShort", lineage={}, now=NOW - 90)
        conn.commit()
        rendition_id = federation_store.rendition_objects_of(conn, OBJECT_ID)[0].public_id
    finally:
        conn.close()
    rendition_iri = f"{ORIGIN}/ap/objects/{rendition_id}"

    # Non-follower remote reply to a non-primary rendition object (no explicit mention) triggers mention, timeline item, notification, and opinion discovery.
    reply_iri = "https://remote.example/users/stranger/notes/77"
    reply_event = {
        "method": "POST",
        "path": "/internal/federation/v1/timeline-events",
        "body": {
            "event_id": "https://remote.example/activities/r77",
            "type": "Create",
            "recipient_public_id": None,
            "actor": {"iri": "https://remote.example/users/stranger", "inbox": "https://remote.example/users/stranger/inbox", "shared_inbox": None},
            "announced_by": None,
            "object_iri": reply_iri,
            "public": True,
            "object": {**post(reply_iri, in_reply_to=rendition_iri), "quote": None},
            "parents": [],
            "actor_type": "Person",
            "mentioned": [],
            "in_reply_to": rendition_iri,
            "verified_by": "http-signature",
        },
    }
    res = internal.call(reply_event)
    assert res.status_code == 200 and res.json() == {"decision": "accepted", "reason": None, "items": 1, "notices": [], "forward_actor_public_ids": ["116412345678901234"]}
    client = _client(internal)
    try:
        assert [(r[0], r[1], r[2]) for r in client.execute("SELECT in_timeline, mention, in_reply_to_iri FROM federation_timeline_items WHERE account_id=? AND object_iri=?", (internal.alice, reply_iri))] == [(1, 1, rendition_iri)]
        assert [r[0] for r in client.execute("SELECT kind FROM notifications WHERE account_id=?", (internal.alice,))] == ["ap_mention"]
        assert opinions_store.request_fetch(client, rendition_iri, own=True, object_published=NOW - 3600, now=NOW) is not None
        client.commit()
    finally:
        client.close()
    tasks = internal.get("/opinion-tasks").json()["tasks"]
    assert any(t["object_iri"] == rendition_iri and reply_iri in t["start"] for t in tasks)

    # Self-like on own document object and own note are ignored without storing reactions; Announce from owner is still accepted.
    own_note_id = 816412345678901255
    client = _client(internal)
    try:
        client.execute("INSERT INTO federation_notes (public_id, account_id, content_text, content_html, published_at, updated_at) VALUES (?, ?, 'hi', '<p>hi</p>', ?, ?)", (own_note_id, internal.alice, NOW, NOW))
        client.commit()
    finally:
        client.close()

    def _inbox_like(actor_iri: str, target_iri: str, kind: str = "Like"):
        return internal.call({"method": "POST", "path": "/internal/federation/v1/inbox-events", "body": {"event_id": f"{actor_iri}#act/{kind}/{target_iri[-4:]}", "type": kind, "object_type": None, "recipient_public_id": None, "actor": {"iri": actor_iri, "inbox": f"{actor_iri}/inbox", "shared_inbox": None}, "object_iri": target_iri, "target_iri": None, "object_iris": [], "report_content": None, "verified_by": "http-signature"}})

    # The author can like an own object and an own note, as each other actor.
    assert _inbox_like(ALICE_IRI, OBJECT).json() == {"decision": "accepted", "reply": None, "reason": None}
    assert _inbox_like(ALICE_IRI, f"{ORIGIN}/ap/objects/{own_note_id}").json() == {"decision": "accepted", "reply": None, "reason": None}
    assert _inbox_like(ALICE_IRI, OBJECT, kind="Announce").json() == {"decision": "accepted", "reply": None, "reason": None}

    # Hidden document rejects new reactions with no_object.
    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        conn.execute("UPDATE documents SET hidden=1 WHERE id='doc-second'")
        conn.commit()
    finally:
        conn.close()
    assert _inbox_like(BOB_IRI, f"{ORIGIN}/ap/objects/{SECOND_OBJECT_ID}").json() == {"decision": "ignored", "reply": None, "reason": "no_object"}


def test_opinions_item_access_control_and_note_id_collision_guard(internal, monkeypatch):  # noqa: F811
    from types import SimpleNamespace
    from starlette.testclient import TestClient
    from claire.api.server import create_app
    from claire.core import ids
    from claire.store import accounts as accounts_store
    from tests.test_federation_routes import SECOND_OBJECT_ID

    rendition_id = 816412345678901266
    second_obj_iri = f"{ORIGIN}/ap/objects/{SECOND_OBJECT_ID}"
    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        conn.execute("INSERT INTO federation_rendition_objects (public_id, parent_public_id, template, created_at, updated_at) VALUES (?, ?, 'concise', ?, ?)", (rendition_id, OBJECT_ID, NOW, NOW))
        conn.execute("UPDATE documents SET lang='en' WHERE id='doc-published'")
        alice_session = accounts_store.create_account_session(conn, account_id=internal.alice, scope="owner", now=NOW)
        conn.commit()
    finally:
        conn.close()

    client = _client(internal)
    try:
        # Local notes: n_valid -> OBJECT, n_chain_16 -> ... -> n_valid, n_too_deep (17 hops), n_unrelated -> None, n_hidden -> OBJECT (also hidden in federation_opinions), n_under_hidden -> n_hidden, n_cycle_a <-> n_cycle_b.
        n_valid = 7100
        client.execute("INSERT INTO federation_notes (public_id, account_id, in_reply_to_iri, content_text, content_html, published_at, updated_at) VALUES (?, ?, ?, 'valid', '<p>valid</p>', ?, ?)", (n_valid, internal.alice, OBJECT, NOW, NOW))
        prev = f"{ORIGIN}/ap/objects/{n_valid}"
        for idx in range(1, 17):
            nid = 7100 + idx
            client.execute("INSERT INTO federation_notes (public_id, account_id, in_reply_to_iri, content_text, content_html, published_at, updated_at) VALUES (?, ?, ?, 'hop', '<p>hop</p>', ?, ?)", (nid, internal.alice, prev, NOW, NOW))
            prev = f"{ORIGIN}/ap/objects/{nid}"
        n_unrelated = 7200
        client.execute("INSERT INTO federation_notes (public_id, account_id, in_reply_to_iri, content_text, content_html, published_at, updated_at) VALUES (?, ?, NULL, 'unrelated', '<p>unrelated</p>', ?, ?)", (n_unrelated, internal.alice, NOW, NOW))
        n_hidden = 7201
        hidden_iri = f"{ORIGIN}/ap/objects/{n_hidden}"
        client.execute("INSERT INTO federation_notes (public_id, account_id, in_reply_to_iri, content_text, content_html, published_at, updated_at) VALUES (?, ?, ?, 'hidden note', '<p>hidden</p>', ?, ?)", (n_hidden, internal.alice, OBJECT, NOW, NOW))
        opinions_store.store_objects(client, OBJECT, [post(hidden_iri, in_reply_to=OBJECT)], quoting=set(), delivered=set(), now=NOW)
        opinions_store.hide(client, OBJECT, hidden_iri, hidden_by=internal.alice, hidden=True, now=NOW)
        n_under_hidden = 7202
        client.execute("INSERT INTO federation_notes (public_id, account_id, in_reply_to_iri, content_text, content_html, published_at, updated_at) VALUES (?, ?, ?, 'under hidden', '<p>under</p>', ?, ?)", (n_under_hidden, internal.alice, hidden_iri, NOW, NOW))
        client.execute("INSERT INTO federation_notes (public_id, account_id, in_reply_to_iri, content_text, content_html, published_at, updated_at) VALUES (7203, ?, ?, 'cyc a', '<p>a</p>', ?, ?)", (internal.alice, f"{ORIGIN}/ap/objects/7204", NOW, NOW))
        client.execute("INSERT INTO federation_notes (public_id, account_id, in_reply_to_iri, content_text, content_html, published_at, updated_at) VALUES (7204, ?, ?, 'cyc b', '<p>b</p>', ?, ?)", (internal.alice, f"{ORIGIN}/ap/objects/7203", NOW, NOW))
        client.commit()
    finally:
        client.close()

    with TestClient(create_app(settings=internal.settings, service=SimpleNamespace(provider=SimpleNamespace(name="stub"))), base_url=ORIGIN, follow_redirects=False) as http:
        headers = {"Cookie": f"__Host-claire_session={alice_session}", "Origin": ORIGIN}
        # Allowed: target object itself, direct local note, 15-hop local note (16 steps including direct parent -> OBJECT).
        assert http.post("/api/federation/opinions/item", json={"object": OBJECT, "opinion": OBJECT}, headers=headers).status_code == 200
        # The item of the document object has the content language of the object (contract 1.27), as the object path gives it.
        client = _client(internal)
        try:
            [(item_language,)] = client.execute("SELECT language FROM federation_timeline_items WHERE account_id=? AND object_iri=?", (internal.alice, OBJECT)).fetchall()
        finally:
            client.close()
        assert item_language == internal.get(f"/objects/{OBJECT_ID}").json()["content_language"] == "en"
        assert http.post("/api/federation/opinions/item", json={"object": OBJECT, "opinion": f"{ORIGIN}/ap/objects/{n_valid}"}, headers=headers).status_code == 200
        assert http.post("/api/federation/opinions/item", json={"object": OBJECT, "opinion": f"{ORIGIN}/ap/objects/7115"}, headers=headers).status_code == 200

        # Refused with 404 opinion_not_found: >16 hops, unrelated note, unrelated published document, hidden opinion (must not fall through), reply under hidden opinion, cycle.
        for bad_opinion in (f"{ORIGIN}/ap/objects/7116", f"{ORIGIN}/ap/objects/{n_unrelated}", second_obj_iri, hidden_iri, f"{ORIGIN}/ap/objects/{n_under_hidden}", f"{ORIGIN}/ap/objects/7203"):
            r = http.post("/api/federation/opinions/item", json={"object": OBJECT, "opinion": bad_opinion}, headers=headers)
            assert (r.status_code, r.json()["error"]) == (404, "opinion_not_found"), bad_opinion

        # Hidden target document also returns 404 opinion_not_found.
        conn = dbm.connect_existing(internal.settings.db_file)
        try:
            conn.execute("UPDATE documents SET hidden=1 WHERE id='doc-second'")
            conn.commit()
        finally:
            conn.close()
        r = http.post("/api/federation/opinions/item", json={"object": second_obj_iri, "opinion": second_obj_iri}, headers=headers)
        assert (r.status_code, r.json()["error"]) == (404, "opinion_not_found")

        # Note ID generation avoids colliding with federation_rendition_objects.
        generated = iter([rendition_id, 816412345678901277])
        monkeypatch.setattr(ids, "timestamp_id", lambda *_args, **_kwargs: next(generated))
        note_res = http.post("/api/federation/notes", json={"content": "No collision"}, headers=headers)
        assert note_res.status_code == 201 and note_res.json()["note"]["id"] == "816412345678901277"


def test_opinions_view_custom_frame_url_fn_and_remote_rendition_item_post(internal):  # noqa: F811
    import hashlib
    import time as _time
    from types import SimpleNamespace
    from starlette.testclient import TestClient
    from claire.api.server import create_app
    from claire.ingest.source_key import source_key
    from claire.store import accounts as accounts_store

    real_now = _time.time()
    remote_iri = "https://b.example/ap/objects/8001"
    expired_iri = "https://b.example/ap/objects/8002"
    blocked_iri = "https://blocked.example/ap/objects/8003"
    skey = source_key("https://arxiv.org/abs/2101.00001")
    digest = hashlib.sha256(b"body").hexdigest()

    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        alice_session = accounts_store.create_account_session(conn, account_id=internal.alice, scope="owner")
        conn.execute("INSERT INTO federation_domain_moderation (domain, severity, created_at, created_by, updated_at, updated_by, note) VALUES ('blocked.example', 'suspend', ?, 1, ?, 1, 'spam') ON CONFLICT(domain) DO NOTHING", (NOW, NOW))
        conn.execute(
            "INSERT INTO remote_renditions (iri, domain, source_key, template, template_version, rendition_of, account_iri, account_handle, account_name, name, url, updated, body_iri, body_hash, cached_body_hash, body_html, body_source, fetched_at, expires_at) "
            "VALUES (?, 'b.example', ?, 'standard', 'standard-v1', NULL, 'https://b.example/ap/actors/1', '@bob@b.example', 'Bob', 'Remote Title', 'https://b.example/view/1', '2027-01-15T08:05:20Z', ?, ?, ?, '<p>Remote body</p>', 'body', ?, ?)",
            (remote_iri, skey, f"{remote_iri}/body", digest, digest, real_now, real_now + 3600),
        )
        conn.execute(
            "INSERT INTO remote_renditions (iri, domain, source_key, template, template_version, rendition_of, account_iri, account_handle, account_name, name, url, updated, body_iri, body_hash, cached_body_hash, body_html, body_source, fetched_at, expires_at) "
            "VALUES (?, 'b.example', ?, 'standard', 'standard-v1', NULL, 'https://b.example/ap/actors/1', '@bob@b.example', 'Bob', 'Expired', NULL, NULL, ?, ?, ?, '<p>Old</p>', 'body', ?, ?)",
            (expired_iri, skey, f"{expired_iri}/body", digest, digest, real_now - 7200, real_now - 10),
        )
        conn.execute(
            "INSERT INTO remote_renditions (iri, domain, source_key, template, template_version, rendition_of, account_iri, account_handle, account_name, name, url, updated, body_iri, body_hash, cached_body_hash, body_html, body_source, fetched_at, expires_at) "
            "VALUES (?, 'blocked.example', ?, 'standard', 'standard-v1', NULL, 'https://blocked.example/ap/actors/1', '@bad@blocked.example', 'Bad', 'Blocked', NULL, NULL, ?, ?, ?, '<p>Bad</p>', 'body', ?, ?)",
            (blocked_iri, skey, f"{blocked_iri}/body", digest, digest, real_now, real_now + 3600),
        )
        conn.commit()
    finally:
        conn.close()

    client = _client(internal)
    try:
        opinions_store.store_objects(
            client,
            remote_iri,
            [
                post(CAROL, in_reply_to=remote_iri),
                post("https://blocked.example/notes/99", in_reply_to=remote_iri),
                post(ERIN, in_reply_to=remote_iri),
            ],
            quoting=set(),
            delivered=set(),
            now=NOW,
        )
        opinions_store.hide(client, remote_iri, ERIN, hidden_by=internal.alice, hidden=True, now=NOW)
        # Local reply chain under remote_iri: depth 1 and depth 16 allowed, depth 17 refused.
        prev = remote_iri
        for hop in range(1, 18):
            nid = 7500 + hop
            client.execute("INSERT INTO federation_notes (public_id, account_id, in_reply_to_iri, content_text, content_html, published_at, updated_at) VALUES (?, ?, ?, 'hop', '<p>hop</p>', ?, ?)", (nid, internal.alice, prev, NOW + hop, NOW + hop))
            prev = f"{ORIGIN}/ap/objects/{nid}"
        client.commit()
        conn = dbm.connect_existing(internal.settings.db_file)
        try:
            view = opinions_mod.opinions_view(conn, client, object_iri=remote_iri, object_public_id=None, origin=ORIGIN, actor_ids={internal.alice}, now=NOW, reader_account_id=None, frame_base="/ignored", frame_url_fn=lambda op_iri: f"https://uc.example/render/{opinions_store.opinion_key(op_iri)}")
        finally:
            conn.close()
        carol_item = next(item for item in view["opinions"] if item["iri"] == CAROL)
        assert carol_item["frame_url"] == f"https://uc.example/render/{opinions_store.opinion_key(CAROL)}"
    finally:
        client.close()

    with TestClient(create_app(settings=internal.settings, service=SimpleNamespace(provider=SimpleNamespace(name="stub"))), base_url=ORIGIN, follow_redirects=False) as http:
        headers = {"Cookie": f"__Host-claire_session={alice_session}", "Origin": ORIGIN}
        # Remote rendition object itself -> TimelineObject Article with in_timeline=0 and ISO timestamp parsed.
        self_res = http.post("/api/federation/opinions/item", json={"object": remote_iri, "opinion": remote_iri}, headers=headers)
        assert self_res.status_code == 200
        client = _client(internal)
        try:
            row = client.execute("SELECT object_type, name, url, in_timeline, published_at, updated_at FROM federation_timeline_items WHERE account_id=? AND object_iri=?", (internal.alice, remote_iri)).fetchone()
            assert row is not None
            assert (row[0], row[1], row[2], row[3]) == ("Article", "Remote Title", "https://b.example/view/1", 0)
            assert isinstance(row[4], float) and isinstance(row[5], float) and row[4] == row[5]
        finally:
            client.close()

        # Opinion of remote rendition, local reply up to depth 16 allowed.
        assert http.post("/api/federation/opinions/item", json={"object": remote_iri, "opinion": CAROL}, headers=headers).status_code == 200
        assert http.post("/api/federation/opinions/item", json={"object": remote_iri, "opinion": f"{ORIGIN}/ap/objects/7516"}, headers=headers).status_code == 200

        # Depth 17, hidden opinion, expired remote rendition, blocked remote rendition -> 404.
        assert http.post("/api/federation/opinions/item", json={"object": remote_iri, "opinion": f"{ORIGIN}/ap/objects/7517"}, headers=headers).status_code == 404
        assert http.post("/api/federation/opinions/item", json={"object": remote_iri, "opinion": ERIN}, headers=headers).status_code == 404
        assert http.post("/api/federation/opinions/item", json={"object": expired_iri, "opinion": expired_iri}, headers=headers).status_code == 404
        assert http.post("/api/federation/opinions/item", json={"object": blocked_iri, "opinion": blocked_iri}, headers=headers).status_code == 404
        # Blocked domain opinion -> 400 blocked_domain.
        blk_op = http.post("/api/federation/opinions/item", json={"object": remote_iri, "opinion": "https://blocked.example/notes/99"}, headers=headers)
        assert (blk_op.status_code, blk_op.json()["error"]) == (400, "blocked_domain")


def test_version_14_rebuilds_federation_opinions_idempotently_and_keeps_timeline_unchanged(tmp_path, monkeypatch) -> None:
    """Contract 1.28 / client.db v14: expand ``federation_opinions.kind`` check to include ``ancestor`` without changing ``federation_timeline_items``."""
    import sqlite3

    path = tmp_path / "client.db"
    with monkeypatch.context() as m:
        m.setattr(client_db, "CLIENT_SCHEMA_VERSION", 13)
        m.setattr(client_db, "_migrate_v14", lambda conn: None)
        conn = client_db.connect_client_db(path)
        try:
            conn.execute("DROP TABLE federation_opinions")
            conn.execute(
                """
                CREATE TABLE federation_opinions (
                    object_iri TEXT NOT NULL,
                    opinion_iri TEXT NOT NULL,
                    parent_iri TEXT NOT NULL,
                    kind TEXT NOT NULL CHECK (kind IN ('reply', 'quote')),
                    source TEXT NOT NULL CHECK (source IN ('delivered', 'fetched')),
                    author_iri TEXT NOT NULL,
                    author_name TEXT,
                    author_handle TEXT,
                    url TEXT,
                    content_html TEXT NOT NULL,
                    attachments_json TEXT NOT NULL DEFAULT '[]',
                    language TEXT,
                    summary TEXT,
                    sensitive INTEGER NOT NULL DEFAULT 0,
                    published REAL,
                    updated REAL,
                    fetched_at REAL NOT NULL,
                    hidden_at REAL,
                    hidden_by INTEGER,
                    PRIMARY KEY (object_iri, opinion_iri)
                )
                """
            )
            conn.execute("CREATE INDEX idx_federation_opinions_parent ON federation_opinions(object_iri, parent_iri)")
            conn.execute("INSERT INTO federation_opinions (object_iri, opinion_iri, parent_iri, kind, source, author_iri, content_html, fetched_at) VALUES (?, ?, ?, 'reply', 'fetched', 'https://remote.example/users/carol', '<p>r</p>', 1.0)", (OBJECT, CAROL, OBJECT))
            conn.execute("INSERT INTO federation_opinions (object_iri, opinion_iri, parent_iri, kind, source, author_iri, content_html, fetched_at) VALUES (?, ?, ?, 'quote', 'fetched', 'https://remote.example/users/dan', '<p>q</p>', 2.0)", (OBJECT, DAN_QUOTE, OBJECT))
            conn.execute("INSERT INTO federation_timeline_items (account_id, object_iri, object_type, author_iri, author_json, content_html, received_at) VALUES (1, ?, 'Note', 'https://remote.example/users/carol', '{}', '<p>tl</p>', 1.0)", (CAROL,))
            timeline_sql_before = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='federation_timeline_items'").fetchone()[0]
            try:
                conn.execute("INSERT INTO federation_opinions (object_iri, opinion_iri, parent_iri, kind, source, author_iri, content_html, fetched_at) VALUES (?, 'https://remote.example/a/1', '', 'ancestor', 'fetched', 'https://remote.example/users/carol', '<p>a</p>', 3.0)", (OBJECT,))
            except sqlite3.IntegrityError:
                pass
            else:
                raise AssertionError("v13 schema must reject kind='ancestor'")
            conn.commit()
        finally:
            conn.close()

    with monkeypatch.context() as m:
        m.setattr(client_db, "CLIENT_SCHEMA_VERSION", 14)
        m.setattr(client_db, "_migrate_v15", lambda conn: None)
        for _ in range(2):
            conn = client_db.connect_client_db(path)
            try:
                assert client_db.stored_client_version(conn) == 14 == client_db.CLIENT_SCHEMA_VERSION
                opinions_sql = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='federation_opinions'").fetchone()[0]
                assert "'ancestor'" in opinions_sql
                assert conn.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_federation_opinions_parent'").fetchone() is not None
                assert conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='federation_timeline_items'").fetchone()[0] == timeline_sql_before
                assert conn.execute("SELECT COUNT(*) FROM federation_timeline_items").fetchone()[0] == 1
                assert [(o.opinion_iri, o.kind) for o in opinions_store.opinions_of(conn, OBJECT)] == [(CAROL, "reply"), (DAN_QUOTE, "quote")]
            finally:
                conn.close()

    conn = client_db.connect_client_db(path)
    try:
        conn.execute("INSERT INTO federation_opinions (object_iri, opinion_iri, parent_iri, kind, source, author_iri, content_html, fetched_at) VALUES (?, 'https://remote.example/a/1', '', 'ancestor', 'fetched', 'https://remote.example/users/carol', '<p>a</p>', 3.0)", (OBJECT,))
        assert [o.opinion_iri for o in opinions_store.ancestors_of(conn, OBJECT)] == ["https://remote.example/a/1"]
    finally:
        conn.close()


def test_own_post_resolves_document_rendition_active_note_and_skips_deleted_note(internal):  # noqa: F811
    from claire.store import document_renditions as renditions_store
    from claire.store import federation as federation_store
    from tests.test_federation_routes import ALICE_THEME_ID

    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        renditions_store.record_primary(conn, "doc-published", ALICE_THEME_ID, lineage={}, now=NOW - 100)
        renditions_store.store_additional(conn, "doc-published", ALICE_THEME_ID, template="concise", detail="= 간결\n\nShort", lineage={}, now=NOW - 90)
        conn.commit()
        rendition = federation_store.rendition_objects_of(conn, OBJECT_ID)[0]
        doc = need(federation_store.get_object(conn, OBJECT_ID))
    finally:
        conn.close()

    note_id = 7301
    deleted_note_id = 7302
    client = _client(internal)
    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        client.execute("INSERT INTO federation_notes (public_id, account_id, content_text, content_html, published_at, updated_at) VALUES (?, ?, 'hello', '<p>hello</p>', ?, ?)", (note_id, internal.alice, NOW - 50, NOW - 50))
        client.execute("INSERT INTO federation_notes (public_id, account_id, content_text, content_html, published_at, updated_at, deleted_at) VALUES (?, ?, '', '', ?, ?, ?)", (deleted_note_id, internal.alice, NOW - 60, NOW - 10, NOW - 10))
        client.commit()
        assert opinions_mod.own_post(conn, client, OBJECT_ID) == ("document", internal.alice, doc.published_at)
        assert opinions_mod.own_post(conn, client, rendition.public_id) == ("rendition", internal.alice, rendition.created_at)
        assert opinions_mod.own_post(conn, client, note_id) == ("note", internal.alice, NOW - 50)
        assert opinions_mod.own_post(conn, client, deleted_note_id) is None
        assert opinions_mod.own_post(conn, client, 999999) is None
    finally:
        conn.close()
        client.close()


def test_contract_128_ancestors_excluded_from_opinions_counts_tab_replies_and_cap(internal, monkeypatch):  # noqa: F811
    from claire.api import federation_opinion_routes
    from claire.federation import known_servers

    note_id = 7401
    note_iri = f"{ORIGIN}/ap/objects/{note_id}"
    anc_root = "https://remote.example/users/carol/notes/1"
    anc_parent = "https://claire-peer.example/users/dan/notes/2"
    reply_claire = "https://claire-peer.example/users/dan/notes/20"
    reply_remote = "https://remote.example/users/carol/notes/21"
    reply_under_anc = "https://remote.example/users/carol/notes/22"
    quote_note = "https://remote.example/users/dan/notes/23"

    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        known_servers.note_contact(conn, "claire-peer.example", source="admin", added_by=1, now=NOW)
        known_servers.record_read(conn, "claire-peer.example", server_actor_iri="https://claire-peer.example/ap/actors/server", software_name="claire-bible", software_version="1.0", shared_kb_count=1, user_count=None, now=NOW)
        conn.commit()
    finally:
        conn.close()

    client = _client(internal)
    try:
        client.execute("INSERT INTO federation_notes (public_id, account_id, in_reply_to_iri, content_text, content_html, published_at, updated_at) VALUES (?, ?, ?, 'reply note', '<p>reply note</p>', ?, ?)", (note_id, internal.alice, anc_parent, NOW - 3600, NOW - 3600))
        client.execute("INSERT INTO federation_timeline_items (account_id, object_iri, object_type, author_iri, author_json, content_html, in_reply_to_iri, received_at) VALUES (?, ?, 'Note', 'https://claire-peer.example/users/dan', '{}', '', ?, ?)", (internal.alice, reply_claire, note_iri, NOW - 100))
        client.execute("INSERT INTO federation_quote_authorizations (account_id, object_public_id, quoting_object_iri, quoting_actor_iri, request_iri, state, created_at, updated_at) VALUES (?, ?, ?, 'https://remote.example/users/dan', 'https://remote.example/requests/7401', 'approved', ?, ?)", (internal.alice, note_id, quote_note, NOW - 90, NOW - 90))
        assert opinions_store.request_fetch(client, note_iri, own=True, object_published=NOW - 3600, now=NOW - 10) is not None
        client.commit()
    finally:
        client.close()

    tasks_res = internal.get("/opinion-tasks?limit=2").json()
    task = next(item for item in tasks_res["tasks"] if item["object_iri"] == note_iri)
    federation_opinion_routes.OpinionTasksResponse.model_validate(tasks_res)
    assert task["ancestor_start"] == anc_parent
    assert task["start"] == [reply_claire]
    assert task["quotes"] == [quote_note]

    # Sealed validation rejects missing or invalid role on OpinionObject.
    bad_obj = {**post(reply_claire, in_reply_to=note_iri)}
    assert internal.call({"method": "POST", "path": "/internal/federation/v1/opinion-objects", "body": {"task_id": task["id"], "objects": [bad_obj], "gone": [], "done": False}}).status_code == 400
    assert internal.call({"method": "POST", "path": "/internal/federation/v1/opinion-objects", "body": {"task_id": task["id"], "objects": [{**bad_obj, "role": "other"}], "gone": [], "done": False}}).status_code == 400

    payload = {
        "task_id": task["id"],
        "objects": [
            post(anc_root, in_reply_to=None, published=NOW - 500, role="ancestor"),
            post(anc_parent, in_reply_to=anc_root, published=NOW - 400, role="ancestor"),
            post(reply_claire, in_reply_to=note_iri, published=NOW - 100, role="opinion"),
            post(reply_under_anc, in_reply_to=anc_parent, published=NOW - 80, role="opinion"),
            post(quote_note, in_reply_to=None, published=NOW - 70, role="opinion"),
        ],
        "gone": [],
        "done": True,
    }
    res = internal.call({"method": "POST", "path": "/internal/federation/v1/opinion-objects", "body": payload})
    assert res.status_code == 200 and res.json() == {"decision": "accepted", "stored": 4}

    client = _client(internal)
    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        # Ancestors are returned by ancestors_of and excluded from opinions_of, count_visible_opinions, and opinions_view.
        ancs = opinions_store.ancestors_of(client, note_iri)
        assert [(a.opinion_iri, a.parent_iri, a.kind) for a in ancs] == [(anc_root, "", "ancestor"), (anc_parent, anc_root, "ancestor")]
        ops = opinions_store.opinions_of(client, note_iri, include_hidden=True)
        assert [(o.opinion_iri, o.kind) for o in ops] == [(reply_claire, "reply"), (quote_note, "quote")]
        assert opinions_store.count_visible_opinions(client, [note_id], origin=ORIGIN, hides_author=None) == {note_id: 2}
        assert opinions_store.count_visible_opinions(client, [note_id], hides_author=None) == {note_id: 2}

        # Add a local reply to the note and verify origin_kind in opinions_view.
        local_reply_id = 7402
        client.execute("INSERT INTO federation_notes (public_id, account_id, in_reply_to_iri, content_text, content_html, published_at, updated_at) VALUES (?, ?, ?, 'local', '<p>local</p>', ?, ?)", (local_reply_id, internal.alice, note_iri, NOW - 50, NOW - 50))
        client.commit()
        view = opinions_mod.opinions_view(conn, client, object_iri=note_iri, object_public_id=note_id, origin=ORIGIN, actor_ids={internal.alice}, now=NOW, reader_account_id=None)
        assert [(item["iri"], item["origin_kind"]) for item in view["opinions"]] == [(reply_claire, "claire"), (quote_note, "remote"), (f"{ORIGIN}/ap/objects/{local_reply_id}", "local")]
        assert view["counts"]["replies"] == 2 and view["counts"]["quotes"] == 1

        # Ancestors do not count toward MAX_OPINIONS and still store even when opinions reach the cap.
        monkeypatch.setattr(opinions_store, "MAX_OPINIONS", 2)
        assert opinions_store.store_objects(client, note_iri, [post(reply_remote, in_reply_to=note_iri, role="opinion")], quoting=set(), delivered=set(), now=NOW) == 0
        assert opinions_store.store_objects(client, note_iri, [post("https://remote.example/users/carol/notes/99", in_reply_to=None, role="ancestor")], quoting=set(), delivered=set(), now=NOW) == 1
        assert len(opinions_store.ancestors_of(client, note_iri)) == 3
    finally:
        conn.close()
        client.close()

    # The ActivityPub replies collection excludes ancestors.
    replies_doc = internal.get(f"/objects/{note_id}/collections/replies").json()
    assert replies_doc["items"] == [f"{ORIGIN}/ap/objects/{local_reply_id}", reply_claire]


def test_note_purge_daily_refresh_hide_and_delete(internal):  # noqa: F811
    from types import SimpleNamespace
    from starlette.testclient import TestClient
    from claire.api.server import create_app
    from claire.federation import opinion_scheduler
    from claire.store import accounts as accounts_store

    active_note_id = 7601
    deleted_note_id = 7602
    standalone_note_id = 7603
    active_iri = f"{ORIGIN}/ap/objects/{active_note_id}"
    deleted_iri = f"{ORIGIN}/ap/objects/{deleted_note_id}"
    standalone_iri = f"{ORIGIN}/ap/objects/{standalone_note_id}"

    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        alice_session = accounts_store.create_account_session(conn, account_id=internal.alice, scope="owner")
        bob_session = accounts_store.create_account_session(conn, account_id=internal.bob, scope="owner")
        admin_session = accounts_store.create_account_session(conn, account_id=1, scope="owner")
        conn.commit()
    finally:
        conn.close()

    client = _client(internal)
    try:
        client.execute("INSERT INTO federation_notes (public_id, account_id, in_reply_to_iri, content_text, content_html, published_at, updated_at) VALUES (?, ?, ?, 'active reply note', '<p>active</p>', ?, ?)", (active_note_id, internal.alice, CAROL, NOW - 3600, NOW - 3600))
        client.execute("INSERT INTO federation_notes (public_id, account_id, content_text, content_html, published_at, updated_at, deleted_at) VALUES (?, ?, '', '', ?, ?, ?)", (deleted_note_id, internal.alice, NOW - 3600, NOW - 100, NOW - 100))
        client.execute("INSERT INTO federation_notes (public_id, account_id, in_reply_to_iri, content_text, content_html, published_at, updated_at) VALUES (?, ?, NULL, 'standalone', '<p>standalone</p>', ?, ?)", (standalone_note_id, internal.alice, NOW - 3600, NOW - 3600))
        opinions_store.store_objects(client, active_iri, [post(CAROL, in_reply_to=None, role="ancestor"), post(ERIN, in_reply_to=active_iri, role="opinion")], quoting=set(), delivered=set(), now=NOW - 100)
        opinions_store.store_objects(client, deleted_iri, [post(ERIN, in_reply_to=deleted_iri, role="opinion")], quoting=set(), delivered=set(), now=NOW - 100)
        client.execute("INSERT INTO federation_timeline_items (account_id, object_iri, object_type, author_iri, author_json, content_html, in_reply_to_iri, received_at) VALUES (?, ?, 'Note', 'https://other.example/users/erin', '{}', '', ?, ?)", (internal.alice, ERIN, active_iri, NOW - 50))
        client.execute("INSERT INTO federation_object_reactions (object_public_id, kind, actor_iri, activity_iri, account_id, received_at) VALUES (?, 'like', 'https://remote.example/users/dan', 'https://remote.example/likes/7602', ?, ?)", (deleted_note_id, internal.alice, NOW - 50))
        assert opinions_store.request_fetch(client, standalone_iri, own=True, object_published=NOW - 3600, now=NOW - 10) is not None
        assert opinions_store.request_fetch(client, deleted_iri, own=True, object_published=NOW - 3600, now=NOW - 10) is not None
        client.commit()
    finally:
        client.close()

    # Non-reply own note and deleted own note give ancestor_start = None; published document gives ancestor_start = None.
    tasks = internal.get("/opinion-tasks?limit=10").json()["tasks"]
    assert next(t for t in tasks if t["object_iri"] == standalone_iri)["ancestor_start"] is None

    # Purge keeps active note opinions/ancestors and removes deleted note opinions/fetch; daily refresh schedules active note only.
    assert opinion_scheduler.run_once(internal.settings, now=NOW) == {"removed": 1, "refreshed": 1}
    client = _client(internal)
    try:
        assert [o.opinion_iri for o in opinions_store.opinions_of(client, active_iri)] == [ERIN]
        assert [a.opinion_iri for a in opinions_store.ancestors_of(client, active_iri)] == [CAROL]
        assert opinions_store.opinions_of(client, deleted_iri) == []
        assert opinions_store.get_fetch(client, deleted_iri) is None
        assert need(opinions_store.get_fetch(client, active_iri)).own is True
    finally:
        client.close()

    with TestClient(create_app(settings=internal.settings, service=SimpleNamespace(provider=SimpleNamespace(name="stub"))), base_url=ORIGIN, follow_redirects=False) as http:
        alice_h = {"Cookie": f"__Host-claire_session={alice_session}", "Origin": ORIGIN}
        bob_h = {"Cookie": f"__Host-claire_session={bob_session}", "Origin": ORIGIN}
        admin_h = {"Cookie": f"__Host-claire_session={admin_session}", "Origin": ORIGIN}

        # Note author and server admin can hide/unhide a reply on an own note; another account cannot; ancestors cannot be hidden.
        assert http.post("/api/federation/opinions/hide", json={"object": active_iri, "opinion": ERIN, "hidden": True}, headers=bob_h).status_code == 404
        assert http.post("/api/federation/opinions/hide", json={"object": active_iri, "opinion": CAROL, "hidden": True}, headers=alice_h).status_code == 404
        assert http.post("/api/federation/opinions/hide", json={"object": active_iri, "opinion": ERIN, "hidden": True}, headers=alice_h).json() == {"hidden": True}
        assert http.post("/api/federation/opinions/hide", json={"object": active_iri, "opinion": ERIN, "hidden": False}, headers=admin_h).json() == {"hidden": False}

        # Deleting the own note deletes its opinions, ancestors, and fetch in the same transaction.
        del_res = http.delete(f"/api/federation/notes/{active_note_id}", headers=alice_h)
        assert del_res.status_code == 200 and del_res.json()["deleted"] is True

    client = _client(internal)
    try:
        assert opinions_store.opinions_of(client, active_iri, include_hidden=True) == []
        assert opinions_store.ancestors_of(client, active_iri) == []
        assert opinions_store.get_fetch(client, active_iri) is None
    finally:
        client.close()


def test_delivered_reply_and_quote_immediately_store_update_and_clear_on_unpublish(internal):
    """Delivered public replies/quotes to own posts or thread replies write ``federation_opinions`` at once, ``Update`` updates them, and non-public ``Update`` removes them (RD11)."""
    note_id = 7701
    note_iri = f"{ORIGIN}/ap/objects/{note_id}"
    direct_reply = "https://remote.example/users/stranger/notes/901"
    nested_reply = "https://remote.example/users/stranger2/notes/902"
    direct_quote = "https://remote.example/users/stranger2/notes/903"

    client = _client(internal)
    try:
        client.execute("INSERT INTO federation_notes (public_id, account_id, content_text, content_html, published_at, updated_at) VALUES (?, ?, 'My note', '<p>My note</p>', ?, ?)", (note_id, internal.alice, NOW - 10, NOW - 10))
        client.commit()
    finally:
        client.close()

    def _tl(type_: str, actor_iri: str, obj_iri: str, *, public: bool | None = True, in_reply_to: str | None = None, quote: str | None = None, content: str = "<p>Hi</p>", published_at: float = NOW, updated_at: float | None = None):
        return {
            "method": "POST",
            "path": "/internal/federation/v1/timeline-events",
            "body": {
                "event_id": f"{actor_iri}#act/{type_}/{obj_iri.rsplit('/', 1)[-1]}",
                "type": type_,
                "recipient_public_id": None,
                "actor": {"iri": actor_iri, "inbox": f"{actor_iri}/inbox", "shared_inbox": None},
                "announced_by": None,
                "object_iri": obj_iri,
                "public": public,
                "object": None if public is not True else {
                    "object_iri": obj_iri,
                    "url": obj_iri,
                    "type": "Note",
                    "author": {"iri": actor_iri, "name": "Stranger", "handle": "@s@remote.example"},
                    "name": None,
                    "summary": None,
                    "sensitive": False,
                    "content_html": content,
                    "language": "en",
                    "attachments": [],
                    "context": None,
                    "in_reply_to": in_reply_to,
                    "quote": quote,
                    "quote_authorized": None,
                    "published_at": published_at,
                    "updated_at": updated_at,
                },
                "parents": [],
                "actor_type": "Person",
                "mentioned": [],
                "in_reply_to": in_reply_to,
                "verified_by": "http-signature",
            },
        }

    # Direct reply from non-followed stranger enters federation_opinions immediately as source='delivered'.
    assert internal.call(_tl("Create", "https://remote.example/users/stranger", direct_reply, in_reply_to=note_iri, content="<p>First</p>", published_at=NOW + 1)).json()["decision"] == "accepted"
    # Nested reply from unfollowed actor (no @mention, does not follow) to direct_reply also enters federation_opinions immediately.
    nested_res = internal.call(_tl("Create", "https://remote.example/users/stranger2", nested_reply, in_reply_to=direct_reply, content="<p>Nested</p>", published_at=NOW + 2)).json()
    assert nested_res == {"decision": "accepted", "reason": None, "items": 1, "notices": [], "forward_actor_public_ids": ["116412345678901234"]}
    # Quote from unfollowed actor also enters federation_opinions immediately.
    assert internal.call(_tl("Create", "https://remote.example/users/stranger2", direct_quote, quote=OBJECT, content="<p>Quoting</p>", published_at=NOW + 3)).json()["decision"] == "accepted"

    client = _client(internal)
    try:
        note_ops = opinions_store.opinions_of(client, note_iri)
        assert [(o.opinion_iri, o.parent_iri, o.kind, o.source) for o in note_ops] == [
            (direct_reply, note_iri, "reply", "delivered"),
            (nested_reply, direct_reply, "reply", "delivered"),
        ]
        doc_ops = opinions_store.opinions_of(client, OBJECT)
        assert any(o.opinion_iri == direct_quote and o.kind == "quote" and o.source == "delivered" for o in doc_ops)
    finally:
        client.close()

    # Public Update updates stored opinion content; non-public Update removes it (RD11).
    assert internal.call(_tl("Update", "https://remote.example/users/stranger2", nested_reply, in_reply_to=direct_reply, content="<p>Nested edited</p>", updated_at=NOW + 5)).json()["decision"] == "accepted"
    client = _client(internal)
    try:
        edited = next(o for o in opinions_store.opinions_of(client, note_iri) if o.opinion_iri == nested_reply)
        assert edited.content_html == "<p>Nested edited</p>"
    finally:
        client.close()

    unpub = internal.call(_tl("Update", "https://remote.example/users/stranger2", nested_reply, public=False)).json()
    assert (unpub["decision"], unpub["reason"], unpub["items"]) == ("ignored", "not_public", 1)
    client = _client(internal)
    try:
        assert [o.opinion_iri for o in opinions_store.opinions_of(client, note_iri)] == [direct_reply]
    finally:
        client.close()
