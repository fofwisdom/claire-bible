"""Tests of the Mastodon-compatible client API (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md unit ``FNU5``).

The requests of the sign-in are the requests that the Flare application sends (observed 2026-12-13, ``FEDERATION.md`` Section 41): a form-encoded ``POST /api/v1/apps``, an authorization request without PKCE and without ``state``, and a form-encoded token request with the client secret.

The tests are at the interfaces of the unit: the OAuth server (the two API families), the token audience on the routes of Claire, the route policy table, and the route functions of Claire that a change goes through.
"""

from __future__ import annotations

import html
import re
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

from starlette.testclient import TestClient

from claire.api import security, server
from claire.api.mastodon_api import redirects, routes as api_routes, scopes
from claire.api.mastodon_api.entities import BOOST_INNER_OFFSET, OWN_BOOST_OFFSET, iso_time, item_id_of
from claire.store import client_db
from claire.store import db as dbm
from claire.store import federation_client as client_store
from tests.test_user_home_ap import MEMBER_PUBLIC_ID, PUBLIC_URL, _isolate, _prepare, _session  # noqa: F401  (``_isolate`` is an autouse fixture)

FLARE_REDIRECT = "flare://Callback/SignIn/Mastodon"
FLARE_SCOPES = "read write follow push"
FORM = {"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"}


def _app(settings: Any) -> Any:
    return server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))


def _cookie(session: str) -> dict[str, str]:
    return {"Cookie": f"claire_session={session}", "Origin": PUBLIC_URL}


def _register(tc: TestClient, *, scopes_text: str = FLARE_SCOPES, redirect_uri: str = FLARE_REDIRECT) -> dict[str, Any]:
    answer = tc.post("/api/v1/apps", content=urlencode({"client_name": "Flare", "redirect_uris": redirect_uri, "scopes": scopes_text, "website": "https://github.com/DimensionDev/Flare"}), headers=FORM)
    assert answer.status_code == 200, answer.text
    return answer.json()


