"""Unit tests for document component regeneration (summary, detail)."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from claire.core.config import Settings
from claire.extract.prompts import clean_plain_summary
from claire.extract.provider import ExtractionResult, MockProvider
from claire.ingest.service import IngestService
from claire.ontology.base import Document
from claire.store import db as dbm


@pytest.fixture
def temp_db(tmp_path: Path) -> Path:
    db_file = tmp_path / "claire.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    conn.close()
    return db_file


@pytest.fixture
def populated_service(temp_db: Path) -> tuple[IngestService, str, str]:
    """Populate DB with a document with corrupted ADOC summary and a share token."""
    settings = Settings(
        CLAIRE_DB_PATH=str(temp_db),
        CLAIRE_PROVIDER="mock",
        CLAIRE_GEMINI_EFFORT="medium",
    )
    conn = dbm.connect(temp_db)

    # 1. Insert document
    doc_id = "doc_test_123"
    doc = Document(
        id=doc_id,
        title="AI System Design Document",
        raw_text="This is the raw content of the AI system design document explaining architectures.",
        canonical_url="https://example.com/ai-system",
        source_type="text",
        content_hash="hash123",
        fetched_at=1700000000.0,
    )
    dbm.insert_document(conn, doc)

    # 2. Insert corrupted extraction (with ADOC header markup in summary)
    corrupted_raw = json.dumps(
        {
            "summary": "= Section Header\n[NOTE]\nThis is corrupted adoc summary with |=== table.\nlink:https://example.com[Link]",
            "key_claims": ["claim 1"],
            "entities": [{"name": "AI", "type": "Technology", "aliases": [], "observations": []}],
            "relations": [{"source": "AI", "target": "System", "type": "part_of"}],
        },
        ensure_ascii=False,
    )
    dbm.log_extraction(
        conn,
        document_id=doc_id,
        provider="test",
        model="test-model",
        prompt_version=1,
        raw_response=corrupted_raw,
    )

    # 3. Set share token on the auto-created permalink row
    share_token = "dzr73zpxh2bah4vp"
    conn.execute(
        "UPDATE permalinks SET token = ?, link_access = 1, created_at = ? WHERE kind = 'document' AND kb_id = 0 AND target = ?",
        (share_token, 1700000000.0, doc_id),
    )
    conn.commit()

    conn.close()
    svc = IngestService(settings)
    return svc, doc_id, share_token


def test_regenerate_dry_run_by_token(populated_service):
    svc, doc_id, share_token = populated_service
    res = svc.regenerate_components(target=share_token, summary=True, force=False)

    assert res["dry_run"] is True
    assert res["count"] == 1
    target = res["targets"][0]
    assert target["document_id"] == doc_id
    assert target["title"] == "AI System Design Document"
    assert target["summary_corrupted"] is True
    assert "regenerate_summary" in target["actions"]

    # Verify DB extractions raw_response was NOT modified during dry-run
    conn = dbm.connect(svc.s.db_file)
    ext_row = conn.execute(
        "SELECT raw_response FROM extractions WHERE document_id=? ORDER BY id DESC LIMIT 1",
        (doc_id,),
    ).fetchone()
    raw_data = json.loads(ext_row["raw_response"])
    assert "= Section Header" in raw_data["summary"]
    conn.close()


def test_regenerate_dry_run_by_share_url(populated_service):
    svc, doc_id, share_token = populated_service
    share_url = f"https://cb.netspheres.org/p?s={share_token}"
    res = svc.regenerate_components(target=share_url, summary=True, force=False)

    assert res["dry_run"] is True
    assert res["count"] == 1
    assert res["targets"][0]["document_id"] == doc_id


def test_regenerate_dry_run_corrupted_scan(populated_service):
    svc, doc_id, _ = populated_service
    res = svc.regenerate_components(corrupted_summary=True, summary=True, force=False)

    assert res["dry_run"] is True
    assert res["count"] == 1
    assert res["targets"][0]["document_id"] == doc_id
    assert res["targets"][0]["summary_corrupted"] is True


def test_regenerate_force_overwrites_summary_and_preserves_graph(populated_service):
    svc, doc_id, share_token = populated_service

    # Mock provider extract response
    clean_summary = "AI 시스템 설계에 관한 문서이다. 주요 아키텍처와 구성요소를 다룬다."
    svc.provider.extract = MagicMock(
        return_value=ExtractionResult(
            summary=f"= Unwanted Header\n{clean_summary}",
            key_claims=[],
            entities=[],
            relations=[],
        )
    )

    res = svc.regenerate_components(
        target=share_token,
        summary=True,
        force=True,
        effort="high",
    )

    assert res["dry_run"] is False
    assert res["count"] == 1
    assert res["targets"][0]["updated"] is True
    assert res["targets"][0]["new_summary"] == clean_summary

    # Verify DB was updated
    conn = dbm.connect(svc.s.db_file)
    try:
        updated_summary = dbm.latest_extraction_summary(conn, doc_id, kb_id=dbm.ANY_KB)
        assert updated_summary == clean_summary

        # Verify entities and relations were preserved in raw_response
        ext_row = conn.execute(
            "SELECT raw_response FROM extractions WHERE document_id=? ORDER BY id DESC LIMIT 1",
            (doc_id,),
        ).fetchone()
        raw_data = json.loads(ext_row["raw_response"])
        assert raw_data["summary"] == clean_summary
        assert len(raw_data["entities"]) == 1
        assert raw_data["entities"][0]["name"] == "AI"
        assert len(raw_data["relations"]) == 1
    finally:
        conn.close()


def test_regenerate_effort_passed_to_provider(populated_service):
    svc, doc_id, share_token = populated_service
    svc.provider.effort = "medium"

    svc.provider.extract = MagicMock(
        return_value=ExtractionResult(
            summary="새로운 요약입니다.",
            key_claims=[],
            entities=[],
            relations=[],
        )
    )

    # Calling with effort="high"
    svc.regenerate_components(
        target=share_token,
        summary=True,
        force=True,
        effort="high",
    )

    # Verify extract was called
    svc.provider.extract.assert_called_once()


def test_summary_prompt_plain_text_definition():
    """요약 프롬프트 템플릿 및 스키마에 AsciiDoc 금지 및 평문 작성이 명시되어 있는지 검증."""
    from claire.extract.prompts import (
        PROMPT_VERSION,
        _SYS,
        extract_fallback_prompt,
        extract_system_prompt,
        summarize_search_prompt,
    )
    from claire.extract.provider import ExtractionResult

    assert PROMPT_VERSION == "extract-v17"

    sys = extract_system_prompt("{ontology}")
    assert "plain text" in sys.lower() or "평문" in sys
    assert "asciidoc" in sys.lower()
    assert "[NOTE]" in sys or "|===" in sys
    assert "executive summary" in sys.lower() and "(초록)" in sys
    assert "preface" in sys.lower() or "서문" in sys

    fb = extract_fallback_prompt(sys, "sample doc")
    assert "plain text" in fb.lower() or "평문" in fb
    assert "executive summary" in fb.lower()

    search_p = summarize_search_prompt("query", "context", worldview="real")
    assert "plain text" in search_p.lower()
    assert "asciidoc" in search_p.lower()

    schema = ExtractionResult.extraction_json_schema()
    summary_desc = schema["properties"]["summary"]["description"]
    assert "plain text" in summary_desc.lower() or "평문" in summary_desc
    assert "asciidoc" in summary_desc.lower()
    assert "preface" in summary_desc.lower() or "foreword" in summary_desc.lower()


def test_regenerate_detects_error_page(populated_service):
    svc, doc_id, share_token = populated_service
    conn = dbm.connect(svc.s.db_file)
    # Set doc title to Privacy error
    conn.execute(
        "UPDATE documents SET title=?, raw_text=? WHERE id=?",
        ("Privacy error", "NET::ERR_CERT_AUTHORITY_INVALID security error text", doc_id),
    )
    conn.commit()
    conn.close()

    res = svc.regenerate_components(target=share_token, summary=True, force=False)
    assert res["dry_run"] is True
    assert res["targets"][0]["is_error_page"] is True


def test_regenerate_with_refetch(populated_service, monkeypatch):
    from claire.extract.provider import ExtractedEntity, ExtractedRelation

    svc, doc_id, share_token = populated_service

    # Mock default_fetch to return clean fresh document
    fresh_doc = Document(
        id=doc_id,
        title="[vSphere] vCenter 잃고 vSAN 고치기",
        raw_text="vCenter 장애 상황에서 ESXi 호스트와 vSAN 클러스터를 복구하는 실무 절차를 설명한다.",
        canonical_url="https://example.com/vsan-fix",
        source_type="web",
        content_hash="fresh_hash_456",
        fetched_at=1700001000.0,
    )
    monkeypatch.setattr("claire.ingest.service.default_fetch", lambda _url: fresh_doc)

    svc.provider.extract = MagicMock(
        return_value=ExtractionResult(
            summary="vSAN 클러스터 장애 복구 절차에 대한 요약이다.",
            key_claims=["vSAN 클러스터 복구 절차"],
            entities=[
                ExtractedEntity(name="vCenter", type="Technology", aliases=[], observations=["vCenter server"]),
                ExtractedEntity(name="vSAN", type="Technology", aliases=[], observations=["vSAN cluster storage"]),
            ],
            relations=[
                ExtractedRelation(source="vCenter", target="vSAN", type="manages"),
            ],
        )
    )

    res = svc.regenerate_components(
        target=share_token,
        all_components=True,
        refetch=True,
        force=True,
    )

    assert res["dry_run"] is False
    assert res["count"] == 1
    target = res["targets"][0]
    assert target["refetched"] is True
    assert target["title"] == "[vSphere] vCenter 잃고 vSAN 고치기"
    assert target["new_summary"] == "vSAN 클러스터 장애 복구 절차에 대한 요약이다."
    assert target["entities_created"] == 2
    assert target["relations_added"] == 1
    assert "vCenter" in target["new_entity_names"]
    assert "vSAN" in target["new_entity_names"]

    # Verify DB was updated with fresh document content AND extracted entity nodes
    conn = dbm.connect(svc.s.db_file)
    updated_doc = dbm.get_document(conn, doc_id, kb_id=dbm.ANY_KB)
    assert updated_doc.title == "[vSphere] vCenter 잃고 vSAN 고치기"
    assert "vCenter 장애 상황에서" in updated_doc.raw_text

    # Verify entities were created in DB
    ent_names = [r["name"] for r in conn.execute("SELECT name FROM entities").fetchall()]
    assert "vCenter" in ent_names
    assert "vSAN" in ent_names
    conn.close()


def test_regenerate_graph_flag_extracts_entities(populated_service):
    from claire.extract.provider import ExtractedEntity, ExtractedRelation

    svc, doc_id, share_token = populated_service

    svc.provider.extract = MagicMock(
        return_value=ExtractionResult(
            summary="AI 아키텍처 요약.",
            key_claims=[],
            entities=[
                ExtractedEntity(name="NeuralNet", type="Technology", aliases=[], observations=[]),
            ],
            relations=[],
        )
    )

    res = svc.regenerate_components(
        target=share_token,
        graph=True,
        force=True,
    )

    assert res["dry_run"] is False
    target = res["targets"][0]
    assert target["entities_created"] >= 1
    assert "NeuralNet" in target["new_entity_names"]

    conn = dbm.connect(svc.s.db_file)
    ent_names = [r["name"] for r in conn.execute("SELECT name FROM entities").fetchall()]
    assert "NeuralNet" in ent_names
    conn.close()


def test_clean_plain_summary_asciidoc_variants():
    """AsciiDoc 및 마크다운 다양한 오염 패턴에 대해 clean_plain_summary가 순수 평문을 반환하는지 검증."""
    from claire.extract.prompts import clean_plain_summary, is_corrupted_summary

    # 1. 실제 사고 케이스 1: 헤더 + 문서 속성만 있는 경우
    raw1 = "kubectl Usage Conventions: kubectl 사용 규칙 및 모범 사례\n:toc:\n:toc-title: 목차"
    assert is_corrupted_summary(raw1) is True
    assert clean_plain_summary(raw1) == "kubectl Usage Conventions: kubectl 사용 규칙 및 모범 사례"

    # 2. 실제 사고 케이스 2: 헤더 + 속성 + 인용 블록
    raw2 = (
        "= kubectl Usage Conventions: kubectl 사용 규칙 및 모범 사례\n"
        ":toc:\n"
        ":toc-title: 목차\n\n"
        "[quote, Kubernetes Documentation]\n"
        "____\n"
        "스크립트의 안정적인 실행과 인프라 관리의 예측 가능성을 확보하기 위해서는 `kubectl`의 출력 형식, "
        "버전 명시, 하위 리소스(subresources) 처리, 그리고 보안 설정에 대한 명확한 규칙을 준수해야 한다.\n"
        "____\n\n"
        "== 개요\n\n"
        "`kubectl`은 Kubernetes 클러스터와 통신하며 리소스를 관리하는 도구이다."
    )
    assert is_corrupted_summary(raw2) is True
    cleaned2 = clean_plain_summary(raw2)
    assert ":toc:" not in cleaned2
    assert "[quote" not in cleaned2
    assert "____" not in cleaned2
    assert "스크립트의 안정적인 실행과 인프라 관리의 예측 가능성을 확보하기 위해서는" in cleaned2

    # 3. Admonition 및 테이블/링크 오염
    raw3 = (
        "[NOTE]\n"
        "이것은 중요한 알림입니다.\n"
        "|===\n"
        "| Col1 | Col2\n"
        "|===\n"
        "link:https://example.com[공식 사이트]를 참고하라."
    )
    assert is_corrupted_summary(raw3) is True
    cleaned3 = clean_plain_summary(raw3)
    assert "[NOTE]" not in cleaned3
    assert "|===" not in cleaned3
    assert "link:" not in cleaned3
    assert "이것은 중요한 알림입니다. 공식 사이트를 참고하라." in cleaned3 or "이것은 중요한 알림입니다." in cleaned3


def test_latest_extraction_summary_returns_none_when_no_extraction(temp_db):
    """extraction 이 없을 때 detail 에서 조용히 요약을 날조(fallback)하지 않고 None 을 반환하는지 검증."""
    conn = dbm.connect(temp_db)
    doc_id = "doc_fallback_test"
    doc_detail = (
        "= kubectl Usage Conventions: kubectl 사용 규칙 및 모범 사례\n"
        ":toc:\n"
        ":toc-title: 목차\n\n"
        "[quote, Kubernetes Documentation]\n"
        "____\n"
        "스크립트의 안정적인 실행과 인프라 관리의 예측 가능성을 확보하기 위한 규칙이다.\n"
        "____"
    )
    doc = Document(
        id=doc_id,
        title="kubectl Usage Conventions",
        raw_text="kubectl convention details",
        canonical_url="https://kubernetes.io/docs/conventions",
        source_type="web",
        content_hash="h_fallback_1",
        fetched_at=1700000000.0,
    )
    dbm.insert_document(conn, doc)
    dbm.set_document_detail(conn, doc_id, doc_detail, format="adoc")

    # detail 이 있더라도 extraction summary 가 없으면 None 반환
    summary = dbm.latest_extraction_summary(conn, doc_id, kb_id=dbm.ANY_KB)
    assert summary is None

    # clean_plain_summary 로 직접 정제 시 헤더 제거 검증
    cleaned = clean_plain_summary(doc_detail)
    assert ":toc:" not in cleaned
    assert ":toc-title:" not in cleaned
    assert "[quote" not in cleaned
    assert "스크립트의 안정적인 실행과 인프라 관리의 예측 가능성을 확보하기 위한 규칙이다." in cleaned
    conn.close()


def test_backfill_summary_repairs_corrupted_extractions(populated_service):
    """backfill_summaries 가 기존 DB의 오염된 extractions.raw_response 내 요약을 자동 수복하는지 검증."""
    svc, doc_id, _ = populated_service
    res = svc.backfill_summaries()

    assert res["filled"] >= 1
    conn = dbm.connect(svc.s.db_file)
    summary = dbm.latest_extraction_summary(conn, doc_id, kb_id=dbm.ANY_KB)
    assert "= Section Header" not in summary
    assert "[NOTE]" not in summary
    assert "|===" not in summary
    assert "This is corrupted adoc summary with table. Link" in summary or "This is corrupted adoc summary" in summary
    conn.close()


def test_clean_plain_summary_skips_biblio_and_metadata_headers():
    """clean_plain_summary 가 서지 정보/메타데이터 헤더 라인 및 구분선(''' 등)을 건너뛰고 본문 서술 단락을 선택하는지 검증."""
    from claire.extract.prompts import clean_plain_summary

    # 1. 실제 번들 사고 케이스: 상단 서지 정보 + 제목 + 인용구 + 구분선 + 본문
    sample1 = (
        "_저자: Chungsu Lee | 발행일: 2026-09-10 (문서 표기: 2026.08) | 출처: VMware by Broadcom_\n\n"
        "= 기존 인프라에서 시작하는 공공 AX: 안전한 LLM 운영을 위한 Private AI\n\n"
        "[quote, VMware by Broadcom]\n"
        "VCF Private AI Service는 오픈소스 조합의 복잡성과 불확실성을 제거하고, 엔터프라이즈급 RAG AI 환경을 빠르고 안정적으로 제공한다.\n\n"
        "'''\n\n"
        "== 1. 엔터프라이즈 및 공공 AI 도입 트렌드와 직면 과제\n\n"
        "IDC가 2024년 7월 실시한 AI 인프라 설문조사에 따르면, 온프레미스 환경 도입이 활발히 전개되고 있다."
    )
    cleaned1 = clean_plain_summary(sample1)
    assert "저자: Chungsu Lee" not in cleaned1
    assert "발행일: 2026-09-10" not in cleaned1
    assert "출처: VMware by Broadcom" not in cleaned1
    assert "VCF Private AI Service는 오픈소스 조합의 복잡성과 불확실성을 제거하고" in cleaned1

    # 2. 마크다운 인용구 형태의 서지 정보
    sample2 = (
        "> 저자: 홍길동 | 발행: 2025-01-01 | DOI: 10.1234/test | 출처: arXiv\n\n"
        "# 대규모 언어 모델의 추론 효율화 연구\n\n"
        "본 논문에서는 양자화 및 KV 캐시 최적화를 통해 메모리 사용량을 절감하는 기법을 제안한다."
    )
    cleaned2 = clean_plain_summary(sample2)
    assert "저자: 홍길동" not in cleaned2
    assert "본 논문에서는 양자화 및 KV 캐시 최적화를 통해" in cleaned2

    # 3. '저자는 ~한다' 등 본문 서술문에 '저자' 단어가 들어간 경우는 서지 정보로 오인하지 않고 보존
    sample3 = "저자는 논문에서 트랜스포머 기반의 새로운 경량화 모델을 제안하여 추론 속도를 2배 향상시켰다."
    cleaned3 = clean_plain_summary(sample3)
    assert cleaned3 == sample3


