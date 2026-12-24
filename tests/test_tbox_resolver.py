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
    classify_entity_type,
    classify_relation_type,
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
from claire.ontology.base import Entity, Relation
from claire.store import db as dbm
from claire.store import inference as tbox_inference
from claire.store.vectors import VectorStore


def _init_memory_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    dbm.init_db(conn)
    return conn


# --- 1. Declarative TBox Class Lattice & Compatibility ---


def test_tbox_19_class_lattice_hierarchy_and_abstract_generic_flags() -> None:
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
        "Place",
        "CreativeWork",
        "PhysicalObject",
    }
    assert set(CLASSES) == expected_classes
    assert len(CLASSES) == 19
    assert TBOX_VERSION == "tbox-v2"
    assert isinstance(tbox.tbox, TBoxRegistry)

    # The 11 entity type values and the 11 relation type values of tbox-v1 stay unchanged; tbox-v2 adds 3 of each.
    assert {e.value for e in EntityType} == {"Tool", "Framework", "Model", "Paper", "Article", "Repo", "Concept", "Person", "Org", "Event", "Note", "Place", "CreativeWork", "PhysicalObject"}
    assert {r.value for r in RelationType} == {"implements", "alternative_to", "competes_with", "authored_by", "cites", "part_of", "uses", "integrates_with", "improves", "derived_from", "related_to", "located_in", "member_of", "appears_in"}

    # Abstract & generic flags
    for abs_cls in ("Thing", "Agent", "Work", "SoftwareArtifact", "Publication"):
        assert is_abstract_class(abs_cls) is True
    for concrete_cls in ("Concept", "Note", "Person", "Org", "Tool", "Framework", "Model", "Repo", "Paper", "Article", "Event", "Place", "CreativeWork", "PhysicalObject"):
        assert is_abstract_class(concrete_cls) is False

    for gen_cls in ("Thing", "Concept", "Note"):
        assert is_generic_class(gen_cls) is True
    for non_gen in ("Agent", "Person", "Org", "Work", "SoftwareArtifact", "Tool", "Paper", "Event", "Place", "CreativeWork", "PhysicalObject"):
        assert is_generic_class(non_gen) is False

    # Ancestor chains and subClassOf
    assert ancestors("Tool") == ("Tool", "SoftwareArtifact", "Work", "Thing")
    assert ancestors("Paper") == ("Paper", "Publication", "Work", "Thing")
    assert ancestors("Person") == ("Person", "Agent", "Thing")
    assert ancestors("Note") == ("Note", "Concept", "Thing")
    assert ancestors("Place") == ("Place", "Thing")
    assert ancestors("CreativeWork") == ("CreativeWork", "Work", "Thing")
    assert ancestors("PhysicalObject") == ("PhysicalObject", "Thing")
    assert ancestors("Thing") == ("Thing",)
    assert ancestors("CustomType") == ("CustomType",)

    assert is_subclass_of("Tool", "SoftwareArtifact") is True
    assert is_subclass_of("Tool", "Work") is True
    assert is_subclass_of("Tool", "Thing") is True
    assert is_subclass_of("tool", "work") is True
    assert is_subclass_of("Paper", "Publication") is True
    assert is_subclass_of("Paper", "SoftwareArtifact") is False
    assert is_subclass_of("Person", "Work") is False

    assert subclasses("Work", include_abstract=False) == frozenset({"Tool", "Framework", "Model", "Repo", "Paper", "Article", "CreativeWork"})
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

    # tbox-v2 classes: `Place` is disjoint with `Person` and the software classes; `CreativeWork` has the disjointness of `Work`; `PhysicalObject` has none.
    assert effective_disjoint_classes("Place") == frozenset({"Person", "SoftwareArtifact", "Tool", "Framework", "Model", "Repo"})
    assert effective_disjoint_classes("CreativeWork") == frozenset({"Agent", "Person", "Org"})
    assert effective_disjoint_classes("PhysicalObject") == frozenset()
    assert is_disjoint_class("Place", "Org") is False
    assert is_disjoint_class("Place", "Event") is False
    # A thing that tbox-v1 stored as `Concept` or `Tool` can merge with the same thing in a new class.
    for new_cls in ("Place", "CreativeWork", "PhysicalObject"):
        assert are_classes_compatible("Concept", new_cls) is True
    assert is_disjoint_class("Tool", "PhysicalObject") is False
    assert is_disjoint_class("Tool", "CreativeWork") is False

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


