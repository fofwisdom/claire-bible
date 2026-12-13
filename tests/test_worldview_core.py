"""The worldview of entities and propositions in the store, in the inference, and in ``collaboration/worldview.py`` (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Sections 4, 6, 8, and 9)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from claire.collaboration import worldview
from claire.core.config import Settings
from claire.federation.knowledge import remote_kbs
from claire.ontology.base import Document, Entity, Relation
from claire.store import db as dbm
from claire.store import inference as tbox_inference
from claire.store import kb_collab
from claire.store import themes as themes_store
from claire.store.knowledge_base import KnowledgeBaseManager

SHARED_REAL = 1
SHARED_FICTION = 2
PERSONAL = 3


def _make_settings(tmp_path: Path) -> Settings:
    (tmp_path / "data").mkdir(exist_ok=True)
    return Settings(CLAIRE_DB_PATH=str(tmp_path / "data" / "claire.db"), CLAIRE_PROVIDER="mock", CLAIRE_ENVIRONMENT="development", CLAIRE_FQDN="127.0.0.1:8765")


def _insert_account(conn: sqlite3.Connection, account_id: int, username: str) -> None:
    conn.execute("INSERT OR IGNORE INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, updated_at) VALUES (?, ?, ?, 'member', 'active', ?, 1, 1, 1)", (account_id, 900 + account_id, username, username.title()))


def _conn_with_kbs() -> sqlite3.Connection:
    """A database with a ``real`` shared knowledge base (1), a ``fictional`` shared knowledge base (2), and a personal knowledge base (3)."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    dbm.init_db(conn)
    _insert_account(conn, 2, "alice")
    conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, knowledge_type, effective_knowledge_type, created_at, updated_at) VALUES (1, 1, 'Real', 0, 1, 'real', 'real', 1.0, 1.0)")
    conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, knowledge_type, effective_knowledge_type, created_at, updated_at) VALUES (2, 2, 'Fiction', 0, 1, 'fictional', 'fictional', 1.0, 1.0)")
    conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, created_at, updated_at) VALUES (3, 3, '', 1, 0, 2, 1.0, 1.0)")
    conn.commit()
    return conn


def _doc(conn: sqlite3.Connection, doc_id: str, kb_id: int) -> str:
    dbm.insert_document(conn, Document(id=doc_id, url=f"https://example.com/{kb_id}/{doc_id}", title=doc_id, raw_text=f"text of {doc_id}", content_hash=f"hash-{kb_id}-{doc_id}"), kb_id=kb_id)
    return doc_id


def _tools(conn: sqlite3.Connection, kb_id: int, *ids: str) -> None:
    for eid in ids:
        dbm.upsert_entity(conn, Entity(id=eid, type="Tool", name=f"Tool {eid}"), kb_id=kb_id)


