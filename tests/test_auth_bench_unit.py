"""Fast non-Docker unit tests for tests/auth_bench contracts, stubs, and I/O."""

from __future__ import annotations

import json
import os
import re
import ssl
import stat
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from tests.auth_bench import (
    AuthBenchConfig,
    AuthBenchDriver,
    BackupProbeResult,
    Browser,
    CandidateMetrics,
    ConsentCheckResult,
    EvidenceRecorder,
    LogoutCheckResult,
    OidcLoginResult,
    ResourceServerStub,
    TokenCheckResult,
    TokenExchangeResult,
    free_port,
)
from tests.auth_bench.cimd_fixture import CimdFixtureServer
from tests.auth_bench.common import cleanup_project


def _rsa_keypair_and_jwks(kid: str = "bench-k1") -> tuple[rsa.RSAPrivateKey, dict[str, Any]]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_jwk = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    public_jwk["kid"] = kid
    public_jwk["use"] = "sig"
    public_jwk["alg"] = "RS256"
    return private_key, {"keys": [public_jwk]}


class _JwksServer:
    def __init__(self, jwks: dict[str, Any]) -> None:
        self.port = free_port()
        self.jwks = jwks
        payload = json.dumps(jwks).encode("utf-8")

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return None

            def do_GET(self) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/jwks.json"

    def __enter__(self) -> _JwksServer:
        self._thread.start()
        return self

    def __exit__(self, *args: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


def _sign_token(
    private_key: rsa.RSAPrivateKey,
    *,
    issuer: str,
    audience: str,
    sub: str = "user-alice",
    scope: str = "readonly",
    typ: str | None = "at+jwt",
    kid: str = "bench-k1",
) -> str:
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": issuer,
        "aud": audience,
        "sub": sub,
        "scope": scope,
        "iat": now,
        "exp": now + 300,
    }
    headers: dict[str, Any] = {"kid": kid}
    if typ is not None:
        headers["typ"] = typ
    return jwt.encode(claims, private_key, algorithm="RS256", headers=headers)


def test_resource_server_stub_rfc9728_and_jwt_enforcement() -> None:
    private_key, jwks = _rsa_keypair_and_jwks()
    issuer = "http://127.0.0.1:19999"
    with _JwksServer(jwks) as jwks_srv, ResourceServerStub(issuer=issuer, jwks_uri=jwks_srv.url) as rs, httpx.Client(trust_env=False, timeout=5) as client:
        meta_resp = client.get(rs.metadata_url)
        assert meta_resp.status_code == 200
        meta = meta_resp.json()
        assert meta["resource"] == rs.resource_uri
        assert meta["authorization_servers"] == [issuer]
        assert meta["scopes_supported"] == ["readonly", "write"]

        unauth = client.get(f"{rs.base_url}/mcp")
        assert unauth.status_code == 401
        assert f'resource_metadata="{rs.metadata_url}"' in unauth.headers["www-authenticate"]

        wrong_aud = _sign_token(private_key, issuer=issuer, audience="http://127.0.0.1:1/wrong")
        wrong_aud_resp = client.get(f"{rs.base_url}/mcp", headers={"Authorization": f"Bearer {wrong_aud}"})
        assert wrong_aud_resp.status_code == 401
        assert f'resource_metadata="{rs.metadata_url}"' in wrong_aud_resp.headers["www-authenticate"]

        wrong_typ = _sign_token(private_key, issuer=issuer, audience=rs.resource_uri, typ="JWT")
        wrong_typ_resp = client.get(f"{rs.base_url}/mcp", headers={"Authorization": f"Bearer {wrong_typ}"})
        assert wrong_typ_resp.status_code == 401

        readonly_tok = _sign_token(private_key, issuer=issuer, audience=rs.resource_uri, scope="readonly")
        ok_read = client.get(f"{rs.base_url}/api/readonly", headers={"Authorization": f"Bearer {readonly_tok}"})
        assert ok_read.status_code == 200
        assert ok_read.json()["sub"] == "user-alice"
        assert ok_read.json()["typ"] == "at+jwt"

        insufficient = client.post(f"{rs.base_url}/api/write", headers={"Authorization": f"Bearer {readonly_tok}"})
        assert insufficient.status_code == 403
        assert "insufficient_scope" in insufficient.headers["www-authenticate"]

        write_tok = _sign_token(private_key, issuer=issuer, audience=rs.resource_uri, scope="readonly write")
        ok_write = client.post(f"{rs.base_url}/api/write", headers={"Authorization": f"Bearer {write_tok}"})
        assert ok_write.status_code == 200
        assert "write" in ok_write.json()["scopes"]


