"""테마별 임베딩 모델 고정 (설계 §10.4, P4 L4-a3).

- 첫 저장이 테마를 그 모델로 고정하고, 다른 모델 벡터는 들어가지 않는다.
- 검색은 고정 모델 행만 보고, 질의 모델이 다르면 벡터 결과가 없다.
- 고정되지 않은 레거시 테마는 전과 같다.
- 모델 미기록(``'claire'``) 행 백필은 멱등이다.
- re-embed 가 고정을 새 모델로 바꾼다.
"""

from __future__ import annotations

import os
import sqlite3
import time
from argparse import Namespace
from pathlib import Path

import pytest

from claire.core.config import get_settings
from claire.extract.resolver import resolve_or_create
from claire.ontology.base import Entity
from claire.retrieval.query import search
from claire.store import db as dbm
from claire.store.knowledge_base import KnowledgeBaseInfo, embed_mismatch
from claire.store.vectors import (
    MOCK_EMBED_MODEL,
    EmbeddingModelMismatch,
    VectorStore,
    pack_vector,
    read_embed_pin,
    resolve_embed_identity,
)


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for name in list(os.environ):
        if name.startswith("CLAIRE_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _conn(tmp_path: Path) -> sqlite3.Connection:
    conn = dbm.connect(tmp_path / "claire.db")
    dbm.init_db(conn)
    return conn


def _raw_put(conn: sqlite3.Connection, owner_id: str, vec: list[float], model: str | None, kb_id: int = 0) -> None:
    """고정 규칙을 거치지 않고 행을 넣는다(업그레이드 전 DB 재현용)."""
    conn.execute(
        "INSERT OR REPLACE INTO embeddings(owner_id,kb_id,dim,vector,model,updated_at) VALUES (?,?,?,?,?,?)",
        (owner_id, kb_id, len(vec), pack_vector(vec), model, time.time()),
    )
    conn.commit()


def _models(conn: sqlite3.Connection, kb_id: int = 0) -> dict[str, str | None]:
    return {
        r["owner_id"]: r["model"]
        for r in conn.execute("SELECT owner_id, model FROM embeddings WHERE kb_id=?", (kb_id,))
    }


class _FakeProvider:
    def __init__(self, name: str, embed_model: str, vec: list[float]) -> None:
        self.name = name
        self.embed_model = embed_model
        self._vec = vec

    def embed(self, text: str, *, task_type: str | None = None, title: str | None = None) -> list[float]:
        return list(self._vec)


def test_first_put_pins_theme(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    assert read_embed_pin(conn, 0) is None
    vs = VectorStore(conn, "brute")
    vs.put("e1", [1.0, 0.0], "model-a", embed_provider="gemini")
    pin = read_embed_pin(conn, 0)
    assert pin is not None and pin.model == "model-a" and pin.provider == "gemini"
    # 같은 모델은 계속 받는다. 고정은 바뀌지 않는다.
    vs.put("e2", [0.0, 1.0], "model-a", embed_provider="other")
    assert read_embed_pin(conn, 0) == pin


def test_other_model_vector_is_rejected(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    vs = VectorStore(conn, "brute")
    vs.put("e1", [1.0, 0.0], "model-a")
    with pytest.raises(EmbeddingModelMismatch):
        vs.put("e2", [1.0, 0.0], "model-b")
    # 모델 미기록 라벨도 고정 뒤에는 받지 않는다.
    with pytest.raises(EmbeddingModelMismatch):
        vs.put("e3", [1.0, 0.0], "claire")
    assert _models(conn) == {"e1": "model-a"}


def test_search_ignores_other_model_rows(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    vs = VectorStore(conn, "brute")
    vs.put("pinned", [1.0, 0.0], "model-a")
    _raw_put(conn, "foreign", [1.0, 0.0], "model-b")
    _raw_put(conn, "unknown", [1.0, 0.0], "claire")
    hits = dict(vs.search([1.0, 0.0], limit=10))
    assert set(hits) == {"pinned"}


def test_query_model_mismatch_returns_no_vector_hits(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    vs = VectorStore(conn, "brute")
    vs.put("e1", [1.0, 0.0], "model-a")
    assert vs.search([1.0, 0.0], query_model="model-b") == []
    assert [o for o, _ in vs.search([1.0, 0.0], query_model="model-a")] == ["e1"]


def test_hybrid_search_falls_back_to_fts_on_model_mismatch(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    ent = Entity(type="Tool", name="Ollama", observations=["local runner"], sources=["d1"])
    dbm.upsert_entity(conn, ent)
    vs = VectorStore(conn, "brute")
    vs.put(ent.id, [1.0, 0.0], "model-a")

    same = search(conn, vs, _FakeProvider("gemini", "model-a", [1.0, 0.0]), "Ollama",
                  summarize=False, kb_id=0)
    assert same.hits and "vec" in same.hits[0].via

    other = search(conn, vs, _FakeProvider("other-backend", "model-b", [1.0, 0.0]), "Ollama",
                   summarize=False, kb_id=0)
    assert other.hits and other.hits[0].entity.id == ent.id
    assert other.hits[0].via == ["fts"]


def test_legacy_unpinned_theme_behaves_as_before(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    _raw_put(conn, "a", [1.0, 0.0], "claire")
    _raw_put(conn, "b", [0.9, 0.1], "gemini-embedding-001")
    _raw_put(conn, "c", [0.0, 1.0], None)
    vs = VectorStore(conn, "brute")
    assert read_embed_pin(conn, 0) is None
    hits = [o for o, _ in vs.search([1.0, 0.0], limit=10)]
    assert set(hits) == {"a", "b", "c"}
    # 미고정이면 질의 모델로 거르지 않는다.
    assert {o for o, _ in vs.search([1.0, 0.0], limit=10, query_model="x")} == {"a", "b", "c"}
    # 모델 미기록 라벨로 저장해도 고정하지 않는다.
    vs.put("d", [1.0, 1.0], "claire")
    assert read_embed_pin(conn, 0) is None


def test_first_put_adopts_same_dim_legacy_rows(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    _raw_put(conn, "old2", [1.0, 0.0], "claire")
    _raw_put(conn, "old3", [1.0, 0.0, 0.0], "claire")
    vs = VectorStore(conn, "brute")
    vs.put("new", [0.5, 0.5], "model-a")
    assert _models(conn) == {"old2": "model-a", "old3": "claire", "new": "model-a"}
    assert {o for o, _ in vs.search([1.0, 0.0], limit=10)} == {"old2", "new"}


def test_pin_is_per_theme(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    conn.execute(
        "INSERT INTO knowledge_bases (id, seq, label, created_at, updated_at, account_id) VALUES (7, 7, 'T7', 0, 0, 1)"
    )
    conn.commit()
    VectorStore(conn, "brute", kb_id=0).put("e0", [1.0, 0.0], "model-a")
    VectorStore(conn, "brute", kb_id=7).put("e7", [1.0, 0.0], "model-b")
    assert read_embed_pin(conn, 0).model == "model-a"
    assert read_embed_pin(conn, 7).model == "model-b"


def test_backfill_is_idempotent_and_skips_unpinned(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    conn.execute(
        "INSERT INTO knowledge_bases (id, seq, label, created_at, updated_at, account_id) VALUES (7, 7, 'T7', 0, 0, 1)"
    )
    conn.execute("UPDATE knowledge_bases SET embed_model='model-a', embed_provider='gemini' WHERE id=7")
    conn.commit()
    _raw_put(conn, "p1", [1.0, 0.0], "model-a", kb_id=7)
    _raw_put(conn, "p2", [0.0, 1.0], "claire", kb_id=7)
    _raw_put(conn, "p3", [0.0, 1.0, 0.0], "claire", kb_id=7)  # 차원이 달라 다른 모델이 분명
    _raw_put(conn, "u1", [1.0, 0.0], "claire", kb_id=0)       # 미고정 테마: 건드리지 않는다

    assert dbm.backfill_embedding_models(conn) == 1
    conn.commit()
    assert _models(conn, 7) == {"p1": "model-a", "p2": "model-a", "p3": "claire"}
    assert _models(conn, 0) == {"u1": "claire"}

    assert dbm.backfill_embedding_models(conn) == 0
    dbm.init_db(conn)  # 재기동 경로도 멱등
    assert _models(conn, 7) == {"p1": "model-a", "p2": "model-a", "p3": "claire"}
    assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION
    # 미고정 관리자 테마의 검색 결과는 그대로 남는다.
    assert [o for o, _ in VectorStore(conn, "brute").search([1.0, 0.0])] == ["u1"]


def test_backfill_relabels_all_legacy_rows_when_pin_has_no_rows(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    _raw_put(conn, "a", [1.0, 0.0], "claire")
    _raw_put(conn, "b", [1.0, 0.0], None)
    conn.execute("UPDATE knowledge_bases SET embed_model='model-a' WHERE id=0")
    conn.commit()
    dbm.init_db(conn)
    assert _models(conn) == {"a": "model-a", "b": "model-a"}


def test_resolver_records_provider_embed_model(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    vs = VectorStore(conn, "brute")
    provider = _FakeProvider("gemini", "gemini-embedding-001", [0.3, 0.7])

    def _embed():
        return provider.embed("frame")

    res = resolve_or_create(conn, vs, name="Brand New", etype="Tool", aliases=[], observations=[],
                            document_id="d1", embed_fn=_embed)
    assert res.created
    assert _models(conn)[res.entity.id] == "gemini-embedding-001"
    pin = read_embed_pin(conn, 0)
    assert pin.model == "gemini-embedding-001" and pin.provider == "gemini"


def test_resolver_skips_vector_on_model_mismatch(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    vs = VectorStore(conn, "brute")
    seed = Entity(type="Tool", name="Seed", observations=[], sources=["d0"])
    dbm.upsert_entity(conn, seed)
    vs.put(seed.id, [1.0, 0.0], "model-a")

    res = resolve_or_create(conn, vs, name="Other Thing", etype="Tool", aliases=[], observations=[],
                            document_id="d1", embed_fn=lambda: [1.0, 0.0], embed_model="model-b")
    # 다른 공간의 질의는 벡터 후보를 내지 않는다(코사인 1.0 이어도 자동 머지 없음).
    assert res.created
    assert res.entity.id not in _models(conn)
    assert _models(conn) == {seed.id: "model-a"}


def test_resolve_embed_identity() -> None:
    assert resolve_embed_identity(_FakeProvider("gemini", "m1", [])) == ("gemini", "m1")

    class _Mock:
        name = "mock"

    assert resolve_embed_identity(_Mock()).model == MOCK_EMBED_MODEL


def test_embed_mismatch_helper() -> None:
    unpinned = KnowledgeBaseInfo(id=0, seq=0, label="t")
    assert embed_mismatch(unpinned, "gemini", "anything") is False
    pinned = KnowledgeBaseInfo(id=0, seq=0, label="t", embed_provider="gemini", embed_model="m1")
    assert embed_mismatch(pinned, "gemini", "m1") is False
    assert embed_mismatch(pinned, "gemini", "m2") is True
    assert embed_mismatch(pinned, "other-backend", "m1") is True
    assert embed_mismatch(pinned, "", "m1") is False
    legacy_provider = KnowledgeBaseInfo(id=0, seq=0, label="t", embed_model="m1")
    assert embed_mismatch(legacy_provider, "other-backend", "m1") is False


def test_reembed_replaces_pin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from claire.cli import cmd_reembed

    db_file = tmp_path / "claire.db"
    conn = _conn(tmp_path)
    e1 = Entity(type="Tool", name="ToolA", observations=["Fast"], sources=["d1"])
    e2 = Entity(type="Concept", name="ConceptB", observations=["Key"], sources=["d1"])
    dbm.upsert_entity(conn, e1)
    dbm.upsert_entity(conn, e2)
    vs = VectorStore(conn, "brute")
    vs.put(e1.id, [1.0, 0.0], "old-model", embed_provider="gemini")
    _raw_put(conn, "orphan-old", [0.0, 1.0], "old-model")
    conn.close()

    monkeypatch.setenv("CLAIRE_DB_PATH", str(db_file))
    monkeypatch.setenv("CLAIRE_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("CLAIRE_PROVIDER", "mock")
    get_settings.cache_clear()

    assert cmd_reembed(Namespace(limit=0, dry_run=True, theme=None)) == 0
    conn = dbm.connect(db_file)
    assert read_embed_pin(conn, 0).model == "old-model"
    conn.close()

    assert cmd_reembed(Namespace(limit=0, dry_run=False, theme=None)) == 0
    conn = dbm.connect(db_file)
    pin = read_embed_pin(conn, 0)
    assert pin.model == MOCK_EMBED_MODEL and pin.provider == "mock"
    assert _models(conn) == {e1.id: MOCK_EMBED_MODEL, e2.id: MOCK_EMBED_MODEL}
    # 새 고정 뒤에는 새 모델 벡터만 검색되고, 옛 모델은 거부된다.
    vs = VectorStore(conn, "brute")
    assert {o for o, _ in vs.search(vs.get(e1.id), limit=10)} == {e1.id, e2.id}
    with pytest.raises(EmbeddingModelMismatch):
        vs.put("late", [1.0, 0.0], "old-model")
    conn.close()


def test_e2e_shadow_backfill_dual_embed_calibrate_cutover_and_eos_degradation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """E2E test for v39 EOS lifecycle: gemini-embedding-001 pin -> Batch shadow backfill -> AED7 live dual-embed -> 4-tier calibration -> cutover -> post-EOS fail-closed FTS degradation."""
    from types import SimpleNamespace
    from claire.cli import cmd_reembed
    from claire.extract.resolver import resolve_or_create
    from claire.ontology.base import Document
    from claire.retrieval.query import search as hybrid_search
    from claire.store.vectors import mark_space_eos_retired, read_kb_embedding_spaces

    db_file = tmp_path / "e2e_lifecycle.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    doc = Document(id="d1", title="Seed Doc", raw_text="Claire lifecycle body", source_type="text")
    dbm.insert_document(conn, doc, kb_id=0)
    e1 = Entity(type="Model", name="LegacyAlpha", observations=["Initial alpha model"], sources=["d1"])
    e2 = Entity(type="Model", name="LegacyBeta", observations=["Initial beta model"], sources=["d1"])
    dbm.upsert_entity(conn, e1, kb_id=0)
    dbm.upsert_entity(conn, e2, kb_id=0)

    vs = VectorStore(conn, "brute", kb_id=0)
    v1_a = [1.0, 0.0] + [0.0] * 3070
    v1_b = [0.0, 1.0] + [0.0] * 3070
    vs.put(e1.id, v1_a, "gemini-embedding-001", 0, embed_provider="gemini")
    vs.put(e2.id, v1_b, "gemini-embedding-001", 0, embed_provider="gemini")
    conn.close()

    batch_calls: list[dict] = []

    class _FakeDualGeminiProvider:
        name = "gemini"
        embed_model = "gemini-embedding-2"

        def has_embed_capability(self) -> bool:
            return True

        def embed(self, text: str, *, task_type: str | None = None, title: str | None = None, model: str | None = None, output_dimensionality: int | None = None) -> list[float]:
            import hashlib

            eff_model = model or self.embed_model
            dim = int(output_dimensionality or 3072)
            digest = hashlib.sha256(f"{eff_model}:{title or ''}:{text}".encode("utf-8")).digest()
            offset = 4 if eff_model == "gemini-embedding-2" else 2
            vec = [0.0] * dim
            vec[offset] = (digest[0] + 1) / 256.0
            vec[offset + 1 + (digest[1] % 4)] = (digest[2] + 1) / 256.0
            return vec

        def embed_batch_job(self, items: list[str], *, task_type: str | None = None, titles: list[str | None] | None = None, model: str | None = None, output_dimensionality: int | None = None, **_kw) -> list[list[float]]:
            batch_calls.append({"count": len(items), "model": model, "dim": output_dimensionality})
            dim = int(output_dimensionality or 3072)
            out: list[list[float]] = []
            for idx, item in enumerate(items):
                t = titles[idx] if titles and idx < len(titles) else None
                out.append(self.embed(item, task_type=task_type, title=t, model=model, output_dimensionality=dim))
            return out

    fake_prov = _FakeDualGeminiProvider()
    monkeypatch.setenv("CLAIRE_DB_PATH", str(db_file))
    monkeypatch.setenv("CLAIRE_VAULT_PATH", str(tmp_path / "vault"))
    get_settings.cache_clear()
    monkeypatch.setattr("claire.ingest.service.IngestService", lambda _s: SimpleNamespace(provider=fake_prov))

    # 1. Start Batch API shadow backfill without cutover: active search stays on gemini-embedding-001.
    rc = cmd_reembed(Namespace(limit=0, dry_run=False, theme=None, target_space="google:gemini-embedding-2:3072:v2_prompt", mode="batch", calibrate=True, cutover=False, no_cutover=False))
    assert rc == 0
    assert batch_calls == [{"count": 2, "model": "gemini-embedding-2", "dim": 3072}]

    conn = dbm.connect(db_file)
    vs = VectorStore(conn, "brute", kb_id=0)
    active_sid, target_sid = read_kb_embedding_spaces(conn, 0)
    assert active_sid == "google:gemini-embedding-001:3072:v1_param"
    assert target_sid == "google:gemini-embedding-2:3072:v2_prompt"
    assert vs.count(0) == 2
    assert vs.count(0, space_id=target_sid) == 2
    assert {oid for oid, _ in vs.search([1.0, 0.0] + [0.0] * 3070, limit=10)} == {e1.id, e2.id}

    # 2. AED7 live dual-embed while shadow backfill is active: merging existing entity updates both spaces, and creating new entity writes both spaces.
    res_merge = resolve_or_create(conn, vs, name="LegacyAlpha", etype="Model", aliases=[], observations=["Fresh observation"], document_id="d1", embed_fn=lambda: fake_prov.embed("LegacyAlpha", title="LegacyAlpha", model="gemini-embedding-001"), kb_id=0, embed_model="gemini-embedding-001", embed_provider="gemini", provider=fake_prov)
    assert res_merge.created is False
    res_new = resolve_or_create(conn, vs, name="LiveGamma", etype="Model", aliases=[], observations=["Dual embedded entity"], document_id="d1", embed_fn=lambda: fake_prov.embed("LiveGamma", title="LiveGamma", model="gemini-embedding-001"), kb_id=0, embed_model="gemini-embedding-001", embed_provider="gemini", provider=fake_prov)
    assert res_new.created is True
    assert vs.count(0, space_id=active_sid) == 3
    assert vs.count(0, space_id=target_sid) == 3

    # 3. Calibrate & atomic cutover to gemini-embedding-2 (3072d).
    cal = vs.calibrate_theme_embeddings(0)
    assert cal["thresholds"] == {"auto_merge": 0.93, "verify": 0.72, "related": 0.70, "distinct": 0.55}
    assert cal["active"]["vector_count"] == 3 and cal["target"]["vector_count"] == 3 and cal["target"]["dim"] == 3072
    conn.close()

    assert cmd_reembed(Namespace(limit=0, dry_run=False, theme=None, target_space=None, mode="sync", calibrate=False, cutover=True, no_cutover=False)) == 0
    conn = dbm.connect(db_file)
    vs = VectorStore(conn, "brute", kb_id=0)
    active_after, target_after = read_kb_embedding_spaces(conn, 0)
    assert active_after == "google:gemini-embedding-2:3072:v2_prompt"
    assert target_after == ""
    assert read_embed_pin(conn, 0) == ("gemini", "gemini-embedding-2")
    assert conn.execute("SELECT COUNT(*) FROM embeddings WHERE kb_id=0 AND space_id != ?", (active_after,)).fetchone()[0] == 0

    # 4. C2 fail-closed EOS degradation + AED7 target-only dual-embed when active space is eos_retired.
    mark_space_eos_retired(conn, active_after)
    assert vs.search([0.6, 0.8] + [0.0] * 3070, limit=10) == []

    class _ExplodingQueryProvider:
        name = "gemini"
        embed_model = "gemini-embedding-2"

        def embed(self, *_a, **_kw):
            raise AssertionError("Retired active space must not invoke provider.embed during search")

    search_res = hybrid_search(conn, vs, _ExplodingQueryProvider(), "LiveGamma", summarize=False, kb_id=0)
    assert search_res.hits and search_res.hits[0].entity.id == res_new.entity.id
    assert search_res.hits[0].via == ["fts"]

    vs.start_shadow_backfill(0, target_model="gemini-embedding-2", embed_provider="gemini", dim=3072, target_space_id="google:gemini-embedding-2-next:3072:v2_prompt")
    conn.commit()
    res_eos = resolve_or_create(conn, vs, name="TargetOnlyDelta", etype="Model", aliases=[], observations=["EOS active skips primary embed"], document_id="d1", embed_fn=lambda: fake_prov.embed("TargetOnlyDelta", title="TargetOnlyDelta", model="gemini-embedding-2"), kb_id=0, embed_model="gemini-embedding-2", embed_provider="gemini", provider=fake_prov)
    assert res_eos.created is True
    assert vs.get(res_eos.entity.id, 0, space_id="google:gemini-embedding-2-next:3072:v2_prompt") is not None
    assert conn.execute("SELECT COUNT(*) FROM embeddings WHERE owner_id=? AND space_id=?", (res_eos.entity.id, active_after)).fetchone()[0] == 0
    conn.close()


# --- EMD1 rule 3: the model of a knowledge base comes from its active space ---------------------------


def test_kb_embed_pin_uses_the_pin_that_the_provider_can_serve(tmp_path: Path) -> None:
    from claire.store.vectors import EmbedPin, kb_embed_pin

    conn = _conn(tmp_path)
    base = EmbedPin("gemini", "gemini-embedding-001")
    assert kb_embed_pin(conn, 0, base) == base  # no pin: the fixed model
    VectorStore(conn, "brute").put("e1", [1.0, 0.0], "gemini-embedding-2", embed_provider="gemini")
    assert kb_embed_pin(conn, 0, base) == ("gemini", "gemini-embedding-2")
    assert kb_embed_pin(conn, 0, EmbedPin("mock", MOCK_EMBED_MODEL)) == ("mock", MOCK_EMBED_MODEL)  # another provider cannot make these vectors
    conn.execute("UPDATE knowledge_bases SET embed_model='another-model' WHERE id=0")
    assert kb_embed_pin(conn, 0, base) == base  # a model that the Gemini provider does not serve


class _PinnedSpaceProvider:
    """A Gemini-like provider whose own model is the fixed model. It records the model of each embedding call."""

    name = "gemini"
    embed_provider = "gemini"
    embed_model = "gemini-embedding-001"

    def __init__(self) -> None:
        self.models: list[str | None] = []

    def has_embed_capability(self) -> bool:
        return True

    def embed(self, text: str, *, task_type: str | None = None, title: str | None = None, model: str | None = None, output_dimensionality: int | None = None) -> list[float]:
        self.models.append(model)
        return [1.0, 0.0] if "Ollama" in text else [0.0, 1.0]


def test_hybrid_search_uses_the_model_of_the_knowledge_base(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    ent = Entity(type="Tool", name="Ollama", observations=["local runner"], sources=["d1"])
    dbm.upsert_entity(conn, ent)
    vs = VectorStore(conn, "brute")
    vs.put(ent.id, [1.0, 0.0], "gemini-embedding-2", embed_provider="gemini")
    provider = _PinnedSpaceProvider()

    res = search(conn, vs, provider, "Ollama", summarize=False, kb_id=0)
    assert provider.models == ["gemini-embedding-2"]
    assert res.hits and "vec" in res.hits[0].via


def test_ingest_into_a_knowledge_base_pinned_to_another_model_keeps_vectors(tmp_path: Path) -> None:
    """A knowledge base pinned to gemini-embedding-2 on a server with the fixed model gemini-embedding-001: the ingest embeds with the pin, finds vector candidates, and stores the vector of a new entity."""
    from claire.core.config import Settings
    from claire.extract.provider import ExtractedEntity, ExtractionResult, MockProvider
    from claire.ingest.service import IngestService

    db_file = tmp_path / "claire.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    seed = Entity(type="Tool", name="Ollama", observations=["local model runner"], sources=["d0"])
    dbm.upsert_entity(conn, seed)
    VectorStore(conn, "brute").put(seed.id, [1.0, 0.0], "gemini-embedding-2", embed_provider="gemini")
    conn.close()

    class _Provider(MockProvider):
        name = "gemini"
        embed_provider = "gemini"
        embed_model = "gemini-embedding-001"

        def __init__(self) -> None:
            super().__init__()
            self.models: list[str | None] = []

        def has_embed_capability(self) -> bool:
            return True

        def extract(self, doc, ontology_block: str = "", **kwargs) -> ExtractionResult:
            result = ExtractionResult(summary="A note about local runners.", key_claims=[], entities=[ExtractedEntity(name="Brand New Runner", type="Tool", observations=["a new tool"])], relations=[], model="mock", prompt_version="mock-1")
            result.raw_response = result.model_dump_json(exclude={"raw_response", "model", "prompt_version"})
            return result

        def embed(self, text: str, *, task_type: str | None = None, title: str | None = None, model: str | None = None, output_dimensionality: int | None = None) -> list[float]:
            self.models.append(model)
            return [0.6, 0.8]

    settings = Settings(_env_file=None, db_path=str(db_file), vault_path=str(tmp_path / "vault"), data_dir=str(tmp_path / "data"), provider="mock")
    service = IngestService(settings=settings)
    provider = _Provider()
    service.provider = provider
    report = service.ingest("Brand New Runner is a new tool for local models. " * 8, source="test")
    assert report.error is None, report.error

    conn = dbm.connect(db_file)
    try:
        assert provider.models and set(provider.models) == {"gemini-embedding-2"}
        rows = dict(conn.execute("SELECT e.name, m.model FROM entities e JOIN embeddings m ON m.owner_id=e.id WHERE e.kb_id=0").fetchall())
        assert rows == {"Ollama": "gemini-embedding-2", "Brand New Runner": "gemini-embedding-2"}
        assert read_embed_pin(conn, 0) == ("gemini", "gemini-embedding-2")
    finally:
        conn.close()
