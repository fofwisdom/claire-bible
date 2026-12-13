"""End-to-end tests for server-key embedding under server_tier='none', sliding claim leases, batched embed_many, strict C2 no-fallback, and active BYOK isolation."""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from types import SimpleNamespace
from typing import Any

import pytest

from claire.accounts import server_tier
from claire.accounts.provider_policy import ProviderKeyRejected, ServerTier
from claire.accounts.provider_view import describe_account_providers
from claire.core.config import EMBED_MODEL
from claire.core.secret_scrub import _reset_for_tests as reset_secret_scrub
from claire.extract.gemini_provider import GEMINI_EMBED_DEFAULT_DIM, GeminiProvider
from claire.extract.provider import ServerEmbedOnlyProvider, UnavailableProvider, get_embed_provider
from claire.ingest.service import IngestServicePool
from claire.store import auth_db, provider_keys
from claire.store import db as dbm
from claire.store.knowledge_base import KnowledgeBaseManager
from tests.e2e_agent_extraction.conftest import ClaireTestEnv, issue_agent_oauth_token, issue_session_cookie, mcp_call, same_origin_headers

pytestmark = [pytest.mark.ae5, pytest.mark.tier3]

SERVER_GEMINI_KEY = "AIzaE2EServerAdminEmbedKey0000000001"
BOB_REJECTED_KEY = "AIzaE2EBobRejectedByokKey00000000002"
DANA_PERSONAL_KEY = "AIzaE2EDanaPersonalByokKey0000000003"
CHARLIE_BYOK_KEY = "AIzaE2ECharlieActiveByokKey000000004"


def _extract_mcp_json(result: Any) -> dict[str, Any]:
    if isinstance(result, dict):
        if "structuredContent" in result and isinstance(result["structuredContent"], dict):
            return result["structuredContent"]
        content = result.get("content")
        if isinstance(content, list) and content:
            text = content[0].get("text", "")
            if text:
                return json.loads(text)
    assert isinstance(result, dict), f"Unexpected MCP result shape: {result!r}"
    return result


def _clean_adoc_detail(title: str, body: str) -> str:
    return f"= {title}\n\n== 핵심 구조\n\n{body}\n\n'''\n\n참고: https://example.com/spec[공식 명세]\n"


def _extract_text_items(contents: Any) -> list[str]:
    if isinstance(contents, str):
        return [contents]
    if not isinstance(contents, list):
        return [str(contents)]
    texts: list[str] = []
    for item in contents:
        if isinstance(item, str):
            texts.append(item)
            continue
        parts = getattr(item, "parts", None) or []
        part_texts = [str(getattr(part, "text", "") or "") for part in parts]
        texts.append(" ".join(t for t in part_texts if t))
    return texts


def _deterministic_vector(text: str, dim: int) -> list[float]:
    vec = [0.0] * dim
    if "QuantumLatticeEngine" in text or "qqq_orthogonal_probe_9911" in text:
        vec[0] = 1.0
        return vec
    if "VectorBridgePipeline" in text:
        vec[1] = 1.0
        return vec
    if "ByokGraphModule" in text:
        vec[2] = 1.0
        return vec
    digest = hashlib.sha256(text.encode("utf-8", "ignore")).digest()
    for offset in range(3, min(dim, 67)):
        b = digest[(offset - 3) % len(digest)]
        vec[offset] = (b / 127.5) - 1.0
    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0.0:
        return [v / norm for v in vec]
    vec[3] = 1.0
    return vec


