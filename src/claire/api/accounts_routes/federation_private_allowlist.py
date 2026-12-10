"""Admin routes for the private network federation allowlist (docs/design/PRIVATE_NETWORK_FEDERATION_DESIGN.md Section 6).

All routes are admin-only system routes with ``Cache-Control: no-store``. Non-admin callers receive 404.

- ``GET /api/admin/federation/private-allowlist``: list allowlist entries, active blocked-subdomain notices, and runtime flags.
- ``POST /api/admin/federation/private-allowlist``: add one or more FQDNs (manual add, blocked-subdomain add, or discovery batch confirm).
- ``POST /api/admin/federation/private-allowlist/discover``: run bounded Related Host Discovery through the Fedify sidecar (rate limited to 10/min per admin).
- ``DELETE /api/admin/federation/private-allowlist/blocked`` and ``DELETE .../blocked/{host}``: dismiss blocked-subdomain notices.
- ``PATCH /api/admin/federation/private-allowlist/{host}``: update ``include_subdomains`` or ``note`` on an entry.
- ``DELETE /api/admin/federation/private-allowlist/{host}``: remove an entry.
"""

from __future__ import annotations

import asyncio
import threading
import time
import urllib.parse
from collections import deque
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ...federation import private_network
from ...store import auth_db
from ...store import federation as federation_store
from .. import federation_internal, federation_routes
from ..principal import Principal, request_principal
from ..security import read_json_body
from .admin import is_admin
from .common import AccountsContext, not_found, open_auth_db, open_db, require_recent_auth, same_origin

__all__ = [
    "ADMIN_PRIVATE_ALLOWLIST_API_PATH",
    "AUDIT_PRIVATE_ALLOWLIST_ADD",
    "AUDIT_PRIVATE_ALLOWLIST_BLOCKED_DISMISS",
    "AUDIT_PRIVATE_ALLOWLIST_REMOVE",
    "AUDIT_PRIVATE_ALLOWLIST_UPDATE",
    "DISCOVER_MAX_BYTES",
    "DISCOVER_RATE_LIMIT",
    "DISCOVER_RATE_WINDOW_SECONDS",
    "DISCOVER_TIMEOUT_SECONDS",
    "MAX_BATCH_ENTRIES",
    "SIDECAR_DISCOVER_PATH",
    "DiscoverCandidate",
    "DiscoverSoftware",
    "DiscoverStep",
    "DiscoveryUnavailable",
    "SidecarDiscoverResponse",
    "entry_view",
    "fetch_discover",
    "routes",
]

ADMIN_PRIVATE_ALLOWLIST_API_PATH = "/api/admin/federation/private-allowlist"
SIDECAR_DISCOVER_PATH = "/internal/discover-hosts"
AUDIT_PRIVATE_ALLOWLIST_ADD = "federation.private_allowlist.add"
AUDIT_PRIVATE_ALLOWLIST_UPDATE = "federation.private_allowlist.update"
AUDIT_PRIVATE_ALLOWLIST_REMOVE = "federation.private_allowlist.remove"
AUDIT_PRIVATE_ALLOWLIST_BLOCKED_DISMISS = "federation.private_allowlist.blocked_dismiss"

MAX_BATCH_ENTRIES = 32
DISCOVER_TIMEOUT_SECONDS = 20.0
DISCOVER_MAX_BYTES = 262_144
DISCOVER_RATE_LIMIT = 10
DISCOVER_RATE_WINDOW_SECONDS = 60.0

_ADD_ITEM_KEYS = frozenset({"host", "include_subdomains", "note"})
_PATCH_KEYS = frozenset({"include_subdomains", "note"})
_NO_STORE = {"Cache-Control": "no-store"}

DiscoverStepName = Literal["host_meta", "webfinger", "nodeinfo", "actor"]
DiscoverStepStatus = Literal["ok", "skipped", "not_found", "blocked", "error"]
DiscoverSource = Literal["seed", "host_meta", "webfinger", "nodeinfo", "actor.id", "actor.inbox", "actor.sharedInbox", "actor.icon", "actor.image", "actor.publicKey"]
DiscoverIPClass = Literal["private", "public", "prohibited", "unresolved"]


class DiscoverSoftware(federation_routes._Sealed):
    name: str | None = Field(default=None, max_length=128)
    version: str | None = Field(default=None, max_length=128)


