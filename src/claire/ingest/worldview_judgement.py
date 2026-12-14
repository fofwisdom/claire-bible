"""Worldview judgement of documents that are not judged (docs/design/KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 14).

A document of a personal knowledge base that was ingested before `extract-v15` has a stored extraction without a worldview, and graph rows without a worldview. The judgement sends the summary and the not-judged units of the latest extraction to the provider in one call (``Provider.judge_worldview``), stores a new ``extractions`` row with the judged content (``prompt_version = "worldview-judge-v1"``), and writes the judgement to the graph rows of the document in one transaction:

- ``entities.worldview`` of the entity that each extraction entity became (rule U8: an entity that has a worldview keeps it);
- ``proposition_evidence.worldview`` of the evidence rows of the document: the observation propositions of the entity with the same text, and the relation propositions with the same subject, predicate, and object (rule U6);
- the summaries of the propositions and the relations (rule U7), the symmetric mirrors (Section 8), the contradiction tags, and the bridges (``layer_bridges.on_worldview_changed``).

The text of a unit never changes. A unit that the answer does not judge, or that the answer judges two times, stays not judged and is reported: there is no default worldview (rule U10). A unit of the extraction whose graph row the store does not find from its records is reported and not guessed.

Only the API path judges (the server calls its provider). The server never starts a judgement by itself: an action of the owner of the personal knowledge base starts it (API, CLI).
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from ..accounts.provider_policy import ProviderPolicyError
from ..collaboration import worldview as worldview_mod
from ..collaboration.worldview import Worldview
from ..extract.decision import get_resolution_log_from_meta
from ..extract.prompts import WORLDVIEW_JUDGE_PROMPT_VERSION
from ..extract.provider import (
    EntityWorldviewAnswer,
    RelationWorldviewAnswer,
    WorldviewJudgementEntity,
    WorldviewJudgementError,
    WorldviewJudgementRelation,
    WorldviewJudgementRequest,
    telemetry_document_scope,
)
from ..ontology import tbox
from ..ontology.base import normalize_name
from ..ontology.registry import classify_relation_type
from ..store import db as dbm
from ..store import inference as tbox_inference
from ..store import layer_bridges

log = logging.getLogger("claire.worldview_judgement")

_WORLDVIEWS: tuple[Worldview, ...] = ("real", "fictional")

# The status of the judgement of one document.
STATUS_JUDGED = "judged"  # The provider judged each not-judged unit.
STATUS_PARTLY_JUDGED = "partly_judged"  # The provider judged some units; the others stay not judged (``not_judged``).
STATUS_ALREADY_JUDGED = "already_judged"  # The latest extraction is judged, and the graph rows of the document have its judgement: no provider call, no change.
STATUS_GRAPH_UPDATED = "graph_updated"  # The latest extraction is judged; graph rows that were not judged got its judgement. No provider call.
STATUS_NOT_EXTRACTED = "not_extracted"  # The document has no stored extraction, or waits for an agent client. A regeneration makes an extraction.
STATUS_EXTRACTION_UNREADABLE = "extraction_unreadable"  # The stored extraction is not a JSON object with lists of entity and relation objects. A regeneration replaces it.
STATUS_CHANGED = "changed"  # A new extraction of the document came during the provider call: nothing is stored. A new run judges the new extraction.
STATUS_FAILED = "failed"  # The provider call or the answer failed: nothing is stored (``error``).
STATUSES: tuple[str, ...] = (STATUS_JUDGED, STATUS_PARTLY_JUDGED, STATUS_ALREADY_JUDGED, STATUS_GRAPH_UPDATED, STATUS_NOT_EXTRACTED, STATUS_EXTRACTION_UNREADABLE, STATUS_CHANGED, STATUS_FAILED)

REFUSAL_SHARED_KB = "worldview_judgement_personal_only"


class WorldviewJudgementRefused(Exception):
    """The judgement does not run for this knowledge base. ``code`` is ``worldview_judgement_personal_only``: a shared knowledge base has a knowledge type, and its units take it (rule U9)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class DocumentJudgementResult:
    """The result of the judgement of one document. The lists name units as ``entities[<index>]`` or ``relations[<index>]`` (the index in the stored extraction), with a reason."""

    document_id: str
    status: str = STATUS_FAILED
    based_on_extraction_id: int | None = None
    extraction_id: int | None = None
    provider: str | None = None
    model: str | None = None
    entities_judged: int = 0
    relations_judged: int = 0
    fictional_statements: int = 0
    entities_written: int = 0
    evidence_rows_written: int = 0
    not_judged: list[str] = field(default_factory=list)
    unmapped: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    mixed_entity_ids: list[str] = field(default_factory=list)
    bridges_rejected: int = 0
    bridges_unjudged: int = 0
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class JudgementRun:
    """The result of a judgement run over documents of one personal knowledge base. ``cancelled`` is True when a cancel request stopped the run; ``stopped_reason`` is the code of a provider policy error that stopped it (for example a budget limit)."""

    kb_id: int
    documents: list[DocumentJudgementResult] = field(default_factory=list)
    cancelled: bool = False
    stopped_reason: str | None = None
    stop_error: ProviderPolicyError | None = None

    def counts(self) -> dict[str, int]:
        out = {status: 0 for status in STATUSES}
        for item in self.documents:
            out[item.status] = out.get(item.status, 0) + 1
        return out

    def to_dict(self) -> dict[str, Any]:
        return {"kb_id": self.kb_id, "documents": [d.to_dict() for d in self.documents], "counts": self.counts(), "cancelled": self.cancelled, "stopped_reason": self.stopped_reason}


