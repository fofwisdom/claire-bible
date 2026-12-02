"""Unit tests for M3.1 Declarative TBox, Ontology Registry/Spec export, and TBox Entity Resolution."""

from __future__ import annotations

import sqlite3

import pytest

from claire.api.v1.schemas import ExtractionSpecResponse
from claire.extract.decision import rollback_resolution
from claire.extract.resolver import (
    GENERIC_ENTITY_TYPES,
    _refined_entity_type,
    is_type_compatible,
    passes_hard_invariants,
    resolve_or_create,
)
from claire.ingest.client_extraction import get_extraction_spec
from claire.ontology import (
    CLASSES,
    ENTITY_DESCRIPTIONS,
    PROVISIONAL_TYPE_PATTERN,
    RELATIONS,
    RELATION_DESCRIPTIONS,
    RELATION_DOMAIN_RANGE,
    TBOX_VERSION,
    EntityType,
    RelationType,
    TBoxRegistry,
    acyclic_family,
    ancestors,
    are_classes_compatible,
    effective_disjoint_classes,
    export_ontology_spec,
    is_abstract_class,
    is_disjoint_class,
    is_generic_class,
    is_subclass_of,
    relation_ancestors,
    relation_descendants,
    subclasses,
    tbox,
    validate_relation,
)
from claire.ontology.base import Entity
from claire.store import db as dbm
from claire.store.vectors import VectorStore


def _init_memory_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    dbm.init_db(conn)
    return conn


# --- 1. Declarative TBox Class Lattice & Compatibility ---


def test_tbox_16_class_lattice_hierarchy_and_abstract_generic_flags() -> None:
    expected_classes = {
        "Thing",
        "Concept",
        "Note",
        "Agent",
        "Person",
        "Org",
        "Work",
        "SoftwareArtifact",
        "Tool",
        "Framework",
        "Model",
        "Repo",
        "Publication",
        "Paper",
        "Article",
        "Event",
    }
    assert set(CLASSES) == expected_classes
    assert len(CLASSES) == 16
    assert TBOX_VERSION == "tbox-v1"
    assert isinstance(tbox.tbox, TBoxRegistry)

    # Preserve concrete 11-type EntityType & 11-type RelationType string values unchanged.
    assert {e.value for e in EntityType} == {"Tool", "Framework", "Model", "Paper", "Article", "Repo", "Concept", "Person", "Org", "Event", "Note"}
    assert {r.value for r in RelationType} == {"implements", "alternative_to", "competes_with", "authored_by", "cites", "part_of", "uses", "integrates_with", "improves", "derived_from", "related_to"}

    # Abstract & generic flags
    for abs_cls in ("Thing", "Agent", "Work", "SoftwareArtifact", "Publication"):
        assert is_abstract_class(abs_cls) is True
    for concrete_cls in ("Concept", "Note", "Person", "Org", "Tool", "Framework", "Model", "Repo", "Paper", "Article", "Event"):
        assert is_abstract_class(concrete_cls) is False

    for gen_cls in ("Thing", "Concept", "Note"):
        assert is_generic_class(gen_cls) is True
    for non_gen in ("Agent", "Person", "Org", "Work", "SoftwareArtifact", "Tool", "Paper", "Event"):
        assert is_generic_class(non_gen) is False

    # Ancestor chains and subClassOf
    assert ancestors("Tool") == ("Tool", "SoftwareArtifact", "Work", "Thing")
    assert ancestors("Paper") == ("Paper", "Publication", "Work", "Thing")
    assert ancestors("Person") == ("Person", "Agent", "Thing")
    assert ancestors("Note") == ("Note", "Concept", "Thing")
    assert ancestors("Thing") == ("Thing",)
    assert ancestors("CustomType") == ("CustomType",)

    assert is_subclass_of("Tool", "SoftwareArtifact") is True
    assert is_subclass_of("Tool", "Work") is True
    assert is_subclass_of("Tool", "Thing") is True
    assert is_subclass_of("tool", "work") is True
    assert is_subclass_of("Paper", "Publication") is True
    assert is_subclass_of("Paper", "SoftwareArtifact") is False
    assert is_subclass_of("Person", "Work") is False

    assert subclasses("Work", include_abstract=False) == frozenset({"Tool", "Framework", "Model", "Repo", "Paper", "Article"})
    assert subclasses("Agent", include_abstract=True) == frozenset({"Agent", "Person", "Org"})


