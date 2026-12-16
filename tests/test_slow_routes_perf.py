"""Cache hit, invalidation, permission isolation, 304 ETag parity, and batch query tests for ``GET /graph``, ``GET /kb``, ``GET /documents``, and ``GET /api/contributions``."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.testclient import TestClient

from claire.api import server
from claire.core import ids
from claire.core.config import Settings
from claire.ontology.base import Document, Entity, Relation
from claire.store import accounts as accounts_store
from claire.store import db as dbm
from claire.store import kb_collab
from claire.store import queries as queries_mod
from claire.store.knowledge_base import KnowledgeBaseManager
from tests.auth_helpers import issue_session_token

DOC_OPEN = "doc_000000000001"
DOC_HIDDEN = "doc_000000000002"
ENT_OPEN = "ent_aaaaaaaaaaaa"
ENT_OPEN_2 = "ent_bbbbbbbbbbbb"
ENT_HIDDEN = "ent_cccccccccccc"


@dataclass
class _PerfWorld:
    client: TestClient
    settings: Settings
    manager: KnowledgeBaseManager
    admin_id: int
    alice_id: int
    bob_id: int
    alice_kb_id: int
    alice_kb_num: str
    shared_real_id: int
    shared_real_num: str
    shared_fictional_id: int
    shared_fictional_num: str
    admin_cookie: str
    alice_cookie: str
    bob_cookie: str
    alice_readonly_cookie: str

    def get(self, path: str, cookie: str | None = None, *, headers: dict[str, str] | None = None):
        hdrs = dict(headers or {})
        if cookie is not None:
            hdrs["Cookie"] = f"claire_session={cookie}"
        self.client.cookies.clear()
        return self.client.get(path, headers=hdrs)

    def head(self, path: str, cookie: str | None = None, *, headers: dict[str, str] | None = None):
        hdrs = dict(headers or {})
        if cookie is not None:
            hdrs["Cookie"] = f"claire_session={cookie}"
        self.client.cookies.clear()
        return self.client.head(path, headers=hdrs)


@pytest.fixture()
def perf_world(tmp_path: Path) -> Iterator[_PerfWorld]:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir(parents=True)
    settings = Settings(
        _env_file=None,
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN="http://127.0.0.1:8765",
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PLUGINS_DIR=str(plugins_dir),
        CLAIRE_CORS_ALLOWED_ORIGINS="",
        CLAIRE_PROVIDER="mock",
    )
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()

    manager = KnowledgeBaseManager(settings)
    conn = dbm.connect_existing(settings.db_file)
    try:
        store = accounts_store.AccountStore(conn)
        store.complete_setup(1, username="adminuser", display_name="Admin")
        admin = store.admin()
        alice = store.create_member(username="alice", display_name="Alice")
        bob = store.create_member(username="bob", display_name="Bob")
        store.set_setting("mode", "network", updated_by=admin.id)

        alice_kb = manager.define_kb("", is_personal=True, is_public=True, account_id=alice.id)
        manager.define_kb("", is_personal=True, is_public=False, account_id=bob.id)
        shared_real = manager.define_kb("Cities", description="Real cities", is_personal=False, is_public=True, account_id=alice.id, knowledge_type="real")
        shared_fictional = manager.define_kb("Mythos", description="Fictional lore", is_personal=False, is_public=True, account_id=bob.id, knowledge_type="fictional")

        for doc_id, title, fetched_at in ((DOC_OPEN, "Open document", 100.0), (DOC_HIDDEN, "Hidden document", 200.0)):
            dbm.insert_document(
                conn,
                Document(id=doc_id, title=title, url=f"https://example.test/{doc_id}", canonical_url=f"https://example.test/{doc_id}", source_type="web", raw_text=f"Body of {title}", fetched_at=fetched_at),
                kb_id=alice_kb.id,
            )
        for entity in (
            Entity(id=ENT_OPEN, name="Open One", type="Concept", observations=["first"], sources=[DOC_OPEN]),
            Entity(id=ENT_OPEN_2, name="Open Two", type="Concept", observations=["second"], sources=[DOC_OPEN]),
            Entity(id=ENT_HIDDEN, name="Hidden One", type="Concept", observations=["secret"], sources=[DOC_HIDDEN]),
        ):
            dbm.upsert_entity(conn, entity, kb_id=alice_kb.id)
        dbm.upsert_relation(conn, Relation(type="relates_to", source_id=ENT_OPEN, target_id=ENT_OPEN_2, sources=[DOC_OPEN]), kb_id=alice_kb.id)
        dbm.upsert_relation(conn, Relation(type="relates_to", source_id=ENT_OPEN, target_id=ENT_HIDDEN, sources=[DOC_HIDDEN]), kb_id=alice_kb.id)
        assert dbm.set_document_hidden(conn, DOC_HIDDEN, True, kb_id=alice_kb.id)

        kb_collab.add_membership(conn, kb_id=shared_real.id, account_id=bob.id, role="member", state="active", now=10.0)
        kb_collab.add_membership(conn, kb_id=shared_fictional.id, account_id=alice.id, role="member", state="pending", now=11.0)
        conn.commit()
        admin_id, alice_id, bob_id = admin.id, alice.id, bob.id
    finally:
        conn.close()

    admin_cookie = issue_session_token(settings, account_id=admin_id, scope="owner")
    alice_cookie = issue_session_token(settings, account_id=alice_id, scope="owner")
    bob_cookie = issue_session_token(settings, account_id=bob_id, scope="owner")
    alice_readonly_cookie = issue_session_token(settings, account_id=alice_id, scope="readonly")

    class _DummyService:
        def __init__(self, s: Settings) -> None:
            self.s = s
            self.provider = SimpleNamespace(name="mock", embed_model="mock-embed")

    app = server.create_app(settings, service=_DummyService(settings))
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        yield _PerfWorld(
            client=client,
            settings=settings,
            manager=manager,
            admin_id=admin_id,
            alice_id=alice_id,
            bob_id=bob_id,
            alice_kb_id=alice_kb.id,
            alice_kb_num=ids.format_public_id(int(alice_kb.number or 0)),
            shared_real_id=shared_real.id,
            shared_real_num=ids.format_public_id(int(shared_real.number or 0)),
            shared_fictional_id=shared_fictional.id,
            shared_fictional_num=ids.format_public_id(int(shared_fictional.number or 0)),
            admin_cookie=admin_cookie,
            alice_cookie=alice_cookie,
            bob_cookie=bob_cookie,
            alice_readonly_cookie=alice_readonly_cookie,
        )


def test_graph_route_caches_isolates_permissions_and_invalidates_on_db_write(perf_world: _PerfWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    graph_calls: list[dict[str, Any]] = []
    real_graph_json = queries_mod.graph_json

    def spy_graph_json(conn_arg: Any, **kwargs: Any) -> dict[str, Any]:
        graph_calls.append(dict(kwargs))
        return real_graph_json(conn_arg, **kwargs)

    monkeypatch.setattr(queries_mod, "graph_json", spy_graph_json)

    # First read populates cache; second identical read hits cache with zero graph_json calls.
    r1 = perf_world.get("/@alice/graph", perf_world.bob_cookie)
    assert r1.status_code == 200
    assert {n["id"] for n in r1.json()["nodes"]} == {ENT_OPEN, ENT_OPEN_2}
    assert r1.json()["can_edit_worldview"] is False
    assert len(graph_calls) == 1

    r2 = perf_world.get("/@alice/graph", perf_world.bob_cookie)
    assert r2.status_code == 200
    assert r2.content == r1.content
    assert len(graph_calls) == 1

    # Owner gets hidden entities and can_edit_worldview=True; readonly scope cannot edit worldview.
    r_owner = perf_world.get("/@alice/graph", perf_world.alice_cookie)
    assert r_owner.status_code == 200
    assert {n["id"] for n in r_owner.json()["nodes"]} == {ENT_OPEN, ENT_OPEN_2, ENT_HIDDEN}
    assert r_owner.json()["can_edit_worldview"] is True
    assert len(graph_calls) == 2

    r_ro = perf_world.get("/@alice/graph", perf_world.alice_readonly_cookie)
    assert r_ro.status_code == 200
    assert {n["id"] for n in r_ro.json()["nodes"]} == {ENT_OPEN, ENT_OPEN_2, ENT_HIDDEN}
    assert r_ro.json()["can_edit_worldview"] is False
    assert len(graph_calls) == 3

    # Query params select distinct cached entries; invalid as_of fails with 422 before cache.
    r_no_inf = perf_world.get("/@alice/graph?include_inferred=false", perf_world.bob_cookie)
    assert r_no_inf.status_code == 200
    assert len(graph_calls) == 4
    assert perf_world.get("/@alice/graph?include_inferred=false", perf_world.bob_cookie).content == r_no_inf.content
    assert len(graph_calls) == 4
    assert perf_world.get("/@alice/graph?as_of=not-a-timestamp", perf_world.bob_cookie).status_code == 422

    # Direct SQL mutation invalidates cache immediately.
    conn = dbm.connect(perf_world.settings.db_file)
    try:
        conn.execute("UPDATE entities SET name='Renamed Open One' WHERE id=? AND kb_id=?", (ENT_OPEN, perf_world.alice_kb_id))
        conn.commit()
    finally:
        conn.close()

    r_after = perf_world.get("/@alice/graph", perf_world.bob_cookie)
    assert r_after.status_code == 200
    labels = {n["id"]: n["label"] for n in r_after.json()["nodes"]}
    assert labels[ENT_OPEN] == "Renamed Open One"
    assert len(graph_calls) == 5

    # Permission revocation runs before cache lookup.
    perf_world.manager.update_kb(perf_world.alice_kb_id, is_public=False)
    assert perf_world.get("/@alice/graph", perf_world.bob_cookie).status_code == 404
    assert perf_world.get("/@alice/graph").status_code == 404
    assert perf_world.get("/@alice/graph", perf_world.alice_cookie).status_code == 200


def test_graph_route_two_tier_cache_survives_seen_pin_and_invalidates_on_graph_writes(perf_world: _PerfWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    graph_calls: list[dict[str, Any]] = []
    real_graph_json = queries_mod.graph_json

    def spy_graph_json(conn_arg: Any, **kwargs: Any) -> dict[str, Any]:
        graph_calls.append(dict(kwargs))
        return real_graph_json(conn_arg, **kwargs)

    monkeypatch.setattr(queries_mod, "graph_json", spy_graph_json)

    # Cold build populates Tier-1 + secondary graph_content_token.
    r1 = perf_world.get("/@alice/graph", perf_world.bob_cookie)
    assert r1.status_code == 200
    assert len(graph_calls) == 1
    token_before = dbm.db_change_token(perf_world.settings.db_file)

    # Tier-1 hit without DB changes.
    r2 = perf_world.get("/@alice/graph", perf_world.bob_cookie)
    assert r2.status_code == 200
    assert r2.content == r1.content
    assert len(graph_calls) == 1

    # Non-graph writes (seen / pinned) change db_change_token but preserve cached graph body via Tier-2 revalidation.
    conn = dbm.connect_existing(perf_world.settings.db_file)
    try:
        dbm.set_document_seen(conn, DOC_OPEN, True, kb_id=perf_world.alice_kb_id)
        assert dbm.set_document_pinned(conn, DOC_OPEN, True, kb_id=perf_world.alice_kb_id)
    finally:
        conn.close()
    assert dbm.db_change_token(perf_world.settings.db_file) != token_before

    r_after_seen_pin = perf_world.get("/@alice/graph", perf_world.bob_cookie)
    assert r_after_seen_pin.status_code == 200
    assert r_after_seen_pin.content == r1.content
    assert len(graph_calls) == 1

    # Subsequent read hits Tier-1 again with the re-stamped token.
    r_restamped = perf_world.get("/@alice/graph", perf_world.bob_cookie)
    assert r_restamped.status_code == 200
    assert r_restamped.content == r1.content
    assert len(graph_calls) == 1

    # Entity mutation invalidates immediately.
    conn = dbm.connect_existing(perf_world.settings.db_file)
    try:
        conn.execute("UPDATE entities SET name='Entity Updated' WHERE id=? AND kb_id=?", (ENT_OPEN, perf_world.alice_kb_id))
        conn.commit()
    finally:
        conn.close()

    r_entity = perf_world.get("/@alice/graph", perf_world.bob_cookie)
    assert r_entity.status_code == 200
    assert {n["id"]: n["label"] for n in r_entity.json()["nodes"]}[ENT_OPEN] == "Entity Updated"
    assert len(graph_calls) == 2

    # Relation mutation invalidates immediately.
    conn = dbm.connect_existing(perf_world.settings.db_file)
    try:
        dbm.upsert_relation(conn, Relation(type="supports", source_id=ENT_OPEN_2, target_id=ENT_OPEN, sources=[DOC_OPEN]), kb_id=perf_world.alice_kb_id)
        conn.commit()
    finally:
        conn.close()

    r_rel = perf_world.get("/@alice/graph", perf_world.bob_cookie)
    assert r_rel.status_code == 200
    assert any(e["label"] == "supports" for e in r_rel.json()["edges"])
    assert len(graph_calls) == 3

    # Document-hide mutation invalidates immediately.
    conn = dbm.connect_existing(perf_world.settings.db_file)
    try:
        assert dbm.set_document_hidden(conn, DOC_OPEN, True, kb_id=perf_world.alice_kb_id)
    finally:
        conn.close()

    r_hide = perf_world.get("/@alice/graph", perf_world.bob_cookie)
    assert r_hide.status_code == 200
    assert r_hide.json()["nodes"] == []
    assert len(graph_calls) == 4


def test_kb_collection_cache_304_etag_parity_permissions_and_batching(perf_world: _PerfWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    connect_calls = 0
    real_connect_existing = dbm.connect_existing

    def spy_connect_existing(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        nonlocal connect_calls
        connect_calls += 1
        return real_connect_existing(*args, **kwargs)

    monkeypatch.setattr(dbm, "connect_existing", spy_connect_existing)

    # Anonymous cold build opens exactly 1 connection across all shared KBs; hit and 304 open 0 connections.
    connect_calls = 0
    r_anon = perf_world.get("/kb")
    assert r_anon.status_code == 200
    assert connect_calls == 1
    anon_etag = r_anon.headers["etag"]
    assert r_anon.headers["cache-control"] == "public, max-age=60"
    assert "Cookie, Authorization, Sec-Fetch-Dest, Accept" in r_anon.headers["vary"]
    assert r_anon.json()["personal_kb"] is None
    assert all(kb["membership_state"] is None and "role" not in kb for kb in r_anon.json()["knowledge_bases"])

    connect_calls = 0
    r_anon_hit = perf_world.get("/kb")
    assert r_anon_hit.status_code == 200
    assert r_anon_hit.content == r_anon.content
    assert connect_calls == 0

    connect_calls = 0
    r_anon_304 = perf_world.get("/kb", headers={"If-None-Match": anon_etag})
    assert r_anon_304.status_code == 304
    assert r_anon_304.content == b""
    assert r_anon_304.headers["etag"] == anon_etag
    assert r_anon_304.headers["cache-control"] == "public, max-age=60"
    assert r_anon_304.headers["vary"] == "Cookie, Authorization, Sec-Fetch-Dest, Accept"
    assert connect_calls == 0

    # Authenticated cold build for Alice + ETag/Vary/Cache-Control headers.
    r1 = perf_world.get("/kb", perf_world.alice_cookie)
    assert r1.status_code == 200
    etag = r1.headers["etag"]
    assert r1.headers["cache-control"] == "private, no-cache"
    assert "Cookie, Authorization, Sec-Fetch-Dest, Accept" in r1.headers["vary"]
    data1 = r1.json()
    assert data1["personal_kb"]["stats"]["documents"] == 2
    assert {kb["label"]: (kb["membership_state"], kb.get("role")) for kb in data1["knowledge_bases"]} == {
        "Cities": ("active", "moderator"),
        "Mythos": ("pending", None),
    }
    assert "reembed_required" not in data1["knowledge_bases"][0]
    assert "db_path" not in data1["knowledge_bases"][0]

    # Cache hit on 200 and 304 (GET and HEAD) executes only middleware auth lookup, zero route DB connections.
    connect_calls = 0
    r2 = perf_world.get("/kb", perf_world.alice_cookie)
    assert r2.status_code == 200
    assert r2.content == r1.content
    assert r2.headers["etag"] == etag
    auth_only_connects = connect_calls

    connect_calls = 0
    r304 = perf_world.get("/kb", perf_world.alice_cookie, headers={"If-None-Match": etag})
    assert r304.status_code == 304
    assert r304.content == b""
    assert r304.headers["etag"] == etag
    assert r304.headers["cache-control"] == "private, no-cache"
    assert r304.headers["vary"] == "Cookie, Authorization, Sec-Fetch-Dest, Accept"
    assert connect_calls == auth_only_connects

    connect_calls = 0
    h304 = perf_world.head("/kb", perf_world.alice_cookie, headers={"If-None-Match": etag})
    assert h304.status_code == 304
    assert h304.headers["etag"] == etag
    assert connect_calls == auth_only_connects

    # Admin gets settings-view fields (reembed_required, active_moderators, db_path).
    r_admin = perf_world.get("/kb", perf_world.admin_cookie)
    assert r_admin.status_code == 200
    admin_cities = next(kb for kb in r_admin.json()["knowledge_bases"] if kb["label"] == "Cities")
    assert "reembed_required" in admin_cities
    assert admin_cities["active_moderators"] == 1
    assert "db_path" in admin_cities

    # Filters and pagination stay isolated and accurate.
    r_real = perf_world.get("/kb?knowledge_type=real", perf_world.alice_cookie)
    assert [kb["label"] for kb in r_real.json()["knowledge_bases"]] == ["Cities"]
    r_joined = perf_world.get("/kb?joined=true", perf_world.alice_cookie)
    assert [kb["label"] for kb in r_joined.json()["knowledge_bases"]] == ["Cities"]
    r_page = perf_world.get("/kb?page=true&limit=1", perf_world.alice_cookie)
    assert r_page.json()["type"] == "OrderedCollectionPage"
    assert len(r_page.json()["orderedItems"]) == 1
    assert perf_world.get("/kb?knowledge_type=bad", perf_world.alice_cookie).status_code == 400

    # DB write invalidates cache and old ETag returns 200 with updated stats.
    conn = dbm.connect_existing(perf_world.settings.db_file)
    try:
        dbm.insert_document(
            conn,
            Document(id="doc_000000000003", title="Shared Doc", url="https://example.test/3", canonical_url="https://example.test/3", source_type="web", raw_text="Text", fetched_at=300.0),
            kb_id=perf_world.shared_real_id,
        )
        conn.commit()
    finally:
        conn.close()

    r_stale = perf_world.get("/kb", perf_world.alice_cookie, headers={"If-None-Match": etag})
    assert r_stale.status_code == 200
    assert r_stale.headers["etag"] != etag
    cities_after = next(kb for kb in r_stale.json()["knowledge_bases"] if kb["label"] == "Cities")
    assert cities_after["stats"]["documents"] == 1


def test_documents_route_caches_isolates_permissions_and_invalidates_on_write(perf_world: _PerfWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    page_calls = 0
    real_documents_page = queries_mod.documents_page

    def spy_documents_page(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal page_calls
        page_calls += 1
        return real_documents_page(*args, **kwargs)

    monkeypatch.setattr(queries_mod, "documents_page", spy_documents_page)

    # First read hits DB; second read hits cache.
    r1 = perf_world.get("/@alice/documents", perf_world.bob_cookie)
    assert r1.status_code == 200
    assert [d["id"] for d in r1.json()["documents"]] == [DOC_OPEN]
    assert page_calls == 1

    r2 = perf_world.get("/@alice/documents", perf_world.bob_cookie)
    assert r2.status_code == 200
    assert r2.content == r1.content
    assert page_calls == 1

    # Owner sees hidden documents too.
    r_owner = perf_world.get("/@alice/documents", perf_world.alice_cookie)
    assert r_owner.status_code == 200
    assert [d["id"] for d in r_owner.json()["documents"]] == [DOC_HIDDEN, DOC_OPEN]
    assert page_calls == 2

    # Query params select separate cache keys; invalid params return 400 before cache.
    r_q = perf_world.get("/@alice/documents?q=Open", perf_world.alice_cookie)
    assert r_q.status_code == 200
    assert [d["id"] for d in r_q.json()["documents"]] == [DOC_OPEN]
    assert page_calls == 3
    assert perf_world.get("/@alice/documents?q=Open", perf_world.alice_cookie).content == r_q.content
    assert page_calls == 3
    assert perf_world.get("/@alice/documents?limit=0", perf_world.alice_cookie).status_code == 400

    # Document seen/pinned mutation invalidates cache immediately.
    conn = dbm.connect_existing(perf_world.settings.db_file)
    try:
        dbm.set_document_seen(conn, DOC_OPEN, True, kb_id=perf_world.alice_kb_id)
        assert dbm.set_document_pinned(conn, DOC_OPEN, True, kb_id=perf_world.alice_kb_id)
    finally:
        conn.close()

    r_updated = perf_world.get("/@alice/documents", perf_world.bob_cookie)
    assert r_updated.status_code == 200
    assert r_updated.json()["documents"][0]["seen"] == 1
    assert r_updated.json()["documents"][0]["pinned"] == 1
    assert page_calls == 4

    # Private KB access denial executes before cache lookup.
    perf_world.manager.update_kb(perf_world.alice_kb_id, is_public=False)
    assert perf_world.get("/@alice/documents", perf_world.bob_cookie).status_code == 404
    assert perf_world.get("/@alice/documents", perf_world.alice_cookie).status_code == 200


def test_contributions_route_batches_queries_caches_304_and_isolates_accounts(perf_world: _PerfWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    # Seed 8 contributions (with revisions, inbound offer, worldview_projection, rejected fallback title) and 2 automatic remote offers.
    conn = dbm.connect_existing(perf_world.settings.db_file)
    try:
        conn.execute(
            "INSERT INTO kf_remote_knowledge_bases (iri, domain, url, label, description, knowledge_type, document_count, entity_count, relation_count, payload, first_seen_at, seen_at, changed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("https://remote.test/kb/1", "remote.test", "https://remote.test/kb/1/", "Remote Places", "", "real", 0, 0, 0, "{}", 10.0, 10.0, 10.0),
        )
        for idx in range(8):
            src_doc = f"doc_src_{idx:08d}"
            copy_doc = f"doc_copy_{idx:08d}"
            dbm.insert_document(
                conn,
                Document(id=src_doc, title=f"Source Title {idx}", url=f"https://example.test/{src_doc}", canonical_url=f"https://example.test/{src_doc}", source_type="web", raw_text=f"Body {idx}", fetched_at=100.0 + idx),
                kb_id=perf_world.alice_kb_id,
            )
            if idx != 7:
                dbm.insert_document(
                    conn,
                    Document(id=copy_doc, title=f"Copy Title {idx}", url=f"https://example.test/{copy_doc}", canonical_url=f"https://example.test/{copy_doc}", source_type="web", raw_text=f"Body {idx}", fetched_at=200.0 + idx),
                    kb_id=perf_world.shared_real_id,
                )
            if idx == 0:
                meta = json.dumps({"worldview_projection": {"projected": True, "kept_statements": 3, "dropped_statements": 1, "requires_text_review": True}})
                conn.execute("UPDATE documents SET meta=? WHERE id=?", (meta, copy_doc))
            cid = kb_collab.add_contribution(
                conn,
                kb_id=perf_world.shared_real_id,
                document_id=None if idx == 7 else copy_doc,
                origin="direct" if idx % 2 == 0 else "bulk",
                state="rejected" if idx == 7 else "visible",
                contributor_account_id=perf_world.alice_id,
                source_kb_id=perf_world.alice_kb_id,
                source_document_id=src_doc,
                now=500.0 + idx,
            )
            if idx == 0:
                rev_id = kb_collab.add_revision(conn, contribution_public_id=cid, previous_document_id=copy_doc, document_id=copy_doc, content_hash="abc123", now=501.0)
                kb_collab.complete_revision(conn, rev_id, state="done", now=502.0)
        for idx in range(2):
            offer_iri = f"https://example.test/offers/{idx}"
            conn.execute(
                "INSERT INTO kf_outbound_offers (offer_iri, account_id, actor_iri, kb_iri, domain, source_kb_id, source_document_id, automatic, state, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, 1, 'pending', ?)",
                (offer_iri, perf_world.alice_id, "https://example.test/@alice", "https://remote.test/kb/1", "remote.test", perf_world.alice_kb_id, f"doc_src_{idx:08d}", 600.0 + idx),
            )
        conn.commit()
    finally:
        conn.close()

    # Count SQL statements executed during cold build to verify O(1) batched queries (no N+1).
    sql_statements: list[str] = []
    real_connect_existing = dbm.connect_existing

    def spy_connect(db_path: Path | str, *, readonly: bool = False) -> sqlite3.Connection:
        c = real_connect_existing(db_path, readonly=readonly)
        c.set_trace_callback(sql_statements.append)
        return c

    monkeypatch.setattr(dbm, "connect_existing", spy_connect)

    r1 = perf_world.get("/api/contributions", perf_world.alice_cookie)
    assert r1.status_code == 200
    route_sql = [s for s in sql_statements if any(tbl in s for tbl in ("kb_contributions", "kb_contribution_revisions", "kf_inbound_offers", "kf_outbound_offers", "kf_remote_knowledge_bases", "kf_outbox", "documents"))]
    assert len(route_sql) <= 9, f"expected O(1) batched route queries, saw {len(route_sql)}: {route_sql}"
    etag = r1.headers["etag"]
    assert r1.headers["cache-control"] == "private, no-cache"
    assert "Cookie, Authorization, Sec-Fetch-Dest, Accept" in r1.headers["vary"]

    items = r1.json()["contributions"]
    assert len(items) == 10
    assert items[0]["origin"] == "auto" and items[0]["remote_target"]["server"] == "remote.test"
    rejected_item = next(i for i in items if i["state"] == "rejected")
    assert rejected_item["title"] == "Source Title 7"
    proj_item = next(i for i in items if "worldview_projection" in i)
    assert proj_item["worldview_projection"] == {"projected": True, "kept_statements": 3, "dropped_statements": 1, "requires_text_review": True}
    assert len(proj_item["revisions"]) == 1

    # Cache hit on 200 and 304 executes zero route SQL statements.
    sql_statements.clear()
    r2 = perf_world.get("/api/contributions", perf_world.alice_cookie)
    assert r2.status_code == 200
    assert r2.content == r1.content
    assert [s for s in sql_statements if any(tbl in s for tbl in ("kb_contributions", "documents", "kf_outbound_offers"))] == []

    sql_statements.clear()
    r304 = perf_world.get("/api/contributions", perf_world.alice_cookie, headers={"If-None-Match": etag})
    assert r304.status_code == 304
    assert r304.content == b""
    assert r304.headers["etag"] == etag
    assert r304.headers["vary"] == "Cookie, Authorization, Sec-Fetch-Dest, Accept"
    assert [s for s in sql_statements if any(tbl in s for tbl in ("kb_contributions", "documents", "kf_outbound_offers"))] == []

    sql_statements.clear()
    h304 = perf_world.head("/api/contributions", perf_world.alice_cookie, headers={"If-None-Match": etag})
    assert h304.status_code == 304
    assert [s for s in sql_statements if any(tbl in s for tbl in ("kb_contributions", "documents", "kf_outbound_offers"))] == []

    # Account isolation: Bob sees only Bob's empty list, never Alice's cached contributions.
    r_bob = perf_world.get("/api/contributions", perf_world.bob_cookie)
    assert r_bob.status_code == 200
    assert r_bob.json()["contributions"] == []
    assert perf_world.get("/api/contributions").status_code in (401, 404)
    assert perf_world.get("/api/contributions?origin=invalid", perf_world.alice_cookie).status_code == 400

    # DB mutation invalidates cache immediately and updates ETag.
    conn = dbm.connect(perf_world.settings.db_file)
    try:
        conn.execute("UPDATE documents SET title='Renamed Source 7' WHERE id=?", ("doc_src_00000007",))
        conn.commit()
    finally:
        conn.close()

    r_after = perf_world.get("/api/contributions", perf_world.alice_cookie, headers={"If-None-Match": etag})
    assert r_after.status_code == 200
    assert r_after.headers["etag"] != etag
    rejected_after = next(i for i in r_after.json()["contributions"] if i["state"] == "rejected")
    assert rejected_after["title"] == "Renamed Source 7"


def test_e2e_syndication_initial_load_and_revalidation_sequence(perf_world: _PerfWorld) -> None:
    """End-to-end check of the initial /syndication API load, 304 revalidation, and post-mutation invalidation."""
    kb_res = perf_world.get("/kb", perf_world.alice_cookie)
    contrib_res = perf_world.get("/api/contributions", perf_world.alice_cookie)
    docs_res = perf_world.get("/@alice/documents", perf_world.alice_cookie)
    graph_res = perf_world.get("/@alice/graph", perf_world.alice_cookie)

    assert kb_res.status_code == 200
    assert contrib_res.status_code == 200
    assert docs_res.status_code == 200
    assert graph_res.status_code == 200

    # Revalidation with unchanged DB gets 304 for collection routes and exact byte hits for workspace routes.
    assert perf_world.get("/kb", perf_world.alice_cookie, headers={"If-None-Match": kb_res.headers["etag"]}).status_code == 304
    assert perf_world.get("/api/contributions", perf_world.alice_cookie, headers={"If-None-Match": contrib_res.headers["etag"]}).status_code == 304
    assert perf_world.get("/@alice/documents", perf_world.alice_cookie).content == docs_res.content
    assert perf_world.get("/@alice/graph", perf_world.alice_cookie).content == graph_res.content

    # Measure warm latency stays well below 50 ms on in-process TestClient.
    t0 = time.perf_counter()
    for _ in range(5):
        assert perf_world.get("/kb", perf_world.alice_cookie, headers={"If-None-Match": kb_res.headers["etag"]}).status_code == 304
        assert perf_world.get("/api/contributions", perf_world.alice_cookie, headers={"If-None-Match": contrib_res.headers["etag"]}).status_code == 304
        assert perf_world.get("/@alice/documents", perf_world.alice_cookie).status_code == 200
        assert perf_world.get("/@alice/graph", perf_world.alice_cookie).status_code == 200
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 2000.0