def test_tbox_14_relation_axioms_hierarchy_and_acyclic_family() -> None:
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
        "located_in",
        "member_of",
        "appears_in",
    }
    assert set(RELATIONS) == expected_relations
    assert len(RELATIONS) == 14

    # The relations of tbox-v2 have the parent `related_to` and no axiom flag.
    for new_rel in ("located_in", "member_of", "appears_in"):
        rdef = RELATIONS[new_rel]
        assert rdef.parent == "related_to"
        assert (rdef.symmetric, rdef.transitive, rdef.acyclic, rdef.exclusive_temporal) == (False, False, False, False)
        assert rdef.inverse_of is None and rdef.disjoint_with == frozenset()
        assert acyclic_family(new_rel) == frozenset()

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

    assert relation_ancestors("implements") == ("implements", "related_to")
    assert relation_ancestors("improves") == ("improves", "derived_from", "related_to")
    assert relation_descendants("uses") == frozenset({"uses"})
    assert relation_descendants("implements") == frozenset({"implements"})
    assert relation_descendants("derived_from") == frozenset({"derived_from", "improves"})

    assert RELATIONS["uses"].acyclic is False
    assert acyclic_family("uses") == frozenset()
    assert acyclic_family("implements") == frozenset({"implements"})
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


def test_tbox_v2_relations_validate_domain_and_range() -> None:
    # `located_in`: a place, an organization, an event, a physical object, or a person is in a place.
    for source_type in ("Place", "Org", "Event", "PhysicalObject", "Person"):
        assert validate_relation("located_in", source_type, "Place").ok is True
    wrong_target = validate_relation("located_in", "Org", "Org")
    assert wrong_target.ok is False and wrong_target.provisional is False and "range" in wrong_target.reason
    wrong_source = validate_relation("located_in", "Tool", "Place")
    assert wrong_source.ok is False and "domain" in wrong_source.reason

    # `member_of`: a person or an organization is a member of an organization.
    assert validate_relation("member_of", "Person", "Org").ok is True
    assert validate_relation("member_of", "Org", "Org").ok is True
    assert validate_relation("member_of", "Person", "Person").ok is False
    assert validate_relation("member_of", "Place", "Org").ok is False

    # `appears_in`: each concrete class appears in a work (a creative work, a publication, a software artifact).
    for et in EntityType:
        assert validate_relation("appears_in", et.value, "CreativeWork").ok is True
    assert validate_relation("appears_in", "Person", "Article").ok is True
    assert validate_relation("appears_in", "Place", "Tool").ok is True
    assert validate_relation("appears_in", "Person", "Place").ok is False
    assert validate_relation("appears_in", "Person", "Person").ok is False

    # `derived_from`: a person can be derived from a person, and each concrete class is in the domain and in the range.
    assert validate_relation("derived_from", "Person", "Person").ok is True
    for et in EntityType:
        assert validate_relation("derived_from", et.value, "Person").ok is True
        assert validate_relation("derived_from", "Person", et.value).ok is True
    assert RELATION_DOMAIN_RANGE[RelationType.DERIVED_FROM] == (None, None)
    assert RELATION_DOMAIN_RANGE[RelationType.APPEARS_IN][0] is None
    assert RELATION_DOMAIN_RANGE[RelationType.LOCATED_IN][1] == {EntityType.PLACE}
    assert RELATION_DOMAIN_RANGE[RelationType.MEMBER_OF] == ({EntityType.PERSON, EntityType.ORG}, {EntityType.ORG})

    # A creative work is a `Work`: the present relations of a work take it.
    assert validate_relation("authored_by", "CreativeWork", "Person").ok is True
    assert validate_relation("part_of", "CreativeWork", "CreativeWork").ok is True

    # The registry gives the new names as seed types, not as provisional types.
    assert classify_entity_type("place") == ("Place", False)
    assert classify_relation_type("Located_In") == ("located_in", False)


