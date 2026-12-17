"""Account profile (avatar, header, PropertyValue fields, indexable) and note media upload routes (FNU2c-1)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import secrets
import time
import unicodedata
from typing import Any, Literal

from starlette.datastructures import UploadFile
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ...federation import portable
from ...federation.media_daemon import (
    MediaDaemonUnavailable,
    MediaJobError,
    cleanup_staging,
    delete_job,
    get_job,
    infer_media_kind,
    media_daemon_config,
    submit_job,
    validate_av_upload_input,
)
from ...federation.media_images import ImageValidationError, blurhash_from_bytes, process_uploaded_image
from ...store import accounts as accounts_store
from ...store import federation_blocks as blocks_store
from ...store import federation_media_uploads as uploads_store
from ...store import federation_notes as notes_store
from ...store import federation_profile_media as profile_media_store
from ...store.media import MediaStoreError, get_media_store
from ..principal import request_principal
from ..security import read_json_body, resolve_optional_session_principal
from .common import AccountsContext, json_error, not_found, open_client_db, open_db, validate_display_name, validate_summary

__all__ = [
    "ACCOUNT_PROFILE_API_PATH",
    "FEDERATION_MEDIA_API_PATH",
    "PUBLIC_FEDERATION_MEDIA_PATH",
    "routes",
]

ACCOUNT_PROFILE_API_PATH = "/api/account/profile"
FEDERATION_MEDIA_API_PATH = "/api/federation/media"
PUBLIC_FEDERATION_MEDIA_PATH = "/media/federation"

_PROFILE_FIELDS_MAX = 4
_FIELD_NAME_MAX = 128
_FIELD_VALUE_MAX = 512
_ALT_TEXT_MAX = 1500
_NO_STORE = {"Cache-Control": "no-store"}
_PUBLIC_HEADERS = {
    "Cache-Control": "public, max-age=31536000, immutable",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "sandbox; default-src 'none'",
    "Cross-Origin-Resource-Policy": "cross-origin",
}
_PRIVATE_HEADERS = {
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "sandbox; default-src 'none'",
}


def _clean_text(value: Any, max_len: int, *, allow_empty: bool = False) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if (not text and not allow_empty) or len(text) > max_len:
        return None
    if any(unicodedata.category(ch) in {"Cc", "Cf", "Zl", "Zp"} for ch in text):
        return None
    return text


def _validate_profile_fields(raw: Any) -> tuple[list[dict[str, str]] | None, str | None]:
    if not isinstance(raw, list):
        return None, "invalid_fields"
    if len(raw) > _PROFILE_FIELDS_MAX:
        return None, "too_many_fields"
    cleaned: list[dict[str, str]] = []
    for entry in raw:
        if not isinstance(entry, dict) or not set(entry) <= {"name", "value"}:
            return None, "invalid_fields"
        name = _clean_text(entry.get("name"), _FIELD_NAME_MAX, allow_empty=False)
        value = _clean_text(entry.get("value"), _FIELD_VALUE_MAX, allow_empty=True)
        if name is None or value is None:
            return None, "invalid_fields"
        cleaned.append({"name": name, "value": value})
    return cleaned, None


def _parse_focal_point(raw: Any) -> tuple[float, float] | None:
    if raw is None or raw == "":
        return None
    coords: Any = raw
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return None
        if stripped.startswith("["):
            try:
                coords = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ValueError("invalid_focal_point") from exc
        else:
            parts = stripped.split(",")
            if len(parts) != 2:
                raise ValueError("invalid_focal_point")
            try:
                coords = [float(parts[0].strip()), float(parts[1].strip())]
            except ValueError as exc:
                raise ValueError("invalid_focal_point") from exc
    if not isinstance(coords, (list, tuple)) or len(coords) != 2:
        raise ValueError("invalid_focal_point")
    x, y = coords[0], coords[1]
    if isinstance(x, bool) or isinstance(y, bool) or not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
        raise ValueError("invalid_focal_point")
    fx, fy = float(x), float(y)
    if not (-1.0 <= fx <= 1.0 and -1.0 <= fy <= 1.0):
        raise ValueError("invalid_focal_point")
    return fx, fy


def _profile_media_view(origin: str, item: profile_media_store.ProfileMedia | None) -> dict[str, Any] | None:
    if item is None:
        return None
    return {
        "url": f"{origin}{PUBLIC_FEDERATION_MEDIA_PATH}/{item.media_id}",
        "media_type": item.media_type,
        "width": item.width,
        "height": item.height,
        "blurhash": item.blurhash,
    }


def upload_media_view(origin: str, row: uploads_store.MediaUpload) -> dict[str, Any]:
    """Serialize one MediaUpload row into the API media JSON object."""
    return {
        "id": row.public_id,
        "kind": row.kind,
        "status": row.status,
        "url": f"{origin}{PUBLIC_FEDERATION_MEDIA_PATH}/{row.public_id}",
        "poster_url": f"{origin}{PUBLIC_FEDERATION_MEDIA_PATH}/{row.public_id}/poster" if row.poster_key else None,
        "media_type": row.media_type,
        "byte_size": row.byte_size,
        "width": row.width,
        "height": row.height,
        "duration": row.duration_seconds,
        "blurhash": row.blurhash,
        "alt_text": row.alt_text,
        "focal_point": [row.focal_x, row.focal_y] if row.focal_x is not None and row.focal_y is not None else None,
        "error": row.error_code,
    }


def _profile_payload(ctx: AccountsContext, account_id: int) -> dict[str, Any] | None:
    origin = ctx.config.public_origin.rstrip("/")
    conn = open_db(ctx)
    try:
        try:
            account = accounts_store.AccountStore(conn).get(account_id)
        except accounts_store.AccountNotFound:
            return None
        media_map = profile_media_store.list_account_profile_media(conn, account_id)
        return {
            "public_id": str(account.public_id),
            "display_name": account.display_name,
            "summary": account.summary,
            "profile_public": bool(account.profile_public),
            "indexable": bool(account.indexable),
            "hide_collections": bool(account.hide_collections),
            "avatar": _profile_media_view(origin, media_map.get("avatar")),
            "header": _profile_media_view(origin, media_map.get("header")),
            "fields": [dict(f) for f in account.profile_fields],
        }
    finally:
        conn.close()


def routes(ctx: AccountsContext) -> list[Route]:
    origin = ctx.config.public_origin.rstrip("/")

    def _owner_account_id(request: Request) -> int | None:
        principal = request_principal(request)
        return principal.account_id if principal.scope == "owner" and principal.account_id is not None else None

    async def profile_get(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        data = await asyncio.to_thread(_profile_payload, ctx, account_id)
        return not_found() if data is None else JSONResponse(data, headers=_NO_STORE)

    async def profile_patch(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        body = await read_json_body(request)
        allowed = {"display_name", "summary", "profile_public", "indexable", "hide_collections", "fields"}
        if not body or not (set(body) <= allowed):
            return json_error(400, "invalid_request", fields=sorted(allowed))
        display_name: str | None = None
        if "display_name" in body:
            display_name = validate_display_name(body["display_name"])
            if display_name is None:
                return json_error(400, "invalid_display_name")
        summary: str | None = None
        if "summary" in body:
            summary = validate_summary(body["summary"])
            if summary is None:
                return json_error(400, "invalid_summary")
        profile_public: bool | None = None
        if "profile_public" in body:
            if not isinstance(body["profile_public"], bool):
                return json_error(400, "invalid_profile_public")
            profile_public = body["profile_public"]
        indexable: bool | None = None
        if "indexable" in body:
            if not isinstance(body["indexable"], bool):
                return json_error(400, "invalid_indexable")
            indexable = body["indexable"]
        hide_collections: bool | None = None
        if "hide_collections" in body:
            if not isinstance(body["hide_collections"], bool):
                return json_error(400, "invalid_hide_collections")
            hide_collections = body["hide_collections"]
        fields: list[dict[str, str]] | None = None
        if "fields" in body:
            fields, err = _validate_profile_fields(body["fields"])
            if err is not None:
                return json_error(400, err)

        def _execute() -> dict[str, Any] | None:
            conn = open_db(ctx)
            try:
                store = accounts_store.AccountStore(conn)
                if display_name is not None:
                    store.update_display_name(account_id, display_name)
                if summary is not None:
                    store.update_summary(account_id, summary)
                if profile_public is not None:
                    store.update_profile_public(account_id, profile_public)
                if indexable is not None:
                    store.update_indexable(account_id, indexable)
                if hide_collections is not None:
                    store.update_hide_collections(account_id, hide_collections)
                if fields is not None:
                    store.update_profile_fields(account_id, fields)
            except accounts_store.AccountNotFound:
                return None
            finally:
                conn.close()
            if profile_public is not None:
                from .. import server as _server

                _server._sitemap_cache.clear()
            return _profile_payload(ctx, account_id)

        data = await asyncio.to_thread(_execute)
        return not_found() if data is None else JSONResponse(data, headers=_NO_STORE)

    async def _upload_profile_slot(request: Request, slot: profile_media_store.ProfileSlot) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        try:
            form = await request.form()
        except Exception:
            return json_error(400, "invalid_request")
        upload = form.get("file")
        if not isinstance(upload, UploadFile):
            return json_error(400, "invalid_request", fields=["file"])
        raw = await upload.read()
        try:
            processed = await asyncio.to_thread(process_uploaded_image, raw, purpose=slot)
        except ImageValidationError as exc:
            status = 413 if exc.code == "file_too_large" else 400
            return json_error(status, exc.code)

        media_id = f"pm_{secrets.token_urlsafe(12)}"
        digest_multibase = portable.sha256_multibase(processed.body)
        store_key = f"federation/profile/{account_id}/{media_id}{processed.extension}"
        media_store = get_media_store(ctx.settings)
        try:
            await media_store.put(store_key, processed.body, processed.media_type)
        except MediaStoreError:
            return json_error(503, "media_store_unavailable")

        def _commit() -> tuple[str | None, dict[str, Any] | None]:
            conn = open_db(ctx)
            try:
                _record, old_key = profile_media_store.set_profile_media(
                    conn,
                    account_id=account_id,
                    slot=slot,
                    media_id=media_id,
                    store_key=store_key,
                    media_type=processed.media_type,
                    byte_size=len(processed.body),
                    width=processed.width,
                    height=processed.height,
                    blurhash=processed.blurhash,
                    digest_multibase=digest_multibase,
                    now=time.time(),
                )
                conn.commit()
            finally:
                conn.close()
            return old_key, _profile_payload(ctx, account_id)

        old_key, payload = await asyncio.to_thread(_commit)
        if old_key:
            try:
                await media_store.delete(old_key)
            except MediaStoreError:
                pass
        return not_found() if payload is None else JSONResponse(payload, headers=_NO_STORE)

    async def _delete_profile_slot(request: Request, slot: profile_media_store.ProfileSlot) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()

        def _commit() -> tuple[str | None, dict[str, Any] | None]:
            conn = open_db(ctx)
            try:
                old_key = profile_media_store.clear_profile_media(conn, account_id=account_id, slot=slot, now=time.time())
                conn.commit()
            finally:
                conn.close()
            return old_key, _profile_payload(ctx, account_id)

        old_key, payload = await asyncio.to_thread(_commit)
        if old_key:
            try:
                await get_media_store(ctx.settings).delete(old_key)
            except MediaStoreError:
                pass
        return not_found() if payload is None else JSONResponse(payload, headers=_NO_STORE)

    async def avatar_post(request: Request) -> Response:
        return await _upload_profile_slot(request, "avatar")

    async def avatar_delete(request: Request) -> Response:
        return await _delete_profile_slot(request, "avatar")

    async def header_post(request: Request) -> Response:
        return await _upload_profile_slot(request, "header")

    async def header_delete(request: Request) -> Response:
        return await _delete_profile_slot(request, "header")

    async def _reconcile_av_upload(row: uploads_store.MediaUpload) -> uploads_store.MediaUpload:
        if row.kind not in ("video", "audio") or row.status not in ("queued", "processing"):
            return row
        try:
            daemon_cfg = media_daemon_config(ctx.settings.data_dir)
            job = await asyncio.to_thread(get_job, daemon_cfg, row.public_id)
        except MediaDaemonUnavailable:
            return row
        except MediaJobError as exc:
            def _mark_missing() -> uploads_store.MediaUpload:
                client = open_client_db(ctx)
                try:
                    updated = uploads_store.fail_av_upload(client, row.public_id, error_code=exc.code, now=time.time())
                    client.commit()
                    return updated or row
                finally:
                    client.close()

            cleanup_staging(daemon_cfg, row.public_id)
            return await asyncio.to_thread(_mark_missing)

        job_status = str(job.get("status") or "")
        if job_status == "queued":
            return row
        if job_status == "processing":
            if row.status == "processing":
                return row

            def _mark_processing() -> uploads_store.MediaUpload:
                client = open_client_db(ctx)
                try:
                    updated = uploads_store.set_upload_processing(client, row.public_id, now=time.time())
                    client.commit()
                    return updated or row
                finally:
                    client.close()

            return await asyncio.to_thread(_mark_processing)
        if job_status == "failed":
            err_code = str(job.get("error") or "transcode_failed")

            def _mark_failed() -> uploads_store.MediaUpload:
                client = open_client_db(ctx)
                try:
                    updated = uploads_store.fail_av_upload(client, row.public_id, error_code=err_code, now=time.time())
                    client.commit()
                    return updated or row
                finally:
                    client.close()

            res_row = await asyncio.to_thread(_mark_failed)
            await asyncio.to_thread(delete_job, daemon_cfg, row.public_id)
            cleanup_staging(daemon_cfg, row.public_id)
            return res_row
        if job_status != "ready":
            return row

        job_dir = (daemon_cfg.staging_dir / row.public_id).resolve()
        out_name = job.get("output_name")
        if not isinstance(out_name, str) or not out_name or "/" in out_name or "\\" in out_name or ".." in out_name:
            return row
        out_path = (job_dir / out_name).resolve()
        if out_path.parent != job_dir or not out_path.is_file():
            return row
        out_bytes = await asyncio.to_thread(out_path.read_bytes)
        digest_multibase = portable.sha256_multibase(out_bytes)
        out_mime = str(job.get("media_type") or ("video/mp4" if row.kind == "video" else "audio/mpeg"))
        out_ext = Path(out_name).suffix.lower() or (".mp4" if row.kind == "video" else ".mp3")
        store_key = f"federation/uploads/{row.account_id}/{row.public_id}{out_ext}"
        media_store = get_media_store(ctx.settings)
        try:
            await media_store.put(store_key, out_bytes, out_mime)
        except MediaStoreError:
            return row

        poster_key: str | None = None
        poster_bh: str | None = None
        poster_digest: str | None = None
        poster_name = job.get("poster_name")
        if isinstance(poster_name, str) and poster_name and "/" not in poster_name and "\\" not in poster_name and ".." not in poster_name:
            poster_path = (job_dir / poster_name).resolve()
            if poster_path.parent == job_dir and poster_path.is_file():
                poster_bytes = await asyncio.to_thread(poster_path.read_bytes)
                poster_bh = await asyncio.to_thread(blurhash_from_bytes, poster_bytes)
                candidate_poster_key = f"federation/uploads/{row.account_id}/{row.public_id}.poster.jpg"
                try:
                    await media_store.put(candidate_poster_key, poster_bytes, "image/jpeg")
                    poster_key = candidate_poster_key
                    poster_digest = portable.sha256_multibase(poster_bytes)
                except MediaStoreError:
                    poster_key = None

        raw_w = job.get("width")
        raw_h = job.get("height")
        raw_dur = job.get("duration")
        width = int(raw_w) if isinstance(raw_w, (int, float)) else None
        height = int(raw_h) if isinstance(raw_h, (int, float)) else None
        duration = float(raw_dur) if isinstance(raw_dur, (int, float)) else None

        def _complete() -> uploads_store.MediaUpload:
            client = open_client_db(ctx)
            try:
                updated = uploads_store.complete_av_upload(
                    client,
                    row.public_id,
                    store_key=store_key,
                    poster_key=poster_key,
                    media_type=out_mime,
                    byte_size=len(out_bytes),
                    width=width,
                    height=height,
                    duration_seconds=duration,
                    blurhash=poster_bh,
                    digest_multibase=digest_multibase,
                    poster_digest_multibase=poster_digest,
                    now=time.time(),
                )
                client.commit()
                return updated or row
            finally:
                client.close()

        done_row = await asyncio.to_thread(_complete)
        await asyncio.to_thread(delete_job, daemon_cfg, row.public_id)
        cleanup_staging(daemon_cfg, row.public_id)
        return done_row

    async def media_upload_post(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        try:
            form = await request.form()
        except Exception:
            return json_error(400, "invalid_request")
        upload = form.get("file")
        if not isinstance(upload, UploadFile):
            return json_error(400, "invalid_request", fields=["file"])
        kind_field = form.get("kind")
        if kind_field is None or kind_field == "":
            kind = infer_media_kind(upload.filename, upload.content_type)
            if kind is None:
                return json_error(400, "unsupported_media_type")
        elif kind_field in ("image", "video", "audio"):
            kind = kind_field
        else:
            return json_error(400, "unsupported_media_type")

        alt_raw = form.get("alt_text", "")
        alt_text = _clean_text(alt_raw, _ALT_TEXT_MAX, allow_empty=True)
        if alt_text is None:
            return json_error(400, "invalid_alt_text")
        try:
            focal = _parse_focal_point(form.get("focal_point"))
        except ValueError:
            return json_error(400, "invalid_focal_point")
        raw = await upload.read()

        if kind == "image":
            try:
                processed = await asyncio.to_thread(process_uploaded_image, raw, purpose="note")
            except ImageValidationError as exc:
                status = 413 if exc.code == "file_too_large" else 400
                return json_error(status, exc.code)

            public_id = f"fm_{secrets.token_urlsafe(12)}"
            digest_multibase = portable.sha256_multibase(processed.body)
            store_key = f"federation/uploads/{account_id}/{public_id}{processed.extension}"
            media_store = get_media_store(ctx.settings)
            try:
                await media_store.put(store_key, processed.body, processed.media_type)
            except MediaStoreError:
                return json_error(503, "media_store_unavailable")

            def _save_image() -> dict[str, Any]:
                client = open_client_db(ctx)
                try:
                    row = uploads_store.create_ready_image_upload(
                        client,
                        account_id=account_id,
                        public_id=public_id,
                        store_key=store_key,
                        media_type=processed.media_type,
                        byte_size=len(processed.body),
                        width=processed.width,
                        height=processed.height,
                        blurhash=processed.blurhash,
                        alt_text=alt_text,
                        focal_point=focal,
                        digest_multibase=digest_multibase,
                        now=time.time(),
                    )
                    client.commit()
                    return upload_media_view(origin, row)
                finally:
                    client.close()

            return JSONResponse({"media": await asyncio.to_thread(_save_image)}, status_code=201, headers=_NO_STORE)

        try:
            input_name = validate_av_upload_input(raw, kind=kind, filename=upload.filename, content_type=upload.content_type)
        except MediaJobError as exc:
            status = 413 if exc.code == "file_too_large" else 400
            return json_error(status, exc.code)

        try:
            daemon_cfg = media_daemon_config(ctx.settings.data_dir)
        except MediaDaemonUnavailable:
            return json_error(503, "media_processor_unavailable")

        public_id = f"fm_{secrets.token_urlsafe(12)}"
        try:
            await asyncio.to_thread(submit_job, daemon_cfg, job_id=public_id, kind=kind, raw_bytes=raw, input_name=input_name)
        except MediaDaemonUnavailable:
            return json_error(503, "media_processor_unavailable")
        except MediaJobError as exc:
            status = 413 if exc.code == "file_too_large" else 400
            return json_error(status, exc.code)

        def _save_av() -> dict[str, Any]:
            client = open_client_db(ctx)
            try:
                row = uploads_store.create_queued_av_upload(
                    client,
                    account_id=account_id,
                    public_id=public_id,
                    kind=kind,
                    byte_size=len(raw),
                    alt_text=alt_text,
                    focal_point=focal,
                    now=time.time(),
                )
                client.commit()
                return upload_media_view(origin, row)
            finally:
                client.close()

        return JSONResponse({"media": await asyncio.to_thread(_save_av)}, status_code=202, headers=_NO_STORE)

    async def media_get(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        media_id = request.path_params["media_id"]

        def _fetch() -> uploads_store.MediaUpload | None:
            client = open_client_db(ctx)
            try:
                row = uploads_store.get_upload_by_public_id(client, media_id)
                if row is None or row.account_id != account_id:
                    return None
                return row
            finally:
                client.close()

        row = await asyncio.to_thread(_fetch)
        if row is None:
            return json_error(404, "media_not_found")
        if row.kind in ("video", "audio") and row.status in ("queued", "processing"):
            row = await _reconcile_av_upload(row)
        return JSONResponse({"media": upload_media_view(origin, row)}, headers=_NO_STORE)

    async def media_patch(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        media_id = request.path_params["media_id"]
        body = await read_json_body(request)
        if not body or not set(body) <= {"alt_text", "focal_point"}:
            return json_error(400, "invalid_request", fields=["alt_text", "focal_point"])
        alt_text: str | None = None
        if "alt_text" in body:
            alt_text = _clean_text(body["alt_text"], _ALT_TEXT_MAX, allow_empty=True)
            if alt_text is None:
                return json_error(400, "invalid_alt_text")
        update_focal = "focal_point" in body
        focal: tuple[float, float] | None = None
        if update_focal:
            try:
                focal = _parse_focal_point(body["focal_point"])
            except ValueError:
                return json_error(400, "invalid_focal_point")

        def _execute() -> dict[str, Any] | None:
            client = open_client_db(ctx)
            try:
                updated = uploads_store.update_upload_metadata(client, account_id=account_id, public_id=media_id, alt_text=alt_text, update_focal=update_focal, focal_point=focal, now=time.time())
                if updated is None:
                    return None
                client.commit()
                return upload_media_view(origin, updated)
            finally:
                client.close()

        updated_view = await asyncio.to_thread(_execute)
        if updated_view is None:
            return json_error(404, "media_not_found")
        return JSONResponse({"media": updated_view}, headers=_NO_STORE)

    async def _serve_public_media(request: Request, *, poster: bool) -> Response:
        media_id = request.path_params["media_id"]
        owner_principal = await resolve_optional_session_principal(ctx.config, request.scope)
        principal = owner_principal or request_principal(request)

        def _lookup() -> tuple[str, str, bool] | None:
            if not poster:
                conn = open_db(ctx)
                try:
                    pm = profile_media_store.get_profile_media_by_id(conn, media_id)
                    if pm is not None:
                        acc = accounts_store.AccountStore(conn).get(pm.account_id)
                        is_active = acc.status == "active" and bool(acc.username)
                        is_owner = principal.account_id == pm.account_id and principal.scope == "owner"
                        if not is_active and not is_owner:
                            return None
                        return pm.store_key, pm.media_type, is_active
                except accounts_store.AccountNotFound:
                    pass
                finally:
                    conn.close()
            try:
                client = open_client_db(ctx)
            except Exception:
                return None
            try:
                up = uploads_store.get_upload_by_public_id(client, media_id)
                if up is None or up.status != "ready":
                    return None
                key = up.poster_key if poster else up.store_key
                mime = "image/jpeg" if poster else up.media_type
                if key is None or mime is None:
                    return None
                is_owner = principal.account_id == up.account_id and principal.scope == "owner"
                is_public = False
                is_authorized = False
                if up.note_public_id is not None:
                    note = notes_store.get_note(client, up.note_public_id)
                    if note is not None and note.deleted_at is None:
                        if note.visibility in ("public", "unlisted"):
                            is_public = True
                        elif not is_owner and principal.account_id is not None and principal.scope == "owner":
                            conn = open_db(ctx)
                            try:
                                viewer = accounts_store.AccountStore(conn).get(principal.account_id)
                            except accounts_store.AccountNotFound:
                                viewer = None
                            if viewer is not None and viewer.status == "active" and viewer.username:
                                origin = ctx.config.public_origin
                                viewer_aliases = portable.actor_iri_aliases(origin, viewer.public_id, portable_did=viewer.portable_did, portable_actor_path=viewer.portable_actor_path, gateways=viewer.portable_gateways)
                                blocked = any(blocks_store.is_actor_blocked(client, note.account_id, alias) for alias in viewer_aliases)
                                if not blocked:
                                    if note.visibility == "followers":
                                        is_authorized = any(
                                            portable.same_actor_id(str(r[0]), alias, conn=conn, origin=origin)
                                            for r in conn.execute("SELECT actor_iri FROM federation_followers WHERE account_id=?", (note.account_id,)).fetchall()
                                            for alias in viewer_aliases
                                        ) or any(
                                            isinstance(m, dict) and m.get("iri") and portable.same_actor_id(str(m["iri"]), alias, conn=conn, origin=origin)
                                            for m in note.mentions
                                            for alias in viewer_aliases
                                        )
                                    elif note.visibility == "direct":
                                        is_authorized = any(
                                            portable.same_actor_id(rec, alias, conn=conn, origin=origin)
                                            for rec in note.direct_recipients
                                            for alias in viewer_aliases
                                        )
                                    elif note.visibility == "kb":
                                        when = time.time()
                                        if note.target_kb_id is not None:
                                            is_authorized = conn.execute("SELECT 1 FROM kb_memberships WHERE kb_id=? AND account_id=? AND state='active'", (note.target_kb_id, viewer.id)).fetchone() is not None
                                        elif note.target_kb_iri:
                                            is_authorized = any(
                                                portable.same_actor_id(str(r[0]), note.target_kb_iri, conn=conn, origin=origin)
                                                for r in conn.execute("SELECT kb_iri FROM kf_received_grants WHERE account_id=? AND revoked_at IS NULL AND published_at<=? AND end_time>?", (viewer.id, when, when)).fetchall()
                                            )
                            conn.close()
                if not is_public and not is_owner and not is_authorized:
                    return None
                return key, mime, is_public
            finally:
                client.close()

        located = await asyncio.to_thread(_lookup)
        if located is None:
            return not_found()
        store_key, media_type, is_public = located
        try:
            obj = await get_media_store(ctx.settings).get(store_key)
        except MediaStoreError:
            return Response("media unavailable", status_code=503, headers=_PRIVATE_HEADERS)
        if obj is None:
            return not_found()
        headers = dict(_PUBLIC_HEADERS if is_public else _PRIVATE_HEADERS)
        headers["Content-Length"] = str(obj.content_length)
        return Response(content=b"" if request.method == "HEAD" else obj.body, media_type=media_type, headers=headers)

    async def public_media_get(request: Request) -> Response:
        return await _serve_public_media(request, poster=False)

    async def public_poster_get(request: Request) -> Response:
        return await _serve_public_media(request, poster=True)

    return [
        Route(ACCOUNT_PROFILE_API_PATH, profile_get, methods=["GET"]),
        Route(ACCOUNT_PROFILE_API_PATH, profile_patch, methods=["PATCH"]),
        Route(ACCOUNT_PROFILE_API_PATH + "/avatar", avatar_post, methods=["POST"]),
        Route(ACCOUNT_PROFILE_API_PATH + "/avatar", avatar_delete, methods=["DELETE"]),
        Route(ACCOUNT_PROFILE_API_PATH + "/header", header_post, methods=["POST"]),
        Route(ACCOUNT_PROFILE_API_PATH + "/header", header_delete, methods=["DELETE"]),
        Route(FEDERATION_MEDIA_API_PATH, media_upload_post, methods=["POST"]),
        Route(FEDERATION_MEDIA_API_PATH + "/{media_id}", media_get, methods=["GET"]),
        Route(FEDERATION_MEDIA_API_PATH + "/{media_id}", media_patch, methods=["PATCH"]),
        Route(PUBLIC_FEDERATION_MEDIA_PATH + "/{media_id}", public_media_get, methods=["GET"]),
        Route(PUBLIC_FEDERATION_MEDIA_PATH + "/{media_id}/poster", public_poster_get, methods=["GET"]),
    ]
