"""Unit and HTTP integration tests for client.db v27 lists, saved social views, type-filtered timelines, social BFF wrappers, and Mastodon API list/tag parity."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
from starlette.testclient import TestClient

from claire.api import server as api_server
from claire.core.config import Settings
from claire.federation import server_purge
from claire.store import accounts as accounts_store
from claire.store import client_db
from claire.store import db as dbm
from claire.store import federation as federation_store
from claire.store import federation_actors as actors_store
from claire.store import federation_client as client_store
from claire.store import federation_lists as lists_store
from claire.store import federation_notes as notes_store
from claire.store import federation_polls as polls_store
from claire.store import federation_quotes as quotes_store
from claire.store import mastodon_api as mastodon_store
from claire.store.knowledge_base import get_kb_manager
from tests.test_user_home_ap import _isolate  # noqa: F401

PUBLIC_URL = "http://127.0.0.1:8766"
HANDLE_HOST = "127.0.0.1:8766"
ALICE_PUBLIC_ID = 916412345678901234
BOB_PUBLIC_ID = 916412345678901235
CAROL_IRI = "https://remote.example/users/carol"
DAN_IRI = "https://other.example/users/dan"
EVE_IRI = "https://remote.example/users/eve"


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        CLAIRE_DB_PATH=str(tmp_path / "claire.db"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN=HANDLE_HOST,
    )


def _app(settings: Settings):
    return api_server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))


def _prepare(tmp_path: Path) -> tuple[Settings, int, int, str, str]:
    settings = _settings(tmp_path)
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        store = accounts_store.AccountStore(conn)
        store.complete_setup(1, username="admin_root", display_name="Admin Root")
        store.set_setting("mode", "network", updated_by=1)
        now = time.time()
        c_alice = conn.execute(
            "INSERT INTO accounts (public_id, username, role, status, display_name, summary, profile_public, created_at, activated_at, updated_at) VALUES (?, 'alice', 'member', 'active', 'Alice', 'Alice bio', 1, ?, ?, ?)",
            (ALICE_PUBLIC_ID, now, now, now),
        )
        c_bob = conn.execute(
            "INSERT INTO accounts (public_id, username, role, status, display_name, summary, profile_public, created_at, activated_at, updated_at) VALUES (?, 'bob', 'member', 'active', 'Bob', 'Bob bio', 1, ?, ?, ?)",
            (BOB_PUBLIC_ID, now, now, now),
        )
        alice_id = int(c_alice.lastrowid or 0)
        bob_id = int(c_bob.lastrowid or 0)
        alice_tok = accounts_store.create_account_session(conn, account_id=alice_id, scope="owner", now=now)
        bob_tok = accounts_store.create_account_session(conn, account_id=bob_id, scope="owner", now=now)
        conn.commit()
    finally:
        conn.close()
    kb_mgr = get_kb_manager(settings)
    a_kb = kb_mgr.define_kb("Alice KB", account_id=alice_id, is_personal=True)
    b_kb = kb_mgr.define_kb("Bob KB", account_id=bob_id, is_personal=True)
    conn = dbm.connect_existing(settings.db_file)
    try:
        conn.execute("UPDATE knowledge_bases SET is_public=1 WHERE id IN (?, ?)", (a_kb.id, b_kb.id))
        conn.commit()
    finally:
        conn.close()
    client_db.connect_client_db(client_db.client_db_path(settings.db_file)).close()
    return settings, alice_id, bob_id, alice_tok, bob_tok


def _cookie_headers(token: str) -> dict[str, str]:
    return {"Cookie": f"claire_session={token}", "Origin": PUBLIC_URL}


def _mastodon_token(settings: Settings, account_id: int, scope: str = "read write follow") -> str:
    conn = dbm.connect_existing(settings.db_file)
    try:
        reg = dbm.register_oauth_application(conn, "ListClient", ["https://client.example/cb"], scopes=scope, website=None)
        tok = dbm.create_oauth_application_token(
            conn,
            reg["client_id"],
            scope,
            client_name="ListClient",
            resource=f"{PUBLIC_URL}/api/mastodon",
            account_id=account_id,
            token_family_id=f"fam-{account_id}-{time.time_ns()}",
        )
        conn.commit()
        return str(tok)
    finally:
        conn.close()


def _seed_timeline_item(
    client: sqlite3.Connection,
    account_id: int,
    *,
    object_iri: str,
    author_iri: str,
    author_handle: str = "@carol@remote.example",
    author_name: str = "Carol",
    object_type: str = "Note",
    content_html: str = "<p>Hello</p>",
    attachments: list[dict] | None = None,
    poll: dict | None = None,
    in_reply_to: str | None = None,
    announced_by: dict | None = None,
    quote: str | None = None,
    visibility: str = "public",
    direct_recipients: list[str] | None = None,
    tags: list[str] | None = None,
    mention: bool = False,
    in_timeline: bool = True,
    published_at: float | None = None,
    now: float = 1800000000.0,
) -> int:
    item = {
        "object_iri": object_iri,
        "url": object_iri,
        "type": object_type,
        "author": {"iri": author_iri, "name": author_name, "handle": author_handle},
        "name": "Article Title" if object_type == "Article" else None,
        "summary": None,
        "sensitive": False,
        "content_html": content_html,
        "language": "en",
        "attachments": attachments or [],
        "context": None,
        "in_reply_to": in_reply_to,
        "quote": quote,
        "quote_authorized": None,
        "published_at": published_at if published_at is not None else now,
        "updated_at": None,
        "poll": poll,
        "visibility": visibility,
        "target_kb_iri": f"{PUBLIC_URL}/ap/kb/1" if visibility == "kb" else None,
        "direct_recipients": direct_recipients or [],
        **({"tags": tags} if tags is not None else {}),
    }
    client_store.upsert_timeline_item(client, account_id=account_id, item=item, announced_by=announced_by, in_timeline=in_timeline, now=now, mention=mention)
    row = client.execute("SELECT id FROM federation_timeline_items WHERE account_id=? AND object_iri=?", (account_id, object_iri)).fetchone()
    assert row is not None
    return int(row[0])


def test_client_db_v27_upgrade_backfill_purge_and_server_purge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """I/O: v26 -> v27 migration is idempotent, backfills tags_json from notes and HTML hashtags, and purges cleanly on account and server purge."""
    settings, alice_id, _bob_id, _alice_tok, _bob_tok = _prepare(tmp_path)
    cpath = client_db.client_db_path(settings.db_file)
    cpath.unlink(missing_ok=True)

    with monkeypatch.context() as m:
        m.setattr(client_db, "CLIENT_SCHEMA_VERSION", 26)
        m.setattr(client_db, "_migrate_v27", lambda c: None)
        c_old = client_db.connect_client_db(cpath)
        try:
            c_old.execute("ALTER TABLE federation_timeline_items DROP COLUMN tags_json")
            c_old.execute(
                "INSERT INTO federation_notes (public_id, account_id, content_text, content_html, tags_json, published_at, updated_at, visibility) VALUES (701, ?, '#Science note', '<p>#Science</p>', ?, 100.0, 100.0, 'public')",
                (alice_id, json.dumps(["Science"])),
            )
            c_old.execute(
                "INSERT INTO federation_timeline_items (account_id, object_iri, object_type, author_iri, author_json, content_html, received_at) VALUES (?, ?, 'Note', ?, '{}', '<p>Own note</p>', 100.0)",
                (alice_id, f"{PUBLIC_URL}/ap/objects/701", f"{PUBLIC_URL}/ap/actors/{ALICE_PUBLIC_ID}"),
            )
            c_old.execute(
                "INSERT INTO federation_timeline_items (account_id, object_iri, object_type, author_iri, author_json, content_html, received_at) VALUES (?, ?, 'Note', ?, '{}', '<p>Hi <a href=\"https://remote.example/tags/ai\" class=\"mention hashtag\" rel=\"tag\">#<span>AI</span></a> <a href=\"https://remote.example/u/x\" rel=\"nofollow\">#notatag</a></p>', 101.0)",
                (alice_id, "https://remote.example/notes/1", CAROL_IRI),
            )
            c_old.commit()
        finally:
            c_old.close()

    for _ in range(2):
        c_new = client_db.connect_client_db(cpath)
        try:
            assert client_db.stored_client_version(c_new) == client_db.CLIENT_SCHEMA_VERSION == 27
            tables = {str(r[0]) for r in c_new.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert {"federation_lists", "federation_list_members", "federation_saved_views"} <= tables
            own_tags = json.loads(c_new.execute("SELECT tags_json FROM federation_timeline_items WHERE object_iri=?", (f"{PUBLIC_URL}/ap/objects/701",)).fetchone()[0])
            remote_tags = json.loads(c_new.execute("SELECT tags_json FROM federation_timeline_items WHERE object_iri=?", ("https://remote.example/notes/1",)).fetchone()[0])
            assert own_tags == ["science"]
            assert remote_tags == ["ai"]
        finally:
            c_new.close()

    # Verify server_purge cleans remote.example list members & actor saved views while keeping other.example.
    c_conn = dbm.connect_existing(settings.db_file)
    cl_conn = client_db.connect_client_existing(cpath)
    try:
        lst = lists_store.create_list(cl_conn, account_id=alice_id, title="Researchers", now=200.0)
        lists_store.add_list_members(cl_conn, alice_id, lst.id, [CAROL_IRI, DAN_IRI], now=200.0)
        lists_store.create_saved_view(cl_conn, account_id=alice_id, title="Carol", view_kind="actor", config={"actor_iri": CAROL_IRI}, now=200.0)
        lists_store.create_saved_view(cl_conn, account_id=alice_id, title="Dan", view_kind="actor", config={"actor_iri": DAN_IRI}, now=200.0)
        lists_store.create_saved_view(cl_conn, account_id=alice_id, title="AI Tag", view_kind="tag", config={"tag": "ai"}, now=200.0)
        cl_conn.commit()

        server_purge.suspend_cleanup(c_conn, cl_conn, "remote.example", now=300.0)
        cl_conn.commit()
        c_conn.commit()
        assert lists_store.list_member_iris(cl_conn, alice_id, lst.id) == [DAN_IRI]
        remaining_views = [v.title for v in lists_store.list_saved_views(cl_conn, alice_id)]
        assert remaining_views == ["Dan", "AI Tag"]

        # Verify account purge deletes all remaining list and saved view rows for alice.
        client_db.purge_account(cl_conn, alice_id)
        cl_conn.commit()
        assert lists_store.list_lists(cl_conn, alice_id) == []
        assert lists_store.list_saved_views(cl_conn, alice_id) == []
        assert cl_conn.execute("SELECT COUNT(*) FROM federation_list_members WHERE account_id=?", (alice_id,)).fetchone()[0] == 0
    finally:
        cl_conn.close()
        c_conn.close()


def test_user_home_profile_and_timeline_types_and_visitor_zero_leakage(tmp_path: Path) -> None:
    """Public User Home profile and timeline expose media, polls, pinned, tags, and type filters while never leaking non-public notes or owner poll votes to visitors."""
    settings, alice_id, _bob_id, alice_tok, _bob_tok = _prepare(tmp_path)
    now = time.time()
    client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file))
    try:
        alice_actor = f"{PUBLIC_URL}/ap/actors/{ALICE_PUBLIC_ID}"
        # Insert deterministic public_id notes across public, unlisted, followers, direct, and kb audiences.
        client.execute(
            "INSERT INTO federation_notes (public_id, account_id, content_text, content_html, tags_json, published_at, updated_at, visibility, pinned_at) VALUES (801, ?, 'Pinned #AI post', '<p>Pinned #AI post</p>', ?, ?, ?, 'public', ?)",
            (alice_id, json.dumps(["AI"]), now - 50, now - 50, now - 45),
        )
        client.execute(
            "INSERT INTO federation_notes (public_id, account_id, content_text, content_html, tags_json, attachments_json, published_at, updated_at, visibility) VALUES (802, ?, 'Photo #AI #Art', '<p>Photo #AI #Art</p>', ?, ?, ?, ?, 'public')",
            (
                alice_id,
                json.dumps(["AI", "Art"]),
                json.dumps([{"id": "m1", "kind": "image", "url": f"{PUBLIC_URL}/media/federation/m1", "media_type": "image/png", "name": "Alt", "width": 100, "height": 100}]),
                now - 40,
                now - 40,
            ),
        )
        client.execute(
            "INSERT INTO federation_notes (public_id, account_id, content_text, content_html, poll_json, published_at, updated_at, visibility) VALUES (803, ?, 'Pick one?', '<p>Pick one?</p>', ?, ?, ?, 'public')",
            (
                alice_id,
                json.dumps({"multiple": False, "closed_at": now + 3600, "options": [{"title": "Yes", "votes_count": 0}, {"title": "No", "votes_count": 0}]}),
                now - 30,
                now - 30,
            ),
        )
        client.execute(
            "INSERT INTO federation_poll_votes (account_id, note_public_id, object_iri, voter_iri, option_index, created_at) VALUES (?, 803, ?, ?, 0, ?)",
            (alice_id, f"{PUBLIC_URL}/ap/objects/803", alice_actor, now - 25),
        )
        client.execute(
            "INSERT INTO federation_notes (public_id, account_id, in_reply_to_iri, content_text, content_html, tags_json, quote_of_iri, quote_author_iri, quote_state, published_at, updated_at, visibility) VALUES (804, ?, 'https://remote.example/notes/parent', 'Unlisted reply #UnlistedOnly', '<p>Unlisted reply #UnlistedOnly</p>', ?, 'https://remote.example/notes/quoted', ?, 'approved', ?, ?, 'unlisted')",
            (alice_id, json.dumps(["UnlistedOnly"]), CAROL_IRI, now - 20, now - 20),
        )
        for pid, vis, tag in ((805, "followers", "SecretFollowers"), (806, "direct", "SecretDM"), (807, "kb", "SecretKB")):
            client.execute(
                "INSERT INTO federation_notes (public_id, account_id, content_text, content_html, tags_json, published_at, updated_at, visibility, target_kb_iri, direct_recipients_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    pid,
                    alice_id,
                    f"Secret #{tag}",
                    f"<p>Secret #{tag}</p>",
                    json.dumps([tag]),
                    now - 10,
                    now - 10,
                    vis,
                    f"{PUBLIC_URL}/ap/kb/1" if vis == "kb" else None,
                    json.dumps([CAROL_IRI] if vis == "direct" else []),
                ),
            )
        client.commit()
    finally:
        client.close()

    with TestClient(_app(settings), base_url=PUBLIC_URL) as tc:
        # Profile includes pinned_count and public-only featured_tags.
        prof = tc.get("/@alice/home-profile").json()
        assert prof["actor"]["pinned_count"] == 1
        assert prof["actor"]["featured_tags"] == [{"name": "ai", "count": 2}, {"name": "art", "count": 1}]

        # Visitor sees all 4 public/unlisted notes, zero non-public notes, media/poll/pinned/visibility fields, and NO owner own_votes.
        visitor_all = tc.get("/@alice/home-timeline").json()
        assert [item["id"] for item in visitor_all["items"]] == ["804", "803", "802", "801"]
        by_id = {item["id"]: item for item in visitor_all["items"]}
        assert by_id["801"]["pinned"] is True and by_id["801"]["pinned_at"] is not None and by_id["801"]["visibility"] == "public"
        assert by_id["802"]["media"][0]["url"] == f"{PUBLIC_URL}/media/federation/m1"
        assert by_id["803"]["poll"]["options"][0]["votes_count"] == 1
        assert by_id["803"]["poll"]["own_votes"] == []
        assert by_id["804"]["visibility"] == "unlisted"

        # Owner viewing own /@alice/home-timeline DOES see own_votes on the poll.
        owner_poll = tc.get("/@alice/home-timeline?kind=poll", headers=_cookie_headers(alice_tok)).json()
        assert [item["id"] for item in owner_poll["items"]] == ["803"]
        assert owner_poll["items"][0]["poll"]["own_votes"] == [0]

        # Type and facet filters on /@alice/home-timeline.
        assert [i["id"] for i in tc.get("/@alice/home-timeline?kind=pinned").json()["items"]] == ["801"]
        assert [i["id"] for i in tc.get("/@alice/home-timeline?kind=media").json()["items"]] == ["802"]
        assert [i["id"] for i in tc.get("/@alice/home-timeline?kind=reply").json()["items"]] == ["804"]
        assert [i["id"] for i in tc.get("/@alice/home-timeline?kind=quote").json()["items"]] == ["804"]
        assert [i["id"] for i in tc.get("/@alice/home-timeline?kind=all&exclude_replies=1").json()["items"]] == ["803", "802", "801"]
        assert [i["id"] for i in tc.get("/@alice/home-timeline?tag=ai").json()["items"]] == ["802", "801"]
        assert tc.get("/@alice/home-timeline?tag=SecretFollowers").json()["items"] == []
        assert tc.get("/@alice/home-timeline?kind=bogus").status_code == 400
        assert tc.get("/@alice/home-timeline?exclude_replies=2").status_code == 400


def test_bff_lists_saved_views_type_timelines_conversations_activity_and_markers(tmp_path: Path) -> None:
    """HTTP contract: Lists CRUD + membership + replies_policy + exclusive Home filter, saved social views, composable type filters, conversations, activity feed, markers, and strict cross-account 404 isolation."""
    settings, alice_id, _bob_id, alice_tok, bob_tok = _prepare(tmp_path)
    alice_h = _cookie_headers(alice_tok)
    bob_h = _cookie_headers(bob_tok)
    now = 1800000000.0
    alice_actor = f"{PUBLIC_URL}/ap/actors/{ALICE_PUBLIC_ID}"

    conn = dbm.connect_existing(settings.db_file)
    client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file))
    try:
        # Alice follows Carol (accepted) and Dan (accepted); does NOT follow Eve.
        f_carol, _ = client_store.add_following(client, account_id=alice_id, request="@carol@remote.example", now=now - 100)
        client_store.resolve_following(client, f_carol.id, actor_iri=CAROL_IRI, actor_type="Person", inbox_iri=f"{CAROL_IRI}/inbox", shared_inbox_iri=None, display_name="Carol", now=now - 100)
        client_store.set_following_state(client, f_carol.id, "accepted", now=now - 99)

        f_dan, _ = client_store.add_following(client, account_id=alice_id, request="@dan@other.example", now=now - 100)
        client_store.resolve_following(client, f_dan.id, actor_iri=DAN_IRI, actor_type="Person", inbox_iri=f"{DAN_IRI}/inbox", shared_inbox_iri=None, display_name="Dan", now=now - 100)
        client_store.set_following_state(client, f_dan.id, "accepted", now=now - 99)

        id_carol_note = _seed_timeline_item(
            client, alice_id, object_iri=f"{CAROL_IRI}/n/1", author_iri=CAROL_IRI,
            content_html='<p>Carol <a href="https://remote.example/tags/ai" rel="tag">#AI</a></p>',
            now=now + 1,
        )
        id_carol_media = _seed_timeline_item(
            client, alice_id, object_iri=f"{CAROL_IRI}/n/2", author_iri=CAROL_IRI,
            attachments=[{"kind": "image", "url": "https://remote.example/img.png", "media_type": "image/png"}],
            now=now + 2,
        )
        id_dan_root = _seed_timeline_item(
            client, alice_id, object_iri=f"{DAN_IRI}/n/1", author_iri=DAN_IRI, author_handle="@dan@other.example", author_name="Dan",
            object_type="Article", content_html="<p>Long article</p>", now=now + 3,
        )
        id_carol_reply_dan = _seed_timeline_item(
            client, alice_id, object_iri=f"{CAROL_IRI}/n/3", author_iri=CAROL_IRI,
            in_reply_to=f"{DAN_IRI}/n/1", content_html="<p>Reply to Dan</p>", now=now + 4,
        )
        id_carol_self_reply = _seed_timeline_item(
            client, alice_id, object_iri=f"{CAROL_IRI}/n/4", author_iri=CAROL_IRI,
            in_reply_to=f"{CAROL_IRI}/n/1", content_html="<p>Self thread</p>", now=now + 5,
        )
        id_dan_poll = _seed_timeline_item(
            client, alice_id, object_iri=f"{DAN_IRI}/n/2", author_iri=DAN_IRI, author_handle="@dan@other.example", author_name="Dan",
            object_type="Question",
            poll={"multiple": False, "closed_at": now + 3600, "options": [{"title": "A", "votes_count": 1}, {"title": "B", "votes_count": 0}]},
            quote=f"{CAROL_IRI}/n/1",
            now=now + 6,
        )
        notes_store.set_item_flag(client, alice_id, id_dan_poll, "favourited", True)
        id_dan_boost = _seed_timeline_item(
            client, alice_id, object_iri=f"{EVE_IRI}/n/9", author_iri=EVE_IRI, author_handle="@eve@remote.example", author_name="Eve",
            announced_by={"iri": DAN_IRI, "name": "Dan", "handle": "@dan@other.example"},
            now=now + 7,
        )
        notes_store.set_item_flag(client, alice_id, id_dan_boost, "boosted", True)
        _seed_timeline_item(
            client, alice_id, object_iri=f"{CAROL_IRI}/dm/1", author_iri=CAROL_IRI,
            visibility="direct", direct_recipients=[alice_actor], mention=True, content_html="<p>DM 1</p>", now=now + 8,
        )
        id_dm_2 = _seed_timeline_item(
            client, alice_id, object_iri=f"{CAROL_IRI}/dm/2", author_iri=CAROL_IRI,
            visibility="direct", direct_recipients=[alice_actor], mention=True, content_html="<p>DM 2</p>", now=now + 9,
        )
        client.execute(
            "INSERT INTO federation_notes (public_id, account_id, content_text, content_html, published_at, updated_at, visibility) VALUES (901, ?, 'Own', '<p>Own</p>', ?, ?, 'public')",
            (alice_id, now, now),
        )
        _seed_timeline_item(client, alice_id, object_iri=f"{PUBLIC_URL}/ap/objects/901", author_iri=alice_actor, author_handle="@alice@127.0.0.1:8766", author_name="Alice", now=now)
        quotes_store.add_authorization(client, account_id=alice_id, object_public_id=901, quoting_object_iri=f"{CAROL_IRI}/q/1", quoting_actor_iri=CAROL_IRI, request_iri=f"{CAROL_IRI}/qr/1", state="pending", now=now + 10)
        client_store.add_object_reaction(client, object_public_id=901, account_id=alice_id, kind="like", actor_iri=CAROL_IRI, activity_iri=f"{CAROL_IRI}/like/1", now=now + 11)
        client_store.add_object_reaction(client, object_public_id=901, account_id=alice_id, kind="announce", actor_iri=DAN_IRI, activity_iri=f"{DAN_IRI}/boost/1", now=now + 12)
        federation_store.upsert_follower(conn, account_id=alice_id, actor_iri=EVE_IRI, inbox_iri=f"{EVE_IRI}/inbox", shared_inbox_iri=None, salt=accounts_store.AccountStore(conn).id_salt(), now=now + 13)
        actors_store.upsert_remote_actor(client, CAROL_IRI, handle="@carol@remote.example", name="Carol", full_fetch=True, now=now)
        conn.commit()
        client.commit()
    finally:
        client.close()
        conn.close()

    with TestClient(_app(settings), base_url=PUBLIC_URL) as tc:
        # 1. Extended counts and type-filtered timeline queries.
        base_tl = tc.get("/api/federation/timeline", headers=alice_h).json()
        assert base_tl["counts"]["media"] >= 1
        assert base_tl["counts"]["polls"] >= 1
        assert base_tl["counts"]["articles"] >= 1
        assert base_tl["counts"]["favourited"] == 1
        assert base_tl["counts"]["direct_unread"] == 2
        assert base_tl["counts"]["pending_quotes"] == 1

        assert [int(i["id"]) for i in tc.get("/api/federation/timeline?kind=media", headers=alice_h).json()["items"]] == [id_carol_media]
        assert [int(i["id"]) for i in tc.get("/api/federation/timeline?kind=article", headers=alice_h).json()["items"]] == [id_dan_root]
        assert [int(i["id"]) for i in tc.get("/api/federation/timeline?kind=poll", headers=alice_h).json()["items"]] == [id_dan_poll]
        assert [int(i["id"]) for i in tc.get("/api/federation/timeline?kind=quote", headers=alice_h).json()["items"]] == [id_dan_poll]
        assert [int(i["id"]) for i in tc.get("/api/federation/timeline?kind=boost", headers=alice_h).json()["items"]] == [id_dan_boost]
        assert [int(i["id"]) for i in tc.get("/api/federation/timeline?favourited=1", headers=alice_h).json()["items"]] == [id_dan_poll]
        assert [int(i["id"]) for i in tc.get("/api/federation/timeline?boosted=1", headers=alice_h).json()["items"]] == [id_dan_boost]
        tag_res = tc.get("/api/federation/timeline?tag=ai", headers=alice_h).json()
        assert [int(i["id"]) for i in tag_res["items"]] == [id_carol_note]
        assert tag_res["items"][0]["tags"] == ["ai"]

        # 2. Lists CRUD + membership + replies_policy + exclusive exclusion + cross-account 404.
        create_res = tc.post("/api/federation/lists", json={"title": "Carol Focus", "replies_policy": "list", "exclusive": True}, headers=alice_h)
        assert create_res.status_code == 201
        list_id = create_res.json()["list"]["id"]

        assert tc.post(f"/api/federation/lists/{list_id}/members", json={"actor_iris": [EVE_IRI]}, headers=alice_h).status_code == 422
        add_res = tc.post(f"/api/federation/lists/{list_id}/members", json={"actor_iris": [CAROL_IRI]}, headers=alice_h)
        assert add_res.status_code == 200 and add_res.json()["member_count"] == 1

        assert [l["id"] for l in tc.get(f"/api/federation/lists?member={CAROL_IRI}", headers=alice_h).json()["lists"]] == [list_id]
        members_res = tc.get(f"/api/federation/lists/{list_id}/members", headers=alice_h).json()
        assert members_res["total"] == 1 and members_res["items"][0]["actor_iri"] == CAROL_IRI

        assert tc.get(f"/api/federation/lists/{list_id}", headers=bob_h).status_code == 404
        assert tc.patch(f"/api/federation/lists/{list_id}", json={"title": "Hack"}, headers=bob_h).status_code == 404
        assert tc.delete(f"/api/federation/lists/{list_id}", headers=bob_h).status_code == 404
        assert tc.get(f"/api/federation/timeline?list_id={list_id}", headers=bob_h).status_code == 404

        home_default_ids = {int(i["id"]) for i in tc.get("/api/federation/timeline", headers=alice_h).json()["items"]}
        assert id_carol_note not in home_default_ids and id_dan_root in home_default_ids
        home_inc_ids = {int(i["id"]) for i in tc.get("/api/federation/timeline?include_exclusive=1", headers=alice_h).json()["items"]}
        assert id_carol_note in home_inc_ids

        list_ids_policy_list = {int(i["id"]) for i in tc.get(f"/api/federation/timeline?list_id={list_id}", headers=alice_h).json()["items"]}
        assert {id_carol_note, id_carol_media, id_carol_self_reply} <= list_ids_policy_list
        assert id_carol_reply_dan not in list_ids_policy_list

        assert tc.patch(f"/api/federation/lists/{list_id}", json={"replies_policy": "none"}, headers=alice_h).status_code == 200
        list_ids_none = {int(i["id"]) for i in tc.get(f"/api/federation/timeline?list_id={list_id}", headers=alice_h).json()["items"]}
        assert id_carol_self_reply not in list_ids_none and id_carol_reply_dan not in list_ids_none and id_carol_note in list_ids_none

        assert tc.patch(f"/api/federation/lists/{list_id}", json={"replies_policy": "followed"}, headers=alice_h).status_code == 200
        list_ids_followed = {int(i["id"]) for i in tc.get(f"/api/federation/timeline?list_id={list_id}", headers=alice_h).json()["items"]}
        assert id_carol_reply_dan in list_ids_followed

        # 3. Saved social views CRUD (rejects non-social keys like visibility='kb' or feed_folder).
        assert tc.post("/api/federation/saved-views", json={"title": "Bad", "view_kind": "filter", "config": {"visibility": "kb"}}, headers=alice_h).status_code == 400
        assert tc.post("/api/federation/saved-views", json={"title": "BadKind", "view_kind": "feed_folder", "config": {"folder": "x"}}, headers=alice_h).status_code == 400
        sv_res = tc.post("/api/federation/saved-views", json={"title": "Media Only", "view_kind": "filter", "config": {"kind": "media", "list_id": list_id}}, headers=alice_h)
        assert sv_res.status_code == 201
        sv_id = sv_res.json()["view"]["id"]
        assert len(tc.get("/api/federation/saved-views", headers=alice_h).json()["views"]) == 1
        assert tc.patch(f"/api/federation/saved-views/{sv_id}", json={"title": "Updated Media"}, headers=alice_h).json()["view"]["title"] == "Updated Media"
        assert tc.delete(f"/api/federation/saved-views/{sv_id}", headers=bob_h).status_code == 404
        assert tc.delete(f"/api/federation/saved-views/{sv_id}", headers=alice_h).status_code == 200

        # 4. Direct conversations BFF wrapper: group, read, delete, isolation.
        convs = tc.get("/api/federation/conversations", headers=alice_h).json()["conversations"]
        assert len(convs) == 1 and convs[0]["id"] == str(id_dm_2) and convs[0]["unread"] is True and convs[0]["unread_count"] == 2 and convs[0]["message_count"] == 2
        assert tc.post(f"/api/federation/conversations/{id_dm_2}/read", headers=bob_h).status_code == 404
        read_conv = tc.post(f"/api/federation/conversations/{id_dm_2}/read", headers=alice_h).json()["conversation"]
        assert read_conv["unread"] is False and read_conv["unread_count"] == 0
        assert tc.delete(f"/api/federation/conversations/{id_dm_2}", headers=alice_h).status_code == 200
        assert tc.get("/api/federation/conversations", headers=alice_h).json()["conversations"] == []

        # 5. Activity feed BFF wrapper (follow, reblog, favourite, mention).
        act_all = tc.get("/api/federation/activity?limit=2", headers=alice_h).json()
        assert [i["type"] for i in act_all["items"]] == ["follow", "reblog"]
        assert act_all["next_max_id"] is not None
        act_page2 = tc.get(f"/api/federation/activity?limit=2&max_id={act_all['next_max_id']}", headers=alice_h).json()
        assert [i["type"] for i in act_page2["items"]] == ["favourite"]
        act_rx = tc.get("/api/federation/activity?types=favourite,reblog", headers=alice_h).json()
        assert [i["type"] for i in act_rx["items"]] == ["reblog", "favourite"]

        # 6. Markers BFF wrapper.
        m_post = tc.post("/api/federation/markers", json={"home": {"last_read_id": str(id_dan_boost)}}, headers=alice_h)
        assert m_post.status_code == 200 and m_post.json()["markers"]["home"]["last_read_id"] == str(id_dan_boost)
        m_get = tc.get("/api/federation/markers?timeline=home", headers=alice_h).json()
        assert m_get["markers"]["home"]["last_read_id"] == str(id_dan_boost)

        # Remove member and delete list.
        rm = tc.request("DELETE", f"/api/federation/lists/{list_id}/members", json={"actor_iris": [CAROL_IRI]}, headers=alice_h)
        assert rm.status_code == 200 and rm.json()["member_count"] == 0
        assert tc.delete(f"/api/federation/lists/{list_id}", headers=alice_h).status_code == 200


def test_mastodon_api_lists_list_timeline_tag_timeline_and_kb_isolation(tmp_path: Path) -> None:
    """Mastodon API parity: /api/v1/lists*, /api/v1/accounts/{id}/lists, /api/v1/timelines/list/{id}, /api/v1/timelines/tag/{tag}, exclusive home exclusion, and zero visibility='kb' leakage."""
    settings, alice_id, _bob_id, _alice_tok, _bob_tok = _prepare(tmp_path)
    now = 1800000000.0
    client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file))
    try:
        f_carol, _ = client_store.add_following(client, account_id=alice_id, request="@carol@remote.example", now=now - 10)
        client_store.resolve_following(client, f_carol.id, actor_iri=CAROL_IRI, actor_type="Person", inbox_iri=f"{CAROL_IRI}/inbox", shared_inbox_iri=None, display_name="Carol", now=now - 10)
        client_store.set_following_state(client, f_carol.id, "accepted", now=now - 9)

        f_dan, _ = client_store.add_following(client, account_id=alice_id, request="@dan@other.example", now=now - 10)
        client_store.resolve_following(client, f_dan.id, actor_iri=DAN_IRI, actor_type="Person", inbox_iri=f"{DAN_IRI}/inbox", shared_inbox_iri=None, display_name="Dan", now=now - 10)
        client_store.set_following_state(client, f_dan.id, "accepted", now=now - 9)

        id_carol_pub = _seed_timeline_item(client, alice_id, object_iri=f"{CAROL_IRI}/m/1", author_iri=CAROL_IRI, content_html='<p>Hello <a rel="tag">#Fediverse</a></p>', now=now + 1)
        _seed_timeline_item(client, alice_id, object_iri=f"{CAROL_IRI}/m/kb", author_iri=CAROL_IRI, visibility="kb", content_html='<p>Secret KB <a rel="tag">#Fediverse</a></p>', now=now + 2)
        id_dan_pub = _seed_timeline_item(client, alice_id, object_iri=f"{DAN_IRI}/m/1", author_iri=DAN_IRI, author_handle="@dan@other.example", author_name="Dan", content_html="<p>Dan post</p>", now=now + 3)
        carol_num = mastodon_store.actor_ids(client, alice_id, [CAROL_IRI], now=now)[CAROL_IRI]
        client.commit()
    finally:
        client.close()

    read_only_token = _mastodon_token(settings, alice_id, scope="read")
    full_token = _mastodon_token(settings, alice_id, scope="read write")
    auth_ro = {"Authorization": f"Bearer {read_only_token}"}
    auth_rw = {"Authorization": f"Bearer {full_token}"}

    with TestClient(_app(settings), base_url=PUBLIC_URL) as tc:
        assert tc.post("/api/v1/lists", json={"title": "Denied"}, headers=auth_ro).status_code == 403

        created = tc.post("/api/v1/lists", json={"title": "VIP", "replies_policy": "list", "exclusive": True}, headers=auth_rw)
        assert created.status_code == 200
        lid = created.json()["id"]
        assert created.json() == {"id": lid, "title": "VIP", "replies_policy": "list", "exclusive": True}

        assert [l["id"] for l in tc.get("/api/v1/lists", headers=auth_ro).json()] == [lid]
        assert tc.get(f"/api/v1/lists/{lid}", headers=auth_ro).json()["title"] == "VIP"

        upd = tc.put(f"/api/v1/lists/{lid}", json={"title": "VIP Updated", "exclusive": True}, headers=auth_rw)
        assert upd.status_code == 200 and upd.json()["title"] == "VIP Updated"

        add_acc = tc.post(
            f"/api/v1/lists/{lid}/accounts",
            content=urlencode([("account_ids[]", str(carol_num))]),
            headers={**auth_rw, "Content-Type": "application/x-www-form-urlencoded"},
        )
        assert add_acc.status_code == 200

        accs = tc.get(f"/api/v1/lists/{lid}/accounts", headers=auth_ro).json()
        assert [a["id"] for a in accs] == [str(carol_num)]
        assert [l["id"] for l in tc.get(f"/api/v1/accounts/{carol_num}/lists", headers=auth_ro).json()] == [lid]

        home = tc.get("/api/v1/timelines/home", headers=auth_ro).json()
        assert [s["id"] for s in home] == [str(id_dan_pub)]

        list_tl = tc.get(f"/api/v1/timelines/list/{lid}", headers=auth_ro).json()
        assert [s["id"] for s in list_tl] == [str(id_carol_pub)]
        assert [t["name"] for t in list_tl[0]["tags"]] == ["fediverse"]

        tag_tl = tc.get("/api/v1/timelines/tag/Fediverse", headers=auth_ro).json()
        assert [s["id"] for s in tag_tl] == [str(id_carol_pub)]

        del_acc = tc.request("DELETE", f"/api/v1/lists/{lid}/accounts", json={"account_ids": [str(carol_num)]}, headers=auth_rw)
        assert del_acc.status_code == 200
        assert tc.get(f"/api/v1/lists/{lid}/accounts", headers=auth_ro).json() == []
        assert tc.delete(f"/api/v1/lists/{lid}", headers=auth_rw).status_code == 200
        assert tc.get(f"/api/v1/lists/{lid}", headers=auth_ro).status_code == 404
