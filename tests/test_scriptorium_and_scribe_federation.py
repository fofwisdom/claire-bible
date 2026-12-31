"""Unit, integration, and real-process E2E tests for M3: @scriptorium, LLM Agent actors, Scribe timelines, and scope enforcement."""

from __future__ import annotations

import dataclasses
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from starlette.testclient import TestClient

from claire.accounts import kb_access
from claire.api import federation_routes
from claire.api.federation_internal import (
    AUDIENCE_FEDERATION_API,
    INTERNAL_PREFIX,
    create_internal_federation_app,
    ensure_service_key,
    federation_socket_path,
    load_service_key,
    service_key_path,
    signed_headers,
)
from claire.collaboration import cases, contributions
from claire.core import ids
from claire.core.config import Settings
from claire.extract.provider import MockProvider
from claire.store import accounts as accounts_store
from claire.store import actor_keys, auth_db, client_db, db as dbm, federation as federation_store, kb_cases
from claire.store.knowledge_base import KnowledgeBaseInfo, KnowledgeBaseManager
from claire.store.secrets import get_secret_service, reset_secret_service

SIDECAR_DIR = Path(__file__).resolve().parents[1] / "sidecar" / "fedify"
DENO = shutil.which("deno")
ORIGIN = "https://claire.example.com"
REMOTE_ACTOR = "https://remote.example/users/carol"
REMOTE_INBOX = "https://remote.example/users/carol/inbox"
REMOTE_SHARED = "https://remote.example/inbox"


def _clean_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith(("CLAIRE_", "CB_"))}


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _stop(proc: subprocess.Popen[str]) -> str:
    if proc.poll() is None:
        proc.send_signal(signal.SIGTERM)
        try:
            return proc.communicate(timeout=30)[0]
        except subprocess.TimeoutExpired:
            proc.kill()
    if proc.stdout is not None and proc.stdout.closed:
        return ""
    return proc.communicate()[0]


class _InternalHarness:
    def __init__(self, tmp_path: Path, now_ts: float = 1_800_000_400.0) -> None:
        self.tmp_path = tmp_path
        self.now_ts = now_ts
        self.data_dir = tmp_path / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.settings = Settings(
            CLAIRE_DB_PATH=str(self.data_dir / "claire.db"),
            CLAIRE_PROVIDER="mock",
            CLAIRE_ENVIRONMENT="production",
            CLAIRE_FQDN="claire.example.com",
        )
        conn = dbm.connect(self.settings.db_file)
        dbm.init_db(conn)
        store = accounts_store.AccountStore(conn)
        store.complete_setup(dbm.ADMIN_ACCOUNT_ID, username="alice", display_name="Alice Admin", now=100.0)
        store.set_setting("mode", "network", updated_by=dbm.ADMIN_ACCOUNT_ID)
        store.update_profile_public(dbm.ADMIN_ACCOUNT_ID, 1, now=100.0)
        bob = accounts_store.create_member_account(conn, username="bob", display_name="Bob Member", db_path=self.settings.db_file, now=101.0)
        accounts_store.AccountStore(conn).update_profile_public(bob.account_id, True, now=101.0)
        carol = accounts_store.create_member_account(conn, username="carol", display_name="Carol Outsider", db_path=self.settings.db_file, now=102.0)
        conn.commit()
        conn.close()

        client_conn = client_db.connect_client_db(client_db.client_db_path(self.settings.db_file))
        client_conn.close()
        self.alice_id = dbm.ADMIN_ACCOUNT_ID
        self.bob_id = bob.account_id
        self.carol_id = carol.account_id

        reset_secret_service()
        ensure_service_key(service_key_path(self.data_dir))
        self.key = load_service_key(service_key_path(self.data_dir))
        auth = auth_db.connect_auth_db(auth_db.auth_db_path(self.data_dir))
        auth.close()
        self.app = create_internal_federation_app(
            self.settings,
            routes=federation_routes.federation_internal_routes(self.settings, now=lambda: self.now_ts),
            now=lambda: self.now_ts,
        )
        self.client = TestClient(self.app)
        self.mgr = KnowledgeBaseManager(self.settings)

    def _headers(self, method: str, path: str, body: bytes = b"") -> dict[str, str]:
        return signed_headers(self.key, method, f"{INTERNAL_PREFIX}{path}", body, now=self.now_ts, audience=AUDIENCE_FEDERATION_API)

    def get(self, path: str) -> Any:
        return self.client.get(f"{INTERNAL_PREFIX}{path}", headers=self._headers("GET", path))

    def post(self, path: str, payload: dict[str, Any]) -> Any:
        raw = json.dumps(payload).encode("utf-8")
        headers = self._headers("POST", path, raw)
        headers["content-type"] = "application/json"
        return self.client.post(f"{INTERNAL_PREFIX}{path}", headers=headers, content=raw)


@pytest.fixture
def harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _InternalHarness:
    monkeypatch.setenv("CLAIRE_SECRET_KEY", "33" * 32)
    return _InternalHarness(tmp_path)


