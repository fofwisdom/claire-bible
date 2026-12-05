"""Candidate detection compares only documents of one knowledge base (``detect_candidates_for_kb`` and ``IngestService.scan_merge_candidates``)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from claire.core.config import Settings
from claire.extract.document_merge import detect_candidates_for_kb
from claire.ingest.normalize import minhash_signature
from claire.ingest.service import IngestService
from claire.ontology.base import Document
from claire.store import db as dbm
from claire.store import document_merge as store_dm

KB1, KB2 = 0, 7
BASE_WORDS = [f"token_{i:03d}" for i in range(60)]
TEXT_A = " ".join(BASE_WORDS)
TEXT_B = " ".join(BASE_WORDS[:-2] + ["variant_b1", "variant_b2"])
TEXT_C = " ".join([f"other_{i:03d}" for i in range(60)])
SIG_A = minhash_signature(f"doc_a {TEXT_A}")
SIG_B = minhash_signature(f"doc_b {TEXT_B}")
SIG_C = minhash_signature(f"doc_c {TEXT_C}")


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    """Create isolated database and seed documents across two knowledge bases."""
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
        for doc_id, kb_id, text, sig, fetched in (("doc_a", KB1, TEXT_A, SIG_A, 1.0), ("doc_b", KB2, TEXT_B, SIG_B, 2.0), ("doc_c", KB1, TEXT_C, SIG_C, 3.0)):
            dbm.insert_document(conn, Document(id=doc_id, url=f"https://example.org/{doc_id}", canonical_url=f"https://example.org/{doc_id}", title=doc_id, raw_text=text, fetched_at=fetched, content_hash=f"hash_{doc_id}"), kb_id=kb_id)
            dbm.set_document_minhash(conn, doc_id, json.dumps(sig), kb_id=kb_id)
        conn.commit()
    finally:
        conn.close()
    return s


def test_cross_kb_near_duplicates_never_form_candidate(settings: Settings) -> None:
    """Verify documents in another knowledge base never merge into a candidate set."""
    out_kb1 = IngestService(settings, kb_id=KB1).scan_merge_candidates()
    assert out_kb1["documents_scanned"] == 2
    assert out_kb1["created"] == []

    out_kb2 = IngestService(settings, kb_id=KB2).scan_merge_candidates()
    assert out_kb2["documents_scanned"] == 1
    assert out_kb2["created"] == []

    conn = dbm.connect_existing(settings.db_file, readonly=True)
    try:
        assert store_dm.list_candidates(conn, open_only=True) == []
    finally:
        conn.close()


def test_same_kb_near_duplicates_create_isolated_candidate(settings: Settings) -> None:
    """Verify near-duplicates inside one knowledge base create a candidate scoped to that knowledge base."""
    conn = dbm.connect(settings.db_file)
    try:
        dbm.insert_document(conn, Document(id="doc_d", url="https://example.org/doc_d", canonical_url="https://example.org/doc_d", title="doc_d", raw_text=TEXT_A, fetched_at=4.0, content_hash="hash_doc_d"), kb_id=KB1)
        dbm.set_document_minhash(conn, "doc_d", json.dumps(SIG_A), kb_id=KB1)
        conn.commit()
        det = detect_candidates_for_kb(conn, KB1)
        assert len(det.created) == 1
        cands_kb1 = store_dm.list_candidates(conn, kb_id=KB1, open_only=True)
        cands_kb2 = store_dm.list_candidates(conn, kb_id=KB2, open_only=True)
        assert len(cands_kb1) == 1
        assert sorted(cands_kb1[0]["member_ids"]) == ["doc_a", "doc_d"]
        assert cands_kb2 == []
    finally:
        conn.close()
