"""The one API for a worldview (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Sections 4, 6, 7, and 9).

Only a knowledge unit (an entity or a proposition) has a worldview: ``real``, ``fictional``, or not judged (``None``). A document has none. A personal knowledge base has none. A shared knowledge base has a knowledge type, which its curator declares.

This module gives transaction-agnostic helpers (the caller owns ``conn.commit()``):
- the knowledge type of a knowledge base (``kb_knowledge_type``; ``None`` for a personal knowledge base) and the effective worldview of a unit (``effective_unit_worldview``, rule U9),
- the worldview of the result of an entity merge (``merged_entity_worldview``, rule I1),
- the derived description "mixed" of an entity (``entity_is_mixed``, ``mixed_entity_ids``, rule U5),
- the count of the statements of a document by worldview (``document_statement_counts``),
- the firewall as a projection of the units of a stored extraction (``project_extraction_for_real``, ``stamp_unjudged_units``) and the rule between two shared knowledge bases (``check_shared_transfer``),
- the administrator override of the knowledge type of a shared knowledge base (``validate_override_reason``, ``record_worldview_override``, ``list_worldview_overrides``).
"""

from __future__ import annotations

import copy
import re
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from ..store import kb_collab

Worldview = Literal["real", "fictional"]

WORLDVIEWS: tuple[Worldview, ...] = ("real", "fictional")

REFUSAL_UNJUDGED = "worldview_unjudged"
REFUSAL_NO_REAL_STATEMENT = "worldview_no_real_statement"

FIREWALL_ERROR_CODES: tuple[str, ...] = ("worldview_firewall_blocked", "worldview_override_required", "worldview_firewall_admin_only", "reason_required")
AUTHORITY_ID_FORMS = (re.compile(r"wd:Q[1-9][0-9]{0,11}"), re.compile(r"isbn:(?:97[89])?[0-9]{9}[0-9X]"), re.compile(r"orcid:[0-9]{4}-[0-9]{4}-[0-9]{4}-[0-9]{3}[0-9X]"))
AUTHORITY_IDS_MAX = 10


def authority_ids(values: Any) -> list[str]:
    """Return validated, deduplicated authority identifiers matching ``AUTHORITY_ID_FORMS``, capped at ``AUTHORITY_IDS_MAX``."""
    out: list[str] = []
    for value in values if isinstance(values, list) else []:
        if isinstance(value, str) and value not in out and any(form.fullmatch(value) for form in AUTHORITY_ID_FORMS):
            out.append(value)
    return out[:AUTHORITY_IDS_MAX]


class WorldviewFirewallError(PermissionError):
    """Raised when an operation between two shared knowledge bases violates the unidirectional ``real -> fictional`` firewall or the override policy."""

    def __init__(
        self,
        code: str = "worldview_firewall_blocked",
        *,
        status_code: int = 403,
        source_worldview: str = "",
        target_worldview: str = "",
        operation: str = "",
        message: str | None = None,
    ) -> None:
        self.code = code
        self.status_code = int(status_code)
        self.source_worldview = source_worldview
        self.target_worldview = target_worldview
        self.operation = operation
        super().__init__(message or code)

    def to_details(self) -> dict[str, str]:
        return {"source_worldview": self.source_worldview, "target_worldview": self.target_worldview, "operation": self.operation}


# --- knowledge type and effective worldview (U9) ----------------------------------------------------


def kb_knowledge_type(conn: sqlite3.Connection, kb_id: int) -> Worldview | None:
    """Return the knowledge type of a shared knowledge base, or ``None`` for a personal knowledge base (rule U1: it has no worldview, thus each caller must handle ``None``).

    Raises ``LookupError`` when the knowledge base does not exist, and ``ValueError`` when a shared knowledge base has no valid knowledge type.
    """
    row = conn.execute("SELECT is_personal, knowledge_type, effective_knowledge_type FROM knowledge_bases WHERE id=?", (int(kb_id),)).fetchone()
    if row is None:
        raise LookupError(f"knowledge base {kb_id} not found")
    if int(row[0] or 0) == 1:
        return None
    knowledge_type, effective = row[1], row[2]
    # For a shared knowledge base the two columns are equal (design Section 6). The effective column is read first, as before this design, so that a database where they differ keeps the result that it had.
    if effective == "real" or (effective is None and knowledge_type == "real"):
        return "real"
    if effective == "fictional" or (effective is None and knowledge_type == "fictional"):
        return "fictional"
    raise ValueError(f"shared knowledge base {kb_id} has no valid knowledge type: knowledge_type={knowledge_type!r}, effective_knowledge_type={effective!r}")


