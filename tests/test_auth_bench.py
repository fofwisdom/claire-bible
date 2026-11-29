"""Seven-point local Docker benchmark comparing Rauthy and Better Auth for Claire."""

from __future__ import annotations

import importlib
import json
import os
import re
import time
from collections.abc import Generator
from typing import Any

import httpx
import pytest

from tests.auth_bench.cimd_fixture import CimdFixtureServer
from tests.auth_bench.common import (
    AuthBenchConfig,
    AuthBenchDriver,
    EvidenceRecorder,
    ResourceServerStub,
    cleanup_project,
    docker_available,
    forward_gateway_port,
    new_local_browser,
)

pytestmark = pytest.mark.skipif(os.environ.get("CB_AUTH_BENCH_TEST") != "1", reason="set CB_AUTH_BENCH_TEST=1 to run live auth benchmark containers")

_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
CANDIDATES = tuple(item.strip() for item in (os.environ.get("CB_AUTH_BENCH_CANDIDATES") or "rauthy,better-auth").split(",") if item.strip())


def _load_driver(candidate: str, config: AuthBenchConfig, recorder: EvidenceRecorder) -> AuthBenchDriver:
    if candidate == "rauthy":
        mod = importlib.import_module("tests.auth_bench.rauthy_driver")
        cls = getattr(mod, "RauthyDriver", None) or getattr(mod, "create_driver")
        return cls(config=config, recorder=recorder) if hasattr(mod, "RauthyDriver") else cls(config, recorder)
    if candidate == "better-auth":
        mod = importlib.import_module("tests.auth_bench.better_auth_driver")
        cls = getattr(mod, "BetterAuthDriver", None) or getattr(mod, "create_driver")
        return cls(config=config, recorder=recorder) if hasattr(mod, "BetterAuthDriver") else cls(config, recorder)
    raise ValueError(f"Unknown auth benchmark candidate: {candidate}")


@pytest.fixture(scope="module")
def bench_env() -> Generator[tuple[AuthBenchConfig, EvidenceRecorder]]:
    if not docker_available():
        pytest.skip("Docker daemon is not available")
    config = AuthBenchConfig().resolve_ports()
    config.ensure_run_dir()
    recorder = EvidenceRecorder(config=config)
    try:
        yield config, recorder
    finally:
        recorder.write()
        cleanup_project(config)


@pytest.fixture(scope="module", params=CANDIDATES)
def candidate_driver(request: pytest.FixtureRequest, bench_env: tuple[AuthBenchConfig, EvidenceRecorder]) -> Generator[tuple[AuthBenchDriver, AuthBenchConfig, EvidenceRecorder]]:
    config, recorder = bench_env
    candidate = str(request.param)
    driver = _load_driver(candidate, config, recorder)
    driver.start()
    try:
        yield driver, config, recorder
    finally:
        try:
            driver.stop()
        except Exception as exc:
            recorder.record(candidate, "stop_error", f"{type(exc).__name__}: {exc}")
        recorder.write()


def test_01_stats_and_backup_probe(candidate_driver: tuple[AuthBenchDriver, AuthBenchConfig, EvidenceRecorder]) -> None:
    driver, _config, recorder = candidate_driver
    idle_metrics = driver.sample_stats(under_load=False)
    load_metrics = driver.sample_stats(under_load=True)
    probe = driver.backup_and_restore_probe()
    recorder.record_metrics(load_metrics)
    recorder.record(
        driver.name,
        "point_1_weight_and_backup",
        {
            "idle_rss_mb": idle_metrics.idle_rss_mb,
            "idle_cpu_percent": idle_metrics.idle_cpu_percent,
            "load_rss_mb": load_metrics.load_rss_mb,
            "load_cpu_percent": load_metrics.load_cpu_percent,
            "latency_p95_ms": load_metrics.latency_p95_ms,
            "backup_probe": probe,
        },
    )
    assert load_metrics.load_rss_mb > 0.0
    if probe.supported:
        assert probe.backup_ok is True
        assert probe.restore_ok is True


