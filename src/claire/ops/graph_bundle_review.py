"""Review evidence export for graph bundles.

A System 1 decision engine (TypeSafe AI Jev) has only the shadow role: it never decides (owner decision 2026-11-20).
From 2026-11-16 to 2026-11-18 a filter mode was in use; records of that time stay in the bundle with jev_role "filter".
This module copies the decision evidence of the resolution pipeline into review_* tables of graph_export.db so that a
candidate engine can be replayed offline against it. Jev probabilities recorded next to the pipeline's own outcomes are
flattened into review_shadow_pairs.
Raw embedding vectors and secrets stay out of the bundle.
See docs/design/GRAPH_BUNDLE_REVIEW_EVIDENCE_DESIGN.md and docs/design/JEV_SHADOW_EVALUATION_DESIGN.md.
"""

from __future__ import annotations

import heapq
import json
import logging
import operator
import sqlite3
import time
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from ..core.timefmt import utc_text
from ..extract.resolver import ACRONYM_MIN, AUTO_MERGE, CANDIDATE_FLOOR, MAX_JUDGE
from ..store import db as dbm
from ..store.telemetry import get_telemetry_db_path
from ..store.vectors import looks_like_hash_fallback, unpack_vector

logger = logging.getLogger(__name__)

REVIEW_SCHEMA_VERSION = 6
SHADOW_AGREEMENT_THRESHOLDS = (0.5, 0.9)
DECISIONS_AGREEMENT_THRESHOLDS = (0.5, 0.7, 0.9)
LLM_VERDICT_OUTCOMES = {"judge_same": True, "judge_different": False}
# Candidate outcomes that only a filter-mode decision gave (2026-11-16 to 2026-11-18). A record without "role" and with one of these is a filter-mode record.
FILTER_MODE_OUTCOMES = frozenset({"jev_filtered", "jev_hybrid_auto_merge"})
# Heatmaps labelled "jev" before the shadow client existed came from a local difflib stub; no Jev call was made
HEATMAP_GENERATOR_NOTES = {
    "jev": "legacy local stub (difflib + recorded decisions); no Jev API call was made, not Jev evidence",
}
PAIR_NEIGHBORS = 10
PAIR_ENTITY_LIMIT = 20000
PAIR_MATRIX_BYTES_LIMIT = 128 * 1024 * 1024
PURE_PYTHON_PAIR_LIMIT = 400
_PAIR_BLOCK_ROWS = 256
JUDGE_CALL_TYPES = ("judge_same_entity", "judge_relationship")

_REVIEW_SCHEMA = """
CREATE TABLE review_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE review_decisions (
    document_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    entity TEXT,
    stage TEXT,
    decision TEXT,
    candidate TEXT,
    score REAL,
    reason TEXT,
    target_entity_id TEXT,
    source_entity_id TEXT,
    timestamp REAL,
    rollback_payload TEXT,
    candidates TEXT,
    input_snapshot TEXT,
    gate_params TEXT,
    shadow TEXT,
    decisions_shadow TEXT,
    PRIMARY KEY (document_id, seq)
);
CREATE TABLE review_heatmaps (
    document_id TEXT PRIMARY KEY,
    generated_by TEXT,
    rows_count INTEGER,
    cols_count INTEGER,
    threshold_auto_merge REAL,
    threshold_borderline REAL,
    created_at REAL
);
CREATE TABLE review_candidate_pairs (
    entity_a TEXT NOT NULL,
    entity_b TEXT NOT NULL,
    score REAL NOT NULL,
    band TEXT NOT NULL,
    PRIMARY KEY (entity_a, entity_b)
);
CREATE TABLE review_judge_calls (
    id INTEGER PRIMARY KEY,
    timestamp REAL,
    document_id TEXT,
    provider TEXT,
    model TEXT,
    call_type TEXT,
    input_chars INTEGER,
    duration_ms INTEGER,
    status TEXT
);
CREATE TABLE review_shadow_pairs (
    document_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    candidate_id TEXT NOT NULL,
    entity TEXT,
    entity_type TEXT,
    candidate_name TEXT,
    candidate_type TEXT,
    origin TEXT,
    vector_score REAL,
    outcome TEXT,
    judge_ms REAL,
    jev_noul REAL,
    jev_status TEXT,
    jev_model TEXT,
    final_stage TEXT,
    final_decision TEXT,
    merged INTEGER NOT NULL,
    decided_at REAL,
    jev_role TEXT,
    jev_latency_ms REAL,
    PRIMARY KEY (document_id, seq, candidate_id)
);
CREATE TABLE review_decisions_pairs (
    document_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    candidate_id TEXT NOT NULL,
    entity TEXT,
    entity_type TEXT,
    candidate_name TEXT,
    candidate_type TEXT,
    origin TEXT,
    vector_score REAL,
    outcome TEXT,
    judge_ms REAL,
    decisions_noul REAL,
    decisions_noul_context REAL,
    jev_noul REAL,
    plain_status TEXT,
    context_status TEXT,
    model TEXT,
    plain_latency_ms REAL,
    context_latency_ms REAL,
    final_stage TEXT,
    final_decision TEXT,
    merged INTEGER NOT NULL,
    decided_at REAL,
    PRIMARY KEY (document_id, seq, candidate_id)
);
CREATE TABLE review_relation_judgements (
    document_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    a_id TEXT,
    a_name TEXT,
    a_type TEXT,
    b_id TEXT,
    b_name TEXT,
    b_type TEXT,
    score REAL,
    decided_at REAL,
    judge_status TEXT,
    has_relation INTEGER,
    relation_type TEXT,
    relation_class TEXT,
    direction TEXT,
    confidence REAL,
    judge_ms REAL,
    edge_added INTEGER NOT NULL,
    edge_reject TEXT,
    shadow_rel_noul REAL,
    shadow_type TEXT,
    shadow_type_confidence REAL,
    shadow_direction TEXT,
    shadow_direction_confidence REAL,
    shadow_status TEXT,
    shadow_model TEXT,
    shadow_latency_ms REAL,
    PRIMARY KEY (document_id, seq)
);
CREATE TABLE review_pair_items (
    id INTEGER PRIMARY KEY,
    kb_id INTEGER,
    document_id TEXT,
    seq INTEGER,
    decided_at REAL,
    candidate_id TEXT,
    reasons TEXT,
    new_entity TEXT,
    candidate TEXT,
    snapshot_source TEXT,
    outcome TEXT,
    merged INTEGER,
    jev_noul REAL,
    jev_model TEXT,
    jev_latency_ms REAL,
    prelabel_engine TEXT,
    prelabel_model TEXT,
    prelabel_noul REAL,
    prelabel_confidence REAL,
    prelabel_status TEXT,
    prelabel_at REAL,
    rule_version TEXT,
    created_at REAL,
    decisions_noul_context REAL
);
CREATE TABLE review_pair_verdicts (
    item_id INTEGER NOT NULL,
    contributor INTEGER NOT NULL,
    verdict TEXT NOT NULL,
    blind INTEGER NOT NULL,
    rule_version TEXT,
    created_at REAL,
    updated_at REAL
);
CREATE TABLE review_alias_correction_cases (
    id INTEGER PRIMARY KEY,
    kb_id INTEGER,
    entity_id TEXT,
    alias TEXT,
    norm_alias TEXT,
    alias_present INTEGER,
    case_class TEXT,
    other_ids TEXT,
    snapshot TEXT,
    evidence TEXT,
    detector_version TEXT,
    rule_version TEXT,
    status TEXT,
    proposal TEXT,
    created_at REAL,
    updated_at REAL
);
CREATE TABLE review_alias_correction_queries (
    id INTEGER PRIMARY KEY,
    case_id INTEGER NOT NULL,
    sweep_id INTEGER,
    engine TEXT,
    model TEXT,
    status TEXT,
    answers TEXT,
    input_tokens INTEGER,
    latency_ms REAL,
    asked_at REAL
);
CREATE TABLE review_alias_correction_actions (
    id INTEGER PRIMARY KEY,
    case_id INTEGER NOT NULL,
    kb_id INTEGER,
    action TEXT,
    entity_id TEXT,
    target_entity_id TEXT,
    alias TEXT,
    "before" TEXT,
    "after" TEXT,
    actor TEXT,
    applied_at REAL,
    rolled_back_at REAL,
    rolled_back_by TEXT
);
CREATE TABLE review_alias_correction_verdicts (
    case_id INTEGER NOT NULL,
    contributor INTEGER NOT NULL,
    verdict TEXT NOT NULL,
    action TEXT,
    target_entity_id TEXT,
    created_at REAL,
    updated_at REAL
);
CREATE INDEX idx_review_decisions_stage ON review_decisions(stage);
CREATE INDEX idx_review_decisions_target ON review_decisions(target_entity_id);
CREATE INDEX idx_review_pairs_band ON review_candidate_pairs(band);
CREATE INDEX idx_review_pairs_b ON review_candidate_pairs(entity_b);
CREATE INDEX idx_review_judge_calls_type ON review_judge_calls(call_type);
CREATE INDEX idx_review_shadow_outcome ON review_shadow_pairs(outcome);
"""

