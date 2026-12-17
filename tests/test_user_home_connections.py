"""Unit and integration tests for User Home Connections (UC1-UC6 backend, V2 hide_collections, UC-D4, Contract 1.40)."""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from starlette.testclient import TestClient

from claire.accounts.user_home import build_user_home_profile, build_user_home_timeline
from claire.api import federation_routes, server
from claire.api.federation_internal import AUDIENCE_FEDERATION_API, INTERNAL_PREFIX, create_internal_federation_app, ensure_service_key, load_service_key, service_key_path, signed_headers
from claire.api.accounts_routes import federation_lookup, prepare_client_db
from claire.federation import actor_hydrate, known_servers, portable, server_purge
from claire.store import accounts as accounts_store
from claire.store import client_db
from claire.store import db as dbm
from claire.store import federation as federation_store
from claire.store import federation_actors as actors_store
from claire.store import federation_client as client_store
from claire.store import federation_notes as notes_store
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.core.config import Settings
from tests.test_federation_console import ALPHA_PUBLIC_ID, BETA_PUBLIC_ID, PUBLIC_URL, _Client, _db, _isolate, _prepare, _session  # noqa: F401


def _client_exec(settings: Any, fn):
    prepare_client_db(settings.db_file)
    conn = client_db.connect_client_existing(client_db.client_db_path(settings.db_file))
    try:
        res = fn(conn)
        conn.commit()
        return res
    finally:
        conn.close()


def _oauth_bearer(tc: TestClient, settings: Any, account_id: int, scope: str = "read write") -> dict[str, str]:
    conn = dbm.connect_existing(settings.db_file)
    try:
        client = dbm.register_oauth_application(conn, "Test Mastodon App", ["urn:ietf:wg:oauth:2.0:oob"], scopes=scope, website=None)
        token = f"tok-{account_id}-{time.time_ns()}"
        now = time.time()
        conn.execute(
            """INSERT INTO oauth_tokens
            (token, refresh_token, client_id, client_name, scope, granted_scope, resource, token_family_id, created_at, expires_at, refresh_expires_at, rotated_at, revoked_at, last_used_at, account_id)
            VALUES (?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL, NULL, ?)""",
            (dbm.hash_oauth_secret(token), client["client_id"], client["client_name"], scope, scope, f"{PUBLIC_URL}/api/mastodon", f"fam-{account_id}", now, now + 3600, int(account_id)),
        )
        conn.commit()
    finally:
        conn.close()
    return {"Authorization": f"Bearer {token}"}


def test_db_v91_migration_adds_hide_collections_idempotently(tmp_path: Path) -> None:
    db_file = tmp_path / "claire.db"
    conn = sqlite3.connect(str(db_file))
    conn.row_factory = sqlite3.Row
    try:
        dbm.init_db(conn)
        assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION >= 91
        cols = {row[1] for row in conn.execute("PRAGMA table_info(accounts)").fetchall()}
        assert "hide_collections" in cols
        acc = accounts_store.AccountStore(conn).get(1)
        assert acc.hide_collections is False

        conn.execute("UPDATE meta SET value='90' WHERE key='schema_version'")
        conn.commit()
        dbm.init_db(conn)
        assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION >= 91
    finally:
        conn.close()