class _StubGenaiClient:
    """SDK-boundary google.genai.Client stub recording API keys, batched embed calls, and LLM calls with zero network I/O."""

    created_keys: list[str] = []
    embed_calls: list[dict[str, Any]] = []
    llm_calls: list[dict[str, Any]] = []

    @classmethod
    def reset_recordings(cls) -> None:
        cls.created_keys.clear()
        cls.embed_calls.clear()
        cls.llm_calls.clear()

    def __init__(self, api_key: str | None = None, **_kwargs: Any) -> None:
        self.api_key = str(api_key or "")
        type(self).created_keys.append(self.api_key)
        self.models = SimpleNamespace(embed_content=self._embed_content, generate_content=self._generate_content)
        self.interactions = SimpleNamespace(create=self._interactions_create)
        self.batches = SimpleNamespace()
        self.files = SimpleNamespace()

    def _embed_content(self, *, model: str, contents: Any, config: Any = None) -> Any:
        is_batch = isinstance(contents, list)
        texts = _extract_text_items(contents)
        dim = int(getattr(config, "output_dimensionality", None) or GEMINI_EMBED_DEFAULT_DIM)
        type(self).embed_calls.append({"api_key": self.api_key, "model": model, "is_batch": is_batch, "count": len(texts), "texts": texts, "dim": dim})
        return SimpleNamespace(embeddings=[SimpleNamespace(values=_deterministic_vector(text, dim)) for text in texts])

    def _interactions_create(self, **kwargs: Any) -> Any:
        type(self).llm_calls.append({"api_key": self.api_key, "method": "interactions.create", "kwargs": kwargs})
        raise AssertionError(f"Unexpected LLM interactions.create call with key={self.api_key!r}")

    def _generate_content(self, **kwargs: Any) -> Any:
        type(self).llm_calls.append({"api_key": self.api_key, "method": "models.generate_content", "kwargs": kwargs})
        raise AssertionError(f"Unexpected LLM models.generate_content call with key={self.api_key!r}")


@pytest.fixture
def stub_genai(monkeypatch: pytest.MonkeyPatch):
    import google.genai as genai

    _StubGenaiClient.reset_recordings()
    reset_secret_scrub()
    server_tier._ACTIVE_SLOTS.clear()
    monkeypatch.setattr(genai, "Client", _StubGenaiClient)
    yield _StubGenaiClient
    _StubGenaiClient.reset_recordings()
    reset_secret_scrub()
    server_tier._ACTIVE_SLOTS.clear()


def _configure_server_tier_none(env: ClaireTestEnv) -> None:
    conn = dbm.connect_existing(env.db_path)
    try:
        server_tier.save_server_tier(conn, ServerTier(provider="none", monthly_tokens=0), updated_by=env.admin.account_id)
    finally:
        conn.close()


def _build_prod_gemini_env(claire_factory, *, seed_members: tuple[str, ...]) -> ClaireTestEnv:
    env: ClaireTestEnv = claire_factory(environment="production", public_url="https://claire.test", provider="gemini", seed_members=seed_members, extra_env={"GEMINI_API_KEY": SERVER_GEMINI_KEY, "CLAIRE_GEMINI_MIN_INTERVAL": "0"})
    _configure_server_tier_none(env)
    return env


def _read_kb_embeddings(env: ClaireTestEnv, kb_id: int) -> list[sqlite3.Row]:
    kb_db = KnowledgeBaseManager(env.settings).get_settings_for_kb(kb_id, env.settings).db_file
    conn = dbm.connect_existing(kb_db, readonly=True)
    try:
        return list(conn.execute("SELECT owner_id, kb_id, space_id, dim, model, length(vector) AS vec_bytes FROM embeddings WHERE kb_id=? ORDER BY owner_id", (kb_id,)).fetchall())
    finally:
        conn.close()


def _read_doc_row(env: ClaireTestEnv, kb_id: int, doc_id: str) -> sqlite3.Row:
    kb_db = KnowledgeBaseManager(env.settings).get_settings_for_kb(kb_id, env.settings).db_file
    conn = dbm.connect_existing(kb_db, readonly=True)
    try:
        row = dbm.get_document_row(conn, doc_id, kb_id=kb_id)
        assert row is not None
        return row
    finally:
        conn.close()


