"""Unit and integration tests for client extraction embed policy, preflight, batched embed_many, sliding leases, extractor template, and temporal search embed_provider passthrough."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from claire.accounts.provider_policy import ProviderBudgetExceeded, ProviderKeyRejected, ProviderNotAllowed, ProviderNotConfigured
from claire.api import server
from claire.api.v1.schemas import ExtractionClaimRequest, ExtractionRenewRequest
from claire.core.config import Settings
from claire.extract import provider as provider_mod
from claire.extract.provider import MockProvider, UnavailableProvider
from claire.ingest import client_extraction as ce
from claire.ontology.base import Entity
from claire.store import accounts as accounts_store
from claire.store import auth_db
from claire.store import db as dbm
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.vectors import ensure_embedding_space


ORIGIN = "http://127.0.0.1:8765"


def _make_settings(tmp_path: Path, *, provider: str = "mock", environment: str = "development", gemini_api_key: str = "") -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        _env_file=None,
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PROVIDER=provider,
        CLAIRE_ENVIRONMENT=environment,
        CLAIRE_FQDN=ORIGIN,
        GEMINI_API_KEY=gemini_api_key,
    )


def _setup_world(tmp_path: Path, *, provider: str = "mock", environment: str = "development") -> SimpleNamespace:
    settings = _make_settings(tmp_path, provider=provider, environment=environment)
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        acc = accounts_store.AccountStore(conn)
        acc.complete_setup(1, username="admin_ce", display_name="Admin")
        acc.set_setting("mode", "network", updated_by=1)
        alice = acc.create_member(username="alice_ce", display_name="Alice")
        conn.commit()
    finally:
        conn.close()
    auth = auth_db.connect_auth_db(auth_db.auth_db_path(settings.data_dir))
    try:
        auth_db.set_password(auth, 1, "CorrectHorseBattery!1", username="admin_ce")
        auth_db.set_password(auth, alice.id, "CorrectHorseBattery!2", username="alice_ce")
    finally:
        auth.close()
    km = KnowledgeBaseManager(settings)
    alice_kb = km.define_kb("Alice Personal KB", account_id=alice.id, is_personal=True)
    return SimpleNamespace(settings=settings, alice=alice, alice_kb=alice_kb)


def _valid_payload(*, entities: list[dict] | None = None, relations: list[dict] | None = None, model: str | None = "claude-sonnet-4-6") -> dict:
    default_entities = entities if entities is not None else [
        {"name": "OpenAI", "type": "Org", "worldview": "real", "aliases": [], "observations": ["Published reasoning architecture"]},
        {"name": "ReasoningEngine", "type": "Concept", "worldview": "real", "aliases": [], "observations": ["Supports structured outputs"]},
    ]
    default_relations = relations if relations is not None else [
        {"source": "OpenAI", "target": "ReasoningEngine", "type": "uses", "worldview": "real"},
    ]
    body: dict = {
        "schema_version": ce.CLIENT_EXTRACTION_SCHEMA_VERSION,
        "summary": "OpenAI가 추론 모델 아키텍처와 구조화 출력 기능을 공개했다.",
        "detail": "= 추론 모델 분석\n\n== 핵심 구조\n\nOpenAI는 *추론 파이프라인* 과 _구조화 출력_ 을 공개했다.\n",
        "key_claims": ["OpenAI introduced a structured reasoning pipeline."],
        "entities": default_entities,
        "relations": default_relations,
    }
    if model is not None:
        body["model"] = model
    return body


class _SpyBatchEmbedProvider:
    """Stub embed provider recording embed_many / embed calls with zero external network I/O."""

    name = "mock"
    embed_model = "embed-mock"

    def __init__(self, *, dim: int = 64, fail_mismatch: bool = False, fail_empty_vec: bool = False, on_embed: object = None) -> None:
        self.dim = dim
        self.fail_mismatch = fail_mismatch
        self.fail_empty_vec = fail_empty_vec
        self.on_embed = on_embed
        self.batch_calls: list[dict] = []
        self.single_calls: list[dict] = []

    def has_embed_capability(self) -> bool:
        return True

    def embed(self, text: str, *, task_type: str | None = None, title: str | None = None, model: str | None = None, output_dimensionality: int | None = None) -> list[float]:
        self.single_calls.append({"text": text, "task_type": task_type, "title": title, "model": model, "dim": output_dimensionality})
        if callable(self.on_embed):
            self.on_embed()
        d = output_dimensionality or self.dim
        return [0.25] * d

    def embed_many(self, items: list[str], *, task_type: str | None = None, titles: list[str | None] | None = None, model: str | None = None, output_dimensionality: int | None = None) -> list[list[float]]:
        self.batch_calls.append({"count": len(items), "items": list(items), "titles": list(titles) if titles is not None else None, "task_type": task_type, "model": model, "dim": output_dimensionality})
        if callable(self.on_embed):
            self.on_embed()
        if self.fail_mismatch:
            return [[0.1] * (output_dimensionality or self.dim)] * max(0, len(items) - 1)
        if self.fail_empty_vec:
            return [[] for _ in items]
        d = output_dimensionality or self.dim
        out: list[list[float]] = []
        for item in items:
            digest = hashlib.sha256(item.encode("utf-8", "ignore")).digest()
            vec = [((digest[j % len(digest)] / 127.5) - 1.0) for j in range(d)]
            out.append(vec)
        return out


def test_select_embed_provider_prefers_embed_provider_and_enforces_c2_no_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    prod_settings = _make_settings(tmp_path, provider="gemini", environment="production", gemini_api_key="")
    server_embed = _SpyBatchEmbedProvider()

    # 1. Prefer theme_svc.embed_provider even when theme_svc.provider is UnavailableProvider(ProviderNotConfigured).
    svc_with_embed = SimpleNamespace(
        provider=UnavailableProvider("tier none", error=ProviderNotConfigured("no llm key")),
        embed_provider=server_embed,
    )
    assert ce._select_embed_provider(svc_with_embed, prod_settings, kb_settings=prod_settings) is server_embed
    assert ce.check_embed_provider_ready(theme_svc=svc_with_embed, kb_settings=prod_settings, root_settings=prod_settings) is server_embed
    assert server_embed.batch_calls == [] and server_embed.single_calls == []

    # 2. When theme_svc lacks embed_provider and provider is ProviderNotConfigured, delegate to get_embed_provider(kb_settings).
    get_embed_calls: list[object] = []

    def _fake_get_embed_provider(settings_arg, **_kw):
        get_embed_calls.append(settings_arg)
        return server_embed

    monkeypatch.setattr(provider_mod, "get_embed_provider", _fake_get_embed_provider, raising=False)
    svc_legacy_none = SimpleNamespace(provider=UnavailableProvider("tier none", error=ProviderNotConfigured("no llm key")))
    assert ce._select_embed_provider(svc_legacy_none, prod_settings, kb_settings=prod_settings) is server_embed
    assert get_embed_calls == [prod_settings]

    # 3. Strict C2 no-fallback: ProviderKeyRejected, ProviderBudgetExceeded, ProviderNotAllowed must NEVER fall back to get_embed_provider or MockProvider.
    mock_root = MockProvider()
    for policy_exc in (
        ProviderKeyRejected("key invalid", remedy="rotate key"),
        ProviderBudgetExceeded("budget exceeded", remedy="wait"),
        ProviderNotAllowed("provider blocked", remedy="ask admin"),
    ):
        get_embed_calls.clear()
        rejected_svc = SimpleNamespace(
            provider=UnavailableProvider("blocked", error=policy_exc),
            embed_provider=UnavailableProvider("blocked", error=policy_exc),
        )
        with pytest.raises(type(policy_exc)):
            ce._select_embed_provider(rejected_svc, prod_settings, kb_settings=prod_settings, root_provider=mock_root)
        with pytest.raises(ce.ClientExtractionError) as ce_err:
            ce.check_embed_provider_ready(theme_svc=rejected_svc, kb_settings=prod_settings, root_settings=prod_settings, root_provider=mock_root)
        assert ce_err.value.status_code == 403
        assert ce_err.value.code == policy_exc.code
        assert get_embed_calls == []

    # 4. Also fail closed if embed_provider is absent and theme_svc.provider has a C2 error.
    rejected_legacy = SimpleNamespace(provider=UnavailableProvider("rejected", error=ProviderKeyRejected("bad byok")))
    with pytest.raises(ce.ClientExtractionError) as legacy_err:
        ce.check_embed_provider_ready(theme_svc=rejected_legacy, kb_settings=prod_settings, root_settings=prod_settings, root_provider=mock_root)
    assert legacy_err.value.status_code == 403 and legacy_err.value.code == "provider_key_rejected"


def test_fail_fast_embed_preflight_on_claim_and_dry_run_submit(tmp_path: Path) -> None:
    world = _setup_world(tmp_path)
    prod_settings = _make_settings(tmp_path / "prod", provider="gemini", environment="production", gemini_api_key="")
    conn = dbm.connect_existing(world.settings.db_file)
    try:
        staged = ce.stage_source(conn, kb_id=world.alice_kb.id, account_id=world.alice.id, url_or_text="OpenAI developed ReasoningEngine.", title="Preflight Doc", settings=world.settings)
        doc_id = staged["document_id"]

        # Claim fails fast on missing server key (503 provider_not_configured) without acquiring lease.
        unconfigured_svc = SimpleNamespace(
            provider=UnavailableProvider("no key", error=ProviderNotConfigured("no key configured")),
            embed_provider=UnavailableProvider("no key", error=ProviderNotConfigured("no key configured")),
        )
        with pytest.raises(ce.ClientExtractionError) as claim_unconf:
            ce.claim_staged_source(conn, kb_id=world.alice_kb.id, account_id=world.alice.id, document_id=doc_id, theme_svc=unconfigured_svc, kb_settings=prod_settings, root_settings=prod_settings)
        assert claim_unconf.value.status_code == 503 and claim_unconf.value.code == "provider_not_configured"
        unconf_row = dbm.get_document_row(conn, doc_id, kb_id=world.alice_kb.id)
        assert unconf_row is not None
        assert unconf_row["claim_token"] is None

        # Claim fails fast on rejected BYOK key (403 provider_key_rejected) without acquiring lease.
        rejected_svc = SimpleNamespace(
            provider=UnavailableProvider("rejected", error=ProviderKeyRejected("key rejected")),
            embed_provider=UnavailableProvider("rejected", error=ProviderKeyRejected("key rejected")),
        )
        with pytest.raises(ce.ClientExtractionError) as claim_rej:
            ce.claim_staged_source(conn, kb_id=world.alice_kb.id, account_id=world.alice.id, document_id=doc_id, theme_svc=rejected_svc, kb_settings=world.settings, root_settings=world.settings)
        assert claim_rej.value.status_code == 403 and claim_rej.value.code == "provider_key_rejected"
        rej_row = dbm.get_document_row(conn, doc_id, kb_id=world.alice_kb.id)
        assert rej_row is not None
        assert rej_row["claim_token"] is None

        # Acquire claim with a ready embed provider (zero embed API calls).
        ready_embed = _SpyBatchEmbedProvider()
        ready_svc = SimpleNamespace(provider=UnavailableProvider("tier none", error=ProviderNotConfigured("llm off")), embed_provider=ready_embed)
        claim = ce.claim_staged_source(conn, kb_id=world.alice_kb.id, account_id=world.alice.id, document_id=doc_id, theme_svc=ready_svc, kb_settings=prod_settings, root_settings=prod_settings)
        assert claim["claim_token"]
        assert ready_embed.batch_calls == [] and ready_embed.single_calls == []
    finally:
        conn.close()

    # dry_run=True fails fast when provider becomes unconfigured or rejected before commit.
    with pytest.raises(ce.ClientExtractionError) as dry_unconf:
        ce.submit_client_extraction(
            world.settings.db_file,
            kb_id=world.alice_kb.id,
            account_id=world.alice.id,
            document_id=doc_id,
            claim_token=claim["claim_token"],
            expected_content_hash=claim["content_hash"],
            payload=_valid_payload(),
            dry_run=True,
            theme_svc=unconfigured_svc,
            kb_settings=prod_settings,
            root_settings=prod_settings,
        )
    assert dry_unconf.value.status_code == 503 and dry_unconf.value.code == "provider_not_configured"

    with pytest.raises(ce.ClientExtractionError) as dry_rej:
        ce.submit_client_extraction(
            world.settings.db_file,
            kb_id=world.alice_kb.id,
            account_id=world.alice.id,
            document_id=doc_id,
            claim_token=claim["claim_token"],
            expected_content_hash=claim["content_hash"],
            payload=_valid_payload(),
            dry_run=True,
            theme_svc=rejected_svc,
            kb_settings=world.settings,
            root_settings=world.settings,
        )
    assert dry_rej.value.status_code == 403 and dry_rej.value.code == "provider_key_rejected"

    # PP3 (owner decision PO8): the dry run runs the store of the commit, thus it embeds the payload frames (one batch call); the commit of the same frames gets them from the dry-run cache and makes no call.
    dry_ok = ce.submit_client_extraction(
        world.settings.db_file,
        kb_id=world.alice_kb.id,
        account_id=world.alice.id,
        document_id=doc_id,
        claim_token=claim["claim_token"],
        expected_content_hash=claim["content_hash"],
        payload=_valid_payload(),
        dry_run=True,
        theme_svc=ready_svc,
        kb_settings=prod_settings,
        root_settings=prod_settings,
    )
    assert dry_ok["ok"] is True and dry_ok["dry_run"] is True and dry_ok["committed"] is False
    assert [call["titles"] for call in ready_embed.batch_calls] == [["OpenAI", "ReasoningEngine"]] and ready_embed.single_calls == []
    committed = ce.submit_client_extraction(
        world.settings.db_file,
        kb_id=world.alice_kb.id,
        account_id=world.alice.id,
        document_id=doc_id,
        claim_token=claim["claim_token"],
        expected_content_hash=claim["content_hash"],
        payload=_valid_payload(),
        theme_svc=ready_svc,
        kb_settings=prod_settings,
        root_settings=prod_settings,
    )
    assert committed["ok"] is True and committed["committed"] is True
    assert len(ready_embed.batch_calls) == 1 and ready_embed.single_calls == []


def test_precompute_entity_embeddings_batches_embed_many_for_active_and_shadow_spaces(tmp_path: Path) -> None:
    world = _setup_world(tmp_path)
    conn = dbm.connect_existing(world.settings.db_file)
    try:
        ensure_embedding_space(conn, space_id="mock:embed-mock:64", provider="mock", model="embed-mock", dim=64, status="active")
        ensure_embedding_space(conn, space_id="mock:embed-shadow:64", provider="mock", model="embed-shadow", dim=64, status="shadow")
        conn.execute("UPDATE knowledge_bases SET active_space_id='mock:embed-mock:64', target_space_id='mock:embed-shadow:64' WHERE id=?", (world.alice_kb.id,))
        conn.commit()
        staged = ce.stage_source(conn, kb_id=world.alice_kb.id, account_id=world.alice.id, url_or_text="Batch embedding benchmark across 70 entities.", title="Batch Embed Doc", settings=world.settings)
        doc_id = staged["document_id"]
        claim = ce.claim_staged_source(conn, kb_id=world.alice_kb.id, account_id=world.alice.id, document_id=doc_id, client_id="claude-agent")
    finally:
        conn.close()

    many_entities = [{"name": f"BatchConcept{i:03d}", "type": "Concept", "worldview": "real", "aliases": [], "observations": [f"Observation {i}"]} for i in range(70)]
    payload = _valid_payload(entities=many_entities, relations=[])

    # 1. Count mismatch in embed_many fails with 503 embedding_failed and writes nothing.
    mismatch_prov = _SpyBatchEmbedProvider(fail_mismatch=True)
    with pytest.raises(ce.ClientExtractionError) as exc_mm:
        ce.submit_client_extraction(
            world.settings.db_file,
            kb_id=world.alice_kb.id,
            account_id=world.alice.id,
            document_id=doc_id,
            claim_token=claim["claim_token"],
            expected_content_hash=claim["content_hash"],
            payload=payload,
            theme_svc=SimpleNamespace(embed_provider=mismatch_prov),
            kb_settings=world.settings,
            root_settings=world.settings,
        )
    assert exc_mm.value.status_code == 503 and exc_mm.value.code == "embedding_failed"

    # 2. Empty vector in embed_many fails with 503 embedding_failed and writes nothing.
    empty_prov = _SpyBatchEmbedProvider(fail_empty_vec=True)
    with pytest.raises(ce.ClientExtractionError) as exc_empty:
        ce.submit_client_extraction(
            world.settings.db_file,
            kb_id=world.alice_kb.id,
            account_id=world.alice.id,
            document_id=doc_id,
            claim_token=claim["claim_token"],
            expected_content_hash=claim["content_hash"],
            payload=payload,
            theme_svc=SimpleNamespace(embed_provider=empty_prov),
            kb_settings=world.settings,
            root_settings=world.settings,
        )
    assert exc_empty.value.status_code == 503 and exc_empty.value.code == "embedding_failed"

    # 3. Happy path: 70 entities chunked as 64 + 6 for active space and 64 + 6 for shadow space (4 embed_many calls, 0 single embed calls).
    spy_prov = _SpyBatchEmbedProvider()
    res = ce.submit_client_extraction(
        world.settings.db_file,
        kb_id=world.alice_kb.id,
        account_id=world.alice.id,
        document_id=doc_id,
        claim_token=claim["claim_token"],
        expected_content_hash=claim["content_hash"],
        payload=payload,
        theme_svc=SimpleNamespace(embed_provider=spy_prov),
        kb_settings=world.settings,
        root_settings=world.settings,
    )
    assert res["ok"] is True and res["committed"] is True and res["entities_created"] == 70
    assert spy_prov.single_calls == []
    assert [c["count"] for c in spy_prov.batch_calls] == [64, 6, 64, 6]
    assert spy_prov.batch_calls[0]["task_type"] == "RETRIEVAL_DOCUMENT"
    assert spy_prov.batch_calls[0]["titles"][0] == "BatchConcept000"
    assert spy_prov.batch_calls[2]["model"] == "embed-shadow" and spy_prov.batch_calls[2]["dim"] == 64

    verify_conn = dbm.connect_existing(world.settings.db_file, readonly=True)
    try:
        assert verify_conn.execute("SELECT COUNT(DISTINCT owner_id) FROM embeddings WHERE kb_id=? AND space_id='mock:embed-mock:64'", (world.alice_kb.id,)).fetchone()[0] == 70
        assert verify_conn.execute("SELECT COUNT(DISTINCT owner_id) FROM embeddings WHERE kb_id=? AND space_id='mock:embed-shadow:64'", (world.alice_kb.id,)).fetchone()[0] == 70
    finally:
        verify_conn.close()


def test_default_ttl_600_sliding_leases_and_precommit_renewal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert dbm.DEFAULT_STAGED_CLAIM_TTL_SECONDS == 600.0
    assert ExtractionClaimRequest().lease_seconds == 600.0
    assert ExtractionRenewRequest(claim_token="tok").lease_seconds == 600.0

    world = _setup_world(tmp_path)
    conn = dbm.connect_existing(world.settings.db_file)
    try:
        staged = ce.stage_source(conn, kb_id=world.alice_kb.id, account_id=world.alice.id, url_or_text="OpenAI developed ReasoningEngine.", title="Sliding Lease Doc", settings=world.settings)
        doc_id = staged["document_id"]
        t0 = 10000.0
        claim = ce.claim_staged_source(conn, kb_id=world.alice_kb.id, account_id=world.alice.id, document_id=doc_id, client_id="claude-agent", now=t0)
        token = claim["claim_token"]
        chash = claim["content_hash"]
        assert claim["lease_expires_at"] == pytest.approx(t0 + 600.0)
    finally:
        conn.close()

    # 1. Reading via a readonly SQLite connection slides lease_expires_at forward and persists to DB.
    ro_conn = dbm.connect_existing(world.settings.db_file, readonly=True)
    try:
        read_res = ce.get_staged_source(ro_conn, kb_id=world.alice_kb.id, account_id=world.alice.id, document_id=doc_id, claim_token=token, now=t0 + 120.0)
        assert read_res["lease_expires_at"] == pytest.approx(t0 + 720.0)
    finally:
        ro_conn.close()

    check_conn = dbm.connect_existing(world.settings.db_file, readonly=True)
    try:
        checked_row = dbm.get_document_row(check_conn, doc_id, kb_id=world.alice_kb.id)
        assert checked_row is not None
        assert float(checked_row["lease_expires_at"]) == pytest.approx(t0 + 720.0)
    finally:
        check_conn.close()

    # 2. Sliding lease never shrinks a longer explicit lease.
    rw_conn = dbm.connect_existing(world.settings.db_file)
    try:
        long_renew = ce.renew_staged_claim(rw_conn, kb_id=world.alice_kb.id, account_id=world.alice.id, document_id=doc_id, claim_token=token, lease_seconds=1800.0, now=t0 + 130.0)
        assert long_renew["lease_expires_at"] == pytest.approx(t0 + 1930.0)
        read_no_shrink = ce.get_staged_source(rw_conn, kb_id=world.alice_kb.id, account_id=world.alice.id, document_id=doc_id, claim_token=token, now=t0 + 140.0)
        assert read_no_shrink["lease_expires_at"] == pytest.approx(t0 + 1930.0)
        # Reset lease to a tight window for dry_run and pre-commit tests.
        rw_conn.execute("UPDATE documents SET lease_expires_at=? WHERE id=? AND kb_id=?", (t0 + 300.0, doc_id, world.alice_kb.id))
        rw_conn.commit()
    finally:
        rw_conn.close()

    # 3. dry_run=True slides lease forward on both validation failure and success.
    bad_dry = ce.submit_client_extraction(
        world.settings.db_file,
        kb_id=world.alice_kb.id,
        account_id=world.alice.id,
        document_id=doc_id,
        claim_token=token,
        expected_content_hash=chash,
        payload={**_valid_payload(), "detail": "# Bad markdown heading"},
        dry_run=True,
        kb_settings=world.settings,
        root_settings=world.settings,
        now=t0 + 200.0,
    )
    assert bad_dry["ok"] is False
    assert bad_dry["lease_expires_at"] == pytest.approx(t0 + 800.0)

    good_dry = ce.submit_client_extraction(
        world.settings.db_file,
        kb_id=world.alice_kb.id,
        account_id=world.alice.id,
        document_id=doc_id,
        claim_token=token,
        expected_content_hash=chash,
        payload=_valid_payload(),
        dry_run=True,
        kb_settings=world.settings,
        root_settings=world.settings,
        now=t0 + 250.0,
    )
    assert good_dry["ok"] is True
    assert good_dry["lease_expires_at"] == pytest.approx(t0 + 850.0)

    # 4. Pre-commit renewal: even if only 5s remain before embedding and wall clock advances 30s during embedding, commit succeeds.
    clock = [20000.0]
    monkeypatch.setattr(ce.time, "time", lambda: clock[0])
    rw_conn2 = dbm.connect_existing(world.settings.db_file)
    try:
        rw_conn2.execute("UPDATE documents SET lease_expires_at=? WHERE id=? AND kb_id=?", (clock[0] + 5.0, doc_id, world.alice_kb.id))
        rw_conn2.commit()
    finally:
        rw_conn2.close()

    def _advance_clock() -> None:
        clock[0] += 30.0

    slow_embed = _SpyBatchEmbedProvider(on_embed=_advance_clock)
    commit_res = ce.submit_client_extraction(
        world.settings.db_file,
        kb_id=world.alice_kb.id,
        account_id=world.alice.id,
        document_id=doc_id,
        claim_token=token,
        expected_content_hash=chash,
        payload=_valid_payload(),
        dry_run=False,
        theme_svc=SimpleNamespace(embed_provider=slow_embed),
        kb_settings=world.settings,
        root_settings=world.settings,
    )
    assert commit_res["ok"] is True and commit_res["committed"] is True


def test_extractor_template_has_lease_renewal_step_between_dry_run_and_commit() -> None:
    tmpl = (Path(__file__).resolve().parents[1] / "agent_clients" / "common" / "agents" / "extractor.md.tmpl").read_text(encoding="utf-8")
    dry_idx = tmpl.index("**Dry-Run Gate**")
    commit_idx = tmpl.index("**Commit Extraction**")
    between = tmpl[dry_idx:commit_idx]
    assert "extract_claim(document_id=..., claim_token=...)" in between
    assert "lease_expires_at" in between


def test_temporal_legacy_search_passes_embed_provider_when_supported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = _setup_world(tmp_path)
    conn = dbm.connect_existing(world.settings.db_file)
    try:
        alice_session = accounts_store.create_account_session(conn, account_id=world.alice.id, scope="owner", now=time.time())
    finally:
        conn.close()

    captured: dict[str, object] = {}

    def _fake_search(conn_arg, vstore_arg, provider_arg, query_arg, *, limit=8, summarize=True, mode="hybrid", include_hidden=True, kb_id=None, as_of=None, include_inferred=True, embed_provider=None):
        captured["provider"] = provider_arg
        captured["embed_provider"] = embed_provider
        captured["as_of"] = as_of
        return SimpleNamespace(query=query_arg, answer=None, hits=[])

    import claire.retrieval.query as query_mod

    monkeypatch.setattr(query_mod, "search", _fake_search)

    sentinel_llm = UnavailableProvider("tier none", error=ProviderNotConfigured("llm disabled"))
    sentinel_embed = _SpyBatchEmbedProvider()

    class _LegacyService:
        provider = sentinel_llm
        embed_provider = sentinel_embed

        def search(self, query: str, include_hidden: bool = True, limit: int = 8, summarize: bool = True, mode: str = "hybrid"):
            return SimpleNamespace(query=query, answer=None, hits=[])

    app = server.create_app(world.settings, _LegacyService())
    # Force the pool to return our legacy service without as_of parameter so _temporal_legacy_search runs.
    from claire.ingest import service as service_mod

    monkeypatch.setattr(service_mod.IngestServicePool, "get_service", lambda self, _kb_id: _LegacyService())
    headers = {"Cookie": f"claire_session={alice_session}", "Origin": ORIGIN}
    with TestClient(app, base_url=ORIGIN) as client:
        resp = client.post(f"/@{world.alice.username}/search", json={"query": "test", "mode": "hybrid", "as_of": "2026-01-01T00:00:00Z"}, headers=headers)
        assert resp.status_code == 200, resp.text
    assert captured["provider"] is sentinel_llm
    assert captured["embed_provider"] is sentinel_embed
    assert captured["as_of"] == "2026-01-01T00:00:00Z"


def test_http_legacy_v1_and_mcp_claim_fail_fast_and_v1_read_slides_lease(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.auth_helpers import bearer_headers
    from claire.ingest import service as service_mod

    world = _setup_world(tmp_path)
    conn = dbm.connect_existing(world.settings.db_file)
    try:
        staged = ce.stage_source(conn, kb_id=world.alice_kb.id, account_id=world.alice.id, url_or_text="OpenAI developed ReasoningEngine.", title="HTTP Preflight Doc", settings=world.settings)
        doc_id = staged["document_id"]
        alice_session = accounts_store.create_account_session(conn, account_id=world.alice.id, scope="owner", now=time.time())
    finally:
        conn.close()

    rejected_svc = SimpleNamespace(
        provider=UnavailableProvider("rejected", error=ProviderKeyRejected("key rejected")),
        embed_provider=UnavailableProvider("rejected", error=ProviderKeyRejected("key rejected")),
    )
    ready_svc = SimpleNamespace(
        provider=UnavailableProvider("tier none", error=ProviderNotConfigured("llm off")),
        embed_provider=_SpyBatchEmbedProvider(),
    )
    active_svc = [rejected_svc]
    monkeypatch.setattr(service_mod.IngestServicePool, "get_service", lambda self, _kb_id: active_svc[0])

    app = server.create_app(world.settings, SimpleNamespace(provider=MockProvider()))
    session_headers = {"Cookie": f"claire_session={alice_session}", "Origin": ORIGIN}
    oauth_hdr = bearer_headers(world.settings.db_file, account_id=world.alice.id, scope="write", oauth=True, client_id="alice_claim_client")
    mcp_headers = {**oauth_hdr, "Accept": "application/json, text/event-stream"}

    with TestClient(app, base_url=ORIGIN) as client:
        # 1. Legacy HTTP claim fails fast with 403 provider_key_rejected.
        r_legacy = client.post(f"/api/client-extraction/sources/{doc_id}/claim", json={}, headers=session_headers)
        assert r_legacy.status_code == 403 and r_legacy.json()["error"] == "provider_key_rejected"
        client.cookies.clear()

        # 2. v1 HTTP claim fails fast with 403 provider_key_rejected.
        r_v1 = client.post(f"/api/v1/extraction/sources/{doc_id}/claim", json={}, headers=oauth_hdr)
        assert r_v1.status_code == 403, r_v1.text
        assert r_v1.json()["error"]["code"] == "provider_key_rejected"

        # 3. MCP extract_claim fails fast with ok=False, error=provider_key_rejected.
        r_mcp = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "extract_claim", "arguments": {"document_id": doc_id}}},
            headers=mcp_headers,
        )
        assert r_mcp.status_code == 200
        mcp_body = json.loads(r_mcp.json()["result"]["content"][0]["text"])
        assert mcp_body["ok"] is False and mcp_body["error"] == "provider_key_rejected"

        # 4. Once embed_provider is ready, v1 claim succeeds with 600s default TTL and v1 read slides lease_expires_at.
        active_svc[0] = ready_svc
        r_v1_ok = client.post(f"/api/v1/extraction/sources/{doc_id}/claim", json={"lease_seconds": 30}, headers=oauth_hdr)
        assert r_v1_ok.status_code == 200, r_v1_ok.text
        claim_data = r_v1_ok.json()
        r_v1_read = client.get(f"/api/v1/extraction/sources/{doc_id}?claim_token={claim_data['claim_token']}", headers=oauth_hdr)
        assert r_v1_read.status_code == 200, r_v1_read.text
        read_data = r_v1_read.json()
        assert read_data["lease_expires_at"] > claim_data["lease_expires_at"] + 500.0


# --- PP3: the dry-run embedding cache by (embed pin, sha256(entity frame text)) (owner decision PO8; Section 9.3 `J-A`) ---


def _stage_and_claim(world: SimpleNamespace, text: str, *, title: str) -> tuple[str, dict]:
    conn = dbm.connect_existing(world.settings.db_file)
    try:
        staged = ce.stage_source(conn, kb_id=world.alice_kb.id, account_id=world.alice.id, url_or_text=text, title=title, settings=world.settings)
        claim = ce.claim_staged_source(conn, kb_id=world.alice_kb.id, account_id=world.alice.id, document_id=staged["document_id"], client_id="claude-agent")
    finally:
        conn.close()
    return staged["document_id"], claim


def _submit_with(world: SimpleNamespace, doc_id: str, claim: dict, payload: dict, embed: object, *, dry_run: bool) -> dict:
    return ce.submit_client_extraction(world.settings.db_file, kb_id=world.alice_kb.id, account_id=world.alice.id, document_id=doc_id, claim_token=claim["claim_token"], expected_content_hash=claim["content_hash"], payload=payload, dry_run=dry_run, theme_svc=SimpleNamespace(provider=embed, embed_provider=embed), kb_settings=world.settings, root_settings=world.settings)


def test_pp3_entity_edit_after_the_dry_run_is_a_cache_miss_with_the_same_content_hash(tmp_path: Path) -> None:
    world = _setup_world(tmp_path)
    doc_id, claim = _stage_and_claim(world, "OpenAI developed ReasoningEngine.", title="Cache Doc")
    spy = _SpyBatchEmbedProvider()
    dry = _submit_with(world, doc_id, claim, _valid_payload(), spy, dry_run=True)
    assert dry["ok"] is True and [call["titles"] for call in spy.batch_calls] == [["OpenAI", "ReasoningEngine"]]
    # The agent edits one entity between the dry run and the commit; the claim and its content_hash stay the same.
    edited = _valid_payload(entities=[{"name": "OpenAI", "type": "Org", "worldview": "real", "aliases": [], "observations": ["Published reasoning architecture", "Edited after the dry run"]}, {"name": "ReasoningEngine", "type": "Concept", "worldview": "real", "aliases": [], "observations": ["Supports structured outputs"]}])
    committed = _submit_with(world, doc_id, claim, edited, spy, dry_run=False)
    assert committed["ok"] is True and committed["committed"] is True
    # Only the changed frame goes to the provider at the commit; the unchanged frame is a hit.
    assert [call["titles"] for call in spy.batch_calls] == [["OpenAI", "ReasoningEngine"], ["OpenAI"]]
    assert "Edited after the dry run" in spy.batch_calls[1]["items"][0]


def test_pp3_embedding_failure_of_the_dry_run_gives_503_and_caches_nothing(tmp_path: Path) -> None:
    world = _setup_world(tmp_path)
    conn = dbm.connect_existing(world.settings.db_file)
    try:
        ensure_embedding_space(conn, space_id="mock:embed-mock:64", provider="mock", model="embed-mock", dim=64, status="active")
        ensure_embedding_space(conn, space_id="mock:embed-shadow:64", provider="mock", model="embed-shadow", dim=64, status="shadow")
        conn.execute("UPDATE knowledge_bases SET active_space_id='mock:embed-mock:64', target_space_id='mock:embed-shadow:64' WHERE id=?", (world.alice_kb.id,))
        conn.commit()
    finally:
        conn.close()
    doc_id, claim = _stage_and_claim(world, "OpenAI developed ReasoningEngine.", title="Failure Doc")

    class _TargetSpaceFails(_SpyBatchEmbedProvider):
        """The active space returns vectors; the target space returns empty vectors."""

        def embed_many(self, items: list[str], *, task_type: str | None = None, titles: list[str | None] | None = None, model: str | None = None, output_dimensionality: int | None = None) -> list[list[float]]:
            vectors = super().embed_many(items, task_type=task_type, titles=titles, model=model, output_dimensionality=output_dimensionality)
            return [[] for _ in items] if model == "embed-shadow" else vectors

    failing = _TargetSpaceFails()
    with pytest.raises(ce.ClientExtractionError) as err:
        _submit_with(world, doc_id, claim, _valid_payload(), failing, dry_run=True)
    assert (err.value.status_code, err.value.code) == (503, "embedding_failed")
    # Both spaces were called; the vectors of the active space that succeeded are not cached either (C2: a failure stores nothing).
    assert [call["model"] for call in failing.batch_calls] == [None, "embed-shadow"]
    assert len(ce.ENTITY_EMBEDDING_CACHE) == 0
    working = _SpyBatchEmbedProvider()
    dry = _submit_with(world, doc_id, claim, _valid_payload(), working, dry_run=True)
    assert dry["ok"] is True and [call["model"] for call in working.batch_calls] == [None, "embed-shadow"]
    assert len(ce.ENTITY_EMBEDDING_CACHE) == 4


def test_pp3_embedding_cache_keeps_float64_arrays_and_bounds_entries_and_bytes() -> None:
    """The cache keeps each vector as ``array('d')`` (8 bytes for each value) and gives back the same Python floats that it got, also values that float32 cannot hold (the resolver uses the vector as its query vector at full precision). The oldest entries go when the cache has more than ``max_entries`` entries or more than ``max_bytes`` bytes of vectors."""
    cache = ce.EntityEmbeddingCache(max_entries=3, ttl_seconds=60.0, max_bytes=8 * 3072 * 2)
    vector = [0.1 + i * 1e-9 for i in range(3072)]
    cache.put(("p", "m", "m", 0, "a"), vector)
    got = cache.get(("p", "m", "m", 0, "a"))
    assert got == vector and type(got) is list and all(type(v) is float for v in got)
    assert cache.vector_bytes == 8 * 3072
    # A second put of the same key replaces the entry and counts its bytes once.
    cache.put(("p", "m", "m", 0, "a"), vector)
    assert (len(cache), cache.vector_bytes) == (1, 8 * 3072)
    # The byte bound: a third vector of 3072 values is more than 2 * 3072 * 8 bytes, thus the oldest entry goes.
    cache.put(("p", "m", "m", 0, "b"), vector)
    cache.put(("p", "m", "m", 0, "c"), vector)
    assert (len(cache), cache.vector_bytes) == (2, 8 * 3072 * 2)
    assert cache.get(("p", "m", "m", 0, "a")) is None and cache.get(("p", "m", "m", 0, "c")) == vector
    # The entry bound with small vectors.
    for name in ("d", "e", "f", "g"):
        cache.put(("p", "m", "m", 0, name), [1.0, 2.0])
    assert len(cache) == 3 and cache.get(("p", "m", "m", 0, "d")) is None
    cache.clear()
    assert (len(cache), cache.vector_bytes) == (0, 0)


def test_pp3_embedding_cache_hit_starts_the_entry_time_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each dry run slides the claim lease; a hit of a later dry run starts the time of the entry again, thus the commit after a long chain of dry runs still gets the vector that the first dry run computed."""
    now = [1000.0]
    monkeypatch.setattr(ce.time, "monotonic", lambda: now[0])
    cache = ce.EntityEmbeddingCache(max_entries=4, ttl_seconds=600.0, max_bytes=1 << 20)
    cache.put(("p", "m", "m", 0, "a"), [1.0, 2.0])
    now[0] += 500.0
    assert cache.get(("p", "m", "m", 0, "a")) == [1.0, 2.0]
    now[0] += 500.0
    assert cache.get(("p", "m", "m", 0, "a")) == [1.0, 2.0]
    now[0] += 601.0
    assert cache.get(("p", "m", "m", 0, "a")) is None and len(cache) == 0


