"""Store functions that HTTP, MCP, and v1 handlers call need an explicit knowledge base (security review AUTHZ-3).

Module interface: ``claire.store.db``. A missing ``kb_id`` or ``kb_id=None`` is refused; ``ANY_KB`` is the explicit marker of a call for any knowledge base (command-line and maintenance code).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from claire.ontology.base import Document, Entity
from claire.store import db as dbm

DOCUMENT_CALLS = {
    "get_document_row": lambda conn, **kw: dbm.get_document_row(conn, "doc-a", **kw),
    "get_document": lambda conn, **kw: dbm.get_document(conn, "doc-a", **kw),
    "set_document_seen": lambda conn, **kw: dbm.set_document_seen(conn, "doc-a", True, **kw),
    "set_document_pinned": lambda conn, **kw: dbm.set_document_pinned(conn, "doc-a", True, **kw),
    "set_document_hidden": lambda conn, **kw: dbm.set_document_hidden(conn, "doc-a", True, **kw),
    "set_document_title": lambda conn, **kw: dbm.set_document_title(conn, "doc-a", "New", **kw),
    "update_document_meta": lambda conn, **kw: dbm.update_document_meta(conn, "doc-a", {"x": 1}, **kw),
    "purge_document_matrix": lambda conn, **kw: dbm.purge_document_matrix(conn, "doc-a", **kw),
    "latest_extraction_summary": lambda conn, **kw: dbm.latest_extraction_summary(conn, "doc-a", **kw),
    "hidden_document_ids": lambda conn, **kw: dbm.hidden_document_ids(conn, **kw),
    "pending_document_ids": lambda conn, **kw: dbm.pending_document_ids(conn, **kw),
    "documents_count": lambda conn, **kw: dbm.documents_count(conn, **kw),
    "get_entity": lambda conn, **kw: dbm.get_entity(conn, "ent-a", **kw),
    "find_entities_by_name_or_alias": lambda conn, **kw: dbm.find_entities_by_name_or_alias(conn, "alpha", **kw),
    "all_entities": lambda conn, **kw: dbm.all_entities(conn, **kw),
    "fts_search": lambda conn, **kw: dbm.fts_search(conn, "alpha", **kw),
    "list_entity_propositions": lambda conn, **kw: dbm.list_entity_propositions(conn, "ent-a", **kw),
    "entity_type_counts": lambda conn, **kw: dbm.entity_type_counts(conn, **kw),
    "top_connected_entities": lambda conn, **kw: dbm.top_connected_entities(conn, **kw),
    "get_inbox": lambda conn, **kw: dbm.get_inbox(conn, 1, **kw),
    "select_entity_primary_label": lambda conn, **kw: dbm.select_entity_primary_label(conn, "ent-a", "Alpha", **kw),
}


@pytest.fixture
def conn(tmp_path: Path):
    connection = dbm.connect(tmp_path / "claire.db")
    dbm.init_db(connection)
    connection.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, created_at, updated_at, number) VALUES (7, 7, 'Other', 0, 0, 1, 1, 523456789012347)")
    dbm.insert_document(connection, Document(id="doc-a", url="https://example.org/a", title="A", raw_text="alpha"), kb_id=7)
    dbm.upsert_entity(connection, Entity(id="ent-a", type="Concept", name="Alpha", aliases=["Alpha"]), kb_id=7)
    connection.commit()
    yield connection
    connection.close()


@pytest.mark.parametrize("name", sorted(DOCUMENT_CALLS))
def test_store_functions_refuse_a_missing_or_none_knowledge_base(conn: sqlite3.Connection, name: str):
    call = DOCUMENT_CALLS[name]
    with pytest.raises(TypeError):
        call(conn)
    with pytest.raises(TypeError):
        call(conn, kb_id=None)


def test_a_row_of_another_knowledge_base_is_not_found_or_changed(conn: sqlite3.Connection):
    assert dbm.get_document_row(conn, "doc-a", kb_id=0) is None
    assert dbm.get_entity(conn, "ent-a", kb_id=0) is None
    assert dbm.set_document_hidden(conn, "doc-a", True, kb_id=0) is False
    assert dbm.set_document_title(conn, "doc-a", "Changed", kb_id=0) is False
    dbm.update_document_meta(conn, "doc-a", {"x": 1}, kb_id=0)
    row = dbm.get_document_row(conn, "doc-a", kb_id=7)
    assert row is not None and row["hidden"] == 0 and row["title"] == "A" and "x" not in (row["meta"] or "")


def test_any_kb_is_the_explicit_marker_of_a_call_for_any_knowledge_base(conn: sqlite3.Connection):
    assert repr(dbm.ANY_KB) == "ANY_KB"
    assert dbm.get_document_row(conn, "doc-a", kb_id=dbm.ANY_KB) is not None
    assert dbm.get_entity(conn, "ent-a", kb_id=dbm.ANY_KB) is not None
    assert dbm.kb_or_any(None) is dbm.ANY_KB and dbm.kb_or_any(7) == 7