def test_tbox_downward_disjointness_and_class_compatibility() -> None:
    # Downward inheritance & symmetric closure
    assert is_disjoint_class("Person", "Tool") is True
    assert is_disjoint_class("Tool", "Person") is True
    assert is_disjoint_class("Org", "Tool") is True
    assert is_disjoint_class("Org", "Paper") is True
    assert is_disjoint_class("Agent", "Work") is True
    assert is_disjoint_class("Event", "Person") is True
    assert is_disjoint_class("Event", "Tool") is True
    assert is_disjoint_class("Event", "Org") is True
    assert is_disjoint_class("Event", "Paper") is False

    # Generic classes are never disjoint with concrete classes
    assert is_disjoint_class("Concept", "Person") is False
    assert is_disjoint_class("Concept", "Tool") is False
    assert is_disjoint_class("Note", "Person") is False
    assert is_disjoint_class("Thing", "Tool") is False

    # Unknown / provisional class names are non-disjoint
    assert is_disjoint_class("Product", "Tool") is False
    assert is_disjoint_class("CustomType", "Person") is False

    assert {"Work", "SoftwareArtifact", "Tool", "Publication", "Paper", "Event"}.issubset(effective_disjoint_classes("Person"))
    assert effective_disjoint_classes("Concept") == frozenset()

    # Compatibility
    assert are_classes_compatible("Tool", "Tool") is True
    assert are_classes_compatible("Tool", "SoftwareArtifact") is True
    assert are_classes_compatible("Work", "Tool") is True
    assert are_classes_compatible("Concept", "Tool") is True
    assert are_classes_compatible("Note", "Person") is True
    assert are_classes_compatible("Tool", "Framework") is False
    assert are_classes_compatible("Person", "Tool") is False
    assert are_classes_compatible("Person", "Tool", provisional=True) is False
    assert are_classes_compatible("CustomType", "Tool", provisional=True) is True
    assert are_classes_compatible("CustomType", "Tool", provisional=False) is False
    assert are_classes_compatible("Product", "Product") is True


# --- 2. Declarative TBox Relation Axioms & Validation ---


def test_tbox_11_relation_axioms_hierarchy_and_acyclic_family() -> None:
    expected_relations = {
        "related_to",
        "authored_by",
        "cites",
        "part_of",
        "uses",
        "implements",
        "integrates_with",
        "alternative_to",
        "competes_with",
        "improves",
        "derived_from",
    }
    assert set(RELATIONS) == expected_relations
    assert len(RELATIONS) == 11

    assert RELATIONS["related_to"].symmetric is True
    assert RELATIONS["related_to"].materialize_symmetry is False
    assert RELATIONS["related_to"].acyclic is False

    assert RELATIONS["cites"].acyclic is False
    assert RELATIONS["authored_by"].acyclic is True
    assert RELATIONS["authored_by"].exclusive_temporal is False
    assert RELATIONS["authored_by"].disjoint_with == frozenset({"part_of"})

    assert RELATIONS["part_of"].transitive is True
    assert RELATIONS["part_of"].acyclic is True
    assert RELATIONS["part_of"].disjoint_with == frozenset({"authored_by", "competes_with"})

    for sym_rel in ("integrates_with", "alternative_to", "competes_with"):
        assert RELATIONS[sym_rel].symmetric is True
        assert RELATIONS[sym_rel].materialize_symmetry is True
        assert RELATIONS[sym_rel].inverse_of == sym_rel

    assert relation_ancestors("implements") == ("implements", "uses", "related_to")
    assert relation_ancestors("improves") == ("improves", "derived_from", "related_to")
    assert relation_descendants("uses") == frozenset({"uses", "implements"})
    assert relation_descendants("derived_from") == frozenset({"derived_from", "improves"})

    assert acyclic_family("implements") == frozenset({"implements", "uses"})
    assert acyclic_family("uses") == frozenset({"uses", "implements"})
    assert acyclic_family("improves") == frozenset({"improves", "derived_from"})
    assert acyclic_family("derived_from") == frozenset({"derived_from", "improves"})
    assert acyclic_family("part_of") == frozenset({"part_of"})
    assert acyclic_family("cites") == frozenset()
    assert acyclic_family("related_to") == frozenset()

    # Keep descriptions and RELATION_DOMAIN_RANGE synchronized with TBox
    for et in EntityType:
        assert CLASSES[et.value].description == ENTITY_DESCRIPTIONS[et]
    for rt in RelationType:
        assert RELATIONS[rt.value].description == RELATION_DESCRIPTIONS[rt]
    assert RELATION_DOMAIN_RANGE[RelationType.RELATED_TO] == (None, None)
    assert RELATION_DOMAIN_RANGE[RelationType.AUTHORED_BY][1] == {EntityType.PERSON, EntityType.ORG}