def require_personal_kb(conn: sqlite3.Connection, kb_id: int) -> None:
    """Raise ``WorldviewJudgementRefused`` when the knowledge base is not personal, and ``LookupError`` when it does not exist."""
    row = conn.execute("SELECT is_personal FROM knowledge_bases WHERE id=?", (int(kb_id),)).fetchone()
    if row is None:
        raise LookupError(f"knowledge base {kb_id} not found")
    if int(row[0] or 0) != 1:
        raise WorldviewJudgementRefused(REFUSAL_SHARED_KB, "The worldview judgement is only for a personal knowledge base: the units of a shared knowledge base take its knowledge type.")


def _read_content(raw: Any) -> dict[str, Any] | None:
    """The stored extraction as a dict, or None when it is not a JSON object whose ``entities`` and ``relations`` are lists of objects with the fields that the judgement reads."""
    text = str(raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?", "", text).strip().rstrip("`").strip()
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    for key in ("entities", "relations"):
        items = data.get(key, [])
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            return None
    for entity in data.get("entities", []):
        for key in ("observations", "fictional_observations"):
            values = entity.get(key, [])
            if values is None:
                continue
            if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
                return None
    return data


def _worldview_of(unit: Mapping[str, Any]) -> Worldview | None:
    value = unit.get("worldview")
    return value if value in _WORLDVIEWS else None


def _texts(values: Any) -> list[str]:
    return [v for v in values if isinstance(v, str)] if isinstance(values, list) else []


def _stripped_unique(values: Sequence[str]) -> list[str]:
    # The normalization of the store (`extraction_store._stripped_unique`): strip, drop empty items, keep the first of equal items.
    return list(dict.fromkeys(v.strip() for v in values if v.strip()))


def is_fully_judged(content: Mapping[str, Any]) -> bool:
    """True when each entity and each relation of the extraction content has a worldview."""
    return all(_worldview_of(e) is not None for e in content.get("entities", [])) and all(_worldview_of(r) is not None for r in content.get("relations", []))


def _build_context_windows(raw_text: str, entities: Sequence[WorldviewJudgementEntity], *, max_total_chars: int = 1600) -> list[str]:
    """Extract bounded document context windows (head + entity-match excerpts), capped at ``max_total_chars`` total."""
    text = raw_text.strip()
    if not text or max_total_chars <= 0:
        return []
    head_len = min(len(text), 600, max_total_chars)
    windows: list[str] = [text[:head_len]]
    used = head_len
    covered_ranges: list[tuple[int, int]] = [(0, head_len)]
    lowered = text.casefold()
    for entity in entities:
        if used >= max_total_chars:
            break
        name = entity.name.strip()
        if len(name) < 2:
            continue
        pos = lowered.find(name.casefold(), head_len)
        if pos < 0:
            continue
        if any(start <= pos < end for start, end in covered_ranges):
            continue
        win_start = max(head_len, pos - 120)
        win_end = min(len(text), pos + len(name) + 180)
        remaining = max_total_chars - used
        if win_end - win_start > remaining:
            win_end = win_start + remaining
        snippet = text[win_start:win_end].strip()
        if not snippet:
            continue
        windows.append(snippet)
        used += len(snippet)
        covered_ranges.append((win_start, win_end))
    return windows


def build_request(
    content: Mapping[str, Any],
    *,
    title: str = "",
    source_url: str = "",
    raw_text: str = "",
    context_windows: Sequence[str] | None = None,
) -> WorldviewJudgementRequest:
    """The input of the provider: the summary, optional document context, and the units of the extraction that have no worldview, each with its index in the extraction."""
    entities = [
        WorldviewJudgementEntity(index=i, name=str(e.get("name") or ""), type=str(e.get("type") or ""), observations=_texts(e.get("observations")))
        for i, e in enumerate(content.get("entities", []))
        if _worldview_of(e) is None
    ]
    relations = [
        WorldviewJudgementRelation(index=j, source=str(r.get("source") or ""), target=str(r.get("target") or ""), type=str(r.get("type") or ""))
        for j, r in enumerate(content.get("relations", []))
        if _worldview_of(r) is None
    ]
    windows = [str(w) for w in context_windows if isinstance(w, str) and w.strip()] if context_windows is not None else _build_context_windows(raw_text, entities)
    return WorldviewJudgementRequest(
        summary=str(content.get("summary") or ""),
        title=str(title or "").strip(),
        source_url=str(source_url or "").strip(),
        context_windows=windows,
        entities=entities,
        relations=relations,
    )


def _single_answers(answers: Sequence[Any], asked: Mapping[int, Any], kind: str, not_judged: list[str]) -> dict[int, Any]:
    """Keep the answers for the asked indexes that come exactly once. An index that the answer does not give, or gives more than once, stays not judged; an answer for an index that was not asked is reported and ignored."""
    by_index: dict[int, list[Any]] = {}
    for answer in answers:
        if answer.index not in asked:
            not_judged.append(f"{kind}[{answer.index}]: the answer names an index that was not asked")
            continue
        by_index.setdefault(answer.index, []).append(answer)
    out: dict[int, Any] = {}
    for index in asked:
        found = by_index.get(index, [])
        if not found:
            not_judged.append(f"{kind}[{index}]: no answer")
        elif len(found) > 1:
            not_judged.append(f"{kind}[{index}]: more than one answer")
        else:
            out[index] = found[0]
    return out


def apply_answers(content: Mapping[str, Any], entity_answers: Mapping[int, EntityWorldviewAnswer], relation_answers: Mapping[int, RelationWorldviewAnswer], not_judged: list[str]) -> tuple[dict[str, Any], int, int, int]:
    """Return the judged content and the counts (entities judged, relations judged, fictional statements).

    A judged entity gets ``worldview``, and its ``observations`` split into ``observations`` (real) and ``fictional_observations``; a statement that the entity has in ``fictional_observations`` already stays there. A judged relation gets ``worldview``. No text changes, and the other keys of the content stay. An entity answer with an observation index that the entity does not have leaves the entity not judged.
    """
    judged = json.loads(json.dumps(content, ensure_ascii=False))
    entities_judged = relations_judged = fictional_statements = 0
    for index, answer in entity_answers.items():
        entity = judged["entities"][index]
        observations = _texts(entity.get("observations"))
        fictional_indexes = set(answer.fictional_observation_indexes)
        bad = sorted(i for i in fictional_indexes if not 0 <= i < len(observations))
        if bad:
            not_judged.append(f"entities[{index}]: the answer names observation indexes that the entity does not have: {bad}")
            continue
        entity["worldview"] = answer.worldview
        entity["observations"] = [text for i, text in enumerate(observations) if i not in fictional_indexes]
        entity["fictional_observations"] = [*_texts(entity.get("fictional_observations")), *(text for i, text in enumerate(observations) if i in fictional_indexes)]
        entities_judged += 1
        fictional_statements += len(fictional_indexes)
    for index, answer in relation_answers.items():
        judged["relations"][index]["worldview"] = answer.worldview
        relations_judged += 1
    return judged, entities_judged, relations_judged, fictional_statements


# --- the graph rows of the units ---------------------------------------------------------------


def _document_meta(conn: sqlite3.Connection, kb_id: int, document_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT meta FROM documents WHERE id=? AND kb_id=?", (document_id, int(kb_id))).fetchone()
    if row is None or not row[0]:
        return {}
    try:
        meta = json.loads(row[0]) if isinstance(row[0], str) else {}
    except ValueError:
        return {}
    return meta if isinstance(meta, dict) else {}


def _observation_subjects(conn: sqlite3.Connection, kb_id: int, document_id: str, text: str) -> set[str]:
    rows = conn.execute(
        "SELECT DISTINCT p.subject_entity_id FROM propositions p JOIN proposition_evidence pe ON pe.proposition_id = p.id "
        "WHERE p.kb_id = ? AND p.predicate = 'observation' AND p.origin = 'asserted' AND p.literal_text = ? AND pe.document_id = ?",
        (int(kb_id), text, document_id),
    ).fetchall()
    return {str(r[0]) for r in rows}


def _entity_exists(conn: sqlite3.Connection, kb_id: int, entity_id: str) -> bool:
    return conn.execute("SELECT 1 FROM entities WHERE id=? AND kb_id=?", (entity_id, int(kb_id))).fetchone() is not None


def _entities_by_source_and_name(conn: sqlite3.Connection, kb_id: int, document_id: str, name: str) -> set[str]:
    norm = normalize_name(name)
    if not norm:
        return set()
    out: set[str] = set()
    pattern = "%" + json.dumps(document_id, ensure_ascii=False) + "%"
    for row in conn.execute("SELECT id, norm_name, aliases, sources FROM entities WHERE kb_id=? AND sources LIKE ?", (int(kb_id), pattern)).fetchall():
        try:
            sources = json.loads(row["sources"] or "[]")
            aliases = json.loads(row["aliases"] or "[]")
        except ValueError:
            continue
        if not isinstance(sources, list) or document_id not in sources:
            continue
        alias_norms = {normalize_name(a) for a in aliases if isinstance(a, str)} if isinstance(aliases, list) else set()
        if row["norm_name"] == norm or norm in alias_norms:
            out.add(str(row["id"]))
    return out


def map_entities(conn: sqlite3.Connection, *, kb_id: int, document_id: str, entities: Sequence[Mapping[str, Any]]) -> tuple[dict[int, str], dict[int, str]]:
    """Find the graph entity of each extraction entity. Return (index -> entity id, index -> reason when not found).

    The records, from the most exact: the decision of the resolver in ``meta.resolution_log`` (by position when the log has one decision for each entity in the order of the extraction, else by a name that has one target); the evidence rows of the document for the statements of the entity (the subjects that all its statements share); the entities whose sources have the document and whose name or alias is the name of the entity. When the decision and the evidence do not agree, or a record gives more than one entity, the unit is not mapped.
    """
    decisions = get_resolution_log_from_meta(_document_meta(conn, kb_id, document_id))
    names = [str(e.get("name") or "").strip() for e in entities]
    positional = len(decisions) == len(entities) and all(d.entity == names[i] for i, d in enumerate(decisions))
    targets_by_name: dict[str, set[str]] = {}
    for decision in decisions:
        if decision.target_entity_id:
            targets_by_name.setdefault(decision.entity, set()).add(str(decision.target_entity_id))
    mapped: dict[int, str] = {}
    unmapped: dict[int, str] = {}
    for index, entity in enumerate(entities):
        logged: str | None = None
        if positional:
            logged = decisions[index].target_entity_id
        else:
            by_name = targets_by_name.get(names[index], set())
            logged = next(iter(by_name)) if len(by_name) == 1 else None
        if logged is not None and not _entity_exists(conn, kb_id, str(logged)):
            logged = None
        texts = _stripped_unique([*_texts(entity.get("observations")), *_texts(entity.get("fictional_observations"))])
        shared: set[str] | None = None
        for text in texts:
            subjects = _observation_subjects(conn, kb_id, document_id, text)
            if not subjects:
                continue
            shared = subjects if shared is None else (shared & subjects)
        evidence = shared or set()
        if logged is not None:
            if evidence and logged not in evidence:
                unmapped[index] = "the decision of the resolver and the evidence rows name different entities"
            else:
                mapped[index] = str(logged)
            continue
        if len(evidence) == 1:
            mapped[index] = next(iter(evidence))
            continue
        if len(evidence) > 1:
            unmapped[index] = "the evidence rows name more than one entity"
            continue
        by_source = _entities_by_source_and_name(conn, kb_id, document_id, names[index])
        if len(by_source) == 1:
            mapped[index] = next(iter(by_source))
        elif by_source:
            unmapped[index] = "more than one entity of the document has this name"
        else:
            unmapped[index] = "no record names the entity of the graph"
    return mapped, unmapped


def _relation_predicates(raw_type: str) -> list[str]:
    rtype, _ = classify_relation_type(raw_type)
    canonical = tbox.canonical_relation_name(rtype) or rtype.strip()
    return list(dict.fromkeys(p for p in (rtype, canonical) if p))


def _relation_propositions(conn: sqlite3.Connection, *, kb_id: int, document_id: str, sources: set[str], targets: set[str], predicates: Sequence[str]) -> list[sqlite3.Row]:
    if not sources or not targets or not predicates:
        return []
    src = sorted(sources)
    tgt = sorted(targets)
    sql = (
        "SELECT p.id, p.subject_entity_id, p.predicate, p.object_entity_id, p.valid_from, p.valid_to FROM propositions p "
        f"WHERE p.kb_id = ? AND p.origin = 'asserted' AND p.subject_entity_id IN ({','.join('?' for _ in src)}) "
        f"AND p.object_entity_id IN ({','.join('?' for _ in tgt)}) AND p.predicate IN ({','.join('?' for _ in predicates)}) "
        "AND EXISTS (SELECT 1 FROM proposition_evidence pe WHERE pe.proposition_id = p.id AND pe.document_id = ?)"
    )
    return conn.execute(sql, (int(kb_id), *src, *tgt, *predicates, document_id)).fetchall()


def _set_evidence(conn: sqlite3.Connection, proposition_ids: Sequence[str], document_id: str, worldview: Worldview) -> int:
    ids = list(dict.fromkeys(proposition_ids))
    if not ids:
        return 0
    marks = ",".join("?" for _ in ids)
    return conn.execute(
        f"UPDATE proposition_evidence SET worldview = ?, worldview_source = 'llm_judged' "
        f"WHERE worldview IS NULL AND COALESCE(worldview_source, '') != 'human_curated' "
        f"AND document_id = ? AND proposition_id IN ({marks}) "
        f"AND proposition_id NOT IN (SELECT id FROM propositions WHERE id IN ({marks}) AND worldview_source = 'human_curated')",
        (worldview, document_id, *ids, *ids),
    ).rowcount


def _set_entity_worldview(conn: sqlite3.Connection, kb_id: int, entity_id: str, worldview: Worldview) -> tuple[bool, str | None]:
    """Give the worldview to an entity that has none (rule U8). Return (written, the stored worldview when it is another one). A `human_curated` entity stays unchanged. A `fictional` entity drops ``same_as`` into ``based_on`` (rule I2)."""
    row = conn.execute("SELECT worldview, worldview_source, props FROM entities WHERE id=? AND kb_id=?", (entity_id, int(kb_id))).fetchone()
    if row is None:
        return False, None
    stored = row["worldview"]
    if row["worldview_source"] == "human_curated" or stored is not None:
        return False, (str(stored) if stored is not None and stored != worldview else None)
    props_text = row["props"]
    if worldview == "fictional" and props_text:
        try:
            props = json.loads(props_text)
        except ValueError:
            props = None
        if isinstance(props, dict) and "same_as" in props:
            raw_same_as = props.pop("same_as", None)
            merged_based_on = worldview_mod.authority_ids([*worldview_mod.authority_ids(props.get("based_on")), *worldview_mod.authority_ids(raw_same_as)])
            if merged_based_on:
                props["based_on"] = merged_based_on
            props_text = json.dumps(props, ensure_ascii=False)
    written = conn.execute("UPDATE entities SET worldview = ?, worldview_source = 'llm_judged', props = ? WHERE id = ? AND kb_id = ? AND worldview IS NULL AND COALESCE(worldview_source, '') != 'human_curated'", (worldview, props_text, entity_id, int(kb_id))).rowcount == 1
    return written, None


def write_graph(conn: sqlite3.Connection, *, kb_id: int, document_id: str, content: Mapping[str, Any], result: DocumentJudgementResult) -> bool:
    """Write the judgement of the extraction content to the graph rows of the document. Only rows that are not judged change. The caller holds the transaction and commits. Return True when a row changed."""
    entities = list(content.get("entities", []))
    relations = list(content.get("relations", []))
    mapped, unmapped = map_entities(conn, kb_id=kb_id, document_id=document_id, entities=entities)
    for index, reason in sorted(unmapped.items()):
        if _worldview_of(entities[index]) is not None:
            result.unmapped.append(f"entities[{index}]: {reason}")
    touched: list[str] = []
    entity_changed = False
    evidence_written = 0
    for index, entity in enumerate(entities):
        worldview = _worldview_of(entity)
        entity_id = mapped.get(index)
        if worldview is None or entity_id is None:
            continue
        written, other = _set_entity_worldview(conn, kb_id, entity_id, worldview)
        if written:
            result.entities_written += 1
            entity_changed = True
        if other is not None:
            result.conflicts.append(f"entities[{index}]: the entity {entity_id} keeps its worldview {other!r} (rule U8); this document judges it {worldview!r}")
        real_texts = _stripped_unique(_texts(entity.get("observations")))
        fictional_texts = [t for t in _stripped_unique(_texts(entity.get("fictional_observations"))) if t not in real_texts]
        missing = 0
        groups: tuple[tuple[list[str], Worldview], ...] = ((real_texts, "real"), (fictional_texts, "fictional"))
        for texts, statement_worldview in groups:
            for text in texts:
                ids = [str(r[0]) for r in conn.execute(
                    "SELECT DISTINCT p.id FROM propositions p JOIN proposition_evidence pe ON pe.proposition_id = p.id "
                    "WHERE p.kb_id = ? AND p.subject_entity_id = ? AND p.predicate = 'observation' AND p.origin = 'asserted' AND p.literal_text = ? AND pe.document_id = ?",
                    (int(kb_id), entity_id, text, document_id),
                ).fetchall()]
                if not ids:
                    missing += 1
                    continue
                evidence_written += _set_evidence(conn, ids, document_id, statement_worldview)
                touched.extend(ids)
        if missing:
            result.unmapped.append(f"entities[{index}]: {missing} statement(s) have no evidence row of the document in the graph")
    names = [str(e.get("name") or "").strip() for e in entities]
    judged_triples: list[sqlite3.Row] = []
    for index, relation in enumerate(relations):
        worldview = _worldview_of(relation)
        if worldview is None:
            continue
        source_name = str(relation.get("source") or "").strip()
        target_name = str(relation.get("target") or "").strip()
        sources = {mapped[i] for i, name in enumerate(names) if name == source_name and i in mapped}
        targets = {mapped[i] for i, name in enumerate(names) if name == target_name and i in mapped}
        # A reference of the agent path names a stored entity directly (`source_id`, `target_id`).
        for key, ids in (("source_id", sources), ("target_id", targets)):
            ref = relation.get(key)
            if isinstance(ref, str) and ref.strip():
                ids.add(ref.strip())
        rows = _relation_propositions(conn, kb_id=kb_id, document_id=document_id, sources=sources, targets=targets, predicates=_relation_predicates(str(relation.get("type") or "")))
        triples = {(str(r["subject_entity_id"]), str(r["predicate"]), str(r["object_entity_id"])) for r in rows}
        if not triples:
            result.unmapped.append(f"relations[{index}]: the graph has no relation of the document for it (the store dropped it, or its endpoints are not found)")
            continue
        if len(triples) > 1:
            result.unmapped.append(f"relations[{index}]: more than one relation of the document matches it")
            continue
        ids = [str(r["id"]) for r in rows]
        evidence_written += _set_evidence(conn, ids, document_id, worldview)
        touched.extend(ids)
        judged_triples.extend(rows)
    result.evidence_rows_written += evidence_written
    if touched:
        dbm.sync_proposition_worldview(conn, touched)
    # The symmetric mirror of a relation takes the worldview of the relation (Section 8): the same call as the store at the commit of the relation.
    for row in judged_triples:
        rel = conn.execute("SELECT confidence, provisional FROM relations WHERE kb_id=? AND type=? AND source_id=? AND target_id=?", (int(kb_id), row["predicate"], row["subject_entity_id"], row["object_entity_id"])).fetchone()
        tbox_inference.materialize_symmetry_for_edge(conn, kb_id=int(kb_id), source_id=str(row["subject_entity_id"]), target_id=str(row["object_entity_id"]), rel_type=str(row["predicate"]), confidence=float(rel["confidence"]) if rel is not None and rel["confidence"] is not None else 1.0, provisional=bool(rel["provisional"]) if rel is not None else False, valid_from=row["valid_from"], valid_to=row["valid_to"], sources=[document_id], commit=False)
    changed = entity_changed or evidence_written > 0
    if evidence_written and judged_triples:
        tbox_inference.detect_and_tag_contradictions(conn, kb_id=int(kb_id), dry_run=False, commit=False)
    if changed:
        counts = layer_bridges.on_worldview_changed(conn, kb_id=int(kb_id))
        result.bridges_rejected = int(counts.get("bridges_rejected", 0))
        result.bridges_unjudged = int(counts.get("bridges_unjudged", 0))
    if mapped:
        result.mixed_entity_ids = sorted(worldview_mod.mixed_entity_ids(conn, int(kb_id), sorted(set(mapped.values()))))
    return changed


# --- one document ---------------------------------------------------------------------------------


def _latest_extraction(conn: sqlite3.Connection, kb_id: int, document_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT id, provider, model, prompt_version, raw_response FROM extractions WHERE document_id=? AND kb_id=? ORDER BY id DESC LIMIT 1", (document_id, int(kb_id))).fetchone()


def _begin_write(conn: sqlite3.Connection) -> None:
    conn.execute("BEGIN IMMEDIATE")


def judge_document(conn: sqlite3.Connection, *, kb_id: int, document_id: str, provider: Any) -> DocumentJudgementResult:
    """Judge the worldview of the latest extraction of one document of a personal knowledge base (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 14).

    - A latest extraction that is judged gets no provider call; its judgement goes to the graph rows that are not judged (``graph_updated``, else ``already_judged``).
    - Else one provider call judges the units that have no worldview. The new ``extractions`` row (``worldview-judge-v1``, the provider and the model of the call) and all graph writes are one transaction. When the latest extraction changed during the call, nothing is stored (``changed``).

    ``conn`` must have no open transaction: no write transaction stays open across the provider call. Raises ``WorldviewJudgementRefused`` for a shared knowledge base, ``LookupError`` for a document that is not in the knowledge base, and ``ProviderPolicyError`` of the provider (for example a budget limit).
    """
    require_personal_kb(conn, kb_id)
    if conn.in_transaction:
        raise ValueError("The worldview judgement needs a connection without an open transaction: no write transaction stays open across the provider call.")
    doc_row = conn.execute("SELECT id, extraction_status, title, url, raw_text FROM documents WHERE id=? AND kb_id=?", (document_id, int(kb_id))).fetchone()
    if doc_row is None:
        raise LookupError(f"document {document_id} not found")
    result = DocumentJudgementResult(document_id=document_id)
    if (doc_row["extraction_status"] or "extracted") == "pending":
        result.status = STATUS_NOT_EXTRACTED
        result.error = "the document waits for an agent client"
        return result
    ext = _latest_extraction(conn, kb_id, document_id)
    if ext is None or not str(ext["raw_response"] or "").strip():
        result.status = STATUS_NOT_EXTRACTED
        return result
    ext_id = int(ext["id"])
    result.based_on_extraction_id = ext_id
    content = _read_content(ext["raw_response"])
    if content is None:
        result.status = STATUS_EXTRACTION_UNREADABLE
        return result

    if is_fully_judged(content):
        try:
            _begin_write(conn)
            changed = write_graph(conn, kb_id=kb_id, document_id=document_id, content=content, result=result)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        result.status = STATUS_GRAPH_UPDATED if changed else STATUS_ALREADY_JUDGED
        return result

    request = build_request(
        content,
        title=str(doc_row["title"] or ""),
        source_url=str(doc_row["url"] or ""),
        raw_text=str(doc_row["raw_text"] or ""),
    )
    try:
        with telemetry_document_scope(document_id):
            answer = provider.judge_worldview(request, document_id=document_id)
    except ProviderPolicyError:
        raise
    except WorldviewJudgementError as exc:
        result.error = str(exc)
        return result
    except Exception as exc:  # noqa: BLE001 - a failed call stores nothing; the result reports it
        result.error = f"{type(exc).__name__}: {exc}"
        log.warning("worldview judgement of document %s failed: %s", document_id, result.error)
        return result
    result.provider = str(getattr(provider, "name", "") or "") or None
    result.model = str(answer.model or getattr(provider, "model", "") or "") or None
    result.not_judged.extend(f"answer: {item}" for item in answer.rejected_items)
    entity_answers = _single_answers(answer.entities, {e.index: e for e in request.entities}, "entities", result.not_judged)
    relation_answers = _single_answers(answer.relations, {r.index: r for r in request.relations}, "relations", result.not_judged)
    judged, result.entities_judged, result.relations_judged, result.fictional_statements = apply_answers(content, entity_answers, relation_answers, result.not_judged)
    if not (result.entities_judged or result.relations_judged):
        result.error = "the answer judged no unit"
        return result
    judged["worldview_judgement"] = {"based_on_extraction_id": ext_id, "prompt_version": WORLDVIEW_JUDGE_PROMPT_VERSION}
    try:
        _begin_write(conn)
        latest = _latest_extraction(conn, kb_id, document_id)
        if latest is None or int(latest["id"]) != ext_id or str(latest["raw_response"] or "") != str(ext["raw_response"] or ""):
            conn.rollback()
            result.status = STATUS_CHANGED
            return result
        cur = conn.execute(
            "INSERT INTO extractions (kb_id, document_id, provider, model, prompt_version, raw_response, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (int(kb_id), document_id, result.provider, result.model, WORLDVIEW_JUDGE_PROMPT_VERSION, json.dumps(judged, ensure_ascii=False), time.time()),
        )
        result.extraction_id = int(cur.lastrowid) if cur.lastrowid is not None else None
        write_graph(conn, kb_id=kb_id, document_id=document_id, content=judged, result=result)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    result.status = STATUS_PARTLY_JUDGED if result.not_judged else STATUS_JUDGED
    return result


# --- many documents -------------------------------------------------------------------------------


def list_unjudged_documents(conn: sqlite3.Connection, kb_id: int) -> list[str]:
    """The documents of a personal knowledge base that need a judgement, oldest first: a document with a minimum of one evidence row without a worldview for an asserted proposition, or whose latest extraction has a unit without a worldview. A document that waits for an agent client is not in the list. Cross-linked and inferred propositions are not units of an extraction (their evidence rows have no judgement of the document), thus they do not put a document in the list."""
    require_personal_kb(conn, kb_id)
    out: dict[str, None] = {}
    rows = conn.execute(
        "SELECT d.id FROM documents d WHERE d.kb_id = ? AND COALESCE(d.extraction_status, 'extracted') != 'pending' "
        "AND EXISTS (SELECT 1 FROM proposition_evidence pe JOIN propositions p ON p.id = pe.proposition_id WHERE pe.kb_id = d.kb_id AND pe.document_id = d.id AND pe.worldview IS NULL AND p.origin = 'asserted' AND COALESCE(p.worldview_source, '') != 'human_curated') "
        "ORDER BY d.fetched_at ASC, d.id ASC",
        (int(kb_id),),
    ).fetchall()
    for row in rows:
        out[str(row[0])] = None
    latest = conn.execute(
        "SELECT e.document_id, e.raw_response FROM extractions e JOIN documents d ON d.id = e.document_id AND d.kb_id = e.kb_id "
        "WHERE e.kb_id = ? AND COALESCE(d.extraction_status, 'extracted') != 'pending' "
        "AND e.id = (SELECT MAX(e2.id) FROM extractions e2 WHERE e2.document_id = e.document_id AND e2.kb_id = e.kb_id) "
        "ORDER BY d.fetched_at ASC, d.id ASC",
        (int(kb_id),),
    ).fetchall()
    for row in latest:
        content = _read_content(row["raw_response"])
        if content is not None and not is_fully_judged(content):
            out[str(row["document_id"])] = None
    return list(out)


def judge_documents(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    document_ids: Sequence[str],
    provider: Any,
    cancel_check: Callable[[], bool] | None = None,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> JudgementRun:
    """Judge the documents in the given order (``judge_document`` for each one).

    ``on_progress(position, total, document_id)`` runs before each document. ``cancel_check`` runs before each document; when it returns True, the run stops with ``cancelled`` True (the judged documents stay judged). A ``ProviderPolicyError`` stops the run and sets ``stopped_reason`` to its code; a document that is not found gets the status ``failed``; another error of one document gets the status ``failed`` and the run continues.
    """
    require_personal_kb(conn, kb_id)
    run = JudgementRun(kb_id=int(kb_id))
    ids = list(dict.fromkeys(str(d) for d in document_ids if d))
    total = len(ids)
    for position, document_id in enumerate(ids, start=1):
        if cancel_check is not None and cancel_check():
            run.cancelled = True
            break
        if on_progress is not None:
            on_progress(position, total, document_id)
        try:
            item = judge_document(conn, kb_id=kb_id, document_id=document_id, provider=provider)
        except ProviderPolicyError as exc:
            run.stopped_reason = str(getattr(exc, "code", "") or type(exc).__name__)
            run.stop_error = exc
            break
        except LookupError:
            item = DocumentJudgementResult(document_id=document_id, error="document not found")
        except Exception as exc:  # noqa: BLE001 - one document must not stop the run
            log.warning("worldview judgement of document %s failed: %s: %s", document_id, type(exc).__name__, exc)
            item = DocumentJudgementResult(document_id=document_id, error=f"{type(exc).__name__}: {exc}")
        run.documents.append(item)
    return run
