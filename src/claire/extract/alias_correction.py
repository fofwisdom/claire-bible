"""Alias correction: Detect, the actions, the rollback, and the verify step (docs/design/ALIAS_CORRECTION_DESIGN.md Sections 6, 7, 9, 15).

No function here calls a model. The storage is ``claire.store.alias_correction``.

- ``detect``: the rules of Section 6 on a set of entities or on a whole knowledge base. It makes open cases (``alias_present=1``).
- ``detect_after_ingest``: Detect on the entities that the decisions of one document merged or created, and one case (``alias_present=0``) for each alias that the admission check refused.
- ``apply_case``, ``reject_case``, ``rollback_action``, ``confirm_action``: Section 9 and Section 15 rule 5.

Embeddings: when the knowledge base has a target space, the resolver writes the embeddings of a changed entity again (``sync_entity_space_embeddings``). An action does the same when the caller gives ``vstore`` and ``provider``. Without them, the result has ``embedding_synced=False`` and the log gets a warning; the entity search index (FTS) is always written.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Generator, Iterable
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from ..ontology.base import Entity, normalize_name
from ..store import alias_correction as store
from ..store import db as dbm
from ..store.vectors import read_kb_embedding_spaces
from .decision import REFUSED_ALIASES_KEY, Provenance, ResolutionDecision
from .resolver import _VERSION_RE, sync_entity_space_embeddings

log = logging.getLogger(__name__)

DETECTOR_VERSION = "ac1-detect-1"
# The actions that a person selects. The action in the log depends on ``alias_present`` (Section 15 rule 5).
USER_ACTIONS = ("remove", "move", "exclude", "admit")


class AliasCorrectionError(ValueError):
    """An action cannot run. ``code`` is a short English key; the message is ASD-STE100 English."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Suspect:
    entity_id: str
    alias: str
    norm_alias: str
    case_class: str
    other_ids: tuple[str, ...]


@dataclass
class DetectResult:
    created: list[int] = field(default_factory=list)
    skipped: int = 0
    suspects: list[Suspect] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        out = {c: 0 for c in store.CASE_CLASSES}
        for s in self.suspects:
            out[s.case_class] += 1
        return out


@dataclass
class ActionResult:
    action_id: int
    case_id: int
    action: str
    status: str
    embedding_synced: bool | None
    verify_problems: list[str] = field(default_factory=list)


@dataclass
class RollbackResult:
    action_id: int
    restored: bool
    reason: str
    embedding_synced: bool | None
    # Entities that keep an alias that the action added, because a later source gave it (or the source is not known).
    kept_added: list[str] = field(default_factory=list)


# --- lookup of names and aliases -------------------------------------------


class _Lookup:
    """Name holders and alias holders of one knowledge base, for normalized text."""

    def name_holders(self, norm: str) -> set[str]:
        raise NotImplementedError

    def alias_holders(self, norm: str) -> set[str]:
        raise NotImplementedError


class _IndexLookup(_Lookup):
    """An in-memory index of all entities of a knowledge base (for a scan of the whole knowledge base)."""

    def __init__(self, entities: Iterable[Entity]) -> None:
        self._names: dict[str, set[str]] = {}
        self._aliases: dict[str, set[str]] = {}
        for ent in entities:
            self._names.setdefault(ent.norm_name, set()).add(ent.id)
            for a in ent.aliases:
                n = normalize_name(a)
                if n and n != ent.norm_name:
                    self._aliases.setdefault(n, set()).add(ent.id)

    def name_holders(self, norm: str) -> set[str]:
        return set(self._names.get(norm, ()))

    def alias_holders(self, norm: str) -> set[str]:
        return set(self._aliases.get(norm, ()))


class _DbLookup(_Lookup):
    """Queries of the database (for a small set of entities: the index of ``entities(kb_id, norm_name)`` and the alias scan of ``find_entities_by_name_or_alias``)."""

    def __init__(self, conn: sqlite3.Connection, kb_id: int) -> None:
        self.conn = conn
        self.kb_id = int(kb_id)

    def name_holders(self, norm: str) -> set[str]:
        return {str(r[0]) for r in self.conn.execute("SELECT id FROM entities WHERE kb_id=? AND norm_name=?", (self.kb_id, norm)).fetchall()}

    def alias_holders(self, norm: str) -> set[str]:
        return {e.id for e in dbm.find_entities_by_name_or_alias(self.conn, norm, kb_id=self.kb_id) if e.norm_name != norm and any(normalize_name(a) == norm for a in e.aliases)}


