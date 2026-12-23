"""Unit and integration tests for M3.4: queries, retrieval, API v1/legacy/MCP, Federation v3, shared contributions, and /admin/graph contradictions."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.testclient import TestClient

from claire.api import server
from claire.api.accounts_routes import prepare_auth_db, prepare_client_db
from claire.api.mcp_tools import entity_get_impl, entity_search_impl, get_mcp_tools_metadata, graph_context_impl, graph_neighbors_impl, graph_path_impl
from claire.collaboration import contributions
from claire.core import ids
from claire.core.config import Settings
from claire.extract.provider import MockProvider
from claire.federation.knowledge import actors, vocabulary
from claire.ontology.base import Document, Entity, Relation
from claire.retrieval.query import SearchHit, _build_context, search as retrieval_search
from claire.store import accounts as accounts_store, db as dbm, inference as tbox_inference, kb_collab
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.queries import active_relations, graph_json, graph_neighbors, graph_path, node_detail, synthesis_context
from claire.store.temporal import TemporalValidationError
from claire.store.vectors import VectorStore
from tests.auth_helpers import issue_oauth_token, issue_session_token

PUBLIC_URL = "http://127.0.0.1:8765"


def _make_settings(tmp_path: Path) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        _env_file=None,
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN=PUBLIC_URL,
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PLUGINS_DIR=str(plugins_dir),
        CLAIRE_CORS_ALLOWED_ORIGINS="",
        CLAIRE_DATA_LIFECYCLE="purgeable",
        CLAIRE_PROVIDER="mock",
    )


def _seed_directed_temporal_graph(conn: sqlite3.Connection, *, kb_id: int) -> dict[str, str]:
    dbm.insert_document(conn, Document(id="doc_1", url="https://example.com/1", title="Doc 1", raw_text="ToolA integrates_with ToolB. LeafConcept related_to ToolB.", source_type="web", content_hash="h1"), kb_id=kb_id)
    dbm.log_extraction(conn, document_id="doc_1", provider="mock", model="mock", prompt_version="extract-v10", raw_response=json.dumps({"summary": "Doc 1 summary"}), kb_id=kb_id)

    e_a = Entity(id="ent_a", type="Tool", name="ToolA", observations=["ToolA active in 2024"], sources=["doc_1"])
    e_b = Entity(id="ent_b", type="Tool", name="ToolB", observations=["ToolB active"], sources=["doc_1"])
    e_leaf = Entity(id="ent_leaf", type="Concept", name="LeafConcept", observations=["Leaf concept"], sources=["doc_1"])
    e_old = Entity(id="ent_old", type="Framework", name="LegacyFW", observations=["Old FW"], sources=["doc_1"])
    for ent in (e_a, e_b, e_leaf, e_old):
        dbm.upsert_entity(conn, ent, kb_id=kb_id)

    p_obs = dbm.upsert_proposition(conn, kb_id=kb_id, subject_entity_id="ent_a", predicate="observation", object_entity_id=None, literal_text="ToolA active in 2024", origin="asserted", valid_from="2024-01-01T00:00:00Z", valid_to="2025-01-01T00:00:00Z", commit=False)
    dbm.add_proposition_evidence(conn, proposition_id=str(p_obs["id"]), kb_id=kb_id, document_id="doc_1", quote="ToolA integrates_with ToolB", span_start=0, span_end=27, commit=False)

    dbm.upsert_relation(conn, Relation(id="rel_ab", type="integrates_with", source_id="ent_a", target_id="ent_b", sources=["doc_1"], confidence=0.9), kb_id=kb_id, origin="asserted", valid_from="2024-01-01T00:00:00Z", valid_to="2025-01-01T00:00:00Z", literal_text="Integrated in 2024", evidence=[{"document_id": "doc_1", "quote": "ToolA integrates_with ToolB", "span_start": 0, "span_end": 27}], commit=False)
    tbox_inference.materialize_symmetry_for_edge(conn, kb_id=kb_id, source_id="ent_a", target_id="ent_b", rel_type="integrates_with", confidence=0.9, valid_from="2024-01-01T00:00:00Z", valid_to="2025-01-01T00:00:00Z", sources=["doc_1"], commit=False)
    dbm.upsert_relation(conn, Relation(id="rel_leaf_b", type="related_to", source_id="ent_leaf", target_id="ent_b", sources=["doc_1"], provisional=True), kb_id=kb_id, origin="asserted", commit=False)
    dbm.upsert_relation(conn, Relation(id="rel_a_old", type="uses", source_id="ent_a", target_id="ent_old", sources=["doc_1"]), kb_id=kb_id, origin="asserted", valid_from="2022-01-01T00:00:00Z", valid_to="2023-01-01T00:00:00Z", commit=False)

    # Seed a superseded relation that must never surface.
    dbm.upsert_relation(conn, Relation(id="rel_sup", type="cites", source_id="ent_a", target_id="ent_leaf", sources=["doc_1"]), kb_id=kb_id, origin="asserted", commit=False)
    conn.execute("UPDATE relations SET superseded_at = 1700000000.0 WHERE id = 'rel_sup' AND kb_id = ?", (kb_id,))
    conn.execute("UPDATE propositions SET superseded_at = 1700000000.0 WHERE kb_id = ? AND subject_entity_id = 'ent_a' AND predicate = 'cites' AND object_entity_id = 'ent_leaf'", (kb_id,))
    conn.commit()
    return {"a": "ent_a", "b": "ent_b", "leaf": "ent_leaf", "old": "ent_old"}


def test_store_queries_dashes_temporal_directed_and_propositions(tmp_path: Path) -> None:
    conn = dbm.connect(tmp_path / "q.db")
    try:
        dbm.init_db(conn)
        _seed_directed_temporal_graph(conn, kb_id=0)

        g_all = graph_json(conn, kb_id=0)
        assert not any(e["label"] == "cites" for e in g_all["edges"])
        e_sym = next(e for e in g_all["edges"] if e["from"] == "ent_b" and e["to"] == "ent_a")
        assert e_sym["dashes"] is True
        assert e_sym["provisional"] is False
        assert e_sym["inferred"] is True
        assert e_sym["origin"] == "rule_inferred"
        assert e_sym["rule_id"] == "RULE_SYMMETRY"
        assert e_sym["valid_from"] == "2024-01-01T00:00:00Z"
        assert e_sym["valid_to"] == "2025-01-01T00:00:00Z"

        e_asserted = next(e for e in g_all["edges"] if e["from"] == "ent_a" and e["to"] == "ent_b")
        assert e_asserted["dashes"] is False
        assert e_asserted["inferred"] is False
        assert e_asserted["origin"] == "asserted"

        g_no_inf = graph_json(conn, kb_id=0, include_inferred=False)
        assert not any(e["from"] == "ent_b" and e["to"] == "ent_a" for e in g_no_inf["edges"])

        # Half-open [2024-01-01, 2025-01-01) boundary checks.
        g_start = graph_json(conn, kb_id=0, as_of="2024-01-01T00:00:00Z")
        assert any(e["from"] == "ent_a" and e["to"] == "ent_b" for e in g_start["edges"])
        assert not any(e["to"] == "ent_old" for e in g_start["edges"])
        g_end = graph_json(conn, kb_id=0, as_of="2025-01-01T00:00:00Z")
        assert not any(e["from"] == "ent_a" and e["to"] == "ent_b" for e in g_end["edges"])

        with pytest.raises(TemporalValidationError):
            graph_json(conn, kb_id=0, as_of="invalid-instant")

        detail = node_detail(conn, "ent_a", kb_id=0)
        assert detail is not None
        assert set(detail["documents"][0]) == {"id", "title", "url", "summary", "detail", "detail_format", "detail_html", "fetched_at", "lang", "summary_language", "content_language"}
        obs_prop = next(p for p in detail["propositions"] if p["predicate"] == "observation")
        assert obs_prop["valid_from"] == "2024-01-01T00:00:00Z"
        assert obs_prop["evidence"][0]["quote"] == "ToolA integrates_with ToolB"

        # Directed vs undirected + include_inferred checks (T1-F7-04 semantics).
        nbrs_dir_no_inf = graph_neighbors(conn, "ent_b", kb_id=0, directed=True, include_inferred=False)
        assert nbrs_dir_no_inf["neighbors"] == []
        assert graph_path(conn, "ent_b", "ent_leaf", kb_id=0, directed=True)["found"] is False
        assert graph_path(conn, "ent_a", "ent_leaf", kb_id=0, directed=False, include_inferred=True)["found"] is True
    finally:
        conn.close()


def test_retrieval_search_temporal_inferred_superseded_and_worldview(tmp_path: Path) -> None:
    """The answer context of a personal knowledge base marks each fictional unit, and has no line for the knowledge base as a whole (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 12)."""
    db_file = tmp_path / "r.db"
    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
        _seed_directed_temporal_graph(conn, kb_id=0)
        assert conn.execute("SELECT is_personal FROM knowledge_bases WHERE id = 0").fetchone()[0] == 1
        # ToolB is a fictional entity, the observation of ToolA and the relation ToolA -> ToolB are fictional statements, and LeafConcept is real.
        conn.execute("UPDATE entities SET worldview = 'fictional' WHERE id = 'ent_b' AND kb_id = 0")
        conn.execute("UPDATE entities SET worldview = 'real' WHERE id = 'ent_leaf' AND kb_id = 0")
        conn.execute("UPDATE propositions SET worldview = 'fictional' WHERE kb_id = 0 AND subject_entity_id = 'ent_a' AND predicate = 'observation'")
        conn.execute("UPDATE relations SET worldview = 'fictional' WHERE id = 'rel_ab' AND kb_id = 0")
        conn.commit()
        conn.close()

        ro = dbm.connect_existing(db_file, readonly=True)
        try:
            class _SummarySpy(MockProvider):
                def __init__(self) -> None:
                    self.contexts: list[tuple[str, str | None]] = []

                def summarize_search(self, query: str, context: str, *, worldview: str | None = None) -> str:
                    self.contexts.append((context, worldview))
                    return "ok"

            spy = _SummarySpy()
            vstore = VectorStore(ro, "brute")
            res_2024 = retrieval_search(ro, vstore, spy, "ToolB", summarize=True, mode="hybrid", kb_id=0, as_of="2024-06-01T00:00:00Z", include_inferred=True)
            # A personal knowledge base has no knowledge type: the provider gets ``worldview=None``, the prompt that explains the marks.
            assert res_2024.worldview is None
            ctx, wv = spy.contexts[-1]
            assert wv is None
            assert "[WORLDVIEW" not in ctx
            ctx_lines = ctx.splitlines()
            assert "[fiction] [ToolB] (type=Tool)" in ctx_lines
            assert "  rel: [fiction] ToolB <-integrates_with<- ToolA [2024-01-01T00:00:00Z..2025-01-01T00:00:00Z]" in ctx_lines
            assert "  rel: ToolB <-related_to<- LeafConcept" in ctx_lines
            ent_a = dbm.get_entity(ro, "ent_a", kb_id=0)
            assert ent_a is not None
            ctx_a = _build_context(ro, [SearchHit(entity=ent_a, score=1.0, via=["fts"])], kb_id=0, as_of="2024-06-01T00:00:00Z")
            assert ctx_a.splitlines()[:2] == ["[ToolA] (type=Tool)", "  - [fiction] ToolA active in 2024 [2024-01-01T00:00:00Z..2025-01-01T00:00:00Z]"]
            assert "cites" not in ctx  # superseded excluded
            assert "LegacyFW" not in ctx  # 2022 edge excluded in 2024
            assert "[inferred]" in ctx

            res_no_inf = retrieval_search(ro, vstore, spy, "ToolB", summarize=True, mode="hybrid", kb_id=0, as_of="2024-06-01T00:00:00Z", include_inferred=False)
            ctx_no_inf, _ = spy.contexts[-1]
            assert "[inferred]" not in ctx_no_inf

            with pytest.raises(TemporalValidationError):
                retrieval_search(ro, vstore, spy, "ToolB", summarize=False, mode="fts", kb_id=0, as_of="bad-date")
        finally:
            ro.close()
    finally:
        pass


def test_api_v1_legacy_and_mcp_temporal_directed_and_contradictions(tmp_path: Path) -> None:
    s = _make_settings(tmp_path)
    conn = dbm.connect(s.db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()
    prepare_auth_db(s.data_dir)
    prepare_client_db(s.db_file)

    mgr = KnowledgeBaseManager(s)
    conn = dbm.connect_existing(s.db_file)
    try:
        acct_store = accounts_store.AccountStore(conn)
        acct_store.complete_setup(1, username="adminuser", display_name="Admin")
        admin = acct_store.admin()
        alice = acct_store.create_member(username="alice", display_name="Alice")
        acct_store.set_setting("mode", "network", updated_by=admin.id)

        shared_kb = mgr.define_kb("Shared TBox KB", description="Shared", knowledge_type="real", is_public=True, account_id=admin.id)
        alice_kb = mgr.define_kb("Alice Private KB", is_personal=True, is_public=False, account_id=alice.id)

        _seed_directed_temporal_graph(conn, kb_id=shared_kb.id)
        # Seed a disjoint relation contradiction in shared_kb.
        dbm.upsert_relation(conn, Relation(id="rel_c1", type="part_of", source_id="ent_a", target_id="ent_b", sources=["doc_1"]), kb_id=shared_kb.id, origin="asserted", commit=False)
        dbm.upsert_relation(conn, Relation(id="rel_c2", type="competes_with", source_id="ent_a", target_id="ent_b", sources=["doc_1"]), kb_id=shared_kb.id, origin="asserted", commit=False)
        tbox_inference.detect_and_tag_contradictions(conn, kb_id=shared_kb.id, dry_run=False, commit=False)

        # Seed a private contradiction in Alice's personal KB to verify /admin/graph isolation.
        dbm.insert_document(conn, Document(id="doc_alice", url="https://example.com/a", title="Alice Secret", raw_text="SecretA part_of SecretB", source_type="web", content_hash="ha"), kb_id=alice_kb.id)
        dbm.upsert_entity(conn, Entity(id="ent_sa", type="Tool", name="AliceSecretTool", sources=["doc_alice"]), kb_id=alice_kb.id)
        dbm.upsert_entity(conn, Entity(id="ent_sb", type="Tool", name="AliceSecretTarget", sources=["doc_alice"]), kb_id=alice_kb.id)
        dbm.upsert_relation(conn, Relation(id="rel_ac1", type="part_of", source_id="ent_sa", target_id="ent_sb", sources=["doc_alice"]), kb_id=alice_kb.id, origin="asserted", commit=False)
        dbm.upsert_relation(conn, Relation(id="rel_ac2", type="competes_with", source_id="ent_sa", target_id="ent_sb", sources=["doc_alice"]), kb_id=alice_kb.id, origin="asserted", commit=False)
        tbox_inference.detect_and_tag_contradictions(conn, kb_id=alice_kb.id, dry_run=False, commit=False)
        conn.commit()
    finally:
        conn.close()

    admin_write = issue_oauth_token(s, account_id=1, scope="write", client_id="tbox-client")
    admin_session = issue_session_token(s, account_id=1, scope="owner")
    kb_num = ids.format_public_id(int(shared_kb.number or 0))
    app = server.create_app(s, SimpleNamespace(provider=MockProvider()))

    with TestClient(app, base_url=PUBLIC_URL) as client:
        # 1. API v1 graph: provisional vs inferred vs contradiction_group_id
        r_g = client.get(f"/api/v1/kbs/{kb_num}/graph", headers={"Authorization": f"Bearer {admin_write}"})
        assert r_g.status_code == 200
        rels = r_g.json()["relations"]
        sym = next(r for r in rels if r["source_id"] == "ent_b" and r["target_id"] == "ent_a" and r["type"] == "integrates_with")
        assert sym["origin"] == "rule_inferred"
        assert sym["rule_id"] == "RULE_SYMMETRY"
        assert sym["inferred"] is True
        assert sym["provisional"] is False
        c1 = next(r for r in rels if r["source_id"] == "ent_a" and r["target_id"] == "ent_b" and r["type"] == "part_of")
        c2 = next(r for r in rels if r["source_id"] == "ent_a" and r["target_id"] == "ent_b" and r["type"] == "competes_with")
        assert c1["contradiction_group_id"] and c1["contradiction_group_id"] == c2["contradiction_group_id"]

        # 2. API v1 entity detail propositions & relations
        r_ent = client.get(f"/api/v1/kbs/{kb_num}/entities/ent_a", headers={"Authorization": f"Bearer {admin_write}"})
        assert r_ent.status_code == 200
        ent_json = r_ent.json()
        assert any(p["predicate"] == "observation" and p.get("valid_from") == "2024-01-01T00:00:00Z" for p in ent_json["propositions"])
        assert any(r["id"] == "ent_b" and r.get("valid_from") == "2024-01-01T00:00:00Z" for r in ent_json["relations"])

        # 3. Directed, include_inferred, as_of, and 422 invalid_temporal_interval
        r_nbr_tz = client.get(f"/api/v1/kbs/{kb_num}/entities/ent_a/neighbors?as_of=2024-01-01T02:00:00%2B02:00", headers={"Authorization": f"Bearer {admin_write}"})
        assert r_nbr_tz.status_code == 200
        assert "ent_b" in [i["id"] for i in r_nbr_tz.json()["items"]]

        r_nbr_end = client.get(f"/api/v1/kbs/{kb_num}/entities/ent_a/neighbors?as_of=2025-01-01T00:00:00Z", headers={"Authorization": f"Bearer {admin_write}"})
        assert r_nbr_end.status_code == 200
        assert "ent_old" not in [i["id"] for i in r_nbr_end.json()["items"]]

        r_bad = client.get(f"/api/v1/kbs/{kb_num}/graph/path?from_entity_id=ent_a&to_entity_id=ent_b&as_of=not-a-date", headers={"Authorization": f"Bearer {admin_write}"})
        assert r_bad.status_code == 422
        assert r_bad.json()["error"]["code"] == "invalid_temporal_interval"

        r_search_bad = client.post(f"/api/v1/kbs/{kb_num}/search", json={"query": "ToolA", "as_of": "bad"}, headers={"Authorization": f"Bearer {admin_write}"})
        assert r_search_bad.status_code == 422
        assert r_search_bad.json()["error"]["code"] == "invalid_temporal_interval"

        # 4. Legacy /kb/{num}/graph dashes parity
        r_leg = client.get(f"/kb/{kb_num}/graph", headers={"Cookie": f"claire_session={admin_session}"})
        assert r_leg.status_code == 200
        leg_edges = r_leg.json()["edges"]
        assert next(e for e in leg_edges if e["from"] == "ent_b" and e["to"] == "ent_a" and e["label"] == "integrates_with")["dashes"] is True
        assert next(e for e in leg_edges if e["from"] == "ent_a" and e["to"] == "ent_b" and e["label"] == "integrates_with")["dashes"] is False

        # 5. /admin/graph overview contradictions & privacy isolation
        r_ov = client.get("/api/admin/graph/overview", headers={"Cookie": f"claire_session={admin_session}"})
        assert r_ov.status_code == 200
        ov = r_ov.json()
        assert "AliceSecretTool" not in r_ov.text and "AliceSecretTarget" not in r_ov.text
        shared_ov = next(k for k in ov["knowledge_bases"] if k["kb"] == kb_num)
        assert shared_ov["contradictions"] >= 1
        assert ov["other_personal"]["contradictions"] >= 1
        assert any(g["kb"] == kb_num for g in ov["contradictions"])

        # 6. MCP tools directed/include_inferred/as_of & structured 422 error
        client.cookies.clear()
        r_mcp_bad = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "graph_path", "arguments": {"kb": kb_num, "from_id": "ent_a", "to_id": "ent_b", "as_of": "bad-ts"}}}, headers={"Authorization": f"Bearer {admin_write}"})
        assert r_mcp_bad.status_code == 200
        mcp_err = json.loads(r_mcp_bad.json()["result"]["content"][0]["text"])
        assert mcp_err["error"] == "invalid_temporal_interval"

        r_mcp_dir = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "graph_path", "arguments": {"kb": kb_num, "from_id": "ent_b", "to_id": "ent_leaf", "directed": True}}}, headers={"Authorization": f"Bearer {admin_write}"})
        assert json.loads(r_mcp_dir.json()["result"]["content"][0]["text"])["found"] is False

    # Direct MCP *_impl checks with temporal & inferred filters.
    conn_ro = dbm.connect_existing(s.db_file, readonly=True)
    try:
        eg = entity_get_impl(conn_ro, "ent_a", kb_id=shared_kb.id, include_hidden=True, as_of="2024-06-01T00:00:00Z")
        assert any(p["predicate"] == "observation" for p in eg["propositions"])
        gc = graph_context_impl(conn_ro, ["ent_a"], kb_id=shared_kb.id, include_hidden=True, include_inferred=True, as_of="2024-06-01T00:00:00Z")
        assert "inferred" in gc["context"]
        gn = graph_neighbors_impl(conn_ro, "ent_b", kb_id=shared_kb.id, directed=True, include_inferred=False)
        assert gn["neighbors"] == []
        gp = graph_path_impl(conn_ro, "ent_a", "ent_leaf", kb_id=shared_kb.id, directed=False)
        assert gp["found"] is True
    finally:
        conn_ro.close()

    meta_by_name = {m["name"]: m for m in get_mcp_tools_metadata()}
    assert {p["name"] for p in meta_by_name["graph_neighbors"]["parameters"]} >= {"directed", "include_inferred", "as_of"}
    assert {p["name"] for p in meta_by_name["graph_path"]["parameters"]} >= {"directed", "include_inferred", "as_of"}


def test_federation_v3_contributions_preserve_propositions(tmp_path: Path) -> None:
    s = _make_settings(tmp_path)
    conn = dbm.connect(s.db_file)
    try:
        dbm.init_db(conn)
        acct_store = accounts_store.AccountStore(conn)
        acct_store.complete_setup(1, username="adminuser", display_name="Admin")
    finally:
        conn.close()

    mgr = KnowledgeBaseManager(s)
    conn = dbm.connect_existing(s.db_file)
    try:
        fic_kb = mgr.define_kb("Fed V3 Fic", knowledge_type="fictional", is_public=True, account_id=1)

        # 1. Federation v3 vocabulary accepts YYYY-MM-DD validFrom/validTo and actors._wire_extraction emits them.
        v3_article = {
            "@context": list(vocabulary.WIRE_CONTEXT_V3),
            "id": "https://peer.example/ap/docs/d1",
            "type": "Article",
            "name": "Fed V3 Temporal",
            "content": "<p>FedA integrates_with FedB.</p>",
            "attributedTo": "https://peer.example/ap/actors/1",
            "claire:root": "https://peer.example/ap/docs/d1",
            "claire:contentHash": "a" * 64,
            "published": "2026-12-01T10:00:00Z",
            "claire:extraction": {
                "type": ["Object", "claire:Extraction"],
                "summary": "Fed summary.",
                "claire:keyClaims": ["FedA integrates_with FedB."],
                "claire:entities": [
                    {"name": "FedA", "type": "Tool", "norm_name": "feda", "aliases": [], "observations": ["Fed Tool A"], "basedOn": ["wd:Q999999"]},
                    {"name": "FedB", "type": "Tool", "norm_name": "fedb", "aliases": [], "observations": ["Fed Tool B"]},
                ],
                "claire:relations": [
                    {"source": "FedA", "target": "FedB", "type": "integrates_with", "validFrom": "2024-02-01", "validTo": "2025-02-01", "fact": "Integrated in Season 2"},
                ],
            },
        }
        assert vocabulary.validate_object(v3_article, top_level=True) == "document"

        # Invalid date order rejected with ContractError("invalid_time").
        bad_article = json.loads(json.dumps(v3_article))
        bad_article["claire:extraction"]["claire:relations"][0]["validTo"] = "2023-01-01"
        with pytest.raises(vocabulary.ContractError) as err_time:
            vocabulary.validate_object(bad_article, top_level=True)
        assert err_time.value.code == "invalid_time"

        # 2. copy_remote_document + build_graph_from_extraction preserves valid_from/valid_to/fact & RULE_SYMMETRY.
        doc_id = contributions.copy_remote_document(conn, article=v3_article, sanitized_html="<p>FedA integrates_with FedB.</p>", canonical_url=None, credit="https://peer.example/ap/actors/1", root="https://peer.example/ap/docs/d1", target_kb_id=fic_kb.id, hidden=False)
        kb_collab.add_contribution(conn, kb_id=fic_kb.id, document_id=doc_id, origin="direct", state="visible", contributor_account_id=None, approved_at=100.0)
        conn.commit()

        contributions.build_graph_from_extraction(conn, MockProvider(), s, kb_id=fic_kb.id, document_id=doc_id)
        wired_out = actors._wire_extraction(conn, fic_kb.id, doc_id, include_authority=False, kb_worldview="fictional")
        assert wired_out is not None
        assert wired_out["claire:relations"][0]["validFrom"] == "2024-02-01T00:00:00Z"
        assert wired_out["claire:relations"][0]["fact"] == "Integrated in Season 2"

        props_fic = dbm.list_kb_propositions(conn, fic_kb.id)
        assert any(p["predicate"] == "integrates_with" and p["origin"] == "asserted" and p["valid_from"] == "2024-02-01T00:00:00Z" and p["literal_text"] == "Integrated in Season 2" for p in props_fic)
        assert any(p["predicate"] == "integrates_with" and p["origin"] == "rule_inferred" and p["rule_id"] == "RULE_SYMMETRY" for p in props_fic)

        # 4. Local contribution with observation_metadata, evidence spans, and disjoint_with homonyms.
        local_raw = {
            "summary": "Local Phase 2 summary.",
            "key_claims": ["StarBlade uses StarAlloy."],
            "entities": [
                {"name": "Mercury", "type": "Person", "aliases": [], "observations": ["Mercury person"], "observation_metadata": [{"text": "Mercury person", "valid_from": "2024-01-01", "evidence": [{"quote": "Mercury person", "start": 0, "end": 14}]}]},
                {"name": "Mercury", "type": "Tool", "aliases": [], "observations": ["Mercury build tool"]},
                {"name": "CoreSpec", "type": "Paper", "aliases": [], "observations": ["Spec paper"]},
            ],
            "relations": [
                {"source": "Mercury", "target": "CoreSpec", "type": "implements", "valid_from": "2024-01-01", "confidence": 0.9, "evidence": [{"quote": "Mercury implements CoreSpec", "start": 15, "end": 42}]},
            ],
        }
        local_doc_id = "doc_local_p2"
        dbm.insert_document(conn, Document(id=local_doc_id, url="https://example.com/local", title="Local P2", raw_text="Mercury person Mercury implements CoreSpec", source_type="web", content_hash="h_local_p2"), kb_id=fic_kb.id)
        dbm.log_extraction(conn, document_id=local_doc_id, provider="agent_client", model="gemini-3.8-flash", prompt_version="extract-v10", raw_response=json.dumps(local_raw), kb_id=fic_kb.id)
        conn.commit()
        contributions.build_graph_from_extraction(conn, MockProvider(), s, kb_id=fic_kb.id, document_id=local_doc_id)
        merc_tool = conn.execute("SELECT id FROM entities WHERE kb_id=? AND name='Mercury' AND type='Tool'", (fic_kb.id,)).fetchone()
        merc_person = conn.execute("SELECT id FROM entities WHERE kb_id=? AND name='Mercury' AND type='Person'", (fic_kb.id,)).fetchone()
        assert merc_tool is not None and merc_person is not None and merc_tool["id"] != merc_person["id"]
        tool_props = dbm.list_entity_propositions(conn, str(merc_tool["id"]), kb_id=fic_kb.id)
        impl_prop = next(p for p in tool_props if p["predicate"] == "implements")
        assert impl_prop["valid_from"] == "2024-01-01T00:00:00Z"
        assert impl_prop["evidence"][0]["quote"] == "Mercury implements CoreSpec"
        person_props = dbm.list_entity_propositions(conn, str(merc_person["id"]), kb_id=fic_kb.id)
        obs_prop = next(p for p in person_props if p["predicate"] == "observation")
        assert obs_prop["valid_from"] == "2024-01-01T00:00:00Z"
        assert obs_prop["evidence"][0]["quote"] == "Mercury person"
    finally:
        conn.close()


def test_active_relations_contradiction_group_id_isolated_by_temporal_window(tmp_path: Path) -> None:
    conn = dbm.connect(tmp_path / "cg_temporal.db")
    try:
        dbm.init_db(conn)
        dbm.insert_document(conn, Document(id="doc_t", url="https://example.com/t", title="Doc T", raw_text="Src derived_from Leaf", source_type="web", content_hash="ht"), kb_id=0)
        dbm.upsert_entity(conn, Entity(id="ent_src", type="Concept", name="SrcNode", sources=["doc_t"]), kb_id=0)
        dbm.upsert_entity(conn, Entity(id="ent_leaf", type="Concept", name="LeafNode", sources=["doc_t"]), kb_id=0)
        dbm.upsert_relation(conn, Relation(id="rel_t", type="derived_from", source_id="ent_src", target_id="ent_leaf", sources=["doc_t"]), kb_id=0, origin="asserted", valid_from="2023-01-01T00:00:00Z", valid_to="2024-01-01T00:00:00Z", commit=False)
        dbm.upsert_proposition(conn, kb_id=0, subject_entity_id="ent_src", predicate="derived_from", object_entity_id="ent_leaf", origin="asserted", valid_from="2024-01-01T00:00:00Z", valid_to="2025-01-01T00:00:00Z", contradiction_group_id="cg_2024", commit=False)
        conn.commit()

        g_2023 = graph_json(conn, kb_id=0, as_of="2023-06-01")
        assert len(g_2023["edges"]) == 1
        assert g_2023["edges"][0]["contradiction_group_id"] is None

        g_2024 = graph_json(conn, kb_id=0, as_of="2024-06-01")
        assert len(g_2024["edges"]) == 1
        assert g_2024["edges"][0]["contradiction_group_id"] == "cg_2024"
    finally:
        conn.close()


def test_node_detail_and_retrieval_exclude_hidden_and_pending_transitive_targets(tmp_path: Path) -> None:
    db_file = tmp_path / "hidden_trans.db"
    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
        dbm.insert_document(conn, Document(id="d_vis", url="https://example.com/vis", title="Visible Doc", raw_text="Alpha part_of Beta", source_type="web", content_hash="hvis"), kb_id=0)
        dbm.insert_document(conn, Document(id="d_hid", url="https://example.com/hid", title="Hidden Doc", raw_text="Beta part_of HiddenTarget", source_type="web", content_hash="hhid"), kb_id=0)
        dbm.insert_document(conn, Document(id="d_pend", url="https://example.com/pend", title="Pending Doc", raw_text="Beta part_of PendingTarget", source_type="web", content_hash="hpend"), kb_id=0, extraction_status="pending")
        dbm.set_document_hidden(conn, "d_hid", True, kb_id=0)

        dbm.upsert_entity(conn, Entity(id="e_a", type="Concept", name="AlphaNode", observations=["Visible obs"], sources=["d_vis", "d_hid"]), kb_id=0)
        dbm.upsert_entity(conn, Entity(id="e_b", type="Concept", name="BetaNode", observations=["Bridge obs"], sources=["d_vis"]), kb_id=0)
        dbm.upsert_entity(conn, Entity(id="e_hid", type="Concept", name="HiddenTarget", observations=["Secret obs"], sources=["d_hid"]), kb_id=0)
        dbm.upsert_entity(conn, Entity(id="e_pend", type="Concept", name="PendingTarget", observations=["Pending obs"], sources=["d_pend"]), kb_id=0)

        p_vis_obs = dbm.upsert_proposition(conn, kb_id=0, subject_entity_id="e_a", predicate="observation", object_entity_id=None, literal_text="Visible alpha observation", origin="asserted", commit=False)
        dbm.add_proposition_evidence(conn, proposition_id=str(p_vis_obs["id"]), kb_id=0, document_id="d_vis", quote="Visible obs", commit=False)
        p_hid_obs = dbm.upsert_proposition(conn, kb_id=0, subject_entity_id="e_a", predicate="observation", object_entity_id=None, literal_text="Secret hidden alpha observation", origin="asserted", commit=False)
        dbm.add_proposition_evidence(conn, proposition_id=str(p_hid_obs["id"]), kb_id=0, document_id="d_hid", quote="Secret obs", commit=False)

        dbm.upsert_relation(conn, Relation(id="r_ab", type="part_of", source_id="e_a", target_id="e_b", sources=["d_vis"]), kb_id=0, origin="asserted", evidence=[{"document_id": "d_vis", "quote": "Alpha part_of Beta"}], commit=False)
        dbm.upsert_relation(conn, Relation(id="r_bhid", type="part_of", source_id="e_b", target_id="e_hid", sources=["d_hid"]), kb_id=0, origin="asserted", evidence=[{"document_id": "d_hid", "quote": "Beta part_of HiddenTarget"}], commit=False)
        dbm.upsert_relation(conn, Relation(id="r_bpend", type="part_of", source_id="e_b", target_id="e_pend", sources=["d_pend"]), kb_id=0, origin="asserted", evidence=[{"document_id": "d_pend", "quote": "Beta part_of PendingTarget"}], commit=False)
        conn.commit()

        tbox_inference.reconcile_kb(conn, kb_id=0, dry_run=False)

        detail_owner = node_detail(conn, "e_a", include_hidden=True, kb_id=0)
        assert detail_owner is not None
        assert any(p.get("rule_id") == "RULE_TRANSITIVE_2HOP" and p.get("object_entity_id") == "e_hid" for p in detail_owner["propositions"])

        detail_anon = node_detail(conn, "e_a", include_hidden=False, kb_id=0)
        assert detail_anon is not None
        assert {n["id"] for n in detail_anon["neighbors"]} == {"e_b"}
        assert all(p.get("object_entity_id") not in {"e_hid", "e_pend"} for p in detail_anon["propositions"])
        assert all(p.get("literal_text") != "Secret hidden alpha observation" for p in detail_anon["propositions"])

        mcp_anon = entity_get_impl(conn, "e_a", include_hidden=False, kb_id=0)
        assert all(p.get("object_entity_id") not in {"e_hid", "e_pend"} for p in mcp_anon["propositions"])

        class _CtxSpy(MockProvider):
            def __init__(self) -> None:
                self.contexts: list[str] = []

            def summarize_search(self, query: str, context: str, **_kwargs: Any) -> str:
                self.contexts.append(context)
                return "ok"

        spy = _CtxSpy()
        vstore = VectorStore(conn, "brute")
        retrieval_search(conn, vstore, spy, "AlphaNode", summarize=True, mode="hybrid", include_hidden=False, kb_id=0)
        ctx = spy.contexts[-1]
        assert "Visible alpha observation" in ctx
        assert "Secret hidden alpha observation" not in ctx
        assert "HiddenTarget" not in ctx
        assert "PendingTarget" not in ctx

        res_pend = retrieval_search(conn, vstore, spy, "PendingTarget", summarize=False, mode="fts", include_hidden=False, kb_id=0)
        assert all(h.entity.id != "e_pend" for h in res_pend.hits)
    finally:
        conn.close()


def test_api_v1_anonymous_hides_pending_and_hidden_entities_consistently(tmp_path: Path) -> None:
    s = _make_settings(tmp_path)
    conn = dbm.connect(s.db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()
    prepare_auth_db(s.data_dir)
    prepare_client_db(s.db_file)

    mgr = KnowledgeBaseManager(s)
    conn = dbm.connect_existing(s.db_file)
    try:
        acct_store = accounts_store.AccountStore(conn)
        acct_store.complete_setup(1, username="adminuser", display_name="Admin")
        acct_store.set_setting("mode", "network", updated_by=1)
        shared_kb = mgr.define_kb("Public Shared Visibility KB", knowledge_type="real", is_public=True, account_id=1)

        dbm.insert_document(conn, Document(id="d_vis", url="https://example.com/vis", title="Visible Doc", raw_text="VisA and VisB", source_type="web", content_hash="h_vis"), kb_id=shared_kb.id)
        dbm.insert_document(conn, Document(id="d_pend", url="https://example.com/pend", title="Pending Doc", raw_text="PendNode", source_type="web", content_hash="h_pend"), kb_id=shared_kb.id, extraction_status="pending")
        dbm.insert_document(conn, Document(id="d_hid", url="https://example.com/hid", title="Hidden Doc", raw_text="HidNode", source_type="web", content_hash="h_hid"), kb_id=shared_kb.id)
        dbm.set_document_hidden(conn, "d_hid", True, kb_id=shared_kb.id)

        dbm.upsert_entity(conn, Entity(id="e_vis", type="Tool", name="VisibleStart", sources=["d_vis"]), kb_id=shared_kb.id)
        dbm.upsert_entity(conn, Entity(id="e_vis2", type="Tool", name="VisibleEnd", sources=["d_vis"]), kb_id=shared_kb.id)
        dbm.upsert_entity(conn, Entity(id="e_pend", type="Tool", name="PendingOnlyNode", sources=["d_pend"]), kb_id=shared_kb.id)
        dbm.upsert_entity(conn, Entity(id="e_hid", type="Tool", name="HiddenOnlyNode", sources=["d_hid"]), kb_id=shared_kb.id)

        dbm.upsert_relation(conn, Relation(id="r_vp", type="uses", source_id="e_vis", target_id="e_pend", sources=["d_pend"]), kb_id=shared_kb.id, origin="asserted", commit=False)
        dbm.upsert_relation(conn, Relation(id="r_pv2", type="uses", source_id="e_pend", target_id="e_vis2", sources=["d_pend"]), kb_id=shared_kb.id, origin="asserted", commit=False)
        dbm.upsert_relation(conn, Relation(id="r_vh", type="uses", source_id="e_vis", target_id="e_hid", sources=["d_hid"]), kb_id=shared_kb.id, origin="asserted", commit=False)
        conn.commit()
    finally:
        conn.close()

    admin_session = issue_session_token(s, account_id=1, scope="owner")
    kb_num = ids.format_public_id(int(shared_kb.number or 0))
    app = server.create_app(s, SimpleNamespace(provider=MockProvider()))

    with TestClient(app, base_url=PUBLIC_URL) as client:
        # Anonymous requests must exclude both pending-only and hidden-only entities everywhere.
        assert client.get(f"/api/v1/kbs/{kb_num}/entities/e_pend").status_code == 404
        assert client.get(f"/api/v1/kbs/{kb_num}/entities/e_pend/neighbors").status_code == 404
        assert client.get(f"/api/v1/kbs/{kb_num}/entities/e_hid").status_code == 404
        assert client.get(f"/api/v1/kbs/{kb_num}/entities/e_hid/neighbors").status_code == 404

        r_vis_nbrs = client.get(f"/api/v1/kbs/{kb_num}/entities/e_vis/neighbors")
        assert r_vis_nbrs.status_code == 200
        assert r_vis_nbrs.json()["items"] == []

        r_path_pend = client.get(f"/api/v1/kbs/{kb_num}/graph/path?from_entity_id=e_vis&to_entity_id=e_pend")
        assert r_path_pend.status_code == 200 and r_path_pend.json()["found"] is False

        r_path_thru = client.get(f"/api/v1/kbs/{kb_num}/graph/path?from_entity_id=e_vis&to_entity_id=e_vis2")
        assert r_path_thru.status_code == 200 and r_path_thru.json()["found"] is False

        r_graph_anon = client.get(f"/api/v1/kbs/{kb_num}/graph")
        assert r_graph_anon.status_code == 200
        anon_ent_ids = {e["id"] for e in r_graph_anon.json()["entities"]}
        assert anon_ent_ids == {"e_vis", "e_vis2"}
        assert r_graph_anon.json()["relations"] == []

        r_search_anon = client.post(f"/api/v1/kbs/{kb_num}/search", json={"query": "PendingOnlyNode"})
        assert r_search_anon.status_code == 200
        assert all(h["id"] != "e_pend" for h in r_search_anon.json()["hits"])

        # Authenticated reviewer/owner session still sees pending and hidden entities.
        owner_headers = {"Cookie": f"claire_session={admin_session}"}
        assert client.get(f"/api/v1/kbs/{kb_num}/entities/e_pend", headers=owner_headers).status_code == 200
        assert client.get(f"/api/v1/kbs/{kb_num}/entities/e_pend/neighbors", headers=owner_headers).status_code == 200
        r_graph_owner = client.get(f"/api/v1/kbs/{kb_num}/graph", headers=owner_headers)
        assert r_graph_owner.status_code == 200
        assert {"e_vis", "e_vis2", "e_pend", "e_hid"} <= {e["id"] for e in r_graph_owner.json()["entities"]}


def _seed_hidden_shortcut_and_degree_graph(conn: sqlite3.Connection, *, kb_id: int) -> None:
    dbm.insert_document(conn, Document(id="d_vis", url="https://example.com/vis", title="Visible Doc", raw_text="VisStart Mid1 Mid2 VisibleEnd", source_type="web", content_hash="h_vis"), kb_id=kb_id)
    dbm.insert_document(conn, Document(id="d_pend", url="https://example.com/pend", title="Pending Doc", raw_text="PendNode", source_type="web", content_hash="h_pend"), kb_id=kb_id, extraction_status="pending")
    dbm.insert_document(conn, Document(id="d_hid", url="https://example.com/hid", title="Hidden Doc", raw_text="HidNode", source_type="web", content_hash="h_hid"), kb_id=kb_id)
    dbm.set_document_hidden(conn, "d_hid", True, kb_id=kb_id)

    dbm.upsert_entity(conn, Entity(id="e_vis", type="Tool", name="VisStart", sources=["d_vis"]), kb_id=kb_id)
    dbm.upsert_entity(conn, Entity(id="e_m1", type="Tool", name="Mid1", sources=["d_vis"]), kb_id=kb_id)
    dbm.upsert_entity(conn, Entity(id="e_m2", type="Tool", name="Mid2", sources=["d_vis"]), kb_id=kb_id)
    dbm.upsert_entity(conn, Entity(id="e_vis2", type="Tool", name="VisibleEnd", sources=["d_vis"]), kb_id=kb_id)
    dbm.upsert_entity(conn, Entity(id="e_pend", type="Tool", name="PendNode", sources=["d_pend"]), kb_id=kb_id)
    dbm.upsert_entity(conn, Entity(id="e_hid", type="Tool", name="HidNode", sources=["d_hid"]), kb_id=kb_id)
    dbm.upsert_entity(conn, Entity(id="e_empty", type="Tool", name="EmptySourceNode", sources=[]), kb_id=kb_id)
    dbm.upsert_entity(conn, Entity(id="e_mixed", type="Tool", name="MixedSourceNode", sources=["d_vis", "d_hid"]), kb_id=kb_id)

    # 2-hop pending path alongside 3-hop visible path, plus hidden/pending edges incident to e_vis2.
    dbm.upsert_relation(conn, Relation(id="r_vp", type="uses", source_id="e_vis", target_id="e_pend", sources=["d_pend"]), kb_id=kb_id, origin="asserted", commit=False)
    dbm.upsert_relation(conn, Relation(id="r_pv2", type="uses", source_id="e_pend", target_id="e_vis2", sources=["d_pend"]), kb_id=kb_id, origin="asserted", commit=False)
    dbm.upsert_relation(conn, Relation(id="r_vm1", type="uses", source_id="e_vis", target_id="e_m1", sources=["d_vis"]), kb_id=kb_id, origin="asserted", commit=False)
    dbm.upsert_relation(conn, Relation(id="r_m1m2", type="uses", source_id="e_m1", target_id="e_m2", sources=["d_vis"]), kb_id=kb_id, origin="asserted", commit=False)
    dbm.upsert_relation(conn, Relation(id="r_m2v2", type="uses", source_id="e_m2", target_id="e_vis2", sources=["d_vis"]), kb_id=kb_id, origin="asserted", commit=False)
    dbm.upsert_relation(conn, Relation(id="r_v2h", type="uses", source_id="e_vis2", target_id="e_hid", sources=["d_hid"]), kb_id=kb_id, origin="asserted", commit=False)
    dbm.upsert_relation(conn, Relation(id="r_ve", type="uses", source_id="e_vis", target_id="e_empty", sources=[]), kb_id=kb_id, origin="asserted", commit=False)
    dbm.upsert_relation(conn, Relation(id="r_vmix", type="uses", source_id="e_vis", target_id="e_mixed", sources=["d_vis", "d_hid"]), kb_id=kb_id, origin="asserted", commit=False)
    conn.commit()


def test_mcp_non_reviewer_hides_pending_and_hidden_entities_in_search_neighbors_and_path(tmp_path: Path) -> None:
    s = _make_settings(tmp_path)
    conn = dbm.connect(s.db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()
    prepare_auth_db(s.data_dir)
    prepare_client_db(s.db_file)

    mgr = KnowledgeBaseManager(s)
    conn = dbm.connect_existing(s.db_file)
    try:
        acct_store = accounts_store.AccountStore(conn)
        acct_store.complete_setup(1, username="adminuser", display_name="Admin")
        alice = acct_store.create_member(username="alice", display_name="Alice")
        acct_store.set_setting("mode", "network", updated_by=1)
        shared_kb = mgr.define_kb("MCP Visibility KB", knowledge_type="real", is_public=True, account_id=1)
        _seed_hidden_shortcut_and_degree_graph(conn, kb_id=shared_kb.id)
    finally:
        conn.close()

    alice_ro = issue_oauth_token(s, account_id=alice.id, scope="readonly", client_id="alice-ro")
    admin_owner = issue_session_token(s, account_id=1, scope="owner")
    kb_num = ids.format_public_id(int(shared_kb.number or 0))
    app = server.create_app(s, SimpleNamespace(provider=MockProvider()))

    def _call_mcp(client: TestClient, token: str, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        resp = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool_name, "arguments": args}}, headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 200, resp.text
        return json.loads(resp.json()["result"]["content"][0]["text"])

    meta_by_name = {m["name"]: m for m in get_mcp_tools_metadata()}
    for tool_name in ("entity_search", "graph_neighbors", "graph_path"):
        assert "include_hidden" not in {p["name"] for p in meta_by_name[tool_name]["parameters"]}

    with TestClient(app, base_url=PUBLIC_URL) as client:
        # Non-reviewer Alice must not see pending-only or hidden-only entities across MCP tools.
        assert _call_mcp(client, alice_ro, "entity_get", {"kb": kb_num, "entity_id": "e_pend"}) == {"error": "not_found"}

        nbrs_vis = _call_mcp(client, alice_ro, "graph_neighbors", {"kb": kb_num, "entity_ids": ["e_vis"]})
        assert {n["id"] for n in nbrs_vis["neighbors"]} == {"e_m1", "e_empty", "e_mixed"}

        nbrs_m2 = _call_mcp(client, alice_ro, "graph_neighbors", {"kb": kb_num, "entity_ids": ["e_m2"]})
        vis2_entry = next(n for n in nbrs_m2["neighbors"] if n["id"] == "e_vis2")
        assert vis2_entry["degree"] == 1

        path_res = _call_mcp(client, alice_ro, "graph_path", {"kb": kb_num, "from_id": "e_vis", "to_id": "e_vis2", "max_hops": 4})
        assert path_res["found"] is True
        assert [step["id"] for step in path_res["path"]] == ["e_vis", "e_m1", "e_m2", "e_vis2"]
        assert _call_mcp(client, alice_ro, "graph_path", {"kb": kb_num, "from_id": "e_vis", "to_id": "e_pend"})["found"] is False
        assert _call_mcp(client, alice_ro, "graph_path", {"kb": kb_num, "from_id": "e_pend", "to_id": "e_pend"})["found"] is False

        assert _call_mcp(client, alice_ro, "entity_search", {"kb": kb_num, "query": "PendNode"})["exact_matches"] == []
        assert _call_mcp(client, alice_ro, "entity_search", {"kb": kb_num, "query": "PendNode"})["hits"] == []
        assert _call_mcp(client, alice_ro, "entity_search", {"kb": kb_num, "query": "HidNode"})["exact_matches"] == []
        assert _call_mcp(client, alice_ro, "entity_search", {"kb": kb_num, "query": "VisibleEnd", "near_ids": ["e_pend"]})["hits"] == []

        empty_search = _call_mcp(client, alice_ro, "entity_search", {"kb": kb_num, "query": "EmptySourceNode"})
        assert [m["id"] for m in empty_search["exact_matches"]] == ["e_empty"]
        mixed_search = _call_mcp(client, alice_ro, "entity_search", {"kb": kb_num, "query": "MixedSourceNode"})
        assert [m["id"] for m in mixed_search["exact_matches"]] == ["e_mixed"]

        # Owner/reviewer still sees pending and hidden entities and the shorter 2-hop path.
        owner_search = _call_mcp(client, admin_owner, "entity_search", {"kb": kb_num, "query": "PendNode"})
        assert [m["id"] for m in owner_search["exact_matches"]] == ["e_pend"]
        owner_nbrs = _call_mcp(client, admin_owner, "graph_neighbors", {"kb": kb_num, "entity_ids": ["e_vis"]})
        assert "e_pend" in {n["id"] for n in owner_nbrs["neighbors"]}
        owner_path = _call_mcp(client, admin_owner, "graph_path", {"kb": kb_num, "from_id": "e_vis", "to_id": "e_vis2", "max_hops": 4})
        assert [step["id"] for step in owner_path["path"]] == ["e_vis", "e_pend", "e_vis2"]


def test_api_v1_path_skips_hidden_shortcut_and_neighbors_degree_matches_graph(tmp_path: Path) -> None:
    s = _make_settings(tmp_path)
    conn = dbm.connect(s.db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()
    prepare_auth_db(s.data_dir)
    prepare_client_db(s.db_file)

    mgr = KnowledgeBaseManager(s)
    conn = dbm.connect_existing(s.db_file)
    try:
        acct_store = accounts_store.AccountStore(conn)
        acct_store.complete_setup(1, username="adminuser", display_name="Admin")
        acct_store.set_setting("mode", "network", updated_by=1)
        shared_kb = mgr.define_kb("API v1 Path & Degree KB", knowledge_type="real", is_public=True, account_id=1)
        _seed_hidden_shortcut_and_degree_graph(conn, kb_id=shared_kb.id)

        # Direct query-layer checks: visible path bypasses hidden shortcut and degree excludes hidden/pending edges.
        q_path = graph_path(conn, "e_vis", "e_vis2", max_hops=4, kb_id=shared_kb.id, include_hidden=False)
        assert q_path["found"] is True
        assert [step["id"] for step in q_path["path"]] == ["e_vis", "e_m1", "e_m2", "e_vis2"]

        q_nbrs_hidden = graph_neighbors(conn, "e_m2", kb_id=shared_kb.id, include_hidden=False)
        assert next(n for n in q_nbrs_hidden["neighbors"] if n["id"] == "e_vis2")["degree"] == 1
        q_nbrs_all = graph_neighbors(conn, "e_m2", kb_id=shared_kb.id, include_hidden=True)
        assert next(n for n in q_nbrs_all["neighbors"] if n["id"] == "e_vis2")["degree"] == 3
    finally:
        conn.close()

    kb_num = ids.format_public_id(int(shared_kb.number or 0))
    app = server.create_app(s, SimpleNamespace(provider=MockProvider()))

    with TestClient(app, base_url=PUBLIC_URL) as client:
        r_path = client.get(f"/api/v1/kbs/{kb_num}/graph/path?from_entity_id=e_vis&to_entity_id=e_vis2&max_hops=4")
        assert r_path.status_code == 200
        path_body = r_path.json()
        assert path_body["found"] is True
        assert [step["id"] for step in path_body["path"]] == ["e_vis", "e_m1", "e_m2", "e_vis2"]

        r_graph = client.get(f"/api/v1/kbs/{kb_num}/graph")
        assert r_graph.status_code == 200
        graph_vis2_deg = next(e["degree"] for e in r_graph.json()["entities"] if e["id"] == "e_vis2")
        assert graph_vis2_deg == 1

        r_nbrs = client.get(f"/api/v1/kbs/{kb_num}/entities/e_m2/neighbors")
        assert r_nbrs.status_code == 200
        nbr_vis2_deg = next(item["degree"] for item in r_nbrs.json()["items"] if item["id"] == "e_vis2")
        assert nbr_vis2_deg == graph_vis2_deg == 1

        assert client.get(f"/api/v1/kbs/{kb_num}/entities/e_pend/neighbors").status_code == 404
        assert client.get(f"/api/v1/kbs/{kb_num}/entities/e_hid/neighbors").status_code == 404


def test_fts_headroom_widens_past_pending_and_hidden_matches_in_v1_and_mcp(tmp_path: Path) -> None:
    s = _make_settings(tmp_path)
    conn = dbm.connect(s.db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()
    prepare_auth_db(s.data_dir)
    prepare_client_db(s.db_file)

    mgr = KnowledgeBaseManager(s)
    conn = dbm.connect_existing(s.db_file)
    try:
        acct_store = accounts_store.AccountStore(conn)
        acct_store.complete_setup(1, username="adminuser", display_name="Admin")
        alice = acct_store.create_member(username="alice", display_name="Alice")
        acct_store.set_setting("mode", "network", updated_by=1)
        shared_kb = mgr.define_kb("FTS Headroom KB", knowledge_type="real", is_public=True, account_id=1)

        dbm.insert_document(conn, Document(id="d_vis", url="https://example.com/vis", title="Visible Doc", raw_text="QuartzWidget ZebraTarget", source_type="web", content_hash="h_vis"), kb_id=shared_kb.id)
        dbm.insert_document(conn, Document(id="d_pend", url="https://example.com/pend", title="Pending Doc", raw_text="QuartzWidget", source_type="web", content_hash="h_pend"), kb_id=shared_kb.id, extraction_status="pending")
        dbm.insert_document(conn, Document(id="d_hid", url="https://example.com/hid", title="Hidden Doc", raw_text="ZebraTarget", source_type="web", content_hash="h_hid"), kb_id=shared_kb.id)
        dbm.set_document_hidden(conn, "d_hid", True, kb_id=shared_kb.id)

        for i in range(25):
            dbm.upsert_entity(conn, Entity(id=f"e_pend_{i:02d}", type="Tool", name="QuartzWidget", sources=["d_pend"]), kb_id=shared_kb.id)
        dbm.upsert_entity(conn, Entity(id="e_vis_target", type="Tool", name="Very Long Multi Word Composite Label Describing QuartzWidget Behavior", sources=["d_vis"]), kb_id=shared_kb.id)

        for i in range(215):
            dbm.upsert_entity(conn, Entity(id=f"e_z_hid_{i:03d}", type="Tool", name="ZebraTarget", sources=["d_hid"]), kb_id=shared_kb.id)
        dbm.upsert_entity(conn, Entity(id="e_z_vis", type="Tool", name="Long Composite Description Containing ZebraTarget Near The End Of A Very Long Entity Label", sources=["d_vis"]), kb_id=shared_kb.id)

        for i in range(215):
            dbm.upsert_entity(conn, Entity(id=f"e_ex_hid_{i:03d}", type="Tool", name="ExactShadowTarget", sources=["d_hid"]), kb_id=shared_kb.id)
        dbm.upsert_entity(conn, Entity(id="e_ex_vis", type="Tool", name="ExactShadowTarget", sources=["d_vis"]), kb_id=shared_kb.id)
        conn.commit()
    finally:
        conn.close()

    alice_ro = issue_oauth_token(s, account_id=alice.id, scope="readonly", client_id="alice-ro")
    kb_num = ids.format_public_id(int(shared_kb.number or 0))
    app = server.create_app(s, SimpleNamespace(provider=MockProvider()))

    with TestClient(app, base_url=PUBLIC_URL) as client:
        r_v1 = client.post(f"/api/v1/kbs/{kb_num}/search", json={"query": "QuartzWidget", "limit": 8})
        assert r_v1.status_code == 200
        v1_ids = [h["id"] for h in r_v1.json()["hits"]]
        assert "e_vis_target" in v1_ids
        assert all(not hid.startswith("e_pend_") for hid in v1_ids)

        r_leg = client.post(f"/kb/{kb_num}/search", json={"query": "QuartzWidget", "limit": 8})
        assert r_leg.status_code == 200
        leg_ids = [h["id"] for h in r_leg.json()["hits"]]
        assert "e_vis_target" in leg_ids
        assert all(not hid.startswith("e_pend_") for hid in leg_ids)

        r_mcp = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "entity_search", "arguments": {"kb": kb_num, "query": "ZebraTarget", "limit": 8}}}, headers={"Authorization": f"Bearer {alice_ro}"})
        assert r_mcp.status_code == 200
        mcp_body = json.loads(r_mcp.json()["result"]["content"][0]["text"])
        assert mcp_body["exact_matches"] == []
        mcp_hit_ids = [h["id"] for h in mcp_body["hits"]]
        assert "e_z_vis" in mcp_hit_ids
        assert all(not hid.startswith("e_z_hid_") for hid in mcp_hit_ids)

        r_mcp_exact = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "entity_search", "arguments": {"kb": kb_num, "query": "ExactShadowTarget", "limit": 8}}}, headers={"Authorization": f"Bearer {alice_ro}"})
        assert r_mcp_exact.status_code == 200
        mcp_exact_body = json.loads(r_mcp_exact.json()["result"]["content"][0]["text"])
        assert [m["id"] for m in mcp_exact_body["exact_matches"]] == ["e_ex_vis"]
        assert "e_ex_vis" in [h["id"] for h in mcp_exact_body["hits"]]


def test_mcp_kb_overview_hides_pending_and_hidden_for_non_reviewers(tmp_path: Path) -> None:
    s = _make_settings(tmp_path)
    conn = dbm.connect(s.db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()
    prepare_auth_db(s.data_dir)
    prepare_client_db(s.db_file)

    mgr = KnowledgeBaseManager(s)
    conn = dbm.connect_existing(s.db_file)
    try:
        acct_store = accounts_store.AccountStore(conn)
        acct_store.complete_setup(1, username="adminuser", display_name="Admin")
        alice = acct_store.create_member(username="alice", display_name="Alice")
        acct_store.set_setting("mode", "network", updated_by=1)
        shared_kb = mgr.define_kb("MCP Overview Visibility KB", knowledge_type="real", is_public=True, account_id=1)
        _seed_hidden_shortcut_and_degree_graph(conn, kb_id=shared_kb.id)
    finally:
        conn.close()

    alice_ro = issue_oauth_token(s, account_id=alice.id, scope="readonly", client_id="alice-ro")
    admin_owner = issue_session_token(s, account_id=1, scope="owner")
    kb_num = ids.format_public_id(int(shared_kb.number or 0))
    app = server.create_app(s, SimpleNamespace(provider=MockProvider()))

    meta_by_name = {m["name"]: m for m in get_mcp_tools_metadata()}
    assert "include_hidden" not in {p["name"] for p in meta_by_name["kb_overview"]["parameters"]}

    def _call_overview(client: TestClient, token: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        args: dict[str, Any] = {"kb": kb_num, "include_stats": True}
        if extra:
            args.update(extra)
        resp = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "kb_overview", "arguments": args}}, headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 200, resp.text
        return json.loads(resp.json()["result"]["content"][0]["text"])

    with TestClient(app, base_url=PUBLIC_URL) as client:
        anon_ov = _call_overview(client, alice_ro, {"include_hidden": True})
        hub_map = {h["name"]: h["degree"] for h in anon_ov["hubs"]}
        assert "PendNode" not in hub_map and "HidNode" not in hub_map
        assert hub_map["VisStart"] == 3
        assert hub_map["VisibleEnd"] == 1
        assert anon_ov["most_corroborated"] == []
        assert anon_ov["entity_types"] == [{"type": "Tool", "count": 6}]
        assert anon_ov["source_types"] == [{"source_type": "web", "count": 1}]
        assert anon_ov["stats"]["documents"] == 1
        assert anon_ov["stats"]["entities"] == 6
        assert anon_ov["stats"]["relations"] == 5

        owner_ov = _call_overview(client, admin_owner)
        owner_hubs = {h["name"]: h["degree"] for h in owner_ov["hubs"]}
        assert "PendNode" in owner_hubs and "HidNode" in owner_hubs
        assert owner_hubs["VisibleEnd"] == 3
        assert owner_ov["most_corroborated"] == [{"name": "MixedSourceNode", "type": "Tool", "source_count": 2}]
        assert owner_ov["entity_types"] == [{"type": "Tool", "count": 8}]
        assert owner_ov["source_types"] == [{"source_type": "web", "count": 3}]
        assert owner_ov["stats"]["documents"] == 3
        assert owner_ov["stats"]["entities"] == 8
        assert owner_ov["stats"]["relations"] == 8


def test_retrieval_hybrid_search_handles_none_vector_store_return(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "hybrid_none_vstore.db"
    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
        dbm.insert_document(conn, Document(id="d_vis", url="https://example.com/vis", title="Visible Doc", raw_text="QuartzWidget", source_type="web", content_hash="h_vis"), kb_id=0)
        dbm.insert_document(conn, Document(id="d_pend", url="https://example.com/pend", title="Pending Doc", raw_text="QuartzWidget", source_type="web", content_hash="h_pend"), kb_id=0, extraction_status="pending")
        for i in range(25):
            dbm.upsert_entity(conn, Entity(id=f"e_pend_{i:02d}", type="Tool", name="QuartzWidget", sources=["d_pend"]), kb_id=0)
        dbm.upsert_entity(conn, Entity(id="e_vis_target", type="Tool", name="Very Long Multi Word Composite Label Describing QuartzWidget Behavior", sources=["d_vis"]), kb_id=0)
        conn.commit()
    finally:
        conn.close()

    ro = dbm.connect_existing(db_file, readonly=True)
    try:
        vstore = VectorStore(ro, "brute")
        monkeypatch.setattr(vstore, "search", lambda *_args, **_kwargs: None)
        res = retrieval_search(ro, vstore, MockProvider(), "QuartzWidget", limit=8, summarize=False, mode="hybrid", include_hidden=False, kb_id=0)
        assert [h.entity.id for h in res.hits] == ["e_vis_target"]
        assert res.hits[0].via == ["fts"]
    finally:
        ro.close()


def test_mcp_kb_list_counts_match_kb_overview_for_non_reviewers(tmp_path: Path) -> None:
    s = _make_settings(tmp_path)
    conn = dbm.connect(s.db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()
    prepare_auth_db(s.data_dir)
    prepare_client_db(s.db_file)

    mgr = KnowledgeBaseManager(s)
    conn = dbm.connect_existing(s.db_file)
    try:
        acct_store = accounts_store.AccountStore(conn)
        acct_store.complete_setup(1, username="adminuser", display_name="Admin")
        alice = acct_store.create_member(username="alice", display_name="Alice")
        acct_store.set_setting("mode", "network", updated_by=1)
        shared_kb = mgr.define_kb("MCP KB List Parity", knowledge_type="real", is_public=True, account_id=1)
        _seed_hidden_shortcut_and_degree_graph(conn, kb_id=shared_kb.id)
    finally:
        conn.close()

    alice_ro = issue_oauth_token(s, account_id=alice.id, scope="readonly", client_id="alice-ro")
    admin_owner = issue_session_token(s, account_id=1, scope="owner")
    kb_num = ids.format_public_id(int(shared_kb.number or 0))
    app = server.create_app(s, SimpleNamespace(provider=MockProvider()))

    def _call_mcp(client: TestClient, token: str, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        resp = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool_name, "arguments": args}}, headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 200, resp.text
        return json.loads(resp.json()["result"]["content"][0]["text"])

    with TestClient(app, base_url=PUBLIC_URL) as client:
        alice_list = _call_mcp(client, alice_ro, "kb_list", {})
        alice_entry = next(item for item in alice_list["knowledge_bases"] if item["kb"] == kb_num)
        alice_overview = _call_mcp(client, alice_ro, "kb_overview", {"kb": kb_num, "include_stats": True})
        assert alice_entry["counts"]["documents"] == alice_overview["stats"]["documents"] == 1
        assert alice_entry["counts"]["entities"] == alice_overview["stats"]["entities"] == 6
        assert alice_entry["counts"]["relations"] == alice_overview["stats"]["relations"] == 5

        owner_list = _call_mcp(client, admin_owner, "kb_list", {})
        owner_entry = next(item for item in owner_list["knowledge_bases"] if item["kb"] == kb_num)
        owner_overview = _call_mcp(client, admin_owner, "kb_overview", {"kb": kb_num, "include_stats": True})
        assert owner_entry["counts"]["documents"] == owner_overview["stats"]["documents"] == 3
        assert owner_entry["counts"]["entities"] == owner_overview["stats"]["entities"] == 8
        assert owner_entry["counts"]["relations"] == owner_overview["stats"]["relations"] == 8


def test_tier5_active_relations_hidden_docs_multi_prop_envelope_and_cross_linked_rule_id(tmp_path: Path) -> None:
    conn = dbm.connect(tmp_path / "f13.db")
    try:
        dbm.init_db(conn)
        d_vis = Document(id="d-f13-vis", url="https://example.com/f13-vis", title="F13 Vis", raw_text="Visible body", source_type="web", content_hash="hf13vis")
        d_hid = Document(id="d-f13-hid", url="https://example.com/f13-hid", title="F13 Hid", raw_text="Hidden body", source_type="web", content_hash="hf13hid")
        dbm.insert_document(conn, d_vis, kb_id=0)
        dbm.insert_document(conn, d_hid, kb_id=0)
        dbm.set_document_hidden(conn, d_hid.id, True, kb_id=0)

        e1 = Entity(id="e1", type="Tool", name="NodeOne", observations=["vis one"], sources=[d_vis.id])
        e2 = Entity(id="e2", type="Tool", name="NodeTwo", observations=["vis two"], sources=[d_vis.id])
        e3a = Entity(id="e3a", type="Tool", name="NodeThreeA", observations=["vis three a"], sources=[d_vis.id])
        e3b = Entity(id="e3b", type="Tool", name="NodeThreeB", observations=["vis three b"], sources=[d_vis.id])
        for ent in (e1, e2, e3a, e3b):
            dbm.upsert_entity(conn, ent, kb_id=0)

        # Hidden-only edge between two visible entities + hidden-doc temporal widening on a shared visible edge.
        dbm.upsert_relation(conn, Relation(id="r-f13-hid-only", type="uses", source_id="e1", target_id="e2", sources=[d_hid.id]), kb_id=0, origin="asserted", valid_from="2022-01-01", valid_to="2023-01-01", evidence=[{"document_id": d_hid.id, "quote": "hidden uses"}])
        dbm.upsert_relation(conn, Relation(id="r-f13-shared-vis", type="integrates_with", source_id="e1", target_id="e2", sources=[d_vis.id]), kb_id=0, origin="asserted", valid_from="2020-01-01", valid_to="2021-01-01", evidence=[{"document_id": d_vis.id, "quote": "vis integrates"}])
        dbm.upsert_relation(conn, Relation(id="r-f13-shared-hid", type="integrates_with", source_id="e1", target_id="e2", sources=[d_hid.id]), kb_id=0, origin="asserted", valid_from="2022-01-01", valid_to="2023-01-01", evidence=[{"document_id": d_hid.id, "quote": "hid integrates"}])

        # Multi-proposition edge on (e3a, e3b): two overlapping cross_linked intervals [2020, 2021) + [2020, 2022) and RULE_SYMMETRY [2022, 2025).
        dbm.upsert_relation(conn, Relation(id="r-f13-multi-1", type="competes_with", source_id="e3a", target_id="e3b", sources=[d_vis.id]), kb_id=0, origin="cross_linked", valid_from="2020-01-01", valid_to="2021-01-01", evidence=[{"document_id": d_vis.id, "quote": "c1"}])
        dbm.upsert_relation(conn, Relation(id="r-f13-multi-2", type="competes_with", source_id="e3a", target_id="e3b", sources=[d_vis.id]), kb_id=0, origin="cross_linked", valid_from="2020-01-01", valid_to="2022-01-01", evidence=[{"document_id": d_vis.id, "quote": "c2"}])
        dbm.upsert_relation(conn, Relation(id="r-f13-multi-sym", type="competes_with", source_id="e3a", target_id="e3b", sources=[d_vis.id]), kb_id=0, origin="rule_inferred", rule_id="RULE_SYMMETRY", valid_from="2022-01-01", valid_to="2025-01-01", evidence=[{"document_id": d_vis.id, "quote": "sym"}])
        conn.commit()

        # 1. All non-hidden read surfaces exclude hidden-only edge (e1, uses, e2) and hidden widening on integrates_with.
        g = graph_json(conn, include_hidden=False, kb_id=0)
        assert not any(e["from"] == "e1" and e["to"] == "e2" and e["label"] == "uses" for e in g["edges"])
        shared_edge = next(e for e in g["edges"] if e["from"] == "e1" and e["to"] == "e2" and e["label"] == "integrates_with")
        assert shared_edge["valid_from"] == "2020-01-01T00:00:00Z"
        assert shared_edge["valid_to"] == "2021-01-01T00:00:00Z"

        nd = node_detail(conn, "e1", include_hidden=False, kb_id=0)
        assert nd is not None
        assert not any(n["id"] == "e2" and n["rel"] == "uses" for n in nd["neighbors"])
        nd_shared = next(n for n in nd["neighbors"] if n["id"] == "e2" and n["rel"] == "integrates_with")
        assert nd_shared["valid_to"] == "2021-01-01T00:00:00Z"

        gn = graph_neighbors(conn, "e1", kb_id=0, include_hidden=False)
        e2_via = next(n["via"] for n in gn["neighbors"] if n["id"] == "e2")
        assert [v["rel"] for v in e2_via] == ["integrates_with"]
        assert e2_via[0]["valid_to"] == "2021-01-01T00:00:00Z"

        gp = graph_path(conn, "e1", "e2", kb_id=0, include_hidden=False)
        assert gp["found"] is True
        assert [r["type"] for r in gp["relations"]] == ["integrates_with"]
        assert gp["relations"][0]["valid_to"] == "2021-01-01T00:00:00Z"

        ctx_syn, _ = synthesis_context(conn, ["e1", "e2"], include_hidden=False, kb_id=0)
        assert "uses" not in ctx_syn
        assert "2023-01-01" not in ctx_syn

        ctx_ret = _build_context(conn, [SearchHit(entity=e1, score=1.0, via=["fts"])], include_hidden=False, kb_id=0)
        assert "uses" not in ctx_ret
        assert "2023-01-01" not in ctx_ret

        # 2. cross_linked + RULE_SYMMETRY never emits rule_id="RULE_SYMMETRY" when eff_origin == "cross_linked".
        rels_all = active_relations(conn, kb_id=0, include_inferred=True, include_hidden=False)
        multi_all = next(r for r in rels_all if r["source_id"] == "e3a" and r["target_id"] == "e3b")
        assert multi_all["origin"] == "cross_linked"
        assert multi_all["rule_id"] is None
        assert multi_all["valid_from"] == "2020-01-01T00:00:00Z"
        assert multi_all["valid_to"] == "2025-01-01T00:00:00Z"

        # 3. Multi-proposition matching envelope (len(matching) == 2 > 1) never falls back to unfiltered relations bounds.
        rels_no_inf = active_relations(conn, kb_id=0, include_inferred=False, include_hidden=False)
        multi_no_inf = next(r for r in rels_no_inf if r["source_id"] == "e3a" and r["target_id"] == "e3b")
        assert multi_no_inf["origin"] == "cross_linked"
        assert multi_no_inf["rule_id"] is None
        assert multi_no_inf["valid_from"] == "2020-01-01T00:00:00Z"
        assert multi_no_inf["valid_to"] == "2022-01-01T00:00:00Z"

        rels_as_of = active_relations(conn, kb_id=0, include_inferred=True, as_of="2020-06-01T00:00:00Z", include_hidden=False)
        multi_as_of = next(r for r in rels_as_of if r["source_id"] == "e3a" and r["target_id"] == "e3b")
        assert multi_as_of["origin"] == "cross_linked"
        assert multi_as_of["rule_id"] is None
        assert multi_as_of["valid_from"] == "2020-01-01T00:00:00Z"
        assert multi_as_of["valid_to"] == "2022-01-01T00:00:00Z"
    finally:
        conn.close()


def test_tier5_entity_search_near_ids_excludes_hidden_only_edges(tmp_path: Path) -> None:
    conn = dbm.connect(tmp_path / "f16_mcp.db")
    try:
        dbm.init_db(conn)
        dv1 = Document(id="dv1", url="https://example.com/dv1", title="Vis 1", raw_text="Alpha exists", source_type="web", content_hash="hf16v1")
        dv2 = Document(id="dv2", url="https://example.com/dv2", title="Vis 2", raw_text="Beta exists", source_type="web", content_hash="hf16v2")
        dh = Document(id="dh", url="https://example.com/dh", title="Hid", raw_text="Alpha uses Beta", source_type="web", content_hash="hf16h")
        for d in (dv1, dv2, dh):
            dbm.insert_document(conn, d, kb_id=0)
        dbm.set_document_hidden(conn, dh.id, True, kb_id=0)

        dbm.upsert_entity(conn, Entity(id="e1", type="Tool", name="Alpha", observations=["alpha obs"], sources=[dv1.id, dh.id]), kb_id=0)
        dbm.upsert_entity(conn, Entity(id="e2", type="Tool", name="Beta", observations=["beta obs"], sources=[dv2.id, dh.id]), kb_id=0)
        dbm.upsert_relation(conn, Relation(id="r-f16-hid", type="uses", source_id="e1", target_id="e2", sources=[dh.id]), kb_id=0, origin="asserted", evidence=[{"document_id": dh.id, "quote": "Alpha uses Beta"}])
        conn.commit()

        hidden_res = entity_search_impl(conn, "Beta", near_ids=["e1"], kb_id=0, include_hidden=False)
        assert hidden_res["exact_matches"] == []
        assert hidden_res["hits"] == []

        owner_res = entity_search_impl(conn, "Beta", near_ids=["e1"], kb_id=0, include_hidden=True)
        assert [item["id"] for item in owner_res["exact_matches"]] == ["e2"]
        assert [item["id"] for item in owner_res["hits"]] == ["e2"]
    finally:
        conn.close()


def test_schema_v96_contradictions_minimal_cycles_pattern_grouping_and_consolidation(tmp_path: Path) -> None:
    """Verify Schema v96 contradiction persistence, uses SCC exclusion, minimal witness cycles, schema mismatch grouping, list_contradiction_groups, and node_detail consolidation."""
    from claire.store import inference as tbox_inference
    from claire.store.queries import list_contradiction_groups

    conn = dbm.connect(tmp_path / "v96_contra.db")
    try:
        dbm.init_db(conn)
        assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION >= 96
        # Re-running init_db is idempotent.
        dbm.init_db(conn)
        assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION >= 96

        d1 = Document(id="d1", url="https://docs.research.example/1", title="Doc One", raw_text="alpha beta", source_type="web", content_hash="hv96d1")
        d2 = Document(id="d2", url="https://docs.research.example/2", title="Doc Two", raw_text="beta gamma", source_type="web", content_hash="hv96d2")
        dh = Document(id="dh", url="https://docs.research.example/h", title="Doc Hidden", raw_text="hidden", source_type="web", content_hash="hv96dh")
        for d in (d1, d2, dh):
            dbm.insert_document(conn, d, kb_id=0)
        dbm.set_document_hidden(conn, dh.id, True, kb_id=0)

        # 1. Legitimate uses + implements loop (should produce ZERO acyclic_cycle conflicts).
        for idx in range(5):
            dbm.upsert_entity(conn, Entity(id=f"tool_{idx}", type="Tool", name=f"Tool {idx}", sources=[d1.id]), kb_id=0)
        for idx in range(5):
            nxt = (idx + 1) % 5
            pred = "implements" if idx == 4 else "uses"
            dbm.upsert_relation(conn, Relation(id=f"r_use_{idx}", type=pred, source_id=f"tool_{idx}", target_id=f"tool_{nxt}", sources=[d1.id]), kb_id=0, origin="asserted", evidence=[{"document_id": d1.id, "quote": f"link {idx}"}])

        # 2. Multi-node part_of SCC with two overlapping 3-cycles (must emit minimal witness cycles, NOT one SCC dump).
        for nid in ("c_a", "c_b", "c_c", "c_d"):
            dbm.upsert_entity(conn, Entity(id=nid, type="Concept", name=f"Node {nid.upper()}", sources=[d1.id, d2.id]), kb_id=0)
        for rid, s, t in (
            ("r_p1", "c_a", "c_b"),
            ("r_p2", "c_b", "c_c"),
            ("r_p3", "c_c", "c_a"),
            ("r_p4", "c_b", "c_d"),
            ("r_p5", "c_d", "c_a"),
        ):
            dbm.upsert_relation(conn, Relation(id=rid, type="part_of", source_id=s, target_id=t, sources=[d1.id]), kb_id=0, origin="asserted", evidence=[{"document_id": d1.id, "quote": f"{s} part_of {t}"}])

        # 3. Multiple Person part_of Org rows fold into ONE schema_mismatch pattern group with member_of hint.
        dbm.upsert_entity(conn, Entity(id="org_1", type="Org", name="Nordic Lab", sources=[d1.id]), kb_id=0)
        dbm.upsert_entity(conn, Entity(id="org_2", type="Org", name="Alpine Lab", sources=[d1.id]), kb_id=0)
        for pid, pname, oid in (("per_1", "Minjun", "org_1"), ("per_2", "Jisoo", "org_1"), ("per_3", "Sora", "org_2")):
            dbm.upsert_entity(conn, Entity(id=pid, type="Person", name=pname, sources=[d1.id]), kb_id=0)
            dbm.upsert_relation(conn, Relation(id=f"r_po_{pid}", type="part_of", source_id=pid, target_id=oid, sources=[d1.id]), kb_id=0, origin="asserted", evidence=[{"document_id": d1.id, "quote": f"{pname} part of {oid}"}])

        # 4. Hidden-only conflict pair should be excluded when include_hidden=False.
        dbm.upsert_entity(conn, Entity(id="h_a", type="Org", name="Hidden A", sources=[d1.id, dh.id]), kb_id=0)
        dbm.upsert_entity(conn, Entity(id="h_b", type="Org", name="Hidden B", sources=[d1.id, dh.id]), kb_id=0)
        dbm.upsert_relation(conn, Relation(id="r_h1", type="part_of", source_id="h_a", target_id="h_b", sources=[dh.id]), kb_id=0, origin="asserted", evidence=[{"document_id": dh.id, "quote": "hidden part_of"}])
        dbm.upsert_relation(conn, Relation(id="r_h2", type="competes_with", source_id="h_a", target_id="h_b", sources=[dh.id]), kb_id=0, origin="asserted", evidence=[{"document_id": dh.id, "quote": "hidden competes_with"}])

        # 5. Observations with exact fold + near-duplicate (>= 0.60 token/3-gram similarity) on c_a.
        obs_rows = [
            "Fast local query engine for graph nodes",
            "Fast local query engine for graph nodes!",
            "Fast local query engine for graph nodes today",
            "Supports deterministic community clustering",
        ]
        ent_ca = dbm.get_entity(conn, "c_a", kb_id=0)
        assert ent_ca is not None
        ent_ca.observations = obs_rows
        dbm.upsert_entity(conn, ent_ca, kb_id=0)
        for idx, text in enumerate(obs_rows):
            did = d1.id if idx < 2 else d2.id
            obs_prop = dbm.upsert_proposition(conn, kb_id=0, subject_entity_id="c_a", predicate="observation", object_entity_id=None, literal_text=text, origin="asserted", commit=False)
            dbm.add_proposition_evidence(conn, proposition_id=str(obs_prop["id"]), kb_id=0, document_id=did, quote=text, commit=False)
        conn.commit()

        # Dry run must not persist contradiction_groups rows.
        tbox_inference.detect_and_tag_contradictions(conn, kb_id=0, dry_run=True, commit=False)
        assert conn.execute("SELECT COUNT(*) FROM contradiction_groups WHERE kb_id=0").fetchone()[0] == 0

        records, tagged, _ = tbox_inference.detect_and_tag_contradictions(conn, kb_id=0, dry_run=False, commit=True)
        assert tagged > 0
        assert any(r.category == "conflict" and r.kind == "acyclic_cycle" for r in records)
        assert any(r.category == "schema_mismatch" and r.kind == "disjoint_domain_range" for r in records)

        # Ensure uses+implements loop produced zero conflicts.
        for r in records:
            if r.kind == "acyclic_cycle":
                nodes = [n["id"] for n in r.witness.get("nodes", [])]
                assert not any(nid.startswith("tool_") for nid in nodes)
                assert len(r.witness.get("edges", [])) <= 8

        all_res = list_contradiction_groups(conn, kb_id=0, include_hidden=True)
        assert all_res["schema_mismatches_count"] == 1
        assert all_res["schema_mismatch_rows_count"] == 3
        schema_grp = [g for g in all_res["groups"] if g["category"] == "schema_mismatch"][0]
        assert schema_grp["witness"]["pattern"]["suggested_relation"] == "member_of"
        assert schema_grp["proposition_count"] == 3

        # Hidden conflict filtered out when include_hidden=False.
        pub_res = list_contradiction_groups(conn, kb_id=0, include_hidden=False)
        assert pub_res["conflicts_count"] == all_res["conflicts_count"] - 1

        # Category filter returns only requested category.
        only_schema = list_contradiction_groups(conn, kb_id=0, category="schema_mismatch", include_hidden=True)
        assert len(only_schema["groups"]) == 1
        assert only_schema["conflicts_count"] == all_res["conflicts_count"]

        # node_detail exposes consolidated_observations, consolidated_relations, contradiction_summary, contradictions, and contradiction_kind on neighbors.
        nd = node_detail(conn, "c_a", kb_id=0, include_hidden=True)
        assert nd is not None
        assert len(nd["consolidated_observations"]) == 2
        top_obs = nd["consolidated_observations"][0]
        assert top_obs["mention_count"] == 3
        assert top_obs["doc_count"] == 2
        assert len(top_obs["variants"]) == 3
        assert nd["contradiction_summary"]["conflicts_count"] >= 1
        assert len(nd["contradictions"]) >= 1
        assert any(n["contradiction_kind"] == "acyclic_cycle" for n in nd["neighbors"])
        assert any(r["evidence_count"] >= 1 and r["contradiction_category"] == "conflict" for r in nd["consolidated_relations"])
    finally:
        conn.close()


def test_v1_contradictions_endpoint_and_entity_detail_contract(tmp_path: Path) -> None:
    """Verify GET /api/v1/kbs/{kb}/contradictions and EntityDetailResponse expose Schema v96 fields."""
    from claire.store import inference as tbox_inference

    s = _make_settings(tmp_path)
    conn = dbm.connect(s.db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()
    prepare_auth_db(s.data_dir)
    prepare_client_db(s.db_file)

    mgr = KnowledgeBaseManager(s)
    conn = dbm.connect_existing(s.db_file)
    try:
        acct_store = accounts_store.AccountStore(conn)
        acct_store.complete_setup(1, username="adminuser", display_name="Admin")
        admin = acct_store.admin()
        shared_kb = mgr.define_kb("SchemaV96KB", description="Schema v96", knowledge_type="real", is_public=True, account_id=admin.id)
        doc = Document(id="dv1", url="https://docs.research.example/v1", title="V1 Doc", raw_text="test", source_type="web", content_hash="hv1api")
        dbm.insert_document(conn, doc, kb_id=shared_kb.id)
        dbm.upsert_entity(conn, Entity(id="p1", type="Person", name="Alice", observations=["Builds tools", "Builds tools."], sources=[doc.id]), kb_id=shared_kb.id)
        dbm.upsert_entity(conn, Entity(id="o1", type="Org", name="Acme Lab", sources=[doc.id]), kb_id=shared_kb.id)
        dbm.upsert_relation(conn, Relation(id="r_v1", type="part_of", source_id="p1", target_id="o1", sources=[doc.id]), kb_id=shared_kb.id, origin="asserted", evidence=[{"document_id": doc.id, "quote": "Alice part of Acme Lab"}])
        tbox_inference.detect_and_tag_contradictions(conn, kb_id=shared_kb.id, dry_run=False, commit=True)
        conn.commit()
    finally:
        conn.close()

    admin_read = issue_oauth_token(s, account_id=1, scope="readonly", client_id="tbox-v96-client")
    kb_num = ids.format_public_id(int(shared_kb.number or 0))
    app = server.create_app(s, SimpleNamespace(provider=MockProvider()))
    with TestClient(app, base_url=PUBLIC_URL) as client:
        headers = {"Authorization": f"Bearer {admin_read}"}
        res = client.get(f"/api/v1/kbs/{kb_num}/contradictions?category=schema_mismatch", headers=headers)
        assert res.status_code == 200
        body = res.json()
        assert body["schema_mismatches_count"] == 1
        assert body["schema_mismatch_rows_count"] == 1
        assert body["groups"][0]["witness"]["pattern"]["suggested_relation"] == "member_of"

        ent_res = client.get(f"/api/v1/kbs/{kb_num}/entities/p1", headers=headers)
        assert ent_res.status_code == 200
        ent = ent_res.json()
        assert ent["contradiction_summary"]["schema_mismatches_count"] == 1
        assert ent["relations"][0]["contradiction_kind"] == "disjoint_domain_range"
        assert ent["relations"][0]["contradiction_category"] == "schema_mismatch"
        assert ent["consolidated_observations"][0]["mention_count"] == 2
        assert len(ent["consolidated_relations"]) == 1


def test_schema_mismatch_group_ids_isolated_across_kbs_and_reset_cleanup(tmp_path: Path) -> None:
    """Verify schema_mismatch group IDs are scoped by kb_id, tolerate legacy unscoped rows, and clear on graph reset."""
    import hashlib
    import time
    from claire.store import inference as tbox_inference
    from claire.store.queries import list_contradiction_groups

    s = _make_settings(tmp_path)
    conn = dbm.connect(s.db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()
    prepare_auth_db(s.data_dir)
    prepare_client_db(s.db_file)

    mgr = KnowledgeBaseManager(s)
    conn = dbm.connect_existing(s.db_file)
    try:
        acct_store = accounts_store.AccountStore(conn)
        acct_store.complete_setup(1, username="adminuser", display_name="Admin")
        admin = acct_store.admin()
        second_kb = mgr.define_kb("SecondSchemaKB", description="Second KB", knowledge_type="real", is_public=True, account_id=admin.id)
        kb0_id = 0
        kb1_id = int(second_kb.id)
        assert kb1_id != kb0_id

        for kid, tag in ((kb0_id, "k0"), (kb1_id, "k1")):
            doc = Document(id=f"doc_{tag}", url=f"https://docs.research.example/{tag}", title=f"Doc {tag}", raw_text="test", source_type="web", content_hash=f"h_{tag}")
            dbm.insert_document(conn, doc, kb_id=kid)
            dbm.upsert_entity(conn, Entity(id=f"per_{tag}", type="Person", name=f"Alice {tag}", sources=[doc.id]), kb_id=kid)
            dbm.upsert_entity(conn, Entity(id=f"org_{tag}", type="Org", name=f"Lab {tag}", sources=[doc.id]), kb_id=kid)
            dbm.upsert_relation(conn, Relation(id=f"rel_{tag}", type="part_of", source_id=f"per_{tag}", target_id=f"org_{tag}", sources=[doc.id]), kb_id=kid, origin="asserted", evidence=[{"document_id": doc.id, "quote": f"Alice {tag} part of Lab {tag}"}])

        # Insert a legacy unscoped 4-tuple schema_mismatch row for kb1_id (pre-fix format).
        legacy_gid = "schema_" + hashlib.sha256("\x1f".join(("part_of", "Person", "Org", "domain_violation")).encode("utf-8")).hexdigest()[:16]
        conn.execute(
            """
            INSERT INTO contradiction_groups
            (group_id, kb_id, category, kind, severity, title, reason, witness_json, resolution_hint, proposition_count, updated_at)
            VALUES (?, ?, 'schema_mismatch', 'disjoint_domain_range', 'warning', 'legacy', 'legacy', '{}', '', 1, ?)
            """,
            (legacy_gid, kb1_id, time.time()),
        )
        conn.commit()

        # Detecting on kb0_id must not collide with the legacy row in kb1_id.
        recs0, _, _ = tbox_inference.detect_and_tag_contradictions(conn, kb_id=kb0_id, dry_run=False, commit=True)
        gid0 = [r.group_id for r in recs0 if r.category == "schema_mismatch"][0]
        assert gid0 != legacy_gid

        # Detecting on kb1_id replaces the legacy row with a distinct kb1-scoped ID.
        recs1, _, _ = tbox_inference.detect_and_tag_contradictions(conn, kb_id=kb1_id, dry_run=False, commit=True)
        gid1 = [r.group_id for r in recs1 if r.category == "schema_mismatch"][0]
        assert gid1 != legacy_gid
        assert gid1 != gid0

        # Full cross-KB reconcile succeeds and persists both groups distinctly.
        summary = tbox_inference.reconcile_all_kbs(conn, dry_run=False, max_hops=2)
        assert summary.contradictions_found >= 2
        stored_rows = conn.execute("SELECT kb_id, group_id FROM contradiction_groups WHERE category='schema_mismatch' ORDER BY kb_id").fetchall()
        assert [(int(r["kb_id"]), str(r["group_id"])) for r in stored_rows] == [(kb0_id, gid0), (kb1_id, gid1)]

        res0 = list_contradiction_groups(conn, kb_id=kb0_id, include_hidden=True)
        res1 = list_contradiction_groups(conn, kb_id=kb1_id, include_hidden=True)
        assert [g["group_id"] for g in res0["groups"]] == [gid0]
        assert [g["group_id"] for g in res1["groups"]] == [gid1]

        # reset_graph_only clears kb1_id contradiction rows while preserving kb0_id rows.
        dbm.reset_graph_only(conn, kb1_id)
        assert conn.execute("SELECT COUNT(*) FROM contradiction_groups WHERE kb_id=?", (kb1_id,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM contradiction_group_members WHERE kb_id=?", (kb1_id,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM contradiction_groups WHERE kb_id=?", (kb0_id,)).fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM contradiction_group_members WHERE kb_id=?", (kb0_id,)).fetchone()[0] == 1

        # Re-populate kb1_id contradiction rows and verify reset_graph clears them without touching kb0_id.
        doc1 = Document(id="doc_k1_b", url="https://docs.research.example/k1b", title="Doc k1b", raw_text="test", source_type="web", content_hash="h_k1b")
        dbm.insert_document(conn, doc1, kb_id=kb1_id)
        dbm.upsert_entity(conn, Entity(id="per_k1b", type="Person", name="Bob k1b", sources=[doc1.id]), kb_id=kb1_id)
        dbm.upsert_entity(conn, Entity(id="org_k1b", type="Org", name="Lab k1b", sources=[doc1.id]), kb_id=kb1_id)
        dbm.upsert_relation(conn, Relation(id="rel_k1b", type="part_of", source_id="per_k1b", target_id="org_k1b", sources=[doc1.id]), kb_id=kb1_id, origin="asserted", evidence=[{"document_id": doc1.id, "quote": "Bob k1b part of Lab k1b"}])
        tbox_inference.detect_and_tag_contradictions(conn, kb_id=kb1_id, dry_run=False, commit=True)
        assert conn.execute("SELECT COUNT(*) FROM contradiction_groups WHERE kb_id=?", (kb1_id,)).fetchone()[0] == 1

        dbm.reset_graph(conn, kb_id=kb1_id)
        assert conn.execute("SELECT COUNT(*) FROM contradiction_groups WHERE kb_id=?", (kb1_id,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM contradiction_group_members WHERE kb_id=?", (kb1_id,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM contradiction_groups WHERE kb_id=?", (kb0_id,)).fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM contradiction_group_members WHERE kb_id=?", (kb0_id,)).fetchone()[0] == 1
    finally:
        conn.close()
