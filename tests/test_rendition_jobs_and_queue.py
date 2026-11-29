"""Integration and contract tests for rendition_jobs, async renditions, DB lock telemetry, and support bundles."""

from __future__ import annotations

import json
import os
import tarfile
import time
from pathlib import Path
from typing import Any

import pytest
from compression import zstd
from starlette.testclient import TestClient

from claire.accounts import server_tier
from claire.accounts.provider_policy import ProviderContext
from claire.api import server
from claire.core.config import Settings
from claire.extract.provider import FeatureRoutedProvider, telemetry_document_scope
from claire.ingest.queue_manager import reset_queue_coordinators
from claire.ingest.service import IngestService
from claire.ontology.base import Document
from claire.ops.account_support_bundle import create_account_support_bundle
from claire.ops.support_bundle import create_support_bundle
from claire.store import accounts as accounts_store
from claire.store import auth_db
from claire.store import db as dbm
from claire.store import document_renditions as renditions_store
from claire.store import provider_keys
from claire.store import rendition_jobs as rj_store
from claire.store import telemetry as telemetry_store
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.secrets import reset_secret_service
from tests.auth_helpers import ensure_test_account, issue_session_token

PUBLIC_URL = "http://127.0.0.1:8765"


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch):
    for key in list(os.environ):
        if key.startswith("CLAIRE_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CLAIRE_SECRET_KEY", "55" * 32)
    reset_secret_service()
    reset_queue_coordinators()
    yield
    reset_queue_coordinators()
    reset_secret_service()


def _make_settings(tmp_path: Path) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        _env_file=None,
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN=PUBLIC_URL,
        CLAIRE_DATA_LIFECYCLE="purgeable",
    )


def _setup_owner(s: Settings) -> tuple[str, int]:
    app = server.create_app(s)
    assert app is not None
    conn = dbm.connect_existing(Path(s.db_file))
    try:
        acct = accounts_store.AccountStore(conn)
        admin = acct.admin()
        if admin.status == "setup_required":
            acct.complete_setup(admin.id, username="adminuser", display_name="Admin")
        acct.set_setting("mode", "network", updated_by=admin.id)
        kbs = KnowledgeBaseManager(s).list_kbs()
        personal_kbs = [kb for kb in kbs if kb.account_id is not None and int(kb.account_id) == int(admin.id) and kb.is_personal]
        kb_id = int(personal_kbs[0].id) if personal_kbs else 0
    finally:
        conn.close()
    token = issue_session_token(s, account_id=1, scope="owner")
    return token, kb_id


def _read_tar_json(bundle_path: Path, member_suffix: str) -> Any:
    with open(bundle_path, "rb") as raw_in:
        with zstd.ZstdFile(raw_in, "rb") as decompressed:
            with tarfile.open(fileobj=decompressed, mode="r|*") as tar:
                for member in tar:
                    if member.name.endswith(member_suffix):
                        fobj = tar.extractfile(member)
                        assert fobj is not None
                        return json.loads(fobj.read().decode("utf-8"))
    raise AssertionError(f"Missing bundle member ending with {member_suffix}")


