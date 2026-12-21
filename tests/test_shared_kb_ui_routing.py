"""Interface contract tests for Shared KB frontend routes, console isolation, and account/admin summaries."""

from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from claire.core import ids
from claire.api import server
from claire.api.accounts_routes import admin as admin_routes
from claire.core.config import Settings
from claire.store import accounts as accounts_store
from claire.store import db as dbm
from claire.store import themes as themes_store
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.secrets import reset_secret_service
from tests.auth_helpers import bearer_headers


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch):
    reset_secret_service()
    for key in list(os.environ):
        if key.startswith("CLAIRE_"):
            monkeypatch.delenv(key, raising=False)
    yield
    reset_secret_service()


@pytest.fixture
def ui_env(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    db_file = data_dir / "claire.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    salt = dbm.read_id_salt(conn)
    now = time.time()
    admin_pub = ids.timestamp_id("accounts", salt=salt, unix_ms=int(now * 1000) + 1)
    alice_pub = ids.timestamp_id("accounts", salt=salt, unix_ms=int(now * 1000) + 2)
    conn.execute(
        "UPDATE accounts SET public_id=?, username='opadmin', role='admin', status='active', display_name='Op Admin', profile_public=1 WHERE id=1",
        (admin_pub,),
    )
    conn.execute(
        "INSERT INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) VALUES (2, ?, 'alice', 'member', 'active', 'Alice', 1, ?, ?, ?)",
        (alice_pub, now, now, now),
    )
    accounts_store.AccountStore(conn).set_setting("mode", "network", updated_by=1)
    conn.commit()
    conn.close()

    settings = Settings(
        db_path=str(db_file),
        fqdn="127.0.0.1:8765",
        environment="development",
    )
    manager = KnowledgeBaseManager(settings)
    manager.define_kb("Alice Personal", is_personal=True, is_public=False, account_id=2)
    shared = manager.define_kb("Team Korea", account_id=2, knowledge_type="real")
    conn = dbm.connect(db_file)
    theme = themes_store.create_theme(conn, label="Korean geography", knowledge_type="real")
    themes_store.update_theme(conn, int(theme["id"]), state="active")
    conn.execute("INSERT INTO documents (id, kb_id, title, url, fetched_at) VALUES (?, ?, ?, ?, ?)", ("doc_1", shared.id, "Shared Doc", "https://example.com/doc_1", now))
    conn.commit()
    conn.close()
    app = server.create_app(settings)
    admin_hdr = bearer_headers(settings, account_id=1, scope="owner")
    alice_hdr = bearer_headers(settings, account_id=2, scope="owner")
    client = TestClient(app, base_url=settings.public_url, follow_redirects=False)
    numbers = SimpleNamespace(kb=ids.format_public_id(shared.number), personal=ids.format_public_id(manager.personal_kb_for(2).number), theme=ids.format_public_id(int(theme["number"])))
    return client, admin_hdr, alice_hdr, numbers


def test_shared_kb_console_routes_and_admin_isolation(ui_env):
    client, admin_hdr, alice_hdr, numbers = ui_env

    # Settings KB works for active owners and isolates admin bundles, scripts, catalog keys, and links.
    resp = client.get("/settings/kb", headers=alice_hdr)
    assert resp.status_code == 200
    assert 'id="settings-kb-host"' in resp.text
    assert 'data-active-area="settings"' in resp.text
    assert 'data-active-section="kb"' in resp.text
    assert "console_kb.js" in resp.text
    assert "console_admin.js" not in resp.text
    assert "/admin/" not in resp.text
    assert "console.js.admin." not in resp.text
    assert 'href="/moderation/oversight"' not in resp.text
    assert 'href="/moderation/themes"' not in resp.text
    assert 'id="moderationlinkbtn"' not in resp.text
    assert client.get("/settings/kb").status_code == 404

    # Embedded syndication Stage 3 includes KB management for owners while strictly stripping admin DOM/scripts/keys.
    synd_alice = client.get("/syndication", headers=alice_hdr)
    assert synd_alice.status_code == 200
    assert 'id="settings-kb-manage-host"' in synd_alice.text
    assert 'id="mediate-oversight-panel"' not in synd_alice.text
    assert 'id="mediate-themes-panel"' not in synd_alice.text
    assert "console_admin.js" not in synd_alice.text
    assert "console.js.admin." not in synd_alice.text
    assert "/admin/" not in synd_alice.text
    assert "isAdmin: false" in synd_alice.text

    # Retired /moderation* and /settings/kb/{n} routes return 404 for owners, admins, and anonymous callers.
    for retired in (
        "/moderation",
        f"/moderation?kb={numbers.personal}",
        f"/moderation?kb={numbers.kb}",
        "/moderation/kb",
        f"/moderation/kb?kb={numbers.kb}&tab=merge&merge=5",
        f"/moderation/kb/{numbers.kb}?tab=layers",
        "/moderation?kb=nonexistent",
        "/moderation/kb?kb=nonexistent",
        "/moderation/kb/42",
        f"/moderation/kb/{numbers.personal}",
        "/settings/kb/42",
        f"/settings/kb/{numbers.personal}",
        "/@alice/settings/kb",
        "/@alice/admin/kb",
        "/@alice/moderation",
        "/@alice/moderation/kb",
        "/@alice/moderation/oversight",
        "/@alice/moderation/themes",
        f"/kb/{numbers.kb}/moderation/oversight",
        "/moderation/oversight",
        "/moderation/themes",
    ):
        assert client.get(retired, headers=admin_hdr).status_code == 404, retired
        assert client.get(retired, headers=alice_hdr).status_code == 404, retired
        assert client.get(retired).status_code == 404, retired

    synd_adm = client.get("/syndication", headers=admin_hdr)
    assert synd_adm.status_code == 200
    assert 'id="mediate-oversight-panel"' in synd_adm.text and 'id="admin-kb-host"' in synd_adm.text
    assert 'id="mediate-themes-panel"' in synd_adm.text and 'id="admin-themes-host"' in synd_adm.text
    assert "console_admin.js" in synd_adm.text
    assert "console.js.admin." in synd_adm.text
    assert "isAdmin: true" in synd_adm.text

    # Legacy console paths (/settings/kb/manage, /settings/kb/{n}, /settings/themes, /admin/kb, /admin/themes, /moderation/*) are retired and return 404.
    for method in ("GET", "HEAD"):
        for hdrs in ({}, alice_hdr, admin_hdr):
            for legacy_path in (
                "/settings/kb/manage",
                f"/settings/kb/{numbers.kb}",
                "/settings/themes",
                "/admin/kb",
                "/admin/themes",
                "/moderation",
                "/moderation/kb",
                "/moderation/oversight",
                "/moderation/themes",
            ):
                assert client.request(method, legacy_path, headers=hdrs).status_code == 404, (method, legacy_path)


def test_public_kb_and_themes_paths_give_html_to_a_browser_and_json_to_an_api_client(ui_env):
    """One path has two forms (namespace design Section 6.5): the HTML page of the public views for a navigation, the JSON of the backend for an API client."""
    client, _admin_hdr, alice_hdr, numbers = ui_env
    html_hdr, json_hdr = {"Accept": "text/html"}, {"Accept": "application/json"}

    kb_redir = client.get("/kb", headers=html_hdr)
    assert (kb_redir.status_code, kb_redir.headers["location"]) == (308, "/themes")
    kb_redir_q = client.get("/kb?knowledge_type=real", headers=html_hdr)
    assert (kb_redir_q.status_code, kb_redir_q.headers["location"]) == (308, "/themes?knowledge_type=real")

    for path, view in (
        ("/themes", 'data-public-view="themes_list"'),
        (f"/themes/{numbers.theme}/", 'data-public-view="theme_detail"'),
    ):
        resp = client.get(path, headers=html_hdr)
        assert resp.status_code == 200, path
        assert resp.headers["content-type"].startswith("text/html") and "Accept" in resp.headers["vary"]
        assert view in resp.text
        assert 'id="public-bar"' in resp.text
        assert 'id="palettetrigger"' in resp.text
        assert 'id="hamburger-btn"' in resp.text
        assert "shared_ui.js" in resp.text and "public_kb.js" in resp.text
        assert "console_admin.js" not in resp.text

    # Bare GET /kb/{number}/ HTML renders the Common Workspace Home (WORKSPACE_HTML).
    kb_home = client.get(f"/kb/{numbers.kb}/", headers=html_hdr)
    assert kb_home.status_code == 200
    assert kb_home.headers["content-type"].startswith("text/html") and "Accept" in kb_home.headers["vary"]
    assert "data-public-view" not in kb_home.text
    for marker in ('id="homewrap"', 'id="home-shared-manage"', 'id="home-shared-members"', 'id="bar"', 'id="palettetrigger"', 'id="hamburger-btn"', f'content="/kb/{numbers.kb}/"'):
        assert marker in kb_home.text, marker
    assert "console_admin.js" not in kb_home.text

    # The JSON form of the same paths.
    kb_list = client.get("/kb", headers=json_hdr).json()
    assert [kb["number"] for kb in kb_list["knowledge_bases"]] == [numbers.kb]
    kb_item = client.get(f"/kb/{numbers.kb}/", headers={**alice_hdr, **json_hdr}).json()["knowledge_base"]
    assert (kb_item["number"], kb_item["label"], kb_item["role"]) == (numbers.kb, "Team Korea", "moderator")
    assert kb_item == next(kb for kb in client.get("/kb", headers={**alice_hdr, **json_hdr}).json()["knowledge_bases"] if kb["number"] == numbers.kb)
    assert [t["number"] for t in client.get("/themes", headers=json_hdr).json()["themes"]] == [numbers.theme]
    assert client.get(f"/themes/{numbers.theme}/", headers=json_hdr).json()["label"] == "Korean geography"

    # Fixed workspace section paths replace legacy ?doc=/?node= redirects on /kb/{number}/; the retired /read and /read/{doc_id} paths return 404.
    kb_docs = client.get(f"/kb/{numbers.kb}/documents", headers=html_hdr)
    assert kb_docs.status_code == 200 and "data-public-view" not in kb_docs.text
    kb_entities = client.get(f"/kb/{numbers.kb}/entities", headers=html_hdr)
    assert kb_entities.status_code == 200 and "data-public-view" not in kb_entities.text
    assert client.get(f"/kb/{numbers.kb}/read", headers=html_hdr).status_code == 404
    assert client.get(f"/kb/{numbers.kb}/read/doc_1", headers=html_hdr).status_code == 404
    assert client.get(f"/kb/{numbers.kb}/?doc=doc_1", headers=html_hdr, follow_redirects=False).status_code == 200

    # The path without the last slash, an unknown number, and the paths that are not mounted any more.
    redir = client.get(f"/kb/{numbers.kb}", headers=html_hdr)
    assert redir.status_code == 308 and redir.headers["location"] == f"/kb/{numbers.kb}/"
    for path in ("/kb/123/", "/themes/456/", "/explore/themes", f"/explore/themes/{numbers.theme}"):
        assert client.get(path, headers=html_hdr).status_code == 404, path

    # A signed-in navigation gets the same page.
    themes_html = client.get("/themes", headers={**alice_hdr, **html_hdr})
    assert themes_html.status_code == 200
    assert 'data-public-view="themes_list"' in themes_html.text

    # /account/profile has no control for the deletion of the account: an account cannot ask for its own deletion, thus the option "Delete my activity records" is only a field of the purge action of the admin. /account/mcp has the kb notice.
    acc_html = client.get("/account/profile", headers=alice_hdr).text
    assert 'id="pref-delete-activity"' not in acc_html
    assert 'id="pref-delete-preview-btn"' not in acc_html

    mcp_html = client.get("/account/mcp", headers=alice_hdr).text
    assert "kb_required" in mcp_html

    fed_html = client.get("/admin/federation", headers=_admin_hdr).text
    assert 'id="admin-federation-tabs"' in fed_html
    assert 'id="admin-fed-auto-contrib-toggle"' in fed_html
    assert 'id="admin-federation-signed-get"' in fed_html
    assert 'id="admin-federation-known-host"' in fed_html
    assert 'id="admin-federation-journal-host"' in fed_html

    prov_html = client.get("/admin/providers", headers=_admin_hdr).text
    assert 'id="admin-providers-embed-host"' in prov_html


def test_admin_accounts_html_renders_reputation_mod_count_and_sole_moderator_warning():
    html = admin_routes._render_admin_accounts_html(
        mode="network",
        items=[
            {
                "public_id": "10",
                "username": "opadmin",
                "role": "admin",
                "status": "active",
                "created_at": 1700000000.0,
                "activated_at": 1700000000.0,
                "theme_count": 1,
            },
            {
                "public_id": "20",
                "username": "mod_suspended",
                "role": "member",
                "status": "suspended",
                "created_at": 1700000000.0,
                "activated_at": 1700000000.0,
                "theme_count": 1,
                "has_provider_key": False,
                "reputation": "limited",
                "moderated_kb_count": 2,
                "sole_moderator": True,
            },
        ],
        retired=[],
        tier_dict={},
    )
    assert "limited" in html
    assert "Suspended sole moderator" in html
    assert ">2<" in html


def test_workspace_fixed_paths_and_documents_html_vs_json_content_negotiation(ui_env):
    """User Home and Shared KB fixed section paths (/documents, /entities) serve workspace HTML; /documents returns JSON for non-HTML clients; /graph is strictly JSON; /read and item paths return 404."""
    client, admin_hdr, alice_hdr, numbers = ui_env
    html_hdr = {"Accept": "text/html"}
    doc_hdr = {"Sec-Fetch-Dest": "document"}
    json_hdr = {"Accept": "application/json"}

    # Signed-in owner on private personal KB gets workspace HTML for /documents and /entities; /read and item paths return 404.
    for retired in ("/@alice/read", "/@alice/read/doc_1", "/@alice/graph/ent_1"):
        assert client.get(retired, headers={**alice_hdr, **html_hdr}).status_code == 404, retired
    for path in ("/@alice/documents", "/@alice/entities"):
        resp = client.get(path, headers={**alice_hdr, **html_hdr})
        assert resp.status_code == 200, path
        assert resp.headers["content-type"].startswith("text/html"), path
        assert 'id="homewrap"' in resp.text, path
        assert "console_admin.js" not in resp.text, path

    # /@alice/documents negotiates HTML (Accept: text/html or Sec-Fetch-Dest: document) vs JSON list with exact Vary header.
    for browser_hdr in (html_hdr, doc_hdr):
        docs_html = client.get("/@alice/documents", headers={**alice_hdr, **browser_hdr})
        assert docs_html.status_code == 200
        assert docs_html.headers["content-type"].startswith("text/html")
        assert "Cookie, Authorization, Sec-Fetch-Dest, Accept" in docs_html.headers["vary"]
    docs_json = client.get("/@alice/documents", headers={**alice_hdr, **json_hdr})
    assert docs_json.status_code == 200
    assert docs_json.headers["content-type"].startswith("application/json")
    assert "Cookie, Authorization, Sec-Fetch-Dest, Accept" in docs_json.headers["vary"]
    assert isinstance(docs_json.json()["documents"], list)

    # /@alice/graph always returns JSON graph data, even for browser Accept/Sec-Fetch-Dest headers.
    for req_hdr in (html_hdr, doc_hdr, json_hdr):
        graph_resp = client.get("/@alice/graph", headers={**alice_hdr, **req_hdr})
        assert graph_resp.status_code == 200
        assert graph_resp.headers["content-type"].startswith("application/json")
        g_data = graph_resp.json()
        assert "nodes" in g_data and "edges" in g_data

    # Anonymous visitor on private personal KB gets the private profile page (no workspace #homewrap) on /entities and 404 on JSON /graph and /documents.
    anon_ent = client.get("/@alice/entities", headers=html_hdr)
    assert anon_ent.status_code == 200 and 'id="homewrap"' not in anon_ent.text
    assert client.get("/@alice/graph", headers=json_hdr).status_code == 404
    assert client.get("/@alice/documents", headers=json_hdr).status_code == 404

    # Network mode without namespace prefix returns 404 on /read, /read/{doc_id}, /graph/{entity_id}.
    for root_path in ("/read", "/read/doc_1", "/graph/ent_1"):
        assert client.get(root_path, headers={**alice_hdr, **html_hdr}).status_code == 404, root_path
        assert client.get(root_path, headers={**admin_hdr, **html_hdr}).status_code == 404, root_path

    # Shared KB fixed paths work for HTML; /kb/{number}/graph always returns JSON; /kb/{number}/read is 404.
    for path in (f"/kb/{numbers.kb}/documents", f"/kb/{numbers.kb}/entities"):
        resp = client.get(path, headers={**alice_hdr, **html_hdr})
        assert resp.status_code == 200, path
        assert 'id="homewrap"' in resp.text, path
    assert client.get(f"/kb/{numbers.kb}/read", headers={**alice_hdr, **html_hdr}).status_code == 404
    kb_graph_html_req = client.get(f"/kb/{numbers.kb}/graph", headers={**alice_hdr, **html_hdr})
    assert kb_graph_html_req.status_code == 200 and kb_graph_html_req.headers["content-type"].startswith("application/json")
    assert "nodes" in kb_graph_html_req.json()

    # Theme workspace fixed paths (/documents, /entities) render theme workspace HTML with meta tag and return 404 on non-HTML; /read and /graph return 404; bare /themes/{number}/ ignores ?view=.
    for path in (
        f"/themes/{numbers.theme}/documents",
        f"/themes/{numbers.theme}/entities",
    ):
        ws_resp = client.get(path, headers=html_hdr)
        assert ws_resp.status_code == 200, path
        assert ws_resp.headers["content-type"].startswith("text/html"), path
        assert 'name="claire-theme-workspace"' in ws_resp.text, path
        assert client.get(path, headers=json_hdr).status_code == 404, path
    for retired_theme in (f"/themes/{numbers.theme}/read", f"/themes/{numbers.theme}/graph"):
        assert client.get(retired_theme, headers=html_hdr).status_code == 404, retired_theme
        assert client.get(retired_theme, headers=json_hdr).status_code == 404, retired_theme
    bare_view = client.get(f"/themes/{numbers.theme}/?view=reader", headers=html_hdr)
    assert bare_view.status_code == 200 and 'data-public-view="theme_detail"' in bare_view.text
    assert client.get(f"/themes/{numbers.theme}/?view=graph", headers=json_hdr).status_code == 200
