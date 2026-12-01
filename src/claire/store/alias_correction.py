"""Storage of the alias correction (docs/design/ALIAS_CORRECTION_DESIGN.md Sections 12.1, 11.3, 15).

The tables are in the schema script of ``store/db.py`` (schema v63): cases, queries, verdicts, the action log, alias exclusions, and sweeps. The settings are rows of ``server_settings`` with keys under ``alias_correction.``.
This module only reads and writes rows. Detect, the actions, and the rollback are in ``claire.extract.alias_correction``.
"""

from __future__ import annotations

import json
import math
import sqlite3
import time
from collections.abc import Iterable
from typing import Any

CASE_CLASSES = ("name_collision", "shared_alias", "version_alias")
# The statuses of an open case. ``engine_error:<type>`` is open too (the next sweep asks again).
OPEN_STATUSES = ("open", "asked", "proposed")
ENGINE_ERROR_PREFIX = "engine_error:"
CLOSED_STATUSES = ("applied", "rejected", "kept", "stale", "verify_failed", "rolled_back")
# A closed case with one of these statuses has a decision. Detect does not make a new case for the same alias, class, and others (Section 6: one case for each suspect; a changed X or Y makes the case stale).
DECIDED_STATUSES = ("applied", "rejected", "kept", "verify_failed", "rolled_back")
PROPOSALS = ("keep", "keep_ambiguous", "remove", "move", "duplicate", "unsure", "admit")
ACTIONS = ("remove_alias", "move_alias", "exclude_alias", "admit_alias")
VERDICTS = ("apply", "reject", "unsure", "confirm")
SWEEP_TRIGGERS = ("schedule", "admin", "cli")
NOTE_MAX = 500

SETTINGS_PREFIX = "alias_correction."
KEY_SWEEP_ENABLED = SETTINGS_PREFIX + "sweep_enabled"
KEY_SWEEP_INTERVAL_HOURS = SETTINGS_PREFIX + "sweep_interval_hours"
THRESHOLD_KEYS = tuple(SETTINGS_PREFIX + k for k in ("t_same", "t_keep", "t_drop", "t_c"))
ACTION_CLASSES = ("remove", "move")
ROLES = ("propose", "auto")
ROLE_KEYS = tuple(f"{SETTINGS_PREFIX}role.{c}" for c in ACTION_CLASSES)
STREAK_KEYS = tuple(f"{SETTINGS_PREFIX}required_streak.{c}" for c in ACTION_CLASSES)
RUN_CAP_KEYS = tuple(f"{SETTINGS_PREFIX}run_cap.{c}" for c in ACTION_CLASSES)
SETTING_KEYS = (KEY_SWEEP_ENABLED, KEY_SWEEP_INTERVAL_HOURS, *THRESHOLD_KEYS, *ROLE_KEYS, *STREAK_KEYS, *RUN_CAP_KEYS)

# The values that schema step v63 writes when a key is absent (Section 11.3, owner decision D4). The thresholds and the run caps have no initial value.
INITIAL_SETTINGS: dict[str, str] = {
    KEY_SWEEP_ENABLED: "0",
    KEY_SWEEP_INTERVAL_HOURS: "24",
    **{k: "propose" for k in ROLE_KEYS},
    **{k: "10" for k in STREAK_KEYS},
}

SWEEP_INTERVAL_RANGE = (1, 8760)
STREAK_RANGE = (1, 1000)
RUN_CAP_RANGE = (0, 100000)


class InvalidAliasCorrectionSetting(ValueError):
    """A value of an alias correction setting is not in its range, or the key is not known."""


def is_open_status(status: str) -> bool:
    return status in OPEN_STATUSES or status.startswith(ENGINE_ERROR_PREFIX)


_OPEN_SQL = "(status IN ('open', 'asked', 'proposed') OR substr(status, 1, 13) = 'engine_error:')"


def _loads(text: Any, empty: Any) -> Any:
    if text is None or text == "":
        return empty
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return empty


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


# --- cases -------------------------------------------------------------------


