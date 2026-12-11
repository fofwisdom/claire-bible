"""Gemini Decisions shadow for the entity judgement and the relation judgement (docs/design/DECISIONS_SHADOW_DESIGN.md).

The shadow has no decision effect (DS1). ``DecisionsShadow`` sends each request on a worker thread that makes the HTTP call only (no database access), never raises to the caller, makes no retry, and stops the calls for a time after failures in sequence (DS2). A failure is a status in the record.

- Entity judgement: two requests for each decision. ``plain`` has the input of the pre-label (``decisions_prelabel.build_pair_request``); ``context`` adds text windows of the source document (DS6).
- Relation judgement: one request for each document, three questions for each pair. The relation types, their descriptions, and the types that a pair can have come from the TBox (DS9, DS10).
- ``make_decisions_shadow``: the evaluator for a job, or None. The switch is the server setting ``decisions_shadow.enabled`` (read at use time), and the key is the server Gemini key, for the jobs of all accounts (DS3 to DS5).
"""

from __future__ import annotations

import concurrent.futures
import json
import logging
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from ..ontology import tbox
from .alias_correction_engine import _answer_dict, _block_code_of_http_error, _input_tokens, text_windows
from . import decisions_prelabel
from .decisions_prelabel import CreateFn, build_pair_request

logger = logging.getLogger(__name__)

ENGINE = "gemini-decisions"
MODEL = "gemini-decision-1"
ROLE = "shadow"
SETTING_ENABLED = "decisions_shadow.enabled"
INITIAL_SETTINGS: dict[str, str] = {SETTING_ENABLED: "0"}

TIMEOUT_S = 15.0
CIRCUIT_FAILURE_THRESHOLD = 3
CIRCUIT_COOLDOWN_S = 600.0
# The longest error text in a record: the status alone did not tell the cause of the first production failures (2026-12-07 to 2026-12-11)
ERROR_TEXT_MAX = 200
MAX_CANDIDATES = 24
CONTEXT_MAX_WINDOWS = 3
CONTEXT_WINDOW_CHARS = 400
CONTEXT_INSTRUCTIONS = " Use source_document as the context of new_entity."

RELATION_TASK = "Knowledge graph relation review. Each question is about one pair of entities in pairs: its two entities are a and b."
RELATION_WORLDVIEW = {
    "real": "Use established real-world facts or the context.",
    "fictional": "Use only the context and the observations. Do not use real-world facts that the context does not state.",
}
RELATION_REL_INSTRUCTIONS = "Is there a direct and meaningful relationship between pairs.{key}.a and pairs.{key}.b?"
RELATION_REL_TRUE = "A direct, factual relationship of one explicit kind holds between the two entities."
RELATION_REL_FALSE = "No clear direct relationship: the two entities only occur in one document, or they only share a broad domain."
RELATION_TYPE_INSTRUCTIONS = "Which relation type holds between pairs.{key}.a and pairs.{key}.b?"
RELATION_DIR_INSTRUCTIONS = "Which direction has the relationship between pairs.{key}.a and pairs.{key}.b?"
RELATION_DIRECTIONS = {
    "forward": "The relationship goes from a to b (a is the source).",
    "backward": "The relationship goes from b to a (b is the source).",
    "bidirectional": "The relationship is the same in the two directions.",
}
GENERIC_RELATION = "related_to"


def read_enabled(conn: sqlite3.Connection) -> bool:
    """The switch of the shadow. An absent table or key reads as off: the schema step writes the key, and a database before that step has no shadow."""
    try:
        row = conn.execute("SELECT value FROM server_settings WHERE key=?", (SETTING_ENABLED,)).fetchone()
    except sqlite3.OperationalError:
        return False
    return row is not None and str(row[0]).strip() == "1"


def write_enabled(conn: sqlite3.Connection, enabled: bool, *, updated_by: int | None) -> bool:
    conn.execute(
        "INSERT INTO server_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
        (SETTING_ENABLED, "1" if enabled else "0", time.time(), updated_by),
    )
    conn.commit()
    return bool(enabled)


# --- Requests -----------------------------------------------------------------


@dataclass
class ShadowRequest:
    input_text: str
    questions: dict[str, Any]


