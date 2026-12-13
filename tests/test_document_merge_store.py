"""Tests for Wave 1 DM1/DM6 storage core of Document Merge and Split."""

from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

import pytest

from claire.accounts.provider_policy import ProviderBudgetExceeded, ProviderContext, ServerTier
from claire.accounts import server_tier
from claire.collaboration import contributions
from claire.extract.provider import MockProvider
from claire.ingest import normalize, source_types
from claire.ontology.base import Document
from claire.store import db as dbm
from claire.store import document_merge as dm
from claire.store import federation as federation_store
from claire.store import kb_collab
from claire.store import permalinks


def _setup_db(tmp_path) -> sqlite3.Connection:
    conn = dbm.connect(tmp_path / "claire.db")
    dbm.init_db(conn)
    return conn


def _add_account(conn: sqlite3.Connection, account_id: int, username: str) -> None:
    now = 1_700_000_000.0
    conn.execute(
        "INSERT INTO accounts (id, public_id, username, role, status, created_at, updated_at) VALUES (?, ?, ?, 'member', 'active', ?, ?)",
        (account_id, 10_000_000 + account_id, username, now, now),
    )
    conn.commit()


def _add_kb(conn: sqlite3.Connection, kb_id: int, *, is_personal: bool = True, account_id: int | None = None) -> None:
    now = 1_700_000_000.0
    if is_personal:
        conn.execute(
            "INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, created_at, updated_at) VALUES (?, ?, '', 1, 0, ?, ?, ?)",
            (kb_id, kb_id, account_id, now, now),
        )
    else:
        conn.execute(
            "INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, created_by_account_id, join_policy, state, knowledge_type, created_at, updated_at) VALUES (?, ?, ?, 0, 1, NULL, ?, 'approval', 'active', 'real', ?, ?)",
            (kb_id, kb_id, f"Shared {kb_id}", account_id or 1, now, now),
        )
    conn.commit()


def _insert_doc(
    conn: sqlite3.Connection,
    doc_id: str,
    *,
    kb_id: int = 0,
    title: str = "Title",
    raw_text: str = "Body text for document",
    url: str | None = None,
    fetched_at: float = 100.0,
    partial: bool = False,
    hidden: bool = False,
    source_type: str = "web",
    extraction_status: str = "extracted",
    content_hash: str | None = None,
) -> Document:
    ch = content_hash if content_hash is not None else normalize.content_hash(title, raw_text)
    doc = Document(
        id=doc_id,
        url=url or f"https://example.com/{doc_id}",
        canonical_url=url or f"https://example.com/{doc_id}",
        title=title,
        fetched_at=fetched_at,
        raw_text=raw_text,
        source_type=source_type,
        content_hash=ch,
        partial=partial,
    )
    dbm.insert_document(conn, doc, kb_id=kb_id, extraction_status=extraction_status)
    if hidden:
        conn.execute("UPDATE documents SET hidden=1 WHERE id=?", (doc_id,))
        conn.commit()
    return doc


def _make_proposal(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    kind: str,
    member_ids: list[str],
    order: list[str] | None = None,
    title: str | None = None,
    candidate_id: int | None = None,
    directional_relation: str | None = None,
) -> int:
    ph = ",".join("?" for _ in member_ids)
    rows = conn.execute(f"SELECT id, content_hash FROM documents WHERE id IN ({ph})", tuple(member_ids)).fetchall()
    hashes = {str(r["id"]): str(r["content_hash"] or "") for r in rows}
    return dm.create_proposal(
        conn,
        kb_id=kb_id,
        candidate_id=candidate_id,
        kind=kind,
        member_ids=member_ids,
        member_content_hashes=hashes,
        order=order,
        title=title,
        judgement={"relation": kind, "confidence": 0.95, "rationale": "Match", "directional_relation": directional_relation},
        directional_relation=directional_relation,
        provider="mock",
        model="mock-v1",
        prompt_version="dm-v1",
    )