def _version_tokens(text: str) -> set[str]:
    return set(_VERSION_RE.findall(text))


def _suspect_of_alias(ent: Entity, alias: str, norm: str, lookup: _Lookup) -> Suspect | None:
    """The rule of Section 6 for one alias of one entity, in the order name collision, shared alias, version alias."""
    if not norm or norm == ent.norm_name:
        return None
    names = lookup.name_holders(norm) - {ent.id}
    if names:
        return Suspect(ent.id, alias, norm, "name_collision", tuple(sorted(names)))
    holders = lookup.alias_holders(norm) - {ent.id}
    if holders:
        return Suspect(ent.id, alias, norm, "shared_alias", tuple(sorted(holders)))
    if _version_tokens(alias) - _version_tokens(ent.name):
        return Suspect(ent.id, alias, norm, "version_alias", ())
    return None


def suspects_of_entity(ent: Entity, lookup: _Lookup) -> list[Suspect]:
    out: list[Suspect] = []
    seen: set[str] = set()
    for alias in ent.aliases:
        norm = normalize_name(alias)
        if norm in seen:
            continue
        seen.add(norm)
        suspect = _suspect_of_alias(ent, alias, norm, lookup)
        if suspect is not None:
            out.append(suspect)
    return out


def _holders_of_name(conn: sqlite3.Connection, kb_id: int, ent: Entity, lookup: _Lookup) -> list[Suspect]:
    """The other side of a name collision: each entity H that has the name of ``ent`` as an alias gets a suspect (H is the holder)."""
    out: list[Suspect] = []
    for holder_id in sorted(lookup.alias_holders(ent.norm_name) - {ent.id}):
        holder = dbm.get_entity(conn, holder_id, kb_id=kb_id)
        if holder is None:
            continue
        alias = next((a for a in holder.aliases if normalize_name(a) == ent.norm_name), None)
        if alias is None:
            continue
        suspect = _suspect_of_alias(holder, alias, ent.norm_name, lookup)
        if suspect is not None:
            out.append(suspect)
    return out


# --- Detect ------------------------------------------------------------------


def _has_case(conn: sqlite3.Connection, kb_id: int, suspect: Suspect) -> bool:
    """True when an open case exists for the alias, or a decided case with the same class and the same others."""
    for case in store.cases_for_alias(conn, kb_id=kb_id, entity_id=suspect.entity_id, norm_alias=suspect.norm_alias):
        if store.is_open_status(case["status"]):
            return True
        if case["status"] in store.DECIDED_STATUSES and case["case_class"] == suspect.case_class and sorted(case["other_ids"]) == sorted(suspect.other_ids):
            return True
    return False


def detect(conn: sqlite3.Connection, kb_id: int, entity_ids: Iterable[str] | None = None, *, make_cases: bool = True) -> DetectResult:
    """Run the rules of Section 6. ``entity_ids`` None: each entity of the knowledge base. Else only these entities, and each entity that has the name of one of them as an alias.

    With ``make_cases`` each new suspect becomes an open case (``alias_present=1``); a suspect with an open case, or with a decided case of the same class and others, is skipped. Commit when a case is made. No model call; the graph does not change.
    """
    kb_id = int(kb_id)
    result = DetectResult()
    suspects: list[Suspect] = []
    if entity_ids is None:
        entities = dbm.all_entities(conn, kb_id=kb_id)
        lookup: _Lookup = _IndexLookup(entities)
        for ent in entities:
            suspects.extend(suspects_of_entity(ent, lookup))
    else:
        lookup = _DbLookup(conn, kb_id)
        for eid in dict.fromkeys(entity_ids):
            ent = dbm.get_entity(conn, eid, kb_id=kb_id)
            if ent is None:
                continue
            suspects.extend(suspects_of_entity(ent, lookup))
            suspects.extend(_holders_of_name(conn, kb_id, ent, lookup))
    unique: dict[tuple[str, str], Suspect] = {}
    for s in suspects:
        unique.setdefault((s.entity_id, s.norm_alias), s)
    result.suspects = list(unique.values())
    if not make_cases:
        return result
    for s in result.suspects:
        if _has_case(conn, kb_id, s):
            result.skipped += 1
            continue
        case_id = store.create_case(conn, kb_id=kb_id, entity_id=s.entity_id, alias=s.alias, norm_alias=s.norm_alias, alias_present=True, case_class=s.case_class, other_ids=s.other_ids, detector_version=DETECTOR_VERSION)
        if case_id is None:
            result.skipped += 1
        else:
            result.created.append(case_id)
    if result.created:
        conn.commit()
    return result