def test_schema_v59_migration_from_v58_and_rendition_job_lifecycle(tmp_path: Path) -> None:
    s = _make_settings(tmp_path)
    conn = dbm.connect(s.db_file)
    try:
        dbm.init_db(conn)
        assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION >= 59
        # Simulate an unmigrated v58 database without rendition_jobs.
        conn.execute("DROP TABLE rendition_jobs")
        conn.execute("UPDATE meta SET value='58' WHERE key='schema_version'")
        conn.commit()
    finally:
        conn.close()

    conn = dbm.connect(s.db_file)
    try:
        dbm.init_db(conn)
        assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION >= 59
        assert rj_store._table_exists(conn) is True

        conn.execute(
            "INSERT INTO raw_inbox (kb_id, source, kind, payload, received_at, status) VALUES (0, 'web', 'note', 'hello', 100.0, 'received')"
        )
        inbox_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
        ids = rj_store.create_waiting_jobs(
            conn,
            kb_id=0,
            parent_inbox_id=inbox_id,
            templates=["concise", "academic"],
            effort="medium",
            source="web",
        )
        assert len(ids) == 2
        jobs = rj_store.list_jobs_by_parent(conn, kb_id=0, parent_inbox_id=inbox_id)
        assert [j.status for j in jobs] == ["waiting_parent", "waiting_parent"]

        dbm.insert_document(
            conn,
            Document(id="doc_rj_1", title="Doc 1", source_type="note", raw_text="Body text"),
            kb_id=0,
        )
        promoted_ids, existing_tpls = rj_store.promote_parent_jobs(conn, kb_id=0, parent_inbox_id=inbox_id, document_id="doc_rj_1")
        assert len(promoted_ids) == 2 and existing_tpls == []
        promoted_jobs = [rj_store.get_job(conn, jid) for jid in promoted_ids]
        assert all(j is not None and j.status == "queued" and j.document_id == "doc_rj_1" for j in promoted_jobs)

        concise_id = promoted_ids[0]
        rj_store.mark_running(conn, concise_id)
        running_job = rj_store.get_job(conn, concise_id)
        assert running_job is not None
        assert running_job.status == "running"

        rj_store.mark_error(conn, concise_id, "provider failed sk-testsecret1234567890")
        err_job = rj_store.get_job(conn, concise_id)
        assert err_job is not None and err_job.status == "error"
        assert err_job.error is not None
        assert "sk-testsecret1234567890" not in err_job.error

        assert rj_store.requeue_for_retry(conn, concise_id) is True
        retried = rj_store.get_job(conn, concise_id)
        assert retried is not None and retried.status == "queued" and not retried.error

        rj_store.mark_done(conn, concise_id)
        done_job = rj_store.get_job(conn, concise_id)
        assert done_job is not None
        assert done_job.status == "done"

        # Stale running recovery + waiting cancellation.
        academic_id = promoted_ids[1]
        conn.execute(
            "UPDATE rendition_jobs SET status='running', started_at=?, updated_at=? WHERE id=?",
            (time.time() - 3600, time.time() - 3600, academic_id),
        )
        conn.commit()
        recovered = rj_store.recover_stale_running(conn, active_rendition_job_ids=set())
        assert recovered >= 1
        recovered_job = rj_store.get_job(conn, academic_id)
        assert recovered_job is not None and recovered_job.status == "error" and recovered_job.error == "interrupted_by_restart"

        conn.execute(
            "INSERT INTO raw_inbox (kb_id, source, kind, payload, received_at, status) VALUES (0, 'web', 'note', 'cancel parent', 101.0, 'received')"
        )
        inbox_id2 = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
        wait_ids = rj_store.create_waiting_jobs(conn, kb_id=0, parent_inbox_id=inbox_id2, templates=["concise"])
        assert len(wait_ids) == 1
        cancelled_count = rj_store.cancel_parent_waiting_jobs(conn, kb_id=0, parent_inbox_id=inbox_id2)
        assert cancelled_count == 1
        cancelled_job = rj_store.get_job(conn, wait_ids[0])
        assert cancelled_job is not None
        assert cancelled_job.status == "cancelled"
    finally:
        conn.close()


