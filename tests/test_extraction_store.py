"""`plan_extraction`, `apply_extraction`, and the ports of the one store function (EXTRACTION_PATH_PARITY_DESIGN.md Section 9.2, unit `PP2` steps `W3` and `W4`).

The plan is the interface between the two extraction paths and the store: it reads the extraction content and the knowledge base and makes no writes. These tests check the normalization (`D13`, `D14`, `D16`), the endpoints (`D15`), the relation verdicts (`D3`, `D4`, `D12`), the envelope references (interpretation 1), the bridge errors (`D26`), and the stable request ids.
"""

from __future__ import annotations

import dataclasses
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from claire.core.config import Settings
from claire.extract.frame import format_entity_frame
from claire.extract.prompts import classify_watch_prompt, doc_to_prompt, judge_relationship_prompt, judge_same_entity_prompt, watch_prompt_body
from claire.extract.provider import BridgeTargetSpec, ExtractedEntity, ExtractedRelation, ExtractionContent, MergeCandidate, RelationJudgement, WatchClassification
from claire.ingest import extraction_store as es
from claire.ontology.base import Document, Entity, Relation
from claire.store import db as dbm
from claire.store.vectors import EmbedPin, VectorStore

KB = 7
DOC = es.DocumentRef(id="doc-plan", title="Plan", content_hash="hash-plan")


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = dbm.connect(tmp_path / "claire.db")
    dbm.init_db(c)
    c.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, knowledge_type, effective_knowledge_type, created_at, updated_at) VALUES (?, ?, 'Personal', 1, 0, 'real', 'real', 1.0, 1.0)", (KB, KB))
    dbm.upsert_entity(c, Entity(id="ent_seed_acme", type="Org", name="Acme Corp", aliases=["ACME"], sources=["doc-seed"]), kb_id=KB)
    dbm.upsert_entity(c, Entity(id="ent_seed_tool", type="Tool", name="SeedTool", sources=["doc-seed"]), kb_id=KB)
    c.commit()
    yield c
    c.close()


def _content(entities: list[ExtractedEntity], relations: list[ExtractedRelation], **kwargs) -> ExtractionContent:
    return ExtractionContent(summary="A plan test.", entities=entities, relations=relations, **kwargs)


def _verdicts(plan: es.StorePlan) -> list[tuple[str, str, str, str]]:
    return [(r.source_name, r.rtype, r.target_name, r.verdict) for r in plan.relations]


ENTITIES = [ExtractedEntity(name="OpenAI", type="Org", observations=["Builds models"]), ExtractedEntity(name="ReasoningEngine", type="Concept", observations=["Reasons"]), ExtractedEntity(name="Alice Kim", type="Person", observations=["Engineer"]), ExtractedEntity(name="Acme Corp", type="Org", observations=["A company"]), ExtractedEntity(name="ToolA", type="Tool"), ExtractedEntity(name="ToolB", type="Tool")]

RELATIONS = [ExtractedRelation(source="OpenAI", target="ReasoningEngine", type="uses"), ExtractedRelation(source="OpenAI", target="ReasoningEngine", type="forks_from"), ExtractedRelation(source="OpenAI", target="ReasoningEngine", type="uses", proposed_type="builds_on"), ExtractedRelation(source="Alice Kim", target="Acme Corp", type="part_of"), ExtractedRelation(source="Alice Kim", target="Acme Corp", type="part_of", proposed_type="employee_of"), ExtractedRelation(source="OpenAI", target="OpenAI", type="uses"), ExtractedRelation(source="openai", target="ReasoningEngine", type="uses"), ExtractedRelation(source="Nobody", target="ReasoningEngine", type="uses"), ExtractedRelation(source="ToolA", target="ToolB", type="part_of"), ExtractedRelation(source="ToolB", target="ToolA", type="part_of"), ExtractedRelation(source=" ToolA ", target="ToolB", type="integrates_with")]


def test_plan_makes_no_writes(conn: sqlite3.Connection) -> None:
    content = _content([*ENTITIES, ExtractedEntity(name="Bridged", type="Tool", bridge_targets=[BridgeTargetSpec(bridge_kind="same_subject_cross_layer", target_theme_number="T-1", target_entity_id="ent_x")])], RELATIONS)
    before = conn.total_changes
    plan = es.plan_extraction(conn, content, kb_id=KB, document=DOC, references=es.EnvelopeReferences(entity_ids={3: "ent_seed_acme"}, relation_ids={0: ("ent_seed_tool", None)}))
    assert conn.total_changes == before
    assert not conn.in_transaction
    assert len(plan.entities) == len(content.entities) and len(plan.relations) == len(content.relations)


def test_relation_verdicts_follow_the_api_rules(conn: sqlite3.Connection) -> None:
    plan = es.plan_extraction(conn, _content(ENTITIES, RELATIONS), kb_id=KB, document=DOC)
    # Relation 1 (D4): a type that is not in the TBox is stored as provisional. Relation 2: a seed type with a proposed type is stored as provisional. Relations 3 and 4 (D3): a domain/range violation is dropped, unless the relation has a proposed type (`validate_edge_for_commit` with `provisional=True`). Relations 6 and 7 (D15): only the stripped exact name of a payload entity; no normalized name and no KB-wide name lookup. Relation 9: the second edge closes a cycle of the acyclic relation with the first edge of the same content.
    assert _verdicts(plan) == [("OpenAI", "uses", "ReasoningEngine", "store"), ("OpenAI", "forks_from", "ReasoningEngine", "store_provisional"), ("OpenAI", "uses", "ReasoningEngine", "store_provisional"), ("Alice Kim", "part_of", "Acme Corp", "drop_domain_range"), ("Alice Kim", "part_of", "Acme Corp", "store_provisional"), ("OpenAI", "uses", "OpenAI", "drop_self_loop"), ("openai", "uses", "ReasoningEngine", "drop_endpoint"), ("Nobody", "uses", "ReasoningEngine", "drop_endpoint"), ("ToolA", "part_of", "ToolB", "store"), ("ToolB", "part_of", "ToolA", "drop_cycle"), ("ToolA", "integrates_with", "ToolB", "store")]
    by_index = {r.index: r for r in plan.relations}
    assert (by_index[1].type_provisional, by_index[1].proposed_type) == (True, None)
    assert (by_index[2].type_provisional, by_index[2].proposed_type) == (False, "builds_on")
    assert by_index[3].reason is not None and "domain" in by_index[3].reason
    assert (by_index[0].source_index, by_index[0].target_index, by_index[0].source_ref_id) == (0, 1, None)
    assert all(r.reason is None for r in plan.relations if r.verdict in es.STORE_VERDICTS)
    assert plan.errors == ()


def test_endpoints_of_homonyms_follow_the_domain_and_range(conn: sqlite3.Connection) -> None:
    entities = [ExtractedEntity(name="Mercury", type="Person"), ExtractedEntity(name="Mercury", type="Tool")]
    plan = es.plan_extraction(conn, _content(entities, [ExtractedRelation(source="Mercury", target="Mercury", type="authored_by")]), kb_id=KB, document=DOC)
    rel = plan.relations[0]
    assert (rel.source_index, rel.target_index, rel.verdict) == (1, 0, "store")


