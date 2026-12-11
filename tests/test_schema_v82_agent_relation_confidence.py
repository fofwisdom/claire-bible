"""claire.db version 82 (EXTRACTION_PATH_PARITY_DESIGN.md Section 9.6 ``PX6``, owner decision ``PO2``): the start sets the confidence 1.0 on the asserted relations that only the agent path stored with 0.9, on their asserted propositions, and on their symmetric edges. All other rows stay as they are.

The rows come from the store functions that the two ingest paths call (``upsert_relation``, ``materialize_symmetry_for_edge``, ``update_document_meta``), with the same arguments as ``submit_client_extraction`` (agent path) and ``_extract_resolve_store_impl`` (API path). Some rows that pin the guards of the step come from other arguments, from ``upsert_proposition``, or from SQL; a comment at each such row tells why.
"""

from __future__ import annotations

import copy
import json
import sqlite3
from pathlib import Path
from typing import Any

from claire.ontology.base import Document, Entity, Relation, new_id
from claire.store import db as dbm
from claire.store import inference as tbox_inference

NOW = 1_800_000_000.0
AGENT_DOC_1 = "doc-agent-1"
AGENT_DOC_2 = "doc-agent-2"
API_DOC = "doc-api-1"
BROKEN_META_DOC = "doc-broken-meta"
TWOFACTS_FACT_09 = "Source twofacts is part of Target twofacts."
TWOFACTS_FACT_06 = "Target twofacts contains Source twofacts."


def _document(conn: sqlite3.Connection, doc_id: str, *, agent: bool) -> None:
    dbm.insert_document(conn, Document(id=doc_id, url=f"https://example.com/{doc_id}", title=doc_id, raw_text=f"Body of {doc_id}.", source_type="web", content_hash=f"hash-{doc_id}"), kb_id=0)
    if agent:
        # The meta keys that the commit of the agent path writes.
        dbm.update_document_meta(conn, doc_id, {"extraction_origin": "agent_client", "client_extraction": {"extraction_origin": "agent_client", "client_id": "test-client", "committed_at": NOW}, "resolution_log": []}, kb_id=0)
        dbm.log_extraction(conn, document_id=doc_id, provider="agent_client", model="test-model", prompt_version="extract-test", raw_response='{"extraction_origin": "agent_client"}', kb_id=0)
    else:
        dbm.update_document_meta(conn, doc_id, {"model_lineage": {"stages": []}}, kb_id=0)
        dbm.log_extraction(conn, document_id=doc_id, provider="mock", model="mock", prompt_version="extract-test", raw_response="{}", kb_id=0)


def _pair(conn: sqlite3.Connection, key: str) -> tuple[str, str]:
    source, target = f"ent-{key}-s", f"ent-{key}-t"
    dbm.upsert_entity(conn, Entity(id=source, type="Tool", name=f"Source {key}"), kb_id=0)
    dbm.upsert_entity(conn, Entity(id=target, type="Tool", name=f"Target {key}"), kb_id=0)
    return source, target


def _store(conn: sqlite3.Connection, pair: tuple[str, str], rel_type: str, sources: list[str], *, confidence: float | None = None, fact: str | None = None, origin: str = "asserted") -> None:
    """Store one relation and its symmetric edge. ``confidence=None`` is the API path (the default 1.0 of ``Relation``); a value is the agent path (the payload value)."""
    source, target = pair
    fields: dict[str, Any] = {"id": new_id("r"), "type": rel_type, "source_id": source, "target_id": target, "props": {"fact": fact} if fact else {}, "sources": sources, "provisional": False, "created_at": NOW}
    if confidence is not None:
        fields["confidence"] = confidence
    rel = Relation(**fields)
    dbm.upsert_relation(conn, rel, kb_id=0, origin=origin, valid_from=None, valid_to=None, literal_text=fact, commit=False)
    tbox_inference.materialize_symmetry_for_edge(conn, kb_id=0, source_id=source, target_id=target, rel_type=rel_type, confidence=rel.confidence, provisional=False, valid_from=None, valid_to=None, sources=sources, commit=False)
    conn.commit()


