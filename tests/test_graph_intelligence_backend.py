"""Backend tests for Graph Intelligence precomputation, 3-tier cache, read-only similarity, Thought Trail synthesis, and /api/v1/* routes."""

from __future__ import annotations

import compression.zstd as zstd
import json
import math
from pathlib import Path
import sqlite3
import time
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.testclient import TestClient

from claire.api import server
from claire.api.v1.schemas import (
    EntitySimilarityResponse,
    EntitySummaryListResponse,
    GraphIntelligenceResponse,
)
from claire.core import ids
from claire.core.config import Settings
from claire.extract.prompts import FICTION_MARK
from claire.ontology.base import Document, Entity, Relation
from claire.store import db as dbm, graph_cache, themes as themes_store
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.queries import entities_picker_list, synthesis_context, synthesize
from claire.store.vectors import (
    VectorStore,
    entity_neighbor_similarity,
    looks_like_hash_fallback,
    mark_space_eos_retired,
)
from tests.auth_helpers import bearer_headers


def _open_init_db(db_file: Path) -> sqlite3.Connection:
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    return conn


def _make_settings(tmp_path: Path) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        data_dir=data_dir,
        db_path=str(data_dir / "claire.db"),
        environment="development",
        fqdn="127.0.0.1:8765",
        provider="mock",
    )


def _insert_doc(conn: sqlite3.Connection, doc_id: str, title: str, *, kb_id: int, hidden: bool = False, summary: str = "") -> None:
    dbm.insert_document(
        conn,
        Document(
            id=doc_id,
            title=title,
            url=f"https://example.test/{doc_id}",
            source_type="web",
            raw_text=summary or f"Raw text for {title}",
            fetched_at=time.time(),
        ),
        kb_id=kb_id,
    )
    if hidden:
        conn.execute("UPDATE documents SET hidden=1 WHERE id=? AND kb_id=?", (doc_id, kb_id))
    if summary:
        dbm.log_extraction(
            conn,
            document_id=doc_id,
            provider="mock",
            model="test",
            prompt_version="v1",
            raw_response=json.dumps({"summary": summary}),
            kb_id=kb_id,
        )


def _insert_entity(
    conn: sqlite3.Connection,
    eid: str,
    name: str,
    etype: str = "Concept",
    *,
    kb_id: int,
    sources: list[str] | None = None,
    observations: list[str] | None = None,
    worldview: str | None = None,
) -> None:
    dbm.upsert_entity(
        conn,
        Entity(
            id=eid,
            name=name,
            type=etype,
            aliases=[],
            observations=observations or [f"{name} observation"],
            sources=sources or [],
            worldview=worldview,
        ),
        kb_id=kb_id,
    )


def _insert_relation(
    conn: sqlite3.Connection,
    src: str,
    rel_type: str,
    dst: str,
    *,
    kb_id: int,
    sources: list[str] | None = None,
    inferred: bool = False,
    valid_from: str | None = None,
    valid_to: str | None = None,
    contradiction_group_id: str | None = None,
    worldview: str | None = None,
) -> None:
    dbm.upsert_relation(
        conn,
        Relation(
            source_id=src,
            type=rel_type,
            target_id=dst,
            sources=sources or [],
            worldview=worldview,
        ),
        kb_id=kb_id,
    )
    if inferred:
        conn.execute(
            "UPDATE relations SET origin='rule_inferred', rule_id='RULE_TEST' WHERE kb_id=? AND source_id=? AND type=? AND target_id=?",
            (kb_id, src, rel_type, dst),
        )
        conn.execute(
            "DELETE FROM propositions WHERE kb_id=? AND subject_entity_id=? AND predicate=? AND object_entity_id=?",
            (kb_id, src, rel_type, dst),
        )
    if inferred or valid_from or valid_to or contradiction_group_id or worldview:
        prop_id = f"prop_{src}_{rel_type}_{dst}_{kb_id}"
        conn.execute(
            """
            INSERT OR REPLACE INTO propositions(
                id, kb_id, subject_entity_id, predicate, object_entity_id, literal_text,
                origin, rule_id, confidence, valid_from, valid_to, contradiction_group_id,
                worldview, recorded_at
            ) VALUES (?, ?, ?, ?, ?, NULL, ?, ?, 1.0, ?, ?, ?, ?, ?)
            """,
            (
                prop_id,
                kb_id,
                src,
                rel_type,
                dst,
                "rule_inferred" if inferred else "asserted",
                "RULE_TEST" if inferred else None,
                valid_from,
                valid_to,
                contradiction_group_id,
                worldview,
                time.time(),
            ),
        )
        for doc_id in sources or []:
            conn.execute(
                "INSERT OR IGNORE INTO proposition_evidence(kb_id, proposition_id, document_id) VALUES (?, ?, ?)",
                (kb_id, prop_id, doc_id),
            )