def test_ingest_stream_async_rendition_error_retry_and_cancel_without_purging_doc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = _make_settings(tmp_path)
    owner_token, kb_id = _setup_owner(s)
    app = server.create_app(s)

    import claire.ingest.pipeline as pipeline_mod

    fail_state = {"fail_concise": True}
    orig_render = pipeline_mod.render_additional_rendition

    def _mock_render(*args: Any, **kwargs: Any) -> bool:
        template = kwargs.get("template")
        out_error = kwargs.get("out_error")
        if fail_state["fail_concise"] and template == "concise":
            if out_error is not None:
                out_error.append("concise upstream timeout sk-testsecret1234567890")
            return False
        return orig_render(*args, **kwargs)

    monkeypatch.setattr(pipeline_mod, "render_additional_rendition", _mock_render)

    with TestClient(app, base_url=PUBLIC_URL) as client:
        resp = client.post(
            "/ingest-stream",
            json={
                "payload": "Async rendition integration note with enough words for mock extraction.",
                "extraction_mode": "provider",
                "renditions": ["concise", "academic"],
            },
            headers={"Cookie": f"claire_session={owner_token}", "Origin": PUBLIC_URL},
        )
        assert resp.status_code == 200
        events = [json.loads(line) for line in resp.text.strip().splitlines() if line.strip()]
        done_ev = next(ev for ev in events if ev.get("done"))
        result = done_ev["result"]
        doc_id = result["document_id"]
        assert doc_id
        assert [r["template"] for r in result["renditions"]] == ["concise", "academic"]
        assert all(r["state"] == "queued" for r in result["renditions"])

        # Wait for background rendition worker to finish both jobs.
        deadline = time.monotonic() + 8.0
        concise_item = None
        academic_item = None
        while time.monotonic() < deadline:
            q_resp = client.get("/api/me/ingest-queue", headers={"Cookie": f"claire_session={owner_token}"})
            assert q_resp.status_code == 200
            items = q_resp.json()["items"]
            concise_item = next((it for it in items if it.get("job_kind") == "rendition" and it.get("template") == "concise"), None)
            academic_item = next((it for it in items if it.get("job_kind") == "rendition" and it.get("template") == "academic"), None)
            if (
                concise_item is not None
                and academic_item is not None
                and concise_item["status"] == "error"
                and academic_item["status"] == "done"
            ):
                break
            time.sleep(0.05)

        assert concise_item is not None and concise_item["status"] == "error"
        assert concise_item["can_retry"] is True
        assert concise_item["can_cancel"] is True
        assert "sk-testsecret1234567890" not in concise_item["msg"]
        assert "timeout" in concise_item["msg"]
        assert academic_item is not None and academic_item["status"] == "done"
        assert academic_item["can_purge"] is False

        # Cancel-and-purge must NOT exist for rendition jobs; cancelling academic or concise keeps parent doc alive.
        fail_state["fail_concise"] = False
        rj_id = int(concise_item["rendition_job_id"])
        retry_resp = client.post(
            f"/api/me/ingest-queue/renditions/{rj_id}/retry",
            headers={"Cookie": f"claire_session={owner_token}", "Origin": PUBLIC_URL},
        )
        assert retry_resp.status_code == 202

        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            conn = dbm.connect_existing(Path(s.db_file), readonly=True)
            try:
                job = rj_store.get_job(conn, rj_id)
                if job is not None and job.status == "done":
                    break
            finally:
                conn.close()
            time.sleep(0.05)

        conn = dbm.connect_existing(Path(s.db_file), readonly=True)
        try:
            job = rj_store.get_job(conn, rj_id)
            assert job is not None and job.status == "done"
            stored_tpls = {r.template for r in renditions_store.list_renditions(conn, doc_id, kb_id)}
            assert {"standard", "concise", "academic"}.issubset(stored_tpls)
        finally:
            conn.close()

        # Enqueue an extra queued rendition job directly and cancel it via queue endpoint -> parent doc remains intact.
        conn = dbm.connect_existing(Path(s.db_file))
        try:
            cancel_job_id, _ = rj_store.create_or_get_queued_job(
                conn, kb_id=kb_id, document_id=doc_id, template="concise", source="web"
            )
            conn.commit()
        finally:
            conn.close()

        cancel_resp = client.post(
            f"/api/me/ingest-queue/renditions/{cancel_job_id}/cancel",
            headers={"Cookie": f"claire_session={owner_token}", "Origin": PUBLIC_URL},
        )
        assert cancel_resp.status_code == 200
        assert cancel_resp.json()["ok"] is True

        conn = dbm.connect_existing(Path(s.db_file), readonly=True)
        try:
            doc_row = dbm.get_document(conn, doc_id, kb_id=kb_id)
            assert doc_row is not None
            c_job = rj_store.get_job(conn, cancel_job_id)
            assert c_job is not None and c_job.status == "cancelled"
        finally:
            conn.close()