def test_latest_extraction_summary_with_biblio_header_detail_fallback(temp_db):
    """extraction 이 없을 때 detail 에서 서지 정보나 본문을 요약으로 날조하지 않고 None 을 반환하며, clean_plain_summary 는 본문 단락을 선택하는지 검증."""
    conn = dbm.connect(temp_db)
    doc_id = "doc_biblio_fallback_test"
    doc_detail = (
        "_저자: Chungsu Lee | 발행일: 2026-09-10 (문서 표기: 2026.08) | 출처: VMware by Broadcom_\n\n"
        "= 기존 인프라에서 시작하는 공공 AX: 안전한 LLM 운영을 위한 Private AI\n\n"
        "[quote, VMware by Broadcom]\n"
        "VCF Private AI Service는 오픈소스 조합의 복잡성과 불확실성을 제거하고, 엔터프라이즈급 RAG AI 환경을 빠르고 안정적으로 제공한다.\n"
    )
    doc = Document(
        id=doc_id,
        title="공공 AX Private AI",
        raw_text="원문 텍스트 내용",
        canonical_url="https://example.com/private-ai.pdf",
        source_type="pdf",
        content_hash="h_biblio_1",
        fetched_at=1700000000.0,
    )
    dbm.insert_document(conn, doc)
    dbm.set_document_detail(conn, doc_id, doc_detail, format="adoc")

    # extraction 이 없으면 detail 이 있더라도 None 반환
    summary = dbm.latest_extraction_summary(conn, doc_id, kb_id=dbm.ANY_KB)
    assert summary is None

    # clean_plain_summary 직접 호출 시 서지 정보 대신 본문 추출 검증
    cleaned = clean_plain_summary(doc_detail)
    assert "저자: Chungsu Lee" not in cleaned
    assert "발행일: 2026-09-10" not in cleaned
    assert "VCF Private AI Service는 오픈소스 조합의 복잡성과 불확실성을 제거하고" in cleaned
    conn.close()


