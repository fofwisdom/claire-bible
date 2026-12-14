"""Tests of the interactions with a post by its address (USER_HOME_ACTIVITYPUB_DESIGN.md Section 5): the routes ``/api/federation/posts/states`` and ``/api/federation/posts/item``, and their connection to the favourite, the boost, the quote, and the bookmark of the federation client."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from starlette.testclient import TestClient

from claire.api import server
from claire.store import client_db
from claire.store import federation_client as client_store
from tests.test_user_home_ap import MEMBER_PUBLIC_ID, PUBLIC_URL, _isolate, _prepare, _session  # noqa: F401  (``_isolate`` is an autouse fixture)

ADMIN_ID = 1


def _headers(session: str) -> dict[str, str]:
    return {"Cookie": f"claire_session={session}", "Origin": PUBLIC_URL}


def _timeline(tc: TestClient) -> list[dict[str, Any]]:
    answer = tc.get("/@alice_home/home-timeline?limit=20")
    assert answer.status_code == 200
    return answer.json()["items"]


def _tasks(settings: Any, account_id: int) -> list[tuple[str, str | None]]:
    conn = client_db.connect_client_existing(client_db.client_db_path(settings.db_file), readonly=True)
    try:
        return [(str(kind), target) for kind, target in conn.execute("SELECT kind, target_iri FROM federation_client_outbox WHERE account_id=? ORDER BY id", (account_id,)).fetchall()]
    finally:
        conn.close()


def test_visitor_interacts_with_posts_of_the_user_home(tmp_path: Path) -> None:
    """An account of this server gets an item for a post of another account, and the favourite, the boost, the quote, and the bookmark work on it through the routes of the federation client."""
    settings, _member_id = _prepare(tmp_path)
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    headers = _headers(_session(settings, ADMIN_ID))

    with TestClient(app, base_url=PUBLIC_URL) as tc:
        # The home tells the page if the viewer has an account of this server.
        assert tc.get("/@alice_home/home-profile").json()["viewer"] == {"account": False}
        assert tc.get("/@alice_home/home-profile", headers=headers).json()["viewer"] == {"account": True}
        items = _timeline(tc)
        note = next(item for item in items if item["kind"] == "Note")
        article = next(item for item in items if item["kind"] == "Article")
        addresses = [note["object_url"], article["object_url"]]

        # No session: the routes do not exist for the caller.
        assert tc.post("/api/federation/posts/states", headers={"Origin": PUBLIC_URL}, json={"objects": addresses}).status_code in (401, 403, 404)

        # Before an action the account has no item, and the routes make none for a read.
        states = tc.post("/api/federation/posts/states", headers=headers, json={"objects": addresses})
        assert states.status_code == 200
        assert states.json() == {"actor": True, "states": {}}
        assert tc.post("/api/federation/posts/states", headers=headers, json={"objects": "x"}).json()["error"] == "invalid_request"
        assert tc.post("/api/federation/posts/states", headers=headers, json={"objects": ["x"] * 101}).status_code == 400

        # An address that is not a public post of this server has no item.
        for bad in (f"{PUBLIC_URL}/ap/objects/999", "https://remote.example/notes/1", f"{PUBLIC_URL}/ap/actors/{MEMBER_PUBLIC_ID}"):
            refused = tc.post("/api/federation/posts/item", headers=headers, json={"object": bad})
            assert (refused.status_code, refused.json()) == (404, {"error": "object_not_found"})
        assert tc.post("/api/federation/posts/item", headers=headers, json={"object": 5}).status_code == 400

        made: dict[str, str] = {}
        for address in addresses:
            answer = tc.post("/api/federation/posts/item", headers=headers, json={"object": address})
            assert answer.status_code == 200
            body = answer.json()
            assert body == {"item_id": body["item_id"], "favourited": False, "boosted": False, "starred": False}
            # A second request gives the same item.
            assert tc.post("/api/federation/posts/item", headers=headers, json={"object": address}).json()["item_id"] == body["item_id"]
            made[address] = body["item_id"]

        # The favourite and the boost use the routes of the item: one task for each, with the address of the post.
        assert tc.post(f"/api/federation/timeline/{made[note['object_url']]}/favourite", headers=headers).json() == {"item_id": made[note["object_url"]], "favourited": True, "boosted": False}
        assert tc.post(f"/api/federation/timeline/{made[article['object_url']]}/boost", headers=headers).json() == {"item_id": made[article["object_url"]], "favourited": False, "boosted": True}
        # The bookmark is the star of the item. It makes no task.
        starred = tc.patch(f"/api/federation/timeline/{made[note['object_url']]}", headers=headers, json={"starred": True})
        assert starred.status_code == 200 and starred.json()["item"]["starred"] is True
        # The quote is a note with ``quote_of``: one ``quote_request`` task.
        quoted = tc.post("/api/federation/notes", headers=headers, json={"content": "Worth a read.", "quote_of": made[article["object_url"]]})
        assert quoted.status_code == 201
        assert quoted.json()["note"]["quote"] == {"iri": article["object_url"], "state": "pending"}
        assert _tasks(settings, ADMIN_ID) == [("like", note["object_url"]), ("announce", article["object_url"]), ("quote_request", article["object_url"])]

        states = tc.post("/api/federation/posts/states", headers=headers, json={"objects": addresses}).json()["states"]
        assert states[note["object_url"]] == {"item_id": made[note["object_url"]], "favourited": True, "boosted": False, "starred": True}
        assert states[article["object_url"]] == {"item_id": made[article["object_url"]], "favourited": False, "boosted": True, "starred": False}

        # The bookmark is in the starred stream of the account, and the new items are not in the home stream.
        stream = tc.get("/api/federation/timeline?limit=20", headers=headers).json()
        assert note["object_url"] not in [item["object_iri"] for item in stream["items"]]
        assert stream["counts"]["starred"] == 1
        starred_stream = tc.get("/api/federation/timeline?limit=20&starred=1", headers=headers).json()
        assert [item["object_iri"] for item in starred_stream["items"]] == [note["object_url"]]

    conn = client_db.connect_client_existing(client_db.client_db_path(settings.db_file), readonly=True)
    try:
        assert [item.object_iri for item in client_store.list_timeline(conn, ADMIN_ID, limit=10, filters=("starred",))] == [note["object_url"]]
        row = conn.execute("SELECT in_timeline, unread FROM federation_timeline_items WHERE account_id=? AND object_iri=?", (ADMIN_ID, note["object_url"])).fetchone()
        assert tuple(row) == (0, 0)
    finally:
        conn.close()


def test_item_of_an_article_has_the_content_language_of_the_object(tmp_path: Path) -> None:
    """The item that the account gets for a published document has the content language of the object (contract 1.27), as the object path gives it."""
    settings, _member_id = _prepare(tmp_path)
    from claire.store import db as dbm

    conn = dbm.connect_existing(settings.db_file)
    try:
        conn.execute("UPDATE documents SET lang='en' WHERE id='doc-uh-1'")
        conn.commit()
    finally:
        conn.close()
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    headers = _headers(_session(settings, ADMIN_ID))
    with TestClient(app, base_url=PUBLIC_URL) as tc:
        article = next(item for item in _timeline(tc) if item["kind"] == "Article")
        assert article["language"] == "en"
        assert tc.post("/api/federation/posts/item", headers=headers, json={"object": article["object_url"]}).status_code == 200
    conn = client_db.connect_client_existing(client_db.client_db_path(settings.db_file), readonly=True)
    try:
        rows = conn.execute("SELECT object_type, language FROM federation_timeline_items WHERE account_id=? AND object_iri=?", (ADMIN_ID, article["object_url"])).fetchall()
        assert [tuple(row) for row in rows] == [("Article", "en")]
    finally:
        conn.close()


def test_own_posts_and_posts_that_are_not_public(tmp_path: Path) -> None:
    """An own post has each interaction of each other post. A document of a private knowledge base is not a post for another account."""
    settings, member_id = _prepare(tmp_path, is_public=False)
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    author = _headers(_session(settings, member_id))
    visitor = _headers(_session(settings, ADMIN_ID))

    from claire.store import db as dbm
    from claire.store import federation as federation_store

    conn = dbm.connect_existing(settings.db_file, readonly=True)
    try:
        article_address = f"{PUBLIC_URL}/ap/objects/{federation_store.list_objects(conn, member_id, limit=1)[0].public_id}"
    finally:
        conn.close()

    with TestClient(app, base_url=PUBLIC_URL) as tc:
        note = next(item for item in _timeline(tc) if item["kind"] == "Note")
        item = tc.post("/api/federation/posts/item", headers=author, json={"object": note["object_url"]}).json()
        assert item == {"item_id": item["item_id"], "favourited": False, "boosted": False, "starred": False}
        assert tc.post(f"/api/federation/timeline/{item['item_id']}/favourite", headers=author).json() == {"item_id": item["item_id"], "favourited": True, "boosted": False}
        assert tc.post(f"/api/federation/timeline/{item['item_id']}/boost", headers=author).json() == {"item_id": item["item_id"], "favourited": True, "boosted": True}
        assert tc.patch(f"/api/federation/timeline/{item['item_id']}", headers=author, json={"starred": True}).json()["item"]["starred"] is True
        quoted = tc.post("/api/federation/notes", headers=author, json={"content": "More on this.", "quote_of": item["item_id"]})
        assert quoted.status_code == 201 and quoted.json()["note"]["quote"] == {"iri": note["object_url"], "state": "pending"}
        assert _tasks(settings, member_id) == [("like", note["object_url"]), ("announce", note["object_url"]), ("quote_request", note["object_url"])]

        # The personal knowledge base is private: its document is not a public post.
        assert tc.post("/api/federation/posts/item", headers=visitor, json={"object": article_address}).status_code == 404
        assert tc.post("/api/federation/posts/item", headers=visitor, json={"object": note["object_url"]}).status_code == 200


def test_activity_intents_of_the_home_server_of_a_visitor(tmp_path: Path, monkeypatch: Any) -> None:
    """The public route reads the WebFinger document of a Fediverse ID and gives only the templates that are safe to open (FEP-3b86 Section 6.3)."""
    from claire.federation import activity_intents

    prefix = activity_intents.INTENT_PREFIX
    document = {
        "subject": "acct:ben@social.example.org",
        "links": [
            {"rel": "self", "type": "application/activity+json", "href": "https://social.example.org/users/ben"},
            {"rel": prefix + "Like", "template": "https://social.example.org/intents/like?id={object}", "extra": 1},
            {"rel": prefix + "Like", "template": "https://other.example.org/second?id={object}"},
            {"rel": prefix + "Create", "template": "https://social.example.org/share?inReplyTo={inReplyTo}"},
            {"rel": prefix + "Announce", "template": "http://social.example.org/boost?id={object}"},
            {"rel": prefix + "Object", "template": "https://10.1.2.3/open?uri={object}"},
            {"rel": prefix + "Follow", "template": "https://{object}/follow"},
            {"rel": prefix + "Block", "template": "https://social.example.org/block?id={object}"},
            {"rel": activity_intents.SUBSCRIBE_REL, "template": "https://social.example.org/authorize_interaction?uri={uri}"},
            {"rel": prefix + "Object"},
            "not a link",
        ],
    }
    asked: list[str] = []

    def _fetch(url: str) -> bytes:
        asked.append(url)
        if "missing" in url:
            raise activity_intents.IntentLookupError("account_not_found")
        import json

        return json.dumps(document).encode()

    monkeypatch.setattr(activity_intents, "_fetch", _fetch)
    activity_intents._cache.clear()
    expected = {
        "account": "@Ben@social.example.org", "host": "social.example.org",
        "intents": {"Like": "https://social.example.org/intents/like?id={object}", "Create": "https://social.example.org/share?inReplyTo={inReplyTo}"},
        "subscribe": "https://social.example.org/authorize_interaction?uri={uri}",
    }
    settings, _member_id = _prepare(tmp_path)
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    with TestClient(app, base_url=PUBLIC_URL) as tc:
        # No session is necessary, and a second request uses the answer in memory.
        for _ in range(2):
            answer = tc.get("/api/federation/intents", params={"account": "@Ben@Social.Example.org"})
            assert (answer.status_code, answer.json()) == (200, expected)
        assert asked == ["https://social.example.org/.well-known/webfinger?resource=acct%3ABen%40social.example.org"]
        assert tc.get("/api/federation/intents", params={"account": "missing@social.example.org"}).json() == {"error": "account_not_found"}
        for bad in ("social.example.org", "ben@localhost", "ben@127.0.0.1", "ben@social.example.org/path", ""):
            refused = tc.get("/api/federation/intents", params={"account": bad})
            assert (refused.status_code, refused.json()) == (400, {"error": "invalid_account"}), bad
        assert tc.post("/api/federation/intents", headers={"Origin": PUBLIC_URL}, json={}).status_code in (404, 405)


def test_intents_route_uses_sidecar_when_configured_and_public_tag_route_renders(tmp_path, monkeypatch):
    from claire.api import federation_internal
    from claire.federation import activity_intents

    activity_intents._cache.clear()
    settings, _member_id = _prepare(tmp_path)
    key_path = federation_internal.service_key_path(settings.data_dir)
    federation_internal.ensure_service_key(key_path)
    service_key = federation_internal.load_service_key(key_path)
    monkeypatch.setenv("CLAIRE_FEDIFY_URL", "http://fedify.internal:8790")

    called: list[tuple[str, str, dict[str, str]]] = []

    class _FakeResponse:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def iter_bytes(self):
            yield b'{"subject":"acct:eve@remote.example.org","links":[{"rel":"https://w3id.org/fep/3b86/Follow","template":"https://remote.example.org/follow?target={object}"}]}'

    class _FakeClient:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def stream(self, method: str, url: str, headers: dict[str, str]):
            called.append((method, url, headers))
            return _FakeResponse()

    import httpx

    monkeypatch.setattr(httpx, "Client", _FakeClient)
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    with TestClient(app, base_url=PUBLIC_URL) as tc:
        res = tc.get("/api/federation/intents", params={"account": "@eve@remote.example.org"})
        assert res.status_code == 200
        assert res.json()["intents"]["Follow"] == "https://remote.example.org/follow?target={object}"
        assert len(called) == 1
        method, url, headers = called[0]
        assert method == "GET" and url == "http://fedify.internal:8790/internal/webfinger?resource=acct%3Aeve%40remote.example.org"
        assert federation_internal.TIMESTAMP_HEADER in headers and federation_internal.SIGNATURE_HEADER in headers
        expected_sig = federation_internal.sign_request(service_key, "GET", "/internal/webfinger?resource=acct%3Aeve%40remote.example.org", headers[federation_internal.TIMESTAMP_HEADER], b"", audience=federation_internal.AUDIENCE_FEDIFY_INTERNAL, nonce=headers[federation_internal.NONCE_HEADER])
        assert headers[federation_internal.SIGNATURE_HEADER] == expected_sig

        tag_html = tc.get("/tags/philosophy")
        assert tag_html.status_code == 200
        assert "#philosophy" in tag_html.text
        assert tc.head("/tags/philosophy").status_code == 200
        assert tc.get("/tags/" + ("x" * 101)).status_code == 404
        assert tc.get("/tags/%21%21%21").status_code == 404
