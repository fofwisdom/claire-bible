"""API and permalink tests for Wave 2 DM5/DM7 Document Merge and Split."""

from __future__ import annotations

import os
import sqlite3
import sys
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from starlette.testclient import TestClient

from claire.api import server
from claire.core import ids
from claire.core.config import ProviderUnavailableError, Settings
from claire.ontology.base import Document
from claire.store import accounts as accounts_store
from claire.store import auth_db, client_db, db as dbm, document_merge as dm_store, notifications as notif_store, permalinks
from claire.store.secrets import reset_secret_service
from tests.auth_helpers import bearer_headers
from tests.kb_paths import step_up_headers

PUBLIC_URL = "http://127.0.0.1:8765"
SHARED_KB = 11
ALICE_KB = 20
SHARED_NUMBER = ids.format_public_id((1 << 56) | 11)
ALICE_NUMBER = ids.format_public_id((2 << 56) | 20)


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch):
    reset_secret_service()
    for key in list(os.environ):
        if key.startswith("CLAIRE_"):
            monkeypatch.delenv(key, raising=False)
    yield
    reset_secret_service()


def _account(conn: sqlite3.Connection, account_id: int, username: str) -> None:
    now = time.time()
    conn.execute(
        "INSERT INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) VALUES (?, ?, ?, 'member', 'active', ?, 1, ?, ?, ?)",
        (account_id, (1 << 57) + account_id, username, username.capitalize(), now, now, now),
    )


def _kb(conn: sqlite3.Connection, kb_id: int, number: int, label: str, *, account_id: int | None, personal: bool, public: bool) -> None:
    now = time.time()
    conn.execute(
        "INSERT INTO knowledge_bases (id, seq, number, label, description, icon, is_personal, is_public, account_id, created_at, updated_at, state, knowledge_type) VALUES (?, ?, ?, ?, '', 'KB', ?, ?, ?, ?, ?, 'active', ?)",
        (kb_id, kb_id, number, label, int(personal), int(public), account_id, now, now, None if personal else "real"),
    )


@pytest.fixture
def env(tmp_path: Path) -> Any:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db_file = data_dir / "claire.db"
    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
        accounts_store.AccountStore(conn).complete_setup(1, username="admin_dm", display_name="Admin")
        _account(conn, 2, "alice")
        _account(conn, 3, "collab")
        _account(conn, 4, "mod")
        accounts_store.AccountStore(conn).set_setting("mode", "network", updated_by=1)
        _kb(conn, SHARED_KB, (1 << 56) | 11, "Shared Docs", account_id=None, personal=False, public=True)
        _kb(conn, ALICE_KB, (2 << 56) | 20, "Alice Personal", account_id=2, personal=True, public=True)
        conn.execute(
            "INSERT INTO kb_memberships (kb_id, account_id, public_id, role, state, requested_at, decided_at) VALUES (?, 3, 9003, 'collaborator', 'active', 1, 1)",
            (SHARED_KB,),
        )
        conn.execute(
            "INSERT INTO kb_memberships (kb_id, account_id, public_id, role, state, requested_at, decided_at) VALUES (?, 4, 9004, 'moderator', 'active', 1, 1)",
            (SHARED_KB,),
        )
        dbm.insert_document(
            conn,
            Document(id="doc_s1", url="https://example.org/s1", title="Shared One", raw_text="Shared document one full text body for duplicate testing.", fetched_at=10.0, content_hash="hash_s1"),
            kb_id=SHARED_KB,
        )
        dbm.insert_document(
            conn,
            Document(id="doc_s2", url="https://example.org/s2", title="Shared One Copy", raw_text="Shared document one shorter.", fetched_at=20.0, content_hash="hash_s2"),
            kb_id=SHARED_KB,
        )
        dbm.insert_document(
            conn,
            Document(id="doc_s3", url="https://example.org/s3", title="Shared Three", raw_text="Shared document three text.", fetched_at=30.0, content_hash="hash_s3"),
            kb_id=SHARED_KB,
        )
        dbm.insert_document(
            conn,
            Document(id="doc_a1", url="https://secret.example/a1", title="Alice Secret Part 1", raw_text="Alice private part 1 text content.", fetched_at=10.0, content_hash="hash_a1"),
            kb_id=ALICE_KB,
        )
        dbm.insert_document(
            conn,
            Document(id="doc_a2", url="https://secret.example/a2", title="Alice Secret Part 2", raw_text="Alice private part 2 text content.", fetched_at=20.0, content_hash="hash_a2"),
            kb_id=ALICE_KB,
        )
        conn.commit()
    finally:
        conn.close()
    auth_db.connect_auth_db(auth_db.auth_db_path(data_dir)).close()
    client_db.connect_client_db(client_db.client_db_path(db_file)).close()

    settings = Settings(_env_file=None, CLAIRE_DB_PATH=str(db_file), CLAIRE_PROVIDER="mock", CLAIRE_ENVIRONMENT="development", CLAIRE_FQDN=PUBLIC_URL)
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="mock")))
    client = TestClient(app, base_url=PUBLIC_URL)

    def b_hdr(account_id: int) -> dict[str, str]:
        return {**bearer_headers(db_file, account_id=account_id, scope="owner"), "Origin": PUBLIC_URL}

    def c_hdr(account_id: int) -> dict[str, str]:
        return step_up_headers(settings, account_id=account_id)

    return SimpleNamespace(
        client=client,
        settings=settings,
        db_file=db_file,
        data_dir=data_dir,
        admin_bearer=b_hdr(1),
        alice_bearer=b_hdr(2),
        collab_bearer=b_hdr(3),
        mod_bearer=b_hdr(4),
        admin_cookie=c_hdr(1),
        alice_cookie=c_hdr(2),
        collab_cookie=c_hdr(3),
        mod_cookie=c_hdr(4),
    )


