"""One store policy for the API path and the agent path of the extraction (EXTRACTION_PATH_PARITY_DESIGN.md Section 9.2, unit `PP2`).

This module has the one store function of the two paths:

- `plan_extraction` reads only the fields of `ExtractionContent` (interpretation 3) and the envelope references (interpretation 1), and makes no writes. It normalizes the entities (`D13`, `D14`, `D16`), finds the relation endpoints among the payload entities (`D15`), gives each relation a verdict (`D3`, `D4`, and the item checks of `D12`), and validates the bridge targets (`D26`).
- `apply_extraction` makes the writes of the plan: the entities (an entity that an envelope reference names goes through the resolver with the referenced entity as its first borderline candidate, `PP3`), the observations, the relations, the symmetric edges, the contradiction tags, the proposals, the cross-link relations, the watch fields (`D7`), the fixed set of `meta` keys (`D18`), the bridges, the post-commit hooks in one order (`D20`), and the document merge candidate check as the last step (`D8`). The commit mode `per_entity` is the mode of the API path; the commit mode `atomic` is the mode of the agent path (one transaction, `D21`); the commit mode `simulate` is the dry run of the agent path (owner decision `PO8`): the same writes up to the watch step in a transaction that the caller always rolls back.
- The ports `JudgementSource` and `EntityEmbedder` (interpretation 9): the store function asks a port at the points where the resolver, the cross-link step, and the watch step ask. `AgentJudgements` is the port of the agent path (`PP3`): it answers from the `judgements` of the payload and records each request that it gets. `NO_JUDGEMENTS` has no answers.
- The builders `build_merge_request`, `build_relation_request`, and `build_watch_request` make each judgement request with the exact server prompt (`PT3`). The request ids use stable keys (interpretation 13): the id of a request does not change when the run creates a new entity with a new random id.
- `ALLOWED_PATH_DIFFERENCES` is the one list of the differences that the transport makes necessary. `PT2` (`tests/test_extraction_path_parity.py`) excludes only the `scope` selectors of these entries.

The post-commit hooks (`start_contribution_revisions`, `match_document_theme`, `detect_alias_corrections_after_ingest`, `detect_bridge_suggestions_after_ingest`, `auto_contribute_document`, `run_document_merge_candidate_check`) are in this module; `pipeline.py` imports the hooks with their earlier names.
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from ..collaboration import layer_lexicon
from ..collaboration import worldview as worldview_mod
from ..collaboration.worldview import Worldview
from ..extract.frame import format_entity_frame
from ..extract.prompts import classify_watch_prompt, judge_relationship_prompt, judge_same_entity_prompt, watch_prompt_body
from ..extract.provider import ExtractedEntity, ExtractedRelation, ExtractionContent, MergeCandidate, RelationCandidate, RelationJudgement, WatchClassification, emit_progress
from ..extract.resolver import MAX_JUDGE, ResolutionResult, resolve_or_create
from ..ontology import tbox
from ..ontology.base import Document, Entity, Relation, normalize_name
from ..ontology.inference import TBoxCycleDetectedError, TBoxDomainViolationError, TBoxSelfLoopError
from ..ontology.registry import classify_entity_type, classify_relation_type
from ..store import db as dbm
from ..store import inference as tbox_inference
from ..store import layer_bridges
from ..store.graph import GraphStore
from ..store.vectors import EmbedPin, VectorStore

CommitMode = Literal["per_entity", "atomic", "simulate"]
PathName = Literal["api", "agent"]
RelationVerdict = Literal["store", "store_provisional", "drop_endpoint", "drop_self_loop", "drop_domain_range", "drop_cycle"]

# The verdicts that store the relation. Each other verdict drops it (the API path counts it in `relations_rejected`; the agent dry run gives an error, `D12`).
STORE_VERDICTS: frozenset[str] = frozenset({"store", "store_provisional"})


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
    """The stored document that the extraction is for. A document has no worldview (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md U1): each unit of its extraction has one."""

    id: str
    title: str | None
    content_hash: str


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

    ``name``, ``aliases``, ``observations``, and ``fictional_observations`` are stripped; empty values are removed and the lists keep the first of each value in the order of the content. A statement that is in the two lists of the content stays only in ``observations`` (a `real` statement). ``etype`` and ``type_provisional`` come from ``classify_entity_type`` only (`D11`, `D14`). ``proposed_type`` is stripped and None when empty (`D16`). ``frame_text`` is the embedding frame of the normalized fields with ``all_observations``, the frame that ``sync_entity_space_embeddings`` also makes (`D13`).

    ``worldview`` is the judgement of the entity in the content (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md U3), or None when the content is not judged (a stored extraction from before `extract-v15`). The store gives each statement of ``observations`` the evidence worldview `real` when the entity is judged (else None), and each statement of ``fictional_observations`` the evidence worldview `fictional` (U6).

    ``stable_key`` is the key of the entity in the judgement request ids (interpretation 13, `entity_stable_key`): the hash of the frame text and the occurrence number among the entities of the content with the same frame text. It does not use the index, thus an edit that removes another item does not change it.
    """

    index: int
    name: str
    norm_name: str
    raw_type: str
    etype: str
    type_provisional: bool
    type_abstract: bool
    proposed_type: str | None
    worldview: Worldview | None
    aliases: tuple[str, ...]
    observations: tuple[str, ...]
    fictional_observations: tuple[str, ...]
    observation_provisional: bool
    frame_text: str
    stable_key: str
    referenced_entity_id: str | None
    bridge_targets: tuple[layer_lexicon.ValidatedBridgeTarget, ...]

    @property
    def all_observations(self) -> tuple[str, ...]:
        """The statements of the two kinds in one list (``observations``, then ``fictional_observations``): the text list of ``entities.observations`` (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 6) and the observations of the resolver and the judge."""
        return self.observations + self.fictional_observations


@dataclass(frozen=True)
class PlannedRelation:
    """One relation of the content with the verdict of the plan.

    The verdict is made before the entity resolution: an endpoint is a payload entity (``source_index``, ``target_index``) or a stored entity of an envelope reference (``source_ref_id``, ``target_ref_id``). The store validates each relation again after the resolution, because a merge can change an endpoint (`D17`). ``reason`` is the message of a drop verdict. ``worldview`` is the judgement of the relation in the content (U4), or None when the content is not judged.
    """

    index: int
    source_name: str
    target_name: str
    raw_type: str
    rtype: str
    type_provisional: bool
    proposed_type: str | None
    worldview: Worldview | None
    source_index: int | None
    target_index: int | None
    source_ref_id: str | None
    target_ref_id: str | None
    verdict: RelationVerdict
    reason: str | None


@dataclass(frozen=True)
class MergeJudgementRequest:
    """One same-entity question for a candidate in the borderline band of the resolver (`D5`). ``candidate`` is the exact input of ``judge_same_entity``; ``prompt`` is the exact server prompt (``judge_same_entity_prompt`` with ``worldview``, the worldview of `judge_pair_worldview` for the new entity and the candidate). Only `build_merge_request` makes it.

    ``entity_key`` is the stable key of the payload entity; ``candidate_key`` is the key of the candidate (`entity_ref_key`): the stored id, or ``p:<stable key>`` when an earlier entity of the same run created the candidate. The request has no score: the judge call has no score input (`F5` of the `PP3` map); the score of the candidate is in the trace of the decision.
    """

    request_id: str
    entity_index: int
    entity_key: str
    candidate_entity_id: str
    candidate_key: str
    worldview: Worldview
    candidate: MergeCandidate
    prompt: str