class DiscoverStep(federation_routes._Sealed):
    step: DiscoverStepName
    status: DiscoverStepStatus
    host: str | None = Field(default=None, max_length=255)


class DiscoverCandidate(federation_routes._Sealed):
    host: str = Field(min_length=1, max_length=255)
    sources: list[DiscoverSource] = Field(min_length=1, max_length=16)
    ip_class: DiscoverIPClass


class SidecarDiscoverResponse(federation_routes._Sealed):
    """Sealed response returned by the sidecar ``GET /internal/discover-hosts`` endpoint."""

    target: str = Field(min_length=1, max_length=512)
    seed_host: str = Field(min_length=1, max_length=255)
    software: DiscoverSoftware | None = None
    steps: list[DiscoverStep] = Field(max_length=8)
    candidates: list[DiscoverCandidate] = Field(max_length=32)


class DiscoveryUnavailable(Exception):
    """Raised when the sidecar discovery call fails or returns an invalid payload."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _DiscoverRateLimiter:
    """In-process per-admin sliding window rate limiter for discovery probes."""

    def __init__(self, limit: int = DISCOVER_RATE_LIMIT, window_seconds: float = DISCOVER_RATE_WINDOW_SECONDS) -> None:
        self._limit = limit
        self._window = window_seconds
        self._lock = threading.Lock()
        self._hits: dict[int, deque[float]] = {}

    def permit(self, admin_id: int, now: float) -> bool:
        with self._lock:
            times = self._hits.setdefault(admin_id, deque())
            while times and now - times[0] >= self._window:
                times.popleft()
            if len(times) >= self._limit:
                return False
            times.append(now)
            return True


def _json_error(status_code: int, error: str, **extra: Any) -> JSONResponse:
    return JSONResponse({"error": error, **extra}, status_code=status_code, headers=_NO_STORE)


def entry_view(entry: private_network.PrivateAllowlistEntry) -> dict[str, Any]:
    """Return the admin API view of one private allowlist entry."""
    return {
        "host": entry.host,
        "include_subdomains": entry.include_subdomains,
        "note": entry.note,
        "created_at": entry.created_at,
        "updated_at": entry.updated_at,
    }


def fetch_discover(target: str, *, sidecar_url: str, service_key: bytes, now: float | None = None) -> SidecarDiscoverResponse:
    """Call the Fedify sidecar ``GET /internal/discover-hosts`` with HMAC authentication."""
    path = f"{SIDECAR_DISCOVER_PATH}?target={urllib.parse.quote(target, safe='')}"
    try:
        status, body = federation_internal.sidecar_get(path, sidecar_url=sidecar_url, service_key=service_key, timeout=DISCOVER_TIMEOUT_SECONDS, max_bytes=DISCOVER_MAX_BYTES, now=now)
    except federation_internal.SidecarUnavailable as exc:
        raise DiscoveryUnavailable("discovery_unavailable") from exc
    if status != 200:
        raise DiscoveryUnavailable("invalid_target" if status == 400 else "discovery_unavailable")
    try:
        return SidecarDiscoverResponse.model_validate_json(body)
    except ValidationError as exc:
        raise DiscoveryUnavailable("discovery_unavailable") from exc


def _audit(ctx: AccountsContext, admin_id: int, action: str, detail: dict[str, Any]) -> None:
    auth_conn = open_auth_db(ctx)
    try:
        auth_db.record_admin_audit(auth_conn, actor_account_id=admin_id, action=action, detail=detail)
    finally:
        auth_conn.close()


def _data_dir(ctx: AccountsContext) -> Path:
    return ctx.data_dir if ctx.data_dir is not None else ctx.db_file.parent


def _enrich_candidate(candidate: DiscoverCandidate, *, allowlist: list[private_network.PrivateAllowlistEntry], own_hosts: tuple[str | None, ...]) -> dict[str, Any]:
    host = candidate.host.strip().lower().removesuffix(".")
    already_allowed = private_network.host_matches_allowlist(host, allowlist)
    if private_network.is_own_host(host, include_subdomains=False, own_hosts=own_hosts):
        selectable, reason = False, "own_host"
    elif already_allowed:
        selectable, reason = False, "already_allowed"
    elif candidate.ip_class == "prohibited":
        selectable, reason = False, "prohibited_ip"
    elif candidate.ip_class == "public":
        selectable, reason = False, "public_host"
    elif candidate.ip_class == "unresolved":
        selectable, reason = True, "dns_unresolved"
    else:
        selectable, reason = True, None
    return {
        "host": host,
        "sources": list(candidate.sources),
        "ip_class": candidate.ip_class,
        "already_allowed": already_allowed,
        "selectable": selectable,
        "reason": reason,
    }


def routes(ctx: AccountsContext) -> list[Route]:
    own_hosts = (federation_store.iri_host(ctx.config.public_origin), ctx.config.handle_host)
    data_dir = _data_dir(ctx)
    limiter = _DiscoverRateLimiter()

    def _admin_change_denied(request: Request, principal: Principal) -> Response | None:
        if not is_admin(principal):
            resp = not_found()
            resp.headers["Cache-Control"] = "no-store"
            return resp
        if not same_origin(request):
            return _json_error(403, "forbidden")
        denied = require_recent_auth(principal)
        if denied is not None:
            denied.headers["Cache-Control"] = "no-store"
        return denied

    async def allowlist_get(request: Request) -> Response:
        if not is_admin(request_principal(request)):
            resp = not_found()
            resp.headers["Cache-Control"] = "no-store"
            return resp

        def _fetch() -> dict[str, Any]:
            conn = open_db(ctx, readonly=True)
            try:
                entries = private_network.get_private_allowlist(conn)
            finally:
                conn.close()
            blocked_events = private_network.read_private_blocked(data_dir, allowlist=entries, now=time.time())
            return {
                "entries": [entry_view(entry) for entry in entries],
                "blocked_events": blocked_events,
                "max_entries": private_network.PRIVATE_ALLOWLIST_MAX_ENTRIES,
                "dev_allow_all_private": federation_routes.allow_private_addresses(ctx.current_settings()),
                "sidecar_available": federation_internal.sidecar_endpoint(data_dir) is not None,
            }

        return JSONResponse(await asyncio.to_thread(_fetch), headers=_NO_STORE)

    async def allowlist_post(request: Request) -> Response:
        principal = request_principal(request)
        denied = _admin_change_denied(request, principal)
        if denied is not None:
            return denied
        assert principal.account_id is not None
        admin_id = principal.account_id

        body = await read_json_body(request)
        if not isinstance(body, dict) or set(body.keys()) != {"entries"}:
            return _json_error(400, "invalid_request", fields=["entries"])
        raw_entries = body["entries"]
        if not isinstance(raw_entries, list) or not (1 <= len(raw_entries) <= MAX_BATCH_ENTRIES):
            return _json_error(400, "invalid_request", fields=["entries"])

        parsed_items: list[tuple[str, bool, str]] = []
        for item in raw_entries:
            if not isinstance(item, dict) or set(item.keys()) != _ADD_ITEM_KEYS:
                return _json_error(400, "invalid_request", fields=sorted(_ADD_ITEM_KEYS))
            if not isinstance(item["include_subdomains"], bool):
                return _json_error(400, "invalid_request", fields=sorted(_ADD_ITEM_KEYS))
            try:
                host = private_network.normalize_private_allowlist_host(item["host"])
                note = private_network.validate_note(item["note"])
                if private_network.is_own_host(host, include_subdomains=item["include_subdomains"], own_hosts=own_hosts):
                    raise private_network.PrivateHostError("own_host_not_allowed", "Own server host is not allowed")
            except private_network.PrivateHostError as exc:
                return _json_error(400, exc.code)
            parsed_items.append((host, item["include_subdomains"], note))

        def _execute() -> tuple[int, dict[str, Any]]:
            now = time.time()
            conn = open_db(ctx)
            try:
                try:
                    added, existing, entries = private_network.add_private_allowlist_entries(conn, parsed_items, by=admin_id, now=now, own_hosts=own_hosts)
                except private_network.PrivateHostError as exc:
                    status = 409 if exc.code == "allowlist_limit_reached" else 400
                    return status, {"error": exc.code}
                conn.commit()
            finally:
                conn.close()
            blocked_events = private_network.prune_allowed_blocked(data_dir, entries, now=now)
            if added:
                added_set = set(added)
                detail_entries = [{"host": e.host, "include_subdomains": e.include_subdomains} for e in entries if e.host in added_set]
                _audit(ctx, admin_id, AUDIT_PRIVATE_ALLOWLIST_ADD, {"added": added, "existing": existing, "entries": detail_entries})
            return (201 if added else 200), {
                "added": added,
                "existing": existing,
                "entries": [entry_view(entry) for entry in entries],
                "blocked_events": blocked_events,
            }

        status_code, payload = await asyncio.to_thread(_execute)
        return JSONResponse(payload, status_code=status_code, headers=_NO_STORE)

    async def discover_post(request: Request) -> Response:
        principal = request_principal(request)
        if not is_admin(principal):
            resp = not_found()
            resp.headers["Cache-Control"] = "no-store"
            return resp
        if not same_origin(request):
            return _json_error(403, "forbidden")
        assert principal.account_id is not None
        admin_id = principal.account_id

        body = await read_json_body(request)
        if not isinstance(body, dict) or set(body.keys()) != {"target"} or not isinstance(body["target"], str):
            return _json_error(400, "invalid_request", fields=["target"])
        try:
            target, _seed_host = private_network.parse_discovery_target(body["target"], own_hosts=own_hosts)
        except private_network.PrivateHostError as exc:
            return _json_error(400, exc.code)

        def _execute() -> tuple[int, dict[str, Any]]:
            now = time.time()
            sidecar = federation_internal.sidecar_endpoint(data_dir)
            if sidecar is None:
                return 503, {"error": "discovery_unavailable"}
            if not limiter.permit(admin_id, now):
                return 429, {"error": "rate_limited"}
            try:
                answer = fetch_discover(target, sidecar_url=sidecar[0], service_key=sidecar[1], now=now)
            except DiscoveryUnavailable as exc:
                return (400 if exc.code == "invalid_target" else 503), {"error": exc.code}
            conn = open_db(ctx, readonly=True)
            try:
                entries = private_network.get_private_allowlist(conn)
            finally:
                conn.close()
            enriched = [_enrich_candidate(cand, allowlist=entries, own_hosts=own_hosts) for cand in answer.candidates]
            return 200, {
                "target": answer.target,
                "seed_host": answer.seed_host,
                "software": None if answer.software is None else {"name": answer.software.name, "version": answer.software.version},
                "steps": [{"step": s.step, "status": s.status, "host": s.host} for s in answer.steps],
                "candidates": enriched,
            }

        status_code, payload = await asyncio.to_thread(_execute)
        headers = dict(_NO_STORE)
        if status_code == 429:
            headers["Retry-After"] = str(int(DISCOVER_RATE_WINDOW_SECONDS))
        return JSONResponse(payload, status_code=status_code, headers=headers)

    async def blocked_delete(request: Request) -> Response:
        principal = request_principal(request)
        denied = _admin_change_denied(request, principal)
        if denied is not None:
            return denied
        assert principal.account_id is not None
        admin_id = principal.account_id

        raw_host = request.path_params.get("host")
        target_host: str | None = None
        if raw_host is not None:
            try:
                target_host = private_network.normalize_private_allowlist_host(raw_host)
            except private_network.PrivateHostError:
                return _json_error(400, "invalid_host")

        def _execute() -> dict[str, Any]:
            now = time.time()
            conn = open_db(ctx, readonly=True)
            try:
                entries = private_network.get_private_allowlist(conn)
            finally:
                conn.close()
            cleared, remaining = private_network.dismiss_private_blocked(data_dir, host=target_host, allowlist=entries, now=now)
            _audit(ctx, admin_id, AUDIT_PRIVATE_ALLOWLIST_BLOCKED_DISMISS, {"scope": "all" if target_host is None else "host", "host": target_host, "cleared": cleared})
            return {"cleared": cleared, "blocked_events": remaining}

        return JSONResponse(await asyncio.to_thread(_execute), headers=_NO_STORE)

    async def entry_patch(request: Request) -> Response:
        principal = request_principal(request)
        denied = _admin_change_denied(request, principal)
        if denied is not None:
            return denied
        assert principal.account_id is not None
        admin_id = principal.account_id

        try:
            host = private_network.normalize_private_allowlist_host(request.path_params["host"])
        except private_network.PrivateHostError:
            return _json_error(400, "invalid_host")

        body = await read_json_body(request)
        if not isinstance(body, dict) or not body or not (set(body.keys()) <= _PATCH_KEYS):
            return _json_error(400, "invalid_request", fields=sorted(_PATCH_KEYS))
        include_subdomains: bool | None = None
        if "include_subdomains" in body:
            if not isinstance(body["include_subdomains"], bool):
                return _json_error(400, "invalid_request", fields=sorted(_PATCH_KEYS))
            include_subdomains = body["include_subdomains"]
        note: str | None = None
        if "note" in body:
            try:
                note = private_network.validate_note(body["note"])
            except private_network.PrivateHostError as exc:
                return _json_error(400, exc.code)

        def _execute() -> tuple[int, dict[str, Any]]:
            now = time.time()
            conn = open_db(ctx)
            try:
                try:
                    before, after, entries = private_network.update_private_allowlist_entry(conn, host, include_subdomains=include_subdomains, note=note, by=admin_id, now=now, own_hosts=own_hosts)
                except private_network.PrivateHostError as exc:
                    status = 404 if exc.code == "allowlist_entry_not_found" else 400
                    return status, {"error": exc.code}
                conn.commit()
            finally:
                conn.close()
            blocked_events = private_network.prune_allowed_blocked(data_dir, entries, now=now)
            if before != after:
                _audit(ctx, admin_id, AUDIT_PRIVATE_ALLOWLIST_UPDATE, {"host": host, "before": {"include_subdomains": before.include_subdomains}, "after": {"include_subdomains": after.include_subdomains}})
            return 200, {
                "entry": entry_view(after),
                "entries": [entry_view(entry) for entry in entries],
                "blocked_events": blocked_events,
            }

        status_code, payload = await asyncio.to_thread(_execute)
        return JSONResponse(payload, status_code=status_code, headers=_NO_STORE)

    async def entry_delete(request: Request) -> Response:
        principal = request_principal(request)
        denied = _admin_change_denied(request, principal)
        if denied is not None:
            return denied
        assert principal.account_id is not None
        admin_id = principal.account_id

        try:
            host = private_network.normalize_private_allowlist_host(request.path_params["host"])
        except private_network.PrivateHostError:
            return _json_error(400, "invalid_host")

        def _execute() -> tuple[int, dict[str, Any]]:
            now = time.time()
            conn = open_db(ctx)
            try:
                try:
                    removed, entries = private_network.remove_private_allowlist_entry(conn, host, by=admin_id, now=now)
                except private_network.PrivateHostError as exc:
                    status = 404 if exc.code == "allowlist_entry_not_found" else 400
                    return status, {"error": exc.code}
                conn.commit()
            finally:
                conn.close()
            blocked_events = private_network.prune_allowed_blocked(data_dir, entries, now=now)
            _audit(ctx, admin_id, AUDIT_PRIVATE_ALLOWLIST_REMOVE, {"host": host, "before": {"include_subdomains": removed.include_subdomains}})
            return 200, {
                "removed": True,
                "host": host,
                "entries": [entry_view(entry) for entry in entries],
                "blocked_events": blocked_events,
            }

        status_code, payload = await asyncio.to_thread(_execute)
        return JSONResponse(payload, status_code=status_code, headers=_NO_STORE)

    # Static subpaths (/discover, /blocked) MUST be registered before /{host}.
    return [
        Route(ADMIN_PRIVATE_ALLOWLIST_API_PATH, allowlist_get, methods=["GET"]),
        Route(ADMIN_PRIVATE_ALLOWLIST_API_PATH, allowlist_post, methods=["POST"]),
        Route(ADMIN_PRIVATE_ALLOWLIST_API_PATH + "/discover", discover_post, methods=["POST"]),
        Route(ADMIN_PRIVATE_ALLOWLIST_API_PATH + "/blocked", blocked_delete, methods=["DELETE"]),
        Route(ADMIN_PRIVATE_ALLOWLIST_API_PATH + "/blocked/{host}", blocked_delete, methods=["DELETE"]),
        Route(ADMIN_PRIVATE_ALLOWLIST_API_PATH + "/{host}", entry_patch, methods=["PATCH"]),
        Route(ADMIN_PRIVATE_ALLOWLIST_API_PATH + "/{host}", entry_delete, methods=["DELETE"]),
    ]
