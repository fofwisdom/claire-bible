"""Deterministic unit & integration tests for M3.3: TBox inference, GraphStore, ingest, Provenance, and tbox-reconcile CLI."""

from __future__ import annotations

import ast
import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from claire.core import ids
from claire.core.config import Settings, get_settings
from claire.extract.decision import Provenance, ResolutionDecision, attach_resolution_meta, rollback_resolution
from claire.extract.provider import ExtractedEntity, ExtractedRelation, ExtractionResult, MergeCandidate, MockProvider, RelationCandidate, RelationJudgement
from claire.ingest import client_extraction as ce
from claire.ingest.pipeline import ingest
from claire.ontology.base import Document, Entity, Relation
from claire.ontology.tbox import CLASSES, RELATIONS, RelationDef, TBoxRegistry
from claire.store import accounts as accounts_store
from claire.store import db as dbm
from claire.store import inference as tbox_inference
from claire.store.graph import GraphStore
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.temporal import TemporalValidationError
from claire.store.vectors import VectorStore


def _setup_world(tmp_path: Path) -> SimpleNamespace:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    settings = Settings(
        _env_file=None,
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN="http://127.0.0.1:8765",
    )
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        acc = accounts_store.AccountStore(conn)
        acc.complete_setup(1, username="admin_m33", display_name="Admin")
        acc.set_setting("mode", "network", updated_by=1)
        alice = acc.create_member(username="alice_m33", display_name="Alice")
        conn.commit()
    finally:
        conn.close()
    km = KnowledgeBaseManager(settings)
    admin_kb = km.personal_kb_for(1)
    alice_kb = km.define_kb("Alice Personal KB", account_id=alice.id, is_personal=True)
    shared_real = km.define_kb("Shared Real KB", account_id=1, is_personal=False, knowledge_type="real")
    shared_real_2 = km.define_kb("Shared Real KB 2", account_id=1, is_personal=False, knowledge_type="real")
    return SimpleNamespace(settings=settings, admin_kb=admin_kb, alice=alice, alice_kb=alice_kb, shared_real=shared_real, shared_real_2=shared_real_2)


def _mem_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    dbm.init_db(conn)
    conn.execute("INSERT OR IGNORE INTO knowledge_bases (id, seq, label, is_personal, is_public, knowledge_type, effective_knowledge_type, created_at, updated_at) VALUES (1, 1, 'KB1', 0, 1, 'real', 'real', 1.0, 1.0)")
    conn.execute("INSERT OR IGNORE INTO knowledge_bases (id, seq, label, is_personal, is_public, knowledge_type, effective_knowledge_type, created_at, updated_at) VALUES (2, 2, 'KB2', 0, 1, 'real', 'real', 1.0, 1.0)")
    conn.commit()
    return conn


def _valid_ce_payload(*, entities: list[dict], relations: list[dict], summary: str = "OpenAI가 새로운 추론 아키텍처와 구조화 출력 파이프라인을 공개했다.", detail: str = "= 분석\n\n== 핵심 내용\n\nOpenAI는 구조화 출력과 그래프 파이프라인을 공개했다.\n") -> dict:
    return {
        "schema_version": ce.CLIENT_EXTRACTION_SCHEMA_VERSION,
        "summary": summary,
        "detail": detail,
        "key_claims": ["OpenAI published a structured pipeline."],
        "entities": entities,
        "relations": relations,
        "model": "gemini-3.8-flash",
    }


def test_invariant_t2_zero_llm_and_no_circular_import() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    ont_inf_path = repo_root / "src" / "claire" / "ontology" / "inference.py"
    store_inf_path = repo_root / "src" / "claire" / "store" / "inference.py"
    forbidden_llm = ("extract.provider", "google", "genai", "openai", "anthropic", "httpx", "urllib.request")
    for path in (ont_inf_path, store_inf_path):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported_modules: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported_modules.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    imported_modules.append(node.module)
                if path == ont_inf_path and node.level > 0:
                    raise AssertionError(f"Unexpected relative import (level={node.level}, module={node.module!r}) in pure ontology/inference.py")
        for mod in imported_modules:
            assert not any(tok in mod.lower() for tok in forbidden_llm), f"Unexpected LLM/network import {mod!r} in {path.name}"
            if path == ont_inf_path:
                assert "sqlite3" not in mod.lower() and not mod.startswith("claire"), f"Unexpected non-pure import {mod!r} in ontology/inference.py"

    import_orders = (
        "import claire.store.db; import claire.ontology; import claire.store.inference",
        "import claire.ontology; import claire.store.db; import claire.store.inference",
        "import claire.store.inference; import claire.ontology; import claire.store.db",
    )
    for stmt in import_orders:
        proc = subprocess.run([sys.executable, "-c", stmt], capture_output=True, text=True, check=False)
        assert proc.returncode == 0, proc.stderr


def test_rule_symmetry_transitive_bounds_temporal_and_idempotency() -> None:
    conn = _mem_conn()
    try:
        d1 = Document(id="doc-s1", url="https://example.com/s1", title="S1", raw_text="Sym and trans test")
        dbm.insert_document(conn, d1, kb_id=1)
        for eid, etype, name in (("a", "Tool", "ToolA"), ("b", "Tool", "ToolB"), ("c", "Tool", "ToolC"), ("d", "Tool", "ToolD"), ("e", "Tool", "ToolE"), ("x", "Concept", "ConceptX")):
            dbm.upsert_entity(conn, Entity(id=eid, type=etype, name=name, sources=[d1.id]), kb_id=1)

        # Symmetry: integrates_with materializes reverse with source propagation and temporal bounds; related_to does NOT materialize.
        dbm.upsert_relation(conn, Relation(id="r-sym", type="integrates_with", source_id="a", target_id="b", sources=[d1.id], confidence=0.9), kb_id=1, valid_from="2024-01-01", valid_to="2025-01-01")
        dbm.upsert_relation(conn, Relation(id="r-rel", type="related_to", source_id="a", target_id="x", sources=[d1.id], confidence=0.8), kb_id=1)

        # 4-hop part_of chain: a->b->c->d->e. Non-overlapping c->d interval breaks c->d->e and a->c->d at 3-hop unless overlapping.
        dbm.upsert_relation(conn, Relation(id="r-p1", type="part_of", source_id="a", target_id="b", sources=[d1.id], confidence=0.8), kb_id=1, valid_from="2024-01-01", valid_to="2025-01-01")
        dbm.upsert_relation(conn, Relation(id="r-p2", type="part_of", source_id="b", target_id="c", sources=[d1.id], confidence=0.9), kb_id=1, valid_from="2024-06-01", valid_to="2025-06-01")
        dbm.upsert_relation(conn, Relation(id="r-p3", type="part_of", source_id="c", target_id="d", sources=[d1.id], confidence=0.9), kb_id=1, valid_from="2024-07-01", valid_to="2025-07-01")
        dbm.upsert_relation(conn, Relation(id="r-p4", type="part_of", source_id="d", target_id="e", sources=[d1.id], confidence=0.9), kb_id=1, valid_from="2026-01-01", valid_to="2027-01-01")

        # Dry-run writes nothing.
        dry_rep = tbox_inference.reconcile_kb(conn, kb_id=1, dry_run=True, max_hops=2)
        assert dry_rep.symmetry_added == 1
        assert dry_rep.transitive_added == 2  # a->c and b->d (c->e does not overlap)
        assert conn.execute("SELECT COUNT(*) FROM propositions WHERE kb_id=1 AND origin='rule_inferred'").fetchone()[0] == 0

        # Apply with max_hops=2.
        rep1 = tbox_inference.reconcile_kb(conn, kb_id=1, dry_run=False, max_hops=2)
        assert rep1.symmetry_added == 1
        assert rep1.transitive_added == 2

        sym_row = conn.execute("SELECT origin, rule_id, valid_from, valid_to, confidence FROM propositions WHERE kb_id=1 AND subject_entity_id='b' AND predicate='integrates_with' AND object_entity_id='a'").fetchone()
        assert sym_row is not None
        assert (sym_row["origin"], sym_row["rule_id"], sym_row["valid_from"], sym_row["valid_to"]) == ("rule_inferred", "RULE_SYMMETRY", "2024-01-01T00:00:00Z", "2025-01-01T00:00:00Z")
        sym_rel = conn.execute("SELECT sources FROM relations WHERE kb_id=1 AND type='integrates_with' AND source_id='b' AND target_id='a'").fetchone()
        assert sym_rel is not None and json.loads(sym_rel["sources"]) == [d1.id]

        assert conn.execute("SELECT COUNT(*) FROM propositions WHERE kb_id=1 AND subject_entity_id='x' AND predicate='related_to'").fetchone()[0] == 0

        ac_row = conn.execute("SELECT origin, rule_id, confidence, valid_from, valid_to FROM propositions WHERE kb_id=1 AND subject_entity_id='a' AND predicate='part_of' AND object_entity_id='c'").fetchone()
        assert ac_row is not None
        assert (ac_row["origin"], ac_row["rule_id"], ac_row["valid_from"], ac_row["valid_to"]) == ("rule_inferred", "RULE_TRANSITIVE_2HOP", "2024-06-01T00:00:00Z", "2025-01-01T00:00:00Z")
        assert ac_row["confidence"] == pytest.approx(0.68, abs=1e-4)
        assert conn.execute("SELECT COUNT(*) FROM propositions WHERE kb_id=1 AND subject_entity_id='c' AND object_entity_id='e'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM propositions WHERE kb_id=1 AND subject_entity_id='a' AND object_entity_id='d'").fetchone()[0] == 0

        # Repeat run is 100% idempotent.
        rep2 = tbox_inference.reconcile_kb(conn, kb_id=1, dry_run=False, max_hops=2)
        assert rep2.symmetry_added == 0 and rep2.transitive_added == 0

        # max_hops=3 derives a->d with 0.85**2 decay over overlapping interval [2024-07-01, 2025-01-01).
        rep3 = tbox_inference.reconcile_kb(conn, kb_id=1, dry_run=False, max_hops=3)
        assert rep3.transitive_added == 1
        ad_row = conn.execute("SELECT rule_id, confidence, valid_from, valid_to FROM propositions WHERE kb_id=1 AND subject_entity_id='a' AND predicate='part_of' AND object_entity_id='d'").fetchone()
        assert ad_row is not None
        assert (ad_row["rule_id"], ad_row["valid_from"], ad_row["valid_to"]) == ("RULE_TRANSITIVE_3HOP", "2024-07-01T00:00:00Z", "2025-01-01T00:00:00Z")
        assert ad_row["confidence"] == pytest.approx(round(0.8 * (0.85 ** 2), 4), abs=1e-4)

        with pytest.raises(ValueError, match="max_hops"):
            tbox_inference.reconcile_kb(conn, kb_id=1, max_hops=4)
    finally:
        conn.close()


def test_rule_contradiction_all_classes_backfill_clearing_and_kb_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _mem_conn()
    try:
        d1 = Document(id="doc-c1", url="https://example.com/c1", title="C1", raw_text="Contra")
        dbm.insert_document(conn, d1, kb_id=1)
        for eid, etype, name in (
            ("m", "Tool", "ToolM"),
            ("n", "Tool", "ToolN"),
            ("u1", "Tool", "U1"),
            ("u2", "Framework", "U2"),
            ("u3", "Concept", "U3"),
            ("p_bad", "Person", "PersonBad"),
            ("t_bad", "Tool", "ToolBad"),
            ("org_x", "Org", "OrgX"),
            ("emp", "Person", "Emp"),
            ("org_y", "Org", "OrgY"),
        ):
            dbm.upsert_entity(conn, Entity(id=eid, type=etype, name=name, sources=[d1.id]), kb_id=1)

        # 1. Legacy relations-only rows: disjoint_relations (part_of vs competes_with) + domain/range mismatch (Person authored_by Tool).
        conn.execute("INSERT INTO relations (id, kb_id, type, source_id, target_id, confidence, props, sources, provisional, created_at) VALUES ('r-leg-1', 1, 'part_of', 'm', 'n', 0.9, '{}', ?, 0, 1.0)", (json.dumps([d1.id]),))
        conn.execute("INSERT INTO relations (id, kb_id, type, source_id, target_id, confidence, props, sources, provisional, created_at) VALUES ('r-leg-2', 1, 'competes_with', 'm', 'n', 0.9, '{}', ?, 0, 1.0)", (json.dumps([d1.id]),))
        conn.execute("INSERT INTO relations (id, kb_id, type, source_id, target_id, confidence, props, sources, provisional, created_at) VALUES ('r-leg-dom', 1, 'authored_by', 'p_bad', 't_bad', 0.9, '{}', ?, 0, 1.0)", (json.dumps([d1.id]),))

        # 2. Multi-hop cycle in propositions on acyclic relation part_of: u1 -> u2 -> u3 -> u1.
        p_c1 = dbm.upsert_proposition(conn, kb_id=1, subject_entity_id="u1", predicate="part_of", object_entity_id="u2", origin="asserted")
        p_c2 = dbm.upsert_proposition(conn, kb_id=1, subject_entity_id="u2", predicate="part_of", object_entity_id="u3", origin="asserted")
        p_c3 = dbm.upsert_proposition(conn, kb_id=1, subject_entity_id="u3", predicate="part_of", object_entity_id="u1", origin="asserted")

        # 3. Exclusive temporal relation test via custom TBox registry.
        custom_rels = dict(RELATIONS)
        custom_rels["affiliated_with"] = RelationDef(name="affiliated_with", parent="related_to", domain_types=frozenset({"Person"}), range_types=frozenset({"Org"}), exclusive_temporal=True)
        custom_tbox = TBoxRegistry(CLASSES, custom_rels)
        monkeypatch.setattr(tbox_inference, "get_tbox", lambda: custom_tbox)

        p_ex1 = dbm.upsert_proposition(conn, kb_id=1, subject_entity_id="emp", predicate="affiliated_with", object_entity_id="org_x", valid_from="2023-01-01", valid_to="2024-06-01")
        p_ex2 = dbm.upsert_proposition(conn, kb_id=1, subject_entity_id="emp", predicate="affiliated_with", object_entity_id="org_y", valid_from="2024-01-01", valid_to="2025-01-01")
        # Non-overlapping control on KB 2 (also tests Invariant T4 isolation).
        dbm.upsert_entity(conn, Entity(id="kb2_emp", type="Person", name="Emp", sources=[]), kb_id=2)
        dbm.upsert_entity(conn, Entity(id="kb2_ox", type="Org", name="OrgX", sources=[]), kb_id=2)
        dbm.upsert_entity(conn, Entity(id="kb2_oy", type="Org", name="OrgY", sources=[]), kb_id=2)
        p_ctrl1 = dbm.upsert_proposition(conn, kb_id=2, subject_entity_id="kb2_emp", predicate="affiliated_with", object_entity_id="kb2_ox", valid_from="2022-01-01", valid_to="2023-01-01")
        p_ctrl2 = dbm.upsert_proposition(conn, kb_id=2, subject_entity_id="kb2_emp", predicate="affiliated_with", object_entity_id="kb2_oy", valid_from="2023-01-01", valid_to="2024-01-01")

        # Dry-run detects contradictions without persisting.
        dry_rep = tbox_inference.reconcile_kb(conn, kb_id=1, dry_run=True)
        assert dry_rep.backfilled_propositions == 3
        assert dry_rep.contradictions_found >= 4

        summary = tbox_inference.reconcile_all_kbs(conn, dry_run=False)
        assert summary.kbs_scanned == 3  # KB 0, 1, 2
        kb1_props = {p["id"]: p for p in dbm.list_kb_propositions(conn, 1)}
        # Disjoint relations group
        prop_part = [p for p in kb1_props.values() if p["subject_entity_id"] == "m" and p["predicate"] == "part_of"][0]
        prop_comp = [p for p in kb1_props.values() if p["subject_entity_id"] == "m" and p["predicate"] == "competes_with"][0]
        assert prop_part["contradiction_group_id"] is not None
        assert prop_part["contradiction_group_id"] == prop_comp["contradiction_group_id"]
        # Cycle group
        cg_c1 = kb1_props[p_c1["id"]]["contradiction_group_id"]
        assert cg_c1 is not None
        assert kb1_props[p_c2["id"]]["contradiction_group_id"] == cg_c1
        assert kb1_props[p_c3["id"]]["contradiction_group_id"] == cg_c1
        # Domain mismatch group
        prop_dom = [p for p in kb1_props.values() if p["subject_entity_id"] == "p_bad" and p["predicate"] == "authored_by"][0]
        assert prop_dom["contradiction_group_id"] is not None
        # Exclusive temporal overlap group
        assert kb1_props[p_ex1["id"]]["contradiction_group_id"] is not None
        assert kb1_props[p_ex1["id"]]["contradiction_group_id"] == kb1_props[p_ex2["id"]]["contradiction_group_id"]
        # Non-overlapping KB 2 control stays clear
        kb2_props = {p["id"]: p for p in dbm.list_kb_propositions(conn, 2)}
        assert kb2_props[p_ctrl1["id"]]["contradiction_group_id"] is None
        assert kb2_props[p_ctrl2["id"]]["contradiction_group_id"] is None

        # Supersede one side of exclusive_temporal -> stale contradiction_group_id cleared on remaining prop.
        assert dbm.supersede_proposition(conn, p_ex2["id"], kb_id=1)
        rep_clear = tbox_inference.reconcile_kb(conn, kb_id=1, dry_run=False)
        assert rep_clear.conflicts_cleared == 1
        refreshed_ex1 = [p for p in dbm.list_kb_propositions(conn, 1) if p["id"] == p_ex1["id"]][0]
        assert refreshed_ex1["contradiction_group_id"] is None
    finally:
        conn.close()