def effective_unit_worldview(kb_type: Worldview | None, unit_worldview: str | None) -> Worldview | None:
    """Return the effective worldview of a unit (rule U9).

    A judged unit has its own worldview. A unit that is not judged has the knowledge type of its shared knowledge base (``kb_type``). In a personal knowledge base (``kb_type`` is ``None``) it stays not judged (``None``). A value that is not one of the two worldviews is "not judged", as for a stored extraction (design Section 5).
    """
    if unit_worldview == "real":
        return "real"
    if unit_worldview == "fictional":
        return "fictional"
    return kb_type


def merged_entity_worldview(first: str | None, second: str | None) -> Worldview | None:
    """Return the worldview of the entity that a merge of two entities gives (rules I1 and U8).

    A ``real`` entity and a ``fictional`` entity are never the same entity: the merge raises ``ValueError``. A merge with an entity that is not judged gives the judged worldview. Each function that merges an entity into another one calls this before it writes.
    """
    a = effective_unit_worldview(None, first)
    b = effective_unit_worldview(None, second)
    if a is not None and b is not None and a != b:
        raise ValueError(f"entity_worldview_conflict: a {a} entity and a {b} entity are never the same entity")
    return a if a is not None else b


# --- derived views (U5, Section 16) -----------------------------------------------------------------


def mixed_entity_ids(conn: sqlite3.Connection, kb_id: int, entity_ids: Sequence[str] | None = None) -> set[str]:
    """Return the ids of the mixed entities of a knowledge base (rule U5): the effective worldview of the entity is ``real``, and the effective worldview of a minimum of one active proposition whose subject is the entity is ``fictional``.

    ``entity_ids`` limits the result to these entities; ``None`` reads all entities of the knowledge base. The result is derived at each call; the store does not hold it.
    """
    # The effective worldview of each unit (rule U9): a unit that is not judged has the knowledge type of a shared knowledge base, and stays not judged in a personal knowledge base.
    try:
        kb_type = kb_knowledge_type(conn, kb_id)
    except ValueError:
        # A shared knowledge base with no valid knowledge type gives no effective worldview to its units that are not judged; only judged units count.
        kb_type = None
    entity_real = "(e.worldview = 'real' OR e.worldview IS NULL)" if kb_type == "real" else "e.worldview = 'real'"
    proposition_fictional = "(p.worldview = 'fictional' OR p.worldview IS NULL)" if kb_type == "fictional" else "p.worldview = 'fictional'"
    base = (
        f"SELECT e.id FROM entities e WHERE e.kb_id = ? AND {entity_real} "
        f"AND EXISTS (SELECT 1 FROM propositions p WHERE p.kb_id = e.kb_id AND p.subject_entity_id = e.id AND p.superseded_at IS NULL AND {proposition_fictional})"
    )
    if entity_ids is None:
        return {str(r[0]) for r in conn.execute(base, (int(kb_id),)).fetchall()}
    ids = list(dict.fromkeys(str(eid) for eid in entity_ids if eid))
    out: set[str] = set()
    for start in range(0, len(ids), 500):
        part = ids[start : start + 500]
        marks = ",".join("?" for _ in part)
        out.update(str(r[0]) for r in conn.execute(f"{base} AND e.id IN ({marks})", (int(kb_id), *part)).fetchall())
    return out


def entity_is_mixed(conn: sqlite3.Connection, entity_id: str, *, kb_id: int) -> bool:
    """Return True when the entity is mixed (rule U5). See ``mixed_entity_ids``."""
    return entity_id in mixed_entity_ids(conn, int(kb_id), [entity_id])


def document_statement_counts(conn: sqlite3.Connection, kb_id: int, document_ids: Sequence[str]) -> dict[str, dict[str, int]]:
    """Return for each given document the count of its statements by worldview: ``{"real": n, "fictional": n, "unjudged": n}``.

    A statement of a document is a proposition for which the document has a minimum of one evidence row. The worldview of the statement is the judgement of that document (``proposition_evidence.worldview``, rule U6); when the document has more than one evidence row for the proposition, ``real`` comes first, then ``fictional``, then not judged. A ``rule_inferred`` proposition is not a statement of a document: its evidence rows name the documents of its premises.
    """
    ids = list(dict.fromkeys(str(did) for did in document_ids if did))
    out: dict[str, dict[str, int]] = {did: {"real": 0, "fictional": 0, "unjudged": 0} for did in ids}
    for start in range(0, len(ids), 500):
        part = ids[start : start + 500]
        marks = ",".join("?" for _ in part)
        rows = conn.execute(
            f"""
            SELECT document_id, SUM(wv = 'real'), SUM(wv = 'fictional'), SUM(wv IS NULL)
            FROM (
                SELECT pe.document_id AS document_id,
                       CASE WHEN SUM(pe.worldview = 'real') > 0 THEN 'real' WHEN SUM(pe.worldview = 'fictional') > 0 THEN 'fictional' END AS wv
                FROM proposition_evidence pe
                JOIN propositions p ON p.id = pe.proposition_id
                WHERE pe.kb_id = ? AND pe.document_id IN ({marks}) AND p.origin != 'rule_inferred'
                GROUP BY pe.document_id, pe.proposition_id
            )
            GROUP BY document_id
            """,
            (int(kb_id), *part),
        ).fetchall()
        for r in rows:
            out[str(r[0])] = {"real": int(r[1] or 0), "fictional": int(r[2] or 0), "unjudged": int(r[3] or 0)}
    return out


