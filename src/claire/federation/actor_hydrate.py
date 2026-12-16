"""Bounded background hydration of remote ActivityPub actor profiles."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ..api import federation_internal
from ..api import usercontent
from ..store import accounts as accounts_store
from ..store import client_db
from ..store import db as dbm
from ..store import federation as federation_store
from ..store import federation_actors as actors_store
from . import portable

__all__ = [
    "BACKFILL_BATCH_LIMIT",
    "BACKFILL_INTERVAL_SECONDS",
    "BACKFILL_START_DELAY_SECONDS",
    "MAX_CONCURRENCY",
    "NEGATIVE_COOLDOWN_SECONDS",
    "STALE_TTL_SECONDS",
    "backfill_unhydrated",
    "hydrate_iris",
    "needs_hydration",
    "reset_state",
    "run_backfill_scheduler",
    "schedule_hydration",
    "unhydrated_iris",
]

log = logging.getLogger(__name__)

NEGATIVE_COOLDOWN_SECONDS = 15 * 60.0
STALE_TTL_SECONDS = 24 * 3600.0
MAX_CONCURRENCY = 4
BACKFILL_BATCH_LIMIT = 40
BACKFILL_START_DELAY_SECONDS = 15.0
BACKFILL_INTERVAL_SECONDS = 6 * 3600.0
_MAX_NEGATIVE_ENTRIES = 4096

_LOCK = threading.Lock()
_IN_FLIGHT: set[tuple[str, str]] = set()
_NEGATIVE_UNTIL: dict[tuple[str, str], float] = {}
_BACKGROUND_TASKS: set[asyncio.Task[Any]] = set()


def reset_state() -> None:
    """Clear in-process deduplication and negative-cache state (for unit tests)."""
    with _LOCK:
        _IN_FLIGHT.clear()
        _NEGATIVE_UNTIL.clear()


def _db_key(db_file: Path | str) -> str:
    return str(Path(db_file).resolve())


def _is_remote_http_iri(iri: str | None) -> bool:
    return isinstance(iri, str) and iri.startswith(("https://", "http://")) and federation_store.iri_host(iri) is not None


def needs_hydration(actor: actors_store.RemoteActor | None, *, now: float | None = None) -> bool:
    """Return ``True`` when ``actor`` has never been full-fetched or its full fetch is past ``STALE_TTL_SECONDS``."""
    if actor is None or actor.fetched_at <= 0.0:
        return True
    when = time.time() if now is None else float(now)
    return (when - actor.fetched_at) >= STALE_TTL_SECONDS


def unhydrated_iris(
    client_conn: sqlite3.Connection | None,
    iris: Sequence[str],
    *,
    now: float | None = None,
) -> list[str]:
    """Return remote HTTP(S) IRIs from ``iris`` that have no fresh full-fetched ``federation_remote_actors`` row."""
    candidates = [iri for iri in dict.fromkeys(str(x) for x in iris if x) if _is_remote_http_iri(iri)]
    if not candidates:
        return []
    if client_conn is None:
        return candidates
    has_table = client_conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='federation_remote_actors'").fetchone() is not None
    if not has_table:
        return candidates
    when = time.time() if now is None else float(now)
    cached = actors_store.get_remote_actors(client_conn, candidates)
    return [iri for iri in candidates if needs_hydration(cached.get(iri), now=when)]


def _prune_negative_locked(now: float) -> None:
    if len(_NEGATIVE_UNTIL) < _MAX_NEGATIVE_ENTRIES:
        return
    expired = [k for k, until in _NEGATIVE_UNTIL.items() if until <= now]
    for k in expired:
        _NEGATIVE_UNTIL.pop(k, None)
    if len(_NEGATIVE_UNTIL) >= _MAX_NEGATIVE_ENTRIES:
        _NEGATIVE_UNTIL.clear()


def _claim_iris(db_file: Path | str, iris: Sequence[str], *, now: float) -> list[str]:
    key_prefix = _db_key(db_file)
    claimed: list[str] = []
    with _LOCK:
        _prune_negative_locked(now)
        for iri in dict.fromkeys(str(x) for x in iris if x):
            if not _is_remote_http_iri(iri):
                continue
            key = (key_prefix, iri)
            if key in _IN_FLIGHT:
                continue
            neg_until = _NEGATIVE_UNTIL.get(key)
            if neg_until is not None and neg_until > now:
                continue
            _IN_FLIGHT.add(key)
            claimed.append(iri)
    return claimed


def _release_iri(db_file: Path | str, iri: str, *, failed: bool, now: float | None = None) -> None:
    key = (_db_key(db_file), iri)
    when = time.time() if now is None else float(now)
    with _LOCK:
        _IN_FLIGHT.discard(key)
        if failed:
            _prune_negative_locked(when)
            _NEGATIVE_UNTIL[key] = when + NEGATIVE_COOLDOWN_SECONDS
        else:
            _NEGATIVE_UNTIL.pop(key, None)


def _persist_lookup_actor(db_file: Path, actor: Any, *, now: float) -> None:
    client_path = client_db.client_db_path(db_file)
    if not db_file.exists() or not client_path.exists():
        return
    stored_fields = []
    for entry in getattr(actor, "fields", ())[:4]:
        value_html = getattr(entry, "value_html", "") or ""
        links = usercontent.extract_external_links(value_html)
        stored_fields.append(
            {
                "name": str(getattr(entry, "name", "") or "")[:128],
                "value": usercontent.remote_item_text(value_html, 512),
                "value_html": value_html,
                "url": links[0]["url"] if links else None,
            }
        )
    client = client_db.connect_client_existing(client_path)
    try:
        if client.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='federation_remote_actors'").fetchone() is None:
            return
        actors_store.upsert_remote_actor(
            client,
            actor.iri,
            handle=actor.handle,
            name=actor.name,
            actor_type=actor.type,
            url=actor.url,
            icon_url=actor.icon,
            image_url=actor.image,
            summary_html=actor.summary_html,
            fields=stored_fields,
            locked=actor.locked,
            indexable=actor.indexable,
            full_fetch=True,
            now=now,
        )
        client.commit()
    finally:
        client.close()


async def _hydrate_one(
    db_file: Path,
    iri: str,
    actor_public_id: str,
    *,
    sidecar_url: str,
    service_key: bytes,
) -> bool:
    from ..api.accounts_routes import federation_lookup

    failed = True
    try:
        host = federation_store.iri_host(iri)
        if host is None or not db_file.exists():
            return False

        def _is_blocked() -> bool:
            conn = dbm.connect_existing(db_file, readonly=True)
            try:
                return federation_store.blocking_domain(conn, host) is not None
            finally:
                conn.close()

        if await asyncio.to_thread(_is_blocked):
            return False

        answer = await asyncio.to_thread(
            federation_lookup.fetch_lookup,
            iri,
            actor_public_id,
            sidecar_url=sidecar_url,
            service_key=service_key,
            skip_counts=True,
        )
        if answer.result == "actor" and answer.actor is not None:
            await asyncio.to_thread(_persist_lookup_actor, db_file, answer.actor, now=time.time())
            failed = False
            return True
        return False
    except Exception as exc:  # noqa: BLE001
        log.debug("background actor hydration failed for %s: %s", iri, type(exc).__name__)
        return False
    finally:
        _release_iri(db_file, iri, failed=failed)


async def hydrate_iris(
    *,
    db_file: Path | str,
    data_dir: Path | str,
    iris: Sequence[str],
    actor_public_id: str = "server",
    now: float | None = None,
) -> int:
    """Hydrate ``iris`` concurrently (capped at ``MAX_CONCURRENCY``) and return the count persisted."""
    db_path = Path(db_file)
    sidecar = federation_internal.sidecar_endpoint(data_dir)
    if sidecar is None or not db_path.exists():
        return 0
    when = time.time() if now is None else float(now)
    claimed = _claim_iris(db_path, iris, now=when)
    if not claimed:
        return 0
    sem = asyncio.Semaphore(MAX_CONCURRENCY)

    async def _run_one(target_iri: str) -> bool:
        async with sem:
            return await _hydrate_one(db_path, target_iri, actor_public_id or "server", sidecar_url=sidecar[0], service_key=sidecar[1])

    results = await asyncio.gather(*(_run_one(target_iri) for target_iri in claimed), return_exceptions=True)
    return sum(1 for r in results if r is True)


def schedule_hydration(
    *,
    db_file: Path | str,
    data_dir: Path | str,
    iris: Sequence[str],
    actor_public_id: str = "server",
    loop: asyncio.AbstractEventLoop | None = None,
    now: float | None = None,
) -> bool:
    """Schedule non-blocking background hydration for ``iris``. Returns ``True`` if any IRI was queued."""
    db_path = Path(db_file)
    sidecar = federation_internal.sidecar_endpoint(data_dir)
    if sidecar is None or not db_path.exists():
        return False
    target_loop = loop
    if target_loop is None:
        try:
            target_loop = asyncio.get_running_loop()
        except RuntimeError:
            return False
    if target_loop.is_closed():
        return False
    when = time.time() if now is None else float(now)
    claimed = _claim_iris(db_path, iris, now=when)
    if not claimed:
        return False

    async def _run_claimed() -> None:
        sem = asyncio.Semaphore(MAX_CONCURRENCY)

        async def _run_one(target_iri: str) -> None:
            async with sem:
                await _hydrate_one(db_path, target_iri, actor_public_id or "server", sidecar_url=sidecar[0], service_key=sidecar[1])

        await asyncio.gather(*(_run_one(target_iri) for target_iri in claimed), return_exceptions=True)

    try:
        task = target_loop.create_task(_run_claimed())
    except RuntimeError:
        for target_iri in claimed:
            _release_iri(db_path, target_iri, failed=False, now=when)
        return False
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)
    return True


def _collect_backfill_targets(settings: Any, *, limit: int, now: float) -> list[tuple[str, str]]:
    """Return up to ``limit`` ``(actor_iri, local_actor_public_id)`` pairs needing hydration."""
    db_path = Path(settings.db_file)
    client_path = client_db.client_db_path(db_path)
    if not db_path.exists() or not client_path.exists():
        return []
    origin = str(getattr(settings, "public_url", "") or "").rstrip("/")
    conn = dbm.connect_existing(db_path, readonly=True)
    client = client_db.connect_client_existing(client_path, readonly=True)
    try:
        if client.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='federation_remote_actors'").fetchone() is None:
            return []
        actor_pids: dict[int, str] = {}
        fallback_pid = "server"
        for row in conn.execute("SELECT id, public_id FROM accounts WHERE status='active' AND username IS NOT NULL ORDER BY id").fetchall():
            pid = str(row[1])
            actor_pids[int(row[0])] = pid
            if fallback_pid == "server":
                fallback_pid = pid
        candidates: dict[str, str] = {}
        for account_id, actor_iri in conn.execute("SELECT account_id, actor_iri FROM federation_followers ORDER BY id DESC LIMIT ?", (limit * 4,)).fetchall():
            iri = str(actor_iri)
            if not _is_remote_http_iri(iri):
                continue
            if origin and portable.local_actor_public_id(conn, origin, iri) is not None:
                continue
            candidates.setdefault(iri, actor_pids.get(int(account_id), fallback_pid))
        for account_id, actor_iri in client.execute("SELECT account_id, actor_iri FROM federation_following WHERE actor_iri IS NOT NULL ORDER BY id DESC LIMIT ?", (limit * 4,)).fetchall():
            iri = str(actor_iri)
            if not _is_remote_http_iri(iri):
                continue
            if origin and portable.local_actor_public_id(conn, origin, iri) is not None:
                continue
            candidates.setdefault(iri, actor_pids.get(int(account_id), fallback_pid))
        if not candidates:
            return []
        need = set(unhydrated_iris(client, list(candidates.keys()), now=now))
        return [(iri, pid) for iri, pid in candidates.items() if iri in need][:limit]
    finally:
        client.close()
        conn.close()


async def backfill_unhydrated(settings: Any, *, limit: int = BACKFILL_BATCH_LIMIT, now: float | None = None) -> int:
    """Hydrate a bounded batch of existing unhydrated ``federation_followers`` / ``federation_following`` rows."""
    db_path = Path(settings.db_file)
    data_dir = Path(getattr(settings, "data_dir", db_path.parent))
    sidecar = federation_internal.sidecar_endpoint(data_dir)
    if sidecar is None or not db_path.exists():
        return 0
    when = time.time() if now is None else float(now)
    targets = await asyncio.to_thread(_collect_backfill_targets, settings, limit=limit, now=when)
    if not targets:
        return 0
    pid_by_iri = dict(targets)
    claimed = _claim_iris(db_path, [iri for iri, _ in targets], now=when)
    if not claimed:
        return 0
    sem = asyncio.Semaphore(MAX_CONCURRENCY)

    async def _run_one(target_iri: str) -> bool:
        async with sem:
            return await _hydrate_one(db_path, target_iri, pid_by_iri.get(target_iri, "server"), sidecar_url=sidecar[0], service_key=sidecar[1])

    results = await asyncio.gather(*(_run_one(target_iri) for target_iri in claimed), return_exceptions=True)
    return sum(1 for r in results if r is True)


async def run_backfill_scheduler(settings: Any) -> None:
    """Periodically backfill unhydrated follower/following actor profiles."""
    await asyncio.sleep(BACKFILL_START_DELAY_SECONDS)
    while True:
        try:
            hydrated = await backfill_unhydrated(settings)
            if hydrated:
                log.info("actor hydration backfill: %d actor(s) updated", hydrated)
        except Exception as exc:  # noqa: BLE001
            log.warning("actor hydration backfill failed: %s", type(exc).__name__)
        await asyncio.sleep(BACKFILL_INTERVAL_SECONDS)