def test_tbox_validate_relation_subclass_expansion_and_provisional() -> None:
    # Subclass expansion accepts valid concrete subtypes
    assert validate_relation("authored_by", "Tool", "Person").ok is True
    assert validate_relation("authored_by", "Repo", "Org").ok is True
    assert validate_relation("authored_by", "Event", "Person").ok is True
    assert validate_relation("implements", "Repo", "Paper").ok is True
    assert validate_relation("implements", "Tool", "Framework").ok is True
    assert validate_relation("integrates_with", "Tool", "Framework").ok is True
    assert validate_relation("competes_with", "Org", "Person").ok is True
    assert validate_relation("related_to", "Concept", "Person").ok is True

    # Domain/range violations rejected deterministically
    r1 = validate_relation("implements", "Person", "Tool")
    assert r1.ok is False and r1.provisional is False
    r2 = validate_relation("authored_by", "Person", "Tool")
    assert r2.ok is False and r2.provisional is False
    r3 = validate_relation("integrates_with", "Person", "Tool")
    assert r3.ok is False and r3.provisional is False
    r4 = validate_relation("uses", "Tool", "Person")
    assert r4.ok is False and r4.provisional is False

    # Provisional relation and provisional entity pass-through
    prov_rel = validate_relation("enchanted_by", "Concept", "Tool")
    assert prov_rel.ok is True and prov_rel.provisional is True
    prov_ent = validate_relation("authored_by", "magic_artifact", "Person")
    assert prov_ent.ok is True and prov_ent.provisional is False


# --- 3. Export Ontology Spec & Sealed ExtractionSpecResponse ---


def test_export_ontology_spec_and_extraction_spec_response_sealed_validation() -> None:
    exported = export_ontology_spec()
    assert {"entity_types", "relation_types", "provisional_type_pattern", "catch_all_disallowed_as_dump", "prompt_block", "tbox_version", "classes", "class_hierarchy", "relation_axioms"}.issubset(exported.keys())
    assert exported["provisional_type_pattern"] == PROVISIONAL_TYPE_PATTERN
    assert exported["tbox_version"] == TBOX_VERSION
    classes_spec = exported["classes"]
    hierarchy_spec = exported["class_hierarchy"]
    rel_axioms = exported["relation_axioms"]
    assert isinstance(classes_spec, dict) and len(classes_spec) == 16
    assert isinstance(hierarchy_spec, dict) and len(hierarchy_spec) == 16
    assert isinstance(rel_axioms, dict) and len(rel_axioms) == 11

    assert rel_axioms["integrates_with"]["materialize_symmetry"] is True
    assert rel_axioms["related_to"]["materialize_symmetry"] is False
    assert "exclusive_temporal" in rel_axioms["authored_by"]
    assert rel_axioms["authored_by"]["exclusive_temporal"] is False

    for wv in ("real", "fictional"):
        spec = get_extraction_spec(wv)
        model = ExtractionSpecResponse.model_validate(spec)
        assert model.ontology["tbox_version"] == TBOX_VERSION
        assert model.ontology["relation_axioms"]["integrates_with"]["materialize_symmetry"] is True
        assert model.ontology["relation_axioms"]["related_to"]["materialize_symmetry"] is False