@dataclass(frozen=True)
class RelationJudgementRequest:
    """One cross-link question for a pair of entities (`D6`). ``candidate`` is the exact input of ``judge_relationship``; ``prompt`` is the exact server prompt (``judge_relationship_prompt`` with ``worldview``, the worldview of `judge_pair_worldview` for the two entities). Only `build_relation_request` makes it. ``entity_key`` and ``candidate_key`` are the keys of `entity_ref_key`."""

    request_id: str
    entity_id: str
    candidate_entity_id: str
    entity_key: str
    candidate_key: str
    score: float
    worldview: Worldview
    candidate: RelationCandidate
    prompt: str


@dataclass(frozen=True)
class WatchRequest:
    """The watch question of the document (`D7`). ``prompt`` is the exact server prompt (``classify_watch_prompt`` of ``watch_prompt_body``) of the stored document. ``document`` is that stored document: a port that calls the provider gives it this document, thus both paths use one source. Only `build_watch_request` makes it."""

    request_id: str
    document_id: str
    prompt: str
    document: Document = field(compare=False, repr=False)


JudgementRequest = MergeJudgementRequest | RelationJudgementRequest | WatchRequest
# The answer of one request: a bool for a same-entity request, a `RelationJudgement` for a cross-link request, a `WatchClassification` for the watch request.
JudgementAnswer = bool | RelationJudgement | WatchClassification
# `open`: the port has no answer; `answered`: the port has an answer; `answered_by_entity_id`: the extraction names the candidate by `entity_id`, and the reference is the SAME answer (interpretation 15, option (i)); `not_reached`: a same-entity request with no answer that the decision did not use, because a SAME answer of an earlier candidate merged the entity (the resolver asks up to `MAX_JUDGE` candidates at the same time; the trace outcome of the candidate is `not_reached`; only `judgement_request_dicts` gives this status).
RequestStatus = Literal["open", "answered", "answered_by_entity_id", "not_reached"]


@dataclass(frozen=True)
class StorePlan:
    """The result of `plan_extraction`.

    ``errors`` holds the bridge target errors; the API path stops at the first one, the agent dry run gives each one.

    ``knowledge_type`` is the knowledge type of the knowledge base (``worldview.kb_knowledge_type``): None for a personal knowledge base. The judgement builders read it for the effective worldview of a stored entity that is not judged (U9).

    The plan has no judgement requests: the candidates of entity N exist only after the store resolved entities 1 to N-1, and the relation candidates exist only after the resolution, thus the store asks the `JudgementSource` port during the writes (interpretation 9), and the agent dry run gets the requests from a rolled-back run of the store (commit mode `simulate`, owner decision `PO8`).
    """

    kb_id: int
    knowledge_type: Worldview | None
    document: DocumentRef
    summary: str
    entities: tuple[PlannedEntity, ...]
    relations: tuple[PlannedRelation, ...]
    errors: tuple[ExtractionStoreError, ...]


@dataclass(frozen=True)
class ResolverShadows:
    """The shadows of the resolver (Jev and Gemini Decisions). They have no decision role. Only the API path has them (owner decision `PO5`).

    ``context_fn`` gives the source text windows to the Decisions shadow; it is None when ``decisions`` is None. The shadow of the relation judgements gets the worldview of `relation_shadow_worldview`.
    """

    jev: Any
    decisions: Any
    context_fn: Callable[[str, list[str]], dict[str, Any] | None] | None


@dataclass(frozen=True)
class ReceivedRequest:
    """One request that a recording port got, with its status. ``sequence`` is the order of arrival (the judge calls of one resolver decision can run on threads, thus the order of arrival is not stable; the report orders the requests by the plan)."""

    request: JudgementRequest
    status: RequestStatus
    sequence: int


@dataclass(frozen=True)
class JudgementRecord:
    """The record of a port that answers from given answers (`AgentJudgements`).

    ``received`` holds each request that the port got (one entry for each request id). ``unanswered`` holds the ids of the received requests with the status ``open``. ``unused`` holds the ids of the given answers that the run did not ask (the answer has no effect; `PO9`: the caller records them as ``agent_unused``). ``ignored_by_entity_id`` holds the ids of the given DIFFERENT answers (``same_entity: false``) to a request that the ``entity_id`` reference of the entity answers: the reference is the SAME answer (interpretation 15), thus the given answer has no effect (the dry run warns ``judgement_ignored_by_entity_id``).
    """

    received: tuple[ReceivedRequest, ...]
    unanswered: tuple[str, ...]
    unused: tuple[str, ...]
    ignored_by_entity_id: tuple[str, ...] = ()


class JudgementSource(Protocol):
    """The port that answers the judgement questions of the store (interpretation 9).

    ``same_entity_fn`` returns the ``judge_fn`` of the resolver (signature ``(name, etype, observations, candidate, aliases=None) -> bool | None``) for one entity, or None; with None the resolver records the trace ``no_judge`` and creates a new entity for a borderline candidate. A ``judge_fn`` that returns None has no answer: the resolver does what it does with DIFFERENT and records the outcome ``agent_unanswered``. ``created_keys`` maps the id of each entity that this run created to its stable key (the store adds an entity after its resolution); the port gives it to `build_merge_request`.

    ``relationship`` and ``watch`` return None when the source has no answer. ``no_answer_status`` is the status that ``meta.relation_log`` records for a relationship question with no answer: ``error`` for a port whose provider call failed, ``agent_unanswered`` for a port with no given answer. ``calls_provider`` is True for a port that calls an LLM provider; the `atomic` and `simulate` commit modes refuse such a port (`AED4-rev`).

    ``answers_relationships`` is False for a port that has no relationship judge: the store then does not run the cross-link step and writes no ``relation_log``. ``entity_judge_workers`` is the number of threads of the judge calls of one resolver decision. ``relation_judge_workers`` is the maximum number of threads of the relationship calls; the store reads it only when it has relationship questions.

    ``judgement_record`` returns the record of the requests that the port got, or None for a port that keeps no record.
    """

    path: PathName
    calls_provider: bool
    answers_relationships: bool
    entity_judge_workers: int
    no_answer_status: str

    @property
    def relation_judge_workers(self) -> int: ...

    def same_entity_fn(self, plan: StorePlan, entity: PlannedEntity, created_keys: Mapping[str, str]) -> Callable[..., bool | None] | None: ...

    def relationship(self, request: RelationJudgementRequest) -> RelationJudgement | None: ...

    def watch(self, request: WatchRequest) -> WatchClassification | None: ...

    def resolver_shadows(self) -> ResolverShadows | None: ...

    def judgement_record(self) -> JudgementRecord | None: ...


class EntityEmbedder(Protocol):
    """The port that gives the embedding of each entity. The API path embeds when the resolver asks (lazy); the agent path computes the vectors before its transaction (`D21`)."""

    fail_on_target_error: bool
    provider: Any
    pin: EmbedPin

    def embed_fn(self, entity: PlannedEntity) -> Callable[[], list[float] | None] | None: ...

    def target_vec(self, entity: PlannedEntity) -> Sequence[float] | None: ...


class _NoJudgements:
    """A judgement port with no answer to any question and no record."""

    path: PathName = "agent"
    calls_provider: bool = False
    answers_relationships: bool = False
    entity_judge_workers: int = 1
    no_answer_status: str = "agent_unanswered"

    @property
    def relation_judge_workers(self) -> int:
        return 1

    def same_entity_fn(self, plan: StorePlan, entity: PlannedEntity, created_keys: Mapping[str, str]) -> Callable[..., bool | None] | None:
        return None

    def relationship(self, request: RelationJudgementRequest) -> RelationJudgement | None:
        return None

    def watch(self, request: WatchRequest) -> WatchClassification | None:
        return None

    def resolver_shadows(self) -> ResolverShadows | None:
        return None

    def judgement_record(self) -> JudgementRecord | None:
        return None


