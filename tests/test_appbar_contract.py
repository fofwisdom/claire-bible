"""Anti-divergence contract tests for the unified Claire Bible application bar and CSS isolation."""

from __future__ import annotations

import os
import re
import time
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from claire.api import server
from claire.core.config import Settings
from claire.store import accounts as accounts_store, db as dbm
from claire.store.secrets import reset_secret_service

ROOT = Path(__file__).resolve().parents[1]
CSS_DIR = ROOT / "src" / "bible" / "static" / "css"
PUBLIC_URL = "http://127.0.0.1:8765"
VOID_TAGS = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"})


class _AppbarInspector(HTMLParser):
    """Parse `<header class="appbar">` and collect structural invariants."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.header_count = 0
        self.inputs_in_header = 0
        self.ids: list[str] = []
        self.addbtn_attrs: dict[str, str] | None = None
        self.brand_attrs: dict[str, str] | None = None
        self.pub_nav_hrefs: list[str] = []
        self.center_tab_ids: list[str] = []
        self.center_tab_current: dict[str, str | None] = {}
        self.kb_wraps: list[dict[str, str]] = []
        self.kb_selects: list[dict[str, str]] = []
        self.login_links: int = 0
        self._in_header = 0
        self._in_pub_nav = 0
        self._in_centertabs = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._visit(tag, attrs, self_closing=(tag.lower() in VOID_TAGS))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._visit(tag, attrs, self_closing=True)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if self._in_centertabs > 0 and t == "nav":
            self._in_centertabs -= 1
        if self._in_pub_nav > 0 and t == "nav":
            self._in_pub_nav -= 1
        if self._in_header > 0 and t == "header":
            self._in_header -= 1

    def _visit(self, tag: str, attrs: list[tuple[str, str | None]], *, self_closing: bool) -> None:
        t = tag.lower()
        attr_map = {k.lower(): ("" if v is None else v) for k, v in attrs}
        classes = set(attr_map.get("class", "").split())
        if t == "header" and "appbar" in classes:
            self.header_count += 1
            if not self_closing:
                self._in_header += 1
            return
        if self._in_header <= 0:
            return
        if not self_closing and t == "header":
            self._in_header += 1
        el_id = attr_map.get("id", "")
        if el_id:
            self.ids.append(el_id)
        if el_id == "addbtn":
            self.addbtn_attrs = attr_map
        if t == "input":
            self.inputs_in_header += 1
        if t == "a" and "brand" in classes:
            self.brand_attrs = attr_map
        if t == "nav" and "pub-appbar-nav" in classes and not self_closing:
            self._in_pub_nav += 1
        if self._in_pub_nav > 0 and t == "a" and "href" in attr_map:
            self.pub_nav_hrefs.append(attr_map["href"])
        if t == "nav" and el_id == "centertabs" and not self_closing:
            self._in_centertabs += 1
        if self._in_centertabs > 0 and el_id.startswith("centertab-"):
            self.center_tab_ids.append(el_id)
            self.center_tab_current[el_id] = attr_map.get("aria-current")
        if t == "div" and "theme-picker-wrap" in classes:
            self.kb_wraps.append(attr_map)
        if t == "select" and "theme-select" in classes:
            self.kb_selects.append(attr_map)
        if t == "a" and attr_map.get("href") == "/login":
            self.login_links += 1


def _inspect_appbar(html_text: str) -> _AppbarInspector:
    parser = _AppbarInspector()
    parser.feed(html_text)
    parser.close()
    return parser


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch):
    reset_secret_service()
    for key in list(os.environ):
        if key.startswith(("CLAIRE_", "GEMINI_")):
            monkeypatch.delenv(key, raising=False)
    yield
    reset_secret_service()


def _setup_app(tmp_path: Path, *, mode: str = "network", environment: str = "development", provider: str = "mock", gemini_api_key: str = "", fqdn: str = PUBLIC_URL) -> SimpleNamespace:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_file = data_dir / "claire.db"
    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
        now = time.time()
        store = accounts_store.AccountStore(conn)
        store.complete_setup(1, username="curator_ada", display_name="Curator Ada")
        store.set_setting("mode", mode, updated_by=1)
        conn.execute("UPDATE accounts SET profile_public = 1 WHERE id = 1")
        conn.execute("INSERT INTO knowledge_bases (id, seq, number, label, account_id, is_personal, is_public, knowledge_type, created_at, updated_at) VALUES (10, 10, 1001, 'Shared Atlas', 1, 0, 1, 'real', ?, ?)", (now, now))
        owner_token = accounts_store.create_account_session(conn, account_id=1, scope="owner")
        conn.commit()
    finally:
        conn.close()
    settings = Settings(
        _env_file=None,
        CLAIRE_DB_PATH=str(db_file),
        CLAIRE_PROVIDER=provider,
        CLAIRE_ENVIRONMENT=environment,
        GEMINI_API_KEY=gemini_api_key,
        CLAIRE_FQDN=fqdn,
    )
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name=provider)))
    return SimpleNamespace(client=TestClient(app, base_url=fqdn), owner_token=owner_token, db_file=db_file, data_dir=data_dir)


def test_appbar_html_structural_parity_across_surfaces(tmp_path: Path) -> None:
    """Every public, workspace, syndication, and console surface shares the exact unified header bar contract."""
    env = _setup_app(tmp_path / "net", mode="network")
    auth_headers = {"Cookie": f"claire_session={env.owner_token}", "Accept": "text/html"}

    # Signed-in surfaces in network mode
    signed_in_paths = (
        "/",
        "/themes",
        "/directory",
        "/about",
        "/kb/1001/",
        "/@curator_ada/",
        "/syndication",
        "/account/profile",
        "/settings/reader",
        "/admin/server",
    )
    for path in signed_in_paths:
        env.client.cookies.clear()
        resp = env.client.get(path, headers=auth_headers)
        assert resp.status_code == 200, (path, resp.status_code)
        insp = _inspect_appbar(resp.text)
        assert insp.header_count == 1, path
        assert insp.inputs_in_header == 0, path
        assert insp.brand_attrs is not None, path
        assert insp.brand_attrs.get("id") == "appbar-brand", path
        assert insp.brand_attrs.get("href") == "/", path
        assert "onclick" not in insp.brand_attrs, path
        assert insp.pub_nav_hrefs == ["/themes", "/directory", "/about"], (path, insp.pub_nav_hrefs)
        assert "homelinkbtn" not in insp.ids, path
        assert "syndlink" not in insp.ids, path
        assert "moderationlinkbtn" not in insp.ids, path
        assert "netsearch" not in insp.ids, path
        for req_id in ("palettetrigger", "centertab-group", "centertabs", "centertab-home", "centertab-reader", "centertab-graph", "centertab-syndication", "addbtn", "notifybtn", "queuebtn", "hamburger-btn", "menusyndlink"):
            assert req_id in insp.ids, (path, req_id)
        assert len(insp.kb_selects) == 1, (path, insp.kb_selects)
        kb_sel = insp.kb_selects[0]
        kb_sel_id = kb_sel.get("id", "")
        assert kb_sel_id in ("theme-select", "theme-selector", "console-theme-select"), (path, kb_sel)
        assert insp.ids.index("palettetrigger") < insp.ids.index("centertab-group") < insp.ids.index("centertabs") < insp.ids.index(kb_sel_id) < insp.ids.index("addbtn") < insp.ids.index("notifybtn") < insp.ids.index("queuebtn") < insp.ids.index("hamburger-btn"), path
        assert kb_sel.get("aria-label") == "Select knowledge base", (path, kb_sel)
        assert kb_sel.get("title") == "Select knowledge base", (path, kb_sel)
        assert len(insp.kb_wraps) == 1 and insp.kb_wraps[0].get("title") == "Select knowledge base", (path, insp.kb_wraps)
        header_match = re.search(r'<header class="appbar"[^>]*>.*?</header>', resp.text, re.S)
        assert header_match is not None, path
        assert "knowledge theme" not in header_match.group(0).lower(), path
        assert "지식 테마" not in header_match.group(0), path
        assert insp.center_tab_ids[:3] == ["centertab-home", "centertab-reader", "centertab-graph"], (path, insp.center_tab_ids)
        assert insp.center_tab_ids[-1] == "centertab-syndication", (path, insp.center_tab_ids)
        if path == "/syndication":
            assert insp.center_tab_current.get("centertab-syndication") == "page"

    # Korean locale renders knowledge base selector labels (not legacy "지식 테마 선택")
    ko_headers = {**auth_headers, "Accept-Language": "ko"}
    for path in ("/", "/@curator_ada/", "/syndication", "/settings/reader", "/admin/server"):
        env.client.cookies.clear()
        resp = env.client.get(path, headers=ko_headers)
        assert resp.status_code == 200, (path, resp.status_code)
        insp = _inspect_appbar(resp.text)
        assert len(insp.kb_selects) == 1, (path, insp.kb_selects)
        assert insp.kb_selects[0].get("aria-label") == "지식 베이스 선택", (path, insp.kb_selects[0])
        assert insp.kb_selects[0].get("title") == "지식 베이스 선택", (path, insp.kb_selects[0])
        assert len(insp.kb_wraps) == 1 and insp.kb_wraps[0].get("title") == "지식 베이스 선택", (path, insp.kb_wraps)

    # Anonymous public surfaces in network mode
    for path in ("/", "/themes", "/directory", "/about"):
        env.client.cookies.clear()
        resp = env.client.get(path, headers={"Accept": "text/html"})
        assert resp.status_code == 200, (path, resp.status_code)
        insp = _inspect_appbar(resp.text)
        assert insp.header_count == 1, path
        assert insp.inputs_in_header == 0, path
        assert insp.brand_attrs is not None and insp.brand_attrs.get("href") == "/", path
        assert "onclick" not in insp.brand_attrs, path
        assert insp.pub_nav_hrefs == ["/themes", "/directory", "/about"], (path, insp.pub_nav_hrefs)
        assert "homelinkbtn" not in insp.ids and "syndlink" not in insp.ids, path
        assert "centertabs" not in insp.ids and "addbtn" not in insp.ids, path
        assert insp.login_links == 1, path
        assert "palettetrigger" in insp.ids and "hamburger-btn" in insp.ids, path

    # Single mode parity across workspace, syndication, and console
    single_env = _setup_app(tmp_path / "single", mode="single")
    single_headers = {"Cookie": f"claire_session={single_env.owner_token}", "Accept": "text/html"}
    for path in ("/@curator_ada/", "/syndication", "/settings/reader", "/admin/server"):
        single_env.client.cookies.clear()
        resp = single_env.client.get(path, headers=single_headers)
        assert resp.status_code == 200, (path, resp.status_code)
        insp = _inspect_appbar(resp.text)
        assert insp.header_count == 1 and insp.inputs_in_header == 0, path
        assert insp.brand_attrs is not None and insp.brand_attrs.get("href") == "/", path
        assert insp.pub_nav_hrefs == ["/themes", "/directory", "/about"], path
        assert "homelinkbtn" not in insp.ids and "syndlink" not in insp.ids, path
        assert "centertab-syndication" in insp.ids, path


def test_appbar_css_isolation_no_leaks() -> None:
    """Only appbar.css may style application bar classes; other stylesheets must not leak or override them."""
    appbar_css = (CSS_DIR / "appbar.css").read_text(encoding="utf-8")
    assert "#netsearch" not in appbar_css
    kb_ctrl_match = re.search(r"\.theme-select-control\{([^}]+)\}", appbar_css)
    assert kb_ctrl_match is not None
    kb_ctrl_rule = kb_ctrl_match.group(1)
    assert "height:34px" in kb_ctrl_rule
    assert "background:var(--panel-bg)" in kb_ctrl_rule
    assert "border:1px solid var(--border)" in kb_ctrl_rule
    assert "border-radius:6px" in kb_ctrl_rule

    forbidden_selectors = (
        r"(?<![A-Za-z0-9_-])#netsearch(?![A-Za-z0-9_-])",
        r"(?<![A-Za-z0-9_-])\.bar-brand-group(?![A-Za-z0-9_-])",
        r"(?<![A-Za-z0-9_-])\.appbar-center(?![A-Za-z0-9_-])",
        r"(?<![A-Za-z0-9_-])\.appbar-palette-slot(?![A-Za-z0-9_-])",
        r"(?<![A-Za-z0-9_-])\.appbar-end(?![A-Za-z0-9_-])",
        r"(?<![A-Za-z0-9_-])\.bar-icon-btn(?![A-Za-z0-9_-])",
        r"(?<![A-Za-z0-9_-])\.bar-ingest-btn(?![A-Za-z0-9_-])",
        r"(?<![A-Za-z0-9_-])\.palette-trigger(?![A-Za-z0-9_-])",
        r"(?<![A-Za-z0-9_-])\.pub-appbar-nav(?![A-Za-z0-9_-])",
        r"(?<![A-Za-z0-9_-])\.center-tab-group(?![A-Za-z0-9_-])",
        r"(?<![A-Za-z0-9_-])\.center-tabs(?![A-Za-z0-9_-])",
        r"(?<![A-Za-z0-9_-])\.center-tab-btn(?![A-Za-z0-9_-])",
        r"(?<![A-Za-z0-9_-])\.theme-picker-wrap(?![A-Za-z0-9_-])",
        r"(?<![A-Za-z0-9_-])\.theme-select-control(?![A-Za-z0-9_-])",
        r"(?<![A-Za-z0-9_-])\.theme-select(?![A-Za-z0-9_-])",
    )

    for css_path in sorted(CSS_DIR.glob("*.css")):
        if css_path.name == "appbar.css":
            continue
        stripped = re.sub(r"/\*.*?\*/", "", css_path.read_text(encoding="utf-8"), flags=re.S)
        for lineno, line in enumerate(stripped.splitlines(), 1):
            for pat in forbidden_selectors:
                assert not re.search(pat, line), f"{css_path.name}:{lineno} leaks appbar rule ({pat}): {line}"
            if re.search(r"(?<![A-Za-z0-9_-])\.brand(?![A-Za-z0-9_-])", line):
                assert "shared-page" in line, f"{css_path.name}:{lineno} defines unscoped .brand rule: {line}"
            if re.search(r"(?<![A-Za-z0-9_-])\.appbar(?![A-Za-z0-9_-])", line):
                assert css_path.name == "console_ui.css" and ".console-shell > .appbar" in line, f"{css_path.name}:{lineno} overrides .appbar: {line}"


def test_ingest_controls_disabled_when_account_lacks_api_provider(tmp_path: Path) -> None:
    """When the signed-in account has no usable API provider, #addbtn stays visible and disabled and page bundles set apiProviderAvailable: false."""
    from claire.store import auth_db, provider_keys

    # Production server with no server API key -> admin without BYOK key gets disabled #addbtn and apiProviderAvailable: false.
    prod_env = _setup_app(tmp_path / "prod_no_key", mode="network", environment="production", provider="gemini", gemini_api_key="", fqdn="https://claire.example")
    admin_headers = {"Cookie": f"__Host-claire_session={prod_env.owner_token}", "Accept": "text/html"}
    for path in ("/account/profile", "/settings/reader", "/settings/kb", "/", "/themes", "/directory", "/about"):
        prod_env.client.cookies.clear()
        resp = prod_env.client.get(path, headers=admin_headers)
        assert resp.status_code == 200, (path, resp.status_code)
        insp = _inspect_appbar(resp.text)
        assert insp.addbtn_attrs is not None, path
        assert "hidden" not in insp.addbtn_attrs, path
        assert "disabled" in insp.addbtn_attrs, (path, insp.addbtn_attrs)
        assert insp.addbtn_attrs.get("aria-disabled") == "true", (path, insp.addbtn_attrs)
    for bundle_path in ("/@curator_ada/", "/syndication"):
        prod_env.client.cookies.clear()
        resp = prod_env.client.get(bundle_path, headers=admin_headers)
        assert resp.status_code == 200, bundle_path
        assert "apiProviderAvailable: false" in resp.text, bundle_path

    # Member without BYOK key on server with server_tier="none" -> disabled; registering a BYOK key enables controls.
    conn = dbm.connect(prod_env.db_file)
    try:
        store = accounts_store.AccountStore(conn)
        member = store.create_member(username="member_eve", display_name="Member Eve")
        member_token = accounts_store.create_account_session(conn, account_id=member.id, scope="owner")
        conn.commit()
    finally:
        conn.close()
    member_headers = {"Cookie": f"__Host-claire_session={member_token}", "Accept": "text/html"}
    m_settings = prod_env.client.get("/settings/reader", headers=member_headers)
    assert m_settings.status_code == 200
    m_insp = _inspect_appbar(m_settings.text)
    assert m_insp.addbtn_attrs is not None and "disabled" in m_insp.addbtn_attrs
    m_synd = prod_env.client.get("/syndication", headers=member_headers)
    assert m_synd.status_code == 200 and "apiProviderAvailable: false" in m_synd.text

    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(prod_env.data_dir))
    try:
        provider_keys.put_key(auth_conn, account_id=member.id, provider="gemini", api_key="AIzaMemberKey1234567890abcdef", status="active")
    finally:
        auth_conn.close()
    m_settings_byok = prod_env.client.get("/settings/reader", headers=member_headers)
    assert m_settings_byok.status_code == 200
    m_insp_byok = _inspect_appbar(m_settings_byok.text)
    assert m_insp_byok.addbtn_attrs is not None and "disabled" not in m_insp_byok.addbtn_attrs
    m_synd_byok = prod_env.client.get("/syndication", headers=member_headers)
    assert m_synd_byok.status_code == 200 and "apiProviderAvailable: true" in m_synd_byok.text