def _assert_zero_hull_overlap(units: list[dict[str, Any]]) -> None:
    for i in range(len(units)):
        u1 = units[i]
        for j in range(i + 1, len(units)):
            u2 = units[j]
            dx = abs(u1["cx"] - u2["cx"])
            dy = abs(u1["cy"] - u2["cy"])
            overlap_x = dx < (u1["rx"] + u2["rx"])
            overlap_y = dy < (u1["ry"] + u2["ry"])
            assert not (overlap_x and overlap_y), f"Hull overlap between unit {u1['id']} and unit {u2['id']}: dx={dx}, dy={dy}"


def _build_synthetic_multi_unit_graph(num_units: int = 12, unit_size: int = 8, include_mega: bool = False) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    idx = 0
    unit_anchors: list[str] = []

    sizes = [unit_size] * num_units
    if include_mega:
        sizes[0] = 56  # > 40 triggers 1-pass deterministic Louvain sub-split.

    for u_idx, sz in enumerate(sizes):
        members: list[str] = []
        for m in range(sz):
            eid = f"ent_u{u_idx:02d}_{m:03d}"
            members.append(eid)
            nodes.append({"id": eid, "sources": [f"doc_u{u_idx}_{m // 4}"]})
        unit_anchors.append(members[0])
        if include_mega and u_idx == 0:
            # Two tightly connected sub-cliques of 28 nodes linked by 2 weak bridges so 1-pass sub-split partitions cleanly.
            for half_start in (0, 28):
                sub = members[half_start : half_start + 28]
                for a in range(len(sub)):
                    for b in range(a + 1, min(len(sub), a + 6)):
                        idx += 1
                        edges.append({"id": f"e{idx}", "from": sub[a], "to": sub[b], "label": "related_to", "inferred": False, "sources": [f"doc_u0_{half_start}"]})
            idx += 1
            edges.append({"id": f"e{idx}", "from": members[0], "to": members[28], "label": "links", "inferred": False, "sources": ["doc_bridge"]})
        else:
            for a in range(sz):
                for b in range(a + 1, min(sz, a + 4)):
                    idx += 1
                    edges.append({"id": f"e{idx}", "from": members[a], "to": members[b], "label": "related_to", "inferred": False, "sources": [f"doc_u{u_idx}_0"]})
        if u_idx > 0:
            idx += 1
            edges.append({"id": f"e{idx}", "from": unit_anchors[u_idx - 1], "to": members[0], "label": "connects", "inferred": False, "sources": ["doc_cross"]})

    # Add 2 disconnected pairs and 3 isolated nodes for HD11 outer orbits.
    for p in range(2):
        a, b = f"ent_pair_{p}_a", f"ent_pair_{p}_b"
        nodes.append({"id": a, "sources": []})
        nodes.append({"id": b, "sources": []})
        idx += 1
        edges.append({"id": f"e{idx}", "from": a, "to": b, "label": "paired", "inferred": False, "sources": []})
    for iso in range(3):
        nodes.append({"id": f"ent_iso_{iso}", "sources": []})
    return nodes, edges


def test_graph_intelligence_determinism_subsplit_zero_overlap_and_orbits() -> None:
    nodes, edges = _build_synthetic_multi_unit_graph(num_units=14, unit_size=7, include_mega=True)
    res1 = graph_cache.compute_graph_intelligence(nodes, edges, content_token="tok_det_1")
    res2 = graph_cache.compute_graph_intelligence(nodes, edges, content_token="tok_det_1")

    # Strip build_ms timing before checking exact structural & coordinate determinism.
    res1_cmp = {**res1, "stats": {**res1["stats"], "build_ms": 0.0}}
    res2_cmp = {**res2, "stats": {**res2["stats"], "build_ms": 0.0}}
    assert res1_cmp == res2_cmp

    # Sealed Pydantic validation must pass strictly.
    validated = GraphIntelligenceResponse.model_validate(res1)
    assert validated.status == "ready"
    assert validated.algo_version == graph_cache.ALGO_VERSION
    assert validated.brandes_mode == "exact"

    # Mega-unit (size=56) sub-split keeps hulls bounded and guarantees 0.0% hull overlap across all units.
    assert len(res1["units"]) >= 14
    _assert_zero_hull_overlap(res1["units"])

    # Verify HD11 outer orbits: pairs & isolated nodes get unit_id=-1 and sit outside unit hull extent.
    metrics = res1["entity_metrics"]
    assert metrics["ent_pair_0_a"]["orbit"] == "pair"
    assert metrics["ent_pair_0_a"]["unit_id"] == -1
    assert metrics["ent_iso_0"]["orbit"] == "isolated"
    assert metrics["ent_iso_0"]["unit_id"] == -1
    assert metrics["ent_u01_000"]["orbit"] == "unit"
    assert metrics["ent_u01_000"]["unit_id"] >= 0

    # Bridge anchor connecting adjacent units has positive participation P_i.
    assert metrics["ent_u01_000"]["participation"] > 0.0
    assert metrics["ent_iso_0"]["participation"] == 0.0


