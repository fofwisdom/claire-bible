"""Unit tests for presentation feature gating flag on themes.

Tests cover:
- Serialization and I/O persistence of KnowledgeBaseInfo and KnowledgeBaseManager.
- Module interfaces between KnowledgeBaseManager, Settings, and API endpoints.
- Access control verification on presentation API routes.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.kb_paths import kb_list, kb_number, kb_url, seed  # noqa: F401
from starlette.testclient import TestClient

from claire.api.server import create_app
from claire.core.config import Settings
from claire.ontology.base import Document
from claire.store import db as dbm
from claire.store.knowledge_base import KnowledgeBaseInfo, KnowledgeBaseManager
from tests.auth_helpers import bearer_headers


def test_theme_info_presentation_flag_serialization_io(tmp_path: Path):
    """Verify KnowledgeBaseInfo default, serialization, and backward compatibility."""
    # 1. Default value must be False
    info_default = KnowledgeBaseInfo(id=1, seq=1, label="Default Test")
    assert info_default.presentation_enabled is False
    data = info_default.to_dict()
    assert data["presentation_enabled"] is False

    # 2. Explicit True value
    info_enabled = KnowledgeBaseInfo(id=2, seq=2, label="Enabled Test", presentation_enabled=True)
    assert info_enabled.presentation_enabled is True
    data_enabled = info_enabled.to_dict()
    assert data_enabled["presentation_enabled"] is True

    # 3. Deserialization from dictionary
    restored = KnowledgeBaseInfo.from_legacy_registry_entry(data_enabled)
    assert restored.presentation_enabled is True

    # 4. Backward compatibility: missing key in legacy dictionary defaults to False
    legacy_data = {
        "id": 3,
        "seq": 3,
        "label": "Legacy Theme",
        "is_public": True,
    }
    legacy_info = KnowledgeBaseInfo.from_legacy_registry_entry(legacy_data)
    assert legacy_info.presentation_enabled is False


def test_theme_manager_presentation_flag_persistence_io(tmp_path: Path):
    """Verify KnowledgeBaseManager persists presentation flag to themes.json on disk."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)

    s = Settings(
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
    )
    manager = KnowledgeBaseManager(base_settings=s)

    # 1. Default theme (id 0) must have presentation_enabled=False
    def_theme = manager.get_kb(0)
    assert def_theme is not None
    assert def_theme.presentation_enabled is False

    # 2. Define theme with presentation_enabled=True
    t1 = manager.define_kb(label="AI Slides", presentation_enabled=True, knowledge_type="real")
    assert t1.presentation_enabled is True

    # 3. Define theme without presentation flag (defaults to False)
    t2 = manager.define_kb(label="Plain Docs", knowledge_type="real")
    assert t2.presentation_enabled is False

    # 4. The database keeps the flag (themes.json is retired, v27)
    assert not (data_dir / "themes.json").exists()
    fresh = KnowledgeBaseManager(base_settings=s)
    assert fresh.get_kb(1).presentation_enabled is True
    assert fresh.get_kb(2).presentation_enabled is False

    # 5. Reload manager from disk
    reloaded_manager = KnowledgeBaseManager(base_settings=s)
    assert reloaded_manager.get_kb(1).presentation_enabled is True
    assert reloaded_manager.get_kb(2).presentation_enabled is False

    # 6. Update theme presentation flag and verify persistence
    updated_t2 = reloaded_manager.update_kb(2, presentation_enabled=True)
    assert updated_t2.presentation_enabled is True
    updated_t1 = reloaded_manager.update_kb(1, presentation_enabled=False)
    assert updated_t1.presentation_enabled is False

    # 7. Reload again to verify update persistence
    manager3 = KnowledgeBaseManager(base_settings=s)
    assert manager3.get_kb(1).presentation_enabled is False
    assert manager3.get_kb(2).presentation_enabled is True