def test_build_user_home_profile_counts_monthly_bars_and_visibility(tmp_path: Path) -> None:
    settings, alpha, _beta = _prepare(tmp_path)
    prepare_client_db(settings.db_file)
    now_ts = datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC).timestamp()
    prev_month_ts = datetime(2026, 11, 10, 8, 0, 0, tzinfo=UTC).timestamp()
    old_ts = datetime(2025, 12, 1, 0, 0, 0, tzinfo=UTC).timestamp()

    def _seed_claire(conn):
        kb_id = int(conn.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM knowledge_bases").fetchone()[0])
        conn.execute(
            "INSERT INTO knowledge_bases (id, seq, number, label, account_id, is_personal, is_public, created_at, updated_at, db_path) VALUES (?, ?, ?, '', ?, 1, 1, ?, ?, ?)",
            (kb_id, kb_id, 616412345678901234, alpha, now_ts, now_ts, str(settings.db_file)),
        )
        for doc_id, hidden in (("d_vis_1", 0), ("d_vis_2", 0), ("d_hidden", 1), ("d_copy", 0), ("d_withdrawn", 0), ("d_old", 0)):
            conn.execute(
                "INSERT INTO documents (id, kb_id, title, detail, hidden, fetched_at) VALUES (?, ?, ?, ?, ?, ?)",
                (doc_id, kb_id, doc_id, f"body {doc_id}", hidden, now_ts),
            )
        salt = accounts_store.AccountStore(conn).id_salt()
        for doc_id, ts in (("d_vis_1", now_ts), ("d_vis_2", prev_month_ts), ("d_hidden", now_ts), ("d_copy", now_ts), ("d_withdrawn", now_ts), ("d_old", old_ts)):
            obj, _task, _created = federation_store.publish_document(conn, account_id=alpha, kb_id=kb_id, document_id=doc_id, published_by_account_id=alpha, salt=salt, now=ts)
            if doc_id == "d_withdrawn":
                federation_store.withdraw_object(conn, obj, now=now_ts)
        conn.execute(
            "INSERT INTO document_merges (id, kb_id, kind, representative_document_id, applied_at) VALUES (1, ?, 'duplicate', 'd_vis_1', ?)",
            (kb_id, now_ts),
        )
        conn.execute(
            "INSERT INTO document_merge_state (document_id, kb_id, merge_id, role) VALUES ('d_copy', ?, 1, 'copy')",
            (kb_id,),
        )

    _db(settings, _seed_claire)
    kb = KnowledgeBaseManager(cast(Any, settings)).personal_kb_for(alpha)

    salt = _db(settings, lambda conn: accounts_store.AccountStore(conn).id_salt())

    def _seed_notes(client):
        kw: dict[str, Any] = dict(account_id=alpha, salt=salt, taken=lambda _n: False, in_reply_to_iri=None, audience_iri=None, mentions=[], summary=None, sensitive=False, language="en", tags=[])
        notes_store.add_note(client, content_text="dec note", content_html="<p>dec note</p>", now=now_ts + 60.0, **kw)
        notes_store.add_note(client, content_text="old note", content_html="<p>old note</p>", now=old_ts, **kw)
        n_del = notes_store.add_note(client, content_text="gone", content_html="<p>gone</p>", now=now_ts + 120.0, **kw)
        notes_store.mark_note_deleted(client, n_del.public_id, now=now_ts + 130.0)

    _client_exec(settings, _seed_notes)

    conn = dbm.connect_existing(settings.db_file, readonly=True)
    client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file), readonly=True)
    try:
        account = accounts_store.AccountStore(conn).get(alpha)
        profile = build_user_home_profile(conn, client, account=account, personal_kb=kb, origin=PUBLIC_URL, handle_host="claire.test", now=now_ts)
        actor = profile["actor"]
        assert actor is not None
        assert actor["articles_count"] == 3  # d_vis_1, d_vis_2, d_old (excludes hidden, withdrawn, copy)
        assert actor["notes_count"] == 2     # 9001, 9002 (excludes deleted 9003)
        assert actor["outbox_count"] == 5
        assert actor["last_post_at"] == now_ts + 60.0
        assert actor["hide_collections"] is False
        months = actor["monthly_posts"]
        assert len(months) == 12
        assert months[0]["month"] == "2026-01"
        assert months[-1] == {"month": "2026-12", "count": 2, "notes": 1, "articles": 1}
        assert months[-2] == {"month": "2026-11", "count": 1, "notes": 0, "articles": 1}
        tl = build_user_home_timeline(conn, client, account=account, origin=PUBLIC_URL, limit=20, reader_account_id=None)
        assert tl["total"] == actor["outbox_count"]
    finally:
        client.close()
        conn.close()


