"""Read model of the graph maintenance and the alias correction for the HTTP routes (ALIAS_CORRECTION_DESIGN.md Sections 11 and 12.2).

- ``content_kbs`` and ``other_personal_kb_ids``: the access matrix of Section 11.1. The server administrator sees the content of each shared knowledge base and of the personal knowledge bases of the own account; the personal knowledge bases of other accounts give counts only.
- ``case_view``: one case for the case view of Section 11.4 (the alias, X and each Y, the evidence, the answers, the proposal, the actions, the verdicts). No account ID of another person goes out.
- ``kb_counts``: the counts of one row of the card "개요" (Section 11.2).

The functions only read. The actions are in ``claire.extract.alias_correction``.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from typing import Any

from ..core import ids
from ..extract import alias_correction_engine as engine
from ..extract import alias_correction_sweep as acs
from ..store import alias_correction as store
from ..store import db as dbm
from ..store.knowledge_base import kb_label

# The keys of ``heal_graph`` that count broken references; ``fts_reindexed`` is the search index, not a broken reference.
BROKEN_REFERENCE_KEYS = ("dangling_relations_removed", "stale_entity_sources_cleaned", "stale_relation_sources_cleaned", "ghost_entities_pruned", "orphan_embeddings_removed")
AUTO_WINDOW_SECONDS = 7 * 24 * 3600
OBSERVATIONS_IN_VIEW = 3
OBSERVATION_CHARS = 280
SETTING_NAMES = tuple(k.removeprefix(store.SETTINGS_PREFIX) for k in store.SETTING_KEYS)


@dataclass(frozen=True, slots=True)
class KbRow:
    """One knowledge base for the graph maintenance. ``path``: the path prefix of its namespaced routes (``/kb/{n}/`` or ``/@{username}/``)."""

    id: int
    number: str
    label: str
    is_personal: bool
    account_id: int | None
    state: str
    path: str

    def to_dict(self) -> dict[str, Any]:
        return {"kb": self.number, "label": self.label, "kind": "personal" if self.is_personal else "shared", "state": self.state, "path": self.path}


def _kb_rows(conn: sqlite3.Connection) -> list[KbRow]:
    from ..store.kb_collab import kind_violation_reason

    rows = conn.execute(
        "SELECT k.id, k.number, k.label, k.is_personal, k.is_public, k.knowledge_type, k.account_id, coalesce(k.state, 'active') AS state, a.username "
        "FROM knowledge_bases k LEFT JOIN accounts a ON a.id = k.account_id ORDER BY k.seq, k.id"
    ).fetchall()
    out: list[KbRow] = []
    for r in rows:
        # A row without a number, or a row that is not one of the two kinds (no route serves it, ``KnowledgeBaseManager``), is not in the graph maintenance.
        if r["number"] is None or kind_violation_reason(r["is_personal"], r["account_id"], r["is_public"], r["knowledge_type"]):
            continue
        number = ids.format_public_id(int(r["number"]))
        personal = bool(r["is_personal"])
        path = (f"/@{r['username']}/" if r["username"] else "/") if personal else f"/kb/{number}/"
        out.append(KbRow(int(r["id"]), number, kb_label(str(r["label"] or ""), is_personal=personal), personal, None if r["account_id"] is None else int(r["account_id"]), str(r["state"]), path))
    return out


def content_kbs(conn: sqlite3.Connection, admin_account_id: int) -> list[KbRow]:
    """The knowledge bases where the server administrator has the capability ``maintain``: each shared knowledge base and the personal knowledge bases of the own account (Section 11.1)."""
    return [k for k in _kb_rows(conn) if not k.is_personal or k.account_id == int(admin_account_id)]


def other_personal_kb_ids(conn: sqlite3.Connection, admin_account_id: int) -> list[int]:
    """The personal knowledge bases of the other accounts (counts only)."""
    return [k.id for k in _kb_rows(conn) if k.is_personal and k.account_id != int(admin_account_id)]


def kb_by_number(conn: sqlite3.Connection, number_text: str) -> KbRow | None:
    text = str(number_text or "").strip()
    return next((k for k in _kb_rows(conn) if k.number == text), None)


def broken_reference_total(counts: dict[str, int]) -> int:
    return sum(int(counts.get(k, 0)) for k in BROKEN_REFERENCE_KEYS)


def _sum_counts(items: list[dict[str, int]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for item in items:
        for key, value in item.items():
            out[key] = out.get(key, 0) + int(value)
    return out


def _propositions_table_exists(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='propositions' LIMIT 1").fetchone() is not None


def kb_counts(conn: sqlite3.Connection, kb_ids: list[int], *, now: float | None = None, broken_by_kb: dict[int, dict[str, int]] | None = None) -> dict[str, Any]:
    """The counts of the card "개요" for a set of knowledge bases (one knowledge base, or the summed row of the other accounts): entities, relations, broken references (``heal_graph`` with ``dry_run``), open cases by class, contradictions, and the automatic corrections of the last 7 days. ``broken_by_kb``: the result of ``db.heal_graph_dry_run_many`` for these knowledge bases, when the caller read it once for all rows."""
    ts = time.time() if now is None else float(now)
    if not kb_ids:
        return {"entities": 0, "relations": 0, "broken_references": 0, "open_cases": {c: 0 for c in store.CASE_CLASSES}, "auto_corrections_7d": 0, "contradictions": 0}
    marks = ",".join("?" for _ in kb_ids)
    entities = int(conn.execute(f"SELECT COUNT(*) FROM entities WHERE kb_id IN ({marks})", kb_ids).fetchone()[0])
    relations = int(conn.execute(f"SELECT COUNT(*) FROM relations WHERE kb_id IN ({marks})", kb_ids).fetchone()[0])
    if broken_by_kb is None:
        broken_by_kb = dbm.heal_graph_dry_run_many(conn, kb_ids)
    broken = _sum_counts([broken_by_kb[k] for k in kb_ids])
    autos = int(conn.execute(
        f"SELECT COUNT(*) FROM alias_correction_actions WHERE kb_id IN ({marks}) AND actor=? AND applied_at>=?",
        (*kb_ids, acs.AUTO_ACTOR, ts - AUTO_WINDOW_SECONDS),
    ).fetchone()[0])
    contradictions = 0
    if _propositions_table_exists(conn):
        contradictions = int(conn.execute(
            f"SELECT COUNT(DISTINCT contradiction_group_id) FROM propositions WHERE kb_id IN ({marks}) AND superseded_at IS NULL AND contradiction_group_id IS NOT NULL",
            kb_ids,
        ).fetchone()[0])
    return {
        "entities": entities,
        "relations": relations,
        "broken_references": broken_reference_total(broken),
        "open_cases": store.class_counts(conn, kb_ids=kb_ids, open_only=True),
        "auto_corrections_7d": autos,
        "contradictions": contradictions,
    }


def kb_contradictions(conn: sqlite3.Connection, kbs: list[KbRow], *, limit: int = 50) -> list[dict[str, Any]]:
    """Active contradiction groups across accessible knowledge bases (never private personal KBs of other accounts)."""
    if not kbs or not _propositions_table_exists(conn):
        return []
    out: list[dict[str, Any]] = []
    for kb in kbs:
        props = dbm.list_kb_propositions(conn, kb.id, only_contradictions=True)
        if not props:
            continue
        ent_names = {str(r["id"]): str(r["name"]) for r in conn.execute("SELECT id, name FROM entities WHERE kb_id = ?", (kb.id,)).fetchall()}
        by_group: dict[str, list[dict[str, Any]]] = {}
        for p in props:
            cg_id = p.get("contradiction_group_id")
            if not cg_id:
                continue
            by_group.setdefault(str(cg_id), []).append(p)
        for cg_id, group_props in sorted(by_group.items()):
            out.append({
                "kb": kb.number,
                "kb_label": kb.label,
                "group_id": cg_id,
                "propositions": [
                    {
                        "id": str(p["id"]),
                        "subject": ent_names.get(str(p["subject_entity_id"]), str(p["subject_entity_id"])),
                        "predicate": str(p["predicate"]),
                        "object": ent_names.get(str(p["object_entity_id"]), str(p["object_entity_id"])) if p.get("object_entity_id") else None,
                        "literal_text": p.get("literal_text"),
                        "origin": str(p["origin"]),
                        "valid_from": p.get("valid_from"),
                        "valid_to": p.get("valid_to"),
                    }
                    for p in group_props
                ],
            })
            if len(out) >= limit:
                return out
    return out


# --- settings ----------------------------------------------------------------


def settings_view(conn: sqlite3.Connection) -> dict[str, Any]:
    """The settings of the card "별칭 교정" by short name (without the prefix ``alias_correction.``), and their ranges."""
    values = store.read_settings(conn)
    return {
        "settings": {k.removeprefix(store.SETTINGS_PREFIX): v for k, v in values.items()},
        "ranges": {
            "sweep_interval_hours": list(store.SWEEP_INTERVAL_RANGE),
            "required_streak": list(store.STREAK_RANGE),
            "run_cap": list(store.RUN_CAP_RANGE),
            "threshold": [0, 1],
            "roles": list(store.ROLES),
        },
    }


# --- case view ---------------------------------------------------------------


def _entity_brief(conn: sqlite3.Connection, kb_id: int, entity_id: str) -> dict[str, Any]:
    ent = dbm.get_entity(conn, entity_id, kb_id=kb_id)
    if ent is None:
        return {"id": entity_id, "missing": True}
    observations = [o if len(o) <= OBSERVATION_CHARS else o[: OBSERVATION_CHARS - 1] + "…" for o in ent.observations[:OBSERVATIONS_IN_VIEW]]
    return {"id": ent.id, "name": ent.name, "type": ent.type, "aliases": list(ent.aliases), "observations": observations, "missing": False}


def _actor_kind(actor: str | None) -> str:
    if not actor:
        return "none"
    if actor == acs.AUTO_ACTOR:
        return "auto"
    if actor == "verify":
        return "verify"
    return "person"


def _action_view(action: dict[str, Any], viewer: str | None) -> dict[str, Any]:
    after = action["after"] if isinstance(action["after"], dict) else {}
    return {
        "id": int(action["id"]),
        "action": action["action"],
        "target_entity_id": action["target_entity_id"],
        "alias": action["alias"],
        "actor": _actor_kind(action["actor"]),
        "mine": viewer is not None and action["actor"] == viewer,
        "applied_at": action["applied_at"],
        "rolled_back_at": action["rolled_back_at"],
        "rolled_back_by": _actor_kind(action["rolled_back_by"]) if action["rolled_back_at"] is not None else None,
        "removed": [a for a in after.get("removed") or [] if isinstance(a, str)],
        "added": {str(k): v for k, v in (after.get("added") or {}).items() if isinstance(v, str)},
        "exclusion": bool(after.get("exclusion")),
    }


def _answers_view(query: dict[str, Any] | None) -> dict[str, Any] | None:
    if query is None:
        return None
    return {"model": query["model"], "asked_at": query["asked_at"], "input_tokens": query["input_tokens"], "latency_ms": query["latency_ms"], "answers": query["answers"]}


def case_view(conn: sqlite3.Connection, case: dict[str, Any], *, kb: KbRow, viewer_account_id: int | None) -> dict[str, Any]:
    """One case for the case view (Section 11.4). ``kb``: the knowledge base of the case. The verdicts give counts and the own verdict of the viewer only."""
    kb_id = int(case["kb_id"])
    viewer = f"account:{int(viewer_account_id)}" if viewer_account_id is not None else None
    snapshot = case["snapshot"] if isinstance(case["snapshot"], dict) else {}
    raw_keys = snapshot.get("other_keys")
    other_keys: dict[str, Any] = raw_keys if isinstance(raw_keys, dict) else {}
    raw_route = snapshot.get("route")
    route: dict[str, Any] | None = raw_route if isinstance(raw_route, dict) else None
    verdicts = store.verdicts_of_case(conn, case["id"])
    counts: dict[str, int] = {}
    own: dict[str, Any] | None = None
    for v in verdicts:
        counts[v["verdict"]] = counts.get(v["verdict"], 0) + 1
        if viewer_account_id is not None and int(v["account_id"]) == int(viewer_account_id):
            own = {"verdict": v["verdict"], "action": v["action"], "target_entity_id": v["target_entity_id"], "note": v["note"]}
    exclusion = store.get_exclusion(conn, kb_id=kb_id, entity_id=case["entity_id"], norm_alias=case["norm_alias"])
    statuses = [q["status"] for q in store.queries_of_case(conn, case["id"])]
    duplicate = acs.duplicate_judgement(conn, case["id"]) if case["proposal"] == engine.PROPOSAL_DUPLICATE else None
    evidence = [
        {"document_id": e.get("document_id"), "title": e.get("title"), "windows": [w for w in e.get("windows") or [] if isinstance(w, str)]}
        for e in (case["evidence"] or []) if isinstance(e, dict)
    ]
    return {
        "id": int(case["id"]),
        "kb": kb.number,
        "kb_label": kb.label,
        "alias": case["alias"],
        "alias_present": bool(case["alias_present"]),
        "case_class": case["case_class"],
        "status": case["status"],
        "open": store.is_open_status(case["status"]),
        "proposal": case["proposal"],
        "route": route,
        "holder": _entity_brief(conn, kb_id, case["entity_id"]),
        "others": [dict(_entity_brief(conn, kb_id, eid), key=next((k for k, v in other_keys.items() if v == eid), None)) for eid in case["other_ids"]],
        "evidence": evidence,
        "answers": _answers_view(engine.latest_ok_query(conn, case["id"])),
        "queries": {"count": len(statuses), "last_status": statuses[-1] if statuses else None},
        "actions": [_action_view(a, viewer) for a in store.actions_of_case(conn, case["id"])],
        "verdicts": {"counts": counts, "own": own},
        "exclusion": None if exclusion is None else {"alias": exclusion["alias"], "created_at": exclusion["created_at"]},
        "duplicate": duplicate,
        "created_at": case["created_at"],
        "updated_at": case["updated_at"],
    }


def case_list(conn: sqlite3.Connection, kbs: list[KbRow], *, viewer_account_id: int | None, status: str | None = None, case_class: str | None = None, proposal: str | None = None, auto: bool = False, limit: int = 50) -> list[dict[str, Any]]:
    """The cases of ``kbs``, the newest first, as case views. ``status`` ``open``: each open status. ``auto``: only the cases with an automatic correction."""
    by_id = {k.id: k for k in kbs}
    cases = store.list_cases(
        conn,
        kb_ids=list(by_id),
        status=None if status in (None, "open") else status,
        case_class=case_class,
        open_only=status == "open",
        proposals=None if proposal is None else [proposal],
    )
    if auto:
        autos = store.actions_by_case(conn, actor=acs.AUTO_ACTOR)
        cases = [c for c in cases if c["id"] in autos]
    return [case_view(conn, c, kb=by_id[int(c["kb_id"])], viewer_account_id=viewer_account_id) for c in cases[: max(1, int(limit))]]
