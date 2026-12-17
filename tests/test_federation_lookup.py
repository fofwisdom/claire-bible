"""Tests of the Fediverse lookup (``FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md`` unit ``FNU1a``, ``FEDERATION.md`` Section 30): the interface with the sidecar (``GET /internal/lookup``, the shared fixtures), and the route ``POST /api/federation/lookup`` in a real app with a sidecar that the test replaces."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.testclient import TestClient

from claire.api import federation_internal, server
from claire.api.accounts_routes import federation_lookup
from claire.store import client_db
from claire.store import db as dbm
from claire.store import federation as federation_store
from tests.test_user_home_ap import PUBLIC_URL, _isolate, _prepare, _session  # noqa: F401  (``_isolate`` is an autouse fixture)

ADMIN_ID = 1
FIXTURE_DIR = Path(__file__).parent / "fixtures" / "federation_lookup"
SIDECAR_URL = "http://fedify.internal:8790"


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURE_DIR / f"{name}.json").read_text(encoding="utf-8"))


def _headers(session: str) -> dict[str, str]:
    return {"Cookie": f"claire_session={session}", "Origin": PUBLIC_URL}


class _Sidecar:
    """A replacement of ``httpx.Client`` that answers as the sidecar. ``answers`` maps a target to ``(status, body)``; ``calls`` has each request."""

    def __init__(self, answers: dict[str, tuple[int, Any]]):
        self.answers = answers
        self.calls: list[tuple[str, str, dict[str, str]]] = []

    def client(self, **_kwargs: Any) -> Any:
        sidecar = self

        class _Response:
            def __init__(self, status: int, body: Any):
                self.status_code = status
                self._body = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")

            def __enter__(self) -> Any:
                return self

            def __exit__(self, *_args: Any) -> bool:
                return False

            def iter_bytes(self) -> Any:
                yield self._body

        class _Client:
            def __enter__(self) -> Any:
                return self

            def __exit__(self, *_args: Any) -> bool:
                return False

            def stream(self, method: str, url: str, headers: dict[str, str]) -> Any:
                from urllib.parse import parse_qs, urlsplit

                sidecar.calls.append((method, url, headers))
                target = parse_qs(urlsplit(url).query)["target"][0]
                status, body = sidecar.answers.get(target, (200, {"result": "none", "reason": "not_found", "actor": None, "object": None}))
                return _Response(status, body)

        return _Client()


def _use_sidecar(monkeypatch: pytest.MonkeyPatch, settings: Any, answers: dict[str, tuple[int, Any]]) -> tuple[_Sidecar, bytes]:
    import httpx

    key_path = federation_internal.service_key_path(settings.data_dir)
    federation_internal.ensure_service_key(key_path)
    sidecar = _Sidecar(answers)
    monkeypatch.setenv("CLAIRE_FEDIFY_URL", SIDECAR_URL)
    monkeypatch.setattr(httpx, "Client", sidecar.client)
    return sidecar, federation_internal.load_service_key(key_path)


def test_sidecar_call_agrees_with_the_fixtures(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each fixture of the sidecar route has a test here: the request that ``fetch_lookup`` makes is the request of the fixture with a valid signature, and the answer of the fixture agrees with the sealed model."""
    import httpx
    from urllib.parse import parse_qs, urlsplit

    assert sorted(path.stem for path in FIXTURE_DIR.glob("*.json")) == ["actor", "none", "object"]
    key = b"k" * 32
    for name in ("actor", "none", "object"):
        fixture = _fixture(name)
        query = parse_qs(urlsplit(fixture["request"]["path"]).query)
        target, actor = query["target"][0], query["actor"][0]
        sidecar = _Sidecar({target: (fixture["status"], fixture["response"])})
        monkeypatch.setattr(httpx, "Client", sidecar.client)
        answer = federation_lookup.fetch_lookup(target, actor, sidecar_url=SIDECAR_URL + "/", service_key=key, now=1800000000.0)
        assert answer.model_dump(mode="json") == fixture["response"]
        method, url, headers = sidecar.calls[0]
        assert (method, url) == (fixture["request"]["method"], SIDECAR_URL + fixture["request"]["path"])
        nonce = headers[federation_internal.NONCE_HEADER]
        expected = federation_internal.sign_request(key, "GET", fixture["request"]["path"], "1800000000", b"", audience=federation_internal.AUDIENCE_FEDIFY_INTERNAL, nonce=nonce)
        assert headers == {federation_internal.TIMESTAMP_HEADER: "1800000000", federation_internal.NONCE_HEADER: nonce, federation_internal.SIGNATURE_HEADER: expected}