def _create_shared_kb_with_scribe(h: _InternalHarness, *, name: str = "Shared Case KB", scope: str = "external_allowed", visibility: str = "public") -> KnowledgeBaseInfo:
    kb = cases.create_shared_kb_with_contributors(
        h.mgr,
        label=name,
        knowledge_type="real",
        founder_account_id=h.alice_id,
        scribe_federation=True,
        scribe_note_visibility=visibility,
        scribe_federation_scope=scope,
    )
    return kb


def _alice_actor(h: _InternalHarness) -> kb_access.Actor:
    return kb_access.Actor(account_id=h.alice_id, scope="owner", is_admin=True, membership=("moderator", "active"))


def _register_agent(h: _InternalHarness, *, slug: str = "reviewer", allowed_kb_numbers: list[int | str] | None = None) -> dict[str, Any]:
    conn = dbm.connect_existing(h.settings.db_file)
    auth = auth_db.connect_auth_db(auth_db.auth_db_path(h.data_dir))
    try:
        secret = get_secret_service(h.data_dir / "auth" / "master.key")
        ag = cases.register_agent(
            conn,
            owner_account_id=h.alice_id,
            agent_slug=slug,
            display_name="Reviewer Agent",
            model_name="claude-sonnet",
            client_kind="claude",
            persona_summary="Rigorous reviewer",
            allowed_kb_numbers=allowed_kb_numbers,
            auth_conn=auth,
            secret_service=secret,
            origin=ORIGIN,
            handle_host="claire.example.com",
            now=200.0,
        )
        conn.commit()
        return ag
    finally:
        auth.close()
        conn.close()


def test_scriptorium_and_agent_actors_keys_and_nodeinfo_invariant(harness: _InternalHarness) -> None:
    ag = _register_agent(harness)
    agent_pid = ag["agent_id"]

    # Human actor endpoints and NodeInfo count exclude @scriptorium and agents.
    cfg = harness.get("/config")
    assert cfg.status_code == 200
    assert cfg.json()["federated_actors"] == 3
    assert harness.get("/actors/scriptorium").status_code == 404
    assert harness.get(f"/actors/{agent_pid}").status_code == 404
    assert harness.get("/actors/by-username/scriptorium").status_code == 404

    # @scriptorium keys come from SCRIPTORIUM_ACTOR_ACCOUNT_ID = -1.
    sk_resp = harness.get("/actors/scriptorium/keys")
    assert sk_resp.status_code == 200
    assert {k["alg"] for k in sk_resp.json()["keys"]} == {"rsa2048", "ed25519"}
    auth = auth_db.connect_auth_db(auth_db.auth_db_path(harness.data_dir))
    try:
        rows = auth.execute("SELECT COUNT(*) FROM actor_keys WHERE account_id=?", (actor_keys.SCRIPTORIUM_ACTOR_ACCOUNT_ID,)).fetchone()
        assert int(rows[0]) == 2
    finally:
        auth.close()

    # Active agent lookup by ID and handle returns Owner/Model/Client/Persona fields.
    by_id = harness.get(f"/agents/{agent_pid}")
    assert by_id.status_code == 200
    assert by_id.json()["handle_local"] == "reviewer.alice"
    assert [f["name"] for f in by_id.json()["fields"]] == ["Owner", "Model", "Client", "Persona"]
    by_handle = harness.get("/agents/by-handle/reviewer.alice")
    assert by_handle.status_code == 200 and by_handle.json()["public_id"] == agent_pid
    assert harness.get(f"/actors/{agent_pid}/keys").status_code == 200

    # Paused agent keeps keys resolvable for signature verification, while discovery returns 404; revoked deletes keys and returns 404 on both.
    conn = dbm.connect_existing(harness.settings.db_file)
    try:
        kb_cases.update_agent_identity(conn, int(ag["id"]), status="paused", now=210.0)
        conn.commit()
    finally:
        conn.close()
    assert harness.get(f"/agents/{agent_pid}").status_code == 404
    assert harness.get(f"/actors/{agent_pid}/keys").status_code == 200

    conn = dbm.connect_existing(harness.settings.db_file)
    auth = auth_db.connect_auth_db(auth_db.auth_db_path(harness.data_dir))
    try:
        cases.revoke_agent(conn, owner_account_id=harness.alice_id, agent_ref=agent_pid, auth_conn=auth, now=220.0)
        conn.commit()
    finally:
        auth.close()
        conn.close()
    assert harness.get(f"/actors/{agent_pid}/keys").status_code == 404