REVIEW_TABLES = (
    "review_meta",
    "review_decisions",
    "review_heatmaps",
    "review_candidate_pairs",
    "review_judge_calls",
    "review_shadow_pairs",
    "review_pair_items",
    "review_pair_verdicts",
    "review_alias_correction_cases",
    "review_alias_correction_queries",
    "review_alias_correction_actions",
    "review_alias_correction_verdicts",
)

_PAIR_ITEM_COLUMNS = (
    "id", "kb_id", "document_id", "seq", "decided_at", "candidate_id", "reasons", "new_entity", "candidate", "snapshot_source",
    "outcome", "merged", "jev_noul", "jev_model", "jev_latency_ms", "prelabel_engine", "prelabel_model", "prelabel_noul",
    "prelabel_confidence", "prelabel_status", "prelabel_at", "rule_version", "created_at", "decisions_noul_context",
)


def _json_or_none(value: Any) -> str | None:
    """Serialize nested evidence fields; keep SQL NULL for absent values."""
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _float_or_none(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _safe_url(raw: Any) -> str:
    """Drop userinfo, query and fragment so a configured URL cannot carry credentials."""
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        parts = urlsplit(text)
    except ValueError:
        return ""
    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"
    return urlunsplit((parts.scheme, host, parts.path, "", ""))


def review_thresholds(settings: Any) -> dict[str, Any]:
    """Resolution thresholds currently in effect (resolver defaults when the setting is absent)."""
    return {
        "auto": float(getattr(settings, "sim_tier_auto_merge", AUTO_MERGE)),
        "borderline": float(getattr(settings, "sim_tier_borderline", CANDIDATE_FLOOR)),
        "relational": float(getattr(settings, "sim_tier_relational", 0.70)),
        "multihop": float(getattr(settings, "sim_tier_multihop", 0.55)),
        "adaptive_center": bool(getattr(settings, "vector_adaptive_centering", False)),
        "max_judge": MAX_JUDGE,
        "acronym_min": ACRONYM_MIN,
    }


def _pipeline_snapshot(settings: Any) -> dict[str, Any]:
    """Configuration facts a reviewer needs; secrets are reduced to presence flags."""
    effective = None
    try:
        effective = getattr(settings, "effective_provider", None)
    except Exception as exc:  # noqa: BLE001
        logger.warning("effective_provider lookup failed: %s", type(exc).__name__)
    return {
        "provider": getattr(settings, "provider", None),
        "effective_provider": effective,
        "enable_jev": bool(getattr(settings, "enable_jev", False)),
        "jev_api_key_configured": bool(str(getattr(settings, "jev_api_key", "") or "").strip()),
        "jev_base_url": _safe_url(getattr(settings, "jev_base_url", "")),
        "jev_model": getattr(settings, "jev_model", None),
        "jev_role": "shadow",
        "gemini_api_key_configured": bool(str(getattr(settings, "gemini_api_key", "") or "").strip()),
        "embed_model": getattr(settings, "gemini_embed_model", None),
        "embed_task_type": getattr(settings, "embed_task_type", None),
    }


def _band(score: float, thresholds: dict[str, Any]) -> str:
    if score >= thresholds["auto"]:
        return "auto_merge"
    if score >= thresholds["borderline"]:
        return "borderline"
    if score >= thresholds["relational"]:
        return "relational"
    return "multihop"


def _export_decisions_and_heatmaps(
    source_conn: sqlite3.Connection,
    export_conn: sqlite3.Connection,
    document_ids: set[str],
    entity_ids: set[str],
) -> dict[str, Any]:
    """Flatten documents.meta resolution_log and heatmap provenance into review tables.

    Only the exported documents (``document_ids``) give rows. The source database has the documents of all knowledge bases of the server, thus a document of another knowledge base never goes into the bundle.
    """
    doc_cols = {r["name"] for r in source_conn.execute("PRAGMA table_info(documents)").fetchall()}
    if "meta" not in doc_cols:
        return {"status": "missing", "reason": "documents.meta column not found"}

    decision_rows: list[tuple[Any, ...]] = []
    heatmap_rows: list[tuple[Any, ...]] = []
    shadow_rows: list[tuple[Any, ...]] = []
    shadow_metas: list[dict[str, Any]] = []
    decisions_rows: list[tuple[Any, ...]] = []
    decisions_metas: list[dict[str, Any]] = []
    relation_rows: list[tuple[Any, ...]] = []
    relation_shadow_metas: list[dict[str, Any]] = []
    docs_with_log = 0
    with_candidates = 0
    outcomes: Counter[str] = Counter()
    generators: Counter[str] = Counter()
    judge_ms: list[float] = []

    cursor = source_conn.execute(
        "SELECT id, meta FROM documents "
        "WHERE meta LIKE '%\"resolution_log\"%' OR meta LIKE '%\"heatmap_matrix\"%' OR meta LIKE '%\"relation_log\"%'"
    )
    for row in cursor:
        if row["id"] not in document_ids:
            continue
        try:
            meta = json.loads(row["meta"]) if isinstance(row["meta"], str) else row["meta"]
        except (TypeError, ValueError):
            continue
        if not isinstance(meta, dict):
            continue

        log = meta.get("resolution_log")
        if isinstance(log, list) and log:
            docs_with_log += 1
            for seq, item in enumerate(log):
                if not isinstance(item, dict):
                    continue
                candidates = item.get("candidates") if isinstance(item.get("candidates"), list) else None
                if candidates:
                    with_candidates += 1
                    outcomes.update(
                        str(c.get("outcome")) for c in candidates if isinstance(c, dict)
                    )
                    judge_ms.extend(
                        float(c["judge_ms"]) for c in candidates
                        if isinstance(c, dict) and c.get("outcome") in LLM_VERDICT_OUTCOMES and isinstance(c.get("judge_ms"), (int, float))
                    )
                decision_rows.append((
                    row["id"],
                    seq,
                    item.get("entity"),
                    item.get("stage"),
                    item.get("decision"),
                    item.get("candidate"),
                    _float_or_none(item.get("score")),
                    item.get("reason"),
                    item.get("target_entity_id"),
                    item.get("source_entity_id"),
                    _float_or_none(item.get("timestamp")),
                    _json_or_none(item.get("rollback_payload")),
                    _json_or_none(candidates),
                    _json_or_none(item.get("input_snapshot")),
                    _json_or_none(item.get("gate_params")),
                    _json_or_none(item.get("shadow")),
                    _json_or_none(item.get("decisions_shadow")),
                ))
                shadow = item.get("shadow")
                if isinstance(shadow, dict):
                    shadow_metas.append(shadow)
                    shadow_rows.extend(_shadow_pair_rows(row["id"], seq, item, shadow, candidates or []))
                decisions_shadow = item.get("decisions_shadow")
                if isinstance(decisions_shadow, dict):
                    decisions_metas.append(decisions_shadow)
                    decisions_rows.extend(_decisions_pair_rows(row["id"], seq, item, decisions_shadow, candidates or []))

        relation_log = meta.get("relation_log")
        if isinstance(relation_log, list) and relation_log:
            relation_shadow = meta.get("relation_shadow") if isinstance(meta.get("relation_shadow"), dict) else None
            if relation_shadow is not None:
                relation_shadow_metas.append(relation_shadow)
            relation_rows.extend(_relation_rows(row["id"], relation_log, relation_shadow or {}, entity_ids))

        heatmap = meta.get("heatmap_matrix")
        if isinstance(heatmap, dict):
            generated_by = str(heatmap.get("generated_by") or "")
            generators[generated_by] += 1
            heatmap_rows.append((
                row["id"],
                generated_by,
                len(heatmap.get("rows") or []),
                len(heatmap.get("cols") or []),
                _float_or_none(heatmap.get("threshold_auto_merge")),
                _float_or_none(heatmap.get("threshold_borderline")),
                _float_or_none(heatmap.get("created_at")),
            ))

    export_conn.executemany(
        "INSERT INTO review_decisions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        decision_rows,
    )
    export_conn.executemany(f"INSERT OR IGNORE INTO review_decisions_pairs VALUES ({', '.join('?' * 23)})", decisions_rows)
    export_conn.executemany(f"INSERT OR IGNORE INTO review_relation_judgements VALUES ({', '.join('?' * 27)})", relation_rows)
    export_conn.executemany(
        "INSERT OR IGNORE INTO review_shadow_pairs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        shadow_rows,
    )
    export_conn.executemany(
        "INSERT INTO review_heatmaps VALUES (?, ?, ?, ?, ?, ?, ?)",
        heatmap_rows,
    )
    return {
        "status": "ok",
        "documents_with_resolution_log": docs_with_log,
        "decisions": len(decision_rows),
        "decisions_with_candidates": with_candidates,
        "candidate_outcomes": dict(sorted(outcomes.items())),
        # judge_ms of the candidate trace covers every provider; review_judge_calls has only the providers that write telemetry rows
        "judge_latency_from_trace": {
            "judged_candidates": len(judge_ms),
            "ms_p50": _percentile(judge_ms, 0.50),
            "ms_p95": _percentile(judge_ms, 0.95),
        },
        "heatmaps": len(heatmap_rows),
        "heatmaps_by_generator": dict(sorted(generators.items())),
        "heatmap_generator_notes": {g: HEATMAP_GENERATOR_NOTES[g] for g in generators if g in HEATMAP_GENERATOR_NOTES},
        "shadow": _shadow_summary(shadow_metas, shadow_rows),
        "decisions_shadow": _decisions_shadow_summary(decisions_metas, decisions_rows),
        "relation_judge": _relation_summary(relation_rows, relation_shadow_metas),
    }


def _shadow_pair_rows(
    document_id: str,
    seq: int,
    item: dict[str, Any],
    shadow: dict[str, Any],
    candidates: list[Any],
) -> list[tuple[Any, ...]]:
    """One row per traced candidate of a decision that carries a Jev shadow record."""
    snapshot = item.get("input_snapshot") if isinstance(item.get("input_snapshot"), dict) else {}
    merged_id = item.get("target_entity_id") if item.get("decision") == "MERGE" else None
    role = _shadow_role(shadow, candidates)
    rows: list[tuple[Any, ...]] = []
    for cand in candidates:
        if not isinstance(cand, dict) or not cand.get("id"):
            continue
        rows.append((
            document_id,
            seq,
            cand["id"],
            item.get("entity"),
            snapshot.get("type"),
            cand.get("name"),
            cand.get("type"),
            cand.get("origin"),
            _float_or_none(cand.get("score")),
            cand.get("outcome"),
            _float_or_none(cand.get("judge_ms")),
            _float_or_none(cand.get("jev_noul")),
            shadow.get("status"),
            shadow.get("model"),
            item.get("stage"),
            item.get("decision"),
            int(merged_id is not None and merged_id == cand["id"]),
            _float_or_none(item.get("timestamp")),
            role,
            _float_or_none(shadow.get("latency_ms")),
        ))
    return rows


def _shadow_role(shadow: dict[str, Any], candidates: list[Any]) -> str:
    """The role of Jev in one decision: the recorded role, else "filter" for a filter-mode outcome, else "unrecorded"."""
    recorded = shadow.get("role")
    if isinstance(recorded, str) and recorded:
        return recorded
    if any(isinstance(c, dict) and c.get("outcome") in FILTER_MODE_OUTCOMES for c in candidates):
        return "filter"
    return "unrecorded"


def _shadow_summary(metas: list[dict[str, Any]], rows: list[tuple[Any, ...]]) -> dict[str, Any]:
    """Jev shadow coverage, latency and agreement with the System 2 judge on the same pairs."""
    if not metas:
        return {"status": "none", "decisions_with_shadow": 0}
    latencies = [
        m["latency_ms"] for m in metas
        if m.get("status") in ("ok", "partial") and isinstance(m.get("latency_ms"), (int, float))
    ]
    tokens = [m["input_tokens"] for m in metas if isinstance(m.get("input_tokens"), int)]
    scored = [(r[9], r[11]) for r in rows if r[11] is not None]
    roles: Counter[str] = Counter()
    seen_decisions: set[tuple[Any, Any]] = set()
    for r in rows:
        if (r[0], r[1]) not in seen_decisions:
            seen_decisions.add((r[0], r[1]))
            roles[str(r[18])] += 1

    agreement: dict[str, dict[str, int]] = {}
    for threshold in SHADOW_AGREEMENT_THRESHOLDS:
        cell: Counter[str] = Counter()
        for outcome, noul in scored:
            if outcome not in LLM_VERDICT_OUTCOMES:
                continue
            llm_same = LLM_VERDICT_OUTCOMES[outcome]
            jev_same = noul >= threshold
            cell[("both_same" if jev_same else "jev_different_llm_same") if llm_same
                 else ("jev_same_llm_different" if jev_same else "both_different")] += 1
        agreement[f"{threshold:g}"] = dict(sorted(cell.items()))

    by_outcome: dict[str, dict[str, int]] = {}
    for outcome, noul in scored:
        bucket = by_outcome.setdefault(str(outcome), {"scored": 0, "jev_same_at_0.5": 0})
        bucket["scored"] += 1
        bucket["jev_same_at_0.5"] += int(noul >= 0.5)

    return {
        "status": "ok",
        "engine": "jev",
        "role": "shadow (no decision authority)",
        "decisions_with_shadow": len(metas),
        "decisions_by_role": dict(sorted(roles.items())),
        "by_status": dict(sorted(Counter(str(m.get("status")) for m in metas).items())),
        "models": dict(sorted(Counter(str(m.get("model")) for m in metas if m.get("model")).items())),
        "latency_ms_p50": _percentile(latencies, 0.50),
        "latency_ms_p95": _percentile(latencies, 0.95),
        "latency_ms_max": max(latencies, default=None),
        "input_tokens_total": sum(tokens),
        "pairs": len(rows),
        "pairs_scored": len(scored),
        "agreement_with_llm_judge": agreement,
        "scored_by_outcome": dict(sorted(by_outcome.items())),
    }


def _decisions_pair_rows(document_id: str, seq: int, item: dict[str, Any], record: dict[str, Any], candidates: list[Any]) -> list[tuple[Any, ...]]:
    """One row for each traced candidate of a decision with a Gemini Decisions shadow record (DECISIONS_SHADOW_DESIGN.md Section 5)."""
    snapshot: dict[str, Any] = item["input_snapshot"] if isinstance(item.get("input_snapshot"), dict) else {}
    merged_id = item.get("target_entity_id") if item.get("decision") == "MERGE" else None
    plain: dict[str, Any] = record["plain"] if isinstance(record.get("plain"), dict) else {}
    context: dict[str, Any] = record["context"] if isinstance(record.get("context"), dict) else {}
    rows: list[tuple[Any, ...]] = []
    for cand in candidates:
        if not isinstance(cand, dict) or not cand.get("id"):
            continue
        rows.append((
            document_id, seq, cand["id"], item.get("entity"), snapshot.get("type"), cand.get("name"), cand.get("type"), cand.get("origin"),
            _float_or_none(cand.get("score")), cand.get("outcome"), _float_or_none(cand.get("judge_ms")),
            _float_or_none(cand.get("decisions_noul")), _float_or_none(cand.get("decisions_noul_context")), _float_or_none(cand.get("jev_noul")),
            plain.get("status"), context.get("status"), record.get("model"),
            _float_or_none(plain.get("latency_ms")), _float_or_none(context.get("latency_ms")),
            item.get("stage"), item.get("decision"), int(merged_id is not None and merged_id == cand["id"]), _float_or_none(item.get("timestamp")),
        ))
    return rows


def _agreement_cells(pairs: list[tuple[bool, float]], thresholds: tuple[float, ...], engine: str, other: str) -> dict[str, dict[str, int]]:
    """For each threshold, the cells of ``engine`` (a probability) against ``other`` (a yes or no answer) on the same pairs."""
    out: dict[str, dict[str, int]] = {}
    for threshold in thresholds:
        cell: Counter[str] = Counter()
        for other_same, noul in pairs:
            engine_same = noul >= threshold
            cell[("both_same" if engine_same else f"{engine}_different_{other}_same") if other_same
                 else (f"{engine}_same_{other}_different" if engine_same else "both_different")] += 1
        out[f"{threshold:g}"] = dict(sorted(cell.items()))
    return out


def _decisions_shadow_summary(metas: list[dict[str, Any]], rows: list[tuple[Any, ...]]) -> dict[str, Any]:
    """Gemini Decisions shadow of the entity judgement: status, latency, tokens, and the agreement with the LLM judge and with Jev on the same pairs, for the plain and the context request."""
    if not metas:
        return {"status": "none", "decisions_with_shadow": 0}
    summary: dict[str, Any] = {"status": "ok", "engine": "gemini-decisions", "role": "shadow (no decision authority)", "decisions_with_shadow": len(metas), "pairs": len(rows)}
    summary["models"] = dict(sorted(Counter(str(m.get("model")) for m in metas if m.get("model")).items()))
    for variant, noul_index in (("plain", 11), ("context", 12)):
        requests = [m[variant] for m in metas if isinstance(m.get(variant), dict)]
        latencies = [r["latency_ms"] for r in requests if r.get("status") in ("ok", "partial") and isinstance(r.get("latency_ms"), (int, float))]
        scored = [r for r in rows if r[noul_index] is not None]
        by_outcome: dict[str, dict[str, int]] = {}
        for r in scored:
            bucket = by_outcome.setdefault(str(r[9]), {"scored": 0, "same_at_0.5": 0})
            bucket["scored"] += 1
            bucket["same_at_0.5"] += int(r[noul_index] >= 0.5)
        summary[variant] = {
            "by_status": dict(sorted(Counter(str(r.get("status")) for r in requests).items())),
            "latency_ms_p50": _percentile(latencies, 0.50),
            "latency_ms_p95": _percentile(latencies, 0.95),
            "latency_ms_max": max(latencies, default=None),
            "input_tokens_total": sum(r["input_tokens"] for r in requests if isinstance(r.get("input_tokens"), int)),
            "pairs_scored": len(scored),
            "agreement_with_llm_judge": _agreement_cells(
                [(LLM_VERDICT_OUTCOMES[r[9]], r[noul_index]) for r in scored if r[9] in LLM_VERDICT_OUTCOMES], DECISIONS_AGREEMENT_THRESHOLDS, "decisions", "llm",
            ),
            "agreement_with_jev_at_0.5": _agreement_cells([(r[13] >= 0.5, r[noul_index]) for r in scored if r[13] is not None], (0.5,), "decisions", "jev")["0.5"],
            "scored_by_outcome": dict(sorted(by_outcome.items())),
        }
    return summary


def _relation_rows(document_id: str, relation_log: list[Any], shadow_meta: dict[str, Any], entity_ids: set[str]) -> list[tuple[Any, ...]]:
    """One row for each relation judgement of a document, without the reason text. A judgement with an entity outside the bundle is left out."""
    rows: list[tuple[Any, ...]] = []
    for seq, entry in enumerate(relation_log):
        if not isinstance(entry, dict) or entry.get("a_id") not in entity_ids or entry.get("b_id") not in entity_ids:
            continue
        judge = entry.get("judge") if isinstance(entry.get("judge"), dict) else {}
        shadow = entry.get("shadow") if isinstance(entry.get("shadow"), dict) else {}
        has_relation = judge.get("has_relation")
        rows.append((
            document_id, seq, entry.get("a_id"), entry.get("a_name"), entry.get("a_type"), entry.get("b_id"), entry.get("b_name"), entry.get("b_type"),
            _float_or_none(entry.get("score")), _float_or_none(entry.get("timestamp")),
            judge.get("status"), int(bool(has_relation)) if has_relation is not None else None, judge.get("relation_type"), judge.get("relation_class"),
            judge.get("direction"), _float_or_none(judge.get("confidence")), _float_or_none(judge.get("judge_ms")),
            int(bool(entry.get("edge_added"))), entry.get("edge_reject"),
            _float_or_none(shadow.get("rel_noul")), shadow.get("type"), _float_or_none(shadow.get("type_confidence")),
            shadow.get("direction"), _float_or_none(shadow.get("direction_confidence")),
            shadow_meta.get("status"), shadow_meta.get("model"), _float_or_none(shadow_meta.get("latency_ms")),
        ))
    return rows


def _relation_summary(rows: list[tuple[Any, ...]], shadow_metas: list[dict[str, Any]]) -> dict[str, Any]:
    """Relation judgements: the judge (status, relations by class, refused edges, latency) and the Gemini Decisions shadow on the same pairs."""
    if not rows:
        return {"status": "none", "judgements": 0}
    judge_ms = [r[16] for r in rows if r[10] == "ok" and r[16] is not None]
    with_relation = [r for r in rows if r[11] == 1]
    answered = [r for r in rows if r[10] == "ok" and r[19] is not None]
    both_relation = [r for r in answered if r[11] == 1 and r[19] >= 0.5]
    latencies = [m["latency_ms"] for m in shadow_metas if m.get("status") in ("ok", "partial") and isinstance(m.get("latency_ms"), (int, float))]
    return {
        "status": "ok",
        "judgements": len(rows),
        "judge": {
            "by_status": dict(sorted(Counter(str(r[10]) for r in rows).items())),
            "with_relation": len(with_relation),
            "by_class": dict(sorted(Counter(str(r[13]) for r in with_relation).items())),
            "edges_added": sum(1 for r in rows if r[17]),
            "edges_refused": dict(sorted(Counter(str(r[18]) for r in rows if r[18]).items())),
            "ms_p50": _percentile(judge_ms, 0.50),
            "ms_p95": _percentile(judge_ms, 0.95),
        },
        "shadow": {
            "documents": len(shadow_metas),
            "by_status": dict(sorted(Counter(str(m.get("status")) for m in shadow_metas).items())),
            "latency_ms_p50": _percentile(latencies, 0.50),
            "latency_ms_p95": _percentile(latencies, 0.95),
            "input_tokens_total": sum(m["input_tokens"] for m in shadow_metas if isinstance(m.get("input_tokens"), int)),
            "pairs_answered": len(answered),
            "presence_agreement_at_0.5": _agreement_cells([(r[11] == 1, r[19]) for r in answered], (0.5,), "decisions", "llm")["0.5"],
            "both_relation": len(both_relation),
            "type_match": sum(1 for r in both_relation if r[20] is not None and r[20] == r[13]),
            "direction_match": sum(1 for r in both_relation if r[22] is not None and r[22] == r[14]),
        },
    }


def _top_k_pairs_numpy(
    ids: list[str],
    vectors: Any,
    *,
    k: int,
    floor: float,
    center: bool,
) -> dict[tuple[str, str], float]:
    import numpy as np

    matrix = np.asarray(vectors, dtype=np.float32)
    if center:
        matrix = matrix - matrix.mean(axis=0, keepdims=True)
    norms = np.linalg.norm(matrix, axis=1)
    norms[norms == 0] = 1.0
    matrix = matrix / norms[:, None]

    n = len(ids)
    k_eff = min(k, n - 1)
    pairs: dict[tuple[str, str], float] = {}
    for start in range(0, n, _PAIR_BLOCK_ROWS):
        stop = min(start + _PAIR_BLOCK_ROWS, n)
        sims = matrix[start:stop] @ matrix.T
        local = np.arange(stop - start)
        sims[local, start + local] = -np.inf
        top = np.argpartition(-sims, k_eff - 1, axis=1)[:, :k_eff]
        for r in range(stop - start):
            i = start + r
            for j in top[r]:
                score = float(sims[r, j])
                if score < floor:
                    continue
                key = (ids[i], ids[j]) if ids[i] < ids[j] else (ids[j], ids[i])
                if score > pairs.get(key, float("-inf")):
                    pairs[key] = score
    return pairs


def _top_k_pairs_python(
    ids: list[str],
    vectors: list[list[float]],
    *,
    k: int,
    floor: float,
    center: bool,
) -> dict[tuple[str, str], float]:
    dim = len(vectors[0])
    if center:
        mean = [sum(v[d] for v in vectors) / len(vectors) for d in range(dim)]
        vectors = [[x - m for x, m in zip(v, mean)] for v in vectors]
    unit: list[list[float]] = []
    for v in vectors:
        norm = sum(x * x for x in v) ** 0.5 or 1.0
        unit.append([x / norm for x in v])

    pairs: dict[tuple[str, str], float] = {}
    for i, vi in enumerate(unit):
        sims = (
            (sum(map(operator.mul, vi, vj)), j) for j, vj in enumerate(unit) if j != i
        )
        for score, j in heapq.nlargest(k, sims):
            if score < floor:
                continue
            key = (ids[i], ids[j]) if ids[i] < ids[j] else (ids[j], ids[i])
            if score > pairs.get(key, float("-inf")):
                pairs[key] = score
    return pairs


def _export_candidate_pairs(
    source_conn: sqlite3.Connection,
    export_conn: sqlite3.Connection,
    entity_ids: set[str],
    thresholds: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Offline nearest-neighbour candidate pairs from stored entity embeddings (no vectors exported)."""
    tables = {r[0] for r in source_conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    floor = thresholds["multihop"]
    pair_meta: dict[str, Any] = {
        "k": PAIR_NEIGHBORS,
        "floor": floor,
        "centering": thresholds["adaptive_center"],
        "scope": "stored entity embeddings, hash fallback excluded, majority dimension only",
    }
    if "embeddings" not in tables:
        return {"status": "missing"}, {**pair_meta, "status": "skipped", "reason": "embeddings table not found"}

    dims: Counter[int] = Counter()
    hash_fallback = 0
    # Keep raw float32 blobs: unpacking thousands of 768~3072-dim vectors into Python lists costs hundreds of MB
    groups: dict[int, list[tuple[str, bytes]]] = {}
    for row in source_conn.execute("SELECT owner_id, vector FROM embeddings"):
        owner_id = row["owner_id"]
        blob = row["vector"]
        if owner_id not in entity_ids or not blob:
            continue
        blob = bytes(blob[: len(blob) // 4 * 4])
        if not blob:
            continue
        dim = len(blob) // 4
        dims[dim] += 1
        if looks_like_hash_fallback(memoryview(blob).cast("f")):
            hash_fallback += 1
            continue
        groups.setdefault(dim, []).append((owner_id, blob))

    pair_dim = max(groups, key=lambda d: len(groups[d])) if groups else 0
    members = sorted(groups.get(pair_dim, []))
    embedding_meta = {
        "entities_exported": len(entity_ids),
        "with_embedding": sum(dims.values()),
        "dims": {str(d): c for d, c in sorted(dims.items())},
        "hash_fallback": hash_fallback,
        "pair_dim": pair_dim,
        "used_for_pairs": len(members),
        "excluded_other_dim": sum(len(v) for d, v in groups.items() if d != pair_dim),
    }

    n = len(members)
    if n < 2:
        return embedding_meta, {**pair_meta, "status": "skipped", "reason": "fewer than 2 usable embeddings"}
    if n > PAIR_ENTITY_LIMIT or n * pair_dim * 4 > PAIR_MATRIX_BYTES_LIMIT:
        return embedding_meta, {
            **pair_meta, "status": "skipped",
            "reason": f"{n} x {pair_dim} matrix exceeds limits ({PAIR_ENTITY_LIMIT} entities, "
                      f"{PAIR_MATRIX_BYTES_LIMIT} bytes)",
        }

    ids = [m[0] for m in members]
    started = time.perf_counter()
    try:
        import numpy as np
    except ImportError:
        np = None
    if np is not None:
        matrix = np.frombuffer(b"".join(m[1] for m in members), dtype=np.float32).reshape(n, pair_dim)
        pairs = _top_k_pairs_numpy(ids, matrix, k=PAIR_NEIGHBORS, floor=floor, center=pair_meta["centering"])
        backend = "numpy"
    elif n > PURE_PYTHON_PAIR_LIMIT:
        return embedding_meta, {
            **pair_meta, "status": "skipped",
            "reason": f"numpy unavailable and {n} entities exceed pure-Python limit {PURE_PYTHON_PAIR_LIMIT}",
        }
    else:
        vectors = [unpack_vector(m[1]) for m in members]
        pairs = _top_k_pairs_python(ids, vectors, k=PAIR_NEIGHBORS, floor=floor, center=pair_meta["centering"])
        backend = "python"
    elapsed_ms = int((time.perf_counter() - started) * 1000)

    rows = [
        (a, b, round(score, 6), _band(score, thresholds))
        for (a, b), score in sorted(pairs.items())
    ]
    export_conn.executemany("INSERT INTO review_candidate_pairs VALUES (?, ?, ?, ?)", rows)
    bands = Counter(r[3] for r in rows)
    return embedding_meta, {
        **pair_meta,
        "status": "ok",
        "backend": backend,
        "pairs": len(rows),
        "by_band": dict(sorted(bands.items())),
        "elapsed_ms": elapsed_ms,
    }


def _export_judge_calls(
    data_dir: Path | str | None,
    export_conn: sqlite3.Connection,
    document_ids: set[str],
) -> dict[str, Any]:
    """Copy System 2 judge call latency/size telemetry for exported documents only (theme isolation)."""
    tel_path = get_telemetry_db_path(data_dir)
    if not tel_path.is_file():
        return {"status": "missing"}
    conn = dbm.connect_existing(tel_path, readonly=True)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "provider_telemetry" not in tables:
            return {"status": "missing"}
        placeholders = ",".join("?" for _ in JUDGE_CALL_TYPES)
        rows: list[tuple[Any, ...]] = []
        unattributed: dict[str, list[tuple[int | None, int | None]]] = {}
        for r in conn.execute(
            "SELECT id, timestamp, document_id, provider, model, call_type, input_chars, duration_ms, status "
            f"FROM provider_telemetry WHERE call_type IN ({placeholders}) ORDER BY id",
            JUDGE_CALL_TYPES,
        ):
            if r["document_id"] in document_ids:
                rows.append((
                    r["id"], r["timestamp"], r["document_id"], r["provider"], r["model"],
                    r["call_type"], r["input_chars"], r["duration_ms"], r["status"],
                ))
            elif not r["document_id"] and r["status"] == "SUCCESS":
                unattributed.setdefault(r["call_type"], []).append((r["duration_ms"], r["input_chars"]))
    finally:
        conn.close()

    export_conn.executemany("INSERT INTO review_judge_calls VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    return {
        "status": "ok",
        "rows": len(rows),
        "by_call_type": dict(sorted(Counter(r[5] for r in rows).items())),
        "first_timestamp": min((r[1] for r in rows if r[1] is not None), default=None),
        "last_timestamp": max((r[1] for r in rows if r[1] is not None), default=None),
        # Calls without document_id cannot be attributed to this theme; only aggregates leave the server
        "unattributed_success": {
            call_type: _latency_aggregate(samples) for call_type, samples in sorted(unattributed.items())
        },
        "retention_note": "telemetry.db keeps roughly 30 days",
        "coverage_note": "no current provider writes telemetry rows; rows come only from earlier runs of the retired host CLI providers; the judge latency of every provider is in coverage.judge_latency_from_trace",
    }


def _percentile(values: list[Any], q: float) -> Any:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * q))]


def _latency_aggregate(samples: list[tuple[int | None, int | None]]) -> dict[str, Any]:
    durations = [d for d, _ in samples if d is not None]
    sizes = [s for _, s in samples if s is not None]
    return {
        "count": len(samples),
        "duration_ms_p50": _percentile(durations, 0.50),
        "duration_ms_p95": _percentile(durations, 0.95),
        "duration_ms_max": max(durations, default=None),
        "input_chars_p50": _percentile(sizes, 0.50),
        "input_chars_p95": _percentile(sizes, 0.95),
    }


def _guarded(section: str, fn: Any, *args: Any) -> Any:
    """Run one evidence section; a failure is recorded instead of aborting the graph bundle."""
    try:
        return fn(*args)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Graph bundle review section %s failed: %s", section, exc)
        return {"status": "error", "error": type(exc).__name__}


def decisions_shadow_enabled(source_conn: sqlite3.Connection) -> bool:
    from ..extract.decisions_shadow import read_enabled

    return read_enabled(source_conn)


def export_review_evidence(
    source_conn: sqlite3.Connection,
    export_conn: sqlite3.Connection,
    *,
    settings: Any,
    data_dir: Path | str | None,
    entity_ids: set[str],
    document_ids: set[str],
    now_epoch: float,
) -> dict[str, Any]:
    """Create review_* tables in the export database and return the manifest review summary."""
    export_conn.executescript(_REVIEW_SCHEMA)
    thresholds = review_thresholds(settings)

    decisions = _guarded("decisions", _export_decisions_and_heatmaps, source_conn, export_conn, document_ids, entity_ids)
    pairs_result = _guarded("candidate_pairs", _export_candidate_pairs, source_conn, export_conn, entity_ids, thresholds)
    if isinstance(pairs_result, tuple):
        embeddings, pairs = pairs_result
    else:
        embeddings, pairs = pairs_result, pairs_result
    judge_calls = _guarded("judge_calls", _export_judge_calls, data_dir, export_conn, document_ids)
    pair_review_meta = _guarded("pair_review", _export_pair_review, source_conn, export_conn, document_ids)
    alias_correction_meta = _guarded("alias_correction", _export_alias_correction, source_conn, export_conn, entity_ids, document_ids)

    shadow = decisions.pop("shadow", None) or {"status": decisions.get("status", "missing")}
    decisions_shadow = decisions.pop("decisions_shadow", None) or {"status": decisions.get("status", "missing")}
    relation_judge = decisions.pop("relation_judge", None) or {"status": decisions.get("status", "missing")}
    meta = {
        "review_schema_version": REVIEW_SCHEMA_VERSION,
        "generated_at": utc_text(now_epoch),
        "thresholds": thresholds,
        "pipeline": {**_pipeline_snapshot(settings), "decisions_shadow_enabled": decisions_shadow_enabled(source_conn)},
        "coverage": {"documents": len(document_ids), **decisions},
        "embeddings": embeddings,
        "candidate_pairs": pairs,
        "judge_calls": judge_calls,
        "shadow": shadow,
        "decisions_shadow": decisions_shadow,
        "relation_judge": relation_judge,
        "pair_review": pair_review_meta,
        "alias_correction": alias_correction_meta,
    }
    export_conn.executemany(
        "INSERT INTO review_meta (key, value) VALUES (?, ?)",
        [(key, json.dumps(value, ensure_ascii=False)) for key, value in meta.items()],
    )

    return {
        "schema_version": REVIEW_SCHEMA_VERSION,
        "decisions": decisions.get("decisions", 0),
        "decisions_with_candidates": decisions.get("decisions_with_candidates", 0),
        "heatmaps": decisions.get("heatmaps", 0),
        "candidate_pairs": pairs.get("pairs", 0),
        "candidate_pairs_status": pairs.get("status"),
        "judge_calls": judge_calls.get("rows", 0),
        "judge_calls_status": judge_calls.get("status"),
        "shadow_decisions": shadow.get("decisions_with_shadow", 0),
        "shadow_pairs_scored": shadow.get("pairs_scored", 0),
        "decisions_shadow_decisions": decisions_shadow.get("decisions_with_shadow", 0),
        "relation_judgements": relation_judge.get("judgements", 0),
        "pair_review_items": (pair_review_meta.get("items") or {}).get("total", 0) if isinstance(pair_review_meta.get("items"), dict) else 0,
        "alias_correction_cases": int(alias_correction_meta.get("cases", 0) or 0),
    }


def _export_pair_review(
    source_conn: sqlite3.Connection,
    export_conn: sqlite3.Connection,
    document_ids: set[str],
) -> dict[str, Any]:
    from ..store import pair_review

    tables = {r[0] for r in source_conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "pair_review_items" not in tables:
        return {"status": "missing"}
    cols = ", ".join(_PAIR_ITEM_COLUMNS)
    items = [tuple(r) for r in source_conn.execute(f"SELECT {cols} FROM pair_review_items ORDER BY id") if r[2] in document_ids]
    item_ids = [int(r[0]) for r in items]
    verdicts: list[tuple[Any, ...]] = []
    if item_ids:
        verdicts = [tuple(r) for r in source_conn.execute(
            f"SELECT item_id, account_id, verdict, blind, rule_version, created_at, updated_at FROM pair_review_verdicts "
            f"WHERE item_id IN ({','.join('?' for _ in item_ids)}) ORDER BY item_id, created_at",
            item_ids,
        )]
    contributors: dict[int, int] = {}
    pseudonymous = [(v[0], contributors.setdefault(int(v[1]), len(contributors) + 1), *v[2:]) for v in verdicts]
    marks = ", ".join("?" for _ in _PAIR_ITEM_COLUMNS)
    export_conn.executemany(f"INSERT INTO review_pair_items ({cols}) VALUES ({marks})", items)
    export_conn.executemany("INSERT INTO review_pair_verdicts VALUES (?, ?, ?, ?, ?, ?, ?)", pseudonymous)

    mem = sqlite3.connect(":memory:")
    mem.row_factory = sqlite3.Row
    try:
        mem.execute(f"CREATE TABLE pair_review_items ({', '.join(_PAIR_ITEM_COLUMNS)})")
        mem.execute("CREATE TABLE pair_review_verdicts (item_id, account_id, verdict, note, blind, rule_version, created_at, updated_at)")
        mem.executemany(f"INSERT INTO pair_review_items VALUES ({marks})", items)
        mem.executemany("INSERT INTO pair_review_verdicts VALUES (?, ?, ?, NULL, ?, ?, ?, ?)", pseudonymous)
        result = pair_review.report(mem)
    finally:
        mem.close()
    return {"status": "ok", **result}


_AC_CASE_COLUMNS = ("id", "kb_id", "entity_id", "alias", "norm_alias", "alias_present", "case_class", "other_ids", "snapshot", "evidence", "detector_version", "rule_version", "status", "proposal", "created_at", "updated_at")
_AC_QUERY_COLUMNS = ("id", "case_id", "sweep_id", "engine", "model", "status", "answers", "input_tokens", "latency_ms", "asked_at")
_AC_ACTION_COLUMNS = ("id", "case_id", "kb_id", "action", "entity_id", "target_entity_id", "alias", '"before"', '"after"', "actor", "applied_at", "rolled_back_at", "rolled_back_by")


def _evidence_without_text(text: Any, document_ids: set[str]) -> str | None:
    """The evidence of a case without the text windows: the bundle has no raw text of a document. Each document keeps its ID, its title, the extracted entity, and the count of its windows. A document that is not in the bundle (for a shared knowledge base: not visible) is not in the evidence."""
    if text is None:
        return None
    try:
        items = json.loads(text)
    except (TypeError, ValueError):
        return None
    if not isinstance(items, list):
        return None
    out = [
        {"document_id": e.get("document_id"), "title": e.get("title"), "extracted": e.get("extracted"), "windows": len(e.get("windows") or [])}
        for e in items if isinstance(e, dict) and str(e.get("document_id")) in document_ids
    ]
    return json.dumps(out, ensure_ascii=False, sort_keys=True)


def _other_ids_in_bundle(text: Any, entity_ids: set[str]) -> str | None:
    """The other entities (Y) of a case that are in the bundle."""
    try:
        items = json.loads(text) if text is not None else None
    except (TypeError, ValueError):
        return None
    if not isinstance(items, list):
        return None
    return json.dumps([e for e in items if str(e) in entity_ids], ensure_ascii=False)


def _action_side_in_bundle(text: Any, entity_ids: set[str], document_ids: set[str]) -> str | None:
    """The ``before`` or ``after`` of an action without the entities that are not in the bundle: each map keyed by entity ID keeps only bundle entities, and each list of sources keeps only bundle documents."""
    try:
        side = json.loads(text) if text is not None else None
    except (TypeError, ValueError):
        return None
    if not isinstance(side, dict):
        return None
    out: dict[str, Any] = {}
    for key, value in side.items():
        if isinstance(value, dict):
            kept = {k: v for k, v in value.items() if k in entity_ids}
            if key == "sources":
                kept = {k: [d for d in v if d in document_ids] if isinstance(v, list) else v for k, v in kept.items()}
            out[key] = kept
        else:
            out[key] = value
    return json.dumps(out, ensure_ascii=False)


def _snapshot_in_bundle(text: Any, entity_ids: set[str]) -> str | None:
    """The snapshot of a case without the other entities (Y) that are not in the bundle: their entries in ``others``, ``other_keys``, and ``fingerprint`` go."""
    try:
        snapshot = json.loads(text) if text is not None else None
    except (TypeError, ValueError):
        return None
    if not isinstance(snapshot, dict):
        return None
    keys = snapshot.get("other_keys")
    if isinstance(keys, dict):
        gone = {k for k, eid in keys.items() if str(eid) not in entity_ids}
        snapshot["other_keys"] = {k: eid for k, eid in keys.items() if k not in gone}
        if isinstance(snapshot.get("others"), dict):
            snapshot["others"] = {k: v for k, v in snapshot["others"].items() if k not in gone}
    elif isinstance(snapshot.get("others"), dict):
        # Without the key map, no entry of ``others`` can be checked.
        snapshot["others"] = {}
    if isinstance(snapshot.get("fingerprint"), dict):
        snapshot["fingerprint"] = {eid: v for eid, v in snapshot["fingerprint"].items() if str(eid) in entity_ids}
    return json.dumps(snapshot, ensure_ascii=False, sort_keys=True)


def _export_alias_correction(
    source_conn: sqlite3.Connection,
    export_conn: sqlite3.Connection,
    entity_ids: set[str],
    document_ids: set[str],
) -> dict[str, Any]:
    """The cases of the alias correction whose holder entity is in the bundle (ALIAS_CORRECTION_DESIGN.md Section 12.1), with their queries, their actions, and their verdicts without account and note. An account in an actor becomes ``contributor:<n>``, with the numbers of the verdicts.

    The rule of the other review tables applies: the evidence keeps only the documents of the bundle, and ``other_ids`` and the snapshot keep only the entities of the bundle (for a shared knowledge base, ``graph_bundle._shared_kb_scope`` gives the visible content)."""
    tables = {r[0] for r in source_conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "alias_correction_cases" not in tables:
        return {"status": "missing"}
    case_cols = ", ".join(_AC_CASE_COLUMNS)
    cases = [list(r) for r in source_conn.execute(f"SELECT {case_cols} FROM alias_correction_cases ORDER BY id") if r[2] in entity_ids]
    for row in cases:
        row[7] = _other_ids_in_bundle(row[7], entity_ids)
        row[8] = _snapshot_in_bundle(row[8], entity_ids)
        row[9] = _evidence_without_text(row[9], document_ids)
    case_ids = [int(r[0]) for r in cases]
    marks = ",".join("?" for _ in case_ids)
    queries: list[tuple[Any, ...]] = []
    actions: list[list[Any]] = []
    verdicts: list[tuple[Any, ...]] = []
    if case_ids:
        queries = [tuple(r) for r in source_conn.execute(f"SELECT {', '.join(_AC_QUERY_COLUMNS)} FROM alias_correction_queries WHERE case_id IN ({marks}) ORDER BY id", case_ids)]
        actions = [list(r) for r in source_conn.execute(f"SELECT {', '.join(_AC_ACTION_COLUMNS)} FROM alias_correction_actions WHERE case_id IN ({marks}) ORDER BY id", case_ids)]
        verdicts = [tuple(r) for r in source_conn.execute(
            f"SELECT case_id, account_id, verdict, action, target_entity_id, created_at, updated_at FROM alias_correction_verdicts WHERE case_id IN ({marks}) ORDER BY case_id, created_at",
            case_ids,
        )]
    contributors: dict[int, int] = {}
    pseudonymous = [(v[0], contributors.setdefault(int(v[1]), len(contributors) + 1), v[2], v[3], v[4] if v[4] in entity_ids else None, v[5], v[6]) for v in verdicts]

    def _actor(value: Any) -> Any:
        if isinstance(value, str) and value.startswith("account:") and value[8:].isdigit():
            return f"contributor:{contributors.setdefault(int(value[8:]), len(contributors) + 1)}"
        return value

    for row in actions:
        if row[5] is not None and row[5] not in entity_ids:
            row[5] = None
        row[7] = _action_side_in_bundle(row[7], entity_ids, document_ids)
        row[8] = _action_side_in_bundle(row[8], entity_ids, document_ids)
        row[9] = _actor(row[9])
        row[12] = _actor(row[12])
    export_conn.executemany(f"INSERT INTO review_alias_correction_cases VALUES ({', '.join('?' for _ in _AC_CASE_COLUMNS)})", cases)
    export_conn.executemany(f"INSERT INTO review_alias_correction_queries VALUES ({', '.join('?' for _ in _AC_QUERY_COLUMNS)})", queries)
    export_conn.executemany(f"INSERT INTO review_alias_correction_actions VALUES ({', '.join('?' for _ in _AC_ACTION_COLUMNS)})", actions)
    export_conn.executemany("INSERT INTO review_alias_correction_verdicts VALUES (?, ?, ?, ?, ?, ?, ?)", pseudonymous)
    return {"status": "ok", "cases": len(cases), "queries": len(queries), "actions": len(actions), "verdicts": len(pseudonymous), "by_status": dict(sorted(Counter(str(r[12]) for r in cases).items()))}


def count_review_tables(conn: sqlite3.Connection) -> dict[str, int]:
    """Row counts of review_* tables present in a bundle database (empty for format v1 bundles)."""
    present = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'review_%'")
    }
    return {
        name: conn.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
        for name in REVIEW_TABLES
        if name in present
    }