def _relation_row(conn: sqlite3.Connection, rel_type: str, source: str, target: str) -> sqlite3.Row:
    row = conn.execute("SELECT id, confidence, origin, rule_id, sources FROM relations WHERE kb_id = 0 AND type = ? AND source_id = ? AND target_id = ?", (rel_type, source, target)).fetchone()
    assert row is not None
    return row


def _proposition_ids(conn: sqlite3.Connection, predicate: str, subject: str, obj: str, origin: str) -> list[str]:
    return [str(r["id"]) for r in conn.execute("SELECT id FROM propositions WHERE kb_id = 0 AND subject_entity_id = ? AND predicate = ? AND object_entity_id = ? AND origin = ? ORDER BY id", (subject, predicate, obj, origin)).fetchall()]


def _propositions(conn: sqlite3.Connection, predicate: str, subject: str, obj: str, origin: str) -> list[sqlite3.Row]:
    return conn.execute("SELECT id, literal_text, rule_id, confidence, superseded_at FROM propositions WHERE kb_id = 0 AND subject_entity_id = ? AND predicate = ? AND object_entity_id = ? AND origin = ? ORDER BY id", (subject, predicate, obj, origin)).fetchall()


def _symmetry_propositions(conn: sqlite3.Connection, predicate: str, subject: str, obj: str) -> list[tuple[Any, ...]]:
    """Return ``(rule_id, confidence, superseded_at)`` of each ``rule_inferred`` proposition of one direction."""
    return [(r["rule_id"], r["confidence"], r["superseded_at"]) for r in _propositions(conn, predicate, subject, obj, "rule_inferred")]


def _snapshot(conn: sqlite3.Connection) -> dict[str, dict[str, dict[str, Any]]]:
    return {table: {str(r["id"]): dict(r) for r in conn.execute(f"SELECT * FROM {table}").fetchall()} for table in ("relations", "propositions")}


def _start_as_version_81(conn: sqlite3.Connection) -> None:
    conn.execute("UPDATE meta SET value='81' WHERE key='schema_version'")
    conn.commit()
    dbm.init_db(conn)
    assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION >= 82