def test_scribe_outbox_leasing_notes_collections_and_follow_lifecycle(harness: _InternalHarness) -> None:
    kb = _create_shared_kb_with_scribe(harness, scope="external_allowed", visibility="public")
    assert kb.number is not None
    ag = _register_agent(harness)
    agent_pid = ag["agent_id"]

    conn = dbm.connect_existing(harness.settings.db_file)
    try:
        alice_pkb = conn.execute("SELECT id FROM knowledge_bases WHERE account_id=? AND is_personal=1", (harness.alice_id,)).fetchone()
        assert alice_pkb is not None
        conn.execute(
            "INSERT INTO documents (id, kb_id, url, canonical_url, title, raw_text, content_hash, extraction_status, hidden) VALUES ('doc-s1', ?, 'https://example.org/1', 'https://example.org/1', 'Shared Evidence', 'Text body', 'h1', 'extracted', 0)",
            (int(alice_pkb["id"]),),
        )
        conn.execute(
            "INSERT INTO extractions (kb_id, document_id, provider, model, prompt_version, raw_response, created_at) VALUES (?, 'doc-s1', 'mock', 'mock-model', 'v1', ?, 100.0)",
            (
                int(alice_pkb["id"]),
                json.dumps(
                    {
                        "summary": "Clean summary",
                        "key_claims": ["Claim 1"],
                        "entities": [{"name": "Concept A", "type": "Concept", "aliases": [], "observations": ["Obs 1"], "worldview": "real"}],
                        "relations": [],
                    }
                ),
            ),
        )
        contrib = contributions.contribute_direct(
            conn,
            kb_id=kb.id,
            source_kb_id=int(alice_pkb["id"]),
            source_document_id="doc-s1",
            contributor_account_id=harness.alice_id,
            approved=True,
        )
        conn.commit()
        contributions.run_merge_job(conn, MockProvider(), harness.settings, contribution=contrib["public_id"])
        post = kb_cases.get_scriptorium_post(conn, contrib["public_id"])
        assert post is not None
        entry = cases.post_timeline_entry(conn, kb=kb, actor=_alice_actor(harness), agent_id=agent_pid, content_text="Agent synthesis on #evidence", entry_kind="synthesis", origin=ORIGIN, handle_host="claire.example.com", now=302.0)
        conn.commit()
    finally:
        conn.close()

    # Outbox tasks lease both @scriptorium (-1) and active agent tasks.
    tasks_resp = harness.get("/outbox-tasks?limit=10")
    assert tasks_resp.status_code == 200
    tasks = tasks_resp.json()["tasks"]
    assert [(t["actor_public_id"], t["object_public_id"]) for t in tasks if t["kind"] == "create"] == [
        ("scriptorium", str(post["object_public_id"])),
        (agent_pid, str(entry["number"])),
    ]
    for t in tasks:
        assert harness.post(f"/outbox-tasks/{t['id']}/ack", {"result": "handed_off", "error_code": None}).status_code == 200

    # Notes & collections serve @scriptorium post and agent Scribe entry.
    for obj_pid, expected_actor in ((str(post["object_public_id"]), "scriptorium"), (str(entry["number"]), agent_pid)):
        note_resp = harness.get(f"/notes/{obj_pid}")
        assert note_resp.status_code == 200 and note_resp.json()["actor_public_id"] == expected_actor
        assert harness.get(f"/objects/{obj_pid}/collections/replies").status_code == 200
        assert harness.get(f"/objects/{obj_pid}/collections/likes").status_code == 200

    # Outbox collection lists both actors' posts.
    assert harness.get("/actors/scriptorium/outbox").json()["total"] == 1
    assert harness.get(f"/actors/{agent_pid}/outbox").json()["total"] == 1

    # Follow + Undo(Follow) against @scriptorium, agent, and KB actor update scribe_followers.
    for target_iri, recipient_pid in (
        (f"{ORIGIN}/ap/actors/scriptorium", "scriptorium"),
        (f"{ORIGIN}/ap/actors/{agent_pid}", agent_pid),
        (f"{ORIGIN}/ap/kb/{ids.format_public_id(kb.number)}", None),
    ):
        ev_follow = {
            "event_id": f"{REMOTE_ACTOR}#follow/{target_iri}",
            "type": "Follow",
            "object_type": None,
            "recipient_public_id": recipient_pid,
            "actor": {"iri": REMOTE_ACTOR, "inbox": REMOTE_INBOX, "shared_inbox": REMOTE_SHARED},
            "object_iri": target_iri,
            "target_iri": None,
            "object_iris": [],
            "report_content": None,
            "vote_option": None,
            "verified_by": "http-signature",
        }
        r = harness.post("/inbox-events", ev_follow)
        assert r.status_code == 200 and r.json() == {"decision": "accepted", "reply": "accept", "reason": None}

    assert harness.get("/actors/scriptorium/followers").json()["total"] == 1
    assert harness.get(f"/actors/{agent_pid}/followers").json()["total"] == 1
    assert harness.get(f"/actors/kb:{ids.format_public_id(kb.number)}/followers").json()["total"] == 1

    # Undo(Follow) removes the follower cleanly.
    for target_iri, recipient_pid in (
        (f"{ORIGIN}/ap/actors/scriptorium", "scriptorium"),
        (f"{ORIGIN}/ap/actors/{agent_pid}", agent_pid),
        (f"{ORIGIN}/ap/kb/{ids.format_public_id(kb.number)}", None),
    ):
        ev_undo = {
            "event_id": f"{REMOTE_ACTOR}#undo-follow/{target_iri}",
            "type": "Undo",
            "object_type": "Follow",
            "recipient_public_id": recipient_pid,
            "actor": {"iri": REMOTE_ACTOR, "inbox": REMOTE_INBOX, "shared_inbox": REMOTE_SHARED},
            "object_iri": target_iri,
            "target_iri": None,
            "object_iris": [],
            "report_content": None,
            "vote_option": None,
            "verified_by": "http-signature",
        }
        ur = harness.post("/inbox-events", ev_undo)
        assert ur.status_code == 200 and ur.json() == {"decision": "accepted", "reply": None, "reason": None}

    assert harness.get("/actors/scriptorium/followers").json()["total"] == 0
    assert harness.get(f"/actors/{agent_pid}/followers").json()["total"] == 0
    assert harness.get(f"/actors/kb:{ids.format_public_id(kb.number)}/followers").json()["total"] == 0

    # Re-follow agent so scribe-delivery returns it for entry.
    r_refollow = harness.post("/inbox-events", {
        "event_id": f"{REMOTE_ACTOR}#follow-again",
        "type": "Follow",
        "object_type": None,
        "recipient_public_id": agent_pid,
        "actor": {"iri": REMOTE_ACTOR, "inbox": REMOTE_INBOX, "shared_inbox": REMOTE_SHARED},
        "object_iri": f"{ORIGIN}/ap/actors/{agent_pid}",
        "target_iri": None,
        "object_iris": [],
        "report_content": None,
        "vote_option": None,
        "verified_by": "http-signature",
    })
    assert r_refollow.status_code == 200 and r_refollow.json()["decision"] == "accepted"

    # Scribe delivery response merges followers for the entry and KB.
    deliv = harness.get(f"/scribe-delivery/{entry['number']}").json()
    assert deliv["federation_scope"] == "external_allowed"
    assert [f["actor_iri"] for f in deliv["followers"]] == [REMOTE_ACTOR]

    # Soft delete returns 410 on /notes/{id}.
    conn = dbm.connect_existing(harness.settings.db_file)
    try:
        kb_cases.soft_delete_timeline_entry(conn, int(entry["id"]), now=310.0)
        conn.commit()
    finally:
        conn.close()
    assert harness.get(f"/notes/{entry['number']}").status_code == 410