NO_JUDGEMENTS: JudgementSource = _NoJudgements()


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# The prefix of the key of an entity that the run created (`entity_ref_key`).
CREATED_KEY_PREFIX = "p:"


def entity_stable_key(frame_text: str, occurrence: int) -> str:
    """The stable key of one entity of the content (interpretation 13): ``sha256(frame_text)#<occurrence>``, where ``occurrence`` counts the earlier entities of the content with the same frame text (0 for the first)."""
    return f"{_sha256_hex(frame_text)}#{int(occurrence)}"


def entity_ref_key(entity_id: str, created_keys: Mapping[str, str]) -> str:
    """The key of a resolved entity in a request id: ``p:<stable key>`` when an entity of this run created it (``created_keys`` maps its id to the stable key of that entity), else the stored id. The id of a created entity is random, thus it is never a part of a request id (`F1` of the `PP3` map)."""
    key = created_keys.get(entity_id)
    return CREATED_KEY_PREFIX + key if key is not None else str(entity_id)


def merge_request_id(entity_key: str, candidate_key: str, prompt: str) -> str:
    """The stable id of a same-entity question: ``m_`` + 12 hex characters of the entity key + 12 hex characters of the candidate key + 8 hex characters of the exact prompt. The frame text is a part of the entity key: a change of the entity between the dry run and the commit gives a new id. The prompt hash gives a new id when the question changes for the same keys: a SAME answer to an earlier entity merges new names and observations into a stored candidate, thus a later question about that candidate has a new prompt, and an answer to the old prompt is not applied to the new question (it becomes ``agent_unused``)."""
    return "m_" + _sha256_hex(entity_key)[:12] + _sha256_hex(candidate_key)[:12] + _sha256_hex(prompt)[:8]


def relation_request_id(entity_key: str, candidate_key: str, prompt: str) -> str:
    """The stable id of a cross-link question from the keys of `entity_ref_key` and the exact prompt: ``r_`` + 24 hex characters of the pair key + 8 hex characters of the prompt. The order of the two keys does not change the pair key, as the pair key of the cross-link step. The prompt hash gives a new id when the question changes for the same pair (a merge changed the content of one entity, or the order of the two entities in the prompt changed, which changes the meaning of ``direction``)."""
    low, high = sorted((str(entity_key), str(candidate_key)))
    return "r_" + _sha256_hex(f"{low}|{high}")[:24] + _sha256_hex(prompt)[:8]


def watch_request_id(document_id: str, content_hash: str, prompt: str) -> str:
    """The stable id of the watch question of one content of a document. The last 8 hex characters hash the exact prompt (as for ``m_`` and ``r_`` ids): a prompt that changes with the same ``content_hash`` gives a new id."""
    return "w_" + _sha256_hex(f"{document_id}|{content_hash}")[:24] + _sha256_hex(prompt)[:8]


# The source prefixes of an ingest that asks no watch question (the gate of the API path, `D7`, interpretation 16).
WATCH_EXCLUDED_SOURCE_PREFIXES: tuple[str, ...] = ("expand:", "recover", "replay", "refresh", "research")


def judge_pair_worldview(first: str | None, second: str | None) -> Worldview:
    """The worldview of the prompt of a judgement about two units (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 5), the same rule on both paths: ``fictional`` when the effective worldview of one of the two units is ``fictional``, else ``real``.

    The arguments are effective worldviews (``worldview.effective_unit_worldview``). Rule for a unit that is not judged (a stored entity of a personal knowledge base from before `extract-v15`): the worldview of the other unit applies; when the two units are not judged, the prompt variant is ``real``. This rule selects only the wording of the prompt. It writes no worldview, and no rule reads it as the worldview of a unit (U10).
    """
    if first == "fictional" or second == "fictional":
        return "fictional"
    return "real"


def build_merge_request(entity: PlannedEntity, candidate: Entity, *, name: str, etype: str, observations: Sequence[str], aliases: Sequence[str] | None, created_keys: Mapping[str, str], knowledge_type: Worldview | None) -> MergeJudgementRequest:
    """The same-entity question for one borderline candidate (`D5`). ``name``, ``etype``, ``observations``, and ``aliases`` are the arguments of the ``judge_fn`` call of the resolver. The worldview of the prompt is `judge_pair_worldview` of the new entity and the candidate; ``knowledge_type`` is ``StorePlan.knowledge_type`` (U9). Each port builds each same-entity question with this function only (`PT3`)."""
    merge_candidate = MergeCandidate(new_name=name, new_type=etype, new_aliases=list(aliases or []), new_observations=list(observations), cand_name=candidate.name, cand_type=candidate.type, cand_aliases=candidate.aliases, cand_observations=candidate.observations)
    candidate_key = entity_ref_key(candidate.id, created_keys)
    worldview = judge_pair_worldview(worldview_mod.effective_unit_worldview(knowledge_type, entity.worldview), worldview_mod.effective_unit_worldview(knowledge_type, candidate.worldview))
    prompt = judge_same_entity_prompt(merge_candidate, worldview=worldview)
    return MergeJudgementRequest(request_id=merge_request_id(entity.stable_key, candidate_key, prompt), entity_index=entity.index, entity_key=entity.stable_key, candidate_entity_id=candidate.id, candidate_key=candidate_key, worldview=worldview, candidate=merge_candidate, prompt=prompt)


def build_watch_request(doc: Document) -> WatchRequest:
    """The watch question of one stored document (`D7`), with the prompt of ``classify_watch_prompt``."""
    prompt = classify_watch_prompt(watch_prompt_body(doc))
    return WatchRequest(request_id=watch_request_id(doc.id, doc.content_hash, prompt), document_id=doc.id, prompt=prompt, document=doc)


# The maximum length of the stored watch reason, and its prefix. The prefix is the same on both paths (interpretation 16).
WATCH_REASON_MAX = 200
WATCH_REASON_PREFIX = "llm: "


def write_watch(conn: sqlite3.Connection, document_id: str, classification: WatchClassification, *, kb_id: int) -> None:
    """The one writer of the watch fields of a document on both paths (`D7`): the interval in seconds (``interval_days`` * 86400, or no change when it is empty) and the reason with the prefix ``llm: ``. ``set_document_watch`` calls ``commit``; on a connection of the `atomic` or `simulate` mode that call has no effect until the end of the transaction."""
    days = classification.interval_days
    interval = float(days) * 86400 if days else None
    reason = (WATCH_REASON_PREFIX + (classification.reason or ""))[:WATCH_REASON_MAX]
    dbm.set_document_watch(conn, document_id, enabled=bool(classification.watch), interval=interval, reason=reason, kb_id=int(kb_id))


