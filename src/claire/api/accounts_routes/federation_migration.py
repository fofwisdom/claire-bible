"""Owner HTTP routes for FEP-ef61 portable identity, export/import, and Move migration."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ...federation import portable
from ...federation.portable_migration import (
    PortableMigrationError,
    export_portable_bundle,
    import_portable_bundle,
    import_raw_portable_identity,
    initiate_move,
    portable_state_view,
    unlock_moved_account,
    update_portable_settings,
)
from ...store import accounts as accounts_store
from ...store.secrets import get_secret_service
from ..principal import request_principal
from ..security import read_json_body
from .common import AccountsContext, json_error, not_found, open_auth_db, open_client_db, open_db, require_recent_auth, same_origin

__all__ = ["PORTABLE_API_PATH", "routes"]

PORTABLE_API_PATH = "/api/account/federation/portable"
_NO_STORE = {"Cache-Control": "no-store"}


def routes(ctx: AccountsContext) -> list[Route]:
    origin = ctx.config.public_origin.rstrip("/")

    def _owner_account_id(request: Request) -> int | None:
        principal = request_principal(request)
        return principal.account_id if principal.scope == "owner" and principal.account_id is not None else None

    def _step_up_denied(request: Request) -> Response | None:
        principal = request_principal(request)
        if principal.scope != "owner" or principal.account_id is None:
            return not_found()
        if not same_origin(request):
            return json_error(403, "forbidden")
        return require_recent_auth(principal)

    def _secret_service():
        assert ctx.data_dir is not None
        return get_secret_service(ctx.data_dir / "auth" / "master.key")

    async def portable_get(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()

        def _fetch() -> dict[str, Any]:
            conn = open_db(ctx)
            try:
                account = accounts_store.AccountStore(conn).get(account_id)
                if account.status != "active" or not account.username:
                    raise PortableMigrationError(400, "not_actor")
                ensured = portable.ensure_account_portable_identity(conn, account, data_dir=ctx.data_dir, origin=origin, now=time.time())
                return portable_state_view(ensured, origin=origin)
            except accounts_store.AccountNotFound as exc:
                raise PortableMigrationError(400, "not_actor") from exc
            finally:
                conn.close()

        try:
            payload = await asyncio.to_thread(_fetch)
        except PortableMigrationError as exc:
            return json_error(exc.status_code, exc.code)
        return JSONResponse(payload, headers=_NO_STORE)

    async def portable_patch(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        if not same_origin(request):
            return json_error(403, "forbidden")
        body = await read_json_body(request)
        if not body or set(body) - {"gateways", "aliases"}:
            return json_error(400, "invalid_request", fields=["gateways", "aliases"])

        def _execute() -> dict[str, Any]:
            conn = open_db(ctx)
            try:
                updated = update_portable_settings(
                    conn,
                    account_id=account_id,
                    origin=origin,
                    data_dir=ctx.data_dir,
                    gateways=body.get("gateways"),
                    aliases=body.get("aliases"),
                    now=time.time(),
                )
                return portable_state_view(updated, origin=origin)
            finally:
                conn.close()

        try:
            payload = await asyncio.to_thread(_execute)
        except PortableMigrationError as exc:
            return json_error(exc.status_code, exc.code)
        return JSONResponse(payload, headers=_NO_STORE)

    async def portable_export_post(request: Request) -> Response:
        denied = _step_up_denied(request)
        if denied is not None:
            return denied
        account_id = _owner_account_id(request)
        assert account_id is not None
        body = await read_json_body(request)
        if not body or set(body) - {"passphrase", "include_media"} or "passphrase" not in body:
            return json_error(400, "invalid_request", fields=["passphrase", "include_media"])
        include_media = body.get("include_media", True)
        if not isinstance(include_media, bool):
            return json_error(400, "invalid_request", fields=["include_media"])

        def _execute() -> dict[str, Any]:
            conn = open_db(ctx)
            auth = open_auth_db(ctx)
            client = open_client_db(ctx) if ctx.client_db_file.is_file() else None
            try:
                return export_portable_bundle(
                    conn,
                    auth,
                    client,
                    account_id=account_id,
                    origin=origin,
                    data_dir=ctx.data_dir,
                    secret_service=_secret_service(),
                    passphrase=body["passphrase"],
                    include_media=include_media,
                    now=time.time(),
                )
            finally:
                if client is not None:
                    client.close()
                auth.close()
                conn.close()

        try:
            bundle = await asyncio.to_thread(_execute)
        except PortableMigrationError as exc:
            return json_error(exc.status_code, exc.code)
        return JSONResponse(bundle, headers=_NO_STORE)

    async def portable_import_post(request: Request) -> Response:
        denied = _step_up_denied(request)
        if denied is not None:
            return denied
        account_id = _owner_account_id(request)
        assert account_id is not None
        body = await read_json_body(request)
        if not body:
            return json_error(400, "invalid_request")
        mode = body.get("mode")
        if mode is None:
            if "bundle" in body:
                mode = "bundle"
            elif "private_key" in body:
                mode = "raw"
        if mode == "bundle":
            if set(body) - {"mode", "bundle", "passphrase"} or "bundle" not in body or "passphrase" not in body:
                return json_error(400, "invalid_request", fields=["bundle", "passphrase"])
        elif mode == "raw":
            allowed_raw = {"mode", "portable_did", "private_key", "actor_path", "previous_gateways", "previous_actor_iri"}
            if set(body) - allowed_raw or not {"portable_did", "private_key", "actor_path"} <= set(body):
                return json_error(400, "invalid_request", fields=["portable_did", "private_key", "actor_path"])
        else:
            return json_error(400, "invalid_request", fields=["mode"])

        def _execute() -> dict[str, Any]:
            conn = open_db(ctx)
            auth = open_auth_db(ctx)
            client = open_client_db(ctx) if ctx.client_db_file.is_file() else None
            try:
                when = time.time()
                if mode == "bundle":
                    updated, counts = import_portable_bundle(
                        conn,
                        auth,
                        client,
                        account_id=account_id,
                        origin=origin,
                        data_dir=ctx.data_dir,
                        secret_service=_secret_service(),
                        bundle=body["bundle"],
                        passphrase=body["passphrase"],
                        now=when,
                    )
                else:
                    updated, counts = import_raw_portable_identity(
                        conn,
                        auth,
                        account_id=account_id,
                        origin=origin,
                        secret_service=_secret_service(),
                        portable_did=body["portable_did"],
                        private_key=body["private_key"],
                        actor_path=body["actor_path"],
                        previous_gateways=body.get("previous_gateways"),
                        previous_actor_iri=body.get("previous_actor_iri"),
                        now=when,
                    )
                return {"portable": portable_state_view(updated, origin=origin), "imported": counts}
            finally:
                if client is not None:
                    client.close()
                auth.close()
                conn.close()

        try:
            payload = await asyncio.to_thread(_execute)
        except PortableMigrationError as exc:
            return json_error(exc.status_code, exc.code)
        return JSONResponse(payload, headers=_NO_STORE)

    async def portable_move_post(request: Request) -> Response:
        denied = _step_up_denied(request)
        if denied is not None:
            return denied
        account_id = _owner_account_id(request)
        assert account_id is not None
        body = await read_json_body(request)
        if not body or set(body) - {"target_actor_iri", "lock_after_move"} or "target_actor_iri" not in body:
            return json_error(400, "invalid_request", fields=["target_actor_iri", "lock_after_move"])
        lock_after_move = body.get("lock_after_move", True)
        if not isinstance(lock_after_move, bool):
            return json_error(400, "invalid_request", fields=["lock_after_move"])

        def _execute() -> dict[str, Any]:
            conn = open_db(ctx)
            try:
                updated = initiate_move(
                    conn,
                    account_id=account_id,
                    origin=origin,
                    data_dir=ctx.data_dir,
                    target_actor_iri=body["target_actor_iri"],
                    lock_after_move=lock_after_move,
                    now=time.time(),
                )
                return {"portable": portable_state_view(updated, origin=origin), "queued": True}
            finally:
                conn.close()

        try:
            payload = await asyncio.to_thread(_execute)
        except PortableMigrationError as exc:
            return json_error(exc.status_code, exc.code)
        return JSONResponse(payload, headers=_NO_STORE)

    async def portable_unlock_post(request: Request) -> Response:
        denied = _step_up_denied(request)
        if denied is not None:
            return denied
        account_id = _owner_account_id(request)
        assert account_id is not None

        def _execute() -> dict[str, Any]:
            conn = open_db(ctx)
            try:
                updated = unlock_moved_account(conn, account_id=account_id, now=time.time())
                return {"portable": portable_state_view(updated, origin=origin), "unlocked": True}
            finally:
                conn.close()

        try:
            payload = await asyncio.to_thread(_execute)
        except PortableMigrationError as exc:
            return json_error(exc.status_code, exc.code)
        return JSONResponse(payload, headers=_NO_STORE)

    return [
        Route(PORTABLE_API_PATH, portable_get, methods=["GET"]),
        Route(PORTABLE_API_PATH, portable_patch, methods=["PATCH"]),
        Route(f"{PORTABLE_API_PATH}/export", portable_export_post, methods=["POST"]),
        Route(f"{PORTABLE_API_PATH}/import", portable_import_post, methods=["POST"]),
        Route(f"{PORTABLE_API_PATH}/move", portable_move_post, methods=["POST"]),
        Route(f"{PORTABLE_API_PATH}/unlock", portable_unlock_post, methods=["POST"]),
    ]
