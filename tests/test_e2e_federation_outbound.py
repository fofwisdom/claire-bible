"""End-to-end test of the outbound interactions on the Claire side (FEDERATION_REMOTE_READING_DESIGN.md Sections 5.2 to 5.4, unit FP4-9).

A real app in network mode and the signed internal API of the same files: the owner writes a reply, a new note, an edit, a favourite, a boost, and a delete; the sidecar takes the tasks, reads the note, and reports the resolved mentions. The sidecar side of the same contract (the ``Create`` with ``inReplyTo`` and a ``Mention`` at a local test inbox, and the 410 of a deleted note) is in ``sidecar/fedify/tests/notes_test.ts``.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from claire.api import server
from claire.store import accounts as accounts_store
from claire.store import client_db
from tests.test_e2e_federation_following import _client_rows, _Sidecar
from tests.test_e2e_federation_timeline import CAROL, GROUP, STRANGER, _actor, _event, _object
from tests.test_federation_console import ALPHA_PUBLIC_ID, PUBLIC_URL, _Client, _db, _isolate, _prepare, _session  # noqa: F401  (_isolate is an autouse fixture)

ALPHA_ACTOR = f"{PUBLIC_URL}/ap/actors/{ALPHA_PUBLIC_ID}"
NOTES = "/api/federation/notes"
TIMELINE = "/api/federation/timeline"
PARENT = f"{CAROL}/notes/1"
GROUP_POST = "https://forum.example/users/erin/notes/7"


@pytest.fixture
def env(tmp_path):
    settings, alpha, beta = _prepare(tmp_path)
    _db(settings, lambda conn: conn.execute("UPDATE accounts SET profile_public=1 WHERE id IN (?, ?)", (alpha, beta)))
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    with TestClient(app, base_url=PUBLIC_URL) as tc:
        client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file))
        try:
            # Alpha follows carol (with the handle as the request) and a group.
            client.execute("INSERT INTO federation_following (account_id, request, actor_iri, actor_type, state, created_at, updated_at) VALUES (?, '@carol@remote.example', ?, 'Person', 'accepted', 1, 1)", (alpha, CAROL))
            client.execute("INSERT INTO federation_following (account_id, request, actor_iri, actor_type, state, created_at, updated_at) VALUES (?, ?, ?, 'Group', 'accepted', 1, 1)", (alpha, GROUP, GROUP))
            client.commit()
        finally:
            client.close()
        env = SimpleNamespace(client=_Client(tc), sidecar=_Sidecar(settings), settings=settings, alpha=alpha, beta=beta, admin=_session(settings, 1), alpha_session=_session(settings, alpha), beta_session=_session(settings, beta))
        # A post of carol and a post that the group announced are in the timeline of alpha.
        assert env.sidecar.call("POST", "/timeline-events", _event("Create", CAROL, _object(PARENT, CAROL, published_at=1700000000.0))).json()["items"] == 1
        assert env.sidecar.call("POST", "/timeline-events", _event("Announce", GROUP, _object(GROUP_POST, "https://forum.example/users/erin"))).json()["items"] == 1
        yield env


def _item_id(env, object_iri: str) -> str:
    [(item_id,)] = _client_rows(env.settings, "SELECT id FROM federation_timeline_items WHERE account_id=? AND object_iri=?", (env.alpha, object_iri))
    return str(item_id)


def _tasks(env) -> list[dict]:
    response = env.sidecar.call("GET", "/interaction-tasks?limit=20")
    assert response.status_code == 200, response.text
    return response.json()["tasks"]


def _ack(env, task: dict, *, result: str = "handed_off", error_code: str | None = None, mentions: list[dict] | None = None) -> dict:
    response = env.sidecar.call("POST", f"/interaction-tasks/{task['id']}/ack", {"result": result, "error_code": error_code, "mentions": mentions or []})
    assert response.status_code == 200, response.text
    return response.json()


def test_e2e_reply_edit_and_delete_of_a_note(env):
    c, sc = env.client, env.sidecar
    parent_item = _item_id(env, PARENT)
    # The owner writes a reply with a script, a hashtag, a link, a content warning, and a mention of an actor that Claire does not know.
    body = {"content": "@carol@remote.example Thank you <script>alert(1)</script> #Claire https://example.org/a\n\ncc @dan@other.example", "in_reply_to": parent_item, "summary": "A reply", "language": "ko"}
    res = c.request("POST", NOTES, session=env.alpha_session, json=body)
    assert res.status_code == 201, res.text
    note = res.json()["note"]
    assert (note["in_reply_to"], note["summary"], note["sensitive"], note["language"], note["tags"], note["edited_at"]) == (PARENT, "A reply", True, "ko", ["Claire"], None)
    assert note["mentions"] == ["@carol@remote.example", "@dan@other.example"]
    object_iri = note["url"]
    assert object_iri == f"{PUBLIC_URL}/ap/objects/{note['id']}"

    # Completion criterion (Claire side): the sidecar gets the note with the reply target and the mention of the author of the parent. The task gives the author of the parent as a recipient (owner decision 2026-12-02).
    [task] = _tasks(env)
    assert (task["kind"], task["ref_id"], task["actor_public_id"], task["recipients"]) == ("note", note["id"], str(ALPHA_PUBLIC_ID), [CAROL])
    record = sc.call("GET", f"/notes/{note['id']}").json()
    assert (record["type"], record["in_reply_to"], record["summary"], record["sensitive"], record["language"], record["audience"]) == ("Note", PARENT, "A reply", True, "ko", None)
    assert record["mentions"] == [{"handle": "@carol@remote.example", "iri": CAROL}, {"handle": "@dan@other.example", "iri": None}]
    assert record["tags"] == [{"name": "#Claire", "href": f"{PUBLIC_URL}/tags/claire"}]
    # RS10: the HTML comes from plain text. The script is text, the known mention and the address are links, and the unknown mention is text.
    assert "<script>" not in record["content"] and "&lt;script&gt;" in record["content"]
    assert f'<a href="{CAROL}" class="u-url mention"' in record["content"] and '<a href="https://example.org/a" rel="nofollow noopener noreferrer" target="_blank">https://example.org/a</a>' in record["content"]
    assert 'class="mention hashtag" rel="tag nofollow noopener noreferrer"' in record["content"]
    assert '<span class="h-card">@dan@other.example</span>' in record["content"]
    # The sidecar resolved the second mention: Claire stores the actor and makes the link.
    assert _ack(env, task, mentions=[{"handle": "@dan@other.example", "iri": "https://other.example/users/dan"}])["status"] == "handed_off"
    record = sc.call("GET", f"/notes/{note['id']}").json()
    assert record["mentions"][1] == {"handle": "@dan@other.example", "iri": "https://other.example/users/dan"}
    assert '<a href="https://other.example/users/dan" class="u-url mention"' in record["content"]
    assert _tasks(env) == []

    # Section 5.4 rule 9: the own note is an item of the thread of the parent, with the note and its counters.
    thread = c.request("GET", f"{TIMELINE}/{parent_item}", session=env.alpha_session).json()["thread"]
    assert [entry["object_iri"] for entry in thread] == [PARENT, object_iri]
    own = thread[1]
    assert (own["unread"], own["in_timeline"], own["author"]["iri"], own["note"]["id"], own["note"]["content"], own["note"]["likes"]) == (False, True, ALPHA_ACTOR, note["id"], note["content"], 0)
    assert thread[0]["note"] is None and thread[0]["favourited"] is False

    # A remote actor likes the note and answers it: the counter and a mention item (Section 6.6).
    like = {"event_id": f"{STRANGER}#likes/1", "type": "Like", "object_type": None, "recipient_public_id": None, "actor": _actor(STRANGER), "object_iri": object_iri, "target_iri": None, "object_iris": [], "report_content": None, "verified_by": "http-signature"}
    assert sc.call("POST", "/inbox-events", like).json()["decision"] == "accepted"
    answer = f"{STRANGER}/notes/5"
    assert sc.call("POST", "/timeline-events", _event("Create", STRANGER, _object(answer, STRANGER, in_reply_to=object_iri))).json()["items"] == 1
    assert _client_rows(env.settings, "SELECT mention FROM federation_timeline_items WHERE account_id=? AND object_iri=?", (env.alpha, answer)) == [(1,)]
    assert c.request("GET", f"{TIMELINE}/{own['id']}", session=env.alpha_session).json()["item"]["note"]["likes"] == 1

    # Edit (rule 12): the text, the content warning, and the language change; the task is update_note. The new text has no handle: the note has no mention (owner decision 2026-12-02), and the author of the parent still gets the Update.
    res = c.request("PATCH", f"{NOTES}/{note['id']}", session=env.alpha_session, json={"content": "A new text #Other", "summary": None, "language": "en"})
    assert res.status_code == 200, res.text
    edited = res.json()["note"]
    assert (edited["content"], edited["summary"], edited["sensitive"], edited["language"], edited["tags"], edited["likes"]) == ("A new text #Other", None, False, "en", ["Other"], 1)
    assert edited["edited_at"] is not None and edited["mentions"] == []
    [task] = _tasks(env)
    assert (task["kind"], task["ref_id"], task["recipients"]) == ("update_note", note["id"], [CAROL])
    assert sc.call("GET", f"/notes/{note['id']}").json()["mentions"] == []
    assert sc.call("GET", f"/notes/{note['id']}").json()["edited_at"] == edited["edited_at"]
    _ack(env, task)
    # A note of another account, and a field outside the model, are refused.
    assert c.request("PATCH", f"{NOTES}/{note['id']}", session=env.beta_session, json={"content": "x"}).json() == {"error": "note_not_found"}
    assert c.request("PATCH", f"{NOTES}/{note['id']}", session=env.alpha_session, json={"in_reply_to": "1"}).status_code == 400

    # The outbox collection has the note (RT7: one number space with the published documents).
    outbox = sc.call("GET", f"/actors/{ALPHA_PUBLIC_ID}/outbox?limit=5").json()
    assert (outbox["total"], [item["id"] for item in outbox["items"]]) == (1, [note["id"]])

    # Delete (rule 7). Completion criterion (Claire side): the note is gone (410), the item goes, and the task has the mentioned actors.
    assert c.request("DELETE", f"{NOTES}/{note['id']}", session=env.beta_session).json() == {"error": "note_not_found"}
    assert c.request("DELETE", f"{NOTES}/{note['id']}", session=env.alpha_session).json() == {"deleted": True, "id": note["id"]}
    gone = sc.call("GET", f"/notes/{note['id']}")
    assert gone.status_code == 410 and gone.json()["error"] == "gone"
    assert _client_rows(env.settings, "SELECT content_text, content_html, summary FROM federation_notes WHERE public_id=?", (int(note["id"]),)) == [("", "", None)]
    assert _client_rows(env.settings, "SELECT 1 FROM federation_timeline_items WHERE object_iri=?", (object_iri,)) == []
    [task] = _tasks(env)
    assert (task["kind"], task["ref_id"], task["recipients"]) == ("delete_note", note["id"], [CAROL])
    _ack(env, task)
    assert sc.call("GET", f"/actors/{ALPHA_PUBLIC_ID}/outbox?limit=5").json()["total"] == 0
    assert c.request("DELETE", f"{NOTES}/{note['id']}", session=env.alpha_session).status_code == 404
    # A new reaction to a deleted note is not counted.
    assert sc.call("POST", "/inbox-events", {**like, "event_id": f"{STRANGER}#likes/2", "actor": _actor(CAROL)}).json()["reason"] == "no_object"


def test_e2e_new_note_group_reply_and_refusals(env):
    c, sc = env.client, env.sidecar
    # A new note is not a reply. Without a language in the request, mechanical detection infers the language from the text (returning None for short/indeterminate text).
    res = c.request("POST", NOTES, session=env.alpha_session, json={"content": "Hello world, this is a public note"})
    assert res.status_code == 201, res.text
    note = res.json()["note"]
    assert (note["in_reply_to"], note["summary"], note["sensitive"], note["mentions"]) == (None, None, False, [])
    assert sc.call("GET", f"/notes/{note['id']}").json()["language"] == note["language"] and note["language"] == "en"
    # A reply to a thread of a group also goes to the group (FEP-1b12): the audience is the group that announced the parent.
    res = c.request("POST", NOTES, session=env.alpha_session, json={"content": "To the forum", "in_reply_to": _item_id(env, GROUP_POST)})
    assert res.status_code == 201, res.text
    record = sc.call("GET", f"/notes/{res.json()['note']['id']}").json()
    assert (record["audience"], record["in_reply_to"]) == (GROUP, GROUP_POST)
    # Owner decision 2026-12-02: the text does not have the handle of the author of the parent, so the note has no mention. The task still gives the author as a recipient: the reply goes to its inbox without a Mention tag.
    assert record["mentions"] == []
    pending = _tasks(env)
    assert [t["recipients"] for t in pending if t["ref_id"] == res.json()["note"]["id"]] == [["https://forum.example/users/erin"]]
    for t in pending:
        _ack(env, t)
    # With the handle (the first chip of the compose dialog), the author is a mention with the IRI of the item.
    res = c.request("POST", NOTES, session=env.alpha_session, json={"content": "@erin@forum.example\n\nTo the forum", "in_reply_to": _item_id(env, GROUP_POST)})
    assert res.status_code == 201, res.text
    assert sc.call("GET", f"/notes/{res.json()['note']['id']}").json()["mentions"] == [{"handle": "@erin@forum.example", "iri": "https://forum.example/users/erin"}]

    # Refusals: the length limit of the admin, an empty text, a language that is not a tag, an item of another account, and a mention on a blocked domain.
    c.request("PUT", "/api/admin/federation/reading", session=env.admin, json={"note_max_chars": 500})
    assert c.request("POST", NOTES, session=env.alpha_session, json={"content": "x" * 501}).json() == {"error": "content_too_long", "limit": 500}
    assert c.request("POST", NOTES, session=env.alpha_session, json={"content": "  \n "}).json() == {"error": "empty_content"}
    assert c.request("POST", NOTES, session=env.alpha_session, json={"content": "x", "language": "not a tag"}).json() == {"error": "invalid_language"}
    assert c.request("POST", NOTES, session=env.beta_session, json={"content": "x", "in_reply_to": _item_id(env, PARENT)}).json() == {"error": "item_not_found"}
    c.request("PUT", "/api/admin/federation/servers/blocked.example/moderation", session=env.admin, json={"severity": "suspend", "reject_media": False, "reject_reports": False, "obfuscate": False, "note": "", "public_comment": ""})
    assert c.request("POST", NOTES, session=env.alpha_session, json={"content": "hi @eve@blocked.example"}).json() == {"error": "blocked_domain"}
    # Decisions GD5 and GD7: a private profile follows Mastodon and Fedify defaults. Notes and interaction tasks keep working, while suspending the account stops the actor.
    for t in _tasks(env):
        _ack(env, t)
    _db(env.settings, lambda conn: conn.execute("UPDATE accounts SET profile_public=0 WHERE id=?", (env.alpha,)))
    private_note = c.request("POST", NOTES, session=env.alpha_session, json={"content": "private profile note"})
    assert private_note.status_code == 201
    private_note_id = private_note.json()["note"]["id"]
    assert c.request("PATCH", f"{NOTES}/{private_note_id}", session=env.alpha_session, json={"content": "private profile note edited"}).status_code == 200
    assert sc.call("GET", f"/notes/{private_note_id}").status_code == 200
    assert [t["kind"] for t in _tasks(env)] == ["note", "update_note"]
    for t in _tasks(env):
        _ack(env, t)
    assert c.request("DELETE", f"{NOTES}/{private_note_id}", session=env.alpha_session).status_code == 200
    assert sc.call("GET", f"/notes/{private_note_id}").status_code == 410
    assert [t["kind"] for t in _tasks(env)] == ["delete_note"]
    for t in _tasks(env):
        _ack(env, t)
    # When the account stops being an actor (no USERNAME or suspended), note GET returns 404, tasks wait, and delete returns 410.
    _db(env.settings, lambda conn: conn.execute("UPDATE accounts SET status='suspended' WHERE id=?", (env.alpha,)))
    assert sc.call("GET", f"/notes/{note['id']}").status_code == 404
    _db(env.settings, lambda conn: conn.execute("UPDATE accounts SET status='active', profile_public=1 WHERE id=?", (env.alpha,)))
    assert c.request("DELETE", f"{NOTES}/{note['id']}", session=env.alpha_session).status_code == 200
    assert sc.call("GET", f"/notes/{note['id']}").status_code == 410
    for t in _tasks(env):
        _ack(env, t)


def test_e2e_new_note_without_a_language_detects_mechanically_without_preferred_fallback(env):
    c, sc = env.client, env.sidecar
    _db(env.settings, lambda conn: accounts_store.AccountStore(conn).update_preferred_languages(env.alpha, ["ko", "en"]))

    def _post(body: dict) -> dict:
        res = c.request("POST", NOTES, session=env.alpha_session, json=body)
        assert res.status_code == 201, res.text
        return res.json()["note"]

    # Deterministic mechanical detection ignores author preferred languages; handles and URLs are stripped.
    assert _post({"content": "A note about the weather"})["language"] == "en"
    korean = _post({"content": "@carol@remote.example\n\n오늘 날씨가 좋습니다 https://example.org/weather-report-of-today"})
    assert korean["language"] == "ko"
    # Japanese kana detects mechanically as "ja" even though author preferred_languages is ["ko", "en"].
    kana = _post({"content": "きょうはいいてんきです"})
    assert kana["language"] == "ja"
    assert sc.call("GET", f"/notes/{kana['id']}").json()["language"] == "ja"
    [(item_language,)] = _client_rows(env.settings, "SELECT language FROM federation_timeline_items WHERE account_id=? AND object_iri=?", (env.alpha, kana["url"]))
    assert item_language == "ja"
    # An explicit language in the request is used as it is.
    assert _post({"content": "きょうはいいてんきです", "language": "ja"})["language"] == "ja"
    assert _post({"content": "A note about the weather", "language": "ko"})["language"] == "ko"
    # A text without letters stays None (never falls back to author preferred languages).
    no_letters = _post({"content": "2026 !!"})
    assert no_letters["language"] is None
    assert sc.call("GET", f"/notes/{no_letters['id']}").json()["language"] is None
    # Explicit null or empty string clears the language on PATCH.
    res = c.request("PATCH", f"{NOTES}/{korean['id']}", session=env.alpha_session, json={"language": None})
    assert res.status_code == 200, res.text
    assert res.json()["note"]["language"] is None
    res = c.request("PATCH", f"{NOTES}/{kana['id']}", session=env.alpha_session, json={"language": ""})
    assert res.status_code == 200, res.text
    assert res.json()["note"]["language"] is None
    # PATCH omitting language re-detects when content changed, and preserves current language when content is unchanged.
    res = c.request("PATCH", f"{NOTES}/{no_letters['id']}", session=env.alpha_session, json={"content": "A new English text about the weather"})
    assert res.status_code == 200, res.text
    assert res.json()["note"]["language"] == "en"
    res = c.request("PATCH", f"{NOTES}/{korean['id']}", session=env.alpha_session, json={"content": "A new English text about the weather"})
    assert res.status_code == 200, res.text
    assert res.json()["note"]["language"] == "en"
    res = c.request("PATCH", f"{NOTES}/{korean['id']}", session=env.alpha_session, json={"language": "fr"})
    assert res.status_code == 200, res.text
    assert res.json()["note"]["language"] == "fr"
    res = c.request("PATCH", f"{NOTES}/{korean['id']}", session=env.alpha_session, json={"summary": "Updated warning"})
    assert res.status_code == 200, res.text
    assert res.json()["note"]["language"] == "fr"


def test_e2e_favourite_and_boost_with_undo(env):
    c = env.client
    item = _item_id(env, PARENT)
    path = f"{TIMELINE}/{item}"
    # Favourite and boost: the item records the state, and each makes one task with the author as the recipient.
    assert c.request("POST", f"{path}/favourite", session=env.alpha_session).json() == {"item_id": item, "favourited": True, "boosted": False}
    assert c.request("POST", f"{path}/favourite", session=env.alpha_session).json()["favourited"] is True
    assert c.request("POST", f"{path}/boost", session=env.alpha_session).json() == {"item_id": item, "favourited": True, "boosted": True}
    view = c.request("GET", path, session=env.alpha_session).json()["item"]
    assert (view["favourited"], view["boosted"]) == (True, True)
    like, announce = _tasks(env)
    assert (like["kind"], like["object_iri"], like["recipients"], like["ref_id"]) == ("like", PARENT, [CAROL], str(like["id"]))
    assert (announce["kind"], announce["ref_id"]) == ("announce", str(announce["id"]))
    _ack(env, like)
    _ack(env, announce)
    # The Undo has the number of the activity that it undoes (rule 4).
    assert c.request("DELETE", f"{path}/favourite", session=env.alpha_session).json()["favourited"] is False
    assert c.request("DELETE", f"{path}/boost", session=env.alpha_session).json()["boosted"] is False
    assert c.request("DELETE", f"{path}/boost", session=env.alpha_session).json()["boosted"] is False
    undo_like, undo_announce = _tasks(env)
    assert (undo_like["kind"], undo_like["ref_id"], undo_like["object_iri"]) == ("undo_like", str(like["id"]), PARENT)
    assert (undo_announce["kind"], undo_announce["ref_id"]) == ("undo_announce", str(announce["id"]))
    # A second favourite is a new activity.
    c.request("POST", f"{path}/favourite", session=env.alpha_session)
    [again] = [t for t in _tasks(env) if t["kind"] == "like"]
    assert again["ref_id"] == str(again["id"]) != str(like["id"])
    # The sidecar cannot send it: the item shows no favourite.
    assert _ack(env, again, result="rejected", error_code="actor_not_found")["status"] == "rejected"
    assert c.request("GET", path, session=env.alpha_session).json()["item"]["favourited"] is False

    # Refusal: an item of another account. An account with a private profile follows Mastodon and Fedify defaults (decision GD7) and can boost, favourite, and undo.
    assert c.request("POST", f"{path}/favourite", session=env.beta_session).json() == {"error": "item_not_found"}
    own = c.request("POST", NOTES, session=env.alpha_session, json={"content": "mine"}).json()["item_id"]
    # An own note has each interaction: the boost of an own note is a task as for each post.
    assert c.request("POST", f"{TIMELINE}/{own}/boost", session=env.alpha_session).json() == {"item_id": own, "favourited": False, "boosted": True}
    assert c.request("DELETE", f"{TIMELINE}/{own}/boost", session=env.alpha_session).json() == {"item_id": own, "favourited": False, "boosted": False}
    _db(env.settings, lambda conn: conn.execute("UPDATE accounts SET profile_public=0 WHERE id=?", (env.alpha,)))
    assert c.request("POST", f"{path}/boost", session=env.alpha_session).json() == {"item_id": item, "favourited": False, "boosted": True}
    assert c.request("POST", f"{path}/favourite", session=env.alpha_session).json() == {"item_id": item, "favourited": True, "boosted": True}
    boost_task, like_task = [t for t in _tasks(env) if t["kind"] in ("announce", "like")][-2:]
    _ack(env, boost_task)
    _ack(env, like_task)
    assert c.request("DELETE", f"{path}/favourite", session=env.alpha_session).json()["favourited"] is False
    assert [(t["kind"], t["ref_id"]) for t in _tasks(env) if t["kind"] == "undo_like"] == [("undo_like", str(like_task["id"]))]


def test_e2e_article_metadata_and_note_html_rendering(env):
    """End-to-end verification for Contract 1.27 Article languages/tags and clean-room Note HTML rendering."""
    import json
    from claire.store import themes as themes_store

    c, sc = env.client, env.sidecar
    # Note HTML: balanced-paren URL, Unicode/fullwidth hashtag, numeric rejection, and XSS sanitization.
    note_res = c.request(
        "POST",
        NOTES,
        session=env.alpha_session,
        json={"content": "See https://en.wikipedia.org/wiki/ActivityPub_(protocol). ＃OpenSource #지식그래프 #123 <img src=x onerror=alert(1)>"},
    )
    assert note_res.status_code == 201, note_res.text
    note_rec = sc.call("GET", f"/notes/{note_res.json()['note']['id']}").json()
    assert 'href="https://en.wikipedia.org/wiki/ActivityPub_(protocol)" rel="nofollow noopener noreferrer" target="_blank"' in note_rec["content"]
    assert 'rel="tag nofollow noopener noreferrer"' in note_rec["content"]
    assert "<img" not in note_rec["content"] and "&lt;img src=x onerror=alert(1)&gt;" in note_rec["content"]
    assert note_rec["tags"] == [
        {"name": "#OpenSource", "href": f"{PUBLIC_URL}/tags/opensource"},
        {"name": "#지식그래프", "href": f"{PUBLIC_URL}/tags/%EC%A7%80%EC%8B%9D%EA%B7%B8%EB%9E%98%ED%94%84"},
    ]

    # Article metadata: KB label + linked theme + document entity + Korean rendition body title + extraction summary.
    kb_number = 516412345678909999

    def _seed_doc(conn) -> None:
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, effective_knowledge_type, created_at, updated_at, account_id, number) VALUES (99, 99, 'Tech Notes', 1, 1, 'real', 1, 1, ?, ?)", (env.alpha, kb_number))
        theme = themes_store.create_theme(conn, label="Fediverse", knowledge_type="real", now=1.0)
        themes_store.add_theme_member(conn, theme_id=theme["id"], kb_id=99, source="created", now=1.0)
        conn.execute("INSERT INTO documents (id, kb_id, title, lang, detail, detail_format, hidden, fetched_at) VALUES ('doc-meta-e2e', 99, 'English Source Title', 'en', '= 한국어 정리 제목\n\n== 본문\n\n내용.', 'adoc', 0, 1)")
        conn.execute("INSERT INTO extractions (kb_id, document_id, provider, model, prompt_version, raw_response, created_at) VALUES (99, 'doc-meta-e2e', 'gemini', 'm', 'v1', ?, 1.0)", (json.dumps({"summary": "한국어 요약."}),))
        conn.execute("INSERT INTO entities (id, kb_id, type, name, norm_name, sources, created_at, updated_at) VALUES ('ent-e2e-1', 99, 'concept', 'ActivityPub', 'activitypub', ?, 1.0, 1.0)", (json.dumps(["doc-meta-e2e"]),))
        conn.commit()

    _db(env.settings, _seed_doc)
    pub = c.request("POST", "/api/federation/publish", session=env.alpha_session, json={"kb": str(kb_number), "document_id": "doc-meta-e2e"})
    assert pub.status_code == 202, pub.text
    object_id = pub.json()["object"]["id"]

    article = sc.call("GET", f"/objects/{object_id}").json()
    assert (article["name"], article["name_language"], article["content_language"]) == ("한국어 정리 제목", "ko", "ko")
    assert "tags" not in article

    # Withdrawn Article clears content_language, omits tags (FD8), and keeps resolved locale as name_language.
    wd = c.request("POST", "/api/federation/withdraw", session=env.alpha_session, json={"object_id": object_id})
    assert wd.status_code == 202, wd.text
    masked = sc.call("GET", f"/objects/{object_id}").json()
    assert (masked["name_language"], masked["content_language"]) == ("en", None)
    assert "tags" not in masked
