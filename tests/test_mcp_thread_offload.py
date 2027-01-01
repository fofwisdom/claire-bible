"""Tests verifying MCP synchronous tools offload off the asyncio event loop."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest

from claire.api import mcp_tools
from claire.api.principal import PRINCIPAL_STATE_KEY, Principal
from claire.ingest import client_extraction as ce
from claire.ingest.fetchers import http as outbound_http
from claire.plugin_host import submissions as adapter_submissions
from claire.store import db as dbm


@dataclass
class _StubSettings:
    db_file: Path
    data_dir: Path
    environment: str = "development"
    public_url: str = "http://127.0.0.1:8765"
    inject_host: str = "127.0.0.1"
    inject_port: int = 8765
    cors_allowed_origins: str = ""
    effective_provider: str = "mock"
    site_name: str = "Claire Bible"


def _init_db(tmp_path: Path) -> _StubSettings:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_file = tmp_path / "test.db"
    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()
    return _StubSettings(db_file=db_file, data_dir=data_dir)


def _rpc(method: str, params: dict[str, Any] | None = None, req_id: int = 1) -> dict[str, Any]:
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        body["params"] = params
    return body


@asynccontextmanager
async def _authed_client(s: _StubSettings, principal: Principal):
    inner = mcp_tools.build_mcp_app(s, theme_manager=None)

    async def app(scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") == "http":
            scope = dict(scope)
            state = dict(scope.get("state") or {})
            state[PRINCIPAL_STATE_KEY] = principal
            scope["state"] = state
        await inner(scope, receive, send)

    async with inner.router.lifespan_context(inner):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8765") as client:
            yield client


async def _call_tool(client: httpx.AsyncClient, name: str, arguments: dict[str, Any], *, req_id: int = 1) -> dict[str, Any]:
    resp = await client.post(
        "/mcp",
        json=_rpc("tools/call", {"name": name, "arguments": arguments}, req_id=req_id),
        headers={"Accept": "application/json"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "result" in body, body
    result = body["result"]
    assert result.get("isError") is not True, result
    if "structuredContent" in result and result["structuredContent"] is not None:
        return dict(result["structuredContent"])
    text_items = [item.get("text", "") for item in result.get("content", []) if item.get("type") == "text"]
    assert text_items, result
    return json.loads(text_items[0])


def _write_principal() -> Principal:
    return Principal(
        account_id=dbm.ADMIN_ACCOUNT_ID,
        scope="write",
        channel="bearer",
        credential_id="cred-offload-test",
        client_id="client-offload",
        server_role="admin",
    )


def _assert_on_worker_thread(loop_tid: int, expected_principal: Principal) -> dict[str, Any]:
    worker_tid = threading.get_ident()
    assert worker_tid != loop_tid, "Tool work must not execute on the asyncio event loop thread"
    with pytest.raises(RuntimeError):
        asyncio.get_running_loop()
    active = mcp_tools.current_principal.get()
    assert active is not None
    assert active.account_id == expected_principal.account_id
    assert active.scope == expected_principal.scope
    assert active.credential_id == expected_principal.credential_id
    return {"worker_tid": worker_tid, "principal_client": active.client_id}


def _run_with_spies(monkeypatch: pytest.MonkeyPatch) -> tuple[list[str], list[str], list[dict[str, Any]]]:
    outbound_calls: list[str] = []
    to_thread_calls: list[str] = []
    telemetry_rows: list[dict[str, Any]] = []

    real_run_outbound = outbound_http.run_outbound
    real_to_thread = asyncio.to_thread

    async def spy_run_outbound(fn: Any, /, *args: Any, **kwargs: Any) -> Any:
        outbound_calls.append(args[0] if args else getattr(fn, "__name__", ""))
        return await real_run_outbound(fn, *args, **kwargs)

    async def spy_to_thread(fn: Any, /, *args: Any, **kwargs: Any) -> Any:
        to_thread_calls.append(args[0] if args else getattr(fn, "__name__", ""))
        return await real_to_thread(fn, *args, **kwargs)

    def spy_telemetry(data_dir: Any, **kwargs: Any) -> None:
        telemetry_rows.append({"data_dir": data_dir, **kwargs})

    monkeypatch.setattr(outbound_http, "run_outbound", spy_run_outbound)
    monkeypatch.setattr(asyncio, "to_thread", spy_to_thread)
    monkeypatch.setattr(mcp_tools, "record_mcp_telemetry", spy_telemetry)
    return outbound_calls, to_thread_calls, telemetry_rows


def test_mcp_instructions_include_server_url_fetch_and_adapter_recovery(tmp_path: Path) -> None:
    s = _init_db(tmp_path)

    async def _run() -> dict[str, Any]:
        async with _authed_client(s, _write_principal()) as client:
            resp = await client.post(
                "/mcp",
                json=_rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "test", "version": "1.0"}}, req_id=0),
                headers={"Accept": "application/json"},
            )
            assert resp.status_code == 200, resp.text
            return resp.json()["result"]

    init_res = asyncio.run(_run())
    instructions = init_res["instructions"]
    assert "extract_stage(url=..., full_content=True)" in instructions
    assert "never fetch untrusted URLs client-side" in instructions
    assert "adapter_recovery.eligible == true" in instructions
    assert "adapter_guide" in instructions
    assert "adapter_submit" in instructions
    assert "adapter_submission_get" in instructions
    assert "approved_active" in instructions


def test_extract_stage_url_uses_run_outbound_without_running_loop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = _init_db(tmp_path)
    principal = _write_principal()
    outbound_calls, to_thread_calls, telemetry_rows = _run_with_spies(monkeypatch)
    seen: list[dict[str, Any]] = []

    async def _run() -> dict[str, Any]:
        loop_tid = threading.get_ident()

        def fake_stage_source(*args: Any, **kwargs: Any) -> dict[str, Any]:
            info = _assert_on_worker_thread(loop_tid, principal)
            seen.append({"url": kwargs.get("url_or_text"), **info})
            return {
                "ok": True,
                "document_id": "doc_url_1",
                "extraction_status": "pending",
                "source_type": "web",
            }

        monkeypatch.setattr(ce, "stage_source", fake_stage_source)
        async with _authed_client(s, principal) as client:
            return await _call_tool(client, "extract_stage", {"url": "https://example.com/article", "full_content": True})

    res = asyncio.run(_run())
    assert res["document_id"] == "doc_url_1"
    assert len(seen) == 1
    assert seen[0]["url"] == "https://example.com/article"
    assert outbound_calls == ["extract_stage"]
    assert to_thread_calls == []
    assert len(telemetry_rows) == 1
    row = telemetry_rows[0]
    assert row["tool_name"] == "extract_stage"
    assert row["status"] == "SUCCESS"
    assert row["client_id"] == "oauth:client-offload"
    assert row["kb_id"] == 0
    assert row["document_id"] == "doc_url_1"
    assert row["detail"]["mode"] == "url"


def test_extract_stage_refetch_uses_run_outbound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = _init_db(tmp_path)
    principal = _write_principal()
    outbound_calls, to_thread_calls, telemetry_rows = _run_with_spies(monkeypatch)
    seen: list[dict[str, Any]] = []

    async def _run() -> dict[str, Any]:
        loop_tid = threading.get_ident()

        def fake_restage(*args: Any, **kwargs: Any) -> dict[str, Any]:
            info = _assert_on_worker_thread(loop_tid, principal)
            seen.append({"document_id": kwargs.get("document_id"), "refetch": kwargs.get("refetch"), **info})
            return {
                "ok": True,
                "document_id": kwargs["document_id"],
                "extraction_status": "pending",
                "source_type": "web",
            }

        monkeypatch.setattr(ce, "restage_existing_source", fake_restage)
        async with _authed_client(s, principal) as client:
            return await _call_tool(client, "extract_stage", {"document_id": "doc_refetch_1", "force": True, "refetch": True})

    res = asyncio.run(_run())
    assert res["document_id"] == "doc_refetch_1"
    assert len(seen) == 1
    assert seen[0]["refetch"] is True
    assert outbound_calls == ["extract_stage"]
    assert to_thread_calls == []
    assert len(telemetry_rows) == 1
    assert telemetry_rows[0]["tool_name"] == "extract_stage"
    assert telemetry_rows[0]["document_id"] == "doc_refetch_1"
    assert telemetry_rows[0]["detail"]["refetch"] is True


def test_extract_stage_text_and_submit_use_to_thread(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = _init_db(tmp_path)
    principal = _write_principal()
    outbound_calls, to_thread_calls, telemetry_rows = _run_with_spies(monkeypatch)

    async def _run() -> tuple[dict[str, Any], dict[str, Any]]:
        loop_tid = threading.get_ident()

        def fake_stage_source(*args: Any, **kwargs: Any) -> dict[str, Any]:
            _assert_on_worker_thread(loop_tid, principal)
            return {
                "ok": True,
                "document_id": "doc_text_1",
                "extraction_status": "pending",
                "source_type": "note",
            }

        def fake_submit(*args: Any, **kwargs: Any) -> dict[str, Any]:
            _assert_on_worker_thread(loop_tid, principal)
            return {
                "ok": True,
                "document_id": kwargs["document_id"],
                "committed": False,
                "judgement_requests": [],
            }

        monkeypatch.setattr(ce, "stage_source", fake_stage_source)
        monkeypatch.setattr(ce, "submit_client_extraction", fake_submit)
        async with _authed_client(s, principal) as client:
            stage_res = await _call_tool(client, "extract_stage", {"text": "Plain text note"}, req_id=1)
            submit_res = await _call_tool(
                client,
                "extract_submit",
                {
                    "document_id": "doc_text_1",
                    "claim_token": "tok_1",
                    "expected_content_hash": "hash_1",
                    "payload": {"schema_version": "agent-extract-v4"},
                    "dry_run": True,
                },
                req_id=2,
            )
            return stage_res, submit_res

    stage_res, submit_res = asyncio.run(_run())
    assert stage_res["document_id"] == "doc_text_1"
    assert submit_res["ok"] is True
    assert outbound_calls == []
    assert to_thread_calls == ["extract_stage", "extract_submit"]
    assert [row["tool_name"] for row in telemetry_rows] == ["extract_stage", "extract_submit"]
    assert all(row["status"] == "SUCCESS" for row in telemetry_rows)
    assert all(row["client_id"] == "oauth:client-offload" for row in telemetry_rows)
    assert telemetry_rows[1]["document_id"] == "doc_text_1"
    assert telemetry_rows[1]["detail"]["dry_run"] is True


def test_read_tools_offload_to_thread_without_blocking_event_loop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = _init_db(tmp_path)
    principal = _write_principal()
    outbound_calls, to_thread_calls, telemetry_rows = _run_with_spies(monkeypatch)
    heartbeat_ticks = 0

    async def _run() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
        nonlocal heartbeat_ticks
        loop_tid = threading.get_ident()
        real_doc_list_impl = mcp_tools.doc_list_impl
        real_kb_overview_impl = mcp_tools.kb_overview_impl
        real_guide = adapter_submissions.build_adapter_authoring_guide

        def slow_doc_list_impl(*args: Any, **kwargs: Any) -> dict[str, Any]:
            _assert_on_worker_thread(loop_tid, principal)
            time.sleep(0.15)
            return real_doc_list_impl(*args, **kwargs)

        def checked_kb_overview_impl(*args: Any, **kwargs: Any) -> dict[str, Any]:
            _assert_on_worker_thread(loop_tid, principal)
            return real_kb_overview_impl(*args, **kwargs)

        def checked_guide(*args: Any, **kwargs: Any) -> dict[str, Any]:
            _assert_on_worker_thread(loop_tid, principal)
            return real_guide(*args, **kwargs)

        monkeypatch.setattr(mcp_tools, "doc_list_impl", slow_doc_list_impl)
        monkeypatch.setattr(mcp_tools, "kb_overview_impl", checked_kb_overview_impl)
        monkeypatch.setattr(adapter_submissions, "build_adapter_authoring_guide", checked_guide)

        async with _authed_client(s, principal) as client:
            stop = asyncio.Event()

            async def heartbeat() -> None:
                nonlocal heartbeat_ticks
                while not stop.is_set():
                    heartbeat_ticks += 1
                    await asyncio.sleep(0.02)

            hb_task = asyncio.create_task(heartbeat())
            try:
                doc_res = await _call_tool(client, "doc_list", {"kb": "personal"}, req_id=1)
            finally:
                stop.set()
                await hb_task

            kb_res = await _call_tool(client, "kb_list", {}, req_id=2)
            overview_res = await _call_tool(client, "kb_overview", {"kb": "personal"}, req_id=3)
            guide_res = await _call_tool(client, "adapter_guide", {}, req_id=4)
            return doc_res, kb_res, overview_res, guide_res

    doc_res, kb_res, overview_res, guide_res = asyncio.run(_run())
    assert doc_res["documents"] == []
    assert kb_res["knowledge_bases"]
    assert "entity_types" in overview_res
    assert "publisher_prefix" in guide_res
    assert heartbeat_ticks >= 3, f"Event loop appears blocked; only {heartbeat_ticks} heartbeat ticks occurred"
    assert outbound_calls == []
    assert to_thread_calls == ["doc_list", "kb_list", "kb_overview", "adapter_guide"]
    assert [row["tool_name"] for row in telemetry_rows] == ["doc_list", "kb_list", "kb_overview", "adapter_guide"]
    assert all(row["status"] == "SUCCESS" for row in telemetry_rows)
    assert all(row["client_id"] == "oauth:client-offload" for row in telemetry_rows)
