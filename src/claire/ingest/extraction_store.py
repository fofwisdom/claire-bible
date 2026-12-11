"""One store policy for the API path and the agent path of the extraction (EXTRACTION_PATH_PARITY_DESIGN.md Section 9.2, unit `PP2`).

This module has the one store function of the two paths:

- `plan_extraction` reads only the fields of `ExtractionContent` (interpretation 3) and the envelope references (interpretation 1), and makes no writes. It normalizes the entities (`D13`, `D14`, `D16`), finds the relation endpoints among the payload entities (`D15`), gives each relation a verdict (`D3`, `D4`, and the item checks of `D12`), and validates the bridge targets (`D26`).
- `apply_extraction` makes the writes of the plan: the entities (also the merge into an entity that an envelope reference names), the observations, the relations, the symmetric edges, the contradiction tags, the proposals, the cross-link relations, the fixed set of `meta` keys (`D18`), the bridges, the post-commit hooks in one order (`D20`), and the document merge candidate check as the last step (`D8`). The commit mode `per_entity` is the mode of the API path; the commit mode `atomic` is the mode of the agent path (one transaction, `D21`).
- The ports `JudgementSource` and `EntityEmbedder` (interpretation 9): the store function asks a port at the points where the resolver and the cross-link step ask. `NO_JUDGEMENTS` is the port of the agent path in `PP2`: it has no answers, thus `D5` to `D7` stay as today.
- `ALLOWED_PATH_DIFFERENCES` is the one list of the differences that the transport makes necessary. `PT2` (`tests/test_extraction_path_parity.py`) excludes only the `scope` selectors of these entries.

The post-commit hooks (`start_contribution_revisions`, `match_document_theme`, `detect_alias_corrections_after_ingest`, `detect_bridge_suggestions_after_ingest`, `auto_contribute_document`, `run_document_merge_candidate_check`) and the merge into a referenced entity (`build_merged_referenced_entity`) are in this module; `pipeline.py` imports the hooks with their earlier names.
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import logging
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from ..collaboration import layer_lexicon
from ..collaboration import worldview as worldview_mod
from ..extract.decision import REFUSED_ALIASES_KEY, ResolutionDecision
from ..extract.frame import format_entity_frame
from ..extract.provider import ExtractedEntity, ExtractedRelation, ExtractionContent, MergeCandidate, RelationCandidate, RelationJudgement, WatchClassification, emit_progress
from ..extract.resolver import ResolutionResult, collision_other, resolve_or_create, sync_entity_space_embeddings
from ..ontology import tbox
from ..ontology.base import Entity, Relation, normalize_name
from ..ontology.inference import TBoxCycleDetectedError, TBoxDomainViolationError, TBoxSelfLoopError
from ..ontology.registry import classify_entity_type, classify_relation_type
from ..store import alias_correction as alias_store
from ..store import db as dbm
from ..store import inference as tbox_inference
from ..store import layer_bridges
from ..store.graph import GraphStore
from ..store.vectors import EmbedPin, VectorStore

CommitMode = Literal["per_entity", "atomic"]
PathName = Literal["api", "agent"]
RelationVerdict = Literal["store", "store_provisional", "drop_endpoint", "drop_self_loop", "drop_domain_range", "drop_cycle"]

# The verdicts that store the relation. Each other verdict drops it (the API path counts it in `relations_rejected`; the agent dry run gives an error, `D12`).
STORE_VERDICTS: frozenset[str] = frozenset({"store", "store_provisional"})

# The worldview hints that the store writes into `documents.worldview_hint` (the same rule on both paths today, step 6 of the `PP2` map).
_WRITABLE_WORLDVIEW_HINTS = ("real", "fictional", "mixed")


class ExtractionStoreError(Exception):
    """An error of the store with an HTTP status code and a stable code. The API path writes it as ``"<status> <code>: <message>"``; the agent path gives it as a dry-run error or a 422 response.

    ``field`` is the item path of the content that has the error (for example ``entities[0].bridge_targets[1]``), or None. The agent dry run gives it as the field of the error.
    """

    def __init__(self, status_code: int, code: str, message: str, *, field: str | None = None) -> None:
        super().__init__(message)
        self.status_code = int(status_code)
        self.code = str(code)
        self.message = str(message)
        self.field = field

    def __eq__(self, other: object) -> bool:
        return isinstance(other, ExtractionStoreError) and (self.status_code, self.code, self.message, self.field) == (other.status_code, other.code, other.message, other.field)

    def __hash__(self) -> int:
        return hash((self.status_code, self.code, self.message, self.field))

    def __repr__(self) -> str:
        return f"ExtractionStoreError({self.status_code}, {self.code!r}, {self.message!r}, field={self.field!r})"


@dataclass(frozen=True)
class DocumentRef:
    """The stored document that the extraction is for.

    ``stored_worldview_hint`` is the column ``documents.worldview_hint``. ``meta_worldview_hint`` is the key ``worldview_hint`` of ``documents.meta``, which the API path gives to the bridge validation first (``pipeline.py``, ``doc_hint_for_bridge``).
    """

    id: str
    title: str | None
    content_hash: str
    stored_worldview_hint: str | None
    meta_worldview_hint: str | None


@dataclass(frozen=True)
class EnvelopeReferences:
    """The references of the agent payload to stored entities (envelope fields, interpretation 1). The API path has none.

    ``entity_ids``: entity index -> ``entity_id``. ``relation_ids``: relation index -> (``source_id``, ``target_id``); a side without a reference is None.
    """

    entity_ids: Mapping[int, str]
    relation_ids: Mapping[int, tuple[str | None, str | None]]


@dataclass(frozen=True)
class PlannedEntity:
    """One entity of the content after the normalization of the store.

    ``name``, ``aliases``, and ``observations`` are stripped; empty values are removed and the lists keep the first of each value in the order of the content. ``etype`` and ``type_provisional`` come from ``classify_entity_type`` only (`D11`, `D14`). ``proposed_type`` is stripped and None when empty (`D16`). ``frame_text`` is the embedding frame of the normalized fields, the frame that ``sync_entity_space_embeddings`` also makes (`D13`).
    """

    index: int
    name: str
    norm_name: str
    raw_type: str
    etype: str
    type_provisional: bool
    type_abstract: bool
    proposed_type: str | None
    aliases: tuple[str, ...]
    observations: tuple[str, ...]
    observation_provisional: bool
    frame_text: str
    referenced_entity_id: str | None
    bridge_targets: tuple[layer_lexicon.ValidatedBridgeTarget, ...]


@dataclass(frozen=True)
class PlannedRelation:
    """One relation of the content with the verdict of the plan.

    The verdict is made before the entity resolution: an endpoint is a payload entity (``source_index``, ``target_index``) or a stored entity of an envelope reference (``source_ref_id``, ``target_ref_id``). The store validates each relation again after the resolution, because a merge can change an endpoint (`D17`). ``reason`` is the message of a drop verdict.
    """

    index: int
    source_name: str
    target_name: str
    raw_type: str
    rtype: str
    type_provisional: bool
    proposed_type: str | None
    source_index: int | None
    target_index: int | None
    source_ref_id: str | None
    target_ref_id: str | None
    verdict: RelationVerdict
    reason: str | None


@dataclass(frozen=True)
class MergeJudgementRequest:
    """One same-entity question for a candidate in the borderline band of the resolver (`D5`). ``candidate`` is the exact input of ``judge_same_entity``."""

    request_id: str
    entity_index: int
    candidate_entity_id: str
    score: float
    candidate: MergeCandidate


@dataclass(frozen=True)
class RelationJudgementRequest:
    """One cross-link question for a pair of entities (`D6`). ``candidate`` is the exact input of ``judge_relationship``."""

    request_id: str
    entity_id: str
    candidate_entity_id: str
    score: float
    candidate: RelationCandidate


@dataclass(frozen=True)
class WatchRequest:
    """The watch question of the document (`D7`). The input of ``classify_watch`` is the stored document."""

    request_id: str
    document_id: str


@dataclass(frozen=True)
class StorePlan:
    """The result of `plan_extraction`.

    ``worldview_hint_write`` is the hint that the store writes into ``documents.worldview_hint`` (None when the rule of step 6 does not write). ``bridge_worldview_hint`` is the hint that the bridge validation got. ``errors`` holds the bridge target errors; the API path stops at the first one, the agent dry run gives each one.

    ``merge_requests`` and ``relation_requests`` are empty in `PP2`: the candidates of entity N exist only after the store resolved entities 1 to N-1, and the relation candidates exist only after the resolution, thus the store asks the `JudgementSource` port during the writes (interpretation 9). `PP3` lists the requests that it can build before the writes.
    """

    kb_id: int
    worldview: str
    document: DocumentRef
    summary: str
    worldview_hint_write: str | None
    bridge_worldview_hint: str | None
    entities: tuple[PlannedEntity, ...]
    relations: tuple[PlannedRelation, ...]
    errors: tuple[ExtractionStoreError, ...]
    merge_requests: tuple[MergeJudgementRequest, ...]
    relation_requests: tuple[RelationJudgementRequest, ...]
    watch_request: WatchRequest


@dataclass(frozen=True)
class ResolverShadows:
    """The shadows of the resolver (Jev and Gemini Decisions). They have no decision role. Only the API path has them (owner decision `PO5`).

    ``context_fn`` gives the source text windows to the Decisions shadow; it is None when ``decisions`` is None. ``worldview`` is the worldview of the prompts that the shadow of the relation judgements gets.
    """

    jev: Any
    decisions: Any
    context_fn: Callable[[str, list[str]], dict[str, Any] | None] | None
    worldview: Literal["real", "fictional"]


class JudgementSource(Protocol):
    """The port that answers the judgement questions of the store (interpretation 9).

    ``same_entity_fn`` returns the ``judge_fn`` of the resolver (signature ``(name, etype, observations, candidate, aliases=None) -> bool``) for one entity, or None; with None the resolver records the trace ``no_judge`` and creates a new entity for a borderline candidate. ``relationship`` and ``watch`` return None when the source has no answer. ``calls_provider`` is True for a port that calls an LLM provider; the `atomic` commit mode refuses such a port (`AED4-rev`).

    ``answers_relationships`` is False for a port that has no relationship judge: the store then does not run the cross-link step and writes no ``relation_log``. ``entity_judge_workers`` is the number of threads of the judge calls of one resolver decision. ``relation_judge_workers`` is the maximum number of threads of the relationship calls; the store reads it only when it has relationship questions.
    """

    path: PathName
    calls_provider: bool
    answers_relationships: bool
    entity_judge_workers: int

    @property
    def relation_judge_workers(self) -> int: ...

    def same_entity_fn(self, plan: StorePlan, entity: PlannedEntity) -> Callable[..., bool] | None: ...

    def relationship(self, request: RelationJudgementRequest) -> RelationJudgement | None: ...

    def watch(self, request: WatchRequest) -> WatchClassification | None: ...

    def resolver_shadows(self) -> ResolverShadows | None: ...


class EntityEmbedder(Protocol):
    """The port that gives the embedding of each entity. The API path embeds when the resolver asks (lazy); the agent path computes the vectors before its transaction (`D21`)."""

    fail_on_target_error: bool
    provider: Any
    pin: EmbedPin

    def embed_fn(self, entity: PlannedEntity) -> Callable[[], list[float] | None] | None: ...

    def target_vec(self, entity: PlannedEntity) -> Sequence[float] | None: ...


class _NoJudgements:
    """The judgement port of the agent path in `PP2`: no answer to any question (`D5` to `D7` stay as today)."""

    path: PathName = "agent"
    calls_provider: bool = False
    answers_relationships: bool = False
    entity_judge_workers: int = 1

    @property
    def relation_judge_workers(self) -> int:
        return 1

    def same_entity_fn(self, plan: StorePlan, entity: PlannedEntity) -> Callable[..., bool] | None:
        return None

    def relationship(self, request: RelationJudgementRequest) -> RelationJudgement | None:
        return None

    def watch(self, request: WatchRequest) -> WatchClassification | None:
        return None

    def resolver_shadows(self) -> ResolverShadows | None:
        return None


NO_JUDGEMENTS: JudgementSource = _NoJudgements()


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def merge_request_id(entity_index: int, frame_text: str, candidate_entity_id: str) -> str:
    """The stable id of a same-entity question. The frame text is a part of the key: a change of the entity between the dry run and the commit gives a new id."""
    return "m_" + _sha256_hex(f"{int(entity_index)}|{_sha256_hex(frame_text)}|{candidate_entity_id}")[:24]


def relation_request_id(entity_id: str, candidate_entity_id: str) -> str:
    """The stable id of a cross-link question. The order of the two entities does not change the id, as the pair key of the cross-link step."""
    low, high = sorted((str(entity_id), str(candidate_entity_id)))
    return "r_" + _sha256_hex(f"{low}|{high}")[:24]


def watch_request_id(document_id: str, content_hash: str) -> str:
    """The stable id of the watch question of one content of a document."""
    return "w_" + _sha256_hex(f"{document_id}|{content_hash}")[:24]


def _stripped_unique(values: Sequence[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(v.strip() for v in values if isinstance(v, str) and v.strip()))


def _stripped_or_none(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = str(value).strip()
    return stripped or None


def worldview_hint_to_write(conn: sqlite3.Connection, content: ExtractionContent, *, kb_id: int, document: DocumentRef) -> str | None:
    """The hint that the store writes: only a valid extracted hint, only for a personal knowledge base, and only when the stored hint is NULL (step 6 of the `PP2` map, the same rule on both paths today).

    The caller writes the hint before `plan_extraction`, because the bridge validation of the plan reads the worldview of the document from the stored row (``layer_lexicon._resolve_source_worldview``). ``document.stored_worldview_hint`` is the value before that write, thus the plan gets the same hint as this function.
    """
    hint = content.worldview_hint
    if hint not in _WRITABLE_WORLDVIEW_HINTS or document.stored_worldview_hint is not None:
        return None
    if "worldview_hint" not in dbm._column_names(conn, "documents"):
        return None
    kb_row = conn.execute("SELECT is_personal FROM knowledge_bases WHERE id=?", (int(kb_id),)).fetchone()
    if kb_row is None or int(kb_row[0] or 0) != 1:
        return None
    return hint


def _plan_entity(conn: sqlite3.Connection, index: int, ee: ExtractedEntity, *, kb_id: int, document: DocumentRef, bridge_hint: str | None, references: EnvelopeReferences | None, errors: list[ExtractionStoreError]) -> PlannedEntity:
    name = str(ee.name or "").strip()
    etype, type_provisional = classify_entity_type(ee.type)
    proposed_type = _stripped_or_none(ee.proposed_type)
    aliases = _stripped_unique(ee.aliases)
    observations = _stripped_unique(ee.observations)
    frame_text = format_entity_frame(Entity(id="plan", name=name, type=etype, aliases=list(aliases), observations=list(observations)))
    validated_targets: list[layer_lexicon.ValidatedBridgeTarget] = []
    # The API rule (`D26`): the bridge validation gets the type of the content; the store checks the class of the resolved type again after the resolution.
    for b_idx, bt in enumerate(ee.bridge_targets):
        try:
            validated_targets.append(layer_lexicon.validate_bridge_target(conn, kb_id=int(kb_id), source_entity_type=etype, bridge_kind=str(bt.bridge_kind), target_theme_number=None if bt.target_theme_number is None else str(bt.target_theme_number), target_kb_number=None if bt.target_kb_number is None else str(bt.target_kb_number), target_entity_id=str(bt.target_entity_id), source_document_id=document.id, source_worldview_hint=bridge_hint))
        except layer_lexicon.BridgeTargetValidationError as exc:
            item = f"entities[{index}].bridge_targets[{b_idx}]"
            errors.append(ExtractionStoreError(exc.status_code, exc.code, f"{item}: {exc.message}", field=item))
    return PlannedEntity(index=index, name=name, norm_name=normalize_name(name), raw_type=str(ee.type), etype=etype, type_provisional=type_provisional, type_abstract=bool(type_provisional and tbox.is_abstract_class(ee.type)), proposed_type=proposed_type, aliases=aliases, observations=observations, observation_provisional=bool(type_provisional or proposed_type is not None), frame_text=frame_text, referenced_entity_id=references.entity_ids.get(index) if references is not None else None, bridge_targets=tuple(validated_targets))


@dataclass(frozen=True)
class _Endpoint:
    """One endpoint of a relation in the plan: a payload entity or a stored entity of a reference. ``node`` is the key of the cycle check (the id of a stored entity, or a key of the payload entity)."""

    index: int | None
    ref_id: str | None
    etype: str
    node: str


def _payload_node(entity: PlannedEntity) -> str:
    return entity.referenced_entity_id or f"__payload_{entity.index}"


def _endpoint(conn: sqlite3.Connection, *, kb_id: int, name: str, ref_id: str | None, by_name: Mapping[str, list[PlannedEntity]], allowed_types: frozenset[str] | None) -> _Endpoint | str:
    """Find one endpoint (`D15`): the stored entity of an envelope reference, else the payload entities with the same stripped name. With more than one payload entity, the first one whose type is in ``allowed_types`` (the domain or the range of the relation type), else the first one, as the API path picks. Return the message of the drop when no entity matches."""
    if ref_id is not None:
        stored = dbm.get_entity(conn, ref_id, kb_id=int(kb_id))
        if stored is None:
            return f"The reference {ref_id!r} is not an entity of the knowledge base."
        return _Endpoint(index=None, ref_id=ref_id, etype=stored.type, node=stored.id)
    candidates = list(by_name.get(name, []))
    if not candidates:
        return f"No entity of the extraction has the name {name!r}."
    if len(candidates) > 1 and allowed_types is not None:
        typed = [c for c in candidates if (canon := tbox.canonical_class_name(c.etype)) is not None and any(tbox.is_subclass_of(canon, allowed) for allowed in allowed_types)]
        if typed:
            candidates = typed
    chosen = candidates[0]
    return _Endpoint(index=chosen.index, ref_id=None, etype=chosen.etype, node=_payload_node(chosen))


def _plan_relation(conn: sqlite3.Connection, index: int, er: ExtractedRelation, *, kb_id: int, by_name: Mapping[str, list[PlannedEntity]], references: EnvelopeReferences | None, accepted_edges: list[tuple[str, str, str]]) -> PlannedRelation:
    source_name = str(er.source or "").strip()
    target_name = str(er.target or "").strip()
    rtype, type_provisional = classify_relation_type(er.type)
    proposed_type = _stripped_or_none(er.proposed_type)
    source_ref, target_ref = references.relation_ids.get(index, (None, None)) if references is not None else (None, None)
    rdef = tbox.get_relation(rtype)
    source = _endpoint(conn, kb_id=kb_id, name=source_name, ref_id=source_ref, by_name=by_name, allowed_types=rdef.domain_types if rdef is not None else None)
    target = _endpoint(conn, kb_id=kb_id, name=target_name, ref_id=target_ref, by_name=by_name, allowed_types=rdef.range_types if rdef is not None else None)

    def _result(verdict: RelationVerdict, reason: str | None, *, canonical: str = rtype) -> PlannedRelation:
        return PlannedRelation(index=index, source_name=source_name, target_name=target_name, raw_type=str(er.type), rtype=canonical, type_provisional=type_provisional, proposed_type=proposed_type, source_index=source.index if isinstance(source, _Endpoint) else None, target_index=target.index if isinstance(target, _Endpoint) else None, source_ref_id=source_ref, target_ref_id=target_ref, verdict=verdict, reason=reason)

    if not isinstance(source, _Endpoint) or not isinstance(target, _Endpoint):
        return _result("drop_endpoint", " ".join(m for m in (source, target) if isinstance(m, str)))
    if source.node == target.node:
        return _result("drop_self_loop", f"Self-loop relation on {source_name!r}.")
    # The same validation as the API path: the domain and the range are checked unless the relation has a `proposed_type`, and a type that is not in the TBox is provisional (`D3`, `D4`).
    try:
        ev = tbox_inference.validate_edge_for_commit(conn, kb_id=int(kb_id), source_id=source.node, target_id=target.node, rel_type=rtype, source_type=source.etype, target_type=target.etype, provisional=proposed_type is not None, check_cycle=True, extra_edges=accepted_edges)
    except TBoxDomainViolationError as exc:
        return _result("drop_domain_range", str(exc))
    except TBoxCycleDetectedError as exc:
        return _result("drop_cycle", str(exc))
    except TBoxSelfLoopError as exc:
        return _result("drop_self_loop", str(exc))
    accepted_edges.append((source.node, target.node, ev.canonical_type))
    return _result("store_provisional" if ev.provisional else "store", None, canonical=ev.canonical_type)


def plan_extraction(conn: sqlite3.Connection, content: ExtractionContent, *, kb_id: int, worldview: str, document: DocumentRef, references: EnvelopeReferences | None = None) -> StorePlan:
    """Make the store plan of one extraction. No writes: the function only reads the knowledge base (TBox cycle check, bridge subscriptions, referenced entities).

    It reads only the fields of `ExtractionContent` (interpretation 3); an envelope field comes in only through ``references``.
    """
    errors: list[ExtractionStoreError] = []
    hint_write = worldview_hint_to_write(conn, content, kb_id=kb_id, document=document)
    bridge_hint = document.meta_worldview_hint or hint_write
    entities = tuple(_plan_entity(conn, idx, ee, kb_id=kb_id, document=document, bridge_hint=bridge_hint, references=references, errors=errors) for idx, ee in enumerate(content.entities))
    by_name: dict[str, list[PlannedEntity]] = {}
    for entity in entities:
        if entity.name:
            by_name.setdefault(entity.name, []).append(entity)
    accepted_edges: list[tuple[str, str, str]] = []
    relations = tuple(_plan_relation(conn, idx, er, kb_id=kb_id, by_name=by_name, references=references, accepted_edges=accepted_edges) for idx, er in enumerate(content.relations))
    return StorePlan(kb_id=int(kb_id), worldview=str(worldview), document=document, summary=content.summary, worldview_hint_write=hint_write, bridge_worldview_hint=bridge_hint, entities=entities, relations=relations, errors=tuple(errors), merge_requests=(), relation_requests=(), watch_request=WatchRequest(request_id=watch_request_id(document.id, document.content_hash), document_id=document.id))


# The `meta` keys that only the provenance of one path writes. The finalizer of each path removes the keys of the other path (`D18`).
API_PROVENANCE_META_KEYS: tuple[str, ...] = ("model_lineage",)
AGENT_PROVENANCE_META_KEYS: tuple[str, ...] = ("extraction_origin", "client_extraction")

# The maximum length of the reason of one relation judgement in `meta.relation_log`.
RELATION_LOG_REASON_MAX = 300


def build_relation_request(entity: Entity, candidate: Entity, score: float, *, context: str) -> RelationJudgementRequest:
    """The cross-link question for one pair of stored entities (`D6`). ``candidate`` of the result is the exact input of ``judge_relationship``. The store builds each relationship question with this function only (`PT3`)."""
    relation_candidate = RelationCandidate(entity_a_name=entity.name, entity_a_type=entity.type, entity_a_observations=entity.observations[:5], entity_a_aliases=entity.aliases[:5], entity_b_name=candidate.name, entity_b_type=candidate.type, entity_b_observations=candidate.observations[:5], entity_b_aliases=candidate.aliases[:5], similarity_score=score, context=context)
    return RelationJudgementRequest(request_id=relation_request_id(entity.id, candidate.id), entity_id=entity.id, candidate_entity_id=candidate.id, score=score, candidate=relation_candidate)


@dataclass
class StoreReport:
    """The result of `apply_extraction`.

    ``relations_rejected`` counts each relation that the store did not write; ``relations_dropped`` names each one as (relation index, code) with the codes of the dry run (``dangling_relation_endpoint``, ``relation_self_loop``, and the codes of ``TBoxValidationError``, `D17`). ``meta_set`` and ``meta_removed`` are the keys of ``documents.meta`` that the run wrote and removed; the caller copies them into its copy of the document. ``relation_judge_calls`` and ``relation_judge_ms`` are the number and the duration of the relationship questions, for the model lineage of the finalizer. ``cancelled`` is True when ``cancel_check`` stopped the run.

    ``referenced_entity_ids`` are the stored entities that an envelope reference (``entity_id``) merged into; ``alias_hook_decisions`` are the records of the aliases that such a merge refused. They are not in ``meta.resolution_log`` (`D5`, until `PP3`); only the alias correction Detect after the commit reads them.
    """

    entities_created: int = 0
    entities_linked: int = 0
    new_entity_names: list[str] = field(default_factory=list)
    linked_entity_names: list[str] = field(default_factory=list)
    relations_added: int = 0
    relations_rejected: int = 0
    relations_dropped: list[tuple[int, str]] = field(default_factory=list)
    proposals: int = 0
    cross_relations_added: int = 0
    cross_linked_relations: list[str] = field(default_factory=list)
    decisions: list[Any] = field(default_factory=list)
    resolution_results: list[ResolutionResult] = field(default_factory=list)
    resolved_entity_ids: dict[int, str] = field(default_factory=dict)
    referenced_entity_ids: list[str] = field(default_factory=list)
    alias_hook_decisions: list[Any] = field(default_factory=list)
    heatmap_matrix: dict[str, Any] | None = None
    relation_log: list[dict[str, Any]] = field(default_factory=list)
    relation_judge_calls: int = 0
    relation_judge_ms: float = 0.0
    meta_set: dict[str, Any] = field(default_factory=dict)
    meta_removed: set[str] = field(default_factory=set)
    notices: list[Any] | None = None
    document_merge: Any = None
    cancelled: bool = False


@dataclass(frozen=True)
class ExtractionProvenance:
    """Who made the extraction, and the settings of the run (`apply_extraction`).

    ``extraction_id`` is the row of ``extractions`` that the evidence rows point to. ``inbox_id`` and ``is_revision`` select the document merge candidate check (`D8`): ``is_revision`` is True when the document row existed before the ingest call. ``graph_only`` skips the contribution revisions and the automatic contribution. ``settings`` is the settings object of the run; with None the store runs ``recompute_personal_worldview`` in place of the theme match and the contribution hooks (`D20`). ``recorded_at`` is the time of the relations, the observations, and their evidence (`D24`).

    ``meta_finalizer`` gets the report after the graph writes and returns the provenance keys of ``documents.meta`` to set and the keys to remove (`D9`, `D18`); the store writes them before the hooks, thus the automatic contribution copies them. ``cancel_check`` returns a value that is not None to stop the run (`per_entity` mode only; the `atomic` mode refuses it). ``on_progress`` gets the progress messages.

    ``hook_db_path`` is the database file of the post-commit hooks in the `atomic` mode: the hooks, the notices, and the document merge candidate check run on a new connection to this file after the commit of the transaction. The `per_entity` mode runs them on ``conn`` and refuses a value.
    """

    path: PathName
    extraction_id: int | None
    inbox_id: int | None
    is_revision: bool
    graph_only: bool
    settings: Any
    recorded_at: float
    meta_finalizer: Callable[[StoreReport], tuple[Mapping[str, Any], tuple[str, ...]]]
    cancel_check: Callable[[], Any] | None
    on_progress: Callable[[str, str], None] | None
    hook_db_path: Path | None


def _write_meta(conn: sqlite3.Connection, plan: StorePlan, report: StoreReport, *, set_keys: Mapping[str, Any], remove_keys: Sequence[str], commit: bool) -> None:
    dbm.replace_document_meta_keys(conn, plan.document.id, set_keys=set_keys, remove_keys=remove_keys, kb_id=plan.kb_id, commit=commit)
    for key in remove_keys:
        report.meta_set.pop(key, None)
        report.meta_removed.add(key)
    for key, value in set_keys.items():
        report.meta_set[key] = value
        report.meta_removed.discard(key)


def _drop_relation(report: StoreReport, index: int, code: str) -> None:
    report.relations_rejected += 1
    report.relations_dropped.append((index, code))


def _resolved_endpoint(conn: sqlite3.Connection, *, kb_id: int, resolved: Mapping[int, Entity], index: int | None, ref_id: str | None) -> Entity | None:
    if index is not None:
        return resolved.get(index)
    if ref_id is not None:
        return dbm.get_entity(conn, ref_id, kb_id=kb_id)
    return None


def _relation_side(ent: Entity) -> dict[str, Any]:
    return {"name": ent.name, "type": ent.type, "aliases": list(ent.aliases), "observations": list(ent.observations)}


def apply_extraction(conn: sqlite3.Connection, plan: StorePlan, judgements: JudgementSource, *, provenance: ExtractionProvenance, commit_mode: CommitMode, vstore: VectorStore, embedder: EntityEmbedder) -> StoreReport:
    """Write the store plan of one extraction (EXTRACTION_PATH_PARITY_DESIGN.md Section 9.2).

    Mode ``per_entity`` (API path): the observations of each entity are one commit, and no write transaction stays open across a call of a port (an embedding or a judgement can call a provider). The function asks ``judgements`` at the points where the resolver and the cross-link step ask (interpretation 9). After a cancel it writes the decisions that it has into ``meta.resolution_log`` and returns a report with ``cancelled`` True. The last step is the document merge candidate check (`D8`), after a commit.

    Mode ``atomic`` (agent path): ``conn`` is a connection with ``commit_atomic`` (``client_extraction._AtomicConnection``) and an open transaction that the caller started. All writes of the graph and of ``meta`` are in that transaction; the function calls ``commit_atomic`` after the last write. The post-commit hooks, the notices, and the document merge candidate check then run on a new connection to ``provenance.hook_db_path``; a failure there writes a warning and never changes the committed writes. The mode refuses a port that calls a provider (`AED4-rev`), a ``cancel_check``, and a provenance without ``hook_db_path`` (``ValueError``). The function never calls ``rollback`` in this mode: it raises the error, and the caller rolls back the transaction.

    An entity with an envelope reference (``referenced_entity_id``) merges into the stored entity (`build_merged_referenced_entity`, `D5` until `PP3`): the resolver does not run for it, and the merge is not in ``meta.resolution_log``.

    ``ExtractionStoreError``: 422 ``bridge_homonym_disjoint_blocked`` when a resolved entity has a type that the class check of a bridge target refuses (`D26`); 422 ``unknown_entity_reference`` when a referenced entity is not in the knowledge base. In mode ``per_entity`` the function rolls back the writes that it did not commit.
    """
    if commit_mode == "atomic":
        if judgements.calls_provider:
            raise ValueError("The commit mode 'atomic' refuses a judgement port that calls an LLM provider (AED4-rev).")
        if provenance.cancel_check is not None:
            raise ValueError("The commit mode 'atomic' refuses a cancel_check: the transaction has no partial result.")
        if provenance.hook_db_path is None:
            raise ValueError("The commit mode 'atomic' needs hook_db_path: the hooks run on a new connection after the commit.")
        if not callable(getattr(conn, "commit_atomic", None)) or not conn.in_transaction:
            raise ValueError("The commit mode 'atomic' needs a connection with commit_atomic and an open transaction.")
    elif commit_mode == "per_entity":
        if provenance.hook_db_path is not None:
            raise ValueError("The commit mode 'per_entity' runs the hooks on the same connection and refuses hook_db_path.")
    else:
        raise ValueError(f"unknown commit mode: {commit_mode!r}")

    kb_id = plan.kb_id
    doc_id = plan.document.id
    settings = provenance.settings
    on_progress = provenance.on_progress
    report = StoreReport()
    shadows = judgements.resolver_shadows()

    def _cancelled() -> bool:
        return provenance.cancel_check is not None and provenance.cancel_check() is not None

    def _stop() -> StoreReport:
        # The decisions of the stored entities go into `meta.resolution_log`, thus the rollback of the caller can undo their merges.
        partial = [d for r in report.resolution_results if (d := r.decision) is not None]
        if partial:
            _write_meta(conn, plan, report, set_keys={"resolution_log": [d.to_dict() for d in partial], "has_decision_stream": True}, remove_keys=(), commit=True)
        report.cancelled = True
        return report

    total_entities = len(plan.entities)
    if on_progress:
        on_progress("지식 그래프 엔티티 해소/병합", f"추출된 엔티티 {total_entities}개")
    emit_progress(f"지식 그래프 엔티티 해소/병합 ({total_entities}개)")
    if _cancelled():
        return _stop()

    resolved: dict[int, Entity] = {}
    for entity in plan.entities:
        if _cancelled():
            return _stop()
        if entity.proposed_type is not None:
            dbm.log_proposal(conn, "entity_type", entity.proposed_type, context=entity.name, document_id=doc_id, kb_id=kb_id)
            report.proposals += 1

        def _on_judge_candidate(name1: str, name2: str, _position: int = entity.index + 1) -> None:
            if on_progress:
                on_progress("엔티티 LLM 동일체 판정", f"[{_position}/{total_entities}] '{name1}' ↔ '{name2}'")

        target_vec = embedder.target_vec(entity)
        res: ResolutionResult | None = None
        if entity.referenced_entity_id is not None:
            ent, created = _merge_referenced_entity(conn, vstore, plan, entity, embedder=embedder, report=report), False
        else:
            res = resolve_or_create(conn, vstore, name=entity.name, etype=entity.etype, aliases=list(entity.aliases), observations=list(entity.observations), document_id=doc_id, embed_fn=embedder.embed_fn(entity), judge_fn=judgements.same_entity_fn(plan, entity), provisional=entity.type_provisional, on_judge=_on_judge_candidate, shadow=shadows.jev if shadows is not None else None, decisions_shadow=shadows.decisions if shadows is not None else None, context_fn=shadows.context_fn if shadows is not None else None, judge_workers=judgements.entity_judge_workers, kb_id=kb_id, embed_model=embedder.pin.model, embed_provider=embedder.pin.provider, provider=embedder.provider, target_vec=list(target_vec) if target_vec is not None else None, fail_on_target_error=embedder.fail_on_target_error, worldview=_resolver_worldview(plan))
            ent, created = res.entity, res.created
            report.resolution_results.append(res)
        resolved[entity.index] = ent
        report.resolved_entity_ids[entity.index] = ent.id
        for obs_text in entity.observations:
            obs_prop = dbm.upsert_proposition(conn, kb_id=kb_id, subject_entity_id=ent.id, predicate="observation", object_entity_id=None, literal_text=obs_text, origin="asserted", provisional=entity.observation_provisional, confidence=1.0, recorded_at=provenance.recorded_at, commit=False)
            dbm.add_proposition_evidence(conn, proposition_id=str(obs_prop["id"]), kb_id=kb_id, document_id=doc_id, extraction_id=provenance.extraction_id, recorded_at=provenance.recorded_at, commit=False)
        # The observations of one entity are one commit. The next entity calls the ports (embedding, judgement), and no write transaction stays open across a provider call.
        conn.commit()
        if created:
            report.entities_created += 1
            report.new_entity_names.append(ent.name)
        else:
            report.entities_linked += 1
            report.linked_entity_names.append(ent.name)
        if res is not None and res.decision is not None:
            dec = res.decision
            # The progress callback also takes a dict event (the decision stream of the job view).
            decision_event: Any = {"stage": "decision", "entity": dec.entity, "decision": dec.decision, "candidate": dec.candidate, "score": dec.score, "reason": dec.reason}
            emit_progress(decision_event)

    # Decision Stream (`meta.resolution_log`) and the heatmap matrix: one fixed key set on each run (`D18`).
    decisions = [d for r in report.resolution_results if (d := r.decision) is not None]
    report.decisions = decisions
    if decisions and shadows is not None and (shadows.jev is not None or shadows.decisions is not None):
        from ..store import pair_review

        pair_review.enqueue_results(conn, kb_id=kb_id, document_id=doc_id, results=report.resolution_results)
    decision_keys: dict[str, Any] = {"resolution_log": [d.to_dict() for d in decisions], "has_decision_stream": bool(decisions)}
    decision_removed: list[str] = []
    if plan.entities:
        from ..extract.decision import evaluate_decision_matrix

        extracted_names = list(dict.fromkeys(entity.name for entity in plan.entities))
        candidate_map: dict[str, Any] = {}
        for dec in decisions:
            if dec.candidate and dec.candidate not in candidate_map:
                cand_ent = None
                if dec.target_entity_id:
                    cand_ent = dbm.get_entity(conn, dec.target_entity_id, kb_id=kb_id)
                if not cand_ent:
                    for found in dbm.find_entities_by_name_or_alias(conn, dec.candidate, kb_id=kb_id):
                        cand_ent = found
                        break
                candidate_map[dec.candidate] = cand_ent if cand_ent else dec.candidate

        for res in report.resolution_results:
            rel_cands = (res.relational_candidates or []) + (res.multihop_candidates or [])
            for owner_id, _ in rel_cands:
                if len(candidate_map) >= 30:
                    break
                cand_ent = dbm.get_entity(conn, owner_id, kb_id=kb_id)
                if cand_ent and cand_ent.name not in candidate_map:
                    candidate_map[cand_ent.name] = cand_ent

        all_cands = dbm.all_entities(conn, kb_id=kb_id)
        for cand in all_cands:
            if len(candidate_map) >= 30:
                break
            if cand.name not in candidate_map:
                candidate_map[cand.name] = cand

        final_candidates: list[Any] = list(candidate_map.values())[:30] if candidate_map else (list(all_cands[:30]) if all_cands else list(extracted_names))
        mat_data = evaluate_decision_matrix(settings=settings, document_id=doc_id, extracted_entities=list(extracted_names), candidate_entities=final_candidates, decisions=decisions)
        report.heatmap_matrix = mat_data.to_dict()
        decision_keys["heatmap_matrix"] = report.heatmap_matrix
    else:
        decision_removed.append("heatmap_matrix")
    _write_meta(conn, plan, report, set_keys=decision_keys, remove_keys=decision_removed, commit=True)
    if report.heatmap_matrix is not None:
        heatmap_event: Any = {"stage": "heatmap_matrix", "matrix": report.heatmap_matrix}
        emit_progress(heatmap_event)

    if _cancelled():
        return _stop()

    if on_progress:
        on_progress("관계(Relation) 검증 및 적재", f"총 {len(plan.relations)}개 관계")
    emit_progress(f"관계(Relation) 검증 및 적재 ({len(plan.relations)}개)")

    # The plan picked the endpoints (`D15`). The store validates each relation again with the resolved entities, because a merge can change an endpoint (`D17`): a relation that fails is dropped and counted.
    for rel in plan.relations:
        src = _resolved_endpoint(conn, kb_id=kb_id, resolved=resolved, index=rel.source_index, ref_id=rel.source_ref_id)
        tgt = _resolved_endpoint(conn, kb_id=kb_id, resolved=resolved, index=rel.target_index, ref_id=rel.target_ref_id)
        if rel.verdict == "drop_endpoint" or src is None or tgt is None:
            _drop_relation(report, rel.index, "dangling_relation_endpoint")
            continue
        if src.id == tgt.id:
            _drop_relation(report, rel.index, "relation_self_loop")
            continue
        try:
            ev = tbox_inference.validate_edge_for_commit(conn, kb_id=kb_id, source_id=src.id, target_id=tgt.id, rel_type=rel.rtype, source_type=src.type, target_type=tgt.type, provisional=rel.proposed_type is not None, check_cycle=True)
        except tbox_inference.TBoxValidationError as exc:
            _drop_relation(report, rel.index, exc.code)
            continue
        if rel.proposed_type is not None:
            dbm.log_proposal(conn, "relation_type", rel.proposed_type, context=f"{rel.source_name}->{rel.target_name}", document_id=doc_id, kb_id=kb_id)
            report.proposals += 1
        # The id prefix and the confidence are the defaults of `Relation` on both paths (`D1`, `D24`).
        relation = Relation(type=ev.canonical_type, source_id=src.id, target_id=tgt.id, sources=[doc_id], provisional=ev.provisional, created_at=provenance.recorded_at)
        if dbm.upsert_relation(conn, relation, kb_id=kb_id, origin="asserted", valid_from=ev.valid_from, valid_to=ev.valid_to, extraction_id=provenance.extraction_id, commit=True):
            report.relations_added += 1
        tbox_inference.materialize_symmetry_for_edge(conn, kb_id=kb_id, source_id=src.id, target_id=tgt.id, rel_type=ev.canonical_type, confidence=relation.confidence, provisional=ev.provisional, valid_from=ev.valid_from, valid_to=ev.valid_to, sources=[doc_id], commit=False)
    if plan.relations or plan.entities:
        tbox_inference.detect_and_tag_contradictions(conn, kb_id=kb_id, dry_run=False, commit=False)
    # The writes after the last relation (the items of the pair review, the symmetric edges, the contradiction tags) are one commit. The relationship judgement below asks the port, and no write transaction stays open across a provider call.
    conn.commit()

    # Cross-link relations (`D6`): the relational candidates of the resolver become questions to the port.
    relation_shadow_record: dict[str, Any] | None = None
    enable_linking = getattr(settings, "enable_relation_linking", True)
    if enable_linking and judgements.answers_relationships and report.resolution_results:
        gstore = GraphStore(conn, kb_id=kb_id)
        max_per_ent = getattr(settings, "max_relation_judges_per_entity", 3)
        max_per_doc = getattr(settings, "max_relation_judges_per_doc", 10)

        cross_candidates: list[tuple[Entity, str, float]] = []
        for r_res in report.resolution_results:
            e_node = r_res.entity
            for cand_id, score in r_res.relational_candidates[:max_per_ent]:
                if cand_id and cand_id != e_node.id:
                    cross_candidates.append((e_node, cand_id, score))

        seen_pairs = set()
        unique_candidates: list[tuple[Entity, str, float]] = []
        for e_node, cand_id, score in cross_candidates:
            pair_key = (min(e_node.id, cand_id), max(e_node.id, cand_id))
            if pair_key in seen_pairs:
                continue
            seen_pairs.add(pair_key)
            if gstore.has_edge(e_node.id, cand_id, bidirectional=True):
                continue
            unique_candidates.append((e_node, cand_id, score))

        unique_candidates.sort(key=lambda x: x[2], reverse=True)
        eval_candidates = unique_candidates[:max_per_doc]

        if eval_candidates:
            if _cancelled():
                return _stop()
            if on_progress:
                on_progress("전역 지식 관계(Cross-link) 판정", f"후보 {len(eval_candidates)}쌍 평가")
            emit_progress(f"전역 지식 관계(Cross-link) 판정 ({len(eval_candidates)}쌍)")

            relation_context = f"문서: {plan.document.title or doc_id}\n초록: {plan.summary[:300]}"
            eval_items: list[tuple[Entity, Entity, float, RelationJudgementRequest]] = []
            for e_node, cand_id, score in eval_candidates:
                cand = dbm.get_entity(conn, cand_id, kb_id=kb_id)
                if cand is not None:
                    eval_items.append((e_node, cand, score, build_relation_request(e_node, cand, score, context=relation_context)))

            def _evaluate_candidate(item: tuple[Entity, Entity, float, RelationJudgementRequest]) -> tuple[Entity, Entity, RelationJudgement | None, float]:
                e_node, cand, score, request = item
                if on_progress:
                    on_progress("관계 판정기 질의", f"'{e_node.name}' ↔ '{cand.name}' (유사도 {score:.2f})")
                judge_started = time.perf_counter()
                judgement = judgements.relationship(request)
                return (e_node, cand, judgement, round((time.perf_counter() - judge_started) * 1000.0, 1))

            # The shadow asks about the same pairs in one request, before the judge calls start, and only records the answers (DECISIONS_SHADOW_DESIGN.md Section 4.2)
            decisions_shadow = shadows.decisions if shadows is not None else None
            relation_shadow_call = None
            if shadows is not None and decisions_shadow is not None and eval_items:
                relation_shadow_call = decisions_shadow.submit_relations([(_relation_side(e_node), _relation_side(cand)) for e_node, cand, _, _ in eval_items], context=relation_context, worldview=shadows.worldview)

            rel_judge_started = time.perf_counter()
            max_workers = min(len(eval_items), judgements.relation_judge_workers)
            if max_workers > 1 and len(eval_items) > 1:
                with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
                    judged_results = list(executor.map(_evaluate_candidate, eval_items))
            else:
                judged_results = [_evaluate_candidate(item) for item in eval_items]
            report.relation_judge_ms = (time.perf_counter() - rel_judge_started) * 1000.0
            report.relation_judge_calls = len(eval_items)

            relation_shadow_answers: list[dict[str, Any] | None] = []
            if decisions_shadow is not None and relation_shadow_call is not None:
                relation_shadow_record, relation_shadow_answers = decisions_shadow.collect_relations(relation_shadow_call)

            for pair_idx, (e_node, cand, judgement, judge_ms) in enumerate(judged_results):
                log_entry: dict[str, Any] = {"a_id": e_node.id, "a_name": e_node.name, "a_type": e_node.type, "b_id": cand.id, "b_name": cand.name, "b_type": cand.type, "score": eval_items[pair_idx][2], "timestamp": time.time(), "judge": {"status": "error", "judge_ms": judge_ms}, "edge_added": False}
                if pair_idx < len(relation_shadow_answers) and relation_shadow_answers[pair_idx] is not None:
                    log_entry["shadow"] = relation_shadow_answers[pair_idx]
                report.relation_log.append(log_entry)
                if judgement is not None:
                    log_entry["judge"] = {"status": "ok", "has_relation": bool(judgement.has_relation), "relation_type": judgement.relation_type, "direction": judgement.direction, "confidence": judgement.confidence, "reason": str(judgement.reason or "")[:RELATION_LOG_REASON_MAX], "judge_ms": judge_ms}
                if judgement and judgement.has_relation and judgement.relation_type:
                    rtype, _ = classify_relation_type(judgement.relation_type)
                    log_entry["judge"]["relation_class"] = rtype
                    if judgement.direction == "backward":
                        s_id, t_id = cand.id, e_node.id
                        s_name, t_name = cand.name, e_node.name
                    else:
                        s_id, t_id = e_node.id, cand.id
                        s_name, t_name = e_node.name, cand.name

                    # strict: the TBox refusal has a code for the record; the edge result is that of a call that is not strict
                    try:
                        added_rel = gstore.add_edge(s_id, t_id, rtype, confidence=judgement.confidence, sources=[doc_id], origin="cross_linked", materialize_symmetry=(judgement.direction != "bidirectional"), strict=True)
                    except tbox_inference.TBoxValidationError as exc:
                        added_rel = None
                        log_entry["edge_reject"] = exc.code
                    except ValueError:
                        added_rel = None
                        log_entry["edge_reject"] = "entity_missing"
                    if added_rel is not None:
                        log_entry["edge_added"] = True
                        report.relations_added += 1
                        report.cross_relations_added += 1
                        report.cross_linked_relations.append(f"{s_name} -> {t_name} ({rtype})")
                        if judgement.direction == "bidirectional":
                            gstore.add_edge(t_id, s_id, rtype, confidence=judgement.confidence, sources=[doc_id], origin="cross_linked", materialize_symmetry=True)

    # The record of the relation judgements of this run replaces the record of an earlier run (DECISIONS_SHADOW_DESIGN.md Section 4.1, `D18`).
    relation_keys: dict[str, Any] = {}
    relation_removed: list[str] = []
    if report.relation_log:
        relation_keys["relation_log"] = report.relation_log
    else:
        relation_removed.append("relation_log")
    if relation_shadow_record is not None:
        relation_keys["relation_shadow"] = relation_shadow_record
    else:
        relation_removed.append("relation_shadow")
    _write_meta(conn, plan, report, set_keys=relation_keys, remove_keys=relation_removed, commit=True)

    # The provenance keys (`D9`) are written before the hooks: the automatic contribution copies `meta`.
    provenance_keys, provenance_removed = provenance.meta_finalizer(report)
    if _cancelled():
        return _stop()
    for entity in plan.entities:
        resolved_ent = resolved.get(entity.index)
        if resolved_ent is None:
            continue
        for vbt in entity.bridge_targets:
            if not layer_lexicon.is_bridge_class_compatible(resolved_ent.type, vbt.target_entity_type, vbt.bridge_kind):
                if commit_mode == "per_entity":
                    conn.rollback()
                raise ExtractionStoreError(422, "bridge_homonym_disjoint_blocked", f"resolved entity {resolved_ent.name!r} ({resolved_ent.type}) is incompatible with target type {vbt.target_entity_type!r}", field=f"entities[{entity.index}].bridge_targets")
            layer_bridges.upsert_bridge(conn, source_kb_id=int(kb_id), source_entity_id=resolved_ent.id, source_document_id=doc_id, target_theme_id=vbt.target_theme_id, target_kb_id=vbt.target_kb_id, resolved_target_kb_id=vbt.resolved_target_kb_id, resolved_target_entity_id=vbt.resolved_target_entity_id, target_norm_name=vbt.target_norm_name, target_entity_type=vbt.target_entity_type, bridge_kind=vbt.bridge_kind, origin="ingest_grounded", status="active", confidence=1.0, now=provenance.recorded_at)
    _write_meta(conn, plan, report, set_keys=dict(provenance_keys), remove_keys=provenance_removed, commit=True)

    if commit_mode == "per_entity":
        _run_post_commit_hooks(conn, plan, report, provenance)
        return report

    # Mode `atomic`: the writes of the run are one commit. The hooks run on a new connection, thus a failure of a hook cannot change the committed writes (`D21`).
    getattr(conn, "commit_atomic")()
    hook_db_path = provenance.hook_db_path
    assert hook_db_path is not None
    try:
        hook_conn = dbm.connect_existing(hook_db_path)
    except Exception as exc:  # noqa: BLE001 - the extraction is committed; the hooks are side jobs
        logging.getLogger("claire.extraction_store").warning("post-commit hooks of document %s did not start: %s: %s", doc_id, type(exc).__name__, exc)
        return report
    try:
        _run_post_commit_hooks(hook_conn, plan, report, provenance)
    except Exception as exc:  # noqa: BLE001 - the extraction is committed; the hooks are side jobs
        logging.getLogger("claire.extraction_store").warning("post-commit hooks of document %s failed: %s: %s", doc_id, type(exc).__name__, exc)
    finally:
        hook_conn.close()
    return report


def _resolver_worldview(plan: StorePlan) -> Literal["real", "fictional"]:
    return "fictional" if plan.worldview == "fictional" else "real"


def _run_post_commit_hooks(conn: sqlite3.Connection, plan: StorePlan, report: StoreReport, provenance: ExtractionProvenance) -> None:
    """The post-commit hooks in one order on both paths (`D20`), then the document merge candidate check (`D8`). ``conn`` has no open transaction of the store."""
    kb_id = plan.kb_id
    doc_id = plan.document.id
    settings = provenance.settings
    if not provenance.graph_only and settings is not None:
        start_contribution_revisions(conn, settings, kb_id=kb_id, document_id=doc_id)
    if settings is not None:
        match_document_theme(conn, kb_id=kb_id, document_id=doc_id)
    else:
        recompute_personal_worldview_after_ingest(conn, kb_id=kb_id, document_id=doc_id)
    from ..collaboration.campaign import notices_for_ingest

    report.notices = notices_for_ingest(conn, kb_id=kb_id, document_id=doc_id)
    conn.commit()
    # The refused aliases of a merge into a referenced entity are not decisions of the resolver; only Detect reads them (ALIAS_CORRECTION_DESIGN.md Section 7).
    detect_alias_corrections_after_ingest(conn, kb_id=kb_id, document_id=doc_id, decisions=[*report.decisions, *report.alias_hook_decisions], extra_entity_ids=list(report.referenced_entity_ids))
    detect_bridge_suggestions_after_ingest(conn, kb_id=int(kb_id), document_id=doc_id)
    if not provenance.graph_only and settings is not None:
        auto_contribute_document(conn, settings, kb_id=kb_id, document_id=doc_id)
    # The document merge candidate check does not run while a transaction is open (`D8`).
    conn.commit()
    report.document_merge = run_document_merge_candidate_check(conn, kb_id=kb_id, document_id=doc_id, inbox_id=provenance.inbox_id, is_revision=provenance.is_revision)


def build_merged_referenced_entity(conn: sqlite3.Connection, existing_ent: Entity, *, kb_id: int, clean_name: str, clean_aliases: list[str], clean_obs: list[str], doc_id: str, provisional: bool, worldview: Literal["real", "fictional"]) -> tuple[Entity, list[dict[str, str]]]:
    """Merge the extraction into an entity that the agent named by ID. The alias rules are the rules of the resolver merge (ALIAS_CORRECTION_DESIGN.md Sections 9.3 and 15): an excluded alias is not added, and an alias that is the name of another entity of the knowledge base is refused. A worldview that is not ``real`` removes ``same_as``. Return the entity and the refused aliases (``{"alias", "other_id"}``). No writes."""
    excluded = alias_store.excluded_norms(conn, kb_id, existing_ent.id)
    merged_aliases = list(dict.fromkeys(existing_ent.aliases))
    refused: list[dict[str, str]] = []
    for a in dict.fromkeys([clean_name, *clean_aliases]):
        if not a or a == existing_ent.name or a in merged_aliases:
            continue
        a_norm = normalize_name(a)
        if a_norm in excluded:
            continue
        other = collision_other(conn, kb_id, a_norm, existing_ent.id)
        if other is not None:
            refused.append({"alias": a, "other_id": other})
            continue
        merged_aliases.append(a)
    if existing_ent.name in merged_aliases:
        merged_aliases.remove(existing_ent.name)
    merged_obs = list(dict.fromkeys([*existing_ent.observations, *clean_obs]))
    merged_sources = list(dict.fromkeys([*existing_ent.sources, doc_id]))
    merged_props = dict(existing_ent.props or {})
    if worldview != "real":
        merged_props.pop("same_as", None)
    return Entity(id=existing_ent.id, type=existing_ent.type, name=existing_ent.name, aliases=merged_aliases, props=merged_props, observations=merged_obs, sources=merged_sources, provisional=existing_ent.provisional or provisional, created_at=existing_ent.created_at), refused


def _merge_referenced_entity(conn: sqlite3.Connection, vstore: VectorStore, plan: StorePlan, entity: PlannedEntity, *, embedder: EntityEmbedder, report: StoreReport) -> Entity:
    """Write the merge of one entity into the stored entity of its envelope reference, with its embeddings in the active and the target space. The refused aliases go to the alias correction Detect after the commit (`StoreReport.alias_hook_decisions`)."""
    ref_id = entity.referenced_entity_id
    assert ref_id is not None
    item = f"entities[{entity.index}].entity_id"
    existing = dbm.get_entity(conn, ref_id, kb_id=plan.kb_id)
    if existing is None:
        raise ExtractionStoreError(422, "unknown_entity_reference", f"{item}: the entity {ref_id!r} is not an entity of the knowledge base.", field=item)
    updated, refused = build_merged_referenced_entity(conn, existing, kb_id=plan.kb_id, clean_name=entity.name, clean_aliases=list(entity.aliases), clean_obs=list(entity.observations), doc_id=plan.document.id, provisional=entity.type_provisional, worldview=_resolver_worldview(plan))
    dbm.upsert_entity(conn, updated, kb_id=plan.kb_id)
    embed = embedder.embed_fn(entity)
    target_vec = embedder.target_vec(entity)
    sync_entity_space_embeddings(conn, vstore, embedder.provider, updated, kb_id=plan.kb_id, primary_vec=embed() if embed is not None else None, primary_pin=embedder.pin, target_vec=list(target_vec) if target_vec is not None else None, write_active=True, fail_on_target_error=embedder.fail_on_target_error)
    report.referenced_entity_ids.append(updated.id)
    if refused:
        report.alias_hook_decisions.append(ResolutionDecision(entity=entity.name, stage="referenced_entity", decision="MERGE", target_entity_id=updated.id, reason="The agent named the entity by ID.", rollback_payload={REFUSED_ALIASES_KEY: refused}))
    return updated


def detect_bridge_suggestions_after_ingest(conn: sqlite3.Connection, *, kb_id: int, document_id: str) -> None:
    """Run non-fatal post-commit bridge suggestion scan with zero LLM calls."""
    if conn.in_transaction:
        logging.getLogger("claire.layer_lexicon").warning("bridge suggestion scan for %s did not run: open transaction", document_id)
        return
    try:
        layer_lexicon.detect_bridge_suggestions(conn, kb_id=int(kb_id), document_id=document_id)
        conn.commit()
    except Exception as exc:  # noqa: BLE001
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        logging.getLogger("claire.layer_lexicon").warning("bridge suggestion scan for %s failed: %s: %s", document_id, type(exc).__name__, exc)


def run_document_merge_candidate_check(conn: sqlite3.Connection, *, kb_id: int, document_id: str, inbox_id: int | None, is_revision: bool) -> Any:
    """Run non-fatal deterministic merge candidate detection after ingest or revision. Return the result of the check, or None when it did not run or failed."""
    if conn.in_transaction:
        logging.getLogger("claire.document_merge").warning("document merge candidate check for %s did not run: open transaction", document_id)
        return None
    from ..extract.document_merge import post_ingest_candidate_check, post_revision_candidate_check

    if is_revision:
        return post_revision_candidate_check(conn, kb_id=kb_id, document_id=document_id, inbox_id=inbox_id)
    return post_ingest_candidate_check(conn, kb_id=kb_id, document_id=document_id, inbox_id=inbox_id)


def detect_alias_corrections_after_ingest(conn: sqlite3.Connection, *, kb_id: int, document_id: str, decisions: list[Any], extra_entity_ids: list[str] | None = None) -> None:
    """After the ingest of a document is complete, run Detect of the alias correction on the entities that the document merged or created, and make a case for each refused alias (ALIAS_CORRECTION_DESIGN.md Section 7, Section 15 rule 4). No model call. A failure never fails the ingest: it rolls back its own uncommitted writes and writes a warning. The connection must have no open transaction (else a warning, and Detect does not run)."""
    if conn.in_transaction:
        # Detect commits its cases; it must not commit or roll back the writes of the caller.
        logging.getLogger("claire.alias_correction").warning("alias correction Detect after the ingest of document %s did not run: the connection has an open transaction", document_id)
        return
    try:
        from ..extract.alias_correction import detect_after_ingest

        started = time.perf_counter()
        result = detect_after_ingest(conn, kb_id, decisions or [], extra_entity_ids=extra_entity_ids or [])
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        if result.created:
            logging.getLogger("claire.alias_correction").info("alias correction: document %s made %d case(s) in knowledge base %s (%.1f ms)", document_id, len(result.created), kb_id, elapsed_ms)
    except Exception as exc:  # noqa: BLE001 - Detect is a side job of the ingest
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        logging.getLogger("claire.alias_correction").warning("alias correction Detect after the ingest of document %s failed: %s: %s", document_id, type(exc).__name__, exc)


def auto_contribute_document(conn: sqlite3.Connection, settings: Any, *, kb_id: int, document_id: str) -> None:
    """After the extraction of a new document of a personal knowledge base, fulfill any pending one-stop target KB contribution and run the automatic rule of its account for this document (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 9.9 rule 4). The merge jobs run after the service job. A failure here never fails the ingest. The canonical origin of the settings lets the run send offers to shared knowledge bases of other servers (KNOWLEDGE_FEDERATION_DESIGN.md Section 12.3)."""
    try:
        row = conn.execute("SELECT is_personal, account_id FROM knowledge_bases WHERE id=?", (int(kb_id),)).fetchone()
        if row is None or not row[0] or row[1] is None:
            return
        account_id = int(row[1])
        doc_row = conn.execute("SELECT meta FROM documents WHERE id=? AND kb_id=?", (document_id, int(kb_id))).fetchone()
        if doc_row is not None and doc_row[0]:
            try:
                meta = json.loads(doc_row[0]) if isinstance(doc_row[0], str) else {}
            except Exception:  # noqa: BLE001
                meta = {}
            pending_target = meta.pop("pending_target_kb_number", None) if isinstance(meta, dict) else None
            if pending_target:
                conn.execute("UPDATE documents SET meta=? WHERE id=? AND kb_id=?", (json.dumps(meta, ensure_ascii=False), document_id, int(kb_id)))
                conn.commit()
                try:
                    from ..accounts import kb_access
                    from ..collaboration import contributions
                    from ..core import ids
                    from ..store import kb_collab

                    target_num = ids.parse_public_id(str(pending_target).strip())
                    t_row = conn.execute("SELECT id, is_personal, is_public, state FROM knowledge_bases WHERE number=?", (target_num,)).fetchone()
                    if t_row is not None and int(t_row["is_personal"] or 0) == 0 and str(t_row["state"] or "active") == "active":
                        target_kb_id = int(t_row["id"])
                        acc_row = conn.execute("SELECT role FROM accounts WHERE id=?", (account_id,)).fetchone()
                        is_admin = bool(acc_row is not None and str(acc_row["role"] or "") == "admin")
                        mem_row = kb_collab.get_membership(conn, target_kb_id, account_id)
                        membership = None if mem_row is None else (str(mem_row["role"]), str(mem_row["state"]))
                        actor = kb_access.Actor(account_id=account_id, scope="owner", is_admin=is_admin, membership=membership)
                        if kb_access.decide(is_personal=False, owner_account_id=None, is_public=bool(t_row["is_public"]), capability="contribute_direct", actor=actor, archived=False) == "allow":
                            is_reviewer = kb_access.decide(is_personal=False, owner_account_id=None, is_public=bool(t_row["is_public"]), capability="review", actor=actor, archived=False) == "allow"
                            approved, pending = contributions.direct_mode(conn, kb_id=target_kb_id, account_id=account_id, is_reviewer=is_reviewer, is_admin=is_admin)
                            contributions.contribute_direct(conn, kb_id=target_kb_id, source_kb_id=int(kb_id), source_document_id=document_id, contributor_account_id=account_id, approved=approved, pending=pending)
                            conn.commit()
                except Exception as pending_exc:  # noqa: BLE001
                    conn.rollback()
                    logging.getLogger("claire.auto_contribution").warning("pending one-stop contribution of document %s failed: %s", document_id, type(pending_exc).__name__)
        from ..collaboration import auto_contribution

        from ..collaboration.contributions import canonical_origin

        auto_contribution.run_account(conn, account_id, origin=None if settings is None else canonical_origin(settings), documents=[document_id])
    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        logging.getLogger("claire.auto_contribution").warning("automatic contribution of document %s failed: %s", document_id, type(exc).__name__)


def match_document_theme(conn: sqlite3.Connection, *, kb_id: int, document_id: str) -> None:
    """The theme match of a document of a personal knowledge base, after its extraction (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 8.5 rule 7). It makes no LLM call. A failure here never fails the ingest."""
    try:
        row = conn.execute("SELECT is_personal FROM knowledge_bases WHERE id=?", (int(kb_id),)).fetchone()
        if row is None or not row[0]:
            return
        if conn.execute("SELECT 1 FROM themes WHERE state='active' LIMIT 1").fetchone() is not None:
            from ..collaboration import theme_judgement

            theme_judgement.match_document(conn, kb_id=kb_id, document_id=document_id)
        else:
            worldview_mod.recompute_personal_worldview(conn, int(kb_id))
        conn.commit()
    except Exception as exc:  # noqa: BLE001
        logging.getLogger("claire.theme_judgement").warning("theme match of document %s failed: %s", document_id, type(exc).__name__)


def recompute_personal_worldview_after_ingest(conn: sqlite3.Connection, *, kb_id: int, document_id: str) -> None:
    """The hook of a run without settings (`D20`): only the worldview of a personal knowledge base is computed again, as the agent path did. A failure here never fails the ingest."""
    try:
        row = conn.execute("SELECT is_personal FROM knowledge_bases WHERE id=?", (int(kb_id),)).fetchone()
        if row is not None and int(row[0] or 0) == 1:
            worldview_mod.recompute_personal_worldview(conn, int(kb_id))
            conn.commit()
    except Exception as exc:  # noqa: BLE001
        logging.getLogger("claire.theme_judgement").warning("worldview of the knowledge base of document %s was not computed again: %s", document_id, type(exc).__name__)


def start_contribution_revisions(conn: sqlite3.Connection, settings: Any, *, kb_id: int, document_id: str) -> None:
    """The document has a new extraction. When it is the root of contributions and its content changed, their revisions start (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 9.5). The merge jobs run after the service job (``IngestService``). A failure here never fails the ingest."""
    try:
        if conn.execute("SELECT 1 FROM kb_contributions WHERE root_document_id=? LIMIT 1", (document_id,)).fetchone() is None:
            return
        from ..collaboration import contributions

        contributions.start_revisions(conn, Path(settings.data_dir), root_kb_id=kb_id, root_document_id=document_id)
    except Exception as exc:  # noqa: BLE001
        logging.getLogger("claire.contributions").warning("revisions of document %s did not start: %s", document_id, type(exc).__name__)


@dataclass(frozen=True)
class AllowedPathDifference:
    """One difference of the stored data that the transport makes necessary (EXTRACTION_PATH_PARITY_DESIGN.md Section 8 goal 3).

    ``scope`` lists the `PT2` selectors that the entry excludes from the comparison: ``<table>.<column>`` for a column of one row, ``meta.<key>`` for a key of ``documents.meta``, ``rows:<table>`` or ``rows:<table>[<column>=<value>]`` for the row set of a table (for ``proposition_evidence``, the column can also be a column of the proposition of the row), and ``dry_run.<code>`` for a code of the agent dry run. ``removed_by`` names the unit that removes the entry, or None for a permanent entry.

    ``judgement_scope`` lists the selectors (same syntax) that differ only when the judgement answers of the two paths differ (`D5` to `D7`, until `PP3` gives the agent path the same answers). The main `PT2` comparison, where the judges of the API path say no, does not exclude them; only a variant test whose judge says yes excludes the ``judgement_scope`` of its entry.
    """

    diff_ids: tuple[str, ...]
    what: str
    scope: tuple[str, ...]
    reason: str
    removed_by: str | None
    judgement_scope: tuple[str, ...] = ()


ALLOWED_PATH_DIFFERENCES: tuple[AllowedPathDifference, ...] = (
    AllowedPathDifference(diff_ids=("D25",), what="The extraction row records who made the content: the provider name, the model, the prompt version, and the raw response (provider JSON on the API path; payload dump and client provenance on the agent path).", scope=("extractions.provider", "extractions.model", "extractions.prompt_version", "extractions.raw_response"), reason="Provenance of the content.", removed_by=None),
    AllowedPathDifference(diff_ids=("provenance.origin_meta",), what="Only the agent path writes `meta.extraction_origin` and `meta.client_extraction`. The inbox row records the extraction mode (`provider` or `client`), and the lineage of the primary rendition records the provider (the API provider or `agent_client`).", scope=("meta.extraction_origin", "meta.client_extraction", "raw_inbox.extraction_mode", "document_renditions.model_lineage"), reason="Provenance of the agent client (AED).", removed_by=None),
    AllowedPathDifference(diff_ids=("D9",), what="Only the API path writes `meta.model_lineage`.", scope=("meta.model_lineage",), reason="The agent path has no server model stage.", removed_by=None),
    AllowedPathDifference(diff_ids=("effort",), what="Only the API path writes `meta.applied_effort` and `meta.full_content`.", scope=("meta.applied_effort", "meta.full_content"), reason="The agent path has no effort control (Section 6.3, Section 10).", removed_by=None),
    AllowedPathDifference(diff_ids=("envelope.payload_format",), what="The agent path checks the envelope of an untrusted payload (framing, strict schema, AsciiDoc lint, evidence spans, claims, renditions) and keeps the envelope keys `meta.focus` and `meta.lang`; the API path writes the body with a separate provider call.", scope=("meta.focus", "meta.lang"), reason="Server protection for an untrusted payload (AED9, Section 9.2).", removed_by=None),
    AllowedPathDifference(diff_ids=("envelope.summary_format",), what="The agent dry run refuses an empty summary, a `[MOCK]` placeholder, and Markdown or AsciiDoc markup in the summary.", scope=("dry_run.summary_empty", "dry_run.summary_mock_placeholder", "dry_run.summary_markup_leak"), reason="Format checks of the payload (interpretation 6).", removed_by=None),
    AllowedPathDifference(diff_ids=("D3",), what="A relation that breaks the domain or the range: the agent dry run gives an error; the API path drops the relation.", scope=("dry_run.tbox_domain_violation",), reason="Owner decision PO7 (a): AED9 Layer 4 stays an interactive gate. A corrected payload gives the same graph.", removed_by=None),
    AllowedPathDifference(diff_ids=("D11",), what="An entity type that is an abstract TBox class: the agent dry run gives the error `tbox_abstract_class`; the API path stores the entity as provisional with that type.", scope=("dry_run.tbox_abstract_class",), reason="A TBox rule, the same class as D3 (Section 6.4).", removed_by=None),
    AllowedPathDifference(diff_ids=("D12",), what="Item checks of the agent dry run that the API path does as a drop or as a refusal of the resolver.", scope=("dry_run.entity_name_invalid", "dry_run.invalid_proposed_type", "dry_run.invalid_observation", "dry_run.invalid_alias", "dry_run.invalid_entity_id", "dry_run.unknown_entity_reference", "dry_run.cross_kb_entity_reference", "dry_run.incompatible_entity_type", "dry_run.duplicate_entity_type_conflict", "dry_run.hard_invariant_violation", "dry_run.relation_self_loop", "dry_run.tbox_cycle_detected", "dry_run.dangling_relation_endpoint", "dry_run.claim_empty", "dry_run.claim_too_long", "dry_run.claim_invalid_markup"), reason="Interactive gate. A corrected payload gives the same graph; PT2 checks this.", removed_by=None),
    AllowedPathDifference(diff_ids=("D21",), what="Transaction and embedding mechanics: partial writes after a failure (API) against none (agent); lazy against precomputed embeddings; `fail_on_target_error`. The vector of an entity that the agent names by `entity_id` is in the judgement scope of `D5`.", scope=(), reason="No open transaction across a provider call (`per_entity`), against an atomic commit (`atomic`).", removed_by=None),
    AllowedPathDifference(diff_ids=("C2",), what="The agent path refuses a commit without an embedding provider; the API path stores without vectors.", scope=(), reason="C2: no fallback.", removed_by=None),
    AllowedPathDifference(diff_ids=("D5",), what="Same-entity judgement: the API path asks the provider judge for a borderline candidate; the agent path has no judge (trace `no_judge`) and its `entity_id` merge is not in `resolution_log`. When the judge of the API path says yes, the merged entity also differs: without a reference the agent path stores a new entity (its row, its observations, their evidence); with a reference `entity_id` the heatmap (it reads `resolution_log`) and the vector of the referenced entity differ, because the agent path embeds the merged frame before its transaction (`D21`).", scope=("meta.resolution_log",), reason="AED4-rev: a request of an agent client never runs the server API. PP2 gives the agent path no judgement port answers.", removed_by="PP3", judgement_scope=("meta.heatmap_matrix", "rows:embeddings", "rows:entities", "rows:propositions", "rows:proposition_evidence")),
    AllowedPathDifference(diff_ids=("D6",), what="Cross-link relations: only the API path asks `judge_relationship` (`meta.relation_log`); when the judge says yes, only the API path stores `cross_linked` relations, their propositions, and the evidence of these propositions.", scope=("meta.relation_log",), reason="The same reason as D5.", removed_by="PP3", judgement_scope=("rows:relations[origin=cross_linked]", "rows:propositions[origin=cross_linked]", "rows:proposition_evidence[origin=cross_linked]")),
    AllowedPathDifference(diff_ids=("D7",), what="Watch classification: only the API path sets the watch fields of the document.", scope=("documents.watch_enabled", "documents.watch_interval", "documents.watch_reason"), reason="The same reason as D5.", removed_by="PP3"),
    AllowedPathDifference(diff_ids=("PO5",), what="The Jev shadow and the Gemini Decisions shadow run only on the API path.", scope=("meta.relation_shadow",), reason="Owner decision PO5: the shadows do not run for agent-path documents.", removed_by=None),
    AllowedPathDifference(diff_ids=("D27",), what="Only the API path can enqueue the document for the link expansion (`expand_queue`) and list expansion candidates.", scope=("rows:expand_queue",), reason="AED4-rev: the expansion asks the server LLM (`select_followups`, `judge_gate`).", removed_by=None),
    AllowedPathDifference(diff_ids=("D29",), what="Only the agent path makes the permalink row of the document at the commit; the API path does not make it at the ingest.", scope=("rows:permalinks",), reason="The response contract of the agent path: the commit response has `permalink_url` (Section 6.4).", removed_by=None),
    AllowedPathDifference(diff_ids=("caller.notifications",), what="The agent path sends the notification `agent_extraction_done`; the API path reports through its job.", scope=(), reason="Transport.", removed_by=None),
    AllowedPathDifference(diff_ids=("D22",), what="On a new extraction of the same document, the agent path deletes the old `extractions` and `proposals` rows; the API path keeps them. The clean-up of the earlier run keeps each stored entity that the new payload names by reference.", scope=(), reason="Section 6.3 does not compare the re-extraction.", removed_by=None),
)