def _sign_in(tc: TestClient, settings: Any, account_id: int, *, scope: str = FLARE_SCOPES) -> tuple[str, dict[str, Any]]:
    """The sign-in of an application as Flare does it. Return the access token and the application."""
    application = _register(tc, scopes_text=scope)
    session = _session(settings, account_id)
    query = {"client_id": application["client_id"], "response_type": "code", "redirect_uri": FLARE_REDIRECT, "scope": scope}
    page = tc.get("/oauth/authorize", params=query, headers={"Cookie": f"claire_session={session}"})
    assert page.status_code == 200, page.text
    # The approval is the first form of the consent page, with its hidden fields as a browser sends them.
    approve_form = page.text.split("<form", 2)[1].split("</form>", 1)[0]
    fields = {name: html.unescape(value) for name, value in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', approve_form)}
    assert fields["action"] == "approve" and fields["client_id"] == application["client_id"] and fields["scope"] == scopes.parse_scope(scope)
    approved = tc.post("/oauth/authorize", data=fields, headers=_cookie(session), follow_redirects=False)
    assert approved.status_code == 302, approved.text
    target = urlsplit(approved.headers["location"])
    assert f"{target.scheme}://{target.netloc}{target.path}" == FLARE_REDIRECT
    code = parse_qs(target.query)["code"][0]
    token = tc.post("/oauth/token", content=urlencode({"client_id": application["client_id"], "client_secret": application["client_secret"], "redirect_uri": FLARE_REDIRECT, "scope": scope, "code": code, "grant_type": "authorization_code"}), headers=FORM)
    assert token.status_code == 200, token.text
    return token.json()["access_token"], application


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _remote_item(settings: Any, account_id: int, number: int, *, announced: bool = False, mention: bool = False, reply_to: str | None = None) -> int:
    """Store a public post of another server as an item of the account, as the inbox path does."""
    conn = client_db.connect_client_existing(client_db.client_db_path(settings.db_file))
    try:
        item = {
            "object_iri": f"https://remote.example/notes/{number}", "url": f"https://remote.example/@bob/{number}", "type": "Note", "author": {"iri": "https://remote.example/users/bob", "name": "Bob", "handle": "@bob@remote.example"},
            "name": None, "summary": None, "sensitive": False, "content_html": f'<p>Post {number} <script>alert(1)</script><a href="https://remote.example/tags/x" onclick="x()">#x</a></p>', "language": "en",
            "attachments": [], "context": None, "in_reply_to": reply_to, "quote": None, "quote_authorized": None, "published_at": 1700001000.0 + number, "updated_at": None,
        }
        announcer = {"iri": "https://other.example/users/carol", "name": "Carol", "handle": "@carol@other.example"} if announced else None
        client_store.upsert_timeline_item(conn, account_id=account_id, item=item, announced_by=announcer, in_timeline=True, now=time.time(), mention=mention)
        conn.commit()
        return int(conn.execute("SELECT id FROM federation_timeline_items WHERE account_id=? AND object_iri=?", (account_id, item["object_iri"])).fetchone()[0])
    finally:
        conn.close()


def _tasks(settings: Any, account_id: int, *, fetches: bool = False) -> list[tuple[str, str | None]]:
    """The tasks of the account for the sidecar, oldest first: the thread fetches (``fetch_context``) only, or each other task."""
    conn = client_db.connect_client_existing(client_db.client_db_path(settings.db_file), readonly=True)
    try:
        rows = [(str(kind), target) for kind, target in conn.execute("SELECT kind, target_iri FROM federation_client_outbox WHERE account_id=? ORDER BY id", (account_id,)).fetchall()]
    finally:
        conn.close()
    return [row for row in rows if (row[0] == "fetch_context") == fetches]


def test_each_route_of_the_module_has_its_policy_entry() -> None:
    """Interface with ``security.ROUTE_POLICY``: each route is a public system route (the handler checks the token), and a ``GET`` route has its ``HEAD`` entry."""
    for method, path in api_routes.ROUTE_KEYS:
        rule = security.ROUTE_POLICY[(method, path)]
        assert (rule.access, rule.surface) == ("public", "system"), (method, path)
        if method == "GET":
            assert ("HEAD", path) in security.ROUTE_POLICY


def test_scope_rules_of_the_documentation() -> None:
    assert scopes.parse_scope(None) == "read"
    assert scopes.parse_scope("push follow write read read") == "read write follow push"
    assert scopes.allows("read write", "write:statuses") and scopes.allows("follow", "write:follows") and scopes.allows("read:statuses", "read:statuses")
    assert not scopes.allows("read", "write:statuses") and not scopes.allows("profile", "read:statuses") and not scopes.allows("follow", "read:statuses")
    assert scopes.covered_by("read:statuses write", "read write follow push") and not scopes.covered_by("write", "read")
    for bad in ("admin:read", "readonly", "read:everything"):
        try:
            scopes.parse_scope(bad)
        except scopes.MastodonScopeError:
            continue
        raise AssertionError(bad)


def test_redirect_address_rules_of_an_application() -> None:
    for good in (FLARE_REDIRECT, "https://app.example/callback", "http://127.0.0.1:7777/cb", redirects.OOB_REDIRECT_URI, "com.example.app:/oauth"):
        assert redirects.is_application_redirect_uri(good), good
    for bad in ("javascript:alert(1)", "data:text/html,x", "http://evil.example/cb", "file:///etc/passwd", "intent://x", "flare://x#frag", "flare://x y", "", "urn:other"):
        assert not redirects.is_application_redirect_uri(bad), bad
    assert redirects.form_action_source(FLARE_REDIRECT) == "flare:" and redirects.form_action_source("https://app.example/cb") is None
    assert redirects.redirect_uri_registered((FLARE_REDIRECT,), FLARE_REDIRECT) and not redirects.redirect_uri_registered((FLARE_REDIRECT,), "flare://Callback/Other")


def test_sign_in_of_an_application_and_the_first_screens(tmp_path: Path) -> None:
    """E2E of the unit: the requests of Flare from the registration to the home timeline."""
    settings, member_id = _prepare(tmp_path)
    plain_id = _remote_item(settings, member_id, 1)
    boost_id = _remote_item(settings, member_id, 2, announced=True)
    with TestClient(_app(settings), base_url=PUBLIC_URL) as tc:
        # Server data for the detection of the API, without a token.
        v2 = tc.get("/api/v2/instance")
        assert v2.status_code == 200 and v2.json()["domain"] == "127.0.0.1:8766" and v2.json()["version"].startswith("4.3.0 (compatible; claire-bible ")
        v1 = tc.get("/api/v1/instance")
        assert v1.status_code == 200 and v1.json()["uri"] == "127.0.0.1:8766" and v1.json()["configuration"]["statuses"]["max_characters"] == 5000
        assert tc.get("/api/v1/custom_emojis").json() == []

        token, application = _sign_in(tc, settings, member_id)
        assert application["redirect_uri"] == FLARE_REDIRECT and application["scopes"] == FLARE_SCOPES.split() and application["name"] == "Flare"

        me = tc.get("/api/v1/accounts/verify_credentials", headers=_bearer(token))
        assert me.status_code == 200, me.text
        account = me.json()
        assert (account["username"], account["acct"], account["display_name"]) == ("alice_home", "alice_home", "Alice Home")
        assert account["url"] == f"{PUBLIC_URL}/@alice_home" and account["uri"] == f"{PUBLIC_URL}/ap/actors/{MEMBER_PUBLIC_ID}"
        assert account["note"] == "<p>Exploring knowledge graphs.</p>" and account["source"]["privacy"] == "public" and account["statuses_count"] == 2
        assert account["avatar"] == f"{PUBLIC_URL}/static/mastodon_api/avatar.png" and tc.get("/static/mastodon_api/avatar.png").status_code == 200

        # The account by its number, the markers, and the application of the token.
        assert tc.get(f"/api/v1/accounts/{account['id']}", headers=_bearer(token)).json()["id"] == account["id"]
        assert tc.get("/api/v1/accounts/999999", headers=_bearer(token)).status_code == 404
        assert tc.get("/api/v1/markers", params={"timeline[]": "notifications"}, headers=_bearer(token)).json() == {}
        assert tc.get("/api/v1/apps/verify_credentials", headers=_bearer(token)).json()["name"] == "Flare"

        home = tc.get("/api/v1/timelines/home", params={"limit": "20"}, headers=_bearer(token))
        assert home.status_code == 200, home.text
        statuses = home.json()
        assert [status["id"] for status in statuses] == [str(boost_id), str(plain_id)]
        boost, plain = statuses
        # The HTML of another server is cleaned, and its author is an account with a number.
        assert plain["content"].startswith("<p>Post 1 ") and "script" not in plain["content"] and "onclick" not in plain["content"]
        assert plain["account"]["acct"] == "bob@remote.example" and plain["account"]["url"] == "https://remote.example/users/bob" and plain["visibility"] == "public" and plain["reblog"] is None
        # A boost is a status of the announcer with the post in ``reblog``; the two have different IDs.
        assert boost["account"]["acct"] == "carol@other.example" and boost["content"] == "" and boost["reblog"]["id"] == str(boost_id + BOOST_INNER_OFFSET) and boost["reblog"]["account"]["id"] == plain["account"]["id"]
        assert 'rel="next"' in home.headers["link"] and f"max_id={plain_id}" in home.headers["link"]
        # The cursors: the page below the boost, and the page above the plain post.
        assert [s["id"] for s in tc.get("/api/v1/timelines/home", params={"max_id": str(boost_id), "limit": "20"}, headers=_bearer(token)).json()] == [str(plain_id)]
        assert [s["id"] for s in tc.get("/api/v1/timelines/home", params={"min_id": str(plain_id)}, headers=_bearer(token)).json()] == [str(boost_id)]
        assert tc.get("/api/v1/timelines/home", params={"since_id": str(boost_id)}, headers=_bearer(token)).json() == []

        # The two forms of a status ID.
        assert tc.get(f"/api/v1/statuses/{boost_id}", headers=_bearer(token)).json()["reblog"]["id"] == boost["reblog"]["id"]
        assert tc.get(f"/api/v1/statuses/{boost['reblog']['id']}", headers=_bearer(token)).json()["reblog"] is None
        assert tc.get("/api/v1/statuses/424242", headers=_bearer(token)).status_code == 404

        # The grant is in the list of the account, with an end time OAUTH_APPLICATION_TOKEN_TTL after its issue (security review AUTH-2), and a revocation ends the token at once.
        grants = tc.get("/api/v1/me/oauth/grants", headers={"Cookie": f"claire_session={_session(settings, member_id)}"}).json()["grants"]
        assert [(g["client_name"], g["scope"], g["resource"]) for g in grants] == [("Flare", FLARE_SCOPES, f"{PUBLIC_URL}/api/mastodon")]
        assert abs(grants[0]["expires_at"] - (grants[0]["created_at"] + dbm.OAUTH_APPLICATION_TOKEN_TTL)) < 1.0
        revoked = tc.post("/oauth/revoke", content=urlencode({"client_id": application["client_id"], "client_secret": application["client_secret"], "token": token}), headers=FORM)
        assert revoked.status_code == 200
        assert tc.get("/api/v1/accounts/verify_credentials", headers=_bearer(token)).status_code == 401


def test_a_token_is_valid_for_its_api_family_only(tmp_path: Path) -> None:
    """Interface with ``security.AuthenticationMiddleware`` and the OAuth server: the two audiences do not mix, and a refusal has the form of the API."""
    settings, member_id = _prepare(tmp_path)
    with TestClient(_app(settings), base_url=PUBLIC_URL) as tc:
        token, application = _sign_in(tc, settings, member_id)
        # A token of this API on routes of Claire: no credential (the routes hide themselves with 404; ``/mcp`` gives 401).
        assert tc.get("/api/v1/me", headers=_bearer(token)).status_code == 404
        assert tc.get("/api/federation/timeline", headers=_bearer(token)).status_code == 404
        assert tc.post("/mcp", headers=_bearer(token), json={}).status_code == 401
        # A token of the MCP resource and a session are not valid on this API.
        conn = dbm.connect_existing(settings.db_file)
        try:
            mcp_token, _refresh = dbm.create_oauth_token(conn, client_id="cb_dcr_x", scope="write", resource=f"{PUBLIC_URL}/mcp", account_id=member_id)
        finally:
            conn.close()
        for headers in (_bearer(mcp_token), {"Cookie": f"claire_session={_session(settings, member_id)}"}, {}):
            refused = tc.get("/api/v1/timelines/home", headers=headers)
            assert refused.status_code == 401 and refused.json() == {"error": "The access token is invalid"}
        # The application cannot use the flows of the MCP family.
        assert tc.post("/oauth/device_authorization", data={"client_id": application["client_id"], "client_secret": application["client_secret"]}).json()["error"] == "unauthorized_client"
        assert tc.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": token, "client_id": application["client_id"], "client_secret": application["client_secret"]}).status_code == 400

        # Scope: a token with ``read`` cannot write, and a token with ``profile`` reads only the own account.
        read_token, _app2 = _sign_in(tc, settings, member_id, scope="read")
        assert tc.post("/api/v1/statuses", headers=_bearer(read_token), json={"status": "x"}).status_code == 403
        profile_token, _app3 = _sign_in(tc, settings, member_id, scope="profile")
        assert tc.get("/api/v1/accounts/verify_credentials", headers=_bearer(profile_token)).status_code == 200
        assert tc.get("/api/v1/timelines/home", headers=_bearer(profile_token)).json() == {"error": "This action is outside the authorized scopes"}


def test_authorization_rules_of_an_application(tmp_path: Path) -> None:
    """Interface with ``oauth.py``: the redirect address, the scope, PKCE, the client secret, and the one use of a code."""
    settings, member_id = _prepare(tmp_path)
    with TestClient(_app(settings), base_url=PUBLIC_URL) as tc:
        application = _register(tc, scopes_text="read")
        session = _session(settings, member_id)
        base = {"client_id": application["client_id"], "response_type": "code", "redirect_uri": FLARE_REDIRECT, "scope": "read"}
        cookie = {"Cookie": f"claire_session={session}"}
        # The consent page permits the form to go to the scheme of the application, shows the scope, and has no write choice of the MCP family.
        page = tc.get("/oauth/authorize", params=base, headers=cookie)
        assert page.status_code == 200 and " flare:" in page.headers["content-security-policy"].split("form-action", 1)[1].split(";", 1)[0]
        assert "write_choice" not in page.text and f"{PUBLIC_URL}/api/mastodon" in page.text
        # Refusals: an address that is not registered, a scope that is not registered, an MCP scope, a resource of the other family, PKCE with another method.
        for change, error in (({"redirect_uri": "flare://Callback/Other"}, "invalid_request"), ({"scope": "read write"}, "invalid_scope"), ({"scope": "readonly"}, "invalid_scope"), ({"resource": f"{PUBLIC_URL}/mcp"}, "invalid_target"), ({"code_challenge": "abc", "code_challenge_method": "plain"}, "invalid_request")):
            refused = tc.get("/oauth/authorize", params={**base, **change}, headers=cookie)
            assert (refused.status_code, refused.json()["error"]) == (400, error), change
        # An MCP client cannot use an address with an own scheme, and it still needs PKCE.
        assert tc.post("/oauth/register", json={"redirect_uris": [FLARE_REDIRECT]}).status_code == 400
        mcp_client = tc.post("/oauth/register", json={"redirect_uris": ["https://client.example/cb"]}).json()
        assert tc.get("/oauth/authorize", params={"client_id": mcp_client["client_id"], "response_type": "code", "redirect_uri": "https://client.example/cb"}, headers=cookie).json()["error_description"] == "PKCE S256 code_challenge is required"

        def _code(extra: dict[str, str] | None = None) -> str:
            approved = tc.post("/oauth/authorize", data={**base, **(extra or {}), "action": "approve"}, headers=_cookie(session), follow_redirects=False)
            assert approved.status_code == 302, approved.text
            return parse_qs(urlsplit(approved.headers["location"]).query)["code"][0]

        token_form = {"client_id": application["client_id"], "client_secret": application["client_secret"], "redirect_uri": FLARE_REDIRECT, "grant_type": "authorization_code"}
        # A wrong secret, then the right one, then the same code again.
        code = _code()
        assert tc.post("/oauth/token", data={**token_form, "client_secret": "wrong", "code": code}).status_code == 401
        code = _code()
        first = tc.post("/oauth/token", data={**token_form, "code": code})
        assert first.status_code == 200 and set(first.json()) == {"access_token", "token_type", "scope", "created_at"} and first.json()["scope"] == "read"
        assert tc.post("/oauth/token", data={**token_form, "code": code}).json()["error"] == "invalid_grant"
        # PKCE is optional for an application, and a code with a challenge needs its verifier.
        verifier = "v" * 64
        import base64
        import hashlib

        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        code = _code({"code_challenge": challenge, "code_challenge_method": "S256"})
        assert tc.post("/oauth/token", data={**token_form, "code": code}).json()["error"] == "invalid_grant"
        code = _code({"code_challenge": challenge, "code_challenge_method": "S256"})
        assert tc.post("/oauth/token", data={**token_form, "code": code, "code_verifier": verifier}).status_code == 200
        # A denial goes back to the application with the error.
        # A denial with the fields of the deny form of the page (it has no scope field) goes back to the application with the error, also for an application whose scopes do not include the default scope.
        narrow = _register(tc, scopes_text="profile")
        narrow_query = {"client_id": narrow["client_id"], "response_type": "code", "redirect_uri": FLARE_REDIRECT, "scope": "profile"}
        deny_form = tc.get("/oauth/authorize", params=narrow_query, headers=cookie).text.split("<form", 3)[2].split("</form>", 1)[0]
        deny_fields = {name: html.unescape(value) for name, value in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', deny_form)}
        assert deny_fields["action"] == "deny" and "scope" not in deny_fields
        denied = tc.post("/oauth/authorize", data=deny_fields, headers=_cookie(session), follow_redirects=False)
        assert denied.status_code == 302 and denied.headers["location"].startswith(f"{FLARE_REDIRECT}?error=access_denied")
        # The token request can name the audience of the application, and no other one.
        code = _code()
        assert tc.post("/oauth/token", data={**token_form, "code": code, "resource": f"{PUBLIC_URL}/mcp"}).json()["error"] == "invalid_target"
        assert tc.post("/oauth/token", data={**token_form, "code": code, "resource": f"{PUBLIC_URL}/api/mastodon"}).status_code == 200

        # A person without a session signs in first; the transaction keeps the request of the application.
        fresh = tc.get("/oauth/authorize", params=base, follow_redirects=False)
        assert fresh.status_code == 303 and fresh.headers["location"].startswith("/login?tx=")

        # The address for a client without a redirect shows the code on a page.
        oob_app = _register(tc, scopes_text="read", redirect_uri=redirects.OOB_REDIRECT_URI)
        oob = {"client_id": oob_app["client_id"], "response_type": "code", "redirect_uri": redirects.OOB_REDIRECT_URI, "scope": "read"}
        shown = tc.post("/oauth/authorize", data={**oob, "action": "approve"}, headers=_cookie(session), follow_redirects=False)
        assert shown.status_code == 200 and 'readonly value="' in shown.text
        oob_code = shown.text.split('readonly value="', 1)[1].split('"', 1)[0]
        assert tc.post("/oauth/token", data={"client_id": oob_app["client_id"], "client_secret": oob_app["client_secret"], "redirect_uri": redirects.OOB_REDIRECT_URI, "grant_type": "authorization_code", "code": oob_code}).status_code == 200

        # Registration refusals.
        for bad in ({"client_name": "", "redirect_uris": FLARE_REDIRECT}, {"client_name": "X", "redirect_uris": "javascript:alert(1)"}, {"client_name": "X", "redirect_uris": FLARE_REDIRECT, "scopes": "admin:write"}, {"client_name": "X", "redirect_uris": FLARE_REDIRECT, "website": "javascript:x"}):
            assert tc.post("/api/v1/apps", data=bad).status_code == 422, bad


def test_changes_go_through_the_routes_of_the_federation_client(tmp_path: Path) -> None:
    """Interface with the route functions of Claire (``_internal``): a change of this API makes the same rows and the same tasks for the sidecar as the same change from a page."""
    settings, member_id = _prepare(tmp_path)
    item_id = _remote_item(settings, member_id, 1)
    with TestClient(_app(settings), base_url=PUBLIC_URL) as tc:
        token, _application = _sign_in(tc, settings, member_id)
        auth = _bearer(token)

        liked = tc.post(f"/api/v1/statuses/{item_id}/favourite", headers=auth)
        assert liked.status_code == 200 and liked.json()["favourited"] is True
        boosted = tc.post(f"/api/v1/statuses/{item_id}/reblog", headers=auth)
        assert boosted.status_code == 200 and boosted.json()["reblog"]["reblogged"] is True and boosted.json()["account"]["acct"] == "alice_home"
        # The own boost is a third entity: its ID is not the ID of the post, and a read of it gives the same entity.
        own_boost_id = boosted.json()["id"]
        assert own_boost_id == str(item_id + OWN_BOOST_OFFSET) and boosted.json()["reblog"]["id"] == str(item_id)
        assert tc.get(f"/api/v1/statuses/{own_boost_id}", headers=auth).json()["reblog"]["id"] == str(item_id)
        # The post has no boost that brought it, so it has no inner form.
        assert tc.get(f"/api/v1/statuses/{item_id + BOOST_INNER_OFFSET}", headers=auth).status_code == 404
        marked = tc.post(f"/api/v1/statuses/{item_id}/bookmark", headers=auth)
        assert marked.status_code == 200 and marked.json()["bookmarked"] is True
        assert [s["id"] for s in tc.get("/api/v1/bookmarks", headers=auth).json()] == [str(item_id)]
        assert [s["id"] for s in tc.get("/api/v1/favourites", headers=auth).json()] == [str(item_id)]
        # A repeated request changes nothing and makes no second task.
        assert tc.post(f"/api/v1/statuses/{item_id}/favourite", headers=auth).json()["favourited"] is True
        assert tc.post(f"/api/v1/statuses/{item_id}/unfavourite", headers=auth).json()["favourited"] is False
        # The deletion of the own boost ends the boost and leaves the post.
        ended = tc.delete(f"/api/v1/statuses/{own_boost_id}", headers=auth)
        assert ended.status_code == 200 and ended.json()["id"] == own_boost_id
        assert tc.get(f"/api/v1/statuses/{own_boost_id}", headers=auth).status_code == 404
        assert tc.post(f"/api/v1/statuses/{item_id}/unreblog", headers=auth).json()["reblogged"] is False
        assert tc.post(f"/api/v1/statuses/{item_id}/unbookmark", headers=auth).json()["bookmarked"] is False
        target = "https://remote.example/notes/1"
        assert _tasks(settings, member_id) == [("like", target), ("announce", target), ("undo_like", target), ("undo_announce", target)]

        # A reply as Flare sends it (form), with a content warning. A second request with the same key gives the same status.
        form = urlencode({"status": "@bob@remote.example Thanks!", "in_reply_to_id": str(item_id), "spoiler_text": "cw", "visibility": "public", "language": "en"})
        posted = tc.post("/api/v1/statuses", content=form, headers={**auth, **FORM, "Idempotency-Key": "k-1"})
        assert posted.status_code == 200, posted.text
        status = posted.json()
        assert status["in_reply_to_id"] == str(item_id) and status["spoiler_text"] == "cw" and status["sensitive"] is True and status["account"]["acct"] == "alice_home" and "Thanks!" in status["content"]
        assert tc.post("/api/v1/statuses", content=form, headers={**auth, **FORM, "Idempotency-Key": "k-1"}).json()["id"] == status["id"]
        assert _tasks(settings, member_id)[4:] == [("note", None)]
        # The thread of the post has the reply, and the reply has the post above it.
        assert [s["id"] for s in tc.get(f"/api/v1/statuses/{item_id}/context", headers=auth).json()["descendants"]] == [status["id"]]
        assert [s["id"] for s in tc.get(f"/api/v1/statuses/{status['id']}/context", headers=auth).json()["ancestors"]] == [str(item_id)]
        # The read of a thread asks for its fetch one time, as the thread view of a page does.
        assert _tasks(settings, member_id, fetches=True) == [("fetch_context", target)]

        # A poll in the form encoding of the Mastodon API (``poll[options][]``, ``poll[expires_in]``).
        poll_form = "status=Which%3F&poll[options][]=One&poll[options][]=Two&poll[expires_in]=600"
        asked = tc.post("/api/v1/statuses", content=poll_form, headers={**auth, **FORM})
        assert asked.status_code == 200, asked.text
        assert [option["title"] for option in asked.json()["poll"]["options"]] == ["One", "Two"] and asked.json()["poll"]["multiple"] is False and asked.json()["poll"]["voted"] is False
        assert tc.delete(f"/api/v1/statuses/{asked.json()['id']}", headers=auth).status_code == 200
        # The read position of a client application.
        assert tc.post("/api/v1/markers", content="notifications[last_read_id]=7", headers={**auth, **FORM}).json()["notifications"]["version"] == 0
        saved = tc.post("/api/v1/markers", headers=auth, json={"notifications": {"last_read_id": "9"}}).json()["notifications"]
        assert (saved["last_read_id"], saved["version"]) == ("9", 1)
        assert list(tc.get("/api/v1/markers", params={"timeline[]": ["home", "notifications"]}, headers=auth).json()) == ["notifications"]

        # Mastodon API maps public/unlisted/private/direct and refuses unknown visibility (including kb).
        assert tc.post("/api/v1/statuses", headers=auth, json={"status": "secret", "visibility": "bogus"}).status_code == 422
        unl = tc.post("/api/v1/statuses", headers=auth, json={"status": "Unlisted hello", "visibility": "unlisted"})
        assert unl.status_code == 200 and unl.json()["visibility"] == "unlisted"
        assert tc.delete(f"/api/v1/statuses/{unl.json()['id']}", headers=auth).status_code == 200
        assert tc.post("/api/v1/statuses", headers=auth, json={"status": "secret", "visibility": "kb"}).status_code == 422
        assert tc.post("/api/v1/statuses", headers=auth, json={"status": "secret", "visibility": "direct"}).status_code == 422
        assert tc.post("/api/v1/statuses", params={"scheduled_at": "2030-01-01T00:00:00Z"}, headers=auth, json={"status": "later"}).status_code == 422
        assert tc.post("/api/v1/statuses", headers=auth, json={"status": "x" * 5001}).json() == {"error": "content_too_long"}
        assert [kind for kind, _target in _tasks(settings, member_id)[5:]] == ["note", "delete_note", "note", "delete_note"]

        # An edit and a deletion of the own note; a post of another author is not the caller's to delete.
        edited = tc.put(f"/api/v1/statuses/{status['id']}", headers=auth, json={"status": "Changed text", "spoiler_text": ""})
        assert edited.status_code == 200 and "Changed text" in edited.json()["content"] and edited.json()["spoiler_text"] == ""
        assert tc.delete(f"/api/v1/statuses/{item_id}", headers=auth).status_code == 404
        deleted = tc.delete(f"/api/v1/statuses/{status['id']}", headers=auth)
        assert deleted.status_code == 200 and deleted.json()["text"] == "Changed text"
        assert tc.get(f"/api/v1/statuses/{status['id']}", headers=auth).status_code == 404
        assert [kind for kind, _target in _tasks(settings, member_id)[9:]] == ["update_note", "delete_note"]

        # A follow of the author of the item, and its end.
        author_id = tc.get(f"/api/v1/statuses/{item_id}", headers=auth).json()["account"]["id"]
        assert tc.get("/api/v1/accounts/relationships", params={"id[]": author_id}, headers=auth).json()[0]["following"] is False
        followed = tc.post(f"/api/v1/accounts/{author_id}/follow", headers=auth)
        assert followed.status_code == 200 and followed.json()["requested"] is True and followed.json()["following"] is False
        unfollowed = tc.post(f"/api/v1/accounts/{author_id}/unfollow", headers=auth)
        assert unfollowed.status_code == 200 and unfollowed.json()["requested"] is False
        assert tc.get("/api/federation/following", headers={"Cookie": f"claire_session={_session(settings, member_id)}"}).json()["items"] == []
        assert [kind for kind, _target in _tasks(settings, member_id)[11:]] == ["follow"]

        # Decision 3: private -> followers and direct with recipients succeed via Mastodon API.
        priv = tc.post("/api/v1/statuses", headers=auth, json={"status": "For followers", "visibility": "private"})
        assert priv.status_code == 200 and priv.json()["visibility"] == "private"
        dm = tc.post("/api/v1/statuses", headers=auth, json={"status": "@bob@remote.example Hi directly", "visibility": "direct"})
        assert dm.status_code == 200 and dm.json()["visibility"] == "direct"


def test_media_upload_goes_to_the_upload_route_of_claire(tmp_path: Path) -> None:
    """Interface with ``POST /api/federation/media``: the file of the form of the Mastodon API (``file``, ``description``, ``focus``) becomes an upload of the account, and a status takes it by its ID."""
    import io

    from PIL import Image

    settings, member_id = _prepare(tmp_path)
    picture = io.BytesIO()
    Image.new("RGB", (40, 20), (10, 120, 200)).save(picture, format="PNG")
    with TestClient(_app(settings), base_url=PUBLIC_URL) as tc:
        token, _application = _sign_in(tc, settings, member_id)
        auth = _bearer(token)
        uploaded = tc.post("/api/v2/media", headers=auth, files={"file": ("p.png", picture.getvalue(), "image/png")}, data={"description": "A blue field", "focus": "0.5,-0.5"})
        assert uploaded.status_code == 200, uploaded.text
        media = uploaded.json()
        assert media["type"] == "image" and media["description"] == "A blue field" and media["url"].startswith(f"{PUBLIC_URL}/media/federation/") and media["meta"]["original"]["size"] == "40x20"
        assert tc.get(f"/api/v1/media/{media['id']}", headers=auth).json()["id"] == media["id"]
        assert tc.put(f"/api/v1/media/{media['id']}", headers=auth, json={"description": "Changed"}).json()["description"] == "Changed"
        posted = tc.post("/api/v1/statuses", headers=auth, json={"status": "With a picture", "media_ids": [media["id"]]})
        assert posted.status_code == 200, posted.text
        attachment = posted.json()["media_attachments"][0]
        assert (attachment["id"], attachment["type"], attachment["url"], attachment["description"]) == (media["id"], "image", media["url"], "Changed")
        # The public address of the file gives the image.
        assert tc.get(media["url"].removeprefix(PUBLIC_URL)).status_code == 200
        # A request without a file, and a file of another account's token scope.
        assert tc.post("/api/v2/media", headers=auth, data={"description": "x"}).status_code == 422
        read_token, _app2 = _sign_in(tc, settings, member_id, scope="read")
        assert tc.post("/api/v2/media", headers=_bearer(read_token), files={"file": ("p.png", picture.getvalue(), "image/png")}).status_code == 403


def test_an_account_number_is_valid_for_its_account_only(tmp_path: Path) -> None:
    """Interface with ``store.mastodon_api``: the number that an answer gave to one account names no actor for another account, so no account reads from the numbers which actors another account sees."""
    settings, member_id = _prepare(tmp_path)
    _remote_item(settings, member_id, 1)
    with TestClient(_app(settings), base_url=PUBLIC_URL) as tc:
        member_token, _application = _sign_in(tc, settings, member_id)
        admin_token, _application = _sign_in(tc, settings, 1)
        author_id = tc.get("/api/v1/timelines/home", headers=_bearer(member_token)).json()[0]["account"]["id"]
        assert tc.get(f"/api/v1/accounts/{author_id}", headers=_bearer(member_token)).json()["acct"] == "bob@remote.example"
        assert tc.get(f"/api/v1/accounts/{author_id}", headers=_bearer(admin_token)).status_code == 404
        assert tc.get("/api/v1/accounts/relationships", params={"id[]": author_id}, headers=_bearer(admin_token)).json() == []
        assert tc.get(f"/api/v1/accounts/{author_id}/statuses", headers=_bearer(admin_token)).status_code == 404
        # The administrator finds the member (a public profile) and gets its own number for it.
        found = tc.get("/api/v2/search", params={"q": "alice"}, headers=_bearer(admin_token)).json()["accounts"]
        assert [account["acct"] for account in found] == ["alice_home"]
        assert tc.get(f"/api/v1/accounts/{found[0]['id']}", headers=_bearer(admin_token)).json()["url"] == f"{PUBLIC_URL}/@alice_home"


def test_time_and_identifier_forms() -> None:
    assert iso_time(1700000000.25) == "2023-11-14T22:13:20.250Z" and iso_time(None) is None
    # A time of another server outside the calendar gives no text and no error.
    assert iso_time(253402300800.0) is None and iso_time(-1e18) is None
    assert item_id_of("7") == (7, "item") and item_id_of(str(7 + OWN_BOOST_OFFSET)) == (7, "own_boost") and item_id_of(str(7 + BOOST_INNER_OFFSET)) == (7, "inner")
    for bad in ("0", "07", "x", "", str(OWN_BOOST_OFFSET), str(BOOST_INNER_OFFSET), "9" * 19, "99999999999999999999"):
        assert item_id_of(bad) is None, bad


def test_mentions_are_the_notifications(tmp_path: Path) -> None:
    settings, member_id = _prepare(tmp_path)
    _remote_item(settings, member_id, 1)
    mention_id = _remote_item(settings, member_id, 2, mention=True)
    with TestClient(_app(settings), base_url=PUBLIC_URL) as tc:
        token, _application = _sign_in(tc, settings, member_id)
        listed = tc.get("/api/v1/notifications", headers=_bearer(token)).json()
        assert [(n["type"], n["status"]["id"], n["account"]["acct"]) for n in listed] == [("mention", str(mention_id), "bob@remote.example")]
        assert listed[0]["id"].isdigit() and int(listed[0]["id"]) > 0
        assert tc.get("/api/v1/notifications", params={"exclude_types[]": "mention"}, headers=_bearer(token)).json() == []
        # A search text finds the accounts of this server with a public profile. A full handle goes to the fediverse lookup, which has no sidecar in this test: no result, and no error.
        found = tc.get("/api/v2/search", params={"q": "alice", "type": "accounts", "limit": "5"}, headers=_bearer(token)).json()
        assert [account["acct"] for account in found["accounts"]] == ["alice_home"] and found["statuses"] == [] and found["hashtags"] == []
        assert tc.get("/api/v2/search", params={"q": "nobody-with-this-name"}, headers=_bearer(token)).json() == {"accounts": [], "statuses": [], "hashtags": []}
        assert tc.get("/api/v2/search", params={"q": "bob@remote.example"}, headers=_bearer(token)).status_code in (200, 503)
        assert tc.get("/api/v2/search", params={"q": "alice", "offset": "x"}, headers=_bearer(token)).status_code == 400
        assert tc.post("/api/v1/markers", headers=_bearer(token), json={"home": {"last_read_id": "9" * 19}}).status_code == 422
        for path in ("/api/v1/lists", "/api/v2/suggestions", "/api/v1/trends/statuses", "/api/v1/follow_requests"):
            assert tc.get(path, headers=_bearer(token)).json() == [] and tc.get(path).status_code == 401


def test_schema_steps_of_the_unit(tmp_path: Path) -> None:
    """I/O of the stores: ``claire.db`` version 84 adds the three columns of ``oauth_clients`` to a database of version 83 and keeps its rows; ``client.db`` version 22 has the table of the actor numbers. A second start changes nothing."""
    path = tmp_path / "claire.db"
    conn = dbm.connect(path)
    try:
        dbm.init_db(conn)
        dbm.register_oauth_client(conn, "Old client", ["https://client.example/cb"])
        for column in ("api", "website", "scopes"):
            conn.execute(f"ALTER TABLE oauth_clients DROP COLUMN {column}")
        conn.execute("UPDATE meta SET value='83' WHERE key='schema_version'")
        conn.commit()
        dbm.init_db(conn)
        dbm.init_db(conn)
        assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION >= 84
        assert [tuple(row) for row in conn.execute("SELECT client_name, api, website, scopes FROM oauth_clients")] == [("Old client", "mcp", None, None)]
    finally:
        conn.close()
    client = client_db.connect_client_db(client_db.client_db_path(path))
    try:
        assert client_db.stored_client_version(client) == client_db.CLIENT_SCHEMA_VERSION >= 22
        assert client.execute("SELECT COUNT(*) FROM mastodon_api_actors").fetchone()[0] == 0
        # A table of the first form (no account) is deleted, and a table with other columns keeps its rows under another name.
        client.executescript("DROP TABLE mastodon_api_actors; CREATE TABLE mastodon_api_actors (id INTEGER PRIMARY KEY AUTOINCREMENT, actor_iri TEXT NOT NULL UNIQUE, created_at REAL NOT NULL); INSERT INTO mastodon_api_actors (actor_iri, created_at) VALUES ('https://remote.example/users/bob', 1);")
        client_db.init_client_db(client)
        assert [row[1] for row in client.execute("PRAGMA table_info(mastodon_api_actors)")] == ["id", "account_id", "actor_iri", "created_at"] and client.execute("SELECT COUNT(*) FROM mastodon_api_actors").fetchone()[0] == 0
        client.executescript("DROP TABLE mastodon_api_actors; CREATE TABLE mastodon_api_actors (note TEXT); INSERT INTO mastodon_api_actors VALUES ('kept');")
        client_db.init_client_db(client)
        client_db.init_client_db(client)
        assert [row[0] for row in client.execute("SELECT note FROM mastodon_api_actors_retired_v22")] == ["kept"] and client.execute("SELECT COUNT(*) FROM mastodon_api_actors").fetchone()[0] == 0
    finally:
        client.close()


def test_apps_registration_enforces_body_cap_daily_cap_and_unused_prune(tmp_path: Path, monkeypatch) -> None:
    import json
    from claire.api import oauth

    settings, _member_id = _prepare(tmp_path)
    with TestClient(_app(settings), base_url=PUBLIC_URL) as tc:
        oversized = json.dumps({"client_name": "Big", "redirect_uris": FLARE_REDIRECT, "padding": "x" * oauth.DCR_MAX_BODY_BYTES}).encode("utf-8")
        too_large = tc.post("/api/v1/apps", content=oversized, headers={"Content-Type": "application/json"})
        assert too_large.status_code == 413

        monkeypatch.setattr(oauth, "DCR_DAILY_REGISTRATION_CAP", 2)
        first = _register(tc)
        second = _register(tc)
        capped = tc.post("/api/v1/apps", content=urlencode({"client_name": "Third", "redirect_uris": FLARE_REDIRECT}), headers=FORM)
        assert capped.status_code == 429

        conn = dbm.connect_existing(settings.db_file)
        try:
            old = time.time() - dbm.OAUTH_UNUSED_CLIENT_TTL - 60
            conn.execute("UPDATE oauth_clients SET created_at=? WHERE client_id=?", (old, first["client_id"]))
            conn.execute("UPDATE oauth_clients SET created_at=? WHERE client_id=?", (old, second["client_id"]))
            dbm.create_oauth_application_token(conn, second["client_id"], "read", client_name="Flare", resource=f"{PUBLIC_URL}/api/mastodon", account_id=1, token_family_id="fam-keep")
            conn.commit()
        finally:
            conn.close()

        third = _register(tc)
        conn = dbm.connect_existing(settings.db_file, readonly=True)
        try:
            left = {r[0] for r in conn.execute("SELECT client_id FROM oauth_clients WHERE api='mastodon'")}
            assert left == {second["client_id"], third["client_id"]}
        finally:
            conn.close()


def test_notifications_all_types_pagination_and_remote_avatars(tmp_path: Path) -> None:
    """Notifications aggregate mention/favourite/reblog/follow with monotonic cursors, filtering, and proxied remote avatars."""
    from claire.store import federation as federation_store, federation_actors as actors_store

    settings, member_id = _prepare(tmp_path)
    mention_id = _remote_item(settings, member_id, 2, mention=True)
    base_ts = time.time()
    conn = dbm.connect_existing(settings.db_file)
    client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file))
    try:
        from claire.store import accounts as accounts_store

        acc_store = accounts_store.AccountStore(conn)
        alice_salt = acc_store.id_salt()
        own_pid = 916412345678901299
        client.execute(
            "INSERT INTO federation_notes (public_id, account_id, content_text, content_html, published_at, updated_at) VALUES (?, ?, 'Mine', '<p>Mine</p>', ?, ?)",
            (own_pid, member_id, base_ts - 10, base_ts - 10),
        )
        client.execute(
            "INSERT INTO federation_timeline_items (account_id, object_iri, object_type, author_iri, author_json, content_html, received_at, unread) VALUES (?, ?, 'Note', ?, '{}', '<p>Mine</p>', ?, 0)",
            (member_id, f"{PUBLIC_URL}/ap/objects/{own_pid}", f"{PUBLIC_URL}/ap/actors/{MEMBER_PUBLIC_ID}", base_ts - 10),
        )
        # Seed remote actor profiles with icon_url -> expect proxied /media/remote/... avatar URLs.
        actors_store.upsert_remote_actor(client, "https://remote.example/users/liker", handle="@liker@remote.example", name="Liker", icon_url="https://remote.example/avatars/liker.png", full_fetch=True, now=base_ts)
        actors_store.upsert_remote_actor(client, "https://remote.example/users/booster", handle="@booster@remote.example", name="Booster", icon_url="https://remote.example/avatars/booster.png", full_fetch=True, now=base_ts)
        actors_store.upsert_remote_actor(client, "https://remote.example/users/follower", handle="@follower@remote.example", name="Follower", icon_url="https://remote.example/avatars/follower.png", full_fetch=True, now=base_ts)
        client_store.add_object_reaction(client, object_public_id=own_pid, account_id=member_id, kind="like", actor_iri="https://remote.example/users/liker", activity_iri="https://remote.example/acts/like1", now=base_ts + 1)
        client_store.add_object_reaction(client, object_public_id=own_pid, account_id=member_id, kind="announce", actor_iri="https://remote.example/users/booster", activity_iri="https://remote.example/acts/boost1", now=base_ts + 2)
        federation_store.upsert_follower(conn, account_id=member_id, actor_iri="https://remote.example/users/follower", inbox_iri="https://remote.example/users/follower/inbox", shared_inbox_iri=None, salt=alice_salt, now=base_ts + 3)
        # Adjust mention item received_at so all 4 notifications have distinct monotonic ordering.
        client.execute("UPDATE federation_timeline_items SET received_at=? WHERE id=?", (base_ts, mention_id))
        conn.commit()
        client.commit()
    finally:
        client.close()
        conn.close()

    with TestClient(_app(settings), base_url=PUBLIC_URL) as tc:
        token, _app_info = _sign_in(tc, settings, member_id)
        auth = _bearer(token)
        all_notifs = tc.get("/api/v1/notifications", headers=auth).json()
        assert [n["type"] for n in all_notifs] == ["follow", "reblog", "favourite", "mention"]
        ids = [int(n["id"]) for n in all_notifs]
        assert ids == sorted(ids, reverse=True)
        for n in all_notifs[:3]:
            assert "/media/remote/" in n["account"]["avatar"]
        assert all_notifs[1]["status"]["id"] == all_notifs[2]["status"]["id"]
        assert "status" not in all_notifs[0]

        assert [n["type"] for n in tc.get("/api/v1/notifications", params=[("types[]", "favourite"), ("types[]", "follow")], headers=auth).json()] == ["follow", "favourite"]
        assert [n["type"] for n in tc.get("/api/v1/notifications", params=[("exclude_types[]", "follow"), ("exclude_types[]", "mention")], headers=auth).json()] == ["reblog", "favourite"]

        page1 = tc.get("/api/v1/notifications", params={"limit": "2"}, headers=auth).json()
        assert [n["type"] for n in page1] == ["follow", "reblog"]
        page2 = tc.get("/api/v1/notifications", params={"limit": "2", "max_id": page1[-1]["id"]}, headers=auth).json()
        assert [n["type"] for n in page2] == ["favourite", "mention"]
        newer = tc.get("/api/v1/notifications", params={"min_id": page2[0]["id"], "limit": "2"}, headers=auth).json()
        assert [n["type"] for n in newer] == ["follow", "reblog"]
        since_page = tc.get("/api/v1/notifications", params={"since_id": page2[0]["id"]}, headers=auth).json()
        assert [n["type"] for n in since_page] == ["follow", "reblog"]


