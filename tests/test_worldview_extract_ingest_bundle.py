"""Unit and integration tests for M2.3: worldview-scoped prompts (extract-v10), providers, resolver, ingest pipeline/client extraction, retrieval guards, and graph bundle v5."""

from __future__ import annotations

import io
import json
import sqlite3
import tarfile
import time
from argparse import Namespace
from contextlib import contextmanager
from pathlib import Path
import tempfile
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from compression import zstd
from pydantic import ValidationError

from claire.cli import build_parser, cmd_export_graph, cmd_import_graph
from claire.collaboration.worldview import Worldview, WorldviewFirewallError, effective_worldview
from claire.core.config import Settings
from claire.extract.gemini_provider import GeminiProvider
from claire.extract.prompts import (
    PROMPT_VERSION,
    build_extraction_prompt_bundle,
    extract_system_prompt,
    judge_gate_prompt,
    judge_relationship_prompt,
    judge_same_entity_prompt,
    research_prompt,
)
from claire.extract.provider import (
    ExtractedEntity,
    ExtractionResult,
    FeatureRoutedProvider,
    MergeCandidate,
    MockProvider,
    RelationCandidate,
    RelationJudgement,
    ResearchJudgement,
)
from claire.extract.resolver import resolve_or_create
from claire.ingest import client_extraction as ce
from claire.ingest.pipeline import ingest
from claire.ingest.service import IngestService
from claire.ontology.base import Document, Entity
from claire.ontology.registry import ontology_prompt_block
from claire.ops.graph_bundle import (
    GRAPH_BUNDLE_FORMAT_VERSION,
    GraphBundleInfo,
    create_graph_bundle,
    import_graph_bundle,
)
from claire.retrieval.query import SearchHit, _build_context, search
from claire.retrieval.research import contextual_research
from claire.store import accounts as accounts_store
from claire.store import db as dbm
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.vectors import VectorStore


def _make_settings(tmp_path: Path, *, kb_id: int = 0) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        _env_file=None,
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN="http://127.0.0.1:8765",
        kb_id=kb_id,
    )


def _valid_client_payload(*, entities: list[dict] | None = None, relations: list[dict] | None = None) -> dict:
    return {
        "schema_version": ce.CLIENT_EXTRACTION_SCHEMA_VERSION,
        "summary": "가상의 연대기에서 갑이 비밀 조직과 접촉해 유물을 탐색했다.",
        "detail": "= 연대기 기록\n\n== 주요 인물\n\n갑은 가상의 도시에서 비밀 조직과 접촉하였다.\n",
        "key_claims": ["갑은 가상의 도시에서 유물을 탐색했다."],
        "entities": entities or [
            {"name": "갑", "type": "Person", "aliases": ["Gap"], "observations": ["연대기의 주인공 인물"], "based_on": ["wd:Q999999"]},
        ],
        "relations": relations or [],
        "model": "gemini-3.8-flash",
    }


def _repack_bundle_as_v4(v5_path: Path, v4_path: Path) -> None:
    with tarfile.open(fileobj=zstd.ZstdFile(v5_path, "rb"), mode="r|") as tar_in:
        members: list[tuple[str, bytes]] = []
        for m in tar_in:
            f = tar_in.extractfile(m)
            if f is None:
                continue
            members.append((m.name, f.read()))
    with tempfile_dir() as tmp_dir:
        db_bytes = b""
        manifest_obj: dict = {}
        manifest_name = ""
        db_name = ""
        for name, raw in members:
            if name.endswith("manifest.json"):
                manifest_name = name
                manifest_obj = json.loads(raw.decode("utf-8"))
            elif name.endswith("graph_export.db"):
                db_name = name
                db_bytes = raw
        export_db = tmp_dir / "graph_export.db"
        export_db.write_bytes(db_bytes)
        conn = sqlite3.connect(str(export_db))
        conn.execute("DROP TABLE IF EXISTS kb_metadata")
        conn.commit()
        conn.close()
        new_db_bytes = export_db.read_bytes()
        import hashlib

        manifest_obj["bundle_version"] = 4
        manifest_obj.pop("knowledge_type", None)
        manifest_obj.pop("effective_knowledge_type", None)
        manifest_obj["graph_export_sha256"] = hashlib.sha256(new_db_bytes).hexdigest()
        new_manifest_bytes = json.dumps(manifest_obj, indent=2, ensure_ascii=False).encode("utf-8")
        with open(v4_path, "wb") as f_out:
            with zstd.ZstdFile(f_out, "wb", level=3) as zw:
                with tarfile.open(fileobj=zw, mode="w|") as tar_out:
                    for arcname, payload in ((manifest_name, new_manifest_bytes), (db_name, new_db_bytes)):
                        ti = tarfile.TarInfo(name=arcname)
                        ti.size = len(payload)
                        ti.mode = 0o644
                        tar_out.addfile(ti, io.BytesIO(payload))


@contextmanager
def tempfile_dir():
    with tempfile.TemporaryDirectory() as d:
        yield Path(d)


# --- 1. Prompts (extract-v10) ---


