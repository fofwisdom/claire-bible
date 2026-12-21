"""Unit tests for M3.2: canonical temporal helpers, Invariant T1 safe upserts, and Store Schema v66 propositions."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from claire.core.config import Settings
from claire.ontology.base import Document, Entity, Relation
from claire.ops.graph_bundle import GRAPH_BUNDLE_FORMAT_VERSION, create_graph_bundle, import_graph_bundle
from claire.store import db as dbm
from claire.store.temporal import TemporalValidationError, instant_in_interval, intervals_overlap, normalize_utc_instant, try_normalize_utc_instant, validate_temporal_interval


def _seed_kb(conn: sqlite3.Connection, kb_id: int = 1, *, knowledge_type: str = "real", is_personal: int = 0) -> None:
    conn.execute("INSERT OR IGNORE INTO knowledge_bases (id, seq, label, is_personal, is_public, knowledge_type, effective_knowledge_type, created_at, updated_at) VALUES (?, ?, ?, ?, 1, ?, ?, 1.0, 1.0)", (kb_id, kb_id, f"KB {kb_id}", is_personal, knowledge_type, knowledge_type))
    conn.commit()


def test_normalize_utc_instant_and_validation_errors() -> None:
    assert normalize_utc_instant(None) is None
    assert normalize_utc_instant("2024-01-01") == "2024-01-01T00:00:00Z"
    assert normalize_utc_instant(" 2024-01-01 ") == "2024-01-01T00:00:00Z"
    assert normalize_utc_instant("2024-01-01T12:30:00") == "2024-01-01T12:30:00Z"
    assert normalize_utc_instant("2024-01-01 12:30") == "2024-01-01T12:30:00Z"
    assert normalize_utc_instant("2024-06-01T02:00:00+02:00") == "2024-06-01T00:00:00Z"
    assert normalize_utc_instant("2024-01-01T22:00:00-05:00") == "2024-01-02T03:00:00Z"
    assert normalize_utc_instant("2024-06-01t00:00:00.999999z") == "2024-06-01T00:00:00Z"
    assert normalize_utc_instant("0099-03-04") == "0099-03-04T00:00:00Z"

    # Fractional truncation guarantees lexicographical equality with whole-second Z format.
    assert normalize_utc_instant("2024-06-01T00:00:00.500Z") == normalize_utc_instant("2024-06-01T00:00:00Z")

    for bad in ("", "   ", "not-a-date", "2026-02-30", "20240101", "2024-W01-1", "0001-01-01T00:00:00+05:00", True, 123, 12.5):
        bad_val: Any = bad
        with pytest.raises(TemporalValidationError) as exc_info:
            normalize_utc_instant(bad_val, field="valid_from")
        err = exc_info.value
        assert err.code == "invalid_temporal_interval"
        assert err.status_code == 422
        assert err.field == "valid_from"
        assert err.to_details()["code"] == "invalid_temporal_interval"

    assert try_normalize_utc_instant("2024-06-01T02:00:00+02:00") == "2024-06-01T00:00:00Z"
    assert try_normalize_utc_instant("not-a-date") is None
    assert try_normalize_utc_instant(12345) is None


def test_temporal_intervals_and_half_open_semantics() -> None:
    assert validate_temporal_interval(None, None) == (None, None)
    assert validate_temporal_interval("2024-01-01", None) == ("2024-01-01T00:00:00Z", None)
    assert validate_temporal_interval(None, "2024-01-01") == (None, "2024-01-01T00:00:00Z")
    assert validate_temporal_interval("2024-01-01", "2024-01-01") == ("2024-01-01T00:00:00Z", "2024-01-01T00:00:00Z")

    with pytest.raises(TemporalValidationError) as exc_info:
        validate_temporal_interval("2024-06-01T03:00:00+02:00", "2024-06-01T00:30:00Z")
    assert exc_info.value.status_code == 422
    assert exc_info.value.code == "invalid_temporal_interval"
    assert exc_info.value.to_details() == {"code": "invalid_temporal_interval", "field": "valid_from", "valid_from": "2024-06-01T01:00:00Z", "valid_to": "2024-06-01T00:30:00Z"}

    # Half-open [valid_from, valid_to) membership.
    assert instant_in_interval("2024-01-01", "2024-01-01", "2024-02-01") is True
    assert instant_in_interval("2024-01-15T12:00:00Z", "2024-01-01", "2024-02-01") is True
    assert instant_in_interval("2024-02-01", "2024-01-01", "2024-02-01") is False
    assert instant_in_interval("2024-01-01", "2024-01-01", "2024-01-01") is False
    assert instant_in_interval("2024-01-01", None, None) is True

    none_as_of: Any = None
    with pytest.raises(TemporalValidationError):
        instant_in_interval(none_as_of, None, None)

    # Half-open overlap checks, including adjacent and empty [t, t) intervals.
    assert intervals_overlap("2022-01-01", "2023-01-01", "2023-01-01", "2024-01-01") is False
    assert intervals_overlap("2022-01-01", "2023-01-02", "2023-01-01", "2024-01-01") is True
    assert intervals_overlap(None, "2023-01-01", "2023-01-01", None) is False
    assert intervals_overlap(None, "2023-01-02", "2023-01-01", None) is True
    assert intervals_overlap("2023-06-01", "2023-06-01", "2023-01-01", "2024-01-01") is False
    assert intervals_overlap("2023-01-01", "2024-01-01", "2023-06-01", "2023-06-01") is False


def test_invariant_t1_safe_upserts_and_real_deletes(tmp_path: Path) -> None:
    db_path = tmp_path / "claire.db"
    conn = dbm.connect(db_path)
    try:
        dbm.init_db(conn)
        _seed_kb(conn, 1)

        doc = Document(id="doc-t1-1", url="https://example.com/t1", title="Original Title", raw_text="Initial body text.", source_type="web", fetched_at=100.0, content_hash="h1")
        dbm.insert_document(conn, doc, kb_id=1)
        dbm.set_document_seen(conn, doc.id, seen=True, kb_id=1)

        e1 = Entity(id="ent-t1-a", type="Tool", name="ToolA", observations=["obs a"], sources=[doc.id], created_at=50.0)
        e2 = Entity(id="ent-t1-b", type="Person", name="Alice", observations=["obs b"], sources=[doc.id], created_at=60.0)
        dbm.upsert_entity(conn, e1, kb_id=1)
        dbm.upsert_entity(conn, e2, kb_id=1)

        obs_prop = dbm.upsert_proposition(conn, kb_id=1, subject_entity_id=e1.id, predicate="observation", literal_text="obs a")
        rel_prop = dbm.upsert_proposition(conn, kb_id=1, subject_entity_id=e1.id, predicate="authored_by", object_entity_id=e2.id, literal_text="Alice authored ToolA", valid_from="2024-01-01")
        assert dbm.add_proposition_evidence(conn, proposition_id=rel_prop["id"], kb_id=1, document_id=doc.id, quote="Alice authored ToolA", span_start=0, span_end=20) is True

        # Re-upsert entity and re-insert document under PRAGMA foreign_keys = ON.
        e1_updated = Entity(id=e1.id, type="Tool", name="ToolA", aliases=["TA"], observations=["obs a"], sources=[doc.id], created_at=999.0)
        dbm.upsert_entity(conn, e1_updated, kb_id=1)

        doc_updated = Document(id=doc.id, url=doc.url, title="Updated Title", raw_text="Updated body text.", source_type="web", fetched_at=200.0, content_hash="h2")
        dbm.insert_document(conn, doc_updated, kb_id=1)

        # Preserve created_at, seen=0 reset on document refresh, and zero cascade/set-null loss.
        ent_row = conn.execute("SELECT created_at, aliases FROM entities WHERE id = ?", (e1.id,)).fetchone()
        assert ent_row is not None and ent_row["created_at"] == 50.0
        assert json.loads(ent_row["aliases"]) == ["TA"]

        doc_row = dbm.get_document_row(conn, doc.id, kb_id=1)
        assert doc_row is not None and doc_row["title"] == "Updated Title" and doc_row["seen"] == 0

        props_after = dbm.list_entity_propositions(conn, e1.id, kb_id=1)
        assert {p["id"] for p in props_after} == {obs_prop["id"], rel_prop["id"]}
        rel_after = [p for p in props_after if p["id"] == rel_prop["id"]][0]
        assert len(rel_after["evidence"]) == 1
        assert rel_after["evidence"][0]["document_id"] == doc.id

        # Real DELETE on documents triggers ON DELETE SET NULL on proposition_evidence.document_id.
        conn.execute("DELETE FROM documents WHERE id = ?", (doc.id,))
        conn.commit()
        ev_row = conn.execute("SELECT document_id, quote FROM proposition_evidence WHERE proposition_id = ?", (rel_prop["id"],)).fetchone()
        assert ev_row is not None and ev_row["document_id"] is None and ev_row["quote"] == "Alice authored ToolA"

        # Real DELETE on entities triggers ON DELETE CASCADE on propositions and proposition_evidence.
        conn.execute("DELETE FROM entities WHERE id = ?", (e1.id,))
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM propositions WHERE subject_entity_id = ?", (e1.id,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM proposition_evidence WHERE proposition_id = ?", (rel_prop["id"],)).fetchone()[0] == 0
    finally:
        conn.close()


def test_import_graph_bundle_preserves_propositions_and_enforces_fk(tmp_path: Path) -> None:
    assert GRAPH_BUNDLE_FORMAT_VERSION == 7
    (tmp_path / "src_data").mkdir(exist_ok=True)
    src_db = tmp_path / "src_data" / "src.db"
    dst_db = tmp_path / "dst.db"

    s_conn = dbm.connect(src_db)
    try:
        dbm.init_db(s_conn)
        d = Document(id="doc-b-1", url="https://example.com/b1", title="Bundle Doc", raw_text="Body", source_type="web", fetched_at=10.0)
        dbm.insert_document(s_conn, d, kb_id=0)
        e1 = Entity(id="ent-b-1", type="Tool", name="BundleTool", sources=[d.id], created_at=10.0)
        e2 = Entity(id="ent-b-2", type="Person", name="BundleAuthor", sources=[d.id], created_at=10.0)
        dbm.upsert_entity(s_conn, e1, kb_id=0)
        dbm.upsert_entity(s_conn, e2, kb_id=0)
        dbm.upsert_relation(s_conn, Relation(id="rel-b-1", type="authored_by", source_id=e1.id, target_id=e2.id, sources=[d.id], confidence=0.9), kb_id=0)
    finally:
        s_conn.close()

    src_settings = Settings(CLAIRE_DB_PATH=str(src_db), CLAIRE_PROVIDER="mock", CLAIRE_ENVIRONMENT="development")
    bundle_info = create_graph_bundle(src_settings, kb_id=0, output_path=tmp_path / "bundle.tar.zst")

    d_conn = dbm.connect(dst_db)
    try:
        dbm.init_db(d_conn)
        dbm.insert_document(d_conn, Document(id="doc-b-1", url="https://example.com/b1", title="Old", raw_text="Keep raw", source_type="web", fetched_at=5.0), kb_id=0)
        dbm.upsert_entity(d_conn, Entity(id="ent-b-1", type="Tool", name="BundleTool", sources=["doc-b-1"], created_at=5.0), kb_id=0)
        dbm.upsert_entity(d_conn, Entity(id="ent-b-2", type="Person", name="BundleAuthor", sources=["doc-b-1"], created_at=5.0), kb_id=0)
        prop = dbm.upsert_proposition(d_conn, kb_id=0, subject_entity_id="ent-b-1", predicate="observation", literal_text="preexisting prop")
        dbm.add_proposition_evidence(d_conn, proposition_id=prop["id"], kb_id=0, document_id="doc-b-1", quote="Keep raw")
    finally:
        d_conn.close()

    res = import_graph_bundle(dst_db, bundle_info.filepath, target_kb_id=0)
    assert res["entities_count"] == 2
    assert res["relations_count"] == 1
    assert res["documents_count"] == 1

    verify = dbm.connect(dst_db)
    try:
        props = dbm.list_entity_propositions(verify, "ent-b-1", kb_id=0)
        assert any(p["id"] == prop["id"] for p in props)
        matched = [p for p in props if p["id"] == prop["id"]][0]
        assert matched["evidence"][0]["document_id"] == "doc-b-1"
        rel_row = verify.execute("SELECT origin FROM relations WHERE id = 'rel-b-1'").fetchone()
        assert rel_row is not None and rel_row["origin"] == "asserted"
    finally:
        verify.close()


def test_v66_schema_parity_and_idempotent_v65_migration(tmp_path: Path) -> None:
    # The step of version 66 is in each later version too.
    assert dbm.SCHEMA_VERSION >= 66
    fresh_db = tmp_path / "fresh.db"
    upgraded_db = tmp_path / "upgraded.db"

    f_conn = dbm.connect(fresh_db)
    try:
        dbm.init_db(f_conn)
        assert dbm.stored_schema_version(f_conn) == dbm.SCHEMA_VERSION
        fresh_tables = {r[0] for r in f_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        fresh_indexes = {r[0] for r in f_conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
        fresh_prop_triggers = [(str(r[0]), str(r[1])) for r in f_conn.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger' AND name LIKE 'proposition_evidence_%' ORDER BY name").fetchall()]
        assert len(fresh_prop_triggers) == 2
        fresh_rel_cols = dbm._column_names(f_conn, "relations")
        fresh_prop_cols = dbm._column_names(f_conn, "propositions")
        fresh_ev_cols = dbm._column_names(f_conn, "proposition_evidence")
    finally:
        f_conn.close()

    # Build upgraded_db, downgrade to v65 with legacy observations, temporal props, malformed props, missing doc, and orphan relation.
    u_conn = dbm.connect(upgraded_db)
    try:
        dbm.init_db(u_conn)
        _seed_kb(u_conn, 2, knowledge_type="real")
        u_conn.close()
    except Exception:
        u_conn.close()
        raise

    raw = sqlite3.connect(str(upgraded_db))
    try:
        raw.row_factory = sqlite3.Row
        raw.execute("PRAGMA foreign_keys = OFF;")
        now = 1700000000.0
        raw.execute("INSERT INTO documents (id, kb_id, url, title, raw_text, fetched_at, extraction_status) VALUES ('doc-v65-ok', 2, 'https://example.com/ok', 'OK', 'text', ?, 'extracted')", (now,))
        raw.execute("INSERT INTO entities (id, kb_id, type, name, norm_name, aliases, props, observations, sources, provisional, created_at, updated_at) VALUES ('ent-v65-a', 2, 'Tool', 'ToolAlpha', 'toolalpha', '[]', '{}', ?, ?, 0, ?, ?)", (json.dumps(["Obs one.", "Obs one.", "  Obs two.  "]), json.dumps(["doc-v65-ok"]), now, now))
        raw.execute("INSERT INTO entities (id, kb_id, type, name, norm_name, aliases, props, observations, sources, provisional, created_at, updated_at) VALUES ('ent-v65-b', 2, 'Person', 'Alice', 'alice', '[]', '{}', '[]', ?, 0, ?, ?)", (json.dumps(["doc-v65-ok"]), now, now))
        raw.execute("INSERT INTO entities (id, kb_id, type, name, norm_name, aliases, props, observations, sources, provisional, created_at, updated_at) VALUES ('ent-v65-c', 2, 'Org', 'OrgBeta', 'orgbeta', '[]', '{}', '[]', ?, 0, ?, ?)", (json.dumps(["doc-v65-ok"]), now, now))

        raw.execute("INSERT INTO relations (id, kb_id, type, source_id, target_id, confidence, props, sources, provisional, created_at) VALUES ('rel-valid', 2, 'authored_by', 'ent-v65-a', 'ent-v65-b', 1.4, ?, ?, 0, ?)", (json.dumps({"fact": "Alice authored ToolAlpha", "valid_at": "2024-01-01", "invalid_at": "2025-01-01T02:00:00+02:00"}), json.dumps(["doc-v65-ok", "doc-v65-missing"]), now))
        raw.execute("INSERT INTO relations (id, kb_id, type, source_id, target_id, confidence, props, sources, provisional, created_at) VALUES ('rel-bad-temp', 2, 'uses', 'ent-v65-b', 'ent-v65-a', 0.8, ?, '[]', 0, ?)", (json.dumps({"valid_at": "not-a-date", "invalid_at": "2020-01-01"}), now))
        raw.execute("INSERT INTO relations (id, kb_id, type, source_id, target_id, confidence, props, sources, provisional, created_at) VALUES ('rel-inverted', 2, 'part_of', 'ent-v65-a', 'ent-v65-c', 0.7, ?, '[]', 0, ?)", (json.dumps({"valid_at": "2025-05-01", "invalid_at": "2024-01-01"}), now))
        raw.execute("INSERT INTO relations (id, kb_id, type, source_id, target_id, confidence, props, sources, provisional, created_at) VALUES ('rel-orphan', 2, 'uses', 'ent-v65-a', 'ent-missing-999', 0.5, '{}', '[]', 0, ?)", (now,))

        raw.execute("DROP TRIGGER IF EXISTS proposition_evidence_before_delete_document")
        raw.execute("DROP TRIGGER IF EXISTS proposition_evidence_before_delete_extraction")
        raw.execute("DROP TABLE IF EXISTS proposition_evidence")
        raw.execute("DROP TABLE IF EXISTS propositions")
        raw.execute("CREATE TABLE relations_v65 (id TEXT PRIMARY KEY, kb_id INTEGER NOT NULL DEFAULT 0, type TEXT NOT NULL, source_id TEXT NOT NULL, target_id TEXT NOT NULL, confidence REAL NOT NULL DEFAULT 1.0, props TEXT NOT NULL DEFAULT '{}', sources TEXT NOT NULL DEFAULT '[]', provisional INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL DEFAULT 0, UNIQUE(kb_id, type, source_id, target_id))")
        raw.execute("INSERT INTO relations_v65 (id, kb_id, type, source_id, target_id, confidence, props, sources, provisional, created_at) SELECT id, kb_id, type, source_id, target_id, confidence, props, sources, provisional, created_at FROM relations")
        raw.execute("DROP TABLE relations")
        raw.execute("ALTER TABLE relations_v65 RENAME TO relations")
        raw.execute("UPDATE meta SET value = '65' WHERE key = 'schema_version'")
        raw.commit()
    finally:
        raw.close()

    # Run init_db twice + direct _migrate_v66_tbox_propositions once to verify A3 idempotency (including NULL fields).
    counts_per_run: list[tuple[int, int]] = []
    for _ in range(2):
        c = dbm.connect(upgraded_db)
        try:
            dbm.init_db(c)
            assert dbm.stored_schema_version(c) == dbm.SCHEMA_VERSION
            counts_per_run.append((c.execute("SELECT COUNT(*) FROM propositions").fetchone()[0], c.execute("SELECT COUNT(*) FROM proposition_evidence").fetchone()[0]))
        finally:
            c.close()

    c = dbm.connect(upgraded_db)
    try:
        dbm._migrate_v66_tbox_propositions(c)
        c.commit()
        counts_per_run.append((c.execute("SELECT COUNT(*) FROM propositions").fetchone()[0], c.execute("SELECT COUNT(*) FROM proposition_evidence").fetchone()[0]))

        assert len(set(counts_per_run)) == 1
        assert counts_per_run[0] == (5, 2)

        # Verify schema parity between fresh init_db and v65 -> v66 upgrade.
        assert {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()} == fresh_tables
        assert {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()} >= fresh_indexes
        upgraded_prop_triggers = [(str(r[0]), str(r[1])) for r in c.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger' AND name LIKE 'proposition_evidence_%' ORDER BY name").fetchall()]
        assert upgraded_prop_triggers == fresh_prop_triggers
        assert dbm._column_names(c, "relations") == fresh_rel_cols
        assert dbm._column_names(c, "propositions") == fresh_prop_cols
        assert dbm._column_names(c, "proposition_evidence") == fresh_ev_cols

        # Verify deterministic IDs, normalized bounds, confidence clamp, non-destructive observations, and orphan skip.
        expected_rel_id = dbm.deterministic_proposition_id(kb_id=2, subject_entity_id="ent-v65-a", predicate="authored_by", object_entity_id="ent-v65-b", literal_text="Alice authored ToolAlpha", valid_from="2024-01-01T00:00:00Z", valid_to="2025-01-01T00:00:00Z", origin="asserted")
        assert expected_rel_id.startswith("prop_") and len(expected_rel_id) == 29

        a_props = dbm.list_entity_propositions(c, "ent-v65-a", kb_id=2, direction="subject")
        by_id = {p["id"]: p for p in a_props}
        assert expected_rel_id in by_id
        rel_p = by_id[expected_rel_id]
        assert rel_p["confidence"] == 1.0
        assert rel_p["valid_from"] == "2024-01-01T00:00:00Z"
        assert rel_p["valid_to"] == "2025-01-01T00:00:00Z"
        assert sorted(ev["document_id"] or "" for ev in rel_p["evidence"]) == ["", "doc-v65-ok"]

        obs_texts = sorted(p["literal_text"] for p in a_props if p["predicate"] == "observation")
        assert obs_texts == ["Obs one.", "Obs two."]
        ent_obs_raw = json.loads(c.execute("SELECT observations FROM entities WHERE id = 'ent-v65-a'").fetchone()[0])
        assert ent_obs_raw == ["Obs one.", "Obs one.", "  Obs two.  "]

        bad_temp_prop = c.execute("SELECT valid_from, valid_to FROM propositions WHERE subject_entity_id='ent-v65-b' AND predicate='uses'").fetchone()
        assert bad_temp_prop is not None and bad_temp_prop["valid_from"] is None and bad_temp_prop["valid_to"] == "2020-01-01T00:00:00Z"

        inv_prop = c.execute("SELECT valid_from, valid_to FROM propositions WHERE subject_entity_id='ent-v65-a' AND predicate='part_of'").fetchone()
        assert inv_prop is not None and inv_prop["valid_from"] is None and inv_prop["valid_to"] is None

        assert c.execute("SELECT COUNT(*) FROM propositions WHERE object_entity_id='ent-missing-999'").fetchone()[0] == 0
    finally:
        c.close()


def test_upsert_relation_proposition_queries_and_lifecycle(tmp_path: Path) -> None:
    conn = dbm.connect(tmp_path / "claire.db")
    try:
        dbm.init_db(conn)
        _seed_kb(conn, 1)
        assert set(dbm.counts(conn)) == {"documents", "entities", "relations", "embeddings", "proposals", "jobs", "raw_inbox", "extractions", "refresh_queue", "purged_tombstones"}

        d1 = Document(id="doc-1", url="https://example.com/1", title="D1", raw_text="Text 1")
        d2 = Document(id="doc-2", url="https://example.com/2", title="D2", raw_text="Text 2")
        dbm.insert_document(conn, d1, kb_id=1)
        dbm.insert_document(conn, d2, kb_id=1)

        e1 = Entity(id="e1", type="Framework", name="Fw1", sources=[d1.id])
        e2 = Entity(id="e2", type="Concept", name="Concept1", sources=[d1.id])
        dbm.upsert_entity(conn, e1, kb_id=1)
        dbm.upsert_entity(conn, e2, kb_id=1)

        # First insert via upsert_relation with temporal props and evidence.
        added1 = dbm.upsert_relation(conn, Relation(id="r1", type="implements", source_id=e1.id, target_id=e2.id, props={"fact": "Fw1 implements Concept1", "valid_at": "2022-01-01", "invalid_at": "2024-01-01"}, sources=[d1.id], confidence=0.7, provisional=True), kb_id=1, evidence=[{"document_id": d1.id, "quote": "Fw1 implements Concept1", "span_start": 0, "span_end": 23}])
        assert added1 is True

        # Second insert on same triple merges confidence, clears provisional, and preserves props/temporal bounds.
        added2 = dbm.upsert_relation(conn, Relation(id="r2", type="implements", source_id=e1.id, target_id=e2.id, props={"fact": "Fw1 implements Concept1", "note": "confirmed"}, sources=[d2.id], confidence=0.95, provisional=False), kb_id=1)
        assert added2 is False

        rel_row = conn.execute("SELECT confidence, provisional, props, sources, valid_from, valid_to FROM relations WHERE id = 'r1'").fetchone()
        assert rel_row is not None
        assert rel_row["confidence"] == 0.95
        assert rel_row["provisional"] == 0
        assert rel_row["valid_from"] == "2022-01-01T00:00:00Z"
        assert rel_row["valid_to"] == "2024-01-01T00:00:00Z"
        assert json.loads(rel_row["props"])["note"] == "confirmed"
        assert json.loads(rel_row["sources"]) == ["doc-1", "doc-2"]

        # Add an inferred proposition and test filters: as_of, include_inferred, include_superseded, direction.
        inf_prop = dbm.upsert_proposition(conn, kb_id=1, subject_entity_id=e1.id, predicate="uses", object_entity_id=e2.id, origin="rule_inferred", rule_id="RULE_SUBPROPERTY", valid_from="2023-01-01", valid_to="2025-01-01", confidence=0.8)
        subject_props = dbm.list_entity_propositions(conn, e1.id, kb_id=1, direction="subject", include_inferred=True)
        assert len(subject_props) == 2
        assert sorted(ev["document_id"] for ev in subject_props[0]["evidence"]) == ["doc-1", "doc-2"]
        assert len(dbm.list_entity_propositions(conn, e1.id, kb_id=1, direction="subject", include_inferred=False)) == 1
        assert len(dbm.list_entity_propositions(conn, e2.id, kb_id=1, direction="object")) == 2
        assert len(dbm.list_entity_propositions(conn, e1.id, kb_id=1, as_of="2022-06-01")) == 1
        assert len(dbm.list_entity_propositions(conn, e1.id, kb_id=1, as_of="2024-01-01")) == 1  # half-open excludes 2024-01-01 on r1

        assert dbm.set_proposition_contradiction_group(conn, [inf_prop["id"]], "cg-1", kb_id=1) == 1
        assert len(dbm.list_kb_propositions(conn, 1, only_contradictions=True)) == 1

        assert dbm.supersede_proposition(conn, inf_prop["id"], kb_id=1, superseded_at=1234.0) is True
        assert len(dbm.list_entity_propositions(conn, e1.id, kb_id=1, include_superseded=False)) == 1
        assert len(dbm.list_entity_propositions(conn, e1.id, kb_id=1, include_superseded=True)) == 2

        # Legacy dangling entity/doc compatibility in upsert_relation must not raise IntegrityError.
        assert dbm.upsert_relation(conn, Relation(id="r-legacy", type="uses", source_id=e1.id, target_id="ghost", sources=["doc-gone"]), kb_id=1) is True

        # Invalid temporal interval in upsert_relation raises TemporalValidationError (422).
        with pytest.raises(TemporalValidationError):
            dbm.upsert_relation(conn, Relation(id="r-bad", type="uses", source_id=e1.id, target_id=e2.id, props={"valid_at": "2025-01-01", "invalid_at": "2024-01-01"}), kb_id=1)

        # reset_graph clears propositions and proposition_evidence even when foreign_keys = OFF.
        conn.execute("PRAGMA foreign_keys = OFF;")
        dbm.reset_graph(conn, kb_id=1)
        assert conn.execute("SELECT COUNT(*) FROM propositions WHERE kb_id = 1").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM proposition_evidence WHERE kb_id = 1").fetchone()[0] == 0
    finally:
        conn.close()


def test_proposition_evidence_delete_triggers_multi_doc_and_extraction(tmp_path: Path) -> None:
    conn = dbm.connect(tmp_path / "claire.db")
    try:
        dbm.init_db(conn)
        _seed_kb(conn, 1)

        docs = [Document(id=f"doc-tr-{i}", url=f"https://example.com/tr-{i}", title=f"Doc {i}", raw_text=f"Body {i}") for i in range(1, 5)]
        for doc in docs:
            dbm.insert_document(conn, doc, kb_id=1)
        for i in range(1, 5):
            conn.execute("INSERT INTO extractions (id, kb_id, document_id, created_at) VALUES (?, 1, ?, 1.0)", (i, f"doc-tr-{i}"))

        e1 = Entity(id="ent-tr-1", type="Tool", name="TriggerTool", sources=["doc-tr-1"])
        e2 = Entity(id="ent-tr-2", type="Concept", name="TriggerConcept", sources=["doc-tr-1"])
        dbm.upsert_entity(conn, e1, kb_id=1)
        dbm.upsert_entity(conn, e2, kb_id=1)

        prop = dbm.upsert_proposition(conn, kb_id=1, subject_entity_id=e1.id, predicate="uses", object_entity_id=e2.id)
        prop_id = str(prop["id"])

        for i in range(1, 5):
            assert dbm.add_proposition_evidence(conn, proposition_id=prop_id, kb_id=1, document_id=f"doc-tr-{i}", extraction_id=i, quote=None) is True
            assert dbm.add_proposition_evidence(conn, proposition_id=prop_id, kb_id=1, document_id=f"doc-tr-{i}", extraction_id=i, quote="shared quote", span_start=0, span_end=12) is True

        # Add multiple extractions under the same document_id to test BEFORE DELETE ON extractions.
        conn.execute("INSERT INTO extractions (id, kb_id, document_id, created_at) VALUES (10, 1, 'doc-tr-1', 1.0)")
        conn.execute("INSERT INTO extractions (id, kb_id, document_id, created_at) VALUES (11, 1, 'doc-tr-1', 1.0)")
        assert dbm.add_proposition_evidence(conn, proposition_id=prop_id, kb_id=1, document_id="doc-tr-1", extraction_id=10, quote="same doc ext") is True
        assert dbm.add_proposition_evidence(conn, proposition_id=prop_id, kb_id=1, document_id="doc-tr-1", extraction_id=11, quote="same doc ext") is True
        conn.commit()

        # Sequential and single-statement IN (...) extraction deletes must not violate idx_proposition_evidence_dedup.
        conn.execute("DELETE FROM extractions WHERE id = 1")
        conn.execute("DELETE FROM extractions WHERE id IN (2, 3, 4, 10, 11)")
        conn.commit()
        after_ext_rows = conn.execute("SELECT document_id, extraction_id, quote FROM proposition_evidence WHERE proposition_id = ? ORDER BY id ASC", (prop_id,)).fetchall()
        assert all(r["extraction_id"] is None for r in after_ext_rows)
        assert len(after_ext_rows) == 9

        # Sequential and single-statement IN (...) document deletes must also succeed without IntegrityError.
        conn.execute("DELETE FROM documents WHERE id = 'doc-tr-1'")
        conn.execute("DELETE FROM documents WHERE id = 'doc-tr-2'")
        conn.execute("DELETE FROM documents WHERE id IN ('doc-tr-3', 'doc-tr-4')")
        conn.commit()

        surviving = conn.execute("SELECT document_id, extraction_id, span_start, span_end, quote FROM proposition_evidence WHERE proposition_id = ? ORDER BY COALESCE(quote, '') ASC", (prop_id,)).fetchall()
        assert [(r["document_id"], r["extraction_id"], r["span_start"], r["span_end"], r["quote"]) for r in surviving] == [
            (None, None, None, None, None),
            (None, None, None, None, "same doc ext"),
            (None, None, 0, 12, "shared quote"),
        ]
    finally:
        conn.close()


def test_purge_and_rollback_cleanup_proposition_evidence_and_asserted_orphans(tmp_path: Path) -> None:
    conn = dbm.connect(tmp_path / "claire.db")
    data_dir = tmp_path / "data"
    try:
        dbm.init_db(conn)
        _seed_kb(conn, 1)

        d1 = Document(id="doc-p-1", url="https://example.com/p1", title="P1", raw_text="Text 1")
        d2 = Document(id="doc-p-2", url="https://example.com/p2", title="P2", raw_text="Text 2")
        d3 = Document(id="doc-p-3", url="https://example.com/p3", title="P3", raw_text="Text 3")
        d_keep = Document(id="doc-p-keep", url="https://example.com/pkeep", title="PKeep", raw_text="Text Keep")
        for doc in (d1, d2, d3, d_keep):
            dbm.insert_document(conn, doc, kb_id=1)

        e1 = Entity(id="ent-p-1", type="Tool", name="PurgeTool", observations=["Stable observation"], sources=[d1.id, d2.id, d3.id, d_keep.id])
        e2 = Entity(id="ent-p-2", type="Concept", name="PurgeConcept", sources=[d1.id, d2.id, d3.id, d_keep.id])
        e3 = Entity(id="ent-p-3", type="Concept", name="RollbackConcept", sources=[d3.id])
        for ent in (e1, e2, e3):
            dbm.upsert_entity(conn, ent, kb_id=1)

        obs_prop = dbm.upsert_proposition(conn, kb_id=1, subject_entity_id=e1.id, predicate="observation", literal_text="Stable observation")
        dbm.add_proposition_evidence(conn, proposition_id=obs_prop["id"], kb_id=1, document_id=d1.id, quote="obs q1")
        inf_prop = dbm.upsert_proposition(conn, kb_id=1, subject_entity_id=e1.id, predicate="related_to", object_entity_id=e2.id, origin="rule_inferred", rule_id="RULE_SYM")
        dbm.add_proposition_evidence(conn, proposition_id=inf_prop["id"], kb_id=1, document_id=d1.id, quote="inf q1")
        shared_inf_prop = dbm.upsert_proposition(conn, kb_id=1, subject_entity_id=e2.id, predicate="related_to", object_entity_id=e1.id, origin="rule_inferred", rule_id="RULE_SYM")
        dbm.add_proposition_evidence(conn, proposition_id=shared_inf_prop["id"], kb_id=1, document_id=d1.id, quote="shared inf q1")
        dbm.add_proposition_evidence(conn, proposition_id=shared_inf_prop["id"], kb_id=1, document_id=d_keep.id, quote="shared inf keep")

        dbm.upsert_relation(conn, Relation(id="rel-shared", type="uses", source_id=e1.id, target_id=e2.id, sources=[d1.id]), kb_id=1)
        dbm.upsert_relation(conn, Relation(id="rel-shared-2", type="uses", source_id=e1.id, target_id=e2.id, sources=[d2.id]), kb_id=1)
        shared_prop_id = dbm.deterministic_proposition_id(kb_id=1, subject_entity_id=e1.id, predicate="uses", object_entity_id=e2.id, literal_text=None, valid_from=None, valid_to=None, origin="asserted")

        # Purge d1 while d2 still backs shared_prop_id and d_keep backs shared_inf_prop: sole-doc inf_prop is pruned, shared props & surviving observation are preserved.
        res1 = dbm.purge_document_cascade(conn, data_dir, [d1.id], kb_id=1, heal=False, vacuum=False)
        assert res1["deleted_proposition_evidence"] == 4
        assert conn.execute("SELECT document_id FROM proposition_evidence WHERE proposition_id = ?", (shared_prop_id,)).fetchall()[0]["document_id"] == d2.id
        assert conn.execute("SELECT 1 FROM propositions WHERE id = ?", (shared_prop_id,)).fetchone() is not None
        assert conn.execute("SELECT 1 FROM propositions WHERE id = ?", (obs_prop["id"],)).fetchone() is not None
        assert conn.execute("SELECT 1 FROM propositions WHERE id = ?", (inf_prop["id"],)).fetchone() is None
        assert conn.execute("SELECT 1 FROM propositions WHERE id = ?", (shared_inf_prop["id"],)).fetchone() is not None

        # Purge d2 (last supporting doc for shared_prop_id) with heal=True: d2 evidence and orphan asserted prop deleted; surviving observation & d_keep-backed shared_inf_prop preserved.
        res2 = dbm.purge_document_cascade(conn, data_dir, [d2.id], kb_id=1, heal=True, vacuum=False)
        assert res2["deleted_proposition_evidence"] == 1
        assert conn.execute("SELECT 1 FROM propositions WHERE id = ?", (shared_prop_id,)).fetchone() is None
        assert conn.execute("SELECT 1 FROM propositions WHERE id = ?", (obs_prop["id"],)).fetchone() is not None
        assert conn.execute("SELECT 1 FROM propositions WHERE id = ?", (shared_inf_prop["id"],)).fetchone() is not None

        # rollback_document_graph_contributions(..., prune_orphans=True) cleans evidence & sole-doc asserted/rule_inferred props while keeping surviving observation & d_keep-backed shared_inf_prop.
        dbm.upsert_relation(conn, Relation(id="rel-rb", type="implements", source_id=e1.id, target_id=e2.id, sources=[d3.id]), kb_id=1)
        rb_prop_id = dbm.deterministic_proposition_id(kb_id=1, subject_entity_id=e1.id, predicate="implements", object_entity_id=e2.id, literal_text=None, valid_from=None, valid_to=None, origin="asserted")
        rb_inf_prop = dbm.upsert_proposition(conn, kb_id=1, subject_entity_id=e1.id, predicate="integrates_with", object_entity_id=e2.id, origin="rule_inferred", rule_id="RULE_SYM")
        dbm.add_proposition_evidence(conn, proposition_id=rb_inf_prop["id"], kb_id=1, document_id=d3.id, quote="rb inf q3")
        dbm.add_proposition_evidence(conn, proposition_id=obs_prop["id"], kb_id=1, document_id=d3.id, quote="obs q3")
        dbm.add_proposition_evidence(conn, proposition_id=shared_inf_prop["id"], kb_id=1, document_id=d3.id, quote="inf q3")
        rb_res = dbm.rollback_document_graph_contributions(conn, [d3.id], prune_orphans=True, kb_id=1)
        assert rb_res["pruned_proposition_evidence"] == 4
        assert conn.execute("SELECT COUNT(*) FROM proposition_evidence WHERE document_id = ?", (d3.id,)).fetchone()[0] == 0
        assert conn.execute("SELECT 1 FROM propositions WHERE id = ?", (rb_prop_id,)).fetchone() is None
        assert conn.execute("SELECT 1 FROM propositions WHERE id = ?", (rb_inf_prop["id"],)).fetchone() is None
        assert conn.execute("SELECT 1 FROM propositions WHERE id = ?", (obs_prop["id"],)).fetchone() is not None
        assert conn.execute("SELECT 1 FROM propositions WHERE id = ?", (shared_inf_prop["id"],)).fetchone() is not None
    finally:
        conn.close()


def test_skip_redundant_bare_fallback_evidence_when_span_rich_exists(tmp_path: Path) -> None:
    conn = dbm.connect(tmp_path / "claire.db")
    try:
        dbm.init_db(conn)
        _seed_kb(conn, 1)

        d1 = Document(id="doc-span-1", url="https://example.com/s1", title="S1", raw_text="Bob uses Hammer daily.")
        dbm.insert_document(conn, d1, kb_id=1)
        e1 = Entity(id="ent-s-1", type="Person", name="Bob", sources=[d1.id])
        e2 = Entity(id="ent-s-2", type="Tool", name="Hammer", sources=[d1.id])
        dbm.upsert_entity(conn, e1, kb_id=1)
        dbm.upsert_entity(conn, e2, kb_id=1)

        assert dbm.upsert_relation(conn, Relation(id="rel-span", type="uses", source_id=e1.id, target_id=e2.id, sources=[d1.id]), kb_id=1, evidence=[{"document_id": d1.id, "quote": "Bob uses Hammer", "span_start": 0, "span_end": 15}]) is True
        prop_id = dbm.deterministic_proposition_id(kb_id=1, subject_entity_id=e1.id, predicate="uses", object_entity_id=e2.id, literal_text=None, valid_from=None, valid_to=None, origin="asserted")

        # Re-running init_db and upsert_relation without evidence must NOT add a duplicate bare fallback row.
        dbm.init_db(conn)
        assert dbm.upsert_relation(conn, Relation(id="rel-span-2", type="uses", source_id=e1.id, target_id=e2.id, sources=[d1.id]), kb_id=1) is False

        ev_rows = conn.execute("SELECT document_id, quote, span_start, span_end FROM proposition_evidence WHERE proposition_id = ? AND document_id = ?", (prop_id, d1.id)).fetchall()
        assert len(ev_rows) == 1
        assert ev_rows[0]["quote"] == "Bob uses Hammer"
        assert ev_rows[0]["span_start"] == 0 and ev_rows[0]["span_end"] == 15
    finally:
        conn.close()


def test_upsert_relation_temporal_envelope_and_rel_id_collision(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    conn = dbm.connect(tmp_path / "claire.db")
    try:
        dbm.init_db(conn)
        _seed_kb(conn, 1)
        _seed_kb(conn, 2)

        d1 = Document(id="doc-env-1", url="https://example.com/e1", title="E1", raw_text="T1")
        d2 = Document(id="doc-env-2", url="https://example.com/e2", title="E2", raw_text="T2")
        dbm.insert_document(conn, d1, kb_id=1)
        dbm.insert_document(conn, d2, kb_id=1)
        e1 = Entity(id="ent-env-1", type="Tool", name="EnvTool", sources=[d1.id])
        e2 = Entity(id="ent-env-2", type="Concept", name="EnvConcept", sources=[d1.id])
        e3 = Entity(id="ent-env-3", type="Concept", name="OtherConcept", sources=[d1.id])
        for ent in (e1, e2, e3):
            dbm.upsert_entity(conn, ent, kb_id=1)

        # Case 1: [2024-01-01, 2025-01-01) + [2025-06-01, None) -> ['2024-01-01T00:00:00Z', None) (no Invariant T3 inversion).
        assert dbm.upsert_relation(conn, Relation(id="r-env-1", type="uses", source_id=e1.id, target_id=e2.id, sources=[d1.id]), kb_id=1, valid_from="2024-01-01", valid_to="2025-01-01") is True
        assert dbm.upsert_relation(conn, Relation(id="r-env-2", type="uses", source_id=e1.id, target_id=e2.id, sources=[d2.id]), kb_id=1, valid_from="2025-06-01", valid_to=None) is False
        row1 = conn.execute("SELECT valid_from, valid_to FROM relations WHERE id = 'r-env-1'").fetchone()
        assert row1 is not None and row1["valid_from"] == "2024-01-01T00:00:00Z" and row1["valid_to"] is None

        # Case 2: [2024-01-01, 2025-01-01) + [2022-01-01, 2023-01-01) -> ['2022-01-01T00:00:00Z', '2025-01-01T00:00:00Z'), and untimed (None, None) preserves bounds.
        assert dbm.upsert_relation(conn, Relation(id="r-env-3", type="implements", source_id=e1.id, target_id=e2.id, sources=[d1.id]), kb_id=1, valid_from="2024-01-01", valid_to="2025-01-01") is True
        assert dbm.upsert_relation(conn, Relation(id="r-env-4", type="implements", source_id=e1.id, target_id=e2.id, sources=[d2.id]), kb_id=1, valid_from="2022-01-01", valid_to="2023-01-01") is False
        assert dbm.upsert_relation(conn, Relation(id="r-env-5", type="implements", source_id=e1.id, target_id=e2.id, sources=[d2.id]), kb_id=1) is False
        row2 = conn.execute("SELECT valid_from, valid_to FROM relations WHERE id = 'r-env-3'").fetchone()
        assert row2 is not None and row2["valid_from"] == "2022-01-01T00:00:00Z" and row2["valid_to"] == "2025-01-01T00:00:00Z"

        # Case 3: [2024-01-01, 2025-01-01) + (None, '2023-06-01') -> (None, '2025-01-01T00:00:00Z').
        assert dbm.upsert_relation(conn, Relation(id="r-env-6", type="part_of", source_id=e1.id, target_id=e3.id, sources=[d1.id]), kb_id=1, valid_from="2024-01-01", valid_to="2025-01-01") is True
        assert dbm.upsert_relation(conn, Relation(id="r-env-7", type="part_of", source_id=e1.id, target_id=e3.id, sources=[d2.id]), kb_id=1, valid_from=None, valid_to="2023-06-01") is False
        row3 = conn.execute("SELECT valid_from, valid_to FROM relations WHERE id = 'r-env-6'").fetchone()
        assert row3 is not None and row3["valid_from"] is None and row3["valid_to"] == "2025-01-01T00:00:00Z"

        # Case 4: Subsequent init_db emits zero temporal warnings.
        with caplog.at_level("WARNING"):
            dbm.init_db(conn)
        assert not any("temporal" in rec.message.lower() for rec in caplog.records)

        # Case 5: Active proposition sync excludes superseded intervals on subsequent upsert_relation.
        old_prop = dbm.upsert_proposition(conn, kb_id=1, subject_entity_id=e1.id, predicate="authored_by", object_entity_id=e3.id, valid_from="2020-01-01", valid_to="2021-01-01")
        assert dbm.upsert_relation(conn, Relation(id="r-env-sup", type="authored_by", source_id=e1.id, target_id=e3.id, sources=[d1.id]), kb_id=1, valid_from="2020-01-01", valid_to="2021-01-01") is True
        assert dbm.supersede_proposition(conn, str(old_prop["id"]), kb_id=1, superseded_at=500.0) is True
        assert dbm.upsert_relation(conn, Relation(id="r-env-sup-2", type="authored_by", source_id=e1.id, target_id=e3.id, sources=[d2.id]), kb_id=1, valid_from="2024-01-01", valid_to="2025-01-01") is False
        sup_row = conn.execute("SELECT valid_from, valid_to FROM relations WHERE id = 'r-env-sup'").fetchone()
        assert sup_row is not None and sup_row["valid_from"] == "2024-01-01T00:00:00Z" and sup_row["valid_to"] == "2025-01-01T00:00:00Z"

        # Case 6: rel.id collision guard raises ValueError without creating divergent propositions row; exact same-id re-upsert returns False.
        assert dbm.upsert_relation(conn, Relation(id="r-env-1", type="uses", source_id=e1.id, target_id=e2.id, sources=[d1.id]), kb_id=1) is False
        with pytest.raises(ValueError, match="already exists"):
            dbm.upsert_relation(conn, Relation(id="r-env-1", type="related_to", source_id=e1.id, target_id=e3.id, sources=[d1.id]), kb_id=1)
        assert conn.execute("SELECT COUNT(*) FROM relations WHERE type = 'related_to' AND source_id = ? AND target_id = ?", (e1.id, e3.id)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM propositions WHERE predicate = 'related_to' AND subject_entity_id = ? AND object_entity_id = ?", (e1.id, e3.id)).fetchone()[0] == 0
    finally:
        conn.close()


def test_large_scale_proposition_hydration_and_contradiction_group_chunking(tmp_path: Path) -> None:
    conn = dbm.connect(tmp_path / "claire.db")
    try:
        dbm.init_db(conn)
        _seed_kb(conn, 1)

        doc = Document(id="doc-bulk-1", url="https://example.com/bulk", title="Bulk", raw_text="Bulk text")
        dbm.insert_document(conn, doc, kb_id=1)
        ent = Entity(id="ent-bulk-1", type="Concept", name="BulkConcept", sources=[doc.id])
        dbm.upsert_entity(conn, ent, kb_id=1)

        prop_ids: list[str] = []
        for idx in range(1150):
            prop = dbm.upsert_proposition(conn, kb_id=1, subject_entity_id=ent.id, predicate="observation", literal_text=f"Bulk fact {idx:04d}", recorded_at=1000.0 + idx, commit=False)
            pid = str(prop["id"])
            prop_ids.append(pid)
            dbm.add_proposition_evidence(conn, proposition_id=pid, kb_id=1, document_id=doc.id, quote=f"q-{idx}", commit=False)
        conn.commit()

        hydrated = dbm.list_entity_propositions(conn, ent.id, kb_id=1)
        assert len(hydrated) == 1150
        assert all(len(p["evidence"]) == 1 for p in hydrated)

        updated = dbm.set_proposition_contradiction_group(conn, prop_ids, "cg-bulk", kb_id=1)
        assert updated == 1150
        assert len(dbm.list_kb_propositions(conn, 1, only_contradictions=True)) == 1150

        # Also exercise > 500 proposition cleanup chunking in _cleanup_document_proposition_evidence.
        assert dbm._cleanup_document_proposition_evidence(conn, [doc.id], kb_id=1) == 1150
    finally:
        conn.close()


def test_graph_bundle_skips_superseded_relations_and_reconciles_propositions_on_import(tmp_path: Path) -> None:
    from claire.store import inference as tbox_inference

    (tmp_path / "src_data").mkdir(exist_ok=True)
    src_db = tmp_path / "src_data" / "src.db"
    dst_db = tmp_path / "dst.db"

    s_conn = dbm.connect(src_db)
    try:
        dbm.init_db(s_conn)
        d1 = Document(id="doc-gb-1", url="https://example.com/gb1", title="GB1", raw_text="Body 1", source_type="web", fetched_at=10.0)
        dbm.insert_document(s_conn, d1, kb_id=0)
        e1 = Entity(id="ent-gb-1", type="Tool", name="ObsTool", observations=["important capability"], sources=[d1.id], created_at=10.0)
        e2 = Entity(id="ent-gb-2", type="Tool", name="PartnerTool", observations=["partner capability"], sources=[d1.id], created_at=10.0)
        dbm.upsert_entity(s_conn, e1, kb_id=0)
        dbm.upsert_entity(s_conn, e2, kb_id=0)
        dbm.upsert_relation(s_conn, Relation(id="rel-active", type="integrates_with", source_id=e1.id, target_id=e2.id, sources=[d1.id], confidence=0.9), kb_id=0)
        dbm.upsert_relation(s_conn, Relation(id="rel-superseded", type="part_of", source_id=e1.id, target_id=e2.id, sources=[d1.id], confidence=0.8), kb_id=0)
        s_conn.execute("UPDATE relations SET superseded_at = 99.0 WHERE id = 'rel-superseded'")
        s_conn.commit()
    finally:
        s_conn.close()

    src_settings = Settings(CLAIRE_DB_PATH=str(src_db), CLAIRE_PROVIDER="mock", CLAIRE_ENVIRONMENT="development")
    bundle_info = create_graph_bundle(src_settings, kb_id=0, output_path=tmp_path / "bundle.tar.zst")
    assert bundle_info.relations_count == 1

    res = import_graph_bundle(dst_db, bundle_info.filepath, target_kb_id=0)
    assert res["relations_count"] == 1

    verify = dbm.connect(dst_db)
    try:
        rels = verify.execute("SELECT id, type, origin, superseded_at FROM relations WHERE kb_id = 0 ORDER BY id").fetchall()
        assert [(str(r["id"]), str(r["type"]), r["superseded_at"]) for r in rels] == [("rel-active", "integrates_with", None), (next(str(r["id"]) for r in rels if str(r["id"]) != "rel-active"), "integrates_with", None)]
        assert verify.execute("SELECT 1 FROM relations WHERE id = 'rel-superseded'").fetchone() is None

        props = dbm.list_kb_propositions(verify, 0)
        obs_texts = sorted(p["literal_text"] for p in props if p["predicate"] == "observation")
        assert obs_texts == ["important capability", "partner capability"]
        rel_props = [p for p in props if p["predicate"] == "integrates_with"]
        assert len(rel_props) == 2
        assert {p["origin"] for p in rel_props} == {"asserted", "rule_inferred"}
        assert any(ev["document_id"] == d1.id for p in rel_props if p["origin"] == "asserted" for ev in p["evidence"])

        # Re-importing the same bundle and calling reconcile_kb are both idempotent.
        res2 = import_graph_bundle(dst_db, bundle_info.filepath, target_kb_id=0)
        assert res2["relations_count"] == 1
        rep = tbox_inference.reconcile_kb(verify, kb_id=0, dry_run=False)
        assert rep.backfilled_propositions == 0 and rep.symmetry_added == 0
    finally:
        verify.close()


def test_tier5_graph_bundle_preserves_temporal_fact_rule_inferred_and_evidence(tmp_path: Path) -> None:
    import hashlib
    import io
    import tarfile
    from compression import zstd
    from claire.store import inference as tbox_inference

    (tmp_path / "src_data").mkdir(exist_ok=True)
    src_db = tmp_path / "src_data" / "src.db"
    dst_db = tmp_path / "dst.db"
    legacy_dst_db = tmp_path / "legacy_dst.db"

    s_conn = dbm.connect(src_db)
    try:
        dbm.init_db(s_conn)
        d1 = Document(id="doc-f7-1", url="https://example.com/f7-1", title="F7 Doc 1", raw_text="X1 part of X2 in 2020. EA is part of EB in 2020-2021.", source_type="web", fetched_at=10.0)
        d2 = Document(id="doc-f7-2", url="https://example.com/f7-2", title="F7 Doc 2", raw_text="X2 part of X1 in 2021. EB is part of EC in 2021-2022.", source_type="web", fetched_at=20.0)
        dbm.insert_document(s_conn, d1, kb_id=0)
        dbm.insert_document(s_conn, d2, kb_id=0)

        # Each unit is judged real: the target is a real knowledge base (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9).
        for eid, name in (("x1", "X1"), ("x2", "X2"), ("ea", "EA"), ("eb", "EB"), ("ec", "EC")):
            dbm.upsert_entity(s_conn, Entity(id=eid, type="Tool", name=name, sources=[d1.id, d2.id], created_at=10.0, worldview="real"), kb_id=0)

        # Disjoint historical inverse pair (must have 0 contradictions after bundle round-trip).
        dbm.upsert_relation(s_conn, Relation(id="r-x12", type="part_of", source_id="x1", target_id="x2", props={}, sources=[d1.id], confidence=0.9), kb_id=0, origin="asserted", valid_from="2020-01-01", valid_to="2021-01-01", literal_text="X1 part of X2", evidence=[{"document_id": d1.id, "quote": "X1 part of X2 in 2020.", "span_start": 0, "span_end": 22}], worldview="real")
        dbm.upsert_relation(s_conn, Relation(id="r-x21", type="part_of", source_id="x2", target_id="x1", props={}, sources=[d2.id], confidence=0.9), kb_id=0, origin="asserted", valid_from="2021-01-01", valid_to="2022-01-01", literal_text="X2 part of X1", evidence=[{"document_id": d2.id, "quote": "X2 part of X1 in 2021.", "span_start": 0, "span_end": 22}], worldview="real")

        # 2-hop chain generating RULE_TRANSITIVE_2HOP with overlapping temporal bounds [2021-01-01, 2022-01-01).
        dbm.upsert_relation(s_conn, Relation(id="r-ab", type="part_of", source_id="ea", target_id="eb", props={}, sources=[d1.id], confidence=0.9), kb_id=0, origin="asserted", valid_from="2020-01-01", valid_to="2022-01-01", literal_text="EA is part of EB in 2020-2021", worldview="real")
        dbm.upsert_relation(s_conn, Relation(id="r-bc", type="part_of", source_id="eb", target_id="ec", props={}, sources=[d2.id], confidence=0.8), kb_id=0, origin="asserted", valid_from="2021-01-01", valid_to="2023-01-01", literal_text="EB is part of EC in 2021-2022", worldview="real")

        rep = tbox_inference.reconcile_kb(s_conn, kb_id=0, dry_run=False, max_hops=2)
        assert rep.transitive_added == 1
        assert rep.contradictions_found == 0
        s_conn.commit()
    finally:
        s_conn.close()

    src_settings = Settings(_env_file=None, CLAIRE_DB_PATH=str(src_db), CLAIRE_PROVIDER="mock", CLAIRE_ENVIRONMENT="development")
    bundle_info = create_graph_bundle(src_settings, kb_id=0, output_path=tmp_path / "f7_bundle.tar.zst")
    assert bundle_info.relations_count == 5

    # Import into a fresh v66 DB under a DIFFERENT target_kb_id (2) to verify deterministic ID recomputation & FK safety.
    d_conn = dbm.connect(dst_db)
    try:
        dbm.init_db(d_conn)
        _seed_kb(d_conn, 2, knowledge_type="real")
    finally:
        d_conn.close()

    res = import_graph_bundle(dst_db, bundle_info.filepath, target_kb_id=2)
    assert res["relations_count"] == 5

    verify = dbm.connect(dst_db)
    try:
        rel_map = {(str(r["source_id"]), str(r["type"]), str(r["target_id"])): dict(r) for r in verify.execute("SELECT * FROM relations WHERE kb_id = 2").fetchall()}
        assert rel_map[("x1", "part_of", "x2")]["origin"] == "asserted"
        assert rel_map[("x1", "part_of", "x2")]["rule_id"] is None
        assert rel_map[("x1", "part_of", "x2")]["valid_from"] == "2020-01-01T00:00:00Z"
        assert rel_map[("x1", "part_of", "x2")]["valid_to"] == "2021-01-01T00:00:00Z"
        assert rel_map[("x2", "part_of", "x1")]["valid_from"] == "2021-01-01T00:00:00Z"
        assert rel_map[("x2", "part_of", "x1")]["valid_to"] == "2022-01-01T00:00:00Z"
        assert rel_map[("ea", "part_of", "ec")]["origin"] == "rule_inferred"
        assert rel_map[("ea", "part_of", "ec")]["rule_id"] == "RULE_TRANSITIVE_2HOP"
        assert rel_map[("ea", "part_of", "ec")]["valid_from"] == "2021-01-01T00:00:00Z"
        assert rel_map[("ea", "part_of", "ec")]["valid_to"] == "2022-01-01T00:00:00Z"

        props = dbm.list_kb_propositions(verify, 2)
        prop_map = {(p["subject_entity_id"], p["predicate"], p["object_entity_id"]): p for p in props}
        assert prop_map[("x1", "part_of", "x2")]["literal_text"] == "X1 part of X2"
        assert prop_map[("x1", "part_of", "x2")]["valid_from"] == "2020-01-01T00:00:00Z"
        assert prop_map[("x1", "part_of", "x2")]["valid_to"] == "2021-01-01T00:00:00Z"
        assert prop_map[("x1", "part_of", "x2")]["evidence"][0]["quote"] == "X1 part of X2 in 2020."
        assert prop_map[("x1", "part_of", "x2")]["evidence"][0]["span_end"] == 22
        assert prop_map[("x2", "part_of", "x1")]["literal_text"] == "X2 part of X1"
        assert prop_map[("ea", "part_of", "eb")]["literal_text"] == "EA is part of EB in 2020-2021"
        assert prop_map[("eb", "part_of", "ec")]["literal_text"] == "EB is part of EC in 2021-2022"
        assert prop_map[("ea", "part_of", "ec")]["origin"] == "rule_inferred"
        assert prop_map[("ea", "part_of", "ec")]["rule_id"] == "RULE_TRANSITIVE_2HOP"
        assert prop_map[("ea", "part_of", "ec")]["valid_from"] == "2021-01-01T00:00:00Z"
        assert prop_map[("ea", "part_of", "ec")]["valid_to"] == "2022-01-01T00:00:00Z"
        assert all(p["contradiction_group_id"] is None for p in props)

        # Re-running reconcile_kb does not duplicate or overwrite imported rule_inferred edges.
        rep_after = tbox_inference.reconcile_kb(verify, kb_id=2, dry_run=False, max_hops=2)
        assert rep_after.backfilled_propositions == 0 and rep_after.transitive_added == 0 and rep_after.contradictions_found == 0
    finally:
        verify.close()

    # Legacy bundle compatibility: a bundle of format 5 of a shared real knowledge base (no v66 relations columns, no propositions tables, no worldview of a unit) still imports; its units stay not judged (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md U9 gives them the type of the target).
    legacy_bundle = tmp_path / "legacy_f7_bundle.tar.zst"
    with tarfile.open(fileobj=zstd.ZstdFile(bundle_info.filepath, "rb"), mode="r|") as tar_in:
        members: list[tuple[str, bytes]] = []
        for m in tar_in:
            f_mem = tar_in.extractfile(m)
            if f_mem is not None:
                members.append((m.name, f_mem.read()))
    manifest_name, manifest_raw = next((n, b) for n, b in members if n.endswith("manifest.json"))
    db_name, db_raw = next((n, b) for n, b in members if n.endswith("graph_export.db"))
    legacy_export_db = tmp_path / "legacy_graph_export.db"
    legacy_export_db.write_bytes(db_raw)
    l_conn = sqlite3.connect(str(legacy_export_db))
    l_conn.execute("DROP TABLE IF EXISTS proposition_evidence")
    l_conn.execute("DROP TABLE IF EXISTS propositions")
    l_conn.execute("CREATE TABLE relations_legacy (id TEXT PRIMARY KEY, type TEXT NOT NULL, source_id TEXT NOT NULL, target_id TEXT NOT NULL, confidence REAL DEFAULT 1.0, props TEXT, sources TEXT, provisional INTEGER DEFAULT 0, created_at REAL)")
    l_conn.execute("INSERT INTO relations_legacy SELECT id, type, source_id, target_id, confidence, props, sources, provisional, created_at FROM relations")
    l_conn.execute("DROP TABLE relations")
    l_conn.execute("ALTER TABLE relations_legacy RENAME TO relations")
    l_conn.execute("ALTER TABLE entities DROP COLUMN worldview")
    l_conn.execute("UPDATE kb_metadata SET is_personal = 0, knowledge_type = 'real', effective_knowledge_type = 'real'")
    l_conn.commit()
    l_conn.close()
    new_db_bytes = legacy_export_db.read_bytes()
    manifest_obj = json.loads(manifest_raw.decode("utf-8"))
    manifest_obj.update({"bundle_version": 5, "knowledge_type": "real", "effective_knowledge_type": "real", "graph_export_sha256": hashlib.sha256(new_db_bytes).hexdigest()})
    new_manifest_bytes = json.dumps(manifest_obj, indent=2, ensure_ascii=False).encode("utf-8")
    with open(legacy_bundle, "wb") as f_out:
        with zstd.ZstdFile(f_out, "wb", level=3) as zw:
            with tarfile.open(fileobj=zw, mode="w|") as tar_out:
                for arcname, payload in ((manifest_name, new_manifest_bytes), (db_name, new_db_bytes)):
                    ti = tarfile.TarInfo(name=arcname)
                    ti.size = len(payload)
                    ti.mode = 0o644
                    tar_out.addfile(ti, io.BytesIO(payload))

    ld_conn = dbm.connect(legacy_dst_db)
    try:
        dbm.init_db(ld_conn)
        _seed_kb(ld_conn, 2, knowledge_type="real")
    finally:
        ld_conn.close()
    legacy_res = import_graph_bundle(legacy_dst_db, legacy_bundle, target_kb_id=2)
    assert (legacy_res["bundle_version"], legacy_res["relations_count"], legacy_res["dropped_statements"]) == (5, 5, 0)
    l_verify = dbm.connect(legacy_dst_db)
    try:
        assert len(dbm.list_kb_propositions(l_verify, 2)) == 5
        assert {r[0] for r in l_verify.execute("SELECT worldview FROM entities WHERE kb_id = 2")} == {None}
        assert {r[0] for r in l_verify.execute("SELECT worldview FROM relations WHERE kb_id = 2")} == {None}
    finally:
        l_verify.close()


def test_tier5_import_graph_bundle_merges_relation_triple_collisions_and_origin_precedence(tmp_path: Path) -> None:
    from claire.store import inference as tbox_inference

    (tmp_path / "src_data").mkdir(exist_ok=True)
    src_db = tmp_path / "src_data" / "src.db"
    dst_db = tmp_path / "dst.db"

    s_conn = dbm.connect(src_db)
    try:
        dbm.init_db(s_conn)
        d_src = Document(id="doc-f9-src", url="https://example.com/f9-src", title="F9 Src", raw_text="Src text", source_type="web", fetched_at=10.0)
        dbm.insert_document(s_conn, d_src, kb_id=0)
        # Each unit is judged real: the target is a real knowledge base (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9).
        for eid, name in (("ea", "EA"), ("eb", "EB"), ("ec", "EC"), ("ed", "ED")):
            if eid == "ea":
                dbm.upsert_entity(s_conn, Entity(id=eid, type="Tool", name=name, aliases=["SRC_A"], props={"same_as": ["wd:Q2"], "src_prop": "src_val"}, observations=["src obs"], sources=[d_src.id], created_at=10.0, worldview="real"), kb_id=0)
            else:
                dbm.upsert_entity(s_conn, Entity(id=eid, type="Tool", name=name, sources=[d_src.id], created_at=10.0, worldview="real"), kb_id=0)
        # The worldview of an observation is in its proposition (Section 6); without it, the v66 backfill of `init_db` makes a proposition that is not judged.
        dbm.upsert_proposition(s_conn, kb_id=0, subject_entity_id="ea", predicate="observation", literal_text="src obs", recorded_at=10.0, worldview="real", commit=False)

        # Case 1 (different id): src has rule_inferred (ea -> eb), dst will have asserted under a different relation id.
        dbm.upsert_relation(s_conn, Relation(id="rel-src-1", type="part_of", source_id="ea", target_id="eb", props={"src_note": "inferred"}, sources=[d_src.id], confidence=0.6, provisional=True), kb_id=0, origin="rule_inferred", rule_id="RULE_TRANSITIVE_2HOP", valid_from="2022-01-01", valid_to="2023-01-01", worldview="real")
        # Case 2 (same id): src has rule_inferred (ec -> ed), dst will have asserted under the same relation id.
        dbm.upsert_relation(s_conn, Relation(id="rel-same-id", type="uses", source_id="ec", target_id="ed", props={"src_note": "same_id"}, sources=[d_src.id], confidence=0.5), kb_id=0, origin="rule_inferred", rule_id="RULE_SYMMETRY", valid_from="2022-01-01", valid_to="2023-01-01", worldview="real")
        # Case 3 (different id, upgrade): src has asserted (eb -> ed), dst will have rule_inferred under a different relation id.
        dbm.upsert_relation(s_conn, Relation(id="rel-src-upgrade", type="uses", source_id="eb", target_id="ed", props={"src_note": "asserted"}, sources=[d_src.id], confidence=0.95), kb_id=0, origin="asserted", valid_from="2020-01-01", valid_to="2021-01-01", worldview="real")
        s_conn.commit()
    finally:
        s_conn.close()

    src_settings = Settings(_env_file=None, CLAIRE_DB_PATH=str(src_db), CLAIRE_PROVIDER="mock", CLAIRE_ENVIRONMENT="development")
    bundle_info = create_graph_bundle(src_settings, kb_id=0, output_path=tmp_path / "f9_bundle.tar.zst")

    d_conn = dbm.connect(dst_db)
    try:
        dbm.init_db(d_conn)
        _seed_kb(d_conn, 2, knowledge_type="real")
        d_dst = Document(id="doc-f9-dst", url="https://example.com/f9-dst", title="F9 Dst", raw_text="Dst text", source_type="web", fetched_at=5.0)
        dbm.insert_document(d_conn, d_dst, kb_id=2)
        for eid, name in (("ea", "EA"), ("eb", "EB"), ("ec", "EC"), ("ed", "ED")):
            if eid == "ea":
                dbm.upsert_entity(d_conn, Entity(id=eid, type="Tool", name=name, aliases=["DST_A"], props={"same_as": ["wd:Q1"], "dst_prop": "dst_val"}, observations=["dst obs"], sources=[d_dst.id], created_at=5.0), kb_id=2)
            else:
                dbm.upsert_entity(d_conn, Entity(id=eid, type="Tool", name=name, sources=[d_dst.id], created_at=5.0), kb_id=2)

        dbm.upsert_relation(d_conn, Relation(id="rel-dst-existing", type="part_of", source_id="ea", target_id="eb", props={"dst_note": "existing"}, sources=[d_dst.id], confidence=0.85, provisional=False), kb_id=2, origin="asserted", valid_from="2020-01-01", valid_to="2021-01-01", evidence=[{"document_id": d_dst.id, "quote": "Dst part_of"}])
        dbm.upsert_relation(d_conn, Relation(id="rel-same-id", type="uses", source_id="ec", target_id="ed", props={"dst_note": "existing_same"}, sources=[d_dst.id], confidence=0.9, provisional=False), kb_id=2, origin="asserted", valid_from="2020-01-01", valid_to="2021-01-01")
        dbm.upsert_relation(d_conn, Relation(id="rel-dst-inferred", type="uses", source_id="eb", target_id="ed", props={"dst_note": "inferred"}, sources=[d_dst.id], confidence=0.4, provisional=True), kb_id=2, origin="rule_inferred", rule_id="RULE_TRANSITIVE_2HOP", valid_from="2022-01-01", valid_to="2023-01-01")
        d_conn.commit()
    finally:
        d_conn.close()

    res = import_graph_bundle(dst_db, bundle_info.filepath, target_kb_id=2)
    assert res["relations_count"] == 3

    verify = dbm.connect(dst_db)
    try:
        rel_ab = verify.execute("SELECT * FROM relations WHERE kb_id = 2 AND source_id = 'ea' AND type = 'part_of' AND target_id = 'eb'").fetchone()
        assert rel_ab is not None
        assert rel_ab["id"] == "rel-dst-existing"
        assert rel_ab["origin"] == "asserted"
        assert rel_ab["rule_id"] is None
        assert rel_ab["confidence"] == 0.85
        assert rel_ab["provisional"] == 0
        assert json.loads(rel_ab["sources"]) == ["doc-f9-dst", "doc-f9-src"]
        assert json.loads(rel_ab["props"]) == {"dst_note": "existing", "src_note": "inferred"}
        assert rel_ab["valid_from"] == "2020-01-01T00:00:00Z"
        # Unsupported RULE_TRANSITIVE_2HOP without a 2-hop chain is superseded during import reconciliation (commit 76a57eb9), so valid_to reflects only the asserted proposition.
        assert rel_ab["valid_to"] == "2021-01-01T00:00:00Z"

        rel_cd = verify.execute("SELECT * FROM relations WHERE kb_id = 2 AND source_id = 'ec' AND type = 'uses' AND target_id = 'ed'").fetchone()
        assert rel_cd is not None
        assert rel_cd["id"] == "rel-same-id"
        assert rel_cd["origin"] == "asserted"
        assert rel_cd["rule_id"] is None
        assert rel_cd["confidence"] == 0.9
        assert json.loads(rel_cd["sources"]) == ["doc-f9-dst", "doc-f9-src"]
        assert rel_cd["valid_from"] == "2020-01-01T00:00:00Z"
        assert rel_cd["valid_to"] == "2023-01-01T00:00:00Z"

        rel_bd = verify.execute("SELECT * FROM relations WHERE kb_id = 2 AND source_id = 'eb' AND type = 'uses' AND target_id = 'ed'").fetchone()
        assert rel_bd is not None
        assert rel_bd["id"] == "rel-dst-inferred"
        assert rel_bd["origin"] == "asserted"
        assert rel_bd["rule_id"] is None
        assert rel_bd["confidence"] == 0.95
        assert rel_bd["provisional"] == 0
        assert json.loads(rel_bd["sources"]) == ["doc-f9-dst", "doc-f9-src"]

        ab_props = [p for p in dbm.list_kb_propositions(verify, 2) if p["subject_entity_id"] == "ea" and p["predicate"] == "part_of" and p["object_entity_id"] == "eb"]
        assert {p["origin"] for p in ab_props} == {"asserted"}
        ab_props_all = [p for p in dbm.list_kb_propositions(verify, 2, include_superseded=True) if p["subject_entity_id"] == "ea" and p["predicate"] == "part_of" and p["object_entity_id"] == "eb"]
        assert {p["origin"] for p in ab_props_all} == {"asserted", "rule_inferred"}
        assert all(p["superseded_at"] is not None for p in ab_props_all if p["origin"] == "rule_inferred")
        rep = tbox_inference.reconcile_kb(verify, kb_id=2, dry_run=False)
        assert rep.backfilled_propositions == 0

        # Finding 14: existing entity ea merges sources, observations, aliases, props, and FTS, and survives purging doc-f9-src.
        ea_merged = dbm.get_entity(verify, "ea", kb_id=2)
        assert ea_merged is not None
        assert ea_merged.sources == ["doc-f9-dst", "doc-f9-src"]
        assert ea_merged.observations == ["dst obs", "src obs"]
        assert ea_merged.aliases == ["DST_A", "SRC_A"]
        assert ea_merged.props["dst_prop"] == "dst_val"
        assert ea_merged.props["src_prop"] == "src_val"
        assert ea_merged.props["same_as"] == ["wd:Q1", "wd:Q2"]
        assert "ea" in dbm.fts_search(verify, "SRC_A", limit=5, kb_id=2)
        assert "ea" in dbm.fts_search(verify, "DST_A", limit=5, kb_id=2)

        dbm.purge_document_cascade(verify, tmp_path / "dst_data", ["doc-f9-src"], kb_id=2, heal=True, vacuum=False)
        ea_after = dbm.get_entity(verify, "ea", kb_id=2)
        assert ea_after is not None
        assert ea_after.sources == ["doc-f9-dst"]
        rel_after = verify.execute("SELECT id, sources FROM relations WHERE id = 'rel-dst-existing' AND kb_id = 2").fetchone()
        assert rel_after is not None
        assert json.loads(rel_after["sources"]) == ["doc-f9-dst"]
    finally:
        verify.close()


def _unit_worldviews(conn: sqlite3.Connection, kb_id: int) -> dict[str, Any]:
    """The worldview of each entity, relation, proposition, and evidence row of a knowledge base, with keys that do not depend on the knowledge base ID."""
    return {
        "entities": {str(r["id"]): r["worldview"] for r in conn.execute("SELECT id, worldview FROM entities WHERE kb_id = ?", (kb_id,))},
        "relations": {str(r["id"]): r["worldview"] for r in conn.execute("SELECT id, worldview FROM relations WHERE kb_id = ?", (kb_id,))},
        "propositions": {(str(r["subject_entity_id"]), str(r["predicate"]), str(r["object_entity_id"] or r["literal_text"])): r["worldview"] for r in conn.execute("SELECT subject_entity_id, predicate, object_entity_id, literal_text, worldview FROM propositions WHERE kb_id = ?", (kb_id,))},
        "evidence": sorted((str(r["subject_entity_id"]), str(r["predicate"]), str(r["object_entity_id"] or r["literal_text"]), str(r["document_id"]), r["worldview"]) for r in conn.execute("SELECT p.subject_entity_id, p.predicate, p.object_entity_id, p.literal_text, e.document_id, e.worldview FROM proposition_evidence e JOIN propositions p ON p.id = e.proposition_id WHERE e.kb_id = ?", (kb_id,))),
    }


def test_graph_bundle_v7_keeps_unit_worldviews_and_a_real_target_keeps_only_real_units(tmp_path: Path) -> None:
    """Format 7 carries the worldview of each unit (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9): a personal target keeps each value, a real target drops the fictional units, and a unit that is not judged refuses a real target."""
    from claire.collaboration.worldview import WorldviewFirewallError

    (tmp_path / "src_data").mkdir(exist_ok=True)
    src_db = tmp_path / "src_data" / "src.db"
    s_conn = dbm.connect(src_db)
    try:
        dbm.init_db(s_conn)
        doc = Document(id="doc-w7", url="https://example.com/w7", title="W7", raw_text="Seoul is part of Korea. A sea dragon lives in Seoul.", source_type="web", fetched_at=10.0)
        dbm.insert_document(s_conn, doc, kb_id=0)
        dbm.upsert_entity(s_conn, Entity(id="seoul", type="Place", name="Seoul", observations=["The capital of Korea.", "A sea dragon guards the city."], sources=[doc.id], created_at=10.0, worldview="real"), kb_id=0, commit=False)
        dbm.upsert_entity(s_conn, Entity(id="korea", type="Place", name="Korea", sources=[doc.id], created_at=10.0, worldview="real"), kb_id=0, commit=False)
        dbm.upsert_entity(s_conn, Entity(id="dragon", type="Person", name="Sea Dragon", observations=["It breathes fire."], sources=[doc.id], created_at=10.0, worldview="fictional"), kb_id=0, commit=False)
        for subject, text, wv in (("seoul", "The capital of Korea.", "real"), ("seoul", "A sea dragon guards the city.", "fictional"), ("dragon", "It breathes fire.", "fictional")):
            prop = dbm.upsert_proposition(s_conn, kb_id=0, subject_entity_id=subject, predicate="observation", literal_text=text, recorded_at=10.0, commit=False)
            dbm.add_proposition_evidence(s_conn, proposition_id=prop["id"], kb_id=0, document_id=doc.id, recorded_at=10.0, worldview=wv, commit=False)
        dbm.upsert_relation(s_conn, Relation(id="r-seoul-korea", type="part_of", source_id="seoul", target_id="korea", sources=[doc.id], confidence=0.9), kb_id=0, evidence=[{"document_id": doc.id, "quote": "Seoul is part of Korea."}], worldview="real", commit=False)
        dbm.upsert_relation(s_conn, Relation(id="r-dragon-seoul", type="located_in", source_id="dragon", target_id="seoul", sources=[doc.id], confidence=0.9), kb_id=0, evidence=[{"document_id": doc.id, "quote": "A sea dragon lives in Seoul."}], worldview="fictional", commit=False)
        s_conn.commit()
        source_wv = _unit_worldviews(s_conn, 0)
    finally:
        s_conn.close()
    assert source_wv["entities"] == {"seoul": "real", "korea": "real", "dragon": "fictional"}
    assert source_wv["relations"] == {"r-seoul-korea": "real", "r-dragon-seoul": "fictional"}

    src_settings = Settings(_env_file=None, CLAIRE_DB_PATH=str(src_db), CLAIRE_PROVIDER="mock", CLAIRE_ENVIRONMENT="development")
    bundle = create_graph_bundle(src_settings, kb_id=0, output_path=tmp_path / "w7.tar.zst")
    assert (bundle.bundle_version, bundle.knowledge_type, bundle.effective_knowledge_type) == (7, None, None)

    # 1. A personal target keeps the worldview of each unit.
    personal_db = tmp_path / "personal.db"
    personal_res = import_graph_bundle(personal_db, bundle.filepath, target_kb_id=0)
    assert (personal_res["bundle_version"], personal_res["dropped_statements"]) == (7, 0)
    p_conn = dbm.connect(personal_db)
    try:
        assert _unit_worldviews(p_conn, 0) == source_wv
    finally:
        p_conn.close()

    # 2. A real target keeps the real units only: the fictional observations, the fictional relation, and the fictional entity that no kept statement names are dropped.
    real_db = tmp_path / "real.db"
    r_conn = dbm.connect(real_db)
    try:
        dbm.init_db(r_conn)
        _seed_kb(r_conn, 2, knowledge_type="real")
    finally:
        r_conn.close()
    real_res = import_graph_bundle(real_db, bundle.filepath, target_kb_id=2)
    assert (real_res["entities_count"], real_res["relations_count"], real_res["dropped_statements"]) == (2, 1, 3)
    r_conn = dbm.connect(real_db)
    try:
        real_wv = _unit_worldviews(r_conn, 2)
        assert real_wv["entities"] == {"seoul": "real", "korea": "real"}
        assert real_wv["relations"] == {"r-seoul-korea": "real"}
        assert real_wv["propositions"] == {("seoul", "observation", "The capital of Korea."): "real", ("seoul", "part_of", "korea"): "real"}
        assert {row[4] for row in real_wv["evidence"]} == {"real"}
        seoul = dbm.get_entity(r_conn, "seoul", kb_id=2)
        assert seoul is not None and seoul.observations == ["The capital of Korea."]
    finally:
        r_conn.close()

    # 3. A unit that is not judged in a personal source refuses a real target, and the target stays empty.
    s_conn = dbm.connect(src_db)
    try:
        dbm.upsert_entity(s_conn, Entity(id="busan", type="Place", name="Busan", sources=["doc-w7"], created_at=10.0), kb_id=0)
    finally:
        s_conn.close()
    unjudged_bundle = create_graph_bundle(src_settings, kb_id=0, output_path=tmp_path / "w7_unjudged.tar.zst")
    empty_db = tmp_path / "real_empty.db"
    e_conn = dbm.connect(empty_db)
    try:
        dbm.init_db(e_conn)
        _seed_kb(e_conn, 2, knowledge_type="real")
    finally:
        e_conn.close()
    with pytest.raises(WorldviewFirewallError) as refused:
        import_graph_bundle(empty_db, unjudged_bundle.filepath, target_kb_id=2)
    assert refused.value.code == "worldview_unjudged"
    e_conn = dbm.connect(empty_db)
    try:
        assert e_conn.execute("SELECT COUNT(*) FROM entities WHERE kb_id = 2").fetchone()[0] == 0
    finally:
        e_conn.close()