def test_tbox_v2_keeps_each_relation_that_tbox_v1_accepted() -> None:
    # The domain and the range of each tbox-v1 relation only became wider: each pair of tbox-v1 classes that was valid stays valid.
    v1_domain_range = {
        "related_to": ({"Thing"}, {"Thing"}),
        "authored_by": ({"Work", "Event"}, {"Agent"}),
        "cites": ({"Work", "Concept"}, {"Work", "Event", "Concept"}),
        "part_of": ({"Work", "Org", "Event", "Concept"}, {"Work", "Org", "Event", "Concept"}),
        "uses": ({"Agent", "Work", "Event", "Concept"}, {"Work", "Concept"}),
        "implements": ({"SoftwareArtifact", "Concept"}, {"Concept", "Publication", "Framework"}),
        "integrates_with": ({"Work"}, {"Work"}),
        "alternative_to": ({"Work", "Concept"}, {"Work", "Concept"}),
        "competes_with": ({"Agent", "Work"}, {"Agent", "Work"}),
        "improves": ({"Work", "Concept"}, {"Work", "Concept"}),
        "derived_from": ({"Work", "Concept", "Event"}, {"Work", "Concept", "Event"}),
    }
    for name, (v1_domain, v1_range) in v1_domain_range.items():
        rdef = RELATIONS[name]
        assert rdef.domain_types is not None and rdef.range_types is not None
        assert all(any(tbox.is_subclass_of(cls_name, allowed) for allowed in rdef.domain_types) for cls_name in v1_domain), name
        assert all(any(tbox.is_subclass_of(cls_name, allowed) for allowed in rdef.range_types) for cls_name in v1_range), name

    # Calibrated domain/range rules accept common real-world links while keeping part_of strict for Person.
    assert validate_relation("uses", "Tool", "Org").ok is True
    assert validate_relation("integrates_with", "Concept", "Org").ok is True
    assert validate_relation("implements", "Org", "Tool").ok is True
    assert validate_relation("authored_by", "Concept", "Person").ok is True
    assert validate_relation("competes_with", "Concept", "Tool").ok is True
    assert validate_relation("part_of", "Person", "Org").ok is False

    # A thing that tbox-v1 stored as `Tool` or `Concept` keeps its relations as a `PhysicalObject`, and a place keeps `part_of`.
    assert validate_relation("authored_by", "PhysicalObject", "Org").ok is True
    assert validate_relation("uses", "Person", "PhysicalObject").ok is True
    assert validate_relation("uses", "PhysicalObject", "Tool").ok is True
    assert validate_relation("implements", "PhysicalObject", "Concept").ok is True
    for rel in ("part_of", "integrates_with", "alternative_to", "competes_with", "improves"):
        assert validate_relation(rel, "PhysicalObject", "PhysicalObject").ok is True
    assert validate_relation("part_of", "Place", "Place").ok is True
    assert validate_relation("uses", "Place", "Tool").ok is False
    assert validate_relation("authored_by", "Place", "Person").ok is False


def test_tbox_v2_reconcile_keeps_stored_tbox_v1_rows() -> None:
    # A tbox-v1 knowledge base: places are `Concept` entities, and relations with the names of the tbox-v2 relations are provisional rows (tbox-v1 did not know the names).
    conn = _init_memory_db()
    try:
        for eid, etype, name in (("p1", "Concept", "Gangnam"), ("p2", "Concept", "Seoul"), ("p3", "Concept", "South Korea"), ("o1", "Org", "Acme"), ("h1", "Person", "Jane Roe"), ("h2", "Person", "Jane Roe of the novel")):
            dbm.upsert_entity(conn, Entity(id=eid, type=etype, name=name))
        stored = [
            Relation(id="r1", type="located_in", source_id="p1", target_id="p2", provisional=True),
            Relation(id="r2", type="located_in", source_id="p2", target_id="p3", provisional=True),
            Relation(id="r3", type="located_in", source_id="p3", target_id="p2", provisional=True),
            Relation(id="r4", type="member_of", source_id="p1", target_id="o1", provisional=True),
            Relation(id="r5", type="appears_in", source_id="h1", target_id="p3", provisional=True),
            Relation(id="r6", type="derived_from", source_id="h2", target_id="h1", provisional=True),
            Relation(id="r7", type="part_of", source_id="p2", target_id="p3"),
        ]
        for rel in stored:
            dbm.upsert_relation(conn, rel)
        before_entities = [tuple(r) for r in conn.execute("SELECT id, type, provisional FROM entities ORDER BY id").fetchall()]
        before_relations = [tuple(r) for r in conn.execute("SELECT id, type, source_id, target_id, provisional, origin FROM relations ORDER BY id").fetchall()]

        report = tbox_inference.reconcile_kb(conn, kb_id=0, dry_run=False)

        # No rule of tbox-v2 tags, extends, or changes the stored rows: the new relations have no axiom flag, and the domain and range check skips a provisional row.
        assert report.contradictions_found == 0
        assert report.symmetry_added == 0
        assert report.transitive_added == 0
        assert [tuple(r) for r in conn.execute("SELECT id, type, provisional FROM entities ORDER BY id").fetchall()] == before_entities
        assert [tuple(r) for r in conn.execute("SELECT id, type, source_id, target_id, provisional, origin FROM relations ORDER BY id").fetchall()] == before_relations
        assert conn.execute("SELECT COUNT(*) FROM propositions WHERE contradiction_group_id IS NOT NULL").fetchone()[0] == 0

        # A stored `Concept` place merges with the same place of class `Place`, and the stored `part_of` relation stays valid for the refined class.
        assert _refined_entity_type("Concept", "Place") == "Place"
        assert validate_relation("part_of", "Place", "Concept").ok is True
        assert validate_relation("part_of", "Place", "Place").ok is True
    finally:
        conn.close()


