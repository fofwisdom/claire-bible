"""Unit and integration tests for MCP HTTP and tool_call telemetry error classification."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

from starlette.testclient import TestClient

from claire.accounts.provider_policy import ProviderKeyRejected
from claire.api import server
from claire.core.config import Settings
from claire.extract.provider import UnavailableProvider
from claire.ingest import client_extraction as ce
from claire.ingest import service as service_mod
from claire.store import accounts as accounts_store
from claire.store import db as dbm
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.telemetry import query_mcp_telemetry
from tests.auth_helpers import bearer_headers


ORIGIN = "http://127.0.0.1:8765"


def _make_settings(tmp_path: Path) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        _env_file=None,
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN=ORIGIN,
    )


def _rpc(method: str, params: dict | None = None, req_id: int | None = 1) -> dict:
    body: dict = {"jsonrpc": "2.0", "method": method}
    if req_id is not None:
        body["id"] = req_id
    if params is not None:
        body["params"] = params
    return body


def test_http_mcp_telemetry_ignores_202_and_logs_4xx_errors(tmp_path: Path) -> None:
    s = _make_settings(tmp_path)
    conn = dbm.connect(s.db_file)
    try:
        dbm.init_db(conn)
        acc = accounts_store.AccountStore(conn)
        acc.complete_setup(1, username="admin_tel", display_name="Admin")
        acc.set_setting("mode", "network", updated_by=1)
        conn.commit()
    finally:
        conn.close()
    km = KnowledgeBaseManager(s)
    kb = km.personal_kb_for(1)

    app = server.create_app(s, SimpleNamespace(provider=SimpleNamespace(name="mock")))
    oauth_hdr = bearer_headers(s.db_file, account_id=1, scope="write", oauth=True, client_id="mcp_202_client")
    mcp_headers = {**oauth_hdr, "Accept": "application/json, text/event-stream"}

    with TestClient(app, base_url=ORIGIN) as client:
        # 1. MCP JSON-RPC notification returns HTTP 202 Accepted — MUST NOT be logged as an http_mcp ERROR.
        resp_202 = client.post("/mcp", json=_rpc("notifications/initialized", req_id=None), headers=mcp_headers)
        assert resp_202.status_code == 202

        # 2. Normal HTTP 200 tool call — MUST NOT produce an http_mcp row.
        resp_200 = client.post("/mcp", json=_rpc("tools/call", {"name": "kb_overview", "arguments": {"kb": str(kb.number)}}), headers=mcp_headers)
        assert resp_200.status_code == 200

        # 3. Unauthenticated request returns HTTP 401 — logged as http_mcp UNAUTHORIZED.
        resp_401 = client.post("/mcp", json=_rpc("tools/list"))
        assert resp_401.status_code == 401

        # 4. Malformed JSON-RPC request returning HTTP 4xx — logged as http_mcp ERROR.
        resp_4xx = client.post("/mcp", content=b"not-json", headers={**mcp_headers, "Content-Type": "application/json"})
        assert resp_4xx.status_code >= 400

    records = query_mcp_telemetry(s.data_dir)
    http_records = [r for r in records if r["call_type"] == "http_mcp"]
    assert not any(r.get("error_code") == 202 for r in http_records)
    assert not any(r.get("error_code") == 200 for r in http_records)
    assert any(r.get("error_code") == 401 and r.get("status") == "UNAUTHORIZED" for r in http_records)
    assert any((r.get("error_code") or 0) >= 400 and r.get("error_code") != 401 and r.get("status") == "ERROR" for r in http_records)


def test_mcp_timed_call_records_domain_errors_as_error_and_success_as_success(tmp_path: Path, monkeypatch) -> None:
    s = _make_settings(tmp_path)
    conn = dbm.connect(s.db_file)
    try:
        dbm.init_db(conn)
        acc = accounts_store.AccountStore(conn)
        acc.complete_setup(1, username="admin_err", display_name="Admin")
        acc.set_setting("mode", "network", updated_by=1)
        conn.commit()
    finally:
        conn.close()
    km = KnowledgeBaseManager(s)
    kb = km.personal_kb_for(1)

    conn_stage = dbm.connect_existing(s.db_file)
    try:
        staged = ce.stage_source(conn_stage, kb_id=kb.id, account_id=1, url_or_text="OpenAI developed ReasoningEngine.", title="Telemetry Doc", settings=s)
        doc_id = staged["document_id"]
        claim = ce.claim_staged_source(conn_stage, kb_id=kb.id, account_id=1, document_id=doc_id, client_id="mcp_err_client")
    finally:
        conn_stage.close()

    app = server.create_app(s, SimpleNamespace(provider=SimpleNamespace(name="mock")))
    oauth_hdr = bearer_headers(s.db_file, account_id=1, scope="write", oauth=True, client_id="mcp_err_client")
    mcp_headers = {**oauth_hdr, "Accept": "application/json, text/event-stream"}

    with TestClient(app, base_url=ORIGIN) as client:
        # 1. Domain error with {"error": "not_found"} (no ok key) -> status="ERROR", error_message="not_found".
        r_doc_missing = client.post(
            "/mcp",
            json=_rpc("tools/call", {"name": "doc_get", "arguments": {"kb": str(kb.number), "document_id": "doc_does_not_exist"}}),
            headers=mcp_headers,
        )
        assert r_doc_missing.status_code == 200

        # 2. Domain error with {"ok": False, "error": "validation_failed", ...} -> status="ERROR", error_message="validation_failed".
        r_val_fail = client.post(
            "/mcp",
            json=_rpc(
                "tools/call",
                {
                    "name": "extract_submit",
                    "arguments": {
                        "document_id": doc_id,
                        "claim_token": claim["claim_token"],
                        "expected_content_hash": claim["content_hash"],
                        "dry_run": True,
                        "payload": {"schema_version": "agent-extract-v4", "summary": "[MOCK] invalid", "detail": "# Bad markdown"},
                    },
                },
            ),
            headers=mcp_headers,
        )
        assert r_val_fail.status_code == 200

        # 3. Domain error on dry_run=True with rejected BYOK key (verifies mcp_tools passes theme_svc even on dry_run=True!).
        rejected_svc = SimpleNamespace(
            provider=UnavailableProvider("rejected", error=ProviderKeyRejected("key rejected")),
            embed_provider=UnavailableProvider("rejected", error=ProviderKeyRejected("key rejected")),
        )
        monkeypatch.setattr(service_mod.IngestServicePool, "get_service", lambda self, _kb_id: rejected_svc)
        r_dry_rej = client.post(
            "/mcp",
            json=_rpc(
                "tools/call",
                {
                    "name": "extract_submit",
                    "arguments": {
                        "document_id": doc_id,
                        "claim_token": claim["claim_token"],
                        "expected_content_hash": claim["content_hash"],
                        "dry_run": True,
                        "payload": {
                            "schema_version": "agent-extract-v4",
                            "model": "claude-sonnet-4-6",
                            "summary": "OpenAI가 추론 모델 아키텍처와 구조화 출력 기능을 공개했다.",
                            "detail": "= 제목\n\n== 본문\n\nOpenAI가 추론 아키텍처를 공개했다.\n",
                            "entities": [{"name": "OpenAI", "type": "Org", "worldview": "real", "observations": ["Published reasoning architecture"]}],
                            "relations": [],
                        },
                    },
                },
            ),
            headers=mcp_headers,
        )
        assert r_dry_rej.status_code == 200
        dry_rej_payload = json.loads(r_dry_rej.json()["result"]["content"][0]["text"])
        assert dry_rej_payload["ok"] is False and dry_rej_payload["error"] == "provider_key_rejected"

        # 4. Success tool call -> status="SUCCESS", error_message=None.
        r_ok = client.post("/mcp", json=_rpc("tools/call", {"name": "kb_overview", "arguments": {"kb": str(kb.number)}}), headers=mcp_headers)
        assert r_ok.status_code == 200

    records = [r for r in query_mcp_telemetry(s.data_dir) if r["call_type"] == "tool_call"]
    doc_get_rec = next(r for r in records if r["tool_name"] == "doc_get")
    assert doc_get_rec["status"] == "ERROR" and doc_get_rec["error_message"] == "not_found"

    submit_recs = [r for r in records if r["tool_name"] == "extract_submit"]
    assert len(submit_recs) == 2
    assert all(r["status"] == "ERROR" for r in submit_recs)
    assert {r["error_message"] for r in submit_recs} == {"validation_failed", "provider_key_rejected"}

    ok_rec = next(r for r in records if r["tool_name"] == "kb_overview")
    assert ok_rec["status"] == "SUCCESS" and ok_rec["error_message"] is None


def test_mcp_extraction_trail_records_stage_file_read_and_rejection_metadata(tmp_path: Path) -> None:
    import base64
    from claire.store.telemetry import query_mcp_trail

    s = _make_settings(tmp_path)
    conn = dbm.connect(s.db_file)
    try:
        dbm.init_db(conn)
        acc = accounts_store.AccountStore(conn)
        acc.complete_setup(1, username="admin_trail", display_name="Admin")
        acc.set_setting("mode", "network", updated_by=1)
        conn.commit()
    finally:
        conn.close()
    km = KnowledgeBaseManager(s)
    kb = km.personal_kb_for(1)

    app = server.create_app(s, SimpleNamespace(provider=SimpleNamespace(name="mock")))
    oauth_hdr = bearer_headers(s.db_file, account_id=1, scope="write", oauth=True, client_id="mcp_trail_client")
    mcp_headers = {**oauth_hdr, "Accept": "application/json, text/event-stream"}

    html_bytes = b"<html><head><title>Merged Page</title></head><body><p>" + (b"Alpha Beta Gamma " * 30) + b"</p></body></html>"
    html_b64 = base64.b64encode(html_bytes).decode("ascii")
    py_b64 = base64.b64encode(b"print('hello')\n").decode("ascii")

    with TestClient(app, base_url=ORIGIN) as client:
        # 1. File stage records safe extension and byte count without leaking private filename.
        r_html = client.post(
            "/mcp",
            json=_rpc("tools/call", {"name": "extract_stage", "arguments": {"filename": "private-merged-secret.html", "content_base64": html_b64, "full_content": True}}),
            headers=mcp_headers,
        )
        assert r_html.status_code == 200
        staged_html = json.loads(r_html.json()["result"]["content"][0]["text"])
        doc_id = staged_html["document_id"]

        # 2. Unsupported .py file stage records stage_failed + stage_error_class='unsupported_file_type'.
        r_py = client.post(
            "/mcp",
            json=_rpc("tools/call", {"name": "extract_stage", "arguments": {"filename": "cleanup_component.py", "content_base64": py_b64, "full_content": True}}),
            headers=mcp_headers,
        )
        assert r_py.status_code == 200
        py_res = json.loads(r_py.json()["result"]["content"][0]["text"])
        assert py_res["ok"] is False and py_res["error"] == "stage_failed"

        # 3. Ambiguous source rejection logs ERROR row with mode='ambiguous'.
        r_amb = client.post(
            "/mcp",
            json=_rpc("tools/call", {"name": "extract_stage", "arguments": {"url": "https://example.com/a", "filename": "x.html", "content_base64": html_b64}}),
            headers=mcp_headers,
        )
        assert r_amb.status_code == 200

        # 4. Claim, partial read, full read, and doc_get populate trail metadata.
        r_claim = client.post(
            "/mcp",
            json=_rpc("tools/call", {"name": "extract_claim", "arguments": {"document_id": doc_id}}),
            headers=mcp_headers,
        )
        claim = json.loads(r_claim.json()["result"]["content"][0]["text"])
        r_read_part = client.post(
            "/mcp",
            json=_rpc("tools/call", {"name": "extract_read", "arguments": {"document_id": doc_id, "claim_token": claim["claim_token"], "offset": 0, "limit": 100, "full_content": True}}),
            headers=mcp_headers,
        )
        assert r_read_part.status_code == 200
        r_doc = client.post(
            "/mcp",
            json=_rpc("tools/call", {"name": "doc_get", "arguments": {"kb": str(kb.number), "document_id": doc_id}}),
            headers=mcp_headers,
        )
        assert r_doc.status_code == 200

    trail = query_mcp_trail(s.data_dir, kb_id=kb.id, document_id=doc_id)
    stage_rec = next(r for r in trail if r["tool_name"] == "extract_stage")
    assert stage_rec["detail"]["mode"] == "file"
    assert stage_rec["detail"]["file_ext"] == ".html"
    assert stage_rec["detail"]["input_bytes"] == len(html_bytes)
    assert stage_rec["detail"]["source_type"] == "file"
    assert stage_rec["detail"]["raw_chars"] > 0
    assert "private-merged-secret" not in json.dumps(stage_rec)

    read_rec = next(r for r in trail if r["tool_name"] == "extract_read")
    assert read_rec["detail"]["offset"] == 0
    assert read_rec["detail"]["limit"] == 100
    assert read_rec["detail"]["returned_chars"] == 100
    assert read_rec["detail"]["raw_chars"] > 100
    assert read_rec["detail"]["has_more"] is True

    doc_get_rec = next(r for r in trail if r["tool_name"] == "doc_get")
    assert doc_get_rec["detail"]["source_type"] == "file"

    all_records = query_mcp_telemetry(s.data_dir)
    py_rec = next(r for r in all_records if r["tool_name"] == "extract_stage" and r["detail"] and r["detail"].get("file_ext") == ".py")
    assert py_rec["status"] == "ERROR"
    assert py_rec["detail"]["stage_error_class"] == "unsupported_file_type"
    assert "cleanup_component" not in json.dumps(py_rec)

    amb_rec = next(r for r in all_records if r["tool_name"] == "extract_stage" and r["error_message"] == "ambiguous_source")
    assert amb_rec["status"] == "ERROR"
    assert amb_rec["detail"]["mode"] == "ambiguous"