def test_v70_migration_idempotency_and_removals(tmp_path):
    conn = _setup_db(tmp_path)
    try:
        assert dbm.SCHEMA_VERSION >= 70
        assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION
        expected_tables = {
            "document_merge_candidates",
            "document_merge_proposals",
            "document_merge_verdicts",
            "document_merges",
            "document_merge_members",
            "document_merge_exclusions",
            "document_merge_state",
            "document_minhash_bands",
            "document_merge_runs",
        }
        tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert expected_tables.issubset(tables)

        # Simulate a true v69 database without v70 tables, migrate to v70, then re-run init_db for idempotency.
        for tbl in (
            "document_merge_state",
            "document_merge_members",
            "document_merges",
            "document_merge_verdicts",
            "document_merge_exclusions",
            "document_minhash_bands",
            "document_merge_runs",
            "document_merge_proposals",
            "document_merge_candidates",
        ):
            conn.execute(f"DROP TABLE IF EXISTS {tbl}")
        conn.execute("UPDATE meta SET value='69' WHERE key='schema_version'")
        conn.commit()
        dbm.init_db(conn)
        tables_after_upgrade = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert expected_tables.issubset(tables_after_upgrade)

        _insert_doc(conn, "d1", kb_id=0, raw_text="alpha content")
        _insert_doc(conn, "d2", kb_id=0, raw_text="alpha content copy")
        pid = _make_proposal(conn, kb_id=0, kind="duplicate", member_ids=["d1", "d2"])
        merge = dm.apply_merge(conn, proposal_id=pid, actor_account_id=1)

        dbm.init_db(conn)
        assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION >= 70
        assert dm.get_merge(conn, merge["id"]) is not None

        # Legacy destructive merge helpers are removed; compilation source_type is registered.
        assert not hasattr(dbm, "merge_documents")
        assert not hasattr(dbm, "_repoint_sources_json")
        assert not hasattr(permalinks, "merge_documents")
        assert "compilation" in source_types.CORE_SOURCE_TYPES
        assert source_types.is_synthetic_source_type("compilation")
    finally:
        conn.close()


def test_representative_deterministic_selection_and_m1_to_m5(tmp_path):
    conn = _setup_db(tmp_path)
    try:
        _add_account(conn, 2, "alice")
        _add_kb(conn, 10, is_personal=False, account_id=2)

        # Longer hidden doc loses to shorter visible doc; partial loses to non-partial; earlier fetched_at and lexical ID break ties.
        _insert_doc(conn, "d_hidden_long", kb_id=10, raw_text="x" * 200, fetched_at=1.0, hidden=True)
        _insert_doc(conn, "d_partial_long", kb_id=10, raw_text="x" * 150, fetched_at=2.0, partial=True)
        _insert_doc(conn, "d_b", kb_id=10, raw_text="x" * 80, fetched_at=10.0)
        _insert_doc(conn, "d_a", kb_id=10, raw_text="x" * 80, fetched_at=10.0)
        _insert_doc(conn, "d_winner", kb_id=10, raw_text="x" * 100, fetched_at=20.0)

        # Record baseline M1/M5 state: permalink tokens, entity sources, proposition evidence, and federation objects.
        tok_winner = permalinks.ensure_document(conn, "d_winner", 10)
        tok_copy = permalinks.ensure_document(conn, "d_a", 10)
        conn.execute(
            "INSERT INTO entities (id, kb_id, type, name, norm_name, sources, created_at, updated_at) VALUES ('e1', 10, 'Concept', 'Test', 'test', ?, 1.0, 1.0)",
            (json.dumps(["d_winner", "d_a"]),),
        )
        federation_store.publish_document(conn, account_id=2, kb_id=10, document_id="d_a", published_by_account_id=2, salt=b"test-salt-123456", now=1.0)
        conn.commit()
        outbox_before = conn.execute("SELECT COUNT(*) FROM federation_outbox").fetchone()[0]
        docs_before = [dict(r) for r in conn.execute("SELECT * FROM documents WHERE kb_id=10 ORDER BY id").fetchall()]

        pid = _make_proposal(conn, kb_id=10, kind="duplicate", member_ids=["d_hidden_long", "d_partial_long", "d_b", "d_a", "d_winner"])
        merge = dm.apply_merge(conn, proposal_id=pid, actor_account_id=2, now=50.0)
        assert merge["representative_document_id"] == "d_winner"

        # M1: member documents, permalinks, entity sources unchanged; M5: no federation activity sent.
        docs_after_apply = [dict(r) for r in conn.execute("SELECT * FROM documents WHERE kb_id=10 ORDER BY id").fetchall()]
        assert docs_after_apply == docs_before
        resolved_copy = permalinks.resolve(conn, tok_copy)
        resolved_winner = permalinks.resolve(conn, tok_winner)
        assert resolved_copy is not None and resolved_copy.target == "d_a"
        assert resolved_copy.alias is None
        assert resolved_winner is not None and resolved_winner.target == "d_winner"
        assert json.loads(conn.execute("SELECT sources FROM entities WHERE id='e1'").fetchone()[0]) == ["d_winner", "d_a"]
        assert conn.execute("SELECT COUNT(*) FROM federation_outbox").fetchone()[0] == outbox_before

        # Shared KB moderation log recorded.
        mod_logs = kb_collab.list_moderation_log(conn, 10)
        assert any(m["action"] == "document_merge_apply" and m["reason"] == "duplicate" for m in mod_logs)

        # M3: rebuild_document_merge_state matches current state cache exactly.
        cached = [dict(r) for r in conn.execute("SELECT * FROM document_merge_state ORDER BY document_id").fetchall()]
        dm.rebuild_document_merge_state(conn, kb_id=10)
        rebuilt = [dict(r) for r in conn.execute("SELECT * FROM document_merge_state ORDER BY document_id").fetchall()]
        assert rebuilt == cached

        # Tie-breakers: visible non-partial same length -> earliest fetched_at -> lexical ID.
        assert dm.select_representative([
            {"id": "d_b", "hidden": 0, "partial": 0, "raw_text": "abcd", "fetched_at": 10.0},
            {"id": "d_a", "hidden": 0, "partial": 0, "raw_text": "abcd", "fetched_at": 10.0},
        ]) == "d_a"
        assert dm.select_representative([
            {"id": "d_a", "hidden": 0, "partial": 0, "raw_text": "abcd", "fetched_at": 20.0},
            {"id": "d_b", "hidden": 0, "partial": 0, "raw_text": "abcd", "fetched_at": 5.0},
        ]) == "d_b"

        # Split by person -> state cleared, exclusion written, moderation logged, no federation outbox tasks.
        split = dm.split_merge(conn, merge_id=merge["id"], reason="person", actor_account_id=2, now=60.0)
        assert split["split_reason"] == "person"
        assert conn.execute("SELECT COUNT(*) FROM document_merge_state WHERE kb_id=10").fetchone()[0] == 0
        assert dm.has_active_exclusion(conn, kb_id=10, member_ids=["d_hidden_long", "d_partial_long", "d_b", "d_a", "d_winner"])
        assert conn.execute("SELECT COUNT(*) FROM federation_outbox").fetchone()[0] == outbox_before
        assert any(m["action"] == "document_merge_split" and m["reason"] == "person" for m in kb_collab.list_moderation_log(conn, 10))
    finally:
        conn.close()


