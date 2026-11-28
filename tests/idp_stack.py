"""Development test only: a real Keycloak and a real Authentik in Docker, with login drivers that need no browser (EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md Section 12.6, unit XI7).

The module writes a Keycloak realm import and an Authentik blueprint to a run directory, starts ``tests/idp_stack/docker-compose.yml``, and waits until each IdP answers its discovery document. All secrets are random for each start and stay in the run directory (mode 0700). No function calls a public server.

Each IdP has the confidential client ``claire`` (authorization code flow, PKCE S256, ``client_secret_post``), the group ``claire-users``, and the users ``alice`` (in the group) and ``bob``. The scopes are ``openid email profile offline_access``. The claim ``groups`` is in the ID token.

Addresses
---------
- The issuers listen on ``127.0.0.1`` on free ports. A test on the host and the IdP use the same issuer URL.
- A container reaches the host through ``host.docker.internal`` (``host-gateway``). On Docker Engine in WSL2 this name is the address of the default bridge (``IdpStack.host_gateway_ip``, usually ``172.17.0.1``). A listener on ``127.0.0.1`` only does NOT get these requests. The relying party must listen on ``0.0.0.0`` or on the gateway address, or the test uses ``forward_gateway_port(stack.host_gateway_ip, port)``, which sends the connections of the gateway address to ``127.0.0.1``.

Start and stop
--------------
- ``docker_available()``: true when a Docker daemon answers.
- ``free_port()``: a port that is free on all addresses of the host.
- ``RelyingParty``: the three URLs that the IdP must know (redirect, post-logout redirect, back-channel logout) and the Keycloak option "back-channel logout session required".
- ``claire_relying_party(origin, entry_id)``: the ``RelyingParty`` of a Claire server for one IdP entry.
- ``container_url(url)``: the same URL with the host name ``host.docker.internal``.
- ``start(keycloak=..., authentik=...)``: start the IdPs that get a ``RelyingParty``; returns ``IdpStack``. A failure removes the containers.
- ``load(run_dir)``: the ``IdpStack`` of a stack that runs.
- ``stop(run_dir, project)``: remove the containers, the networks, the volumes, and the run directory. ``leftovers(project)``: the Docker objects of the project that are still there.
- ``forward_gateway_port(gateway_ip, port)``: context manager, see "Addresses".

``IdpStack``: ``keycloak`` and ``authentik`` (``None`` when not started), ``idps`` (the started IdPs by name), ``host_gateway_ip``, ``container_can_connect(port)`` (can an IdP container reach a listener of the host?), ``compose(...)``, ``logs(service)``.

One IdP (``Keycloak`` and ``Authentik`` have the same interface)
---------------------------------------------------------------
- Data: ``name``, ``base_url``, ``issuer``, ``client_id``, ``client_secret``, ``scopes``, ``users`` (``UserLogin`` by user name), ``relying_party``, ``discovery_url``, ``discovery()``.
- ``new_browser()``: a ``Browser``. It keeps the IdP session cookies, thus a second ``login`` with the same object is single sign-on.
- ``login(browser, authorization_url, username=None, password=None)``: follow an authorization request (the ``Location`` of Claire ``GET /auth/oidc/{id}/start``) and return ``LoginResult``: ``url`` (the redirect to the relying party), ``code``, ``state``, ``error``, ``params``, ``prompted`` (the IdP asked for the password). ``CredentialsNeeded`` when the IdP asks and no user name is given. ``LoginFailed`` when the IdP refuses the credentials or shows an error.
- ``logout(browser, id_token_hint=..., post_logout_redirect_uri=..., client_id=..., state=..., confirm=True)``: RP-initiated logout through the end-session endpoint; returns ``LogoutResult``: ``url`` (the redirect to the relying party, or ``None``), ``confirmation`` (the IdP showed a confirmation page), ``page``.
- Administrator operations: ``list_users()``, ``user(username)``, ``disable_user(username)``, ``enable_user(username)``, ``delete_user(username)``, ``create_user(username, password, groups=())``, ``list_sessions(username)``, ``end_session(session_id)`` (administrator logout of one session), ``end_sessions(username)`` (administrator logout of all sessions), ``set_relying_party(relying_party)``, ``set_backchannel_logout(url, ...)``.
- Keycloak only: ``list_offline_sessions(username)``, ``end_session(session_id, offline=True)``, ``set_backchannel_logout(url, session_required)``, ``set_realm(**fields)``, ``realm()``.
- Authentik only: ``provider()``, ``patch_provider(**fields)``, ``sub_mode``, ``login_stage()``, ``patch_login_stage(**fields)``, ``list_refresh_tokens(username)``.

``decode_jwt(token)`` returns the header and the claims of a JWT without a signature check.

Behavior of the pinned releases that a test must know (measured; ``tests/test_idp_stack_selfcheck.py`` asserts each item)
--------------------------------------------------------------------------------------------------------------------
- Keycloak sets the attribute Secure on its cookies also over http. ``Browser`` sends them to the loopback address, as a real browser does.
- Keycloak: when the first authorization of a browser session asks for ``offline_access``, Keycloak keeps only the offline session. The next authorization asks for the password again, and a logout sends no logout token. For single sign-on and logout tokens, sign in first without ``offline_access``, then again with it.
- Keycloak: ``end_sessions`` (the administrator action "Sign out") also sets the not-before time of the user. Each refresh token from before that second, the offline token too, then gets ``invalid_grant`` ("Stale token"). ``end_session`` and ``logout`` do not have this effect.
- Keycloak compares token times in full seconds. Wait more than one second between a sign-in and an administrator operation, or the effect on the token does not show.
- Keycloak sends no logout token when a user is disabled or deleted. Authentik sends one for each access token of the browser session that is not expired (thus none after the access token life of one hour, and two or more after a refresh).
- Authentik obeys ``prompt=login`` only one time in a browser session and ignores ``max_age=0``. It obeys ``max_age=1`` (or more) each time. A re-authentication gives the browser session a new ``sid`` and sends a logout token for the old ``sid``.
- Authentik: ``logout`` with ``id_token_hint`` redirects and sends a logout token, but the browser session at Authentik stays (the next authorization is single sign-on).
- Authentik deletes the refresh tokens of a user at disable. After enable, a new sign-in is necessary. Keycloak accepts the old offline token again.
- The offline grant: the refresh token of the two IdPs has an idle time of 30 days, and each refresh starts this time again. Keycloak does not enforce a rotation (a used offline token stays valid). Authentik rotates at each refresh and refuses the used token at once with ``invalid_grant``; this use does not revoke the new token. Thus at Authentik, a refresh whose answer the relying party loses, or two refreshes with the same token, give ``invalid_grant`` for a person who is active.
- The back-channel logout POST has the ``Host`` header ``host.docker.internal:<port>`` (the host and the port of the back-channel logout URL), the content type ``application/x-www-form-urlencoded``, and the one field ``logout_token``.
- Do not put the run directory below ``/tmp/pytest-of-*`` when other processes clean that folder: the containers mount the run directory for the full run.

Automatic tests: ``tests/test_idp_stack_selfcheck.py`` (set ``CB_IDP_TEST=1``). ``CB_IDP_KEYCLOAK_IMAGE``, ``CB_IDP_AUTHENTIK_IMAGE``, and ``CB_IDP_POSTGRES_IMAGE`` select different images.
Manual work::

    python -m tests.idp_stack up --origin http://127.0.0.1:8000   # start the stack for a Claire server on this origin and show the connection data
    python -m tests.idp_stack info                                # show the connection data again
    python -m tests.idp_stack down                                # stop the stack and delete the run directory
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import html
import io
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tarfile
import threading
import time
from collections.abc import Generator
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit, urlunsplit

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "tests" / "idp_stack"
COMPOSE_FILE = DATA_DIR / "docker-compose.yml"
KEYCLOAK_REALM_TEMPLATE = DATA_DIR / "keycloak-realm.json"
AUTHENTIK_BLUEPRINT_TEMPLATE = DATA_DIR / "authentik-blueprint.yaml"
DEFAULT_RUN_DIR = REPO_ROOT / ".dev" / "idp-test"
DEFAULT_PROJECT = "claire-idp-test"
STATE_FILE = "stack.json"

# Pins: the latest stable releases on 2026-11-29 (the registry tag lists were read on that date; Authentik 2026.11.0 was a release candidate). PostgreSQL 16 is the version of the official Authentik compose file of this release; that file has no Redis.
PINNED_ON = "2026-11-29"
KEYCLOAK_IMAGE = "quay.io/keycloak/keycloak:26.8.2"
AUTHENTIK_IMAGE = "ghcr.io/goauthentik/server:2026.8.7"
POSTGRES_IMAGE = "docker.io/library/postgres:16-alpine"

CLIENT_ID = "claire"
GROUP = "claire-users"
SCOPES = ("openid", "email", "profile", "offline_access")
KEYCLOAK_REALM = "claire"
AUTHENTIK_SLUG = "claire"
AUTHENTIK_BLUEPRINT_PATH = "/blueprints/.claire/claire.yaml"
CONTAINER_HOST = "host.docker.internal"
HTTP_TIMEOUT = 30.0
_REDIRECTS = (301, 302, 303, 307, 308)
_MAX_STEPS = 40


class IdpStackError(RuntimeError):
    pass


class CredentialsNeeded(IdpStackError):
    """The IdP asks for the credentials, and the caller gave no user name."""


class LoginFailed(IdpStackError):
    """The IdP refused the credentials or showed an error page."""


# --- Data ---------------------------------------------------------------------


@dataclass
class RelyingParty:
    """The URLs of the relying party that an IdP must know. ``redirect_uri`` and ``post_logout_redirect_uri`` are for the browser on the host. ``backchannel_logout_url`` is for the IdP container, thus its host is ``host.docker.internal`` (an empty string: no back-channel logout). ``backchannel_session_required`` is the Keycloak client option "back-channel logout session required"."""

    redirect_uri: str
    post_logout_redirect_uri: str
    backchannel_logout_url: str = ""
    backchannel_session_required: bool = True


@dataclass
class UserLogin:
    username: str
    password: str = field(repr=False)
    email: str = ""


@dataclass
class IdpUser:
    """One user as the administrator API of the IdP shows it. ``id`` is the internal identifier of the IdP (not always the ``sub`` claim)."""

    id: str
    username: str
    email: str
    enabled: bool


@dataclass
class LoginResult:
    url: str
    prompted: bool

    @property
    def params(self) -> dict[str, str]:
        return dict(parse_qsl(urlsplit(self.url).query))

    @property
    def code(self) -> str | None:
        return self.params.get("code")

    @property
    def state(self) -> str | None:
        return self.params.get("state")

    @property
    def error(self) -> str | None:
        return self.params.get("error")


@dataclass
class LogoutResult:
    """``url`` is the redirect to the relying party, or ``None`` when the IdP stayed on its own page (``page`` has the text or the component name of that page)."""

    url: str | None
    confirmation: bool
    page: str = ""

    @property
    def params(self) -> dict[str, str]:
        return dict(parse_qsl(urlsplit(self.url or "").query))


def claire_relying_party(origin: str, entry_id: str, *, session_required: bool = True) -> RelyingParty:
    """The URLs of a Claire server on ``origin`` (for example ``http://127.0.0.1:8000``) for the IdP entry ``entry_id`` (design Section 12.2 and XA8)."""
    origin = origin.rstrip("/")
    return RelyingParty(redirect_uri=f"{origin}/auth/oidc/{entry_id}/callback", post_logout_redirect_uri=f"{origin}/login", backchannel_logout_url=container_url(f"{origin}/auth/oidc/{entry_id}/backchannel-logout"), backchannel_session_required=session_required)


def container_url(url: str) -> str:
    """The same URL as a container sees it: the host name becomes ``host.docker.internal``."""
    parts = urlsplit(url)
    return urlunsplit(parts._replace(netloc=f"{CONTAINER_HOST}:{parts.port}" if parts.port else CONTAINER_HOST))


def decode_jwt(token: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """The header and the claims of a JWT. The function does not check the signature."""
    header, payload, _signature = token.split(".")
    return tuple(json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))) for part in (header, payload))  # type: ignore[return-value]


