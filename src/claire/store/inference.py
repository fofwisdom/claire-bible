"""Deterministic, zero-LLM TBox rule validation, inference, and contradiction SQLite orchestration (Phase 2)."""

from __future__ import annotations

import json
import sqlite3
import time
from collections import deque
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from ..core import ids
from ..ontology.base import Relation, canonical_punct_norm, norm_lookup_variants, normalize_name
from ..ontology.inference import (
    ContradictionRecord,
    EdgeValidationResult,
    KBReconcileReport,
    ReconcileSummary,
    TBoxCycleDetectedError,
    TBoxDisjointRelationError,
    TBoxDomainViolationError,
    TBoxSelfLoopError,
    TBoxValidationError,
    compute_transitive_decay,
    deterministic_contradiction_group_id,
    deterministic_schema_mismatch_group_id,
    extract_minimal_witness_cycles,
    is_symmetry_satisfied_in_rows,
    safe_props_dict,
    safe_sources_list,
    schema_mismatch_guidance,
    summary_worldview,
    tarjan_sccs,
    transitive_worldview,
)
from ..ontology.registry import validate_relation
from ..ontology.tbox import get_tbox
from . import db as dbm
from .knowledge_base import kb_label as kb_label_text
from .temporal import intervals_overlap, try_normalize_utc_instant, validate_temporal_interval

__all__ = [
    "ContradictionRecord",
    "EdgeValidationResult",
    "KBReconcileReport",
    "ReconcileSummary",
    "TBoxCycleDetectedError",
    "TBoxDisjointRelationError",
    "TBoxDomainViolationError",
    "TBoxSelfLoopError",
    "TBoxValidationError",
    "check_acyclic",
    "detect_and_tag_contradictions",
    "find_acyclic_path",
    "materialize_symmetry_for_edge",
    "migrate_legacy_duplicate_entities",
    "migrate_legacy_relations",
    "reconcile_all_kbs",
    "reconcile_kb",
    "unwitnessed_transitive_proposition_ids",
    "validate_edge_for_commit",
]


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1", (table_name,)).fetchone()
    return row is not None


def _column_names(conn: sqlite3.Connection, table_name: str) -> set[str]:
    return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table_name})").fetchall()}


def _effective_bounds(raw_vf: object, raw_vt: object, props_dict: dict[str, Any] | None = None) -> tuple[str | None, str | None]:
    p = props_dict or {}
    cand_vf = raw_vf if raw_vf is not None else (p.get("valid_from") if p.get("valid_from") is not None else p.get("valid_at"))
    cand_vt = raw_vt if raw_vt is not None else (p.get("valid_to") if p.get("valid_to") is not None else p.get("invalid_at"))
    vf = try_normalize_utc_instant(cand_vf)
    vt = try_normalize_utc_instant(cand_vt)
    if vf is not None and vt is not None and vf > vt:
        return None, None
    return vf, vt


def _intersect_intervals(vf1: str | None, vt1: str | None, vf2: str | None, vt2: str | None) -> tuple[bool, str | None, str | None]:
    if not intervals_overlap(vf1, vt1, vf2, vt2):
        return False, None, None
    iv_from = vf1 if vf2 is None else (vf2 if vf1 is None else max(vf1, vf2))
    iv_to = vt1 if vt2 is None else (vt2 if vt1 is None else min(vt1, vt2))
    return True, iv_from, iv_to


def _family_sql_variants(family: frozenset[str]) -> tuple[str, ...]:
    variants = sorted({name for name in family if name})
    return tuple(variants)


def _interval_contains(vf1: str | None, vt1: str | None, vf2: str | None, vt2: str | None) -> bool:
    vf_ok = (vf1 is None) or (vf2 is not None and vf1 <= vf2)
    vt_ok = (vt1 is None) or (vt2 is not None and vt2 <= vt1)
    return vf_ok and vt_ok


def find_acyclic_path(conn: sqlite3.Connection, *, kb_id: int, source_id: str, target_id: str, rel_type: str, valid_from: str | None = None, valid_to: str | None = None, extra_edges: Sequence[tuple[str, str, str] | tuple[str, str, str, str | None, str | None]] | None = None) -> list[str] | None:
    """Return a cycle node list [source_id, target_id, ..., source_id] if adding (source_id, rel_type, target_id) over [valid_from, valid_to) creates a temporally overlapping cycle in the acyclic family."""
    reg = get_tbox()
    family = reg.acyclic_family(rel_type)
    if not family:
        return None
    if not source_id or not target_id:
        return None
    if source_id == target_id:
        return [source_id, target_id]

    norm_vf, norm_vt = validate_temporal_interval(valid_from, valid_to)
    if norm_vf is not None and norm_vt is not None and norm_vf == norm_vt:
        return None

    family_list = _family_sql_variants(family)
    placeholders = ",".join("?" for _ in family_list)
    adj: dict[str, list[tuple[str, str | None, str | None]]] = {}
    seen_edges: set[tuple[str, str, str | None, str | None]] = set()
    prop_triples: set[tuple[str, str, str]] = set()

    def _add_dir_edge(s: str, t: str, vf: str | None, vt: str | None) -> None:
        if not s or not t:
            return
        if vf is not None and vt is not None and vf == vt:
            return
        key = (s, t, vf, vt)
        if key in seen_edges:
            return
        seen_edges.add(key)
        adj.setdefault(s, []).append((t, vf, vt))

    if _table_exists(conn, "propositions"):
        rows = conn.execute(f"SELECT subject_entity_id, predicate, object_entity_id, valid_from, valid_to FROM propositions WHERE kb_id = ? AND superseded_at IS NULL AND object_entity_id IS NOT NULL AND predicate IN ({placeholders})", (int(kb_id), *family_list)).fetchall()
        for r in rows:
            s = str(r[0])
            pred = str(r[1])
            t = str(r[2])
            canon_pred = reg.canonical_relation_name(pred) or pred
            prop_triples.add((s, canon_pred, t))
            ev_vf, ev_vt = _effective_bounds(r[3], r[4])
            _add_dir_edge(s, t, ev_vf, ev_vt)

    rel_cols = _column_names(conn, "relations") if _table_exists(conn, "relations") else set()
    if rel_cols:
        sup_filter = " AND superseded_at IS NULL" if "superseded_at" in rel_cols else ""
        vf_col = "valid_from" if "valid_from" in rel_cols else "NULL AS valid_from"
        vt_col = "valid_to" if "valid_to" in rel_cols else "NULL AS valid_to"
        rows = conn.execute(f"SELECT source_id, type, target_id, props, {vf_col}, {vt_col} FROM relations WHERE kb_id = ?{sup_filter} AND type IN ({placeholders})", (int(kb_id), *family_list)).fetchall()
        for r in rows:
            s = str(r["source_id"])
            pred = str(r["type"])
            t = str(r["target_id"])
            canon_pred = reg.canonical_relation_name(pred) or pred
            if (s, canon_pred, t) in prop_triples:
                continue
            ev_vf, ev_vt = _effective_bounds(r["valid_from"], r["valid_to"], safe_props_dict(r["props"]))
            _add_dir_edge(s, t, ev_vf, ev_vt)

    for item in extra_edges or ():
        if len(item) == 3:
            s, t, rt = item
            ev_vf, ev_vt = None, None
        else:
            s, t, rt, raw_vf, raw_vt = item
            ev_vf, ev_vt = validate_temporal_interval(raw_vf, raw_vt)
        canon = reg.canonical_relation_name(rt) or rt.strip()
        if canon in family:
            _add_dir_edge(str(s), str(t), ev_vf, ev_vt)

    states: list[tuple[str, int | None]] = [(target_id, None)]
    queue: deque[tuple[int, str | None, str | None]] = deque([(0, norm_vf, norm_vt)])
    seen_intervals: dict[str, list[tuple[str | None, str | None]]] = {target_id: [(norm_vf, norm_vt)]}

    while queue:
        state_idx, cur_vf, cur_vt = queue.popleft()
        cur_node = states[state_idx][0]
        for nxt, edge_vf, edge_vt in adj.get(cur_node, ()):
            ok, nxt_vf, nxt_vt = _intersect_intervals(cur_vf, cur_vt, edge_vf, edge_vt)
            if not ok:
                continue
            if nxt == source_id:
                path_rev = [source_id]
                trace: int | None = state_idx
                while trace is not None:
                    node_val, trace = states[trace]
                    path_rev.append(node_val)
                path_rev.reverse()
                return [source_id, *path_rev]
            prev_list = seen_intervals.get(nxt, ())
            if any(_interval_contains(p_vf, p_vt, nxt_vf, nxt_vt) for p_vf, p_vt in prev_list):
                continue
            on_path = False
            trace = state_idx
            while trace is not None:
                if states[trace][0] == nxt:
                    on_path = True
                    break
                trace = states[trace][1]
            if on_path:
                continue
            seen_intervals.setdefault(nxt, []).append((nxt_vf, nxt_vt))
            nxt_idx = len(states)
            states.append((nxt, state_idx))
            queue.append((nxt_idx, nxt_vf, nxt_vt))

    return None


def check_acyclic(conn: sqlite3.Connection, *, kb_id: int, source_id: str, target_id: str, rel_type: str, valid_from: str | None = None, valid_to: str | None = None, extra_edges: Sequence[tuple[str, str, str] | tuple[str, str, str, str | None, str | None]] | None = None) -> bool:
    """Return True when adding (source_id, rel_type, target_id) over [valid_from, valid_to) would create a temporally overlapping cycle in the acyclic family."""
    return find_acyclic_path(conn, kb_id=kb_id, source_id=source_id, target_id=target_id, rel_type=rel_type, valid_from=valid_from, valid_to=valid_to, extra_edges=extra_edges) is not None


def validate_edge_for_commit(conn: sqlite3.Connection, *, kb_id: int, source_id: str, target_id: str, rel_type: str, source_type: str, target_type: str, provisional: bool = False, valid_from: str | None = None, valid_to: str | None = None, check_cycle: bool = True, extra_edges: Sequence[tuple[str, str, str] | tuple[str, str, str, str | None, str | None]] | None = None) -> EdgeValidationResult:
    """Validate temporal bounds, self-loop/acyclicity, and TBox domain/range before committing an edge."""
    norm_vf, norm_vt = validate_temporal_interval(valid_from, valid_to)
    reg = get_tbox()
    canon_rtype = reg.canonical_relation_name(rel_type) or rel_type.strip()

    if not source_id or not target_id:
        raise TBoxValidationError("source_id and target_id are required.", code="dangling_relation_endpoint", details={"source_id": source_id, "target_id": target_id, "relation_type": canon_rtype})

    if source_id == target_id:
        if reg.acyclic_family(canon_rtype):
            raise TBoxCycleDetectedError(f"Self-loop detected for acyclic relation {canon_rtype!r}.", details={"source_id": source_id, "target_id": target_id, "relation_type": canon_rtype, "cycle": [source_id, target_id]})
        raise TBoxSelfLoopError(f"Self-loop relation on {source_id!r} is forbidden.", details={"source_id": source_id, "target_id": target_id, "relation_type": canon_rtype})

    vr = validate_relation(canon_rtype, source_type, target_type)
    if not vr.ok and not provisional:
        raise TBoxDomainViolationError(vr.reason, details={"relation_type": canon_rtype, "source_type": source_type, "target_type": target_type})

    if extra_edges:
        cur_rdef = reg.get_relation(canon_rtype)
        if cur_rdef is not None:
            for item in extra_edges:
                if len(item) == 3:
                    s, t, rt = item
                    ev_vf, ev_vt = None, None
                else:
                    s, t, rt, raw_vf, raw_vt = item
                    ev_vf, ev_vt = validate_temporal_interval(raw_vf, raw_vt)
                if str(s) != source_id or str(t) != target_id:
                    continue
                if not intervals_overlap(norm_vf, norm_vt, ev_vf, ev_vt):
                    continue
                prev_rdef = reg.get_relation(rt)
                if prev_rdef is not None and prev_rdef.name != cur_rdef.name and (prev_rdef.name in cur_rdef.disjoint_with or cur_rdef.name in prev_rdef.disjoint_with):
                    raise TBoxDisjointRelationError(
                        f"Relation {cur_rdef.name!r} conflicts with disjoint relation {prev_rdef.name!r} on ({source_id!r}, {target_id!r}).",
                        details={"source_id": source_id, "target_id": target_id, "relation_type": cur_rdef.name, "conflicting_relation": prev_rdef.name},
                    )

    if check_cycle:
        cycle = find_acyclic_path(conn, kb_id=kb_id, source_id=source_id, target_id=target_id, rel_type=canon_rtype, valid_from=norm_vf, valid_to=norm_vt, extra_edges=extra_edges)
        if cycle is not None:
            raise TBoxCycleDetectedError(f"Cycle detected for acyclic relation {canon_rtype!r}: {' -> '.join(cycle)}", details={"relation_type": canon_rtype, "cycle": cycle})

    return EdgeValidationResult(ok=True, provisional=bool(vr.provisional or provisional), canonical_type=canon_rtype, valid_from=norm_vf, valid_to=norm_vt)


def _edge_sources_map(conn: sqlite3.Connection, kb_id: int) -> dict[tuple[str, str, str], list[str]]:
    if not _table_exists(conn, "relations"):
        return {}
    rel_cols = _column_names(conn, "relations")
    sup_filter = " AND superseded_at IS NULL" if "superseded_at" in rel_cols else ""
    rows = conn.execute(f"SELECT type, source_id, target_id, sources FROM relations WHERE kb_id = ?{sup_filter}", (int(kb_id),)).fetchall()
    out: dict[tuple[str, str, str], list[str]] = {}
    for r in rows:
        out[(str(r["source_id"]), str(r["type"]), str(r["target_id"]))] = safe_sources_list(r["sources"])
    return out


