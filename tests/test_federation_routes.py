"""Internal federation API endpoints against the shared contract fixtures (Fedify sidecar design Sections 6.2 and 6.3, units FP1-3, FP2-2, and FP3-2).

The sidecar tests read the same files in ``tests/fixtures/federation_contract/``.
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from starlette.testclient import TestClient

from claire.api import federation_routes, server
from claire.api.federation_internal import AUDIENCE_FEDERATION_API, INTERNAL_PREFIX, create_internal_federation_app, ensure_service_key, load_service_key, service_key_path, signed_headers
from claire.federation import known_servers
from claire.store import accounts as accounts_store
from claire.store import actor_keys
from claire.store import auth_db
from claire.store import db as dbm
from claire.store import federation as federation_store
from claire.store.secrets import get_secret_service, reset_secret_service

FIXTURES = Path(__file__).parent / "fixtures" / "federation_contract"
NOW = 1_800_000_400
ALICE_PUBLIC_ID = 116412345678901234
ALICE_IRI = f"https://claire.example.com/ap/actors/{ALICE_PUBLIC_ID}"
BOB_IRI = "https://remote.example/users/bob"
INBOX_EVENT_FIXTURES = ["inbox_event_follow", "inbox_event_accept_follow", "inbox_event_undo_follow", "inbox_event_delete_actor", "inbox_event_update_actor", "inbox_event_blocked_domain", "inbox_event_not_an_actor", "inbox_event_ignored", "inbox_event_flag", "inbox_event_like", "inbox_event_undo_like", "inbox_event_no_object", "inbox_event_reports_rejected"]
FP2_FIXTURES = ["followers", "followers_next", "followers_not_found", "server_rules", *INBOX_EVENT_FIXTURES]
FP4_FIXTURES = ["client_tasks", "client_task_ack", "following", "timeline_interest", "timeline_event_create", "timeline_event_announce", "timeline_event_not_public", "timeline_event_delete", "timeline_event_mention", "timeline_event_private_notice"]
CONTRACT_141_FIXTURES = ["authorize_object", "kb_inbox_event", "timeline_event_kb_relay"]
# Contract 1.5 (unit FP4-6): the thread fetch. The test of these fixtures stores its own rows.
FP46_FIXTURES = ["context_tasks", "context_objects"]
FP3_FIXTURES = ["outbox_tasks", "outbox_task_ack", "outbox_task_ack_rejected", "outbox_task_ack_not_found", "object", "object_gone", "object_not_found", "actor_outbox", "actor_outbox_not_found", "actor_gone"]
# Contract 1.6 (unit FP4-9). The tests of these fixtures are in ``tests/test_federation_note_routes.py``: they need notes that change the outbox collection of the other fixtures.
FP49_FIXTURES = ["note", "note_gone", "interaction_tasks", "interaction_task_ack"]
# Contract 1.7 (unit FP4-9Q): quotes. The tests of these fixtures are in ``tests/test_federation_quotes.py``.
FP49Q_FIXTURES = ["quote_tasks", "quote_note", "quote_authorization", "quote_authorization_gone", "quote_event_request", "quote_event_nobody", "quote_event_accept"]
# Contract 1.19 (phase E6): the collections of an own object. ``tests/test_federation_object_collections.py`` tests them.
E6_FIXTURES = ["object_collection_replies", "object_collection_replies_page", "object_collection_likes", "object_collection_not_found"]
# Contract 1.20 (phase E4b): the rendition objects. ``tests/test_federation_rendition_objects.py`` tests them.
E4B_FIXTURES = ["object_rendition", "object_collection_renditions", "object_body", "object_body_unsigned"]
# Contract 1.21 (phase E5a): the source index. ``tests/test_federation_rendition_objects.py`` tests it.
E5A_FIXTURES = ["source_index", "source_index_unsigned"]
# Contract 1.22 (phase E9a): the +1 counts. ``tests/test_plus_ones.py`` tests them.
E9A_FIXTURES = ["object_collection_plus_ones"]
# Contract 1.23 (phase E7a): the fetches of opinions. ``tests/test_federation_opinions.py`` tests them.
E7A_FIXTURES = ["opinion_tasks", "opinion_objects"]
E10A_FIXTURES = ["fill_tasks", "fill_objects"]
# Contract 1.29 (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 14.3): the reports of the sidecar about other servers. ``test_server_reports_agree_with_fixtures`` stores the state before the calls.
FS_FIXTURES = ["server_contacts", "delivery_results", "delivery_gone"]
# Contract 1.39 (PRIVATE_NETWORK_FEDERATION_DESIGN.md Section 5.2): sidecar blocked-subdomain reports.
PRIVATE_FIXTURES = ["private_blocked"]
OBJECT_ID = 816412345678901234
SECOND_OBJECT_ID = 816412345678901235
GONE_OBJECT_ID = 816412345678901239
GONE_ACTOR_ID = 916412345678901234
ALICE_THEME_ID = 31
CANARY_ISS = "https://idp-canary.example/issuer"
CANARY_SUB = "canary-subject-7f3a"
CANARY_PROVIDER = "canary-provider-91c2"


@dataclass
class _Settings:
    db_file: Path
    data_dir: Path
    environment: str = "production"
    public_url: str = "https://claire.example.com/"
    inject_token: str = "owner-" + "o" * 32
    readonly_token: str = "readonly-" + "r" * 32
    cors_allowed_origins: str = ""
    fqdn: str = "claire.example.com"
    multi_theme: bool = True
    trusted_proxies: str = "10.0.0.0/8,fd00::/8"
    telemetry_retention_days: int = 30


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def _failed_days(conn, host: str, days: int, *, last: float = 1800000300.0) -> None:
    """Record failed deliveries to ``host`` on ``days`` different UTC days that end with the day of ``last`` (design Section 7.1)."""
    for day in range(days - 1, -1, -1):
        known_servers.record_delivery_results(conn, host, succeeded=0, failed=1, last_success_at=None, last_failure_at=last - day * 86400.0, last_error="timeout", now=last - day * 86400.0)


def _make_unavailable(conn, host: str) -> None:
    _failed_days(conn, host, known_servers.UNAVAILABLE_FAILURE_DAYS)
    server = known_servers.get_server(conn, host)
    assert server is not None and known_servers.availability(server) == "unavailable"


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    for key in list(os.environ):
        if key.startswith(("CLAIRE_", "CB_")):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CLAIRE_SECRET_KEY", "33" * 32)
    monkeypatch.setattr(federation_routes, "software_version", lambda: fixture("config")["response"]["software"]["version"])
    reset_secret_service()
    yield
    reset_secret_service()


def _add_account(conn, public_id: int, username: str, *, status: str = "active", profile_public: int = 1, display_name: str = "") -> int:
    cur = conn.execute(
        "INSERT INTO accounts (public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) VALUES (?, ?, 'member', ?, ?, ?, 1800000000, 1800000100.5, 1800000200.25)",
        (public_id, username, status, display_name, profile_public),
    )
    conn.commit()
    return int(cur.lastrowid)


class _Internal:
    """A signed client for the internal sub-application."""

    def __init__(self, settings: _Settings) -> None:
        self.settings = settings
        ensure_service_key(service_key_path(settings.data_dir))
        self.key = load_service_key(service_key_path(settings.data_dir))
        # A test can move this clock. The signature of each call uses the same time.
        self.now = float(NOW)
        routes = federation_routes.federation_internal_routes(settings, now=lambda: self.now)
        self.client = TestClient(create_internal_federation_app(settings, routes=routes, now=lambda: self.now))
        self.bodies: list[str] = []
        self.alice: int = 0
        self.bob: int = 0

    def call(self, request: dict):
        body = json.dumps(request["body"]).encode() if "body" in request else b""
        ts = str(int(self.now))
        headers = signed_headers(self.key, request["method"], request["path"], body, audience=AUDIENCE_FEDERATION_API, now=float(ts))
        response = self.client.request(request["method"], request["path"], content=body, headers=headers)
        self.bodies.append(response.text)
        return response

    def get(self, path: str):
        return self.call({"method": "GET", "path": f"{INTERNAL_PREFIX}{path}"})

    def assert_fixture(self, name: str) -> None:
        fx = fixture(name)
        response = self.call(fx["request"])
        assert response.status_code == fx["status"], name
        assert response.json() == fx["response"], name
        assert response.headers["cache-control"] == "no-store"

    def store(self) -> accounts_store.AccountStore:
        return accounts_store.AccountStore(dbm.connect_existing(self.settings.db_file))

    def set_state(self, *, mode: str = "network") -> None:
        store = self.store()
        try:
            store.set_setting("mode", mode, updated_by=1)
        finally:
            store.conn.close()

    def pause(self, account_id: int) -> None:
        """Make the profile of an account private: the account stays a federation actor and its content becomes private (FEDERATION_GO_LIVE_DESIGN.md decision GD5)."""
        store = self.store()
        try:
            store.update_profile_public(account_id, 0)
        finally:
            store.conn.close()


@pytest.fixture
def internal(tmp_path):
    """A network-mode server. ``alice`` is an actor with a public profile and has three followers, two published objects, one deleted object, and two outbox tasks. ``private_bob`` is an actor with ``profile_public=0``. ``suspended_carol`` and ``deleting_dave`` are not actors (so Carol's task 3 and object stay unpublished). One domain is blocked."""
    settings = _Settings(db_file=tmp_path / "claire.db", data_dir=tmp_path)
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        store = accounts_store.AccountStore(conn)
        store.complete_setup(1, username="admin_kim", display_name="Admin Kim")
        store.set_setting("mode", "network", updated_by=1)
        alice = _add_account(conn, ALICE_PUBLIC_ID, "alice", display_name="Alice Kim")
        _add_account(conn, 216412345678901234, "private_bob", profile_public=0)
        carol = _add_account(conn, 316412345678901234, "suspended_carol", status="suspended")
        _add_account(conn, 416412345678901234, "deleting_dave", status="deleting")
        for item in reversed(fixture("followers")["response"]["items"] + fixture("followers_next")["response"]["items"]):
            conn.execute("INSERT INTO federation_followers (public_id, account_id, actor_iri, inbox_iri, shared_inbox_iri, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)", (int(item["id"]), alice, item["actor_iri"], item["inbox_iri"], item["shared_inbox_iri"], 1800000300.0, 1800000300.0))
        federation_store.set_moderation_rule(conn, "blocked.example", severity="suspend", reject_media=False, reject_reports=False, obfuscate=False, note="", public_comment="", by=1, now=1800000300.0)
        # The other lists of ``server_rules.json`` (contract 1.29): a rule that rejects media files, a server that is unavailable, and a purge. A rule that rejects reports is not in the lists (``inbox_event_reports_rejected.json``).
        federation_store.set_moderation_rule(conn, "media.example", severity="none", reject_media=True, reject_reports=False, obfuscate=False, note="", public_comment="", by=1, now=1800000300.0)
        federation_store.set_moderation_rule(conn, "noreports.example", severity="none", reject_media=False, reject_reports=True, obfuscate=False, note="", public_comment="", by=1, now=1800000300.0)
        _make_unavailable(conn, "dead.example")
        federation_store.record_server_purge(conn, "purged.example", now=1800000300.0)
        bob = conn.execute("SELECT id FROM accounts WHERE username='private_bob'").fetchone()[0]
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, created_at, updated_at, account_id, number) VALUES (?, ?, 'alice public', 0, 1, 1, 1, ?, 516412345678901234)", (ALICE_THEME_ID, ALICE_THEME_ID, alice))
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, created_at, updated_at, account_id, number) VALUES (32, 32, 'carol public', 0, 1, 1, 1, ?, 516412345678901235)", (carol,))
        conn.execute("INSERT INTO documents (id, kb_id, title, detail, detail_format, detail_html, hidden, fetched_at) VALUES ('doc-published', ?, 'Published Title', 'Hello **world**', 'md', ?, 0, 1)", (ALICE_THEME_ID, '<p>Hello <strong>world</strong></p><script>alert(1)</script>'))
        conn.execute("INSERT INTO documents (id, kb_id, title, detail, detail_format, hidden, fetched_at) VALUES ('doc-second', ?, 'Second', 'Second *body*', 'md', 0, 1)", (ALICE_THEME_ID,))
        conn.execute("INSERT INTO documents (id, kb_id, title, detail, detail_format, hidden, fetched_at) VALUES ('doc-carol', 32, 'Of Carol', 'x', 'md', 0, 1)")
        conn.execute("INSERT INTO permalinks (token, kind, kb_id, target, link_access, created_at) VALUES ('sharetkn23456abc', 'document', ?, 'doc-published', 1, 1)", (ALICE_THEME_ID,))
        for public_id, document_id, account_id, kb_id, published_at, updated_at in ((OBJECT_ID, "doc-published", alice, ALICE_THEME_ID, 1800000310.0, 1800000320.0), (SECOND_OBJECT_ID, "doc-second", alice, ALICE_THEME_ID, 1800000340.0, 1800000340.0), (816412345678901236, "doc-carol", carol, 32, 1800000350.0, 1800000350.0)):
            conn.execute("INSERT INTO federation_objects (public_id, account_id, kb_id, document_id, published_by_account_id, published_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)", (public_id, account_id, kb_id, document_id, account_id, published_at, updated_at))
        federation_store.add_tombstone(conn, GONE_OBJECT_ID, "object", gone_at=1800000330.0)
        federation_store.add_tombstone(conn, GONE_ACTOR_ID, "actor", gone_at=1800000350.0)
        federation_store.add_outbox_task(conn, account_id=alice, kind="create", object_public_id=OBJECT_ID, now=1800000310.0)
        federation_store.add_outbox_task(conn, account_id=alice, kind="delete", object_public_id=GONE_OBJECT_ID, now=1800000331.0)
        # ``suspended_carol`` is not an actor: its ``create`` task waits.
        federation_store.add_outbox_task(conn, account_id=carol, kind="create", object_public_id=816412345678901236, now=1800000351.0)
        conn.commit()
    finally:
        conn.close()
    # client.db (RD27): the follows and the client tasks of the contract 1.3 fixtures.
    from claire.store import client_db

    client = client_db.connect_client_db(client_db.client_db_path(settings.db_file))
    try:
        for fid, request, actor_iri, state in ((1, "@carol@remote.example", None, "pending"), (3, "@dan@remote.example", "https://remote.example/users/dan", "accepted"), (4, "@frank@remote.example", "https://remote.example/users/frank", "pending")):
            client.execute("INSERT INTO federation_following (id, account_id, request, actor_iri, state, created_at, updated_at) VALUES (?, ?, ?, ?, ?, 1800000359.0, 1800000359.0)", (fid, alice, request, actor_iri, state))
        client.execute("INSERT INTO federation_client_outbox (id, account_id, kind, target_iri, ref_id, status, created_at) VALUES (1, ?, 'follow', NULL, 1, 'pending', 1800000360.0)", (alice,))
        client.execute("INSERT INTO federation_client_outbox (id, account_id, kind, target_iri, ref_id, status, created_at) VALUES (2, ?, 'reject_follow', 'https://remote.example/users/erin', NULL, 'pending', 1800000361.0)", (alice,))
        # suspended_carol is not an actor: its task waits.
        client.execute("INSERT INTO federation_client_outbox (id, account_id, kind, target_iri, ref_id, status, created_at) VALUES (3, ?, 'undo_follow', 'https://remote.example/users/x', NULL, 'pending', 1800000362.0)", (carol,))
        client.commit()
    finally:
        client.close()
    auth = auth_db.connect_auth_db(auth_db.auth_db_path(tmp_path))
    try:
        # External identity canary values (design Section 8.2 item 1).
        auth_db.link_account_identity(auth, iss=CANARY_ISS, sub=CANARY_SUB, account_id=alice, provider_id=CANARY_PROVIDER, created_account=False)
    finally:
        auth.close()
    client = _Internal(settings)
    client.alice = alice
    client.bob = bob
    return client