def test_stored_actor_profiles_batch_and_fallback_order(tmp_path: Path) -> None:
    settings, alpha, _beta = _prepare(tmp_path)
    prepare_client_db(settings.db_file)
    carol = "https://remote.example/users/carol"
    dan = "https://remote.example/users/dan"
    erin = "https://remote.example/users/erin"

    def _seed(client):
        assert client_store.stored_actor_profiles(None, alpha, [carol]) == {}
        client_store.upsert_timeline_item(
            client,
            account_id=alpha,
            item={"object_iri": "https://remote.example/n/1", "type": "Note", "author": {"iri": carol, "name": "Old Carol", "handle": "@carol@remote.example"}, "content_html": "<p>hi</p>"},
            announced_by=None,
            in_timeline=True,
            now=10.0,
        )
        client_store.upsert_timeline_item(
            client,
            account_id=alpha,
            item={"object_iri": "https://remote.example/n/2", "type": "Note", "author": {"iri": carol, "name": "New Carol", "handle": "@carol@remote.example"}, "content_html": "<p>hi2</p>"},
            announced_by={"iri": dan, "name": "Announcer Dan", "handle": "@dan@remote.example"},
            in_timeline=True,
            now=20.0,
        )
        f, _ = client_store.add_following(client, account_id=alpha, request="@erin@remote.example", now=30.0)
        client_store.resolve_following(client, f.id, actor_iri=erin, actor_type="Group", inbox_iri=f"{erin}/inbox", shared_inbox_iri=None, display_name="Erin Group", now=31.0)
        return (
            client_store.stored_actor_profiles(client, alpha, [carol, dan, erin], include_follows=True),
            client_store.stored_actor_profiles(client, alpha, [carol, dan, erin], include_follows=False),
            client_store.stored_actor_profile(client, alpha, carol),
        )

    with_follows, without_follows, single = _client_exec(settings, _seed)
    assert with_follows[carol]["name"] == "New Carol"
    assert single == with_follows[carol]
    assert with_follows[dan]["name"] == "Announcer Dan"
    assert with_follows[erin] == {"iri": erin, "name": "Erin Group", "handle": "@erin@remote.example"}
    assert erin not in without_follows


def test_owner_connections_api_enrichment_dedup_and_pagination(tmp_path: Path) -> None:
    settings, alpha, beta = _prepare(tmp_path)
    prepare_client_db(settings.db_file)
    carol = "https://remote.example/users/carol"
    dan = "https://other.example/users/dan"
    erin = "https://third.example/users/erin"
    local_beta = f"{PUBLIC_URL}/ap/actors/{BETA_PUBLIC_ID}"

    def _seed_claire(conn):
        conn.execute("UPDATE accounts SET profile_public=1 WHERE id=?", (alpha,))
        salt = accounts_store.AccountStore(conn).id_salt()
        known_servers.note_contact(conn, "remote.example", source="local_follow", now=1.0, verified=True)
        conn.execute("UPDATE federation_known_servers SET software_name='mastodon' WHERE domain='remote.example'")
        for idx, iri in enumerate((carol, dan, local_beta)):
            federation_store.upsert_follower(conn, account_id=alpha, actor_iri=iri, inbox_iri=f"{iri}/inbox", shared_inbox_iri=None, salt=salt, now=100.0 + idx)

    _db(settings, _seed_claire)

    def _seed_client(client):
        client_store.upsert_timeline_item(
            client,
            account_id=alpha,
            item={"object_iri": "https://remote.example/n/10", "type": "Note", "author": {"iri": carol, "name": "Carol", "handle": "@carol@remote.example"}, "content_html": "<p>x</p>"},
            announced_by=None,
            in_timeline=True,
            now=50.0,
        )
        f_carol, _ = client_store.add_following(client, account_id=alpha, request="@carol@remote.example", now=10.0)
        client_store.resolve_following(client, f_carol.id, actor_iri=carol, actor_type="Person", inbox_iri=f"{carol}/inbox", shared_inbox_iri=None, display_name="Carol", now=11.0)
        client_store.set_following_state(client, f_carol.id, "accepted", now=12.0)

        f_dan, _ = client_store.add_following(client, account_id=alpha, request="@dan@other.example", now=20.0)
        client_store.resolve_following(client, f_dan.id, actor_iri=dan, actor_type="Group", inbox_iri=f"{dan}/inbox", shared_inbox_iri=None, display_name="Dan Group", now=21.0)

        f_erin, _ = client_store.add_following(client, account_id=alpha, request="@erin@third.example", now=30.0)
        client_store.resolve_following(client, f_erin.id, actor_iri=erin, actor_type="Person", inbox_iri=f"{erin}/inbox", shared_inbox_iri=None, display_name="Erin", now=31.0)
        client_store.set_following_state(client, f_erin.id, "accepted", now=32.0)

    _client_exec(settings, _seed_client)

    app = server.create_app(cast(Any, settings), SimpleNamespace(provider=SimpleNamespace(name="stub")))
    with TestClient(app, base_url=PUBLIC_URL) as tc:
        c = _Client(tc)
        sess = _session(settings, alpha)

        # Lookahead prevents phantom next_max_id when total == limit.
        exact = c.request("GET", "/api/federation/followers?limit=3", session=sess).json()
        assert exact["total"] == 3
        assert exact["next_max_id"] is None
        by_iri = {item["actor_iri"]: item for item in exact["items"]}
        assert by_iri[local_beta]["name"] == "member_beta"
        assert by_iri[local_beta]["handle"] == "@member_beta@127.0.0.1:8765"
        assert by_iri[local_beta]["type"] == "Person"
        assert by_iri[local_beta]["software"] == "claire-bible"
        assert by_iri[local_beta]["mutual"] is False
        assert by_iri[local_beta]["following_state"] is None

        assert by_iri[carol]["software"] == "mastodon"
        assert by_iri[carol]["mutual"] is True
        assert by_iri[carol]["following_state"] == "accepted"

        assert by_iri[dan]["type"] == "Group"
        assert by_iri[dan]["mutual"] is False
        assert by_iri[dan]["following_state"] == "pending"

        # Following ?state=accepted filters properly, returns accepted total, and avoids overflow 500s.
        assert c.request("GET", "/api/federation/following?state=bogus", session=sess).status_code == 400
        assert c.request("GET", "/api/federation/following?max_id=99999999999999999999999", session=sess).status_code == 400
        assert c.request("GET", "/api/federation/following?max_id=0", session=sess).status_code == 400

        acc_page1 = c.request("GET", "/api/federation/following?state=accepted&limit=1", session=sess).json()
        assert acc_page1["total"] == 2
        assert len(acc_page1["items"]) == 1
        assert acc_page1["items"][0]["actor_iri"] == erin
        assert acc_page1["items"][0]["mutual"] is False
        assert acc_page1["next_max_id"] is not None

        acc_page2 = c.request("GET", f"/api/federation/following?state=accepted&limit=1&max_id={acc_page1['next_max_id']}", session=sess).json()
        assert len(acc_page2["items"]) == 1
        assert acc_page2["items"][0]["actor_iri"] == carol
        assert acc_page2["items"][0]["mutual"] is True
        assert acc_page2["items"][0]["software"] == "mastodon"
        assert acc_page2["next_max_id"] is None

        # Follow-back dedup: posting existing accepted/pending IRI returns 200 created=False, even at following_limit.
        admin_sess = _session(settings, 1)
        c.request("PUT", "/api/admin/federation/reading", session=admin_sess, json={"following_limit": 3})
        dup_acc = c.request("POST", "/api/federation/following", session=sess, json={"target": carol})
        assert dup_acc.status_code == 200
        assert dup_acc.json()["created"] is False
        assert dup_acc.json()["following"]["state"] == "accepted"

        dup_pend = c.request("POST", "/api/federation/following", session=sess, json={"target": dan})
        assert dup_pend.status_code == 200
        assert dup_pend.json()["created"] is False
        assert dup_pend.json()["following"]["state"] == "pending"