def test_entity_normalization_and_frame_text(conn: sqlite3.Connection) -> None:
    entities = [ExtractedEntity(name=" Widget ", type="tool", aliases=[" WK ", "WK", "", "Widget Kit"], observations=[" makes parts ", "makes parts", " "], proposed_type=" widget_kit "), ExtractedEntity(name="Gadget", type=" Gizmo ", proposed_type="   "), ExtractedEntity(name="AbsThing", type="Work")]
    plan = es.plan_extraction(conn, _content(entities, []), kb_id=KB, document=DOC)
    widget, gadget, abstract = plan.entities
    assert (widget.name, widget.norm_name, widget.etype, widget.type_provisional, widget.proposed_type) == ("Widget", "widget", "Tool", False, "widget_kit")
    assert (widget.aliases, widget.observations) == (("WK", "Widget Kit"), ("makes parts",))
    # D14: the entity flag comes from the type only; the observations of an entity with a proposed type are provisional, as on the API path.
    assert widget.observation_provisional is True
    # D13: one frame of the normalized fields, the frame of `format_entity_frame`.
    assert widget.frame_text == format_entity_frame(Entity(name="Widget", type="Tool", aliases=["WK", "Widget Kit"], observations=["makes parts"]))
    # D11 and D16: an unknown type keeps the stripped type and is provisional; a proposed type of only spaces is None.
    assert (gadget.etype, gadget.type_provisional, gadget.type_abstract, gadget.proposed_type, gadget.observation_provisional) == ("Gizmo", True, False, None, True)
    assert (abstract.etype, abstract.type_provisional, abstract.type_abstract) == ("Work", True, True)


def test_envelope_references_select_stored_entities(conn: sqlite3.Connection) -> None:
    entities = [ExtractedEntity(name="ACME", type="Org"), ExtractedEntity(name="ToolA", type="Tool")]
    relations = [ExtractedRelation(source="ToolA", target="anything", type="uses"), ExtractedRelation(source="ACME", target="ignored", type="uses"), ExtractedRelation(source="ToolA", target="x", type="uses")]
    references = es.EnvelopeReferences(entity_ids={0: "ent_seed_acme"}, relation_ids={0: (None, "ent_seed_tool"), 1: (None, "ent_seed_acme"), 2: (None, "ent_missing")})
    plan = es.plan_extraction(conn, _content(entities, relations), kb_id=KB, document=DOC, references=references)
    assert plan.entities[0].referenced_entity_id == "ent_seed_acme" and plan.entities[1].referenced_entity_id is None
    first, second, third = plan.relations
    assert (first.source_index, first.target_index, first.target_ref_id, first.verdict) == (1, None, "ent_seed_tool", "store")
    # The payload entity that names `ent_seed_acme` and the reference to `ent_seed_acme` are one entity: a self-loop.
    assert second.verdict == "drop_self_loop"
    assert (third.verdict, third.target_ref_id) == ("drop_endpoint", "ent_missing")


def test_bridge_errors(conn: sqlite3.Connection) -> None:
    bridged = ExtractedEntity(name="Bridged", type="Tool", worldview="real", bridge_targets=[BridgeTargetSpec(bridge_kind="same_subject_cross_layer", target_theme_number="T-1", target_entity_id="ent_x")])
    plan = es.plan_extraction(conn, _content([bridged], []), kb_id=KB, document=DOC)
    assert [(e.status_code, e.code) for e in plan.errors] == [(422, "bridge_target_not_subscribed")]
    assert plan.errors[0].message.startswith("entities[0].bridge_targets[0]: ")
    assert plan.entities[0].bridge_targets == ()


def test_plan_keeps_the_worldview_of_each_unit(conn: sqlite3.Connection) -> None:
    """KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 5: the plan has the worldview of each entity and each relation of the content, and the two lists of statements. A personal knowledge base has no knowledge type (U1)."""
    entities = [ExtractedEntity(name="London", type="Place", worldview="real", observations=["The capital of England", " "], fictional_observations=["The hero lives in London", "The capital of England"]), ExtractedEntity(name="The Hero", type="Person", worldview="fictional", observations=["A character of the novel"]), ExtractedEntity(name="Old Unit", type="Tool")]
    relations = [ExtractedRelation(source="The Hero", target="London", type="located_in", worldview="fictional"), ExtractedRelation(source="Old Unit", target="London", type="located_in")]
    plan = es.plan_extraction(conn, _content(entities, relations), kb_id=KB, document=DOC)
    assert plan.knowledge_type is None
    london, hero, old = plan.entities
    assert (london.worldview, hero.worldview, old.worldview) == ("real", "fictional", None)
    # A statement in the two lists stays only in `observations` (one judgement of each statement, U6).
    assert (london.observations, london.fictional_observations, london.all_observations) == (("The capital of England",), ("The hero lives in London",), ("The capital of England", "The hero lives in London"))
    assert london.frame_text == format_entity_frame(Entity(name="London", type="Place", observations=["The capital of England", "The hero lives in London"]))
    assert [r.worldview for r in plan.relations] == ["fictional", None]


def test_judge_pair_worldview_rule() -> None:
    """Section 5: the prompt of a judgement about two units is `fictional` when one unit is `fictional`, else `real`. A unit that is not judged takes the worldview of the other unit; two units that are not judged give `real`."""
    assert es.judge_pair_worldview("real", "real") == "real"
    assert es.judge_pair_worldview("real", "fictional") == es.judge_pair_worldview("fictional", "real") == "fictional"
    assert es.judge_pair_worldview(None, "fictional") == "fictional"
    assert es.judge_pair_worldview(None, "real") == "real"
    assert es.judge_pair_worldview(None, None) == "real"


def test_request_id_functions_use_stable_keys(conn: sqlite3.Connection) -> None:
    content = _content([*ENTITIES, ExtractedEntity(name="OpenAI", type="Org", observations=["Builds models"])], RELATIONS)
    first = es.plan_extraction(conn, content, kb_id=KB, document=DOC)
    second = es.plan_extraction(conn, content, kb_id=KB, document=DOC)
    assert first == second
    # Interpretation 13: the key is the hash of the frame text and the occurrence among the entities with the same frame; the index is not a part of the key.
    frame = first.entities[0].frame_text
    assert first.entities[0].stable_key == es.entity_stable_key(frame, 0) and first.entities[-1].stable_key == es.entity_stable_key(frame, 1)
    shifted = es.plan_extraction(conn, _content(ENTITIES[1:], []), kb_id=KB, document=DOC)
    assert [e.stable_key for e in shifted.entities] == [e.stable_key for e in first.entities[1:len(ENTITIES)]]
    # A created entity has the key `p:<stable key>`; a stored entity has its id.
    created = {"ent_random_1": first.entities[0].stable_key}
    assert es.entity_ref_key("ent_random_1", created) == "p:" + first.entities[0].stable_key
    assert es.entity_ref_key("ent_seed_acme", created) == "ent_seed_acme"
    key = first.entities[0].stable_key
    assert es.merge_request_id(key, "ent_seed_acme", "prompt") == es.merge_request_id(key, "ent_seed_acme", "prompt")
    assert es.merge_request_id(key, "ent_seed_acme", "prompt").startswith("m_") and len(es.merge_request_id(key, "ent_seed_acme", "prompt")) == 34
    assert es.merge_request_id(es.entity_stable_key(frame + "x", 0), "ent_seed_acme", "prompt") != es.merge_request_id(key, "ent_seed_acme", "prompt")
    # The same keys with another prompt give another id: an answer to the old question is not applied to the new question.
    assert es.merge_request_id(key, "ent_seed_acme", "prompt 2") != es.merge_request_id(key, "ent_seed_acme", "prompt")
    assert es.merge_request_id(key, "ent_seed_acme", "prompt 2")[:26] == es.merge_request_id(key, "ent_seed_acme", "prompt")[:26]
    assert es.relation_request_id("ent_a", "p:k", "prompt") == es.relation_request_id("p:k", "ent_a", "prompt") != es.relation_request_id("ent_a", "ent_c", "prompt")
    assert es.relation_request_id("ent_a", "p:k", "prompt") != es.relation_request_id("ent_a", "p:k", "prompt 2") and len(es.relation_request_id("ent_a", "p:k", "prompt")) == 34
    assert es.watch_request_id("doc-plan", "hash-plan", "prompt").startswith("w_") and es.watch_request_id("doc-plan", "hash-other", "prompt") != es.watch_request_id("doc-plan", "hash-plan", "prompt")
    assert es.watch_request_id("doc-plan", "hash-plan", "prompt") != es.watch_request_id("doc-plan", "hash-plan", "prompt 2") and len(es.watch_request_id("doc-plan", "hash-plan", "prompt")) == 34