def test_extract_v10_worldview_prompts_and_fail_closed():
    assert PROMPT_VERSION == "extract-v14"
    schema = ExtractionResult.extraction_json_schema()
    assert "worldview_hint" in schema["required"]
    assert "worldview_hint" in schema["properties"]
    assert MockProvider().extract(Document(id="d_mock_wv", title="T", raw_text="Body", source_type="text", content_hash="h_mock_wv")).worldview_hint is None

    real_sys = extract_system_prompt("{ontology}", worldview="real")
    fic_sys = extract_system_prompt("{ontology}", worldview="fictional")
    assert "AI/software tools and research" in real_sys
    assert "AI/software tools and research" not in fic_sys
    assert "fictional or narrative knowledge base" in fic_sys
    assert "FICTIONAL CANON GROUNDING" in fic_sys
    assert "NON-BODY & REFERENCE LIST EXCLUSION" in real_sys
    assert "NON-BODY & REFERENCE LIST EXCLUSION" in fic_sys

    rc = RelationCandidate(entity_a_name="갑", entity_a_type="Person", entity_a_observations=["주인공"], entity_b_name="을", entity_b_type="Person", entity_b_observations=["조력자"], context="가상 연대기")
    real_rel_prompt = judge_relationship_prompt(rc, worldview="real")
    fic_rel_prompt = judge_relationship_prompt(rc, worldview="fictional")
    assert "established real-world facts" in real_rel_prompt
    assert "established real-world facts" not in fic_rel_prompt
    assert "AI and software engineering" not in fic_rel_prompt
    assert "strictly within the provided fictional context and observations" in fic_rel_prompt
    assert "Do NOT import real-world facts or real-world biographies unless explicitly stated in the context." in fic_rel_prompt

    mc = MergeCandidate(new_name="갑", new_type="Person", new_observations=["가상 연대기 인물"], cand_name="실존인물", cand_type="Person", cand_observations=["실제 역사 인물"])
    real_same_prompt = judge_same_entity_prompt(mc, worldview="real")
    fic_same_prompt = judge_same_entity_prompt(mc, worldview="fictional")
    assert "FICTIONAL VS REAL-WORLD MODELING" not in real_same_prompt
    assert "FICTIONAL VS REAL-WORLD MODELING" in fic_same_prompt
    assert "갑" in fic_same_prompt
    assert "DIFFERENT" in fic_same_prompt

    fic_research = research_prompt("갑", "가상 연대기 맥락", worldview="fictional")
    assert "documented lore" in fic_research
    assert "INSUFFICIENT" in fic_research
    fic_gate = judge_gate_prompt("갑", "가상 연대기 맥락", "보고서", worldview="fictional")
    assert "worldview_aligned" in fic_gate

    bundle_fic = build_extraction_prompt_bundle(ontology_prompt_block(), template="standard", worldview="fictional")
    assert bundle_fic["prompt_version"] == PROMPT_VERSION
    assert "FICTIONAL CANON GROUNDING" in bundle_fic["extract_system_prompt"]

    bad_mixed: Any = "mixed"
    bad_unknown: Any = "unknown"
    with pytest.raises(ValueError, match="invalid worldview"):
        extract_system_prompt("{ontology}", worldview=bad_mixed)
    with pytest.raises(ValueError, match="invalid worldview"):
        judge_relationship_prompt(rc, worldview=bad_unknown)


# --- 2. Providers & ResearchJudgement ---


def test_providers_worldview_routing_and_judge_gate_fail_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    rj = ResearchJudgement(relevance=0.9, quality=0.9)
    assert rj.worldview_aligned is True

    mock = MockProvider()
    assert mock.judge_gate("q", "ctx", "rep", worldview="real")["worldview_aligned"] is True
    assert mock.judge_gate("q", "ctx", "rep", worldview="fictional")["worldview_aligned"] is False

    # GeminiProvider.judge_gate fails closed if fictional JSON omits worldview_aligned or errors.
    gp = object.__new__(GeminiProvider)
    gp.model = "gemini-3.8-flash"
    gp.effort = "low"
    gp.max_retries = 0
    gp.min_interval = 0.0
    gp.client = MagicMock()
    setattr(gp, "_call", lambda fn, *, bucket=None, min_interval=None: fn())
    gp.client.interactions.create.return_value = SimpleNamespace(output_text='{"relevance":0.95,"quality":0.9,"same_subject":true,"interpretation":"x","reason":"y"}')
    res_real = gp.judge_gate("q", "ctx", "rep", worldview="real")
    res_fic_omitted = gp.judge_gate("q", "ctx", "rep", worldview="fictional")
    assert res_real["worldview_aligned"] is True
    assert res_fic_omitted["worldview_aligned"] is False

    gp.client.interactions.create.side_effect = ValueError("bad json")
    res_err = gp.judge_gate("q", "ctx", "rep", worldview="fictional")
    assert res_err["worldview_aligned"] is False and res_err["relevance"] == 0.0

    # FeatureRoutedProvider forwards worldview only when accepted by slot provider.
    calls: list[tuple[str, str | None]] = []

    class _LegacySlotProvider:
        name = "legacy"
        model = "legacy-m"

        def extract(self, doc: Document, ontology_block: str = "") -> ExtractionResult:
            calls.append(("extract", None))
            return ExtractionResult(summary="s", entities=[], relations=[])

        def judge_same_entity(self, mc: MergeCandidate, *, document_id: str | None = None) -> bool:
            calls.append(("judge_same_entity", None))
            return False

        def judge_relationship(self, rc: RelationCandidate, *, document_id: str | None = None) -> RelationJudgement:
            calls.append(("judge_relationship", None))
            return RelationJudgement(has_relation=False)

        def research(self, query: str, context: str) -> dict:
            calls.append(("research", None))
            return {"report": "ok", "sources": []}

        def judge_gate(self, query: str, context: str, report: str) -> dict:
            calls.append(("judge_gate", None))
            return {"relevance": 0.9, "quality": 0.9, "worldview_aligned": False}

        def summarize_search(self, query: str, context: str) -> str:
            calls.append(("summarize_search", None))
            return "ok"

    class _WorldviewSlotProvider(_LegacySlotProvider):
        def extract(self, doc: Document, ontology_block: str = "", *, worldview: str = "real") -> ExtractionResult:
            calls.append(("extract_wv", worldview))
            return ExtractionResult(summary="s", entities=[], relations=[])

        def research(self, query: str, context: str, *, worldview: str = "real") -> dict:
            calls.append(("research_wv", worldview))
            return {"report": "ok", "sources": []}

    import claire.extract.provider as provider_mod

    s = _make_settings(tmp_path)
    s = s.model_copy(update={"feature_routing": {"extract_graph": {"provider": "mock", "model": "m"}}})
    monkeypatch.setattr(provider_mod, "_build_direct_provider", lambda _s: _LegacySlotProvider())
    routed_legacy = FeatureRoutedProvider(s)
    doc = Document(id="d1", title="T", raw_text="Body", source_type="text", content_hash="h1")
    routed_legacy.extract(doc, worldview="fictional")
    routed_legacy.judge_same_entity(MergeCandidate(new_name="A", new_type="Person", cand_name="B", cand_type="Person"), worldview="fictional")
    routed_legacy.judge_relationship(RelationCandidate(entity_a_name="A", entity_a_type="Person", entity_b_name="B", entity_b_type="Person"), worldview="fictional")
    routed_legacy.research("q", "ctx", worldview="fictional")
    routed_legacy.judge_gate("q", "ctx", "rep", worldview="fictional")
    routed_legacy.summarize_search("q", "ctx", worldview="fictional")
    assert all(wv is None for _, wv in calls)

    calls.clear()
    monkeypatch.setattr(provider_mod, "_build_direct_provider", lambda _s: _WorldviewSlotProvider())
    routed_wv = FeatureRoutedProvider(s)
    routed_wv.extract(doc, worldview="fictional")
    routed_wv.research("q", "ctx", worldview="fictional")
    assert calls == [("extract_wv", "fictional"), ("research_wv", "fictional")]


# --- 3 & 4 & 5. Client extraction C4 schema, spec, props hydration, based_on vs same_as ---


