"""지식 그래프 저장소 — 전역 엔티티 및 관계(엣지) 조작 추상화 (Phase 2).

SQLite 백엔드와 연결되어 횡단형 엣지(Edge)의 검증, 생성, 중복 제거, 갱신을 안전하고 일관성 있게 제공한다.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from typing import Any

from ..ontology.base import Entity, Relation
from ..ontology.tbox import canonical_relation_name
from . import db as dbm
from .inference import (
    TBoxValidationError,
    detect_and_tag_contradictions,
    materialize_symmetry_for_edge,
    validate_edge_for_commit,
)


class GraphStore:
    """지식 그래프 저장소 및 엣지 관리자."""

    def __init__(self, conn: sqlite3.Connection, kb_id: int = 0):
        self.conn = conn
        self.kb_id = kb_id

    def add_edge(
        self,
        source_id: str,
        target_id: str,
        rel_type: str,
        *,
        confidence: float = 1.0,
        props: dict | None = None,
        sources: list[str] | None = None,
        provisional: bool = False,
        origin: str = "asserted",
        rule_id: str | None = None,
        valid_from: str | None = None,
        valid_to: str | None = None,
        literal_text: str | None = None,
        extraction_id: int | None = None,
        evidence: Sequence[dict[str, Any]] | None = None,
        materialize_symmetry: bool = True,
        strict: bool = False,
        commit: bool = True,
        worldview: str | None = None,
    ) -> Relation | None:
        """두 엔티티 사이에 엣지를 안전하게 추가하거나 갱신한다.

        - 자기 자신으로의 루프(source_id == target_id)는 거부한다.
        - 존재하지 않는 엔티티 ID는 거부한다.
        - 온톨로지 도메인/레인지 및 비순환(RULE_ACYCLIC) 제약을 검증한다.
        - 이미 존재하는 동일 (type, source, target) 엣지는 upsert_relation 으로 병합하며 proposition/evidence, RULE_SYMMETRY, RULE_CONTRADICTION 을 함께 갱신한다.

        ``worldview`` is the judgement of the relation in this call (``real``, ``fictional``, or None when it is not judged); it goes to ``dbm.upsert_relation`` (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md U4, U6).
        """
        if not source_id or not target_id:
            if strict:
                raise ValueError("source_id and target_id are required")
            return None

        src = dbm.get_entity(self.conn, source_id, kb_id=self.kb_id)
        tgt = dbm.get_entity(self.conn, target_id, kb_id=self.kb_id)
        if src is None or tgt is None:
            if strict:
                raise ValueError(f"Entity not found for edge {source_id!r} -> {target_id!r} in kb_id={self.kb_id}")
            return None

        props_dict = dict(props or {})
        raw_vf = valid_from if valid_from is not None else (props_dict.get("valid_from") if props_dict.get("valid_from") is not None else props_dict.get("valid_at"))
        raw_vt = valid_to if valid_to is not None else (props_dict.get("valid_to") if props_dict.get("valid_to") is not None else props_dict.get("invalid_at"))

        canon_rtype = canonical_relation_name(rel_type) or rel_type.strip()
        existing = self.get_edge(source_id, target_id, canon_rtype) or (self.get_edge(source_id, target_id, rel_type) if canon_rtype != rel_type else None)
        check_cycle = existing is None

        try:
            ev = validate_edge_for_commit(
                self.conn,
                kb_id=self.kb_id,
                source_id=source_id,
                target_id=target_id,
                rel_type=rel_type,
                source_type=src.type,
                target_type=tgt.type,
                provisional=provisional,
                valid_from=raw_vf,
                valid_to=raw_vt,
                check_cycle=check_cycle,
            )
        except TBoxValidationError:
            if strict:
                raise
            return None

        rel = Relation(
            type=ev.canonical_type,
            source_id=source_id,
            target_id=target_id,
            props=props_dict,
            sources=list(sources or []),
            confidence=confidence,
            provisional=ev.provisional,
        )
        dbm.upsert_relation(
            self.conn,
            rel,
            kb_id=self.kb_id,
            origin=origin,
            rule_id=rule_id,
            valid_from=ev.valid_from,
            valid_to=ev.valid_to,
            literal_text=literal_text,
            extraction_id=extraction_id,
            evidence=evidence,
            worldview=worldview,
            commit=False,
        )

        if origin != "rule_inferred" and materialize_symmetry:
            materialize_symmetry_for_edge(
                self.conn,
                kb_id=self.kb_id,
                source_id=source_id,
                target_id=target_id,
                rel_type=ev.canonical_type,
                confidence=confidence,
                provisional=ev.provisional,
                valid_from=ev.valid_from,
                valid_to=ev.valid_to,
                sources=sources,
                commit=False,
            )

        detect_and_tag_contradictions(self.conn, kb_id=self.kb_id, dry_run=False, commit=False)
        if commit:
            self.conn.commit()
        return self.get_edge(source_id, target_id, ev.canonical_type)

    def has_edge(
        self,
        source_id: str,
        target_id: str,
        rel_type: str | None = None,
        bidirectional: bool = True,
    ) -> bool:
        """두 노드 사이에 엣지가 이미 존재하는지 여부 확인."""
        if not source_id or not target_id:
            return False

        if bidirectional:
            if rel_type:
                row = self.conn.execute(
                    """SELECT 1 FROM relations
                    WHERE kb_id=? AND type=? AND ((source_id=? AND target_id=?) OR (source_id=? AND target_id=?))
                    LIMIT 1""",
                    (self.kb_id, rel_type, source_id, target_id, target_id, source_id),
                ).fetchone()
            else:
                row = self.conn.execute(
                    """SELECT 1 FROM relations
                    WHERE kb_id=? AND ((source_id=? AND target_id=?) OR (source_id=? AND target_id=?))
                    LIMIT 1""",
                    (self.kb_id, source_id, target_id, target_id, source_id),
                ).fetchone()
        else:
            if rel_type:
                row = self.conn.execute(
                    """SELECT 1 FROM relations
                    WHERE kb_id=? AND type=? AND source_id=? AND target_id=?
                    LIMIT 1""",
                    (self.kb_id, rel_type, source_id, target_id),
                ).fetchone()
            else:
                row = self.conn.execute(
                    """SELECT 1 FROM relations
                    WHERE kb_id=? AND source_id=? AND target_id=?
                    LIMIT 1""",
                    (self.kb_id, source_id, target_id),
                ).fetchone()

        return row is not None

    def get_edge(
        self,
        source_id: str,
        target_id: str,
        rel_type: str | None = None,
    ) -> Relation | None:
        """특정 방향과 타입의 엣지를 조회."""
        if rel_type:
            row = self.conn.execute(
                "SELECT * FROM relations WHERE kb_id=? AND type=? AND source_id=? AND target_id=? LIMIT 1",
                (self.kb_id, rel_type, source_id, target_id),
            ).fetchone()
        else:
            row = self.conn.execute(
                "SELECT * FROM relations WHERE kb_id=? AND source_id=? AND target_id=? LIMIT 1",
                (self.kb_id, source_id, target_id),
            ).fetchone()

        if row is None:
            return None
        return dbm._row_to_relation(row)

    def neighbors(self, entity_id: str) -> list[Relation]:
        """특정 노드와 연결된 모든 인접 엣지 조회."""
        return dbm.neighbors(self.conn, entity_id, kb_id=self.kb_id)

    def all_edges(self) -> list[Relation]:
        """전체 엣지 목록 조회."""
        return dbm.all_relations(self.conn, kb_id=self.kb_id)

    def all_nodes(self) -> list[Entity]:
        """전체 노드 목록 조회."""
        return dbm.all_entities(self.conn, kb_id=self.kb_id)
