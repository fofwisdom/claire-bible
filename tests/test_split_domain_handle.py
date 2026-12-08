"""Tests for split-domain ActivityPub handles (--fqdn for webOrigin, --site-domain for handleHost)."""

from __future__ import annotations

import os
import socket
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from claire.accounts import federation_readiness
from claire.api import federation_routes, server
from claire.api.federation_internal import INTERNAL_PREFIX, SIGNATURE_HEADER, TIMESTAMP_HEADER, create_internal_federation_app, ensure_service_key, load_service_key, service_key_path, sign_request
from claire.api.security import WebRuntimeConfig
from claire.core.config import Settings
from claire.ops import support_bundle_federation
from claire.store import accounts as accounts_store
from claire.store import auth_db, client_db
from claire.store import db as dbm
from claire.store import federation_notes as notes_store
from claire.store.knowledge_base import get_kb_manager
from claire.store.secrets import reset_secret_service

WEB_ORIGIN = "https://cb.example.com"
WEB_HOST = "cb.example.com"
HANDLE_DOMAIN = "example.com"
OWNER_TOKEN = "owner-" + "o" * 32
PASSWORD = "Correct-Horse-Battery-123!"
ADMIN_PUBLIC_ID = 116412345678901234
MEMBER_PUBLIC_ID = 423456789012


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    for key in list(os.environ):
        if key.startswith(("CLAIRE_", "CB_")):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CLAIRE_SECRET_KEY", "66" * 32)
    reset_secret_service()
    yield
    reset_secret_service()


