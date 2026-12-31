"""Account search, Shared KB cases, agent identities, and Scribe timeline endpoints for `/api/v1/*`."""

from __future__ import annotations

import base64
import binascii
import json
import sqlite3
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal, NoReturn, cast
from urllib.parse import urlsplit

from starlette.datastructures import UploadFile
from starlette.requests import Request
from starlette.responses import JSONResponse

from ...accounts import kb_access
from ...collaboration import cases
from ...core import ids
from ...store import accounts as accounts_store, auth_db, db as dbm, federation as federation_store
from ...store.knowledge_base import KnowledgeBaseInfo
from ...store.secrets import get_secret_service
from ._context import (
    V1Context,
    enforce_v1_auth_policy,
    kb_actor,
    kb_number_str,
    public_origin,
    read_v1_json,
    reject_retired_params,
    require_v1_step_up,
    resolve_kb,
)
from .errors import V1Error, not_found_error, v1_endpoint
from .pagination import decode_number_cursor, encode_number_cursor, parse_limit
from .schemas import (
    AccountSearchItem,
    AccountSearchResponse,
    AddCaseItemRequest,
    AddCaseItemResponse,
    AgentDetailResponse,
    AgentIdentityItem,
    AgentListResponse,
    AgentPermissionsView,
    AgentViewpointEntrySummary,
    AgentViewpointSummary,
    BulkMembersRequest,
    BulkMembersResponse,
    CaseDetailResponse,
    CaseDetailView,
    CaseDigestCounts,
    CaseDigestResponse,
    CaseItemView,
    CaseListResponse,
    CaseSummary,
    CaseSummaryResponse,
    CreateAgentRequest,
    CreateCaseRequest,
    CreateScribeMediaRequest,
    CreateTimelineEntryRequest,
    ReactTimelineEntryRequest,
    ReactTimelineEntryResponse,
    RemoveCaseItemResponse,
    ScribeMediaResponse,
    ScribeMediaView,
    TerminateScribeFederationRequest,
    TerminateScribeFederationResponse,
    TimelineAttachmentView,
    TimelineEntryResponse,
    TimelineEntryView,
    TimelineListResponse,
    TimelineMentionView,
    TimelinePermissionsResponse,
    TimelineReactionCounts,
    UpdateAgentRequest,
    UpdateCaseRequest,
)

SCRIBE_MEDIA_ENVELOPE_MAX_BYTES = 12 * 1024 * 1024


def _raise_case_error(exc: cases.CaseServiceError) -> NoReturn:
    raise V1Error(exc.status, exc.code, exc.message, details=exc.details or None) from exc


def _parse_external_id(raw: str | int, *, code: str, label: str) -> int:
    try:
        num = ids.parse_public_id(raw)
    except ValueError as exc:
        raise V1Error(400, code, f"Invalid {label}") from exc
    if num < ids.MIN_CURRENT_NUMBER:
        raise V1Error(400, code, f"Invalid {label}")
    return num


def _origin_and_host(ctx: V1Context, request: Request) -> tuple[str, str]:
    origin = public_origin(ctx, request)
    parsed = urlsplit(origin)
    host = (parsed.netloc or parsed.path or request.headers.get("host") or "localhost").strip().lower()
    return origin, host


def _open_auth_and_secret(ctx: V1Context) -> tuple[sqlite3.Connection | None, Any]:
    data_dir = getattr(ctx.settings, "data_dir", None)
    if data_dir is None:
        return None, None
    root = Path(data_dir)
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(root))
    secret_svc = get_secret_service(root / "auth" / "master.key")
    return auth_conn, secret_svc


def _require_authenticated_account(request: Request) -> tuple[int, Any]:
    principal = enforce_v1_auth_policy(request)
    if principal.is_anonymous or principal.account_id is None:
        raise V1Error(401, "authentication_required", "Authentication required")
    return int(principal.account_id), principal


def _resolve_shared_kb(ctx: V1Context, request: Request, *, capability: str) -> KnowledgeBaseInfo:
    raw = str(request.path_params.get("kb") or "").strip()
    if raw == "personal":
        raise not_found_error("Shared knowledge base not found")
    kb = resolve_kb(ctx, request, capability=capability)
    if kb.is_personal:
        raise not_found_error("Shared knowledge base not found")
    return kb