def test_tiered_stratified_brandes_modes_and_composite_weights() -> None:
    assert graph_cache.select_brandes_mode(0) == "exact"
    assert graph_cache.select_brandes_mode(256) == "exact"
    assert graph_cache.select_brandes_mode(257) == "stratified_k256"
    assert graph_cache.select_brandes_mode(2500) == "stratified_k256"
    assert graph_cache.select_brandes_mode(2501) == "stratified_k128"

    # Verify composite weight W(u,v) increases with asserted docs, shared docs, shared neighbors, multi-rel, and outweighs inferred-only.
    node_ids = ["a", "b", "c", "d"]
    node_docs = [frozenset({"d1", "d2"}), frozenset({"d1", "d2"}), frozenset({"d1"}), frozenset()]
    edges = [
        {"from": "a", "to": "b", "label": "uses", "inferred": False, "sources": ["d1", "d2"]},
        {"from": "a", "to": "b", "label": "depends_on", "inferred": False, "sources": ["d2"]},
        {"from": "a", "to": "c", "label": "mentions", "inferred": False, "sources": ["d1"]},
        {"from": "b", "to": "c", "label": "mentions", "inferred": False, "sources": ["d1"]},
        {"from": "c", "to": "d", "label": "inferred_rel", "inferred": True, "sources": []},
    ]
    adj, pair_weights, _ = graph_cache.compute_composite_weights(node_ids, node_docs, edges)
    assert pair_weights[(0, 1)] > pair_weights[(0, 2)] > pair_weights[(2, 3)]
    alphas = graph_cache.compute_disparity_alpha(adj, pair_weights)
    assert alphas[(2, 3)] == 0.0  # Leaf edge at d (degree 1) always has alpha=0.

    # Verify stratified_k256 triggers automatically when N_active > 256 (300-node ring + chords).
    ring_nodes = [{"id": f"n_{i:04d}", "sources": []} for i in range(300)]
    ring_edges = [{"from": f"n_{i:04d}", "to": f"n_{(i + 1) % 300:04d}", "label": "next", "inferred": False} for i in range(300)]
    ring_edges.append({"from": "n_0000", "to": "n_0150", "label": "chord", "inferred": False})
    res_k256 = graph_cache.compute_graph_intelligence(ring_nodes, ring_edges, content_token="tok_300")
    assert res_k256["brandes_mode"] == "stratified_k256"
    assert res_k256["entity_metrics"]["n_0000"]["betweenness_rank"] > 0.8


