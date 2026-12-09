"""Tests for embedding-policy separation, ServerEmbedOnlyProvider, Gemini batch/throttle fixes, hybrid search separation, and provider_view."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock

import pytest

import claire.extract.gemini_provider as gp
from claire.accounts import server_tier
from claire.accounts.provider_policy import (
    ProviderBudgetExceeded,
    ProviderContext,
    ProviderKeyRejected,
    ProviderNotAllowed,
    ProviderNotConfigured,
    ServerTier,
    admin_context,
    settings_for_context,
    tier_context,
)
from claire.accounts.provider_view import describe_account_providers
from claire.core.config import EMBED_MODEL, Settings
from claire.core.secret_scrub import _reset_for_tests
from claire.extract.provider import (
    MockProvider,
    ServerEmbedOnlyProvider,
    UnavailableProvider,
    get_embed_provider,
    get_provider,
)
from claire.ingest.extraction_mode import available_extraction_modes
from claire.ingest.service import IngestService, IngestServicePool, attach_member_hooks
from claire.ontology.base import Document, Entity
from claire.retrieval.query import search as retrieval_search
from claire.store import accounts as accounts_store
from claire.store import auth_db, provider_keys
from claire.store import db as dbm
from claire.store.knowledge_base import KnowledgeBaseInfo, KnowledgeBaseManager
from claire.store.secrets import reset_secret_service
from claire.store.vectors import MOCK_EMBED_MODEL, VectorStore, resolve_embed_identity

SERVER_KEY = "AIzaSERVERembedPolicyKey000000000001"
MEMBER_KEY = "AIzaMEMBERembedPolicyKey000000000002"
TEST_MASTER_KEY_HEX = "4b" * 32


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch):
    for key in list(os.environ):
        if key.startswith(("CLAIRE_", "GEMINI_", "TELEGRAM_", "STT_")) or key == "CB_DATA_DIR":
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CLAIRE_SECRET_KEY", TEST_MASTER_KEY_HEX)
    reset_secret_service()
    _reset_for_tests()
    server_tier._ACTIVE_SLOTS.clear()
    yield
    reset_secret_service()
    _reset_for_tests()
    server_tier._ACTIVE_SLOTS.clear()


class _FakeGenaiClient:
    created: list[str] = []
    instances: list["_FakeGenaiClient"] = []

    def __init__(self, api_key: str | None = None, **_kwargs):
        self.api_key = api_key or ""
        _FakeGenaiClient.created.append(self.api_key)
        _FakeGenaiClient.instances.append(self)
        self.interactions = MagicMock()
        self.models = MagicMock()
        self.batches = MagicMock()
        self.files = MagicMock()
        self.models.embed_content.side_effect = self._default_embed_content

    @staticmethod
    def _default_embed_content(*, model: str, contents, config=None):
        count = len(contents) if isinstance(contents, list) else 1
        return SimpleNamespace(embeddings=[SimpleNamespace(values=[1.0, 0.0, 0.0, 0.0]) for _ in range(count)])


@pytest.fixture
def fake_genai(monkeypatch: pytest.MonkeyPatch):
    import google.genai as genai

    _FakeGenaiClient.created = []
    _FakeGenaiClient.instances = []
    monkeypatch.setattr(genai, "Client", _FakeGenaiClient)
    return _FakeGenaiClient


class _HttpErr(Exception):
    def __init__(self, code: int, msg: str = "error") -> None:
        super().__init__(msg)
        self.code = code


def _base_settings(tmp_path: Path, *, provider: str = "gemini", gemini_api_key: str = SERVER_KEY, environment: str = "production", min_interval: float = 0.0) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        _env_file=None,
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        provider=provider,
        gemini_api_key=gemini_api_key,
        environment=environment,
        gemini_min_interval=min_interval,
        gemini_max_retries=2,
    )


def _make_world(tmp_path: Path, *, gemini_key: str = SERVER_KEY, environment: str = "production", provider: str = "gemini") -> SimpleNamespace:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_file = data_dir / "claire.db"
    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
        store = accounts_store.AccountStore(conn)
        store.complete_setup(1, username="admin_ep", display_name="Admin")
        now = time.time()
        conn.execute(
            "INSERT INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) VALUES (2, 223456789101, 'member_ep', 'member', 'active', 'Member', 0, ?, ?, ?)",
            (now, now, now),
        )
        conn.execute(
            "INSERT INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) VALUES (3, 223456789102, 'suspended_ep', 'member', 'suspended', 'Suspended', 0, ?, ?, ?)",
            (now, now, now),
        )
        kbs = [
            KnowledgeBaseInfo(id=0, seq=0, label="Admin KB", db_path=str(db_file), is_personal=True, account_id=1, number=1 << 56, created_at=now, updated_at=now),
            KnowledgeBaseInfo(id=20, seq=1, label="Member KB", db_path=str(db_file), is_personal=True, account_id=2, number=(1 << 56) + 20, created_at=now, updated_at=now),
            KnowledgeBaseInfo(id=30, seq=2, label="Suspended KB", db_path=str(db_file), is_personal=True, account_id=3, number=(1 << 56) + 30, created_at=now, updated_at=now),
        ]
        for kb in kbs:
            conn.execute(
                "INSERT OR REPLACE INTO knowledge_bases (id, seq, label, description, icon, db_path, is_personal, is_public, created_at, updated_at, account_id, number) VALUES (?, ?, ?, '', '📁', ?, 1, 1, ?, ?, ?, ?)",
                (kb.id, kb.seq, kb.label, kb.db_path, kb.created_at, kb.updated_at, kb.account_id, kb.number),
            )
        store.set_setting("mode", "network", updated_by=1)
        conn.commit()
    finally:
        conn.close()
    (data_dir / "themes.json").write_text(
        json.dumps({"version": 1, "next_seq": 3, "default_kb_id": 0, "themes": [kb.to_dict() for kb in kbs]}),
        encoding="utf-8",
    )
    auth_file = auth_db.auth_db_path(data_dir)
    auth_db.connect_auth_db(auth_file).close()
    settings = Settings(
        _env_file=None,
        CLAIRE_DB_PATH=str(db_file),
        provider=provider,
        gemini_api_key=gemini_key,
        environment=environment,
        gemini_min_interval=0.0,
        gemini_max_retries=2,
        auto_expand=False,
    )
    return SimpleNamespace(settings=settings, db_file=db_file, data_dir=data_dir, auth_file=auth_file)


# --- 1. ServerEmbedOnlyProvider interface and fail-closed boundary ---


def test_server_embed_only_provider_exposes_embed_and_fails_closed_on_llm():
    inner = MagicMock()
    inner.name = "gemini"
    inner.embed_model = EMBED_MODEL
    inner.embed.return_value = [0.25, 0.75]
    inner.embed_many.return_value = [[0.1, 0.2], [0.3, 0.4]]
    inner.embed_batch_job.return_value = [[0.5, 0.6]]

    facade = ServerEmbedOnlyProvider(inner)
    assert facade.name == "gemini"
    assert facade.embed_model == EMBED_MODEL
    assert facade.has_embed_capability() is True
    assert resolve_embed_identity(facade) == ("gemini", EMBED_MODEL)
    assert facade.embed("hello", task_type="RETRIEVAL_QUERY", title="T") == [0.25, 0.75]
    assert facade.embed_many(["a", "b"], task_type="RETRIEVAL_DOCUMENT", titles=["A", "B"]) == [[0.1, 0.2], [0.3, 0.4]]
    assert facade.embed_batch_job(["a"], task_type="RETRIEVAL_DOCUMENT") == [[0.5, 0.6]]

    doc = Document(id="d1", title="T", raw_text="body", source_type="text")
    for method_name, args in (
        ("extract", (doc, "")),
        ("summarize_search", ("q", "ctx")),
        ("summarize_document", (doc,)),
        ("judge_same_entity", (SimpleNamespace(),)),
        ("judge_relationship", (SimpleNamespace(),)),
        ("judge_document_merge", ([doc],)),
        ("render_detail", (doc,)),
        ("compose_presentation", (doc,)),
        ("classify_paper", (doc,)),
        ("classify_watch", (doc,)),
        ("research", ("q", "ctx")),
        ("judge_gate", ("q", "ctx", "rep")),
        ("select_followups", ("ctx", [])),
        ("client", ()),
    ):
        with pytest.raises(ProviderNotConfigured):
            getattr(facade, method_name)(*args)

    assert inner.extract.call_count == 0
    assert inner.summarize_search.call_count == 0
    with pytest.raises(AttributeError):
        setattr(facade, "usage_hooks", SimpleNamespace())


def test_server_embed_only_provider_wraps_mock_with_embed_many_fallback():
    facade = ServerEmbedOnlyProvider(MockProvider())
    assert facade.name == "mock"
    assert facade.has_embed_capability() is True
    assert resolve_embed_identity(facade) == ("mock", MOCK_EMBED_MODEL)
    vecs = facade.embed_many(["alpha", "beta"])
    assert len(vecs) == 2 and len(vecs[0]) == MockProvider.EMBED_DIM
    with pytest.raises(ProviderNotConfigured):
        facade.summarize_search("alpha", "ctx")


# --- 2. get_embed_provider policy matrix and strict C2 no-fallback ---


def test_get_embed_provider_tier_none_uses_server_key_without_llm_or_hooks(tmp_path: Path, fake_genai):
    root = _base_settings(tmp_path, provider="gemini", gemini_api_key=SERVER_KEY, environment="production")
    ctx = tier_context(2, settings=root, tier=ServerTier(provider="none", monthly_tokens=0))
    member_settings = settings_for_context(root, ctx)

    llm_prov = get_provider(member_settings)
    assert isinstance(llm_prov, UnavailableProvider)
    assert isinstance(llm_prov.error, ProviderNotConfigured)
    assert available_extraction_modes(member_settings, ctx=ctx) == ["client"]

    embed_prov = get_embed_provider(member_settings)
    assert isinstance(embed_prov, ServerEmbedOnlyProvider)
    assert embed_prov.name == "gemini"
    assert embed_prov.embed_model == EMBED_MODEL
    assert embed_prov.has_embed_capability() is True
    # Lazy instantiation: no genai.Client created until an embedding call runs.
    assert fake_genai.created == []

    vec = embed_prov.embed("hello world", task_type="RETRIEVAL_QUERY")
    assert vec == [1.0, 0.0, 0.0, 0.0]
    assert fake_genai.created == [SERVER_KEY]
    assert embed_prov._inner.credential_key == "server_embed"
    assert embed_prov._inner.usage_hooks is None

    # Member hooks must never attach to ServerEmbedOnlyProvider.
    attach_member_hooks(embed_prov, ctx, tmp_path / "auth.db")
    assert embed_prov._inner.usage_hooks is None

    with pytest.raises(ProviderNotConfigured):
        embed_prov.extract(Document(id="d", title="t", raw_text="x", source_type="text"), "")


def test_get_embed_provider_tier_with_zero_monthly_tokens_still_embeds(tmp_path: Path, fake_genai):
    root = _base_settings(tmp_path, provider="gemini", gemini_api_key=SERVER_KEY, environment="production")
    ctx = tier_context(2, settings=root, tier=ServerTier(provider="gemini", model="gemini-3.8-flash-low", monthly_tokens=0))
    member_settings = settings_for_context(root, ctx)

    embed_prov = get_embed_provider(member_settings)
    assert isinstance(embed_prov, ServerEmbedOnlyProvider)
    vec = embed_prov.embed("tier zero budget embed")
    assert vec == [1.0, 0.0, 0.0, 0.0]
    assert fake_genai.created == [SERVER_KEY]
    assert embed_prov._inner.usage_hooks is None


def test_get_embed_provider_byok_uses_personal_key_and_never_falls_back(tmp_path: Path, fake_genai):
    root = _base_settings(tmp_path, provider="gemini", gemini_api_key=SERVER_KEY, environment="production")
    ctx = ProviderContext(
        account_id=2,
        is_admin=False,
        source="byok",
        provider="gemini",
        model="gemini-3.1-flash-lite",
        embed_model=EMBED_MODEL,
        effort="medium",
        credential_key="byok:fp123456",
        api_key=MEMBER_KEY,
    )
    member_settings = settings_for_context(root, ctx)

    embed_prov = get_embed_provider(member_settings)
    assert isinstance(embed_prov, gp.GeminiProvider)
    assert embed_prov._api_key == MEMBER_KEY
    assert embed_prov.credential_key == "byok:fp123456"
    assert fake_genai.created == [MEMBER_KEY]
    assert SERVER_KEY not in fake_genai.created

    # Strict C2: runtime key rejection fails with ProviderKeyRejected, never falls back to SERVER_KEY.
    cast(Any, embed_prov.client).models.embed_content.side_effect = _HttpErr(403, f"API key not valid: {MEMBER_KEY}")
    with pytest.raises(ProviderKeyRejected) as exc_info:
        embed_prov.embed("hello")
    assert MEMBER_KEY not in str(exc_info.value)
    assert fake_genai.created == [MEMBER_KEY]


@pytest.mark.parametrize(
    "policy_err",
    [
        ProviderKeyRejected("registered key rejected", remedy="fix key"),
        ProviderNotAllowed("account suspended", remedy="wait"),
    ],
)
def test_get_embed_provider_strict_c2_propagates_provider_error(tmp_path: Path, fake_genai, policy_err: Exception):
    root = _base_settings(tmp_path, provider="gemini", gemini_api_key=SERVER_KEY, environment="production")
    ctx = tier_context(2, settings=root, tier=ServerTier(provider="none"))
    member_settings = settings_for_context(root, ctx)

    embed_prov = get_embed_provider(member_settings, provider_error=policy_err)
    assert isinstance(embed_prov, UnavailableProvider)
    with pytest.raises(type(policy_err)):
        embed_prov.embed("never fall back")
    assert fake_genai.created == []


def test_get_embed_provider_production_without_server_key_is_unavailable(tmp_path: Path):
    root = _base_settings(tmp_path, provider="gemini", gemini_api_key="", environment="production")
    ctx = tier_context(2, settings=root, tier=ServerTier(provider="none"))
    member_settings = settings_for_context(root, ctx)

    embed_prov = get_embed_provider(member_settings)
    assert isinstance(embed_prov, UnavailableProvider)
    assert isinstance(embed_prov.error, ProviderNotConfigured)
    with pytest.raises(ProviderNotConfigured):
        embed_prov.embed("text")


def test_get_embed_provider_dev_mock_without_server_key_uses_mock_facade(tmp_path: Path):
    root = _base_settings(tmp_path, provider="mock", gemini_api_key="", environment="development")
    ctx = tier_context(2, settings=root, tier=ServerTier(provider="none"))
    member_settings = settings_for_context(root, ctx)

    embed_prov = get_embed_provider(member_settings)
    assert isinstance(embed_prov, ServerEmbedOnlyProvider)
    assert embed_prov.name == "mock"
    assert len(embed_prov.embed("dev mock text")) == MockProvider.EMBED_DIM
    with pytest.raises(ProviderNotConfigured):
        embed_prov.summarize_search("q", "ctx")


def test_get_embed_provider_admin_uses_admin_embed_slot(tmp_path: Path, fake_genai):
    root = _base_settings(tmp_path, provider="gemini", gemini_api_key=SERVER_KEY, environment="production")
    admin_s = settings_for_context(root, admin_context(root))
    embed_prov = get_embed_provider(admin_s)
    assert isinstance(embed_prov, gp.GeminiProvider)
    assert embed_prov.credential_key == "admin"
    assert fake_genai.created == [SERVER_KEY]


# --- 3. GeminiProvider._prepare_batch_contents v1_param title fix & v2_prompt preservation ---


def _make_gemini_for_embed(model: str = "gemini-embedding-001", *, min_interval: float = 0.0, max_retries: int = 2) -> gp.GeminiProvider:
    p = gp.GeminiProvider.__new__(gp.GeminiProvider)
    p.model = "gemini-3.1-flash-lite"
    p.embed_model = model
    p.min_interval = min_interval
    p.embed_min_interval = min(min_interval, gp.GEMINI_EMBED_MIN_INTERVAL)
    p.max_retries = max_retries
    p.credential_key = "test_embed_cred"
    p.client = MagicMock()
    p.settings = SimpleNamespace(embed_char_budget=gp.GEMINI_EMBED_V1_CHAR_BUDGET, embed_task_type="RETRIEVAL_DOCUMENT")
    return p


def test_prepare_batch_contents_v1_param_omits_title_for_distinct_titles():
    p = _make_gemini_for_embed("gemini-embedding-001")
    target_model, prompt_fmt, dim, contents, config = p._prepare_batch_contents(
        ["Entity A: frame text", "Entity B: frame text"],
        task_type="RETRIEVAL_DOCUMENT",
        titles=["Entity A", "Entity B"],
    )
    assert target_model == "gemini-embedding-001"
    assert prompt_fmt == "v1_param"
    assert dim == gp.GEMINI_EMBED_DEFAULT_DIM
    assert len(contents) == 2
    assert config.task_type == "RETRIEVAL_DOCUMENT"
    assert config.title is None

    # Mixed None + title also omits shared title.
    _, _, _, _, config_mixed = p._prepare_batch_contents(
        ["Entity A: frame", "Entity B: frame"],
        task_type="RETRIEVAL_DOCUMENT",
        titles=["Entity A", None],
    )
    assert config_mixed.title is None

    # Single-item batch or identical titles keeps title.
    _, _, _, _, config_single = p._prepare_batch_contents(
        ["Entity A: frame"],
        task_type="RETRIEVAL_DOCUMENT",
        titles=["Entity A"],
    )
    assert config_single.title == "Entity A"

    _, _, _, _, config_same = p._prepare_batch_contents(
        ["Chunk 1", "Chunk 2"],
        task_type="RETRIEVAL_DOCUMENT",
        titles=["Shared Doc", "Shared Doc"],
    )
    assert config_same.title == "Shared Doc"


def test_prepare_batch_contents_v2_prompt_keeps_per_item_titles():
    p = _make_gemini_for_embed("gemini-embedding-2")
    target_model, prompt_fmt, dim, contents, config = p._prepare_batch_contents(
        ["alpha body", "beta body"],
        task_type="RETRIEVAL_DOCUMENT",
        titles=["Alpha Title", "Beta Title"],
    )
    assert target_model == "gemini-embedding-2"
    assert prompt_fmt == "v2_prompt"
    assert dim == gp.GEMINI_EMBED_DEFAULT_DIM
    assert contents[0].parts[0].text == "title: Alpha Title | text: alpha body"
    assert contents[1].parts[0].text == "title: Beta Title | text: beta body"
    assert getattr(config, "title", None) is None


# --- 4. Separate embedding throttle bucket from 4s LLM throttle ---


def test_embed_throttle_is_isolated_from_llm_lock_and_4s_interval(monkeypatch: pytest.MonkeyPatch):
    p = _make_gemini_for_embed("gemini-embedding-001", min_interval=4.0, max_retries=1)
    p.credential_key = "byok:throttle_sep"
    cast(Any, p.client).models.embed_content.return_value = SimpleNamespace(embeddings=[SimpleNamespace(values=[0.5, 0.5])])

    llm_state = gp._call_state("byok:throttle_sep")
    embed_state = gp._call_state("byok:throttle_sep:embed")
    embed_state.last[0] = 0.0

    # Hold the LLM throttle lock and stamp recent LLM call time; embed must NOT block or sleep 4s.
    sleeps: list[float] = []
    monkeypatch.setattr(gp._time, "sleep", lambda sec: sleeps.append(sec))

    with llm_state.lock:
        llm_state.last[0] = time.monotonic()
        done = threading.Event()
        out: list[list[float]] = []

        def _run():
            out.append(p.embed("first"))
            out.append(p.embed("second"))
            done.set()

        t = threading.Thread(target=_run)
        t.start()
        assert done.wait(2.0), "embed() blocked on LLM throttle lock"
        t.join(2.0)

    assert len(out) == 2
    assert all(s <= gp.GEMINI_EMBED_MIN_INTERVAL + 0.05 for s in sleeps)


def test_embed_many_retains_429_exponential_backoff_retry(monkeypatch: pytest.MonkeyPatch):
    p = _make_gemini_for_embed("gemini-embedding-001", min_interval=0.0, max_retries=2)
    p.credential_key = "server_embed_retry"
    sleeps: list[float] = []
    monkeypatch.setattr(gp._time, "sleep", lambda sec: sleeps.append(sec))

    attempts = {"n": 0}

    def _flaky_embed(**_kwargs):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise _HttpErr(429, "429 rate limit")
        return SimpleNamespace(embeddings=[SimpleNamespace(values=[1.0, 0.0]), SimpleNamespace(values=[0.0, 1.0])])

    cast(Any, p.client).models.embed_content.side_effect = _flaky_embed
    vecs = p.embed_many(["a", "b"], titles=["A", "B"])
    assert attempts["n"] == 2
    assert len(vecs) == 2
    assert sleeps == [3.0]


# --- 5. IngestService, IngestServicePool, and retrieval.query.search integration ---


def test_tier_none_member_hybrid_search_uses_server_embed_without_llm_summary(tmp_path: Path, fake_genai):
    world = _make_world(tmp_path, gemini_key=SERVER_KEY, environment="production")
    conn = dbm.connect(world.db_file)
    try:
        ent = Entity(id="ent_vec_only", type="Concept", name="Quantum Lattice", observations=["topological invariants"])
        dbm.upsert_entity(conn, ent, kb_id=20)
        vstore = VectorStore(conn, "brute", kb_id=20)
        vstore.put(ent.id, [1.0, 0.0, 0.0, 0.0], EMBED_MODEL, kb_id=20, embed_provider="gemini")
        conn.commit()
    finally:
        conn.close()

    kb_settings = KnowledgeBaseManager(world.settings).get_settings_for_kb(20, world.settings)
    svc = IngestService(kb_settings, kb_id=20)

    assert svc.provider_context.source == "none"
    assert isinstance(svc.provider, UnavailableProvider)
    assert isinstance(svc.embed_provider, ServerEmbedOnlyProvider)
    assert svc.available_extraction_modes() == ["client"]

    # Query does not match FTS tokens of "Quantum Lattice", so it can only match via vector embedding.
    res = svc.search("nonmatching_fts_token_xyz", mode="hybrid", summarize=True)
    assert any(h.entity.id == "ent_vec_only" and "vec" in h.via for h in res.hits)
    assert res.answer is None
    assert fake_genai.created == [SERVER_KEY]
    # Zero LLM interactions calls were made with the server key.
    assert all(inst.interactions.create.call_count == 0 for inst in fake_genai.instances)


def test_rejected_byok_member_never_uses_server_key_for_embed_or_search(tmp_path: Path, fake_genai):
    world = _make_world(tmp_path, gemini_key=SERVER_KEY, environment="production")
    auth = auth_db.connect_auth_db(world.auth_file)
    try:
        provider_keys.put_key(auth, account_id=2, provider="gemini", api_key=MEMBER_KEY, status="rejected")
    finally:
        auth.close()

    conn = dbm.connect(world.db_file)
    try:
        dbm.upsert_entity(conn, Entity(id="ent_fts", type="Concept", name="AlphaNote", observations=["alpha observation"]), kb_id=20)
        conn.commit()
    finally:
        conn.close()

    kb_settings = KnowledgeBaseManager(world.settings).get_settings_for_kb(20, world.settings)
    svc = IngestService(kb_settings, kb_id=20)

    assert isinstance(svc.provider_error, ProviderKeyRejected)
    assert isinstance(svc.provider, UnavailableProvider)
    assert isinstance(svc.embed_provider, UnavailableProvider)
    with pytest.raises(ProviderKeyRejected):
        svc.embed_provider.embed("blocked by C2")

    res = svc.search("AlphaNote", mode="hybrid", summarize=True)
    assert any(h.entity.id == "ent_fts" and h.via == ["fts"] for h in res.hits)
    assert res.answer is None
    assert fake_genai.created == []


def test_pool_caches_and_clears_member_embed_provider_and_byok_hooks(tmp_path: Path, fake_genai):
    world = _make_world(tmp_path, gemini_key=SERVER_KEY, environment="production")
    auth = auth_db.connect_auth_db(world.auth_file)
    try:
        provider_keys.put_key(auth, account_id=2, provider="gemini", api_key=MEMBER_KEY, status="active")
    finally:
        auth.close()

    pool = IngestServicePool(world.settings, theme_manager=KnowledgeBaseManager(world.settings))
    svc = pool.get_service(20)
    assert svc.provider_context.source == "byok"
    assert isinstance(svc.embed_provider, gp.GeminiProvider)
    assert svc.embed_provider._api_key == MEMBER_KEY
    assert svc.embed_provider.usage_hooks is not None
    assert SERVER_KEY not in fake_genai.created

    pool.clear()
    svc2 = pool.get_service(20)
    assert svc2.embed_provider is not svc.embed_provider


def test_retrieval_search_separates_embed_provider_from_summarize_provider():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    dbm.init_db(conn)
    ent = Entity(id="e1", type="Tool", name="VectorOnlyTool", observations=["completely orthogonal text"])
    dbm.upsert_entity(conn, ent)
    vstore = VectorStore(conn, "brute")
    vstore.put(ent.id, [1.0, 0.0, 0.0, 0.0], EMBED_MODEL, embed_provider="gemini")

    calls = {"llm_embed": 0, "llm_sum": 0, "ep_embed": 0}

    class LlmOnly:
        name = "gemini"

        def embed(self, _text, **_kw):
            calls["llm_embed"] += 1
            raise AssertionError("search must use embed_provider for embedding")

        def summarize_search(self, query, context, **_kw):
            calls["llm_sum"] += 1
            return f"sum:{query}"

    class EmbedOnly:
        name = "gemini"
        embed_model = EMBED_MODEL

        def embed(self, _text, **_kw):
            calls["ep_embed"] += 1
            return [1.0, 0.0, 0.0, 0.0]

    res = retrieval_search(conn, vstore, LlmOnly(), "unmatched_fts_query", summarize=True, embed_provider=EmbedOnly())
    assert calls == {"llm_embed": 0, "llm_sum": 1, "ep_embed": 1}
    assert any(h.entity.id == "e1" and "vec" in h.via for h in res.hits)
    assert res.answer == "sum:unmatched_fts_query"


# --- 6. describe_account_providers embed_source and embed_available ---


def test_describe_account_providers_reports_embed_source_and_availability(tmp_path: Path):
    world_with_key = _make_world(tmp_path / "with_key", gemini_key=SERVER_KEY, environment="production")
    world_no_key = _make_world(tmp_path / "no_key", gemini_key="", environment="production")

    # Member with server_tier="none" + server key configured.
    v_none_ok = describe_account_providers(world_with_key.settings, account_id=2)
    assert v_none_ok["source"] == "none"
    assert v_none_ok["embed_source"] == "server"
    assert v_none_ok["embed_available"] is True
    assert v_none_ok["extraction_modes"] == ["client"]

    # Member with server_tier="none" + NO server key configured.
    v_none_unavail = describe_account_providers(world_no_key.settings, account_id=2)
    assert v_none_unavail["source"] == "none"
    assert v_none_unavail["embed_source"] == "unavailable"
    assert v_none_unavail["embed_available"] is False
    assert v_none_unavail["extraction_modes"] == ["client"]

    # Suspended account: blocked even when server key is configured.
    v_blocked = describe_account_providers(world_with_key.settings, account_id=3)
    assert v_blocked["source"] == "blocked"
    assert v_blocked["embed_source"] == "blocked"
    assert v_blocked["embed_available"] is False

    # Server tier configured + server key set.
    conn = dbm.connect(world_with_key.db_file)
    try:
        server_tier.save_server_tier(conn, ServerTier(provider="gemini", model="gemini-3.8-flash-low"), updated_by=1)
    finally:
        conn.close()
    v_tier = describe_account_providers(world_with_key.settings, account_id=2)
    assert v_tier["source"] == "tier"
    assert v_tier["embed_source"] == "server"
    assert v_tier["embed_available"] is True

    # Active BYOK key: uses personal key even when server key is missing.
    auth_nk = auth_db.connect_auth_db(world_no_key.auth_file)
    try:
        provider_keys.put_key(auth_nk, account_id=2, provider="gemini", api_key=MEMBER_KEY, status="active")
    finally:
        auth_nk.close()
    v_byok = describe_account_providers(world_no_key.settings, account_id=2)
    assert v_byok["source"] == "byok"
    assert v_byok["embed_source"] == "byok"
    assert v_byok["embed_available"] is True

    # Rejected BYOK key: strict C2, embed_source="key_problem" and embed_available=False even with server key set.
    auth_wk = auth_db.connect_auth_db(world_with_key.auth_file)
    try:
        provider_keys.put_key(auth_wk, account_id=2, provider="gemini", api_key=MEMBER_KEY, status="rejected")
    finally:
        auth_wk.close()
    v_prob = describe_account_providers(world_with_key.settings, account_id=2)
    assert v_prob["source"] == "key_problem"
    assert v_prob["embed_source"] == "key_problem"
    assert v_prob["embed_available"] is False

    # Admin without personal key: follows server key availability.
    v_admin_ok = describe_account_providers(world_with_key.settings, account_id=1)
    assert v_admin_ok["source"] == "server"
    assert v_admin_ok["embed_source"] == "server"
    assert v_admin_ok["embed_available"] is True

    v_admin_nk = describe_account_providers(world_no_key.settings, account_id=1)
    assert v_admin_nk["source"] == "server"
    assert v_admin_nk["embed_source"] == "unavailable"
    assert v_admin_nk["embed_available"] is False


def test_describe_account_providers_dev_mock_matches_embed_provider_and_keeps_c2(tmp_path: Path):
    world_mock = _make_world(tmp_path / "dev_mock", gemini_key="", environment="development", provider="mock")

    # Dev/mock server without GEMINI_API_KEY: admin and tier="none" member both receive mock server embedding.
    v_admin = describe_account_providers(world_mock.settings, account_id=1)
    assert v_admin["source"] == "server"
    assert v_admin["embed_source"] == "server"
    assert v_admin["embed_available"] is True

    v_member = describe_account_providers(world_mock.settings, account_id=2)
    assert v_member["source"] == "none"
    assert v_member["embed_source"] == "server"
    assert v_member["embed_available"] is True
    assert v_member["extraction_modes"] == ["client"]

    # Strict C2 still holds in dev/mock for suspended accounts and rejected personal keys.
    v_blocked = describe_account_providers(world_mock.settings, account_id=3)
    assert v_blocked["source"] == "blocked"
    assert v_blocked["embed_source"] == "blocked"
    assert v_blocked["embed_available"] is False

    auth = auth_db.connect_auth_db(world_mock.auth_file)
    try:
        provider_keys.put_key(auth, account_id=2, provider="gemini", api_key=MEMBER_KEY, status="rejected")
    finally:
        auth.close()
    v_prob = describe_account_providers(world_mock.settings, account_id=2)
    assert v_prob["source"] == "key_problem"
    assert v_prob["embed_source"] == "key_problem"
    assert v_prob["embed_available"] is False


def test_get_embed_provider_and_admin_service_tolerate_one_arg_get_provider_monkeypatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import claire.extract.provider as provider_mod
    import claire.ingest.service as service_mod

    world = _make_world(tmp_path / "one_arg_patch", gemini_key="", environment="development", provider="mock")
    sentinel = MockProvider()
    calls: list[object] = []

    def _one_arg_get_provider(s):
        calls.append(s)
        return sentinel

    monkeypatch.setattr(provider_mod, "get_provider", _one_arg_get_provider)
    monkeypatch.setattr(service_mod, "get_provider", _one_arg_get_provider)

    admin_s = settings_for_context(world.settings, admin_context(world.settings))
    assert get_embed_provider(admin_s) is sentinel
    assert len(calls) == 1

    calls.clear()
    svc = IngestService(world.settings, kb_id=0, account_id=1)
    assert svc.provider is sentinel
    assert svc.embed_provider is sentinel
    assert len(calls) == 1

