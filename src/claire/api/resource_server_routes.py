"""Resource Server `/api/me/mcp/clients` management routes for Issue #1738 mitigation."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ..store import authorized_mcp_clients
from ..store import db as dbm
from .accounts_routes.common import require_recent_auth, same_origin
from .principal import request_principal
from .security import WebRuntimeConfig


async def handle_protected_resource_metadata(request: Request) -> Response:
    """Return RFC 9728 OAuth 2.0 Protected Resource Metadata for `GET` / `HEAD /.well-known/oauth-protected-resource`."""
    config: WebRuntimeConfig = request.app.state.runtime_config
    origin = config.public_origin.rstrip("/")
    auth_servers = [config.oauth_issuer] if config.oauth_issuer else []
    payload = {
        "resource": f"{origin}/mcp",
        "authorization_servers": auth_servers,
        "scopes_supported": ["readonly", "write"],
        "bearer_methods_supported": ["header"],
    }
    return JSONResponse(
        payload,
        headers={"Cache-Control": "public, max-age=3600"},
    )


async def _parse_params(request: Request) -> dict[str, Any]:
    """Parse JSON or form parameters from POST/DELETE requests without failing on empty bodies."""
    ctype = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    raw = await request.body()
    if not raw:
        return {}
    if ctype == "application/json":
        try:
            loaded = json.loads(raw.decode("utf-8"))
            return loaded if isinstance(loaded, dict) else {}
        except Exception:
            return {}
    if ctype == "application/x-www-form-urlencoded":
        parsed = parse_qs(raw.decode("utf-8"), keep_blank_values=False)
        return {k: (v[0] if len(v) == 1 else v) for k, v in parsed.items()}
    return {}


async def handle_list_mcp_clients(request: Request) -> Response:
    """GET / HEAD /api/me/mcp/clients: list registered external MCP clients for the caller account."""
    config: WebRuntimeConfig = request.app.state.runtime_config
    principal = request_principal(request)
    if principal.account_id is None:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    conn = dbm.connect_existing(config.db_file, readonly=True)
    try:
        clients = authorized_mcp_clients.list_clients(conn, principal.account_id)
    finally:
        conn.close()
    return JSONResponse(
        {"clients": [c.to_dict() for c in clients]},
        headers={"Cache-Control": "no-store", "Vary": "Authorization, Cookie"},
    )


async def handle_approve_mcp_client(request: Request) -> Response:
    """POST /api/me/mcp/clients/approve: approve write scope for one registered MCP client after recent sign-in."""
    config: WebRuntimeConfig = request.app.state.runtime_config
    principal = request_principal(request)
    if principal.account_id is None:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    if principal.channel == "cookie" and not same_origin(request):
        return JSONResponse({"error": "access_denied", "error_description": "Cross-origin request rejected"}, status_code=403)
    step_up_err = require_recent_auth(principal)
    if step_up_err is not None:
        return step_up_err

    params = await _parse_params(request)
    client_id = str(params.get("client_id") or request.query_params.get("client_id") or "").strip()
    if not client_id:
        return JSONResponse({"error": "invalid_request", "error_description": "Specify client_id"}, status_code=400)

    conn = dbm.connect_existing(config.db_file)
    try:
        updated = authorized_mcp_clients.approve_client_write(conn, principal.account_id, client_id)
    finally:
        conn.close()
    if updated is None:
        return JSONResponse({"error": "client_not_found", "error_description": "MCP client not found"}, status_code=404)
    return JSONResponse(
        {"ok": True, "client": updated.to_dict()},
        headers={"Cache-Control": "no-store", "Vary": "Authorization, Cookie"},
    )


async def handle_revoke_mcp_clients(request: Request) -> Response:
    """POST / DELETE /api/me/mcp/clients: revoke one registered MCP client or all clients immediately."""
    config: WebRuntimeConfig = request.app.state.runtime_config
    principal = request_principal(request)
    if principal.account_id is None:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    if principal.channel == "cookie" and not same_origin(request):
        return JSONResponse({"error": "access_denied", "error_description": "Cross-origin request rejected"}, status_code=403)

    params = await _parse_params(request)
    client_id = str(params.get("client_id") or request.query_params.get("client_id") or "").strip() or None
    raw_all = params.get("revoke_all")
    revoke_all = (
        (raw_all is True or (isinstance(raw_all, str) and raw_all.strip().lower() in ("1", "true", "yes")))
        or request.query_params.get("all", "").strip().lower() in ("1", "true")
    )
    if client_id is None and not revoke_all:
        return JSONResponse({"error": "invalid_request", "error_description": "Specify client_id or revoke_all"}, status_code=400)

    conn = dbm.connect_existing(config.db_file)
    try:
        if revoke_all:
            revoked = authorized_mcp_clients.revoke_all_clients(conn, principal.account_id)
        else:
            assert client_id is not None
            revoked = 1 if authorized_mcp_clients.revoke_client(conn, principal.account_id, client_id) else 0
    finally:
        conn.close()
    return JSONResponse(
        {"ok": True, "revoked": revoked},
        headers={"Cache-Control": "no-store", "Vary": "Authorization, Cookie"},
    )
