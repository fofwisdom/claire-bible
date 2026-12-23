"""End-to-end test of the federation client routes (FEDERATION_REMOTE_READING_DESIGN.md Sections 4.4, 5.3, and 8, unit FP4-5).

A real app in network mode. The sidecar gives timeline events through the signed internal API; the owner reads the timeline, opens a thread, renders a body, and takes one item into a theme. The view in ``/syndication`` is in ``e2e/federation_client.spec.js``.
"""

from __future__ import annotations

from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from starlette.testclient import TestClient

from claire.api import server
from claire.api import usercontent
from claire.ingest.pipeline import IngestReport
from claire.ingest.service import IngestServicePool
from claire.store import accounts as accounts_store
from claire.store import client_db
from tests.test_e2e_federation_following import _client_rows, _Sidecar
from tests.test_e2e_federation_timeline import CAROL, STRANGER, _event, _object
from tests.test_federation_console import PUBLIC_URL, _Client, _db, _isolate, _prepare, _session  # noqa: F401  (_isolate is an autouse fixture)
from tests.typing_helpers import need

TIMELINE = "/api/federation/timeline"
USERCONTENT = "127.0.0.1:8767"
ALPHA_THEME = 523456789012345
HOSTILE = '<p>Hello <b>world</b><script>alert(1)</script><img src="https://tracker.example/p.gif" onerror="alert(2)"><a href="https://remote.example/x" onclick="alert(3)">a link</a><a href="javascript:alert(4)">bad</a><iframe src="https://evil.example/"></iframe></p>'


def _make_env(tmp_path, *, usercontent_host: bool):
    settings, alpha, beta = _prepare(tmp_path)
    if usercontent_host:
        settings.usercontent_fqdn = USERCONTENT
    _db(settings, lambda conn: conn.execute("UPDATE accounts SET profile_public=1 WHERE id IN (?, ?)", (alpha, beta)))
    _db(settings, lambda conn: conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, created_at, updated_at, account_id, number) VALUES (11, 11, 'alpha theme', 1, 1, 1, 1, ?, ?)", (alpha, ALPHA_THEME)))
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    return settings, alpha, beta, app


@pytest.fixture(params=[False, True], ids=["app-origin fallback", "usercontent host"])
def env(tmp_path, request):
    settings, alpha, beta, app = _make_env(tmp_path, usercontent_host=request.param)
    with TestClient(app, base_url=PUBLIC_URL) as tc:
        client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file))
        try:
            for account_id in (alpha, beta):
                client.execute("INSERT INTO federation_following (account_id, request, actor_iri, state, created_at, updated_at) VALUES (?, ?, ?, 'accepted', 1, 1)", (account_id, CAROL, CAROL))
            client.commit()
        finally:
            client.close()
        env = SimpleNamespace(client=_Client(tc), raw=tc, sidecar=_Sidecar(settings), settings=settings, alpha=alpha, beta=beta, alpha_session=_session(settings, alpha), beta_session=_session(settings, beta), usercontent_host=request.param)
        # Three posts of carol: a plain one with hostile HTML, one with a content warning, and a reply to a stranger with its parent.
        for event in (
            _event("Create", CAROL, _object(f"{CAROL}/notes/1", CAROL, content_html=HOSTILE, attachments=[{"url": "https://remote.example/media/1.png", "media_type": "image/png", "name": "a picture", "width": 1, "height": 1, "blurhash": None}])),
            _event("Create", CAROL, _object(f"{CAROL}/notes/2", CAROL, summary="spoiler", sensitive=True, content_html="<p>the hidden end</p>")),
            _event("Create", CAROL, _object(f"{CAROL}/notes/3", CAROL, in_reply_to=f"{STRANGER}/notes/9", content_html="<p>a reply</p>"), parents=[_object(f"{STRANGER}/notes/9", STRANGER, content_html="<p>the parent</p>", published_at=1799999000.0)]),
        ):
            assert env.sidecar.call("POST", "/timeline-events", event).json()["decision"] == "accepted"
        yield env