def _build(tmp_path: Path) -> tuple[sqlite3.Connection, dict[str, tuple[str, str]]]:
    conn = dbm.connect(tmp_path / "claire.db")
    dbm.init_db(conn)
    # A new database gets the current version and has no row for the step.
    assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION >= 82
    assert conn.execute("SELECT COUNT(*) FROM relations").fetchone()[0] == 0
    _document(conn, AGENT_DOC_1, agent=True)
    _document(conn, AGENT_DOC_2, agent=True)
    _document(conn, API_DOC, agent=False)
    _document(conn, BROKEN_META_DOC, agent=True)
    pairs = {key: _pair(conn, key) for key in ("sym", "two", "mixed", "corroborated", "low", "api", "api09", "nosource", "cross", "badjson", "badmeta", "nodoc", "notlist", "twofacts", "symmixed", "reverse", "selfloop")}

    # Rows that change: agent-only sources and 0.9.
    _store(conn, pairs["sym"], "integrates_with", [AGENT_DOC_1], confidence=0.9, fact="Source sym integrates with Target sym.")
    _store(conn, pairs["two"], "part_of", [AGENT_DOC_1], confidence=0.9)
    _store(conn, pairs["two"], "part_of", [AGENT_DOC_2], confidence=0.9)

    # Rows that stay.
    # Mixed sources with 0.9: an agent document and a document of another origin that also gave 0.9.
    _store(conn, pairs["mixed"], "integrates_with", [AGENT_DOC_1], confidence=0.9)
    _store(conn, pairs["mixed"], "integrates_with", [API_DOC], confidence=0.9)
    # The API path asserts the same edge after the agent path: ``upsert_relation`` keeps the maximum, thus the relation and its proposition (with the fact sentence of the agent) are 1.0 before the step.
    _store(conn, pairs["corroborated"], "integrates_with", [AGENT_DOC_1], confidence=0.9, fact="Source corroborated integrates with Target corroborated.")
    _store(conn, pairs["corroborated"], "integrates_with", [API_DOC])
    # Another confidence from the agent path.
    _store(conn, pairs["low"], "integrates_with", [AGENT_DOC_1], confidence=0.6)
    # Only the API path, with its 1.0 and with 0.9 from a document that is not an agent document.
    _store(conn, pairs["api"], "integrates_with", [API_DOC])
    _store(conn, pairs["api09"], "integrates_with", [API_DOC], confidence=0.9)
    # No source.
    _store(conn, pairs["nosource"], "part_of", [], confidence=0.9)
    # Not an asserted relation.
    _store(conn, pairs["cross"], "integrates_with", [AGENT_DOC_1], confidence=0.9, origin="cross_linked")

    # Data that is not as expected: sources that are not JSON, a document with a meta that is not JSON, a source without a document, and sources that are not a list.
    _store(conn, pairs["badjson"], "part_of", [AGENT_DOC_1], confidence=0.9)
    _store(conn, pairs["badmeta"], "part_of", [BROKEN_META_DOC], confidence=0.9)
    _store(conn, pairs["nodoc"], "part_of", [AGENT_DOC_1, "cli:link-relations"], confidence=0.9)
    _store(conn, pairs["notlist"], "part_of", [AGENT_DOC_1], confidence=0.9)
    conn.execute("UPDATE relations SET sources = '[\"doc-agent-1\"' WHERE kb_id = 0 AND source_id = ?", (pairs["badjson"][0],))
    conn.execute("UPDATE documents SET meta = '{\"extraction_origin\": \"agent_client\"' WHERE id = ?", (BROKEN_META_DOC,))
    conn.execute("UPDATE relations SET sources = '\"doc-agent-1\"' WHERE kb_id = 0 AND source_id = ?", (pairs["notlist"][0],))

    # Rows that pin the guards of the mirror updates. Each agent relation of this group changes; the comment of each case tells which other rows stay.
    # (1) The agent path stores the same edge again with 0.6 and another fact sentence. ``upsert_relation`` keeps the maximum 0.9 on the relation and makes a second asserted proposition with 0.6. That proposition stays at 0.6.
    _store(conn, pairs["twofacts"], "part_of", [AGENT_DOC_1], confidence=0.9, fact=TWOFACTS_FACT_09)
    _store(conn, pairs["twofacts"], "part_of", [AGENT_DOC_2], confidence=0.6, fact=TWOFACTS_FACT_06)
    # (2) The symmetric row has mixed sources, but the forward relation has only an agent source. No ingest call of this test gives this shape; ``materialize_symmetry_for_edge`` gives it when it runs again for the same edge with another source list. The symmetric row and its RULE_SYMMETRY proposition stay at 0.9.
    _store(conn, pairs["symmixed"], "integrates_with", [AGENT_DOC_1], confidence=0.9)
    tbox_inference.materialize_symmetry_for_edge(conn, kb_id=0, source_id=pairs["symmixed"][0], target_id=pairs["symmixed"][1], rel_type="integrates_with", confidence=0.9, provisional=False, valid_from=None, valid_to=None, sources=[API_DOC], commit=True)
    # (3) The agent path asserts both directions. The second assertion changes the symmetric row into an asserted row and supersedes the RULE_SYMMETRY proposition of its direction. Its own symmetry rule adds nothing, because the first assertion is in the opposite direction. Thus no ``rule_inferred`` row matches the lookup of the step, and the step changes the superseded RULE_SYMMETRY proposition without a source check.
    _store(conn, pairs["reverse"], "integrates_with", [AGENT_DOC_1], confidence=0.9)
    _store(conn, (pairs["reverse"][1], pairs["reverse"][0]), "integrates_with", [AGENT_DOC_2], confidence=0.9)
    # (4) A self-loop of a symmetric type. ``materialize_symmetry_for_edge`` makes no symmetric edge for a self-loop, thus no ingest path makes the RULE_SYMMETRY self-loop proposition below. ``upsert_proposition`` makes it, so that the test fails if the step does not skip a self-loop. That proposition stays at 0.9.
    loop = pairs["selfloop"][0]
    pairs["selfloop"] = (loop, loop)
    _store(conn, pairs["selfloop"], "integrates_with", [AGENT_DOC_1], confidence=0.9)
    dbm.upsert_proposition(conn, kb_id=0, subject_entity_id=loop, predicate="integrates_with", object_entity_id=loop, origin="rule_inferred", rule_id="RULE_SYMMETRY", confidence=0.9, recorded_at=NOW, commit=True)
    conn.commit()
    return conn, pairs