def _store_fixture_keys(internal: _Internal, account_id: int, name: str) -> None:
    svc = get_secret_service(internal.settings.data_dir / "auth" / "master.key")
    auth = auth_db.connect_auth_db(auth_db.auth_db_path(internal.settings.data_dir))
    try:
        for key in fixture(name)["response"]["keys"]:
            sealed = svc.encrypt(json.dumps(key["private_jwk"]), f"actor_key|{account_id}|{key['alg']}")
            auth.execute("INSERT INTO actor_keys VALUES (?, ?, ?, ?, ?, ?, ?)", (account_id, key["alg"], json.dumps(key["public_jwk"]), sealed.ciphertext, sealed.nonce, sealed.key_version, float(NOW)))
        auth.commit()
    finally:
        auth.close()


# --- Each endpoint agrees with its fixture (module interface) ---


@pytest.mark.parametrize("name", ["config", "actor_by_username", "actor_by_username_not_found", "actor", "actor_not_found", "actor_keys_not_found", "portable", "heartbeat_version_mismatch", *FP2_FIXTURES, *FP3_FIXTURES, *FP4_FIXTURES])
def test_endpoint_agrees_with_fixture(internal, name):
    assert federation_routes.CONTRACT_VERSION == "1.42"
    if name in ("actor", "actor_by_username", "object", "portable"):
        _store_fixture_keys(internal, internal.alice, "actor_keys")
        internal.get(f"/actors/{ALICE_PUBLIC_ID}")
    internal.assert_fixture(name)


def test_heartbeat_agrees_with_fixture_and_is_recorded(internal):
    assert federation_routes.read_heartbeat(internal.settings.data_dir) is None
    internal.assert_fixture("heartbeat")
    record = federation_routes.read_heartbeat(internal.settings.data_dir)
    assert record == {"received_at": float(NOW), **fixture("heartbeat")["request"]["body"]}

    # A sidecar with a different major version does not replace the record.
    internal.assert_fixture("heartbeat_version_mismatch")
    assert federation_routes.read_heartbeat(internal.settings.data_dir) == record


def test_keys_agree_with_fixtures(internal):
    _store_fixture_keys(internal, internal.alice, "actor_keys")
    _store_fixture_keys(internal, actor_keys.SERVER_ACTOR_ACCOUNT_ID, "server_actor_keys")
    internal.assert_fixture("actor_keys")
    internal.assert_fixture("server_actor_keys")


def test_thread_fetch_agrees_with_fixtures(internal):
    """Contract 1.5 (unit FP4-6): ``alice`` has the item ``notes/40`` and a ``fetch_context`` task for it. The sidecar takes the task and gives one reply of the thread."""
    from claire.store import client_db
    from claire.store import federation_client as client_store

    root = {"object_iri": "https://remote.example/notes/40", "url": None, "type": "Note", "author": {"iri": "https://remote.example/users/dan", "name": None, "handle": "@dan@remote.example"}, "name": None, "summary": None, "sensitive": False, "content_html": "<p>root</p>", "language": None, "published_at": 1800000350.0, "updated_at": None, "attachments": [], "context": "https://remote.example/contexts/40", "in_reply_to": None}
    client = client_db.connect_client_existing(client_db.client_db_path(internal.settings.db_file))
    try:
        client_store.upsert_timeline_item(client, account_id=internal.alice, item=root, announced_by=None, in_timeline=True, now=1800000351.0)
        item_id = client.execute("SELECT id FROM federation_timeline_items WHERE object_iri=?", (root["object_iri"],)).fetchone()[0]
        client.execute("INSERT INTO federation_client_outbox (id, account_id, kind, target_iri, ref_id, status, created_at) VALUES (4, ?, 'fetch_context', ?, ?, 'pending', 1800000363.0)", (internal.alice, root["object_iri"], item_id))
        client.commit()
    finally:
        client.close()
    # The objects of a task that the sidecar did not take yet are accepted too: the lease is not a condition.
    internal.assert_fixture("context_tasks")
    internal.assert_fixture("context_objects")
    client = client_db.connect_client_existing(client_db.client_db_path(internal.settings.db_file), readonly=True)
    try:
        assert [tuple(r) for r in client.execute("SELECT account_id, object_iri, in_timeline, in_reply_to_iri FROM federation_timeline_items WHERE object_iri LIKE '%/notes/41'")] == [(internal.alice, "https://remote.example/notes/41", 0, "https://remote.example/notes/40")]
        # The thread fetch task is not in the list of the other client tasks.
        assert [r[0] for r in client.execute("SELECT id FROM federation_client_outbox WHERE lease_until IS NOT NULL")] == [4]
    finally:
        client.close()
    for name, model in (("context_tasks", federation_routes.ContextTasksResponse), ("context_objects", federation_routes.ContextObjectsResponse)):
        with pytest.raises(ValueError):
            model.model_validate({**fixture(name)["response"], "extra_field": 1})


def test_actor_featured_and_tags_agree_with_fixtures(internal):
    from claire.store import client_db

    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        conn.execute("DELETE FROM federation_objects WHERE public_id=?", (SECOND_OBJECT_ID,))
        conn.commit()
    finally:
        conn.close()
    client = client_db.connect_client_existing(client_db.client_db_path(internal.settings.db_file))
    try:
        client.execute(
            "INSERT INTO federation_notes (public_id, account_id, in_reply_to_iri, tags_json, content_text, content_html, published_at, updated_at) VALUES (816412345678901290, ?, NULL, ?, '#philosophy note', '<p>#philosophy note</p>', ?, ?)",
            (internal.alice, json.dumps(["philosophy"]), float(NOW), float(NOW)),
        )
        client.commit()
    finally:
        client.close()
    internal.assert_fixture("actor_featured")
    internal.assert_fixture("actor_featured_tags")


def test_fixture_files_all_have_a_test(internal):
    covered = {"config", "heartbeat", "heartbeat_version_mismatch", "actor_by_username", "actor_by_username_not_found", "actor", "actor_not_found", "actor_featured", "actor_featured_tags", "actor_keys", "actor_keys_not_found", "server_actor_keys", "portable", *FP2_FIXTURES, *FP3_FIXTURES, *FP4_FIXTURES, *CONTRACT_141_FIXTURES, *FP46_FIXTURES, *FP49_FIXTURES, *FP49Q_FIXTURES, *E6_FIXTURES, *E4B_FIXTURES, *E5A_FIXTURES, *E9A_FIXTURES, *E7A_FIXTURES, *E10A_FIXTURES, *FS_FIXTURES, *PRIVATE_FIXTURES}
    assert {p.stem for p in FIXTURES.glob("*.json")} == covered
    for path in FIXTURES.glob("*.json"):
        assert set(json.loads(path.read_text())) == {"request", "status", "response"}


def test_response_models_are_sealed():
    models = {"config": federation_routes.ConfigResponse, "actor": federation_routes.ActorRecord, "actor_featured": federation_routes.ActorFeaturedResponse, "actor_featured_tags": federation_routes.ActorFeaturedTagsResponse, "heartbeat": federation_routes.HeartbeatResponse, "actor_keys": federation_routes.ActorKeysResponse, "portable": federation_routes.PortableResolveResponse, "followers": federation_routes.FollowersResponse, "following": federation_routes.FollowingResponse, "server_rules": federation_routes.ServerRulesResponse, "private_blocked": federation_routes.PrivateBlockedResponse, "server_contacts": federation_routes.ServerContactsResponse, "delivery_results": federation_routes.DeliveryResultsResponse, "delivery_gone": federation_routes.DeliveryGoneResponse, "inbox_event_follow": federation_routes.InboxEventResponse, "outbox_tasks": federation_routes.OutboxTasksResponse, "outbox_task_ack": federation_routes.OutboxAckResponse, "object": federation_routes.ObjectRecord, "actor_outbox": federation_routes.ActorOutboxResponse, "timeline_event_create": federation_routes.TimelineEventResponse, "timeline_interest": federation_routes.TimelineInterestResponse, "authorize_object": federation_routes.AuthorizeObjectResponse, "kb_inbox_event": federation_routes.KbInboxEventResponse}
    for name, model in models.items():
        body = fixture(name)["response"]
        model.model_validate(body)
        with pytest.raises(ValueError):
            model.model_validate({**body, "extra_field": 1})


def _heartbeat_body(**changes) -> bytes:
    """The heartbeat of the fixture with changed top-level fields. A value ``...`` removes the field."""
    body = {**fixture("heartbeat")["request"]["body"], **changes}
    return json.dumps({key: value for key, value in body.items() if value is not ...}).encode("utf-8")


def _diagnostics(**changes) -> dict:
    """The diagnostic records of the heartbeat fixture (contract 1.26) with changed fields."""
    return {**fixture("heartbeat")["request"]["body"]["diagnostics"], **changes}


def _delivery(**changes) -> dict:
    """The first delivery record of the heartbeat fixture with changed fields."""
    return {**fixture("heartbeat")["request"]["body"]["diagnostics"]["deliveries"][0], **changes}


_HEARTBEAT_1_12 = b'{"contract_version": "1.12", "sidecar_version": "0.1.0", "queue_depth": 3, "self_check": {"ok": true, "checked_at": 1.0}, "knowledge_self_check": {"checked_at": 1.0, "failed_paths": [], "signed": {"result": "ok"}}, "loops": {"knowledge_reads": {"running": false, "progress_at": 1.0, "error": null, "error_at": null}, "knowledge_exchange": {"running": false, "progress_at": 1.0, "error": null, "error_at": null}}}'


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"[]",
        b'{"contract_version": "1.13"}',
        # A sidecar of contract 1.12 has no marker, no path record, no answer records, and no traffic counters. An absent field gets no default value.
        _HEARTBEAT_1_12,
        _heartbeat_body(marker=...),
        _heartbeat_body(public_host=...),
        _heartbeat_body(traffic=...),
        _heartbeat_body(queue_depth="3"),
        _heartbeat_body(extra=1),
        _heartbeat_body(contract_version="one"),
        _heartbeat_body(marker="short"),
        _heartbeat_body(self_check={"ok": True, "checked_at": 1.0}),
        _heartbeat_body(self_check={"ok": False, "checked_at": 1.0, "answer": {"path": "/x", "problem": "not_routed", "party": "bad_party", "status": 404, "error": None, "via_cdn": None, "server": None, "media_type": None, "mitigation": None, "received": None}}),
        _heartbeat_body(public_host={"host": "claire.example.com", "addresses": [{"address": "203.0.113.5", "class": "public"}], "error": None}),
        # The diagnostic records (contract 1.26) are sealed and bounded: a sidecar of contract 1.25 has none, a list has a maximum length, and a record has no free text.
        _heartbeat_body(diagnostics=...),
        _heartbeat_body(diagnostics=_diagnostics(deliveries=[_delivery()] * 501)),
        _heartbeat_body(diagnostics=_diagnostics(deliveries=[_delivery(body="{}")])),
        _heartbeat_body(diagnostics=_diagnostics(deliveries=[_delivery(status=0)])),
        _heartbeat_body(diagnostics=_diagnostics(deliveries=[_delivery(activity_id="https://claire.example.com/" + "a" * 512)])),
        _heartbeat_body(diagnostics=_diagnostics(inbound_rejections=[{**_diagnostics()["inbound_rejections"][0], "reason": "Key fetch failed: <html>"}])),
        _heartbeat_body(diagnostics=_diagnostics(inbound_decisions=[{**_diagnostics()["inbound_decisions"][0], "recipient": "alice"}])),
    ],
)
def test_heartbeat_refuses_a_request_outside_the_model(internal, body):
    path = f"{INTERNAL_PREFIX}/heartbeat"
    ts = str(NOW)
    response = internal.client.post(path, content=body, headers=signed_headers(internal.key, "POST", path, body, audience=AUDIENCE_FEDERATION_API, now=float(ts)))
    assert response.status_code == 400
    assert federation_routes.read_heartbeat(internal.settings.data_dir) is None