def _prepare(tmp_path: Path, *, environment: str = "production", public_url: str = WEB_ORIGIN, fqdn: str = WEB_HOST, site_domain: str = HANDLE_DOMAIN, is_public: bool = True) -> tuple[Settings, int]:
    settings = Settings(
        CLAIRE_DB_PATH=str(tmp_path / "claire.db"),
        CLAIRE_VAULT_PATH=str(tmp_path / "vault"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT=environment,
        CLAIRE_PUBLIC_URL=public_url,
        CLAIRE_FQDN=fqdn,
        CLAIRE_SITE_DOMAIN=site_domain,
        CLAIRE_INJECT_TOKEN=OWNER_TOKEN,
        CLAIRE_READONLY_TOKEN="readonly-" + "r" * 32,
        CLAIRE_ANONYMOUS_READONLY=True,
        CLAIRE_MULTI_THEME=True,
    )
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        store = accounts_store.AccountStore(conn)
        store.complete_setup(1, username="admin_kim", display_name="Admin Kim")
        conn.execute("UPDATE accounts SET public_id=?, profile_public=1 WHERE id=1", (ADMIN_PUBLIC_ID,))
        store.set_setting("mode", "network", updated_by=1)
        cur = conn.execute(
            "INSERT INTO accounts (public_id, username, role, status, display_name, summary, profile_public, created_at, activated_at, updated_at) VALUES (?, 'alice_split', 'member', 'active', 'Alice Split', 'Split domain bio.', 1, 100.0, 100.0, 100.0)",
            (MEMBER_PUBLIC_ID,),
        )
        conn.commit()
        assert cur.lastrowid is not None
        member_id = int(cur.lastrowid)
    finally:
        conn.close()

    auth = auth_db.connect_auth_db(auth_db.auth_db_path(tmp_path))
    try:
        auth_db.set_password(auth, member_id, PASSWORD, username="alice_split")
    finally:
        auth.close()

    kb = get_kb_manager(settings).define_kb("Alice Split KB", account_id=member_id, is_personal=True)
    conn = dbm.connect_existing(settings.db_file)
    try:
        conn.execute("UPDATE knowledge_bases SET is_public=? WHERE id=?", (1 if is_public else 0, kb.id))
        conn.commit()
    finally:
        conn.close()

    client_conn = client_db.connect_client_db(client_db.client_db_path(settings.db_file))
    try:
        client_db.init_client_db(client_conn)
        notes_store.add_note(
            client_conn,
            account_id=member_id,
            salt=b"splitsalt",
            taken=lambda _n: False,
            in_reply_to_iri=None,
            audience_iri=None,
            content_text="Split domain note",
            content_html="<p>Split domain note</p>",
            mentions=[],
            summary=None,
            sensitive=False,
            language="en",
            tags=[],
            now=1700000100.0,
        )
        client_conn.commit()
    finally:
        client_conn.close()
    return settings, member_id


def _session(settings: Settings, account_id: int) -> str:
    conn = dbm.connect_existing(settings.db_file)
    try:
        return accounts_store.create_account_session(conn, account_id=account_id, scope="owner", now=time.time())
    finally:
        conn.close()


# --- Unit & interface tests ---


def test_runtime_handle_host_prefers_site_domain_and_falls_back(tmp_path: Path) -> None:
    """WebRuntimeConfig.handle_host returns site_domain when set and expected_authority otherwise."""
    split, _ = _prepare(tmp_path / "split")
    cfg = WebRuntimeConfig.from_settings(split)
    assert cfg.public_origin == WEB_ORIGIN
    assert cfg.expected_authority == WEB_HOST
    assert cfg.handle_host == HANDLE_DOMAIN

    single, _ = _prepare(tmp_path / "single", site_domain="")
    cfg_single = WebRuntimeConfig.from_settings(single)
    assert cfg_single.handle_host == WEB_HOST


def test_split_domain_internal_config_and_api_handles(tmp_path: Path) -> None:
    """Internal /config, user home APIs, federation status, notes, /about, support bundle, and GF19 emit handle_host."""
    settings, member_id = _prepare(tmp_path, is_public=False)
    session = _session(settings, member_id)

    ensure_service_key(service_key_path(settings.data_dir))
    key = load_service_key(service_key_path(settings.data_dir))
    internal_routes = federation_routes.federation_internal_routes(settings)
    itc = TestClient(create_internal_federation_app(settings, routes=internal_routes))
    ts = str(int(time.time()))
    cfg_path = f"{INTERNAL_PREFIX}/config"
    cfg_res = itc.get(cfg_path, headers={TIMESTAMP_HEADER: ts, SIGNATURE_HEADER: sign_request(key, "GET", cfg_path, ts, b"")})
    assert cfg_res.status_code == 200
    assert cfg_res.json()["canonical_origin"] == WEB_ORIGIN
    assert cfg_res.json()["handle_host"] == HANDLE_DOMAIN

    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    with TestClient(app, base_url=WEB_ORIGIN) as tc:
        # User Home API and private visitor SSR
        home_prof = tc.get("/@alice_split/home-profile")
        assert home_prof.status_code == 200
        assert home_prof.json()["actor"]["handle"] == f"@alice_split@{HANDLE_DOMAIN}"
        assert home_prof.json()["actor"]["actor_url"] == f"{WEB_ORIGIN}/ap/actors/{MEMBER_PUBLIC_ID}"

        priv = tc.get("/@alice_split/")
        assert priv.status_code == 200
        assert f"@alice_split@{HANDLE_DOMAIN}" in priv.text
        assert f"@alice_split@{WEB_HOST}" not in priv.text
        assert f'href="{WEB_ORIGIN}/ap/actors/{MEMBER_PUBLIC_ID}"' in priv.text

        # Account federation status (session UI & v1)
        hdrs = {"Cookie": f"__Host-claire_session={session}", "Origin": WEB_ORIGIN}
        st = tc.get("/api/federation/status", headers=hdrs)
        assert st.status_code == 200
        assert st.json()["handle"] == f"@alice_split@{HANDLE_DOMAIN}"
        assert st.json()["actor_id"] == f"{WEB_ORIGIN}/ap/actors/{MEMBER_PUBLIC_ID}"

        v1_st = tc.get("/api/v1/federation/status", headers=hdrs)
        assert v1_st.status_code == 200
        assert v1_st.json()["handle"] == f"@alice_split@{HANDLE_DOMAIN}"

        # Mention suggestions and composing a Note (both handle_host and expected_authority exclude self-mention)
        sugg = tc.get("/api/federation/mention-suggestions?q=admin", headers=hdrs)
        assert sugg.status_code == 200
        assert sugg.json()["suggestions"][0]["handle"] == f"@admin_kim@{HANDLE_DOMAIN}"

        note_res = tc.post(
            "/api/federation/notes",
            headers=hdrs,
            json={"content": f"Hi @alice_split@{HANDLE_DOMAIN} and @alice_split@{WEB_HOST} and @admin_kim@{HANDLE_DOMAIN}"},
        )
        assert note_res.status_code == 201
        note_body = note_res.json()["note"]
        assert note_body["mentions"] == [f"@admin_kim@{HANDLE_DOMAIN}"]
        item_id = note_res.json()["item_id"]
        tl_item = tc.get(f"/api/federation/timeline/{item_id}", headers=hdrs)
        assert tl_item.status_code == 200
        assert tl_item.json()["item"]["author"]["handle"] == f"@alice_split@{HANDLE_DOMAIN}"

        # /about curator handle
        about_res = tc.get("/about")
        assert about_res.status_code == 200
        assert f"@admin_kim@{HANDLE_DOMAIN}" in about_res.text

    # Support bundle handle
    now_ts = time.time()
    bundle = support_bundle_federation.collect_account_federation(settings, account_id=member_id, now=now_ts, since=now_ts - 86400)
    assert bundle["actor"]["handle"] == f"@alice_split@{HANDLE_DOMAIN}"
    assert bundle["actor"]["actor_id"] == f"{WEB_ORIGIN}/ap/actors/{MEMBER_PUBLIC_ID}"

    # Readiness GF19 handle search hint
    hb = {
        "received_at": now_ts - 10,
        "traffic": {"inbound_verified": {"count": 0, "hosts": 0}, "inbound_rejected": {"count": 0}, "deliveries": {"succeeded": 0, "failed": {"dns": 0, "tls": 0, "timeout": 0, "http_4xx": 0, "http_5xx": 0, "other": 0}}},
    }
    gf19 = federation_readiness._check_inbound_traffic(WebRuntimeConfig.from_settings(settings), hb, 10.0)
    assert gf19.values["host"] == HANDLE_DOMAIN


# --- E2E browser test ---


def test_e2e_user_home_displays_site_domain_handle_separately_from_fqdn(tmp_path: Path) -> None:
    """Browser E2E: User Home renders @user@--site-domain while actor URL stays on --fqdn web origin."""
    sync_api = pytest.importorskip("playwright.sync_api")
    uvicorn = pytest.importorskip("uvicorn")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
    base = f"http://127.0.0.1:{port}"
    settings, member_id = _prepare(
        tmp_path,
        environment="development",
        public_url=base,
        fqdn=f"127.0.0.1:{port}",
        site_domain="claire.test",
        is_public=True,
    )
    session = _session(settings, member_id)
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not srv.started:
        assert thread.is_alive() and time.monotonic() < deadline, "test server did not start"
        time.sleep(0.05)

    try:
        with sync_api.sync_playwright() as p:
            try:
                browser = p.chromium.launch()
            except Exception as exc:  # noqa: BLE001
                pytest.skip(f"Playwright Chromium is not available: {exc}")
            try:
                owner_ctx = browser.new_context(viewport={"width": 1280, "height": 900})
                owner_ctx.add_cookies([{"name": "claire_session", "value": session, "url": base}])
                owner_page = owner_ctx.new_page()
                owner_page.goto(f"{base}/@alice_split/", wait_until="domcontentloaded")
                owner_page.locator("#home-ap-profile .profile-handle").wait_for(state="visible", timeout=10000)
                assert owner_page.locator("#home-ap-profile .profile-handle").inner_text().strip() == "@alice_split@claire.test"
                assert owner_page.locator(f'link[rel="alternate"][type="application/activity+json"][href="{base}/ap/actors/{MEMBER_PUBLIC_ID}"]').count() == 1
                owner_ctx.close()

                conn = dbm.connect_existing(settings.db_file)
                try:
                    kb = get_kb_manager(settings).personal_kb_for(member_id)
                    conn.execute("UPDATE knowledge_bases SET is_public=0 WHERE id=?", (kb.id,))
                    conn.commit()
                finally:
                    conn.close()

                anon_ctx = browser.new_context(viewport={"width": 1280, "height": 900})
                anon_page = anon_ctx.new_page()
                anon_page.goto(f"{base}/@alice_split/", wait_until="domcontentloaded")
                anon_page.locator("#home-ap-profile .profile-handle").wait_for(state="visible", timeout=10000)
                assert anon_page.locator("#home-ap-profile .profile-handle").inner_text().strip() == "@alice_split@claire.test"
                assert anon_page.locator(f'link[rel="alternate"][type="application/activity+json"][href="{base}/ap/actors/{MEMBER_PUBLIC_ID}"]').count() == 1
                anon_ctx.close()
            finally:
                browser.close()
    finally:
        srv.should_exit = True
        thread.join(timeout=15)
