"""단위 테스트: Multi-Tier Safe Gating 해소기, 롤백 메커니즘 및 파이프라인 연동 검증.

검증 항목:
1. passes_hard_invariants: 타입 불일치, 2글자 모호 약어, 버전 충돌 차단
2. _execute_reversible_merge: 롤백 페이로드 생성 및 의사결정 기록
3. rollback_resolution: 롤백 페이로드를 사용한 엔티티 상태 무손실 원복
4. resolve_or_create: 5단계 게이트별(exact, alias, acronym, vector, judge, new) Decision 생성
5. pipeline 통합: 문서 적재 시 documents.meta["resolution_log"] 보관 및 document_detail 조회 검증
"""

from __future__ import annotations

import sqlite3

import pytest

from claire.extract.decision import ResolutionDecision, get_resolution_log_from_meta, rollback_resolution
from claire.extract.resolver import (
    ResolutionResult,
    _execute_reversible_merge,
    passes_hard_invariants,
    resolve_or_create,
)
from claire.ingest.pipeline import IngestReport, ingest
from claire.ontology.base import Document, Entity
from claire.store import db as dbm
from claire.store.queries import document_detail
from claire.store.vectors import VectorStore


def _init_memory_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    dbm.init_db(conn)
    return conn


def test_passes_hard_invariants():
    # 1) 타입 검증
    assert passes_hard_invariants("Docker", "Tool", "Podman", "Tool") is True
    assert passes_hard_invariants("Claude 3.5 Sonnet", "Model", "Claude Code", "Tool") is False
    # provisional 타입은 허용
    assert passes_hard_invariants("NewThing", "CustomType", "OldThing", "Tool", provisional=True) is True

    # 2) 2글자 약어 검증
    assert passes_hard_invariants("AI", "Concept", "Artificial Intelligence", "Concept") is False
    assert passes_hard_invariants("MCP", "Concept", "Model Context Protocol", "Concept") is True

    # 3) 버전 토큰 충돌 검증
    assert passes_hard_invariants("vSphere 8.0", "Product", "vSphere 7.0", "Product") is False
    assert passes_hard_invariants("ESXi 8.0 U2", "Product", "ESXi 7.0", "Product") is False
    assert passes_hard_invariants("vSphere 8.0", "Product", "vSphere 8.0", "Product") is True

    # 4) 동일 정규화 이름은 추출 타입 편차(Concept vs Person, Tool vs Framework 등) 통과
    assert passes_hard_invariants("개척자", "Concept", "개척자", "Person") is True
    assert passes_hard_invariants("Docker", "Tool", "Docker", "Framework") is True

    # 5) 범용 타입(Concept/Note) 상호 호환 검증
    assert passes_hard_invariants("아하", "Concept", "Aha", "Person") is True


def test_execute_reversible_merge_and_rollback():
    conn = _init_memory_db()
    ent = Entity(
        type="Tool",
        name="Letta",
        aliases=["MemGPT_Original"],
        observations=["Initial memory server"],
        sources=["doc_init"],
    )
    dbm.upsert_entity(conn, ent)

    # Reversible Merge 실행
    merged_ent, decision = _execute_reversible_merge(
        conn,
        cand=ent,
        name="Letta CLI",
        aliases=["MemGPT_Alias_New"],
        observations=["Updated observation"],
        document_id="doc_new",
        stage="exact_match",
        score=1.0,
        reason="Test merge",
    )

    assert "MemGPT_Alias_New" in merged_ent.aliases
    assert "Updated observation" in merged_ent.observations
    assert "doc_new" in merged_ent.sources
    assert decision.decision == "MERGE"
    assert decision.target_entity_id == ent.id
    assert decision.rollback_payload is not None
    assert decision.rollback_payload["added_aliases"] == ["MemGPT_Alias_New"]
    assert decision.rollback_payload["added_observations"] == ["Updated observation"]
    assert decision.rollback_payload["added_source"] == "doc_new"

    # Rollback 실행: 원래 상태로 복원되는지 검증
    ok = rollback_resolution(conn, decision)
    assert ok is True

    restored = dbm.get_entity(conn, ent.id, kb_id=dbm.ANY_KB)
    assert restored is not None
    assert "MemGPT_Alias_New" not in restored.aliases
    assert "MemGPT_Original" in restored.aliases
    assert "Updated observation" not in restored.observations
    assert "Initial memory server" in restored.observations
    assert "doc_new" not in restored.sources
    assert "doc_init" in restored.sources


