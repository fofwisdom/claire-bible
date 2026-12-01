"""Alias correction: the sweep, the labels and the streak, the role ``auto``, the duplicate judgement, and the report (docs/design/ALIAS_CORRECTION_DESIGN.md Sections 7, 9.4, 10, 12.4).

A sweep is a server batch: the CLI, the refresh loop, or (later) the console starts it. It never runs inside an ingest.
One sweep: Detect on each knowledge base of the sweep (cases are recorded), then Build case, Ask, and Route for each open case that has no answer yet (also a case with ``engine_error:<type>`` of an earlier sweep). At most 100 requests a minute; no retry in the same sweep; three engine errors in a row stop the requests for 600 s (``jev.py`` constants).

Labels (Section 10.3) are computed from the verdicts and the action log; nothing stores the streak.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections import Counter, deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..store import alias_correction as store
from ..store import db as dbm
from ..store import pair_review
from . import alias_correction as ac
from . import alias_correction_engine as engine
from .decisions_prelabel import CreateFn
from .jev import CIRCUIT_COOLDOWN_S, CIRCUIT_FAILURE_THRESHOLD
from .same_entity_rule import SAME_ENTITY_RULE_VERSION

log = logging.getLogger(__name__)

REQUESTS_PER_MINUTE = 100
AUTO_ACTOR = "engine:auto"
# The action in the log that a correct ``apply`` has, for each proposal and ``alias_present`` (Section 15 rule 5).
_EXPECTED_ACTION = {("remove", True): "remove_alias", ("move", True): "move_alias", ("remove", False): "exclude_alias", ("move", False): "exclude_alias"}


class SweepRunning(RuntimeError):
    """A sweep runs in this process now."""


_SWEEP_LOCK = threading.Lock()


# --- circuit breaker and rate limit -----------------------------------------


class Circuit:
    """Three engine errors in a row open the circuit for 600 s (the pattern of ``JevShadow``). A success sets the count to 0. A block is an answer of the engine, not an error."""

    def __init__(self, failure_threshold: int = CIRCUIT_FAILURE_THRESHOLD, cooldown_s: float = CIRCUIT_COOLDOWN_S, clock: Callable[[], float] = time.monotonic) -> None:
        self._threshold = failure_threshold
        self._cooldown_s = cooldown_s
        self._clock = clock
        self._lock = threading.Lock()
        self._failures = 0
        self._open_until = 0.0

    def is_open(self) -> bool:
        with self._lock:
            return self._clock() < self._open_until

    def record(self, *, failed: bool) -> None:
        with self._lock:
            if not failed:
                self._failures = 0
                return
            self._failures += 1
            if self._failures >= self._threshold:
                self._open_until = self._clock() + self._cooldown_s
                self._failures = 0

    def state(self) -> dict[str, Any]:
        with self._lock:
            remaining = max(0.0, self._open_until - self._clock())
            return {"open": remaining > 0, "open_for_s": round(remaining, 1), "failures_in_a_row": self._failures}


# The circuit of this process (one for the sweeps of the CLI, the refresh loop, or the server).
CIRCUIT = Circuit()


class RateLimiter:
    """At most ``per_minute`` requests in each 60 s window. ``wait`` sleeps until a request is allowed."""

    def __init__(self, per_minute: int = REQUESTS_PER_MINUTE, clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> None:
        self._per_minute = int(per_minute)
        self._clock = clock
        self._sleep = sleep
        self._starts: deque[float] = deque()

    def wait(self) -> None:
        now = self._clock()
        while self._starts and now - self._starts[0] >= 60.0:
            self._starts.popleft()
        if len(self._starts) >= self._per_minute:
            self._sleep(60.0 - (now - self._starts[0]))
            now = self._clock()
            while self._starts and now - self._starts[0] >= 60.0:
                self._starts.popleft()
        self._starts.append(now)


# The rate limit of this process: two sweeps in a row share the window.
LIMITER = RateLimiter()


# --- labels, streak, role auto ----------------------------------------------


@dataclass(frozen=True)
class Label:
    """One label of an action class (Section 10.3). ``kind``: ``apply``, ``reject``, ``confirm``, or ``rollback``."""

    case_id: int
    kb_id: int
    action_class: str
    model: str
    correct: bool
    at: float
    kind: str


def _route_of(case: dict[str, Any]) -> dict[str, Any]:
    snapshot = case.get("snapshot")
    route = snapshot.get("route") if isinstance(snapshot, dict) else None
    return route if isinstance(route, dict) else {}


def _apply_is_correct(case: dict[str, Any], verdict: dict[str, Any], expected: str, target: Any) -> bool:
    if verdict["action"] == expected:
        return expected != "move_alias" or verdict["target_entity_id"] == target
    # A move of a name collision only removes the alias from X (Y has it as its name), so a removal has the same effect.
    return case["proposal"] == engine.PROPOSAL_MOVE and case["case_class"] == "name_collision" and expected == "move_alias" and verdict["action"] == "remove_alias"


def labels(conn: sqlite3.Connection) -> list[Label]:
    """Each label of the classes ``remove`` and ``move``, the oldest first. The model of a label is the model of the answer that gave the proposal. Four queries for all cases."""
    cases = store.list_cases(conn, proposals=store.ACTION_CLASSES)
    models = store.latest_ok_models(conn)
    verdicts = store.verdicts_by_case(conn, proposals=store.ACTION_CLASSES)
    autos = store.actions_by_case(conn, actor=AUTO_ACTOR)
    out: list[Label] = []
    for case in cases:
        model_name = models.get(case["id"])
        if not model_name:
            continue
        model = str(model_name)
        cls = case["proposal"]
        expected = _EXPECTED_ACTION[(cls, bool(case["alias_present"]))]
        target = _route_of(case).get("target_entity_id")
        auto_actions = autos.get(case["id"], [])

        def add(correct: bool, at: float, kind: str) -> None:
            out.append(Label(case["id"], case["kb_id"], cls, model, correct, float(at), kind))

        for v in verdicts.get(case["id"], []):
            if v["verdict"] == "apply":
                add(_apply_is_correct(case, v, expected, target), v["updated_at"], "apply")
            elif v["verdict"] == "reject":
                add(False, v["updated_at"], "reject")
            elif v["verdict"] == "confirm" and auto_actions:
                add(True, v["updated_at"], "confirm")
        for a in auto_actions:
            if a["rolled_back_at"] is not None:
                add(False, a["rolled_back_at"], "rollback")
    out.sort(key=lambda label: (label.at, label.case_id))
    return out


def streak_of(items: Iterable[Label]) -> int:
    """The count of the latest correct labels in a row."""
    n = 0
    for label in reversed(list(items)):
        if not label.correct:
            break
        n += 1
    return n


def streak(conn: sqlite3.Connection, action_class: str, model: str = engine.MODEL, *, items: list[Label] | None = None) -> int:
    """The streak of one action class and model (Section 10.3). A wrong label sets it to 0; a new model starts a new streak. ``items``: labels that the caller read already (else they are read now)."""
    if action_class not in store.ACTION_CLASSES:
        raise ValueError(f"unknown action class: {action_class!r}")
    return streak_of(label for label in (labels(conn) if items is None else items) if label.action_class == action_class and label.model == model)


def auto_decision(conn: sqlite3.Connection, settings: dict[str, Any], action_class: str, *, model: str, applied_in_run: int, circuit_open: bool, items: list[Label] | None = None) -> tuple[bool, str]:
    """Section 10: may the sweep apply this action class now? Return (allowed, reason). The reasons: ``auto``, ``role_propose``, ``circuit_open``, ``no_run_cap``, ``run_cap_reached``, ``streak_short``. ``items``: as ``streak``."""
    if settings.get(f"{store.SETTINGS_PREFIX}role.{action_class}") != "auto":
        return False, "role_propose"
    if circuit_open:
        return False, "circuit_open"
    cap = settings.get(f"{store.SETTINGS_PREFIX}run_cap.{action_class}")
    if cap is None:
        return False, "no_run_cap"
    if applied_in_run >= int(cap):
        return False, "run_cap_reached"
    required = settings.get(f"{store.SETTINGS_PREFIX}required_streak.{action_class}")
    if required is None or streak(conn, action_class, model, items=items) < int(required):
        return False, "streak_short"
    return True, "auto"


# --- duplicate judgement (Section 9.4) ---------------------------------------


def _latest_source_document(conn: sqlite3.Connection, kb_id: int, ent: Any) -> str | None:
    sources = [s for s in dict.fromkeys(ent.sources) if s]
    if not sources:
        return None
    row = conn.execute(
        f"SELECT id FROM documents WHERE kb_id=? AND id IN ({','.join('?' for _ in sources)}) ORDER BY coalesce(fetched_at, 0) DESC, rowid DESC LIMIT 1",
        (int(kb_id), *sources),
    ).fetchone()
    return str(row[0]) if row is not None else None


# The marker in ``snapshot.route.duplicate_item`` of a duplicate case whose X has no stored source document: the next sweep tries again.
DUPLICATE_NO_DOCUMENT = "no_document"
DUPLICATE_ENTITY_MISSING = "entity_missing"


def make_duplicate_item(conn: sqlite3.Connection, case: dict[str, Any], other_id: str) -> int | str:
    """Insert the entity pair review item of a ``duplicate`` proposal (reason ``alias_collision``) and return its ID. The item needs a document: the latest source document of X (by ``fetched_at``). Return ``no_document`` when X has no stored source document, ``entity_missing`` when an entity is missing. No merge. No commit."""
    kb_id = int(case["kb_id"])
    x = dbm.get_entity(conn, case["entity_id"], kb_id=kb_id)
    y = dbm.get_entity(conn, other_id, kb_id=kb_id)
    if x is None or y is None:
        return DUPLICATE_ENTITY_MISSING
    document_id = _latest_source_document(conn, kb_id, x)
    if document_id is None:
        return DUPLICATE_NO_DOCUMENT
    item_id = pair_review.insert_alias_collision_item(conn, kb_id=kb_id, case_id=case["id"], document_id=document_id, decided_at=float(case["created_at"]), holder=x, other=y)
    return DUPLICATE_ENTITY_MISSING if item_id is None else item_id


def duplicate_judgement(conn: sqlite3.Connection, case_id: int) -> dict[str, Any] | None:
    """The pair review item of a ``duplicate`` case and its consensus label (``same``, ``different``, or None), or None when there is no item."""
    case = store.get_case(conn, case_id)
    if case is None:
        return None
    return pair_review.alias_collision_item(conn, kb_id=case["kb_id"], case_id=case_id)


# --- sweep -------------------------------------------------------------------


@dataclass
class SweepResult:
    sweep_id: int
    trigger: str
    kb_scope: str
    kb_ids: list[int]
    detected: int = 0
    stale: int = 0
    cases_asked: int = 0
    requests: int = 0
    input_tokens: int = 0
    errors: int = 0
    auto_applied: int = 0
    auto_verify_failed: int = 0
    changed_meanwhile: int = 0
    no_key: bool = False
    circuit_open: bool = False
    limit_reached: bool = False
    proposals: Counter[str] = field(default_factory=Counter)
    statuses: Counter[str] = field(default_factory=Counter)
    duplicate_items: list[int] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "sweep_id": self.sweep_id, "trigger": self.trigger, "kb_scope": self.kb_scope, "kb_ids": self.kb_ids,
            "detected": self.detected, "stale": self.stale, "cases_asked": self.cases_asked, "requests": self.requests,
            "input_tokens": self.input_tokens, "errors": self.errors, "auto_applied": self.auto_applied, "auto_verify_failed": self.auto_verify_failed,
            "changed_meanwhile": self.changed_meanwhile, "no_key": self.no_key, "circuit_open": self.circuit_open, "limit_reached": self.limit_reached,
            "proposals": dict(sorted(self.proposals.items())), "engine_status": dict(sorted(self.statuses.items())), "duplicate_items": self.duplicate_items,
        }


EmbeddingFor = Callable[[int], tuple[Any, Any]]


class _Sweep:
    def __init__(self, conn: sqlite3.Connection, result: SweepResult, *, settings: dict[str, Any], api_key: str, create: CreateFn | None, limit: int | None, data_dir: Path | None, embedding_for: EmbeddingFor | None, circuit: Circuit, limiter: RateLimiter) -> None:
        self.conn = conn
        self.result = result
        self.settings = settings
        self.api_key = api_key.strip()
        self.create = create
        self.limit = limit
        self.data_dir = data_dir
        self.embedding_for = embedding_for
        self.circuit = circuit
        self.limiter = limiter
        # The labels of this sweep: read once, read again after each automatic action.
        self._labels: list[Label] | None = None

    def _current_labels(self) -> list[Label]:
        if self._labels is None:
            self._labels = labels(self.conn)
        return self._labels

    def _set_status(self, case: dict[str, Any], status: str, *, proposal: str | None = None) -> bool:
        """Set the status only while it is the status that the sweep read (a person can decide the case on another connection during a request). False: the case changed in the meantime; the caller skips its other writes. No commit."""
        if store.set_case_status(self.conn, case["id"], status, proposal=proposal, expect=case["status"]):
            return True
        self.result.changed_meanwhile += 1
        log.info("alias correction: case %s changed during the sweep; the sweep keeps the new status", case["id"])
        return False

    def _duplicate_item(self, case: dict[str, Any], route: dict[str, Any], other_id: str) -> None:
        """Make the pair review item of a duplicate proposal and write the outcome to ``route["duplicate_item"]``: the item ID, or ``no_document`` (the next sweep tries again). No commit."""
        outcome = make_duplicate_item(self.conn, case, other_id)
        if isinstance(outcome, int):
            route["duplicate_item"] = outcome
            self.result.duplicate_items.append(outcome)
        elif outcome == DUPLICATE_NO_DOCUMENT:
            if route.get("duplicate_item") != DUPLICATE_NO_DOCUMENT:
                log.warning("alias correction: case %s has no stored source document of entity %s; no pair review item is made; the next sweeps try again", case["id"], case["entity_id"])
            route["duplicate_item"] = DUPLICATE_NO_DOCUMENT
        else:
            log.info("alias correction: case %s: no pair review item (%s)", case["id"], outcome)

    def _retry_duplicate(self, case: dict[str, Any]) -> None:
        """A duplicate case that waits for a source document of X: try the pair review item again."""
        snapshot = dict(case["snapshot"])
        route = dict(snapshot["route"])
        target = route.get("target_entity_id")
        if not target:
            return
        current = store.get_case(self.conn, case["id"])
        if current is None or current["status"] != case["status"]:
            # A person decided the case in the meantime: no item.
            return
        self._duplicate_item(case, route, str(target))
        if route.get("duplicate_item") != DUPLICATE_NO_DOCUMENT:
            snapshot["route"] = route
            store.set_case_snapshot(self.conn, case["id"], snapshot)
        self.conn.commit()

    def run_kb(self, kb_id: int) -> None:
        queue = [c["id"] for c in reversed(store.list_cases(self.conn, kb_ids=[kb_id], open_only=True))]
        applied: Counter[str] = Counter()
        i = 0
        while i < len(queue):
            case = store.get_case(self.conn, queue[i])
            i += 1
            if case is None or not store.is_open_status(case["status"]):
                continue
            if engine.is_stale(self.conn, case):
                changed = self._set_status(case, "stale")
                self.conn.commit()
                if not changed:
                    continue
                self.result.stale += 1
                # Section 7: Detect makes a new case for the changed entity; this sweep asks it too.
                queue.extend(ac.detect(self.conn, kb_id, [case["entity_id"]]).created)
                continue
            if case["status"] == "proposed":
                if _route_of(case).get("duplicate_item") == DUPLICATE_NO_DOCUMENT:
                    self._retry_duplicate(case)
                continue
            if case["status"] == "asked":
                self._route_again(case, applied)
                continue
            self._ask(case, applied)

    def _route_again(self, case: dict[str, Any], applied: Counter[str]) -> None:
        """A case with answers whose Route waited for the thresholds: route the stored answers again (no request)."""
        query = engine.latest_ok_query(self.conn, case["id"])
        snapshot = case.get("snapshot")
        if query is None:
            return
        other_keys = {} if case["case_class"] == "version_alias" or not isinstance(snapshot, dict) else dict(snapshot.get("other_keys") or {})
        r = engine.route(case, query["answers"], other_keys, self.settings)
        if r.thresholds_set:
            self._finish(case, r, str(query["model"]), applied)

    def _ask(self, case: dict[str, Any], applied: Counter[str]) -> None:
        if not self.api_key:
            self.result.no_key = True
            self._engine_error(case, "no_key")
            return
        if self.circuit.is_open():
            self.result.circuit_open = True
            return
        if self.limit is not None and self.result.requests >= self.limit:
            self.result.limit_reached = True
            return
        try:
            built = engine.build_case(self.conn, case, data_dir=self.data_dir)
        except engine.BuildError as exc:
            log.info("alias correction: case %s is stale: %s", case["id"], exc)
            changed = self._set_status(case, "stale")
            self.conn.commit()
            if changed:
                self.result.stale += 1
            return
        store.set_case_build(self.conn, case["id"], snapshot=built.snapshot, evidence=built.evidence, rule_version=SAME_ENTITY_RULE_VERSION)
        case = dict(case, snapshot=built.snapshot, evidence=built.evidence)
        if built.too_many_others:
            # Section 8.1: more than 8 others make the case unsure without a request.
            if not self._set_status(case, "proposed", proposal=engine.PROPOSAL_UNSURE):
                self.conn.rollback()
                return
            r = engine.Route(engine.PROPOSAL_UNSURE, rule=0, thresholds_set=engine.thresholds_are_set(self.settings), reason=engine.ROUTE_REASON_TOO_MANY_OTHERS)
            store.set_case_snapshot(self.conn, case["id"], dict(built.snapshot, route=r.to_dict()))
            self.conn.commit()
            self.result.proposals[engine.PROPOSAL_UNSURE] += 1
            return
        self.conn.commit()
        request = engine.build_request(case, built)
        if self.create is None:
            self.create = engine.client_create(self.api_key)
        self.limiter.wait()
        res = engine.ask(request, create=self.create)
        store.insert_query(self.conn, case_id=case["id"], engine=engine.ENGINE, model=res.model, status=res.status, answers=res.answers, input_tokens=res.input_tokens, latency_ms=res.latency_ms, sweep_id=self.result.sweep_id)
        self.result.requests += 1
        self.result.cases_asked += 1
        self.result.input_tokens += int(res.input_tokens or 0)
        self.result.statuses[res.status] += 1
        self.circuit.record(failed=res.is_error)
        if not res.ok or res.answers is None:
            self._engine_error(case, res.status.removeprefix("error:"))
            return
        self.conn.commit()
        self._finish(case, engine.route(case, res.answers, request.other_keys, self.settings), res.model, applied)

    def _engine_error(self, case: dict[str, Any], kind: str) -> None:
        # The query row of the request stays also when the case changed in the meantime.
        self._set_status(case, f"{store.ENGINE_ERROR_PREFIX}{kind}")
        self.conn.commit()
        self.result.errors += 1

    def _finish(self, case: dict[str, Any], r: engine.Route, model: str, applied: Counter[str]) -> None:
        """Store the route and set the status. ``keep`` closes the case; ``duplicate`` makes a pair review item; ``remove`` and ``move`` can be applied by the role ``auto``. When a person decided the case during the request, nothing of this is done."""
        if not r.thresholds_set:
            status = "asked"
        elif r.proposal in (engine.PROPOSAL_KEEP, engine.PROPOSAL_KEEP_AMBIGUOUS):
            status = "kept"
        else:
            status = "proposed"
        if not self._set_status(case, status, proposal=r.proposal):
            self.conn.commit()
            return
        snapshot = dict(case["snapshot"]) if isinstance(case.get("snapshot"), dict) else {}
        snapshot["route"] = r.to_dict()
        if r.proposal == engine.PROPOSAL_DUPLICATE and r.target_entity_id:
            self._duplicate_item(case, snapshot["route"], r.target_entity_id)
        store.set_case_snapshot(self.conn, case["id"], snapshot)
        self.conn.commit()
        self.result.proposals[r.proposal] += 1
        if r.proposal not in store.ACTION_CLASSES or not r.thresholds_set:
            return
        allowed, reason = auto_decision(self.conn, self.settings, r.proposal, model=model, applied_in_run=applied[r.proposal], circuit_open=self.circuit.is_open(), items=self._current_labels())
        if allowed:
            # The cached labels can only deny: a wrong label from another connection during the sweep stops auto at once (Section 10.3), thus read them again before an action.
            self._labels = None
            allowed, reason = auto_decision(self.conn, self.settings, r.proposal, model=model, applied_in_run=applied[r.proposal], circuit_open=self.circuit.is_open(), items=self._current_labels())
        if not allowed:
            log.debug("alias correction: case %s stays a proposal (%s)", case["id"], reason)
            return
        vstore, provider = self.embedding_for(int(case["kb_id"])) if self.embedding_for is not None else (None, None)
        try:
            res = ac.apply_case(self.conn, case["id"], action=r.proposal, target_entity_id=r.target_entity_id, actor=AUTO_ACTOR, account_id=None, vstore=vstore, provider=provider)
        except ac.AliasCorrectionError as exc:
            log.info("alias correction: automatic %s of case %s did not run (%s); the case stays a proposal", r.proposal, case["id"], exc.code)
            return
        # An automatic action (and a rollback by verify) changes the labels.
        self._labels = None
        if res.status == "applied":
            applied[r.proposal] += 1
            self.result.auto_applied += 1
            notify_auto_correction(self.conn, case)
        else:
            self.result.auto_verify_failed += 1


def notify_auto_correction(conn: sqlite3.Connection, case: dict[str, Any]) -> None:
    """Section 10.2: tell the editors of the knowledge base about one automatic correction. The action is committed; a failure is logged and never stops the sweep."""
    try:
        row = conn.execute("PRAGMA database_list").fetchone()
        db_file = str(row[2] or "") if row is not None else ""
        if not db_file:
            return
        from ..notifications import events

        events.alias_correction_auto(db_file, kb_id=int(case["kb_id"]), case_id=int(case["id"]))
    except Exception:  # noqa: BLE001 - a notification never fails the sweep
        log.warning("alias correction: the notification of case %s failed", case.get("id"), exc_info=True)


def sweep_is_running() -> bool:
    """True while a sweep of this process runs or is reserved (the lock of ``run_sweep``)."""
    return _SWEEP_LOCK.locked()


def reserve_sweep() -> bool:
    """Take the lock of ``run_sweep`` now, for a sweep that starts later in a thread (``run_sweep(..., reserved=True)`` releases it). False when a sweep of this process runs."""
    return _SWEEP_LOCK.acquire(blocking=False)


def release_reserved_sweep() -> None:
    """Give back a lock of ``reserve_sweep`` when the sweep does not start."""
    _SWEEP_LOCK.release()


def all_kb_ids(conn: sqlite3.Connection) -> list[int]:
    return [int(r[0]) for r in conn.execute("SELECT id FROM knowledge_bases ORDER BY id").fetchall()]


def run_sweep(
    conn: sqlite3.Connection,
    *,
    trigger: str,
    kb_ids: list[int] | None,
    api_key: str,
    create: CreateFn | None = None,
    limit: int | None = None,
    data_dir: Path | str | None = None,
    embedding_for: EmbeddingFor | None = None,
    circuit: Circuit | None = None,
    limiter: RateLimiter | None = None,
    reserved: bool = False,
) -> SweepResult:
    """One sweep (Section 7, Section 12.4). ``kb_ids`` None: all knowledge bases (scope ``all``). ``api_key``: the server Gemini key of the live settings (read by the caller at use time); empty: each case to ask gets ``engine_error:no_key`` without a request. ``limit``: at most this many requests. The settings of ``server_settings`` are read now. Raise ``SweepRunning`` when a sweep of this process runs, ``InvalidAliasCorrectionSetting`` when a stored setting is out of its range.

    The connection must have no open transaction. Each step commits. ``reserved``: the caller took the lock with ``reserve_sweep``; this call releases it in each case.
    """
    if not reserved and not _SWEEP_LOCK.acquire(blocking=False):
        raise SweepRunning("An alias correction sweep runs now.")
    try:
        if trigger not in store.SWEEP_TRIGGERS:
            raise ValueError(f"unknown sweep trigger: {trigger!r}")
        if limit is not None and limit < 0:
            raise ValueError("limit must be 0 or more")
        settings = store.read_settings(conn)
        ids = all_kb_ids(conn) if kb_ids is None else [int(k) for k in dict.fromkeys(kb_ids)]
        scope = "all" if kb_ids is None else ",".join(str(k) for k in ids)
        sweep_id = store.start_sweep(conn, trigger=trigger, kb_scope=scope)
        conn.commit()
        result = SweepResult(sweep_id, trigger, scope, ids)
        worker = _Sweep(
            conn, result, settings=settings, api_key=str(api_key or ""), create=create, limit=limit,
            data_dir=Path(data_dir) if data_dir else None, embedding_for=embedding_for,
            circuit=circuit or CIRCUIT, limiter=limiter or LIMITER,
        )
        try:
            for kb_id in ids:
                result.detected += len(ac.detect(conn, kb_id).created)
            for kb_id in ids:
                worker.run_kb(kb_id)
        finally:
            if conn.in_transaction:
                conn.rollback()
            store.finish_sweep(conn, sweep_id, cases_asked=result.cases_asked, requests=result.requests, input_tokens=result.input_tokens, errors=result.errors, auto_applied=result.auto_applied)
            conn.commit()
        return result
    finally:
        _SWEEP_LOCK.release()


def sweep_due(conn: sqlite3.Connection, *, now: float | None = None) -> tuple[bool, str]:
    """Section 12.4: is a scheduled sweep due? Return (due, reason). Due when ``sweep_enabled`` is on and the last sweep of all knowledge bases started more than ``sweep_interval_hours`` ago (or there is no sweep)."""
    settings = store.read_settings(conn)
    if not settings[store.KEY_SWEEP_ENABLED]:
        return False, "sweep_disabled"
    hours = settings[store.KEY_SWEEP_INTERVAL_HOURS]
    if hours is None:
        return False, "no_interval"
    # A sweep of some knowledge bases only does not push back the scheduled sweep of all knowledge bases.
    last = store.last_sweep(conn, kb_scope="all")
    ts = time.time() if now is None else float(now)
    if last is not None and ts - float(last["started_at"]) < float(hours) * 3600.0:
        return False, "not_due"
    return True, "due"


# --- report (Section 10.3) ---------------------------------------------------


def report(conn: sqlite3.Connection) -> dict[str, Any]:
    """For each action class and model: the streak, N, the labels, the correct and wrong labels, the precision with the 95% Wilson lower bound, and the lower bound that N correct labels give. Then the proposals by kind, the unsure count, the engine status counts, and the tokens."""
    settings = store.read_settings(conn)
    all_labels = labels(conn)
    classes: dict[str, Any] = {}
    for cls in store.ACTION_CLASSES:
        required = settings.get(f"{store.SETTINGS_PREFIX}required_streak.{cls}")
        role = settings.get(f"{store.SETTINGS_PREFIX}role.{cls}")
        run_cap = settings.get(f"{store.SETTINGS_PREFIX}run_cap.{cls}")
        models = sorted({label.model for label in all_labels if label.action_class == cls} | {engine.MODEL})
        per_model: dict[str, Any] = {}
        for model in models:
            group = [label for label in all_labels if label.action_class == cls and label.model == model]
            correct = sum(1 for label in group if label.correct)
            per_model[model] = {
                "streak": streak_of(group),
                "required_streak": required,
                "labels": len(group),
                "correct": correct,
                "wrong": len(group) - correct,
                "by_kind": dict(sorted(Counter(label.kind for label in group).items())),
                "precision": round(correct / len(group), 4) if group else None,
                "precision_low95": pair_review.wilson_low(correct, len(group)),
                "required_streak_low95": pair_review.wilson_low(int(required), int(required)) if required else None,
            }
        classes[cls] = {"role": role, "required_streak": required, "run_cap": run_cap, "models": per_model}
    proposals = dict(sorted(Counter(str(r[0]) for r in conn.execute("SELECT proposal FROM alias_correction_cases WHERE proposal IS NOT NULL").fetchall()).items()))
    statuses = dict(sorted(Counter(str(r[0]) for r in conn.execute("SELECT status FROM alias_correction_cases").fetchall()).items()))
    engine_rows = conn.execute("SELECT engine, coalesce(model, ''), status, COUNT(*), coalesce(SUM(input_tokens), 0) FROM alias_correction_queries GROUP BY engine, model, status ORDER BY engine, model, status").fetchall()
    engines: dict[str, Any] = {}
    for eng, model, status, n, tokens in engine_rows:
        entry = engines.setdefault(f"{eng}/{model}", {"engine": eng, "model": model or None, "requests": 0, "input_tokens": 0, "status": {}})
        entry["requests"] += int(n)
        entry["input_tokens"] += int(tokens)
        entry["status"][status] = int(n)
    return {
        "current_model": engine.MODEL,
        "classes": classes,
        "proposals": proposals,
        "unsure": proposals.get(engine.PROPOSAL_UNSURE, 0),
        "case_status": statuses,
        "engine": engines,
        "input_tokens": sum(int(e["input_tokens"]) for e in engines.values()),
        "last_sweep": store.last_sweep(conn),
        "circuit": CIRCUIT.state(),
    }
