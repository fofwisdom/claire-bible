"""Web UI routes and Console UI cards for admin-default and per-user UI theme selection."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.testclient import TestClient

from claire.accounts import ui_theme_prefs
from claire.api import server
from claire.store import accounts as accounts_store
from claire.store import auth_db
from claire.store import db as dbm
from tests.test_i18n_api import PUBLIC_URL, _Client, _Settings, _activate_admin, _session


def _upsert_member(settings: _Settings, *, account_id: int = 2, username: str = "alice_member") -> str:
    conn = dbm.connect_existing(settings.db_file)
    now = time.time()
    try:
        conn.execute(
            "INSERT INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) "
            "VALUES (?, ?, ?, 'member', 'active', ?, 1, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET role='member', status='active', updated_at=excluded.updated_at",
            (account_id, (1 << 57) + 202, username, username.capitalize(), now, now, now),
        )
        conn.commit()
        return accounts_store.create_account_session(conn, account_id=account_id, scope="owner", now=now)
    finally:
        conn.close()


def _db(settings: _Settings) -> sqlite3.Connection:
    return dbm.connect_existing(settings.db_file)


def _set_cookie_headers(response: Any) -> list[str]:
    return [v.decode("latin-1") for k, v in response.headers.raw if k.lower() == b"set-cookie"]


def _theme_cookie_header(response: Any) -> str | None:
    prefix = f"{ui_theme_prefs.UI_THEME_COOKIE_NAME}="
    for header in _set_cookie_headers(response):
        if header.startswith(prefix):
            return header
    return None


@pytest.fixture
def settings(tmp_path: Path) -> _Settings:
    return _Settings(db_file=tmp_path / "claire.db", data_dir=tmp_path)


@pytest.fixture
def client(settings: _Settings):
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))  # ty: ignore[invalid-argument-type]
    with TestClient(app, base_url=PUBLIC_URL) as tc:
        yield _Client(tc)


def test_admin_server_ui_theme_api_and_audit(client: _Client, settings: _Settings) -> None:
    _activate_admin(settings)
    admin_session = _session(settings)
    member_session = _upsert_member(settings)

    info = client.request("GET", "/api/admin/server", session=admin_session)
    assert info.status_code == 200
    info_data = info.json()
    assert info_data["ui_theme"] == "default"
    theme_ids = {item["id"] for item in info_data["ui_themes"]}
    assert {"default", "warm-paper", "clean-slate"} <= theme_ids

    # Non-admin gets 404.
    denied = client.request("PUT", "/api/admin/server/ui-theme", session=member_session, json={"ui_theme": "warm-paper"})
    assert denied.status_code == 404

    # Cross-origin gets 403.
    csrf = client.request(
        "PUT",
        "/api/admin/server/ui-theme",
        session=admin_session,
        origin=False,
        headers={"Origin": "https://evil.example"},
        json={"ui_theme": "warm-paper"},
    )
    assert csrf.status_code == 403

    # Invalid request shape -> 400 invalid_request.
    bad_shape = client.request("PUT", "/api/admin/server/ui-theme", session=admin_session, json={"ui_theme": "default", "extra": 1})
    assert bad_shape.status_code == 400
    assert bad_shape.json()["error"] == "invalid_request"

    # Invalid theme slug -> 400 invalid_ui_theme.
    for bad in ("no-such-theme", None, 123, ""):
        res = client.request("PUT", "/api/admin/server/ui-theme", session=admin_session, json={"ui_theme": bad})
        assert res.status_code == 400
        assert res.json()["error"] == "invalid_ui_theme"

    # Valid save by admin -> 200, no-store, persists, records admin_audit.
    saved = client.request("PUT", "/api/admin/server/ui-theme", session=admin_session, json={"ui_theme": "warm-paper"})
    assert saved.status_code == 200
    assert saved.headers.get("cache-control") == "no-store"
    saved_data = saved.json()
    assert saved_data["ui_theme"] == "warm-paper"
    assert isinstance(saved_data["themes"], list)
    assert isinstance(saved_data["href"], str) and "warm-paper.css" in saved_data["href"]

    # Reflects on subsequent GET /api/admin/server.
    after = client.request("GET", "/api/admin/server", session=admin_session)
    assert after.status_code == 200
    assert after.json()["ui_theme"] == "warm-paper"

    # Audit record written with old and new theme ids.
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(settings.data_dir))
    try:
        rows = auth_conn.execute(
            "SELECT actor_account_id, action, detail_json FROM admin_audit WHERE action = 'server.ui_theme.update' ORDER BY id"
        ).fetchall()
    finally:
        auth_conn.close()
    assert len(rows) == 1
    assert rows[0][0] == 1
    assert rows[0][1] == "server.ui_theme.update"
    assert json.loads(rows[0][2]) == {"old": "default", "new": "warm-paper"}


def test_me_get_and_patch_ui_theme(client: _Client, settings: _Settings) -> None:
    _activate_admin(settings)
    admin_session = _session(settings)
    member_session = _upsert_member(settings)

    # Admin changes server default to clean-slate.
    assert client.request("PUT", "/api/admin/server/ui-theme", session=admin_session, json={"ui_theme": "clean-slate"}).status_code == 200

    # Member follows server default initially.
    me0 = client.request("GET", "/api/me", session=member_session)
    assert me0.status_code == 200
    d0 = me0.json()
    assert d0["ui_theme"] is None
    assert d0["server_ui_theme"] == "clean-slate"
    assert d0["effective_ui_theme"] == "clean-slate"
    assert {"default", "warm-paper", "clean-slate"} <= {item["id"] for item in d0["ui_themes"]}

    # Invalid slug returns 400 invalid_ui_theme and writes nothing.
    bad = client.request("PATCH", "/api/me", session=member_session, json={"ui_theme": "does-not-exist", "display_name": "ShouldNotChange"})
    assert bad.status_code == 400
    assert bad.json()["error"] == "invalid_ui_theme"
    conn = _db(settings)
    try:
        member = accounts_store.AccountStore(conn).get(2)
        assert member.ui_theme is None
        assert member.display_name != "ShouldNotChange"
    finally:
        conn.close()

    # Set explicit theme -> persists and sets cookie.
    patched = client.request("PATCH", "/api/me", session=member_session, json={"ui_theme": "warm-paper"})
    assert patched.status_code == 200
    pd = patched.json()
    assert pd["ui_theme"] == "warm-paper"
    assert pd["server_ui_theme"] == "clean-slate"
    assert pd["effective_ui_theme"] == "warm-paper"
    cookie_hdr = _theme_cookie_header(patched)
    assert cookie_hdr is not None and f"{ui_theme_prefs.UI_THEME_COOKIE_NAME}=warm-paper" in cookie_hdr

    # Reset to null -> clears account preference and cookie, follows server default again.
    cleared = client.request("PATCH", "/api/me", session=member_session, json={"ui_theme": None})
    assert cleared.status_code == 200
    cd = cleared.json()
    assert cd["ui_theme"] is None
    assert cd["server_ui_theme"] == "clean-slate"
    assert cd["effective_ui_theme"] == "clean-slate"
    cleared_cookie = _theme_cookie_header(cleared)
    assert cleared_cookie is not None and "Max-Age=0" in cleared_cookie


def test_public_ui_theme_post_anonymous_and_signed_in(client: _Client, settings: _Settings) -> None:
    _activate_admin(settings)
    admin_session = _session(settings)
    member_session = _upsert_member(settings)

    assert client.request("PUT", "/api/admin/server/ui-theme", session=admin_session, json={"ui_theme": "clean-slate"}).status_code == 200

    # Cross-origin rejected.
    csrf = client.request(
        "POST",
        "/api/ui-theme",
        origin=False,
        headers={"Origin": "https://evil.example"},
        json={"ui_theme": "warm-paper"},
    )
    assert csrf.status_code == 403

    # Anonymous invalid slug -> 400 invalid_ui_theme.
    bad = client.request("POST", "/api/ui-theme", json={"ui_theme": "invalid-slug"})
    assert bad.status_code == 400
    assert bad.json()["error"] == "invalid_ui_theme"

    # Anonymous valid slug -> sets cookie, returns effective + href.
    anon_set = client.request("POST", "/api/ui-theme", json={"ui_theme": "warm-paper"})
    assert anon_set.status_code == 200
    ad = anon_set.json()
    assert ad["ui_theme"] == "warm-paper"
    assert ad["effective_ui_theme"] == "warm-paper"
    assert isinstance(ad["href"], str) and "warm-paper.css" in ad["href"]
    cookie_hdr = _theme_cookie_header(anon_set)
    assert cookie_hdr is not None and f"{ui_theme_prefs.UI_THEME_COOKIE_NAME}=warm-paper" in cookie_hdr

    # Anonymous reset -> clears cookie and falls back to server default.
    anon_clear = client.request("POST", "/api/ui-theme", cookies={ui_theme_prefs.UI_THEME_COOKIE_NAME: "warm-paper"}, json={"ui_theme": None})
    assert anon_clear.status_code == 200
    acd = anon_clear.json()
    assert acd["ui_theme"] is None
    assert acd["effective_ui_theme"] == "clean-slate"
    assert isinstance(acd["href"], str) and "clean-slate.css" in acd["href"]
    clear_hdr = _theme_cookie_header(anon_clear)
    assert clear_hdr is not None and "Max-Age=0" in clear_hdr

    # Signed-in POST updates the account row and syncs the cookie.
    signed_set = client.request("POST", "/api/ui-theme", session=member_session, json={"ui_theme": "default"})
    assert signed_set.status_code == 200
    sd = signed_set.json()
    assert sd["ui_theme"] == "default"
    assert sd["effective_ui_theme"] == "default"
    assert sd["href"] is None
    conn = _db(settings)
    try:
        assert accounts_store.AccountStore(conn).get(2).ui_theme == "default"
    finally:
        conn.close()

    signed_clear = client.request("POST", "/api/ui-theme", session=member_session, json={"ui_theme": None})
    assert signed_clear.status_code == 200
    assert signed_clear.json()["effective_ui_theme"] == "clean-slate"
    conn = _db(settings)
    try:
        assert accounts_store.AccountStore(conn).get(2).ui_theme is None
    finally:
        conn.close()


def test_console_pages_render_ui_theme_cards_and_script(client: _Client, settings: _Settings) -> None:
    _activate_admin(settings)
    admin_session = _session(settings)
    member_session = _upsert_member(settings)

    server_page = client.request("GET", "/admin/server", session=admin_session)
    assert server_page.status_code == 200
    sh = server_page.text
    assert 'id="server-ui-theme"' in sh
    assert 'src="/static/js/console_ui_theme.js"' in sh
    assert "data-ui-theme-select" in sh
    assert "data-ui-theme-desc" in sh
    assert "data-ui-theme-save" in sh
    assert "data-ui-theme-result" in sh
    assert "data-ui-theme-pill" in sh
    assert "data-ui-theme-counts" in sh
    assert "var(--error)" not in sh

    profile_page = client.request("GET", "/account/profile", session=member_session)
    assert profile_page.status_code == 200
    ph = profile_page.text
    assert 'id="settings-ui-theme"' in ph
    assert 'src="/static/js/console_ui_theme.js"' in ph
    assert "data-ui-theme-follow" in ph
    assert 'type="checkbox" switch' in ph
    assert "data-ui-theme-picker" in ph
    assert "data-ui-theme-select" in ph
    assert "data-ui-theme-desc" in ph
    assert "data-ui-theme-save" in ph
    assert "data-ui-theme-result" in ph
    assert "data-ui-theme-pill" in ph
    assert "var(--error)" not in ph
    assert "/admin/" not in ph
    assert "console.js.admin." not in ph
