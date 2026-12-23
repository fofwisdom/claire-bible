"""Unit and app-level tests for the 20-tool clean-slate MCP surface in mcp_tools.py."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3

from starlette.testclient import TestClient

from claire.api.mcp_tools import (
    DEFAULT_DOCUMENTS_LIMIT,
    MAX_DOCUMENTS,
    MAX_NODE_DOCUMENTS,
    _iso_utc,
    _parse_since,
    build_mcp_app,
    doc_get_impl,
    doc_list_impl,
    entity_get_impl,
    entity_search_impl,
    get_mcp_tools_metadata,
    graph_context_impl,
    graph_neighbors_impl,
    graph_path_impl,
    kb_overview_impl,
)
from claire.core.config import Settings
from claire.ontology.base import Document, Entity, Relation
from claire.store import db as dbm
from claire.store.knowledge_base import KnowledgeBaseManager
from tests.kb_paths import kb_number


def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    dbm.init_db(conn)
    return conn


def _seed_graph(conn: sqlite3.Connection) -> None:
    dbm.insert_document(conn, Document(id="d1", url="https://example.com/x", title="X", raw_text="MCP", source_type="web", content_hash="h1"))
    dbm.upsert_entity(conn, Entity(id="e_mcp", type="Concept", name="MCP", aliases=["Model Context Protocol"], observations=["a", "b", "c", "d"], sources=["d1"]))
    dbm.upsert_entity(conn, Entity(id="e_cc", type="Product", name="Claude Code", sources=["d1"]))
    dbm.upsert_entity(conn, Entity(id="e_an", type="Org", name="Anthropic", sources=["d1"]))
    dbm.upsert_entity(conn, Entity(id="e_far", type="Product", name="Unrelated Thing", sources=["d1"]))
    dbm.upsert_relation(conn, Relation(id="r1", type="uses", source_id="e_cc", target_id="e_mcp"))
    dbm.upsert_relation(conn, Relation(id="r2", type="develops", source_id="e_an", target_id="e_cc"))


def test_entity_search_exact_alias_and_fts() -> None:
    conn = _db()
    _seed_graph(conn)
    r = entity_search_impl(conn, "MCP")
    assert [m["id"] for m in r["exact_matches"]] == ["e_mcp"]
    r2 = entity_search_impl(conn, "Model Context Protocol")
    assert [m["id"] for m in r2["exact_matches"]] == ["e_mcp"]
    r3 = entity_search_impl(conn, "Claude")
    assert "e_cc" in [h["id"] for h in r3["hits"]]
    r4 = entity_search_impl(conn, "NonexistentEntityZZZ")
    assert r4["exact_matches"] == [] and r4["hits"] == []


def test_entity_search_filters_and_truncation() -> None:
    conn = _db()
    _seed_graph(conn)
    r_match = entity_search_impl(conn, "Anthropic", entity_type="Org")
    assert [h["id"] for h in r_match["hits"]] == ["e_an"]
    assert [m["id"] for m in r_match["exact_matches"]] == ["e_an"]

    r_mismatch = entity_search_impl(conn, "Anthropic", entity_type="Product")
    assert r_mismatch["hits"] == [] and r_mismatch["exact_matches"] == []

    r_near_miss = entity_search_impl(conn, "Anthropic", near_ids=["e_mcp"])
    assert r_near_miss["hits"] == [] and r_near_miss["exact_matches"] == []

    r_near_hit = entity_search_impl(conn, "Anthropic", near_ids=["e_cc"])
    assert any(h["id"] == "e_an" for h in r_near_hit["hits"])

    r_trunc = entity_search_impl(conn, "Anthropic", limit=0)
    assert r_trunc["hits"] == [] and r_trunc["truncated"] is True and r_trunc["omitted"] >= 1


def test_graph_neighbors_union_exclude_and_truncation() -> None:
    conn = _db()
    _seed_graph(conn)
    r = graph_neighbors_impl(conn, ["e_mcp", "e_an"])
    assert [n["id"] for n in r["neighbors"]] == ["e_cc"]
    assert r["neighbors"][0]["degree"] == 2

    r_excl = graph_neighbors_impl(conn, "e_cc", exclude_ids=["e_an"])
    assert [n["id"] for n in r_excl["neighbors"]] == ["e_mcp"]

    r_self = graph_neighbors_impl(conn, "e_mcp")
    assert "e_mcp" not in {n["id"] for n in r_self["neighbors"]}

    r_lim = graph_neighbors_impl(conn, "e_cc", limit=1)
    assert r_lim["truncated"] is True and r_lim["omitted"] == 1 and len(r_lim["neighbors"]) == 1


def test_graph_path_and_context() -> None:
    conn = _db()
    _seed_graph(conn)
    r = graph_path_impl(conn, "e_an", "e_mcp")
    assert r["found"] is True
    assert [n["id"] for n in r["path"]] == ["e_an", "e_cc", "e_mcp"]
    assert [rel["type"] for rel in r["relations"]] == ["develops", "uses"]

    assert graph_path_impl(conn, "e_an", "e_far")["found"] is False
    assert len(graph_path_impl(conn, "e_mcp", "e_mcp")["path"]) == 1

    r_compact = graph_context_impl(conn, ["e_mcp"], include_hidden=True)
    assert " d" not in r_compact["context"].split("관찰:")[1].split("\n")[0]
    r_full = graph_context_impl(conn, ["e_mcp"], compact=False, include_hidden=True)
    assert " d" in r_full["context"].split("관찰:")[1].split("\n")[0]

    r_cap = graph_context_impl(conn, ["e_mcp", "e_cc", "e_an", "e_far"] * 5, include_hidden=True)
    assert r_cap["truncated"] is True and r_cap["omitted"] == 10


def test_kb_overview_includes_stats_when_requested() -> None:
    conn = _db()
    _seed_graph(conn)
    with_stats = kb_overview_impl(conn, include_stats=True)
    types = {t["type"]: t["count"] for t in with_stats["entity_types"]}
    assert types.get("Product") == 2 and types.get("Concept") == 1 and types.get("Org") == 1
    assert with_stats["hubs"][0]["degree"] >= with_stats["hubs"][-1]["degree"]
    assert with_stats["stats"]["documents"] == 1 and with_stats["stats"]["entities"] == 4

    without_stats = kb_overview_impl(conn, include_stats=False)
    assert "stats" not in without_stats


def test_doc_get_and_entity_get_contracts() -> None:
    conn = _db()
    _seed_graph(conn)
    dbm.set_document_seen(conn, "d1", seen=False, kb_id=dbm.ANY_KB)
    rep = doc_get_impl(conn, "d1", include_hidden=True)
    doc_row = dbm.get_document_row(conn, "d1", kb_id=dbm.ANY_KB)
    assert rep["id"] == "d1" and doc_row is not None and doc_row["seen"] == 0
    assert doc_get_impl(conn, "missing", include_hidden=True) == {"error": "not_found"}
    assert entity_get_impl(conn, "missing", include_hidden=True) == {"error": "not_found"}


def test_iso_utc_and_since_helpers() -> None:
    s = _iso_utc(1786751445.79)
    assert s is not None and (s.endswith("+00:00") or s.endswith("Z"))
    assert _iso_utc(None) is None
    assert _parse_since(None) is None
    assert _parse_since("2026-08-15") == _parse_since("2026-08-15T00:00:00Z")


def test_doc_get_and_entity_get_timestamps_detail_and_caps() -> None:
    conn = _db()
    n = MAX_NODE_DOCUMENTS + 5
    doc_ids = []
    for i in range(n):
        did = f"d{i}"
        doc_ids.append(did)
        dbm.insert_document(conn, Document(id=did, url=f"https://example.com/{i}", title=f"Doc {i}", raw_text="raw", source_type="web", content_hash=f"h{i}", fetched_at=1786751445.79))
    dbm.set_document_detail(conn, "d0", "Very long detail " * 20)
    dbm.upsert_entity(conn, Entity(id="e1", type="Concept", name="Hub", sources=doc_ids))

    rep_compact = entity_get_impl(conn, "e1", include_hidden=True)
    assert len(rep_compact["documents"]) == MAX_NODE_DOCUMENTS
    assert rep_compact["documents_truncated"] is True and rep_compact["documents_omitted"] == 5
    assert rep_compact["documents"][0]["fetched_at"] == _iso_utc(1786751445.79)
    assert all("detail" not in d for d in rep_compact["documents"])

    rep_full = entity_get_impl(conn, "e1", full=True, include_hidden=True)
    d0 = next(d for d in rep_full["documents"] if d["id"] == "d0")
    assert "Very long detail" in d0["detail"]


def test_doc_list_truncation_cap_since_and_query() -> None:
    conn = _db()
    for i in range(MAX_DOCUMENTS + 10):
        dbm.insert_document(conn, Document(id=f"d{i}", url=f"https://example.com/{i}", title=f"Doc {i}", raw_text="x", source_type="web", content_hash=f"h{i}", fetched_at=1_700_000_000.0 + i))
    capped = doc_list_impl(conn, limit=MAX_DOCUMENTS + 10)
    assert len(capped["documents"]) == MAX_DOCUMENTS and capped["truncated"] is True and capped["omitted"] == 10

    r_bad = doc_list_impl(conn, since="last week")
    assert r_bad["error"] and r_bad["got"] == "last week"

    r_q = doc_list_impl(conn, query="example.com/109")
    assert [d["id"] for d in r_q["documents"]] == ["d109"]


def test_build_mcp_app_metadata_and_kb_isolation(tmp_path: Path) -> None:
    db_file = tmp_path / "claire.db"
    vault = tmp_path / "vault"
    vault.mkdir()
    s = Settings(CLAIRE_DB_PATH=str(db_file))
    conn0 = dbm.connect(s.db_file)
    dbm.init_db(conn0)
    conn0.close()

    tm = KnowledgeBaseManager(s)
    t1 = tm.define_kb("Isolated Shared KB", knowledge_type="real")
    t1_s = tm.get_settings_for_kb(t1.id, s)
    conn1 = dbm.connect(t1_s.db_file)
    dbm.init_db(conn1)
    dbm.insert_document(conn1, Document(id="iso_d1", url="https://example.com/iso1", title="Isolated Doc", raw_text="iso1 text", source_type="web", content_hash="hiso1"), kb_id=t1.id)
    conn1.close()

    meta = get_mcp_tools_metadata()
    assert len(meta) == 20
    assert all(isinstance(item["parameters"], list) and item["description"] and item["title"] for item in meta)

    app = build_mcp_app(s, theme_mgr=tm)
    with TestClient(app, base_url="http://localhost:8765") as client:
        listed = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).json()["result"]["tools"]
        assert len(listed) == 20
        by_name = {t["name"]: t for t in listed}
        assert by_name["kb_overview"]["annotations"]["readOnlyHint"] is True
        assert by_name["extract_release"]["annotations"]["readOnlyHint"] is False
        assert by_name["extract_submit"]["annotations"]["readOnlyHint"] is False

        s0 = json.loads(client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "kb_overview", "arguments": {"kb": kb_number(s, 0)}}}).json()["result"]["content"][0]["text"])
        assert s0["stats"]["documents"] == 0

        s1 = json.loads(client.post("/mcp", json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "kb_overview", "arguments": {"kb": kb_number(s, 1)}}}).json()["result"]["content"][0]["text"])
        assert s1["stats"]["documents"] == 1

        d1 = json.loads(client.post("/mcp", json={"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "doc_list", "arguments": {"kb": kb_number(s, 1)}}}).json()["result"]["content"][0]["text"])
        assert [doc["id"] for doc in d1["documents"]] == ["iso_d1"]


def test_build_mcp_app_default_kb_not_found(tmp_path: Path) -> None:
    db_file = tmp_path / "claire.db"
    s = Settings(CLAIRE_DB_PATH=str(db_file))

    conn0 = dbm.connect(s.db_file)
    dbm.init_db(conn0)
    dbm.insert_document(conn0, Document(id="single_doc", url="https://example.com/single", title="Single Mode Doc", raw_text="single text", source_type="web", content_hash="h_single"))
    conn0.close()

    app = build_mcp_app(s)
    with TestClient(app, base_url="http://localhost:8765") as client:
        r_found = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "doc_get", "arguments": {"document_id": "single_doc", "kb": kb_number(s, 0)}}})
        assert json.loads(r_found.json()["result"]["content"][0]["text"])["id"] == "single_doc"

        r_not_found = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "doc_get", "arguments": {"document_id": "nonexistent_doc", "kb": kb_number(s, 0)}}})
        assert json.loads(r_not_found.json()["result"]["content"][0]["text"]) == {"error": "not_found"}


def test_extract_stage_duplicate_with_renditions_and_force_false(tmp_path: Path) -> None:
    """Calling extract_stage with renditions and force=False on an already-extracted duplicate returns duplicate=True cleanly instead of 409 document_not_staged."""
    from types import SimpleNamespace
    from claire.api import server
    from claire.api.accounts_routes import prepare_auth_db, prepare_client_db
    from claire.store import accounts as accounts_store
    from tests.auth_helpers import bearer_headers

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_file = data_dir / "claire.db"
    s = Settings(_env_file=None, CLAIRE_DB_PATH=str(db_file), CLAIRE_ENVIRONMENT="development", CLAIRE_FQDN="http://127.0.0.1:8765", CLAIRE_PROVIDER="mock")
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    accounts_store.AccountStore(conn).complete_setup(1, username="adminuser", display_name="Admin")
    member = accounts_store.AccountStore(conn).create_member(username="stageuser", display_name="Stage User")
    conn.close()
    prepare_auth_db(s.data_dir)
    prepare_client_db(s.db_file)

    tm = KnowledgeBaseManager(s)
    pkb = tm.define_kb("Personal", is_personal=True, is_public=False, account_id=member.id)
    hdrs = bearer_headers(s.db_file, account_id=member.id, scope="write", oauth=True)

    app = server.create_app(s, SimpleNamespace(provider=SimpleNamespace(name="mock")))
    raw_text = "Duplicate extraction check text for renditions handling."
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        staged = json.loads(client.post("/mcp", headers=hdrs, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "extract_stage", "arguments": {"text": raw_text, "title": "Rendition Dup"}}}).json()["result"]["content"][0]["text"])
        assert staged["ok"] is True
        doc_id = staged["document_id"]

        conn_w = dbm.connect_existing(s.db_file)
        try:
            conn_w.execute("UPDATE documents SET extraction_status='extracted' WHERE id=? AND kb_id=?", (doc_id, pkb.id))
            conn_w.commit()
        finally:
            conn_w.close()

        dup = json.loads(client.post("/mcp", headers=hdrs, json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "extract_stage", "arguments": {"text": raw_text, "title": "Rendition Dup", "renditions": ["concise"], "force": False}}}).json()["result"]["content"][0]["text"])
        assert dup["ok"] is True
        assert dup["duplicate"] is True
        assert dup["extraction_status"] == "extracted"
        assert "renditions" not in dup

        forced = json.loads(client.post("/mcp", headers=hdrs, json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "extract_stage", "arguments": {"text": raw_text, "title": "Rendition Dup", "renditions": ["concise"], "force": True}}}).json()["result"]["content"][0]["text"])
        assert forced["ok"] is True
        assert forced["extraction_status"] == "pending"
        assert forced["renditions"] == ["concise"]


def test_extraction_rate_limiter_counts_per_grant_in_a_sliding_window() -> None:
    from claire.api.extraction_rate_limit import EXTRACTION_RATE_LIMITS, ExtractionRateLimiter
    from claire.api.principal import Principal

    clock = [1000.0]
    limiter = ExtractionRateLimiter(limits={"stage": 2, "read": 1, "submit": 1}, window_seconds=60, clock=lambda: clock[0])
    token_a = Principal(account_id=5, server_role="member", scope="write", channel="bearer", credential_id="tok-a")
    token_b = Principal(account_id=5, server_role="member", scope="write", channel="bearer", credential_id="tok-b")
    other = Principal(account_id=6, server_role="member", scope="write", channel="bearer", credential_id="tok-c")
    assert limiter.check("stage", token_a, oauth_client_id="client-1") is None
    # A new access token of the same grant (refresh) counts in the same bucket.
    assert limiter.check("stage", token_b, oauth_client_id="client-1") is None
    refused = limiter.check("stage", token_b, oauth_client_id="client-1")
    assert refused is not None and refused.to_dict()["error"] == "rate_limited" and refused.retry_after_seconds == 60
    # Another grant, another account, and another bucket have their own counts.
    assert limiter.check("stage", token_a, oauth_client_id="client-2") is None
    assert limiter.check("stage", other, oauth_client_id="client-1") is None
    assert limiter.check("read", token_a, oauth_client_id="client-1") is None
    # Without an OAuth client, the credential is the key.
    assert limiter.check("submit", token_a, oauth_client_id=None) is None
    assert limiter.check("submit", token_b, oauth_client_id=None) is None
    assert limiter.check("submit", token_a, oauth_client_id=None) is not None
    # The window slides: after 60 s the bucket has space again.
    clock[0] += 60.0
    assert limiter.check("stage", token_b, oauth_client_id="client-1") is None
    assert set(EXTRACTION_RATE_LIMITS) == {"stage", "read", "submit"}


def test_extract_tools_refuse_calls_over_the_rate_limit_of_the_grant(tmp_path: Path, monkeypatch) -> None:
    """E2E over /mcp: extract_stage, extract_read, and extract_submit count per OAuth grant and give a clear rate_limited error."""
    from types import SimpleNamespace

    from claire.api import extraction_rate_limit, server
    from claire.api.accounts_routes import prepare_auth_db, prepare_client_db
    from claire.store import accounts as accounts_store
    from tests.auth_helpers import bearer_headers

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    s = Settings(_env_file=None, CLAIRE_DB_PATH=str(data_dir / "claire.db"), CLAIRE_ENVIRONMENT="development", CLAIRE_FQDN="http://127.0.0.1:8765", CLAIRE_PROVIDER="mock")
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    accounts_store.AccountStore(conn).complete_setup(1, username="adminuser", display_name="Admin")
    member = accounts_store.AccountStore(conn).create_member(username="rateuser", display_name="Rate User")
    conn.close()
    prepare_auth_db(s.data_dir)
    prepare_client_db(s.db_file)
    KnowledgeBaseManager(s).define_kb("Personal", is_personal=True, is_public=False, account_id=member.id)
    monkeypatch.setattr(extraction_rate_limit, "extraction_rate_limiter", extraction_rate_limit.ExtractionRateLimiter(limits={"stage": 1, "read": 1, "submit": 1}, window_seconds=3600))
    first = bearer_headers(s.db_file, account_id=member.id, scope="write", oauth=True, client_id="rate-client")
    # A second access token of the same grant (the same account and OAuth client).
    second = bearer_headers(s.db_file, account_id=member.id, scope="write", oauth=True, client_id="rate-client")

    def call(client: TestClient, headers: dict[str, str], name: str, arguments: dict) -> dict:
        body = client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}).json()
        return json.loads(body["result"]["content"][0]["text"])

    app = server.create_app(s, SimpleNamespace(provider=SimpleNamespace(name="mock")))
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        staged = call(client, first, "extract_stage", {"text": "Rate limit check text.", "title": "Rate"})
        assert staged["ok"] is True
        refused = call(client, second, "extract_stage", {"text": "Another text.", "title": "Rate 2"})
        assert refused["ok"] is False and refused["error"] == "rate_limited" and refused["bucket"] == "stage"
        assert refused["limit"] == 1 and refused["window_seconds"] == 3600 and refused["retry_after_seconds"] >= 1
        assert "Try again after" in refused["message"]
        doc_id = staged["document_id"]
        assert call(client, first, "extract_read", {"document_id": doc_id}).get("error") != "rate_limited"
        assert call(client, second, "extract_read", {"document_id": doc_id})["error"] == "rate_limited"
        assert call(client, first, "extract_submit", {"document_id": doc_id, "claim_token": "x", "expected_content_hash": "x", "payload": {}, "dry_run": True}).get("error") != "rate_limited"
        assert call(client, second, "extract_submit", {"document_id": doc_id, "claim_token": "x", "expected_content_hash": "x", "payload": {}, "dry_run": True})["error"] == "rate_limited"


def test_extraction_rate_limiter_enforces_account_ceiling_and_lru_cap() -> None:
    from claire.api.extraction_rate_limit import ExtractionRateLimiter
    from claire.api.principal import Principal

    clock = [1000.0]
    limiter = ExtractionRateLimiter(
        limits={"stage": 2, "read": 5, "submit": 5},
        account_limits={"stage": 3, "read": 5, "submit": 5},
        window_seconds=60,
        max_tracked_keys=4,
        clock=lambda: clock[0],
    )
    c1 = Principal(account_id=7, server_role="member", scope="write", channel="bearer", credential_id="t1", client_id="client-1")
    c2 = Principal(account_id=7, server_role="member", scope="write", channel="bearer", credential_id="t2", client_id="client-2")
    assert limiter.check("stage", c1, oauth_client_id=c1.client_id) is None
    assert limiter.check("stage", c1, oauth_client_id=c1.client_id) is None
    assert limiter.check("stage", c2, oauth_client_id=c2.client_id) is None
    # Fourth call hits the aggregate per-account ceiling across distinct clients.
    acct_refused = limiter.check("stage", c2, oauth_client_id=c2.client_id)
    assert acct_refused is not None and acct_refused.limit == 3 and acct_refused.retry_after_seconds == 60

    # LRU cap: inserting more keys never exceeds max_tracked_keys and evicts expired entries first.
    clock[0] += 61.0
    for acct_id in range(10, 16):
        p = Principal(account_id=acct_id, server_role="member", scope="write", channel="bearer", credential_id=f"tok-{acct_id}", client_id=f"cli-{acct_id}")
        assert limiter.check("stage", p, oauth_client_id=p.client_id) is None
    assert len(limiter._calls) <= 4
    assert ("stage", ("account", "7")) not in limiter._calls


def test_validate_oauth_token_populates_client_id_without_event_loop_io(tmp_path: Path) -> None:
    import asyncio
    from claire.api import extraction_rate_limit, security
    from claire.api.accounts_routes import prepare_auth_db, prepare_client_db
    from claire.store import accounts as accounts_store
    from tests.auth_helpers import bearer_headers

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    s = Settings(_env_file=None, CLAIRE_DB_PATH=str(data_dir / "claire.db"), CLAIRE_ENVIRONMENT="development", CLAIRE_FQDN="http://127.0.0.1:8765", CLAIRE_PROVIDER="mock")
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    accounts_store.AccountStore(conn).complete_setup(1, username="adminuser", display_name="Admin")
    member = accounts_store.AccountStore(conn).create_member(username="oauthuser", display_name="OAuth User")
    conn.close()
    prepare_auth_db(s.data_dir)
    prepare_client_db(s.db_file)

    hdrs = bearer_headers(s.db_file, account_id=member.id, scope="write", oauth=True, client_id="direct-client-xyz")
    raw_token = hdrs["Authorization"].removeprefix("Bearer ")
    cfg = security.WebRuntimeConfig.from_settings(s)
    cred = asyncio.run(security._validate_oauth_token(cfg, raw_token))
    assert cred is not None
    principal = cred.principal("bearer")
    assert principal.client_id == "direct-client-xyz"
    # Hits principal.client_id without reading any SQLite DB.
    assert extraction_rate_limit.oauth_client_of(principal, db_file=tmp_path / "nonexistent.db") == "direct-client-xyz"


def test_client_ingest_routes_enforce_extraction_rate_limit(tmp_path: Path, monkeypatch) -> None:
    from claire.api import extraction_rate_limit, server
    from claire.api.accounts_routes import prepare_auth_db, prepare_client_db
    from claire.store import accounts as accounts_store
    from tests.auth_helpers import bearer_headers

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    s = Settings(_env_file=None, CLAIRE_DB_PATH=str(data_dir / "claire.db"), CLAIRE_ENVIRONMENT="development", CLAIRE_FQDN="http://127.0.0.1:8765", CLAIRE_PROVIDER="mock")
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    accounts_store.AccountStore(conn).complete_setup(1, username="adminuser", display_name="Admin")
    conn.close()
    prepare_auth_db(s.data_dir)
    prepare_client_db(s.db_file)
    monkeypatch.setattr(extraction_rate_limit, "extraction_rate_limiter", extraction_rate_limit.ExtractionRateLimiter(limits={"stage": 1, "read": 10, "submit": 10}, window_seconds=3600))
    manual_hdrs = bearer_headers(s.db_file, account_id=1, scope="write", oauth=False)
    oauth_hdrs = bearer_headers(s.db_file, account_id=1, scope="write", oauth=True, client_id="ingest-client")

    app = server.create_app(s)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        for agent_path in ("/ingest", "/api/v1/kbs/personal/ingest", "/api/v1/kbs/personal/ingest/stream"):
            refused = client.post(agent_path, headers=oauth_hdrs, json={"payload": "Blocked agent note.", "extraction_mode": "client", "renditions": []})
            assert refused.status_code == 403, (agent_path, refused.text)

        first = client.post("/ingest", headers=manual_hdrs, json={"payload": "First client-mode note.", "extraction_mode": "client", "renditions": []})
        assert first.status_code == 200, first.text
        second = client.post("/ingest", headers=manual_hdrs, json={"payload": "Second client-mode note.", "extraction_mode": "client", "renditions": []})
        assert second.status_code == 429 and second.headers.get("retry-after") is not None
        assert second.json()["error"] == "rate_limited"

        v1_resp = client.post("/api/v1/kbs/personal/ingest", headers=manual_hdrs, json={"payload": "Third note.", "extraction_mode": "client", "renditions": []})
        assert v1_resp.status_code == 429 and v1_resp.headers.get("retry-after") is not None
        assert v1_resp.json()["error"]["code"] == "rate_limited"

        v1_stream = client.post("/api/v1/kbs/personal/ingest/stream", headers=manual_hdrs, json={"payload": "Fourth note.", "extraction_mode": "client", "renditions": []})
        assert v1_stream.status_code == 429 and v1_stream.headers.get("retry-after") is not None
        assert v1_stream.json()["error"]["code"] == "rate_limited"


def test_presentation_page_redirects_public_without_token_and_private_with_token(tmp_path: Path) -> None:
    from claire.api import server, usercontent
    from claire.api.accounts_routes import prepare_auth_db, prepare_client_db
    from claire.extract.presentation_service import PresentationService
    from claire.extract.prompts import PRESENTATION_PROMPT_VERSION
    from claire.store import accounts as accounts_store
    from tests.auth_helpers import bearer_headers

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    s = Settings(
        _env_file=None,
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN="http://127.0.0.1:8765",
        CLAIRE_USERCONTENT_FQDN="127.0.0.1:8767",
        CLAIRE_PROVIDER="mock",
    )
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    accounts_store.AccountStore(conn).complete_setup(1, username="adminuser", display_name="Admin")
    conn.close()
    prepare_auth_db(s.data_dir)
    prepare_client_db(s.db_file)
    priv_kb_num = kb_number(s, 0)

    tm = KnowledgeBaseManager(s)
    pub_kb = tm.define_kb("Public Pres", is_public=True, account_id=1, knowledge_type="real", presentation_enabled=True)
    priv_kb = tm.personal_kb_for(1)
    tm.update_kb(priv_kb.id, is_public=False, presentation_enabled=True)
    pub_kb_num = kb_number(s, pub_kb.id)
    tm.reload()

    pub_doc_id = "doc_111122223333"
    priv_doc_id = "doc_444455556666"
    conn = dbm.connect_existing(s.db_file)
    try:
        dbm.insert_document(conn, Document(id=pub_doc_id, url="https://example.com/pub", title="Public Deck", raw_text="Pub text", source_type="web", content_hash="hp1"), kb_id=pub_kb.id)
        dbm.insert_document(conn, Document(id=priv_doc_id, url="https://example.com/priv", title="Private Deck", raw_text="Priv text", source_type="web", content_hash="hp2"), kb_id=priv_kb.id)
        conn.execute("UPDATE documents SET extraction_status='extracted' WHERE id IN (?, ?)", (pub_doc_id, priv_doc_id))
        conn.commit()
    finally:
        conn.close()

    deck_html = "<!doctype html><html><body><!-- Claire Bible Presentation HUD Toolbar --><div class=\"slides\"><section>Deck</section></div><script data-cb-action=\"x\">/* is-embedded */</script></body></html>"
    for kb_obj, did in ((pub_kb, pub_doc_id), (priv_kb, priv_doc_id)):
        kb_s = tm.get_settings_for_kb(kb_obj.id, s)
        svc = PresentationService(data_dir=kb_s.data_dir, settings=kb_s, kb_id=kb_obj.id)
        pres_path = svc.get_presentation_file_path(did)
        pres_path.parent.mkdir(parents=True, exist_ok=True)
        pres_path.write_text(deck_html, encoding="utf-8")
        pconn = dbm.connect_existing(kb_s.db_file)
        try:
            pconn.execute(
                "INSERT INTO document_presentations (document_id, kb_id, content_hash, cache_key, file_path, file_size, authoring_provider, prompt_version, presentation_adoc, theme, transition, status, created_at, updated_at) "
                "VALUES (?, ?, 'h', ?, ?, ?, 'mock', ?, '= Deck', 'night', 'slide', 'ready', 1700000000, 1700000000)",
                (did, kb_obj.id, f"{did}:night:slide", str(pres_path), len(deck_html), PRESENTATION_PROMPT_VERSION),
            )
            pconn.commit()
        finally:
            pconn.close()

    hdrs = bearer_headers(s.db_file, account_id=1)
    app = server.create_app(s)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        pub_resp = client.get(f"/p/presentation?id={pub_doc_id}&kb={pub_kb_num}", follow_redirects=False)
        assert pub_resp.status_code == 410, pub_resp.text
        assert pub_resp.headers.get("cache-control") == "no-store"
        assert "location" not in pub_resp.headers

        share_res = client.post("/share", json={"doc_id": priv_doc_id}, headers=hdrs)
        assert share_res.status_code == 200, share_res.text
        share_token = share_res.json()["token"]
        priv_resp = client.get(f"/p/presentation?s={share_token}", follow_redirects=False)
        assert priv_resp.status_code == 410, priv_resp.text
        assert priv_resp.headers.get("cache-control") == "no-store"
        assert "location" not in priv_resp.headers
        assert usercontent.load_presentation_binding(s.db_file, priv_doc_id) is None
        assert usercontent.presentation_viewing_token(s.db_file, priv_doc_id) is None