def _case_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "kb_id": int(row["kb_id"]),
        "entity_id": row["entity_id"],
        "alias": row["alias"],
        "norm_alias": row["norm_alias"],
        "alias_present": bool(row["alias_present"]),
        "case_class": row["case_class"],
        "other_ids": list(_loads(row["other_ids"], [])),
        "snapshot": _loads(row["snapshot"], None),
        "evidence": _loads(row["evidence"], None),
        "detector_version": row["detector_version"],
        "rule_version": row["rule_version"],
        "status": row["status"],
        "proposal": row["proposal"],
        "created_at": float(row["created_at"]),
        "updated_at": float(row["updated_at"]),
    }


def create_case(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    entity_id: str,
    alias: str,
    norm_alias: str,
    alias_present: bool,
    case_class: str,
    other_ids: Iterable[str],
    detector_version: str,
    now: float | None = None,
) -> int | None:
    """Insert an open case and return its ID. Return None when an open case exists for (``kb_id``, ``entity_id``, ``norm_alias``). No commit."""
    if case_class not in CASE_CLASSES:
        raise ValueError(f"unknown case class: {case_class!r}")
    ts = time.time() if now is None else float(now)
    try:
        cur = conn.execute(
            "INSERT INTO alias_correction_cases (kb_id, entity_id, alias, norm_alias, alias_present, case_class, other_ids, detector_version, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)",
            (int(kb_id), entity_id, alias, norm_alias, int(bool(alias_present)), case_class, json.dumps(sorted(set(other_ids))), detector_version, ts, ts),
        )
    except sqlite3.IntegrityError as exc:
        if "UNIQUE" in str(exc).upper():
            return None
        raise
    return int(cur.lastrowid or 0)