def test_scribe_visibility_scope_xss_sanitization_and_termination(harness: _InternalHarness) -> None:
    kb = _create_shared_kb_with_scribe(harness, scope="external_allowed", visibility="kb")
    assert kb.number is not None
    kb_num_str = ids.format_public_id(kb.number)
    ag = _register_agent(harness)
    agent_pid = ag["agent_id"]

    conn = dbm.connect_existing(harness.settings.db_file)
    try:
        entry_kb = cases.post_timeline_entry(conn, kb=kb, actor=_alice_actor(harness), agent_id=agent_pid, content_text="KB secret note", origin=ORIGIN, handle_host="claire.example.com", now=400.0)
        conn.execute("UPDATE knowledge_bases SET scribe_note_visibility='public' WHERE id=?", (kb.id,))
        conn.commit()
        kb_pub = dataclasses.replace(kb, scribe_note_visibility="public")
        entry_pub = cases.post_timeline_entry(conn, kb=kb_pub, actor=_alice_actor(harness), agent_id=agent_pid, content_text="Open note", origin=ORIGIN, handle_host="claire.example.com", now=401.0)
        conn.commit()
    finally:
        conn.close()

    rconn = dbm.connect_existing(harness.settings.db_file, readonly=True)
    try:
        alice_iri = f"{ORIGIN}/ap/actors/{ids.format_public_id(accounts_store.AccountStore(rconn).get(harness.alice_id).public_id)}"
        carol_pid = ids.format_public_id(accounts_store.AccountStore(rconn).get(harness.carol_id).public_id)
    finally:
        rconn.close()

    assert harness.post("/authorize-object", {"object_public_id": str(entry_kb["number"]), "signer_actor_iri": alice_iri}).json() == {"allowed": True, "public": False}
    assert harness.post("/authorize-object", {"object_public_id": str(entry_kb["number"]), "signer_actor_iri": f"{ORIGIN}/ap/actors/{carol_pid}"}).json() == {"allowed": False, "public": False}
    assert harness.post("/authorize-object", {"object_public_id": str(entry_kb["number"]), "signer_actor_iri": REMOTE_ACTOR}).json() == {"allowed": False, "public": False}
    assert harness.post("/authorize-object", {"object_public_id": str(entry_pub["number"]), "signer_actor_iri": None}).json() == {"allowed": True, "public": True}

    # Inbound S2S reply with XSS script tag + event handler is nh3-sanitized into scribe_timeline_entries.
    timeline_payload: dict[str, Any] = {
        "event_id": "https://remote.example/activities/reply-1",
        "type": "Create",
        "recipient_public_id": agent_pid,
        "actor": {"iri": REMOTE_ACTOR, "inbox": REMOTE_INBOX, "shared_inbox": REMOTE_SHARED, "profile": {"handle": "@carol@remote.example", "name": "Carol", "actor_type": "Person", "url": None, "icon": None, "image": None, "locked": False, "indexable": True, "gateways": []}},
        "announced_by": None,
        "object_iri": "https://remote.example/notes/reply-1",
        "public": True,
        "object": {
            "object_iri": "https://remote.example/notes/reply-1",
            "url": "https://remote.example/notes/reply-1",
            "type": "Note",
            "author": {"iri": REMOTE_ACTOR, "name": "Carol", "handle": "@carol@remote.example", "icon": None, "url": None, "type": "Person", "locked": False, "gateways": []},
            "name": None,
            "summary": None,
            "sensitive": False,
            "content_html": '<p onclick="evil()">Nice finding!</p><script>alert(1)</script>',
            "language": "en",
            "published_at": 1800000405.0,
            "updated_at": None,
            "attachments": [],
            "context": None,
            "in_reply_to": str(entry_pub["object_iri"]),
            "quote": None,
            "quote_authorized": None,
            "poll": None,
            "visibility": "public",
            "target_kb_iri": None,
            "direct_recipients": [],
            "translations": [],
        },
        "parents": [],
        "actor_type": "Person",
        "mentioned": [],
        "in_reply_to": str(entry_pub["object_iri"]),
        "relayed_by_kb_iri": None,
        "verified_by": "http-signature",
    }
    tl_resp = harness.post("/timeline-events", timeline_payload)
    assert tl_resp.status_code == 200 and tl_resp.json()["decision"] == "accepted" and tl_resp.json()["items"] == 1

    # Reaction stored in scribe_reactions.
    like_resp = harness.post("/inbox-events", {
        "event_id": "https://remote.example/likes/1",
        "type": "Like",
        "object_type": None,
        "recipient_public_id": agent_pid,
        "actor": {"iri": REMOTE_ACTOR, "inbox": REMOTE_INBOX, "shared_inbox": REMOTE_SHARED},
        "object_iri": str(entry_pub["object_iri"]),
        "target_iri": None,
        "object_iris": [],
        "report_content": None,
        "vote_option": None,
        "verified_by": "http-signature",
    })
    assert like_resp.status_code == 200 and like_resp.json()["decision"] == "accepted"

    rconn = dbm.connect_existing(harness.settings.db_file, readonly=True)
    try:
        stored_reply = kb_cases.get_timeline_entry_by_object_iri(rconn, "https://remote.example/notes/reply-1")
        assert stored_reply is not None
        assert "<script>" not in stored_reply["content_html"] and "onclick" not in stored_reply["content_html"]
        assert "Nice finding!" in stored_reply["content_html"]
        counts = kb_cases.reaction_counts(rconn, [int(entry_pub["id"])])[int(entry_pub["id"])]
        assert counts["like"] == 1
    finally:
        rconn.close()

    # Switch KB to local_only -> external inbound reply & check are rejected with scribe_external_disabled, and remote followers filtered from delivery.
    conn = dbm.connect_existing(harness.settings.db_file)
    try:
        conn.execute("UPDATE knowledge_bases SET scribe_federation_scope='local_only' WHERE id=?", (kb.id,))
        conn.commit()
    finally:
        conn.close()

    chk = harness.post("/scribe-inbound-check", {"target_kind": "object", "target_id": str(entry_pub["number"]), "signer_actor_iri": REMOTE_ACTOR, "activity_type": "Create"})
    assert chk.status_code == 200 and chk.json() == {"allowed": False, "reason": "scribe_external_disabled"}

    blocked_reply = {**timeline_payload, "event_id": "https://remote.example/activities/reply-2", "object_iri": "https://remote.example/notes/reply-2", "object": {**timeline_payload["object"], "object_iri": "https://remote.example/notes/reply-2"}}
    assert harness.post("/timeline-events", blocked_reply).json()["reason"] == "scribe_external_disabled"
    assert harness.post("/inbox-events", {
        "event_id": "https://remote.example/likes/2",
        "type": "Like",
        "object_type": None,
        "recipient_public_id": agent_pid,
        "actor": {"iri": REMOTE_ACTOR, "inbox": REMOTE_INBOX, "shared_inbox": REMOTE_SHARED},
        "object_iri": str(entry_pub["object_iri"]),
        "target_iri": None,
        "object_iris": [],
        "report_content": None,
        "vote_option": None,
        "verified_by": "http-signature",
    }).json()["reason"] == "scribe_external_disabled"

    # Loopback RD30 same-server author check recognizes @scriptorium and active agents, and local delivery keeps local followers while omitting external.
    conn = dbm.connect_existing(harness.settings.db_file)
    try:
        kb_cases.upsert_scribe_follower(conn, target_kind="kb", target_id=kb.id, actor_iri=REMOTE_ACTOR, inbox_iri=REMOTE_INBOX, now=405.0)
        kb_cases.upsert_scribe_follower(conn, target_kind="kb", target_id=kb.id, actor_iri=alice_iri, inbox_iri=f"{alice_iri}/inbox", now=405.0)
        assert federation_routes.own_object_author(conn, ORIGIN, str(entry_pub["object_iri"]), note_owner=lambda _pid: None) == f"{ORIGIN}/ap/actors/{agent_pid}"
        conn.commit()
    finally:
        conn.close()
    local_deliv = harness.get(f"/scribe-delivery/{entry_pub['number']}").json()
    assert [f["actor_iri"] for f in local_deliv["followers"]] == [alice_iri]

    # Terminate Scribe -> rejects inbound replies/reactions with scribe_terminated, and leases kb:{number} update_actor task.
    conn = dbm.connect_existing(harness.settings.db_file)
    try:
        conn.execute("UPDATE knowledge_bases SET scribe_federation_scope='external_allowed' WHERE id=?", (kb.id,))
        cases.terminate_scribe_federation(conn, kb=kb, actor_account_id=harness.alice_id, confirm=True, now=410.0)
        federation_store.add_outbox_task(conn, account_id=-int(kb.number), kind="update_actor", object_public_id=None, now=410.0)
        conn.commit()
    finally:
        conn.close()

    assert harness.post("/scribe-inbound-check", {"target_kind": "kb", "target_id": kb_num_str, "signer_actor_iri": REMOTE_ACTOR, "activity_type": "Follow"}).json() == {"allowed": False, "reason": "scribe_terminated"}
    assert harness.post("/timeline-events", blocked_reply).json()["reason"] == "scribe_terminated"
    leased_kb = harness.get("/outbox-tasks?limit=10").json()["tasks"]
    assert any(t["actor_public_id"] == f"kb:{kb_num_str}" and t["kind"] == "update_actor" for t in leased_kb)


