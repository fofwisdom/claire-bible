"""Black-box acceptance and regression tests for full original text preservation and minimal malicious attack defenses."""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import io
import json
import random
import socket
import tempfile
import threading
import zipfile
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pypdf
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
import pytest
from starlette.testclient import TestClient

from claire.api import security, server
from claire.core.config import Settings
from claire.extract.prompts import doc_to_prompt
from claire.extract.vision.gemini_vision import GeminiVisionProvider, MAX_VLM_TOTAL_BYTES
from claire.feeds.parse import parse_feed
from claire.ingest import client_extraction as ce
from claire.ingest.fetchers import http as http_mod
from claire.ingest.fetchers import pdf as pdf_mod
from claire.ingest.fetchers import web as web_mod
from claire.ingest.fetchers.docx import extract_docx_bytes
from claire.ingest.fetchers.http import BlockedAddressError, ResponseTooLarge, SafeHttpClient, check_url_safety, guarded_client
from claire.ingest.fetchers.odt import extract_odt_bytes
from claire.ingest.fetchers.pdf import MAX_PDF_EXTRACT_CHARS, extract_pdf_stream_pypdf, extract_pdf_stream_pypdfium2
from claire.ingest.fetchers.textfile import MAX_STAGE_FILE_BYTES, fetch_file_bytes, fetch_text
from claire.ingest.fetchers.zip_limits import MAX_ZIP_XML_MEMBER_BYTES, read_zip_member_limited
from claire.ontology.base import Document
from claire.store import accounts as accounts_store
from claire.store import db as dbm
from claire.store.knowledge_base import KnowledgeBaseManager
from tests.auth_helpers import bearer_headers

ORIGIN = "http://127.0.0.1:8765"