def test_no_judgements_port_has_no_answer(conn: sqlite3.Connection) -> None:
    plan = es.plan_extraction(conn, _content(ENTITIES[:1], []), kb_id=KB, document=DOC)
    port = es.NO_JUDGEMENTS
    assert (port.path, port.calls_provider) == ("agent", False)
    assert port.same_entity_fn(plan, plan.entities[0], {}) is None
    doc = Document(id=DOC.id, title=DOC.title, raw_text="Plan text.", source_type="text", content_hash=DOC.content_hash)
    assert port.watch(es.build_watch_request(doc)) is None
    assert port.resolver_shadows() is None and port.judgement_record() is None


def test_asserted_relation_confidence_is_the_relation_default() -> None:
    # The store sets the confidence of an asserted relation; the content has no confidence field (D1, PO1 (a)).
    assert Relation.model_fields["confidence"].default == 1.0
    assert "confidence" not in ExtractedRelation.model_fields


# --- apply_extraction, mode per_entity (Section 9.2, unit PP2 step W4) ---

STALE_META = {"relation_log": [{"old": True}], "relation_shadow": {"old": True}, "extraction_origin": "client", "client_extraction": {"old": True}, "heatmap_matrix": {"old": True}, "keep_me": "yes"}


class _RecordingPort:
    """A judgement port that records each question. It has no same-entity judge, and it answers each relationship question with a forward `uses` edge."""

    path: es.PathName = "api"
    entity_judge_workers = 1
    no_answer_status = "error"

    def __init__(self, *, calls_provider: bool = False, answers_relationships: bool = True) -> None:
        self.calls_provider = calls_provider
        self.answers_relationships = answers_relationships
        self.same_entity_asks: list[int] = []
        self.relationship_asks: list[es.RelationJudgementRequest] = []
        self.watch_asks: list[es.WatchRequest] = []

    @property
    def relation_judge_workers(self) -> int:
        return 1

    def same_entity_fn(self, plan: es.StorePlan, entity: es.PlannedEntity, created_keys):
        self.same_entity_asks.append(entity.index)
        return None

    def relationship(self, request: es.RelationJudgementRequest) -> RelationJudgement | None:
        self.relationship_asks.append(request)
        return RelationJudgement(has_relation=True, relation_type="uses", direction="forward", reason="test", confidence=0.7)

    def watch(self, request: es.WatchRequest):
        self.watch_asks.append(request)
        return None

    def resolver_shadows(self) -> es.ResolverShadows | None:
        return None

    def judgement_record(self) -> es.JudgementRecord | None:
        return None


class _NoVectors:
    """An embedder without vectors: the resolver matches by name only."""

    fail_on_target_error = False
    provider = None
    pin = EmbedPin(provider="mock", model="mock-sha256")

    def embed_fn(self, entity: es.PlannedEntity):
        return None

    def target_vec(self, entity: es.PlannedEntity):
        return None


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(_env_file=None, CLAIRE_DB_PATH=str(data_dir / "claire.db"), CLAIRE_PROVIDER="mock", CLAIRE_ENVIRONMENT="development")


@pytest.fixture
def merge_checks(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, bool, str]]:
    """Record each call of the document merge candidate check (`D8`): (hook, open transaction at the call, document id)."""
    from claire.extract import document_merge

    calls: list[tuple[str, bool, str]] = []

    def _record(name: str):
        def _hook(conn: sqlite3.Connection, *, kb_id: int, document_id: str, inbox_id: int | None = None) -> str:
            calls.append((name, conn.in_transaction, document_id))
            return name

        return _hook

    monkeypatch.setattr(document_merge, "post_ingest_candidate_check", _record("post_ingest"))
    monkeypatch.setattr(document_merge, "post_revision_candidate_check", _record("post_revision"))
    return calls


def _insert_doc(conn: sqlite3.Connection) -> None:
    dbm.insert_document(conn, Document(id=DOC.id, title=DOC.title, raw_text="Plan text.", source_type="text", content_hash=DOC.content_hash, meta=dict(STALE_META)), kb_id=KB)
    conn.commit()


def _stored_meta(conn: sqlite3.Connection) -> dict:
    row = conn.execute("SELECT meta FROM documents WHERE id=? AND kb_id=?", (DOC.id, KB)).fetchone()
    return json.loads(row[0])


def _provenance(settings: Settings, *, is_revision: bool = False, cancel_check=None, classify_watch: bool = False) -> es.ExtractionProvenance:
    def _finalizer(report: es.StoreReport) -> tuple[dict, tuple[str, ...]]:
        return {"model_lineage": {"stages": ["test"]}}, es.AGENT_PROVENANCE_META_KEYS

    return es.ExtractionProvenance(path="api", extraction_id=None, inbox_id=None, is_revision=is_revision, graph_only=False, classify_watch=classify_watch, settings=settings, recorded_at=1700000000.0, meta_finalizer=_finalizer, cancel_check=cancel_check, on_progress=None, hook_db_path=None)


def _apply(conn: sqlite3.Connection, plan: es.StorePlan, port: es.JudgementSource, provenance: es.ExtractionProvenance) -> es.StoreReport:
    return es.apply_extraction(conn, plan, port, provenance=provenance, commit_mode="per_entity", vstore=VectorStore(conn, "brute", kb_id=KB), embedder=_NoVectors())


def _trace(report: es.StoreReport, index: int) -> list[dict]:
    decision = report.resolution_results[index].decision
    assert decision is not None and decision.candidates is not None
    return decision.candidates


def test_apply_writes_the_fixed_meta_key_set(conn: sqlite3.Connection, settings: Settings, merge_checks: list) -> None:
    _insert_doc(conn)
    plan = es.plan_extraction(conn, _content(ENTITIES, RELATIONS), kb_id=KB, document=DOC)
    report = _apply(conn, plan, _RecordingPort(answers_relationships=False), _provenance(settings))
    meta = _stored_meta(conn)
    # D18: the keys of an earlier run (also of the other path) do not stay; the keys of this run are set.
    for key in ("relation_log", "relation_shadow", "extraction_origin", "client_extraction"):
        assert key not in meta
        assert key in report.meta_removed
    assert meta["keep_me"] == "yes"
    assert meta["model_lineage"] == {"stages": ["test"]}
    assert isinstance(meta["resolution_log"], list) and meta["has_decision_stream"] is bool(meta["resolution_log"])
    assert meta["heatmap_matrix"]["document_id"] == DOC.id
    assert {k: meta[k] for k in report.meta_set} == report.meta_set

    # A run with no entities writes an empty Decision Stream and removes the heatmap.
    empty = es.plan_extraction(conn, _content([], []), kb_id=KB, document=DOC)
    _apply(conn, empty, _RecordingPort(answers_relationships=False), _provenance(settings, is_revision=True))
    meta = _stored_meta(conn)
    assert (meta["resolution_log"], meta["has_decision_stream"]) == ([], False)
    assert "heatmap_matrix" not in meta