def test_e2e_the_summary_of_an_article_is_its_abstract_and_not_a_content_warning(env):
    """PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV4: an ``Article`` with a summary keeps its text in the list; a sensitive ``Article`` and a ``Note`` with a summary keep the warning."""
    for event in (
        _event("Create", CAROL, _object(f"{CAROL}/articles/1", CAROL, type="Article", name="Rendition Title", summary="the abstract", content_html="<p>the abstract</p><p>link</p>")),
        _event("Create", CAROL, _object(f"{CAROL}/articles/2", CAROL, type="Article", name="Hidden", summary="careful", sensitive=True, content_html="<p>hidden</p>")),
    ):
        assert env.sidecar.call("POST", "/timeline-events", event).json()["decision"] == "accepted"
    items = {item["object_iri"]: item for item in _get(env, TIMELINE).json()["items"]}
    article, sensitive, note = items[f"{CAROL}/articles/1"], items[f"{CAROL}/articles/2"], items[f"{CAROL}/notes/2"]
    assert (article["type"], article["name"], article["summary"], article["text"]) == ("Article", "Rendition Title", "the abstract", "the abstract link")
    assert (sensitive["type"], sensitive["text"]) == ("Article", "")
    assert (note["type"], note["text"]) == ("Note", "")


def _get(env, path: str, session: str | None = None):
    return env.client.request("GET", path, session=session or env.alpha_session)


def _render(env, render_url: str, *, session: str | None = None):
    """Get the body of an item in the way of the frame: on the usercontent host without a cookie, or on the app origin with the session."""
    parts = urlsplit(render_url)
    target = parts.path + "?" + parts.query
    if env.usercontent_host:
        assert f"{parts.scheme}://{parts.netloc}" == f"http://{USERCONTENT}"
        return env.raw.get(target, headers={"host": USERCONTENT}, follow_redirects=False)
    assert parts.netloc == ""
    return env.client.request("GET", target, session=session)


def test_e2e_timeline_list_thread_and_flags(env):
    page = _get(env, TIMELINE).json()
    # Newest first. The reply to a stranger and its parent are items of the thread only.
    assert [item["object_iri"] for item in page["items"]] == [f"{CAROL}/notes/2", f"{CAROL}/notes/1"]
    assert page["counts"] == {
        "total": 2,
        "unread": 2,
        "starred": 0,
        "mentions": 0,
        "unread_mentions": 0,
        "ingested": 0,
        "private_messages": 0,
        "published": 0,
        "media": 1,
        "polls": 0,
        "articles": 0,
        "favourited": 0,
        "direct_unread": 0,
        "pending_quotes": 0,
    }
    plain, warned = page["items"][1], page["items"][0]
    # The list has plain text only: no tag of the remote HTML, and no text of an item with a content warning.
    assert plain["text"] == "Hello worlda linkbad" and "<" not in plain["text"]
    assert (warned["summary"], warned["sensitive"], warned["text"]) == ("spoiler", True, "")
    assert plain["author"]["handle"] == "@carol@remote.example" and plain["attachments"] == 1
    assert "render_url" not in plain and "content_html" not in plain

    # Cursor pages and filters.
    first = _get(env, f"{TIMELINE}?limit=1").json()
    assert [item["id"] for item in first["items"]] == [warned["id"]] and first["next_max_id"] == warned["id"]
    assert [item["id"] for item in _get(env, f"{TIMELINE}?limit=1&max_id={first['next_max_id']}").json()["items"]] == [plain["id"]]
    assert _get(env, f"{TIMELINE}?starred=1").json()["items"] == []
    for bad in ("?limit=0", "?limit=81", "?max_id=x", "?unread=yes"):
        assert _get(env, TIMELINE + bad).status_code == 400

    # Flags: read and starred. An unknown field or a value that is not a boolean is refused.
    res = env.client.request("PATCH", f"{TIMELINE}/{plain['id']}", session=env.alpha_session, json={"unread": False, "starred": True})
    assert res.status_code == 200 and (res.json()["item"]["unread"], res.json()["item"]["starred"]) == (False, True)
    assert res.json()["counts"]["unread"] == 1 and res.json()["counts"]["starred"] == 1
    assert [item["id"] for item in _get(env, f"{TIMELINE}?starred=1").json()["items"]] == [plain["id"]]
    assert [item["id"] for item in _get(env, f"{TIMELINE}?unread=1").json()["items"]] == [warned["id"]]
    for body in ({}, {"unread": 1}, {"starred": True, "mention": True}):
        assert env.client.request("PATCH", f"{TIMELINE}/{plain['id']}", session=env.alpha_session, json=body).status_code == 400

    # Thread view: all items of the thread, oldest first, also those that are not in the timeline.
    reply_id = _client_rows(env.settings, "SELECT id FROM federation_timeline_items WHERE account_id=? AND object_iri=?", (env.alpha, f"{CAROL}/notes/3"))[0][0]
    detail = _get(env, f"{TIMELINE}/{reply_id}").json()
    assert [(entry["object_iri"], entry["in_timeline"]) for entry in detail["thread"]] == [(f"{STRANGER}/notes/9", False), (f"{CAROL}/notes/3", False)]
    assert detail["item"]["in_reply_to"] == f"{STRANGER}/notes/9" and all("render_url" in entry for entry in detail["thread"])

    # The items belong to the account: the same ID gives 404 for another owner, and beta has its own items.
    assert _get(env, f"{TIMELINE}/{plain['id']}", env.beta_session).status_code == 404
    assert env.client.request("PATCH", f"{TIMELINE}/{plain['id']}", session=env.beta_session, json={"starred": True}).status_code == 404
    assert _get(env, TIMELINE, env.beta_session).json()["counts"]["unread"] == 2
    assert _get(env, f"{TIMELINE}/999999").status_code == 404
    # The published documents of the account (stage 3): none yet.
    assert _get(env, "/api/federation/objects").json() == {"total": 0, "items": [], "next_max_id": None}
    # Without a session there is no timeline.
    assert env.client.request("GET", TIMELINE).status_code in (401, 404)