def source_document_context(title: str, raw_text: str, names: list[str]) -> dict[str, Any] | None:
    """The ``source_document`` of a ``context`` request: at most 3 windows of at most 400 characters around the first occurrences of the names, or None without an occurrence."""
    windows: list[str] = []
    for name in dict.fromkeys(n.strip() for n in names if isinstance(n, str) and n.strip()):
        for window in text_windows(raw_text, name, max_windows=CONTEXT_MAX_WINDOWS, width=CONTEXT_WINDOW_CHARS):
            if window not in windows:
                windows.append(window)
            if len(windows) >= CONTEXT_MAX_WINDOWS:
                break
        if len(windows) >= CONTEXT_MAX_WINDOWS:
            break
    if not windows:
        return None
    return {"title": str(title or ""), "windows": windows}


def build_entity_requests(
    new_entity: dict[str, Any], candidates: list[tuple[str, dict[str, Any]]], *, source_document: dict[str, Any] | None,
) -> tuple[dict[str, str], ShadowRequest | None, ShadowRequest | None]:
    """(question key to candidate ID, the ``plain`` request, the ``context`` request). The key order is the candidate order, as in the Jev request."""
    keys: dict[str, str] = {}
    snapshots: dict[str, dict[str, Any]] = {}
    for idx, (cand_id, snap) in enumerate(candidates[:MAX_CANDIDATES], 1):
        keys[f"c{idx}"] = cand_id
        snapshots[f"c{idx}"] = snap
    if not keys:
        return {}, None, None
    plain = ShadowRequest(*build_pair_request(new_entity, snapshots))
    context = None
    if source_document is not None:
        context = ShadowRequest(*build_pair_request(new_entity, snapshots, source_document=source_document, instructions_suffix=CONTEXT_INSTRUCTIONS))
    return keys, plain, context


def _relation_side(entity: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": str(entity.get("name") or ""),
        "type": str(entity.get("type") or ""),
        "aliases": [str(a) for a in (entity.get("aliases") or [])][:5],
        "observations": [str(o) for o in (entity.get("observations") or [])][:5],
    }


def relation_type_options(a_type: str, b_type: str) -> dict[str, str]:
    """The relation types of the TBox, without the generic one, that the TBox permits for the two entity types in one direction or the other, each with its TBox description."""
    options: dict[str, str] = {}
    for name, rel in tbox.RELATIONS.items():
        if name == GENERIC_RELATION:
            continue
        if tbox.validate_relation(name, a_type, b_type).ok or tbox.validate_relation(name, b_type, a_type).ok:
            options[name] = rel.description
    return options


def build_relation_request(pairs: list[tuple[dict[str, Any], dict[str, Any]]], *, context: str, worldview: str) -> tuple[list[str], ShadowRequest | None]:
    """(the pair key of each pair in order, the request). A pair with fewer than 2 permitted relation types has no type question."""
    keys: list[str] = []
    shared_pairs: dict[str, Any] = {}
    questions: dict[str, Any] = {}
    for idx, (a, b) in enumerate(pairs, 1):
        key = f"p{idx}"
        keys.append(key)
        side_a, side_b = _relation_side(a), _relation_side(b)
        shared_pairs[key] = {"a": side_a, "b": side_b}
        questions[f"{key}_rel"] = {
            "type": "noul",
            "instructions": RELATION_REL_INSTRUCTIONS.format(key=key),
            "criteria": {"true_description": RELATION_REL_TRUE, "false_description": RELATION_REL_FALSE},
        }
        type_options = relation_type_options(side_a["type"], side_b["type"])
        if len(type_options) >= 2:
            questions[f"{key}_type"] = {"type": "choice", "instructions": RELATION_TYPE_INSTRUCTIONS.format(key=key), "criteria": type_options}
        questions[f"{key}_dir"] = {"type": "choice", "instructions": RELATION_DIR_INSTRUCTIONS.format(key=key), "criteria": dict(RELATION_DIRECTIONS)}
    if not keys:
        return [], None
    task = f"{RELATION_TASK} {RELATION_WORLDVIEW['fictional' if worldview == 'fictional' else 'real']}"
    shared = {"task": task, "context": str(context or ""), "pairs": shared_pairs}
    return keys, ShadowRequest(json.dumps(shared, ensure_ascii=False), questions)


# --- Evaluator ----------------------------------------------------------------


@dataclass
class _Outcome:
    status: str
    latency_ms: float
    response: Any = None
    error: str = ""


@dataclass
class ShadowCall:
    """A submitted request. ``future`` is None when the request was not sent; ``skipped`` has the reason."""

    questions: dict[str, Any] = field(default_factory=dict)
    future: concurrent.futures.Future[_Outcome] | None = None
    skipped: str | None = None