def test_proposal_stale_and_concurrent_pk_rejection(tmp_path):
    conn = _setup_db(tmp_path)
    try:
        _insert_doc(conn, "d1", kb_id=0, raw_text="same text")
        _insert_doc(conn, "d2", kb_id=0, raw_text="same text")
        _insert_doc(conn, "d3", kb_id=0, raw_text="same text")

        # 1. proposal_stale when member content_hash changes after proposal creation.
        stale_pid = _make_proposal(conn, kb_id=0, kind="duplicate", member_ids=["d1", "d2"])
        conn.execute("UPDATE documents SET content_hash='changed_hash' WHERE id='d2'")
        conn.commit()
        with pytest.raises(dm.ProposalStaleError) as exc_info:
            dm.apply_merge(conn, proposal_id=stale_pid, actor_account_id=1)
        assert exc_info.value.status_code == 409
        assert exc_info.value.code == "proposal_stale"
        stale_prop = dm.get_proposal(conn, stale_pid)
        assert stale_prop is not None and stale_prop["status"] == "open"
        assert dm.list_merges(conn, kb_id=0) == []

        # 2. Apply valid merge on [d1, d2], then reject overlapping [d2, d3] via document_merge_state PK.
        conn.execute("UPDATE documents SET content_hash=? WHERE id='d2'", (normalize.content_hash("Title", "same text"),))
        conn.commit()
        pid_12 = _make_proposal(conn, kb_id=0, kind="duplicate", member_ids=["d1", "d2"])
        merge_12 = dm.apply_merge(conn, proposal_id=pid_12, actor_account_id=1)

        pid_23 = _make_proposal(conn, kb_id=0, kind="duplicate", member_ids=["d2", "d3"])
        with pytest.raises(dm.MergeConflictError) as conflict_exc:
            dm.apply_merge(conn, proposal_id=pid_23, actor_account_id=1)
        assert conflict_exc.value.status_code == 409

        # Direct PK enforcement even if a synthetic lock row exists in document_merge_state.
        _insert_doc(conn, "d4", kb_id=0, raw_text="other")
        _insert_doc(conn, "d5", kb_id=0, raw_text="other")
        conn.execute("INSERT INTO document_merge_state (document_id, kb_id, merge_id, role) VALUES ('d4', 0, ?, 'copy')", (merge_12["id"],))
        conn.commit()
        pid_45 = _make_proposal(conn, kb_id=0, kind="duplicate", member_ids=["d4", "d5"])
        with pytest.raises(dm.MergeConflictError):
            dm.apply_merge(conn, proposal_id=pid_45, actor_account_id=1)
        assert len(dm.list_merges(conn, kb_id=0, open_only=True)) == 1

        # 3. Superset merge [d1, d2, d3] supersedes [d1, d2] without writing an exclusion.
        pid_123 = _make_proposal(conn, kb_id=0, kind="duplicate", member_ids=["d1", "d2", "d3"])
        merge_123 = dm.apply_merge(conn, proposal_id=pid_123, actor_account_id=1)
        assert merge_123["supersedes"] == merge_12["id"]
        old_merge_12 = dm.get_merge(conn, merge_12["id"])
        assert old_merge_12 is not None and old_merge_12["split_reason"] == "superseded"
        assert dm.list_exclusions(conn, kb_id=0) == []
    finally:
        conn.close()