def _expected_changes(conn: sqlite3.Connection, pairs: dict[str, tuple[str, str]]) -> dict[str, set[str]]:
    sym_s, sym_t = pairs["sym"]
    two_s, two_t = pairs["two"]
    facts_s, facts_t = pairs["twofacts"]
    symmixed_s, symmixed_t = pairs["symmixed"]
    rev_s, rev_t = pairs["reverse"]
    loop, _ = pairs["selfloop"]
    changed_edges = [("integrates_with", sym_s, sym_t), ("integrates_with", sym_t, sym_s), ("part_of", two_s, two_t), ("part_of", facts_s, facts_t), ("integrates_with", symmixed_s, symmixed_t), ("integrates_with", rev_s, rev_t), ("integrates_with", rev_t, rev_s), ("integrates_with", loop, loop)]
    relation_ids = {str(_relation_row(conn, *edge)["id"]) for edge in changed_edges}
    proposition_ids = {*_proposition_ids(conn, "integrates_with", sym_s, sym_t, "asserted"), *_proposition_ids(conn, "integrates_with", sym_t, sym_s, "rule_inferred"), *_proposition_ids(conn, "part_of", two_s, two_t, "asserted")}
    # (1) Only the asserted proposition with 0.9; the second one with 0.6 stays.
    proposition_ids.update(str(r["id"]) for r in _propositions(conn, "part_of", facts_s, facts_t, "asserted") if r["literal_text"] == TWOFACTS_FACT_09)
    # (2) Only the forward relation and its asserted proposition; the symmetric row with mixed sources and its RULE_SYMMETRY proposition stay.
    proposition_ids.update(_proposition_ids(conn, "integrates_with", symmixed_s, symmixed_t, "asserted"))
    # (3) The two asserted propositions, and the superseded RULE_SYMMETRY proposition of the direction that the agent also asserted.
    proposition_ids.update([*_proposition_ids(conn, "integrates_with", rev_s, rev_t, "asserted"), *_proposition_ids(conn, "integrates_with", rev_t, rev_s, "asserted"), *_proposition_ids(conn, "integrates_with", rev_t, rev_s, "rule_inferred")])
    # (4) Only the asserted self-loop proposition; the RULE_SYMMETRY self-loop proposition stays.
    proposition_ids.update(_proposition_ids(conn, "integrates_with", loop, loop, "asserted"))
    assert len(relation_ids) == 8
    assert len(proposition_ids) == 9
    return {"relations": relation_ids, "propositions": proposition_ids}