def _prop(conn: sqlite3.Connection, kb_id: int, subject: str, predicate: str, obj: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM propositions WHERE kb_id=? AND subject_entity_id=? AND predicate=? AND object_entity_id=? AND superseded_at IS NULL", (kb_id, subject, predicate, obj)).fetchone()
    assert row is not None, (subject, predicate, obj)
    return row


def _rel_worldview(conn: sqlite3.Connection, kb_id: int, source: str, rel_type: str, target: str) -> str | None:
    row = conn.execute("SELECT worldview FROM relations WHERE kb_id=? AND source_id=? AND type=? AND target_id=?", (kb_id, source, rel_type, target)).fetchone()
    assert row is not None, (source, rel_type, target)
    return row["worldview"]


# --- knowledge type and effective worldview -------------------------------------------------------


def test_a_personal_knowledge_base_has_no_knowledge_type_and_a_unit_that_is_not_judged_follows_rule_u9() -> None:
    conn = _conn_with_kbs()
    try:
        assert worldview.kb_knowledge_type(conn, SHARED_REAL) == "real"
        assert worldview.kb_knowledge_type(conn, SHARED_FICTION) == "fictional"
        assert worldview.kb_knowledge_type(conn, PERSONAL) is None
        # A value in the column of a personal knowledge base gives it no knowledge type.
        conn.execute("UPDATE knowledge_bases SET effective_knowledge_type='fictional' WHERE id=?", (PERSONAL,))
        assert worldview.kb_knowledge_type(conn, PERSONAL) is None
        with pytest.raises(LookupError):
            worldview.kb_knowledge_type(conn, 999)

        for kb_id, unjudged in ((SHARED_REAL, "real"), (SHARED_FICTION, "fictional"), (PERSONAL, None)):
            kb_type = worldview.kb_knowledge_type(conn, kb_id)
            assert worldview.effective_unit_worldview(kb_type, None) == unjudged
            assert worldview.effective_unit_worldview(kb_type, "real") == "real"
            assert worldview.effective_unit_worldview(kb_type, "fictional") == "fictional"
    finally:
        conn.close()


# --- store ----------------------------------------------------------------------------------------


def test_the_worldview_of_an_entity_stays_after_the_first_judgement() -> None:
    conn = _conn_with_kbs()
    try:
        dbm.upsert_entity(conn, Entity(id="e1", type="Person", name="Sherlock Holmes"), kb_id=PERSONAL)
        stored = dbm.get_entity(conn, "e1", kb_id=PERSONAL)
        assert stored is not None and stored.worldview is None

        dbm.upsert_entity(conn, Entity(id="e1", type="Person", name="Sherlock Holmes", worldview="fictional"), kb_id=PERSONAL)
        dbm.upsert_entity(conn, Entity(id="e1", type="Person", name="Sherlock Holmes", worldview="real"), kb_id=PERSONAL)
        dbm.upsert_entity(conn, Entity(id="e1", type="Person", name="Sherlock Holmes"), kb_id=PERSONAL)
        stored = dbm.get_entity(conn, "e1", kb_id=PERSONAL)
        assert stored is not None and stored.worldview == "fictional"

        with pytest.raises(ValueError, match="invalid worldview"):
            dbm.upsert_entity(conn, Entity(id="e2", type="Person", name="Nobody", worldview="mixed"), kb_id=PERSONAL)
        assert dbm.get_entity(conn, "e2", kb_id=PERSONAL) is None

        assert worldview.merged_entity_worldview(None, "fictional") == "fictional"
        assert worldview.merged_entity_worldview("real", None) == "real"
        assert worldview.merged_entity_worldview(None, None) is None
        with pytest.raises(ValueError, match="entity_worldview_conflict"):
            worldview.merged_entity_worldview("real", "fictional")
    finally:
        conn.close()


def test_a_proposition_and_its_relation_follow_the_evidence_rows() -> None:
    conn = _conn_with_kbs()
    try:
        d_novel, d_news, d_old = _doc(conn, "novel", PERSONAL), _doc(conn, "news", PERSONAL), _doc(conn, "old", PERSONAL)
        _tools(conn, PERSONAL, "a", "b")

        # A document that gives no judgement: the units are not judged.
        dbm.upsert_relation(conn, Relation(id="r1", type="uses", source_id="a", target_id="b", sources=[d_old]), kb_id=PERSONAL)
        prop_id = str(_prop(conn, PERSONAL, "a", "uses", "b")["id"])
        assert _prop(conn, PERSONAL, "a", "uses", "b")["worldview"] is None
        assert _rel_worldview(conn, PERSONAL, "a", "uses", "b") is None

        # A fictional judgement of a second document.
        dbm.upsert_relation(conn, Relation(id="r1b", type="uses", source_id="a", target_id="b", sources=[d_novel]), kb_id=PERSONAL, worldview="fictional")
        assert _prop(conn, PERSONAL, "a", "uses", "b")["worldview"] == "fictional"
        assert _rel_worldview(conn, PERSONAL, "a", "uses", "b") == "fictional"
        assert dbm.neighbors(conn, "a", kb_id=PERSONAL)[0].worldview == "fictional"

        # A real judgement of a third document comes first in the summary.
        assert dbm.add_proposition_evidence(conn, proposition_id=prop_id, kb_id=PERSONAL, document_id=d_news, quote="A uses B.", worldview="real") is True
        assert _prop(conn, PERSONAL, "a", "uses", "b")["worldview"] == "real"
        assert _rel_worldview(conn, PERSONAL, "a", "uses", "b") == "real"

        # The row of the first document is not judged; the same row takes a judgement, and a judged row keeps its value.
        assert dbm.add_proposition_evidence(conn, proposition_id=prop_id, kb_id=PERSONAL, document_id=d_old, worldview="fictional") is False
        assert dbm.add_proposition_evidence(conn, proposition_id=prop_id, kb_id=PERSONAL, document_id=d_old, worldview="real") is False
        by_doc = {ev["document_id"]: ev["worldview"] for ev in dbm.list_kb_propositions(conn, PERSONAL)[0]["evidence"]}
        assert by_doc == {d_old: "fictional", d_novel: "fictional", d_news: "real"}

        # The real document goes: the summary is computed again.
        dbm._cleanup_document_proposition_evidence(conn, [d_news], kb_id=PERSONAL)
        assert _prop(conn, PERSONAL, "a", "uses", "b")["worldview"] == "fictional"
        assert _rel_worldview(conn, PERSONAL, "a", "uses", "b") == "fictional"

        # A direct change of the evidence rows, then the public sync function.
        conn.execute("UPDATE proposition_evidence SET worldview = NULL WHERE proposition_id = ?", (prop_id,))
        dbm.sync_proposition_worldview(conn, [prop_id], commit=True)
        assert _prop(conn, PERSONAL, "a", "uses", "b")["worldview"] is None
        assert _rel_worldview(conn, PERSONAL, "a", "uses", "b") is None

        with pytest.raises(ValueError, match="invalid worldview"):
            dbm.add_proposition_evidence(conn, proposition_id=prop_id, kb_id=PERSONAL, document_id=d_old, worldview="mixed")
    finally:
        conn.close()


def test_the_worldview_is_not_a_part_of_the_identity_of_a_proposition() -> None:
    conn = _conn_with_kbs()
    try:
        _tools(conn, PERSONAL, "a", "b")
        first = dbm.upsert_proposition(conn, kb_id=PERSONAL, subject_entity_id="a", predicate="uses", object_entity_id="b", worldview="fictional")
        second = dbm.upsert_proposition(conn, kb_id=PERSONAL, subject_entity_id="a", predicate="uses", object_entity_id="b", worldview="real")
        third = dbm.upsert_proposition(conn, kb_id=PERSONAL, subject_entity_id="a", predicate="uses", object_entity_id="b")
        assert first["id"] == second["id"] == third["id"]
        assert (first["worldview"], second["worldview"], third["worldview"]) == ("fictional", "fictional", "fictional")
        assert conn.execute("SELECT COUNT(*) FROM propositions WHERE kb_id=?", (PERSONAL,)).fetchone()[0] == 1
    finally:
        conn.close()


def test_mixed_entities_and_the_statement_counts_of_a_document_are_derived() -> None:
    conn = _conn_with_kbs()
    try:
        d_bio, d_novel, d_empty = _doc(conn, "bio", PERSONAL), _doc(conn, "novel", PERSONAL), _doc(conn, "empty", PERSONAL)
        dbm.upsert_entity(conn, Entity(id="napoleon", type="Person", name="Napoleon", worldview="real"), kb_id=PERSONAL)
        dbm.upsert_entity(conn, Entity(id="paris", type="Org", name="Paris", worldview="real"), kb_id=PERSONAL)
        dbm.upsert_entity(conn, Entity(id="pierre", type="Person", name="Pierre Bezukhov", worldview="fictional"), kb_id=PERSONAL)
        dbm.upsert_entity(conn, Entity(id="unknown", type="Person", name="Unknown"), kb_id=PERSONAL)

        dbm.upsert_relation(conn, Relation(id="r-real", type="related_to", source_id="napoleon", target_id="paris", sources=[d_bio]), kb_id=PERSONAL, worldview="real")
        assert worldview.mixed_entity_ids(conn, PERSONAL) == set()
        dbm.upsert_relation(conn, Relation(id="r-fic", type="related_to", source_id="napoleon", target_id="pierre", sources=[d_novel]), kb_id=PERSONAL, worldview="fictional")
        dbm.upsert_relation(conn, Relation(id="r-fic2", type="related_to", source_id="pierre", target_id="napoleon", sources=[d_novel]), kb_id=PERSONAL, worldview="fictional")
        dbm.upsert_relation(conn, Relation(id="r-fic3", type="related_to", source_id="pierre", target_id="paris", sources=[d_novel]), kb_id=PERSONAL, worldview="fictional")
        dbm.upsert_relation(conn, Relation(id="r-none", type="related_to", source_id="unknown", target_id="paris", sources=[d_novel]), kb_id=PERSONAL)

        # A real entity with a fictional statement about it (it is the subject) is mixed. A fictional entity, a real entity that is only the object of a fictional statement (Paris), and an entity that is not judged are not.
        assert worldview.mixed_entity_ids(conn, PERSONAL) == {"napoleon"}
        assert worldview.mixed_entity_ids(conn, PERSONAL, ["paris", "pierre", "unknown"]) == set()
        assert worldview.entity_is_mixed(conn, "napoleon", kb_id=PERSONAL) is True
        assert worldview.entity_is_mixed(conn, "pierre", kb_id=PERSONAL) is False
        assert worldview.mixed_entity_ids(conn, SHARED_REAL) == set()

        counts = worldview.document_statement_counts(conn, PERSONAL, [d_bio, d_novel, d_empty])
        assert counts == {d_bio: {"real": 1, "fictional": 0, "unjudged": 0}, d_novel: {"real": 0, "fictional": 3, "unjudged": 1}, d_empty: {"real": 0, "fictional": 0, "unjudged": 0}}

        # The document of the fictional statements goes: the entity is not mixed any more, and the document has no statement.
        dbm._cleanup_document_proposition_evidence(conn, [d_novel], kb_id=PERSONAL)
        assert worldview.mixed_entity_ids(conn, PERSONAL) == set()
        assert worldview.document_statement_counts(conn, PERSONAL, [d_novel]) == {d_novel: {"real": 0, "fictional": 0, "unjudged": 0}}
    finally:
        conn.close()


# --- inference (Section 8) ------------------------------------------------------------------------


def test_a_symmetric_proposition_takes_the_worldview_of_the_proposition_that_it_mirrors() -> None:
    conn = _conn_with_kbs()
    try:
        d_novel, d_news = _doc(conn, "novel", PERSONAL), _doc(conn, "news", PERSONAL)
        _tools(conn, PERSONAL, "a", "b")
        dbm.upsert_relation(conn, Relation(id="r1", type="integrates_with", source_id="a", target_id="b", sources=[d_novel]), kb_id=PERSONAL, worldview="fictional")
        assert tbox_inference.materialize_symmetry_for_edge(conn, kb_id=PERSONAL, source_id="a", target_id="b", rel_type="integrates_with", sources=[d_novel], commit=True) is True

        mirror = _prop(conn, PERSONAL, "b", "integrates_with", "a")
        assert (mirror["origin"], mirror["rule_id"], mirror["worldview"]) == ("rule_inferred", "RULE_SYMMETRY", "fictional")
        assert _rel_worldview(conn, PERSONAL, "b", "integrates_with", "a") == "fictional"

        # The mirrored proposition becomes real: the symmetric proposition follows at the next reconcile.
        dbm.upsert_relation(conn, Relation(id="r1b", type="integrates_with", source_id="a", target_id="b", sources=[d_news]), kb_id=PERSONAL, worldview="real")
        assert _prop(conn, PERSONAL, "a", "integrates_with", "b")["worldview"] == "real"
        tbox_inference.reconcile_kb(conn, kb_id=PERSONAL, dry_run=False)
        assert _prop(conn, PERSONAL, "b", "integrates_with", "a")["worldview"] == "real"
        assert _rel_worldview(conn, PERSONAL, "b", "integrates_with", "a") == "real"
    finally:
        conn.close()


def test_a_transitive_proposition_follows_the_premise_rule() -> None:
    conn = _conn_with_kbs()
    try:
        doc = _doc(conn, "d1", PERSONAL)
        _tools(conn, PERSONAL, "a", "b", "c", "f1", "f2", "f3", "n1", "n2", "n3")
        chains = (("a", "b", "c", "real", "real"), ("f1", "f2", "f3", "real", "fictional"), ("n1", "n2", "n3", "real", None))
        for first, middle, last, wv_one, wv_two in chains:
            dbm.upsert_relation(conn, Relation(type="part_of", source_id=first, target_id=middle, sources=[doc]), kb_id=PERSONAL, worldview=wv_one)
            dbm.upsert_relation(conn, Relation(type="part_of", source_id=middle, target_id=last, sources=[doc]), kb_id=PERSONAL, worldview=wv_two)

        report = tbox_inference.reconcile_kb(conn, kb_id=PERSONAL, dry_run=False, max_hops=2)
        assert report.transitive_added == 3
        derived = {first: _prop(conn, PERSONAL, first, "part_of", last) for first, _, last, _, _ in chains}
        assert {key: (row["rule_id"], row["worldview"]) for key, row in derived.items()} == {"a": ("RULE_TRANSITIVE_2HOP", "real"), "f1": ("RULE_TRANSITIVE_2HOP", "fictional"), "n1": ("RULE_TRANSITIVE_2HOP", None)}
        assert _rel_worldview(conn, PERSONAL, "f1", "part_of", "f3") == "fictional"

        # A second run adds nothing and keeps the values.
        assert tbox_inference.reconcile_kb(conn, kb_id=PERSONAL, dry_run=False, max_hops=2).transitive_added == 0
        assert _prop(conn, PERSONAL, "f1", "part_of", "f3")["worldview"] == "fictional"
    finally:
        conn.close()


def test_a_contradiction_needs_the_same_effective_worldview() -> None:
    conn = _conn_with_kbs()
    try:
        # part_of and competes_with of one pair are disjoint relations. In each knowledge base: pair 1 real against fictional, pair 2 real against not judged, pair 3 not judged against not judged.
        cases = (("m1", "n1", "real", "fictional"), ("m2", "n2", "real", None), ("m3", "n3", None, None))
        for kb_id in (SHARED_REAL, PERSONAL):
            doc = _doc(conn, f"doc-{kb_id}", kb_id)
            for source, target, wv_one, wv_two in cases:
                dbm.upsert_entity(conn, Entity(id=f"{kb_id}-{source}", type="Tool", name=f"Tool {source}"), kb_id=kb_id)
                dbm.upsert_entity(conn, Entity(id=f"{kb_id}-{target}", type="Tool", name=f"Tool {target}"), kb_id=kb_id)
                dbm.upsert_relation(conn, Relation(type="part_of", source_id=f"{kb_id}-{source}", target_id=f"{kb_id}-{target}", sources=[doc]), kb_id=kb_id, worldview=wv_one)
                dbm.upsert_relation(conn, Relation(type="competes_with", source_id=f"{kb_id}-{source}", target_id=f"{kb_id}-{target}", sources=[doc]), kb_id=kb_id, worldview=wv_two)
            tbox_inference.detect_and_tag_contradictions(conn, kb_id=kb_id, dry_run=False, commit=True)

        def tagged(kb_id: int, source: str, target: str) -> bool:
            groups = {_prop(conn, kb_id, f"{kb_id}-{source}", pred, f"{kb_id}-{target}")["contradiction_group_id"] for pred in ("part_of", "competes_with")}
            assert len(groups) == 1 or None in groups
            return groups != {None}

        # A shared real knowledge base: a unit that is not judged is real there (U9).
        assert [tagged(SHARED_REAL, s, t) for s, t, _, _ in cases] == [False, True, True]
        # A personal knowledge base: a unit that is not judged is compared only with units that are not judged.
        assert [tagged(PERSONAL, s, t) for s, t, _, _ in cases] == [False, False, True]
    finally:
        conn.close()


# --- firewall (Section 9) -------------------------------------------------------------------------


def test_the_transfer_between_two_shared_knowledge_bases_is_one_way_and_fails_closed() -> None:
    worldview.check_shared_transfer("real", "real", operation="contribute")
    worldview.check_shared_transfer("fictional", "fictional", operation="contribute")
    worldview.check_shared_transfer("real", "fictional", operation="contribute")

    with pytest.raises(worldview.WorldviewFirewallError) as exc_info:
        worldview.check_shared_transfer("fictional", "real", operation="curate")
    assert exc_info.value.code == "worldview_firewall_blocked"
    assert exc_info.value.status_code == 403
    assert exc_info.value.to_details() == {"source_worldview": "fictional", "target_worldview": "real", "operation": "curate"}
    worldview.check_shared_transfer("fictional", "real", operation="update_kb", allow_override=True)

    # A value that is not a knowledge type (also the "no knowledge type" of a personal knowledge base) fails closed, also with the override.
    for bad_source, bad_target in ((None, "real"), ("real", None), ("mixed", "real"), ("", "real"), ("real", "mixed"), ("fictional", "invalid")):
        with pytest.raises(worldview.WorldviewFirewallError) as exc_info:
            worldview.check_shared_transfer(bad_source, bad_target, operation="fork", allow_override=True)
        assert exc_info.value.code == "worldview_firewall_blocked"


def test_the_projection_keeps_the_real_statements_of_a_stored_extraction() -> None:
    content = {
        "summary": "A novel about the war of 1812.",
        "entities": [
            {"name": "Napoleon", "type": "Person", "worldview": "real", "observations": ["Emperor of the French."], "fictional_observations": ["Talks with Pierre."]},
            {"name": "Moscow", "type": "Org", "worldview": "real", "observations": []},
            {"name": "Pierre Bezukhov", "type": "Person", "worldview": "fictional", "observations": [], "fictional_observations": ["Inherits a fortune."]},
            {"name": "War and Peace", "type": "Document", "worldview": "fictional", "observations": [], "fictional_observations": []},
        ],
        "relations": [
            {"source": "Napoleon", "target": "Moscow", "type": "related_to", "worldview": "real"},
            {"source": "War and Peace", "target": "Napoleon", "type": "mentions", "worldview": "real"},
            {"source": "Pierre Bezukhov", "target": "Napoleon", "type": "related_to", "worldview": "fictional"},
        ],
    }
    before = repr(content)
    result = worldview.project_extraction_for_real(content)
    assert repr(content) == before
    assert (result.refusal, result.kept_statements, result.dropped_statements) == (None, 3, 3)
    assert result.content is not None
    assert result.content["summary"] == content["summary"]
    # The fictional entity that a kept real relation names stays; the other fictional entity goes.
    assert [(e["name"], e["observations"], e.get("fictional_observations")) for e in result.content["entities"]] == [("Napoleon", ["Emperor of the French."], []), ("Moscow", [], None), ("War and Peace", [], [])]
    assert [(r["source"], r["target"]) for r in result.content["relations"]] == [("Napoleon", "Moscow"), ("War and Peace", "Napoleon")]

    # One unit that is not judged refuses the document.
    unjudged = {"entities": [{"name": "Napoleon", "worldview": "real", "observations": ["Emperor."]}, {"name": "Someone", "observations": []}], "relations": []}
    refused = worldview.project_extraction_for_real(unjudged)
    assert (refused.content, refused.refusal) == (None, "worldview_unjudged")
    assert worldview.project_extraction_for_real({"entities": [{"name": "A", "worldview": "real"}], "relations": [{"source": "A", "target": "A", "type": "related_to", "worldview": "mixed"}]}).refusal == "worldview_unjudged"

    # No real statement refuses the document.
    fiction = {"entities": [{"name": "Pierre Bezukhov", "worldview": "fictional", "observations": [], "fictional_observations": ["Inherits a fortune."]}], "relations": []}
    none_left = worldview.project_extraction_for_real(fiction)
    assert (none_left.content, none_left.refusal, none_left.kept_statements, none_left.dropped_statements) == (None, "worldview_no_real_statement", 0, 1)


def test_the_declaration_of_the_source_goes_to_each_unit_that_is_not_judged() -> None:
    content = {
        "entities": [{"name": "Gandalf", "observations": ["A wizard."]}, {"name": "Oxford", "worldview": "real", "observations": ["A city."]}],
        "relations": [{"source": "Gandalf", "target": "Oxford", "type": "related_to"}, {"source": "Oxford", "target": "Gandalf", "type": "related_to", "worldview": "real"}],
    }
    as_fiction = worldview.stamp_unjudged_units(content, "fictional")
    assert as_fiction["entities"] == [{"name": "Gandalf", "worldview": "fictional", "observations": [], "fictional_observations": ["A wizard."]}, {"name": "Oxford", "worldview": "real", "observations": ["A city."]}]
    assert [r["worldview"] for r in as_fiction["relations"]] == ["fictional", "real"]
    as_real = worldview.stamp_unjudged_units(content, "real")
    assert as_real["entities"][0] == {"name": "Gandalf", "worldview": "real", "observations": ["A wizard."]}
    assert "worldview" not in content["entities"][0]
    # Each unit is judged after the stamp, thus the projection does not refuse it as not judged.
    assert worldview.project_extraction_for_real(as_real).refusal is None
    with pytest.raises(ValueError, match="invalid worldview"):
        worldview.stamp_unjudged_units(content, "mixed")  # ty: ignore[invalid-argument-type]


# --- knowledge type of a shared knowledge base ----------------------------------------------------


def test_the_change_of_the_knowledge_type_of_a_shared_knowledge_base_obeys_the_firewall_and_records_the_override(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    manager = KnowledgeBaseManager(settings)
    shared = manager.define_kb("Lore Real", knowledge_type="real", account_id=1)
    assert (shared.knowledge_type, shared.effective_knowledge_type) == ("real", "real")

    conn = dbm.connect(settings.db_file)
    try:
        theme = themes_store.create_theme(conn, label="Real Theme", knowledge_type="real")
        themes_store.add_theme_member(conn, theme_id=theme["id"], kb_id=shared.id, source="computed")
        conn.commit()
    finally:
        conn.close()

    # real -> fictional passes and removes the rows of the real theme.
    flipped = manager.update_kb(shared.id, knowledge_type="fictional")
    assert (flipped.knowledge_type, flipped.effective_knowledge_type) == ("fictional", "fictional")
    conn = dbm.connect(settings.db_file)
    try:
        assert themes_store.themes_of_kb(conn, shared.id) == []
        assert worldview.kb_knowledge_type(conn, shared.id) == "fictional"
    finally:
        conn.close()

    # fictional -> real without the override is refused and changes nothing.
    with pytest.raises(worldview.WorldviewFirewallError) as exc_info:
        manager.update_kb(shared.id, knowledge_type="real")
    assert (exc_info.value.code, exc_info.value.status_code) == ("worldview_firewall_blocked", 403)
    with pytest.raises(worldview.WorldviewFirewallError) as admin_exc:
        manager.update_kb(shared.id, knowledge_type="real", allow_worldview_override=True, reason="valid reason")
    assert admin_exc.value.code == "worldview_firewall_admin_only"
    for bad_reason in (None, "   ", "x" * 501):
        with pytest.raises(worldview.WorldviewFirewallError) as reason_exc:
            manager.update_kb(shared.id, knowledge_type="real", allow_worldview_override=True, actor_account_id=1, reason=bad_reason)
        assert (reason_exc.value.code, reason_exc.value.status_code) == ("reason_required", 422)
    assert manager.get_kb(shared.id).effective_knowledge_type == "fictional"

    # The override of an administrator changes the type and records one audit row.
    rescued = manager.update_kb(shared.id, knowledge_type="real", allow_worldview_override=True, actor_account_id=1, reason="  Misclassified historical archive  ", operation="admin_override")
    assert (rescued.knowledge_type, rescued.effective_knowledge_type) == ("real", "real")
    conn = dbm.connect(settings.db_file)
    try:
        overrides = kb_collab.list_worldview_overrides(conn, shared.id)
        assert [(o["actor_account_id"], o["operation"], o["from_worldview"], o["to_worldview"], o["reason"]) for o in overrides] == [(1, "admin_override", "fictional", "real", "Misclassified historical archive")]
    finally:
        conn.close()


# --- migration step v65 after v85 -----------------------------------------------------------------


def test_the_step_v65_keeps_remote_knowledge_bases_and_gives_no_worldview_to_a_personal_knowledge_base(tmp_path: Path) -> None:
    assert "firewall_blocked" not in remote_kbs.TABLES["kf_remote_knowledge_bases"]
    db_path = tmp_path / "claire.db"
    conn = dbm.connect(db_path)
    try:
        dbm.init_db(conn)
        assert {"effective_knowledge_type", "worldview_updated_at"} <= dbm._column_names(conn, "knowledge_bases")
        assert "worldview_hint" not in dbm._column_names(conn, "documents")
        assert "firewall_blocked" in dbm._column_names(conn, "kf_remote_knowledge_bases")
        assert dbm._table_exists(conn, "kb_worldview_overrides")

        # Give the database the shape of version 64.
        _insert_account(conn, 2, "alice")
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, knowledge_type, state, created_at, updated_at) VALUES (10, 10, 'Shared Real', 0, 1, NULL, 'real', 'active', 1, 1)")
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, knowledge_type, state, created_at, updated_at) VALUES (11, 11, 'Shared Fic', 0, 1, NULL, 'fictional', 'active', 1, 1)")
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, state, created_at, updated_at) VALUES (12, 12, '', 1, 1, 2, 'active', 1, 1)")
        conn.execute("INSERT INTO documents (id, kb_id, url, title, raw_text) VALUES ('d12', 12, 'https://example.com/12/d12', 'd12', 'sample text')")
        themes_store.save_document_match(conn, document_id="d12", kb_id=12, theme_id=99, knowledge_type="fictional", score=0.9, now=1.0)
        conn.execute(
            "INSERT INTO kf_remote_knowledge_bases (iri, domain, url, label, description, knowledge_type, document_count, entity_count, relation_count, signature, payload, first_seen_at, seen_at, changed_at) "
            "VALUES ('https://peer.example/kb/1', 'peer.example', 'https://peer.example/kb/1', 'Remote Real', 'desc', 'real', 1, 2, 1, NULL, '{}', 1.0, 1.0, 1.0)"
        )
        conn.execute("DROP INDEX IF EXISTS idx_kb_worldview_overrides_kb")
        conn.execute("DROP TABLE kb_worldview_overrides")
        conn.execute("ALTER TABLE kf_remote_knowledge_bases DROP COLUMN firewall_blocked")
        conn.execute("ALTER TABLE knowledge_bases DROP COLUMN worldview_updated_at")
        conn.execute("ALTER TABLE knowledge_bases DROP COLUMN effective_knowledge_type")
        conn.execute("UPDATE meta SET value='64' WHERE key='schema_version'")
        conn.commit()
    finally:
        conn.close()

    for _ in range(2):
        upgraded = dbm.connect(db_path)
        try:
            dbm.init_db(upgraded)
            assert dbm.stored_schema_version(upgraded) == dbm.SCHEMA_VERSION
        finally:
            upgraded.close()

    verify = dbm.connect(db_path)
    try:
        assert not dbm._table_exists(verify, "kf_remote_knowledge_bases_retired_v30")
        remote = remote_kbs.get_by_iri(verify, "https://peer.example/kb/1")
        assert remote is not None and remote.label == "Remote Real" and remote.firewall_blocked is False

        rows = {int(r["id"]): (r["effective_knowledge_type"], r["worldview_updated_at"]) for r in verify.execute("SELECT id, effective_knowledge_type, worldview_updated_at FROM knowledge_bases WHERE id IN (10, 11, 12)").fetchall()}
        # A fictional document match gives no worldview to the personal knowledge base.
        assert {kb_id: value[0] for kb_id, value in rows.items()} == {10: "real", 11: "fictional", 12: None}
        assert all(ts is not None for _, ts in rows.values())
        assert verify.execute("SELECT COUNT(*) FROM kb_document_matches WHERE kb_id=12").fetchone()[0] == 1

        with pytest.raises(sqlite3.IntegrityError):
            verify.execute("UPDATE knowledge_bases SET effective_knowledge_type='mixed' WHERE id=10")
        with pytest.raises(sqlite3.IntegrityError):
            verify.execute("INSERT INTO kb_worldview_overrides (kb_id, actor_account_id, operation, from_worldview, to_worldview, reason, created_at) VALUES (11, 1, 'update_kb', 'fictional', 'real', '   ', 1.0)")
    finally:
        verify.close()
