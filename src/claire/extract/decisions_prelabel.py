from __future__ import annotations

import json
import logging
from collections import defaultdict
from typing import Any, Callable, NamedTuple, NotRequired, TypedDict

import httpx
from google.genai._gaos.errors import GenAiError, NoResponseError
from google.genai.decisions import CreateDecisionResponse, NoulAnswer

from .same_entity_rule import SAME_ENTITY_FALSE, SAME_ENTITY_TRUE

logger = logging.getLogger(__name__)

PRELABEL_ENGINE = "gemini-decisions"
PRELABEL_MODEL = "gemini-decision-1"
PRELABEL_TASK = (
    "Knowledge graph entity resolution review. Each question asks whether new_entity and one entry of candidates "
    "refer to the same real-world entity and should be one knowledge-graph node."
)
PRELABEL_INSTRUCTIONS = "Do new_entity and candidates.{key} refer to the same real-world entity?"

CreateFn = Callable[..., CreateDecisionResponse]
_CALL_ERRORS = (GenAiError, NoResponseError, httpx.HTTPError)


class Prelabel(TypedDict):
    engine: str
    model: str
    status: str
    noul: NotRequired[float]
    confidence: NotRequired[float]


class PrelabelRequest(NamedTuple):
    input_text: str
    questions: dict[str, Any]
    item_ids: dict[str, int]


def _client_create(api_key: str, *, timeout_ms: int | None = None, base_url: str | None = None) -> CreateFn:
    """The ``create`` function of one SDK client. The function holds the client: ``genai.Client.__del__`` closes the HTTP client, thus a bound method alone fails after a garbage collection with ``RuntimeError`` "client has been closed". ``base_url`` is for tests."""
    from google import genai
    from google.genai import types

    http_options = types.HttpOptions(api_version="v1beta", timeout=int(timeout_ms) if timeout_ms is not None else None, base_url=base_url)
    client = genai.Client(api_key=api_key, http_options=http_options)

    def create(**kwargs: Any) -> CreateDecisionResponse:
        return client.decisions.create(**kwargs)

    return create


def build_pair_request(
    new_entity: dict[str, Any], candidates: dict[str, Any], *, source_document: dict[str, Any] | None = None, instructions_suffix: str = "",
) -> tuple[str, dict[str, Any]]:
    """The shared input and one ``noul`` question for each candidate key. The pre-label and the ``plain`` request of the Decisions shadow use it without ``source_document``, thus a ``plain`` answer is a pre-label (DECISIONS_SHADOW_DESIGN.md DS6, DS7)."""
    questions = {
        key: {
            "type": "noul",
            "instructions": PRELABEL_INSTRUCTIONS.format(key=key) + instructions_suffix,
            "criteria": {"true_description": SAME_ENTITY_TRUE, "false_description": SAME_ENTITY_FALSE},
        }
        for key in candidates
    }
    state: dict[str, Any] = {"task": PRELABEL_TASK, "new_entity": new_entity, "candidates": candidates}
    if source_document is not None:
        state["source_document"] = source_document
    return json.dumps(state, ensure_ascii=False), questions


def build_request(items: list[dict[str, Any]]) -> PrelabelRequest:
    keys = {f"c{idx}": int(it["id"]) for idx, it in enumerate(items, 1)}
    candidates = {f"c{idx}": json.loads(it["candidate"]) for idx, it in enumerate(items, 1)}
    input_text, questions = build_pair_request(json.loads(items[0]["new_entity"]), candidates)
    return PrelabelRequest(input_text, questions, keys)


def _status(status: str) -> Prelabel:
    return Prelabel(engine=PRELABEL_ENGINE, model=PRELABEL_MODEL, status=status)


def prelabel(items: list[dict[str, Any]], *, api_key: str, create: CreateFn | None = None) -> dict[int, Prelabel]:
    if not items:
        return {}
    if not str(api_key or "").strip():
        return {int(it["id"]): _status("no_key") for it in items}
    groups: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for it in items:
        groups[(it["document_id"], it["seq"], it["decided_at"])].append(it)
    create = create or _client_create(str(api_key).strip())
    results: dict[int, Prelabel] = {}
    for group in groups.values():
        request = build_request(group)
        try:
            response = create(model=PRELABEL_MODEL, input=request.input_text, questions=request.questions)
        except _CALL_ERRORS as exc:
            logger.warning("Decisions pre-label call failed: %s", type(exc).__name__)
            for item_id in request.item_ids.values():
                results[item_id] = _status(f"error:{type(exc).__name__}")
            continue
        for key, item_id in request.item_ids.items():
            answer = (response.answers or {}).get(key)
            if isinstance(answer, NoulAnswer):
                results[item_id] = Prelabel(engine=PRELABEL_ENGINE, model=PRELABEL_MODEL, status="ok", noul=round(answer.noul, 6), confidence=round(answer.confidence, 6))
            else:
                results[item_id] = _status("error:no_answer")
    return results