def test_apply_writes_the_worldview_of_each_unit(conn: sqlite3.Connection, settings: Settings, merge_checks: list) -> None:
    """KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Sections 5 and 6: the store writes the worldview of each entity, each evidence row (`observations` real, `fictional_observations` fictional), and each relation. A unit that is not judged (a stored extraction from before `extract-v15`) gets None, also for its `observations` (U10)."""
    _insert_doc(conn)
    entities = [ExtractedEntity(name="London", type="Place", worldview="real", observations=["The capital of England"], fictional_observations=["The hero lives in London"]), ExtractedEntity(name="Zed Dragon", type="Person", worldview="fictional", observations=["A character of the novel"]), ExtractedEntity(name="Old Tool", type="Tool", observations=["An old statement"], fictional_observations=["An old story"])]
    relations = [ExtractedRelation(source="Zed Dragon", target="London", type="located_in", worldview="fictional"), ExtractedRelation(source="Old Tool", target="London", type="related_to")]
    plan = es.plan_extraction(conn, _content(entities, relations), kb_id=KB, document=DOC)
    report = _apply(conn, plan, _RecordingPort(answers_relationships=False), _provenance(settings))
    ids = report.resolved_entity_ids
    assert {name: conn.execute("SELECT worldview FROM entities WHERE id=?", (ids[i],)).fetchone()[0] for i, name in enumerate(("London", "Zed Dragon", "Old Tool"))} == {"London": "real", "Zed Dragon": "fictional", "Old Tool": None}
    evidence = {(r["literal_text"]): (r["evidence_worldview"], r["worldview"]) for r in conn.execute("SELECT p.literal_text, p.worldview, e.worldview AS evidence_worldview FROM propositions p JOIN proposition_evidence e ON e.proposition_id = p.id WHERE p.kb_id=? AND e.document_id=? AND p.predicate='observation'", (KB, DOC.id))}
    assert evidence == {"The capital of England": ("real", "real"), "The hero lives in London": ("fictional", "fictional"), "A character of the novel": ("real", "real"), "An old statement": (None, None), "An old story": ("fictional", "fictional")}
    stored_relations = {(r["type"], r["worldview"]) for r in conn.execute("SELECT type, worldview FROM relations WHERE kb_id=? AND origin='asserted'", (KB,))}
    assert stored_relations == {("located_in", "fictional"), ("related_to", None)}


def test_apply_runs_the_document_merge_check_once_after_a_commit(conn: sqlite3.Connection, settings: Settings, merge_checks: list) -> None:
    _insert_doc(conn)
    plan = es.plan_extraction(conn, _content(ENTITIES[:2], RELATIONS[:1]), kb_id=KB, document=DOC)
    report = _apply(conn, plan, _RecordingPort(), _provenance(settings))
    assert merge_checks == [("post_ingest", False, DOC.id)]
    assert report.document_merge == "post_ingest"
    _apply(conn, plan, _RecordingPort(), _provenance(settings, is_revision=True))
    assert merge_checks[1:] == [("post_revision", False, DOC.id)]


def test_apply_reports_each_dropped_relation(conn: sqlite3.Connection, settings: Settings, merge_checks: list) -> None:
    _insert_doc(conn)
    plan = es.plan_extraction(conn, _content(ENTITIES, RELATIONS), kb_id=KB, document=DOC)
    report = _apply(conn, plan, _RecordingPort(answers_relationships=False), _provenance(settings))
    # D17: the codes of the dry run, with the index of the relation in the content.
    assert report.relations_dropped == [(3, "tbox_domain_violation"), (5, "relation_self_loop"), (6, "dangling_relation_endpoint"), (7, "dangling_relation_endpoint"), (9, "tbox_cycle_detected")]
    assert report.relations_rejected == len(report.relations_dropped)
    # D16: the context of a relation type proposal is "source->target".
    contexts = sorted(r[0] for r in conn.execute("SELECT context FROM proposals WHERE kind='relation_type' AND document_id=?", (DOC.id,)))
    assert contexts == ["Alice Kim->Acme Corp", "OpenAI->ReasoningEngine"]
    # D24: the stored relations have the time of the provenance.
    times = {tuple(r) for r in conn.execute("SELECT created_at, recorded_at FROM relations WHERE kb_id=? AND origin='asserted'", (KB,))}
    assert times == {(1700000000.0, 1700000000.0)}


def test_apply_asks_the_port_at_the_resolver_and_cross_link_points(conn: sqlite3.Connection, settings: Settings, merge_checks: list, monkeypatch: pytest.MonkeyPatch) -> None:
    _insert_doc(conn)
    original = es.resolve_or_create

    def _with_relational_candidate(*args, **kwargs):
        res = original(*args, **kwargs)
        if kwargs["name"] == "OpenAI":
            res.relational_candidates = [("ent_seed_tool", 0.8)]
        return res

    monkeypatch.setattr(es, "resolve_or_create", _with_relational_candidate)
    plan = es.plan_extraction(conn, _content(ENTITIES[:2], RELATIONS[:1]), kb_id=KB, document=DOC)
    port = _RecordingPort()
    report = _apply(conn, plan, port, _provenance(settings))
    # The same-entity judge is asked once for each entity, in the order of the content (interpretation 9).
    assert port.same_entity_asks == [0, 1]
    # The relationship judge is asked once for each relational candidate, with the request of `build_relation_request` (D6).
    openai = dbm.get_entity(conn, report.resolved_entity_ids[0], kb_id=KB)
    seed = dbm.get_entity(conn, "ent_seed_tool", kb_id=KB)
    assert openai is not None and seed is not None
    # The run created "OpenAI": its key is `p:<stable key>`, not its random id (interpretation 13).
    context = port.relationship_asks[0].candidate.context
    assert context is not None and context.startswith("문서: Plan\n")
    expected = es.build_relation_request(openai, seed, 0.8, context=context, created_keys={openai.id: plan.entities[0].stable_key}, knowledge_type=plan.knowledge_type)
    assert [r.request_id for r in port.relationship_asks] == [es.relation_request_id("p:" + plan.entities[0].stable_key, "ent_seed_tool", expected.prompt)]
    assert port.relationship_asks[0] == expected
    assert port.watch_asks == []
    assert report.relation_judge_calls == 1
    assert report.cross_linked_relations == ["OpenAI -> SeedTool (uses)"]
    log = _stored_meta(conn)["relation_log"]
    assert [(e["a_id"], e["b_id"], e["edge_added"], e["judge"]["status"]) for e in log] == [(openai.id, "ent_seed_tool", True, "ok")]
    assert conn.execute("SELECT COUNT(*) FROM relations WHERE kb_id=? AND origin='cross_linked' AND source_id=? AND target_id='ent_seed_tool'", (KB, openai.id)).fetchone()[0] == 1