def test_compilation_merge_audit_and_quota_exemptions(tmp_path):
    conn = _setup_db(tmp_path)
    try:
        _add_account(conn, 2, "member2")
        _add_kb(conn, 20, is_personal=True, account_id=2)

        # Make parts whose combined length equals 20000 (raw_char_budget) to test audit false-positive exemption.
        p1_text = "A" * 9950
        p2_text = "B" * 10000
        _insert_doc(conn, "p1", kb_id=20, title="Part One", raw_text=p1_text)
        _insert_doc(conn, "p2", kb_id=20, title="Part Two", raw_text=p2_text)
        _insert_doc(conn, "u1", kb_id=20, title="Standalone", raw_text="Standalone text")

        pid = _make_proposal(conn, kb_id=20, kind="compilation", member_ids=["p2", "p1"], order=["p1", "p2"], title="Complete Series")
        merge = dm.apply_merge(conn, proposal_id=pid, actor_account_id=2, now=100.0)
        compiled_id = merge["compiled_document_id"]
        assert compiled_id is not None

        comp_row = conn.execute("SELECT * FROM documents WHERE id=?", (compiled_id,)).fetchone()
        assert comp_row["source_type"] == "compilation"
        assert comp_row["url"] is None
        assert comp_row["extraction_status"] == "extracted"
        assert "--- Part 1: Part One ---" in comp_row["raw_text"]
        assert "--- Part 2: Part Two ---" in comp_row["raw_text"]
        assert comp_row["raw_text"].index("Part One") < comp_row["raw_text"].index("Part Two")
        expected_hash = dm.compute_compiled_content_hash([
            ("p1", normalize.content_hash("Part One", p1_text), 0),
            ("p2", normalize.content_hash("Part Two", p2_text), 1),
        ])
        assert comp_row["content_hash"] == expected_hash

        # Force compiled raw_text length to exact 20000 budget and verify scan/backfill ignore compilation rows.
        conn.execute("UPDATE documents SET raw_text=? WHERE id=?", ("C" * 20000, compiled_id))
        conn.commit()
        scan = dbm.scan_truncation_status(conn, kb_id=20)
        assert scan["unmarked_truncated_count"] == 0
        assert scan["unmarked_items"] == []
        bf = dbm.backfill_truncation_metadata(conn, kb_id=20, force=True)
        assert bf["updated_count"] == 3  # u1, p1, p2 only; compiled doc untouched

        # Quota counts logical units: 1 compiled + 1 unmerged = 2 (parts excluded).
        assert server_tier.account_document_count(conn, 2) == 2
        ctx_ok = ProviderContext(
            account_id=2,
            is_admin=False,
            source="tier",
            provider="gemini",
            model="gemini-2.5-flash",
            embed_model="embed-test",
            effort="low",
            credential_key="tier",
            tier=ServerTier(max_documents=3, storage_mb=100),
        )
        server_tier.check_document_quota(conn, ctx_ok)
        ctx_full = ProviderContext(
            account_id=2,
            is_admin=False,
            source="tier",
            provider="gemini",
            model="gemini-2.5-flash",
            embed_model="embed-test",
            effort="low",
            credential_key="tier",
            tier=ServerTier(max_documents=2, storage_mb=100),
        )
        with pytest.raises(ProviderBudgetExceeded, match="document"):
            server_tier.check_document_quota(conn, ctx_full)

        # Split compilation: compiled doc becomes retired (excluded from quota), parts return to 2 unmerged + u1 = 3.
        dm.split_merge(conn, merge_id=merge["id"], reason="person", actor_account_id=2, now=200.0)
        state = dm.get_document_merge_state(conn, compiled_id)
        assert state is not None and state["role"] == "retired"
        assert server_tier.account_document_count(conn, 2) == 3

        # M3 equivalence check after retirement too.
        cached_retired = [dict(r) for r in conn.execute("SELECT * FROM document_merge_state WHERE kb_id=20 ORDER BY document_id").fetchall()]
        dm.rebuild_document_merge_state(conn, kb_id=20)
        assert [dict(r) for r in conn.execute("SELECT * FROM document_merge_state WHERE kb_id=20 ORDER BY document_id").fetchall()] == cached_retired
    finally:
        conn.close()


