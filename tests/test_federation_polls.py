"""Tests for Wave 5 (FNU2d, Contract 1.35) ActivityPub Question polls and voting."""

from __future__ import annotations

import io
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from PIL import Image
from starlette.testclient import TestClient

from claire.api import federation_routes, server
from claire.api.accounts_routes import federation_lookup
from claire.api.federation_internal import INTERNAL_PREFIX, SIGNATURE_HEADER, TIMESTAMP_HEADER, create_internal_federation_app, ensure_service_key, load_service_key, service_key_path, sign_request
from claire.store import accounts as accounts_store
from claire.store import client_db
from claire.store import db as dbm
from claire.store import federation_blocks as blocks_store
from claire.store import federation_client as client_store
from claire.store import federation_notes as notes_store
from claire.store import federation_polls as polls_store
from tests.test_federation_console import ALPHA_PUBLIC_ID, BETA_PUBLIC_ID, PUBLIC_URL, _Client, _db, _isolate, _prepare, _session  # noqa: F401

NOTES_PATH = "/api/federation/notes"
TIMELINE_PATH = "/api/federation/timeline"
LOOKUP_PATH = "/api/federation/lookup"
MEDIA_PATH = "/api/federation/media"
NOW = 1800003000.0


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


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    settings, alpha, beta = _prepare(tmp_path)
    _db(settings, lambda conn: conn.execute("UPDATE accounts SET status='active', username='alice' WHERE id=?", (alpha,)))
    _db(settings, lambda conn: conn.execute("UPDATE accounts SET status='active', username='bob' WHERE id=?", (beta,)))
    monkeypatch.setenv("CLAIRE_FEDIFY_URL", "http://127.0.0.1:8790")
    ensure_service_key(service_key_path(settings.data_dir))
    app = server.create_app(cast(Any, settings), SimpleNamespace(provider=SimpleNamespace(name="stub")))
    raw = TestClient(app, base_url=PUBLIC_URL)
    client = _Client(raw)
    alpha_session = _session(settings, alpha)
    beta_session = _session(settings, beta)
    return SimpleNamespace(settings=settings, raw=raw, client=client, sidecar=_Sidecar(settings), alpha=alpha, beta=beta, alpha_session=alpha_session, beta_session=beta_session)


