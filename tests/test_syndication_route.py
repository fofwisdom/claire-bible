from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from bible.web.pages import inline_bundles
from claire.api.server import create_app
from claire.i18n import load_catalog
from claire.store import db as dbm
from tests.auth_helpers import bearer_headers


@pytest.fixture
def syndication_env(tmp_path: Path):
    db_file = tmp_path / "claire.db"
    vault_dir = tmp_path / "vault"
    vault_dir.mkdir(parents=True, exist_ok=True)
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    conn.close()

    settings = SimpleNamespace(
        db_file=db_file,
        data_dir=tmp_path,
        vault_dir=vault_dir,
        db_path=str(db_file),
        vault_path=str(vault_dir),
        environment="development",
        public_url="http://127.0.0.1:8765/",
        cors_allowed_origins="",
        inject_host="127.0.0.1",
        inject_port=8765,
        multi_theme=False,
    )

    class DummyService:
        def __init__(self, s):
            self.s = s
            self.provider = SimpleNamespace()

    app = create_app(settings, service=DummyService(settings))
    return SimpleNamespace(
        app=app,
        db_file=db_file,
        owner_headers=bearer_headers(db_file, scope="owner"),
        write_headers=bearer_headers(db_file, scope="write"),
        readonly_headers=bearer_headers(db_file, scope="readonly"),
    )


def test_syndication_and_preferences_routes_io_interface(syndication_env) -> None:
    with TestClient(syndication_env.app, base_url="http://127.0.0.1:8765") as client:
        # Gate G8: Unauthenticated access is forbidden or not found
        res_unauthed = client.get("/syndication")
        assert res_unauthed.status_code in {401, 404}
        res_prefs_unauthed = client.get("/syndication/preferences")
        assert res_prefs_unauthed.status_code in {401, 404}

        headers = syndication_env.owner_headers
        res_public = client.get("/syndication", headers=headers)
        assert res_public.status_code == 200
        # The markup and the request values are in the page of the request. The page gets its code through the page bundles that it names: ``full`` is the page with the content of these bundles.
        full = inline_bundles(res_public.text)
        assert "Claire Bible — Syndication" in res_public.text
        assert "authScope: 'owner'" in res_public.text
        assert 'data-layout="three-panel"' in res_public.text
        assert 'data-list-style="list"' in res_public.text
        assert 'id="btn-toggle-list-style"' in res_public.text
        assert 'id="btn-toggle-layout"' in res_public.text
        assert 'id="headlines-container"' in res_public.text
        # Entry links point straight to the root-mounted /settings/* console (D1, P4).
        assert "/syndication/preferences" not in full
        for path in ("/settings/reader", "/settings/tags"):
            assert f'data-settings-path="{path}"' in res_public.text, path
        # The sections of the retired connected-account model are gone (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.9).
        for path in ("/settings/connections", "/settings/outbound"):
            assert path not in full, path
        assert 'name="claire-storage-key" content="a' in res_public.text
        assert "claireSyndicationPrefs_v2" not in full
        assert 'PREFS_SLOT_PREFIX: "claire_synd_prefs_v2:"' in full
        # The text of the reader comes from the catalogs (static/locales/{en,ko}.json).
        for key in ("synd.kb.reader.entities_label", "synd.kb.publish.published_badge", "synd.kb.dispatch.action"):
            assert f'tr("{key}")' in full, key
        assert "/prototype/syndication" not in full

        # Live /syndication does not ship fake seeds or simulated federation prototypes.
        assert "CLAIRE_SYND_SEEDS" not in full
        assert "CLAIRE_SYND_CLIENT_FACTORY" not in full
        assert "CLAIRE_SYND_PEERS_FACTORY" not in full
        assert "/api/peers/publications" not in full
        assert "/api/syndication/dispatch" in full
        assert "/api/syndication/dispatches" in full

        # Four list styles: list / compact / card / roomy.
        for style in ("list", "compact", "card", "roomy"):
            assert f'data-set-list-style="{style}"' in res_public.text
        # The labels come from the catalogs; the page has the keys and the glyphs.
        for glyph, style in (("☰", "list"), ("≡", "compact"), ("▤", "card"), ("▭", "roomy")):
            assert f'{style}: {{ icon: "{glyph}", label: "synd.kb.list_style.{style}", desc: "synd.kb.list_style.{style}_desc" }}' in full
        for paren in ("(리스트)", "(컴팩트)", "(카드)", "(루미)"):
            assert paren not in full
        catalog_en = load_catalog("en")
        assert catalog_en["synd.kb.list_style.compact"] == "Compact"
        assert catalog_en["synd.kb.list_style.roomy"] == "Roomy"

        res_head = client.head("/syndication", headers=headers)
        assert res_head.status_code == 200

        res_prefs = client.get("/syndication/preferences", headers=headers, follow_redirects=False)
        assert res_prefs.status_code == 302
        assert res_prefs.headers["location"] == "/settings/reader"

        res_prefs_head = client.head("/syndication/preferences", headers=headers, follow_redirects=False)
        assert res_prefs_head.status_code == 302
        assert res_prefs_head.headers["location"] == "/settings/reader"


