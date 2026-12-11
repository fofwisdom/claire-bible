"""Unit and integration tests for CL2 lexicon builder, extract-v11 prompts, bridge validation, post-ingest suggestions, and client extraction grounding."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from claire.collaboration import layer_lexicon, worldview
from claire.core import ids
from claire.core.config import Settings
from claire.extract.gemini_provider import GeminiProvider
from claire.extract.prompts import PROMPT_VERSION, build_extraction_prompt_bundle, extract_system_prompt
from claire.extract.provider import BridgeTargetSpec, ExtractedEntity, ExtractionResult, ExtractedRelation, FeatureRoutedProvider, MockProvider
from claire.ingest import client_extraction as ce
from claire.ingest.pipeline import IngestReport, _extract_resolve_store_impl
from claire.ontology.base import Document, Entity
from claire.ontology.registry import ontology_prompt_block
from claire.store import accounts as accounts_store
from claire.store import db as dbm
from claire.store import layer_bridges
from claire.store import themes as themes_store
from claire.store.knowledge_base import KnowledgeBaseManager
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
    )


def _setup_world(tmp_path: Path) -> tuple[Settings, sqlite3.Connection, Any, Any, Any]:
    s = _make_settings(tmp_path)
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    acc = accounts_store.AccountStore(conn)
    acc.complete_setup(1, username="admin_cl2", display_name="Admin")
    conn.commit()
    km = KnowledgeBaseManager(s)
    personal_kb = km.personal_kb_for(1)
    fic_kb = km.define_kb("Chronicle 1999 Lore", account_id=1, is_personal=False, knowledge_type="fictional")
    real_kb = km.define_kb("Studio Profiles", account_id=1, is_personal=False, knowledge_type="real")
    return s, conn, personal_kb, fic_kb, real_kb


def _valid_client_payload(*, entities: list[dict[str, Any]], summary: str = "Studio Azure가 Chronicle 1999 제작 인터뷰를 공개했다.") -> dict[str, Any]:
    return {
        "schema_version": ce.CLIENT_EXTRACTION_SCHEMA_VERSION,
        "summary": summary,
        "detail": "= 제작 인터뷰\n\n== 개발 배경\n\nStudio Azure는 Chronicle 1999 및 Vesper 캐릭터 디자인 과정을 설명했다.",
        "key_claims": ["Studio Azure discussed Chronicle 1999 production details."],
        "entities": entities,
        "relations": [],
        "model": "gemini-3.8-flash",
    }


def test_reference_lexicon_caps_ranking_hidden_pending_and_firewall(tmp_path: Path) -> None:
    _, conn, personal_kb, fic_kb, _ = _setup_world(tmp_path)
    try:
        theme = themes_store.create_theme(conn, label="Chronicle 1999", knowledge_type="fictional")
        tid = int(theme["id"])
        themes_store.add_theme_member(conn, theme_id=tid, kb_id=fic_kb.id, source="admin")
        layer_bridges.create_subscription(conn, kb_id=personal_kb.id, target_theme_id=tid, auto_ground_ingest=True)

        # Visible docs for support counts, plus hidden and pending docs that must be excluded.
        conn.execute(
            "INSERT INTO documents (id, kb_id, url, canonical_url, title, raw_text, hidden, extraction_status, fetched_at) VALUES ('doc_v1', ?, 'https://example.com/v1', 'https://example.com/v1', 'V1', 'visible', 0, 'extracted', 1.0)",
            (fic_kb.id,),
        )
        conn.execute(
            "INSERT INTO documents (id, kb_id, url, canonical_url, title, raw_text, hidden, extraction_status, fetched_at) VALUES ('doc_v2', ?, 'https://example.com/v2', 'https://example.com/v2', 'V2', 'visible', 0, 'extracted', 1.0)",
            (fic_kb.id,),
        )
        conn.execute(
            "INSERT INTO documents (id, kb_id, url, canonical_url, title, raw_text, hidden, extraction_status, fetched_at) VALUES ('doc_hid', ?, 'https://example.com/hid', 'https://example.com/hid', 'Hid', 'hidden', 1, 'extracted', 1.0)",
            (fic_kb.id,),
        )
        conn.execute(
            "INSERT INTO documents (id, kb_id, url, canonical_url, title, raw_text, hidden, extraction_status, fetched_at) VALUES ('doc_pend', ?, 'https://example.com/pend', 'https://example.com/pend', 'Pend', 'pending', 0, 'pending', 1.0)",
            (fic_kb.id,),
        )

        # High overlap + long multi-line observation (>140 chars) + aliases.
        long_obs = "Vesper is a fictional protagonist.\n" + ("Lore detail " * 20)
        dbm.upsert_entity(
            conn,
            Entity(id="ent_vesper", type="Person", name="Vesper", aliases=["베스퍼", "갑"], observations=[long_obs], sources=["doc_v1", "doc_v2"]),
            kb_id=fic_kb.id,
            commit=False,
        )
        dbm.upsert_entity(
            conn,
            Entity(id="ent_hidden_only", type="Concept", name="HiddenLore", observations=["Should never leak"], sources=["doc_hid"]),
            kb_id=fic_kb.id,
            commit=False,
        )
        dbm.upsert_entity(
            conn,
            Entity(id="ent_pending_only", type="Concept", name="PendingLore", observations=["Should never leak"], sources=["doc_pend"]),
            kb_id=fic_kb.id,
            commit=False,
        )
        for idx in range(75):
            dbm.upsert_entity(
                conn,
                Entity(
                    id=f"ent_filler_{idx:03d}",
                    type="Concept",
                    name=f"FillerEntity_{idx:03d}",
                    aliases=[f"Alias_{idx:03d}"],
                    observations=[f"Observation text for filler entity {idx:03d} " + ("detail " * 8)],
                    sources=["doc_v1"] if idx % 2 == 0 else ["doc_v1", "doc_v2"],
                ),
                kb_id=fic_kb.id,
                commit=False,
            )

        # Remote firewall-blocked theme with zero local members produces nothing.
        t_remote = themes_store.create_theme(conn, label="Remote Blocked", knowledge_type="fictional", now_ms=lambda: 1796488400000)
        conn.execute(
            "INSERT INTO kf_remote_knowledge_bases (id, iri, domain, url, label, description, knowledge_type, document_count, entity_count, relation_count, payload, first_seen_at, seen_at, changed_at, firewall_blocked) "
            "VALUES (301, 'https://peer.example/kb/301', 'peer.example', 'https://peer.example/kb/301', 'Blocked KB', '', 'fictional', 1, 1, 0, '{}', 1.0, 1.0, 1.0, 1)"
        )
        themes_store.set_admin_remote_member(conn, theme_id=t_remote["id"], remote_kb_id=301, pinned=True, excluded=False)
        themes_store.update_theme(conn, t_remote["id"], state="active")
        layer_bridges.create_subscription(conn, kb_id=personal_kb.id, target_theme_id=t_remote["id"], auto_ground_ingest=True)
        conn.commit()

        lexicon = layer_lexicon.build_reference_lexicon(conn, personal_kb.id, title="Producer Interview", raw_text="베스퍼가 등장하는 Chronicle 1999 제작기")
        lines = lexicon.splitlines()
        assert 1 <= len(lines) <= layer_lexicon.MAX_LEXICON_ENTRIES == 60
        assert len(lexicon) <= layer_lexicon.MAX_LEXICON_CHARS == 6000
        t_num = ids.format_public_id(theme["number"])
        assert lines[0].startswith(f"[theme:{t_num}|fictional|kb:{fic_kb.id}|ent:ent_vesper|type:Person] Vesper (aliases: 베스퍼, 갑) — ")
        hint = lines[0].split(" — ", 1)[1]
        assert len(hint) <= 140
        assert "\n" not in lines[0]
        assert "HiddenLore" not in lexicon
        assert "PendingLore" not in lexicon

        # Turning off auto_ground_ingest disables lexicon injection.
        layer_bridges.update_subscription(conn, kb_id=personal_kb.id, target_theme_id=tid, auto_ground_ingest=False)
        conn.commit()
        assert layer_lexicon.build_reference_lexicon(conn, personal_kb.id, title="Producer Interview", raw_text="Vesper") == ""
    finally:
        conn.close()


def test_extract_v11_prompts_and_sealed_bridge_target_schemas() -> None:
    assert PROMPT_VERSION == "extract-v14"

    real_empty = extract_system_prompt("{ontology}", worldview="real")
    fic_empty = extract_system_prompt("{ontology}", worldview="fictional")
    assert "<reference_layer_lexicon>" not in real_empty
    assert "<reference_layer_lexicon>" not in fic_empty

    lex = "[theme:100|fictional|kb:2|ent:ent_vesper|type:Person] Vesper (aliases: 베스퍼) — Protagonist"
    real_with_lex = extract_system_prompt("{ontology}", worldview="real", reference_lexicon=lex)
    fic_with_lex = extract_system_prompt("{ontology}", worldview="fictional", reference_lexicon=lex)
    for prompt_text in (real_with_lex, fic_with_lex):
        assert "{ontology}\n\n<reference_layer_lexicon>" in prompt_text
        assert "</reference_layer_lexicon>" in prompt_text
        assert "bridge_targets" in prompt_text
        assert "NEVER copy reference lore" in prompt_text
        assert "SKIP disjoint TBox homonyms" in prompt_text

    bundle_plain = build_extraction_prompt_bundle(ontology_prompt_block(), template="standard", worldview="real")
    assert bundle_plain["prompt_version"] == "extract-v14"
    assert "<reference_layer_lexicon>" not in bundle_plain["extract_system_prompt"]

    bundle_lex = build_extraction_prompt_bundle(ontology_prompt_block(), template="standard", worldview="real", reference_lexicon=lex)
    assert "<reference_layer_lexicon>" in bundle_lex["extract_system_prompt"]

    # Sealed BridgeTargetSpec and max_length=4 enforcement
    with pytest.raises(ValidationError):
        BridgeTargetSpec.model_validate({"bridge_kind": "about_work", "target_theme_number": "100", "target_entity_id": "e1", "extra": 1})
    with pytest.raises(ValidationError):
        BridgeTargetSpec.model_validate({"bridge_kind": "about_work", "target_theme_number": 100, "target_entity_id": "e1"})
    five_targets = [{"bridge_kind": "about_work", "target_theme_number": "100", "target_entity_id": f"e{i}"} for i in range(5)]
    with pytest.raises(ValidationError):
        ExtractedEntity.model_validate({"name": "Chronicle 1999", "type": "Concept", "bridge_targets": five_targets})
    with pytest.raises(ValidationError):
        ce.ClientBridgeTargetSpec.model_validate({"bridge_kind": "about_work", "target_theme_number": "100", "target_entity_id": "e1", "extra": 1})
    with pytest.raises(ValidationError):
        ce.ClientExtractedEntity.model_validate({"name": "Chronicle 1999", "type": "Concept", "bridge_targets": five_targets})

    schema = ExtractionResult.extraction_json_schema()
    assert "bridge_targets" in schema["$defs"]["ExtractedEntity"]["properties"]


def test_gemini_provider_extract_forwards_reference_lexicon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import claire.extract.provider as provider_mod

    gp = object.__new__(GeminiProvider)
    gp.model = "gemini-3.8-flash"
    gp.effort = "low"
    gp.max_retries = 0
    gp.min_interval = 0.0
    gp.client = MagicMock()
    setattr(gp, "_call", lambda fn, *, bucket=None, min_interval=None: fn())
    gp.client.interactions.create.return_value = SimpleNamespace(
        output_text='{"summary":"요약.","key_claims":[],"entities":[{"name":"Vesper","type":"Person","aliases":[],"observations":["캐스팅"],"bridge_targets":[{"bridge_kind":"discusses_fictional","target_theme_number":"100","target_entity_id":"ent_vesper"}]}],"relations":[]}'
    )
    doc = Document(id="d_gp", title="Chronicle 1999", raw_text="Vesper casting schedule.", source_type="text", content_hash="h_gp")
    lex = "[theme:100|fictional|kb:2|ent:ent_vesper|type:Person] Vesper — Protagonist"

    res_plain = gp.extract(doc, "{ontology}", worldview="real")
    assert res_plain.prompt_version == PROMPT_VERSION
    sys_plain = gp.client.interactions.create.call_args.kwargs["system_instruction"]
    assert "<reference_layer_lexicon>" not in sys_plain

    s = _make_settings(tmp_path).model_copy(update={"feature_routing": {"extract_graph": {"provider": "gemini", "model": "gemini-3.8-flash"}}})
    monkeypatch.setattr(provider_mod, "_build_direct_provider", lambda _s: gp)
    routed = FeatureRoutedProvider(s)
    res_lex = routed.extract(doc, "{ontology}", worldview="real", reference_lexicon=lex)
    sys_lex = gp.client.interactions.create.call_args.kwargs["system_instruction"]
    assert "<reference_layer_lexicon>" in sys_lex
    assert "ent:ent_vesper|type:Person" in sys_lex
    assert len(res_lex.entities[0].bridge_targets) == 1
    assert res_lex.entities[0].bridge_targets[0].target_entity_id == "ent_vesper"


def test_pipeline_chronicle_1999_vesper_grounding_and_real_kb_preservation(tmp_path: Path) -> None:
    s, conn, personal_kb, fic_kb, _ = _setup_world(tmp_path)
    try:
        theme = themes_store.create_theme(conn, label="Chronicle 1999", knowledge_type="fictional")
        tid = int(theme["id"])
        themes_store.add_theme_member(conn, theme_id=tid, kb_id=fic_kb.id, source="admin")
        layer_bridges.create_subscription(conn, kb_id=personal_kb.id, target_theme_id=tid, auto_ground_ingest=True)

        conn.execute(
            "INSERT INTO documents (id, kb_id, url, canonical_url, title, raw_text, hidden, extraction_status, fetched_at) VALUES ('doc_f1', ?, 'https://example.com/f1', 'https://example.com/f1', 'Canon', 'Canon lore', 0, 'extracted', 1.0)",
            (fic_kb.id,),
        )
        dbm.upsert_entity(
            conn,
            Entity(id="ent_chronicle", type="Concept", name="Chronicle 1999", aliases=[], observations=["Fictional secret canon plot twist"], sources=["doc_f1"]),
            kb_id=fic_kb.id,
            commit=False,
        )
        dbm.upsert_entity(
            conn,
            Entity(id="ent_vesper", type="Person", name="Vesper", aliases=["베스퍼", "갑"], observations=["Fictional secret character backstory"], sources=["doc_f1"]),
            kb_id=fic_kb.id,
            commit=False,
        )

        doc = Document(
            id="doc_interview",
            url="https://example.com/interview/chronicle-1999-producer",
            title="Chronicle 1999 Producer Interview",
            raw_text="Studio Azure confirmed the Chronicle 1999 animation budget and 베스퍼 voice casting schedule.",
            source_type="web",
            content_hash="h_interview",
            meta={"worldview_hint": "real"},
        )
        dbm.insert_document(conn, doc, kb_id=personal_kb.id, raw_chars=len(doc.raw_text))
        conn.execute("UPDATE documents SET worldview_hint='real' WHERE id=? AND kb_id=?", (doc.id, personal_kb.id))
        # Seed a fictional kb_document_matches hit (simulating CB3 Mention hit) to verify Mention bridge preserves real KB worldview.
        conn.execute(
            "INSERT INTO kb_document_matches (kb_id, document_id, theme_id, knowledge_type, score, computed_at) VALUES (?, ?, ?, 'fictional', 0.9, 1.0)",
            (personal_kb.id, doc.id, tid),
        )
        conn.commit()

        t_num = ids.format_public_id(theme["number"])
        seen_lexicons: list[str] = []

        class _GroundingProvider(MockProvider):
            name = "test-grounding"
            model = "test-model"

            def has_embed_capability(self) -> bool:
                return False

            def extract(self, doc: Document, ontology_block: str = "", *, worldview: Literal["real", "fictional"] = "real", reference_lexicon: str = "") -> ExtractionResult:
                seen_lexicons.append(reference_lexicon)
                return ExtractionResult(
                    summary="Studio Azure가 Chronicle 1999 애니메이션 예산과 성우 일정을 공개했다.",
                    key_claims=["Studio Azure disclosed production budget."],
                    entities=[
                        ExtractedEntity(name="Studio Azure", type="Org", observations=["Animation studio"]),
                        ExtractedEntity(
                            name="Chronicle 1999",
                            type="Concept",
                            observations=["Production budget discussed in interview"],
                            bridge_targets=[BridgeTargetSpec(bridge_kind="about_work", target_theme_number=t_num, target_entity_id="ent_chronicle")],
                        ),
                        ExtractedEntity(
                            name="Vesper",
                            type="Person",
                            aliases=["베스퍼"],
                            observations=["Voice casting schedule noted"],
                            bridge_targets=[BridgeTargetSpec(bridge_kind="discusses_fictional", target_theme_number=t_num, target_entity_id="ent_vesper")],
                        ),
                    ],
                    relations=[ExtractedRelation(source="Studio Azure", target="Chronicle 1999", type="related_to")],
                    raw_response='{"summary":"ok"}',
                    model="test-model",
                    prompt_version=PROMPT_VERSION,
                )

            def render_detail(self, doc: Document, format: str = "adoc", focus: str | None = None, *, template: str) -> str:
                return "= Interview\n\n== Summary\n\nStudio Azure interview."

        vstore = VectorStore(conn, "brute", kb_id=personal_kb.id)
        report = IngestReport(document_id=doc.id, title=doc.title, source_type=doc.source_type)
        ok, err = _extract_resolve_store_impl(conn, _GroundingProvider(), vstore, doc, report, kb_id=personal_kb.id, settings=s, is_revision=False, classify_watch=False)
        assert ok is True, err
        assert seen_lexicons and "ent:ent_vesper|type:Person" in seen_lexicons[0]

        bridges = layer_bridges.list_bridges(conn, source_kb_id=personal_kb.id, status="active")
        assert len(bridges) == 2
        assert all(b["origin"] == "ingest_grounded" for b in bridges)
        assert {b["bridge_kind"] for b in bridges} == {"about_work", "discusses_fictional"}

        # Fictional canon lore must NEVER be copied into personal KB entities or propositions.
        local_vesper = dbm.find_entities_by_norm(conn, "vesper", kb_id=personal_kb.id)[0]
        assert "Fictional secret character backstory" not in local_vesper.observations
        assert worldview.effective_worldview(conn, personal_kb.id) == "real"
        assert worldview.document_worldview(conn, personal_kb.id, doc.id) == "real"
    finally:
        conn.close()


def test_pipeline_bridge_validation_fail_closed_and_homonym_apple(tmp_path: Path) -> None:
    s, conn, personal_kb, fic_kb, real_kb = _setup_world(tmp_path)
    try:
        t_fic = themes_store.create_theme(conn, label="Chronicle 1999", knowledge_type="fictional", now_ms=lambda: 1796488500000)
        t_fic_unsub = themes_store.create_theme(conn, label="Unsubscribed Fic", knowledge_type="fictional", now_ms=lambda: 1796488501000)
        t_real = themes_store.create_theme(conn, label="Real Tech", knowledge_type="real", now_ms=lambda: 1796488502000)
        themes_store.add_theme_member(conn, theme_id=t_fic["id"], kb_id=fic_kb.id, source="admin")
        themes_store.add_theme_member(conn, theme_id=t_fic_unsub["id"], kb_id=fic_kb.id, source="admin")
        themes_store.add_theme_member(conn, theme_id=t_real["id"], kb_id=real_kb.id, source="admin")

        layer_bridges.create_subscription(conn, kb_id=personal_kb.id, target_theme_id=t_fic["id"], auto_ground_ingest=True)
        layer_bridges.create_subscription(conn, kb_id=personal_kb.id, target_theme_id=t_real["id"], auto_ground_ingest=True)

        conn.execute(
            "INSERT INTO documents (id, kb_id, url, canonical_url, title, raw_text, hidden, extraction_status, fetched_at) VALUES ('doc_f1', ?, 'https://example.com/f1', 'https://example.com/f1', 'Canon', 'Canon', 0, 'extracted', 1.0)",
            (fic_kb.id,),
        )
        conn.execute(
            "INSERT INTO documents (id, kb_id, url, canonical_url, title, raw_text, hidden, extraction_status, fetched_at) VALUES ('doc_r1', ?, 'https://example.com/r1', 'https://example.com/r1', 'Real', 'Real', 0, 'extracted', 1.0)",
            (real_kb.id,),
        )
        dbm.upsert_entity(conn, Entity(id="ent_apple_char", type="Person", name="Apple", observations=["Fictional apple character"], sources=["doc_f1"]), kb_id=fic_kb.id, commit=False)
        dbm.upsert_entity(conn, Entity(id="ent_studio_real", type="Org", name="Studio Azure", observations=["Real studio"], sources=["doc_r1"]), kb_id=real_kb.id, commit=False)

        doc = Document(id="doc_apple_tech", url="https://example.com/apple-tech", title="Apple Hardware", raw_text="Apple announced a new hardware chip.", source_type="web", content_hash="h_apple", meta={"worldview_hint": "real"})
        dbm.insert_document(conn, doc, kb_id=personal_kb.id, raw_chars=len(doc.raw_text))
        conn.execute("UPDATE documents SET worldview_hint='real' WHERE id=? AND kb_id=?", (doc.id, personal_kb.id))
        conn.commit()

        fic_num = ids.format_public_id(t_fic["number"])
        unsub_num = ids.format_public_id(t_fic_unsub["number"])
        real_num = ids.format_public_id(t_real["number"])

        def _run_case(entities: list[ExtractedEntity]) -> tuple[bool, str | None]:
            class _CaseProvider(MockProvider):
                name = "case"
                model = "case-m"

                def has_embed_capability(self) -> bool:
                    return False

                def extract(self, doc: Document, ontology_block: str = "", *, worldview: Literal["real", "fictional"] = "real", reference_lexicon: str = "") -> ExtractionResult:
                    return ExtractionResult(summary="요약.", entities=entities, relations=[], raw_response='{"summary":"요약."}', model="case-m", prompt_version=PROMPT_VERSION)

                def render_detail(self, doc: Document, format: str = "adoc", focus: str | None = None, *, template: str) -> str:
                    return "= Apple\n\n== Body\n\nText."

            vstore = VectorStore(conn, "brute", kb_id=personal_kb.id)
            report = IngestReport(document_id=doc.id, title=doc.title, source_type=doc.source_type)
            return _extract_resolve_store_impl(conn, _CaseProvider(), vstore, doc, report, kb_id=personal_kb.id, settings=s, is_revision=False, classify_watch=False)

        cases = (
            ("bridge_target_not_subscribed", [ExtractedEntity(name="Apple", type="Person", bridge_targets=[BridgeTargetSpec(bridge_kind="discusses_fictional", target_theme_number=unsub_num, target_entity_id="ent_apple_char")])]),
            ("bridge_target_not_found", [ExtractedEntity(name="Apple", type="Person", bridge_targets=[BridgeTargetSpec(bridge_kind="discusses_fictional", target_theme_number=fic_num, target_entity_id="ent_missing")])]),
            ("bridge_kind_worldview_mismatch", [ExtractedEntity(name="Studio Azure", type="Org", bridge_targets=[BridgeTargetSpec(bridge_kind="discusses_fictional", target_theme_number=real_num, target_entity_id="ent_studio_real")])]),
            ("bridge_homonym_disjoint_blocked", [ExtractedEntity(name="Apple", type="Org", bridge_targets=[BridgeTargetSpec(bridge_kind="discusses_fictional", target_theme_number=fic_num, target_entity_id="ent_apple_char")])]),
        )
        for expected_code, ents in cases:
            ok, err = _run_case(ents)
            assert ok is False
            assert err is not None and expected_code in err
            assert dbm.all_entities(conn, kb_id=personal_kb.id) == []
            assert layer_bridges.list_bridges(conn, source_kb_id=personal_kb.id) == []
    finally:
        conn.close()


def test_detect_bridge_suggestions_unsubscribed_cooccurrence_and_guards(tmp_path: Path) -> None:
    _, conn, personal_kb, fic_kb, _ = _setup_world(tmp_path)
    try:
        t_fic = themes_store.create_theme(conn, label="Chronicle 1999", knowledge_type="fictional", now_ms=lambda: 1796488600000)
        themes_store.add_theme_member(conn, theme_id=t_fic["id"], kb_id=fic_kb.id, source="admin")
        conn.execute(
            "INSERT INTO documents (id, kb_id, url, canonical_url, title, raw_text, hidden, extraction_status, fetched_at) VALUES ('doc_f1', ?, 'https://example.com/f1', 'https://example.com/f1', 'Canon', 'Canon', 0, 'extracted', 1.0)",
            (fic_kb.id,),
        )
        dbm.upsert_entity(conn, Entity(id="ent_chronicle", type="Concept", name="Chronicle 1999", sources=["doc_f1"]), kb_id=fic_kb.id, commit=False)
        dbm.upsert_entity(conn, Entity(id="ent_vesper", type="Person", name="Vesper", aliases=["베스퍼"], sources=["doc_f1"]), kb_id=fic_kb.id, commit=False)
        dbm.upsert_entity(conn, Entity(id="ent_apple_char", type="Person", name="Apple", sources=["doc_f1"]), kb_id=fic_kb.id, commit=False)
        dbm.upsert_entity(conn, Entity(id="ent_ai", type="Concept", name="AI", sources=["doc_f1"]), kb_id=fic_kb.id, commit=False)

        # Document 1: co-occurrence of Chronicle 1999 + Vesper + disjoint Org homonym Apple + 2-letter acronym AI.
        doc1 = Document(
            id="doc_p1",
            url="https://example.com/p1",
            title="Chronicle 1999 Review",
            raw_text="Review of Chronicle 1999 featuring Vesper, Apple hardware, and AI tools.",
            source_type="web",
            content_hash="h_p1",
        )
        dbm.insert_document(conn, doc1, kb_id=personal_kb.id, raw_chars=len(doc1.raw_text))
        conn.execute("UPDATE documents SET worldview_hint='real' WHERE id=? AND kb_id=?", (doc1.id, personal_kb.id))
        dbm.upsert_entity(conn, Entity(id="p_chron", type="Concept", name="Chronicle 1999", sources=[doc1.id]), kb_id=personal_kb.id, commit=False)
        dbm.upsert_entity(conn, Entity(id="p_vesper", type="Person", name="Vesper", sources=[doc1.id]), kb_id=personal_kb.id, commit=False)
        dbm.upsert_entity(conn, Entity(id="p_apple_org", type="Org", name="Apple", sources=[doc1.id]), kb_id=personal_kb.id, commit=False)
        dbm.upsert_entity(conn, Entity(id="p_ai", type="Concept", name="AI", sources=[doc1.id]), kb_id=personal_kb.id, commit=False)

        # Document 2: isolated Vesper match with ZERO theme co-occurrence -> must produce zero suggestions.
        t_iso = themes_store.create_theme(conn, label="Isolated World", knowledge_type="fictional", now_ms=lambda: 1796488601000)
        conn.commit()
        km_kb = KnowledgeBaseManager(Settings(_env_file=None, CLAIRE_DB_PATH=conn.execute("PRAGMA database_list").fetchone()[2], CLAIRE_PROVIDER="mock", CLAIRE_ENVIRONMENT="development", CLAIRE_FQDN="http://127.0.0.1:8765"))
        iso_kb = km_kb.define_kb("Isolated Shared", account_id=1, is_personal=False, knowledge_type="fictional")
        themes_store.add_theme_member(conn, theme_id=t_iso["id"], kb_id=iso_kb.id, source="admin")
        conn.execute(
            "INSERT INTO documents (id, kb_id, url, canonical_url, title, raw_text, hidden, extraction_status, fetched_at) VALUES ('doc_iso', ?, 'https://example.com/iso', 'https://example.com/iso', 'Iso', 'Iso', 0, 'extracted', 1.0)",
            (iso_kb.id,),
        )
        dbm.upsert_entity(conn, Entity(id="ent_solo", type="Concept", name="SoloToken", sources=["doc_iso"]), kb_id=iso_kb.id, commit=False)
        doc2 = Document(id="doc_p2", url="https://example.com/p2", title="Solo Note", raw_text="SoloToken appears alone.", source_type="web", content_hash="h_p2")
        dbm.insert_document(conn, doc2, kb_id=personal_kb.id, raw_chars=len(doc2.raw_text))
        conn.execute("UPDATE documents SET worldview_hint='real' WHERE id=? AND kb_id=?", (doc2.id, personal_kb.id))
        dbm.upsert_entity(conn, Entity(id="p_solo", type="Concept", name="SoloToken", sources=[doc2.id]), kb_id=personal_kb.id, commit=False)
        conn.commit()

        created = layer_lexicon.detect_bridge_suggestions(conn, kb_id=personal_kb.id, document_id=doc1.id)
        conn.commit()
        suggested_pairs = {(s["source_entity_id"], s["target_entity_id"]) for s in created}
        assert ("p_chron", "ent_chronicle") in suggested_pairs
        assert ("p_vesper", "ent_vesper") in suggested_pairs
        # Disjoint Apple (Org vs Person) and 2-char acronym AI must NOT generate suggestions.
        assert ("p_apple_org", "ent_apple_char") not in suggested_pairs
        assert all(s["source_entity_id"] != "p_ai" for s in created)
        assert all(s["status"] == "pending" for s in created)

        # Isolated match with zero co-occurrence must produce zero suggestions.
        assert layer_lexicon.detect_bridge_suggestions(conn, kb_id=personal_kb.id, document_id=doc2.id) == []
    finally:
        conn.close()


def test_client_extraction_staged_reference_lexicon_and_submission_validation(tmp_path: Path) -> None:
    s, conn, personal_kb, fic_kb, _ = _setup_world(tmp_path)
    try:
        t_sub = themes_store.create_theme(conn, label="Chronicle 1999", knowledge_type="fictional", now_ms=lambda: 1796488700000)
        t_unsub = themes_store.create_theme(conn, label="Chronicle SpinOff", knowledge_type="fictional", now_ms=lambda: 1796488701000)
        themes_store.add_theme_member(conn, theme_id=t_sub["id"], kb_id=fic_kb.id, source="admin")
        conn.commit()
        spinoff_kb = KnowledgeBaseManager(s).define_kb("SpinOff Lore", account_id=1, is_personal=False, knowledge_type="fictional")
        themes_store.add_theme_member(conn, theme_id=t_unsub["id"], kb_id=spinoff_kb.id, source="admin")
        layer_bridges.create_subscription(conn, kb_id=personal_kb.id, target_theme_id=t_sub["id"], auto_ground_ingest=True)

        conn.execute(
            "INSERT INTO documents (id, kb_id, url, canonical_url, title, raw_text, hidden, extraction_status, fetched_at) VALUES ('doc_f1', ?, 'https://example.com/f1', 'https://example.com/f1', 'Canon', 'Canon', 0, 'extracted', 1.0)",
            (fic_kb.id,),
        )
        conn.execute(
            "INSERT INTO documents (id, kb_id, url, canonical_url, title, raw_text, hidden, extraction_status, fetched_at) VALUES ('doc_s1', ?, 'https://example.com/s1', 'https://example.com/s1', 'Spin', 'Spin', 0, 'extracted', 1.0)",
            (spinoff_kb.id,),
        )
        dbm.upsert_entity(conn, Entity(id="ent_chronicle", type="Concept", name="Chronicle 1999", observations=["Fictional lore"], sources=["doc_f1"]), kb_id=fic_kb.id, commit=False)
        dbm.upsert_entity(conn, Entity(id="ent_vesper", type="Person", name="Vesper", aliases=["베스퍼"], observations=["Fictional character"], sources=["doc_f1"]), kb_id=fic_kb.id, commit=False)
        dbm.upsert_entity(conn, Entity(id="ent_apple_char", type="Person", name="Apple", sources=["doc_f1"]), kb_id=fic_kb.id, commit=False)
        dbm.upsert_entity(conn, Entity(id="ent_spin_chron", type="Concept", name="Chronicle 1999", sources=["doc_s1"]), kb_id=spinoff_kb.id, commit=False)
        dbm.upsert_entity(conn, Entity(id="ent_spin_nova", type="Person", name="Nova", sources=["doc_s1"]), kb_id=spinoff_kb.id, commit=False)

        raw_body = "Studio Azure revealed Chronicle 1999 budget, Vesper casting, and Nova cameo."
        staged = ce.stage_source(conn, kb_id=personal_kb.id, account_id=1, url_or_text=raw_body, title="Chronicle 1999 Interview", settings=s)
        doc_id = staged["document_id"]
        conn.execute("UPDATE documents SET worldview_hint='real' WHERE id=? AND kb_id=?", (doc_id, personal_kb.id))
        conn.commit()
        claim = ce.claim_staged_source(conn, kb_id=personal_kb.id, account_id=1, document_id=doc_id, client_id="agent-test")
        token = claim["claim_token"]
        expected_hash = staged["content_hash"]

        page0 = ce.get_staged_source(conn, kb_id=personal_kb.id, account_id=1, document_id=doc_id, claim_token=token, offset=0, limit=30)
        assert "reference_lexicon" in page0
        assert "ent:ent_vesper|type:Person" in page0["reference_lexicon"]
        page1 = ce.get_staged_source(conn, kb_id=personal_kb.id, account_id=1, document_id=doc_id, claim_token=token, offset=30, limit=30)
        assert "reference_lexicon" not in page1
    finally:
        conn.close()

    sub_num = ids.format_public_id(t_sub["number"])
    unsub_num = ids.format_public_id(t_unsub["number"])

    # Dry-run rejects unsubscribed, missing, worldview-mismatched, and homonym-disjoint bridge targets.
    for bad_code, bad_entity in (
        ("bridge_target_not_subscribed", {"name": "Nova", "type": "Person", "bridge_targets": [{"bridge_kind": "discusses_fictional", "target_theme_number": unsub_num, "target_entity_id": "ent_spin_nova"}]}),
        ("bridge_target_not_found", {"name": "Vesper", "type": "Person", "bridge_targets": [{"bridge_kind": "discusses_fictional", "target_theme_number": sub_num, "target_entity_id": "ent_missing"}]}),
        ("bridge_kind_worldview_mismatch", {"name": "Chronicle 1999", "type": "Concept", "bridge_targets": [{"bridge_kind": "canon_variant_of", "target_theme_number": sub_num, "target_entity_id": "ent_chronicle"}]}),
        ("bridge_homonym_disjoint_blocked", {"name": "Apple", "type": "Org", "bridge_targets": [{"bridge_kind": "discusses_fictional", "target_theme_number": sub_num, "target_entity_id": "ent_apple_char"}]}),
    ):
        res_bad = ce.submit_client_extraction(
            s.db_file,
            kb_id=personal_kb.id,
            account_id=1,
            document_id=doc_id,
            claim_token=token,
            expected_content_hash=expected_hash,
            payload=_valid_client_payload(entities=[bad_entity]),
            dry_run=True,
            root_settings=s,
        )
        assert res_bad["ok"] is False
        assert any(e["code"] == bad_code for e in res_bad["errors"]), res_bad

    # Valid submission commits active ingest_grounded bridges, keeps KB real, and creates unsubscribed suggestions post-commit.
    res_ok = ce.submit_client_extraction(
        s.db_file,
        kb_id=personal_kb.id,
        account_id=1,
        document_id=doc_id,
        claim_token=token,
        expected_content_hash=expected_hash,
        payload=_valid_client_payload(
            entities=[
                {"name": "Studio Azure", "type": "Org", "observations": ["Animation studio"]},
                {
                    "name": "Chronicle 1999",
                    "type": "Concept",
                    "observations": ["Production budget discussed"],
                    "bridge_targets": [{"bridge_kind": "about_work", "target_theme_number": sub_num, "target_entity_id": "ent_chronicle"}],
                },
                {
                    "name": "Vesper",
                    "type": "Person",
                    "aliases": ["베스퍼"],
                    "observations": ["Casting schedule"],
                    "bridge_targets": [{"bridge_kind": "discusses_fictional", "target_theme_number": sub_num, "target_entity_id": "ent_vesper"}],
                },
                {"name": "Nova", "type": "Person", "observations": ["Cameo mentioned"]},
            ]
        ),
        dry_run=False,
        root_settings=s,
    )
    assert res_ok["committed"] is True

    verify = dbm.connect_existing(s.db_file, readonly=True)
    try:
        bridges = layer_bridges.list_bridges(verify, source_kb_id=personal_kb.id, status="active")
        assert len(bridges) == 2
        assert all(b["origin"] == "ingest_grounded" for b in bridges)
        assert worldview.effective_worldview(verify, personal_kb.id) == "real"
        suggestions = layer_bridges.list_suggestions(verify, personal_kb.id, status="pending")
        assert any(sug["target_entity_id"] == "ent_spin_nova" and sug["target_theme_id"] == t_unsub["id"] for sug in suggestions)
    finally:
        verify.close()


def test_direct_kb_reference_lexicon_and_bridge_target_validation_zero_themes(tmp_path: Path) -> None:
    s = _make_settings(tmp_path)
    conn = dbm.connect(s.db_file)
    try:
        dbm.init_db(conn)
        acc = accounts_store.AccountStore(conn)
        acc.complete_setup(1, username="admin_direct_kb", display_name="Admin")
        conn.commit()
        km = KnowledgeBaseManager(s)
        rev_kb = km.define_kb("Reverse: 1999", account_id=1, is_personal=False, knowledge_type="fictional")
        pastry_kb = km.define_kb("제과", account_id=1, is_personal=False, knowledge_type="real")

        # ZERO themes created; subscribe Reverse: 1999 directly to curated 제과 KB.
        assert themes_store.list_themes(conn) == []
        layer_bridges.create_subscription(conn, kb_id=rev_kb.id, target_kb_id=pastry_kb.id, auto_ground_ingest=True)
        conn.execute("INSERT INTO documents (id, kb_id, url, canonical_url, title, raw_text, hidden, extraction_status, fetched_at) VALUES ('doc_pastry_1', ?, 'https://example.com/sacher', 'https://example.com/sacher', 'Sachertorte History', 'Viennese Sachertorte recipe and 1832 origin.', 0, 'extracted', 1.0)", (pastry_kb.id,))
        dbm.upsert_entity(conn, Entity(id="ent_sachertorte", type="Concept", name="Sachertorte", aliases=["자허토르테"], observations=["Austrian chocolate cake created in Vienna in 1832."], sources=["doc_pastry_1"]), kb_id=pastry_kb.id, commit=False)
        conn.commit()

        pastry_num = ids.format_public_id(int(pastry_kb.number or 0))
        lexicon = layer_lexicon.build_reference_lexicon(conn, rev_kb.id, title="Vienna 1913", raw_text="A character orders Sachertorte in a Vienna café.")
        assert f"[kb:{pastry_num}|real|ent:ent_sachertorte|type:Concept] Sachertorte" in lexicon

        # BridgeTargetSpec & ClientBridgeTargetSpec accept target_kb_number and reject empty target.
        spec = BridgeTargetSpec(bridge_kind="based_on_real", target_kb_number=pastry_num, target_entity_id="ent_sachertorte")
        assert spec.target_kb_number == pastry_num and spec.target_theme_number is None
        cspec = ce.ClientBridgeTargetSpec(bridge_kind="based_on_real", target_kb_number=pastry_num, target_entity_id="ent_sachertorte")
        assert cspec.target_kb_number == pastry_num and cspec.target_theme_number is None
        with pytest.raises(ValidationError):
            BridgeTargetSpec.model_validate({"bridge_kind": "based_on_real", "target_entity_id": "ent_sachertorte"})
        with pytest.raises(ValidationError):
            ce.ClientBridgeTargetSpec.model_validate({"bridge_kind": "based_on_real", "target_entity_id": "ent_sachertorte"})

        # validate_bridge_target allows based_on_real (fictional -> real) on direct KB and blocks same_subject_cross_layer (CB4).
        vbt = layer_lexicon.validate_bridge_target(conn, kb_id=rev_kb.id, source_entity_type="Concept", bridge_kind="based_on_real", target_kb_number=pastry_num, target_entity_id="ent_sachertorte")
        assert vbt.target_theme_id is None and vbt.target_kb_id == pastry_kb.id and vbt.resolved_target_entity_id == "ent_sachertorte"

        with pytest.raises(layer_lexicon.BridgeTargetValidationError) as bad_exc:
            layer_lexicon.validate_bridge_target(conn, kb_id=rev_kb.id, source_entity_type="Concept", bridge_kind="same_subject_cross_layer", target_kb_number=pastry_num, target_entity_id="ent_sachertorte")
        assert bad_exc.value.code == "bridge_kind_worldview_mismatch" and bad_exc.value.status_code == 422
    finally:
        conn.close()


def test_detect_bridge_suggestions_skips_fictional_to_public_real_auto(tmp_path: Path) -> None:
    s, conn, _, fic_kb, real_kb = _setup_world(tmp_path)
    try:
        # Both KBs are active public shared KBs with matching entities; fic_kb -> real_kb based_on_real is handled by global_real_auto and must NOT create suggestions.
        conn.execute("INSERT INTO documents (id, kb_id, url, canonical_url, title, raw_text, hidden, worldview_hint, extraction_status, fetched_at) VALUES ('doc_r_sugg', ?, 'https://example.com/rs', 'https://example.com/rs', 'Studio', 'Vesper cameo note', 0, 'real', 'extracted', 1.0)", (real_kb.id,))
        conn.execute("INSERT INTO documents (id, kb_id, url, canonical_url, title, raw_text, hidden, worldview_hint, extraction_status, fetched_at) VALUES ('doc_f_sugg', ?, 'https://example.com/fs', 'https://example.com/fs', 'Lore', 'Sachertorte scene', 0, 'fictional', 'extracted', 1.0)", (fic_kb.id,))

        dbm.upsert_entity(conn, Entity(id="ent_r_sacher", type="Concept", name="Sachertorte", observations=["Real pastry"], sources=["doc_r_sugg"]), kb_id=real_kb.id, commit=False)
        dbm.upsert_entity(conn, Entity(id="ent_f_sacher", type="Concept", name="Sachertorte", observations=["Fic pastry"], sources=["doc_f_sugg"]), kb_id=fic_kb.id, commit=False)
        dbm.upsert_entity(conn, Entity(id="ent_r_vesper", type="Person", name="Vesper", observations=["Real talk about Vesper"], sources=["doc_r_sugg"]), kb_id=real_kb.id, commit=False)
        dbm.upsert_entity(conn, Entity(id="ent_f_vesper", type="Person", name="Vesper", observations=["Fictional character"], sources=["doc_f_sugg"]), kb_id=fic_kb.id, commit=False)
        conn.commit()

        fic_suggs = layer_lexicon.detect_bridge_suggestions(conn, kb_id=fic_kb.id, document_id="doc_f_sugg")
        assert not any(sg["target_kb_id"] == real_kb.id and sg["proposed_bridge_kind"] == "based_on_real" for sg in fic_suggs)

        # real -> fictional still generates suggestions (discusses_fictional / about_work).
        real_suggs = layer_lexicon.detect_bridge_suggestions(conn, kb_id=real_kb.id, document_id="doc_r_sugg")
        assert any(sg["source_entity_id"] == "ent_r_vesper" and sg["target_entity_id"] == "ent_f_vesper" and sg["proposed_bridge_kind"] in ("discusses_fictional", "about_work") for sg in real_suggs)
    finally:
        conn.close()


def test_agent_dry_run_validates_bridges_with_the_worldview_hint_that_the_commit_writes(tmp_path: Path) -> None:
    """The commit writes the extracted `worldview_hint` before its store plan, and the bridge validation reads the worldview of the stored document. The dry run makes its plan with the same hint and writes nothing, thus the dry run and the commit agree (EXTRACTION_PATH_PARITY_DESIGN.md `PP2` audit 1, N4)."""
    s, conn, personal_kb, fic_kb, _ = _setup_world(tmp_path)
    try:
        theme = themes_store.create_theme(conn, label="Chronicle 1999", knowledge_type="fictional", now_ms=lambda: 1796488700000)
        themes_store.add_theme_member(conn, theme_id=theme["id"], kb_id=fic_kb.id, source="admin")
        conn.commit()
        layer_bridges.create_subscription(conn, kb_id=personal_kb.id, target_theme_id=theme["id"], auto_ground_ingest=True)
        conn.execute("INSERT INTO documents (id, kb_id, url, canonical_url, title, raw_text, hidden, extraction_status, fetched_at) VALUES ('doc_f1', ?, 'https://example.com/f1', 'https://example.com/f1', 'Canon', 'Canon', 0, 'extracted', 1.0)", (fic_kb.id,))
        dbm.upsert_entity(conn, Entity(id="ent_vesper", type="Person", name="Vesper", observations=["Fictional character"], sources=["doc_f1"]), kb_id=fic_kb.id, commit=False)
        dbm.upsert_entity(conn, Entity(id="ent_chronicle", type="Concept", name="Chronicle 1999", observations=["Fictional lore"], sources=["doc_f1"]), kb_id=fic_kb.id, commit=False)
        conn.commit()
        claims: dict[str, tuple[str, dict[str, Any]]] = {}
        for key in ("mention", "variant"):
            staged = ce.stage_source(conn, kb_id=personal_kb.id, account_id=1, url_or_text=f"Fan fiction {key}: Vesper meets the crew of Chronicle 1999.", title=f"Fan fiction {key}", settings=s)
            claims[key] = (staged["document_id"], ce.claim_staged_source(conn, kb_id=personal_kb.id, account_id=1, document_id=staged["document_id"], client_id="agent-test"))
        assert conn.execute("SELECT COUNT(*) FROM documents WHERE kb_id=? AND worldview_hint IS NOT NULL", (personal_kb.id,)).fetchone()[0] == 0
    finally:
        conn.close()

    def submit(key: str, entity: dict[str, Any], *, dry_run: bool) -> dict[str, Any]:
        doc_id, claim = claims[key]
        payload = {**_valid_client_payload(entities=[entity]), "worldview_hint": "fictional"}
        return ce.submit_client_extraction(s.db_file, kb_id=personal_kb.id, account_id=1, document_id=doc_id, claim_token=claim["claim_token"], expected_content_hash=claim["content_hash"], payload=payload, dry_run=dry_run, root_settings=s)

    def stored_state() -> tuple[Any, ...]:
        check = dbm.connect_existing(s.db_file, readonly=True)
        try:
            return (tuple(r[0] for r in check.execute("SELECT worldview_hint FROM documents WHERE kb_id=? ORDER BY id", (personal_kb.id,))), worldview.effective_worldview(check, personal_kb.id))
        finally:
            check.close()

    before = stored_state()
    # A fictional document can not mention a fictional work with `discusses_fictional` (real -> fictional only): the dry run gives the error that the commit gives.
    mention = {"name": "Vesper", "type": "Person", "observations": ["A fan fiction character"], "bridge_targets": [{"bridge_kind": "discusses_fictional", "target_theme_number": ids.format_public_id(theme["number"]), "target_entity_id": "ent_vesper"}]}
    dry_mention = submit("mention", mention, dry_run=True)
    assert dry_mention["ok"] is False and [e["code"] for e in dry_mention["errors"]] == ["bridge_kind_worldview_mismatch"]
    commit_mention = submit("mention", mention, dry_run=False)
    assert commit_mention["committed"] is False and [e["code"] for e in commit_mention["errors"]] == ["bridge_kind_worldview_mismatch"]
    # A fictional document can be a canon variant of a fictional work (fictional -> fictional): the dry run and the commit accept it.
    variant = {"name": "Chronicle 1999", "type": "Concept", "observations": ["A fan fiction variant"], "bridge_targets": [{"bridge_kind": "canon_variant_of", "target_theme_number": ids.format_public_id(theme["number"]), "target_entity_id": "ent_chronicle"}]}
    dry_variant = submit("variant", variant, dry_run=True)
    assert dry_variant["ok"] is True and dry_variant["errors"] == [], dry_variant
    # The dry runs wrote nothing: no hint and no promotion of the knowledge base.
    assert stored_state() == before
    assert submit("variant", variant, dry_run=False)["committed"] is True