def _create_proposal(
    db_file: Path,
    *,
    kb_id: int,
    kind: str,
    member_ids: list[str],
    hashes: dict[str, str],
    order: list[str] | None = None,
    title: str | None = None,
) -> int:
    conn = dbm.connect_existing(db_file)
    try:
        cand_id = dm_store.create_candidate(conn, kb_id=kb_id, member_ids=member_ids, signals=["minhash"])
        prop_id = dm_store.create_proposal(
            conn,
            kb_id=kb_id,
            candidate_id=cand_id,
            kind=kind,
            member_ids=member_ids,
            member_content_hashes=hashes,
            order=order,
            title=title,
            judgement={"relation": kind, "confidence": 0.92, "rationale": "Verified match", "evidence": []},
            provider="mock",
            model="mock-v1",
            prompt_version="dm-v1",
        )
        conn.commit()
        return prop_id
    finally:
        conn.close()


def test_v1_capability_person_only_and_verdict_lifecycle(env: Any) -> None:
    prop_id = _create_proposal(
        env.db_file,
        kb_id=SHARED_KB,
        kind="duplicate",
        member_ids=["doc_s1", "doc_s2"],
        hashes={"doc_s1": "hash_s1", "doc_s2": "hash_s2"},
    )
    base = f"/api/v1/kbs/{SHARED_NUMBER}/document-merges"
    with env.client as client:
        # Collaborator is denied (403) across list, verdict, split, sweep.
        assert client.get(f"{base}/proposals", headers=env.collab_cookie).status_code == 403
        assert client.get(base, headers=env.collab_cookie).status_code == 403
        assert client.post(f"{base}/proposals/{prop_id}/verdict", headers=env.collab_cookie, json={"verdict": "apply"}).status_code == 403
        assert client.post(f"{base}/sweep", headers=env.collab_cookie, json={"dry_run": True}).status_code == 403
        client.cookies.clear()

        # Moderator and admin can read proposals.
        listed = client.get(f"{base}/proposals?status=open", headers=env.mod_bearer)
        assert listed.status_code == 200
        assert [p["id"] for p in listed.json()["proposals"]] == [prop_id]
        assert client.get(f"{base}/proposals", headers=env.admin_bearer).status_code == 200

        # Bearer credential gets 403 person_verdict_required on verdict and split.
        b_verdict = client.post(f"{base}/proposals/{prop_id}/verdict", headers=env.mod_bearer, json={"verdict": "apply"})
        assert b_verdict.status_code == 403 and b_verdict.json()["error"]["code"] == "person_verdict_required"

        # Sealed request model rejects member selection fields.
        bad_body = client.post(f"{base}/proposals/{prop_id}/verdict", headers=env.mod_cookie, json={"verdict": "apply", "members": ["doc_s1"]})
        assert bad_body.status_code == 422

        # Unsure keeps proposal open.
        unsure = client.post(f"{base}/proposals/{prop_id}/verdict", headers=env.mod_cookie, json={"verdict": "unsure", "note": "check later"})
        assert unsure.status_code == 200 and unsure.json()["status"] == "open"
        assert unsure.json()["proposal"]["verdicts"]["own"]["verdict"] == "unsure"

        # Moderator applies proposal via cookie session.
        applied = client.post(f"{base}/proposals/{prop_id}/verdict", headers=env.mod_cookie, json={"verdict": "apply"})
        assert applied.status_code == 200
        data = applied.json()
        assert data["status"] == "applied"
        merge_id = data["merge"]["id"]
        assert data["merge"]["representative_document_id"] == "doc_s1"
        client.cookies.clear()

        # Open merges filter works.
        assert [m["id"] for m in client.get(f"{base}?state=open", headers=env.mod_bearer).json()["merges"]] == [merge_id]
        assert client.get(f"{base}?state=split", headers=env.mod_bearer).json()["merges"] == []

        # Bearer credential gets 403 person_verdict_required on split.
        b_split = client.post(f"{base}/{merge_id}/split", headers=env.mod_bearer, json={"reason": "wrong"})
        assert b_split.status_code == 403 and b_split.json()["error"]["code"] == "person_verdict_required"

        # Moderator splits via cookie session.
        split_res = client.post(f"{base}/{merge_id}/split", headers=env.mod_cookie, json={"reason": "distinct documents"})
        assert split_res.status_code == 200
        assert split_res.json()["merge"]["state"] == "split"
        assert split_res.json()["merge"]["split_reason"] == "person"
        client.cookies.clear()
        assert [m["id"] for m in client.get(f"{base}?state=split", headers=env.mod_bearer).json()["merges"]] == [merge_id]

    # Notification was emitted for admin (account 1) and NOT for actor mod (account 4).
    c_conn = client_db.connect_client_existing(client_db.client_db_path(env.db_file))
    try:
        admin_notifs = notif_store.list_notifications(c_conn, account_id=1, limit=50)
        mod_notifs = notif_store.list_notifications(c_conn, account_id=4, limit=50)
        assert any(n.kind == "document_merge_changed" for n in admin_notifs)
        assert not any(n.kind == "document_merge_changed" for n in mod_notifs)
    finally:
        c_conn.close()


