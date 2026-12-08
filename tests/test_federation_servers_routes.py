"""Admin routes of the federated servers (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 10, unit FS7).

The tests examine the interfaces between the routes of ``api.accounts_routes.federation_servers``, ``ROUTE_POLICY``, the stores (``federation_known_servers``, ``federation_domain_moderation``), the functions of ``federation.server_purge``, and the table ``admin_audit``. The functions of ``server_purge`` are replaced: their deletions are the tests of units FS5 and FS6. These tests examine the arguments, the two commits before the deletion of the media files, the answer, and the audit row.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from starlette.testclient import TestClient

from claire.api import server
from claire.api.accounts_routes import federation_servers
from claire.federation import known_servers, server_purge
from claire.store import auth_db, client_db
from claire.store import db as dbm
from claire.store import federation as federation_store
from claire.store.secrets import reset_secret_service
from tests.auth_helpers import bearer_headers
from tests.test_federation_console import PUBLIC_URL, STALE, _Client, _prepare, _session

SERVERS = "/api/admin/federation/servers"
SUSPEND = {"severity": "suspend", "reject_media": False, "reject_reports": False, "obfuscate": False, "note": "spam wave", "public_comment": "Spam"}
LIMIT_MEDIA = {"severity": "limit", "reject_media": True, "reject_reports": True, "obfuscate": True, "note": "", "public_comment": ""}
DELETED = {key: 0 for key in server_purge.DELETED_KEYS}


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    for key in list(os.environ):
        if key.startswith(("CLAIRE_", "CB_")):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CLAIRE_SECRET_KEY", "45" * 32)
    reset_secret_service()
    yield
    reset_secret_service()


class _Purge:
    """A replacement of the functions of ``server_purge`` that records each call. ``delete_media_files`` reads the two databases with new connections: the changes of the route must be committed before the files go."""

    def __init__(self, settings) -> None:
        self.settings = settings
        self.calls: list[tuple[Any, ...]] = []
        self.committed: list[tuple[Any, ...]] = []
        self.at_cleanup: list[tuple[Any, ...]] = []

    def _result(self, **deleted: int) -> server_purge.PurgeResult:
        return server_purge.PurgeResult(deleted={**DELETED, **deleted}, media_store_keys=["media/a", "media/b"])

    def _rules_committed(self) -> list[tuple[str, str]]:
        conn = dbm.connect_existing(self.settings.db_file)
        try:
            return [(rule.domain, rule.severity) for rule in federation_store.list_moderation_rules(conn)]
        finally:
            conn.close()

    def suspend_cleanup(self, conn, client, domain, *, now):
        self.calls.append(("suspend_cleanup", domain, isinstance(now, float)))
        # The state when the cleanup starts: the open transaction of claire.db, and the committed rules.
        self.at_cleanup.append((conn.in_transaction, self._rules_committed()))
        # The fake deletes one follow of the domain in client.db: the route commits it.
        client.execute("DELETE FROM federation_following WHERE actor_iri LIKE ?", (f"https://{domain}/%",))
        return self._result(following=1, media_entries=2)

    def reject_media_cleanup(self, client, domain):
        self.calls.append(("reject_media_cleanup", domain))
        return self._result(media_entries=2)

    def purge_server(self, conn, client, domain, *, now):
        self.calls.append(("purge_server", domain, isinstance(now, float)))
        known_servers.remove_server(conn, domain)
        client.execute("DELETE FROM federation_following WHERE actor_iri LIKE ?", (f"https://{domain}/%",))
        return self._result(server=1, following=1, media_entries=2)

    def server_counts(self, conn, client, domain):
        self.calls.append(("server_counts", domain, conn.in_transaction, client.in_transaction))
        return {**{key: 0 for key in server_purge.DELETED_KEYS if key != "server"}, "followers": 3, "media_bytes": 2048}

    def suspend_counts(self, conn, client, domain):
        self.calls.append(("suspend_counts", domain, conn.in_transaction, client.in_transaction))
        return {**DELETED, "followers": 5, "media_bytes": 4096}

    def delete_media_files(self, settings, store_keys):
        conn = dbm.connect_existing(self.settings.db_file)
        client = client_db.connect_client_existing(client_db.client_db_path(self.settings.db_file))
        try:
            rules = [(rule.domain, rule.severity) for rule in federation_store.list_moderation_rules(conn)]
            servers = [s.domain for s in known_servers.list_servers(conn)]
            follows = client.execute("SELECT COUNT(*) FROM federation_following").fetchone()[0]
        finally:
            client.close()
            conn.close()
        self.committed.append((rules, servers, follows))
        self.calls.append(("delete_media_files", settings is not None, list(store_keys)))
        return len(store_keys)


@pytest.fixture
def env(tmp_path: Path, monkeypatch):
    settings, alpha, _beta = _prepare(tmp_path)
    fake = _Purge(settings)
    for name in ("suspend_cleanup", "reject_media_cleanup", "purge_server", "server_counts", "suspend_counts", "delete_media_files"):
        monkeypatch.setattr(server_purge, name, getattr(fake, name))
    app = server.create_app(cast(Any, settings), SimpleNamespace(provider=SimpleNamespace(name="stub")))
    with TestClient(app, base_url=PUBLIC_URL) as tc:
        yield SimpleNamespace(client=_Client(tc), settings=settings, fake=fake, admin=_session(settings, 1), member=_session(settings, alpha))


def _db(settings, fn):
    conn = dbm.connect_existing(settings.db_file)
    try:
        result = fn(conn)
        conn.commit()
        return result
    finally:
        conn.close()


def _add_server(settings, domain: str, **columns: Any) -> None:
    def _add(conn) -> None:
        known_servers.note_contact(conn, domain, source="remote_activity", now=100.0, inbound=True)
        for key, value in columns.items():
            conn.execute(f"UPDATE federation_known_servers SET {key}=? WHERE domain=?", (value, domain))

    _db(settings, _add)


def _rule(settings, domain: str, severity: federation_store.Severity, *, reject_media: bool = False, reject_reports: bool = False, obfuscate: bool = False, note: str = "", public_comment: str = "") -> None:
    _db(settings, lambda conn: federation_store.set_moderation_rule(conn, domain, severity=severity, reject_media=reject_media, reject_reports=reject_reports, obfuscate=obfuscate, note=note, public_comment=public_comment, by=1, now=50.0))


def _follow(settings, actor_iri: str) -> None:
    client = client_db.connect_client_existing(client_db.client_db_path(settings.db_file))
    try:
        client.execute("INSERT INTO federation_following (account_id, request, actor_iri, state, created_at, updated_at) VALUES (1, 'x', ?, 'accepted', 1, 1)", (actor_iri,))
        client.commit()
    finally:
        client.close()


def _audit(settings) -> list[tuple[str, dict[str, Any] | None]]:
    conn = auth_db.connect_auth_db(auth_db.auth_db_path(settings.data_dir))
    try:
        return [(str(row[0]), None if row[1] is None else json.loads(row[1])) for row in conn.execute("SELECT action, detail_json FROM admin_audit ORDER BY id").fetchall()]
    finally:
        conn.close()


# --- Security matrix: each route, each principal ---

# (method, path, body) of each change. The domain other.example is a known server with a rule.
CHANGES = [
    ("POST", SERVERS, {"domain": "new.example"}),
    ("PUT", f"{SERVERS}/other.example/moderation", SUSPEND),
    ("DELETE", f"{SERVERS}/other.example/moderation", None),
    ("POST", f"{SERVERS}/other.example/delivery-restart", {}),
    ("POST", f"{SERVERS}/other.example/read", {}),
    ("POST", f"{SERVERS}/other.example/purge", {"confirm": "other.example"}),
]
READS = [f"{SERVERS}?filter=all", f"{SERVERS}/other.example"]


@pytest.fixture
def matrix_env(env):
    _add_server(env.settings, "other.example", delivery_failing_since=10.0, delivery_unavailable_at=20.0, delivery_failure_days=7)
    _rule(env.settings, "other.example", "limit")
    return env


def _state(env) -> tuple[Any, ...]:
    return _db(env.settings, lambda conn: ([(s.domain, s.delivery_unavailable_at, s.read_requested_at) for s in known_servers.list_servers(conn)], [(r.domain, r.severity) for r in federation_store.list_moderation_rules(conn)]))


@pytest.mark.parametrize("method,path,body", CHANGES)
def test_a_change_is_hidden_from_others_and_needs_the_same_origin_a_session_and_a_recent_sign_in(matrix_env, method, path, body):
    env = matrix_env
    before = _state(env)
    kwargs = {} if body is None else {"json": body}

    for session in (None, env.member):
        response = env.client.request(method, path, session=session, **kwargs)
        # The admin routes hide their existence: the same 404 as for an unknown path.
        assert (response.status_code, response.text) == (404, "Not Found")
    for origin in ("https://attacker.example", None):
        assert env.client.request(method, path, session=env.admin, origin=origin, **kwargs).status_code == 403
    bearer = env.client.request(method, path, headers=bearer_headers(env.settings.db_file, account_id=1, scope="owner"), **kwargs)
    assert (bearer.status_code, bearer.json()["error"]) == (403, "step_up_requires_session")
    stale = env.client.request(method, path, session=_session(env.settings, 1, authenticated_ago=STALE), **kwargs)
    assert (stale.status_code, stale.json()) == (401, {"error": "reauth_required", "reauth": "/api/auth/reauth"})

    assert _state(env) == before
    assert _audit(env.settings) == []
    assert env.fake.calls == []


@pytest.mark.parametrize("path", READS)
def test_a_read_is_hidden_from_others_and_needs_no_recent_sign_in(matrix_env, path):
    env = matrix_env
    for session in (None, env.member):
        assert env.client.request("GET", path, session=session).status_code == 404
    stale = env.client.request("GET", path, session=_session(env.settings, 1, authenticated_ago=STALE))
    assert stale.status_code == 200
    assert stale.headers["cache-control"] == "no-store"


# --- GET /api/admin/federation/servers ---


def test_the_list_has_each_filter_with_its_count_and_each_rule_without_a_known_server(env):
    _add_server(env.settings, "kb.claire.example", software_name="claire-bible", software_version="1.0", server_actor_iri="https://kb.claire.example/ap/actors/server")
    _add_server(env.settings, "lab.example", software_name="mastodon", software_version="4.5", delivery_failing_since=10.0, delivery_failure_days=3)
    _add_server(env.settings, "gone.example", delivery_failing_since=10.0, delivery_failure_days=7, delivery_unavailable_at=20.0)
    _add_server(env.settings, "loud.example")
    _add_server(env.settings, "sub.spam.example")
    _db(env.settings, lambda conn: known_servers.note_rejected(conn, "unsigned.example", reason="invalidSignature", verified=False, count=3, now=200.0))
    _rule(env.settings, "loud.example", "limit", reject_media=True)
    _rule(env.settings, "spam.example", "suspend", obfuscate=True)

    def page(query: str) -> dict[str, Any]:
        response = env.client.request("GET", f"{SERVERS}?{query}", session=env.admin)
        assert response.status_code == 200, response.text
        return response.json()

    every = page("filter=all")
    assert every["counts"] == {"all": 7, "claire": 1, "failing": 1, "unavailable": 1, "limit": 1, "suspend": 2, "unverified": 1}
    assert [(s["domain"], s["known"]) for s in every["servers"]] == [("gone.example", True), ("kb.claire.example", True), ("lab.example", True), ("loud.example", True), ("spam.example", False), ("sub.spam.example", True), ("unsigned.example", True)]
    assert every["next_cursor"] is None and every["filter"] == "all"
    entries = {s["domain"]: s for s in every["servers"]}
    # A domain with a rule and no known server has only its domain and its rule.
    assert set(entries["spam.example"]) == {"domain", "known", "moderation"}
    # The rule that applies can be the rule of a parent domain, with its obfuscated form.
    rule = entries["sub.spam.example"]["moderation"]
    assert (rule["domain"], rule["severity"], rule["obfuscated_domain"]) == ("spam.example", "suspend", "s***.example")
    assert (entries["loud.example"]["moderation"]["obfuscated_domain"], entries["loud.example"]["moderation"]["rejects_media"]) == (None, True)
    assert entries["kb.claire.example"]["claire"] is True and entries["kb.claire.example"]["moderation"] is None
    assert (entries["lab.example"]["availability"], entries["lab.example"]["delivery_failure_days"]) == ("failing", 3)
    assert (entries["unsigned.example"]["verified"], entries["unsigned.example"]["last_rejected_reason"], entries["unsigned.example"]["rejected_count"]) == (False, "invalidSignature", 3)

    assert [s["domain"] for s in page("filter=claire")["servers"]] == ["kb.claire.example"]
    assert [s["domain"] for s in page("filter=failing")["servers"]] == ["lab.example"]
    assert [s["domain"] for s in page("filter=unavailable")["servers"]] == ["gone.example"]
    assert [s["domain"] for s in page("filter=limit")["servers"]] == ["loud.example"]
    assert [s["domain"] for s in page("filter=suspend")["servers"]] == ["spam.example", "sub.spam.example"]
    assert [s["domain"] for s in page("filter=unverified")["servers"]] == ["unsigned.example"]
    # The search looks at the domain and the software name. The counts of the filters do not depend on it.
    searched = page("filter=all&q=MASTO")
    assert [s["domain"] for s in searched["servers"]] == ["lab.example"] and searched["counts"]["all"] == 7
    assert [s["domain"] for s in page("filter=suspend&q=sub")["servers"]] == ["sub.spam.example"]


def test_the_list_has_pages_after_a_cursor(env, monkeypatch):
    monkeypatch.setattr(federation_servers, "SERVERS_PAGE_SIZE", 2)
    for domain in ("a.example", "b.example", "c.example"):
        _add_server(env.settings, domain)

    first = env.client.request("GET", f"{SERVERS}?filter=all", session=env.admin).json()
    second = env.client.request("GET", f"{SERVERS}?filter=all&cursor={first['next_cursor']}", session=env.admin).json()

    assert ([s["domain"] for s in first["servers"]], first["next_cursor"]) == (["a.example", "b.example"], "b.example")
    assert ([s["domain"] for s in second["servers"]], second["next_cursor"]) == (["c.example"], None)


@pytest.mark.parametrize(
    "query,error",
    [
        ("", "invalid_filter"),
        ("filter=", "invalid_filter"),
        ("filter=blocked", "invalid_filter"),
        ("filter=ALL", "invalid_filter"),
        ("filter=all&filter=claire", "invalid_request"),
        ("filter=all&page=2", "invalid_request"),
        ("filter=all&cursor=https://a.example", "invalid_cursor"),
        ("filter=all&cursor=A.example", "invalid_cursor"),
        ("filter=all&q=" + "a" * 254, "invalid_q"),
    ],
)
def test_the_list_refuses_a_query_outside_the_model_and_has_no_default_filter(env, query, error):
    response = env.client.request("GET", f"{SERVERS}?{query}", session=env.admin)

    assert response.status_code == 400
    assert response.json()["error"] == error


# --- GET /api/admin/federation/servers/{domain} ---


def test_one_server_has_its_rule_its_counts_and_for_a_claire_server_the_knowledge_federation(env):
    _add_server(env.settings, "kb.claire.example", software_name="claire-bible", software_version="1.0", server_actor_iri="https://kb.claire.example/ap/actors/server", shared_kb_count=4)
    _add_server(env.settings, "social.example", software_name="mastodon", software_version="4.5")
    _rule(env.settings, "social.example", "limit", obfuscate=True, note="private", public_comment="noisy")

    claire = env.client.request("GET", f"{SERVERS}/KB.Claire.Example", session=env.admin)
    other = env.client.request("GET", f"{SERVERS}/social.example", session=env.admin)
    missing = env.client.request("GET", f"{SERVERS}/missing.example", session=env.admin)
    invalid = env.client.request("GET", f"{SERVERS}/a..b", session=env.admin)

    assert claire.status_code == 200
    body = claire.json()
    assert set(body) == {"server", "rule", "obfuscated_domain", "counts", "suspend_counts", "knowledge"}
    assert (body["server"]["domain"], body["rule"], body["obfuscated_domain"]) == ("kb.claire.example", None, "k*.c*****.example")
    assert body["counts"] == {**{key: 0 for key in server_purge.DELETED_KEYS if key != "server"}, "followers": 3, "media_bytes": 2048}
    # The scope of a cleanup of "suspend" (the domain and each subdomain) is a separate count.
    assert body["suspend_counts"] == {**DELETED, "followers": 5, "media_bytes": 4096}
    # No read of the /kb collection yet: the number of the read of the server.
    assert body["knowledge"] == {"kbs": [], "kb_count": 4, "kb_read": None}
    assert other.status_code == 200
    assert other.json()["knowledge"] is None
    assert {key: other.json()["rule"][key] for key in ("domain", "severity", "obfuscate", "obfuscated_domain", "note", "public_comment")} == {"domain": "social.example", "severity": "limit", "obfuscate": True, "obfuscated_domain": "s*****.example", "note": "private", "public_comment": "noisy"}
    # The two counts only read: no transaction of claire.db or client.db is open while they scan.
    for domain in ("kb.claire.example", "social.example"):
        assert ("server_counts", domain, False, False) in env.fake.calls and ("suspend_counts", domain, False, False) in env.fake.calls
    assert (missing.status_code, missing.json()["error"]) == (404, "known_server_not_found")
    assert (invalid.status_code, invalid.json()["error"]) == (400, "invalid_domain")


# --- POST /api/admin/federation/servers ---


def test_the_admin_adds_a_domain_one_time_with_one_audit_row(env):
    made = env.client.request("POST", SERVERS, session=env.admin, json={"domain": "New.Example."})
    again = env.client.request("POST", SERVERS, session=env.admin, json={"domain": "new.example"})
    own = env.client.request("POST", SERVERS, session=env.admin, json={"domain": "127.0.0.1"})

    assert (made.status_code, made.json()["created"], made.json()["server"]["source"], made.json()["server"]["known"]) == (201, True, "admin", True)
    assert (again.status_code, again.json()["created"]) == (200, False)
    assert own.status_code == 400
    assert _audit(env.settings) == [("federation.server_add", {"domain": "new.example"})]


# --- PUT and DELETE /api/admin/federation/servers/{domain}/moderation ---


def test_a_suspension_commits_the_rule_then_runs_the_cleanup_and_deletes_the_files_after_the_commits(env):
    _follow(env.settings, "https://spam.example/users/a")

    response = env.client.request("PUT", f"{SERVERS}/Spam.Example/moderation", session=env.admin, json=SUSPEND)
    repeated = env.client.request("PUT", f"{SERVERS}/spam.example/moderation", session=env.admin, json={**SUSPEND, "note": "again"})

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["domain"], body["before"], body["after"]["severity"], body["after"]["obfuscated_domain"], body["media_files_deleted"]) == ("spam.example", None, "suspend", None, 2)
    assert body["deleted"] == {**DELETED, "following": 1, "media_entries": 2}
    # A domain that gets a rule becomes a known server (source "admin").
    assert (body["server"]["known"], body["server"]["source"], body["server"]["status"]) == (True, "admin", "blocked")
    # The rule is committed before the cleanup starts, and no write transaction of claire.db is open during the cleanup.
    assert env.fake.at_cleanup[0] == (False, [("spam.example", "suspend")])
    # Each save of a rule with "suspend" runs the cleanup again (it is idempotent): a cleanup that stopped in the middle then completes.
    assert env.fake.calls == [("suspend_cleanup", "spam.example", True), ("delete_media_files", True, ["media/a", "media/b"])] * 2
    # When the files went, the rule, the known server, and the deletion in client.db were committed.
    assert env.fake.committed[0] == ([("spam.example", "suspend")], ["spam.example"], 0)
    assert repeated.status_code == 200 and repeated.json()["before"]["severity"] == "suspend" and repeated.json()["deleted"] == {**DELETED, "following": 1, "media_entries": 2}
    audit = _audit(env.settings)
    assert audit[0] == ("federation.server_moderation_set", {"domain": "spam.example", "before": None, "after": {"severity": "suspend", "reject_media": False, "reject_reports": False, "obfuscate": False}, "deleted": {**DELETED, "following": 1, "media_entries": 2}})
    # The note and the public comment are not in the audit row.
    assert [action for action, _detail in audit] == ["federation.server_moderation_set", "federation.server_moderation_set"]


def test_reject_media_runs_its_cleanup_only_when_it_starts_and_not_with_suspend(env):
    _add_server(env.settings, "media.example")

    started = env.client.request("PUT", f"{SERVERS}/media.example/moderation", session=env.admin, json=LIMIT_MEDIA)
    kept = env.client.request("PUT", f"{SERVERS}/media.example/moderation", session=env.admin, json={**LIMIT_MEDIA, "note": "kept"})

    assert started.status_code == 200 and started.json()["deleted"] == {**DELETED, "media_entries": 2}
    assert started.json()["after"]["obfuscated_domain"] == "m****.example"
    assert kept.json()["deleted"] is None
    assert [call[0] for call in env.fake.calls] == ["reject_media_cleanup", "delete_media_files"]
    assert env.fake.calls[0] == ("reject_media_cleanup", "media.example")
    # A known server keeps its source and its verification.
    assert started.json()["server"]["source"] == "remote_activity"


def test_a_rule_without_effect_is_not_stored_and_the_admin_removes_a_rule(env):
    _rule(env.settings, "spam.example", "limit")

    cleared = env.client.request("PUT", f"{SERVERS}/spam.example/moderation", session=env.admin, json={**SUSPEND, "severity": "none"})
    nothing = env.client.request("PUT", f"{SERVERS}/quiet.example/moderation", session=env.admin, json={**SUSPEND, "severity": "none"})
    _rule(env.settings, "spam.example", "suspend")
    removed = env.client.request("DELETE", f"{SERVERS}/spam.example/moderation", session=env.admin)
    removed_again = env.client.request("DELETE", f"{SERVERS}/spam.example/moderation", session=env.admin)

    assert (cleared.status_code, cleared.json()["before"]["severity"], cleared.json()["after"]) == (200, "limit", None)
    # No rule before and no rule after: no audit row, and the domain does not become a known server.
    assert (nothing.status_code, nothing.json()["before"], nothing.json()["after"], nothing.json()["server"]) == (200, None, None, {"domain": "quiet.example", "known": False, "moderation": None})
    assert (removed.status_code, removed.json()["removed"], removed.json()["before"]["severity"]) == (200, True, "suspend")
    assert (removed_again.status_code, removed_again.json()["error"]) == (404, "moderation_rule_not_found")
    assert _db(env.settings, lambda conn: federation_store.list_moderation_rules(conn)) == []
    assert env.fake.calls == []
    assert _audit(env.settings) == [
        ("federation.server_moderation_set", {"domain": "spam.example", "before": {"severity": "limit", "reject_media": False, "reject_reports": False, "obfuscate": False}, "after": None, "deleted": None}),
        ("federation.server_moderation_remove", {"domain": "spam.example", "before": {"severity": "suspend", "reject_media": False, "reject_reports": False, "obfuscate": False}}),
    ]


@pytest.mark.parametrize(
    "body,error",
    [
        ({key: value for key, value in SUSPEND.items() if key != "note"}, "invalid_request"),
        ({**SUSPEND, "extra": 1}, "invalid_request"),
        ({**SUSPEND, "obfuscate": 1}, "invalid_request"),
        ({**SUSPEND, "reject_media": None}, "invalid_request"),
        ({**SUSPEND, "severity": "block"}, "invalid_severity"),
        ({**SUSPEND, "severity": None}, "invalid_severity"),
        ({**SUSPEND, "note": "n" * 201}, "invalid_note"),
        ({**SUSPEND, "note": "a\nb"}, "invalid_note"),
        ({**SUSPEND, "public_comment": "c" * 201}, "invalid_public_comment"),
        ({**SUSPEND, "public_comment": 5}, "invalid_public_comment"),
    ],
)
def test_a_rule_body_has_each_field_and_no_default(env, body, error):
    response = env.client.request("PUT", f"{SERVERS}/spam.example/moderation", session=env.admin, json=body)

    assert response.status_code == 400
    assert response.json()["error"] == error
    assert _db(env.settings, lambda conn: federation_store.list_moderation_rules(conn)) == []
    assert env.fake.calls == [] and _audit(env.settings) == []


def test_a_rule_for_this_server_or_a_domain_that_is_not_valid_is_refused(env):
    own = env.client.request("PUT", f"{SERVERS}/127.0.0.1/moderation", session=env.admin, json=SUSPEND)
    invalid = env.client.request("PUT", f"{SERVERS}/a..b/moderation", session=env.admin, json=SUSPEND)

    assert own.status_code == 400
    assert (invalid.status_code, invalid.json()["error"]) == (400, "invalid_domain")
    assert env.fake.calls == [] and _audit(env.settings) == []


OWN_ORIGIN = "https://claire.example.test"


@pytest.fixture
def own_env(tmp_path: Path, monkeypatch):
    """A server whose host is a name with three labels (``claire.example.test``)."""
    settings, _alpha, _beta = _prepare(tmp_path, public_url=OWN_ORIGIN, fqdn="claire.example.test")
    fake = _Purge(settings)
    for name in ("suspend_cleanup", "reject_media_cleanup", "purge_server", "server_counts", "suspend_counts", "delete_media_files"):
        monkeypatch.setattr(server_purge, name, getattr(fake, name))
    app = server.create_app(cast(Any, settings), SimpleNamespace(provider=SimpleNamespace(name="stub")))
    with TestClient(app, base_url=OWN_ORIGIN) as tc:
        yield SimpleNamespace(client=_Client(tc), settings=settings, fake=fake, admin=_session(settings, 1))


@pytest.mark.parametrize("domain", ["claire.example.test", "Claire.Example.Test.", "example.test", "test"])
def test_a_rule_for_the_host_of_this_server_or_a_parent_domain_of_it_is_refused(own_env, domain):
    response = own_env.client.request("PUT", f"{SERVERS}/{domain}/moderation", session=own_env.admin, origin=OWN_ORIGIN, json=SUSPEND)

    assert (response.status_code, response.json()["error"]) == (400, "own_domain")
    assert _db(own_env.settings, lambda conn: federation_store.list_moderation_rules(conn)) == []
    assert own_env.fake.calls == [] and _audit(own_env.settings) == []


def test_a_rule_for_a_sibling_domain_of_the_host_of_this_server_is_accepted(own_env):
    sibling = own_env.client.request("PUT", f"{SERVERS}/other.example.test/moderation", session=own_env.admin, origin=OWN_ORIGIN, json=SUSPEND)

    assert sibling.status_code == 200, sibling.text
    assert _db(own_env.settings, lambda conn: [(rule.domain, rule.severity) for rule in federation_store.list_moderation_rules(conn)]) == [("other.example.test", "suspend")]


def test_a_purge_of_the_host_of_this_server_is_refused(own_env):
    _db(own_env.settings, lambda conn: conn.execute("INSERT INTO federation_known_servers (domain, source, created_at) VALUES ('claire.example.test', 'existing_data', 1.0)"))

    own = own_env.client.request("POST", f"{SERVERS}/claire.example.test/purge", session=own_env.admin, origin=OWN_ORIGIN, json={"confirm": "claire.example.test"})

    assert (own.status_code, own.json()["error"]) == (400, "own_domain")
    assert own_env.fake.calls == [] and _audit(own_env.settings) == []


# --- POST .../delivery-restart and .../read ---


def test_the_admin_restarts_the_deliveries_of_an_unavailable_server_only(env):
    _add_server(env.settings, "gone.example", delivery_failing_since=10.0, delivery_failure_days=7, delivery_last_failure_day="2026-12-01", delivery_unavailable_at=20.0)
    _add_server(env.settings, "fine.example")

    restarted = env.client.request("POST", f"{SERVERS}/gone.example/delivery-restart", session=env.admin, json={})
    again = env.client.request("POST", f"{SERVERS}/gone.example/delivery-restart", session=env.admin, json={})
    fine = env.client.request("POST", f"{SERVERS}/fine.example/delivery-restart", session=env.admin, json={})
    missing = env.client.request("POST", f"{SERVERS}/missing.example/delivery-restart", session=env.admin, json={})
    with_body = env.client.request("POST", f"{SERVERS}/gone.example/delivery-restart", session=env.admin, json={"by": "x"})

    assert restarted.status_code == 200
    server_view = restarted.json()["server"]
    assert (server_view["availability"], server_view["delivery_failure_days"], server_view["delivery_restarted_by"]) == ("available", 0, "admin:1")
    assert (again.status_code, again.json()["error"]) == (409, "not_unavailable")
    assert (fine.status_code, fine.json()["error"]) == (409, "not_unavailable")
    assert (missing.status_code, missing.json()["error"]) == (404, "known_server_not_found")
    assert with_body.status_code == 400
    assert _audit(env.settings) == [("federation.server_delivery_restart", {"domain": "gone.example"})]


def test_the_admin_asks_for_a_read_of_a_server_that_the_sidecar_can_read(env):
    _add_server(env.settings, "unsigned.example")
    _db(env.settings, lambda conn: conn.execute("UPDATE federation_known_servers SET verified_at=NULL WHERE domain='unsigned.example'"))
    _add_server(env.settings, "gone.example", delivery_failing_since=10.0, delivery_unavailable_at=20.0)
    _add_server(env.settings, "spam.example")
    _rule(env.settings, "spam.example", "suspend")

    before = time.time()
    asked = env.client.request("POST", f"{SERVERS}/unsigned.example/read", session=env.admin, json={})
    unavailable = env.client.request("POST", f"{SERVERS}/gone.example/read", session=env.admin, json={})
    suspended = env.client.request("POST", f"{SERVERS}/spam.example/read", session=env.admin, json={})
    missing = env.client.request("POST", f"{SERVERS}/missing.example/read", session=env.admin, json={})

    # A server that is not verified is read only when the admin asks (design Section 6.4 item 4).
    assert asked.status_code == 200 and asked.json()["server"]["read_requested_at"] >= before
    assert (unavailable.status_code, unavailable.json()) == (409, {"error": "read_not_possible", "reason": "unavailable"})
    assert (suspended.status_code, suspended.json()) == (409, {"error": "read_not_possible", "reason": "suspended"})
    assert missing.status_code == 404
    assert _audit(env.settings) == [("federation.server_read_request", {"domain": "unsigned.example"})]


# --- POST .../purge ---


def test_a_purge_needs_the_domain_as_confirmation_keeps_the_rule_and_deletes_the_files_after_the_commits(env):
    _add_server(env.settings, "spam.example")
    _rule(env.settings, "spam.example", "suspend")
    _follow(env.settings, "https://spam.example/users/a")

    mismatch = env.client.request("POST", f"{SERVERS}/spam.example/purge", session=env.admin, json={"confirm": "other.example"})
    no_confirm = env.client.request("POST", f"{SERVERS}/spam.example/purge", session=env.admin, json={})
    purged = env.client.request("POST", f"{SERVERS}/Spam.Example/purge", session=env.admin, json={"confirm": "spam.example"})
    missing = env.client.request("POST", f"{SERVERS}/missing.example/purge", session=env.admin, json={"confirm": "missing.example"})

    assert (mismatch.status_code, mismatch.json()["error"]) == (400, "confirm_mismatch")
    assert (no_confirm.status_code, no_confirm.json()["error"]) == (400, "invalid_request")
    assert purged.status_code == 200, purged.text
    body = purged.json()
    assert (body["purged"], body["domain"], body["media_files_deleted"], body["rule"]["severity"]) == (True, "spam.example", 2, "suspend")
    assert body["deleted"] == {**DELETED, "server": 1, "following": 1, "media_entries": 2}
    assert (missing.status_code, missing.json()["error"]) == (404, "known_server_not_found")
    assert [call[0] for call in env.fake.calls] == ["purge_server", "delete_media_files"]
    # When the files went, the purge of the two databases was committed; the rule stays.
    assert env.fake.committed == [([("spam.example", "suspend")], [], 0)]
    assert _audit(env.settings) == [("federation.server_purge", {"domain": "spam.example", "deleted": {**DELETED, "server": 1, "following": 1, "media_entries": 2}})]


def test_old_routes_of_the_known_servers_and_the_domain_blocks_are_gone(env):
    for method, path in (("GET", "/api/admin/federation/known-servers"), ("POST", "/api/admin/federation/known-servers"), ("DELETE", "/api/admin/federation/known-servers"), ("GET", "/api/admin/federation/domain-blocks"), ("POST", "/api/admin/federation/domain-blocks"), ("DELETE", "/api/admin/federation/domain-blocks")):
        response = env.client.request(method, path, session=env.admin, json={"domain": "spam.example"} if method != "GET" else None)
        assert response.status_code in (404, 405), (method, path, response.status_code)
    assert _audit(env.settings) == []