# --- Actor rule FK4: all states that are not federated give the same 404 ---


@pytest.mark.parametrize("username, public_id", [("suspended_carol", 316412345678901234), ("deleting_dave", 416412345678901234), ("nobody", 999999999999999999)])
def test_non_federated_account_gets_the_same_404(internal, username, public_id):
    reference = internal.get("/actors/by-username/no_such_account")
    assert reference.status_code == 404
    for path in (f"/actors/by-username/{username}", f"/actors/{public_id}", f"/actors/{public_id}/keys", f"/actors/{public_id}/followers", f"/actors/{public_id}/outbox"):
        response = internal.get(path)
        assert (response.status_code, response.content) == (404, reference.content), path
    auth = auth_db.connect_auth_db(auth_db.auth_db_path(internal.settings.data_dir))
    try:
        assert auth.execute("SELECT COUNT(*) FROM actor_keys").fetchone()[0] == 0
    finally:
        auth.close()


def test_the_actors_are_the_same_in_single_mode(internal):
    """KNOWLEDGE_FEDERATION_DESIGN.md Section 15 rule 5 and KD2: the server actor and the account actors work in single mode with the rules of network mode."""
    internal.set_state(mode="single")
    for path in ("/actors/by-username/alice", f"/actors/{ALICE_PUBLIC_ID}", f"/actors/{ALICE_PUBLIC_ID}/keys", "/actors/server/keys"):
        assert internal.get(path).status_code == 200, path
    assert internal.get("/config").json()["mode"] == "single"


def test_the_stored_value_of_the_old_switch_has_no_effect(internal):
    """Federation has no switch (FEDERATION_GO_LIVE_DESIGN.md decision GD4). A row ``federation`` that an older version stored in ``server_settings`` is not read."""
    store = internal.store()
    try:
        store.set_setting("federation", "off", updated_by=1)
    finally:
        store.conn.close()
    for path in ("/actors/by-username/alice", f"/actors/{ALICE_PUBLIC_ID}", f"/actors/{ALICE_PUBLIC_ID}/keys", "/actors/server/keys"):
        assert internal.get(path).status_code == 200, path
    config = internal.get("/config").json()
    assert "federation" not in config and config["federated_actors"] > 0


@pytest.mark.parametrize("raw", ["0", "01", "+1", "-1", "1e3", "abc", "%EF%BC%91%EF%BC%92", "9" * 20, "Server"])
def test_invalid_public_id_is_404(internal, raw):
    assert internal.get(f"/actors/{raw}").status_code == 404
    assert internal.get(f"/actors/{raw}/keys").status_code == 404


def test_username_lookup_ignores_case_and_server_is_not_an_actor_record(internal):
    assert internal.get("/actors/by-username/ALICE").json()["public_id"] == str(ALICE_PUBLIC_ID)
    assert internal.get("/actors/server").status_code == 404


# --- Keys ---


def test_keys_are_generated_one_time_and_decrypt_for_the_actor_only(internal):
    first = internal.get(f"/actors/{ALICE_PUBLIC_ID}/keys")
    assert first.status_code == 200
    assert [k["alg"] for k in first.json()["keys"]] == ["rsa2048", "ed25519", "portable_ed25519"]
    assert internal.get(f"/actors/{ALICE_PUBLIC_ID}/keys").json() == first.json()

    server = internal.get("/actors/server/keys").json()
    assert server["public_id"] == "server"
    assert [k["alg"] for k in server["keys"]] == ["rsa2048", "ed25519"]
    assert server["keys"] != first.json()["keys"]
    auth = auth_db.connect_auth_db(auth_db.auth_db_path(internal.settings.data_dir))
    try:
        owners = [tuple(r) for r in auth.execute("SELECT account_id, alg FROM actor_keys ORDER BY account_id, alg")]
    finally:
        auth.close()
    assert owners == [(0, "ed25519"), (0, "rsa2048"), (internal.alice, "ed25519"), (internal.alice, "portable_ed25519"), (internal.alice, "rsa2048")]


# --- No auth.db identity field in a response (design Section 8.2 item 1) ---


def test_no_identity_field_in_any_response(internal):
    for name in ("config", "heartbeat", "actor_by_username", "actor", *FP2_FIXTURES, *FP3_FIXTURES):
        internal.call(fixture(name)["request"])
    internal.get(f"/actors/{ALICE_PUBLIC_ID}/keys")
    internal.get("/actors/server/keys")
    blob = "".join(internal.bodies)
    for canary in (CANARY_ISS, CANARY_SUB, CANARY_PROVIDER, "idp-canary"):
        assert canary not in blob
    record = internal.get(f"/actors/{ALICE_PUBLIC_ID}").json()
    assert set(record) == {"public_id", "username", "display_name", "activated_at", "updated_at", "profile_url", "discoverable", "summary", "icon", "image", "fields", "indexable", "portable_did", "portable_actor_path", "gateways", "aliases", "moved_to", "hide_collections"}
    # The internal account ID and the server role are not in the record.
    assert internal.alice not in record.values() and "member" not in record.values()


# --- Inbox events (design Section 6.3, unit FP2-2) ---


def _event(type_: str = "Follow", **changes) -> dict:
    """The body of the ``Follow`` fixture with changes. ``actor`` replaces fields of the actor."""
    body = json.loads(json.dumps(fixture("inbox_event_follow")["request"]["body"]))
    body["type"] = type_
    body["actor"].update(changes.pop("actor", {}))
    body.update(changes)
    return body


def _post_event(internal: _Internal, body: dict):
    return internal.call({"method": "POST", "path": f"{INTERNAL_PREFIX}/inbox-events", "body": body})


def _follower_rows(internal: _Internal) -> list[tuple]:
    conn = dbm.connect_existing(internal.settings.db_file, readonly=True)
    try:
        return [tuple(r) for r in conn.execute("SELECT account_id, actor_iri, inbox_iri, shared_inbox_iri FROM federation_followers ORDER BY public_id")]
    finally:
        conn.close()


def test_repeated_follow_makes_one_row_and_undo_removes_it(internal):
    before = _follower_rows(internal)
    first = _post_event(internal, _event())
    second = _post_event(internal, _event(event_id="https://remote.example/activities/retry"))
    assert first.json() == second.json() == {"decision": "accepted", "reply": "accept", "reason": None}
    assert sorted(_follower_rows(internal)) == sorted([*before, (internal.alice, BOB_IRI, f"{BOB_IRI}/inbox", "https://remote.example/inbox")])
    assert internal.get(f"/actors/{ALICE_PUBLIC_ID}/followers").json()["total"] == 4
    # The number of the new row has the time of the event. The rows of the fixture have larger numbers.
    made = internal.get(f"/actors/{ALICE_PUBLIC_ID}/followers").json()["items"][-1]
    assert made["actor_iri"] == BOB_IRI and int(made["id"]) >> 16 == NOW * 1000

    for _ in range(2):
        assert _post_event(internal, _event("Undo", object_type="Follow")).json() == {"decision": "accepted", "reply": None, "reason": None}
    assert _follower_rows(internal) == before


def test_event_from_a_blocked_domain_is_rejected(internal):
    before = _follower_rows(internal)
    blocked = {"decision": "rejected", "reply": None, "reason": "blocked_domain"}
    assert _post_event(internal, _event(actor={"iri": "https://blocked.example/users/eve"})).json() == blocked
    # The block also applies to the inbox addresses, and to all event types.
    assert _post_event(internal, _event(actor={"inbox": "https://sub.blocked.example/inbox"})).json() == blocked
    assert _post_event(internal, _event(actor={"shared_inbox": "https://BLOCKED.example/inbox"})).json() == blocked
    assert _post_event(internal, _event("Like", actor={"iri": "https://blocked.example/users/eve"})).json() == blocked
    assert _follower_rows(internal) == before

    # A block that is added later stops an Update from an actor that is a follower.
    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        federation_store.set_moderation_rule(conn, "remote.example", severity="suspend", reject_media=False, reject_reports=False, obfuscate=False, note="", public_comment="", by=1, now=float(NOW))
        conn.commit()
    finally:
        conn.close()
    u1 = "https://remote.example/users/u1"
    assert _post_event(internal, _event("Update", actor={"iri": u1, "inbox": "https://remote.example/moved"}, object_iri=u1, recipient_public_id=None)).json() == blocked
    assert _follower_rows(internal) == before


@pytest.mark.parametrize(
    "changes",
    [
        {"type_": "Like"},
        {"type_": "Announce"},
        {"type_": "Create", "object_type": "Note", "object_iri": "https://remote.example/notes/1"},
        {"type_": "Offer"},
        {"type_": "Accept", "object_type": "Follow"},
        {"type_": "Undo", "object_type": "Like"},
        {"type_": "Undo", "object_type": None},
        {"type_": "Delete", "object_iri": "https://remote.example/notes/1"},
        {"type_": "Delete", "object_iri": None},
        {"type_": "Update", "object_iri": "https://remote.example/notes/1"},
        {"type_": "follow"},
    ],
)
def test_event_type_outside_the_v1_set_is_ignored(internal, changes):
    before = _follower_rows(internal)
    assert _post_event(internal, _event(**changes)).json() == {"decision": "ignored", "reply": None, "reason": "unsupported_type"}
    assert _follower_rows(internal) == before


def test_delete_and_update_of_a_remote_actor_apply_to_all_accounts(internal):
    u1 = "https://remote.example/users/u1"
    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        admin_row, _made = federation_store.upsert_follower(conn, account_id=1, actor_iri=u1, inbox_iri=f"{u1}/inbox", shared_inbox_iri=None, salt=accounts_store.AccountStore(conn).id_salt(), now=float(NOW))
        conn.commit()
    finally:
        conn.close()

    update = _event("Update", actor={"iri": u1, "inbox": "https://remote.example/moved/u1", "shared_inbox": None}, object_iri=u1, object_type="Person", recipient_public_id=None)
    assert _post_event(internal, update).json() == {"decision": "accepted", "reply": None, "reason": None}
    assert sorted(row for row in _follower_rows(internal) if row[1] == u1) == [(1, u1, "https://remote.example/moved/u1", None), (internal.alice, u1, "https://remote.example/moved/u1", None)]

    delete = _event("Delete", actor={"iri": u1, "inbox": f"{u1}/inbox"}, object_iri=u1, object_type=None, recipient_public_id=None)
    for _ in range(2):
        assert _post_event(internal, delete).json() == {"decision": "accepted", "reply": None, "reason": None}
    rows = _follower_rows(internal)
    assert len(rows) == 2 and all(row[1] != u1 for row in rows)
    assert admin_row.public_id > 0


@pytest.mark.parametrize(
    "changes, reason",
    [
        ({"actor": {"iri": "http://remote.example/users/bob"}}, "invalid_actor"),
        ({"actor": {"inbox": "http://remote.example/users/bob/inbox"}}, "invalid_actor"),
        ({"actor": {"iri": "https://claire.example.com/ap/actors/316412345678901234"}}, "invalid_actor"),
        ({"actor": {"shared_inbox": "https://CLAIRE.example.com/ap/inbox"}}, "invalid_actor"),
        ({"actor": {"iri": "https://user:secret@remote.example/users/bob"}}, "invalid_actor"),
        ({"actor": {"iri": "acct:bob@remote.example"}}, "invalid_actor"),
        ({"actor": {"inbox": "https:///inbox"}}, "invalid_actor"),
        ({"object_iri": None}, "not_an_actor"),
        ({"object_iri": "https://other.example/ap/actors/116412345678901234"}, "not_an_actor"),
        ({"object_iri": f"{ALICE_IRI}/"}, "not_an_actor"),
        ({"object_iri": "https://claire.example.com/ap/actors/server", "recipient_public_id": None}, "not_an_actor"),
        ({"object_iri": "https://claire.example.com/ap/actors/316412345678901234", "recipient_public_id": None}, "not_an_actor"),
        ({"object_iri": "https://claire.example.com/ap/actors/999999999999999999", "recipient_public_id": None}, "not_an_actor"),
        ({"recipient_public_id": "216412345678901234"}, "recipient_mismatch"),
    ],
)
def test_follow_that_policy_refuses_is_rejected_and_stores_nothing(internal, changes, reason):
    before = _follower_rows(internal)
    assert _post_event(internal, _event(**changes)).json() == {"decision": "rejected", "reply": None, "reason": reason}
    assert _follower_rows(internal) == before


def test_follow_through_the_shared_inbox_has_no_recipient(internal):
    assert _post_event(internal, _event(recipient_public_id=None)).json()["reply"] == "accept"
    assert (internal.alice, BOB_IRI, f"{BOB_IRI}/inbox", "https://remote.example/inbox") in _follower_rows(internal)


