"""The near-duplicate scan compares the documents of one knowledge base only (``IngestService.dedup_scan``, used by ``/dedup/scan``, ``claire dedup-scan``, and ``dedup-merge``)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from claire.core.config import Settings
from claire.ingest.service import IngestService
from claire.ontology.base import Document
from claire.store import db as dbm

KB1, KB2 = 0, 7
# Signatures of 10 positions: A~B 0.9, B~C 0.9, A~C 0.8 (below the threshold 0.9).
SIG_A = list(range(1, 11))
SIG_B = list(range(1, 10)) + [99]
SIG_C = list(range(1, 9)) + [98, 99]


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("CLAIRE_DB_PATH", str(tmp_path / "claire.db"))
    monkeypatch.setenv("CLAIRE_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("CLAIRE_PROVIDER", "mock")
    s = Settings()
    conn = dbm.connect(s.db_file)
    try:
        dbm.init_db(conn)
        conn.execute(
            "INSERT INTO knowledge_bases (id, seq, number, label, description, icon, is_personal, is_public, account_id, created_at, updated_at, state, knowledge_type) VALUES (?, ?, ?, 'Other', '', 'KB', 0, 1, NULL, 1, 1, 'active', 'real')",
            (KB2, KB2, (1 << 56) | KB2),
        )
        for doc_id, kb_id, sig, fetched in (("doc_a", KB1, SIG_A, 1.0), ("doc_b", KB2, SIG_B, 2.0), ("doc_c", KB1, SIG_C, 3.0)):
            dbm.insert_document(conn, Document(id=doc_id, url=f"https://example.org/{doc_id}", title=doc_id, raw_text=f"text of {doc_id} " * 10, fetched_at=fetched, content_hash=doc_id), kb_id=kb_id)
            dbm.set_document_minhash(conn, doc_id, json.dumps(sig), kb_id=kb_id)
        conn.commit()
    finally:
        conn.close()
    return s


def test_a_document_of_another_knowledge_base_never_joins_two_documents_into_a_cluster(settings: Settings) -> None:
    kb1 = IngestService(settings, kb_id=KB1).dedup_scan(threshold=0.9, min_len=1)
    assert kb1 == {"documents": 2, "clusters": []}
    assert IngestService(settings, kb_id=KB2).dedup_scan(threshold=0.9, min_len=1) == {"documents": 1, "clusters": []}
    plan = IngestService(settings, kb_id=KB1).dedup_merge(threshold=0.9, min_len=1)
    assert plan["clusters"] == [] and plan["merged"] == 0


def test_two_near_duplicates_of_one_knowledge_base_still_make_a_cluster(settings: Settings) -> None:
    conn = dbm.connect(settings.db_file)
    try:
        dbm.insert_document(conn, Document(id="doc_d", url="https://example.org/doc_d", title="doc_d", raw_text="text of doc_d " * 10, fetched_at=4.0, content_hash="doc_d"), kb_id=KB1)
        dbm.set_document_minhash(conn, "doc_d", json.dumps(SIG_A), kb_id=KB1)
        conn.commit()
    finally:
        conn.close()
    out = IngestService(settings, kb_id=KB1).dedup_scan(threshold=0.9, min_len=1)
    assert out["documents"] == 3
    assert [sorted(c["ids"]) for c in out["clusters"]] == [["doc_a", "doc_d"]] and out["clusters"][0]["score"] == 1.0
