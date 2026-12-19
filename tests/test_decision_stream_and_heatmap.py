"""Unit and API tests for Decision Stream and removed heatmap matrix routes."""

from __future__ import annotations

from pathlib import Path

from claire.core.config import Settings
from claire.extract.decision import (
    ResolutionDecision,
    attach_resolution_meta,
    get_resolution_log_from_meta,
)
from claire.ontology.base import Document


def test_resolution_decision_serialization():
    dec = ResolutionDecision(
        entity="MemGPT",
        stage="exact_match",
        decision="MERGE",
        candidate="Letta",
        score=1.0,
        reason="Matched alias list directly",
    )
    d = dec.to_dict()
    assert d["entity"] == "MemGPT"
    assert d["stage"] == "exact_match"
    assert d["decision"] == "MERGE"
    assert d["candidate"] == "Letta"
    assert d["score"] == 1.0
    assert d["reason"] == "Matched alias list directly"
    assert isinstance(d["timestamp"], float)

    restored = ResolutionDecision.from_dict(d)
    assert restored.entity == dec.entity
    assert restored.stage == dec.stage
    assert restored.decision == dec.decision
    assert restored.candidate == dec.candidate
    assert restored.score == dec.score
    assert restored.reason == dec.reason
    assert restored.timestamp == dec.timestamp


def test_resolution_decision_from_dict_defaults():
    partial = {"entity": "TestNode", "decision": "CREATE_NEW"}
    dec = ResolutionDecision.from_dict(partial)
    assert dec.entity == "TestNode"
    assert dec.stage == ""
    assert dec.decision == "CREATE_NEW"
    assert dec.candidate is None
    assert dec.score is None


def test_attach_and_get_resolution_meta_plan_b():
    doc = Document(
        id="doc_test_1",
        title="Sample Document",
        url="https://example.com/test",
        body="Sample body content",
    )
    decisions = [
        ResolutionDecision(
            entity="Claude Code",
            stage="exact_match",
            decision="MERGE",
            candidate="Claude Code CLI",
            score=1.0,
            reason="Exact normalized match",
        ),
        ResolutionDecision(
            entity="Agentic Loop",
            stage="borderline_llm_judge",
            decision="CREATE_NEW",
            candidate="Agent Loop",
            score=0.75,
            reason="Different concept confirmed by LLM",
        ),
    ]

    attach_resolution_meta(doc, decisions)

    assert doc.meta is not None
    assert doc.meta["has_decision_stream"] is True
    assert len(doc.meta["resolution_log"]) == 2

    restored_log = get_resolution_log_from_meta(doc.meta)
    assert len(restored_log) == 2
    assert restored_log[0].entity == "Claude Code"
    assert restored_log[0].decision == "MERGE"
    assert restored_log[1].entity == "Agentic Loop"
    assert restored_log[1].decision == "CREATE_NEW"

    assert get_resolution_log_from_meta(None) == []
    assert get_resolution_log_from_meta({}) == []
    assert get_resolution_log_from_meta({"resolution_log": "not_a_list"}) == []
    res_corrupted = get_resolution_log_from_meta({"resolution_log": [None, "invalid", {}]})
    assert len(res_corrupted) == 1
    assert res_corrupted[0].entity == ""
    assert res_corrupted[0].decision == ""


def test_settings_jev_configuration(monkeypatch):
    monkeypatch.setenv("CLAIRE_ENABLE_JEV", "1")
    monkeypatch.setenv("CLAIRE_JEV_API_KEY", "jev_sec_12345")
    monkeypatch.setenv("CLAIRE_JEV_BASE_URL", "https://custom-jev.example.com/v1")
    monkeypatch.setenv("CLAIRE_JEV_TIMEOUT", "20.5")

    settings = Settings(jev_model="jev-1.14.0")
    assert settings.enable_jev is True
    assert settings.jev_api_key == "jev_sec_12345"
    assert settings.jev_base_url == "https://custom-jev.example.com/v1"
    assert settings.jev_timeout == 20.5
    assert settings.jev_model == "jev-1.14.0"


def test_api_matrix_purge_removed_and_extraction_status_exposed(tmp_path: Path):
    from unittest.mock import MagicMock

    from starlette.testclient import TestClient

    from claire.api import server
    from claire.store import db as dbm
    from tests.auth_helpers import bearer_headers

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_file = data_dir / "claire.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    dbm.insert_document(
        conn,
        Document(id="doc_extracted", title="Extracted Doc", summary="Done", meta={}),
        extraction_status="extracted",
    )
    dbm.insert_document(
        conn,
        Document(id="doc_pending", title="Pending Doc", summary="Waiting", meta={}),
        extraction_status="pending",
    )
    conn.close()

    s = Settings(db_path=str(db_file), environment="development", fqdn="127.0.0.1:8765")
    owner_headers = bearer_headers(db_file, scope="owner")
    app = server.create_app(s, MagicMock())
    client = TestClient(app, base_url="http://127.0.0.1:8765")

    r_purge = client.post("/document/matrix/purge", json={"id": "doc_extracted"}, headers=owner_headers)
    assert r_purge.status_code == 404

    r_detail = client.get("/document?id=doc_extracted", headers=owner_headers)
    assert r_detail.status_code == 200
    detail = r_detail.json()
    assert "heatmap_matrix" not in detail
    assert detail["extraction_status"] == "extracted"

    r_pending = client.get("/document?id=doc_pending", headers=owner_headers)
    assert r_pending.status_code == 200
    pending_detail = r_pending.json()
    assert "heatmap_matrix" not in pending_detail
    assert pending_detail["extraction_status"] == "pending"

    r_docs = client.get("/documents", headers=owner_headers)
    assert r_docs.status_code == 200
    by_id = {d["id"]: d for d in (r_docs.json().get("documents") or [])}
    assert by_id["doc_extracted"]["extraction_status"] == "extracted"
    assert "heatmap_matrix" not in by_id["doc_extracted"]
    assert by_id["doc_pending"]["extraction_status"] == "pending"