def test_undo_follow_applies_to_an_account_that_is_not_an_actor(internal):
    _post_event(internal, _event())
    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        conn.execute("UPDATE accounts SET status='suspended' WHERE id=?", (internal.alice,))
        conn.commit()
    finally:
        conn.close()
    assert _post_event(internal, _event()).json()["reason"] == "not_an_actor"
    assert _post_event(internal, _event("Undo", object_type="Follow")).json()["decision"] == "accepted"
    assert all(row[1] != BOB_IRI for row in _follower_rows(internal))


@pytest.mark.parametrize(
    "change",
    [
        {"extra": 1},
        {"verified_by": "none"},
        {"recipient_public_id": "0116412345678901234"},
        {"recipient_public_id": 116412345678901234},
        {"type": ""},
        {"event_id": "x" * 2049},
        {"actor": {"iri": BOB_IRI, "inbox": f"{BOB_IRI}/inbox"}},
        {"actor": {"iri": BOB_IRI, "inbox": f"{BOB_IRI}/inbox", "shared_inbox": None, "name": "Bob"}},
        {"object_iri": ""},
    ],
)
def test_inbox_event_outside_the_model_is_refused(internal, change):
    before = _follower_rows(internal)
    body = {**fixture("inbox_event_follow")["request"]["body"], **change}
    assert _post_event(internal, body).status_code == 400
    absent = dict(fixture("inbox_event_follow")["request"]["body"])
    del absent["object_type"]
    assert _post_event(internal, absent).status_code == 400
    assert _follower_rows(internal) == before


# --- Followers and the rules for other servers (design Section 6.2, unit FP2-2; contract 1.29) ---


def test_follower_pages_have_inbox_addresses_only_and_refuse_a_bad_cursor(internal):
    page = internal.get(f"/actors/{ALICE_PUBLIC_ID}/followers").json()
    assert (page["total"], len(page["items"]), page["next_max_id"]) == (3, 3, None)
    assert all(set(item) == {"id", "actor_iri", "inbox_iri", "shared_inbox_iri"} for item in page["items"])
    oldest = page["items"][-1]["id"]
    assert [i["id"] for i in internal.get(f"/actors/{ALICE_PUBLIC_ID}/followers?min_id={oldest}&limit=1").json()["items"]] == [page["items"][1]["id"]]
    assert [i["id"] for i in internal.get(f"/actors/{ALICE_PUBLIC_ID}/followers?since_id={oldest}&limit=1").json()["items"]] == [page["items"][0]["id"]]
    for query in ("max_id=abc", "limit=0", "limit=81", f"max_id={oldest}&min_id={oldest}", "max_id=01"):
        response = internal.get(f"/actors/{ALICE_PUBLIC_ID}/followers?{query}")
        assert (response.status_code, response.json()) == (400, {"error": "invalid_request"}), query


def _db(internal: _Internal, fn):
    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        result = fn(conn)
        conn.commit()
        return result
    finally:
        conn.close()


def _known(internal: _Internal, host: str) -> known_servers.KnownServer | None:
    return _db(internal, lambda conn: known_servers.get_server(conn, host))


def _client_db(internal: _Internal):
    from claire.store import client_db

    return client_db.connect_client_existing(client_db.client_db_path(internal.settings.db_file))


def test_server_rules_have_the_entity_tag_of_config_and_the_old_route_is_gone(internal):
    """Contract 1.29 (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Sections 7.3 and 14.3): the entity tag of the rules is only in ``config``. It changes when one of the four lists changes."""
    etag = internal.get("/config").json()["server_rules_etag"]
    assert internal.get("/server-rules").json() == fixture("server_rules")["response"]
    assert internal.get("/domain-blocks").status_code == 404
    previous = etag
    changes = [
        lambda conn: federation_store.set_moderation_rule(conn, "Worse.Example", severity="suspend", reject_media=False, reject_reports=False, obfuscate=False, note="", public_comment="", by=1, now=float(NOW)),
        lambda conn: _make_unavailable(conn, "gone.example"),
        lambda conn: known_servers.restart_delivery(conn, "gone.example", by="admin:1", now=float(NOW)),
        lambda conn: federation_store.record_server_purge(conn, "purged-too.example", now=float(NOW)),
        lambda conn: federation_store.set_moderation_rule(conn, "media.example", severity="none", reject_media=False, reject_reports=True, obfuscate=False, note="", public_comment="", by=1, now=float(NOW)),
    ]
    for change in changes:
        _db(internal, change)
        tag = internal.get("/config").json()["server_rules_etag"]
        assert tag != previous
        previous = tag
    rules = internal.get("/server-rules").json()
    assert rules == {"suspended": ["blocked.example", "worse.example"], "unavailable": ["dead.example"], "reject_media": [], "purged": [{"host": "purged-too.example", "at": float(NOW)}, {"host": "purged.example", "at": 1800000300.0}], "private_allowlist": []}
    # A rule that only rejects reports changes no list: the entity tag stays.
    _db(internal, lambda conn: federation_store.set_moderation_rule(conn, "noreports.example", severity="none", reject_media=False, reject_reports=True, obfuscate=True, note="x", public_comment="", by=1, now=float(NOW)))
    assert internal.get("/config").json()["server_rules_etag"] == previous


def test_private_blocked_agrees_with_fixture(internal):
    """Contract 1.39 (PRIVATE_NETWORK_FEDERATION_DESIGN.md Section 5.2): sidecar reports blocked subdomains matching an include_subdomains=false parent."""
    from claire.federation import private_network

    _db(internal, lambda conn: private_network.add_private_allowlist_entries(conn, [("ap.internal.example", False, "")], by=1, now=float(NOW)))
    internal.assert_fixture("private_blocked")
    events = private_network.read_private_blocked(internal.settings.data_dir, now=float(NOW))
    assert len(events) == 1
    assert (events[0]["host"], events[0]["parent_host"], events[0]["source"], events[0]["context"], events[0]["count"]) == ("media.ap.internal.example", "ap.internal.example", "sidecar", "fetch", 3)


def test_server_reports_agree_with_fixtures(internal):
    """Contract 1.29 (design Sections 6.2, 7.2, and 7.4). ``down.example`` failed on 6 UTC days before the report: the report gives the seventh day."""
    report_time = fixture("delivery_results")["request"]["body"]["results"][1]["last_failure_at"]
    _db(internal, lambda conn: _failed_days(conn, "down.example", known_servers.UNAVAILABLE_FAILURE_DAYS - 1, last=report_time - 86400.0))
    etag = internal.get("/config").json()["server_rules_etag"]
    for name in FS_FIXTURES:
        internal.assert_fixture(name)

    # The refused contacts (Section 6.2): a host without a valid signature is not verified; a refusal of a rule is verified. The host of this server gets no row.
    unsigned, blocked = _known(internal, "unsigned.example"), _known(internal, "sub.blocked.example")
    assert unsigned is not None and (unsigned.source, unsigned.verified_at, unsigned.rejected_count, unsigned.last_rejected_reason, unsigned.last_contact_at) == ("remote_rejected", None, 3, "key_fetch_failed:timeout", None)
    assert blocked is not None and (blocked.source, blocked.verified_at is not None, blocked.rejected_count, blocked.last_rejected_reason) == ("remote_rejected", True, 1, "blocked_domain")
    assert _known(internal, "claire.example.com") is None
    # The delivery results (Section 7.2): the failure is before the success, so the server is available; the seventh failed day makes ``down.example`` unavailable.
    remote, down = _known(internal, "remote.example"), _known(internal, "down.example")
    assert remote is not None and (remote.source, known_servers.availability(remote), remote.delivery_last_success_at, remote.delivery_last_error) == ("local_delivery", "available", 1800000395.0, "503")
    assert down is not None and (known_servers.availability(down), down.delivery_failure_days, down.delivery_last_error) == ("unavailable", 7, "timeout")
    assert internal.get("/server-rules").json()["unavailable"] == ["dead.example", "down.example"]
    assert internal.get("/config").json()["server_rules_etag"] != etag
    # A second report of the same host does not make it unavailable again.
    again = internal.call(fixture("delivery_results")["request"])
    assert again.json() == {"recorded": 2, "unavailable": []}
    # The gone inbox (Section 7.4): its follower is removed; the server stays a known server.
    assert [row[1] for row in _follower_rows(internal)] == ["https://remote.example/users/u1", "https://remote.example/users/u3"]
    assert _known(internal, "remote.example") is not None


def test_a_gone_inbox_removes_the_followers_of_both_tables_and_a_circuit_breaker_ttl_removes_nothing(internal):
    from claire.federation.knowledge import actors as kf_actors

    u1 = "https://remote.example/users/u1"
    _db(internal, lambda conn: kf_actors.add_follower(conn, 516412345678901234, actor_iri=u1, domain="remote.example", follow_iri=f"{u1}#follows/1", now=float(NOW)))
    gone = lambda **changes: internal.call({"method": "POST", "path": f"{INTERNAL_PREFIX}/delivery-gone", "body": {"inbox": "https://remote.example/inbox", "status": 404, "reason": "http", "actor_ids": [u1], **changes}})  # noqa: E731
    assert gone(status=None, reason="circuit-breaker-ttl").json() == {"removed_followers": 0}
    # Another status removes nothing.
    assert gone(status=500).json() == {"removed_followers": 0}
    assert len(_follower_rows(internal)) == 3
    assert gone().json() == {"removed_followers": 2}
    assert all(row[1] != u1 for row in _follower_rows(internal))
    assert _db(internal, lambda conn: conn.execute("SELECT COUNT(*) FROM kf_kb_followers").fetchone()[0]) == 0
    # The status and the reason must agree.
    assert gone(status=None).status_code == 400
    assert gone(reason="circuit-breaker-ttl").status_code == 400


@pytest.mark.parametrize(
    "path, body",
    [
        ("/server-contacts", {"contacts": []}),
        ("/server-contacts", {"contacts": [{"host": "a.example", "reason": "invalid_signature", "verified": False, "count": 1, "last_at": 1.0}] * 201}),
        ("/server-contacts", {"contacts": [{"host": "a.example", "reason": "Invalid Signature", "verified": False, "count": 1, "last_at": 1.0}]}),
        ("/server-contacts", {"contacts": [{"host": "a.example", "reason": "invalid_signature", "verified": False, "count": 0, "last_at": 1.0}]}),
        ("/server-contacts", {"contacts": [{"host": "a.example", "reason": "invalid_signature", "verified": "no", "count": 1, "last_at": 1.0}]}),
        ("/delivery-results", {"results": []}),
        ("/delivery-results", {"results": [{"host": "a.example", "succeeded": 0, "failed": 1, "last_success_at": None, "last_failure_at": 1.0, "last_error": "refused"}]}),
        ("/delivery-results", {"results": [{"host": "a.example", "succeeded": -1, "failed": 1, "last_success_at": None, "last_failure_at": 1.0, "last_error": None}]}),
        ("/delivery-results", {"results": [{"host": "a.example", "succeeded": 0, "failed": 1, "last_success_at": None, "last_failure_at": 1.0, "last_error": None, "extra": 1}]}),
        ("/delivery-gone", {"inbox": "https://a.example/inbox", "status": 410, "reason": "gone", "actor_ids": []}),
        ("/delivery-gone", {"inbox": "https://a.example/inbox", "status": 410, "reason": "http"}),
    ],
)
def test_a_report_outside_the_model_is_refused_and_stores_nothing(internal, path, body):
    response = internal.call({"method": "POST", "path": f"{INTERNAL_PREFIX}{path}", "body": body})
    assert (response.status_code, response.json()) == (400, {"error": "invalid_request"})
    assert _known(internal, "a.example") is None


def test_a_report_item_with_a_host_that_is_not_valid_is_skipped(internal):
    body = {"contacts": [{"host": "bad host", "reason": "invalid_signature", "verified": False, "count": 1, "last_at": 1.0}, {"host": "Good.Example", "reason": "invalid_signature", "verified": False, "count": 2, "last_at": 1.0}]}
    assert internal.call({"method": "POST", "path": f"{INTERNAL_PREFIX}/server-contacts", "body": body}).json() == {"stored": 1, "skipped": 1}
    good = _known(internal, "good.example")
    assert good is not None and good.rejected_count == 2


# --- Contacts of other servers (design Section 6.1, unit FS2) ---


def test_a_verified_inbound_activity_makes_a_known_server_and_ends_unavailable(internal):
    assert _known(internal, "remote.example") is None
    assert _post_event(internal, _event()).json()["decision"] == "accepted"
    server = _known(internal, "remote.example")
    assert server is not None and (server.source, server.verified_at, server.last_contact_at) == ("remote_activity", float(NOW), float(NOW))
    # An activity that Claire ignores is a contact too.
    internal.now = float(NOW + 600)
    assert _post_event(internal, _event("Offer", actor={"iri": "https://forum.example/users/erin", "inbox": "https://forum.example/inbox", "shared_inbox": None})).json()["reason"] == "unsupported_type"
    forum = _known(internal, "forum.example")
    assert forum is not None and forum.source == "remote_activity"
    # An inbound activity ends the state ``unavailable`` (Section 7.1 item 4).
    _db(internal, lambda conn: _make_unavailable(conn, "remote.example"))
    _post_event(internal, _event("Undo", object_type="Follow"))
    server = _known(internal, "remote.example")
    assert server is not None and (known_servers.availability(server), server.delivery_restarted_by, server.last_contact_at, server.source) == ("available", "inbound", float(NOW + 600), "remote_activity")


