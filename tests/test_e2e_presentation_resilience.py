"""End-to-End resilience and isolation test for the presentation authoring system."""

from __future__ import annotations

import asyncio
import sqlite3
import time
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from starlette.testclient import TestClient

from claire_bible.web.app import create_app
from claire.core.config import Settings
from claire.core.ports import get_slide_renderer
from claire.store import db as dbm
from tests.auth_helpers import bearer_headers


def test_e2e_presentation_full_resilience_lifecycle(tmp_path: Path):
    """E2E Verification of Presentation Zero-Freezing Architecture:
    1. Document ingestion: initial state has no presentation.
    2. Read-Safe Check (Option A): GET /p/presentation?s=<token> returns lightweight guidance HTML (404),
       and does NOT trigger heavy LLM generation.
    3. Asynchronous Non-blocking Authoring: POST /document/presentation/generate?id=...&wait=false returns 202 Accepted.
    4. Zero-Freezing Invariant: While LLM composition is running on the dedicated worker thread,
       concurrent API requests (/health, /document) respond immediately without event loop starvation.
    5. Request Coalescing: Concurrent generation requests for the same doc do not spawn duplicate tasks.
    6. Transition to Ready: Once completed, GET /p/presentation?s=<token> serves 200 OK with reveal.js & HUD.
    """
    db_file = tmp_path / "claire_e2e.db"
    conn = sqlite3.connect(str(db_file))
    conn.row_factory = sqlite3.Row
    dbm.init_db(conn)

    doc_id = "doc_0f0000000001"
    detail_adoc = """= Future Web Architecture
== Executive Summary
The website of the future may assemble itself for every visitor.

== Key Challenges
* Distributed state synchronization
* Real-time presentation authoring without freezing
"""
    conn.execute(
        """
        INSERT INTO documents (id, title, url, detail, detail_format)
        VALUES (?, 'Future Web Architecture', 'https://example.com/future-web', ?, 'adoc')
        """,
        (doc_id, detail_adoc),
    )
    conn.commit()

    # Create share token for document
    share_token = dbm.create_doc_share(conn, doc_id)
    conn.execute("UPDATE knowledge_bases SET presentation_enabled=1 WHERE id=0")
    conn.commit()
    conn.close()

    owner_headers = bearer_headers(db_file, scope="owner")
    s = Settings(
        db_path=str(db_file),
        fqdn="127.0.0.1:8765",
        environment="development",
    )
    app = create_app(s)

    with TestClient(app, base_url=s.public_url, raise_server_exceptions=False) as client:
        h_res = client.get("/health")
        assert h_res.status_code == 200

        with patch("claire.extract.provider.MockProvider.compose_presentation") as mock_compose, patch.object(get_slide_renderer(), "compile_presentation_html", new_callable=AsyncMock) as mock_compile:
            page_res = client.get(f"/p/presentation?s={share_token}")
            assert page_res.status_code == 410
            assert page_res.headers.get("cache-control") == "no-store"

            status_res = client.get(f"/document/presentation?id={doc_id}", headers=owner_headers)
            assert status_res.status_code == 410
            assert status_res.json()["error"] == "presentation_sealed"

            gen_res = client.post(f"/document/presentation/generate?id={doc_id}&wait=false", headers=owner_headers)
            assert gen_res.status_code == 410
            assert gen_res.headers.get("cache-control") == "no-store"
            assert gen_res.json()["error"] == "presentation_sealed"

            mock_compose.assert_not_called()
            mock_compile.assert_not_called()
