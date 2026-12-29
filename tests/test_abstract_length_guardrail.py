"""Unit tests for the 500-character abstract guardrail, condense_summary, and separate_summarize persistence."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from claire.core.config import Settings
from claire.extract import prompts
from claire.extract.gemini_provider import GeminiProvider
from claire.extract.provider import (
    ExtractedEntity,
    ExtractionContent,
    ExtractionResult,
    FeatureRoutedProvider,
    MockProvider,
    RelationJudgement,
    get_provider,
)
from claire.ingest.pipeline import IngestReport, extract_resolve_store
from claire.ingest.service import IngestService
from claire.ontology.base import Document
from claire.store import db as dbm
from claire.store.vectors import VectorStore


def _memory_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    dbm.init_db(conn)
    return conn


def _sample_doc(doc_id: str = "doc_abstract_1") -> Document:
    return Document(
        id=doc_id,
        title="Abstract Length Architecture",
        url=f"https://example.org/{doc_id}",
        canonical_url=f"https://example.org/{doc_id}",
        source_type="web",
        raw_text="Claire Engine extracts entities and generates a concise Korean abstract for each document.",
        content_hash=f"hash_{doc_id}",
    )


def test_prompt_and_schema_500_char_abstract_rules() -> None:
    assert prompts.ABSTRACT_MAX_CHARS == 500
    assert prompts.PROMPT_VERSION == "extract-v19"

    sys_prompt = prompts.extract_system_prompt("ONTOLOGY")
    assert "1-3 factual sentences" in sys_prompt
    assert "at most 500 characters" in sys_prompt
    assert "recommended 250-400 characters" in sys_prompt
    assert prompts.ABSTRACT_NO_PARENTHESES_EN in sys_prompt
    assert f"  * Initialisms & Proper Nouns: {prompts.ABSTRACT_INITIALS_RULE_EN}\n" in sys_prompt
    assert "{" not in sys_prompt.replace("ONTOLOGY", "")

    fallback = prompts.extract_fallback_prompt(sys_prompt, "BODY")
    assert "1-3 factual plain text sentences" in fallback
    assert "at most 500 characters" in fallback
    assert "recommended 250-400 characters" in fallback
    assert "or parentheses)" in fallback
    assert f"(Summary initialisms & proper nouns: {prompts.ABSTRACT_INITIALS_RULE_EN})\n" in fallback

    sum_prompt = prompts.summarize_document_prompt(_sample_doc())
    assert "1 to 3 sentence" in sum_prompt
    assert "3 to 5 sentence" not in sum_prompt
    assert "at most 500 characters" in sum_prompt
    assert "recommended 250-400 characters" in sum_prompt
    assert prompts.ABSTRACT_NO_PARENTHESES_EN in sum_prompt
    assert prompts.ABSTRACT_INITIALS_RULE_EN in sum_prompt

    condense_prompt = prompts.condense_summary_prompt("긴 한국어 초록 본문이다.")
    assert "1 to 3 factual sentences" in condense_prompt
    assert "at most 500 characters" in condense_prompt
    assert "recommended 250-400 characters" in condense_prompt
    assert prompts.ABSTRACT_NO_PARENTHESES_EN in condense_prompt
    assert prompts.ABSTRACT_INITIALS_RULE_EN in condense_prompt
    assert "긴 한국어 초록 본문이다." in condense_prompt

    custom_prompt = prompts.condense_summary_prompt("긴 초록이다.", max_chars=300)
    assert "at most 300 characters" in custom_prompt

    summary_desc = ExtractionContent.model_fields["summary"].description or ""
    schema_desc = ExtractionResult.extraction_json_schema()["properties"]["summary"]["description"]
    assert summary_desc == schema_desc
    assert "1-3 factual sentences" in schema_desc
    assert "at most 500 characters" in schema_desc
    assert "recommended 250-400 characters" in schema_desc
    assert "Do NOT use parenthetical expressions." in schema_desc
    assert prompts.ABSTRACT_INITIALS_RULE_EN in schema_desc

    from claire.ingest.client_extraction import get_extraction_spec

    spec = get_extraction_spec()
    assert prompts.ABSTRACT_INITIALS_RULE_EN in spec["prompts"]["extract_system_prompt"]
    assert prompts.ABSTRACT_INITIALS_RULE_EN in spec["json_schema"]["properties"]["summary"]["description"]
    assert prompts.ABSTRACT_INITIALS_RULE_EN not in prompts.render_detail_prompt("본문", [], merged=False, template="standard")
    assert prompts.ABSTRACT_INITIALS_RULE_EN not in prompts.summarize_search_prompt("질의", "맥락", worldview="real")


def test_gemini_provider_condense_summary_normalizes_plain_text() -> None:
    gp = object.__new__(GeminiProvider)
    gp.model = "gemini-3.8-flash"
    gp.effort = "low"
    gp.max_retries = 0
    gp.min_interval = 0.0
    gp.client = MagicMock()
    captured: list[dict[str, Any]] = []

    def _fake_create(**kwargs: Any) -> Any:
        captured.append(kwargs)
        return SimpleNamespace(output_text="= 제목\n\n**핵심 기술**을 적용하여 지연 시간을 줄였다.")

    gp.client.interactions.create.side_effect = _fake_create
    setattr(gp, "_call", lambda fn, *, bucket=None, min_interval=None: fn())

    assert gp.condense_summary("   ") == ""
    assert captured == []

    condensed = gp.condense_summary("매우 긴 원본 초록이다. " * 40, max_chars=450, effort="medium")
    assert condensed == "핵심 기술을 적용하여 지연 시간을 줄였다."
    assert len(captured) == 1
    assert "at most 450 characters" in captured[0]["input"]
    assert captured[0]["generation_config"]["thinking_level"] == "medium"


def test_mock_and_feature_routed_provider_condense_summary(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_provider = MockProvider()
    short = "짧은 초록이다."
    assert mock_provider.condense_summary(short, max_chars=500) == short
    long_text = ("핵심 알고리즘의 성능과 메모리 효율을 개선한다. " * 30).strip()
    condensed = mock_provider.condense_summary(long_text, max_chars=500)
    assert condensed and len(condensed) <= 500

    calls: list[tuple[str, int, str | None]] = []

    class _CondenseSlotProvider:
        def __init__(self, model_name: str, *, with_condense: bool = True) -> None:
            self.name = "gemini"
            self.model = model_name
            self.effort = "medium"
            self._with_condense = with_condense
            if with_condense:
                self.condense_summary = self._condense  # type: ignore[assignment]

        def _condense(self, summary: str, *, max_chars: int = prompts.ABSTRACT_MAX_CHARS, effort: str | None = None) -> str:
            calls.append((self.model, max_chars, effort))
            return "라우팅된 압축 초록이다."

    import claire.extract.provider as provider_mod

    monkeypatch.setattr(provider_mod, "_build_direct_provider", lambda slot_settings: _CondenseSlotProvider(slot_settings.gemini_model))
    settings = Settings(
        _env_file=None,
        CLAIRE_PROVIDER="gemini",
        CLAIRE_ENVIRONMENT="development",
        GEMINI_API_KEY="test-key",
        feature_routing={
            "extract_graph": {"provider": "gemini", "model": "gemini-3.8-flash", "effort": "medium"},
            "summarize": {"provider": "gemini", "model": "gemini-4-hydrogen", "effort": "high"},
        },
    )
    routed = get_provider(settings)
    assert isinstance(routed, FeatureRoutedProvider)
    assert routed.condense_summary("긴 초록이다.", max_chars=480, effort="low") == "라우팅된 압축 초록이다."
    assert calls == [("gemini-4-hydrogen", 480, "low")]

    monkeypatch.setattr(provider_mod, "_build_direct_provider", lambda slot_settings: _CondenseSlotProvider(slot_settings.gemini_model, with_condense=False))
    routed_no_condense = FeatureRoutedProvider(settings)
    assert routed_no_condense.condense_summary("긴 초록이다.") == ""
    assert routed_no_condense.lineage.summarize()["stages"] == []


def test_pipeline_condense_guardrail_one_shot_and_persists_raw_response() -> None:
    overlong_summary = "가" * 620
    condensed_ok = "압축된 핵심 초록이다."
    condensed_still_over = "나" * 520

    class _OverlongProvider(MockProvider):
        def __init__(self, condensed_reply: str) -> None:
            self.condensed_reply = condensed_reply
            self.condense_calls: list[tuple[str, int, str | None]] = []

        def extract(self, doc: Document, ontology_block: str = "", *, reference_lexicon: str = "") -> ExtractionResult:
            payload = {
                "summary": overlong_summary,
                "key_claims": ["claim"],
                "entities": [{"name": "Claire Engine", "type": "Tool", "worldview": "real", "observations": ["engine"]}],
                "relations": [],
            }
            return ExtractionResult(
                summary=overlong_summary,
                key_claims=["claim"],
                entities=[ExtractedEntity(name="Claire Engine", type="Tool", worldview="real", observations=["engine"])],
                relations=[],
                raw_response=json.dumps(payload, ensure_ascii=False),
                model="mock-overlong",
                prompt_version=prompts.PROMPT_VERSION,
            )

        def condense_summary(self, summary: str, *, max_chars: int = prompts.ABSTRACT_MAX_CHARS, effort: str | None = None) -> str:
            self.condense_calls.append((summary, max_chars, effort))
            return self.condensed_reply

    # 1. Overlong summary condenses once to <= 500 chars and persists into extractions.raw_response.
    conn = _memory_db()
    vstore = VectorStore(conn, "brute")
    doc = _sample_doc("doc_condense_ok")
    dbm.insert_document(conn, doc)
    provider = _OverlongProvider(condensed_ok)
    report = IngestReport(document_id=doc.id, title=doc.title, source_type=doc.source_type)

    ok, err = extract_resolve_store(conn, provider, vstore, doc, report, is_revision=False, classify_watch=False)
    assert ok is True and err is None
    assert len(provider.condense_calls) == 1
    assert provider.condense_calls[0][1] == prompts.ABSTRACT_MAX_CHARS
    assert report.summary == condensed_ok
    assert dbm.latest_extraction_summary(conn, doc.id, kb_id=dbm.ANY_KB) == condensed_ok

    # 2. One-shot guarantee: a shorter but still > 500 char condensed reply is adopted without a second call.
    doc2 = _sample_doc("doc_condense_oneshot")
    dbm.insert_document(conn, doc2)
    provider2 = _OverlongProvider(condensed_still_over)
    report2 = IngestReport(document_id=doc2.id, title=doc2.title, source_type=doc2.source_type)

    ok2, err2 = extract_resolve_store(conn, provider2, vstore, doc2, report2, is_revision=False, classify_watch=False)
    assert ok2 is True and err2 is None
    assert len(provider2.condense_calls) == 1
    assert report2.summary == condensed_still_over
    assert dbm.latest_extraction_summary(conn, doc2.id, kb_id=dbm.ANY_KB) == condensed_still_over


def test_pipeline_condense_guardrail_fail_open_and_skip_cases() -> None:
    overlong = "다" * 610
    short = "라" * 200

    class _ControlledProvider(MockProvider):
        def __init__(self, initial_summary: str, *, behavior: str) -> None:
            self.initial_summary = initial_summary
            self.behavior = behavior
            self.condense_count = 0

        def extract(self, doc: Document, ontology_block: str = "", *, reference_lexicon: str = "") -> ExtractionResult:
            payload = {
                "summary": self.initial_summary,
                "key_claims": [],
                "entities": [{"name": "Engine", "type": "Tool", "worldview": "real", "observations": ["obs"]}],
                "relations": [],
            }
            return ExtractionResult(
                summary=self.initial_summary,
                key_claims=[],
                entities=[ExtractedEntity(name="Engine", type="Tool", worldview="real", observations=["obs"])],
                relations=[],
                raw_response=json.dumps(payload, ensure_ascii=False),
                model="mock-ctrl",
                prompt_version=prompts.PROMPT_VERSION,
            )

        def condense_summary(self, summary: str, *, max_chars: int = prompts.ABSTRACT_MAX_CHARS, effort: str | None = None) -> str:
            self.condense_count += 1
            if self.behavior == "raise":
                raise RuntimeError("transient provider error")
            if self.behavior == "empty":
                return "   "
            if self.behavior == "longer":
                return summary + "추가"
            return "압축 완료이다."

    conn = _memory_db()
    vstore = VectorStore(conn, "brute")

    for idx, behavior in enumerate(("raise", "empty", "longer"), start=1):
        doc = _sample_doc(f"doc_fail_open_{idx}")
        dbm.insert_document(conn, doc)
        prov = _ControlledProvider(overlong, behavior=behavior)
        rep = IngestReport(document_id=doc.id, title=doc.title, source_type=doc.source_type)
        ok, err = extract_resolve_store(conn, prov, vstore, doc, rep, is_revision=False, classify_watch=False)
        assert ok is True and err is None
        assert prov.condense_count == 1
        assert rep.summary == overlong
        assert dbm.latest_extraction_summary(conn, doc.id, kb_id=dbm.ANY_KB) == overlong

    # Summary within 500 chars skips condense_summary.
    doc_short = _sample_doc("doc_short_skip")
    dbm.insert_document(conn, doc_short)
    prov_short = _ControlledProvider(short, behavior="ok")
    rep_short = IngestReport(document_id=doc_short.id, title=doc_short.title, source_type=doc_short.source_type)
    ok_s, err_s = extract_resolve_store(conn, prov_short, vstore, doc_short, rep_short, is_revision=False, classify_watch=False)
    assert ok_s is True and err_s is None
    assert prov_short.condense_count == 0
    assert rep_short.summary == short

    # graph_only preserves prior_summary without calling condense_summary.
    doc_go = _sample_doc("doc_graph_only_skip")
    dbm.insert_document(conn, doc_go)
    dbm.log_extraction(
        conn,
        document_id=doc_go.id,
        provider="mock",
        model="mock-prior",
        prompt_version=prompts.PROMPT_VERSION,
        raw_response=json.dumps({"summary": overlong, "entities": [], "relations": []}, ensure_ascii=False),
    )
    prov_go = _ControlledProvider("새 추출 초록이다.", behavior="ok")
    rep_go = IngestReport(document_id=doc_go.id, title=doc_go.title, source_type=doc_go.source_type)
    ok_g, err_g = extract_resolve_store(conn, prov_go, vstore, doc_go, rep_go, graph_only=True, is_revision=True, classify_watch=False)
    assert ok_g is True and err_g is None
    assert prov_go.condense_count == 0
    assert rep_go.summary == overlong
    assert dbm.latest_extraction_summary(conn, doc_go.id, kb_id=dbm.ANY_KB) == overlong


def test_separate_summarize_persists_into_extractions_and_runs_condense_guardrail(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str]] = []
    summarize_outputs = {
        "doc_sep_short": "별도 요약 슬롯이 생성한 간결한 초록이다.",
        "doc_sep_long": "마" * 640,
    }
    condensed_sep = "별도 요약 슬롯 초록을 500자 이내로 압축한 결과이다."

    class _FakeStageProvider:
        def __init__(self, slot_name: str, model_name: str) -> None:
            self.name = slot_name
            self.model = model_name
            self.effort = "medium"
            self.embed_model = model_name

        def has_embed_capability(self) -> bool:
            return True

        def extract(self, doc: Document, ontology_block: str = "", *, effort: str | None = None) -> ExtractionResult:
            calls.append(("extract", self.model))
            payload = {
                "summary": "extract 슬롯의 기존 초록이다.",
                "key_claims": ["claim"],
                "entities": [{"name": "Claire Engine", "type": "Tool", "worldview": "real", "observations": ["engine"]}],
                "relations": [],
            }
            return ExtractionResult(
                summary=payload["summary"],
                key_claims=["claim"],
                entities=[ExtractedEntity(name="Claire Engine", type="Tool", worldview="real", observations=["engine"])],
                relations=[],
                raw_response=json.dumps(payload, ensure_ascii=False),
                model=self.model,
                prompt_version=prompts.PROMPT_VERSION,
            )

        def summarize_document(self, doc: Document, *, effort: str | None = None) -> str:
            calls.append(("summarize_document", self.model))
            return summarize_outputs[doc.id]

        def condense_summary(self, summary: str, *, max_chars: int = prompts.ABSTRACT_MAX_CHARS, effort: str | None = None) -> str:
            calls.append(("condense_summary", self.model))
            return condensed_sep

        def render_detail(self, doc: Document, format: str = "adoc", focus: str | None = None, *, template: str, effort: str | None = None) -> str:
            calls.append(("render_detail", self.model))
            return "상세 본문이다."

        def embed(self, text: str, *, task_type: str | None = None, title: str | None = None) -> list[float]:
            return [0.5] * 8

        def judge_same_entity(self, mc: Any, *, document_id: str | None = None) -> bool:
            return False

        def judge_relationship(self, rc: Any, *, document_id: str | None = None) -> RelationJudgement:
            return RelationJudgement(has_relation=False, reason="none")

    import claire.extract.provider as provider_mod

    monkeypatch.setattr(provider_mod, "_build_direct_provider", lambda slot_settings: _FakeStageProvider(slot_settings.provider, slot_settings.gemini_model))
    settings = Settings(
        _env_file=None,
        CLAIRE_PROVIDER="gemini",
        CLAIRE_ENVIRONMENT="development",
        GEMINI_API_KEY="test-key",
        feature_routing={
            "extract_graph": {"provider": "gemini", "model": "gemini-3.8-flash", "effort": "medium"},
            "summarize": {"provider": "gemini", "model": "gemini-4-hydrogen", "effort": "high"},
            "embed": {"provider": "gemini", "model": "gemini-embedding-001", "effort": ""},
        },
    )
    routed = get_provider(settings)
    assert isinstance(routed, FeatureRoutedProvider)

    conn = _memory_db()
    vstore = VectorStore(conn, "brute")

    # 1. separate_summarize output <= 500 chars persists to extractions.raw_response.
    doc_short = _sample_doc("doc_sep_short")
    dbm.insert_document(conn, doc_short)
    rep_short = IngestReport(document_id=doc_short.id, title=doc_short.title, source_type=doc_short.source_type)
    ok, err = extract_resolve_store(conn, routed, vstore, doc_short, rep_short, settings=settings, is_revision=False, classify_watch=False)
    assert ok is True and err is None
    assert rep_short.summary == summarize_outputs["doc_sep_short"]
    assert dbm.latest_extraction_summary(conn, doc_short.id, kb_id=dbm.ANY_KB) == summarize_outputs["doc_sep_short"]
    assert ("condense_summary", "gemini-4-hydrogen") not in calls

    # 2. separate_summarize output > 500 chars condenses once and persists the condensed text.
    doc_long = _sample_doc("doc_sep_long")
    dbm.insert_document(conn, doc_long)
    rep_long = IngestReport(document_id=doc_long.id, title=doc_long.title, source_type=doc_long.source_type)
    ok2, err2 = extract_resolve_store(conn, routed, vstore, doc_long, rep_long, settings=settings, is_revision=False, classify_watch=False)
    assert ok2 is True and err2 is None
    assert ("condense_summary", "gemini-4-hydrogen") in calls
    assert rep_long.summary == condensed_sep
    assert dbm.latest_extraction_summary(conn, doc_long.id, kb_id=dbm.ANY_KB) == condensed_sep


def test_service_regenerate_summary_applies_one_shot_condense_and_fails_open(tmp_path: Path) -> None:
    db_file = tmp_path / "claire.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    doc = _sample_doc("doc_regen_condense")
    dbm.insert_document(conn, doc)
    share_token = "dzr73zpxh2bah4vp"
    conn.execute(
        "UPDATE permalinks SET token = ?, link_access = 1, created_at = ? WHERE kind = 'document' AND kb_id = 0 AND target = ?",
        (share_token, 1700000000.0, doc.id),
    )
    dbm.log_extraction(
        conn,
        document_id=doc.id,
        provider="mock",
        model="mock",
        prompt_version=prompts.PROMPT_VERSION,
        raw_response=json.dumps({"summary": "기존 초록이다.", "key_claims": [], "entities": [], "relations": []}, ensure_ascii=False),
    )
    conn.commit()
    conn.close()

    s = Settings(
        _env_file=None,
        CLAIRE_DB_PATH=str(db_file),
        CLAIRE_DATA_DIR=tmp_path,
        CLAIRE_PROVIDER="mock",
        CLAIRE_VECTOR_BACKEND="brute",
        CLAIRE_ENVIRONMENT="development",
    )
    svc = IngestService(s)

    overlong = "바" * 630
    condensed = "재생성 후 500자 이내로 압축된 초록이다."
    condense_calls: list[tuple[str, int, str | None]] = []

    class _RegenProvider(MockProvider):
        def __init__(self, *, should_fail: bool = False) -> None:
            self.should_fail = should_fail

        def extract(self, doc: Document, ontology_block: str = "", *, effort: str | None = None, reference_lexicon: str = "") -> ExtractionResult:
            return ExtractionResult(summary=overlong, model="mock-regen", prompt_version=prompts.PROMPT_VERSION)

        def condense_summary(self, summary: str, *, max_chars: int = prompts.ABSTRACT_MAX_CHARS, effort: str | None = None) -> str:
            condense_calls.append((summary, max_chars, effort))
            if self.should_fail:
                raise RuntimeError("condense failed")
            return condensed

    svc.provider = _RegenProvider(should_fail=False)
    res = svc.regenerate_components(target=share_token, summary=True, force=True, effort="medium")
    assert res["targets"][0]["new_summary"] == condensed
    assert len(condense_calls) == 1
    assert condense_calls[0][1:] == (prompts.ABSTRACT_MAX_CHARS, "medium")

    conn = dbm.connect(s.db_file)
    assert dbm.latest_extraction_summary(conn, doc.id, kb_id=dbm.ANY_KB) == condensed
    conn.close()

    # Fail open when condense_summary raises an exception.
    svc.provider = _RegenProvider(should_fail=True)
    res_fail_open = svc.regenerate_components(target=share_token, summary=True, force=True, effort="low")
    assert res_fail_open["targets"][0]["new_summary"] == overlong
    assert len(condense_calls) == 2

    conn = dbm.connect(s.db_file)
    assert dbm.latest_extraction_summary(conn, doc.id, kb_id=dbm.ANY_KB) == overlong
    conn.close()