def test_e2e_tier_none_client_extraction_sliding_lease_batched_embed_and_hybrid_search(claire_factory, stub_genai) -> None:
    env = _build_prod_gemini_env(claire_factory, seed_members=("alice",))
    alice = env.accounts["alice"]
    assert alice.personal_kb_id is not None

    # Confirm server_tier="none" exposes server embedding without LLM entitlement.
    provider_desc = describe_account_providers(env.settings, account_id=alice.account_id)
    assert provider_desc["source"] == "none"
    assert provider_desc["embed_source"] == "server"
    assert provider_desc["embed_available"] is True
    assert provider_desc["extraction_modes"] == ["client"]

    # Reset startup recordings so we observe only calls triggered by Alice's extraction and search flow.
    stub_genai.reset_recordings()

    _, write_tok = issue_agent_oauth_token(env, alice, client_name="Tier None Extractor", scope="write")

    # (a) Stage -> claim (short lease) -> read (sliding lease extension) -> dry_run -> commit (batched embed_many with server admin key).
    raw_source = "QuantumLatticeEngine connects VectorBridgePipeline with SqliteHybridIndex for deterministic hybrid retrieval.\n" * 10
    _, stage_res = mcp_call(env.client, write_tok, "extract_stage", {"text": raw_source, "title": "Quantum Lattice Architecture", "full_content": True})
    staged = _extract_mcp_json(stage_res)
    assert staged["ok"] is True and staged["extraction_status"] == "pending"
    doc_id = staged["document_id"]
    content_hash = staged["content_hash"]
    assert stub_genai.created_keys == [] and stub_genai.embed_calls == []

    _, claim_res = mcp_call(env.client, write_tok, "extract_claim", {"document_id": doc_id, "lease_seconds": 60})
    claim = _extract_mcp_json(claim_res)
    assert claim.get("error") is None and claim["claim_token"]
    claim_token = claim["claim_token"]
    initial_lease = float(claim["lease_expires_at"])
    # Preflight check_embed_provider_ready is zero-network and does not instantiate genai.Client.
    assert stub_genai.created_keys == [] and stub_genai.embed_calls == []

    _, read_res = mcp_call(env.client, write_tok, "extract_read", {"document_id": doc_id, "claim_token": claim_token})
    read_data = _extract_mcp_json(read_res)
    assert read_data.get("error") is None and "QuantumLatticeEngine" in read_data["content"]
    slid_lease = float(read_data["lease_expires_at"])
    assert slid_lease > initial_lease + 450.0
    assert float(_read_doc_row(env, alice.personal_kb_id, doc_id)["lease_expires_at"]) == pytest.approx(slid_lease)
    assert stub_genai.created_keys == [] and stub_genai.embed_calls == []

    payload = {
        "schema_version": "agent-extract-v4",
        "model": "claude-sonnet-4-6",
        "summary": "QuantumLatticeEngine은 VectorBridgePipeline과 SqliteHybridIndex를 결합해 벡터와 키워드 검색을 제공한다.",
        "detail": _clean_adoc_detail("Quantum Lattice 아키텍처", "QuantumLatticeEngine은 *VectorBridgePipeline* 과 *SqliteHybridIndex* 를 통해 하이브리드 검색을 수행한다."),
        "key_claims": ["QuantumLatticeEngine pairs VectorBridgePipeline with SqliteHybridIndex."],
        "entities": [
            {"name": "QuantumLatticeEngine", "type": "Framework", "worldview": "real", "aliases": [], "observations": ["Coordinates topological vector indexing"]},
            {"name": "VectorBridgePipeline", "type": "Concept", "worldview": "real", "aliases": [], "observations": ["Streams batched entity embeddings"]},
            {"name": "SqliteHybridIndex", "type": "Tool", "worldview": "real", "aliases": [], "observations": ["Combines FTS5 and cosine similarity"]},
        ],
        "relations": [
            {"source": "QuantumLatticeEngine", "target": "VectorBridgePipeline", "type": "uses", "worldview": "real"},
            {"source": "QuantumLatticeEngine", "target": "SqliteHybridIndex", "type": "uses", "worldview": "real"},
        ],
        "evidence": [{"quote": "QuantumLatticeEngine connects VectorBridgePipeline with SqliteHybridIndex for deterministic hybrid retrieval."}],
    }

    _, dry_res = mcp_call(env.client, write_tok, "extract_submit", {"document_id": doc_id, "claim_token": claim_token, "expected_content_hash": content_hash, "payload": payload, "dry_run": True})
    dry_data = _extract_mcp_json(dry_res)
    assert dry_data["ok"] is True and dry_data["dry_run"] is True and dry_data["committed"] is False
    assert float(dry_data["lease_expires_at"]) >= slid_lease
    # PP3 (owner decision PO8): the dry run runs the store of the commit, thus it makes the one batched embed_many call; the commit of the same frames gets the vectors from the dry-run cache.
    assert len(stub_genai.embed_calls) == 1

    _, commit_res = mcp_call(env.client, write_tok, "extract_submit", {"document_id": doc_id, "claim_token": claim_token, "expected_content_hash": content_hash, "payload": payload, "dry_run": False})
    committed = _extract_mcp_json(commit_res)
    assert committed["ok"] is True and committed["committed"] is True
    assert committed["extraction_status"] == "extracted"
    assert committed["entities_created"] == 3 and committed["relations_added"] == 2

    # The dry run and the commit together used a single batched embed_many call via the server admin Gemini key and zero LLM calls.
    assert stub_genai.created_keys and all(key == SERVER_GEMINI_KEY for key in stub_genai.created_keys)
    assert len(stub_genai.embed_calls) == 1
    assert stub_genai.embed_calls[0]["api_key"] == SERVER_GEMINI_KEY
    assert stub_genai.embed_calls[0]["is_batch"] is True
    assert stub_genai.embed_calls[0]["count"] == 3
    assert stub_genai.embed_calls[0]["model"] == EMBED_MODEL
    assert stub_genai.llm_calls == []

    # Verify persisted document status and stored entity vectors in Alice's personal KB.
    assert _read_doc_row(env, alice.personal_kb_id, doc_id)["extraction_status"] == "extracted"
    stored_vecs = _read_kb_embeddings(env, alice.personal_kb_id)
    assert len(stored_vecs) == 3
    assert all(row["model"] == EMBED_MODEL and row["dim"] == GEMINI_EMBED_DEFAULT_DIM and row["vec_bytes"] == GEMINI_EMBED_DEFAULT_DIM * 4 for row in stored_vecs)

    # (b) Hybrid search (mode="hybrid", summarize=True) returns vector hits via server-key embedding while keeping LLM summary disabled.
    stub_genai.reset_recordings()
    pool = IngestServicePool(env.settings, theme_manager=KnowledgeBaseManager(env.settings))
    alice_svc = pool.get_service(alice.personal_kb_id)
    assert alice_svc.provider_context.source == "none"
    assert isinstance(alice_svc.provider, UnavailableProvider)
    assert isinstance(alice_svc.embed_provider, ServerEmbedOnlyProvider)
    assert isinstance(get_embed_provider(alice_svc.s), ServerEmbedOnlyProvider)

    search_res = alice_svc.search("qqq_orthogonal_probe_9911", mode="hybrid", summarize=True)
    assert any(hit.entity.name == "QuantumLatticeEngine" and "vec" in hit.via and hit.via == ["vec"] for hit in search_res.hits)
    assert search_res.answer is None
    assert stub_genai.created_keys == [SERVER_GEMINI_KEY]
    assert len(stub_genai.embed_calls) == 1
    assert stub_genai.embed_calls[0]["api_key"] == SERVER_GEMINI_KEY
    assert stub_genai.embed_calls[0]["is_batch"] is False
    assert stub_genai.llm_calls == []

    # Also verify HTTP /@{username}/search end-to-end returns the vector hit with answer=None and zero LLM calls.
    stub_genai.reset_recordings()
    alice_sess = issue_session_cookie(env, alice.account_id, scope="owner", set_on_client=False)
    alice_headers = {**same_origin_headers(env.public_url), "Cookie": f"{env.session_cookie_name}={alice_sess}"}
    env.client.cookies.clear()
    http_search = env.client.post(f"/@{alice.username}/search", json={"query": "qqq_orthogonal_probe_9911", "mode": "hybrid", "summarize": True}, headers=alice_headers)
    assert http_search.status_code == 200, http_search.text
    http_body = http_search.json()
    assert http_body["answer"] is None
    assert any(h["name"] == "QuantumLatticeEngine" and "vec" in h["via"] for h in http_body["hits"])
    assert len(stub_genai.embed_calls) == 1 and stub_genai.embed_calls[0]["api_key"] == SERVER_GEMINI_KEY
    assert stub_genai.llm_calls == []