def test_graph_store_add_edge_strict_symmetry_and_upserts() -> None:
    conn = _mem_conn()
    try:
        d1 = Document(id="doc-g1", url="https://example.com/g1", title="G1", raw_text="Graph test")
        d2 = Document(id="doc-g2", url="https://example.com/g2", title="G2", raw_text="Graph test 2")
        dbm.insert_document(conn, d1, kb_id=1)
        dbm.insert_document(conn, d2, kb_id=1)
        g = GraphStore(conn, kb_id=1)

        t1 = Entity(id="t1", type="Tool", name="T1", sources=[d1.id])
        t2 = Entity(id="t2", type="Tool", name="T2", sources=[d1.id])
        t3 = Entity(id="t3", type="Tool", name="T3", sources=[d1.id])
        p1 = Entity(id="p1", type="Person", name="P1", sources=[d1.id])
        for ent in (t1, t2, t3, p1):
            dbm.upsert_entity(conn, ent, kb_id=1)

        # strict=False returns None on missing entity, self-loop, domain violation, and cycle.
        assert g.add_edge("t1", "missing", "uses") is None
        assert g.add_edge("t1", "t1", "uses") is None
        assert g.add_edge("p1", "t1", "authored_by") is None

        # strict=True raises typed errors.
        with pytest.raises(ValueError):
            g.add_edge("t1", "missing", "uses", strict=True)
        with pytest.raises(tbox_inference.TBoxSelfLoopError):
            g.add_edge("t1", "t1", "integrates_with", strict=True)
        with pytest.raises(tbox_inference.TBoxCycleDetectedError):
            g.add_edge("t1", "t1", "part_of", strict=True)
        with pytest.raises(tbox_inference.TBoxDomainViolationError):
            g.add_edge("p1", "t1", "authored_by", strict=True)

        # Symmetry + proposition/evidence mirroring on new and existing edges.
        r1 = g.add_edge("t1", "t2", "integrates_with", confidence=0.8, sources=[d1.id], valid_from="2024-01-01", literal_text="T1 integrates T2", evidence=[{"document_id": d1.id, "quote": "Graph test", "span_start": 0, "span_end": 10}])
        assert r1 is not None
        r1_upd = g.add_edge("t1", "t2", "integrates_with", confidence=0.95, sources=[d2.id], valid_from="2024-01-01", literal_text="T1 integrates T2")
        assert r1_upd is not None and r1_upd.confidence == 0.95 and set(r1_upd.sources) == {d1.id, d2.id}
        sym = g.get_edge("t2", "t1", "integrates_with")
        assert sym is not None and set(sym.sources) == {d1.id, d2.id}

        # Acyclic multi-hop cycle blocked via add_edge.
        assert g.add_edge("t1", "t2", "part_of", sources=[d1.id]) is not None
        assert g.add_edge("t2", "t3", "part_of", sources=[d1.id]) is not None
        assert g.add_edge("t3", "t1", "part_of", sources=[d1.id]) is None
        with pytest.raises(tbox_inference.TBoxCycleDetectedError):
            g.add_edge("t3", "t1", "part_of", sources=[d1.id], strict=True)

        # Invalid temporal interval propagates TemporalValidationError.
        with pytest.raises(TemporalValidationError):
            g.add_edge("t1", "t3", "uses", valid_from="2025-01-01", valid_to="2024-01-01")
    finally:
        conn.close()


def test_client_extraction_tbox_homonyms_observations_temporal_and_atomic_cycle(tmp_path: Path) -> None:
    world = _setup_world(tmp_path)
    schema = ce.ClientExtractionPayload.model_json_schema()
    assert schema["additionalProperties"] is False
    # PO1 (a) of EXTRACTION_PATH_PARITY_DESIGN.md: the agent schema has no observation metadata, no relation fact, no time fields, and no relation confidence.
    assert "ClientObservationMetadata" not in json.dumps(schema)
    assert not {"fact", "valid_at", "invalid_at", "valid_from", "valid_to", "confidence", "evidence"} & set(schema["$defs"]["ClientExtractedRelation"]["properties"])
    assert not {"observation_metadata", "based_on", "evidence"} & set(schema["$defs"]["ClientExtractedEntity"]["properties"])

    def _stage_and_claim(conn: sqlite3.Connection, title: str, text: str) -> tuple[str, str, str]:
        staged = ce.stage_source(conn, kb_id=world.alice_kb.id, account_id=world.alice.id, url_or_text=text, title=title, settings=world.settings)
        claim = ce.claim_staged_source(conn, kb_id=world.alice_kb.id, account_id=world.alice.id, document_id=staged["document_id"], client_id="antigravity")
        return staged["document_id"], claim["claim_token"], claim["content_hash"]

    conn = dbm.connect_existing(world.settings.db_file)
    try:
        doc1_id, tok1, hash1 = _stage_and_claim(conn, "Doc1", "Mercury Person authored Mercury Tool and ToolA integrates with ToolB. Mercury Tool works fast.")
        doc2_id, tok2, hash2 = _stage_and_claim(conn, "Doc2", "Mercury Tool uses CoreLib.")
        doc3_id, tok3, hash3 = _stage_and_claim(conn, "Doc3", "RefineCore uses ProtocolSpec.")
        doc4_id, tok4, hash4 = _stage_and_claim(conn, "Doc4", "ProtocolSpec implements RefineCore.")
        doc5_id, tok5, hash5 = _stage_and_claim(conn, "Doc5", "Bad validation doc.")
    finally:
        conn.close()

    # 1. Same-doc disjoint_with homonyms (Mercury Person vs Mercury Tool), endpoint type disambiguation, observation propositions, server confidence, and 1-hop RULE_SYMMETRY.
    quote_obs = "Mercury Tool works fast."
    p1 = _valid_ce_payload(
        entities=[
            {"name": "Mercury", "type": "Person", "worldview": "real", "aliases": [], "observations": ["Lead author"]},
            {"name": "Mercury", "type": "Tool", "worldview": "real", "aliases": [], "observations": [quote_obs]},
            {"name": "ToolA", "type": "Tool", "worldview": "real", "aliases": [], "observations": ["Tool A"]},
            {"name": "ToolB", "type": "Tool", "worldview": "real", "aliases": [], "observations": ["Tool B"]},
        ],
        relations=[
            {"source": "Mercury", "target": "Mercury", "type": "authored_by", "worldview": "real"},
            {"source": "ToolA", "target": "ToolB", "type": "integrates_with", "worldview": "real"},
        ],
    )
    res1 = ce.submit_client_extraction(world.settings.db_file, kb_id=world.alice_kb.id, account_id=world.alice.id, document_id=doc1_id, claim_token=tok1, expected_content_hash=hash1, payload=p1, kb_settings=world.settings, root_settings=world.settings)
    assert res1["ok"] is True and res1["entities_created"] == 4 and res1["relations_added"] == 2

    # 2. Cross-doc disjoint homonym check (Mercury Tool resolves without hard_invariant_violation against Mercury Person).
    p2 = _valid_ce_payload(
        entities=[
            {"name": "Mercury", "type": "Tool", "worldview": "real", "aliases": [], "observations": ["Updated build tool"]},
            {"name": "CoreLib", "type": "Framework", "worldview": "real", "aliases": [], "observations": ["Core lib"]},
        ],
        relations=[{"source": "Mercury", "target": "CoreLib", "type": "uses", "worldview": "real"}],
    )
    res2 = ce.submit_client_extraction(world.settings.db_file, kb_id=world.alice_kb.id, account_id=world.alice.id, document_id=doc2_id, claim_token=tok2, expected_content_hash=hash2, payload=p2, kb_settings=world.settings, root_settings=world.settings)
    assert res2["ok"] is True and res2["entities_linked"] == 1

    check_conn = dbm.connect_existing(world.settings.db_file, readonly=True)
    try:
        mercs = check_conn.execute("SELECT id, type FROM entities WHERE kb_id=? AND norm_name='mercury' ORDER BY type", (world.alice_kb.id,)).fetchall()
        assert [(r["type"]) for r in mercs] == ["Person", "Tool"]
        merc_person_id = [r["id"] for r in mercs if r["type"] == "Person"][0]
        merc_tool_id = [r["id"] for r in mercs if r["type"] == "Tool"][0]

        tool_props = dbm.list_entity_propositions(check_conn, merc_tool_id, kb_id=world.alice_kb.id)
        obs_props = [p for p in tool_props if p["predicate"] == "observation" and p["literal_text"] == quote_obs]
        assert len(obs_props) == 1
        assert (obs_props[0]["valid_from"], obs_props[0]["valid_to"]) == (None, None)
        assert obs_props[0]["evidence"][0]["document_id"] == doc1_id
        assert obs_props[0]["evidence"][0]["extraction_id"] is not None

        authored_props = [p for p in tool_props if p["predicate"] == "authored_by"]
        assert len(authored_props) == 1 and authored_props[0]["object_entity_id"] == merc_person_id
        assert (authored_props[0]["valid_from"], authored_props[0]["valid_to"], authored_props[0]["literal_text"]) == (None, None, None)

        # The confidence of an asserted relation is the server value 1.0, as on the API path (D1); the symmetric edge gets the same value.
        doc1_rels = check_conn.execute("SELECT type, origin, confidence, props FROM relations WHERE kb_id=? AND sources LIKE ? ORDER BY type, origin", (world.alice_kb.id, f'%"{doc1_id}"%')).fetchall()
        assert [(r["type"], r["origin"], r["confidence"], json.loads(r["props"])) for r in doc1_rels] == [("authored_by", "asserted", 1.0, {}), ("integrates_with", "asserted", 1.0, {}), ("integrates_with", "rule_inferred", 1.0, {})]
        assert {r["confidence"] for r in check_conn.execute("SELECT confidence FROM propositions WHERE kb_id=? AND predicate IN ('authored_by', 'integrates_with')", (world.alice_kb.id,)).fetchall()} == {1.0}

        # 1-hop RULE_SYMMETRY materialized for ToolB -> ToolA.
        sym_props = check_conn.execute("SELECT origin, rule_id FROM propositions WHERE kb_id=? AND predicate='integrates_with' AND origin='rule_inferred'", (world.alice_kb.id,)).fetchall()
        assert len(sym_props) == 1 and sym_props[0]["rule_id"] == "RULE_SYMMETRY"

        # Provenance reads from propositions + proposition_evidence first.
        prov = Provenance(check_conn, world.alice_kb.id)
        rel_prov = prov.relations(doc1_id)
        rel_prov_all = prov.relations(doc1_id, include_inferred=True)
        obs_prov = prov.observations(doc1_id)
        assert rel_prov is not None and len(rel_prov) == 2
        assert rel_prov_all is not None and len(rel_prov_all) == 3
        assert obs_prov is not None and merc_tool_id in obs_prov
    finally:
        check_conn.close()

    # 3. T3-04: Concept -> Tool compatible refinement + derived_from->improves cycle aborts atomically.
    p3 = _valid_ce_payload(
        entities=[
            {"name": "RefineCore", "type": "Concept", "worldview": "real", "aliases": [], "observations": ["Concept"]},
            {"name": "ProtocolSpec", "type": "Framework", "worldview": "real", "aliases": [], "observations": ["Spec"]},
        ],
        relations=[{"source": "RefineCore", "target": "ProtocolSpec", "type": "derived_from", "worldview": "real"}],
    )
    assert ce.submit_client_extraction(world.settings.db_file, kb_id=world.alice_kb.id, account_id=world.alice.id, document_id=doc3_id, claim_token=tok3, expected_content_hash=hash3, payload=p3, kb_settings=world.settings, root_settings=world.settings)["ok"] is True

    p4 = _valid_ce_payload(
        entities=[
            {"name": "RefineCore", "type": "Tool", "worldview": "real", "aliases": [], "observations": ["Refined"]},
            {"name": "ProtocolSpec", "type": "Framework", "worldview": "real", "aliases": [], "observations": ["Spec"]},
        ],
        relations=[{"source": "ProtocolSpec", "target": "RefineCore", "type": "improves", "worldview": "real"}],
    )
    res4 = ce.submit_client_extraction(world.settings.db_file, kb_id=world.alice_kb.id, account_id=world.alice.id, document_id=doc4_id, claim_token=tok4, expected_content_hash=hash4, payload=p4, kb_settings=world.settings, root_settings=world.settings)
    # EXTRACTION_PATH_PARITY_DESIGN.md Section 14 (`PP2` verification 1): the relation gates predict the endpoint "RefineCore" with the KB-wide name lookup, thus the validation refuses the derived_from -> improves cycle. The commit writes nothing.
    assert res4["ok"] is False and any(e["code"] == "tbox_cycle_detected" for e in res4["errors"])
    cycle_check = dbm.connect_existing(world.settings.db_file, readonly=True)
    try:
        assert cycle_check.execute("SELECT COUNT(*) FROM relations WHERE kb_id=? AND type='improves'", (world.alice_kb.id,)).fetchone()[0] == 0
        assert cycle_check.execute("SELECT extraction_status FROM documents WHERE id=?", (doc4_id,)).fetchone()[0] == "pending"
    finally:
        cycle_check.close()

    # 4. Validation error codes: tbox_abstract_class, tbox_domain_violation, relation_self_loop, and tbox_cycle_detected on acyclic self-loop. The agent schema has no time fields (PO1 (a)), thus the time checks of the store layer (test_store_v66_propositions.py, the GraphStore check above) are not reachable from the payload.
    p_bad = _valid_ce_payload(
        entities=[
            {"name": "AbsThing", "type": "Work", "worldview": "real", "aliases": [], "observations": ["Abstract"]},
            {"name": "DevAlice", "type": "Person", "worldview": "real", "aliases": [], "observations": ["Dev"]},
            {"name": "ToolBox", "type": "Tool", "worldview": "real", "aliases": [], "observations": ["Tool"]},
        ],
        relations=[
            {"source": "DevAlice", "target": "ToolBox", "type": "authored_by", "worldview": "real"},
            {"source": "ToolBox", "target": "ToolBox", "type": "part_of", "worldview": "real"},
        ],
    )
    res_bad = ce.submit_client_extraction(world.settings.db_file, kb_id=world.alice_kb.id, account_id=world.alice.id, document_id=doc5_id, claim_token=tok5, expected_content_hash=hash5, payload=p_bad, kb_settings=world.settings, root_settings=world.settings)
    bad_codes = {e["code"] for e in res_bad["errors"]}
    assert {"tbox_abstract_class", "tbox_domain_violation", "relation_self_loop", "tbox_cycle_detected"}.issubset(bad_codes)

    # A payload with a time field on a relation or with observation_metadata on an entity gets the normal schema error and writes nothing.
    p_time = _valid_ce_payload(entities=[{"name": "DevAlice", "type": "Person", "worldview": "real", "aliases": [], "observations": ["Dev"], "observation_metadata": [{"text": "Dev", "valid_from": "2024-01-01"}]}, {"name": "ToolBox", "type": "Tool", "worldview": "real", "aliases": [], "observations": ["Tool"]}], relations=[{"source": "ToolBox", "target": "DevAlice", "type": "authored_by", "worldview": "real", "valid_at": "2024-01-01", "valid_from": "2025-01-01", "valid_to": "2024-01-01", "invalid_at": "2024-01-01"}])
    res_time = ce.submit_client_extraction(world.settings.db_file, kb_id=world.alice_kb.id, account_id=world.alice.id, document_id=doc5_id, claim_token=tok5, expected_content_hash=hash5, payload=p_time, kb_settings=world.settings, root_settings=world.settings)
    assert res_time["ok"] is False and res_time["committed"] is False
    assert sorted((e["code"], e["field"]) for e in res_time["errors"]) == [("schema_validation_error", "entities.0.observation_metadata"), ("schema_validation_error", "relations.0.invalid_at"), ("schema_validation_error", "relations.0.valid_at"), ("schema_validation_error", "relations.0.valid_from"), ("schema_validation_error", "relations.0.valid_to")]