@dataclass
class ShadowAnswer:
    """The record of one request (``meta``) and the answer of each question key as plain data."""

    meta: dict[str, Any]
    answers: dict[str, dict[str, Any]] = field(default_factory=dict)


def _failure_status(exc: BaseException) -> tuple[str, bool]:
    """(status, counts as a failure of the circuit). A safety block is an answer about the content, not a failure of the service."""
    code = _block_code_of_http_error(exc)
    if code is not None:
        return f"blocked:{code}", False
    http_status = getattr(exc, "status_code", None)
    if isinstance(http_status, int):
        return f"http_{http_status}", True
    return f"error:{type(exc).__name__}", True


class DecisionsShadow:
    def __init__(
        self,
        create: CreateFn,
        *,
        executor: concurrent.futures.Executor | None = None,
        timeout: float = TIMEOUT_S,
        failure_threshold: int = CIRCUIT_FAILURE_THRESHOLD,
        cooldown_s: float = CIRCUIT_COOLDOWN_S,
        clock: Any = time.monotonic,
    ):
        self._create = create
        self._executor = executor or _shared_executor()
        self.timeout = float(timeout)
        self._failure_threshold = failure_threshold
        self._cooldown_s = cooldown_s
        self._clock = clock
        self._lock = threading.Lock()
        self._failures = 0
        self._open_until = 0.0

    def _note(self, failed: bool) -> None:
        with self._lock:
            if not failed:
                self._failures = 0
                return
            self._failures += 1
            if self._failures >= self._failure_threshold:
                self._open_until = self._clock() + self._cooldown_s
                self._failures = 0

    def _call(self, request: ShadowRequest) -> _Outcome:
        started = time.perf_counter()
        try:
            response = self._create(model=MODEL, input=request.input_text, questions=request.questions)
        except Exception as exc:  # noqa: BLE001 - each failure becomes a recorded status (DS2)
            status, counts = _failure_status(exc)
            if counts:
                self._note(True)
                logger.warning("Decisions shadow call failed: %s: %s", status, str(exc)[:ERROR_TEXT_MAX])
            return _Outcome(status, round((time.perf_counter() - started) * 1000.0, 1), error=str(exc)[:ERROR_TEXT_MAX])
        self._note(False)
        return _Outcome("ok", round((time.perf_counter() - started) * 1000.0, 1), response)

    def submit(self, request: ShadowRequest | None, *, skipped: str = "no_questions") -> ShadowCall:
        if request is None or not request.questions:
            return ShadowCall(skipped=skipped)
        with self._lock:
            if self._clock() < self._open_until:
                return ShadowCall(questions=request.questions, skipped="circuit_open")
        return ShadowCall(questions=request.questions, future=self._executor.submit(self._call, request))

    def collect(self, call: ShadowCall) -> ShadowAnswer:
        """The record and the answers of one request. It waits at most ``timeout + 1`` seconds and never raises."""
        meta: dict[str, Any] = {"status": call.skipped or "skipped", "questions": len(call.questions)}
        if call.future is None:
            return ShadowAnswer(meta)
        try:
            outcome = call.future.result(timeout=self.timeout + 1.0)
        except concurrent.futures.TimeoutError:
            self._note(True)
            meta["status"] = "timeout"
            return ShadowAnswer(meta)
        except Exception as exc:  # noqa: BLE001 - a fault of the executor must not reach the resolver
            logger.warning("Decisions shadow collect failed: %s", type(exc).__name__)
            meta["status"] = f"error:{type(exc).__name__}"
            return ShadowAnswer(meta)
        meta["latency_ms"] = outcome.latency_ms
        if outcome.response is None:
            meta["status"] = outcome.status
            if outcome.error:
                meta["error"] = outcome.error
            return ShadowAnswer(meta)
        response = outcome.response
        meta["input_tokens"] = _input_tokens(response)
        raw = getattr(response, "answers", None) or {}
        answers: dict[str, dict[str, Any]] = {}
        for key, question in call.questions.items():
            parsed = _answer_dict(raw.get(key))
            if parsed is None or parsed["type"] != question["type"]:
                continue
            if parsed["type"] == "choice" and parsed["choice"] not in question["criteria"]:
                continue
            answers[key] = parsed
        meta["answered"] = len(answers)
        if not answers:
            feedback = getattr(response, "prompt_feedback", None)
            reason = getattr(feedback, "block_reason", None) if feedback is not None else None
            meta["status"] = f"blocked:{str(reason).lower()}" if reason else "error:no_answer"
        else:
            meta["status"] = "ok" if len(answers) == len(call.questions) else "partial"
        return ShadowAnswer(meta, answers)

    # --- Entity judgement ---

    def submit_entity(
        self, new_entity: dict[str, Any], candidates: list[tuple[str, dict[str, Any]]], *, source_document: dict[str, Any] | None,
    ) -> EntityShadowCall:
        keys, plain, context = build_entity_requests(new_entity, candidates, source_document=source_document)
        return EntityShadowCall(
            keys=keys,
            plain=self.submit(plain, skipped="no_candidates"),
            context=self.submit(context, skipped="no_candidates" if not keys else "no_context"),
            windows=len(source_document["windows"]) if source_document is not None else 0,
        )

    def collect_entity(self, call: EntityShadowCall) -> tuple[dict[str, Any], dict[str, dict[str, Any]], dict[str, float]]:
        """(the ``decisions_shadow`` record of the decision, candidate ID to the ``plain`` answer, candidate ID to the ``context`` probability)."""
        plain, context = self.collect(call.plain), self.collect(call.context)
        context.meta["windows"] = call.windows
        record = {"engine": ENGINE, "role": ROLE, "model": MODEL, "plain": plain.meta, "context": context.meta}
        plain_by_cand = {cand_id: plain.answers[key] for key, cand_id in call.keys.items() if key in plain.answers}
        context_by_cand = {cand_id: float(context.answers[key]["noul"]) for key, cand_id in call.keys.items() if key in context.answers}
        return record, plain_by_cand, context_by_cand

    # --- Relation judgement ---

    def submit_relations(self, pairs: list[tuple[dict[str, Any], dict[str, Any]]], *, context: str, worldview: str) -> RelationShadowCall:
        keys, request = build_relation_request(pairs, context=context, worldview=worldview)
        return RelationShadowCall(keys=keys, call=self.submit(request, skipped="no_pairs"))

    def collect_relations(self, call: RelationShadowCall) -> tuple[dict[str, Any], list[dict[str, Any] | None]]:
        """(the ``relation_shadow`` record of the document, the shadow answer of each pair in order; None for a pair without a presence answer)."""
        answer = self.collect(call.call)
        record = {"engine": ENGINE, "role": ROLE, "model": MODEL, **answer.meta}
        per_pair: list[dict[str, Any] | None] = []
        for key in call.keys:
            rel = answer.answers.get(f"{key}_rel")
            if rel is None:
                per_pair.append(None)
                continue
            entry: dict[str, Any] = {"rel_noul": rel["noul"]}
            rel_type, direction = answer.answers.get(f"{key}_type"), answer.answers.get(f"{key}_dir")
            if rel_type is not None:
                entry.update(type=rel_type["choice"], type_confidence=rel_type["confidence"])
            if direction is not None:
                entry.update(direction=direction["choice"], direction_confidence=direction["confidence"])
            per_pair.append(entry)
        return record, per_pair


