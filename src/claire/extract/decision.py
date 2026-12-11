"""엔티티 해소 판단 시각화 및 TypeSafe AI Jev 연동 데이터 모듈.

  - ResolutionDecision: 단일 엔티티/관계의 상태 전이 의사결정 레코드
  - DecisionStreamLog: 문서 단위의 전체 인과 추적 로그 (방안 B: documents.meta 보관)
  - HeatmapMatrixData: 본문/엔티티 × 전역 엔티티 간 전수 유사도 확률 행렬 (일회성 소비)
  - evaluate_decision_matrix: 히트맵 산출 (Jev 는 도입 검토 단계라 shadow 평가만 수행: extract/jev.py)
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any

from ..ontology.base import Document, Entity, Relation


@dataclass
class ResolutionDecision:
    """단일 엔티티 또는 관계의 상태 전이 의사결정 레코드 (가역적 롤백 지원)."""

    entity: str
    stage: str  # 'exact_match' | 'acronym_match' | 'borderline_llm_judge' | 'cross_link'
    decision: str  # 'MERGE' | 'CREATE_NEW' | 'CROSS_LINK' | 'REJECT'
    candidate: str | None = None
    score: float | None = None
    reason: str = ""
    target_entity_id: str | None = None  # 병합 대상 기존 엔티티 ID
    source_entity_id: str | None = None  # 흡수된 신규/패자 엔티티 ID
    rollback_payload: dict[str, Any] | None = None  # 복원에 필요한 원자적 상태 스냅샷
    timestamp: float = field(default_factory=time.time)
    # 검토 증거 (docs/implementation/GRAPH_BUNDLE_REVIEW.md §2): 후보 루프에 진입한 판정에만 기록
    candidates: list[dict[str, Any]] | None = None  # 후보별 점수·출처·Gate 결과(outcome)·judge 지연
    input_snapshot: dict[str, Any] | None = None  # 판정 시점 신규 엔티티 입력
    gate_params: dict[str, Any] | None = None  # 판정 시점 임계값 및 질의 임베딩 유효성
    shadow: dict[str, Any] | None = None  # Jev shadow 평가 메타 (docs/implementation/GRAPH_BUNDLE_REVIEW.md §5); 판정에 관여하지 않음
    decisions_shadow: dict[str, Any] | None = None  # The record of the Gemini Decisions shadow (docs/design/DECISIONS_SHADOW_DESIGN.md Section 3.2); no decision effect

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ResolutionDecision:
        candidates = data.get("candidates")
        input_snapshot = data.get("input_snapshot")
        gate_params = data.get("gate_params")
        shadow = data.get("shadow")
        decisions_shadow = data.get("decisions_shadow")
        return cls(
            entity=str(data.get("entity") or ""),
            stage=str(data.get("stage") or ""),
            decision=str(data.get("decision") or ""),
            candidate=data.get("candidate"),
            score=float(data["score"]) if data.get("score") is not None else None,
            reason=str(data.get("reason") or ""),
            target_entity_id=data.get("target_entity_id"),
            source_entity_id=data.get("source_entity_id"),
            rollback_payload=data.get("rollback_payload"),
            timestamp=float(data.get("timestamp") or time.time()),
            candidates=candidates if isinstance(candidates, list) else None,
            input_snapshot=input_snapshot if isinstance(input_snapshot, dict) else None,
            gate_params=gate_params if isinstance(gate_params, dict) else None,
            shadow=shadow if isinstance(shadow, dict) else None,
            decisions_shadow=decisions_shadow if isinstance(decisions_shadow, dict) else None,
        )


@dataclass
class HeatmapMatrixData:
    """본문 구절/엔티티 × 전역 엔티티 간의 전수 유사도 확률 매트릭스."""

    document_id: str
    rows: list[str]  # 본문 구절 또는 추출 엔티티 목록
    cols: list[str]  # 전역 지식 베이스 후보 노드 목록
    matrix: list[list[float]]  # [len(rows)][len(cols)] 0.0 ~ 1.0 확률 텐서
    threshold_auto_merge: float = 0.93
    threshold_borderline: float = 0.72
    threshold_relational: float = 0.70
    # 'fallback_vector'. 과거 'jev' 값은 네트워크 호출 없는 로컬 스텁 산출물이다
    generated_by: str = "fallback_vector"
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> HeatmapMatrixData:
        return cls(
            document_id=str(data.get("document_id") or ""),
            rows=list(data.get("rows") or []),
            cols=list(data.get("cols") or []),
            matrix=list(data.get("matrix") or []),
            threshold_auto_merge=float(data.get("threshold_auto_merge") or 0.93),
            threshold_borderline=float(data.get("threshold_borderline") or 0.72),
            threshold_relational=float(data.get("threshold_relational") or 0.70),
            generated_by=str(data.get("generated_by") or "fallback_vector"),
            created_at=float(data.get("created_at") or time.time()),
        )


# --- 방안 B: 경량 메타데이터(documents.meta) 헬퍼 ---


def attach_resolution_meta(
    doc: Document,
    decisions: list[ResolutionDecision],
) -> None:
    """엔티티 해소 의사결정 이력을 문서 메타데이터(documents.meta)에 경량 JSON으로 첨부 (방안 B)."""
    if doc.meta is None:
        doc.meta = {}
    doc.meta["resolution_log"] = [d.to_dict() for d in decisions]
    doc.meta["has_decision_stream"] = bool(decisions)


def get_resolution_log_from_meta(meta: dict[str, Any] | None) -> list[ResolutionDecision]:
    """문서 메타데이터에서 의사결정 이력(Decision Stream) 목록을 복원."""
    if not meta:
        return []
    raw_list = meta.get("resolution_log")
    if not isinstance(raw_list, list):
        return []
    results: list[ResolutionDecision] = []
    for item in raw_list:
        if isinstance(item, dict):
            try:
                results.append(ResolutionDecision.from_dict(item))
            except Exception:
                continue
    return results


# The key of ``rollback_payload`` with the name of the extracted entity, when the resolver got another name (``ResolutionDecision.entity``). Only the merge job of a contribution writes it (``contributions.build_graph_from_extraction``).
EXTRACTED_NAME_KEY = "extracted"
# The keys of ``rollback_payload`` that the resolver writes for the alias correction (ALIAS_CORRECTION_DESIGN.md Sections 9.3 and 15): the aliases that an exclusion kept out, and the aliases that the admission check refused (``{"alias", "other_id"}``). The document rollback does not remove them, because they were never added.
EXCLUDED_ALIASES_KEY = "excluded_aliases"
REFUSED_ALIASES_KEY = "refused_aliases"


class Provenance:
    """What each document of one knowledge base gave to each entity: ``given(document_id)`` is ``{entity ID: (observations, aliases)}``, or None when the document has no resolution log or no extraction.

    The resolution log of the document tells the entity of each extracted entity (a ``MERGE`` or a ``CREATE_NEW`` decision). Observations are read first from ``propositions`` + ``proposition_evidence`` and fall back to the latest extraction ``raw_response`` only for legacy unmigrated rows. The latest extraction of the document tells the aliases with the name. The log entry names the extracted entity with ``rollback_payload["extracted"]``; else with ``ResolutionDecision.entity`` (the extracted entity of that name, or else the first one with that alias).
    An entity of a decision whose extracted entity is not in the extraction is not in the result: what the document gave to it is not known. The result of each document is kept for the life of the object.
    """

    def __init__(self, conn: Any, kb_id: int) -> None:
        self.conn = conn
        self.kb_id = int(kb_id)
        self._given: dict[str, dict[str, tuple[set[str], set[str]]] | None] = {}
        # The extracted entity of each entity, and the aliases that the admission check refused, for each document (read with ``given``).
        self._extracted: dict[str, dict[str, dict[str, Any]]] = {}
        self._refused: dict[str, dict[str, set[str]]] = {}
        self._relations: dict[tuple[str, bool], list[dict[str, Any]] | None] = {}
        self._observations: dict[str, dict[str, list[dict[str, Any]]] | None] = {}

    def given(self, document_id: str) -> dict[str, tuple[set[str], set[str]]] | None:
        if document_id not in self._given:
            self._given[document_id] = self._read(document_id)
        return self._given[document_id]

    def extracted(self, document_id: str) -> dict[str, dict[str, Any]]:
        """``{entity ID: the extracted entity (a dict of the extraction)}`` of the document, for each entity in ``given``."""
        self.given(document_id)
        return self._extracted.get(document_id, {})

    def refused(self, document_id: str) -> dict[str, set[str]]:
        """``{entity ID: the aliases that the admission check refused}`` of the document, for each entity in ``given``."""
        self.given(document_id)
        return self._refused.get(document_id, {})

    def relations(self, document_id: str, *, include_inferred: bool = False) -> list[dict[str, Any]] | None:
        """Return relation provenance records for a document, reading propositions + proposition_evidence first with legacy extractions fallback."""
        key = (document_id, bool(include_inferred))
        if key not in self._relations:
            self._relations[key] = self._read_relations(document_id, include_inferred=bool(include_inferred))
        return self._relations[key]

    def observations(self, document_id: str) -> dict[str, list[dict[str, Any]]] | None:
        """Return detailed per-entity observation provenance records for a document, reading propositions + proposition_evidence first with legacy fallback."""
        if document_id not in self._observations:
            self._observations[document_id] = self._read_observations(document_id)
        return self._observations[document_id]

    def _has_proposition_tables(self) -> bool:
        rows = self.conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN ('propositions', 'proposition_evidence')").fetchall()
        return len(rows) == 2

    def _read(self, document_id: str) -> dict[str, tuple[set[str], set[str]]] | None:
        import json

        row = self.conn.execute("SELECT meta FROM documents WHERE id=? AND kb_id=?", (document_id, self.kb_id)).fetchone()
        extraction = self.conn.execute("SELECT raw_response FROM extractions WHERE document_id=? AND kb_id=? ORDER BY id DESC LIMIT 1", (document_id, self.kb_id)).fetchone()
        if row is None or extraction is None:
            return None
        try:
            meta = json.loads(row[0] or "{}")
            data = json.loads(extraction[0] or "")
        except (TypeError, ValueError):
            return None
        decisions = get_resolution_log_from_meta(meta if isinstance(meta, dict) else None)
        extracted = [e for e in (data.get("entities") if isinstance(data, dict) else None) or [] if isinstance(e, dict) and isinstance(e.get("name"), str)]
        if not decisions or not extracted:
            return None

        obs_by_entity: dict[str, set[str]] = {}
        has_obs_props = False
        if self._has_proposition_tables():
            obs_rows = self.conn.execute(
                "SELECT DISTINCT p.subject_entity_id, p.literal_text FROM propositions p JOIN proposition_evidence pe ON pe.proposition_id = p.id "
                "WHERE p.kb_id = ? AND pe.kb_id = ? AND pe.document_id = ? AND p.predicate = 'observation' AND p.origin = 'asserted' AND p.superseded_at IS NULL AND p.literal_text IS NOT NULL",
                (self.kb_id, self.kb_id, document_id),
            ).fetchall()
            if obs_rows:
                has_obs_props = True
                for orow in obs_rows:
                    obs_by_entity.setdefault(str(orow[0]), set()).add(str(orow[1]))

        result: dict[str, tuple[set[str], set[str]]] = {}
        extracted_of: dict[str, dict[str, Any]] = {}
        refused_of: dict[str, set[str]] = {}
        unknown: set[str] = set()
        for decision in decisions:
            if decision.decision not in ("MERGE", "CREATE_NEW") or not decision.target_entity_id:
                continue
            payload = decision.rollback_payload if isinstance(decision.rollback_payload, dict) else {}
            name = payload.get(EXTRACTED_NAME_KEY) or decision.entity
            entity = next((e for e in extracted if e["name"] == name), None) or next((e for e in extracted if name in _strings(e.get("aliases"))), None)
            if entity is None:
                unknown.add(decision.target_entity_id)
                continue
            observations, aliases = result.setdefault(decision.target_entity_id, (set(), set()))
            if has_obs_props:
                observations.update(obs_by_entity.get(decision.target_entity_id, ()))
            else:
                observations.update(_strings(entity.get("observations")))
            # An alias that the admission check refused (``refused_aliases``, ALIAS_CORRECTION_DESIGN.md Section 15) was not given to the entity. An excluded alias (``excluded_aliases``) stays: the document gave it, and only the exclusion kept it out.
            refused = {r.get("alias") for r in payload.get(REFUSED_ALIASES_KEY) or [] if isinstance(r, dict)}
            aliases.update(a for a in _strings(entity.get("aliases")) if a not in refused)
            aliases.update((entity["name"], decision.entity))
            extracted_of[decision.target_entity_id] = entity
            refused_of.setdefault(decision.target_entity_id, set()).update(a for a in refused if isinstance(a, str))
        for entity_id in unknown:
            result.pop(entity_id, None)
            extracted_of.pop(entity_id, None)
            refused_of.pop(entity_id, None)
        self._extracted[document_id] = extracted_of
        self._refused[document_id] = refused_of
        return result

    def _read_relations(self, document_id: str, *, include_inferred: bool = False) -> list[dict[str, Any]] | None:
        import json
        from ..store.temporal import try_normalize_utc_instant

        if self._has_proposition_tables():
            origin_filter = "" if include_inferred else " AND p.origin != 'rule_inferred'"
            rows = self.conn.execute(
                f"""
                SELECT p.id, p.subject_entity_id, p.predicate, p.object_entity_id, p.literal_text, p.origin, p.rule_id, p.provisional, p.confidence, p.valid_from, p.valid_to, p.recorded_at, p.contradiction_group_id,
                       pe.extraction_id, pe.quote, pe.span_start, pe.span_end
                FROM propositions p
                JOIN proposition_evidence pe ON pe.proposition_id = p.id
                WHERE p.kb_id = ? AND pe.kb_id = ? AND pe.document_id = ?
                  AND p.object_entity_id IS NOT NULL AND p.predicate != 'observation' AND p.superseded_at IS NULL{origin_filter}
                ORDER BY p.recorded_at ASC, p.id ASC, pe.id ASC
                """,
                (self.kb_id, self.kb_id, document_id),
            ).fetchall()
            if rows:
                grouped: dict[str, dict[str, Any]] = {}
                ev_by_prop: dict[str, list[dict[str, Any]]] = {}
                for r in rows:
                    pid = str(r[0])
                    if pid not in grouped:
                        ev_list: list[dict[str, Any]] = []
                        ev_by_prop[pid] = ev_list
                        grouped[pid] = {
                            "proposition_id": pid,
                            "subject_entity_id": str(r[1]),
                            "predicate": str(r[2]),
                            "object_entity_id": str(r[3]),
                            "literal_text": r[4],
                            "origin": str(r[5]),
                            "rule_id": r[6],
                            "provisional": bool(r[7]),
                            "confidence": float(r[8]),
                            "valid_from": r[9],
                            "valid_to": r[10],
                            "recorded_at": float(r[11]),
                            "contradiction_group_id": r[12],
                            "evidence": ev_list,
                        }
                    ev_by_prop[pid].append({"document_id": document_id, "extraction_id": int(r[13]) if r[13] is not None else None, "quote": r[14], "span_start": int(r[15]) if r[15] is not None else None, "span_end": int(r[16]) if r[16] is not None else None})
                return list(grouped.values())

        extraction = self.conn.execute("SELECT raw_response FROM extractions WHERE document_id=? AND kb_id=? ORDER BY id DESC LIMIT 1", (document_id, self.kb_id)).fetchone()
        if extraction is None:
            return None
        try:
            data = json.loads(extraction[0] or "")
        except (TypeError, ValueError):
            return None
        if not isinstance(data, dict) or not isinstance(data.get("relations"), list):
            return None

        name_to_id: dict[str, str] = {}
        doc_row = self.conn.execute("SELECT meta FROM documents WHERE id=? AND kb_id=?", (document_id, self.kb_id)).fetchone()
        if doc_row is not None and doc_row[0]:
            try:
                meta = json.loads(doc_row[0])
            except (TypeError, ValueError):
                meta = {}
            for dec in get_resolution_log_from_meta(meta if isinstance(meta, dict) else None):
                if dec.decision in ("MERGE", "CREATE_NEW") and dec.target_entity_id:
                    payload = dec.rollback_payload if isinstance(dec.rollback_payload, dict) else {}
                    ename = payload.get(EXTRACTED_NAME_KEY) or dec.entity
                    if isinstance(ename, str) and ename:
                        name_to_id.setdefault(ename, str(dec.target_entity_id))

        out: list[dict[str, Any]] = []
        for rel in data["relations"]:
            if not isinstance(rel, dict):
                continue
            raw_vf = rel.get("valid_from") if rel.get("valid_from") is not None else rel.get("valid_at")
            raw_vt = rel.get("valid_to") if rel.get("valid_to") is not None else rel.get("invalid_at")
            vf = try_normalize_utc_instant(raw_vf) or (str(raw_vf) if isinstance(raw_vf, str) and raw_vf.strip() else None)
            vt = try_normalize_utc_instant(raw_vt) or (str(raw_vt) if isinstance(raw_vt, str) and raw_vt.strip() else None)
            src_name = rel.get("source")
            tgt_name = rel.get("target")
            out.append({
                "proposition_id": None,
                "subject_entity_id": rel.get("source_id") or (name_to_id.get(src_name) if isinstance(src_name, str) else None),
                "predicate": str(rel.get("type") or ""),
                "object_entity_id": rel.get("target_id") or (name_to_id.get(tgt_name) if isinstance(tgt_name, str) else None),
                "source": src_name,
                "target": tgt_name,
                "literal_text": rel.get("fact"),
                "origin": "asserted",
                "rule_id": None,
                "provisional": bool(rel.get("proposed_type")),
                # The server sets the confidence of an asserted relation (the `Relation` default); a stored `confidence` is not used (EXTRACTION_PATH_PARITY_DESIGN.md interpretation 10).
                "confidence": Relation.model_fields["confidence"].default,
                "valid_from": vf,
                "valid_to": vt,
                "contradiction_group_id": None,
                "evidence": list(rel.get("evidence") or []) if isinstance(rel.get("evidence"), list) else [],
            })
        return out

    def _read_observations(self, document_id: str) -> dict[str, list[dict[str, Any]]] | None:
        if self._has_proposition_tables():
            rows = self.conn.execute(
                """
                SELECT p.id, p.subject_entity_id, p.literal_text, p.origin, p.provisional, p.valid_from, p.valid_to, p.recorded_at,
                       pe.extraction_id, pe.quote, pe.span_start, pe.span_end
                FROM propositions p
                JOIN proposition_evidence pe ON pe.proposition_id = p.id
                WHERE p.kb_id = ? AND pe.kb_id = ? AND pe.document_id = ?
                  AND p.predicate = 'observation' AND p.superseded_at IS NULL AND p.literal_text IS NOT NULL
                ORDER BY p.recorded_at ASC, p.id ASC, pe.id ASC
                """,
                (self.kb_id, self.kb_id, document_id),
            ).fetchall()
            if rows:
                by_ent: dict[str, dict[str, dict[str, Any]]] = {}
                ev_by_pid: dict[str, list[dict[str, Any]]] = {}
                for r in rows:
                    pid = str(r[0])
                    eid = str(r[1])
                    ent_map = by_ent.setdefault(eid, {})
                    if pid not in ent_map:
                        ev_list: list[dict[str, Any]] = []
                        ev_by_pid[pid] = ev_list
                        ent_map[pid] = {
                            "proposition_id": pid,
                            "text": str(r[2]),
                            "origin": str(r[3]),
                            "provisional": bool(r[4]),
                            "valid_from": r[5],
                            "valid_to": r[6],
                            "recorded_at": float(r[7]),
                            "evidence": ev_list,
                        }
                    ev_by_pid[pid].append({"document_id": document_id, "extraction_id": int(r[8]) if r[8] is not None else None, "quote": r[9], "span_start": int(r[10]) if r[10] is not None else None, "span_end": int(r[11]) if r[11] is not None else None})
                return {eid: list(ent_map.values()) for eid, ent_map in by_ent.items()}

        given = self.given(document_id)
        if given is None:
            return None
        from ..store.temporal import try_normalize_utc_instant

        extracted_map = self._extracted.get(document_id, {})
        out: dict[str, list[dict[str, Any]]] = {}
        for eid, (obs_set, _) in given.items():
            raw_ent = extracted_map.get(eid, {})
            meta_by_text: dict[str, dict[str, Any]] = {}
            for om in raw_ent.get("observation_metadata") or []:
                if isinstance(om, dict) and isinstance(om.get("text"), str) and om["text"].strip():
                    meta_by_text[om["text"].strip()] = om
            items: list[dict[str, Any]] = []
            for text in sorted(obs_set):
                om = meta_by_text.get(text)
                vf = try_normalize_utc_instant(om.get("valid_from")) if om else None
                vt = try_normalize_utc_instant(om.get("valid_to")) if om else None
                ev = list(om.get("evidence") or []) if om and isinstance(om.get("evidence"), list) else []
                items.append({"proposition_id": None, "text": text, "origin": "asserted", "provisional": bool(raw_ent.get("proposed_type")), "valid_from": vf, "valid_to": vt, "evidence": ev})
            if items:
                out[eid] = items
        return out


def _strings(value: Any) -> list[str]:
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _has_later_type_change(
    conn: Any,
    target_id: str,
    entity_kb_id: int,
    decision: ResolutionDecision,
    document_id: str | None,
    remaining: list[str],
) -> bool:
    """Return True when a remaining document merged into the target entity after this decision and recorded a non-empty prev_type."""
    if not remaining:
        return False
    import json

    cur_fetched_at: float | None = None
    cur_rowid: int | None = None
    if document_id:
        cur_row = conn.execute("SELECT rowid, fetched_at FROM documents WHERE id=? AND kb_id=?", (document_id, entity_kb_id)).fetchone()
        if cur_row is not None:
            cur_rowid = int(cur_row[0])
            cur_fetched_at = float(cur_row[1]) if cur_row[1] is not None else None
    decision_ts = float(decision.timestamp or 0)
    for rem_id in remaining:
        rem_row = conn.execute("SELECT rowid, fetched_at, meta FROM documents WHERE id=? AND kb_id=?", (rem_id, entity_kb_id)).fetchone()
        if rem_row is None or not rem_row[2]:
            continue
        try:
            rem_meta = json.loads(rem_row[2]) if isinstance(rem_row[2], str) else rem_row[2]
        except Exception:
            continue
        if not isinstance(rem_meta, dict):
            continue
        raw_log = rem_meta.get("resolution_log")
        if not isinstance(raw_log, list):
            continue
        rem_rowid = int(rem_row[0])
        rem_fetched_at = float(rem_row[1]) if rem_row[1] is not None else None
        for entry in raw_log:
            if not isinstance(entry, dict):
                continue
            if entry.get("decision") != "MERGE" or entry.get("target_entity_id") != target_id:
                continue
            rem_payload = entry.get("rollback_payload")
            if not isinstance(rem_payload, dict) or not rem_payload.get("prev_type"):
                continue
            raw_ts = entry.get("timestamp")
            if raw_ts is not None:
                try:
                    if float(raw_ts) >= decision_ts:
                        return True
                    continue
                except (TypeError, ValueError):
                    pass
            if cur_fetched_at is not None and rem_fetched_at is not None:
                if rem_fetched_at > cur_fetched_at:
                    return True
                if rem_fetched_at < cur_fetched_at:
                    continue
            if cur_rowid is not None:
                if rem_rowid > cur_rowid:
                    return True
                continue
            if decision_ts == 0:
                return True
    return False


def _apply_rollback_to_entity(
    conn: Any,
    decision: ResolutionDecision,
    cand: Entity,
    entity_kb_id: int,
    *,
    document_id: str | None = None,
    gone: Any = (),
    provenance: Provenance,
) -> bool:
    """Apply one entity rollback decision in memory and return True when cand changed."""
    if decision.decision not in ("MERGE", "CREATE_NEW") or not decision.target_entity_id:
        return False
    payload = decision.rollback_payload if isinstance(decision.rollback_payload, dict) else None
    if decision.decision == "MERGE" and payload is None:
        return False
    if decision.decision == "CREATE_NEW" and document_id is None:
        return False

    target_id = decision.target_entity_id
    own_given = provenance.given(document_id) if document_id is not None else None
    own = own_given.get(target_id) if own_given is not None else None
    if decision.decision == "CREATE_NEW":
        if own is None:
            return False
        # The document made the entity: each value that it gave was added by it.
        added_aliases, added_observations, added_source, prev_type = set(own[1]), set(own[0]), document_id, None
    else:
        assert payload is not None
        added_aliases = set(payload.get("added_aliases") or [])
        added_observations = set(payload.get("added_observations") or [])
        added_source = payload.get("added_source")
        prev_type = payload.get("prev_type")
    leaving = {d for d in (document_id, added_source, *gone) if d}
    remaining = [s for s in cand.sources if s not in leaving]
    if decision.decision == "CREATE_NEW" and not remaining:
        return False

    # What can go: the values that the document added or gave and that the entity has now. A remaining source that gave a value keeps it.
    alias_candidates = (added_aliases | (own[1] if own is not None else set())) & set(cand.aliases)
    observation_candidates = (added_observations | (own[0] if own is not None else set())) & set(cand.observations)
    kept_aliases: set[str] = set()
    kept_observations: set[str] = set()
    all_known = True
    for source in reversed(remaining):
        if alias_candidates <= kept_aliases and observation_candidates <= kept_observations:
            break
        given = provenance.given(source)
        found = given.get(target_id) if given is not None else None
        if found is None:
            all_known = False
            continue
        kept_observations |= found[0]
        kept_aliases |= found[1]
    if own is not None and all_known:
        added_observations |= own[0]
        added_aliases |= own[1]
    added_observations -= kept_observations
    added_aliases -= kept_aliases

    changed = False
    if added_aliases:
        new_aliases = [a for a in cand.aliases if a not in added_aliases]
        if new_aliases != cand.aliases:
            cand.aliases = new_aliases
            changed = True

    if added_observations:
        new_obs = [o for o in cand.observations if o not in added_observations]
        if new_obs != cand.observations:
            cand.observations = new_obs
            changed = True

    if added_source and added_source in cand.sources:
        cand.sources = [s for s in cand.sources if s != added_source]
        changed = True

    if prev_type and prev_type != cand.type:
        if not _has_later_type_change(conn, target_id, entity_kb_id, decision, document_id, remaining):
            cand.type = prev_type
            changed = True

    return changed


def prepare_document_rollback_plan(
    conn: Any,
    target_ids: list[str],
    *,
    kb_id: int | None = None,
) -> tuple[dict[int, Provenance], dict[str, tuple[float | None, str]]]:
    """Warm provenance and precompute post-rollback FTS bodies outside write locks."""
    if not target_ids:
        return {}, {}
    import copy
    import json
    from ..store import db as dbm

    provenance_by_kb: dict[int, Provenance] = {}
    sim_entities: dict[tuple[int, str], Entity] = {}
    orig_updated_at: dict[str, float | None] = {}
    mutated_keys: set[tuple[int, str]] = set()

    for did in target_ids:
        doc_q = "SELECT meta, kb_id FROM documents WHERE id=?"
        doc_p: list[Any] = [did]
        if kb_id is not None:
            doc_q += " AND kb_id=?"
            doc_p.append(kb_id)
        row = conn.execute(doc_q, tuple(doc_p)).fetchone()
        if not row or not row["meta"]:
            continue
        try:
            meta = json.loads(row["meta"]) if isinstance(row["meta"], str) else row["meta"]
        except Exception:
            continue
        decisions = get_resolution_log_from_meta(meta if isinstance(meta, dict) else None)
        doc_kb_id = int(row["kb_id"])
        given = provenance_by_kb.setdefault(doc_kb_id, Provenance(conn, doc_kb_id))
        for decision in reversed(decisions):
            if decision.decision not in ("MERGE", "CREATE_NEW") or not decision.target_entity_id:
                continue
            target_id = str(decision.target_entity_id)
            key = (doc_kb_id, target_id)
            cand = sim_entities.get(key)
            if cand is None:
                loaded = dbm.get_entity(conn, target_id, kb_id=doc_kb_id)
                if loaded is None:
                    continue
                orig_updated_at[target_id] = loaded.updated_at
                cand = copy.deepcopy(loaded)
                sim_entities[key] = cand
            if _apply_rollback_to_entity(conn, decision, cand, doc_kb_id, document_id=did, gone=target_ids, provenance=given):
                mutated_keys.add(key)

    precomputed_fts: dict[str, tuple[float | None, str]] = {}
    for key in mutated_keys:
        _, target_id = key
        simulated_ent = sim_entities[key]
        precomputed_fts[target_id] = (orig_updated_at.get(target_id), dbm.compute_entity_fts_body(simulated_ent))
    return provenance_by_kb, precomputed_fts


def rollback_resolution(
    conn: Any,
    decision: ResolutionDecision,
    kb_id: int | None = None,
    *,
    document_id: str | None = None,
    gone: Any = (),
    provenance: Provenance | None = None,
    commit: bool = True,
    precomputed_fts: dict[str, tuple[float | None, str]] | None = None,
) -> bool:
    """단일 ResolutionDecision에 기록된 rollback_payload를 기반으로 엔티티 상태를 안전하게 원복.

    The entity stays in its knowledge base: the write uses the ``kb_id`` of the entity row, never a guessed one. With ``kb_id`` the entity must be in that knowledge base; else nothing changes and the result is False.

    ``document_id``: the document of the decision. ``gone``: the other documents that go with this rollback. The remaining sources of the entity are its sources without these documents and without the added source.
    - A ``MERGE`` removes the aliases and the observations that the payload added, but not one that a remaining source gave (``Provenance``).
    - With ``document_id`` a ``MERGE`` also removes what the document gave and the payload does not have (the document can have kept a value of a document that went before), but only when it knows what each remaining source gave.
    - With ``document_id`` a ``CREATE_NEW`` removes what the document gave (all of it was added by the document) and its source, when the entity has a remaining source. An entity with no remaining source does not change (the prune step deletes it). Without ``document_id`` a ``CREATE_NEW`` changes nothing.
    """
    if decision.decision not in ("MERGE", "CREATE_NEW") or not decision.target_entity_id:
        return False
    payload = decision.rollback_payload if isinstance(decision.rollback_payload, dict) else None
    if decision.decision == "MERGE" and payload is None:
        return False
    if decision.decision == "CREATE_NEW" and document_id is None:
        return False

    from ..store import db as dbm

    target_id = decision.target_entity_id
    owner = conn.execute("SELECT kb_id FROM entities WHERE id=?", (target_id,)).fetchone()
    if owner is None or (kb_id is not None and int(owner[0]) != int(kb_id)):
        return False
    entity_kb_id = int(owner[0])
    cand = dbm.get_entity(conn, target_id, kb_id=entity_kb_id)
    if not cand:
        return False
    orig_updated_at = cand.updated_at
    if provenance is None or provenance.kb_id != entity_kb_id:
        provenance = Provenance(conn, entity_kb_id)

    changed = _apply_rollback_to_entity(conn, decision, cand, entity_kb_id, document_id=document_id, gone=gone, provenance=provenance)

    rollback_doc_id = document_id or (payload.get("added_source") if isinstance(payload, dict) else None)
    bridges_deleted = 0
    if isinstance(rollback_doc_id, str) and rollback_doc_id:
        has_bridges = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cross_layer_bridges'").fetchone() is not None
        if has_bridges:
            bridges_deleted = conn.execute(
                "DELETE FROM cross_layer_bridges WHERE source_kb_id=? AND source_entity_id=? AND source_document_id=? AND origin='ingest_grounded'",
                (entity_kb_id, target_id, rollback_doc_id),
            ).rowcount

    if changed:
        precomputed_fts_body: str | None = None
        if precomputed_fts and target_id in precomputed_fts:
            entry_updated_at, entry_body = precomputed_fts[target_id]
            if entry_updated_at == orig_updated_at:
                precomputed_fts_body = entry_body
        dbm.upsert_entity(conn, cand, kb_id=entity_kb_id, commit=commit, precomputed_fts_body=precomputed_fts_body)
        return True
    if bridges_deleted > 0:
        if commit:
            conn.commit()
        return True
    return False


def get_all_resolution_decisions(
    conn: Any,
    limit: int = 100,
    offset: int = 0,
    kb_id: int | None = None,
) -> list[dict[str, Any]]:
    """모든 문서의 meta에서 엔티티 변경/해소 결정 스트림(Decision Stream)을 최신순으로 집계 조회."""
    import json

    cur = conn.cursor()
    if kb_id is not None:
        cur.execute(
            """
            SELECT id, title, fetched_at, meta
            FROM documents
            WHERE kb_id = ? AND meta LIKE '%"resolution_log"%'
            ORDER BY fetched_at DESC, id DESC
            LIMIT 200
            """,
            (kb_id,),
        )
    else:
        cur.execute(
            """
            SELECT id, title, fetched_at, meta
            FROM documents
            WHERE meta LIKE '%"resolution_log"%'
            ORDER BY fetched_at DESC, id DESC
            LIMIT 200
            """
        )
    rows = cur.fetchall()
    all_decisions: list[dict[str, Any]] = []
    for doc_id, doc_title, fetched_at, raw_meta in rows:
        if not raw_meta:
            continue
        try:
            meta = json.loads(raw_meta) if isinstance(raw_meta, str) else raw_meta
        except Exception:
            continue
        decisions = get_resolution_log_from_meta(meta)
        for d in decisions:
            d_dict = d.to_dict()
            d_dict["document_id"] = doc_id
            d_dict["document_title"] = doc_title or doc_id
            d_dict["document_fetched_at"] = fetched_at
            all_decisions.append(d_dict)

    all_decisions.sort(
        key=lambda x: (x.get("timestamp") or x.get("document_fetched_at") or 0),
        reverse=True,
    )
    return all_decisions[offset : offset + limit]


# --- Heatmap Matrix 생성 엔진 (Jev 및 Fallback) ---


def build_fallback_matrix(
    document_id: str,
    extracted_entities: list[Entity | str],
    candidate_entities: list[Entity | str],
    decisions: list[ResolutionDecision] | None = None,
    default_base_score: float = 0.05,
) -> HeatmapMatrixData:
    """Jev 미사용 시 기존 코사인 유사도 및 어휘 일치 결정을 투영한 Fallback 매트릭스 생성.

    수치나 텍스트 없이 프론트엔드가 순수 색조 농도로 렌더링할 수 있도록 0.0~1.0 계조를 구성합니다.
    """
    row_names = [e.name if isinstance(e, Entity) else str(e) for e in extracted_entities]
    col_names = [e.name if isinstance(e, Entity) else str(e) for e in candidate_entities]

    # 기본 그리드 초기화
    matrix: list[list[float]] = [
        [default_base_score for _ in range(len(col_names))] for _ in range(len(row_names))
    ]

    import difflib

    # 결정 기록 맵 구성
    dec_map: dict[tuple[str, str], float] = {}
    dec_map_lower: dict[tuple[str, str], float] = {}
    if decisions:
        for d in decisions:
            if d.candidate:
                score = d.score if d.score is not None else (1.0 if d.decision == "MERGE" else 0.85)
                dec_map[(d.entity, d.candidate)] = float(score)
                dec_map_lower[(d.entity.lower().strip(), d.candidate.lower().strip())] = float(score)

    for r_idx, r_name in enumerate(row_names):
        r_lower = r_name.lower().strip()
        r_tokens = set(r_lower.split())
        for c_idx, c_name in enumerate(col_names):
            c_lower = c_name.lower().strip()
            c_tokens = set(c_lower.split())
            if (r_name, c_name) in dec_map:
                matrix[r_idx][c_idx] = dec_map[(r_name, c_name)]
            elif (r_lower, c_lower) in dec_map_lower:
                matrix[r_idx][c_idx] = dec_map_lower[(r_lower, c_lower)]
            elif r_lower == c_lower:
                matrix[r_idx][c_idx] = 1.0
            elif (r_lower in c_lower or c_lower in r_lower) and min(len(r_lower), len(c_lower)) >= 3:
                sub_ratio = min(len(r_lower), len(c_lower)) / max(len(r_lower), len(c_lower))
                matrix[r_idx][c_idx] = round(0.55 + 0.35 * sub_ratio, 4)
            elif r_tokens and c_tokens and (r_tokens & c_tokens):
                jaccard = len(r_tokens & c_tokens) / len(r_tokens | c_tokens)
                matrix[r_idx][c_idx] = round(0.40 + 0.45 * jaccard, 4)
            else:
                sim = difflib.SequenceMatcher(None, r_lower, c_lower).ratio()
                if sim >= 0.5:
                    matrix[r_idx][c_idx] = round(sim * 0.85, 4)
                else:
                    matrix[r_idx][c_idx] = default_base_score

    return HeatmapMatrixData(
        document_id=document_id,
        rows=row_names,
        cols=col_names,
        matrix=matrix,
        generated_by="fallback_vector",
    )


def evaluate_decision_matrix(
    settings: Any,
    document_id: str,
    extracted_entities: list[Entity | str],
    candidate_entities: list[Entity | str],
    decisions: list[ResolutionDecision] | None = None,
) -> HeatmapMatrixData:
    """HeatmapMatrixData 생성.

    Jev 는 판정 권한 없이 shadow 평가만 하므로(extract/jev.py) 히트맵은 항상 기존 결정·어휘 유사도로 그린다.
    예전 `_call_jev_matrix_api` 스텁은 Jev 를 호출하지 않고 `generated_by="jev"` 를 붙여 증거를 오염시켜 제거했다.
    """
    return build_fallback_matrix(
        document_id=document_id,
        extracted_entities=extracted_entities,
        candidate_entities=candidate_entities,
        decisions=decisions,
    )
