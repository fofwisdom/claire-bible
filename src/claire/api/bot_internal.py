"""Internal bot API over HMAC-signed Unix domain socket (RAUTHY_AUTH_CUTOVER_DESIGN.md T1)."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import BaseRoute, Mount, Route
from starlette.types import ASGIApp

from ..accounts import kb_access
from ..ops.graph_bundle import create_graph_bundle
from ..ops.support_bundle import DEFAULT_SUPPORT_BUNDLE_DAYS, create_support_bundle, validate_bundle_days
from ..store import accounts as accounts_store
from ..store import db as dbm
from ..store import kb_collab
from ..store.knowledge_base import KnowledgeBaseNotFound, get_kb_manager
from .federation_internal import AUDIENCE_BOT_API, SignedRequestMiddleware

__all__ = [
    "BOT_INTERNAL_PREFIX",
    "bot_service_key_path",
    "bot_socket_path",
    "create_internal_bot_app",
]

_log = logging.getLogger(__name__)

BOT_INTERNAL_PREFIX = "/internal/bot/v1"
_ALLOWED_CHANNELS = frozenset({"api", "telegram_command", "telegram_callback"})


class _SupportBundleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    account_id: int
    days: int = DEFAULT_SUPPORT_BUNDLE_DAYS
    target: str | None = None
    source_channel: str = "telegram_command"


class _GraphBundleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    account_id: int
    kb_id: int
    source_channel: str = "telegram_command"


def bot_socket_path(data_dir: str | Path) -> Path:
    """Return the path of the internal bot Unix socket."""
    return Path(data_dir) / "run" / "bot.sock"


def bot_service_key_path(data_dir: str | Path) -> Path:
    """Return the path of the HMAC key for the internal bot API."""
    return Path(data_dir) / "auth" / "bot_service.key"


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status, headers={"Cache-Control": "no-store"})


async def _http_error(_request: Request, exc: Exception) -> JSONResponse:
    status = exc.status_code if isinstance(exc, HTTPException) else 500
    code = {404: "not_found", 405: "method_not_allowed"}.get(status, "error")
    return _error(status, code)


async def _server_error(_request: Request, exc: Exception) -> JSONResponse:
    _log.error("internal bot handler failed: %s", type(exc).__name__)
    return _error(500, "internal_error")


def _normalize_channel(value: str) -> str:
    return value if value in _ALLOWED_CHANNELS else "telegram_command"


def _load_active_account(db_file: str | Path, account_id: int) -> tuple[accounts_store.Account | None, str]:
    """Return active account and server mode from the database, or ``(None, mode)``."""
    conn = dbm.connect_existing(db_file, readonly=True)
    try:
        store = accounts_store.AccountStore(conn)
        mode = store.server_mode()
        try:
            account = store.get(account_id)
        except accounts_store.AccountNotFound:
            return None, mode
        if account.status != "active":
            return None, mode
        return account, mode
    finally:
        conn.close()


def _check_graph_bundle_access(settings: Any, *, account: accounts_store.Account, single_mode: bool, kb_id: int) -> tuple[bool, int | None, int, str]:
    """Evaluate settings access for ``account`` on ``kb_id``. Returns ``(allowed, bundle_account_id, status_code, error_code)``."""
    try:
        kb = get_kb_manager(settings).get_kb(kb_id)
    except KnowledgeBaseNotFound:
        return False, None, 404, "not_found"

    membership: tuple[str, str] | None = None
    if kb.is_shared:
        conn = dbm.connect_existing(settings.db_file, readonly=True)
        try:
            row = kb_collab.get_membership(conn, kb.id, account.id)
        finally:
            conn.close()
        if row is not None:
            membership = (str(row["role"]), str(row["state"]))

    actor = kb_access.Actor(
        account_id=account.id,
        scope="owner",
        is_admin=(account.role == "admin"),
        membership=membership,
    )
    decision = kb_access.decide(
        is_personal=kb.is_personal,
        owner_account_id=kb.account_id,
        is_public=kb.is_public,
        capability="settings",
        actor=actor,
        single_mode=single_mode,
        archived=(kb.is_shared and kb.state == "archived"),
    )
    if decision == "not_found":
        return False, None, 404, "not_found"
    if decision == "forbidden":
        return False, None, 403, "forbidden"
    return True, (account.id if kb.is_shared else None), 200, ""


async def _parse_json_model[ModelT: BaseModel](request: Request, model_cls: type[ModelT]) -> tuple[ModelT | None, JSONResponse | None]:
    raw_body = await request.body()
    try:
        parsed = model_cls.model_validate_json(raw_body)
    except ValidationError:
        return None, _error(400, "invalid_request")
    return parsed, None


def _bot_internal_routes(settings: Any) -> list[BaseRoute]:
    async def support_bundle(request: Request) -> JSONResponse:
        req, err = await _parse_json_model(request, _SupportBundleRequest)
        if err is not None or req is None:
            return err or _error(400, "invalid_request")

        account, _ = await run_in_threadpool(_load_active_account, settings.db_file, req.account_id)
        if account is None or account.role != "admin":
            return _error(403, "forbidden")

        target = req.target.strip() if isinstance(req.target, str) else None
        if target == "":
            target = None
        max_ret = getattr(settings, "telemetry_retention_days", 30)
        try:
            validate_bundle_days(req.days, max_ret)
        except ValueError:
            return _error(400, "invalid_days")

        channel = _normalize_channel(req.source_channel)
        try:
            info = await run_in_threadpool(
                lambda: create_support_bundle(
                    settings,
                    days=req.days,
                    target=target,
                    request_context={"channel": channel},
                )
            )
        except ValueError:
            return _error(404, "target_not_found")
        return JSONResponse(info.to_dict())

    async def graph_bundle(request: Request) -> JSONResponse:
        req, err = await _parse_json_model(request, _GraphBundleRequest)
        if err is not None or req is None:
            return err or _error(400, "invalid_request")

        account, mode = await run_in_threadpool(_load_active_account, settings.db_file, req.account_id)
        if account is None:
            return _error(403, "forbidden")

        allowed, bundle_account, status, code = await run_in_threadpool(
            lambda: _check_graph_bundle_access(settings, account=account, single_mode=(mode == "single"), kb_id=req.kb_id)
        )
        if not allowed:
            return _error(status, code)

        channel = _normalize_channel(req.source_channel)
        try:
            info = await run_in_threadpool(
                lambda: create_graph_bundle(
                    settings,
                    kb_id=req.kb_id,
                    request_context={"channel": channel},
                    account_id=bundle_account,
                )
            )
        except FileNotFoundError:
            return _error(404, "not_found")
        except ValueError:
            return _error(400, "invalid_request")
        return JSONResponse(info.to_dict())

    return [
        Route("/support/bundle", support_bundle, methods=["POST"]),
        Route("/support/graph-bundle", graph_bundle, methods=["POST"]),
    ]


def create_internal_bot_app(settings: Any, *, now: Callable[[], float] = time.time) -> ASGIApp:
    """Create the ASGI sub-application for the internal bot Unix socket."""
    starlette_app = Starlette(
        routes=[Mount(BOT_INTERNAL_PREFIX, routes=_bot_internal_routes(settings))],
        exception_handlers={HTTPException: _http_error, Exception: _server_error},
    )
    return SignedRequestMiddleware(starlette_app, bot_service_key_path(settings.data_dir), audience=AUDIENCE_BOT_API, now=now)
