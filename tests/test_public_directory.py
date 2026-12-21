"""Public account directory (``/directory``, both server modes) and network mode root routing tests (P3 L3-g, D4; KNOWLEDGE_FEDERATION_DESIGN.md Section 8.3)."""

from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from claire.core import ids
from claire.api.server import create_app
from claire.core.config import Settings
from claire.store import accounts as accounts_store
from claire.store import db as dbm
from claire.store.public_index import SqlitePublicIndexStore
from tests.single_mode import complete_admin_setup


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch):
    for name in list(os.environ):
        if name.startswith("CLAIRE_"):
            monkeypatch.delenv(name, raising=False)
    yield


def _init_test_db(db_file: Path) -> sqlite3.Connection:
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    return conn


def _setup_network_env(tmp_path: Path):
    db_file = tmp_path / "claire.db"
    conn = _init_test_db(db_file)
    now = time.time()
    salt = dbm.read_id_salt(conn)

    conn.execute(
        "UPDATE accounts SET username='adminuser', status='active', activated_at=?, profile_public=1 WHERE id=1",
        (now,),
    )

    alice_pub = ids.timestamp_id("accounts", salt=salt, unix_ms=int(now * 1000) + 1)
    cur = conn.execute(
        "INSERT INTO accounts (public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) "
        "VALUES (?, 'alice', 'member', 'active', 'Alice In Wonderland', 1, ?, ?, ?)",
        (alice_pub, now, now, now),
    )
    alice_id = int(cur.lastrowid)

    bob_pub = ids.timestamp_id("accounts", salt=salt, unix_ms=int(now * 1000) + 2)
    cur = conn.execute(
        "INSERT INTO accounts (public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) "
        "VALUES (?, 'bob', 'member', 'active', 'Bob Builder', 0, ?, ?, ?)",
        (bob_pub, now, now, now),
    )
    bob_id = int(cur.lastrowid)

    carol_pub = ids.timestamp_id("accounts", salt=salt, unix_ms=int(now * 1000) + 3)
    cur = conn.execute(
        "INSERT INTO accounts (public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) "
        "VALUES (?, 'carol', 'member', 'suspended', 'Carol Singer', 1, ?, ?, ?)",
        (carol_pub, now, now, now),
    )
    carol_id = int(cur.lastrowid)

    dave_pub = ids.timestamp_id("accounts", salt=salt, unix_ms=int(now * 1000) + 4)
    cur = conn.execute(
        "INSERT INTO accounts (public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) "
        "VALUES (?, 'dave', 'member', 'deleting', 'Dave Diver', 1, ?, ?, ?)",
        (dave_pub, now, now, now),
    )
    dave_id = int(cur.lastrowid)

    num_alice_pub = ids.timestamp_id("knowledge_bases", salt=salt, unix_ms=int(now * 1000) + 10)
    conn.execute(
        "INSERT INTO knowledge_bases (id, seq, number, label, account_id, is_personal, is_public, created_at, updated_at) "
        "VALUES (10, 10, ?, 'Alice Public Theme', ?, 1, 1, ?, ?)",
        (num_alice_pub, alice_id, now, now),
    )

    num_alice_priv = ids.timestamp_id("knowledge_bases", salt=salt, unix_ms=int(now * 1000) + 11)
    conn.execute(
        "INSERT INTO knowledge_bases (id, seq, number, label, account_id, is_personal, is_public, created_at, updated_at) "
        "VALUES (11, 11, ?, 'Alice Private Theme', ?, 0, 0, ?, ?)",
        (num_alice_priv, alice_id, now, now),
    )

    conn.execute(
        "INSERT INTO documents (id, kb_id, url, title, raw_text, hidden) VALUES ('doc1', 10, 'http://example.com/1', 'Doc 1', 'Text', 0)"
    )
    conn.execute(
        "INSERT INTO documents (id, kb_id, url, title, raw_text, hidden) VALUES ('doc2', 10, 'http://example.com/2', 'Doc 2', 'Text', 0)"
    )
    conn.execute(
        "INSERT INTO documents (id, kb_id, url, title, raw_text, hidden) VALUES ('doc3', 10, 'http://example.com/3', 'Doc 3 (hidden)', 'Text', 1)"
    )
    conn.execute(
        "INSERT INTO documents (id, kb_id, url, title, raw_text, hidden) VALUES ('doc4', 11, 'http://example.com/4', 'Doc 4 (private theme)', 'Text', 0)"
    )

    store = accounts_store.AccountStore(conn)
    store.set_setting("mode", "network", updated_by=1)
    conn.commit()
    conn.close()

    s = Settings(
        CLAIRE_DB_PATH=str(db_file),
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN="127.0.0.1:8765",
    )
    return s, {
        "db_file": db_file,
        "alice_id": alice_id,
        "bob_id": bob_id,
        "carol_id": carol_id,
        "dave_id": dave_id,
        "num_alice_pub": num_alice_pub,
    }