def test_client_extraction_c4_based_on_spec_and_props_hydration(tmp_path: Path):
    # C4 sealed model: extra forbidden, strict types
    with pytest.raises(ValidationError):
        ce.ClientExtractionPayload.model_validate({**_valid_client_payload(), "unexpected": 1})
    with pytest.raises(ValidationError):
        ce.ClientExtractionPayload.model_validate({**_valid_client_payload(entities=[{"name": "갑", "type": "Person", "same_as": ["wd:Q999999"]}])})

    spec_fic = ce.get_extraction_spec("fictional")
    assert spec_fic["ontology"]["worldview"] == "fictional"
    assert "FICTIONAL CANON GROUNDING" in spec_fic["prompts"]["extract_system_prompt"]
    bad_wv: Any = "mixed"
    with pytest.raises(ce.ClientExtractionError) as exc_info:
        ce.get_extraction_spec(bad_wv)
    assert exc_info.value.code == "invalid_worldview"

    s = _make_settings(tmp_path)
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    km = KnowledgeBaseManager(s)
    fic_kb = km.define_kb("Chronicle Fiction", account_id=1, is_personal=False, knowledge_type="fictional")

    # Seed existing fictional entity with custom props + stale same_as to test props hydration & same_as stripping.
    existing = Entity(id="ent_gap", type="Person", name="갑", aliases=[], props={"canon_role": "protagonist", "same_as": ["wd:Q12345"]}, observations=["초기 설정"], sources=["doc_0"])
    dbm.upsert_entity(conn, existing, kb_id=fic_kb.id)
    doc = Document(id="doc_fic_1", url="https://example.com/fiction/chronicle-gap", title="Chronicle Gap", raw_text="갑은 가상의 도시에서 비밀 조직과 접촉하였다.", source_type="web", content_hash="h_fic_1")
    dbm.insert_document(conn, doc, kb_id=fic_kb.id, extraction_status="pending", raw_chars=len(doc.raw_text))
    conn.execute("UPDATE documents SET worldview_hint='fictional', claim_token=?, lease_expires_at=?, claimed_by_client_id=? WHERE id=? AND kb_id=?", ("tok1", time.time() + 300, "client1", doc.id, fic_kb.id))
    conn.commit()
    conn.close()

    # Invalid based_on and >10 based_on fail validation in dry_run.
    bad_res = ce.submit_client_extraction(
        s.db_file,
        kb_id=fic_kb.id,
        account_id=1,
        document_id=doc.id,
        claim_token="tok1",
        expected_content_hash="h_fic_1",
        payload=_valid_client_payload(entities=[{"name": "갑", "type": "Person", "based_on": ["not:an-id"]}]),
        dry_run=True,
        root_settings=s,
    )
    assert bad_res["ok"] is False
    assert any(e["code"] == "invalid_based_on" for e in bad_res["errors"])

    too_many = [f"wd:Q{i + 1}" for i in range(11)]
    too_many_res = ce.submit_client_extraction(
        s.db_file,
        kb_id=fic_kb.id,
        account_id=1,
        document_id=doc.id,
        claim_token="tok1",
        expected_content_hash="h_fic_1",
        payload=_valid_client_payload(entities=[{"name": "갑", "type": "Person", "based_on": too_many}]),
        dry_run=True,
        root_settings=s,
    )
    assert too_many_res["ok"] is False
    assert any(e["code"] == "based_on_too_many" for e in too_many_res["errors"])

    # Submit referencing existing entity_id: preserves canon_role (props hydration fix!), strips same_as, persists based_on!
    ok_res = ce.submit_client_extraction(
        s.db_file,
        kb_id=fic_kb.id,
        account_id=1,
        document_id=doc.id,
        claim_token="tok1",
        expected_content_hash="h_fic_1",
        payload=_valid_client_payload(
            entities=[
                {"name": "갑", "type": "Person", "entity_id": "ent_gap", "observations": ["유물을 탐색한다"], "based_on": ["wd:Q999999"]},
                {"name": "비밀결사", "type": "Org", "observations": ["가상의 조직"], "based_on": ["wd:Q888888"]},
            ]
        ),
        dry_run=False,
        root_settings=s,
    )
    assert ok_res["committed"] is True

    check_conn = dbm.connect_existing(s.db_file, readonly=True)
    gap_after = dbm.get_entity(check_conn, "ent_gap", kb_id=fic_kb.id)
    assert gap_after is not None
    assert gap_after.props["canon_role"] == "protagonist"
    assert "same_as" not in gap_after.props
    assert gap_after.props["based_on"] == ["wd:Q999999"]
    org_after = dbm.find_entities_by_norm(check_conn, "비밀결사", kb_id=fic_kb.id)[0]
    assert "same_as" not in org_after.props
    assert org_after.props["based_on"] == ["wd:Q888888"]
    check_conn.close()


# --- 6. Resolver based_on non-merge & same_as isolation ---


def test_resolver_based_on_non_merge_and_same_as_isolation(tmp_path: Path):
    s = _make_settings(tmp_path)
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    km = KnowledgeBaseManager(s)
    fic_kb = km.define_kb("Fictional Lore", account_id=1, is_personal=False, knowledge_type="fictional")
    vstore = VectorStore(conn, "brute", kb_id=fic_kb.id)

    # Historical figure in fictional KB (entered via real -> fictional) with same_as stripped, vs character 갑 with based_on=["wd:Q999999"]
    r1 = resolve_or_create(
        conn,
        vstore,
        name="역사 인물",
        etype="Person",
        aliases=[],
        observations=["실제 역사 기록"],
        document_id="doc_real_bio",
        kb_id=fic_kb.id,
        props={"same_as": ["wd:Q999999"]},
        worldview="fictional",
    )
    assert r1.created is True
    assert "same_as" not in r1.entity.props

    r2 = resolve_or_create(
        conn,
        vstore,
        name="갑",
        etype="Person",
        aliases=[],
        observations=["역사 인물을 모티브로 한 가상 캐릭터"],
        document_id="doc_fic_story",
        kb_id=fic_kb.id,
        props={"based_on": ["wd:Q999999", "invalid:id", "wd:Q999999"]},
        worldview="fictional",
    )
    assert r2.created is True
    assert r2.entity.id != r1.entity.id
    assert r2.entity.props["based_on"] == ["wd:Q999999"]

    # Merge on 갑 adds normalized sorted based_on and keeps same_as absent.
    r3 = resolve_or_create(
        conn,
        vstore,
        name="갑",
        etype="Person",
        aliases=[],
        observations=["두 번째 등장"],
        document_id="doc_fic_story_2",
        kb_id=fic_kb.id,
        props={"same_as": ["wd:Q111111"], "based_on": ["isbn:9780123456789"]},
        worldview="fictional",
    )
    assert r3.created is False
    assert "same_as" not in r3.entity.props
    assert r3.entity.props["based_on"] == ["isbn:9780123456789", "wd:Q999999"]
    conn.close()


