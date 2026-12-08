"""테마 FQDN 검증, 테마별 GA4, 옛 테마 호스트(설계 §5.3).

P2부터 테마 FQDN은 호스트로 테마를 서빙하지 않고 새로 쓸 수도 없다(O5). 옛 테마 FQDN의 308 리다이렉트(``legacy_hosts``)와 일몰 시계는 v75에서 없앴다. ``knowledge_bases.fqdn``에 남은 옛 호스트도 역할이 없는 호스트처럼 421이다.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.kb_paths import kb_number, kb_url, seed, step_up_request  # noqa: F401
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from claire.api import security
from claire.api.server import create_app
from claire.core.config import Settings
from claire.store import db as dbm
from claire.store.knowledge_base import (
    KnowledgeBaseManager,
    validate_fqdn,
    validate_ga_measurement_id,
)
from tests.auth_helpers import bearer_headers

APP_HOST = "127.0.0.1:8765"
APP_ORIGIN = f"http://{APP_HOST}"


@pytest.fixture(autouse=True)
def _isolate_claire_env(monkeypatch):
    for name in list(os.environ):
        if name.startswith("CLAIRE_"):
            monkeypatch.delenv(name, raising=False)


# ---------------------------------------------------------------------------
# 1. 검증기와 테마 FQDN 쓰기 폐지
# ---------------------------------------------------------------------------

def test_validate_fqdn_cases():
    # Empty or None means unassigned FQDN
    assert validate_fqdn("") == ""
    assert validate_fqdn("   ") == ""
    assert validate_fqdn(None) == ""

    # Valid FQDNs
    assert validate_fqdn("ai.example.com") == "ai.example.com"
    assert validate_fqdn("AI.EXAMPLE.COM") == "ai.example.com"  # case normalization
    assert validate_fqdn("finance-123.internal.corp") == "finance-123.internal.corp"
    assert validate_fqdn("sub.domain.co.kr") == "sub.domain.co.kr"

    # Invalid FQDNs
    for bad in (
        "http://ai.example.com",
        "ai.example.com/",
        "ai.example.com:8080",
        "ai..example.com",
        "-ai.example.com",
        "ai-.example.com",
        "ai_example.com",  # underscore not allowed in DNS hostname
        "localhost",  # single label, missing dot
        "ai.example.com.",  # trailing dot
        "a" * 64 + ".example.com",  # label > 63 chars
        ("a" * 50 + ".") * 6 + "com",  # total > 253 chars
    ):
        with pytest.raises(ValueError):
            validate_fqdn(bad)


def test_validate_ga_measurement_id_cases():
    # Empty or None means unassigned GA ID
    assert validate_ga_measurement_id("") == ""
    assert validate_ga_measurement_id("   ") == ""
    assert validate_ga_measurement_id(None) == ""

    # Valid GA IDs
    assert validate_ga_measurement_id("G-1234567890") == "G-1234567890"
    assert validate_ga_measurement_id("G-ABCDEF1234") == "G-ABCDEF1234"
    assert validate_ga_measurement_id("G-9Z8Y7X6W5V") == "G-9Z8Y7X6W5V"
    assert validate_ga_measurement_id("GTM-ABCDEF1") == "GTM-ABCDEF1"

    # Invalid GA IDs
    for bad in (
        "UA-12345-6",
        "G-",
        "G-123",  # too short
        "g-abcdef1234",  # lowercase
        "G-12345_6789",  # underscore
        "MEASUREMENT_ID",
    ):
        with pytest.raises(ValueError):
            validate_ga_measurement_id(bad)


def test_theme_manager_rejects_new_fqdn_but_keeps_ga(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    settings = Settings(
        _env_file=None,
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PROVIDER="mock",
    )
    tm = KnowledgeBaseManager(base_settings=settings)
    with pytest.raises(ValueError):
        tm.define_kb("AI 테마", fqdn="ai.example.com", knowledge_type="real")
    t = tm.define_kb("AI 테마", ga_measurement_id="G-AI12345678", knowledge_type="real")
    assert t.ga_measurement_id == "G-AI12345678" and tm.has_any_ga_enabled() is True
    with pytest.raises(ValueError):
        tm.update_kb(t.id, fqdn="ai.example.com")
    tm.update_kb(t.id, fqdn="", ga_measurement_id="")
    assert tm.has_any_ga_enabled() is False


# ---------------------------------------------------------------------------
# 2. Host 판정과 CSP
# ---------------------------------------------------------------------------

async def _inner_test_endpoint(request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "host": request.headers.get("host")})


def _make_security_test_settings(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(
        environment="development",
        public_url="http://192.0.2.10:8766",
        cors_allowed_origins="",
        db_file=tmp_path / "claire.db",
        ga_measurement_id="",
    )


def _theme_manager(db_file: Path) -> KnowledgeBaseManager:
    return KnowledgeBaseManager(
        base_settings=Settings(_env_file=None, CLAIRE_DB_PATH=str(db_file))
    )


def _set_legacy_fqdn(db_file: Path, kb_id: int, fqdn: str) -> None:
    """P2 이전 설치처럼 ``knowledge_bases.fqdn``을 직접 쓰고, 번호를 다시 채운다."""
    conn = dbm.connect(db_file)
    try:
        conn.execute("UPDATE knowledge_bases SET fqdn=?, number=NULL WHERE id=?", (fqdn, kb_id))
        conn.commit()
        dbm.init_db(conn)
        conn.commit()
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_theme_origin_and_host_are_not_trusted(tmp_path):
    s = _make_security_test_settings(tmp_path)
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    conn.close()

    inner_app = Starlette(routes=[Route("/health", _inner_test_endpoint)])
    tm = _theme_manager(s.db_file)
    theme = tm.define_kb("AI 테마", knowledge_type="real")
    _set_legacy_fqdn(s.db_file, theme.id, "ai.example.com")
    tm.reload()
    assert tm.has_registered_fqdn("ai.example.com") is True

    app = security.wrap_web_app(inner_app, s, theme_manager=tm)
    client = TestClient(app, base_url="http://192.0.2.10:8766")
    assert client.get("/health").status_code == 200
    # 테마 FQDN은 미등록 호스트다(421).
    for host in ("ai.example.com", "ai.example.com:8766"):
        assert client.get("/health", headers={"Host": host}).status_code == 421
    # CORSPolicyMiddleware의 테마 origin 허용은 없앴다.
    assert client.get("/health", headers={"Origin": "http://ai.example.com"}).status_code == 403


@pytest.mark.asyncio
async def test_dynamic_csp_headers_on_theme_ga(tmp_path):
    s = _make_security_test_settings(tmp_path)
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    conn.close()

    inner_app = Starlette(routes=[Route("/health", _inner_test_endpoint)])
    tm = _theme_manager(s.db_file)
    app = security.wrap_web_app(inner_app, s, theme_manager=tm)
    client = TestClient(app, base_url="http://192.0.2.10:8766")

    csp = client.get("/health").headers.get("content-security-policy", "")
    assert "googletagmanager.com" not in csp
    assert "google-analytics.com" not in csp

    t = tm.define_kb("GA 테마", ga_measurement_id="G-DYNAMICTEST1", knowledge_type="real")
    csp = client.get("/health").headers.get("content-security-policy", "")
    assert "https://*.googletagmanager.com" in csp
    assert "https://*.google-analytics.com" in csp

    tm.update_kb(t.id, ga_measurement_id="")
    csp = client.get("/health").headers.get("content-security-policy", "")
    assert "googletagmanager.com" not in csp
    assert "google-analytics.com" not in csp


# ---------------------------------------------------------------------------
# 3. create_app: 옛 테마 호스트
# ---------------------------------------------------------------------------

@pytest.fixture
def multi_theme_server_env(tmp_path):
    data_dir = tmp_path / "data"
    vault_dir = tmp_path / "vault"
    data_dir.mkdir(parents=True)
    vault_dir.mkdir(parents=True)

    settings = Settings(
        _env_file=None,
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN=APP_ORIGIN,
    )
    app = create_app(settings=settings)
    client = TestClient(app, base_url=settings.public_url)
    return client, settings, app


def _create_theme(client: TestClient, settings: Settings, label: str, **extra) -> tuple[int, str]:
    r = client.post("/kb", json={"knowledge_type": "real", "label": label, "is_public": True, **extra}, headers=bearer_headers(settings, scope="owner"))
    assert r.status_code == 201, r.text
    theme = r.json()["knowledge_base"]
    return theme["id"], theme["number"]


def _theme_number(settings: Settings, kb_id: int) -> int:
    conn = dbm.connect(settings.db_file)
    try:
        return int(conn.execute("SELECT number FROM knowledge_bases WHERE id=?", (kb_id,)).fetchone()[0])
    finally:
        conn.close()


def test_old_theme_fqdn_is_a_misdirected_host(multi_theme_server_env):
    """v75: an old theme FQDN in ``knowledge_bases.fqdn`` gets no redirect and no sunset response; it is a host without a role."""
    client, settings, _ = multi_theme_server_env
    owner_headers = bearer_headers(settings, scope="owner")
    kb_id, _ = _create_theme(client, settings, "AI 전용")
    _set_legacy_fqdn(settings.db_file, kb_id, " AI.Example.com ")

    noisy = {"Cookie": "claire_session=" + "s" * 43, "Origin": "http://ai.example.com"}
    resp = client.get("/documents?q=x", headers={"Host": "ai.example.com", **noisy}, follow_redirects=False)
    assert resp.status_code == 421
    assert "location" not in resp.headers
    assert "set-cookie" not in resp.headers
    assert "access-control-allow-origin" not in resp.headers
    assert client.head("/", headers={"Host": "AI.example.com:8765"}, follow_redirects=False).status_code == 421
    assert client.get("/static/js/app.js", headers={"Host": "ai.example.com"}, follow_redirects=False).status_code == 421
    assert client.post("/kb", json={"knowledge_type": "real", "label": "x"}, headers={"Host": "ai.example.com", **owner_headers}).status_code == 421
    # The app host still serves the knowledge base.
    assert client.get(kb_url(settings, kb_id, "/"), follow_redirects=False).status_code == 200


def test_unregistered_hosts_are_misdirected_for_everyone(multi_theme_server_env):
    client, settings, _ = multi_theme_server_env
    owner_headers = bearer_headers(settings, scope="owner")
    _create_theme(client, settings, "기밀 테마")
    for host in ("ai.example.com", "secret.example.com"):
        for path in ("/", "/documents", "/themes"):
            anon = client.get(path, headers={"Host": host})
            assert anon.status_code == 421, (host, path)
            assert "기밀 테마" not in anon.text
            assert client.get(path, headers={"Host": host, **owner_headers}).status_code == 421


def test_theme_api_rejects_fqdn_and_keeps_ga_lifecycle(multi_theme_server_env):
    """POST·PATCH /themes: FQDN 입력은 폐지됐고(O5) GA4 설정은 그대로다."""
    client, settings, _ = multi_theme_server_env
    owner_headers = bearer_headers(settings, scope="owner")

    for fqdn in ("research.example.com", "http://invalid-fqdn/"):
        assert client.post("/kb", json={"knowledge_type": "real", "label": "FQDN", "fqdn": fqdn}, headers=owner_headers).status_code == 400

    r_bad_ga = client.post(
        "/kb",
        json={"knowledge_type": "real", "label": "잘못된 GA", "ga_measurement_id": "UA-12345"},
        headers=owner_headers,
    )
    assert r_bad_ga.status_code == 400
    assert "유효하지 않은 Google Analytics 측정 ID 형식입니다" in r_bad_ga.json().get("error", "")

    kb_id, _ = _create_theme(client, settings, "신규 연구", ga_measurement_id="G-RESEARCH01")
    r_patch_fqdn = client.patch(
        f"/kb/{kb_number(settings, kb_id)}/", json={"fqdn": "new-research.example.com"}, headers=owner_headers
    )
    assert r_patch_fqdn.status_code == 400

    r_patch = client.patch(
        f"/kb/{kb_number(settings, kb_id)}/", json={"ga_measurement_id": "G-RESEARCH02"}, headers=owner_headers
    )
    assert r_patch.status_code == 200
    assert r_patch.json()["knowledge_base"]["ga_measurement_id"] == "G-RESEARCH02"

    r_clear = client.patch(f"/kb/{kb_number(settings, kb_id)}/", json={"ga_measurement_id": ""}, headers=owner_headers)
    assert r_clear.status_code == 200
    assert not r_clear.json()["knowledge_base"].get("ga_measurement_id")