# --- 4. Resolver Integration (Disjoint Blocking, Type Refinement, Phase 1 Preservation) ---


def test_resolver_hard_invariants_block_disjoint_exact_norm_even_provisional() -> None:
    assert GENERIC_ENTITY_TYPES == {"Concept", "Note"}

    # Disjoint pairs MUST return False even on exact normalized name match AND even with provisional=True
    for t1, t2 in (
        ("Person", "Tool"),
        ("Org", "Tool"),
        ("Agent", "Work"),
        ("Event", "Person"),
        ("Event", "Tool"),
        ("Person", "Paper"),
    ):
        assert is_type_compatible(t1, t2) is False
        assert is_type_compatible(t1, t2, provisional=True) is False
        assert passes_hard_invariants("Mercury", t1, "Mercury", t2, provisional=False) is False
        assert passes_hard_invariants("Mercury", t1, "Mercury", t2, provisional=True) is False

    # Non-disjoint concrete siblings with exact norm_name still merge (e.g., Docker Tool vs Framework)
    assert passes_hard_invariants("Docker", "Tool", "Docker", "Framework") is True
    # Unknown / provisional types preserved cleanly
    assert passes_hard_invariants("vSphere 8.0", "Product", "vSphere 8.0", "Product") is True
    assert passes_hard_invariants("NewThing", "CustomType", "OldThing", "Tool", provisional=True) is True


def test_resolver_creates_distinct_entities_across_gates_for_disjoint_homonyms() -> None:
    conn = _init_memory_db()
    vstore = VectorStore(conn, "brute")

    # 1. Gate 1a exact norm_name: Mercury (Person) vs Mercury (Tool)
    res_p = resolve_or_create(conn, vstore, name="Mercury", etype="Person", aliases=["Hermes"], observations=["Roman messenger deity"], document_id="doc_1")
    res_t = resolve_or_create(conn, vstore, name="Mercury", etype="Tool", aliases=[], observations=["Logic programming language"], document_id="doc_2")
    assert res_p.created is True and res_t.created is True
    assert res_p.entity.id != res_t.entity.id
    assert len(dbm.find_entities_by_name_or_alias(conn, "mercury")) == 2

    # 2. Gate 1a exact norm_name: Atlas (Org) vs Atlas (Tool)
    res_org = resolve_or_create(conn, vstore, name="Atlas", etype="Org", aliases=[], observations=["Research org"], document_id="doc_3")
    res_tool = resolve_or_create(conn, vstore, name="Atlas", etype="Tool", aliases=[], observations=["Search tool"], document_id="doc_4")
    assert res_org.created is True and res_tool.created is True
    assert res_org.entity.id != res_tool.entity.id

    # 3. Gate 1b alias match blocked on disjointness (Person vs Tool with no same-type Tool entity)
    res_apollo = resolve_or_create(conn, vstore, name="Apollo", etype="Person", aliases=["Phoebus"], observations=["Mythic figure"], document_id="doc_5a")
    res_alias_blocked = resolve_or_create(conn, vstore, name="Phoebus CLI", etype="Tool", aliases=["Apollo"], observations=["Tool alias collision test"], document_id="doc_5b")
    assert res_alias_blocked.created is True
    assert res_alias_blocked.entity.id != res_apollo.entity.id

    # 4. Gate 2 vector high-confidence candidate blocked by disjointness
    vstore.put(res_p.entity.id, [1.0, 0.0], "test")
    res_vec_blocked = resolve_or_create(
        conn,
        vstore,
        name="Mercury CLI",
        etype="Tool",
        aliases=[],
        observations=["CLI binary"],
        document_id="doc_6",
        embed_fn=lambda: [1.0, 0.0],
        embed_model="test",
    )
    assert res_vec_blocked.created is True
    assert res_vec_blocked.decision is not None
    assert res_vec_blocked.decision.candidates is not None
    p_trace = next(c for c in res_vec_blocked.decision.candidates if c["id"] == res_p.entity.id)
    assert p_trace["outcome"] == "invariant_reject"
    assert any(eid == res_p.entity.id for eid, _ in res_vec_blocked.relational_candidates)