# --- 3. Export Ontology Spec & Sealed ExtractionSpecResponse ---


def test_export_ontology_spec_and_extraction_spec_response_sealed_validation() -> None:
    exported = export_ontology_spec()
    assert {"entity_types", "relation_types", "provisional_type_pattern", "catch_all_disallowed_as_dump", "prompt_block", "tbox_version", "classes", "class_hierarchy", "relation_axioms"}.issubset(exported.keys())
    assert exported["provisional_type_pattern"] == PROVISIONAL_TYPE_PATTERN
    assert exported["tbox_version"] == TBOX_VERSION
    classes_spec = exported["classes"]
    hierarchy_spec = exported["class_hierarchy"]
    rel_axioms = exported["relation_axioms"]
    assert isinstance(classes_spec, dict) and len(classes_spec) == 19
    assert isinstance(hierarchy_spec, dict) and len(hierarchy_spec) == 19
    assert isinstance(rel_axioms, dict) and len(rel_axioms) == 14
    entity_types_spec = exported["entity_types"]
    relation_types_spec = exported["relation_types"]
    prompt_block = exported["prompt_block"]
    assert isinstance(entity_types_spec, list) and isinstance(relation_types_spec, list) and isinstance(prompt_block, str)
    assert {"Place", "CreativeWork", "PhysicalObject"}.issubset({item["name"] for item in entity_types_spec})
    assert {"located_in", "member_of", "appears_in"}.issubset({item["name"] for item in relation_types_spec})
    assert "- Place:" in prompt_block and "- located_in:" in prompt_block

    assert rel_axioms["integrates_with"]["materialize_symmetry"] is True
    assert rel_axioms["related_to"]["materialize_symmetry"] is False
    assert "exclusive_temporal" in rel_axioms["authored_by"]
    assert rel_axioms["authored_by"]["exclusive_temporal"] is False

    model = ExtractionSpecResponse.model_validate(get_extraction_spec())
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
    assert len(dbm.find_entities_by_name_or_alias(conn, "mercury", kb_id=dbm.ANY_KB)) == 2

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
    restored = dbm.get_entity(conn, e_concept.id, kb_id=dbm.ANY_KB)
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
    restored_work = dbm.get_entity(conn, e_work.id, kb_id=dbm.ANY_KB)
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
    persisted_c = dbm.get_entity(conn, e_concept.id, kb_id=dbm.ANY_KB)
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
    persisted_n = dbm.get_entity(conn, e_note.id, kb_id=dbm.ANY_KB)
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
    persisted_case = dbm.get_entity(conn, e_case.id, kb_id=dbm.ANY_KB)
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