class AgentJudgements:
    """The judgement port of the agent path (EXTRACTION_PATH_PARITY_DESIGN.md Section 9.3, `J-A`, `PP3`). It calls no provider (`AED4-rev`).

    ``answers`` maps a request id to its answer: a bool for an ``m_`` id (same entity), a `RelationJudgement` for an ``r_`` id, a `WatchClassification` for a ``w_`` id. The caller validates the answers of the payload first; the port refuses an answer of the wrong type with ``ValueError``.

    The port records each request that it gets, with the status ``open`` (no answer: the safe default applies, Section 9.3 item 3), ``answered``, or ``answered_by_entity_id`` (the candidate is the stored entity that the extraction names by ``entity_id``: the reference is the SAME answer, interpretation 15 option (i); a given DIFFERENT answer to that request has no effect, and the record names it in ``ignored_by_entity_id``). The record is thread-safe: the resolver can call the judge on worker threads. ``entity_judge_workers`` is ``MAX_JUDGE``, thus the resolver asks the first ``MAX_JUDGE`` borderline candidates of each entity, as on the API path.
    """

    path: PathName = "agent"
    calls_provider: bool = False
    answers_relationships: bool = True
    entity_judge_workers: int = MAX_JUDGE
    no_answer_status: str = "agent_unanswered"

    def __init__(self, answers: Mapping[str, JudgementAnswer]) -> None:
        for request_id, answer in answers.items():
            expected: type | tuple[type, ...]
            if request_id.startswith("m_"):
                expected = bool
            elif request_id.startswith("r_"):
                expected = RelationJudgement
            elif request_id.startswith("w_"):
                expected = WatchClassification
            else:
                raise ValueError(f"unknown judgement request id {request_id!r}")
            if not isinstance(answer, expected):
                raise ValueError(f"the answer of {request_id!r} has the type {type(answer).__name__}, not {getattr(expected, '__name__', expected)}")
        self._answers: dict[str, JudgementAnswer] = dict(answers)
        self._lock = threading.Lock()
        self._received: dict[str, ReceivedRequest] = {}
        self._ignored_by_entity_id: set[str] = set()

    @property
    def relation_judge_workers(self) -> int:
        # The answers are in memory; one thread keeps the order of the record stable.
        return 1

    def _receive(self, request: JudgementRequest, status: RequestStatus) -> None:
        with self._lock:
            if request.request_id not in self._received:
                self._received[request.request_id] = ReceivedRequest(request=request, status=status, sequence=len(self._received))

    def same_entity_fn(self, plan: StorePlan, entity: PlannedEntity, created_keys: Mapping[str, str]) -> Callable[..., bool | None] | None:
        def _judge(name: str, etype: str, observations: list[str], candidate: Entity, aliases: list[str] | None = None) -> bool | None:
            request = build_merge_request(entity, candidate, name=name, etype=etype, observations=observations, aliases=aliases, created_keys=created_keys, knowledge_type=plan.knowledge_type)
            if entity.referenced_entity_id is not None and candidate.id == entity.referenced_entity_id:
                self._receive(request, "answered_by_entity_id")
                if self._answers.get(request.request_id) is False:
                    with self._lock:
                        self._ignored_by_entity_id.add(request.request_id)
                return True
            answer = self._answers.get(request.request_id)
            if answer is None:
                self._receive(request, "open")
                return None
            self._receive(request, "answered")
            return bool(answer)

        return _judge

    def relationship(self, request: RelationJudgementRequest) -> RelationJudgement | None:
        answer = self._answers.get(request.request_id)
        self._receive(request, "open" if answer is None else "answered")
        return answer if isinstance(answer, RelationJudgement) else None

    def watch(self, request: WatchRequest) -> WatchClassification | None:
        answer = self._answers.get(request.request_id)
        self._receive(request, "open" if answer is None else "answered")
        return answer if isinstance(answer, WatchClassification) else None

    def resolver_shadows(self) -> ResolverShadows | None:
        return None

    def judgement_record(self) -> JudgementRecord:
        with self._lock:
            received = tuple(sorted(self._received.values(), key=lambda r: r.sequence))
            ignored = tuple(sorted(self._ignored_by_entity_id))
        asked = {r.request.request_id for r in received}
        return JudgementRecord(received=received, unanswered=tuple(r.request.request_id for r in received if r.status == "open"), unused=tuple(sorted(set(self._answers) - asked)), ignored_by_entity_id=ignored)