def test_e2e_a_reply_row_names_its_parent_and_the_thread_has_body_paragraphs(env):
    """The row of a reply gives its parent for the reply line (``reply_to``), and the thread view gives the paragraphs of each body (``segments``) with ``http``/``https`` links only."""
    for event in (
        _event("Create", CAROL, _object(f"{CAROL}/notes/4", CAROL, in_reply_to=f"{CAROL}/notes/1", content_html='<p>first <a href="https://remote.example/x">link</a> <a href="javascript:alert(1)">bad</a></p><p>second<br>line</p>')),
        _event("Create", CAROL, _object(f"{CAROL}/notes/5", CAROL, in_reply_to=f"{CAROL}/notes/2", content_html="<p>about the end</p>")),
    ):
        assert env.sidecar.call("POST", "/timeline-events", event).json()["decision"] == "accepted"
    items = {item["object_iri"]: item for item in _get(env, TIMELINE).json()["items"]}
    reply, warned_reply = items[f"{CAROL}/notes/4"], items[f"{CAROL}/notes/5"]
    assert reply["reply_to"] == {"iri": f"{CAROL}/notes/1", "author": items[f"{CAROL}/notes/1"]["author"], "text": "Hello worlda linkbad", "summary": None, "language": "en"}
    # A warned parent gives its warning, never its text.
    assert warned_reply["reply_to"] == {"iri": f"{CAROL}/notes/2", "author": items[f"{CAROL}/notes/2"]["author"], "text": "", "summary": "spoiler", "language": "en"}
    assert "reply_to" not in items[f"{CAROL}/notes/1"] and "segments" not in reply

    detail = _get(env, f"{TIMELINE}/{reply['id']}").json()
    assert detail["item"]["segments"] == [[{"text": "first "}, {"text": "link", "href": "https://remote.example/x"}, {"text": " bad"}], [{"text": "second"}, {"text": "\n"}, {"text": "line"}]]
    assert detail["item"]["reply_to"]["author"] == items[f"{CAROL}/notes/1"]["author"]
    assert all("segments" in entry for entry in detail["thread"])
    # The parent of a reply that the account does not have: no author.
    reply_id = _client_rows(env.settings, "SELECT id FROM federation_timeline_items WHERE account_id=? AND object_iri=?", (env.alpha, f"{CAROL}/notes/3"))[0][0]
    client = client_db.connect_client_existing(client_db.client_db_path(env.settings.db_file))
    try:
        client.execute("DELETE FROM federation_timeline_items WHERE account_id=? AND object_iri=?", (env.alpha, f"{STRANGER}/notes/9"))
        client.commit()
    finally:
        client.close()
    assert _get(env, f"{TIMELINE}/{reply_id}").json()["item"]["reply_to"] == {"iri": f"{STRANGER}/notes/9", "author": None, "text": "", "summary": None, "language": None}


