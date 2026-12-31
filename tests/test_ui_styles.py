"""Unit and integration tests for built-in UI styles, preferences, static serving, Schema v98 migration, and zero-FOUC middleware."""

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
from bible.web import ui_styles
from claire.accounts import ui_style_prefs
from claire.api.principal import ANONYMOUS, PRINCIPAL_STATE_KEY, Principal
from claire.api.static_assets import THEME_CSS_CACHE_CONTROL, BundleStaticFiles
from claire.api.ui_style_middleware import UIStyleMiddleware, clear_ui_style_cookie, set_ui_style_cookie
from claire.core.ports import reset_ports
from claire.store import accounts as accounts_store
from claire.store import db as dbm
from claire_bible import bootstrap
from claire_bible.web import pages as claire_pages

_BUNDLE_CSS_RE = re.compile(r'href="/static/bundle/([^"]+\.css)"')


@pytest.fixture(autouse=True)
def _configure_bootstrap_ports() -> None:
    bootstrap.configure(force=True)
    ui_style_prefs._SERVER_STYLE_CACHE.clear()


def _init_test_db(tmp_path: Path) -> Path:
    db_file = tmp_path / "claire.db"
    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()
    return db_file


def test_default_style_metadata_and_frozen_contract() -> None:
    styles = ui_styles.list_ui_styles(styles_dir=STATIC_DIR / "css" / "styles")
    assert styles[0].id == ui_styles.DEFAULT_UI_STYLE == "default"
    assert styles[0].source == "builtin"
    assert styles[0].path == (STATIC_DIR / "css" / "theme.css").resolve()
    ids = {s.id for s in styles}
    assert "warm-paper" in ids
    assert "clean-slate" in ids
    with pytest.raises(AttributeError):
        setattr(styles[0], "name", "Mutated")


