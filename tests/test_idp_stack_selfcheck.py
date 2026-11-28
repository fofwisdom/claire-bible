"""Development test only: self-check of the IdP test stack (``tests/idp_stack.py``) and the measured facts of a real Keycloak and a real Authentik (EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md Section 12.6, unit XI7).

The relying party is a stub in this file: a listener on ``127.0.0.1`` that gets the callback and the back-channel logout POST, and a token exchange with ``httpx`` (PKCE S256, ``client_secret_post``). The tests do not import Claire application code and do not call a public server.

Each test asserts facts that were measured on 2026-11-28 and 2026-11-29 with the pins of ``tests/idp_stack.py`` (Keycloak 26.8.2, Authentik 2026.8.7). A later release that changes a fact fails the test, and the design must then be examined again.

The tests start containers, thus they run only with ``CB_IDP_TEST=1`` and a Docker daemon. ``CB_IDP_REUSE_RUN_DIR`` uses a stack that runs (``python -m tests.idp_stack up``) and does not stop it. ``CB_IDP_EVIDENCE_FILE`` writes the evidence (claims, status codes, error codes; no token and no secret) as JSON.

Run: ``CB_IDP_TEST=1 uv run pytest tests/test_idp_stack_selfcheck.py -q -p no:cacheprovider --basetemp=<a private folder>``. The run time is approximately 5.5 minutes. ``--basetemp`` is necessary when a different process removes ``/tmp/pytest-of-*`` during the run: a fixture of ``tests/conftest.py`` makes a temporary folder for each test.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import socket
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from tests import idp_stack

pytestmark = pytest.mark.skipif(os.environ.get("CB_IDP_TEST") != "1", reason="set CB_IDP_TEST=1 to run the IdP tests in Docker")

FULL_SCOPE = "openid email profile offline_access"
BASIC_SCOPE = "openid email profile"
LOGOUT_EVENT = "http://schemas.openid.net/event/backchannel-logout"
QUIET_SECONDS = 4.0
EVIDENCE: dict[str, dict[str, Any]] = {}

KEYCLOAK_ID_CLAIMS = {"exp", "iat", "auth_time", "jti", "iss", "aud", "sub", "typ", "azp", "nonce", "sid", "at_hash", "acr", "email_verified", "name", "groups", "preferred_username", "given_name", "family_name", "email"}
AUTHENTIK_ID_CLAIMS = {"iss", "sub", "aud", "exp", "iat", "auth_time", "acr", "amr", "nonce", "sid", "jti", "email", "email_verified", "name", "given_name", "preferred_username", "nickname", "groups"}
KEYCLOAK_LOGOUT_CLAIMS = {"iss", "aud", "iat", "exp", "jti", "sub", "sid", "events", "typ"}
AUTHENTIK_LOGOUT_CLAIMS = {"iss", "aud", "iat", "exp", "jti", "sub", "sid", "events"}


def _record(idp_name: str, key: str, value: Any) -> None:
    EVIDENCE.setdefault(idp_name, {})[key] = value


def _b64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


class Hidden(str):
    """A token. A failed assertion shows the representation of its values, thus the representation has no content."""

    def __repr__(self) -> str:
        return "'<hidden>'"


OK = (200, None, None)
INVALID_GRANT = (400, "invalid_grant")


# --- Relying-party stub -------------------------------------------------------


@dataclass
class SignIn:
    """The result of one authorization code flow at the stub."""

    prompted: bool
    tokens: dict[str, Any] = field(repr=False)
    id_header: dict[str, Any]
    id_claims: dict[str, Any]

    @property
    def id_token(self) -> Hidden:
        return Hidden(self.tokens["id_token"])

    @property
    def refresh_token(self) -> Hidden:
        return Hidden(self.tokens["refresh_token"])

    @property
    def sub(self) -> str:
        return self.id_claims["sub"]

    @property
    def sid(self) -> str:
        return self.id_claims["sid"]


@dataclass
class RefreshResult:
    """The answer of the token endpoint to a refresh. ``outcome`` is ``(HTTP status, error, error_description)``."""

    outcome: tuple[int, str | None, str | None]
    tokens: dict[str, Any] = field(repr=False)


class RelyingPartyStub:
    """A relying party that listens only on ``127.0.0.1``. The paths are ``/<idp>/callback``, ``/<idp>/backchannel-logout``, and ``/login``."""

    def __init__(self) -> None:
        self.port = idp_stack.free_port()
        self.origin = f"http://127.0.0.1:{self.port}"
        self.callbacks: list[dict[str, Any]] = []
        self.logout_posts: list[dict[str, Any]] = []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                parts = urlsplit(self.path)
                stub.callbacks.append({"path": parts.path, "params": dict(parse_qsl(parts.query))})
                self._answer()

            def do_POST(self) -> None:
                form = dict(parse_qsl(self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()))
                header, claims = idp_stack.decode_jwt(form["logout_token"]) if "logout_token" in form else ({}, {})
                stub.logout_posts.append({"path": self.path, "content_type": self.headers.get("Content-Type"), "host": self.headers.get("Host"), "fields": sorted(form), "token": Hidden(form.get("logout_token", "")), "header": header, "claims": claims, "seen": False})
                self._answer()

            def _answer(self) -> None:
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def relying_party(self, idp_name: str, session_required: bool = True) -> idp_stack.RelyingParty:
        return idp_stack.RelyingParty(redirect_uri=f"{self.origin}/{idp_name}/callback", post_logout_redirect_uri=f"{self.origin}/login", backchannel_logout_url=idp_stack.container_url(f"{self.origin}/{idp_name}/backchannel-logout"), backchannel_session_required=session_required)

    def sign_in(self, idp: idp_stack.Idp, browser: idp_stack.Browser, username: str | None = None, *, scope: str = FULL_SCOPE, **extra: str) -> SignIn:
        """One authorization code flow with PKCE S256. Without ``username`` the flow must be single sign-on (``CredentialsNeeded`` if the IdP asks)."""
        endpoints = idp.discovery()
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        state, nonce = secrets.token_urlsafe(16), secrets.token_urlsafe(16)
        query = {"response_type": "code", "client_id": idp.client_id, "redirect_uri": idp.relying_party.redirect_uri, "scope": scope, "state": state, "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256", **extra}
        result = idp.login(browser, f"{endpoints['authorization_endpoint']}?{urlencode(query)}", username, idp.users[username].password if username else None)
        target = result.url.split("?")[0]
        assert target == idp.relying_party.redirect_uri
        # The browser of the person requests the callback of the relying party on 127.0.0.1.
        delivered = httpx.get(result.url).status_code
        assert delivered == 200
        callback = self.callbacks[-1]
        assert callback["path"] == f"/{idp.name}/callback" and callback["params"]["state"] == state
        response = httpx.post(endpoints["token_endpoint"], data={"grant_type": "authorization_code", "code": callback["params"]["code"], "redirect_uri": idp.relying_party.redirect_uri, "client_id": idp.client_id, "client_secret": idp.client_secret, "code_verifier": verifier})
        tokens = response.json()
        exchange = (response.status_code, tokens.get("error"))
        assert exchange == (200, None)
        header, claims = idp_stack.decode_jwt(tokens["id_token"])
        assert claims["nonce"] == nonce
        return SignIn(prompted=result.prompted, tokens=tokens, id_header=header, id_claims=claims)

    def refresh(self, idp: idp_stack.Idp, refresh_token: str) -> RefreshResult:
        response = httpx.post(idp.discovery()["token_endpoint"], data={"grant_type": "refresh_token", "refresh_token": refresh_token, "client_id": idp.client_id, "client_secret": idp.client_secret})
        body = response.json()
        return RefreshResult(outcome=(response.status_code, body.get("error"), body.get("error_description")), tokens=body if response.status_code == 200 else {})

    def logout_tokens(self, idp: idp_stack.Idp, sub: str, *, expect: int, timeout: float = 20.0, quiet: float = QUIET_SECONDS) -> list[dict[str, Any]]:
        """The logout tokens for ``sub`` that came after the last call. ``expect > 0``: wait until this number came, then a short time more. ``expect == 0``: wait ``quiet`` seconds (an IdP sends the token from the request or from a worker task in less than this time)."""

        def _new() -> list[dict[str, Any]]:
            return [post for post in self.logout_posts if post["path"] == f"/{idp.name}/backchannel-logout" and post["claims"].get("sub") == sub and not post["seen"]]

        deadline = time.monotonic() + (timeout if expect else quiet)
        while time.monotonic() < deadline and (not expect or len(_new()) < expect):
            time.sleep(0.1)
        if expect:
            time.sleep(0.7)
        posts = _new()
        for post in posts:
            post["seen"] = True
        return posts


def _verify_rs256(idp: idp_stack.Idp, token: str) -> None:
    """Check the RS256 signature of ``token`` with the JWKS of the IdP."""
    header, _claims = idp_stack.decode_jwt(token)
    assert header["alg"] == "RS256"
    keys = httpx.get(idp.discovery()["jwks_uri"]).json()["keys"]
    key = next(item for item in keys if item["kid"] == header["kid"])
    public = rsa.RSAPublicNumbers(int.from_bytes(_b64(key["e"]), "big"), int.from_bytes(_b64(key["n"]), "big")).public_key()
    signed, signature = token.rsplit(".", 1)
    public.verify(_b64(signature), signed.encode(), padding.PKCS1v15(), hashes.SHA256())


def _new_user(idp: idp_stack.Idp, groups: tuple[str, ...] = ()) -> str:
    """A new user for one test, thus a logout token of this user (claim ``sub``) comes from this test only."""
    username = f"user-{secrets.token_hex(4)}"
    idp.create_user(username, secrets.token_urlsafe(18), groups=groups)
    return username


def _sso_then_offline(stub: RelyingPartyStub, idp: idp_stack.Idp, username: str) -> tuple[idp_stack.Browser, SignIn]:
    """A sign-in that leaves a browser session at the IdP and an offline refresh token. Keycloak removes the browser session when the first authorization of that session asks for ``offline_access``, thus the first authorization is without it."""
    browser = idp.new_browser()
    if idp.name == "keycloak":
        stub.sign_in(idp, browser, username, scope=BASIC_SCOPE)
        session = stub.sign_in(idp, browser)
        assert session.prompted is False
    else:
        session = stub.sign_in(idp, browser, username)
    _next_second()
    return browser, session


def _next_second() -> None:
    """Keycloak compares the time of a token with its not-before time in full seconds. An event in the same second as the sign-in does not show its effect on the token, thus each test waits before the event."""
    time.sleep(1.2)


# --- Fixtures -----------------------------------------------------------------


@pytest.fixture(scope="module")
def stub():
    relying_party = RelyingPartyStub()
    yield relying_party
    relying_party.close()


@pytest.fixture(scope="module")
def stack(stub):
    if not idp_stack.docker_available():
        pytest.skip("Docker is not available")
    reuse = os.environ.get("CB_IDP_REUSE_RUN_DIR")
    if reuse:
        running = idp_stack.load(Path(reuse))
        for idp in running.idps.values():
            idp.set_relying_party(stub.relying_party(idp.name))
    else:
        # The run directory is in the ignored folder .dev of the repository, not in /tmp: the containers mount it for the full run, and /tmp/pytest-of-* can be removed by a different process at any time.
        project = f"claire-idp-pytest-{secrets.token_hex(4)}"
        running = idp_stack.start(keycloak=stub.relying_party("keycloak"), authentik=stub.relying_party("authentik"), run_dir=idp_stack.REPO_ROOT / ".dev" / project, project=project)
    try:
        # The stub listens on 127.0.0.1 only. The containers send the back-channel logout to the gateway address.
        with idp_stack.forward_gateway_port(running.host_gateway_ip, stub.port):
            yield running
    finally:
        if os.environ.get("CB_IDP_EVIDENCE_FILE"):
            Path(os.environ["CB_IDP_EVIDENCE_FILE"]).write_text(json.dumps(EVIDENCE, indent=1, sort_keys=True))
        if not reuse:
            idp_stack.stop(running.run_dir, running.project)
            assert idp_stack.leftovers(running.project) == []
            assert not Path(running.run_dir).exists()


@pytest.fixture(params=["keycloak", "authentik"])
def idp(request, stack):
    return stack.idps[request.param]


# --- The stack ----------------------------------------------------------------


def test_pins_and_users(stack):
    assert (idp_stack.KEYCLOAK_IMAGE, idp_stack.AUTHENTIK_IMAGE, idp_stack.POSTGRES_IMAGE) == ("quay.io/keycloak/keycloak:26.8.2", "ghcr.io/goauthentik/server:2026.8.7", "docker.io/library/postgres:16-alpine")
    assert set(stack.idps) == {"keycloak", "authentik"}
    for idp in stack.idps.values():
        assert idp.issuer.startswith("http://127.0.0.1:") and idp.client_id == "claire"
        users = {user.username: user for user in idp.list_users()}
        assert {"alice", "bob"} <= set(users) and users["alice"].enabled and users["alice"].email == "alice@idp.test"


def test_a_container_reaches_the_host_only_on_the_gateway_address(stack):
    """``host.docker.internal`` is the gateway address of the default bridge. A listener on ``127.0.0.1`` only is not reachable from a container; the same listener behind ``forward_gateway_port`` is."""
    assert re.fullmatch(r"\d+\.\d+\.\d+\.\d+", stack.host_gateway_ip) and not stack.host_gateway_ip.startswith("127.")
    probe = RelyingPartyStub()
    try:
        assert stack.container_can_connect(probe.port) is False
        with idp_stack.forward_gateway_port(stack.host_gateway_ip, probe.port):
            assert stack.container_can_connect(probe.port) is True
    finally:
        probe.close()
    # A listener on all addresses (0.0.0.0) is reachable with no forwarder.
    with socket.create_server(("0.0.0.0", 0)) as listener:
        reachable_on_all_addresses = stack.container_can_connect(listener.getsockname()[1])
    assert reachable_on_all_addresses is True
    _record("stack", "relying_party_reachable_from_a_container", {"listen_127.0.0.1": False, "listen_127.0.0.1_with_forward_gateway_port": True, "listen_0.0.0.0": True, "host_gateway_ip_is_loopback": False})


def test_discovery_document(idp):
    document = idp.discovery()
    facts = {key: document.get(key) for key in ("issuer", "end_session_endpoint", "backchannel_logout_supported", "backchannel_logout_session_supported", "id_token_signing_alg_values_supported", "scopes_supported", "token_endpoint_auth_methods_supported", "code_challenge_methods_supported")}
    _record(idp.name, "discovery", facts)
    assert document["issuer"] == idp.issuer
    assert document["backchannel_logout_supported"] is True and document["backchannel_logout_session_supported"] is True
    assert "offline_access" in document["scopes_supported"]
    assert "client_secret_post" in document["token_endpoint_auth_methods_supported"] and "S256" in document["code_challenge_methods_supported"]
    if idp.name == "keycloak":
        # No trailing slash.
        assert re.fullmatch(r"http://127\.0\.0\.1:\d+/realms/claire", document["issuer"])
        assert document["end_session_endpoint"] == f"{idp.issuer}/protocol/openid-connect/logout"
        assert {"RS256", "ES256"} <= set(document["id_token_signing_alg_values_supported"])
    else:
        # A trailing slash. Authentik lists only the algorithm of the selected signing key.
        assert re.fullmatch(r"http://127\.0\.0\.1:\d+/application/o/claire/", document["issuer"])
        assert document["end_session_endpoint"] == f"{idp.issuer}end-session/"
        assert document["id_token_signing_alg_values_supported"] == ["RS256"]
        assert set(document["scopes_supported"]) == {"openid", "email", "profile", "offline_access"}


# --- Fact 1: ID token ---------------------------------------------------------


def test_id_token_claims(stub, idp):
    alice = stub.sign_in(idp, idp.new_browser(), "alice")
    bob = stub.sign_in(idp, idp.new_browser(), "bob")
    _record(idp.name, "id_token_alice", {"header": alice.id_header, "claims": alice.id_claims})
    _record(idp.name, "id_token_bob_groups", bob.id_claims.get("groups", "<no claim>"))
    _record(idp.name, "token_response_keys", sorted(alice.tokens))
    # The length in characters (a browser cookie holds about 4000 characters for name, value, and attributes).
    lengths = {name: len(alice.tokens[name]) for name in ("id_token", "refresh_token", "access_token")}
    _record(idp.name, "token_lengths_alice", lengths)
    # Each token is smaller than one cookie. The ID token and the refresh token together are smaller than 3000 characters.
    assert lengths["id_token"] < 2000 and lengths["refresh_token"] < 1000
    assert (lengths["refresh_token"] == 128) is (idp.name == "authentik")
    assert alice.prompted is True
    _verify_rs256(idp, alice.id_token)
    claims = alice.id_claims
    assert alice.id_header["alg"] == "RS256" and alice.id_header["typ"] == "JWT"
    assert claims["iss"] == idp.issuer and claims["aud"] == "claire"
    assert isinstance(claims["sid"], str) and claims["sid"]
    assert isinstance(claims["auth_time"], int) and abs(claims["auth_time"] - time.time()) < 120
    assert claims["email"] == "alice@idp.test" and claims["preferred_username"] == "alice"
    assert claims["groups"] == ["claire-users"]
    assert alice.sub != bob.sub
    if idp.name == "keycloak":
        assert set(claims) == KEYCLOAK_ID_CLAIMS
        assert claims["email_verified"] is True
        assert claims["azp"] == "claire" and claims["typ"] == "ID"
        assert re.fullmatch(r"[0-9a-f-]{36}", claims["sub"]) and claims["sub"] == idp.user("alice").id
        # A user in no group has no claim "groups".
        assert set(bob.id_claims) == KEYCLOAK_ID_CLAIMS - {"groups"}
    else:
        assert set(claims) == AUTHENTIK_ID_CLAIMS
        # The default scope mapping "email" always gives false. No claim "azp".
        assert claims["email_verified"] is False
        assert "azp" not in claims and claims["amr"] == ["pwd"]
        # Subject mode "hashed_user_id": 64 hexadecimal characters.
        assert re.fullmatch(r"[0-9a-f]{64}", claims["sub"])
        assert bob.id_claims["groups"] == [] and set(bob.id_claims) == AUTHENTIK_ID_CLAIMS


# --- Fact 2: refresh token ----------------------------------------------------


def test_offline_refresh_token_and_rotation(stub, idp):
    user = _new_user(idp)
    session = stub.sign_in(idp, idp.new_browser(), user)
    assert "refresh_token" in session.tokens and "offline_access" in session.tokens["scope"].split()
    first = stub.refresh(idp, session.refresh_token)
    assert first.outcome == OK
    # A refresh gives a new refresh token and a new ID token. The ID token keeps auth_time and sid and has no nonce.
    assert first.tokens["refresh_token"] != session.tokens["refresh_token"]
    _header, claims = idp_stack.decode_jwt(first.tokens["id_token"])
    _verify_rs256(idp, first.tokens["id_token"])
    assert (claims["sub"], claims["sid"], claims["auth_time"]) == (session.sub, session.sid, session.id_claims["auth_time"]) and "nonce" not in claims
    old_again = stub.refresh(idp, session.refresh_token)
    new_token = stub.refresh(idp, first.tokens["refresh_token"])
    _record(idp.name, "refresh", {"keys": sorted(first.tokens), "new_refresh_token": True, "new_id_token": True, "old_refresh_token_again": old_again.outcome, "new_refresh_token_after_that": new_token.outcome})
    assert new_token.outcome == OK
    without_offline = stub.sign_in(idp, idp.new_browser(), user, scope=BASIC_SCOPE)
    if idp.name == "keycloak":
        # No rotation is enforced: the old offline token stays valid ("Revoke Refresh Token" is off by default). The token is a JWT of the type "Offline" with a 30-day idle time.
        assert old_again.outcome == OK
        assert idp_stack.decode_jwt(session.refresh_token)[1]["typ"] == "Offline" and session.tokens["refresh_expires_in"] == 2592000
        # Without offline_access, Keycloak also gives a refresh token, but it is bound to the browser session: a logout makes it invalid. Thus "a refresh token is there" does not show an offline grant; the scope of the token response does.
        assert idp_stack.decode_jwt(without_offline.refresh_token)[1]["typ"] == "Refresh" and "offline_access" not in without_offline.tokens["scope"].split()
        idp.end_session(without_offline.sid)
        bound = stub.refresh(idp, without_offline.refresh_token)
        assert bound.outcome == (400, "invalid_grant", "Session not active")
        _record(idp.name, "refresh_token_without_offline_access", {"given": True, "after_logout": bound.outcome})
    else:
        # Rotation is enforced: the old token is not valid after one use. The use of the old token does not revoke the new one. The token is opaque.
        assert old_again.outcome[:2] == INVALID_GRANT
        assert session.tokens["refresh_token"].count(".") == 0
        # Without offline_access, Authentik gives no refresh token.
        assert "refresh_token" not in without_offline.tokens
        _record(idp.name, "refresh_token_without_offline_access", {"given": False})


def _seconds(iso_time: str) -> float:
    return datetime.fromisoformat(iso_time.replace("Z", "+00:00")).timestamp()


def test_offline_grant_life(stub, idp):
    """The status check of XA13 uses the refresh token every 15 minutes, for a person who does not sign in for a long time. The grant has an idle time of 30 days, and each refresh starts this time again."""
    user = _new_user(idp)
    session = stub.sign_in(idp, idp.new_browser(), user)
    if isinstance(idp, idp_stack.Keycloak):
        realm = idp.realm()
        settings = {key: realm.get(key) for key in ("revokeRefreshToken", "refreshTokenMaxReuse", "offlineSessionIdleTimeout", "offlineSessionMaxLifespanEnabled", "ssoSessionIdleTimeout", "ssoSessionMaxLifespan", "accessTokenLifespan")}
        before = idp_stack.decode_jwt(session.refresh_token)[1]
        time.sleep(2.2)
        refreshed = stub.refresh(idp, session.refresh_token)
        assert refreshed.outcome == OK
        after = idp_stack.decode_jwt(refreshed.tokens["refresh_token"])[1]
        _record(idp.name, "offline_grant_life", {"realm": settings, "offline_token_claim_names": sorted(before), "exp_minus_iat_at_sign_in": before["exp"] - before["iat"], "exp_minus_iat_after_refresh": after["exp"] - after["iat"], "exp_moved_by_refresh": after["exp"] - before["exp"], "refresh_expires_in": [session.tokens["refresh_expires_in"], refreshed.tokens["refresh_expires_in"]]})
        # The default realm: no rotation, 30 days idle time, no maximum life of the offline session, 10 hours maximum life of the browser session.
        assert settings == {"revokeRefreshToken": False, "refreshTokenMaxReuse": 0, "offlineSessionIdleTimeout": 2592000, "offlineSessionMaxLifespanEnabled": False, "ssoSessionIdleTimeout": 1800, "ssoSessionMaxLifespan": 36000, "accessTokenLifespan": 300}
        assert before["exp"] - before["iat"] == 2592000 and after["exp"] - after["iat"] == 2592000 and after["exp"] - before["exp"] >= 2
        assert (after["sid"], after["sub"]) == (session.sid, session.sub)
    else:
        assert isinstance(idp, idp_stack.Authentik)
        before = idp.list_refresh_tokens(user)
        time.sleep(2.2)
        refreshed = stub.refresh(idp, session.refresh_token)
        assert refreshed.outcome == OK
        after = idp.list_refresh_tokens(user)
        valid_before, valid_after = [item for item in before if not item["revoked"]], [item for item in after if not item["revoked"]]
        # The used token stays in the list as revoked. One token is valid at each time.
        assert (len(before), len(valid_before), len(after), len(valid_after)) == (1, 1, 2, 1) and not valid_after[0]["is_expired"]
        life_before, life_after = _seconds(valid_before[0]["expires"]) - time.time(), _seconds(valid_after[0]["expires"]) - time.time()
        moved = _seconds(valid_after[0]["expires"]) - _seconds(valid_before[0]["expires"])
        _record(idp.name, "offline_grant_life", {"tokens_listed_before_and_after": [len(before), len(after)], "life_days_at_sign_in": round(life_before / 86400, 3), "life_days_after_refresh": round(life_after / 86400, 3), "expires_moved_by_refresh_seconds": round(moved, 1), "token_response_keys_after_refresh": sorted(refreshed.tokens)})
        # 30 days from the sign-in, and 30 days again from each refresh.
        assert abs(life_before - 2592000) < 120 and abs(life_after - 2592000) < 120 and moved >= 2


def test_keycloak_removes_the_browser_session_when_the_first_authorization_asks_for_offline_access(stub, stack):
    """Claire asks for ``offline_access`` in each authorization (XA13). When the person has no Keycloak browser session before, Keycloak keeps only the offline session: no single sign-on at the next authorization, and no logout token for a logout."""
    idp = stack.keycloak
    user = _new_user(idp)
    browser = idp.new_browser()
    session = stub.sign_in(idp, browser, user)
    _next_second()
    assert idp.list_sessions(user) == [] and idp.list_offline_sessions(user) == [session.sid]
    with pytest.raises(idp_stack.CredentialsNeeded):
        stub.sign_in(idp, browser)
    # RP-initiated logout: a redirect with no confirmation page, no logout token, and the offline token stays valid.
    result = idp.logout(browser, id_token_hint=session.id_token, post_logout_redirect_uri=idp.relying_party.post_logout_redirect_uri, client_id=idp.client_id, state="s1")
    assert (result.url, result.confirmation) == (f"{idp.relying_party.post_logout_redirect_uri}?state=s1", False)
    assert stub.logout_tokens(idp, session.sub, expect=0) == []
    after_rp_logout = stub.refresh(idp, session.refresh_token)
    assert after_rp_logout.outcome == OK
    # The removal of the offline session (the revocation of the grant) sends a logout token with sid, and the offline token is then not valid.
    idp.end_session(session.sid, offline=True)
    tokens = stub.logout_tokens(idp, session.sub, expect=1)
    assert [post["claims"].get("sid") for post in tokens] == [session.sid]
    after_removal = stub.refresh(idp, session.refresh_token)
    assert after_removal.outcome == (400, "invalid_grant", "Offline user session not found")
    # Administrator logout of all sessions of the user: no logout token (no browser session is there), but Keycloak sets the not-before time of the user, and each older refresh token is then not valid. The offline session stays in the list.
    second = stub.sign_in(idp, idp.new_browser(), user)
    _next_second()
    idp.end_sessions(user)
    assert stub.logout_tokens(idp, second.sub, expect=0) == []
    after_admin_logout = stub.refresh(idp, second.refresh_token)
    assert after_admin_logout.outcome == (400, "invalid_grant", "Stale token") and idp.list_offline_sessions(user) == [second.sid]
    _record("keycloak", "offline_first_authorization", {"browser_sessions_after_sign_in": 0, "sso_at_next_authorization": False, "end_session_endpoint": {"logout_token": False, "refresh_after": after_rp_logout.outcome}, "offline_session_removal": {"logout_token_with_sid": True, "refresh_after": after_removal.outcome}, "administrator_all_sessions": {"logout_token": False, "refresh_after": after_admin_logout.outcome}})


def test_authentik_keeps_the_browser_session_with_offline_access(stub, stack):
    idp = stack.authentik
    user = _new_user(idp)
    browser = idp.new_browser()
    first = stub.sign_in(idp, browser, user)
    second = stub.sign_in(idp, browser)
    assert second.prompted is False and (second.sid, second.id_claims["auth_time"]) == (first.sid, first.id_claims["auth_time"])
    assert len(idp.list_sessions(user)) == 1


# --- Fact 3: prompt=login and max_age -----------------------------------------


def test_single_sign_on_and_reauthentication(stub, idp):
    user = _new_user(idp)
    browser = idp.new_browser()
    first = stub.sign_in(idp, browser, user, scope=BASIC_SCOPE)
    sso = stub.sign_in(idp, browser, scope=BASIC_SCOPE)
    assert first.prompted is True and sso.prompted is False
    assert (sso.sid, sso.id_claims["auth_time"]) == (first.sid, first.id_claims["auth_time"])
    seen: dict[str, Any] = {}

    def _again(label: str, wait: float = 1.2, **extra: str) -> SignIn:
        time.sleep(wait)
        session = stub.sign_in(idp, browser, user, scope=BASIC_SCOPE, **extra)
        seen[label] = {"prompted": session.prompted, "auth_time_delta": session.id_claims["auth_time"] - first.id_claims["auth_time"], "same_sid": session.sid == first.sid}
        return session

    # prompt=login with no credentials: the IdP asks for the password.
    time.sleep(1.2)
    with pytest.raises(idp_stack.CredentialsNeeded):
        stub.sign_in(idp, browser, scope=BASIC_SCOPE, prompt="login")
    prompt_1 = _again("prompt_login_first", prompt="login")
    assert prompt_1.prompted is True and prompt_1.id_claims["auth_time"] > first.id_claims["auth_time"]
    prompt_2 = _again("prompt_login_second", prompt="login")
    max_age_0 = _again("max_age_0", max_age="0")
    both = _again("prompt_login_and_max_age_0", prompt="login", max_age="0")
    # max_age=1 needs a sign-in that is more than 1 second old (Keycloak compares full seconds).
    max_age_1 = _again("max_age_1", wait=2.5, max_age="1")
    # prompt=login together with max_age=1 is obeyed each time by the two IdPs.
    combined_1 = _again("prompt_login_and_max_age_1", wait=2.5, prompt="login", max_age="1")
    combined_2 = _again("prompt_login_and_max_age_1_again", wait=2.5, prompt="login", max_age="1")
    assert combined_1.prompted is True and combined_2.prompted is True and combined_2.id_claims["auth_time"] > combined_1.id_claims["auth_time"] > max_age_1.id_claims["auth_time"]
    _record(idp.name, "reauthentication", seen)
    if idp.name == "keycloak":
        # Each request with prompt=login or max_age=0 asks for the password and gives a new auth_time. The session (sid) stays.
        for earlier, later in ((prompt_1, prompt_2), (prompt_2, max_age_0), (max_age_0, both), (both, max_age_1)):
            assert later.prompted is True and later.id_claims["auth_time"] > earlier.id_claims["auth_time"]
        assert {prompt_1.sid, prompt_2.sid, max_age_0.sid, both.sid, max_age_1.sid} == {first.sid}
    else:
        # Authentik obeys prompt=login only one time in a browser session, and never obeys max_age=0 (the value 0 is read as "no max_age"). auth_time then stays old.
        assert prompt_1.sid != first.sid
        for session in (prompt_2, max_age_0, both):
            assert session.prompted is False and session.id_claims["auth_time"] == prompt_1.id_claims["auth_time"]
        # A max_age of 1 or more is obeyed each time the last sign-in is older.
        assert max_age_1.prompted is True and max_age_1.id_claims["auth_time"] > prompt_1.id_claims["auth_time"]


def test_reauthentication_and_the_old_session(stub, idp):
    """Keycloak keeps the session (``sid``) at a re-authentication. Authentik gives the browser session a new ``sid`` and sends a logout token for the old ``sid``: a relying party that started the re-authentication (step-up) gets a logout token for its own session."""
    user = _new_user(idp)
    browser, session = _sso_then_offline(stub, idp, user)
    time.sleep(1.3)
    again = stub.sign_in(idp, browser, user, prompt="login", max_age="1")
    assert again.prompted is True and again.sub == session.sub
    if idp.name == "keycloak":
        assert again.sid == session.sid
        assert stub.logout_tokens(idp, session.sub, expect=0) == []
        logout_token_for_old_sid = False
    else:
        assert again.sid != session.sid and len(idp.list_sessions(user)) == 1
        posts = stub.logout_tokens(idp, session.sub, expect=1)
        assert len(posts) == 1
        _check_logout_post(idp, posts[0], session)
        logout_token_for_old_sid = True
    # The offline token of the first sign-in stays valid.
    after = stub.refresh(idp, session.refresh_token)
    assert after.outcome == OK
    _record(idp.name, "reauthentication_old_session", {"new_sid": again.sid != session.sid, "logout_token_for_old_sid": logout_token_for_old_sid, "old_offline_token_after": after.outcome})


# --- Facts 7 and 8: logout tokens, and a logout is not a removal -----------------


def _check_logout_post(idp: idp_stack.Idp, post: dict[str, Any], session: SignIn, *, with_sid: bool = True) -> None:
    claims, header = post["claims"], post["header"]
    _verify_rs256(idp, post["token"])
    assert post["content_type"] == "application/x-www-form-urlencoded" and post["fields"] == ["logout_token"]
    # The request came through the name host.docker.internal.
    assert re.fullmatch(rf"{re.escape(idp_stack.CONTAINER_HOST)}:\d+", post["host"]) and post["host"] == urlsplit(idp.relying_party.backchannel_logout_url).netloc
    _record(idp.name, "backchannel_post", {"host_header": re.sub(r":\d+$", ":<port of the relying party>", post["host"]), "content_type": post["content_type"], "form_fields": post["fields"]})
    assert header["typ"] == "logout+jwt" and header["alg"] == "RS256"
    assert claims["iss"] == idp.issuer and claims["aud"] == "claire" and claims["sub"] == session.sub
    assert claims["events"] == {LOGOUT_EVENT: {}} and "nonce" not in claims
    assert isinstance(claims["jti"], str) and claims["jti"] and abs(claims["iat"] - time.time()) < 120
    expected = KEYCLOAK_LOGOUT_CLAIMS if idp.name == "keycloak" else AUTHENTIK_LOGOUT_CLAIMS
    if with_sid:
        assert set(claims) == expected and claims["sid"] == session.sid
    else:
        assert set(claims) == expected - {"sid"}
    if idp.name == "keycloak":
        assert claims["typ"] == "Logout" and claims["exp"] - claims["iat"] == 120
    else:
        assert claims["exp"] - claims["iat"] == 3600


@pytest.mark.parametrize("session_required", [True, False])
def test_keycloak_logout_tokens(stub, stack, session_required):
    """With a browser session at Keycloak: each logout sends one logout token, with ``sid`` only when "back-channel logout session required" is on. The offline token stays valid, but not after the administrator logout of all sessions of the user."""
    idp = stack.keycloak
    idp.set_backchannel_logout(idp.relying_party.backchannel_logout_url, session_required=session_required)
    try:
        user = _new_user(idp)
        evidence = {}

        def _one_token(event: str, session: SignIn, refresh_outcome: tuple = OK) -> None:
            posts = stub.logout_tokens(idp, session.sub, expect=1)
            assert len(posts) == 1, event
            _check_logout_post(idp, posts[0], session, with_sid=session_required)
            after = stub.refresh(idp, session.refresh_token)
            evidence[event] = {"header": posts[0]["header"], "claims": posts[0]["claims"], "refresh_after": after.outcome}
            assert after.outcome == refresh_outcome, event

        # The person signs out through the end-session endpoint.
        browser, session = _sso_then_offline(stub, idp, user)
        result = idp.logout(browser, id_token_hint=session.id_token, post_logout_redirect_uri=idp.relying_party.post_logout_redirect_uri, client_id=idp.client_id, state="s1")
        assert result.url == f"{idp.relying_party.post_logout_redirect_uri}?state=s1" and idp.list_sessions(user) == []
        _one_token("end_session_endpoint", session)
        # The administrator ends one session.
        browser, session = _sso_then_offline(stub, idp, user)
        idp.end_session(session.sid)
        _one_token("administrator_one_session", session)
        # The administrator ends all sessions of the user (the action "Sign out" of the user). This also sets the not-before time of the user: each refresh token from before that time is refused, the offline token too. This logout has the effect of a removal of the grant.
        browser, session = _sso_then_offline(stub, idp, user)
        idp.end_sessions(user)
        _one_token("administrator_all_sessions", session, refresh_outcome=(400, "invalid_grant", "Stale token"))
        assert idp.list_sessions(user) == [] and idp.list_offline_sessions(user) != []
        _record("keycloak", f"logout_tokens_session_required_{str(session_required).lower()}", evidence)
    finally:
        idp.set_backchannel_logout(idp.relying_party.backchannel_logout_url, session_required=True)


def test_authentik_logout_tokens(stub, stack):
    """Each logout sends logout tokens with ``sub`` and ``sid``: one for each access token of the browser session. The offline token stays valid."""
    idp = stack.authentik
    user = _new_user(idp)
    evidence = {}

    def _tokens(event: str, session: SignIn, count: int = 1) -> None:
        posts = stub.logout_tokens(idp, session.sub, expect=count)
        assert len(posts) == count, event
        for post in posts:
            _check_logout_post(idp, post, session)
        assert len({post["claims"]["jti"] for post in posts}) == count
        evidence[event] = {"count": count, "header": posts[0]["header"], "claims": posts[0]["claims"]}
        # A logout is not a removal: the offline token stays valid.
        after = stub.refresh(idp, session.refresh_token)
        assert after.outcome == OK, event

    # The person signs out of the application through the end-session endpoint. Authentik sends the logout token, but the browser session at Authentik stays: the next authorization is single sign-on with the same sid.
    browser, session = _sso_then_offline(stub, idp, user)
    result = idp.logout(browser, id_token_hint=session.id_token, post_logout_redirect_uri=idp.relying_party.post_logout_redirect_uri, client_id=idp.client_id, state="s1")
    assert result.url == f"{idp.relying_party.post_logout_redirect_uri}?state=s1"
    _tokens("end_session_endpoint", session)
    assert len(idp.list_sessions(user)) == 1
    again = stub.sign_in(idp, browser)
    assert again.prompted is False and again.sid == session.sid
    # The administrator ends one session. The session has two access tokens now (one from the refresh above, one from the second sign-in), thus two logout tokens come, with the same sid and different jti.
    idp.end_session(idp.list_sessions(user)[0])
    _tokens("administrator_one_session_with_two_access_tokens", again, count=2)
    with pytest.raises(idp_stack.CredentialsNeeded):
        stub.sign_in(idp, browser)
    # The administrator ends all sessions of the user.
    browser, session = _sso_then_offline(stub, idp, user)
    idp.end_sessions(user)
    _tokens("administrator_all_sessions", session)
    assert idp.list_sessions(user) == []
    _record("authentik", "logout_tokens", evidence)


# --- Fact 9: end-session endpoint -----------------------------------------------


def test_end_session_endpoint(stub, idp):
    user = _new_user(idp)
    browser = idp.new_browser()
    session = stub.sign_in(idp, browser, user, scope=BASIC_SCOPE)
    post_logout = idp.relying_party.post_logout_redirect_uri
    evidence: dict[str, Any] = {}
    # Without id_token_hint.
    no_hint = idp.logout(browser, post_logout_redirect_uri=post_logout, client_id=idp.client_id, state="s0", confirm=False)
    evidence["without_id_token_hint"] = {"redirect": no_hint.url is not None, "confirmation": no_hint.confirmation, "page": no_hint.page[:120]}
    # A post-logout URI that is not registered.
    bad_uri = idp.logout(browser, id_token_hint=session.id_token, post_logout_redirect_uri=f"{stub.origin}/other", client_id=idp.client_id, confirm=False)
    evidence["uri_not_registered"] = {"redirect": bad_uri.url is not None, "page": bad_uri.page[:120]}
    assert bad_uri.url is None
    assert stub.sign_in(idp, browser, scope=BASIC_SCOPE).prompted is False
    # id_token_hint, post_logout_redirect_uri, client_id, and state (the request of XA8): a redirect with no confirmation page.
    result = idp.logout(browser, id_token_hint=session.id_token, post_logout_redirect_uri=post_logout, client_id=idp.client_id, state="s1")
    assert (result.url, result.confirmation) == (f"{post_logout}?state=s1", False)
    evidence["with_id_token_hint"] = {"redirect": True, "confirmation": False, "state_returned": True}
    if idp.name == "keycloak":
        # Without id_token_hint, Keycloak shows a confirmation page.
        assert no_hint.url is None and no_hint.confirmation is True and "Do you want to log out?" in no_hint.page
        assert "Invalid redirect uri" in bad_uri.page
        # The request with id_token_hint ended the browser session.
        assert idp.list_sessions(user) == []
        with pytest.raises(idp_stack.CredentialsNeeded):
            stub.sign_in(idp, browser, scope=BASIC_SCOPE)
        evidence["idp_session_ended"] = True
    else:
        # Without id_token_hint, Authentik answers HTTP 400.
        assert no_hint.url is None and "HTTP 400" in no_hint.page
        # The request with id_token_hint did NOT end the browser session at Authentik (the default provider invalidation flow has no logout stage).
        assert len(idp.list_sessions(user)) == 1
        assert stub.sign_in(idp, browser, scope=BASIC_SCOPE).prompted is False
        evidence["idp_session_ended"] = False
    _record(idp.name, "end_session", evidence)


@contextmanager
def _short_tokens(idp: idp_stack.Idp, seconds: int) -> Generator[None]:
    """The access token and the ID token are valid for ``seconds`` only."""
    if isinstance(idp, idp_stack.Keycloak):
        before = idp.realm()["accessTokenLifespan"]
        idp.set_realm(accessTokenLifespan=seconds)
        try:
            yield
        finally:
            idp.set_realm(accessTokenLifespan=before)
    else:
        assert isinstance(idp, idp_stack.Authentik)
        before = idp.provider()["access_token_validity"]
        idp.patch_provider(access_token_validity=f"seconds={seconds}")
        try:
            yield
        finally:
            idp.patch_provider(access_token_validity=before)


def test_end_session_endpoint_accepts_an_expired_id_token_hint(stub, idp):
    """Claire keeps the ID token of the sign-in for the logout (XA8). The token is expired at that time (default life: Keycloak 300 seconds, Authentik 3600 seconds)."""
    user = _new_user(idp)
    default = stub.sign_in(idp, idp.new_browser(), user)
    assert default.id_claims["exp"] - default.id_claims["iat"] == (300 if idp.name == "keycloak" else 3600)
    with _short_tokens(idp, 2):
        browser = idp.new_browser()
        session = stub.sign_in(idp, browser, user, scope=BASIC_SCOPE)
        assert session.id_claims["exp"] - session.id_claims["iat"] == 2
        time.sleep(4)
        result = idp.logout(browser, id_token_hint=session.id_token, post_logout_redirect_uri=idp.relying_party.post_logout_redirect_uri, client_id=idp.client_id, state="s2", confirm=False)
    assert (result.url, result.confirmation) == (f"{idp.relying_party.post_logout_redirect_uri}?state=s2", False)
    _record(idp.name, "end_session_with_expired_id_token_hint", {"redirect": True, "confirmation": False})


def test_authentik_sends_logout_tokens_only_for_access_tokens_that_are_valid(stub, stack):
    """Authentik sends one logout token for each access token of the browser session that is not expired. A session whose access tokens are all expired (default life: 1 hour) gets no logout token: not at an administrator logout, and not when the person is disabled."""
    idp = stack.authentik
    user = _new_user(idp)
    with _short_tokens(idp, 2):
        first = stub.sign_in(idp, idp.new_browser(), user)
        second = stub.sign_in(idp, idp.new_browser(), user)
        time.sleep(4)
        idp.end_session(idp.list_sessions(user)[0])
        assert stub.logout_tokens(idp, first.sub, expect=0) == []
        idp.disable_user(user)
        assert stub.logout_tokens(idp, second.sub, expect=0) == []
    assert idp.list_sessions(user) == []
    # The removal still works: the refresh gives invalid_grant.
    after = stub.refresh(idp, second.refresh_token)
    assert after.outcome[:2] == INVALID_GRANT
    _record("authentik", "logout_token_when_access_tokens_expired", {"administrator_logout": False, "disable": False})


# --- Facts 4, 5, and 6: disable, delete, enable ---------------------------------


def test_disable_then_refresh_then_enable(stub, idp):
    user = _new_user(idp)
    _browser, session = _sso_then_offline(stub, idp, user)
    idp.disable_user(user)
    assert idp.user(user).enabled is False
    disabled = stub.refresh(idp, session.refresh_token)
    assert disabled.outcome[:2] == INVALID_GRANT
    with pytest.raises(idp_stack.LoginFailed):
        stub.sign_in(idp, idp.new_browser(), user)
    if idp.name == "keycloak":
        # No logout token at disable. The sessions stay in Keycloak.
        assert stub.logout_tokens(idp, session.sub, expect=0) == []
        assert disabled.outcome == (400, "invalid_grant", "User disabled")
        assert idp.list_sessions(user) == [session.sid] and idp.list_offline_sessions(user) == [session.sid]
        logout_token = None
    else:
        # Authentik deletes the sessions and the tokens of the user, and sends one logout token with sub and sid (the access token of the session is valid).
        posts = stub.logout_tokens(idp, session.sub, expect=1)
        assert len(posts) == 1
        _check_logout_post(idp, posts[0], session)
        assert idp.list_sessions(user) == []
        logout_token = sorted(posts[0]["claims"])
    _next_second()
    idp.enable_user(user)
    enabled = stub.refresh(idp, session.refresh_token)
    if idp.name == "keycloak":
        # The old offline token is valid again.
        assert enabled.outcome == OK
    else:
        # The old token was deleted at disable. A new sign-in is necessary.
        assert enabled.outcome[:2] == INVALID_GRANT
    again = stub.sign_in(idp, idp.new_browser(), user)
    assert again.sub == session.sub and "refresh_token" in again.tokens
    _record(idp.name, "disable", {"refresh_while_disabled": disabled.outcome, "logout_token_claims_at_disable": logout_token, "old_refresh_token_after_enable": enabled.outcome, "new_sign_in_after_enable_same_sub": True})


def test_delete_then_refresh(stub, idp):
    user = _new_user(idp)
    _browser, session = _sso_then_offline(stub, idp, user)
    idp.delete_user(user)
    assert idp.user(user) is None
    deleted = stub.refresh(idp, session.refresh_token)
    assert deleted.outcome[:2] == INVALID_GRANT
    if idp.name == "keycloak":
        # No logout token at delete.
        assert stub.logout_tokens(idp, session.sub, expect=0) == []
        assert deleted.outcome == (400, "invalid_grant", "Offline user session not found")
        logout_token = None
    else:
        posts = stub.logout_tokens(idp, session.sub, expect=1)
        assert len(posts) == 1
        _check_logout_post(idp, posts[0], session)
        logout_token = sorted(posts[0]["claims"])
    # A user with the same name that is made again is a different subject. The old token stays not valid.
    idp.create_user(user, secrets.token_urlsafe(18))
    again = stub.sign_in(idp, idp.new_browser(), user)
    assert again.sub != session.sub
    old_token = stub.refresh(idp, session.refresh_token)
    assert old_token.outcome[:2] == INVALID_GRANT
    _record(idp.name, "delete", {"refresh_after_delete": deleted.outcome, "logout_token_claims_at_delete": logout_token, "same_name_again_has_new_sub": True})


# --- Fact 7: session expiry -----------------------------------------------------


@contextmanager
def _short_sessions(idp: idp_stack.Idp, seconds: int) -> Generator[None]:
    if isinstance(idp, idp_stack.Keycloak):
        realm = idp.realm()
        idp.set_realm(ssoSessionMaxLifespan=seconds, ssoSessionIdleTimeout=seconds)
        try:
            yield
        finally:
            idp.set_realm(ssoSessionMaxLifespan=realm["ssoSessionMaxLifespan"], ssoSessionIdleTimeout=realm["ssoSessionIdleTimeout"])
    else:
        assert isinstance(idp, idp_stack.Authentik)
        before = idp.login_stage()["session_duration"]
        idp.patch_login_stage(session_duration=f"seconds={seconds}")
        try:
            yield
        finally:
            idp.patch_login_stage(session_duration=before)


def test_session_expiry_sends_no_logout_token(stub, idp):
    """The browser session at the IdP expires after 4 seconds. No logout token comes in the 10 seconds after that, and the offline token stays valid."""
    user = _new_user(idp)
    with _short_sessions(idp, 4):
        browser, session = _sso_then_offline(stub, idp, user)
        time.sleep(6)
        assert stub.logout_tokens(idp, session.sub, expect=0) == []
        with pytest.raises(idp_stack.CredentialsNeeded):
            stub.sign_in(idp, browser)
        assert stub.logout_tokens(idp, session.sub, expect=0, quiet=2) == []
    after = stub.refresh(idp, session.refresh_token)
    assert after.outcome == OK
    _record(idp.name, "session_expiry", {"logout_token_in_10_s_after_expiry": False, "offline_refresh_after_expiry": after.outcome})


# --- Fact 10: Authentik ---------------------------------------------------------


def test_authentik_provider_setup(stub, stack):
    idp = stack.authentik
    provider = idp.provider()
    facts = {key: provider[key] for key in ("client_type", "sub_mode", "issuer_mode", "logout_method", "logout_uri", "include_claims_in_id_token", "refresh_token_threshold", "refresh_token_validity", "access_token_validity")}
    _record("authentik", "provider", {**facts, "signing_key_set": provider["signing_key"] is not None, "redirect_uris": provider["redirect_uris"]})
    assert provider["signing_key"] is not None
    assert facts == {"client_type": "confidential", "sub_mode": "hashed_user_id", "issuer_mode": "per_provider", "logout_method": "backchannel", "logout_uri": idp.relying_party.backchannel_logout_url, "include_claims_in_id_token": True, "refresh_token_threshold": "seconds=0", "refresh_token_validity": "days=30", "access_token_validity": "hours=1"}
    # Back-channel logout is the provider field logout_uri with logout_method "backchannel". The post-logout URI is a redirect URI of the type "logout".
    assert provider["redirect_uris"] == [{"matching_mode": "strict", "url": idp.relying_party.redirect_uri, "redirect_uri_type": "authorization"}, {"matching_mode": "strict", "url": idp.relying_party.post_logout_redirect_uri, "redirect_uri_type": "logout"}]
    # The subject mode changes the claim sub: "user_uuid" gives the UUID of the user.
    user = _new_user(idp)
    hashed = stub.sign_in(idp, idp.new_browser(), user)
    idp.patch_provider(sub_mode="user_uuid")
    try:
        by_uuid = stub.sign_in(idp, idp.new_browser(), user)
    finally:
        idp.patch_provider(sub_mode="hashed_user_id")
    assert re.fullmatch(r"[0-9a-f]{64}", hashed.sub) and re.fullmatch(r"[0-9a-f-]{36}", by_uuid.sub)


def test_authentik_without_a_signing_key_signs_with_hs256(stub, stack):
    idp = stack.authentik
    user = _new_user(idp)
    key = idp.provider()["signing_key"]
    idp.patch_provider(signing_key=None)
    try:
        document = idp.discovery()
        jwks = httpx.get(document["jwks_uri"]).json()
        session = stub.sign_in(idp, idp.new_browser(), user)
        idp.end_sessions(user)
        posts = stub.logout_tokens(idp, session.sub, expect=1)
    finally:
        idp.patch_provider(signing_key=key)
    _record("authentik", "without_signing_key", {"id_token_signing_alg_values_supported": document["id_token_signing_alg_values_supported"], "jwks": jwks, "id_token_header": session.id_header, "logout_token_header": posts[0]["header"]})
    assert document["id_token_signing_alg_values_supported"] == ["HS256"] and jwks == {}
    assert session.id_header == {"alg": "HS256", "typ": "JWT"}
    assert posts[0]["header"] == {"alg": "HS256", "typ": "logout+jwt"}
    assert idp.discovery()["id_token_signing_alg_values_supported"] == ["RS256"]