def test_cimd_fixture_http_and_tls_serving(tmp_path: Path) -> None:
    with CimdFixtureServer(extra_redirect_uris=("http://127.0.0.1:9999/cb",)) as srv, httpx.Client(trust_env=False, timeout=5) as client:
        claude_resp = client.get(srv.claude_url)
        assert claude_resp.status_code == 200
        claude = claude_resp.json()
        assert claude["client_id"] == srv.claude_url
        assert claude["client_name"] == "Claude"
        assert "http://127.0.0.1:9999/cb" in claude["redirect_uris"]
        assert claude["code_challenge_methods_supported"] == ["S256"]

        chatgpt = client.get(srv.chatgpt_url).json()
        assert chatgpt["client_id"] == srv.chatgpt_url
        assert chatgpt["client_name"] == "ChatGPT"

        unknown = client.get(srv.chatgpt_unknown_grant_url).json()
        assert "urn:example:oauth:grant-type:unknown-flow" in unknown["grant_types"]

        missing = client.get(f"{srv.base_url}/unknown.json")
        assert missing.status_code == 404

    tls_dir = tmp_path / "tls"
    with CimdFixtureServer(use_tls=True, cert_dir=tls_dir) as tls_srv, httpx.Client(trust_env=False, verify=ssl.create_default_context(cafile=str(tls_srv.cert_path)), timeout=5) as tls_client:
        assert tls_srv.cert_path is not None and tls_srv.key_path is not None
        assert stat.S_IMODE(tls_srv.key_path.stat().st_mode) == 0o600
        tls_resp = tls_client.get(tls_srv.claude_url)
        assert tls_resp.status_code == 200
        assert tls_resp.json()["client_id"] == tls_srv.claude_url


