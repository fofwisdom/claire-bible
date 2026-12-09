"""Tests for Wave 2 (FNU2b) federation moderation: Flag reports and per-account actor blocks."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from starlette.testclient import TestClient

from claire.api import federation_routes, server
from claire.api.accounts_routes import federation_lookup
from claire.api.federation_internal import INTERNAL_PREFIX, SIGNATURE_HEADER, TIMESTAMP_HEADER, create_internal_federation_app, ensure_service_key, load_service_key, service_key_path, sign_request
from claire.federation import known_servers, server_purge
from claire.store import accounts as accounts_store
from claire.store import auth_db, client_db
from claire.store import db as dbm
from claire.store import federation as federation_store
from claire.store import federation_blocks as blocks_store
from claire.store import federation_client as client_store
from claire.store import federation_notes as notes_store
from claire.store import federation_reports as reports_store
from tests.test_federation_console import ALPHA_PUBLIC_ID, PUBLIC_URL, STALE, _Client, _db, _isolate, _prepare, _session  # noqa: F401

ADMIN_REPORTS = "/api/admin/federation/reports"
ACCOUNT_BLOCKS = "/api/account/federation/blocks"
OUTBOUND_REPORTS = "/api/federation/reports"
LOOKUP_PATH = "/api/federation/lookup"
ADMIN_ID = 1
NOW = 1800001000.0
CAROL_IRI = "https://remote.example/users/carol"
BOB_IRI = "https://remote.example/users/bob"
NOREPORT_IRI = "https://noreports.example/users/mod"
BLOCKED_DOMAIN_IRI = "https://blocked.example/users/eve"
ALPHA_IRI = f"{PUBLIC_URL}/ap/actors/{ALPHA_PUBLIC_ID}"


class _Sidecar:
    """Signed caller for the internal federation API."""

    def __init__(self, settings: Any) -> None:
        ensure_service_key(service_key_path(settings.data_dir))
        self.key = load_service_key(service_key_path(settings.data_dir))
        self.client = TestClient(create_internal_federation_app(settings, routes=federation_routes.federation_internal_routes(settings)))

    def call(self, method: str, path: str, body: dict[str, Any] | None = None):
        target = f"{INTERNAL_PREFIX}{path}"
        content = b"" if body is None else json.dumps(body).encode()
        ts = str(int(time.time()))
        return self.client.request(method, target, content=content, headers={TIMESTAMP_HEADER: ts, SIGNATURE_HEADER: sign_request(self.key, method, target, ts, content)})


def _client_conn(settings: Any, *, readonly: bool = False):
    return client_db.connect_client_existing(client_db.client_db_path(settings.db_file), readonly=readonly)


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    settings, alpha, beta = _prepare(tmp_path)
    _db(settings, lambda conn: conn.execute("UPDATE accounts SET profile_public=1 WHERE id IN (?, ?)", (alpha, ADMIN_ID)))
    monkeypatch.setenv("CLAIRE_FEDIFY_URL", "http://sidecar.local")
    app = server.create_app(cast(Any, settings), SimpleNamespace(provider=SimpleNamespace(name="stub")))
    with TestClient(app, base_url=PUBLIC_URL) as tc:
        yield SimpleNamespace(client=_Client(tc), sidecar=_Sidecar(settings), settings=settings, alpha=alpha, beta=beta, admin_session=_session(settings, ADMIN_ID), alpha_session=_session(settings, alpha))


def test_schema_v77_and_v16_migrations_are_idempotent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Upgrading claire.db v76 -> v77 and client.db v15 -> v16 preserves rows and purges cleanly."""
    main_path = tmp_path / "claire.db"
    client_path = tmp_path / "client.db"

    with monkeypatch.context() as m:
        m.setattr(dbm, "SCHEMA_VERSION", 76)
        m.setattr(dbm, "_migrate_v77_federation_reports", lambda conn: None)
        conn = dbm.connect(main_path)
        dbm.init_db(conn)
        conn.close()

    for _ in range(2):
        conn = dbm.connect(main_path)
        try:
            dbm.init_db(conn)
            assert dbm.require_current_schema(conn) == dbm.SCHEMA_VERSION >= 77
            assert {"id", "reporter_actor_iri", "reporter_host", "target_actor_iri", "object_iris_json", "status"} <= dbm._column_names(conn, "federation_reports")
        finally:
            conn.close()

    with monkeypatch.context() as m:
        m.setattr(client_db, "CLIENT_SCHEMA_VERSION", 15)
        m.setattr(client_db, "_migrate_v16", lambda conn: None)
        client = client_db.connect_client_db(client_path)
        client.execute("INSERT INTO federation_client_outbox (account_id, kind, target_iri, ref_id, status, created_at) VALUES (2, 'follow', NULL, 1, 'pending', 100.0)")
        client.commit()
        client.close()

    for _ in range(2):
        client = client_db.connect_client_db(client_path)
        try:
            assert client_db.stored_client_version(client) == client_db.CLIENT_SCHEMA_VERSION >= 16
            cols = {str(r[1]) for r in client.execute("PRAGMA table_info(federation_client_outbox)")}
            assert "payload_json" in cols
            assert client.execute("SELECT kind FROM federation_client_outbox WHERE account_id=2").fetchone()[0] == "follow"
        finally:
            client.close()

    client = client_db.connect_client_db(client_path)
    try:
        client.execute("INSERT INTO federation_client_outbox (account_id, kind, target_iri, ref_id, status, created_at, payload_json) VALUES (2, 'flag', ?, NULL, 'pending', 101.0, '{}')", (CAROL_IRI,))
        block, created = blocks_store.add_block(client, account_id=2, target=CAROL_IRI, now=102.0)
        assert created and block.actor_iri == CAROL_IRI
        client.commit()
        client_db.purge_account(client, 2)
        client.commit()
        assert blocks_store.count_blocks(client, 2) == 0
    finally:
        client.close()