def test_pipeline_ingest_mirrors_propositions_symmetry_acyclic_and_provenance() -> None:
    conn = _mem_conn()
    vstore = VectorStore(conn, "brute", kb_id=1)

    class _PipelineProvider(MockProvider):
        def extract(self, doc: Document, ontology_block: str | None = None, **kwargs) -> ExtractionResult:
            if doc.id == "doc-pipe-1":
                return ExtractionResult(
                    summary="Pipeline doc 1",
                    entities=[
                        ExtractedEntity(name="AlphaTool", type="Tool", observations=["Alpha obs"]),
                        ExtractedEntity(name="BetaTool", type="Tool", observations=["Beta obs"]),
                    ],
                    relations=[
                        ExtractedRelation(source="AlphaTool", target="BetaTool", type="integrates_with"),
                        ExtractedRelation(source="AlphaTool", target="BetaTool", type="related_to", proposed_type="synergy_link"),
                        ExtractedRelation(source="AlphaTool", target="BetaTool", type="derived_from"),
                    ],
                    raw_response=json.dumps({"entities": [{"name": "AlphaTool", "type": "Tool", "observations": ["Alpha obs"]}, {"name": "BetaTool", "type": "Tool", "observations": ["Beta obs"]}]}),
                    model="mock-m33",
                    prompt_version="v1",
                )
            return ExtractionResult(
                summary="Pipeline doc 2",
                entities=[
                    ExtractedEntity(name="BetaTool", type="Tool", observations=["Beta doc2"]),
                    ExtractedEntity(name="AlphaTool", type="Tool", observations=["Alpha doc2"]),
                ],
                relations=[ExtractedRelation(source="BetaTool", target="AlphaTool", type="improves")],
                raw_response=json.dumps({"entities": []}),
                model="mock-m33",
                prompt_version="v1",
            )

        def judge_relationship(self, rc: RelationCandidate, **kwargs) -> RelationJudgement:
            return RelationJudgement(has_relation=False)

    try:
        doc1 = Document(id="doc-pipe-1", url="https://example.com/p1", title="P1", raw_text="AlphaTool and BetaTool", content_hash="hp1")
        rep1 = ingest("x", conn=conn, provider=_PipelineProvider(), vstore=vstore, prefetched=doc1, kb_id=1)
        assert rep1.error is None
        assert rep1.relations_added == 3

        # Observation propositions mirrored & provisional set for proposed_type on related_to.
        alpha = dbm.find_entities_by_name_or_alias(conn, "alphatool", kb_id=1)[0]
        beta = dbm.find_entities_by_name_or_alias(conn, "betatool", kb_id=1)[0]
        alpha_props = dbm.list_entity_propositions(conn, alpha.id, kb_id=1)
        assert any(p["predicate"] == "observation" and p["literal_text"] == "Alpha obs" for p in alpha_props)
        assert any(p["predicate"] == "related_to" and p["provisional"] is True for p in alpha_props)
        # 1-hop RULE_SYMMETRY materialized BetaTool -> AlphaTool.
        beta_props = dbm.list_entity_propositions(conn, beta.id, kb_id=1, direction="subject")
        assert any(p["predicate"] == "integrates_with" and p["origin"] == "rule_inferred" and p["rule_id"] == "RULE_SYMMETRY" for p in beta_props)

        # Second doc tries BetaTool improves AlphaTool -> rejected by RULE_ACYCLIC (derived_from -> improves cycle).
        doc2 = Document(id="doc-pipe-2", url="https://example.com/p2", title="P2", raw_text="BetaTool improves AlphaTool", content_hash="hp2")
        rep2 = ingest("x", conn=conn, provider=_PipelineProvider(), vstore=vstore, prefetched=doc2, kb_id=1)
        assert rep2.relations_rejected >= 1

        # Provenance.given reads observations from propositions + fallback works for legacy unmigrated docs.
        prov = Provenance(conn, 1)
        g1 = prov.given("doc-pipe-1")
        assert g1 is not None and "Alpha obs" in g1[alpha.id][0]
        assert prov.relations("doc-pipe-1") is not None

        # Legacy unmigrated extraction fallback + rollback_resolution compatibility.
        legacy_doc = Document(id="doc-legacy", title="Legacy", raw_text="Legacy text")
        dbm.insert_document(conn, legacy_doc, kb_id=1)
        leg_ent = Entity(id="ent-leg", type="Org", name="LegacyOrg", aliases=["LO"], observations=["Legacy obs"], sources=[legacy_doc.id])
        dbm.upsert_entity(conn, leg_ent, kb_id=1)
        dec = ResolutionDecision(entity="LegacyOrg", stage="new_entity", decision="CREATE_NEW", target_entity_id=leg_ent.id)
        attach_resolution_meta(legacy_doc, [dec])
        dbm.update_document_meta(conn, legacy_doc.id, legacy_doc.meta, kb_id=1)
        dbm.log_extraction(
            conn,
            document_id=legacy_doc.id,
            provider="mock",
            model="m",
            prompt_version="v1",
            raw_response=json.dumps({"entities": [{"name": "LegacyOrg", "type": "Org", "aliases": ["LO"], "observations": ["Legacy obs"]}], "relations": [{"source": "LegacyOrg", "target": "AlphaTool", "type": "uses", "valid_at": "2023-05-01"}]}),
            kb_id=1,
        )
        leg_given = prov.given(legacy_doc.id)
        assert leg_given is not None and leg_given[leg_ent.id] == ({"Legacy obs"}, {"LegacyOrg", "LO"})
        leg_rels = prov.relations(legacy_doc.id)
        assert leg_rels is not None and leg_rels[0]["valid_from"] == "2023-05-01T00:00:00Z"
        # Interpretation 10 of EXTRACTION_PATH_PARITY_DESIGN.md: the confidence of an asserted relation is the server value 1.0; a missing value and a stored 0.9 both give 1.0.
        assert leg_rels[0]["confidence"] == 1.0
        legacy_doc_09 = Document(id="doc-legacy-09", title="Legacy 0.9", raw_text="Legacy text 0.9")
        dbm.insert_document(conn, legacy_doc_09, kb_id=1)
        dbm.log_extraction(conn, document_id=legacy_doc_09.id, provider="agent_client", model="m", prompt_version="v1", raw_response=json.dumps({"entities": [], "relations": [{"source": "LegacyOrg", "target": "AlphaTool", "type": "uses", "confidence": 0.9}]}), kb_id=1)
        leg_rels_09 = prov.relations(legacy_doc_09.id)
        assert leg_rels_09 is not None and [r["confidence"] for r in leg_rels_09] == [1.0]
        assert rollback_resolution(conn, dec, kb_id=1, document_id=legacy_doc.id) is False  # sole source stays
    finally:
        conn.close()