def test_a_blocked_inbound_activity_makes_a_refused_contact_and_an_actor_of_this_server_makes_no_row(internal):
    assert _post_event(internal, _event(actor={"iri": "https://sub.blocked.example/users/eve", "inbox": "https://sub.blocked.example/inbox", "shared_inbox": None})).json()["reason"] == "blocked_domain"
    blocked = _known(internal, "sub.blocked.example")
    assert blocked is not None and (blocked.source, blocked.rejected_count, blocked.last_rejected_reason, blocked.last_contact_at) == ("remote_rejected", 1, "blocked_domain", None)
    # RD30: an actor of this server uses the same path, but this server is not a known server of itself.
    local = {"iri": f"https://claire.example.com/ap/actors/{216412345678901234}", "inbox": f"https://claire.example.com/ap/actors/{216412345678901234}/inbox", "shared_inbox": "https://claire.example.com/ap/inbox"}
    _post_event(internal, _event(actor=local))
    assert _known(internal, "claire.example.com") is None


def test_a_timeline_event_makes_a_contact_and_a_follow_of_an_account_makes_a_local_follow(internal):
    internal.assert_fixture("timeline_event_create")
    server = _known(internal, "remote.example")
    assert server is not None and (server.source, server.last_contact_at) == ("remote_activity", float(NOW))
    _db(internal, lambda conn: known_servers.remove_server(conn, "remote.example"))
    internal.assert_fixture("client_tasks")
    internal.assert_fixture("client_task_ack")
    followed = _known(internal, "remote.example")
    assert followed is not None and (followed.source, followed.verified_at, followed.last_contact_at) == ("local_follow", float(NOW), None)


def test_a_flag_of_a_domain_that_rejects_reports_is_rejected(internal):
    flag = fixture("inbox_event_reports_rejected")["request"]["body"]
    sub = {"iri": "https://sub.noreports.example/users/m", "inbox": "https://sub.noreports.example/inbox", "shared_inbox": None}
    assert _post_event(internal, {**flag, "actor": sub}).json() == {"decision": "rejected", "reply": None, "reason": "reports_rejected"}
    # Another type of the same domain stays ignored; a Flag of another domain is accepted into the report queue.
    assert _post_event(internal, {**flag, "type": "Offer"}).json()["reason"] == "unsupported_type"
    assert _post_event(internal, {**flag, "actor": {"iri": BOB_IRI, "inbox": f"{BOB_IRI}/inbox", "shared_inbox": None}}).json() == {"decision": "accepted", "reply": None, "reason": None}
    # A rule with ``suspend`` refuses the Flag as each other activity.
    _db(internal, lambda conn: federation_store.set_moderation_rule(conn, "noreports.example", severity="suspend", reject_media=False, reject_reports=True, obfuscate=False, note="", public_comment="", by=1, now=float(NOW)))
    assert _post_event(internal, flag).json()["reason"] == "blocked_domain"


# --- The severity ``limit`` in the inbound paths (design Section 8.3 row 3) ---


def _limit(internal: _Internal, domain: str) -> None:
    _db(internal, lambda conn: federation_store.set_moderation_rule(conn, domain, severity="limit", reject_media=False, reject_reports=False, obfuscate=False, note="", public_comment="", by=1, now=float(NOW)))


def _timeline_items(internal: _Internal) -> list[tuple]:
    client = _client_db(internal)
    try:
        return [tuple(r) for r in client.execute("SELECT account_id, object_iri FROM federation_timeline_items ORDER BY id")]
    finally:
        client.close()


def _notifications(internal: _Internal) -> int:
    client = _client_db(internal)
    try:
        return int(client.execute("SELECT COUNT(*) FROM notifications").fetchone()[0])
    finally:
        client.close()


def test_limit_hides_a_mention_and_a_boost_of_an_author_that_the_account_does_not_follow(internal):
    _limit(internal, "remote.example")
    _limit(internal, "forum.example")
    before = _notifications(internal)
    # A mention of bob (not followed): no timeline item and no notification. The reply is an opinion on the published document of alice; the effect of ``limit`` on opinions is in the view of the opinions (design Section 8.3 row 4).
    assert internal.call(fixture("timeline_event_mention")["request"]).status_code == 200
    # A boost by dan (followed) of a post of erin (not followed, on a limited domain): no item.
    boost = internal.call(fixture("timeline_event_announce")["request"]).json()
    assert (boost["decision"], boost["items"]) == ("ignored", 0)
    assert _timeline_items(internal) == []
    assert _notifications(internal) == before
    # A post of dan, whom the account follows, is an item as before.
    internal.assert_fixture("timeline_event_create")
    assert [row[1] for row in _timeline_items(internal)] == [fixture("timeline_event_create")["request"]["body"]["object"]["object_iri"]]


def test_a_mention_without_limit_is_an_item(internal):
    internal.assert_fixture("timeline_event_mention")
    assert len(_timeline_items(internal)) == 1


# --- No delivery to an unavailable server (design Section 7.3 item 3, decision A8) ---


def test_a_client_task_for_an_unavailable_server_is_rejected_with_server_unavailable(internal):
    _db(internal, lambda conn: _make_unavailable(conn, "remote.example"))
    assert internal.get("/client-tasks").json() == {"tasks": []}
    client = _client_db(internal)
    try:
        assert [tuple(r) for r in client.execute("SELECT id, status, error_code FROM federation_client_outbox WHERE id IN (1, 2) ORDER BY id")] == [(1, "rejected", "server_unavailable"), (2, "rejected", "server_unavailable")]
        assert client.execute("SELECT state FROM federation_following WHERE id=1").fetchone()[0] == "rejected"
    finally:
        client.close()


def test_a_follow_that_resolves_to_an_unavailable_server_is_rejected(internal):
    internal.assert_fixture("client_tasks")
    _db(internal, lambda conn: _make_unavailable(conn, "remote.example"))
    ack = internal.call(fixture("client_task_ack")["request"])
    assert ack.json() == {"id": 1, "status": "rejected"}
    client = _client_db(internal)
    try:
        assert tuple(client.execute("SELECT error_code FROM federation_client_outbox WHERE id=1").fetchone()) == ("server_unavailable",)
        assert client.execute("SELECT state FROM federation_following WHERE id=1").fetchone()[0] == "rejected"
    finally:
        client.close()
    # The acknowledgement of the sidecar can give the same code (contract 1.29).
    reject = internal.call({"method": "POST", "path": f"{INTERNAL_PREFIX}/client-tasks/2/ack", "body": {"result": "rejected", "error_code": "server_unavailable", "actor": None}})
    assert reject.json() == {"id": 2, "status": "rejected"}


# --- Outbox tasks, objects, and the outbox collection (design Sections 6.2 and 9.3, unit FP3-2) ---


def _task_rows(internal: _Internal) -> list[tuple]:
    conn = dbm.connect_existing(internal.settings.db_file, readonly=True)
    try:
        return [tuple(r) for r in conn.execute("SELECT id, status, lease_until, error_code, handed_off_at FROM federation_outbox ORDER BY id")]
    finally:
        conn.close()


def _ack(internal: _Internal, task_id: object, body: dict):
    return internal.call({"method": "POST", "path": f"{INTERNAL_PREFIX}/outbox-tasks/{task_id}/ack", "body": body})


def test_task_that_is_not_acknowledged_is_pending_again_after_its_lease(internal):
    first = internal.get("/outbox-tasks").json()["tasks"]
    assert [(t["id"], t["kind"], t["lease_until"]) for t in first] == [(1, "create", NOW + federation_routes.OUTBOX_LEASE_SECONDS), (2, "delete", NOW + federation_routes.OUTBOX_LEASE_SECONDS)]
    # The tasks have a lease: a second request gets nothing.
    assert internal.get("/outbox-tasks").json() == {"tasks": []}
    assert _ack(internal, 1, {"result": "handed_off", "error_code": None}).json() == {"id": 1, "status": "handed_off"}

    internal.now = NOW + federation_routes.OUTBOX_LEASE_SECONDS - 1
    assert internal.get("/outbox-tasks").json() == {"tasks": []}
    internal.now = NOW + federation_routes.OUTBOX_LEASE_SECONDS
    again = internal.get("/outbox-tasks").json()["tasks"]
    assert [(t["id"], t["lease_until"]) for t in again] == [(2, internal.now + federation_routes.OUTBOX_LEASE_SECONDS)]
    # The task of the account that is not an actor was never given.
    assert _task_rows(internal) == [(1, "handed_off", None, None, float(NOW)), (2, "pending", internal.now + federation_routes.OUTBOX_LEASE_SECONDS, None, None), (3, "pending", None, None, None)]


def test_acknowledgement_is_final_and_a_second_one_returns_the_first_result(internal):
    assert _ack(internal, 2, {"result": "rejected", "error_code": "object_gone"}).json() == {"id": 2, "status": "rejected"}
    assert _ack(internal, 2, {"result": "handed_off", "error_code": None}).json() == {"id": 2, "status": "rejected"}
    assert _task_rows(internal)[1] == (2, "rejected", None, "object_gone", None)
    assert [t["id"] for t in internal.get("/outbox-tasks").json()["tasks"]] == [1]


@pytest.mark.parametrize("body", [{}, {"result": "handed_off"}, {"result": "done", "error_code": None}, {"result": "rejected", "error_code": "Has Space"}, {"result": "rejected", "error_code": "x" * 65}, {"result": "handed_off", "error_code": None, "extra": 1}])
def test_acknowledgement_outside_the_model_is_refused(internal, body):
    before = _task_rows(internal)
    assert _ack(internal, 1, body).status_code == 400
    assert _task_rows(internal) == before


@pytest.mark.parametrize("task_id", ["0", "01", "abc", "-1", "9" * 19])
def test_acknowledgement_of_an_invalid_task_id_is_404(internal, task_id):
    assert _ack(internal, task_id, {"result": "handed_off", "error_code": None}).status_code == 404


@pytest.mark.parametrize("query", ["limit=0", "limit=51", "limit=abc", "limit=-1"])
def test_outbox_tasks_refuses_a_limit_that_is_not_valid(internal, query):
    response = internal.get(f"/outbox-tasks?{query}")
    assert (response.status_code, response.json()) == (400, {"error": "invalid_request"})
    assert internal.get("/outbox-tasks?limit=1").json()["tasks"][0]["id"] == 1


def test_outbox_tasks_include_create_and_delete_for_private_profile_actors(internal):
    """Decision GD8: ``create`` and ``delete`` outbox tasks are leased for every active actor regardless of ``profile_public``."""
    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        conn.execute("UPDATE accounts SET profile_public=0 WHERE id=?", (internal.alice,))
        conn.commit()
    finally:
        conn.close()
    tasks = internal.get("/outbox-tasks").json()["tasks"]
    assert [(t["id"], t["kind"], t["actor_public_id"]) for t in tasks] == [(1, "create", str(ALICE_PUBLIC_ID)), (2, "delete", str(ALICE_PUBLIC_ID))]


def test_task_of_an_account_waits_while_the_account_is_not_an_actor(internal):
    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        conn.execute("UPDATE accounts SET status='suspended' WHERE id=?", (internal.alice,))
        conn.commit()
    finally:
        conn.close()
    assert internal.get("/outbox-tasks").json()["tasks"] == []
    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        conn.execute("UPDATE accounts SET status='active' WHERE id=?", (internal.alice,))
        conn.commit()
    finally:
        conn.close()
    assert [t["id"] for t in internal.get("/outbox-tasks").json()["tasks"]] == [1, 2]


def test_account_with_a_private_profile_is_an_actor_with_discoverable_false(internal):
    """Decisions GD5, GD7, and GD8: a private profile sets ``discoverable`` to false, while public-KB published objects, outbox, reactions, and actor endpoints stay active."""
    public_id = "216412345678901234"
    by_name = internal.get("/actors/by-username/private_bob")
    assert by_name.status_code == 200
    assert by_name.json() == {**by_name.json(), "public_id": public_id, "username": "private_bob", "profile_url": "https://claire.example.com/@private_bob/", "discoverable": False}
    assert internal.get(f"/actors/{public_id}").json() == by_name.json()
    keys = internal.get(f"/actors/{public_id}/keys")
    assert keys.status_code == 200 and sorted(key["alg"] for key in keys.json()["keys"]) == ["ed25519", "portable_ed25519", "rsa2048"]
    assert internal.get(f"/actors/{public_id}/followers").json()["total"] == 0
    assert internal.get(f"/actors/{public_id}/following").status_code == 200
    # A remote actor can follow the account.
    bob_iri = f"https://claire.example.com/ap/actors/{public_id}"
    assert _post_event(internal, _event(recipient_public_id=public_id, object_iri=bob_iri)).json() == {"decision": "accepted", "reply": "accept", "reason": None}
    assert internal.get(f"/actors/{public_id}/followers").json()["total"] == 1
    # Seed a public personal KB object for ``private_bob``: under GD8 it is served and leased even while ``profile_public=0``.
    bob_obj_id = 816412345678901237
    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, created_at, updated_at, account_id, number) VALUES (33, 33, 'bob personal public', 1, 1, 1, 1, ?, 516412345678901236)", (internal.bob,))
        conn.execute("INSERT INTO documents (id, kb_id, title, detail, detail_format, hidden, fetched_at) VALUES ('doc-bob', 33, 'Of Bob', 'x', 'md', 0, 1)")
        conn.execute("INSERT INTO federation_objects (public_id, account_id, kb_id, document_id, published_by_account_id, published_at, updated_at) VALUES (?, ?, 33, 'doc-bob', ?, 1800000350.0, 1800000350.0)", (bob_obj_id, internal.bob, internal.bob))
        bob_task = federation_store.add_outbox_task(conn, account_id=internal.bob, kind="create", object_public_id=bob_obj_id, now=1800000351.0)
        conn.commit()
    finally:
        conn.close()

    assert internal.get(f"/objects/{bob_obj_id}").status_code == 200
    assert internal.get(f"/actors/{public_id}/outbox").json()["total"] == 1
    assert bob_task.id in [t["id"] for t in internal.get("/outbox-tasks").json()["tasks"]]
    like = _event("Like", object_iri=f"https://claire.example.com/ap/objects/{bob_obj_id}", recipient_public_id=None)
    assert _post_event(internal, like).json() == {"decision": "accepted", "reply": None, "reason": None}

    # Setting profile_public=1 flips ``discoverable`` to True and queues ``update_actor``.
    store = internal.store()
    try:
        store.update_profile_public(internal.bob, 1)
    finally:
        store.conn.close()
    assert internal.get(f"/actors/{public_id}").json()["discoverable"] is True
    tasks = internal.get("/outbox-tasks").json()["tasks"]
    assert ("update_actor", public_id) in [(t["kind"], t["actor_public_id"]) for t in tasks]