def test_server_purge_cleans_reports_and_account_blocks(tmp_path: Path) -> None:
    """Server purge removes moderation reports and per-account blocks matching the purged domain."""
    settings, alpha, _beta = _prepare(tmp_path)
    conn = dbm.connect_existing(settings.db_file)
    client = client_db.connect_client_db(client_db.client_db_path(settings.db_file))
    try:
        known_servers.note_contact(conn, "remote.example", source="remote_activity", now=NOW, inbound=True)
        known_servers.note_contact(conn, "other.example", source="remote_activity", now=NOW, inbound=True)
        r_remote = reports_store.create_report(conn, reporter_actor_iri=BOB_IRI, reporter_host="remote.example", target_actor_iri=ALPHA_IRI, object_iris=[f"{ALPHA_IRI}/obj"], content="spam", now=NOW)
        r_other = reports_store.create_report(conn, reporter_actor_iri="https://other.example/users/zoe", reporter_host="other.example", target_actor_iri=ALPHA_IRI, object_iris=[f"{ALPHA_IRI}/obj"], content="other", now=NOW)
        b_remote, _ = blocks_store.add_block(client, account_id=alpha, target=CAROL_IRI, now=NOW)
        b_other, _ = blocks_store.add_block(client, account_id=alpha, target="@zoe@other.example", now=NOW)
        client.commit()
        conn.commit()
        server_purge.purge_server(conn, client, "remote.example", now=NOW + 1.0)
        client.commit()
        conn.commit()
        assert reports_store.get_report(conn, r_remote.id) is None
        assert reports_store.get_report(conn, r_other.id) is not None
        assert blocks_store.get_block(client, alpha, b_remote.id) is None
        assert blocks_store.get_block(client, alpha, b_other.id) is not None
    finally:
        client.close()
        conn.close()