def free_port() -> int:
    """A port that is free on all addresses of the host at this moment."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("0.0.0.0", 0))
        return sock.getsockname()[1]


def docker_available() -> bool:
    docker = shutil.which("docker")
    if docker is None:
        return False
    return subprocess.run([docker, "info"], capture_output=True, timeout=30).returncode == 0


# --- Browser ------------------------------------------------------------------


class Browser:
    """One browser profile without a rendering engine: a cookie jar and an HTTP client that does not follow redirects. Keep the object to keep the IdP session."""

    def __init__(self) -> None:
        self._client = httpx.Client(timeout=HTTP_TIMEOUT, follow_redirects=False)

    def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        response = self._client.request(method, url, **kwargs)
        # A browser sends a cookie with the attribute Secure to a loopback address over http. The cookie jar of Python does not. Keycloak sets Secure on each cookie.
        for cookie in self._client.cookies.jar:
            cookie.secure = False
        return response

    def get(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("POST", url, **kwargs)

    def cookie(self, name: str) -> str | None:
        return next((cookie.value for cookie in self._client.cookies.jar if cookie.name == name), None)

    def cookie_names(self) -> list[str]:
        return sorted(cookie.name for cookie in self._client.cookies.jar)

    def clear(self) -> None:
        """Delete all cookies (the browser forgets the IdP session; the IdP keeps it)."""
        self._client.cookies.jar.clear()

    def close(self) -> None:
        self._client.close()


def _page_text(body: str, limit: int = 400) -> str:
    body = re.sub(r"<(script|style)\b.*?</\1>", " ", body, flags=re.S | re.I)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", body))).strip()[:limit]


def _form(body: str, marker: str) -> tuple[str, dict[str, str]] | None:
    """The action URL and the hidden fields of the first HTML form whose start tag contains ``marker``."""
    for match in re.finditer(r"<form\b[^>]*>", body, flags=re.I):
        tag = match.group(0)
        if marker not in tag:
            continue
        action = re.search(r'\baction="([^"]*)"', tag)
        if action is None:
            continue
        end = body.find("</form>", match.end())
        inner = body[match.end() : end if end != -1 else len(body)]
        hidden = {}
        for field_tag in re.findall(r"<input\b[^>]*>", inner, flags=re.I):
            if re.search(r'\btype="hidden"', field_tag):
                name, value = re.search(r'\bname="([^"]*)"', field_tag), re.search(r'\bvalue="([^"]*)"', field_tag)
                if name:
                    hidden[name.group(1)] = html.unescape(value.group(1)) if value else ""
        return html.unescape(action.group(1)), hidden
    return None


# --- IdPs ---------------------------------------------------------------------


@dataclass
class Idp:
    """The common data and the common operations of one IdP."""

    base_url: str
    issuer: str
    client_secret: str = field(repr=False)
    admin_secret: str = field(repr=False)
    users: dict[str, UserLogin] = field(repr=False)
    relying_party: RelyingParty
    client_id: str = CLIENT_ID
    scopes: tuple[str, ...] = SCOPES
    name = ""

    @property
    def discovery_url(self) -> str:
        return self.issuer.rstrip("/") + "/.well-known/openid-configuration"

    def discovery(self) -> dict[str, Any]:
        response = httpx.get(self.discovery_url, timeout=HTTP_TIMEOUT)
        response.raise_for_status()
        return response.json()

    def new_browser(self) -> Browser:
        return Browser()

    def _external(self, url: str) -> bool:
        return not url.startswith(self.base_url + "/")

    def user(self, username: str) -> IdpUser | None:
        return next((user for user in self.list_users() if user.username == username), None)

    def _user_id(self, username: str) -> str:
        user = self.user(username)
        if user is None:
            raise IdpStackError(f"{self.name}: the user {username} is not there")
        return user.id

    # The interface that each IdP has.

    def login(self, browser: Browser, authorization_url: str, username: str | None = None, password: str | None = None) -> LoginResult:
        raise NotImplementedError

    def logout(self, browser: Browser, *, id_token_hint: str | None = None, post_logout_redirect_uri: str | None = None, client_id: str | None = None, state: str | None = None, confirm: bool = True) -> LogoutResult:
        raise NotImplementedError

    def list_users(self) -> list[IdpUser]:
        raise NotImplementedError

    def disable_user(self, username: str) -> None:
        raise NotImplementedError

    def enable_user(self, username: str) -> None:
        raise NotImplementedError

    def delete_user(self, username: str) -> None:
        raise NotImplementedError

    def create_user(self, username: str, password: str, groups: tuple[str, ...] = ()) -> IdpUser:
        raise NotImplementedError

    def list_sessions(self, username: str) -> list[str]:
        raise NotImplementedError

    def end_session(self, session_id: str) -> None:
        raise NotImplementedError

    def end_sessions(self, username: str) -> None:
        raise NotImplementedError

    def set_relying_party(self, relying_party: RelyingParty) -> None:
        raise NotImplementedError

    def set_backchannel_logout(self, url: str) -> None:
        raise NotImplementedError

    def _created(self, username: str) -> IdpUser:
        user = self.user(username)
        if user is None:
            raise IdpStackError(f"{self.name}: the new user {username} is not in the user list")
        return user


@dataclass
class Keycloak(Idp):
    name = "keycloak"
    _token: str = field(default="", repr=False)
    _token_expires: float = field(default=0.0, repr=False)

    # Login driver: the HTML forms of the Keycloak login theme.

    def login(self, browser: Browser, authorization_url: str, username: str | None = None, password: str | None = None) -> LoginResult:
        response, prompted = browser.get(authorization_url), False
        for _ in range(_MAX_STEPS):
            if response.status_code in _REDIRECTS:
                target = urljoin(str(response.url), response.headers["location"])
                if self._external(target):
                    return LoginResult(url=target, prompted=prompted)
                response = browser.get(target)
                continue
            form = _form(response.text, 'id="kc-form-login"') if response.status_code == 200 else None
            if form is None:
                raise LoginFailed(f"keycloak: HTTP {response.status_code}: {_page_text(response.text)}")
            if prompted:
                raise LoginFailed(f"keycloak: the login form came again: {_page_text(response.text)}")
            if username is None:
                raise CredentialsNeeded("keycloak asks for the credentials")
            prompted = True
            response = browser.post(urljoin(str(response.url), form[0]), data={**form[1], "username": username, "password": password or "", "credentialId": ""})
        raise IdpStackError("keycloak: too many steps in the login")

    def logout(self, browser: Browser, *, id_token_hint: str | None = None, post_logout_redirect_uri: str | None = None, client_id: str | None = None, state: str | None = None, confirm: bool = True) -> LogoutResult:
        query = {key: value for key, value in {"id_token_hint": id_token_hint, "post_logout_redirect_uri": post_logout_redirect_uri, "client_id": client_id, "state": state}.items() if value is not None}
        response, confirmation = browser.get(self.discovery()["end_session_endpoint"] + ("?" + urlencode(query) if query else "")), False
        for _ in range(_MAX_STEPS):
            if response.status_code in _REDIRECTS:
                target = urljoin(str(response.url), response.headers["location"])
                if self._external(target):
                    return LogoutResult(url=target, confirmation=confirmation)
                response = browser.get(target)
                continue
            form = _form(response.text, "logout-confirm") if response.status_code == 200 else None
            if form is None or confirmation:
                return LogoutResult(url=None, confirmation=confirmation, page=f"HTTP {response.status_code}: {_page_text(response.text)}")
            confirmation = True
            if not confirm:
                return LogoutResult(url=None, confirmation=True, page=_page_text(response.text))
            response = browser.post(urljoin(str(response.url), form[0]), data={**form[1], "confirmLogout": "Logout"})
        raise IdpStackError("keycloak: too many steps in the logout")

    # Administrator operations: the Admin REST API with a token of the bootstrap administrator.

    def _admin(self, method: str, path: str, *, realm_path: bool = True, **kwargs: Any) -> httpx.Response:
        if self._token_expires < time.time():
            response = httpx.post(f"{self.base_url}/realms/master/protocol/openid-connect/token", data={"grant_type": "password", "client_id": "admin-cli", "username": "admin", "password": self.admin_secret}, timeout=HTTP_TIMEOUT)
            response.raise_for_status()
            data = response.json()
            self._token, self._token_expires = data["access_token"], time.time() + data["expires_in"] - 15
        response = httpx.request(method, f"{self.base_url}/admin/realms/{KEYCLOAK_REALM}{path if realm_path else ''}", headers={"Authorization": f"Bearer {self._token}"}, timeout=HTTP_TIMEOUT, **kwargs)
        if response.status_code >= 400:
            raise IdpStackError(f"keycloak: {method} {path} gave HTTP {response.status_code}: {response.text[:300]}")
        return response

    def list_users(self) -> list[IdpUser]:
        return [IdpUser(id=item["id"], username=item["username"], email=item.get("email", ""), enabled=item["enabled"]) for item in self._admin("GET", "/users", params={"max": 1000}).json()]

    def disable_user(self, username: str) -> None:
        self._admin("PUT", f"/users/{self._user_id(username)}", json={"enabled": False})

    def enable_user(self, username: str) -> None:
        self._admin("PUT", f"/users/{self._user_id(username)}", json={"enabled": True})

    def delete_user(self, username: str) -> None:
        self._admin("DELETE", f"/users/{self._user_id(username)}")
        self.users.pop(username, None)

    def create_user(self, username: str, password: str, groups: tuple[str, ...] = ()) -> IdpUser:
        """Make a user. The user gets the default roles of the realm, which include ``offline_access``. A user that was deleted and made again has a new ``sub``."""
        login = UserLogin(username=username, password=password, email=f"{username}@idp.test")
        self._admin("POST", "/users", json={"username": username, "enabled": True, "email": login.email, "emailVerified": True, "firstName": username.capitalize(), "lastName": "Tester", "credentials": [{"type": "password", "value": password, "temporary": False}], "groups": [f"/{group}" for group in groups]})
        self.users[username] = login
        return self._created(username)

    def list_sessions(self, username: str) -> list[str]:
        """The identifiers of the online sessions of the user (the ``sid`` claim)."""
        return [item["id"] for item in self._admin("GET", f"/users/{self._user_id(username)}/sessions").json()]

    def list_offline_sessions(self, username: str) -> list[str]:
        return [item["id"] for item in self._admin("GET", f"/users/{self._user_id(username)}/offline-sessions/{self._client()['id']}").json()]

    def end_session(self, session_id: str, *, offline: bool = False) -> None:
        """Administrator logout of one session. ``offline=True`` removes an offline session (this revokes the offline token)."""
        self._admin("DELETE", f"/sessions/{session_id}", params={"isOffline": "true" if offline else "false"})

    def end_sessions(self, username: str) -> None:
        """Administrator logout of all sessions of the user (the action "Sign out" of the user in the console)."""
        self._admin("POST", f"/users/{self._user_id(username)}/logout")

    def _client(self) -> dict[str, Any]:
        return self._admin("GET", "/clients", params={"clientId": self.client_id}).json()[0]

    def set_relying_party(self, relying_party: RelyingParty) -> None:
        client = self._client()
        client["redirectUris"] = [relying_party.redirect_uri]
        client["attributes"].update({"post.logout.redirect.uris": relying_party.post_logout_redirect_uri, "backchannel.logout.url": relying_party.backchannel_logout_url, "backchannel.logout.session.required": "true" if relying_party.backchannel_session_required else "false"})
        self._admin("PUT", f"/clients/{client['id']}", json=client)
        self.relying_party = relying_party

    def set_backchannel_logout(self, url: str, session_required: bool = True) -> None:
        self.set_relying_party(RelyingParty(redirect_uri=self.relying_party.redirect_uri, post_logout_redirect_uri=self.relying_party.post_logout_redirect_uri, backchannel_logout_url=url, backchannel_session_required=session_required))

    def realm(self) -> dict[str, Any]:
        return self._admin("GET", "", realm_path=True).json()

    def set_realm(self, **fields: Any) -> None:
        """Change fields of the realm, for example ``ssoSessionMaxLifespan=5``."""
        self._admin("PUT", "", json=fields)


@dataclass
class Authentik(Idp):
    name = "authentik"
    sub_mode: str = "hashed_user_id"

    # Login driver: the flow executor API, as the Authentik web interface uses it.

    def _run(self, browser: Browser, response: httpx.Response, username: str | None, password: str | None) -> tuple[str | None, bool, str]:
        """Follow redirects and flow challenges. Returns the URL outside Authentik (or ``None``), "the IdP asked for credentials", and the name of the last page or component."""
        prompted = False
        for _ in range(_MAX_STEPS):
            url = str(response.url)
            parts = urlsplit(url)
            if response.status_code in _REDIRECTS:
                target = urljoin(url, response.headers["location"])
                if self._external(target):
                    return target, prompted, ""
                response = browser.get(target)
                continue
            if response.status_code != 200:
                raise LoginFailed(f"authentik: HTTP {response.status_code} on {parts.path}: {_page_text(response.text)}")
            if parts.path.startswith("/if/flow/"):
                # The page of the web interface. Its script calls the executor with the query of the page.
                response = browser.get(f"{self.base_url}/api/v3/flows/executor/{parts.path.split('/')[3]}/?query={quote(parts.query)}")
                continue
            if not parts.path.startswith("/api/v3/flows/executor/"):
                return None, prompted, parts.path
            challenge = response.json()
            component = challenge.get("component", "")
            if challenge.get("response_errors"):
                raise LoginFailed(f"authentik: {component}: {json.dumps(challenge['response_errors'])[:300]}")
            if component == "xak-flow-redirect":
                target = urljoin(self.base_url + "/", challenge["to"])
                if self._external(target):
                    return target, prompted, ""
                response = browser.get(target)
                continue
            if component in ("ak-stage-identification", "ak-stage-password"):
                if username is None:
                    raise CredentialsNeeded(f"authentik asks for the credentials ({component})")
                prompted = True
                answer = {"component": component, "uid_field": username} if component == "ak-stage-identification" else {"component": component, "password": password or ""}
                if component == "ak-stage-identification" and challenge.get("password_fields"):
                    answer["password"] = password or ""
                # A browser with a session must send the CSRF token of the cookie.
                csrf = browser.cookie("authentik_csrf")
                response = browser.post(url, json=answer, headers={"X-authentik-CSRF": csrf} if csrf else {})
                continue
            if component in ("ak-stage-access-denied", "ak-stage-flow-error"):
                raise LoginFailed(f"authentik: {component}: {challenge.get('error_message') or challenge.get('error') or ''}")
            return None, prompted, component
        raise IdpStackError("authentik: too many steps in the flow")

    def login(self, browser: Browser, authorization_url: str, username: str | None = None, password: str | None = None) -> LoginResult:
        url, prompted, page = self._run(browser, browser.get(authorization_url), username, password)
        if url is None:
            raise LoginFailed(f"authentik: the flow stopped at {page}")
        return LoginResult(url=url, prompted=prompted)

    def logout(self, browser: Browser, *, id_token_hint: str | None = None, post_logout_redirect_uri: str | None = None, client_id: str | None = None, state: str | None = None, confirm: bool = True) -> LogoutResult:
        """``confirm`` has no function for Authentik: the flow shows no confirmation form that the driver can answer."""
        query = {key: value for key, value in {"id_token_hint": id_token_hint, "post_logout_redirect_uri": post_logout_redirect_uri, "client_id": client_id, "state": state}.items() if value is not None}
        try:
            url, _prompted, page = self._run(browser, browser.get(self.discovery()["end_session_endpoint"] + ("?" + urlencode(query) if query else "")), None, None)
        except LoginFailed as exc:
            return LogoutResult(url=None, confirmation=False, page=str(exc))
        return LogoutResult(url=url, confirmation=False, page=page)

    # Administrator operations: the API with the bootstrap token.

    def _api(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        response = httpx.request(method, f"{self.base_url}/api/v3{path}", headers={"Authorization": f"Bearer {self.admin_secret}"}, timeout=HTTP_TIMEOUT, **kwargs)
        if response.status_code >= 400:
            raise IdpStackError(f"authentik: {method} {path} gave HTTP {response.status_code}: {response.text[:300]}")
        return response

    def list_users(self) -> list[IdpUser]:
        """The users of the type ``internal`` (the bootstrap administrator ``akadmin`` is one of them)."""
        items = self._api("GET", "/core/users/", params={"type": "internal", "page_size": 1000}).json()["results"]
        return [IdpUser(id=str(item["pk"]), username=item["username"], email=item.get("email", ""), enabled=item["is_active"]) for item in items]

    def disable_user(self, username: str) -> None:
        self._api("PATCH", f"/core/users/{self._user_id(username)}/", json={"is_active": False})

    def enable_user(self, username: str) -> None:
        self._api("PATCH", f"/core/users/{self._user_id(username)}/", json={"is_active": True})

    def delete_user(self, username: str) -> None:
        self._api("DELETE", f"/core/users/{self._user_id(username)}/")
        self.users.pop(username, None)

    def create_user(self, username: str, password: str, groups: tuple[str, ...] = ()) -> IdpUser:
        """Make a user. A user that was deleted and made again has a new ``sub``."""
        login = UserLogin(username=username, password=password, email=f"{username}@idp.test")
        group_ids = [self._api("GET", "/core/groups/", params={"name": group}).json()["results"][0]["pk"] for group in groups]
        created = self._api("POST", "/core/users/", json={"username": username, "name": f"{username.capitalize()} Tester", "email": login.email, "is_active": True, "type": "internal", "groups": group_ids}).json()
        self._api("POST", f"/core/users/{created['pk']}/set_password/", json={"password": password})
        self.users[username] = login
        return self._created(username)

    def list_sessions(self, username: str) -> list[str]:
        """The identifiers (UUID) of the browser sessions of the user. They are not the ``sid`` claim."""
        return [item["uuid"] for item in self._api("GET", "/core/authenticated_sessions/", params={"user__username": username, "page_size": 1000}).json()["results"]]

    def end_session(self, session_id: str) -> None:
        """Administrator logout of one session."""
        self._api("DELETE", f"/core/authenticated_sessions/{session_id}/")

    def end_sessions(self, username: str) -> None:
        """Administrator logout of all sessions of the user."""
        self._api("DELETE", "/core/authenticated_sessions/bulk_delete/", params={"user_pks": self._user_id(username)})

    def list_refresh_tokens(self, username: str) -> list[dict[str, Any]]:
        """The refresh tokens that Authentik keeps for the user: ``expires`` (ISO time), ``is_expired``, ``revoked``, and ``scope`` of each. The token text is not in the answer. A refresh keeps the used token in this list with ``revoked`` true."""
        items = self._api("GET", "/oauth2/refresh_tokens/", params={"user": self._user_id(username), "page_size": 1000}).json()["results"]
        return [{"expires": item["expires"], "is_expired": item["is_expired"], "revoked": item["revoked"], "scope": item["scope"]} for item in items]

    def provider(self) -> dict[str, Any]:
        return next(item for item in self._api("GET", "/providers/oauth2/", params={"page_size": 100}).json()["results"] if item["client_id"] == self.client_id)

    def patch_provider(self, **fields: Any) -> dict[str, Any]:
        """Change fields of the OAuth2 provider, for example ``signing_key=None`` or ``sub_mode="user_uuid"``."""
        return self._api("PATCH", f"/providers/oauth2/{self.provider()['pk']}/", json=fields).json()

    def set_relying_party(self, relying_party: RelyingParty) -> None:
        self.patch_provider(redirect_uris=_authentik_redirect_uris(relying_party), logout_uri=relying_party.backchannel_logout_url, logout_method="backchannel")
        self.relying_party = relying_party

    def set_backchannel_logout(self, url: str) -> None:
        """Authentik has no "session required" option: the logout token has ``sid`` when Authentik knows the session."""
        self.set_relying_party(RelyingParty(redirect_uri=self.relying_party.redirect_uri, post_logout_redirect_uri=self.relying_party.post_logout_redirect_uri, backchannel_logout_url=url))

    def login_stage(self) -> dict[str, Any]:
        """The user login stage of the default authentication flow (it has ``session_duration``)."""
        return next(item for item in self._api("GET", "/stages/user_login/", params={"page_size": 100}).json()["results"] if item["name"] == "default-authentication-login")

    def patch_login_stage(self, **fields: Any) -> dict[str, Any]:
        return self._api("PATCH", f"/stages/user_login/{self.login_stage()['pk']}/", json=fields).json()


def _authentik_redirect_uris(relying_party: RelyingParty) -> list[dict[str, str]]:
    return [
        {"matching_mode": "strict", "url": relying_party.redirect_uri, "redirect_uri_type": "authorization"},
        {"matching_mode": "strict", "url": relying_party.post_logout_redirect_uri, "redirect_uri_type": "logout"},
    ]


# --- Stack --------------------------------------------------------------------


@dataclass
class IdpStack:
    """One running stack. ``keycloak`` or ``authentik`` is ``None`` when ``start`` did not get a relying party for it."""

    run_dir: str
    project: str
    host_gateway_ip: str = ""
    keycloak: Keycloak | None = None
    authentik: Authentik | None = None

    @property
    def idps(self) -> dict[str, Keycloak | Authentik]:
        return {idp.name: idp for idp in (self.keycloak, self.authentik) if idp is not None}

    def compose(self, *args: str, check: bool = True, timeout: float = 180) -> subprocess.CompletedProcess:
        return _compose(Path(self.run_dir), self.project, *args, check=check, timeout=timeout)

    def container_can_connect(self, port: int, host: str = CONTAINER_HOST) -> bool:
        """True when an IdP container can open a TCP connection to ``host:port`` (default host: the host computer). Use it to see if the relying party is reachable for back-channel logout."""
        if self.keycloak is not None:
            command = ["exec", "-T", "keycloak", "bash", "-c", f"exec 3<>/dev/tcp/{host}/{port}"]
        else:
            command = ["exec", "-T", "authentik-server", "python", "-c", f"import socket; socket.create_connection(({host!r}, {port}), 5).close()"]
        return self.compose(*command, check=False, timeout=60).returncode == 0

    def logs(self, service: str, tail: int = 200) -> str:
        """The last log lines of ``keycloak``, ``authentik-server``, ``authentik-worker``, or ``authentik-postgresql``."""
        result = self.compose("logs", "--no-color", "--tail", str(tail), service, check=False)
        return result.stdout + result.stderr


def _compose(run_dir: Path, project: str, *args: str, check: bool = True, timeout: float = 180) -> subprocess.CompletedProcess:
    result = subprocess.run(["docker", "compose", "-f", str(COMPOSE_FILE), "--env-file", str(run_dir / "compose.env"), "-p", project, *args], capture_output=True, text=True, timeout=timeout)
    if check and result.returncode != 0:
        raise IdpStackError(f"docker compose {' '.join(args[:3])} failed: {result.stderr[-2000:]}")
    return result


def _write_private(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(0o600)


def _fill(value: Any, values: dict[str, Any]) -> Any:
    """Replace each string ``@NAME@`` in a JSON structure with ``values[NAME]``."""
    if isinstance(value, dict):
        return {key: _fill(item, values) for key, item in value.items()}
    if isinstance(value, list):
        return [_fill(item, values) for item in value]
    if isinstance(value, str) and len(value) > 2 and value.startswith("@") and value.endswith("@"):
        return values[value[1:-1]]
    return value


def _write_keycloak_realm(run_dir: Path, client_secret: str, users: dict[str, UserLogin], relying_party: RelyingParty) -> None:
    values = {
        "ALICE_PASSWORD": users["alice"].password,
        "BOB_PASSWORD": users["bob"].password,
        "CLIENT_SECRET": client_secret,
        "REDIRECT_URI": relying_party.redirect_uri,
        "POST_LOGOUT_REDIRECT_URI": relying_party.post_logout_redirect_uri,
        "BACKCHANNEL_LOGOUT_URL": relying_party.backchannel_logout_url,
        "BACKCHANNEL_SESSION_REQUIRED": "true" if relying_party.backchannel_session_required else "false",
    }
    folder = run_dir / "keycloak" / "import"
    folder.mkdir(parents=True)
    # The Keycloak process has a different user ID, thus the folder and the file are readable by all users. The run directory above them is 0700.
    folder.chmod(0o755)
    (run_dir / "keycloak").chmod(0o755)
    target = folder / "claire-realm.json"
    target.write_text(json.dumps(_fill(json.loads(KEYCLOAK_REALM_TEMPLATE.read_text()), values), indent=2))
    target.chmod(0o644)


def _write_authentik_blueprint(run_dir: Path, client_secret: str, users: dict[str, UserLogin], relying_party: RelyingParty, sub_mode: str) -> None:
    values = {
        "ALICE_PASSWORD": users["alice"].password,
        "BOB_PASSWORD": users["bob"].password,
        "CLIENT_SECRET": client_secret,
        "SUB_MODE": sub_mode,
        "REDIRECT_URIS": _authentik_redirect_uris(relying_party),
        "BACKCHANNEL_LOGOUT_URL": relying_party.backchannel_logout_url,
    }
    text = AUTHENTIK_BLUEPRINT_TEMPLATE.read_text()
    for name, value in values.items():
        text = text.replace(f"@{name}@", json.dumps(value))
    folder = run_dir / "authentik" / "blueprints"
    folder.mkdir(parents=True)
    folder.chmod(0o755)
    (run_dir / "authentik").chmod(0o755)
    target = folder / "claire.yaml"
    target.write_text(text)
    target.chmod(0o644)


def _new_users() -> dict[str, UserLogin]:
    return {name: UserLogin(username=name, password=secrets.token_urlsafe(18), email=f"{name}@idp.test") for name in ("alice", "bob")}


def _wait(description: str, check: Any, timeout: float, stack: IdpStack, service: str) -> Any:
    """Call ``check`` until it returns a true value. A connection error or an HTTP error is "not ready"."""
    deadline, last = time.monotonic() + timeout, ""
    while time.monotonic() < deadline:
        try:
            result = check()
            if result:
                return result
        except (httpx.HTTPError, IdpStackError, KeyError, IndexError, StopIteration, ValueError) as exc:
            last = f"{type(exc).__name__}: {exc}"
        time.sleep(1.0)
    raise IdpStackError(f"{description} did not get ready in {timeout:.0f} s ({last}). Last log lines of {service}:\n{stack.logs(service, tail=30)[-3000:]}")


def _host_gateway_ip(stack: IdpStack, service: str) -> str:
    """The address that ``host.docker.internal`` has in the containers: read from the hosts file of one container (no tool in the container is necessary)."""
    container = stack.compose("ps", "-q", service).stdout.strip()
    result = subprocess.run(["docker", "cp", f"{container}:/etc/hosts", "-"], capture_output=True, timeout=30)
    if result.returncode != 0:
        raise IdpStackError(f"docker cp failed: {result.stderr.decode(errors='replace')[-500:]}")
    with tarfile.open(fileobj=io.BytesIO(result.stdout)) as archive:
        member = archive.extractfile(archive.getmembers()[0])
        text = member.read().decode() if member is not None else ""
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and CONTAINER_HOST in parts[1:] and ":" not in parts[0]:
            return parts[0]
    raise IdpStackError(f"the name {CONTAINER_HOST} is not in the hosts file of the container {service}")


def _start_keycloak(stack: IdpStack) -> None:
    idp = stack.keycloak
    assert idp is not None
    _wait("Keycloak", lambda: httpx.get(idp.discovery_url, timeout=5).status_code == 200, 240, stack, "keycloak")
    _wait("the Keycloak administrator API", lambda: {user.username for user in idp.list_users()} >= {"alice", "bob"}, 60, stack, "keycloak")


def _start_authentik(stack: IdpStack) -> None:
    idp = stack.authentik
    assert idp is not None
    _wait("Authentik", lambda: httpx.get(f"{idp.base_url}/-/health/ready/", timeout=5).status_code == 200, 420, stack, "authentik-server")

    def _defaults_ready() -> bool:
        # The worker applies the default blueprints after the first start. The blueprint of this module refers to these objects.
        flows = {item["slug"] for item in idp._api("GET", "/flows/instances/", params={"page_size": 100}).json()["results"]}
        scopes = {item["managed"] for item in idp._api("GET", "/propertymappings/provider/scope/", params={"page_size": 100}).json()["results"]}
        keys = {item["name"] for item in idp._api("GET", "/crypto/certificatekeypairs/", params={"page_size": 100}).json()["results"]}
        return {"default-authentication-flow", "default-provider-authorization-implicit-consent", "default-provider-invalidation-flow"} <= flows and {f"goauthentik.io/providers/oauth2/scope-{name}" for name in SCOPES} <= scopes and "authentik Self-signed Certificate" in keys

    _wait("the default objects of Authentik", _defaults_ready, 420, stack, "authentik-worker")
    # The folder of the blueprint is hidden (.claire), thus the automatic discovery of Authentik does not apply the file again at a later time. This command applies it one time.
    applied = stack.compose("exec", "-T", "authentik-worker", "ak", "apply_blueprint", AUTHENTIK_BLUEPRINT_PATH, check=False, timeout=300)
    if applied.returncode != 0:
        raise IdpStackError(f"the Authentik blueprint was not applied: {(applied.stderr or applied.stdout)[-2000:]}")
    _wait("the Authentik provider", lambda: httpx.get(idp.discovery_url, timeout=5).status_code == 200 and {user.username for user in idp.list_users()} >= {"alice", "bob"}, 60, stack, "authentik-server")


def start(*, keycloak: RelyingParty | None = None, authentik: RelyingParty | None = None, run_dir: Path | str = DEFAULT_RUN_DIR, project: str = DEFAULT_PROJECT, authentik_sub_mode: str = "hashed_user_id") -> IdpStack:
    """Start a new stack with the IdPs that get a relying party. An old stack of the same project and its run directory are removed first. A failure removes the containers, the networks, and the volumes."""
    if keycloak is None and authentik is None:
        raise IdpStackError("give a relying party for keycloak, for authentik, or for both")
    run_dir = Path(run_dir).resolve()
    if run_dir.exists():
        stop(run_dir, project)
    run_dir.mkdir(parents=True, mode=0o700)
    try:
        keycloak_port, authentik_port = free_port(), free_port()
        keycloak_admin, authentik_token = secrets.token_urlsafe(24), secrets.token_urlsafe(32)
        env = {
            "CB_IDP_RUN_DIR": str(run_dir),
            "CB_IDP_KEYCLOAK_IMAGE": os.environ.get("CB_IDP_KEYCLOAK_IMAGE") or KEYCLOAK_IMAGE,
            "CB_IDP_AUTHENTIK_IMAGE": os.environ.get("CB_IDP_AUTHENTIK_IMAGE") or AUTHENTIK_IMAGE,
            "CB_IDP_POSTGRES_IMAGE": os.environ.get("CB_IDP_POSTGRES_IMAGE") or POSTGRES_IMAGE,
            "CB_IDP_KEYCLOAK_PORT": str(keycloak_port),
            "CB_IDP_AUTHENTIK_PORT": str(authentik_port),
            "CB_IDP_KEYCLOAK_ADMIN_PASSWORD": keycloak_admin,
            "CB_IDP_AUTHENTIK_SECRET_KEY": secrets.token_urlsafe(48),
            "CB_IDP_AUTHENTIK_PG_PASSWORD": secrets.token_urlsafe(24),
            "CB_IDP_AUTHENTIK_ADMIN_PASSWORD": secrets.token_urlsafe(24),
            "CB_IDP_AUTHENTIK_ADMIN_TOKEN": authentik_token,
        }
        _write_private(run_dir / "compose.env", "".join(f"{name}={value}\n" for name, value in env.items()))
        stack = IdpStack(run_dir=str(run_dir), project=project)
        services: list[str] = []
        if keycloak is not None:
            base = f"http://127.0.0.1:{keycloak_port}"
            stack.keycloak = Keycloak(base_url=base, issuer=f"{base}/realms/{KEYCLOAK_REALM}", client_secret=secrets.token_urlsafe(32), admin_secret=keycloak_admin, users=_new_users(), relying_party=keycloak)
            _write_keycloak_realm(run_dir, stack.keycloak.client_secret, stack.keycloak.users, keycloak)
            services.append("keycloak")
        if authentik is not None:
            base = f"http://127.0.0.1:{authentik_port}"
            stack.authentik = Authentik(base_url=base, issuer=f"{base}/application/o/{AUTHENTIK_SLUG}/", client_secret=secrets.token_urlsafe(32), admin_secret=authentik_token, users=_new_users(), relying_party=authentik, sub_mode=authentik_sub_mode)
            _write_authentik_blueprint(run_dir, stack.authentik.client_secret, stack.authentik.users, authentik, authentik_sub_mode)
            services += ["authentik-server", "authentik-worker"]
        _compose(run_dir, project, "up", "-d", *services, timeout=900)
        stack.host_gateway_ip = _host_gateway_ip(stack, services[0])
        if stack.keycloak is not None:
            _start_keycloak(stack)
        if stack.authentik is not None:
            _start_authentik(stack)
        _save(stack)
        return stack
    except BaseException:
        stop(run_dir, project)
        raise


def _save(stack: IdpStack) -> None:
    data = asdict(stack)
    for name in ("keycloak", "authentik"):
        if data[name] is not None:
            data[name] = {key: value for key, value in data[name].items() if not key.startswith("_")}
    _write_private(Path(stack.run_dir) / STATE_FILE, json.dumps(data))


def load(run_dir: Path | str = DEFAULT_RUN_DIR) -> IdpStack:
    data = json.loads((Path(run_dir).resolve() / STATE_FILE).read_text())

    def _idp(cls: type, item: dict[str, Any] | None) -> Any:
        if item is None:
            return None
        return cls(**{**item, "users": {name: UserLogin(**user) for name, user in item["users"].items()}, "relying_party": RelyingParty(**item["relying_party"]), "scopes": tuple(item["scopes"])})

    return IdpStack(run_dir=data["run_dir"], project=data["project"], host_gateway_ip=data["host_gateway_ip"], keycloak=_idp(Keycloak, data["keycloak"]), authentik=_idp(Authentik, data["authentik"]))


def leftovers(project: str = DEFAULT_PROJECT) -> list[str]:
    """The identifiers of the containers, volumes, and networks of the project that Docker still has."""
    found: list[str] = []
    for kind in (["ps", "-aq"], ["volume", "ls", "-q"], ["network", "ls", "-q"]):
        found += subprocess.run(["docker", *kind, "--filter", f"label=com.docker.compose.project={project}"], capture_output=True, text=True, timeout=60).stdout.split()
    return found


def stop(run_dir: Path | str = DEFAULT_RUN_DIR, project: str = DEFAULT_PROJECT) -> None:
    """Stop the stack, remove its containers, volumes, and networks, and delete the run directory. The function also works when the run directory is not there (the objects are then found by the project label)."""
    run_dir = Path(run_dir).resolve()
    if (run_dir / "compose.env").exists():
        _compose(run_dir, project, "down", "-v", "--remove-orphans", check=False, timeout=300)
    label = f"label=com.docker.compose.project={project}"
    for list_command, remove_command in ((["ps", "-aq"], ["rm", "-f", "-v"]), (["network", "ls", "-q"], ["network", "rm"]), (["volume", "ls", "-q"], ["volume", "rm", "-f"])):
        found = subprocess.run(["docker", *list_command, "--filter", label], capture_output=True, text=True, timeout=60).stdout.split()
        if found:
            subprocess.run(["docker", *remove_command, *found], capture_output=True, timeout=300)
    shutil.rmtree(run_dir, ignore_errors=True)


# --- Route from the containers to a listener on 127.0.0.1 ------------------------


@contextlib.contextmanager
def forward_gateway_port(gateway_ip: str, port: int, target_host: str = "127.0.0.1") -> Generator[None]:
    """Listen on ``gateway_ip:port`` and send each connection to ``target_host:port``. With this, a relying party that listens only on ``127.0.0.1`` gets the requests that a container sends to ``host.docker.internal``."""
    server = socket.create_server((gateway_ip, port))
    server.settimeout(0.5)
    stopped = threading.Event()

    def _pump(source: socket.socket, sink: socket.socket) -> None:
        try:
            while data := source.recv(65536):
                sink.sendall(data)
        except OSError:
            pass
        finally:
            for sock in (source, sink):
                with contextlib.suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)

    def _serve() -> None:
        while not stopped.is_set():
            try:
                client, _address = server.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            try:
                upstream = socket.create_connection((target_host, port), timeout=10)
            except OSError:
                client.close()
                continue
            upstream.settimeout(None)
            client.settimeout(None)
            threading.Thread(target=_pump, args=(client, upstream), daemon=True).start()
            threading.Thread(target=_pump, args=(upstream, client), daemon=True).start()

    thread = threading.Thread(target=_serve, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stopped.set()
        server.close()
        thread.join(timeout=5)


# --- Command line ---------------------------------------------------------------


def _info(stack: IdpStack) -> str:
    lines = ["IdP test stack (development test only).", f"Address of host.docker.internal in the containers: {stack.host_gateway_ip}"]
    for idp in stack.idps.values():
        lines += [
            "",
            f"{idp.name}:",
            f"  Issuer:        {idp.issuer}",
            f"  Client ID:     {idp.client_id}",
            f"  Client secret: {idp.client_secret}",
            f"  Scopes:        {' '.join(idp.scopes)}",
            f"  Redirect URI:  {idp.relying_party.redirect_uri}",
            f"  Post-logout:   {idp.relying_party.post_logout_redirect_uri}",
            f"  Back-channel:  {idp.relying_party.backchannel_logout_url}",
            *(f"  User {user.username}: {user.password}" for user in idp.users.values()),
            f"  Administrator: {'admin' if idp.name == 'keycloak' else 'API token'} / {idp.admin_secret}",
        ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.idp_stack", description="Keycloak and Authentik test stack in Docker (development test only).")
    parser.add_argument("action", choices=["up", "info", "down"])
    parser.add_argument("--origin", help="the origin of the Claire server for 'up', for example http://127.0.0.1:8000 (IdP entry IDs: keycloak, authentik)")
    args = parser.parse_args(argv)
    if not docker_available():
        print("Error: Docker is not available.", file=sys.stderr)
        return 1
    try:
        if args.action == "up":
            if not args.origin:
                print("Error: 'up' needs --origin.", file=sys.stderr)
                return 1
            print(_info(start(keycloak=claire_relying_party(args.origin, "keycloak"), authentik=claire_relying_party(args.origin, "authentik"))))
        elif args.action == "info":
            print(_info(load()))
        else:
            stop()
            print("The IdP test stack is stopped.")
    except (IdpStackError, FileNotFoundError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