def _stripped_unique(values: Sequence[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(v.strip() for v in values if isinstance(v, str) and v.strip()))


def _stripped_or_none(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = str(value).strip()
    return stripped or None


def _plan_entity(conn: sqlite3.Connection, index: int, ee: ExtractedEntity, *, kb_id: int, references: EnvelopeReferences | None, errors: list[ExtractionStoreError], frame_counts: dict[str, int]) -> PlannedEntity:
    name = str(ee.name or "").strip()
    etype, type_provisional = classify_entity_type(ee.type)
    proposed_type = _stripped_or_none(ee.proposed_type)
    aliases = _stripped_unique(ee.aliases)
    observations = _stripped_unique(ee.observations)
    # A statement in the two lists stays a `real` statement only: one document gives one judgement of each statement (U6).
    fictional_observations = tuple(o for o in _stripped_unique(ee.fictional_observations) if o not in observations)
    frame_text = format_entity_frame(Entity(id="plan", name=name, type=etype, aliases=list(aliases), observations=[*observations, *fictional_observations]))
    occurrence = frame_counts.get(frame_text, 0)
    frame_counts[frame_text] = occurrence + 1
    validated_targets: list[layer_lexicon.ValidatedBridgeTarget] = []
    # The API rule (`D26`): the bridge validation gets the type of the content; the store checks the class of the resolved type again after the resolution. The source worldview of a bridge is the worldview of its source entity (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 12), thus the validation gets no document.
    for b_idx, bt in enumerate(ee.bridge_targets):
        try:
            validated_targets.append(layer_lexicon.validate_bridge_target(conn, kb_id=int(kb_id), source_entity_type=etype, bridge_kind=str(bt.bridge_kind), target_theme_number=None if bt.target_theme_number is None else str(bt.target_theme_number), target_kb_number=None if bt.target_kb_number is None else str(bt.target_kb_number), target_entity_id=str(bt.target_entity_id), source_entity_worldview=ee.worldview))
        except layer_lexicon.BridgeTargetValidationError as exc:
            item = f"entities[{index}].bridge_targets[{b_idx}]"
            errors.append(ExtractionStoreError(exc.status_code, exc.code, f"{item}: {exc.message}", field=item))
    return PlannedEntity(index=index, name=name, norm_name=normalize_name(name), raw_type=str(ee.type), etype=etype, type_provisional=type_provisional, type_abstract=bool(type_provisional and tbox.is_abstract_class(ee.type)), proposed_type=proposed_type, worldview=ee.worldview, aliases=aliases, observations=observations, fictional_observations=fictional_observations, observation_provisional=bool(type_provisional or proposed_type is not None), frame_text=frame_text, stable_key=entity_stable_key(frame_text, occurrence), referenced_entity_id=references.entity_ids.get(index) if references is not None else None, bridge_targets=tuple(validated_targets))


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
        return PlannedRelation(index=index, source_name=source_name, target_name=target_name, raw_type=str(er.type), rtype=canonical, type_provisional=type_provisional, proposed_type=proposed_type, worldview=er.worldview, source_index=source.index if isinstance(source, _Endpoint) else None, target_index=target.index if isinstance(target, _Endpoint) else None, source_ref_id=source_ref, target_ref_id=target_ref, verdict=verdict, reason=reason)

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


def plan_extraction(conn: sqlite3.Connection, content: ExtractionContent, *, kb_id: int, document: DocumentRef, references: EnvelopeReferences | None = None) -> StorePlan:
    """Make the store plan of one extraction. No writes: the function only reads the knowledge base (TBox cycle check, bridge subscriptions, referenced entities, the knowledge type).

    It reads only the fields of `ExtractionContent` (interpretation 3); an envelope field comes in only through ``references``. The worldview of each unit comes from the content (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 5); a content that is not judged gives None.
    """
    errors: list[ExtractionStoreError] = []
    frame_counts: dict[str, int] = {}
    entities = tuple(_plan_entity(conn, idx, ee, kb_id=kb_id, references=references, errors=errors, frame_counts=frame_counts) for idx, ee in enumerate(content.entities))
    by_name: dict[str, list[PlannedEntity]] = {}
    for entity in entities:
        if entity.name:
            by_name.setdefault(entity.name, []).append(entity)
    accepted_edges: list[tuple[str, str, str]] = []
    relations = tuple(_plan_relation(conn, idx, er, kb_id=kb_id, by_name=by_name, references=references, accepted_edges=accepted_edges) for idx, er in enumerate(content.relations))
    return StorePlan(kb_id=int(kb_id), knowledge_type=worldview_mod.kb_knowledge_type(conn, int(kb_id)), document=document, summary=content.summary, entities=entities, relations=relations, errors=tuple(errors))


# The `meta` keys that only the provenance of one path writes. The finalizer of each path removes the keys of the other path (`D18`).
API_PROVENANCE_META_KEYS: tuple[str, ...] = ("model_lineage",)
AGENT_PROVENANCE_META_KEYS: tuple[str, ...] = ("extraction_origin", "client_extraction")

# The maximum length of the reason of one relation judgement in `meta.relation_log`.
RELATION_LOG_REASON_MAX = 300


def build_relation_request(entity: Entity, candidate: Entity, score: float, *, context: str, created_keys: Mapping[str, str], knowledge_type: Worldview | None) -> RelationJudgementRequest:
    """The cross-link question for one pair of stored entities (`D6`). ``candidate`` of the result is the exact input of ``judge_relationship``. The worldview of the prompt is `judge_pair_worldview` of the two entities; ``knowledge_type`` is ``StorePlan.knowledge_type`` (U9). The store builds each relationship question with this function only (`PT3`). ``created_keys`` is the map of `entity_ref_key`."""
    relation_candidate = RelationCandidate(entity_a_name=entity.name, entity_a_type=entity.type, entity_a_observations=entity.observations[:5], entity_a_aliases=entity.aliases[:5], entity_b_name=candidate.name, entity_b_type=candidate.type, entity_b_observations=candidate.observations[:5], entity_b_aliases=candidate.aliases[:5], similarity_score=score, context=context)
    entity_key = entity_ref_key(entity.id, created_keys)
    candidate_key = entity_ref_key(candidate.id, created_keys)
    worldview = judge_pair_worldview(worldview_mod.effective_unit_worldview(knowledge_type, entity.worldview), worldview_mod.effective_unit_worldview(knowledge_type, candidate.worldview))
    prompt = judge_relationship_prompt(relation_candidate, worldview=worldview)
    return RelationJudgementRequest(request_id=relation_request_id(entity_key, candidate_key, prompt), entity_id=entity.id, candidate_entity_id=candidate.id, entity_key=entity_key, candidate_key=candidate_key, score=score, worldview=worldview, candidate=relation_candidate, prompt=prompt)


@dataclass
class StoreReport:
    """The result of `apply_extraction`.

    ``relations_rejected`` counts each relation that the store did not write; ``relations_dropped`` names each one as (relation index, code) with the codes of the dry run (``dangling_relation_endpoint``, ``relation_self_loop``, and the codes of ``TBoxValidationError``, `D17`). ``meta_set`` and ``meta_removed`` are the keys of ``documents.meta`` that the run wrote and removed; the caller copies them into its copy of the document. ``relation_judge_calls`` and ``relation_judge_ms`` are the number and the duration of the relationship questions, for the model lineage of the finalizer. ``cancelled`` is True when ``cancel_check`` stopped the run.

    ``watch_classification`` is the answer of the watch step that the store wrote (None when the step did not run or had no answer); ``watch_ms`` is the duration of the watch question, for the model lineage of the finalizer.

    ``judgement_requests``, ``unanswered``, ``unused``, and ``ignored_by_entity_id`` come from the record of the port (`JudgementSource.judgement_record`; empty for a port without a record). ``judgement_requests`` holds one dict for each request that the port got (shape: `judgement_request_dicts`), in the order of the plan; ``unanswered`` holds the ids of the requests with no answer (the safe default applied: no merge, no edge, no watch write); ``unused`` holds the ids of the given answers that the run did not ask; ``ignored_by_entity_id`` holds the ids of the given DIFFERENT answers that the ``entity_id`` reference overrides (`JudgementRecord`).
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
    heatmap_matrix: dict[str, Any] | None = None
    relation_log: list[dict[str, Any]] = field(default_factory=list)
    relation_judge_calls: int = 0
    relation_judge_ms: float = 0.0
    watch_classification: WatchClassification | None = None
    watch_ms: float = 0.0
    judgement_requests: list[dict[str, Any]] = field(default_factory=list)
    unanswered: list[str] = field(default_factory=list)
    unused: list[str] = field(default_factory=list)
    ignored_by_entity_id: list[str] = field(default_factory=list)
    meta_set: dict[str, Any] = field(default_factory=dict)
    meta_removed: set[str] = field(default_factory=set)
    document_merge: Any = None
    cancelled: bool = False


@dataclass(frozen=True)
class ExtractionProvenance:
    """Who made the extraction, and the settings of the run (`apply_extraction`).

    ``extraction_id`` is the row of ``extractions`` that the evidence rows point to. ``inbox_id`` and ``is_revision`` select the document merge candidate check (`D8`): ``is_revision`` is True when the document row existed before the ingest call. ``graph_only`` skips the contribution revisions and the automatic contribution. ``settings`` is the settings object of the run; with None the store runs no theme match and no contribution hook (`D20`). ``recorded_at`` is the time of the relations, the observations, and their evidence (`D24`).

    ``meta_finalizer`` gets the report after the graph writes and returns the provenance keys of ``documents.meta`` to set and the keys to remove (`D9`, `D18`); the store writes them before the hooks, thus the automatic contribution copies them. ``cancel_check`` returns a value that is not None to stop the run (`per_entity` mode only; the `atomic` mode refuses it). ``on_progress`` gets the progress messages.

    ``hook_db_path`` is the database file of the post-commit hooks in the `atomic` mode: the hooks and the document merge candidate check run on a new connection to this file after the commit of the transaction. The `per_entity` mode runs them on ``conn`` and refuses a value. The `simulate` mode runs no hooks and ignores it.

    ``classify_watch`` is True when the run asks the watch question (`D7`). The caller sets it with the gate of the API path: a run of a new ingest (not a refresh of an existing document with new content), not a partial document, and a source that does not start with a prefix of `WATCH_EXCLUDED_SOURCE_PREFIXES`.
    """

    path: PathName
    extraction_id: int | None
    inbox_id: int | None
    is_revision: bool
    graph_only: bool
    classify_watch: bool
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


def judgement_request_dicts(record: JudgementRecord, *, plan: StorePlan, results_by_index: Mapping[int, ResolutionResult], created_index: Mapping[str, int]) -> list[dict[str, Any]]:
    """The requests of a port record as dicts (the `judgement_requests` of the agent dry run, `PP3` map Section 1.2).

    Each dict has ``request_id``, ``kind`` (``same_entity``, ``relationship``, or ``watch``), ``status`` (`RequestStatus`; an open same-entity request whose trace outcome is ``not_reached`` gets ``not_reached``), ``worldview`` (the worldview of the prompt; None for the watch request), and ``prompt`` (the exact server prompt). A ``same_entity`` dict also has ``entity_index``, ``entity_name``, ``candidate_entity_id`` (the stored id, or None when an earlier entity of the same payload created the candidate), ``candidate_entity_index`` (the index of that earlier entity, else None), ``score`` (the score of the candidate in the trace of the decision; None for a candidate without a vector score), and ``candidate`` (the `MergeCandidate` as a dict). A ``relationship`` dict also has ``entity_key``, ``candidate_key`` (`entity_ref_key`), ``entity_name``, ``candidate_name``, ``score``, and ``candidate`` (the `RelationCandidate` as a dict). A ``watch`` dict also has ``document_id``.

    Order: the same-entity requests by entity index and by the order of the candidates in the trace of the decision, then the relationship requests in the order of the cross-link step, then the watch request. The judge calls of one decision can run on threads, thus the order of arrival is not used for them.
    """

    def _trace(entity_index: int) -> list[dict[str, Any]]:
        res = results_by_index.get(entity_index)
        decision = res.decision if res is not None else None
        return list(getattr(decision, "candidates", None) or [])

    def _order(received: ReceivedRequest) -> tuple[int, int, int]:
        request = received.request
        if isinstance(request, MergeJudgementRequest):
            ids = [entry.get("id") for entry in _trace(request.entity_index)]
            position = ids.index(request.candidate_entity_id) if request.candidate_entity_id in ids else len(ids) + received.sequence
            return (0, request.entity_index, position)
        if isinstance(request, RelationJudgementRequest):
            return (1, 0, received.sequence)
        return (2, 0, received.sequence)

    names = {entity.index: entity.name for entity in plan.entities}
    out: list[dict[str, Any]] = []
    for received in sorted(record.received, key=_order):
        request = received.request
        if isinstance(request, MergeJudgementRequest):
            trace_entry = next((entry for entry in _trace(request.entity_index) if entry.get("id") == request.candidate_entity_id), None)
            created_by = created_index.get(request.candidate_entity_id)
            # An open request whose candidate the decision did not reach changes nothing: it is not an unanswered question.
            status = "not_reached" if received.status == "open" and trace_entry is not None and trace_entry.get("outcome") == "not_reached" else received.status
            out.append({"request_id": request.request_id, "kind": "same_entity", "status": status, "worldview": request.worldview, "prompt": request.prompt, "entity_index": request.entity_index, "entity_name": names.get(request.entity_index), "candidate_entity_id": None if created_by is not None else request.candidate_entity_id, "candidate_entity_index": created_by, "score": trace_entry.get("score") if trace_entry is not None else None, "candidate": request.candidate.model_dump()})
        elif isinstance(request, RelationJudgementRequest):
            out.append({"request_id": request.request_id, "kind": "relationship", "status": received.status, "worldview": request.worldview, "prompt": request.prompt, "entity_key": request.entity_key, "candidate_key": request.candidate_key, "entity_name": request.candidate.entity_a_name, "candidate_name": request.candidate.entity_b_name, "score": request.score, "candidate": request.candidate.model_dump()})
        else:
            # The watch prompt has no worldview.
            out.append({"request_id": request.request_id, "kind": "watch", "status": received.status, "worldview": None, "prompt": request.prompt, "document_id": request.document_id})
    return out


def apply_extraction(conn: sqlite3.Connection, plan: StorePlan, judgements: JudgementSource, *, provenance: ExtractionProvenance, commit_mode: CommitMode, vstore: VectorStore, embedder: EntityEmbedder) -> StoreReport:
    """Write the store plan of one extraction (EXTRACTION_PATH_PARITY_DESIGN.md Section 9.2).

    Mode ``per_entity`` (API path): the observations of each entity are one commit, and no write transaction stays open across a call of a port (an embedding or a judgement can call a provider). The function asks ``judgements`` at the points where the resolver and the cross-link step ask (interpretation 9). After a cancel it writes the decisions that it has into ``meta.resolution_log`` and returns a report with ``cancelled`` True. The last step is the document merge candidate check (`D8`), after a commit.

    Mode ``atomic`` (agent path): ``conn`` is a connection with ``commit_atomic`` (``client_extraction._AtomicConnection``) and an open transaction that the caller started. All writes of the graph and of ``meta`` are in that transaction; the function calls ``commit_atomic`` after the last write. The post-commit hooks and the document merge candidate check then run on a new connection to ``provenance.hook_db_path``; a failure there writes a warning and never changes the committed writes. The mode refuses a port that calls a provider (`AED4-rev`), a ``cancel_check``, and a provenance without ``hook_db_path`` (``ValueError``). The function never calls ``rollback`` in this mode: it raises the error, and the caller rolls back the transaction.

    Mode ``simulate`` (agent dry run, owner decision `PO8`): the checks of the ``atomic`` mode, except ``hook_db_path``. The function does the writes of the ``atomic`` mode in the open transaction of the caller up to and with the cross-link step, the class check of the bridge targets, and the watch step, with the same decision points, and then returns the report. It does not compute the heatmap (it changes no request), and it does not call the finalizer, the bridges, ``commit_atomic``, the hooks, or the document merge candidate check. The caller always rolls back the transaction (``rollback_atomic``).

    An entity with an envelope reference (``referenced_entity_id``) goes through the resolver with the referenced entity as its first borderline candidate (``resolve_or_create(reference_entity_id=...)``, interpretation 15); the port answers its request, and the merge or the creation is in ``meta.resolution_log``.

    The watch step (`D7`) runs when ``provenance.classify_watch`` is True: the store reads the stored document, makes the request with `build_watch_request`, asks the port, and writes an answer with `write_watch`. With no answer the watch fields do not change.

    The report gets the record of the port (``judgement_requests``, ``unanswered``, ``unused``) after the watch step, before the finalizer, thus the finalizer can record it.

    ``ExtractionStoreError``: 422 ``bridge_homonym_disjoint_blocked`` when a resolved entity has a type that the class check of a bridge target refuses (`D26`; the check runs after the cross-link step and before the watch step, in each mode, thus a refused run writes no watch fields and the dry run gives the error of the commit); 422 ``unknown_entity_reference`` when a referenced entity is not in the knowledge base. In mode ``per_entity`` the function rolls back the writes that it did not commit.
    """
    if commit_mode in ("atomic", "simulate"):
        if judgements.calls_provider:
            raise ValueError(f"The commit mode {commit_mode!r} refuses a judgement port that calls an LLM provider (AED4-rev).")
        if provenance.cancel_check is not None:
            raise ValueError(f"The commit mode {commit_mode!r} refuses a cancel_check: the transaction has no partial result.")
        if commit_mode == "atomic" and provenance.hook_db_path is None:
            raise ValueError("The commit mode 'atomic' needs hook_db_path: the hooks run on a new connection after the commit.")
        if not callable(getattr(conn, "commit_atomic", None)) or not conn.in_transaction:
            raise ValueError(f"The commit mode {commit_mode!r} needs a connection with commit_atomic and an open transaction.")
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
    # The stable keys of the entities that this run created (`entity_ref_key`), and the payload index of each one.
    created_keys: dict[str, str] = {}
    created_index: dict[str, int] = {}
    results_by_index: dict[int, ResolutionResult] = {}
    for entity in plan.entities:
        if _cancelled():
            return _stop()
        if entity.referenced_entity_id is not None and dbm.get_entity(conn, entity.referenced_entity_id, kb_id=kb_id) is None:
            item = f"entities[{entity.index}].entity_id"
            raise ExtractionStoreError(422, "unknown_entity_reference", f"{item}: the entity {entity.referenced_entity_id!r} is not an entity of the knowledge base.", field=item)
        if entity.proposed_type is not None:
            dbm.log_proposal(conn, "entity_type", entity.proposed_type, context=entity.name, document_id=doc_id, kb_id=kb_id)
            report.proposals += 1

        def _on_judge_candidate(name1: str, name2: str, _position: int = entity.index + 1) -> None:
            if on_progress:
                on_progress("엔티티 LLM 동일체 판정", f"[{_position}/{total_entities}] '{name1}' ↔ '{name2}'")

        # In simulate mode the transaction rolls back all writes, and target-space vectors are never queried by vstore.search; suppress target sync and provider pass-through so sync_entity_space_embeddings cannot call an external embedder inside the write lock.
        simulating = commit_mode == "simulate"
        target_vec = None if simulating else embedder.target_vec(entity)
        res = resolve_or_create(conn, vstore, name=entity.name, etype=entity.etype, aliases=list(entity.aliases), observations=list(entity.all_observations), document_id=doc_id, embed_fn=embedder.embed_fn(entity), judge_fn=judgements.same_entity_fn(plan, entity, created_keys), provisional=entity.type_provisional, on_judge=_on_judge_candidate, shadow=shadows.jev if shadows is not None else None, decisions_shadow=shadows.decisions if shadows is not None else None, context_fn=shadows.context_fn if shadows is not None else None, judge_workers=judgements.entity_judge_workers, kb_id=kb_id, embed_model=embedder.pin.model, embed_provider=embedder.pin.provider, provider=None if simulating else embedder.provider, target_vec=list(target_vec) if target_vec is not None else None, fail_on_target_error=False if simulating else embedder.fail_on_target_error, worldview=entity.worldview, reference_entity_id=entity.referenced_entity_id)
        ent, created = res.entity, res.created
        if entity.worldview is not None:
            conn.execute(
                "UPDATE entities SET worldview_source = 'extracted' WHERE id = ? AND kb_id = ? AND worldview IS NOT NULL AND worldview_source IS NULL",
                (ent.id, kb_id),
            )
        report.resolution_results.append(res)
        results_by_index[entity.index] = res
        if created:
            created_keys[ent.id] = entity.stable_key
            created_index[ent.id] = entity.index
        resolved[entity.index] = ent
        report.resolved_entity_ids[entity.index] = ent.id
        # The evidence row of each statement holds the judgement of this document (U6): `real` for `observations` of a judged entity, `fictional` for `fictional_observations`, and None for the statements of a content that is not judged.
        real_evidence: Worldview | None = "real" if entity.worldview is not None else None
        statements: list[tuple[str, Worldview | None]] = [*((o, real_evidence) for o in entity.observations), *((o, "fictional") for o in entity.fictional_observations)]
        for obs_text, obs_worldview in statements:
            obs_prop = dbm.upsert_proposition(conn, kb_id=kb_id, subject_entity_id=ent.id, predicate="observation", object_entity_id=None, literal_text=obs_text, origin="asserted", provisional=entity.observation_provisional, confidence=1.0, recorded_at=provenance.recorded_at, commit=False)
            dbm.add_proposition_evidence(conn, proposition_id=str(obs_prop["id"]), kb_id=kb_id, document_id=doc_id, extraction_id=provenance.extraction_id, recorded_at=provenance.recorded_at, worldview=obs_worldview, worldview_source="extracted" if obs_worldview is not None else None, commit=False)
        # The observations of one entity are one commit. The next entity calls the ports (embedding, judgement), and no write transaction stays open across a provider call.
        conn.commit()
        if created:
            report.entities_created += 1
            report.new_entity_names.append(ent.name)
        else:
            report.entities_linked += 1
            report.linked_entity_names.append(ent.name)
        if res.decision is not None:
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
    if commit_mode == "simulate":
        # The heatmap changes no judgement request; the simulation does not compute it (it reads all entities of the knowledge base).
        pass
    elif plan.entities:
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
        if dbm.upsert_relation(conn, relation, kb_id=kb_id, origin="asserted", valid_from=ev.valid_from, valid_to=ev.valid_to, extraction_id=provenance.extraction_id, worldview=rel.worldview, worldview_source="extracted" if rel.worldview is not None else None, commit=True):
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
                    eval_items.append((e_node, cand, score, build_relation_request(e_node, cand, score, context=relation_context, created_keys=created_keys, knowledge_type=plan.knowledge_type)))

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
                relation_shadow_call = decisions_shadow.submit_relations([(_relation_side(e_node), _relation_side(cand)) for e_node, cand, _, _ in eval_items], context=relation_context, worldview=relation_shadow_worldview([request for _, _, _, request in eval_items]))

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
                log_entry: dict[str, Any] = {"a_id": e_node.id, "a_name": e_node.name, "a_type": e_node.type, "b_id": cand.id, "b_name": cand.name, "b_type": cand.type, "score": eval_items[pair_idx][2], "timestamp": time.time(), "judge": {"status": judgements.no_answer_status, "judge_ms": judge_ms}, "edge_added": False}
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

    # The class check of the bridge targets against the resolved types (`D26`). It makes no write. It runs before the watch step, thus a refused run writes no watch fields, and before the return of the `simulate` mode, thus the dry run gives the error of the commit.
    for entity in plan.entities:
        resolved_ent = resolved.get(entity.index)
        if resolved_ent is None:
            continue
        for vbt in entity.bridge_targets:
            if not layer_lexicon.is_bridge_class_compatible(resolved_ent.type, vbt.target_entity_type, vbt.bridge_kind):
                if commit_mode == "per_entity":
                    conn.rollback()
                raise ExtractionStoreError(422, "bridge_homonym_disjoint_blocked", f"resolved entity {resolved_ent.name!r} ({resolved_ent.type}) is incompatible with target type {vbt.target_entity_type!r}", field=f"entities[{entity.index}].bridge_targets")

    # The watch step (`D7`, interpretation 16): one step and one writer on both paths. The relation step committed its writes, thus no write transaction stays open across the call of the port in the `per_entity` mode.
    if provenance.classify_watch:
        if _cancelled():
            return _stop()
        stored_doc = dbm.get_document(conn, doc_id, kb_id=kb_id)
        if stored_doc is not None:
            emit_progress("주기 갱신 콘텐츠 여부 판단 중…")
            watch_request = build_watch_request(stored_doc)
            watch_started = time.perf_counter()
            classification = judgements.watch(watch_request)
            report.watch_ms = (time.perf_counter() - watch_started) * 1000.0
            if classification is not None:
                write_watch(conn, doc_id, classification, kb_id=kb_id)
                report.watch_classification = classification

    record = judgements.judgement_record()
    if record is not None:
        report.judgement_requests = judgement_request_dicts(record, plan=plan, results_by_index=results_by_index, created_index=created_index)
        # The open requests of the plan order; a request with the status `not_reached` had no part in a decision.
        report.unanswered = [str(item["request_id"]) for item in report.judgement_requests if item["status"] == "open"]
        report.unused = list(record.unused)
        report.ignored_by_entity_id = list(record.ignored_by_entity_id)
    if commit_mode == "simulate":
        return report

    # The provenance keys (`D9`) are written before the hooks: the automatic contribution copies `meta`.
    provenance_keys, provenance_removed = provenance.meta_finalizer(report)
    if _cancelled():
        return _stop()
    # The class check above passed for each bridge target.
    for entity in plan.entities:
        resolved_ent = resolved.get(entity.index)
        if resolved_ent is None:
            continue
        for vbt in entity.bridge_targets:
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


def relation_shadow_worldview(requests: Sequence[RelationJudgementRequest]) -> Worldview:
    """The worldview of the one request of the Decisions shadow about all relation pairs of a run (DECISIONS_SHADOW_DESIGN.md Section 4.2): ``fictional`` when the prompt of one pair is ``fictional``, else ``real``. The shadow has no decision role."""
    return "fictional" if any(request.worldview == "fictional" for request in requests) else "real"


def _run_post_commit_hooks(conn: sqlite3.Connection, plan: StorePlan, report: StoreReport, provenance: ExtractionProvenance) -> None:
    """The post-commit hooks in one order on both paths (`D20`), then the document merge candidate check (`D8`). ``conn`` has no open transaction of the store."""
    kb_id = plan.kb_id
    doc_id = plan.document.id
    settings = provenance.settings
    if not provenance.graph_only and settings is not None:
        start_contribution_revisions(conn, settings, kb_id=kb_id, document_id=doc_id)
    if settings is not None:
        match_document_theme(conn, kb_id=kb_id, document_id=doc_id)
    conn.commit()
    # A merge into a referenced entity is a decision of the resolver (`PP3`); its refused aliases are in its rollback payload (ALIAS_CORRECTION_DESIGN.md Section 7).
    detect_alias_corrections_after_ingest(conn, kb_id=kb_id, document_id=doc_id, decisions=list(report.decisions))
    revalidate_bridges_after_ingest(conn, kb_id=int(kb_id), document_id=doc_id)
    detect_bridge_suggestions_after_ingest(conn, kb_id=int(kb_id), document_id=doc_id)
    if not provenance.graph_only and settings is not None:
        auto_contribute_document(conn, settings, kb_id=kb_id, document_id=doc_id)
    # The document merge candidate check does not run while a transaction is open (`D8`).
    conn.commit()
    report.document_merge = run_document_merge_candidate_check(conn, kb_id=kb_id, document_id=doc_id, inbox_id=provenance.inbox_id, is_revision=provenance.is_revision)


def revalidate_bridges_after_ingest(conn: sqlite3.Connection, *, kb_id: int, document_id: str) -> None:
    """The extraction can give a worldview to the entities of the knowledge base (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 12): validate the bridges of the knowledge base again (``layer_bridges.on_worldview_changed``). No model call. A failure never fails the ingest: it rolls back its own uncommitted writes and writes a warning. The connection must have no open transaction (else a warning, and the check does not run)."""
    if conn.in_transaction:
        logging.getLogger("claire.layer_bridges").warning("bridge check after the extraction of document %s did not run: open transaction", document_id)
        return
    try:
        layer_bridges.on_worldview_changed(conn, kb_id=int(kb_id))
        conn.commit()
    except Exception as exc:  # noqa: BLE001 - the extraction is committed; the check is a side job
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        logging.getLogger("claire.layer_bridges").warning("bridge check after the extraction of document %s failed: %s: %s", document_id, type(exc).__name__, exc)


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
        conn.commit()
    except Exception as exc:  # noqa: BLE001
        logging.getLogger("claire.theme_judgement").warning("theme match of document %s failed: %s", document_id, type(exc).__name__)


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

    ``judgement_scope`` lists the selectors (same syntax) that differ only when the agent omits a judgement answer or names a candidate by ``entity_id`` (entry ``agent_unanswered``). The main `PT2` comparison, where the agent sends the answers of the API judges, does not exclude them; only the variant tests of these two inputs exclude them.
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
    AllowedPathDifference(diff_ids=("D21",), what="Transaction and embedding mechanics: partial writes after a failure (API) against none (agent); lazy against precomputed embeddings; `fail_on_target_error`.", scope=(), reason="No open transaction across a provider call (`per_entity`), against an atomic commit (`atomic`).", removed_by=None),
    AllowedPathDifference(diff_ids=("C2",), what="The agent path refuses a commit without an embedding provider; the API path stores without vectors.", scope=(), reason="C2: no fallback.", removed_by=None),
    AllowedPathDifference(diff_ids=("agent_unanswered", "entity_id_reference"), what="The agent answers the judgement requests of the dry run (same entity, cross-link, watch) and can omit an answer: the store then applies the safe default (no merge, no cross-link, no change of the watch fields) and records `agent_unanswered` in `resolution_log` and `relation_log`, where the API path records the answer of its provider. The agent can name a stored entity by `entity_id`: the resolver adds it as the first borderline candidate (trace origin `reference` when the search did not find it), and the reference is the SAME answer for it.", scope=(), reason="Section 9.3 item 3: an unanswered request never merges or links. Interpretation 15: the reference is an envelope input of the agent path. With the same answers and no reference, the two paths store the same rows (PT2).", removed_by=None, judgement_scope=("meta.resolution_log", "meta.relation_log", "meta.heatmap_matrix", "documents.watch_enabled", "documents.watch_interval", "documents.watch_reason")),
    AllowedPathDifference(diff_ids=("J-A.answer_format",), what="The agent dry run checks the `judgements` of the payload: an id that the server did not issue for the claim, an answer of the wrong kind, and a relation type that is not a seed type are errors (HTTP 422 at the commit); an answer that the run does not ask (`agent_unused`), an answer `same_entity: false` to a request that the `entity_id` reference answers (`judgement_ignored_by_entity_id`), and an `entity_id` that the resolver does not merge into the referenced entity (`entity_reference_not_used`) are warnings. The API path asks its provider and has no answer format.", scope=("dry_run.unknown_judgement_request", "dry_run.judgement_kind_mismatch", "dry_run.invalid_judgement_relation_type", "dry_run.entity_reference_not_used", "dry_run.agent_unused", "dry_run.judgement_ignored_by_entity_id"), reason="Owner decisions PO3 (J-A) and PO9 (option C): the answers come from an untrusted payload (Section 9.3 items 1 and 2).", removed_by=None),
    AllowedPathDifference(diff_ids=("PO5",), what="The Jev shadow and the Gemini Decisions shadow run only on the API path.", scope=("meta.relation_shadow",), reason="Owner decision PO5: the shadows do not run for agent-path documents.", removed_by=None),
    AllowedPathDifference(diff_ids=("D27",), what="Only the API path can enqueue the document for the link expansion (`expand_queue`) and list expansion candidates.", scope=("rows:expand_queue",), reason="AED4-rev: the expansion asks the server LLM (`select_followups`, `judge_gate`).", removed_by=None),
    AllowedPathDifference(diff_ids=("D29",), what="Only the agent path makes the permalink row of the document at the commit; the API path does not make it at the ingest.", scope=("rows:permalinks",), reason="The response contract of the agent path: the commit response has `permalink_url` (Section 6.4).", removed_by=None),
    AllowedPathDifference(diff_ids=("caller.notifications",), what="The agent path sends the notification `agent_extraction_done`; the API path reports through its job.", scope=(), reason="Transport.", removed_by=None),
    AllowedPathDifference(diff_ids=("D22",), what="On a new extraction of the same document, the agent path deletes the old `extractions` and `proposals` rows; the API path keeps them. The clean-up of the earlier run keeps each stored entity that the new payload names by reference.", scope=(), reason="Section 6.3 does not compare the re-extraction.", removed_by=None),
    AllowedPathDifference(diff_ids=("worldview_judgement",), what="Only the API path judges a stored extraction that has units without a worldview (`worldview-judge-v1`): one provider call for a document, a new `extractions` row with the judged content, and the worldview of the graph rows of the document. An agent client judges a document by a regeneration, which writes a full `extract-v15` extraction.", scope=(), reason="AED4-rev: the judgement asks the server LLM (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 14). A new extraction judges each unit on the two paths.", removed_by=None),
)