def test_e2e_inbound_flag_and_admin_report_queue(env) -> None:
    """Inbound Flag respects reject_reports, populates the admin report queue, and logs resolve/dismiss."""
    c, sc, s = env.client, env.sidecar, env.settings
    _db(
        s,
        lambda conn: federation_store.set_moderation_rule(conn, "noreports.example", severity="none", reject_media=False, reject_reports=True, obfuscate=False, note="", public_comment="", by=ADMIN_ID, now=NOW),
    )

    client = _client_conn(s)
    try:
        note = notes_store.add_note(client, account_id=env.alpha, salt=b"salt", taken=lambda _: False, in_reply_to_iri=None, audience_iri=None, content_text="hello", content_html="<p>hello</p>", mentions=[], summary=None, sensitive=False, language="en", tags=[], now=NOW)
        client.commit()
    finally:
        client.close()
    note_iri = f"{PUBLIC_URL}/ap/objects/{note.public_id}"

    rejected = sc.call("POST", "/inbox-events", {"event_id": "https://noreports.example/act/1", "type": "Flag", "object_type": "Note", "recipient_public_id": str(ALPHA_PUBLIC_ID), "actor": {"iri": NOREPORT_IRI, "inbox": f"{NOREPORT_IRI}/inbox", "shared_inbox": None}, "object_iri": note_iri, "target_iri": None, "object_iris": [note_iri], "report_content": "noisy", "verified_by": "http-signature"})
    assert rejected.status_code == 200 and rejected.json() == {"decision": "rejected", "reply": None, "reason": "reports_rejected"}

    accepted = sc.call("POST", "/inbox-events", {"event_id": "https://remote.example/act/2", "type": "Flag", "object_type": "Note", "recipient_public_id": None, "actor": {"iri": BOB_IRI, "inbox": f"{BOB_IRI}/inbox", "shared_inbox": None}, "object_iri": note_iri, "target_iri": None, "object_iris": [note_iri, ALPHA_IRI], "report_content": "spam post", "verified_by": "http-signature"})
    assert accepted.status_code == 200 and accepted.json() == {"decision": "accepted", "reply": None, "reason": None}

    accepted2 = sc.call("POST", "/inbox-events", {"event_id": "https://remote.example/act/3", "type": "Flag", "object_type": "Note", "recipient_public_id": None, "actor": {"iri": CAROL_IRI, "inbox": f"{CAROL_IRI}/inbox", "shared_inbox": None}, "object_iri": note_iri, "target_iri": None, "object_iris": [note_iri], "report_content": "second report", "verified_by": "http-signature"})
    assert accepted2.status_code == 200

    assert c.request("GET", ADMIN_REPORTS, session=env.alpha_session).status_code == 404
    listed = c.request("GET", f"{ADMIN_REPORTS}?status=open", session=env.admin_session)
    assert listed.status_code == 200
    body = listed.json()
    assert body["counts"] == {"all": 2, "open": 2, "resolved": 0, "dismissed": 0}
    assert len(body["reports"]) == 2
    first_id, second_id = body["reports"][0]["id"], body["reports"][1]["id"]
    assert body["reports"][1]["target_actor_iri"] == ALPHA_IRI
    assert body["reports"][1]["target_actor_handle"] == "@member_alpha@127.0.0.1"

    stale_admin = _session(s, ADMIN_ID, authenticated_ago=STALE)
    assert c.request("POST", f"{ADMIN_REPORTS}/{first_id}/resolve", session=stale_admin, json={"note": "done"}).status_code == 401

    res = c.request("POST", f"{ADMIN_REPORTS}/{first_id}/resolve", session=env.admin_session, json={"note": "warned"})
    assert res.status_code == 200 and res.json()["report"]["status"] == "resolved"
    assert res.json()["report"]["resolution_note"] == "warned"
    dup = c.request("POST", f"{ADMIN_REPORTS}/{first_id}/dismiss", session=env.admin_session, json={})
    assert dup.status_code == 409 and dup.json()["error"] == "report_already_closed"

    dis = c.request("POST", f"{ADMIN_REPORTS}/{second_id}/dismiss", session=env.admin_session, json={"note": "false positive"})
    assert dis.status_code == 200 and dis.json()["report"]["status"] == "dismissed"

    after = c.request("GET", f"{ADMIN_REPORTS}?status=all", session=env.admin_session).json()
    assert after["counts"] == {"all": 2, "open": 0, "resolved": 1, "dismissed": 1}

    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(s.data_dir))
    try:
        actions = [str(r[0]) for r in auth_conn.execute("SELECT action FROM admin_audit ORDER BY id").fetchall()]
        assert actions[-2:] == ["federation.report_resolve", "federation.report_dismiss"]
    finally:
        auth_conn.close()