def test_retry_inbox_promotes_waiting_rendition_jobs(tmp_path: Path) -> None:
    s = _make_settings(tmp_path)
    _setup_owner(s)
    svc = IngestService(s, kb_id=0)
    conn = dbm.connect(s.db_file)
    try:
        dbm.init_db(conn)
        inbox_id = dbm.log_inbox(conn, source="web", payload="Retry inbox note with concise rendition", kind="note", kb_id=0)
        dbm.update_inbox(conn, inbox_id, status="error", error="transient fetch failure", kb_id=0)
        rj_ids = rj_store.create_waiting_jobs(conn, kb_id=0, parent_inbox_id=inbox_id, templates=["concise"], source="web")
        conn.commit()
    finally:
        conn.close()

    report = svc.retry_inbox(inbox_id)
    assert report.error is None
    assert report.document_id

    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        conn = dbm.connect_existing(Path(s.db_file), readonly=True)
        try:
            job = rj_store.get_job(conn, rj_ids[0])
            if job is not None and job.status == "done":
                break
        finally:
            conn.close()
        time.sleep(0.05)

    conn = dbm.connect_existing(Path(s.db_file), readonly=True)
    try:
        job = rj_store.get_job(conn, rj_ids[0])
        assert job is not None and job.document_id == report.document_id and job.status == "done"
        tpls = {r.template for r in renditions_store.list_renditions(conn, str(report.document_id), 0)}
        assert "concise" in tpls
    finally:
        conn.close()


