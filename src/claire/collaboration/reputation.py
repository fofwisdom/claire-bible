"""Reputation of an account (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 8.6, CT18; unit CT-11).

The reputation controls how far the personal knowledge base and the contributions of an account go in the exchange. It never controls reading, ingest into the personal knowledge base, publication, or membership. The content of the personal knowledge base (real or fictional knowledge) has no effect on it (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 11).

One signal:
- Approval rate: in the window, the approved contributions divided by the decided contributions of the account. Only the contributions that the account made itself count (origins ``direct``, ``bulk``, ``auto``), and only the decisions of another account. A rejection or a removal counts only with a reason code of ``COUNTED_REASONS``. The decisions of one shared knowledge base count for at most one third of the decisions. There is no value with fewer decisions than the minimum.

The level is computed from the data at each use, so a decision takes effect at once. ``refresh`` also stores it in ``account_reputation`` for the lists.
"""

from __future__ import annotations

import math
import sqlite3
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from ..store import kb_collab

LEVELS = ("good", "limited", "low")
COUNTED_REASONS = ("off_subject", "wrong_knowledge_type", "low_quality", "spam")
OWN_ORIGINS = ("direct", "bulk", "auto")

# Admin settings in ``server_settings``. The first values are the ones of the design; they are not calibrated (the development data has no decisions).
SHARE_SETTINGS = {"reputation_approval_rate_limited": 0.5, "reputation_approval_rate_low": 0.2}
WEIGHT_SETTINGS = {"reputation_worldview_penalty_weight": 2.0}
COUNT_SETTINGS = {
    "reputation_window_days": 180,
    "reputation_min_decisions": 10,
    "reputation_worldview_strikes_limited": 2,
    "reputation_worldview_strikes_low": 4,
    "pending_limit_good": 100,
    "pending_limit_limited": 20,
    "pending_limit_low": 5,
    "auto_contribution_limited_documents": 10,
}
SETTINGS: dict[str, float] = {**SHARE_SETTINGS, **WEIGHT_SETTINGS, **COUNT_SETTINGS}