def test_exclusions_and_followup_subset_candidate_rules(tmp_path):
    conn = _setup_db(tmp_path)
    try:
        for did in ("d1", "d2", "d3"):
            _insert_doc(conn, did, kb_id=0, raw_text=f"text {did}")

        # 1. Reject on >=3 members creates at most one follow-up candidate with parent_proposal_id.
        cand_id = dm.create_candidate(conn, kb_id=0, member_ids=["d1", "d2", "d3"], signals=["minhash"])
        assert cand_id is not None
        assert dm.create_candidate(conn, kb_id=0, member_ids=["d3", "d1", "d2"], signals=["dup"]) is None
        dm.set_candidate_status(conn, cand_id, "judged")

        pid = _make_proposal(conn, kb_id=0, kind="duplicate", member_ids=["d1", "d2", "d3"], candidate_id=cand_id, directional_relation="none")
        res_unsure = dm.record_verdict(conn, proposal_id=pid, account_id=1, verdict="unsure", note="need check")
        assert res_unsure["status"] == "open"

        res_reject = dm.record_verdict(conn, proposal_id=pid, account_id=1, verdict="reject", note="d3 is different")
        assert res_reject["status"] == "rejected"
        followup_id = res_reject["followup_candidate_id"]
        assert followup_id is not None
        followup = dm.get_candidate(conn, followup_id)
        assert followup is not None
        assert followup["parent_proposal_id"] == pid
        assert followup["signals"]["verdict_note"] == "d3 is different"

        # Active exclusion blocks re-applying the exact rejected set until a content hash changes.
        assert dm.has_active_exclusion(conn, kb_id=0, member_ids=["d1", "d2", "d3"])
        blocked_pid = _make_proposal(conn, kb_id=0, kind="duplicate", member_ids=["d1", "d2", "d3"])
        with pytest.raises(dm.MergeInvariantError) as inv_exc:
            dm.apply_merge(conn, proposal_id=blocked_pid, actor_account_id=1)
        assert inv_exc.value.code == "merge_excluded"

        # Strict subset [d1, d2] from follow-up candidate is NOT excluded; rejecting it must NOT spawn a 2nd follow-up.
        assert not dm.has_active_exclusion(conn, kb_id=0, member_ids=["d1", "d2"])
        dm.set_candidate_status(conn, followup_id, "judged")
        followup_pid = _make_proposal(conn, kb_id=0, kind="duplicate", member_ids=["d1", "d2", "d3"], candidate_id=followup_id)
        res_reject_2 = dm.record_verdict(conn, proposal_id=followup_pid, account_id=1, verdict="reject")
        assert res_reject_2["followup_candidate_id"] is None

        # Content hash change lifts the exclusion.
        conn.execute("UPDATE documents SET content_hash='new_d3_hash' WHERE id='d3'")
        conn.commit()
        assert not dm.has_active_exclusion(conn, kb_id=0, member_ids=["d1", "d2", "d3"])

        # Split proposal applied via verdict closes merge with split_reason='proposal' and writes exclusion.
        _insert_doc(conn, "s1", kb_id=0, raw_text="split me 1")
        _insert_doc(conn, "s2", kb_id=0, raw_text="split me 2")
        p_merge = _make_proposal(conn, kb_id=0, kind="duplicate", member_ids=["s1", "s2"])
        applied = dm.record_verdict(conn, proposal_id=p_merge, account_id=1, verdict="apply")["merge"]
        p_split = dm.create_proposal(conn, kb_id=0, kind="split", member_ids=["s1", "s2"], member_content_hashes={}, merge_id=applied["id"])
        split_res = dm.record_verdict(conn, proposal_id=p_split, account_id=1, verdict="apply")
        assert split_res["merge"]["split_reason"] == "proposal"
        assert dm.has_active_exclusion(conn, kb_id=0, member_ids=["s1", "s2"])

        # Direct split_merge with member_purged or superseded writes no exclusion.
        _insert_doc(conn, "x1", kb_id=0, raw_text="no excl 1")
        _insert_doc(conn, "x2", kb_id=0, raw_text="no excl 2")
        p_x12 = _make_proposal(conn, kb_id=0, kind="duplicate", member_ids=["x1", "x2"])
        m_x12 = dm.apply_merge(conn, proposal_id=p_x12, actor_account_id=1)
        dm.split_merge(conn, merge_id=m_x12["id"], reason="superseded", actor_account_id=1)
        assert not dm.has_active_exclusion(conn, kb_id=0, member_ids=["x1", "x2"])

        p_x12_b = _make_proposal(conn, kb_id=0, kind="duplicate", member_ids=["x1", "x2"])
        m_x12_b = dm.apply_merge(conn, proposal_id=p_x12_b, actor_account_id=1)
        dm.split_merge(conn, merge_id=m_x12_b["id"], reason="member_purged", actor_account_id=1)
        assert not dm.has_active_exclusion(conn, kb_id=0, member_ids=["x1", "x2"])
    finally:
        conn.close()


