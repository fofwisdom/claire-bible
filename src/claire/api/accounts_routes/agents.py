"""Account contributor search and LLM agent identity BFF routes (`/api/accounts/search`, `/api/me/agents*`)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pydantic import ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ...collaboration import cases
from ...core import ids
from ...store import auth_db, db as dbm
from ...store.secrets import get_secret_service
from .. import security
from ..principal import request_principal
from ..v1.cases import serialize_agent
from ..v1.schemas import CreateAgentRequest, UpdateAgentRequest
from .common import AccountsContext, json_error

_NO_STORE = {"Cache-Control": "no-store"}


def _origin_and_host(ctx: AccountsContext, request: Request) -> tuple[str, str]:
    origin = ctx.config.public_origin.rstrip("/") or str(request.base_url).rstrip("/")
    parsed = urlsplit(origin)
    host = (parsed.netloc or parsed.path or request.headers.get("host") or "localhost").strip().lower()
    return origin, host


def _agent_payload(agent: dict[str, Any]) -> dict[str, Any]:
    return serialize_agent(agent)


def _case_error_response(exc: cases.CaseServiceError) -> JSONResponse:
    extra = dict(exc.details) if exc.details else {}
    return json_error(exc.status, exc.code, message=exc.message, **extra)


async def _read_json(request: Request) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    try:
        raw = await security.read_json_body(request)
    except security.InvalidJSONBody as exc:
        return None, json_error(400, "invalid_json", message=str(exc))
    except security.LargePayloadBusy:
        return None, json_error(429, "server_busy")
    return raw, None


def _secret_service(ctx: AccountsContext) -> Any:
    if ctx.data_dir is not None:
        return get_secret_service(Path(ctx.data_dir) / "auth" / "master.key")
    return get_secret_service(ctx.auth_db_file.parent / "master.key")


def routes(ctx: AccountsContext) -> tuple[Route, ...]:
    """Build BFF routes for account search and owned agent identities."""

    async def search_accounts(request: Request) -> Response:
        principal = request_principal(request)
        if principal.is_anonymous or principal.account_id is None:
            return json_error(401, "authentication_required")
        q = request.query_params.get("q") if "q" in request.query_params else request.query_params.get("query", "")
        raw_limit = request.query_params.get("limit")
        limit = 20
        if raw_limit is not None and raw_limit.strip():
            text = raw_limit.strip()
            if not text.isascii() or not text.isdigit() or not 1 <= int(text) <= 50:
                return json_error(400, "invalid_limit", message="limit must be between 1 and 50")
            limit = int(text)

        def _fetch() -> list[dict[str, Any]]:
            conn = dbm.connect_existing(ctx.db_file, readonly=True)
            try:
                return cases.search_contributor_accounts(conn, query=q or "", limit=limit)
            finally:
                conn.close()

        rows = await asyncio.to_thread(_fetch)
        items = [
            {
                "account": str(r["account"]),
                "display_name": str(r["display_name"]),
                "username": None if r["username"] is None else str(r["username"]),
                "profile_public": bool(r["profile_public"]),
            }
            for r in rows
        ]
        return JSONResponse({"items": items, "total": len(items)}, headers=_NO_STORE)

    async def list_agents(request: Request) -> Response:
        principal = request_principal(request)
        if principal.is_anonymous or principal.account_id is None:
            return json_error(401, "authentication_required")
        raw_inc = request.query_params.get("include_revoked")
        include_revoked = True if raw_inc is None else raw_inc.strip().lower() not in ("0", "false", "no")
        origin, host = _origin_and_host(ctx, request)
        account_id = int(principal.account_id)

        def _fetch() -> list[dict[str, Any]]:
            conn = dbm.connect_existing(ctx.db_file, readonly=True)
            try:
                return [
                    _agent_payload(a)
                    for a in cases.list_agents(conn, owner_account_id=account_id, include_revoked=include_revoked, origin=origin, handle_host=host)
                ]
            finally:
                conn.close()

        items = await asyncio.to_thread(_fetch)
        return JSONResponse({"items": items, "total": len(items)}, headers=_NO_STORE)

    async def create_agent(request: Request) -> Response:
        principal = request_principal(request)
        if principal.is_anonymous or principal.account_id is None:
            return json_error(401, "authentication_required")
        if principal.scope != "owner":
            return json_error(403, "owner_scope_required")
        raw, err = await _read_json(request)
        if err is not None:
            return err
        assert raw is not None
        try:
            body = CreateAgentRequest.model_validate(raw)
        except ValidationError as exc:
            return json_error(422, "validation_error", details=exc.errors())

        origin, host = _origin_and_host(ctx, request)
        account_id = int(principal.account_id)
        perms = None if body.permissions is None else body.permissions.model_dump(exclude_none=True)

        def _create() -> dict[str, Any]:
            conn = dbm.connect_existing(ctx.db_file)
            auth_conn = auth_db.connect_auth_db(ctx.auth_db_file)
            try:
                created = cases.register_agent(
                    conn,
                    owner_account_id=account_id,
                    agent_slug=body.agent_slug,
                    display_name=body.display_name,
                    model_name=body.model_name,
                    client_kind=body.client_kind,
                    persona_summary=body.persona_summary,
                    persona_traits=body.persona_traits,
                    permissions=perms,
                    allowed_kb_numbers=body.allowed_kb_numbers,
                    auth_conn=auth_conn,
                    secret_service=_secret_service(ctx),
                    origin=origin,
                    handle_host=host,
                )
                conn.commit()
                auth_conn.commit()
                return _agent_payload(created)
            finally:
                auth_conn.close()
                conn.close()

        try:
            agent = await asyncio.to_thread(_create)
        except cases.CaseServiceError as exc:
            return _case_error_response(exc)
        return JSONResponse({"agent": agent}, status_code=201, headers=_NO_STORE)

    async def update_agent(request: Request) -> Response:
        principal = request_principal(request)
        if principal.is_anonymous or principal.account_id is None:
            return json_error(401, "authentication_required")
        if principal.scope != "owner":
            return json_error(403, "owner_scope_required")
        raw, err = await _read_json(request)
        if err is not None:
            return err
        assert raw is not None
        try:
            body = UpdateAgentRequest.model_validate(raw)
        except ValidationError as exc:
            return json_error(422, "validation_error", details=exc.errors())

        agent_ref = str(request.path_params.get("agent_id") or "").strip()
        origin, host = _origin_and_host(ctx, request)
        account_id = int(principal.account_id)
        fields = body.model_fields_set
        perms = None if body.permissions is None else body.permissions.model_dump(exclude_none=True)
        allowed_arg: Any = body.allowed_kb_numbers if "allowed_kb_numbers" in fields else cases.kb_cases._UNSET

        def _update() -> dict[str, Any]:
            conn = dbm.connect_existing(ctx.db_file)
            try:
                updated = cases.update_agent(
                    conn,
                    owner_account_id=account_id,
                    agent_ref=agent_ref,
                    display_name=body.display_name,
                    model_name=body.model_name,
                    client_kind=body.client_kind,
                    persona_summary=body.persona_summary,
                    persona_traits=body.persona_traits,
                    permissions=perms,
                    allowed_kb_numbers=allowed_arg,
                    status=body.status,
                    origin=origin,
                    handle_host=host,
                )
                conn.commit()
                return _agent_payload(updated)
            finally:
                conn.close()

        try:
            agent = await asyncio.to_thread(_update)
        except cases.CaseServiceError as exc:
            return _case_error_response(exc)
        return JSONResponse({"agent": agent}, headers=_NO_STORE)

    async def delete_agent(request: Request) -> Response:
        principal = request_principal(request)
        if principal.is_anonymous or principal.account_id is None:
            return json_error(401, "authentication_required")
        if principal.scope != "owner":
            return json_error(403, "owner_scope_required")
        agent_ref = str(request.path_params.get("agent_id") or "").strip()
        origin, host = _origin_and_host(ctx, request)
        account_id = int(principal.account_id)

        def _revoke() -> dict[str, Any]:
            conn = dbm.connect_existing(ctx.db_file)
            auth_conn = auth_db.connect_auth_db(ctx.auth_db_file)
            try:
                revoked = cases.revoke_agent(conn, owner_account_id=account_id, agent_ref=agent_ref, auth_conn=auth_conn, origin=origin, handle_host=host)
                conn.commit()
                auth_conn.commit()
                return _agent_payload(revoked)
            finally:
                auth_conn.close()
                conn.close()

        try:
            agent = await asyncio.to_thread(_revoke)
        except cases.CaseServiceError as exc:
            return _case_error_response(exc)
        return JSONResponse({"agent": agent}, headers=_NO_STORE)

    return (
        Route("/api/accounts/search", search_accounts, methods=["GET"]),
        Route("/api/me/agents", list_agents, methods=["GET"]),
        Route("/api/me/agents", create_agent, methods=["POST"]),
        Route("/api/me/agents/{agent_id}", update_agent, methods=["PATCH"]),
        Route("/api/me/agents/{agent_id}", delete_agent, methods=["DELETE"]),
    )
