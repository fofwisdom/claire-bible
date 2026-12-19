"""`/stats`, `/ingest/active`, and v1 `GET /api/v1/kbs/{kb}` give each requester only the jobs of the requester's account, and the other jobs of the selected knowledge base (without payload and account) only to a requester who sees its hidden documents (security review 2026-12-14, XSS-JS-1).

The job folder is common to all knowledge bases, thus the routes must filter the jobs. The job files are written as JSON, the same way `claire.ingest.active._save_job` writes them.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from claire.api import server
from claire.core import ids
from claire.core.config import Settings
from claire.store import accounts as accounts_store
from claire.store import db as dbm
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.secrets import reset_secret_service
from tests.auth_helpers import issue_session_token

PUBLIC_URL = "http://127.0.0.1:8765"
HOSTILE_TITLE = "<img src=x onerror=alert(1)>"


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch):
    reset_secret_service()
    for key in list(os.environ):
        if key.startswith("CLAIRE_"):
            monkeypatch.delenv(key, raising=False)
    yield
    reset_secret_service()


def _add_account(conn: sqlite3.Connection, account_id: int, username: str, role: str) -> None:
    now = time.time()
    conn.execute(
        "INSERT INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, 'active', ?, 1, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET username=excluded.username, role=excluded.role, updated_at=excluded.updated_at",
        (account_id, (1 << 57) + account_id, username, role, username.capitalize(), now, now),
    )
    conn.commit()


def _add_kb(db_file: Path, *, kb_id: int, seq: int, account_id: int, is_personal: bool) -> None:
    conn = dbm.connect(db_file)
    now = time.time()
    try:
        conn.execute(
            "INSERT INTO knowledge_bases (id, seq, number, label, description, icon, is_personal, is_public, account_id, db_path, default_focus, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, '', '📁', ?, 1, ?, ?, '', ?, ?)",
            (kb_id, seq, (account_id << 56) | seq, "" if is_personal else f"Shared {kb_id}", 1 if is_personal else 0, account_id, str(db_file), now, now),
        )
        conn.commit()
    finally:
        conn.close()


def _write_job(data_dir: Path, *, job_id: str, kb_id: int, account_id: int, payload: str, title: str) -> None:
    jobs_dir = data_dir / "active_jobs"
    jobs_dir.mkdir(parents=True, exist_ok=True)
    now = time.time()
    state = {
        "active": True,
        "job_id": job_id,
        "kind": "ingest",
        "payload": payload,
        "source": "web",
        "kb_id": kb_id,
        "theme_label": title,
        "account_id": account_id,
        "inbox_id": 7,
        "title": title,
        "stage": "extract",
        "stages": ["fetch", "extract", "resolve", "detail", "done"],
        "msg": "working",
        "events": [],
        "counts": {"entities_created": 0, "entities_linked": 0, "relations_added": 0},
        "started_at": now,
        "updated_at": now,
        "completed_at": None,
        "result": None,
    }
    (jobs_dir / f"{job_id}.json").write_text(json.dumps(state), encoding="utf-8")


@pytest.fixture
def env(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    db_file = data_dir / "claire.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    _add_account(conn, 1, "admin", "admin")
    _add_account(conn, 2, "alice", "member")
    _add_account(conn, 3, "bob", "member")
    accounts_store.AccountStore(conn).set_setting("mode", "network", updated_by=1)
    conn.close()

    settings = Settings(CLAIRE_DB_PATH=str(db_file), CLAIRE_PROVIDER="mock", CLAIRE_ENVIRONMENT="development", CLAIRE_FQDN=PUBLIC_URL)
    _add_kb(db_file, kb_id=20, seq=1, account_id=2, is_personal=True)
    _add_kb(db_file, kb_id=30, seq=2, account_id=3, is_personal=True)
    _add_kb(db_file, kb_id=40, seq=3, account_id=1, is_personal=False)
    tm = KnowledgeBaseManager(settings)
    tm.reload()

    _write_job(data_dir, job_id="j_alice_personal", kb_id=20, account_id=2, payload="alice-secret-payload", title=HOSTILE_TITLE)
    _write_job(data_dir, job_id="j_alice_shared", kb_id=40, account_id=2, payload="alice-shared-payload", title="Shared job")
    _write_job(data_dir, job_id="j_bob_personal", kb_id=30, account_id=3, payload="bob-payload", title="Bob job")

    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="mock")))
    return SimpleNamespace(
        client=TestClient(app, base_url=PUBLIC_URL),
        alice_kb=tm.get_kb(20),
        bob_kb=tm.get_kb(30),
        shared_kb=tm.get_kb(40),
        alice=issue_session_token(db_file, account_id=2, scope="owner"),
        bob=issue_session_token(db_file, account_id=3, scope="owner"),
        admin=issue_session_token(db_file, account_id=1, scope="owner"),
    )


def _kb_path(kb) -> str:
    return f"/kb/{ids.format_public_id(kb.number)}"


def _stats(env, kb, token: str | None) -> dict:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    res = env.client.get(f"{_kb_path(kb)}/stats", headers=headers)
    assert res.status_code == 200, res.text
    return res.json()


def _job_ids(body: dict) -> set[str]:
    return {j["job_id"] for j in body["active_jobs"]}


def test_anonymous_reader_of_public_kb_gets_no_jobs(env):
    body = _stats(env, env.alice_kb, None)
    assert body["active_jobs"] == []
    assert body["active_ingest"] is None
    assert body["ingesting"] is False


def test_other_account_does_not_get_jobs_of_a_public_personal_kb(env):
    body = _stats(env, env.alice_kb, env.bob)
    assert _job_ids(body) == {"j_bob_personal"}
    text = json.dumps(body)
    assert HOSTILE_TITLE not in text
    assert "alice-secret-payload" not in text
    assert "alice-shared-payload" not in text


def test_account_gets_its_own_jobs_in_full(env):
    body = _stats(env, env.alice_kb, env.alice)
    assert _job_ids(body) == {"j_alice_personal", "j_alice_shared"}
    jobs = {j["job_id"]: j for j in body["active_jobs"]}
    assert jobs["j_alice_personal"]["payload"] == "alice-secret-payload"
    assert jobs["j_alice_personal"]["account_id"] == 2
    assert body["active_ingest"]["job_id"] == "j_alice_personal"


def test_reviewer_of_shared_kb_gets_its_jobs_without_payload_and_account(env):
    body = _stats(env, env.shared_kb, env.admin)
    assert _job_ids(body) == {"j_alice_shared"}
    job = body["active_jobs"][0]
    assert job["title"] == "Shared job"
    for field in ("payload", "account_id", "inbox_id"):
        assert field not in job
    assert body["active_ingest"]["job_id"] == "j_alice_shared"


def test_non_reviewer_of_shared_kb_gets_only_own_jobs(env):
    body = _stats(env, env.shared_kb, env.bob)
    assert _job_ids(body) == {"j_bob_personal"}


def test_ingest_active_route_uses_the_same_scope(env):
    res = env.client.get(f"{_kb_path(env.alice_kb)}/ingest/active", headers={"Authorization": f"Bearer {env.bob}"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert {j["job_id"] for j in body["active_jobs"]} == {"j_bob_personal"}
    assert "alice-secret-payload" not in json.dumps(body)


def test_v1_kb_detail_gives_only_own_jobs_of_the_kb(env):
    res = env.client.get(f"/api/v1/kbs/{ids.format_public_id(env.alice_kb.number)}", headers={"Authorization": f"Bearer {env.bob}"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert not body.get("active_jobs")
    assert "alice-secret-payload" not in json.dumps(body)
    res_own = env.client.get(f"/api/v1/kbs/{ids.format_public_id(env.alice_kb.number)}", headers={"Authorization": f"Bearer {env.alice}"})
    assert res_own.status_code == 200, res_own.text
    assert [j["job_id"] for j in res_own.json()["active_jobs"]] == ["j_alice_personal"]
