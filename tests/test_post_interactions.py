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
            assert body == {"item_id": body["item_id"], "favourited": False, "boosted": False, "starred": False, "own": False}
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
        assert states[note["object_url"]] == {"item_id": made[note["object_url"]], "favourited": True, "boosted": False, "starred": True, "own": False}
        assert states[article["object_url"]] == {"item_id": made[article["object_url"]], "favourited": False, "boosted": True, "starred": False, "own": False}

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


def test_own_posts_and_posts_that_are_not_public(tmp_path: Path) -> None:
    """The author gets ``own`` for each own post, with a bookmark and without a favourite or a boost. A document of a private knowledge base is not a post for another account."""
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
        states = tc.post("/api/federation/posts/states", headers=author, json={"objects": [note["object_url"], article_address]}).json()
        assert states["actor"] is True
        assert states["states"] == {address: {"item_id": None, "favourited": False, "boosted": False, "starred": False, "own": True} for address in (note["object_url"], article_address)}

        item = tc.post("/api/federation/posts/item", headers=author, json={"object": note["object_url"]}).json()
        assert item["own"] is True
        refused = tc.post(f"/api/federation/timeline/{item['item_id']}/favourite", headers=author)
        assert (refused.status_code, refused.json()) == (409, {"error": "own_item"})
        assert tc.patch(f"/api/federation/timeline/{item['item_id']}", headers=author, json={"starred": True}).json()["item"]["starred"] is True

        # The personal knowledge base is private: its document is not a public post.
        assert tc.post("/api/federation/posts/item", headers=visitor, json={"object": article_address}).status_code == 404
        assert tc.post("/api/federation/posts/item", headers=visitor, json={"object": note["object_url"]}).status_code == 200
