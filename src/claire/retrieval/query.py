"""검색 + LLM 정리 (M5).

흐름(search.md 축소판):
  query → 하이브리드 후보(FTS BM25 + 벡터 cosine, RRF 융합) → 그래프 이웃 1홉 확장(연결 맥락 보강) → Gemini 정리(검색된 컨텍스트만 사용, 인용 포함)

provider 가 embed/generate 를 못 하면(mock) LLM 정리는 생략하고 후보 리스트만 반환.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Any, Literal

from ..collaboration.worldview import Worldview, kb_knowledge_type
from ..extract.prompts import FICTION_MARK
from ..extract.provider import _accepts_kwarg
from ..ontology.base import Entity
from ..store import db as dbm
from ..store.queries import _entity_is_excluded, _excluded_document_ids, active_relations
from ..store.temporal import normalize_utc_instant
from ..store.vectors import VectorStore, is_kb_active_space_eos, kb_embed_pin, resolve_embed_identity

# Reciprocal Rank Fusion 상수.
RRF_K = 60
SearchMode = Literal["hybrid", "fts"]


@dataclass
class SearchHit:
    entity: Entity
    score: float
    via: list[str] = field(default_factory=list)  # 'fts' | 'vec'


@dataclass
class SearchResult:
    query: str
    hits: list[SearchHit] = field(default_factory=list)
    answer: str | None = None  # LLM 정리(있으면)
    citations: list[str] = field(default_factory=list)
    # The knowledge type of the searched knowledge base; None for a personal knowledge base (its context marks each fictional unit) or for a search without a knowledge base.
    worldview: Worldview | None = None

    def telegram_text(self) -> str:
        if not self.hits:
            return f"'{self.query}' 검색 결과 없음."
        parts = []
        if self.answer:
            parts.append(self.answer.strip())
            parts.append("")
        parts.append("📚 관련 항목:")
        for h in self.hits[:8]:
            parts.append(f"• [{h.entity.type}] {h.entity.name}")
        return "\n".join(parts)


def _rrf_fuse(fts_ids: list[str], vec_ranked: list[tuple[str, float]]) -> dict[str, float]:
    """FTS 랭킹과 벡터 랭킹을 Reciprocal Rank Fusion 으로 융합."""
    scores: dict[str, float] = {}
    for rank, eid in enumerate(fts_ids):
        scores[eid] = scores.get(eid, 0.0) + 1.0 / (RRF_K + rank + 1)
    for rank, (eid, _s) in enumerate(vec_ranked):
        scores[eid] = scores.get(eid, 0.0) + 1.0 / (RRF_K + rank + 1)
    return scores


def search(
    conn: sqlite3.Connection,
    vstore: VectorStore | None,
    provider,
    query: str,
    *,
    limit: int = 8,
    summarize: bool = True,
    mode: SearchMode = "hybrid",
    include_hidden: bool = True,
    kb_id: int | None = None,
    as_of: str | None = None,
    include_inferred: bool = True,
    embed_provider: Any = None,
) -> SearchResult:
    if mode not in {"hybrid", "fts"}:
        raise ValueError(f"unsupported search mode: {mode}")
    if mode == "fts" and summarize:
        raise ValueError("fts search does not support summaries")
    norm_as_of = normalize_utc_instant(as_of, field="as_of") if as_of is not None else None

    wv: Worldview | None = kb_knowledge_type(conn, int(kb_id)) if kb_id is not None else None
    res = SearchResult(query=query, worldview=wv)

    hidden_doc_ids = _excluded_document_ids(conn, include_hidden=include_hidden, kb_id=kb_id)
    ent_cache: dict[str, Entity | None] = {}

    def _get_ent(eid: str) -> Entity | None:
        if eid not in ent_cache:
            ent_cache[eid] = dbm.get_entity(conn, eid, kb_id=dbm.kb_or_any(kb_id))
        return ent_cache[eid]

    def _is_visible_ent(ent: Entity | None) -> bool:
        return ent is not None and (include_hidden or not _entity_is_excluded(ent, hidden_doc_ids))

    # 1) FTS 후보
    fts_limit = max(20, limit)
    max_fts_limit = max(20000, limit * 10)
    fts_ids = dbm.fts_search(conn, query, limit=fts_limit, kb_id=dbm.kb_or_any(kb_id))
    if not include_hidden and hidden_doc_ids and limit > 0:
        while len(fts_ids) >= fts_limit and fts_limit < max_fts_limit:
            if sum(1 for eid in fts_ids if _is_visible_ent(_get_ent(eid))) >= limit:
                break
            next_limit = min(fts_limit * 5, max_fts_limit)
            if next_limit <= fts_limit:
                break
            fts_limit = next_limit
            fts_ids = dbm.fts_search(conn, query, limit=fts_limit, kb_id=dbm.kb_or_any(kb_id))

    # 2) 벡터 후보 (embed_provider 가 임베딩 가능하고 active space가 EOS 퇴역이 아닐 때만)
    vec_ranked: list[tuple[str, float]] = []
    if mode == "hybrid":
        eff_embed_provider = embed_provider if embed_provider is not None else provider
        if vstore is None or eff_embed_provider is None:
            raise ValueError("hybrid search requires a provider and vector store")
        eff_kb_id = kb_id if kb_id is not None else getattr(vstore, "kb_id", None)
        if not is_kb_active_space_eos(conn, eff_kb_id):
            try:
                # The query uses the model of the active space of the knowledge base, not the model of the provider (EMD1 rule 3).
                base_pin = resolve_embed_identity(eff_embed_provider)
                kb_pin = kb_embed_pin(conn, eff_kb_id, base_pin)
                embed_kwargs: dict[str, Any] = {"task_type": "RETRIEVAL_QUERY"}
                if kb_pin.model and kb_pin.model != base_pin.model:
                    embed_kwargs["model"] = kb_pin.model
                try:
                    qvec = eff_embed_provider.embed(query, **embed_kwargs)
                    qmodel = kb_pin.model or None
                except TypeError:
                    qvec = eff_embed_provider.embed(query)
                    qmodel = base_pin.model or None
                # When the query model is not the pinned model of the knowledge base, the search has no vector candidates and uses FTS only (§10.4).
                vec_ranked = vstore.search(qvec, limit=20, kb_id=eff_kb_id, query_model=qmodel) or []
            except Exception:  # noqa: BLE001
                vec_ranked = []

    via_map: dict[str, list[str]] = {}
    for eid in fts_ids:
        via_map.setdefault(eid, []).append("fts")
    for eid, _ in vec_ranked:
        via_map.setdefault(eid, []).append("vec")

    fused = _rrf_fuse(fts_ids, vec_ranked)
    if not fused:
        return res

    ordered = sorted(fused.items(), key=lambda kv: kv[1], reverse=True)
    for eid, score in ordered:
        ent = _get_ent(eid)
        if _is_visible_ent(ent):
            assert ent is not None
            res.hits.append(SearchHit(entity=ent, score=score, via=via_map.get(eid, [])))
            if len(res.hits) >= limit:
                break

    # 3) LLM 정리 (옵션) — 검색된 엔티티 + 1홉 이웃을 컨텍스트로
    if (
        mode == "hybrid"
        and summarize
        and res.hits
        and provider is not None
        and hasattr(provider, "summarize_search")
    ):
        context = _build_context(
            conn,
            res.hits,
            include_hidden=include_hidden,
            kb_id=kb_id,
            as_of=norm_as_of,
            include_inferred=include_inferred,
        )
        try:
            # ``worldview=None`` (a personal knowledge base) selects the prompt that explains the fiction marks of the context.
            if _accepts_kwarg(provider.summarize_search, "worldview"):
                summarize_fn: Any = provider.summarize_search
                answer = summarize_fn(query, context, worldview=wv)
            else:
                answer = provider.summarize_search(query, context)
            res.answer = answer
        except Exception:  # noqa: BLE001
            res.answer = None
    return res


def _has_observation_propositions(conn: sqlite3.Connection, entity_id: str, kb_id: int | None) -> bool:
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='propositions' LIMIT 1").fetchone() is None:
        return False
    if kb_id is not None:
        row = conn.execute(
            "SELECT 1 FROM propositions WHERE kb_id = ? AND subject_entity_id = ? AND predicate = 'observation' LIMIT 1",
            (int(kb_id), entity_id),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT 1 FROM propositions WHERE subject_entity_id = ? AND predicate = 'observation' LIMIT 1",
            (entity_id,),
        ).fetchone()
    return row is not None


def _build_context(
    conn: sqlite3.Connection,
    hits: list[SearchHit],
    *,
    include_hidden: bool = True,
    kb_id: int | None = None,
    as_of: str | None = None,
    include_inferred: bool = True,
) -> str:
    """검색된 엔티티 + 1홉 이웃을 인용 가능한 텍스트 블록으로.

    The context of a shared knowledge base of the type `fictional` starts with one line for the whole knowledge base. The context of a personal knowledge base (and of a search without a knowledge base) has no such line: it marks each `fictional` entity, observation, and relation with ``FICTION_MARK`` (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 12). A not-judged unit has no mark.
    """
    norm_as_of = normalize_utc_instant(as_of, field="as_of") if as_of is not None else None
    lines = []
    kb_type = kb_knowledge_type(conn, int(kb_id)) if kb_id is not None else None
    mark_units = kb_type is None
    if kb_type == "fictional":
        lines.append("[WORLDVIEW: fictional] Treat all entities and relations below strictly within the fictional canon; do not import real-world facts.")

    def _mark(unit_worldview: object) -> str:
        return f"{FICTION_MARK} " if mark_units and unit_worldview == "fictional" else ""

    hidden_doc_ids = _excluded_document_ids(conn, include_hidden=include_hidden, kb_id=kb_id)
    for h in hits:
        e = h.entity
        lines.append(f"{_mark(e.worldview)}[{e.name}] (type={e.type})")
        if _has_observation_propositions(conn, e.id, kb_id):
            obs_props = []
            for p in dbm.list_entity_propositions(conn, e.id, kb_id=dbm.kb_or_any(kb_id), include_superseded=False, include_inferred=include_inferred, as_of=norm_as_of, direction="subject"):
                if p.get("predicate") != "observation" or not p.get("literal_text"):
                    continue
                raw_ev = p.get("evidence") or []
                if not include_hidden and hidden_doc_ids and raw_ev and not any(ev.get("document_id") not in hidden_doc_ids for ev in raw_ev):
                    continue
                obs_props.append(p)
            for p in obs_props[:4]:
                tags: list[str] = []
                if mark_units and p.get("worldview_disputed"):
                    tags.append("[worldview disputed]")
                if p.get("contradiction_group_id"):
                    tags.append("[conflict]")
                if p.get("valid_from") or p.get("valid_to"):
                    tags.append(f"[{p.get('valid_from') or '..'}..{p.get('valid_to') or '..'}]")
                suffix = f" {' '.join(tags)}" if tags else ""
                lines.append(f"  - {_mark(p.get('worldview'))}{p['literal_text']}{suffix}")
        else:
            for o in e.observations[:4]:
                lines.append(f"  - {o}")
        # 1홉 이웃(관계)
        rel_emitted = 0
        for r in active_relations(conn, kb_id=kb_id, entity_id=e.id, include_inferred=include_inferred, as_of=norm_as_of, include_hidden=include_hidden, hidden_doc_ids=hidden_doc_ids):
            other_id = r["target_id"] if r["source_id"] == e.id else r["source_id"]
            other = dbm.get_entity(conn, other_id, kb_id=dbm.kb_or_any(kb_id))
            if other:
                if not include_hidden and hidden_doc_ids and other.sources:
                    if not any(s not in hidden_doc_ids for s in other.sources):
                        continue
                arrow = "->" if r["source_id"] == e.id else "<-"
                tags = []
                if mark_units:
                    disputed = bool(r.get("worldview_disputed"))
                    if not disputed:
                        disp_sql = "SELECT 1 FROM propositions WHERE subject_entity_id=? AND predicate=? AND object_entity_id=? AND superseded_at IS NULL AND worldview_disputed = 1"
                        disp_params: list[Any] = [r["source_id"], r["type"], r["target_id"]]
                        if kb_id is not None:
                            disp_sql += " AND kb_id=?"
                            disp_params.append(int(kb_id))
                        disputed = conn.execute(disp_sql + " LIMIT 1", tuple(disp_params)).fetchone() is not None
                    if disputed:
                        tags.append("[worldview disputed]")
                if r["inferred"]:
                    tags.append("[inferred]")
                if r["contradiction_group_id"]:
                    tags.append("[conflict]")
                if r["valid_from"] or r["valid_to"]:
                    tags.append(f"[{r['valid_from'] or '..'}..{r['valid_to'] or '..'}]")
                suffix = f" {' '.join(tags)}" if tags else ""
                rel_mark = ""
                if mark_units:
                    # ``relations.worldview`` is the summary of the active propositions of the triple (rule U7).
                    wv_row = conn.execute("SELECT worldview FROM relations WHERE id=?", (r["id"],)).fetchone()
                    rel_mark = _mark(wv_row[0] if wv_row is not None else None)
                lines.append(f"  rel: {rel_mark}{e.name} {arrow}{r['type']}{arrow} {other.name}{suffix}")
                rel_emitted += 1
                if rel_emitted >= 6:
                    break
    return "\n".join(lines)