def test_object_content_is_sanitized_and_a_document_without_compiled_html_is_rendered(internal):
    first = internal.get(f"/objects/{OBJECT_ID}").json()
    assert "<script" not in first["content"] and "alert" not in first["content"]
    second = internal.get(f"/objects/{SECOND_OBJECT_ID}").json()
    assert (second["name"], second["url"]) == ("Second", None)
    # RD21: the object has the summary (here the title, because the document has no extraction) and the share link, never the body. The second document has no share, so it has no link.
    assert second["content"] == "<p>Second</p>" and "body" not in second["content"]
    assert set(second) == {"public_id", "actor_public_id", "type", "name", "summary", "content", "name_language", "content_language", "url", "published_at", "updated_at", "likes", "shares", "rendition_of", "template", "template_version", "body_hash", "source_key", "source_id_version", "plus_ones", "plus_one_servers", "plus_one_score", "portable_did", "portable_path", "translations"}


def test_object_name_is_the_title_of_the_rendition_body_and_summary_is_the_escaped_abstract(internal):
    """PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV5 and PV2 (contract 1.25): the first line is the ``= Title`` of the 대표 정리본 body, and ``summary`` is the abstract (cut at 500 characters) as escaped HTML paragraphs."""
    abstract = "Skill <demand> & supply " + "word " * 120
    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        conn.execute("UPDATE documents SET detail=? WHERE id='doc-second'", (":toc:\n= Rendition *Title* of Second\n\n== Part\n\nText.",))
        conn.execute("INSERT INTO extractions (kb_id, document_id, provider, model, prompt_version, raw_response, created_at) VALUES (?, 'doc-second', 'gemini', 'm', 'v1', ?, 1.0)", (ALICE_THEME_ID, json.dumps({"summary": abstract})))
        conn.commit()
    finally:
        conn.close()
    record = internal.get(f"/objects/{SECOND_OBJECT_ID}").json()
    assert record["name"] == "Rendition Title of Second"
    assert (record["name_language"], record["content_language"]) == (None, None)
    assert record["summary"].startswith("<p>Skill &lt;demand&gt; &amp; supply word") and record["summary"].endswith("word…</p>")
    assert len(record["summary"].removeprefix("<p>").removesuffix("</p>").replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")) <= 501
    # The content has the same abstract as its first paragraph.
    assert record["content"].startswith(record["summary"])
    # A document without a summary and without a body title keeps the document title and has no summary.
    first = internal.get(f"/objects/{OBJECT_ID}").json()
    assert (first["name"], first["summary"], first["name_language"], first["content_language"]) == ("Published Title", None, None, None)
    assert "tags" not in first


def test_object_record_languages_from_stored_lang_and_meta(internal):
    """Contract 1.27: fallback to ``documents.lang`` then ``meta['lang']`` when no rendition body heading exists, and ``content_language`` is ``ko`` whenever an extraction summary exists."""
    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        conn.execute("UPDATE documents SET lang='en' WHERE id='doc-published'")
        conn.commit()
    finally:
        conn.close()
    rec = internal.get(f"/objects/{OBJECT_ID}").json()
    assert (rec["name_language"], rec["content_language"]) == ("en", "en")

    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        conn.execute("UPDATE documents SET lang=NULL, meta=? WHERE id='doc-published'", (json.dumps({"lang": "ja-JP"}),))
        conn.commit()
    finally:
        conn.close()
    rec = internal.get(f"/objects/{OBJECT_ID}").json()
    assert (rec["name_language"], rec["content_language"]) == ("ja-JP", "ja-JP")

    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        conn.execute("UPDATE documents SET lang='not a valid tag', meta=NULL WHERE id='doc-published'")
        conn.commit()
    finally:
        conn.close()
    rec = internal.get(f"/objects/{OBJECT_ID}").json()
    assert (rec["name_language"], rec["content_language"]) == (None, None)

    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        conn.execute("UPDATE documents SET lang='en' WHERE id='doc-published'")
        conn.execute("INSERT INTO extractions (kb_id, document_id, provider, model, prompt_version, raw_response, created_at) VALUES (?, 'doc-published', 'gemini', 'm', 'v1', ?, 1.0)", (ALICE_THEME_ID, json.dumps({"summary": "한국어 초록."})))
        conn.commit()
    finally:
        conn.close()
    rec = internal.get(f"/objects/{OBJECT_ID}").json()
    assert (rec["name_language"], rec["content_language"]) == ("en", "ko")


def test_object_record_has_no_tags_and_enforces_sealed_shape(internal):
    """FD8 keeps published documents without hashtags even when themes and entities exist; sealed validation rejects unknown fields like ``tags`` and overlong language tags."""
    from claire.store import themes as themes_store

    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        conn.execute("UPDATE knowledge_bases SET label='Open Source', effective_knowledge_type='real' WHERE id=?", (ALICE_THEME_ID,))
        t1 = themes_store.create_theme(conn, label="Fediverse", knowledge_type="real", now=1.0)
        themes_store.add_theme_member(conn, theme_id=t1["id"], kb_id=ALICE_THEME_ID, source="created", now=1.0)
        conn.execute("INSERT INTO entities (id, kb_id, type, name, norm_name, sources, created_at, updated_at) VALUES ('ent-0', ?, 'concept', '지식 그래프', '지식 그래프', ?, 1.0, 1.0)", (ALICE_THEME_ID, json.dumps(["doc-published"])))
        conn.commit()
    finally:
        conn.close()
    rec = internal.get(f"/objects/{OBJECT_ID}").json()
    assert "tags" not in rec
    # Sealed validation rejects unexpected tags and enforces language max_length.
    valid_obj = fixture("object")["response"]
    with pytest.raises(ValueError):
        federation_routes.ObjectRecord.model_validate({**valid_obj, "tags": [{"name": "#T", "href": "https://claire.example.com/tags/t"}]})
    with pytest.raises(ValueError):
        federation_routes.ObjectRecord.model_validate({**valid_obj, "name_language": "x" * 65})


@pytest.mark.parametrize(
    ("abstract", "summary_html"),
    [
        # A blank line (also one with only spaces) separates paragraphs; a single line break stays as <br>; runs of spaces collapse.
        ("First  line of <one>\n  second\tline \n \nTwo & more.\n\n\n", "<p>First line of &lt;one&gt;<br>second line</p><p>Two &amp; more.</p>"),
        # The 500-character limit falls in the second paragraph: the cut is at the end of a word, and the third paragraph is not sent.
        ("a" * 300 + "\n\n" + "word " * 60 + "\n\nThird.", "<p>" + "a" * 300 + "</p><p>" + " ".join(["word"] * 40) + "…</p>"),
    ],
)
def test_object_summary_and_content_keep_the_paragraphs_of_the_abstract(internal, monkeypatch, abstract, summary_html):
    """Mastodon shows ``summary`` of an ``Article`` in place of ``content``, so the paragraphs of the abstract are ``<p>`` elements in ``summary`` and in ``content``. The test gives the summary text at the interface ``latest_extraction_summary``, because the summary cleaner of the extraction gives one paragraph now."""
    monkeypatch.setattr(dbm, "latest_extraction_summary", lambda conn, document_id, kb_id=None: abstract if document_id == "doc-second" else None)
    record = internal.get(f"/objects/{SECOND_OBJECT_ID}").json()
    assert record["summary"] == summary_html
    assert record["content"].startswith(summary_html)
    # The digest of the object content sees the paragraph breaks, so that a change of them sends an update.
    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        obj = federation_store.get_object(conn, SECOND_OBJECT_ID)
        assert obj is not None
        before = federation_store.object_content_digest(conn, obj, now=float(NOW))
        monkeypatch.setattr(dbm, "latest_extraction_summary", lambda conn, document_id, kb_id=None: " ".join(abstract.split()))
        assert federation_store.object_content_digest(conn, obj, now=float(NOW)) != before
    finally:
        conn.close()


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE knowledge_bases SET is_public=0 WHERE id=31",
        "UPDATE documents SET hidden=1 WHERE id='doc-published'",
        "DELETE FROM documents WHERE id='doc-published'",
        "UPDATE accounts SET status='suspended' WHERE username='alice'",
    ],
)
def test_object_that_is_not_public_now_is_404(internal, change):
    assert internal.get(f"/objects/{OBJECT_ID}").status_code == 200
    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        conn.execute(change)
        conn.commit()
    finally:
        conn.close()
    response = internal.get(f"/objects/{OBJECT_ID}")
    assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    # A deleted object stays 410.
    assert internal.get(f"/objects/{GONE_OBJECT_ID}").status_code == 410


def test_object_of_an_account_that_is_not_an_actor_is_404_and_an_invalid_id_is_404(internal):
    for raw in ("816412345678901236", "0", "01", "abc", "9" * 20):
        assert internal.get(f"/objects/{raw}").status_code == 404, raw


def test_retracted_object_is_410_with_the_time_of_removal(internal):
    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        federation_store.retract_object(conn, federation_store.get_object(conn, OBJECT_ID), now=float(NOW))
        conn.commit()
    finally:
        conn.close()
    response = internal.get(f"/objects/{OBJECT_ID}")
    assert (response.status_code, response.json()) == (410, {"error": "gone", "gone_at": float(NOW)})
    assert internal.get(f"/actors/{ALICE_PUBLIC_ID}/outbox").json()["total"] == 1


def test_outbox_collection_has_cursor_pages_of_public_objects_only(internal):
    page = internal.get(f"/actors/{ALICE_PUBLIC_ID}/outbox").json()
    assert (page["total"], [i["id"] for i in page["items"]], page["next_max_id"]) == (2, [str(SECOND_OBJECT_ID), str(OBJECT_ID)], None)
    rest = internal.get(f"/actors/{ALICE_PUBLIC_ID}/outbox?limit=1&max_id={SECOND_OBJECT_ID}").json()
    assert [i["id"] for i in rest["items"]] == [str(OBJECT_ID)]
    assert internal.get(f"/actors/{ALICE_PUBLIC_ID}/outbox?limit=0").status_code == 400

    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        conn.execute("UPDATE knowledge_bases SET is_public=0 WHERE id=?", (ALICE_THEME_ID,))
        conn.commit()
    finally:
        conn.close()
    assert internal.get(f"/actors/{ALICE_PUBLIC_ID}/outbox").json() == {"public_id": str(ALICE_PUBLIC_ID), "total": 0, "items": [], "next_max_id": None}


# --- End to end: publish on the public listener, handoff on the internal socket (units FP3-1 and FP3-2) ---


