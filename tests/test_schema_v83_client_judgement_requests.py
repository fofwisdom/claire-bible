"""claire.db version 83 (EXTRACTION_PATH_PARITY_DESIGN.md Section 11.1, owner decision ``PO9`` option C, unit ``PP3``): the table ``client_judgement_requests`` records the judgement request ids that the server issued for one claim of a staged document. The rows of a claim go when the claim ends.

The tests use the store functions of the claim lifecycle (``claim_staged_document``, ``mark_document_extraction_status``, ``update_document_content``) and the helpers of v83 (I/O of the module interface that the agent client path calls).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from claire.ontology.base import Document
from claire.store import db as dbm

NOW = 1_800_000_000.0
DOC = "doc-staged-1"
OTHER_DOC = "doc-staged-2"


def _open(tmp_path: Path) -> sqlite3.Connection:
    conn = dbm.connect(tmp_path / "claire.db")
    dbm.init_db(conn)
    return conn


def _stage(conn: sqlite3.Connection, doc_id: str) -> None:
    dbm.insert_document(conn, Document(id=doc_id, url=f"https://example.com/{doc_id}", title=doc_id, raw_text=f"Body of {doc_id}.", source_type="web", content_hash=f"hash-{doc_id}"), kb_id=0, extraction_status="pending")
    conn.commit()


def _claim(conn: sqlite3.Connection, doc_id: str, *, now: float = NOW, allow_reextract: bool = False) -> str:
    claimed = dbm.claim_staged_document(conn, doc_id, kb_id=0, client_id="test-client", lease_seconds=60.0, now=now, allow_reextract=allow_reextract)
    assert claimed is not None
    return str(claimed["claim_token"])


def _rows(conn: sqlite3.Connection) -> list[tuple[str, str, str, str, float]]:
    return [tuple(r) for r in conn.execute("SELECT document_id, claim_token, request_id, kind, issued_at FROM client_judgement_requests ORDER BY document_id, request_id").fetchall()]


def _columns(conn: sqlite3.Connection, table: str) -> list[tuple[str, str, int, int]]:
    """Return ``(name, type, notnull, pk)`` of each column."""
    return [(str(r[1]), str(r[2]), int(r[3]), int(r[5])) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]


def test_v83_new_database_has_the_table_with_its_primary_key_and_foreign_key(tmp_path: Path) -> None:
    conn = _open(tmp_path)
    assert dbm.SCHEMA_VERSION >= 83
    assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION
    assert _columns(conn, "client_judgement_requests") == [
        ("document_id", "TEXT", 1, 1),
        ("claim_token", "TEXT", 1, 2),
        ("request_id", "TEXT", 1, 3),
        ("kind", "TEXT", 1, 0),
        ("issued_at", "REAL", 1, 0),
        ("kb_id", "INTEGER", 1, 0),
    ]
    fks = sorted((str(r[2]), str(r[3]), str(r[4]), str(r[6])) for r in conn.execute("PRAGMA foreign_key_list(client_judgement_requests)").fetchall())
    # ``kb_id``: the account restore deletes the rows of each table with a ``kb_id`` column of the restored knowledge base.
    assert fks == [("documents", "document_id", "id", "CASCADE"), ("knowledge_bases", "kb_id", "id", "CASCADE")]
    # The lookup of the ids of one claim uses the index of the primary key.
    plan = " ".join(str(r[3]) for r in conn.execute("EXPLAIN QUERY PLAN SELECT request_id, kind FROM client_judgement_requests WHERE document_id=? AND claim_token=?", ("d", "t")).fetchall())
    assert "sqlite_autoindex_client_judgement_requests_1" in plan


def test_v83_migration_from_v82_makes_the_table_keeps_the_data_and_a_second_start_changes_nothing(tmp_path: Path) -> None:
    conn = _open(tmp_path)
    _stage(conn, DOC)
    # A version 82 database: no table of v83.
    conn.execute("DROP TABLE client_judgement_requests")
    conn.execute("UPDATE meta SET value='82' WHERE key='schema_version'")
    conn.commit()
    assert dbm.stored_schema_version(conn) == 82

    dbm.init_db(conn)
    assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION
    assert _columns(conn, "client_judgement_requests")[0][0] == "document_id"
    assert conn.execute("SELECT id, extraction_status FROM documents WHERE id=?", (DOC,)).fetchone() is not None

    token = _claim(conn, DOC)
    assert dbm.record_client_judgement_requests(conn, DOC, token, [("m_1", "same_entity"), ("w_1", "watch")], now=NOW) == 2
    conn.commit()
    before = _rows(conn)
    # The step is idempotent: a second and a third start keep the rows.
    dbm.init_db(conn)
    dbm.init_db(conn)
    assert _rows(conn) == before
    assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION


def test_v83_keeps_a_table_of_the_same_name_with_other_columns_under_another_name(tmp_path: Path) -> None:
    conn = _open(tmp_path)
    conn.execute("DROP TABLE client_judgement_requests")
    conn.execute("CREATE TABLE client_judgement_requests (id INTEGER PRIMARY KEY, note TEXT)")
    conn.execute("INSERT INTO client_judgement_requests (note) VALUES ('kept')")
    # A table of the retired name exists already: the step takes the next free name.
    conn.execute("CREATE TABLE client_judgement_requests_retired_v83 (x TEXT)")
    conn.execute("UPDATE meta SET value='82' WHERE key='schema_version'")
    conn.commit()

    dbm.init_db(conn)
    assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION
    assert [r[0] for r in conn.execute("SELECT note FROM client_judgement_requests_retired_v83_2").fetchall()] == ["kept"]
    assert [c[0] for c in _columns(conn, "client_judgement_requests")] == ["document_id", "claim_token", "request_id", "kind", "issued_at", "kb_id"]


def test_v83_copies_the_rows_of_the_first_form_without_kb_id_into_the_new_form(tmp_path: Path) -> None:
    conn = _open(tmp_path)
    _stage(conn, DOC)
    token = _claim(conn, DOC)
    # The first form of the v83 table (no `kb_id`), with one row of a document and one row whose document is not there.
    conn.execute("DROP TABLE client_judgement_requests")
    conn.execute("CREATE TABLE client_judgement_requests (document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE, claim_token TEXT NOT NULL, request_id TEXT NOT NULL, kind TEXT NOT NULL, issued_at REAL NOT NULL, PRIMARY KEY (document_id, claim_token, request_id))")
    conn.execute("INSERT INTO client_judgement_requests VALUES (?, ?, 'm_a', 'same_entity', ?)", (DOC, token, NOW))
    conn.commit()
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute("INSERT INTO client_judgement_requests VALUES ('doc-gone', 'token-gone', 'm_b', 'same_entity', ?)", (NOW,))
    conn.commit()
    conn.execute("PRAGMA foreign_keys=ON")
    # A table of the name of the first form exists already: the step takes the next free name and keeps that table.
    conn.execute("CREATE TABLE client_judgement_requests_v83_first_form (x TEXT)")
    conn.commit()

    dbm.init_db(conn)
    assert [c[0] for c in _columns(conn, "client_judgement_requests")] == ["document_id", "claim_token", "request_id", "kind", "issued_at", "kb_id"]
    assert [tuple(r) for r in conn.execute("SELECT document_id, claim_token, request_id, kind, issued_at, kb_id FROM client_judgement_requests").fetchall()] == [(DOC, token, "m_a", "same_entity", NOW, 0)]
    tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'client_judgement_requests%'").fetchall()}
    assert tables == {"client_judgement_requests", "client_judgement_requests_v83_first_form"}
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    # A second start changes nothing.
    dbm.init_db(conn)
    assert dbm.issued_client_judgement_requests(conn, DOC, token) == {"m_a": "same_entity"}


def test_v83_keeps_a_first_form_table_with_one_more_column_under_another_name(tmp_path: Path) -> None:
    conn = _open(tmp_path)
    _stage(conn, DOC)
    token = _claim(conn, DOC)
    # The columns of the first form plus one other column: the step must not copy and delete it, because the copy would lose the other column.
    conn.execute("DROP TABLE client_judgement_requests")
    conn.execute("CREATE TABLE client_judgement_requests (document_id TEXT NOT NULL, claim_token TEXT NOT NULL, request_id TEXT NOT NULL, kind TEXT NOT NULL, issued_at REAL NOT NULL, note TEXT)")
    conn.execute("INSERT INTO client_judgement_requests VALUES (?, ?, 'm_a', 'same_entity', ?, 'KEEP-ME')", (DOC, token, NOW))
    conn.commit()

    dbm.init_db(conn)
    assert [r[0] for r in conn.execute("SELECT note FROM client_judgement_requests_retired_v83").fetchall()] == ["KEEP-ME"]
    assert [c[0] for c in _columns(conn, "client_judgement_requests")] == ["document_id", "claim_token", "request_id", "kind", "issued_at", "kb_id"]
    assert conn.execute("SELECT COUNT(*) FROM client_judgement_requests").fetchone()[0] == 0


def test_record_and_read_the_issued_ids_of_one_claim(tmp_path: Path) -> None:
    conn = _open(tmp_path)
    _stage(conn, DOC)
    _stage(conn, OTHER_DOC)
    token = _claim(conn, DOC)
    other_token = _claim(conn, OTHER_DOC)

    assert dbm.record_client_judgement_requests(conn, DOC, token, [("m_a", "same_entity"), ("r_b", "relationship"), ("w_c", "watch")], now=NOW) == 3
    # A second dry-run round issues one id again and one new id: the first ``issued_at`` and ``kind`` stay.
    assert dbm.record_client_judgement_requests(conn, DOC, token, [("m_a", "same_entity"), ("m_d", "same_entity")], now=NOW + 5) == 1
    assert dbm.record_client_judgement_requests(conn, OTHER_DOC, other_token, [("m_a", "same_entity")], now=NOW) == 1
    conn.commit()

    assert dbm.issued_client_judgement_requests(conn, DOC, token) == {"m_a": "same_entity", "r_b": "relationship", "w_c": "watch", "m_d": "same_entity"}
    assert conn.execute("SELECT issued_at FROM client_judgement_requests WHERE document_id=? AND request_id='m_a'", (DOC,)).fetchone()[0] == NOW
    # Each row has the knowledge base of its document (the insert reads it from the document row).
    assert [int(r[0]) for r in conn.execute("SELECT DISTINCT kb_id FROM client_judgement_requests").fetchall()] == [0]
    # Each claim sees only its own ids.
    assert dbm.issued_client_judgement_requests(conn, OTHER_DOC, other_token) == {"m_a": "same_entity"}
    assert dbm.issued_client_judgement_requests(conn, DOC, other_token) == {}
    assert dbm.issued_client_judgement_requests(conn, DOC, "") == {}
    # An empty list writes nothing.
    assert dbm.record_client_judgement_requests(conn, DOC, token, [], now=NOW) == 0


def test_record_writes_nothing_for_a_claim_that_is_not_the_current_claim(tmp_path: Path) -> None:
    conn = _open(tmp_path)
    _stage(conn, DOC)
    _claim(conn, DOC)
    assert dbm.record_client_judgement_requests(conn, DOC, "not-the-token", [("m_a", "same_entity")], now=NOW) == 0
    assert dbm.record_client_judgement_requests(conn, "doc-missing", "not-the-token", [("m_a", "same_entity")], now=NOW) == 0
    assert _rows(conn) == []


@pytest.mark.parametrize("requests", [[("m_a", "merge")], [("", "same_entity")], [(None, "watch")]])
def test_record_refuses_an_unknown_kind_or_an_empty_id_and_writes_nothing(tmp_path: Path, requests: list[Any]) -> None:
    conn = _open(tmp_path)
    _stage(conn, DOC)
    token = _claim(conn, DOC)
    # The valid pair comes first: the function checks all pairs before it writes one.
    items: list[Any] = [("w_ok", "watch"), *requests]
    with pytest.raises(ValueError):
        dbm.record_client_judgement_requests(conn, DOC, token, items, now=NOW)
    assert _rows(conn) == []
    with pytest.raises(ValueError):
        dbm.record_client_judgement_requests(conn, DOC, "", [("w_ok", "watch")], now=NOW)


def test_the_rows_of_a_claim_go_when_the_status_change_clears_the_claim(tmp_path: Path) -> None:
    conn = _open(tmp_path)
    _stage(conn, DOC)
    _stage(conn, OTHER_DOC)
    token = _claim(conn, DOC)
    other_token = _claim(conn, OTHER_DOC)
    dbm.record_client_judgement_requests(conn, DOC, token, [("m_a", "same_entity")], now=NOW)
    dbm.record_client_judgement_requests(conn, OTHER_DOC, other_token, [("m_a", "same_entity")], now=NOW)
    conn.commit()

    # A status change that keeps the claim keeps the rows.
    assert dbm.mark_document_extraction_status(conn, DOC, "pending", kb_id=0, clear_claim=False)
    assert dbm.issued_client_judgement_requests(conn, DOC, token) == {"m_a": "same_entity"}
    # A status change in another knowledge base changes no row and keeps the rows.
    assert not dbm.mark_document_extraction_status(conn, DOC, "failed", kb_id=999, clear_claim=True)
    assert dbm.issued_client_judgement_requests(conn, DOC, token) == {"m_a": "same_entity"}
    assert dbm.mark_document_extraction_status(conn, DOC, "extracted", kb_id=0, clear_claim=True)
    assert dbm.issued_client_judgement_requests(conn, DOC, token) == {}
    # The other document keeps its rows.
    assert dbm.issued_client_judgement_requests(conn, OTHER_DOC, other_token) == {"m_a": "same_entity"}


def test_the_rows_of_an_expired_claim_go_when_a_new_claim_starts(tmp_path: Path) -> None:
    conn = _open(tmp_path)
    _stage(conn, DOC)
    old_token = _claim(conn, DOC, now=NOW)
    dbm.record_client_judgement_requests(conn, DOC, old_token, [("m_a", "same_entity")], now=NOW)
    conn.commit()
    # The lease of 60 s expires; a new claim gets a new token.
    new_token = _claim(conn, DOC, now=NOW + 120)
    assert new_token != old_token
    assert _rows(conn) == []
    assert dbm.record_client_judgement_requests(conn, DOC, old_token, [("m_a", "same_entity")], now=NOW + 121) == 0
    assert dbm.record_client_judgement_requests(conn, DOC, new_token, [("m_b", "same_entity")], now=NOW + 121) == 1


def test_the_rows_go_when_a_restage_clears_the_claim_and_when_the_document_goes(tmp_path: Path) -> None:
    conn = _open(tmp_path)
    _stage(conn, DOC)
    _stage(conn, OTHER_DOC)
    token = _claim(conn, DOC)
    other_token = _claim(conn, OTHER_DOC)
    dbm.record_client_judgement_requests(conn, DOC, token, [("w_a", "watch")], now=NOW)
    dbm.record_client_judgement_requests(conn, OTHER_DOC, other_token, [("w_b", "watch")], now=NOW)
    conn.commit()

    # A refetch writes the new body and clears the claim.
    dbm.update_document_content(conn, DOC, title=DOC, raw_text="New body.", content_hash="hash-new", fetched_at=NOW, kb_id=0, extraction_status="pending", clear_claim=True)
    assert dbm.issued_client_judgement_requests(conn, DOC, token) == {}
    # A deleted document takes its rows with it (``ON DELETE CASCADE``).
    conn.execute("DELETE FROM documents WHERE id=?", (OTHER_DOC,))
    conn.commit()
    assert _rows(conn) == []


def test_delete_removes_only_the_rows_of_the_document_and_does_not_commit(tmp_path: Path) -> None:
    conn = _open(tmp_path)
    _stage(conn, DOC)
    _stage(conn, OTHER_DOC)
    token = _claim(conn, DOC)
    other_token = _claim(conn, OTHER_DOC)
    dbm.record_client_judgement_requests(conn, DOC, token, [("m_a", "same_entity"), ("r_b", "relationship")], now=NOW)
    dbm.record_client_judgement_requests(conn, OTHER_DOC, other_token, [("m_a", "same_entity")], now=NOW)
    conn.commit()

    assert dbm.delete_client_judgement_requests(conn, DOC) == 2
    conn.rollback()
    # The caller owns the transaction: after a rollback the rows are there.
    assert dbm.issued_client_judgement_requests(conn, DOC, token) == {"m_a": "same_entity", "r_b": "relationship"}
    assert dbm.delete_client_judgement_requests(conn, DOC) == 2
    conn.commit()
    assert [r[0] for r in _rows(conn)] == [OTHER_DOC]
    assert dbm.delete_client_judgement_requests(conn, "") == 0