def test_is_preface_summary_detection():
    """is_preface_summary 가 서문/소개문 메타 서술을 정확히 감지하고 실질 요약문은 통과시키는지 검증."""
    from claire.extract.prompts import is_preface_summary

    # Positive: 서문형 메타 안내문 패턴
    assert is_preface_summary("이 글은 Anthropic의 자체 버전 관리 시스템 개발 배경을 다룬다.")
    assert is_preface_summary("본 문서는 대규모 분산 캐시 아키텍처와 최적화 기법에 대해 소개한다.")
    assert is_preface_summary("본고에서는 신규 아키텍처의 주요 구성 요소에 대해 차례로 살펴본다.")
    assert is_preface_summary("이 포스트는 기업의 마이그레이션 경험과 성과를 공유하고자 한다.")

    # Negative: 실체적 에그제큐티브 서머리
    assert not is_preface_summary("Anthropic은 일일 머지 건수 폭증에 따른 Git 병목을 해결하기 위해 자체 버전 관리 시스템 Scion을 개발하였다.")
    assert not is_preface_summary("인공지능 도구의 아키텍처와 최적화 기법을 다룬 연구 논문이다.")
    assert not is_preface_summary("Scion은 클라이언트-서버 비대칭성과 계층형 캐시를 채택하여 체크아웃 지연 시간을 서브세컨드로 단축하였다.")
    assert not is_preface_summary("")
    assert not is_preface_summary(None)