def test_ui_styles_module_has_no_env_activation(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    source = Path(ui_styles.__file__).read_text(encoding="utf-8")
    assert "os.environ" not in source
    assert "CLAIRE_UI_STYLE" not in source
    assert "CLAIRE_UI_STYLE_FILE" not in source
    assert "CLAIRE_UI_STYLES_DIR" not in source

    fake_file = tmp_path / "evil.css"
    fake_file.write_text(":root { --bg: #111111; }", encoding="utf-8")
    monkeypatch.setenv("CLAIRE_UI_STYLE", "warm-paper")
    monkeypatch.setenv("CLAIRE_UI_STYLE_FILE", str(fake_file))
    monkeypatch.setenv("CLAIRE_UI_STYLES_DIR", str(tmp_path))

    assert "evil" not in {m.id for m in ui_styles.list_ui_styles()}
    base_css = (STATIC_DIR / "css" / "theme.css").read_text(encoding="utf-8")
    assert ui_styles.compose_style_css() == base_css
    assert ui_styles.read_style_override_css("default") == ""
    assert ui_styles.style_override_etag("default") == ""


@pytest.mark.parametrize("slug", ["warm-paper", "a", "style_01", "a" * 48])
def test_validate_style_css_accepts_valid_slug_and_css(slug: str) -> None:
    css = ":root { --bg: #ffffff; --fg: #1f2328; }"
    assert ui_styles.validate_style_css(css, slug=slug) == []


@pytest.mark.parametrize("slug", ["", "Warm", "-bad", "_template", "../evil", "bad slug", "a" * 49])
def test_validate_style_css_rejects_invalid_slugs(slug: str) -> None:
    errors = ui_styles.validate_style_css(":root { --bg: #fff; }", slug=slug)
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
def test_validate_style_css_rejects_forbidden_constructs(bad_css: str) -> None:
    errors = ui_styles.validate_style_css(bad_css, slug="safe-name")
    assert errors


def test_parse_style_metadata_from_header_comments() -> None:
    css = """/*
 * @style-name: Warm Paper
 * @style-description: Soft reading surface for long sessions.
 * @style-author: Contributor
 * @style-version: 1.2.0
 */
:root { --bg: #f5efe6; }
"""
    meta = ui_styles.parse_style_metadata(css, style_id="warm-paper", path=Path("warm-paper.css"), source="builtin")
    assert meta.id == "warm-paper"
    assert meta.name == "Warm Paper"
    assert meta.description == "Soft reading surface for long sessions."
    assert meta.author == "Contributor"
    assert meta.version == "1.2.0"
    assert meta.source == "builtin"


def test_check_style_contrast_passing_default_hex_and_light_dark() -> None:
    base_css = (STATIC_DIR / "css" / "theme.css").read_text(encoding="utf-8")
    assert ui_styles.check_style_contrast("", base_css_text=base_css) == []

    override_hex = """
:root {
  --bg: #f8f4ec;
  --fg: #222;
  --card-bg: #fffdf8;
  --panel-bg: #efe9de;
  --btn-bg: #2f5d3a;
  --btn-fg: #fff;
}
[data-color-scheme="dark"] {
  --bg: #181614;
  --fg: #ece6dc;
  --card-bg: #211e1b;
  --panel-bg: #1c1917;
  --btn-bg: #2e6b3f;
  --btn-fg: #ffffff;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-color-scheme="light"]) {
    --bg: #181614;
    --fg: #ece6dc;
  }
}
"""
    assert ui_styles.check_style_contrast(override_hex, base_css_text=base_css) == []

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
    assert ui_styles.check_style_contrast(override_light_dark, base_css_text=base_css) == []


def test_check_style_contrast_reports_light_and_dark_violations() -> None:
    base_css = (STATIC_DIR / "css" / "theme.css").read_text(encoding="utf-8")
    low_contrast = """
:root {
  --bg: #ffffff;
  --fg: #cccccc;
  --btn-bg: #bbbbbb;
  --btn-fg: #ffffff;
}
[data-color-scheme="dark"] {
  --bg: #111111;
  --fg: #333333;
  --card-bg: #111111;
  --panel-bg: #111111;
  --btn-bg: #222222;
  --btn-fg: #333333;
}
"""
    violations = ui_styles.check_style_contrast(low_contrast, base_css_text=base_css)
    assert any("[light]" in v and "--fg" in v and "--bg" in v for v in violations)
    assert any("[light]" in v and "--btn-fg" in v for v in violations)
    assert any("[dark]" in v and "--fg" in v and "--bg" in v for v in violations)
    assert any("[dark]" in v and "--btn-fg" in v for v in violations)


def test_discovery_ignores_templates_invalid_slugs_and_path_traversal(tmp_path: Path) -> None:
    builtin_dir = tmp_path / "builtin"
    outside_dir = tmp_path / "outside"
    builtin_dir.mkdir()
    outside_dir.mkdir()

    (builtin_dir / "_template.css").write_text("/* @style-name: Template */", encoding="utf-8")
    (builtin_dir / "InvalidUpper.css").write_text(":root { --bg: #fff; }", encoding="utf-8")
    (builtin_dir / "default.css").write_text(":root { --bg: #fff; }", encoding="utf-8")
    (builtin_dir / "sand.css").write_text("/* @style-name: Sand */\n:root { --bg: #f6f0e4; }", encoding="utf-8")

    outside_file = outside_dir / "secret.css"
    outside_file.write_text("/* @style-name: Outside */\n:root { --bg: #000; }", encoding="utf-8")
    (builtin_dir / "escape.css").symlink_to(outside_file)

    listed = ui_styles.list_ui_styles(builtin_dir)
    by_id = {m.id: m for m in listed}
    assert list(by_id) == ["default", "sand"]
    assert by_id["sand"].source == "builtin"
    assert by_id["sand"].name == "Sand"
    assert "escape" not in by_id

    assert ui_styles.get_ui_style("default", styles_dir=builtin_dir) is not None
    assert ui_styles.get_ui_style("sand", styles_dir=builtin_dir) is not None
    assert ui_styles.get_ui_style("escape", styles_dir=builtin_dir) is None
    assert ui_styles.get_ui_style("../outside/secret", styles_dir=builtin_dir) is None
    assert ui_styles.is_valid_ui_style_id("sand", styles_dir=builtin_dir) is True
    assert ui_styles.is_valid_ui_style_id("missing", styles_dir=builtin_dir) is False
    assert ui_styles.is_valid_ui_style_id("default", styles_dir=builtin_dir) is True


def test_read_override_compose_and_etag(tmp_path: Path) -> None:
    builtin_dir = tmp_path / "styles"
    builtin_dir.mkdir()
    base_css_path = tmp_path / "theme.css"
    base_css_text = ":root { --bg: #ffffff; --fg: #1f2328; }\n"
    base_css_path.write_text(base_css_text, encoding="utf-8")

    assert ui_styles.read_style_override_css("default", styles_dir=builtin_dir) == ""
    assert ui_styles.style_override_etag("default", styles_dir=builtin_dir) == ""
    assert ui_styles.compose_style_css("default", base_theme_path=base_css_path, styles_dir=builtin_dir) == base_css_text

    override_text = "/* @style-name: Paper */\n:root { --bg: #f6f0e4; }\n"
    (builtin_dir / "paper.css").write_text(override_text, encoding="utf-8")

    assert ui_styles.read_style_override_css("paper", styles_dir=builtin_dir) == override_text
    expected_override_etag = hashlib.sha256(override_text.encode("utf-8")).hexdigest()[:20]
    assert ui_styles.style_override_etag("paper", styles_dir=builtin_dir) == expected_override_etag
    assert len(expected_override_etag) == 20

    composed = ui_styles.compose_style_css("paper", base_theme_path=base_css_path, styles_dir=builtin_dir)
    assert composed == f"{base_css_text}\n/* Active UI Style: paper */\n{override_text}"
    expected_composed_etag = f'"{hashlib.sha256(composed.encode("utf-8")).hexdigest()[:20]}"'
    assert ui_styles.active_style_etag("paper", base_theme_path=base_css_path, styles_dir=builtin_dir) == expected_composed_etag

    unsafe_css = "@import url('https://evil.example/x.css');"
    (builtin_dir / "unsafe.css").write_text(unsafe_css, encoding="utf-8")
    with pytest.raises(ValueError, match="@import"):
        ui_styles.read_style_override_css("unsafe", styles_dir=builtin_dir)
    with pytest.raises(ValueError, match="@import"):
        ui_styles.style_override_etag("unsafe", styles_dir=builtin_dir)
    with pytest.raises(ValueError, match="Unknown UI style"):
        ui_styles.read_style_override_css("missing", styles_dir=builtin_dir)
    with pytest.raises(ValueError, match="Invalid UI style slug"):
        ui_styles.read_style_override_css("../evil", styles_dir=builtin_dir)


def test_builtin_style_files_pass_validation_and_contrast() -> None:
    styles_dir = STATIC_DIR / "css" / "styles"
    base_css = (STATIC_DIR / "css" / "theme.css").read_text(encoding="utf-8")
    css_files = [p for p in sorted(styles_dir.glob("*.css")) if not p.name.startswith("_")]
    assert {p.stem for p in css_files} >= {"warm-paper", "clean-slate"}
    for css_file in css_files:
        css_text = css_file.read_text(encoding="utf-8")
        assert ui_styles.validate_style_css(css_text, slug=css_file.stem) == [], f"Validation failed for {css_file.name}"
        assert ui_styles.check_style_contrast(css_text, base_css_text=base_css) == [], f"Contrast check failed for {css_file.name}"


def test_bundle_static_files_serves_base_theme_css_and_override_styles(tmp_path: Path) -> None:
    css_dir = tmp_path / "css"
    styles_dir = css_dir / "styles"
    styles_dir.mkdir(parents=True)
    (css_dir / "theme.css").write_text(":root{--bg:#fff}", encoding="utf-8")
    (styles_dir / "warm-paper.css").write_text(":root{--bg:#f5efe6}", encoding="utf-8")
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

    override = client.get("/static/css/styles/warm-paper.css")
    assert override.status_code == 200
    assert b"--bg:#f5efe6" in override.content
    assert override.headers["cache-control"] == THEME_CSS_CACHE_CONTROL
    assert "etag" in override.headers
    override_304 = client.get("/static/css/styles/warm-paper.css", headers={"If-None-Match": override.headers["etag"]})
    assert override_304.status_code == 304

    assert client.get("/static/bundle/page.0123456789abcdef0123.js").status_code == 200
    assert client.get("/static/css/other.css").status_code == 200


def test_reload_ui_style_bundles_keeps_base_theme_only_and_clears_caches() -> None:
    before_bundles = set(_BUNDLE_CSS_RE.findall(claire_pages.WORKSPACE_PAGE_HTML))
    claire_pages._workspace_html_for("en")
    claire_pages._syndication_html_for("en")
    claire_pages._shared_html_for("en")
    assert claire_pages._workspace_html_for.cache_info().currsize > 0

    claire_pages.reload_ui_style_bundles()

    assert set(_BUNDLE_CSS_RE.findall(claire_pages.WORKSPACE_PAGE_HTML)) == before_bundles
    assert claire_pages.WORKSPACE_PAGE_HTML == bible_pages.WORKSPACE_PAGE_HTML
    assert claire_pages.SYNDICATION_PAGE_HTML == bible_pages.SYNDICATION_PAGE_HTML
    assert claire_pages._SHARED_PAGE_HTML == bible_pages._SHARED_PAGE_HTML
    assert "/* Active UI Style:" not in claire_pages.WORKSPACE_HTML
    assert "/* Active UI Style:" not in claire_pages.SYNDICATION_HTML
    assert "/* Active UI Style:" not in claire_pages._SHARED_HTML
    assert claire_pages._workspace_html_for.cache_info().currsize == 0
    assert claire_pages._syndication_html_for.cache_info().currsize == 0
    assert claire_pages._shared_html_for.cache_info().currsize == 0


def test_ui_style_prefs_and_account_store(tmp_path: Path) -> None:
    db_file = _init_test_db(tmp_path)
    conn = dbm.connect(db_file)
    try:
        assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION
        assert ui_style_prefs.server_ui_style(conn) == "default"
        assert ui_style_prefs.read_server_ui_style(db_file) == "default"

        assert ui_style_prefs.set_server_ui_style(conn, "warm-paper", updated_by=1) == "warm-paper"
        assert ui_style_prefs.server_ui_style(conn) == "warm-paper"
        assert ui_style_prefs.read_server_ui_style(db_file) == "warm-paper"

        with pytest.raises(ui_style_prefs.InvalidUIStyle):
            ui_style_prefs.set_server_ui_style(conn, "nonexistent-style", updated_by=1)
        assert ui_style_prefs.server_ui_style(conn) == "warm-paper"

        # Simulated uninstalled style falls back cleanly to default.
        conn.execute("UPDATE server_settings SET value='removed-style' WHERE key=?", (ui_style_prefs.SERVER_UI_STYLE_KEY,))
        conn.commit()
        ui_style_prefs._SERVER_STYLE_CACHE.clear()
        assert ui_style_prefs.server_ui_style(conn) == "default"
        assert ui_style_prefs.read_server_ui_style(db_file) == "default"

        store = accounts_store.AccountStore(conn)
        admin = store.admin()
        assert admin.ui_style is None
        updated = store.update_ui_style(admin.id, "clean-slate")
        assert updated.ui_style == "clean-slate"
        assert store.get(admin.id).ui_style == "clean-slate"
        cleared = store.update_ui_style(admin.id, None)
        assert cleared.ui_style is None
        with pytest.raises(ui_style_prefs.InvalidUIStyle):
            store.update_ui_style(admin.id, "does-not-exist")
    finally:
        conn.close()


def test_schema_v97_to_v98_ui_style_migration_idempotent(tmp_path: Path) -> None:
    db_file = _init_test_db(tmp_path)
    conn = dbm.connect(db_file)
    try:
        # Simulate a Schema v97 database with legacy ui_theme and default_ui_theme rows.
        dbm._ensure_column(conn, "accounts", "ui_theme", "TEXT")
        conn.execute("UPDATE accounts SET ui_theme = 'warm-paper', ui_style = NULL WHERE id = 1")
        conn.execute("DELETE FROM server_settings WHERE key IN ('default_ui_style', 'default_ui_theme')")
        conn.execute(
            "INSERT INTO server_settings (key, value, updated_at, updated_by) VALUES ('default_ui_theme', 'clean-slate', 1700000000.0, 1)"
        )
        conn.execute("INSERT INTO meta (key, value) VALUES ('schema_version', '97') ON CONFLICT(key) DO UPDATE SET value = excluded.value")
        conn.commit()

        # First migration copies v97 values to v98 columns/keys.
        dbm.init_db(conn)
        assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION
        assert conn.execute("SELECT ui_style FROM accounts WHERE id = 1").fetchone()[0] == "warm-paper"
        row = conn.execute("SELECT value, updated_at, updated_by FROM server_settings WHERE key = 'default_ui_style'").fetchone()
        assert tuple(row) == ("clean-slate", 1700000000.0, 1)

        # Updating v98 values and re-running init_db must preserve the newer ui_style values.
        conn.execute("UPDATE accounts SET ui_style = 'clean-slate' WHERE id = 1")
        conn.execute("UPDATE server_settings SET value = 'warm-paper', updated_at = 1700000100.0 WHERE key = 'default_ui_style'")
        conn.commit()

        dbm.init_db(conn)
        assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION
        assert conn.execute("SELECT ui_style FROM accounts WHERE id = 1").fetchone()[0] == "clean-slate"
        row2 = conn.execute("SELECT value, updated_at, updated_by FROM server_settings WHERE key = 'default_ui_style'").fetchone()
        assert tuple(row2) == ("warm-paper", 1700000100.0, 1)
    finally:
        conn.close()


def test_available_ui_styles_fallback_without_ports() -> None:
    reset_ports()
    try:
        styles = ui_style_prefs.available_ui_styles()
        assert [s["id"] for s in styles] == ["default"]
        assert ui_style_prefs.is_known_ui_style("default") is True
        assert ui_style_prefs.is_known_ui_style("warm-paper") is False
    finally:
        bootstrap.configure(force=True)


def test_resolve_effective_ui_style_precedence() -> None:
    # Signed-in account with explicit style ignores cookie and server default.
    assert (
        ui_style_prefs.resolve_effective_ui_style(
            account_id=1,
            account_style="clean-slate",
            cookie_style="warm-paper",
            server_default="warm-paper",
        )
        == "clean-slate"
    )
    # Signed-in account following server default ignores stale cookie.
    assert (
        ui_style_prefs.resolve_effective_ui_style(
            account_id=1,
            account_style=None,
            cookie_style="clean-slate",
            server_default="warm-paper",
        )
        == "warm-paper"
    )
    # Signed-in account with uninstalled style falls back to server default.
    assert (
        ui_style_prefs.resolve_effective_ui_style(
            account_id=1,
            account_style="removed-style",
            cookie_style="clean-slate",
            server_default="warm-paper",
        )
        == "warm-paper"
    )
    # Anonymous visitor uses valid cookie override.
    assert (
        ui_style_prefs.resolve_effective_ui_style(
            account_id=None,
            account_style=None,
            cookie_style="clean-slate",
            server_default="warm-paper",
        )
        == "clean-slate"
    )
    # Anonymous visitor with no/invalid cookie follows server default.
    assert (
        ui_style_prefs.resolve_effective_ui_style(
            account_id=None,
            account_style=None,
            cookie_style="removed-style",
            server_default="warm-paper",
        )
        == "warm-paper"
    )
    assert (
        ui_style_prefs.resolve_effective_ui_style(
            account_id=None,
            account_style=None,
            cookie_style=None,
            server_default="removed-style",
        )
        == "default"
    )


def test_ui_style_middleware_zero_fouc_injection(tmp_path: Path) -> None:
    db_file = _init_test_db(tmp_path)
    conn = sqlite3.connect(db_file)
    try:
        ui_style_prefs.set_server_ui_style(conn, "warm-paper", updated_by=1)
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
                        ui_style="clean-slate",
                    )
                elif mode == "account-default":
                    state[PRINCIPAL_STATE_KEY] = Principal(
                        account_id=1,
                        server_role="admin",
                        scope="owner",
                        channel="cookie",
                        credential_id="cred1",
                        ui_style=None,
                    )
                else:
                    state[PRINCIPAL_STATE_KEY] = ANONYMOUS
            await self.app(scope, receive, send)

    async def page(_request: Request) -> Response:
        return HTMLResponse('<!DOCTYPE html><html lang="en" data-ui-style="default"><head><title>Hi</title></head><body>ok</body></html>', headers={"ETag": '"orig-etag"'})

    async def ns_page(_request: Request) -> Response:
        return HTMLResponse('<!DOCTYPE html><html lang="en"><head><title>NS</title></head><body>rdf</body></html>', headers={"ETag": '"ns-etag"'})

    async def sandbox_page(_request: Request) -> Response:
        return HTMLResponse(
            '<!DOCTYPE html><html lang="en"><head><title>Sandbox</title></head><body>frame</body></html>',
            headers={"Content-Security-Policy": "sandbox allow-same-origin", "ETag": '"sb-etag"'},
        )

    async def data(_request: Request) -> Response:
        return JSONResponse({"ok": True})

    async def plain(_request: Request) -> Response:
        return PlainTextResponse("hello")

    async def cookie_set(_request: Request) -> Response:
        res = JSONResponse({"ok": True})
        set_ui_style_cookie(res, "clean-slate", secure=True)
        return res

    async def cookie_clear(_request: Request) -> Response:
        res = JSONResponse({"ok": True})
        clear_ui_style_cookie(res, secure=True)
        return res

    app = Starlette(
        routes=[
            Route("/page", page, methods=["GET", "HEAD"]),
            Route("/ns", ns_page),
            Route("/sandbox", sandbox_page),
            Route("/data", data),
            Route("/plain", plain),
            Route("/cookie-set", cookie_set),
            Route("/cookie-clear", cookie_clear),
        ],
        middleware=[
            Middleware(_FakePrincipalMiddleware),
            Middleware(UIStyleMiddleware, db_file=db_file),
        ],
    )
    client = TestClient(app)

    warm_etag = ui_styles.style_override_etag("warm-paper")
    clean_etag = ui_styles.style_override_etag("clean-slate")

    # Signed-in account override wins over server default and stale cookie, and strips stale ETag.
    r1 = client.get("/page", headers={"x-test-principal": "account-clean", "cookie": "claire_ui_style=warm-paper"})
    assert r1.status_code == 200
    assert '<html lang="en" data-ui-style="clean-slate">' in r1.text
    assert f'<link id="claire-ui-style-link" rel="stylesheet" href="/static/css/styles/clean-slate.css?v={clean_etag}"/></head>' in r1.text
    assert "etag" not in r1.headers
    assert int(r1.headers["content-length"]) == len(r1.content)

    # Signed-in account with NULL follows server default and ignores stale cookie.
    r2 = client.get("/page", headers={"x-test-principal": "account-default", "cookie": "claire_ui_style=clean-slate"})
    assert r2.status_code == 200
    assert '<html lang="en" data-ui-style="warm-paper">' in r2.text
    assert f"/static/css/styles/warm-paper.css?v={warm_etag}" in r2.text
    assert int(r2.headers["content-length"]) == len(r2.content)

    # Anonymous visitor cookie overrides server default.
    r3 = client.get("/page", headers={"cookie": "claire_ui_style=clean-slate"})
    assert r3.status_code == 200
    assert '<html lang="en" data-ui-style="clean-slate">' in r3.text
    assert f"/static/css/styles/clean-slate.css?v={clean_etag}" in r3.text
    assert int(r3.headers["content-length"]) == len(r3.content)

    # Anonymous visitor without cookie follows server default.
    r4 = client.get("/page")
    assert r4.status_code == 200
    assert '<html lang="en" data-ui-style="warm-paper">' in r4.text
    assert f"/static/css/styles/warm-paper.css?v={warm_etag}" in r4.text
    assert int(r4.headers["content-length"]) == len(r4.content)

    # /ns and CSP sandboxed responses are never rewritten even when server default is non-default.
    r_ns = client.get("/ns")
    assert r_ns.status_code == 200
    assert "data-ui-style" not in r_ns.text
    assert "claire-ui-style-link" not in r_ns.text
    assert r_ns.headers["etag"] == '"ns-etag"'

    r_sb = client.get("/sandbox")
    assert r_sb.status_code == 200
    assert "data-ui-style" not in r_sb.text
    assert "claire-ui-style-link" not in r_sb.text
    assert r_sb.headers["etag"] == '"sb-etag"'

    # Server default "default" passes through template HTML and original ETag untouched.
    conn = sqlite3.connect(db_file)
    try:
        ui_style_prefs.set_server_ui_style(conn, "default", updated_by=1)
    finally:
        conn.close()
    r5 = client.get("/page")
    assert r5.status_code == 200
    assert '<html lang="en" data-ui-style="default">' in r5.text
    assert "claire-ui-style-link" not in r5.text
    assert r5.headers["etag"] == '"orig-etag"'
    assert int(r5.headers["content-length"]) == len(r5.content)

    # Non-HTML responses are untouched.
    rj = client.get("/data")
    assert rj.json() == {"ok": True}
    assert "data-ui-style" not in rj.text
    rp = client.get("/plain")
    assert rp.text == "hello"

    # HEAD requests are untouched.
    rh = client.head("/page")
    assert rh.status_code == 200
    assert rh.content == b""

    # Cookie helpers set expected attributes.
    rc = client.get("/cookie-set")
    set_cookie = rc.headers["set-cookie"].lower()
    assert "claire_ui_style=clean-slate" in set_cookie
    assert "httponly" not in set_cookie
    assert "samesite=lax" in set_cookie
    assert "path=/" in set_cookie
    assert "secure" in set_cookie
    rd = client.get("/cookie-clear")
    assert "claire_ui_style=" in rd.headers["set-cookie"].lower()
    assert "max-age=0" in rd.headers["set-cookie"].lower()
