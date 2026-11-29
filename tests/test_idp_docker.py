"""Development test only: the Claire server with a real Keycloak and a real Authentik (EXTERNAL_IDP_LOGIN_COMPLETION_DESIGN.md Section 12.7, on the stack of Section 12.6).

Each test is one full flow of the interface between Claire and an IdP, for the two IdPs:

1. The entry check of the administrator reads the real discovery document and the real keys.
2. Trusted signup (XD1, XA4, XA14): a person of the IdP gets a Claire account, a session, and a grant. A person whom the claim filter does not accept gets no account.
3. Status check at the IdP (XA13, XA15, XA16): disable, enable, and delete of the person at the IdP.
4. Back-channel logout (XD3, XA6): a logout at the IdP ends the Claire session, and the account stays.
5. A logout token of a removal (XA6, XM2): the status check that the logout token starts suspends the account at once.
6. Step-up through the IdP (Section 12.3, XM4, XM5) with the step-up settings of each IdP.
7. Claire logout (XA8): the browser goes to the end-session endpoint of the IdP.

The parts of the test
---------------------
- The IdPs: `tests/idp_stack.py` (Keycloak and Authentik in Docker, login drivers with no browser).
- The Claire server: a real `serve-api` process on a new data directory. It listens on `0.0.0.0`, because a container does not reach a listener on `127.0.0.1`.
- The public origin of the Claire server is `http://<address of host.docker.internal>:<port>` (`IdpStack.host_gateway_ip`, the gateway address of the default bridge). The browser of the test and the IdP containers use this one origin. Claire answers only to its public host name: a request with the `Host` header `host.docker.internal:<port>` gets HTTP 421, thus the back-channel logout URL of `idp_stack.claire_relying_party` (`idp_stack.container_url`) does not work with a Claire server. The URLs that the test puts into the IdPs are the three URLs that `GET /api/admin/idp` shows to the administrator.
- The administrator configures the IdP entries through `PUT /api/admin/idp` and `PUT /api/admin/idp/{id}/secret`. An `http` issuer is valid because the server runs with `CLAIRE_ENVIRONMENT=development`.
- The status check has no HTTP route. The test calls `idp_status.check_account` and `idp_status.run_cycle` in the test process, on the data directory of the server. The scheduler of the server process calls the same functions; in this test its first cycle is one day after the start (the launcher changes the start delay), thus only the test and a logout token start a check. Two processes must not use one refresh token at the same time (Authentik refuses the second use), thus each test waits until the check that a logout token started in the server is complete.

The tests start containers, thus they run only with `CB_IDP_TEST=1` and a Docker daemon. `CB_IDP_REUSE_RUN_DIR` uses a stack that runs and does not stop it.

Run: `CB_IDP_TEST=1 uv run pytest tests/test_idp_docker.py -q -p no:cacheprovider --basetemp=<a short private folder>`.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import os
import secrets
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Generator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx
import pytest

from claire.api.accounts_routes import idp_status
from claire.api.accounts_routes.common import build_context
from claire.api.security import WebRuntimeConfig
from claire.store import accounts as accounts_store
from claire.store import auth_db
from claire.store import db as dbm
from claire.store.secrets import get_secret_service
from tests import idp_stack

pytestmark = pytest.mark.skipif(os.environ.get("CB_IDP_TEST") != "1", reason="set CB_IDP_TEST=1 to run the IdP tests in Docker")

ADMIN_USERNAME = "admin_kim"
ADMIN_PASSWORD = "AdminPassword123!"
# The step-up settings that the setup steps recommend for each IdP (XM4, XM5): `reauth_max_age`, `reauth_session`.
REAUTH_SETTINGS = {"keycloak": (0, "same"), "authentik": (1, "new")}
HTTP_TIMEOUT = 30.0

# The server process of the test. It is `serve-api` with one change: the scheduler of the status check does not start its first cycle during the test (see the module text).
_SERVER_LAUNCHER = """
import sys

from claire_bible.bootstrap import configure

configure()
from claire.api.accounts_routes import idp_status

assert idp_status.IDP_ACCOUNT_CHECK_START_DELAY_SECONDS == 60.0
idp_status.IDP_ACCOUNT_CHECK_START_DELAY_SECONDS = 86400.0
from claire_bible.cli import main