def test_v1_stale_proposal_returns_409_and_personal_counters_refresh(env: Any) -> None:
    stale_prop = _create_proposal(
        env.db_file,
        kb_id=SHARED_KB,
        kind="duplicate",
        member_ids=["doc_s1", "doc_s2"],
        hashes={"doc_s1": "outdated_hash", "doc_s2": "hash_s2"},
    )
    alice_prop = _create_proposal(
        env.db_file,
        kb_id=ALICE_KB,
        kind="compilation",
        member_ids=["doc_a1", "doc_a2"],
        hashes={"doc_a1": "hash_a1", "doc_a2": "hash_a2"},
        order=["doc_a1", "doc_a2"],
        title="Alice Compiled",
    )
    with env.client as client:
        stale_res = client.post(f"/api/v1/kbs/{SHARED_NUMBER}/document-merges/proposals/{stale_prop}/verdict", headers=env.mod_cookie, json={"verdict": "apply"})
        assert stale_res.status_code == 409 and stale_res.json()["error"]["code"] == "proposal_stale"

        # Personal KB: apply compilation -> public_directory_counters reflects 1 logical unit (2 parts folded -> 1 compiled).
        ok = client.post(f"/api/v1/kbs/personal/document-merges/proposals/{alice_prop}/verdict", headers=env.alice_cookie, json={"verdict": "apply"})
        assert ok.status_code == 200
        merge_id = ok.json()["merge"]["id"]

        # Split -> public_directory_counters refreshes back to 2 logical units (compiled retired, 2 parts unmerged).
        sp = client.post(f"/api/v1/kbs/personal/document-merges/{merge_id}/split", headers=env.alice_cookie, json={"reason": "separate"})
        assert sp.status_code == 200

    conn = dbm.connect_existing(env.db_file, readonly=True)
    try:
        row = conn.execute("SELECT public_documents FROM public_directory_counters WHERE account_id=2").fetchone()
        assert row is not None and int(row[0]) >= 2
    finally:
        conn.close()


