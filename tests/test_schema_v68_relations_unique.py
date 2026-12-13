"""Tests for schema v68 unique index migration on relations and unhandled exception cleanup in ingest."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from claire.core.config import Settings
from claire.extract.provider import MockProvider
from claire.ingest import pipeline as pipemod
from claire.ingest import service as svcmod
from claire.ingest.pipeline import ingest
from claire.ingest.service import IngestService
from claire.ontology.base import Document, Entity, Relation
from claire.store import db as dbm
from claire.store.vectors import VectorStore


def _build_upgraded_pre_v14_relations_db(db_path: Path) -> sqlite3.Connection:
    """Create a schema-v67 database whose relations table retains the pre-v14 UNIQUE(type, source_id, target_id) constraint without kb_id."""
    conn = dbm.connect(db_path)
    dbm.init_db(conn)
    conn.execute("PRAGMA foreign_keys=OFF;")
    conn.executescript(
        """
        DROP TABLE relations;
        CREATE TABLE relations (
            id TEXT PRIMARY KEY,
            type TEXT NOT NULL,
            source_id TEXT NOT NULL,
            target_id TEXT NOT NULL,
            props TEXT,
            sources TEXT,
            confidence REAL DEFAULT 1.0,
            provisional INTEGER DEFAULT 0,
            created_at REAL,
            UNIQUE(type, source_id, target_id)
        );
        ALTER TABLE relations ADD COLUMN kb_id INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE relations ADD COLUMN origin TEXT NOT NULL DEFAULT 'asserted' CHECK (origin IN ('asserted', 'rule_inferred', 'cross_linked'));
        ALTER TABLE relations ADD COLUMN rule_id TEXT;
        ALTER TABLE relations ADD COLUMN valid_from TEXT;
        ALTER TABLE relations ADD COLUMN valid_to TEXT;
        ALTER TABLE relations ADD COLUMN recorded_at REAL;
        ALTER TABLE relations ADD COLUMN superseded_at REAL;
        -- The v85 column is here because the first test calls upsert_relation before init_db, and upsert_relation writes it: thus that call shows only the ON CONFLICT fault of v67.
        ALTER TABLE relations ADD COLUMN worldview TEXT CHECK (worldview IN ('real', 'fictional'));
        CREATE INDEX IF NOT EXISTS idx_relations_src ON relations(source_id);
        CREATE INDEX IF NOT EXISTS idx_relations_tgt ON relations(target_id);
        CREATE INDEX IF NOT EXISTS idx_relations_kb_src ON relations(kb_id, source_id);
        CREATE INDEX IF NOT EXISTS idx_relations_kb_tgt ON relations(kb_id, target_id);
        CREATE INDEX IF NOT EXISTS idx_relations_kb_origin ON relations(kb_id, origin, superseded_at);
        UPDATE meta SET value='67' WHERE key='schema_version';
        """
    )
    conn.execute("PRAGMA foreign_keys=ON;")
    dbm.insert_document(conn, Document(id="doc-seed-1", url="https://example.com/seed", title="Seed Doc", raw_text="Seed body text for v68 migration test.", source_type="web", content_hash="seed-hash-1"), kb_id=0)
    dbm.upsert_entity(conn, Entity(id="ent-seed-repo", type="Repo", name="SeedRepo", sources=["doc-seed-1"]), kb_id=0)
    dbm.upsert_entity(conn, Entity(id="ent-seed-org", type="Org", name="SeedOrg", sources=["doc-seed-1"]), kb_id=0)
    conn.execute(
        "INSERT INTO relations (id, kb_id, type, source_id, target_id, props, sources, confidence, provisional, created_at, origin, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("rel-seed-1", 0, "authored_by", "ent-seed-repo", "ent-seed-org", "{}", json.dumps(["doc-seed-1"]), 1.0, 0, 100.0, "asserted", 100.0),
    )
    conn.commit()
    return conn


def test_v68_migration_fixes_legacy_relations_unique_index_and_upsert(tmp_path: Path) -> None:
    legacy_path = tmp_path / "legacy.db"
    conn = _build_upgraded_pre_v14_relations_db(legacy_path)
    try:
        with pytest.raises(sqlite3.OperationalError, match="ON CONFLICT clause does not match"):
            dbm.upsert_relation(conn, Relation(id="rel-new-fail", type="uses", source_id="ent-seed-repo", target_id="ent-seed-org", sources=["doc-seed-1"]), kb_id=0)

        dbm.init_db(conn)
        dbm.init_db(conn)

        assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION >= 68
        index_names = {str(r[1]) for r in conn.execute("PRAGMA index_list(relations)").fetchall()}
        assert "idx_relations_kb_triple" in index_names

        assert dbm.upsert_relation(conn, Relation(id="rel-new-ok", type="uses", source_id="ent-seed-repo", target_id="ent-seed-org", sources=["doc-seed-1"]), kb_id=0, extraction_id=None, commit=True) is True
        dbm.insert_document(conn, Document(id="doc-seed-2", url="https://example.com/seed2", title="Seed Doc 2", raw_text="Second seed doc.", source_type="web", content_hash="seed-hash-2"), kb_id=0)
        assert dbm.upsert_relation(conn, Relation(id="rel-merged", type="authored_by", source_id="ent-seed-repo", target_id="ent-seed-org", sources=["doc-seed-2"]), kb_id=0, extraction_id=None, commit=True) is False

        rel_row = conn.execute("SELECT sources FROM relations WHERE kb_id=0 AND type='authored_by' AND source_id='ent-seed-repo' AND target_id='ent-seed-org'").fetchone()
        assert rel_row is not None
        assert json.loads(rel_row["sources"]) == ["doc-seed-1", "doc-seed-2"]

        props = conn.execute("SELECT id FROM propositions WHERE kb_id=0 AND subject_entity_id='ent-seed-repo' AND predicate='authored_by' AND object_entity_id='ent-seed-org' AND superseded_at IS NULL").fetchall()
        assert len(props) == 1
        ev_docs = {str(r["document_id"]) for r in conn.execute("SELECT document_id FROM proposition_evidence WHERE proposition_id=?", (props[0]["id"],)).fetchall()}
        assert ev_docs == {"doc-seed-1", "doc-seed-2"}
    finally:
        conn.close()

    fresh_conn = dbm.connect(tmp_path / "fresh.db")
    try:
        dbm.init_db(fresh_conn)
        fresh_indexes = {str(r[1]) for r in fresh_conn.execute("PRAGMA index_list(relations)").fetchall()}
        assert "idx_relations_kb_triple" not in fresh_indexes
        dbm.upsert_entity(fresh_conn, Entity(id="ent-f1", type="Repo", name="FreshRepo"), kb_id=0)
        dbm.upsert_entity(fresh_conn, Entity(id="ent-f2", type="Org", name="FreshOrg"), kb_id=0)
        assert dbm.upsert_relation(fresh_conn, Relation(id="rel-f1", type="authored_by", source_id="ent-f1", target_id="ent-f2"), kb_id=0) is True
    finally:
        fresh_conn.close()


def test_ingest_succeeds_on_upgraded_pre_v14_relations_db(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_file = data_dir / "claire.db"
    conn = _build_upgraded_pre_v14_relations_db(db_file)
    try:
        dbm.init_db(conn)
        vstore = VectorStore(conn, kb_id=0)
        target_url = "https://github.com/example-org/claire-v68-repo"
        doc = Document(url=target_url, canonical_url=target_url, title="example-org/claire-v68-repo", raw_text="Claire v68 regression check repository authored by example-org. " * 8, source_type="web", content_hash="hash-v68-ingest-1")
        report = ingest(target_url, conn=conn, provider=MockProvider(), vstore=vstore, fetch_fn=lambda _p: doc, data_dir=data_dir, source="telegram", kb_id=0)
        assert report.error is None
        assert report.relations_added >= 1
        assert report.inbox_id is not None
        inbox_row = dbm.get_inbox(conn, report.inbox_id, kb_id=0)
        assert inbox_row is not None
        assert inbox_row["status"] == "done"
    finally:
        conn.close()


def test_ingest_unhandled_exception_marks_inbox_error_and_skips_rendition_promotion(monkeypatch, tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("CLAIRE_DATA_DIR", str(data_dir))
    monkeypatch.setenv("CLAIRE_DB_PATH", str(data_dir / "claire.db"))
    monkeypatch.setenv("CLAIRE_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("CLAIRE_PROVIDER", "mock")
    settings = Settings()

    target_url = "https://github.com/example-org/claire-unhandled-error"
    doc = Document(url=target_url, canonical_url=target_url, title="example-org/claire-unhandled-error", raw_text="Repository content for unhandled exception handling during ingest. " * 8, source_type="web", content_hash="hash-v68-unhandled-1")
    monkeypatch.setattr(svcmod, "default_fetch", lambda _p: doc)
    monkeypatch.setattr(pipemod, "default_fetch", lambda _p: doc)

    orig_upsert_relation = dbm.upsert_relation

    def _boom(*_args, **_kwargs):
        raise sqlite3.OperationalError("simulated conflict failure")

    monkeypatch.setattr(dbm, "upsert_relation", _boom)

    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        vstore = VectorStore(conn, kb_id=0)
        with pytest.raises(sqlite3.OperationalError, match="simulated conflict failure"):
            ingest(target_url, conn=conn, provider=MockProvider(), vstore=vstore, fetch_fn=lambda _p: doc, data_dir=data_dir, source="telegram", kb_id=0, settings=settings, requested_renditions=["concise"])

        inbox_rows = dbm.all_inbox(conn, kb_id=0)
        assert len(inbox_rows) == 1
        inbox_row = inbox_rows[0]
        assert inbox_row["status"] == "error"
        assert inbox_row["document_id"] is not None
        assert "simulated conflict failure" in str(inbox_row["error"] or "")

        rjobs = conn.execute("SELECT status, document_id FROM rendition_jobs WHERE kb_id=0 AND parent_inbox_id=?", (inbox_row["id"],)).fetchall()
        assert len(rjobs) == 1
        assert rjobs[0]["status"] == "waiting_parent"

        active_state = json.loads((data_dir / "active_ingest.json").read_text(encoding="utf-8"))
        assert active_state["active"] is False
        assert active_state["stage"] == "error"
        inbox_id = int(inbox_row["id"])
    finally:
        conn.close()

    monkeypatch.setattr(dbm, "upsert_relation", orig_upsert_relation)
    svc = IngestService(settings, provider=MockProvider())
    retry_report = svc.retry_inbox(inbox_id)
    assert retry_report.error is None

    conn2 = dbm.connect(settings.db_file)
    try:
        retried_row = dbm.get_inbox(conn2, inbox_id, kb_id=0)
        assert retried_row is not None
        assert retried_row["status"] == "done"
    finally:
        conn2.close()