def get_case(conn: sqlite3.Connection, case_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM alias_correction_cases WHERE id=?", (int(case_id),)).fetchone()
    return _case_dict(row) if row is not None else None


def cases_for_alias(conn: sqlite3.Connection, *, kb_id: int, entity_id: str, norm_alias: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM alias_correction_cases WHERE kb_id=? AND entity_id=? AND norm_alias=? ORDER BY id",
        (int(kb_id), entity_id, norm_alias),
    ).fetchall()
    return [_case_dict(r) for r in rows]


def open_case_for(conn: sqlite3.Connection, *, kb_id: int, entity_id: str, norm_alias: str) -> dict[str, Any] | None:
    row = conn.execute(
        f"SELECT * FROM alias_correction_cases WHERE kb_id=? AND entity_id=? AND norm_alias=? AND {_OPEN_SQL}",
        (int(kb_id), entity_id, norm_alias),
    ).fetchone()
    return _case_dict(row) if row is not None else None


def list_cases(
    conn: sqlite3.Connection,
    *,
    kb_ids: Iterable[int] | None = None,
    status: str | None = None,
    case_class: str | None = None,
    open_only: bool = False,
    limit: int | None = None,
    proposals: Iterable[str] | None = None,
) -> list[dict[str, Any]]:
    """The cases, the newest first. ``kb_ids`` None: all knowledge bases. ``proposals``: only the cases with one of these proposals."""
    where: list[str] = []
    params: list[Any] = []
    if kb_ids is not None:
        ids = [int(k) for k in kb_ids]
        if not ids:
            return []
        where.append(f"kb_id IN ({','.join('?' for _ in ids)})")
        params.extend(ids)
    if status is not None:
        where.append("status=?")
        params.append(status)
    if case_class is not None:
        where.append("case_class=?")
        params.append(case_class)
    if open_only:
        where.append(_OPEN_SQL)
    if proposals is not None:
        names = list(proposals)
        if not names:
            return []
        where.append(f"proposal IN ({','.join('?' for _ in names)})")
        params.extend(names)
    sql = "SELECT * FROM alias_correction_cases" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY created_at DESC, id DESC"
    if limit is not None and limit > 0:
        sql += f" LIMIT {int(limit)}"
    return [_case_dict(r) for r in conn.execute(sql, params).fetchall()]


def set_case_status(conn: sqlite3.Connection, case_id: int, status: str, *, proposal: str | None = None, expect: str | None = None, now: float | None = None) -> bool:
    """Set the status (and the proposal when given). With ``expect``, a compare-and-set: the row changes only while its status is ``expect``. Return True when the row changed. No commit."""
    if not (status in OPEN_STATUSES or status in CLOSED_STATUSES or status.startswith(ENGINE_ERROR_PREFIX)):
        raise ValueError(f"unknown case status: {status!r}")
    if proposal is not None and proposal not in PROPOSALS:
        raise ValueError(f"unknown proposal: {proposal!r}")
    ts = time.time() if now is None else float(now)
    sets, params = ["status=?", "updated_at=?"], [status, ts]
    if proposal is not None:
        sets.append("proposal=?")
        params.append(proposal)
    where, params = "id=?", [*params, int(case_id)]
    if expect is not None:
        where += " AND status=?"
        params.append(expect)
    return conn.execute(f"UPDATE alias_correction_cases SET {', '.join(sets)} WHERE {where}", params).rowcount > 0


def set_case_build(conn: sqlite3.Connection, case_id: int, *, snapshot: dict[str, Any], evidence: list[dict[str, Any]] | None, rule_version: str | None, now: float | None = None) -> None:
    """Store the result of Build case (the snapshot of X and each Y, the evidence, the version of the same-entity rule). No commit."""
    ts = time.time() if now is None else float(now)
    conn.execute(
        "UPDATE alias_correction_cases SET snapshot=?, evidence=?, rule_version=?, updated_at=? WHERE id=?",
        (_dumps(snapshot), None if evidence is None else _dumps(evidence), rule_version, ts, int(case_id)),
    )


def set_case_snapshot(conn: sqlite3.Connection, case_id: int, snapshot: dict[str, Any]) -> None:
    """Replace the snapshot JSON of a case (for example to add the route). No commit."""
    conn.execute("UPDATE alias_correction_cases SET snapshot=? WHERE id=?", (_dumps(snapshot), int(case_id)))


def class_counts(conn: sqlite3.Connection, *, kb_ids: Iterable[int] | None = None, open_only: bool = True) -> dict[str, int]:
    out = {c: 0 for c in CASE_CLASSES}
    for case in list_cases(conn, kb_ids=kb_ids, open_only=open_only):
        out[case["case_class"]] += 1
    return out


# --- verdicts ----------------------------------------------------------------


def set_verdict(
    conn: sqlite3.Connection,
    *,
    case_id: int,
    account_id: int,
    verdict: str,
    action: str | None = None,
    target_entity_id: str | None = None,
    note: str | None = None,
    now: float | None = None,
) -> None:
    """Insert or replace the verdict of one account on one case. No commit."""
    if verdict not in VERDICTS:
        raise ValueError(f"unknown verdict: {verdict!r}")
    if action is not None and action not in ACTIONS:
        raise ValueError(f"unknown action: {action!r}")
    if note is not None and len(note) > NOTE_MAX:
        raise ValueError(f"note is longer than {NOTE_MAX} characters")
    ts = time.time() if now is None else float(now)
    conn.execute(
        "INSERT INTO alias_correction_verdicts (case_id, account_id, verdict, action, target_entity_id, note, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(case_id, account_id) DO UPDATE SET verdict=excluded.verdict, action=excluded.action, target_entity_id=excluded.target_entity_id, note=excluded.note, updated_at=excluded.updated_at",
        (int(case_id), int(account_id), verdict, action, target_entity_id, note, ts, ts),
    )


def verdicts_of_case(conn: sqlite3.Connection, case_id: int) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM alias_correction_verdicts WHERE case_id=? ORDER BY created_at", (int(case_id),)).fetchall()
    return [{k: r[k] for k in r.keys()} for r in rows]


def verdicts_by_case(conn: sqlite3.Connection, *, proposals: Iterable[str]) -> dict[int, list[dict[str, Any]]]:
    """The verdicts of each case with one of ``proposals`` (one query), in the order of ``verdicts_of_case``."""
    names = list(proposals)
    if not names:
        return {}
    rows = conn.execute(
        f"SELECT v.* FROM alias_correction_verdicts v JOIN alias_correction_cases c ON c.id = v.case_id WHERE c.proposal IN ({','.join('?' for _ in names)}) ORDER BY v.case_id, v.created_at",
        names,
    ).fetchall()
    out: dict[int, list[dict[str, Any]]] = {}
    for r in rows:
        out.setdefault(int(r["case_id"]), []).append({k: r[k] for k in r.keys()})
    return out


def delete_account_verdicts(conn: sqlite3.Connection, account_id: int) -> int:
    """Remove the verdicts of a removed account. No commit."""
    return conn.execute("DELETE FROM alias_correction_verdicts WHERE account_id=?", (int(account_id),)).rowcount


# --- action log --------------------------------------------------------------


def _action_dict(row: sqlite3.Row) -> dict[str, Any]:
    out = {k: row[k] for k in row.keys()}
    out["before"] = _loads(row["before"], {})
    out["after"] = _loads(row["after"], {})
    return out


def insert_action(
    conn: sqlite3.Connection,
    *,
    case_id: int,
    kb_id: int,
    action: str,
    entity_id: str,
    target_entity_id: str | None,
    alias: str,
    before: dict[str, Any],
    after: dict[str, Any],
    actor: str,
    now: float | None = None,
) -> int:
    """Insert one row of the action log and return its ID. No commit."""
    if action not in ACTIONS:
        raise ValueError(f"unknown action: {action!r}")
    ts = time.time() if now is None else float(now)
    cur = conn.execute(
        'INSERT INTO alias_correction_actions (case_id, kb_id, action, entity_id, target_entity_id, alias, "before", "after", actor, applied_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
        (int(case_id), int(kb_id), action, entity_id, target_entity_id, alias, _dumps(before), _dumps(after), actor, ts),
    )
    return int(cur.lastrowid or 0)


def get_action(conn: sqlite3.Connection, action_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM alias_correction_actions WHERE id=?", (int(action_id),)).fetchone()
    return _action_dict(row) if row is not None else None


def actions_of_case(conn: sqlite3.Connection, case_id: int) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM alias_correction_actions WHERE case_id=? ORDER BY id", (int(case_id),)).fetchall()
    return [_action_dict(r) for r in rows]


def actions_by_case(conn: sqlite3.Connection, *, actor: str) -> dict[int, list[dict[str, Any]]]:
    """The actions of ``actor`` for each case (one query), in the order of ``actions_of_case``."""
    rows = conn.execute("SELECT * FROM alias_correction_actions WHERE actor=? ORDER BY id", (actor,)).fetchall()
    out: dict[int, list[dict[str, Any]]] = {}
    for r in rows:
        out.setdefault(int(r["case_id"]), []).append(_action_dict(r))
    return out


def mark_action_rolled_back(conn: sqlite3.Connection, action_id: int, *, by: str, now: float | None = None) -> None:
    """Set ``rolled_back_at`` and ``rolled_back_by``. No commit."""
    ts = time.time() if now is None else float(now)
    conn.execute("UPDATE alias_correction_actions SET rolled_back_at=?, rolled_back_by=? WHERE id=?", (ts, by, int(action_id)))


# --- exclusions --------------------------------------------------------------


def add_exclusion(conn: sqlite3.Connection, *, kb_id: int, entity_id: str, norm_alias: str, alias: str, action_id: int | None, now: float | None = None) -> None:
    """Insert one exclusion. An exclusion for the same key must not exist (``sqlite3.IntegrityError``). No commit."""
    ts = time.time() if now is None else float(now)
    conn.execute(
        "INSERT INTO alias_exclusions (kb_id, entity_id, norm_alias, alias, action_id, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (int(kb_id), entity_id, norm_alias, alias, action_id, ts),
    )


def remove_exclusion(conn: sqlite3.Connection, *, kb_id: int, entity_id: str, norm_alias: str, action_id: int | None = None) -> int:
    """Remove one exclusion. With ``action_id``, only the exclusion that this action made. No commit."""
    sql = "DELETE FROM alias_exclusions WHERE kb_id=? AND entity_id=? AND norm_alias=?"
    params: list[Any] = [int(kb_id), entity_id, norm_alias]
    if action_id is not None:
        sql += " AND action_id=?"
        params.append(int(action_id))
    return conn.execute(sql, params).rowcount


def get_exclusion(conn: sqlite3.Connection, *, kb_id: int, entity_id: str, norm_alias: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM alias_exclusions WHERE kb_id=? AND entity_id=? AND norm_alias=?", (int(kb_id), entity_id, norm_alias)).fetchone()
    return {k: row[k] for k in row.keys()} if row is not None else None


def excluded_norms(conn: sqlite3.Connection, kb_id: int, entity_id: str) -> set[str]:
    """The normalized aliases that do not name the entity (the resolver reads them)."""
    return {str(r[0]) for r in conn.execute("SELECT norm_alias FROM alias_exclusions WHERE kb_id=? AND entity_id=?", (int(kb_id), entity_id)).fetchall()}


def list_exclusions(conn: sqlite3.Connection, *, kb_id: int) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM alias_exclusions WHERE kb_id=? ORDER BY created_at", (int(kb_id),)).fetchall()
    return [{k: r[k] for k in r.keys()} for r in rows]


# --- queries and sweeps (written by the sweep of unit AC3) -------------------


def insert_query(
    conn: sqlite3.Connection,
    *,
    case_id: int,
    engine: str,
    model: str | None,
    status: str,
    answers: Any,
    input_tokens: int | None,
    latency_ms: float | None,
    sweep_id: int | None,
    now: float | None = None,
) -> int:
    ts = time.time() if now is None else float(now)
    cur = conn.execute(
        "INSERT INTO alias_correction_queries (case_id, sweep_id, engine, model, status, answers, input_tokens, latency_ms, asked_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (int(case_id), sweep_id, engine, model, status, None if answers is None else _dumps(answers), input_tokens, latency_ms, ts),
    )
    return int(cur.lastrowid or 0)


def queries_of_case(conn: sqlite3.Connection, case_id: int) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM alias_correction_queries WHERE case_id=? ORDER BY asked_at, id", (int(case_id),)).fetchall()
    out = []
    for r in rows:
        item = {k: r[k] for k in r.keys()}
        item["answers"] = _loads(r["answers"], None)
        out.append(item)
    return out


def latest_ok_models(conn: sqlite3.Connection) -> dict[int, str | None]:
    """For each case with an ``ok`` query that has answers: the model of the latest such query (one query; the rule of ``latest_ok_query``)."""
    out: dict[int, str | None] = {}
    for r in conn.execute("SELECT case_id, model, answers FROM alias_correction_queries WHERE status='ok' ORDER BY asked_at, id").fetchall():
        if isinstance(_loads(r["answers"], None), dict):
            out[int(r["case_id"])] = r["model"]
    return out


def start_sweep(conn: sqlite3.Connection, *, trigger: str, kb_scope: str, now: float | None = None) -> int:
    if trigger not in SWEEP_TRIGGERS:
        raise ValueError(f"unknown sweep trigger: {trigger!r}")
    ts = time.time() if now is None else float(now)
    cur = conn.execute('INSERT INTO alias_correction_sweeps (started_at, "trigger", kb_scope) VALUES (?, ?, ?)', (ts, trigger, kb_scope))
    return int(cur.lastrowid or 0)


def finish_sweep(conn: sqlite3.Connection, sweep_id: int, *, cases_asked: int, requests: int, input_tokens: int, errors: int, auto_applied: int, now: float | None = None) -> None:
    ts = time.time() if now is None else float(now)
    conn.execute(
        "UPDATE alias_correction_sweeps SET finished_at=?, cases_asked=?, requests=?, input_tokens=?, errors=?, auto_applied=? WHERE id=?",
        (ts, int(cases_asked), int(requests), int(input_tokens), int(errors), int(auto_applied), int(sweep_id)),
    )


def last_sweep(conn: sqlite3.Connection, *, kb_scope: str | None = None) -> dict[str, Any] | None:
    """The latest sweep; with ``kb_scope``, the latest sweep of that scope (``all``: the sweeps of all knowledge bases)."""
    if kb_scope is None:
        row = conn.execute("SELECT * FROM alias_correction_sweeps ORDER BY started_at DESC, id DESC LIMIT 1").fetchone()
    else:
        row = conn.execute("SELECT * FROM alias_correction_sweeps WHERE kb_scope=? ORDER BY started_at DESC, id DESC LIMIT 1", (kb_scope,)).fetchone()
    return {k: row[k] for k in row.keys()} if row is not None else None


# --- settings ----------------------------------------------------------------


def _int_in(value: Any, low: int, high: int, key: str) -> int:
    if isinstance(value, bool):
        raise InvalidAliasCorrectionSetting(f"{key} must be a whole number from {low} to {high}")
    if isinstance(value, str):
        text = value.strip()
        if not text.isdecimal():
            raise InvalidAliasCorrectionSetting(f"{key} must be a whole number from {low} to {high}")
        value = int(text)
    if not isinstance(value, int) or not (low <= value <= high):
        raise InvalidAliasCorrectionSetting(f"{key} must be a whole number from {low} to {high}")
    return value


def _probability(value: Any, key: str) -> float:
    if isinstance(value, bool):
        raise InvalidAliasCorrectionSetting(f"{key} must be a number from 0 to 1")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise InvalidAliasCorrectionSetting(f"{key} must be a number from 0 to 1") from exc
    if not math.isfinite(number) or not (0.0 <= number <= 1.0):
        raise InvalidAliasCorrectionSetting(f"{key} must be a number from 0 to 1")
    return number


def parse_setting(key: str, value: Any) -> Any:
    """Check the range of one value and return it in its type. Raise ``InvalidAliasCorrectionSetting``."""
    if key == KEY_SWEEP_ENABLED:
        if isinstance(value, bool):
            return value
        if value in (0, 1, "0", "1"):
            return str(value) == "1"
        raise InvalidAliasCorrectionSetting(f"{key} must be 0 or 1")
    if key == KEY_SWEEP_INTERVAL_HOURS:
        return _int_in(value, *SWEEP_INTERVAL_RANGE, key)
    if key in THRESHOLD_KEYS:
        return _probability(value, key)
    if key in ROLE_KEYS:
        if value not in ROLES:
            raise InvalidAliasCorrectionSetting(f"{key} must be one of {', '.join(ROLES)}")
        return value
    if key in STREAK_KEYS:
        return _int_in(value, *STREAK_RANGE, key)
    if key in RUN_CAP_KEYS:
        return _int_in(value, *RUN_CAP_RANGE, key)
    raise InvalidAliasCorrectionSetting(f"unknown alias correction setting: {key}")


def _stored_text(key: str, value: Any) -> str:
    if key == KEY_SWEEP_ENABLED:
        return "1" if value else "0"
    return str(value)


def read_settings(conn: sqlite3.Connection) -> dict[str, Any]:
    """Each setting key with its value in its type. An absent key reads as None (no default). A stored value out of its range raises ``InvalidAliasCorrectionSetting``."""
    rows = {str(r[0]): r[1] for r in conn.execute("SELECT key, value FROM server_settings WHERE key LIKE ?", (SETTINGS_PREFIX + "%",)).fetchall()}
    return {key: (parse_setting(key, rows[key]) if key in rows and rows[key] is not None else None) for key in SETTING_KEYS}


def write_setting(conn: sqlite3.Connection, key: str, value: Any, *, updated_by: int | None) -> Any:
    """Check and store one setting. ``value`` None removes the row (only a threshold or a run cap has no value). Commit. Return the stored value."""
    if key not in SETTING_KEYS:
        raise InvalidAliasCorrectionSetting(f"unknown alias correction setting: {key}")
    if value is None:
        if key not in THRESHOLD_KEYS and key not in RUN_CAP_KEYS:
            raise InvalidAliasCorrectionSetting(f"{key} must have a value")
        conn.execute("DELETE FROM server_settings WHERE key=?", (key,))
        conn.commit()
        return None
    parsed = parse_setting(key, value)
    conn.execute(
        "INSERT INTO server_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
        (key, _stored_text(key, parsed), time.time(), updated_by),
    )
    conn.commit()
    return parsed