def test_tbox_v2_tool_compatibility_and_refined_type_relation_guard() -> None:
    assert are_classes_compatible("Tool", "CreativeWork") is True
    assert are_classes_compatible("CreativeWork", "Tool") is True
    assert are_classes_compatible("Tool", "PhysicalObject") is True
    assert are_classes_compatible("PhysicalObject", "Tool") is True
    assert are_classes_compatible("Tool", "Framework") is False
    assert are_classes_compatible("Model", "Tool") is False
    assert are_classes_compatible("Person", "Tool") is False

    assert _refined_entity_type("Tool", "CreativeWork") == "CreativeWork"
    assert _refined_entity_type("Tool", "PhysicalObject") == "PhysicalObject"
    assert _refined_entity_type("Tool", "Concept") is None
    assert _refined_entity_type("Tool", "Framework") is None
    assert _refined_entity_type("CreativeWork", "Tool") is None

    conn = _init_memory_db()
    vstore = VectorStore(conn, "brute")
    paper = Entity(id="ent_paper", type="Paper", name="Spec Paper", sources=["doc_1"])
    guarded_tool = Entity(id="ent_guarded", type="Tool", name="EngineTool", sources=["doc_1"])
    free_tool = Entity(id="ent_free", type="Tool", name="리버스 : 1999", aliases=["《重返未来：1999》", "Reverse: 1999"], sources=["doc_1"])
    dbm.upsert_entity(conn, paper)
    dbm.upsert_entity(conn, guarded_tool)
    dbm.upsert_entity(conn, free_tool)
    dbm.upsert_relation(conn, Relation(id="rel_impl", type="implements", source_id=guarded_tool.id, target_id=paper.id, sources=["doc_1"]))

    res_guarded = resolve_or_create(conn, vstore, name="EngineTool", etype="CreativeWork", aliases=[], observations=["Mention"], document_id="doc_2")
    assert res_guarded.created is False
    assert res_guarded.entity.id == guarded_tool.id
    assert res_guarded.entity.type == "Tool"
    assert res_guarded.decision is not None and res_guarded.decision.rollback_payload is not None
    assert res_guarded.decision.rollback_payload["prev_type"] is None

    res_free = resolve_or_create(conn, vstore, name="Reverse: 1999", etype="CreativeWork", aliases=["리버스: 1999"], observations=["Game"], document_id="doc_2", worldview="real")
    assert res_free.created is False
    assert res_free.entity.id == free_tool.id
    assert res_free.entity.type == "CreativeWork"
    assert res_free.entity.worldview == "real"
    assert res_free.decision is not None and res_free.decision.rollback_payload is not None
    assert res_free.decision.rollback_payload["prev_type"] == "Tool"
    assert rollback_resolution(conn, res_free.decision) is True
    restored = dbm.get_entity(conn, free_tool.id, kb_id=dbm.ANY_KB)
    assert restored is not None and restored.type == "Tool"


