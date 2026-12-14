"""Data-graph worldview invariants: symmetric U5, ProjectionResult, sticky curation, and cross-fiction transitive guard."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

import pytest

from claire.collaboration import worldview
from claire.ontology.base import Document, Entity, Relation
from claire.store import db as dbm
from claire.store import inference as tbox_inference
from claire.store import kb_collab


def _setup_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    dbm.init_db(conn)
    conn.execute("INSERT INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, updated_at) VALUES (2, 902, 'alice', 'member', 'active', 'Alice', 1, 1.0, 1.0)")
    conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, created_at, updated_at) VALUES (1, 1, '', 1, 0, 2, 1.0, 1.0)")
    conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, knowledge_type, effective_knowledge_type, created_at, updated_at) VALUES (2, 2, 'Shared Real', 0, 1, 'real', 'real', 1.0, 1.0)")
    conn.commit()
    return conn


def _doc(conn: sqlite3.Connection, doc_id: str, kb_id: int, content: dict[str, Any] | None = None, *, meta: dict[str, Any] | None = None) -> None:
    dbm.insert_document(
        conn,
        Document(id=doc_id, url=f"https://example.com/{kb_id}/{doc_id}", title=doc_id, raw_text=f"raw {doc_id}", content_hash=f"hash-{kb_id}-{doc_id}", meta=meta or {}),
        kb_id=kb_id,
    )
    if content is not None:
        dbm.log_extraction(conn, document_id=doc_id, provider="mock", model="mock", prompt_version="extract-v16", raw_response=json.dumps(content, ensure_ascii=False), kb_id=kb_id)


def test_symmetric_u5_checks_both_subject_and_object_positions() -> None:
    conn = _setup_conn()
    try:
        _doc(conn, "d1", 1)
        dbm.upsert_entity(conn, Entity(id="london", type="Place", name="London", worldview="real"), kb_id=1)
        dbm.upsert_entity(conn, Entity(id="dragon", type="Person", name="Smaug", worldview="fictional"), kb_id=1)
        dbm.upsert_relation(conn, Relation(id="r1", type="located_in", source_id="dragon", target_id="london", sources=["d1"]), kb_id=1, worldview="fictional")

        # London is only the object of a fictional proposition, yet symmetric U5 marks it mixed.
        assert worldview.mixed_entity_ids(conn, 1) == {"london"}
        assert worldview.entity_is_mixed(conn, "london", kb_id=1) is True
        assert worldview.entity_is_mixed(conn, "dragon", kb_id=1) is False

        # Superseded proposition no longer marks London as mixed.
        conn.execute("UPDATE propositions SET superseded_at = 100.0 WHERE kb_id=1 AND subject_entity_id='dragon' AND object_entity_id='london'")
        assert worldview.mixed_entity_ids(conn, 1) == set()
    finally:
        conn.close()


def test_projection_result_sets_projected_from_mixed_flag() -> None:
    pure_real = {
        "summary": "Real facts.",
        "entities": [{"name": "Python", "type": "Tool", "worldview": "real", "observations": ["A language"], "fictional_observations": []}],
        "relations": [],
    }
    res_pure = worldview.project_extraction_for_real(pure_real)
    assert res_pure.refusal is None
    assert res_pure.dropped_statements == 0
    assert res_pure.projected_from_mixed is False

    mixed = {
        "summary": "London mixed facts.",
        "entities": [
            {"name": "London", "type": "Place", "worldview": "real", "observations": ["Capital of UK"], "fictional_observations": ["Guarded by dragon"]},
            {"name": "Dragon", "type": "Person", "worldview": "fictional", "observations": [], "fictional_observations": []},
        ],
        "relations": [{"source": "Dragon", "target": "London", "type": "located_in", "worldview": "fictional"}],
    }
    res_mixed = worldview.project_extraction_for_real(mixed)
    assert res_mixed.refusal is None
    assert res_mixed.kept_statements == 1
    assert res_mixed.dropped_statements == 2
    assert res_mixed.projected_from_mixed is True

    unjudged = {"summary": "Old", "entities": [{"name": "X", "type": "Tool", "observations": ["obs"]}], "relations": []}
    res_unjudged = worldview.project_extraction_for_real(unjudged)
    assert res_unjudged.refusal == worldview.REFUSAL_UNJUDGED
    assert res_unjudged.projected_from_mixed is False


def test_set_entity_worldview_enforces_i2_syncs_extractions_and_is_transaction_agnostic() -> None:
    conn = _setup_conn()
    try:
        ext_content = {
            "summary": "Note about Arthur.",
            "entities": [
                {"name": "Arthur", "type": "Person", "worldview": "real", "observations": ["Legendary king"], "fictional_observations": [], "same_as": ["wd:Q42", "invalid:1"]},
                {"name": "London", "type": "Place", "worldview": "real", "observations": ["Capital"], "fictional_observations": []},
            ],
            "relations": [],
        }
        _doc(
            conn,
            "doc_a",
            1,
            ext_content,
            meta={"resolution_log": [{"entity": "Arthur", "stage": "no_match", "decision": "CREATE_NEW", "target_entity_id": "ent_arthur"}]},
        )
        dbm.upsert_entity(conn, Entity(id="ent_arthur", type="Person", name="Arthur", worldview="real", props={"same_as": ["wd:Q42"], "based_on": ["isbn:9780140449266"]}, sources=["doc_a"]), kb_id=1)

        bad_wv: Any = "mixed"
        with pytest.raises(ValueError, match="invalid worldview"):
            worldview.set_entity_worldview(conn, kb_id=1, entity_id="ent_arthur", worldview=bad_wv)
        with pytest.raises(LookupError):
            worldview.set_entity_worldview(conn, kb_id=1, entity_id="missing_ent", worldview="fictional")

        # Transaction-agnostic check: rollback undoes writes.
        result = worldview.set_entity_worldview(conn, kb_id=1, entity_id="ent_arthur", worldview="fictional")
        assert result == {"entity_id": "ent_arthur", "worldview": "fictional", "worldview_source": "human_curated", "mixed": False, "same_as_stripped": True}
        conn.rollback()
        rolled = dbm.get_entity(conn, "ent_arthur", kb_id=1)
        assert rolled is not None and rolled.worldview == "real" and rolled.props.get("same_as") == ["wd:Q42"]

        # Commit this time.
        result = worldview.set_entity_worldview(conn, kb_id=1, entity_id="ent_arthur", worldview="fictional")
        conn.commit()
        assert result["same_as_stripped"] is True
        saved = conn.execute("SELECT worldview, worldview_source, props FROM entities WHERE id='ent_arthur'").fetchone()
        assert (saved["worldview"], saved["worldview_source"]) == ("fictional", "human_curated")
        props = json.loads(saved["props"])
        assert "same_as" not in props
        assert set(props["based_on"]) == {"isbn:9780140449266", "wd:Q42"}

        # Stored extraction JSON updated immediately so projection drops the fictional entity (had only real observations, wait: let's check projection drops fictional entity with no real obs).
        latest_raw = json.loads(conn.execute("SELECT raw_response FROM extractions WHERE document_id='doc_a' ORDER BY id DESC LIMIT 1").fetchone()[0])
        assert latest_raw["entities"][0]["worldview"] == "fictional"
        assert "same_as" not in latest_raw["entities"][0]
        assert latest_raw["entities"][0]["based_on"] == ["wd:Q42"]
        # Personal KB has no moderation log entries.
        assert kb_collab.list_moderation_log(conn, 1) == []

        # Shared KB logs unit_worldview_set to kb_moderation_log.
        dbm.upsert_entity(conn, Entity(id="ent_shared", type="Person", name="Shared Person", worldview="real"), kb_id=2)
        worldview.set_entity_worldview(conn, kb_id=2, entity_id="ent_shared", worldview="fictional", actor_account_id=2, reason="Wrongly marked real")
        conn.commit()
        logs = kb_collab.list_moderation_log(conn, 2)
        assert len(logs) == 1 and logs[0]["action"] == "unit_worldview_set" and logs[0]["target"] == "entity:ent_shared" and logs[0]["reason"] == "Wrongly marked real"
    finally:
        conn.close()


def test_set_proposition_worldview_syncs_evidence_relations_symmetry_and_extractions() -> None:
    conn = _setup_conn()
    try:
        content = {
            "summary": "Alice knows Bob in a story.",
            "entities": [
                {"name": "Alice", "type": "Person", "worldview": "real", "observations": ["Lives in Wonderland"], "fictional_observations": []},
                {"name": "Bob", "type": "Person", "worldview": "real", "observations": [], "fictional_observations": []},
            ],
            "relations": [{"source": "Alice", "target": "Bob", "type": "integrates_with", "worldview": "real"}],
        }
        _doc(conn, "doc_p", 1, content)
        dbm.upsert_entity(conn, Entity(id="ent_a", type="Person", name="Alice", worldview="real", sources=["doc_p"]), kb_id=1)
        dbm.upsert_entity(conn, Entity(id="ent_b", type="Person", name="Bob", worldview="real", sources=["doc_p"]), kb_id=1)

        obs = dbm.upsert_proposition(conn, kb_id=1, subject_entity_id="ent_a", predicate="observation", literal_text="Lives in Wonderland", origin="asserted")
        dbm.add_proposition_evidence(conn, proposition_id=str(obs["id"]), kb_id=1, document_id="doc_p", worldview="real", worldview_source="extracted")

        dbm.upsert_relation(conn, Relation(id="r_ab", type="integrates_with", source_id="ent_a", target_id="ent_b", sources=["doc_p"]), kb_id=1, worldview="real", worldview_source="extracted")
        tbox_inference.materialize_symmetry_for_edge(conn, kb_id=1, source_id="ent_a", target_id="ent_b", rel_type="integrates_with", sources=["doc_p"], commit=True)
        rel_prop = conn.execute("SELECT id FROM propositions WHERE kb_id=1 AND subject_entity_id='ent_a' AND predicate='integrates_with' AND object_entity_id='ent_b' AND origin='asserted'").fetchone()
        assert rel_prop is not None

        # Curate observation to fictional -> moves observation into fictional_observations in extraction JSON and makes Alice mixed.
        obs_res = worldview.set_proposition_worldview(conn, kb_id=1, proposition_id=str(obs["id"]), worldview="fictional")
        conn.commit()
        assert obs_res["worldview_source"] == "human_curated"
        assert obs_res["subject_mixed"] is True
        assert obs_res["object_mixed"] is False

        # Curate relation to fictional -> updates relation, symmetric mirror, extraction JSON, and marks BOTH Alice and Bob mixed.
        rel_res = worldview.set_proposition_worldview(conn, kb_id=1, proposition_id=str(rel_prop["id"]), worldview="fictional")
        conn.commit()
        assert rel_res["subject_mixed"] is True
        assert rel_res["object_mixed"] is True

        mirror_row = conn.execute("SELECT worldview FROM propositions WHERE kb_id=1 AND subject_entity_id='ent_b' AND predicate='integrates_with' AND object_entity_id='ent_a'").fetchone()
        assert mirror_row is not None and mirror_row["worldview"] == "fictional"
        rel_tbl = conn.execute("SELECT worldview FROM relations WHERE kb_id=1 AND source_id='ent_a' AND target_id='ent_b'").fetchone()
        assert rel_tbl is not None and rel_tbl["worldview"] == "fictional"

        updated_raw = json.loads(conn.execute("SELECT raw_response FROM extractions WHERE document_id='doc_p' ORDER BY id DESC LIMIT 1").fetchone()[0])
        assert updated_raw["entities"][0]["observations"] == []
        assert updated_raw["entities"][0]["fictional_observations"] == ["Lives in Wonderland"]
        assert updated_raw["relations"][0]["worldview"] == "fictional"

        # Shared KB logs moderation action on proposition curation.
        dbm.upsert_entity(conn, Entity(id="s_a", type="Person", name="SA", worldview="real"), kb_id=2)
        s_obs = dbm.upsert_proposition(conn, kb_id=2, subject_entity_id="s_a", predicate="observation", literal_text="Claim", origin="asserted", worldview="real")
        worldview.set_proposition_worldview(conn, kb_id=2, proposition_id=str(s_obs["id"]), worldview="fictional", actor_account_id=2, reason="Fictional quote")
        conn.commit()
        logs = kb_collab.list_moderation_log(conn, 2)
        assert len(logs) == 1 and logs[0]["action"] == "unit_worldview_set" and logs[0]["target"] == f"proposition:{s_obs['id']}"
    finally:
        conn.close()


def test_cross_fiction_transitive_inference_guard_blocks_disjoint_works() -> None:
    conn = _setup_conn()
    try:
        for did in ("doc_w1", "doc_w2", "doc_w3", "doc_cross"):
            _doc(conn, did, 1)
        for eid, etype in (("a", "Org"), ("b", "Org"), ("c", "Org"), ("d", "Org"), ("w1", "Work"), ("w2", "Work"), ("x1", "Org"), ("x2", "Org"), ("x3", "Org")):
            dbm.upsert_entity(conn, Entity(id=eid, type=etype, name=f"E {eid}", worldview="fictional" if etype != "Work" else "real"), kb_id=1)

        # a appears in w1; c and d appear in w2; b is a shared bridge entity with no appears_in.
        dbm.upsert_relation(conn, Relation(id="ap_a", type="appears_in", source_id="a", target_id="w1", sources=["doc_w1"]), kb_id=1, worldview="fictional")
        dbm.upsert_relation(conn, Relation(id="ap_c", type="appears_in", source_id="c", target_id="w2", sources=["doc_w2"]), kb_id=1, worldview="fictional")
        dbm.upsert_relation(conn, Relation(id="ap_d", type="appears_in", source_id="d", target_id="w2", sources=["doc_w2"]), kb_id=1, worldview="fictional")

        # Separate documents: a->b (doc_w1), b->c (doc_w2), c->d (doc_w3) -> 2-hop (a->c) and 3-hop (a->d) MUST be skipped!
        dbm.upsert_relation(conn, Relation(id="p_ab", type="part_of", source_id="a", target_id="b", sources=["doc_w1"]), kb_id=1, worldview="fictional")
        dbm.upsert_relation(conn, Relation(id="p_bc", type="part_of", source_id="b", target_id="c", sources=["doc_w2"]), kb_id=1, worldview="fictional")
        dbm.upsert_relation(conn, Relation(id="p_cd", type="part_of", source_id="c", target_id="d", sources=["doc_w3"]), kb_id=1, worldview="fictional")

        # Same-work pair x1->x2->x3 (both x1 and x3 in w1) -> MUST still be derived!
        dbm.upsert_relation(conn, Relation(id="ap_x1", type="appears_in", source_id="x1", target_id="w1", sources=["doc_w1"]), kb_id=1, worldview="fictional")
        dbm.upsert_relation(conn, Relation(id="ap_x3", type="appears_in", source_id="x3", target_id="w1", sources=["doc_w2"]), kb_id=1, worldview="fictional")
        dbm.upsert_relation(conn, Relation(id="p_x12", type="part_of", source_id="x1", target_id="x2", sources=["doc_w1"]), kb_id=1, worldview="fictional")
        dbm.upsert_relation(conn, Relation(id="p_x23", type="part_of", source_id="x2", target_id="x3", sources=["doc_w2"]), kb_id=1, worldview="fictional")

        tbox_inference.reconcile_kb(conn, kb_id=1, dry_run=False, max_hops=3)
        inferred = {
            (r["subject_entity_id"], r["predicate"], r["object_entity_id"])
            for r in conn.execute("SELECT subject_entity_id, predicate, object_entity_id FROM propositions WHERE kb_id=1 AND origin='rule_inferred'")
        }
        assert ("a", "part_of", "c") not in inferred
        assert ("a", "part_of", "d") not in inferred
        assert ("x1", "part_of", "x3") in inferred

        # If a->b and b->c share a common crossover document doc_cross, 2-hop a->c is allowed!
        dbm.upsert_relation(conn, Relation(id="p_ab_cross", type="part_of", source_id="a", target_id="b", sources=["doc_cross"]), kb_id=1, worldview="fictional")
        dbm.upsert_relation(conn, Relation(id="p_bc_cross", type="part_of", source_id="b", target_id="c", sources=["doc_cross"]), kb_id=1, worldview="fictional")
        tbox_inference.reconcile_kb(conn, kb_id=1, dry_run=False, max_hops=2)
        inferred_after = {
            (r["subject_entity_id"], r["predicate"], r["object_entity_id"])
            for r in conn.execute("SELECT subject_entity_id, predicate, object_entity_id FROM propositions WHERE kb_id=1 AND origin='rule_inferred'")
        }
        assert ("a", "part_of", "c") in inferred_after
    finally:
        conn.close()
