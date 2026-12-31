from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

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
        assert res_prefs_unauthed.status_code == 404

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

        for method in ("GET", "HEAD"):
            res_prefs = client.request(method, "/syndication/preferences", headers=headers, follow_redirects=False)
            assert res_prefs.status_code == 404, method


def test_old_prototype_route_is_removed(syndication_env) -> None:
    """RD20: the prototype left the app path. ``/prototype/syndication`` is 404 like any path not in ROUTE_POLICY."""
    with TestClient(syndication_env.app, base_url="http://127.0.0.1:8765") as client:
        headers = syndication_env.owner_headers
        for method in ("GET", "HEAD"):
            assert client.request(method, "/prototype/syndication", headers=headers).status_code == 404, method
            assert client.request(method, "/prototype/syndication").status_code in {401, 404}, method


@pytest.mark.parametrize("tab", [None, "reader", "feeds", "tags", "rules", "opml", "mcp", "webmcp", "idp", "userdb", "nope"])
@pytest.mark.parametrize("role", ["owner", "write", "readonly", None])
def test_legacy_preferences_route_returns_404(syndication_env, tab, role) -> None:
    with TestClient(syndication_env.app, base_url="http://127.0.0.1:8765") as client:
        headers = (
            syndication_env.owner_headers
            if role == "owner"
            else (syndication_env.write_headers if role == "write" else (syndication_env.readonly_headers if role == "readonly" else {}))
        )
        url = "/syndication/preferences" + (f"?tab={tab}" if tab is not None else "")
        for method in ("GET", "HEAD"):
            res = client.request(method, url, headers=headers, follow_redirects=False)
            assert res.status_code == 404, (method, role, tab)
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


def test_syndication_single_mode_config_puts_personal_kb_first(syndication_env) -> None:
    import json
    import re
    from claire.store.knowledge_base import KnowledgeBaseManager

    settings = SimpleNamespace(db_file=syndication_env.db_file, data_dir=syndication_env.db_file.parent)
    mgr = KnowledgeBaseManager(cast(Any, settings))
    shared = mgr.define_kb("Shared Real", knowledge_type="real", is_public=True, account_id=1)

    with TestClient(syndication_env.app, base_url="http://127.0.0.1:8765") as client:
        res = client.get("/syndication", headers=syndication_env.owner_headers)
        assert res.status_code == 200
        m_active = re.search(r"activeKbId:\s*(\d+),", res.text)
        m_kbs = re.search(r"kbs:\s*(\[.*?\])\s*\n", res.text)
        assert m_active is not None and m_kbs is not None
        kbs = json.loads(m_kbs.group(1))
        assert int(m_active.group(1)) == 0
        assert [kb["id"] for kb in kbs] == [0, shared.id]
        assert kbs[0]["is_personal"] is True