def test_sidecar_answers_that_are_not_usable(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    actor = _fixture("actor")["response"]
    cases: list[tuple[int, Any, str]] = [
        (400, b"Invalid target", "invalid_target"),
        (404, b"Not Found", "lookup_unavailable"),
        (503, b"Service Unavailable", "lookup_unavailable"),
        (200, b"not json", "lookup_unavailable"),
        # A sealed shape: an extra key, an absent key, and a result without its value are errors.
        (200, {**actor, "extra": 1}, "lookup_unavailable"),
        (200, {key: value for key, value in actor.items() if key != "object"}, "lookup_unavailable"),
        (200, {**actor, "result": "object"}, "lookup_unavailable"),
        (200, {**actor, "reason": "not_found"}, "lookup_unavailable"),
        (200, b"x" * (federation_lookup.MAX_ANSWER_BYTES + 1), "lookup_unavailable"),
    ]
    for status, body, code in cases:
        monkeypatch.setattr(httpx, "Client", _Sidecar({"@dan@remote.example": (status, body)}).client)
        with pytest.raises(federation_lookup.LookupUnavailable) as raised:
            federation_lookup.fetch_lookup("@dan@remote.example", "1", sidecar_url=SIDECAR_URL, service_key=b"k" * 32)
        assert raised.value.code == code

    def _fails(**_kwargs: Any) -> Any:
        raise httpx.ConnectError("no sidecar")

    monkeypatch.setattr(httpx, "Client", _fails)
    with pytest.raises(federation_lookup.LookupUnavailable):
        federation_lookup.fetch_lookup("@dan@remote.example", "1", sidecar_url=SIDECAR_URL, service_key=b"k" * 32)


def test_address_host_is_the_one_rule_of_the_follow_and_the_lookup() -> None:
    from claire.store import federation as federation_store

    host = federation_store.address_host
    assert host(" @Dan@Remote.Example ") == "remote.example"
    assert host("dan@remote.example") == "remote.example"
    assert host("acct:dan@remote.example") == "remote.example"
    assert host("https://remote.example/@dan/1?x=1") == "remote.example"
    # An address of this server is a target as each other address (RD30).
    assert host("https://claire.example.com/ap/actors/1") == "claire.example.com"
    for bad in ("", "   ", "dan", "@dan", "dan@", "#maps", "knowledge graph", "https://", "ftp://remote.example/x", "@dan@remote.example/x"):
        assert host(bad) is None


def test_lookup_of_an_actor_and_its_follow_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings, _member_id = _prepare(tmp_path)
    actor = _fixture("actor")["response"]
    sidecar, service_key = _use_sidecar(monkeypatch, settings, {"@dan@remote.example": (200, actor), "https://remote.example/@dan": (200, actor)})
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    headers = _headers(_session(settings, ADMIN_ID))

    with TestClient(app, base_url=PUBLIC_URL) as tc:
        # No session: the route does not exist for the caller, and no request goes to the sidecar.
        assert tc.post("/api/federation/lookup", headers={"Origin": PUBLIC_URL}, json={"target": "@dan@remote.example"}).status_code in (401, 403, 404)
        for body in ({}, {"target": 5}, {"target": "  "}, {"target": "@dan@remote.example", "extra": 1}, {"target": "x" * 2049}):
            assert tc.post("/api/federation/lookup", headers=headers, json=body).json()["error"] == "invalid_request"
        for bad in ("dan", "knowledge graph", "ftp://remote.example/x"):
            refused = tc.post("/api/federation/lookup", headers=headers, json={"target": bad})
            assert (refused.status_code, refused.json()["error"]) == (400, "invalid_target")
        assert sidecar.calls == []

        found = tc.post("/api/federation/lookup", headers=headers, json={"target": " @dan@remote.example "})
        assert found.status_code == 200 and found.headers["cache-control"] == "no-store"
        assert found.json() == {
            "kind": "actor",
            # The summary is plain text: the page gets no HTML of another server.
            "actor": {"iri": "https://remote.example/users/dan", "type": "Person", "name": "Dan", "handle": "@dan@remote.example", "url": "https://remote.example/@dan", "summary": "Notes about #maps", "locked": False, "followers": 12, "following": 3, "posts": 40, "icon": None, "image": None, "fields": [], "indexable": True},
            "self": False,
            "following": None,
        }
        # The request to the sidecar has the public ID of the account and the signature of the service key.
        method, url, sent = sidecar.calls[0]
        admin_public_id = _public_id(settings, ADMIN_ID)
        path = f"/internal/lookup?target=%40dan%40remote.example&actor={admin_public_id}"
        assert (method, url) == ("GET", SIDECAR_URL + path)
        assert sent[federation_internal.SIGNATURE_HEADER] == federation_internal.sign_request(service_key, "GET", path, sent[federation_internal.TIMESTAMP_HEADER], b"", audience=federation_internal.AUDIENCE_FEDIFY_INTERNAL, nonce=sent[federation_internal.NONCE_HEADER])

        # The same target again comes from the memory of the process.
        assert tc.post("/api/federation/lookup", headers=headers, json={"target": "@dan@remote.example"}).json()["actor"]["name"] == "Dan"
        assert len(sidecar.calls) == 1

        # A follow that the sidecar did not resolve yet is found by its request text. Nothing was stored by the lookup.
        followed = tc.post("/api/federation/following", headers=headers, json={"target": "@dan@remote.example"})
        assert followed.status_code == 202
        following_id = followed.json()["following"]["id"]
        assert tc.post("/api/federation/lookup", headers=headers, json={"target": "@dan@remote.example"}).json()["following"] == {"id": following_id, "state": "pending"}
        # After the sidecar resolved the follow, the actor address finds it, also for a lookup by the profile address.
        client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file))
        try:
            client.execute("UPDATE federation_following SET actor_iri='https://remote.example/users/dan', state='accepted' WHERE id=?", (int(following_id),))
            client.commit()
            assert client.execute("SELECT COUNT(*) FROM federation_timeline_items").fetchone()[0] == 0
        finally:
            client.close()
        assert tc.post("/api/federation/lookup", headers=headers, json={"target": "https://remote.example/@dan"}).json()["following"] == {"id": following_id, "state": "accepted"}