def _checked(key: str, value: Any) -> float:
    """The value of one setting as a number, or ``ValueError``. A share is in [0, 1]; a weight is in [1, 10]; a count is an integer of 1 or more."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{key} must be a number")
    numeric = float(value)
    if not math.isfinite(numeric):
        raise ValueError(f"{key} must be a finite number")
    if key in SHARE_SETTINGS:
        if not 0.0 <= numeric <= 1.0:
            raise ValueError(f"{key} must be a number from 0 to 1")
        return numeric
    if key in WEIGHT_SETTINGS:
        if not 1.0 <= numeric <= 10.0:
            raise ValueError(f"{key} must be a number from 1 to 10")
        return numeric
    if numeric != int(numeric) or int(numeric) < 1:
        raise ValueError(f"{key} must be an integer of 1 or more")
    return int(numeric)


def read_settings(conn: sqlite3.Connection) -> dict[str, float]:
    """The settings of the reputation. A stored value that is not valid is a defect of the data: ``RuntimeError``."""
    values = dict(SETTINGS)
    for key in SETTINGS:
        row = conn.execute("SELECT value FROM server_settings WHERE key=?", (key,)).fetchone()
        if row is None:
            continue
        try:
            values[key] = _checked(key, float(row[0]))
        except (TypeError, ValueError):
            raise RuntimeError(f"server_settings.{key} is not valid: {row[0]!r}") from None
    return values


def write_setting(conn: sqlite3.Connection, key: str, value: Any, *, updated_by: int | None) -> None:
    """Set one setting. ``ValueError`` for an unknown key or a value that is not valid. No commit."""
    if key not in SETTINGS:
        raise ValueError(f"unknown reputation setting: {key!r}")
    number = _checked(key, value)
    conn.execute(
        "INSERT INTO server_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
        (key, repr(number), time.time(), updated_by),
    )


@dataclass(frozen=True, slots=True)
class Reputation:
    account_id: int
    level: str
    approval_rate: float | None
    decisions: int
    worldview_rejections: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "level": self.level,
            "approval_rate": self.approval_rate,
            "decisions": self.decisions,
            "worldview_rejections": self.worldview_rejections,
        }


def approval_rate(
    decisions: Sequence[tuple[int, bool] | tuple[int, bool, float | str | None]],
    *,
    min_decisions: int,
    worldview_penalty_weight: float = 2.0,
) -> tuple[float | None, int]:
    """The approval rate from ``(knowledge base, approved)`` or ``(knowledge base, approved, weight_or_reason)`` decisions, and the count of decisions.

    The decisions of one knowledge base count for at most one third of all weighted decisions: a knowledge base with more weighted decisions keeps its own rate and gets the weight of one third. None with fewer than ``min_decisions`` decisions.
    """
    total = len(decisions)
    if total < min_decisions or total == 0:
        return None, total
    by_kb: dict[int, list[float]] = {}
    total_weight = 0.0
    for item in decisions:
        if len(item) == 2:
            kb_id, approved = item
            item_weight = 1.0
        elif len(item) == 3:
            kb_id, approved, extra = item
            if isinstance(extra, (int, float)) and not isinstance(extra, bool):
                item_weight = float(extra)
                if not math.isfinite(item_weight) or item_weight <= 0.0:
                    raise ValueError("decision weight must be a positive finite number")
            else:
                item_weight = float(worldview_penalty_weight) if (not approved and extra == "wrong_knowledge_type") else 1.0
        else:
            raise ValueError(f"decision must have 2 or 3 elements, got {len(item)}")
        entry = by_kb.setdefault(int(kb_id), [0.0, 0.0])
        entry[0] += item_weight
        if approved:
            entry[1] += item_weight
        total_weight += item_weight
    if total_weight <= 0.0:
        return None, total
    cap = total_weight / 3.0
    weight = sum(min(kb_weight, cap) for kb_weight, _ in by_kb.values())
    approved_weight = sum(min(kb_weight, cap) * (kb_approved / kb_weight) for kb_weight, kb_approved in by_kb.values())
    return approved_weight / weight, total


def level_of(rate: float | None, settings: dict[str, float], *, worldview_rejections: int = 0) -> str:
    """The level from the approval rate and worldview rejection count. An account with no rate (fewer decisions than the minimum) is ``good`` unless worldview rejections reach a strike threshold."""
    strikes_low = int(settings.get("reputation_worldview_strikes_low", SETTINGS["reputation_worldview_strikes_low"]))
    strikes_limited = int(settings.get("reputation_worldview_strikes_limited", SETTINGS["reputation_worldview_strikes_limited"]))
    if worldview_rejections >= strikes_low or (rate is not None and rate < settings["reputation_approval_rate_low"]):
        return "low"
    if worldview_rejections >= strikes_limited or (rate is not None and rate < settings["reputation_approval_rate_limited"]):
        return "limited"
    return "good"


def _evaluate_decisions(raw_decisions: list[dict[str, Any]], *, settings: dict[str, float]) -> tuple[str, float | None, int, int]:
    """Compute ``(level, rate, count, worldview_rejections)`` from raw decision rows."""
    penalty_weight = float(settings.get("reputation_worldview_penalty_weight", SETTINGS["reputation_worldview_penalty_weight"]))
    worldview_rejections = sum(1 for row in raw_decisions if not row["approved"] and row.get("reason") == "wrong_knowledge_type")
    weighted = [
        (int(row["kb_id"]), bool(row["approved"]), penalty_weight if (not row["approved"] and row.get("reason") == "wrong_knowledge_type") else 1.0)
        for row in raw_decisions
    ]
    rate, count = approval_rate(weighted, min_decisions=int(settings["reputation_min_decisions"]), worldview_penalty_weight=penalty_weight)
    return level_of(rate, settings, worldview_rejections=worldview_rejections), rate, count, worldview_rejections


def compute(conn: sqlite3.Connection, account_id: int, *, now: float | None = None, settings: dict[str, float] | None = None) -> Reputation:
    """The reputation of an account from the data now. It writes nothing."""
    ts = time.time() if now is None else now
    settings = read_settings(conn) if settings is None else settings
    since = ts - settings["reputation_window_days"] * 24 * 60 * 60
    raw_decisions = kb_collab.decisions_of_account(conn, int(account_id), since=since, origins=OWN_ORIGINS, reasons=COUNTED_REASONS)
    computed_level, rate, count, worldview_rejections = _evaluate_decisions(raw_decisions, settings=settings)
    return Reputation(int(account_id), computed_level, rate, count, worldview_rejections=worldview_rejections)


def compute_remote(conn: sqlite3.Connection, actor_iri: str, *, now: float | None = None, settings: dict[str, float] | None = None) -> tuple[str, float | None, int]:
    """The reputation of an account of another server on this server: ``(level, approval rate, decisions)`` (federation design Sections 12.1 rule 5 and 12.2 rule 2).

    It comes only from the decisions of the reviewers of this server on the contributions that the account offered; no value of another server is read (KS4).
    """
    ts = time.time() if now is None else now
    settings = read_settings(conn) if settings is None else settings
    since = ts - settings["reputation_window_days"] * 24 * 60 * 60
    raw_decisions = kb_collab.decisions_of_remote_actor(conn, actor_iri, since=since, reasons=COUNTED_REASONS)
    computed_level, rate, count, _ = _evaluate_decisions(raw_decisions, settings=settings)
    return computed_level, rate, count


def refresh(conn: sqlite3.Connection, account_id: int, *, now: float | None = None) -> Reputation:
    """Compute the reputation and store it. No commit."""
    ts = time.time() if now is None else now
    reputation = compute(conn, account_id, now=ts)
    kb_collab.save_reputation(conn, account_id=reputation.account_id, level=reputation.level, approval_rate=reputation.approval_rate, decisions=reputation.decisions, now=ts)
    return reputation


def level(conn: sqlite3.Connection, account_id: int, *, now: float | None = None) -> str:
    return compute(conn, account_id, now=now).level


# --- effects (the table of Section 8.6) ------------------------------------------------------------------------------


def needs_approval(level_name: str) -> bool:
    """With the level ``low`` each contribution waits for approval, also the one of a member, a collaborator, or a moderator."""
    return level_name == "low"


def attaches_to_themes(level_name: str) -> bool:
    """With the level ``low`` the public personal knowledge base is not attached to a theme; thus it is no curation source."""
    return level_name != "low"


def pending_limit(settings: dict[str, float], level_name: str) -> int:
    """The pending contributions of one account in one shared knowledge base."""
    return int(settings[f"pending_limit_{level_name}"])


def queue_rank(level_name: str | None) -> int:
    """The order in the review queue: ``good`` first, ``low`` last. A contribution with no account (a deleted account) is last."""
    return LEVELS.index(level_name) if level_name in LEVELS else len(LEVELS)


def auto_contribution_limit(settings: dict[str, float], level_name: str) -> int | None:
    """The documents of one run and target of the automatic contribution (Section 9.9): None is no limit, 0 is paused."""
    if level_name == "low":
        return 0
    return int(settings["auto_contribution_limited_documents"]) if level_name == "limited" else None