def test_e2e_strict_c2_no_fallback_on_rejected_and_inactive_personal_keys(claire_factory, stub_genai) -> None:
    env = _build_prod_gemini_env(claire_factory, seed_members=("bob", "dana"))
    bob = env.accounts["bob"]
    dana = env.accounts["dana"]
    assert bob.personal_kb_id is not None and dana.personal_kb_id is not None

    auth_conn = auth_db.connect_auth_db(env.auth_db_path)
    try:
        provider_keys.put_key(auth_conn, account_id=bob.account_id, provider="gemini", api_key=BOB_REJECTED_KEY, status="rejected")
        provider_keys.put_key(auth_conn, account_id=dana.account_id, provider="gemini", api_key=DANA_PERSONAL_KEY, status="active")
    finally:
        auth_conn.close()

    _, bob_tok = issue_agent_oauth_token(env, bob, client_name="Bob C2 Client", scope="write")
    _, dana_tok = issue_agent_oauth_token(env, dana, client_name="Dana C2 Client", scope="write")
    bob_auth = {"Authorization": f"Bearer {bob_tok}"}
    dana_auth = {"Authorization": f"Bearer {dana_tok}"}

    # Stage and claim one document for Dana while Dana's personal key is still active so we can test extract_submit after key rejection.
    _, dana_stage_res = mcp_call(env.client, dana_tok, "extract_stage", {"text": "Dana personal key C2 test source document.", "title": "Dana C2 Doc", "full_content": True})
    dana_staged = _extract_mcp_json(dana_stage_res)
    dana_doc_id = dana_staged["document_id"]
    dana_hash = dana_staged["content_hash"]

    _, dana_claim_res = mcp_call(env.client, dana_tok, "extract_claim", {"document_id": dana_doc_id, "lease_seconds": 600})
    dana_claim = _extract_mcp_json(dana_claim_res)
    assert dana_claim.get("error") is None and dana_claim["claim_token"]
    dana_claim_token = dana_claim["claim_token"]

    # Flip Dana's personal key to rejected and reset all SDK recordings before asserting strict C2 across claim and submit.
    auth_conn = auth_db.connect_auth_db(env.auth_db_path)
    try:
        provider_keys.set_key_status(auth_conn, account_id=dana.account_id, provider="gemini", status="rejected")
    finally:
        auth_conn.close()
    stub_genai.reset_recordings()

    # 1. Bob (rejected key) stages fine, then fails fast on extract_claim across MCP, legacy HTTP, and v1 HTTP with 403 provider_key_rejected.
    _, bob_stage_res = mcp_call(env.client, bob_tok, "extract_stage", {"text": "Bob rejected key C2 test source document.", "title": "Bob C2 Doc", "full_content": True})
    bob_doc_id = _extract_mcp_json(bob_stage_res)["document_id"]

    _, bob_mcp_claim = mcp_call(env.client, bob_tok, "extract_claim", {"document_id": bob_doc_id})
    bob_mcp_claim_data = _extract_mcp_json(bob_mcp_claim)
    assert bob_mcp_claim_data["ok"] is False and bob_mcp_claim_data["error"] == "provider_key_rejected"

    bob_legacy_claim = env.client.post(f"/api/client-extraction/sources/{bob_doc_id}/claim", json={}, headers=bob_auth)
    assert bob_legacy_claim.status_code == 403 and bob_legacy_claim.json()["error"] == "provider_key_rejected"

    bob_v1_claim = env.client.post(f"/api/v1/extraction/sources/{bob_doc_id}/claim", json={}, headers=bob_auth)
    assert bob_v1_claim.status_code == 403 and bob_v1_claim.json()["error"]["code"] == "provider_key_rejected"
    assert _read_doc_row(env, bob.personal_kb_id, bob_doc_id)["claim_token"] is None

    # 2. Dana (rejected key) fails fast on extract_submit (dry_run=True and dry_run=False) across MCP, legacy HTTP, and v1 HTTP with 403 provider_key_rejected.
    submit_payload = {
        "schema_version": "agent-extract-v4",
        "model": "claude-sonnet-4-6",
        "summary": "Dana 문서 요약이다.",
        "detail": _clean_adoc_detail("Dana C2 문서", "엄격한 C2 정책으로 거절된 키는 서버 키로 폴백하지 않는다."),
        "key_claims": ["Rejected personal keys never fall back to the server admin key."],
        "entities": [{"name": "StrictC2Guard", "type": "Concept", "worldview": "real", "aliases": [], "observations": ["Blocks server key fallback"]}],
        "relations": [],
    }
    for dry_run in (True, False):
        _, dana_mcp_sub = mcp_call(env.client, dana_tok, "extract_submit", {"document_id": dana_doc_id, "claim_token": dana_claim_token, "expected_content_hash": dana_hash, "payload": submit_payload, "dry_run": dry_run})
        dana_mcp_sub_data = _extract_mcp_json(dana_mcp_sub)
        assert dana_mcp_sub_data["ok"] is False and dana_mcp_sub_data["error"] == "provider_key_rejected"

        dana_legacy_sub = env.client.post(f"/api/client-extraction/sources/{dana_doc_id}/submit", json={"claim_token": dana_claim_token, "expected_content_hash": dana_hash, "payload": submit_payload, "dry_run": dry_run}, headers=dana_auth)
        assert dana_legacy_sub.status_code == 403 and dana_legacy_sub.json()["error"] == "provider_key_rejected"

        dana_v1_sub = env.client.post(f"/api/v1/extraction/sources/{dana_doc_id}/submit", json={"claim_token": dana_claim_token, "expected_content_hash": dana_hash, "payload": submit_payload, "dry_run": dry_run}, headers=dana_auth)
        assert dana_v1_sub.status_code == 403 and dana_v1_sub.json()["error"]["code"] == "provider_key_rejected"

    # 3. Inactive ("unverified") personal key also enforces strict C2 on both claim and submit.
    auth_conn = auth_db.connect_auth_db(env.auth_db_path)
    try:
        provider_keys.set_key_status(auth_conn, account_id=dana.account_id, provider="gemini", status="unverified")
    finally:
        auth_conn.close()

    _, dana_stage2 = mcp_call(env.client, dana_tok, "extract_stage", {"text": "Dana inactive unverified key source.", "title": "Dana Unverified Doc", "full_content": True})
    dana_doc2_id = _extract_mcp_json(dana_stage2)["document_id"]
    dana_unv_claim = env.client.post(f"/api/v1/extraction/sources/{dana_doc2_id}/claim", json={}, headers=dana_auth)
    assert dana_unv_claim.status_code == 403 and dana_unv_claim.json()["error"]["code"] == "provider_key_rejected"
    dana_unv_submit = env.client.post(f"/api/v1/extraction/sources/{dana_doc_id}/submit", json={"claim_token": dana_claim_token, "expected_content_hash": dana_hash, "payload": submit_payload, "dry_run": False}, headers=dana_auth)
    assert dana_unv_submit.status_code == 403 and dana_unv_submit.json()["error"]["code"] == "provider_key_rejected"

    # Verify service pool enforces ProviderKeyRejected and zero server admin key touches occurred.
    pool = IngestServicePool(env.settings, theme_manager=KnowledgeBaseManager(env.settings))
    for acct in (bob, dana):
        assert acct.personal_kb_id is not None
        svc = pool.get_service(acct.personal_kb_id)
        assert isinstance(svc.provider_error, ProviderKeyRejected)
        assert isinstance(svc.provider, UnavailableProvider)
        assert isinstance(svc.embed_provider, UnavailableProvider)

    assert _read_doc_row(env, dana.personal_kb_id, dana_doc_id)["extraction_status"] == "pending"
    assert _read_kb_embeddings(env, dana.personal_kb_id) == []
    assert stub_genai.created_keys == []
    assert stub_genai.embed_calls == []
    assert stub_genai.llm_calls == []