def _public_id(settings: Any, account_id: int) -> str:
    conn = dbm.connect_existing(settings.db_file, readonly=True)
    try:
        return str(conn.execute("SELECT public_id FROM accounts WHERE id=?", (account_id,)).fetchone()[0])
    finally:
        conn.close()


def test_lookup_of_a_post_makes_an_item_outside_the_home_stream(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings, _member_id = _prepare(tmp_path)
    post = _fixture("object")["response"]
    address = post["object"]["object_iri"]
    warned = {**post, "object": {**post["object"], "object_iri": address + "0", "summary": "Spoiler", "sensitive": True}}
    sidecar, _key = _use_sidecar(monkeypatch, settings, {address: (200, post), address + "0": (200, warned)})
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    headers = _headers(_session(settings, ADMIN_ID))

    with TestClient(app, base_url=PUBLIC_URL) as tc:
        found = tc.post("/api/federation/lookup", headers=headers, json={"target": address})
        assert found.status_code == 200
        body = found.json()
        assert body == {"kind": "post", "item_id": body["item_id"], "created": True, "object_iri": address, "url": "https://remote.example/@dan/1", "type": "Note", "author": {"iri": "https://remote.example/users/dan", "name": "Dan", "handle": "@dan@remote.example", "gateways": []}, "name": None, "summary": None, "sensitive": False, "text": "A post of Dan", "media": [], "poll": None}
        again = tc.post("/api/federation/lookup", headers=headers, json={"target": address}).json()
        assert (again["item_id"], again["created"]) == (body["item_id"], False)
        assert len(sidecar.calls) == 1

        # The item is an item of the federation client: its view and its interactions work, and it is not in the home stream.
        detail = tc.get(f"/api/federation/timeline/{body['item_id']}", headers=headers)
        assert detail.status_code == 200 and detail.json()["item"]["object_iri"] == address
        assert tc.post(f"/api/federation/timeline/{body['item_id']}/favourite", headers=headers).json()["favourited"] is True
        assert tc.get("/api/federation/timeline?limit=20", headers=headers).json()["items"] == []
        assert [item["object_iri"] for item in tc.get("/api/federation/timeline?limit=20&author=https://remote.example/users/dan", headers=headers).json()["items"]] == [address]

        # A post with a content warning gives the warning and no text.
        hidden = tc.post("/api/federation/lookup", headers=headers, json={"target": address + "0"}).json()
        assert (hidden["summary"], hidden["sensitive"], hidden["text"]) == ("Spoiler", True, "")

    client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file), readonly=True)
    try:
        assert tuple(client.execute("SELECT in_timeline, unread FROM federation_timeline_items WHERE account_id=? AND object_iri=?", (ADMIN_ID, address)).fetchone()) == (0, 0)
    finally:
        client.close()