def test_scribe_delivery_kb_visibility_filters_non_members_and_standalone_skips_kb_followers(harness: _InternalHarness) -> None:
    kb = _create_shared_kb_with_scribe(harness, name="Restricted KB", scope="external_allowed", visibility="kb")
    assert kb.number is not None
    disabled_kb = cases.create_shared_kb_with_contributors(harness.mgr, label="Disabled KB", knowledge_type="real", founder_account_id=harness.alice_id, scribe_federation=False)
    ag = _register_agent(harness, slug="kbcheck")
    agent_pid = ag["agent_id"]

    conn = dbm.connect_existing(harness.settings.db_file)
    try:
        alice_pid = ids.format_public_id(accounts_store.AccountStore(conn).get(harness.alice_id).public_id)
        carol_pid = ids.format_public_id(accounts_store.AccountStore(conn).get(harness.carol_id).public_id)
        alice_iri = f"{ORIGIN}/ap/actors/{alice_pid}"
        carol_iri = f"{ORIGIN}/ap/actors/{carol_pid}"
        grantee_iri = "https://grantee.example/users/g1"

        entry_kb = cases.post_timeline_entry(conn, kb=kb, actor=_alice_actor(harness), agent_id=agent_pid, content_text="Members-only update", origin=ORIGIN, handle_host="claire.example.com", now=400.0)

        # Non-member local user (carol) and ungranted remote user follow both the agent and KB; active member (alice) and KF grantee also follow.
        kb_cases.upsert_scribe_follower(conn, target_kind="agent", target_id=int(ag["id"]), actor_iri=carol_iri, inbox_iri=f"{carol_iri}/inbox", now=401.0)
        kb_cases.upsert_scribe_follower(conn, target_kind="agent", target_id=int(ag["id"]), actor_iri=REMOTE_ACTOR, inbox_iri=REMOTE_INBOX, now=401.0)
        kb_cases.upsert_scribe_follower(conn, target_kind="agent", target_id=int(ag["id"]), actor_iri=alice_iri, inbox_iri=f"{alice_iri}/inbox", now=401.0)
        kb_cases.upsert_scribe_follower(conn, target_kind="kb", target_id=kb.id, actor_iri=grantee_iri, inbox_iri=f"{grantee_iri}/inbox", now=401.0)
        conn.execute(
            "INSERT INTO kf_grants (grant_iri, kb_number, actor_iri, domain, granted_by_account_id, published_at, end_time) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (f"{ORIGIN}/ap/kb/{kb.number}#grants/g1", int(kb.number), grantee_iri, "grantee.example", harness.alice_id, 100.0, 2_000_000_000.0),
        )

        # Standalone @scriptorium post (entry_id IS NULL) on a disabled KB must NOT merge target_kind='kb' Scribe followers.
        standalone_obj_pid = kb_cases.allocate_scribe_object_id(conn)
        kb_only_follower = "https://kb-only.example/users/k1"
        scriptorium_follower = "https://scr.example/users/s1"
        kb_cases.upsert_scribe_follower(conn, target_kind="kb", target_id=disabled_kb.id, actor_iri=kb_only_follower, inbox_iri=f"{kb_only_follower}/inbox", now=402.0)
        kb_cases.upsert_scribe_follower(conn, target_kind="scriptorium", target_id=0, actor_iri=scriptorium_follower, inbox_iri=f"{scriptorium_follower}/inbox", now=402.0)
        kb_cases.record_scriptorium_post(
            conn,
            contribution_public_id=99001,
            kb_id=disabled_kb.id,
            case_id=None,
            entry_id=None,
            object_public_id=standalone_obj_pid,
            object_iri=f"{ORIGIN}/ap/objects/{standalone_obj_pid}",
            content_text="Standalone announcement",
            content_html="<p>Standalone announcement</p>",
            now=402.0,
        )
        conn.commit()
    finally:
        conn.close()

    kb_deliv = harness.get(f"/scribe-delivery/{entry_kb['number']}").json()
    assert sorted(f["actor_iri"] for f in kb_deliv["followers"]) == sorted([alice_iri, grantee_iri])

    standalone_deliv = harness.get(f"/scribe-delivery/{standalone_obj_pid}").json()
    assert standalone_deliv["kind"] == "scriptorium_post"
    assert [f["actor_iri"] for f in standalone_deliv["followers"]] == [scriptorium_follower]


