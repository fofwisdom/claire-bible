"""Tests for TBox remediation collaboration, regeneration, and extraction store guards."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from claire.collaboration import contributions
from claire.core.config import Settings
from claire.extract.provider import ExtractedEntity, ExtractedRelation, ExtractionContent, MockProvider, RelationJudgement
from claire.extract.resolver import ResolutionResult
from claire.ingest import extraction_store as es
from claire.ingest.service import IngestService
from claire.ontology import tbox
from claire.ontology.base import Document, Entity, Relation
from claire.store import accounts as accounts_store
from claire.store import db as dbm
from claire.store import inference as tbox_inference
from claire.store import kb_collab
from claire.store.graph import GraphStore
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.vectors import EmbedPin, make_vector_store


def _make_settings(tmp_path: Path) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        _env_file=None,
        CLAIRE_DATA_DIR=str(data_dir),
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN="127.0.0.1:8765",
        enable_relation_linking=True,
        max_relation_judges_per_entity=3,
        max_relation_judges_per_doc=10,
    )


def _extraction_json(summary: str, entity_name: str, rel_type: str | None = None) -> str:
    entities = [
        {"name": entity_name, "type": "Tool", "aliases": [], "observations": ["tool observation"], "worldview": "real"},
    ]
    relations: list[dict[str, Any]] = []
    if rel_type is not None:
        entities.append({"name": "AcmeOrg", "type": "Org", "aliases": [], "observations": ["org observation"], "worldview": "real"})
        relations.append({"source": entity_name, "target": "AcmeOrg", "type": rel_type, "worldview": "real"})
    return json.dumps(
        {
            "summary": summary,
            "key_claims": [],
            "entities": entities,
            "relations": relations,
        },
        ensure_ascii=False,
    )


def test_start_revisions_force_if_extraction_changed(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    km = KnowledgeBaseManager(settings)
    shared_kb = km.define_kb("Shared Real", knowledge_type="real")

    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        alice = accounts_store.create_member_account(conn, username="alice", display_name="Alice", db_path=settings.db_file)
        alice_id = alice.account_id
        personal_kb_id = alice.kb_id
        doc_id = "doc_root_rev"
        dbm.insert_document(
            conn,
            Document(
                id=doc_id,
                url="https://example.com/root-rev",
                canonical_url="https://example.com/root-rev",
                title="Root Revision Doc",
                raw_text="Body text",
                source_type="web",
                content_hash="same-content-hash",
            ),
            kb_id=personal_kb_id,
        )
        raw_v1 = _extraction_json("초록 버전 1이다.", "ToolA", "authored_by")
        dbm.log_extraction(conn, document_id=doc_id, provider="mock", model="m1", prompt_version="extract-v16", raw_response=raw_v1, kb_id=personal_kb_id)
        contrib = contributions.contribute_direct(
            conn,
            kb_id=shared_kb.id,
            source_kb_id=personal_kb_id,
            source_document_id=doc_id,
            contributor_account_id=alice_id,
            approved=True,
        )
        copy_doc_id = str(contrib["document_id"])
        public_id = int(contrib["public_id"])
        kb_collab.update_contribution(conn, public_id, state="visible")
        conn.execute("UPDATE documents SET hidden=0 WHERE id=? AND kb_id=?", (copy_doc_id, shared_kb.id))
        conn.commit()

        # Identical extraction: neither default nor force_if_extraction_changed creates a revision.
        assert contributions.start_revisions(conn, settings.data_dir, root_kb_id=personal_kb_id, root_document_id=doc_id) == []
        assert contributions.start_revisions(conn, settings.data_dir, root_kb_id=personal_kb_id, root_document_id=doc_id, force_if_extraction_changed=True) == []

        # New extraction with unchanged content_hash (as after --graph-only regeneration).
        raw_v2 = _extraction_json("초록 버전 1이다.", "ToolA", "part_of")
        dbm.log_extraction(conn, document_id=doc_id, provider="mock", model="m2", prompt_version="extract-v17", raw_response=raw_v2, kb_id=personal_kb_id)
        conn.commit()

        # Default stays strictly bound to content_hash (Section 9.5 rule 1).
        assert contributions.start_revisions(conn, settings.data_dir, root_kb_id=personal_kb_id, root_document_id=doc_id) == []
        assert kb_collab.list_revisions(conn, public_id) == []

        # force_if_extraction_changed=True detects the extraction digest change and queues one revision.
        jobs = contributions.start_revisions(conn, settings.data_dir, root_kb_id=personal_kb_id, root_document_id=doc_id, force_if_extraction_changed=True)
        assert len(jobs) == 1
        revs = kb_collab.list_revisions(conn, public_id)
        assert len(revs) == 1 and revs[0]["state"] == "merging"

        # Repeating with the exact same extraction keeps the waiting revision instead of duplicating it.
        jobs_repeat = contributions.start_revisions(conn, settings.data_dir, root_kb_id=personal_kb_id, root_document_id=doc_id, force_if_extraction_changed=True)
        assert jobs_repeat == []
        revs_after = kb_collab.list_revisions(conn, public_id)
        assert len(revs_after) == 1 and revs_after[0]["id"] == revs[0]["id"]
    finally:
        conn.close()


def _seed_doc_with_extraction(conn: Any, kb_id: int, doc_id: str, url: str, summary: str) -> None:
    dbm.insert_document(
        conn,
        Document(id=doc_id, url=url, canonical_url=url, title=doc_id, raw_text="Text", source_type="web", content_hash=f"hash-{doc_id}"),
        kb_id=kb_id,
    )
    dbm.log_extraction(
        conn,
        document_id=doc_id,
        provider="mock",
        model="m1",
        prompt_version="extract-v17",
        raw_response=_extraction_json(summary, f"Tool_{doc_id}"),
        kb_id=kb_id,
    )


def _insert_contradiction_group(conn: Any, *, kb_id: int, group_id: str, category: str, prop_id: str) -> None:
    now = time.time()
    conn.execute(
        "INSERT INTO contradiction_groups (group_id, kb_id, category, kind, severity, title, reason, witness_json, resolution_hint, proposition_count, updated_at) "
        "VALUES (?, ?, ?, 'disjoint_relation', 'high', 'Title', 'Reason', '{}', 'Hint', 1, ?)",
        (group_id, kb_id, category, now),
    )
    conn.execute(
        "INSERT INTO contradiction_group_members (group_id, proposition_id, kb_id, role, step_order) VALUES (?, ?, ?, 'member', 0)",
        (group_id, prop_id, kb_id),
    )


def test_regenerate_components_only_contradictions_and_shared_kb_id(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    km = KnowledgeBaseManager(settings)
    shared_kb = km.define_kb("Shared Target", knowledge_type="real")

    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        owner = accounts_store.create_member_account(conn, username="owner", display_name="Owner", db_path=settings.db_file)
        owner_id = owner.account_id
        personal_kb_id = owner.kb_id

        _seed_doc_with_extraction(conn, personal_kb_id, "doc_contra", "https://example.com/contra", "요약이다.")
        _seed_doc_with_extraction(conn, personal_kb_id, "doc_rel_source", "https://example.com/rel", "요약이다.")
        _seed_doc_with_extraction(conn, personal_kb_id, "doc_clean", "https://example.com/clean", "요약이다.")
        _seed_doc_with_extraction(conn, personal_kb_id, "doc_frozen", "https://example.com/frozen", "요약이다.")

        # Personal KB contradiction via proposition_evidence + contradiction_group_members.
        p1_s = Entity(id="p_s1", name="Alice", type="Person")
        p1_t = Entity(id="p_t1", name="OrgA", type="Org")
        dbm.upsert_entity(conn, p1_s, kb_id=personal_kb_id)
        dbm.upsert_entity(conn, p1_t, kb_id=personal_kb_id)
        prop1 = dbm.upsert_proposition(conn, kb_id=personal_kb_id, subject_entity_id=p1_s.id, predicate="part_of", object_entity_id=p1_t.id, origin="asserted", commit=False)
        dbm.add_proposition_evidence(conn, proposition_id=str(prop1["id"]), kb_id=personal_kb_id, document_id="doc_contra", commit=False)
        _insert_contradiction_group(conn, kb_id=personal_kb_id, group_id="cg_personal_1", category="conflict", prop_id=str(prop1["id"]))

        # Personal KB contradiction via propositions.contradiction_group_id + relations.sources (no proposition_evidence).
        p2_s = Entity(id="p_s2", name="Bob", type="Person")
        p2_t = Entity(id="p_t2", name="OrgB", type="Org")
        dbm.upsert_entity(conn, p2_s, kb_id=personal_kb_id)
        dbm.upsert_entity(conn, p2_t, kb_id=personal_kb_id)
        rel2 = Relation(type="part_of", source_id=p2_s.id, target_id=p2_t.id, sources=["doc_rel_source"])
        dbm.upsert_relation(conn, rel2, kb_id=personal_kb_id, origin="asserted", commit=False)
        prop2 = dbm.upsert_proposition(conn, kb_id=personal_kb_id, subject_entity_id=p2_s.id, predicate="part_of", object_entity_id=p2_t.id, origin="asserted", commit=False)
        conn.execute("UPDATE propositions SET contradiction_group_id='cg_legacy_rel' WHERE id=?", (str(prop2["id"]),))

        # Contribute doc_contra, doc_clean, and doc_frozen into shared_kb.
        c_contra = contributions.contribute_direct(conn, kb_id=shared_kb.id, source_kb_id=personal_kb_id, source_document_id="doc_contra", contributor_account_id=owner_id, approved=True)
        c_clean = contributions.contribute_direct(conn, kb_id=shared_kb.id, source_kb_id=personal_kb_id, source_document_id="doc_clean", contributor_account_id=owner_id, approved=True)
        c_frozen = contributions.contribute_direct(conn, kb_id=shared_kb.id, source_kb_id=personal_kb_id, source_document_id="doc_frozen", contributor_account_id=owner_id, approved=True)
        kb_collab.update_contribution(conn, int(c_contra["public_id"]), state="visible")
        kb_collab.update_contribution(conn, int(c_clean["public_id"]), state="hidden")
        kb_collab.update_contribution(conn, int(c_frozen["public_id"]), state="visible", updates_frozen=1)

        # Shared KB schema_mismatch contradiction on copies of doc_contra and doc_frozen.
        s_s = Entity(id="s_s1", name="SharedPerson", type="Person")
        s_t = Entity(id="s_t1", name="SharedOrg", type="Org")
        dbm.upsert_entity(conn, s_s, kb_id=shared_kb.id)
        dbm.upsert_entity(conn, s_t, kb_id=shared_kb.id)
        s_prop = dbm.upsert_proposition(conn, kb_id=shared_kb.id, subject_entity_id=s_s.id, predicate="part_of", object_entity_id=s_t.id, origin="asserted", commit=False)
        dbm.add_proposition_evidence(conn, proposition_id=str(s_prop["id"]), kb_id=shared_kb.id, document_id=str(c_contra["document_id"]), commit=False)
        dbm.add_proposition_evidence(conn, proposition_id=str(s_prop["id"]), kb_id=shared_kb.id, document_id=str(c_frozen["document_id"]), commit=False)
        _insert_contradiction_group(conn, kb_id=shared_kb.id, group_id="cg_shared_1", category="schema_mismatch", prop_id=str(s_prop["id"]))
        conn.commit()
    finally:
        conn.close()

    svc = IngestService(settings, MockProvider(), kb_id=personal_kb_id, account_id=owner_id)

    res_contra = svc.regenerate_components(only_contradictions=True, graph_only=True, force=False)
    assert sorted(t["document_id"] for t in res_contra["targets"]) == ["doc_contra", "doc_rel_source"]

    res_shared = svc.regenerate_components(shared_kb_id=shared_kb.id, graph_only=True, force=False)
    assert sorted(t["document_id"] for t in res_shared["targets"]) == ["doc_clean", "doc_contra"]

    res_shared_contra = svc.regenerate_components(shared_kb_id=shared_kb.id, only_contradictions=True, graph_only=True, force=False)
    assert [t["document_id"] for t in res_shared_contra["targets"]] == ["doc_contra"]

    with pytest.raises(ValueError):
        svc.regenerate_components(graph_only=True, reset_graph=True, only_contradictions=True)
    with pytest.raises(ValueError):
        svc.regenerate_components(graph_only=True, reset_graph=True, shared_kb_id=shared_kb.id)


class _DummyEmbedder:
    fail_on_target_error = False
    provider = None
    pin = EmbedPin(provider="mock", model="mock-embed")

    def embed_fn(self, entity: es.PlannedEntity):
        return None

    def target_vec(self, entity: es.PlannedEntity):
        return None


class _BidirectionalJudgements:
    path = "api"
    calls_provider = False
    answers_relationships = True
    entity_judge_workers = 1
    no_answer_status = "error"

    def __init__(self, judgement: RelationJudgement) -> None:
        self._judgement = judgement

    @property
    def relation_judge_workers(self) -> int:
        return 1

    def same_entity_fn(self, plan, entity, created_keys):
        return None

    def relationship(self, request):
        return self._judgement

    def watch(self, request):
        return None

    def resolver_shadows(self):
        return None

    def judgement_record(self):
        return None


def test_extraction_store_tbox_version_and_disjoint_handling(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _make_settings(tmp_path)
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        doc = Document(id="doc_es_1", url="https://example.com/es1", canonical_url="https://example.com/es1", title="ES1", raw_text="Text", source_type="web", content_hash="h_es1")
        dbm.insert_document(conn, doc, kb_id=0)
        conn.commit()

        content = ExtractionContent(
            summary="요약이다.",
            entities=[
                ExtractedEntity(name="ToolX", type="Tool", worldview="real", observations=["tool obs"]),
                ExtractedEntity(name="OrgX", type="Org", worldview="real", observations=["org obs"]),
            ],
            relations=[
                ExtractedRelation(source="ToolX", target="OrgX", type="authored_by", worldview="real"),
                ExtractedRelation(source="ToolX", target="OrgX", type="part_of", worldview="real"),
            ],
        )

        seen_extra_edges: list[list[tuple[str, str, str]]] = []
        real_validate = tbox_inference.validate_edge_for_commit

        def _fake_validate(*args: Any, **kwargs: Any):
            extra = list(kwargs.get("extra_edges") or [])
            seen_extra_edges.append(extra)
            rel_type = kwargs.get("rel_type")
            if rel_type == "part_of" and any(e[2] == "authored_by" for e in extra):
                raise tbox_inference.TBoxValidationError("disjoint", code="tbox_disjoint_relation", status_code=422)
            return real_validate(*args, **kwargs)

        monkeypatch.setattr(tbox_inference, "validate_edge_for_commit", _fake_validate)

        plan = es.plan_extraction(conn, content, kb_id=0, document=es.DocumentRef(id=doc.id, title=doc.title, content_hash=doc.content_hash))
        assert [r.verdict for r in plan.relations] == ["store", "drop_disjoint"]

        seen_extra_edges.clear()
        provenance = es.ExtractionProvenance(
            path="api",
            extraction_id=None,
            inbox_id=None,
            is_revision=False,
            graph_only=True,
            classify_watch=False,
            settings=settings,
            recorded_at=1700000000.0,
            meta_finalizer=lambda _report: ({}, ()),
            cancel_check=None,
            on_progress=None,
            hook_db_path=None,
        )
        vstore = make_vector_store(conn, "brute", kb_id=0)
        report = es.apply_extraction(conn, plan, es.NO_JUDGEMENTS, provenance=provenance, commit_mode="per_entity", vstore=vstore, embedder=_DummyEmbedder())

        assert report.relations_added == 1
        assert report.relations_rejected == 1
        assert report.relations_dropped == [(1, "tbox_disjoint_relation")]
        assert len(seen_extra_edges) == 2
        assert len(seen_extra_edges[1]) == 1 and seen_extra_edges[1][0][2] == "authored_by"

        assert report.meta_set["tbox_version"] == tbox.TBOX_VERSION
        stored_doc = dbm.get_document(conn, doc.id, kb_id=0)
        assert stored_doc is not None and stored_doc.meta["tbox_version"] == tbox.TBOX_VERSION
    finally:
        conn.close()


def test_bidirectional_cross_link_strict_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _make_settings(tmp_path)
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        doc = Document(id="doc_bi_1", url="https://example.com/bi1", canonical_url="https://example.com/bi1", title="BI1", raw_text="Text", source_type="web", content_hash="h_bi1")
        dbm.insert_document(conn, doc, kb_id=0)
        cand = Entity(id="ent_org_cand", name="VendorOrg", type="Org", worldview="real")
        dbm.upsert_entity(conn, cand, kb_id=0)
        conn.commit()

        real_resolve = es.resolve_or_create

        def _fake_resolve(*args: Any, **kwargs: Any) -> ResolutionResult:
            res = real_resolve(*args, **kwargs)
            return ResolutionResult(
                entity=res.entity,
                created=res.created,
                decision=res.decision,
                relational_candidates=[(cand.id, 0.72)],
            )

        monkeypatch.setattr(es, "resolve_or_create", _fake_resolve)

        calls: list[tuple[str, str, bool]] = []
        real_add_edge = GraphStore.add_edge

        def _fake_add_edge(self: GraphStore, source_id: str, target_id: str, rel_type: str, **kwargs: Any):
            calls.append((source_id, target_id, bool(kwargs.get("strict"))))
            if len(calls) == 2:
                raise tbox_inference.TBoxValidationError("reverse invalid", code="tbox_domain_violation", status_code=422)
            return real_add_edge(self, source_id, target_id, rel_type, **kwargs)

        monkeypatch.setattr(GraphStore, "add_edge", _fake_add_edge)

        content = ExtractionContent(
            summary="요약이다.",
            entities=[ExtractedEntity(name="ToolBi", type="Tool", worldview="real", observations=["tool obs"])],
            relations=[],
        )
        plan = es.plan_extraction(conn, content, kb_id=0, document=es.DocumentRef(id=doc.id, title=doc.title, content_hash=doc.content_hash))
        provenance = es.ExtractionProvenance(
            path="api",
            extraction_id=None,
            inbox_id=None,
            is_revision=False,
            graph_only=True,
            classify_watch=False,
            settings=settings,
            recorded_at=1700000000.0,
            meta_finalizer=lambda _report: ({}, ()),
            cancel_check=None,
            on_progress=None,
            hook_db_path=None,
        )
        judgements = _BidirectionalJudgements(
            RelationJudgement(has_relation=True, relation_type="authored_by", direction="bidirectional", confidence=0.9, reason="test")
        )
        vstore = make_vector_store(conn, "brute", kb_id=0)
        report = es.apply_extraction(conn, plan, judgements, provenance=provenance, commit_mode="per_entity", vstore=vstore, embedder=_DummyEmbedder())

        assert len(calls) == 2
        assert calls[0][2] is True and calls[1][2] is True
        assert report.cross_relations_added == 1
        assert report.relation_log[0]["reverse_edge_reject"] == "tbox_domain_violation"
        stored_doc = dbm.get_document(conn, doc.id, kb_id=0)
        assert stored_doc is not None and stored_doc.meta["relation_log"][0]["reverse_edge_reject"] == "tbox_domain_violation"
    finally:
        conn.close()


def test_client_extraction_maps_drop_disjoint_verdict(tmp_path: Path) -> None:
    from claire.ingest import client_extraction as ce

    settings = _make_settings(tmp_path)
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        content = ExtractionContent(
            summary="요약이다.",
            entities=[
                ExtractedEntity(name="ToolX", type="Tool", worldview="real", observations=["tool obs"]),
                ExtractedEntity(name="OrgX", type="Org", worldview="real", observations=["org obs"]),
            ],
            relations=[ExtractedRelation(source="ToolX", target="OrgX", type="part_of", worldview="real")],
        )
        plan = es.plan_extraction(conn, content, kb_id=0, document=es.DocumentRef(id="doc_ce_1", title="CE1", content_hash="h_ce1"))
        planned_disjoint = es.PlannedRelation(
            index=0,
            source_name="ToolX",
            target_name="OrgX",
            raw_type="part_of",
            rtype="part_of",
            type_provisional=False,
            proposed_type=None,
            worldview="real",
            source_index=0,
            target_index=1,
            source_ref_id=None,
            target_ref_id=None,
            verdict="drop_disjoint",
            reason="Disjoint relation conflict for 'part_of'.",
        )
        rel = ce.ClientExtractedRelation(source="ToolX", target="OrgX", type="part_of", worldview="real")
        errors: list[dict[str, str]] = []
        warnings: list[dict[str, str]] = []
        ce._relation_verdict_items(
            conn,
            plan,
            planned_disjoint,
            rel,
            kb_id=0,
            refused_entities=set(),
            refused_refs=False,
            gate_prediction=ce._GateEndpointPrediction({}, {}, {}, {}),
            gate_edges=[],
            errors=errors,
            warnings=warnings,
        )
        assert errors == [
            {
                "field": "relations[0]",
                "code": "tbox_disjoint_relation",
                "message": "Disjoint relation conflict for 'part_of'.",
            }
        ]
    finally:
        conn.close()


def test_regenerate_components_shared_kb_graph_only_propagates_revisions(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    km = KnowledgeBaseManager(settings)
    shared_kb = km.define_kb("Shared Propagate", knowledge_type="real")

    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        owner = accounts_store.create_member_account(conn, username="prop_owner", display_name="Prop Owner", db_path=settings.db_file)
        owner_id = owner.account_id
        personal_kb_id = owner.kb_id

        _seed_doc_with_extraction(conn, personal_kb_id, "doc_prop_1", "https://example.com/prop1", "초록이다.")
        contrib = contributions.contribute_direct(
            conn,
            kb_id=shared_kb.id,
            source_kb_id=personal_kb_id,
            source_document_id="doc_prop_1",
            contributor_account_id=owner_id,
            approved=True,
        )
        public_id = int(contrib["public_id"])
        kb_collab.update_contribution(conn, public_id, state="visible")
        conn.execute("UPDATE documents SET hidden=0 WHERE id=? AND kb_id=?", (str(contrib["document_id"]), shared_kb.id))
        conn.commit()
    finally:
        conn.close()

    svc = IngestService(settings, MockProvider(), kb_id=personal_kb_id, account_id=owner_id)
    res = svc.regenerate_components(shared_kb_id=shared_kb.id, graph_only=True, force=True)
    assert res["count"] == 1
    assert res["failed_count"] == 0
    assert res["targets"][0]["document_id"] == "doc_prop_1"
    assert res["targets"][0]["revision_jobs"] == 1

    conn = dbm.connect(settings.db_file)
    try:
        revs = kb_collab.list_revisions(conn, public_id)
        assert len(revs) == 1 and revs[0]["state"] == "done"
        updated_contrib = kb_collab.get_contribution(conn, public_id)
        assert updated_contrib is not None and updated_contrib["document_id"] == revs[0]["document_id"]
    finally:
        conn.close()