def test_theme_api_presentation_flag_contract(tmp_path: Path):
    """Sealed: POST /kb and PATCH reject presentation_enabled=True with 400 presentation_sealed, and API responses always expose presentation_enabled=False."""
    data_dir = tmp_path / "data"
    vault_dir = tmp_path / "vault"
    data_dir.mkdir(parents=True)
    vault_dir.mkdir(parents=True)

    s = Settings(
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN="127.0.0.1:8765",
    )
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    # Simulate a legacy row with presentation_enabled=1 in DB.
    conn.execute("UPDATE knowledge_bases SET presentation_enabled=1 WHERE id=0")
    conn.commit()
    conn.close()
    owner_headers = bearer_headers(s, scope="owner")

    app = create_app(s)
    with TestClient(app, base_url=s.public_url, raise_server_exceptions=False) as client:
        # 1. GET /kb forces presentation_enabled=False even for legacy DB rows with 1.
        themes = kb_list(client, headers=owner_headers)
        assert len(themes) == 1
        assert themes[0]["presentation_enabled"] is False

        # 2. POST /kb with presentation_enabled=True is rejected with 400 presentation_sealed.
        post_sealed = client.post(
            "/kb",
            json={"knowledge_type": "real", "label": "Pitch Decks", "presentation_enabled": True},
            headers=owner_headers,
        )
        assert post_sealed.status_code == 400
        assert post_sealed.json()["error"] == "presentation_sealed"

        # 3. POST /kb without presentation_enabled (or False) succeeds with presentation_enabled=False.
        post_res = client.post(
            "/kb",
            json={"knowledge_type": "real", "label": "Pitch Decks", "presentation_enabled": False},
            headers=owner_headers,
        )
        assert post_res.status_code == 201
        new_theme = post_res.json()["knowledge_base"]
        assert new_theme["presentation_enabled"] is False
        kb_id = new_theme["id"]

        # 4. PATCH /kb/{number}/ with presentation_enabled=False succeeds.
        patch_res = client.patch(
            f"/kb/{kb_number(s, kb_id)}/",
            json={"presentation_enabled": False},
            headers=owner_headers,
        )
        assert patch_res.status_code == 200
        assert patch_res.json()["knowledge_base"]["presentation_enabled"] is False

        # 5. PATCH /kb/{number}/ with presentation_enabled=True is rejected with 400 presentation_sealed.
        patch_res2 = client.patch(
            f"/kb/{kb_number(s, kb_id)}/",
            json={"presentation_enabled": True},
            headers=owner_headers,
        )
        assert patch_res2.status_code == 400
        assert patch_res2.json()["error"] == "presentation_sealed"


def test_presentation_endpoints_gated_by_theme_flag(tmp_path: Path):
    """Sealed: presentation API endpoints return 410 Gone and PATCH / rejects presentation_enabled=True with 400."""
    data_dir = tmp_path / "data"
    vault_dir = tmp_path / "vault"
    data_dir.mkdir(parents=True)
    vault_dir.mkdir(parents=True)

    s = Settings(
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN="127.0.0.1:8765",
    )
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    doc_id = "doc_0d0000000001"
    doc = Document(id=doc_id, url="https://example.com/gate", title="Gate Test Document")
    dbm.insert_document(conn, doc)
    dbm.set_document_detail(conn, doc_id, detail="= Slide One\n== Title\nHello world", format="adoc")
    conn.close()
    owner_headers = bearer_headers(s, scope="owner")

    app = create_app(s)
    with TestClient(app, base_url=s.public_url, raise_server_exceptions=False) as client:
        res_page = client.get(f"/p/presentation?id={doc_id}&kb={kb_number(s, 0)}")
        assert res_page.status_code == 410
        assert res_page.headers.get("cache-control") == "no-store"
        assert res_page.text == "Presentations are temporarily unavailable."

        for method, path, body in (
            ("GET", f"/document/presentation?id={doc_id}", None),
            ("POST", f"/document/presentation/generate?id={doc_id}", None),
            ("POST", "/document/presentation/compose", {"id": doc_id}),
            ("POST", "/document/presentation/compile", {"id": doc_id}),
            ("GET", f"/document/presentation/adoc?id={doc_id}", None),
        ):
            res = client.request(method, path, json=body, headers=owner_headers)
            assert res.status_code == 410, (method, path)
            assert res.headers.get("cache-control") == "no-store"
            assert res.json()["error"] == "presentation_sealed"

        patch_res = client.patch("/", json={"presentation_enabled": True}, headers=owner_headers)
        assert patch_res.status_code == 400
        assert patch_res.json()["error"] == "presentation_sealed"