def test_v82_sets_1_0_only_on_agent_only_relations_with_0_9_and_a_second_start_changes_nothing(tmp_path: Path) -> None:
    conn, pairs = _build(tmp_path)
    try:
        sym_s, sym_t = pairs["sym"]
        two_s, two_t = pairs["two"]
        # The state before the step, as the store functions made it.
        forward = _relation_row(conn, "integrates_with", sym_s, sym_t)
        symmetric = _relation_row(conn, "integrates_with", sym_t, sym_s)
        assert (forward["confidence"], forward["origin"], forward["sources"]) == (0.9, "asserted", f'["{AGENT_DOC_1}"]')
        assert (symmetric["confidence"], symmetric["origin"], symmetric["rule_id"], symmetric["sources"]) == (0.9, "rule_inferred", "RULE_SYMMETRY", f'["{AGENT_DOC_1}"]')
        assert _relation_row(conn, "part_of", two_s, two_t)["sources"] == f'["{AGENT_DOC_1}", "{AGENT_DOC_2}"]'
        mixed = _relation_row(conn, "integrates_with", *pairs["mixed"])
        assert (mixed["confidence"], mixed["sources"]) == (0.9, f'["{AGENT_DOC_1}", "{API_DOC}"]')
        assert _relation_row(conn, "integrates_with", *pairs["corroborated"])["confidence"] == 1.0
        corroborated_props = {r["literal_text"]: r["confidence"] for r in conn.execute("SELECT literal_text, confidence FROM propositions WHERE kb_id = 0 AND subject_entity_id = ? AND origin = 'asserted'", (pairs["corroborated"][0],)).fetchall()}
        assert corroborated_props == {"Source corroborated integrates with Target corroborated.": 1.0}
        # The four guard cases before the step.
        facts_s, facts_t = pairs["twofacts"]
        symmixed_s, symmixed_t = pairs["symmixed"]
        rev_s, rev_t = pairs["reverse"]
        loop, _ = pairs["selfloop"]
        # (1) One relation with 0.9 and two asserted propositions: 0.9 and 0.6.
        facts = _relation_row(conn, "part_of", facts_s, facts_t)
        assert (facts["confidence"], facts["sources"]) == (0.9, f'["{AGENT_DOC_1}", "{AGENT_DOC_2}"]')
        assert {r["literal_text"]: r["confidence"] for r in _propositions(conn, "part_of", facts_s, facts_t, "asserted")} == {TWOFACTS_FACT_09: 0.9, TWOFACTS_FACT_06: 0.6}
        # (2) The forward relation has only an agent source; the symmetric row has mixed sources.
        assert _relation_row(conn, "integrates_with", symmixed_s, symmixed_t)["sources"] == f'["{AGENT_DOC_1}"]'
        symmixed_reverse = _relation_row(conn, "integrates_with", symmixed_t, symmixed_s)
        assert (symmixed_reverse["confidence"], symmixed_reverse["origin"], symmixed_reverse["rule_id"], symmixed_reverse["sources"]) == (0.9, "rule_inferred", "RULE_SYMMETRY", f'["{AGENT_DOC_1}", "{API_DOC}"]')
        assert _symmetry_propositions(conn, "integrates_with", symmixed_t, symmixed_s) == [("RULE_SYMMETRY", 0.9, None)]
        # (3) Both directions are asserted with 0.9. Only one RULE_SYMMETRY proposition is there: the superseded one of the direction that the agent asserted second.
        for rev_source, rev_target, rev_sources in ((rev_s, rev_t, f'["{AGENT_DOC_1}"]'), (rev_t, rev_s, f'["{AGENT_DOC_1}", "{AGENT_DOC_2}"]')):
            rev_row = _relation_row(conn, "integrates_with", rev_source, rev_target)
            assert (rev_row["confidence"], rev_row["origin"], rev_row["rule_id"], rev_row["sources"]) == (0.9, "asserted", None, rev_sources)
        assert _symmetry_propositions(conn, "integrates_with", rev_t, rev_s) == [("RULE_SYMMETRY", 0.9, NOW)]
        assert _symmetry_propositions(conn, "integrates_with", rev_s, rev_t) == []
        # (4) The self-loop is the only relation of its entity, and a RULE_SYMMETRY self-loop proposition with 0.9 is there.
        assert conn.execute("SELECT COUNT(*) FROM relations WHERE kb_id = 0 AND (source_id = ? OR target_id = ?)", (loop, loop)).fetchone()[0] == 1
        assert _relation_row(conn, "integrates_with", loop, loop)["confidence"] == 0.9
        assert _symmetry_propositions(conn, "integrates_with", loop, loop) == [("RULE_SYMMETRY", 0.9, None)]

        before = _snapshot(conn)
        changes = _expected_changes(conn, pairs)
        expected = copy.deepcopy(before)
        for table, ids in changes.items():
            for row_id in ids:
                assert expected[table][row_id]["confidence"] == 0.9
                expected[table][row_id]["confidence"] = 1.0

        _start_as_version_81(conn)
        after = _snapshot(conn)
        assert after == expected
        # Each row that does not change still has its confidence: 0.9 for the mixed, API 0.9, no-source, cross-linked, and unexpected rows; 0.6 for the low row.
        assert _relation_row(conn, "integrates_with", *pairs["mixed"])["confidence"] == 0.9
        assert _relation_row(conn, "integrates_with", pairs["mixed"][1], pairs["mixed"][0])["confidence"] == 0.9
        assert _relation_row(conn, "integrates_with", *pairs["low"])["confidence"] == 0.6
        assert _relation_row(conn, "integrates_with", pairs["low"][1], pairs["low"][0])["confidence"] == 0.6
        assert _relation_row(conn, "integrates_with", *pairs["api"])["confidence"] == 1.0
        for key, rel_type in (("api09", "integrates_with"), ("nosource", "part_of"), ("cross", "integrates_with"), ("badjson", "part_of"), ("badmeta", "part_of"), ("nodoc", "part_of"), ("notlist", "part_of")):
            assert _relation_row(conn, rel_type, *pairs[key])["confidence"] == 0.9, key
        # The four guard cases after the step.
        # (1) The relation and the asserted proposition with 0.9 change; the asserted proposition with 0.6 stays.
        assert _relation_row(conn, "part_of", facts_s, facts_t)["confidence"] == 1.0
        assert {r["literal_text"]: r["confidence"] for r in _propositions(conn, "part_of", facts_s, facts_t, "asserted")} == {TWOFACTS_FACT_09: 1.0, TWOFACTS_FACT_06: 0.6}
        # (2) The forward relation and its asserted proposition change; the symmetric row with mixed sources and its RULE_SYMMETRY proposition stay.
        assert _relation_row(conn, "integrates_with", symmixed_s, symmixed_t)["confidence"] == 1.0
        assert [r["confidence"] for r in _propositions(conn, "integrates_with", symmixed_s, symmixed_t, "asserted")] == [1.0]
        assert _relation_row(conn, "integrates_with", symmixed_t, symmixed_s)["confidence"] == 0.9
        assert _symmetry_propositions(conn, "integrates_with", symmixed_t, symmixed_s) == [("RULE_SYMMETRY", 0.9, None)]
        # (3) Both relations and their asserted propositions change. No ``rule_inferred`` row matches the lookup of the step, thus the superseded RULE_SYMMETRY proposition changes without a source check and stays superseded. The step adds no RULE_SYMMETRY proposition.
        for rev_source, rev_target in ((rev_s, rev_t), (rev_t, rev_s)):
            assert _relation_row(conn, "integrates_with", rev_source, rev_target)["confidence"] == 1.0
            assert [r["confidence"] for r in _propositions(conn, "integrates_with", rev_source, rev_target, "asserted")] == [1.0]
        assert _symmetry_propositions(conn, "integrates_with", rev_t, rev_s) == [("RULE_SYMMETRY", 1.0, NOW)]
        assert _symmetry_propositions(conn, "integrates_with", rev_s, rev_t) == []
        # (4) The self-loop and its asserted proposition change; the RULE_SYMMETRY self-loop proposition stays.
        assert _relation_row(conn, "integrates_with", loop, loop)["confidence"] == 1.0
        assert [r["confidence"] for r in _propositions(conn, "integrates_with", loop, loop, "asserted")] == [1.0]
        assert _symmetry_propositions(conn, "integrates_with", loop, loop) == [("RULE_SYMMETRY", 0.9, None)]

        # A second start and a third start change nothing.
        dbm.init_db(conn)
        assert _snapshot(conn) == expected
        _start_as_version_81(conn)
        assert _snapshot(conn) == expected
    finally:
        conn.close()