def test_e2e_active_byok_member_uses_personal_key_not_server_key_for_extract_submit(claire_factory, stub_genai) -> None:
    env = _build_prod_gemini_env(claire_factory, seed_members=("charlie",))
    charlie = env.accounts["charlie"]
    assert charlie.personal_kb_id is not None

    auth_conn = auth_db.connect_auth_db(env.auth_db_path)
    try:
        provider_keys.put_key(auth_conn, account_id=charlie.account_id, provider="gemini", api_key=CHARLIE_BYOK_KEY, status="active")
    finally:
        auth_conn.close()

    provider_desc = describe_account_providers(env.settings, account_id=charlie.account_id)
    assert provider_desc["source"] == "byok"
    assert provider_desc["embed_source"] == "byok"
    assert provider_desc["embed_available"] is True

    # Reset startup recordings so any server key creation/usage during Charlie's flow would immediately fail assertions.
    stub_genai.reset_recordings()

    _, write_tok = issue_agent_oauth_token(env, charlie, client_name="Charlie BYOK Agent", scope="write")

    _, stage_res = mcp_call(env.client, write_tok, "extract_stage", {"text": "ByokGraphModule indexes PersonalIndexNode using the member's own Gemini API key.", "title": "BYOK Indexing Spec", "full_content": True})
    staged = _extract_mcp_json(stage_res)
    doc_id = staged["document_id"]
    content_hash = staged["content_hash"]

    _, claim_res = mcp_call(env.client, write_tok, "extract_claim", {"document_id": doc_id, "lease_seconds": 60})
    claim = _extract_mcp_json(claim_res)
    claim_token = claim["claim_token"]

    _, read_res = mcp_call(env.client, write_tok, "extract_read", {"document_id": doc_id, "claim_token": claim_token})
    read_data = _extract_mcp_json(read_res)
    assert float(read_data["lease_expires_at"]) > float(claim["lease_expires_at"]) + 450.0

    byok_payload = {
        "schema_version": "agent-extract-v4",
        "model": "claude-sonnet-4-6",
        "summary": "ByokGraphModule은 PersonalIndexNode를 멤버 개인 API 키로 임베딩한다.",
        "detail": _clean_adoc_detail("BYOK 인덱싱 명세", "ByokGraphModule은 *PersonalIndexNode* 를 멤버의 개인 키로 임베딩하여 저장한다."),
        "key_claims": ["ByokGraphModule embeds PersonalIndexNode with the member BYOK key."],
        "entities": [
            {"name": "ByokGraphModule", "type": "Framework", "worldview": "real", "aliases": [], "observations": ["Embeds using personal BYOK credentials"]},
            {"name": "PersonalIndexNode", "type": "Concept", "worldview": "real", "aliases": [], "observations": ["Stored in the member personal KB"]},
        ],
        "relations": [
            {"source": "ByokGraphModule", "target": "PersonalIndexNode", "type": "uses", "worldview": "real"},
        ],
    }

    _, dry_res = mcp_call(env.client, write_tok, "extract_submit", {"document_id": doc_id, "claim_token": claim_token, "expected_content_hash": content_hash, "payload": byok_payload, "dry_run": True})
    assert _extract_mcp_json(dry_res)["ok"] is True and _extract_mcp_json(dry_res)["committed"] is False
    # PP3 (owner decision PO8): the dry run makes the one batched embed_many call; the commit gets the vectors from the dry-run cache.
    assert len(stub_genai.embed_calls) == 1

    _, commit_res = mcp_call(env.client, write_tok, "extract_submit", {"document_id": doc_id, "claim_token": claim_token, "expected_content_hash": content_hash, "payload": byok_payload, "dry_run": False})
    committed = _extract_mcp_json(commit_res)
    assert committed["ok"] is True and committed["committed"] is True
    assert committed["extraction_status"] == "extracted"
    assert committed["entities_created"] == 2 and committed["relations_added"] == 1

    # All SDK client instantiations and embed_many calls used Charlie's personal key and NEVER the server admin key.
    assert stub_genai.created_keys and all(key == CHARLIE_BYOK_KEY for key in stub_genai.created_keys)
    assert SERVER_GEMINI_KEY not in stub_genai.created_keys
    assert len(stub_genai.embed_calls) == 1
    assert stub_genai.embed_calls[0]["api_key"] == CHARLIE_BYOK_KEY
    assert stub_genai.embed_calls[0]["is_batch"] is True
    assert stub_genai.embed_calls[0]["count"] == 2
    assert stub_genai.embed_calls[0]["model"] == EMBED_MODEL
    assert stub_genai.llm_calls == []

    # Verify stored vectors and service pool BYOK embed provider resolution.
    stored_vecs = _read_kb_embeddings(env, charlie.personal_kb_id)
    assert len(stored_vecs) == 2
    assert all(row["model"] == EMBED_MODEL and row["dim"] == GEMINI_EMBED_DEFAULT_DIM for row in stored_vecs)

    pool = IngestServicePool(env.settings, theme_manager=KnowledgeBaseManager(env.settings))
    charlie_svc = pool.get_service(charlie.personal_kb_id)
    assert charlie_svc.provider_context.source == "byok"
    assert isinstance(charlie_svc.embed_provider, GeminiProvider)
    assert charlie_svc.embed_provider._api_key == CHARLIE_BYOK_KEY
    assert SERVER_GEMINI_KEY not in stub_genai.created_keys