def test_3tier_cache_io_invalidation_isolation_pruning_and_async_building(tmp_path: Path) -> None:
    graph_cache.clear_ram_cache()
    settings = _make_settings(tmp_path)
    conn = _open_init_db(settings.db_file)
    try:
        tables_before = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        _insert_doc(conn, "doc_vis", "Visible Doc", kb_id=0, hidden=False)
        _insert_doc(conn, "doc_hid", "Hidden Doc", kb_id=0, hidden=True)
        for idx in range(5):
            _insert_entity(conn, f"e{idx}", f"Entity {idx}", kb_id=0, sources=["doc_vis"])
        _insert_entity(conn, "e_hid", "Hidden Entity", kb_id=0, sources=["doc_hid"])
        for idx in range(4):
            _insert_relation(conn, f"e{idx}", "links", f"e{idx + 1}", kb_id=0, sources=["doc_vis"])
        _insert_relation(conn, "e0", "links", "e4", kb_id=0, sources=["doc_vis"])
        _insert_relation(conn, "e0", "inf_rel", "e3", kb_id=0, sources=["doc_vis"], inferred=True)
        _insert_relation(conn, "e0", "hid_rel", "e_hid", kb_id=0, sources=["doc_hid"])
        # Separate KB 1 to verify strict kb_id isolation.
        conn.execute(
            "INSERT INTO knowledge_bases(id, seq, label, is_public, created_at, updated_at) VALUES (1, 1, 'KB1', 1, 1.0, 1.0)"
        )
        _insert_doc(conn, "doc_kb1", "KB1 Doc", kb_id=1, hidden=False)
        _insert_entity(conn, "kb1_e0", "KB1 Entity 0", kb_id=1, sources=["doc_kb1"])
        _insert_entity(conn, "kb1_e1", "KB1 Entity 1", kb_id=1, sources=["doc_kb1"])
        _insert_entity(conn, "kb1_e2", "KB1 Entity 2", kb_id=1, sources=["doc_kb1"])
        _insert_relation(conn, "kb1_e0", "links", "kb1_e1", kb_id=1, sources=["doc_kb1"])
        _insert_relation(conn, "kb1_e1", "links", "kb1_e2", kb_id=1, sources=["doc_kb1"])
        conn.commit()
    finally:
        conn.close()

    # Cold build (Tier-3 -> writes Tier-2 zstd disk + populates Tier-1 RAM).
    cold = graph_cache.get_kb_graph_intelligence(settings.db_file, settings.data_dir, kb_id=0, include_hidden=False, include_inferred=True)
    assert cold["status"] == "ready"
    assert cold["stats"]["cached"] is False
    assert "e_hid" not in cold["entity_metrics"]
    assert "kb1_e0" not in cold["entity_metrics"]

    # Verify A4 compliance: zero new SQLite tables in claire.db, artifact exclusively in {data_dir}/cache/graph_intel/*.json.zst.
    conn = dbm.connect_existing(settings.db_file, readonly=True)
    try:
        tables_after = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    finally:
        conn.close()
    assert tables_after == tables_before

    cache_dir = settings.data_dir / "cache" / "graph_intel"
    zst_files = list(cache_dir.glob("*.json.zst"))
    assert len(zst_files) == 1
    decoded = json.loads(zstd.decompress(zst_files[0].read_bytes()).decode("utf-8"))
    assert decoded["content_token"] == cold["content_token"]

    # Tier-1 RAM hit.
    ram_hit = graph_cache.get_kb_graph_intelligence(settings.db_file, settings.data_dir, kb_id=0, include_hidden=False, include_inferred=True)
    assert ram_hit["stats"]["cached"] is True
    assert ram_hit["content_token"] == cold["content_token"]

    # Tier-2 Disk hit after RAM cache eviction.
    graph_cache.clear_ram_cache()
    disk_hit = graph_cache.get_kb_graph_intelligence(settings.db_file, settings.data_dir, kb_id=0, include_hidden=False, include_inferred=True)
    assert disk_hit["stats"]["cached"] is True
    assert disk_hit["content_token"] == cold["content_token"]

    # Filter & KB isolation: include_hidden=True and kb_id=1 produce distinct isolated entries.
    with_hidden = graph_cache.get_kb_graph_intelligence(settings.db_file, settings.data_dir, kb_id=0, include_hidden=True, include_inferred=True)
    assert "e_hid" in with_hidden["entity_metrics"]
    kb1_intel = graph_cache.get_kb_graph_intelligence(settings.db_file, settings.data_dir, kb_id=1, include_hidden=False, include_inferred=True)
    assert set(kb1_intel["entity_metrics"].keys()) == {"kb1_e0", "kb1_e1", "kb1_e2"}

    # Mutation invalidation: adding a new entity invalidates token and triggers fresh build.
    conn = dbm.connect_existing(settings.db_file)
    try:
        _insert_entity(conn, "e_new", "New Entity", kb_id=0, sources=["doc_vis"])
        _insert_relation(conn, "e4", "links", "e_new", kb_id=0, sources=["doc_vis"])
        conn.commit()
    finally:
        conn.close()
    rebuilt = graph_cache.get_kb_graph_intelligence(settings.db_file, settings.data_dir, kb_id=0, include_hidden=False, include_inferred=True)
    assert rebuilt["content_token"] != cold["content_token"]
    assert rebuilt["stats"]["cached"] is False
    assert "e_new" in rebuilt["entity_metrics"]

    # Background non-blocking build when N > sync_node_limit.
    graph_cache.clear_ram_cache()
    building = graph_cache.get_kb_graph_intelligence(
        settings.db_file,
        settings.data_dir,
        kb_id=0,
        include_hidden=False,
        include_inferred=False,  # fresh filter key not yet on disk
        sync_node_limit=2,
    )
    assert building["status"] == "building"
    assert building["retry_after_ms"] == graph_cache.RETRY_AFTER_MS
    graph_cache.wait_for_background_builds(timeout=5.0)
    ready_after_bg = graph_cache.get_kb_graph_intelligence(
        settings.db_file,
        settings.data_dir,
        kb_id=0,
        include_hidden=False,
        include_inferred=False,
        sync_node_limit=2,
    )
    assert ready_after_bg["status"] == "ready"
    assert ready_after_bg["stats"]["cached"] is True

    # Disk pruning test: cap to 2 files max.
    for i in range(5):
        graph_cache._write_disk_cache(settings.data_dir, f"prune_key_{i:02d}", {"idx": i}, max_files=2, max_bytes=1024 * 1024)
        time.sleep(0.01)
    assert len(list(cache_dir.glob("*.json.zst"))) <= 2