def test_poll_store_validation_coalescing_and_purge(tmp_path: Path) -> None:
    """Validate poll constraints, inbound vote deduplication, update_note coalescing/throttling, and purge_account cleanup."""
    conn = client_db.connect_client_db(tmp_path / "client.db")
    try:
        assert client_db.stored_client_version(conn) == client_db.CLIENT_SCHEMA_VERSION
        with pytest.raises(polls_store.PollValidationError) as too_few:
            polls_store.validate_outbound_poll({"options": ["Only one"]}, now=NOW)
        assert too_few.value.code == "invalid_poll_options"
        with pytest.raises(polls_store.PollValidationError) as dup:
            polls_store.validate_outbound_poll({"options": ["Go", "Go"]}, now=NOW)
        assert dup.value.code == "invalid_poll_options"
        with pytest.raises(polls_store.PollValidationError) as bad_exp:
            polls_store.validate_outbound_poll({"options": ["Go", "Rust"], "expires_in": 60}, now=NOW)
        assert bad_exp.value.code == "invalid_poll_expiry"

        poll = polls_store.validate_outbound_poll({"options": ["Go", "Rust"], "expires_in": 3600, "multiple": False}, now=NOW)
        note = notes_store.add_note(
            conn,
            account_id=1,
            salt=b"0" * 32,
            taken=lambda _n: False,
            in_reply_to_iri=None,
            audience_iri=None,
            content_text="Pick language",
            content_html="<p>Pick language</p>",
            mentions=[],
            summary=None,
            sensitive=False,
            language="en",
            tags=[],
            now=NOW,
            poll=poll,
        )
        obj_iri = f"{PUBLIC_URL}/ap/objects/{note.public_id}"
        assert polls_store.record_inbound_poll_vote(conn, note=note, object_iri=obj_iri, voter_iri="https://r.example/u/1", option_title="Rust", activity_iri="https://r.example/a/1", now=NOW + 1) == "recorded"
        # Single-choice ignores second distinct choice from the same voter.
        assert polls_store.record_inbound_poll_vote(conn, note=note, object_iri=obj_iri, voter_iri="https://r.example/u/1", option_title="Go", activity_iri="https://r.example/a/2", now=NOW + 2) == "duplicate"
        # Second voter coalesces into the still-pending update_note task.
        assert polls_store.record_inbound_poll_vote(conn, note=note, object_iri=obj_iri, voter_iri="https://r.example/u/2", option_title="Rust", activity_iri="https://r.example/a/3", now=NOW + 3) == "recorded"
        pending_updates = conn.execute("SELECT id, lease_until FROM federation_client_outbox WHERE account_id=1 AND kind='update_note' AND ref_id=? AND status='pending'", (note.public_id,)).fetchall()
        assert len(pending_updates) == 1 and pending_updates[0][1] is None

        # Simulate handoff; next vote inside cooldown delays lease_until instead of flooding.
        client_store.ack_client_task(conn, int(pending_updates[0][0]), result="handed_off", error_code=None, now=NOW + 4)
        assert polls_store.record_inbound_poll_vote(conn, note=note, object_iri=obj_iri, voter_iri="https://r.example/u/3", option_title="Go", activity_iri="https://r.example/a/4", now=NOW + 5) == "recorded"
        delayed = conn.execute("SELECT lease_until FROM federation_client_outbox WHERE account_id=1 AND kind='update_note' AND ref_id=? AND status='pending'", (note.public_id,)).fetchone()
        assert delayed is not None and delayed[0] == pytest.approx(NOW + 4 + polls_store.VOTE_UPDATE_COOLDOWN_SECONDS)

        tally = polls_store.compute_own_poll_tally(conn, note, now=NOW + 5)
        assert tally is not None and tally["voters_count"] == 3 and tally["options"] == [{"title": "Go", "votes_count": 1}, {"title": "Rust", "votes_count": 2}]

        client_db.purge_account(conn, 1)
        assert conn.execute("SELECT COUNT(*) FROM federation_poll_votes WHERE account_id=1").fetchone()[0] == 0
    finally:
        conn.close()