def test_apply_atomic_mode_refuses_a_provider_port(conn: sqlite3.Connection, settings: Settings, tmp_path: Path) -> None:
    plan = es.plan_extraction(conn, _content(ENTITIES[:1], []), kb_id=KB, document=DOC)
    vstore = VectorStore(conn, "brute", kb_id=KB)
    atomic_provenance = dataclasses.replace(_provenance(settings), hook_db_path=tmp_path / "claire.db")
    with pytest.raises(ValueError, match="AED4-rev"):
        es.apply_extraction(conn, plan, _RecordingPort(calls_provider=True), provenance=atomic_provenance, commit_mode="atomic", vstore=vstore, embedder=_NoVectors())
    # The simulation of the agent dry run has the same refusals (AED4-rev, no cancel check, an open atomic transaction); it does not need the hook database.
    with pytest.raises(ValueError, match="AED4-rev"):
        es.apply_extraction(conn, plan, _RecordingPort(calls_provider=True), provenance=_provenance(settings), commit_mode="simulate", vstore=vstore, embedder=_NoVectors())
    with pytest.raises(ValueError, match="cancel_check"):
        es.apply_extraction(conn, plan, es.AgentJudgements({}), provenance=_provenance(settings, cancel_check=lambda: None), commit_mode="simulate", vstore=vstore, embedder=_NoVectors())
    with pytest.raises(ValueError, match="commit_atomic"):
        es.apply_extraction(conn, plan, es.AgentJudgements({}), provenance=_provenance(settings), commit_mode="simulate", vstore=vstore, embedder=_NoVectors())
    # The atomic mode needs the hook database, refuses a cancel check, and needs a connection with `commit_atomic` and an open transaction.
    with pytest.raises(ValueError, match="hook_db_path"):
        es.apply_extraction(conn, plan, _RecordingPort(), provenance=_provenance(settings), commit_mode="atomic", vstore=vstore, embedder=_NoVectors())
    with pytest.raises(ValueError, match="cancel_check"):
        es.apply_extraction(conn, plan, _RecordingPort(), provenance=dataclasses.replace(atomic_provenance, cancel_check=lambda: None), commit_mode="atomic", vstore=vstore, embedder=_NoVectors())
    with pytest.raises(ValueError, match="commit_atomic"):
        es.apply_extraction(conn, plan, _RecordingPort(), provenance=atomic_provenance, commit_mode="atomic", vstore=vstore, embedder=_NoVectors())
    # The per-entity mode runs the hooks on the same connection.
    with pytest.raises(ValueError, match="hook_db_path"):
        es.apply_extraction(conn, plan, _RecordingPort(), provenance=atomic_provenance, commit_mode="per_entity", vstore=vstore, embedder=_NoVectors())


def test_apply_atomic_mode_is_one_transaction_with_the_hooks_after_the_commit(conn: sqlite3.Connection, tmp_path: Path, settings: Settings, merge_checks: list) -> None:
    from claire.ingest.client_extraction import _open_atomic_conn

    db_file = tmp_path / "claire.db"
    _insert_doc(conn)
    atomic = _open_atomic_conn(db_file)
    try:
        references = es.EnvelopeReferences(entity_ids={3: "ent_seed_acme"}, relation_ids={})
        plan = es.plan_extraction(atomic, _content(ENTITIES, RELATIONS), kb_id=KB, document=DOC, references=references)
        atomic.begin_atomic()
        provenance = dataclasses.replace(_provenance(settings, is_revision=True), path="agent", hook_db_path=db_file)
        report = es.apply_extraction(atomic, plan, es.NO_JUDGEMENTS, provenance=provenance, commit_mode="atomic", vstore=VectorStore(atomic, "brute", kb_id=KB), embedder=_NoVectors())
        assert not atomic.in_transaction
    finally:
        atomic.close()
    # D8 runs once, after the commit, on the hook connection.
    assert merge_checks == [("post_revision", False, DOC.id)]
    # PP3: the entity with the envelope reference goes through the resolver. Its name is the name of the stored entity, thus Gate 1 merges it, and the merge is a decision of the Decision Stream.
    assert report.resolved_entity_ids[3] == "ent_seed_acme"
    reference_decision = report.resolution_results[3].decision
    assert reference_decision is not None and (reference_decision.stage, reference_decision.target_entity_id) == ("exact_match", "ent_seed_acme")
    assert report.relations_dropped == [(3, "tbox_domain_violation"), (5, "relation_self_loop"), (6, "dangling_relation_endpoint"), (7, "dangling_relation_endpoint"), (9, "tbox_cycle_detected")]
    check = dbm.connect_existing(db_file, readonly=True)
    try:
        acme = dbm.get_entity(check, "ent_seed_acme", kb_id=KB)
        assert acme is not None and DOC.id in acme.sources and "A company" in acme.observations
        assert check.execute("SELECT COUNT(*) FROM relations WHERE kb_id=? AND origin='asserted' AND id LIKE 'rel_%'", (KB,)).fetchone()[0] == report.relations_added
        meta = json.loads(check.execute("SELECT meta FROM documents WHERE id=?", (DOC.id,)).fetchone()[0])
        assert meta["model_lineage"] == {"stages": ["test"]} and meta["keep_me"] == "yes" and "relation_log" not in meta
    finally:
        check.close()


def test_apply_atomic_mode_raises_without_rollback_and_the_caller_rolls_back(conn: sqlite3.Connection, tmp_path: Path, settings: Settings, merge_checks: list) -> None:
    from claire.ingest.client_extraction import _open_atomic_conn

    db_file = tmp_path / "claire.db"
    _insert_doc(conn)
    atomic = _open_atomic_conn(db_file)
    try:
        plan = es.plan_extraction(atomic, _content(ENTITIES[:2], RELATIONS[:1]), kb_id=KB, document=DOC, references=es.EnvelopeReferences(entity_ids={1: "ent_gone"}, relation_ids={}))
        atomic.begin_atomic()
        provenance = dataclasses.replace(_provenance(settings), path="agent", hook_db_path=db_file)
        with pytest.raises(es.ExtractionStoreError) as exc:
            es.apply_extraction(atomic, plan, es.NO_JUDGEMENTS, provenance=provenance, commit_mode="atomic", vstore=VectorStore(atomic, "brute", kb_id=KB), embedder=_NoVectors())
        assert (exc.value.status_code, exc.value.code, exc.value.field) == (422, "unknown_entity_reference", "entities[1].entity_id")
        # The store did not roll back (the atomic connection refuses it in the transaction); the caller does.
        assert atomic.in_transaction
        atomic.rollback_atomic()
    finally:
        atomic.close()
    check = dbm.connect_existing(db_file, readonly=True)
    try:
        assert check.execute("SELECT COUNT(*) FROM entities WHERE kb_id=?", (KB,)).fetchone()[0] == 2
        assert check.execute("SELECT COUNT(*) FROM propositions WHERE kb_id=?", (KB,)).fetchone()[0] == 0
    finally:
        check.close()
    assert merge_checks == []


def test_apply_cancel_writes_the_partial_decisions(conn: sqlite3.Connection, settings: Settings, merge_checks: list) -> None:
    _insert_doc(conn)
    checks = iter([None, None, "cancelled"])
    plan = es.plan_extraction(conn, _content([ExtractedEntity(name="Acme Corp", type="Org"), ExtractedEntity(name="NewThing", type="Tool")], []), kb_id=KB, document=DOC)
    report = _apply(conn, plan, _RecordingPort(), _provenance(settings, cancel_check=lambda: next(checks)))
    assert report.cancelled is True
    assert [r.entity.id for r in report.resolution_results] == ["ent_seed_acme"]
    assert merge_checks == [] and report.document_merge is None
    meta = _stored_meta(conn)
    # The merge into the stored "Acme Corp" is a decision; the rollback of the caller reads it from `meta.resolution_log`.
    decisions = [d.to_dict() for r in report.resolution_results if (d := r.decision) is not None]
    assert [d["decision"] for d in decisions] == ["MERGE"]
    assert (meta["resolution_log"], meta["has_decision_stream"]) == (decisions, True)
    assert not conn.in_transaction


# --- PP3: judgement requests, the agent port, the simulation, and the watch step (Section 9.3, owner decisions PO8 and PO9) ---

# "Acme Holdings" finds the stored "Acme Corp" by FTS only (a borderline candidate with no vector score). "Widget Beta" finds "Widget Alpha", which an earlier entity of the same content created.
JUDGED = [ExtractedEntity(name="Acme Holdings", type="Org", observations=["A holding"]), ExtractedEntity(name="Widget Alpha", type="Tool", observations=["First widget"]), ExtractedEntity(name="Widget Beta", type="Tool", observations=["Second widget"])]


