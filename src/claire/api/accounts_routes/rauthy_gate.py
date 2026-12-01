"""JIT Rauthy admin gate routes, session-bound `edge` verification, and the Rauthy password policy routes of `/admin/idp`."""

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
from ..oidc import OidcError
from . import idp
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
PASSWORD_POLICY_PATH = "/api/admin/rauthy-password-policy"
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


def password_policy_payload(ctx: AccountsContext) -> dict[str, Any]:
    """Return the Rauthy password policy state for the `/admin/idp` bootstrap and `GET /api/admin/rauthy-password-policy`. `recorded` is false when this server has no record of the policy that Rauthy has."""
    data_dir = ctx.data_dir or ctx.auth_db_file.parent.parent
    state = rauthy_ops.rauthy_password_policy_state(data_dir)
    return {
        "available": rauthy_ops.load_rauthy_ops_credentials(data_dir) is not None,
        "recorded": state["policy"] is not None,
        "policy": state["policy"],
        "default": state["default"],
        "ranges": state["ranges"],
    }


def reissue_enter_url(
    ctx: AccountsContext,
    auth_conn: sqlite3.Connection,
    *,
    session_token: str | None,
    account_id: int,
    gate_id: str,
    now: float | None = None,
) -> str | None:
    """The handoff URL on the Rauthy host for a gate after the `rauthy_gate` sign-in round trip, with a new one-time token. None when the browser session is not the active administrator session that opened the gate, or the gate is not open."""
    if not session_token:
        return None
    current_ts = time.time() if now is None else now
    data_dir = ctx.data_dir or ctx.auth_db_file.parent.parent
    public_base = rauthy_ops.resolve_rauthy_public_base_url(data_dir, oauth_issuer=ctx.config.oauth_issuer, environment=ctx.config.environment)
    if not public_base:
        return None
    conn = open_db(ctx, readonly=True)
    try:
        nonce = accounts_store.session_nonce(conn, session_token)
        if not nonce or not _session_is_active_admin(conn, account_id=account_id, session_nonce=nonce, now=current_ts):
            return None
    finally:
        conn.close()
    handoff_token = auth_db.reissue_rauthy_admin_gate_handoff(auth_conn, gate_id=gate_id, account_id=account_id, session_nonce=nonce, now=current_ts)
    if handoff_token is None:
        return None
    return f"{public_base}{GATE_ENTER_PATH}?token={handoff_token}"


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
        # Rauthy copies the roles of the user into its browser session only at a sign-in (measured with Rauthy 0.37.2). After the grant, the browser goes through one sign-in at Rauthy with the IdP entry of Rauthy (single sign-on, no password while the Rauthy session is valid), so that the admin console sees the new role.
        provider = await asyncio.to_thread(idp.find_provider, ctx, rauthy_ops.DEFAULT_RAUTHY_PROVIDER_ID, include_secrets=True)
        if provider is None or not provider.enabled or provider.type != "oidc":
            return json_error(503, "rauthy_idp_unavailable")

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
                # The callback of the sign-in round trip gives the handoff token of the gate (reissue_enter_url).
                rec, _handoff_token = auth_db.create_rauthy_admin_gate(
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
                    "gate_id": rec.id,
                    "session_nonce": nonce,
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
        gate_id = str(payload.pop("gate_id"))
        gate_nonce = str(payload.pop("session_nonce"))
        try:
            launch_url, cookie_key = await idp.begin_oidc_authorization(request, ctx, provider, purpose="rauthy_gate", account_id=account_id_val)
        except OidcError as exc:
            log.warning("Rauthy admin gate: the sign-in round trip could not start: %s", exc)

            def _undo() -> None:
                auth_conn = open_auth_db(ctx)
                try:
                    auth_db.revoke_rauthy_admin_gates(auth_conn, session_nonce=gate_nonce)
                    _best_effort_reconcile(data_dir, auth_conn)
                finally:
                    auth_conn.close()

            await asyncio.to_thread(_undo)
            return json_error(502, "idp_unavailable")
        payload["launch_url"] = launch_url
        resp = JSONResponse(payload, headers={"Cache-Control": "no-store"})
        idp.set_oidc_state_cookie(resp, ctx, cookie_key)
        idp.set_oidc_gate_cookie(resp, ctx, cookie_key, gate_id)
        return resp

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

    async def password_policy_get(request: Request) -> Response:
        principal = request_principal(request)
        if not _is_admin(principal) or principal.account_id is None:
            return not_found()
        payload = await asyncio.to_thread(password_policy_payload, ctx)
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    async def password_policy_put(request: Request) -> Response:
        principal = request_principal(request)
        if not _is_admin(principal) or principal.account_id is None:
            return not_found()
        denied = require_recent_auth(principal)
        if denied is not None:
            return denied
        if not same_origin(request):
            return forbidden()
        try:
            body = await request.json()
        except ValueError:
            return json_error(400, "invalid_json")
        account_id_val = principal.account_id
        data_dir = ctx.data_dir or ctx.auth_db_file.parent.parent

        def _save() -> tuple[int, dict[str, Any]]:
            try:
                policy = rauthy_ops.set_rauthy_password_policy(data_dir=data_dir, policy=body.get("policy") if isinstance(body, dict) else None)
            except rauthy_ops.RauthyOpsError as exc:
                if exc.code == "invalid_password_policy":
                    return 400, {"error": exc.code, "field": exc.field}
                log.warning("Rauthy password policy: the save failed: %s", exc)
                # Claire checks the ranges before the request, thus a refusal of Rauthy here is a fault of the upstream side, not of the input.
                return (503 if exc.code == "rauthy_unavailable" else 502), {"error": exc.code}
            auth_conn = open_auth_db(ctx)
            try:
                auth_db.record_admin_audit(auth_conn, actor_account_id=account_id_val, action="admin.rauthy_password_policy.update", target_account_id=None, detail={"policy": policy})
            finally:
                auth_conn.close()
            return 200, {"ok": True, **password_policy_payload(ctx)}

        status_code, payload = await asyncio.to_thread(_save)
        return JSONResponse(payload, status_code=status_code, headers={"Cache-Control": "no-store"})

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
        Route(PASSWORD_POLICY_PATH, password_policy_get, methods=["GET"]),
        Route(PASSWORD_POLICY_PATH, password_policy_put, methods=["PUT"]),
        Route(GATE_ENTER_PATH, gate_enter, methods=["GET"]),
        Route(GATE_CHECK_PATH, gate_check, methods=["GET"]),
    ]