# --- firewall (Section 9) ---------------------------------------------------------------------------


def check_shared_transfer(source_type: str | None, target_type: str | None, *, operation: str = "", allow_override: bool = False) -> None:
    """Enforce the unidirectional firewall between two shared knowledge bases (design Section 9, rows 3 and 4).

    ``real -> real``, ``fictional -> fictional``, and ``real -> fictional`` pass. ``fictional -> real`` raises ``WorldviewFirewallError`` unless ``allow_override`` is True (the administrator override of the knowledge type of a shared knowledge base). A value that is not a knowledge type always fails closed (``PRINCIPLES.md`` C1), also with ``allow_override``: a personal knowledge base has no knowledge type, and its documents go through ``project_extraction_for_real``.
    """
    if source_type not in WORLDVIEWS or target_type not in WORLDVIEWS:
        raise WorldviewFirewallError(
            "worldview_firewall_blocked",
            status_code=403,
            source_worldview=str(source_type),
            target_worldview=str(target_type),
            operation=operation,
            message=f"invalid worldview transition {source_type!r} -> {target_type!r}",
        )
    if target_type == "fictional" or source_type == "real" or allow_override:
        return None
    op_suffix = f" during {operation}" if operation else ""
    raise WorldviewFirewallError(
        "worldview_firewall_blocked",
        status_code=403,
        source_worldview=source_type,
        target_worldview=target_type,
        operation=operation,
        message=f"worldview firewall blocked {source_type} -> {target_type}{op_suffix}",
    )


@dataclass(frozen=True)
class ProjectionResult:
    """The result of ``project_extraction_for_real``. ``content`` is ``None`` exactly when ``refusal`` is set. ``kept_statements`` and ``dropped_statements`` count propositions (observations and relations)."""

    content: dict[str, Any] | None
    refusal: str | None
    kept_statements: int
    dropped_statements: int


def _unit_worldview(unit: Any) -> Worldview | None:
    """The worldview of one unit of a stored extraction. A unit is not judged when it is not a mapping, when its ``worldview`` key is absent, or when the value is not one of the two worldviews."""
    return effective_unit_worldview(None, unit.get("worldview")) if isinstance(unit, Mapping) else None


def _items(value: Any) -> list[Any]:
    return list(value) if isinstance(value, list) else []


