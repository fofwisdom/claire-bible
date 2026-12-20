"""Unit and integration tests for built-in UI themes, preferences, static serving, and zero-FOUC middleware."""

from __future__ import annotations

import hashlib
from pathlib import Path
import re
import sqlite3

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import Mount, Route
from starlette.testclient import TestClient

from bible import STATIC_DIR
from bible.web import pages as bible_pages
from bible.web import ui_themes
from claire.accounts import ui_theme_prefs
from claire.api.principal import ANONYMOUS, PRINCIPAL_STATE_KEY, Principal
from claire.api.static_assets import THEME_CSS_CACHE_CONTROL, BundleStaticFiles
from claire.api.ui_theme_middleware import UIThemeMiddleware, clear_ui_theme_cookie, set_ui_theme_cookie
from claire.core.ports import reset_ports
from claire.store import accounts as accounts_store
from claire.store import db as dbm
from claire_bible import bootstrap
from claire_bible.web import pages as claire_pages

_BUNDLE_CSS_RE = re.compile(r'href="/static/bundle/([^"]+\.css)"')


@pytest.fixture(autouse=True)
def _configure_bootstrap_ports() -> None:
    bootstrap.configure(force=True)
    ui_theme_prefs._SERVER_THEME_CACHE.clear()


def _init_test_db(tmp_path: Path) -> Path:
    db_file = tmp_path / "claire.db"
    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()
    return db_file


def test_default_theme_metadata_and_frozen_contract() -> None:
    themes = ui_themes.list_ui_themes(themes_dir=STATIC_DIR / "css" / "themes")
    assert themes[0].id == ui_themes.DEFAULT_UI_THEME == "default"
    assert themes[0].source == "builtin"
    assert themes[0].path == (STATIC_DIR / "css" / "theme.css").resolve()
    ids = {t.id for t in themes}
    assert "warm-paper" in ids
    assert "clean-slate" in ids
    with pytest.raises(AttributeError):
        themes[0].name = "Mutated"  # type: ignore[misc]