def _agent_view(agent: Mapping[str, Any]) -> AgentIdentityItem:
    perms_raw = agent.get("permissions") or {}
    allowed_raw = agent.get("allowed_kb_numbers")
    allowed = None if allowed_raw is None else [ids.format_public_id(int(n)) for n in allowed_raw]
    client_kind = cast(Literal["antigravity", "claude", "codex", "custom"], str(agent.get("client_kind") or "custom"))
    status = cast(Literal["active", "paused", "revoked"], str(agent.get("status") or "active"))
    return AgentIdentityItem(
        agent_id=str(agent["agent_id"]),
        agent_slug=str(agent["agent_slug"]),
        handle_local=str(agent["handle_local"]),
        handle=str(agent["handle"]),
        actor_iri=str(agent["actor_iri"]),
        display_name=str(agent["display_name"]),
        model_name=str(agent.get("model_name") or ""),
        client_kind=client_kind,
        persona_summary=str(agent.get("persona_summary") or ""),
        persona_traits=dict(agent.get("persona_traits") or {}),
        permissions=AgentPermissionsView(
            post=bool(perms_raw.get("post", True)),
            reply=bool(perms_raw.get("reply", True)),
            react=bool(perms_raw.get("react", True)),
            media=bool(perms_raw.get("media", True)),
            case_write=bool(perms_raw.get("case_write", True)),
        ),
        allowed_kb_numbers=allowed,
        status=status,
        created_at=float(agent["created_at"]),
        updated_at=float(agent["updated_at"]),
    )


def _case_item_view(item: Mapping[str, Any]) -> CaseItemView:
    kind = cast(Literal["document", "entity"], str(item["item_kind"]))
    return CaseItemView(
        item_kind=kind,
        item_id=str(item["item_id"]),
        note=str(item.get("note") or ""),
        title=None if item.get("title") is None else str(item["title"]),
        entity_type=None if item.get("entity_type") is None else str(item["entity_type"]),
        name=None if item.get("name") is None else str(item["name"]),
        created_at=float(item["created_at"]),
    )


def _case_summary_view(case: Mapping[str, Any], *, kb_number: str) -> CaseSummary:
    status = cast(Literal["open", "in_progress", "resolved", "archived"], str(case["status"]))
    number = str(case.get("number") or ids.format_public_id(int(case["public_id"])))
    return CaseSummary(
        number=number,
        kb_number=kb_number,
        title=str(case["title"]),
        summary=str(case.get("summary") or ""),
        status=status,
        created_at=float(case["created_at"]),
        updated_at=float(case["updated_at"]),
        resolved_at=None if case.get("resolved_at") is None else float(case["resolved_at"]),
    )


def _case_detail_view(case: Mapping[str, Any], *, kb_number: str) -> CaseDetailView:
    summary = _case_summary_view(case, kb_number=kb_number)
    return CaseDetailView(
        number=summary.number,
        kb_number=summary.kb_number,
        title=summary.title,
        summary=summary.summary,
        status=summary.status,
        created_at=summary.created_at,
        updated_at=summary.updated_at,
        resolved_at=summary.resolved_at,
        items=[_case_item_view(i) for i in case.get("items") or ()],
        entry_count=int(case.get("entry_count") or 0),
    )


def _attachment_view(raw: Mapping[str, Any]) -> TimelineAttachmentView:
    media_type_raw = raw.get("media_type") if raw.get("media_type") is not None else raw.get("mediaType")
    name_raw = raw.get("name") if raw.get("name") is not None else (raw.get("alt_text") or "")
    return TimelineAttachmentView(
        type=str(raw.get("type") or "Image"),
        media_id=None if raw.get("media_id") is None else str(raw["media_id"]),
        kind=None if raw.get("kind") is None else str(raw["kind"]),
        media_type=None if media_type_raw is None else str(media_type_raw),
        url=str(raw.get("url") or ""),
        name=str(name_raw),
        width=None if raw.get("width") is None else int(raw["width"]),
        height=None if raw.get("height") is None else int(raw["height"]),
        animated=bool(raw.get("animated", False)),
        blurhash=None if raw.get("blurhash") is None else str(raw["blurhash"]),
    )


def _reaction_counts_view(raw: Mapping[str, Any] | None) -> TimelineReactionCounts:
    data = raw or {}
    return TimelineReactionCounts(like=int(data.get("like") or 0), announce=int(data.get("announce") or 0))