def test_02_mcp_discovery_cimd_and_resource_server(candidate_driver: tuple[AuthBenchDriver, AuthBenchConfig, EvidenceRecorder]) -> None:
    driver, config, recorder = candidate_driver
    disc = driver.discovery()
    assert disc.get("issuer")
    assert disc.get("authorization_endpoint")
    assert disc.get("token_endpoint")
    assert disc.get("jwks_uri")

    with ResourceServerStub(issuer=driver.issuer, jwks_uri=disc["jwks_uri"], port=config.resource_port, require_at_jwt_typ=False) as rs, CimdFixtureServer(port=config.cimd_port, extra_redirect_uris=(f"http://127.0.0.1:{rs.port}/callback",)) as cimd, httpx.Client(trust_env=False, timeout=10) as client:
        meta_resp = client.get(rs.metadata_url)
        assert meta_resp.status_code == 200
        assert meta_resp.json()["authorization_servers"] == [driver.issuer]

        unauth_resp = client.get(f"{rs.base_url}/mcp")
        assert unauth_resp.status_code == 401
        assert f'resource_metadata="{rs.metadata_url}"' in unauth_resp.headers.get("www-authenticate", "")

        gateway_ip = getattr(driver, "host_gateway_ip", None)
        cimd_results: dict[str, Any] = {}

        def _run_cimd_cases() -> None:
            for label, path in (("claude", "/claude.json"), ("chatgpt", "/chatgpt.json"), ("chatgpt_unknown_grant", "/chatgpt-unknown-grant.json")):
                meta_url = cimd.container_url_for(path) if gateway_ip else f"{cimd.base_url}{path}"
                redirect_uri = f"http://127.0.0.1:{rs.port}/callback"
                outcome = driver.cimd_authorize(new_local_browser(), client_metadata_url=meta_url, redirect_uri=redirect_uri, scopes=("openid", "profile", "readonly"), resource=rs.resource_uri)
                entry: dict[str, Any] = {
                    "ok": bool(outcome.get("ok")),
                    "status_code": outcome.get("status_code"),
                    "error": outcome.get("error"),
                    "error_description": outcome.get("error_description"),
                    "notes": outcome.get("notes", ""),
                }
                access_token = outcome.get("access_token")
                if isinstance(access_token, str) and access_token:
                    check = rs.verify_token(access_token, required_scope="readonly")
                    entry["resource_server_status"] = check.status_code
                    entry["resource_server_valid"] = check.valid
                    entry["token_typ"] = check.typ
                    entry["token_aud"] = check.aud
                    entry["token_scopes"] = list(check.scopes)
                cimd_results[label] = entry

        if gateway_ip:
            with forward_gateway_port(gateway_ip, cimd.port):
                _run_cimd_cases()
        else:
            _run_cimd_cases()

        login_res = driver.login_oidc(new_local_browser(), scopes=("openid", "email", "profile", "readonly"), resource=rs.resource_uri)
        rs_login_check: dict[str, Any] = {"has_access_token": bool(login_res.access_token)}
        if login_res.access_token:
            api_resp = client.get(f"{rs.base_url}/api/readonly", headers={"Authorization": f"Bearer {login_res.access_token}"})
            check = rs.verify_token(login_res.access_token, required_scope="readonly")
            rs_login_check.update(
                {
                    "http_status": api_resp.status_code,
                    "valid": check.valid,
                    "typ": check.typ,
                    "aud": check.aud,
                    "iss": check.iss,
                    "scopes": list(check.scopes),
                    "error": check.error,
                }
            )

        recorder.record(
            driver.name,
            "point_2_mcp_and_cimd",
            {
                "discovery_summary": {
                    "issuer": disc.get("issuer"),
                    "client_id_metadata_document_supported": disc.get("client_id_metadata_document_supported"),
                    "authorization_response_iss_parameter_supported": disc.get("authorization_response_iss_parameter_supported"),
                    "code_challenge_methods_supported": disc.get("code_challenge_methods_supported"),
                    "grant_types_supported": disc.get("grant_types_supported"),
                },
                "cimd": cimd_results,
                "oidc_resource_check": rs_login_check,
            },
        )


def test_03_consent_and_grant_revocation(candidate_driver: tuple[AuthBenchDriver, AuthBenchConfig, EvidenceRecorder]) -> None:
    driver, _config, recorder = candidate_driver
    consent = driver.check_consent_and_revoke(new_local_browser(), scopes=("openid", "profile", "readonly"))
    recorder.record(driver.name, "point_3_consent_and_revoke", consent)
    assert isinstance(consent.consent_shown, bool)


def test_03b_rauthy_issue_1738_sso_write_and_user_ui(candidate_driver: tuple[AuthBenchDriver, AuthBenchConfig, EvidenceRecorder]) -> None:
    if candidate_driver[0].name != "rauthy":
        pytest.skip("Rauthy #1738 probe")
    driver, config, recorder = candidate_driver
    probe_fn = getattr(driver, "probe_issue_1738")
    disc = driver.discovery()
    with ResourceServerStub(issuer=driver.issuer, jwks_uri=disc["jwks_uri"], port=config.resource_port, require_at_jwt_typ=False) as rs, CimdFixtureServer(port=config.cimd_port, extra_redirect_uris=(f"http://127.0.0.1:{rs.port}/callback",)) as cimd:
        gateway_ip = getattr(driver, "host_gateway_ip", None)
        meta_url = cimd.container_url_for("/claude.json") if gateway_ip else f"{cimd.base_url}/claude.json"
        if gateway_ip:
            with forward_gateway_port(gateway_ip, cimd.port):
                result = probe_fn(new_local_browser(), cimd_metadata_url=meta_url, resource=rs.resource_uri, resource_server=rs)
        else:
            result = probe_fn(new_local_browser(), cimd_metadata_url=meta_url, resource=rs.resource_uri, resource_server=rs)
    recorder.record("rauthy", "point_3b_issue_1738_probe", result)
    assert "sso_cimd_write" in result
    assert "user_account_ui" in result