def _symmetry_mirror_worldview(rows: Sequence[Mapping[str, Any]], *, subject_id: str, predicates: frozenset[str] | set[str], object_id: str) -> str | None:
    """Return the worldview that a symmetric proposition takes (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 8): the summary of the asserted and cross-linked propositions of the mirrored triple (``subject_id``, one of ``predicates``, ``object_id``) in ``rows``. A predicate matches by its name or by its canonical TBox name."""
    reg = get_tbox()
    return summary_worldview(p.get("worldview") for p in rows if p["origin"] in ("asserted", "cross_linked") and p["subject_entity_id"] == subject_id and p["object_entity_id"] == object_id and (p["predicate"] in predicates or reg.canonical_relation_name(str(p["predicate"])) in predicates))


def _set_symmetry_worldview(conn: sqlite3.Connection, *, kb_id: int, subject_id: str, predicate: str, object_id: str, worldview: str | None) -> bool:
    """Give ``worldview`` to each active RULE_SYMMETRY proposition of one triple that has a different value, and sync the relation row. Return True when a row changed."""
    curated_guard = " AND COALESCE(worldview_source, '') != 'human_curated'" if "worldview_source" in _column_names(conn, "propositions") else ""
    changed = conn.execute(
        f"UPDATE propositions SET worldview = ? WHERE kb_id = ? AND subject_entity_id = ? AND predicate = ? AND object_entity_id = ? AND origin = 'rule_inferred' AND rule_id = 'RULE_SYMMETRY' AND superseded_at IS NULL AND worldview IS NOT ?{curated_guard}",
        (worldview, int(kb_id), subject_id, predicate, object_id, worldview),
    ).rowcount
    if changed:
        dbm._sync_relation_worldview(conn, int(kb_id), subject_id, predicate, object_id)
    return bool(changed)


def materialize_symmetry_for_edge(conn: sqlite3.Connection, *, kb_id: int, source_id: str, target_id: str, rel_type: str, confidence: float = 1.0, provisional: bool = False, valid_from: str | None = None, valid_to: str | None = None, sources: Sequence[str] | None = None, commit: bool = False) -> bool:
    """Materialize 1-hop RULE_SYMMETRY inverse edge when RelationDef has symmetric=True and materialize_symmetry=True.

    The inverse proposition takes the worldview of the propositions that it mirrors: the summary of the active asserted and cross-linked propositions of (``source_id``, ``rel_type``, ``target_id``). An inverse proposition that is there already gets this worldview also when the function adds no edge.
    """
    reg = get_tbox()
    rdef = reg.get_relation(rel_type)
    if rdef is None or not (rdef.symmetric and rdef.materialize_symmetry) or not source_id or not target_id or source_id == target_id:
        return False

    norm_vf, norm_vt = validate_temporal_interval(valid_from, valid_to)
    rev_type = rdef.inverse_of or rdef.name
    conf = max(0.0, min(1.0, float(confidence)))
    clean_sources = safe_sources_list(list(sources or []))

    mirror_wv: str | None = None
    if _table_exists(conn, "propositions"):
        mirror_preds = sorted({rel_type, rdef.name})
        mirror_rows = conn.execute(f"SELECT subject_entity_id, predicate, object_entity_id, origin, worldview FROM propositions WHERE kb_id = ? AND subject_entity_id = ? AND object_entity_id = ? AND superseded_at IS NULL AND predicate IN ({','.join('?' for _ in mirror_preds)})", (int(kb_id), source_id, target_id, *mirror_preds)).fetchall()
        mirror_wv = _symmetry_mirror_worldview([dict(r) for r in mirror_rows], subject_id=source_id, predicates=set(mirror_preds), object_id=target_id)
        refreshed = _set_symmetry_worldview(conn, kb_id=int(kb_id), subject_id=target_id, predicate=rev_type, object_id=source_id, worldview=mirror_wv)
        existing_rows = conn.execute("SELECT id, subject_entity_id, predicate, object_entity_id, origin, rule_id, confidence, valid_from, valid_to, provisional FROM propositions WHERE kb_id = ? AND subject_entity_id = ? AND predicate = ? AND object_entity_id = ? AND superseded_at IS NULL", (int(kb_id), target_id, rev_type, source_id)).fetchall()
        rel_row = conn.execute("SELECT sources FROM relations WHERE kb_id = ? AND type = ? AND source_id = ? AND target_id = ?", (int(kb_id), rev_type, target_id, source_id)).fetchone()
        rel_sources = safe_sources_list(rel_row["sources"]) if rel_row is not None else None
        prop_dicts = [{"subject_entity_id": str(r["subject_entity_id"]), "predicate": str(r["predicate"]), "object_entity_id": str(r["object_entity_id"]), "origin": str(r["origin"]), "confidence": float(r["confidence"]), "valid_from": r["valid_from"], "valid_to": r["valid_to"]} for r in existing_rows]
        if is_symmetry_satisfied_in_rows(prop_dicts, target_id=target_id, rev_type=rev_type, source_id=source_id, norm_vf=norm_vf, norm_vt=norm_vt, conf=conf, req_sources=clean_sources, rel_sources=rel_sources):
            if refreshed and commit:
                conn.commit()
            return False

    rel = Relation(type=rev_type, source_id=target_id, target_id=source_id, sources=clean_sources, confidence=conf, provisional=bool(provisional))
    dbm.upsert_relation(conn, rel, kb_id=int(kb_id), origin="rule_inferred", rule_id="RULE_SYMMETRY", valid_from=norm_vf, valid_to=norm_vt, literal_text=None, worldview=mirror_wv, commit=commit)
    return True


