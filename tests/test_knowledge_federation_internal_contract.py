"""Contract fixtures of the internal routes of the knowledge federation (the interface between Claire and the sidecar; units KF1 to KF3).

The directory ``tests/fixtures/knowledge_federation/internal/`` has one JSON file for each call, with the keys ``request`` (``method``, ``path``, and ``body`` for a POST), ``status``, and ``response``, as the files of ``tests/fixtures/federation_contract/``. This test makes the calls on a real internal app and fails when an answer is different from its file. The Deno tests of the sidecar (``sidecar/fedify/tests/knowledge_test.ts``) read the same files: the client of the sidecar must accept each answer and must send each request body.

This server is ``https://a.example``; the other server is ``https://b.example`` of the fixtures of unit KF0. When the contract changes, ``write_fixtures()`` writes the files again.

The test also examines the copy of the context document in the sidecar.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pytest

from claire.api.federation_internal import INTERNAL_PREFIX
from claire.federation import known_servers
from claire.federation.knowledge import handlers, journal, remote_documents, remote_kbs, vocabulary
from claire.store.secrets import reset_secret_service
from tests.knowledge_federation_servers import FIXTURES, KfServer, fixture, server_actor

INTERNAL_FIXTURES = FIXTURES / "internal"
SIDECAR_CONTEXT = Path(__file__).parent.parent / "sidecar" / "fedify" / "src" / "claire_context_v1.json"
A_KB_NUMBER = 1846000000000000200
B_SERVER = server_actor("https://b.example")


def calls(tmp_path: Path) -> dict[str, dict[str, Any]]:
    """Make each call of the contract on a new server, in the sequence of a real exchange. Return ``{name: {"request", "status", "response"}}``."""
    a = KfServer(tmp_path, "https://a.example", username="alice_admin")
    a.add_shared_kb(A_KB_NUMBER, "Early computing")
    a.db(lambda conn: known_servers.note_contact(conn, "b.example", source="admin", added_by=1, now=a.now))
    kb = {key: value for key, value in fixture("objects", "knowledge_base").items() if key != "@context"}
    update = fixture("activities", "update_knowledge_base")
    signed = urlencode({"signer": B_SERVER})
    steps: list[tuple[str, str, str, Any]] = [
        # The reads of a known server (unit KF1): NodeInfo and the server actor.
        ("knowledge_server_reads", "GET", "/knowledge-server-reads?limit=5", None),
        ("knowledge_server_read_error", "POST", "/knowledge-server-reads", {"domain": "b.example", "ok": False, "server_actor": None, "software_name": None, "software_version": None, "shared_kb_count": None, "user_count": None, "error": "nodeinfo_unavailable"}),
        ("knowledge_server_read", "POST", "/knowledge-server-reads", {"domain": "b.example", "ok": True, "server_actor": B_SERVER, "software_name": "claire-bible", "software_version": "1.0.0", "shared_kb_count": None, "user_count": 12, "error": None}),
        ("knowledge_server_read_not_known", "POST", "/knowledge-server-reads", {"domain": "c.example", "ok": False, "server_actor": None, "software_name": None, "software_version": None, "shared_kb_count": None, "user_count": None, "error": "nodeinfo_unavailable"}),
        # The read of the ``/kb`` collection of that server (unit KF2).
        ("knowledge_kb_reads", "GET", "/knowledge-kb-reads?limit=5", None),
        ("knowledge_kb_read_batch", "POST", "/knowledge-kb-reads", {"domain": "b.example", "items": [kb], "complete": False, "error": None}),
        ("knowledge_kb_read_complete", "POST", "/knowledge-kb-reads", {"domain": "b.example", "items": [], "complete": True, "error": None}),
        ("knowledge_kb_read_not_due", "POST", "/knowledge-kb-reads", {"domain": "b.example", "items": [], "complete": False, "error": "collection_unavailable"}),
        # The collections of this server for the server actor of B, and for a request without a valid signature.
        ("knowledge_collection_kb", "GET", f"/knowledge-collections/kb?{signed}", None),
        ("knowledge_collection_kb_page", "GET", f"/knowledge-collections/kb?{signed}&page=true", None),
        ("knowledge_collection_themes", "GET", f"/knowledge-collections/themes?{signed}", None),
        ("knowledge_collection_unsigned", "GET", "/knowledge-collections/kb", None),
        # One inbound activity. No handler of the kind is installed, so the row is ``failed`` and stays in the journal.
        ("knowledge_activity", "POST", "/knowledge-activities", {"activity": update, "signer": update["actor"], "verified_by": "http-signature", "recipient": None}),
        ("knowledge_activity_duplicate", "POST", "/knowledge-activities", {"activity": update, "signer": update["actor"], "verified_by": "http-signature", "recipient": None}),
    ]
    out: dict[str, dict[str, Any]] = {}

    def _run(run_steps: list[tuple[str, str, str, Any]]) -> None:
        for name, method, path, body in run_steps:
            response = a.internal(method, path, body)
            request: dict[str, Any] = {"method": method, "path": f"{INTERNAL_PREFIX}{path}"}
            if body is not None:
                request["body"] = body
            out[name] = {"request": request, "status": response.status_code, "response": response.json()}

    _run(steps)
    # Unit KF3. Its handlers are installed only now: the activity of the steps before stays without a handler. The actor document and the keys of a knowledge base actor have no fixture, because each server makes its own keys; the end-to-end test of the unit examines them.
    handlers.install()
    kb_actor = f"https://a.example/ap/kb/{A_KB_NUMBER}"
    follow = vocabulary.build_follow(activity_id=f"{B_SERVER}#follows/1", server_actor=B_SERVER, knowledge_base=kb_actor)
    # A read of the documents collection of the knowledge base of B waits (a reviewer of this server opened it).
    a.db(lambda conn: remote_documents.request_listing(conn, remote_kbs.get_by_iri(conn, kb["id"]), now=a.now))
    documents = kb[vocabulary.DOCUMENTS]
    page = {
        "@context": list(vocabulary.WIRE_CONTEXT),
        "id": f"{documents}?page=true",
        "type": "OrderedCollectionPage",
        "partOf": documents,
        "orderedItems": [{"id": f"{documents}/1846000000000000300", "type": "Article", "name": "Seoul", "url": "https://example.org/seoul", vocabulary.CONTENT_HASH: "ab" * 32, "published": "2026-11-16T00:00:00Z"}],
    }
    _run([
        # The server actor of B follows the knowledge base actor of this server; the ``Accept`` is a task of the outbox.
        ("knowledge_activity_follow", "POST", "/knowledge-activities", {"activity": follow, "signer": B_SERVER, "verified_by": "http-signature", "recipient": kb_actor}),
        ("knowledge_kb_actor_followers", "GET", f"/knowledge-kb-actors/{A_KB_NUMBER}/followers?{signed}", None),
        ("knowledge_kb_actor_documents", "GET", f"/knowledge-kb-actors/{A_KB_NUMBER}/documents?{signed}", None),
        ("knowledge_kb_actor_documents_page", "GET", f"/knowledge-kb-actors/{A_KB_NUMBER}/documents?{signed}&page=true", None),
        ("knowledge_kb_actor_unsigned", "GET", f"/knowledge-kb-actors/{A_KB_NUMBER}/documents", None),
        ("knowledge_outbox_tasks", "GET", "/knowledge-outbox-tasks?limit=10", None),
        ("knowledge_outbox_ack", "POST", "/knowledge-outbox-tasks/1/ack", {"result": "delivered", "error_code": None}),
        ("knowledge_outbox_ack_unknown", "POST", "/knowledge-outbox-tasks/99/ack", {"result": "retry", "error_code": "inbox_unreachable"}),
        # The read of the documents collection of the knowledge base of B, and its answer with one page.
        ("knowledge_remote_reads", "GET", "/knowledge-remote-reads?limit=5", None),
        ("knowledge_remote_read", "POST", "/knowledge-remote-reads", {"id": 1, "document": page, "error": None}),
        ("knowledge_remote_read_unknown", "POST", "/knowledge-remote-reads", {"id": 2, "document": None, "error": "document_unavailable"}),
    ])
    return out


def write_fixtures() -> None:
    """Write the fixture files from the answers of the internal app. Run it only when the contract changes: ``python -c "import tests.test_knowledge_federation_internal_contract as t; t.write_fixtures()"`` with ``CLAIRE_SECRET_KEY`` set."""
    INTERNAL_FIXTURES.mkdir(parents=True, exist_ok=True)
    journal.HANDLERS.clear()
    with tempfile.TemporaryDirectory() as directory:
        for name, value in calls(Path(directory)).items():
            (INTERNAL_FIXTURES / f"{name}.json").write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


@pytest.fixture(autouse=True)
def _isolate(monkeypatch: pytest.MonkeyPatch):
    for key in list(os.environ):
        if key.startswith(("CLAIRE_", "CB_")):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CLAIRE_SECRET_KEY", "66" * 32)
    monkeypatch.setattr(journal, "HANDLERS", {})
    reset_secret_service()
    yield
    reset_secret_service()


def test_each_answer_of_the_internal_app_is_its_fixture(tmp_path: Path) -> None:
    made = calls(tmp_path)
    stored = {path.stem: json.loads(path.read_text(encoding="utf-8")) for path in sorted(INTERNAL_FIXTURES.glob("*.json"))}
    assert set(stored) == set(made)
    for name, value in made.items():
        assert json.loads(json.dumps(value)) == stored[name], name
    # The important answers, so that a wrong fixture file is found here too.
    assert stored["knowledge_kb_read_batch"]["response"] == {"domain": "b.example", "stored": 1, "refused": 0, "refused_code": None, "removed": None}
    assert stored["knowledge_kb_read_complete"]["response"]["removed"] == 0
    assert (stored["knowledge_kb_read_not_due"]["status"], stored["knowledge_collection_unsigned"]["status"], stored["knowledge_server_read_not_known"]["status"]) == (404, 404, 404)
    page = stored["knowledge_collection_kb_page"]["response"]["document"]
    assert [vocabulary.validate_object(item, top_level=False) for item in page["orderedItems"]] == ["knowledge_base"]
    assert stored["knowledge_activity"]["response"] == {"decision": "failed", "reason": "no_handler", "journal_id": 1}
    assert stored["knowledge_activity_duplicate"]["response"] == {"decision": "duplicate", "reason": "failed", "journal_id": 1}
    # Unit KF3.
    assert stored["knowledge_activity_follow"]["response"] == {"decision": "processed", "reason": None, "journal_id": 2}
    assert stored["knowledge_kb_actor_followers"]["response"]["document"]["totalItems"] == 1
    assert (stored["knowledge_kb_actor_unsigned"]["status"], stored["knowledge_outbox_ack_unknown"]["status"], stored["knowledge_remote_read_unknown"]["status"]) == (404, 404, 404)
    (task,) = stored["knowledge_outbox_tasks"]["response"]["tasks"]
    assert (task["kind"], task["signer"], task["recipient"], vocabulary.validate_activity(task["activity"])) == ("accept_follow", str(A_KB_NUMBER), B_SERVER, "accept_follow")
    assert stored["knowledge_outbox_ack"]["response"] == {"id": 1, "status": "delivered"}
    assert stored["knowledge_remote_reads"]["response"] == {"reads": [{"id": 1, "url": "https://b.example/ap/kb/1846000000000000100/documents"}]}
    assert stored["knowledge_remote_read"]["response"] == {"id": 1, "status": "done", "error_code": None}


def test_the_sidecar_has_a_copy_of_the_context_document() -> None:
    """The sidecar gives the context document to the document loaders of Fedify from this file, so that it never comes from the network (design Section 9.1 rule 2)."""
    assert SIDECAR_CONTEXT.read_text(encoding="utf-8") == vocabulary.context_json()
    # Version 2 (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.5): the sidecar has its copy for the rendition objects.
    assert SIDECAR_CONTEXT.with_name("claire_context_v2.json").read_text(encoding="utf-8") == vocabulary.context_json_v2()
    # Version 3 (WORLDVIEW_ISOLATION_AND_CONTAMINATION_CONTROL_DESIGN.md Section 4.3): the sidecar has its copy for basedOn and temporal/fact terms.
    assert SIDECAR_CONTEXT.with_name("claire_context_v3.json").read_text(encoding="utf-8") == vocabulary.context_json_v3()


def test_a_read_of_a_server_of_other_software_has_no_server_actor_and_gives_the_number_of_users(tmp_path: Path) -> None:
    """Contract 1.29 (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 6.4): the sidecar reads the server actor only of a Claire server. A good read of another server has no server actor and is not a Claire server; a read of a Claire server without a server actor is not valid."""
    a = KfServer(tmp_path, "https://a.example", username="alice_admin")
    a.db(lambda conn: known_servers.note_contact(conn, "mastodon.example", source="admin", added_by=1, now=a.now))
    other = {"domain": "mastodon.example", "ok": True, "server_actor": None, "software_name": "mastodon", "software_version": "4.5.0", "shared_kb_count": None, "user_count": 1234, "error": None}
    assert a.internal("POST", "/knowledge-server-reads", other).json() == {"domain": "mastodon.example", "recorded": True}
    server = a.db(lambda conn: known_servers.get_server(conn, "mastodon.example"))
    assert (server.software_name, server.user_count, server.server_actor_iri, known_servers.is_claire(server)) == ("mastodon", 1234, None, False)
    assert a.internal("POST", "/knowledge-server-reads", {**other, "software_name": known_servers.CLAIRE_SOFTWARE_NAME}).status_code == 400
    assert a.internal("POST", "/knowledge-server-reads", {**other, "ok": False, "software_name": None, "software_version": None, "error": "nodeinfo_unavailable"}).status_code == 400


def test_drop_gone_kb_actor_keys_preserves_scriptorium_and_agent_slots(tmp_path: Path) -> None:
    """``kb_actor_key_numbers`` only returns Shared KB slots (``<= -(1 << 56)``) so ``_drop_gone_kb_actor_keys`` never deletes ``@scriptorium`` (-1) or agent key slots."""
    from claire.store import actor_keys, auth_db
    from claire.store.secrets import get_secret_service

    a = KfServer(tmp_path, "https://a.example", username="alice_admin")
    a.add_shared_kb(A_KB_NUMBER, "Early computing")
    gone_kb_number = 1846000000000000999
    agent_slot = -42
    min_agent_slot = actor_keys.MIN_AGENT_KEY_SLOT
    secret = get_secret_service(a.settings.data_dir / "auth" / "master.key")
    auth = auth_db.connect_auth_db(auth_db.auth_db_path(a.settings.data_dir))
    try:
        actor_keys.ensure_scriptorium_actor_keys(auth, secret, now=a.now)
        actor_keys.ensure_agent_actor_keys(auth, agent_slot, secret, now=a.now)
        actor_keys.ensure_agent_actor_keys(auth, min_agent_slot, secret, now=a.now)
        actor_keys.ensure_kb_actor_keys(auth, A_KB_NUMBER, secret, now=a.now)
        actor_keys.ensure_kb_actor_keys(auth, gone_kb_number, secret, now=a.now)
        assert actor_keys.kb_actor_key_numbers(auth) == [A_KB_NUMBER, gone_kb_number]
    finally:
        auth.close()

    # Leasing knowledge-outbox-tasks invokes _drop_gone_kb_actor_keys.
    resp = a.internal("GET", "/knowledge-outbox-tasks?limit=10")
    assert resp.status_code == 200

    auth = auth_db.connect_auth_db(auth_db.auth_db_path(a.settings.data_dir))
    try:
        assert len(actor_keys.load_scriptorium_actor_keys(auth, secret)) == 2
        assert len(actor_keys.load_agent_actor_keys(auth, agent_slot, secret)) == 2
        assert len(actor_keys.load_agent_actor_keys(auth, min_agent_slot, secret)) == 2
        assert len(actor_keys.load_kb_actor_keys(auth, A_KB_NUMBER, secret)) == 2
        assert actor_keys.load_kb_actor_keys(auth, gone_kb_number, secret) == []
    finally:
        auth.close()
