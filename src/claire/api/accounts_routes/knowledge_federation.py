"""Admin routes of the inbox journal of the federation of shared knowledge (KNOWLEDGE_FEDERATION_DESIGN.md Section 13; unit KF1).

The routes are for the admin only. Other principals get the same 404 as for the other admin routes. The console section ``/admin/federation`` (``console_admin.js``) reads them.

- ``GET /api/admin/federation/journal``: the inbox journal, newest first.
- ``GET /api/admin/federation/journal/{id}``: one row with the activity as it came.
- ``POST /api/admin/federation/journal/{id}/replay``: process a failed row again (Section 13 rule 3).

A change requires the same origin and a recent authentication, and writes an ``admin_audit`` row (KS7). The known servers and their moderation rules have the routes of ``federation_servers.py`` (``/api/admin/federation/servers``).
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ...federation.knowledge import handlers as kf_handlers  # noqa: F401 - the import installs the handlers of unit KF3 in the journal
from ...federation.knowledge import journal
from ...store import auth_db
from ..principal import Principal, request_principal
from ..security import read_json_body
from .admin import is_admin
from .common import AccountsContext, json_error, not_found, open_auth_db, open_db, require_recent_auth, same_origin

ADMIN_JOURNAL_API_PATH = "/api/admin/federation/journal"
AUDIT_JOURNAL_REPLAY = "federation.journal_replay"
JOURNAL_PAGE_DEFAULT = 50
JOURNAL_PAGE_MAX = 200

_NO_STORE = {"Cache-Control": "no-store"}


def _positive_int(raw: str | None) -> int | None:
    """Return the value of a decimal number without a sign and without a leading zero, or ``None``."""
    if raw is None or not raw.isascii() or not raw.isdigit() or raw[0] == "0" or len(raw) > 18:
        return None
    return int(raw)


def routes(ctx: AccountsContext) -> list[Route]:
    def _admin_change_denied(request: Request, principal: Principal) -> Response | None:
        """Guards of an admin change: admin, same origin, recent authentication. The sequence is that of ``POST /api/admin/federation``."""
        if not is_admin(principal):
            return not_found()
        if not same_origin(request):
            return json_error(403, "forbidden")
        return require_recent_auth(principal)

    # --- Inbox journal (design Section 13) ---

    async def journal_get(request: Request) -> Response:
        if not is_admin(request_principal(request)):
            return not_found()
        params = request.query_params
        status = params.get("status")
        if status is not None and status not in journal.STATES:
            return json_error(400, "invalid_status", states=list(journal.STATES))
        limit = JOURNAL_PAGE_DEFAULT
        if "limit" in params:
            parsed = _positive_int(params.get("limit"))
            if parsed is None or parsed > JOURNAL_PAGE_MAX:
                return json_error(400, "invalid_limit")
            limit = parsed
        max_id: int | None = None
        if "max_id" in params:
            max_id = _positive_int(params.get("max_id"))
            if max_id is None:
                return json_error(400, "invalid_max_id")

        def _fetch() -> dict[str, Any]:
            conn = open_db(ctx)
            try:
                entries = journal.list_entries(conn, status=status, limit=limit, max_id=max_id)
            finally:
                conn.close()
            return {
                "entries": [journal.entry_view(entry) for entry in entries],
                # The cursor of the next page, or null when this page is not full.
                "next_max_id": entries[-1].id if len(entries) == limit else None,
            }

        return JSONResponse(await asyncio.to_thread(_fetch), headers=_NO_STORE)

    async def journal_entry_get(request: Request) -> Response:
        if not is_admin(request_principal(request)):
            return not_found()
        entry_id = _positive_int(request.path_params["entry_id"])
        if entry_id is None:
            return json_error(404, "journal_entry_not_found")

        def _fetch() -> dict[str, Any] | None:
            conn = open_db(ctx)
            try:
                entry = journal.get_entry(conn, entry_id)
            finally:
                conn.close()
            return None if entry is None else journal.entry_view(entry, with_payload=True)

        view = await asyncio.to_thread(_fetch)
        if view is None:
            return json_error(404, "journal_entry_not_found")
        return JSONResponse({"entry": view}, headers=_NO_STORE)

    async def journal_replay_post(request: Request) -> Response:
        principal = request_principal(request)
        denied = _admin_change_denied(request, principal)
        if denied is not None:
            return denied
        assert principal.account_id is not None
        admin_id = principal.account_id
        body = await read_json_body(request)
        # Sealed body: an empty object.
        if not isinstance(body, dict) or body:
            return json_error(400, "invalid_request", fields=[])
        entry_id = _positive_int(request.path_params["entry_id"])
        if entry_id is None:
            return json_error(404, "journal_entry_not_found")

        def _execute() -> tuple[int, dict[str, Any]]:
            conn = open_db(ctx)
            try:
                try:
                    entry = journal.replay(conn, entry_id, origin=ctx.config.public_origin, now=time.time())
                except journal.JournalError as exc:
                    if exc.code == "not_found":
                        return 404, {"error": "journal_entry_not_found"}
                    return 409, {"error": "journal_entry_not_replayable", "states": list(journal.REPLAY_STATES)}
            finally:
                conn.close()
            if entry.status == "processed":
                # A revision of a copy (unit KF3) is a merge job that waits after the journal committed, as after a delivery of the sidecar.
                from ...ingest.service import run_waiting_merge_jobs

                run_waiting_merge_jobs(ctx.settings)
            auth_conn = open_auth_db(ctx)
            try:
                auth_db.record_admin_audit(auth_conn, actor_account_id=admin_id, action=AUDIT_JOURNAL_REPLAY, detail={"id": entry.id, "status": entry.status, "error_code": entry.error_code})
            finally:
                auth_conn.close()
            return 200, {"entry": journal.entry_view(entry)}

        status_code, data = await asyncio.to_thread(_execute)
        return JSONResponse(data, status_code=status_code, headers=_NO_STORE)

    return [
        Route(ADMIN_JOURNAL_API_PATH, journal_get, methods=["GET"]),
        Route(ADMIN_JOURNAL_API_PATH + "/{entry_id}", journal_entry_get, methods=["GET"]),
        Route(ADMIN_JOURNAL_API_PATH + "/{entry_id}/replay", journal_replay_post, methods=["POST"]),
    ]
