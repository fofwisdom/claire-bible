"""Moderation routes for inbound Flag reports, outbound Flag submissions, and per-account actor blocks."""

from __future__ import annotations

import asyncio
import json
import time
import unicodedata
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ...store import accounts as accounts_store
from ...store import auth_db
from ...store import federation as federation_store
from ...store import federation_blocks as blocks_store
from ...store import federation_client as client_store
from ...store import federation_reports as reports_store
from ..principal import Principal, request_principal
from ..security import read_json_body
from .admin import is_admin
from .common import AccountsContext, json_error, not_found, open_auth_db, open_client_db, open_db, require_recent_auth, same_origin
from .console_federation_panels import actor_state

__all__ = [
    "ACCOUNT_BLOCKS_API_PATH",
    "ADMIN_REPORTS_API_PATH",
    "AUDIT_REPORT_DISMISS",
    "AUDIT_REPORT_RESOLVE",
    "OUTBOUND_REPORTS_API_PATH",
    "routes",
]

ADMIN_REPORTS_API_PATH = "/api/admin/federation/reports"
ACCOUNT_BLOCKS_API_PATH = "/api/account/federation/blocks"
OUTBOUND_REPORTS_API_PATH = "/api/federation/reports"

AUDIT_REPORT_RESOLVE = "federation.report_resolve"
AUDIT_REPORT_DISMISS = "federation.report_dismiss"

_REPORTS_PAGE_SIZE = 50
_BLOCKS_PAGE_MAX = 100
_NOTE_MAX_LENGTH = 500
_OUTBOUND_CONTENT_MAX_LENGTH = 1000
_MAX_IRI_LENGTH = 2048
_OUTBOUND_OBJECTS_MAX = 16
_NO_STORE = {"Cache-Control": "no-store"}


def _clean_text(value: Any, max_length: int, *, allow_newlines: bool = False) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if len(text) > max_length:
        return None
    for ch in text:
        if allow_newlines and ch in ("\n", "\r"):
            continue
        if unicodedata.category(ch) in {"Cc", "Cf", "Zl", "Zp"}:
            return None
    return text


def _parse_digit_id(raw: str) -> int | None:
    return int(raw) if raw.isascii() and raw.isdigit() and raw[0] != "0" and len(raw) <= 18 else None


def _is_self_block(target: str, account: accounts_store.Account, origin: str, own_host: str | None) -> bool:
    try:
        request, actor_iri = blocks_store.canonical_block_target(target)
    except ValueError:
        return False
    if actor_iri is not None:
        return actor_iri.rstrip("/") == f"{origin.rstrip('/')}/ap/actors/{account.public_id}"
    if own_host is None:
        return False
    handle = request.lstrip("@")
    user_part, _, domain = handle.rpartition("@")
    return domain == own_host and account.username is not None and user_part.lower() == account.username.lower()


def _audit(ctx: AccountsContext, admin_id: int, action: str, detail: dict[str, Any]) -> None:
    auth_conn = open_auth_db(ctx)
    try:
        auth_db.record_admin_audit(auth_conn, actor_account_id=admin_id, action=action, detail=detail)
    finally:
        auth_conn.close()


