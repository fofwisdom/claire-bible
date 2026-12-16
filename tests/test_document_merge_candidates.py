"""Unit tests for deterministic document merge candidates, LSH bands, Section 6.2 invariants, Q3 Dedup 3 conversion, sweep circuit breaker, and notifications."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest

from claire.core.config import ProviderUnavailableError, Settings
from claire.extract import document_merge as dm
from claire.extract import document_merge_sweep as dm_sweep
from claire.extract.document_merge_engine import DocumentMergeEvidence, DocumentMergeJudgement
from claire.extract.provider import MockProvider, UnavailableProvider
from claire.ingest import client_extraction as ce
from claire.ingest.normalize import minhash_signature
from claire.ingest.pipeline import ingest, stage_raw
from claire.ontology.base import Document, Entity
from claire.store import accounts as accounts_store
from claire.store import client_db
from claire.store import db as dbm
from claire.store import document_merge as store_dm
from claire.store import notifications as notif_store
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.vectors import VectorStore, mark_space_eos_retired, pack_vector


def _make_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    dbm.init_db(conn)
    return conn


def _add_kb(conn: sqlite3.Connection, kb_id: int, *, is_personal: bool = False, account_id: int | None = None, label: str = "Shared") -> None:
    conn.execute(
        "INSERT INTO knowledge_bases (id, seq, number, label, description, icon, is_personal, is_public, account_id, created_at, updated_at, state, knowledge_type) "
        "VALUES (?, ?, ?, ?, '', 'KB', ?, 1, ?, 1.0, 1.0, 'active', 'real')",
        (kb_id, kb_id, (1 << 56) | kb_id, label, 1 if is_personal else 0, account_id),
    )


def _add_doc(
    conn: sqlite3.Connection,
    doc_id: str,
    *,
    kb_id: int = 0,
    url: str | None = None,
    canonical_url: str | None = None,
    title: str = "Title",
    author: str | None = None,
    published_at: str | None = None,
    fetched_at: float = 100.0,
    raw_text: str = "Alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu.",
    source_type: str = "web",
    content_hash: str | None = None,
    partial: bool = False,
    hidden: int = 0,
    extraction_status: str = "extracted",
    meta: dict[str, Any] | None = None,
) -> None:
    doc = Document(
        id=doc_id,
        url=url or f"https://example.org/{doc_id}",
        canonical_url=canonical_url if canonical_url is not None else (url or f"https://example.org/{doc_id}"),
        title=title,
        author=author,
        published_at=published_at,
        fetched_at=fetched_at,
        raw_text=raw_text,
        source_type=source_type,
        content_hash=content_hash if content_hash is not None else f"hash_{doc_id}",
        partial=partial,
        meta=meta or {},
    )
    dbm.insert_document(conn, doc, kb_id=kb_id, extraction_status=extraction_status)
    if hidden:
        conn.execute("UPDATE documents SET hidden=? WHERE id=? AND kb_id=?", (int(hidden), doc_id, kb_id))
    conn.commit()


# --- duplicate signals and LSH blocking --------------------------------------


def test_duplicate_signals_content_hash_canonical_url_and_lsh_bands() -> None:
    """Verify exact content_hash, canonicalize_url normalization, and LSH MinHash band detection."""
    conn = _make_db()
    try:
        # 1. Exact content_hash
        _add_doc(conn, "d_hash_1", url="https://a.example/one", raw_text="Exact same bytes for hash check.", content_hash="same_hash_1")
        _add_doc(conn, "d_hash_2", url="https://b.example/two", raw_text="Exact same bytes for hash check.", content_hash="same_hash_1")

        # 2. Canonical URL under canonicalize_url (www + utm_source + trailing slash)
        _add_doc(conn, "d_url_1", url="https://www.canon.example/post/hello/", canonical_url="https://www.canon.example/post/hello/", raw_text="First fetch body text alpha.", content_hash="hu1")
        _add_doc(conn, "d_url_2", url="https://canon.example/post/hello?utm_source=x", canonical_url="https://canon.example/post/hello?utm_source=x", raw_text="Second fetch body text beta.", content_hash="hu2")

        # 3. MinHash LSH band blocking (>= 0.80)
        words = [f"w{i:03d}" for i in range(60)]
        t1 = " ".join(words)
        t2 = " ".join(words[:-3] + ["extra_a", "extra_b", "extra_c"])
        _add_doc(conn, "d_mh_1", url="https://mh.example/1", title="Near Match", raw_text=t1, content_hash="hm1")
        _add_doc(conn, "d_mh_2", url="https://mh.example/2", title="Near Match", raw_text=t2, content_hash="hm2")

        det = dm.detect_candidates_for_kb(conn, 0)
        assert len(det.created) == 3
        assert det.bands_backfilled >= 6
        bands_count = conn.execute("SELECT COUNT(*) FROM document_minhash_bands WHERE kb_id=0 AND document_id='d_mh_1'").fetchone()[0]
        assert bands_count == store_dm.DEFAULT_LSH_BANDS

        sets = {frozenset(c["member_ids"]): c["signals"] for c in store_dm.list_candidates(conn, kb_id=0, open_only=True)}
        assert frozenset({"d_hash_1", "d_hash_2"}) in sets
        assert "content_hash" in sets[frozenset({"d_hash_1", "d_hash_2"})]["reasons"]
        assert frozenset({"d_url_1", "d_url_2"}) in sets
        assert "canonical_url" in sets[frozenset({"d_url_1", "d_url_2"})]["reasons"]
        assert frozenset({"d_mh_1", "d_mh_2"}) in sets
        assert "minhash_lsh" in sets[frozenset({"d_mh_1", "d_mh_2"})]["reasons"]
    finally:
        conn.close()


def test_duplicate_signals_entities_embeddings_title_author_and_identifiers() -> None:
    """Verify entity Jaccard, active non-EOS embedding Top-K cosine, title+author+date window, and DOI/arXiv ID matching."""
    conn = _make_db()
    try:
        # Entity Jaccard
        _add_doc(conn, "d_ent_1", raw_text="First report on GPU clusters.", content_hash="he1")
        _add_doc(conn, "d_ent_2", raw_text="Second report on GPU clusters.", content_hash="he2")
        dbm.upsert_entity(conn, Entity(id="e1", type="Tool", name="Triton", sources=["d_ent_1", "d_ent_2"]))
        dbm.upsert_entity(conn, Entity(id="e2", type="Concept", name="FlashAttention", sources=["d_ent_1", "d_ent_2"]))

        # Active non-EOS document embeddings
        conn.execute(
            "INSERT INTO embedding_spaces (space_id, provider, model, dim, prompt_format_version, normalized, status) VALUES ('mock:mock-sha256:4:v1_param', 'mock', 'mock-sha256', 4, 'v1_param', 1, 'active')"
        )
        conn.execute("UPDATE knowledge_bases SET embed_provider='mock', embed_model='mock-sha256', active_space_id='mock:mock-sha256:4:v1_param' WHERE id=0")
        _add_doc(conn, "d_emb_1", raw_text="HTML version of paper.", content_hash="hb1")
        _add_doc(conn, "d_emb_2", raw_text="PDF formatted paper.", content_hash="hb2")
        conn.execute(
            "INSERT INTO embeddings (owner_id, kb_id, space_id, dim, vector, model, updated_at) VALUES (?, 0, 'mock:mock-sha256:4:v1_param', 4, ?, 'mock-sha256', 1.0)",
            ("doc:d_emb_1", pack_vector([1.0, 0.0, 0.0, 0.0])),
        )
        conn.execute(
            "INSERT INTO embeddings (owner_id, kb_id, space_id, dim, vector, model, updated_at) VALUES (?, 0, 'mock:mock-sha256:4:v1_param', 4, ?, 'mock-sha256', 1.0)",
            ("summary:d_emb_2", pack_vector([0.99, 0.1, 0.0, 0.0])),
        )

        # Title + author + close published date window (and far date negative)
        _add_doc(conn, "d_ta_1", title="State of Compilers", author="Alice Kim", published_at="2026-10-01", raw_text="Compiler text one.", content_hash="hta1")
        _add_doc(conn, "d_ta_2", title="State of Compilers!", author="alice kim", published_at="2026-10-04", raw_text="Compiler text two.", content_hash="hta2")
        _add_doc(conn, "d_ta_far", title="State of Compilers", author="Alice Kim", published_at="2026-11-20", raw_text="Compiler text three.", content_hash="hta3")

        # Matching DOI and arXiv ID
        _add_doc(conn, "d_doi_1", raw_text="Published article DOI: 10.1145/3503222.3507701 in proceedings.", content_hash="hd1")
        _add_doc(conn, "d_doi_2", raw_text="Preprint copy", meta={"doi": "10.1145/3503222.3507701"}, content_hash="hd2")
        _add_doc(conn, "d_ax_1", url="https://arxiv.org/html/2501.01234", raw_text="HTML render of paper.", content_hash="ha1")
        _add_doc(conn, "d_ax_2", raw_text="See arXiv:2501.01234v2 for details.", content_hash="ha2")
        conn.commit()

        dm.detect_candidates_for_kb(conn, 0)
        sets = {frozenset(c["member_ids"]): c["signals"] for c in store_dm.list_candidates(conn, kb_id=0, open_only=True)}
        assert "entity_jaccard" in sets[frozenset({"d_ent_1", "d_ent_2"})]["reasons"]
        assert "embedding_cosine" in sets[frozenset({"d_emb_1", "d_emb_2"})]["reasons"]
        assert frozenset({"d_ta_1", "d_ta_2"}) in sets
        assert "d_ta_far" not in sets[frozenset({"d_ta_1", "d_ta_2"})]
        assert "doi_match" in sets[frozenset({"d_doi_1", "d_doi_2"})]["reasons"]
        assert "arxiv_match" in sets[frozenset({"d_ax_1", "d_ax_2"})]["reasons"]

        # EOS space suppresses embedding neighbors
        mark_space_eos_retired(conn, "mock:mock-sha256:4:v1_param")
        conn.execute("DELETE FROM document_merge_candidates")
        conn.commit()
        dm.detect_candidates_for_kb(conn, 0)
        sets_eos = {frozenset(c["member_ids"]) for c in store_dm.list_candidates(conn, kb_id=0, open_only=True)}
        assert frozenset({"d_emb_1", "d_emb_2"}) not in sets_eos
    finally:
        conn.close()


# --- compilation signals -----------------------------------------------------


def test_compilation_signals_all_six_detectors() -> None:
    """Verify URL sequence, title markers, partial continuation, consecutive posts, domain+author window, and raw_inbox upload batch."""
    conn = _make_db()
    try:
        # 1. URL sequence (page=N, /N/, -part-N, p=N)
        _add_doc(conn, "c_url_1", url="https://blog.example/essay?page=1", raw_text="Page one content.", content_hash="cu1")
        _add_doc(conn, "c_url_2", url="https://blog.example/essay?page=2", raw_text="Page two content.", content_hash="cu2")
        _add_doc(conn, "c_part_1", url="https://notes.example/series-part-1", raw_text="Series part one.", content_hash="cp1")
        _add_doc(conn, "c_part_2", url="https://notes.example/series-part-2", raw_text="Series part two.", content_hash="cp2")

        # 2. Title sequence markers ((1), 1/3, Part 2, 上/下, 제2부, #2, ①)
        _add_doc(conn, "c_t1", title="Memory Models (1)", author="Bob", raw_text="First installment.", content_hash="ct1")
        _add_doc(conn, "c_t2", title="Memory Models (2)", author="Bob", raw_text="Second installment.", content_hash="ct2")
        _add_doc(conn, "c_ko1", title="시스템 설계 제1부", author="Kim", raw_text="First Korean part.", content_hash="cko1")
        _add_doc(conn, "c_ko2", title="시스템 설계 제2부", author="Kim", raw_text="Second Korean part.", content_hash="cko2")
        _add_doc(conn, "c_cjk1", title="古代史 上", author="Li", raw_text="Upper volume.", content_hash="ccjk1")
        _add_doc(conn, "c_cjk2", title="古代史 下", author="Li", raw_text="Lower volume.", content_hash="ccjk2")
        _add_doc(conn, "c_circ1", title="Compiler ①", author="Park", raw_text="Circled one.", content_hash="cc1")
        _add_doc(conn, "c_circ2", title="Compiler ②", author="Park", raw_text="Circled two.", content_hash="cc2")

        # 3. Partial document + continuation
        overlap = "therefore the scheduler places each task on the nearest NUMA node"
        _add_doc(conn, "c_cont_1", url="https://cut.example/a", raw_text=f"Introductory analysis of kernel scheduling and {overlap}", partial=True, content_hash="ccont1")
        _add_doc(conn, "c_cont_2", url="https://cut.example/b", raw_text=f"{overlap} while avoiding cross-socket cache misses.", partial=False, content_hash="ccont2")

        # 4. Consecutive posts by one author/channel
        _add_doc(conn, "c_thr_1", url="https://social.example/s/101", title="Scheduler notes A", author="dana", published_at="2026-10-10T10:00:00Z", raw_text="Thread first post.", source_type="xcom", meta={"channel": "dana_feed"}, content_hash="cthr1")
        _add_doc(conn, "c_thr_2", url="https://social.example/s/102", title="Scheduler notes B", author="dana", published_at="2026-10-10T10:05:00Z", raw_text="Thread second post.", source_type="xcom", meta={"channel": "dana_feed"}, content_hash="cthr2")

        # 5. Same domain + same author + close publication date window
        _add_doc(conn, "c_dom_1", url="https://essay.example/alpha", title="First Essay", author="Grace", published_at="2026-09-01", raw_text="Unnumbered first post.", content_hash="cdom1")
        _add_doc(conn, "c_dom_2", url="https://essay.example/omega", title="Second Essay", author="Grace", published_at="2026-09-03", raw_text="Unnumbered second post.", content_hash="cdom2")

        # 6. Sequential filenames in same raw_inbox upload batch
        _add_doc(conn, "c_up_1", url="file:///tmp/notes_01.txt", title="Upload A", raw_text="Upload part 1.", content_hash="cup1")
        _add_doc(conn, "c_up_2", url="file:///tmp/notes_02.txt", title="Upload B", raw_text="Upload part 2.", content_hash="cup2")
        conn.execute("INSERT INTO raw_inbox (kb_id, received_at, source, user_id, kind, payload, file_name, document_id, status) VALUES (0, 5000.0, 'web', 10, 'file', 'notes_01.txt', 'notes_01.txt', 'c_up_1', 'done')")
        conn.execute("INSERT INTO raw_inbox (kb_id, received_at, source, user_id, kind, payload, file_name, document_id, status) VALUES (0, 5010.0, 'web', 10, 'file', 'notes_02.txt', 'notes_02.txt', 'c_up_2', 'done')")
        conn.commit()

        dm.detect_candidates_for_kb(conn, 0)
        sets = {frozenset(c["member_ids"]): c["signals"] for c in store_dm.list_candidates(conn, kb_id=0, open_only=True)}
        assert "url_sequence" in sets[frozenset({"c_url_1", "c_url_2"})]["reasons"]
        assert "url_sequence" in sets[frozenset({"c_part_1", "c_part_2"})]["reasons"]
        assert "title_sequence" in sets[frozenset({"c_t1", "c_t2"})]["reasons"]
        assert "title_sequence" in sets[frozenset({"c_ko1", "c_ko2"})]["reasons"]
        assert "title_sequence" in sets[frozenset({"c_cjk1", "c_cjk2"})]["reasons"]
        assert "title_sequence" in sets[frozenset({"c_circ1", "c_circ2"})]["reasons"]
        assert "partial_continuation" in sets[frozenset({"c_cont_1", "c_cont_2"})]["reasons"]
        assert "consecutive_posts" in sets[frozenset({"c_thr_1", "c_thr_2"})]["reasons"]
        assert "domain_author_window" in sets[frozenset({"c_dom_1", "c_dom_2"})]["reasons"]
        assert "raw_inbox_batch" in sets[frozenset({"c_up_1", "c_up_2"})]["reasons"]
    finally:
        conn.close()


# --- cluster size cap & anti-chaining ----------------------------------------


def test_cluster_size_caps_split_oversized_components_deterministically() -> None:
    """Verify duplicate cap (8) and compilation cap (20) split oversized chains without giant clusters."""
    conn = _make_db()
    try:
        # Duplicate cluster of 11 identical-hash documents -> split into <= 8
        for idx in range(11):
            _add_doc(conn, f"dup_{idx:02d}", title=f"Dup {idx}", raw_text="Shared identical body text for cap test.", content_hash="cap_same_hash")
        # Compilation sequence of 25 pages -> split into <= 20
        for idx in range(1, 26):
            _add_doc(conn, f"comp_{idx:02d}", url=f"https://book.example/ch?page={idx}", title=f"Book page {idx}", raw_text=f"Chapter text {idx}.", content_hash=f"comp_hash_{idx}")

        dm.detect_candidates_for_kb(conn, 0)
        cands = store_dm.list_candidates(conn, kb_id=0, open_only=True)
        dup_cands = [c for c in cands if c["signals"]["kind"] == "duplicate"]
        comp_cands = [c for c in cands if c["signals"]["kind"] == "compilation"]

        assert len(dup_cands) >= 2
        assert all(2 <= len(c["member_ids"]) <= 8 for c in dup_cands)
        assert len(comp_cands) == 2
        assert [len(c["member_ids"]) for c in sorted(comp_cands, key=lambda x: len(x["member_ids"]), reverse=True)] == [20, 5]
    finally:
        conn.close()


# --- Section 6.2 hard invariants ---------------------------------------------


def test_section_6_2_invariants_and_open_merge_expansion() -> None:
    """Verify compiled exclusion, open merge expansion, active exclusion hash sensitivity, pending deferral, hidden rules, and set_key deduplication."""
    conn = _make_db()
    try:
        # 1. Compiled doc excluded
        _add_doc(conn, "comp_root", source_type="compilation", content_hash="shared_comp_h")
        _add_doc(conn, "norm_doc", source_type="web", content_hash="shared_comp_h")
        dm.detect_candidates_for_kb(conn, 0)
        assert store_dm.list_candidates(conn, kb_id=0, open_only=True) == []

        # 2. Hidden=1 rules: compilation excludes hidden=1; duplicate requires >=1 visible member
        long_dup = " ".join(f"hidden_tok_{i:02d}" for i in range(40))
        _add_doc(conn, "hid_a", raw_text=long_dup, content_hash="hid_h", hidden=1)
        _add_doc(conn, "hid_b", raw_text=long_dup, content_hash="hid_h", hidden=1)
        _add_doc(conn, "hid_c1", url="https://hid.example/s?page=1", raw_text="P1", content_hash="hc1", hidden=1)
        _add_doc(conn, "hid_c2", url="https://hid.example/s?page=2", raw_text="P2", content_hash="hc2", hidden=0)
        dm.detect_candidates_for_kb(conn, 0)
        assert store_dm.list_candidates(conn, kb_id=0, open_only=True) == []

        # Make hid_b visible -> now duplicate candidate forms (1 visible + 1 hidden)
        conn.execute("UPDATE documents SET hidden=0 WHERE id='hid_b'")
        conn.commit()
        det = dm.detect_candidates_for_kb(conn, 0)
        assert len(det.created) == 1
        # Running again deduplicates by set_key
        det_again = dm.detect_candidates_for_kb(conn, 0)
        assert det_again.created == []

        # 3. Apply merge on {hid_a, hid_b}, then add hid_d -> expands open merge
        cand_id = det.created[0]
        pid = store_dm.create_proposal(conn, kb_id=0, candidate_id=cand_id, kind="duplicate", member_ids=["hid_a", "hid_b"], member_content_hashes={"hid_a": "hid_h", "hid_b": "hid_h"}, judgement={"relation": "duplicate"}, status="open")
        store_dm.set_candidate_status(conn, cand_id, "judged", expect="open")
        store_dm.apply_merge(conn, proposal_id=pid, actor_account_id=1)

        _add_doc(conn, "hid_d", raw_text=long_dup, content_hash="hid_h", hidden=0)
        det_exp = dm.detect_candidates_for_kb(conn, 0)
        assert len(det_exp.created) == 1
        expanded = store_dm.get_candidate(conn, det_exp.created[0])
        assert expanded is not None
        assert sorted(expanded["member_ids"]) == ["hid_a", "hid_b", "hid_d"]

        # 4. Active exclusion blocks until content hash changes
        store_dm.set_candidate_status(conn, det_exp.created[0], "closed", close_reason="test")
        store_dm.add_exclusion(conn, kb_id=0, member_ids=["hid_a", "hid_b", "hid_d"], content_hashes={"hid_a": "hid_h", "hid_b": "hid_h", "hid_d": "hid_h"}, source="reject")
        conn.commit()
        assert dm.detect_candidates_for_kb(conn, 0).created == []

        conn.execute("UPDATE documents SET content_hash='hid_h_v2' WHERE id='hid_d'")
        conn.commit()
        assert len(dm.detect_candidates_for_kb(conn, 0).created) == 1
    finally:
        conn.close()


# --- Q3 Dedup 3 conversion in ingest/pipeline.py ----------------------------


def test_dedup3_allows_ingest_and_registers_candidate(tmp_path: Path) -> None:
    """Verify Q3: Dedup 3 near-duplicate ingest proceeds without drop or overwrite and registers a merge candidate."""
    db_file = tmp_path / "claire.db"
    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
        vstore = VectorStore(conn, "brute")
        base = " ".join(f"tok_{i:03d}" for i in range(140))
        d1 = Document(url="https://near.example/1", canonical_url="https://near.example/1", title="Paper One", raw_text=base, source_type="web", content_hash="h_near_1")
        d2 = Document(url="https://near.example/2", canonical_url="https://near.example/2", title="Paper One Mirror", raw_text=base + " appendix", source_type="web", content_hash="h_near_2")

        r1 = ingest("https://near.example/1", conn=conn, provider=MockProvider(), vstore=vstore, fetch_fn=lambda _u, full_content=False: d1, data_dir=tmp_path)
        r2 = ingest("https://near.example/2", conn=conn, provider=MockProvider(), vstore=vstore, fetch_fn=lambda _u, full_content=False: d2, data_dir=tmp_path)

        assert not r1.duplicate and not r2.duplicate
        assert r1.document_id is not None and r2.document_id is not None
        assert r1.document_id != r2.document_id
        assert dbm.counts(conn)["documents"] == 2

        cands = store_dm.list_candidates(conn, kb_id=0, open_only=True)
        assert len(cands) == 1
        assert sorted(cands[0]["member_ids"]) == sorted([r1.document_id, r2.document_id])

        # stage_only + force near-duplicate does NOT overwrite existing document
        d3 = Document(url="https://near.example/3", canonical_url="https://near.example/3", title="Paper One Staged", raw_text=base + " mirror", source_type="web", content_hash="h_near_3")
        r3 = stage_raw("https://near.example/3", conn=conn, fetch_fn=lambda _u, full_content=False: d3, data_dir=tmp_path, force=True)
        assert r3.staged is True
        assert r3.updated is False
        assert r3.document_id not in (r1.document_id, r2.document_id)
        assert dbm.counts(conn)["documents"] == 3
    finally:
        conn.close()


def test_agent_commit_runs_the_revision_check_and_registers_candidate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`D8` on the agent path: the agent commit runs the merge candidate check as the last step of the store, as a revision of the staged document (EXTRACTION_PATH_PARITY_DESIGN.md `W6`)."""
    settings = Settings(_env_file=None, CLAIRE_DB_PATH=str(tmp_path / "data" / "claire.db"), CLAIRE_PROVIDER="mock", CLAIRE_ENVIRONMENT="development")
    settings.db_file.parent.mkdir(parents=True, exist_ok=True)
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        acc = accounts_store.AccountStore(conn)
        acc.complete_setup(1, username="admin_dm", display_name="Admin")
        alice = acc.create_member(username="alice_dm", display_name="Alice")
        conn.commit()
    finally:
        conn.close()
    kb = KnowledgeBaseManager(settings).define_kb("Alice Personal KB", account_id=alice.id, is_personal=True)
    base = " ".join(f"tok_{i:03d}" for i in range(140))
    provider = MockProvider()
    checks: list[tuple[str, str]] = []
    real_revision_check = dm.post_revision_candidate_check

    def spy_revision_check(conn: sqlite3.Connection, *, kb_id: int, document_id: str, inbox_id: int | None) -> Any:
        checks.append(("post_revision", document_id))
        return real_revision_check(conn, kb_id=kb_id, document_id=document_id, inbox_id=inbox_id)

    monkeypatch.setattr(dm, "post_revision_candidate_check", spy_revision_check)
    conn = dbm.connect_existing(settings.db_file)
    try:
        _add_doc(conn, "doc_dm_seed", kb_id=kb.id, url="https://near.example/seed", title="Paper One", raw_text=base)
        staged_doc = Document(id="doc_dm_agent", url="https://near.example/agent", canonical_url="https://near.example/agent", title="Paper One Mirror", raw_text=base + " appendix", source_type="text", fetched_at=100.0)
        staged = stage_raw("doc_dm_agent", conn=conn, prefetched=staged_doc, kb_id=kb.id, settings=settings, data_dir=settings.data_dir, account_id=alice.id, source="cli")
        assert staged.error is None and staged.staged, staged
        # The staging registers the candidate already. Remove it, so that only the check of the commit can register it again.
        assert len(store_dm.list_candidates(conn, kb_id=kb.id, open_only=True)) == 1
        conn.execute("DELETE FROM document_merge_members")
        conn.execute("DELETE FROM document_merge_candidates")
        conn.commit()
        claim = ce.claim_staged_source(conn, kb_id=kb.id, account_id=alice.id, document_id="doc_dm_agent", client_id="dm-agent", root_settings=settings, root_provider=provider)
    finally:
        conn.close()
    payload = {"schema_version": ce.CLIENT_EXTRACTION_SCHEMA_VERSION, "summary": "Paper One lists the tokens of the corpus.", "detail": "= Paper One Mirror\n\n== Summary\n\nPaper One lists the tokens of the corpus.\n", "entities": [{"name": "Paper One", "type": "Paper", "worldview": "real", "aliases": [], "observations": ["Lists the tokens of the corpus"]}], "relations": []}
    done = ce.submit_client_extraction(settings.db_file, kb_id=kb.id, account_id=alice.id, document_id="doc_dm_agent", claim_token=claim["claim_token"], expected_content_hash=claim["content_hash"], payload=payload, dry_run=False, root_settings=settings, root_provider=provider)
    assert done["ok"] is True and done["committed"] is True, done.get("errors")
    assert checks == [("post_revision", "doc_dm_agent")]
    conn = dbm.connect_existing(settings.db_file)
    try:
        cands = store_dm.list_candidates(conn, kb_id=kb.id, open_only=True)
    finally:
        conn.close()
    assert [sorted(c["member_ids"]) for c in cands] == [["doc_dm_agent", "doc_dm_seed"]]