def test_cli_tbox_reconcile_dry_run_apply_and_agent_contract(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from claire.cli import main

    world = _setup_world(tmp_path)
    monkeypatch.setenv("CLAIRE_DB_PATH", str(world.settings.db_file))
    monkeypatch.setenv("CLAIRE_PROVIDER", "mock")
    get_settings.cache_clear()

    conn = dbm.connect_existing(world.settings.db_file)
    try:
        kb_id = world.shared_real.id
        d1 = Document(id="doc-cli-1", url="https://example.com/cli1", title="CLI1", raw_text="CLI test")
        dbm.insert_document(conn, d1, kb_id=kb_id)
        for eid, etype, name in (("cx", "Repo", "RepoX"), ("cy", "Framework", "FwY"), ("cz", "Tool", "ToolZ")):
            dbm.upsert_entity(conn, Entity(id=eid, type=etype, name=name, sources=[d1.id]), kb_id=kb_id)
        conn.execute("INSERT INTO relations (id, kb_id, type, source_id, target_id, confidence, props, sources, provisional, created_at) VALUES ('rc1', ?, 'part_of', 'cx', 'cy', 0.8, '{}', ?, 0, 1.0)", (kb_id, json.dumps([d1.id])))
        conn.execute("INSERT INTO relations (id, kb_id, type, source_id, target_id, confidence, props, sources, provisional, created_at) VALUES ('rc2', ?, 'part_of', 'cy', 'cz', 0.9, '{}', ?, 0, 1.0)", (kb_id, json.dumps([d1.id])))
        conn.commit()
    finally:
        conn.close()

    kb_num = ids.format_public_id(world.shared_real.number)

    # 1. Dry-run default (even with --yes) makes zero DB writes.
    assert main(["tbox-reconcile", "--kb", kb_num, "--yes", "--json"]) == 0
    out_dry = json.loads(capsys.readouterr().out)
    assert out_dry["status"] == "success" and out_dry["data"]["dry_run"] is True and out_dry["data"]["applied"] is False
    assert out_dry["data"]["transitive_added"] == 1

    # 2. Invalid --max-hops and unknown --kb exit with code 2 under AgentOutput contract.
    assert main(["tbox-reconcile", "--kb", kb_num, "--max-hops", "5", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["exit_code"] == 2
    assert main(["tbox-reconcile", "--kb", "nonexistent-kb-xyz", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["exit_code"] == 2

    # 3. Non-interactive --apply materializes 2-hop transitive inference.
    assert main(["tbox-reconcile", "--kb", kb_num, "--apply", "--json"]) == 0
    out_apply = json.loads(capsys.readouterr().out)
    assert out_apply["status"] == "success" and out_apply["data"]["applied"] is True
    assert out_apply["data"]["transitive_added"] == 1

    # 4. --kb personal and scan-all without --kb work cleanly.
    assert main(["tbox-reconcile", "--kb", "personal", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["kbs_scanned"] == 1
    assert main(["tbox-reconcile", "--apply", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["kbs_scanned"] >= 3


def test_cli_tbox_reconcile_dry_run_isolation_and_missing_or_uninitialized_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from claire.cli import main

    world = _setup_world(tmp_path)
    monkeypatch.setenv("CLAIRE_DB_PATH", str(world.settings.db_file))
    monkeypatch.setenv("CLAIRE_PROVIDER", "mock")
    get_settings.cache_clear()

    conn = dbm.connect_existing(world.settings.db_file)
    try:
        kb0 = world.admin_kb.id
        kb_other = world.shared_real.id
        for kb_id, prefix in ((kb0, "p0"), (kb_other, "p2")):
            d = Document(id=f"doc-{prefix}", url=f"https://example.com/{prefix}", title=prefix, raw_text=prefix)
            dbm.insert_document(conn, d, kb_id=kb_id)
            dbm.upsert_entity(conn, Entity(id=f"{prefix}-a", type="Tool", name=f"{prefix}A", sources=[d.id]), kb_id=kb_id)
            dbm.upsert_entity(conn, Entity(id=f"{prefix}-b", type="Tool", name=f"{prefix}B", sources=[d.id]), kb_id=kb_id)
            conn.execute("INSERT INTO relations (id, kb_id, type, source_id, target_id, confidence, props, sources, provisional, created_at) VALUES (?, ?, 'uses', ?, ?, 0.9, '{}', ?, 0, 1.0)", (f"rel-{prefix}", kb_id, f"{prefix}-a", f"{prefix}-b", json.dumps([d.id])))
        conn.commit()
    finally:
        conn.close()

    # Dry-run on --kb personal reports backfilled_propositions for KB 0 and writes 0 rows across all KBs.
    assert main(["tbox-reconcile", "--kb", "personal", "--json"]) == 0
    out_dry = json.loads(capsys.readouterr().out)
    assert out_dry["status"] == "success" and out_dry["data"]["dry_run"] is True and out_dry["data"]["applied"] is False
    assert out_dry["data"]["backfilled_propositions"] == 1

    ro_conn = dbm.connect_existing(world.settings.db_file, readonly=True)
    try:
        assert ro_conn.execute("SELECT COUNT(*) FROM propositions").fetchone()[0] == 0
    finally:
        ro_conn.close()

    # Missing DB on dry-run exits 4 without creating the file.
    missing_db = tmp_path / "missing_dir" / "missing.db"
    monkeypatch.setenv("CLAIRE_DB_PATH", str(missing_db))
    get_settings.cache_clear()
    assert main(["tbox-reconcile", "--json"]) == 4
    out_missing = json.loads(capsys.readouterr().out)
    assert out_missing["exit_code"] == 4
    assert not missing_db.exists()

    # Uninitialized/pre-v66 DB on dry-run exits 4 without mutating schema.
    uninit_db = tmp_path / "uninit.db"
    uconn = sqlite3.connect(uninit_db)
    uconn.execute("CREATE TABLE dummy (id INTEGER PRIMARY KEY)")
    uconn.commit()
    uconn.close()
    monkeypatch.setenv("CLAIRE_DB_PATH", str(uninit_db))
    get_settings.cache_clear()
    assert main(["tbox-reconcile", "--json"]) == 4
    out_uninit = json.loads(capsys.readouterr().out)
    assert out_uninit["exit_code"] == 4
    check_uconn = sqlite3.connect(uninit_db)
    try:
        tables = {r[0] for r in check_uconn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert tables == {"dummy"}
    finally:
        check_uconn.close()


def test_cli_tbox_reconcile_apply_kb_isolation_on_already_v66_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from claire.cli import main
    from claire.store import knowledge_base as kb_mod

    world = _setup_world(tmp_path)
    monkeypatch.setenv("CLAIRE_DB_PATH", str(world.settings.db_file))
    monkeypatch.setenv("CLAIRE_PROVIDER", "mock")
    get_settings.cache_clear()

    kb0 = world.admin_kb.id
    kb1 = world.alice_kb.id
    assert kb0 == 0 and kb1 == 1 and world.alice_kb.number is not None
    kb1_num = ids.format_public_id(world.alice_kb.number)

    conn = dbm.connect_existing(world.settings.db_file)
    try:
        for kb_id, prefix in ((kb0, "iso0"), (kb1, "iso1")):
            d = Document(id=f"doc-{prefix}", url=f"https://example.com/{prefix}", title=prefix, raw_text=prefix)
            dbm.insert_document(conn, d, kb_id=kb_id)
            dbm.upsert_entity(conn, Entity(id=f"{prefix}-a", type="Tool", name=f"{prefix}A", sources=[d.id]), kb_id=kb_id)
            dbm.upsert_entity(conn, Entity(id=f"{prefix}-b", type="Tool", name=f"{prefix}B", sources=[d.id]), kb_id=kb_id)
            conn.execute("INSERT INTO relations (id, kb_id, type, source_id, target_id, confidence, props, sources, provisional, created_at) VALUES (?, ?, 'integrates_with', ?, ?, 0.9, '{}', ?, 0, 1.0)", (f"rel-{prefix}", kb_id, f"{prefix}-a", f"{prefix}-b", json.dumps([d.id])))
        conn.commit()
    finally:
        conn.close()

    # Simulate cold CLI process where KnowledgeBaseManager has not prepared db_file yet.
    monkeypatch.setattr(kb_mod, "_prepared_db_files", set())

    assert main(["tbox-reconcile", "--kb", kb1_num, "--json"]) == 0
    out_dry = json.loads(capsys.readouterr().out)
    assert out_dry["status"] == "success" and out_dry["data"]["dry_run"] is True and out_dry["data"]["applied"] is False
    assert out_dry["data"]["kbs_scanned"] == 1
    assert out_dry["data"]["backfilled_propositions"] == 1
    assert out_dry["data"]["symmetry_added"] == 1

    assert main(["tbox-reconcile", "--kb", kb1_num, "--apply", "--json"]) == 0
    out_apply = json.loads(capsys.readouterr().out)
    assert out_apply["status"] == "success" and out_apply["data"]["dry_run"] is False and out_apply["data"]["applied"] is True
    assert out_apply["data"]["kbs_scanned"] == 1
    assert out_apply["data"]["backfilled_propositions"] == out_dry["data"]["backfilled_propositions"] == 1
    assert out_apply["data"]["symmetry_added"] == out_dry["data"]["symmetry_added"] == 1

    ro_conn = dbm.connect_existing(world.settings.db_file, readonly=True)
    try:
        assert ro_conn.execute("SELECT COUNT(*) FROM propositions WHERE kb_id = ?", (kb0,)).fetchone()[0] == 0
        assert ro_conn.execute("SELECT COUNT(*) FROM relations WHERE kb_id = ?", (kb0,)).fetchone()[0] == 1
        assert ro_conn.execute("SELECT COUNT(*) FROM propositions WHERE kb_id = ?", (kb1,)).fetchone()[0] == 2
        assert ro_conn.execute("SELECT COUNT(*) FROM relations WHERE kb_id = ?", (kb1,)).fetchone()[0] == 2
    finally:
        ro_conn.close()

    # Fresh missing DB on --apply still initializes cleanly.
    fresh_db = tmp_path / "fresh_apply" / "claire.db"
    monkeypatch.setenv("CLAIRE_DB_PATH", str(fresh_db))
    get_settings.cache_clear()
    assert main(["tbox-reconcile", "--kb", "personal", "--apply", "--json"]) == 0
    out_fresh = json.loads(capsys.readouterr().out)
    assert out_fresh["status"] == "success" and out_fresh["data"]["applied"] is True and out_fresh["data"]["kbs_scanned"] == 1
    assert fresh_db.is_file()


def test_bug1_rollback_cleans_observation_and_rule_symmetry_propositions(tmp_path: Path) -> None:
    world = _setup_world(tmp_path)
    kb_id = world.alice_kb.id
    conn = dbm.connect_existing(world.settings.db_file)
    try:
        d_base = ce.stage_source(conn, kb_id=kb_id, account_id=world.alice.id, url_or_text="SharedTool exists.", title="BaseDoc", settings=world.settings)["document_id"]
        c_base = ce.claim_staged_source(conn, kb_id=kb_id, account_id=world.alice.id, document_id=d_base, client_id="antigravity")
        d_sec = ce.stage_source(conn, kb_id=kb_id, account_id=world.alice.id, url_or_text="SharedTool has Second obs and Base obs in 2024 and integrates with PartnerTool.", title="SecondDoc", settings=world.settings)["document_id"]
        c_sec = ce.claim_staged_source(conn, kb_id=kb_id, account_id=world.alice.id, document_id=d_sec, client_id="antigravity")
    finally:
        conn.close()

    assert ce.submit_client_extraction(
        world.settings.db_file,
        kb_id=kb_id,
        account_id=world.alice.id,
        document_id=d_base,
        claim_token=c_base["claim_token"],
        expected_content_hash=c_base["content_hash"],
        payload=_valid_ce_payload(entities=[{"name": "SharedTool", "type": "Tool", "worldview": "real", "aliases": [], "observations": ["Base obs"]}], relations=[]),
        kb_settings=world.settings,
        root_settings=world.settings,
    )["ok"] is True

    assert ce.submit_client_extraction(
        world.settings.db_file,
        kb_id=kb_id,
        account_id=world.alice.id,
        document_id=d_sec,
        claim_token=c_sec["claim_token"],
        expected_content_hash=c_sec["content_hash"],
        payload=_valid_ce_payload(
            entities=[
                {
                    "name": "SharedTool",
                    "type": "Tool",
                    "worldview": "real",
                    "aliases": [],
                    "observations": ["Second obs", "Base obs"],
                },
                {"name": "PartnerTool", "type": "Tool", "worldview": "real", "aliases": [], "observations": ["Partner obs"]},
            ],
            relations=[{"source": "SharedTool", "target": "PartnerTool", "type": "integrates_with", "worldview": "real"}],
        ),
        kb_settings=world.settings,
        root_settings=world.settings,
    )["ok"] is True

    conn = dbm.connect_existing(world.settings.db_file)
    try:
        # The agent schema has no observation metadata (PO1 (a)), thus the store layer adds the observation of the second document with a validity interval. The rollback must remove it and keep the observation of the first document.
        shared_before = dbm.find_entities_by_name_or_alias(conn, "sharedtool", kb_id=kb_id)[0]
        sec_ext_id = int(conn.execute("SELECT id FROM extractions WHERE document_id=? AND kb_id=? ORDER BY id DESC LIMIT 1", (d_sec, kb_id)).fetchone()[0])
        timed_prop = dbm.upsert_proposition(conn, kb_id=kb_id, subject_entity_id=shared_before.id, predicate="observation", object_entity_id=None, literal_text="Base obs", origin="asserted", confidence=1.0, valid_from="2024-01-01", valid_to="2025-01-01", commit=False)
        assert dbm.add_proposition_evidence(conn, proposition_id=str(timed_prop["id"]), kb_id=kb_id, document_id=d_sec, extraction_id=sec_ext_id, commit=True) is True
        before = conn.execute("SELECT literal_text, valid_from, valid_to FROM propositions WHERE kb_id=? AND subject_entity_id=? AND predicate='observation' ORDER BY literal_text, valid_from", (kb_id, shared_before.id)).fetchall()
        assert [(r["literal_text"], r["valid_from"], r["valid_to"]) for r in before] == [("Base obs", None, None), ("Base obs", "2024-01-01T00:00:00Z", "2025-01-01T00:00:00Z"), ("Second obs", None, None)]
        assert conn.execute("SELECT COUNT(*) FROM proposition_evidence WHERE document_id = ?", (d_sec,)).fetchone()[0] > 0

        dbm.rollback_document_graph_contributions(conn, [d_sec], prune_orphans=True, kb_id=kb_id)
        shared_ent = dbm.find_entities_by_name_or_alias(conn, "sharedtool", kb_id=kb_id)[0]
        assert shared_ent.observations == ["Base obs"]
        assert dbm.find_entities_by_name_or_alias(conn, "partnertool", kb_id=kb_id) == []
        remaining = conn.execute("SELECT predicate, literal_text, origin, rule_id, valid_from, valid_to FROM propositions WHERE kb_id=? ORDER BY id", (kb_id,)).fetchall()
        assert [(r["predicate"], r["literal_text"], r["origin"], r["rule_id"], r["valid_from"], r["valid_to"]) for r in remaining] == [("observation", "Base obs", "asserted", None, None, None)]
        assert conn.execute("SELECT COUNT(*) FROM proposition_evidence WHERE document_id = ?", (d_sec,)).fetchone()[0] == 0
    finally:
        conn.close()


def test_bug1_reextraction_cleans_stale_observation_and_rule_symmetry_propositions(tmp_path: Path) -> None:
    world = _setup_world(tmp_path)
    kb_id = world.alice_kb.id
    src_text = "AlphaTool integrates with BetaTool. AlphaTool is fast."
    conn = dbm.connect_existing(world.settings.db_file)
    try:
        staged = ce.stage_source(conn, kb_id=kb_id, account_id=world.alice.id, url_or_text=src_text, title="ReextractDoc", settings=world.settings)
        doc_id = staged["document_id"]
        c1 = ce.claim_staged_source(conn, kb_id=kb_id, account_id=world.alice.id, document_id=doc_id, client_id="antigravity")
    finally:
        conn.close()

    assert ce.submit_client_extraction(
        world.settings.db_file,
        kb_id=kb_id,
        account_id=world.alice.id,
        document_id=doc_id,
        claim_token=c1["claim_token"],
        expected_content_hash=c1["content_hash"],
        payload=_valid_ce_payload(
            entities=[
                {"name": "AlphaTool", "type": "Tool", "worldview": "real", "aliases": [], "observations": ["Old obs"]},
                {"name": "BetaTool", "type": "Tool", "worldview": "real", "aliases": [], "observations": ["Beta obs"]},
            ],
            relations=[{"source": "AlphaTool", "target": "BetaTool", "type": "integrates_with", "worldview": "real"}],
        ),
        kb_settings=world.settings,
        root_settings=world.settings,
    )["ok"] is True

    conn = dbm.connect_existing(world.settings.db_file)
    try:
        ce.stage_source(conn, kb_id=kb_id, account_id=world.alice.id, url_or_text=src_text, title="ReextractDoc", force=True, settings=world.settings)
        c2 = ce.claim_staged_source(conn, kb_id=kb_id, account_id=world.alice.id, document_id=doc_id, client_id="antigravity")
    finally:
        conn.close()

    assert ce.submit_client_extraction(
        world.settings.db_file,
        kb_id=kb_id,
        account_id=world.alice.id,
        document_id=doc_id,
        claim_token=c2["claim_token"],
        expected_content_hash=c2["content_hash"],
        payload=_valid_ce_payload(
            entities=[{"name": "AlphaTool", "type": "Tool", "worldview": "real", "aliases": [], "observations": ["New obs"]}],
            relations=[],
        ),
        kb_settings=world.settings,
        root_settings=world.settings,
    )["ok"] is True

    conn = dbm.connect_existing(world.settings.db_file, readonly=True)
    try:
        rows = conn.execute("SELECT predicate, literal_text, origin, rule_id FROM propositions WHERE kb_id=?", (kb_id,)).fetchall()
        assert [(r["predicate"], r["literal_text"], r["origin"], r["rule_id"]) for r in rows] == [("observation", "New obs", "asserted", None)]
        assert conn.execute("SELECT COUNT(*) FROM relations WHERE kb_id=?", (kb_id,)).fetchone()[0] == 0
    finally:
        conn.close()


@pytest.mark.parametrize("heal_flag", [True, False])
def test_bug1_purge_cascade_heal_true_and_false_leave_identical_clean_state(tmp_path: Path, heal_flag: bool) -> None:
    world = _setup_world(tmp_path)
    kb_id = world.alice_kb.id
    data_dir = tmp_path / "data"
    conn = dbm.connect_existing(world.settings.db_file)
    try:
        d_base = ce.stage_source(conn, kb_id=kb_id, account_id=world.alice.id, url_or_text="Base only.", title="Base", settings=world.settings)["document_id"]
        c_base = ce.claim_staged_source(conn, kb_id=kb_id, account_id=world.alice.id, document_id=d_base, client_id="antigravity")
        d_sec = ce.stage_source(conn, kb_id=kb_id, account_id=world.alice.id, url_or_text="Second merges.", title="Second", settings=world.settings)["document_id"]
        c_sec = ce.claim_staged_source(conn, kb_id=kb_id, account_id=world.alice.id, document_id=d_sec, client_id="antigravity")
    finally:
        conn.close()

    assert ce.submit_client_extraction(
        world.settings.db_file,
        kb_id=kb_id,
        account_id=world.alice.id,
        document_id=d_base,
        claim_token=c_base["claim_token"],
        expected_content_hash=c_base["content_hash"],
        payload=_valid_ce_payload(entities=[{"name": "SharedTool", "type": "Tool", "worldview": "real", "aliases": [], "observations": ["Base obs"]}], relations=[]),
        kb_settings=world.settings,
        root_settings=world.settings,
    )["ok"] is True

    assert ce.submit_client_extraction(
        world.settings.db_file,
        kb_id=kb_id,
        account_id=world.alice.id,
        document_id=d_sec,
        claim_token=c_sec["claim_token"],
        expected_content_hash=c_sec["content_hash"],
        payload=_valid_ce_payload(
            entities=[
                {"name": "SharedTool", "type": "Tool", "worldview": "real", "aliases": [], "observations": ["Second obs"]},
                {"name": "PartnerTool", "type": "Tool", "worldview": "real", "aliases": [], "observations": ["Partner obs"]},
            ],
            relations=[{"source": "SharedTool", "target": "PartnerTool", "type": "integrates_with", "worldview": "real"}],
        ),
        kb_settings=world.settings,
        root_settings=world.settings,
    )["ok"] is True

    conn = dbm.connect_existing(world.settings.db_file)
    try:
        dbm.purge_document_cascade(conn, data_dir, [d_sec], kb_id=kb_id, heal=heal_flag, vacuum=False)
        rows = conn.execute("SELECT predicate, literal_text, origin FROM propositions WHERE kb_id=?", (kb_id,)).fetchall()
        assert [(r["predicate"], r["literal_text"], r["origin"]) for r in rows] == [("observation", "Base obs", "asserted")]
        assert conn.execute("SELECT COUNT(*) FROM relations WHERE kb_id=?", (kb_id,)).fetchone()[0] == 0
        assert dbm.find_entities_by_name_or_alias(conn, "partnertool", kb_id=kb_id) == []
    finally:
        conn.close()


def test_bug1_cross_linked_rollback_and_purge_cleanup(tmp_path: Path) -> None:
    conn = _mem_conn()
    data_dir = tmp_path / "data"
    try:
        d1 = Document(id="doc-xl-1", url="https://example.com/xl1", title="XL1", raw_text="XL1")
        d2 = Document(id="doc-xl-2", url="https://example.com/xl2", title="XL2", raw_text="XL2")
        dbm.insert_document(conn, d1, kb_id=1)
        dbm.insert_document(conn, d2, kb_id=1)
        dbm.upsert_entity(conn, Entity(id="xt1", type="Tool", name="XT1", sources=[d1.id]), kb_id=1)
        dbm.upsert_entity(conn, Entity(id="xt2", type="Tool", name="XT2", sources=[d1.id, d2.id]), kb_id=1)

        g = GraphStore(conn, kb_id=1)
        assert g.add_edge("xt1", "xt2", "integrates_with", origin="cross_linked", sources=[d1.id], evidence=[{"document_id": d1.id, "quote": "XL1", "span_start": 0, "span_end": 3}]) is not None
        assert conn.execute("SELECT COUNT(*) FROM propositions WHERE kb_id=1 AND predicate='integrates_with'").fetchone()[0] == 2

        dbm.rollback_document_graph_contributions(conn, [d1.id], prune_orphans=True, kb_id=1)
        assert conn.execute("SELECT COUNT(*) FROM propositions WHERE kb_id=1 AND predicate='integrates_with'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM relations WHERE kb_id=1").fetchone()[0] == 0

        # Re-add cross_linked edge and verify purge_document_cascade(..., heal=True) cleans both cross_linked and RULE_SYMMETRY.
        dbm.upsert_entity(conn, Entity(id="xt1", type="Tool", name="XT1", sources=[d1.id]), kb_id=1)
        assert g.add_edge("xt1", "xt2", "integrates_with", origin="cross_linked", sources=[d1.id], evidence=[{"document_id": d1.id, "quote": "XL1", "span_start": 0, "span_end": 3}]) is not None
        dbm.purge_document_cascade(conn, data_dir, [d1.id], kb_id=1, heal=True, vacuum=False)
        assert conn.execute("SELECT COUNT(*) FROM propositions WHERE kb_id=1 AND predicate='integrates_with'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM relations WHERE kb_id=1").fetchone()[0] == 0
    finally:
        conn.close()


def test_bug1_transitive_2hop_premise_invalidation_pruning() -> None:
    conn = _mem_conn()
    try:
        d1 = Document(id="doc-tr-1", url="https://example.com/tr1", title="TR1", raw_text="A part_of B")
        d2 = Document(id="doc-tr-2", url="https://example.com/tr2", title="TR2", raw_text="B part_of C")
        d3 = Document(id="doc-tr-3", url="https://example.com/tr3", title="TR3", raw_text="Alt B part_of C")
        for d in (d1, d2, d3):
            dbm.insert_document(conn, d, kb_id=1)
        dbm.upsert_entity(conn, Entity(id="ta", type="Tool", name="TA", sources=[d1.id]), kb_id=1)
        dbm.upsert_entity(conn, Entity(id="tb", type="Tool", name="TB", sources=[d1.id, d2.id]), kb_id=1)
        dbm.upsert_entity(conn, Entity(id="tc", type="Tool", name="TC", sources=[d2.id]), kb_id=1)
        dbm.upsert_relation(conn, Relation(id="r-ab", type="part_of", source_id="ta", target_id="tb", sources=[d1.id]), kb_id=1)
        dbm.upsert_relation(conn, Relation(id="r-bc", type="part_of", source_id="tb", target_id="tc", sources=[d2.id]), kb_id=1)

        rep = tbox_inference.reconcile_kb(conn, kb_id=1, dry_run=False, max_hops=2)
        assert rep.transitive_added == 1
        assert conn.execute("SELECT 1 FROM propositions WHERE kb_id=1 AND subject_entity_id='ta' AND object_entity_id='tc' AND rule_id='RULE_TRANSITIVE_2HOP'").fetchone() is not None

        # Rolling back d2 removes B->C and invalidates A->C (even though d1 still had evidence on A->C).
        dbm.rollback_document_graph_contributions(conn, [d2.id], prune_orphans=True, kb_id=1)
        assert conn.execute("SELECT COUNT(*) FROM propositions WHERE kb_id=1 AND subject_entity_id='ta' AND object_entity_id='tc'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM relations WHERE kb_id=1 AND source_id='ta' AND target_id='tc'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM propositions WHERE kb_id=1 AND subject_entity_id='ta' AND object_entity_id='tb'").fetchone()[0] == 1

        # When d3 also backs B->C, rolling back d2 leaves alternate B->C and preserves A->C.
        dbm.upsert_entity(conn, Entity(id="tb", type="Tool", name="TB", sources=[d1.id, d2.id, d3.id]), kb_id=1)
        dbm.upsert_entity(conn, Entity(id="tc", type="Tool", name="TC", sources=[d2.id, d3.id]), kb_id=1)
        dbm.upsert_relation(conn, Relation(id="r-bc-2", type="part_of", source_id="tb", target_id="tc", sources=[d2.id]), kb_id=1)
        dbm.upsert_relation(conn, Relation(id="r-bc-3", type="part_of", source_id="tb", target_id="tc", sources=[d3.id]), kb_id=1)
        assert tbox_inference.reconcile_kb(conn, kb_id=1, dry_run=False, max_hops=2).transitive_added == 1
        dbm.rollback_document_graph_contributions(conn, [d2.id], prune_orphans=True, kb_id=1)
        assert conn.execute("SELECT COUNT(*) FROM propositions WHERE kb_id=1 AND subject_entity_id='ta' AND object_entity_id='tc' AND rule_id='RULE_TRANSITIVE_2HOP'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM relations WHERE kb_id=1 AND source_id='ta' AND target_id='tc'").fetchone()[0] == 1
    finally:
        conn.close()


def test_bug1_legacy_v65_untimed_observation_preserved_when_v66_doc_rolled_back(tmp_path: Path) -> None:
    world = _setup_world(tmp_path)
    kb_id = world.alice_kb.id
    conn = dbm.connect_existing(world.settings.db_file)
    try:
        d_leg = Document(id="doc-v65-leg", url="https://example.com/v65", title="LegacyV65", raw_text="Shared obs.")
        dbm.insert_document(conn, d_leg, kb_id=kb_id)
        ent = Entity(id="ent-v65-shared", type="Tool", name="LegacyTool", observations=["Shared obs"], sources=[d_leg.id])
        dbm.upsert_entity(conn, ent, kb_id=kb_id)
        dec = ResolutionDecision(entity="LegacyTool", stage="new_entity", decision="CREATE_NEW", target_entity_id=ent.id)
        attach_resolution_meta(d_leg, [dec])
        dbm.update_document_meta(conn, d_leg.id, d_leg.meta, kb_id=kb_id)
        dbm.log_extraction(conn, document_id=d_leg.id, provider="mock", model="m", prompt_version="v1", raw_response=json.dumps({"entities": [{"name": "LegacyTool", "type": "Tool", "observations": ["Shared obs"]}], "relations": []}), kb_id=kb_id)
        # Legacy backfill creates untimed observation proposition with zero proposition_evidence rows.
        dbm.upsert_proposition(conn, kb_id=kb_id, subject_entity_id=ent.id, predicate="observation", literal_text="Shared obs")
        conn.commit()

        d_v66 = ce.stage_source(conn, kb_id=kb_id, account_id=world.alice.id, url_or_text="LegacyTool Shared obs and New v66 obs.", title="V66Doc", settings=world.settings)["document_id"]
        c_v66 = ce.claim_staged_source(conn, kb_id=kb_id, account_id=world.alice.id, document_id=d_v66, client_id="antigravity")
    finally:
        conn.close()

    assert ce.submit_client_extraction(
        world.settings.db_file,
        kb_id=kb_id,
        account_id=world.alice.id,
        document_id=d_v66,
        claim_token=c_v66["claim_token"],
        expected_content_hash=c_v66["content_hash"],
        payload=_valid_ce_payload(
            entities=[{"name": "LegacyTool", "type": "Tool", "worldview": "real", "aliases": [], "observations": ["Shared obs", "New v66 obs"]}],
            relations=[],
        ),
        kb_settings=world.settings,
        root_settings=world.settings,
    )["ok"] is True

    conn = dbm.connect_existing(world.settings.db_file)
    try:
        dbm.rollback_document_graph_contributions(conn, [d_v66], prune_orphans=True, kb_id=kb_id)
        refreshed = dbm.get_entity(conn, "ent-v65-shared", kb_id=kb_id)
        assert refreshed is not None and refreshed.observations == ["Shared obs"]
        obs_rows = conn.execute("SELECT literal_text FROM propositions WHERE kb_id=? AND subject_entity_id=? AND predicate='observation'", (kb_id, "ent-v65-shared")).fetchall()
        assert [r["literal_text"] for r in obs_rows] == ["Shared obs"]
    finally:
        conn.close()


def test_tier5_cleanup_paths_clear_stale_contradiction_group_ids(tmp_path: Path) -> None:
    world = _setup_world(tmp_path)
    kb_id = world.shared_real.id
    data_dir = tmp_path / "data"

    def _seed_contradiction(conn: sqlite3.Connection, prefix: str) -> tuple[str, str]:
        d1 = Document(id=f"doc-{prefix}-1", url=f"https://example.com/{prefix}1", title=f"{prefix}1", raw_text="part")
        d2 = Document(id=f"doc-{prefix}-2", url=f"https://example.com/{prefix}2", title=f"{prefix}2", raw_text="competes")
        dbm.insert_document(conn, d1, kb_id=kb_id)
        dbm.insert_document(conn, d2, kb_id=kb_id)
        dbm.upsert_entity(conn, Entity(id=f"{prefix}-a", type="Tool", name=f"{prefix}ToolA", sources=[d1.id, d2.id]), kb_id=kb_id)
        dbm.upsert_entity(conn, Entity(id=f"{prefix}-b", type="Tool", name=f"{prefix}ToolB", sources=[d1.id, d2.id]), kb_id=kb_id)
        dbm.upsert_relation(conn, Relation(id=f"rel-{prefix}-1", type="part_of", source_id=f"{prefix}-a", target_id=f"{prefix}-b", sources=[d1.id]), kb_id=kb_id)
        dbm.upsert_relation(conn, Relation(id=f"rel-{prefix}-2", type="competes_with", source_id=f"{prefix}-a", target_id=f"{prefix}-b", sources=[d2.id]), kb_id=kb_id)
        records, _, _ = tbox_inference.detect_and_tag_contradictions(conn, kb_id=kb_id, dry_run=False, commit=False)
        assert len(records) == 1
        rows = conn.execute("SELECT predicate, contradiction_group_id FROM propositions WHERE kb_id=? AND subject_entity_id=? ORDER BY predicate", (kb_id, f"{prefix}-a")).fetchall()
        assert len(rows) == 2 and all(r["contradiction_group_id"] is not None for r in rows)
        conn.commit()
        return d1.id, d2.id

    conn = dbm.connect_existing(world.settings.db_file)
    try:
        # (a) purge_document_cascade(..., heal=True)
        _, p_d2 = _seed_contradiction(conn, "purge")
        dbm.purge_document_cascade(conn, data_dir, [p_d2], kb_id=kb_id, heal=True, vacuum=False)
        rem_purge = conn.execute("SELECT predicate, contradiction_group_id FROM propositions WHERE kb_id=? AND subject_entity_id='purge-a' AND superseded_at IS NULL", (kb_id,)).fetchall()
        assert [(r["predicate"], r["contradiction_group_id"]) for r in rem_purge] == [("part_of", None)]

        # (b) purge_document_cascade(..., heal=False)
        _, nf_d2 = _seed_contradiction(conn, "noheal")
        dbm.purge_document_cascade(conn, data_dir, [nf_d2], kb_id=kb_id, heal=False, vacuum=False)
        rem_noheal = conn.execute("SELECT predicate, contradiction_group_id FROM propositions WHERE kb_id=? AND subject_entity_id='noheal-a' AND superseded_at IS NULL", (kb_id,)).fetchall()
        assert [(r["predicate"], r["contradiction_group_id"]) for r in rem_noheal] == [("part_of", None)]

        # (c) rollback_document_graph_contributions(..., prune_orphans=True)
        _, rb_d2 = _seed_contradiction(conn, "rb")
        dbm.rollback_document_graph_contributions(conn, [rb_d2], prune_orphans=True, kb_id=kb_id)
        rem_rb = conn.execute("SELECT predicate, contradiction_group_id FROM propositions WHERE kb_id=? AND subject_entity_id='rb-a' AND superseded_at IS NULL", (kb_id,)).fetchall()
        assert [(r["predicate"], r["contradiction_group_id"]) for r in rem_rb] == [("part_of", None)]

        # (d) raw DELETE FROM documents + heal_graph
        _, raw_d2 = _seed_contradiction(conn, "raw")
        conn.execute("DELETE FROM documents WHERE id = ?", (raw_d2,))
        conn.commit()
        dbm.heal_graph(conn, kb_id=kb_id)
        rem_raw = conn.execute("SELECT predicate, contradiction_group_id FROM propositions WHERE kb_id=? AND subject_entity_id='raw-a' AND superseded_at IS NULL", (kb_id,)).fetchall()
        assert [(r["predicate"], r["contradiction_group_id"]) for r in rem_raw] == [("part_of", None)]
    finally:
        conn.close()


def test_tier5_temporal_3hop_acyclic_commit_and_scc_contradictions() -> None:
    conn = _mem_conn()
    try:
        d1 = Document(id="doc-t3h", url="https://example.com/t3h", title="T3H", raw_text="Temporal 3-hop")
        dbm.insert_document(conn, d1, kb_id=1)
        for eid in ("x", "y", "z", "oa", "ob", "oc"):
            dbm.upsert_entity(conn, Entity(id=eid, type="Tool", name=f"Tool-{eid}", sources=[d1.id]), kb_id=1)

        # Disjoint 3-hop chain: [2020, 2021) -> [2021, 2022) -> [2022, 2023)
        tbox_inference.validate_edge_for_commit(conn, kb_id=1, source_id="x", target_id="y", rel_type="part_of", source_type="Tool", target_type="Tool", valid_from="2020-01-01", valid_to="2021-01-01")
        dbm.upsert_relation(conn, Relation(id="r-xy", type="part_of", source_id="x", target_id="y", sources=[d1.id]), kb_id=1, valid_from="2020-01-01", valid_to="2021-01-01")
        tbox_inference.validate_edge_for_commit(conn, kb_id=1, source_id="y", target_id="z", rel_type="part_of", source_type="Tool", target_type="Tool", valid_from="2021-01-01", valid_to="2022-01-01")
        dbm.upsert_relation(conn, Relation(id="r-yz", type="part_of", source_id="y", target_id="z", sources=[d1.id]), kb_id=1, valid_from="2021-01-01", valid_to="2022-01-01")
        tbox_inference.validate_edge_for_commit(conn, kb_id=1, source_id="z", target_id="x", rel_type="part_of", source_type="Tool", target_type="Tool", valid_from="2022-01-01", valid_to="2023-01-01")
        dbm.upsert_relation(conn, Relation(id="r-zx", type="part_of", source_id="z", target_id="x", sources=[d1.id]), kb_id=1, valid_from="2022-01-01", valid_to="2023-01-01")

        # Empty [t, t) interval is also allowed without false cycle rejection.
        tbox_inference.validate_edge_for_commit(conn, kb_id=1, source_id="z", target_id="x", rel_type="part_of", source_type="Tool", target_type="Tool", valid_from="2020-06-01", valid_to="2020-06-01")

        recs_disjoint, tagged_disjoint, _ = tbox_inference.detect_and_tag_contradictions(conn, kb_id=1, dry_run=False, commit=False)
        assert recs_disjoint == [] and tagged_disjoint == 0

        # Overlapping 3-hop chain in KB 2: [2020, 2023), [2021, 2024), [2022, 2025) + unrelated historical edge [2010, 2011).
        dbm.insert_document(conn, Document(id="doc-t3h-2", url="https://example.com/t3h2", title="T3H2", raw_text="Overlap"), kb_id=2)
        for eid in ("oa", "ob", "oc"):
            dbm.upsert_entity(conn, Entity(id=eid, type="Tool", name=f"Tool-{eid}", sources=["doc-t3h-2"]), kb_id=2)
        dbm.upsert_relation(conn, Relation(id="r-oa-ob", type="part_of", source_id="oa", target_id="ob", sources=["doc-t3h-2"]), kb_id=2, valid_from="2020-01-01", valid_to="2023-01-01")
        dbm.upsert_relation(conn, Relation(id="r-ob-oc", type="part_of", source_id="ob", target_id="oc", sources=["doc-t3h-2"]), kb_id=2, valid_from="2021-01-01", valid_to="2024-01-01")

        with pytest.raises(tbox_inference.TBoxCycleDetectedError):
            tbox_inference.validate_edge_for_commit(conn, kb_id=2, source_id="oc", target_id="oa", rel_type="part_of", source_type="Tool", target_type="Tool", valid_from="2022-01-01", valid_to="2025-01-01")

        p_hist = dbm.upsert_proposition(conn, kb_id=2, subject_entity_id="oc", predicate="part_of", object_entity_id="oa", valid_from="2010-01-01", valid_to="2011-01-01")
        p_overlap = dbm.upsert_proposition(conn, kb_id=2, subject_entity_id="oc", predicate="part_of", object_entity_id="oa", valid_from="2022-01-01", valid_to="2025-01-01")
        recs_ov, tagged_ov, _ = tbox_inference.detect_and_tag_contradictions(conn, kb_id=2, dry_run=False, commit=False)
        assert len(recs_ov) == 1 and tagged_ov == 3
        assert p_overlap["id"] in recs_ov[0].proposition_ids
        assert p_hist["id"] not in recs_ov[0].proposition_ids
    finally:
        conn.close()


def test_tier5_client_extraction_dry_run_alias_cycle_parity(tmp_path: Path) -> None:
    world = _setup_world(tmp_path)
    kb_id = world.alice_kb.id
    conn = dbm.connect_existing(world.settings.db_file)
    try:
        seed_doc = Document(id="doc-alias-seed", url="https://example.com/aseed", title="Alias Seed", raw_text="Docker is part of ContainerStack.")
        dbm.insert_document(conn, seed_doc, kb_id=kb_id)
        dbm.upsert_entity(conn, Entity(id="ent-docker", type="Tool", name="Docker", aliases=["Docker Engine"], sources=[seed_doc.id]), kb_id=kb_id)
        dbm.upsert_entity(conn, Entity(id="ent-stack", type="Tool", name="ContainerStack", sources=[seed_doc.id]), kb_id=kb_id)
        dbm.upsert_relation(conn, Relation(id="rel-docker-stack", type="part_of", source_id="ent-docker", target_id="ent-stack", sources=[seed_doc.id]), kb_id=kb_id)
        staged = ce.stage_source(conn, kb_id=kb_id, account_id=world.alice.id, url_or_text="ContainerStack is part of Docker Engine.", title="AliasCycle", settings=world.settings)
        claim = ce.claim_staged_source(conn, kb_id=kb_id, account_id=world.alice.id, document_id=staged["document_id"], client_id="antigravity")
        conn.commit()
    finally:
        conn.close()

    payload = _valid_ce_payload(
        entities=[
            {"name": "ContainerStack", "type": "Tool", "worldview": "real", "aliases": [], "observations": ["Stack"]},
            {"name": "Docker Engine", "type": "Tool", "worldview": "real", "aliases": [], "observations": ["Engine"]},
        ],
        relations=[{"source": "ContainerStack", "target": "Docker Engine", "type": "part_of", "worldview": "real"}],
    )
    dry_res = ce.submit_client_extraction(world.settings.db_file, kb_id=kb_id, account_id=world.alice.id, document_id=staged["document_id"], claim_token=claim["claim_token"], expected_content_hash=claim["content_hash"], payload=payload, kb_settings=world.settings, root_settings=world.settings, dry_run=True)
    commit_res = ce.submit_client_extraction(world.settings.db_file, kb_id=kb_id, account_id=world.alice.id, document_id=staged["document_id"], claim_token=claim["claim_token"], expected_content_hash=claim["content_hash"], payload=payload, kb_settings=world.settings, root_settings=world.settings, dry_run=False)
    # EXTRACTION_PATH_PARITY_DESIGN.md Section 14 (`PP2` verification 1): the relation gates predict that "Docker Engine" is the stored "Docker" (an alias, KB-wide name lookup), thus the dry run and the commit validation refuse the cycle as before `PP2`.
    assert dry_res["ok"] is False and commit_res["ok"] is False
    assert any(e["code"] == "tbox_cycle_detected" for e in dry_res["errors"])
    assert any(e["code"] == "tbox_cycle_detected" for e in commit_res["errors"])
    check = dbm.connect_existing(world.settings.db_file, readonly=True)
    try:
        assert [tuple(r) for r in check.execute("SELECT source_id, target_id FROM relations WHERE kb_id=? AND type='part_of' AND origin='asserted'", (kb_id,))] == [("ent-docker", "ent-stack")]
    finally:
        check.close()


def _seed_and_stage_for_gate_prediction(world: SimpleNamespace, *, entities: list[Entity], relations: list[Relation], text: str, title: str) -> tuple[str, str, str]:
    """Store a seed document with the given graph rows in the personal knowledge base of Alice, then stage and claim a new source. Return (document id, claim token, content hash)."""
    kb_id = world.alice_kb.id
    conn = dbm.connect_existing(world.settings.db_file)
    try:
        seed_doc = Document(id=f"doc-gate-seed-{title}", url=f"https://example.com/gate-seed/{title}", title=f"Seed {title}", raw_text="Seed graph.")
        dbm.insert_document(conn, seed_doc, kb_id=kb_id)
        for ent in entities:
            dbm.upsert_entity(conn, ent.model_copy(update={"sources": [seed_doc.id]}), kb_id=kb_id)
        for rel in relations:
            dbm.upsert_relation(conn, rel.model_copy(update={"sources": [seed_doc.id]}), kb_id=kb_id)
        staged = ce.stage_source(conn, kb_id=kb_id, account_id=world.alice.id, url_or_text=text, title=title, settings=world.settings)
        claim = ce.claim_staged_source(conn, kb_id=kb_id, account_id=world.alice.id, document_id=staged["document_id"], client_id="antigravity")
        conn.commit()
    finally:
        conn.close()
    return staged["document_id"], claim["claim_token"], claim["content_hash"]


def _dry_run_and_commit(world: SimpleNamespace, doc_id: str, token: str, content_hash: str, payload: dict) -> tuple[dict, dict]:
    results = [ce.submit_client_extraction(world.settings.db_file, kb_id=world.alice_kb.id, account_id=world.alice.id, document_id=doc_id, claim_token=token, expected_content_hash=content_hash, payload=payload, kb_settings=world.settings, root_settings=world.settings, dry_run=dry_run) for dry_run in (True, False)]
    return results[0], results[1]


def _assert_nothing_committed(world: SimpleNamespace, doc_id: str, relation_count: int) -> None:
    check = dbm.connect_existing(world.settings.db_file, readonly=True)
    try:
        assert check.execute("SELECT extraction_status FROM documents WHERE id=?", (doc_id,)).fetchone()[0] == "pending"
        assert check.execute("SELECT COUNT(*) FROM relations WHERE kb_id=? AND origin='asserted'", (world.alice_kb.id,)).fetchone()[0] == relation_count
    finally:
        check.close()


def test_gate_prediction_refuses_cross_document_cycle_in_dry_run_and_commit(tmp_path: Path) -> None:
    """EXTRACTION_PATH_PARITY_DESIGN.md Section 14 (`PP2` verification 1): a payload names entities of an earlier document by name only. The relation gates predict the stored entities with the KB-wide name lookup and refuse the back edge of a stored part_of chain, as before `PP2` (e2e T2-F7-01)."""
    world = _setup_world(tmp_path)
    chain = [Entity(id=f"ent-cyc{n}", type="Tool", name=f"Cyc{n}") for n in (1, 2, 3)]
    edges = [Relation(id="rel-cyc12", type="part_of", source_id="ent-cyc1", target_id="ent-cyc2"), Relation(id="rel-cyc23", type="part_of", source_id="ent-cyc2", target_id="ent-cyc3")]
    doc_id, token, content_hash = _seed_and_stage_for_gate_prediction(world, entities=chain, relations=edges, text="Cyc3 part_of Cyc1.", title="CycleBackEdge")
    payload = _valid_ce_payload(entities=[{"name": "Cyc3", "type": "Tool", "worldview": "real", "aliases": [], "observations": ["Node 3."]}, {"name": "Cyc1", "type": "Tool", "worldview": "real", "aliases": [], "observations": ["Node 1."]}], relations=[{"source": "Cyc3", "target": "Cyc1", "type": "part_of", "worldview": "real"}])
    dry_res, commit_res = _dry_run_and_commit(world, doc_id, token, content_hash, payload)
    for res in (dry_res, commit_res):
        assert res["ok"] is False and res["error"] == "validation_failed"
        assert [(e["field"], e["code"]) for e in res["errors"]] == [("relations[0]", "tbox_cycle_detected")]
    _assert_nothing_committed(world, doc_id, relation_count=2)


def test_gate_prediction_refuses_cross_document_cycle_that_the_commit_drops_as_domain_violation(tmp_path: Path) -> None:
    """EXTRACTION_PATH_PARITY_DESIGN.md Section 14 (`PP2` verification 1), e2e T2-F7-02: the stored SubA is a Tool; the payload gives SubA the type Concept. After the merge into the stored Tool, the commit store would drop `SubB improves SubA` if out of domain. The relation gates predict the stored SubA with the payload type and refuse the cycle with `derived_from` in dry run and commit validation."""
    world = _setup_world(tmp_path)
    stored = [Entity(id="ent-suba", type="Tool", name="SubA"), Entity(id="ent-subb", type="Framework", name="SubB")]
    doc_id, token, content_hash = _seed_and_stage_for_gate_prediction(world, entities=stored, relations=[Relation(id="rel-suba-subb", type="derived_from", source_id="ent-suba", target_id="ent-subb")], text="SubB improves SubA.", title="SubPropertyCycle")
    payload = _valid_ce_payload(entities=[{"name": "SubB", "type": "Framework", "worldview": "real", "aliases": [], "observations": ["Framework SubB."]}, {"name": "SubA", "type": "Concept", "worldview": "real", "aliases": [], "observations": ["Concept SubA."]}], relations=[{"source": "SubB", "target": "SubA", "type": "improves", "worldview": "real"}])
    dry_res, commit_res = _dry_run_and_commit(world, doc_id, token, content_hash, payload)
    for res in (dry_res, commit_res):
        assert res["ok"] is False and res["error"] == "validation_failed"
        assert [(e["field"], e["code"]) for e in res["errors"]] == [("relations[0]", "tbox_cycle_detected")]
    _assert_nothing_committed(world, doc_id, relation_count=1)


def test_gate_prediction_keeps_the_domain_violation_of_the_plan(tmp_path: Path) -> None:
    """EXTRACTION_PATH_PARITY_DESIGN.md Section 14 (`PP2` fix audit, B1): the prediction only adds errors. The typed lookup predicts the source as the stored Tool "Orion", which fits the domain of `implements`, but the payload entity "Orion" is a Person and the store plan drops the relation (`D3`). The dry run and the commit validation keep `tbox_domain_violation` (`PO7` (a)), thus the dry run does not accept a relation that the commit would drop."""
    world = _setup_world(tmp_path)
    doc_id, token, content_hash = _seed_and_stage_for_gate_prediction(world, entities=[Entity(id="ent-orion", type="Tool", name="Orion")], relations=[], text="Orion implements OSpec.", title="DomainViolation")
    payload = _valid_ce_payload(entities=[{"name": "Orion", "type": "Person", "worldview": "real", "aliases": [], "observations": ["Engineer."]}, {"name": "OSpec", "type": "Framework", "worldview": "real", "aliases": [], "observations": ["Spec."]}], relations=[{"source": "Orion", "target": "OSpec", "type": "implements", "worldview": "real"}])
    dry_res, commit_res = _dry_run_and_commit(world, doc_id, token, content_hash, payload)
    for res in (dry_res, commit_res):
        assert res["ok"] is False and res["error"] == "validation_failed"
        assert [(e["field"], e["code"]) for e in res["errors"]] == [("relations[0]", "tbox_domain_violation")]
    _assert_nothing_committed(world, doc_id, relation_count=0)


def test_gate_prediction_keeps_the_domain_check_of_a_proposed_relation_type(tmp_path: Path) -> None:
    """EXTRACTION_PATH_PARITY_DESIGN.md Section 14 (`PP2` fix re-audit): a seed relation type with `proposed_type` gets the plan verdict `store_provisional`, and the agent dry run keeps the domain/range gate for it (`PO7` (a), `D3`). The prediction picks the stored Tool "Orion", which fits the domain of `implements`, but the payload Person "Orion" does not; the gate keeps `tbox_domain_violation`."""
    world = _setup_world(tmp_path)
    doc_id, token, content_hash = _seed_and_stage_for_gate_prediction(world, entities=[Entity(id="ent-orion", type="Tool", name="Orion")], relations=[], text="Orion specifies OSpec.", title="ProposedDomainViolation")
    payload = _valid_ce_payload(entities=[{"name": "Orion", "type": "Person", "worldview": "real", "aliases": [], "observations": ["Engineer."]}, {"name": "OSpec", "type": "Framework", "worldview": "real", "aliases": [], "observations": ["Spec."]}], relations=[{"source": "Orion", "target": "OSpec", "type": "implements", "worldview": "real", "proposed_type": "specifies"}])
    dry_res, commit_res = _dry_run_and_commit(world, doc_id, token, content_hash, payload)
    for res in (dry_res, commit_res):
        assert res["ok"] is False and res["error"] == "validation_failed"
        assert [(e["field"], e["code"]) for e in res["errors"]] == [("relations[0]", "tbox_domain_violation")]
    _assert_nothing_committed(world, doc_id, relation_count=0)


def test_gate_prediction_keeps_dangling_endpoint_for_a_name_of_a_stored_entity_only(tmp_path: Path) -> None:
    """EXTRACTION_PATH_PARITY_DESIGN.md `D15` and Section 14 (`PP2` verification 1): the prediction does not make a relation acceptable that the store cannot write. A relation endpoint that matches only a stored entity (no payload entity, no `target_id`) stays `dangling_relation_endpoint`; before `PP2` the KB-wide name lookup accepted it."""
    world = _setup_world(tmp_path)
    doc_id, token, content_hash = _seed_and_stage_for_gate_prediction(world, entities=[Entity(id="ent-kube", type="Tool", name="Kubernetes")], relations=[], text="Helm is part of Kubernetes.", title="KbOnlyEndpoint")
    payload = _valid_ce_payload(entities=[{"name": "Helm", "type": "Tool", "worldview": "real", "aliases": [], "observations": ["Package manager."]}], relations=[{"source": "Helm", "target": "Kubernetes", "type": "part_of", "worldview": "real"}])
    dry_res, commit_res = _dry_run_and_commit(world, doc_id, token, content_hash, payload)
    for res in (dry_res, commit_res):
        assert res["ok"] is False and res["error"] == "validation_failed"
        assert [(e["field"], e["code"]) for e in res["errors"]] == [("relations[0].target", "dangling_relation_endpoint")]
    _assert_nothing_committed(world, doc_id, relation_count=0)


def test_tier5_bidirectional_cross_link_creates_single_active_proposition_per_direction() -> None:
    conn = _mem_conn()
    vstore = VectorStore(conn, "brute", kb_id=1)

    class _BidirCrossProvider(MockProvider):
        def embed(self, text: str, **kwargs) -> list[float]:
            if "seedtool" in text.lower():
                return [1.0, 0.0]
            return [0.82, 0.57236]

        def extract(self, doc: Document, ontology_block: str | None = None, **kwargs) -> ExtractionResult:
            if doc.id == "doc-seed-bd":
                return ExtractionResult(
                    summary="SeedTool exists.",
                    entities=[ExtractedEntity(name="SeedTool", type="Tool", observations=["Seed obs"])],
                    relations=[],
                    raw_response=json.dumps({"entities": [{"name": "SeedTool", "type": "Tool", "observations": ["Seed obs"]}]}),
                    model="mock-bidir",
                    prompt_version="v1",
                )
            return ExtractionResult(
                summary="NewTool works alongside SeedTool.",
                entities=[ExtractedEntity(name="NewTool", type="Tool", observations=["New tool obs"])],
                relations=[],
                raw_response=json.dumps({"entities": [{"name": "NewTool", "type": "Tool", "observations": ["New tool obs"]}]}),
                model="mock-bidir",
                prompt_version="v1",
            )

        def judge_same_entity(self, mc: MergeCandidate, **kwargs) -> bool:
            return False

        def judge_relationship(self, rc: RelationCandidate, **kwargs) -> RelationJudgement:
            return RelationJudgement(has_relation=True, relation_type="integrates_with", direction="bidirectional", confidence=0.92, reason="Mutual integration")

    try:
        provider = _BidirCrossProvider()
        seed_doc = Document(id="doc-seed-bd", url="https://example.com/bd0", title="SeedBD", raw_text="SeedTool exists.", content_hash="hbd0")
        rep1 = ingest("x", conn=conn, provider=provider, vstore=vstore, prefetched=seed_doc, kb_id=1)
        assert rep1.error is None and rep1.entities_created == 1

        new_doc = Document(id="doc-new-bd", url="https://example.com/bd1", title="NewBD", raw_text="NewTool and SeedTool integrate.", content_hash="hbd1")
        rep2 = ingest("x", conn=conn, provider=provider, vstore=vstore, prefetched=new_doc, kb_id=1)
        assert rep2.error is None
        assert rep2.cross_relations_added == 1

        seed_ent = dbm.find_entities_by_name_or_alias(conn, "seedtool", kb_id=1)[0]
        new_ent = dbm.find_entities_by_name_or_alias(conn, "newtool", kb_id=1)[0]
        active = conn.execute("SELECT subject_entity_id, predicate, object_entity_id, origin, rule_id FROM propositions WHERE kb_id = 1 AND predicate = 'integrates_with' AND superseded_at IS NULL ORDER BY subject_entity_id, object_entity_id").fetchall()
        pairs = [(str(r["subject_entity_id"]), str(r["predicate"]), str(r["object_entity_id"]), str(r["origin"]), r["rule_id"]) for r in active]
        expected = sorted([
            (new_ent.id, "integrates_with", seed_ent.id, "cross_linked", None),
            (seed_ent.id, "integrates_with", new_ent.id, "cross_linked", None),
        ])
        assert pairs == expected
    finally:
        conn.close()


def test_tier5_upsert_relation_preserves_cross_linked_origin_over_rule_inferred() -> None:
    conn = _mem_conn()
    try:
        d1 = Document(id="doc-f8-1", url="https://example.com/f8-1", title="F8 1", raw_text="EA integrates with EB in 2020.")
        d2 = Document(id="doc-f8-2", url="https://example.com/f8-2", title="F8 2", raw_text="EB integrates with EA in 2022.")
        dbm.insert_document(conn, d1, kb_id=1)
        dbm.insert_document(conn, d2, kb_id=1)
        dbm.upsert_entity(conn, Entity(id="ea", type="Tool", name="EA", sources=[d1.id, d2.id]), kb_id=1)
        dbm.upsert_entity(conn, Entity(id="eb", type="Tool", name="EB", sources=[d1.id, d2.id]), kb_id=1)

        g = GraphStore(conn, kb_id=1)
        assert g.add_edge("ea", "eb", "integrates_with", origin="cross_linked", sources=[d1.id], valid_from="2020-01-01", valid_to="2021-01-01", evidence=[{"document_id": d1.id, "quote": "EA integrates with EB in 2020.", "span_start": 0, "span_end": 30}]) is not None
        dbm.upsert_relation(conn, Relation(id="rel-eb-ea", type="integrates_with", source_id="eb", target_id="ea", sources=[d2.id], confidence=0.9), kb_id=1, origin="asserted", valid_from="2022-01-01", valid_to="2023-01-01", evidence=[{"document_id": d2.id, "quote": "EB integrates with EA in 2022.", "span_start": 0, "span_end": 30}])
        assert tbox_inference.materialize_symmetry_for_edge(conn, kb_id=1, source_id="eb", target_id="ea", rel_type="integrates_with", confidence=0.9, valid_from="2022-01-01", valid_to="2023-01-01", sources=[d2.id], commit=False) is True

        rel_ab = conn.execute("SELECT origin, rule_id, valid_from, valid_to FROM relations WHERE kb_id = 1 AND source_id = 'ea' AND target_id = 'eb' AND type = 'integrates_with'").fetchone()
        assert rel_ab is not None
        assert rel_ab["origin"] == "cross_linked"
        assert rel_ab["rule_id"] is None
        assert rel_ab["valid_from"] == "2020-01-01T00:00:00Z"
        assert rel_ab["valid_to"] == "2023-01-01T00:00:00Z"

        props_ab = conn.execute("SELECT origin, rule_id, valid_from, valid_to FROM propositions WHERE kb_id = 1 AND subject_entity_id = 'ea' AND object_entity_id = 'eb' AND predicate = 'integrates_with' AND superseded_at IS NULL ORDER BY valid_from ASC").fetchall()
        assert [(r["origin"], r["rule_id"], r["valid_from"], r["valid_to"]) for r in props_ab] == [
            ("cross_linked", None, "2020-01-01T00:00:00Z", "2021-01-01T00:00:00Z"),
            ("rule_inferred", "RULE_SYMMETRY", "2022-01-01T00:00:00Z", "2023-01-01T00:00:00Z"),
        ]

        dbm.rollback_document_graph_contributions(conn, [d2.id], prune_orphans=True, kb_id=1)
        rel_ab_after = conn.execute("SELECT origin, rule_id, valid_from, valid_to FROM relations WHERE kb_id = 1 AND source_id = 'ea' AND target_id = 'eb' AND type = 'integrates_with'").fetchone()
        assert rel_ab_after is not None
        assert rel_ab_after["origin"] == "cross_linked"
        assert rel_ab_after["rule_id"] is None
        assert rel_ab_after["valid_from"] == "2020-01-01T00:00:00Z"
        assert rel_ab_after["valid_to"] == "2021-01-01T00:00:00Z"
        props_ab_after = conn.execute("SELECT origin, rule_id, valid_from, valid_to FROM propositions WHERE kb_id = 1 AND subject_entity_id = 'ea' AND object_entity_id = 'eb' AND predicate = 'integrates_with' AND superseded_at IS NULL").fetchall()
        assert [(r["origin"], r["rule_id"], r["valid_from"], r["valid_to"]) for r in props_ab_after] == [
            ("cross_linked", None, "2020-01-01T00:00:00Z", "2021-01-01T00:00:00Z"),
        ]
    finally:
        conn.close()


@pytest.mark.parametrize("cleanup_mode", ["purge_heal", "purge_noheal", "heal_graph"])
def test_tier5_cleanup_resyncs_surviving_relation_temporal_bounds_and_origin(tmp_path: Path, cleanup_mode: str) -> None:
    conn = _mem_conn()
    data_dir = tmp_path / "data"
    try:
        d1 = Document(id=f"doc-f10-{cleanup_mode}-1", url=f"https://example.com/f10-{cleanup_mode}-1", title="F10 1", raw_text="EA integrates with EB in 2020.")
        d2 = Document(id=f"doc-f10-{cleanup_mode}-2", url=f"https://example.com/f10-{cleanup_mode}-2", title="F10 2", raw_text="EB integrates with EA in 2022.")
        dbm.insert_document(conn, d1, kb_id=1)
        dbm.insert_document(conn, d2, kb_id=1)
        dbm.upsert_entity(conn, Entity(id="ea", type="Tool", name="EA", sources=[d1.id, d2.id]), kb_id=1)
        dbm.upsert_entity(conn, Entity(id="eb", type="Tool", name="EB", sources=[d1.id, d2.id]), kb_id=1)

        g = GraphStore(conn, kb_id=1)
        assert g.add_edge("ea", "eb", "integrates_with", origin="cross_linked", sources=[d1.id], valid_from="2020-01-01", valid_to="2021-01-01", evidence=[{"document_id": d1.id, "quote": "EA integrates with EB in 2020.", "span_start": 0, "span_end": 30}]) is not None
        dbm.upsert_relation(conn, Relation(id="rel-eb-ea", type="integrates_with", source_id="eb", target_id="ea", sources=[d2.id], confidence=0.9), kb_id=1, origin="asserted", valid_from="2022-01-01", valid_to="2023-01-01", evidence=[{"document_id": d2.id, "quote": "EB integrates with EA in 2022.", "span_start": 0, "span_end": 30}])
        assert tbox_inference.materialize_symmetry_for_edge(conn, kb_id=1, source_id="eb", target_id="ea", rel_type="integrates_with", confidence=0.9, valid_from="2022-01-01", valid_to="2023-01-01", sources=[d2.id], commit=False) is True
        conn.commit()

        if cleanup_mode == "purge_heal":
            dbm.purge_document_cascade(conn, data_dir, [d2.id], kb_id=1, heal=True, vacuum=False)
        elif cleanup_mode == "purge_noheal":
            dbm.purge_document_cascade(conn, data_dir, [d2.id], kb_id=1, heal=False, vacuum=False)
        else:
            conn.execute("DELETE FROM documents WHERE id = ?", (d2.id,))
            conn.commit()
            dbm.heal_graph(conn, kb_id=1)

        rel_ab = conn.execute("SELECT origin, rule_id, valid_from, valid_to FROM relations WHERE kb_id = 1 AND source_id = 'ea' AND target_id = 'eb' AND type = 'integrates_with'").fetchone()
        assert rel_ab is not None
        assert (rel_ab["origin"], rel_ab["rule_id"], rel_ab["valid_from"], rel_ab["valid_to"]) == ("cross_linked", None, "2020-01-01T00:00:00Z", "2021-01-01T00:00:00Z")

        # Rolling back d1 (leaving only d2's RULE_SYMMETRY in a fresh pair) downgrades relation origin to rule_inferred and preserves [2022, 2023).
        if cleanup_mode == "purge_noheal":
            d3 = Document(id="doc-f10-3", url="https://example.com/f10-3", title="F10 3", raw_text="EC integrates with ED in 2020.")
            d4 = Document(id="doc-f10-4", url="https://example.com/f10-4", title="F10 4", raw_text="ED integrates with EC in 2022.")
            dbm.insert_document(conn, d3, kb_id=1)
            dbm.insert_document(conn, d4, kb_id=1)
            dbm.upsert_entity(conn, Entity(id="ec", type="Tool", name="EC", sources=[d3.id, d4.id]), kb_id=1)
            dbm.upsert_entity(conn, Entity(id="ed", type="Tool", name="ED", sources=[d3.id, d4.id]), kb_id=1)
            dbm.upsert_relation(conn, Relation(id="rel-cd-d3", type="integrates_with", source_id="ec", target_id="ed", sources=[d3.id]), kb_id=1, origin="asserted", valid_from="2020-01-01", valid_to="2021-01-01", evidence=[{"document_id": d3.id, "quote": "EC integrates with ED"}])
            dbm.upsert_relation(conn, Relation(id="rel-dc-d4", type="integrates_with", source_id="ed", target_id="ec", sources=[d4.id]), kb_id=1, origin="asserted", valid_from="2022-01-01", valid_to="2023-01-01", evidence=[{"document_id": d4.id, "quote": "ED integrates with EC"}])
            assert tbox_inference.materialize_symmetry_for_edge(conn, kb_id=1, source_id="ed", target_id="ec", rel_type="integrates_with", valid_from="2022-01-01", valid_to="2023-01-01", sources=[d4.id], commit=False) is True
            conn.commit()
            dbm.rollback_document_graph_contributions(conn, [d3.id], prune_orphans=True, kb_id=1)
            rel_cd = conn.execute("SELECT origin, rule_id, valid_from, valid_to FROM relations WHERE kb_id = 1 AND source_id = 'ec' AND target_id = 'ed' AND type = 'integrates_with'").fetchone()
            assert rel_cd is not None
            assert (rel_cd["origin"], rel_cd["rule_id"], rel_cd["valid_from"], rel_cd["valid_to"]) == ("rule_inferred", "RULE_SYMMETRY", "2022-01-01T00:00:00Z", "2023-01-01T00:00:00Z")
    finally:
        conn.close()


def test_validate_edge_for_commit_intra_payload_disjoint_relation() -> None:
    conn = _mem_conn()
    try:
        d1 = Document(id="doc-disj-1", url="https://example.com/disj1", title="Disj1", raw_text="Disjoint test")
        dbm.insert_document(conn, d1, kb_id=1)
        dbm.upsert_entity(conn, Entity(id="tool_a", type="Tool", name="ToolA", sources=[d1.id]), kb_id=1)
        dbm.upsert_entity(conn, Entity(id="org_a", type="Org", name="OrgA", sources=[d1.id]), kb_id=1)

        # Persisted DB edge from another document must NOT block validate_edge_for_commit (cross-doc conflict stays detectable).
        dbm.upsert_relation(conn, Relation(id="r-db-auth", type="authored_by", source_id="tool_a", target_id="org_a", sources=[d1.id]), kb_id=1, valid_from="2024-01-01", valid_to="2025-01-01")
        ev_db_ok = tbox_inference.validate_edge_for_commit(conn, kb_id=1, source_id="tool_a", target_id="org_a", rel_type="part_of", source_type="Tool", target_type="Org", valid_from="2024-01-01", valid_to="2025-01-01")
        assert ev_db_ok.ok is True and ev_db_ok.canonical_type == "part_of"

        # Intra-payload disjoint conflict (3-tuple untimed and 5-tuple overlapping) raises TBoxDisjointRelationError.
        with pytest.raises(tbox_inference.TBoxDisjointRelationError) as exc_info:
            tbox_inference.validate_edge_for_commit(conn, kb_id=1, source_id="tool_a", target_id="org_a", rel_type="part_of", source_type="Tool", target_type="Org", extra_edges=[("tool_a", "org_a", "authored_by")])
        assert exc_info.value.code == "tbox_disjoint_relation"
        assert exc_info.value.status_code == 422

        with pytest.raises(tbox_inference.TBoxDisjointRelationError):
            tbox_inference.validate_edge_for_commit(
                conn,
                kb_id=1,
                source_id="tool_a",
                target_id="org_a",
                rel_type="authored_by",
                source_type="Tool",
                target_type="Org",
                valid_from="2024-06-01",
                valid_to="2025-06-01",
                extra_edges=[("tool_a", "org_a", "part_of", "2024-01-01", "2025-01-01")],
            )

        # Non-overlapping intervals and reversed endpoint order are allowed.
        assert tbox_inference.validate_edge_for_commit(
            conn,
            kb_id=1,
            source_id="tool_a",
            target_id="org_a",
            rel_type="authored_by",
            source_type="Tool",
            target_type="Org",
            valid_from="2025-01-01",
            valid_to="2026-01-01",
            extra_edges=[("tool_a", "org_a", "part_of", "2024-01-01", "2025-01-01")],
        ).ok is True
        assert tbox_inference.validate_edge_for_commit(
            conn,
            kb_id=1,
            source_id="tool_a",
            target_id="org_a",
            rel_type="part_of",
            source_type="Tool",
            target_type="Org",
            extra_edges=[("org_a", "tool_a", "authored_by")],
        ).ok is True
    finally:
        conn.close()


def test_migrate_legacy_relations_dry_run_apply_and_idempotence() -> None:
    conn = _mem_conn()
    try:
        d1 = Document(id="doc-mig-1", url="https://example.com/mig1", title="Mig1", raw_text="Alice part_of Acme")
        d2 = Document(id="doc-mig-2", url="https://example.com/mig2", title="Mig2", raw_text="Bob part_of Acme")
        dbm.insert_document(conn, d1, kb_id=1)
        dbm.insert_document(conn, d2, kb_id=1)
        dbm.upsert_entity(conn, Entity(id="alice", type="Person", name="Alice", sources=[d1.id]), kb_id=1)
        dbm.upsert_entity(conn, Entity(id="bob", type="Person", name="Bob", sources=[d2.id]), kb_id=1)
        dbm.upsert_entity(conn, Entity(id="acme", type="Org", name="Acme", sources=[d1.id, d2.id]), kb_id=1)
        dbm.upsert_entity(conn, Entity(id="holdco", type="Org", name="HoldCo", sources=[d1.id]), kb_id=1)

        # Active asserted part_of (Person -> Org) with evidence and human_curated worldview.
        dbm.upsert_relation(conn, Relation(id="r-alice-po", type="part_of", source_id="alice", target_id="acme", sources=[d1.id], confidence=0.85), kb_id=1, origin="asserted", valid_from="2023-01-01", valid_to="2024-01-01", evidence=[{"document_id": d1.id, "quote": "Alice part_of Acme", "span_start": 0, "span_end": 18}], worldview="real", worldview_source="human_curated")
        # Active cross_linked part_of (Person -> Org) with another provisional part_of on the same triple (so part_of relation row stays active).
        dbm.upsert_relation(conn, Relation(id="r-bob-po", type="part_of", source_id="bob", target_id="acme", sources=[d2.id], confidence=0.75), kb_id=1, origin="cross_linked", evidence=[{"document_id": d2.id, "quote": "Bob part_of Acme"}], worldview="real", worldview_source="extracted")
        p_bob_prov = dbm.upsert_proposition(conn, kb_id=1, subject_entity_id="bob", predicate="part_of", object_entity_id="acme", origin="asserted", provisional=True, confidence=0.5)
        # Pre-existing invalid RULE_TRANSITIVE_2HOP Person -> Org part_of proposition.
        p_bad_trans = dbm.upsert_proposition(conn, kb_id=1, subject_entity_id="alice", predicate="part_of", object_entity_id="holdco", origin="rule_inferred", rule_id="RULE_TRANSITIVE_2HOP", confidence=0.6)
        dbm.upsert_relation(conn, Relation(id="r-alice-holdco", type="part_of", source_id="alice", target_id="holdco", sources=[d1.id], confidence=0.6), kb_id=1, origin="rule_inferred", rule_id="RULE_TRANSITIVE_2HOP")
        # Valid Org -> Org part_of must NOT be migrated.
        dbm.upsert_relation(conn, Relation(id="r-acme-holdco", type="part_of", source_id="acme", target_id="holdco", sources=[d1.id]), kb_id=1, origin="asserted")
        conn.commit()

        # Pre-reconcile flags the Person -> Org part_of schema mismatches.
        pre_rep = tbox_inference.reconcile_kb(conn, kb_id=1, dry_run=True, migrate_legacy=False)
        assert pre_rep.legacy_migrated == 0
        assert any(g["category"] == "schema_mismatch" and g["witness"]["pattern"]["predicate"] == "part_of" for g in pre_rep.contradiction_groups)

        # Dry-run migrate_legacy previews exact post-migration counts without mutating DB.
        dry_rep = tbox_inference.reconcile_kb(conn, kb_id=1, dry_run=True, migrate_legacy=True)
        assert dry_rep.legacy_migrated == 2
        assert dry_rep.to_dict()["legacy_migrated"] == 2
        assert dry_rep.contradictions_found == 0
        assert conn.execute("SELECT COUNT(*) FROM propositions WHERE kb_id=1 AND predicate='member_of'").fetchone()[0] == 0
        assert conn.execute("SELECT superseded_at FROM propositions WHERE id=?", (p_bad_trans["id"],)).fetchone()[0] is None

        # Apply migration via reconcile_all_kbs(..., migrate_legacy=True).
        summary = tbox_inference.reconcile_all_kbs(conn, dry_run=False, migrate_legacy=True)
        assert summary.legacy_migrated == 2
        assert summary.to_dict()["legacy_migrated"] == 2
        kb1_rep = next(item for item in summary.per_kb if item["kb_id"] == 1)
        assert kb1_rep["contradictions_found"] == dry_rep.contradictions_found == 0

        # Verify member_of propositions, preserved metadata, and copied evidence.
        alice_mem = conn.execute("SELECT * FROM propositions WHERE kb_id=1 AND subject_entity_id='alice' AND predicate='member_of' AND object_entity_id='acme' AND superseded_at IS NULL").fetchone()
        assert alice_mem is not None
        assert (alice_mem["origin"], alice_mem["valid_from"], alice_mem["valid_to"], alice_mem["worldview"], alice_mem["worldview_source"]) == ("asserted", "2023-01-01T00:00:00Z", "2024-01-01T00:00:00Z", "real", "human_curated")
        assert alice_mem["confidence"] == pytest.approx(0.85)
        alice_ev = conn.execute("SELECT document_id, quote, span_start, span_end FROM proposition_evidence WHERE proposition_id=?", (alice_mem["id"],)).fetchall()
        assert [(r["document_id"], r["quote"], r["span_start"], r["span_end"]) for r in alice_ev] == [(d1.id, "Alice part_of Acme", 0, 18)]

        bob_mem = conn.execute("SELECT * FROM propositions WHERE kb_id=1 AND subject_entity_id='bob' AND predicate='member_of' AND object_entity_id='acme' AND superseded_at IS NULL").fetchone()
        assert bob_mem is not None and bob_mem["origin"] == "cross_linked"

        # Original part_of propositions and bad transitive proposition are superseded; provisional bob part_of & Org->Org remain active.
        alice_old = conn.execute("SELECT superseded_at, contradiction_group_id FROM propositions WHERE kb_id=1 AND subject_entity_id='alice' AND predicate='part_of' AND object_entity_id='acme'").fetchone()
        assert alice_old["superseded_at"] is not None and alice_old["contradiction_group_id"] is None
        assert conn.execute("SELECT superseded_at FROM propositions WHERE id=?", (p_bad_trans["id"],)).fetchone()[0] is not None
        assert conn.execute("SELECT superseded_at FROM propositions WHERE id=?", (p_bob_prov["id"],)).fetchone()[0] is None
        assert conn.execute("SELECT superseded_at FROM propositions WHERE kb_id=1 AND subject_entity_id='acme' AND predicate='part_of' AND object_entity_id='holdco'").fetchone()[0] is None

        # Relations sync: member_of active with merged sources; alice part_of superseded; bob part_of stays active due to provisional prop; alice->holdco superseded.
        assert json.loads(conn.execute("SELECT sources FROM relations WHERE kb_id=1 AND type='member_of' AND source_id='alice' AND target_id='acme'").fetchone()[0]) == [d1.id]
        assert conn.execute("SELECT superseded_at FROM relations WHERE kb_id=1 AND type='part_of' AND source_id='alice' AND target_id='acme'").fetchone()[0] is not None
        assert conn.execute("SELECT superseded_at FROM relations WHERE kb_id=1 AND type='part_of' AND source_id='bob' AND target_id='acme'").fetchone()[0] is None
        assert conn.execute("SELECT superseded_at FROM relations WHERE kb_id=1 AND type='part_of' AND source_id='alice' AND target_id='holdco'").fetchone()[0] is not None

        # Idempotent on repeat run (after any provisional transitive Person -> Org cleanup).
        repeat_count, repeat_virt, _ = tbox_inference.migrate_legacy_relations(conn, kb_id=1, dry_run=False, commit=True)
        assert (repeat_count, repeat_virt) == (0, [])
        assert tbox_inference.migrate_legacy_relations(conn, kb_id=1, dry_run=False, commit=True) == (0, [], set())
    finally:
        conn.close()


def test_reconcile_symmetry_and_transitive_guards_and_stale_pruning(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _mem_conn()
    try:
        custom_rels = dict(RELATIONS)
        custom_rels["sym_asym_dom"] = RelationDef(name="sym_asym_dom", parent="related_to", domain_types=frozenset({"Tool"}), range_types=frozenset({"Org"}), symmetric=True, materialize_symmetry=True)
        custom_rels["chain_rel"] = RelationDef(name="chain_rel", parent="related_to", domain_types=frozenset({"Tool", "Org"}), range_types=frozenset({"Org", "Place"}), transitive=True, disjoint_with=frozenset({"blocks_rel"}))
        custom_rels["blocks_rel"] = RelationDef(name="blocks_rel", parent="related_to", domain_types=frozenset({"Thing"}), range_types=frozenset({"Thing"}), disjoint_with=frozenset({"chain_rel"}))
        custom_tbox = TBoxRegistry(CLASSES, custom_rels)
        monkeypatch.setattr(tbox_inference, "get_tbox", lambda: custom_tbox)

        d1 = Document(id="doc-grd-1", url="https://example.com/grd1", title="Grd1", raw_text="Guard test")
        dbm.insert_document(conn, d1, kb_id=1)
        for eid, etype in (("t1", "Tool"), ("o1", "Org"), ("o2", "Org"), ("p1", "Place"), ("t2", "Tool"), ("t3", "Tool"), ("bad_p", "Person"), ("t_src", "Tool"), ("t_mid", "Tool"), ("t_dst", "Tool"), ("t_ok", "Tool"), ("t_ok2", "Tool"), ("t_orp", "Tool"), ("t_orp2", "Tool")):
            dbm.upsert_entity(conn, Entity(id=eid, type=etype, name=eid, sources=[d1.id]), kb_id=1)

        # 1. Symmetry guard: non-provisional Tool -> Org skips mirror Org -> Tool (Org not in domain); provisional edge still mirrors.
        dbm.upsert_relation(conn, Relation(id="r-sym-np", type="sym_asym_dom", source_id="t1", target_id="o1", sources=[d1.id], provisional=False), kb_id=1)
        dbm.upsert_relation(conn, Relation(id="r-sym-pr", type="sym_asym_dom", source_id="t2", target_id="o2", sources=[d1.id], provisional=True), kb_id=1)

        # 2. Transitive schema guard: non-provisional invalid base edge bad_p(Person) -> o1(Org) does not derive bad_p -> p1 via chain_rel.
        dbm.upsert_relation(conn, Relation(id="r-inv-base", type="chain_rel", source_id="bad_p", target_id="o1", sources=[d1.id], provisional=False), kb_id=1)
        dbm.upsert_relation(conn, Relation(id="r-ok-bc", type="chain_rel", source_id="o1", target_id="p1", sources=[d1.id], provisional=False), kb_id=1)

        # 3. Transitive disjoint guard: t_src -> t_mid -> t_dst on part_of, blocked by asserted authored_by (disjoint with part_of) in matching worldview & overlapping interval.
        dbm.upsert_relation(conn, Relation(id="r-disj-ab", type="part_of", source_id="t_src", target_id="t_mid", sources=[d1.id]), kb_id=1, valid_from="2024-01-01", valid_to="2025-01-01", worldview="real")
        dbm.upsert_relation(conn, Relation(id="r-disj-bc", type="part_of", source_id="t_mid", target_id="t_dst", sources=[d1.id]), kb_id=1, valid_from="2024-01-01", valid_to="2025-01-01", worldview="real")
        dbm.upsert_relation(conn, Relation(id="r-disj-block", type="authored_by", source_id="t_src", target_id="t_dst", sources=[d1.id]), kb_id=1, valid_from="2024-06-01", valid_to="2025-06-01", worldview="real")

        # Pre-existing stale RULE_TRANSITIVE_2HOP propositions on (t_src, part_of, t_dst) and unwitnessed (t_orp, part_of, t_orp2).
        p_stale_disj = dbm.upsert_proposition(conn, kb_id=1, subject_entity_id="t_src", predicate="part_of", object_entity_id="t_dst", origin="rule_inferred", rule_id="RULE_TRANSITIVE_2HOP", valid_from="2024-01-01", valid_to="2025-01-01", worldview="real")
        p_stale_orphan = dbm.upsert_proposition(conn, kb_id=1, subject_entity_id="t_orp", predicate="part_of", object_entity_id="t_orp2", origin="rule_inferred", rule_id="RULE_TRANSITIVE_2HOP")
        dbm.upsert_relation(conn, Relation(id="r-stale-orphan", type="part_of", source_id="t_orp", target_id="t_orp2", sources=[d1.id]), kb_id=1, origin="rule_inferred", rule_id="RULE_TRANSITIVE_2HOP")

        # Disjoint conflict that differs only in worldview (fictional vs real) must NOT block fictional transitive derivation.
        dbm.upsert_relation(conn, Relation(id="r-wv-ab", type="part_of", source_id="t_ok", target_id="t_mid", sources=[d1.id]), kb_id=1, worldview="fictional")
        dbm.upsert_relation(conn, Relation(id="r-wv-bc", type="part_of", source_id="t_mid", target_id="t_ok2", sources=[d1.id]), kb_id=1, worldview="fictional")
        dbm.upsert_relation(conn, Relation(id="r-wv-block", type="authored_by", source_id="t_ok", target_id="t_ok2", sources=[d1.id]), kb_id=1, worldview="real")
        conn.commit()

        # Dry-run excludes stale transitive proposition from disjoint conflict detection preview.
        dry_rep = tbox_inference.reconcile_kb(conn, kb_id=1, dry_run=True, max_hops=2)
        assert not any(g["kind"] == "disjoint_relation" for g in dry_rep.contradiction_groups)
        assert dry_rep.symmetry_added == 1  # only provisional t2 -> o2 mirrors

        rep = tbox_inference.reconcile_kb(conn, kb_id=1, dry_run=False, max_hops=2)
        assert rep.symmetry_added == 1
        assert conn.execute("SELECT COUNT(*) FROM propositions WHERE kb_id=1 AND predicate='sym_asym_dom' AND subject_entity_id='o1' AND object_entity_id='t1'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM propositions WHERE kb_id=1 AND predicate='sym_asym_dom' AND subject_entity_id='o2' AND object_entity_id='t2' AND rule_id='RULE_SYMMETRY'").fetchone()[0] == 1
        # Invalid chain_rel base edge does not derive bad_p -> p1.
        assert conn.execute("SELECT COUNT(*) FROM propositions WHERE kb_id=1 AND predicate='chain_rel' AND subject_entity_id='bad_p' AND object_entity_id='p1'").fetchone()[0] == 0
        # Stale RULE_TRANSITIVE_2HOP propositions are superseded; unbacked relation row is superseded.
        assert conn.execute("SELECT superseded_at FROM propositions WHERE id=?", (p_stale_disj["id"],)).fetchone()[0] is not None
        assert conn.execute("SELECT superseded_at FROM propositions WHERE id=?", (p_stale_orphan["id"],)).fetchone()[0] is not None
        assert conn.execute("SELECT superseded_at FROM relations WHERE kb_id=1 AND type='part_of' AND source_id='t_orp' AND target_id='t_orp2'").fetchone()[0] is not None
        # Fictional derivation t_ok -> t_ok2 succeeds despite real authored_by edge.
        fict_trans = conn.execute("SELECT worldview, valid_from, valid_to FROM propositions WHERE kb_id=1 AND subject_entity_id='t_ok' AND predicate='part_of' AND object_entity_id='t_ok2' AND superseded_at IS NULL").fetchone()
        assert fict_trans is not None and fict_trans["worldview"] == "fictional"
        assert conn.execute("SELECT superseded_at FROM relations WHERE kb_id=1 AND type='part_of' AND source_id='t_ok' AND target_id='t_ok2'").fetchone()[0] is None
        # And the stale t_src -> t_dst relation has no active proposition backing it, so it is superseded.
        assert conn.execute("SELECT COUNT(*) FROM propositions WHERE kb_id=1 AND subject_entity_id='t_src' AND predicate='part_of' AND object_entity_id='t_dst' AND superseded_at IS NULL").fetchone()[0] == 0
        # No false disjoint conflict on t_src -> t_dst.
        assert not any(g["kind"] == "disjoint_relation" for g in rep.contradiction_groups)
    finally:
        conn.close()


def test_reconcile_stale_transitive_pruned_when_fewer_than_two_base_edges() -> None:
    conn = _mem_conn()
    try:
        d1 = Document(id="doc-prn-1", url="https://example.com/prn1", title="Prn1", raw_text="Prune test")
        dbm.insert_document(conn, d1, kb_id=1)
        for eid in ("pa", "pb"):
            dbm.upsert_entity(conn, Entity(id=eid, type="Tool", name=eid, sources=[d1.id]), kb_id=1)

        p_orphan = dbm.upsert_proposition(conn, kb_id=1, subject_entity_id="pa", predicate="derived_from", object_entity_id="pb", origin="rule_inferred", rule_id="RULE_TRANSITIVE_2HOP")
        dbm.upsert_relation(conn, Relation(id="r-prn-orphan", type="derived_from", source_id="pa", target_id="pb", sources=[d1.id]), kb_id=1, origin="rule_inferred", rule_id="RULE_TRANSITIVE_2HOP")
        conn.commit()

        rep = tbox_inference.reconcile_kb(conn, kb_id=1, dry_run=False, max_hops=2)
        assert rep.transitive_added == 0
        assert conn.execute("SELECT superseded_at FROM propositions WHERE id=?", (p_orphan["id"],)).fetchone()[0] is not None
        assert conn.execute("SELECT superseded_at FROM relations WHERE kb_id=1 AND type='derived_from' AND source_id='pa' AND target_id='pb'").fetchone()[0] is not None
    finally:
        conn.close()