def test_public_index_store_queries_and_counters(tmp_path: Path):
    s, ids_dict = _setup_network_env(tmp_path)
    conn = dbm.connect_existing(ids_dict["db_file"])
    try:
        store = SqlitePublicIndexStore(conn)

        count = store.count_public_accounts()
        assert count == 2

        t_cnt, d_cnt = store.refresh_counters_for_account(ids_dict["alice_id"])
        assert t_cnt == 1
        assert d_cnt == 2

        row = conn.execute(
            "SELECT public_themes, public_documents FROM public_directory_counters WHERE account_id=?",
            (ids_dict["alice_id"],),
        ).fetchone()
        assert row is not None
        assert row[0] == 1
        assert row[1] == 2

        accounts = store.list_public_accounts(limit=10, include_themes=True)
        assert len(accounts) == 2
        usernames = {a.username for a in accounts}
        assert usernames == {"adminuser", "alice"}

        alice = next(a for a in accounts if a.username == "alice")
        assert alice.display_name == "Alice In Wonderland"
        assert alice.public_themes == 1
        assert alice.public_documents == 2
        assert len(alice.themes) == 1
        assert alice.themes[0].label == "Default knowledge base"  # interface text (2026-12-04)
        assert alice.themes[0].documents == 2

        first_page = store.list_public_accounts(limit=1)
        assert len(first_page) == 1
        next_page = store.list_public_accounts(limit=1, max_id=first_page[0].public_id)
        assert len(next_page) == 1
        assert next_page[0].public_id != first_page[0].public_id
        prev_page = store.list_public_accounts(limit=1, min_id=next_page[0].public_id)
        assert len(prev_page) == 1
        assert prev_page[0].public_id == first_page[0].public_id
    finally:
        conn.close()