def test_migrate_legacy_duplicate_entities_dry_run_and_apply() -> None:
    from claire.ontology.base import Document
    from claire.store import permalinks

    conn = _init_memory_db()
    vstore = VectorStore(conn, "brute")
    dbm.insert_document(conn, Document(id="doc_a", url="https://example.com/a", title="A", raw_text="A"))
    dbm.insert_document(conn, Document(id="doc_b", url="https://example.com/b", title="B", raw_text="B"))

    legacy = Entity(
        id="ent_f45a6f413efa",
        type="Tool",
        name="리버스 : 1999",
        aliases=["《重返未来：1999》", "Reverse: 1999"],
        observations=["Legacy obs"],
        sources=["doc_a"],
        worldview=None,
    )
    target = Entity(
        id="ent_bdcba8554a57",
        type="CreativeWork",
        name="Reverse: 1999",
        aliases=["리버스: 1999"],
        observations=["Target obs"],
        sources=["doc_b"],
        worldview="real",
    )
    studio = Entity(id="ent_org", type="Org", name="Bluepoch", sources=["doc_a", "doc_b"])
    dbm.upsert_entity(conn, legacy)
    dbm.upsert_entity(conn, target)
    dbm.upsert_entity(conn, studio)
    vstore.put(legacy.id, [1.0, 0.0], "test")
    legacy_token = permalinks.ensure_entity(conn, legacy.id)
    target_token = permalinks.ensure_entity(conn, target.id)
    assert legacy_token is not None and target_token is not None

    dbm.upsert_relation(conn, Relation(id="rel_leg_auth", type="authored_by", source_id=legacy.id, target_id=studio.id, sources=["doc_a"]), worldview="real")
    dbm.upsert_relation(conn, Relation(id="rel_tgt_auth", type="authored_by", source_id=target.id, target_id=studio.id, sources=["doc_b"]), worldview="real")
    dbm.upsert_relation(conn, Relation(id="rel_leg_rel", type="part_of", source_id=legacy.id, target_id=target.id, sources=["doc_a"]), worldview="real")
    conn.execute(
        "INSERT INTO alias_correction_cases (kb_id, entity_id, alias, norm_alias, alias_present, case_class, other_ids, detector_version, status, created_at, updated_at) VALUES (0, ?, '리버스: 1999', '리버스: 1999', 1, 'name_collision', ?, 'v1', 'open', 1.0, 1.0)",
        (target.id, f'["{legacy.id}"]'),
    )

    # Guard cases that must NOT be merged.
    wv_leg = Entity(id="ent_wv_leg", type="Tool", name="ConflictWork", worldview="fictional", sources=["doc_a"])
    wv_tgt = Entity(id="ent_wv_tgt", type="CreativeWork", name="ConflictWork", worldview="real", sources=["doc_b"])
    excl_leg = Entity(id="ent_excl_leg", type="Tool", name="ExcludedWork", sources=["doc_a"])
    excl_tgt = Entity(id="ent_excl_tgt", type="CreativeWork", name="ExcludedWork", sources=["doc_b"])
    badrel_leg = Entity(id="ent_badrel_leg", type="Tool", name="ImplTool", sources=["doc_a"])
    badrel_tgt = Entity(id="ent_badrel_tgt", type="CreativeWork", name="ImplTool", sources=["doc_b"])
    paper = Entity(id="ent_p", type="Paper", name="Impl Paper", sources=["doc_a"])
    for e in (wv_leg, wv_tgt, excl_leg, excl_tgt, badrel_leg, badrel_tgt, paper):
        dbm.upsert_entity(conn, e)
    dbm.upsert_relation(conn, Relation(id="rel_bad_impl", type="implements", source_id=badrel_leg.id, target_id=paper.id, sources=["doc_a"]))
    conn.execute("INSERT INTO alias_exclusions (kb_id, entity_id, norm_alias, alias, created_at) VALUES (0, ?, 'excludedwork', 'ExcludedWork', 1.0)", (excl_tgt.id,))
    conn.commit()

    dry_rep = tbox_inference.reconcile_kb(conn, kb_id=0, dry_run=True, migrate_legacy=True)
    assert dry_rep.entities_merged == 1
    assert dry_rep.to_dict()["entities_merged"] == 1
    assert dbm.get_entity(conn, legacy.id, kb_id=0) is not None

    app_rep = tbox_inference.reconcile_kb(conn, kb_id=0, dry_run=False, migrate_legacy=True)
    assert app_rep.entities_merged == 1
    assert dbm.get_entity(conn, legacy.id, kb_id=0) is None
    merged = dbm.get_entity(conn, target.id, kb_id=0)
    assert merged is not None
    assert merged.type == "CreativeWork"
    assert merged.worldview == "real"
    assert "《重返未来：1999》" in merged.aliases
    assert "리버스 : 1999" in merged.aliases
    assert "Legacy obs" in merged.observations and "Target obs" in merged.observations
    assert {"doc_a", "doc_b"}.issubset(set(merged.sources))

    # Colliding authored_by proposition keeps both evidence rows and drops self-loop part_of.
    auth_props = conn.execute("SELECT id, worldview FROM propositions WHERE kb_id = 0 AND subject_entity_id = ? AND predicate = 'authored_by' AND object_entity_id = ?", (target.id, studio.id)).fetchall()
    assert len(auth_props) == 1
    ev_docs = {str(r[0]) for r in conn.execute("SELECT document_id FROM proposition_evidence WHERE proposition_id = ?", (auth_props[0][0],)).fetchall()}
    assert {"doc_a", "doc_b"} == ev_docs
    assert conn.execute("SELECT COUNT(*) FROM propositions WHERE subject_entity_id = ? AND object_entity_id = ?", (target.id, target.id)).fetchone()[0] == 0

    # Permalink aliased, vector/FTS deleted, and collision case marked stale.
    perm_row = conn.execute("SELECT alias_of, gone_at FROM permalinks WHERE token = ?", (legacy_token,)).fetchone()
    assert perm_row is not None and perm_row[0] == target_token and perm_row[1] is None
    assert conn.execute("SELECT COUNT(*) FROM embeddings WHERE owner_id = ?", (legacy.id,)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM entities_fts WHERE entity_id = ?", (legacy.id,)).fetchone()[0] == 0
    case_status = conn.execute("SELECT status FROM alias_correction_cases WHERE kb_id = 0 AND entity_id = ?", (target.id,)).fetchone()[0]
    assert case_status == "stale"

    # Guarded pairs remain separate.
    for kept_id in (wv_leg.id, excl_leg.id, badrel_leg.id):
        assert dbm.get_entity(conn, kept_id, kb_id=0) is not None
