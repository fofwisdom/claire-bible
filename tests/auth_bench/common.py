"""Shared contracts, ResourceServerStub, and EvidenceRecorder for the auth benchmark suite."""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
from collections.abc import Generator, Iterable, Mapping
from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Protocol, runtime_checkable
from urllib.parse import urlsplit

import httpx
import jwt

from tests.idp_stack import Browser, container_url, decode_jwt, docker_available, forward_gateway_port, free_port

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
AUTH_BENCH_DIR = Path(__file__).resolve().parent
DEFAULT_RUN_DIR = REPO_ROOT / ".dev" / "auth-bench"
DEFAULT_PROJECT = "claire-auth-bench"
DEFAULT_COMPOSE_FILE = AUTH_BENCH_DIR / "docker-compose.yml"
DEFAULT_RAUTHY_IMAGE = "ghcr.io/sebadob/rauthy:0.37.2"
DEFAULT_BETTER_AUTH_IMAGE = "claire-auth-bench-better-auth:local"
EVIDENCE_ENV_VAR = "CB_AUTH_BENCH_EVIDENCE_FILE"
HTTP_TIMEOUT = 30.0

_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}")
_SENSITIVE_EXACT_KEYS = frozenset(
    {
        "access_token",
        "actor_token",
        "admin_password",
        "admin_token",
        "api_key",
        "authorization",
        "client_secret",
        "code_verifier",
        "cookie",
        "enc_keys",
        "id_token",
        "logout_token",
        "passwd",
        "password",
        "private_key",
        "refresh_token",
        "secret",
        "secret_key",
        "session_key",
        "set-cookie",
        "signing_key",
        "subject_token",
        "token",
    }
)
_SENSITIVE_SUFFIXES = ("_secret", "_password", "_passwd", "_private_key", "_api_key", "_cookie", "_admin_token", "_access_token", "_refresh_token", "_id_token", "_logout_token", "_subject_token", "_actor_token", "_code_verifier")


def new_local_browser() -> Browser:
    """Create a Browser instance that ignores environment HTTP proxies for local traffic."""
    browser = Browser()
    browser._client.close()
    browser._client = httpx.Client(timeout=HTTP_TIMEOUT, follow_redirects=False, trust_env=False)
    return browser


