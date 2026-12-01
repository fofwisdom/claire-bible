"""`/api/v1/kbs/{kb}/alias-correction/*`: the cases of one knowledge base for its editors (ALIAS_CORRECTION_DESIGN.md Sections 11.4 and 12.2).

The capability is ``maintain``: in a shared knowledge base its collaborators, its moderators, and the server administrator; in a personal knowledge base its owner (``personal_capability``). The actions are in ``claire.extract.alias_correction``; this module only reads the request, checks that the case or the action belongs to the knowledge base of the path, and gives the case view.
"""

from __future__ import annotations

import asyncio
import sqlite3
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse

from ...extract import alias_correction as ac
from ...store import alias_correction as store
from ...store import db as dbm
from .. import alias_correction_view as view
from ._context import V1Context, enforce_v1_auth_policy, kb_number_str, read_v1_json, resolve_kb
from .errors import V1Error, not_found_error, v1_endpoint
from .schemas import AliasCorrectionCaseListResponse, AliasCorrectionResultResponse, AliasCorrectionVerdictRequest

CASES_LIMIT_MAX = 200
# The error codes of ``AliasCorrectionError`` that are a fault of the request (400); a not found code gives 404; each other code is a conflict with the state (409).
_BAD_REQUEST_CODES = frozenset({"unknown_action", "target_required", "target_is_holder", "action_needs_absent_alias"})
_NOT_FOUND_CODES = frozenset({"case_not_found", "action_not_found"})


def _action_error(exc: ac.AliasCorrectionError) -> V1Error:
    if exc.code in _NOT_FOUND_CODES:
        return not_found_error(str(exc))
    return V1Error(400 if exc.code in _BAD_REQUEST_CODES else 409, exc.code, str(exc))


def _path_int(request: Request, name: str) -> int:
    raw = str(request.path_params.get(name) or "")
    if not raw.isascii() or not raw.isdigit():
        raise not_found_error("Not found")
    return int(raw)