def test_e2e_the_posts_of_one_actor_include_the_posts_of_the_fill(env):
    """``?author=`` (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.13 rule 6, phase E10b): the posts of one actor, also the filled posts outside the home stream, newest first by ``published``."""
    from claire.store import federation_fills as fills_store

    client = client_db.connect_client_existing(client_db.client_db_path(env.settings.db_file))
    try:
        fill = fills_store.request_fill(client, env.alpha, CAROL, now=1800000000.0)
        old = {**_object(f"{CAROL}/notes/0", CAROL, content_html="<p>before the follow</p>"), "published_at": 1700000000.0}
        assert fills_store.store_objects(client, need(fill), [old], followed={CAROL}, retention_days=0, now=1800000000.0) == 1
        client.commit()
    finally:
        client.close()
    # The home stream does not have the filled post; the view of carol has it, with the mark.
    assert f"{CAROL}/notes/0" not in [item["object_iri"] for item in _get(env, TIMELINE).json()["items"]]
    page = _get(env, f"{TIMELINE}?author={CAROL}").json()
    # The three posts of the fixture have the same time; the older filled post is last.
    assert {(item["object_iri"], item["filled"]) for item in page["items"][:3]} == {(f"{CAROL}/notes/{n}", False) for n in (1, 2, 3)}
    assert (page["items"][3]["object_iri"], page["items"][3]["filled"]) == (f"{CAROL}/notes/0", True)
    assert page["next_max_id"] is None
    # Composable filters and max_id cursor pagination work with ?author=, while invalid schemes fail with 400.
    paged_1 = _get(env, f"{TIMELINE}?author={CAROL}&limit=2").json()
    assert len(paged_1["items"]) == 2 and paged_1["next_max_id"] is not None
    paged_2 = _get(env, f"{TIMELINE}?author={CAROL}&limit=2&max_id={paged_1['next_max_id']}").json()
    assert len(paged_2["items"]) == 2 and paged_2["next_max_id"] is None
    assert [item["object_iri"] for item in paged_1["items"] + paged_2["items"]] == [item["object_iri"] for item in page["items"]]
    assert _get(env, f"{TIMELINE}?author={CAROL}&starred=1").status_code == 200
    assert _get(env, f"{TIMELINE}?author=ftp://x").status_code == 400