def detect_after_ingest(conn: sqlite3.Connection, kb_id: int, decisions: Iterable[Any], *, extra_entity_ids: Iterable[str] = ()) -> DetectResult:
    """Detect after the ingest of one document (Section 7, Section 15 rule 4).

    ``decisions``: the ``ResolutionDecision`` objects (or their dicts) of the document. Detect runs on each entity that a ``MERGE`` or a ``CREATE_NEW`` decision names, and on ``extra_entity_ids``. Each alias of ``rollback_payload.refused_aliases`` becomes an open case with ``alias_present=0``, class ``name_collision``, and ``other_ids=[Y]``, when the alias is not on the entity and no case covers it. Commit.
    """
    kb_id = int(kb_id)
    entity_ids: list[str] = list(extra_entity_ids)
    refused: list[tuple[str, str, str]] = []
    for item in decisions:
        dec = item if isinstance(item, ResolutionDecision) else ResolutionDecision.from_dict(item) if isinstance(item, dict) else None
        if dec is None or dec.decision not in ("MERGE", "CREATE_NEW") or not dec.target_entity_id:
            continue
        entity_ids.append(str(dec.target_entity_id))
        payload = dec.rollback_payload if isinstance(dec.rollback_payload, dict) else {}
        for r in payload.get(REFUSED_ALIASES_KEY) or []:
            if isinstance(r, dict) and isinstance(r.get("alias"), str) and isinstance(r.get("other_id"), str):
                refused.append((str(dec.target_entity_id), r["alias"], r["other_id"]))
    result = detect(conn, kb_id, entity_ids)
    made = False
    for entity_id, alias, other_id in refused:
        ent = dbm.get_entity(conn, entity_id, kb_id=kb_id)
        norm = normalize_name(alias)
        if ent is None or not norm or any(normalize_name(a) == norm for a in ent.aliases):
            continue
        suspect = Suspect(entity_id, alias, norm, "name_collision", (other_id,))
        result.suspects.append(suspect)
        if _has_case(conn, kb_id, suspect):
            result.skipped += 1
            continue
        case_id = store.create_case(conn, kb_id=kb_id, entity_id=entity_id, alias=alias, norm_alias=norm, alias_present=False, case_class="name_collision", other_ids=[other_id], detector_version=DETECTOR_VERSION)
        if case_id is None:
            result.skipped += 1
        else:
            result.created.append(case_id)
            made = True
    if made:
        conn.commit()
    return result


# --- actions -----------------------------------------------------------------


@contextmanager
def _write_transaction(conn: sqlite3.Connection) -> Generator[None]:
    """One write transaction that starts before the reads (``BEGIN IMMEDIATE``), so that no other connection writes between the read of a row and its write. Commit at the end; roll back on an error."""
    if conn.in_transaction:
        raise RuntimeError("an alias correction action needs its own transaction: commit or roll back the open transaction first")
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.rollback()
        raise
    conn.commit()


def _log_action_name(case: dict[str, Any], action: str) -> str:
    if action not in USER_ACTIONS:
        raise AliasCorrectionError("unknown_action", f"Unknown action {action!r}. Use one of: {', '.join(USER_ACTIONS)}.")
    if case["alias_present"]:
        if action == "remove":
            return "remove_alias"
        if action == "move":
            return "move_alias"
        raise AliasCorrectionError("action_needs_absent_alias", f"The action {action!r} is only for an alias that is not on the entity (a refused alias).")
    if action == "admit":
        return "admit_alias"
    # Section 15 rule 5: for an absent alias, a removal and a move make an exclusion only.
    return "exclude_alias"