def routes(ctx: AccountsContext) -> list[Route]:
    origin = ctx.config.public_origin.rstrip("/")
    own_host = federation_store.iri_host(ctx.config.public_origin)

    def _owner_account_id(request: Request) -> int | None:
        principal = request_principal(request)
        return principal.account_id if principal.scope == "owner" and principal.account_id is not None else None

    def _admin_change_denied(request: Request, principal: Principal) -> Response | None:
        if not is_admin(principal):
            return not_found()
        if not same_origin(request):
            return json_error(403, "forbidden")
        return require_recent_auth(principal)

    def _report_view(conn: Any, report: reports_store.FederationReport) -> dict[str, Any]:
        target_actor_handle: str | None = None
        prefix = f"{origin}/ap/actors/"
        if own_host is not None and report.target_actor_iri.startswith(prefix):
            raw_pid = report.target_actor_iri[len(prefix) :]
            pid = _parse_digit_id(raw_pid)
            if pid is not None:
                account = accounts_store.AccountStore(conn).find_by_public_id(pid)
                if account is not None:
                    target_actor_handle = f"@{account.username}@{own_host}"
        return {
            "id": str(report.id),
            "status": report.status,
            "reporter_actor_iri": report.reporter_actor_iri,
            "reporter_host": report.reporter_host,
            "target_actor_iri": report.target_actor_iri,
            "target_actor_handle": target_actor_handle,
            "object_iris": list(report.object_iris),
            "content": report.content,
            "created_at": report.created_at,
            "resolved_at": report.resolved_at,
            "resolution_note": report.resolution_note,
        }

    def _block_view(block: blocks_store.AccountBlock) -> dict[str, Any]:
        return {
            "id": str(block.id),
            "request": block.request,
            "actor_iri": block.actor_iri,
            "display_name": block.display_name,
            "created_at": block.created_at,
        }

    # --- Admin report queue (FN7b) -----------------------------------------

    async def admin_reports_get(request: Request) -> Response:
        if not is_admin(request_principal(request)):
            return not_found()
        params = request.query_params
        if not set(params.keys()) <= {"status", "domain", "cursor"} or any(len(params.getlist(key)) != 1 for key in params.keys()):
            return json_error(400, "invalid_request", fields=["status", "domain", "cursor"])
        status = params.get("status", "open")
        if status != "all" and status not in reports_store.REPORT_STATUSES:
            return json_error(400, "invalid_status", statuses=["all", *reports_store.REPORT_STATUSES])
        domain: str | None = None
        if "domain" in params and params["domain"]:
            try:
                domain = federation_store.normalize_domain(params["domain"])
            except ValueError:
                return json_error(400, "invalid_domain")
        cursor: int | None = None
        if "cursor" in params:
            cursor = _parse_digit_id(params["cursor"])
            if cursor is None:
                return json_error(400, "invalid_cursor")

        def _fetch() -> dict[str, Any]:
            conn = open_db(ctx)
            try:
                rows = reports_store.list_reports(conn, status=status, domain=domain, cursor=cursor, limit=_REPORTS_PAGE_SIZE + 1)
                has_more = len(rows) > _REPORTS_PAGE_SIZE
                page = rows[:_REPORTS_PAGE_SIZE]
                return {
                    "reports": [_report_view(conn, row) for row in page],
                    "counts": reports_store.count_reports(conn, domain=domain),
                    "status": status,
                    "next_cursor": str(page[-1].id) if has_more and page else None,
                }
            finally:
                conn.close()

        return JSONResponse(await asyncio.to_thread(_fetch), headers=_NO_STORE)

    async def _admin_report_decide(request: Request, *, decision: reports_store.ReportDecision, audit_action: str) -> Response:
        principal = request_principal(request)
        denied = _admin_change_denied(request, principal)
        if denied is not None:
            return denied
        assert principal.account_id is not None
        admin_id = principal.account_id
        report_id = _parse_digit_id(request.path_params["report_id"])
        if report_id is None:
            return json_error(404, "report_not_found")
        body = await read_json_body(request)
        if not set(body) <= {"note"}:
            return json_error(400, "invalid_request", fields=["note"])
        note_raw = body.get("note", "")
        note = _clean_text(note_raw, _NOTE_MAX_LENGTH, allow_newlines=True)
        if note is None:
            return json_error(400, "invalid_note")

        def _execute() -> tuple[int, dict[str, Any]]:
            conn = open_db(ctx)
            try:
                report, changed = reports_store.decide_report(conn, report_id, status=decision, by=admin_id, note=note, now=time.time())
                if report is None:
                    return 404, {"error": "report_not_found"}
                if not changed:
                    return 409, {"error": "report_already_closed"}
                conn.commit()
                view = _report_view(conn, report)
            finally:
                conn.close()
            _audit(ctx, admin_id, audit_action, {"report_id": report_id, "reporter_host": view["reporter_host"], "status": decision})
            return 200, {"report": view}

        status_code, payload = await asyncio.to_thread(_execute)
        return JSONResponse(payload, status_code=status_code, headers=_NO_STORE)

    async def admin_report_resolve(request: Request) -> Response:
        return await _admin_report_decide(request, decision="resolved", audit_action=AUDIT_REPORT_RESOLVE)

    async def admin_report_dismiss(request: Request) -> Response:
        return await _admin_report_decide(request, decision="dismissed", audit_action=AUDIT_REPORT_DISMISS)

    # --- Per-account blocks (FN7b) -----------------------------------------

    async def account_blocks_get(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        raw_max = request.query_params.get("max_id")
        raw_limit = request.query_params.get("limit", "40")
        if (raw_max is not None and _parse_digit_id(raw_max) is None) or not (raw_limit.isascii() and raw_limit.isdigit() and 1 <= int(raw_limit) <= _BLOCKS_PAGE_MAX):
            return json_error(400, "invalid_request")
        limit = int(raw_limit)

        def _fetch() -> dict[str, Any]:
            client = open_client_db(ctx)
            try:
                rows = blocks_store.list_blocks(client, account_id, limit=limit, max_id=None if raw_max is None else int(raw_max))
                total = blocks_store.count_blocks(client, account_id)
            finally:
                client.close()
            return {"total": total, "items": [_block_view(b) for b in rows], "next_max_id": str(rows[-1].id) if len(rows) == limit else None}

        return JSONResponse(await asyncio.to_thread(_fetch), headers=_NO_STORE)

    async def account_blocks_post(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        body = await read_json_body(request)
        target = body.get("target")
        if set(body) != {"target"} or not isinstance(target, str) or not target.strip() or len(target) > _MAX_IRI_LENGTH:
            return json_error(400, "invalid_request", fields=["target"])
        host = federation_store.address_host(target)
        if host is None:
            return json_error(400, "invalid_target")

        def _execute() -> tuple[int, dict[str, Any]] | None:
            conn = open_db(ctx)
            try:
                try:
                    account = accounts_store.AccountStore(conn).get(account_id)
                except accounts_store.AccountNotFound:
                    return None
                if _is_self_block(target, account, origin, own_host):
                    return 400, {"error": "self_block"}
                if federation_store.blocking_domain(conn, host) is not None:
                    return 400, {"error": "blocked_domain"}
                active = actor_state(account) == "active"
            finally:
                conn.close()
            now = time.time()
            client = open_client_db(ctx)
            removed_follower = False
            try:
                block, created = blocks_store.add_block(client, account_id=account_id, target=target, now=now)
                if created:
                    if block.actor_iri is not None:
                        blocks_store.cleanup_blocked_following(client, account_id=account_id, actor_iri=block.actor_iri, now=now, enqueue_undo=active)
                    if active:
                        client_store.add_client_task(client, account_id=account_id, kind="block", target_iri=block.actor_iri or block.request, ref_id=block.id, now=now)
                client.commit()
            except ValueError:
                return 400, {"error": "invalid_target"}
            finally:
                client.close()
            if created and block.actor_iri is not None:
                writer = open_db(ctx)
                try:
                    removed_follower = federation_store.remove_follower(writer, account_id, block.actor_iri)
                    writer.commit()
                finally:
                    writer.close()
                if removed_follower and active:
                    client = open_client_db(ctx)
                    try:
                        client_store.add_client_task(client, account_id=account_id, kind="reject_follow", target_iri=block.actor_iri, ref_id=None, now=now)
                        client.commit()
                    finally:
                        client.close()
            return (202 if created else 200), {"block": _block_view(block), "created": created}

        result = await asyncio.to_thread(_execute)
        if result is None:
            return not_found()
        return JSONResponse(result[1], status_code=result[0], headers=_NO_STORE)

    async def account_blocks_delete(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        block_id = _parse_digit_id(request.path_params["block_id"])
        if block_id is None:
            return json_error(404, "block_not_found")

        def _execute() -> bool:
            conn = open_db(ctx)
            try:
                account = accounts_store.AccountStore(conn).get(account_id)
                active = actor_state(account) == "active"
            except accounts_store.AccountNotFound:
                active = False
            finally:
                conn.close()
            client = open_client_db(ctx)
            try:
                removed = blocks_store.remove_block(client, account_id, block_id)
                if removed is None:
                    return False
                if active and removed.actor_iri is not None:
                    client_store.add_client_task(client, account_id=account_id, kind="unblock", target_iri=removed.actor_iri, ref_id=removed.id, now=time.time())
                client.commit()
                return True
            finally:
                client.close()

        if not await asyncio.to_thread(_execute):
            return json_error(404, "block_not_found")
        return JSONResponse({"removed": True}, headers=_NO_STORE)

    # --- Outbound moderation reports (FN7b) --------------------------------

    async def outbound_reports_post(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        body = await read_json_body(request)
        if not set(body) <= {"target", "object_iris", "content"} or "target" not in body:
            return json_error(400, "invalid_request", fields=["target", "object_iris", "content"])
        target = body.get("target")
        if not isinstance(target, str) or not target.strip() or len(target) > _MAX_IRI_LENGTH:
            return json_error(400, "invalid_request", fields=["target"])
        target = target.strip()
        target_host = federation_store.address_host(target)
        if target_host is None:
            return json_error(400, "invalid_target")
        if own_host is not None and target_host == own_host:
            return json_error(400, "own_domain")

        raw_objects = body.get("object_iris", [])
        if not isinstance(raw_objects, list) or len(raw_objects) > _OUTBOUND_OBJECTS_MAX:
            return json_error(400, "invalid_request", fields=["object_iris"])
        cleaned_objects: list[str] = []
        for item in raw_objects:
            if not isinstance(item, str) or not item.strip() or len(item) > _MAX_IRI_LENGTH:
                return json_error(400, "invalid_request", fields=["object_iris"])
            iri = item.strip()
            if not iri.lower().startswith(("http://", "https://")) or federation_store.iri_host(iri) is None:
                return json_error(400, "invalid_request", fields=["object_iris"])
            if iri not in cleaned_objects:
                cleaned_objects.append(iri)

        raw_content = body.get("content")
        cleaned_content: str | None = None
        if raw_content is not None:
            cleaned_content = _clean_text(raw_content, _OUTBOUND_CONTENT_MAX_LENGTH, allow_newlines=True)
            if cleaned_content is None:
                return json_error(400, "invalid_content")
            if not cleaned_content:
                cleaned_content = None

        def _execute() -> tuple[int, dict[str, Any]] | None:
            conn = open_db(ctx)
            try:
                try:
                    account = accounts_store.AccountStore(conn).get(account_id)
                except accounts_store.AccountNotFound:
                    return None
                if actor_state(account) != "active":
                    return 409, {"error": "not_actor"}
                if federation_store.blocking_domain(conn, target_host) is not None:
                    return 400, {"error": "blocked_domain"}
            finally:
                conn.close()
            payload = json.dumps({"object_iris": cleaned_objects, "content": cleaned_content}, ensure_ascii=False)
            client = open_client_db(ctx)
            try:
                task_id = client_store.add_client_task(client, account_id=account_id, kind="flag", target_iri=target, ref_id=None, now=time.time(), payload_json=payload)
                client.commit()
            finally:
                client.close()
            return 202, {"report": {"id": str(task_id), "target": target, "object_iris": cleaned_objects, "status": "queued"}}

        result = await asyncio.to_thread(_execute)
        if result is None:
            return not_found()
        return JSONResponse(result[1], status_code=result[0], headers=_NO_STORE)

    return [
        Route(ADMIN_REPORTS_API_PATH, admin_reports_get, methods=["GET"]),
        Route(ADMIN_REPORTS_API_PATH + "/{report_id}/resolve", admin_report_resolve, methods=["POST"]),
        Route(ADMIN_REPORTS_API_PATH + "/{report_id}/dismiss", admin_report_dismiss, methods=["POST"]),
        Route(ACCOUNT_BLOCKS_API_PATH, account_blocks_get, methods=["GET"]),
        Route(ACCOUNT_BLOCKS_API_PATH, account_blocks_post, methods=["POST"]),
        Route(ACCOUNT_BLOCKS_API_PATH + "/{block_id}", account_blocks_delete, methods=["DELETE"]),
        Route(OUTBOUND_REPORTS_API_PATH, outbound_reports_post, methods=["POST"]),
    ]
