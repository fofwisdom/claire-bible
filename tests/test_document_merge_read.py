"""Unit and E2E tests for Wave 2 DM2/DM6 read effects, SQL-folded pagination, logical counters, and API/MCP merge metadata."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from claire.accounts.user_home import build_user_home_profile, build_user_home_timeline
from claire.api import mcp_tools, security
from claire.api.accounts_routes import prepare_auth_db, prepare_client_db
from claire.api.v1 import build_v1_routes
from claire.api.v1.errors import v1_exception_handlers
from claire.core import ids
from claire.core.config import Settings
from claire.ingest import normalize
from claire.ontology.base import Document, Entity, Relation
from claire.store import accounts as accounts_store
from claire.store import client_db, db as dbm, document_merge as dm, federation as federation_store, permalinks
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.public_index import SqlitePublicIndexStore
from claire.store.queries import (
    active_relations,
    document_detail,
    documents_count,
    documents_list,
    documents_page,
    documents_with_hidden_source,
    entity_support_count,
    graph_json,
    hide_document_source,
    logical_corroborated_entities,
    logical_source_type_counts,
    node_detail,
    proposition_evidence_counts,
    theme_summary,
)
from tests.auth_helpers import issue_oauth_token, issue_session_token


def _init_conn(db_file: Path) -> sqlite3.Connection:
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    return conn


def _add_doc(
    conn: sqlite3.Connection,
    doc_id: str,
    *,
    kb_id: int = 0,
    title: str,
    raw_text: str,
    url: str | None = None,
    fetched_at: float = 100.0,
    source_type: str = "web",
    hidden: bool = False,
    summary: str | None = None,
) -> Document:
    ch = normalize.content_hash(title, raw_text)
    doc = Document(
        id=doc_id,
        url=url or f"https://example.test/{doc_id}",
        canonical_url=url or f"https://example.test/{doc_id}",
        title=title,
        fetched_at=fetched_at,
        raw_text=raw_text,
        source_type=source_type,
        content_hash=ch,
    )
    dbm.insert_document(conn, doc, kb_id=kb_id)
    if hidden:
        conn.execute("UPDATE documents SET hidden=1 WHERE id=? AND kb_id=?", (doc_id, kb_id))
    if summary is not None:
        dbm.log_extraction(conn, document_id=doc_id, provider="mock", model="mock", prompt_version="v1", raw_response=json.dumps({"summary": summary}), kb_id=kb_id)
    permalinks.ensure_document(conn, doc_id, kb_id)
    conn.commit()
    return doc


def _apply_merge(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    kind: str,
    member_ids: list[str],
    order: list[str] | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    ph = ",".join("?" for _ in member_ids)
    rows = conn.execute(f"SELECT id, content_hash FROM documents WHERE id IN ({ph})", tuple(member_ids)).fetchall()
    hashes = {str(r["id"]): str(r["content_hash"] or "") for r in rows}
    pid = dm.create_proposal(
        conn,
        kb_id=kb_id,
        kind=kind,
        member_ids=member_ids,
        member_content_hashes=hashes,
        order=order,
        title=title,
        judgement={"relation": kind, "confidence": 0.95, "rationale": "Match"},
        provider="mock",
        model="mock",
        prompt_version="dm-v1",
    )
    merge = dm.apply_merge(conn, proposal_id=pid, actor_account_id=1)
    conn.commit()
    return merge


def _all_pages(conn: sqlite3.Connection, limit: int, **kwargs: Any) -> tuple[list[str], list[dict[str, Any]]]:
    ids_out: list[str] = []
    pages: list[dict[str, Any]] = []
    before: str | None = None
    for _ in range(30):
        page = documents_page(conn, limit, before=before, **kwargs)
        pages.append(page)
        ids_out.extend(str(d["id"]) for d in page["documents"])
        before = page["next_before"]
        if before is None:
            return ids_out, pages
    raise AssertionError("pagination did not terminate")


def test_sql_folded_pagination_and_search_cursor_stability_io(tmp_path: Path) -> None:
    """Verify SQL-folded keyset cursor pagination, exact totals, member search folding, and post-split restoration."""
    conn = _init_conn(tmp_path / "claire.db")
    try:
        _add_doc(conn, "d_unm1", title="Unmerged Top", raw_text="alpha", fetched_at=500.0)
        _add_doc(conn, "d_rep", title="Duplicate Representative", raw_text="longest representative text body", fetched_at=300.0, summary="rep summary")
        _add_doc(conn, "d_copy", title="Duplicate Copy", raw_text="short copy", url="https://mirror.example.test/copy-url-hit", fetched_at=50.0, summary="target-hit-in-copy")
        _add_doc(conn, "d_copy_hid", title="Hidden Copy Secret", raw_text="hidden copy text", fetched_at=40.0, hidden=True, summary="secret-hidden-term")
        _add_doc(conn, "d_part1", title="Series Part One", raw_text="part one body", fetched_at=10.0, summary="target-hit-in-part")
        _add_doc(conn, "d_part2", title="Series Part Two", raw_text="part two body", fetched_at=20.0)
        _add_doc(conn, "d_unm2", title="Unmerged target-hit-in-title", raw_text="beta", fetched_at=250.0)
        _add_doc(conn, "d_unm3", title="Unmerged Bottom", raw_text="gamma", fetched_at=100.0, summary="target-hit-in-bottom")

        dup_merge = _apply_merge(conn, kb_id=0, kind="duplicate", member_ids=["d_rep", "d_copy", "d_copy_hid"])
        assert dup_merge["representative_document_id"] == "d_rep"
        comp_merge = _apply_merge(conn, kb_id=0, kind="compilation", member_ids=["d_part1", "d_part2"], order=["d_part1", "d_part2"], title="Compiled Volume")
        comp_id = str(comp_merge["compiled_document_id"])
        conn.execute("UPDATE documents SET fetched_at = 400.0 WHERE id = ?", (comp_id,))
        conn.commit()

        # Unfiltered listing hides d_copy, d_copy_hid, d_part1, d_part2 and shows 5 logical units.
        all_ids, all_pages = _all_pages(conn, 2, include_hidden=False, kb_id=0)
        assert all_ids == ["d_unm1", comp_id, "d_rep", "d_unm2", "d_unm3"]
        assert {p["total"] for p in all_pages} == {5}
        assert theme_summary(conn, include_hidden=False, kb_id=0)["documents"] == 5

        # Search matching copy/part with different fetched_at preserves cursor order and exact total across 1-item pages.
        hit_ids, hit_pages = _all_pages(conn, 1, include_hidden=False, kb_id=0, text="target-hit")
        assert hit_ids == [comp_id, "d_rep", "d_unm2", "d_unm3"]
        assert [len(p["documents"]) for p in hit_pages] == [1, 1, 1, 1]
        assert {p["total"] for p in hit_pages} == {4}
        assert hit_pages[0]["next_before"] == f"400.0:{comp_id}"
        assert hit_pages[1]["next_before"] == "300.0:d_rep"
        assert hit_pages[2]["next_before"] == "250.0:d_unm2"
        assert hit_pages[3]["next_before"] is None

        # Query filter folds URL/title across open merge members.
        q_docs = documents_list(conn, limit=50, include_hidden=False, query="copy-url-hit", kb_id=0)
        assert [d["id"] for d in q_docs] == ["d_rep"]
        assert q_docs[0]["member_count"] == 3
        assert q_docs[0]["merge"]["role"] == "representative"
        assert documents_count(conn, include_hidden=False, query="copy-url-hit", kb_id=0) == 1

        # Hidden copy must not surface representative when include_hidden=False, but does when include_hidden=True.
        assert documents_list(conn, limit=50, include_hidden=False, kb_id=0, text="secret-hidden-term") == []
        assert [d["id"] for d in documents_list(conn, limit=50, include_hidden=True, kb_id=0, text="secret-hidden-term")] == ["d_rep"]

        # Splitting compilation retires compiled document from listings and restores parts.
        dm.split_merge(conn, merge_id=int(comp_merge["id"]), reason="person", actor_account_id=1)
        conn.commit()
        after_split_ids, _ = _all_pages(conn, 10, include_hidden=False, kb_id=0)
        assert comp_id not in after_split_ids
        assert "d_part1" in after_split_ids and "d_part2" in after_split_ids
        assert theme_summary(conn, include_hidden=False, kb_id=0)["documents"] == 6
    finally:
        conn.close()


def test_public_directory_counters_and_account_home_logical_counts_io(tmp_path: Path) -> None:
    """Verify public_directory_counters and user_home fold copies, parts, and retired compiled docs."""
    db_file = tmp_path / "claire.db"
    conn = _init_conn(db_file)
    client_conn = client_db.connect_client_db(client_db.client_db_path(db_file))
    client_db.init_client_db(client_conn)
    try:
        now = 1_700_000_000.0
        salt = dbm.read_id_salt(conn)
        acct_store = accounts_store.AccountStore(conn)
        acct_store.complete_setup(1, username="adminuser", display_name="Admin")
        alice = acct_store.create_member(username="alice", display_name="Alice")
        conn.execute("UPDATE accounts SET profile_public=1, activated_at=? WHERE id=?", (now, alice.id))
        kb_num = ids.timestamp_id("knowledge_bases", salt=salt, unix_ms=int(now * 1000) + 5)
        conn.execute(
            "INSERT INTO knowledge_bases (id, seq, number, label, account_id, is_personal, is_public, created_at, updated_at) VALUES (20, 20, ?, '', ?, 1, 1, ?, ?)",
            (kb_num, alice.id, now, now),
        )
        conn.commit()

        _add_doc(conn, "a_unm", kb_id=20, title="Unmerged", raw_text="u", fetched_at=10.0)
        _add_doc(conn, "a_rep", kb_id=20, title="Rep", raw_text="longer duplicate body", fetched_at=20.0)
        _add_doc(conn, "a_copy", kb_id=20, title="Copy", raw_text="copy", fetched_at=30.0)
        _add_doc(conn, "a_p1", kb_id=20, title="Part 1", raw_text="part 1 body", fetched_at=40.0)
        _add_doc(conn, "a_p2", kb_id=20, title="Part 2", raw_text="part 2 body", fetched_at=50.0)
        _add_doc(conn, "a_ret1", kb_id=20, title="Ret 1", raw_text="ret 1 body", fetched_at=60.0)
        _add_doc(conn, "a_ret2", kb_id=20, title="Ret 2", raw_text="ret 2 body", fetched_at=70.0)

        _apply_merge(conn, kb_id=20, kind="duplicate", member_ids=["a_rep", "a_copy"])
        comp = _apply_merge(conn, kb_id=20, kind="compilation", member_ids=["a_p1", "a_p2"], order=["a_p1", "a_p2"], title="Compiled Pub")
        comp_id = str(comp["compiled_document_id"])
        ret = _apply_merge(conn, kb_id=20, kind="compilation", member_ids=["a_ret1", "a_ret2"], order=["a_ret1", "a_ret2"], title="Retired Pub")
        ret_id = str(ret["compiled_document_id"])
        dm.split_merge(conn, merge_id=int(ret["id"]), reason="person", actor_account_id=alice.id)
        conn.commit()

        # Logical docs in KB 20: a_unm, a_rep, comp_id, a_ret1, a_ret2 = 5 (excludes a_copy, a_p1, a_p2, ret_id).
        idx = SqlitePublicIndexStore(conn)
        themes_cnt, docs_cnt = idx.refresh_counters_for_account(alice.id)
        assert themes_cnt == 1
        assert docs_cnt == 5
        accounts = idx.list_public_accounts(limit=10, include_themes=True)
        alice_summary = next(a for a in accounts if a.username == "alice")
        assert alice_summary.public_documents == 5
        assert alice_summary.themes[0].documents == 5

        # Publish rep, copy, compiled, part, and retired compiled docs as AP articles.
        for did, pub_ts in (("a_rep", 100.0), ("a_copy", 101.0), (comp_id, 102.0), ("a_p1", 103.0), (ret_id, 104.0)):
            federation_store.publish_document(conn, account_id=alice.id, kb_id=20, document_id=did, published_by_account_id=alice.id, salt=b"test-salt-bytes", now=pub_ts)
        conn.commit()

        alice_acc = acct_store.get(alice.id)
        kb_info = KnowledgeBaseManager(Settings(CLAIRE_DB_PATH=str(db_file))).personal_kb_for(alice.id)
        profile = build_user_home_profile(conn, client_conn, account=alice_acc, personal_kb=kb_info, origin="https://claire.example", handle_host="claire.example")
        assert profile["kb_summary"]["documents"] == 5

        tl = build_user_home_timeline(conn, client_conn, account=alice_acc, origin="https://claire.example", limit=20, kind="article", reader_account_id=None)
        tl_doc_ids = [it["document_id"] for it in tl["items"]]
        assert set(tl_doc_ids) == {"a_rep", comp_id}
        assert tl["total"] == 2
        by_doc = {it["document_id"]: it for it in tl["items"]}
        assert by_doc["a_rep"]["member_count"] == 2
        assert by_doc["a_rep"]["merge"]["role"] == "representative"
        assert by_doc[comp_id]["member_count"] == 2
        assert by_doc[comp_id]["merge"]["role"] == "compiled"
    finally:
        client_conn.close()
        conn.close()


def test_collapsed_entity_sources_evidence_and_support_counts_io(tmp_path: Path) -> None:
    """Verify entity sources, proposition_evidence counts, and support counts collapse open merges and restore on split."""
    conn = _init_conn(tmp_path / "claire.db")
    try:
        _add_doc(conn, "d_rep", title="Rep", raw_text="long representative text", fetched_at=100.0)
        _add_doc(conn, "d_copy", title="Copy", raw_text="copy text", fetched_at=110.0)
        _add_doc(conn, "d_p1", title="Part 1", raw_text="part one text", fetched_at=120.0)
        _add_doc(conn, "d_p2", title="Part 2", raw_text="part two text", fetched_at=130.0)
        _add_doc(conn, "d_other", title="Other", raw_text="other text", fetched_at=140.0)

        dbm.upsert_entity(conn, Entity(id="e_dup", type="Concept", name="DupOnly", sources=["d_rep", "d_copy"]), kb_id=0)
        dbm.upsert_entity(conn, Entity(id="e_comp", type="Concept", name="CompOnly", sources=["d_p1", "d_p2"]), kb_id=0)
        dbm.upsert_entity(conn, Entity(id="e_multi", type="Concept", name="MultiUnit", sources=["d_rep", "d_copy", "d_other"]), kb_id=0)
        dbm.upsert_relation(conn, Relation(id="r1", type="relates", source_id="e_dup", target_id="e_multi", sources=["d_rep", "d_copy"]), kb_id=0)
        prop = dbm.upsert_proposition(conn, kb_id=0, subject_entity_id="e_dup", predicate="observation", object_entity_id=None, literal_text="DupOnly obs", origin="asserted", commit=False)
        dbm.add_proposition_evidence(conn, proposition_id=str(prop["id"]), kb_id=0, document_id="d_rep", quote="quote from rep", commit=False)
        dbm.add_proposition_evidence(conn, proposition_id=str(prop["id"]), kb_id=0, document_id="d_copy", quote="quote from copy", commit=False)
        conn.commit()

        dup_merge = _apply_merge(conn, kb_id=0, kind="duplicate", member_ids=["d_rep", "d_copy"])
        comp_merge = _apply_merge(conn, kb_id=0, kind="compilation", member_ids=["d_p1", "d_p2"], order=["d_p1", "d_p2"], title="Compiled")
        comp_id = str(comp_merge["compiled_document_id"])

        assert entity_support_count(conn, "e_dup", kb_id=0) == 1
        assert entity_support_count(conn, "e_comp", kb_id=0) == 1
        assert entity_support_count(conn, "e_multi", kb_id=0) == 2
        assert proposition_evidence_counts(conn, [str(prop["id"])], kb_id=0)[str(prop["id"])] == 1

        det_dup = node_detail(conn, "e_dup", kb_id=0)
        assert det_dup is not None
        assert [d["id"] for d in det_dup["documents"]] == ["d_rep"]
        assert len(det_dup["propositions"][0]["evidence"]) == 1

        det_comp = node_detail(conn, "e_comp", kb_id=0)
        assert det_comp is not None
        assert [d["id"] for d in det_comp["documents"]] == [comp_id]

        g = graph_json(conn, kb_id=0)
        g_sources = {n["id"]: n["sources"] for n in g["nodes"]}
        assert g_sources["e_dup"] == ["d_rep"]
        assert g_sources["e_comp"] == [comp_id]
        assert g_sources["e_multi"] == ["d_rep", "d_other"]
        rels = active_relations(conn, kb_id=0)
        assert rels[0]["sources"] == ["d_rep"]

        corroborated = logical_corroborated_entities(conn, kb_id=0)
        assert corroborated == [{"name": "MultiUnit", "type": "Concept", "source_count": 2}]
        assert logical_source_type_counts(conn, kb_id=0) == [{"source_type": "web", "count": 2}, {"source_type": "compilation", "count": 1}]

        # Splitting restores original uncollapsed counts without changing stored sources/evidence rows.
        dm.split_merge(conn, merge_id=int(dup_merge["id"]), reason="person", actor_account_id=1)
        conn.commit()
        assert entity_support_count(conn, "e_dup", kb_id=0) == 2
        assert proposition_evidence_counts(conn, [str(prop["id"])], kb_id=0)[str(prop["id"])] == 2
        det_after = node_detail(conn, "e_dup", kb_id=0)
        assert det_after is not None and [d["id"] for d in det_after["documents"]] == ["d_rep", "d_copy"]
    finally:
        conn.close()


def test_compiled_retired_views_and_personal_source_public_masking_io(tmp_path: Path) -> None:
    """Verify representative/copy/compiled/part/retired views and personal_source_public masking."""
    conn = _init_conn(tmp_path / "claire.db")
    try:
        now = 1_700_000_000.0
        acct_store = accounts_store.AccountStore(conn)
        alice = acct_store.create_member(username="alice", display_name="Alice")
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, account_id, is_personal, is_public, created_at, updated_at) VALUES (30, 30, '', ?, 1, 1, ?, ?)", (alice.id, now, now))
        conn.commit()

        _add_doc(conn, "d1", kb_id=30, title="Doc 1", raw_text="long text 11111", url="https://secret.example/1")
        _add_doc(conn, "d2", kb_id=30, title="Doc 2", raw_text="short 2", url="https://secret.example/2")
        _add_doc(conn, "p1", kb_id=30, title="Part 1", raw_text="part 1", url="https://secret.example/p1")
        _add_doc(conn, "p2", kb_id=30, title="Part 2", raw_text="part 2", url="https://secret.example/p2")
        _add_doc(conn, "p3", kb_id=30, title="Part 3", raw_text="part 3", url="https://secret.example/p3")

        _apply_merge(conn, kb_id=30, kind="duplicate", member_ids=["d1", "d2"])
        comp1 = _apply_merge(conn, kb_id=30, kind="compilation", member_ids=["p1", "p2"], order=["p1", "p2"], title="Volume 1")
        comp1_id = str(comp1["compiled_document_id"])

        rep_det = document_detail(conn, "d1", kb_id=30)
        copy_det = document_detail(conn, "d2", kb_id=30)
        comp_det = document_detail(conn, comp1_id, kb_id=30)
        part_det = document_detail(conn, "p1", kb_id=30)
        assert rep_det is not None and [c["id"] for c in rep_det["merge"]["copies"]] == ["d2"]
        assert copy_det is not None and copy_det["merge"]["banner"]["kind"] == "copy"
        assert copy_det["merge"]["banner"]["target"]["id"] == "d1"
        assert comp_det is not None and [p["id"] for p in comp_det["merge"]["parts"]] == ["p1", "p2"]
        assert part_det is not None and part_det["merge"]["banner"]["kind"] == "part"
        assert part_det["merge"]["banner"]["target"]["id"] == comp1_id

        # personal_source_public = 0 masks compiled document and all part link URLs via hide_document_source.
        conn.execute("UPDATE accounts SET personal_source_public = 0 WHERE id = ?", (alice.id,))
        conn.commit()
        hidden_set = documents_with_hidden_source(conn, account_id=alice.id, kb_id=30, document_ids=[comp1_id])
        assert comp1_id in hidden_set
        masked = hide_document_source(comp_det)
        assert masked["url"] is None
        assert all(p["url"] is None for p in masked["merge"]["parts"])

        # Superseded compilation retired view -> OBO replaced_by + successor compiled document + parts.
        comp2 = _apply_merge(conn, kb_id=30, kind="compilation", member_ids=["p1", "p2", "p3"], order=["p1", "p2", "p3"], title="Volume 2")
        comp2_id = str(comp2["compiled_document_id"])
        ret_sup = document_detail(conn, comp1_id, kb_id=30)
        assert ret_sup is not None
        assert ret_sup["merge"]["role"] == "retired"
        assert ret_sup["merge"]["split_reason"] == "superseded"
        assert ret_sup["merge"]["obo_relation"] == "replaced_by"
        assert ret_sup["merge"]["successor_compiled_document"]["id"] == comp2_id
        assert ret_sup["merge"]["banner"]["target"]["id"] == comp2_id
        assert [p["id"] for p in ret_sup["merge"]["parts"]] == ["p1", "p2"]

        # Split compilation retired view -> OBO consider + former parts, no successor.
        dm.split_merge(conn, merge_id=int(comp2["id"]), reason="person", actor_account_id=alice.id)
        conn.commit()
        ret_split = document_detail(conn, comp2_id, kb_id=30)
        assert ret_split is not None
        assert ret_split["merge"]["role"] == "retired"
        assert ret_split["merge"]["split_reason"] == "person"
        assert ret_split["merge"]["obo_relation"] == "consider"
        assert ret_split["merge"]["successor_compiled_document"] is None
        assert [p["id"] for p in ret_split["merge"]["parts"]] == ["p1", "p2", "p3"]
    finally:
        conn.close()


def test_v1_and_mcp_read_only_merge_metadata_e2e(tmp_path: Path) -> None:
    """E2E test for v1 document endpoints and MCP tools exposing folded counts and read-only merge metadata."""
    data_dir = tmp_path / "data"
    plugins_dir = tmp_path / "plugins"
    data_dir.mkdir()
    plugins_dir.mkdir()
    s = Settings(
        _env_file=None,
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN="http://127.0.0.1:8765",
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PLUGINS_DIR=str(plugins_dir),
        CLAIRE_CORS_ALLOWED_ORIGINS="",
        CLAIRE_PROVIDER="mock",
    )
    conn = _init_conn(s.db_file)
    conn.close()
    prepare_auth_db(s.data_dir)
    prepare_client_db(s.db_file)

    mgr = KnowledgeBaseManager(s)
    conn = dbm.connect_existing(s.db_file)
    try:
        acct_store = accounts_store.AccountStore(conn)
        acct_store.complete_setup(1, username="adminuser", display_name="Admin")
        alice = acct_store.create_member(username="alice", display_name="Alice")
        bob = acct_store.create_member(username="bob", display_name="Bob")
        acct_store.set_setting("mode", "network", updated_by=1)
        alice_kb = mgr.define_kb("Alice Personal", is_personal=True, is_public=True, account_id=alice.id)
        conn.execute("UPDATE accounts SET personal_source_public=0 WHERE id=?", (alice.id,))
        conn.commit()

        _add_doc(conn, "v1_rep", kb_id=alice_kb.id, title="V1 Rep", raw_text="long representative body", url="https://private.example/rep", fetched_at=200.0)
        _add_doc(conn, "v1_copy", kb_id=alice_kb.id, title="V1 Copy", raw_text="short", url="https://private.example/copy", fetched_at=50.0, summary="copy-only-needle")
        _add_doc(conn, "v1_p1", kb_id=alice_kb.id, title="V1 Part 1", raw_text="part one", url="https://private.example/p1", fetched_at=10.0)
        _add_doc(conn, "v1_p2", kb_id=alice_kb.id, title="V1 Part 2", raw_text="part two", url="https://private.example/p2", fetched_at=20.0)
        _apply_merge(conn, kb_id=alice_kb.id, kind="duplicate", member_ids=["v1_rep", "v1_copy"])
        comp = _apply_merge(conn, kb_id=alice_kb.id, kind="compilation", member_ids=["v1_p1", "v1_p2"], order=["v1_p1", "v1_p2"], title="V1 Compiled")
        comp_id = str(comp["compiled_document_id"])
        conn.execute("UPDATE documents SET fetched_at = 300.0 WHERE id = ?", (comp_id,))
        conn.commit()
    finally:
        conn.close()

    alice_ro = issue_oauth_token(s, account_id=alice.id, scope="readonly", client_id="alice-ro")
    alice_session = issue_session_token(s, account_id=alice.id, scope="owner")
    bob_ro = issue_oauth_token(s, account_id=bob.id, scope="readonly", client_id="bob-ro")
    alice_kb_num = ids.format_public_id(int(alice_kb.number or 0))

    stub_svc = SimpleNamespace(s=s, provider=SimpleNamespace(name="mock", embed_model="mock"), provider_context=None)
    v1_app = security.wrap_web_app(Starlette(routes=build_v1_routes(s, service=stub_svc, theme_manager=mgr), exception_handlers=v1_exception_handlers()), s, theme_manager=mgr)
    mcp_app = security.wrap_web_app(mcp_tools.build_mcp_app(s, theme_mgr=mgr), s, theme_manager=mgr)

    with TestClient(v1_app, base_url="http://127.0.0.1:8765") as v1_client:
        # V1 document list folds copies and parts and paginates with exact total.
        r_p1 = v1_client.get("/api/v1/kbs/personal/documents?limit=1", headers={"Authorization": f"Bearer {alice_ro}"})
        assert r_p1.status_code == 200
        p1 = r_p1.json()
        assert p1["total"] == 2
        assert p1["items"][0]["id"] == comp_id
        assert p1["items"][0]["member_count"] == 2
        assert p1["items"][0]["merge"]["role"] == "compiled"
        r_p2 = v1_client.get(f"/api/v1/kbs/personal/documents?limit=1&cursor={p1['next_cursor']}", headers={"Authorization": f"Bearer {alice_ro}"})
        assert r_p2.status_code == 200
        assert r_p2.json()["items"][0]["id"] == "v1_rep"
        assert r_p2.json()["next_cursor"] is None

        # Search matching copy returns representative with total == 1.
        r_q = v1_client.get("/api/v1/kbs/personal/documents?q=copy-only-needle", headers={"Authorization": f"Bearer {alice_ro}"})
        assert r_q.status_code == 200
        assert r_q.json()["total"] == 1
        assert [it["id"] for it in r_q.json()["items"]] == ["v1_rep"]

        # Owner sees part URLs; other reader sees masked part URLs (personal_source_public = 0).
        r_owner_comp = v1_client.get(f"/api/v1/kbs/personal/documents/{comp_id}", headers={"Authorization": f"Bearer {alice_ro}"})
        assert r_owner_comp.status_code == 200
        assert [p["url"] for p in r_owner_comp.json()["merge"]["parts"]] == ["https://private.example/p1", "https://private.example/p2"]

        r_bob_comp = v1_client.get(f"/api/v1/kbs/{alice_kb_num}/documents/{comp_id}", headers={"Authorization": f"Bearer {bob_ro}"})
        assert r_bob_comp.status_code == 200
        assert [p["url"] for p in r_bob_comp.json()["merge"]["parts"]] == [None, None]

        # Read-only merge field cannot be mutated via PATCH.
        r_patch = v1_client.patch(
            "/api/v1/kbs/personal/documents/v1_rep",
            json={"merge": {"id": 999}},
            headers={"Cookie": f"claire_session={alice_session}", "Origin": "http://127.0.0.1:8765"},
        )
        assert r_patch.status_code == 422

    with TestClient(mcp_app, base_url="http://127.0.0.1:8765") as mcp_client:
        tools = mcp_client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers={"Authorization": f"Bearer {alice_ro}"}).json()["result"]["tools"]
        assert not any("merge" in t["name"] for t in tools)

        ov = json.loads(mcp_client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "kb_overview", "arguments": {"kb": "personal"}}}, headers={"Authorization": f"Bearer {alice_ro}"}).json()["result"]["content"][0]["text"])
        assert ov["stats"]["documents"] == 2

        dl = json.loads(mcp_client.post("/mcp", json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "doc_list", "arguments": {"kb": "personal"}}}, headers={"Authorization": f"Bearer {alice_ro}"}).json()["result"]["content"][0]["text"])
        assert [d["id"] for d in dl["documents"]] == [comp_id, "v1_rep"]
        assert dl["documents"][0]["merge"]["role"] == "compiled"
        assert dl["documents"][0]["member_count"] == 2

        dg = json.loads(mcp_client.post("/mcp", json={"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "doc_get", "arguments": {"kb": "personal", "document_id": "v1_copy"}}}, headers={"Authorization": f"Bearer {alice_ro}"}).json()["result"]["content"][0]["text"])
        assert dg["merge"]["role"] == "copy"
        assert dg["merge"]["banner"]["target"]["id"] == "v1_rep"
