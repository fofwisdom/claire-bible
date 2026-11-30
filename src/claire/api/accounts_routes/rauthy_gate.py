"""JIT Rauthy admin gate routes and session-bound `edge` verification."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ...accounts import rauthy_ops
from ...store import accounts as accounts_store
from ...store import auth_db
from ..principal import Principal, request_principal
from .common import (
    AccountsContext,
    cookie_session_token,
    forbidden,
    json_error,
    not_found,
    open_auth_db,
    open_db,
    require_recent_auth,
    same_origin,
)

log = logging.getLogger("claire.api.rauthy_gate")

GATE_STATUS_PATH = "/api/admin/rauthy-gate"
GATE_OPEN_PATH = "/api/admin/rauthy-gate/open"
GATE_CLOSE_PATH = "/api/admin/rauthy-gate/close"
GATE_ENTER_PATH = "/_claire_gate/enter"
GATE_CHECK_PATH = "/_claire_gate/check"

GATE_COOKIE_HOST = "__Host-claire_rauthy_gate"
GATE_COOKIE_DEV = "claire_rauthy_gate"

RAUTHY_GATE_SWEEP_START_DELAY_SECONDS = 60.0
RAUTHY_GATE_SWEEP_INTERVAL_SECONDS = 60.0

_ENTER_HEADERS = {
    "Location": "/auth/v1/admin",
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow",
}


def gate_cookie_name(secure_cookie: bool) -> str:
    """Return the `auth.<domain>` gate cookie name matching HTTPS or dev HTTP transport."""
    return GATE_COOKIE_HOST if secure_cookie else GATE_COOKIE_DEV


def _is_admin(principal: Principal) -> bool:
    return principal.server_role == "admin" and principal.scope == "owner" and principal.account_id is not None


def _session_is_active_admin(
    conn: sqlite3.Connection,
    *,
    account_id: int,
    session_nonce: str,
    now: float,
) -> bool:
    row = conn.execute(
        """
        SELECT 1
        FROM auth_sessions s
        JOIN accounts a ON a.id = s.account_id
        WHERE s.nonce = ?
          AND s.account_id = ?
          AND s.approved = 1
          AND s.scope = 'owner'
          AND s.expires_at >= ?
          AND (s.max_expires_at IS NULL OR s.max_expires_at >= ?)
          AND a.role = 'admin'
          AND a.status = 'active'
        LIMIT 1
        """,
        (session_nonce, int(account_id), now, now),
    ).fetchone()
    return row is not None


def _best_effort_reconcile(data_dir: Path, auth_conn: sqlite3.Connection, *, now: float | None = None) -> None:
    try:
        rauthy_ops.reconcile_expired_rauthy_admin_roles(data_dir=data_dir, auth_conn=auth_conn, now=now)
    except Exception as exc:  # noqa: BLE001
        log.warning("Rauthy JIT admin role reconciliation skipped: %s", type(exc).__name__)


def revoke_gates_for_session(ctx: AccountsContext, *, session_token: str) -> None:
    """Revoke any Rauthy admin gates bound to `session_token` and reconcile JIT roles."""
    data_dir = ctx.data_dir or ctx.auth_db_file.parent.parent
    conn = open_db(ctx)
    try:
        nonce = accounts_store.session_nonce(conn, session_token)
    finally:
        conn.close()
    if not nonce:
        return
    auth_conn = open_auth_db(ctx)
    try:
        revoked = auth_db.revoke_rauthy_admin_gates(auth_conn, session_nonce=nonce)
        if revoked:
            _best_effort_reconcile(data_dir, auth_conn)
    finally:
        auth_conn.close()


def _reconcile_once(data_dir: Path) -> int:
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
    try:
        return rauthy_ops.reconcile_expired_rauthy_admin_roles(data_dir=data_dir, auth_conn=auth_conn)
    finally:
        auth_conn.close()


async def run_rauthy_gate_reaper(settings: Any) -> None:
    """Periodically revoke Rauthy JIT `rauthy_admin` roles after gate expiry."""
    await asyncio.sleep(RAUTHY_GATE_SWEEP_START_DELAY_SECONDS)
    while True:
        try:
            data_dir = Path(settings.data_dir)
            if auth_db.auth_db_path(data_dir).is_file() and rauthy_ops.load_rauthy_ops_credentials(data_dir) is not None:
                await asyncio.to_thread(_reconcile_once, data_dir)
        except Exception as exc:  # noqa: BLE001
            log.warning("Rauthy admin gate reaper cycle failed: %s", type(exc).__name__)
        await asyncio.sleep(RAUTHY_GATE_SWEEP_INTERVAL_SECONDS)


def gate_status_payload(ctx: AccountsContext, *, account_id: int) -> dict[str, Any]:
    """Return Rauthy admin gate status for `/admin/idp` bootstrap and `GET /api/admin/rauthy-gate`."""
    data_dir = ctx.data_dir or ctx.auth_db_file.parent.parent
    public_base = rauthy_ops.resolve_rauthy_public_base_url(
        data_dir,
        oauth_issuer=ctx.config.oauth_issuer,
        environment=ctx.config.environment,
    )
    portal_host = (urlsplit(public_base).netloc or public_base) if public_base else ""
    ops_ready = rauthy_ops.load_rauthy_ops_credentials(data_dir) is not None
    now = time.time()
    auth_conn = open_auth_db(ctx)
    try:
        if ops_ready:
            _best_effort_reconcile(data_dir, auth_conn, now=now)
        linked = any(i.provider_id == rauthy_ops.DEFAULT_RAUTHY_PROVIDER_ID for i in auth_db.list_account_identities(auth_conn, account_id=account_id))
        active = auth_db.list_active_rauthy_admin_gates(auth_conn, account_id=account_id, now=now)
    finally:
        auth_conn.close()
    top = active[0] if active else None
    return {
        "available": bool(public_base and ops_ready),
        "linked": linked,
        "portal_host": portal_host,
        "admin_url": f"{public_base}/auth/v1/admin" if public_base else "",
        "open": top is not None,
        "expires_at": top.expires_at if top is not None else None,
        "ttl_seconds": int(auth_db.RAUTHY_ADMIN_GATE_TTL_SECONDS),
    }


def routes(ctx: AccountsContext) -> list[Route]:
    async def gate_status(request: Request) -> Response:
        principal = request_principal(request)
        if not _is_admin(principal) or principal.account_id is None:
            return not_found()
        payload = await asyncio.to_thread(gate_status_payload, ctx, account_id=principal.account_id)
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    async def gate_open(request: Request) -> Response:
        principal = request_principal(request)
        if not _is_admin(principal) or principal.account_id is None:
            return not_found()
        denied = require_recent_auth(principal)
        if denied is not None:
            return denied
        if not same_origin(request):
            return forbidden()
        session_token = cookie_session_token(request, secure_cookie=ctx.config.secure_cookie)
        if session_token is None:
            return json_error(403, "step_up_requires_session")
        account_id_val = principal.account_id
        data_dir = ctx.data_dir or ctx.auth_db_file.parent.parent

        def _open() -> tuple[int, dict[str, Any]]:
            public_base = rauthy_ops.resolve_rauthy_public_base_url(
                data_dir,
                oauth_issuer=ctx.config.oauth_issuer,
                environment=ctx.config.environment,
            )
            if not public_base:
                return 503, {"error": "rauthy_unavailable"}
            conn = open_db(ctx)
            try:
                nonce = accounts_store.session_nonce(conn, session_token)
            finally:
                conn.close()
            if not nonce:
                return 403, {"error": "step_up_requires_session"}

            auth_conn = open_auth_db(ctx)
            try:
                identities = [i for i in auth_db.list_account_identities(auth_conn, account_id=account_id_val) if i.provider_id == rauthy_ops.DEFAULT_RAUTHY_PROVIDER_ID]
                if not identities:
                    return 409, {"error": "identity_not_linked"}
                _best_effort_reconcile(data_dir, auth_conn)
                try:
                    rauthy_ops.set_rauthy_account_admin_role(
                        data_dir=data_dir,
                        auth_conn=auth_conn,
                        account_id=account_id_val,
                        grant=True,
                    )
                except rauthy_ops.RauthyOpsError as exc:
                    return (exc.status_code or 502), {"error": exc.code}
                rec, handoff_token = auth_db.create_rauthy_admin_gate(
                    auth_conn,
                    account_id=account_id_val,
                    session_nonce=nonce,
                    rauthy_sub=identities[0].sub,
                )
                auth_db.record_admin_audit(
                    auth_conn,
                    actor_account_id=account_id_val,
                    action="admin.rauthy_gate.open",
                    target_account_id=account_id_val,
                    detail={"gate_id": rec.id, "expires_at": rec.expires_at},
                )
                return 200, {
                    "ok": True,
                    "open": True,
                    "enter_url": f"{public_base}{GATE_ENTER_PATH}?token={handoff_token}",
                    "admin_url": f"{public_base}/auth/v1/admin",
                    "expires_at": rec.expires_at,
                    "ttl_seconds": int(auth_db.RAUTHY_ADMIN_GATE_TTL_SECONDS),
                    "portal_host": urlsplit(public_base).netloc or public_base,
                }
            finally:
                auth_conn.close()

        status_code, payload = await asyncio.to_thread(_open)
        if status_code >= 400:
            return json_error(status_code, str(payload.get("error") or "rauthy_error"))
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    async def gate_close(request: Request) -> Response:
        principal = request_principal(request)
        if not _is_admin(principal) or principal.account_id is None:
            return not_found()
        if not same_origin(request):
            return forbidden()
        account_id_val = principal.account_id
        data_dir = ctx.data_dir or ctx.auth_db_file.parent.parent

        def _close() -> dict[str, Any]:
            auth_conn = open_auth_db(ctx)
            try:
                revoked = auth_db.revoke_rauthy_admin_gates(auth_conn, account_id=account_id_val)
                jit_revoked = True
                try:
                    rauthy_ops.reconcile_expired_rauthy_admin_roles(data_dir=data_dir, auth_conn=auth_conn)
                except rauthy_ops.RauthyOpsError:
                    jit_revoked = False
                auth_db.record_admin_audit(
                    auth_conn,
                    actor_account_id=account_id_val,
                    action="admin.rauthy_gate.close",
                    target_account_id=account_id_val,
                    detail={"revoked_count": len(revoked), "jit_role_revoked": jit_revoked},
                )
                return {"ok": True, "open": False, "revoked": len(revoked), "jit_role_revoked": jit_revoked}
            finally:
                auth_conn.close()

        payload = await asyncio.to_thread(_close)
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    async def gate_enter(request: Request) -> Response:
        raw_token = str(request.query_params.get("token") or "").strip()
        if not raw_token:
            return not_found()
        data_dir = ctx.data_dir or ctx.auth_db_file.parent.parent

        def _redeem() -> tuple[auth_db.RauthyAdminGateRecord, str, float] | None:
            now = time.time()
            auth_conn = open_auth_db(ctx)
            try:
                redeemed = auth_db.redeem_rauthy_admin_gate_handoff(auth_conn, raw_handoff_token=raw_token, now=now)
                if redeemed is None:
                    return None
                rec, raw_gate = redeemed
                conn = open_db(ctx, readonly=True)
                try:
                    active = _session_is_active_admin(conn, account_id=rec.account_id, session_nonce=rec.session_nonce, now=now)
                finally:
                    conn.close()
                if not active:
                    auth_db.revoke_rauthy_admin_gates(auth_conn, session_nonce=rec.session_nonce, now=now)
                    _best_effort_reconcile(data_dir, auth_conn, now=now)
                    return None
                return rec, raw_gate, now
            finally:
                auth_conn.close()

        result = await asyncio.to_thread(_redeem)
        if result is None:
            return not_found()
        rec, raw_gate, now = result
        max_age = max(1, int(rec.expires_at - now))
        response = Response(status_code=303, headers=_ENTER_HEADERS)
        response.set_cookie(
            gate_cookie_name(ctx.config.secure_cookie),
            raw_gate,
            max_age=max_age,
            path="/",
            httponly=True,
            samesite="lax",
            secure=ctx.config.secure_cookie,
        )
        return response

    async def gate_check(request: Request) -> Response:
        cookie_name = gate_cookie_name(ctx.config.secure_cookie)
        raw_gate = str(request.cookies.get(cookie_name) or "").strip()
        data_dir = ctx.data_dir or ctx.auth_db_file.parent.parent

        def _verify() -> bool:
            now = time.time()
            auth_conn = open_auth_db(ctx)
            try:
                rec = auth_db.validate_rauthy_admin_gate(auth_conn, raw_gate_token=raw_gate, now=now) if raw_gate else None
                if rec is not None:
                    conn = open_db(ctx, readonly=True)
                    try:
                        active = _session_is_active_admin(conn, account_id=rec.account_id, session_nonce=rec.session_nonce, now=now)
                    finally:
                        conn.close()
                    if active:
                        return True
                    auth_db.revoke_rauthy_admin_gates(auth_conn, session_nonce=rec.session_nonce, now=now)
                if auth_db.list_gates_pending_role_revocation(auth_conn, now=now):
                    _best_effort_reconcile(data_dir, auth_conn, now=now)
                return False
            finally:
                auth_conn.close()

        ok = await asyncio.to_thread(_verify)
        if not ok:
            return Response(status_code=401, headers={"Cache-Control": "no-store"})
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    return [
        Route(GATE_STATUS_PATH, gate_status, methods=["GET"]),
        Route(GATE_OPEN_PATH, gate_open, methods=["POST"]),
        Route(GATE_CLOSE_PATH, gate_close, methods=["POST"]),
        Route(GATE_ENTER_PATH, gate_enter, methods=["GET"]),
        Route(GATE_CHECK_PATH, gate_check, methods=["GET"]),
    ]