def _fresh_conn(path: Path) -> sqlite3.Connection:
    c = dbm.connect(path)
    dbm.init_db(c)
    c.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, knowledge_type, effective_knowledge_type, created_at, updated_at) VALUES (?, ?, 'Personal', 1, 0, 'real', 'real', 1.0, 1.0)", (KB, KB))
    dbm.upsert_entity(c, Entity(id="ent_seed_acme", type="Org", name="Acme Corp", aliases=["ACME"], sources=["doc-seed"]), kb_id=KB)
    dbm.upsert_entity(c, Entity(id="ent_seed_tool", type="Tool", name="SeedTool", sources=["doc-seed"]), kb_id=KB)
    c.commit()
    return c


def _watch_row(conn: sqlite3.Connection) -> tuple:
    return tuple(conn.execute("SELECT watch_enabled, watch_interval, watch_reason FROM documents WHERE id=? AND kb_id=?", (DOC.id, KB)).fetchone())


def _requests(report: es.StoreReport, kind: str) -> list[dict]:
    return [r for r in report.judgement_requests if r["kind"] == kind]


def _merge_id(conn: sqlite3.Connection, plan: es.StorePlan, index: int, candidate_id: str) -> str:
    """The id of the same-entity request of the planned entity ``index`` about the stored candidate as it is now (the arguments of the judge call of the resolver)."""
    entity = plan.entities[index]
    candidate = dbm.get_entity(conn, candidate_id, kb_id=KB)
    assert candidate is not None
    return es.build_merge_request(entity, candidate, name=entity.name, etype=entity.etype, observations=list(entity.all_observations), aliases=list(entity.aliases), created_keys={}, knowledge_type=plan.knowledge_type).request_id


def _watch_id(conn: sqlite3.Connection) -> str:
    """The id of the watch request of the stored document ``DOC`` (the document that the watch step of the store reads)."""
    stored = dbm.get_document(conn, DOC.id, kb_id=KB)
    assert stored is not None
    return es.build_watch_request(stored).request_id


def test_stable_request_ids_across_two_runs_that_create_the_same_entities(tmp_path: Path, settings: Settings, merge_checks: list) -> None:
    runs: list[tuple[es.StoreReport, dict[int, str]]] = []
    for name in ("one", "two"):
        c = _fresh_conn(tmp_path / f"{name}.db")
        try:
            _insert_doc(c)
            plan = es.plan_extraction(c, _content(JUDGED, []), kb_id=KB, document=DOC)
            report = _apply(c, plan, es.AgentJudgements({}), _provenance(settings, classify_watch=True))
            runs.append((report, dict(report.resolved_entity_ids)))
        finally:
            c.close()
    (first, first_ids), (second, second_ids) = runs
    # The created entities have new random ids in each run (F1 of the PP3 map), but each request id is the same.
    assert first_ids[1] != second_ids[1] and first_ids[2] != second_ids[2]
    assert [(r["kind"], r["request_id"]) for r in first.judgement_requests] == [(r["kind"], r["request_id"]) for r in second.judgement_requests]
    assert {r["kind"] for r in first.judgement_requests} == {"same_entity", "relationship", "watch"}
    # A same-entity request whose candidate an earlier entity of the content created names that entity by index, not by its random id.
    created_candidate = [r for r in _requests(first, "same_entity") if r["candidate_entity_index"] is not None]
    assert created_candidate and created_candidate[0]["candidate_entity_index"] == 1 and created_candidate[0]["candidate_entity_id"] is None
    assert all(r["status"] == "open" for r in first.judgement_requests)
    assert first.unanswered == [r["request_id"] for r in first.judgement_requests] and first.unused == []


def test_builders_give_the_api_inputs_and_the_server_prompts(conn: sqlite3.Connection) -> None:
    plan = es.plan_extraction(conn, _content([JUDGED[0].model_copy(update={"worldview": "fictional"})], []), kb_id=KB, document=DOC)
    entity = plan.entities[0]
    cand = dbm.get_entity(conn, "ent_seed_acme", kb_id=KB)
    assert cand is not None
    # The prompt is `fictional` because the new entity is `fictional`; the seed candidate is not judged (`judge_pair_worldview`).
    request = es.build_merge_request(entity, cand, name="Acme Holdings", etype="Org", observations=["A holding"], aliases=["AH"], created_keys={}, knowledge_type=plan.knowledge_type)
    assert request.worldview == "fictional"
    # The MergeCandidate of the API path before PP3 (`ProviderJudgements._judge_same_entity`, PP2).
    before = MergeCandidate(new_name="Acme Holdings", new_type="Org", new_aliases=["AH"], new_observations=["A holding"], cand_name=cand.name, cand_type=cand.type, cand_aliases=cand.aliases, cand_observations=cand.observations)
    assert request.candidate == before
    assert request.prompt == judge_same_entity_prompt(before, worldview="fictional")
    assert (request.request_id, request.entity_key, request.candidate_key) == (es.merge_request_id(entity.stable_key, "ent_seed_acme", request.prompt), entity.stable_key, "ent_seed_acme")
    seed = dbm.get_entity(conn, "ent_seed_tool", kb_id=KB)
    assert seed is not None
    # Two stored entities that are not judged, in a personal knowledge base: the prompt is `real`.
    relation = es.build_relation_request(cand, seed, 0.8, context="문서: Plan", created_keys={}, knowledge_type=plan.knowledge_type)
    assert relation.worldview == "real"
    assert relation.prompt == judge_relationship_prompt(relation.candidate, worldview="real")
    # In a shared knowledge base a unit that is not judged has the knowledge type of the knowledge base (U9).
    shared = es.build_relation_request(cand, seed, 0.8, context="문서: Plan", created_keys={}, knowledge_type="fictional")
    assert (shared.worldview, shared.prompt) == ("fictional", judge_relationship_prompt(shared.candidate, worldview="fictional"))
    assert relation.request_id == es.relation_request_id("ent_seed_acme", "ent_seed_tool", relation.prompt)
    doc = Document(id=DOC.id, title=DOC.title, raw_text="순위표 " * 2000, source_type="text", content_hash=DOC.content_hash)
    watch = es.build_watch_request(doc)
    # The body of the watch prompt is the body of the Gemini provider: the first 4000 characters of the document text, inside the untrusted frame of doc_to_prompt (security review LLM-1).
    assert watch.prompt == classify_watch_prompt(watch_prompt_body(doc))
    assert watch.prompt.endswith("\n</untrusted_source_document>") and doc_to_prompt(doc).split("CONTENT:\n", 1)[1].startswith(watch_prompt_body(doc).split("CONTENT:\n", 1)[1].removesuffix("\n</untrusted_source_document>"))
    assert (watch.request_id, watch.document_id) == (es.watch_request_id(DOC.id, DOC.content_hash, watch.prompt), DOC.id)
    # A personal knowledge base has no knowledge type (U1).
    assert plan.knowledge_type is None


def test_agent_port_refuses_an_answer_of_the_wrong_type() -> None:
    with pytest.raises(ValueError):
        es.AgentJudgements({"m_" + "0" * 24: RelationJudgement(has_relation=True, relation_type="uses")})
    with pytest.raises(ValueError):
        es.AgentJudgements({"w_" + "0" * 24: True})
    with pytest.raises(ValueError):
        es.AgentJudgements({"x_" + "0" * 24: True})
    port = es.AgentJudgements({})
    assert (port.path, port.calls_provider, port.answers_relationships, port.no_answer_status) == ("agent", False, True, "agent_unanswered")
    from claire.extract.resolver import MAX_JUDGE

    assert port.entity_judge_workers == MAX_JUDGE