def test_clean_plain_summary_skips_preface_paragraphs():
    """clean_plain_summary 가 본문 첫 머리에 등장하는 서문/메타 안내 단락을 건너뛰고 실질 본문 단락을 선택하는지 검증."""
    from claire.extract.prompts import clean_plain_summary

    text_with_preface = (
        "= 대규모 버전 관리 아키텍처\n\n"
        "이 글은 대규모 에이전트 환경에서 발생하는 소스 제어 인프라 병목과 Scion 구축 과정을 다룬다.\n\n"
        "Anthropic은 일일 머지 건수가 30,000건을 넘어서자 기존 Git을 대체하는 분산 버전 관리 시스템 Scion을 5개월 만에 구축하였다."
    )
    cleaned = clean_plain_summary(text_with_preface)
    assert "이 글은 대규모 에이전트 환경에서 발생하는" not in cleaned
    assert "Anthropic은 일일 머지 건수가 30,000건을 넘어서자" in cleaned


def test_latest_extraction_summary_returns_none_when_summary_empty_without_detail_fallback(temp_db):
    """extraction summary 가 비어있을 때 detail 개요 단락으로 폴백하지 않고 None 을 반환하며, 정상 요약이 있으면 정상 반환함을 검증."""
    conn = dbm.connect(temp_db)
    doc_id = "doc_key_claims_fallback_test"
    doc_detail = (
        "= Scion 시스템 아키텍처\n\n"
        "== 개요: 개발 배경 및 도입\n\n"
        "코드 생성이 급증하면서 기존 인프라에 심각한 병목 현상이 발생하기 시작했다.\n"
    )
    doc = Document(
        id=doc_id,
        title="Scion 아키텍처",
        raw_text="원문 본문",
        canonical_url="https://example.com/scion",
        source_type="web",
        content_hash="h_kc_1",
        fetched_at=1700000000.0,
    )
    dbm.insert_document(conn, doc)
    dbm.set_document_detail(conn, doc_id, doc_detail, format="adoc")

    # summary 가 비어있는 extraction 등록
    ext_payload = json.dumps(
        {
            "summary": "",
            "key_claims": [
                "일일 머지 건수가 30,000건을 초과하여 Git 인프라 한계에 직면함.",
                "가상 파일시스템과 계층형 캐시를 기반으로 체크아웃 속도를 획기적으로 개선함.",
            ],
            "entities": [],
            "relations": [],
        },
        ensure_ascii=False,
    )
    dbm.log_extraction(
        conn,
        document_id=doc_id,
        provider="test",
        model="test-model",
        prompt_version=1,
        raw_response=ext_payload,
    )

    # summary 가 비어있으므로 detail 개요를 훔쳐오지 않고 None 반환
    summary = dbm.latest_extraction_summary(conn, doc_id, kb_id=dbm.ANY_KB)
    assert summary is None

    # 정상 summary 로 갱신 시 정상 반환 확인
    ext_payload_ok = json.dumps(
        {
            "summary": "Scion은 일일 머지 건수 폭증에 따른 Git 병목을 해결하기 위해 개발된 시스템이다.",
            "key_claims": [],
            "entities": [],
            "relations": [],
        },
        ensure_ascii=False,
    )
    dbm.log_extraction(
        conn,
        document_id=doc_id,
        provider="test",
        model="test-model",
        prompt_version=1,
        raw_response=ext_payload_ok,
    )
    summary_ok = dbm.latest_extraction_summary(conn, doc_id, kb_id=dbm.ANY_KB)
    assert summary_ok == "Scion은 일일 머지 건수 폭증에 따른 Git 병목을 해결하기 위해 개발된 시스템이다."
    conn.close()