def test_resolve_or_create_safe_gating_verdicts():
    conn = _init_memory_db()
    vstore = VectorStore(conn, "brute")

    # 1. Gate 1: Exact match
    e1 = Entity(type="Tool", name="Claude Code", aliases=[], observations=[], sources=["doc_1"])
    dbm.upsert_entity(conn, e1)

    res1 = resolve_or_create(
        conn, vstore,
        name="claude code", etype="Tool", aliases=[], observations=[], document_id="doc_2",
    )
    assert res1.created is False
    assert res1.entity.id == e1.id
    assert res1.decision is not None
    assert res1.decision.stage == "exact_match"
    assert res1.decision.decision == "MERGE"

    # 2. Gate 2: Hard invariant 차단 (버전 충돌)
    e2 = Entity(type="Product", name="vSphere 7.0", aliases=[], observations=[], sources=["doc_1"])
    dbm.upsert_entity(conn, e2)
    vstore.put(e2.id, [1.0, 0.0], "test")

    # 높은 벡터 유사도(1.0)를 제공하더라도 버전이 8.0 vs 7.0으로 충돌하므로 병합 금지
    res2 = resolve_or_create(
        conn, vstore,
        name="vSphere 8.0", etype="Product", aliases=[], observations=[], document_id="doc_2",
        embed_fn=lambda: [1.0, 0.0], embed_model="test",
    )
    assert res2.created is True  # 독립 노드로 생성됨
    assert res2.decision is not None
    assert res2.decision.decision == "CREATE_NEW"

    # 3. Gate 4: LLM Judge 경계선 판정
    e3 = Entity(type="Framework", name="Letta", aliases=[], observations=["Agent memory"], sources=["doc_1"])
    dbm.upsert_entity(conn, e3)
    # Match the test@2d embedding space pinned at step 2; keep e3 orthogonal to e2 with borderline 0.8 cosine to [0.6, 0.8].
    vstore.put(e3.id, [0.0, 1.0], "test")

    # borderline 점수(0.8) & judge가 SAME 반환
    res3 = resolve_or_create(
        conn, vstore,
        name="Agent Memory Server", etype="Framework", aliases=[], observations=[], document_id="doc_3",
        embed_fn=lambda: [0.6, 0.8],
        embed_model="test",
        judge_fn=lambda nm, et, obs, cand: True,
    )
    assert res3.created is False
    assert res3.entity.id == e3.id
    assert res3.decision is not None
    assert res3.decision.stage == "borderline_llm_judge"
    assert res3.decision.decision == "MERGE"


def test_resolve_or_create_exact_and_alias_match_with_type_refinement():
    """Verify exact normalized name and alias matches merge across type variances without creating duplicate nodes."""
    conn = _init_memory_db()
    vstore = VectorStore(conn, "brute")

    # 1. Exact match with type difference (existing=Person, new=Concept)
    e1 = Entity(type="Person", name="개척자", aliases=["Trailblazer"], observations=["Seed trailblazer"], sources=["doc_1"])
    dbm.upsert_entity(conn, e1)

    res1 = resolve_or_create(
        conn, vstore,
        name="개척자", etype="Concept", aliases=["Trailblazer"], observations=["New observation"], document_id="doc_2",
    )
    assert res1.created is False
    assert res1.entity.id == e1.id
    assert res1.decision.stage == "exact_match"
    assert res1.decision.decision == "MERGE"
    assert res1.entity.type == "Person"  # Preserves specific Person over generic Concept
    assert len(dbm.find_entities_by_name_or_alias(conn, "개척자", kb_id=dbm.ANY_KB)) == 1

    # 2. Alias match with localized name (existing=Person with Aha, new=Concept with name '아하' and alias 'Aha')
    e2 = Entity(type="Person", name="Aha", aliases=["환락의 에이언즈"], observations=["Aeon of Elation"], sources=["doc_1"])
    dbm.upsert_entity(conn, e2)

    res2 = resolve_or_create(
        conn, vstore,
        name="아하", etype="Concept", aliases=["Aha", "환락의 에이언즈"], observations=["한국어 관찰"], document_id="doc_3",
    )
    assert res2.created is False
    assert res2.entity.id == e2.id
    assert res2.decision.stage == "alias_match"
    assert res2.decision.decision == "MERGE"
    assert "아하" in res2.entity.aliases
    assert "doc_3" in res2.entity.sources
    assert len(dbm.find_entities_by_name_or_alias(conn, "aha", kb_id=dbm.ANY_KB)) == 1

    # 3. Type refinement from generic Concept to specific Person, and rollback verification
    e3 = Entity(type="Concept", name="카프카", aliases=[], observations=["Generic concept"], sources=["doc_1"])
    dbm.upsert_entity(conn, e3)

    res3 = resolve_or_create(
        conn, vstore,
        name="카프카", etype="Person", aliases=["Kafka"], observations=["Stellaron Hunter leader"], document_id="doc_4",
    )
    assert res3.created is False
    assert res3.entity.id == e3.id
    assert res3.entity.type == "Person"  # Refined from Concept to Person
    assert res3.decision.rollback_payload["prev_type"] == "Concept"

    ok = rollback_resolution(conn, res3.decision)
    assert ok is True
    restored = dbm.get_entity(conn, e3.id, kb_id=dbm.ANY_KB)
    assert restored.type == "Concept"  # Reverted back to Concept


def test_pipeline_decision_stream_and_heatmap_integration(tmp_path):
    conn = _init_memory_db()
    vstore = VectorStore(conn, "brute")

    from claire.extract.provider import MockProvider

    provider = MockProvider()

    doc = Document(
        url="https://example.com/claire-arch",
        title="Claire Architecture",
        raw_text="A knowledge graph from a corpus with Claude Code CLI and Letta framework.",
        source_type="web",
        content_hash="hash-arch-001",
    )

    def _fetch_doc(url, *args, **kwargs):
        return doc

    report = ingest(
        "https://example.com/claire-arch",
        conn=conn,
        provider=provider,
        vstore=vstore,
        fetch_fn=_fetch_doc,
    )

    assert report.error is None
    assert report.document_id is not None
    assert report.has_decision_stream is True
    assert not hasattr(report, "heatmap_matrix")

    # DB에 documents.meta["resolution_log"]가 안전하게 보관되었는지 검증
    doc_row = dbm.get_document(conn, report.document_id, kb_id=dbm.ANY_KB)
    assert doc_row is not None
    assert doc_row.meta is not None
    assert doc_row.meta["has_decision_stream"] is True
    decisions = get_resolution_log_from_meta(doc_row.meta)
    assert len(decisions) > 0

    # document_detail API 쿼리에서도 정상 노출되는지 검증
    detail = document_detail(conn, report.document_id)
    assert detail is not None
    assert detail["has_decision_stream"] is True
    assert len(detail["resolution_log"]) == len(decisions)