def write_private_file(path: Path, content: str, *, mode: int = 0o600) -> Path:
    """Write a private file inside a mode 0700 parent directory."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path.parent, 0o700)
    path.write_text(content, encoding="utf-8")
    os.chmod(path, mode)
    return path


def compute_p95_ms(samples_ms: Iterable[float]) -> float:
    """Return the 95th percentile latency in milliseconds from sample durations."""
    ordered = sorted(float(value) for value in samples_ms)
    if not ordered:
        return 0.0
    index = max(0, min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1)))))
    return round(ordered[index], 3)


def scrub_secrets(value: Any, *, extra_secrets: Iterable[str] = ()) -> Any:
    """Recursively scrub tokens, passwords, and secrets from JSON-like values."""
    secret_literals = [item for item in extra_secrets if item and len(item) >= 6]
    return _scrub_value(value, secret_literals)


def _is_sensitive_key(key: str) -> bool:
    lowered = key.strip().lower()
    if lowered in _SENSITIVE_EXACT_KEYS:
        return True
    return lowered.endswith(_SENSITIVE_SUFFIXES)


def _scrub_string(text: str, secret_literals: list[str]) -> str:
    cleaned = _JWT_RE.sub("[REDACTED_JWT]", text)
    cleaned = _BEARER_RE.sub("Bearer [REDACTED]", cleaned)
    for literal in secret_literals:
        if literal in cleaned:
            cleaned = cleaned.replace(literal, "[REDACTED]")
    return cleaned


def _scrub_value(value: Any, secret_literals: list[str]) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return _scrub_value(asdict(value), secret_literals)
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for raw_key, raw_val in value.items():
            key_str = str(raw_key)
            if _is_sensitive_key(key_str):
                result[key_str] = "[REDACTED]"
            else:
                result[key_str] = _scrub_value(raw_val, secret_literals)
        return result
    if isinstance(value, list | tuple):
        return [_scrub_value(item, secret_literals) for item in value]
    if isinstance(value, str):
        return _scrub_string(value, secret_literals)
    if isinstance(value, Path):
        return str(value)
    return value


@dataclass
class AuthBenchConfig:
    """Configuration for a local auth benchmark run."""

    run_dir: Path = DEFAULT_RUN_DIR
    project: str = DEFAULT_PROJECT
    compose_file: Path = DEFAULT_COMPOSE_FILE
    evidence_file: Path | None = None
    rauthy_port: int = 0
    better_auth_port: int = 0
    cimd_port: int = 0
    resource_port: int = 0
    rauthy_image: str = field(default_factory=lambda: os.environ.get("CB_AUTH_BENCH_RAUTHY_IMAGE") or DEFAULT_RAUTHY_IMAGE)
    better_auth_image: str = field(default_factory=lambda: os.environ.get("CB_AUTH_BENCH_BETTER_AUTH_IMAGE") or DEFAULT_BETTER_AUTH_IMAGE)
    rauthy_admin_password: str = field(default_factory=lambda: secrets.token_urlsafe(24), repr=False)
    rauthy_enc_key: str = field(default_factory=lambda: secrets.token_hex(32), repr=False)
    better_auth_secret: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)
    better_auth_admin_token: str = field(default_factory=lambda: secrets.token_urlsafe(24), repr=False)

    def resolve_ports(self) -> AuthBenchConfig:
        """Allocate free loopback ports for unset services."""
        if self.rauthy_port <= 0:
            self.rauthy_port = free_port()
        if self.better_auth_port <= 0:
            self.better_auth_port = free_port()
        if self.cimd_port <= 0:
            self.cimd_port = free_port()
        if self.resource_port <= 0:
            self.resource_port = free_port()
        return self

    def ensure_run_dir(self) -> Path:
        """Create the benchmark run directory with mode 0700."""
        resolved = self.run_dir.resolve()
        resolved.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(resolved, 0o700)
        for sub in ("rauthy", "rauthy/data", "rauthy/config", "better_auth", "better_auth/data"):
            subdir = resolved / sub
            subdir.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(subdir, 0o700)
        return resolved

    def compose_env_dict(self) -> dict[str, str]:
        """Return environment variables for tests/auth_bench/docker-compose.yml."""
        self.resolve_ports()
        run_path = self.ensure_run_dir()
        return {
            "CB_AUTH_BENCH_RUN_DIR": str(run_path),
            "CB_AUTH_BENCH_RAUTHY_IMAGE": self.rauthy_image,
            "CB_AUTH_BENCH_RAUTHY_PORT": str(self.rauthy_port),
            "CB_AUTH_BENCH_RAUTHY_ADMIN_PASSWORD": self.rauthy_admin_password,
            "CB_AUTH_BENCH_RAUTHY_ENC_KEY": self.rauthy_enc_key,
            "CB_AUTH_BENCH_BETTER_AUTH_IMAGE": self.better_auth_image,
            "CB_AUTH_BENCH_BETTER_AUTH_PORT": str(self.better_auth_port),
            "CB_AUTH_BENCH_BETTER_AUTH_SECRET": self.better_auth_secret,
            "CB_AUTH_BENCH_BETTER_AUTH_ADMIN_TOKEN": self.better_auth_admin_token,
        }

    def write_compose_env(self, extra_env: Mapping[str, str] | None = None) -> Path:
        """Write compose.env inside the run directory with mode 0600."""
        env = self.compose_env_dict()
        if extra_env:
            env.update(extra_env)
        content = "".join(f"{key}={value}\n" for key, value in env.items())
        return write_private_file(self.run_dir.resolve() / "compose.env", content, mode=0o600)

    def resolved_evidence_file(self) -> Path:
        """Return the destination path for sanitized benchmark evidence JSON."""
        env_path = os.environ.get(EVIDENCE_ENV_VAR)
        if env_path:
            return Path(env_path).resolve()
        if self.evidence_file is not None:
            return self.evidence_file.resolve()
        return self.run_dir.resolve() / "evidence.json"

    def generated_secrets(self) -> tuple[str, ...]:
        """Return generated run secrets for scrubber registration."""
        return (self.rauthy_admin_password, self.rauthy_enc_key, self.better_auth_secret, self.better_auth_admin_token)


@dataclass
class CandidateMetrics:
    """Resource usage and latency metrics measured for one candidate."""

    candidate: str
    idle_rss_mb: float
    load_rss_mb: float
    idle_cpu_percent: float
    load_cpu_percent: float
    latency_p95_ms: float
    notes: dict[str, Any] = field(default_factory=dict)


@dataclass
class TokenCheckResult:
    """Result of validating an access token at ResourceServerStub."""

    valid: bool
    status_code: int
    error: str | None = None
    www_authenticate: str | None = None
    claims: dict[str, Any] = field(default_factory=dict)
    header: dict[str, Any] = field(default_factory=dict)
    sub: str | None = None
    iss: str | None = None
    aud: str | list[str] | None = None
    scopes: tuple[str, ...] = ()
    typ: str | None = None


@dataclass
class OidcLoginResult:
    """Outcome of an OIDC authorization code login or step-up request."""

    code: str | None
    state: str | None
    error: str | None
    prompted: bool
    id_token: str | None = field(default=None, repr=False)
    access_token: str | None = field(default=None, repr=False)
    refresh_token: str | None = field(default=None, repr=False)
    id_claims: dict[str, Any] = field(default_factory=dict)
    access_claims: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict, repr=False)


@dataclass
class ConsentCheckResult:
    """Outcome of a third-party consent and grant revocation check."""

    consent_shown: bool
    client_named: bool
    requested_scopes: tuple[str, ...]
    granted_scopes: tuple[str, ...]
    revoked: bool
    post_revoke_refresh_status: int | None = None
    post_revoke_refresh_error: str | None = None
    notes: str = ""


@dataclass
class BackupProbeResult:
    """Outcome of a SQLite or Hiqlite backup and restore probe."""

    supported: bool
    backup_ok: bool
    restore_ok: bool
    backup_bytes: int = 0
    notes: str = ""


@dataclass
class TokenExchangeResult:
    """Outcome of an RFC 8693 token exchange or delegation call."""

    supported: bool
    status_code: int
    error: str | None = None
    access_token: str | None = field(default=None, repr=False)
    claims: dict[str, Any] = field(default_factory=dict)
    act_claim: Any = None
    notes: str = ""


@dataclass
class LogoutCheckResult:
    """Outcome of an RP-initiated or back-channel logout check."""

    status_code: int
    redirect_url: str | None = None
    backchannel_received: bool = False
    session_ended: bool = False
    notes: str = ""


@runtime_checkable
class AuthBenchDriver(Protocol):
    """Driver contract implemented by each auth service benchmark candidate."""

    name: str
    issuer: str

    def start(self) -> None:
        """Start the candidate service and wait until discovery answers."""
        ...

    def stop(self) -> None:
        """Stop the candidate service and clean up its runtime artifacts."""
        ...

    def sample_stats(self, *, under_load: bool = False) -> CandidateMetrics:
        """Sample container RSS, CPU, and latency percentiles."""
        ...

    def discovery(self) -> dict[str, Any]:
        """Fetch the OpenID Connect or OAuth authorization server discovery document."""
        ...

    def login_oidc(
        self,
        browser: Browser,
        *,
        username: str | None = None,
        password: str | None = None,
        scopes: tuple[str, ...] = ("openid", "email", "profile", "offline_access"),
        resource: str | None = None,
        prompt: str | None = None,
        max_age: int | None = None,
        ui_locales: str | None = None,
        redirect_uri: str | None = None,
    ) -> OidcLoginResult:
        """Run an OIDC authorization code flow with PKCE and exchange the code."""
        ...

    def step_up(self, browser: Browser, *, prompt: str | None = "login", max_age: int | None = None, ui_locales: str | None = None) -> OidcLoginResult:
        """Run a step-up re-authentication request in an existing browser session."""
        ...

    def logout(self, browser: Browser, *, id_token_hint: str | None = None, post_logout_redirect_uri: str | None = None) -> LogoutCheckResult:
        """Run RP-initiated logout and verify session termination."""
        ...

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
        ...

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
        """Run an RFC 8693 token exchange or M2M token request."""
        ...

    def disable_user(self, username: str) -> None:
        """Disable a user account via the candidate admin interface."""
        ...

    def enable_user(self, username: str) -> None:
        """Enable a previously disabled user account."""
        ...

    def delete_user(self, username: str) -> None:
        """Delete a user account via the candidate admin interface."""
        ...

    def check_consent_and_revoke(
        self,
        browser: Browser,
        *,
        client_metadata_url: str | None = None,
        resource: str | None = None,
        scopes: tuple[str, ...] = ("openid", "profile", "readonly"),
    ) -> ConsentCheckResult:
        """Verify the third-party consent screen and revoke the issued grant."""
        ...

    def backup_and_restore_probe(self) -> BackupProbeResult:
        """Run a backup and restore probe for the candidate SQLite or Hiqlite store."""
        ...


class ResourceServerStub:
    """Local HTTP MCP Resource Server stub serving RFC 9728 metadata and JWT-protected endpoints."""

    def __init__(
        self,
        *,
        issuer: str,
        jwks_uri: str,
        host: str = "127.0.0.1",
        port: int = 0,
        resource_uri: str | None = None,
        scopes_supported: tuple[str, ...] = ("readonly", "write"),
        require_at_jwt_typ: bool = True,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.host = host
        self.port = port if port > 0 else free_port()
        self.base_url = f"http://{self.host}:{self.port}"
        self.resource_uri = (resource_uri or f"{self.base_url}/mcp").rstrip("/")
        self.issuer = issuer
        self.jwks_uri = jwks_uri
        self.scopes_supported = scopes_supported
        self.require_at_jwt_typ = require_at_jwt_typ
        self._http_client = http_client
        self._owns_client = http_client is None
        self._jwks_cache: dict[str, Any] = {}
        self._lock = threading.Lock()
        self.requests: list[dict[str, Any]] = []
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def metadata_url(self) -> str:
        """Return the RFC 9728 Protected Resource Metadata endpoint URL."""
        return f"{self.base_url}/.well-known/oauth-protected-resource"

    def protected_resource_metadata(self) -> dict[str, Any]:
        """Return the RFC 9728 Protected Resource Metadata payload."""
        return {
            "resource": self.resource_uri,
            "authorization_servers": [self.issuer],
            "scopes_supported": list(self.scopes_supported),
            "bearer_methods_supported": ["header"],
        }

    def _client(self) -> httpx.Client:
        if self._http_client is None:
            self._http_client = httpx.Client(timeout=HTTP_TIMEOUT, trust_env=False)
        return self._http_client

    def _fetch_jwks(self) -> dict[str, dict[str, Any]]:
        response = self._client().get(self.jwks_uri)
        response.raise_for_status()
        payload = response.json()
        keys: dict[str, dict[str, Any]] = {}
        for jwk in payload.get("keys", []):
            kid = jwk.get("kid")
            if kid:
                keys[str(kid)] = jwk
        if not keys and payload.get("keys"):
            keys["__default__"] = payload["keys"][0]
        return keys

    def _resolve_signing_key(self, kid: str | None) -> Any:
        with self._lock:
            jwk = self._jwks_cache.get(kid or "__default__")
        if jwk is None:
            fetched = self._fetch_jwks()
            with self._lock:
                self._jwks_cache.update(fetched)
                jwk = self._jwks_cache.get(kid or "__default__")
                if jwk is None and len(self._jwks_cache) == 1:
                    jwk = next(iter(self._jwks_cache.values()))
        if jwk is None:
            raise jwt.InvalidTokenError("signing key not found in JWKS")
        return jwt.PyJWK.from_dict(jwk).key

    def _www_authenticate(self, *, error: str, required_scope: str | None = None) -> str:
        parts = [f'Bearer resource_metadata="{self.metadata_url}"', f'error="{error}"']
        if required_scope:
            parts.append(f'scope="{required_scope}"')
        return ", ".join(parts)

    def verify_token(self, token: str | None, *, required_scope: str | None = None) -> TokenCheckResult:
        """Validate a Bearer JWT against JWKS, iss, aud, sub, scope, and typ."""
        if not token:
            return TokenCheckResult(valid=False, status_code=401, error="missing_token", www_authenticate=self._www_authenticate(error="invalid_token"))
        try:
            header = jwt.get_unverified_header(token)
            typ = header.get("typ")
            if self.require_at_jwt_typ and str(typ or "").lower() not in ("at+jwt", "application/at+jwt"):
                return TokenCheckResult(valid=False, status_code=401, error="invalid_token_typ", www_authenticate=self._www_authenticate(error="invalid_token"), header=dict(header), typ=str(typ) if typ is not None else None)
            signing_key = self._resolve_signing_key(header.get("kid"))
            alg = str(header.get("alg") or "RS256")
            claims = jwt.decode(
                token,
                signing_key,
                algorithms=[alg],
                audience=self.resource_uri,
                issuer=self.issuer,
                options={"require": ["exp", "iss", "aud", "sub"]},
            )
        except Exception as exc:
            return TokenCheckResult(valid=False, status_code=401, error=f"invalid_token: {type(exc).__name__}: {exc}", www_authenticate=self._www_authenticate(error="invalid_token"))

        sub = claims.get("sub")
        if not isinstance(sub, str) or not sub.strip():
            return TokenCheckResult(valid=False, status_code=401, error="missing_sub", www_authenticate=self._www_authenticate(error="invalid_token"), claims=dict(claims), header=dict(header), typ=header.get("typ"))

        scopes = _extract_scopes(claims)
        if required_scope and required_scope not in scopes:
            if not (required_scope == "readonly" and "write" in scopes):
                return TokenCheckResult(
                    valid=False,
                    status_code=403,
                    error="insufficient_scope",
                    www_authenticate=self._www_authenticate(error="insufficient_scope", required_scope=required_scope),
                    claims=dict(claims),
                    header=dict(header),
                    sub=sub,
                    iss=claims.get("iss"),
                    aud=claims.get("aud"),
                    scopes=scopes,
                    typ=header.get("typ"),
                )

        return TokenCheckResult(
            valid=True,
            status_code=200,
            claims=dict(claims),
            header=dict(header),
            sub=sub,
            iss=claims.get("iss"),
            aud=claims.get("aud"),
            scopes=scopes,
            typ=header.get("typ"),
        )

    def start(self) -> ResourceServerStub:
        """Start the local HTTP listener."""
        if self._server is not None:
            return self
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return None

            def _send_json(self, status: int, body: dict[str, Any], headers: dict[str, str] | None = None) -> None:
                encoded = json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.send_header("Cache-Control", "no-store")
                if headers:
                    for key, val in headers.items():
                        self.send_header(key, val)
                self.end_headers()
                self.wfile.write(encoded)

            def _handle_protected(self, required_scope: str | None) -> None:
                auth_header = self.headers.get("Authorization", "")
                token = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else None
                result = stub.verify_token(token, required_scope=required_scope)
                stub.requests.append(
                    {
                        "method": self.command,
                        "path": urlsplit(self.path).path,
                        "status_code": result.status_code,
                        "valid": result.valid,
                        "error": result.error,
                        "sub": result.sub,
                        "scopes": list(result.scopes),
                        "typ": result.typ,
                    }
                )
                if not result.valid:
                    headers = {"WWW-Authenticate": result.www_authenticate} if result.www_authenticate else None
                    self._send_json(result.status_code, {"error": result.error or "unauthorized"}, headers=headers)
                    return
                self._send_json(200, {"ok": True, "sub": result.sub, "iss": result.iss, "aud": result.aud, "scopes": list(result.scopes), "typ": result.typ})

            def do_GET(self) -> None:
                path = urlsplit(self.path).path
                if path == "/.well-known/oauth-protected-resource" or path.startswith("/.well-known/oauth-protected-resource/"):
                    self._send_json(200, stub.protected_resource_metadata())
                    return
                if path in ("/mcp", "/api/readonly", "/readonly"):
                    self._handle_protected("readonly")
                    return
                if path in ("/api/write", "/write"):
                    self._handle_protected("write")
                    return
                if path == "/protected":
                    self._handle_protected(None)
                    return
                self._send_json(404, {"error": "not_found"})

            def do_POST(self) -> None:
                path = urlsplit(self.path).path
                if path in ("/mcp", "/api/write", "/write"):
                    self._handle_protected("write")
                    return
                self._send_json(404, {"error": "not_found"})

        self._server = ThreadingHTTPServer((self.host, self.port), Handler)
        self.port = self._server.server_address[1]
        self.base_url = f"http://{self.host}:{self.port}"
        if self.resource_uri.startswith(f"http://{self.host}:0"):
            self.resource_uri = f"{self.base_url}/mcp"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        """Stop the local HTTP listener."""
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
        if self._owns_client and self._http_client is not None:
            self._http_client.close()
            self._http_client = None

    def __enter__(self) -> ResourceServerStub:
        return self.start()

    def __exit__(self, *args: object) -> None:
        self.stop()


def _extract_scopes(claims: Mapping[str, Any]) -> tuple[str, ...]:
    raw_scope = claims.get("scope")
    if isinstance(raw_scope, str):
        return tuple(part for part in raw_scope.split() if part)
    raw_scp = claims.get("scp")
    if isinstance(raw_scp, list | tuple):
        return tuple(str(part) for part in raw_scp if str(part))
    if isinstance(raw_scp, str):
        return tuple(part for part in raw_scp.split() if part)
    return ()


class EvidenceRecorder:
    """Collect and write sanitized benchmark evidence to JSON."""

    def __init__(self, *, path: Path | str | None = None, config: AuthBenchConfig | None = None, extra_secrets: Iterable[str] = ()) -> None:
        if path is not None:
            self.path = Path(path).resolve()
        elif os.environ.get(EVIDENCE_ENV_VAR):
            self.path = Path(os.environ[EVIDENCE_ENV_VAR]).resolve()
        elif config is not None:
            self.path = config.resolved_evidence_file()
        else:
            self.path = (DEFAULT_RUN_DIR / "evidence.json").resolve()
        self._extra_secrets: list[str] = [item for item in extra_secrets if item]
        if config is not None:
            self._extra_secrets.extend(config.generated_secrets())
        self._data: dict[str, Any] = {
            "recorded_at": datetime.now(UTC).isoformat(),
            "candidates": {},
            "notes": {},
        }

    def register_secret(self, secret: str) -> None:
        """Register a generated runtime secret so any accidental occurrence is scrubbed."""
        if secret and secret not in self._extra_secrets:
            self._extra_secrets.append(secret)

    def record(self, candidate: str, key: str, value: Any) -> None:
        """Store a scrubbed measurement entry for a candidate."""
        bucket = self._data["candidates"].setdefault(candidate, {})
        bucket[key] = scrub_secrets(self._to_plain(value), extra_secrets=self._extra_secrets)

    def record_metrics(self, metrics: CandidateMetrics) -> None:
        """Store a scrubbed CandidateMetrics record."""
        self.record(metrics.candidate, "metrics", asdict(metrics))

    def record_note(self, key: str, value: Any) -> None:
        """Store a scrubbed top-level benchmark note."""
        self._data["notes"][key] = scrub_secrets(self._to_plain(value), extra_secrets=self._extra_secrets)

    def payload(self) -> dict[str, Any]:
        """Return the fully scrubbed evidence dictionary."""
        return scrub_secrets(self._data, extra_secrets=self._extra_secrets)

    def write(self) -> Path:
        """Write the scrubbed evidence JSON file with mode 0600."""
        sanitized = self.payload()
        text = json.dumps(sanitized, indent=2, sort_keys=True) + "\n"
        return write_private_file(self.path, text, mode=0o600)

    @staticmethod
    def _to_plain(value: Any) -> Any:
        if hasattr(value, "__dataclass_fields__"):
            return asdict(value)
        return value


def run_docker_compose(config: AuthBenchConfig, *args: str, check: bool = True, timeout: int = 300) -> subprocess.CompletedProcess[str]:
    """Run docker compose for the auth benchmark stack."""
    env_file = config.run_dir.resolve() / "compose.env"
    cmd = ["docker", "compose", "-f", str(config.compose_file), "-p", config.project, "--env-file", str(env_file), *args]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if check and result.returncode != 0:
        raise RuntimeError(f"docker compose {' '.join(args)} failed: {(result.stderr or result.stdout)[-2000:]}")
    return result


def container_stats(container_id: str) -> tuple[float, float]:
    """Return (rss_mb, cpu_percent) from docker stats for one container."""
    result = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}\t{{.CPUPerc}}", container_id], capture_output=True, text=True, timeout=30)
    if result.returncode != 0:
        raise RuntimeError(f"docker stats failed for {container_id}: {result.stderr}")
    line = result.stdout.strip().splitlines()[0]
    mem_part, cpu_part = line.split("\t", 1)
    used_str = mem_part.split("/", 1)[0].strip()
    rss_mb = _parse_size_mb(used_str)
    cpu_pct = float(cpu_part.strip().rstrip("%") or "0.0")
    return rss_mb, cpu_pct


def _parse_size_mb(size_str: str) -> float:
    match = re.match(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([A-Za-z]+)\s*$", size_str)
    if not match:
        return 0.0
    number = float(match.group(1))
    unit = match.group(2).lower()
    factors = {
        "b": 1.0 / (1024 * 1024),
        "kb": 1000.0 / (1024 * 1024),
        "kib": 1.0 / 1024,
        "mb": 1000.0 * 1000.0 / (1024 * 1024),
        "mib": 1.0,
        "gb": 1000.0 * 1000.0 * 1000.0 / (1024 * 1024),
        "gib": 1024.0,
    }
    return round(number * factors.get(unit, 1.0), 3)


def wait_until(label: str, predicate: Any, *, timeout_seconds: int = 120, interval_seconds: float = 1.0) -> None:
    """Poll predicate until it returns True or raise TimeoutError."""
    deadline = time.monotonic() + timeout_seconds
    last_error: str | None = None
    while time.monotonic() < deadline:
        try:
            if predicate():
                return
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"
        time.sleep(interval_seconds)
    detail = f" ({last_error})" if last_error else ""
    raise TimeoutError(f"Timed out waiting for {label}{detail}")


def cleanup_project(config: AuthBenchConfig) -> None:
    """Stop compose services, remove containers/networks/volumes, and clear runtime secrets while preserving evidence.json."""
    run_path = config.run_dir.resolve()
    if shutil.which("docker") is not None:
        if (run_path / "compose.env").exists():
            run_docker_compose(config, "--profile", "rauthy", "--profile", "better-auth", "down", "-v", "--remove-orphans", check=False, timeout=120)
        label = f"label=com.docker.compose.project={config.project}"
        for list_cmd, rm_cmd in ((["ps", "-aq"], ["rm", "-f", "-v"]), (["network", "ls", "-q"], ["network", "rm"]), (["volume", "ls", "-q"], ["volume", "rm", "-f"])):
            found = subprocess.run(["docker", *list_cmd, "--filter", label], capture_output=True, text=True, timeout=60).stdout.split()
            if found:
                subprocess.run(["docker", *rm_cmd, *found], capture_output=True, timeout=120)
    if not run_path.exists():
        return
    evidence_target = config.resolved_evidence_file()
    keep_names = {"evidence.json"}
    if evidence_target.parent == run_path:
        keep_names.add(evidence_target.name)
    for child in list(run_path.iterdir()):
        if child.name in keep_names:
            continue
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child, ignore_errors=True)
        else:
            with contextlib.suppress(OSError):
                child.unlink()
    if any(run_path.iterdir()):
        os.chmod(run_path, 0o700)
    else:
        shutil.rmtree(run_path, ignore_errors=True)