sys.exit(main(["serve-api"]))
"""


@dataclass
class _Settings:
    """The settings of the server process that the status check of the test process needs."""

    db_file: Path
    data_dir: Path
    public_url: str
    environment: str = "development"
    cors_allowed_origins: str = ""


class ClaireBrowser:
    """One browser profile at the Claire server: a cookie jar and an HTTP client that follows no redirect. A request that is not a `GET` has the headers of a same-origin request."""

    def __init__(self, origin: str) -> None:
        self.origin = origin
        self._client = httpx.Client(base_url=origin, timeout=HTTP_TIMEOUT, follow_redirects=False)

    def get(self, url: str, **kwargs: Any) -> httpx.Response:
        return self._client.get(url, **kwargs)

    def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        headers = {"Origin": self.origin, "Sec-Fetch-Site": "same-origin", **kwargs.pop("headers", {})}
        return self._client.request(method, url, headers=headers, **kwargs)

    def post(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("POST", url, **kwargs)

    @property
    def session(self) -> str | None:
        """The value of the session cookie."""
        return self._client.cookies.get("claire_session")

    def signed_in(self) -> bool:
        """True when the session of this browser works for a route that needs an owner. In network mode, Claire answers a request with no valid session with 404."""
        status = self.get("/api/me/identities").status_code
        assert status in (200, 404), status
        return status == 200


class ClaireServer:
    """A real Claire API process, and the access of the test to its data directory."""

    def __init__(self, root: Path, host: str) -> None:
        self.root = root
        self.data_dir = root / "data"
        self.db_file = self.data_dir / "claire.db"
        self.port = idp_stack.free_port()
        self.origin = f"http://{host}:{self.port}"
        self.log_file = root / "serve-api.log"
        self.process: subprocess.Popen | None = None
        self.admin = ClaireBrowser(self.origin)
        settings = _Settings(db_file=self.db_file, data_dir=self.data_dir, public_url=self.origin)
        self.ctx = build_context(settings, WebRuntimeConfig.from_settings(settings))

    def start(self) -> None:
        env = {key: value for key, value in os.environ.items() if not key.startswith(("CLAIRE_", "CB_"))}
        env.update(
            CLAIRE_APP_ROOT=str(self.root),
            CLAIRE_ENVIRONMENT="development",
            CLAIRE_PROVIDER="mock",
            CLAIRE_DB_PATH=str(self.db_file),
            CB_DATA_DIR=str(self.data_dir),
            CLAIRE_INJECT_HOST="0.0.0.0",
            CLAIRE_INJECT_PORT=str(self.port),
            CLAIRE_FQDN=urlsplit(self.origin).netloc,
            CLAIRE_INJECT_TOKEN=secrets.token_urlsafe(32),
            PYTHONDONTWRITEBYTECODE="1",
        )
        migrate = subprocess.run([sys.executable, "-m", "claire_bible.cli", "migrate"], cwd=self.root, env=env, capture_output=True, text=True)
        assert migrate.returncode == 0, migrate.stdout + migrate.stderr
        conn = dbm.connect_existing(self.db_file)
        try:
            store = accounts_store.AccountStore(conn)
            store.complete_setup(1, username=ADMIN_USERNAME, display_name="Admin Kim")
            store.set_setting("mode", "network", updated_by=1)
        finally:
            conn.close()
        auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(self.data_dir))
        try:
            auth_db.set_password(auth_conn, 1, ADMIN_PASSWORD, username=ADMIN_USERNAME)
        finally:
            auth_conn.close()
        with self.log_file.open("w") as output:
            self.process = subprocess.Popen([sys.executable, "-c", _SERVER_LAUNCHER], cwd=self.root, env=env, stdout=output, stderr=subprocess.STDOUT, text=True)
        deadline = time.monotonic() + 90
        while True:
            assert self.process.poll() is None, f"serve-api stopped with {self.process.returncode}:\n{self.log()}"
            try:
                if httpx.get(f"{self.origin}/health", timeout=2).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            assert time.monotonic() < deadline, f"serve-api did not start in time:\n{self.log()}"
            time.sleep(0.2)

    def stop(self) -> None:
        if self.process is None or self.process.poll() is not None:
            return
        self.process.terminate()
        try:
            self.process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()

    def log(self, tail: int = 4000) -> str:
        """The last characters of the output of the server process."""
        return self.log_file.read_text(errors="replace")[-tail:] if self.log_file.exists() else ""

    def configure(self, stack: idp_stack.IdpStack) -> None:
        """The administrator makes one trusted IdP entry for each IdP, sets its client secret, and puts the URLs of the entry into the IdP."""
        login = self.admin.post("/login", data={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD})
        assert login.status_code == 303, login.text
        entries = [
            {
                "id": idp.name,
                "type": "oidc",
                "display_name": idp.name.capitalize(),
                "client_id": idp.client_id,
                "issuer": idp.issuer,
                "scopes": list(idp.scopes),
                "enabled": True,
                "allow_signup": True,
                "trusted_signup": True,
                # Only a person of the group `claire-users` can sign up (XA4).
                "signup_claim": "groups",
                "signup_claim_values": [idp_stack.GROUP],
                "reauth_max_age": REAUTH_SETTINGS[idp.name][0],
                "reauth_session": REAUTH_SETTINGS[idp.name][1],
            }
            for idp in stack.idps.values()
        ]
        saved = self.admin.request("PUT", "/api/admin/idp", json={"providers": entries})
        assert saved.status_code == 200, saved.text
        for idp in stack.idps.values():
            secret = self.admin.request("PUT", f"/api/admin/idp/{idp.name}/secret", json={"client_secret": idp.client_secret})
            assert (secret.status_code, secret.json()) == (200, {"ok": True, "secret_configured": True}), secret.text
        shown = self.admin.get("/api/admin/idp").json()["providers"]
        assert [item["id"] for item in shown] == list(stack.idps)
        for item in shown:
            assert (item["warnings"], item["secret_configured"]) == ([], True), item
            # The three URLs that the administrator copies from `/admin/idp` into the IdP.
            assert (item["callback_url"], item["post_logout_redirect_url"], item["backchannel_logout_url"]) == (f"{self.origin}/auth/oidc/{item['id']}/callback", f"{self.origin}/login", f"{self.origin}/auth/oidc/{item['id']}/backchannel-logout")
            stack.idps[item["id"]].set_relying_party(idp_stack.RelyingParty(redirect_uri=item["callback_url"], post_logout_redirect_uri=item["post_logout_redirect_url"], backchannel_logout_url=item["backchannel_logout_url"]))

    def browser(self) -> ClaireBrowser:
        return ClaireBrowser(self.origin)

    # The state of the server, read from its data directory.

    def account(self, username: str) -> tuple[int, str] | None:
        """The ID and the status of the account with this USERNAME, or None."""
        conn = dbm.connect_existing(self.db_file)
        try:
            row = conn.execute("SELECT id, status FROM accounts WHERE username = ?", (username,)).fetchone()
            return None if row is None else (int(row[0]), str(row[1]))
        finally:
            conn.close()

    def account_count(self) -> int:
        conn = dbm.connect_existing(self.db_file)
        try:
            return int(conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0])
        finally:
            conn.close()

    def status(self, account_id: int) -> str:
        conn = dbm.connect_existing(self.db_file)
        try:
            return str(conn.execute("SELECT status FROM accounts WHERE id = ?", (account_id,)).fetchone()[0])
        finally:
            conn.close()

    def expire_step_up(self, account_id: int) -> None:
        """Move the authentication time of the sessions of the account one hour back: the step-up window (15 minutes) is then over."""
        conn = dbm.connect_existing(self.db_file)
        try:
            conn.execute("UPDATE auth_sessions SET authenticated_at = authenticated_at - 3600 WHERE account_id = ?", (account_id,))
            conn.commit()
        finally:
            conn.close()

    def grant(self, account_id: int) -> auth_db.IdpAccountGrant | None:
        """The grant row of the account, with the token."""
        auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(self.data_dir))
        try:
            return auth_db.get_idp_account_grant(auth_conn, account_id, secret_service=get_secret_service(self.data_dir / "auth" / "master.key"))
        finally:
            auth_conn.close()

    def links(self, account_id: int) -> list[tuple[str, str, bool]]:
        """The links of the account: IdP entry, subject, and "the signup that made the account made this link"."""
        auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(self.data_dir))
        try:
            return [(link.provider_id, link.sub, bool(link.created_account)) for link in auth_db.list_account_identities(auth_conn, account_id=account_id)]
        finally:
            auth_conn.close()

    def audit(self, action: str, account_id: int) -> list[dict[str, Any]]:
        """The details of the audit records of one action for one account, the oldest first."""
        auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(self.data_dir))
        try:
            return [row["detail"] for row in reversed(auth_db.list_admin_audit(auth_conn, limit=1000)) if row["action"] == action and row["target_account_id"] == account_id]
        finally:
            auth_conn.close()

    def status_report(self) -> dict[str, Any]:
        """The state of the status check that `/admin/idp` shows to the administrator."""
        return self.admin.get("/api/admin/idp").json()["status_check"]

    # The status check (the work of the scheduler), in the test process.

    def check(self, account_id: int) -> str:
        return asyncio.run(idp_status.check_account(self.ctx, account_id))

    def run_cycle(self) -> dict[str, int]:
        return asyncio.run(idp_status.run_cycle(self.ctx))

    def wait(self, description: str, condition: Callable[[], Any], timeout: float = 30.0) -> Any:
        """Call `condition` until it gives a true value."""
        deadline = time.monotonic() + timeout
        while True:
            result = condition()
            if result:
                return result
            assert time.monotonic() < deadline, f"{description}: not in {timeout:.0f} s. Server log:\n{self.log()}"
            time.sleep(0.2)

    def wait_for_logout_tokens(self, account_id: int, since: float, count: int = 1) -> list[dict[str, Any]]:
        """Wait until the server applied `count` logout tokens for the account, and until the status check that a logout token started after the time `since` is complete (the server runs that check after its answer to the IdP). Return the audit details of the logout tokens. The account must be `active` before the logout token: the check records no result for another account."""
        self.wait(f"{count} logout token(s) for account {account_id}", lambda: len(self.audit("idp.backchannel_logout", account_id)) >= count)

        def _checked() -> bool:
            grant = self.grant(account_id)
            return grant is not None and grant.last_check_at is not None and grant.last_check_at >= since

        self.wait(f"the status check after the logout token for account {account_id}", _checked)
        return self.audit("idp.backchannel_logout", account_id)


@dataclass
class Person:
    """A person of the IdP with a Claire account."""

    idp_username: str
    username: str
    account_id: int
    browser: ClaireBrowser
    idp_browser: idp_stack.Browser


def _new_user(idp: idp_stack.Idp, groups: tuple[str, ...] = (idp_stack.GROUP,)) -> str:
    """A new person at the IdP for one test, in the group that the signup filter accepts."""
    username = f"user-{secrets.token_hex(4)}"
    idp.create_user(username, secrets.token_urlsafe(18), groups=groups)
    return username


def _next_second() -> None:
    """Keycloak compares token times in full seconds: an administrator operation in the same second as the sign-in does not show its effect."""
    time.sleep(1.2)


def _sign_in(claire: ClaireServer, idp: idp_stack.Idp, browser: ClaireBrowser, idp_browser: idp_stack.Browser, idp_username: str | None = None, *, json: bool = False) -> tuple[httpx.Response, bool]:
    """One sign-in through the IdP entry: Claire sends the browser to the IdP, the person signs in there, and the browser brings the code to the callback of Claire. Without `idp_username`, the IdP must know the browser (single sign-on; `CredentialsNeeded` if it asks). Return the answer of the callback and "the IdP asked for the password"."""
    start = browser.get(f"/auth/oidc/{idp.name}/start")
    assert start.status_code == 302, start.text
    result = idp.login(idp_browser, start.headers["location"], idp_username, idp.users[idp_username].password if idp_username else None)
    assert result.url.startswith(f"{claire.origin}/auth/oidc/{idp.name}/callback?"), result.url
    return browser.get(result.url, headers={"Accept": "application/json"} if json else {}), result.prompted


def _sign_up(claire: ClaireServer, idp: idp_stack.Idp, idp_username: str, *, idp_browser: idp_stack.Browser | None = None, single_sign_on: bool = False) -> Person:
    """The trusted signup of a person of the IdP: the first sign-in gives the signup form, and the submit makes the account and signs the person in."""
    browser = claire.browser()
    idp_browser = idp_browser or idp.new_browser()
    callback, prompted = _sign_in(claire, idp, browser, idp_browser, None if single_sign_on else idp_username)
    assert prompted is not single_sign_on
    assert (callback.status_code, callback.headers.get("location")) == (303, "/auth/oidc/signup"), callback.text
    form = browser.get("/auth/oidc/signup")
    # The form names the IdP entry and the identity that the account gets.
    assert form.status_code == 200 and idp.name.capitalize() in form.text and f"{idp_username}@idp.test" in form.text
    username = f"u{idp.name[0]}{secrets.token_hex(4)}"
    done = browser.post("/auth/oidc/signup", data={"username": username, "display_name": f"Person of {idp.name}"})
    assert (done.status_code, done.headers.get("location")) == (303, f"/@{username}/"), done.text
    account = claire.account(username)
    assert account is not None and account[1] == "active"
    assert browser.signed_in()
    return Person(idp_username=idp_username, username=username, account_id=account[0], browser=browser, idp_browser=idp_browser)


def _keycloak_browser_session(idp: idp_stack.Idp, idp_browser: idp_stack.Browser, idp_username: str) -> None:
    """Give the browser a session at Keycloak before the sign-in to Claire, as a person has it who uses a different application of the organization. Without it, the sign-in to Claire, which asks for `offline_access`, leaves no browser session at Keycloak (XM1): no single sign-on, and no logout token for a logout. The authorization code of this request is not used."""
    challenge = base64.urlsafe_b64encode(hashlib.sha256(secrets.token_urlsafe(48).encode()).digest()).rstrip(b"=").decode()
    query = {"response_type": "code", "client_id": idp.client_id, "redirect_uri": idp.relying_party.redirect_uri, "scope": "openid", "state": secrets.token_urlsafe(8), "nonce": secrets.token_urlsafe(8), "code_challenge": challenge, "code_challenge_method": "S256"}
    result = idp.login(idp_browser, f"{idp.discovery()['authorization_endpoint']}?{urlencode(query)}", idp_username, idp.users[idp_username].password)
    assert result.prompted is True and result.code


def _sign_up_with_idp_session(claire: ClaireServer, idp: idp_stack.Idp, idp_username: str) -> Person:
    """A signup after which the person has a browser session at the IdP that the Claire session knows (`sid`)."""
    idp_browser = idp.new_browser()
    if idp.name == "keycloak":
        _keycloak_browser_session(idp, idp_browser, idp_username)
    person = _sign_up(claire, idp, idp_username, idp_browser=idp_browser, single_sign_on=idp.name == "keycloak")
    assert len(idp.list_sessions(idp_username)) == 1
    return person


def _is_address_of_this_host(address: str) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind((address, 0))
        return True
    except OSError:
        return False


@contextlib.contextmanager
def _no_backchannel_logout(idp: idp_stack.Idp) -> Generator[None]:
    """The IdP sends no logout token to Claire."""
    url = idp.relying_party.backchannel_logout_url
    idp.set_backchannel_logout("")
    try:
        yield
    finally:
        idp.set_backchannel_logout(url)


# --- Fixtures -----------------------------------------------------------------


@pytest.fixture(scope="module")
def stack():
    if not idp_stack.docker_available():
        pytest.skip("Docker is not available")
    reuse = os.environ.get("CB_IDP_REUSE_RUN_DIR")
    if reuse:
        yield idp_stack.load(Path(reuse))
        return
    # The run directory is in the ignored folder .dev of the repository, not in /tmp: the containers mount it for the full run.
    project = f"claire-idp-docker-{secrets.token_hex(4)}"
    # The URLs of the Claire server need the address that the containers have for the host. The stack knows it after its start, thus the fixture `claire` sets the URLs.
    not_known = "http://127.0.0.1:9"
    running = idp_stack.start(keycloak=idp_stack.claire_relying_party(not_known, "keycloak"), authentik=idp_stack.claire_relying_party(not_known, "authentik"), run_dir=idp_stack.REPO_ROOT / ".dev" / project, project=project)
    try:
        yield running
    finally:
        idp_stack.stop(running.run_dir, running.project)
        assert idp_stack.leftovers(running.project) == []
        assert not Path(running.run_dir).exists()


@pytest.fixture(scope="module")
def claire(stack, tmp_path_factory):
    if not _is_address_of_this_host(stack.host_gateway_ip):
        pytest.skip(f"the address of host.docker.internal in the containers ({stack.host_gateway_ip}) is not an address of this host: the browser of the test and the IdP containers cannot use one origin for the Claire server")
    with pytest.MonkeyPatch.context() as patch:
        # The server process gets no `CLAIRE_` variable of this process. The test process reads the data directory with the same master key file, thus it must not use a key from a variable.
        patch.delenv("CLAIRE_SECRET_KEY", raising=False)
        server = ClaireServer(tmp_path_factory.mktemp("claire"), stack.host_gateway_ip)
        try:
            server.start()
            server.configure(stack)
            yield server
        finally:
            server.stop()


@pytest.fixture(params=["keycloak", "authentik"])
def idp(request, stack, claire):
    return stack.idps[request.param]


# --- Flows --------------------------------------------------------------------


def test_admin_entry_check(claire, idp):
    """`POST /api/admin/idp/{id}/check` reads the discovery document and the keys of the real IdP and reports what Claire needs (Section 12.2)."""
    check = claire.admin.post(f"/api/admin/idp/{idp.name}/check")
    assert check.status_code == 200, check.text
    report = check.json()
    document = idp.discovery()
    assert report["discovery"] == {"reachable": True, "error": None}
    # Authentik has an issuer with a `/` at the end, Keycloak has not: the two match the configured issuer.
    assert report["issuer"] == {"configured": idp.issuer, "document": document["issuer"], "match": True}
    assert report["endpoints"] == {name: document[name] for name in ("authorization_endpoint", "token_endpoint", "jwks_uri", "end_session_endpoint")}
    assert report["backchannel_logout_supported"] is True and report["backchannel_logout_session_supported"] is True
    assert "RS256" in report["signing_algorithms"]["accepted"] and report["offline_access_listed"] is True
    assert (report["jwks"]["reachable"], report["jwks"]["error"]) == (True, None) and "RSA" in report["jwks"]["key_types"]
    assert report["secret_configured"] is True


def test_trusted_signup(claire, idp):
    """XD1, XA4, XA14: `alice` (in the group of the claim filter) signs in through the IdP, gets the signup form, and has an account, a session, a link, and a grant after the submit. `bob` (not in the group) gets no account. A later sign-in of `alice` signs her in to the same account."""
    accounts_before = claire.account_count()
    person = _sign_up(claire, idp, "alice")
    assert claire.account_count() == accounts_before + 1

    grant = claire.grant(person.account_id)
    assert grant is not None and grant.token
    assert (grant.provider_id, auth_db.issuer_key(grant.iss), grant.last_check_result, grant.suspended_by_idp_at) == (idp.name, auth_db.issuer_key(idp.issuer), None, None)
    if idp.name == "keycloak":
        # The subject of Keycloak is the ID of the user.
        assert grant.sub == idp.user("alice").id
    assert claire.links(person.account_id) == [(idp.name, grant.sub, True)]
    # The IdP manages the sign-in of the account (XD4).
    identities = person.browser.get("/api/me/identities").json()
    assert [(item["provider_id"], item["sub"], item["managed"]) for item in identities] == [(idp.name, grant.sub, True)]
    assert claire.audit("identity.signup", person.account_id) == [{"provider": idp.name, "invitation": False}]
    # The account is in the status check.
    report = claire.status_report()
    assert report["outside_check"] == [] and report["checked_accounts"] >= 1

    # `bob` is not in the group: no signup form and no account. Keycloak gives him no `groups` claim, Authentik gives an empty list.
    refused, _prompted = _sign_in(claire, idp, claire.browser(), idp.new_browser(), "bob", json=True)
    assert (refused.status_code, refused.json()["error"]) == (403, "invite_required"), refused.text
    assert "claire_session" not in refused.cookies and "claire_oidc_signup" not in refused.cookies
    assert claire.account_count() == accounts_before + 1

    # The next sign-in of `alice`, with the browser that she used at the IdP.
    again = claire.browser()
    if idp.name == "keycloak":
        # XM1: the first authorization asked for `offline_access`, thus Keycloak kept no browser session and asks for the password again.
        with pytest.raises(idp_stack.CredentialsNeeded):
            _sign_in(claire, idp, again, person.idp_browser)
        callback, _prompted = _sign_in(claire, idp, again, person.idp_browser, "alice")
    else:
        # Authentik knows the browser: single sign-on.
        callback, prompted = _sign_in(claire, idp, again, person.idp_browser)
        assert prompted is False
    assert (callback.status_code, callback.headers.get("location")) == (302, f"/@{person.username}/"), callback.text
    assert again.signed_in() and again.session != person.browser.session
    assert claire.account_count() == accounts_before + 1
    # Each sign-in of the account replaces the stored grant (XA14).
    newer = claire.grant(person.account_id)
    assert newer is not None and newer.token and newer.token != grant.token and newer.sub == grant.sub


def test_status_check_stops_a_person_whom_the_idp_removes(claire, idp):
    """XA13, XA15, XA16 (the guarantee of XD3): the status check keeps an active person, suspends the account of a person whom the IdP disabled or deleted, and a new sign-in after the enable brings the account back.

    The IdP sends no logout token in this test: the status check is the only signal, as it is for Keycloak always and for Authentik when the access tokens of the person are expired (XM8).
    """
    user = _new_user(idp)
    with _no_backchannel_logout(idp):
        person = _sign_up(claire, idp, user)
        first = claire.grant(person.account_id)
        assert first is not None and first.token

        # The person is active at the IdP: the check changes nothing. A second check uses the refresh token that the first check stored (Authentik refuses a used token, XM3).
        assert claire.check(person.account_id) == "ok"
        assert claire.check(person.account_id) == "ok"
        checked = claire.grant(person.account_id)
        assert checked is not None and (checked.last_check_result, checked.suspended_by_idp_at) == ("ok", None)
        if idp.name == "authentik":
            assert checked.token != first.token
        assert claire.status(person.account_id) == "active" and person.browser.signed_in()

        # The organization disables the person at the IdP.
        _next_second()
        idp.disable_user(user)
        assert claire.check(person.account_id) == "invalid_grant"
        assert claire.status(person.account_id) == "suspended"
        assert not person.browser.signed_in()
        suspended = claire.grant(person.account_id)
        assert suspended is not None and suspended.last_check_result == "invalid_grant" and suspended.suspended_by_idp_at is not None
        assert claire.audit("account.suspend_idp", person.account_id) == [{"provider": idp.name, "trigger": "scheduler"}]
        assert [(item["username"], item["status"], item["entry"]) for item in claire.status_report()["suspended_by_idp"] if item["username"] == person.username] == [(person.username, "suspended", idp.name)]
        # The check does not touch an account that is not active, and the IdP refuses the sign-in of the person.
        assert claire.check(person.account_id) == "skipped"
        with pytest.raises(idp_stack.LoginFailed):
            _sign_in(claire, idp, claire.browser(), idp.new_browser(), user)

        # The organization enables the person again. The account stays suspended until the person signs in through the IdP (XA16).
        idp.enable_user(user)
        assert claire.status(person.account_id) == "suspended"
        back = claire.browser()
        callback, _prompted = _sign_in(claire, idp, back, idp.new_browser(), user)
        assert (callback.status_code, callback.headers.get("location")) == (302, f"/@{person.username}/"), callback.text
        assert claire.status(person.account_id) == "active" and back.signed_in()
        assert claire.audit("account.resume_idp", person.account_id) == [{"provider": idp.name}]
        returned = claire.grant(person.account_id)
        assert returned is not None and returned.suspended_by_idp_at is None and returned.token != suspended.token
        assert claire.check(person.account_id) == "ok"

        # The organization deletes the person at the IdP. The cycle of the scheduler checks each account that has a grant.
        _next_second()
        idp.delete_user(user)
        counts = claire.run_cycle()
        assert counts.get("invalid_grant", 0) >= 1 and "error" not in counts, counts
        assert claire.status(person.account_id) == "suspended"
        assert not back.signed_in()
        assert claire.audit("account.suspend_idp", person.account_id) == [{"provider": idp.name, "trigger": "scheduler"}] * 2


def test_backchannel_logout_ends_the_claire_session(claire, idp):
    """XD3, XA6: the administrator of the IdP ends the browser session of the person at the IdP. The logout token of the IdP reaches the Claire server, and the Claire session of that IdP session does not work after it. A logout is not a removal: the account stays active, and the status check that the logout token started finds the person active.

    Keycloak: the person has a browser session at Keycloak before the sign-in to Claire. Without it, a sign-in that asks for `offline_access` leaves no browser session at Keycloak, and a logout sends no logout token (XM1).
    """
    # Claire answers only to its public host name: a logout URL with the name `host.docker.internal` does not reach the route.
    wrong_host = httpx.post(f"{claire.origin}/auth/oidc/{idp.name}/backchannel-logout", headers={"Host": f"{idp_stack.CONTAINER_HOST}:{claire.port}"}, data={"logout_token": "x"}, timeout=HTTP_TIMEOUT)
    assert wrong_host.status_code == 421
    not_a_token = httpx.post(f"{claire.origin}/auth/oidc/{idp.name}/backchannel-logout", data={"logout_token": "x"}, timeout=HTTP_TIMEOUT)
    assert (not_a_token.status_code, not_a_token.json()) == (400, {"error": "invalid_request"})

    user = _new_user(idp)
    person = _sign_up_with_idp_session(claire, idp, user)
    other = _sign_up(claire, idp, _new_user(idp))
    _next_second()

    since = time.time()
    idp.end_session(idp.list_sessions(user)[0])
    claire.wait("the Claire session ends after the logout at the IdP", lambda: not person.browser.signed_in())
    # The logout token had the `sid` of the IdP session and ended the one Claire session of it.
    assert claire.wait_for_logout_tokens(person.account_id, since) == [{"provider": idp.name, "by": "sid", "sessions": 1, "oauth_revoked": False}]
    assert claire.status(person.account_id) == "active"
    grant = claire.grant(person.account_id)
    assert grant is not None and (grant.last_check_result, grant.suspended_by_idp_at) == ("ok", None)
    # The session of a different person stays.
    assert other.browser.signed_in()

    # The person signs in again.
    again = claire.browser()
    callback, prompted = _sign_in(claire, idp, again, idp.new_browser(), user)
    assert prompted is True and (callback.status_code, callback.headers.get("location")) == (302, f"/@{person.username}/"), callback.text
    assert again.signed_in()


def test_logout_token_of_a_removal_suspends_the_account_at_once(claire, idp):
    """XA6 with XA13 and XA15: a logout token starts the status check of the account at once, with no wait for the scheduler. When the event behind the logout token made the grant not valid, Claire suspends the account. The person returns by a new sign-in (XA16).

    Authentik: the organization disables the person, and Authentik sends a logout token (the access token of the session is valid). Keycloak sends no logout token at disable or delete (XM8). The Keycloak event here is the administrator action "sign out" for all sessions of the user: it makes the offline token not valid, thus Claire suspends a person who is active at the IdP (XM2, owner principle OP1). Keycloak sends the logout token before it completes that action. The check of Claire runs after the answer to Keycloak and finds the grant not valid (measured: each time). A check that asks Keycloak before the action is complete gets a new token that stays valid, and Claire does not suspend the account.
    """
    user = _new_user(idp)
    person = _sign_up_with_idp_session(claire, idp, user)
    _next_second()

    since = time.time()
    if idp.name == "keycloak":
        idp.end_sessions(user)
    else:
        idp.disable_user(user)
    # The test does not call the status check: the logout token started it in the server. A logout token does not revoke OAuth tokens (`oauth_revoked`); the suspension has its own audit record.
    assert claire.wait_for_logout_tokens(person.account_id, since) == [{"provider": idp.name, "by": "sid", "sessions": 1, "oauth_revoked": False}]
    assert claire.status(person.account_id) == "suspended"
    assert not person.browser.signed_in()
    grant = claire.grant(person.account_id)
    assert grant is not None and grant.last_check_result == "invalid_grant" and grant.suspended_by_idp_at is not None
    assert claire.audit("account.suspend_idp", person.account_id) == [{"provider": idp.name, "trigger": "logout_token"}]

    # The return of the person.
    if idp.name == "authentik":
        idp.enable_user(user)
    _next_second()
    back = claire.browser()
    callback, _prompted = _sign_in(claire, idp, back, idp.new_browser(), user)
    assert (callback.status_code, callback.headers.get("location")) == (302, f"/@{person.username}/"), callback.text
    assert claire.status(person.account_id) == "active" and back.signed_in()
    assert claire.check(person.account_id) == "ok"


def test_step_up_through_the_idp(claire, idp):
    """Section 12.3, XM4, XM5: an account that the IdP manages has no password. For an action that needs a recent authentication, Claire sends the person to the IdP with `prompt=login` and the `max_age` of the entry, the IdP asks for the password again, and the action works after the callback.

    Keycloak (`reauth_max_age = 0`, `reauth_session = same`) keeps its session, and Claire marks the session of the browser. Authentik (`reauth_max_age = 1`, `reauth_session = new`) makes a new session and sends a logout token for the old one; the callback of Claire makes a new session.
    """
    max_age, session_mode = REAUTH_SETTINGS[idp.name]
    user = _new_user(idp)
    person = _sign_up_with_idp_session(claire, idp, user)
    new_username = f"{person.username}x"

    def _rename() -> httpx.Response:
        return person.browser.post("/api/me/username", json={"username": new_username})

    # The authentication of the session is one hour old.
    claire.expire_step_up(person.account_id)
    refused = _rename()
    assert (refused.status_code, refused.json()["error"]) == (401, "reauth_required"), refused.text
    # Authentik obeys `max_age=1` when the last sign-in is more than one second old.
    time.sleep(2.5)

    start = person.browser.post(f"/api/auth/reauth/oidc/{idp.name}/start", json={"return_to": "/account/security"})
    assert start.status_code == 200, start.text
    authorization_url = start.json()["authorization_url"]
    asked = dict(parse_qsl(urlsplit(authorization_url).query))
    assert (asked["prompt"], asked["max_age"]) == ("login", str(max_age))
    # The person has a browser session at the IdP, and the IdP asks for the password again.
    with pytest.raises(idp_stack.CredentialsNeeded):
        idp.login(person.idp_browser, authorization_url)
    since = time.time()
    result = idp.login(person.idp_browser, authorization_url, user, idp.users[user].password)
    assert result.prompted is True

    old_session = person.browser.session
    callback = person.browser.get(result.url)
    assert (callback.status_code, callback.headers.get("location")) == (303, "/account/security?reauth=done"), callback.text
    if session_mode == "same":
        assert person.browser.session == old_session
    else:
        # The new session replaces the session that started the step-up, and the logout token of Authentik for the old IdP session does not end the new one.
        assert person.browser.session != old_session
        claire.wait_for_logout_tokens(person.account_id, since)
        assert httpx.get(f"{claire.origin}/api/me/identities", cookies={"claire_session": old_session or ""}, timeout=HTTP_TIMEOUT).status_code == 404
    assert person.browser.signed_in()

    renamed = _rename()
    assert renamed.status_code == 200, renamed.text
    assert claire.account(new_username) == (person.account_id, "active")


def test_claire_logout_goes_to_the_end_session_endpoint(claire, idp):
    """XA8 (RP-initiated logout): the logout answer of Claire sends the browser to the end-session endpoint of the IdP with `id_token_hint`, `post_logout_redirect_uri`, and `client_id`. The IdP accepts the request with no confirmation page and returns the browser to the sign-in page of Claire.

    Keycloak ends its browser session. Authentik keeps its browser session (XM7).
    """
    user = _new_user(idp)
    person = _sign_up_with_idp_session(claire, idp, user)
    _next_second()

    since = time.time()
    logout = person.browser.post("/logout")
    assert logout.status_code == 303, logout.text
    target = urlsplit(logout.headers["location"])
    params = dict(parse_qsl(target.query))
    assert f"{target.scheme}://{target.netloc}{target.path}" == idp.discovery()["end_session_endpoint"]
    assert set(params) == {"id_token_hint", "post_logout_redirect_uri", "client_id"}
    assert (params["post_logout_redirect_uri"], params["client_id"]) == (f"{claire.origin}/login", idp.client_id)
    # The hint is the ID token of the sign-in of this person.
    _header, claims = idp_stack.decode_jwt(params["id_token_hint"])
    assert (claims["iss"], claims["aud"], claims["preferred_username"]) == (idp.issuer, idp.client_id, user)
    assert not person.browser.signed_in()

    # The browser follows the redirect (`Idp.logout` makes the same request from the parameters of Claire).
    result = idp.logout(person.idp_browser, **params)
    assert (result.url, result.confirmation) == (f"{claire.origin}/login", False), result.page
    assert person.browser.get(result.url).status_code == 200
    assert len(idp.list_sessions(user)) == (0 if idp.name == "keycloak" else 1)
    # The IdP sends a logout token for the session that Claire ended before: Claire accepts it, and the account stays.
    assert claire.wait_for_logout_tokens(person.account_id, since) == [{"provider": idp.name, "by": "sid", "sessions": 0, "oauth_revoked": False}]
    assert claire.status(person.account_id) == "active"