def test_hidden_transitions_for_duplicate_and_compilation(tmp_path):
    conn = _setup_db(tmp_path)
    try:
        _insert_doc(conn, "d_long", kb_id=0, raw_text="L" * 100, fetched_at=10.0)
        _insert_doc(conn, "d_short", kb_id=0, raw_text="S" * 20, fetched_at=20.0)
        dup_pid = _make_proposal(conn, kb_id=0, kind="duplicate", member_ids=["d_long", "d_short"])
        dup_merge = dm.apply_merge(conn, proposal_id=dup_pid, actor_account_id=1)
        assert dup_merge["representative_document_id"] == "d_long"

        # Hiding representative opens superseded successor with visible copy as representative.
        dbm.set_document_hidden(conn, "d_long", True, kb_id=0)
        active_dup = dm.open_merge_for_document(conn, "d_short")
        assert active_dup is not None
        assert active_dup["id"] != dup_merge["id"]
        assert active_dup["supersedes"] == dup_merge["id"]
        assert active_dup["representative_document_id"] == "d_short"
        old_dup = dm.get_merge(conn, dup_merge["id"])
        assert old_dup is not None and old_dup["split_reason"] == "superseded"
        assert dm.list_exclusions(conn, kb_id=0) == []

        # Compilation merge: hiding any part hides compiled doc until all parts are visible again.
        _insert_doc(conn, "c1", kb_id=0, title="P1", raw_text="Part 1")
        _insert_doc(conn, "c2", kb_id=0, title="P2", raw_text="Part 2")
        comp_pid = _make_proposal(conn, kb_id=0, kind="compilation", member_ids=["c1", "c2"], order=["c1", "c2"], title="Book")
        comp_merge = dm.apply_merge(conn, proposal_id=comp_pid, actor_account_id=1)
        comp_id = comp_merge["compiled_document_id"]

        dbm.set_document_hidden(conn, "c1", True, kb_id=0)
        assert conn.execute("SELECT hidden FROM documents WHERE id=?", (comp_id,)).fetchone()[0] == 1
        dbm.set_document_hidden(conn, "c2", True, kb_id=0)
        assert conn.execute("SELECT hidden FROM documents WHERE id=?", (comp_id,)).fetchone()[0] == 1
        dbm.set_document_hidden(conn, "c1", False, kb_id=0)
        assert conn.execute("SELECT hidden FROM documents WHERE id=?", (comp_id,)).fetchone()[0] == 1
        dbm.set_document_hidden(conn, "c2", False, kb_id=0)
        assert conn.execute("SELECT hidden FROM documents WHERE id=?", (comp_id,)).fetchone()[0] == 0
    finally:
        conn.close()