# --- Sweep, pending deferral, circuit breaker, follow-up, split, notifications


def test_sweep_pending_deferral_lock_schedule_and_circuit_breaker() -> None:
    """Verify pending deferral, process lock, default-off schedule, max calls, 3-error -> 600s circuit breaker, and C2 ProviderUnavailableError."""
    conn = _make_db()
    try:
        # Schedule is OFF by default
        due, reason = dm_sweep.sweep_due(conn, now=1000.0)
        assert (due, reason) == (False, "sweep_disabled")
        dm.write_setting(conn, dm.KEY_SWEEP_ENABLED, True)
        due2, reason2 = dm_sweep.sweep_due(conn, now=1000.0)
        assert (due2, reason2) == (True, "due")

        # Pending candidate is deferred (0 model calls, remains open)
        body = "Pending body text long enough for verification quote check."
        _add_doc(conn, "p1", raw_text=body, content_hash="same_p", extraction_status="pending")
        _add_doc(conn, "p2", raw_text=body, content_hash="same_p", extraction_status="extracted")
        dm.detect_candidates_for_kb(conn, 0)
        assert len(store_dm.list_candidates(conn, kb_id=0, open_only=True)) == 1

        res_wait = dm_sweep.run_sweep(conn, kb_ids=[0], provider=MockProvider(), detect_first=False, now=1000.0)
        assert res_wait.deferred == 1
        assert res_wait.model_calls == 0
        assert len(store_dm.list_candidates(conn, kb_id=0, open_only=True)) == 1

        # C2: UnavailableProvider raises ProviderUnavailableError once candidate is extracted (no silent fallback)
        conn.execute("UPDATE documents SET extraction_status='extracted' WHERE id='p1'")
        conn.commit()
        with pytest.raises(ProviderUnavailableError):
            dm_sweep.run_sweep(conn, kb_ids=[0], provider=UnavailableProvider("no key"), detect_first=False, now=1010.0)

        # Process lock raises SweepRunning when held
        assert dm_sweep.reserve_sweep() is True
        try:
            with pytest.raises(dm_sweep.SweepRunning):
                dm_sweep.run_sweep(conn, kb_ids=[0], provider=MockProvider(), detect_first=False)
        finally:
            dm_sweep.release_reserved_sweep()

        # 3-error -> 600s circuit breaker across consecutive failing evaluations
        class _FailingProvider(MockProvider):
            def judge_document_merge(self, candidates, **kwargs):
                raise RuntimeError("upstream 503")

        # Reset run streak after ProviderUnavailable test
        conn.execute("DELETE FROM document_merge_runs")
        conn.commit()
        for idx in range(3):
            _add_doc(conn, f"err_{idx}_a", raw_text=f"Error body {idx} long quote verification string.", content_hash=f"eh_{idx}")
            _add_doc(conn, f"err_{idx}_b", raw_text=f"Error body {idx} long quote verification string.", content_hash=f"eh_{idx}")
        dm.detect_candidates_for_kb(conn, 0)

        res_cb = dm_sweep.run_sweep(conn, kb_ids=[0], provider=_FailingProvider(), detect_first=False, now=2000.0)
        assert res_cb.errors == 3
        assert res_cb.circuit_open is True
        is_open, until = store_dm.is_circuit_breaker_open(conn, kb_scope="0", now=2100.0)
        assert is_open is True
        assert until == pytest.approx(2600.0)

        # Subsequent sweep inside 600s cooldown skips model calls immediately
        res_skip = dm_sweep.run_sweep(conn, kb_ids=[0], provider=MockProvider(), detect_first=False, now=2100.0)
        assert res_skip.circuit_open is True
        assert res_skip.model_calls == 0

        # After cooldown expires, max_calls limit caps calls and sweep succeeds
        res_ok = dm_sweep.run_sweep(conn, kb_ids=[0], provider=MockProvider(), limit=1, detect_first=False, now=2700.0)
        assert res_ok.circuit_open is False
        assert res_ok.model_calls == 1
        assert res_ok.limit_reached is True
    finally:
        conn.close()