def test_config_and_evidence_recorder_scrub_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run_dir = tmp_path / "run"
    evidence_path = tmp_path / "custom-evidence.json"
    monkeypatch.setenv("CB_AUTH_BENCH_EVIDENCE_FILE", str(evidence_path))

    cfg = AuthBenchConfig(run_dir=run_dir)
    compose_env = cfg.write_compose_env()
    assert stat.S_IMODE(run_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(compose_env.stat().st_mode) == 0o600
    env_text = compose_env.read_text(encoding="utf-8")
    assert "CB_AUTH_BENCH_RAUTHY_ENC_KEY=" in env_text
    assert "CB_AUTH_BENCH_BETTER_AUTH_SECRET=" in env_text

    recorder = EvidenceRecorder(config=cfg)
    fake_jwt = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJhbGljZSJ9.c2lnbmF0dXJlMTIzNDU2"
    recorder.record(
        "rauthy",
        "probe",
        {
            "token_endpoint": "http://127.0.0.1:8080/token",
            "access_token": fake_jwt,
            "refresh_token": "rt-secret-value",
            "client_secret": "cs-secret-value",
            "backup_probe": BackupProbeResult(supported=True, backup_ok=True, restore_ok=True, backup_bytes=1024, notes=f"leak {fake_jwt}"),
            "nested": {
                "authorization": f"Bearer {fake_jwt}",
                "admin_password": cfg.rauthy_admin_password,
                "note": f"leaked {cfg.better_auth_secret} and {fake_jwt}",
                "status": 200,
            },
        },
    )
    recorder.record_metrics(CandidateMetrics(candidate="rauthy", idle_rss_mb=42.5, load_rss_mb=60.0, idle_cpu_percent=0.5, load_cpu_percent=5.2, latency_p95_ms=11.4))
    written = recorder.write()
    assert written == evidence_path.resolve()
    assert stat.S_IMODE(written.stat().st_mode) == 0o600

    raw = written.read_text(encoding="utf-8")
    assert fake_jwt not in raw
    assert "rt-secret-value" not in raw
    assert "cs-secret-value" not in raw
    assert cfg.rauthy_admin_password not in raw
    assert cfg.better_auth_secret not in raw

    parsed = json.loads(raw)
    probe = parsed["candidates"]["rauthy"]["probe"]
    assert probe["token_endpoint"] == "http://127.0.0.1:8080/token"
    assert probe["access_token"] == "[REDACTED]"
    assert probe["refresh_token"] == "[REDACTED]"
    assert probe["client_secret"] == "[REDACTED]"
    assert probe["nested"]["authorization"] == "[REDACTED]"
    assert probe["nested"]["admin_password"] == "[REDACTED]"
    assert "[REDACTED]" in probe["nested"]["note"]
    assert "[REDACTED_JWT]" in probe["nested"]["note"]
    assert probe["nested"]["status"] == 200
    assert probe["backup_probe"]["backup_ok"] is True
    assert "[REDACTED_JWT]" in probe["backup_probe"]["notes"]


def test_docker_compose_file_contract() -> None:
    compose_path = Path(__file__).resolve().parent / "auth_bench" / "docker-compose.yml"
    lines = [line for line in compose_path.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#")]
    text = "\n".join(lines)
    assert re.search(r"^\s+rauthy:\s*$", text, re.MULTILINE)
    assert re.search(r"^\s+better-auth:\s*$", text, re.MULTILINE)
    assert 'profiles: ["rauthy"]' in text
    assert 'profiles: ["better-auth"]' in text
    assert "127.0.0.1:${CB_AUTH_BENCH_RAUTHY_PORT" in text
    assert "127.0.0.1:${CB_AUTH_BENCH_BETTER_AUTH_PORT" in text
    assert "postgres" not in text.lower()
    assert "CB_AUTH_BENCH_RUN_DIR" in text


def test_driver_protocol_runtime_check() -> None:
    class _StubDriver:
        name = "stub"
        issuer = "http://127.0.0.1:1234"

        def start(self) -> None: ...
        def stop(self) -> None: ...
        def sample_stats(self, *, under_load: bool = False) -> CandidateMetrics:
            return CandidateMetrics(candidate="stub", idle_rss_mb=1.0, load_rss_mb=2.0, idle_cpu_percent=0.1, load_cpu_percent=0.2, latency_p95_ms=1.0)

        def discovery(self) -> dict[str, Any]:
            return {}

        def login_oidc(self, browser: Browser, **kwargs: Any) -> OidcLoginResult:
            return OidcLoginResult(code=None, state=None, error=None, prompted=False)

        def step_up(self, browser: Browser, **kwargs: Any) -> OidcLoginResult:
            return OidcLoginResult(code=None, state=None, error=None, prompted=True)

        def logout(self, browser: Browser, **kwargs: Any) -> LogoutCheckResult:
            return LogoutCheckResult(status_code=200)

        def cimd_authorize(self, browser: Browser, **kwargs: Any) -> dict[str, Any]:
            return {}

        def exchange_token(self, **kwargs: Any) -> TokenExchangeResult:
            return TokenExchangeResult(supported=False, status_code=400)

        def disable_user(self, username: str) -> None: ...
        def enable_user(self, username: str) -> None: ...
        def delete_user(self, username: str) -> None: ...

        def check_consent_and_revoke(self, browser: Browser, **kwargs: Any) -> ConsentCheckResult:
            return ConsentCheckResult(consent_shown=False, client_named=False, requested_scopes=(), granted_scopes=(), revoked=False)

        def backup_and_restore_probe(self) -> BackupProbeResult:
            return BackupProbeResult(supported=False, backup_ok=False, restore_ok=False)

    assert isinstance(_StubDriver(), AuthBenchDriver)
    assert TokenCheckResult(valid=True, status_code=200).valid is True


def test_real_drivers_conform_to_auth_bench_protocol(tmp_path: Path) -> None:
    from tests.auth_bench.better_auth_driver import BetterAuthDriver
    from tests.auth_bench.rauthy_driver import RauthyDriver

    cfg = AuthBenchConfig(run_dir=tmp_path / "bench-run").resolve_ports()
    recorder = EvidenceRecorder(config=cfg)
    rauthy = RauthyDriver(config=cfg, recorder=recorder)
    better_auth = BetterAuthDriver(config=cfg, recorder=recorder)
    assert isinstance(rauthy, AuthBenchDriver)
    assert isinstance(better_auth, AuthBenchDriver)
    assert rauthy.name == "rauthy"
    assert better_auth.name == "better-auth"


def test_cleanup_project_preserves_evidence_and_removes_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CB_AUTH_BENCH_EVIDENCE_FILE", raising=False)
    run_dir = tmp_path / "auth-bench"
    cfg = AuthBenchConfig(run_dir=run_dir, project="claire-auth-bench-unit-noop").resolve_ports()
    cfg.ensure_run_dir()
    compose_env = cfg.write_compose_env()
    (run_dir / "rauthy" / "config" / "secrets.toml").write_text("secret = 'x'\n", encoding="utf-8")
    (run_dir / "better_auth" / "data" / "better-auth.sqlite").write_text("sqlite", encoding="utf-8")

    recorder = EvidenceRecorder(config=cfg)
    recorder.record("rauthy", "ok", True)
    evidence_path = recorder.write()
    assert evidence_path == (run_dir / "evidence.json").resolve()
    assert compose_env.exists()

    monkeypatch.setattr("tests.auth_bench.common.shutil.which", lambda _name: None)
    cleanup_project(cfg)

    assert evidence_path.exists()
    assert stat.S_IMODE(run_dir.stat().st_mode) == 0o700
    assert not compose_env.exists()
    assert not (run_dir / "rauthy").exists()
    assert not (run_dir / "better_auth").exists()