def test_v82_error_puts_the_rows_back_and_the_start_continues(tmp_path: Path) -> None:
    conn, pairs = _build(tmp_path)
    try:
        before = _snapshot(conn)
        changes = _expected_changes(conn, pairs)
        # The write of a proposition fails after the write of its relation.
        conn.execute("CREATE TRIGGER v82_test_block BEFORE UPDATE OF confidence ON propositions BEGIN SELECT RAISE(ABORT, 'v82 test block'); END")
        conn.commit()
        _start_as_version_81(conn)
        assert _snapshot(conn) == before

        # Without the cause of the error, the next start completes the step.
        conn.execute("DROP TRIGGER v82_test_block")
        conn.commit()
        dbm.init_db(conn)
        after = _snapshot(conn)
        for table, ids in changes.items():
            assert {row_id for row_id, row in after[table].items() if row != before[table][row_id]} == ids
            assert all(after[table][row_id]["confidence"] == 1.0 for row_id in ids)
    finally:
        conn.close()


def test_a_contributed_copy_of_an_old_agent_extraction_gets_the_server_confidence(tmp_path: Path) -> None:
    """Interpretation 10 of EXTRACTION_PATH_PARITY_DESIGN.md: ``build_graph_from_extraction`` takes the server value (the ``Relation`` default 1.0) for an asserted relation. A stored ``confidence`` of 0.9 and a missing value both give 1.0."""
    from claire.collaboration import contributions
    from claire.core.config import Settings
    from claire.extract.provider import MockProvider

    settings = Settings(_env_file=None, CLAIRE_DB_PATH=str(tmp_path / "claire.db"), CLAIRE_PROVIDER="mock", CLAIRE_ENVIRONMENT="development")
    conn = dbm.connect(tmp_path / "claire.db")
    try:
        dbm.init_db(conn)
        doc_id = "doc-old-agent-copy"
        dbm.insert_document(conn, Document(id=doc_id, url=f"https://example.com/{doc_id}", title=doc_id, raw_text="ToolA integrates with ToolB. ToolA uses ToolC.", source_type="web", content_hash=f"hash-{doc_id}"), kb_id=0)
        # The raw response of an agent extraction before PP1: the relations have a stored confidence of 0.9, or no confidence.
        raw = {"extraction_origin": "agent_client", "entities": [{"name": "ToolA", "type": "Tool", "aliases": [], "observations": ["Tool A"]}, {"name": "ToolB", "type": "Tool", "aliases": [], "observations": ["Tool B"]}, {"name": "ToolC", "type": "Tool", "aliases": [], "observations": ["Tool C"]}], "relations": [{"source": "ToolA", "target": "ToolB", "type": "integrates_with", "confidence": 0.9}, {"source": "ToolA", "target": "ToolC", "type": "uses"}]}
        dbm.log_extraction(conn, document_id=doc_id, provider="agent_client", model="test-model", prompt_version="extract-test", raw_response=json.dumps(raw), kb_id=0)
        conn.commit()
        contributions.build_graph_from_extraction(conn, MockProvider(), settings, kb_id=0, document_id=doc_id)
        rows = conn.execute("SELECT type, origin, confidence FROM relations WHERE kb_id = 0 ORDER BY type, origin").fetchall()
        assert [(r["type"], r["origin"], r["confidence"]) for r in rows] == [("integrates_with", "asserted", 1.0), ("integrates_with", "rule_inferred", 1.0), ("uses", "asserted", 1.0)]
        assert {r["confidence"] for r in conn.execute("SELECT confidence FROM propositions WHERE kb_id = 0 AND predicate IN ('integrates_with', 'uses')").fetchall()} == {1.0}
    finally:
        conn.close()