def _timeline_entry_view(entry: Mapping[str, Any], *, kb_number: str) -> TimelineEntryView:
    number = str(entry.get("number") or ids.format_public_id(int(entry["public_id"])))
    author_kind = cast(Literal["scriptorium", "agent", "account", "remote"], str(entry["author_kind"]))
    entry_kind = cast(Literal["note", "contribution_announce", "feedback", "synthesis", "case_update"], str(entry["entry_kind"]))
    visibility = cast(Literal["public", "unlisted", "followers", "kb"], str(entry["visibility"]))
    mentions = [
        TimelineMentionView(handle=str(m["handle"]), iri=None if m.get("iri") is None else str(m["iri"]))
        for m in (entry.get("mentions") or ())
        if isinstance(m, Mapping) and m.get("handle")
    ]
    attachments = [
        _attachment_view(a)
        for a in (entry.get("attachments") or ())
        if isinstance(a, Mapping)
    ]
    return TimelineEntryView(
        number=number,
        kb_number=kb_number,
        case_number=None if entry.get("case_number") is None else str(entry["case_number"]),
        parent_number=None if entry.get("parent_number") is None else str(entry["parent_number"]),
        in_reply_to_iri=None if entry.get("in_reply_to_iri") is None else str(entry["in_reply_to_iri"]),
        author_kind=author_kind,
        author_actor_iri=str(entry["author_actor_iri"]),
        author_handle=str(entry["author_handle"]),
        author_display_name=str(entry["author_display_name"]),
        author_model=str(entry.get("author_model") or ""),
        author_persona_tag=str(entry.get("author_persona_tag") or ""),
        entry_kind=entry_kind,
        visibility=visibility,
        content_text=str(entry["content_text"]),
        content_html=str(entry["content_html"]),
        summary=None if entry.get("summary") is None else str(entry["summary"]),
        attachments=attachments,
        mentions=mentions,
        metadata=dict(entry.get("metadata") or {}),
        object_iri=str(entry["object_iri"]),
        reactions=_reaction_counts_view(entry.get("reactions")),
        created_at=float(entry["created_at"]),
        updated_at=float(entry["updated_at"]),
    )


def _scribe_media_view(asset: Mapping[str, Any]) -> ScribeMediaView:
    kind = cast(Literal["image", "chart", "graph", "animation"], str(asset["kind"]))
    return ScribeMediaView(
        media_id=str(asset["media_id"]),
        kind=kind,
        media_type=str(asset["media_type"]),
        url=str(asset["url"]),
        width=int(asset["width"]),
        height=int(asset["height"]),
        animated=bool(asset["animated"]),
        blurhash=str(asset["blurhash"]),
        alt_text=str(asset.get("alt_text") or ""),
        markdown_embed=str(asset["markdown_embed"]),
        created_at=float(asset["created_at"]),
    )


def _timeline_permissions_view(result: Mapping[str, Any]) -> TimelinePermissionsResponse:
    return TimelinePermissionsResponse(
        scribe_state=cast(Literal["disabled", "active", "terminated"], result["scribe_state"]),
        note_visibility=cast(Literal["public", "unlisted", "followers", "kb"] | None, result["note_visibility"]),
        federation_scope=cast(Literal["local_only", "external_allowed"], result["federation_scope"]),
        can_read_timeline=bool(result["can_read_timeline"]),
        can_post=bool(result["can_post"]),
        can_reply=bool(result["can_reply"]),
        can_react=bool(result["can_react"]),
        can_upload_media=bool(result["can_upload_media"]),
        can_create_case=bool(result["can_create_case"]),
        can_link_case_item=bool(result["can_link_case_item"]),
        can_terminate=bool(result["can_terminate"]),
        agent=None if result["agent"] is None else _agent_view(result["agent"]),
        denial_reasons=[str(r) for r in result["denial_reasons"]],
    )


def _case_digest_view(digest: Mapping[str, Any], *, kb_number: str) -> CaseDigestResponse:
    return CaseDigestResponse(
        case=_case_summary_view(digest["case"], kb_number=kb_number),
        items=[_case_item_view(i) for i in digest["items"]],
        scriptorium_posts=[_timeline_entry_view(e, kb_number=kb_number) for e in digest["scriptorium_posts"]],
        agent_viewpoints=[
            AgentViewpointSummary(
                author_handle=str(v["author_handle"]),
                author_display_name=str(v["author_display_name"]),
                author_model=str(v.get("author_model") or ""),
                author_persona_tag=str(v.get("author_persona_tag") or ""),
                entry_count=int(v["entry_count"]),
                feedback_count=int(v["feedback_count"]),
                synthesis_count=int(v["synthesis_count"]),
                latest_at=float(v["latest_at"]),
                entries=[
                    AgentViewpointEntrySummary(
                        number=str(e["number"]),
                        entry_kind=str(e["entry_kind"]),
                        parent_number=None if e.get("parent_number") is None else str(e["parent_number"]),
                        content_text=str(e["content_text"]),
                        summary=None if e.get("summary") is None else str(e["summary"]),
                        reactions=_reaction_counts_view(e.get("reactions")),
                        created_at=float(e["created_at"]),
                    )
                    for e in v["entries"]
                ],
            )
            for v in digest["agent_viewpoints"]
        ],
        feedback_items=[_timeline_entry_view(e, kb_number=kb_number) for e in digest["feedback_items"]],
        syntheses=[_timeline_entry_view(e, kb_number=kb_number) for e in digest["syntheses"]],
        media_assets=[_attachment_view(a) for a in digest["media_assets"]],
        counts=CaseDigestCounts(
            items=int(digest["counts"]["items"]),
            entries=int(digest["counts"]["entries"]),
            scriptorium_posts=int(digest["counts"]["scriptorium_posts"]),
            agents=int(digest["counts"]["agents"]),
            feedback_items=int(digest["counts"]["feedback_items"]),
            syntheses=int(digest["counts"]["syntheses"]),
            reactions=int(digest["counts"]["reactions"]),
            media_assets=int(digest["counts"]["media_assets"]),
        ),
    )


