"""``DbBodyCache`` (``api.response_cache``) and its use by ``GET /api/v1/kbs/{kb}/graph``.

The cache is a contract between the route and the DB change token (``store.db.db_change_token``): a body is valid only for the token of its read. The route tests use a real ``claire.db`` in ``tmp_path`` and the v1 routes behind the security boundary (``wrap_web_app``).
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from claire.api import security
from claire.api.accounts_routes import prepare_auth_db, prepare_client_db
from claire.api.response_cache import DbBodyCache
from claire.api.v1 import build_v1_routes
from claire.api.v1 import graph as graph_mod
from claire.api.v1.errors import v1_exception_handlers
from claire.core import ids
from claire.core.config import Settings
from claire.ontology.base import Document, Entity, Relation
from claire.store import accounts as accounts_store
from claire.store import db as dbm
from claire.store.knowledge_base import KnowledgeBaseManager
from tests.auth_helpers import issue_session_token

# --- DbBodyCache -------------------------------------------------------------------

TOKEN_A = (1, 100, 2)
TOKEN_B = (1, 100, 3)


def test_cache_hit_with_the_same_token() -> None:
    cache = DbBodyCache()
    assert cache.get(TOKEN_A, "k") is None

    cache.put(TOKEN_A, "k", b"body")

    assert cache.get(TOKEN_A, "k") == b"body"
    assert cache.get(TOKEN_A, "k") == b"body"
    assert cache.get(TOKEN_A, "other key") is None


def test_cache_miss_and_removal_with_another_token() -> None:
    cache = DbBodyCache()
    cache.put(TOKEN_A, "k", b"body")

    assert cache.get(TOKEN_B, "k") is None
    # The body of the old token is gone, also for a caller that still has the old token.
    assert cache.get(TOKEN_A, "k") is None
    assert cache._bytes == 0 and len(cache._entries) == 0


def test_cache_put_replaces_the_body_of_a_key() -> None:
    cache = DbBodyCache()
    cache.put(TOKEN_A, "k", b"12345")
    cache.put(TOKEN_B, "k", b"123")

    assert cache.get(TOKEN_B, "k") == b"123"
    assert cache._bytes == 3 and len(cache._entries) == 1


def test_cache_keeps_nothing_for_a_none_token() -> None:
    cache = DbBodyCache()

    cache.put(None, "k", b"body")
    assert cache.get(None, "k") is None
    assert cache.get(TOKEN_A, "k") is None
    assert cache._bytes == 0 and len(cache._entries) == 0

    # A None token does not give a body that a real token stored, and does not remove it.
    cache.put(TOKEN_A, "k", b"body")
    assert cache.get(None, "k") is None
    assert cache.get(TOKEN_A, "k") == b"body"


def test_cache_does_not_keep_a_body_larger_than_the_limit() -> None:
    cache = DbBodyCache(max_bytes=10)

    cache.put(TOKEN_A, "big", b"x" * 11)
    assert cache.get(TOKEN_A, "big") is None
    assert cache._bytes == 0

    cache.put(TOKEN_A, "fits", b"x" * 10)
    assert cache.get(TOKEN_A, "fits") == b"x" * 10


def test_cache_byte_limit_removes_the_least_recently_used_bodies() -> None:
    cache = DbBodyCache(max_bytes=10)
    cache.put(TOKEN_A, "a", b"aaaa")
    cache.put(TOKEN_A, "b", b"bbbb")
    # A read makes "a" the most recently used body.
    assert cache.get(TOKEN_A, "a") == b"aaaa"

    cache.put(TOKEN_A, "c", b"cccc")

    assert cache.get(TOKEN_A, "b") is None
    assert cache.get(TOKEN_A, "a") == b"aaaa"
    assert cache.get(TOKEN_A, "c") == b"cccc"
    assert cache._bytes == 8

    # One large body removes all older bodies that do not fit with it.
    cache.put(TOKEN_A, "d", b"dddddddd")
    assert cache.get(TOKEN_A, "a") is None
    assert cache.get(TOKEN_A, "c") is None
    assert cache.get(TOKEN_A, "d") == b"dddddddd"
    assert cache._bytes == 8


def test_cache_clear() -> None:
    cache = DbBodyCache()
    cache.put(TOKEN_A, "k", b"body")

    cache.clear()

    assert cache.get(TOKEN_A, "k") is None
    assert cache._bytes == 0


# --- GET /api/v1/kbs/{kb}/graph ----------------------------------------------------

DOC_OPEN = "doc_000000000001"
DOC_HIDDEN = "doc_000000000002"
ENT_OPEN = "ent_aaaaaaaaaaaa"
ENT_OPEN_2 = "ent_bbbbbbbbbbbb"
ENT_HIDDEN = "ent_cccccccccccc"


class _FakeService:
    def __init__(self, settings: Settings) -> None:
        self.s = settings
        self.provider = SimpleNamespace(name="mock", embed_model="mock-embed")
        self.provider_context = None
        self.provider_error = None


class _FakePool:
    def __init__(self, svc: _FakeService) -> None:
        self._svc = svc
        self.shared_provider = svc.provider

    def get_service(self, _kb_id: int, *, acting_account_id: int | None = None) -> _FakeService:
        del acting_account_id
        return self._svc

    def remove_service(self, kb_id: int) -> None:
        del kb_id


@dataclass
class _GraphWorld:
    client: TestClient
    settings: Settings
    manager: KnowledgeBaseManager
    kb_id: int
    kb_number: str
    owner: str
    other: str
    graph_calls: list[dict[str, Any]]

    @property
    def path(self) -> str:
        return f"/api/v1/kbs/{self.kb_number}/graph"

    def get(self, session: str | None = None, *, query: str = ""):
        """One request of a browser session (``owner``, ``other``), or of an anonymous viewer (None). A session is used because its check does not write to ``claire.db``; the check of an OAuth token records the use of the token (``oauth_tokens.last_used_at``, at most one time for each second), and that commit makes the kept bodies not valid."""
        headers = {"Cookie": f"claire_session={session}"} if session is not None else {}
        self.client.cookies.clear()
        return self.client.get(self.path + query, headers=headers)


@pytest.fixture()
def graph_world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_GraphWorld]:
    """A public personal knowledge base of Alice with one open document and one hidden document. The owner sees three entities; another viewer sees two."""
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
    prepare_auth_db(settings.data_dir)
    prepare_client_db(settings.db_file)

    manager = KnowledgeBaseManager(settings)
    conn = dbm.connect_existing(settings.db_file)
    try:
        store = accounts_store.AccountStore(conn)
        store.complete_setup(1, username="adminuser", display_name="Admin")
        alice = store.create_member(username="alice", display_name="Alice")
        bob = store.create_member(username="bob", display_name="Bob")
        store.set_setting("mode", "network", updated_by=store.admin().id)
        alice_kb = manager.define_kb("", is_personal=True, is_public=True, account_id=alice.id)
        manager.define_kb("", is_personal=True, is_public=False, account_id=bob.id)
        for doc_id, title in ((DOC_OPEN, "Open document"), (DOC_HIDDEN, "Hidden document")):
            dbm.insert_document(
                conn,
                Document(id=doc_id, title=title, url=f"https://example.test/{doc_id}", canonical_url=f"https://example.test/{doc_id}", source_type="web", raw_text=f"Body of {title}", fetched_at=100.0),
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
        conn.commit()
        alice_id, bob_id = alice.id, bob.id
    finally:
        conn.close()

    owner = issue_session_token(settings, account_id=alice_id, scope="owner")
    other = issue_session_token(settings, account_id=bob_id, scope="owner")

    # The bodies of the route live in the process: each test starts without a body.
    graph_mod._GRAPH_BODIES.clear()
    graph_calls: list[dict[str, Any]] = []
    real_graph_json = graph_mod.graph_json

    def spy(conn_arg: Any, **kwargs: Any) -> dict:
        graph_calls.append(dict(kwargs))
        return real_graph_json(conn_arg, **kwargs)

    monkeypatch.setattr(graph_mod, "graph_json", spy)

    svc = _FakeService(settings)
    routes = build_v1_routes(settings, service=svc, theme_manager=manager, service_pool=_FakePool(svc))
    app = security.wrap_web_app(Starlette(routes=routes, exception_handlers=v1_exception_handlers()), settings, theme_manager=manager)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        yield _GraphWorld(
            client=client,
            settings=settings,
            manager=manager,
            kb_id=alice_kb.id,
            kb_number=ids.format_public_id(int(alice_kb.number or 0)),
            owner=owner,
            other=other,
            graph_calls=graph_calls,
        )
    graph_mod._GRAPH_BODIES.clear()


def _entity_ids(response: Any) -> set[str]:
    assert response.status_code == 200, response.text
    return {str(item["id"]) for item in response.json()["entities"]}


def test_graph_second_identical_request_gives_the_same_bytes_without_a_new_read(graph_world: _GraphWorld) -> None:
    first = graph_world.get(graph_world.other)
    assert _entity_ids(first) == {ENT_OPEN, ENT_OPEN_2}
    assert first.headers["content-type"] == "application/json"
    assert len(graph_world.graph_calls) == 1

    second = graph_world.get(graph_world.other)

    assert second.status_code == 200
    assert second.content == first.content
    assert second.headers["content-type"] == first.headers["content-type"]
    assert len(graph_world.graph_calls) == 1


def test_graph_answer_follows_a_direct_sql_change_on_another_connection(graph_world: _GraphWorld) -> None:
    first = graph_world.get(graph_world.other)
    assert _entity_ids(first) == {ENT_OPEN, ENT_OPEN_2}
    assert graph_world.get(graph_world.other).content == first.content
    assert len(graph_world.graph_calls) == 1

    conn = dbm.connect(graph_world.settings.db_file)
    try:
        conn.execute("UPDATE entities SET name = 'Renamed One' WHERE id = ? AND kb_id = ?", (ENT_OPEN, graph_world.kb_id))
        conn.commit()
    finally:
        conn.close()

    third = graph_world.get(graph_world.other)
    assert third.status_code == 200
    names = {str(item["id"]): str(item["name"]) for item in third.json()["entities"]}
    assert names[ENT_OPEN] == "Renamed One"
    assert third.content != first.content
    assert len(graph_world.graph_calls) == 2


def test_graph_answer_follows_the_write_paths_of_the_product(graph_world: _GraphWorld) -> None:
    assert _entity_ids(graph_world.get(graph_world.other)) == {ENT_OPEN, ENT_OPEN_2}

    # A new entity through the store function.
    conn = dbm.connect_existing(graph_world.settings.db_file)
    try:
        dbm.upsert_entity(conn, Entity(id="ent_dddddddddddd", name="New One", type="Concept", observations=["new"], sources=[DOC_OPEN]), kb_id=graph_world.kb_id)
        conn.commit()
    finally:
        conn.close()
    assert _entity_ids(graph_world.get(graph_world.other)) == {ENT_OPEN, ENT_OPEN_2, "ent_dddddddddddd"}

    # The owner hides the open document: the next answer for another viewer has none of its entities.
    conn = dbm.connect_existing(graph_world.settings.db_file)
    try:
        assert dbm.set_document_hidden(conn, DOC_OPEN, True, kb_id=graph_world.kb_id)
    finally:
        conn.close()
    assert _entity_ids(graph_world.get(graph_world.other)) == set()

    # The owner shows the hidden document again.
    conn = dbm.connect_existing(graph_world.settings.db_file)
    try:
        assert dbm.set_document_hidden(conn, DOC_HIDDEN, False, kb_id=graph_world.kb_id)
    finally:
        conn.close()
    assert _entity_ids(graph_world.get(graph_world.other)) == {ENT_HIDDEN}


def test_graph_viewers_with_different_rights_do_not_get_the_body_of_each_other(graph_world: _GraphWorld) -> None:
    owner_first = graph_world.get(graph_world.owner)
    other_first = graph_world.get(graph_world.other)
    anonymous_first = graph_world.get()

    assert _entity_ids(owner_first) == {ENT_OPEN, ENT_OPEN_2, ENT_HIDDEN}
    assert _entity_ids(other_first) == {ENT_OPEN, ENT_OPEN_2}
    assert _entity_ids(anonymous_first) == {ENT_OPEN, ENT_OPEN_2}
    assert "Hidden One" not in other_first.text and "Hidden One" not in anonymous_first.text
    assert len(owner_first.json()["relations"]) == 2
    assert len(other_first.json()["relations"]) == 1
    assert [call["include_hidden"] for call in graph_world.graph_calls] == [True, False, False]
    calls = len(graph_world.graph_calls)

    # The second round comes from the kept bodies, in another order: each viewer gets the body of its own rights.
    anonymous_second = graph_world.get()
    other_second = graph_world.get(graph_world.other)
    owner_second = graph_world.get(graph_world.owner)

    assert owner_second.content == owner_first.content
    assert other_second.content == other_first.content
    assert anonymous_second.content == anonymous_first.content
    assert _entity_ids(owner_second) == {ENT_OPEN, ENT_OPEN_2, ENT_HIDDEN}
    assert "Hidden One" not in other_second.text and "Hidden One" not in anonymous_second.text
    assert len(graph_world.graph_calls) == calls


def test_graph_request_parameters_select_their_own_body(graph_world: _GraphWorld) -> None:
    plain = graph_world.get(graph_world.owner)
    layers = graph_world.get(graph_world.owner, query="?layers=1")
    assert plain.status_code == 200 and layers.status_code == 200
    assert "layers" not in plain.json()
    assert layers.json()["layers"] == [] and layers.json()["bridges"] == []
    calls = len(graph_world.graph_calls)

    assert graph_world.get(graph_world.owner).content == plain.content
    assert graph_world.get(graph_world.owner, query="?layers=1").content == layers.content
    assert len(graph_world.graph_calls) == calls

    # A parameter with a bad value is refused before the kept bodies are read.
    assert graph_world.get(graph_world.owner, query="?layers=2").status_code == 400


def test_graph_access_check_runs_before_a_kept_body_is_given(graph_world: _GraphWorld) -> None:
    assert _entity_ids(graph_world.get(graph_world.other)) == {ENT_OPEN, ENT_OPEN_2}
    assert _entity_ids(graph_world.get()) == {ENT_OPEN, ENT_OPEN_2}

    graph_world.manager.update_kb(graph_world.kb_id, is_public=False)

    assert graph_world.get(graph_world.other).status_code == 404
    assert graph_world.get().status_code == 404
    assert _entity_ids(graph_world.get(graph_world.owner)) == {ENT_OPEN, ENT_OPEN_2, ENT_HIDDEN}