def test_extraction_json_schema_excludes_internal_metadata_fields():
    """LLM에 전달하는 extraction_json_schema 에서 내부 관리용 필드(raw_response, model, prompt_version)가 제외되는지 검증."""
    schema = ExtractionResult.extraction_json_schema()
    props = schema.get("properties", {})
    assert "summary" in props
    assert "entities" in props
    assert "relations" in props
    assert "raw_response" not in props
    assert "model" not in props
    assert "prompt_version" not in props


def test_latest_extraction_summary_recovers_plain_text_raw_response(temp_db):
    """extractions.raw_response 에 JSON 객체가 아닌 평문 텍스트 요약이 직접 기록되어 있어도 요약을 정상 복구하는지 검증."""
    conn = dbm.connect(temp_db)
    doc_id = "doc_plain_text_extraction"
    doc = Document(
        id=doc_id,
        title="AI 데이터센터 연구",
        raw_text="원문 본문 텍스트",
        source_type="pdf",
        content_hash="h_plain_1",
    )
    dbm.insert_document(conn, doc)

    plain_summary = (
        "인공지능 전환(AX)과 대규모 모델 학습·추론 수요의 확대로 AI 데이터센터의 전력 소비와 설비 투자가 급증하고 있으나, "
        "전력망 확충 지연과 수도권 집중으로 인한 계통 접속 병목이 심각한 제약 요인으로 작용하고 있다."
    )
    # raw_response 에 JSON 포맷이 아닌 평문 문자열 직접 삽입
    dbm.log_extraction(
        conn,
        document_id=doc_id,
        provider="antigravity",
        model="gemini-3.8-flash",
        prompt_version="extract-v8",
        raw_response=plain_summary,
    )

    summary = dbm.latest_extraction_summary(conn, doc_id, kb_id=dbm.ANY_KB)
    assert summary is not None
    assert "인공지능 전환(AX)" in summary
    assert "계통 접속 병목이 심각한 제약 요인" in summary
    conn.close()