def serialize_agent(agent: Mapping[str, Any]) -> dict[str, Any]:
    return _agent_view(agent).model_dump()


def serialize_case_item(item: Mapping[str, Any]) -> dict[str, Any]:
    return _case_item_view(item).model_dump()


def serialize_case_summary(case: Mapping[str, Any], *, kb_number: str) -> dict[str, Any]:
    return _case_summary_view(case, kb_number=kb_number).model_dump()


def serialize_case_detail(case: Mapping[str, Any], *, kb_number: str) -> dict[str, Any]:
    return _case_detail_view(case, kb_number=kb_number).model_dump()


def serialize_timeline_entry(entry: Mapping[str, Any], *, kb_number: str) -> dict[str, Any]:
    return _timeline_entry_view(entry, kb_number=kb_number).model_dump()


def serialize_scribe_media(asset: Mapping[str, Any]) -> dict[str, Any]:
    return _scribe_media_view(asset).model_dump()


def serialize_timeline_permissions(result: Mapping[str, Any]) -> dict[str, Any]:
    return _timeline_permissions_view(result).model_dump()


def serialize_case_digest(digest: Mapping[str, Any], *, kb_number: str) -> dict[str, Any]:
    return _case_digest_view(digest, kb_number=kb_number).model_dump()


def _parse_limit_param(request: Request, *, default: int = 50, maximum: int = 100) -> int:
    try:
        return parse_limit(request.query_params.get("limit"), default=default, maximum=maximum)
    except ValueError as exc:
        raise V1Error(400, "invalid_limit", str(exc)) from exc


def _parse_cursor_param(request: Request, name: str = "cursor") -> int | None:
    raw = request.query_params.get(name)
    if raw is None or not raw.strip():
        return None
    val = raw.strip()
    if val.isascii() and val.isdigit():
        return _parse_external_id(val, code="invalid_cursor", label=name)
    try:
        return decode_number_cursor(val)
    except ValueError as exc:
        raise V1Error(400, "invalid_cursor", "Invalid pagination cursor") from exc


