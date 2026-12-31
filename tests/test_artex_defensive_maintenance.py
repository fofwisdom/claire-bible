"""Tests for ARTEX defensive cybersecurity maintenance controls and security-audit CLI."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from claire import cli as claire_cli
from claire.api import oauth, oauth_cimd, oidc, security, server
from claire.api.routes.public_site import build_public_site_routes
from claire.core.config import Settings
from claire.ops import security_audit
from claire.store import accounts as accounts_store
from claire.store import auth_db
from claire.store import db as dbm
from claire.store import permalinks
from claire.store import plugins as plugins_store
from claire.store import public_crawling
from types import SimpleNamespace


@pytest.fixture(autouse=True)
def _reset_rate_limiters() -> None:
    oauth_cimd.clear_cimd_cache()
    with oauth._RATE_LOCK:
        oauth._PUBLIC_ENDPOINT_WINDOWS.clear()
        oauth._last_transient_prune_at = 0.0


def _make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    log_dir = tmp_path / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    db_file = data_dir / "claire.db"
    env_data: dict[str, Any] = {
        "CLAIRE_DB_PATH": str(db_file),
        "CLAIRE_LOG_DIR": str(log_dir),
        "CLAIRE_ENVIRONMENT": overrides.pop("environment", "development"),
        "CLAIRE_FQDN": overrides.pop("fqdn", "testserver"),
        "CLAIRE_PROVIDER": "mock",
        "CLAIRE_SECRET_KEY": "42" * 32,
    }
    alias_map = {
        "trusted_proxies": "CLAIRE_TRUSTED_PROXIES",
        "cloudflare_ips_only": "CLAIRE_CLOUDFLARE_IPS_ONLY",
        "allow_private_networks": "CLAIRE_ALLOW_PRIVATE_NETWORKS",
    }
    for key, value in overrides.items():
        env_data[alias_map.get(key, key)] = value
    return Settings.model_validate(env_data)


def _init_migrated_db(settings: Settings) -> None:
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()
    auth_path = auth_db.auth_db_path(settings.data_dir)
    aconn = auth_db.connect_auth_db(auth_path)
    aconn.close()


def _make_oauth_app(settings: Settings) -> Starlette:
    config = security.WebRuntimeConfig.from_settings(settings)
    app = Starlette(routes=oauth.build_oauth_routes())
    app.state.runtime_config = config
    app.state.allow_http_cimd_for_tests = True
    return app


@pytest.mark.asyncio
async def test_cimd_dns_runs_inside_deadline_on_outbound_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    called_via_outbound: list[str] = []

    async def _fake_run_outbound(fn: Any, *args: Any, **kwargs: Any) -> Any:
        called_via_outbound.append(getattr(fn, "__name__", ""))
        await asyncio.sleep(0.2)
        return "93.184.216.34"

    monkeypatch.setattr(oauth_cimd, "run_outbound", _fake_run_outbound)
    monkeypatch.setattr(oauth_cimd, "CIMD_FETCH_TIMEOUT_SECONDS", 0.05)

    with pytest.raises(oauth_cimd.CimdError, match="Failed to fetch CIMD metadata"):
        await oauth_cimd.fetch_cimd_metadata("https://slowdns.example/oauth/meta.json")
    assert called_via_outbound == ["_resolve_and_pin_host"]


@pytest.mark.asyncio
async def test_cimd_concurrent_fetch_cap_rejects_excess() -> None:
    gate = asyncio.Event()
    started = asyncio.Event()
    active = 0
    max_seen = 0

    async def _slow_fetcher(_url: str) -> tuple[int, dict[str, str], bytes]:
        nonlocal active, max_seen
        active += 1
        max_seen = max(max_seen, active)
        if active >= oauth_cimd.CIMD_MAX_CONCURRENT_FETCHES:
            started.set()
        await gate.wait()
        active -= 1
        return 200, {"content-type": "application/json"}, b'{"client_id":"https://c.example/m","redirect_uris":["https://c.example/cb"]}'

    tasks = [
        asyncio.create_task(
            oauth_cimd.fetch_cimd_metadata(
                f"https://c{idx}.example/oauth/meta.json",
                fetcher=_slow_fetcher,
            )
        )
        for idx in range(oauth_cimd.CIMD_MAX_CONCURRENT_FETCHES)
    ]
    await asyncio.wait_for(started.wait(), timeout=2.0)

    with pytest.raises(oauth_cimd.CimdError) as exc_info:
        await oauth_cimd.fetch_cimd_metadata("https://overflow.example/oauth/meta.json", fetcher=_slow_fetcher)
    assert exc_info.value.status_code == 429
    assert max_seen == oauth_cimd.CIMD_MAX_CONCURRENT_FETCHES

    gate.set()
    results = await asyncio.gather(*tasks, return_exceptions=True)
    assert len(results) == oauth_cimd.CIMD_MAX_CONCURRENT_FETCHES


def test_oauth_dcr_cap_is_isolated_from_mastodon_apps_and_transient_rows_prune(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _make_settings(tmp_path, fqdn="127.0.0.1:8766")
    _init_migrated_db(settings)
    monkeypatch.setattr(oauth, "DCR_DAILY_REGISTRATION_CAP", 2)

    conn = dbm.connect_existing(settings.db_file)
    try:
        dbm.register_oauth_application(conn, "Masto 1", ["https://m1.example/cb"], scopes="read", website=None)
        dbm.register_oauth_application(conn, "Masto 2", ["https://m2.example/cb"], scopes="read", website=None)
        # Expired pending request for a CIMD client that is not in oauth_clients.
        dbm.create_oauth_pending_request(
            conn,
            client_id="https://cimd.example/client.json",
            redirect_uri="https://cimd.example/cb",
            code_challenge="challenge_value_1234567890",
            ttl=-10.0,
        )
        # Expired device code.
        dbm.create_oauth_device_code(conn, client_id="https://cimd.example/client.json", ttl=-10.0)
        # Expired authorization code.
        conn.execute(
            "INSERT INTO oauth_codes (code, client_id, redirect_uri, code_challenge, expires_at) VALUES (?, ?, ?, ?, ?)",
            (dbm.hash_oauth_secret("expired_code"), "https://cimd.example/client.json", "https://cimd.example/cb", "c", time.time() - 10.0),
        )
        conn.commit()
    finally:
        conn.close()

    with TestClient(_make_oauth_app(settings), base_url="http://127.0.0.1:8766") as client:
        # Mastodon apps must not exhaust MCP DCR cap.
        r1 = client.post("/oauth/register", json={"client_name": "MCP 1", "redirect_uris": ["https://mcp1.example/cb"]})
        r2 = client.post("/oauth/register", json={"client_name": "MCP 2", "redirect_uris": ["https://mcp2.example/cb"]})
        r3 = client.post("/oauth/register", json={"client_name": "MCP 3", "redirect_uris": ["https://mcp3.example/cb"]})
        assert (r1.status_code, r2.status_code, r3.status_code) == (201, 201, 429)

        cid = r1.json()["client_id"]
        # Oversized state is rejected before creating a pending row.
        bad_state = client.get(
            "/oauth/authorize",
            params={
                "response_type": "code",
                "client_id": cid,
                "redirect_uri": "https://mcp1.example/cb",
                "code_challenge": "challenge_value_1234567890",
                "code_challenge_method": "S256",
                "state": "x" * 600,
            },
            follow_redirects=False,
        )
        assert bad_state.status_code == 400

        # Active authorize triggers opportunistic transient pruning.
        ok = client.get(
            "/oauth/authorize",
            params={
                "response_type": "code",
                "client_id": cid,
                "redirect_uri": "https://mcp1.example/cb",
                "code_challenge": "challenge_value_1234567890",
                "code_challenge_method": "S256",
                "state": "ok",
            },
            follow_redirects=False,
        )
        assert ok.status_code == 303

    conn = dbm.connect_existing(settings.db_file)
    try:
        assert conn.execute("SELECT COUNT(*) FROM oauth_pending_requests WHERE client_id='https://cimd.example/client.json'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM oauth_device_codes WHERE client_id='https://cimd.example/client.json'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM oauth_codes WHERE client_id='https://cimd.example/client.json'").fetchone()[0] == 0
    finally:
        conn.close()


def test_oauth_authorize_rate_limit_and_active_pending_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _make_settings(tmp_path, fqdn="127.0.0.1:8766")
    _init_migrated_db(settings)
    monkeypatch.setattr(oauth, "_AUTHORIZE_RATE_LIMIT_MAX_REQUESTS", 2)
    monkeypatch.setattr(dbm, "OAUTH_MAX_ACTIVE_PENDING_REQUESTS", 1)

    with TestClient(_make_oauth_app(settings), base_url="http://127.0.0.1:8766") as client:
        reg = client.post("/oauth/register", json={"client_name": "Agent", "redirect_uris": ["https://a.example/cb"]})
        assert reg.status_code == 201
        cid = reg.json()["client_id"]
        params = {
            "response_type": "code",
            "client_id": cid,
            "redirect_uri": "https://a.example/cb",
            "code_challenge": "challenge_value_1234567890",
            "code_challenge_method": "S256",
        }
        assert client.get("/oauth/authorize", params=params, follow_redirects=False).status_code == 303
        # Second request hits active pending cap.
        capped = client.get("/oauth/authorize", params=params, follow_redirects=False)
        assert capped.status_code == 429
        assert capped.headers["retry-after"] == "60"
        # Third request hits per-IP rate limit.
        limited = client.get("/oauth/authorize", params=params, follow_redirects=False)
        assert limited.status_code == 429


def test_refresh_oauth_token_concurrent_replay_revokes_family(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, fqdn="127.0.0.1:8766")
    _init_migrated_db(settings)
    conn = dbm.connect_existing(settings.db_file)
    try:
        reg = dbm.register_oauth_client(conn, "Race Client", ["https://race.example/cb"])
        _access, refresh = dbm.create_oauth_token(
            conn,
            client_id=reg["client_id"],
            scope="readonly",
            client_name="Race Client",
            resource="http://127.0.0.1:8766/mcp",
            account_id=dbm.ADMIN_ACCOUNT_ID,
            token_family_id="fam_race_1",
        )
    finally:
        conn.close()

    barrier = threading.Barrier(2)

    def _worker(_idx: int) -> tuple[str, str, str] | None:
        c = dbm.connect_existing(settings.db_file)
        try:
            barrier.wait(timeout=5.0)
            return dbm.refresh_oauth_token(c, refresh, reg["client_id"], expected_resource="http://127.0.0.1:8766/mcp")
        finally:
            c.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(_worker, (0, 1)))

    winners = [r for r in results if r is not None]
    assert len(winners) == 1
    conn = dbm.connect_existing(settings.db_file)
    try:
        active = conn.execute(
            "SELECT COUNT(*) FROM oauth_tokens WHERE token_family_id='fam_race_1' AND revoked_at IS NULL AND rotated_at IS NULL"
        ).fetchone()[0]
        assert active == 0
    finally:
        conn.close()


def test_consume_oidc_state_concurrent_allows_only_one_consumer(tmp_path: Path) -> None:
    auth_path = tmp_path / "auth.db"
    conn = auth_db.connect_auth_db(auth_path)
    try:
        auth_db.save_oidc_state(
            conn,
            key="k_race",
            provider_id="p1",
            state="s_race",
            nonce="n_race",
            code_verifier="v_race",
            purpose="login",
            expires_at=time.time() + 300.0,
        )
    finally:
        conn.close()

    barrier = threading.Barrier(2)

    def _consume(_idx: int) -> bool:
        c = auth_db.connect_auth_db(auth_path)
        try:
            barrier.wait(timeout=5.0)
            auth_db.consume_oidc_state(c, key="k_race", state="s_race")
            return True
        except auth_db.OidcStateNotFoundError:
            return False
        finally:
            c.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(_consume, (0, 1)))
    assert sorted(outcomes) == [False, True]


@pytest.mark.asyncio
async def test_oidc_verify_id_token_rejects_bool_and_non_finite_timestamps() -> None:
    provider = oidc.IdpProviderMeta(
        id="p1",
        issuer="https://idp.example",
        client_id="claire-client",
        client_secret=None,
    )
    client = oidc.OidcClient(provider, "")
    now = time.time()

    async def _fake_payload(id_token: str) -> dict[str, Any]:
        return current_payload

    client._verified_jws_payload = _fake_payload  # type: ignore[method-assign]

    for bad_claims in (
        {"iss": "https://idp.example", "aud": "claire-client", "exp": True, "iat": now, "nonce": "n1", "sub": "u1"},
        {"iss": "https://idp.example", "aud": "claire-client", "exp": float("inf"), "iat": now, "nonce": "n1", "sub": "u1"},
        {"iss": "https://idp.example", "aud": "claire-client", "exp": now + 300, "iat": False, "nonce": "n1", "sub": "u1"},
        {"iss": "https://idp.example", "aud": "claire-client", "exp": now + 300, "iat": float("nan"), "nonce": "n1", "sub": "u1"},
    ):
        current_payload = bad_claims
        with pytest.raises(oidc.OidcVerificationError):
            await client.verify_id_token("dummy", expected_nonce="n1")


def test_robots_and_sitemap_ignore_spoofed_x_forwarded_proto_and_escape_xml(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, environment="production", fqdn="claire.example.com")
    _init_migrated_db(settings)
    conn = dbm.connect_existing(settings.db_file)
    try:
        public_crawling.save_public_crawling_config(
            conn,
            public_crawling.PublicCrawlingConfig(
                robots_policy="public",
                block_ai_crawlers=True,
                sitemap_enabled=True,
                sitemap_cache_ttl=300,
                custom_rules="",
            ),
            updated_by=1,
        )
        kb_id = int(conn.execute("SELECT id FROM knowledge_bases LIMIT 1").fetchone()[0])
        conn.execute("UPDATE knowledge_bases SET is_public=1 WHERE id=?", (kb_id,))
        conn.execute(
            "INSERT INTO documents (id, kb_id, title, published_at, hidden) VALUES ('doc_xml_1', ?, 'Doc', '2026-12-01<bad>&', 0)",
            (kb_id,),
        )
        permalinks.ensure_document(conn, "doc_xml_1", kb_id)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    sitemap_cache: dict[str, tuple[float, str, bytes]] = {}
    app = Starlette(routes=build_public_site_routes(settings=settings, theme_mgr=None, sitemap_cache=sitemap_cache))
    app.state.runtime_config = security.WebRuntimeConfig.from_settings(settings)

    with TestClient(app, base_url="https://claire.example.com") as client:
        robots = client.get("/robots.txt", headers={"Host": "claire.example.com", "X-Forwarded-Proto": "javascript:<evil>"})
        assert robots.status_code == 200
        assert "javascript:" not in robots.text
        assert "Sitemap: https://claire.example.com/sitemap.xml" in robots.text

        sm = client.get("/sitemap.xml", headers={"Host": "claire.example.com", "X-Forwarded-Proto": "http://evil.example/?"})
        assert sm.status_code == 200
        assert "evil.example" not in sm.text
        assert "<loc>https://claire.example.com/</loc>" in sm.text
        assert "2026-12-01&lt;bad&gt;&amp;" in sm.text


def test_security_audit_detects_posture_findings_and_access_log_bursts(tmp_path: Path) -> None:
    settings = _make_settings(
        tmp_path,
        environment="production",
        fqdn="kb.example.com",
        trusted_proxies="",
        cloudflare_ips_only=False,
        allow_private_networks=True,
    )
    _init_migrated_db(settings)

    auth_dir = Path(settings.data_dir) / "auth"
    auth_dir.mkdir(parents=True, exist_ok=True)
    key_file = auth_dir / "master.key"
    key_file.write_text("dummy", encoding="utf-8")
    os.chmod(key_file, 0o644)

    conn = dbm.connect_existing(settings.db_file)
    try:
        plugins_store.initialize(conn, [])
        plugins_store.set_auto_enable_new(conn, True, changed_by=1)
    finally:
        conn.close()

    assert settings.log_dir is not None
    c_log_dir = settings.log_dir / "claire"
    c_log_dir.mkdir(parents=True, exist_ok=True)
    base_ts = time.time() - 30.0
    lines: list[str] = []
    for i in range(32):
        ts = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(base_ts + i * 0.5))
        lines.append(f"{ts} INFO  [claire.api.access] request id={i} method=GET path=/missing-{i} status=404 duration_ms=1.2 client_group=198.51.100.42 scope=anonymous")
    for i in range(12):
        ts = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(base_ts + i * 0.5))
        lines.append(f"{ts} INFO  [claire.api.access] request id=t{i} method=GET path=/silvercord/{{token}} status=404 duration_ms=1.1 client_group=203.0.113.9 scope=anonymous")
    for i in range(21):
        ts = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(base_ts + i * 0.5))
        lines.append(f"{ts} INFO  [claire.api.oauth] oauth refusal method=POST path=/oauth/token status=400 error=invalid_grant description='bad' client_id='c' redirect_origin=-")
    (c_log_dir / "api.log").write_text("\n".join(lines) + "\n", encoding="utf-8")

    report = security_audit.run_security_audit(settings, hours=24)
    assert report["status"] == "alert"
    finding_ids = {f["id"] for f in report["posture"]["findings"]}
    assert {"trusted_proxies_empty", "allow_private_networks_enabled", "auth_key_permissions", "plugin_auto_enable_new"} <= finding_ids
    anomaly_kinds = {a["kind"] for a in report["log_anomalies"]["anomalies"]}
    assert {"route_enumeration_404_burst", "token_route_probe_burst", "oauth_refusal_burst"} <= anomaly_kinds


def test_e2e_artex_probe_to_security_audit_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """E2E: real SafeAccessLogMiddleware writes client_group/scope to api.log, and `claire security-audit --json` detects the probing burst."""
    settings = _make_settings(
        tmp_path,
        environment="development",
        fqdn="127.0.0.1:8766",
        trusted_proxies="127.0.0.1/32",
    )
    _init_migrated_db(settings)

    assert settings.log_dir is not None
    c_log_dir = settings.log_dir / "claire"
    c_log_dir.mkdir(parents=True, exist_ok=True)
    log_path = c_log_dir / "api.log"
    access_logger = logging.getLogger("claire.api.access")
    handler = logging.FileHandler(log_path, encoding="utf-8")
    formatter = logging.Formatter("%(asctime)s.%(msecs)03dZ %(levelname)-5s [%(name)s] %(message)s", datefmt="%Y-%m-%dT%H:%M:%S")
    formatter.converter = time.gmtime
    handler.setFormatter(formatter)
    prev_level = access_logger.level
    access_logger.setLevel(logging.INFO)
    access_logger.addHandler(handler)

    try:
        async def _inner(_request: Request) -> JSONResponse:
            return JSONResponse({"ok": True})

        inner_app = Starlette(routes=[Route("/health", _inner, methods=["GET"])])
        wrapped = security.wrap_web_app(inner_app, settings)

        with TestClient(wrapped, base_url="http://127.0.0.1:8766", client=("127.0.0.1", 50000)) as client:
            for i in range(31):
                resp = client.get(f"/probe-route-{i}", headers={"Host": "127.0.0.1:8766", "X-Forwarded-For": "198.51.100.77"})
                assert resp.status_code == 404
            ok_resp = client.get("/health", headers={"Host": "127.0.0.1:8766", "X-Forwarded-For": "198.51.100.77"})
            assert ok_resp.status_code == 200
        handler.flush()
    finally:
        access_logger.removeHandler(handler)
        access_logger.setLevel(prev_level)
        handler.close()

    log_text = log_path.read_text(encoding="utf-8")
    assert "client_group=198.51.100.77" in log_text
    assert "scope=public" in log_text

    monkeypatch.setattr(claire_cli, "get_settings", lambda: settings)
    rc_alert = claire_cli.main(["security-audit", "--hours", "1", "--fail-on-alert"])
    assert rc_alert == 1
    _ = capsys.readouterr()

    rc_json = claire_cli.main(["security-audit", "--hours", "1", "--json"])
    assert rc_json == 0
    envelope = json.loads(capsys.readouterr().out)
    payload = envelope["data"] if "data" in envelope and isinstance(envelope["data"], dict) else envelope
    assert payload["status"] == "alert"
    detected = [a for a in payload["log_anomalies"]["anomalies"] if a["kind"] == "route_enumeration_404_burst"]
    assert len(detected) == 1
    assert detected[0]["client_group"] == "198.51.100.77"
    assert detected[0]["count"] >= 30


@pytest.mark.asyncio
async def test_oidc_transient_http_client_disables_env_proxy_and_redirects(monkeypatch: pytest.MonkeyPatch) -> None:
    captured_kwargs: list[dict[str, Any]] = []

    class _FakeAsyncClient:
        def __init__(self, **kwargs: Any) -> None:
            captured_kwargs.append(kwargs)

        async def __aenter__(self) -> _FakeAsyncClient:
            return self

        async def __aexit__(self, *_exc: Any) -> bool:
            return False

        async def get(self, url: str, headers: dict[str, str] | None = None) -> httpx.Response:
            return httpx.Response(200, json={"ok": True})

        async def post(self, url: str, data: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> httpx.Response:
            return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(oidc.httpx, "AsyncClient", _FakeAsyncClient)
    provider = oidc.IdpProviderMeta(id="p1", issuer="https://idp.example", client_id="c1", client_secret=None)
    client = oidc.OidcClient(provider, "")
    await client._get("https://idp.example/.well-known/openid-configuration")
    await client._post("https://idp.example/token", data={"grant_type": "authorization_code"})
    assert len(captured_kwargs) == 2
    for kwargs in captured_kwargs:
        assert kwargs["trust_env"] is False
        assert kwargs["follow_redirects"] is False
        assert isinstance(kwargs["verify"], ssl.SSLContext)


def test_syndication_link_preview_rate_limits_per_account(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, environment="development", fqdn="127.0.0.1:8766")
    _init_migrated_db(settings)
    conn = dbm.connect_existing(settings.db_file)
    try:
        store = accounts_store.AccountStore(conn)
        store.complete_setup(1, username="admin_lp", display_name="Admin LP")
        owner_token = accounts_store.create_account_session(conn, account_id=1, scope="owner")
        conn.commit()
    finally:
        conn.close()

    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    origin = "http://127.0.0.1:8766"
    headers = {"Authorization": f"Bearer {owner_token}", "Host": "127.0.0.1:8766", "Origin": origin}
    with TestClient(app, base_url=origin) as client:
        for _ in range(30):
            resp = client.post("/api/syndication/link-preview", json={"url": "not-a-url"}, headers=headers)
            assert resp.status_code == 400
        limited = client.post("/api/syndication/link-preview", json={"url": "not-a-url"}, headers=headers)
        assert limited.status_code == 429
        assert limited.json()["error"] == "rate_limited"
        assert limited.headers["retry-after"] == "60"