def _endpoint(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def project_extraction_for_real(content: Mapping[str, Any]) -> ProjectionResult:
    """Project the stored extraction of a document for a transfer from a personal knowledge base to a ``real`` shared knowledge base (design Section 9, row 1).

    ``content`` is the JSON of ``extractions.raw_response`` as plain dicts. The statements are the observations of the entities (``observations``: true in the real world; ``fictional_observations``: true only in a fiction) and the relations.

    - A unit (an entity or a relation) that is not judged refuses the document with ``worldview_unjudged``. An entity with a worldview is judged, and its two observation lists carry the judgement of its observations.
    - Each ``real`` relation and each observation in ``observations`` stays. Each ``fictional`` relation and each observation in ``fictional_observations`` is dropped.
    - Each ``real`` entity stays. A ``fictional`` entity stays only when a kept relation names it (an endpoint is equal to the stripped ``name``) or when it has observations in ``observations``. A kept entity has an empty ``fictional_observations`` list.
    - When no ``real`` statement stays, the document is refused with ``worldview_no_real_statement``.
    - Each other key of the content, of an entity, and of a relation passes through unchanged. The input is not changed.
    """
    entities = _items(content.get("entities"))
    relations = _items(content.get("relations"))
    if any(_unit_worldview(unit) is None for unit in (*entities, *relations)):
        return ProjectionResult(content=None, refusal=REFUSAL_UNJUDGED, kept_statements=0, dropped_statements=0)

    kept_relations = [rel for rel in relations if _unit_worldview(rel) == "real"]
    needed_names = {name for rel in kept_relations for name in (_endpoint(rel.get("source")), _endpoint(rel.get("target"))) if name}
    kept = len(kept_relations)
    dropped = len(relations) - len(kept_relations)
    kept_entities: list[dict[str, Any]] = []
    for entity in entities:
        real_observations = _items(entity.get("observations"))
        kept += len(real_observations)
        dropped += len(_items(entity.get("fictional_observations")))
        if _unit_worldview(entity) == "fictional" and not real_observations and _endpoint(entity.get("name")) not in needed_names:
            continue
        projected = copy.deepcopy(dict(entity))
        if "fictional_observations" in projected:
            projected["fictional_observations"] = []
        kept_entities.append(projected)
    if kept == 0:
        return ProjectionResult(content=None, refusal=REFUSAL_NO_REAL_STATEMENT, kept_statements=0, dropped_statements=dropped)

    out = copy.deepcopy({key: value for key, value in content.items() if key not in ("entities", "relations")})
    out["entities"] = kept_entities
    out["relations"] = copy.deepcopy(kept_relations)
    return ProjectionResult(content=out, refusal=None, kept_statements=kept, dropped_statements=dropped)


def stamp_unjudged_units(content: Mapping[str, Any], worldview: Worldview) -> dict[str, Any]:
    """Return a copy of a stored extraction in which each unit that is not judged has ``worldview`` (design Section 9, row 5: the declaration of the source goes with the unit).

    A judged unit does not change. For an entity that is not judged: with ``fictional`` its ``observations`` move to the end of ``fictional_observations``; with ``real`` they stay. An entry that is not a mapping passes through unchanged.
    """
    if worldview not in WORLDVIEWS:
        raise ValueError(f"invalid worldview: {worldview!r}")
    out = copy.deepcopy(dict(content))
    for entity in _items(out.get("entities")):
        if not isinstance(entity, dict) or _unit_worldview(entity) is not None:
            continue
        entity["worldview"] = worldview
        if worldview == "fictional":
            moved = _items(entity.get("fictional_observations"))
            moved.extend(obs for obs in _items(entity.get("observations")) if obs not in moved)
            entity["fictional_observations"] = moved
            entity["observations"] = []
    for relation in _items(out.get("relations")):
        if isinstance(relation, dict) and _unit_worldview(relation) is None:
            relation["worldview"] = worldview
    return out


# --- administrator override of the knowledge type of a shared knowledge base (Section 9, rows 3 and 4) ---

MAX_OVERRIDE_REASON_LENGTH = 500


def validate_override_reason(reason: str | None) -> str:
    """Validate and strip the reason of an administrator override of the knowledge type of a shared knowledge base (1..500 chars after stripping)."""
    if not isinstance(reason, str):
        raise WorldviewFirewallError("reason_required", status_code=422, message="a non-empty reason between 1 and 500 characters is required")
    cleaned = reason.strip()
    if not cleaned or len(cleaned) > MAX_OVERRIDE_REASON_LENGTH:
        raise WorldviewFirewallError("reason_required", status_code=422, message="a non-empty reason between 1 and 500 characters is required")
    return cleaned


def record_worldview_override(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    actor_account_id: int,
    operation: str,
    from_worldview: str,
    to_worldview: str,
    reason: str | None,
    source_kb_id: int | None = None,
    document_id: str | None = None,
    now: float | None = None,
) -> int:
    """Validate override fields and insert an immutable row into ``kb_worldview_overrides`` without committing."""
    if from_worldview not in WORLDVIEWS or to_worldview not in WORLDVIEWS:
        raise ValueError(f"invalid override worldview transition: {from_worldview!r} -> {to_worldview!r}")
    op = str(operation or "").strip()
    if not op:
        raise ValueError("override operation is required")
    try:
        cleaned_reason = validate_override_reason(reason)
    except WorldviewFirewallError as exc:
        raise WorldviewFirewallError(exc.code, status_code=exc.status_code, source_worldview=from_worldview, target_worldview=to_worldview, operation=op, message=str(exc)) from None
    return kb_collab.record_worldview_override(
        conn,
        kb_id=int(kb_id),
        actor_account_id=int(actor_account_id),
        operation=op,
        from_worldview=from_worldview,
        to_worldview=to_worldview,
        reason=cleaned_reason,
        source_kb_id=source_kb_id,
        document_id=document_id,
        now=now,
    )


def list_worldview_overrides(conn: sqlite3.Connection, kb_id: int) -> list[dict[str, Any]]:
    """Return immutable ``kb_worldview_overrides`` rows for ``kb_id`` ordered by ``id``."""
    return kb_collab.list_worldview_overrides(conn, int(kb_id))