def test_cross_account_claim_guard_fires_before_embed_preflight_and_release_skips_provider(tmp_path: Path) -> None:
    """_staging_kb_scope rejects cross-account force=True with 404 before check_embed_provider_ready, and release_staged_claim never depends on embed_provider."""
    world = _setup_world(tmp_path)
    prod_settings = _make_settings(tmp_path / "prod_guard", provider="gemini", environment="production", gemini_api_key="")
    conn = dbm.connect_existing(world.settings.db_file)
    try:
        bob = accounts_store.AccountStore(conn).create_member(username="bob_guard", display_name="Bob")
        staged = ce.stage_source(conn, kb_id=world.alice_kb.id, account_id=world.alice.id, url_or_text="Guard ordering test source.", title="Guard Doc", settings=world.settings)
        doc_id = staged["document_id"]
        claim = ce.claim_staged_source(conn, kb_id=world.alice_kb.id, account_id=world.alice.id, document_id=doc_id, client_id="alice-session")

        # Even with a rejected embed provider, cross-account force=True returns 404 document_not_found instead of 403 provider_key_rejected.
        rejected_svc = SimpleNamespace(
            provider=UnavailableProvider("rejected", error=ProviderKeyRejected("key rejected")),
            embed_provider=UnavailableProvider("rejected", error=ProviderKeyRejected("key rejected")),
        )
        with pytest.raises(ce.ClientExtractionError) as exc_cross:
            ce.claim_staged_source(conn, kb_id=world.alice_kb.id, account_id=bob.id, document_id=doc_id, force=True, theme_svc=rejected_svc, kb_settings=prod_settings, root_settings=prod_settings)
        assert exc_cross.value.status_code == 404 and exc_cross.value.code == "document_not_found"
        doc_row = dbm.get_document_row(conn, doc_id, kb_id=world.alice_kb.id)
        assert doc_row is not None
        assert doc_row["claim_token"] == claim["claim_token"]

        # Same-account release_staged_claim takes no provider and succeeds even when the provider is unavailable.
        rel = ce.release_staged_claim(conn, kb_id=world.alice_kb.id, account_id=world.alice.id, document_id=doc_id)
        assert rel["released"] is True and rel["was_claimed"] is True
    finally:
        conn.close()
