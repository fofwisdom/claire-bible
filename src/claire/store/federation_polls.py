"""Store helpers for ActivityPub Question polls and votes in ``client.db`` (Wave 5 / FNU2d)."""

from __future__ import annotations

import json
import sqlite3
import time
import unicodedata
from typing import Any, Literal

from . import federation_client as client_store
from . import federation_notes as notes_store

__all__ = [
    "POLL_DEFAULT_EXPIRY_SECONDS",
    "POLL_MAX_EXPIRY_SECONDS",
    "POLL_MAX_OPTIONS",
    "POLL_MIN_EXPIRY_SECONDS",
    "POLL_MIN_OPTIONS",
    "POLL_OPTION_MAX_CHARS",
    "VOTE_UPDATE_COOLDOWN_SECONDS",
    "PollValidationError",
    "compute_own_poll_tally",
    "enqueue_coalesced_poll_update",
    "normalize_poll_view",
    "own_votes_map",
    "record_inbound_poll_vote",
    "validate_and_record_local_vote",
    "validate_outbound_poll",
]

POLL_MIN_OPTIONS = 2
POLL_MAX_OPTIONS = 4
POLL_OPTION_MAX_CHARS = 50
POLL_MIN_EXPIRY_SECONDS = 300
POLL_MAX_EXPIRY_SECONDS = 2_592_000
POLL_DEFAULT_EXPIRY_SECONDS = 86_400
VOTE_UPDATE_COOLDOWN_SECONDS = 10.0