def test_visitor_v2_routes_hide_collections_field_stripping_and_mastodon_api(tmp_path: Path) -> None:
    settings, alpha, beta = _prepare(tmp_path)
    prepare_client_db(settings.db_file)
    carol = "https://remote.example/users/carol"
    bad_iri = "ap://did:key:z6Mkexample/ap/actors/99"
    local_beta = f"{PUBLIC_URL}/ap/actors/{BETA_PUBLIC_ID}"

    def _seed_claire(conn):
        conn.execute("UPDATE accounts SET profile_public=1 WHERE id=?", (alpha,))
        salt = accounts_store.AccountStore(conn).id_salt()
        known_servers.note_contact(conn, "remote.example", source="local_follow", now=1.0, verified=True)
        conn.execute("UPDATE federation_known_servers SET software_name='mastodon' WHERE domain='remote.example'")
        federation_store.upsert_follower(conn, account_id=alpha, actor_iri=local_beta, inbox_iri=f"{local_beta}/inbox", shared_inbox_iri=None, salt=salt, now=100.0)
        federation_store.upsert_follower(conn, account_id=alpha, actor_iri=carol, inbox_iri=f"{carol}/inbox", shared_inbox_iri=None, salt=salt, now=101.0)
        federation_store.upsert_follower(conn, account_id=alpha, actor_iri=bad_iri, inbox_iri="https://remote.example/inbox", shared_inbox_iri=None, salt=salt, now=102.0)

    _db(settings, _seed_claire)

    def _seed_client(client):
        client_store.upsert_timeline_item(
            client,
            account_id=alpha,
            item={"object_iri": "https://remote.example/n/20", "type": "Note", "author": {"iri": carol, "name": "Carol", "handle": "@carol@remote.example"}, "content_html": "<p>x</p>"},
            announced_by=None,
            in_timeline=True,
            now=50.0,
        )
        f_carol, _ = client_store.add_following(client, account_id=alpha, request="secret private note", now=10.0)
        client_store.resolve_following(client, f_carol.id, actor_iri=carol, actor_type="Person", inbox_iri=f"{carol}/inbox", shared_inbox_iri=None, display_name="Carol", now=11.0)
        client_store.set_following_state(client, f_carol.id, "accepted", now=12.0)

        f_pend, _ = client_store.add_following(client, account_id=alpha, request="@pend@remote.example", now=20.0)
        client_store.resolve_following(client, f_pend.id, actor_iri="https://remote.example/users/pend", actor_type="Person", inbox_iri="https://remote.example/users/pend/inbox", shared_inbox_iri=None, display_name="Pending", now=21.0)

    _client_exec(settings, _seed_client)

    app = server.create_app(cast(Any, settings), SimpleNamespace(provider=SimpleNamespace(name="stub")))
    with TestClient(app, base_url=PUBLIC_URL) as tc:
        c = _Client(tc)
        alpha_sess = _session(settings, alpha)

        # HTML path routes under /@{username}/followers and /following, plus 404 boundaries.
        assert tc.get("/@member_alpha/followers").status_code == 200
        assert tc.head("/@member_alpha/followers").status_code == 200
        assert tc.get("/@member_alpha/following").status_code == 200
        assert tc.head("/@member_alpha/following").status_code == 200
        assert tc.get("/followers").status_code == 404
        assert tc.get("/@nonexistent/followers").status_code == 404
        kb = KnowledgeBaseManager(cast(Any, settings)).define_kb("Shared", account_id=1, is_personal=False, knowledge_type="real")
        assert tc.get(f"/kb/{kb.number}/followers").status_code == 404
        assert tc.get(f"/kb/{kb.number}/home-followers").status_code == 404

        # Visitor public JSON endpoints: strict field stripping and safe URLs.
        vf = tc.get("/@member_alpha/home-followers")
        assert vf.status_code == 200
        assert vf.headers["cache-control"] == "no-store"
        vf_json = vf.json()
        assert vf_json["total"] == 3
        expected_keys = {"id", "actor_iri", "name", "handle", "type", "host", "software", "url", "avatar_url", "locked"}
        for item in vf_json["items"]:
            assert set(item) == expected_keys
        by_iri = {item["actor_iri"]: item for item in vf_json["items"]}
        assert by_iri[local_beta]["url"] == f"{PUBLIC_URL}/@member_beta/"
        assert by_iri[carol]["url"] == carol
        assert by_iri[bad_iri]["url"] is None

        vfg = tc.get("/@member_alpha/home-following")
        assert vfg.status_code == 200
        vfg_json = vfg.json()
        assert vfg_json["total"] == 1
        assert len(vfg_json["items"]) == 1
        assert set(vfg_json["items"][0]) == expected_keys
        assert vfg_json["items"][0]["actor_iri"] == carol
        assert "secret" not in json.dumps(vfg_json)

        # Mastodon API: beta can read alpha's connections when hide_collections=False, without leaking alpha's private request string.
        beta_auth = _oauth_bearer(tc, settings, beta)
        alpha_lookup = tc.get("/api/v2/search", params={"q": "member_alpha", "type": "accounts"}, headers=beta_auth)
        assert alpha_lookup.status_code == 200
        alpha_masto = alpha_lookup.json()["accounts"][0]
        alpha_masto_id = alpha_masto["id"]
        assert alpha_masto["hide_collections"] is False
        m_followers = tc.get(f"/api/v1/accounts/{alpha_masto_id}/followers", headers=beta_auth)
        assert m_followers.status_code == 200 and len(m_followers.json()) == 3
        m_following = tc.get(f"/api/v1/accounts/{alpha_masto_id}/following", headers=beta_auth)
        assert m_following.status_code == 200 and len(m_following.json()) == 1

        # Toggle hide_collections via /api/account/profile.
        assert c.request("PATCH", "/api/account/profile", session=alpha_sess, json={"hide_collections": "yes"}).status_code == 400
        patched = c.request("PATCH", "/api/account/profile", session=alpha_sess, json={"hide_collections": True})
        assert patched.status_code == 200 and patched.json()["hide_collections"] is True
        assert tc.get("/@member_alpha/home-profile").json()["actor"]["hide_collections"] is True
        # Standalone private_profile.html bootstrap JSON also includes the new profile fields.
        html_page = tc.get("/@member_alpha/followers").text
        assert '"hide_collections": true' in html_page
        assert '"monthly_posts"' in html_page
        assert '"notes_count"' in html_page
        assert '"articles_count"' in html_page

        # Visitor JSON endpoints now return 403 collections_hidden, Mastodon API returns [], owner APIs still work.
        assert tc.get("/@member_alpha/home-followers").status_code == 403
        assert tc.get("/@member_alpha/home-followers").json() == {"error": "collections_hidden", "hidden": True}
        assert tc.get("/@member_alpha/home-following").status_code == 403
        assert tc.get(f"/api/v1/accounts/{alpha_masto_id}/followers", headers=beta_auth).json() == []
        assert tc.get(f"/api/v1/accounts/{alpha_masto_id}/following", headers=beta_auth).json() == []
        assert c.request("GET", "/api/federation/followers", session=alpha_sess).status_code == 200
        assert c.request("GET", "/api/federation/following?state=accepted", session=alpha_sess).status_code == 200

        # Contract 1.40 internal API: ActorRecord.hide_collections and paginated /following.
        ensure_service_key(service_key_path(settings.data_dir))
        key = load_service_key(service_key_path(settings.data_dir))
        sc = TestClient(create_internal_federation_app(settings, routes=federation_routes.federation_internal_routes(settings)))
        for path in (f"{INTERNAL_PREFIX}/actors/{ALPHA_PUBLIC_ID}", f"{INTERNAL_PREFIX}/actors/{ALPHA_PUBLIC_ID}/following?limit=1"):
            hdrs = signed_headers(key, "GET", path, b"", audience=AUDIENCE_FEDERATION_API, now=time.time())
            resp = sc.get(path, headers=hdrs)
            assert resp.status_code == 200
            if path.endswith("following?limit=1"):
                assert resp.json() == {"public_id": str(ALPHA_PUBLIC_ID), "total": 1, "items": [{"id": "1", "actor_iri": carol}], "next_max_id": None}
            else:
                assert resp.json()["hide_collections"] is True


