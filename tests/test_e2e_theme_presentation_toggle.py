"""End-to-End lifecycle test for database-specific presentation toggle and gating."""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from tests.kb_paths import kb_number, kb_url, seed  # noqa: F401
from starlette.testclient import TestClient

from claire import cli
from claire.api.server import create_app
from claire.core.config import Settings
from claire.ontology.base import Document
from claire.store import db as dbm
from claire.store.knowledge_base import get_kb_manager
from tests.auth_helpers import bearer_headers


def test_e2e_theme_presentation_toggle_lifecycle(tmp_path: Path, monkeypatch):
    """E2E Test verifying:
    1. Multi-theme setup with Theme 0 (disabled), Theme 1 (enabled), Theme 2 (disabled).
    2. Document ingestion across themes.
    3. Document auto-resolution routes presentation checks to the correct theme database.
    4. Gating blocks presentation on Themes 0 and 2 with 403, while Theme 1 is accessible.
    5. Share tokens auto-resolve to their theme database and respect theme presentation gating.
    6. Runtime toggle via API dynamically updates access without restarting the server.
    7. CLI theme update toggles presentation flag and restores access.
    """
    data_dir = tmp_path / "data"
    vault_dir = tmp_path / "vault"
    data_dir.mkdir(parents=True)
    vault_dir.mkdir(parents=True)

    public_url = "http://127.0.0.1:8765"

    s = Settings(
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN="127.0.0.1:8765",
        CLAIRE_DATA_LIFECYCLE="purgeable",
    )

    # 1. Initialize Theme 0 database (default)
    conn0 = dbm.connect(s.db_file)
    dbm.init_db(conn0)
    doc0 = Document(id="doc_0e0000000000", url="https://example.com/doc0", title="Theme 0 Doc")
    dbm.insert_document(conn0, doc0)
    dbm.set_document_detail(conn0, "doc_0e0000000000", detail="= Title 0\n== Slide\nBody 0", format="adoc")
    conn0.commit()
    conn0.close()
    owner_headers = bearer_headers(s, scope="owner")

    # 2. Define Theme 1 (presentation_enabled=True) and Theme 2 (presentation_enabled=False)
    mgr = get_kb_manager(s)
    t1 = mgr.define_kb(label="Theme One Slides", presentation_enabled=True, knowledge_type="real")
    t2 = mgr.define_kb(label="Theme Two Docs", presentation_enabled=False, knowledge_type="real")

    conn1 = dbm.connect(t1.db_path)
    dbm.init_db(conn1)
    doc1 = Document(id="doc_0e0000000001", url="https://example.com/doc1", title="Theme 1 Doc")
    dbm.insert_document(conn1, doc1, kb_id=t1.id)
    dbm.set_document_detail(conn1, "doc_0e0000000001", detail="= Title 1\n== Slide\nBody 1", format="adoc", kb_id=t1.id)
    conn1.commit()
    conn1.close()

    conn2 = dbm.connect(t2.db_path)
    dbm.init_db(conn2)
    doc2 = Document(id="doc_0e0000000002", url="https://example.com/doc2", title="Theme 2 Doc")
    dbm.insert_document(conn2, doc2, kb_id=t2.id)
    dbm.set_document_detail(conn2, "doc_0e0000000002", detail="= Title 2\n== Slide\nBody 2", format="adoc", kb_id=t2.id)
    conn2.commit()
    conn2.close()

    app = create_app(s)
    with TestClient(app, base_url=s.public_url, raise_server_exceptions=False) as client:
        # Step 3: Verify all presentation endpoints return 410 regardless of KB presentation_enabled state.
        for path in (
            "/document/presentation?id=doc_0e0000000000",
            kb_url(s, 1, "/document/presentation") + "?id=doc_0e0000000001",
            kb_url(s, t2.id, "/document/presentation") + "?id=doc_0e0000000002",
        ):
            res = client.get(path, headers=owner_headers)
            assert res.status_code == 410, path
            assert res.headers.get("cache-control") == "no-store"
            assert res.json()["error"] == "presentation_sealed"

        # Step 4: Verify HTML /p/presentation returns 410 across themes.
        for path in (
            f"/p/presentation?id=doc_0e0000000000&kb={kb_number(s, 0)}",
            f"/p/presentation?id=doc_0e0000000001&kb={kb_number(s, 1)}",
        ):
            page = client.get(path)
            assert page.status_code == 410
            assert page.headers.get("cache-control") == "no-store"

        # Step 5: Test share tokens on /p/presentation also return 410.
        share_res0 = client.post("/share", json={"doc_id": "doc_0e0000000000"}, headers=owner_headers)
        assert share_res0.status_code == 200
        token0 = share_res0.json()["token"]

        share_res1 = client.post(kb_url(s, 1, "/share"), json={"doc_id": "doc_0e0000000001"}, headers=owner_headers)
        assert share_res1.status_code == 200
        token1 = share_res1.json()["token"]

        for token in (token0, token1):
            share_page = client.get(f"/p/presentation?s={token}")
            assert share_page.status_code == 410
            assert share_page.headers.get("cache-control") == "no-store"

        # Step 6: Runtime toggle via API rejects presentation_enabled=True with 400 presentation_sealed.
        patch0 = client.patch("/", json={"presentation_enabled": True}, headers=owner_headers)
        assert patch0.status_code == 400
        assert patch0.json()["error"] == "presentation_sealed"

        patch1_on = client.patch(f"/kb/{kb_number(s, t1.id)}/", json={"presentation_enabled": True}, headers=owner_headers)
        assert patch1_on.status_code == 400
        assert patch1_on.json()["error"] == "presentation_sealed"

        patch1_off = client.patch(f"/kb/{kb_number(s, t1.id)}/", json={"presentation_enabled": False}, headers=owner_headers)
        assert patch1_off.status_code == 200
        assert patch1_off.json()["knowledge_base"]["presentation_enabled"] is False

        # Step 7: CLI command verification: --presentation fails with exit 4, --no-presentation succeeds.
        monkeypatch.setattr("claire.cli.get_settings", lambda: s)
        monkeypatch.setattr("claire.store.knowledge_base.get_kb_manager", lambda _s=None: mgr)
        assert cli.main(["kb", "update", str(t1.id), "--presentation"]) == 4
        assert cli.main(["kb", "define", "--label", "Sealed Pres", "--type", "real", "--presentation"]) == 4
        assert cli.main(["kb", "update", str(t1.id), "--no-presentation"]) == 0