def test_omitted_answer_never_merges_and_records_agent_unanswered(conn: sqlite3.Connection, settings: Settings, merge_checks: list) -> None:
    _insert_doc(conn)
    plan = es.plan_extraction(conn, _content(JUDGED[:1], []), kb_id=KB, document=DOC)
    report = _apply(conn, plan, es.AgentJudgements({}), _provenance(settings, classify_watch=True))
    # Section 9.3 item 3: no merge, no edge, no watch write.
    assert report.resolution_results[0].created is True and report.resolved_entity_ids[0] != "ent_seed_acme"
    trace = _trace(report, 0)
    assert [(c["id"], c["outcome"]) for c in trace if c["id"] == "ent_seed_acme"] == [("ent_seed_acme", "agent_unanswered")]
    meta = _stored_meta(conn)
    assert any(c["outcome"] == "agent_unanswered" for d in meta["resolution_log"] for c in (d.get("candidates") or []))
    # The candidate with no answer is a cross-link candidate, as after DIFFERENT; the cross-link request has no answer either.
    assert [(e["b_id"], e["judge"]["status"], e["edge_added"]) for e in meta["relation_log"]] == [("ent_seed_acme", "agent_unanswered", False)]
    assert conn.execute("SELECT COUNT(*) FROM relations WHERE kb_id=? AND origin='cross_linked'", (KB,)).fetchone()[0] == 0
    assert _watch_row(conn) == (None, None, None)
    merge_id = _merge_id(conn, plan, 0, "ent_seed_acme")
    assert [r["request_id"] for r in _requests(report, "same_entity")] == [merge_id]
    assert set(report.unanswered) == {r["request_id"] for r in report.judgement_requests}
    same = _requests(report, "same_entity")[0]
    assert (same["entity_index"], same["entity_name"], same["candidate_entity_id"], same["candidate_entity_index"], same["score"], same["worldview"]) == (0, "Acme Holdings", "ent_seed_acme", None, None, "real")


def test_same_answer_merges_and_unused_answers_have_no_effect(conn: sqlite3.Connection, settings: Settings, merge_checks: list) -> None:
    _insert_doc(conn)
    plan = es.plan_extraction(conn, _content(JUDGED[:1], []), kb_id=KB, document=DOC)
    merge_id = _merge_id(conn, plan, 0, "ent_seed_acme")
    unused_id = "m_" + "0" * 32
    watch_id = _watch_id(conn)
    report = _apply(conn, plan, es.AgentJudgements({merge_id: True, unused_id: False, watch_id: WatchClassification(watch=True, interval_days=7, reason="ranking")}), _provenance(settings, classify_watch=True))
    assert report.resolved_entity_ids[0] == "ent_seed_acme"
    decision = report.resolution_results[0].decision
    assert decision is not None and decision.stage == "borderline_llm_judge"
    assert [(r["request_id"], r["status"]) for r in report.judgement_requests] == [(merge_id, "answered"), (watch_id, "answered")]
    assert (report.unanswered, report.unused) == ([], [unused_id])
    acme = dbm.get_entity(conn, "ent_seed_acme", kb_id=KB)
    assert acme is not None and "Acme Holdings" in acme.aliases and DOC.id in acme.sources
    # One writer of the watch fields (D7): the interval in seconds and the reason with the prefix `llm: `.
    assert _watch_row(conn) == (1, 7 * 86400.0, "llm: ranking")
    assert report.watch_classification == WatchClassification(watch=True, interval_days=7, reason="ranking")


def test_answered_relationship_adds_the_cross_link(conn: sqlite3.Connection, settings: Settings, merge_checks: list) -> None:
    _insert_doc(conn)
    plan = es.plan_extraction(conn, _content(JUDGED[:1], []), kb_id=KB, document=DOC)
    merge_id = _merge_id(conn, plan, 0, "ent_seed_acme")
    probe = _apply(conn, plan, es.AgentJudgements({merge_id: False}), _provenance(settings))
    [relation_request] = _requests(probe, "relationship")
    relation_id = relation_request["request_id"]
    assert relation_id == es.relation_request_id("p:" + plan.entities[0].stable_key, "ent_seed_acme", relation_request["prompt"])
    # A second run of the same content asks the same requests (the created entity of the first run is now a stored candidate; the request ids of the first run do not depend on its id).
    dbm.rollback_document_graph_contributions(conn, [DOC.id], prune_orphans=True, kb_id=KB)
    report = _apply(conn, plan, es.AgentJudgements({merge_id: False, relation_id: RelationJudgement(has_relation=True, relation_type="competes_with", direction="forward", reason="test", confidence=0.6)}), _provenance(settings))
    log = _stored_meta(conn)["relation_log"]
    assert [(e["judge"]["status"], e["judge"]["reason"], e["edge_added"]) for e in log] == [("ok", "test", True)]
    assert report.cross_linked_relations == ["Acme Holdings -> Acme Corp (competes_with)"]
    assert conn.execute("SELECT confidence FROM relations WHERE kb_id=? AND origin='cross_linked' AND target_id='ent_seed_acme'", (KB,)).fetchone()[0] == 0.6
    assert report.unanswered == [] and report.unused == []


def test_reference_is_the_first_candidate_and_the_same_answer(conn: sqlite3.Connection, settings: Settings, merge_checks: list) -> None:
    _insert_doc(conn)
    content = _content([ExtractedEntity(name="Totally Other Name", type="Org", observations=["Named by id"])], [])
    references = es.EnvelopeReferences(entity_ids={0: "ent_seed_acme"}, relation_ids={})
    plan = es.plan_extraction(conn, content, kb_id=KB, document=DOC, references=references)
    report = _apply(conn, plan, es.AgentJudgements({}), _provenance(settings))
    # Interpretation 15: the reference adds the stored entity as the first borderline candidate (trace origin `reference`, the searches did not find it) and counts as SAME; the merge is a decision of the resolver.
    assert report.resolved_entity_ids[0] == "ent_seed_acme"
    decision = report.resolution_results[0].decision
    assert decision is not None and decision.stage == "borderline_llm_judge" and decision.candidates is not None
    assert (decision.candidates[0]["id"], decision.candidates[0]["origin"], decision.candidates[0]["outcome"]) == ("ent_seed_acme", "reference", "judge_same")
    assert [(r["candidate_entity_id"], r["status"]) for r in _requests(report, "same_entity")] == [("ent_seed_acme", "answered_by_entity_id")]
    assert report.unanswered == []
    assert any(d.get("target_entity_id") == "ent_seed_acme" for d in _stored_meta(conn)["resolution_log"])


def test_reference_without_an_answering_port_is_not_a_blind_merge(conn: sqlite3.Connection, settings: Settings, merge_checks: list) -> None:
    _insert_doc(conn)
    content = _content([ExtractedEntity(name="Totally Other Name", type="Org")], [])
    plan = es.plan_extraction(conn, content, kb_id=KB, document=DOC, references=es.EnvelopeReferences(entity_ids={0: "ent_seed_acme"}, relation_ids={}))
    report = _apply(conn, plan, es.NO_JUDGEMENTS, _provenance(settings))
    assert report.resolution_results[0].created is True
    assert _trace(report, 0)[0]["outcome"] == "no_judge"
    # A reference to a type that Gate 2 refuses is not merged either.
    tool_plan = es.plan_extraction(conn, _content([ExtractedEntity(name="Another Name", type="Person")], []), kb_id=KB, document=DOC, references=es.EnvelopeReferences(entity_ids={0: "ent_seed_tool"}, relation_ids={}))
    tool_report = _apply(conn, tool_plan, es.AgentJudgements({}), _provenance(settings))
    assert tool_report.resolution_results[0].created is True
    assert _trace(tool_report, 0)[0]["outcome"] == "invariant_reject"


