"""Case event delivery: in-process SSE broadcaster, SSE stream generator, and agent event inbox/ack."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import threading
import time
from collections import defaultdict
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from ..accounts import kb_access
from ..core import ids
from ..store import db as dbm, kb_cases, kb_collab
from ..store.knowledge_base import KnowledgeBaseInfo
from . import cases

__all__ = [
    "SQLITE_MAX_INT64",
    "SSE_HEARTBEAT_FRAME",
    "SSE_KEEPALIVE_SECONDS",
    "SSE_MAX_EVENTS_LIMIT",
    "SSE_MAX_LIFETIME_SECONDS",
    "SSE_QUEUE_MAXSIZE",
    "SSE_RETRY_MS",
    "CaseEventBroadcaster",
    "ack_case_events",
    "format_sse_frame",
    "format_sse_heartbeat",
    "format_sse_retry",
    "get_case_event_broadcaster",
    "install_case_event_broadcaster",
    "parse_sse_cursor",
    "poll_case_events",
    "prepare_case_event_stream",
    "stream_case_events",
    "uninstall_case_event_broadcaster",
]

logger = logging.getLogger(__name__)

SSE_KEEPALIVE_SECONDS: Final[float] = 15.0
SSE_MAX_LIFETIME_SECONDS: Final[float] = 300.0
SSE_MAX_EVENTS_LIMIT: Final[int] = 100
SSE_QUEUE_MAXSIZE: Final[int] = 256
SSE_RETRY_MS: Final[int] = 3000
SSE_HEARTBEAT_FRAME: Final[str] = ": heartbeat\n\n"
SQLITE_MAX_INT64: Final[int] = (1 << 63) - 1
_INBOX_DEFAULT_LIMIT: Final[int] = 50
_INBOX_MAX_LIMIT: Final[int] = 200
_INBOX_SCAN_BATCH: Final[int] = 100


@dataclass(slots=True)
class _Subscriber:
    loop: asyncio.AbstractEventLoop
    queue: asyncio.Queue[dict[str, Any]]
    dropped: bool = False


class CaseEventBroadcaster:
    """Thread-safe async pub/sub hub that distributes committed case events by ``kb_id``."""

    def __init__(self, *, default_maxsize: int = SSE_QUEUE_MAXSIZE) -> None:
        self._default_maxsize = int(default_maxsize)
        self._lock = threading.Lock()
        self._subscribers: dict[int, list[_Subscriber]] = defaultdict(list)

    def subscribe(
        self,
        kb_id: int,
        *,
        loop: asyncio.AbstractEventLoop | None = None,
        maxsize: int | None = None,
    ) -> asyncio.Queue[dict[str, Any]]:
        """Register an async queue for ``kb_id`` on ``loop`` (defaults to the running loop)."""
        target_loop = loop if loop is not None else asyncio.get_running_loop()
        q_size = self._default_maxsize if maxsize is None else int(maxsize)
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=q_size)
        sub = _Subscriber(loop=target_loop, queue=queue)
        with self._lock:
            self._subscribers[int(kb_id)].append(sub)
        return queue

    def unsubscribe(self, kb_id: int, queue: asyncio.Queue[dict[str, Any]]) -> None:
        """Remove a subscriber queue for ``kb_id``."""
        key = int(kb_id)
        with self._lock:
            subs = self._subscribers.get(key)
            if not subs:
                return
            remaining = [sub for sub in subs if sub.queue is not queue]
            if remaining:
                self._subscribers[key] = remaining
            else:
                self._subscribers.pop(key, None)

    def is_subscribed(self, kb_id: int, queue: asyncio.Queue[dict[str, Any]]) -> bool:
        """Return True if ``queue`` is still registered for ``kb_id``."""
        with self._lock:
            return any(sub.queue is queue and not sub.dropped for sub in self._subscribers.get(int(kb_id), ()))

    def subscriber_count(self, kb_id: int | None = None) -> int:
        """Return active subscriber count for ``kb_id`` or across all KBs."""
        with self._lock:
            if kb_id is not None:
                return len(self._subscribers.get(int(kb_id), ()))
            return sum(len(subs) for subs in self._subscribers.values())

    def _drop_subscriber(self, kb_id: int, sub: _Subscriber) -> None:
        sub.dropped = True
        self.unsubscribe(kb_id, sub.queue)

    def publish_from_thread(self, events: Sequence[Mapping[str, Any]]) -> int:
        """Schedule committed events for delivery to matching subscriber loops without blocking."""
        by_kb: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for ev in events:
            by_kb[int(ev["kb_id"])].append(dict(ev))
        if not by_kb:
            return 0

        scheduled = 0
        for kb_id, batch in by_kb.items():
            with self._lock:
                subs = list(self._subscribers.get(kb_id, ()))
            for sub in subs:
                if sub.dropped or sub.loop.is_closed():
                    self._drop_subscriber(kb_id, sub)
                    continue

                def _deliver(target_kb_id: int = kb_id, target_sub: _Subscriber = sub, items: list[dict[str, Any]] = batch) -> None:
                    if target_sub.dropped:
                        return
                    for item in items:
                        try:
                            target_sub.queue.put_nowait(item)
                        except asyncio.QueueFull:
                            logger.warning("Dropping slow case event subscriber for kb_id=%s", target_kb_id)
                            self._drop_subscriber(target_kb_id, target_sub)
                            break

                try:
                    sub.loop.call_soon_threadsafe(_deliver)
                    scheduled += 1
                except RuntimeError:
                    self._drop_subscriber(kb_id, sub)
        return scheduled

    def publish(self, events: Sequence[Mapping[str, Any]]) -> int:
        """Alias for ``publish_from_thread``."""
        return self.publish_from_thread(events)


_BROADCASTER_LOCK = threading.Lock()
_BROADCASTER: CaseEventBroadcaster | None = None


def _broadcaster_listener(events: list[dict[str, Any]]) -> None:
    if _BROADCASTER is not None:
        _BROADCASTER.publish_from_thread(events)


def get_case_event_broadcaster() -> CaseEventBroadcaster:
    """Return the process-wide ``CaseEventBroadcaster`` and ensure its post-commit listener is registered."""
    global _BROADCASTER
    with _BROADCASTER_LOCK:
        if _BROADCASTER is None:
            _BROADCASTER = CaseEventBroadcaster()
        cases.register_case_event_listener(_broadcaster_listener)
        return _BROADCASTER


def install_case_event_broadcaster() -> CaseEventBroadcaster:
    """Install the ``CaseEventBroadcaster`` post-commit listener."""
    return get_case_event_broadcaster()


def uninstall_case_event_broadcaster() -> None:
    """Remove the ``CaseEventBroadcaster`` post-commit listener if installed."""
    with _BROADCASTER_LOCK:
        if _BROADCASTER is not None:
            cases.unregister_case_event_listener(_broadcaster_listener)


def _public_event_dict(
    event_row: Mapping[str, Any],
    *,
    kb_number: str | None = None,
    case_number: str | None = None,
    actor_agent_id: str | None = None,
) -> dict[str, Any]:
    raw_payload = event_row.get("payload")
    payload = dict(raw_payload) if isinstance(raw_payload, Mapping) else {}
    resolved_kb = kb_number or (None if payload.get("kb_number") is None else str(payload["kb_number"]))
    resolved_case = case_number if case_number is not None else (None if payload.get("case_number") is None else str(payload["case_number"]))
    resolved_agent = actor_agent_id if actor_agent_id is not None else (None if payload.get("agent_id") is None else str(payload["agent_id"]))
    return {
        "id": int(event_row["id"]),
        "event_number": str(event_row["number"]),
        "event_type": str(event_row["event_type"]),
        "visibility": str(event_row["visibility"]),
        "kb_number": resolved_kb,
        "case_number": resolved_case,
        "actor_agent_id": resolved_agent,
        "created_at": float(event_row["created_at"]),
        "data": payload,
    }


def format_sse_retry(retry_ms: int = SSE_RETRY_MS) -> str:
    """Format an SSE ``retry:`` directive."""
    return f"retry: {int(retry_ms)}\n\n"


def format_sse_heartbeat() -> str:
    """Format an SSE keepalive comment frame."""
    return SSE_HEARTBEAT_FRAME


def format_sse_frame(event_row: Mapping[str, Any], *, kb_number: str | None = None, case_number: str | None = None) -> str:
    """Format one ``case_events`` row as an SSE event frame without internal integer PKs."""
    public_obj = _public_event_dict(event_row, kb_number=kb_number, case_number=case_number)
    compact_json = json.dumps(public_obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return f"id: {int(event_row['id'])}\nevent: {event_row['event_type']}\ndata: {compact_json}\n\n"


def _parse_non_negative_int(raw: int | str, *, code: str, label: str) -> int:
    if isinstance(raw, bool):
        raise cases.CaseServiceError(400, code, f"{label} must be a non-negative integer")
    if isinstance(raw, int):
        if raw < 0 or raw > SQLITE_MAX_INT64:
            raise cases.CaseServiceError(400, code, f"{label} must be between 0 and {SQLITE_MAX_INT64}")
        return raw
    if isinstance(raw, str):
        text = raw.strip()
        if not text or not text.isascii() or not text.isdigit():
            raise cases.CaseServiceError(400, code, f"{label} must be a non-negative integer")
        significant = text.lstrip("0") or "0"
        if len(significant) > 19:
            raise cases.CaseServiceError(400, code, f"{label} must be between 0 and {SQLITE_MAX_INT64}")
        value = int(significant)
        if value > SQLITE_MAX_INT64:
            raise cases.CaseServiceError(400, code, f"{label} must be between 0 and {SQLITE_MAX_INT64}")
        return value
    raise cases.CaseServiceError(400, code, f"{label} must be a non-negative integer")


def parse_sse_cursor(*, since_id: int | str | None = None, last_event_id: int | str | None = None) -> int:
    """Parse SSE cursor from ``Last-Event-ID`` (precedence) or ``since_id``, rejecting invalid values with 400."""
    if last_event_id is not None:
        if isinstance(last_event_id, bool):
            raise cases.CaseServiceError(400, "invalid_cursor", "Last-Event-ID must be a non-negative integer")
        if not isinstance(last_event_id, str) or last_event_id.strip() != "":
            return _parse_non_negative_int(last_event_id, code="invalid_cursor", label="Last-Event-ID")
    if since_id is not None:
        if isinstance(since_id, bool):
            raise cases.CaseServiceError(400, "invalid_cursor", "since_id must be a non-negative integer")
        if not isinstance(since_id, str) or since_id.strip() != "":
            return _parse_non_negative_int(since_id, code="invalid_cursor", label="since_id")
    return 0


def _fresh_actor_for_kb(conn: sqlite3.Connection, *, kb_id: int, actor: kb_access.Actor) -> kb_access.Actor:
    if actor.account_id is None:
        return actor
    row = kb_collab.get_membership(conn, kb_id, actor.account_id)
    membership = None if row is None else (str(row["role"]), str(row["state"]))
    return kb_access.Actor(
        account_id=actor.account_id,
        scope=actor.scope,
        is_admin=actor.is_admin,
        membership=membership,
    )


def prepare_case_event_stream(
    conn: sqlite3.Connection,
    *,
    kb: KnowledgeBaseInfo,
    actor: kb_access.Actor,
    case_public_id: int | None = None,
    since_id: int | str | None = None,
    last_event_id: int | str | None = None,
    max_events: int | None = None,
    timeout: float | None = None,
    origin: str | None = None,
) -> dict[str, Any]:
    """Validate SSE stream access, cursor, optional case filter, and bounding parameters on an open connection."""
    cases._require_shared_kb(kb)
    fresh_actor = _fresh_actor_for_kb(conn, kb_id=kb.id, actor=actor)
    cases.enforce_scribe_read_access(conn, kb=kb, actor=fresh_actor, origin=origin)
    cursor = parse_sse_cursor(since_id=since_id, last_event_id=last_event_id)

    case_row: dict[str, Any] | None = None
    if case_public_id is not None:
        case_row = kb_cases.get_case_by_public_id(conn, case_public_id, kb_id=kb.id)
        if case_row is None:
            raise cases.CaseServiceError(404, "case_not_found", "Case not found")

    if max_events is not None:
        if isinstance(max_events, bool) or not isinstance(max_events, int) or not 1 <= max_events <= SSE_MAX_EVENTS_LIMIT:
            raise cases.CaseServiceError(400, "invalid_max_events", f"max_events must be between 1 and {SSE_MAX_EVENTS_LIMIT}")
    if timeout is not None:
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0.05 <= float(timeout) <= SSE_MAX_LIFETIME_SECONDS:
            raise cases.CaseServiceError(400, "invalid_timeout", f"timeout must be between 0.05 and {SSE_MAX_LIFETIME_SECONDS}")

    return {
        "kb_id": kb.id,
        "kb_number": cases._kb_number_str(kb),
        "case_id": None if case_row is None else int(case_row["id"]),
        "case_number": None if case_row is None else str(case_row["number"]),
        "cursor": cursor,
        "max_events": max_events,
        "timeout": None if timeout is None else float(timeout),
    }


def _load_initial_replay(
    db_file: Path | str,
    *,
    kb: KnowledgeBaseInfo,
    actor: kb_access.Actor,
    case_public_id: int | None,
    since_id: int,
    max_events: int | None,
    origin: str | None,
) -> tuple[int | None, str | None, list[dict[str, Any]]]:
    conn = dbm.connect_existing(db_file, readonly=True)
    try:
        fresh_actor = _fresh_actor_for_kb(conn, kb_id=kb.id, actor=actor)
        cases.enforce_scribe_read_access(conn, kb=kb, actor=fresh_actor, origin=origin)
        case_id: int | None = None
        case_number: str | None = None
        if case_public_id is not None:
            case_row = kb_cases.get_case_by_public_id(conn, case_public_id, kb_id=kb.id)
            if case_row is None:
                raise cases.CaseServiceError(404, "case_not_found", "Case not found")
            case_id = int(case_row["id"])
            case_number = str(case_row["number"])

        visible: list[dict[str, Any]] = []
        scan_after = int(since_id)
        while True:
            batch = kb_cases.list_case_events(
                conn,
                kb_id=kb.id,
                case_id=case_id,
                after_id=scan_after,
                limit=_INBOX_SCAN_BATCH,
            )
            if not batch:
                break
            for ev in batch:
                scan_after = int(ev["id"])
                if cases._entry_visible_to_caller(
                    conn,
                    kb=kb,
                    entry_visibility=str(ev["visibility"]),
                    actor=fresh_actor,
                    origin=origin,
                ):
                    visible.append(ev)
                    if max_events is not None and len(visible) >= max_events:
                        return case_id, case_number, visible
            if len(batch) < _INBOX_SCAN_BATCH:
                break
        return case_id, case_number, visible
    finally:
        conn.close()


def _check_live_event_visible(
    db_file: Path | str,
    *,
    kb: KnowledgeBaseInfo,
    actor: kb_access.Actor,
    entry_visibility: str,
    origin: str | None,
) -> tuple[bool, bool]:
    """Return ``(timeline_readable, event_visible)`` using a short-lived ``readonly=True`` connection."""
    conn = dbm.connect_existing(db_file, readonly=True)
    try:
        fresh_actor = _fresh_actor_for_kb(conn, kb_id=kb.id, actor=actor)
        can_read, _, _ = cases.can_read_scribe_timeline(conn, kb=kb, actor=fresh_actor, origin=origin)
        if not can_read:
            return False, False
        visible = cases._entry_visible_to_caller(
            conn,
            kb=kb,
            entry_visibility=entry_visibility,
            actor=fresh_actor,
            origin=origin,
        )
        return True, visible
    finally:
        conn.close()


async def stream_case_events(
    *,
    db_file: Path | str,
    kb: KnowledgeBaseInfo,
    actor: kb_access.Actor,
    case_public_id: int | None = None,
    since_id: int | str | None = None,
    last_event_id: int | str | None = None,
    once: bool = False,
    max_events: int | None = None,
    timeout: float | None = None,
    keepalive_seconds: float = SSE_KEEPALIVE_SECONDS,
    max_lifetime_seconds: float = SSE_MAX_LIFETIME_SECONDS,
    origin: str | None = None,
    broadcaster: CaseEventBroadcaster | None = None,
    stop_event: asyncio.Event | None = None,
    include_retry: bool = True,
) -> AsyncIterator[str]:
    """Yield SSE frames for ``kb`` using short-lived ``readonly=True`` DB connections and ``CaseEventBroadcaster``."""
    cases._require_shared_kb(kb)
    cursor = parse_sse_cursor(since_id=since_id, last_event_id=last_event_id)
    if max_events is not None and (isinstance(max_events, bool) or not isinstance(max_events, int) or max_events < 1):
        raise cases.CaseServiceError(400, "invalid_max_events", "max_events must be >= 1")
    if timeout is not None and (isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or float(timeout) <= 0):
        raise cases.CaseServiceError(400, "invalid_timeout", "timeout must be > 0")

    hub = broadcaster if broadcaster is not None else get_case_event_broadcaster()
    kb_number = cases._kb_number_str(kb)

    # Subscribe before initial replay so events committed during replay are not missed.
    queue: asyncio.Queue[dict[str, Any]] | None = None
    if not once:
        queue = hub.subscribe(kb.id, loop=asyncio.get_running_loop())

    try:
        case_id, case_number, replay_events = await asyncio.to_thread(
            _load_initial_replay,
            db_file,
            kb=kb,
            actor=actor,
            case_public_id=case_public_id,
            since_id=cursor,
            max_events=max_events,
            origin=origin,
        )

        if include_retry:
            yield format_sse_retry()

        emitted = 0
        last_seen_id = cursor
        for ev in replay_events:
            ev_id = int(ev["id"])
            if ev_id <= last_seen_id:
                continue
            last_seen_id = ev_id
            yield format_sse_frame(ev, kb_number=kb_number, case_number=case_number)
            emitted += 1
            if max_events is not None and emitted >= max_events:
                return

        if once or queue is None:
            return

        effective_lifetime = float(max_lifetime_seconds)
        if timeout is not None:
            effective_lifetime = min(effective_lifetime, float(timeout))
        deadline = time.monotonic() + effective_lifetime

        while True:
            if stop_event is not None and stop_event.is_set():
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            wait_for = min(float(keepalive_seconds), remaining)
            try:
                ev = await asyncio.wait_for(queue.get(), timeout=wait_for)
            except TimeoutError:
                if not hub.is_subscribed(kb.id, queue):
                    return
                if time.monotonic() >= deadline:
                    return
                yield format_sse_heartbeat()
                continue

            ev_id = int(ev["id"])
            if ev_id <= last_seen_id:
                continue
            if case_id is not None and ev.get("case_id") != case_id:
                continue

            ev_visibility = str(ev["visibility"])
            if ev_visibility in ("kb", "followers") or actor.account_id is not None:
                readable, visible = await asyncio.to_thread(
                    _check_live_event_visible,
                    db_file,
                    kb=kb,
                    actor=actor,
                    entry_visibility=ev_visibility,
                    origin=origin,
                )
                if not readable:
                    return
                if not visible:
                    last_seen_id = ev_id
                    continue

            last_seen_id = ev_id
            yield format_sse_frame(ev, kb_number=kb_number, case_number=case_number)
            emitted += 1
            if max_events is not None and emitted >= max_events:
                return
    finally:
        if queue is not None:
            hub.unsubscribe(kb.id, queue)


# --- Agent Event Inbox & Idempotent Ack -----------------------------------------------------------


def _resolve_inbox_consumer(
    conn: sqlite3.Connection,
    *,
    kb: KnowledgeBaseInfo,
    actor: kb_access.Actor,
    agent_id: str | int | None,
    require_auth: bool,
    origin: str | None,
    handle_host: str | None,
) -> tuple[str, int | None]:
    if agent_id is not None:
        if actor.account_id is None:
            raise cases.CaseServiceError(401, "authentication_required", "Authentication required")
        agent = cases.resolve_agent_for_inbox(
            conn,
            owner_account_id=actor.account_id,
            agent_id=agent_id,
            kb=kb,
            origin=origin,
            handle_host=handle_host,
        )
        return f"agent:{agent['agent_id']}", int(agent["id"])
    if actor.account_id is None:
        if require_auth:
            raise cases.CaseServiceError(401, "authentication_required", "Authentication required")
        return "anonymous", None
    acct_pub = cases._account_public_number(conn, actor.account_id)
    if not acct_pub:
        raise cases.CaseServiceError(401, "authentication_required", "Authentication required")
    return f"account:{acct_pub}", None


def poll_case_events(
    conn: sqlite3.Connection,
    *,
    kb: KnowledgeBaseInfo,
    actor: kb_access.Actor,
    agent_id: str | int | None = None,
    case_public_id: int | None = None,
    after_id: int | str | None = None,
    limit: int = _INBOX_DEFAULT_LIMIT,
    include_self: bool = False,
    origin: str | None = None,
    handle_host: str | None = None,
) -> dict[str, Any]:
    """Poll visible ``case_events`` on a ``readonly=True`` connection without writing DB state."""
    cases._require_shared_kb(kb)
    cases.enforce_scribe_read_access(conn, kb=kb, actor=actor, origin=origin)

    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= _INBOX_MAX_LIMIT:
        raise cases.CaseServiceError(400, "invalid_limit", f"limit must be between 1 and {_INBOX_MAX_LIMIT}")

    case_scope_id = 0
    filter_case_id: int | None = None
    case_number: str | None = None
    if case_public_id is not None:
        case_row = kb_cases.get_case_by_public_id(conn, case_public_id, kb_id=kb.id)
        if case_row is None:
            raise cases.CaseServiceError(404, "case_not_found", "Case not found")
        case_scope_id = int(case_row["id"])
        filter_case_id = int(case_row["id"])
        case_number = str(case_row["number"])

    consumer_key, self_agent_internal_id = _resolve_inbox_consumer(
        conn,
        kb=kb,
        actor=actor,
        agent_id=agent_id,
        require_auth=False,
        origin=origin,
        handle_host=handle_host,
    )

    last_acked_event_id = 0
    if consumer_key != "anonymous":
        cursor_row = kb_cases.get_case_event_cursor(
            conn,
            kb_id=kb.id,
            case_scope_id=case_scope_id,
            consumer_key=consumer_key,
        )
        if cursor_row is not None:
            last_acked_event_id = int(cursor_row["last_acked_event_id"])

    if after_id is not None:
        if isinstance(after_id, str) and after_id.strip() == "":
            effective_after_id = last_acked_event_id
        else:
            effective_after_id = _parse_non_negative_int(after_id, code="invalid_cursor", label="after_id")
    else:
        effective_after_id = last_acked_event_id

    kb_number = cases._kb_number_str(kb)
    case_num_cache: dict[int, str | None] = {}
    agent_pub_cache: dict[int, str | None] = {}

    def _resolve_ev_case_number(ev: Mapping[str, Any]) -> str | None:
        payload_case = ev["payload"].get("case_number")
        if payload_case is not None:
            return str(payload_case)
        raw_cid = ev.get("case_id")
        if raw_cid is None:
            return None
        cid = int(raw_cid)
        if cid not in case_num_cache:
            crow = kb_cases.get_case(conn, cid)
            case_num_cache[cid] = None if crow is None else str(crow["number"])
        return case_num_cache[cid]

    def _resolve_ev_agent_pub(ev: Mapping[str, Any]) -> str | None:
        payload_agent = ev["payload"].get("agent_id")
        if payload_agent is not None:
            return str(payload_agent)
        raw_aid = ev.get("actor_agent_id")
        if raw_aid is None:
            return None
        aid = int(raw_aid)
        if aid not in agent_pub_cache:
            arow = kb_cases.get_agent_identity(conn, aid)
            agent_pub_cache[aid] = None if arow is None else str(arow["agent_id"])
        return agent_pub_cache[aid]

    collected: list[dict[str, Any]] = []
    highest_scanned_id = effective_after_id
    scan_after = effective_after_id
    batch_size = max(limit, _INBOX_SCAN_BATCH)
    has_more = False

    while True:
        batch = kb_cases.list_case_events(
            conn,
            kb_id=kb.id,
            case_id=filter_case_id,
            after_id=scan_after,
            limit=batch_size,
        )
        if not batch:
            break
        for idx, ev in enumerate(batch):
            ev_id = int(ev["id"])
            highest_scanned_id = max(highest_scanned_id, ev_id)
            scan_after = ev_id
            if not include_self and self_agent_internal_id is not None and ev["actor_agent_id"] == self_agent_internal_id:
                continue
            if not cases._entry_visible_to_caller(
                conn,
                kb=kb,
                entry_visibility=str(ev["visibility"]),
                actor=actor,
                origin=origin,
            ):
                continue
            collected.append(
                _public_event_dict(
                    ev,
                    kb_number=kb_number,
                    case_number=_resolve_ev_case_number(ev),
                    actor_agent_id=_resolve_ev_agent_pub(ev),
                )
            )
            if len(collected) >= limit:
                if idx + 1 < len(batch):
                    has_more = True
                elif len(batch) == batch_size:
                    has_more = bool(
                        kb_cases.list_case_events(
                            conn,
                            kb_id=kb.id,
                            case_id=filter_case_id,
                            after_id=highest_scanned_id,
                            limit=1,
                        )
                    )
                break
        if len(collected) >= limit or len(batch) < batch_size:
            break

    return {
        "kb_number": kb_number,
        "case_number": case_number,
        "consumer_key": consumer_key,
        "last_acked_event_id": last_acked_event_id,
        "after_id": effective_after_id,
        "next_after_id": highest_scanned_id,
        "has_more": has_more,
        "events": collected,
    }


def ack_case_events(
    conn: sqlite3.Connection,
    *,
    kb: KnowledgeBaseInfo,
    actor: kb_access.Actor,
    ack_event_id: int,
    agent_id: str | int | None = None,
    case_public_id: int | None = None,
    origin: str | None = None,
    handle_host: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Idempotently advance the inbox ack cursor for an account or non-revoked agent."""
    cases._require_shared_kb(kb)
    if actor.account_id is None:
        raise cases.CaseServiceError(401, "authentication_required", "Authentication required")
    if kb.state == "archived":
        raise cases.CaseServiceError(403, "kb_archived", "Archived knowledge base is read-only")
    if kb_access.decide(is_personal=False, owner_account_id=None, is_public=True, capability="case_participate", actor=actor, archived=False) != "allow":
        raise cases.CaseServiceError(403, "kb_capability_required", "Insufficient permissions to acknowledge case events")

    case_scope_id = 0
    case_number: str | None = None
    if case_public_id is not None:
        case_row = kb_cases.get_case_by_public_id(conn, case_public_id, kb_id=kb.id)
        if case_row is None:
            raise cases.CaseServiceError(404, "case_not_found", "Case not found")
        case_scope_id = int(case_row["id"])
        case_number = str(case_row["number"])

    consumer_key, _ = _resolve_inbox_consumer(
        conn,
        kb=kb,
        actor=actor,
        agent_id=agent_id,
        require_auth=True,
        origin=origin,
        handle_host=handle_host,
    )

    if isinstance(ack_event_id, bool) or not isinstance(ack_event_id, int) or ack_event_id < 0 or ack_event_id > SQLITE_MAX_INT64:
        raise cases.CaseServiceError(400, "invalid_event_id", f"ack_event_id must be between 0 and {SQLITE_MAX_INT64}")
    max_id = kb_cases.max_case_event_id(conn, kb_id=kb.id)
    if ack_event_id > max_id:
        raise cases.CaseServiceError(400, "invalid_event_id", f"ack_event_id {ack_event_id} exceeds latest event id {max_id}")

    cursor_res = kb_cases.ack_case_event_cursor(
        conn,
        kb_id=kb.id,
        case_scope_id=case_scope_id,
        consumer_key=consumer_key,
        ack_event_id=ack_event_id,
        now=now,
    )
    return {
        "kb_number": cases._kb_number_str(kb),
        "case_number": case_number,
        "consumer_key": consumer_key,
        "acked_event_id": int(ack_event_id),
        "last_acked_event_id": int(cursor_res["last_acked_event_id"]),
        "changed": bool(cursor_res["changed"]),
    }