def test_accounts_json_and_html_negotiation(tmp_path: Path):
    s, ids_dict = _setup_network_env(tmp_path)
    app = create_app(s)
    client = TestClient(app, base_url=s.public_url, follow_redirects=False)

    assert client.get("/explore/accounts").status_code == 404
    assert client.get("/explore/federation").status_code == 404
    res_root = client.get("/directory", headers={"Accept": "application/json"})
    assert res_root.status_code == 200
    assert "application/json" in res_root.headers.get("content-type", "")
    # JSON is a compressible type: the compression middleware adds ``Accept-Encoding`` at the end of ``Vary``.
    assert res_root.headers.get("vary") == "Cookie, Authorization, Sec-Fetch-Dest, Accept, Accept-Encoding"
    etag_root = res_root.headers.get("etag")
    assert etag_root is not None
    root_json = res_root.json()
    assert root_json["type"] == "OrderedCollection"
    assert root_json["totalItems"] == 2
    assert root_json["first"] == f"{s.public_url.rstrip('/')}/directory?page=true"

    res_head = client.head("/directory", headers={"Accept": "application/json"})
    assert res_head.status_code == 200
    assert res_head.headers.get("etag") == etag_root
    assert res_head.text == ""

    res_page = client.get("/directory?page=true", headers={"Accept": "application/json"})
    assert res_page.status_code == 200
    page_json = res_page.json()
    assert page_json["type"] == "OrderedCollectionPage"
    assert len(page_json["orderedItems"]) == 2
    usernames = [it["username"] for it in page_json["orderedItems"]]
    assert "alice" in usernames
    assert "adminuser" in usernames

    etag_page = res_page.headers.get("etag")
    assert etag_page is not None
    cond_res = client.get("/directory?page=true", headers={"Accept": "application/json", "If-None-Match": etag_page})
    assert cond_res.status_code == 304

    res_html = client.get("/directory", headers={"Accept": "text/html"})
    assert res_html.status_code == 200
    assert "text/html" in res_html.headers.get("content-type", "")
    assert "Public directory" in res_html.text
    assert "Alice In Wonderland" in res_html.text
    assert "@alice" in res_html.text
    assert "Default knowledge base" in res_html.text
    assert "Log in" in res_html.text

    res_dest_html = client.get("/directory", headers={"Sec-Fetch-Dest": "document"})
    assert res_dest_html.status_code == 200
    assert "text/html" in res_dest_html.headers.get("content-type", "")


def test_network_mode_root_routing(tmp_path: Path):
    s, ids_dict = _setup_network_env(tmp_path)
    app = create_app(s)
    client = TestClient(app, base_url=s.public_url, follow_redirects=False)

    res_root = client.get("/")
    assert res_root.status_code == 200
    assert "text/html" in res_root.headers.get("content-type", "")
    assert "Public directory" in res_root.text

    for legacy_url in ("/?doc=doc123&x=1", "/?node=node456", "/?theme=theme789", "/?filter=alpha"):
        res = client.get(legacy_url)
        assert res.status_code == 200, legacy_url
        assert "location" not in res.headers, legacy_url
        assert "Public directory" in res.text, legacy_url


def test_single_mode_serves_the_account_directory_and_the_old_path_is_gone(tmp_path: Path):
    db_file = tmp_path / "claire.db"
    conn = _init_test_db(db_file)
    store = accounts_store.AccountStore(conn)
    assert store.server_mode() == "single"
    conn.close()

    s = Settings(
        CLAIRE_DB_PATH=str(db_file),
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN="127.0.0.1:8765",
    )
    app = create_app(s)
    client = TestClient(app, base_url=s.public_url, follow_redirects=False)

    # The public account directory is in both server modes. The old path ``/explore/accounts`` is removed in each mode (no redirect: there are no external API consumers).
    assert client.get("/directory", headers={"Accept": "application/json"}).status_code == 200
    assert client.head("/directory", headers={"Accept": "application/json"}).status_code == 200
    assert client.get("/explore/accounts").status_code == 404
    assert client.get("/explore/federation").status_code == 404

    # In single mode ``/`` gives 302 to ``/@{username}/`` after the first setup, and the target is the workspace of the admin, not the directory (KNOWLEDGE_FEDERATION_DESIGN.md Section 15 rule 2).
    username = complete_admin_setup(db_file)
    root_res = client.get("/")
    assert root_res.status_code == 302
    assert root_res.headers["location"] == f"/@{username}/"
    workspace = client.get(root_res.headers["location"])
    assert workspace.status_code == 200
    assert "Public directory" not in workspace.text


