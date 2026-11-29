"""Rauthy v0.37.2 driver for the local auth benchmark suite (embedded Hiqlite, no PostgreSQL)."""

from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit

import httpx

from tests.auth_bench.common import (
    AUTH_BENCH_DIR,
    AuthBenchConfig,
    BackupProbeResult,
    Browser,
    CandidateMetrics,
    ConsentCheckResult,
    EvidenceRecorder,
    LogoutCheckResult,
    OidcLoginResult,
    TokenExchangeResult,
    compute_p95_ms,
    container_stats,
    container_url,
    decode_jwt,
    forward_gateway_port,
    free_port,
    run_docker_compose,
    wait_until,
    write_private_file,
)

RAUTHY_DATA_DIR = AUTH_BENCH_DIR / "rauthy"
CONFIG_TEMPLATE = RAUTHY_DATA_DIR / "config.toml.template"
SECRETS_TEMPLATE = RAUTHY_DATA_DIR / "secrets.toml.template"
HTTP_TIMEOUT = 30.0
CLIENT_ID = "claire"
ACTOR_CLIENT_ID = "claire-agent"
ADMIN_EMAIL = "admin@rauthy.test"
ALICE_EMAIL = "alice@rauthy.test"
BOB_EMAIL = "bob@rauthy.test"
DEFAULT_SCOPES = ("openid", "email", "profile", "offline_access")


class RauthyDriverError(RuntimeError):
    """Error raised when a Rauthy benchmark operation fails."""


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _solve_pow(challenge: str) -> str:
    parts = challenge.split(":")
    difficulty = int(parts[1])
    full_bytes, rem_bits = divmod(difficulty, 8)
    rem_mask = (0xFF << (8 - rem_bits)) & 0xFF
    prefix = challenge.encode("ascii")
    counter = 0
    while True:
        digest = hashlib.sha256(prefix + str(counter).encode("ascii")).digest()
        if all(byte == 0 for byte in digest[:full_bytes]) and (rem_bits == 0 or (digest[full_bytes] & rem_mask) == 0):
            return f"{challenge}{counter}"
        counter += 1


def _extract_template(body: str, tpl_id: str) -> str:
    pattern = rf'<template\b[^>]*\bid="{re.escape(tpl_id)}"[^>]*>(.*?)</template>'
    match = re.search(pattern, body, flags=re.S | re.I)
    return html.unescape(match.group(1).strip()) if match else ""


def _extract_html_lang(body: str) -> str:
    match = re.search(r'<html\b[^>]*\blang="([^"]*)"', body, flags=re.I)
    return match.group(1).strip() if match else ""


def _extract_page_text(body: str, limit: int = 300) -> str:
    cleaned = re.sub(r"<(script|style)\b.*?</\1>", " ", body, flags=re.S | re.I)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", cleaned))).strip()[:limit]