class PollValidationError(ValueError):
    """Raised when poll creation or vote payload violates contract bounds."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _clean_option(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    title = " ".join(raw.split())
    if not title or len(title) > POLL_OPTION_MAX_CHARS:
        return None
    if any(unicodedata.category(ch) in {"Cc", "Cf", "Zl", "Zp"} for ch in title):
        return None
    return title


def validate_outbound_poll(raw: Any, *, now: float) -> dict[str, Any]:
    """Validate POST /api/federation/notes poll object and return stored PollData."""
    if not isinstance(raw, dict) or not set(raw) <= {"options", "expires_in", "multiple"}:
        raise PollValidationError("invalid_poll", "Invalid poll object")
    raw_options = raw.get("options")
    if not isinstance(raw_options, list) or not (POLL_MIN_OPTIONS <= len(raw_options) <= POLL_MAX_OPTIONS):
        raise PollValidationError("invalid_poll_options", "Poll must contain between 2 and 4 options")
    options: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in raw_options:
        cleaned = _clean_option(entry)
        if cleaned is None or cleaned in seen:
            raise PollValidationError("invalid_poll_options", "Poll options must be distinct 1-50 char strings")
        seen.add(cleaned)
        options.append({"title": cleaned, "votes_count": 0})
    raw_expiry = raw.get("expires_in", POLL_DEFAULT_EXPIRY_SECONDS)
    if isinstance(raw_expiry, bool) or not isinstance(raw_expiry, int) or not (POLL_MIN_EXPIRY_SECONDS <= raw_expiry <= POLL_MAX_EXPIRY_SECONDS):
        raise PollValidationError("invalid_poll_expiry", "Poll expiry must be between 300 and 2592000 seconds")
    raw_multiple = raw.get("multiple", False)
    if not isinstance(raw_multiple, bool):
        raise PollValidationError("invalid_poll", "Poll multiple flag must be a boolean")
    return {
        "multiple": raw_multiple,
        "options": options,
        "voters_count": 0,
        "closed_at": float(now + raw_expiry),
        "closed": False,
    }


def _is_poll_closed(poll: dict[str, Any], *, now: float) -> bool:
    if bool(poll.get("closed")):
        return True
    closed_at = poll.get("closed_at")
    return closed_at is not None and now >= float(closed_at)


def normalize_poll_view(poll: dict[str, Any] | None, *, own_votes: list[int] | None = None, now: float | None = None) -> dict[str, Any] | None:
    """Return UI/API-normalized PollData dict including closed status and caller own_votes."""
    if not isinstance(poll, dict):
        return None
    when = time.time() if now is None else now
    options = [
        {"title": str(opt.get("title") or ""), "votes_count": max(0, int(opt.get("votes_count") or 0))}
        for opt in (poll.get("options") or [])
        if isinstance(opt, dict)
    ]
    raw_voters = poll.get("voters_count")
    closed_at = None if poll.get("closed_at") is None else float(poll["closed_at"])
    return {
        "multiple": bool(poll.get("multiple")),
        "options": options,
        "voters_count": None if raw_voters is None else max(0, int(raw_voters)),
        "closed_at": closed_at,
        "closed": _is_poll_closed(poll, now=when),
        "own_votes": sorted(set(own_votes or [])),
    }


def own_votes_map(conn: sqlite3.Connection, account_id: int, object_iris: list[str], voter_iri: str) -> dict[str, list[int]]:
    """Fetch caller option indices grouped by object_iri."""
    unique = sorted({iri for iri in object_iris if iri})
    if not unique or not voter_iri:
        return {}
    marks = ",".join("?" for _ in unique)
    rows = conn.execute(
        f"SELECT object_iri, option_index FROM federation_poll_votes WHERE account_id=? AND voter_iri=? AND object_iri IN ({marks}) ORDER BY option_index",
        (account_id, voter_iri, *unique),
    ).fetchall()
    out: dict[str, list[int]] = {}
    for object_iri, option_idx in rows:
        out.setdefault(str(object_iri), []).append(int(option_idx))
    return out


def compute_own_poll_tally(conn: sqlite3.Connection, note: notes_store.Note, *, now: float | None = None) -> dict[str, Any] | None:
    """Compute up-to-date counts and closed flag for an own Question note."""
    if not isinstance(note.poll, dict):
        return None
    when = time.time() if now is None else now
    raw_options = note.poll.get("options") or []
    counts = {idx: 0 for idx in range(len(raw_options))}
    for option_idx, cnt in conn.execute("SELECT option_index, COUNT(*) FROM federation_poll_votes WHERE note_public_id=? GROUP BY option_index", (note.public_id,)).fetchall():
        idx = int(option_idx)
        if idx in counts:
            counts[idx] = int(cnt)
    voters_row = conn.execute("SELECT COUNT(DISTINCT voter_iri) FROM federation_poll_votes WHERE note_public_id=?", (note.public_id,)).fetchone()
    voters_count = int(voters_row[0]) if voters_row is not None else 0
    closed_at = None if note.poll.get("closed_at") is None else float(note.poll["closed_at"])
    return {
        "multiple": bool(note.poll.get("multiple")),
        "options": [{"title": str(opt.get("title") or ""), "votes_count": counts[idx]} for idx, opt in enumerate(raw_options)],
        "voters_count": voters_count,
        "closed_at": closed_at,
        "closed": _is_poll_closed(note.poll, now=when),
    }


def enqueue_coalesced_poll_update(conn: sqlite3.Connection, *, account_id: int, note_public_id: int, now: float) -> int | None:
    """Enqueue an update_note broadcast for an own poll unless a pending update already exists; delay inside cooldown."""
    pending = conn.execute("SELECT id FROM federation_client_outbox WHERE account_id=? AND kind='update_note' AND ref_id=? AND status='pending' LIMIT 1", (account_id, note_public_id)).fetchone()
    if pending is not None:
        return None
    latest = conn.execute("SELECT handed_off_at FROM federation_client_outbox WHERE account_id=? AND kind='update_note' AND ref_id=? AND status='handed_off' ORDER BY id DESC LIMIT 1", (account_id, note_public_id)).fetchone()
    lease_until: float | None = None
    if latest is not None and latest[0] is not None:
        elapsed = now - float(latest[0])
        if elapsed < VOTE_UPDATE_COOLDOWN_SECONDS:
            lease_until = float(latest[0]) + VOTE_UPDATE_COOLDOWN_SECONDS
    return client_store.add_client_task(conn, account_id=account_id, kind="update_note", target_iri=None, ref_id=note_public_id, now=now, lease_until=lease_until)


def record_inbound_poll_vote(
    conn: sqlite3.Connection,
    *,
    note: notes_store.Note,
    object_iri: str,
    voter_iri: str,
    option_title: str,
    activity_iri: str | None,
    now: float,
    enqueue_update: bool = True,
) -> Literal["recorded", "duplicate", "closed", "invalid_option"]:
    """Record a verified vote on an own Question poll, refresh tallies, and enqueue a coalesced update_note."""
    if not isinstance(note.poll, dict):
        return "invalid_option"
    if _is_poll_closed(note.poll, now=now):
        return "closed"
    raw_options = note.poll.get("options") or []
    wanted = option_title.strip()
    option_idx = next((idx for idx, opt in enumerate(raw_options) if isinstance(opt, dict) and str(opt.get("title") or "") == wanted), None)
    if option_idx is None:
        return "invalid_option"
    if not bool(note.poll.get("multiple")):
        existing_any = conn.execute("SELECT 1 FROM federation_poll_votes WHERE note_public_id=? AND voter_iri=? LIMIT 1", (note.public_id, voter_iri)).fetchone()
        if existing_any is not None:
            return "duplicate"
    cur = conn.execute(
        "INSERT OR IGNORE INTO federation_poll_votes (account_id, note_public_id, object_iri, voter_iri, option_index, activity_iri, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (note.account_id, note.public_id, object_iri, voter_iri, option_idx, activity_iri, now),
    )
    if cur.rowcount == 0:
        return "duplicate"
    tally = compute_own_poll_tally(conn, note, now=now)
    assert tally is not None
    encoded = json.dumps(tally, ensure_ascii=False, sort_keys=True)
    conn.execute("UPDATE federation_notes SET poll_json=?, updated_at=? WHERE public_id=?", (encoded, now, note.public_id))
    conn.execute("UPDATE federation_timeline_items SET poll_json=?, updated_at=? WHERE object_iri=?", (encoded, now, object_iri))
    if enqueue_update:
        enqueue_coalesced_poll_update(conn, account_id=note.account_id, note_public_id=note.public_id, now=now)
    return "recorded"


def validate_and_record_local_vote(
    conn: sqlite3.Connection,
    *,
    account_id: int,
    own_actor_iri: str,
    item_id: int,
    choices: Any,
    same_server_note: notes_store.Note | None,
    now: float,
) -> tuple[dict[str, Any], list[str]]:
    """Validate a signed-in user poll vote, persist own_votes (plus local tally if same-server), and return (poll_view, chosen_titles)."""
    row = conn.execute("SELECT object_iri, poll_json FROM federation_timeline_items WHERE id=? AND account_id=?", (item_id, account_id)).fetchone()
    if row is None:
        raise LookupError("item_not_found")
    object_iri = str(row[0])
    if row[1] is None:
        raise PollValidationError("not_a_poll", "Item is not a poll")
    poll = json.loads(row[1])
    if _is_poll_closed(poll, now=now):
        raise PollValidationError("poll_closed", "Poll is closed")
    existing = conn.execute("SELECT 1 FROM federation_poll_votes WHERE account_id=? AND object_iri=? AND voter_iri=? LIMIT 1", (account_id, object_iri, own_actor_iri)).fetchone()
    if existing is not None:
        raise PollValidationError("already_voted", "Account has already voted on this poll")

    options = poll.get("options") or []
    if not isinstance(choices, list) or not choices:
        raise PollValidationError("invalid_choices", "Choices must be a non-empty list of indices")
    parsed_choices: list[int] = []
    seen_choices: set[int] = set()
    for ch in choices:
        if isinstance(ch, bool) or not isinstance(ch, int) or not (0 <= ch < len(options)) or ch in seen_choices:
            raise PollValidationError("invalid_choices", "Poll choice index is invalid or duplicated")
        seen_choices.add(ch)
        parsed_choices.append(ch)
    if not bool(poll.get("multiple")) and len(parsed_choices) > 1:
        raise PollValidationError("invalid_choices", "Single-choice poll allows only one option")

    chosen_titles = [str(options[idx].get("title") or "") for idx in parsed_choices]
    for idx in parsed_choices:
        conn.execute(
            "INSERT OR IGNORE INTO federation_poll_votes (account_id, note_public_id, object_iri, voter_iri, option_index, activity_iri, created_at) VALUES (?, NULL, ?, ?, ?, NULL, ?)",
            (account_id, object_iri, own_actor_iri, idx, now),
        )

    if same_server_note is not None and isinstance(same_server_note.poll, dict):
        for title in chosen_titles:
            record_inbound_poll_vote(conn, note=same_server_note, object_iri=object_iri, voter_iri=own_actor_iri, option_title=title, activity_iri=None, now=now, enqueue_update=True)
        refreshed = notes_store.get_note(conn, same_server_note.public_id)
        updated_poll = refreshed.poll if refreshed is not None and refreshed.poll is not None else poll
    else:
        for idx in parsed_choices:
            options[idx]["votes_count"] = max(0, int(options[idx].get("votes_count") or 0)) + 1
        if poll.get("voters_count") is not None:
            poll["voters_count"] = max(0, int(poll["voters_count"])) + 1
        conn.execute("UPDATE federation_timeline_items SET poll_json=? WHERE id=? AND account_id=?", (json.dumps(poll, ensure_ascii=False, sort_keys=True), item_id, account_id))
        updated_poll = poll

    view = normalize_poll_view(updated_poll, own_votes=parsed_choices, now=now)
    assert view is not None
    return view, chosen_titles
