"""Pure-Python TBox rule error types, report models, and deterministic graph/rule helpers (Phase 2)."""

from __future__ import annotations

import hashlib
import json
from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any


class TBoxValidationError(ValueError):
    """Structured TBox validation error carrying HTTP status code and stable error code."""

    def __init__(self, message: str, *, code: str, status_code: int = 422, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = int(status_code)
        self.details = dict(details or {})

    def to_details(self) -> dict[str, Any]:
        return {"code": self.code, **self.details}


class TBoxDomainViolationError(TBoxValidationError):
    """Raised when an edge violates TBox domain_types or range_types."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, code="tbox_domain_violation", status_code=422, details=details)


class TBoxCycleDetectedError(TBoxValidationError):
    """Raised when adding an edge would introduce a cycle in an acyclic relation family."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, code="tbox_cycle_detected", status_code=422, details=details)


class TBoxSelfLoopError(TBoxValidationError):
    """Raised when adding a self-loop on a non-acyclic relation."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, code="relation_self_loop", status_code=422, details=details)


class TBoxDisjointRelationError(TBoxValidationError):
    """Raised when an edge conflicts with a disjoint relation on the same ordered endpoints in the same payload."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, code="tbox_disjoint_relation", status_code=422, details=details)


@dataclass(frozen=True)
class EdgeValidationResult:
    ok: bool
    provisional: bool
    canonical_type: str
    valid_from: str | None
    valid_to: str | None


@dataclass(frozen=True)
class ContradictionRecord:
    group_id: str
    kind: str
    proposition_ids: tuple[str, ...]
    reason: str
    category: str = "conflict"
    severity: str = "high"
    title: str = ""
    resolution_hint: str = ""
    witness: dict[str, Any] = field(default_factory=dict)
    members: tuple[tuple[str, str, int], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "group_id": self.group_id,
            "category": self.category,
            "kind": self.kind,
            "severity": self.severity,
            "title": self.title or self.kind,
            "reason": self.reason,
            "resolution_hint": self.resolution_hint,
            "witness": dict(self.witness),
            "proposition_ids": list(self.proposition_ids),
            "proposition_count": len(self.proposition_ids),
        }


@dataclass
class KBReconcileReport:
    kb_id: int
    kb_number: str | None = None
    kb_label: str = ""
    dry_run: bool = True
    max_hops: int = 2
    backfilled_propositions: int = 0
    legacy_migrated: int = 0
    entities_merged: int = 0
    symmetry_added: int = 0
    transitive_added: int = 0
    contradictions_found: int = 0
    propositions_tagged: int = 0
    conflicts_cleared: int = 0
    contradiction_groups: list[dict[str, Any]] = field(default_factory=list)
    sample_inferences: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ReconcileSummary:
    dry_run: bool
    applied: bool
    max_hops: int
    kbs_scanned: int
    backfilled_propositions: int
    symmetry_added: int
    transitive_added: int
    contradictions_found: int
    propositions_tagged: int
    conflicts_cleared: int
    legacy_migrated: int = 0
    entities_merged: int = 0
    per_kb: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def safe_sources_list(raw: object) -> list[str]:
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = []
        items = parsed if isinstance(parsed, list) else []
    else:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        if isinstance(item, str):
            s = item.strip()
            if s and s not in seen:
                seen.add(s)
                out.append(s)
    return out


def safe_props_dict(raw: object) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except ValueError:
            return {}
        return dict(parsed) if isinstance(parsed, dict) else {}
    return {}


def find_cycle_in_adjacency(source_id: str, target_id: str, adj: dict[str, list[str]]) -> list[str] | None:
    """Return a cycle node list [source_id, target_id, ..., source_id] when target_id can reach source_id in adj."""
    if not source_id or not target_id:
        return None
    if source_id == target_id:
        return [source_id, target_id]
    parent: dict[str, str | None] = {target_id: None}
    queue: deque[str] = deque([target_id])
    while queue:
        cur = queue.popleft()
        for nxt in adj.get(cur, ()):
            if nxt == source_id:
                path_rev = [source_id]
                trace: str | None = cur
                while trace is not None:
                    path_rev.append(trace)
                    trace = parent[trace]
                path_rev.reverse()
                return [source_id, *path_rev]
            if nxt not in parent:
                parent[nxt] = cur
                queue.append(nxt)
    return None


def tarjan_sccs(nodes: Sequence[str], adj: dict[str, list[str]]) -> list[list[str]]:
    """Compute strongly connected components iteratively without recursion-depth limits."""
    index_counter = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    sccs: list[list[str]] = []

    for start in nodes:
        if start in indices:
            continue
        call_stack: list[tuple[str, int]] = [(start, 0)]
        indices[start] = lowlink[start] = index_counter
        index_counter += 1
        stack.append(start)
        on_stack.add(start)

        while call_stack:
            v, nb_idx = call_stack[-1]
            neighbors = adj.get(v, [])
            if nb_idx < len(neighbors):
                call_stack[-1] = (v, nb_idx + 1)
                w = neighbors[nb_idx]
                if w not in indices:
                    indices[w] = lowlink[w] = index_counter
                    index_counter += 1
                    stack.append(w)
                    on_stack.add(w)
                    call_stack.append((w, 0))
                elif w in on_stack:
                    lowlink[v] = min(lowlink[v], indices[w])
            else:
                call_stack.pop()
                if call_stack:
                    parent_v = call_stack[-1][0]
                    lowlink[parent_v] = min(lowlink[parent_v], lowlink[v])
                if lowlink[v] == indices[v]:
                    comp: list[str] = []
                    while True:
                        w = stack.pop()
                        on_stack.remove(w)
                        comp.append(w)
                        if w == v:
                            break
                    sccs.append(comp)
    return sccs


def is_symmetry_satisfied_in_rows(rows: Sequence[dict[str, Any]], *, target_id: str, rev_type: str, source_id: str, norm_vf: str | None, norm_vt: str | None, conf: float, req_sources: Sequence[str], rel_sources: Sequence[str] | None) -> bool:
    for p in rows:
        if p["subject_entity_id"] != target_id or p["predicate"] != rev_type or p["object_entity_id"] != source_id:
            continue
        p_vf, p_vt = p["valid_from"], p["valid_to"]
        if p["origin"] in ("asserted", "cross_linked"):
            if (p_vf == norm_vf and p_vt == norm_vt) or (p_vf is None and p_vt is None):
                return True
        elif p["origin"] == "rule_inferred" and p_vf == norm_vf and p_vt == norm_vt:
            if float(p["confidence"]) >= conf:
                if not req_sources:
                    return True
                if rel_sources is not None and all(s in rel_sources for s in req_sources):
                    return True
    return False


def summary_worldview(values: Iterable[object]) -> str | None:
    """Return the summary of the worldviews of several statements (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md U7): ``'real'`` when one value is ``'real'``; else ``'fictional'`` when one value is ``'fictional'``; else ``None`` (not judged)."""
    summary: str | None = None
    for value in values:
        if value == "real":
            return "real"
        if value == "fictional":
            summary = "fictional"
    return summary


def transitive_worldview(premises: Iterable[object]) -> str | None:
    """Return the worldview of a transitive proposition from the worldviews of its premises (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 8): ``'fictional'`` when one premise is ``'fictional'``; else ``None`` (not judged) when one premise is not judged or when there is no premise; else ``'real'``."""
    count = 0
    unjudged = False
    for value in premises:
        count += 1
        if value == "fictional":
            return "fictional"
        if value != "real":
            unjudged = True
    return None if unjudged or count == 0 else "real"


def deterministic_contradiction_group_id(proposition_ids: Sequence[str]) -> str:
    sorted_ids = tuple(sorted(str(pid) for pid in proposition_ids))
    return "contra_" + hashlib.sha256("\x1f".join(sorted_ids).encode("utf-8")).hexdigest()[:16]


def deterministic_schema_mismatch_group_id(predicate: str, source_type: str, target_type: str, reason_code: str, *, kb_id: int) -> str:
    key = (str(int(kb_id)), str(predicate), str(source_type), str(target_type), str(reason_code))
    return "schema_" + hashlib.sha256("\x1f".join(key).encode("utf-8")).hexdigest()[:16]


def canonical_cycle_nodes(cycle_nodes: Sequence[str]) -> tuple[str, ...]:
    """Rotate a closed cycle [a, b, c, a] so the smallest node ID comes first."""
    ring = list(cycle_nodes[:-1]) if (len(cycle_nodes) >= 2 and cycle_nodes[0] == cycle_nodes[-1]) else list(cycle_nodes)
    if not ring:
        return ()
    min_pos = min(range(len(ring)), key=lambda i: ring[i])
    rotated = ring[min_pos:] + ring[:min_pos]
    return (*rotated, rotated[0])


def extract_minimal_witness_cycles(
    edges_by_pair: dict[tuple[str, str], str],
    *,
    max_cycle_edges: int = 8,
    max_cycles: int = 12,
) -> list[tuple[list[str], list[str]]]:
    """Extract deduplicated minimal directed witness cycles (nodes, prop_ids) via BFS shortest return path per edge."""
    if not edges_by_pair or max_cycle_edges < 2 or max_cycles <= 0:
        return []
    adj: dict[str, list[str]] = {}
    for u, v in sorted(edges_by_pair):
        adj.setdefault(u, []).append(v)

    seen_cycles: set[tuple[str, ...]] = set()
    witnesses: list[tuple[list[str], list[str]]] = []
    for u, v in sorted(edges_by_pair):
        if u == v:
            continue
        parent: dict[str, str | None] = {v: None}
        depth: dict[str, int] = {v: 1}
        queue: deque[str] = deque([v])
        found_path: list[str] | None = None
        while queue:
            cur = queue.popleft()
            cur_depth = depth[cur]
            if cur_depth >= max_cycle_edges:
                continue
            for nxt in adj.get(cur, ()):
                if nxt == u:
                    rev = [u]
                    trace: str | None = cur
                    while trace is not None:
                        rev.append(trace)
                        trace = parent[trace]
                    rev.reverse()
                    found_path = [u, *rev]
                    break
                if nxt not in parent:
                    parent[nxt] = cur
                    depth[nxt] = cur_depth + 1
                    queue.append(nxt)
            if found_path is not None:
                break
        if found_path is None:
            continue
        canon = canonical_cycle_nodes(found_path)
        if not canon or canon in seen_cycles:
            continue
        seen_cycles.add(canon)
        edge_ids = [edges_by_pair[(canon[i], canon[i + 1])] for i in range(len(canon) - 1)]
        witnesses.append((list(canon), edge_ids))
        if len(witnesses) >= max_cycles:
            break

    witnesses.sort(key=lambda item: (len(item[1]), tuple(item[0])))
    return witnesses


def schema_mismatch_guidance(predicate: str, source_type: str, target_type: str, reason_code: str) -> tuple[str | None, str]:
    """Return (suggested_relation, resolution_hint) for a disjoint_domain_range pattern."""
    pred = str(predicate)
    src = str(source_type)
    tgt = str(target_type)
    if pred == "part_of" and src == "Person" and tgt == "Org":
        return "member_of", "Use member_of instead of part_of for Person -> Org relations."
    if pred == "part_of" and src == "Person" and tgt in ("Tool", "Framework", "Model", "Repo", "SoftwareArtifact"):
        return "authored_by", "Review whether Person -> software should be authored_by or uses instead of part_of."
    if pred == "part_of" and src == "Person":
        return "member_of", "part_of excludes Person; verify the entity type or use member_of, authored_by, or uses."
    if pred == "located_in" and tgt == "Org":
        return "member_of", "located_in expects a Place target; use member_of for Org affiliation or link to a Place entity."
    if pred == "located_in" and tgt != "Place":
        return None, f"located_in expects a Place target, not {tgt}; verify the target entity type or relation."
    if pred == "member_of" and src not in ("Person", "Org"):
        return "part_of", f"member_of expects Person or Org as source, not {src}; consider part_of or related_to."
    if pred == "member_of" and tgt != "Org":
        return "part_of", f"member_of expects Org as target, not {tgt}; consider part_of or related_to."
    if pred == "authored_by" and tgt not in ("Person", "Org"):
        return "derived_from", f"authored_by expects Person or Org as target, not {tgt}; consider derived_from or implements."
    if pred == "derived_from" and src == "Person":
        return "related_to", "If this Person entity was refined from Concept, verify whether the subject should be a Work or Concept."
    if pred == "implements" and src == "Person":
        return "authored_by", "implements expects a SoftwareArtifact, Org, Concept, or PhysicalObject source; consider authored_by."
    if reason_code == "domain_violation":
        return None, f"Source type {src} is outside the domain of {pred}; verify the entity type or choose a fitting relation."
    return None, f"Target type {tgt} is outside the range of {pred}; verify the entity type or choose a fitting relation."


def compute_transitive_decay(confidences: Sequence[float], hops: int, decay_factor: float = 0.85) -> float:
    if not confidences:
        return 0.0
    base = min(float(c) for c in confidences)
    exponent = max(0, int(hops) - 1)
    return round(base * (float(decay_factor) ** exponent), 4)


_safe_sources_list = safe_sources_list
_safe_props_dict = safe_props_dict
_tarjan_sccs = tarjan_sccs
_is_symmetry_satisfied_in_rows = is_symmetry_satisfied_in_rows