# --- 7. Pipeline worldview resolution & personal KB recompute without active themes ---


def test_pipeline_worldview_resolution_and_personal_recompute(tmp_path: Path):
    from claire.ingest.pipeline import IngestReport, _extract_resolve_store_impl

    s = _make_settings(tmp_path)
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    vstore = VectorStore(conn, "brute", kb_id=0)

    seen_worldviews: list[str] = []

    class _TrackingProvider(MockProvider):
        def extract(self, doc: Document, ontology_block: str = "", *, worldview: Worldview = "real", reference_lexicon: str = "") -> ExtractionResult:
            seen_worldviews.append(f"extract:{worldview}")
            return super().extract(doc, ontology_block, worldview=worldview, reference_lexicon=reference_lexicon)

        def judge_same_entity(self, mc: MergeCandidate, *, document_id: str | None = None, worldview: Worldview = "real") -> bool:
            seen_worldviews.append(f"same:{worldview}")
            return super().judge_same_entity(mc, document_id=document_id, worldview=worldview)

        def judge_relationship(self, rc: RelationCandidate, *, document_id: str | None = None, worldview: Worldview = "real") -> RelationJudgement:
            seen_worldviews.append(f"rel:{worldview}")
            return super().judge_relationship(rc, document_id=document_id, worldview=worldview)

    # Mixed worldview_hint maps to "fictional" prompt worldview and flips personal KB even with 0 active themes.
    doc_mixed = Document(id="doc_mixed_1", title="Mixed Doc", raw_text="가상과 현실이 섞인 문서", source_type="text", content_hash="h_m1")
    dbm.insert_document(conn, doc_mixed, kb_id=0, extraction_status="pending", raw_chars=len(doc_mixed.raw_text))
    conn.execute("UPDATE documents SET worldview_hint='mixed' WHERE id=? AND kb_id=0", (doc_mixed.id,))
    conn.commit()
    rep = IngestReport(document_id=doc_mixed.id, title=doc_mixed.title or "")
    ok, err = _extract_resolve_store_impl(conn, _TrackingProvider(), vstore, doc_mixed, rep, kb_id=0, settings=s)
    assert ok is True and err is None
    assert "extract:fictional" in seen_worldviews
    assert effective_worldview(conn, 0) == "fictional"

    # Legacy provider double without worldview kwarg still runs cleanly via _accepts_kwarg.
    class _LegacyDouble:
        name = "legacy"
        model = "legacy-m"

        def has_embed_capability(self) -> bool:
            return False

        def extract(self, doc: Document, ontology_block: str = "") -> ExtractionResult:
            return ExtractionResult(summary="요약", entities=[ExtractedEntity(name="유물A", type="Concept", observations=["설명"])], relations=[])

        def render_detail(self, doc: Document, format: str = "adoc", focus: str | None = None, *, template: str) -> str:
            return "= Detail\n\nBody"

    legacy_prov: Any = _LegacyDouble()
    doc_fic2 = Document(id="doc_fic_2", title="Fic 2", raw_text="유물A 설명", source_type="text", content_hash="h_f2")
    rep2 = ingest("y", conn=conn, provider=legacy_prov, vstore=vstore, prefetched=doc_fic2, kb_id=0, settings=s)
    assert rep2.error is None
    conn.close()


# --- 8. Contextual Research web-grounding guard ---


def test_contextual_research_fictional_fail_closed_and_allow_override(tmp_path: Path):
    s = _make_settings(tmp_path)
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    km = KnowledgeBaseManager(s)
    fic_kb = km.define_kb("Fictional World", account_id=1, is_personal=False, knowledge_type="fictional")
    dbm.insert_document(conn, Document(id="d_fic", title="Chronicle", raw_text="갑의 모험", source_type="web", content_hash="h_dfic"), kb_id=fic_kb.id)
    dbm.upsert_entity(conn, Entity(id="e_gap", type="Person", name="갑", observations=["가상 인물"], sources=["d_fic"]), kb_id=fic_kb.id)
    conn.commit()
    conn.close()

    fic_settings = km.get_settings_for_kb(fic_kb.id, s)

    # 1) MockProvider defaults worldview_aligned=False on fictional -> held_fictional_web_grounding
    res1 = contextual_research(fic_settings, MockProvider(), query="갑의 동료", node_id="e_gap")
    assert res1["added"] is False
    assert res1["verdict"] == "held_fictional_web_grounding"
    assert res1["relevance"] >= 0.7 and res1["quality"] >= 0.6

    # 2) Omitted worldview_aligned -> fails closed
    class _OmittedAlignedProvider(MockProvider):
        def judge_gate(self, query: str, context: str, report: str, *, worldview: str = "real") -> dict:
            return {"relevance": 0.95, "quality": 0.9, "interpretation": "interp", "reason": "ok"}

    res2 = contextual_research(fic_settings, _OmittedAlignedProvider(), query="갑의 동료", node_id="e_gap", allow_fictional_web_ingest=True)
    assert res2["added"] is False
    assert res2["verdict"] == "held_fictional_web_grounding"

    # 3) worldview_aligned=True WITHOUT allow_fictional_web_ingest=True -> held
    class _AlignedProvider(MockProvider):
        def judge_gate(self, query: str, context: str, report: str, *, worldview: str = "real") -> dict:
            return {"relevance": 0.95, "quality": 0.9, "worldview_aligned": True, "interpretation": "interp", "reason": "ok"}

    res3 = contextual_research(fic_settings, _AlignedProvider(), query="갑의 동료", node_id="e_gap", allow_fictional_web_ingest=False)
    assert res3["added"] is False
    assert res3["verdict"] == "held_fictional_web_grounding"

    # 4) BOTH worldview_aligned=True AND allow_fictional_web_ingest=True -> allowed!
    res4 = contextual_research(fic_settings, _AlignedProvider(), query="갑의 동료", node_id="e_gap", allow_fictional_web_ingest=True)
    assert res4["added"] is True
    assert res4["verdict"] == "그래프에 추가됨"


# --- 9. Query worldview metadata and readonly safety ---


