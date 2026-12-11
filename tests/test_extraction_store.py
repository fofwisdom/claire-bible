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
from claire.extract.provider import BridgeTargetSpec, ExtractedEntity, ExtractedRelation, ExtractionContent, RelationJudgement
from claire.ingest import extraction_store as es
from claire.ontology.base import Document, Entity, Relation
from claire.store import db as dbm
from claire.store.vectors import EmbedPin, VectorStore

KB = 7
DOC = es.DocumentRef(id="doc-plan", title="Plan", content_hash="hash-plan", stored_worldview_hint=None, meta_worldview_hint=None)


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
    content = _content([*ENTITIES, ExtractedEntity(name="Bridged", type="Tool", bridge_targets=[BridgeTargetSpec(bridge_kind="same_subject_cross_layer", target_theme_number="T-1", target_entity_id="ent_x")])], RELATIONS, worldview_hint="fictional")
    before = conn.total_changes
    plan = es.plan_extraction(conn, content, kb_id=KB, worldview="real", document=DOC, references=es.EnvelopeReferences(entity_ids={3: "ent_seed_acme"}, relation_ids={0: ("ent_seed_tool", None)}))
    assert conn.total_changes == before
    assert not conn.in_transaction
    assert len(plan.entities) == len(content.entities) and len(plan.relations) == len(content.relations)


def test_relation_verdicts_follow_the_api_rules(conn: sqlite3.Connection) -> None:
    plan = es.plan_extraction(conn, _content(ENTITIES, RELATIONS), kb_id=KB, worldview="real", document=DOC)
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
    plan = es.plan_extraction(conn, _content(entities, [ExtractedRelation(source="Mercury", target="Mercury", type="authored_by")]), kb_id=KB, worldview="real", document=DOC)
    rel = plan.relations[0]
    assert (rel.source_index, rel.target_index, rel.verdict) == (1, 0, "store")


def test_entity_normalization_and_frame_text(conn: sqlite3.Connection) -> None:
    entities = [ExtractedEntity(name=" Widget ", type="tool", aliases=[" WK ", "WK", "", "Widget Kit"], observations=[" makes parts ", "makes parts", " "], proposed_type=" widget_kit "), ExtractedEntity(name="Gadget", type=" Gizmo ", proposed_type="   "), ExtractedEntity(name="AbsThing", type="Work")]
    plan = es.plan_extraction(conn, _content(entities, []), kb_id=KB, worldview="real", document=DOC)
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
    plan = es.plan_extraction(conn, _content(entities, relations), kb_id=KB, worldview="real", document=DOC, references=references)
    assert plan.entities[0].referenced_entity_id == "ent_seed_acme" and plan.entities[1].referenced_entity_id is None
    first, second, third = plan.relations
    assert (first.source_index, first.target_index, first.target_ref_id, first.verdict) == (1, None, "ent_seed_tool", "store")
    # The payload entity that names `ent_seed_acme` and the reference to `ent_seed_acme` are one entity: a self-loop.
    assert second.verdict == "drop_self_loop"
    assert (third.verdict, third.target_ref_id) == ("drop_endpoint", "ent_missing")


def test_worldview_hint_and_bridge_errors(conn: sqlite3.Connection) -> None:
    bridged = ExtractedEntity(name="Bridged", type="Tool", bridge_targets=[BridgeTargetSpec(bridge_kind="same_subject_cross_layer", target_theme_number="T-1", target_entity_id="ent_x")])
    plan = es.plan_extraction(conn, _content([bridged], [], worldview_hint="fictional"), kb_id=KB, worldview="real", document=DOC)
    assert (plan.worldview_hint_write, plan.bridge_worldview_hint) == ("fictional", "fictional")
    assert [(e.status_code, e.code) for e in plan.errors] == [(422, "bridge_target_not_subscribed")]
    assert plan.errors[0].message.startswith("entities[0].bridge_targets[0]: ")
    assert plan.entities[0].bridge_targets == ()
    # A stored hint is not changed, and the hint of `documents.meta` goes to the bridge validation first, as on the API path.
    stored = es.DocumentRef(id="doc-plan", title="Plan", content_hash="hash-plan", stored_worldview_hint="real", meta_worldview_hint="mixed")
    plan_stored = es.plan_extraction(conn, _content([bridged], [], worldview_hint="fictional"), kb_id=KB, worldview="real", document=stored)
    assert (plan_stored.worldview_hint_write, plan_stored.bridge_worldview_hint) == (None, "mixed")


