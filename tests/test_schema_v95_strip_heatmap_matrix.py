"""Schema v95 migration tests: strip deprecated heatmap_matrix from documents.meta."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from claire.store import db as dbm


def test_schema_v95_strips_heatmap_matrix_and_preserves_other_meta(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "claire.db"
    with monkeypatch.context() as m:
        m.setattr(dbm, "SCHEMA_VERSION", 94)
        m.setattr(dbm, "_migrate_v95_strip_heatmap_matrix", lambda conn: None)
        conn = dbm.connect(db_file)
        try:
            dbm.init_db(conn)
            assert dbm.stored_schema_version(conn) == 94
            conn.execute(
                "INSERT INTO documents (id, kb_id, title, meta) VALUES (?, 0, ?, ?)",
                (
                    "doc_legacy",
                    "Legacy Doc",
                    json.dumps(
                        {
                            "heatmap_matrix": {"rows": ["A"], "cols": ["B"], "matrix": [[0.9]]},
                            "resolution_log": [{"entity": "A", "decision": "MERGE", "candidate": "B"}],
                            "has_decision_stream": True,
                            "keep_key": "preserved",
                        }
                    ),
                ),
            )
            conn.execute(
                "INSERT INTO documents (id, kb_id, title, meta) VALUES (?, 0, ?, ?)",
                (
                    "doc_clean",
                    "Clean Doc",
                    json.dumps({"resolution_log": [], "note": "untouched"}),
                ),
            )
            conn.execute(
                "INSERT INTO documents (id, kb_id, title, meta) VALUES (?, 0, ?, ?)",
                ("doc_bad_json", "Bad JSON", "{not valid json \"heatmap_matrix\""),
            )
            conn.commit()
        finally:
            conn.close()

    for _ in range(2):
        conn = dbm.connect(db_file)
        try:
            dbm.init_db(conn)
            assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION >= 95
            legacy_meta = json.loads(conn.execute("SELECT meta FROM documents WHERE id='doc_legacy'").fetchone()["meta"])
            assert "heatmap_matrix" not in legacy_meta
            assert legacy_meta["resolution_log"] == [{"entity": "A", "decision": "MERGE", "candidate": "B"}]
            assert legacy_meta["has_decision_stream"] is True
            assert legacy_meta["keep_key"] == "preserved"

            clean_meta = json.loads(conn.execute("SELECT meta FROM documents WHERE id='doc_clean'").fetchone()["meta"])
            assert clean_meta == {"resolution_log": [], "note": "untouched"}

            bad_meta = conn.execute("SELECT meta FROM documents WHERE id='doc_bad_json'").fetchone()["meta"]
            assert bad_meta == "{not valid json \"heatmap_matrix\""
        finally:
            conn.close()