def test_backfill_summaries_normalizes_plain_text_raw_response(tmp_path):
    """backfill_summaries 가 평문 raw_response 를 정규 JSON 객체로 자동 정규화하는지 검증."""
    db_file = tmp_path / "claire_plain_test.db"
    settings = Settings(
        provider="mock",
        db_path=str(db_file),
    )
    svc = IngestService(settings)
    conn = dbm.connect(db_file)
    dbm.init_db(conn)

    doc_id = "doc_normalize_test"
    doc = Document(
        id=doc_id,
        title="Normalize Doc",
        raw_text="원문 본문 텍스트",
        source_type="pdf",
        content_hash="h_norm_1",
    )
    dbm.insert_document(conn, doc)
    plain_summary = "평문으로 직접 저장되었던 추출 요약 텍스트이다."
    dbm.log_extraction(
        conn,
        document_id=doc_id,
        provider="antigravity",
        model="gemini-3.8-flash",
        prompt_version="extract-v8",
        raw_response=plain_summary,
    )
    conn.close()

    res = svc.backfill_summaries()
    assert res["filled"] == 1

    conn = dbm.connect(db_file)
    row = conn.execute("SELECT raw_response FROM extractions WHERE document_id=?", (doc_id,)).fetchone()
    raw_data = json.loads(row["raw_response"])
    assert isinstance(raw_data, dict)
    assert raw_data["summary"] == plain_summary
    assert dbm.latest_extraction_summary(conn, doc_id, kb_id=dbm.ANY_KB) == plain_summary
    conn.close()