def test_e2e_publish_and_handoff_through_a_real_api_process(tmp_path):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    data_dir = tmp_path / "data"
    origin = f"http://127.0.0.1:{port}"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAIRE_", "CB_"))}
    env.update(
        CLAIRE_APP_ROOT=str(tmp_path),
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_PROVIDER="mock",
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CB_DATA_DIR=str(data_dir),
        CLAIRE_INJECT_HOST="127.0.0.1",
        CLAIRE_INJECT_PORT=str(port),
        CLAIRE_FQDN=f"127.0.0.1:{port}",
        CLAIRE_INJECT_TOKEN=secrets.token_urlsafe(32),
        PYTHONDONTWRITEBYTECODE="1",
    )
    migrate = subprocess.run([sys.executable, "-m", "claire_bible.cli", "migrate"], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert migrate.returncode == 0, migrate.stdout + migrate.stderr
    theme_number = 516412345678901234
    conn = dbm.connect_existing(data_dir / "claire.db")
    try:
        store = accounts_store.AccountStore(conn)
        store.complete_setup(1, username="admin_kim", display_name="Admin Kim")
        store.set_setting("mode", "network", updated_by=1)
        alice = _add_account(conn, ALICE_PUBLIC_ID, "alice")
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, created_at, updated_at, account_id, number) VALUES (31, 31, 'alice public', 1, 1, 1, 1, ?, ?)", (alice, theme_number))
        # The body has Markdown marks and a script; RD21 keeps both out of the object.
        conn.execute("INSERT INTO documents (id, kb_id, title, detail, detail_format, detail_html, hidden, fetched_at) VALUES ('doc-1', 31, 'First Post', ?, 'md', ?, 0, 1)", ("Hello **world**\n\n<script>alert(1)</script>", "<p>Hello <strong>world</strong></p><script>alert(1)</script>"))
        conn.commit()
        session = accounts_store.create_account_session(conn, account_id=alice, scope="owner", now=time.time())
        readonly = accounts_store.create_account_session(conn, account_id=alice, scope="readonly", now=time.time())
    finally:
        conn.close()
    key = load_service_key(service_key_path(data_dir))
    from claire.api.federation_internal import federation_socket_path

    sock_path = federation_socket_path(data_dir)
    proc = subprocess.Popen([sys.executable, "-m", "claire_bible.cli", "serve-api"], cwd=tmp_path, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        deadline = time.monotonic() + 60
        while True:
            if proc.poll() is not None:
                raise AssertionError(f"serve-api exited early: {proc.returncode}\n{proc.stdout.read()}")
            try:
                if httpx.get(f"{origin}/health", timeout=2).status_code == 200 and sock_path.exists():
                    break
            except httpx.HTTPError:
                pass
            assert time.monotonic() < deadline, "serve-api did not start in time"
            time.sleep(0.2)

        def public(path: str, body: dict, token: str = session) -> httpx.Response:
            return httpx.post(f"{origin}{path}", json=body, headers={"Cookie": f"claire_session={token}", "Origin": origin}, timeout=10)

        with httpx.Client(transport=httpx.HTTPTransport(uds=str(sock_path)), base_url="http://internal") as client:

            def internal(method: str, path: str, body: dict | None = None) -> httpx.Response:
                target = f"{INTERNAL_PREFIX}{path}"
                content = b"" if body is None else json.dumps(body).encode()
                ts = str(int(time.time()))
                return client.request(method, target, content=content, headers=signed_headers(key, method, target, content, audience=AUDIENCE_FEDERATION_API, now=float(ts)))

            assert internal("GET", "/outbox-tasks").json() == {"tasks": []}
            # A readonly credential cannot cause an outbound activity.
            assert public("/api/federation/publish", {"kb": str(theme_number), "document_id": "doc-1"}, readonly).status_code in (401, 403, 404)

            published = public("/api/federation/publish", {"kb": str(theme_number), "document_id": "doc-1"})
            assert published.status_code == 202, published.text
            object_id = published.json()["object"]["id"]

            # The sidecar side: take the task, read the object, acknowledge the handoff.
            tasks = internal("GET", "/outbox-tasks").json()["tasks"]
            assert [(t["kind"], t["actor_public_id"], t["object_public_id"]) for t in tasks] == [("create", str(ALICE_PUBLIC_ID), object_id)]
            record = internal("GET", f"/objects/{object_id}").json()
            assert (record["name"], record["actor_public_id"], record["type"]) == ("First Post", str(ALICE_PUBLIC_ID), "Article")
            # RD21: summary (the title, as the document has no extraction) and share link; no text of the body.
            assert record["url"].startswith(f"{origin}/silvercord/")
            assert record["content"].startswith("<p>First Post</p>") and f'href="{record["url"]}"' in record["content"] and "world" not in record["content"] and "<script" not in record["content"]
            # The public page of the object is a page that Claire serves.
            assert httpx.get(record["url"], timeout=10, follow_redirects=True).status_code == 200
            assert internal("GET", "/outbox-tasks").json() == {"tasks": []}
            assert internal("POST", f"/outbox-tasks/{tasks[0]['id']}/ack", {"result": "handed_off", "error_code": None}).json()["status"] == "handed_off"
            assert [i["id"] for i in internal("GET", f"/actors/{ALICE_PUBLIC_ID}/outbox").json()["items"]] == [object_id]

            # A second publish is an update of the same object. A withdraw (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV7) is an update too: the object stays, with a mask in place of its text and the same permalink.
            assert public("/api/federation/publish", {"kb": str(theme_number), "document_id": "doc-1"}).json()["task"]["kind"] == "update"
            withdrawn = public("/api/federation/withdraw", {"object_id": object_id})
            assert (withdrawn.status_code, withdrawn.json()["withdrawn"], withdrawn.json()["task"]["kind"]) == (202, True, "update")
            kinds = [(t["kind"], t["object_public_id"]) for t in internal("GET", "/outbox-tasks").json()["tasks"]]
            assert kinds == [("update", object_id), ("update", object_id)]
            masked = internal("GET", f"/objects/{object_id}")
            assert masked.status_code == 200
            assert (masked.json()["name"], masked.json()["summary"], masked.json()["url"], masked.json()["published_at"]) == ("Publication withdrawn", federation_routes.WITHDRAWN_MASK_HTML, record["url"], record["published_at"])
            assert masked.json()["content"].startswith(federation_routes.WITHDRAWN_MASK_HTML) and f'href="{record["url"]}"' in masked.json()["content"] and "First Post" not in masked.text
            assert internal("GET", f"/actors/{ALICE_PUBLIC_ID}/outbox").json()["total"] == 0
            # The permalink of the document stays, and a new publish gives the same object its content again.
            assert httpx.get(record["url"], timeout=10, follow_redirects=True).status_code == 200
            again = public("/api/federation/publish", {"kb": str(theme_number), "document_id": "doc-1"}).json()
            assert (again["object"]["id"], again["created"], again["task"]["kind"]) == (object_id, False, "update")
            assert internal("GET", f"/objects/{object_id}").json()["name"] == "First Post"
            assert [i["id"] for i in internal("GET", f"/actors/{ALICE_PUBLIC_ID}/outbox").json()["items"]] == [object_id]

        # The public listener has no outbox path.
        assert httpx.get(f"{origin}{INTERNAL_PREFIX}/outbox-tasks", timeout=5).status_code == 404
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


# --- End to end: a real api process on the internal socket (unit FP2-2) ---


def test_e2e_follow_events_through_the_internal_socket(tmp_path):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    data_dir = tmp_path / "data"
    origin = f"http://127.0.0.1:{port}"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAIRE_", "CB_"))}
    env.update(
        CLAIRE_APP_ROOT=str(tmp_path),
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_PROVIDER="mock",
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CB_DATA_DIR=str(data_dir),
        CLAIRE_INJECT_HOST="127.0.0.1",
        CLAIRE_INJECT_PORT=str(port),
        CLAIRE_FQDN=f"127.0.0.1:{port}",
        CLAIRE_INJECT_TOKEN=secrets.token_urlsafe(32),
        PYTHONDONTWRITEBYTECODE="1",
    )
    migrate = subprocess.run([sys.executable, "-m", "claire_bible.cli", "migrate"], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert migrate.returncode == 0, migrate.stdout + migrate.stderr
    conn = dbm.connect_existing(data_dir / "claire.db")
    try:
        store = accounts_store.AccountStore(conn)
        store.complete_setup(1, username="admin_kim", display_name="Admin Kim")
        store.set_setting("mode", "network", updated_by=1)
        _add_account(conn, ALICE_PUBLIC_ID, "alice")
    finally:
        conn.close()
    key = load_service_key(service_key_path(data_dir))
    from claire.api.federation_internal import federation_socket_path

    sock_path = federation_socket_path(data_dir)
    # The development origin uses http. Thus a remote address with http is permitted here.
    remote = "http://127.0.0.1:9"
    alice_iri = f"{origin}/ap/actors/{ALICE_PUBLIC_ID}"

    proc = subprocess.Popen([sys.executable, "-m", "claire_bible.cli", "serve-api"], cwd=tmp_path, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        deadline = time.monotonic() + 60
        while True:
            if proc.poll() is not None:
                raise AssertionError(f"serve-api exited early: {proc.returncode}\n{proc.stdout.read()}")
            try:
                if httpx.get(f"{origin}/health", timeout=2).status_code == 200 and sock_path.exists():
                    break
            except httpx.HTTPError:
                pass
            assert time.monotonic() < deadline, "serve-api did not start in time"
            time.sleep(0.2)

        with httpx.Client(transport=httpx.HTTPTransport(uds=str(sock_path)), base_url="http://internal") as client:

            def call(method: str, path: str, body: dict | None = None) -> httpx.Response:
                target = f"{INTERNAL_PREFIX}{path}"
                content = b"" if body is None else json.dumps(body).encode()
                ts = str(int(time.time()))
                return client.request(method, target, content=content, headers=signed_headers(key, method, target, content, audience=AUDIENCE_FEDERATION_API, now=float(ts)))

            def event(type_: str, user: str, **changes) -> dict:
                actor = f"{remote}/users/{user}"
                return {"event_id": f"{remote}/activities/{secrets.token_hex(4)}", "type": type_, "object_type": None, "recipient_public_id": str(ALICE_PUBLIC_ID), "actor": {"iri": actor, "inbox": f"{actor}/inbox", "shared_inbox": None}, "object_iri": alice_iri, "target_iri": None, "object_iris": [], "report_content": None, "verified_by": "http-signature", **changes}

            assert call("POST", "/inbox-events", event("Follow", "bob")).json() == {"decision": "accepted", "reply": "accept", "reason": None}
            assert call("POST", "/inbox-events", event("Follow", "bob")).json()["reply"] == "accept"
            assert call("POST", "/inbox-events", event("Follow", "dan")).json()["reply"] == "accept"
            page = call("GET", f"/actors/{ALICE_PUBLIC_ID}/followers?limit=1").json()
            assert (page["total"], [i["actor_iri"] for i in page["items"]]) == (2, [f"{remote}/users/dan"])
            rest = call("GET", f"/actors/{ALICE_PUBLIC_ID}/followers?limit=1&max_id={page['next_max_id']}").json()
            assert [i["inbox_iri"] for i in rest["items"]] == [f"{remote}/users/bob/inbox"]

            assert call("POST", "/inbox-events", event("Like", "bob")).json()["decision"] == "ignored"
            # An address on the origin of this server is not a remote actor.
            assert call("POST", "/inbox-events", event("Follow", "x", actor={"iri": f"{origin}/users/x", "inbox": f"{origin}/users/x/inbox", "shared_inbox": None})).json()["reason"] == "invalid_actor"

            # A block from a different connection (the admin API of a later unit) has an effect on the next event.
            before = call("GET", "/config").json()["server_rules_etag"]
            conn = dbm.connect_existing(data_dir / "claire.db")
            try:
                federation_store.set_moderation_rule(conn, "127.0.0.1", severity="suspend", reject_media=False, reject_reports=False, obfuscate=False, note="", public_comment="", by=1, now=time.time())
                conn.commit()
            finally:
                conn.close()
            rules = call("GET", "/server-rules").json()
            assert rules["suspended"] == ["127.0.0.1"] and call("GET", "/config").json()["server_rules_etag"] != before
            assert call("POST", "/inbox-events", event("Follow", "eve")).json() == {"decision": "rejected", "reply": None, "reason": "blocked_domain"}

            conn = dbm.connect_existing(data_dir / "claire.db")
            try:
                federation_store.remove_moderation_rule(conn, "127.0.0.1")
                conn.commit()
            finally:
                conn.close()
            assert call("POST", "/inbox-events", event("Undo", "bob", object_type="Follow")).json()["decision"] == "accepted"
            assert call("GET", f"/actors/{ALICE_PUBLIC_ID}/followers").json()["total"] == 1

        # The public listener has no inbox-events path.
        assert httpx.post(f"{origin}{INTERNAL_PREFIX}/inbox-events", json=event("Follow", "mallory"), timeout=5).status_code == 404
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


# --- Mode change (design Section 8.1) and wiring ---


def test_route_table_is_wired_into_the_application(tmp_path):
    settings = _Settings(db_file=tmp_path / "claire.db", data_dir=tmp_path, environment="development", public_url="http://127.0.0.1:8765", fqdn="127.0.0.1:8765", trusted_proxies="")
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()
    ensure_service_key(service_key_path(tmp_path))
    key = load_service_key(service_key_path(tmp_path))
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    path = f"{INTERNAL_PREFIX}/config"
    ts = str(int(time.time()))
    headers = signed_headers(key, "GET", path, b"", audience=AUDIENCE_FEDERATION_API, now=float(ts))

    async def call(server_value):
        messages = []
        scope = {"type": "http", "method": "GET", "path": path, "raw_path": path.encode(), "query_string": b"", "headers": [(k.encode(), v.encode()) for k, v in {**headers, "host": "127.0.0.1:8765"}.items()], "server": server_value, "client": None, "scheme": "http", "http_version": "1.1"}

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            messages.append(message)

        await app(scope, receive, send)
        return messages[0]["status"], b"".join(m.get("body", b"") for m in messages[1:])

    import asyncio

    from claire.api.federation_internal import federation_socket_path

    status, body = asyncio.run(call((str(federation_socket_path(tmp_path)), None)))
    assert status == 200
    assert json.loads(body)["mode"] == "single" and "federation" not in json.loads(body)
    status, _body = asyncio.run(call(("127.0.0.1", 8765)))
    assert status == 404


@pytest.mark.parametrize(
    ("environment", "allow_private_networks", "expected"),
    [("development", True, True), ("development", False, False), ("production", True, False), ("", True, False)],
)
def test_private_address_switch_is_for_development_only(environment, allow_private_networks, expected):
    """Contract 1.8: the sidecar reads documents at private addresses only in the development environment with CLAIRE_ALLOW_PRIVATE_NETWORKS on."""
    settings = SimpleNamespace(environment=environment, allow_private_networks=allow_private_networks)
    assert federation_routes.allow_private_addresses(settings) is expected


def test_contract_131_add_remove_inbox_events_and_reply_forwards(internal):
    """Contract 1.31 (FNU2a): Add/Remove target_iri validation and forward_actor_public_ids for reply Creates."""
    featured = f"{BOB_IRI}/collections/featured"
    note = "https://remote.example/notes/901"
    for kind in ("Add", "Remove"):
        assert _post_event(internal, _event(kind, object_iri=note, target_iri=featured)).json() == {"decision": "accepted", "reply": None, "reason": None}
        assert _post_event(internal, _event(kind, object_iri=None, target_iri=featured)).json() == {"decision": "ignored", "reply": None, "reason": "no_object"}
        assert _post_event(internal, _event(kind, object_iri=note, target_iri=None)).json() == {"decision": "ignored", "reply": None, "reason": "unsupported_type"}
        assert _post_event(internal, _event(kind, object_iri=note, target_iri="https://other.example/collections/featured")).json() == {"decision": "ignored", "reply": None, "reason": "unsupported_type"}
        assert _post_event(internal, _event(kind, object_iri="https://blocked.example/notes/1", target_iri=featured)).json() == {"decision": "rejected", "reply": None, "reason": "blocked_domain"}

    # Limit domain hides reply forwarding for unfollowed authors; self-reply (RD30) and recipient mismatch do not forward.
    mention_req = fixture("timeline_event_mention")["request"]
    _limit(internal, "remote.example")
    limited = internal.call(mention_req).json()
    assert limited["forward_actor_public_ids"] == []
    _db(internal, lambda conn: federation_store.remove_moderation_rule(conn, "remote.example"))

    mismatch = json.loads(json.dumps(mention_req))
    mismatch["body"]["event_id"] = "https://remote.example/activities/261"
    mismatch["body"]["recipient_public_id"] = "216412345678901234"
    assert internal.call(mismatch).json()["forward_actor_public_ids"] == []


def test_client_db_v15_persists_and_copies_quote_authorized(tmp_path: Path, monkeypatch) -> None:
    """Contract 1.31 (client.db v15): quote_authorized migrates cleanly, stores on timeline items, and copies on fill copy."""
    from claire.store import client_db
    from claire.store import federation_client as client_store
    from claire.store import federation_fills as fills_store

    path = tmp_path / "client.db"
    with monkeypatch.context() as m:
        m.setattr(client_db, "CLIENT_SCHEMA_VERSION", 14)
        m.setattr(client_db, "_migrate_v15", lambda conn: None)
        m.setattr(client_db, "_migrate_v16", lambda conn: None)
        m.setattr(client_db, "_migrate_v17", lambda conn: None)
        conn = client_db.connect_client_db(path)
        conn.execute("INSERT INTO federation_timeline_items (account_id, object_iri, object_type, author_iri, author_json, content_html, received_at) VALUES (1, 'https://remote.example/n/1', 'Note', 'https://remote.example/users/dan', '{}', '<p>old</p>', 1.0)")
        conn.commit()
        conn.close()

    for _ in range(2):
        conn = client_db.connect_client_db(path)
        try:
            assert client_db.stored_client_version(conn) == client_db.CLIENT_SCHEMA_VERSION >= 15
            assert "quote_authorized" in {r[1] for r in conn.execute("PRAGMA table_info(federation_timeline_items)")}
        finally:
            conn.close()

    conn = client_db.connect_client_db(path)
    try:
        old_item = client_store.get_timeline_item(conn, 1, 1)
        assert old_item is not None and old_item.quote_authorized is None
        post = {"object_iri": "https://remote.example/users/dan/statuses/55", "url": None, "type": "Note", "author": {"iri": "https://remote.example/users/dan", "name": "Dan", "handle": "@dan@remote.example"}, "name": None, "summary": None, "sensitive": False, "content_html": "<p>Quoted</p>", "language": "en", "attachments": [], "context": None, "in_reply_to": None, "quote": "https://other.example/n/1", "quote_authorized": True, "published_at": float(NOW), "updated_at": None}
        assert client_store.upsert_timeline_item(conn, account_id=1, item=post, announced_by=None, in_timeline=True, now=float(NOW)) is True
        stored = [i for i in client_store.list_timeline(conn, 1, limit=10) if i.object_iri == post["object_iri"]][0]
        assert stored.quote_authorized is True
        assert client_store.update_timeline_items(conn, item={**post, "quote_authorized": False}, now=float(NOW + 1)) == 1
        updated = client_store.get_timeline_item(conn, 1, stored.id)
        assert updated is not None and updated.quote_authorized is False
        fill = fills_store.request_fill(conn, 1, "https://remote.example/users/dan", now=float(NOW))
        assert fill is not None
        conn.execute("UPDATE federation_timeline_items SET filled=1 WHERE id=?", (stored.id,))
        fills_store.finish(conn, fill.id, now=float(NOW + 5))
        copied = fills_store.request_fill(conn, 2, "https://remote.example/users/dan", now=float(NOW + 10))
        assert copied is not None and copied.status == "copied"
        copied_item = [i for i in client_store.list_author_items(conn, 2, "https://remote.example/users/dan", limit=10)][0]
        assert copied_item.quote_authorized is False
    finally:
        conn.close()


def test_contract_141_authorize_and_kb_fixtures(internal) -> None:
    """Contract 1.41: authorize-object, kb-inbox-events (Decision 2B), and timeline KB relay agree with fixtures."""
    from claire.store import client_db, kb_collab

    kb_num = 616412345678901234
    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, knowledge_type, created_at, updated_at, account_id, number) VALUES (60, 60, 'Shared KB', 0, 1, 'real', 1, 1, NULL, ?)", (kb_num,))
        kb_collab.add_membership(conn, kb_id=60, account_id=internal.alice, role="member", state="active", now=1.0)
        conn.execute("INSERT INTO kf_grants (grant_iri, kb_number, actor_iri, domain, published_at, end_time) VALUES ('https://claire.example.com/kf/grants/1', ?, 'https://remote.example/users/carol', 'remote.example', 1.0, 2_000_000_000.0)", (kb_num,))
        conn.execute("INSERT INTO kf_grants (grant_iri, kb_number, actor_iri, domain, published_at, end_time) VALUES ('https://claire.example.com/kf/grants/2', ?, 'https://remote.example/users/dan', 'remote.example', 1.0, 2_000_000_000.0)", (kb_num,))
        conn.execute("INSERT INTO kf_received_grants (grant_iri, kb_iri, domain, account_id, published_at, end_time, received_at) VALUES ('https://remote.example/kf/grants/9', 'https://remote.example/ap/kb/1', 'remote.example', ?, 1.0, 2_000_000_000.0, 1.0)", (internal.alice,))
        conn.commit()
    finally:
        conn.close()

    for name in CONTRACT_141_FIXTURES:
        internal.assert_fixture(name)

    client = client_db.connect_client_existing(client_db.client_db_path(internal.settings.db_file), readonly=True)
    try:
        kb_items = client.execute("SELECT object_iri, visibility, target_kb_iri FROM federation_timeline_items WHERE account_id=? AND visibility='kb' ORDER BY id", (internal.alice,)).fetchall()
        assert [(str(r[0]), str(r[1]), str(r[2])) for r in kb_items] == [
            ("https://remote.example/notes/kb-1", "kb", f"https://claire.example.com/ap/kb/{kb_num}"),
            ("https://other.example/notes/kb-9", "kb", "https://remote.example/ap/kb/1"),
        ]
    finally:
        client.close()


def test_contract_142_unlisted_gateways_pinned_featured_and_hashlink(internal) -> None:
    """Contract 1.42: unlisted visibility, gateways persistence/fallback, pinned featured notes, and hashlink unlisted."""
    import hashlib
    import io
    from PIL import Image
    from claire.federation import portable
    from claire.store import client_db, federation_actors as actors_store, federation_media as media_records, federation_notes as notes_store
    from claire.store.media import get_media_store
    import asyncio

    raw_png = io.BytesIO()
    Image.new("RGB", (16, 16), (5, 10, 20)).save(raw_png, format="PNG")
    png_bytes = raw_png.getvalue()
    png_digest = portable.sha256_multibase(png_bytes)
    hl_url = portable.hashlink_gateway_url("https://gw1.example", png_digest)

    # Persist actor.gateways and hl: fallback gateways from /timeline-events and /inbox-events.
    tl_res = internal.call({
        "method": "POST",
        "path": f"{INTERNAL_PREFIX}/timeline-events",
        "body": {
            "event_id": "https://remote.example/activities/unlisted-hl-1",
            "type": "Create",
            "recipient_public_id": None,
            "actor": {
                "iri": BOB_IRI,
                "inbox": "https://remote.example/users/bob/inbox",
                "shared_inbox": None,
                "profile": {
                    "handle": "@bob@remote.example",
                    "name": "Bob",
                    "actor_type": "Person",
                    "url": "https://remote.example/@bob",
                    "icon": hl_url,
                    "image": None,
                    "locked": False,
                    "indexable": True,
                    "gateways": ["https://gw1.example", "https://gw2.example"],
                },
            },
            "announced_by": None,
            "object_iri": "https://remote.example/notes/unlisted-1",
            "public": True,
            "object": {
                "object_iri": "https://remote.example/notes/unlisted-1",
                "url": "https://remote.example/@bob/unlisted-1",
                "type": "Note",
                "author": {
                    "iri": BOB_IRI,
                    "name": "Bob",
                    "handle": "@bob@remote.example",
                    "icon": hl_url,
                    "gateways": ["https://gw1.example", "https://gw2.example"],
                },
                "name": None,
                "summary": None,
                "sensitive": False,
                "content_html": "<p>Hello unlisted @alice@claire.example.com</p>",
                "language": "en",
                "published_at": NOW,
                "updated_at": None,
                "attachments": [{"url": hl_url, "kind": "image", "media_type": "image/png", "name": "img", "width": 16, "height": 16, "blurhash": None, "poster_url": None, "duration": None}],
                "context": None,
                "in_reply_to": None,
                "quote": None,
                "quote_authorized": None,
                "poll": None,
                "visibility": "unlisted",
                "target_kb_iri": None,
                "direct_recipients": [],
                "translations": [],
            },
            "parents": [],
            "actor_type": "Person",
            "mentioned": [ALICE_IRI],
            "in_reply_to": None,
            "relayed_by_kb_iri": None,
            "verified_by": "http-signature",
        },
    })
    assert tl_res.status_code == 200 and tl_res.json()["decision"] == "accepted"

    client = client_db.connect_client_existing(client_db.client_db_path(internal.settings.db_file), readonly=True)
    try:
        actor = actors_store.get_remote_actor(client, BOB_IRI)
        assert actor is not None and actor.gateways == ("https://gw1.example", "https://gw2.example")
        media = media_records.get_entry(client, media_records.url_hash(hl_url))
        assert media is not None and media.fallback_gateways == ("https://gw1.example", "https://gw2.example")
    finally:
        client.close()

    # Pinned unlisted & public notes prepend before published objects in actor_featured; featured_tags excludes unlisted; /hashlink serves unlisted media.
    asyncio.run(get_media_store(internal.settings).put("uploads/test/unlisted.png", png_bytes, content_type="image/png"))
    conn = dbm.connect_existing(internal.settings.db_file)
    client = client_db.connect_client_existing(client_db.client_db_path(internal.settings.db_file))
    try:
        salt = accounts_store.AccountStore(conn).id_salt()
        taken = lambda n: False
        pub_n = notes_store.add_note(client, account_id=internal.alice, salt=salt, taken=taken, in_reply_to_iri=None, audience_iri=None, content_text="Pub #pubtag", content_html="<p>Pub</p>", mentions=[], summary=None, sensitive=False, language="en", tags=["pubtag"], now=float(NOW), visibility="public")
        unlisted_n = notes_store.add_note(client, account_id=internal.alice, salt=salt, taken=taken, in_reply_to_iri=None, audience_iri=None, content_text="Unl #secrettag", content_html="<p>Unl</p>", mentions=[], summary=None, sensitive=False, language="en", tags=["secrettag"], now=float(NOW + 1), visibility="unlisted")
        notes_store.set_note_pinned(client, internal.alice, pub_n.public_id, True, now=float(NOW + 2))
        notes_store.set_note_pinned(client, internal.alice, unlisted_n.public_id, True, now=float(NOW + 3))
        client.execute(
            "INSERT INTO federation_media_uploads (public_id, account_id, note_public_id, kind, media_type, store_key, digest_multibase, byte_size, status, created_at, updated_at) VALUES ('medunlisted1', ?, ?, 'image', 'image/png', 'uploads/test/unlisted.png', ?, ?, 'ready', ?, ?)",
            (internal.alice, unlisted_n.public_id, png_digest, len(png_bytes), float(NOW), float(NOW)),
        )
        client.commit()
    finally:
        client.close()
        conn.close()

    featured = internal.get(f"/actors/{ALICE_PUBLIC_ID}/featured").json()
    assert featured["items"][:2] == [{"kind": "note", "id": str(unlisted_n.public_id)}, {"kind": "note", "id": str(pub_n.public_id)}]
    assert featured["items"][2]["kind"] == "object"
    ftags = [t["name"] for t in internal.get(f"/actors/{ALICE_PUBLIC_ID}/featured-tags").json()["items"]]
    assert "pubtag" in ftags and "secrettag" not in ftags
    assert internal.get(f"/hashlink/{png_digest}").status_code == 200
    assert internal.call({"method": "POST", "path": f"{INTERNAL_PREFIX}/authorize-object", "body": {"object_public_id": str(unlisted_n.public_id), "signer_actor_iri": None}}).json() == {"allowed": True, "public": True}
