"""Migration steps v85 and v86: the worldview of entities and propositions replaces the worldview of documents and of personal knowledge bases (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Sections 6 and 15)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from claire.ontology.base import Entity, Relation
from claire.store import db as dbm

_UNIT_TABLES = ("entities", "relations", "propositions", "proposition_evidence")

_V84_REPUTATION_DDL = """
CREATE TABLE account_reputation (
    account_id INTEGER PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
    level TEXT NOT NULL CHECK (level IN ('good', 'limited', 'low')),
    fiction_share REAL NOT NULL,
    fiction_like_documents INTEGER NOT NULL,
    approval_rate REAL,
    decisions INTEGER NOT NULL,
    computed_at REAL NOT NULL,
    campaign_day TEXT
)
"""


def _build_v84_database(db_path: Path) -> None:
    """Make a database of the current schema, then give it the shape and the rows of schema version 84."""
    conn = dbm.connect(db_path)
    try:
        dbm.init_db(conn)
        for account_id, username in ((2, "alice"), (3, "bob")):
            conn.execute("INSERT INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, updated_at) VALUES (?, ?, ?, 'member', 'active', ?, 1, 1, 1)", (account_id, 900 + account_id, username, username.title()))
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, knowledge_type, effective_knowledge_type, worldview_updated_at, state, created_at, updated_at) VALUES (10, 10, 'Shared Real', 0, 1, NULL, 'real', 'real', 5.0, 'active', 1, 1)")
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, knowledge_type, effective_knowledge_type, worldview_updated_at, state, created_at, updated_at) VALUES (11, 11, 'Shared Fiction', 0, 1, NULL, 'fictional', 'fictional', 5.0, 'active', 1, 1)")
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, effective_knowledge_type, worldview_updated_at, state, created_at, updated_at) VALUES (12, 12, '', 1, 0, 2, 'fictional', 5.0, 'active', 1, 1)")
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, effective_knowledge_type, worldview_updated_at, state, created_at, updated_at) VALUES (13, 13, '', 1, 0, 3, 'real', 5.0, 'active', 1, 1)")

        conn.execute("ALTER TABLE documents ADD COLUMN worldview_hint TEXT CHECK (worldview_hint IN ('real', 'fictional', 'mixed'))")
        # An index that the server never made. The step must drop the column also when such an object names it.
        conn.execute("CREATE INDEX idx_operator_documents_hint ON documents(kb_id, worldview_hint)")
        for doc_id, hint in (("doc-real", "real"), ("doc-fiction", "fictional"), ("doc-mixed", "mixed"), ("doc-none", None)):
            conn.execute("INSERT INTO documents (id, kb_id, url, title, raw_text, worldview_hint) VALUES (?, 12, ?, ?, 'sample text', ?)", (doc_id, f"https://example.com/{doc_id}", doc_id, hint))

        dbm.upsert_entity(conn, Entity(id="ent-a", type="Person", name="Ada", sources=["doc-mixed"]), kb_id=12)
        dbm.upsert_entity(conn, Entity(id="ent-b", type="Org", name="Babbage Works", sources=["doc-mixed"]), kb_id=12)
        dbm.upsert_relation(conn, Relation(id="rel-1", type="related_to", source_id="ent-a", target_id="ent-b", sources=["doc-mixed"]), kb_id=12)
        for table in _UNIT_TABLES:
            conn.execute(f"ALTER TABLE {table} DROP COLUMN worldview")

        conn.execute("DROP TABLE account_reputation")
        conn.execute(_V84_REPUTATION_DDL)
        conn.execute("INSERT INTO account_reputation (account_id, level, fiction_share, fiction_like_documents, approval_rate, decisions, computed_at, campaign_day) VALUES (2, 'limited', 0.4, 4, 0.75, 8, 100.0, '2026-12-01')")
        conn.execute("INSERT INTO account_reputation (account_id, level, fiction_share, fiction_like_documents, approval_rate, decisions, computed_at, campaign_day) VALUES (3, 'good', 0.0, 0, NULL, 0, 200.0, NULL)")
        for key, value in (("reputation_fiction_share_limited", "0.3"), ("reputation_fiction_share_low", "0.6"), ("reputation_approval_rate_low", "0.2")):
            conn.execute("INSERT OR REPLACE INTO server_settings (key, value, updated_at, updated_by) VALUES (?, ?, 1.0, NULL)", (key, value))

        conn.execute("UPDATE meta SET value='84' WHERE key='schema_version'")
        conn.commit()
    finally:
        conn.close()


def _snapshot(conn: sqlite3.Connection) -> dict[str, list[tuple]]:
    """The schema and the rows of each table that the two steps touch."""
    out: dict[str, list[tuple]] = {"schema": [tuple(r) for r in conn.execute("SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name").fetchall()]}
    for table in ("knowledge_bases", "documents", "account_reputation", "server_settings", *_UNIT_TABLES):
        out[table] = [tuple(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()]
    return out


def test_a_version_84_database_gets_the_worldview_of_units_and_loses_the_worldview_of_documents(tmp_path: Path) -> None:
    db_path = tmp_path / "claire.db"
    _build_v84_database(db_path)

    conn = dbm.connect(db_path)
    try:
        dbm.init_db(conn)
        assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION >= 86

        # v85: no worldview of a document.
        assert "worldview_hint" not in dbm._column_names(conn, "documents")
        assert conn.execute("SELECT name FROM sqlite_master WHERE name='idx_operator_documents_hint'").fetchone() is None
        assert {str(r["id"]) for r in conn.execute("SELECT id FROM documents WHERE kb_id=12").fetchall()} == {"doc-real", "doc-fiction", "doc-mixed", "doc-none"}

        # v85: no worldview of a personal knowledge base. A shared knowledge base keeps its knowledge type.
        effective = {int(r["id"]): r["effective_knowledge_type"] for r in conn.execute("SELECT id, effective_knowledge_type FROM knowledge_bases WHERE id IN (10, 11, 12, 13)").fetchall()}
        assert effective == {10: "real", 11: "fictional", 12: None, 13: None}

        # v85: each unit table has the column, and each unit that existed is not judged.
        for table in _UNIT_TABLES:
            assert "worldview" in dbm._column_names(conn, table)
            rows = conn.execute(f"SELECT worldview FROM {table} WHERE kb_id=12").fetchall()
            assert rows and all(r["worldview"] is None for r in rows)
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE entities SET worldview='mixed' WHERE id='ent-a'")

        # v86: the reputation rows stay, without the two fiction columns and without the day of the campaign.
        assert dbm._column_names(conn, "account_reputation") == {"account_id", "level", "approval_rate", "decisions", "computed_at"}
        reputation = {int(r["account_id"]): (r["level"], r["approval_rate"], r["decisions"], r["computed_at"]) for r in conn.execute("SELECT * FROM account_reputation").fetchall()}
        assert reputation == {2: ("limited", 0.75, 8, 100.0), 3: ("good", None, 0, 200.0)}
        settings = {str(r["key"]) for r in conn.execute("SELECT key FROM server_settings WHERE key LIKE 'reputation_%'").fetchall()}
        assert settings == {"reputation_approval_rate_low"}

        first = _snapshot(conn)
    finally:
        conn.close()

    # A second start changes nothing.
    again = dbm.connect(db_path)
    try:
        dbm.init_db(again)
        assert _snapshot(again) == first
    finally:
        again.close()


def _columns(conn: sqlite3.Connection, table: str) -> set[tuple]:
    """The name, the type, the NOT NULL flag, the default, and the primary key flag of each column."""
    return {(r["name"], r["type"], r["notnull"], r["dflt_value"], r["pk"]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def test_a_new_database_has_the_same_unit_and_reputation_columns_as_a_migrated_one(tmp_path: Path) -> None:
    _build_v84_database(tmp_path / "old.db")
    migrated = dbm.connect(tmp_path / "old.db")
    fresh = dbm.connect(tmp_path / "fresh.db")
    try:
        dbm.init_db(migrated)
        dbm.init_db(fresh)
        for table in (*_UNIT_TABLES, "documents", "account_reputation", "knowledge_bases", "kb_document_matches", "kb_worldview_overrides"):
            assert _columns(fresh, table) == _columns(migrated, table), table
        for table in _UNIT_TABLES:
            assert "CHECK (worldview IN ('real', 'fictional'))" in str(fresh.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()[0]), table
            assert "CHECK (worldview IN ('real', 'fictional'))" in str(migrated.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()[0]), table
    finally:
        migrated.close()
        fresh.close()