def test_refusals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings, _member_id = _prepare(tmp_path)
    actor = _fixture("actor")["response"]
    post = _fixture("object")["response"]
    none = _fixture("none")["response"]

    def moved(host: str) -> dict[str, Any]:
        return json.loads(json.dumps(post).replace("remote.example", host))

    answers: dict[str, tuple[int, Any]] = {
        "@nobody@remote.example": (200, none),
        "@gone@dead.example": (200, {**none, "reason": "server_unavailable"}),
        "https://remote.example/private/1": (200, {**none, "reason": "not_public"}),
        "https://remote.example/collection": (200, {**none, "reason": "unsupported_type"}),
        "https://remote.example/long": (200, {**none, "reason": "too_large"}),
        # The handle is on a permitted host, but the actor that it names is on a blocked host.
        "@mirror@remote.example": (200, {**actor, "actor": {**actor["actor"], "iri": "https://blocked.example/users/dan"}}),
        "https://limited.example/users/dan/statuses/1": (200, moved("limited.example")),
        # An address of this server that is not an object of this server: no other server can give such an object.
        f"{PUBLIC_URL}/ap/objects/999": (200, json.loads(json.dumps(post).replace("https://remote.example/users/dan/statuses/1", f"{PUBLIC_URL}/ap/objects/999"))),
        "@late@remote.example": (503, b"Service Unavailable"),
    }
    sidecar, _key = _use_sidecar(monkeypatch, settings, answers)
    conn = dbm.connect_existing(settings.db_file)
    try:
        for domain, severity in (("blocked.example", "suspend"), ("limited.example", "limit")):
            federation_store.set_moderation_rule(conn, domain, severity=severity, reject_media=False, reject_reports=False, obfuscate=False, note="", public_comment="", by=1, now=time.time())
        conn.commit()
    finally:
        conn.close()
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    headers = _headers(_session(settings, ADMIN_ID))

    with TestClient(app, base_url=PUBLIC_URL) as tc:
        def refusal(target: str, who: dict[str, str] = headers) -> tuple[int, str]:
            answer = tc.post("/api/federation/lookup", headers=who, json={"target": target})
            return answer.status_code, answer.json()["error"]

        # A target on a blocked domain makes no request to the sidecar.
        assert refusal("@dan@blocked.example") == (400, "blocked_domain")
        assert refusal("https://sub.blocked.example/users/dan") == (400, "blocked_domain")
        assert sidecar.calls == []

        assert refusal("@nobody@remote.example") == (404, "not_found")
        assert refusal("@gone@dead.example") == (409, "server_unavailable")
        assert refusal("https://remote.example/private/1") == (404, "not_public")
        assert refusal("https://remote.example/collection") == (404, "unsupported_type")
        assert refusal("https://remote.example/long") == (404, "too_large")
        assert refusal("@mirror@remote.example") == (400, "blocked_domain")
        # The severity ``limit``: a post of an author that the account does not follow does not become an item.
        assert refusal("https://limited.example/users/dan/statuses/1") == (404, "limited_domain")
        assert refusal(f"{PUBLIC_URL}/ap/objects/999") == (404, "not_found")
        assert refusal("@late@remote.example") == (503, "lookup_unavailable")
        # An answer without a result does not stay in the memory: the next request asks the sidecar again.
        calls = len(sidecar.calls)
        assert refusal("@nobody@remote.example") == (404, "not_found")
        assert len(sidecar.calls) == calls + 1

        # An account that is not an actor cannot look up: the fetches need the key of an actor. (Each active account has a USERNAME since schema v44, thus the test replaces the actor rule.)
        monkeypatch.setattr(federation_lookup, "actor_state", lambda _account: "no_username")
        calls = len(sidecar.calls)
        assert refusal("@dan@remote.example") == (409, "not_actor")
        assert len(sidecar.calls) == calls

    client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file), readonly=True)
    try:
        assert client.execute("SELECT COUNT(*) FROM federation_timeline_items").fetchone()[0] == 0
    finally:
        client.close()


def test_rate_limit_and_a_server_without_a_sidecar(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings, _member_id = _prepare(tmp_path)
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    headers = _headers(_session(settings, ADMIN_ID))

    with TestClient(app, base_url=PUBLIC_URL) as tc:
        # Without the address of the sidecar there is no lookup, and no other path does the work.
        unavailable = tc.post("/api/federation/lookup", headers=headers, json={"target": "@dan@remote.example"})
        assert (unavailable.status_code, unavailable.json()) == (503, {"error": "lookup_unavailable"})

    monkeypatch.setattr(federation_lookup, "RATE_LIMIT", 2)
    sidecar, _key = _use_sidecar(monkeypatch, settings, {})
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    with TestClient(app, base_url=PUBLIC_URL) as tc:
        for name in ("a", "b"):
            assert tc.post("/api/federation/lookup", headers=headers, json={"target": f"@{name}@remote.example"}).status_code == 404
        limited = tc.post("/api/federation/lookup", headers=headers, json={"target": "@c@remote.example"})
        assert (limited.status_code, limited.json(), limited.headers["retry-after"]) == (429, {"error": "rate_limited"}, "60")
        assert len(sidecar.calls) == 2