def _sync_embeddings(conn: sqlite3.Connection, kb_id: int, entities: list[Entity], vstore: Any, provider: Any) -> bool | None:
    """As the resolver: write the embeddings again only when the knowledge base has a target space. None: not necessary. False: necessary, but no provider was given or the write failed."""
    if not entities:
        return None
    active_sid, target_sid = read_kb_embedding_spaces(conn, kb_id)
    if not (target_sid and target_sid != active_sid):
        return None
    if vstore is None or provider is None:
        log.warning("alias correction: knowledge base %s has a target embedding space, but no provider was given; the embeddings of %s are not written again", kb_id, [e.id for e in entities])
        return False
    try:
        for ent in entities:
            sync_entity_space_embeddings(conn, vstore, provider, ent, kb_id=kb_id, write_active=True)
    except Exception as exc:  # noqa: BLE001 - the graph change is committed; the embedding can be written again later
        if conn.in_transaction:
            conn.rollback()
        log.warning("alias correction: embedding write failed for knowledge base %s: %s", kb_id, exc)
        return False
    return True


def embedding_tools(settings: Any, conn: sqlite3.Connection, kb_id: int) -> tuple[Any, Any]:
    """The vector store and the provider for an action, only when the knowledge base has a target embedding space (as the resolver). Else (None, None). ``settings``: the server settings as they are now."""
    from ..store.vectors import make_vector_store

    active_sid, target_sid = read_kb_embedding_spaces(conn, kb_id)
    if not (target_sid and target_sid != active_sid):
        return None, None
    from ..store.knowledge_base import get_kb_manager
    from .provider import get_provider

    kb_settings = get_kb_manager(settings).get_settings_for_kb(kb_id, settings)
    return make_vector_store(conn, "brute", kb_id=kb_id), get_provider(kb_settings)


def _alias_suspect(ent: Entity, norm: str, lookup: _Lookup) -> Suspect | None:
    """The suspect of the alias ``norm`` on ``ent`` now, or None (no such alias, or no rule applies)."""
    alias = next((a for a in ent.aliases if normalize_name(a) == norm), None)
    if alias is None:
        return None
    return _suspect_of_alias(ent, alias, norm, lookup)


def _verify(conn: sqlite3.Connection, case: dict[str, Any], action: dict[str, Any], before_suspects: dict[str, Suspect | None]) -> list[str]:
    """Section 7 "Verify": Detect again on X and Y for the alias of the action. Only a problem that the action made counts: a suspect that the entity had before the action, with no new other entity, is not a problem (its class can change when the action removes another holder: a hidden version alias shows). Return the problems (empty: clean)."""
    kb_id = int(case["kb_id"])
    problems: list[str] = []
    names = action["before"].get("names") or {}
    lookup = _DbLookup(conn, kb_id)
    for eid, name in names.items():
        ent = dbm.get_entity(conn, eid, kb_id=kb_id)
        if ent is None:
            problems.append(f"entity {eid} is missing")
            continue
        if ent.name != name:
            problems.append(f"the name of entity {eid} changed")
            continue
        suspect = _alias_suspect(ent, case["norm_alias"], lookup)
        if suspect is None:
            continue
        # An admitted alias is a name collision with the others of its case by definition: the person decided to keep it.
        if action["action"] == "admit_alias" and eid == case["entity_id"] and suspect.case_class == "name_collision" and set(suspect.other_ids) <= set(case["other_ids"]):
            continue
        prior = before_suspects.get(eid)
        if prior is not None and set(suspect.other_ids) <= set(prior.other_ids):
            continue
        problems.append(f"new {suspect.case_class} case on entity {eid} for alias {suspect.alias!r}")
    return problems