def test_update_credentials_pin_blocks_conversations_and_moved_locked(tmp_path: Path) -> None:
    """Verify Mastodon parity for update_credentials, pin/unpin, block/unblock/blocks, conversations, and moved_locked 409."""
    import io
    from PIL import Image

    settings, member_id = _prepare(tmp_path)
    picture = io.BytesIO()
    Image.new("RGB", (40, 20), (10, 120, 200)).save(picture, format="PNG")
    avatar_bytes = picture.getvalue()

    with TestClient(_app(settings), base_url=PUBLIC_URL) as tc:
        assert tc.get("/api/v2/instance").json()["configuration"]["accounts"]["max_pinned_statuses"] == 5
        token, _app_info = _sign_in(tc, settings, member_id)
        auth = _bearer(token)

        # update_credentials via multipart/form-data with avatar, fields_attributes, discoverable, indexable.
        upd = tc.patch(
            "/api/v1/accounts/update_credentials",
            data={
                "display_name": "Alice Updated",
                "note": "Bio line",
                "discoverable": "false",
                "indexable": "true",
                "fields_attributes[0][name]": "Site",
                "fields_attributes[0][value]": "https://example.org",
            },
            files={"avatar": ("avatar.png", avatar_bytes, "image/png")},
            headers=auth,
        )
        assert upd.status_code == 200, upd.text
        cred = upd.json()
        assert cred["display_name"] == "Alice Updated"
        assert cred["source"]["note"] == "Bio line"
        assert cred["discoverable"] is False and cred["indexable"] is True
        assert cred["fields"] == [{"name": "Site", "value": "https://example.org", "verified_at": None}]
        assert "/media/federation/pm_" in cred["avatar"]

        # Create public & unlisted statuses, pin/unpin, and query pinned=true.
        s1 = tc.post("/api/v1/statuses", headers=auth, json={"status": "First", "visibility": "public"}).json()
        s2 = tc.post("/api/v1/statuses", headers=auth, json={"status": "Second", "visibility": "unlisted"}).json()
        p1 = tc.post(f"/api/v1/statuses/{s1['id']}/pin", headers=auth)
        assert p1.status_code == 200 and p1.json()["pinned"] is True
        p2 = tc.post(f"/api/v1/statuses/{s2['id']}/pin", headers=auth)
        assert p2.status_code == 200 and p2.json()["pinned"] is True
        pinned_list = tc.get(f"/api/v1/accounts/{cred['id']}/statuses", params={"pinned": "true"}, headers=auth).json()
        assert [s["id"] for s in pinned_list] == [s2["id"], s1["id"]]
        unpin = tc.post(f"/api/v1/statuses/{s1['id']}/unpin", headers=auth)
        assert unpin.status_code == 200 and unpin.json()["pinned"] is False
        assert [s["id"] for s in tc.get(f"/api/v1/accounts/{cred['id']}/statuses", params={"pinned": "true"}, headers=auth).json()] == [s2["id"]]

        # Block/unblock/blocks & relationships.
        bob_item = _remote_item(settings, member_id, 11)
        bob_id = tc.get(f"/api/v1/statuses/{bob_item}", headers=auth).json()["account"]["id"]
        assert tc.get("/api/v1/accounts/relationships", params={"id[]": bob_id}, headers=auth).json()[0]["blocking"] is False
        blk = tc.post(f"/api/v1/accounts/{bob_id}/block", headers=auth)
        assert blk.status_code == 200 and blk.json()["blocking"] is True
        assert [a["acct"] for a in tc.get("/api/v1/blocks", headers=auth).json()] == ["bob@remote.example"]
        unblk = tc.post(f"/api/v1/accounts/{bob_id}/unblock", headers=auth)
        assert unblk.status_code == 200 and unblk.json()["blocking"] is False
        assert tc.get("/api/v1/blocks", headers=auth).json() == []

        # Direct conversations: seed incoming DM -> list unread -> mark read -> delete.
        client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file))
        try:
            dm_item = {
                "object_iri": "https://remote.example/notes/dm-conv-1",
                "url": None,
                "type": "Note",
                "author": {"iri": "https://remote.example/users/bob", "name": "Bob", "handle": "@bob@remote.example"},
                "name": None,
                "summary": None,
                "sensitive": False,
                "content_html": "<p>@alice_home hello DM</p>",
                "language": "en",
                "attachments": [],
                "context": None,
                "in_reply_to": None,
                "quote": None,
                "quote_authorized": None,
                "visibility": "direct",
                "direct_recipients": [f"{PUBLIC_URL}/ap/actors/{MEMBER_PUBLIC_ID}"],
                "published_at": time.time(),
                "updated_at": None,
            }
            client_store.upsert_timeline_item(client, account_id=member_id, item=dm_item, announced_by=None, in_timeline=True, now=time.time(), mention=True)
            client.commit()
        finally:
            client.close()

        convs = tc.get("/api/v1/conversations", headers=auth)
        assert convs.status_code == 200
        conv_list = convs.json()
        assert len(conv_list) == 1 and conv_list[0]["unread"] is True and [a["acct"] for a in conv_list[0]["accounts"]] == ["bob@remote.example"]
        cid = conv_list[0]["id"]
        marked = tc.post(f"/api/v1/conversations/{cid}/read", headers=auth)
        assert marked.status_code == 200 and marked.json()["unread"] is False
        assert tc.get("/api/v1/conversations", headers=auth).json()[0]["unread"] is False
        assert tc.delete(f"/api/v1/conversations/{cid}", headers=auth).status_code == 200
        assert tc.get("/api/v1/conversations", headers=auth).json() == []

        # moved_locked enforcement bubbles 409 account_moved through _checked cleanly.
        conn = dbm.connect_existing(settings.db_file)
        try:
            conn.execute("UPDATE accounts SET moved_locked=1 WHERE id=?", (member_id,))
            conn.commit()
        finally:
            conn.close()
        moved_post = tc.post("/api/v1/statuses", headers=auth, json={"status": "Blocked by move"})
        assert moved_post.status_code == 409 and moved_post.json() == {"error": "account_moved"}
        moved_follow = tc.post(f"/api/v1/accounts/{bob_id}/follow", headers=auth)
        assert moved_follow.status_code == 409 and moved_follow.json() == {"error": "account_moved"}
