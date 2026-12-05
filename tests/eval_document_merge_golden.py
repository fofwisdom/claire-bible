"""Golden set evaluation suite and benchmark for Document Merge and Split (docs/design/DOCUMENT_MERGE_AND_SPLIT_DESIGN.md Section 13, DM8).

Covers positive classes (exact duplicate, mirror, AMP, HTML+PDF, series parts, paginated pages, thread)
and negative classes (versions, translations, template/release-note pages, same subject/related).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any

from claire.extract import document_merge as dm
from claire.extract.document_merge_engine import (
    MERGE_RELATIONS,
    DocumentMergeCandidateDoc,
    DocumentMergeEvidence,
    DocumentMergeJudgement,
    evaluate_document_merge,
)
from claire.ontology.base import Document, Entity
from claire.store import db as dbm
from claire.store import document_merge as store_dm
from claire.store.vectors import pack_vector


@dataclass(frozen=True)
class GoldenMergeCase:
    """One labeled golden evaluation case for Document Merge and Split."""

    case_id: str
    category: str
    expected_merge: bool
    expected_relation: str
    docs: tuple[dict[str, Any], ...]
    entities: tuple[tuple[str, str, str, tuple[str, ...]], ...] = ()
    embeddings: tuple[tuple[str, tuple[float, ...]], ...] = ()
    expect_deterministic_candidate: bool = True
    judge_output: DocumentMergeJudgement | None = None


def _build_golden_cases() -> list[GoldenMergeCase]:
    dup_body = "Distributed consensus protocols require quorum intersection across asynchronous network partitions to preserve safety invariants."
    mirror_body = "PageRank and spectral graph partitioning reveal community structure across citation networks of scientific publications."
    amp_body = "Modern WebAssembly runtimes isolate untrusted plugins with linear memory bounds checks and capability-based host imports."
    paper_html = "We introduce FlashDecoding for autoregressive inference over long context windows using parallel KV-cache reductions. DOI: 10.1145/3600000.3600001"
    paper_pdf = "FlashDecoding: Parallel KV-Cache Reductions for Long-Context Autoregressive Inference. Published at SysML. doi: 10.1145/3600000.3600001"
    rel_v1 = "Release Notes: Version 1.0 introduces the SQLite WAL backend, basic FTS search, and initial Telegram webhook routing."
    rel_v2 = "Release Notes: Version 2.0 replaces the webhook handler, adds multi-KB access control, and deprecates legacy v1 flags."

    return [
        # --- Positive classes (mergeable) ---
        GoldenMergeCase(
            case_id="pos_exact_duplicate",
            category="exact_duplicate",
            expected_merge=True,
            expected_relation="duplicate",
            docs=(
                {"id": "g_ex_1", "url": "https://journal.example/a", "title": "Consensus Safety", "raw_text": dup_body, "content_hash": "g_ex_same"},
                {"id": "g_ex_2", "url": "https://archive.example/a", "title": "Consensus Safety", "raw_text": dup_body, "content_hash": "g_ex_same"},
            ),
            judge_output=DocumentMergeJudgement(
                relation="duplicate",
                confidence=0.99,
                members=["g_ex_1", "g_ex_2"],
                rationale="Identical text ingested from two URLs.",
                evidence=[
                    DocumentMergeEvidence(document_id="g_ex_1", quotes=[dup_body[:60]]),
                    DocumentMergeEvidence(document_id="g_ex_2", quotes=[dup_body[:60]]),
                ],
            ),
        ),
        GoldenMergeCase(
            case_id="pos_mirror",
            category="mirror",
            expected_merge=True,
            expected_relation="duplicate",
            docs=(
                {"id": "g_mir_1", "url": "https://primary.example/graph-spectral", "title": "Spectral Communities", "raw_text": mirror_body, "content_hash": "g_mir_h1"},
                {"id": "g_mir_2", "url": "https://mirror.example/graph-spectral", "title": "Spectral Communities", "raw_text": mirror_body + " [Mirror copy]", "content_hash": "g_mir_h2"},
            ),
            judge_output=DocumentMergeJudgement(
                relation="duplicate",
                confidence=0.96,
                members=["g_mir_1", "g_mir_2"],
                rationale="Same article served on primary and mirror hosts.",
                evidence=[
                    DocumentMergeEvidence(document_id="g_mir_1", quotes=[mirror_body[:60]]),
                    DocumentMergeEvidence(document_id="g_mir_2", quotes=[mirror_body[:60]]),
                ],
            ),
        ),
        GoldenMergeCase(
            case_id="pos_amp",
            category="amp",
            expected_merge=True,
            expected_relation="duplicate",
            docs=(
                {"id": "g_amp_1", "url": "https://tech.example/wasm-isolation", "title": "Wasm Isolation", "raw_text": amp_body, "content_hash": "g_amp_h1"},
                {"id": "g_amp_2", "url": "https://amp.tech.example/wasm-isolation?utm_source=feed", "title": "Wasm Isolation", "raw_text": amp_body, "content_hash": "g_amp_h2"},
            ),
            judge_output=DocumentMergeJudgement(
                relation="duplicate",
                confidence=0.98,
                members=["g_amp_1", "g_amp_2"],
                rationale="AMP variant of the same canonical article.",
                evidence=[
                    DocumentMergeEvidence(document_id="g_amp_1", quotes=[amp_body[:60]]),
                    DocumentMergeEvidence(document_id="g_amp_2", quotes=[amp_body[:60]]),
                ],
            ),
        ),
        GoldenMergeCase(
            case_id="pos_html_pdf",
            category="html_pdf",
            expected_merge=True,
            expected_relation="duplicate",
            docs=(
                {"id": "g_hp_1", "url": "https://conf.example/flashdecoding.html", "title": "FlashDecoding", "source_type": "web", "raw_text": paper_html, "content_hash": "g_hp_h1"},
                {"id": "g_hp_2", "url": "https://conf.example/flashdecoding.pdf", "title": "FlashDecoding PDF", "source_type": "pdf", "raw_text": paper_pdf, "content_hash": "g_hp_h2"},
            ),
            entities=(
                ("ent_fd", "Tool", "FlashDecoding", ("g_hp_1", "g_hp_2")),
                ("ent_kv", "Concept", "KV-Cache", ("g_hp_1", "g_hp_2")),
            ),
            embeddings=(
                ("doc:g_hp_1", (1.0, 0.0, 0.0, 0.0)),
                ("doc:g_hp_2", (0.98, 0.15, 0.0, 0.0)),
            ),
            judge_output=DocumentMergeJudgement(
                relation="duplicate",
                confidence=0.94,
                members=["g_hp_1", "g_hp_2"],
                rationale="HTML landing page and PDF paper share the same DOI and core paper content.",
                evidence=[
                    DocumentMergeEvidence(document_id="g_hp_1", quotes=["We introduce FlashDecoding for autoregressive inference over long context windows"]),
                    DocumentMergeEvidence(document_id="g_hp_2", quotes=["FlashDecoding: Parallel KV-Cache Reductions for Long-Context Autoregressive Inference."]),
                ],
            ),
        ),
        GoldenMergeCase(
            case_id="pos_series_parts",
            category="series_parts",
            expected_merge=True,
            expected_relation="compilation",
            docs=(
                {"id": "g_ser_1", "url": "https://blog.example/lockfree-1", "title": "Lock-Free Queues Part 1", "author": "Ada", "raw_text": "Part one covers atomic compare-and-swap primitives and memory ordering.", "content_hash": "g_ser_h1"},
                {"id": "g_ser_2", "url": "https://blog.example/lockfree-2", "title": "Lock-Free Queues Part 2", "author": "Ada", "raw_text": "Part two covers hazard pointers and epoch-based memory reclamation.", "content_hash": "g_ser_h2"},
            ),
            judge_output=DocumentMergeJudgement(
                relation="compilation",
                confidence=0.95,
                members=["g_ser_1", "g_ser_2"],
                order=["g_ser_1", "g_ser_2"],
                title="Lock-Free Queues",
                rationale="Two sequential parts of a multi-part technical series by the same author.",
                evidence=[
                    DocumentMergeEvidence(document_id="g_ser_1", quotes=["Part one covers atomic compare-and-swap primitives and memory ordering."]),
                    DocumentMergeEvidence(document_id="g_ser_2", quotes=["Part two covers hazard pointers and epoch-based memory reclamation."]),
                ],
            ),
        ),
        GoldenMergeCase(
            case_id="pos_paginated_pages",
            category="paginated_pages",
            expected_merge=True,
            expected_relation="compilation",
            docs=(
                {"id": "g_pg_1", "url": "https://docs.example/guide?page=1", "title": "Storage Guide", "raw_text": "Page 1 describes B-tree page layouts and write-ahead log framing.", "content_hash": "g_pg_h1"},
                {"id": "g_pg_2", "url": "https://docs.example/guide?page=2", "title": "Storage Guide", "raw_text": "Page 2 describes checkpoint compaction and crash recovery steps.", "content_hash": "g_pg_h2"},
            ),
            judge_output=DocumentMergeJudgement(
                relation="compilation",
                confidence=0.96,
                members=["g_pg_1", "g_pg_2"],
                order=["g_pg_1", "g_pg_2"],
                title="Storage Guide",
                rationale="Sequential paginated pages of the same guide.",
                evidence=[
                    DocumentMergeEvidence(document_id="g_pg_1", quotes=["Page 1 describes B-tree page layouts and write-ahead log framing."]),
                    DocumentMergeEvidence(document_id="g_pg_2", quotes=["Page 2 describes checkpoint compaction and crash recovery steps."]),
                ],
            ),
        ),
        GoldenMergeCase(
            case_id="pos_thread",
            category="thread",
            expected_merge=True,
            expected_relation="compilation",
            docs=(
                {"id": "g_th_1", "url": "https://social.example/u/1001", "title": "Thread ①", "author": "linus", "published_at": "2026-11-01T12:00:00Z", "source_type": "xcom", "raw_text": "First post in the kernel scheduler thread explaining runqueue balancing.", "content_hash": "g_th_h1"},
                {"id": "g_th_2", "url": "https://social.example/u/1002", "title": "Thread ②", "author": "linus", "published_at": "2026-11-01T12:02:00Z", "source_type": "xcom", "raw_text": "Second post in the kernel scheduler thread detailing wake-up latency.", "content_hash": "g_th_h2"},
            ),
            judge_output=DocumentMergeJudgement(
                relation="compilation",
                confidence=0.93,
                members=["g_th_1", "g_th_2"],
                order=["g_th_1", "g_th_2"],
                title="Kernel Scheduler Thread",
                rationale="Consecutive posts in one author thread.",
                evidence=[
                    DocumentMergeEvidence(document_id="g_th_1", quotes=["First post in the kernel scheduler thread explaining runqueue balancing."]),
                    DocumentMergeEvidence(document_id="g_th_2", quotes=["Second post in the kernel scheduler thread detailing wake-up latency."]),
                ],
            ),
        ),
        # --- Negative classes (MUST NOT merge) ---
        GoldenMergeCase(
            case_id="neg_versions",
            category="versions",
            expected_merge=False,
            expected_relation="version",
            docs=(
                {"id": "g_ver_1", "url": "https://arxiv.org/abs/2601.00001v1", "title": "Draft v1", "raw_text": "Initial version 1 benchmark results on 7B parameters with baseline quantization.", "content_hash": "g_ver_h1"},
                {"id": "g_ver_2", "url": "https://arxiv.org/abs/2601.00001v2", "title": "Revised v2", "raw_text": "Revised version 2 adds 70B parameter ablations and corrects table three.", "content_hash": "g_ver_h2"},
            ),
            judge_output=DocumentMergeJudgement(
                relation="version",
                confidence=0.91,
                members=["g_ver_1", "g_ver_2"],
                source_document_id="g_ver_2",
                target_document_id="g_ver_1",
                directional_relation="newer_version_of",
                rationale="Distinct revised edition with new experiments.",
                evidence=[
                    DocumentMergeEvidence(document_id="g_ver_1", quotes=["Initial version 1 benchmark results on 7B parameters with baseline quantization."]),
                    DocumentMergeEvidence(document_id="g_ver_2", quotes=["Revised version 2 adds 70B parameter ablations and corrects table three."]),
                ],
            ),
        ),
        GoldenMergeCase(
            case_id="neg_translations",
            category="translations",
            expected_merge=False,
            expected_relation="translation",
            docs=(
                {"id": "g_tr_1", "url": "https://site.example/en/post", "title": "Vector Index Design", "author": "Mina", "raw_text": "This article explains approximate nearest neighbor quantization for low-memory search.", "content_hash": "g_tr_h1"},
                {"id": "g_tr_2", "url": "https://site.example/ko/post", "title": "벡터 인덱스 설계", "author": "Mina", "raw_text": "이 글은 저메모리 검색을 위한 근사 최근접 이웃 양자화 기법을 설명합니다.", "content_hash": "g_tr_h2"},
            ),
            expect_deterministic_candidate=False,
            judge_output=DocumentMergeJudgement(
                relation="translation",
                confidence=0.94,
                members=["g_tr_1", "g_tr_2"],
                source_document_id="g_tr_2",
                target_document_id="g_tr_1",
                directional_relation="translation_of",
                rationale="Korean translation of the English original.",
                evidence=[
                    DocumentMergeEvidence(document_id="g_tr_1", quotes=["This article explains approximate nearest neighbor quantization for low-memory search."]),
                    DocumentMergeEvidence(document_id="g_tr_2", quotes=["이 글은 저메모리 검색을 위한 근사 최근접 이웃 양자화 기법을 설명합니다."]),
                ],
            ),
        ),
        GoldenMergeCase(
            case_id="neg_template_release_notes",
            category="template_pages",
            expected_merge=False,
            expected_relation="different",
            docs=(
                {"id": "g_tpl_1", "url": "https://pkg.example/releases/v1.0", "title": "Release 1.0", "raw_text": rel_v1, "content_hash": "g_tpl_h1"},
                {"id": "g_tpl_2", "url": "https://pkg.example/releases/v2.0", "title": "Release 2.0", "raw_text": rel_v2, "content_hash": "g_tpl_h2"},
            ),
            expect_deterministic_candidate=False,
            judge_output=DocumentMergeJudgement(
                relation="different",
                confidence=0.90,
                members=["g_tpl_1", "g_tpl_2"],
                rationale="Two distinct release note announcements sharing template headings.",
                evidence=[
                    DocumentMergeEvidence(document_id="g_tpl_1", quotes=["Release Notes: Version 1.0 introduces the SQLite WAL backend"]),
                    DocumentMergeEvidence(document_id="g_tpl_2", quotes=["Release Notes: Version 2.0 replaces the webhook handler"]),
                ],
            ),
        ),
        GoldenMergeCase(
            case_id="neg_same_subject_related",
            category="same_subject",
            expected_merge=False,
            expected_relation="related",
            docs=(
                {"id": "g_rel_1", "url": "https://a.example/sqlite-wal", "title": "SQLite WAL Internals", "raw_text": "Write-ahead logging appends committed frames sequentially into the WAL file.", "content_hash": "g_rel_h1"},
                {"id": "g_rel_2", "url": "https://b.example/sqlite-fts5", "title": "SQLite FTS5 Ranking", "raw_text": "FTS5 computes BM25 relevance scores across tokenized inverted index postings.", "content_hash": "g_rel_h2"},
            ),
            expect_deterministic_candidate=False,
            judge_output=DocumentMergeJudgement(
                relation="related",
                confidence=0.89,
                members=["g_rel_1", "g_rel_2"],
                rationale="Both cover SQLite internals, but address separate subsystems and works.",
                evidence=[
                    DocumentMergeEvidence(document_id="g_rel_1", quotes=["Write-ahead logging appends committed frames sequentially into the WAL file."]),
                    DocumentMergeEvidence(document_id="g_rel_2", quotes=["FTS5 computes BM25 relevance scores across tokenized inverted index postings."]),
                ],
            ),
        ),
    ]


GOLDEN_CASES: list[GoldenMergeCase] = _build_golden_cases()


class _GoldenFixtureProvider:
    """Deterministic fixture provider returning curated golden judgements for evaluation."""

    name = "golden_fixture"
    model = "golden-v1"

    def __init__(self, expected_by_ids: dict[frozenset[str], DocumentMergeJudgement]) -> None:
        self._map = expected_by_ids

    def judge_document_merge(self, candidates, **kwargs) -> DocumentMergeJudgement:
        ids = frozenset(d.document_id if isinstance(d, DocumentMergeCandidateDoc) else str(d["document_id"]) for d in candidates)
        return self._map[ids]


def evaluate_golden_set() -> dict[str, Any]:
    """Run deterministic candidate detection and validated judgement evaluation across all golden cases."""
    expected_map = {frozenset(d["id"] for d in c.docs): c.judge_output for c in GOLDEN_CASES if c.judge_output is not None}
    provider = _GoldenFixtureProvider(expected_map)

    tp = fp = fn = tn = 0
    cand_hits = 0
    cand_expected = 0
    neg_false_candidates = 0
    per_case: list[dict[str, Any]] = []

    for case in GOLDEN_CASES:
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        dbm.init_db(conn)
        try:
            if case.embeddings:
                conn.execute("INSERT INTO embedding_spaces (space_id, provider, model, dim, prompt_format_version, normalized, status) VALUES ('mock:mock-sha256:4:v1_param', 'mock', 'mock-sha256', 4, 'v1_param', 1, 'active')")
                conn.execute("UPDATE knowledge_bases SET embed_provider='mock', embed_model='mock-sha256', active_space_id='mock:mock-sha256:4:v1_param' WHERE id=0")
            for doc_spec in case.docs:
                doc = Document(
                    id=doc_spec["id"],
                    url=doc_spec["url"],
                    canonical_url=doc_spec["url"],
                    title=doc_spec["title"],
                    author=doc_spec.get("author"),
                    published_at=doc_spec.get("published_at"),
                    fetched_at=100.0,
                    raw_text=doc_spec["raw_text"],
                    source_type=doc_spec.get("source_type", "web"),
                    content_hash=doc_spec["content_hash"],
                )
                dbm.insert_document(conn, doc, kb_id=0)
            for eid, etype, ename, sources in case.entities:
                dbm.upsert_entity(conn, Entity(id=eid, type=etype, name=ename, sources=list(sources)))
            for owner_id, vec in case.embeddings:
                conn.execute(
                    "INSERT INTO embeddings (owner_id, kb_id, space_id, dim, vector, model, updated_at) VALUES (?, 0, 'mock:mock-sha256:4:v1_param', ?, ?, 'mock-sha256', 1.0)",
                    (owner_id, len(vec), pack_vector(list(vec))),
                )
            conn.commit()

            det = dm.detect_candidates_for_kb(conn, 0)
            cands = store_dm.list_candidates(conn, kb_id=0, open_only=True)
            has_cand = len(cands) > 0
            if case.expect_deterministic_candidate:
                cand_expected += 1
                if has_cand:
                    cand_hits += 1
            elif has_cand:
                neg_false_candidates += 1

            validation = evaluate_document_merge(provider, list(case.docs), kb_id=0)
            assert validation.valid and validation.judgement is not None
            predicted_merge = validation.judgement.relation in MERGE_RELATIONS
            if case.expected_merge and predicted_merge:
                tp += 1
            elif not case.expected_merge and predicted_merge:
                fp += 1
            elif case.expected_merge and not predicted_merge:
                fn += 1
            else:
                tn += 1

            per_case.append(
                {
                    "case_id": case.case_id,
                    "category": case.category,
                    "candidate_detected": has_cand,
                    "predicted_relation": validation.judgement.relation,
                    "expected_relation": case.expected_relation,
                }
            )
        finally:
            conn.close()

    precision = tp / (tp + fp) if (tp + fp) > 0 else 1.0
    recall = tp / (tp + fn) if (tp + fn) > 0 else 1.0
    return {
        "total": len(GOLDEN_CASES),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "precision": precision,
        "recall": recall,
        "candidate_recall": cand_hits / cand_expected if cand_expected else 1.0,
        "negative_false_candidates": neg_false_candidates,
        "cases": per_case,
    }


def test_golden_set_covers_all_required_positive_and_negative_classes() -> None:
    """Verify the golden set exercises all Section 13 classes with zero false merges and full candidate detection."""
    categories = {c.category for c in GOLDEN_CASES}
    assert {"exact_duplicate", "mirror", "amp", "html_pdf", "series_parts", "paginated_pages", "thread"}.issubset(categories)
    assert {"versions", "translations", "template_pages", "same_subject"}.issubset(categories)

    summary = evaluate_golden_set()
    assert summary["fp"] == 0
    assert summary["fn"] == 0
    assert summary["precision"] == 1.0
    assert summary["recall"] == 1.0
    assert summary["candidate_recall"] == 1.0
    assert summary["negative_false_candidates"] == 0


if __name__ == "__main__":
    import claire_bible.bootstrap

    claire_bible.bootstrap.configure()
    print(evaluate_golden_set())