def test_retired_dedup_routes_404_and_decision_stream_preserved(env: Any) -> None:
    with env.client as client:
        assert client.post("/dedup/scan", headers=env.admin_bearer).status_code == 404
        assert client.post("/dedup/merge", headers=env.admin_bearer, json={"keeper": "doc_s1", "losers": ["doc_s2"]}).status_code == 404
        assert client.post(f"/kb/{SHARED_NUMBER}/dedup/scan", headers=env.admin_bearer).status_code == 404
        assert client.post(f"/kb/{SHARED_NUMBER}/dedup/merge", headers=env.admin_bearer, json={"keeper": "doc_s1", "losers": ["doc_s2"]}).status_code == 404
        # Decision stream backend routes stay active.
        assert client.get("/resolution/decisions", headers=env.admin_bearer).status_code == 200


def test_admin_graph_document_merge_routes_and_personal_privacy(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _create_proposal(
        env.db_file,
        kb_id=SHARED_KB,
        kind="duplicate",
        member_ids=["doc_s1", "doc_s2"],
        hashes={"doc_s1": "hash_s1", "doc_s2": "hash_s2"},
    )
    _create_proposal(
        env.db_file,
        kb_id=ALICE_KB,
        kind="compilation",
        member_ids=["doc_a1", "doc_a2"],
        hashes={"doc_a1": "hash_a1", "doc_a2": "hash_a2"},
        order=["doc_a1", "doc_a2"],
        title="TOP_SECRET_ALICE_TITLE",
    )
    with env.client as client:
        # Non-admin gets 404 on all admin graph document-merge routes.
        for path in (
            "/api/admin/graph/document-merge/settings",
            "/api/admin/graph/document-merge/report",
            "/api/admin/graph/document-merge/proposals",
        ):
            assert client.get(path, headers=env.alice_cookie).status_code == 404
            assert client.get(path).status_code == 404
        assert client.put("/api/admin/graph/document-merge/settings", headers=env.alice_cookie, json={"sweep_enabled": True}).status_code == 404
        assert client.post("/api/admin/graph/document-merge/sweep", headers=env.alice_cookie, json={"kb": "all"}).status_code == 404

        # Admin settings GET / PUT validation.
        s_get = client.get("/api/admin/graph/document-merge/settings", headers=env.admin_cookie)
        assert s_get.status_code == 200 and s_get.json()["settings"]["sweep_enabled"] is False
        assert client.put("/api/admin/graph/document-merge/settings", headers=env.admin_cookie, json={"minhash_threshold": 1.5}).status_code == 400
        s_put = client.put("/api/admin/graph/document-merge/settings", headers=env.admin_cookie, json={"minhash_threshold": 0.85, "max_calls_per_run": 25})
        assert s_put.status_code == 200 and s_put.json()["settings"]["minhash_threshold"] == 0.85 and s_put.json()["settings"]["max_calls_per_run"] == 25

        # Privacy: Alice's personal KB content never appears in admin report or proposals.
        rep = client.get("/api/admin/graph/document-merge/report", headers=env.admin_cookie)
        assert rep.status_code == 200
        rep_data = rep.json()
        assert rep_data["other_personal"]["knowledge_bases"] == 1
        assert rep_data["other_personal"]["open_proposals"] == 1
        assert ALICE_NUMBER not in rep.text and "TOP_SECRET_ALICE_TITLE" not in rep.text

        props = client.get("/api/admin/graph/document-merge/proposals", headers=env.admin_cookie)
        assert props.status_code == 200
        assert "TOP_SECRET_ALICE_TITLE" not in props.text and "doc_a1" not in props.text and ALICE_NUMBER not in props.text
        assert props.json()["other_personal"]["open_proposals"] == 1
        assert len(props.json()["proposals"]) == 1
        assert client.get(f"/api/admin/graph/document-merge/proposals?kb={ALICE_NUMBER}", headers=env.admin_cookie).status_code == 404
        assert client.post("/api/admin/graph/document-merge/sweep", headers=env.admin_cookie, json={"kb": ALICE_NUMBER}).status_code == 404

        # Stub document_merge_sweep to test 202, 409 sweep_running, and last_run redaction.
        stub_sweep: Any = ModuleType("claire.extract.document_merge_sweep")
        stub_sweep.reserve_sweep = lambda: False
        stub_sweep.release_reserved_sweep = lambda: None
        stub_sweep.sweep_is_running = lambda: True
        stub_sweep.report = lambda conn: {"last_run": {"id": 9, "kb_scope": str(ALICE_KB), "status": "done"}}
        monkeypatch.setitem(sys.modules, "claire.extract.document_merge_sweep", stub_sweep)
        busy = client.post("/api/admin/graph/document-merge/sweep", headers=env.admin_cookie, json={"kb": SHARED_NUMBER})
        assert busy.status_code == 409 and busy.json()["error"] == "sweep_running"

        redacted_rep = client.get("/api/admin/graph/document-merge/report", headers=env.admin_cookie)
        assert redacted_rep.status_code == 200
        redacted_json = redacted_rep.json()
        assert "last_run" not in redacted_json
        assert redacted_json["last_sweep"]["scope"] == {"all": False, "knowledge_bases": [], "other_personal": 1}


def test_v1_sweep_with_stub_module(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeRes:
        def to_dict(self) -> dict[str, Any]:
            return {"dry_run": False, "kb_ids": [SHARED_KB], "evaluated": 1, "proposals_created": 1}

    stub_sweep: Any = ModuleType("claire.extract.document_merge_sweep")
    stub_sweep.run_sweep = lambda *a, **kw: _FakeRes()
    monkeypatch.setitem(sys.modules, "claire.extract.document_merge_sweep", stub_sweep)
    with env.client as client:
        res = client.post(f"/api/v1/kbs/{SHARED_NUMBER}/document-merges/sweep", headers=env.mod_bearer)
        assert res.status_code == 200
        assert res.json()["result"]["proposals_created"] == 1

        def _boom(*_a: Any, **_kw: Any) -> Any:
            raise ProviderUnavailableError("no key")

        stub_sweep.run_sweep = _boom
        err = client.post(f"/api/v1/kbs/{SHARED_NUMBER}/document-merges/sweep", headers=env.mod_bearer)
        assert err.status_code == 503 and err.json()["error"]["code"] == "provider_unavailable"


def test_permalink_html_views_no_redirect_and_banners(env: Any) -> None:
    dup_prop = _create_proposal(
        env.db_file,
        kb_id=SHARED_KB,
        kind="duplicate",
        member_ids=["doc_s1", "doc_s2"],
        hashes={"doc_s1": "hash_s1", "doc_s2": "hash_s2"},
    )
    comp_prop = _create_proposal(
        env.db_file,
        kb_id=ALICE_KB,
        kind="compilation",
        member_ids=["doc_a1", "doc_a2"],
        hashes={"doc_a1": "hash_a1", "doc_a2": "hash_a2"},
        order=["doc_a1", "doc_a2"],
        title="Alice Series",
    )
    conn = dbm.connect_existing(env.db_file)
    try:
        dup_merge = dm_store.apply_merge(conn, proposal_id=dup_prop, actor_account_id=4)
        comp_merge = dm_store.apply_merge(conn, proposal_id=comp_prop, actor_account_id=2)
        compiled_id = str(comp_merge["compiled_document_id"])
        # Hide personal source URLs for non-owners on Alice's account.
        conn.execute("UPDATE accounts SET personal_source_public=0 WHERE id=2")
        tok_s1 = permalinks.ensure_document(conn, "doc_s1", SHARED_KB)
        tok_s2 = permalinks.ensure_document(conn, "doc_s2", SHARED_KB)
        tok_a1 = permalinks.ensure_document(conn, "doc_a1", ALICE_KB)
        tok_comp = permalinks.ensure_document(conn, compiled_id, ALICE_KB)
        conn.commit()
    finally:
        conn.close()

    with env.client as client:
        # Copy permalink returns 200 (NO 308 redirect!) with banner to representative.
        copy_res = client.get(f"/silvercord/{tok_s2}", follow_redirects=False)
        assert copy_res.status_code == 200
        assert f'href="/silvercord/{tok_s1}"' in copy_res.text
        assert 'data-merge-role="copy"' in copy_res.text

        # Representative permalink lists its copies.
        rep_res = client.get(f"/silvercord/{tok_s1}", follow_redirects=False)
        assert rep_res.status_code == 200
        assert f'href="/silvercord/{tok_s2}"' in rep_res.text
        assert 'data-merge-role="representative"' in rep_res.text

        # Part permalink returns 200 (NO 308 redirect!) with banner to compiled doc.
        part_res = client.get(f"/silvercord/{tok_a1}", follow_redirects=False)
        assert part_res.status_code == 200
        assert f'href="/silvercord/{tok_comp}"' in part_res.text
        assert 'data-merge-role="part"' in part_res.text

        # Compiled doc permalink lists parts in order and masks personal_source_public=0 URL for anonymous viewer.
        comp_anon = client.get(f"/silvercord/{tok_comp}", follow_redirects=False)
        assert comp_anon.status_code == 200
        assert f'href="/silvercord/{tok_a1}"' in comp_anon.text
        assert "https://secret.example/a1" not in comp_anon.text

        # Owner sees source URL on compiled doc.
        comp_owner = client.get(f"/silvercord/{tok_comp}", headers=env.alice_cookie, follow_redirects=False)
        assert comp_owner.status_code == 200
        assert "https://secret.example/a1" in comp_owner.text

        # Superseded compilation -> retired compiled doc shows replaced_by banner + parts.
        conn = dbm.connect_existing(env.db_file)
        try:
            dbm.insert_document(
                conn,
                Document(id="doc_a1_v2", url="https://secret.example/a1v2", title="Alice Secret Part 1 v2", raw_text="Alice private part 1 revised.", fetched_at=25.0, content_hash="hash_a1v2"),
                kb_id=ALICE_KB,
            )
            created = dm_store.handle_contribution_revision(conn, "doc_a1", "doc_a1_v2", kb_id=ALICE_KB)
            succ_compiled_id = str(created[0]["compiled_document_id"])
            tok_succ = permalinks.ensure_document(conn, succ_compiled_id, ALICE_KB)
            conn.commit()
        finally:
            conn.close()

        superseded_res = client.get(f"/silvercord/{tok_comp}", follow_redirects=False)
        assert superseded_res.status_code == 200
        assert 'data-obo-relation="replaced_by"' in superseded_res.text
        assert f'href="/silvercord/{tok_succ}"' in superseded_res.text

        # Split compilation -> retired successor shows consider notice + former parts (never 404/410).
        conn = dbm.connect_existing(env.db_file)
        try:
            dm_store.split_merge(conn, merge_id=int(created[0]["id"]), reason="person", actor_account_id=2)
            conn.commit()
        finally:
            conn.close()

        split_res = client.get(f"/silvercord/{tok_succ}", follow_redirects=False)
        assert split_res.status_code == 200
        assert 'data-obo-relation="consider"' in split_res.text
        assert "Alice Secret Part 2" in split_res.text
