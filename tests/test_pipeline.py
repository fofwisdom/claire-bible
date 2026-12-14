"""M1/M2 파이프라인 테스트 — 네트워크/토큰 없이 mock provider + 주입 fetch 로 검증.

핵심 검증: dedup, 엔티티 적재, **기존 그래프와의 연결(머지)**, 관계 검증/적재, provisional/proposal, vault export.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from claire.extract.provider import (
    ExtractedEntity,
    ExtractedRelation,
    ExtractionResult,
    MockProvider,
)
from claire.ingest.normalize import canonicalize_url, content_hash
from claire.ingest.pipeline import ingest
from claire.ingest.router import classify
from claire.ontology.base import Document
from claire.store import db as dbm
from claire.store.vectors import VectorStore


def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    dbm.init_db(conn)
    return conn


# --- normalize / router ---

def test_canonicalize_url():
    a = canonicalize_url("https://www.Example.com/Path/?utm_source=x&id=2#frag")
    assert a == "https://example.com/Path?id=2"
    assert canonicalize_url("https://x.com/a/") == "https://x.com/a"


def test_canonicalize_converges_equivalent_forms():
    """같은 자료에 도달하는 여러 URL 형태가 하나의 canonical 로 수렴(중복 방지 핵심)."""
    canon = "https://example.com/article"
    # 모바일/amp prefix, 기본포트, http/https, www, index 파일, 끝슬래시, 추적파라미터
    variants = [
        "https://www.example.com/article",
        "https://m.example.com/article/",
        "https://amp.example.com/article",
        "http://example.com:80/article" if False else "https://example.com:443/article",
        "https://example.com/article/index.html",
        "https://example.com/article?fbclid=abc&gclid=xyz",
        "https://example.com/article?utm_id=1&mc_cid=2",
        "https://example.com/article?twclid=2821hxqgrkdniixyr54kcc2lxa",
    ]
    for v in variants:
        assert canonicalize_url(v) == canon, v
    # http 는 scheme 이 보존되므로 https 와 다른 키(서버 redirect 가 effective_url 로 수렴시킴)
    assert canonicalize_url("http://example.com/article") == "http://example.com/article"
    # 서로 다른 글은 합쳐지지 않는다(false-positive 방지).
    assert canonicalize_url("https://example.com/other") != canon


def test_canonicalize_arxiv_versions():
    """arxiv 버전/형식 변형 → 정본 /abs/<id> 로 수렴(중복 적재 방지)."""
    base = "https://arxiv.org/abs/2606.17551"
    for v in [
        "https://arxiv.org/abs/2606.17551v1",
        "https://arxiv.org/abs/2606.17551v3",
        "https://arxiv.org/pdf/2606.17551",
        "https://arxiv.org/pdf/2606.17551v2",
        "https://arxiv.org/pdf/2606.17551v2.pdf",
        "https://www.arxiv.org/abs/2606.17551v1",
    ]:
        assert canonicalize_url(v) == base, v
    # 구형 식별자(archive/number)도 버전만 제거.
    assert canonicalize_url("https://arxiv.org/abs/hep-th/9901001v2") == \
        "https://arxiv.org/abs/hep-th/9901001"
    # 다른 논문은 그대로 구분.
    assert canonicalize_url("https://arxiv.org/abs/2606.99999") != base


def test_content_hash_stable():
    assert content_hash("a  b") == content_hash(" a b ")
    assert content_hash("a") != content_hash("b")


def test_router_classify():
    assert classify("https://youtu.be/abc") == "youtube"
    assert classify("https://x.com/u/status/1") == "xcom"
    assert classify("https://share.google/zzz") == "share_link"
    assert classify("https://geeknews.io/post") == "web"
    assert classify("그냥 키워드") == "text"


# --- pipeline with mock provider + injected fetch ---

def _fetch_doc(doc: Document):
    return lambda payload: doc


def test_ingest_emits_progress_events(tmp_path: Path):
    """웹 적재(ingest-stream)용 진행 메시지가 provider 진행 콜백으로 흐른다(fetch→추출 단계).

    콜백 미설정 시 emit_progress 는 no-op(CLI/텔레그램 경로 무영향). 여기선 콜백을 걸어
    파이프라인이 단계 메시지를 흘리는지(스트림 계약) 확인한다."""
    from claire.extract.provider import set_progress_callback

    conn = _db()
    vstore = VectorStore(conn, "brute")
    doc = Document(url="https://example.com/post", title="Post",
                   raw_text="A knowledge graph from a corpus. " * 10,
                   source_type="web", content_hash="h-prog")
    msgs: list[str] = []
    set_progress_callback(msgs.append)
    try:
        rep = ingest("x", conn=conn, provider=MockProvider(), vstore=vstore,
                     source="web", fetch_fn=_fetch_doc(doc))
    finally:
        set_progress_callback(None)
    assert rep.document_id and rep.error is None
    assert any("원문 가져오는 중" in m for m in msgs), msgs
    assert any("구조화 추출" in m for m in msgs), msgs
    # prefetched 경로(링크 확장)는 재fetch 안 하므로 "원문 가져오는 중" 을 내지 않는다.
    msgs2: list[str] = []
    conn2 = _db()
    set_progress_callback(msgs2.append)
    try:
        ingest("x", conn=conn2, provider=MockProvider(), vstore=VectorStore(conn2, "brute"),
               source="expand:d1", fetch_fn=_fetch_doc(doc), prefetched=doc)
    finally:
        set_progress_callback(None)
    assert not any("원문 가져오는 중" in m for m in msgs2), msgs2


def test_ingest_watch_classification(tmp_path: Path):
    """[주기 재확인] 신규 1차 적재 시 classify_watch(mock)가 watch 설정 — 벤치/순위는 on,
    일반 글은 off, 링크 확장 자식은 판단 자체를 건너뜀(watch_enabled NULL=미판단)."""
    conn = _db()
    vstore = VectorStore(conn, "brute")
    p = MockProvider()
    bench = Document(url="https://x/lb", title="LLM Leaderboard 리더보드",
                     raw_text="순위표 1위 A 2위 B " * 20, source_type="web", content_hash="b1")
    ingest("x", conn=conn, provider=p, vstore=vstore, source="web", fetch_fn=_fetch_doc(bench))
    blog = Document(url="https://x/blog", title="어떤 블로그 글",
                    raw_text="평범한 본문 설명입니다 " * 20, source_type="web", content_hash="g1")
    ingest("x", conn=conn, provider=p, vstore=vstore, source="web", fetch_fn=_fetch_doc(blog))
    child = Document(url="https://x/child", title="자식 문서",
                     raw_text="리더보드 순위 " * 20, source_type="web", content_hash="c1")
    ingest("x", conn=conn, provider=p, vstore=vstore, source="expand:parent",
           fetch_fn=_fetch_doc(child))

    def we(h):
        return conn.execute("SELECT watch_enabled FROM documents WHERE content_hash=?",
                            (h,)).fetchone()["watch_enabled"]
    assert we("b1") == 1     # 리더보드 → watch on
    assert we("g1") == 0     # 일반 글 → off
    assert we("c1") is None  # 링크 확장 자식 → 판단 건너뜀(미판단)


def test_ingest_text_creates_entities(tmp_path: Path):
    conn = _db()
    vstore = VectorStore(conn, "brute")
    doc = Document(
        url="https://github.com/safishamsi/graphify",
        title="Graphify",
        raw_text="A knowledge graph generator from any corpus.",
        source_type="web",
        content_hash="h-graphify",
    )
    rep = ingest("x", conn=conn, provider=MockProvider(), vstore=vstore,
                 fetch_fn=_fetch_doc(doc))
    assert rep.error is None
    assert rep.entities_created >= 1
    assert rep.relations_added >= 1  # repo -authored_by-> org


def test_dedup_second_ingest_is_skipped():
    conn = _db()
    vstore = VectorStore(conn, "brute")
    doc = Document(title="Dup", raw_text="same", source_type="text", content_hash="dup1")
    p = MockProvider()
    r1 = ingest("x", conn=conn, provider=p, vstore=vstore, fetch_fn=_fetch_doc(doc))
    r2 = ingest("x", conn=conn, provider=p, vstore=vstore, fetch_fn=_fetch_doc(doc))
    assert not r1.duplicate and r2.duplicate
    assert dbm.counts(conn)["documents"] == 1


def test_same_canonical_url_updates_in_place(tmp_path: Path):
    """같은 canonical_url + 다른 content_hash → 중복 노드도 skip도 아닌 in-place 갱신."""
    conn = _db()
    vstore = VectorStore(conn, "brute")
    d1 = Document(url="https://github.com/a/b", canonical_url="https://github.com/a/b",
                  title="v1", raw_text="first version about Foo",
                  source_type="web", content_hash="h1")
    r1 = ingest("x", conn=conn, provider=MockProvider(), vstore=vstore,
                fetch_fn=_fetch_doc(d1))
    assert r1.error is None and not r1.duplicate and not r1.updated
    doc_id = r1.document_id

    d2 = Document(url="https://github.com/a/b", canonical_url="https://github.com/a/b",
                  title="v2", raw_text="updated version about Foo and Bar",
                  source_type="web", content_hash="h2")
    r2 = ingest("x", conn=conn, provider=MockProvider(), vstore=vstore,
                fetch_fn=_fetch_doc(d2))
    assert r2.updated is True and not r2.duplicate
    assert r2.document_id == doc_id                  # 같은 문서 in-place
    assert dbm.counts(conn)["documents"] == 1         # 중복 노드 안 생김
    row = dbm.get_document_row(conn, doc_id, kb_id=dbm.ANY_KB)
    assert row["content_hash"] == "h2" and row["title"] == "v2"


def _long(seed: str, n: int = 120) -> str:
    """min_len(500) 을 넘는 충분히 긴 본문 — 근사중복 게이트 대상이 되게."""
    return " ".join(f"{seed}{i}" for i in range(n))


def test_near_dup_gate_ignores_short_and_partial():
    """짧은 글·partial(x.com 트윗 등)은 근사중복 게이트 대상에서 제외 → 오병합 방지."""
    conn = _db()
    vstore = VectorStore(conn, "brute")
    # 짧은 두 트윗: 공통 토큰이 많아도 합쳐지면 안 됨.
    t1 = Document(url="https://x.com/a/1", canonical_url="https://x.com/a/1",
                  title="x.com post", raw_text="https://x.com/a/status/1 great AI thread",
                  source_type="xcom", content_hash="t1", partial=True)
    t2 = Document(url="https://x.com/b/2", canonical_url="https://x.com/b/2",
                  title="x.com post", raw_text="https://x.com/b/status/2 great AI thread",
                  source_type="xcom", content_hash="t2", partial=True)
    ingest("x", conn=conn, provider=MockProvider(), vstore=vstore, fetch_fn=_fetch_doc(t1))
    r2 = ingest("x", conn=conn, provider=MockProvider(), vstore=vstore, fetch_fn=_fetch_doc(t2))
    assert not r2.duplicate
    assert dbm.counts(conn)["documents"] == 2


def test_distinct_long_docs_not_merged():
    """충분히 길지만 내용이 다른 두 글은 근사중복으로 합쳐지지 않는다(false-positive 방지)."""
    conn = _db()
    vstore = VectorStore(conn, "brute")
    d1 = Document(url="https://s/1", canonical_url="https://s/1", title="A",
                  raw_text="apple banana " + _long("alpha"),
                  source_type="web", content_hash="ca")
    d2 = Document(url="https://s/2", canonical_url="https://s/2", title="B",
                  raw_text="quantum chromodynamics " + _long("beta"),
                  source_type="web", content_hash="cb")
    ingest("x", conn=conn, provider=MockProvider(), vstore=vstore, fetch_fn=_fetch_doc(d1))
    r2 = ingest("x", conn=conn, provider=MockProvider(), vstore=vstore, fetch_fn=_fetch_doc(d2))
    assert not r2.duplicate
    assert dbm.counts(conn)["documents"] == 2


def test_minhash_estimate_and_signature():
    from claire.ingest.normalize import minhash_estimate, minhash_signature

    a = minhash_signature("the quick brown fox jumps over the lazy dog repeatedly today")
    b = minhash_signature("the quick brown fox jumps over the lazy dog repeatedly today now")
    c = minhash_signature("completely unrelated text about cooking pasta and tomato sauce here")
    assert a and b and c
    assert minhash_estimate(a, b) >= 0.8     # 거의 같은 글
    assert minhash_estimate(a, c) < 0.3      # 다른 글
    assert minhash_signature("a") is not None  # 짧아도 토큰셋 폴백
    assert minhash_signature("   ") is None    # 토큰 없으면 None


def test_different_canonical_url_creates_new():
    conn = _db()
    vstore = VectorStore(conn, "brute")
    d1 = Document(url="https://x/1", canonical_url="https://x/1", title="A",
                  raw_text="aaa", source_type="web", content_hash="ha")
    d2 = Document(url="https://x/2", canonical_url="https://x/2", title="B",
                  raw_text="bbb", source_type="web", content_hash="hb")
    ingest("x", conn=conn, provider=MockProvider(), vstore=vstore, fetch_fn=_fetch_doc(d1))
    r2 = ingest("x", conn=conn, provider=MockProvider(), vstore=vstore,
                fetch_fn=_fetch_doc(d2))
    assert not r2.updated and not r2.duplicate
    assert dbm.counts(conn)["documents"] == 2


def test_existing_node_gets_linked_across_documents():
    """핵심 가치: 같은 엔티티가 두 자료에 나오면 하나로 수렴(머지)된다."""
    conn = _db()
    vstore = VectorStore(conn, "brute")

    class P(MockProvider):
        def __init__(self, ents, rels=None):
            self._ents = ents
            self._rels = rels or []

        def extract(self, doc, ontology_block=None, **kwargs):
            return ExtractionResult(
                summary="s",
                entities=[ExtractedEntity(**e) for e in self._ents],
                relations=[ExtractedRelation(**r) for r in self._rels],
            )

    d1 = Document(title="Doc1", raw_text="t1", source_type="text", content_hash="c1")
    d2 = Document(title="Doc2", raw_text="t2", source_type="text", content_hash="c2")

    p1 = P([{"name": "Claude Code", "type": "Tool", "observations": ["from doc1"]}])
    r1 = ingest("x", conn=conn, provider=p1, vstore=vstore, fetch_fn=_fetch_doc(d1))
    assert r1.entities_created == 1

    # 두번째 문서에서 같은 이름(대소문자 다름) → 기존 노드에 연결
    p2 = P([{"name": "claude code", "type": "Tool", "observations": ["from doc2"]}])
    r2 = ingest("x", conn=conn, provider=p2, vstore=vstore, fetch_fn=_fetch_doc(d2))
    assert r2.entities_linked == 1
    assert r2.entities_created == 0
    assert dbm.counts(conn)["entities"] == 1  # 수렴
    ent = dbm.all_entities(conn, kb_id=dbm.ANY_KB)[0]
    assert "from doc1" in ent.observations and "from doc2" in ent.observations
    assert len(ent.sources) == 2


def test_relation_domain_range_rejection_and_proposal():
    conn = _db()
    vstore = VectorStore(conn, "brute")

    class P(MockProvider):
        def extract(self, doc, ontology_block=None, **kwargs):
            return ExtractionResult(
                summary="s",
                entities=[
                    ExtractedEntity(name="RepoX", type="Repo"),
                    ExtractedEntity(name="ToolY", type="Tool"),
                    ExtractedEntity(name="ThingZ", type="Gadget",
                                    proposed_type="gadget"),
                ],
                relations=[
                    # authored_by 의 range 는 Person/Org. Tool 타겟 → 거부
                    ExtractedRelation(source="RepoX", target="ToolY", type="authored_by"),
                    # provisional 관계 타입
                    ExtractedRelation(source="RepoX", target="ToolY",
                                      type="forks_from", proposed_type="forks_from"),
                ],
            )

    doc = Document(title="D", raw_text="t", source_type="text", content_hash="ck")
    rep = ingest("x", conn=conn, provider=P(), vstore=vstore, fetch_fn=_fetch_doc(doc))
    assert rep.relations_rejected >= 1   # authored_by 거부
    assert rep.relations_added >= 1      # forks_from(provisional) 적재
    assert rep.proposals >= 1            # gadget + forks_from 제안 기록
    # provisional 엔티티 플래그
    gz = [e for e in dbm.all_entities(conn, kb_id=dbm.ANY_KB) if e.name == "ThingZ"][0]
    assert gz.provisional


def test_fetch_error_reported():
    conn = _db()
    vstore = VectorStore(conn, "brute")

    def boom(_payload):
        raise RuntimeError("network down")

    rep = ingest("x", conn=conn, provider=MockProvider(), vstore=vstore, fetch_fn=boom)
    assert rep.error and "network down" in rep.error
    assert dbm.counts(conn)["documents"] == 0


def test_ingest_detail_failure_recorded():
    """render_detail 이 예외를 발생시켰을 때 report.detail_rendered 가 False 이고 detail_error 가 기록되는지 검증."""
    conn = _db()
    vstore = VectorStore(conn, "brute")

    class FailingDetailProvider(MockProvider):
        def render_detail(self, doc, format="md", focus=None, **kwargs):
            raise RuntimeError("Detail rendering timed out (300s)")

    doc = Document(
        title="Doc with detail error",
        raw_text="Valid body text",
        source_type="text",
        content_hash="c_err",
    )
    rep = ingest(
        "payload_err",
        conn=conn,
        provider=FailingDetailProvider(),
        vstore=vstore,
        fetch_fn=lambda _: doc,
    )

    assert rep.error is None  # 전체 적재 자체는 성공
    assert rep.detail_rendered is False
    assert "Detail rendering timed out" in (rep.detail_error or "")
    summary = rep.telegram_summary()
    assert "⚠️ 부분 적재 (본문 가독 상세 생성 실패)" in summary
    assert "Detail rendering timed out" in summary

    # DB에 문서는 저장되었지만 detail 은 비어있어야 함
    stored = dbm.get_document(conn, rep.document_id, kb_id=dbm.ANY_KB)
    assert stored is not None
    assert dbm.get_document_detail(conn, rep.document_id) is None


def test_reingest_same_canonical_url_clears_stale_additional_renditions():
    """Overwriting raw_text via same canonical_url clears stale additional renditions and tombstones published rendition objects."""
    from claire.store import accounts as accounts_store
    from claire.store import document_renditions as renditions_store
    from claire.store import federation as federation_store

    conn = _db()
    acct = accounts_store.AccountStore(conn).create_member(username="bob", display_name="Bob")
    salt = accounts_store.AccountStore(conn).id_salt()
    vstore = VectorStore(conn, "brute")
    d1 = Document(url="https://x.test/article", canonical_url="https://x.test/article", title="V1", raw_text="First version body text " * 10, source_type="web", content_hash="h_v1")
    r1 = ingest("https://x.test/article", conn=conn, provider=MockProvider(), vstore=vstore, fetch_fn=_fetch_doc(d1))
    assert r1.document_id is not None
    doc_id = r1.document_id
    renditions_store.store_additional(conn, doc_id, 0, template="concise", detail="= V1 concise\n\nOld concise.", lineage={"provider": "mock"}, now=1800000200.0)
    obj, _, _ = federation_store.publish_document(conn, account_id=acct.id, kb_id=0, document_id=doc_id, published_by_account_id=acct.id, salt=salt, now=1800000210.0)
    old_concise_pub_id = federation_store.rendition_objects_of(conn, obj.public_id)[0].public_id
    conn.commit()

    d2 = Document(url="https://x.test/article", canonical_url="https://x.test/article", title="V2", raw_text="Second version completely changed text " * 10, source_type="web", content_hash="h_v2")
    r2 = ingest("https://x.test/article", conn=conn, provider=MockProvider(), vstore=vstore, fetch_fn=_fetch_doc(d2))
    assert r2.updated is True and r2.document_id == doc_id
    assert [r.template for r in renditions_store.list_renditions(conn, doc_id, 0)] == ["standard"]
    assert federation_store.get_tombstone(conn, old_concise_pub_id) is not None
    conn.close()


# --- EXTRACTION_PATH_PARITY_DESIGN.md PP3: the watch step of the store on the API path (D7, interpretation 16) ---


def _watch_columns(conn: sqlite3.Connection, doc_id: str | None) -> tuple:
    assert doc_id is not None
    return tuple(conn.execute("SELECT watch_enabled, watch_interval, watch_reason FROM documents WHERE id=?", (doc_id,)).fetchone())


def _lineage_stages(conn: sqlite3.Connection, doc_id: str | None) -> list[str]:
    assert doc_id is not None
    doc = dbm.get_document(conn, doc_id, kb_id=dbm.ANY_KB)
    assert doc is not None
    return [ev["stage"] for ev in doc.meta["model_lineage"]["stages"]]


def test_api_watch_step_writes_with_the_one_writer_and_records_the_lineage_stage():
    conn = _db()
    vstore = VectorStore(conn, "brute")
    bench = Document(url="https://x/lb2", title="LLM Leaderboard 리더보드", raw_text="순위표 1위 A 2위 B " * 20, source_type="web", content_hash="b2")
    rep = ingest("x", conn=conn, provider=MockProvider(), vstore=vstore, source="web", fetch_fn=_fetch_doc(bench))
    assert rep.error is None
    # The writer of the store (`extraction_store.write_watch`): the interval in seconds and the prefix `llm: `.
    assert _watch_columns(conn, rep.document_id) == (1, 86400.0, "llm: 키워드 매칭(mock)")
    # The finalizer records the stage once, in the lineage that the store writes; the report has the same lineage.
    stages = _lineage_stages(conn, rep.document_id)
    assert stages.count("classify_watch") == 1
    assert rep.document_id is not None
    stored = dbm.get_document(conn, rep.document_id, kb_id=dbm.ANY_KB)
    assert stored is not None and rep.model_lineage == stored.meta["model_lineage"]
    conn.close()


def test_api_watch_failure_and_excluded_sources_keep_the_watch_fields_empty():
    class _FailingWatch(MockProvider):
        def classify_watch(self, doc: Document) -> dict:
            raise RuntimeError("rate limit")

    conn = _db()
    vstore = VectorStore(conn, "brute")
    bench = Document(url="https://x/lb3", title="LLM Leaderboard 리더보드", raw_text="순위표 1위 A 2위 B " * 20, source_type="web", content_hash="b3")
    rep = ingest("x", conn=conn, provider=_FailingWatch(), vstore=vstore, source="web", fetch_fn=_fetch_doc(bench))
    # A failed call writes nothing and records no stage; the ingest does not fail.
    assert rep.error is None
    assert _watch_columns(conn, rep.document_id) == (None, None, None)
    assert "classify_watch" not in _lineage_stages(conn, rep.document_id)
    # A source with an excluded prefix asks no watch question.
    for source, h in (("research:q", "b4"), ("refresh", "b5")):
        doc = Document(url=f"https://x/{h}", title="LLM Leaderboard 리더보드", raw_text="순위표 " * 40 + h, source_type="web", content_hash=h)
        excluded = ingest("x", conn=conn, provider=MockProvider(), vstore=vstore, source=source, fetch_fn=_fetch_doc(doc))
        assert excluded.error is None
        assert _watch_columns(conn, excluded.document_id) == (None, None, None)
        assert "classify_watch" not in _lineage_stages(conn, excluded.document_id)
    conn.close()


def test_api_refresh_of_an_existing_document_asks_no_watch_question():
    conn = _db()
    vstore = VectorStore(conn, "brute")
    asked: list[str] = []

    class _CountingWatch(MockProvider):
        def classify_watch(self, doc: Document) -> dict:
            asked.append(doc.content_hash)
            return super().classify_watch(doc)

    d1 = Document(url="https://x/lb6", canonical_url="https://x/lb6", title="LLM Leaderboard 리더보드", raw_text="순위표 1위 A " * 20, source_type="web", content_hash="h6a")
    ingest("x", conn=conn, provider=_CountingWatch(), vstore=vstore, fetch_fn=_fetch_doc(d1))
    d2 = Document(url="https://x/lb6", canonical_url="https://x/lb6", title="LLM Leaderboard 리더보드", raw_text="순위표 1위 B " * 20, source_type="web", content_hash="h6b")
    r2 = ingest("x", conn=conn, provider=_CountingWatch(), vstore=vstore, fetch_fn=_fetch_doc(d2))
    assert r2.updated is True
    # Interpretation 16: the same gate as before PP3 (`run_watch_and_expand` is False for the refresh of an existing document with new content).
    assert asked == ["h6a"]
    conn.close()


def test_provider_port_gives_the_provider_the_request_of_the_one_builder(tmp_path: Path):
    from claire.core.config import Settings
    from claire.extract.provider import LineageCollector, RelationCandidate, WatchClassification
    from claire.ingest import extraction_store as es
    from claire.ingest.pipeline import ProviderJudgements
    from claire.ontology.base import Entity

    conn = _db()
    dbm.upsert_entity(conn, Entity(id="ent_cand", type="Org", name="Acme Corp", observations=["A company"], sources=["d0"]))
    doc = Document(id="doc_port", title="Port", raw_text="Acme Holdings text", source_type="text", content_hash="h_port")
    dbm.insert_document(conn, doc)
    conn.commit()
    calls: list[tuple] = []

    class _Recording(MockProvider):
        def judge_same_entity(self, mc, *, document_id=None, worldview="real"):
            calls.append(("same", mc, worldview))
            return False

        def judge_relationship(self, rc, *, document_id=None, worldview="real"):
            calls.append(("rel", rc, worldview))
            return super().judge_relationship(rc)

        def classify_watch(self, doc: Document) -> dict:
            calls.append(("watch", doc.id, None))
            return {"watch": True, "interval_days": 7, "reason": "ranking"}

    settings = Settings(_env_file=None, CLAIRE_DB_PATH=str(tmp_path / "claire.db"), CLAIRE_PROVIDER="mock", CLAIRE_ENVIRONMENT="development")
    port = ProviderJudgements(provider=_Recording(), conn=conn, settings=settings, doc=doc, lineage=LineageCollector(), bind_lineage=False)
    assert (port.calls_provider, port.no_answer_status, port.judgement_record()) == (True, "error", None)
    content = es.ExtractionContent(summary="s", entities=[ExtractedEntity(name="Acme Holdings", type="Org", worldview="fictional", observations=["A holding"])], relations=[])
    plan = es.plan_extraction(conn, content, kb_id=0, document=es.DocumentRef(id=doc.id, title=doc.title, content_hash=doc.content_hash))
    cand = dbm.get_entity(conn, "ent_cand", kb_id=dbm.ANY_KB)
    assert cand is not None
    judge = port.same_entity_fn(plan, plan.entities[0], {})
    assert judge is not None and judge("Acme Holdings", "Org", ["A holding"], cand, ["AH"]) is False
    # The provider gets the worldview of the request: the new entity is `fictional` (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 5).
    expected = es.build_merge_request(plan.entities[0], cand, name="Acme Holdings", etype="Org", observations=["A holding"], aliases=["AH"], created_keys={}, knowledge_type=plan.knowledge_type)
    assert expected.worldview == "fictional" and calls[0] == ("same", expected.candidate, "fictional")
    # Two stored entities that are not judged, in a shared `fictional` knowledge base (U9).
    relation = es.build_relation_request(cand, cand, 0.8, context="c", created_keys={}, knowledge_type="fictional")
    port.relationship(relation)
    assert calls[1][0] == "rel" and isinstance(calls[1][1], RelationCandidate) and calls[1][1] == relation.candidate and calls[1][2] == "fictional"
    # The watch question calls the provider with the document of the run and maps its dict to a classification.
    assert port.watch(es.build_watch_request(doc)) == WatchClassification(watch=True, interval_days=7, reason="ranking")
    conn.close()
