"""Alias correction: Build case, Ask, and Route (docs/design/ALIAS_CORRECTION_DESIGN.md Sections 4.1, 7, 8).

- ``build_case``: the snapshots of X and each Y (limits of ``jev.entity_snapshot``), the evidence (Section 8.1), and the fingerprint for the stale check. No model call.
- ``build_request``: the shared input (one JSON text) and the questions of Section 8.2.
- ``ask``: one request to Gemini Decisions (``gemini-decision-1``) through an injectable ``create`` function, as ``decisions_prelabel``. It never raises: the result has a status ``ok``, ``blocked:<reason>``, or ``error:<type>``.
- ``route``: the decision table of Section 8.3. Deterministic. While a threshold is not set, the proposal is ``unsure``.

The sweep that calls these functions is ``claire.extract.alias_correction_sweep``.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from google.genai.decisions import ChoiceAnswer, NoulAnswer

from ..ontology.base import Entity, normalize_name
from ..store import alias_correction as store
from ..store import db as dbm
from .decision import Provenance
from .decisions_prelabel import CreateFn, _client_create
from .jev import entity_snapshot
from .same_entity_rule import SAME_ENTITY_FALSE, SAME_ENTITY_RULE_VERSION, SAME_ENTITY_TRUE

log = logging.getLogger(__name__)

ENGINE = "gemini-decisions"
MODEL = "gemini-decision-1"
MAX_OTHERS = 8
EVIDENCE_MAX_DOCUMENTS = 3
EVIDENCE_MAX_WINDOWS = 2
EVIDENCE_WINDOW_CHARS = 400
# The block codes of the guide (HTTP 400) and of the API reference (``prompt_feedback.block_reason``).
BLOCK_CODES = ("safety", "prohibited_content", "blocklist", "image_safety", "content_blocked", "other")

TASK = "An alias of a knowledge-graph entity can name a different thing. The questions ask which thing the alias names."
Q_NAMES_HOLDER = "alias_names_holder"
Q_OWNER = "alias_owner"
Q_SAME_PREFIX = "same_other_"
OPTION_HOLDER = "holder"
OPTION_UNLISTED = "unlisted"
OTHER_PREFIX = "other_"

NAMES_HOLDER_INSTRUCTIONS = "Does alias name holder itself?"
NAMES_HOLDER_TRUE = "alias is a spelling or case variant, an abbreviation or acronym, a translation, or a rename of holder."
NAMES_HOLDER_FALSE = "alias names a different referent: a version, release, or edition; the vendor or a product; a part; a broader or narrower concept; a related or rival thing."
OWNER_INSTRUCTIONS = "Which entity does alias name in the evidence?"
SAME_INSTRUCTIONS = "Are holder and others.{key} the same referent?"

PROPOSAL_KEEP = "keep"
PROPOSAL_KEEP_AMBIGUOUS = "keep_ambiguous"
PROPOSAL_REMOVE = "remove"
PROPOSAL_MOVE = "move"
PROPOSAL_DUPLICATE = "duplicate"
PROPOSAL_UNSURE = "unsure"
PROPOSAL_ADMIT = "admit"


# --- Build case --------------------------------------------------------------


def _fingerprint(ent: Entity) -> dict[str, Any]:
    """The facts of an entity that the stale check compares: the name, the type, and the normalized aliases."""
    return {"name": ent.name, "type": ent.type, "aliases": sorted({normalize_name(a) for a in ent.aliases if normalize_name(a)})}


def current_fingerprints(conn: sqlite3.Connection, case: dict[str, Any]) -> dict[str, Any] | None:
    """The fingerprint of X and each Y now. None when one of them does not exist."""
    kb_id = int(case["kb_id"])
    out: dict[str, Any] = {}
    for eid in [case["entity_id"], *case["other_ids"]]:
        ent = dbm.get_entity(conn, eid, kb_id=kb_id)
        if ent is None:
            return None
        out[eid] = _fingerprint(ent)
    return out


def is_stale(conn: sqlite3.Connection, case: dict[str, Any]) -> bool:
    """Section 7 "Build case": True when the case has a snapshot and X or a Y changed after it (name, type, or aliases), or one of them is missing."""
    snapshot = case.get("snapshot")
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("fingerprint"), dict):
        return False
    return current_fingerprints(conn, case) != snapshot["fingerprint"]


def _read_raw_text(conn: sqlite3.Connection, document_id: str, kb_id: int, data_dir: Path | None) -> str:
    """The raw text of a document: the column ``documents.raw_text``; when it is empty, the stored artifact (zstd or gzip) of ``data_dir``."""
    row = conn.execute("SELECT raw_text FROM documents WHERE id=? AND kb_id=?", (document_id, kb_id)).fetchone()
    text = str(row[0] or "") if row is not None else ""
    if text or data_dir is None:
        return text
    from ..store.raw import load_artifact

    return load_artifact(Path(data_dir), document_id) or ""


def text_windows(text: str, alias: str, *, max_windows: int = EVIDENCE_MAX_WINDOWS, width: int = EVIDENCE_WINDOW_CHARS) -> list[str]:
    """At most ``max_windows`` windows of at most ``width`` characters of ``text`` around the alias (case-insensitive). The windows do not overlap."""
    if not text or not alias.strip():
        return []
    out: list[str] = []
    end_of_last = 0
    for m in re.finditer(re.escape(alias.strip()), text, re.IGNORECASE):
        if m.start() < end_of_last:
            continue
        span = m.end() - m.start()
        start = max(0, m.start() - max(0, width - span) // 2)
        end = min(len(text), start + width)
        start = max(0, end - width)
        out.append(text[start:end])
        end_of_last = end
        if len(out) >= max_windows:
            break
    return out


def _evidence(conn: sqlite3.Connection, case: dict[str, Any], x: Entity, *, data_dir: Path | None) -> list[dict[str, Any]]:
    """Section 8.1 ``evidence``: at most 3 documents that gave the alias to X (``Provenance``), the newest first. For an absent alias (Section 15), the documents whose admission check refused it for X."""
    kb_id = int(case["kb_id"])
    norm = case["norm_alias"]
    sources = [s for s in dict.fromkeys(x.sources) if s]
    if not sources:
        return []
    marks = ",".join("?" for _ in sources)
    rows = conn.execute(
        f"SELECT id, title FROM documents WHERE kb_id=? AND id IN ({marks}) ORDER BY coalesce(fetched_at, 0) DESC, rowid DESC",
        (kb_id, *sources),
    ).fetchall()
    prov = Provenance(conn, kb_id)
    out: list[dict[str, Any]] = []
    for doc_id, title in rows:
        given = prov.given(str(doc_id))
        if given is None or x.id not in given:
            continue
        if case["alias_present"]:
            gave = any(normalize_name(a) == norm for a in given[x.id][1])
        else:
            gave = any(normalize_name(a) == norm for a in prov.refused(str(doc_id)).get(x.id, set()))
        if not gave:
            continue
        extracted = prov.extracted(str(doc_id)).get(x.id) or {}
        out.append({
            "document_id": str(doc_id),
            "title": str(title or ""),
            "extracted": {
                "name": str(extracted.get("name") or ""),
                "type": str(extracted.get("type") or ""),
                "aliases": [a for a in extracted.get("aliases") or [] if isinstance(a, str)],
            },
            "windows": text_windows(_read_raw_text(conn, str(doc_id), kb_id, data_dir), case["alias"]),
        })
        if len(out) >= EVIDENCE_MAX_DOCUMENTS:
            break
    return out


@dataclass
class BuiltCase:
    """The result of Build case. ``other_keys``: ``other_<n>`` to the entity ID. ``too_many_others``: more than 8 others (the case is ``unsure`` without a request)."""

    snapshot: dict[str, Any]
    evidence: list[dict[str, Any]]
    other_keys: dict[str, str]
    too_many_others: bool = False


class BuildError(ValueError):
    """X or a Y of the case does not exist."""


def build_case(conn: sqlite3.Connection, case: dict[str, Any], *, data_dir: Path | None = None) -> BuiltCase:
    """Section 7 "Build case": read X, each Y, and the evidence. No model call, no write."""
    kb_id = int(case["kb_id"])
    norm = case["norm_alias"]
    x = dbm.get_entity(conn, case["entity_id"], kb_id=kb_id)
    if x is None:
        raise BuildError(f"entity {case['entity_id']} is missing")
    others: list[Entity] = []
    for eid in case["other_ids"]:
        y = dbm.get_entity(conn, eid, kb_id=kb_id)
        if y is None:
            raise BuildError(f"entity {eid} is missing")
        others.append(y)
    holder = entity_snapshot(x.name, x.type, [a for a in x.aliases if normalize_name(a) != norm], x.observations)
    fingerprint = {x.id: _fingerprint(x), **{y.id: _fingerprint(y) for y in others}}
    other_keys = {f"{OTHER_PREFIX}{n}": y.id for n, y in enumerate(others, 1)}
    if len(others) > MAX_OTHERS:
        snapshot = {"holder": holder, "others": {}, "other_keys": other_keys, "fingerprint": fingerprint, "built_at": time.time()}
        return BuiltCase(snapshot, [], other_keys, too_many_others=True)
    snap_others = {key: entity_snapshot(y.name, y.type, y.aliases, y.observations) for key, y in zip(other_keys, others)}
    snapshot = {"holder": holder, "others": snap_others, "other_keys": other_keys, "fingerprint": fingerprint, "built_at": time.time()}
    return BuiltCase(snapshot, _evidence(conn, case, x, data_dir=data_dir), other_keys)


# --- request -----------------------------------------------------------------


@dataclass
class CaseRequest:
    input_text: str
    questions: dict[str, Any]
    other_keys: dict[str, str]


def build_request(case: dict[str, Any], built: BuiltCase) -> CaseRequest:
    """Section 8.1 and 8.2. The option keys of ``alias_owner`` are in UTF-8 byte order: ``holder`` < ``other_1`` < ... < ``unlisted``. A ``version_alias`` case has no ``other`` key."""
    with_others = case["case_class"] != "version_alias"
    others = built.snapshot["others"] if with_others else {}
    shared = {
        "task": TASK,
        "rule": {"same_entity_true": SAME_ENTITY_TRUE, "same_entity_false": SAME_ENTITY_FALSE},
        "alias": case["alias"],
        "holder": built.snapshot["holder"],
        "others": others,
        "evidence": [{"title": e["title"], "extracted": e["extracted"], "windows": e["windows"]} for e in built.evidence],
    }
    owner_options: dict[str, str] = {OPTION_HOLDER: "The entity holder."}
    for key, snap in others.items():
        owner_options[key] = f"The entity others.{key} ({snap['name']})."
    owner_options[OPTION_UNLISTED] = "A thing that is not holder and not in others."
    questions: dict[str, Any] = {
        Q_NAMES_HOLDER: {
            "type": "noul",
            "instructions": NAMES_HOLDER_INSTRUCTIONS,
            "criteria": {"true_description": NAMES_HOLDER_TRUE, "false_description": NAMES_HOLDER_FALSE},
        },
        Q_OWNER: {"type": "choice", "instructions": OWNER_INSTRUCTIONS, "criteria": owner_options},
    }
    for n, key in enumerate(others, 1):
        questions[f"{Q_SAME_PREFIX}{n}"] = {
            "type": "noul",
            "instructions": SAME_INSTRUCTIONS.format(key=key),
            "criteria": {"true_description": SAME_ENTITY_TRUE, "false_description": SAME_ENTITY_FALSE},
        }
    return CaseRequest(json.dumps(shared, ensure_ascii=False), questions, dict(built.other_keys) if with_others else {})


# --- Ask ---------------------------------------------------------------------


@dataclass
class AskResult:
    status: str
    model: str
    answers: dict[str, Any] | None = None
    input_tokens: int | None = None
    latency_ms: float | None = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    @property
    def is_error(self) -> bool:
        return self.status.startswith("error:")


def _block_code_of_http_error(exc: BaseException) -> str | None:
    """The block code of an HTTP 400 error (the guide), or None."""
    if getattr(exc, "status_code", None) != 400:
        return None
    body = getattr(exc, "body", None)
    texts: list[str] = []
    try:
        data = json.loads(body) if isinstance(body, str) and body.strip() else None
    except ValueError:
        data = None

    def collect(value: Any) -> None:
        if isinstance(value, dict):
            for v in value.values():
                collect(v)
        elif isinstance(value, list):
            for v in value:
                collect(v)
        elif isinstance(value, str):
            texts.append(value)

    collect(data)
    for text in texts:
        if text.strip().lower() in BLOCK_CODES:
            return text.strip().lower()
    return None


def _answer_dict(answer: Any) -> dict[str, Any] | None:
    if isinstance(answer, NoulAnswer):
        return {"type": "noul", "noul": round(float(answer.noul), 6), "confidence": round(float(answer.confidence), 6)}
    if isinstance(answer, ChoiceAnswer):
        return {
            "type": "choice",
            "choice": answer.choice,
            "confidence": round(float(answer.confidence), 6),
            "probabilities": {k: round(float(v), 6) for k, v in sorted(answer.probabilities.items())},
        }
    return None


def parse_answers(response: Any, request: CaseRequest) -> dict[str, Any] | None:
    """The answers of each question as plain data, or None when an answer is missing or has the wrong type."""
    answers = getattr(response, "answers", None) or {}
    out: dict[str, Any] = {}
    for key, question in request.questions.items():
        parsed = _answer_dict(answers.get(key))
        if parsed is None or parsed["type"] != question["type"]:
            return None
        if parsed["type"] == "choice" and parsed["choice"] not in question["criteria"]:
            return None
        out[key] = parsed
    return out


def _input_tokens(response: Any) -> int | None:
    usage = getattr(response, "usage", None)
    value = getattr(usage, "total_input_tokens", None) if usage is not None else None
    return int(value) if isinstance(value, int) else None


def ask(request: CaseRequest, *, create: CreateFn) -> AskResult:
    """One request. Never raises. ``blocked:<reason>``: an HTTP 400 with a block code, or empty answers with ``prompt_feedback.block_reason``. ``error:<type>``: any other failure, or a missing answer (``error:no_answer``)."""
    started = time.perf_counter()
    try:
        response = create(model=MODEL, input=request.input_text, questions=request.questions)
    except Exception as exc:  # noqa: BLE001 - each failure becomes a recorded status (principle C2)
        latency = round((time.perf_counter() - started) * 1000.0, 1)
        code = _block_code_of_http_error(exc)
        if code is not None:
            return AskResult(f"blocked:{code}", MODEL, latency_ms=latency)
        log.warning("alias correction: Decisions call failed: %s", type(exc).__name__)
        return AskResult(f"error:{type(exc).__name__}", MODEL, latency_ms=latency)
    latency = round((time.perf_counter() - started) * 1000.0, 1)
    tokens = _input_tokens(response)
    if not (getattr(response, "answers", None) or {}):
        feedback = getattr(response, "prompt_feedback", None)
        reason = getattr(feedback, "block_reason", None) if feedback is not None else None
        if reason:
            return AskResult(f"blocked:{str(reason).lower()}", MODEL, input_tokens=tokens, latency_ms=latency)
        return AskResult("error:no_answer", MODEL, input_tokens=tokens, latency_ms=latency)
    answers = parse_answers(response, request)
    if answers is None:
        return AskResult("error:no_answer", MODEL, input_tokens=tokens, latency_ms=latency)
    return AskResult("ok", MODEL, answers=answers, input_tokens=tokens, latency_ms=latency)


def client_create(api_key: str) -> CreateFn:
    """The ``create`` function of the SDK client for the server key (as the pre-label)."""
    return _client_create(api_key)


# --- Route -------------------------------------------------------------------


@dataclass
class Route:
    """The result of Route. ``rule``: the order of the table row that applied (1 to 5), or 0 when no row applied; then ``reason`` tells why (``thresholds_unset`` or ``too_many_others``)."""

    proposal: str
    target_entity_id: str | None = None
    rule: int = 5
    thresholds_set: bool = True
    detail: dict[str, Any] = field(default_factory=dict)
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out = {"proposal": self.proposal, "target_entity_id": self.target_entity_id, "rule": self.rule, "thresholds_set": self.thresholds_set, "rule_version": SAME_ENTITY_RULE_VERSION}
        if self.reason is not None:
            out["reason"] = self.reason
        return out


ROUTE_REASON_THRESHOLDS_UNSET = "thresholds_unset"
ROUTE_REASON_TOO_MANY_OTHERS = "too_many_others"


def thresholds_are_set(settings: dict[str, Any]) -> bool:
    return all(v is not None for v in thresholds_of(settings).values())


def thresholds_of(settings: dict[str, Any]) -> dict[str, float | None]:
    return {k.removeprefix(store.SETTINGS_PREFIX): settings.get(k) for k in store.THRESHOLD_KEYS}


def route(case: dict[str, Any], answers: dict[str, Any], other_keys: dict[str, str], settings: dict[str, Any]) -> Route:
    """Section 8.3. For an absent alias (Section 15 rule 5) a ``keep`` or ``keep_ambiguous`` becomes ``admit``; ``remove`` and ``move`` stay (the action is an exclusion)."""
    t = thresholds_of(settings)
    if any(v is None for v in t.values()):
        return Route(PROPOSAL_UNSURE, rule=0, thresholds_set=False, reason=ROUTE_REASON_THRESHOLDS_UNSET)
    t_same, t_keep, t_drop, t_c = (float(t[k] or 0.0) for k in ("t_same", "t_keep", "t_drop", "t_c"))
    p_h = float(answers[Q_NAMES_HOLDER]["noul"])
    owner = answers[Q_OWNER]
    o, c = str(owner["choice"]), float(owner["confidence"])
    same = {key: float(answers[f"{Q_SAME_PREFIX}{n}"]["noul"]) for n, key in enumerate(other_keys, 1) if f"{Q_SAME_PREFIX}{n}" in answers}
    if same:
        best_key = max(same, key=lambda k: (same[k], -list(other_keys).index(k)))
        if same[best_key] >= t_same:
            return Route(PROPOSAL_DUPLICATE, other_keys[best_key], rule=1)
    if p_h >= t_keep and o == OPTION_HOLDER and c >= t_c:
        if not case["alias_present"]:
            return Route(PROPOSAL_ADMIT, rule=2)
        keep = PROPOSAL_KEEP_AMBIGUOUS if case["case_class"] in ("name_collision", "shared_alias") else PROPOSAL_KEEP
        return Route(keep, rule=2)
    if p_h <= t_drop and o in other_keys and c >= t_c:
        return Route(PROPOSAL_MOVE, other_keys[o], rule=3)
    if p_h <= t_drop and o == OPTION_UNLISTED and c >= t_c:
        return Route(PROPOSAL_REMOVE, rule=4)
    return Route(PROPOSAL_UNSURE, rule=5)


def latest_ok_query(conn: sqlite3.Connection, case_id: int) -> dict[str, Any] | None:
    """The latest query of the case with the status ``ok``."""
    for q in reversed(store.queries_of_case(conn, case_id)):
        if q["status"] == "ok" and isinstance(q.get("answers"), dict):
            return q
    return None