def test_e2e_outbound_and_inbound_poll_lifecycle(env) -> None:
    """Create Question polls, enforce validation/immutability, ingest remote votes, honor blocks/expiry, and emit Contract 1.35 NoteRecord."""
    c, sc, raw = env.client, env.sidecar, env.raw
    headers = {"Cookie": f"claire_session={env.alpha_session}", "Origin": PUBLIC_URL}

    # Upload an image to verify poll_with_media mutual exclusion.
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), (10, 20, 30)).save(buf, format="PNG")
    up = raw.post(MEDIA_PATH, headers=headers, files={"file": ("p.png", buf.getvalue(), "image/png")})
    assert up.status_code == 201
    img_id = up.json()["media"]["id"]

    with_media = c.request("POST", NOTES_PATH, session=env.alpha_session, json={"content": "Bad", "media_ids": [img_id], "poll": {"options": ["A", "B"]}})
    assert with_media.status_code == 400 and with_media.json()["error"] == "poll_with_media"

    # Create multiple-choice poll.
    created = c.request("POST", NOTES_PATH, session=env.alpha_session, json={"content": "Which languages?", "poll": {"options": ["Python", "Rust", "TypeScript"], "expires_in": 3600, "multiple": True}})
    assert created.status_code == 201
    note = created.json()["note"]
    assert note["poll"]["multiple"] is True and [o["title"] for o in note["poll"]["options"]] == ["Python", "Rust", "TypeScript"]

    # Poll is immutable on PATCH.
    patch_poll = c.request("PATCH", f"{NOTES_PATH}/{note['id']}", session=env.alpha_session, json={"poll": {"options": ["X", "Y"]}})
    assert patch_poll.status_code == 400 and patch_poll.json()["error"] == "invalid_request"
    patch_text = c.request("PATCH", f"{NOTES_PATH}/{note['id']}", session=env.alpha_session, json={"content": "Which languages today?"})
    assert patch_text.status_code == 200 and patch_text.json()["note"]["poll"]["options"][1]["title"] == "Rust"

    # Block one voter before inbound vote.
    client = client_db.connect_client_existing(client_db.client_db_path(env.settings.db_file))
    try:
        blocks_store.add_block(client, account_id=env.alpha, target="https://remote.example/users/spammer", now=NOW)
        client.commit()
    finally:
        client.close()

    poll_iri = note["url"]
    blocked_vote = sc.call("POST", "/inbox-events", {
        "event_id": "https://remote.example/act/v0",
        "type": "Create",
        "object_type": "Note",
        "recipient_public_id": str(ALPHA_PUBLIC_ID),
        "actor": {"iri": "https://remote.example/users/spammer", "inbox": "https://remote.example/users/spammer/inbox", "shared_inbox": "https://remote.example/inbox"},
        "object_iri": "https://remote.example/votes/0",
        "target_iri": poll_iri,
        "object_iris": [],
        "report_content": None,
        "vote_option": "Python",
        "verified_by": "http-signature",
    }).json()
    assert blocked_vote["decision"] == "ignored" and blocked_vote["reason"] == "not_an_actor"

    # Multiple-choice accepts 2 distinct options from one voter and ignores unknown option.
    for idx, opt in enumerate(("Python", "Rust", "Rust")):
        res = sc.call("POST", "/inbox-events", {
            "event_id": f"https://remote.example/act/v{idx + 1}",
            "type": "Create",
            "object_type": "Note",
            "recipient_public_id": str(ALPHA_PUBLIC_ID),
            "actor": {"iri": "https://remote.example/users/dan", "inbox": "https://remote.example/users/dan/inbox", "shared_inbox": "https://remote.example/inbox"},
            "object_iri": f"https://remote.example/votes/{idx + 1}",
            "target_iri": poll_iri,
            "object_iris": [],
            "report_content": None,
            "vote_option": opt,
            "verified_by": "http-signature",
        }).json()
        assert res["decision"] == "accepted"

    bad_opt = sc.call("POST", "/inbox-events", {
        "event_id": "https://remote.example/act/v_bad",
        "type": "Create",
        "object_type": "Note",
        "recipient_public_id": str(ALPHA_PUBLIC_ID),
        "actor": {"iri": "https://remote.example/users/erin", "inbox": "https://remote.example/users/erin/inbox", "shared_inbox": "https://remote.example/inbox"},
        "object_iri": "https://remote.example/votes/bad",
        "target_iri": poll_iri,
        "object_iris": [],
        "report_content": None,
        "vote_option": "Cobol",
        "verified_by": "http-signature",
    }).json()
    assert bad_opt["decision"] == "ignored" and bad_opt["reason"] == "no_object"

    rec = sc.call("GET", f"/notes/{note['id']}").json()
    assert rec["poll"]["voters_count"] == 1
    assert rec["poll"]["options"] == [{"title": "Python", "votes_count": 1}, {"title": "Rust", "votes_count": 1}, {"title": "TypeScript", "votes_count": 0}]

    # Deleting the poll note cleans up federation_poll_votes.
    assert c.request("DELETE", f"{NOTES_PATH}/{note['id']}", session=env.alpha_session).status_code == 200
    client = client_db.connect_client_existing(client_db.client_db_path(env.settings.db_file), readonly=True)
    try:
        assert client.execute("SELECT COUNT(*) FROM federation_poll_votes WHERE note_public_id=?", (int(note["id"]),)).fetchone()[0] == 0
    finally:
        client.close()


