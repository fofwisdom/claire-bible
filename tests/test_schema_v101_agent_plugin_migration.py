"""Migration test for claire.db v101 (agent_client -> agent_plugin terminology)."""

from __future__ import annotations

import json
from pathlib import Path

from claire.store import db as dbm


def test_migrate_v101_renames_legacy_agent_client_rows_idempotently(tmp_path: Path) -> None:
    db_file = tmp_path / "claire.db"
    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
        assert dbm.SCHEMA_VERSION >= 101
        assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION

        doc_meta = {
            "extraction_origin": "agent_client",
            "lineage": {"provider": "agent_client", "model": "claude-sonnet-4"},
            "other": "keep",
        }
        conn.execute(
            "INSERT INTO documents (id, kb_id, title, raw_text, meta) VALUES (?, 0, 'Legacy Doc', 'body', ?)",
            ("doc_v101_legacy", json.dumps(doc_meta)),
        )
        raw_resp = {
            "extraction_origin": "agent_client",
            "provider": "agent_client",
            "summary": "Legacy extraction summary",
        }
        conn.execute(
            "INSERT INTO extractions (document_id, kb_id, provider, model, prompt_version, raw_response, created_at) VALUES (?, 0, 'agent_client', 'claude-sonnet-4', 'agent-extract-v4', ?, 1.0)",
            ("doc_v101_legacy", json.dumps(raw_resp)),
        )
        conn.execute(
            "INSERT INTO documents (id, kb_id, title, raw_text, meta) VALUES (?, 0, 'Broken Meta', 'body', ?)",
            ("doc_v101_broken", '{"extraction_origin": "agent_client"'),
        )
        conn.commit()

        # Run init_db twice to verify idempotency and malformed-JSON resilience.
        dbm.init_db(conn)
        dbm.init_db(conn)

        ext_row = conn.execute(
            "SELECT provider, raw_response FROM extractions WHERE document_id = ?",
            ("doc_v101_legacy",),
        ).fetchone()
        assert ext_row["provider"] == "agent_plugin"
        parsed_resp = json.loads(ext_row["raw_response"])
        assert parsed_resp["extraction_origin"] == "agent_plugin"
        assert parsed_resp["provider"] == "agent_plugin"
        assert parsed_resp["summary"] == "Legacy extraction summary"

        doc_row = conn.execute(
            "SELECT meta FROM documents WHERE id = ?",
            ("doc_v101_legacy",),
        ).fetchone()
        parsed_meta = json.loads(doc_row["meta"])
        assert parsed_meta["extraction_origin"] == "agent_plugin"
        assert parsed_meta["lineage"]["provider"] == "agent_plugin"
        assert parsed_meta["other"] == "keep"

        # Broken JSON is left untouched rather than failing startup.
        broken_row = conn.execute(
            "SELECT meta FROM documents WHERE id = ?",
            ("doc_v101_broken",),
        ).fetchone()
        assert broken_row["meta"] == '{"extraction_origin": "agent_client"'
    finally:
        conn.close()