def test_e2e_outbound_flag_submission_and_sidecar_delivery(env) -> None:
    """Owner outbound Flag queues a server-actor client task for the sidecar."""
    c, sc, s = env.client, env.sidecar, env.settings
    _db(s, lambda conn: federation_store.set_moderation_rule(conn, "blocked.example", severity="suspend", reject_media=False, reject_reports=False, obfuscate=False, note="", public_comment="", by=ADMIN_ID, now=NOW))

    assert c.request("POST", OUTBOUND_REPORTS, session=env.alpha_session, json={"target": "@alpha@127.0.0.1"}).json()["error"] == "own_domain"
    assert c.request("POST", OUTBOUND_REPORTS, session=env.alpha_session, json={"target": BLOCKED_DOMAIN_IRI}).json()["error"] == "blocked_domain"

    queued = c.request("POST", OUTBOUND_REPORTS, session=env.alpha_session, json={"target": CAROL_IRI, "object_iris": ["https://remote.example/notes/55"], "content": "harassment"})
    assert queued.status_code == 202
    assert queued.json()["report"]["status"] == "queued"

    tasks = sc.call("GET", "/client-tasks?limit=10").json()["tasks"]
    assert len(tasks) == 1
    task = tasks[0]
    assert task["kind"] == "flag"
    assert task["actor_public_id"] == "server"
    assert task["target"] == CAROL_IRI
    assert task["object_iris"] == ["https://remote.example/notes/55"]
    assert task["content"] == "harassment"

    ack = sc.call("POST", f"/client-tasks/{task['id']}/ack", {"result": "handed_off", "error_code": None, "actor": None})
    assert ack.status_code == 200 and ack.json()["status"] == "handed_off"