def test_old_prototype_route_is_removed(syndication_env) -> None:
    """RD20: the prototype left the app path. ``/prototype/syndication`` is 404 like any path not in ROUTE_POLICY."""
    with TestClient(syndication_env.app, base_url="http://127.0.0.1:8765") as client:
        headers = syndication_env.owner_headers
        for method in ("GET", "HEAD"):
            assert client.request(method, "/prototype/syndication", headers=headers).status_code == 404, method
            assert client.request(method, "/prototype/syndication").status_code in {401, 404}, method


# D4 / design §2.2: legacy ?tab= → /settings/* (or /admin/* for the admin).
LEGACY_TAB_TABLE = [
    (None, "/settings/reader", "/settings/reader"),
    ("reader", "/settings/reader", "/settings/reader"),
    ("feeds", "/settings/feeds", "/settings/feeds"),
    ("tags", "/settings/tags", "/settings/tags"),
    ("rules", "/settings/rules", "/settings/rules"),
    ("opml", "/settings/opml", "/settings/opml"),
    ("mcp", "/account/mcp", "/account/mcp"),
    ("webmcp", "/account/webmcp", "/account/webmcp"),
    ("idp", "/admin/idp", "/account/profile"),
    ("userdb", "/admin/accounts", "/account/profile"),
]


def _legacy_prefs_url(tab: str | None, theme: str | None = None) -> str:
    params = []
    if tab is not None:
        params.append(f"tab={tab}")
    if theme is not None:
        params.append(f"kb={theme}")
    return "/syndication/preferences" + ("?" + "&".join(params) if params else "")


@pytest.mark.parametrize("tab, admin_target, _member_target", LEGACY_TAB_TABLE)
def test_legacy_preferences_tab_redirects_admin(syndication_env, tab, admin_target, _member_target) -> None:
    with TestClient(syndication_env.app, base_url="http://127.0.0.1:8765") as client:
        headers = syndication_env.owner_headers
        for method in ("GET", "HEAD"):
            res = client.request(method, _legacy_prefs_url(tab), headers=headers, follow_redirects=False)
            assert res.status_code == 302, (method, tab)
            assert res.headers["location"] == admin_target, (method, tab)
            assert res.headers["cache-control"] == "no-store"
            assert "@" not in res.headers["location"]


def test_legacy_preferences_preserves_valid_theme_for_settings_targets(syndication_env) -> None:
    with TestClient(syndication_env.app, base_url="http://127.0.0.1:8765") as client:
        headers = syndication_env.owner_headers
        kb0 = client.get("/kb", headers=headers).json()["personal_kb"]["number"]
        base = client.get(f"/syndication/preferences?tab=feeds&kb={kb0}", headers=headers, follow_redirects=False)
        assert base.status_code == 302
        location = base.headers["location"]
        assert location.startswith("/settings/feeds?kb=")
        theme_ref = location.split("?kb=", 1)[1]
        assert theme_ref
        # The console accepts the canonical ref it gets.
        console = client.get(location, headers=headers, follow_redirects=False)
        assert console.status_code == 200
        # Admin-only targets are not theme-scoped: ?kb= is dropped.
        idp = client.get(f"/syndication/preferences?tab=idp&kb={kb0}", headers=headers, follow_redirects=False)
        assert idp.status_code == 302 and idp.headers["location"] == "/admin/idp"


@pytest.mark.parametrize("url", [
    "/syndication/preferences?tab=nope",
    "/syndication/preferences?tab=",
    "/syndication/preferences?tab=READER",
    "/syndication/preferences?kb=nope",
    "/syndication/preferences?tab=reader&kb=nope",
    "/syndication/preferences?tab=nope&kb=0",
])
def test_legacy_preferences_unknown_tab_or_theme_is_404(syndication_env, url) -> None:
    with TestClient(syndication_env.app, base_url="http://127.0.0.1:8765") as client:
        headers = syndication_env.owner_headers
        res = client.get(url, headers=headers, follow_redirects=False)
        assert res.status_code == 404, url
        assert "location" not in res.headers


@pytest.mark.parametrize("role", ["write", "readonly", None])
def test_legacy_preferences_requires_owner(syndication_env, role) -> None:
    with TestClient(syndication_env.app, base_url="http://127.0.0.1:8765") as client:
        headers = syndication_env.write_headers if role == "write" else (syndication_env.readonly_headers if role == "readonly" else {})
        for tab in ("reader", "idp", "nope"):
            res = client.get(f"/syndication/preferences?tab={tab}", headers=headers, follow_redirects=False)
            assert res.status_code in {401, 403, 404}, (role, tab)
            assert "location" not in res.headers


def test_live_syndication_ships_no_prototype_seeds(syndication_env) -> None:
    """The live /syndication page has no mock seeds or simulated federation factories."""
    with TestClient(syndication_env.app, base_url="http://127.0.0.1:8765") as client:
        owner_headers = syndication_env.owner_headers
        res_live = client.get("/syndication", headers=owner_headers)
        assert res_live.status_code == 200
        # The page gets its code through the page bundles that it names.
        live = inline_bundles(res_live.text)
        assert "CLAIRE_SYND_SEEDS" not in live
        assert "CLAIRE_SYND_CLIENT_FACTORY" not in live
        assert "CLAIRE_SYND_PEERS_FACTORY" not in live
        assert "/api/peers/publications" not in live
        assert "/api/syndication/dispatch" in live