def test_db_lock_telemetry_admin_server_and_provider_observability_and_bundles(tmp_path: Path) -> None:
    s = _make_settings(tmp_path)
    owner_token, admin_kb_id = _setup_owner(s)
    now = time.time()

    # 1. Verify DB lock health thresholds and Admin Server rendering/JSON.
    assert telemetry_store.summarize_db_lock_health(s.data_dir, now=now)["status"] == "healthy"
    for idx in range(5):
        telemetry_store.record_db_lock_event(
            s.data_dir,
            db_name="claire.db",
            operation=f"write_{idx}",
            outcome="retried_ok",
            attempts=2,
            wait_ms=120,
            timestamp=now - 10 + idx,
        )
    assert telemetry_store.summarize_db_lock_health(s.data_dir, now=now)["status"] == "watch"

    for idx in range(3):
        telemetry_store.record_db_lock_event(
            s.data_dir,
            db_name="claire.db",
            operation=f"insert_doc_{idx}",
            outcome="lock_failed",
            attempts=5,
            wait_ms=1800,
            error_message="database is locked",
            timestamp=now - 3 + idx,
        )
    health = telemetry_store.summarize_db_lock_health(s.data_dir, now=now)
    assert health["status"] == "action_recommended"
    assert health["metrics"]["failures_24h"] == 3

    app = server.create_app(s)
    with TestClient(app, base_url=PUBLIC_URL) as client:
        page_resp = client.get("/admin/server", headers={"Cookie": f"claire_session={owner_token}", "Accept-Language": "ko"})
        assert page_resp.status_code == 200
        assert 'id="server-db-health"' in page_resp.text
        assert 'data-db-lock-status="action_recommended"' in page_resp.text
        assert "database is locked" in page_resp.text

        api_resp = client.get("/api/admin/server", headers={"Cookie": f"claire_session={owner_token}"})
        assert api_resp.status_code == 200
        api_json = api_resp.json()
        assert api_json["db_lock_health"]["status"] == "action_recommended"
        assert api_json["db_lock_health"]["metrics"]["retries_24h"] == 5
        assert api_json["db_lock_health"]["live_queue"]["max_slots"] == 4

    # 2. Verify server_tier.record_usage touches provider_keys.last_used_at for BYOK even with 0 tokens.
    auth_path = auth_db.auth_db_path(Path(s.data_dir))
    alice_id = int(ensure_test_account(s, username="byok_user", display_name="BYOK User"))

    aconn = auth_db.connect_auth_db(auth_path)
    try:
        provider_keys.put_key(aconn, account_id=alice_id, provider="gemini", api_key="AIzaDummyByokTestKey00001", status="active", now=now - 100)
        before_meta = provider_keys.get_key_meta(aconn, account_id=alice_id)[0]
        assert before_meta.last_used_at is None
    finally:
        aconn.close()

    ctx = ProviderContext(
        account_id=alice_id,
        is_admin=False,
        source="byok",
        provider="gemini",
        model="gemini-2.5-flash",
        embed_model="gemini-embedding-001",
        effort="medium",
        credential_key="byok:test",
    )
    server_tier.record_usage(ctx, auth_db_path=auth_path, tokens_in=0, tokens_out=0, now=now)

    aconn = auth_db.connect_auth_db(auth_path)
    try:
        after_meta = provider_keys.get_key_meta(aconn, account_id=alice_id)[0]
        assert after_meta.last_used_at == pytest.approx(now)
    finally:
        aconn.close()

    # 3. Verify FeatureRoutedProvider._call_stage records provider_telemetry.
    routed = FeatureRoutedProvider(s)
    with telemetry_document_scope("doc_tel_1"):
        res = routed._call_stage("render_detail", lambda prov: "rendered output")
    assert res == "rendered output"
    tel_records = telemetry_store.query_telemetry(s.data_dir, document_id="doc_tel_1")
    assert len(tel_records) >= 1
    assert tel_records[0]["call_type"] == "render_detail"
    assert tel_records[0]["status"] == "SUCCESS"

    # 4. Verify account & admin support bundles include rendition_jobs and db_lock_health.
    mgr = KnowledgeBaseManager(s)
    alice_kb = mgr.define_kb("Alice Private", is_personal=True, is_public=False, account_id=alice_id)
    conn = dbm.connect_existing(Path(s.db_file))
    try:
        dbm.insert_document(
            conn,
            Document(id="doc_bundle_1", title="Bundle Doc", source_type="note", raw_text="Source text"),
            kb_id=alice_kb.id,
        )
        rj_err_id, _ = rj_store.create_or_get_queued_job(
            conn, kb_id=alice_kb.id, document_id="doc_bundle_1", template="concise", source="web"
        )
        rj_store.mark_error(conn, rj_err_id, "concise bundle error")
        # Also seed an admin KB failed rendition job for admin bundle verification.
        dbm.insert_document(
            conn,
            Document(id="doc_admin_1", title="Admin Bundle Doc", source_type="note", raw_text="Admin text"),
            kb_id=admin_kb_id,
        )
        admin_rj_id, _ = rj_store.create_or_get_queued_job(
            conn, kb_id=admin_kb_id, document_id="doc_admin_1", template="academic", source="web"
        )
        rj_store.mark_error(conn, admin_rj_id, "academic bundle error")
        conn.commit()
    finally:
        conn.close()

    acct_bundle = create_account_support_bundle(s, account_id=alice_id, days=1, target="doc_bundle_1", now_epoch=now)
    rj_summary = _read_tar_json(acct_bundle.filepath, "pipeline/rendition_jobs_summary.json")
    assert rj_summary[str(alice_kb.id)]["error"] == 1
    failed_items = _read_tar_json(acct_bundle.filepath, "pipeline/failed_items.json")
    assert any(it.get("kind") == "rendition" and it.get("template") == "concise" for it in failed_items)
    tracked_res = _read_tar_json(acct_bundle.filepath, "tracked_document/target_resolution.json")
    assert tracked_res["rendition_jobs"][0]["error"] == "concise bundle error"

    admin_bundle = create_support_bundle(s, days=1, target="doc_admin_1", now_epoch=now)
    db_lock_json = _read_tar_json(admin_bundle.filepath, "diagnostics/db_lock_health.json")
    assert db_lock_json["status"] == "action_recommended"
    admin_rj_summary = _read_tar_json(admin_bundle.filepath, "pipeline/rendition_jobs_summary.json")
    assert admin_rj_summary["by_kb"][str(admin_kb_id)]["error"] == 1
    admin_doc_detail = _read_tar_json(admin_bundle.filepath, "tracked_document/document_detail.json")
    assert admin_doc_detail["rendition_jobs"][0]["template"] == "academic"