def test_04_xd3_disable_delete_cutoff(candidate_driver: tuple[AuthBenchDriver, AuthBenchConfig, EvidenceRecorder]) -> None:
    driver, _config, recorder = candidate_driver
    refresh_fn = getattr(driver, "refresh_token", None)
    login_res = driver.login_oidc(new_local_browser(), scopes=("openid", "email", "profile", "offline_access"))
    primary_user = getattr(driver, "primary_username", "alice")
    secondary_user = getattr(driver, "secondary_username", "bob")

    disable_evidence: dict[str, Any] = {"had_refresh_token": bool(login_res.refresh_token)}
    driver.disable_user(primary_user)
    time.sleep(1.1)
    try:
        if callable(refresh_fn) and login_res.refresh_token:
            disable_evidence["refresh_after_disable"] = refresh_fn(login_res.refresh_token)
        try:
            disabled_login = driver.login_oidc(new_local_browser(), username=primary_user)
            disable_evidence["relogin_while_disabled"] = {"error": disabled_login.error, "got_code": bool(disabled_login.code)}
        except Exception as exc:
            disable_evidence["relogin_while_disabled"] = {"exception": f"{type(exc).__name__}: {exc}"}
    finally:
        driver.enable_user(primary_user)

    delete_evidence: dict[str, Any] = {}
    try:
        bob_login = driver.login_oidc(new_local_browser(), username=secondary_user, scopes=("openid", "email", "profile", "offline_access"))
        delete_evidence["had_refresh_token"] = bool(bob_login.refresh_token)
        driver.delete_user(secondary_user)
        time.sleep(1.1)
        if callable(refresh_fn) and bob_login.refresh_token:
            delete_evidence["refresh_after_delete"] = refresh_fn(bob_login.refresh_token)
    except Exception as exc:
        delete_evidence["error"] = f"{type(exc).__name__}: {exc}"

    recorder.record(driver.name, "point_4_xd3_cutoff", {"disable": disable_evidence, "delete": delete_evidence})


def test_05_d3_delegation_and_m2m(candidate_driver: tuple[AuthBenchDriver, AuthBenchConfig, EvidenceRecorder]) -> None:
    driver, _config, recorder = candidate_driver
    login_res = driver.login_oidc(new_local_browser(), scopes=("openid", "email", "profile"))
    tx_res = driver.exchange_token(subject_token=login_res.access_token, grant_type="urn:ietf:params:oauth:grant-type:token-exchange", scope="readonly")
    m2m_res = driver.exchange_token(grant_type="client_credentials", scope="readonly")
    recorder.record(
        driver.name,
        "point_5_d3_delegation",
        {
            "token_exchange": {
                "supported": tx_res.supported,
                "status_code": tx_res.status_code,
                "error": tx_res.error,
                "act_claim": tx_res.act_claim,
                "claim_keys": sorted(tx_res.claims.keys()),
                "notes": tx_res.notes,
            },
            "client_credentials": {
                "supported": m2m_res.supported,
                "status_code": m2m_res.status_code,
                "error": m2m_res.error,
                "claim_keys": sorted(m2m_res.claims.keys()),
                "notes": m2m_res.notes,
            },
        },
    )


def test_06_oidc_step_up_logout_and_korean_locale(candidate_driver: tuple[AuthBenchDriver, AuthBenchConfig, EvidenceRecorder]) -> None:
    driver, _config, recorder = candidate_driver
    browser = new_local_browser()
    first = driver.login_oidc(browser, ui_locales="ko")
    time.sleep(1.1)
    stepped = driver.step_up(browser, prompt="login", max_age=1, ui_locales="ko")
    logged_out = driver.logout(browser, id_token_hint=stepped.id_token or first.id_token)
    recorder.record(
        driver.name,
        "point_6_step_up_logout_ko",
        {
            "initial_auth_time": first.id_claims.get("auth_time"),
            "initial_sid": first.id_claims.get("sid"),
            "step_up_prompted": stepped.prompted,
            "step_up_auth_time": stepped.id_claims.get("auth_time"),
            "step_up_sid": stepped.id_claims.get("sid"),
            "step_up_error": stepped.error,
            "korean_locale_note": stepped.raw.get("korean_locale_note") or first.raw.get("korean_locale_note", ""),
            "logout": logged_out,
        },
    )
    assert first.error is None


def test_07_write_and_verify_evidence(bench_env: tuple[AuthBenchConfig, EvidenceRecorder]) -> None:
    config, recorder = bench_env
    evidence_path = recorder.write()
    assert evidence_path.exists()
    raw = evidence_path.read_text(encoding="utf-8")
    assert _JWT_RE.search(raw) is None
    for secret_value in config.generated_secrets():
        assert secret_value not in raw
    parsed = json.loads(raw)
    assert parsed["candidates"]