def test_query_worldview_metadata_and_readonly_safety(tmp_path: Path):
    s = _make_settings(tmp_path)
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    km = KnowledgeBaseManager(s)
    fic_kb = km.define_kb("Fiction Search", account_id=1, is_personal=False, knowledge_type="fictional")
    ent = Entity(type="Person", name="갑", observations=["가상 캐릭터"], sources=["d1"])
    dbm.upsert_entity(conn, ent, kb_id=fic_kb.id)
    conn.commit()
    before_dump = list(conn.iterdump())
    conn.close()

    ro_conn = dbm.connect_existing(s.db_file, readonly=True)
    try:
        vstore = VectorStore(ro_conn, "brute", kb_id=fic_kb.id)
        seen: list[tuple[str, str]] = []

        class _WvSearchProvider(MockProvider):
            def summarize_search(self, query: str, context: str, *, worldview: str = "real") -> str:
                seen.append((worldview, context))
                return "요약 응답"

        res = search(ro_conn, vstore, _WvSearchProvider(), "갑", summarize=True, mode="hybrid", kb_id=fic_kb.id)
        assert res.worldview == "fictional"
        assert res.answer == "요약 응답"
        assert len(seen) == 1 and seen[0][0] == "fictional"
        assert "[WORLDVIEW: fictional]" in seen[0][1]
        assert list(ro_conn.iterdump()) == before_dump

        ctx_real = _build_context(ro_conn, [SearchHit(entity=ent, score=1.0, via=["fts"])], kb_id=0)
        assert "[WORLDVIEW: fictional]" not in ctx_real
    finally:
        ro_conn.close()


# --- 10. Graph Bundle v5, v4 compat, firewall, and CLI public KB number ---


def test_graph_bundle_v5_v4_compat_firewall_and_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    assert GRAPH_BUNDLE_FORMAT_VERSION == 6
    s = _make_settings(tmp_path)
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    km = KnowledgeBaseManager(s)
    fic_kb = km.define_kb("Chronicle Export", account_id=1, is_personal=False, knowledge_type="fictional")
    real_kb = km.define_kb("Real Export", account_id=1, is_personal=False, knowledge_type="real")

    # Seed fictional shared KB with visible contribution
    now = time.time()
    doc_id = "doc_exp_fic"
    conn.execute("INSERT INTO documents (id, kb_id, title, url, source_type, raw_text, fetched_at, hidden) VALUES (?, ?, 'Chronicle', 'https://example.com/fic', 'web', 'raw', ?, 0)", (doc_id, fic_kb.id, now))
    conn.execute("INSERT INTO entities (id, kb_id, type, name, norm_name, props, observations, sources, created_at, updated_at) VALUES ('e_exp_1', ?, 'Person', '갑', '갑', '{\"based_on\":[\"wd:Q999999\"]}', '[\"인물\"]', ?, ?, ?)", (fic_kb.id, json.dumps([doc_id]), now, now))
    from claire.store import kb_collab

    kb_collab.add_contribution(conn, kb_id=fic_kb.id, document_id=doc_id, origin="direct", state="visible", contributor_account_id=1, approved_at=now, now=now)
    conn.commit()
    conn.close()

    # Export v6 using public KB number
    assert fic_kb.number is not None
    info = create_graph_bundle(s, kb_id=fic_kb.number)
    assert info.kb_id == fic_kb.id
    assert info.bundle_version == GRAPH_BUNDLE_FORMAT_VERSION
    assert info.knowledge_type == "fictional"
    assert info.effective_knowledge_type == "fictional"
    d = info.to_dict()
    assert d["bundle_version"] == GRAPH_BUNDLE_FORMAT_VERSION and d["knowledge_type"] == "fictional" and d["effective_knowledge_type"] == "fictional"
    assert GraphBundleInfo.from_dict(d).effective_knowledge_type == "fictional"

    # Inspect archive manifest.json & kb_metadata
    extracted_dir = tmp_path / "ext_v5"
    extracted_dir.mkdir()
    with tarfile.open(fileobj=zstd.ZstdFile(info.filepath, "rb"), mode="r|") as tar:
        tar.extractall(path=extracted_dir, filter="data")
    manifest = json.loads(next(extracted_dir.rglob("manifest.json")).read_text(encoding="utf-8"))
    assert manifest["bundle_version"] == GRAPH_BUNDLE_FORMAT_VERSION
    assert manifest["knowledge_type"] == "fictional"
    assert manifest["effective_knowledge_type"] == "fictional"
    exp_conn = sqlite3.connect(str(next(extracted_dir.rglob("graph_export.db"))))
    exp_conn.row_factory = sqlite3.Row
    kb_meta_rows = exp_conn.execute("SELECT * FROM kb_metadata").fetchall()
    exp_conn.close()
    assert len(kb_meta_rows) == 1
    assert dict(kb_meta_rows[0]) == {"kb_id": fic_kb.id, "is_personal": 0, "knowledge_type": "fictional", "effective_knowledge_type": "fictional"}

    # Firewall blocks fictional -> real import into existing real KB
    with pytest.raises(WorldviewFirewallError):
        import_graph_bundle(s.db_file, info.filepath, target_kb_id=real_kb.id)

    # Fresh target DB initializes fictional KB cleanly on v5 import
    fresh_db = tmp_path / "fresh_target.db"
    imp_v5 = import_graph_bundle(fresh_db, info.filepath)
    assert imp_v5["effective_knowledge_type"] == "fictional"
    f_conn = dbm.connect_existing(fresh_db, readonly=True)
    assert effective_worldview(f_conn, fic_kb.id) == "fictional"
    f_conn.close()

    # v4 bundle compatibility: fails closed if target_kb_id is None; preserves fictional target when target_kb_id is given
    v4_bundle = tmp_path / "legacy_v4.tar.zst"
    _repack_bundle_as_v4(info.filepath, v4_bundle)
    with pytest.raises(ValueError, match="target_kb_id"):
        import_graph_bundle(tmp_path / "v4_fail.db", v4_bundle, target_kb_id=None)

    # CLI export-graph and import-graph with public KB numbers
    monkeypatch.setattr("claire.cli.get_settings", lambda: s)
    parser = build_parser()
    cli_out = tmp_path / "cli_out.tar.zst"
    assert cmd_export_graph(parser.parse_args(["export-graph", "-t", str(fic_kb.number), "-o", str(cli_out), "--json"])) == 0
    cli_exp_json = json.loads(capsys.readouterr().out)
    assert cli_exp_json["bundle_version"] == GRAPH_BUNDLE_FORMAT_VERSION and cli_exp_json["effective_knowledge_type"] == "fictional"

    # CLI import v4 into existing fictional KB by public number preserves fictional worldview
    assert cmd_import_graph(parser.parse_args(["import-graph", str(v4_bundle), "-t", str(fic_kb.number), "--json"])) == 0
    cli_imp_json = json.loads(capsys.readouterr().out)
    assert cli_imp_json["kb_id"] == fic_kb.id
    chk_conn = dbm.connect_existing(s.db_file, readonly=True)
    assert effective_worldview(chk_conn, fic_kb.id) == "fictional"
    chk_conn.close()

    # Unknown public KB number fails non-zero in CLI
    assert cmd_import_graph(parser.parse_args(["import-graph", str(v4_bundle), "-t", "999999999999999999", "--json"])) != 0