def test_resolver_type_refinement_and_prev_type_rollback_with_non_overwrite_guards() -> None:
    conn = _init_memory_db()
    vstore = VectorStore(conn, "brute")

    # 1. Concept -> Tool refines to Tool and restores Concept on rollback
    e_concept = Entity(type="Concept", name="BetaEngine", observations=["Search concept"], sources=["doc_1"])
    dbm.upsert_entity(conn, e_concept)
    res_ref = resolve_or_create(conn, vstore, name="BetaEngine", etype="Tool", aliases=[], observations=["Search CLI tool"], document_id="doc_2")
    assert res_ref.created is False
    assert res_ref.entity.type == "Tool"
    assert res_ref.decision is not None and res_ref.decision.rollback_payload is not None
    assert res_ref.decision.rollback_payload["prev_type"] == "Concept"
    assert rollback_resolution(conn, res_ref.decision) is True
    restored = dbm.get_entity(conn, e_concept.id)
    assert restored is not None and restored.type == "Concept"

    # 2. Abstract Work -> Tool refines to Tool and restores Work on rollback
    e_work = Entity(type="Work", name="GammaKit", observations=["Created artifact"], sources=["doc_1"])
    dbm.upsert_entity(conn, e_work)
    res_work = resolve_or_create(conn, vstore, name="GammaKit", etype="Tool", aliases=[], observations=["CLI tool"], document_id="doc_2")
    assert res_work.created is False
    assert res_work.entity.type == "Tool"
    assert res_work.decision is not None and res_work.decision.rollback_payload is not None
    assert res_work.decision.rollback_payload["prev_type"] == "Work"
    assert rollback_resolution(conn, res_work.decision) is True
    restored_work = dbm.get_entity(conn, e_work.id)
    assert restored_work is not None and restored_work.type == "Work"

    # 3. Tool -> Concept, Tool -> Framework, and Concept -> Work (abstract) MUST NOT overwrite existing type
    e_tool = Entity(type="Tool", name="DeltaTool", observations=["Concrete tool"], sources=["doc_1"])
    dbm.upsert_entity(conn, e_tool)
    res_tc = resolve_or_create(conn, vstore, name="DeltaTool", etype="Concept", aliases=[], observations=["Concept mention"], document_id="doc_2")
    assert res_tc.entity.type == "Tool"
    assert res_tc.decision is not None and res_tc.decision.rollback_payload is not None
    assert res_tc.decision.rollback_payload["prev_type"] is None

    res_tf = resolve_or_create(conn, vstore, name="DeltaTool", etype="Framework", aliases=[], observations=["Framework mention"], document_id="doc_3")
    assert res_tf.entity.type == "Tool"
    assert res_tf.decision is not None and res_tf.decision.rollback_payload is not None
    assert res_tf.decision.rollback_payload["prev_type"] is None

    e_cw = Entity(type="Concept", name="EpsilonAbs", observations=["Generic concept"], sources=["doc_1"])
    dbm.upsert_entity(conn, e_cw)
    res_cw = resolve_or_create(conn, vstore, name="EpsilonAbs", etype="Work", aliases=[], observations=["Abstract mention"], document_id="doc_2")
    assert res_cw.entity.type == "Concept"
    assert res_cw.decision is not None and res_cw.decision.rollback_payload is not None
    assert res_cw.decision.rollback_payload["prev_type"] is None


