"""Database-backed public crawling and sitemap settings tests.

I/O: ``claire.store.public_crawling`` reading, saving, resetting, and falling back on ``server_settings`` in ``claire.db``.
Interface: ``GET/HEAD/PUT/DELETE /api/admin/server/crawling``, ``#server-crawling`` card on ``/admin/server``, ``admin_audit``, and live effects on ``GET /robots.txt`` and ``GET /sitemap.xml``.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.testclient import TestClient

from claire.api import server
from claire.core.config import Settings
from claire.store import accounts as accounts_store
from claire.store import auth_db
from claire.store import db as dbm
from claire.store import public_crawling
from claire.store.secrets import reset_secret_service
from tests.auth_helpers import issue_session_token

ORIGIN = "https://claire.example.com"


@pytest.fixture(autouse=True)
def _clean_claire_env(monkeypatch: pytest.MonkeyPatch):
    reset_secret_service()
    server._sitemap_cache.clear()
    for key in list(os.environ):
        if key.startswith("CLAIRE_"):
            monkeypatch.delenv(key, raising=False)
    yield
    server._sitemap_cache.clear()
    reset_secret_service()


def _make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_file = data_dir / "claire.db"
    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()
    params: dict[str, Any] = {
        "_env_file": None,
        "CLAIRE_DB_PATH": str(db_file),
        "CLAIRE_ENVIRONMENT": "production",
        "CLAIRE_FQDN": "claire.example.com",
        "CLAIRE_ROBOTS_POLICY": "public",
        "CLAIRE_BLOCK_AI_CRAWLERS": True,
        "CLAIRE_SITEMAP_ENABLED": True,
        "CLAIRE_SITEMAP_CACHE_TTL": 900,
    }
    params.update(overrides)
    return Settings(**params)


def _admin_and_member_sessions(settings: Settings) -> tuple[str, str, str]:
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    assert app is not None
    conn = dbm.connect_existing(Path(settings.db_file))
    try:
        store = accounts_store.AccountStore(conn)
        if store.get(1).status == "setup_required":
            store.complete_setup(1, username="crawladmin", display_name="Admin")
        now = time.time()
        cur = conn.execute(
            "INSERT INTO accounts (public_id, username, role, status, display_name, created_at, activated_at, updated_at) VALUES (?, 'crawlmember', 'member', 'active', 'Member', ?, ?, ?)",
            ((1 << 57) + 881, now, now, now),
        )
        conn.commit()
        admin = accounts_store.create_account_session(conn, account_id=1, scope="owner", now=now)
        stale_admin = accounts_store.create_account_session(conn, account_id=1, scope="owner", now=now - 3600)
        member_id = cur.lastrowid
        assert member_id is not None
        member = accounts_store.create_account_session(conn, account_id=int(member_id), scope="owner", now=now)
        return admin, stale_admin, member
    finally:
        conn.close()


def test_db_io_save_read_reset_and_corrupt_fallback(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    settings = _make_settings(tmp_path, robots_policy="public", block_ai_crawlers=True, sitemap_enabled=True, sitemap_cache_ttl=900)
    conn = dbm.connect_existing(Path(settings.db_file))
    try:
        assert public_crawling.read_stored_config(conn) is None
        cfg, source = public_crawling.resolve_public_crawling_config(conn, settings)
        assert source == "environment"
        assert cfg == public_crawling.env_defaults(settings)

        override = public_crawling.PublicCrawlingConfig(
            robots_policy="public",
            block_ai_crawlers=False,
            sitemap_enabled=False,
            sitemap_cache_ttl=120,
            custom_rules="User-agent: Bingbot\r\nAllow: /\t# tab ok\r\n",
        )
        saved = public_crawling.save_public_crawling_config(conn, override, updated_by=1)
        assert saved.custom_rules == "User-agent: Bingbot\nAllow: /\t# tab ok\n"
        assert public_crawling.read_stored_config(conn) == saved

        loaded_cfg, loaded_source = public_crawling.load_public_crawling_config(settings)
        assert loaded_source == "database"
        assert loaded_cfg == saved

        assert public_crawling.reset_public_crawling_config(conn) is True
        assert public_crawling.reset_public_crawling_config(conn) is False
        assert public_crawling.read_stored_config(conn) is None

        # Corrupt JSON and invalid stored shapes fall back cleanly to environment_fallback.
        caplog.set_level(logging.WARNING, logger="claire.store.public_crawling")
        for bad_value in ("{not-json", "[1, 2]", '{"robots_policy": "public"}'):
            conn.execute(
                "INSERT INTO server_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (public_crawling.SETTING_KEY, bad_value, time.time(), 1),
            )
            conn.commit()
            fb_cfg, fb_source = public_crawling.load_public_crawling_config(settings)
            assert fb_source == "environment_fallback"
            assert fb_cfg == public_crawling.env_defaults(settings)
        assert caplog.records
    finally:
        conn.close()


def test_missing_db_file_and_missing_table_safety(tmp_path: Path) -> None:
    missing_settings = SimpleNamespace(
        db_file=tmp_path / "does_not_exist.db",
        robots_policy="disallow_all",
        block_ai_crawlers=False,
        sitemap_enabled=False,
        sitemap_cache_ttl=45,
    )
    cfg, source = public_crawling.load_public_crawling_config(missing_settings)
    assert source == "environment"
    assert cfg == public_crawling.PublicCrawlingConfig(
        robots_policy="disallow_all",
        block_ai_crawlers=False,
        sitemap_enabled=False,
        sitemap_cache_ttl=45,
        custom_rules="",
    )

    bare_db = tmp_path / "bare.db"
    bare_conn = sqlite3.connect(bare_db)
    try:
        bare_conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
        bare_conn.commit()
        assert public_crawling.read_stored_config(bare_conn) is None
    finally:
        bare_conn.close()

    bare_settings = SimpleNamespace(
        db_file=bare_db,
        robots_policy="public",
        block_ai_crawlers=True,
        sitemap_enabled=True,
        sitemap_cache_ttl=900,
    )
    bare_cfg, bare_source = public_crawling.load_public_crawling_config(bare_settings)
    assert bare_source == "environment"
    assert bare_cfg == public_crawling.env_defaults(bare_settings)


def test_crawling_admin_api_security_validation_audit_and_card(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    admin, stale_admin, member = _admin_and_member_sessions(settings)
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    path = "/api/admin/server/crawling"

    valid_payload = {
        "robots_policy": "public",
        "block_ai_crawlers": False,
        "sitemap_enabled": True,
        "sitemap_cache_ttl": 300,
        "custom_rules": "Crawl-delay: 5",
    }

    with TestClient(app, base_url=ORIGIN) as tc:
        admin_headers = {"Cookie": f"__Host-claire_session={admin}", "Origin": ORIGIN, "Host": "claire.example.com"}
        member_headers = {"Cookie": f"__Host-claire_session={member}", "Origin": ORIGIN, "Host": "claire.example.com"}

        # Anonymous and non-admin member -> 404 on GET/HEAD/PUT/DELETE.
        assert tc.get(path, headers={"Host": "claire.example.com"}).status_code == 404
        assert tc.get(path, headers=member_headers).status_code == 404
        assert tc.head(path, headers=member_headers).status_code == 404
        assert tc.put(path, json=valid_payload, headers=member_headers).status_code == 404
        assert tc.delete(path, headers=member_headers).status_code == 404

        # Same-origin check -> 403 forbidden.
        tc.cookies.clear()
        assert tc.put(path, json=valid_payload, headers={"Cookie": f"__Host-claire_session={admin}", "Origin": "https://evil.example", "Host": "claire.example.com"}).status_code == 403
        assert tc.delete(path, headers={"Cookie": f"__Host-claire_session={admin}", "Origin": "https://evil.example", "Host": "claire.example.com"}).status_code == 403

        # Step-up checks: stale session -> 401 reauth_required, bearer -> 403 step_up_requires_session.
        tc.cookies.clear()
        stale_headers = {"Cookie": f"__Host-claire_session={stale_admin}", "Origin": ORIGIN, "Host": "claire.example.com"}
        r_stale_put = tc.put(path, json=valid_payload, headers=stale_headers)
        assert r_stale_put.status_code == 401 and r_stale_put.json()["error"] == "reauth_required"
        r_stale_del = tc.delete(path, headers=stale_headers)
        assert r_stale_del.status_code == 401 and r_stale_del.json()["error"] == "reauth_required"

        tc.cookies.clear()
        bearer_owner = issue_session_token(Path(settings.db_file), account_id=1, scope="owner")
        bearer_headers = {"Authorization": f"Bearer {bearer_owner}", "Origin": ORIGIN, "Host": "claire.example.com"}
        r_bearer_put = tc.put(path, json=valid_payload, headers=bearer_headers)
        assert r_bearer_put.status_code == 403 and r_bearer_put.json()["error"] == "step_up_requires_session"
        r_bearer_del = tc.delete(path, headers=bearer_headers)
        assert r_bearer_del.status_code == 403 and r_bearer_del.json()["error"] == "step_up_requires_session"
        tc.cookies.clear()

        # Initial GET + HEAD + card HTML.
        initial = tc.get(path, headers=admin_headers)
        assert initial.status_code == 200
        assert initial.headers.get("cache-control") == "no-store"
        assert initial.json()["source"] == "environment"
        assert initial.json()["has_public_targets"] is True
        assert tc.head(path, headers=admin_headers).status_code == 200

        page = tc.get("/admin/server", headers={**admin_headers, "Accept-Language": "en"})
        assert page.status_code == 200
        assert 'id="server-crawling"' in page.text
        assert 'data-crawling-form' in page.text
        assert 'data-crawling-source="environment"' in page.text
        assert '<script src="/static/js/server_crawling.js" defer></script>' in page.text
        assert "data-crawling-corrupt" not in page.text
        assert "data-crawling-no-public" not in page.text

        # Validation error codes on PUT.
        for bad_body in (
            {},
            {"robots_policy": "public"},
            {**valid_payload, "unknown": 1},
        ):
            r = tc.put(path, json=bad_body, headers=admin_headers)
            assert r.status_code == 400 and r.json()["error"] == "invalid_request", bad_body

        invalid_cases = [
            ({**valid_payload, "robots_policy": "allow_all"}, "invalid_robots_policy"),
            ({**valid_payload, "robots_policy": 123}, "invalid_robots_policy"),
            ({**valid_payload, "block_ai_crawlers": "true"}, "invalid_block_ai_crawlers"),
            ({**valid_payload, "sitemap_enabled": 1}, "invalid_sitemap_enabled"),
            ({**valid_payload, "sitemap_cache_ttl": -1}, "invalid_sitemap_cache_ttl"),
            ({**valid_payload, "sitemap_cache_ttl": 86401}, "invalid_sitemap_cache_ttl"),
            ({**valid_payload, "sitemap_cache_ttl": 1.5}, "invalid_sitemap_cache_ttl"),
            ({**valid_payload, "sitemap_cache_ttl": True}, "invalid_sitemap_cache_ttl"),
            ({**valid_payload, "sitemap_cache_ttl": "300"}, "invalid_sitemap_cache_ttl"),
            ({**valid_payload, "custom_rules": 123}, "invalid_custom_rules"),
            ({**valid_payload, "custom_rules": "a" * 8193}, "invalid_custom_rules"),
            ({**valid_payload, "custom_rules": "Allow: /\x00"}, "invalid_custom_rules"),
            ({**valid_payload, "custom_rules": "Allow: /\u2028"}, "invalid_custom_rules"),
        ]
        for bad_body, expected_error in invalid_cases:
            r = tc.put(path, json=bad_body, headers=admin_headers)
            assert r.status_code == 400 and r.json()["error"] == expected_error, (bad_body, r.text)

        # Valid PUT saves override, clears sitemap cache, updates preview & card.
        server._sitemap_cache["claire.example.com"] = (time.time(), '"stale"', b"<stale/>")
        saved_resp = tc.put(path, json=valid_payload, headers=admin_headers)
        assert saved_resp.status_code == 200
        assert saved_resp.headers.get("cache-control") == "no-store"
        saved_data = saved_resp.json()
        assert saved_data["source"] == "database"
        assert saved_data["config"] == valid_payload
        assert "Crawl-delay: 5" in saved_data["robots_txt_preview"]
        assert "User-agent: GPTBot" not in saved_data["robots_txt_preview"]
        assert "claire.example.com" not in server._sitemap_cache

        page_after = tc.get("/admin/server", headers={**admin_headers, "Accept-Language": "en"})
        assert 'data-crawling-source="database"' in page_after.text
        assert "Crawl-delay: 5" in page_after.text

        # Corrupt stored row triggers corrupt notice on card.
        conn = dbm.connect_existing(Path(settings.db_file))
        try:
            conn.execute("UPDATE server_settings SET value='not-json' WHERE key=?", (public_crawling.SETTING_KEY,))
            conn.commit()
        finally:
            conn.close()
        corrupt_page = tc.get("/admin/server", headers={**admin_headers, "Accept-Language": "en"})
        assert 'data-crawling-source="environment_fallback"' in corrupt_page.text
        assert "data-crawling-corrupt" in corrupt_page.text

        # Restore valid override then DELETE reset.
        assert tc.put(path, json=valid_payload, headers=admin_headers).status_code == 200
        server._sitemap_cache["claire.example.com"] = (time.time(), '"stale2"', b"<stale/>")
        del_resp = tc.delete(path, headers=admin_headers)
        assert del_resp.status_code == 200
        assert del_resp.headers.get("cache-control") == "no-store"
        assert del_resp.json()["source"] == "environment"
        assert del_resp.json()["config"] == public_crawling.env_defaults(settings).to_dict()
        assert "claire.example.com" not in server._sitemap_cache

    auth = auth_db.connect_auth_db(auth_db.auth_db_path(Path(settings.data_dir)))
    try:
        updates = [a for a in auth_db.list_admin_audit(auth) if a["action"] == "server.crawling.update"]
        resets = [a for a in auth_db.list_admin_audit(auth) if a["action"] == "server.crawling.reset"]
        assert len(updates) == 2
        assert updates[1]["detail"] == {"old": None, "new": valid_payload}
        assert updates[0]["detail"] == {"old": None, "new": valid_payload}
        assert len(resets) == 1
        assert resets[0]["detail"] == {"old": valid_payload, "deleted": True}
        assert {a["actor_account_id"] for a in updates + resets} == {1}
    finally:
        auth.close()


def test_live_robots_and_sitemap_effects_and_fail_closed(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    admin, _stale, _member = _admin_and_member_sessions(settings)
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    path = "/api/admin/server/crawling"

    conn = dbm.connect_existing(Path(settings.db_file))
    try:
        conn.execute("INSERT INTO documents (id, title, fetched_at, hidden) VALUES ('doc-crawl-1', 'Doc 1', 1729000000.0, 0)")
        conn.commit()
    finally:
        conn.close()

    with TestClient(app, base_url=ORIGIN) as tc:
        admin_headers = {"Cookie": f"__Host-claire_session={admin}", "Origin": ORIGIN, "Host": "claire.example.com"}
        pub_headers = {"Host": "claire.example.com"}

        # 1. Public mode with custom_rules, block_ai_crawlers=False, sitemap_cache_ttl=0 -> max-age=0 and no stale cache.
        r1 = tc.put(
            path,
            json={
                "robots_policy": "public",
                "block_ai_crawlers": False,
                "sitemap_enabled": True,
                "sitemap_cache_ttl": 0,
                "custom_rules": "User-agent: Googlebot\nAllow: /silvercord/",
            },
            headers=admin_headers,
        )
        assert r1.status_code == 200

        robots1 = tc.get("/robots.txt", headers=pub_headers)
        assert robots1.status_code == 200
        assert "User-agent: Googlebot\nAllow: /silvercord/" in robots1.text
        assert "User-agent: GPTBot" not in robots1.text
        assert "Sitemap: https://claire.example.com/sitemap.xml" in robots1.text

        sm1 = tc.get("/sitemap.xml", headers=pub_headers)
        assert sm1.status_code == 200
        assert sm1.headers.get("cache-control") == "public, max-age=0"
        ns = {"ns": "http://www.sitemaps.org/schemas/sitemap/0.9"}
        urls1 = [el.text for el in ET.fromstring(sm1.text).findall(".//ns:loc", ns) if el.text]
        assert len([u for u in urls1 if "/silvercord/" in u]) == 1

        # Insert another document; TTL=0 must bypass stale cache and show the new document immediately.
        conn = dbm.connect_existing(Path(settings.db_file))
        try:
            conn.execute("INSERT INTO documents (id, title, fetched_at, hidden) VALUES ('doc-crawl-2', 'Doc 2', 1729000100.0, 0)")
            conn.commit()
        finally:
            conn.close()
        sm2 = tc.get("/sitemap.xml", headers=pub_headers)
        assert sm2.status_code == 200
        assert sm2.headers.get("cache-control") == "public, max-age=0"
        urls2 = [el.text for el in ET.fromstring(sm2.text).findall(".//ns:loc", ns) if el.text]
        assert len([u for u in urls2 if "/silvercord/" in u]) == 2

        # 2. sitemap_enabled=False -> /sitemap.xml 404 and Sitemap: omitted from /robots.txt.
        assert tc.put(
            path,
            json={
                "robots_policy": "public",
                "block_ai_crawlers": True,
                "sitemap_enabled": False,
                "sitemap_cache_ttl": 900,
                "custom_rules": "Crawl-delay: 2",
            },
            headers=admin_headers,
        ).status_code == 200
        robots2 = tc.get("/robots.txt", headers=pub_headers).text
        assert "User-agent: GPTBot" in robots2
        assert "Crawl-delay: 2" in robots2
        assert "Sitemap:" not in robots2
        assert tc.get("/sitemap.xml", headers=pub_headers).status_code == 404

        # 3. disallow_all -> fail-closed Disallow: / ignoring custom_rules, sitemap 404.
        assert tc.put(
            path,
            json={
                "robots_policy": "disallow_all",
                "block_ai_crawlers": False,
                "sitemap_enabled": True,
                "sitemap_cache_ttl": 900,
                "custom_rules": "Allow: /should-never-appear",
            },
            headers=admin_headers,
        ).status_code == 200
        robots3 = tc.get("/robots.txt", headers=pub_headers).text
        assert robots3 == "User-agent: *\nDisallow: /\n"
        assert "should-never-appear" not in robots3
        # Note: sitemap_enabled is True, policy is disallow_all, public targets still exist -> sitemap still respects sitemap_enabled unless no public KBs.
        # Wait: let's verify fail-closed when no public KBs exist too.
        assert tc.put(
            path,
            json={
                "robots_policy": "public",
                "block_ai_crawlers": True,
                "sitemap_enabled": True,
                "sitemap_cache_ttl": 900,
                "custom_rules": "Allow: /also-never-appear",
            },
            headers=admin_headers,
        ).status_code == 200

        conn = dbm.connect_existing(Path(settings.db_file))
        try:
            conn.execute("UPDATE knowledge_bases SET is_public = 0")
            conn.commit()
        finally:
            conn.close()
        robots4 = tc.get("/robots.txt", headers=pub_headers).text
        assert robots4 == "User-agent: *\nDisallow: /\n"
        assert "also-never-appear" not in robots4
        assert tc.get("/sitemap.xml", headers=pub_headers).status_code == 404

        no_pub_page = tc.get("/admin/server", headers={**admin_headers, "Accept-Language": "en"})
        assert no_pub_page.status_code == 200
        assert "data-crawling-no-public" in no_pub_page.text

        # 4. Re-open public KB and DELETE reset restores env defaults.
        conn = dbm.connect_existing(Path(settings.db_file))
        try:
            conn.execute("UPDATE knowledge_bases SET is_public = 1")
            conn.commit()
        finally:
            conn.close()
        assert tc.delete(path, headers=admin_headers).status_code == 200
        robots5 = tc.get("/robots.txt", headers=pub_headers).text
        assert "also-never-appear" not in robots5
        assert "User-agent: GPTBot" in robots5
        assert "Sitemap: https://claire.example.com/sitemap.xml" in robots5