def test_e2e_body_renders_in_a_sandbox_and_no_script_runs(env):
    item_id = _client_rows(env.settings, "SELECT id FROM federation_timeline_items WHERE account_id=? AND object_iri=?", (env.alpha, f"{CAROL}/notes/1"))[0][0]
    render_url = _get(env, f"{TIMELINE}/{item_id}").json()["item"]["render_url"]
    res = _render(env, render_url, session=env.alpha_session)
    assert res.status_code == 200, res.text
    # The policy permits no script, and the page has an opaque origin. Media loads only from the media proxy (unit FP4-7): this origin when the server has no media host, and nothing on a usercontent host without a media host.
    csp = res.headers["content-security-policy"]
    assert ("img-src" not in csp) if env.usercontent_host else ("img-src 'self'; media-src 'self';" in csp)
    assert "default-src 'none'" in csp and "script-src" not in csp and "sandbox allow-popups allow-popups-to-escape-sandbox" in csp and "allow-scripts" not in csp
    assert f"frame-ancestors {PUBLIC_URL}" in csp if env.usercontent_host else "frame-ancestors 'self'" in csp
    body = res.text
    for forbidden in ("<script", "onerror", "onclick", "javascript:", "<iframe", "tracker.example", "evil.example"):
        assert forbidden not in body, forbidden
    # No element has a remote address: an image has the address of the media proxy, or is absent.
    assert 'src="http' not in body and (("<img" not in body) if env.usercontent_host else ('<img src="/media/remote/' in body))
    assert "Hello <b>world</b>" in body
    assert '<a href="https://remote.example/x" target="_blank" rel="nofollow noopener noreferrer">a link</a>' in body
    # The attachment has a link to the remote server: the viewer contacts the remote server only by a click.
    assert '<a href="https://remote.example/media/1.png" target="_blank" rel="nofollow noopener noreferrer">a picture</a>' in body
    # The usercontent host sets no cookie.
    assert not env.usercontent_host or "set-cookie" not in res.headers

    # A token is for one item and one account, and it expires.
    other_id = _client_rows(env.settings, "SELECT id FROM federation_timeline_items WHERE account_id=? AND object_iri=?", (env.alpha, f"{CAROL}/notes/2"))[0][0]
    path, _, token = render_url.partition("?t=")
    base = path.rsplit("/", 1)[0]
    assert _render(env, f"{base}/{other_id}?t={token}", session=env.alpha_session).status_code == 404
    assert _render(env, f"{path}?t=", session=env.alpha_session).status_code == 404
    assert _render(env, f"{path}?t={usercontent.create_remote_token(env.beta, item_id)}", session=env.alpha_session).status_code == 404
    assert _render(env, f"{path}?t={usercontent.create_remote_token(env.alpha, item_id, expires_in=-10)}", session=env.alpha_session).status_code == 404
    # A token of the kind ``remote`` is not a document token, and the reverse.
    assert not usercontent.verify_viewing_token(token, env.alpha, 0, item_id, 1)

    app_path = urlsplit(render_url).path + "?t=" + token
    if env.usercontent_host:
        # With a usercontent host the body renders on that origin only: the app origin has no such page.
        assert env.client.request("GET", app_path, session=env.alpha_session).status_code == 404
    else:
        # The fallback on the app origin needs the session of the owner of the item.
        assert env.client.request("GET", app_path).status_code in (401, 404)
        assert env.client.request("GET", app_path, session=env.beta_session).status_code == 404


def test_e2e_ingest_of_one_item_links_the_document(env, monkeypatch):
    calls: list[tuple[str, dict]] = []

    class _Service:
        def ingest(self, payload, **kwargs):
            calls.append((payload, kwargs))
            return IngestReport(document_id="doc_from_item", title="From the timeline")

    monkeypatch.setattr(IngestServicePool, "get_service", lambda self, *args, **kwargs: _Service())
    item_id = _client_rows(env.settings, "SELECT id FROM federation_timeline_items WHERE account_id=? AND object_iri=?", (env.alpha, f"{CAROL}/notes/1"))[0][0]
    path = f"{TIMELINE}/{item_id}/ingest"
    # The ingest writes to the personal knowledge base of the caller (CT23); a ``theme`` field is ignored. Another account does not see the item.
    assert env.client.request("POST", path, session=env.beta_session, json={}).status_code == 404
    assert env.client.request("POST", f"{TIMELINE}/999999/ingest", session=env.alpha_session, json={}).status_code == 404
    assert calls == []

    # The dialog sends the extraction mode of the ingest (AED4-rev); without it the route gives 400.
    missing = env.client.request("POST", path, session=env.alpha_session, json={"theme": "ignored"})
    assert (missing.status_code, missing.json()) == (400, {"error": "invalid_extraction_mode"})
    assert calls == []
    res = env.client.request("POST", path, session=env.alpha_session, json={"theme": "ignored", "extraction_mode": "client"})
    assert res.status_code == 200, res.text
    assert res.json()["document_id"] == "doc_from_item" and res.json()["linked"] == {"kb_id": 11, "document_id": "doc_from_item"}
    # The existing URL ingest got the address of the post and the mode of the dialog.
    assert calls == [(f"{CAROL}/notes/1", {"source": "federation", "extraction_mode": "client"})]
    # The item stays in the timeline and has the link to the document.
    item = _get(env, f"{TIMELINE}/{item_id}").json()["item"]
    assert item["linked"] == {"kb_id": 11, "document_id": "doc_from_item"}
    assert _get(env, TIMELINE).json()["counts"]["ingested"] == 1