def test_request_ids_are_stable(conn: sqlite3.Connection) -> None:
    content = _content(ENTITIES, RELATIONS)
    first = es.plan_extraction(conn, content, kb_id=KB, worldview="real", document=DOC)
    second = es.plan_extraction(conn, content, kb_id=KB, worldview="real", document=DOC)
    assert first == second
    assert first.watch_request == es.WatchRequest(request_id=es.watch_request_id("doc-plan", "hash-plan"), document_id="doc-plan")
    assert first.watch_request.request_id.startswith("w_") and len(first.watch_request.request_id) == 26
    assert es.watch_request_id("doc-plan", "hash-other") != first.watch_request.request_id
    # PP2 builds no merge or relation request before the writes (interpretation 9).
    assert (first.merge_requests, first.relation_requests) == ((), ())
    frame = first.entities[0].frame_text
    assert es.merge_request_id(0, frame, "ent_seed_acme") == es.merge_request_id(0, frame, "ent_seed_acme")
    assert es.merge_request_id(0, frame + "x", "ent_seed_acme") != es.merge_request_id(0, frame, "ent_seed_acme")
    assert es.relation_request_id("ent_a", "ent_b") == es.relation_request_id("ent_b", "ent_a") != es.relation_request_id("ent_a", "ent_c")


def test_no_judgements_port_has_no_answer(conn: sqlite3.Connection) -> None:
    plan = es.plan_extraction(conn, _content(ENTITIES[:1], []), kb_id=KB, worldview="real", document=DOC)
    port = es.NO_JUDGEMENTS
    assert (port.path, port.calls_provider) == ("agent", False)
    assert port.same_entity_fn(plan, plan.entities[0]) is None
    assert port.watch(plan.watch_request) is None
    assert port.resolver_shadows() is None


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

    def __init__(self, *, calls_provider: bool = False, answers_relationships: bool = True) -> None:
        self.calls_provider = calls_provider
        self.answers_relationships = answers_relationships
        self.same_entity_asks: list[int] = []
        self.relationship_asks: list[es.RelationJudgementRequest] = []
        self.watch_asks: list[es.WatchRequest] = []

    @property
    def relation_judge_workers(self) -> int:
        return 1

    def same_entity_fn(self, plan: es.StorePlan, entity: es.PlannedEntity):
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


def _provenance(settings: Settings, *, is_revision: bool = False, cancel_check=None) -> es.ExtractionProvenance:
    def _finalizer(report: es.StoreReport) -> tuple[dict, tuple[str, ...]]:
        return {"model_lineage": {"stages": ["test"]}}, es.AGENT_PROVENANCE_META_KEYS

    return es.ExtractionProvenance(path="api", extraction_id=None, inbox_id=None, is_revision=is_revision, graph_only=False, settings=settings, recorded_at=1700000000.0, meta_finalizer=_finalizer, cancel_check=cancel_check, on_progress=None, hook_db_path=None)


def _apply(conn: sqlite3.Connection, plan: es.StorePlan, port: _RecordingPort, provenance: es.ExtractionProvenance) -> es.StoreReport:
    return es.apply_extraction(conn, plan, port, provenance=provenance, commit_mode="per_entity", vstore=VectorStore(conn, "brute", kb_id=KB), embedder=_NoVectors())


def test_apply_writes_the_fixed_meta_key_set(conn: sqlite3.Connection, settings: Settings, merge_checks: list) -> None:
    _insert_doc(conn)
    plan = es.plan_extraction(conn, _content(ENTITIES, RELATIONS), kb_id=KB, worldview="real", document=DOC)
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
    empty = es.plan_extraction(conn, _content([], []), kb_id=KB, worldview="real", document=DOC)
    _apply(conn, empty, _RecordingPort(answers_relationships=False), _provenance(settings, is_revision=True))
    meta = _stored_meta(conn)
    assert (meta["resolution_log"], meta["has_decision_stream"]) == ([], False)
    assert "heatmap_matrix" not in meta


def test_apply_runs_the_document_merge_check_once_after_a_commit(conn: sqlite3.Connection, settings: Settings, merge_checks: list) -> None:
    _insert_doc(conn)
    plan = es.plan_extraction(conn, _content(ENTITIES[:2], RELATIONS[:1]), kb_id=KB, worldview="real", document=DOC)
    report = _apply(conn, plan, _RecordingPort(), _provenance(settings))
    assert merge_checks == [("post_ingest", False, DOC.id)]
    assert report.document_merge == "post_ingest"
    _apply(conn, plan, _RecordingPort(), _provenance(settings, is_revision=True))
    assert merge_checks[1:] == [("post_revision", False, DOC.id)]