def _make_app_world(tmp_path: Path, *, mode: str = "network") -> tuple[Any, Settings, dict[str, str], str]:
    """Create an initialized Claire ASGI app, settings, owner bearer headers, and admin username."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (tmp_path / "vault").mkdir(parents=True, exist_ok=True)
    settings = Settings(
        _env_file=None,
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN=ORIGIN,
    )
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        acc = accounts_store.AccountStore(conn)
        acc.complete_setup(1, username="admin_limits", display_name="Admin Limits")
        acc.set_setting("mode", mode, updated_by=1)
        conn.commit()
    finally:
        conn.close()
    KnowledgeBaseManager(settings).personal_kb_for(1)
    headers = bearer_headers(settings, account_id=1, scope="owner")
    app = server.create_app(settings)
    return app, settings, headers, "admin_limits"


async def _raw_asgi_call(
    app: Any,
    method: str,
    path: str,
    *,
    headers: list[tuple[str, str]] | None = None,
    chunks: list[bytes] | None = None,
    on_receive_call: Any | None = None,
) -> tuple[int, dict[str, str], bytes]:
    """Execute a raw ASGI HTTP request supporting chunked bodies and receive-call inspection."""
    raw_headers: list[tuple[bytes, bytes]] = [(b"host", b"127.0.0.1:8765")]
    for name, value in headers or []:
        raw_headers.append((name.lower().encode("ascii"), value.encode("latin-1")))
    body_queue = list(chunks if chunks is not None else [b""])
    messages: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        if on_receive_call is not None:
            on_receive_call()
        if not body_queue:
            return {"type": "http.disconnect"}
        chunk = body_queue.pop(0)
        return {"type": "http.request", "body": chunk, "more_body": bool(body_queue)}

    async def send(message: dict[str, Any]) -> None:
        messages.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": method.upper(),
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "root_path": "",
        "headers": raw_headers,
        "client": ("198.51.100.10", 51234),
        "server": ("127.0.0.1", 8765),
        "state": {},
    }
    await app(scope, receive, send)
    start = next(m for m in messages if m["type"] == "http.response.start")
    resp_headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in (start.get("headers") or ())}
    resp_body = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
    return int(start["status"]), resp_headers, resp_body


def _build_minimal_zip_with_xml(member_name: str, xml_bytes: bytes, *, extra_members: dict[str, bytes] | None = None) -> bytes:
    """Build a valid ZIP container containing the given XML member and optional sibling members."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in (extra_members or {}).items():
            if name == "mimetype":
                zf.writestr(zipfile.ZipInfo(name), content, compress_type=zipfile.ZIP_STORED)
            else:
                zf.writestr(name, content, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr(member_name, xml_bytes, compress_type=zipfile.ZIP_DEFLATED)
    return buf.getvalue()


class _LargeLocalServer:
    """Local HTTP server serving valid >10 MiB payloads and gzip bombs without leaving loopback."""

    def __init__(self) -> None:
        self.large_body = b"L" * (11 * 1024 * 1024) + b"-TAIL-11MB"
        self.gzip_bomb = gzip.compress(b"\x00" * (24 * 1024 * 1024))
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                pass

            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/large-11mb":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Content-Length", str(len(outer.large_body)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(outer.large_body)
                elif self.path == "/gzip-bomb":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Encoding", "gzip")
                    self.send_header("Transfer-Encoding", "chunked")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    for i in range(0, len(outer.gzip_bomb), 8192):
                        chunk = outer.gzip_bomb[i : i + 8192]
                        self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
                    self.wfile.write(b"0\r\n\r\n")
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def large_server() -> Iterator[_LargeLocalServer]:
    srv = _LargeLocalServer()
    yield srv
    srv.close()


# --- 1. Full Original Text Preservation (§6.1) ---------------------------------------------------


def test_doc_to_prompt_full_content_preserves_over_150k_chars() -> None:
    """`doc_to_prompt` preserves >150,000 characters completely when `full_content=True` or `doc.meta['full_content']=True`."""
    head = "HEAD-MARKER-ALPHA\n"
    middle = ("M" * 80000) + "\nMIDDLE-MARKER-BETA\n" + ("N" * 80000)
    tail = "\nTAIL-MARKER-OMEGA"
    raw = head + middle + tail
    assert len(raw) > 150000

    doc_flag = Document(id="doc_full_flag", title="Full Prompt", url="https://example.org/full", raw_text=raw, source_type="web")
    framed_flag = doc_to_prompt(doc_flag, full_content=True)
    assert len(framed_flag) > 150000
    assert "HEAD-MARKER-ALPHA" in framed_flag
    assert "MIDDLE-MARKER-BETA" in framed_flag
    assert "TAIL-MARKER-OMEGA" in framed_flag

    doc_meta = Document(id="doc_full_meta", title="Full Meta", url="https://example.org/meta", raw_text=raw, source_type="web", meta={"full_content": True})
    framed_meta = doc_to_prompt(doc_meta, full_content=False)
    assert len(framed_meta) > 150000
    assert "HEAD-MARKER-ALPHA" in framed_meta
    assert "MIDDLE-MARKER-BETA" in framed_meta
    assert "TAIL-MARKER-OMEGA" in framed_meta


def test_default_settings_preserve_over_60k_chars_appendix_references_and_clean_backfill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Default `Settings()` preserves >60,000 chars including Appendix and References with `raw_truncated=False`, and `backfill_truncation_metadata(force=True)` avoids false positives when `budget == 0`."""
    db_file = tmp_path / "claire.db"
    monkeypatch.setenv("CLAIRE_DB_PATH", str(db_file))
    settings = Settings(_env_file=None, CLAIRE_DB_PATH=str(db_file), CLAIRE_PROVIDER="mock")

    assert settings.raw_char_budget == 0
    assert settings.pdf_max_extract_chars == 0
    assert settings.extract_char_budget == 0
    assert settings.merged_extract_char_budget == 0
    assert settings.video_max_extract_chars == 0
    assert settings.pdf_exclude_appendix is False
    assert settings.pdf_exclude_references is False
    assert settings.vlm_max_images == 50
    assert settings.presentation_pdf_max_bytes == 100 * 1024 * 1024

    body_text = ("Main body paragraph with technical details. " * 1500) + "\n\n[Appendix]\nAppendix A: Proofs\nAPPENDIX-TAIL-99\n\nReferences\n[1] REF-TAIL-88"
    assert len(body_text) > 60000

    txt_doc = fetch_text(body_text, full_content=False)
    assert txt_doc.meta["raw_truncated"] is False
    assert len(txt_doc.raw_text) == len(body_text.strip())
    assert "APPENDIX-TAIL-99" in txt_doc.raw_text and "REF-TAIL-88" in txt_doc.raw_text

    file_doc = fetch_file_bytes(body_text.encode("utf-8"), filename="long_spec.txt", full_content=False)
    assert file_doc.meta["raw_truncated"] is False
    assert len(file_doc.raw_text) == len(body_text)
    assert "APPENDIX-TAIL-99" in file_doc.raw_text and "REF-TAIL-88" in file_doc.raw_text

    monkeypatch.setattr(web_mod, "_fetch_static", lambda url: ("Long Spec", body_text, [], {}, None, url, []))
    monkeypatch.setattr(web_mod, "_is_usable", lambda title, text: (True, None))
    web_doc = web_mod.fetch_web("https://example.org/long-spec", full_content=False)
    assert web_doc.meta["raw_truncated"] is False
    assert len(web_doc.raw_text) == len(body_text)
    assert "APPENDIX-TAIL-99" in web_doc.raw_text and "REF-TAIL-88" in web_doc.raw_text

    monkeypatch.setattr("claire.ingest.fetchers.pdf.extract_pdf_bytes", lambda *a, **kw: pdf_mod.PdfExtractResult("PDF Spec", body_text, [], {}, None, []))
    pdf_doc = fetch_file_bytes(b"%PDF-1.4 dummy", filename="long_spec.pdf", full_content=False)
    assert pdf_doc.meta["raw_truncated"] is False
    assert pdf_doc.meta["appendix_truncated"] is False
    assert pdf_doc.meta["references_truncated"] is False
    assert "APPENDIX-TAIL-99" in pdf_doc.raw_text and "REF-TAIL-88" in pdf_doc.raw_text

    from claire.ingest.service import IngestService

    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()

    svc = IngestService(settings)
    monkeypatch.setattr(
        "claire.ingest.pipeline.default_fetch",
        lambda _p, full_content=False: web_mod.fetch_web("https://example.org/ingest-default", full_content=full_content),
    )
    report = svc.ingest("https://example.org/ingest-default", source="api", full_content=False)
    assert report.error is None
    assert report.document_id is not None
    doc_id = report.document_id
    assert report.raw_chars == len(body_text)

    conn = dbm.connect_existing(db_file)
    try:
        stored = dbm.get_document(conn, doc_id, kb_id=0)
        assert stored is not None
        assert len(stored.raw_text) == len(body_text)
        assert stored.meta.get("raw_truncated") is False

        dbm.insert_document(conn, Document(id="empty_doc", title="Empty", raw_text="", source_type="web"))
        dbm.insert_document(conn, Document(id="table_only_doc", title="Table Only", raw_text="| ColA | ColB |\n|---|---|\n| 1 | 2 |\n", source_type="web"))
        conn.commit()

        backfill = dbm.backfill_truncation_metadata(conn, force=True)
        assert backfill["updated_count"] >= 3
        for did in ("empty_doc", "table_only_doc", doc_id):
            row = dbm.get_document(conn, did, kb_id=0)
            assert row is not None and row.meta.get("raw_truncated") is False
    finally:
        conn.close()


def test_pdf_stream_extractors_exceed_1000_pages_and_10m_chars(monkeypatch: pytest.MonkeyPatch) -> None:
    """`pypdfium2` and `pypdf` stream extractors extract >1,050 pages and >10M chars without stopping early at 1,000 pages."""
    page_count = 1060
    filler = "P" * 10000

    class _FakeTextPage:
        def __init__(self, idx: int) -> None:
            self._idx = idx

        def get_text_range(self) -> str:
            if self._idx == 1055:
                return f"{filler} PAGE-1055-MARKER"
            return f"{filler} p{self._idx}"

    class _FakePdfiumPage:
        raw = None

        def __init__(self, idx: int) -> None:
            self._idx = idx

        def get_objects(self, **_kwargs: Any) -> list[Any]:
            return []

        def get_textpage(self) -> _FakeTextPage:
            return _FakeTextPage(self._idx)

    class _FakePdfiumDoc:
        raw = None

        def __init__(self, _data: bytes) -> None:
            pass

        def __enter__(self) -> _FakePdfiumDoc:
            return self

        def __exit__(self, *_args: Any) -> bool:
            return False

        def get_metadata_dict(self) -> dict[str, str]:
            return {"Title": "Long Synthetic PDF"}

        def __len__(self) -> int:
            return page_count

        def __getitem__(self, idx: int) -> _FakePdfiumPage:
            return _FakePdfiumPage(idx)

    monkeypatch.setattr(pdfium, "PdfDocument", _FakePdfiumDoc)
    monkeypatch.setattr(pdfium_c, "FPDFLink_Enumerate", lambda *_a, **_k: False)
    monkeypatch.setattr(pdfium_c, "FPDFLink_LoadWebLinks", lambda *_a, **_k: None)

    res_pdfium = extract_pdf_stream_pypdfium2(io.BytesIO(b"%PDF-1.4 synthetic"))
    assert res_pdfium.error is None
    assert len(res_pdfium.text) > 10_000_000
    assert "PAGE-1055-MARKER" in res_pdfium.text
    assert f"p{page_count - 1}" in res_pdfium.text

    class _FakePypdfPage:
        def __init__(self, idx: int) -> None:
            self._idx = idx

        def extract_text(self) -> str:
            if self._idx == 1055:
                return f"{filler} PYPDF-1055-MARKER"
            return f"{filler} p{self._idx}"

        def get(self, _key: str) -> None:
            return None

    class _FakePdfReader:
        is_encrypted = False
        metadata = {"/Title": "Long Synthetic PyPDF"}

        def __init__(self, _stream: Any) -> None:
            self.pages = [_FakePypdfPage(i) for i in range(page_count)]

    monkeypatch.setattr(pypdf, "PdfReader", _FakePdfReader)

    res_pypdf = extract_pdf_stream_pypdf(io.BytesIO(b"%PDF-1.4 synthetic"))
    assert res_pypdf.error is None
    assert len(res_pypdf.text) > 10_000_000
    assert "PYPDF-1055-MARKER" in res_pypdf.text
    assert f"p{page_count - 1}" in res_pypdf.text


def test_zip_member_allows_legitimate_xml_over_25_mib() -> None:
    """`read_zip_member_limited` allows legitimate varied XML larger than 25 MiB within `MAX_ZIP_XML_MEMBER_BYTES` without tripping the 500:1 ratio bomb guard."""
    rng = random.Random(42)
    alphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    # Exceeding zlib's 32 KiB sliding window keeps the compression ratio near ~1.3:1 while staying fast in CI.
    entropy_block = "".join(rng.choice(alphabet) for _ in range(65536))
    body_xml = (f"<node>{entropy_block}</node>" * 405).encode("utf-8")
    payload = b"<root>" + body_xml + b"<tail>XML-26MB-TAIL</tail></root>"
    assert len(payload) > 25 * 1024 * 1024

    archive = _build_minimal_zip_with_xml("word/document.xml", payload)
    with zipfile.ZipFile(io.BytesIO(archive), "r") as zf:
        extracted = read_zip_member_limited(zf, "word/document.xml", max_bytes=MAX_ZIP_XML_MEMBER_BYTES, label="DOCX")
    assert len(extracted) == len(payload)
    assert extracted.endswith(b"<tail>XML-26MB-TAIL</tail></root>")


def test_e2e_asgi_large_ingest_stream_stage_submit_and_multipart(tmp_path: Path) -> None:
    """E2E ASGI test: >2 MiB ingest and namespace-prefixed ingest-stream, >2 MiB JSON stage/submit, and >21 MiB multipart uploads preserve complete source and detail tails."""
    app, settings, headers, username = _make_app_world(tmp_path, mode="network")
    two_mib_text = ("Large ingest line with deterministic content.\n" * 52000) + "INGEST-TAIL-MARKER-2MB"
    assert len(two_mib_text.encode("utf-8")) > 2 * 1024 * 1024

    with TestClient(app, base_url=ORIGIN) as client:
        resp_ingest = client.post(
            "/ingest",
            json={"payload": two_mib_text, "extraction_mode": "client", "renditions": []},
            headers=headers,
        )
        assert resp_ingest.status_code == 200, resp_ingest.text
        doc_ingest_id = resp_ingest.json()["document_id"]

        stream_text = ("Streamed namespace line with full body.\n" * 52000) + "STREAM-TAIL-MARKER-2MB"
        resp_stream = client.post(
            f"/@{username}/ingest-stream",
            json={"payload": stream_text, "extraction_mode": "client", "renditions": []},
            headers=headers,
        )
        assert resp_stream.status_code == 200, resp_stream.text
        stream_events = [json.loads(line) for line in resp_stream.text.splitlines() if line.strip()]
        done_event = next(ev for ev in stream_events if ev.get("done") is True)
        doc_stream_id = done_event["result"]["document_id"]

        stage_text = ("JSON staged document line for agent extraction.\n" * 52000) + "STAGE-JSON-TAIL-2MB"
        resp_stage_json = client.post(
            "/api/v1/extraction/stage",
            json={"url_or_text": stage_text, "title": "Large Stage JSON", "full_content": True},
            headers=headers,
        )
        assert resp_stage_json.status_code == 200, resp_stage_json.text
        stage_doc_id = resp_stage_json.json()["document_id"]
        assert resp_stage_json.json()["raw_chars"] == len(stage_text)

        claim_resp = client.post(f"/api/v1/extraction/sources/{stage_doc_id}/claim", json={"client_id": "e2e-agent"}, headers=headers)
        assert claim_resp.status_code == 200, claim_resp.text
        claim_data = claim_resp.json()

        read_resp = client.get(
            f"/api/v1/extraction/sources/{stage_doc_id}",
            params={"claim_token": claim_data["claim_token"], "full_content": "true"},
            headers=headers,
        )
        assert read_resp.status_code == 200, read_resp.text
        assert "STAGE-JSON-TAIL-2MB" in read_resp.json()["framed_content"]

        large_detail = "= Large Extraction Detail\n\n== Section\n\n" + ("Detailed AsciiDoc body line.\n" * 80000) + "\nSUBMIT-TAIL-MARKER-2MB"
        assert len(large_detail.encode("utf-8")) > 2 * 1024 * 1024
        submit_resp = client.post(
            f"/api/v1/extraction/sources/{stage_doc_id}/submit",
            json={
                "claim_token": claim_data["claim_token"],
                "expected_content_hash": claim_data["content_hash"],
                "dry_run": False,
                "payload": {
                    "schema_version": ce.CLIENT_EXTRACTION_SCHEMA_VERSION,
                    "summary": "대용량 문서의 전체 본문과 상세 렌더링 결과를 손실 없이 저장한 테스트 요약이다.",
                    "detail": large_detail,
                    "key_claims": ["대용량 JSON 제출 페이로드의 말단까지 온전히 저장한다."],
                    "entities": [{"name": "ClairePipeline", "type": "Tool", "worldview": "real", "aliases": [], "observations": ["Preserves full payload"]}],
                    "relations": [],
                    "model": "gemini-3.8-flash",
                },
            },
            headers=headers,
        )
        assert submit_resp.status_code == 200, submit_resp.text
        submit_data = submit_resp.json()
        assert submit_data["ok"] is True and submit_data["committed"] is True

        mp_prefix = b"Multipart upload chunk line.\n" * 760000
        mp_legacy_bytes = mp_prefix + b"MULTIPART-LEGACY-TAIL-21MB"
        assert len(mp_legacy_bytes) > 21 * 1024 * 1024
        resp_mp_legacy = client.post(
            "/api/client-extraction/stage",
            files={"file": ("large_legacy.txt", mp_legacy_bytes, "text/plain")},
            data={"full_content": "true"},
            headers=headers,
        )
        assert resp_mp_legacy.status_code == 200, resp_mp_legacy.text
        legacy_mp_id = resp_mp_legacy.json()["document_id"]
        assert resp_mp_legacy.json()["raw_chars"] == len(mp_legacy_bytes)

        mp_v1_bytes = mp_prefix + b"MULTIPART-V1-TAIL-21MB"
        resp_mp_v1 = client.post(
            "/api/v1/extraction/stage",
            files={"file": ("large_v1.txt", mp_v1_bytes, "text/plain")},
            data={"full_content": "true"},
            headers=headers,
        )
        assert resp_mp_v1.status_code == 200, resp_mp_v1.text
        v1_mp_id = resp_mp_v1.json()["document_id"]
        assert resp_mp_v1.json()["raw_chars"] == len(mp_v1_bytes)

    conn = dbm.connect_existing(settings.db_file, readonly=True)
    try:
        doc_ingest = dbm.get_document(conn, doc_ingest_id, kb_id=0)
        doc_stream = dbm.get_document(conn, doc_stream_id, kb_id=0)
        assert doc_ingest is not None and doc_ingest.raw_text.endswith("INGEST-TAIL-MARKER-2MB")
        assert doc_stream is not None and doc_stream.raw_text.endswith("STREAM-TAIL-MARKER-2MB")
        submitted_doc = dbm.get_document(conn, stage_doc_id, kb_id=0)
        submitted_row = dbm.get_document_row(conn, stage_doc_id, kb_id=0)
        assert submitted_doc is not None and submitted_row is not None
        assert submitted_doc.raw_text.endswith("STAGE-JSON-TAIL-2MB")
        assert len(str(submitted_row["detail"] or "")) > 2 * 1024 * 1024
        assert str(submitted_row["detail"] or "").endswith("SUBMIT-TAIL-MARKER-2MB")
        doc_legacy_mp = dbm.get_document(conn, legacy_mp_id, kb_id=0)
        doc_v1_mp = dbm.get_document(conn, v1_mp_id, kb_id=0)
        assert doc_legacy_mp is not None and doc_legacy_mp.raw_text.endswith("MULTIPART-LEGACY-TAIL-21MB")
        assert doc_v1_mp is not None and doc_v1_mp.raw_text.endswith("MULTIPART-V1-TAIL-21MB")
    finally:
        conn.close()


def test_feeds_parse_preserves_over_1_5_mib_content_and_over_64_kib_summary() -> None:
    """`feeds/parse.py` preserves >1.5 MiB `content_html` and >64 KiB summaries across JSON Feed and Atom."""
    long_content = "<p>" + ("Long feed body paragraph. " * 62000) + "FEED-CONTENT-TAIL</p>"
    long_summary = ("Summary sentence. " * 4500) + "FEED-SUMMARY-TAIL"
    assert len(long_content) > int(1.5 * 1024 * 1024)
    assert len(long_summary) > 64 * 1024

    json_feed = json.dumps({
        "version": "https://jsonfeed.org/version/1.1",
        "title": "Long Newsletter",
        "items": [{
            "id": "item-1",
            "url": "https://example.org/post-1",
            "title": "Deep Dive",
            "summary": long_summary,
            "content_html": long_content,
        }],
    }).encode("utf-8")
    parsed_json = parse_feed(json_feed)
    assert len(parsed_json.items) == 1
    assert parsed_json.items[0].content == long_content
    assert parsed_json.items[0].summary == long_summary

    atom_feed = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<feed xmlns="http://www.w3.org/2005/Atom">'
        "<title>Atom Long</title>"
        "<entry>"
        "<id>urn:uuid:long-atom-1</id>"
        "<title>Long Atom Entry</title>"
        '<link rel="alternate" href="https://example.org/atom-1"/>'
        f'<summary type="html">{long_summary}</summary>'
        f'<content type="html"><![CDATA[{long_content}]]></content>'
        "</entry>"
        "</feed>"
    ).encode("utf-8")
    parsed_atom = parse_feed(atom_feed)
    assert len(parsed_atom.items) == 1
    assert parsed_atom.items[0].content is not None and parsed_atom.items[0].content.endswith("FEED-CONTENT-TAIL</p>")
    assert parsed_atom.items[0].summary is not None and parsed_atom.items[0].summary.endswith("FEED-SUMMARY-TAIL")


def test_outbound_http_retrieves_over_10_mib_and_vlm_handles_unlimited_and_over_20_images(large_server: _LargeLocalServer, monkeypatch: pytest.MonkeyPatch) -> None:
    """`SafeHttpClient` and `guarded_client` retrieve valid >10 MiB payloads, and `GeminiVisionProvider.transcribe_images` handles `vlm_max_images <= 0` without returning `[]`."""
    client = SafeHttpClient(private_network_allowlist=["127.0.0.1"])
    resp = client.get(f"{large_server.base}/large-11mb")
    assert resp.status_code == 200
    assert len(resp.content) == len(large_server.large_body)
    assert resp.content.endswith(b"-TAIL-11MB")

    with guarded_client(private_network_allowlist=["127.0.0.1"]) as gc:
        gc_resp = gc.get(f"{large_server.base}/large-11mb")
        assert len(gc_resp.content) == len(large_server.large_body)

    def _fake_download_small(url: str) -> tuple[bytes, str] | None:
        return (b"\x89PNG\r\n\x1a\n", "image/png")

    urls: list[dict[str, Any] | str] = [f"https://cdn.example.org/img_{i}.png" for i in range(25)]
    for configured_max in (0, -1, 50):
        provider = GeminiVisionProvider(Settings(_env_file=None, gemini_api_key="test-key", vlm_max_images=configured_max))
        monkeypatch.setattr(provider, "_get_client", lambda: SimpleNamespace(models=SimpleNamespace(generate_content=lambda **_kw: SimpleNamespace(text="인포그래픽 전사 결과", usage_metadata=None))))
        monkeypatch.setattr(provider, "_download_image", _fake_download_small)
        result = provider.transcribe_images(urls, title="VLM Batch")
        assert result.error is None
        assert result.images_processed == 25


# --- 2. Minimal Malicious Attack Defense (§6.2) ----------------------------------------------------


def test_unlisted_route_rejects_over_1_mib_with_content_length_and_chunked(tmp_path: Path) -> None:
    """Default unlisted route (`/search`) still rejects `> 1 MiB` payloads via both `Content-Length` and chunked `Transfer-Encoding` with `413`."""
    app, _settings, headers, _username = _make_app_world(tmp_path, mode="network")
    auth_hdrs = list(headers.items())
    oversized = b'{"query":"' + (b"q" * (security.MAX_REQUEST_BODY + 128)) + b'"}'

    status_cl, _hdrs_cl, _body_cl = asyncio.run(
        _raw_asgi_call(
            app,
            "POST",
            "/search",
            headers=[*auth_hdrs, ("content-type", "application/json"), ("content-length", str(len(oversized)))],
            chunks=[oversized],
        )
    )
    assert status_cl == 413

    chunk_size = 256 * 1024
    streamed_chunks = [oversized[i : i + chunk_size] for i in range(0, len(oversized), chunk_size)]
    status_chunked, _hdrs_ck, _body_ck = asyncio.run(
        _raw_asgi_call(
            app,
            "POST",
            "/search",
            headers=[*auth_hdrs, ("content-type", "application/json"), ("transfer-encoding", "chunked")],
            chunks=streamed_chunks,
        )
    )
    assert status_chunked == 413


def test_tiered_upper_bounds_auth_before_stream_and_concurrency_cap(tmp_path: Path) -> None:
    """Tiered upper bounds return `413`, unauthenticated multipart `/stage` fails before reading multipart body, and concurrent `> 1 MiB` payloads past `MAX_LARGE_PAYLOAD_CONCURRENT` return `429 server_busy`."""
    app, settings, headers, _username = _make_app_world(tmp_path, mode="network")
    auth_hdrs = list(headers.items())

    for path, ctype, limit in (
        ("/api/v1/extraction/stage", "multipart/form-data; boundary=xyz", security.STAGE_MULTIPART_MAX_BYTES),
        ("/api/client-extraction/stage", "application/json", security.INGEST_REQUEST_MAX_BYTES),
        ("/ingest", "application/json", security.INGEST_REQUEST_MAX_BYTES),
        ("/api/v1/extraction/sources/doc_x/submit", "application/json", security.INGEST_REQUEST_MAX_BYTES),
    ):
        status, _rh, _rb = asyncio.run(
            _raw_asgi_call(
                app,
                "POST",
                path,
                headers=[*auth_hdrs, ("content-type", ctype), ("content-length", str(limit + 1))],
                chunks=[],
            )
        )
        assert status == 413, (path, ctype, status)

    over_b64_raw = b"Z" * (ce.MAX_STAGE_BASE64_FILE_BYTES + 3)
    over_b64_str = base64.b64encode(over_b64_raw).decode("ascii")
    with TestClient(app, base_url=ORIGIN) as client:
        b64_resp = client.post(
            "/api/v1/extraction/stage",
            json={"filename": "too_big.txt", "content_base64": over_b64_str},
            headers=headers,
        )
        assert b64_resp.status_code == 413
        assert b64_resp.json()["error"]["code"] == "file_too_large"

    for stage_path in ("/api/v1/extraction/stage", "/api/client-extraction/stage"):
        receive_calls = 0

        def _mark_receive() -> None:
            nonlocal receive_calls
            receive_calls += 1

        unauth_status, _uh, _ub = asyncio.run(
            _raw_asgi_call(
                app,
                "POST",
                stage_path,
                headers=[("content-type", "multipart/form-data; boundary=abc"), ("content-length", "2097152")],
                chunks=[b"--abc--\r\n"],
                on_receive_call=_mark_receive,
            )
        )
        assert unauth_status == 404
        assert receive_calls == 0

    acquired = 0
    try:
        while acquired < security.MAX_LARGE_PAYLOAD_CONCURRENT:
            assert security.try_acquire_large_payload_slot() is True
            acquired += 1
        assert security.try_acquire_large_payload_slot() is False

        large_json_stub = b'{"url_or_text":"' + (b"x" * (security.MAX_REQUEST_BODY + 64)) + b'"}'
        for busy_path in ("/api/v1/extraction/stage", "/api/client-extraction/stage", "/api/v1/extraction/sources/doc_busy/submit"):
            busy_status, _bh, busy_body = asyncio.run(
                _raw_asgi_call(
                    app,
                    "POST",
                    busy_path,
                    headers=[*auth_hdrs, ("content-type", "application/json"), ("content-length", str(len(large_json_stub)))],
                    chunks=[large_json_stub],
                )
            )
            assert busy_status == 429
            assert b"server_busy" in busy_body

        # Chunked > 1 MiB request without Content-Length also hits LargePayloadGuard when streaming past 1 MiB.
        busy_chunked_status, _bch, busy_chunked_body = asyncio.run(
            _raw_asgi_call(
                app,
                "POST",
                "/api/client-extraction/stage",
                headers=[*auth_hdrs, ("content-type", "application/json"), ("transfer-encoding", "chunked")],
                chunks=[large_json_stub[: 600 * 1024], large_json_stub[600 * 1024 :]],
            )
        )
        assert busy_chunked_status == 429
        assert b"server_busy" in busy_chunked_body
    finally:
        for _ in range(acquired):
            security.release_large_payload_slot()


def test_large_payload_guard_caps_concurrent_ingest_endpoints_and_restores_slots(tmp_path: Path) -> None:
    """`POST /ingest` and `POST /api/v1/kbs/personal/ingest` with >1 MiB JSON payloads honor `LargePayloadGuard` and restore slots to 0."""
    app, _settings, headers, _username = _make_app_world(tmp_path, mode="network")
    auth_hdrs = list(headers.items())
    assert security._large_payload_active == 0

    large_text = ("Concurrent ingest guard payload line.\n" * 32000) + "GUARD-INGEST-TAIL"
    body_bytes = json.dumps({"payload": large_text, "extraction_mode": "client", "renditions": []}).encode("utf-8")
    assert len(body_bytes) > security.MAX_REQUEST_BODY

    with TestClient(app, base_url=ORIGIN) as client:
        ok_ingest = client.post("/ingest", content=body_bytes, headers={**headers, "content-type": "application/json"})
        assert ok_ingest.status_code == 200, ok_ingest.text
        assert security._large_payload_active == 0

        ok_v1 = client.post("/api/v1/kbs/personal/ingest", content=body_bytes, headers={**headers, "content-type": "application/json"})
        assert ok_v1.status_code == 200, ok_v1.text
        assert security._large_payload_active == 0

    acquired = 0
    try:
        while acquired < security.MAX_LARGE_PAYLOAD_CONCURRENT:
            assert security.try_acquire_large_payload_slot() is True
            acquired += 1
        assert security._large_payload_active == security.MAX_LARGE_PAYLOAD_CONCURRENT

        for endpoint in ("/ingest", "/api/v1/kbs/personal/ingest"):
            status_cl, hdrs_cl, body_cl = asyncio.run(
                _raw_asgi_call(
                    app,
                    "POST",
                    endpoint,
                    headers=[*auth_hdrs, ("content-type", "application/json"), ("content-length", str(len(body_bytes)))],
                    chunks=[body_bytes],
                )
            )
            assert status_cl == 429, (endpoint, status_cl, body_cl)
            assert hdrs_cl.get("retry-after") == "1"
            assert b"server_busy" in body_cl

            split_at = 600 * 1024
            status_ck, hdrs_ck, body_ck = asyncio.run(
                _raw_asgi_call(
                    app,
                    "POST",
                    endpoint,
                    headers=[*auth_hdrs, ("content-type", "application/json"), ("transfer-encoding", "chunked")],
                    chunks=[body_bytes[:split_at], body_bytes[split_at:]],
                )
            )
            assert status_ck == 429, (endpoint, status_ck, body_ck)
            assert hdrs_ck.get("retry-after") == "1"
            assert b"server_busy" in body_ck
    finally:
        for _ in range(acquired):
            security.release_large_payload_slot()

    assert security._large_payload_active == 0


def test_zip_ratio_spoofed_compress_size_pdf_vlm_gzip_and_xxe_defenses(large_server: _LargeLocalServer, monkeypatch: pytest.MonkeyPatch) -> None:
    """Decompression bombs (ZIP ratio, spoofed `compress_size == 0`, PDF char ceiling, HTTP gzip bomb, VLM total byte cap) and XXE/DTD disabling hold fail-closed."""
    xml_bomb = b"<a>" + (b" " * (11 * 1024 * 1024)) + b"</a>"
    docx_bomb = _build_minimal_zip_with_xml(
        "word/document.xml",
        xml_bomb,
        extra_members={"[Content_Types].xml": b"<Types/>"},
    )
    assert len(docx_bomb) < 100_000
    docx_res = extract_docx_bytes(docx_bomb)
    assert docx_res[4] is not None and "compression ratio limit" in docx_res[4]

    odt_bomb = _build_minimal_zip_with_xml(
        "content.xml",
        xml_bomb,
        extra_members={"mimetype": b"application/vnd.oasis.opendocument.text"},
    )
    odt_res = extract_odt_bytes(odt_bomb)
    assert odt_res[4] is not None and "compression ratio limit" in odt_res[4]

    class _SpoofedZipStream:
        def __init__(self, payload: bytes) -> None:
            self._stream = io.BytesIO(payload)

        def __enter__(self) -> _SpoofedZipStream:
            return self

        def __exit__(self, *_args: Any) -> bool:
            return False

        def read(self, n: int = -1) -> bytes:
            return self._stream.read(n)

    class _SpoofedZipFile:
        def getinfo(self, name: str) -> zipfile.ZipInfo:
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.compress_size = 0
            info.file_size = 11 * 1024 * 1024
            return info

        def open(self, _info: zipfile.ZipInfo, _mode: str = "r") -> _SpoofedZipStream:
            return _SpoofedZipStream(b"B" * (11 * 1024 * 1024))

    with pytest.raises(ValueError, match="compression ratio limit"):
        read_zip_member_limited(cast(zipfile.ZipFile, _SpoofedZipFile()), "word/document.xml", max_bytes=MAX_ZIP_XML_MEMBER_BYTES, label="DOCX")

    bomb_page_text = "B" * 1_000_000

    class _FakeBombPdfiumDoc:
        raw = None

        def __init__(self, _data: bytes) -> None:
            pass

        def __enter__(self) -> _FakeBombPdfiumDoc:
            return self

        def __exit__(self, *_args: Any) -> bool:
            return False

        def get_metadata_dict(self) -> dict[str, str]:
            return {}

        def __len__(self) -> int:
            return 101

        def __getitem__(self, _idx: int) -> Any:
            return SimpleNamespace(
                raw=None,
                get_objects=lambda **_kw: [],
                get_textpage=lambda: SimpleNamespace(get_text_range=lambda: bomb_page_text),
            )

    class _FakeBombPdfReader:
        is_encrypted = False
        metadata: dict[str, str] = {}
        pages = [SimpleNamespace(extract_text=lambda: bomb_page_text, get=lambda _k: None) for _ in range(101)]

        def __init__(self, _stream: Any) -> None:
            pass

    monkeypatch.setattr(pdfium, "PdfDocument", _FakeBombPdfiumDoc)
    pdfium_bomb_res = extract_pdf_stream_pypdfium2(io.BytesIO(b"%PDF-1.4 bomb"))
    assert pdfium_bomb_res.error is not None
    assert str(MAX_PDF_EXTRACT_CHARS) in pdfium_bomb_res.error

    monkeypatch.setattr(pypdf, "PdfReader", _FakeBombPdfReader)
    pypdf_bomb_res = extract_pdf_stream_pypdf(io.BytesIO(b"%PDF-1.4 bomb"))
    assert pypdf_bomb_res.error is not None
    assert str(MAX_PDF_EXTRACT_CHARS) in pypdf_bomb_res.error

    http_bomb_client = SafeHttpClient(max_size=1024 * 1024, private_network_allowlist=["127.0.0.1"])
    with pytest.raises(ResponseTooLarge, match="Response too large"):
        http_bomb_client.get(f"{large_server.base}/gzip-bomb")

    vlm_chunk = b"\x89PNG\r\n" + (b"0" * (18 * 1024 * 1024))

    def _fake_download_bomb(url: str) -> tuple[bytes, str] | None:
        return (vlm_chunk, "image/png")

    provider = GeminiVisionProvider(Settings(_env_file=None, gemini_api_key="test-key", vlm_max_images=50))
    monkeypatch.setattr(provider, "_get_client", lambda: SimpleNamespace(models=SimpleNamespace(generate_content=lambda **_kw: SimpleNamespace(text="capped", usage_metadata=None))))
    monkeypatch.setattr(provider, "_download_image", _fake_download_bomb)
    cap_urls: list[dict[str, Any] | str] = [f"https://cdn.example.org/{i}.png" for i in range(7)]
    vlm_res = provider.transcribe_images(cap_urls, title="VLM Cap")
    assert vlm_res.error is None
    assert vlm_res.images_processed == MAX_VLM_TOTAL_BYTES // len(vlm_chunk)

    xxe_docx = _build_minimal_zip_with_xml(
        "word/document.xml",
        (
            b'<?xml version="1.0"?>'
            b'<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
            b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            b"<w:body><w:p><w:r><w:t>Safe &xxe; text</w:t></w:r></w:p></w:body></w:document>"
        ),
    )
    xxe_docx_res = extract_docx_bytes(xxe_docx)
    assert "root:" not in xxe_docx_res[1]

    xxe_odt = _build_minimal_zip_with_xml(
        "content.xml",
        (
            b'<?xml version="1.0"?>'
            b'<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
            b'<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">'
            b"<office:body><office:text><text:p>Safe &xxe; text</text:p></office:text></office:body></office:document-content>"
        ),
        extra_members={"mimetype": b"application/vnd.oasis.opendocument.text"},
    )
    xxe_odt_res = extract_odt_bytes(xxe_odt)
    assert "root:" not in xxe_odt_res[1]

    xxe_feed = (
        b'<?xml version="1.0"?>'
        b'<!DOCTYPE rss [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        b'<rss version="2.0"><channel><title>XXE &xxe;</title>'
        b"<item><title>Item</title><description>Body &xxe;</description></item>"
        b"</channel></rss>"
    )
    parsed_xxe_feed = parse_feed(xxe_feed)
    assert "root:" not in parsed_xxe_feed.title
    assert "root:" not in (parsed_xxe_feed.items[0].summary or "")


def test_telegram_on_document_sanitizes_traversal_filename_and_ssrf_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Telegram `on_document` constrains downloads to `tempfile.gettempdir()` with a safe basename, `stage_file_bytes` rejects `../`, and `check_url_safety` blocks loopback/private IPs."""
    from claire.telegram import bot as bot_mod

    data_dir = tmp_path / "tg_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    settings = Settings(
        _env_file=None,
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN=ORIGIN,
        TELEGRAM_BOT_TOKEN="12345:fake_token",
    )
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()

    tg_app = bot_mod.build_app(settings)
    doc_handler = next(h for h in tg_app.handlers[0] if getattr(h.callback, "__name__", "") == "on_document")

    downloaded_paths: list[Path] = []
    temp_root = Path(tempfile.gettempdir()).resolve()

    class _FakeTgFile:
        async def download_to_drive(self, custom_path: str) -> None:
            dest = Path(custom_path)
            downloaded_paths.append(dest)
            dest.write_bytes(b"Safe uploaded document body for Telegram traversal regression.")

    class _FakeMsg:
        def __init__(self) -> None:
            self.caption = "--agent-client"
            self.document = SimpleNamespace(
                file_name="../../etc/passwd",
                file_unique_id="uniq42",
                get_file=self._get_file,
            )
            self.video = None
            self.audio = None
            self.replies: list[str] = []

        async def _get_file(self) -> _FakeTgFile:
            return _FakeTgFile()

        async def reply_text(self, text: str, **_kwargs: Any) -> Any:
            self.replies.append(text)
            return SimpleNamespace(
                message_id=10,
                edit_text=self._noop,
                reply_text=self._noop,
                delete=self._noop,
            )

        async def set_reaction(self, _emoji: str) -> None:
            return None

        async def _noop(self, *_args: Any, **_kwargs: Any) -> None:
            return None

    fake_msg = _FakeMsg()
    fake_update = SimpleNamespace(
        update_id=9001,
        effective_user=SimpleNamespace(id=77, language_code="en"),
        effective_chat=SimpleNamespace(id=77),
        effective_message=fake_msg,
        message=fake_msg,
    )
    asyncio.run(doc_handler.callback(fake_update, SimpleNamespace()))

    assert len(downloaded_paths) == 1
    written = downloaded_paths[0].resolve()
    assert written.is_relative_to(temp_root)
    assert written.parent == temp_root
    assert written.name == "claire_uniq42_passwd"
    written.unlink(missing_ok=True)

    conn = dbm.connect_existing(settings.db_file)
    try:
        kb = KnowledgeBaseManager(settings).personal_kb_for(1)
        for bad_name in ("../etc/passwd", "../../secret.txt", "sub/dir/note.txt"):
            with pytest.raises(ce.ClientExtractionError) as exc_info:
                ce.stage_file_bytes(
                    conn,
                    kb_id=kb.id,
                    account_id=1,
                    raw_bytes=b"hello",
                    filename=bad_name,
                    settings=settings,
                    data_dir=data_dir,
                )
            assert exc_info.value.status_code == 400
            assert exc_info.value.code == "invalid_filename"
    finally:
        conn.close()

    monkeypatch.setattr(
        http_mod,
        "system_resolver",
        lambda host: {
            "loopback.test": ["127.0.0.1"],
            "private.test": ["10.0.0.5"],
            "metadata.test": ["169.254.169.254"],
        }[host],
    )
    for url, allow_private in (
        ("http://loopback.test/secret", False),
        ("http://loopback.test/secret", True),
        ("http://private.test/secret", False),
        ("http://metadata.test/latest/meta-data/", True),
    ):
        with pytest.raises(BlockedAddressError, match="SSRF policy violation"):
            check_url_safety(url, allow_private=allow_private, allowlist=[])