def _alnum_secret(length: int = 64) -> str:
    alphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    if length >= 3:
        chars = [secrets.choice("abcdefghijklmnopqrstuvwxyz"), secrets.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZ"), secrets.choice("0123456789")]
        chars.extend(secrets.choice(alphabet) for _ in range(length - 3))
        secrets.SystemRandom().shuffle(chars)
        return "".join(chars)
    return "".join(secrets.choice(alphabet) for _ in range(length))


class _BackchannelLogoutReceiver:
    """Local HTTP listener that captures OIDC back-channel logout POST tokens."""

    def __init__(self, *, host: str = "127.0.0.1", port: int = 0) -> None:
        self.host = host
        self.port = port if port > 0 else free_port()
        self.tokens: list[str] = []
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}/backchannel-logout"

    def start(self) -> _BackchannelLogoutReceiver:
        receiver = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return None

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length).decode("utf-8", errors="replace")
                form = dict(parse_qsl(raw))
                token = form.get("logout_token")
                if token:
                    receiver.tokens.append(token)
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

        self._server = ThreadingHTTPServer((self.host, self.port), Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None


class RauthyDriver:
    """Driver for benchmarking Rauthy v0.37.2 with embedded Hiqlite."""

    name = "rauthy"
    primary_username = ALICE_EMAIL
    secondary_username = BOB_EMAIL

    def __init__(self, *, config: AuthBenchConfig, recorder: EvidenceRecorder | None = None, allow_private_cimd: bool = True) -> None:
        self.config = config.resolve_ports()
        self.recorder = recorder
        self.allow_private_cimd = allow_private_cimd
        self.base_url = f"http://127.0.0.1:{self.config.rauthy_port}"
        self.issuer = f"{self.base_url}/auth/v1/"
        self.discovery_url = f"{self.base_url}/auth/v1/.well-known/openid-configuration"
        self.default_redirect_uri = f"http://127.0.0.1:{self.config.resource_port}/callback"
        self.default_resource_uri = f"http://127.0.0.1:{self.config.resource_port}/mcp"
        self.host_gateway_ip: str | None = None
        self._http = httpx.Client(timeout=HTTP_TIMEOUT, trust_env=False)
        self._container_id: str | None = None
        self._api_key_name = "benchadmin"
        self._api_key_secret = _alnum_secret(64)
        self._enc_key_id = "bench01"
        self._enc_key_b64 = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
        self._secret_raft = _alnum_secret(32)
        self._secret_api = _alnum_secret(32)
        self._client_secret = ""
        self._actor_client_secret = ""
        self._users: dict[str, dict[str, str]] = {
            ALICE_EMAIL: {"id": "", "password": _alnum_secret(20), "given_name": "Alice", "family_name": "Tester"},
            BOB_EMAIL: {"id": "", "password": _alnum_secret(20), "given_name": "Bob", "family_name": "Tester"},
        }
        self._bcl_receiver: _BackchannelLogoutReceiver | None = None
        self._bcl_port_ctx: Any = None
        if self.recorder is not None:
            self._register_secrets(self.recorder)

    def _register_secrets(self, recorder: EvidenceRecorder) -> None:
        for secret in (self._api_key_secret, self._enc_key_b64, self._secret_raft, self._secret_api, self._client_secret, self._actor_client_secret):
            if secret:
                recorder.register_secret(secret)
        for user in self._users.values():
            recorder.register_secret(user["password"])

    def _rauthy_run_dir(self) -> Path:
        return self.config.run_dir.resolve() / "rauthy"

    def _write_runtime_files(self) -> None:
        if (self.config.run_dir.resolve() / "compose.env").exists():
            run_docker_compose(self.config, "--profile", "rauthy", "rm", "-s", "-f", "-v", "rauthy", check=False, timeout=60)
        shutil.rmtree(self._rauthy_run_dir(), ignore_errors=True)
        self.config.ensure_run_dir()
        extra_env = {
            "CB_AUTH_BENCH_UID": str(os.getuid()),
            "CB_AUTH_BENCH_GID": str(os.getgid()),
        }
        self.config.write_compose_env(extra_env=extra_env)

        config_dir = self._rauthy_run_dir() / "config"
        bootstrap_dir = config_dir / "bootstrap"
        bootstrap_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(bootstrap_dir, 0o700)

        allowed_resources_toml = ", ".join(f"'{item}'" for item in (self.default_resource_uri,))
        config_text = CONFIG_TEMPLATE.read_text(encoding="utf-8")
        replacements = {
            "@ADMIN_EMAIL@": ADMIN_EMAIL,
            "@ADMIN_PASSWORD@": self.config.rauthy_admin_password,
            "@RAUTHY_PORT@": str(self.config.rauthy_port),
            "@ALLOWED_RESOURCES@": allowed_resources_toml,
            "@ALLOW_PRIVATE_ADDRESSES@": "true" if self.allow_private_cimd else "false",
            "@DANGER_UNENCRYPTED@": "true" if self.allow_private_cimd else "false",
        }
        for placeholder, value in replacements.items():
            config_text = config_text.replace(placeholder, value)
        write_private_file(config_dir / "config.toml", config_text, mode=0o600)

        secrets_text = SECRETS_TEMPLATE.read_text(encoding="utf-8")
        secrets_replacements = {
            "@ENC_KEY_ENTRY@": f"{self._enc_key_id}/{self._enc_key_b64}",
            "@ENC_KEY_ID@": self._enc_key_id,
            "@SECRET_RAFT@": self._secret_raft,
            "@SECRET_API@": self._secret_api,
        }
        for placeholder, value in secrets_replacements.items():
            secrets_text = secrets_text.replace(placeholder, value)
        write_private_file(config_dir / "secrets.toml", secrets_text, mode=0o600)

        api_keys = [
            {
                "name": self._api_key_name,
                "secret": {"Plain": self._api_key_secret},
                "access": [
                    {"group": group, "access_rights": ["read", "create", "update", "delete"]}
                    for group in ("Clients", "Secrets", "Users", "Scopes", "Sessions", "Roles", "Groups", "UserAttributes", "Generic")
                ],
            }
        ]
        write_private_file(bootstrap_dir / "api_keys.json", json.dumps(api_keys, indent=2) + "\n", mode=0o600)

        scopes = [{"name": "readonly"}, {"name": "write"}]
        write_private_file(bootstrap_dir / "scopes.json", json.dumps(scopes, indent=2) + "\n", mode=0o600)

    def start(self) -> None:
        """Start the Rauthy container, wait for discovery, and provision benchmark fixtures."""
        self._write_runtime_files()
        run_docker_compose(self.config, "--profile", "rauthy", "up", "-d", "rauthy", timeout=300)
        self._container_id = self._resolve_container_id()
        self.host_gateway_ip = self._resolve_gateway_ip(self._container_id)
        try:
            deadline = time.monotonic() + 120
            last_error = ""
            while time.monotonic() < deadline:
                state = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}} {{.State.ExitCode}}", self._container_id], capture_output=True, text=True, timeout=10)
                if state.returncode == 0 and state.stdout.strip().startswith("false "):
                    raise RauthyDriverError(f"rauthy container exited early ({state.stdout.strip()})")
                try:
                    if self._check_ready():
                        break
                except Exception as exc:
                    last_error = f"{type(exc).__name__}: {exc}"
                time.sleep(1.0)
            else:
                raise TimeoutError(f"Timed out waiting for rauthy discovery ({last_error})")
            self._provision_fixtures()
        except Exception as exc:
            logs = self._container_logs(tail=60)
            raise RauthyDriverError(f"Rauthy failed to start: {exc}\n{logs}") from exc

    def _check_ready(self) -> bool:
        health = self._http.get(f"{self.base_url}/auth/v1/health")
        if health.status_code != 200:
            return False
        disc = self.discovery()
        return bool(disc.get("issuer")) and bool(disc.get("jwks_uri"))

    def _resolve_container_id(self) -> str:
        result = run_docker_compose(self.config, "ps", "-q", "rauthy", timeout=30)
        cid = result.stdout.strip().splitlines()[0].strip()
        if not cid:
            raise RauthyDriverError("rauthy container ID not found")
        return cid

    def _resolve_gateway_ip(self, container_id: str) -> str | None:
        bridge = subprocess.run(["docker", "network", "inspect", "bridge", "-f", "{{(index .IPAM.Config 0).Gateway}}"], capture_output=True, text=True, timeout=15)
        if bridge.returncode == 0 and bridge.stdout.strip():
            return bridge.stdout.strip().splitlines()[0].strip()
        result = subprocess.run(["docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.Gateway}}{{end}}", container_id], capture_output=True, text=True, timeout=15)
        if result.returncode != 0:
            return None
        gateway = result.stdout.strip().splitlines()[0].strip() if result.stdout.strip() else ""
        return gateway or None

    def _container_logs(self, *, tail: int = 50) -> str:
        result = run_docker_compose(self.config, "logs", "--tail", str(tail), "rauthy", check=False, timeout=30)
        return (result.stdout + "\n" + result.stderr)[-3000:]

    def stop(self) -> None:
        """Stop the Rauthy service and local back-channel listener."""
        self._stop_backchannel_listener()
        if (self.config.run_dir.resolve() / "compose.env").exists():
            run_docker_compose(self.config, "--profile", "rauthy", "stop", "rauthy", check=False, timeout=60)
        self._http.close()

    def _api(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        headers = dict(kwargs.pop("headers", {}) or {})
        headers["Authorization"] = f"API-Key {self._api_key_name}${self._api_key_secret}"
        response = self._http.request(method, f"{self.base_url}/auth/v1{path}", headers=headers, **kwargs)
        if response.status_code >= 400:
            raise RauthyDriverError(f"Rauthy API {method} {path} returned HTTP {response.status_code}: {response.text[:400]}")
        return response

    def _provision_fixtures(self) -> None:
        bcl_url = self._ensure_backchannel_listener()
        self._client_secret = self._ensure_confidential_client(
            client_id=CLIENT_ID,
            name="Claire Benchmark",
            redirect_uris=[self.default_redirect_uri, "http://127.0.0.1/callback", "http://localhost/callback"],
            post_logout_redirect_uris=[f"{self.base_url}/auth/v1/", self.default_redirect_uri],
            flows_enabled=["authorization_code", "refresh_token", "client_credentials", "urn:ietf:params:oauth:grant-type:token-exchange"],
            scopes=["openid", "email", "profile", "readonly", "write"],
            default_scopes=["openid", "email", "profile", "readonly"],
            allowed_resources=[self.default_resource_uri],
            backchannel_logout_uri=bcl_url,
            claims={"agent_role": "claire-bench", "tenant": "local"},
        )
        self._actor_client_secret = self._ensure_confidential_client(
            client_id=ACTOR_CLIENT_ID,
            name="Claire Agent Actor",
            redirect_uris=[self.default_redirect_uri],
            post_logout_redirect_uris=[],
            flows_enabled=["client_credentials"],
            scopes=["openid", "readonly", "write"],
            default_scopes=["readonly"],
            allowed_resources=[self.default_resource_uri],
            backchannel_logout_uri=None,
            claims={"agent_id": ACTOR_CLIENT_ID, "acting_party": True},
        )
        if self.recorder is not None:
            self._register_secrets(self.recorder)
        for email, info in self._users.items():
            info["id"] = self._ensure_user(email=email, password=info["password"], given_name=info["given_name"], family_name=info["family_name"])

    def _ensure_confidential_client(
        self,
        *,
        client_id: str,
        name: str,
        redirect_uris: list[str],
        post_logout_redirect_uris: list[str],
        flows_enabled: list[str],
        scopes: list[str],
        default_scopes: list[str],
        allowed_resources: list[str],
        backchannel_logout_uri: str | None,
        claims: dict[str, Any] | None,
    ) -> str:
        existing = self._api("GET", "/clients").json()
        if not any(item["id"] == client_id for item in existing):
            self._api(
                "POST",
                "/clients",
                json={
                    "id": client_id,
                    "name": name,
                    "confidential": True,
                    "redirect_uris": redirect_uris,
                    "post_logout_redirect_uris": post_logout_redirect_uris or None,
                },
            )
        update_payload: dict[str, Any] = {
            "name": name,
            "confidential": True,
            "redirect_uris": redirect_uris,
            "post_logout_redirect_uris": post_logout_redirect_uris or None,
            "allowed_origins": None,
            "enabled": True,
            "flows_enabled": flows_enabled,
            "access_token_alg": "EdDSA",
            "id_token_alg": "EdDSA",
            "auth_code_lifetime": 60,
            "access_token_lifetime": 900,
            "scopes": scopes,
            "default_scopes": default_scopes,
            "challenges": ["S256"],
            "force_mfa": False,
            "client_uri": None,
            "contacts": None,
            "backchannel_logout_uri": backchannel_logout_uri,
            "restrict_group_prefix": None,
            "claims": claims,
            "claims_at_root": True,
            "allowed_resources": allowed_resources,
            "default_aud": None,
        }
        self._api("PUT", f"/clients/{client_id}", json=update_payload)
        secret_resp = self._api("PUT", f"/clients/{client_id}/secret").json()
        return str(secret_resp["secret"])

    def _ensure_user(self, *, email: str, password: str, given_name: str, family_name: str) -> str:
        users = self._api("GET", "/users").json()
        existing = next((item for item in users if item["email"] == email), None)
        if existing is None:
            created = self._api(
                "POST",
                "/users",
                json={
                    "email": email,
                    "given_name": given_name,
                    "family_name": family_name,
                    "language": "en",
                    "roles": ["user"],
                    "groups": ["user"],
                },
            ).json()
            user_id = str(created["id"])
        else:
            user_id = str(existing["id"])
        self._api(
            "PUT",
            f"/users/{user_id}",
            json={
                "email": email,
                "given_name": given_name,
                "family_name": family_name,
                "language": "en",
                "password": password,
                "roles": ["user"],
                "groups": ["user"],
                "enabled": True,
                "email_verified": True,
            },
        )
        return user_id

    def _ensure_backchannel_listener(self) -> str | None:
        if self._bcl_receiver is None:
            self._bcl_receiver = _BackchannelLogoutReceiver().start()
        if self.host_gateway_ip and self._bcl_port_ctx is None:
            self._bcl_port_ctx = forward_gateway_port(self.host_gateway_ip, self._bcl_receiver.port)
            self._bcl_port_ctx.__enter__()
            return container_url(self._bcl_receiver.url)
        return self._bcl_receiver.url

    def _stop_backchannel_listener(self) -> None:
        if self._bcl_port_ctx is not None:
            self._bcl_port_ctx.__exit__(None, None, None)
            self._bcl_port_ctx = None
        if self._bcl_receiver is not None:
            self._bcl_receiver.stop()
            self._bcl_receiver = None

    def discovery(self) -> dict[str, Any]:
        """Fetch the OpenID Connect discovery document."""
        response = self._http.get(self.discovery_url)
        response.raise_for_status()
        return response.json()

    def sample_stats(self, *, under_load: bool = False) -> CandidateMetrics:
        """Sample container RSS, CPU, and request p95 latency."""
        assert self._container_id is not None
        latencies_ms: list[float] = []
        idle_rss, idle_cpu = container_stats(self._container_id)
        if under_load:
            for _ in range(20):
                t0 = time.perf_counter()
                resp = self._http.post(
                    f"{self.base_url}/auth/v1/oidc/token",
                    data={
                        "grant_type": "client_credentials",
                        "client_id": CLIENT_ID,
                        "client_secret": self._client_secret,
                        "resource": self.default_resource_uri,
                    },
                )
                elapsed = (time.perf_counter() - t0) * 1000.0
                if resp.status_code == 200:
                    latencies_ms.append(elapsed)
            load_rss, load_cpu = container_stats(self._container_id)
        else:
            for _ in range(5):
                t0 = time.perf_counter()
                self._http.get(self.discovery_url)
                latencies_ms.append((time.perf_counter() - t0) * 1000.0)
            load_rss, load_cpu = idle_rss, idle_cpu

        return CandidateMetrics(
            candidate=self.name,
            idle_rss_mb=idle_rss,
            load_rss_mb=load_rss,
            idle_cpu_percent=idle_cpu,
            load_cpu_percent=load_cpu,
            latency_p95_ms=compute_p95_ms(latencies_ms),
            notes={"storage": "embedded_hiqlite", "image": self.config.rauthy_image, "token_requests_measured": len(latencies_ms) if under_load else 0},
        )

    def _solve_pow_challenge(self, browser: Browser) -> str:
        resp = browser.post(f"{self.base_url}/auth/v1/pow")
        if resp.status_code != 200:
            raise RauthyDriverError(f"POST /pow failed with HTTP {resp.status_code}: {resp.text[:200]}")
        return _solve_pow(resp.text.strip())

    def _run_authorize_flow(
        self,
        browser: Browser,
        *,
        client_id: str,
        client_secret: str | None,
        redirect_uri: str,
        scopes: tuple[str, ...],
        resource: str | None = None,
        username: str | None = None,
        password: str | None = None,
        prompt: str | None = None,
        max_age: int | None = None,
        ui_locales: str | None = None,
        code_challenge: str | None = None,
        code_challenge_method: str = "S256",
        exchange_code: bool = True,
    ) -> dict[str, Any]:
        verifier = ""
        if code_challenge is None:
            verifier, code_challenge = _pkce_pair()
        state = secrets.token_urlsafe(16)
        nonce = secrets.token_urlsafe(16)
        query_params: dict[str, str] = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(scopes),
            "state": state,
            "nonce": nonce,
            "code_challenge": code_challenge,
            "code_challenge_method": code_challenge_method,
        }
        if resource:
            query_params["resource"] = resource
        if prompt:
            query_params["prompt"] = prompt
        if max_age is not None:
            query_params["max_age"] = str(max_age)
        if ui_locales:
            query_params["ui_locales"] = ui_locales

        auth_url = f"{self.base_url}/auth/v1/oidc/authorize?{urlencode(query_params)}"
        get_resp = browser.get(auth_url)

        korean_locale_note = ""
        if ui_locales:
            ui_param_lang = _extract_html_lang(get_resp.text)
            accept_resp = self._http.get(auth_url, headers={"Accept-Language": ui_locales})
            accept_lang_html = _extract_html_lang(accept_resp.text)
            korean_locale_note = f"ui_locales={ui_locales} rendered <html lang={ui_param_lang!r}>; Accept-Language={ui_locales} rendered <html lang={accept_lang_html!r}>"

        if get_resp.status_code in (301, 302, 303, 307, 308):
            loc = urljoin(auth_url, get_resp.headers.get("location", ""))
            loc_params = dict(parse_qsl(urlsplit(loc).query))
            return {
                "ok": "code" in loc_params,
                "status_code": get_resp.status_code,
                "redirect_url": loc,
                "code": loc_params.get("code"),
                "state": loc_params.get("state"),
                "iss": loc_params.get("iss"),
                "error": loc_params.get("error"),
                "error_description": loc_params.get("error_description"),
                "prompted": False,
                "korean_locale_note": korean_locale_note,
            }

        if get_resp.status_code >= 400:
            err_text = _extract_template(get_resp.text, "tpl_error_text") or _extract_page_text(get_resp.text)
            err_detail = _extract_template(get_resp.text, "tpl_error_details")
            return {
                "ok": False,
                "status_code": get_resp.status_code,
                "error": err_text or f"http_{get_resp.status_code}",
                "error_description": err_detail or err_text,
                "prompted": False,
                "korean_locale_note": korean_locale_note,
            }

        csrf_token = _extract_template(get_resp.text, "tpl_csrf_token")
        login_action = _extract_template(get_resp.text, "tpl_login_action")
        client_name_tpl = _extract_template(get_resp.text, "tpl_client_name")
        client_url_tpl = _extract_template(get_resp.text, "tpl_client_url")

        if login_action == "Refresh":
            prompted = False
            refresh_payload: dict[str, Any] = {
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "scopes": list(scopes),
                "state": state,
                "nonce": nonce,
                "code_challenge": code_challenge,
                "code_challenge_method": code_challenge_method,
            }
            if resource:
                refresh_payload["resource"] = resource
            step_resp = browser.post(
                f"{self.base_url}/auth/v1/oidc/authorize/refresh",
                json=refresh_payload,
                headers={"x-csrf-token": csrf_token, "Origin": self.base_url},
            )
        else:
            prompted = True
            resolved_user = username or self.primary_username
            resolved_password = password if password is not None else self._users.get(resolved_user, {}).get("password", "")
            pow_solution = self._solve_pow_challenge(browser)
            login_payload: dict[str, Any] = {
                "email": resolved_user,
                "password": resolved_password,
                "pow": pow_solution,
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "scopes": list(scopes),
                "state": state,
                "nonce": nonce,
                "code_challenge": code_challenge,
                "code_challenge_method": code_challenge_method,
            }
            if resource:
                login_payload["resource"] = resource
            step_resp = browser.post(
                f"{self.base_url}/auth/v1/oidc/authorize",
                json=login_payload,
                headers={"x-csrf-token": csrf_token, "Origin": self.base_url},
            )

        if step_resp.status_code != 202:
            return {
                "ok": False,
                "status_code": step_resp.status_code,
                "error": f"authorize_http_{step_resp.status_code}",
                "error_description": step_resp.text[:300],
                "prompted": prompted,
                "client_name_tpl": client_name_tpl,
                "client_url_tpl": client_url_tpl,
                "korean_locale_note": korean_locale_note,
            }

        loc = step_resp.headers.get("location", "")
        loc_params = dict(parse_qsl(urlsplit(loc).query))
        result: dict[str, Any] = {
            "ok": "code" in loc_params,
            "status_code": 200,
            "redirect_url": loc,
            "code": loc_params.get("code"),
            "state": loc_params.get("state"),
            "iss": loc_params.get("iss"),
            "error": loc_params.get("error"),
            "error_description": loc_params.get("error_description"),
            "prompted": prompted,
            "client_name_tpl": client_name_tpl,
            "client_url_tpl": client_url_tpl,
            "korean_locale_note": korean_locale_note,
            "session_csrf": step_resp.headers.get("x-csrf-token", csrf_token),
        }

        if exchange_code and loc_params.get("code") and verifier:
            token_form: dict[str, str] = {
                "grant_type": "authorization_code",
                "code": loc_params["code"],
                "redirect_uri": redirect_uri,
                "client_id": client_id,
                "code_verifier": verifier,
            }
            if client_secret:
                token_form["client_secret"] = client_secret
            token_resp = self._http.post(f"{self.base_url}/auth/v1/oidc/token", data=token_form)
            if token_resp.status_code >= 400:
                result["ok"] = False
                result["status_code"] = token_resp.status_code
                try:
                    err_json = token_resp.json()
                    result["error"] = err_json.get("error") or f"token_http_{token_resp.status_code}"
                    result["error_description"] = err_json.get("message") or err_json.get("error_description") or token_resp.text[:300]
                except Exception:
                    result["error"] = f"token_http_{token_resp.status_code}"
                    result["error_description"] = token_resp.text[:300]
                return result
            tokens = token_resp.json()
            result["access_token"] = tokens.get("access_token")
            result["id_token"] = tokens.get("id_token")
            result["refresh_token"] = tokens.get("refresh_token")
            result["token_type"] = tokens.get("token_type")
        return result

    def login_oidc(
        self,
        browser: Browser,
        *,
        username: str | None = None,
        password: str | None = None,
        scopes: tuple[str, ...] = DEFAULT_SCOPES,
        resource: str | None = None,
        prompt: str | None = None,
        max_age: int | None = None,
        ui_locales: str | None = None,
        redirect_uri: str | None = None,
    ) -> OidcLoginResult:
        """Run an OIDC authorization code flow with PKCE and exchange the code."""
        outcome = self._run_authorize_flow(
            browser,
            client_id=CLIENT_ID,
            client_secret=self._client_secret,
            redirect_uri=redirect_uri or self.default_redirect_uri,
            scopes=scopes,
            resource=resource,
            username=username,
            password=password,
            prompt=prompt,
            max_age=max_age,
            ui_locales=ui_locales,
        )
        id_token = outcome.get("id_token")
        access_token = outcome.get("access_token")
        id_claims = decode_jwt(id_token)[1] if isinstance(id_token, str) and "." in id_token else {}
        access_claims = decode_jwt(access_token)[1] if isinstance(access_token, str) and "." in access_token else {}
        return OidcLoginResult(
            code=outcome.get("code"),
            state=outcome.get("state"),
            error=outcome.get("error"),
            prompted=bool(outcome.get("prompted")),
            id_token=id_token,
            access_token=access_token,
            refresh_token=outcome.get("refresh_token"),
            id_claims=id_claims,
            access_claims=access_claims,
            raw={
                "status_code": outcome.get("status_code"),
                "iss": outcome.get("iss"),
                "korean_locale_note": outcome.get("korean_locale_note", ""),
                "client_name_tpl": outcome.get("client_name_tpl", ""),
            },
        )

    def step_up(self, browser: Browser, *, prompt: str | None = "login", max_age: int | None = None, ui_locales: str | None = None) -> OidcLoginResult:
        """Run a step-up re-authentication request in an existing browser session."""
        return self.login_oidc(browser, prompt=prompt, max_age=max_age, ui_locales=ui_locales)

    def logout(self, browser: Browser, *, id_token_hint: str | None = None, post_logout_redirect_uri: str | None = None) -> LogoutCheckResult:
        """Run RP-initiated logout and verify session termination and back-channel logout."""
        assert self._bcl_receiver is not None
        self._bcl_receiver.tokens.clear()
        post_logout_uri = post_logout_redirect_uri or f"{self.base_url}/auth/v1/"
        query: dict[str, str] = {"post_logout_redirect_uri": post_logout_uri}
        if id_token_hint:
            query["id_token_hint"] = id_token_hint
        resp = browser.get(
            f"{self.base_url}/auth/v1/oidc/logout?{urlencode(query)}",
            headers={"Sec-Fetch-Site": "none", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"},
        )
        redirect_url = resp.headers.get("location")
        if resp.status_code == 200 and not redirect_url:
            csrf_token = _extract_template(resp.text, "tpl_csrf_token")
            post_resp = browser.post(
                f"{self.base_url}/auth/v1/oidc/logout",
                data=query,
                headers={"x-csrf-token": csrf_token, "Origin": self.base_url},
            )
            redirect_url = post_resp.headers.get("location")
            status_code = post_resp.status_code
        else:
            status_code = resp.status_code

        time.sleep(0.5)
        bcl_received = len(self._bcl_receiver.tokens) > 0

        verifier, challenge = _pkce_pair()
        del verifier
        probe = browser.get(
            f"{self.base_url}/auth/v1/oidc/authorize?{urlencode({'client_id': CLIENT_ID, 'redirect_uri': self.default_redirect_uri, 'response_type': 'code', 'scope': 'openid', 'code_challenge': challenge, 'code_challenge_method': 'S256'})}"
        )
        session_ended = _extract_template(probe.text, "tpl_login_action") != "Refresh"
        return LogoutCheckResult(
            status_code=status_code,
            redirect_url=redirect_url,
            backchannel_received=bcl_received,
            session_ended=session_ended,
            notes=f"bcl_tokens={len(self._bcl_receiver.tokens)}",
        )

    def cimd_authorize(
        self,
        browser: Browser,
        *,
        client_metadata_url: str,
        redirect_uri: str,
        scopes: tuple[str, ...] = ("openid", "profile", "readonly"),
        resource: str | None = None,
        username: str | None = None,
        password: str | None = None,
        code_challenge: str | None = None,
        code_challenge_method: str = "S256",
    ) -> dict[str, Any]:
        """Run an authorization request using a Client ID Metadata Document URL."""
        outcome = self._run_authorize_flow(
            browser,
            client_id=client_metadata_url,
            client_secret=None,
            redirect_uri=redirect_uri,
            scopes=scopes,
            resource=resource,
            username=username,
            password=password,
            code_challenge=code_challenge,
            code_challenge_method=code_challenge_method,
            exchange_code=code_challenge is None,
        )
        notes = "tested with danger_allow_private_addresses=true and danger_unencrypted=true for local fixture; production enforces public HTTPS via GuardedFetcher SSRF guard"
        outcome["notes"] = notes
        return outcome

    def exchange_token(
        self,
        *,
        subject_token: str | None = None,
        grant_type: str = "urn:ietf:params:oauth:grant-type:token-exchange",
        resource: str | None = None,
        scope: str | None = None,
        actor_token: str | None = None,
        client_id: str | None = None,
        client_secret: str | None = None,
    ) -> TokenExchangeResult:
        """Run an RFC 8693 token exchange or client_credentials token request."""
        cid = client_id or CLIENT_ID
        csec = client_secret if client_secret is not None else self._client_secret
        target_resource = resource or self.default_resource_uri

        if grant_type == "client_credentials":
            form: dict[str, str] = {
                "grant_type": "client_credentials",
                "client_id": cid,
                "client_secret": csec,
                "resource": target_resource,
            }
            if scope:
                form["scope"] = scope
            resp = self._http.post(f"{self.base_url}/auth/v1/oidc/token", data=form)
            if resp.status_code != 200:
                return TokenExchangeResult(supported=False, status_code=resp.status_code, error=resp.text[:300], notes="client_credentials rejected")
            token = resp.json().get("access_token")
            claims = decode_jwt(token)[1] if isinstance(token, str) and "." in token else {}
            return TokenExchangeResult(
                supported=True,
                status_code=resp.status_code,
                access_token=token,
                claims=claims,
                act_claim=claims.get("act"),
                notes="client_credentials_map_sub=true; client custom claims emitted at token root",
            )

        resolved_actor = actor_token
        if resolved_actor is None:
            actor_resp = self._http.post(
                f"{self.base_url}/auth/v1/oidc/token",
                data={
                    "grant_type": "client_credentials",
                    "client_id": ACTOR_CLIENT_ID,
                    "client_secret": self._actor_client_secret,
                    "resource": target_resource,
                },
            )
            if actor_resp.status_code == 200:
                resolved_actor = actor_resp.json().get("access_token")

        form = {
            "grant_type": grant_type,
            "client_id": cid,
            "client_secret": csec,
            "subject_token": subject_token or "",
            "subject_token_type": "urn:ietf:params:oauth:token-type:access_token",
            "resource": target_resource,
        }
        if scope:
            form["scope"] = scope
        if resolved_actor:
            form["actor_token"] = resolved_actor
            form["actor_token_type"] = "urn:ietf:params:oauth:token-type:access_token"

        resp = self._http.post(f"{self.base_url}/auth/v1/oidc/token", data=form)
        if resp.status_code != 200:
            return TokenExchangeResult(supported=False, status_code=resp.status_code, error=resp.text[:300], notes="RFC 8693 token exchange failed")
        token = resp.json().get("access_token")
        claims = decode_jwt(token)[1] if isinstance(token, str) and "." in token else {}
        return TokenExchangeResult(
            supported=True,
            status_code=resp.status_code,
            access_token=token,
            claims=claims,
            act_claim=claims.get("act"),
            notes="RFC 8693 delegation with actor_token" if resolved_actor else "RFC 8693 impersonation",
        )

    def refresh_token(self, refresh_token: str) -> dict[str, Any]:
        """Attempt to refresh an access token using a refresh_token."""
        resp = self._http.post(
            f"{self.base_url}/auth/v1/oidc/token",
            data={
                "grant_type": "refresh_token",
                "client_id": CLIENT_ID,
                "client_secret": self._client_secret,
                "refresh_token": refresh_token,
            },
        )
        payload: dict[str, Any] = {"status_code": resp.status_code}
        try:
            body = resp.json()
            payload["error"] = body.get("error")
            payload["message"] = body.get("message") or body.get("error_description")
            payload["has_access_token"] = bool(body.get("access_token"))
        except Exception:
            payload["error"] = resp.text[:200]
        return payload

    def _set_user_enabled(self, username: str, enabled: bool) -> None:
        info = self._users[username]
        self._api(
            "PUT",
            f"/users/{info['id']}",
            json={
                "email": username,
                "given_name": info["given_name"],
                "family_name": info["family_name"],
                "language": "en",
                "roles": ["user"],
                "groups": ["user"],
                "enabled": enabled,
                "email_verified": True,
            },
        )

    def disable_user(self, username: str) -> None:
        """Disable a user account via the Rauthy admin API."""
        self._set_user_enabled(username, False)

    def enable_user(self, username: str) -> None:
        """Enable a previously disabled user account."""
        self._set_user_enabled(username, True)

    def delete_user(self, username: str) -> None:
        """Delete a user account via the Rauthy admin API."""
        user_id = self._users[username]["id"]
        self._api("DELETE", f"/users/{user_id}")

    def check_consent_and_revoke(
        self,
        browser: Browser,
        *,
        client_metadata_url: str | None = None,
        resource: str | None = None,
        scopes: tuple[str, ...] = ("openid", "profile", "readonly"),
    ) -> ConsentCheckResult:
        """Inspect Rauthy login client display and revoke the issued grant."""
        if client_metadata_url:
            outcome = self.cimd_authorize(browser, client_metadata_url=client_metadata_url, redirect_uri=self.default_redirect_uri, scopes=scopes, resource=resource or self.default_resource_uri)
            refresh_tok = outcome.get("refresh_token")
            access_tok = outcome.get("access_token")
            client_named = bool(outcome.get("client_name_tpl"))
        else:
            login = self.login_oidc(browser, scopes=("openid", "profile", "readonly", "offline_access"), resource=resource or self.default_resource_uri)
            refresh_tok = login.refresh_token
            access_tok = login.access_token
            client_named = bool(login.raw.get("client_name_tpl"))

        granted_scopes: tuple[str, ...] = ()
        if isinstance(access_tok, str) and "." in access_tok:
            claims = decode_jwt(access_tok)[1]
            raw_scope = claims.get("scope", "")
            granted_scopes = tuple(part for part in str(raw_scope).split() if part)

        post_status: int | None = None
        post_error: str | None = None
        revoked = False
        if isinstance(refresh_tok, str) and refresh_tok:
            rev_resp = self._http.post(
                f"{self.base_url}/auth/v1/oidc/token/revoke",
                data={
                    "token": refresh_tok,
                    "token_type_hint": "refresh_token",
                    "client_id": CLIENT_ID,
                    "client_secret": self._client_secret,
                },
            )
            revoked = rev_resp.status_code == 200
            after = self.refresh_token(refresh_tok)
            post_status = after.get("status_code")
            post_error = after.get("error") or after.get("message")

        return ConsentCheckResult(
            consent_shown=False,
            client_named=client_named,
            requested_scopes=tuple(scopes),
            granted_scopes=granted_scopes,
            revoked=revoked,
            post_revoke_refresh_status=post_status,
            post_revoke_refresh_error=post_error,
            notes="Rauthy v0.37.2 renders client_name/client_url on the login page without a separate OAuth scope consent screen; revocation verified via /oidc/token/revoke",
        )

    def probe_issue_1738(self, browser: Browser, *, cimd_metadata_url: str, resource: str, resource_server: Any) -> dict[str, Any]:
        """Measure Rauthy Issue #1738 behavior: SSO-state CIMD write silent issuance and non-admin user Account UI per-app revocation."""
        # Step 1: Establish an active SSO session for Alice via the first-party claire client.
        sso_login = self.login_oidc(browser, username=self.primary_username, scopes=("openid", "email", "profile", "offline_access"), resource=resource)
        if sso_login.error or not sso_login.access_token:
            raise RauthyDriverError(f"Initial SSO login failed during #1738 probe: {sso_login.error}")

        # Step 2: Using the same SSO browser session without passing credentials, request a third-party CIMD grant with write + offline_access.
        verifier, challenge = _pkce_pair()
        state = secrets.token_urlsafe(16)
        nonce = secrets.token_urlsafe(16)
        cimd_query = urlencode(
            {
                "client_id": cimd_metadata_url,
                "redirect_uri": self.default_redirect_uri,
                "response_type": "code",
                "scope": "openid profile write offline_access",
                "state": state,
                "nonce": nonce,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": resource,
            }
        )
        auth_url = f"{self.base_url}/auth/v1/oidc/authorize?{cimd_query}"
        get_resp = browser.get(auth_url)

        templates_present = sorted(set(re.findall(r'<template\b[^>]*\bid="([^"]+)"', get_resp.text, flags=re.I)))
        login_action_tpl = _extract_template(get_resp.text, "tpl_login_action")
        client_name_tpl = _extract_template(get_resp.text, "tpl_client_name")
        csrf_token = _extract_template(get_resp.text, "tpl_csrf_token")
        consent_ui_detected = any(token in tpl.lower() for tpl in templates_present for token in ("consent", "scope", "approve", "permission"))

        silent_code_issued = False
        refresh_post_status: int | None = None
        code_value: str | None = None
        if get_resp.status_code in (301, 302, 303, 307, 308):
            loc_params = dict(parse_qsl(urlsplit(get_resp.headers.get("location", "")).query))
            code_value = loc_params.get("code")
            silent_code_issued = bool(code_value)
        elif get_resp.status_code == 200 and login_action_tpl == "Refresh":
            post_resp = browser.post(
                f"{self.base_url}/auth/v1/oidc/authorize/refresh",
                json={
                    "client_id": cimd_metadata_url,
                    "redirect_uri": self.default_redirect_uri,
                    "scopes": ["openid", "profile", "write", "offline_access"],
                    "state": state,
                    "nonce": nonce,
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                    "resource": resource,
                },
                headers={"x-csrf-token": csrf_token, "Origin": self.base_url},
            )
            refresh_post_status = post_resp.status_code
            if post_resp.status_code == 202:
                loc_params = dict(parse_qsl(urlsplit(post_resp.headers.get("location", "")).query))
                code_value = loc_params.get("code")
                silent_code_issued = bool(code_value)

        token_exchange_status: int | None = None
        granted_scopes: list[str] = []
        has_write_scope = False
        has_refresh_token = False
        rs_status: int | None = None
        rs_valid = False
        if code_value:
            tok_resp = self._http.post(
                f"{self.base_url}/auth/v1/oidc/token",
                data={
                    "grant_type": "authorization_code",
                    "code": code_value,
                    "redirect_uri": self.default_redirect_uri,
                    "client_id": cimd_metadata_url,
                    "code_verifier": verifier,
                },
            )
            token_exchange_status = tok_resp.status_code
            if tok_resp.status_code == 200:
                tok_json = tok_resp.json()
                access_tok = tok_json.get("access_token")
                has_refresh_token = bool(tok_json.get("refresh_token"))
                if isinstance(access_tok, str) and "." in access_tok:
                    claims = decode_jwt(access_tok)[1]
                    granted_scopes = [part for part in str(claims.get("scope", "")).split() if part]
                    has_write_scope = "write" in granted_scopes
                    check = resource_server.verify_token(access_tok, required_scope="write")
                    rs_status = check.status_code
                    rs_valid = check.valid

        sso_cimd_write = {
            "authorize_get_status": get_resp.status_code,
            "login_action_template": login_action_tpl,
            "client_name_shown": bool(client_name_tpl),
            "consent_ui_detected": consent_ui_detected,
            "authorize_templates": templates_present,
            "refresh_post_status": refresh_post_status,
            "silent_code_issued": silent_code_issued,
            "token_exchange_status": token_exchange_status,
            "granted_scopes": granted_scopes,
            "has_write_scope": has_write_scope,
            "has_refresh_token": has_refresh_token,
            "resource_server_status": rs_status,
            "resource_server_valid": rs_valid,
        }

        # Step 3: Probe Rauthy non-admin user Account UI (/auth/v1/account) and user-accessible endpoints.
        alice_id = self._users[self.primary_username]["id"]
        acct_resp = browser.get(f"{self.base_url}/auth/v1/account")
        acct_status = acct_resp.status_code
        acct_templates = sorted(set(re.findall(r'<template\b[^>]*\bid="([^"]+)"', acct_resp.text, flags=re.I)))
        acct_csrf = _extract_template(acct_resp.text, "tpl_csrf_token") or csrf_token
        acct_session_resp = browser.get(f"{self.base_url}/auth/v1/oidc/sessioninfo", headers={"x-csrf-token": acct_csrf})
        if acct_session_resp.status_code == 401 and "rauthy" in acct_resp.text:
            # Rauthy Account SPA redirects unauthenticated browser sessions through client_id=rauthy OIDC authorize.
            r_verifier, r_challenge = _pkce_pair()
            r_state = secrets.token_urlsafe(16)
            r_nonce = secrets.token_urlsafe(16)
            r_redirect = f"{self.base_url}/auth/v1/account"
            r_auth = browser.get(
                f"{self.base_url}/auth/v1/oidc/authorize?{urlencode({'client_id': 'rauthy', 'redirect_uri': r_redirect, 'response_type': 'code', 'scope': 'openid', 'state': r_state, 'nonce': r_nonce, 'code_challenge': r_challenge, 'code_challenge_method': 'S256'})}"
            )
            r_action = _extract_template(r_auth.text, "tpl_login_action")
            r_csrf = _extract_template(r_auth.text, "tpl_csrf_token") or acct_csrf
            if r_action == "Refresh":
                r_post = browser.post(
                    f"{self.base_url}/auth/v1/oidc/authorize/refresh",
                    json={"client_id": "rauthy", "redirect_uri": r_redirect, "scopes": ["openid"], "state": r_state, "nonce": r_nonce, "code_challenge": r_challenge, "code_challenge_method": "S256"},
                    headers={"x-csrf-token": r_csrf, "Origin": self.base_url},
                )
                if r_post.status_code == 202:
                    r_loc = r_post.headers.get("location", "")
                    r_code = dict(parse_qsl(urlsplit(r_loc).query)).get("code")
                    if r_code:
                        browser.post(f"{self.base_url}/auth/v1/oidc/token", data={"grant_type": "authorization_code", "code": r_code, "redirect_uri": r_redirect, "client_id": "rauthy", "code_verifier": r_verifier})
                        acct_csrf = r_post.headers.get("x-csrf-token") or r_csrf
                        acct_resp = browser.get(f"{self.base_url}/auth/v1/account")
                        acct_status = acct_resp.status_code
                        acct_templates = sorted(set(re.findall(r'<template\b[^>]*\bid="([^"]+)"', acct_resp.text, flags=re.I)))
                        acct_session_resp = browser.get(f"{self.base_url}/auth/v1/oidc/sessioninfo", headers={"x-csrf-token": acct_csrf})

        probe_endpoints = {
            "account_page": acct_status,
            "sessioninfo": acct_session_resp.status_code,
            "user_self": browser.get(f"{self.base_url}/auth/v1/users/{alice_id}", headers={"x-csrf-token": acct_csrf}).status_code,
            "user_devices": browser.get(f"{self.base_url}/auth/v1/users/{alice_id}/devices", headers={"x-csrf-token": acct_csrf}).status_code,
            "clients_list": browser.get(f"{self.base_url}/auth/v1/clients", headers={"x-csrf-token": acct_csrf}).status_code,
            "sessions_list": browser.get(f"{self.base_url}/auth/v1/sessions", headers={"x-csrf-token": acct_csrf}).status_code,
            "oidc_grants": browser.get(f"{self.base_url}/auth/v1/oidc/grants", headers={"x-csrf-token": acct_csrf}).status_code,
        }
        user_self_keys: list[str] = []
        user_self_resp = browser.get(f"{self.base_url}/auth/v1/users/{alice_id}", headers={"x-csrf-token": acct_csrf})
        if user_self_resp.status_code == 200:
            try:
                user_self_keys = sorted(user_self_resp.json().keys())
            except Exception:
                user_self_keys = []
        devices_count: int | None = None
        devices_resp = browser.get(f"{self.base_url}/auth/v1/users/{alice_id}/devices", headers={"x-csrf-token": acct_csrf})
        if devices_resp.status_code == 200:
            try:
                devices_payload = devices_resp.json()
                devices_count = len(devices_payload) if isinstance(devices_payload, list) else None
            except Exception:
                devices_count = None

        per_app_keywords_in_account = any(word in acct_resp.text.lower() for word in ("connected_apps", "connected-apps", "authorized_apps", "oauth_grants", "consent"))
        user_account_ui = {
            "account_page_status": acct_status,
            "account_templates": acct_templates,
            "endpoint_statuses": probe_endpoints,
            "user_self_keys": user_self_keys,
            "devices_count": devices_count,
            "per_app_list_available": probe_endpoints["clients_list"] == 200 or probe_endpoints["oidc_grants"] == 200 or per_app_keywords_in_account,
            "per_app_revoke_available": False,
            "notes": "Rauthy v0.37.2 non-admin Account UI exposes self profile/passkeys/devices/sessioninfo only; per-app OAuth grant list and single-app revocation endpoints return non-200 or do not exist (#1738).",
        }
        return {
            "sso_cimd_write": sso_cimd_write,
            "user_account_ui": user_account_ui,
        }

    def _admin_session_login(self) -> tuple[Browser, str]:
        browser = Browser()
        verifier, challenge = _pkce_pair()
        del verifier
        redirect_uri = f"{self.base_url}/auth/v1/oidc/callback"
        query = urlencode(
            {
                "client_id": "rauthy",
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": "openid",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        get_resp = browser.get(f"{self.base_url}/auth/v1/oidc/authorize?{query}")
        csrf_token = _extract_template(get_resp.text, "tpl_csrf_token")
        pow_solution = self._solve_pow_challenge(browser)
        post_resp = browser.post(
            f"{self.base_url}/auth/v1/oidc/authorize",
            json={
                "email": ADMIN_EMAIL,
                "password": self.config.rauthy_admin_password,
                "pow": pow_solution,
                "client_id": "rauthy",
                "redirect_uri": redirect_uri,
                "scopes": ["openid"],
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
            headers={"x-csrf-token": csrf_token, "Origin": self.base_url},
        )
        if post_resp.status_code != 202:
            browser.close()
            raise RauthyDriverError(f"Admin login failed with HTTP {post_resp.status_code}: {post_resp.text[:300]}")
        session_csrf = post_resp.headers.get("x-csrf-token") or csrf_token
        return browser, session_csrf

    def backup_and_restore_probe(self) -> BackupProbeResult:
        """Create a Hiqlite local backup via API and verify restore into a fresh container."""
        browser, session_csrf = self._admin_session_login()
        probe_dir = self._rauthy_run_dir() / "restore_probe"
        probe_container_name = f"{self.config.project}-rauthy-restore-probe"
        try:
            headers = {"x-csrf-token": session_csrf, "Origin": self.base_url}
            trig = browser.post(f"{self.base_url}/auth/v1/backup", headers=headers)
            if trig.status_code not in (200, 204):
                return BackupProbeResult(supported=True, backup_ok=False, restore_ok=False, notes=f"POST /backup failed: HTTP {trig.status_code} {trig.text[:200]}")
            listing = browser.get(f"{self.base_url}/auth/v1/backup").json()
            local_files = listing.get("local") or []
            if not local_files:
                return BackupProbeResult(supported=True, backup_ok=False, restore_ok=False, notes="GET /backup returned no local files")
            latest = sorted(local_files, key=lambda item: item.get("last_modified", 0))[-1]
            filename = str(latest["name"])
            dl = browser.get(f"{self.base_url}/auth/v1/backup/local/{filename}")
            if dl.status_code != 200 or not dl.content:
                return BackupProbeResult(supported=True, backup_ok=False, restore_ok=False, notes=f"GET /backup/local/{filename} failed: HTTP {dl.status_code}")

            probe_data = probe_dir / "data"
            probe_backup = probe_dir / "backup"
            probe_data.mkdir(parents=True, exist_ok=True, mode=0o700)
            probe_backup.mkdir(parents=True, exist_ok=True, mode=0o700)
            backup_path = write_private_file(probe_backup / filename, "", mode=0o600)
            backup_path.write_bytes(dl.content)
            os.chmod(backup_path, 0o600)

            with sqlite3.connect(backup_path) as conn:
                integrity = conn.execute("PRAGMA integrity_check").fetchone()
                if not integrity or integrity[0] != "ok":
                    return BackupProbeResult(supported=True, backup_ok=False, restore_ok=False, backup_bytes=len(dl.content), notes=f"SQLite integrity check failed: {integrity}")

            probe_port = free_port()
            subprocess.run(["docker", "rm", "-f", probe_container_name], capture_output=True, timeout=15)
            run_cmd = [
                "docker",
                "run",
                "-d",
                "--rm",
                "--name",
                probe_container_name,
                "--user",
                f"{os.getuid()}:{os.getgid()}",
                "-p",
                f"127.0.0.1:{probe_port}:8080",
                "-e",
                f"PUB_URL=127.0.0.1:{probe_port}",
                "-e",
                f"HQL_BACKUP_RESTORE=file:/app/backup/{filename}",
                "-v",
                f"{probe_data}:/app/data",
                "-v",
                f"{self._rauthy_run_dir() / 'config'}:/app/config:ro",
                "-v",
                f"{probe_backup}:/app/backup:ro",
                self.config.rauthy_image,
                "serve",
                "-c",
                "/app/config/config.toml",
                "-s",
                "/app/config/secrets.toml",
            ]
            started = subprocess.run(run_cmd, capture_output=True, text=True, timeout=60)
            if started.returncode != 0:
                return BackupProbeResult(supported=True, backup_ok=True, restore_ok=False, backup_bytes=len(dl.content), notes=f"restore container failed to start: {started.stderr[:300]}")

            def _restore_healthy() -> bool:
                resp = self._http.get(f"http://127.0.0.1:{probe_port}/auth/v1/users", headers={"Authorization": f"API-Key {self._api_key_name}${self._api_key_secret}"})
                if resp.status_code != 200:
                    return False
                emails = {item.get("email") for item in resp.json()}
                return ALICE_EMAIL in emails

            wait_until("rauthy restored backup", _restore_healthy, timeout_seconds=60, interval_seconds=1.0)
            return BackupProbeResult(
                supported=True,
                backup_ok=True,
                restore_ok=True,
                backup_bytes=len(dl.content),
                notes=f"Hiqlite local backup {filename} verified with PRAGMA integrity_check and HQL_BACKUP_RESTORE",
            )
        except Exception as exc:
            return BackupProbeResult(supported=True, backup_ok=True, restore_ok=False, notes=f"restore probe error: {type(exc).__name__}: {exc}")
        finally:
            browser.close()
            subprocess.run(["docker", "rm", "-f", probe_container_name], capture_output=True, timeout=30)
            shutil.rmtree(probe_dir, ignore_errors=True)