def test_e2e_timeline_lookup_and_same_server_poll_voting(env, monkeypatch: pytest.MonkeyPatch) -> None:
    """Deliver remote Question into timeline, cast votes via /vote, persist own_votes across Update and Lookup, and verify same-server local votes."""
    c, sc = env.client, env.sidecar
    carol_iri = "https://remote.example/users/carol"
    poll_iri = f"{carol_iri}/questions/42"

    # Non-poll item returns 404 not_a_poll.
    plain_note = c.request("POST", NOTES_PATH, session=env.alpha_session, json={"content": "No poll here"}).json()
    no_poll = c.request("POST", f"{TIMELINE_PATH}/{plain_note['item_id']}/vote", session=env.alpha_session, json={"choices": [0]})
    assert no_poll.status_code == 404 and no_poll.json()["error"] == "not_a_poll"

    # Accept Carol into Alice's following and ingest Question into timeline.
    client = client_db.connect_client_existing(client_db.client_db_path(env.settings.db_file))
    try:
        client.execute("INSERT INTO federation_following (account_id, request, actor_iri, state, created_at, updated_at) VALUES (?, ?, ?, 'accepted', 1, 1)", (env.alpha, carol_iri, carol_iri))
        client.commit()
    finally:
        client.close()

    q_obj = {
        "object_iri": poll_iri,
        "url": poll_iri,
        "type": "Question",
        "author": {"iri": carol_iri, "name": "Carol", "handle": "@carol@remote.example"},
        "name": None,
        "summary": None,
        "sensitive": False,
        "content_html": "<p>Tea or Coffee?</p>",
        "language": "en",
        "published_at": NOW,
        "updated_at": None,
        "attachments": [],
        "context": None,
        "in_reply_to": None,
        "quote": None,
        "quote_authorized": None,
        "poll": {"multiple": False, "options": [{"title": "Tea", "votes_count": 3}, {"title": "Coffee", "votes_count": 5}], "voters_count": 8, "closed_at": time.time() + 3600, "closed": False},
    }
    tl_res = sc.call("POST", "/timeline-events", {
        "event_id": "https://remote.example/act/q42",
        "type": "Create",
        "recipient_public_id": None,
        "public": True,
        "actor": {"iri": carol_iri, "inbox": f"{carol_iri}/inbox", "shared_inbox": "https://remote.example/inbox"},
        "actor_type": "Person",
        "announced_by": None,
        "object_iri": poll_iri,
        "object": q_obj,
        "parents": [],
        "mentioned": [],
        "in_reply_to": None,
        "verified_by": "http-signature",
    }).json()
    assert tl_res["decision"] == "accepted"

    tl = c.request("GET", TIMELINE_PATH, session=env.alpha_session).json()
    item = next(it for it in tl["items"] if it["object_iri"] == poll_iri)
    assert item["poll"]["own_votes"] == [] and item["poll"]["options"][0]["votes_count"] == 3

    # Invalid multi-choice on single-choice poll -> 400 invalid_choices.
    bad_choice = c.request("POST", f"{TIMELINE_PATH}/{item['id']}/vote", session=env.alpha_session, json={"choices": [0, 1]})
    assert bad_choice.status_code == 400 and bad_choice.json()["error"] == "invalid_choices"

    # Valid vote increments count, persists own_votes, and queues "vote" ClientTask.
    voted = c.request("POST", f"{TIMELINE_PATH}/{item['id']}/vote", session=env.alpha_session, json={"choices": [0]})
    assert voted.status_code == 200
    assert voted.json()["poll"]["own_votes"] == [0]
    assert voted.json()["poll"]["options"][0]["votes_count"] == 4
    assert voted.json()["poll"]["voters_count"] == 9

    dup_vote = c.request("POST", f"{TIMELINE_PATH}/{item['id']}/vote", session=env.alpha_session, json={"choices": [1]})
    assert dup_vote.status_code == 400 and dup_vote.json()["error"] == "already_voted"

    tasks = sc.call("GET", "/client-tasks").json()["tasks"]
    vote_tasks = [t for t in tasks if t["kind"] == "vote"]
    assert len(vote_tasks) == 1
    assert vote_tasks[0]["actor_public_id"] == str(ALPHA_PUBLIC_ID) and vote_tasks[0]["target"] == carol_iri and vote_tasks[0]["object_iris"] == [poll_iri] and vote_tasks[0]["content"] == "Tea"

    # Update(Question) updates tallies while preserving own_votes.
    q_obj_updated = {**q_obj, "updated_at": NOW + 60, "poll": {"multiple": False, "options": [{"title": "Tea", "votes_count": 10}, {"title": "Coffee", "votes_count": 7}], "voters_count": 17, "closed_at": time.time() + 3600, "closed": False}}
    assert sc.call("POST", "/timeline-events", {
        "event_id": "https://remote.example/act/q42-upd",
        "type": "Update",
        "recipient_public_id": None,
        "public": True,
        "actor": {"iri": carol_iri, "inbox": f"{carol_iri}/inbox", "shared_inbox": "https://remote.example/inbox"},
        "actor_type": "Person",
        "announced_by": None,
        "object_iri": poll_iri,
        "object": q_obj_updated,
        "parents": [],
        "mentioned": [],
        "in_reply_to": None,
        "verified_by": "http-signature",
    }).json()["decision"] == "accepted"

    detail = c.request("GET", f"{TIMELINE_PATH}/{item['id']}", session=env.alpha_session).json()["item"]
    assert detail["poll"]["options"][0]["votes_count"] == 10 and detail["poll"]["own_votes"] == [0]

    # Lookup post preserves poll + own_votes.
    def _fake_lookup(target: str, actor_public_id: str, *, sidecar_url: str, service_key: bytes, now: float | None = None):
        obj = federation_routes.TimelineObject.model_validate(q_obj_updated)
        return federation_lookup.LookupAnswer(result="object", reason=None, actor=None, object=obj)

    monkeypatch.setattr(federation_lookup, "fetch_lookup", _fake_lookup)
    looked = c.request("POST", LOOKUP_PATH, session=env.alpha_session, json={"target": poll_iri}).json()
    assert looked["poll"]["options"][0]["votes_count"] == 10 and looked["poll"]["own_votes"] == [0]

    # Same-server poll: Bob creates poll, Alice gets it on timeline and votes directly without double counting.
    bob_poll = c.request("POST", NOTES_PATH, session=env.beta_session, json={"content": "Local vote?", "poll": {"options": ["Yes", "No"]}}).json()["note"]
    bob_iri = f"{PUBLIC_URL}/ap/actors/{BETA_PUBLIC_ID}"
    client = client_db.connect_client_existing(client_db.client_db_path(env.settings.db_file))
    try:
        client.execute("INSERT INTO federation_following (account_id, request, actor_iri, state, created_at, updated_at) VALUES (?, ?, ?, 'accepted', 1, 1)", (env.alpha, bob_iri, bob_iri))
        client.commit()
    finally:
        client.close()
    local_q = {
        "object_iri": bob_poll["url"],
        "url": bob_poll["url"],
        "type": "Question",
        "author": {"iri": bob_iri, "name": "bob", "handle": "@bob@claire.example.com"},
        "name": None,
        "summary": None,
        "sensitive": False,
        "content_html": "<p>Local vote?</p>",
        "language": "en",
        "published_at": NOW,
        "updated_at": None,
        "attachments": [],
        "context": None,
        "in_reply_to": None,
        "quote": None,
        "quote_authorized": None,
        "poll": {k: v for k, v in bob_poll["poll"].items() if k != "own_votes"},
    }
    sc.call("POST", "/timeline-events", {
        "event_id": f"{PUBLIC_URL}/act/local-q",
        "type": "Create",
        "recipient_public_id": None,
        "public": True,
        "actor": {"iri": bob_iri, "inbox": f"{bob_iri}/inbox", "shared_inbox": None},
        "actor_type": "Person",
        "announced_by": None,
        "object_iri": bob_poll["url"],
        "object": local_q,
        "parents": [],
        "mentioned": [f"{PUBLIC_URL}/ap/actors/{ALPHA_PUBLIC_ID}"],
        "in_reply_to": None,
        "verified_by": "http-signature",
    })
    alpha_items = c.request("GET", TIMELINE_PATH, session=env.alpha_session).json()["items"]
    bob_item = next(it for it in alpha_items if it["object_iri"] == bob_poll["url"])
    local_voted = c.request("POST", f"{TIMELINE_PATH}/{bob_item['id']}/vote", session=env.alpha_session, json={"choices": [1]})
    assert local_voted.status_code == 200 and local_voted.json()["poll"]["options"][1]["votes_count"] == 1
    bob_rec = sc.call("GET", f"/notes/{bob_poll['id']}").json()
    assert bob_rec["poll"]["options"][1]["votes_count"] == 1