def test_sweep_followup_subset_split_proposal_non_merge_and_notifications(tmp_path: Path) -> None:
    """Verify follow-up subset proposal, Dedup 2 revision split proposal, non-merge directional recording, and KB-private notifications."""
    db_file = tmp_path / "claire.db"
    conn = dbm.connect(db_file)
    cfile = client_db.client_db_path(db_file)
    cconn = client_db.connect_client_db(cfile)
    cconn.close()
    try:
        dbm.init_db(conn)
        conn.execute("INSERT OR IGNORE INTO accounts (id, public_id, username, display_name, role, status, created_at, updated_at) VALUES (1, ?, 'admin', 'Admin', 'admin', 'active', 1.0, 1.0)", ((1 << 56) | 1,))
        conn.execute("INSERT OR IGNORE INTO accounts (id, public_id, username, display_name, role, status, created_at, updated_at) VALUES (2, ?, 'alice', 'Alice', 'member', 'active', 1.0, 1.0)", ((1 << 56) | 2,))
        conn.execute("INSERT OR IGNORE INTO accounts (id, public_id, username, display_name, role, status, created_at, updated_at) VALUES (3, ?, 'mod', 'Mod', 'member', 'active', 1.0, 1.0)", ((1 << 56) | 3,))
        _add_kb(conn, 10, is_personal=False, account_id=None, label="Shared KB")
        _add_kb(conn, 20, is_personal=True, account_id=2, label="Alice Personal")
        conn.execute("INSERT INTO kb_memberships (kb_id, account_id, public_id, role, state, requested_at) VALUES (10, 3, ?, 'moderator', 'active', 1.0)", ((1 << 56) | 300,))
        conn.commit()

        # 1. Shared KB: 3-member duplicate candidate -> proposal -> reject -> follow-up subset proposal
        shared_txt = "Shared knowledge base verbatim quote text exceeding twenty-four chars."
        for did in ("s1", "s2", "s3"):
            _add_doc(conn, did, kb_id=10, raw_text=shared_txt, content_hash="hs_shared")
        res1 = dm_sweep.run_sweep(conn, kb_ids=[10], provider=MockProvider(), now=100.0)
        assert res1.proposals_created == 1
        pid1 = res1.created_proposal_ids[0]
        store_dm.record_verdict(conn, proposal_id=pid1, account_id=3, verdict="reject", note="s3 does not belong", now=110.0)
        conn.commit()

        res_follow = dm_sweep.run_sweep(conn, kb_ids=[10], provider=MockProvider(), detect_first=False, now=120.0)
        assert res_follow.proposals_created == 1
        prop_follow = store_dm.get_proposal(conn, res_follow.created_proposal_ids[0])
        assert prop_follow is not None
        assert sorted(prop_follow["member_ids"]) == ["s1", "s2"]

        # 2. Personal KB: compilation proposal -> notifications go ONLY to owner (2), NEVER to admin (1)
        _add_doc(conn, "p_c1", kb_id=20, title="Diary Part 1", author="Alice", raw_text="Personal diary entry part one quote text here.", content_hash="hpc1")
        _add_doc(conn, "p_c2", kb_id=20, title="Diary Part 2", author="Alice", raw_text="Personal diary entry part two quote text here.", content_hash="hpc2")
        res_pers = dm_sweep.run_sweep(conn, kb_ids=[20], provider=MockProvider(), now=200.0)
        assert res_pers.proposals_created == 1

        # 3. Non-merge directional judgement recording (version)
        _add_doc(conn, "v_1", kb_id=10, title="Spec v1", raw_text="Specification version one unique text segment here.", content_hash="hv1")
        _add_doc(conn, "v_2", kb_id=10, title="Spec v2", raw_text="Specification version two unique text segment here.", content_hash="hv2")
        store_dm.create_candidate(conn, kb_id=10, member_ids=["v_1", "v_2"], signals={"kind": "duplicate", "reasons": ["title_author_date"]}, now=250.0)
        conn.commit()

        class _VersionProvider(MockProvider):
            def judge_document_merge(self, candidates, **kwargs):
                return DocumentMergeJudgement(
                    relation="version",
                    confidence=0.92,
                    members=["v_1", "v_2"],
                    source_document_id="v_2",
                    target_document_id="v_1",
                    directional_relation="newer_version_of",
                    rationale="v_2 is a newer revision of v_1.",
                    evidence=[
                        DocumentMergeEvidence(document_id="v_1", quotes=["Specification version one unique text segment here."]),
                        DocumentMergeEvidence(document_id="v_2", quotes=["Specification version two unique text segment here."]),
                    ],
                )

        res_ver = dm_sweep.run_sweep(conn, kb_ids=[10], provider=_VersionProvider(), detect_first=False, now=260.0)
        assert res_ver.non_merge_judgements == 1
        ver_props = [p for p in store_dm.list_proposals(conn, kb_id=10) if p["status"] == "expired"]
        assert len(ver_props) == 1
        assert ver_props[0]["directional_relation"] == "newer_version_of"

        # 4. Revision re-verification hook -> split proposal when open merge member diverges
        applied = store_dm.apply_merge(conn, proposal_id=res_follow.created_proposal_ids[0], actor_account_id=3, now=270.0)
        dbm.update_document_content(
            conn,
            "s2",
            title="Completely Rewritten Doc",
            raw_text="Unrelated topic about astrophysics and stellar nucleosynthesis completely diverging.",
            content_hash="hs_diverged",
            fetched_at=280.0,
            kb_id=10,
        )
        dm.post_revision_candidate_check(conn, kb_id=10, document_id="s2")
        res_split = dm_sweep.run_sweep(conn, kb_ids=[10], provider=MockProvider(), detect_first=False, now=290.0)
        assert res_split.split_proposals_created == 1
        split_prop = store_dm.get_proposal(conn, res_split.created_proposal_ids[0])
        assert split_prop is not None
        assert split_prop["kind"] == "split"
        assert split_prop["merge_id"] == applied["id"]

        # Verify notifications in client.db
        cconn = client_db.connect_client_existing(cfile, readonly=True)
        try:
            admin_notes = notif_store.list_notifications(cconn, 1, limit=20)
            alice_notes = notif_store.list_notifications(cconn, 2, limit=20)
            mod_notes = notif_store.list_notifications(cconn, 3, limit=20)
        finally:
            cconn.close()

        assert all("/syndication?stage=contribute&tab=kb_manage" in n.target_path for n in admin_notes)
        assert all("/settings/kb?tab=personal" not in n.target_path for n in admin_notes)
        assert any(n.kind == "document_merge_proposed" and "/settings/kb?tab=personal&proposal=" in n.target_path for n in alice_notes)
        assert any(n.kind == "document_merge_proposed" and "/syndication?stage=contribute&tab=kb_manage" in n.target_path for n in mod_notes)

        # Verify DM8 label report
        rep = dm_sweep.report(conn)
        assert rep["kinds"]["duplicate"]["wrong"] >= 1
    finally:
        conn.close()