def build_alias_correction_handlers(ctx: V1Context) -> dict[str, Any]:
    """Return the handlers of the alias correction routes by handler key."""

    def _kb_row(conn: sqlite3.Connection, number: str | None) -> view.KbRow:
        row = view.kb_by_number(conn, number or "")
        if row is None:
            raise not_found_error("Knowledge base not found")
        return row

    def _run(work: Any) -> Any:
        """Run one unit of work on a new connection; a busy database gives 409."""
        conn = dbm.connect_existing(ctx.settings.db_file)
        try:
            return work(conn)
        except ac.AliasCorrectionError as exc:
            raise _action_error(exc) from exc
        except sqlite3.OperationalError as exc:
            if dbm.is_sqlite_locked_error(exc):
                raise V1Error(409, "database_busy", "The database is busy. Try again later.") from exc
            raise
        finally:
            conn.close()

    @v1_endpoint
    async def list_cases(request: Request) -> JSONResponse:
        kb = resolve_kb(ctx, request, capability="maintain")
        principal = enforce_v1_auth_policy(request)
        q = request.query_params
        status = q.get("status") or None
        case_class = q.get("class") or None
        proposal = q.get("proposal") or None
        if case_class is not None and case_class not in store.CASE_CLASSES:
            raise V1Error(400, "invalid_request", "class is not a case class")
        if proposal is not None and proposal not in store.PROPOSALS:
            raise V1Error(400, "invalid_request", "proposal is not a proposal")
        raw_limit = q.get("limit", "50")
        if not raw_limit.isascii() or not raw_limit.isdigit() or not (1 <= int(raw_limit) <= CASES_LIMIT_MAX):
            raise V1Error(400, "invalid_request", f"limit must be from 1 to {CASES_LIMIT_MAX}")
        auto = q.get("auto") == "1"

        def _build(conn: sqlite3.Connection) -> AliasCorrectionCaseListResponse:
            row = _kb_row(conn, kb_number_str(kb))
            cases = view.case_list(conn, [row], viewer_account_id=principal.account_id, status=status, case_class=case_class, proposal=proposal, auto=auto, limit=int(raw_limit))
            return AliasCorrectionCaseListResponse(kb_number=row.number, cases=cases)

        payload = await asyncio.to_thread(_run, _build)
        return JSONResponse(payload.model_dump())

    @v1_endpoint
    async def verdict(request: Request) -> JSONResponse:
        kb = resolve_kb(ctx, request, capability="maintain")
        principal = enforce_v1_auth_policy(request)
        if principal.account_id is None:
            raise V1Error(401, "authentication_required", "Authentication required")
        account_id = int(principal.account_id)
        case_id = _path_int(request, "case_id")
        body = await read_v1_json(request, AliasCorrectionVerdictRequest)
        if body.verdict == "apply" and body.action is None:
            raise V1Error(400, "action_required", "A verdict apply needs an action: remove, move, exclude, or admit.")

        def _decide(conn: sqlite3.Connection) -> AliasCorrectionResultResponse:
            row = _kb_row(conn, kb_number_str(kb))
            case = store.get_case(conn, case_id)
            if case is None or int(case["kb_id"]) != kb.id:
                raise not_found_error("Case not found")
            result: dict[str, Any]
            if body.verdict == "apply":
                assert body.action is not None
                vstore, provider = ac.embedding_tools(ctx.settings, conn, kb.id)
                res = ac.apply_case(conn, case_id, action=body.action, target_entity_id=body.target_entity_id, actor=f"account:{account_id}", account_id=account_id, vstore=vstore, provider=provider)
                result = {"status": res.status, "action_id": res.action_id, "action": res.action, "verify_problems": res.verify_problems, "embedding_synced": res.embedding_synced}
            elif body.verdict == "reject":
                ac.reject_case(conn, case_id, account_id=account_id, note=body.note)
                result = {"status": "rejected"}
            else:
                # 보류 (unsure): no label, and the case stays open (Section 10.3).
                if not store.is_open_status(case["status"]):
                    raise V1Error(409, "case_closed", f"Case {case_id} has the status {case['status']!r}. Only an open case gets a verdict.")
                store.set_verdict(conn, case_id=case_id, account_id=account_id, verdict="unsure", note=body.note)
                conn.commit()
                result = {"status": case["status"]}
            current = store.get_case(conn, case_id)
            assert current is not None
            return AliasCorrectionResultResponse(case=view.case_view(conn, current, kb=row, viewer_account_id=account_id), result=result)

        payload = await asyncio.to_thread(_run, _decide)
        return JSONResponse(payload.model_dump())

    def _action_handler(kind: str) -> Any:
        @v1_endpoint
        async def handler(request: Request) -> JSONResponse:
            kb = resolve_kb(ctx, request, capability="maintain")
            principal = enforce_v1_auth_policy(request)
            if principal.account_id is None:
                raise V1Error(401, "authentication_required", "Authentication required")
            account_id = int(principal.account_id)
            action_id = _path_int(request, "action_id")

            def _do(conn: sqlite3.Connection) -> AliasCorrectionResultResponse:
                row = _kb_row(conn, kb_number_str(kb))
                action = store.get_action(conn, action_id)
                if action is None or int(action["kb_id"]) != kb.id:
                    raise not_found_error("Action not found")
                if kind == "rollback":
                    vstore, provider = ac.embedding_tools(ctx.settings, conn, kb.id)
                    rb = ac.rollback_action(conn, action_id, by=f"account:{account_id}", vstore=vstore, provider=provider)
                    result = {"status": "rolled_back", "action_id": rb.action_id, "restored": rb.restored, "reason": rb.reason, "kept_added": rb.kept_added, "embedding_synced": rb.embedding_synced}
                else:
                    ac.confirm_action(conn, action_id, account_id=account_id)
                    result = {"status": "confirmed", "action_id": action_id}
                case = store.get_case(conn, int(action["case_id"]))
                assert case is not None
                return AliasCorrectionResultResponse(case=view.case_view(conn, case, kb=row, viewer_account_id=account_id), result=result)

            payload = await asyncio.to_thread(_run, _do)
            return JSONResponse(payload.model_dump())

        return handler

    return {
        "list_alias_correction_cases": list_cases,
        "alias_correction_verdict": verdict,
        "alias_correction_rollback": _action_handler("rollback"),
        "alias_correction_confirm": _action_handler("confirm"),
    }