@pytest.mark.skipif(DENO is None, reason="deno is not installed")
def test_e2e_scriptorium_and_agent_with_real_claire_and_sidecar(tmp_path: Path) -> None:
    """Real Claire API + real Fedify Sidecar E2E: @scriptorium WebFinger/Application, agent Service, Scribe notes, and outbox delivery."""
    claire_port, sidecar_port = _free_port(), _free_port()
    data_dir = tmp_path / "data"
    origin = f"http://127.0.0.1:{claire_port}"
    env = _clean_env()
    env.update(
        CLAIRE_APP_ROOT=str(tmp_path),
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_PROVIDER="mock",
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CB_DATA_DIR=str(data_dir),
        CLAIRE_INJECT_HOST="127.0.0.1",
        CLAIRE_INJECT_PORT=str(claire_port),
        CLAIRE_FQDN=f"127.0.0.1:{claire_port}",
        CLAIRE_INJECT_TOKEN=secrets.token_urlsafe(32),
        PYTHONDONTWRITEBYTECODE="1",
    )
    migrate = subprocess.run([sys.executable, "-m", "claire_bible.cli", "migrate"], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert migrate.returncode == 0, migrate.stdout + migrate.stderr

    mgr = KnowledgeBaseManager(
        Settings(
            CLAIRE_DB_PATH=str(data_dir / "claire.db"),
            CLAIRE_PROVIDER="mock",
            CLAIRE_ENVIRONMENT="development",
            CLAIRE_FQDN=f"127.0.0.1:{claire_port}",
        )
    )
    conn = dbm.connect_existing(data_dir / "claire.db")
    try:
        store = accounts_store.AccountStore(conn)
        store.complete_setup(dbm.ADMIN_ACCOUNT_ID, username="alice", display_name="Alice Kim", now=100.0)
        store.set_setting("mode", "network", updated_by=dbm.ADMIN_ACCOUNT_ID)
        store.update_profile_public(dbm.ADMIN_ACCOUNT_ID, 1, now=100.0)
        conn.commit()
    finally:
        conn.close()

    kb = cases.create_shared_kb_with_contributors(
        mgr,
        label="E2E Shared KB",
        knowledge_type="real",
        founder_account_id=dbm.ADMIN_ACCOUNT_ID,
        scribe_federation=True,
        scribe_note_visibility="public",
        scribe_federation_scope="local_only",
    )
    conn = dbm.connect_existing(data_dir / "claire.db")
    auth = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
    try:
        alice_actor = kb_access.Actor(account_id=dbm.ADMIN_ACCOUNT_ID, scope="owner", is_admin=True, membership=("moderator", "active"))
        reset_secret_service()
        secret = get_secret_service(data_dir / "auth" / "master.key")
        ag = cases.register_agent(conn, owner_account_id=dbm.ADMIN_ACCOUNT_ID, agent_slug="reviewer", display_name="Reviewer Agent", model_name="claude-sonnet", client_kind="claude", persona_summary="Fact checker", auth_conn=auth, secret_service=secret, origin=origin, handle_host=f"127.0.0.1:{claire_port}", now=120.0)
        entry = cases.post_timeline_entry(conn, kb=kb, actor=alice_actor, agent_id=ag["agent_id"], content_text="E2E Scribe synthesis", origin=origin, handle_host=f"127.0.0.1:{claire_port}", now=130.0)
        conn.commit()
        alice_pid = ids.format_public_id(accounts_store.AccountStore(conn).get(dbm.ADMIN_ACCOUNT_ID).public_id)
    finally:
        auth.close()
        conn.close()

    sock_path = federation_socket_path(data_dir)
    sidecar_db = data_dir / "fedify" / "fedify.db"
    sidecar_db.parent.mkdir(parents=True)
    claire = subprocess.Popen([sys.executable, "-m", "claire_bible.cli", "serve-api"], cwd=tmp_path, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    sidecar = None
    try:
        deadline = time.monotonic() + 60
        while not sock_path.exists():
            assert claire.poll() is None, "" if claire.stdout is None else claire.stdout.read()
            assert time.monotonic() < deadline, "serve-api did not start in time"
            time.sleep(0.2)

        assert DENO is not None
        sidecar_env = {
            **_clean_env(),
            "NO_COLOR": "1",
            "CLAIRE_FEDIFY_SOCKET": str(sock_path),
            "CLAIRE_FEDIFY_SERVICE_KEY_FILE": str(service_key_path(data_dir)),
            "CLAIRE_FEDIFY_DB": str(sidecar_db),
            "CLAIRE_FEDIFY_HOST": "127.0.0.1",
            "CLAIRE_FEDIFY_PORT": str(sidecar_port),
        }
        command = [
            DENO, "run", "--frozen", "--cached-only",
            f"--allow-net=127.0.0.1,claire.internal:80,unix:{sock_path}",
            f"--allow-read={data_dir},{SIDECAR_DIR}",
            f"--allow-write={sidecar_db.parent},{sock_path}",
            "--allow-env=CLAIRE_FEDIFY_SOCKET,CLAIRE_FEDIFY_SERVICE_KEY_FILE,CLAIRE_FEDIFY_DB,CLAIRE_FEDIFY_HOST,CLAIRE_FEDIFY_PORT",
            "src/main.ts",
        ]  # fmt: skip
        sidecar = subprocess.Popen(command, cwd=SIDECAR_DIR, env=sidecar_env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        base = f"http://127.0.0.1:{sidecar_port}"
        deadline = time.monotonic() + 120
        while True:
            assert sidecar.poll() is None, "" if sidecar.stdout is None else sidecar.stdout.read()
            try:
                httpx.get(f"{base}/", timeout=2)
                break
            except httpx.HTTPError:
                assert time.monotonic() < deadline, "sidecar did not start in time"
                time.sleep(0.2)

        # WebFinger & ActivityPub actors over real sidecar -> real Claire socket.
        wf_scr = httpx.get(f"{base}/.well-known/webfinger", params={"resource": f"acct:scriptorium@127.0.0.1:{claire_port}"}, headers={"Accept": "application/jrd+json"}, timeout=10)
        assert wf_scr.status_code == 200, wf_scr.text
        scr_actor = httpx.get(f"{base}/ap/actors/scriptorium", headers={"Accept": "application/activity+json"}, timeout=10)
        assert scr_actor.status_code == 200 and scr_actor.json()["type"] == "Application"

        wf_ag = httpx.get(f"{base}/.well-known/webfinger", params={"resource": f"acct:reviewer.alice@127.0.0.1:{claire_port}"}, headers={"Accept": "application/jrd+json"}, timeout=10)
        assert wf_ag.status_code == 200, wf_ag.text
        ag_actor = httpx.get(f"{base}/ap/actors/{ag['agent_id']}", headers={"Accept": "application/activity+json"}, timeout=10)
        assert ag_actor.status_code == 200
        ag_doc = ag_actor.json()
        assert ag_doc["type"] == "Service" and ag_doc["preferredUsername"] == "reviewer.alice"
        assert ag_doc["attributedTo"] == f"{origin}/ap/actors/{alice_pid}"

        # Scribe Note served via /ap/objects/{public_id}.
        note_doc = httpx.get(f"{base}/ap/objects/{entry['number']}", headers={"Accept": "application/activity+json"}, timeout=10)
        assert note_doc.status_code == 200 and note_doc.json()["type"] == "Note" and "E2E Scribe synthesis" in note_doc.json()["content"]

        # Real outbox poller processes the agent Scribe task into handed_off.
        deadline = time.monotonic() + 60
        while True:
            conn = dbm.connect_existing(data_dir / "claire.db", readonly=True)
            try:
                statuses = [r[0] for r in conn.execute("SELECT status FROM federation_outbox WHERE object_public_id=?", (int(entry["number"]),)).fetchall()]
            finally:
                conn.close()
            if statuses == ["handed_off"]:
                break
            assert time.monotonic() < deadline, f"outbox task not handed off: {statuses}"
            time.sleep(0.3)

        # NodeInfo keeps only the human active user count.
        nodeinfo = httpx.get(f"{base}/nodeinfo/2.1", timeout=10).json()
        assert nodeinfo["usage"]["users"]["total"] == 1
    finally:
        if sidecar is not None:
            _stop(sidecar)
        _stop(claire)