def build_case_and_scribe_handlers(ctx: V1Context) -> dict[str, Any]:
    """Create the v1 route handler dictionary for Shared KB cases, agents, and Scribe timeline."""

    @v1_endpoint
    async def search_accounts(request: Request) -> JSONResponse:
        reject_retired_params(request)
        _require_authenticated_account(request)
        q = request.query_params.get("q") if "q" in request.query_params else request.query_params.get("query", "")
        limit = _parse_limit_param(request, default=20, maximum=50)
        conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
        try:
            rows = cases.search_contributor_accounts(conn, query=q or "", limit=limit)
        finally:
            conn.close()
        payload = AccountSearchResponse(
            items=[
                AccountSearchItem(
                    account=str(r["account"]),
                    display_name=str(r["display_name"]),
                    username=None if r["username"] is None else str(r["username"]),
                    profile_public=bool(r["profile_public"]),
                )
                for r in rows
            ],
            total=len(rows),
        )
        return JSONResponse(payload.model_dump())

    @v1_endpoint
    async def bulk_add_members(request: Request) -> JSONResponse:
        kb = _resolve_shared_kb(ctx, request, capability="people")
        account_id, principal = _require_authenticated_account(request)
        body = await read_v1_json(request, BulkMembersRequest)
        if body.role == "collaborator":
            require_v1_step_up(principal)
        conn = dbm.connect_existing(ctx.settings.db_file)
        try:
            result = cases.add_bulk_contributors(
                conn,
                kb=kb,
                actor_account_id=account_id,
                contributor_accounts=body.contributor_accounts,
                copy_members_from_kbs=body.copy_members_from_kbs,
                role=body.role,
            )
            conn.commit()
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        payload = BulkMembersResponse(
            added=[str(x) for x in result["added"]],
            updated=[str(x) for x in result["updated"]],
            skipped=[str(x) for x in result["skipped"]],
        )
        return JSONResponse(payload.model_dump())

    @v1_endpoint
    async def terminate_scribe_federation(request: Request) -> JSONResponse:
        kb = _resolve_shared_kb(ctx, request, capability="scribe_terminate")
        account_id, principal = _require_authenticated_account(request)
        require_v1_step_up(principal)
        body = await read_v1_json(request, TerminateScribeFederationRequest)
        conn = dbm.connect_existing(ctx.settings.db_file)
        try:
            result = cases.terminate_scribe_federation(conn, kb=kb, actor_account_id=account_id, confirm=body.confirm)
            if kb.number is not None:
                federation_store.add_outbox_task(conn, account_id=-int(kb.number), kind="update_actor", object_public_id=None, now=time.time())
            acct = accounts_store.AccountStore(conn).get(int(result["scribe_terminated_by_account_id"]))
            conn.commit()
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        payload = TerminateScribeFederationResponse(
            scribe_federation_state="terminated",
            scribe_terminated_at=float(result["scribe_terminated_at"]),
            scribe_terminated_by_account=ids.format_public_id(acct.public_id),
            follower_count=int(result["follower_count"]),
        )
        return JSONResponse(payload.model_dump())

    @v1_endpoint
    async def list_agents(request: Request) -> JSONResponse:
        reject_retired_params(request)
        account_id, _ = _require_authenticated_account(request)
        raw_inc = request.query_params.get("include_revoked")
        include_revoked = True if raw_inc is None else raw_inc.strip().lower() not in ("0", "false", "no")
        origin, host = _origin_and_host(ctx, request)
        conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
        try:
            rows = cases.list_agents(conn, owner_account_id=account_id, include_revoked=include_revoked, origin=origin, handle_host=host)
        finally:
            conn.close()
        items = [_agent_view(r) for r in rows]
        return JSONResponse(AgentListResponse(items=items, total=len(items)).model_dump())

    @v1_endpoint
    async def create_agent(request: Request) -> JSONResponse:
        reject_retired_params(request)
        account_id, _ = _require_authenticated_account(request)
        body = await read_v1_json(request, CreateAgentRequest)
        origin, host = _origin_and_host(ctx, request)
        perms = None if body.permissions is None else body.permissions.model_dump(exclude_none=True)
        conn = dbm.connect_existing(ctx.settings.db_file)
        auth_conn, secret_svc = _open_auth_and_secret(ctx)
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
                secret_service=secret_svc,
                origin=origin,
                handle_host=host,
            )
            conn.commit()
            if auth_conn is not None:
                auth_conn.commit()
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            if auth_conn is not None:
                auth_conn.close()
            conn.close()
        return JSONResponse(AgentDetailResponse(agent=_agent_view(created)).model_dump(), status_code=201)

    @v1_endpoint
    async def update_agent(request: Request) -> JSONResponse:
        reject_retired_params(request)
        account_id, _ = _require_authenticated_account(request)
        agent_ref = str(request.path_params.get("agent_id") or "").strip()
        body = await read_v1_json(request, UpdateAgentRequest)
        fields = body.model_fields_set
        origin, host = _origin_and_host(ctx, request)
        perms = None if body.permissions is None else body.permissions.model_dump(exclude_none=True)
        allowed_arg: Any = body.allowed_kb_numbers if "allowed_kb_numbers" in fields else cases.kb_cases._UNSET
        conn = dbm.connect_existing(ctx.settings.db_file)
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
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        return JSONResponse(AgentDetailResponse(agent=_agent_view(updated)).model_dump())

    @v1_endpoint
    async def delete_agent(request: Request) -> JSONResponse:
        reject_retired_params(request)
        account_id, _ = _require_authenticated_account(request)
        agent_ref = str(request.path_params.get("agent_id") or "").strip()
        origin, host = _origin_and_host(ctx, request)
        conn = dbm.connect_existing(ctx.settings.db_file)
        auth_conn, _ = _open_auth_and_secret(ctx)
        try:
            revoked = cases.revoke_agent(conn, owner_account_id=account_id, agent_ref=agent_ref, auth_conn=auth_conn, origin=origin, handle_host=host)
            conn.commit()
            if auth_conn is not None:
                auth_conn.commit()
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            if auth_conn is not None:
                auth_conn.close()
            conn.close()
        return JSONResponse(AgentDetailResponse(agent=_agent_view(revoked)).model_dump())

    @v1_endpoint
    async def list_cases(request: Request) -> JSONResponse:
        kb = _resolve_shared_kb(ctx, request, capability="read")
        kb_num = kb_number_str(kb) or str(kb.id)
        status = request.query_params.get("status")
        limit = _parse_limit_param(request, default=50, maximum=100)
        max_public_id = _parse_cursor_param(request, "cursor")
        conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
        try:
            rows = cases.list_cases(conn, kb=kb, status=status, limit=limit + 1, max_public_id=max_public_id)
            total_row = conn.execute(
                "SELECT COUNT(*) FROM kb_cases WHERE kb_id=?" + (" AND status=?" if status is not None else ""),
                (kb.id, status) if status is not None else (kb.id,),
            ).fetchone()
            total = int(total_row[0]) if total_row is not None else 0
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        has_more = len(rows) > limit
        page = rows[:limit]
        next_cursor = encode_number_cursor(int(page[-1]["public_id"])) if has_more and page else None
        payload = CaseListResponse(items=[_case_summary_view(r, kb_number=kb_num) for r in page], next_cursor=next_cursor, total=total)
        return JSONResponse(payload.model_dump())

    @v1_endpoint
    async def create_case(request: Request) -> JSONResponse:
        kb = _resolve_shared_kb(ctx, request, capability="case_participate")
        kb_num = kb_number_str(kb) or str(kb.id)
        actor = kb_actor(ctx, request, kb)
        body = await read_v1_json(request, CreateCaseRequest)
        initial_items = [{"item_kind": item.item_kind, "item_id": item.item_id, "note": item.note} for item in body.initial_items]
        conn = dbm.connect_existing(ctx.settings.db_file)
        try:
            created = cases.create_case(conn, kb=kb, actor=actor, title=body.title, summary=body.summary, initial_items=initial_items, agent_id=body.agent_id)
            detail = cases.get_case_detail(conn, kb=kb, case_public_id=int(created["public_id"]))
            conn.commit()
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        return JSONResponse(CaseDetailResponse(case=_case_detail_view(detail, kb_number=kb_num)).model_dump(), status_code=201)

    @v1_endpoint
    async def get_case(request: Request) -> JSONResponse:
        kb = _resolve_shared_kb(ctx, request, capability="read")
        kb_num = kb_number_str(kb) or str(kb.id)
        case_pub = _parse_external_id(str(request.path_params.get("case_id") or ""), code="case_not_found", label="case_id")
        conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
        try:
            detail = cases.get_case_detail(conn, kb=kb, case_public_id=case_pub)
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        return JSONResponse(CaseDetailResponse(case=_case_detail_view(detail, kb_number=kb_num)).model_dump())

    @v1_endpoint
    async def update_case(request: Request) -> JSONResponse:
        kb = _resolve_shared_kb(ctx, request, capability="case_participate")
        kb_num = kb_number_str(kb) or str(kb.id)
        actor = kb_actor(ctx, request, kb)
        case_pub = _parse_external_id(str(request.path_params.get("case_id") or ""), code="case_not_found", label="case_id")
        body = await read_v1_json(request, UpdateCaseRequest)
        conn = dbm.connect_existing(ctx.settings.db_file)
        try:
            updated = cases.update_case(conn, kb=kb, case_public_id=case_pub, actor=actor, title=body.title, summary=body.summary, status=body.status)
            conn.commit()
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        return JSONResponse(CaseSummaryResponse(case=_case_summary_view(updated, kb_number=kb_num)).model_dump())

    @v1_endpoint
    async def add_case_item(request: Request) -> JSONResponse:
        kb = _resolve_shared_kb(ctx, request, capability="case_participate")
        actor = kb_actor(ctx, request, kb)
        case_pub = _parse_external_id(str(request.path_params.get("case_id") or ""), code="case_not_found", label="case_id")
        body = await read_v1_json(request, AddCaseItemRequest)
        conn = dbm.connect_existing(ctx.settings.db_file)
        try:
            item, created = cases.link_case_item(conn, kb=kb, case_public_id=case_pub, actor=actor, item_kind=body.item_kind, item_id=body.item_id, note=body.note, agent_id=body.agent_id)
            detail = cases.get_case_detail(conn, kb=kb, case_public_id=case_pub)
            conn.commit()
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        enriched = next((i for i in detail["items"] if i["item_kind"] == item["item_kind"] and i["item_id"] == item["item_id"]), item)
        return JSONResponse(AddCaseItemResponse(created=created, item=_case_item_view(enriched)).model_dump(), status_code=201 if created else 200)

    @v1_endpoint
    async def remove_case_item(request: Request) -> JSONResponse:
        kb = _resolve_shared_kb(ctx, request, capability="curate")
        actor = kb_actor(ctx, request, kb)
        case_pub = _parse_external_id(str(request.path_params.get("case_id") or ""), code="case_not_found", label="case_id")
        item_kind = str(request.path_params.get("item_kind") or "").strip()
        item_id = str(request.path_params.get("item_id") or "").strip()
        conn = dbm.connect_existing(ctx.settings.db_file)
        try:
            removed = cases.unlink_case_item(conn, kb=kb, case_public_id=case_pub, actor=actor, item_kind=item_kind, item_id=item_id)
            conn.commit()
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        return JSONResponse(RemoveCaseItemResponse(removed=removed).model_dump())

    @v1_endpoint
    async def get_timeline_permissions(request: Request) -> JSONResponse:
        kb = _resolve_shared_kb(ctx, request, capability="read")
        actor = kb_actor(ctx, request, kb)
        origin, host = _origin_and_host(ctx, request)
        agent_id = request.query_params.get("agent_id")
        raw_case = request.query_params.get("case_id")
        case_pub = _parse_external_id(raw_case, code="case_not_found", label="case_id") if raw_case is not None else None
        conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
        try:
            result = cases.evaluate_timeline_permissions(conn, kb=kb, actor=actor, agent_id=agent_id, case_public_id=case_pub, origin=origin, handle_host=host)
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        payload = _timeline_permissions_view(result)
        return JSONResponse(payload.model_dump())

    @v1_endpoint
    async def list_timeline(request: Request) -> JSONResponse:
        kb = _resolve_shared_kb(ctx, request, capability="read")
        kb_num = kb_number_str(kb) or str(kb.id)
        actor = kb_actor(ctx, request, kb)
        origin, _ = _origin_and_host(ctx, request)
        raw_case = request.query_params.get("case_id")
        case_pub = _parse_external_id(raw_case, code="case_not_found", label="case_id") if raw_case is not None else None
        limit = _parse_limit_param(request, default=50, maximum=100)
        max_public_id = _parse_cursor_param(request, "cursor") or _parse_cursor_param(request, "max_id")
        min_public_id = _parse_cursor_param(request, "since_id")
        conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
        try:
            entries = cases.read_timeline(
                conn,
                kb=kb,
                actor=actor,
                case_public_id=case_pub,
                limit=limit + 1,
                max_public_id=max_public_id,
                min_public_id=min_public_id,
                origin=origin,
            )
            if case_pub is not None:
                case_row = cases.kb_cases.get_case_by_public_id(conn, case_pub, kb_id=kb.id)
                total_row = conn.execute(
                    "SELECT COUNT(*) FROM scribe_timeline_entries WHERE kb_id=? AND case_id=? AND deleted_at IS NULL",
                    (kb.id, int(case_row["id"])),
                ).fetchone() if case_row is not None else None
            else:
                total_row = conn.execute(
                    "SELECT COUNT(*) FROM scribe_timeline_entries WHERE kb_id=? AND deleted_at IS NULL",
                    (kb.id,),
                ).fetchone()
            total = int(total_row[0]) if total_row is not None else 0
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        has_more = len(entries) > limit
        page = entries[:limit]
        next_cursor = encode_number_cursor(int(page[-1]["public_id"])) if has_more and page else None
        payload = TimelineListResponse(items=[_timeline_entry_view(e, kb_number=kb_num) for e in page], next_cursor=next_cursor, total=total)
        return JSONResponse(payload.model_dump())

    @v1_endpoint
    async def post_timeline(request: Request) -> JSONResponse:
        kb = _resolve_shared_kb(ctx, request, capability="scribe_post")
        kb_num = kb_number_str(kb) or str(kb.id)
        actor = kb_actor(ctx, request, kb)
        origin, host = _origin_and_host(ctx, request)
        body = await read_v1_json(request, CreateTimelineEntryRequest)
        case_pub = _parse_external_id(body.case_id, code="case_not_found", label="case_id") if body.case_id is not None else None
        parent_pub = _parse_external_id(body.parent_id, code="timeline_parent_not_found", label="parent_id") if body.parent_id is not None else None
        conn = dbm.connect_existing(ctx.settings.db_file)
        try:
            created = cases.post_timeline_entry(
                conn,
                kb=kb,
                actor=actor,
                agent_id=body.agent_id,
                content_text=body.content_text,
                entry_kind=body.entry_kind,
                case_public_id=case_pub,
                parent_public_id=parent_pub,
                media_ids=body.media_ids,
                model_name=body.model_name,
                summary=body.summary,
                metadata=body.metadata,
                origin=origin,
                handle_host=host,
            )
            conn.commit()
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        return JSONResponse(TimelineEntryResponse(entry=_timeline_entry_view(created, kb_number=kb_num)).model_dump(), status_code=201)

    @v1_endpoint
    async def react_timeline(request: Request) -> JSONResponse:
        kb = _resolve_shared_kb(ctx, request, capability="scribe_post")
        actor = kb_actor(ctx, request, kb)
        origin, host = _origin_and_host(ctx, request)
        post_pub = _parse_external_id(str(request.path_params.get("post_id") or ""), code="timeline_entry_not_found", label="post_id")
        body = await read_v1_json(request, ReactTimelineEntryRequest)
        conn = dbm.connect_existing(ctx.settings.db_file)
        try:
            res = cases.react_timeline_entry(
                conn,
                kb=kb,
                actor=actor,
                agent_id=body.agent_id,
                post_public_id=post_pub,
                kind=body.kind,
                remove=body.remove,
                origin=origin,
                handle_host=host,
            )
            conn.commit()
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        payload = ReactTimelineEntryResponse(
            post_number=str(res["post_number"]),
            kind=cast(Literal["like", "announce"], res["kind"]),
            active=bool(res["active"]),
            changed=bool(res["changed"]),
            reactions=_reaction_counts_view(res["reactions"]),
        )
        return JSONResponse(payload.model_dump())

    @v1_endpoint
    async def create_timeline_media(request: Request) -> JSONResponse:
        kb = _resolve_shared_kb(ctx, request, capability="scribe_post")
        actor = kb_actor(ctx, request, kb)
        origin, host = _origin_and_host(ctx, request)
        ctype = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        raw_bytes: bytes | None = None
        spec: dict[str, Any] | None = None
        kind: str = ""
        agent_id: str | None = None
        case_pub: int | None = None
        alt_text = ""

        if ctype == "multipart/form-data":
            form = await request.form(max_part_size=SCRIBE_MEDIA_ENVELOPE_MAX_BYTES)
            kind = str(form.get("kind") or "").strip()
            raw_agent = form.get("agent_id")
            agent_id = str(raw_agent).strip() if isinstance(raw_agent, str) and raw_agent.strip() else None
            if "case_id" in form:
                raw_case = form.get("case_id")
                if not isinstance(raw_case, str):
                    raise V1Error(400, "case_not_found", "Invalid case_id")
                case_pub = _parse_external_id(raw_case.strip(), code="case_not_found", label="case_id")
            raw_alt = form.get("alt_text")
            alt_text = str(raw_alt).strip() if isinstance(raw_alt, str) else ""
            raw_spec = form.get("spec")
            if isinstance(raw_spec, str) and raw_spec.strip():
                try:
                    parsed_spec = json.loads(raw_spec)
                except json.JSONDecodeError as exc:
                    raise V1Error(400, "invalid_media_spec", "spec must be valid JSON") from exc
                if not isinstance(parsed_spec, dict):
                    raise V1Error(400, "invalid_media_spec", "spec must be a JSON object")
                spec = parsed_spec
            upload = form.get("file") or form.get("upload")
            if isinstance(upload, UploadFile):
                raw_bytes = await upload.read()
        else:
            body = await read_v1_json(request, CreateScribeMediaRequest, max_bytes=SCRIBE_MEDIA_ENVELOPE_MAX_BYTES)
            kind = body.kind
            agent_id = body.agent_id
            case_pub = _parse_external_id(body.case_id, code="case_not_found", label="case_id") if body.case_id is not None else None
            alt_text = body.alt_text
            spec = body.spec
            if body.content_base64 is not None:
                try:
                    raw_bytes = base64.b64decode(body.content_base64.encode("ascii"), validate=True)
                except (ValueError, binascii.Error, UnicodeEncodeError) as exc:
                    raise V1Error(400, "invalid_media_base64", "content_base64 must be valid base64") from exc

        conn = dbm.connect_existing(ctx.settings.db_file)
        try:
            asset = await cases.create_scribe_media_for_case(
                conn,
                settings=ctx.settings,
                kb=kb,
                actor=actor,
                kind=kind,
                agent_id=agent_id,
                case_public_id=case_pub,
                raw_bytes=raw_bytes,
                spec=spec,
                alt_text=alt_text,
                origin=origin,
                handle_host=host,
            )
            conn.commit()
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        return JSONResponse(ScribeMediaResponse(media=_scribe_media_view(asset)).model_dump(), status_code=201)

    @v1_endpoint
    async def get_case_digest(request: Request) -> JSONResponse:
        kb = _resolve_shared_kb(ctx, request, capability="read")
        kb_num = kb_number_str(kb) or str(kb.id)
        actor = kb_actor(ctx, request, kb)
        origin, _ = _origin_and_host(ctx, request)
        case_pub = _parse_external_id(str(request.path_params.get("case_id") or ""), code="case_not_found", label="case_id")
        conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
        try:
            digest = cases.build_case_digest(conn, kb=kb, case_public_id=case_pub, actor=actor, origin=origin)
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        payload = _case_digest_view(digest, kb_number=kb_num)
        return JSONResponse(payload.model_dump())

    return {
        "search_accounts": search_accounts,
        "bulk_add_members": bulk_add_members,
        "terminate_scribe_federation": terminate_scribe_federation,
        "list_agents": list_agents,
        "create_agent": create_agent,
        "update_agent": update_agent,
        "delete_agent": delete_agent,
        "list_cases": list_cases,
        "create_case": create_case,
        "get_case": get_case,
        "update_case": update_case,
        "add_case_item": add_case_item,
        "remove_case_item": remove_case_item,
        "get_timeline_permissions": get_timeline_permissions,
        "list_timeline": list_timeline,
        "post_timeline": post_timeline,
        "react_timeline": react_timeline,
        "create_timeline_media": create_timeline_media,
        "get_case_digest": get_case_digest,
    }