def test_cli_import_graph_v4_without_theme_fails_closed_and_protects_personal_kb(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    src_dir = tmp_path / "src"
    src_s = _make_settings(src_dir)
    src_conn = dbm.connect(src_s.db_file)
    dbm.init_db(src_conn)
    src_km = KnowledgeBaseManager(src_s)
    fic_kb = src_km.define_kb("Chronicle Source", account_id=1, is_personal=False, knowledge_type="fictional")
    now = time.time()
    src_conn.execute("INSERT INTO documents (id, kb_id, title, url, source_type, raw_text, fetched_at, hidden) VALUES ('doc_v4_src', ?, 'Chronicle', 'https://example.com/fic', 'web', 'raw', ?, 0)", (fic_kb.id, now))
    src_conn.execute("INSERT INTO entities (id, kb_id, type, name, norm_name, props, observations, sources, created_at, updated_at) VALUES ('e_v4_gap', ?, 'Person', '갑', '갑', '{\"based_on\":[\"wd:Q999999\"]}', '[\"인물\"]', '[\"doc_v4_src\"]', ?, ?)", (fic_kb.id, now, now))
    from claire.store import kb_collab

    kb_collab.add_contribution(src_conn, kb_id=fic_kb.id, document_id="doc_v4_src", origin="direct", state="visible", contributor_account_id=1, approved_at=now, now=now)
    src_conn.commit()
    src_conn.close()

    v5_info = create_graph_bundle(src_s, kb_id=fic_kb.id)
    v4_bundle = tmp_path / "legacy_v4_no_theme.tar.zst"
    _repack_bundle_as_v4(v5_info.filepath, v4_bundle)

    # Fresh target environment with personal KB 0 (real)
    dst_dir = tmp_path / "dst"
    dst_s = _make_settings(dst_dir)
    dst_conn = dbm.connect(dst_s.db_file)
    dbm.init_db(dst_conn)
    dst_conn.commit()
    dst_conn.close()

    monkeypatch.setattr("claire.cli.get_settings", lambda: dst_s)
    parser = build_parser()

    # 1. v4 without -t and without --target-db fails non-zero and leaves personal KB 0 untouched
    assert cmd_import_graph(parser.parse_args(["import-graph", str(v4_bundle), "--json"])) == 1
    capsys.readouterr()
    chk_conn = dbm.connect_existing(dst_s.db_file, readonly=True)
    assert chk_conn.execute("SELECT COUNT(*) FROM entities WHERE kb_id=0 AND name='갑'").fetchone()[0] == 0
    assert effective_worldview(chk_conn, 0) == "real"
    chk_conn.close()

    # 2. v4 without -t and WITH --target-db fails non-zero
    explicit_db = tmp_path / "explicit_target.db"
    assert cmd_import_graph(parser.parse_args(["import-graph", str(v4_bundle), "--target-db", str(explicit_db), "--json"])) == 1
    capsys.readouterr()

    # 3. v5 shared-KB bundle without -t and without --target-db routes to manifest["kb_id"], not personal KB 0
    assert cmd_import_graph(parser.parse_args(["import-graph", str(v5_info.filepath), "--json"])) == 0
    v5_out = json.loads(capsys.readouterr().out)
    assert v5_out["kb_id"] == fic_kb.id
    chk_conn2 = dbm.connect_existing(dst_s.db_file, readonly=True)
    assert chk_conn2.execute("SELECT COUNT(*) FROM entities WHERE kb_id=0 AND name='갑'").fetchone()[0] == 0
    assert chk_conn2.execute("SELECT COUNT(*) FROM entities WHERE kb_id=? AND name='갑'", (fic_kb.id,)).fetchone()[0] == 1
    assert effective_worldview(chk_conn2, fic_kb.id) == "fictional"
    chk_conn2.close()


def test_import_graph_bundle_real_to_fictional_normalizes_same_as_and_v4_rejects_missing_kb(tmp_path: Path):
    src_s = _make_settings(tmp_path / "src")
    conn = dbm.connect(src_s.db_file)
    dbm.init_db(conn)
    src_km = KnowledgeBaseManager(src_s)
    real_kb = src_km.define_kb("Real Source", account_id=1, is_personal=False, knowledge_type="real")
    now = time.time()
    from claire.store import kb_collab

    many_ids = [f"wd:Q{100 + i}" for i in range(11)]
    props_real = json.dumps({"same_as": many_ids, "based_on": ["isbn:9780123456789", "wd:Q100"], "canon_note": "keep"})
    conn.execute("INSERT INTO documents (id, kb_id, title, url, source_type, raw_text, fetched_at, hidden) VALUES ('doc_real_1', ?, 'Bio', 'https://example.com/bio', 'web', 'raw', ?, 0)", (real_kb.id, now))
    conn.execute("INSERT INTO entities (id, kb_id, type, name, norm_name, props, observations, sources, created_at, updated_at) VALUES ('ent_real_1', ?, 'Person', '역사 인물', '역사 인물', ?, '[\"실존 기록\"]', '[\"doc_real_1\"]', ?, ?)", (real_kb.id, props_real, now, now))
    kb_collab.add_contribution(conn, kb_id=real_kb.id, document_id="doc_real_1", origin="direct", state="visible", contributor_account_id=1, approved_at=now, now=now)
    conn.commit()
    conn.close()

    real_v5 = create_graph_bundle(src_s, kb_id=real_kb.id)

    dst_s = _make_settings(tmp_path / "dst")
    dst_conn = dbm.connect(dst_s.db_file)
    dbm.init_db(dst_conn)
    dst_km = KnowledgeBaseManager(dst_s)
    fic_kb = dst_km.define_kb("Fictional Target", account_id=1, is_personal=False, knowledge_type="fictional")
    dst_conn.close()

    # 1. real -> fictional import migrates same_as into sorted deduplicated capped based_on and strips same_as
    res = import_graph_bundle(dst_s.db_file, real_v5.filepath, target_kb_id=fic_kb.id)
    assert res["entities_count"] == 1
    chk_conn = dbm.connect_existing(dst_s.db_file, readonly=True)
    ent_after = dbm.get_entity(chk_conn, "ent_real_1", kb_id=fic_kb.id)
    assert ent_after is not None
    assert "same_as" not in ent_after.props
    assert ent_after.props["canon_note"] == "keep"
    assert len(ent_after.props["based_on"]) == 10
    assert ent_after.props["based_on"] == sorted(set(["isbn:9780123456789", *many_ids]))[:10]
    chk_conn.close()

    # 2. v4 bundle with explicit non-zero target_kb_id lacking a knowledge_bases row fails closed
    v4_real = tmp_path / "real_v4.tar.zst"
    _repack_bundle_as_v4(real_v5.filepath, v4_real)
    fresh_v4_db = tmp_path / "fresh_v4_missing_kb.db"
    with pytest.raises(ValueError, match="target knowledge base 5 does not exist"):
        import_graph_bundle(fresh_v4_db, v4_real, target_kb_id=5)
    chk_fresh = dbm.connect_existing(fresh_v4_db, readonly=True)
    assert chk_fresh.execute("SELECT COUNT(*) FROM entities WHERE kb_id=5").fetchone()[0] == 0
    assert chk_fresh.execute("SELECT COUNT(*) FROM knowledge_bases WHERE id=5").fetchone()[0] == 0
    chk_fresh.close()


def test_reconcile_kb_backfills_observations_idempotently_and_preserves_superseded(tmp_path: Path) -> None:
    from claire.store import inference as tbox_inference

    s = _make_settings(tmp_path)
    conn = dbm.connect(s.db_file)
    try:
        dbm.init_db(conn)
        conn.execute("UPDATE knowledge_bases SET knowledge_type='real', effective_knowledge_type='real' WHERE id = 0")
        d1 = Document(id="doc-obs-bf", url="https://example.com/obs-bf", title="Obs BF", raw_text="Raw")
        dbm.insert_document(conn, d1, kb_id=0)
        conn.execute("INSERT INTO entities (id, kb_id, type, name, norm_name, aliases, props, observations, sources, provisional, created_at, updated_at) VALUES ('ent-obs-bf', 0, 'Tool', 'ObsTool', 'obstool', '[]', '{}', ?, ?, 0, 10.0, 10.0)", (json.dumps(["Active observation", "Retired observation"]), json.dumps([d1.id])))
        retired_pid = dbm.deterministic_proposition_id(kb_id=0, subject_entity_id="ent-obs-bf", predicate="observation", object_entity_id=None, literal_text="Retired observation", valid_from=None, valid_to=None, origin="asserted")
        dbm.upsert_proposition(conn, kb_id=0, subject_entity_id="ent-obs-bf", predicate="observation", literal_text="Retired observation", superseded_at=50.0)
        conn.commit()

        dry_rep = tbox_inference.reconcile_kb(conn, kb_id=0, dry_run=True)
        assert dry_rep.backfilled_propositions == 1
        assert conn.execute("SELECT COUNT(*) FROM propositions WHERE kb_id = 0 AND superseded_at IS NULL").fetchone()[0] == 0

        apply_rep = tbox_inference.reconcile_kb(conn, kb_id=0, dry_run=False)
        assert apply_rep.backfilled_propositions == 1
        active_obs = dbm.list_entity_propositions(conn, "ent-obs-bf", kb_id=0, include_superseded=False)
        assert [p["literal_text"] for p in active_obs] == ["Active observation"]
        assert active_obs[0]["id"] == dbm.deterministic_proposition_id(kb_id=0, subject_entity_id="ent-obs-bf", predicate="observation", object_entity_id=None, literal_text="Active observation", valid_from=None, valid_to=None, origin="asserted")
        retired_row = conn.execute("SELECT superseded_at FROM propositions WHERE id = ?", (retired_pid,)).fetchone()
        assert retired_row is not None and retired_row["superseded_at"] == 50.0

        repeat_rep = tbox_inference.reconcile_kb(conn, kb_id=0, dry_run=False)
        assert repeat_rep.backfilled_propositions == 0
    finally:
        conn.close()


def test_pipeline_persists_worldview_hint_on_personal_kbs_and_unblocks_direct_contribution(tmp_path: Path) -> None:
    from claire.collaboration import contributions, worldview as worldview_mod
    from claire.ingest.pipeline import IngestReport, _extract_resolve_store_impl

    s = _make_settings(tmp_path)
    conn = dbm.connect(s.db_file)
    try:
        dbm.init_db(conn)
        km = KnowledgeBaseManager(s)
        shared_real = km.define_kb("Shared Real Target", account_id=1, is_personal=False, knowledge_type="real")

        class _HintProvider(MockProvider):
            def __init__(self, hint: str | None) -> None:
                super().__init__()
                self._hint = hint

            def extract(self, doc: Document, ontology_block: str = "", *, worldview: Worldview = "real", reference_lexicon: str = "") -> ExtractionResult:
                res = super().extract(doc, ontology_block, worldview=worldview, reference_lexicon=reference_lexicon)
                return res.model_copy(update={"worldview_hint": self._hint})

        personal_vstore = VectorStore(conn, "brute", kb_id=0)
        shared_vstore = VectorStore(conn, "brute", kb_id=shared_real.id)

        def _doc_hint(doc_id: str, kb_id: int) -> str | None:
            row = dbm.get_document_row(conn, doc_id, kb_id=kb_id)
            assert row is not None
            return row["worldview_hint"]

        # 1. Personal KB with NULL worldview_hint persists result.worldview_hint='fictional' and promotes KB to 'fictional'.
        doc_fic = Document(id="doc_wv_fic", url="https://example.com/wv-fic", canonical_url="https://example.com/wv-fic", title="Dragon Saga", raw_text="A fictional dragon lore chronicle.", source_type="web", content_hash="h_wv_fic")
        dbm.insert_document(conn, doc_fic, kb_id=0, extraction_status="pending", raw_chars=len(doc_fic.raw_text))
        conn.commit()
        ok, err = _extract_resolve_store_impl(conn, _HintProvider("fictional"), personal_vstore, doc_fic, IngestReport(document_id=doc_fic.id, title=doc_fic.title or ""), kb_id=0, settings=s)
        assert ok is True and err is None
        assert _doc_hint(doc_fic.id, 0) == "fictional"
        assert effective_worldview(conn, 0) == "fictional"

        # 2. Personal KB preserves an already-set worldview_hint without overwriting.
        doc_preset = Document(id="doc_wv_preset", url="https://example.com/wv-preset", canonical_url="https://example.com/wv-preset", title="Preset Real Doc", raw_text="Already classified real article.", source_type="web", content_hash="h_wv_preset")
        dbm.insert_document(conn, doc_preset, kb_id=0, extraction_status="pending", raw_chars=len(doc_preset.raw_text))
        dbm.set_document_worldview_hint(conn, doc_preset.id, "real", kb_id=0)
        ok2, err2 = _extract_resolve_store_impl(conn, _HintProvider("fictional"), personal_vstore, doc_preset, IngestReport(document_id=doc_preset.id, title=doc_preset.title or ""), kb_id=0, settings=s)
        assert ok2 is True and err2 is None
        assert _doc_hint(doc_preset.id, 0) == "real"

        # 3. Shared KB does NOT write documents.worldview_hint even when provider returns a hint.
        doc_shared = Document(id="doc_wv_shared", url="https://example.com/wv-shared", canonical_url="https://example.com/wv-shared", title="Shared Doc", raw_text="Shared KB factual note.", source_type="web", content_hash="h_wv_shared")
        dbm.insert_document(conn, doc_shared, kb_id=shared_real.id, extraction_status="pending", raw_chars=len(doc_shared.raw_text))
        conn.commit()
        ok3, err3 = _extract_resolve_store_impl(conn, _HintProvider("fictional"), shared_vstore, doc_shared, IngestReport(document_id=doc_shared.id, title=doc_shared.title or ""), kb_id=shared_real.id, settings=s)
        assert ok3 is True and err3 is None
        assert _doc_hint(doc_shared.id, shared_real.id) is None

        # 4. Real doc extracted in a mixed (effective='fictional') personal KB persists worldview_hint='real' and can be contributed directly to a real shared KB.
        doc_real = Document(id="doc_wv_real", url="https://example.com/wv-real", canonical_url="https://example.com/wv-real", title="Real Engineering Guide", raw_text="Real-world PostgreSQL indexing guide.", source_type="web", content_hash="h_wv_real")
        dbm.insert_document(conn, doc_real, kb_id=0, raw_chars=len(doc_real.raw_text))
        conn.commit()
        ok4, err4 = _extract_resolve_store_impl(conn, _HintProvider("real"), personal_vstore, doc_real, IngestReport(document_id=doc_real.id, title=doc_real.title or ""), kb_id=0, settings=s)
        assert ok4 is True and err4 is None
        assert _doc_hint(doc_real.id, 0) == "real"
        assert effective_worldview(conn, 0) == "fictional"
        assert worldview_mod.explain_document_worldview(conn, 0, doc_real.id) == ("real", "real")

        contrib = contributions.contribute_direct(conn, kb_id=shared_real.id, source_kb_id=0, source_document_id=doc_real.id, contributor_account_id=1, approved=True)
        conn.commit()
        assert contrib["source_document_id"] == doc_real.id
        assert contrib["kb_id"] == shared_real.id
    finally:
        conn.close()


def test_client_extraction_optional_worldview_hint_persistence(tmp_path: Path) -> None:
    # Sealed schema accepts valid worldview_hint values and rejects invalid ones.
    for valid_hint in ("real", "fictional", "mixed", None):
        parsed = ce.ClientExtractionPayload.model_validate({**_valid_client_payload(), "worldview_hint": valid_hint})
        assert parsed.worldview_hint == valid_hint
    with pytest.raises(ValidationError):
        ce.ClientExtractionPayload.model_validate({**_valid_client_payload(), "worldview_hint": "invalid"})

    s = _make_settings(tmp_path)
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    km = KnowledgeBaseManager(s)
    shared_real = km.define_kb("Client Shared Real", account_id=1, is_personal=False, knowledge_type="real")

    # Stage 3 docs: personal unhinted -> real, personal preset -> preserved, personal unhinted -> fictional (promotes KB), shared -> not written.
    def _prep_doc(kb_id: int, doc_id: str, token: str, *, preset_hint: str | None = None) -> str:
        raw_text = f"Sample body for {doc_id}"
        doc = Document(id=doc_id, url=f"https://example.com/{doc_id}", canonical_url=f"https://example.com/{doc_id}", title=f"Title {doc_id}", raw_text=raw_text, source_type="web", content_hash=f"hash_{doc_id}")
        dbm.insert_document(conn, doc, kb_id=kb_id, extraction_status="pending", raw_chars=len(raw_text))
        conn.execute("UPDATE documents SET worldview_hint=?, claim_token=?, lease_expires_at=?, claimed_by_client_id=? WHERE id=? AND kb_id=?", (preset_hint, token, time.time() + 300, "client_wv", doc_id, kb_id))
        return f"hash_{doc_id}"

    h_p_real = _prep_doc(0, "ce_p_real", "tok_p_real")
    h_p_preset = _prep_doc(0, "ce_p_preset", "tok_p_preset", preset_hint="real")
    h_p_fic = _prep_doc(0, "ce_p_fic", "tok_p_fic")
    h_shared = _prep_doc(shared_real.id, "ce_shared", "tok_shared")
    conn.commit()
    conn.close()

    r_real = ce.submit_client_extraction(s.db_file, kb_id=0, account_id=1, document_id="ce_p_real", claim_token="tok_p_real", expected_content_hash=h_p_real, payload={**_valid_client_payload(), "worldview_hint": "real"}, dry_run=False, root_settings=s)
    assert r_real["committed"] is True

    r_preset = ce.submit_client_extraction(s.db_file, kb_id=0, account_id=1, document_id="ce_p_preset", claim_token="tok_p_preset", expected_content_hash=h_p_preset, payload={**_valid_client_payload(), "worldview_hint": "fictional"}, dry_run=False, root_settings=s)
    assert r_preset["committed"] is True

    r_fic = ce.submit_client_extraction(s.db_file, kb_id=0, account_id=1, document_id="ce_p_fic", claim_token="tok_p_fic", expected_content_hash=h_p_fic, payload={**_valid_client_payload(), "worldview_hint": "fictional"}, dry_run=False, root_settings=s)
    assert r_fic["committed"] is True

    r_shared = ce.submit_client_extraction(s.db_file, kb_id=shared_real.id, account_id=1, document_id="ce_shared", claim_token="tok_shared", expected_content_hash=h_shared, payload={**_valid_client_payload(), "worldview_hint": "fictional"}, dry_run=False, root_settings=s)
    assert r_shared["committed"] is True

    chk = dbm.connect_existing(s.db_file, readonly=True)
    try:
        def _chk_hint(doc_id: str, kb_id: int) -> str | None:
            row = dbm.get_document_row(chk, doc_id, kb_id=kb_id)
            assert row is not None
            return row["worldview_hint"]

        assert _chk_hint("ce_p_real", 0) == "real"
        assert _chk_hint("ce_p_preset", 0) == "real"
        assert _chk_hint("ce_p_fic", 0) == "fictional"
        assert effective_worldview(chk, 0) == "fictional"
        assert _chk_hint("ce_shared", shared_real.id) is None
    finally:
        chk.close()