def test_simulate_leaves_no_rows_after_the_rollback(conn: sqlite3.Connection, tmp_path: Path, settings: Settings, merge_checks: list) -> None:
    from claire.ingest.client_extraction import _open_atomic_conn

    db_file = tmp_path / "claire.db"
    _insert_doc(conn)
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]

    def _snapshot() -> tuple:
        check = dbm.connect_existing(db_file, readonly=True)
        try:
            counts = tuple((t, check.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]) for t in tables)
            doc_row = tuple(check.execute("SELECT meta, watch_enabled, watch_interval, watch_reason FROM documents WHERE id=?", (DOC.id,)).fetchone())
            return counts, doc_row
        finally:
            check.close()

    before = _snapshot()
    finalizer_calls: list[es.StoreReport] = []

    def _finalizer(report: es.StoreReport) -> tuple[dict, tuple[str, ...]]:
        finalizer_calls.append(report)
        return {}, ()

    atomic = _open_atomic_conn(db_file)
    try:
        plan = es.plan_extraction(atomic, _content([*JUDGED, ExtractedEntity(name="Proposed", type="Tool", proposed_type="widget_kit")], [ExtractedRelation(source="Widget Alpha", target="Widget Beta", type="integrates_with")]), kb_id=KB, document=DOC)
        atomic.begin_atomic()
        provenance = dataclasses.replace(_provenance(settings, classify_watch=True), path="agent", meta_finalizer=_finalizer)
        report = es.apply_extraction(atomic, plan, es.AgentJudgements({}), provenance=provenance, commit_mode="simulate", vstore=VectorStore(atomic, "brute", kb_id=KB), embedder=_NoVectors())
        # The simulation made the writes of the commit in the open transaction and did not commit.
        assert atomic.in_transaction
        assert report.entities_created >= 3 and report.relations_added >= 1 and report.proposals == 1
        atomic.rollback_atomic()
    finally:
        atomic.close()
    assert _snapshot() == before
    # No finalizer, no heatmap, no hooks, no D8.
    assert finalizer_calls == [] and report.heatmap_matrix is None and merge_checks == []
    assert [r["kind"] for r in _requests(report, "watch")] == ["watch"]
    watch = _requests(report, "watch")[0]
    stored = dbm.get_document(conn, DOC.id, kb_id=KB)
    assert stored is not None and watch["prompt"] == es.build_watch_request(stored).prompt and watch["document_id"] == DOC.id


def _bridged_plan(conn: sqlite3.Connection) -> es.StorePlan:
    """A plan whose entity "Acme Corp" (Gate 1 merges it into the stored Org "Acme Corp") has a validated bridge target of the class Person: the class check after the resolution refuses it (`D26`)."""
    from claire.collaboration.layer_lexicon import ValidatedBridgeTarget
    from claire.ontology.bridges import BridgeKind

    plan = es.plan_extraction(conn, _content([ExtractedEntity(name="Acme Corp", type="Org", observations=["A company"])], []), kb_id=KB, document=DOC)
    target = ValidatedBridgeTarget(target_theme_id=None, resolved_target_kb_id=KB + 1, resolved_target_entity_id="ent_far_person", target_norm_name="acme corp", target_entity_type="Person", bridge_kind=BridgeKind.DISCUSSES_FICTIONAL)
    return dataclasses.replace(plan, entities=(dataclasses.replace(plan.entities[0], bridge_targets=(target,)),))


def test_simulate_gives_the_bridge_class_error_of_the_commit(conn: sqlite3.Connection, tmp_path: Path, settings: Settings, merge_checks: list) -> None:
    from claire.ingest.client_extraction import _open_atomic_conn

    db_file = tmp_path / "claire.db"
    _insert_doc(conn)
    codes: dict[str, tuple[int, str, str | None]] = {}
    atomic = _open_atomic_conn(db_file)
    try:
        plan = _bridged_plan(atomic)
        for mode in ("simulate", "atomic"):
            atomic.begin_atomic()
            provenance = dataclasses.replace(_provenance(settings, classify_watch=True), path="agent", hook_db_path=db_file if mode == "atomic" else None)
            with pytest.raises(es.ExtractionStoreError) as exc:
                es.apply_extraction(atomic, plan, es.AgentJudgements({}), provenance=provenance, commit_mode=mode, vstore=VectorStore(atomic, "brute", kb_id=KB), embedder=_NoVectors())
            codes[mode] = (exc.value.status_code, exc.value.code, exc.value.field)
            atomic.rollback_atomic()
    finally:
        atomic.close()
    # A clean dry run cannot fail at the commit with this error: the dry run gives it first.
    assert codes["simulate"] == codes["atomic"] == (422, "bridge_homonym_disjoint_blocked", "entities[0].bridge_targets")
    assert merge_checks == []


def test_a_bridge_class_error_leaves_the_watch_fields_unchanged(conn: sqlite3.Connection, settings: Settings, merge_checks: list) -> None:
    _insert_doc(conn)
    plan = _bridged_plan(conn)
    watch_id = _watch_id(conn)
    with pytest.raises(es.ExtractionStoreError) as exc:
        _apply(conn, plan, es.AgentJudgements({watch_id: WatchClassification(watch=True, interval_days=1, reason="ranking")}), _provenance(settings, classify_watch=True))
    assert exc.value.code == "bridge_homonym_disjoint_blocked"
    # The check runs before the watch step: the port gets no watch question, and the watch fields do not change.
    assert _watch_row(conn) == (None, None, None)
    port = _RecordingPort()
    with pytest.raises(es.ExtractionStoreError):
        _apply(conn, plan, port, _provenance(settings, classify_watch=True))
    assert port.watch_asks == [] and _watch_row(conn) == (None, None, None)
    assert merge_checks == []


def test_write_watch_is_the_one_writer(conn: sqlite3.Connection) -> None:
    _insert_doc(conn)
    es.write_watch(conn, DOC.id, WatchClassification(watch=True, interval_days=1, reason="x" * 300), kb_id=KB)
    enabled, interval, reason = _watch_row(conn)
    assert (enabled, interval, reason) == (1, 86400.0, ("llm: " + "x" * 300)[:200])
    # An empty interval keeps the stored interval (`set_document_watch`), as on the API path before PP3.
    es.write_watch(conn, DOC.id, WatchClassification(watch=False, interval_days=None, reason="static"), kb_id=KB)
    assert _watch_row(conn) == (0, 86400.0, "llm: static")
    assert es.WATCH_EXCLUDED_SOURCE_PREFIXES == ("expand:", "recover", "replay", "refresh", "research")


def test_watch_step_runs_only_with_classify_watch(conn: sqlite3.Connection, settings: Settings, merge_checks: list) -> None:
    _insert_doc(conn)
    plan = es.plan_extraction(conn, _content([], []), kb_id=KB, document=DOC)
    watch_id = _watch_id(conn)
    answer = {watch_id: WatchClassification(watch=True, interval_days=1, reason="ranking")}
    off = _apply(conn, plan, es.AgentJudgements(answer), _provenance(settings, classify_watch=False))
    assert off.judgement_requests == [] and off.unused == [watch_id] and _watch_row(conn) == (None, None, None)
    on = _apply(conn, plan, es.AgentJudgements(answer), _provenance(settings, classify_watch=True))
    assert [r["request_id"] for r in on.judgement_requests] == [watch_id] and _watch_row(conn) == (1, 86400.0, "llm: ranking")