def test_read_only_entity_neighbor_similarity_all_paths_and_reasons(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    conn = _open_init_db(settings.db_file)
    try:
        _insert_doc(conn, "doc_sim", "Sim Doc", kb_id=0)
        _insert_doc(conn, "doc_sim_hid", "Hidden Sim Doc", kb_id=0, hidden=True)
        _insert_entity(conn, "hub", "Hub", kb_id=0, sources=["doc_sim"])
        _insert_entity(conn, "nbr_a", "Nbr A", kb_id=0, sources=["doc_sim"])
        _insert_entity(conn, "nbr_b", "Nbr B", kb_id=0, sources=["doc_sim"])
        _insert_entity(conn, "nbr_c", "Nbr C", kb_id=0, sources=["doc_sim"])
        _insert_entity(conn, "nbr_hid", "Nbr Hid", kb_id=0, sources=["doc_sim_hid"])
        _insert_entity(conn, "solo", "Solo", kb_id=0, sources=["doc_sim"])
        _insert_relation(conn, "hub", "r1", "nbr_a", kb_id=0, sources=["doc_sim"])
        _insert_relation(conn, "hub", "r2", "nbr_a", kb_id=0, sources=["doc_sim"])
        _insert_relation(conn, "hub", "r1", "nbr_b", kb_id=0, sources=["doc_sim"])
        _insert_relation(conn, "hub", "r1", "nbr_c", kb_id=0, sources=["doc_sim"], inferred=True)
        _insert_relation(conn, "hub", "r1", "nbr_hid", kb_id=0, sources=["doc_sim_hid"])
        conn.commit()

        # 1. No embeddings -> explicit C2 reason="no_embeddings".
        ro_conn = dbm.connect_existing(settings.db_file, readonly=True)
        try:
            res_empty = entity_neighbor_similarity(ro_conn, 0, "hub", include_hidden=False)
            assert res_empty["available"] is False
            assert res_empty["reason"] == "no_embeddings"
        finally:
            ro_conn.close()

        # 2. Store real-shaped vectors (dim=8) via VectorStore.
        vs = VectorStore(conn, kb_id=0)
        vs.put("hub", [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0], model="gemini-embedding-001", embed_provider="gemini", kb_id=0)
        vs.put("nbr_a", [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0], model="gemini-embedding-001", embed_provider="gemini", kb_id=0)
        vs.put("nbr_b", [0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0], model="gemini-embedding-001", embed_provider="gemini", kb_id=0)
        vs.put("nbr_c", [0.6, 0.8, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0], model="gemini-embedding-001", embed_provider="gemini", kb_id=0)
        vs.put("nbr_hid", [0.5, 0.5, 0.5, 0.5, 0.0, 0.0, 0.0, 0.0], model="gemini-embedding-001", embed_provider="gemini", kb_id=0)
        vs.put("solo", [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0], model="gemini-embedding-001", embed_provider="gemini", kb_id=0)
        rel_count_before = conn.execute("SELECT COUNT(*) FROM relations WHERE kb_id=0").fetchone()[0]

        # Open strictly readonly=True connection to prove zero DB writes.
        ro_conn = dbm.connect_existing(settings.db_file, readonly=True)
        try:
            sim_py = entity_neighbor_similarity(ro_conn, 0, "hub", include_hidden=False, include_inferred=True, _force_pure_python=True)
            assert sim_py["available"] is True
            assert sim_py["reason"] is None
            assert sim_py["dim"] == 8
            # nbr_a has 2 relations so ranks first; nbr_hid excluded; nbr_b, nbr_c tie-broken alphabetically.
            assert sim_py["neighbor_ids"] == ["nbr_a", "nbr_b", "nbr_c"]
            assert sim_py["target_sims_milli"] == [1000, 0, 600]
            # Upper triangle pairs: (a,b)=0, (a,c)=600, (b,c)=800.
            assert sim_py["pair_sims_milli"] == [0, 600, 800]
            assert sim_py["truncated"] is False

            # Optional numpy fast-path parity check.
            sim_auto = entity_neighbor_similarity(ro_conn, 0, "hub", include_hidden=False, include_inferred=True, _force_pure_python=False)
            assert sim_auto == sim_py

            # include_inferred=False excludes nbr_c.
            sim_no_inf = entity_neighbor_similarity(ro_conn, 0, "hub", include_hidden=False, include_inferred=False, _force_pure_python=True)
            assert sim_no_inf["available"] is True
            assert sim_no_inf["neighbor_ids"] == ["nbr_a", "nbr_b"]

            # Insufficient neighbors for solo entity.
            sim_solo = entity_neighbor_similarity(ro_conn, 0, "solo", include_hidden=False)
            assert sim_solo["available"] is False
            assert sim_solo["reason"] == "insufficient_neighbors"
        finally:
            ro_conn.close()

        # Verify zero relations/similar_to edges were written.
        rel_count_after = conn.execute("SELECT COUNT(*) FROM relations WHERE kb_id=0").fetchone()[0]
        assert rel_count_after == rel_count_before

        # 3. Hash fallback vector rejection.
        conn.execute("INSERT INTO knowledge_bases(id, seq, label, is_public, created_at, updated_at) VALUES (2, 2, 'KB2', 1, 1.0, 1.0)")
        _insert_doc(conn, "doc_h", "Hash Doc", kb_id=2)
        _insert_entity(conn, "h0", "H0", kb_id=2, sources=["doc_h"])
        _insert_entity(conn, "h1", "H1", kb_id=2, sources=["doc_h"])
        _insert_entity(conn, "h2", "H2", kb_id=2, sources=["doc_h"])
        _insert_relation(conn, "h0", "r", "h1", kb_id=2, sources=["doc_h"])
        _insert_relation(conn, "h0", "r", "h2", kb_id=2, sources=["doc_h"])
        hash_vec = [(i / 127.5) - 1.0 for i in range(32)] * 4  # Period-32 grid vector matching looks_like_hash_fallback
        assert looks_like_hash_fallback(hash_vec)
        vs2 = VectorStore(conn, kb_id=2)
        vs2.put("h0", hash_vec, model="mock-sha256", embed_provider="mock", kb_id=2)
        vs2.put("h1", hash_vec, model="mock-sha256", embed_provider="mock", kb_id=2)
        vs2.put("h2", hash_vec, model="mock-sha256", embed_provider="mock", kb_id=2)
        conn.commit()
        res_hash = entity_neighbor_similarity(conn, 2, "h0", include_hidden=False)
        assert res_hash["available"] is False
        assert res_hash["reason"] == "hash_fallback_vectors"

        # 4. EOS retired space rejection.
        mark_space_eos_retired(conn, "gemini-embedding-001")
        res_eos = entity_neighbor_similarity(conn, 0, "hub", include_hidden=False)
        assert res_eos["available"] is False
        assert res_eos["reason"] == "space_eos_retired"

        # 5. Pure-Python cap=120 truncation check (130 neighbors on KB 3).
        conn.execute("INSERT INTO knowledge_bases(id, seq, label, is_public, created_at, updated_at) VALUES (3, 3, 'KB3', 1, 1.0, 1.0)")
        _insert_doc(conn, "doc_cap", "Cap Doc", kb_id=3)
        _insert_entity(conn, "cap_hub", "Cap Hub", kb_id=3, sources=["doc_cap"])
        vs3 = VectorStore(conn, kb_id=3)
        vs3.put("cap_hub", [1.0, 0.2, 0.3, 0.4], model="gemini-embedding-2", embed_provider="gemini", kb_id=3)
        for i in range(130):
            nid = f"cap_n_{i:03d}"
            _insert_entity(conn, nid, f"Cap N {i}", kb_id=3, sources=["doc_cap"])
            _insert_relation(conn, "cap_hub", "links", nid, kb_id=3, sources=["doc_cap"])
            vs3.put(nid, [math.cos(i * 0.1), math.sin(i * 0.1), 0.1, 0.2], model="gemini-embedding-2", embed_provider="gemini", kb_id=3)
        conn.commit()
        sim_cap = entity_neighbor_similarity(conn, 3, "cap_hub", include_hidden=False, limit=250, _force_pure_python=True)
        assert sim_cap["available"] is True
        assert len(sim_cap["neighbor_ids"]) == 120
        assert sim_cap["truncated"] is True
        assert len(sim_cap["pair_sims_milli"]) == 120 * 119 // 2
    finally:
        conn.close()


def test_thought_trail_synthesis_context_verification_and_shared_sources(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    conn = _open_init_db(settings.db_file)
    try:
        _insert_doc(conn, "doc_shared", "Shared Paper", kb_id=0, summary="Joint analysis of A and B")
        _insert_doc(conn, "doc_hidden", "Secret Doc", kb_id=0, hidden=True, summary="Secret summary")
        _insert_entity(conn, "a", "Alpha", "Concept", kb_id=0, sources=["doc_shared", "doc_hidden"])
        _insert_entity(conn, "b", "Beta", "Concept", kb_id=0, sources=["doc_shared", "doc_hidden"], worldview="fictional")
        _insert_entity(conn, "c", "Gamma", "Concept", kb_id=0, sources=["doc_shared"])
        _insert_relation(conn, "a", "influences", "b", kb_id=0, sources=["doc_shared"], inferred=True, contradiction_group_id="cg1", worldview="fictional")
        # Note: b and c have NO direct relation!
        conn.commit()

        # Backwards-compatible node_ids-only call must NOT emit Thought Trail headers.
        legacy_ctx, legacy_names = synthesis_context(conn, ["a", "b"], include_hidden=False, kb_id=0)
        assert legacy_names == ["Alpha", "Beta"]
        assert "== 사고 사슬 (Thought Trail)" not in legacy_ctx

        # Trail call with forged client via_predicate MUST ignore forged string and verify against DB!
        trail_steps = [
            {"id": "a"},
            {"id": "b", "via_predicate": "FORGED_EVIL_PREDICATE"},
            {"id": "c", "via_predicate": "FAKE_DIRECT_EDGE"},
        ]
        trail_ctx, trail_names = synthesis_context(conn, ["a", "b", "c"], include_hidden=False, kb_id=0, trail_steps=trail_steps)
        assert trail_names == ["Alpha", "Beta", "Gamma"]
        assert "== 사고 사슬 (Thought Trail)" in trail_ctx
        assert "== 사슬 공유 출처 (Shared Trail Sources)" in trail_ctx
        assert "FORGED_EVIL_PREDICATE" not in trail_ctx
        assert "FAKE_DIRECT_EDGE" not in trail_ctx
        assert "influences [inferred conflict]" in trail_ctx
        assert FICTION_MARK in trail_ctx
        assert "직접 연결 없음 (사용자 선택)" in trail_ctx
        assert "Shared Paper" in trail_ctx
        assert "Secret Doc" not in trail_ctx

        # synthesize() with trail_steps passes structured context to provider and attaches trail_ids.
        captured: dict[str, Any] = {}

        class _StubProvider:
            def summarize_search(self, query: str, context: str, worldview: str | None = None) -> str:
                captured["query"] = query
                captured["context"] = context
                captured["worldview"] = worldview
                return "Synthesized trail summary"

        out = synthesize(conn, _StubProvider(), ["a", "b", "c"], kb_id=0, include_hidden=False, trail_steps=trail_steps)
        assert out["answer"] == "Synthesized trail summary"
        assert out["trail_ids"] == ["a", "b", "c"]
        assert "== 사고 사슬 (Thought Trail)" in captured["context"]
    finally:
        conn.close()


def test_v1_http_routes_theme_token_entities_picker_and_synthesize_trail(tmp_path: Path) -> None:
    graph_cache.clear_ram_cache()
    settings = _make_settings(tmp_path)
    conn = _open_init_db(settings.db_file)
    try:
        # Personal KB 0 (single-mode default)
        _insert_doc(conn, "doc_1", "Primary Doc", kb_id=0, summary="Primary summary")
        _insert_doc(conn, "doc_h", "Hidden Doc", kb_id=0, hidden=True)
        for idx, (etype, name) in enumerate([("Tech", "Alpha"), ("Tech", "Beta"), ("Org", "Gamma"), ("Org", "Delta")]):
            _insert_entity(conn, f"ent_{idx}", name, etype, kb_id=0, sources=["doc_1"])
        _insert_entity(conn, "ent_hid", "HiddenNode", "Secret", kb_id=0, sources=["doc_h"])
        _insert_relation(conn, "ent_0", "uses", "ent_1", kb_id=0, sources=["doc_1"])
        _insert_relation(conn, "ent_1", "powers", "ent_2", kb_id=0, sources=["doc_1"])
        _insert_relation(conn, "ent_0", "connects", "ent_2", kb_id=0, sources=["doc_1"])
        _insert_relation(conn, "ent_2", "links", "ent_3", kb_id=0, sources=["doc_1"])
        vs = VectorStore(conn, kb_id=0)
        vs.put("ent_0", [1.0, 0.0, 0.0, 0.0], model="gemini-embedding-2", embed_provider="gemini", kb_id=0)
        vs.put("ent_1", [0.8, 0.6, 0.0, 0.0], model="gemini-embedding-2", embed_provider="gemini", kb_id=0)
        vs.put("ent_2", [0.0, 1.0, 0.0, 0.0], model="gemini-embedding-2", embed_provider="gemini", kb_id=0)

        # Shared KB + Theme for theme graph & intelligence endpoint test
        conn.commit()
        kb_mgr = KnowledgeBaseManager(settings)
        shared_kb = kb_mgr.define_kb("Shared Tech", knowledge_type="real", is_public=True)
        _insert_doc(conn, "sdoc_1", "Shared Doc", kb_id=shared_kb.id)
        _insert_entity(conn, "sent_0", "SharedA", "Tech", kb_id=shared_kb.id, sources=["sdoc_1"])
        _insert_entity(conn, "sent_1", "SharedB", "Tech", kb_id=shared_kb.id, sources=["sdoc_1"])
        _insert_entity(conn, "sent_2", "SharedC", "Tech", kb_id=shared_kb.id, sources=["sdoc_1"])
        _insert_relation(conn, "sent_0", "rel", "sent_1", kb_id=shared_kb.id, sources=["sdoc_1"])
        _insert_relation(conn, "sent_1", "rel", "sent_2", kb_id=shared_kb.id, sources=["sdoc_1"])
        theme_row = themes_store.create_theme(conn, label="Tech Theme", knowledge_type="real", description="Desc")
        theme_id = int(theme_row["id"])
        theme_number = ids.format_public_id(int(theme_row["number"]))
        themes_store.add_theme_member(conn, theme_id=theme_id, kb_id=shared_kb.id, source="admin")
        tok_before = dbm.theme_graph_content_token_from_conn(conn, theme_id, [shared_kb.id])
        assert tok_before is not None
        conn.commit()
    finally:
        conn.close()

    # Check entities_picker_list standalone pagination and filtering
    ro_conn = dbm.connect_existing(settings.db_file, readonly=True)
    try:
        p1 = entities_picker_list(ro_conn, kb_id=0, limit=2, include_hidden=False)
        assert p1["total"] == 4
        assert len(p1["items"]) == 2
        assert p1["next_cursor"] is not None
        p2 = entities_picker_list(ro_conn, kb_id=0, limit=2, cursor=p1["next_cursor"], include_hidden=False)
        assert len(p2["items"]) == 2
        assert p2["next_cursor"] is None
        assert {x["id"] for x in p1["items"] + p2["items"]} == {"ent_0", "ent_1", "ent_2", "ent_3"}
    finally:
        ro_conn.close()

    class _SynthProvider:
        name = "stub"

        def summarize_search(self, query: str, context: str, worldview: str | None = None) -> str:
            del query, worldview
            return f"CTX:{'== 사고 사슬 (Thought Trail)' in context}"

    stub_svc = SimpleNamespace(provider=_SynthProvider(), s=settings, provider_context=None, provider_error=None)
    app = server.create_app(settings, stub_svc)
    owner_hdrs = bearer_headers(settings.db_file, account_id=1, scope="owner")

    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        # 1. GET & HEAD /api/v1/kbs/personal/graph/intelligence
        r_intel = client.get("/api/v1/kbs/personal/graph/intelligence", headers=owner_hdrs)
        assert r_intel.status_code == 200, r_intel.text
        parsed_intel = GraphIntelligenceResponse.model_validate(r_intel.json())
        assert parsed_intel.status == "ready"
        assert "ent_0" in parsed_intel.entity_metrics
        assert client.head("/api/v1/kbs/personal/graph/intelligence", headers=owner_hdrs).status_code == 200

        # 2. GET & HEAD /api/v1/themes/{theme_number}/graph/intelligence + cached theme graph
        r_tgraph = client.get(f"/api/v1/themes/{theme_number}/graph", headers=owner_hdrs)
        assert r_tgraph.status_code == 200
        r_tgraph_cached = client.get(f"/api/v1/themes/{theme_number}/graph", headers=owner_hdrs)
        assert r_tgraph_cached.status_code == 200
        assert r_tgraph_cached.json() == r_tgraph.json()

        r_tintel = client.get(f"/api/v1/themes/{theme_number}/graph/intelligence", headers=owner_hdrs)
        assert r_tintel.status_code == 200, r_tintel.text
        parsed_tintel = GraphIntelligenceResponse.model_validate(r_tintel.json())
        assert parsed_tintel.status == "ready"
        assert "sent_0" in parsed_tintel.entity_metrics
        assert client.head(f"/api/v1/themes/{theme_number}/graph/intelligence", headers=owner_hdrs).status_code == 200
        assert client.get("/api/v1/themes/999999999999999999/graph/intelligence", headers=owner_hdrs).status_code == 404

        # 3. GET & HEAD /api/v1/kbs/personal/entities/{entity_id}/similarity
        r_sim = client.get("/api/v1/kbs/personal/entities/ent_0/similarity", headers=owner_hdrs)
        assert r_sim.status_code == 200, r_sim.text
        parsed_sim = EntitySimilarityResponse.model_validate(r_sim.json())
        assert parsed_sim.available is True
        assert parsed_sim.neighbor_ids == ["ent_1", "ent_2"]
        assert parsed_sim.target_sims_milli == [800, 0]
        assert parsed_sim.pair_sims_milli == [600]
        assert client.head("/api/v1/kbs/personal/entities/ent_0/similarity", headers=owner_hdrs).status_code == 200
        assert client.get("/api/v1/kbs/personal/entities/does_not_exist/similarity", headers=owner_hdrs).status_code == 404

        # 4. GET & HEAD /api/v1/kbs/personal/entities (picker)
        r_ents = client.get("/api/v1/kbs/personal/entities?type=Tech&limit=1", headers=owner_hdrs)
        assert r_ents.status_code == 200, r_ents.text
        parsed_ents = EntitySummaryListResponse.model_validate(r_ents.json())
        assert parsed_ents.total == 2
        assert len(parsed_ents.items) == 1
        assert parsed_ents.next_cursor is not None
        r_ents2 = client.get(f"/api/v1/kbs/personal/entities?type=Tech&limit=1&cursor={parsed_ents.next_cursor}", headers=owner_hdrs)
        assert r_ents2.status_code == 200
        assert EntitySummaryListResponse.model_validate(r_ents2.json()).next_cursor is None
        assert client.get("/api/v1/kbs/personal/entities?cursor=not-valid-base64!!!", headers=owner_hdrs).status_code == 400
        assert client.head("/api/v1/kbs/personal/entities", headers=owner_hdrs).status_code == 200

        # 5. POST /synthesize with ordered trail + invalid_trail validation
        r_synth_bad = client.post("/synthesize", json={"trail": []}, headers=owner_hdrs)
        assert r_synth_bad.status_code == 400
        assert r_synth_bad.json()["error"] == "invalid_trail"

        r_synth_too_long = client.post("/synthesize", json={"trail": [{"id": f"e{i}"} for i in range(33)]}, headers=owner_hdrs)
        assert r_synth_too_long.status_code == 400
        assert r_synth_too_long.json()["error"] == "invalid_trail"

        r_synth_ok = client.post(
            "/synthesize",
            json={
                "trail": [
                    {"id": "ent_0"},
                    {"id": "ent_1", "via_predicate": "uses"},
                    {"id": "ent_2"},
                ]
            },
            headers=owner_hdrs,
        )
        assert r_synth_ok.status_code == 200, r_synth_ok.text
        synth_body = r_synth_ok.json()
        assert synth_body["answer"] == "CTX:True"
        assert synth_body["trail_ids"] == ["ent_0", "ent_1", "ent_2"]
        assert set(synth_body.keys()) >= {"answer", "entities", "query", "kb_id", "theme_label", "trail_ids"}

        # Backwards-compatible node_ids-only POST /synthesize omits trail_ids
        r_synth_legacy = client.post("/synthesize", json={"node_ids": ["ent_0", "ent_1"]}, headers=owner_hdrs)
        assert r_synth_legacy.status_code == 200
        assert "trail_ids" not in r_synth_legacy.json()
        assert r_synth_legacy.json()["answer"] == "CTX:False"

    # Mutate shared KB -> theme_graph_content_token must change!
    conn = dbm.connect_existing(settings.db_file)
    try:
        _insert_entity(conn, "sent_3", "SharedD", "Tech", kb_id=shared_kb.id, sources=["sdoc_1"])
        conn.commit()
        tok_after = dbm.theme_graph_content_token_from_conn(conn, theme_id, [shared_kb.id])
        assert tok_after is not None and tok_after != tok_before
    finally:
        conn.close()