def apply_case(
    conn: sqlite3.Connection,
    case_id: int,
    *,
    action: str,
    actor: str,
    account_id: int | None,
    target_entity_id: str | None = None,
    vstore: Any = None,
    provider: Any = None,
) -> ActionResult:
    """Apply one action to an open case in one transaction: the change of the aliases, the log row, the exclusion, the case status, and the verdict of ``account_id`` (when given). Verify runs in the same transaction; a problem restores the state before the action exactly, marks the action as rolled back by ``verify``, and sets the case to ``verify_failed``.

    The transaction starts (``BEGIN IMMEDIATE``) before the read of the case, X, and Y: no other write can come between the read and the write. The connection must have no open transaction.
    ``action``: ``remove``, ``move`` (with ``target_entity_id``), ``exclude``, or ``admit``. ``actor``: ``account:<id>`` or ``engine:auto``.
    """
    with _write_transaction(conn):
        case = store.get_case(conn, case_id)
        if case is None:
            raise AliasCorrectionError("case_not_found", f"Case {case_id} does not exist.")
        if not store.is_open_status(case["status"]):
            raise AliasCorrectionError("case_closed", f"Case {case_id} has the status {case['status']!r}. Only an open case can get an action.")
        log_action = _log_action_name(case, action)
        kb_id = int(case["kb_id"])
        norm = case["norm_alias"]
        x = dbm.get_entity(conn, case["entity_id"], kb_id=kb_id)
        if x is None:
            raise AliasCorrectionError("entity_missing", f"Entity {case['entity_id']} does not exist in knowledge base {kb_id}.")
        y: Entity | None = None
        if log_action == "move_alias":
            if not target_entity_id:
                raise AliasCorrectionError("target_required", "A move needs the target entity (--to).")
            if target_entity_id == x.id:
                raise AliasCorrectionError("target_is_holder", "The target entity must not be the entity that has the alias.")
            y = dbm.get_entity(conn, target_entity_id, kb_id=kb_id)
            if y is None:
                raise AliasCorrectionError("target_missing", f"Entity {target_entity_id} does not exist in knowledge base {kb_id}.")
            if norm in store.excluded_norms(conn, kb_id, y.id):
                raise AliasCorrectionError("target_excludes_alias", f"The alias is excluded for entity {y.id}. Roll back that exclusion first.")

        lookup = _DbLookup(conn, kb_id)
        before_suspects: dict[str, Suspect | None] = {x.id: _alias_suspect(x, norm, lookup)}
        before: dict[str, Any] = {"aliases": {x.id: list(x.aliases)}, "names": {x.id: x.name}, "sources": {x.id: list(x.sources)}}
        if y is not None:
            before_suspects[y.id] = _alias_suspect(y, norm, lookup)
            before["aliases"][y.id] = list(y.aliases)
            before["names"][y.id] = y.name
            before["sources"][y.id] = list(y.sources)
        changed: list[Entity] = []
        removed: list[str] = []
        added: dict[str, str] = {}
        exclusion = False

        if log_action in ("remove_alias", "move_alias"):
            removed = [a for a in x.aliases if normalize_name(a) == norm]
            if not removed:
                raise AliasCorrectionError("alias_absent", f"Entity {x.id} does not have the alias {case['alias']!r} now.")
            x.aliases = [a for a in x.aliases if normalize_name(a) != norm]
            changed.append(x)
            exclusion = True
            if y is not None and norm != y.norm_name and all(normalize_name(a) != norm for a in y.aliases):
                y.aliases.append(case["alias"])
                added[y.id] = case["alias"]
                changed.append(y)
        elif log_action == "exclude_alias":
            if any(normalize_name(a) == norm for a in x.aliases):
                raise AliasCorrectionError("alias_present", f"Entity {x.id} has the alias {case['alias']!r}. Use the action remove.")
            exclusion = True
        else:  # admit_alias
            if norm in store.excluded_norms(conn, kb_id, x.id):
                raise AliasCorrectionError("alias_excluded", f"The alias is excluded for entity {x.id}. Roll back that exclusion first.")
            if any(normalize_name(a) == norm for a in x.aliases):
                raise AliasCorrectionError("alias_present", f"Entity {x.id} has the alias {case['alias']!r} now.")
            x.aliases.append(case["alias"])
            added[x.id] = case["alias"]
            changed.append(x)
        if exclusion and store.get_exclusion(conn, kb_id=kb_id, entity_id=x.id, norm_alias=norm) is not None:
            raise AliasCorrectionError("already_excluded", f"The alias is already excluded for entity {x.id}.")

        after: dict[str, Any] = {"aliases": {e.id: list(e.aliases) for e in changed}, "removed": removed, "added": added, "exclusion": exclusion}
        target = y.id if y is not None else (target_entity_id if action == "move" else None)
        now = time.time()
        action_id = store.insert_action(conn, case_id=case["id"], kb_id=kb_id, action=log_action, entity_id=x.id, target_entity_id=target, alias=case["alias"], before=before, after=after, actor=actor, now=now)
        if exclusion:
            store.add_exclusion(conn, kb_id=kb_id, entity_id=x.id, norm_alias=norm, alias=case["alias"], action_id=action_id, now=now)
        for ent in changed:
            dbm.upsert_entity(conn, ent, kb_id=kb_id, commit=False)
        store.set_case_status(conn, case["id"], "applied", now=now)
        if account_id is not None:
            store.set_verdict(conn, case_id=case["id"], account_id=account_id, verdict="apply", action=log_action, target_entity_id=target, now=now)
        action_row = store.get_action(conn, action_id)
        assert action_row is not None
        problems = _verify(conn, case, action_row, before_suspects)
        if problems:
            # The net change is none: the embeddings are not written.
            _rollback_in_transaction(conn, action_row, by="verify", case_status="verify_failed", restore_exact=True)
    if problems:
        return ActionResult(action_id, case["id"], log_action, "verify_failed", None, problems)
    synced = _sync_embeddings(conn, kb_id, changed, vstore, provider)
    return ActionResult(action_id, case["id"], log_action, "applied", synced)