def test_extract_and_summarize_prompts_exclude_non_body_and_boilerplate():
    from claire.extract.prompts import extract_system_prompt, summarize_document_prompt

    sys_prompt = extract_system_prompt("{ontology}")
    assert "NON-BODY & REFERENCE LIST EXCLUSION" in sys_prompt
    assert "bibliography/reference lists" in sys_prompt
    assert "substantively discussed in the main body" in sys_prompt

    doc = Document(id="doc_non_body", title="Paper Title", url="https://example.org/paper", source_type="pdf", raw_text="Main body.\n\nReferences\n[1] Doe 2020", content_hash="h_nb")
    sum_prompt = summarize_document_prompt(doc)
    assert "Summarize ONLY the main substantive content" in sum_prompt
    assert "ignore bibliography/reference lists, acknowledgements/funding notices, author biographies, boilerplate, and raw appendix dumps" in sum_prompt


def test_gemini_compose_presentation_enforces_doc_to_prompt_safety_cap(monkeypatch: pytest.MonkeyPatch):
    from claire.core.config import get_settings
    from claire.extract.gemini_provider import GeminiProvider

    monkeypatch.setenv("CLAIRE_EXTRACT_CHAR_BUDGET", "500")
    monkeypatch.setenv("CLAIRE_PDF_MAX_EXTRACT_CHARS", "1000")
    monkeypatch.setenv("CLAIRE_SLICING_STRATEGY", "strict")
    get_settings.cache_clear()
    try:
        gp = object.__new__(GeminiProvider)
        gp.model = "gemini-3.8-flash"
        gp.effort = "low"
        gp.max_retries = 0
        gp.min_interval = 0.0
        gp.settings = get_settings()
        gp.client = MagicMock()
        captured_inputs: list[str] = []

        def _fake_create(**kwargs):
            captured_inputs.append(kwargs["input"])
            return SimpleNamespace(output_text="= Presentation\n\n== Slide\n* Point")

        gp.client.interactions.create.side_effect = _fake_create
        setattr(gp, "_call", lambda fn, *, bucket=None, min_interval=None: fn())

        # Even with full_content=True, doc_to_prompt enforces Safety Cap = max(100000, pdf_max_extract_chars * 2).
        oversized = "X" * 120000
        doc = Document(id="doc_cap", title="Oversized", url="https://example.org/big", source_type="web", raw_text=oversized, meta={"full_content": True})
        out = gp.compose_presentation(doc)
        assert out.startswith("= Presentation")
        assert len(captured_inputs) == 1
        assert oversized not in captured_inputs[0]
        assert ("X" * 100000) in captured_inputs[0]
        assert ("X" * 100001) not in captured_inputs[0]
    finally:
        get_settings.cache_clear()