def test_rollback_resolution_api_route(tmp_path):
    from starlette.testclient import TestClient
    from claire.api import server
    from claire.core.config import Settings
    from claire.ingest.service import IngestService
    from tests.auth_helpers import bearer_headers

    db_path = tmp_path / "claire.db"
    settings = Settings(
        db_path=str(db_path),
        environment="development",
        fqdn="127.0.0.1:8765",
    )
    owner_headers = bearer_headers(db_path, scope="owner")
    svc = IngestService(settings)
    app = server.create_app(settings, svc)
    client = TestClient(app, base_url=settings.public_url)

    # 1. 시드 엔티티 및 문서 적재
    conn = dbm.connect(db_path)
    try:
        dbm.init_db(conn)
        ent = Entity(
            type="Tool",
            name="Claude Code",
            aliases=["Claude-CLI"],
            observations=["Base tool observation"],
            sources=["doc_base"],
        )
        dbm.upsert_entity(conn, ent)

        doc = Document(
            id="doc_merge_test",
            url="https://example.com/test",
            title="Test Doc",
            source_type="web",
            raw_text="Test",
            meta={
                "has_decision_stream": True,
                "resolution_log": [
                    {
                        "entity": "Claude Code CLI",
                        "stage": "exact_match",
                        "decision": "MERGE",
                        "candidate": "Claude Code",
                        "score": 1.0,
                        "target_entity_id": ent.id,
                        "rollback_payload": {
                            "added_aliases": ["Claude Code CLI"],
                            "added_observations": ["New observation from doc"],
                            "added_source": "doc_merge_test",
                        },
                    }
                ],
            },
        )
        dbm.insert_document(conn, doc)
        # 병합된 상태 시뮬레이션
        ent.aliases.append("Claude Code CLI")
        ent.observations.append("New observation from doc")
        ent.sources.append("doc_merge_test")
        dbm.upsert_entity(conn, ent)
        conn.commit()
    finally:
        conn.close()

    # 2. 롤백 API 호출 (성공 케이스)
    resp = client.post(
        "/resolution/rollback",
        json={"document_id": "doc_merge_test", "entity": "Claude Code CLI"},
        headers=owner_headers,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["entity"] == "Claude Code CLI"

    # 3. 롤백 후 엔티티 상태 검증: 추가된 alias 및 observation이 원자적으로 제거되었는지 확인
    with dbm.connect(db_path) as conn:
        restored = dbm.get_entity(conn, ent.id, kb_id=dbm.ANY_KB)
        assert restored is not None
        assert "Claude Code CLI" not in restored.aliases
        assert "Claude-CLI" in restored.aliases
        assert "New observation from doc" not in restored.observations
        assert "Base tool observation" in restored.observations
        assert "doc_merge_test" not in restored.sources

        # doc.meta["resolution_log"]도 ROLLED_BACK으로 갱신되었는지 확인
        doc_row = dbm.get_document(conn, "doc_merge_test", kb_id=dbm.ANY_KB)
        assert doc_row is not None
        log_item = doc_row.meta["resolution_log"][0]
        assert log_item["decision"] == "ROLLED_BACK"
        assert log_item["rolled_back"] is True
        assert "롤백됨" in log_item["reason"]

    # 4. 이미 롤백된 대상에 대해 재호출 시 적절히 거부되는지 확인
    resp2 = client.post(
        "/resolution/rollback",
        json={"document_id": "doc_merge_test", "entity": "Claude Code CLI"},
        headers=owner_headers,
    )
    assert resp2.status_code == 200
    assert resp2.json()["ok"] is False


def test_ingest_stream_emits_decision_events_without_heatmap(tmp_path):
    import json
    from types import SimpleNamespace
    from starlette.testclient import TestClient
    from claire.api import server
    from claire.core.config import Settings
    from claire.extract.provider import emit_progress
    from tests.auth_helpers import bearer_headers

    class StreamingTestService:
        def __init__(self, s):
            self.settings = s
            self.provider = SimpleNamespace(name="mock")

        def ingest(self, payload, **kwargs):
            # 1. Progress message
            emit_progress("원문 분석 중…")
            # 2. Real-time decision event
            emit_progress({
                "stage": "decision",
                "entity": "vSphere 8",
                "decision": "CREATE_NEW",
                "candidate": "vSphere 7",
                "score": 0.85,
                "reason": "버전 불일치 불변식 차단",
            })
            return IngestReport(
                document_id="doc_stream_test",
                entities_created=1,
                has_decision_stream=True,
            )

    db_path = tmp_path / "claire.db"
    settings = Settings(
        db_path=str(db_path),
        environment="development",
        fqdn="127.0.0.1:8765",
    )
    owner_headers = bearer_headers(db_path, scope="owner")
    svc = StreamingTestService(settings)
    app = server.create_app(settings, svc)
    client = TestClient(app, base_url=settings.public_url)

    resp = client.post(
        "/ingest-stream",
        json={"payload": "https://example.com/test", "extraction_mode": "provider", "renditions": []},
        headers=owner_headers,
    )
    assert resp.status_code == 200
    events = [json.loads(line) for line in resp.text.splitlines() if line.strip()]

    stages = [ev.get("stage") for ev in events if "stage" in ev]
    assert "work" in stages
    assert "decision" in stages
    assert "heatmap_matrix" not in stages

    decision_ev = next(ev for ev in events if ev.get("stage") == "decision")
    assert decision_ev["entity"] == "vSphere 8"
    assert decision_ev["decision"] == "CREATE_NEW"

    done_ev = next(ev for ev in events if ev.get("done") is True)
    assert done_ev["result"]["document_id"] == "doc_stream_test"
    assert done_ev["result"]["has_decision_stream"] is True
    assert "heatmap_matrix" not in done_ev["result"]


def test_get_resolution_decisions_global_api_route(tmp_path):
    from starlette.testclient import TestClient
    from claire.api import server
    from claire.core.config import Settings
    from claire.ingest.service import IngestService
    from tests.auth_helpers import bearer_headers

    db_path = tmp_path / "claire.db"
    settings = Settings(
        db_path=str(db_path),
        environment="development",
        fqdn="127.0.0.1:8765",
    )
    readonly_headers = bearer_headers(db_path, scope="readonly")
    svc = IngestService(settings)
    app = server.create_app(settings, svc)
    client = TestClient(app, base_url=settings.public_url)

    # 1. 2개 문서에 각각 다른 엔티티 해소 결정 시드
    with dbm.connect(db_path) as conn:
        dbm.init_db(conn)
        d1 = Document(
            id="doc_alpha",
            url="https://example.com/alpha",
            title="Alpha Architecture",
            fetched_at=1700000000,
            meta={
                "has_decision_stream": True,
                "resolution_log": [
                    {
                        "entity": "Kubernetes",
                        "stage": "exact_match",
                        "decision": "MERGE",
                        "candidate": "K8s",
                        "score": 1.0,
                        "reason": "정규화 일치",
                    }
                ],
            },
        )
        d2 = Document(
            id="doc_beta",
            url="https://example.com/beta",
            title="Beta Hypervisor",
            fetched_at=1700001000,
            meta={
                "has_decision_stream": True,
                "resolution_log": [
                    {
                        "entity": "ESXi 8",
                        "stage": "hard_invariant",
                        "decision": "CREATE_NEW",
                        "candidate": "ESXi 7",
                        "score": 0.88,
                        "reason": "메이저 버전 충돌 불변식 차단",
                    }
                ],
            },
        )
        dbm.insert_document(conn, d1)
        dbm.insert_document(conn, d2)
        conn.commit()

    # 2. GET /resolution/decisions 조회 (Read 권한으로 접근 가능)
    resp = client.get(
        "/resolution/decisions?limit=10",
        headers=readonly_headers,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    decisions = data["decisions"]
    assert len(decisions) == 2

    # 전역 집계 검증: 각 결정에 출처 문서 정보가 온전히 포함되었는지 확인
    entities = {d["entity"] for d in decisions}
    assert "Kubernetes" in entities
    assert "ESXi 8" in entities

    k8s_dec = next(d for d in decisions if d["entity"] == "Kubernetes")
    assert k8s_dec["document_id"] == "doc_alpha"
    assert k8s_dec["document_title"] == "Alpha Architecture"
    assert k8s_dec["decision"] == "MERGE"

    esxi_dec = next(d for d in decisions if d["entity"] == "ESXi 8")
    assert esxi_dec["document_id"] == "doc_beta"
    assert esxi_dec["document_title"] == "Beta Hypervisor"
    assert esxi_dec["decision"] == "CREATE_NEW"





# --- 검토 증거: 후보 추적 (docs/implementation/GRAPH_BUNDLE_REVIEW.md §2) ---


def _fixed_thresholds(monkeypatch):
    # adaptive centering 을 끄고 코사인 원값으로 대역을 고정한다
    import claire.extract.resolver as resolver_mod

    monkeypatch.setattr(resolver_mod, "_get_tier_thresholds", lambda: (0.93, 0.72, 0.70, 0.55, False))


def _seed_with_vector(conn, vstore, ent: Entity, vec: list[float]) -> Entity:
    dbm.upsert_entity(conn, ent)
    vstore.put(ent.id, vec, "claire")
    return ent


def test_candidate_trace_records_invariant_reject_and_judge_different(monkeypatch):
    _fixed_thresholds(monkeypatch)
    conn = _init_memory_db()
    vstore = VectorStore(conn, "brute")
    org = _seed_with_vector(conn, vstore, Entity(type="Org", name="Docker Inc", sources=["doc_1"]), [0.9, 0.4359, 0.0])
    rival = _seed_with_vector(
        conn, vstore, Entity(type="Tool", name="Podman", observations=["container runtime"], sources=["doc_1"]),
        [0.8, 0.6, 0.0],
    )

    judged: list[str] = []

    def _judge(nm, et, obs, cand, aliases=None):
        judged.append(cand.name)
        return False

    res = resolve_or_create(
        conn, vstore,
        name="Docker", etype="Tool", aliases=["docker engine"], observations=["container platform"],
        document_id="doc_2", embed_fn=lambda: [1.0, 0.0, 0.0], judge_fn=_judge,
    )

    assert res.created is True
    dec = res.decision
    assert dec.decision == "CREATE_NEW"
    by_id = {c["id"]: c for c in dec.candidates}
    assert by_id[org.id]["outcome"] == "invariant_reject"
    assert by_id[org.id]["origin"] == "vector"
    assert by_id[org.id]["type"] == "Org"
    assert by_id[rival.id]["outcome"] == "judge_different"
    assert by_id[rival.id]["score"] == pytest.approx(0.8, abs=1e-4)
    assert by_id[rival.id]["cand_obs_count"] == 1
    assert by_id[rival.id]["judge_ms"] >= 0.0
    assert judged == ["Podman"]
    assert dec.input_snapshot == {
        "name": "Docker",
        "type": "Tool",
        "aliases": ["docker engine"],
        "observations": ["container platform"],
        "provisional": False,
    }
    assert dec.gate_params["auto"] == 0.93
    assert dec.gate_params["borderline"] == 0.72
    assert dec.gate_params["embedding_dim"] == 3
    assert dec.gate_params["embedding_hash_fallback"] is False

    restored = ResolutionDecision.from_dict(dec.to_dict())
    assert restored.candidates == dec.candidates
    assert restored.input_snapshot == dec.input_snapshot
    assert restored.gate_params == dec.gate_params


def test_candidate_trace_marks_not_reached_after_judge_merge(monkeypatch):
    _fixed_thresholds(monkeypatch)
    conn = _init_memory_db()
    vstore = VectorStore(conn, "brute")
    letta = _seed_with_vector(conn, vstore, Entity(type="Framework", name="Letta", sources=["doc_1"]), [0.85, 0.5268, 0.0])
    other = _seed_with_vector(conn, vstore, Entity(type="Framework", name="LlamaIndex", sources=["doc_1"]), [0.75, 0.6614, 0.0])

    res = resolve_or_create(
        conn, vstore,
        name="Agent Memory Server", etype="Framework", aliases=[], observations=[], document_id="doc_2",
        embed_fn=lambda: [1.0, 0.0, 0.0], judge_fn=lambda nm, et, obs, cand: cand.name == "Letta",
    )

    assert res.entity.id == letta.id
    dec = res.decision
    assert dec.stage == "borderline_llm_judge"
    assert [c["outcome"] for c in dec.candidates] == ["judge_same", "not_reached"]
    rest = dec.candidates[1]
    assert rest["id"] == other.id
    # The pre-merge state names the candidate that the loop did not reach (2026-11-20)
    assert rest["name"] == other.name and rest["type"] == other.type
    assert rest["score"] == pytest.approx(0.75, abs=1e-4)


def _three_borderline_candidates(conn, vstore) -> list[Entity]:
    return [
        _seed_with_vector(conn, vstore, Entity(type="Framework", name="Letta", sources=["doc_1"]), [0.85, 0.5268, 0.0]),
        _seed_with_vector(conn, vstore, Entity(type="Framework", name="LlamaIndex", sources=["doc_1"]), [0.80, 0.6, 0.0]),
        _seed_with_vector(conn, vstore, Entity(type="Framework", name="Haystack", sources=["doc_1"]), [0.75, 0.6614, 0.0]),
    ]


def test_judge_calls_of_one_decision_run_at_the_same_time(monkeypatch):
    import threading

    _fixed_thresholds(monkeypatch)
    conn = _init_memory_db()
    vstore = VectorStore(conn, "brute")
    cands = _three_borderline_candidates(conn, vstore)
    all_started = threading.Barrier(3, timeout=5.0)
    threads: set[str] = set()

    def _judge(nm, et, obs, cand, aliases=None):
        threads.add(threading.current_thread().name)
        all_started.wait()
        return False

    res = resolve_or_create(
        conn, vstore, name="Agent Memory Server", etype="Framework", aliases=[], observations=[], document_id="doc_2",
        embed_fn=lambda: [1.0, 0.0, 0.0], judge_fn=_judge,
    )

    assert res.created is True
    assert res.decision is not None and res.decision.candidates is not None
    assert [(c["id"], c["outcome"]) for c in res.decision.candidates] == [(c.id, "judge_different") for c in cands]
    assert all(c["judge_ms"] >= 0.0 for c in res.decision.candidates)
    assert len(threads) == 3 and all(t.startswith("entity-judge") for t in threads)


def test_parallel_judge_gives_the_decision_of_the_calls_in_sequence(monkeypatch):
    _fixed_thresholds(monkeypatch)
    conn = _init_memory_db()
    vstore = VectorStore(conn, "brute")
    cands = _three_borderline_candidates(conn, vstore)

    def _judge(nm, et, obs, cand, aliases=None):
        if cand.name == "Haystack":
            raise RuntimeError("a call after the merge")
        return cand.name == "LlamaIndex"

    res = resolve_or_create(
        conn, vstore, name="Agent Memory Server", etype="Framework", aliases=[], observations=[], document_id="doc_2",
        embed_fn=lambda: [1.0, 0.0, 0.0], judge_fn=_judge,
    )

    assert res.entity.id == cands[1].id
    assert res.decision is not None and res.decision.candidates is not None
    assert res.decision.stage == "borderline_llm_judge"
    assert [c["outcome"] for c in res.decision.candidates] == ["judge_different", "judge_same", "not_reached"]
    assert res.relational_candidates == [(cands[0].id, pytest.approx(0.85, abs=1e-4))]


def test_parallel_judge_raises_the_first_error_in_candidate_order(monkeypatch):
    _fixed_thresholds(monkeypatch)
    conn = _init_memory_db()
    vstore = VectorStore(conn, "brute")
    _three_borderline_candidates(conn, vstore)

    def _judge(nm, et, obs, cand, aliases=None):
        if cand.name == "LlamaIndex":
            raise RuntimeError("policy")
        return False

    with pytest.raises(RuntimeError, match="policy"):
        resolve_or_create(
            conn, vstore, name="Agent Memory Server", etype="Framework", aliases=[], observations=[], document_id="doc_2",
            embed_fn=lambda: [1.0, 0.0, 0.0], judge_fn=_judge,
        )


def test_one_judge_worker_calls_in_sequence_and_stops_at_the_merge(monkeypatch):
    _fixed_thresholds(monkeypatch)
    conn = _init_memory_db()
    vstore = VectorStore(conn, "brute")
    cands = _three_borderline_candidates(conn, vstore)
    called: list[str] = []

    def _judge(nm, et, obs, cand, aliases=None):
        called.append(cand.name)
        return cand.name == "LlamaIndex"

    res = resolve_or_create(
        conn, vstore, name="Agent Memory Server", etype="Framework", aliases=[], observations=[], document_id="doc_2",
        embed_fn=lambda: [1.0, 0.0, 0.0], judge_fn=_judge, judge_workers=1,
    )

    assert res.entity.id == cands[1].id
    assert called == ["Letta", "LlamaIndex"]


def test_candidate_trace_no_judge_and_hash_fallback_flag(monkeypatch):
    _fixed_thresholds(monkeypatch)
    from claire.extract.provider import MockProvider

    hash_vec = MockProvider().embed("Mimalloc")
    conn = _init_memory_db()
    vstore = VectorStore(conn, "brute")
    # FTS 토큰 겹침으로만 후보가 되도록 이름을 겹치고, 벡터는 각자의 해시 폴백을 쓴다
    cand = _seed_with_vector(
        conn, vstore, Entity(type="Tool", name="Mimalloc Allocator", sources=["doc_1"]),
        MockProvider().embed("Mimalloc Allocator"),
    )

    res = resolve_or_create(
        conn, vstore,
        name="Mimalloc", etype="Tool", aliases=[], observations=[], document_id="doc_2",
        embed_fn=lambda: list(hash_vec),
    )

    dec = res.decision
    assert dec.decision == "CREATE_NEW"
    assert dec.candidates[0]["id"] == cand.id
    assert dec.candidates[0]["outcome"] == "no_judge"
    assert dec.gate_params["embedding_hash_fallback"] is True


def test_candidate_trace_absent_for_deterministic_gate(monkeypatch):
    _fixed_thresholds(monkeypatch)
    conn = _init_memory_db()
    vstore = VectorStore(conn, "brute")
    dbm.upsert_entity(conn, Entity(type="Tool", name="Claude Code", sources=["doc_1"]))

    res = resolve_or_create(
        conn, vstore, name="claude code", etype="Tool", aliases=[], observations=[], document_id="doc_2",
    )

    assert res.decision.stage == "exact_match"
    assert res.decision.candidates is None
    assert res.decision.input_snapshot is None
    assert res.decision.gate_params is None


# --- EXTRACTION_PATH_PARITY_DESIGN.md PP3: a judge with no answer, and the reference of an agent extraction ---


def test_judge_without_answer_has_the_flow_of_different(monkeypatch):
    _fixed_thresholds(monkeypatch)
    conn = _init_memory_db()
    vstore = VectorStore(conn, "brute")
    cands = _three_borderline_candidates(conn, vstore)

    res = resolve_or_create(
        conn, vstore, name="Agent Memory Server", etype="Framework", aliases=[], observations=[], document_id="doc_2",
        embed_fn=lambda: [1.0, 0.0, 0.0], judge_fn=lambda nm, et, obs, cand, aliases=None: None,
    )

    # No answer: no merge, the outcome `agent_unanswered`, and each candidate stays a cross-link candidate (Section 9.3 item 3).
    assert res.created is True
    assert res.decision is not None and res.decision.candidates is not None
    assert [(c["id"], c["outcome"]) for c in res.decision.candidates] == [(c.id, "agent_unanswered") for c in cands]
    assert [cid for cid, _ in res.relational_candidates] == [c.id for c in cands]

    # A SAME after a candidate with no answer merges as after DIFFERENT (a new database: the first call created an entity that the search finds).
    conn = _init_memory_db()
    vstore = VectorStore(conn, "brute")
    cands = _three_borderline_candidates(conn, vstore)
    mixed = resolve_or_create(
        conn, vstore, name="Agent Memory Server", etype="Framework", aliases=[], observations=[], document_id="doc_3",
        embed_fn=lambda: [1.0, 0.0, 0.0], judge_fn=lambda nm, et, obs, cand, aliases=None: True if cand.name == "LlamaIndex" else None, judge_workers=1,
    )
    assert mixed.entity.id == cands[1].id
    assert mixed.decision is not None and mixed.decision.candidates is not None
    assert [c["outcome"] for c in mixed.decision.candidates] == ["agent_unanswered", "judge_same", "not_reached"]


def test_reference_is_the_first_borderline_candidate_with_origin_reference(monkeypatch):
    _fixed_thresholds(monkeypatch)
    conn = _init_memory_db()
    vstore = VectorStore(conn, "brute")
    cands = _three_borderline_candidates(conn, vstore)
    # The vector search and the FTS search do not find this entity.
    referenced = Entity(type="Framework", name="Zebrafish Store", sources=["doc_1"])
    dbm.upsert_entity(conn, referenced)
    asked: list[str] = []

    def _judge(nm, et, obs, cand, aliases=None):
        asked.append(cand.name)
        return False

    res = resolve_or_create(
        conn, vstore, name="Agent Memory Server", etype="Framework", aliases=[], observations=[], document_id="doc_2",
        embed_fn=lambda: [1.0, 0.0, 0.0], judge_fn=_judge, judge_workers=1, reference_entity_id=referenced.id,
    )

    # The reference is first, thus the judge cap (MAX_JUDGE = 3) never drops it; the last vector candidate gets the cap.
    assert asked == ["Zebrafish Store", "Letta", "LlamaIndex"]
    assert res.created is True and res.decision is not None and res.decision.candidates is not None
    trace = res.decision.candidates
    assert (trace[0]["id"], trace[0]["origin"], trace[0]["score"], trace[0]["outcome"]) == (referenced.id, "reference", None, "judge_different")
    assert [(c["id"], c["outcome"]) for c in trace[1:]] == [(cands[0].id, "judge_different"), (cands[1].id, "judge_different"), (cands[2].id, "judge_cap")]

    # A SAME answer for the reference merges with a decision of the resolver (stage `borderline_llm_judge`), not a blind merge (a new database: the first call created an entity that the search finds).
    conn = _init_memory_db()
    vstore = VectorStore(conn, "brute")
    _three_borderline_candidates(conn, vstore)
    dbm.upsert_entity(conn, referenced)
    merged = resolve_or_create(
        conn, vstore, name="Agent Memory Server", etype="Framework", aliases=["AMS"], observations=["new note"], document_id="doc_3",
        embed_fn=lambda: [1.0, 0.0, 0.0], judge_fn=lambda nm, et, obs, cand, aliases=None: cand.id == referenced.id, reference_entity_id=referenced.id,
    )
    assert merged.entity.id == referenced.id
    assert merged.decision is not None and merged.decision.stage == "borderline_llm_judge" and merged.decision.score is None
    assert "reference candidate" in merged.decision.reason
    stored = dbm.get_entity(conn, referenced.id, kb_id=dbm.ANY_KB)
    assert stored is not None and "AMS" in stored.aliases and "new note" in stored.observations and "doc_3" in stored.sources


def test_reference_found_by_the_search_keeps_its_score_and_goes_first(monkeypatch):
    _fixed_thresholds(monkeypatch)
    conn = _init_memory_db()
    vstore = VectorStore(conn, "brute")
    cands = _three_borderline_candidates(conn, vstore)
    asked: list[str] = []

    def _judge(nm, et, obs, cand, aliases=None):
        asked.append(cand.name)
        return False

    res = resolve_or_create(
        conn, vstore, name="Agent Memory Server", etype="Framework", aliases=[], observations=[], document_id="doc_2",
        embed_fn=lambda: [1.0, 0.0, 0.0], judge_fn=_judge, judge_workers=1, reference_entity_id=cands[2].id,
    )
    assert asked == ["Haystack", "Letta", "LlamaIndex"]
    assert res.decision is not None and res.decision.candidates is not None
    first = res.decision.candidates[0]
    assert (first["id"], first["origin"], first["score"]) == (cands[2].id, "vector", pytest.approx(0.75, abs=1e-4))


def test_reference_does_not_change_gate_one_and_gate_two(monkeypatch):
    _fixed_thresholds(monkeypatch)
    conn = _init_memory_db()
    vstore = VectorStore(conn, "brute")
    exact = Entity(type="Tool", name="Claude Code", sources=["doc_1"])
    other = Entity(type="Tool", name="Other Tool", sources=["doc_1"])
    person = Entity(type="Person", name="Some Person", sources=["doc_1"])
    for ent in (exact, other, person):
        dbm.upsert_entity(conn, ent)

    # Gate 1: the exact name match merges, also when the extraction names another entity.
    res = resolve_or_create(conn, vstore, name="claude code", etype="Tool", aliases=[], observations=[], document_id="doc_2", judge_fn=lambda *a, **k: True, reference_entity_id=other.id)
    assert res.entity.id == exact.id and res.decision is not None and res.decision.stage == "exact_match"

    # Gate 2: a referenced entity of a disjoint type is refused before the judge.
    asked: list[str] = []
    refused = resolve_or_create(conn, vstore, name="Unrelated Thing", etype="Tool", aliases=[], observations=[], document_id="doc_3", judge_fn=lambda nm, et, obs, cand, aliases=None: asked.append(cand.name) or True, reference_entity_id=person.id)
    assert refused.created is True and asked == []
    assert refused.decision is not None and refused.decision.candidates is not None
    assert (refused.decision.candidates[0]["id"], refused.decision.candidates[0]["origin"], refused.decision.candidates[0]["outcome"]) == (person.id, "reference", "invariant_reject")


def test_an_entity_of_the_other_worldview_is_no_candidate_and_same_as_needs_a_real_entity(monkeypatch):
    """I1 and I2 of KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md: a stored entity of the other worldview is no candidate before any model call (Gate 1 and the vector candidates), a not-judged entity merges and takes the judged worldview (U8), and `same_as` stays only on an entity whose effective worldview is `real`."""
    _fixed_thresholds(monkeypatch)
    conn = _init_memory_db()
    vstore = VectorStore(conn, "brute")
    fictional_same_name = Entity(type="Tool", name="Gizmo X", worldview="fictional", sources=["doc_1"])
    dbm.upsert_entity(conn, fictional_same_name)
    fictional_auto = _seed_with_vector(conn, vstore, Entity(type="Tool", name="Widget Prime", worldview="fictional", sources=["doc_1"]), [0.96, 0.28, 0.0])
    fictional_borderline = _seed_with_vector(conn, vstore, Entity(type="Tool", name="Sprocket Nine", worldview="fictional", sources=["doc_1"]), [0.85, 0.5268, 0.0])
    unjudged = Entity(type="Tool", name="Gadget Y", props={"same_as": ["wd:Q7"]}, sources=["doc_1"])
    dbm.upsert_entity(conn, unjudged)
    asked: list[str] = []

    def _judge(nm, et, obs, cand, aliases=None):
        asked.append(cand.name)
        return True

    # Gate 1: the same name of the other worldview does not merge.
    gate_one = resolve_or_create(conn, vstore, name="Gizmo X", etype="Tool", aliases=[], observations=["A real product"], document_id="doc_2", judge_fn=_judge, worldview="real")
    assert gate_one.created is True and gate_one.entity.id != fictional_same_name.id and gate_one.entity.worldview == "real"

    # The vector candidates of the other worldview go to no auto merge and to no judge.
    vector = resolve_or_create(conn, vstore, name="Lathe Model", etype="Tool", aliases=[], observations=["A real machine"], document_id="doc_3", embed_fn=lambda: [1.0, 0.0, 0.0], judge_fn=_judge, worldview="real")
    assert vector.created is True and vector.entity.worldview == "real" and asked == []
    assert vector.decision is not None and vector.decision.candidates is not None
    outcomes = {c["id"]: c["outcome"] for c in vector.decision.candidates}
    assert outcomes[fictional_auto.id] == "worldview_reject" and outcomes[fictional_borderline.id] == "worldview_reject"

    # A not-judged entity merges, takes the judged worldview, and drops `same_as` because it is now `fictional`.
    merged = resolve_or_create(conn, vstore, name="Gadget Y", etype="Tool", aliases=[], observations=["A device in a novel"], document_id="doc_4", props={"same_as": ["wd:Q8"]}, worldview="fictional")
    assert merged.created is False and merged.entity.id == unjudged.id and merged.entity.worldview == "fictional"
    assert "same_as" not in merged.entity.props
    stored = dbm.get_entity(conn, unjudged.id, kb_id=dbm.ANY_KB)
    assert stored is not None and stored.worldview == "fictional" and "same_as" not in stored.props

    # A new entity keeps `same_as` only when it is `real`.
    real_new = resolve_or_create(conn, vstore, name="Real Gadget", etype="Tool", aliases=[], observations=[], document_id="doc_5", props={"same_as": ["wd:Q42"]}, worldview="real")
    fictional_new = resolve_or_create(conn, vstore, name="Dream Gadget", etype="Tool", aliases=[], observations=[], document_id="doc_5", props={"same_as": ["wd:Q43"]}, worldview="fictional")
    unjudged_new = resolve_or_create(conn, vstore, name="Unknown Gadget", etype="Tool", aliases=[], observations=[], document_id="doc_5", props={"same_as": ["wd:Q44"]}, worldview=None)
    assert real_new.entity.props["same_as"] == ["wd:Q42"]
    assert "same_as" not in fictional_new.entity.props and "same_as" not in unjudged_new.entity.props
    assert (fictional_new.entity.worldview, unjudged_new.entity.worldview) == ("fictional", None)


def test_colon_spacing_lookup_and_gate_alias_matching(monkeypatch):
    from claire.ontology.base import canonical_punct_norm, norm_lookup_variants

    _fixed_thresholds(monkeypatch)
    for raw in ("리버스 : 1999", "리버스: 1999", "리버스:1999", "리버스：1999"):
        assert canonical_punct_norm(raw) == "리버스: 1999"
    assert canonical_punct_norm("https://a") == "https://a"
    assert norm_lookup_variants("") == ()
    assert norm_lookup_variants("Docker") == ("docker",)
    variants = norm_lookup_variants("리버스: 1999")
    assert set(variants) >= {"리버스: 1999", "리버스 : 1999", "리버스:1999", "리버스：1999", "리버스 ： 1999"}

    assert passes_hard_invariants(
        "Reverse: 1999",
        "CreativeWork",
        "리버스 : 1999",
        "Tool",
        cand_aliases=["《重返未来：1999》", "Reverse: 1999"],
    ) is True
    assert passes_hard_invariants("Game 2", "CreativeWork", "Game 1", "Tool", cand_aliases=["Game 2"]) is False
    assert passes_hard_invariants("Docker", "Tool", "Docker Engine", "Framework") is False
    assert passes_hard_invariants("Reverse: 1999", "Person", "리버스 : 1999", "Tool", cand_aliases=["Reverse: 1999"]) is False

    conn = _init_memory_db()
    vstore = VectorStore(conn, "brute")
    existing = Entity(
        id="ent_f45a6f413efa",
        type="Tool",
        name="리버스 : 1999",
        aliases=["《重返未来：1999》", "Reverse: 1999"],
        observations=["Existing game"],
        sources=["doc_1"],
        worldview=None,
    )
    dbm.upsert_entity(conn, existing)

    for probe in ("리버스: 1999", "리버스:1999", "리버스：1999", "reverse:1999"):
        found = dbm.find_entities_by_name_or_alias(conn, probe, kb_id=dbm.ANY_KB)
        assert [e.id for e in found] == [existing.id]

    merged = resolve_or_create(
        conn,
        vstore,
        name="Reverse: 1999",
        etype="CreativeWork",
        aliases=["리버스: 1999"],
        observations=["Mobile RPG"],
        document_id="doc_2",
        worldview="real",
    )
    assert merged.created is False
    assert merged.entity.id == existing.id
    assert merged.entity.type == "CreativeWork"
    assert merged.entity.worldview == "real"
    assert merged.decision is not None and merged.decision.stage == "exact_match"

    # Gate 1b rejects conflicting version tokens even when alias matches.
    v1_ent = Entity(type="Tool", name="Studio 1.0", aliases=["Studio"], sources=["doc_1"])
    dbm.upsert_entity(conn, v1_ent)
    v2_res = resolve_or_create(conn, vstore, name="Studio 2.0", etype="Tool", aliases=["Studio"], observations=[], document_id="doc_2")
    assert v2_res.created is True and v2_res.entity.id != v1_ent.id

    # Gate 2 vector candidate passes hard invariants via cand_aliases.
    vec_ent = _seed_with_vector(
        conn,
        vstore,
        Entity(type="Tool", name="리버스 : 1999", aliases=["Reverse: 1999"], sources=["doc_3"]),
        [1.0, 0.0, 0.0],
    )
    vec_res = resolve_or_create(
        conn,
        vstore,
        name="Reverse: 1999 Alias",
        etype="CreativeWork",
        aliases=[],
        observations=[],
        document_id="doc_4",
        embed_fn=lambda: [0.85, 0.5268, 0.0],
        embed_model="claire",
        judge_fn=lambda nm, et, obs, cand, aliases=None: cand.id == vec_ent.id,
    )
    assert vec_res.created is False and vec_res.entity.id == vec_ent.id