def reject_case(conn: sqlite3.Connection, case_id: int, *, account_id: int, note: str | None = None) -> None:
    """Close an open case as ``rejected`` and record the verdict ``reject`` of the account. One transaction; commit."""
    with _write_transaction(conn):
        case = store.get_case(conn, case_id)
        if case is None:
            raise AliasCorrectionError("case_not_found", f"Case {case_id} does not exist.")
        if not store.is_open_status(case["status"]):
            raise AliasCorrectionError("case_closed", f"Case {case_id} has the status {case['status']!r}. Only an open case can be rejected.")
        store.set_case_status(conn, case_id, "rejected")
        store.set_verdict(conn, case_id=case_id, account_id=account_id, verdict="reject", note=note)


def _given_by_a_source(conn: sqlite3.Connection, kb_id: int, ent: Entity, norm: str, sources: Iterable[str] | None = None) -> bool | None:
    """Provenance of the alias (Section 9.2): True when one of ``sources`` (default: each source of the entity) gave it, False when each of these sources is known and none gave it (or there is no source), None when a source is not known and none gave it."""
    prov = Provenance(conn, kb_id)
    unknown = False
    for source in ent.sources if sources is None else sources:
        given = prov.given(source)
        if given is None:
            unknown = True
            continue
        found = given.get(ent.id)
        if found is None:
            # The document is a source of the entity, but its resolution log does not name the entity (for example an agent client named the entity by its ID): what it gave is not known.
            unknown = True
            continue
        if any(normalize_name(a) == norm for a in found[1]):
            return True
    return None if unknown else False


def _rollback_in_transaction(conn: sqlite3.Connection, action: dict[str, Any], *, by: str, case_status: str, restore_exact: bool) -> tuple[RollbackResult, list[Entity]]:
    """The body of a rollback, in the open write transaction of the caller. Return the result (without ``embedding_synced``) and the changed entities. No commit."""
    action_id = int(action["id"])
    kb_id = int(action["kb_id"])
    norm = normalize_name(action["alias"])
    before = action["before"] if isinstance(action["before"], dict) else {}
    after = action["after"] if isinstance(action["after"], dict) else {}
    added = {str(k): v for k, v in (after.get("added") or {}).items() if isinstance(v, str)}
    removed = [a for a in after.get("removed") or [] if isinstance(a, str)]
    changed: dict[str, Entity] = {}
    kept_added: list[str] = []
    # ``restored`` tells whether the state of the alias before the action came back. ``reason``: ``restored``, ``exclusion_removed`` (an exclusion only), ``alias_removed`` (an admission), ``alias_given_later`` (an admission whose alias a later source gave), ``alias_present`` (X has the alias again from a later source), ``no_source``, or ``entity_missing``.
    restored = True
    reason = {"exclude_alias": "exclusion_removed", "admit_alias": "alias_removed"}.get(action["action"], "restored")

    def _entity(eid: str) -> Entity | None:
        return changed.get(eid) or dbm.get_entity(conn, eid, kb_id=kb_id)

    if restore_exact:
        # Verify: the aliases come back as they were before the action. An entity whose aliases changed after the action gets only the alias of the action back.
        before_aliases = before.get("aliases") or {}
        for eid, after_list in (after.get("aliases") or {}).items():
            ent = _entity(eid)
            if ent is None:
                restored, reason = False, "entity_missing"
                continue
            if ent.aliases == after_list and isinstance(before_aliases.get(eid), list):
                ent.aliases = list(before_aliases[eid])
            else:
                if eid in added:
                    ent.aliases = [a for a in ent.aliases if a != added[eid]]
                if eid == action["entity_id"] and removed and all(normalize_name(a) != norm for a in ent.aliases):
                    ent.aliases.extend(removed)
            changed[ent.id] = ent
    else:
        # A rollback by a person (Section 9.2): the provenance decides on both sides.
        prior_sources = before.get("sources") or {}
        for eid, alias in added.items():
            ent = _entity(eid)
            if ent is None or alias not in ent.aliases:
                continue
            # A source that the entity got after the action can have given the alias; when not known, the alias stays (keep material).
            later = [src for src in ent.sources if src not in set(prior_sources.get(eid) or [])]
            if later and _given_by_a_source(conn, kb_id, ent, norm, later) is not False:
                kept_added.append(ent.id)
                if action["action"] == "admit_alias":
                    restored, reason = False, "alias_given_later"
                continue
            ent.aliases = [a for a in ent.aliases if a != alias]
            changed[ent.id] = ent
        if removed:
            x = _entity(action["entity_id"])
            if x is None:
                restored, reason = False, "entity_missing"
            elif any(normalize_name(a) == norm for a in x.aliases):
                reason = "alias_present"
            elif _given_by_a_source(conn, kb_id, x, norm) is False:
                restored, reason = False, "no_source"
            else:
                x.aliases.extend(removed)
                changed[x.id] = x
    now = time.time()
    if after.get("exclusion"):
        store.remove_exclusion(conn, kb_id=kb_id, entity_id=action["entity_id"], norm_alias=norm, action_id=action_id)
    for ent in changed.values():
        dbm.upsert_entity(conn, ent, kb_id=kb_id, commit=False)
    store.mark_action_rolled_back(conn, action_id, by=by, now=now)
    store.set_case_status(conn, int(action["case_id"]), case_status, now=now)
    return RollbackResult(action_id, restored, reason, None, kept_added), list(changed.values())


