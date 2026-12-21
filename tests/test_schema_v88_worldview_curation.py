"""Schema v88 migration, worldview_source provenance, dispute detection, judgement context, and QA marker tests."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from claire.collaboration import worldview as worldview_mod
from claire.core.config import Settings
from claire.extract.prompts import (
    PROMPT_VERSION,
    WORLDVIEW_JUDGE_PROMPT_VERSION,
    judge_worldview_prompt,
)
from claire.extract.provider import (
    ExtractedEntity,
    ExtractedRelation,
    ExtractionResult,
    MockProvider,
    WorldviewJudgement,
    WorldviewJudgementRequest,
    parse_worldview_judgement,
)
from claire.ingest import worldview_judgement as wj
from claire.ingest.pipeline import ingest
from claire.ontology.base import Document, Entity, Relation
from claire.retrieval.query import SearchHit, _build_context
from claire.store import db as dbm
from claire.store.vectors import VectorStore


def _make_settings(tmp_path: Path) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        _env_file=None,
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN="http://127.0.0.1:8765",
        kb_id=0,
    )


def _open_mem() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    dbm.init_db(conn)
    conn.execute("INSERT OR IGNORE INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, updated_at) VALUES (2, 902, 'alice', 'member', 'active', 'Alice', 1, 1.0, 1.0)")
    conn.execute("INSERT OR IGNORE INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, created_at, updated_at) VALUES (1, 1, '', 1, 0, 2, 1.0, 1.0)")
    conn.execute("INSERT OR IGNORE INTO knowledge_bases (id, seq, label, is_personal, is_public, knowledge_type, effective_knowledge_type, created_at, updated_at) VALUES (2, 2, 'Shared Real', 0, 1, 'real', 'real', 1.0, 1.0)")
    conn.commit()
    return conn


def test_schema_v88_fresh_ddl_and_idempotent_migration() -> None:
    conn = _open_mem()
    try:
        assert dbm.SCHEMA_VERSION >= 88
        assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION
        for table in ("entities", "propositions", "proposition_evidence"):
            cols = dbm._column_names(conn, table)
            assert "worldview_source" in cols
        assert "worldview_disputed" in dbm._column_names(conn, "propositions")

        # Simulate pre-v88 database by rebuilding without v88 columns or dropping them.
        conn.execute("ALTER TABLE entities DROP COLUMN worldview_source")
        conn.execute("ALTER TABLE propositions DROP COLUMN worldview_source")
        conn.execute("ALTER TABLE propositions DROP COLUMN worldview_disputed")
        conn.execute("ALTER TABLE proposition_evidence DROP COLUMN worldview_source")
        conn.execute("UPDATE meta SET value = '87' WHERE key = 'schema_version'")
        conn.commit()

        # Insert a disputed proposition before migrating to verify upgrade backfill.
        dbm.insert_document(conn, Document(id="doc1", url="https://example.com/1", title="D1", raw_text="t1", content_hash="h1"), kb_id=1)
        dbm.insert_document(conn, Document(id="doc2", url="https://example.com/2", title="D2", raw_text="t2", content_hash="h2"), kb_id=1)
        conn.execute("INSERT INTO entities (id, kb_id, type, name, norm_name, aliases, props, observations, sources, provisional, created_at, updated_at, worldview) VALUES ('e1', 1, 'Person', 'Alice', 'alice', '[]', '{}', '[]', '[]', 0, 1.0, 1.0, 'real')")
        conn.execute("INSERT INTO propositions (id, kb_id, subject_entity_id, predicate, literal_text, origin, provisional, confidence, recorded_at, worldview) VALUES ('p1', 1, 'e1', 'observation', 'Fact A', 'asserted', 0, 1.0, 1.0, 'real')")
        conn.execute("INSERT INTO proposition_evidence (proposition_id, kb_id, document_id, recorded_at, worldview) VALUES ('p1', 1, 'doc1', 1.0, 'real')")
        conn.execute("INSERT INTO proposition_evidence (proposition_id, kb_id, document_id, recorded_at, worldview) VALUES ('p1', 1, 'doc2', 1.0, 'fictional')")
        conn.commit()

        dbm.init_db(conn)
        dbm.init_db(conn)  # Idempotent second run.
        assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION
        row = conn.execute("SELECT worldview_disputed FROM propositions WHERE id='p1'").fetchone()
        assert row is not None and int(row["worldview_disputed"]) == 1

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE entities SET worldview_source = 'invalid_source' WHERE id = 'e1'")
    finally:
        conn.close()


def test_sync_proposition_worldview_computes_dispute_and_preserves_human_curated() -> None:
    conn = _open_mem()
    try:
        dbm.insert_document(conn, Document(id="d1", url="https://example.com/d1", title="D1", raw_text="a", content_hash="ha"), kb_id=1)
        dbm.insert_document(conn, Document(id="d2", url="https://example.com/d2", title="D2", raw_text="b", content_hash="hb"), kb_id=1)
        dbm.upsert_entity(conn, Entity(id="e1", type="Place", name="London", worldview="real"), kb_id=1, worldview_source="extracted")

        prop = dbm.upsert_proposition(conn, kb_id=1, subject_entity_id="e1", predicate="observation", literal_text="A dragon sleeps under London", origin="asserted")
        pid = str(prop["id"])
        dbm.add_proposition_evidence(conn, proposition_id=pid, kb_id=1, document_id="d1", worldview="real", worldview_source="extracted")
        row = conn.execute("SELECT worldview, worldview_source, worldview_disputed FROM propositions WHERE id=?", (pid,)).fetchone()
        assert (row["worldview"], row["worldview_source"], int(row["worldview_disputed"])) == ("real", "extracted", 0)

        dbm.add_proposition_evidence(conn, proposition_id=pid, kb_id=1, document_id="d2", worldview="fictional", worldview_source="llm_judged")
        row = conn.execute("SELECT worldview, worldview_source, worldview_disputed FROM propositions WHERE id=?", (pid,)).fetchone()
        assert (row["worldview"], row["worldview_source"], int(row["worldview_disputed"])) == ("real", "extracted", 1)

        # Human curation sets worldview='fictional', clears dispute, and resists later sync/evidence writes.
        res = worldview_mod.set_proposition_worldview(conn, kb_id=1, proposition_id=pid, worldview="fictional")
        conn.commit()
        assert res["worldview_disputed"] is False
        dbm.insert_document(conn, Document(id="d3", url="https://example.com/d3", title="D3", raw_text="c", content_hash="hc"), kb_id=1)
        dbm.add_proposition_evidence(conn, proposition_id=pid, kb_id=1, document_id="d3", worldview="real", worldview_source="extracted")
        row = conn.execute("SELECT worldview, worldview_source, worldview_disputed FROM propositions WHERE id=?", (pid,)).fetchone()
        assert (row["worldview"], row["worldview_source"], int(row["worldview_disputed"])) == ("fictional", "human_curated", 0)
    finally:
        conn.close()


def test_extraction_store_and_worldview_judgement_provenance_and_context(tmp_path: Path) -> None:
    assert PROMPT_VERSION == "extract-v17"
    assert WORLDVIEW_JUDGE_PROMPT_VERSION == "worldview-judge-v2"

    s = _make_settings(tmp_path)
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    try:
        class _ExtractedProvider(MockProvider):
            def extract(self, doc: Document, ontology_block: str = "", **kwargs: Any) -> ExtractionResult:
                payload = {
                    "summary": "런던은 영국의 수도이며, 소설에서 드래곤이 출현한다.",
                    "entities": [
                        {"name": "런던", "type": "Place", "worldview": "real", "observations": ["영국의 수도이다"], "fictional_observations": ["드래곤이 출현한다"]},
                    ],
                    "relations": [],
                }
                return ExtractionResult(
                    summary=payload["summary"],
                    entities=[ExtractedEntity.model_validate(payload["entities"][0])],
                    relations=[],
                    raw_response=json.dumps(payload, ensure_ascii=False),
                    model="mock-v16",
                    prompt_version=PROMPT_VERSION,
                )

        vstore = VectorStore(conn, "brute", kb_id=0)
        doc1 = Document(id="doc_ext", title="London Guide", url="https://example.com/london", raw_text="런던은 영국의 수도이다. 소설에서 드래곤이 출현한다.", source_type="web", content_hash="h_ext")
        rep = ingest("x", conn=conn, provider=_ExtractedProvider(), vstore=vstore, prefetched=doc1, kb_id=0, settings=s)
        assert rep.error is None

        ent_row = conn.execute("SELECT id, worldview, worldview_source FROM entities WHERE kb_id=0 AND name='런던'").fetchone()
        assert (ent_row["worldview"], ent_row["worldview_source"]) == ("real", "extracted")
        ev_sources = {r["worldview_source"] for r in conn.execute("SELECT worldview_source FROM proposition_evidence WHERE kb_id=0 AND document_id='doc_ext'")}
        assert ev_sources == {"extracted"}

        # Curate the entity manually, then ingest a second document mentioning the same entity: human_curated stays sticky.
        worldview_mod.set_entity_worldview(conn, kb_id=0, entity_id=str(ent_row["id"]), worldview="fictional")
        conn.commit()
        doc2 = Document(id="doc_ext_2", title="London Again", url="https://example.com/london2", raw_text="런던은 영국의 수도이다.", source_type="web", content_hash="h_ext_2")
        rep2 = ingest("y", conn=conn, provider=_ExtractedProvider(), vstore=vstore, prefetched=doc2, kb_id=0, settings=s)
        assert rep2.error is None
        ent_row_after = conn.execute("SELECT worldview, worldview_source FROM entities WHERE id=?", (ent_row["id"],)).fetchone()
        assert (ent_row_after["worldview"], ent_row_after["worldview_source"]) == ("fictional", "human_curated")

        # Now test worldview_judgement on an unjudged document: sets llm_judged, includes title/url/context_windows, preserves human_curated.
        class _OldProvider(MockProvider):
            def extract(self, doc: Document, ontology_block: str = "", **kwargs: Any) -> ExtractionResult:
                raw: dict[str, Any] = {
                    "summary": "아더 왕과 엑스칼리버 이야기이다.",
                    "entities": [
                        {"name": "아더", "type": "Person", "observations": ["전설의 왕이다"]},
                        {"name": "런던", "type": "Place", "observations": ["영국의 수도이다"]},
                    ],
                    "relations": [{"source": "아더", "target": "런던", "type": "located_in"}],
                }
                return ExtractionResult(
                    summary=str(raw["summary"]),
                    entities=[ExtractedEntity(name=str(e["name"]), type=str(e["type"]), observations=list(e["observations"])) for e in raw["entities"]],
                    relations=[ExtractedRelation(source="아더", target="런던", type="located_in")],
                    raw_response=json.dumps(raw, ensure_ascii=False),
                    model="old-m",
                    prompt_version="extract-v14",
                )

        long_raw = ("서론 문단입니다. " * 60) + " 중반부에 아더 왕이 등장한다. " + ("후속 설명입니다. " * 60)
        doc_old = Document(id="doc_old", title="Arthurian Notes", url="https://example.com/arthur", raw_text=long_raw, source_type="web", content_hash="h_old")
        rep_old = ingest("z", conn=conn, provider=_OldProvider(), vstore=vstore, prefetched=doc_old, kb_id=0, settings=s)
        assert rep_old.error is None

        # Pre-curate the observation proposition on 아더 before running judge_document to verify skip/preserve.
        arthur_id = str(conn.execute("SELECT id FROM entities WHERE kb_id=0 AND name='아더'").fetchone()["id"])
        arthur_obs_pid = str(conn.execute("SELECT id FROM propositions WHERE kb_id=0 AND subject_entity_id=? AND predicate='observation'", (arthur_id,)).fetchone()["id"])
        worldview_mod.set_proposition_worldview(conn, kb_id=0, proposition_id=arthur_obs_pid, worldview="real")
        conn.commit()

        captured: list[WorldviewJudgementRequest] = []

        class _JudgeFake:
            name = "fake-judge"
            model = "fake-m"

            def judge_worldview(self, request: WorldviewJudgementRequest, *, document_id: str | None = None) -> WorldviewJudgement:
                captured.append(request)
                ans = {
                    "entities": [
                        {"index": 0, "worldview": "fictional", "fictional_observation_indexes": [0]},
                        {"index": 1, "worldview": "real", "fictional_observation_indexes": []},
                    ],
                    "relations": [{"index": 0, "worldview": "fictional"}],
                }
                res = parse_worldview_judgement(json.dumps(ans))
                res.model = self.model
                res.prompt_version = WORLDVIEW_JUDGE_PROMPT_VERSION
                return res

        jres = wj.judge_document(conn, kb_id=0, document_id="doc_old", provider=_JudgeFake())
        assert jres.status == wj.STATUS_JUDGED
        assert len(captured) == 1
        req = captured[0]
        assert req.title == "Arthurian Notes"
        assert req.source_url == "https://example.com/arthur"
        assert req.context_windows and sum(len(w) for w in req.context_windows) <= 1600
        assert any("아더" in w for w in req.context_windows)
        prompt_text = judge_worldview_prompt(req)
        assert "TITLE: Arthurian Notes" in prompt_text
        assert "SOURCE_URL: https://example.com/arthur" in prompt_text
        assert "DOCUMENT_EXCERPTS:" in prompt_text

        # 아더 entity was unjudged -> llm_judged; 런던 was human_curated -> stays fictional/human_curated!
        arthur_row = conn.execute("SELECT worldview, worldview_source FROM entities WHERE id=?", (arthur_id,)).fetchone()
        london_row = conn.execute("SELECT worldview, worldview_source FROM entities WHERE id=?", (ent_row["id"],)).fetchone()
        assert (arthur_row["worldview"], arthur_row["worldview_source"]) == ("fictional", "llm_judged")
        assert (london_row["worldview"], london_row["worldview_source"]) == ("fictional", "human_curated")

        # Pre-curated observation proposition stayed real/human_curated; relation got llm_judged!
        arthur_obs_row = conn.execute("SELECT worldview, worldview_source FROM propositions WHERE id=?", (arthur_obs_pid,)).fetchone()
        assert (arthur_obs_row["worldview"], arthur_obs_row["worldview_source"]) == ("real", "human_curated")
        rel_ev_row = conn.execute(
            "SELECT pe.worldview, pe.worldview_source FROM proposition_evidence pe JOIN propositions p ON p.id=pe.proposition_id WHERE p.kb_id=0 AND p.predicate='located_in' AND pe.document_id='doc_old'",
        ).fetchone()
        assert (rel_ev_row["worldview"], rel_ev_row["worldview_source"]) == ("fictional", "llm_judged")
    finally:
        conn.close()


def test_qa_context_marks_worldview_disputed_in_personal_kb() -> None:
    conn = _open_mem()
    try:
        dbm.insert_document(conn, Document(id="d1", url="https://example.com/1", title="D1", raw_text="x", content_hash="h1"), kb_id=1)
        dbm.insert_document(conn, Document(id="d2", url="https://example.com/2", title="D2", raw_text="y", content_hash="h2"), kb_id=1)
        ent_a = Entity(id="ea", type="Place", name="Atlantis", worldview="real")
        ent_b = Entity(id="eb", type="Person", name="Plato", worldview="real")
        dbm.upsert_entity(conn, ent_a, kb_id=1)
        dbm.upsert_entity(conn, ent_b, kb_id=1)

        obs_prop = dbm.upsert_proposition(conn, kb_id=1, subject_entity_id="ea", predicate="observation", literal_text="Located beyond the Pillars of Hercules", origin="asserted")
        dbm.add_proposition_evidence(conn, proposition_id=str(obs_prop["id"]), kb_id=1, document_id="d1", worldview="real", worldview_source="extracted")
        dbm.add_proposition_evidence(conn, proposition_id=str(obs_prop["id"]), kb_id=1, document_id="d2", worldview="fictional", worldview_source="extracted")

        dbm.upsert_relation(conn, Relation(id="r1", type="related_to", source_id="ea", target_id="eb", sources=["d1"]), kb_id=1, worldview="real", worldview_source="extracted")
        dbm.upsert_relation(conn, Relation(id="r1b", type="related_to", source_id="ea", target_id="eb", sources=["d2"]), kb_id=1, worldview="fictional", worldview_source="extracted")

        ctx = _build_context(conn, [SearchHit(entity=ent_a, score=1.0)], kb_id=1)
        assert "Located beyond the Pillars of Hercules [worldview disputed]" in ctx
        assert "rel: Atlantis ->related_to-> Plato [worldview disputed]" in ctx

        # Also verify [fiction] + [worldview disputed] when proposition's resolved worldview is fictional (e.g. direct/custom row).
        conn.execute("UPDATE propositions SET worldview='fictional' WHERE id=?", (obs_prop["id"],))
        ctx_fict = _build_context(conn, [SearchHit(entity=ent_a, score=1.0)], kb_id=1)
        assert "- [fiction] Located beyond the Pillars of Hercules [worldview disputed]" in ctx_fict

        # Shared KB context does not emit per-unit [worldview disputed] marker.
        dbm.upsert_entity(conn, ent_a, kb_id=2)
        obs_shared = dbm.upsert_proposition(conn, kb_id=2, subject_entity_id="ea", predicate="observation", literal_text="Shared fact", origin="asserted")
        conn.execute("UPDATE propositions SET worldview_disputed = 1 WHERE id=?", (obs_shared["id"],))
        ctx_shared = _build_context(conn, [SearchHit(entity=ent_a, score=1.0)], kb_id=2)
        assert "[worldview disputed]" not in ctx_shared
    finally:
        conn.close()
