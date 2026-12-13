"""Migration step v87: ``kb_signatures`` has one row for each knowledge base and knowledge type (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 10; SCHEMA_VERSIONING.md "v87")."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from claire.store import db as dbm

_V86_SIGNATURES_DDL = """
CREATE TABLE kb_signatures (
    kb_id INTEGER PRIMARY KEY REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    knowledge_type TEXT NOT NULL,
    embed_model TEXT NOT NULL DEFAULT '',
    entities TEXT NOT NULL,
    centroid BLOB,
    visible_documents INTEGER NOT NULL,
    computed_at REAL NOT NULL
)
"""

_SHARED_REAL, _SHARED_FICTION, _PERSONAL = 10, 11, 12
_THEME_REAL, _THEME_FICTION, _THEME_FICTION_PINNED = 1, 2, 3


def _build_v86_database(db_path: Path) -> None:
    """Make a database of the current schema, then give ``kb_signatures`` the key of version 86 and the rows of the old model."""
    conn = dbm.connect(db_path)
    try:
        dbm.init_db(conn)
        conn.execute("INSERT INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, updated_at) VALUES (2, 902, 'alice', 'member', 'active', 'Alice', 1, 1, 1)")
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, knowledge_type, effective_knowledge_type, state, created_at, updated_at) VALUES (?, ?, 'Shared Real', 0, 1, NULL, 'real', 'real', 'active', 1, 1)", (_SHARED_REAL, _SHARED_REAL))
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, knowledge_type, effective_knowledge_type, state, created_at, updated_at) VALUES (?, ?, 'Shared Fiction', 0, 1, NULL, 'fictional', 'fictional', 'active', 1, 1)", (_SHARED_FICTION, _SHARED_FICTION))
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, state, created_at, updated_at) VALUES (?, ?, '', 1, 1, 2, 'active', 1, 1)", (_PERSONAL, _PERSONAL))

        conn.execute("DROP TABLE kb_signatures")
        conn.execute(_V86_SIGNATURES_DDL)
        for kb_id, knowledge_type in ((_SHARED_REAL, "real"), (_SHARED_FICTION, "fictional"), (_PERSONAL, "fictional")):
            conn.execute(
                "INSERT INTO kb_signatures (kb_id, knowledge_type, embed_model, entities, centroid, visible_documents, computed_at) VALUES (?, ?, 'mock', '[[\"Concept\", \"seoul\", 3.0, \"Seoul\"]]', X'00', 7, 100.0)",
                (kb_id, knowledge_type),
            )

        for theme_id, number, knowledge_type in ((_THEME_REAL, 5001, "real"), (_THEME_FICTION, 5002, "fictional"), (_THEME_FICTION_PINNED, 5003, "fictional")):
            conn.execute("INSERT INTO themes (id, number, label, knowledge_type, state, created_at, updated_at) VALUES (?, ?, ?, ?, 'active', 1, 1)", (theme_id, number, f"Theme {number}", knowledge_type))
        members = (
            (_THEME_REAL, _SHARED_REAL, "computed", 0),
            (_THEME_REAL, _PERSONAL, "computed", 0),
            (_THEME_FICTION, _SHARED_FICTION, "computed", 0),
            (_THEME_FICTION, _PERSONAL, "computed", 0),  # made by the old model from the worldview of the whole knowledge base
            (_THEME_FICTION_PINNED, _PERSONAL, "admin", 1),
        )
        for theme_id, kb_id, source, pinned in members:
            conn.execute("INSERT INTO theme_knowledge_bases (theme_id, kb_id, source, score, pinned, excluded) VALUES (?, ?, ?, NULL, ?, 0)", (theme_id, kb_id, source, pinned))
        conn.execute("INSERT OR REPLACE INTO server_settings (key, value, updated_at, updated_by) VALUES ('theme_judgement_last_run', '100.0', 100.0, NULL)")
        conn.execute("UPDATE meta SET value='86' WHERE key='schema_version'")
        conn.commit()
    finally:
        conn.close()


def _snapshot(conn: sqlite3.Connection) -> dict[str, list[tuple]]:
    out: dict[str, list[tuple]] = {"schema": [tuple(r) for r in conn.execute("SELECT type, name, tbl_name, sql FROM sqlite_master WHERE tbl_name IN ('kb_signatures', 'theme_knowledge_bases') ORDER BY type, name").fetchall()]}
    for table in ("kb_signatures", "theme_knowledge_bases", "server_settings"):
        out[table] = [tuple(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY 1, 2").fetchall()]
    return out


def _signature_table(conn: sqlite3.Connection) -> tuple[list[tuple], list[str]]:
    """The columns of ``kb_signatures`` (name, type, not null, default) and its primary key."""
    rows = conn.execute("PRAGMA table_info(kb_signatures)").fetchall()
    return [(r[1], r[2], r[3], r[4]) for r in rows], dbm._primary_key_columns(conn, "kb_signatures")


def test_a_version_86_database_gets_a_signature_key_for_each_knowledge_type(tmp_path: Path) -> None:
    db_path = tmp_path / "claire.db"
    _build_v86_database(db_path)

    conn = dbm.connect(db_path)
    try:
        dbm.init_db(conn)
        assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION >= 87
        assert dbm._primary_key_columns(conn, "kb_signatures") == ["kb_id", "knowledge_type"]
        # The signatures of the shared knowledge bases stay with all their values; the signature of the personal knowledge base goes.
        rows = {(r["kb_id"], r["knowledge_type"]): (r["embed_model"], r["entities"], bytes(r["centroid"]), r["visible_documents"], r["computed_at"]) for r in conn.execute("SELECT * FROM kb_signatures").fetchall()}
        kept = ("mock", '[["Concept", "seoul", 3.0, "Seoul"]]', b"\x00", 7, 100.0)
        assert rows == {(_SHARED_REAL, "real"): kept, (_SHARED_FICTION, "fictional"): kept}
        # The personal knowledge base can now have a signature of each type.
        for knowledge_type in ("real", "fictional"):
            conn.execute("INSERT INTO kb_signatures (kb_id, knowledge_type, entities, visible_documents, computed_at) VALUES (?, ?, '[]', 5, 200.0)", (_PERSONAL, knowledge_type))
        conn.execute("DELETE FROM kb_signatures WHERE kb_id=?", (_PERSONAL,))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO kb_signatures (kb_id, knowledge_type, entities, visible_documents, computed_at) VALUES (?, 'mixed', '[]', 5, 200.0)", (_PERSONAL,))
        # The computed membership of the personal knowledge base in the fictional theme goes; the pinned row and the other rows stay.
        members = {(r["theme_id"], r["kb_id"]): (r["source"], r["pinned"]) for r in conn.execute("SELECT * FROM theme_knowledge_bases").fetchall()}
        assert members == {
            (_THEME_REAL, _SHARED_REAL): ("computed", 0),
            (_THEME_REAL, _PERSONAL): ("computed", 0),
            (_THEME_FICTION, _SHARED_FICTION): ("computed", 0),
            (_THEME_FICTION_PINNED, _PERSONAL): ("admin", 1),
        }
        # The next service cycle starts a theme judgement run.
        assert conn.execute("SELECT 1 FROM server_settings WHERE key='theme_judgement_last_run'").fetchone() is None
        first = _snapshot(conn)
        conn.commit()
    finally:
        conn.close()

    # A second start changes nothing: no membership and no run time goes again.
    again = dbm.connect(db_path)
    try:
        again.execute("INSERT INTO server_settings (key, value, updated_at, updated_by) VALUES ('theme_judgement_last_run', '300.0', 300.0, NULL)")
        again.execute("INSERT INTO theme_knowledge_bases (theme_id, kb_id, source, score, pinned, excluded) VALUES (?, ?, 'computed', 0.5, 0, 0)", (_THEME_FICTION, _PERSONAL))
        again.commit()
        before = _snapshot(again)
        dbm.init_db(again)
        assert _snapshot(again) == before
        assert before["kb_signatures"] == first["kb_signatures"]
    finally:
        again.close()


def test_a_new_database_has_the_table_of_a_migrated_database(tmp_path: Path) -> None:
    migrated_path = tmp_path / "migrated.db"
    _build_v86_database(migrated_path)
    migrated = dbm.connect(migrated_path)
    fresh = dbm.connect(tmp_path / "fresh.db")
    try:
        dbm.init_db(migrated)
        dbm.init_db(fresh)
        assert _signature_table(fresh) == _signature_table(migrated)
        assert _signature_table(fresh)[1] == ["kb_id", "knowledge_type"]
    finally:
        migrated.close()
        fresh.close()