def rollback_action(
    conn: sqlite3.Connection,
    action_id: int,
    *,
    by: str,
    vstore: Any = None,
    provider: Any = None,
    case_status: str = "rolled_back",
    restore_exact: bool = False,
) -> RollbackResult:
    """Roll back one action alone (Section 9.2). Only the alias of the action changes; other later changes stay. The exclusion of the action goes.

    Without ``restore_exact`` (a rollback by a person): a removed alias comes back to X only when a remaining source of X gave it (``Provenance``) or the source is not known; else ``restored`` is False with the reason ``no_source``. An added alias stays on its entity when a source that the entity got after the action gave it, or that source is not known (``kept_added``).
    With ``restore_exact`` (the verify step): the state before the action comes back without the provenance rule.
    ``by``: ``account:<id>``, ``engine:auto``, or ``verify``. ``case_status``: ``rolled_back`` or ``verify_failed``. One transaction that starts before the reads; commit. The connection must have no open transaction.
    """
    if case_status not in ("rolled_back", "verify_failed"):
        raise ValueError(f"unknown rollback case status: {case_status!r}")
    with _write_transaction(conn):
        action = store.get_action(conn, action_id)
        if action is None:
            raise AliasCorrectionError("action_not_found", f"Action {action_id} does not exist.")
        if action["rolled_back_at"] is not None:
            raise AliasCorrectionError("already_rolled_back", f"Action {action_id} is already rolled back.")
        result, changed = _rollback_in_transaction(conn, action, by=by, case_status=case_status, restore_exact=restore_exact)
    result.embedding_synced = _sync_embeddings(conn, int(action["kb_id"]), changed, vstore, provider)
    return result


def confirm_action(conn: sqlite3.Connection, action_id: int, *, account_id: int, note: str | None = None) -> None:
    """Record the verdict ``confirm`` of the account on the case of an action (a correct label of an automatic correction, Section 10.3). The account must not be the actor of the action. One transaction; commit."""
    with _write_transaction(conn):
        action = store.get_action(conn, action_id)
        if action is None:
            raise AliasCorrectionError("action_not_found", f"Action {action_id} does not exist.")
        if action["rolled_back_at"] is not None:
            raise AliasCorrectionError("already_rolled_back", f"Action {action_id} is rolled back. A rolled back action cannot be confirmed.")
        if action["actor"] == f"account:{int(account_id)}":
            raise AliasCorrectionError("own_action", f"Action {action_id} is the action of this account. Only another account can confirm it.")
        store.set_verdict(conn, case_id=int(action["case_id"]), account_id=account_id, verdict="confirm", action=action["action"], target_entity_id=action["target_entity_id"], note=note)