def test_e2e_account_blocks_and_enforcement(env, monkeypatch: pytest.MonkeyPatch) -> None:
    """Per-account Block/Undo(Block) persists, cleans relationships, blocks lookup/delivery/fills/quotes, and restores on unblock."""
    c, sc, s = env.client, env.sidecar, env.settings
    _db(
        s,
        lambda conn: (
            federation_store.set_moderation_rule(conn, "blocked.example", severity="suspend", reject_media=False, reject_reports=False, obfuscate=False, note="", public_comment="", by=ADMIN_ID, now=NOW),
            federation_store.upsert_follower(conn, account_id=env.alpha, actor_iri=CAROL_IRI, inbox_iri=f"{CAROL_IRI}/inbox", shared_inbox_iri=None, salt=b"1234", now=NOW),
        ),
    )
    client = _client_conn(s)
    try:
        f_row, _ = client_store.add_following(client, account_id=env.alpha, request=CAROL_IRI, now=NOW)
        client_store.resolve_following(client, f_row.id, actor_iri=CAROL_IRI, actor_type="Person", inbox_iri=f"{CAROL_IRI}/inbox", shared_inbox_iri=None, display_name="Carol", now=NOW)
        client_store.set_following_state(client, f_row.id, "accepted", now=NOW)
        note = notes_store.add_note(client, account_id=env.alpha, salt=b"salt", taken=lambda _: False, in_reply_to_iri=None, audience_iri=None, content_text="own note", content_html="<p>own note</p>", mentions=[], summary=None, sensitive=False, language="en", tags=[], now=NOW)
        client.commit()
    finally:
        client.close()

    # Refuses self_block and blocked_domain.
    assert c.request("POST", ACCOUNT_BLOCKS, session=env.alpha_session, json={"target": "@member_alpha@127.0.0.1"}).json()["error"] == "self_block"
    assert c.request("POST", ACCOUNT_BLOCKS, session=env.alpha_session, json={"target": ALPHA_IRI}).json()["error"] == "self_block"
    assert c.request("POST", ACCOUNT_BLOCKS, session=env.alpha_session, json={"target": BLOCKED_DOMAIN_IRI}).json()["error"] == "blocked_domain"

    # Block @carol@remote.example via handle; sidecar leases & resolves actor_iri.
    created = c.request("POST", ACCOUNT_BLOCKS, session=env.alpha_session, json={"target": "@carol@remote.example"})
    assert created.status_code == 202 and created.json()["created"] is True
    block_id = created.json()["block"]["id"]
    dup = c.request("POST", ACCOUNT_BLOCKS, session=env.alpha_session, json={"target": "carol@REMOTE.EXAMPLE"})
    assert dup.status_code == 200 and dup.json()["created"] is False

    tasks = sc.call("GET", "/client-tasks?limit=10").json()["tasks"]
    block_task = next(t for t in tasks if t["kind"] == "block")
    assert block_task["target"] == "@carol@remote.example" and block_task["following_id"] == block_id
    ack = sc.call(
        "POST",
        f"/client-tasks/{block_task['id']}/ack",
        {"result": "handed_off", "error_code": None, "actor": {"iri": CAROL_IRI, "type": "Person", "inbox": f"{CAROL_IRI}/inbox", "shared_inbox": None, "name": "Carol"}},
    )
    assert ack.status_code == 200 and ack.json()["status"] == "handed_off"

    # Blocking Carol cleaned up existing following (undo_follow) and follower (reject_follow).
    followup_kinds = {t["kind"] for t in sc.call("GET", "/client-tasks?limit=10").json()["tasks"]}
    assert followup_kinds == {"undo_follow", "reject_follow"}

    # Lookup refuses blocked target directly and also when a remote post's author is blocked.
    def _fake_lookup(target: str, actor_public_id: str, *, sidecar_url: str, service_key: bytes, now: float | None = None):
        if "notes/" in target:
            obj = federation_routes.TimelineObject(
                object_iri="https://remote.example/notes/777",
                url="https://remote.example/notes/777",
                type="Note",
                author=federation_routes.TimelineActor(iri=CAROL_IRI, name="Carol", handle="@carol@remote.example"),
                name=None,
                summary=None,
                sensitive=False,
                content_html="<p>hi</p>",
                language="en",
                published_at=NOW,
                updated_at=None,
                attachments=[],
                context=None,
                in_reply_to=None,
                quote=None,
                quote_authorized=None,
            )
            return federation_lookup.LookupAnswer(result="object", reason=None, actor=None, object=obj)
        actor = federation_lookup.LookupActor(iri=CAROL_IRI, type="Person", name="Carol", handle="@carol@remote.example", url=CAROL_IRI, summary_html=None, locked=False, followers=1, following=1, posts=1, icon=None, image=None, fields=[], indexable=True)
        return federation_lookup.LookupAnswer(result="actor", reason=None, actor=actor, object=None)

    monkeypatch.setattr(federation_lookup, "fetch_lookup", _fake_lookup)
    for blocked_target in ("@carol@remote.example", CAROL_IRI, "https://remote.example/notes/777"):
        res = c.request("POST", LOOKUP_PATH, session=env.alpha_session, json={"target": blocked_target})
        assert res.status_code == 403 and res.json()["error"] == "blocked_actor"

    # Follow from blocked actor is not accepted into followers.
    follow_ev = sc.call("POST", "/inbox-events", {"event_id": f"{CAROL_IRI}/act/f1", "type": "Follow", "object_type": None, "recipient_public_id": str(ALPHA_PUBLIC_ID), "actor": {"iri": CAROL_IRI, "inbox": f"{CAROL_IRI}/inbox", "shared_inbox": None}, "object_iri": ALPHA_IRI, "target_iri": None, "object_iris": [], "report_content": None, "verified_by": "http-signature"})
    assert follow_ev.json()["reply"] is None

    # Timeline mention and private notice from blocked actor create no items or notices.
    carol_obj = {
        "object_iri": "https://remote.example/notes/900",
        "url": "https://remote.example/notes/900",
        "type": "Note",
        "author": {"iri": CAROL_IRI, "name": "Carol", "handle": "@carol@remote.example"},
        "name": None,
        "summary": None,
        "sensitive": False,
        "content_html": "<p>ping</p>",
        "language": "en",
        "published_at": NOW,
        "updated_at": None,
        "attachments": [],
        "context": None,
        "in_reply_to": f"{PUBLIC_URL}/ap/objects/{note.public_id}",
        "quote": None,
        "quote_authorized": None,
    }
    tl = sc.call("POST", "/timeline-events", {"event_id": f"{CAROL_IRI}/act/c1", "type": "Create", "recipient_public_id": str(ALPHA_PUBLIC_ID), "actor": {"iri": CAROL_IRI, "inbox": f"{CAROL_IRI}/inbox", "shared_inbox": None}, "actor_type": "Person", "announced_by": None, "public": True, "object_iri": carol_obj["object_iri"], "in_reply_to": carol_obj["in_reply_to"], "mentioned": [ALPHA_IRI], "object": carol_obj, "parents": [], "verified_by": "http-signature"})
    assert tl.status_code == 200 and tl.json()["decision"] == "ignored"
    dm = sc.call("POST", "/timeline-events", {"event_id": f"{CAROL_IRI}/act/c2", "type": "Create", "recipient_public_id": str(ALPHA_PUBLIC_ID), "actor": {"iri": CAROL_IRI, "inbox": f"{CAROL_IRI}/inbox", "shared_inbox": None}, "actor_type": "Person", "announced_by": None, "public": False, "object_iri": f"{CAROL_IRI}/notes/901", "in_reply_to": None, "mentioned": [ALPHA_IRI], "object": None, "parents": [], "verified_by": "http-signature"})
    assert dm.status_code == 200 and dm.json()["notices"] == []

    # QuoteRequest from blocked actor is refused.
    q = sc.call("POST", "/quote-events", {"event_id": f"{CAROL_IRI}/act/q1", "type": "QuoteRequest", "recipient_public_id": str(ALPHA_PUBLIC_ID), "actor": {"iri": CAROL_IRI, "inbox": f"{CAROL_IRI}/inbox", "shared_inbox": None}, "object_iri": f"{PUBLIC_URL}/ap/objects/{note.public_id}", "instrument_iri": f"{CAROL_IRI}/notes/902", "authorization": None, "verified_by": "http-signature"})
    assert q.status_code == 200 and q.json()["reason"] == "quote_refused"

    # Unblock removes row, enqueues unblock task, and restores lookup.
    listed = c.request("GET", ACCOUNT_BLOCKS, session=env.alpha_session).json()
    assert listed["total"] == 1 and listed["items"][0]["actor_iri"] == CAROL_IRI
    deleted = c.request("DELETE", f"{ACCOUNT_BLOCKS}/{block_id}", session=env.alpha_session)
    assert deleted.status_code == 200 and deleted.json() == {"removed": True}

    unblock_task = next(t for t in sc.call("GET", "/client-tasks?limit=10").json()["tasks"] if t["kind"] == "unblock")
    assert unblock_task["target"] == CAROL_IRI and unblock_task["following_id"] == block_id
    sc.call("POST", f"/client-tasks/{unblock_task['id']}/ack", {"result": "handed_off", "error_code": None, "actor": None})

    restored = c.request("POST", LOOKUP_PATH, session=env.alpha_session, json={"target": "@carol@remote.example"})
    assert restored.status_code == 200 and restored.json()["actor"]["iri"] == CAROL_IRI
