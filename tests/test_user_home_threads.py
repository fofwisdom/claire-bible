"""Tests for Wave 2 User Home thread API, reply context/previews, sandboxed frame route, and security exclusions."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from starlette.testclient import TestClient

from claire.accounts.user_home import build_user_home_thread, build_user_home_timeline, load_user_home_thread_frame
from claire.api import security, server
from claire.api.v1 import build_account_openapi_spec, build_admin_openapi_spec, build_v1_openapi_spec
from claire.core.config import Settings
from claire.store import accounts as accounts_store
from claire.store import client_db
from claire.store import db as dbm
from claire.store import federation as federation_store
from claire.store import federation_client as client_store
from claire.store import federation_notes as notes_store
from claire.store import federation_opinions as opinions_store
from claire.store.knowledge_base import get_kb_manager
from tests.test_user_home_ap import HANDLE_HOST, PUBLIC_URL, _isolate, _prepare, _session  # noqa: F401


def _hdrs(session: str) -> dict[str, str]:
    return {"Cookie": f"claire_session={session}", "Origin": PUBLIC_URL}


def _create_extra_actor(settings: Settings, *, public_id: int, username: str, display_name: str) -> int:
    conn = dbm.connect_existing(settings.db_file)
    try:
        cur = conn.execute(
            "INSERT INTO accounts (public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) "
            "VALUES (?, ?, 'member', 'active', ?, 1, 100.0, 100.0, 100.0)",
            (public_id, username, display_name),
        )
        conn.commit()
        assert cur.lastrowid is not None
        return int(cur.lastrowid)
    finally:
        conn.close()


def _create_note(
    settings: Settings,
    *,
    account_id: int,
    content_text: str,
    content_html: str | None = None,
    in_reply_to_iri: str | None = None,
    now: float = 1700001000.0,
) -> notes_store.Note:
    client = client_db.connect_client_db(client_db.client_db_path(settings.db_file))
    try:
        note = notes_store.add_note(
            client,
            account_id=account_id,
            salt=b"threadsalt",
            taken=lambda _n: False,
            in_reply_to_iri=in_reply_to_iri,
            audience_iri=None,
            content_text=content_text,
            content_html=content_html if content_html is not None else f"<p>{content_text}</p>",
            mentions=[],
            summary=None,
            sensitive=False,
            language="en",
            tags=[],
            now=now,
        )
        client.commit()
        return note
    finally:
        client.close()


def _opinion_payload(
    *,
    object_iri: str,
    iri: str,
    in_reply_to: str | None,
    author_iri: str,
    author_name: str,
    author_handle: str,
    content_html: str,
    published_at: float,
    role: str = "opinion",
    quote: str | None = None,
    attachments: list[dict[str, Any]] | None = None,
    summary: str | None = None,
    sensitive: bool = False,
) -> dict[str, Any]:
    return {
        "object_iri": iri,
        "url": iri,
        "type": "Note",
        "author": {"iri": author_iri, "name": author_name, "handle": author_handle},
        "name": None,
        "summary": summary,
        "sensitive": sensitive,
        "content_html": content_html,
        "language": "en",
        "published_at": published_at,
        "updated_at": None,
        "attachments": attachments or [],
        "context": None,
        "in_reply_to": in_reply_to,
        "quote": quote,
        "role": role,
    }


def test_home_timeline_replies_preview_and_reply_to_variants(tmp_path: Path) -> None:
    """home-timeline returns replies count, top-2 reply_preview, and own/ancestor/timeline/unavailable reply_to."""
    settings, alice_id = _prepare(tmp_path)
    bob_id = _create_extra_actor(settings, public_id=444444444444, username="bob_peer", display_name="Bob Peer")
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))

    old_now = time.time() - 3600.0
    conn = dbm.connect_existing(settings.db_file)
    try:
        conn.execute(
            "INSERT INTO federation_known_servers (domain, source, created_at, software_name) VALUES ('claire.peer.test', 'admin', ?, 'claire-bible')",
            (old_now,),
        )
        conn.commit()
        alice = accounts_store.AccountStore(conn).get(alice_id)
    finally:
        conn.close()

    # Own root note and own continuation note (own reply_to).
    root_note = _create_note(settings, account_id=alice_id, content_text="Root note", now=old_now - 400)
    root_iri = f"{PUBLIC_URL}/ap/objects/{root_note.public_id}"
    own_reply_note = _create_note(settings, account_id=alice_id, content_text="Own continuation", in_reply_to_iri=root_iri, now=old_now - 300)

    # Note replying to a remote ancestor stored via kind='ancestor' (>200 chars + lead mention).
    remote_parent_iri = "https://claire.peer.test/ap/objects/881"
    long_body = "A" * 230
    reply_ancestor_note = _create_note(settings, account_id=alice_id, content_text="Reply with ancestor", in_reply_to_iri=remote_parent_iri, now=old_now - 200)
    reply_ancestor_iri = f"{PUBLIC_URL}/ap/objects/{reply_ancestor_note.public_id}"

    # Note replying to a post only stored in federation_timeline_items (fallback).
    tl_parent_iri = "https://remote.example/notes/tl-parent"
    reply_tl_note = _create_note(settings, account_id=alice_id, content_text="Reply with timeline fallback", in_reply_to_iri=tl_parent_iri, now=old_now - 100)

    # Note replying to a deleted own note -> unavailable.
    deleted_parent = _create_note(settings, account_id=alice_id, content_text="Soon deleted", now=old_now - 500)
    deleted_parent_iri = f"{PUBLIC_URL}/ap/objects/{deleted_parent.public_id}"
    reply_deleted_note = _create_note(settings, account_id=alice_id, content_text="Reply to deleted", in_reply_to_iri=deleted_parent_iri, now=old_now - 50)

    # Local reply from Bob to root_note + deleted local reply from Bob (excluded).
    _create_note(settings, account_id=bob_id, content_text="Local reply from Bob", in_reply_to_iri=root_iri, now=old_now - 350)
    bob_deleted = _create_note(settings, account_id=bob_id, content_text="Deleted local reply", in_reply_to_iri=root_iri, now=old_now - 340)

    client = client_db.connect_client_db(client_db.client_db_path(settings.db_file))
    try:
        notes_store.mark_note_deleted(client, deleted_parent.public_id, now=old_now - 20)
        notes_store.mark_note_deleted(client, bob_deleted.public_id, now=old_now - 20)

        # Store 3 top-level replies + 1 nested reply + 1 hidden top-level reply + 1 quote on root_note.
        r1 = _opinion_payload(
            object_iri=root_iri,
            iri="https://claire.peer.test/ap/objects/101",
            in_reply_to=root_iri,
            author_iri="https://claire.peer.test/ap/actors/1",
            author_name="Claire Peer",
            author_handle="@cpeer@claire.peer.test",
            content_html="<p>First remote reply</p>",
            published_at=old_now - 380,
        )
        r1_child = _opinion_payload(
            object_iri=root_iri,
            iri="https://remote.example/notes/102",
            in_reply_to="https://claire.peer.test/ap/objects/101",
            author_iri="https://remote.example/users/dan",
            author_name="Dan",
            author_handle="@dan@remote.example",
            content_html="<p>Nested reply</p>",
            published_at=old_now - 370,
        )
        r2_hidden = _opinion_payload(
            object_iri=root_iri,
            iri="https://remote.example/notes/103",
            in_reply_to=root_iri,
            author_iri="https://remote.example/users/spam",
            author_name="Spam",
            author_handle="@spam@remote.example",
            content_html="<p>Hidden spam</p>",
            published_at=old_now - 390,
        )
        r3 = _opinion_payload(
            object_iri=root_iri,
            iri="https://remote.example/notes/104",
            in_reply_to=root_iri,
            author_iri="https://remote.example/users/eve",
            author_name="Eve",
            author_handle="@eve@remote.example",
            content_html="<p>Third visible top-level reply</p>",
            published_at=old_now - 320,
        )
        quote_op = _opinion_payload(
            object_iri=root_iri,
            iri="https://remote.example/notes/105",
            in_reply_to=None,
            author_iri="https://remote.example/users/q",
            author_name="Quoter",
            author_handle="@q@remote.example",
            content_html="<p>Quote post</p>",
            published_at=old_now - 310,
            quote=root_iri,
        )
        opinions_store.store_objects(client, root_iri, [r1, r1_child, r2_hidden, r3, quote_op], quoting=set(), delivered=set(), now=old_now)
        opinions_store.hide(client, root_iri, r2_hidden["object_iri"], hidden_by=alice_id, hidden=True, now=old_now)

        # Store ancestor for reply_ancestor_note.
        anc = _opinion_payload(
            object_iri=reply_ancestor_iri,
            iri=remote_parent_iri,
            in_reply_to=None,
            author_iri="https://claire.peer.test/ap/actors/2",
            author_name="Origin Author",
            author_handle="@orig@claire.peer.test",
            content_html=f'<p><a class="u-url mention" href="https://claire.peer.test/ap/actors/1">@alice</a></p><p>{long_body}</p>',
            published_at=old_now - 250,
            role="ancestor",
        )
        opinions_store.store_objects(client, reply_ancestor_iri, [anc], quoting=set(), delivered=set(), now=old_now)

        # Store timeline fallback item for reply_tl_note.
        client_store.upsert_timeline_item(
            client,
            account_id=alice_id,
            item={
                "object_iri": tl_parent_iri,
                "url": tl_parent_iri,
                "type": "Note",
                "author": {"iri": "https://remote.example/users/tl", "name": "TL Author", "handle": "@tl@remote.example"},
                "name": None,
                "summary": None,
                "sensitive": False,
                "content_html": "<p>Timeline parent text</p>",
                "language": "en",
                "attachments": [],
                "context": None,
                "in_reply_to": None,
                "quote": None,
                "published_at": old_now - 150,
                "updated_at": None,
            },
            announced_by=None,
            in_timeline=True,
            now=old_now,
        )
        client.commit()
    finally:
        client.close()

    with TestClient(app, base_url=PUBLIC_URL) as tc:
        resp = tc.get("/@alice_home/home-timeline?limit=20")
        assert resp.status_code == 200
        by_id = {item["id"]: item for item in resp.json()["items"]}

    root_item = by_id[str(root_note.public_id)]
    # Visible replies: r1, r1_child, r3, bob_local, plus Alice's own_reply_note = 5 (excludes hidden r2_hidden, deleted bob_deleted, quote_op).
    assert root_item["replies"] == 5
    assert root_item["reply_to"] is None
    # Top-2 oldest visible top-level replies: r1 (-380) and Bob's local reply (-350).
    preview = root_item["reply_preview"]
    assert len(preview) == 2
    assert preview[0]["iri"] == r1["object_iri"]
    assert preview[0]["origin_kind"] == "claire"
    assert preview[0]["local"] is False
    assert preview[0]["frame_url"] == f"/@alice_home/posts/{root_note.public_id}/thread/{opinions_store.opinion_key(r1['object_iri'])}"
    assert preview[1]["iri"] != bob_deleted.public_id
    assert preview[1]["origin_kind"] == "local"
    assert preview[1]["local"] is True
    assert preview[1]["frame_url"] is None
    expected_preview_keys = {
        "iri",
        "parent",
        "local",
        "origin_kind",
        "author",
        "url",
        "summary",
        "sensitive",
        "language",
        "published",
        "text",
        "lead_mentions",
        "attachments",
        "frame_url",
    }
    assert set(preview[0]) == expected_preview_keys

    # Own continuation reply_to.
    assert by_id[str(own_reply_note.public_id)]["reply_to"] == {"iri": root_iri, "own": True, "state": "available"}

    # Ancestor reply_to with <=200 chars of plain segments (lead mention stripped).
    anc_reply_to = by_id[str(reply_ancestor_note.public_id)]["reply_to"]
    assert anc_reply_to == {
        "iri": remote_parent_iri,
        "own": False,
        "author": {"iri": "https://claire.peer.test/ap/actors/2", "name": "Origin Author", "handle": "@orig@claire.peer.test"},
        "text": "A" * 200,
        "language": "en",
        "state": "available",
    }

    # Timeline fallback reply_to.
    assert by_id[str(reply_tl_note.public_id)]["reply_to"] == {
        "iri": tl_parent_iri,
        "own": False,
        "author": {"iri": "https://remote.example/users/tl", "name": "TL Author", "handle": "@tl@remote.example"},
        "text": "Timeline parent text",
        "language": "en",
        "state": "available",
    }

    # Deleted parent reply_to -> unavailable.
    assert by_id[str(reply_deleted_note.public_id)]["reply_to"] == {
        "iri": deleted_parent_iri,
        "own": False,
        "state": "unavailable",
    }

    # Article item has reply_to: None.
    article_item = next(it for it in by_id.values() if it["kind"] == "Article")
    assert article_item["reply_to"] is None
    assert article_item["replies"] == 0
    assert article_item["reply_preview"] == []

    # Direct unit test call without thread_prefix uses /@{username} default.
    conn = dbm.connect_existing(settings.db_file, readonly=True)
    client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file), readonly=True)
    try:
        tl = build_user_home_timeline(conn, client, account=alice, origin=PUBLIC_URL, limit=20, reader_account_id=None)
        unit_root = next(it for it in tl["items"] if it["id"] == str(root_note.public_id))
        assert unit_root["reply_preview"][0]["frame_url"].startswith(f"/@alice_home/posts/{root_note.public_id}/thread/")
    finally:
        client.close()
        conn.close()


def test_user_home_thread_404_visibility_rules(tmp_path: Path) -> None:
    """Thread and frame routes return 404 for non-actors, unknown/deleted notes, and private/hidden/withdrawn Articles."""
    settings, alice_id = _prepare(tmp_path, is_public=True)
    bob_id = _create_extra_actor(settings, public_id=555555555555, username="bob_other", display_name="Bob Other")
    shared_kb = get_kb_manager(settings).define_kb("Shared KB", account_id=1, is_personal=False, knowledge_type="real")

    # Find Alice's published Article public_id and create a Note.
    conn = dbm.connect_existing(settings.db_file)
    try:
        article_obj = federation_store.list_objects(conn, alice_id, limit=5)[0]
        # Suspended actor.
        conn.execute(
            "INSERT INTO accounts (public_id, username, role, status, display_name, created_at, updated_at) "
            "VALUES (666666666666, 'suspended_user', 'member', 'suspended', 'Suspended', 100.0, 100.0)"
        )
        conn.commit()
    finally:
        conn.close()

    alice_note = _create_note(settings, account_id=alice_id, content_text="Visible note")
    deleted_note = _create_note(settings, account_id=alice_id, content_text="Deleted note")
    bob_note = _create_note(settings, account_id=bob_id, content_text="Bob note")
    client = client_db.connect_client_db(client_db.client_db_path(settings.db_file))
    try:
        notes_store.mark_note_deleted(client, deleted_note.public_id, now=1700002000.0)
        client.commit()
    finally:
        client.close()

    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    with TestClient(app, base_url=PUBLIC_URL) as tc:
        # Non-actor / unknown user / shared KB / bad post_id / other actor's post / deleted note.
        assert tc.get(f"/@suspended_user/posts/{alice_note.public_id}/thread").status_code == 404
        assert tc.get(f"/@nobody/posts/{alice_note.public_id}/thread").status_code == 404
        assert tc.get(f"/kb/{shared_kb.number}/posts/{alice_note.public_id}/thread").status_code == 404
        assert tc.get("/@alice_home/posts/not-an-id/thread").status_code == 404
        assert tc.get("/@alice_home/posts/0123/thread").status_code == 404
        assert tc.get("/@alice_home/posts/99999999999999/thread").status_code == 404
        assert tc.get(f"/@alice_home/posts/{bob_note.public_id}/thread").status_code == 404
        assert tc.get(f"/@alice_home/posts/{deleted_note.public_id}/thread").status_code == 404
        assert tc.get(f"/@alice_home/posts/{deleted_note.public_id}/thread/{'a' * 16}").status_code == 404

        # Article visible while KB public, document visible, not withdrawn.
        assert tc.get(f"/@alice_home/posts/{article_obj.public_id}/thread").status_code == 200
        assert tc.head(f"/@alice_home/posts/{article_obj.public_id}/thread").status_code == 200

        # Private personal KB -> Article thread 404, Note thread still 200.
        conn = dbm.connect_existing(settings.db_file)
        try:
            conn.execute("UPDATE knowledge_bases SET is_public=0 WHERE id=?", (article_obj.kb_id,))
            conn.commit()
        finally:
            conn.close()
        assert tc.get(f"/@alice_home/posts/{article_obj.public_id}/thread").status_code == 404
        assert tc.get(f"/@alice_home/posts/{alice_note.public_id}/thread").status_code == 200

        # Restore KB public, hide document -> Article thread 404.
        conn = dbm.connect_existing(settings.db_file)
        try:
            conn.execute("UPDATE knowledge_bases SET is_public=1 WHERE id=?", (article_obj.kb_id,))
            conn.execute("UPDATE documents SET hidden=1 WHERE id=?", (article_obj.document_id,))
            conn.commit()
        finally:
            conn.close()
        assert tc.get(f"/@alice_home/posts/{article_obj.public_id}/thread").status_code == 404

        # Unhide document, withdraw object -> Article thread 404.
        conn = dbm.connect_existing(settings.db_file)
        try:
            conn.execute("UPDATE documents SET hidden=0 WHERE id=?", (article_obj.document_id,))
            federation_store.withdraw_object(conn, article_obj, now=time.time())
            conn.commit()
        finally:
            conn.close()
        assert tc.get(f"/@alice_home/posts/{article_obj.public_id}/thread").status_code == 404


def test_user_home_thread_dfs_ancestors_moderation_refresh_actions_and_frame(tmp_path: Path) -> None:
    """Thread endpoint returns DFS replies, oldest-first ancestors (capped at 16, stopping on unavailable), moderation visibility, B2 refresh, actions, and sandboxed frames."""
    settings, alice_id = _prepare(tmp_path)
    bob_id = _create_extra_actor(settings, public_id=777777777777, username="bob_reader", display_name="Bob Reader")
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))

    old_now = time.time() - 3600.0
    conn = dbm.connect_existing(settings.db_file)
    try:
        conn.execute(
            "INSERT INTO federation_known_servers (domain, source, created_at, software_name) VALUES ('claire.node.test', 'admin', ?, 'claire-bible')",
            (old_now,),
        )
        conn.commit()
    finally:
        conn.close()

    # Create own root note -> Alice reply (with 17 remote ancestors chain!) -> wait: test 16-level cap and unavailable stop separately.
    own_grandparent = _create_note(settings, account_id=alice_id, content_text="Own grandparent", now=old_now - 500)
    own_grandparent_iri = f"{PUBLIC_URL}/ap/objects/{own_grandparent.public_id}"
    focus_note = _create_note(
        settings,
        account_id=alice_id,
        content_text="Focus post",
        in_reply_to_iri="https://claire.node.test/ap/objects/p1",
        now=old_now - 100,
    )
    focus_iri = f"{PUBLIC_URL}/ap/objects/{focus_note.public_id}"

    # Own continuation + Bob local reply to continuation.
    alice_cont = _create_note(settings, account_id=alice_id, content_text="Alice continuation", in_reply_to_iri=focus_iri, now=old_now - 80)
    alice_cont_iri = f"{PUBLIC_URL}/ap/objects/{alice_cont.public_id}"
    bob_on_cont = _create_note(settings, account_id=bob_id, content_text="Bob on continuation", in_reply_to_iri=alice_cont_iri, now=old_now - 70)

    # Fresh note (< 5 min old) should NOT start fetch.
    fresh_note = _create_note(settings, account_id=alice_id, content_text="Fresh note", now=time.time() - 30.0)

    client = client_db.connect_client_db(client_db.client_db_path(settings.db_file))
    try:
        # Ancestor chain: missing_gp <- own_grandparent <- p2 (remote) <- p1 (claire) <- focus_note
        p1 = _opinion_payload(
            object_iri=focus_iri,
            iri="https://claire.node.test/ap/objects/p1",
            in_reply_to="https://remote.example/notes/p2",
            author_iri="https://claire.node.test/ap/actors/9",
            author_name="Claire Ancestor",
            author_handle="@anc@claire.node.test",
            content_html="<p>Parent 1</p>",
            published_at=old_now - 200,
            role="ancestor",
        )
        p2 = _opinion_payload(
            object_iri=focus_iri,
            iri="https://remote.example/notes/p2",
            in_reply_to=own_grandparent_iri,
            author_iri="https://remote.example/users/anc2",
            author_name="Remote Ancestor",
            author_handle="@anc2@remote.example",
            content_html="<p>Parent 2</p>",
            published_at=old_now - 300,
            role="ancestor",
        )
        # Update own_grandparent to point to an unavailable remote post.
        client.execute("UPDATE federation_notes SET in_reply_to_iri=? WHERE public_id=?", ("https://remote.example/notes/missing-root", own_grandparent.public_id))

        # Replies tree:
        # r1 (t=10) -> r1a (t=20), r1b (t=30)
        # r_hidden (t=12) -> r_hidden_child (t=25)
        # alice_cont (t=-80, earlier!) -> bob_on_cont (t=-70)
        # r2 (t=40)
        r1 = _opinion_payload(
            object_iri=focus_iri,
            iri="https://remote.example/notes/r1",
            in_reply_to=focus_iri,
            author_iri="https://remote.example/users/r1",
            author_name="R1",
            author_handle="@r1@remote.example",
            content_html='<p><a class="u-url mention" href="https://127.0.0.1:8766/ap/actors/1">@alice_home</a></p><p>R1 <a href="https://example.org/link">link</a><script>alert(1)</script></p>',
            published_at=old_now + 10,
            attachments=[{"url": "https://remote.example/img.png", "media_type": "image/png", "name": "Chart"}, {"url": "javascript:alert(2)", "media_type": None, "name": None}],
            summary="CW",
            sensitive=True,
        )
        r1a = _opinion_payload(
            object_iri=focus_iri,
            iri="https://remote.example/notes/r1a",
            in_reply_to="https://remote.example/notes/r1",
            author_iri="https://remote.example/users/r1a",
            author_name="R1A",
            author_handle="@r1a@remote.example",
            content_html="<p>Child A</p>",
            published_at=old_now + 20,
        )
        r1b = _opinion_payload(
            object_iri=focus_iri,
            iri="https://remote.example/notes/r1b",
            in_reply_to="https://remote.example/notes/r1",
            author_iri="https://remote.example/users/r1b",
            author_name="R1B",
            author_handle="@r1b@remote.example",
            content_html="<p>Child B</p>",
            published_at=old_now + 30,
        )
        r_hidden = _opinion_payload(
            object_iri=focus_iri,
            iri="https://remote.example/notes/rhidden",
            in_reply_to=focus_iri,
            author_iri="https://remote.example/users/rh",
            author_name="HiddenUser",
            author_handle="@rh@remote.example",
            content_html="<p>Hidden content</p>",
            published_at=old_now + 12,
        )
        r_hidden_child = _opinion_payload(
            object_iri=focus_iri,
            iri="https://remote.example/notes/rhidden-child",
            in_reply_to="https://remote.example/notes/rhidden",
            author_iri="https://remote.example/users/rhc",
            author_name="VisibleChild",
            author_handle="@rhc@remote.example",
            content_html="<p>Visible child of hidden</p>",
            published_at=old_now + 25,
        )
        r2 = _opinion_payload(
            object_iri=focus_iri,
            iri="https://claire.node.test/ap/objects/r2",
            in_reply_to=focus_iri,
            author_iri="https://claire.node.test/ap/actors/22",
            author_name="Claire R2",
            author_handle="@r2@claire.node.test",
            content_html="<p>Second branch</p>",
            published_at=old_now + 40,
        )
        q1 = _opinion_payload(
            object_iri=focus_iri,
            iri="https://remote.example/notes/q1",
            in_reply_to=None,
            author_iri="https://remote.example/users/q1",
            author_name="Q1",
            author_handle="@q1@remote.example",
            content_html="<p>Quote</p>",
            published_at=old_now + 50,
            quote=focus_iri,
        )
        opinions_store.store_objects(client, focus_iri, [p1, p2, r1, r1a, r1b, r_hidden, r_hidden_child, r2, q1], quoting=set(), delivered=set(), now=old_now)
        opinions_store.hide(client, focus_iri, r_hidden["object_iri"], hidden_by=alice_id, hidden=True, now=old_now)

        # Give focus_note a reaction and a Bob timeline item state for r1.
        client_store.add_object_reaction(client, object_public_id=focus_note.public_id, account_id=alice_id, kind="like", actor_iri="https://remote.example/users/fan", activity_iri="https://remote.example/act/1", now=old_now)
        client_store.upsert_timeline_item(
            client,
            account_id=bob_id,
            item={
                "object_iri": r1["object_iri"],
                "url": r1["url"],
                "type": "Note",
                "author": r1["author"],
                "name": None,
                "summary": None,
                "sensitive": False,
                "content_html": r1["content_html"],
                "language": "en",
                "attachments": [],
                "context": None,
                "in_reply_to": focus_iri,
                "quote": None,
                "published_at": old_now + 10,
                "updated_at": None,
            },
            announced_by=None,
            in_timeline=False,
            now=old_now,
        )
        client.execute("UPDATE federation_timeline_items SET favourited=1 WHERE account_id=? AND object_iri=?", (bob_id, r1["object_iri"]))
        client.commit()
    finally:
        client.close()

    alice_hdrs = _hdrs(_session(settings, alice_id))
    bob_hdrs = _hdrs(_session(settings, bob_id))
    admin_hdrs = _hdrs(_session(settings, 1))

    with TestClient(app, base_url=PUBLIC_URL) as tc:
        # Anonymous visitor view.
        anon_res = tc.get(f"/@alice_home/posts/{focus_note.public_id}/thread")
        assert anon_res.status_code == 200
        assert anon_res.headers["cache-control"] == "private, no-store"
        # JSON is a compressible type: the compression middleware adds ``Accept-Encoding`` at the end of ``Vary``.
        assert anon_res.headers["vary"] == "Cookie, Accept-Encoding"
        assert anon_res.headers["x-robots-tag"] == "noindex, nofollow"
        anon_data = anon_res.json()

        # Ancestors oldest-first: unavailable missing-root -> own_grandparent -> p2 -> p1.
        assert [a.get("state") for a in anon_data["ancestors"]] == ["unavailable", "available", "available", "available"]
        assert [a["iri"] for a in anon_data["ancestors"]] == [
            "https://remote.example/notes/missing-root",
            own_grandparent_iri,
            "https://remote.example/notes/p2",
            "https://claire.node.test/ap/objects/p1",
        ]
        assert anon_data["ancestors"][1]["local"] is True
        assert anon_data["ancestors"][2]["origin_kind"] == "remote"
        assert anon_data["ancestors"][3]["origin_kind"] == "claire"

        # DFS order for non-moderator (hidden r_hidden omitted, its visible child promoted to root depth 0).
        anon_iris = [(r["iri"], r["depth"], r["own_continuation"]) for r in anon_data["replies"]]
        assert anon_iris == [
            (alice_cont_iri, 0, True),
            (f"{PUBLIC_URL}/ap/objects/{bob_on_cont.public_id}", 1, False),
            (r1["object_iri"], 0, False),
            (r1a["object_iri"], 1, False),
            (r1b["object_iri"], 1, False),
            (r_hidden_child["object_iri"], 0, False),
            (r2["object_iri"], 0, False),
        ]
        r1_entry = next(r for r in anon_data["replies"] if r["iri"] == r1["object_iri"])
        assert r1_entry["lead_mentions"] == [{"label": "@alice_home", "href": "https://127.0.0.1:8766/ap/actors/1"}]
        assert r1_entry["text"] == [[{"text": "R1 "}, {"text": "link", "href": "https://example.org/link"}]]
        assert r1_entry["attachments"] == 1
        assert r1_entry["summary"] == "CW"
        assert r1_entry["sensitive"] is True
        assert r1_entry["frame_url"] == f"/@alice_home/posts/{focus_note.public_id}/thread/{opinions_store.opinion_key(r1['object_iri'])}"

        assert anon_data["counts"] == {"replies": 7, "quotes": 1, "likes": 1, "shares": 0}
        assert anon_data["post"]["replies"] == 7
        assert anon_data["moderation"] is None
        assert anon_data["actions"] is None
        assert anon_data["refresh"]["status"] == "running"
        assert anon_data["refresh"]["retry"] == 3

        # Sandboxed frame fallback route for reply & ancestor, and 404 for hidden opinion.
        frame_ok = tc.get(r1_entry["frame_url"])
        assert frame_ok.status_code == 200
        csp = frame_ok.headers["content-security-policy"]
        assert "default-src 'none'" in csp and "sandbox allow-popups allow-popups-to-escape-sandbox" in csp and "frame-ancestors 'self'" in csp
        assert frame_ok.headers["x-frame-options"] == "SAMEORIGIN"
        assert frame_ok.headers["x-robots-tag"] == "noindex, nofollow"
        assert "<script" not in frame_ok.text and "javascript:" not in frame_ok.text
        assert "https://remote.example/img.png" in frame_ok.text

        p1_frame = tc.get(anon_data["ancestors"][3]["frame_url"])
        assert p1_frame.status_code == 200
        assert "Parent 1" in p1_frame.text

        hidden_key = opinions_store.opinion_key(r_hidden["object_iri"])
        assert tc.get(f"/@alice_home/posts/{focus_note.public_id}/thread/{hidden_key}").status_code == 404
        assert tc.get(f"/@alice_home/posts/{focus_note.public_id}/thread/nothex").status_code == 404

        # Signed-in non-owner actor (Bob): no moderation, no hidden replies, actions populated.
        bob_data = tc.get(f"/@alice_home/posts/{focus_note.public_id}/thread", headers=bob_hdrs).json()
        assert bob_data["moderation"] is None
        assert r_hidden["object_iri"] not in [r["iri"] for r in bob_data["replies"]]
        assert bob_data["actions"] == {
            "item_url": "/api/federation/opinions/item",
            "notes_url": "/api/federation/notes",
            "post": True,
            "author_handle": None,
            "liked": False,
            "states": {r1["object_iri"]: {"favourited": True, "boosted": False, "starred": False}},
        }

        # Owner (Alice) & Admin: moderation present, hidden reply included with r_hidden_child nested beneath it, counts still exclude hidden.
        for mod_hdrs, is_owner in ((alice_hdrs, True), (admin_hdrs, False)):
            mod_data = tc.get(f"/@alice_home/posts/{focus_note.public_id}/thread", headers=mod_hdrs).json()
            assert mod_data["moderation"] == {"url": "/api/federation/opinions/hide"}
            assert mod_data["counts"]["replies"] == 7
            assert mod_data["actions"]["post"] is (not is_owner)
            # Only the author gets the plain text of the own note, for the edit in the thread view.
            if is_owner:
                assert mod_data["actions"]["note"] == {"id": str(focus_note.public_id), "content": focus_note.content_text, "summary": focus_note.summary, "language": focus_note.language}
            else:
                assert "note" not in mod_data["actions"]
            mod_iris = [(r["iri"], r["depth"], r["hidden"]) for r in mod_data["replies"]]
            assert (r_hidden["object_iri"], 0, True) in mod_iris
            rh_idx = mod_iris.index((r_hidden["object_iri"], 0, True))
            assert mod_iris[rh_idx + 1] == (r_hidden_child["object_iri"], 1, False)

        # Fresh note (< 5 min) does not start a fetch -> refresh is None.
        fresh_data = tc.get(f"/@alice_home/posts/{fresh_note.public_id}/thread").json()
        assert fresh_data["refresh"] is None


def test_user_home_thread_16_ancestor_cap_and_direct_frame_helper(tmp_path: Path) -> None:
    """Ancestor chain stops at 16 levels and load_user_home_thread_frame filters hidden rows."""
    settings, alice_id = _prepare(tmp_path)
    old_now = time.time() - 3600.0
    note = _create_note(settings, account_id=alice_id, content_text="Deep child", in_reply_to_iri="https://remote.example/a/17", now=old_now)
    note_iri = f"{PUBLIC_URL}/ap/objects/{note.public_id}"

    client = client_db.connect_client_db(client_db.client_db_path(settings.db_file))
    try:
        ancs = [
            _opinion_payload(
                object_iri=note_iri,
                iri=f"https://remote.example/a/{i}",
                in_reply_to=f"https://remote.example/a/{i - 1}" if i > 1 else None,
                author_iri="https://remote.example/users/u",
                author_name="U",
                author_handle="@u@remote.example",
                content_html=f"<p>Ancestor {i}</p>",
                published_at=old_now - (200 - i),
                role="ancestor",
            )
            for i in range(1, 18)
        ]
        opinions_store.store_objects(client, note_iri, ancs, quoting=set(), delivered=set(), now=old_now)
        client.commit()
    finally:
        client.close()

    conn = dbm.connect_existing(settings.db_file, readonly=True)
    client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file))
    try:
        alice = accounts_store.AccountStore(conn).get(alice_id)
        thread = build_user_home_thread(conn, client, account=alice, post_id=note.public_id, origin=PUBLIC_URL, reader_account_id=None)
        assert thread is not None
        assert len(thread["ancestors"]) == 16
        assert thread["ancestors"][0]["iri"] == "https://remote.example/a/2"
        assert thread["ancestors"][-1]["iri"] == "https://remote.example/a/17"

        loaded = load_user_home_thread_frame(
            conn,
            client,
            account=alice,
            post_id=note.public_id,
            key=opinions_store.opinion_key("https://remote.example/a/17"),
            origin=PUBLIC_URL,
            reader_account_id=None,
        )
        assert loaded is not None and loaded.opinion_iri == "https://remote.example/a/17"
    finally:
        client.close()
        conn.close()


def test_user_home_thread_usercontent_frame_url_and_openapi_exclusions(tmp_path: Path) -> None:
    """Thread routes use usercontent frame URLs when configured, are public namespaced in ROUTE_POLICY, and are excluded from OpenAPI specs."""
    for method in ("GET", "HEAD"):
        for path in ("/posts/{post_id}/thread", "/posts/{post_id}/thread/{key}"):
            rule = security.ROUTE_POLICY[(method, path)]
            assert (rule.surface, rule.access, rule.capability) == ("namespaced", "public", "none")

    for spec in (build_v1_openapi_spec(), build_account_openapi_spec(), build_admin_openapi_spec()):
        paths = set(spec["paths"].keys())
        assert "/posts/{post_id}/thread" not in paths
        assert "/posts/{post_id}/thread/{key}" not in paths

    settings, alice_id = _prepare(tmp_path)
    uc_host = "127.0.0.1:8767"
    settings.usercontent_fqdn = uc_host
    old_now = time.time() - 3600.0
    note = _create_note(settings, account_id=alice_id, content_text="Usercontent frame host", now=old_now)
    note_iri = f"{PUBLIC_URL}/ap/objects/{note.public_id}"
    client = client_db.connect_client_db(client_db.client_db_path(settings.db_file))
    try:
        r1 = _opinion_payload(
            object_iri=note_iri,
            iri="https://remote.example/notes/uc-1",
            in_reply_to=note_iri,
            author_iri="https://remote.example/users/uc",
            author_name="UC",
            author_handle="@uc@remote.example",
            content_html="<p>Remote reply</p>",
            published_at=old_now + 10,
        )
        opinions_store.store_objects(client, note_iri, [r1], quoting=set(), delivered=set(), now=old_now)
        client.commit()
    finally:
        client.close()

    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    with TestClient(app, base_url=PUBLIC_URL) as tc:
        thread = tc.get(f"/@alice_home/posts/{note.public_id}/thread").json()
        assert thread["replies"][0]["frame_url"].startswith(f"http://{uc_host}/render/opinion/")
        tl = tc.get("/@alice_home/home-timeline?limit=20").json()
        tl_note = next(it for it in tl["items"] if it["id"] == str(note.public_id))
        assert tl_note["reply_preview"][0]["frame_url"].startswith(f"http://{uc_host}/render/opinion/")


def test_limit_hides_the_replies_of_the_domain_on_the_user_home_from_a_reader_that_does_not_follow_the_author(tmp_path: Path) -> None:
    """The severity ``limit`` (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 8.3) on the public User Home: the thread, its counts, the frame route, the timeline, and the opinion count of an account."""
    from claire.federation import moderation

    settings, alice_id = _prepare(tmp_path)
    bob_id = _create_extra_actor(settings, public_id=444444444445, username="bob_reader", display_name="Bob Reader")
    old_now = time.time() - 3600.0
    note = _create_note(settings, account_id=alice_id, content_text="Root", now=old_now)
    note_iri = f"{PUBLIC_URL}/ap/objects/{note.public_id}"
    limited_actor = "https://sub.limited.example/users/fan"
    limited = _opinion_payload(object_iri=note_iri, iri="https://sub.limited.example/notes/1", in_reply_to=note_iri, author_iri=limited_actor, author_name="Fan", author_handle="@fan@sub.limited.example", content_html="<p>Limited</p>", published_at=old_now + 1)
    other = _opinion_payload(object_iri=note_iri, iri="https://other.example/notes/1", in_reply_to=note_iri, author_iri="https://other.example/users/x", author_name="X", author_handle="@x@other.example", content_html="<p>Other</p>", published_at=old_now + 2)
    client = client_db.connect_client_db(client_db.client_db_path(settings.db_file))
    try:
        opinions_store.store_objects(client, note_iri, [limited, other], quoting=set(), delivered=set(), now=old_now)
        following, _new = client_store.add_following(client, account_id=bob_id, request="@fan@sub.limited.example", now=old_now)
        client_store.resolve_following(client, following.id, actor_iri=limited_actor, actor_type="Person", inbox_iri=f"{limited_actor}/inbox", shared_inbox_iri=None, display_name="Fan", now=old_now)
        client_store.set_following_state(client, following.id, "accepted", now=old_now)
        client.commit()
    finally:
        client.close()
    conn = dbm.connect_existing(settings.db_file)
    try:
        federation_store.set_moderation_rule(conn, "limited.example", severity="limit", reject_media=False, reject_reports=False, obfuscate=False, note="", public_comment="", by=1, now=old_now)
        conn.commit()
    finally:
        conn.close()
    limited_key = opinions_store.opinion_key(limited["object_iri"])

    conn = dbm.connect_existing(settings.db_file, readonly=True)
    client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file))
    try:
        alice = accounts_store.AccountStore(conn).get(alice_id)
        for reader, expected in ((None, [other["object_iri"]]), (alice_id, [other["object_iri"]]), (bob_id, [limited["object_iri"], other["object_iri"]])):
            thread = build_user_home_thread(conn, client, account=alice, post_id=note.public_id, origin=PUBLIC_URL, reader_account_id=reader)
            assert thread is not None
            assert [r["iri"] for r in thread["replies"]] == expected, reader
            assert thread["counts"]["replies"] == len(expected)
            timeline = build_user_home_timeline(conn, client, account=alice, origin=PUBLIC_URL, limit=20, reader_account_id=reader)
            item = next(i for i in timeline["items"] if int(i["id"]) == note.public_id)
            assert item["replies"] == len(expected)
            frame = load_user_home_thread_frame(conn, client, account=alice, post_id=note.public_id, key=limited_key, origin=PUBLIC_URL, reader_account_id=reader)
            assert (frame is not None) == (limited["object_iri"] in expected)
            # The count of the opinions of an account does not count an opinion that the account does not see.
            counted = opinions_store.count_visible_opinions(client, [note.public_id], origin=PUBLIC_URL, hides_author=lambda author, r=reader: moderation.limit_hides(conn, client, account_id=r, author_iri=author))
            assert counted == {note.public_id: len(expected)}
    finally:
        client.close()
        conn.close()

    # The public routes: a reader that is not signed in gets no reply and no frame of the limited author; a reader that follows the author gets both.
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    with TestClient(app, base_url=PUBLIC_URL) as tc:
        anon = tc.get(f"/@alice_home/posts/{note.public_id}/thread").json()
        assert [r["iri"] for r in anon["replies"]] == [other["object_iri"]] and anon["counts"]["replies"] == 1
        assert tc.get(f"/@alice_home/posts/{note.public_id}/thread/{limited_key}").status_code == 404
        bob_hdrs = _hdrs(_session(settings, bob_id))
        assert tc.get(f"/@alice_home/posts/{note.public_id}/thread", headers=bob_hdrs).json()["counts"]["replies"] == 2
        assert tc.get(f"/@alice_home/posts/{note.public_id}/thread/{limited_key}", headers=bob_hdrs).status_code == 200


def test_article_card_and_own_article_parent_have_the_content_language_of_the_object(tmp_path: Path) -> None:
    """The Article card of the timeline, the Article post of a thread, and the own Article as the parent of a note have the content language of the published object (contract 1.27)."""
    settings, alice_id = _prepare(tmp_path)
    conn = dbm.connect_existing(settings.db_file)
    try:
        conn.execute("UPDATE documents SET lang='en' WHERE id='doc-uh-1'")
        conn.commit()
        article_id = federation_store.list_objects(conn, alice_id, limit=1)[0].public_id
    finally:
        conn.close()
    reply = _create_note(settings, account_id=alice_id, content_text="More on the article", in_reply_to_iri=f"{PUBLIC_URL}/ap/objects/{article_id}")

    def _languages() -> tuple[str | None, str | None, str | None]:
        conn = dbm.connect_existing(settings.db_file, readonly=True)
        client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file))
        try:
            alice = accounts_store.AccountStore(conn).get(alice_id)
            timeline = build_user_home_timeline(conn, client, account=alice, origin=PUBLIC_URL, limit=20, reader_account_id=None)
            card = next(item for item in timeline["items"] if item["kind"] == "Article")
            article_thread = build_user_home_thread(conn, client, account=alice, post_id=article_id, origin=PUBLIC_URL, reader_account_id=None)
            reply_thread = build_user_home_thread(conn, client, account=alice, post_id=reply.public_id, origin=PUBLIC_URL, reader_account_id=None)
            assert article_thread is not None and reply_thread is not None
            [parent] = reply_thread["ancestors"]
            assert parent["iri"] == f"{PUBLIC_URL}/ap/objects/{article_id}"
            return card["language"], article_thread["post"]["language"], parent["language"]
        finally:
            client.close()
            conn.close()

    # Without a summary the text of the card is the title of the document: the language of the document.
    assert _languages() == ("en", "en", "en")
    # With a summary the text of the card is the summary.
    conn = dbm.connect_existing(settings.db_file)
    try:
        kb_id = conn.execute("SELECT kb_id FROM documents WHERE id='doc-uh-1'").fetchone()[0]
        conn.execute("INSERT INTO extractions (kb_id, document_id, provider, model, prompt_version, raw_response, created_at) VALUES (?, 'doc-uh-1', 'gemini', 'm', 'v1', ?, 1.0)", (kb_id, json.dumps({"summary": "한국어 초록."})))
        conn.commit()
    finally:
        conn.close()
    assert _languages() == ("ko", "ko", "ko")
