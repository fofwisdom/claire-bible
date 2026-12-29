"""Tests for the account ingest queue routes (/api/me/job-queue*)."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.testclient import TestClient

from claire.api.accounts_routes import job_queue as ingest_queue
from claire.api.server import create_app
from claire.core.config import Settings
from claire.ingest.active import _MAX_EXPENSIVE_JOBS
from claire.ingest.queue_manager import reset_queue_coordinators
from claire.store import accounts as accounts_store
from claire.store import db as dbm
from claire.store import kb_collab
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.secrets import reset_secret_service
from tests.auth_helpers import ensure_test_account, issue_oauth_token, issue_session_token

PUBLIC_URL = "http://127.0.0.1:8765"


@pytest.fixture(autouse=True)
def _isolate(monkeypatch: pytest.MonkeyPatch):
    for key in list(os.environ):
        if key.startswith("CLAIRE_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CLAIRE_SECRET_KEY", "44" * 32)
    reset_secret_service()
    reset_queue_coordinators()
    yield
    reset_queue_coordinators()
    reset_secret_service()


def _make_world(tmp_path: Path, *, data_lifecycle: str = "purgeable", allow_purge: bool = True) -> SimpleNamespace:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir(parents=True, exist_ok=True)
    settings = Settings(
        _env_file=None,
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN=PUBLIC_URL,
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PLUGINS_DIR=str(plugins_dir),
        CLAIRE_CORS_ALLOWED_ORIGINS="",
        CLAIRE_DATA_LIFECYCLE=data_lifecycle,
        CLAIRE_ALLOW_PURGE=allow_purge,
        CLAIRE_PROVIDER="mock",
    )
    app = create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="mock", embed_model="mock-embed")))
    conn = dbm.connect_existing(settings.db_file)
    try:
        accounts_store.AccountStore(conn).complete_setup(1, username="adminuser", display_name="Admin")
        accounts_store.AccountStore(conn).set_setting("mode", "network", updated_by=1)
    finally:
        conn.close()
    alice_id = ensure_test_account(settings, account_id=2, username="alice", role="member")
    bob_id = ensure_test_account(settings, account_id=3, username="bob", role="member")
    carol_id = ensure_test_account(settings, account_id=4, username="carol", role="member")
    mgr = KnowledgeBaseManager(settings)
    alice_kb = mgr.define_kb("Alice KB", is_personal=True, is_public=False, account_id=alice_id)
    bob_kb = mgr.define_kb("Bob KB", is_personal=True, is_public=False, account_id=bob_id)
    carol_public_kb = mgr.define_kb("Carol Public KB", is_personal=True, is_public=True, account_id=carol_id)
    shared_active_kb = mgr.define_kb("Shared Active", is_personal=False, is_public=True, account_id=1, knowledge_type="real")
    shared_pending_kb = mgr.define_kb("Shared Pending", is_personal=False, is_public=True, account_id=1, knowledge_type="real")
    conn = dbm.connect_existing(settings.db_file)
    try:
        kb_collab.add_membership(conn, kb_id=shared_active_kb.id, account_id=alice_id, role="collaborator", state="active")
        kb_collab.add_membership(conn, kb_id=shared_pending_kb.id, account_id=alice_id, role="collaborator", state="pending")
        conn.commit()
    finally:
        conn.close()
    return SimpleNamespace(
        settings=settings,
        app=app,
        data_dir=data_dir,
        db_file=settings.db_file,
        alice_id=alice_id,
        bob_id=bob_id,
        carol_id=carol_id,
        admin_kb_id=0,
        alice_kb_id=alice_kb.id,
        bob_kb_id=bob_kb.id,
        bob_public_kb_id=carol_public_kb.id,
        shared_active_kb_id=shared_active_kb.id,
        shared_pending_kb_id=shared_pending_kb.id,
        admin_token=issue_session_token(settings, account_id=1, scope="owner"),
        alice_token=issue_session_token(settings, account_id=alice_id, scope="owner"),
        bob_token=issue_session_token(settings, account_id=bob_id, scope="owner"),
        alice_write=issue_oauth_token(settings, account_id=alice_id, scope="write", client_id="iq-write"),
    )


def _session_headers(token: str) -> dict[str, str]:
    return {"Cookie": f"claire_session={token}", "Origin": PUBLIC_URL}


def _write_job_file(data_dir: Path, job_id: str, data: dict[str, Any]) -> None:
    jobs_dir = data_dir / "active_jobs"
    jobs_dir.mkdir(parents=True, exist_ok=True)
    (jobs_dir / f"{job_id}.json").write_text(json.dumps(data), encoding="utf-8")


def _insert_inbox(
    conn,
    *,
    kb_id: int,
    received_at: float,
    source: str = "web",
    kind: str = "url",
    payload: str = "",
    file_name: str | None = None,
    file_ref: str | None = None,
    document_id: str | None = None,
    status: str = "received",
    error: str | None = None,
    last_attempt: float | None = None,
    extraction_mode: str | None = None,
) -> int:
    cur = conn.execute(
        "INSERT INTO raw_inbox (kb_id, received_at, source, kind, payload, file_name, file_ref, document_id, status, error, last_attempt, extraction_mode) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (kb_id, received_at, source, kind, payload, file_name, file_ref, document_id, status, error, last_attempt, extraction_mode),
    )
    return int(cur.lastrowid)


def _insert_doc(conn, *, doc_id: str, kb_id: int, title: str, extraction_status: str = "extracted", hidden: int = 0) -> None:
    conn.execute(
        "INSERT INTO documents (id, kb_id, url, title, fetched_at, raw_text, source_type, extraction_status, hidden) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (doc_id, kb_id, f"https://example.com/{doc_id}", title, time.time(), "Sample raw text", "article", extraction_status, hidden),
    )


def test_ingest_queue_auth_visibility_and_scrubbing(tmp_path: Path) -> None:
    world = _make_world(tmp_path)
    now = time.time()
    conn = dbm.connect_existing(world.db_file)
    try:
        _insert_doc(conn, doc_id="doc-alice-done", kb_id=world.alice_kb_id, title="Alice Resolved Title")
        _insert_doc(conn, doc_id="doc-bob-done", kb_id=world.bob_kb_id, title="Bob Secret Doc")
        _insert_doc(conn, doc_id="doc-bob-public-done", kb_id=world.bob_public_kb_id, title="Bob Public Doc")
        _insert_doc(conn, doc_id="doc-bob-public-hidden", kb_id=world.bob_public_kb_id, title="Bob Hidden Doc", hidden=1)
        _insert_inbox(conn, kb_id=world.alice_kb_id, received_at=now - 50, payload="https://example.com/running", status="received")
        _insert_inbox(conn, kb_id=world.alice_kb_id, received_at=now - 30, payload="https://example.com/q2", status="received")
        _insert_inbox(conn, kb_id=world.alice_kb_id, received_at=now - 40, payload="https://example.com/q1?api_key=supersecret123", status="received")
        _insert_inbox(conn, kb_id=world.alice_kb_id, received_at=now - 25, payload="https://example.com/staged", status="staged", extraction_mode="client")
        _insert_inbox(conn, kb_id=world.alice_kb_id, received_at=now - 20, payload="https://example.com/err", status="error", error="upstream failed sk-testsecret1234567890", last_attempt=now - 10)
        _insert_inbox(conn, kb_id=world.alice_kb_id, received_at=now - 15, payload="https://example.com/done", document_id="doc-alice-done", status="done", last_attempt=now - 5)
        _insert_inbox(conn, kb_id=world.shared_active_kb_id, received_at=now - 18, payload="https://example.com/shared-err", status="failed", error="shared error", last_attempt=now - 8)
        _insert_inbox(conn, kb_id=world.shared_pending_kb_id, received_at=now - 17, payload="https://example.com/pending-kb", status="received")
        _insert_inbox(conn, kb_id=world.bob_kb_id, received_at=now - 16.5, payload="https://example.com/bob-queued-secret", status="received")
        _insert_inbox(conn, kb_id=world.bob_kb_id, received_at=now - 19, payload="https://example.com/bob-err", status="error", error="bob secret err", last_attempt=now - 9)
        _insert_inbox(conn, kb_id=world.bob_kb_id, received_at=now - 16, payload="https://example.com/bob-only", document_id="doc-bob-done", status="done", last_attempt=now - 4)
        _insert_inbox(conn, kb_id=world.bob_public_kb_id, received_at=now - 14, payload="https://example.com/bob-pub", document_id="doc-bob-public-done", status="done", last_attempt=now - 2)
        _insert_inbox(conn, kb_id=world.bob_public_kb_id, received_at=now - 13, payload="https://example.com/bob-hidden", document_id="doc-bob-public-hidden", status="done", last_attempt=now - 1)
        conn.commit()
    finally:
        conn.close()

    _write_job_file(
        world.data_dir,
        "j_alice_run",
        {
            "active": True,
            "job_id": "j_alice_run",
            "kb_id": world.alice_kb_id,
            "payload": "https://example.com/running",
            "title": "Running Alice Job",
            "source": "web",
            "stage": "resolve",
            "msg": "Resolving entities",
            "started_at": now - 5,
            "updated_at": now - 1,
        },
    )
    _write_job_file(
        world.data_dir,
        "j_bob_run",
        {
            "active": True,
            "job_id": "j_bob_run",
            "kb_id": world.bob_kb_id,
            "payload": "https://example.com/bob-run",
            "title": "Running Bob Job",
            "source": "telegram",
            "stage": "extract",
            "msg": "Extracting Bob",
            "started_at": now - 6,
            "updated_at": now - 2,
        },
    )
    _write_job_file(
        world.data_dir,
        "j_alice_done_dup",
        {
            "active": False,
            "job_id": "j_alice_done_dup",
            "kb_id": world.alice_kb_id,
            "payload": "https://example.com/done",
            "doc_id": "doc-alice-done",
            "title": "Alice Resolved Title",
            "source": "web",
            "stage": "done",
            "msg": "Done",
            "started_at": now - 8,
            "updated_at": now - 4,
            "completed_at": now - 4,
        },
    )
    _write_job_file(
        world.data_dir,
        "j_alice_recent_job",
        {
            "active": False,
            "job_id": "j_alice_recent_job",
            "kb_id": world.alice_kb_id,
            "payload": "https://example.com/recent-memory-job",
            "title": "Recent Completed Job",
            "source": "web",
            "stage": "done",
            "msg": "Completed",
            "started_at": now - 7,
            "updated_at": now - 3,
            "completed_at": now - 3,
        },
    )

    with TestClient(world.app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        # Anonymous and non-owner credentials must be rejected.
        assert client.get("/api/me/job-queue").status_code == 404
        assert client.get("/api/me/job-queue", headers={"Authorization": f"Bearer {world.alice_write}"}).status_code == 404
        head_resp = client.head("/api/me/job-queue", headers=_session_headers(world.alice_token))
        assert head_resp.status_code == 200
        assert head_resp.headers["cache-control"] == "no-store"

        # Member Alice sees server-wide running/queued/error/done slots:
        # - own KBs & active shared KBs unmasked (is_mine=True only on own KBs),
        # - other users' public KBs unmasked (excluding hidden docs),
        # - private KBs & hidden docs strictly masked with public owner username preserved.
        resp = client.get("/api/me/job-queue", headers=_session_headers(world.alice_token))
        assert resp.status_code == 200
        assert resp.headers["cache-control"] == "no-store"
        body = resp.json()
        assert body["max_slots"] == _MAX_EXPENSIVE_JOBS == 4
        assert body["busy_slots"] == 2
        assert body["counts"] == {"running": 2, "queued": 4, "staged": 1, "error": 3, "done": 5}
        assert isinstance(body["server_time"], float)

        raw_json = resp.text
        for secret_text in (
            "Running Bob Job",
            "Extracting Bob",
            "bob-run",
            "bob-queued-secret",
            "Bob Secret Doc",
            "doc-bob-done",
            "bob secret err",
            "Bob Hidden Doc",
            "doc-bob-public-hidden",
        ):
            assert secret_text not in raw_json

        items = body["items"]
        running = [it for it in items if it["status"] == "running"]
        assert len(running) == 2
        alice_run = next(it for it in running if not it.get("redacted"))
        bob_masked_run = next(it for it in running if it.get("redacted"))
        assert alice_run["id"] == "j_alice_run"
        assert alice_run["is_mine"] is True
        assert alice_run["owner_username"] == "alice"
        assert alice_run["stage"] == "resolve"
        assert alice_run["stage_index"] == 2
        assert alice_run["order"] is None
        assert bob_masked_run["id"].startswith("masked:")
        assert bob_masked_run["redacted"] is True
        assert bob_masked_run["is_mine"] is False
        assert bob_masked_run["owner_username"] == "bob"
        assert bob_masked_run["kb_id"] is None
        assert bob_masked_run["inbox_id"] is None
        assert bob_masked_run["document_id"] is None
        assert bob_masked_run["doc_url"] is None
        assert bob_masked_run["source"] == "private"
        assert bob_masked_run["msg"] == ""
        assert bob_masked_run["can_retry"] is False
        assert bob_masked_run["can_cancel"] is False
        assert bob_masked_run["can_purge"] is False

        queued = [it for it in items if it["status"] == "queued"]
        assert [it["order"] for it in queued] == [1, 2, 3, 4]
        assert queued[0]["is_mine"] is True
        assert "[REDACTED]" in queued[0]["title"]
        assert "supersecret123" not in queued[0]["title"]
        assert queued[1]["title"] == "https://example.com/q2"
        # shared_pending_kb is a public shared KB (Option A readable, non-member cannot cancel)
        assert queued[2]["redacted"] is False
        assert queued[2]["is_mine"] is False
        assert queued[2]["owner_username"] == "adminuser"
        assert queued[2]["title"] == "https://example.com/pending-kb"
        assert queued[2]["can_cancel"] is False
        # bob_kb is a private personal KB (masked, public owner username preserved)
        assert queued[3]["redacted"] is True
        assert queued[3]["is_mine"] is False
        assert queued[3]["owner_username"] == "bob"
        assert queued[3]["id"].startswith("masked:")
        assert queued[3]["kb_id"] is None
        assert queued[3]["inbox_id"] is None
        assert queued[3]["source"] == "private"
        assert queued[3]["can_cancel"] is False

        staged = [it for it in items if it["status"] == "staged"]
        assert len(staged) == 1
        assert staged[0]["mode"] == "client"
        assert staged[0]["is_mine"] is True
        assert staged[0]["order"] is None

        errors = [it for it in items if it["status"] == "error"]
        assert len(errors) == 3
        alice_err = next(it for it in errors if it["kb_id"] == world.alice_kb_id)
        shared_err = next(it for it in errors if it["kb_id"] == world.shared_active_kb_id)
        bob_masked_err = next(it for it in errors if it.get("redacted"))
        assert "sk-testsecret" not in alice_err["msg"]
        assert "[REDACTED]" in alice_err["msg"]
        assert alice_err["is_mine"] is True
        assert alice_err["can_retry"] is True
        assert shared_err["is_mine"] is False
        assert shared_err["can_retry"] is False
        assert bob_masked_err["owner_username"] == "bob"
        assert bob_masked_err["is_mine"] is False
        assert bob_masked_err["msg"] == ""
        assert bob_masked_err["can_retry"] is False

        done = [it for it in items if it["status"] == "done"]
        assert len(done) == 5
        alice_done = next(it for it in done if it["inbox_id"] is not None and it["kb_id"] == world.alice_kb_id)
        bob_public_done = next(it for it in done if it["kb_id"] == world.bob_public_kb_id and not it.get("redacted"))
        bob_masked_dones = [it for it in done if it.get("redacted")]
        assert alice_done["title"] == "Alice Resolved Title"
        assert alice_done["is_mine"] is True
        assert alice_done["doc_url"].startswith("/silvercord/")
        assert alice_done["can_retry"] is False
        assert bob_public_done["title"] == "Bob Public Doc"
        assert bob_public_done["is_mine"] is False
        assert bob_public_done["owner_username"] == "carol"
        assert bob_public_done["doc_url"].startswith("/silvercord/")
        assert bob_public_done["can_retry"] is False
        assert bob_public_done["can_cancel"] is False
        assert bob_public_done["can_purge"] is False
        assert len(bob_masked_dones) == 2
        assert {it["owner_username"] for it in bob_masked_dones} == {"bob", "carol"}
        assert all(it["is_mine"] is False and it["kb_id"] is None for it in bob_masked_dones)
        assert not any(it["kb_id"] == world.bob_kb_id for it in items)

        # Admin sees all KBs server-wide unmasked, with ownership metadata preserved.
        admin_resp = client.get("/api/me/job-queue", headers=_session_headers(world.admin_token))
        assert admin_resp.status_code == 200
        admin_body = admin_resp.json()
        assert admin_body["busy_slots"] == 2
        assert not any(it.get("redacted") for it in admin_body["items"])
        admin_kb_ids = {it["kb_id"] for it in admin_body["items"]}
        assert {world.alice_kb_id, world.bob_kb_id, world.bob_public_kb_id, world.shared_active_kb_id, world.shared_pending_kb_id}.issubset(admin_kb_ids)
        admin_bob_secret = next(it for it in admin_body["items"] if it["document_id"] == "doc-bob-done")
        assert admin_bob_secret["title"] == "Bob Secret Doc"
        assert admin_bob_secret["is_mine"] is False
        assert admin_bob_secret["owner_username"] == "bob"
        admin_shared_err = next(it for it in admin_body["items"] if it["kb_id"] == world.shared_active_kb_id and it["status"] == "error")
        assert admin_shared_err["is_mine"] is False
        assert admin_shared_err["owner_username"] == "adminuser"
        assert admin_shared_err["can_retry"] is True


def test_ingest_queue_history_cap_and_stage_mapping(tmp_path: Path) -> None:
    world = _make_world(tmp_path)
    now = time.time()
    conn = dbm.connect_existing(world.db_file)
    try:
        for i in range(15):
            _insert_inbox(conn, kb_id=world.alice_kb_id, received_at=now - 100 + i, payload=f"https://example.com/err-{i}", status="error", error=f"err {i}", last_attempt=now - 50 + i)
            _insert_inbox(conn, kb_id=world.alice_kb_id, received_at=now - 100 + i, payload=f"https://example.com/done-{i}", status="done", last_attempt=now - 50 + i)
        conn.commit()
    finally:
        conn.close()

    for idx, stage in enumerate(("init", "extract", "detail", "done")):
        _write_job_file(
            world.data_dir,
            f"j_stage_{idx}",
            {
                "active": True,
                "job_id": f"j_stage_{idx}",
                "kb_id": world.alice_kb_id,
                "payload": f"https://example.com/run-{idx}",
                "title": f"Job {stage}",
                "stage": stage,
                "started_at": now - 10 + idx,
                "updated_at": now - 5 + idx,
            },
        )

    with TestClient(world.app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        resp = client.get("/api/me/job-queue", headers=_session_headers(world.alice_token))
        assert resp.status_code == 200
        body = resp.json()
        assert body["counts"]["error"] == 12
        assert body["counts"]["done"] == 12
        stage_indices = {it["stage"]: it["stage_index"] for it in body["items"] if it["status"] == "running"}
        assert stage_indices == {"init": 0, "extract": 1, "detail": 3, "done": 4}


def test_ingest_queue_retry_auth_conflict_and_background_dispatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = _make_world(tmp_path)
    now = time.time()
    conn = dbm.connect_existing(world.db_file)
    try:
        alice_err_id = _insert_inbox(conn, kb_id=world.alice_kb_id, received_at=now - 30, payload="https://example.com/retry-me", status="error", error="boom")
        alice_done_id = _insert_inbox(conn, kb_id=world.alice_kb_id, received_at=now - 20, payload="https://example.com/done-me", status="done")
        bob_err_id = _insert_inbox(conn, kb_id=world.bob_kb_id, received_at=now - 10, payload="https://example.com/bob-err", status="failed", error="bob boom")
        conn.commit()
    finally:
        conn.close()

    called = threading.Event()
    calls: list[tuple[int, int]] = []

    class _StubService:
        def __init__(self, settings: Any, *, kb_id: int) -> None:
            self.kb_id = kb_id

        def retry_inbox(self, inbox_id: int) -> None:
            calls.append((self.kb_id, inbox_id))
            called.set()

    monkeypatch.setattr(ingest_queue, "IngestService", _StubService)

    with TestClient(world.app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        # Anonymous, bad id, and cross-account retry all hide existence with 404.
        assert client.post(f"/api/me/job-queue/{alice_err_id}/retry").status_code == 404
        assert client.post("/api/me/job-queue/notanint/retry", headers=_session_headers(world.alice_token)).status_code == 404
        assert client.post("/api/me/job-queue/999999/retry", headers=_session_headers(world.alice_token)).status_code == 404
        assert client.post(f"/api/me/job-queue/{bob_err_id}/retry", headers=_session_headers(world.alice_token)).status_code == 404

        # Non-error/failed row returns 409.
        conflict = client.post(f"/api/me/job-queue/{alice_done_id}/retry", headers=_session_headers(world.alice_token))
        assert conflict.status_code == 409
        assert conflict.headers["cache-control"] == "no-store"

        # Valid retry updates DB immediately to received and returns 202.
        ok = client.post(f"/api/me/job-queue/{alice_err_id}/retry", headers=_session_headers(world.alice_token))
        assert ok.status_code == 202
        assert ok.headers["cache-control"] == "no-store"
        assert ok.json() == {"ok": True, "inbox_id": alice_err_id, "status": "queued"}

        assert called.wait(timeout=3.0)
        assert calls == [(world.alice_kb_id, alice_err_id)]

    conn = dbm.connect_existing(world.db_file, readonly=True)
    try:
        row = dbm.get_inbox(conn, alice_err_id, kb_id=dbm.ANY_KB)
        assert row is not None
        assert row["status"] == "received"
        assert row["error"] is None
        assert row["next_retry_at"] is None
    finally:
        conn.close()


def test_ingest_queue_retry_records_error_when_background_task_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = _make_world(tmp_path)
    now = time.time()
    conn = dbm.connect_existing(world.db_file)
    try:
        inbox_id = _insert_inbox(conn, kb_id=world.alice_kb_id, received_at=now - 10, payload="https://example.com/fail-bg", status="failed", error="old error")
        conn.commit()
    finally:
        conn.close()

    failed = threading.Event()

    class _FailingService:
        def __init__(self, settings: Any, *, kb_id: int) -> None:
            self.kb_id = kb_id

        def retry_inbox(self, target_id: int) -> None:
            failed.set()
            raise RuntimeError("background crash sk-secretkey9876543210")

    monkeypatch.setattr(ingest_queue, "IngestService", _FailingService)

    with TestClient(world.app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        resp = client.post(f"/api/me/job-queue/{inbox_id}/retry", headers=_session_headers(world.alice_token))
        assert resp.status_code == 202
        assert failed.wait(timeout=3.0)
        deadline = time.monotonic() + 3.0
        status_now = "received"
        err_now = None
        while time.monotonic() < deadline:
            conn = dbm.connect_existing(world.db_file, readonly=True)
            try:
                row = dbm.get_inbox(conn, inbox_id, kb_id=dbm.ANY_KB)
                assert row is not None
                status_now = str(row["status"])
                err_now = row["error"]
            finally:
                conn.close()
            if status_now == "error":
                break
            time.sleep(0.05)
        assert status_now == "error"
        assert err_now is not None
        assert "sk-secretkey" not in err_now
        assert "[REDACTED]" in err_now


def test_ingest_queue_get_includes_cancel_purge_and_claim_metadata(tmp_path: Path) -> None:
    world = _make_world(tmp_path)
    now = time.time()
    conn = dbm.connect_existing(world.db_file)
    try:
        conn.execute(
            "INSERT INTO documents (id, kb_id, url, title, fetched_at, raw_text, source_type, extraction_status, claim_token, lease_expires_at, claimed_by_client_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("doc-staged-claimed", world.alice_kb_id, "https://example.com/staged-claimed", "Claimed Staged Doc", now, "Raw", "article", "pending", "tok-123", now + 300, "agent-alpha sk-secret1234567890abcd"),
        )
        _insert_doc(conn, doc_id="doc-done-purge", kb_id=world.alice_kb_id, title="Done Doc")
        _insert_inbox(conn, kb_id=world.alice_kb_id, received_at=now - 30, payload="https://example.com/q1", status="received")
        _insert_inbox(conn, kb_id=world.alice_kb_id, received_at=now - 20, payload="https://example.com/staged-claimed", document_id="doc-staged-claimed", status="staged", extraction_mode="client")
        _insert_inbox(conn, kb_id=world.alice_kb_id, received_at=now - 10, payload="https://example.com/done-purge", document_id="doc-done-purge", status="done", last_attempt=now - 5)
        conn.commit()
    finally:
        conn.close()

    _write_job_file(
        world.data_dir,
        "j_cancel_flag",
        {
            "active": True,
            "job_id": "j_cancel_flag",
            "kb_id": world.alice_kb_id,
            "payload": "https://example.com/running-flag",
            "title": "Running With Cancel Flag",
            "stage": "extract",
            "started_at": now - 4,
            "updated_at": now - 1,
        },
    )
    (world.data_dir / "active_jobs" / "j_cancel_flag.cancel.json").write_text(
        json.dumps({"job_id": "j_cancel_flag", "requested_at": now, "tombstone": False, "reason": "queue_running_cancel"}),
        encoding="utf-8",
    )

    with TestClient(world.app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        resp = client.get("/api/me/job-queue", headers=_session_headers(world.alice_token))
        assert resp.status_code == 200
        body = resp.json()
        assert body["purge_allowed"] is True
        by_status = {it["status"]: it for it in body["items"]}
        assert by_status["running"]["can_cancel"] is True
        assert by_status["running"]["cancel_requested"] is True
        assert by_status["queued"]["can_cancel"] is True
        assert by_status["queued"]["can_purge"] is False
        assert by_status["staged"]["can_cancel"] is True
        assert by_status["staged"]["claimed_active"] is True
        assert "sk-secret" not in (by_status["staged"]["claimed_by"] or "")
        assert "[REDACTED]" in (by_status["staged"]["claimed_by"] or "")
        assert by_status["staged"]["lease_expires_at"] > now
        assert by_status["done"]["can_cancel"] is False
        assert by_status["done"]["can_purge"] is True


def test_ingest_queue_cancel_inbox_and_purge_document_flow(tmp_path: Path) -> None:
    world = _make_world(tmp_path)
    now = time.time()
    raw_files_dir = world.data_dir / "raw" / "files"
    raw_files_dir.mkdir(parents=True, exist_ok=True)
    raw_file = raw_files_dir / "queued_upload.txt"
    raw_file.write_text("hello", encoding="utf-8")

    conn = dbm.connect_existing(world.db_file)
    try:
        q_id = _insert_inbox(conn, kb_id=world.alice_kb_id, received_at=now - 50, kind="file", payload="queued_upload.txt", file_ref=str(raw_file), status="received")
        run_id = _insert_inbox(conn, kb_id=world.alice_kb_id, received_at=now - 45, payload="https://example.com/in-flight", status="received")
        err_id = _insert_inbox(conn, kb_id=world.alice_kb_id, received_at=now - 40, kind="url", payload="https://example.com/err-tomb", status="error", error="fail")
        conn.execute(
            "INSERT INTO documents (id, kb_id, url, title, fetched_at, raw_text, source_type, extraction_status, claim_token, lease_expires_at, claimed_by_client_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("doc-staged", world.alice_kb_id, "https://example.com/staged", "Staged Doc", now, "Raw", "article", "pending", "claim-1", now + 300, "agent-1"),
        )
        staged_id = _insert_inbox(conn, kb_id=world.alice_kb_id, received_at=now - 30, payload="https://example.com/staged", document_id="doc-staged", status="staged", extraction_mode="client")
        _insert_doc(conn, doc_id="doc-done", kb_id=world.alice_kb_id, title="Done Doc")
        done_id = _insert_inbox(conn, kb_id=world.alice_kb_id, received_at=now - 20, payload="https://example.com/done", document_id="doc-done", status="done", last_attempt=now - 10)
        bob_id = _insert_inbox(conn, kb_id=world.bob_kb_id, received_at=now - 10, payload="https://example.com/bob", status="received")
        conn.commit()
    finally:
        conn.close()

    _write_job_file(
        world.data_dir,
        "j_inflight",
        {"active": True, "job_id": "j_inflight", "kb_id": world.alice_kb_id, "inbox_id": run_id, "payload": "https://example.com/in-flight", "stage": "extract", "started_at": now - 5, "updated_at": now - 1},
    )

    with TestClient(world.app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        # Auth & existence hiding.
        assert client.post(f"/api/me/job-queue/{q_id}/cancel", json={}).status_code == 404
        assert client.post(f"/api/me/job-queue/{bob_id}/cancel", headers=_session_headers(world.alice_token), json={}).status_code == 404
        assert client.post("/api/me/job-queue/bad/cancel", headers=_session_headers(world.alice_token), json={}).status_code == 404

        # Running match returns 409 item_currently_running.
        conflict_run = client.post(f"/api/me/job-queue/{run_id}/cancel", headers=_session_headers(world.alice_token), json={})
        assert conflict_run.status_code == 409
        assert conflict_run.json()["error"] == "item_currently_running"
        assert conflict_run.json()["job_id"] == "j_inflight"

        # Deactivate j_inflight so staged and done cancel/purge requests test the immediate idle path.
        _write_job_file(
            world.data_dir,
            "j_inflight",
            {"active": False, "job_id": "j_inflight", "kb_id": world.alice_kb_id, "inbox_id": run_id, "payload": "https://example.com/in-flight", "stage": "done", "started_at": now - 5, "updated_at": now - 1, "completed_at": now - 1},
        )

        # Queued dry_run and execute (unlinks safe raw file).
        q_dry = client.post(f"/api/me/job-queue/{q_id}/cancel", headers=_session_headers(world.alice_token), json={"dry_run": True})
        assert q_dry.status_code == 200
        assert q_dry.json()["mode"] == "inbox_cancel"
        assert q_dry.json()["disk_files_count"] == 1
        assert raw_file.exists()

        q_exec = client.post(f"/api/me/job-queue/{q_id}/cancel", headers=_session_headers(world.alice_token), json={})
        assert q_exec.status_code == 200
        assert q_exec.json() == {"ok": True, "action": "cancelled", "inbox_id": q_id, "tombstone": False}
        assert not raw_file.exists()

        # Error cancel with tombstone=True writes purged_tombstones.
        e_exec = client.post(f"/api/me/job-queue/{err_id}/cancel", headers=_session_headers(world.alice_token), json={"tombstone": True})
        assert e_exec.status_code == 200
        assert e_exec.json()["tombstone"] is True

        # Staged with active lease returns 409 unless force=True.
        s_dry = client.post(f"/api/me/job-queue/{staged_id}/cancel", headers=_session_headers(world.alice_token), json={"dry_run": True})
        assert s_dry.status_code == 200
        assert s_dry.json()["mode"] == "staged_cancel"
        assert s_dry.json()["claimed_active"] is True

        s_blocked = client.post(f"/api/me/job-queue/{staged_id}/cancel", headers=_session_headers(world.alice_token), json={})
        assert s_blocked.status_code == 409
        assert s_blocked.json()["error"] == "staged_claim_active"

        s_forced = client.post(f"/api/me/job-queue/{staged_id}/cancel", headers=_session_headers(world.alice_token), json={"force": True, "tombstone": False})
        assert s_forced.status_code == 200
        assert s_forced.json()["action"] == "purged_staged"

        # Done document dry_run and purge.
        d_dry = client.post(f"/api/me/job-queue/{done_id}/cancel", headers=_session_headers(world.alice_token), json={"dry_run": True, "tombstone": True})
        assert d_dry.status_code == 200
        assert d_dry.json()["mode"] == "document_purge"
        assert d_dry.json()["purged_count"] == 1

        d_exec = client.post(f"/api/me/job-queue/{done_id}/cancel", headers=_session_headers(world.alice_token), json={"tombstone": True})
        assert d_exec.status_code == 200
        assert d_exec.json()["action"] == "purged_document"
        assert d_exec.json()["stats"]["purged_count"] == 1

    conn = dbm.connect_existing(world.db_file, readonly=True)
    try:
        assert dbm.get_inbox(conn, q_id, kb_id=dbm.ANY_KB) is None
        assert dbm.get_inbox(conn, err_id, kb_id=dbm.ANY_KB) is None
        assert dbm.get_inbox(conn, staged_id, kb_id=dbm.ANY_KB) is None
        assert dbm.get_inbox(conn, done_id, kb_id=dbm.ANY_KB) is None
        assert conn.execute("SELECT 1 FROM documents WHERE id IN ('doc-staged', 'doc-done')").fetchone() is None
        assert conn.execute("SELECT 1 FROM purged_tombstones WHERE id=?", (f"inbox:{err_id}",)).fetchone() is not None
        assert conn.execute("SELECT 1 FROM purged_tombstones WHERE id='doc-done'").fetchone() is not None
    finally:
        conn.close()


def test_ingest_queue_cancel_and_jobs_cancel_policy_and_running_marker(tmp_path: Path) -> None:
    world = _make_world(tmp_path, data_lifecycle="append-only", allow_purge=False)
    now = time.time()
    conn = dbm.connect_existing(world.db_file)
    try:
        q_id = _insert_inbox(conn, kb_id=world.alice_kb_id, received_at=now - 30, payload="https://example.com/q", status="received")
        _insert_doc(conn, doc_id="doc-readonly-done", kb_id=world.alice_kb_id, title="Protected Doc")
        done_id = _insert_inbox(conn, kb_id=world.alice_kb_id, received_at=now - 20, payload="https://example.com/done", document_id="doc-readonly-done", status="done")
        conn.commit()
    finally:
        conn.close()

    _write_job_file(
        world.data_dir,
        "j_alice_live",
        {"active": True, "job_id": "j_alice_live", "kb_id": world.alice_kb_id, "payload": "https://example.com/live", "stage": "extract", "started_at": now - 5, "updated_at": now - 1},
    )
    _write_job_file(
        world.data_dir,
        "j_alice_finished",
        {"active": False, "job_id": "j_alice_finished", "kb_id": world.alice_kb_id, "doc_id": "doc-readonly-done", "payload": "https://example.com/fin", "stage": "done", "started_at": now - 8, "updated_at": now - 4, "completed_at": now - 4},
    )
    _write_job_file(
        world.data_dir,
        "j_bob_live",
        {"active": True, "job_id": "j_bob_live", "kb_id": world.bob_kb_id, "payload": "https://example.com/bob", "stage": "extract", "started_at": now - 5, "updated_at": now - 1},
    )

    with TestClient(world.app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        # In append_only mode, purge_allowed is False; tombstone/document purges return 403, while tombstone=False queued cancel succeeds.
        assert client.get("/api/me/job-queue", headers=_session_headers(world.alice_token)).json()["purge_allowed"] is False
        assert client.post(f"/api/me/job-queue/{q_id}/cancel", headers=_session_headers(world.alice_token), json={"tombstone": True}).status_code == 403
        assert client.post(f"/api/me/job-queue/{done_id}/cancel", headers=_session_headers(world.alice_token), json={"dry_run": True}).status_code == 403
        assert client.post(f"/api/me/job-queue/{q_id}/cancel", headers=_session_headers(world.alice_token), json={"tombstone": False}).status_code == 200

        # Running job cancel checks auth, bad id, policy, finished 409, and active 202.
        client.cookies.clear()
        assert client.post("/api/me/job-queue/jobs/j_alice_live/cancel", headers={"Origin": PUBLIC_URL}, json={}).status_code == 404
        assert client.post("/api/me/job-queue/jobs/bad.id/cancel", headers=_session_headers(world.alice_token), json={}).status_code == 404
        assert client.post("/api/me/job-queue/jobs/j_missing/cancel", headers=_session_headers(world.alice_token), json={}).status_code == 404
        assert client.post("/api/me/job-queue/jobs/j_bob_live/cancel", headers=_session_headers(world.alice_token), json={}).status_code == 404
        assert client.post("/api/me/job-queue/jobs/j_alice_live/cancel", headers=_session_headers(world.alice_token), json={"tombstone": True}).status_code == 403

        fin_resp = client.post("/api/me/job-queue/jobs/j_alice_finished/cancel", headers=_session_headers(world.alice_token), json={})
        assert fin_resp.status_code == 409
        assert fin_resp.json()["error"] == "job_already_finished"

        ok_resp = client.post("/api/me/job-queue/jobs/j_alice_live/cancel", headers=_session_headers(world.alice_token), json={})
        assert ok_resp.status_code == 202
        assert ok_resp.headers["cache-control"] == "no-store"
        assert ok_resp.json() == {"ok": True, "action": "cancel_requested", "job_id": "j_alice_live", "tombstone": False}
        assert (world.data_dir / "active_jobs" / "j_alice_live.cancel.json").is_file()


def test_ingest_queue_cancel_queues_when_active_job_running_and_drains_after(tmp_path: Path) -> None:
    world = _make_world(tmp_path)
    now = time.time()
    conn = dbm.connect_existing(world.db_file)
    try:
        _insert_doc(conn, doc_id="doc-err-partial", kb_id=world.alice_kb_id, title="Partial Error Doc")
        err_doc_inbox_id = _insert_inbox(conn, kb_id=world.alice_kb_id, received_at=now - 20, payload="https://example.com/err-partial", document_id="doc-err-partial", status="error", error="partial error", last_attempt=now - 10)
        conn.commit()
    finally:
        conn.close()

    _write_job_file(
        world.data_dir,
        "j_other_live",
        {"active": True, "job_id": "j_other_live", "kb_id": world.alice_kb_id, "payload": "https://example.com/other-live", "stage": "extract", "started_at": now - 5, "updated_at": now - 1},
    )
    op_file = world.data_dir / "queue_ops" / f"cancel_{err_doc_inbox_id}.json"

    with TestClient(world.app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        dry_resp = client.post(f"/api/me/job-queue/{err_doc_inbox_id}/cancel", headers=_session_headers(world.alice_token), json={"dry_run": True, "tombstone": False})
        assert dry_resp.status_code == 200
        assert dry_resp.json()["will_queue"] is True

        exec_resp = client.post(f"/api/me/job-queue/{err_doc_inbox_id}/cancel", headers=_session_headers(world.alice_token), json={"tombstone": False})
        assert exec_resp.status_code == 202
        exec_body = exec_resp.json()
        assert exec_body["ok"] is True
        assert exec_body["action"] == "cancel_queued"
        assert exec_body["queued"] is True
        assert op_file.is_file()

        check_conn = dbm.connect_existing(world.db_file, readonly=True)
        try:
            assert dbm.get_document(check_conn, "doc-err-partial", kb_id=world.alice_kb_id) is not None
        finally:
            check_conn.close()

        get_resp = client.get("/api/me/job-queue", headers=_session_headers(world.alice_token))
        assert get_resp.status_code == 200
        queued_item = next(it for it in get_resp.json()["items"] if it["inbox_id"] == err_doc_inbox_id)
        assert queued_item["status"] == "queued"
        assert queued_item["stage"] == "cancelling"
        assert queued_item["cancel_queued"] is True
        assert queued_item["can_cancel"] is False
        assert queued_item["can_retry"] is False

        assert client.post(f"/api/me/job-queue/{err_doc_inbox_id}/retry", headers=_session_headers(world.alice_token)).status_code == 409
        dup_resp = client.post(f"/api/me/job-queue/{err_doc_inbox_id}/cancel", headers=_session_headers(world.alice_token), json={})
        assert dup_resp.status_code == 409
        assert dup_resp.json()["error"] == "cancel_already_queued"

        _write_job_file(
            world.data_dir,
            "j_other_live",
            {"active": False, "job_id": "j_other_live", "kb_id": world.alice_kb_id, "payload": "https://example.com/other-live", "stage": "done", "started_at": now - 5, "updated_at": now - 1, "completed_at": now},
        )
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and op_file.is_file():
            time.sleep(0.05)
        assert not op_file.is_file()

    after_conn = dbm.connect_existing(world.db_file, readonly=True)
    try:
        assert dbm.get_document(after_conn, "doc-err-partial", kb_id=world.alice_kb_id) is None
        assert dbm.get_inbox(after_conn, err_doc_inbox_id, kb_id=dbm.ANY_KB) is None
    finally:
        after_conn.close()


def test_ingest_queue_get_succeeds_readonly_under_concurrent_write_lock(tmp_path: Path) -> None:
    world = _make_world(tmp_path)
    now = time.time()
    conn = dbm.connect_existing(world.db_file)
    try:
        _insert_doc(conn, doc_id="doc-lock-read", kb_id=world.alice_kb_id, title="Readable Under Lock")
        conn.execute("INSERT INTO permalinks (token, kind, kb_id, target, link_access, created_at) VALUES ('locktok123456789', 'document', ?, 'doc-lock-read', 0, ?)", (world.alice_kb_id, now))
        _insert_inbox(conn, kb_id=world.alice_kb_id, received_at=now - 10, payload="https://example.com/lock-read", document_id="doc-lock-read", status="done", last_attempt=now - 5)
        conn.commit()
    finally:
        conn.close()

    lock_conn = dbm.connect_existing(world.db_file)
    try:
        lock_conn.execute("BEGIN IMMEDIATE")
        with TestClient(world.app, base_url=PUBLIC_URL, follow_redirects=False) as client:
            resp = client.get("/api/me/job-queue", headers=_session_headers(world.alice_token))
            assert resp.status_code == 200
            assert any(it["document_id"] == "doc-lock-read" for it in resp.json()["items"])
        lock_conn.commit()
    finally:
        lock_conn.close()


def test_background_document_purge_runs_via_job_queue_and_preserves_tombstone(tmp_path: Path) -> None:
    world = _make_world(tmp_path)
    now = time.time()
    conn = dbm.connect_existing(world.db_file)
    try:
        _insert_doc(conn, doc_id="doc-bg-purge-1", kb_id=world.alice_kb_id, title="Background Purge Doc")
        conn.commit()
    finally:
        conn.close()

    # Keep an active job so the purge stays queued briefly before executing.
    _write_job_file(
        world.data_dir,
        "j_blocker_live",
        {"active": True, "job_id": "j_blocker_live", "kb_id": world.alice_kb_id, "payload": "https://example.com/blocker", "stage": "extract", "started_at": now - 5, "updated_at": now - 1},
    )

    with TestClient(world.app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        dry_resp = client.post(
            "/document/purge",
            headers=_session_headers(world.alice_token),
            json={"target": "doc-bg-purge-1", "dry_run": True, "tombstone": False},
        )
        assert dry_resp.status_code == 200
        assert dry_resp.json()["dry_run"] is True
        assert len(dry_resp.json()["targets"]) == 1

        enq_resp = client.post(
            "/document/purge",
            headers=_session_headers(world.alice_token),
            json={"target": "doc-bg-purge-1", "dry_run": False, "tombstone": False, "background": True},
        )
        assert enq_resp.status_code == 202
        enq_body = enq_resp.json()
        assert enq_body["queued"] is True
        assert enq_body["tombstone"] is False
        purge_job_id = enq_body["job_id"]

        # While the blocker job is active, the purge sits in queued items with job_kind="purge".
        q_resp = client.get("/api/me/job-queue", headers=_session_headers(world.alice_token))
        assert q_resp.status_code == 200
        queued_purge = next((it for it in q_resp.json()["items"] if it["id"] == purge_job_id), None)
        assert queued_purge is not None
        assert queued_purge["status"] == "queued"
        assert queued_purge["job_kind"] == "purge"
        assert queued_purge["purged_document_ids"] == ["doc-bg-purge-1"]

        # Release the blocker job and wait for the queued purge to finish.
        _write_job_file(
            world.data_dir,
            "j_blocker_live",
            {"active": False, "job_id": "j_blocker_live", "kb_id": world.alice_kb_id, "payload": "https://example.com/blocker", "stage": "done", "started_at": now - 5, "updated_at": now - 1, "completed_at": now},
        )
        deadline = time.monotonic() + 5.0
        done_item = None
        while time.monotonic() < deadline:
            poll_resp = client.get("/api/me/job-queue", headers=_session_headers(world.alice_token))
            assert poll_resp.status_code == 200
            done_item = next((it for it in poll_resp.json()["items"] if it["id"] == purge_job_id and it["status"] == "done"), None)
            if done_item is not None:
                break
            time.sleep(0.05)

        assert done_item is not None
        assert done_item["job_kind"] == "purge"
        assert done_item["purged_document_ids"] == ["doc-bg-purge-1"]
        assert done_item["can_purge"] is False

    check_conn = dbm.connect_existing(world.db_file, readonly=True)
    try:
        assert dbm.get_document(check_conn, "doc-bg-purge-1", kb_id=world.alice_kb_id) is None
        assert dbm.is_tombstoned(check_conn, url="https://example.com/doc-bg-purge-1") is False
    finally:
        check_conn.close()


def test_job_queue_preserves_all_job_kinds_without_inbox_dedup(tmp_path: Path) -> None:
    world = _make_world(tmp_path)
    now = time.time()
    conn = dbm.connect_existing(world.db_file)
    try:
        _insert_doc(conn, doc_id="doc-kind-1", kb_id=world.alice_kb_id, title="Kind Test Doc")
        _insert_inbox(conn, kb_id=world.alice_kb_id, received_at=now - 100, payload="https://example.com/doc-kind-1", document_id="doc-kind-1", status="done", last_attempt=now - 90)
        conn.commit()
    finally:
        conn.close()

    _write_job_file(
        world.data_dir,
        "j_reingest_done",
        {"active": False, "kind": "reingest", "job_id": "j_reingest_done", "kb_id": world.alice_kb_id, "doc_id": "doc-kind-1", "title": "Kind Test Doc", "payload": "https://example.com/doc-kind-1", "stage": "done", "started_at": now - 20, "updated_at": now - 15, "completed_at": now - 15},
    )
    _write_job_file(
        world.data_dir,
        "j_regen_live",
        {"active": True, "kind": "regenerate", "job_id": "j_regen_live", "kb_id": world.alice_kb_id, "doc_id": "doc-kind-1", "title": "Kind Test Doc", "payload": "https://example.com/doc-kind-1", "stage": "detail", "started_at": now - 10, "updated_at": now - 5},
    )
    _write_job_file(
        world.data_dir,
        "j_wv_done",
        {"active": False, "kind": "worldview_judgement", "job_id": "j_wv_done", "kb_id": world.alice_kb_id, "doc_id": "doc-kind-1", "title": "Kind Test Doc", "payload": "Kind Test Doc", "stage": "done", "started_at": now - 12, "updated_at": now - 8, "completed_at": now - 8},
    )

    with TestClient(world.app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        resp = client.get("/api/me/job-queue", headers=_session_headers(world.alice_token))
        assert resp.status_code == 200
        by_id = {it["id"]: it for it in resp.json()["items"]}
        assert by_id["j_reingest_done"]["job_kind"] == "reingest"
        assert by_id["j_regen_live"]["job_kind"] == "regenerate"
        assert by_id["j_wv_done"]["job_kind"] == "worldview_judgement"
        assert by_id["j_reingest_done"]["can_purge"] is False
        assert by_id["j_wv_done"]["can_purge"] is False