def test_purge_handling_and_contribution_revision_transition(tmp_path):
    conn = _setup_db(tmp_path)
    try:
        data_dir = tmp_path / "vault"
        data_dir.mkdir()
        _add_account(conn, 2, "contrib_user")
        _add_kb(conn, 1, is_personal=True, account_id=2)
        _add_kb(conn, 2, is_personal=False, account_id=2)

        # 1. Purge handling on 3-member duplicate merge -> successor on 1 purge, then member_purged on <2 left.
        _insert_doc(conn, "m1", kb_id=1, raw_text="x" * 100)
        _insert_doc(conn, "m2", kb_id=1, raw_text="x" * 80)
        _insert_doc(conn, "m3", kb_id=1, raw_text="x" * 60)
        p_dup = _make_proposal(conn, kb_id=1, kind="duplicate", member_ids=["m1", "m2", "m3"])
        merge1 = dm.apply_merge(conn, proposal_id=p_dup, actor_account_id=2)
        assert merge1["representative_document_id"] == "m1"

        # Purging representative m1 opens successor selecting m2; no exclusion written.
        dbm.purge_document_cascade(conn, data_dir, ["m1"], reason="manual_purge", kb_id=1, heal=False, vacuum=False)
        merge2 = dm.open_merge_for_document(conn, "m2")
        assert merge2 is not None and merge2["supersedes"] == merge1["id"]
        assert merge2["representative_document_id"] == "m2"
        assert dm.list_exclusions(conn, kb_id=1) == []

        # Purging m2 leaves only m3 -> closes with member_purged, no exclusion; M6: purged docs stay gone.
        dbm.purge_document_cascade(conn, data_dir, ["m2"], reason="manual_purge", kb_id=1, heal=False, vacuum=False)
        assert dm.open_merge_for_document(conn, "m3") is None
        closed_merge2 = dm.get_merge(conn, merge2["id"])
        assert closed_merge2 is not None and closed_merge2["split_reason"] == "member_purged"
        assert dm.list_exclusions(conn, kb_id=1) == []
        assert conn.execute("SELECT id FROM documents WHERE id IN ('m1', 'm2')").fetchall() == []

        # contribution_revised reason is ignored by handle_member_purge directly.
        assert dm.handle_member_purge(conn, ["m3"], reason="contribution_revised", kb_id=1) == []

        # Duplicate merge transition via handle_contribution_revision preserves members and opens superseded successor.
        _insert_doc(conn, "dup_old", kb_id=1, raw_text="dup body v1")
        _insert_doc(conn, "dup_other", kb_id=1, raw_text="dup body v1")
        _insert_doc(conn, "dup_new", kb_id=1, raw_text="dup body v2 longer")
        p_dup_rev = _make_proposal(conn, kb_id=1, kind="duplicate", member_ids=["dup_old", "dup_other"])
        m_dup_rev = dm.apply_merge(conn, proposal_id=p_dup_rev, actor_account_id=2)
        rev_merges = dm.handle_contribution_revision(conn, "dup_old", "dup_new", kb_id=1)
        assert len(rev_merges) == 1
        assert rev_merges[0]["supersedes"] == m_dup_rev["id"]
        assert rev_merges[0]["representative_document_id"] == "dup_new"
        closed_dup_rev = dm.get_merge(conn, m_dup_rev["id"])
        assert closed_dup_rev is not None and closed_dup_rev["split_reason"] == "superseded"
        assert dm.list_exclusions(conn, kb_id=1) == []

        # 2. Purge handling on compilation merge -> closes with member_purged and retires compiled doc.
        _insert_doc(conn, "cp1", kb_id=1, title="One", raw_text="one")
        _insert_doc(conn, "cp2", kb_id=1, title="Two", raw_text="two")
        p_comp = _make_proposal(conn, kb_id=1, kind="compilation", member_ids=["cp1", "cp2"], order=["cp1", "cp2"], title="Volume")
        comp = dm.apply_merge(conn, proposal_id=p_comp, actor_account_id=2)
        dbm.purge_document_cascade(conn, data_dir, ["cp1"], reason="manual_purge", kb_id=1, heal=False, vacuum=False)
        closed_comp = dm.get_merge(conn, comp["id"])
        comp_state = dm.get_document_merge_state(conn, comp["compiled_document_id"])
        assert closed_comp is not None and closed_comp["split_reason"] == "member_purged"
        assert comp_state is not None and comp_state["role"] == "retired"

        # 3. Contribution revision via contributions._run_revision transitions open compilation merge cleanly.
        _insert_doc(conn, "root1", kb_id=1, title="Root Part 1", raw_text="root part 1 v1")
        _insert_doc(conn, "other_part", kb_id=2, title="Part 2", raw_text="part 2 body")
        ext_payload = json.dumps({"summary": "summary", "entities": [{"name": "Root", "type": "Concept", "worldview": "real", "aliases": [], "observations": ["A root part."]}], "relations": []})
        conn.execute("INSERT INTO extractions (kb_id, document_id, provider, model, prompt_version, raw_response, created_at) VALUES (1, 'root1', 'mock', 'mock', 'v1', ?, 1.0)", (ext_payload,))
        conn.commit()

        contrib = contributions.contribute_direct(conn, kb_id=2, source_kb_id=1, source_document_id="root1", contributor_account_id=2, approved=True)
        conn.commit()
        kb_settings = SimpleNamespace(data_dir=data_dir)
        contributions.run_pending_merge_jobs(conn, provider_for_kb=lambda _: MockProvider(), settings_for_kb=lambda _: kb_settings)
        contrib_after = kb_collab.get_contribution(conn, contrib["public_id"])
        assert contrib_after is not None
        old_copy = str(contrib_after["document_id"])

        comp_shared_pid = _make_proposal(conn, kb_id=2, kind="compilation", member_ids=[old_copy, "other_part"], order=[old_copy, "other_part"], title="Shared Vol")
        comp_shared = dm.apply_merge(conn, proposal_id=comp_shared_pid, actor_account_id=2)

        # Revise root1 -> start_revisions -> _run_revision transitions merge to superseded successor with new_copy.
        conn.execute("UPDATE documents SET raw_text='root part 1 v2', content_hash=? WHERE id='root1'", (normalize.content_hash("Root Part 1", "root part 1 v2"),))
        conn.execute("INSERT INTO extractions (kb_id, document_id, provider, model, prompt_version, raw_response, created_at) VALUES (1, 'root1', 'mock', 'mock', 'v1', ?, 2.0)", (ext_payload,))
        conn.commit()
        contributions.start_revisions(conn, data_dir, root_kb_id=1, root_document_id="root1")
        contributions.run_pending_merge_jobs(conn, provider_for_kb=lambda _: MockProvider(), settings_for_kb=lambda _: kb_settings)

        revised_contrib = kb_collab.get_contribution(conn, contrib["public_id"])
        assert revised_contrib is not None
        new_copy = str(revised_contrib["document_id"])
        assert new_copy != old_copy
        old_merge_after = dm.get_merge(conn, comp_shared["id"])
        assert old_merge_after is not None and old_merge_after["split_reason"] == "superseded"
        new_merge = dm.open_merge_for_document(conn, new_copy)
        assert new_merge is not None
        assert new_merge["supersedes"] == comp_shared["id"]
        assert [m["document_id"] for m in new_merge["members"]] == [new_copy, "other_part"]
        new_compiled_row = conn.execute("SELECT raw_text FROM documents WHERE id=?", (new_merge["compiled_document_id"],)).fetchone()
        assert "root part 1 v2" in new_compiled_row["raw_text"]
        old_comp_state = dm.get_document_merge_state(conn, comp_shared["compiled_document_id"])
        assert old_comp_state is not None and old_comp_state["role"] == "retired"
        assert dm.list_exclusions(conn, kb_id=2) == []
    finally:
        conn.close()