def test_resolver_provisional_or_unknown_type_does_not_overwrite_generic_seed() -> None:
    assert _refined_entity_type("Concept", "quantum_device") is None
    assert _refined_entity_type("Concept", "Arbitrary Unknown") is None
    assert _refined_entity_type("Note", "quantum_device") is None
    assert _refined_entity_type("Note", "Arbitrary Unknown") is None
    assert _refined_entity_type("tool", "Tool") is None
    assert _refined_entity_type("Concept", "tool") == "Tool"

    conn = _init_memory_db()
    vstore = VectorStore(conn, "brute")

    # Merging a provisional/unknown type into an existing seed Concept MUST preserve Concept + provisional=False.
    e_concept = Entity(type="Concept", name="QuantumGadget", observations=["generic"], sources=["doc1"], provisional=False)
    dbm.upsert_entity(conn, e_concept)
    res_c = resolve_or_create(conn, vstore, name="QuantumGadget", etype="quantum_device", aliases=[], observations=["custom"], document_id="doc2", provisional=True)
    persisted_c = dbm.get_entity(conn, e_concept.id)
    assert res_c.created is False
    assert persisted_c is not None
    assert persisted_c.type == "Concept"
    assert persisted_c.provisional is False
    assert persisted_c.is_known_type() is True
    assert res_c.decision is not None and res_c.decision.rollback_payload is not None
    assert res_c.decision.rollback_payload["prev_type"] is None

    # Merging a provisional/unknown type into an existing seed Note MUST likewise preserve Note + provisional=False.
    e_note = Entity(type="Note", name="FieldMemo", observations=["initial note"], sources=["doc1"], provisional=False)
    dbm.upsert_entity(conn, e_note)
    res_n = resolve_or_create(conn, vstore, name="FieldMemo", etype="custom_field_note", aliases=[], observations=["provisional note"], document_id="doc2", provisional=True)
    persisted_n = dbm.get_entity(conn, e_note.id)
    assert res_n.created is False
    assert persisted_n is not None
    assert persisted_n.type == "Note"
    assert persisted_n.provisional is False
    assert persisted_n.is_known_type() is True
    assert res_n.decision is not None and res_n.decision.rollback_payload is not None
    assert res_n.decision.rollback_payload["prev_type"] is None

    # Case-variant same-class merge MUST NOT record prev_type.
    e_case = Entity(type="tool", name="CaseCli", observations=["lower type"], sources=["doc1"], provisional=False)
    dbm.upsert_entity(conn, e_case)
    res_case = resolve_or_create(conn, vstore, name="CaseCli", etype="Tool", aliases=[], observations=["canonical type"], document_id="doc2")
    persisted_case = dbm.get_entity(conn, e_case.id)
    assert res_case.created is False
    assert persisted_case is not None
    assert persisted_case.type == "tool"
    assert res_case.decision is not None and res_case.decision.rollback_payload is not None
    assert res_case.decision.rollback_payload["prev_type"] is None


def test_resolver_preserves_phase1_worldview_same_as_and_based_on() -> None:
    conn = _init_memory_db()
    vstore = VectorStore(conn, "brute")

    # Fictional worldview strips same_as and preserves based_on while respecting TBox refinement/disjointness
    res_create = resolve_or_create(
        conn,
        vstore,
        name="Aegis",
        etype="Concept",
        aliases=[],
        observations=["Mythic shield concept"],
        document_id="doc_f1",
        props={"same_as": ["wd:Q42"], "based_on": ["wd:Q12345"]},
        worldview="fictional",
    )
    assert res_create.created is True
    assert "same_as" not in res_create.entity.props
    assert res_create.entity.props.get("based_on") == ["wd:Q12345"]

    # Compatible merge refines Concept -> Tool while keeping same_as stripped and merging based_on
    res_merge = resolve_or_create(
        conn,
        vstore,
        name="Aegis",
        etype="Tool",
        aliases=[],
        observations=["Defensive tool"],
        document_id="doc_f2",
        props={"same_as": ["wd:Q99"], "based_on": ["isbn:9780131103627"]},
        worldview="fictional",
    )
    assert res_merge.created is False
    assert res_merge.entity.id == res_create.entity.id
    assert res_merge.entity.type == "Tool"
    assert "same_as" not in res_merge.entity.props
    assert res_merge.entity.props.get("based_on") == ["isbn:9780131103627", "wd:Q12345"]

    # Disjoint Person with same name creates a distinct entity in the same fictional KB
    res_person = resolve_or_create(
        conn,
        vstore,
        name="Aegis",
        etype="Person",
        aliases=[],
        observations=["Character named Aegis"],
        document_id="doc_f3",
        props={"same_as": ["wd:Q77"], "based_on": ["wd:Q88"]},
        worldview="fictional",
    )
    assert res_person.created is True
    assert res_person.entity.id != res_create.entity.id
    assert "same_as" not in res_person.entity.props
    assert res_person.entity.props.get("based_on") == ["wd:Q88"]