def test_ui_themes_module_has_no_env_activation(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    source = Path(ui_themes.__file__).read_text(encoding="utf-8")
    assert "os.environ" not in source
    assert "CLAIRE_UI_THEME" not in source
    assert "CLAIRE_UI_THEME_FILE" not in source
    assert "CLAIRE_UI_THEMES_DIR" not in source

    fake_file = tmp_path / "evil.css"
    fake_file.write_text(":root { --bg: #111111; }", encoding="utf-8")
    monkeypatch.setenv("CLAIRE_UI_THEME", "warm-paper")
    monkeypatch.setenv("CLAIRE_UI_THEME_FILE", str(fake_file))
    monkeypatch.setenv("CLAIRE_UI_THEMES_DIR", str(tmp_path))

    assert "evil" not in {m.id for m in ui_themes.list_ui_themes()}
    base_css = (STATIC_DIR / "css" / "theme.css").read_text(encoding="utf-8")
    assert ui_themes.compose_theme_css() == base_css
    assert ui_themes.read_theme_override_css("default") == ""
    assert ui_themes.theme_override_etag("default") == ""


@pytest.mark.parametrize("slug", ["warm-paper", "a", "theme_01", "a" * 48])
def test_validate_theme_css_accepts_valid_slug_and_css(slug: str) -> None:
    css = ":root { --bg: #ffffff; --fg: #1f2328; }"
    assert ui_themes.validate_theme_css(css, slug=slug) == []


@pytest.mark.parametrize("slug", ["", "Warm", "-bad", "_template", "../evil", "bad slug", "a" * 49])
def test_validate_theme_css_rejects_invalid_slugs(slug: str) -> None:
    errors = ui_themes.validate_theme_css(":root { --bg: #fff; }", slug=slug)
    assert errors


@pytest.mark.parametrize(
    "bad_css",
    [
        ":root { content: '</STYLE>'; }",
        ":root { content: '<script>alert(1)</script>'; }",
        "@IMPORT url('https://example.com/x.css');",
        ".x { background: url(JavaScript:alert(1)); }",
        ".x { width: EXPRESSION(alert(1)); }",
        ".x { color: var(--error); }",
        ".x { color: color-mix(in OKLCH, var(--fg), transparent); }",
    ],
)
def test_validate_theme_css_rejects_forbidden_constructs(bad_css: str) -> None:
    errors = ui_themes.validate_theme_css(bad_css, slug="safe-name")
    assert errors


def test_parse_theme_metadata_from_header_comments() -> None:
    css = """/*
 * @theme-name: Warm Paper
 * @theme-description: Soft reading surface for long sessions.
 * @theme-author: Contributor
 * @theme-version: 1.2.0
 */
:root { --bg: #f5efe6; }
"""
    meta = ui_themes.parse_theme_metadata(css, theme_id="warm-paper", path=Path("warm-paper.css"), source="builtin")
    assert meta.id == "warm-paper"
    assert meta.name == "Warm Paper"
    assert meta.description == "Soft reading surface for long sessions."
    assert meta.author == "Contributor"
    assert meta.version == "1.2.0"
    assert meta.source == "builtin"


def test_check_theme_contrast_passing_default_hex_and_light_dark() -> None:
    base_css = (STATIC_DIR / "css" / "theme.css").read_text(encoding="utf-8")
    assert ui_themes.check_theme_contrast("", base_css_text=base_css) == []

    override_hex = """
:root {
  --bg: #f8f4ec;
  --fg: #222;
  --card-bg: #fffdf8;
  --panel-bg: #efe9de;
  --btn-bg: #2f5d3a;
  --btn-fg: #fff;
}
[data-theme="dark"] {
  --bg: #181614;
  --fg: #ece6dc;
  --card-bg: #211e1b;
  --panel-bg: #1c1917;
  --btn-bg: #2e6b3f;
  --btn-fg: #ffffff;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    --bg: #181614;
    --fg: #ece6dc;
  }
}
"""
    assert ui_themes.check_theme_contrast(override_hex, base_css_text=base_css) == []

    override_light_dark = """
:root {
  --surface: light-dark(#faf7f2, #171513);
  --bg: var(--surface);
  --card-bg: light-dark(#ffffff, #201d1a);
  --panel-bg: light-dark(#f2ece3, #1b1815);
  --fg: light-dark(#241f1a, #ede6db);
  --btn-bg: light-dark(#2b5c34, #2f6c3d);
  --btn-fg: #ffffff;
}
"""
    assert ui_themes.check_theme_contrast(override_light_dark, base_css_text=base_css) == []


def test_check_theme_contrast_reports_light_and_dark_violations() -> None:
    base_css = (STATIC_DIR / "css" / "theme.css").read_text(encoding="utf-8")
    low_contrast = """
:root {
  --bg: #ffffff;
  --fg: #cccccc;
  --btn-bg: #bbbbbb;
  --btn-fg: #ffffff;
}
[data-theme="dark"] {
  --bg: #111111;
  --fg: #333333;
  --card-bg: #111111;
  --panel-bg: #111111;
  --btn-bg: #222222;
  --btn-fg: #333333;
}
"""
    violations = ui_themes.check_theme_contrast(low_contrast, base_css_text=base_css)
    assert any("[light]" in v and "--fg" in v and "--bg" in v for v in violations)
    assert any("[light]" in v and "--btn-fg" in v for v in violations)
    assert any("[dark]" in v and "--fg" in v and "--bg" in v for v in violations)
    assert any("[dark]" in v and "--btn-fg" in v for v in violations)


def test_discovery_ignores_templates_invalid_slugs_and_path_traversal(tmp_path: Path) -> None:
    builtin_dir = tmp_path / "builtin"
    outside_dir = tmp_path / "outside"
    builtin_dir.mkdir()
    outside_dir.mkdir()

    (builtin_dir / "_template.css").write_text("/* @theme-name: Template */", encoding="utf-8")
    (builtin_dir / "InvalidUpper.css").write_text(":root { --bg: #fff; }", encoding="utf-8")
    (builtin_dir / "default.css").write_text(":root { --bg: #fff; }", encoding="utf-8")
    (builtin_dir / "sand.css").write_text("/* @theme-name: Sand */\n:root { --bg: #f6f0e4; }", encoding="utf-8")

    outside_file = outside_dir / "secret.css"
    outside_file.write_text("/* @theme-name: Outside */\n:root { --bg: #000; }", encoding="utf-8")
    (builtin_dir / "escape.css").symlink_to(outside_file)

    listed = ui_themes.list_ui_themes(builtin_dir)
    by_id = {m.id: m for m in listed}
    assert list(by_id) == ["default", "sand"]
    assert by_id["sand"].source == "builtin"
    assert by_id["sand"].name == "Sand"
    assert "escape" not in by_id

    assert ui_themes.get_ui_theme("default", themes_dir=builtin_dir) is not None
    assert ui_themes.get_ui_theme("sand", themes_dir=builtin_dir) is not None
    assert ui_themes.get_ui_theme("escape", themes_dir=builtin_dir) is None
    assert ui_themes.get_ui_theme("../outside/secret", themes_dir=builtin_dir) is None
    assert ui_themes.is_valid_ui_theme_id("sand", themes_dir=builtin_dir) is True
    assert ui_themes.is_valid_ui_theme_id("missing", themes_dir=builtin_dir) is False
    assert ui_themes.is_valid_ui_theme_id("default", themes_dir=builtin_dir) is True


def test_read_override_compose_and_etag(tmp_path: Path) -> None:
    builtin_dir = tmp_path / "themes"
    builtin_dir.mkdir()
    base_css_path = tmp_path / "theme.css"
    base_css_text = ":root { --bg: #ffffff; --fg: #1f2328; }\n"
    base_css_path.write_text(base_css_text, encoding="utf-8")

    assert ui_themes.read_theme_override_css("default", themes_dir=builtin_dir) == ""
    assert ui_themes.theme_override_etag("default", themes_dir=builtin_dir) == ""
    assert ui_themes.compose_theme_css("default", base_theme_path=base_css_path, themes_dir=builtin_dir) == base_css_text

    override_text = "/* @theme-name: Paper */\n:root { --bg: #f6f0e4; }\n"
    (builtin_dir / "paper.css").write_text(override_text, encoding="utf-8")

    assert ui_themes.read_theme_override_css("paper", themes_dir=builtin_dir) == override_text
    expected_override_etag = hashlib.sha256(override_text.encode("utf-8")).hexdigest()[:20]
    assert ui_themes.theme_override_etag("paper", themes_dir=builtin_dir) == expected_override_etag
    assert len(expected_override_etag) == 20

    composed = ui_themes.compose_theme_css("paper", base_theme_path=base_css_path, themes_dir=builtin_dir)
    assert composed == f"{base_css_text}\n/* Active UI Theme: paper */\n{override_text}"
    expected_composed_etag = f'"{hashlib.sha256(composed.encode("utf-8")).hexdigest()[:20]}"'
    assert ui_themes.active_theme_etag("paper", base_theme_path=base_css_path, themes_dir=builtin_dir) == expected_composed_etag

    unsafe_css = "@import url('https://evil.example/x.css');"
    (builtin_dir / "unsafe.css").write_text(unsafe_css, encoding="utf-8")
    with pytest.raises(ValueError, match="@import"):
        ui_themes.read_theme_override_css("unsafe", themes_dir=builtin_dir)
    with pytest.raises(ValueError, match="@import"):
        ui_themes.theme_override_etag("unsafe", themes_dir=builtin_dir)
    with pytest.raises(ValueError, match="Unknown UI theme"):
        ui_themes.read_theme_override_css("missing", themes_dir=builtin_dir)
    with pytest.raises(ValueError, match="Invalid UI theme slug"):
        ui_themes.read_theme_override_css("../evil", themes_dir=builtin_dir)


def test_builtin_theme_files_pass_validation_and_contrast() -> None:
    themes_dir = STATIC_DIR / "css" / "themes"
    base_css = (STATIC_DIR / "css" / "theme.css").read_text(encoding="utf-8")
    css_files = [p for p in sorted(themes_dir.glob("*.css")) if not p.name.startswith("_")]
    assert {p.stem for p in css_files} >= {"warm-paper", "clean-slate"}
    for css_file in css_files:
        css_text = css_file.read_text(encoding="utf-8")
        assert ui_themes.validate_theme_css(css_text, slug=css_file.stem) == [], f"Validation failed for {css_file.name}"
        assert ui_themes.check_theme_contrast(css_text, base_css_text=base_css) == [], f"Contrast check failed for {css_file.name}"


def test_bundle_static_files_serves_base_theme_css_and_override_themes(tmp_path: Path) -> None:
    css_dir = tmp_path / "css"
    themes_dir = css_dir / "themes"
    themes_dir.mkdir(parents=True)
    (css_dir / "theme.css").write_text(":root{--bg:#fff}", encoding="utf-8")
    (themes_dir / "warm-paper.css").write_text(":root{--bg:#f5efe6}", encoding="utf-8")
    (css_dir / "other.css").write_text("body{}", encoding="utf-8")
    state = {"css": b":root{--bg:#ffffff}"}
    bundles = {"page.0123456789abcdef0123.js": (b"var x = 1;", "text/javascript; charset=utf-8")}
    app = Starlette(
        routes=[
            Mount(
                "/static",
                BundleStaticFiles(
                    directory=str(tmp_path),
                    bundles=bundles,
                    theme_css_provider=lambda: state["css"],
                ),
            )
        ]
    )
    client = TestClient(app)

    res = client.get("/static/css/theme.css")
    assert res.status_code == 200
    assert res.content == state["css"]
    assert res.headers["content-type"] == "text/css; charset=utf-8"
    assert res.headers["cache-control"] == THEME_CSS_CACHE_CONTROL
    etag = res.headers["etag"]
    assert etag == f'"{hashlib.sha256(state["css"]).hexdigest()[:20]}"'

    not_mod = client.get("/static/css/theme.css", headers={"If-None-Match": etag})
    assert not_mod.status_code == 304
    assert not_mod.content == b""
    assert not_mod.headers["etag"] == etag

    not_mod_weak = client.get("/static/css/theme.css", headers={"If-None-Match": f"W/{etag}"})
    assert not_mod_weak.status_code == 304

    head_res = client.head("/static/css/theme.css")
    assert head_res.status_code == 200
    assert head_res.content == b""
    assert head_res.headers["etag"] == etag
    assert head_res.headers["cache-control"] == THEME_CSS_CACHE_CONTROL
    assert head_res.headers["content-length"] == str(len(state["css"]))

    assert client.post("/static/css/theme.css").status_code == 405

    state["css"] = b":root{--bg:#fefefe}"
    updated = client.get("/static/css/theme.css", headers={"If-None-Match": etag})
    assert updated.status_code == 200
    assert updated.content == state["css"]
    assert updated.headers["etag"] != etag

    override = client.get("/static/css/themes/warm-paper.css")
    assert override.status_code == 200
    assert b"--bg:#f5efe6" in override.content
    assert override.headers["cache-control"] == THEME_CSS_CACHE_CONTROL
    assert "etag" in override.headers
    override_304 = client.get("/static/css/themes/warm-paper.css", headers={"If-None-Match": override.headers["etag"]})
    assert override_304.status_code == 304

    assert client.get("/static/bundle/page.0123456789abcdef0123.js").status_code == 200
    assert client.get("/static/css/other.css").status_code == 200


def test_reload_ui_theme_bundles_keeps_base_theme_only_and_clears_caches() -> None:
    before_bundles = set(_BUNDLE_CSS_RE.findall(claire_pages.GRAPH_PAGE_HTML))
    claire_pages._graph_html_for("en")
    claire_pages._syndication_html_for("en")
    claire_pages._shared_html_for("en")
    assert claire_pages._graph_html_for.cache_info().currsize > 0

    claire_pages.reload_ui_theme_bundles()

    assert set(_BUNDLE_CSS_RE.findall(claire_pages.GRAPH_PAGE_HTML)) == before_bundles
    assert claire_pages.GRAPH_PAGE_HTML == bible_pages.GRAPH_PAGE_HTML
    assert claire_pages.SYNDICATION_PAGE_HTML == bible_pages.SYNDICATION_PAGE_HTML
    assert claire_pages._SHARED_PAGE_HTML == bible_pages._SHARED_PAGE_HTML
    assert "/* Active UI Theme:" not in claire_pages.GRAPH_HTML
    assert "/* Active UI Theme:" not in claire_pages.SYNDICATION_HTML
    assert "/* Active UI Theme:" not in claire_pages._SHARED_HTML
    assert claire_pages._graph_html_for.cache_info().currsize == 0
    assert claire_pages._syndication_html_for.cache_info().currsize == 0
    assert claire_pages._shared_html_for.cache_info().currsize == 0


def test_ui_theme_prefs_and_account_store(tmp_path: Path) -> None:
    db_file = _init_test_db(tmp_path)
    conn = dbm.connect(db_file)
    try:
        assert dbm.stored_schema_version(conn) == 97
        assert ui_theme_prefs.server_ui_theme(conn) == "default"
        assert ui_theme_prefs.read_server_ui_theme(db_file) == "default"

        assert ui_theme_prefs.set_server_ui_theme(conn, "warm-paper", updated_by=1) == "warm-paper"
        assert ui_theme_prefs.server_ui_theme(conn) == "warm-paper"
        assert ui_theme_prefs.read_server_ui_theme(db_file) == "warm-paper"

        with pytest.raises(ui_theme_prefs.InvalidUITheme):
            ui_theme_prefs.set_server_ui_theme(conn, "nonexistent-theme", updated_by=1)
        assert ui_theme_prefs.server_ui_theme(conn) == "warm-paper"

        # Simulated uninstalled theme falls back cleanly to default.
        conn.execute("UPDATE server_settings SET value='removed-theme' WHERE key=?", (ui_theme_prefs.SERVER_UI_THEME_KEY,))
        conn.commit()
        ui_theme_prefs._SERVER_THEME_CACHE.clear()
        assert ui_theme_prefs.server_ui_theme(conn) == "default"
        assert ui_theme_prefs.read_server_ui_theme(db_file) == "default"

        store = accounts_store.AccountStore(conn)
        admin = store.admin()
        assert admin.ui_theme is None
        updated = store.update_ui_theme(admin.id, "clean-slate")
        assert updated.ui_theme == "clean-slate"
        assert store.get(admin.id).ui_theme == "clean-slate"
        cleared = store.update_ui_theme(admin.id, None)
        assert cleared.ui_theme is None
        with pytest.raises(ui_theme_prefs.InvalidUITheme):
            store.update_ui_theme(admin.id, "does-not-exist")
    finally:
        conn.close()


def test_available_ui_themes_fallback_without_ports() -> None:
    reset_ports()
    try:
        themes = ui_theme_prefs.available_ui_themes()
        assert [t["id"] for t in themes] == ["default"]
        assert ui_theme_prefs.is_known_ui_theme("default") is True
        assert ui_theme_prefs.is_known_ui_theme("warm-paper") is False
    finally:
        bootstrap.configure(force=True)


def test_resolve_effective_ui_theme_precedence() -> None:
    # Signed-in account with explicit theme ignores cookie and server default.
    assert (
        ui_theme_prefs.resolve_effective_ui_theme(
            account_id=1,
            account_theme="clean-slate",
            cookie_theme="warm-paper",
            server_default="warm-paper",
        )
        == "clean-slate"
    )
    # Signed-in account following server default ignores stale cookie.
    assert (
        ui_theme_prefs.resolve_effective_ui_theme(
            account_id=1,
            account_theme=None,
            cookie_theme="clean-slate",
            server_default="warm-paper",
        )
        == "warm-paper"
    )
    # Signed-in account with uninstalled theme falls back to server default.
    assert (
        ui_theme_prefs.resolve_effective_ui_theme(
            account_id=1,
            account_theme="removed-theme",
            cookie_theme="clean-slate",
            server_default="warm-paper",
        )
        == "warm-paper"
    )
    # Anonymous visitor uses valid cookie override.
    assert (
        ui_theme_prefs.resolve_effective_ui_theme(
            account_id=None,
            account_theme=None,
            cookie_theme="clean-slate",
            server_default="warm-paper",
        )
        == "clean-slate"
    )
    # Anonymous visitor with no/invalid cookie follows server default.
    assert (
        ui_theme_prefs.resolve_effective_ui_theme(
            account_id=None,
            account_theme=None,
            cookie_theme="removed-theme",
            server_default="warm-paper",
        )
        == "warm-paper"
    )
    assert (
        ui_theme_prefs.resolve_effective_ui_theme(
            account_id=None,
            account_theme=None,
            cookie_theme=None,
            server_default="removed-theme",
        )
        == "default"
    )


def test_ui_theme_middleware_zero_fouc_injection(tmp_path: Path) -> None:
    db_file = _init_test_db(tmp_path)
    conn = sqlite3.connect(db_file)
    try:
        ui_theme_prefs.set_server_ui_theme(conn, "warm-paper", updated_by=1)
    finally:
        conn.close()

    class _FakePrincipalMiddleware:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http":
                headers = {k.lower(): v.decode("latin-1") for k, v in scope.get("headers", ())}
                mode = headers.get(b"x-test-principal", "anon")
                state = scope.setdefault("state", {})
                if mode == "account-clean":
                    state[PRINCIPAL_STATE_KEY] = Principal(
                        account_id=1,
                        server_role="admin",
                        scope="owner",
                        channel="cookie",
                        credential_id="cred1",
                        ui_theme="clean-slate",
                    )
                elif mode == "account-default":
                    state[PRINCIPAL_STATE_KEY] = Principal(
                        account_id=1,
                        server_role="admin",
                        scope="owner",
                        channel="cookie",
                        credential_id="cred1",
                        ui_theme=None,
                    )
                else:
                    state[PRINCIPAL_STATE_KEY] = ANONYMOUS
            await self.app(scope, receive, send)

    async def page(_request: Request) -> Response:
        return HTMLResponse('<!DOCTYPE html><html lang="en"><head><title>Hi</title></head><body>ok</body></html>')

    async def data(_request: Request) -> Response:
        return JSONResponse({"ok": True})

    async def plain(_request: Request) -> Response:
        return PlainTextResponse("hello")

    async def cookie_set(_request: Request) -> Response:
        res = JSONResponse({"ok": True})
        set_ui_theme_cookie(res, "clean-slate", secure=True)
        return res

    async def cookie_clear(_request: Request) -> Response:
        res = JSONResponse({"ok": True})
        clear_ui_theme_cookie(res, secure=True)
        return res

    app = Starlette(
        routes=[
            Route("/page", page, methods=["GET", "HEAD"]),
            Route("/data", data),
            Route("/plain", plain),
            Route("/cookie-set", cookie_set),
            Route("/cookie-clear", cookie_clear),
        ],
        middleware=[
            Middleware(_FakePrincipalMiddleware),
            Middleware(UIThemeMiddleware, db_file=db_file),
        ],
    )
    client = TestClient(app)

    warm_etag = ui_themes.theme_override_etag("warm-paper")
    clean_etag = ui_themes.theme_override_etag("clean-slate")

    # Signed-in account override wins over server default and stale cookie.
    r1 = client.get("/page", headers={"x-test-principal": "account-clean", "cookie": "claire_ui_theme=warm-paper"})
    assert r1.status_code == 200
    assert '<html lang="en" data-ui-theme="clean-slate">' in r1.text
    assert f'<link id="claire-ui-theme-link" rel="stylesheet" href="/static/css/themes/clean-slate.css?v={clean_etag}"/></head>' in r1.text
    assert int(r1.headers["content-length"]) == len(r1.content)

    # Signed-in account with NULL follows server default and ignores stale cookie.
    r2 = client.get("/page", headers={"x-test-principal": "account-default", "cookie": "claire_ui_theme=clean-slate"})
    assert r2.status_code == 200
    assert '<html lang="en" data-ui-theme="warm-paper">' in r2.text
    assert f'/static/css/themes/warm-paper.css?v={warm_etag}' in r2.text
    assert int(r2.headers["content-length"]) == len(r2.content)

    # Anonymous visitor cookie overrides server default.
    r3 = client.get("/page", headers={"cookie": "claire_ui_theme=clean-slate"})
    assert r3.status_code == 200
    assert '<html lang="en" data-ui-theme="clean-slate">' in r3.text
    assert f'/static/css/themes/clean-slate.css?v={clean_etag}' in r3.text
    assert int(r3.headers["content-length"]) == len(r3.content)

    # Anonymous visitor without cookie follows server default.
    r4 = client.get("/page")
    assert r4.status_code == 200
    assert '<html lang="en" data-ui-theme="warm-paper">' in r4.text
    assert f'/static/css/themes/warm-paper.css?v={warm_etag}' in r4.text
    assert int(r4.headers["content-length"]) == len(r4.content)

    # Server default "default" sets data-ui-theme="default" and injects no override link.
    conn = sqlite3.connect(db_file)
    try:
        ui_theme_prefs.set_server_ui_theme(conn, "default", updated_by=1)
    finally:
        conn.close()
    r5 = client.get("/page")
    assert r5.status_code == 200
    assert '<html lang="en" data-ui-theme="default">' in r5.text
    assert "claire-ui-theme-link" not in r5.text
    assert int(r5.headers["content-length"]) == len(r5.content)

    # Non-HTML responses are untouched.
    rj = client.get("/data")
    assert rj.json() == {"ok": True}
    assert "data-ui-theme" not in rj.text
    rp = client.get("/plain")
    assert rp.text == "hello"

    # HEAD requests are untouched.
    rh = client.head("/page")
    assert rh.status_code == 200
    assert rh.content == b""

    # Cookie helpers set expected attributes.
    rc = client.get("/cookie-set")
    set_cookie = rc.headers["set-cookie"].lower()
    assert "claire_ui_theme=clean-slate" in set_cookie
    assert "httponly" not in set_cookie
    assert "samesite=lax" in set_cookie
    assert "path=/" in set_cookie
    assert "secure" in set_cookie
    rd = client.get("/cookie-clear")
    assert "claire_ui_theme=" in rd.headers["set-cookie"].lower()
    assert "max-age=0" in rd.headers["set-cookie"].lower()