def test_lsh_bands_and_circuit_breaker(tmp_path):
    conn = _setup_db(tmp_path)
    try:
        sig1 = normalize.minhash_signature("alpha beta gamma delta epsilon zeta eta theta iota kappa")
        sig2 = normalize.minhash_signature("alpha beta gamma delta epsilon zeta eta theta iota kappa lambda")
        assert sig1 is not None and sig2 is not None
        assert dm.upsert_minhash_bands(conn, kb_id=0, document_id="doc_a", signature=sig1) == dm.DEFAULT_LSH_BANDS
        assert dm.upsert_minhash_bands(conn, kb_id=0, document_id="doc_b", signature=sig2) == dm.DEFAULT_LSH_BANDS
        matches = dm.find_lsh_candidates(conn, kb_id=0, signature=sig1, exclude_document_id="doc_a")
        assert "doc_b" in matches
        assert dm.delete_minhash_bands(conn, document_id="doc_b", kb_id=0) == dm.DEFAULT_LSH_BANDS
        assert dm.find_lsh_candidates(conn, kb_id=0, signature=sig1, exclude_document_id="doc_a") == []

        # Circuit breaker trips after 3 consecutive errors and resets on success.
        for idx in range(1, 4):
            rid = dm.start_run(conn, trigger="schedule", kb_scope="all", now=100.0 + idx)
            out = dm.record_run_outcome(conn, rid, error=True, now=100.0 + idx)
        assert out["status"] == "cooldown"
        assert out["consecutive_errors"] == 3
        is_open, until = dm.is_circuit_breaker_open(conn, kb_scope="all", now=150.0)
        assert is_open is True and until == 703.0
        assert dm.is_circuit_breaker_open(conn, kb_scope="all", now=704.0) == (False, None)

        rid_ok = dm.start_run(conn, trigger="admin", kb_scope="all", now=800.0)
        ok_out = dm.record_run_outcome(conn, rid_ok, error=False, now=801.0)
        assert ok_out["status"] == "done" and ok_out["consecutive_errors"] == 0
    finally:
        conn.close()
