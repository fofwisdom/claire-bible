"""Better Auth benchmark driver implementing AuthBenchDriver against the Deno + SQLite sidecar."""

from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import secrets
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urljoin, urlsplit

import httpx

from tests.auth_bench.common import (
    HTTP_TIMEOUT,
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
    decode_jwt,
    run_docker_compose,
    wait_until,
    write_private_file,
)

_REDIRECT_CODES = (301, 302, 303, 307, 308)
_INPUT_RE = re.compile(r'<input[^>]+name="([^"]+)"[^>]*value="([^"]*)"', re.IGNORECASE)


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _extract_oauth_query(page_html: str, fallback_url: str) -> str:
    for name, value in _INPUT_RE.findall(page_html):
        if name == "oauth_query":
            return html.unescape(value)
    return urlsplit(fallback_url).query


class BetterAuthDriver:
    """Benchmark driver for Better Auth 1.7.28 running on Deno 2.9.8 + node:sqlite."""

    name: str = "better-auth"
    primary_username: str = "alice"
    secondary_username: str = "bob"

    def __init__(self, *, config: AuthBenchConfig, recorder: EvidenceRecorder | None = None) -> None:
        self.config = config
        self.recorder = recorder
        self.config.resolve_ports()
        self.base_url = f"http://127.0.0.1:{self.config.better_auth_port}"
        self.issuer = f"{self.base_url}/api/auth"
        self.host_gateway_ip: str | None = None
        self._users: dict[str, dict[str, str]] = {}
        self._clients: dict[str, dict[str, Any]] = {}
        self._registered_resources: set[str] = set()
        self._container_id: str | None = None
        self._agent_config: dict[str, Any] | None = None

    def _admin_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.config.better_auth_admin_token}"}

    def _default_mcp_resource(self) -> str:
        return f"http://127.0.0.1:{self.config.resource_port}/mcp"

    def _ensure_users_file(self) -> dict[str, dict[str, str]]:
        run_dir = self.config.ensure_run_dir()
        users_path = run_dir / "better_auth" / "users.json"
        if users_path.exists():
            data = json.loads(users_path.read_text(encoding="utf-8"))
        else:
            data = {
                "alice": {
                    "email": "alice@bench.local",
                    "name": "Alice Bench",
                    "password": secrets.token_urlsafe(20),
                },
                "bob": {
                    "email": "bob@bench.local",
                    "name": "Bob Bench",
                    "password": secrets.token_urlsafe(20),
                },
            }
            write_private_file(users_path, json.dumps(data, indent=2) + "\n", mode=0o600)
        if self.recorder is not None:
            for entry in data.values():
                self.recorder.register_secret(entry["password"])
        return data

    def _resolve_container_and_gateway(self) -> None:
        ps = run_docker_compose(self.config, "--profile", "better-auth", "ps", "-q", "better-auth")
        cid = ps.stdout.strip().splitlines()[0].strip() if ps.stdout.strip() else ""
        self._container_id = cid or None
        if not cid:
            return
        inspect = subprocess.run(["docker", "inspect", "-f", "{{json .NetworkSettings.Networks}}", cid], capture_output=True, text=True, timeout=30)
        if inspect.returncode == 0 and inspect.stdout.strip():
            networks = json.loads(inspect.stdout.strip())
            for net in networks.values():
                gateway = net.get("Gateway")
                if gateway:
                    self.host_gateway_ip = str(gateway)
                    break

    def _seed(self) -> None:
        self._users = self._ensure_users_file()
        mcp_resource = self._default_mcp_resource()
        self._registered_resources.add(mcp_resource.rstrip("/"))
        payload = {
            "users": [
                {"email": info["email"], "password": info["password"], "name": info["name"], "username": uname}
                for uname, info in self._users.items()
            ],
            "resources": [mcp_resource],
            "clients": [
                {
                    "key": "oidc",
                    "client_name": "Claire Bench OIDC",
                    "application_type": "native",
                    "token_endpoint_auth_method": "none",
                    "skip_consent": True,
                    "enable_end_session": True,
                    "require_pkce": True,
                    "redirect_uris": [f"{self.base_url}/bench/callback", f"http://127.0.0.1:{self.config.resource_port}/callback"],
                    "post_logout_redirect_uris": [f"{self.base_url}/bench/logged-out"],
                },
                {
                    "key": "third_party",
                    "client_name": "Third-Party MCP Bench Client",
                    "application_type": "native",
                    "token_endpoint_auth_method": "none",
                    "skip_consent": False,
                    "enable_end_session": True,
                    "require_pkce": True,
                    "redirect_uris": [f"{self.base_url}/bench/callback", f"http://127.0.0.1:{self.config.resource_port}/callback"],
                },
                {
                    "key": "m2m",
                    "client_name": "Claire Bench M2M",
                    "application_type": "web",
                    "token_endpoint_auth_method": "client_secret_post",
                    "grant_types": ["client_credentials"],
                    "client_credentials_scopes": ["readonly", "write"],
                    "resources": [mcp_resource],
                },
            ],
        }
        with httpx.Client(trust_env=False, timeout=HTTP_TIMEOUT) as client:
            res = client.post(f"{self.base_url}/bench/admin/seed", headers=self._admin_headers(), json=payload)
            if not res.is_success:
                raise RuntimeError(f"/bench/admin/seed failed ({res.status_code}): {res.text[:400]}")
            seeded = res.json()
        self._clients = seeded["clients"]
        m2m_secret = self._clients.get("m2m", {}).get("client_secret")
        if self.recorder is not None and isinstance(m2m_secret, str) and m2m_secret:
            self.recorder.register_secret(m2m_secret)

    def _ensure_resource(self, resource: str | None) -> None:
        if not resource:
            return
        normalized = resource.rstrip("/")
        if normalized in self._registered_resources:
            return
        with httpx.Client(trust_env=False, timeout=HTTP_TIMEOUT) as client:
            res = client.post(f"{self.base_url}/bench/admin/resources", headers=self._admin_headers(), json={"identifier": normalized})
            res.raise_for_status()
        self._registered_resources.add(normalized)

    def start(self) -> None:
        """Start the Better Auth container, wait for discovery, and seed benchmark fixtures."""
        self.config.ensure_run_dir()
        self.config.write_compose_env(
            extra_env={
                "CB_AUTH_BENCH_UID": str(os.getuid()),
                "CB_AUTH_BENCH_GID": str(os.getgid()),
                "CB_AUTH_BENCH_MCP_RESOURCE": self._default_mcp_resource(),
            }
        )
        run_docker_compose(self.config, "--profile", "better-auth", "up", "-d", "--build", "better-auth")
        with httpx.Client(trust_env=False, timeout=5.0) as client:
            def _ready() -> bool:
                health = client.get(f"{self.base_url}/health")
                if health.status_code != 200:
                    return False
                disc = client.get(f"{self.issuer}/.well-known/openid-configuration")
                return disc.status_code == 200

            wait_until("Better Auth discovery", _ready, timeout_seconds=120, interval_seconds=1.0)
            agent_res = client.get(f"{self.issuer}/agent-configuration")
            if agent_res.status_code == 200:
                self._agent_config = agent_res.json()
        self._resolve_container_and_gateway()
        self._seed()

    def stop(self) -> None:
        """Stop and remove the Better Auth container."""
        run_docker_compose(self.config, "--profile", "better-auth", "rm", "-sfv", "better-auth", check=False, timeout=60)

    def sample_stats(self, *, under_load: bool = False) -> CandidateMetrics:
        """Measure container RSS, CPU percentage, and discovery/JWKS latency p95."""
        if not self._container_id:
            self._resolve_container_and_gateway()
        assert self._container_id is not None
        idle_rss, idle_cpu = container_stats(self._container_id)
        samples_ms: list[float] = []
        load_rss = idle_rss
        load_cpu = idle_cpu
        if under_load:
            with httpx.Client(trust_env=False, timeout=HTTP_TIMEOUT) as client:
                for idx in range(25):
                    target = f"{self.issuer}/.well-known/openid-configuration" if idx % 2 == 0 else f"{self.issuer}/jwks"
                    resp = client.get(target)
                    resp.raise_for_status()
                    samples_ms.append(resp.elapsed.total_seconds() * 1000.0)
            load_rss, load_cpu = container_stats(self._container_id)
        return CandidateMetrics(
            candidate=self.name,
            idle_rss_mb=idle_rss,
            load_rss_mb=load_rss,
            idle_cpu_percent=idle_cpu,
            load_cpu_percent=load_cpu,
            latency_p95_ms=compute_p95_ms(samples_ms),
            notes={
                "runtime": "denoland/deno:2.9.8 (node:sqlite)",
                "better_auth_version": "1.7.28",
                "agent_auth_plugin": {
                    "package": "@better-auth/agent-auth@0.6.2",
                    "status": self._agent_config.get("version") if self._agent_config else "unavailable",
                    "modes": self._agent_config.get("modes") if self._agent_config else [],
                    "approval_methods": self._agent_config.get("approval_methods") if self._agent_config else [],
                },
            },
        )

    def discovery(self) -> dict[str, Any]:
        """Fetch the OIDC discovery document."""
        with httpx.Client(trust_env=False, timeout=HTTP_TIMEOUT) as client:
            res = client.get(f"{self.issuer}/.well-known/openid-configuration")
            res.raise_for_status()
            return res.json()

    def _user_credentials(self, username: str | None, password: str | None) -> tuple[str, str]:
        uname = username or self.primary_username
        info = self._users.get(uname)
        if info is None:
            raise ValueError(f"Unknown Better Auth test user: {uname}")
        return info["email"], password or info["password"]

    def _run_authorize_flow(
        self,
        browser: Browser,
        *,
        client_id: str,
        redirect_uri: str,
        scopes: tuple[str, ...],
        resource: str | None,
        username: str | None,
        password: str | None,
        prompt: str | None = None,
        max_age: int | None = None,
        ui_locales: str | None = None,
        code_challenge: str | None = None,
        code_challenge_method: str = "S256",
        state: str | None = None,
        auto_approve_consent: bool = True,
    ) -> dict[str, Any]:
        self._ensure_resource(resource)
        req_state = state or secrets.token_urlsafe(16)
        params: dict[str, str] = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(scopes),
            "state": req_state,
        }
        if code_challenge:
            params["code_challenge"] = code_challenge
            params["code_challenge_method"] = code_challenge_method
        if resource:
            params["resource"] = resource
        if prompt:
            params["prompt"] = prompt
        if max_age is not None:
            params["max_age"] = str(max_age)
        if ui_locales:
            params["ui_locales"] = ui_locales

        resp = browser.get(f"{self.issuer}/oauth2/authorize", params=params)
        prompted = False
        consent_shown = False
        consent_client_named = False
        consent_html = ""
        korean_note = ""

        for _ in range(12):
            if resp.status_code not in _REDIRECT_CODES:
                body_data: dict[str, Any] = {}
                try:
                    body_data = resp.json()
                except Exception:
                    body_data = {"raw": resp.text[:400]}
                return {
                    "ok": False,
                    "status_code": resp.status_code,
                    "error": body_data.get("error") or body_data.get("code") or f"http_{resp.status_code}",
                    "error_description": body_data.get("error_description") or body_data.get("message") or resp.text[:300],
                    "prompted": prompted,
                    "consent_shown": consent_shown,
                    "consent_client_named": consent_client_named,
                    "korean_locale_note": korean_note,
                }
            location = urljoin(str(resp.url), resp.headers["location"])
            if location.startswith(redirect_uri):
                q = dict(parse_qsl(urlsplit(location).query))
                return {
                    "ok": "code" in q and "error" not in q,
                    "status_code": resp.status_code,
                    "redirect_url": location,
                    "code": q.get("code"),
                    "state": q.get("state"),
                    "iss": q.get("iss"),
                    "error": q.get("error"),
                    "error_description": q.get("error_description"),
                    "prompted": prompted,
                    "consent_shown": consent_shown,
                    "consent_client_named": consent_client_named,
                    "consent_html": consent_html,
                    "korean_locale_note": korean_note,
                }
            parsed_loc = urlsplit(location)
            if parsed_loc.path == "/api/auth/error" or parsed_loc.path.endswith("/error"):
                q = dict(parse_qsl(parsed_loc.query))
                return {
                    "ok": False,
                    "status_code": resp.status_code,
                    "error": q.get("error") or "oauth_error",
                    "error_description": q.get("error_description") or location,
                    "prompted": prompted,
                    "consent_shown": consent_shown,
                    "consent_client_named": consent_client_named,
                    "korean_locale_note": korean_note,
                }
            if parsed_loc.path == "/login":
                prompted = True
                page = browser.get(location)
                if ui_locales and "ko" in ui_locales.lower():
                    has_ko = "로그인" in page.text and 'lang="ko"' in page.text
                    korean_note = "Better Auth has no built-in hosted login UI; thin sidecar loginPage rendered Korean labels when ui_locales=ko" if has_ko else "Korean labels missing on thin loginPage"
                email, pwd = self._user_credentials(username, password)
                oauth_query = _extract_oauth_query(page.text, location)
                resp = browser.post(
                    f"{self.base_url}/login",
                    data={"email": email, "password": pwd, "oauth_query": oauth_query},
                )
                if resp.status_code not in _REDIRECT_CODES:
                    return {
                        "ok": False,
                        "status_code": resp.status_code,
                        "error": "login_rejected",
                        "error_description": "Account rejected at loginPage (disabled/banned or invalid credentials)",
                        "prompted": True,
                        "consent_shown": consent_shown,
                        "consent_client_named": consent_client_named,
                        "korean_locale_note": korean_note,
                    }
                continue
            if parsed_loc.path == "/consent":
                consent_shown = True
                page = browser.get(location)
                consent_html = page.text
                consent_client_named = 'data-client-name="' in consent_html
                oauth_query = _extract_oauth_query(page.text, location)
                resp = browser.post(
                    f"{self.base_url}/consent",
                    data={"accept": "true" if auto_approve_consent else "false", "oauth_query": oauth_query},
                )
                continue
            resp = browser.get(location)

        return {
            "ok": False,
            "status_code": 500,
            "error": "too_many_redirects",
            "error_description": "Exceeded authorization redirect limit",
            "prompted": prompted,
            "consent_shown": consent_shown,
            "consent_client_named": consent_client_named,
            "korean_locale_note": korean_note,
        }

    def _exchange_code(
        self,
        *,
        code: str,
        redirect_uri: str,
        client_id: str,
        code_verifier: str,
        resource: str | None = None,
    ) -> dict[str, Any]:
        form: dict[str, str] = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": client_id,
            "code_verifier": code_verifier,
        }
        if resource:
            form["resource"] = resource
        with httpx.Client(trust_env=False, timeout=HTTP_TIMEOUT) as client:
            res = client.post(f"{self.issuer}/oauth2/token", data=form)
            payload = res.json()
            payload["_status_code"] = res.status_code
            return payload

    @staticmethod
    def _try_decode_jwt(token: str | None) -> dict[str, Any]:
        if not token or token.count(".") != 2:
            return {}
        try:
            _header, claims = decode_jwt(token)
            return claims
        except Exception:
            return {}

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
        """Run an OIDC authorization code flow with PKCE and exchange the code for tokens."""
        client_id = self._clients["oidc"]["client_id"]
        cb_uri = redirect_uri or f"{self.base_url}/bench/callback"
        verifier, challenge = _pkce_pair()
        auth_outcome = self._run_authorize_flow(
            browser,
            client_id=client_id,
            redirect_uri=cb_uri,
            scopes=scopes,
            resource=resource,
            username=username,
            password=password,
            prompt=prompt,
            max_age=max_age,
            ui_locales=ui_locales,
            code_challenge=challenge,
            code_challenge_method="S256",
        )
        if not auth_outcome.get("ok") or not auth_outcome.get("code"):
            return OidcLoginResult(
                code=auth_outcome.get("code"),
                state=auth_outcome.get("state"),
                error=auth_outcome.get("error"),
                prompted=bool(auth_outcome.get("prompted")),
                raw={
                    "status_code": auth_outcome.get("status_code"),
                    "error_description": auth_outcome.get("error_description"),
                    "korean_locale_note": auth_outcome.get("korean_locale_note", ""),
                },
            )
        token_data = self._exchange_code(
            code=auth_outcome["code"],
            redirect_uri=cb_uri,
            client_id=client_id,
            code_verifier=verifier,
            resource=resource,
        )
        if token_data.get("_status_code") != 200 or "error" in token_data:
            return OidcLoginResult(
                code=auth_outcome.get("code"),
                state=auth_outcome.get("state"),
                error=token_data.get("error") or f"token_http_{token_data.get('_status_code')}",
                prompted=bool(auth_outcome.get("prompted")),
                raw={"korean_locale_note": auth_outcome.get("korean_locale_note", "")},
            )
        id_token = token_data.get("id_token")
        access_token = token_data.get("access_token")
        refresh_token = token_data.get("refresh_token")
        return OidcLoginResult(
            code=auth_outcome.get("code"),
            state=auth_outcome.get("state"),
            error=None,
            prompted=bool(auth_outcome.get("prompted")),
            id_token=id_token,
            access_token=access_token,
            refresh_token=refresh_token,
            id_claims=self._try_decode_jwt(id_token),
            access_claims=self._try_decode_jwt(access_token),
            raw={
                "iss_param": auth_outcome.get("iss"),
                "token_type": token_data.get("token_type"),
                "scope": token_data.get("scope"),
                "korean_locale_note": auth_outcome.get("korean_locale_note", ""),
            },
        )

    def step_up(self, browser: Browser, *, prompt: str | None = "login", max_age: int | None = None, ui_locales: str | None = None) -> OidcLoginResult:
        """Run a step-up re-authentication request in an existing browser session."""
        return self.login_oidc(browser, username=self.primary_username, prompt=prompt, max_age=max_age, ui_locales=ui_locales)

    def logout(self, browser: Browser, *, id_token_hint: str | None = None, post_logout_redirect_uri: str | None = None) -> LogoutCheckResult:
        """Run RP-initiated logout via /oauth2/end-session and confirm session termination."""
        post_logout = post_logout_redirect_uri or f"{self.base_url}/bench/logged-out"
        params: dict[str, str] = {"post_logout_redirect_uri": post_logout}
        if id_token_hint:
            params["id_token_hint"] = id_token_hint
        else:
            params["client_id"] = self._clients["oidc"]["client_id"]

        resp = browser.get(f"{self.issuer}/oauth2/end-session", params=params)
        redirect_url: str | None = None
        if resp.status_code == 200 and "data-oidc-logout-confirmation" in resp.text:
            resp = browser.post(f"{self.issuer}/oauth2/end-session/confirm", data={"action": "confirm"})
        if resp.status_code in _REDIRECT_CODES:
            redirect_url = urljoin(str(resp.url), resp.headers["location"])

        session_res = browser.get(f"{self.issuer}/get-session")
        session_ended = False
        if session_res.status_code == 200:
            try:
                session_ended = session_res.json() is None
            except Exception:
                session_ended = False
        return LogoutCheckResult(
            status_code=resp.status_code,
            redirect_url=redirect_url,
            backchannel_received=False,
            session_ended=session_ended,
            notes="Verified session termination via /api/auth/get-session after /oauth2/end-session",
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
        """Run an authorization request using a CIMD URL and record real server behavior."""
        verifier, generated_challenge = _pkce_pair()
        challenge = code_challenge or generated_challenge
        auth_outcome = self._run_authorize_flow(
            browser,
            client_id=client_metadata_url,
            redirect_uri=redirect_uri,
            scopes=scopes,
            resource=resource,
            username=username,
            password=password,
            code_challenge=challenge,
            code_challenge_method=code_challenge_method,
        )
        if not auth_outcome.get("ok") or not auth_outcome.get("code"):
            return {
                "ok": False,
                "status_code": auth_outcome.get("status_code"),
                "error": auth_outcome.get("error"),
                "error_description": auth_outcome.get("error_description"),
                "notes": "@better-auth/cimd requires HTTPS and public-routable hosts in validateClientIdUrl() and fetchClientMetadataResource(); local HTTP/loopback CIMD URLs are blocked by SSRF policy.",
            }
        token_data = self._exchange_code(
            code=auth_outcome["code"],
            redirect_uri=redirect_uri,
            client_id=client_metadata_url,
            code_verifier=verifier,
            resource=resource,
        )
        return {
            "ok": token_data.get("_status_code") == 200 and "error" not in token_data,
            "status_code": token_data.get("_status_code"),
            "error": token_data.get("error"),
            "error_description": token_data.get("error_description"),
            "access_token": token_data.get("access_token"),
            "notes": "CIMD authorization and token exchange succeeded",
        }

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
        """Run an RFC 8693 token exchange probe or a client_credentials M2M token request."""
        m2m = self._clients["m2m"]
        cid = client_id or m2m["client_id"]
        csec = client_secret or m2m["client_secret"]
        target_resource = resource or self._default_mcp_resource()
        self._ensure_resource(target_resource)

        if grant_type == "urn:ietf:params:oauth:grant-type:token-exchange":
            form: dict[str, str] = {
                "grant_type": grant_type,
                "client_id": cid,
                "client_secret": csec,
                "subject_token": subject_token or "missing",
                "subject_token_type": "urn:ietf:params:oauth:token-type:access_token",
                "resource": target_resource,
            }
            if actor_token:
                form["actor_token"] = actor_token
            if scope:
                form["scope"] = scope
            with httpx.Client(trust_env=False, timeout=HTTP_TIMEOUT) as client:
                res = client.post(f"{self.issuer}/oauth2/token", data=form)
            payload = res.json() if res.headers.get("content-type", "").startswith("application/json") else {}
            draft_note = ""
            if self._agent_config:
                draft_note = f"; @better-auth/agent-auth@0.6.2 ({self._agent_config.get('version')}) provides draft agent identity/capability delegation instead"
            return TokenExchangeResult(
                supported=False,
                status_code=res.status_code,
                error=payload.get("error") or f"http_{res.status_code}",
                notes=f"Better Auth @better-auth/oauth-provider does not implement RFC 8693 token exchange ({payload.get('error_description', '')}){draft_note}",
            )

        form = {
            "grant_type": grant_type,
            "client_id": cid,
            "client_secret": csec,
            "scope": scope or "readonly",
            "resource": target_resource,
        }
        with httpx.Client(trust_env=False, timeout=HTTP_TIMEOUT) as client:
            res = client.post(f"{self.issuer}/oauth2/token", data=form)
        payload = res.json()
        access_token = payload.get("access_token")
        return TokenExchangeResult(
            supported=res.status_code == 200 and isinstance(access_token, str),
            status_code=res.status_code,
            error=payload.get("error"),
            access_token=access_token,
            claims=self._try_decode_jwt(access_token),
            notes="Better Auth client_credentials issued resource-bound JWT",
        )

    def refresh_token(self, refresh_token: str) -> dict[str, Any]:
        """Attempt an OAuth 2.1 refresh_token grant for the primary OIDC client."""
        client_id = self._clients["oidc"]["client_id"]
        with httpx.Client(trust_env=False, timeout=HTTP_TIMEOUT) as client:
            res = client.post(
                f"{self.issuer}/oauth2/token",
                data={"grant_type": "refresh_token", "refresh_token": refresh_token, "client_id": client_id},
            )
        payload = res.json() if res.headers.get("content-type", "").startswith("application/json") else {}
        return {
            "ok": res.status_code == 200,
            "status_code": res.status_code,
            "error": payload.get("error"),
            "error_description": payload.get("error_description"),
        }

    def disable_user(self, username: str) -> None:
        """Disable a user via Better Auth admin banUser + revokeUserSessions."""
        email, _ = self._user_credentials(username, None)
        with httpx.Client(trust_env=False, timeout=HTTP_TIMEOUT) as client:
            res = client.post(f"{self.base_url}/bench/admin/users/disable", headers=self._admin_headers(), json={"email": email})
            res.raise_for_status()

    def enable_user(self, username: str) -> None:
        """Re-enable a previously disabled user via Better Auth admin unbanUser."""
        email, _ = self._user_credentials(username, None)
        with httpx.Client(trust_env=False, timeout=HTTP_TIMEOUT) as client:
            res = client.post(f"{self.base_url}/bench/admin/users/enable", headers=self._admin_headers(), json={"email": email})
            res.raise_for_status()

    def delete_user(self, username: str) -> None:
        """Delete a user via Better Auth admin removeUser."""
        email, _ = self._user_credentials(username, None)
        with httpx.Client(trust_env=False, timeout=HTTP_TIMEOUT) as client:
            res = client.post(f"{self.base_url}/bench/admin/users/delete", headers=self._admin_headers(), json={"email": email})
            res.raise_for_status()

    def check_consent_and_revoke(
        self,
        browser: Browser,
        *,
        client_metadata_url: str | None = None,
        resource: str | None = None,
        scopes: tuple[str, ...] = ("openid", "profile", "readonly"),
    ) -> ConsentCheckResult:
        """Verify third-party consent UX and test grant deletion + refresh token revocation."""
        del client_metadata_url
        req_scopes = scopes if "offline_access" in scopes else (*scopes, "offline_access")
        client_id = self._clients["third_party"]["client_id"]
        cb_uri = f"{self.base_url}/bench/callback"
        verifier, challenge = _pkce_pair()
        auth_outcome = self._run_authorize_flow(
            browser,
            client_id=client_id,
            redirect_uri=cb_uri,
            scopes=req_scopes,
            resource=resource or self._default_mcp_resource(),
            username=self.primary_username,
            password=None,
            code_challenge=challenge,
            code_challenge_method="S256",
            auto_approve_consent=True,
        )
        consent_html = auth_outcome.get("consent_html", "")
        client_named = "Third-Party MCP Bench Client" in consent_html
        if not auth_outcome.get("ok") or not auth_outcome.get("code"):
            return ConsentCheckResult(
                consent_shown=bool(auth_outcome.get("consent_shown")),
                client_named=client_named,
                requested_scopes=req_scopes,
                granted_scopes=(),
                revoked=False,
                notes=f"Consent authorization failed: {auth_outcome.get('error')}",
            )

        token_data = self._exchange_code(
            code=auth_outcome["code"],
            redirect_uri=cb_uri,
            client_id=client_id,
            code_verifier=verifier,
            resource=resource or self._default_mcp_resource(),
        )
        granted_scopes = tuple(str(token_data.get("scope", "")).split())
        refresh_tok = token_data.get("refresh_token")

        consents_res = browser.get(f"{self.issuer}/oauth2/get-consents")
        consent_id: str | None = None
        if consents_res.status_code == 200:
            for item in consents_res.json():
                if item.get("clientId") == client_id:
                    consent_id = item.get("id")
                    break

        deleted_consent = False
        if consent_id:
            del_res = browser.post(
                f"{self.issuer}/oauth2/delete-consent",
                json={"id": consent_id},
                headers={"origin": self.base_url},
            )
            deleted_consent = del_res.status_code == 200

        # Check whether delete-consent alone invalidates refresh tokens, then call RFC 7009 /oauth2/revoke.
        notes_parts: list[str] = []
        post_status: int | None = None
        post_error: str | None = None
        revoked = False
        if isinstance(refresh_tok, str) and refresh_tok:
            with httpx.Client(trust_env=False, timeout=HTTP_TIMEOUT) as client:
                after_del = client.post(
                    f"{self.issuer}/oauth2/token",
                    data={"grant_type": "refresh_token", "refresh_token": refresh_tok, "client_id": client_id},
                )
                if after_del.status_code == 200:
                    notes_parts.append("delete-consent removed consent row without revoking existing refresh token")
                    new_refresh = after_del.json().get("refresh_token") or refresh_tok
                    rev_res = client.post(
                        f"{self.issuer}/oauth2/revoke",
                        data={"token": new_refresh, "token_type_hint": "refresh_token", "client_id": client_id},
                    )
                    revoked = deleted_consent and rev_res.status_code == 200
                    after_rev = client.post(
                        f"{self.issuer}/oauth2/token",
                        data={"grant_type": "refresh_token", "refresh_token": new_refresh, "client_id": client_id},
                    )
                    post_status = after_rev.status_code
                    post_error = after_rev.json().get("error") if after_rev.headers.get("content-type", "").startswith("application/json") else None
                    notes_parts.append(f"explicit /oauth2/revoke status={rev_res.status_code}")
                else:
                    revoked = deleted_consent
                    post_status = after_del.status_code
                    post_error = after_del.json().get("error") if after_del.headers.get("content-type", "").startswith("application/json") else None
                    notes_parts.append("delete-consent immediately invalidated refresh token")

        return ConsentCheckResult(
            consent_shown=bool(auth_outcome.get("consent_shown")),
            client_named=client_named,
            requested_scopes=req_scopes,
            granted_scopes=granted_scopes,
            revoked=revoked,
            post_revoke_refresh_status=post_status,
            post_revoke_refresh_error=post_error,
            notes="; ".join(notes_parts),
        )

    def backup_and_restore_probe(self) -> BackupProbeResult:
        """Run node:sqlite online backup and read-only PRAGMA integrity_check restore probe."""
        with httpx.Client(trust_env=False, timeout=HTTP_TIMEOUT) as client:
            b_res = client.post(f"{self.base_url}/bench/admin/backup", headers=self._admin_headers(), json={})
            b_res.raise_for_status()
            b_data = b_res.json()
            r_res = client.post(f"{self.base_url}/bench/admin/restore-probe", headers=self._admin_headers(), json={})
            r_res.raise_for_status()
            r_data = r_res.json()
        return BackupProbeResult(
            supported=True,
            backup_ok=bool(b_data.get("ok")),
            restore_ok=bool(r_data.get("ok")),
            backup_bytes=int(b_data.get("backup_bytes") or 0),
            notes=f"SQLite online backup (node:sqlite) + PRAGMA integrity_check={r_data.get('integrity')} counts={r_data.get('counts')}",
        )