def test_account_filtering_profile_public_and_status(tmp_path: Path):
    s, ids_dict = _setup_network_env(tmp_path)
    app = create_app(s)
    client = TestClient(app, base_url=s.public_url, follow_redirects=False)

    res = client.get("/directory?page=true", headers={"Accept": "application/json"})
    assert res.status_code == 200
    items = res.json()["orderedItems"]
    usernames = {it["username"] for it in items}

    assert "bob" not in usernames
    assert "carol" not in usernames
    assert "dave" not in usernames
    assert "alice" in usernames
    assert "adminuser" in usernames

    html_res = client.get("/directory", headers={"Accept": "text/html"})
    assert "Bob Builder" not in html_res.text
    assert "@bob" not in html_res.text
    assert "Carol Singer" not in html_res.text
    assert "@carol" not in html_res.text
    assert "Dave Diver" not in html_res.text
    assert "@dave" not in html_res.text


def test_empty_state_rendering(tmp_path: Path):
    db_file = tmp_path / "claire.db"
    conn = _init_test_db(db_file)
    store = accounts_store.AccountStore(conn)
    store.set_setting("mode", "network", updated_by=1)
    conn.execute("UPDATE accounts SET profile_public=0")
    conn.commit()
    conn.close()

    s = Settings(
        CLAIRE_DB_PATH=str(db_file),
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN="127.0.0.1:8765",
    )
    app = create_app(s)
    client = TestClient(app, base_url=s.public_url, follow_redirects=False)

    res = client.get("/directory", headers={"Accept": "text/html"})
    assert res.status_code == 200
    assert "There are no public accounts" in res.text
    assert "Log in" in res.text

    res_root = client.get("/")
    assert res_root.status_code == 200
    assert "There are no public accounts" in res_root.text


def test_public_directory_authenticated_user_navigation_e2e(tmp_path: Path):
    """End-to-end user navigation flow for authenticated session in network mode."""
    s, ids_dict = _setup_network_env(tmp_path)
    conn = dbm.connect_existing(ids_dict["db_file"])
    try:
        session_token = accounts_store.create_account_session(
            conn, account_id=ids_dict["alice_id"], scope="owner"
        )
        conn.commit()
    finally:
        conn.close()

    app = create_app(s)
    client = TestClient(app, base_url=s.public_url, follow_redirects=False)

    anon_res = client.get("/directory", headers={"Accept": "text/html"})
    assert anon_res.status_code == 200
    assert 'href="/login"' in anon_res.text
    assert 'action="/logout"' not in anon_res.text

    client.cookies.set("claire_session", session_token)
    auth_res = client.get("/directory", headers={"Accept": "text/html"})
    assert auth_res.status_code == 200
    assert "My workspace" in auth_res.text
    assert 'href="/@alice/"' in auth_res.text
    assert 'action="/logout"' in auth_res.text
    assert "Log out" in auth_res.text

    ws_res = client.get("/@alice/")
    assert ws_res.status_code == 200
    assert "Entities" in ws_res.text
    assert "Public directory" not in ws_res.text

    # Fixed workspace /@alice/documents and /@alice/entities open directly; retired /@alice/read/doc1 returns 404; /@alice/?doc=doc1 no longer 308 redirects; /silvercord/{token}/workspace opens the shared permalink workspace.
    from claire.store import permalinks

    assert client.get("/@alice/documents", follow_redirects=False).status_code == 200
    assert client.get("/@alice/entities", follow_redirects=False).status_code == 200
    assert client.get("/@alice/read/doc1", follow_redirects=False).status_code == 404
    assert client.get("/@alice/?doc=doc1", follow_redirects=False).status_code == 200
    conn = dbm.connect_existing(ids_dict["db_file"])
    try:
        tok = permalinks.ensure_document(conn, "doc1", 10)
        conn.commit()
    finally:
        conn.close()
    permalink_url = permalinks.path_of("document", tok)
    permalink_res = client.get(permalink_url, follow_redirects=False)
    assert permalink_res.status_code == 200
    assert f"{permalink_url}/workspace" in permalink_res.text
    permalink_ws_res = client.get(f"{permalink_url}/workspace", follow_redirects=False)
    assert permalink_ws_res.status_code == 200
    assert "Entities" in permalink_ws_res.text
    assert '<meta name="claire-open-item" content="document:doc1"/>' in permalink_ws_res.text
