"""맥락 조사(contextual research) — 읽던 맥락에 맞춰 키워드/문장을 조사해 그래프에 더한다. 링크 확장이 아니다(용어: docs/implementation/GLOSSARY.md).

사용자 흐름: 그래프 UI 에서 노드/문서를 읽다가 더 알고 싶은 키워드·문장을 입력 → provider.research(웹 검색 grounding)가 **맥락 내 의미로 고정**해 조사 → provider.judge_gate(별도 호출, 확장 게이트)가 맥락 일치도(relevance)·품질(quality)을 채점 → 두 임계 모두 통과할 때만 일반 ingest 파이프라인(추출→해소→관계)으로 적재.

다의어 방어(사용자 요구)는 이중: ① 조사 프롬프트가 맥락 내 해석을 강제하고 맥락 불일치 시 INSUFFICIENT 선언, ② 독립 판정자가 relevance 를 채점해 게이트. 판정 실패는 0점(fail-closed) — 불확실하면 추가하지 않는다(보고서는 보여주되 보류).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from typing import Any

from ..collaboration.worldview import Worldview, effective_unit_worldview, kb_knowledge_type
from ..expand.gate import QUALITY_MIN, RELEVANCE_MIN
from ..store import db as dbm


def build_context(
    conn: sqlite3.Connection,
    node_id: str | None = None,
    doc_id: str | None = None,
    kb_id: int | None = None,
    *,
    include_hidden: bool = True,
) -> tuple[str, str]:
    """사용자가 보고 있던 것(선택 노드 + 활성 문서)을 조사용 맥락 텍스트로.

    반환: (context, focus) — focus 는 맥락의 대표 이름(보고서 헤더·UI 표기용).
    """
    from ..store.queries import _excluded_document_ids, synthesis_context

    parts: list[str] = []
    focus = ""
    if node_id:
        ctx, names = synthesis_context(conn, [node_id], kb_id=kb_id, include_hidden=include_hidden)
        if ctx:
            parts.append(ctx)
            focus = names[0]
    if doc_id:
        excluded_doc_ids = _excluded_document_ids(conn, include_hidden=include_hidden, kb_id=kb_id)
        if doc_id not in excluded_doc_ids:
            row = dbm.get_document_row(conn, doc_id, kb_id=dbm.kb_or_any(kb_id))
            if row:
                summ = dbm.latest_extraction_summary(conn, doc_id, kb_id=dbm.kb_or_any(kb_id)) or ""
                detail = dbm.get_document_detail(conn, doc_id, kb_id=kb_id) or ""
                parts.append(
                    f"읽고 있던 문서: {row['title'] or '(제목 없음)'}\n"
                    f"초록: {summ}\n{detail[:2000]}"
                )
                focus = focus or (row["title"] or "")
    return "\n\n".join(parts), focus


def _build_deterministic_case_report(
    *,
    query: str,
    context_focus: str,
    worldview: Worldview | None,
    case_items_used: list[dict[str, Any]],
    matched_entities: list[dict[str, Any]],
    matched_documents: list[dict[str, Any]],
) -> str:
    lines: list[str] = [f"Contextual Research: {query}"]
    if context_focus:
        lines.append(f"Focus: {context_focus}")
    if worldview:
        lines.append(f"Worldview: {worldview}")

    if case_items_used:
        lines.append("")
        lines.append("Linked Case Items:")
        for item in case_items_used:
            lines.append(f"- [{item['item_kind']}] {item['label']} ({item['item_id']})")

    if matched_entities:
        lines.append("")
        lines.append("Matched KB Entities:")
        for ent in matched_entities:
            lines.append(f"- {ent['name']} ({ent['type']})")
            for obs in ent["observations"]:
                lines.append(f"  - Observation: {obs}")
            for rel in ent["relations"]:
                lines.append(f"  - Relation: {rel}")

    if matched_documents:
        lines.append("")
        lines.append("Matched KB Documents:")
        for doc in matched_documents:
            title = doc["title"] or doc["id"]
            summary = doc["summary"].strip()
            lines.append(f"- {title}: {summary}" if summary else f"- {title}")

    if not case_items_used and not matched_entities and not matched_documents:
        lines.append("")
        lines.append("No matching visible entities or documents were found in the shared knowledge base for this query.")

    text = "\n".join(lines).strip()
    if len(text) > 6000:
        return text[:5997].rstrip() + "..."
    return text


def assemble_case_research_context(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    query: str,
    case_items: Sequence[Mapping[str, Any]] = (),
    node_id: str | None = None,
    doc_id: str | None = None,
    include_hidden: bool = False,
    limit: int = 8,
) -> dict[str, Any]:
    """Deterministically assemble Shared KB Case research context, matches, report, and internal citations without any LLM or external search API."""
    from ..ontology.base import normalize_name
    from ..store import permalinks
    from ..store.queries import _entity_is_excluded, _excluded_document_ids, active_relations, documents_list, synthesis_context

    clean_query = (query or "").strip()
    bounded_limit = max(1, min(int(limit), 20))
    excluded_doc_ids = _excluded_document_ids(conn, include_hidden=include_hidden, kb_id=kb_id)

    clean_node_id = str(node_id).strip() if node_id is not None and str(node_id).strip() else None
    if clean_node_id is not None:
        anchor_ent = dbm.get_entity(conn, clean_node_id, kb_id=kb_id)
        if anchor_ent is None or (not include_hidden and _entity_is_excluded(anchor_ent, excluded_doc_ids)):
            raise LookupError("entity_not_found")

    clean_doc_id = str(doc_id).strip() if doc_id is not None and str(doc_id).strip() else None
    if clean_doc_id is not None:
        anchor_doc = dbm.get_document_row(conn, clean_doc_id, kb_id=kb_id)
        if anchor_doc is None or (not include_hidden and clean_doc_id in excluded_doc_ids):
            raise LookupError("document_not_found")

    worldview = research_worldview(conn, kb_id, clean_node_id)
    base_context, base_focus = build_context(conn, node_id=clean_node_id, doc_id=clean_doc_id, kb_id=kb_id, include_hidden=include_hidden)

    context_parts: list[str] = [base_context] if base_context else []
    context_focus = base_focus
    case_items_used: list[dict[str, Any]] = []
    seen_case_items: set[tuple[str, str]] = set()
    doc_case_count = 0
    ent_case_count = 0

    for item in case_items:
        kind = str(item.get("item_kind") or "").strip()
        iid = str(item.get("item_id") or "").strip()
        if not kind or not iid or (kind, iid) in seen_case_items:
            continue
        if kind == "document":
            if doc_case_count >= 6 or (not include_hidden and iid in excluded_doc_ids):
                continue
            drow = dbm.get_document_row(conn, iid, kb_id=kb_id)
            if drow is None:
                continue
            doc_status = str(drow["extraction_status"] or "extracted") if "extraction_status" in drow.keys() else "extracted"
            if not include_hidden and (bool(drow["hidden"]) or doc_status == "pending"):
                continue
            seen_case_items.add((kind, iid))
            doc_case_count += 1
            label = str(drow["title"] or iid)
            case_items_used.append({"item_kind": "document", "item_id": iid, "label": label})
            if not context_focus:
                context_focus = label
            if iid != clean_doc_id:
                summ = dbm.latest_extraction_summary(conn, iid, kb_id=kb_id) or ""
                detail = dbm.get_document_detail(conn, iid, kb_id=kb_id) or ""
                snippet = summ or detail[:400]
                context_parts.append(f"Case linked document: {label}\nSummary: {snippet}" if snippet else f"Case linked document: {label}")
        elif kind == "entity":
            if ent_case_count >= 6:
                continue
            ent = dbm.get_entity(conn, iid, kb_id=kb_id)
            if ent is None or (not include_hidden and _entity_is_excluded(ent, excluded_doc_ids)):
                continue
            seen_case_items.add((kind, iid))
            ent_case_count += 1
            case_items_used.append({"item_kind": "entity", "item_id": iid, "label": ent.name})
            if not context_focus:
                context_focus = ent.name
            if iid != clean_node_id:
                ent_ctx, _ = synthesis_context(conn, [iid], compact=True, include_hidden=include_hidden, kb_id=kb_id)
                if ent_ctx:
                    context_parts.append(ent_ctx)

    matched_ent_objs: list[Any] = []
    seen_ent_ids: set[str] = set()
    if clean_query:
        norm_q = normalize_name(clean_query)
        if norm_q:
            for ent in dbm.find_entities_by_name_or_alias(conn, norm_q, kb_id=kb_id):
                if ent.id in seen_ent_ids:
                    continue
                if not include_hidden and _entity_is_excluded(ent, excluded_doc_ids):
                    continue
                seen_ent_ids.add(ent.id)
                matched_ent_objs.append(ent)
                if len(matched_ent_objs) >= bounded_limit:
                    break
        if len(matched_ent_objs) < bounded_limit:
            fts_limit = max(20, bounded_limit * 3)
            for eid in dbm.fts_search(conn, clean_query, limit=fts_limit, kb_id=kb_id):
                if eid in seen_ent_ids:
                    continue
                ent = dbm.get_entity(conn, eid, kb_id=kb_id)
                if ent is None or (not include_hidden and _entity_is_excluded(ent, excluded_doc_ids)):
                    continue
                seen_ent_ids.add(ent.id)
                matched_ent_objs.append(ent)
                if len(matched_ent_objs) >= bounded_limit:
                    break

    matched_entities: list[dict[str, Any]] = []
    kb_sources: list[dict[str, Any]] = []
    ent_cache: dict[str, Any] = {e.id: e for e in matched_ent_objs}

    for ent in matched_ent_objs:
        rel_lines: list[str] = []
        for r in active_relations(conn, kb_id=kb_id, entity_id=ent.id, include_hidden=include_hidden, hidden_doc_ids=excluded_doc_ids):
            out = r["source_id"] == ent.id
            other_id = r["target_id"] if out else r["source_id"]
            if other_id not in ent_cache:
                ent_cache[other_id] = dbm.get_entity(conn, other_id, kb_id=kb_id)
            other = ent_cache[other_id]
            if other is None or (not include_hidden and _entity_is_excluded(other, excluded_doc_ids)):
                continue
            arrow = "->" if out else "<-"
            rel_lines.append(f"{r['type']} {arrow} {other.name}")
            if len(rel_lines) >= 5:
                break
        obs = list((ent.observations or [])[:3])
        matched_entities.append(
            {
                "id": ent.id,
                "name": ent.name,
                "type": ent.type,
                "observations": obs,
                "relations": rel_lines,
            }
        )
        tok = permalinks.token_of(conn, "entity", ent.id)
        kb_sources.append(
            {
                "kind": "entity",
                "id": ent.id,
                "title": f"{ent.name} ({ent.type})",
                "url": None,
                "permalink": permalinks.entity_path(tok) if tok else None,
                "snippet": str(obs[0])[:500] if obs else "",
            }
        )

    matched_documents: list[dict[str, Any]] = []
    seen_doc_ids: set[str] = set()
    if clean_query:
        raw_docs = documents_list(conn, kb_id=kb_id, query=clean_query, include_hidden=include_hidden, limit=bounded_limit)
        if len(raw_docs) < bounded_limit:
            raw_docs = [*raw_docs, *documents_list(conn, kb_id=kb_id, text=clean_query, include_hidden=include_hidden, limit=bounded_limit)]
        for doc in raw_docs:
            did = str(doc["id"])
            if did in seen_doc_ids or (not include_hidden and did in excluded_doc_ids):
                continue
            seen_doc_ids.add(did)
            title = str(doc.get("title") or "")
            url = doc.get("url")
            summary = str(doc.get("summary") or "")
            matched_documents.append(
                {
                    "id": did,
                    "title": title,
                    "url": url,
                    "summary": summary,
                }
            )
            tok = permalinks.token_of(conn, "document", did)
            kb_sources.append(
                {
                    "kind": "document",
                    "id": did,
                    "title": title or did,
                    "url": url,
                    "permalink": permalinks.permalink_path(tok) if tok else None,
                    "snippet": summary[:500],
                }
            )
            if len(matched_documents) >= bounded_limit:
                break

    synthesized_report = _build_deterministic_case_report(
        query=clean_query,
        context_focus=context_focus,
        worldview=worldview,
        case_items_used=case_items_used,
        matched_entities=matched_entities,
        matched_documents=matched_documents,
    )

    return {
        "worldview": worldview,
        "context_focus": context_focus,
        "context_text": "\n\n".join(context_parts),
        "matched_entities": matched_entities,
        "matched_documents": matched_documents,
        "case_items_used": case_items_used,
        "synthesized_report": synthesized_report,
        "kb_sources": kb_sources,
    }


def research_worldview(conn: sqlite3.Connection, kb_id: int, node_id: str | None) -> Worldview | None:
    """Return the worldview of a research (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 12).

    Research on one entity uses the effective worldview of that entity (rule U9). Research without an entity uses the knowledge type of the knowledge base. ``None`` means that the worldview is not known (a not-judged entity of a personal knowledge base, or a personal knowledge base without an entity): the research prompt then tells the model not to mix fictional and real facts. Raises ``LookupError`` when the knowledge base does not exist.
    """
    kb_type = kb_knowledge_type(conn, kb_id)
    if node_id:
        ent = dbm.get_entity(conn, node_id, kb_id=kb_id)
        if ent is not None:
            return effective_unit_worldview(kb_type, ent.worldview)
    return kb_type


def contextual_research(settings, provider, *, query: str,
                        node_id: str | None = None,
                        doc_id: str | None = None,
                        progress=None,
                        allow_fictional_web_ingest: bool = False) -> dict:
    """조사→판정→(통과 시)적재 전체 흐름. 블로킹 — 호출측에서 스레드 오프로드.

    progress: Callable[[dict], None] | None — 단계 이벤트 {stage, msg} 를 실시간 전달 (API 가 NDJSON 스트림으로 UI 에 흘림). provider 내부의 rate limit 대기/재시도도 스레드-로컬 콜백(set_progress_callback)으로 같은 채널에 합류한다.

    반환 dict: {query, context_focus, report, sources, relevance, quality, interpretation, reason, added, verdict, ingest?} — 게이트 미달이어도 보고서는 반환해 사용자가 읽을 수 있게 한다(추가만 보류).
    """
    from ..extract.provider import _accepts_kwarg, set_progress_callback

    def _p(stage: str, msg: str) -> None:
        if progress:
            try:
                progress({"stage": stage, "msg": msg})
            except Exception:  # noqa: BLE001
                pass

    query = (query or "").strip()
    if not query:
        return {"error": "조사할 키워드/문장이 비었습니다"}
    if not (hasattr(provider, "research") and hasattr(provider, "judge_gate")):
        return {"error": "이 provider 는 맥락 조사를 지원하지 않습니다"}

    conn = dbm.connect(settings.db_file)
    dbm.init_db(conn)
    set_progress_callback(lambda m: _p("llm", m))  # rate limit 대기 등 내부 이벤트
    try:
        kb_id = int(getattr(settings, "kb_id", 0) or 0)
        wv = research_worldview(conn, kb_id, node_id)
        # 테마별 Settings 사본은 kb_id를 가진다(KnowledgeBaseManager._settings_for_theme_info)
        context, focus = build_context(conn, node_id, doc_id, kb_id=settings.kb_id)
        if not context:
            return {"error": "맥락이 없습니다 — 노드를 선택하거나 문서를 연 뒤 조사하세요"}
        _p("context", f"맥락 구성 — {focus} ({len(context)}자)")

        _p("research", "웹 검색 + 조사 중(Gemini grounding)…")
        if _accepts_kwarg(provider.research, "worldview"):
            research_fn: Any = provider.research
            r = research_fn(query, context, worldview=wv)
        else:
            r = provider.research(query, context)
        report = (r.get("report") or "").strip()
        sources = r.get("sources") or []
        base = {"query": query, "context_focus": focus, "report": report,
                "sources": sources, "added": False, "worldview": wv}
        if not report or report.splitlines()[0].strip().upper().startswith("INSUFFICIENT"):
            base["verdict"] = "조사 불충분 — 맥락과 일치하는 신뢰할 만한 자료를 찾지 못함"
            base.update({"relevance": 0.0, "quality": 0.0, "interpretation": "",
                         "reason": report or "빈 응답"})
            return base
        _p("research", f"조사 완료 — 보고서 {len(report)}자 · 출처 {len(sources)}개")

        _p("judge", "판정 중 — 맥락 일치·품질 채점(별도 LLM 호출)…")
        if _accepts_kwarg(provider.judge_gate, "worldview"):
            judge_fn: Any = provider.judge_gate
            # A judgement prompt gets `fictional` when the entity of the request is `fictional`, else `real` (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 5).
            judge = judge_fn(query, context, report, worldview="fictional" if wv == "fictional" else "real")
        else:
            judge = provider.judge_gate(query, context, report)
        rel = float(judge.get("relevance") or 0.0)
        qual = float(judge.get("quality") or 0.0)
        worldview_aligned = judge.get("worldview_aligned") if isinstance(judge, dict) else None
        base.update({"relevance": rel, "quality": qual,
                     "worldview_aligned": worldview_aligned,
                     "interpretation": judge.get("interpretation", ""),
                     "reason": judge.get("reason", "")})
        _p("judge", f"판정 완료 — 맥락일치 {rel:.2f} · 품질 {qual:.2f}")
        if rel < RELEVANCE_MIN or qual < QUALITY_MIN:
            base["verdict"] = (f"보류 — 게이트 미달(맥락일치 {rel:.2f}/{RELEVANCE_MIN}, "
                               f"품질 {qual:.2f}/{QUALITY_MIN}). 그래프에 추가하지 않음")
            return base
        if wv == "fictional" and (worldview_aligned is not True or not allow_fictional_web_ingest):
            base["added"] = False
            base["verdict"] = "held_fictional_web_grounding"
            return base

        # 게이트 통과 → 일반 파이프라인으로 적재(추출·해소·관계·inbox 보존 공유).
        # 문서 본문에 맥락(focus)·해석을 함께 넣어 추출이 원 맥락 엔티티와 자연 연결되게
        # 하고, 출처 URL 목록도 본문에 보존한다(research 문서 자체엔 단일 url 이 없음).
        _p("ingest", "게이트 통과 — 그래프 적재 중(추출→엔티티 해소→관계→임베딩)…")
        text = _research_doc_text(query, focus, judge.get("interpretation", ""),
                                  report, sources)
        # 적재 파이프라인의 세부 단계 emit("원문 가져오는 중" 등)은 웹 적재(ingest-stream)
        # UX 용이라 research 진행 스트림엔 노이즈 — research 는 위/아래 자체 ingest 메시지로
        # 표시하므로 여기선 콜백을 꺼 그 메시지가 끼어들지 않게 한다(진행 이벤트 계약 유지).
        set_progress_callback(None)
        ing = _ingest_report_doc(settings, provider, conn, query, text)
        base["added"] = ing.get("error") is None
        base["ingest"] = ing
        base["verdict"] = ("그래프에 추가됨" if base["added"]
                           else f"적재 실패: {ing.get('error')}")
        if base["added"]:
            _p("ingest", f"적재 완료 — 엔티티 신규 {ing['entities_created']} · "
                         f"기존 {ing['entities_linked']} · 관계 {ing['relations_added']}")
        return base
    finally:
        set_progress_callback(None)
        conn.close()


def _research_doc_text(query: str, focus: str, interpretation: str,
                       report: str, sources: list[dict]) -> str:
    head = [f"[맥락 조사] {query}"]
    if focus:
        head.append(f"조사 맥락: {focus} 을(를) 읽던 중 확장 조사")
    if interpretation:
        head.append(f"맥락 내 해석: {interpretation}")
    body = "\n".join(head) + "\n\n" + report
    if sources:
        body += "\n\n출처:\n" + "\n".join(
            f"- {s.get('title') or s.get('url')}: {s.get('url')}" for s in sources[:10])
    return body


def _ingest_report_doc(settings, provider, conn: sqlite3.Connection,
                       query: str, text: str) -> dict:
    from ..ingest.normalize import content_hash
    from ..ingest.pipeline import ingest as run_ingest
    from ..ontology.base import Document
    from ..store.vectors import make_vector_store

    doc = Document(
        title=f"조사: {query[:60]}",
        raw_text=text,
        source_type="research",
        content_hash=content_hash(text),
    )
    vstore = make_vector_store(conn, "brute", kb_id=settings.kb_id)
    # payload 에 보고서 전문을 보존(Layer-1 데이터 보존) — 적재 실패 시 raw_inbox 에서
    # replay 가능(텍스트로 재적재돼도 지식은 유지됨).
    rep = run_ingest(
        text, conn=conn, provider=provider, vstore=vstore,
        data_dir=settings.data_dir,
        expand_max=0, source="research", fetch_fn=lambda _p: doc,
        kb_id=settings.kb_id,
    )
    return {
        "document_id": rep.document_id, "error": rep.error,
        "duplicate": rep.duplicate, "summary": rep.summary,
        "entities_created": rep.entities_created,
        "entities_linked": rep.entities_linked,
        "relations_added": rep.relations_added,
        "new_entity_names": rep.new_entity_names,
        "linked_entity_names": rep.linked_entity_names,
    }