def test_apply_reports_each_dropped_relation(conn: sqlite3.Connection, settings: Settings, merge_checks: list) -> None:
    _insert_doc(conn)
    plan = es.plan_extraction(conn, _content(ENTITIES, RELATIONS), kb_id=KB, worldview="real", document=DOC)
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
    plan = es.plan_extraction(conn, _content(ENTITIES[:2], RELATIONS[:1]), kb_id=KB, worldview="real", document=DOC)
    port = _RecordingPort()
    report = _apply(conn, plan, port, _provenance(settings))
    # The same-entity judge is asked once for each entity, in the order of the content (interpretation 9).
    assert port.same_entity_asks == [0, 1]
    # The relationship judge is asked once for each relational candidate, with the request of `build_relation_request` (D6).
    openai = dbm.get_entity(conn, report.resolved_entity_ids[0], kb_id=KB)
    seed = dbm.get_entity(conn, "ent_seed_tool", kb_id=KB)
    assert openai is not None and seed is not None
    assert [r.request_id for r in port.relationship_asks] == [es.relation_request_id(openai.id, "ent_seed_tool")]
    context = port.relationship_asks[0].candidate.context
    assert context is not None and context.startswith("문서: Plan\n")
    expected = es.build_relation_request(openai, seed, 0.8, context=context)
    assert port.relationship_asks[0] == expected
    assert port.watch_asks == []
    assert report.relation_judge_calls == 1
    assert report.cross_linked_relations == ["OpenAI -> SeedTool (uses)"]
    log = _stored_meta(conn)["relation_log"]
    assert [(e["a_id"], e["b_id"], e["edge_added"], e["judge"]["status"]) for e in log] == [(openai.id, "ent_seed_tool", True, "ok")]
    assert conn.execute("SELECT COUNT(*) FROM relations WHERE kb_id=? AND origin='cross_linked' AND source_id=? AND target_id='ent_seed_tool'", (KB, openai.id)).fetchone()[0] == 1


def test_apply_atomic_mode_refuses_a_provider_port(conn: sqlite3.Connection, settings: Settings, tmp_path: Path) -> None:
    plan = es.plan_extraction(conn, _content(ENTITIES[:1], []), kb_id=KB, worldview="real", document=DOC)
    vstore = VectorStore(conn, "brute", kb_id=KB)
    atomic_provenance = dataclasses.replace(_provenance(settings), hook_db_path=tmp_path / "claire.db")
    with pytest.raises(ValueError, match="AED4-rev"):
        es.apply_extraction(conn, plan, _RecordingPort(calls_provider=True), provenance=atomic_provenance, commit_mode="atomic", vstore=vstore, embedder=_NoVectors())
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
        plan = es.plan_extraction(atomic, _content(ENTITIES, RELATIONS), kb_id=KB, worldview="real", document=DOC, references=references)
        atomic.begin_atomic()
        provenance = dataclasses.replace(_provenance(settings, is_revision=True), path="agent", hook_db_path=db_file)
        report = es.apply_extraction(atomic, plan, es.NO_JUDGEMENTS, provenance=provenance, commit_mode="atomic", vstore=VectorStore(atomic, "brute", kb_id=KB), embedder=_NoVectors())
        assert not atomic.in_transaction
    finally:
        atomic.close()
    # D8 runs once, after the commit, on the hook connection.
    assert merge_checks == [("post_revision", False, DOC.id)]
    # The entity with the envelope reference merged into the stored entity, outside the Decision Stream (D5 until PP3).
    assert report.referenced_entity_ids == ["ent_seed_acme"] and report.resolved_entity_ids[3] == "ent_seed_acme"
    assert all(r.entity.id != "ent_seed_acme" for r in report.resolution_results)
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
        plan = es.plan_extraction(atomic, _content(ENTITIES[:2], RELATIONS[:1]), kb_id=KB, worldview="real", document=DOC, references=es.EnvelopeReferences(entity_ids={1: "ent_gone"}, relation_ids={}))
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
    plan = es.plan_extraction(conn, _content([ExtractedEntity(name="Acme Corp", type="Org"), ExtractedEntity(name="NewThing", type="Tool")], []), kb_id=KB, worldview="real", document=DOC)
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