def _load_active_relation_propositions(conn: sqlite3.Connection, kb_id: int, extra_props: Sequence[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    items_by_id: dict[str, dict[str, Any]] = {}
    if _table_exists(conn, "propositions"):
        prop_cols = _column_names(conn, "propositions")
        has_wv_source = "worldview_source" in prop_cols
        wv_src_sel = ", worldview_source" if has_wv_source else ""
        rows = conn.execute(f"SELECT id, subject_entity_id, predicate, object_entity_id, literal_text, origin, rule_id, provisional, confidence, valid_from, valid_to, contradiction_group_id, worldview{wv_src_sel} FROM propositions WHERE kb_id = ? AND superseded_at IS NULL AND object_entity_id IS NOT NULL AND predicate != 'observation' ORDER BY recorded_at ASC, id ASC", (int(kb_id),)).fetchall()
        ev_docs_by_prop: dict[str, list[str]] = {}
        props_with_evidence: set[str] = set()
        if rows and _table_exists(conn, "proposition_evidence"):
            ev_cols = _column_names(conn, "proposition_evidence")
            ev_has_kb = "kb_id" in ev_cols
            ev_kb_sql = " WHERE kb_id = ?" if ev_has_kb else ""
            ev_params: tuple[Any, ...] = (int(kb_id),) if ev_has_kb else ()
            for er in conn.execute(f"SELECT proposition_id, document_id FROM proposition_evidence{ev_kb_sql} ORDER BY id ASC", ev_params).fetchall():
                pid_str = str(er["proposition_id"])
                props_with_evidence.add(pid_str)
                doc_val = er["document_id"]
                if doc_val is not None:
                    doc_str = str(doc_val).strip()
                    if doc_str:
                        bucket = ev_docs_by_prop.setdefault(pid_str, [])
                        if doc_str not in bucket:
                            bucket.append(doc_str)
        for r in rows:
            pid = str(r["id"])
            row_sources = list(r["sources"]) if "sources" in r.keys() else ev_docs_by_prop.get(pid, [])
            items_by_id[pid] = {
                "id": pid,
                "subject_entity_id": str(r["subject_entity_id"]),
                "predicate": str(r["predicate"]),
                "object_entity_id": str(r["object_entity_id"]),
                "literal_text": r["literal_text"],
                "origin": str(r["origin"]),
                "rule_id": r["rule_id"],
                "provisional": bool(r["provisional"]),
                "confidence": float(r["confidence"]),
                "valid_from": try_normalize_utc_instant(r["valid_from"]),
                "valid_to": try_normalize_utc_instant(r["valid_to"]),
                "contradiction_group_id": r["contradiction_group_id"],
                "worldview": r["worldview"],
                "worldview_source": r["worldview_source"] if has_wv_source else None,
                "sources": row_sources,
                "has_evidence": pid in props_with_evidence,
                "in_db": True,
            }
    for ep in extra_props or ():
        if not ep.get("object_entity_id") or ep.get("predicate") == "observation":
            continue
        pid = str(ep["id"])
        if pid not in items_by_id:
            ep_sources = list(ep.get("sources") or [])
            items_by_id[pid] = {
                "id": pid,
                "subject_entity_id": str(ep["subject_entity_id"]),
                "predicate": str(ep["predicate"]),
                "object_entity_id": str(ep["object_entity_id"]),
                "literal_text": ep.get("literal_text"),
                "origin": str(ep.get("origin") or "asserted"),
                "rule_id": ep.get("rule_id"),
                "provisional": bool(ep.get("provisional")),
                "confidence": float(ep.get("confidence", 1.0)),
                "valid_from": try_normalize_utc_instant(ep.get("valid_from")),
                "valid_to": try_normalize_utc_instant(ep.get("valid_to")),
                "contradiction_group_id": ep.get("contradiction_group_id"),
                "worldview": ep.get("worldview"),
                "sources": ep_sources,
                "has_evidence": bool(ep.get("has_evidence", bool(ep_sources))),
                "in_db": bool(ep.get("in_db", False)),
            }
    return list(items_by_id.values())


def unwitnessed_transitive_proposition_ids(props: Sequence[Mapping[str, Any]]) -> set[str]:
    """Return IDs of RULE_TRANSITIVE_2HOP / RULE_TRANSITIVE_3HOP propositions lacking a multi-hop witness among the supplied propositions."""
    if not props:
        return set()
    reg = get_tbox()
    by_kb: dict[int, list[dict[str, Any]]] = {}
    for raw in props:
        raw_kb = raw.get("kb_id")
        kid = int(raw_kb) if raw_kb is not None else 0
        pred = str(raw["predicate"])
        canon_pred = reg.canonical_relation_name(pred) or pred
        by_kb.setdefault(kid, []).append({
            "id": str(raw["id"]),
            "subject_entity_id": str(raw["subject_entity_id"]),
            "object_entity_id": str(raw["object_entity_id"]),
            "canon_pred": canon_pred,
            "origin": str(raw.get("origin") or "asserted"),
            "rule_id": str(raw["rule_id"]) if raw.get("rule_id") is not None else None,
            "vf": try_normalize_utc_instant(raw.get("valid_from")),
            "vt": try_normalize_utc_instant(raw.get("valid_to")),
        })

    invalid_ids: set[str] = set()
    for kb_props in by_kb.values():
        trans_by_pred: dict[str, list[dict[str, Any]]] = {}
        for p in kb_props:
            if p["origin"] == "rule_inferred" and p["rule_id"] in ("RULE_TRANSITIVE_2HOP", "RULE_TRANSITIVE_3HOP"):
                trans_by_pred.setdefault(p["canon_pred"], []).append(p)
        if not trans_by_pred:
            continue
        surviving_base = [p for p in kb_props if p["subject_entity_id"] != p["object_entity_id"] and not str(p["rule_id"] or "").startswith("RULE_TRANSITIVE_")]
        for canon_pred, tlist in trans_by_pred.items():
            rdef = reg.get_relation(canon_pred)
            if rdef is None or not rdef.transitive:
                invalid_ids.update(tp["id"] for tp in tlist)
                continue
            family = reg.relation_descendants(rdef.name) or frozenset({rdef.name})
            base_edges = [p for p in surviving_base if p["canon_pred"] in family]
            out_edges: dict[str, list[dict[str, Any]]] = {}
            for be in base_edges:
                out_edges.setdefault(be["subject_entity_id"], []).append(be)

            valid_2hop: set[tuple[str, str, str | None, str | None]] = set()
            two_hop_witnesses: list[tuple[str, str, str, str | None, str | None]] = []
            for ab in base_edges:
                a = ab["subject_entity_id"]
                b = ab["object_entity_id"]
                for bc in out_edges.get(b, ()):
                    c = bc["object_entity_id"]
                    if c == a or c == b:
                        continue
                    ok, iv_from, iv_to = _intersect_intervals(ab["vf"], ab["vt"], bc["vf"], bc["vt"])
                    if not ok:
                        continue
                    valid_2hop.add((a, c, iv_from, iv_to))
                    two_hop_witnesses.append((a, b, c, iv_from, iv_to))

            valid_3hop: set[tuple[str, str, str | None, str | None]] = set()
            if any(tp["rule_id"] == "RULE_TRANSITIVE_3HOP" for tp in tlist):
                for a, b, c, vf2, vt2 in two_hop_witnesses:
                    for cd in out_edges.get(c, ()):
                        d = cd["object_entity_id"]
                        if d in (a, b, c):
                            continue
                        ok, iv_from3, iv_to3 = _intersect_intervals(vf2, vt2, cd["vf"], cd["vt"])
                        if not ok:
                            continue
                        valid_3hop.add((a, d, iv_from3, iv_to3))

            for tp in tlist:
                key = (tp["subject_entity_id"], tp["object_entity_id"], tp["vf"], tp["vt"])
                if tp["rule_id"] == "RULE_TRANSITIVE_2HOP":
                    if key not in valid_2hop:
                        invalid_ids.add(tp["id"])
                elif tp["rule_id"] == "RULE_TRANSITIVE_3HOP":
                    if key not in valid_3hop:
                        invalid_ids.add(tp["id"])
    return invalid_ids


def _entity_node_map(conn: sqlite3.Connection, kb_id: int) -> dict[str, tuple[str, str]]:
    """Return {entity_id: (name, type)} for kb_id."""
    if not _table_exists(conn, "entities"):
        return {}
    cols = _column_names(conn, "entities")
    has_name = "name" in cols
    sel = "id, type, name" if has_name else "id, type"
    rows = conn.execute(f"SELECT {sel} FROM entities WHERE kb_id = ?", (int(kb_id),)).fetchall()
    return {str(r[0]): (str(r[2]) if has_name and r[2] is not None else str(r[0]), str(r[1])) for r in rows}


def _witness_nodes_payload(node_ids: Sequence[str], ent_meta: Mapping[str, tuple[str, str]]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for nid in node_ids:
        name, etype = ent_meta.get(nid, (nid, ""))
        out.append({"id": nid, "name": name, "type": etype})
    return out


def _domain_range_violation_code(reason: str) -> str:
    return "range_violation" if "target type" in reason else "domain_violation"


def _is_tbox_subclass(reg: Any, raw_type: str | None, target_class: str) -> bool:
    if not raw_type:
        return False
    canon = reg.canonical_class_name(raw_type)
    return canon is not None and reg.is_subclass_of(canon, target_class)


def _sync_or_supersede_relation(conn: sqlite3.Connection, kb_id: int, subj: str, pred: str, obj: str, now_ts: float) -> None:
    if not _table_exists(conn, "relations"):
        return
    has_active = conn.execute(
        "SELECT 1 FROM propositions WHERE kb_id = ? AND subject_entity_id = ? AND predicate = ? AND object_entity_id = ? AND superseded_at IS NULL LIMIT 1",
        (int(kb_id), subj, pred, obj),
    ).fetchone() is not None
    if has_active:
        dbm._sync_relation_from_active_propositions(conn, int(kb_id), subj, pred, obj)
        return
    rel_cols = _column_names(conn, "relations")
    if "superseded_at" in rel_cols:
        conn.execute(
            "UPDATE relations SET superseded_at = COALESCE(superseded_at, ?) WHERE kb_id = ? AND type = ? AND source_id = ? AND target_id = ?",
            (now_ts, int(kb_id), pred, subj, obj),
        )


def _upsert_migrated_member_of_relation(conn: sqlite3.Connection, *, kb_id: int, subj: str, obj: str, sources: list[str], conf: float, valid_from: str | None, valid_to: str | None, origin: str, recorded_at: float, worldview: str | None) -> None:
    if not _table_exists(conn, "relations"):
        return
    existing = conn.execute(
        "SELECT id, sources, confidence FROM relations WHERE kb_id = ? AND type = 'member_of' AND source_id = ? AND target_id = ?",
        (int(kb_id), subj, obj),
    ).fetchone()
    if existing is None:
        rel_obj = Relation(type="member_of", source_id=subj, target_id=obj, sources=sources, confidence=conf, provisional=False, worldview=worldview, created_at=recorded_at)
        conn.execute(
            """INSERT INTO relations
            (id, kb_id, type, source_id, target_id, props, sources, confidence, provisional, created_at, origin, rule_id, valid_from, valid_to, recorded_at, superseded_at, worldview)
            VALUES (?, ?, 'member_of', ?, ?, '{}', ?, ?, 0, ?, ?, NULL, ?, ?, ?, NULL, ?)""",
            (rel_obj.id, int(kb_id), subj, obj, json.dumps(sources, ensure_ascii=False), conf, recorded_at, origin, valid_from, valid_to, recorded_at, worldview),
        )
    else:
        cur_sources = safe_sources_list(existing["sources"])
        merged_sources = list(dict.fromkeys([*cur_sources, *sources]))
        merged_conf = max(float(existing["confidence"] if existing["confidence"] is not None else 0.0), conf)
        conn.execute(
            "UPDATE relations SET sources = ?, confidence = ?, provisional = 0, superseded_at = NULL WHERE id = ? AND kb_id = ?",
            (json.dumps(merged_sources, ensure_ascii=False), merged_conf, str(existing["id"]), int(kb_id)),
        )
    dbm._sync_relation_from_active_propositions(conn, int(kb_id), subj, "member_of", obj)


def migrate_legacy_relations(conn: sqlite3.Connection, *, kb_id: int, dry_run: bool = True, commit: bool = False) -> tuple[int, list[dict[str, Any]], set[str]]:
    """Deterministically migrate active non-provisional part_of (Person -> Org) propositions to member_of and supersede Person part_of RULE_TRANSITIVE_* propositions."""
    if not _table_exists(conn, "propositions") or not _table_exists(conn, "entities"):
        return 0, [], set()

    reg = get_tbox()
    now_ts = time.time()
    ent_types = {str(r[0]): str(r[1]) for r in conn.execute("SELECT id, type FROM entities WHERE kb_id = ?", (int(kb_id),)).fetchall()}

    prop_cols = _column_names(conn, "propositions")
    has_wv = "worldview" in prop_cols
    has_wv_source = "worldview_source" in prop_cols
    wv_sel = ", worldview" if has_wv else ""
    wv_src_sel = ", worldview_source" if has_wv_source else ""

    rows = conn.execute(
        f"SELECT id, subject_entity_id, predicate, object_entity_id, literal_text, origin, rule_id, provisional, confidence, valid_from, valid_to, recorded_at{wv_sel}{wv_src_sel} FROM propositions WHERE kb_id = ? AND superseded_at IS NULL AND object_entity_id IS NOT NULL ORDER BY recorded_at ASC, id ASC",
        (int(kb_id),),
    ).fetchall()

    migrated_rows: list[sqlite3.Row] = []
    bad_trans_rows: list[sqlite3.Row] = []
    for r in rows:
        pred = str(r["predicate"])
        if (reg.canonical_relation_name(pred) or pred) != "part_of":
            continue
        subj = str(r["subject_entity_id"])
        obj = str(r["object_entity_id"])
        if not _is_tbox_subclass(reg, ent_types.get(subj), "Person"):
            continue
        origin = str(r["origin"])
        rule_id = str(r["rule_id"] or "")
        if origin == "rule_inferred" and rule_id.startswith("RULE_TRANSITIVE_"):
            bad_trans_rows.append(r)
        elif not bool(r["provisional"]) and origin in ("asserted", "cross_linked") and _is_tbox_subclass(reg, ent_types.get(obj), "Org"):
            migrated_rows.append(r)

    if not migrated_rows and not bad_trans_rows:
        return 0, [], set()

    rel_sources_map = _edge_sources_map(conn, int(kb_id))
    has_ev_table = _table_exists(conn, "proposition_evidence")
    ev_cols = _column_names(conn, "proposition_evidence") if has_ev_table else set()
    ev_has_wv = "worldview" in ev_cols
    ev_has_wv_src = "worldview_source" in ev_cols

    ev_rows_by_prop: dict[str, list[sqlite3.Row]] = {}
    if migrated_rows and has_ev_table:
        ev_wv_sel = ", worldview" if ev_has_wv else ""
        ev_wv_src_sel = ", worldview_source" if ev_has_wv_src else ""
        ev_kb_filter = " AND kb_id = ?" if "kb_id" in ev_cols else ""
        mig_ids = [str(r["id"]) for r in migrated_rows]
        for start in range(0, len(mig_ids), 500):
            part = mig_ids[start : start + 500]
            placeholders = ",".join("?" for _ in part)
            params: list[Any] = list(part)
            if "kb_id" in ev_cols:
                params.append(int(kb_id))
            for er in conn.execute(
                f"SELECT proposition_id, document_id, extraction_id, quote, span_start, span_end, recorded_at{ev_wv_sel}{ev_wv_src_sel} FROM proposition_evidence WHERE proposition_id IN ({placeholders}){ev_kb_filter} ORDER BY id ASC",
                tuple(params),
            ).fetchall():
                ev_rows_by_prop.setdefault(str(er["proposition_id"]), []).append(er)

    virtual_member_props: list[dict[str, Any]] = []
    superseded_ids: set[str] = set()

    for r in migrated_rows:
        old_pid = str(r["id"])
        subj = str(r["subject_entity_id"])
        orig_pred = str(r["predicate"])
        obj = str(r["object_entity_id"])
        lit_text = r["literal_text"]
        origin = str(r["origin"])
        conf = max(0.0, min(1.0, float(r["confidence"])))
        norm_vf = try_normalize_utc_instant(r["valid_from"])
        norm_vt = try_normalize_utc_instant(r["valid_to"])
        rec_at = float(r["recorded_at"] if r["recorded_at"] is not None else now_ts)
        wv = r["worldview"] if has_wv else None
        wv_src = r["worldview_source"] if has_wv_source else None

        ev_rows = ev_rows_by_prop.get(old_pid, [])
        ev_docs = list(dict.fromkeys(str(er["document_id"]).strip() for er in ev_rows if er["document_id"] is not None and str(er["document_id"]).strip()))
        sources = ev_docs if ev_docs else list(rel_sources_map.get((subj, orig_pred, obj), ()))

        superseded_ids.add(old_pid)
        if dry_run:
            new_pid = dbm.deterministic_proposition_id(kb_id=int(kb_id), subject_entity_id=subj, predicate="member_of", object_entity_id=obj, literal_text=lit_text, valid_from=norm_vf, valid_to=norm_vt, origin=origin)
            virtual_member_props.append({
                "id": new_pid,
                "subject_entity_id": subj,
                "predicate": "member_of",
                "object_entity_id": obj,
                "literal_text": lit_text,
                "origin": origin,
                "rule_id": None,
                "provisional": False,
                "confidence": conf,
                "valid_from": norm_vf,
                "valid_to": norm_vt,
                "contradiction_group_id": None,
                "worldview": wv,
                "worldview_source": wv_src,
                "sources": sources,
                "has_evidence": bool(ev_rows),
                "in_db": False,
            })
            continue

        member_prop = dbm.upsert_proposition(
            conn,
            kb_id=int(kb_id),
            subject_entity_id=subj,
            predicate="member_of",
            object_entity_id=obj,
            literal_text=lit_text,
            origin=origin,
            rule_id=None,
            provisional=False,
            confidence=conf,
            valid_from=norm_vf,
            valid_to=norm_vt,
            recorded_at=rec_at,
            superseded_at=None,
            worldview=wv,
            worldview_source=wv_src,
            commit=False,
        )
        new_pid = str(member_prop["id"])
        if has_ev_table and ev_rows:
            if ev_has_wv and ev_has_wv_src:
                for er in ev_rows:
                    conn.execute(
                        """INSERT OR IGNORE INTO proposition_evidence
                        (proposition_id, kb_id, document_id, extraction_id, quote, span_start, span_end, recorded_at, worldview, worldview_source)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (new_pid, int(kb_id), er["document_id"], er["extraction_id"], er["quote"], er["span_start"], er["span_end"], er["recorded_at"], er["worldview"], er["worldview_source"]),
                    )
            elif ev_has_wv:
                for er in ev_rows:
                    conn.execute(
                        """INSERT OR IGNORE INTO proposition_evidence
                        (proposition_id, kb_id, document_id, extraction_id, quote, span_start, span_end, recorded_at, worldview)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (new_pid, int(kb_id), er["document_id"], er["extraction_id"], er["quote"], er["span_start"], er["span_end"], er["recorded_at"], er["worldview"]),
                    )
            else:
                for er in ev_rows:
                    conn.execute(
                        """INSERT OR IGNORE INTO proposition_evidence
                        (proposition_id, kb_id, document_id, extraction_id, quote, span_start, span_end, recorded_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                        (new_pid, int(kb_id), er["document_id"], er["extraction_id"], er["quote"], er["span_start"], er["span_end"], er["recorded_at"]),
                    )
            dbm.sync_proposition_worldview(conn, [new_pid])

        conn.execute(
            "UPDATE propositions SET superseded_at = COALESCE(superseded_at, ?), contradiction_group_id = NULL WHERE id = ? AND kb_id = ?",
            (now_ts, old_pid, int(kb_id)),
        )
        _upsert_migrated_member_of_relation(conn, kb_id=int(kb_id), subj=subj, obj=obj, sources=sources, conf=conf, valid_from=norm_vf, valid_to=norm_vt, origin=origin, recorded_at=rec_at, worldview=member_prop.get("worldview"))
        _sync_or_supersede_relation(conn, int(kb_id), subj, orig_pred, obj, now_ts)

    for r in bad_trans_rows:
        old_pid = str(r["id"])
        superseded_ids.add(old_pid)
        if not dry_run:
            conn.execute(
                "UPDATE propositions SET superseded_at = COALESCE(superseded_at, ?), contradiction_group_id = NULL WHERE id = ? AND kb_id = ?",
                (now_ts, old_pid, int(kb_id)),
            )
            _sync_or_supersede_relation(conn, int(kb_id), str(r["subject_entity_id"]), str(r["predicate"]), str(r["object_entity_id"]), now_ts)

    if not dry_run and commit:
        conn.commit()
    return len(migrated_rows), virtual_member_props, superseded_ids


def detect_and_tag_contradictions(conn: sqlite3.Connection, *, kb_id: int, extra_props: Sequence[dict[str, Any]] | None = None, exclude_prop_ids: set[str] | None = None, dry_run: bool = False, commit: bool = False) -> tuple[list[ContradictionRecord], int, int]:
    """Detect logical conflicts and aggregated schema mismatches in kb_id, persist Schema v96 contradiction tables, and keep propositions.contradiction_group_id populated for backward compatibility.

    Two propositions can contradict only when they have the same effective worldview (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 8, rule U9): a ``fictional`` statement does not contradict a ``real`` statement. In a shared knowledge base a proposition that is not judged has the knowledge type. In a personal knowledge base it is compared only with propositions that are not judged.
    """
    from ..collaboration import worldview as worldview_mod

    reg = get_tbox()
    kb_type = worldview_mod.kb_knowledge_type(conn, int(kb_id))
    props = _load_active_relation_propositions(conn, kb_id, extra_props=extra_props)
    if exclude_prop_ids:
        props = [p for p in props if p["id"] not in exclude_prop_ids]
    for p in props:
        p["_eff_wv"] = worldview_mod.effective_unit_worldview(kb_type, p.get("worldview"))
    ent_meta = _entity_node_map(conn, int(kb_id))
    ent_types = {eid: meta[1] for eid, meta in ent_meta.items()}

    records_by_id: dict[str, ContradictionRecord] = {}
    seen_reciprocal_pairs: set[frozenset[str]] = set()

    def _add_record(rec: ContradictionRecord) -> None:
        if rec.group_id not in records_by_id:
            records_by_id[rec.group_id] = rec

    by_triple: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    by_pair: dict[tuple[str, str], list[dict[str, Any]]] = {}
    by_subj_pred: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for p in props:
        rdef = reg.get_relation(p["predicate"])
        canon_pred = rdef.name if rdef is not None else p["predicate"]
        p["_canon_pred"] = canon_pred
        p["_rdef"] = rdef
        by_triple.setdefault((p["subject_entity_id"], canon_pred, p["object_entity_id"]), []).append(p)
        by_pair.setdefault((p["subject_entity_id"], p["object_entity_id"]), []).append(p)
        by_subj_pred.setdefault((p["subject_entity_id"], canon_pred), []).append(p)

    # Exclude RULE_TRANSITIVE_* shortcuts from cycle/reciprocal checks because any cycle using a derived shortcut already exists in the base edges.
    def _is_transitive_inferred(p: dict[str, Any]) -> bool:
        return p["origin"] == "rule_inferred" and str(p.get("rule_id") or "").startswith("RULE_TRANSITIVE_")

    # 1a. Asymmetric reciprocal conflict & self-loop on acyclic relation.
    for p in props:
        if _is_transitive_inferred(p):
            continue
        rdef = p["_rdef"]
        if rdef is None or not rdef.acyclic:
            continue
        subj, obj = p["subject_entity_id"], p["object_entity_id"]
        if subj == obj:
            pids = (p["id"],)
            gid = deterministic_contradiction_group_id(("self", *pids))
            s_name = ent_meta.get(subj, (subj, ""))[0]
            _add_record(
                ContradictionRecord(
                    group_id=gid,
                    category="conflict",
                    kind="acyclic_cycle",
                    severity="high",
                    title=f"{rdef.name} self-loop",
                    reason=f"Self-loop on acyclic relation {rdef.name}: {s_name} -> {s_name}",
                    resolution_hint=f"Remove this {rdef.name} self-loop relation.",
                    witness={"nodes": _witness_nodes_payload([subj, obj], ent_meta), "edges": list(pids), "pattern": None},
                    proposition_ids=pids,
                    members=((p["id"], "self_loop", 0),),
                )
            )
            continue
        if rdef.symmetric:
            continue
        rev_list = by_triple.get((obj, rdef.name, subj), ())
        for q in rev_list:
            if _is_transitive_inferred(q):
                continue
            if p["id"] < q["id"] and p["_eff_wv"] == q["_eff_wv"] and intervals_overlap(p["valid_from"], p["valid_to"], q["valid_from"], q["valid_to"]):
                pair_pids = tuple(sorted((p["id"], q["id"])))
                seen_reciprocal_pairs.add(frozenset(pair_pids))
                gid = deterministic_contradiction_group_id(pair_pids)
                s_name = ent_meta.get(subj, (subj, ""))[0]
                o_name = ent_meta.get(obj, (obj, ""))[0]
                _add_record(
                    ContradictionRecord(
                        group_id=gid,
                        category="conflict",
                        kind="asymmetric_reciprocal",
                        severity="high",
                        title=f"{rdef.name} reciprocal conflict",
                        reason=f"Asymmetric relation {rdef.name} is asserted in both directions between {s_name} and {o_name}.",
                        resolution_hint=f"Keep the correct direction of {rdef.name} or narrow temporal validity intervals so they do not overlap.",
                        witness={"nodes": _witness_nodes_payload([subj, obj, subj], ent_meta), "edges": [p["id"], q["id"]], "pattern": None},
                        proposition_ids=pair_pids,
                        members=((p["id"], "forward", 0), (q["id"], "reverse", 1)),
                    )
                )

    # 1b. Minimal witness cycles within acyclic_family(R) via Tarjan SCC + BFS shortest return path.
    seen_families: set[frozenset[str]] = set()
    for rdef in reg.relations.values():
        if not rdef.acyclic:
            continue
        family = reg.acyclic_family(rdef.name)
        if not family or family in seen_families:
            continue
        seen_families.add(family)
        fam_label = rdef.name if len(family) == 1 else ", ".join(sorted(family))
        fam_by_wv: dict[str | None, list[dict[str, Any]]] = {}
        for p in props:
            if _is_transitive_inferred(p):
                continue
            if p["_canon_pred"] in family and p["subject_entity_id"] != p["object_entity_id"]:
                fam_by_wv.setdefault(p["_eff_wv"], []).append(p)
        for fam_props in fam_by_wv.values():
            if len(fam_props) < 2:
                continue
            nodes = sorted({p["subject_entity_id"] for p in fam_props} | {p["object_entity_id"] for p in fam_props})
            adj: dict[str, list[str]] = {}
            edges_by_st: dict[tuple[str, str], list[dict[str, Any]]] = {}
            for p in fam_props:
                s, t = p["subject_entity_id"], p["object_entity_id"]
                edges_by_st.setdefault((s, t), []).append(p)
                if len(edges_by_st[(s, t)]) == 1:
                    adj.setdefault(s, []).append(t)
            for scc in tarjan_sccs(nodes, adj):
                if len(scc) < 2:
                    continue
                scc_set = set(scc)
                if len(scc) == 2:
                    u, v = scc[0], scc[1]
                    uv_props = edges_by_st.get((u, v), ())
                    vu_props = edges_by_st.get((v, u), ())
                    for p1 in uv_props:
                        for p2 in vu_props:
                            if not intervals_overlap(p1["valid_from"], p1["valid_to"], p2["valid_from"], p2["valid_to"]):
                                continue
                            pair_pids = tuple(sorted((p1["id"], p2["id"])))
                            if frozenset(pair_pids) in seen_reciprocal_pairs:
                                continue
                            gid = deterministic_contradiction_group_id(pair_pids)
                            u_name = ent_meta.get(u, (u, ""))[0]
                            v_name = ent_meta.get(v, (v, ""))[0]
                            _add_record(
                                ContradictionRecord(
                                    group_id=gid,
                                    category="conflict",
                                    kind="acyclic_cycle",
                                    severity="high",
                                    title=f"{fam_label} cycle (2 entities)",
                                    reason=f"Cycle in acyclic relation family [{fam_label}]: {u_name} -> {v_name} -> {u_name}.",
                                    resolution_hint="Remove or reverse one edge in the cycle, or narrow temporal validity intervals so they do not overlap.",
                                    witness={"nodes": _witness_nodes_payload([u, v, u], ent_meta), "edges": [p1["id"], p2["id"]], "pattern": None},
                                    proposition_ids=pair_pids,
                                    members=((p1["id"], "cycle_edge", 0), (p2["id"], "cycle_edge", 1)),
                                )
                            )
                else:
                    cycle_props = [p for p in fam_props if p["subject_entity_id"] in scc_set and p["object_entity_id"] in scc_set and not (p["valid_from"] is not None and p["valid_to"] is not None and p["valid_from"] == p["valid_to"])]
                    if len(cycle_props) < 2:
                        continue
                    endpoints = sorted({t for p in cycle_props for t in (p["valid_from"], p["valid_to"]) if t is not None})
                    slices: list[list[dict[str, Any]]] = []
                    if not endpoints:
                        slices.append(cycle_props)
                    else:
                        slices.append([p for p in cycle_props if p["valid_from"] is None])
                        for idx_t in range(len(endpoints) - 1):
                            t_start, t_end = endpoints[idx_t], endpoints[idx_t + 1]
                            slices.append([p for p in cycle_props if (p["valid_from"] is None or p["valid_from"] <= t_start) and (p["valid_to"] is None or t_end <= p["valid_to"])])
                        t_last = endpoints[-1]
                        slices.append([p for p in cycle_props if (p["valid_from"] is None or p["valid_from"] <= t_last) and p["valid_to"] is None])
                    scc_nodes = sorted(scc_set)
                    for active_slice in slices:
                        if len(active_slice) < 2:
                            continue
                        slice_adj: dict[str, list[str]] = {}
                        slice_pair_prop: dict[tuple[str, str], dict[str, Any]] = {}
                        for p in sorted(active_slice, key=lambda x: (x["subject_entity_id"], x["object_entity_id"], x["id"])):
                            pair = (p["subject_entity_id"], p["object_entity_id"])
                            if pair not in slice_pair_prop:
                                slice_pair_prop[pair] = p
                                slice_adj.setdefault(pair[0], []).append(pair[1])
                        for sub_scc in tarjan_sccs(scc_nodes, slice_adj):
                            if len(sub_scc) < 2:
                                continue
                            sub_set = set(sub_scc)
                            sub_edges_by_pair = {pair: prop["id"] for pair, prop in slice_pair_prop.items() if pair[0] in sub_set and pair[1] in sub_set}
                            witness_cycles = extract_minimal_witness_cycles(sub_edges_by_pair, max_cycle_edges=8, max_cycles=12)
                            for cycle_nodes, cycle_edge_ids in witness_cycles:
                                if len(cycle_edge_ids) == 2 and frozenset(cycle_edge_ids) in seen_reciprocal_pairs:
                                    continue
                                sorted_pids = tuple(sorted(set(cycle_edge_ids)))
                                gid = deterministic_contradiction_group_id(sorted_pids)
                                n_ents = len(cycle_nodes) - 1 if len(cycle_nodes) > 1 and cycle_nodes[0] == cycle_nodes[-1] else len(cycle_nodes)
                                path_label = " -> ".join(ent_meta.get(nid, (nid, ""))[0] for nid in cycle_nodes)
                                members = tuple((eid, "cycle_edge", step_idx) for step_idx, eid in enumerate(cycle_edge_ids))
                                _add_record(
                                    ContradictionRecord(
                                        group_id=gid,
                                        category="conflict",
                                        kind="acyclic_cycle",
                                        severity="high",
                                        title=f"{fam_label} cycle ({n_ents} entities)",
                                        reason=f"Minimal cycle in acyclic relation family [{fam_label}]: {path_label}",
                                        resolution_hint="Remove or reverse one edge in this cycle, or narrow temporal validity intervals so they do not overlap.",
                                        witness={"nodes": _witness_nodes_payload(cycle_nodes, ent_meta), "edges": list(cycle_edge_ids), "pattern": None},
                                        proposition_ids=sorted_pids,
                                        members=members,
                                    )
                                )

    # 2. Disjoint relation conflict on same ordered pair (u, v).
    for (u, v), plist in by_pair.items():
        if len(plist) < 2:
            continue
        for i in range(len(plist)):
            p1 = plist[i]
            r1 = p1["_rdef"]
            if r1 is None:
                continue
            for j in range(i + 1, len(plist)):
                p2 = plist[j]
                r2 = p2["_rdef"]
                if r2 is None or r1.name == r2.name:
                    continue
                if p1["_eff_wv"] == p2["_eff_wv"] and (r2.name in r1.disjoint_with or r1.name in r2.disjoint_with):
                    if intervals_overlap(p1["valid_from"], p1["valid_to"], p2["valid_from"], p2["valid_to"]):
                        pair_pids = tuple(sorted((p1["id"], p2["id"])))
                        gid = deterministic_contradiction_group_id(pair_pids)
                        u_name = ent_meta.get(u, (u, ""))[0]
                        v_name = ent_meta.get(v, (v, ""))[0]
                        _add_record(
                            ContradictionRecord(
                                group_id=gid,
                                category="conflict",
                                kind="disjoint_relation",
                                severity="high",
                                title=f"{r1.name} vs {r2.name} conflict",
                                reason=f"Disjoint relations {r1.name} and {r2.name} are both asserted from {u_name} to {v_name}.",
                                resolution_hint=f"Keep whichever relation ({r1.name} or {r2.name}) is accurate, or separate their temporal validity intervals.",
                                witness={"nodes": _witness_nodes_payload([u, v], ent_meta), "edges": [p1["id"], p2["id"]], "pattern": None},
                                proposition_ids=pair_pids,
                                members=((p1["id"], "disjoint_a", 0), (p2["id"], "disjoint_b", 1)),
                            )
                        )

    # 3. Disjoint class domain/range schema mismatch aggregated by (predicate, source_type, target_type, reason_code).
    schema_buckets: dict[tuple[str, str, str, str], list[str]] = {}
    for p in props:
        if p["provisional"]:
            continue
        rdef = p["_rdef"]
        if rdef is None:
            continue
        src_type = ent_types.get(p["subject_entity_id"])
        tgt_type = ent_types.get(p["object_entity_id"])
        if src_type and tgt_type:
            vr = validate_relation(rdef.name, src_type, tgt_type)
            if not vr.ok:
                reason_code = _domain_range_violation_code(vr.reason)
                schema_buckets.setdefault((rdef.name, src_type, tgt_type, reason_code), []).append(p["id"])

    for (pred, src_type, tgt_type, reason_code), pids_list in sorted(schema_buckets.items()):
        sorted_pids = tuple(sorted(dict.fromkeys(pids_list)))
        gid = deterministic_schema_mismatch_group_id(pred, src_type, tgt_type, reason_code, kb_id=int(kb_id))
        suggested_rel, hint = schema_mismatch_guidance(pred, src_type, tgt_type, reason_code)
        _add_record(
            ContradictionRecord(
                group_id=gid,
                category="schema_mismatch",
                kind="disjoint_domain_range",
                severity="warning",
                title=f"{pred} ({src_type} -> {tgt_type})",
                reason=f"{len(sorted_pids)} assertion(s) use {pred} with {src_type} -> {tgt_type}, which violates the TBox {reason_code.replace('_', ' ')}.",
                resolution_hint=hint,
                witness={
                    "nodes": [],
                    "edges": [],
                    "pattern": {
                        "predicate": pred,
                        "source_type": src_type,
                        "target_type": tgt_type,
                        "reason_code": reason_code,
                        "suggested_relation": suggested_rel,
                    },
                },
                proposition_ids=sorted_pids,
                members=tuple((pid, "mismatch", idx) for idx, pid in enumerate(sorted_pids)),
            )
        )

    # 4. Exclusive temporal overlap conflict.
    for (subj, canon_pred), plist in by_subj_pred.items():
        if len(plist) < 2:
            continue
        rdef = reg.get_relation(canon_pred)
        if rdef is None or not rdef.exclusive_temporal:
            continue
        for i in range(len(plist)):
            p1 = plist[i]
            for j in range(i + 1, len(plist)):
                p2 = plist[j]
                if p1["object_entity_id"] != p2["object_entity_id"] and p1["_eff_wv"] == p2["_eff_wv"] and intervals_overlap(p1["valid_from"], p1["valid_to"], p2["valid_from"], p2["valid_to"]):
                    pair_pids = tuple(sorted((p1["id"], p2["id"])))
                    gid = deterministic_contradiction_group_id(pair_pids)
                    s_name = ent_meta.get(subj, (subj, ""))[0]
                    o1_name = ent_meta.get(p1["object_entity_id"], (p1["object_entity_id"], ""))[0]
                    o2_name = ent_meta.get(p2["object_entity_id"], (p2["object_entity_id"], ""))[0]
                    _add_record(
                        ContradictionRecord(
                            group_id=gid,
                            category="conflict",
                            kind="exclusive_temporal",
                            severity="high",
                            title=f"{canon_pred} temporal overlap",
                            reason=f"Overlapping validity intervals for exclusive relation {canon_pred} on {s_name} ({o1_name} vs {o2_name}).",
                            resolution_hint="Narrow the valid_from / valid_to intervals so they do not overlap, or supersede the outdated assertion.",
                            witness={"nodes": _witness_nodes_payload([subj, p1["object_entity_id"], p2["object_entity_id"]], ent_meta), "edges": [p1["id"], p2["id"]], "pattern": None},
                            proposition_ids=pair_pids,
                            members=((p1["id"], "overlap_a", 0), (p2["id"], "overlap_b", 1)),
                        )
                    )

    records = sorted(records_by_id.values(), key=lambda rec: (0 if rec.category == "conflict" else 1, rec.group_id))

    # Primary backward-compatible propositions.contradiction_group_id prefers conflict over schema_mismatch.
    new_group_by_id: dict[str, str] = {}
    for rec in records:
        for pid in rec.proposition_ids:
            if pid not in new_group_by_id:
                new_group_by_id[pid] = rec.group_id

    db_existing_group = {p["id"]: p["contradiction_group_id"] for p in props if p.get("in_db")}
    stale_ids = sorted(pid for pid, cg in db_existing_group.items() if cg is not None and pid not in new_group_by_id)
    conflicts_cleared = len(stale_ids)
    propositions_tagged = len(new_group_by_id)

    if not dry_run and _table_exists(conn, "propositions"):
        if stale_ids:
            dbm.set_proposition_contradiction_group(conn, stale_ids, None, kb_id=int(kb_id), commit=False)
        updates_by_gid: dict[str, list[str]] = {}
        for pid, gid in new_group_by_id.items():
            if pid in db_existing_group and db_existing_group[pid] != gid:
                updates_by_gid.setdefault(gid, []).append(pid)
        for gid, pids in updates_by_gid.items():
            dbm.set_proposition_contradiction_group(conn, pids, gid, kb_id=int(kb_id), commit=False)
        dbm.replace_kb_contradiction_groups(
            conn,
            kb_id=int(kb_id),
            groups=[
                {
                    "group_id": rec.group_id,
                    "category": rec.category,
                    "kind": rec.kind,
                    "severity": rec.severity,
                    "title": rec.title,
                    "reason": rec.reason,
                    "witness": rec.witness,
                    "resolution_hint": rec.resolution_hint,
                    "proposition_ids": rec.proposition_ids,
                    "proposition_count": len(rec.proposition_ids),
                    "members": rec.members,
                }
                for rec in records
            ],
            commit=False,
        )
        if commit:
            conn.commit()

    return records, propositions_tagged, conflicts_cleared


_LEGACY_TO_V2_TARGET_CLASSES: dict[str, frozenset[str]] = {
    "Tool": frozenset({"CreativeWork", "PhysicalObject"}),
    "Concept": frozenset({"CreativeWork", "PhysicalObject", "Place"}),
}


def _repoint_unique_entity_ref(conn: sqlite3.Connection, table: str, id_col: str, ref_col: str, where_sql: str, where_params: tuple[Any, ...], target_id: str, now_ts: float) -> None:
    rows = conn.execute(f"SELECT {id_col} FROM {table} WHERE {where_sql}", where_params).fetchall()
    for row in rows:
        cur = conn.execute(f"UPDATE OR IGNORE {table} SET {ref_col} = ?, updated_at = ? WHERE {id_col} = ?", (target_id, now_ts, row[0]))
        if cur.rowcount == 0:
            conn.execute(f"DELETE FROM {table} WHERE {id_col} = ?", (row[0],))


def _merge_entity_into_target(conn: sqlite3.Connection, *, kb_id: int, legacy_id: str, target_id: str, kb_type: Literal["real", "fictional"] | None, excluded_by_ent: Mapping[str, set[str]], now_ts: float) -> None:
    from ..collaboration import worldview as worldview_mod
    from ..extract.resolver import _sanitize_entity_props
    from . import permalinks

    legacy_ent = dbm.get_entity(conn, legacy_id, kb_id=int(kb_id))
    target_ent = dbm.get_entity(conn, target_id, kb_id=int(kb_id))
    if legacy_ent is None or target_ent is None:
        return

    merged_wv = worldview_mod.merged_entity_worldview(legacy_ent.worldview, target_ent.worldview)
    target_ent.worldview = merged_wv
    eff_wv = worldview_mod.effective_unit_worldview(kb_type, merged_wv)

    merged_props, _ = _sanitize_entity_props(target_ent.props, legacy_ent.props, worldview=eff_wv)
    target_ent.props = merged_props

    target_excl = excluded_by_ent.get(target_ent.id, set())
    existing_alias_norms = {normalize_name(target_ent.name), *(normalize_name(a) for a in target_ent.aliases)}
    alias_candidates: list[str] = []
    if normalize_name(legacy_ent.name) != normalize_name(target_ent.name):
        alias_candidates.append(legacy_ent.name)
    alias_candidates.extend(legacy_ent.aliases)
    for cand_alias in alias_candidates:
        if not cand_alias:
            continue
        a_norm = normalize_name(cand_alias)
        if not a_norm or a_norm in existing_alias_norms:
            continue
        if any(v in target_excl for v in norm_lookup_variants(cand_alias)):
            continue
        target_ent.aliases.append(cand_alias)
        existing_alias_norms.add(a_norm)

    for obs in legacy_ent.observations:
        if obs and obs not in target_ent.observations:
            target_ent.observations.append(obs)
    for src in legacy_ent.sources:
        if src and src not in target_ent.sources:
            target_ent.sources.append(src)

    dbm.upsert_entity(conn, target_ent, kb_id=int(kb_id), commit=False)

    affected_triples: list[tuple[str, str, str]] = []
    if _table_exists(conn, "propositions"):
        ev_exists = _table_exists(conn, "proposition_evidence")
        ev_cols = _column_names(conn, "proposition_evidence") if ev_exists else set()
        ev_copy_cols = [c for c in ("kb_id", "document_id", "extraction_id", "quote", "span_start", "span_end", "recorded_at", "worldview", "worldview_source") if c in ev_cols]
        ev_cols_sql = ", ".join(ev_copy_cols)
        has_cgm = _table_exists(conn, "contradiction_group_members")

        prop_rows = conn.execute(
            "SELECT id, subject_entity_id, predicate, object_entity_id, literal_text, valid_from, valid_to, origin FROM propositions WHERE kb_id = ? AND (subject_entity_id = ? OR object_entity_id = ?)",
            (int(kb_id), legacy_ent.id, legacy_ent.id),
        ).fetchall()
        for pr in prop_rows:
            pid = str(pr["id"])
            new_subj = target_ent.id if str(pr["subject_entity_id"]) == legacy_ent.id else str(pr["subject_entity_id"])
            raw_obj = pr["object_entity_id"]
            new_obj = (target_ent.id if str(raw_obj) == legacy_ent.id else str(raw_obj)) if raw_obj is not None else None
            if new_obj is not None and new_subj == new_obj:
                if has_cgm:
                    conn.execute("DELETE FROM contradiction_group_members WHERE kb_id = ? AND proposition_id = ?", (int(kb_id), pid))
                conn.execute("DELETE FROM propositions WHERE id = ? AND kb_id = ?", (pid, int(kb_id)))
                continue
            existing_prop = conn.execute(
                """SELECT id FROM propositions
                WHERE kb_id = ?
                  AND subject_entity_id = ?
                  AND predicate = ?
                  AND COALESCE(object_entity_id, '') = COALESCE(?, '')
                  AND COALESCE(literal_text, '') = COALESCE(?, '')
                  AND COALESCE(valid_from, '') = COALESCE(?, '')
                  AND COALESCE(valid_to, '') = COALESCE(?, '')
                  AND origin = ?
                  AND id != ?
                LIMIT 1""",
                (int(kb_id), new_subj, str(pr["predicate"]), new_obj, pr["literal_text"], pr["valid_from"], pr["valid_to"], str(pr["origin"]), pid),
            ).fetchone()
            if existing_prop is not None:
                existing_pid = str(existing_prop[0])
                if ev_exists and ev_copy_cols:
                    conn.execute(
                        f"INSERT OR IGNORE INTO proposition_evidence (proposition_id, {ev_cols_sql}) SELECT ?, {ev_cols_sql} FROM proposition_evidence WHERE proposition_id = ?",
                        (existing_pid, pid),
                    )
                if has_cgm:
                    conn.execute("DELETE FROM contradiction_group_members WHERE kb_id = ? AND proposition_id = ?", (int(kb_id), pid))
                conn.execute("DELETE FROM propositions WHERE id = ? AND kb_id = ?", (pid, int(kb_id)))
                dbm.sync_proposition_worldview(conn, [existing_pid], commit=False)
            else:
                conn.execute(
                    "UPDATE propositions SET subject_entity_id = ?, object_entity_id = ? WHERE id = ? AND kb_id = ?",
                    (new_subj, new_obj, pid, int(kb_id)),
                )
            if new_obj is not None:
                affected_triples.append((new_subj, str(pr["predicate"]), new_obj))

    if _table_exists(conn, "relations"):
        rel_rows = conn.execute(
            "SELECT id, type, source_id, target_id, sources, confidence, provisional FROM relations WHERE kb_id = ? AND (source_id = ? OR target_id = ?)",
            (int(kb_id), legacy_ent.id, legacy_ent.id),
        ).fetchall()
        for rr in rel_rows:
            rid = str(rr["id"])
            rel_type = str(rr["type"])
            new_src = target_ent.id if str(rr["source_id"]) == legacy_ent.id else str(rr["source_id"])
            new_tgt = target_ent.id if str(rr["target_id"]) == legacy_ent.id else str(rr["target_id"])
            if new_src == new_tgt:
                conn.execute("DELETE FROM relations WHERE id = ? AND kb_id = ?", (rid, int(kb_id)))
                continue
            existing_rel = conn.execute(
                "SELECT id, sources, confidence, provisional FROM relations WHERE kb_id = ? AND type = ? AND source_id = ? AND target_id = ? AND id != ? LIMIT 1",
                (int(kb_id), rel_type, new_src, new_tgt, rid),
            ).fetchone()
            if existing_rel is not None:
                merged_srcs = list(dict.fromkeys([*safe_sources_list(existing_rel["sources"]), *safe_sources_list(rr["sources"])]))
                merged_conf = max(float(existing_rel["confidence"] or 0.0), float(rr["confidence"] or 0.0))
                merged_prov = min(int(existing_rel["provisional"] or 0), int(rr["provisional"] or 0))
                conn.execute(
                    "UPDATE relations SET sources = ?, confidence = ?, provisional = ? WHERE id = ? AND kb_id = ?",
                    (json.dumps(merged_srcs, ensure_ascii=False), merged_conf, merged_prov, str(existing_rel["id"]), int(kb_id)),
                )
                conn.execute("DELETE FROM relations WHERE id = ? AND kb_id = ?", (rid, int(kb_id)))
            else:
                conn.execute(
                    "UPDATE relations SET source_id = ?, target_id = ? WHERE id = ? AND kb_id = ?",
                    (new_src, new_tgt, rid, int(kb_id)),
                )
            affected_triples.append((new_src, rel_type, new_tgt))

    for subj, rel_type, obj in dict.fromkeys(affected_triples):
        dbm._sync_relation_from_active_propositions(conn, int(kb_id), subj, rel_type, obj)

    if _table_exists(conn, "cross_layer_bridges"):
        _repoint_unique_entity_ref(conn, "cross_layer_bridges", "id", "source_entity_id", "source_kb_id = ? AND source_entity_id = ?", (int(kb_id), legacy_ent.id), target_ent.id, now_ts)
        _repoint_unique_entity_ref(conn, "cross_layer_bridges", "id", "resolved_target_entity_id", "resolved_target_kb_id = ? AND resolved_target_entity_id = ?", (int(kb_id), legacy_ent.id), target_ent.id, now_ts)

    if _table_exists(conn, "cross_layer_bridge_suggestions"):
        _repoint_unique_entity_ref(conn, "cross_layer_bridge_suggestions", "id", "source_entity_id", "source_kb_id = ? AND source_entity_id = ?", (int(kb_id), legacy_ent.id), target_ent.id, now_ts)
        _repoint_unique_entity_ref(conn, "cross_layer_bridge_suggestions", "id", "target_entity_id", "target_kb_id = ? AND target_entity_id = ?", (int(kb_id), legacy_ent.id), target_ent.id, now_ts)

    if _table_exists(conn, "permalinks"):
        legacy_perm = conn.execute("SELECT token FROM permalinks WHERE kind = 'entity' AND target = ? AND alias_of IS NULL LIMIT 1", (legacy_ent.id,)).fetchone()
        if legacy_perm is not None:
            target_token = permalinks.ensure_entity(conn, target_ent.id)
            if target_token is not None and target_token != str(legacy_perm[0]):
                conn.execute("UPDATE permalinks SET alias_of = ?, gone_at = NULL WHERE token = ?", (target_token, str(legacy_perm[0])))

    if _table_exists(conn, "alias_correction_cases"):
        case_rows = conn.execute(
            "SELECT id, other_ids FROM alias_correction_cases WHERE kb_id = ? AND entity_id = ? AND case_class = 'name_collision' AND (status IN ('open', 'asked', 'proposed') OR substr(status, 1, 13) = 'engine_error:')",
            (int(kb_id), target_ent.id),
        ).fetchall()
        for cr in case_rows:
            try:
                others = json.loads(cr["other_ids"] or "[]")
            except (TypeError, ValueError):
                others = []
            if isinstance(others, list) and others == [legacy_ent.id]:
                conn.execute("UPDATE alias_correction_cases SET status = 'stale', updated_at = ? WHERE id = ?", (now_ts, int(cr["id"])))

    if _table_exists(conn, "embeddings"):
        conn.execute("DELETE FROM embeddings WHERE owner_id = ? AND kb_id = ?", (legacy_ent.id, int(kb_id)))
    if _table_exists(conn, "vectors"):
        conn.execute("DELETE FROM vectors WHERE owner_id = ? AND kb_id = ?", (legacy_ent.id, int(kb_id)))
    if _table_exists(conn, "entities_fts"):
        conn.execute("DELETE FROM entities_fts WHERE entity_id = ?", (legacy_ent.id,))
    conn.execute("DELETE FROM entities WHERE id = ? AND kb_id = ?", (legacy_ent.id, int(kb_id)))


def migrate_legacy_duplicate_entities(conn: sqlite3.Connection, *, kb_id: int, dry_run: bool = True) -> tuple[int, list[dict[str, Any]]]:
    """Consolidate duplicate Tool/Concept entities into matching tbox-v2 CreativeWork/PhysicalObject/Place entities."""
    if not _table_exists(conn, "entities"):
        return 0, []

    from ..collaboration import worldview as worldview_mod
    from ..extract.resolver import _entity_relations_valid_for_type, passes_hard_invariants

    reg = get_tbox()
    entities = sorted(dbm.all_entities(conn, kb_id=int(kb_id)), key=lambda e: e.id)
    if len(entities) < 2:
        return 0, []

    excluded_by_ent: dict[str, set[str]] = {}
    excluded_canon_by_ent: dict[str, set[str]] = {}
    if _table_exists(conn, "alias_exclusions"):
        for row in conn.execute("SELECT entity_id, norm_alias FROM alias_exclusions WHERE kb_id = ?", (int(kb_id),)).fetchall():
            eid = str(row[0])
            norm_alias = str(row[1])
            excluded_by_ent.setdefault(eid, set()).add(norm_alias)
            canon_alias = canonical_punct_norm(norm_alias)
            if canon_alias:
                excluded_canon_by_ent.setdefault(eid, set()).add(canon_alias)

    surface_keys: dict[str, set[str]] = {}
    for ent in entities:
        keys: set[str] = set()
        for raw_surface in (ent.name, *ent.aliases):
            k = canonical_punct_norm(raw_surface)
            if k:
                keys.add(k)
        surface_keys[ent.id] = keys

    target_by_class_and_key: dict[tuple[str, str], list[Any]] = {}
    for ent in entities:
        canon_cls = reg.canonical_class_name(ent.type)
        if canon_cls not in {"CreativeWork", "PhysicalObject", "Place"}:
            continue
        ent_excl_canon = excluded_canon_by_ent.get(ent.id, set())
        for k in surface_keys[ent.id]:
            if k in ent_excl_canon:
                continue
            target_by_class_and_key.setdefault((canon_cls, k), []).append(ent)

    planned: list[dict[str, Any]] = []
    pairs: list[tuple[str, str]] = []
    for legacy_ent in entities:
        legacy_cls = reg.canonical_class_name(legacy_ent.type)
        allowed_targets = _LEGACY_TO_V2_TARGET_CLASSES.get(legacy_cls or "")
        if not allowed_targets:
            continue
        leg_excl_canon = excluded_canon_by_ent.get(legacy_ent.id, set())
        matched_keys_by_target: dict[str, set[str]] = {}
        target_lookup: dict[str, Any] = {}
        ambiguous = False
        for k in sorted(surface_keys[legacy_ent.id]):
            if k in leg_excl_canon:
                continue
            key_candidates: dict[str, Any] = {}
            for target_cls in allowed_targets:
                for cand in target_by_class_and_key.get((target_cls, k), ()):
                    if cand.id == legacy_ent.id:
                        continue
                    key_candidates[cand.id] = cand
            if len(key_candidates) > 1:
                ambiguous = True
                break
            for tid, cand in key_candidates.items():
                matched_keys_by_target.setdefault(tid, set()).add(k)
                target_lookup[tid] = cand
        if ambiguous or len(matched_keys_by_target) != 1:
            continue
        target_id = next(iter(matched_keys_by_target))
        target_ent = target_lookup[target_id]
        try:
            worldview_mod.merged_entity_worldview(legacy_ent.worldview, target_ent.worldview)
        except ValueError:
            continue
        if not (
            passes_hard_invariants(target_ent.name, target_ent.type, legacy_ent.name, legacy_ent.type, cand_aliases=legacy_ent.aliases)
            or passes_hard_invariants(legacy_ent.name, legacy_ent.type, target_ent.name, target_ent.type, cand_aliases=target_ent.aliases)
        ):
            continue
        if not _entity_relations_valid_for_type(conn, int(kb_id), legacy_ent.id, target_ent.type):
            continue
        pairs.append((legacy_ent.id, target_ent.id))
        planned.append({
            "legacy_id": legacy_ent.id,
            "target_id": target_ent.id,
            "legacy_name": legacy_ent.name,
            "target_name": target_ent.name,
            "legacy_type": legacy_ent.type,
            "target_type": target_ent.type,
            "matched_keys": sorted(matched_keys_by_target[target_id]),
        })

    if dry_run or not pairs:
        return len(planned), planned

    kb_type = worldview_mod.kb_knowledge_type(conn, int(kb_id))
    now_ts = time.time()
    for legacy_id, target_id in pairs:
        _merge_entity_into_target(conn, kb_id=int(kb_id), legacy_id=legacy_id, target_id=target_id, kb_type=kb_type, excluded_by_ent=excluded_by_ent, now_ts=now_ts)
    return len(planned), planned


def _reconcile_kb_impl(conn: sqlite3.Connection, *, kb_id: int, kb_number: str | None, kb_label: str, dry_run: bool, max_hops: int, migrate_legacy: bool = False) -> KBReconcileReport:
    reg = get_tbox()
    report = KBReconcileReport(kb_id=int(kb_id), kb_number=kb_number, kb_label=kb_label, dry_run=bool(dry_run), max_hops=int(max_hops))
    now_ts = time.time()

    if migrate_legacy:
        entities_merged, _ = migrate_legacy_duplicate_entities(conn, kb_id=int(kb_id), dry_run=dry_run)
        report.entities_merged = entities_merged

    # Step 0: Backfill unmirrored active relations in kb_id into propositions (+ proposition_evidence).
    virtual_props: list[dict[str, Any]] = []
    if _table_exists(conn, "relations") and _table_exists(conn, "propositions"):
        rel_cols = _column_names(conn, "relations")
        sup_filter = " AND r.superseded_at IS NULL" if "superseded_at" in rel_cols else ""
        origin_sel = "r.origin" if "origin" in rel_cols else "'asserted' AS origin"
        rule_sel = "r.rule_id" if "rule_id" in rel_cols else "NULL AS rule_id"
        vf_sel = "r.valid_from" if "valid_from" in rel_cols else "NULL AS valid_from"
        vt_sel = "r.valid_to" if "valid_to" in rel_cols else "NULL AS valid_to"
        rec_sel = "r.recorded_at" if "recorded_at" in rel_cols else "r.created_at AS recorded_at"
        wv_sel = "r.worldview" if "worldview" in rel_cols else "NULL AS worldview"

        active_rels = conn.execute(
            f"""
            SELECT r.id, r.type, r.source_id, r.target_id, r.confidence, r.props, r.sources, r.provisional, r.created_at,
                   {origin_sel}, {rule_sel}, {vf_sel}, {vt_sel}, {rec_sel}, {wv_sel}
            FROM relations r
            JOIN entities s ON s.id = r.source_id AND s.kb_id = r.kb_id
            JOIN entities t ON t.id = r.target_id AND t.kb_id = r.kb_id
            WHERE r.kb_id = ?{sup_filter}
            ORDER BY r.created_at ASC, r.id ASC
            """,
            (int(kb_id),),
        ).fetchall()

        existing_triples = {
            (str(r[0]), str(r[1]), str(r[2]))
            for r in conn.execute("SELECT subject_entity_id, predicate, object_entity_id FROM propositions WHERE kb_id = ? AND superseded_at IS NULL AND object_entity_id IS NOT NULL", (int(kb_id),)).fetchall()
        }

        for r in active_rels:
            subj = str(r["source_id"])
            pred = str(r["type"])
            obj = str(r["target_id"])
            canon_pred = reg.canonical_relation_name(pred) or pred
            if (subj, pred, obj) in existing_triples or (subj, canon_pred, obj) in existing_triples:
                continue
            props_dict = safe_props_dict(r["props"])
            raw_fact = props_dict.get("fact")
            lit_text = raw_fact.strip() if isinstance(raw_fact, str) and raw_fact.strip() else None
            norm_vf, norm_vt = _effective_bounds(r["valid_from"], r["valid_to"], props_dict)
            origin = str(r["origin"] or "asserted")
            if origin not in dbm.PROPOSITION_ORIGINS:
                origin = "asserted"
            rule_id = str(r["rule_id"]) if r["rule_id"] is not None else None
            conf = max(0.0, min(1.0, float(r["confidence"] if r["confidence"] is not None else 1.0)))
            prov = bool(r["provisional"])
            rec_at = float(r["recorded_at"] or r["created_at"] or now_ts)
            sources = safe_sources_list(r["sources"])
            # An inferred proposition has its worldview from the inference rule, thus the value of the relation row goes with it. A proposition of another origin has the summary of its evidence rows, and the evidence rows of this backfill are not judged.
            backfill_wv = r["worldview"] if origin == "rule_inferred" and r["worldview"] in ("real", "fictional") else None

            if not dry_run:
                rel_updates: list[str] = []
                rel_upd_params: list[Any] = []
                if "valid_from" in rel_cols and r["valid_from"] is None and norm_vf is not None:
                    rel_updates.append("valid_from = ?")
                    rel_upd_params.append(norm_vf)
                if "valid_to" in rel_cols and r["valid_to"] is None and norm_vt is not None:
                    rel_updates.append("valid_to = ?")
                    rel_upd_params.append(norm_vt)
                if "recorded_at" in rel_cols and r["recorded_at"] is None:
                    rel_updates.append("recorded_at = ?")
                    rel_upd_params.append(rec_at)
                if rel_updates:
                    rel_upd_params.append(r["id"])
                    conn.execute(f"UPDATE relations SET {', '.join(rel_updates)} WHERE id = ?", tuple(rel_upd_params))
                prop = dbm.upsert_proposition(conn, kb_id=int(kb_id), subject_entity_id=subj, predicate=pred, object_entity_id=obj, literal_text=lit_text, origin=origin, rule_id=rule_id, provisional=prov, confidence=conf, valid_from=norm_vf, valid_to=norm_vt, recorded_at=rec_at, worldview=backfill_wv, commit=False)
                for doc_id in sources:
                    dbm.add_proposition_evidence(conn, proposition_id=str(prop["id"]), kb_id=int(kb_id), document_id=doc_id, recorded_at=rec_at, commit=False)
            else:
                prop_id = dbm.deterministic_proposition_id(kb_id=int(kb_id), subject_entity_id=subj, predicate=pred, object_entity_id=obj, literal_text=lit_text, valid_from=norm_vf, valid_to=norm_vt, origin=origin)
                virtual_props.append({"id": prop_id, "subject_entity_id": subj, "predicate": pred, "object_entity_id": obj, "literal_text": lit_text, "origin": origin, "rule_id": rule_id, "provisional": prov, "confidence": conf, "valid_from": norm_vf, "valid_to": norm_vt, "contradiction_group_id": None, "worldview": backfill_wv, "sources": sources, "in_db": False})
            existing_triples.add((subj, pred, obj))
            report.backfilled_propositions += 1

    if _table_exists(conn, "entities") and _table_exists(conn, "propositions"):
        ent_rows = conn.execute(
            """
            SELECT e.id, e.observations, e.provisional, e.created_at, e.updated_at
            FROM entities e
            WHERE e.kb_id = ?
              AND e.observations IS NOT NULL AND e.observations != '' AND e.observations != '[]'
            ORDER BY e.created_at ASC, e.id ASC
            """,
            (int(kb_id),),
        ).fetchall()
        existing_obs_ids = {
            str(r[0])
            for r in conn.execute("SELECT id FROM propositions WHERE kb_id = ? AND predicate = 'observation'", (int(kb_id),)).fetchall()
        }
        existing_active_obs = {
            (str(r[0]), str(r[1]))
            for r in conn.execute("SELECT subject_entity_id, literal_text FROM propositions WHERE kb_id = ? AND predicate = 'observation' AND literal_text IS NOT NULL AND superseded_at IS NULL", (int(kb_id),)).fetchall()
        }
        for ent_row in ent_rows:
            obs_list: list[Any] = []
            try:
                parsed_obs = json.loads(ent_row["observations"] or "[]")
                if isinstance(parsed_obs, list):
                    obs_list = parsed_obs
            except (TypeError, ValueError):
                obs_list = []
            rec_at = float(ent_row["created_at"]) if ent_row["created_at"] is not None else (float(ent_row["updated_at"]) if ent_row["updated_at"] is not None else now_ts)
            eid = str(ent_row["id"])
            prov = bool(ent_row["provisional"])
            for obs in obs_list:
                if not isinstance(obs, str):
                    continue
                obs_text = obs.strip()
                if not obs_text:
                    continue
                if (eid, obs_text) in existing_active_obs:
                    continue
                prop_id = dbm.deterministic_proposition_id(kb_id=int(kb_id), subject_entity_id=eid, predicate="observation", object_entity_id=None, literal_text=obs_text, valid_from=None, valid_to=None, origin="asserted")
                if prop_id in existing_obs_ids:
                    continue
                if not dry_run:
                    cur = conn.execute(
                        """
                        INSERT INTO propositions
                        (id, kb_id, subject_entity_id, predicate, object_entity_id, literal_text, origin, rule_id, provisional, confidence, valid_from, valid_to, recorded_at, superseded_at, contradiction_group_id)
                        VALUES (?, ?, ?, 'observation', NULL, ?, 'asserted', NULL, ?, 1.0, NULL, NULL, ?, NULL, NULL)
                        ON CONFLICT DO NOTHING
                        """,
                        (prop_id, int(kb_id), eid, obs_text, int(prov), rec_at),
                    )
                    if cur.rowcount == 0:
                        existing_obs_ids.add(prop_id)
                        continue
                existing_obs_ids.add(prop_id)
                existing_active_obs.add((eid, obs_text))
                report.backfilled_propositions += 1

    # Step 0b: Optional deterministic migration of legacy part_of (Person -> Org) propositions to member_of.
    superseded_ids: set[str] = set()
    if migrate_legacy:
        migrated_count, virtual_migrated, migrated_superseded = migrate_legacy_relations(conn, kb_id=int(kb_id), dry_run=dry_run, commit=False)
        report.legacy_migrated = migrated_count
        if dry_run:
            superseded_ids.update(migrated_superseded)
            virtual_props.extend(virtual_migrated)

    # Load active relation propositions (+ virtual backfills in dry_run) and relation sources.
    rel_sources_map = _edge_sources_map(conn, kb_id)
    active_props = _load_active_relation_propositions(conn, kb_id, extra_props=virtual_props if dry_run else None)
    if dry_run and superseded_ids:
        active_props = [p for p in active_props if p["id"] not in superseded_ids]
        virtual_props = [p for p in virtual_props if p["id"] not in superseded_ids]
    for p in active_props:
        if not p["sources"] and not p.get("has_evidence"):
            p["sources"] = list(rel_sources_map.get((p["subject_entity_id"], p["predicate"], p["object_entity_id"]), ()))

    ent_types: dict[str, str] = {}
    if _table_exists(conn, "entities"):
        ent_types = {str(r[0]): str(r[1]) for r in conn.execute("SELECT id, type FROM entities WHERE kb_id = ?", (int(kb_id),)).fetchall()}

    # Step 1: RULE_SYMMETRY completion over active asserted/cross_linked edges.
    # A symmetric proposition takes the worldview of the propositions that it mirrors (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 8). The mirrored propositions can get a judgement after the symmetric proposition was made, thus each run gives the current value to each symmetric proposition that is there.
    for p in active_props:
        if p["origin"] != "rule_inferred" or p.get("rule_id") != "RULE_SYMMETRY":
            continue
        if p.get("worldview_source") == "human_curated":
            continue
        sym_rdef = reg.get_relation(p["predicate"])
        if sym_rdef is None:
            continue
        mirror_pred = sym_rdef.inverse_of or sym_rdef.name
        mirror_wv = _symmetry_mirror_worldview(active_props, subject_id=p["object_entity_id"], predicates={mirror_pred}, object_id=p["subject_entity_id"])
        if p.get("worldview") != mirror_wv:
            p["worldview"] = mirror_wv
            if not dry_run and p.get("in_db"):
                _set_symmetry_worldview(conn, kb_id=int(kb_id), subject_id=p["subject_entity_id"], predicate=p["predicate"], object_id=p["object_entity_id"], worldview=mirror_wv)

    sym_candidates: list[dict[str, Any]] = []
    for p in active_props:
        if p["origin"] not in ("asserted", "cross_linked"):
            continue
        if p["subject_entity_id"] == p["object_entity_id"]:
            continue
        rdef = reg.get_relation(p["predicate"])
        if rdef is None or not (rdef.symmetric and rdef.materialize_symmetry):
            continue
        rev_type = rdef.inverse_of or rdef.name
        if not p["provisional"]:
            src_type = ent_types.get(p["subject_entity_id"])
            tgt_type = ent_types.get(p["object_entity_id"])
            if src_type and tgt_type and not reg.validate_relation(rev_type, tgt_type, src_type).ok:
                continue
        srcs = p["sources"] if (p["sources"] or p.get("has_evidence")) else rel_sources_map.get((p["subject_entity_id"], p["predicate"], p["object_entity_id"]), [])
        rel_sources = rel_sources_map.get((p["object_entity_id"], rev_type, p["subject_entity_id"]))
        if is_symmetry_satisfied_in_rows(active_props, target_id=p["object_entity_id"], rev_type=rev_type, source_id=p["subject_entity_id"], norm_vf=p["valid_from"], norm_vt=p["valid_to"], conf=p["confidence"], req_sources=srcs, rel_sources=rel_sources):
            continue
        sym_candidates.append({"source_id": p["object_entity_id"], "target_id": p["subject_entity_id"], "predicate": rev_type, "confidence": p["confidence"], "provisional": p["provisional"], "valid_from": p["valid_from"], "valid_to": p["valid_to"], "sources": list(srcs), "worldview": _symmetry_mirror_worldview(active_props, subject_id=p["subject_entity_id"], predicates={p["predicate"], rdef.name}, object_id=p["object_entity_id"])})

    for cand in sym_candidates:
        rev_sources = rel_sources_map.get((cand["source_id"], cand["predicate"], cand["target_id"]))
        if is_symmetry_satisfied_in_rows(active_props, target_id=cand["source_id"], rev_type=cand["predicate"], source_id=cand["target_id"], norm_vf=cand["valid_from"], norm_vt=cand["valid_to"], conf=cand["confidence"], req_sources=cand["sources"], rel_sources=rev_sources):
            continue
        if not dry_run:
            changed = materialize_symmetry_for_edge(conn, kb_id=int(kb_id), source_id=cand["target_id"], target_id=cand["source_id"], rel_type=cand["predicate"], confidence=cand["confidence"], provisional=cand["provisional"], valid_from=cand["valid_from"], valid_to=cand["valid_to"], sources=cand["sources"], commit=False)
            if not changed:
                continue
        sym_pid = dbm.deterministic_proposition_id(kb_id=int(kb_id), subject_entity_id=cand["source_id"], predicate=cand["predicate"], object_entity_id=cand["target_id"], literal_text=None, valid_from=cand["valid_from"], valid_to=cand["valid_to"], origin="rule_inferred")
        sym_prop = {"id": sym_pid, "subject_entity_id": cand["source_id"], "predicate": cand["predicate"], "object_entity_id": cand["target_id"], "literal_text": None, "origin": "rule_inferred", "rule_id": "RULE_SYMMETRY", "provisional": cand["provisional"], "confidence": cand["confidence"], "valid_from": cand["valid_from"], "valid_to": cand["valid_to"], "contradiction_group_id": None, "worldview": cand["worldview"], "sources": cand["sources"], "in_db": not dry_run}
        active_props.append(sym_prop)
        if dry_run:
            virtual_props.append(sym_prop)
        rel_sources_map[(cand["source_id"], cand["predicate"], cand["target_id"])] = list(dict.fromkeys([*(rev_sources or []), *cand["sources"]]))
        report.symmetry_added += 1
        if len(report.sample_inferences) < 25:
            report.sample_inferences.append({"rule_id": "RULE_SYMMETRY", "predicate": cand["predicate"], "source_id": cand["source_id"], "target_id": cand["target_id"], "confidence": cand["confidence"], "valid_from": cand["valid_from"], "valid_to": cand["valid_to"]})

    # Step 2: RULE_TRANSITIVE (bounded 2..3 hops, derived strictly from non-RULE_TRANSITIVE_* base edges).
    from ..collaboration import worldview as worldview_mod

    kb_type = worldview_mod.kb_knowledge_type(conn, int(kb_id))
    asserted_by_pair: dict[tuple[str, str], list[tuple[Any, str | None, str | None, str | None]]] = {}
    for p in active_props:
        if p["origin"] not in ("asserted", "cross_linked"):
            continue
        other_rdef = reg.get_relation(p["predicate"])
        if other_rdef is None:
            continue
        eff_wv = worldview_mod.effective_unit_worldview(kb_type, p.get("worldview"))
        asserted_by_pair.setdefault((p["subject_entity_id"], p["object_entity_id"]), []).append((other_rdef, eff_wv, p["valid_from"], p["valid_to"]))

    entity_works: dict[str, set[str]] = {}
    for p in active_props:
        if (reg.canonical_relation_name(p["predicate"]) or p["predicate"]) == "appears_in" and p.get("subject_entity_id") and p.get("object_entity_id"):
            entity_works.setdefault(str(p["subject_entity_id"]), set()).add(str(p["object_entity_id"]))

    def _cross_fiction_disjoint(start: str, end: str, derived_wv: str | None, common_docs: set[str]) -> bool:
        if derived_wv != "fictional":
            return False
        w_start = entity_works.get(start)
        w_end = entity_works.get(end)
        return bool(w_start and w_end and w_start.isdisjoint(w_end) and not common_docs)

    for rdef in reg.relations.values():
        if not rdef.transitive:
            continue
        base_edges: list[dict[str, Any]] = []
        for p in active_props:
            if (reg.canonical_relation_name(p["predicate"]) or p["predicate"]) != rdef.name:
                continue
            if p["subject_entity_id"] == p["object_entity_id"]:
                continue
            if str(p.get("rule_id") or "").startswith("RULE_TRANSITIVE_"):
                continue
            if not p["provisional"]:
                src_type = ent_types.get(p["subject_entity_id"])
                tgt_type = ent_types.get(p["object_entity_id"])
                if src_type and tgt_type and not reg.validate_relation(rdef.name, src_type, tgt_type).ok:
                    continue
            base_edges.append(p)

        all_trans: list[dict[str, Any]] = []
        if len(base_edges) >= 2:
            out_edges: dict[str, list[dict[str, Any]]] = {}
            for be in base_edges:
                out_edges.setdefault(be["subject_entity_id"], []).append(be)

            two_hop_best: dict[tuple[str, str, str | None, str | None], dict[str, Any]] = {}
            two_hop_witnesses: list[tuple[str, str, str, float, str | None, str | None, bool, list[str], str | None, set[str]]] = []
            for ab in base_edges:
                a = ab["subject_entity_id"]
                b = ab["object_entity_id"]
                for bc in out_edges.get(b, ()):
                    c = bc["object_entity_id"]
                    if c == a or c == b or a == b:
                        continue
                    ok, iv_from, iv_to = _intersect_intervals(ab["valid_from"], ab["valid_to"], bc["valid_from"], bc["valid_to"])
                    if not ok:
                        continue
                    conf2 = compute_transitive_decay((float(ab["confidence"]), float(bc["confidence"])), 2)
                    prov2 = bool(ab["provisional"] or bc["provisional"])
                    srcs2 = list(dict.fromkeys([*ab["sources"], *bc["sources"]]))
                    # The worldview of one derivation follows its premises. A statement that has more than one derivation gets the summary of them ('real' first), as a proposition does for its evidence rows (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 8, U7).
                    wv2 = transitive_worldview((ab.get("worldview"), bc.get("worldview")))
                    common2 = set(ab["sources"]) & set(bc["sources"])
                    if _cross_fiction_disjoint(a, c, wv2, common2):
                        continue
                    two_hop_witnesses.append((a, b, c, min(float(ab["confidence"]), float(bc["confidence"])), iv_from, iv_to, prov2, srcs2, wv2, common2))
                    key2 = (a, c, iv_from, iv_to)
                    prev = two_hop_best.get(key2)
                    if prev is None:
                        two_hop_best[key2] = {"rule_id": "RULE_TRANSITIVE_2HOP", "source_id": a, "target_id": c, "valid_from": iv_from, "valid_to": iv_to, "confidence": conf2, "provisional": prov2, "sources": srcs2, "worldview": wv2}
                    else:
                        prev["confidence"] = max(prev["confidence"], conf2)
                        prev["provisional"] = prev["provisional"] and prov2
                        prev["sources"] = list(dict.fromkeys([*prev["sources"], *srcs2]))
                        prev["worldview"] = summary_worldview((prev["worldview"], wv2))

            three_hop_best: dict[tuple[str, str, str | None, str | None], dict[str, Any]] = {}
            if int(max_hops) >= 3:
                for a, b, c, min_ab_bc, vf2, vt2, prov2, srcs2, wv2, common2 in two_hop_witnesses:
                    for cd in out_edges.get(c, ()):
                        d = cd["object_entity_id"]
                        if d in (a, b, c):
                            continue
                        ok, iv_from3, iv_to3 = _intersect_intervals(vf2, vt2, cd["valid_from"], cd["valid_to"])
                        if not ok:
                            continue
                        conf3 = compute_transitive_decay((min_ab_bc, float(cd["confidence"])), 3)
                        prov3 = bool(prov2 or cd["provisional"])
                        srcs3 = list(dict.fromkeys([*srcs2, *cd["sources"]]))
                        key3 = (a, d, iv_from3, iv_to3)
                        wv3 = transitive_worldview((wv2, cd.get("worldview")))
                        common3 = common2 & set(cd["sources"])
                        if _cross_fiction_disjoint(a, d, wv3, common3):
                            continue
                        best2 = two_hop_best.get(key3)
                        if best2 is not None:
                            # The two rules give one proposition for one key (the rule is not a part of the proposition ID), thus its worldview is the summary of the derivations of the two rules.
                            best2["worldview"] = summary_worldview((best2["worldview"], wv3))
                            if best2["confidence"] >= conf3:
                                continue
                        prev3 = three_hop_best.get(key3)
                        if prev3 is None:
                            three_hop_best[key3] = {"rule_id": "RULE_TRANSITIVE_3HOP", "source_id": a, "target_id": d, "valid_from": iv_from3, "valid_to": iv_to3, "confidence": conf3, "provisional": prov3, "sources": srcs3, "worldview": wv3}
                        else:
                            prev3["confidence"] = max(prev3["confidence"], conf3)
                            prev3["provisional"] = prev3["provisional"] and prov3
                            prev3["sources"] = list(dict.fromkeys([*prev3["sources"], *srcs3]))
                            prev3["worldview"] = summary_worldview((prev3["worldview"], wv3))
                for key3, item3 in three_hop_best.items():
                    best2 = two_hop_best.get(key3)
                    if best2 is not None:
                        item3["worldview"] = best2["worldview"]

            all_trans = [*sorted(two_hop_best.values(), key=lambda item: (item["source_id"], item["target_id"], item["valid_from"] or "", item["valid_to"] or "")), *sorted(three_hop_best.values(), key=lambda item: (item["source_id"], item["target_id"], item["valid_from"] or "", item["valid_to"] or ""))]

        valid_trans_keys: set[tuple[str, str, str | None, str | None]] = set()
        for item in all_trans:
            subj = item["source_id"]
            obj = item["target_id"]
            iv_from = item["valid_from"]
            iv_to = item["valid_to"]
            conf = item["confidence"]
            srcs = item["sources"]
            if not item["provisional"]:
                subj_type = ent_types.get(subj)
                obj_type = ent_types.get(obj)
                if subj_type and obj_type and not reg.validate_relation(rdef.name, subj_type, obj_type).ok:
                    continue
            cand_eff_wv = worldview_mod.effective_unit_worldview(kb_type, item["worldview"])
            has_disjoint = False
            for other_rdef, other_eff_wv, other_vf, other_vt in asserted_by_pair.get((subj, obj), ()):
                if other_rdef.name == rdef.name or other_eff_wv != cand_eff_wv:
                    continue
                if (other_rdef.name in rdef.disjoint_with or rdef.name in other_rdef.disjoint_with) and intervals_overlap(iv_from, iv_to, other_vf, other_vt):
                    has_disjoint = True
                    break
            if has_disjoint:
                continue
            valid_trans_keys.add((subj, obj, iv_from, iv_to))
            # A transitive proposition that is there already gets the current worldview of its derivations: a premise can get a judgement after the proposition was made.
            for p in active_props:
                if p["origin"] != "rule_inferred" or not str(p.get("rule_id") or "").startswith("RULE_TRANSITIVE_") or p.get("worldview") == item["worldview"] or p.get("worldview_source") == "human_curated":
                    continue
                if (reg.canonical_relation_name(p["predicate"]) or p["predicate"]) != rdef.name or p["subject_entity_id"] != subj or p["object_entity_id"] != obj or p["valid_from"] != iv_from or p["valid_to"] != iv_to:
                    continue
                p["worldview"] = item["worldview"]
                if not dry_run and p.get("in_db"):
                    conn.execute("UPDATE propositions SET worldview = ? WHERE id = ? AND kb_id = ?", (item["worldview"], p["id"], int(kb_id)))
                    dbm.sync_proposition_worldview(conn, [p["id"]])
            already_covered = False
            for p in active_props:
                if (reg.canonical_relation_name(p["predicate"]) or p["predicate"]) != rdef.name:
                    continue
                if p["subject_entity_id"] != subj or p["object_entity_id"] != obj:
                    continue
                if p["origin"] in ("asserted", "cross_linked"):
                    if (p["valid_from"] == iv_from and p["valid_to"] == iv_to) or (p["valid_from"] is None and p["valid_to"] is None):
                        already_covered = True
                        break
                elif p["origin"] == "rule_inferred" and p["valid_from"] == iv_from and p["valid_to"] == iv_to:
                    rel_srcs = rel_sources_map.get((subj, rdef.name, obj), [])
                    if float(p["confidence"]) >= conf and (not srcs or all(s in rel_srcs for s in srcs)):
                        already_covered = True
                        break
            if already_covered:
                continue

            if not dry_run:
                dbm.upsert_relation(conn, Relation(type=rdef.name, source_id=subj, target_id=obj, sources=srcs, confidence=conf, provisional=item["provisional"]), kb_id=int(kb_id), origin="rule_inferred", rule_id=item["rule_id"], valid_from=iv_from, valid_to=iv_to, literal_text=None, worldview=item["worldview"], commit=False)
            trans_pid = dbm.deterministic_proposition_id(kb_id=int(kb_id), subject_entity_id=subj, predicate=rdef.name, object_entity_id=obj, literal_text=None, valid_from=iv_from, valid_to=iv_to, origin="rule_inferred")
            trans_prop = {"id": trans_pid, "subject_entity_id": subj, "predicate": rdef.name, "object_entity_id": obj, "literal_text": None, "origin": "rule_inferred", "rule_id": item["rule_id"], "provisional": item["provisional"], "confidence": conf, "valid_from": iv_from, "valid_to": iv_to, "contradiction_group_id": None, "worldview": item["worldview"], "sources": srcs, "in_db": not dry_run}
            active_props.append(trans_prop)
            if dry_run:
                virtual_props.append(trans_prop)
            rel_sources_map[(subj, rdef.name, obj)] = list(dict.fromkeys([*rel_sources_map.get((subj, rdef.name, obj), []), *srcs]))
            report.transitive_added += 1
            if len(report.sample_inferences) < 25:
                report.sample_inferences.append({"rule_id": item["rule_id"], "predicate": rdef.name, "source_id": subj, "target_id": obj, "confidence": conf, "valid_from": iv_from, "valid_to": iv_to})

        for p in active_props:
            if p["origin"] != "rule_inferred" or not str(p.get("rule_id") or "").startswith("RULE_TRANSITIVE_"):
                continue
            if not p.get("in_db"):
                continue
            if (reg.canonical_relation_name(p["predicate"]) or p["predicate"]) != rdef.name:
                continue
            key = (p["subject_entity_id"], p["object_entity_id"], p["valid_from"], p["valid_to"])
            if key in valid_trans_keys or p["id"] in superseded_ids:
                continue
            superseded_ids.add(p["id"])
            if not dry_run:
                conn.execute(
                    "UPDATE propositions SET superseded_at = COALESCE(superseded_at, ?), contradiction_group_id = NULL WHERE id = ? AND kb_id = ?",
                    (now_ts, p["id"], int(kb_id)),
                )
                _sync_or_supersede_relation(conn, int(kb_id), p["subject_entity_id"], p["predicate"], p["object_entity_id"], now_ts)

    # Step 3: RULE_CONTRADICTION detection and tagging.
    records, tagged_count, cleared_count = detect_and_tag_contradictions(conn, kb_id=int(kb_id), extra_props=virtual_props if dry_run else None, exclude_prop_ids=superseded_ids if dry_run and superseded_ids else None, dry_run=dry_run, commit=False)
    report.contradictions_found = len(records)
    report.propositions_tagged = tagged_count
    report.conflicts_cleared = cleared_count
    report.contradiction_groups = [rec.to_dict() for rec in records]
    return report


def reconcile_kb(conn: sqlite3.Connection, *, kb_id: int, dry_run: bool = True, max_hops: int = 2, migrate_legacy: bool = False) -> KBReconcileReport:
    """Reconcile a single knowledge base (Invariant T4) with optional legacy relation migration, RULE_SYMMETRY, bounded RULE_TRANSITIVE, and RULE_CONTRADICTION."""
    hop_bound = int(max_hops)
    if not (2 <= hop_bound <= 3):
        raise ValueError(f"max_hops must be between 2 and 3, got {max_hops}")

    kb_row = conn.execute("SELECT id, number, label, is_personal FROM knowledge_bases WHERE id = ?", (int(kb_id),)).fetchone()
    if kb_row is None:
        raise ValueError(f"Knowledge base not found: {kb_id}")
    kb_number = ids.format_public_id(int(kb_row["number"])) if kb_row["number"] is not None else None
    kb_label = kb_label_text(str(kb_row["label"] or ""), is_personal=bool(kb_row["is_personal"]))

    if dry_run:
        return _reconcile_kb_impl(conn, kb_id=int(kb_id), kb_number=kb_number, kb_label=kb_label, dry_run=True, max_hops=hop_bound, migrate_legacy=bool(migrate_legacy))

    use_savepoint = conn.in_transaction
    if use_savepoint:
        conn.execute("SAVEPOINT tbox_reconcile_sp")
        try:
            rep = _reconcile_kb_impl(conn, kb_id=int(kb_id), kb_number=kb_number, kb_label=kb_label, dry_run=False, max_hops=hop_bound, migrate_legacy=bool(migrate_legacy))
        except Exception:
            conn.execute("ROLLBACK TO SAVEPOINT tbox_reconcile_sp")
            conn.execute("RELEASE SAVEPOINT tbox_reconcile_sp")
            raise
        conn.execute("RELEASE SAVEPOINT tbox_reconcile_sp")
        return rep

    conn.execute("BEGIN IMMEDIATE")
    try:
        rep = _reconcile_kb_impl(conn, kb_id=int(kb_id), kb_number=kb_number, kb_label=kb_label, dry_run=False, max_hops=hop_bound, migrate_legacy=bool(migrate_legacy))
    except Exception:
        conn.rollback()
        raise
    conn.commit()
    return rep


def reconcile_all_kbs(conn: sqlite3.Connection, *, dry_run: bool = True, max_hops: int = 2, migrate_legacy: bool = False) -> ReconcileSummary:
    """Scan and reconcile every knowledge base independently (Invariant T4)."""
    hop_bound = int(max_hops)
    if not (2 <= hop_bound <= 3):
        raise ValueError(f"max_hops must be between 2 and 3, got {max_hops}")

    kb_rows = conn.execute("SELECT id FROM knowledge_bases ORDER BY id ASC").fetchall()
    per_kb: list[dict[str, Any]] = []
    backfilled = 0
    legacy_migrated = 0
    entities_merged = 0
    sym_added = 0
    trans_added = 0
    contra_found = 0
    tagged = 0
    cleared = 0
    for row in kb_rows:
        rep = reconcile_kb(conn, kb_id=int(row["id"]), dry_run=dry_run, max_hops=hop_bound, migrate_legacy=bool(migrate_legacy))
        per_kb.append(rep.to_dict())
        backfilled += rep.backfilled_propositions
        legacy_migrated += rep.legacy_migrated
        entities_merged += rep.entities_merged
        sym_added += rep.symmetry_added
        trans_added += rep.transitive_added
        contra_found += rep.contradictions_found
        tagged += rep.propositions_tagged
        cleared += rep.conflicts_cleared

    return ReconcileSummary(
        dry_run=bool(dry_run),
        applied=not dry_run,
        max_hops=hop_bound,
        kbs_scanned=len(kb_rows),
        backfilled_propositions=backfilled,
        symmetry_added=sym_added,
        transitive_added=trans_added,
        contradictions_found=contra_found,
        propositions_tagged=tagged,
        conflicts_cleared=cleared,
        legacy_migrated=legacy_migrated,
        entities_merged=entities_merged,
        per_kb=per_kb,
    )