@dataclass
class EntityShadowCall:
    keys: dict[str, str]
    plain: ShadowCall
    context: ShadowCall
    windows: int = 0


@dataclass
class RelationShadowCall:
    keys: list[str]
    call: ShadowCall


_executor_lock = threading.Lock()
_executor: concurrent.futures.ThreadPoolExecutor | None = None
_shadow_lock = threading.Lock()
_shadow_cache: dict[str, DecisionsShadow] = {}


def _shared_executor() -> concurrent.futures.ThreadPoolExecutor:
    global _executor
    with _executor_lock:
        if _executor is None:
            _executor = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="decisions-shadow")
        return _executor


def _client_create(api_key: str) -> CreateFn:
    return decisions_prelabel._client_create(api_key, timeout_ms=int(TIMEOUT_S * 1000))


def make_decisions_shadow(conn: sqlite3.Connection, settings: Any, *, create: CreateFn | None = None) -> DecisionsShadow | None:
    """The evaluator for one job, or None when the switch is off or the server has no Gemini key. One evaluator for each key keeps the circuit state across documents. ``create`` replaces the SDK client (tests)."""
    if not read_enabled(conn):
        return None
    api_key = str(getattr(settings, "server_gemini_api_key", "") or "").strip()
    if not api_key:
        return None
    if create is not None:
        return DecisionsShadow(create)
    with _shadow_lock:
        shadow = _shadow_cache.get(api_key)
        if shadow is None:
            shadow = DecisionsShadow(_client_create(api_key))
            _shadow_cache.clear()
            _shadow_cache[api_key] = shadow
    return shadow