def test_remote_actors_v24_migration_sparse_upsert_and_server_purge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify client.db v24 migration, sparse actor upsert preservation, and server_purge cleanup."""
    settings, _alpha, _beta = _prepare(tmp_path)
    cpath = client_db.client_db_path(settings.db_file)
    with monkeypatch.context() as m:
        m.setattr(client_db, "CLIENT_SCHEMA_VERSION", 23)
        m.setattr(client_db, "_migrate_v24", lambda conn: None)
        old_conn = client_db.connect_client_db(cpath)
        assert client_db.stored_client_version(old_conn) == 23
        assert old_conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='federation_remote_actors'").fetchone() is None
        old_conn.close()

    conn_v24 = client_db.connect_client_db(cpath)
    try:
        assert client_db.stored_client_version(conn_v24) == client_db.CLIENT_SCHEMA_VERSION >= 24
        # Idempotent re-run at v24 keeps existing schema intact.
        client_db.init_client_db(conn_v24)
        assert conn_v24.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='federation_remote_actors'").fetchone() is not None

        evil_iri = "https://evil.example/users/mallory"
        good_iri = "https://good.example/users/alice"
        actors_store.upsert_remote_actor(
            conn_v24,
            evil_iri,
            handle="@mallory@evil.example",
            name="Mallory",
            actor_type="Person",
            url="https://evil.example/@mallory",
            icon_url="https://evil.example/avatar.png",
            image_url="https://evil.example/header.png",
            summary_html="<p>Rich bio</p>",
            fields=[{"name": "Site", "value": "evil.example", "url": "https://evil.example"}],
            locked=True,
            indexable=True,
            inbox_iri="https://evil.example/inbox",
            shared_inbox_iri="https://evil.example/shared",
            full_fetch=True,
            now=100.0,
        )
        # Sparser non-full update preserves rich fields and fetched_at while updating non-null attributes.
        sparse = actors_store.upsert_remote_actor(
            conn_v24,
            evil_iri,
            name="Mallory Updated",
            fields=[],
            full_fetch=False,
            now=200.0,
        )
        assert sparse.name == "Mallory Updated"
        assert sparse.icon_url == "https://evil.example/avatar.png"
        assert sparse.image_url == "https://evil.example/header.png"
        assert sparse.summary_html == "<p>Rich bio</p>"
        assert sparse.fields == ({"name": "Site", "value": "evil.example", "url": "https://evil.example"},)
        assert sparse.locked is True
        assert sparse.indexable is True
        assert sparse.fetched_at == 100.0

        actors_store.upsert_remote_actor(conn_v24, good_iri, handle="@alice@good.example", name="Alice", full_fetch=True, now=150.0)
        conn_v24.commit()

        claire_conn = dbm.connect_existing(settings.db_file)
        try:
            server_purge.purge_server(claire_conn, conn_v24, "evil.example", now=300.0)
            claire_conn.commit()
            conn_v24.commit()
        finally:
            claire_conn.close()

        assert actors_store.get_remote_actor(conn_v24, evil_iri) is None
        kept = actors_store.get_remote_actor(conn_v24, good_iri)
        assert kept is not None and kept.name == "Alice"
    finally:
        conn_v24.close()


def test_following_for_response_and_following_by_actor_iris_unresolved_pending(tmp_path: Path) -> None:
    """Verify portable unresolved pending follow matching in following_for_response and following_by_actor_iris."""
    settings, alpha, _beta = _prepare(tmp_path)
    portable_iri = "https://remote.example/users/portable_dan"
    other_iri = "https://remote.example/users/other_erin"
    resolved_iri = "https://remote.example/users/resolved_bob"

    def _seed_and_check(client: sqlite3.Connection) -> None:
        pend, _ = client_store.add_following(client, account_id=alpha, request=portable_iri, now=10.0)
        assert pend.actor_iri is None
        client_store.add_following(client, account_id=alpha, request="@erin@remote.example", now=11.0)
        res_row, _ = client_store.add_following(client, account_id=alpha, request=resolved_iri, now=12.0)
        client_store.resolve_following(client, res_row.id, actor_iri=resolved_iri, actor_type="Person", inbox_iri=f"{resolved_iri}/inbox", shared_inbox_iri=None, display_name="Bob", now=13.0)

        # Unresolved pending match by request before following_for_response populates actor_iri.
        batched = client_store.following_by_actor_iris(client, alpha, [portable_iri, other_iri, resolved_iri])
        assert batched[portable_iri].id == pend.id and batched[portable_iri].state == "pending"
        assert batched[resolved_iri].id == res_row.id and batched[resolved_iri].actor_iri == resolved_iri
        assert other_iri not in batched

        # Mismatched request/IRI is rejected; matching unresolved request populates actor_iri.
        assert client_store.following_for_response(client, alpha, pend.id, other_iri) is None
        matched = client_store.following_for_response(client, alpha, pend.id, portable_iri)
        assert matched is not None and matched.actor_iri == portable_iri

        # Duplicate actor_iri guard refuses claiming a second unresolved row for the same actor_iri.
        cur = client.execute("INSERT INTO federation_following (account_id, request, state, created_at, updated_at) VALUES (?, ?, 'pending', 14.0, 14.0)", (alpha, portable_iri))
        assert cur.lastrowid is not None
        dup_id = int(cur.lastrowid)
        assert client_store.following_for_response(client, alpha, dup_id, portable_iri) is None

    _client_exec(settings, _seed_and_check)


def test_actor_hydrate_unit_behaviors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify needs_hydration, unhydrated_iris, in-flight dedupe, negative cooldown, and blocked-domain guard."""
    import asyncio
    from claire.api.accounts_routes import federation_lookup as lookup_mod
    from claire.store.federation_actors import RemoteActor

    settings, _alpha, _beta = _prepare(tmp_path)
    prepare_client_db(settings.db_file)
    ensure_service_key(service_key_path(settings.data_dir))
    monkeypatch.setenv("CLAIRE_FEDIFY_URL", "http://sidecar.local")
    actor_hydrate.reset_state()

    try:
        now_ts = 2_000_000.0
        assert actor_hydrate.needs_hydration(None, now=now_ts) is True
        sparse_actor = RemoteActor("https://r.example/u/1", None, None, None, None, None, None, None, (), False, False, None, None, fetched_at=0.0, updated_at=now_ts)
        fresh_actor = RemoteActor("https://r.example/u/2", None, None, None, None, None, None, None, (), False, False, None, None, fetched_at=now_ts - 60.0, updated_at=now_ts)
        stale_actor = RemoteActor("https://r.example/u/3", None, None, None, None, None, None, None, (), False, False, None, None, fetched_at=now_ts - actor_hydrate.STALE_TTL_SECONDS, updated_at=now_ts)
        assert actor_hydrate.needs_hydration(sparse_actor, now=now_ts) is True
        assert actor_hydrate.needs_hydration(fresh_actor, now=now_ts) is False
        assert actor_hydrate.needs_hydration(stale_actor, now=now_ts) is True

        fresh_iri = "https://remote.example/users/fresh"
        stale_iri = "https://remote.example/users/stale"
        missing_iri = "https://remote.example/users/missing"
        blocked_iri = "https://blocked.example/users/eve"

        def _seed_actors(client: sqlite3.Connection) -> None:
            actors_store.upsert_remote_actor(client, fresh_iri, name="Fresh", full_fetch=True, now=now_ts - 10.0)
            actors_store.upsert_remote_actor(client, stale_iri, name="Stale", full_fetch=True, now=now_ts - actor_hydrate.STALE_TTL_SECONDS - 1.0)

        _client_exec(settings, _seed_actors)
        _db(settings, lambda conn: federation_store.set_moderation_rule(conn, "blocked.example", severity="suspend", reject_media=False, reject_reports=False, obfuscate=False, note="", public_comment="", by=1, now=now_ts))

        ro_client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file), readonly=True)
        try:
            assert actor_hydrate.unhydrated_iris(None, [fresh_iri, "not-http"]) == [fresh_iri]
            todo = actor_hydrate.unhydrated_iris(ro_client, [fresh_iri, stale_iri, missing_iri, "ftp://bad.example/x", stale_iri], now=now_ts)
            assert todo == [stale_iri, missing_iri]
        finally:
            ro_client.close()

        calls: list[str] = []

        def _fake_fetch(target: str, actor_public_id: str, *, sidecar_url: str, service_key: bytes, skip_counts: bool = False, now: float | None = None):
            calls.append(target)
            if "fail" in target:
                raise federation_lookup.LookupUnavailable("lookup_unavailable")
            time.sleep(0.05)
            actor = lookup_mod.LookupActor(
                iri=target,
                type="Person",
                name="Hydrated",
                handle="@hydrated@remote.example",
                url=target,
                summary_html=None,
                locked=False,
                followers=None,
                following=None,
                posts=None,
                icon="https://remote.example/icon.png",
                image=None,
                fields=[],
                indexable=True,
            )
            return lookup_mod.LookupAnswer(result="actor", reason=None, actor=actor, object=None)

        monkeypatch.setattr(lookup_mod, "fetch_lookup", _fake_fetch)

        async def _run_checks() -> None:
            # Blocked domain never reaches fetch_lookup.
            assert await actor_hydrate.hydrate_iris(db_file=settings.db_file, data_dir=settings.data_dir, iris=[blocked_iri], now=now_ts) == 0
            assert calls == []

            # Concurrent hydration of the same IRI deduplicates in-flight fetches.
            r1, r2 = await asyncio.gather(
                actor_hydrate.hydrate_iris(db_file=settings.db_file, data_dir=settings.data_dir, iris=[missing_iri], now=now_ts),
                actor_hydrate.hydrate_iris(db_file=settings.db_file, data_dir=settings.data_dir, iris=[missing_iri], now=now_ts),
            )
            assert r1 + r2 == 1
            assert calls == [missing_iri]

            # Failed lookup enters negative cooldown so immediate retry skips fetch_lookup.
            fail_iri = "https://remote.example/users/fail"
            assert await actor_hydrate.hydrate_iris(db_file=settings.db_file, data_dir=settings.data_dir, iris=[fail_iri], now=now_ts) == 0
            assert calls == [missing_iri, fail_iri]
            assert await actor_hydrate.hydrate_iris(db_file=settings.db_file, data_dir=settings.data_dir, iris=[fail_iri], now=now_ts) == 0
            assert calls == [missing_iri, fail_iri]

        asyncio.run(_run_checks())
    finally:
        actor_hydrate.reset_state()
