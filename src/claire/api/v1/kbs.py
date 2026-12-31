"""System, identity, knowledge base, and theme endpoints for `/api/v1/*`."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, Literal

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ...accounts import provider_policy as policy
from ...collaboration import auto_contribution, cases, contributions, worldview
from ...core import ids
from ...federation.knowledge import remote_kbs
from ...ingest.active import get_active_jobs, get_primary_active_job, jobs_for_requester
from ...ingest.extraction_mode import available_extraction_modes
from ...notifications import events as notification_events
from ...ops.health import liveness_report
from ...store import auth_db, db as dbm, graph_cache, kb_collab, themes as themes_store
from ...store.knowledge_base import KnowledgeBaseInfo, allowed_seed_kb_ids, embed_mismatch, resolve_seed_entities
from ...store.queries import theme_documents_list, theme_graph_payload, theme_member_shared_kbs, theme_summary
from ...store.vectors import resolve_embed_identity
from ..namespace import kb_base_path, request_namespace
from ..response_cache import DbBodyCache
from ..security import request_auth_scope
from ._context import (
    V1Context,
    enforce_v1_auth_policy,
    kb_decide,
    kb_number_str,
    kb_runtime_context,
    public_origin,
    read_v1_json,
    reject_retired_params,
    require_v1_step_up,
    resolve_kb,
    sees_hidden,
)
from .errors import V1Error, v1_endpoint
from .pagination import decode_number_cursor, encode_number_cursor, paginated_payload, parse_limit
from .schemas import (
    CreateKnowledgeBaseRequest,
    DeleteKnowledgeBasePlan,
    DeleteKnowledgeBaseResponse,
    GraphIntelligenceResponse,
    HealthResponse,
    KnowledgeBaseDetailResponse,
    KnowledgeBaseListResponse,
    KnowledgeBaseStats,
    KnowledgeBaseSummary,
    MeResponse,
    SeedEntity,
    ServerModeInfo,
    ThemeDocumentItem,
    ThemeDocumentListResponse,
    ThemeGraphEdgeItem,
    ThemeGraphEntityItem,
    ThemeGraphResponse,
    ThemeGraphStats,
    ThemeListResponse,
    ThemeMemberKbSummary,
    ThemeSummary,
    UpdateKnowledgeBaseRequest,
)

# Finished bodies of ``GET /themes/{theme_number}/graph``, revalidated via ``db_change_token`` + ``theme_graph_content_token``.
_THEME_GRAPH_BODIES = DbBodyCache()


def _reembed_required(ctx: V1Context, kb: KnowledgeBaseInfo) -> bool:
    if kb.is_shared:
        shared_provider = getattr(ctx.service_pool, "shared_provider", None) or getattr(ctx.service, "provider", None)
        pin = resolve_embed_identity(shared_provider, ctx.settings)
    else:
        try:
            kb_svc = ctx.service_pool.get_service(kb.id)
        except Exception:  # noqa: BLE001
            return False
        provider_ctx = getattr(kb_svc, "provider_context", None)
        if provider_ctx is None:
            pin = resolve_embed_identity(getattr(kb_svc, "provider", None), ctx.settings)
        elif getattr(provider_ctx, "provider", "") in ("", "none"):
            return False
        else:
            pin = resolve_embed_identity(SimpleNamespace(name=provider_ctx.provider, embed_model=provider_ctx.embed_model), ctx.settings)
    conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
    try:
        row = conn.execute("SELECT embed_provider, embed_model FROM knowledge_bases WHERE id=?", (kb.id,)).fetchone()
    except Exception:  # noqa: BLE001
        row = None
    finally:
        conn.close()
    if row is None:
        return False
    fresh = KnowledgeBaseInfo(
        id=kb.id,
        seq=kb.seq,
        label=kb.label,
        embed_provider=str(row[0] or ""),
        embed_model=str(row[1] or ""),
    )
    return embed_mismatch(fresh, pin.provider, pin.model)


def _kb_summary(
    ctx: V1Context,
    request: Request,
    kb: KnowledgeBaseInfo,
    *,
    role: str | None = None,
    membership_state: str | None = None,
    origin: str,
) -> KnowledgeBaseSummary:
    settings_view = kb_decide(ctx, request, kb, "settings") == "allow"
    principal = enforce_v1_auth_policy(request)
    include_hidden = (principal.account_id == kb.account_id) if kb.is_personal else (kb_decide(ctx, request, kb, "review") == "allow")
    t_stats = {"documents": 0, "entities": 0, "relations": 0}
    eff_ktype: Literal["real", "fictional"] | None = None
    abs_db = ctx.theme_mgr.get_settings_for_kb(kb.id, ctx.settings).db_file
    if abs_db.is_file():
        conn = dbm.connect_existing(abs_db, readonly=True)
        try:
            t_stats = theme_summary(conn, include_hidden=include_hidden, kb_id=kb.id)
            try:
                eff_ktype = worldview.kb_knowledge_type(conn, kb.id)
            except (LookupError, ValueError):
                eff_ktype = None
        finally:
            conn.close()

    active_moderators: int | None = None
    reembed: bool | None = None
    ga_id: str | None = None
    if settings_view:
        ga_id = kb.ga_measurement_id
        reembed = _reembed_required(ctx, kb)
        if kb.is_shared:
            conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
            try:
                active_moderators = len(kb_collab.active_moderators(conn, kb.id))
            finally:
                conn.close()

    url = f"{origin}{kb_base_path(kb.number)}" if (kb.is_shared and kb.number is not None) else None
    ktype = kb.knowledge_type if kb.knowledge_type in ("real", "fictional") else None
    if eff_ktype is None and kb.is_shared:
        # The registry row of the shared knowledge base when its database file was not read. A personal knowledge base has no knowledge type: it stays None (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md U1), with no default (U10).
        registry_type = kb.effective_knowledge_type if kb.effective_knowledge_type in ("real", "fictional") else ktype
        eff_ktype = "real" if registry_type == "real" else ("fictional" if registry_type == "fictional" else None)
    return KnowledgeBaseSummary(
        number=kb_number_str(kb),
        label=kb.label,
        description=kb.description,
        is_personal=bool(kb.is_personal),
        is_shared=bool(kb.is_shared),
        is_public=bool(kb.is_public),
        knowledge_type=ktype,  # type: ignore[arg-type]
        effective_knowledge_type=eff_ktype,
        join_policy=kb.join_policy,
        state=kb.state,
        presentation_enabled=bool(kb.presentation_enabled),
        seed_entities=[SeedEntity(**item) for item in kb.seed_entities],
        url=url,
        role=role,
        membership_state=membership_state,
        stats=KnowledgeBaseStats(
            documents=int(t_stats.get("documents", 0)),
            entities=int(t_stats.get("entities", 0)),
            relations=int(t_stats.get("relations", 0)),
        ),
        created_at=float(kb.created_at),
        updated_at=float(kb.updated_at),
        archived_at=float(kb.archived_at) if kb.archived_at is not None else None,
        embed_provider=kb.embed_provider,
        embed_model=kb.embed_model,
        ga_measurement_id=ga_id,
        reembed_required=reembed,
        active_moderators=active_moderators,
        scribe_federation_state=kb.scribe_federation_state if kb.scribe_federation_state in ("disabled", "active", "terminated") else "disabled",  # type: ignore[arg-type]
        scribe_note_visibility=kb.scribe_note_visibility if kb.scribe_note_visibility in ("public", "unlisted", "followers", "kb") else None,  # type: ignore[arg-type]
        scribe_federation_scope=kb.scribe_federation_scope if kb.scribe_federation_scope in ("local_only", "external_allowed") else "local_only",  # type: ignore[arg-type]
        scribe_terminated_at=float(kb.scribe_terminated_at) if kb.scribe_terminated_at is not None else None,
    )


def _after_kb_founded(ctx: V1Context, kb_id: int, founder_account_id: int) -> None:
    conn = dbm.connect_existing(ctx.settings.db_file)
    try:
        granted = auto_contribution.grant_mutual_collaborators(conn, kb_id=kb_id, founder_account_id=founder_account_id)
        conn.commit()
        if granted:
            notification_events.kb_role_given(
                ctx.settings.db_file,
                kb_id=kb_id,
                account_ids=granted,
                role="collaborator",
                actor_account_id=founder_account_id,
            )
        made = auto_contribution.run_all(conn, origin=contributions.canonical_origin(ctx.settings))
    finally:
        conn.close()
    if made:
        _run_all_merge_jobs(ctx)


def _run_all_merge_jobs(ctx: V1Context) -> None:
    conn = dbm.connect_existing(ctx.settings.db_file)
    try:
        contributions.run_pending_merge_jobs(
            conn,
            lambda kb_id: ctx.service_pool.get_service(kb_id).provider,
            lambda kb_id: ctx.theme_mgr.get_settings_for_kb(kb_id, ctx.settings),
        )
    finally:
        conn.close()


def build_kb_handlers(ctx: V1Context) -> dict[str, Any]:
    """Build Starlette route handlers for system, KB, and theme v1 endpoints."""

    @v1_endpoint
    async def health(request: Request) -> JSONResponse:
        del request
        report = await asyncio.to_thread(liveness_report, ctx.settings)
        ok = bool(report.get("ok"))
        body = HealthResponse(ok=ok, api_version="v1", database="ok" if ok else "unavailable")
        return JSONResponse(body.model_dump(), status_code=200 if ok else 503)

    @v1_endpoint
    async def me(request: Request) -> JSONResponse:
        principal = enforce_v1_auth_policy(request)
        if principal.is_anonymous or principal.account_id is None:
            raise V1Error(401, "authentication_required", "Authentication required")
        scope = request_auth_scope(request) or principal.scope
        if scope not in ("owner", "write", "readonly"):
            raise V1Error(401, "authentication_required", "Authentication required")
        try:
            mode = request_namespace(request).mode
        except Exception:
            mode = "single"
        relation = "owner" if scope == "owner" else "delegate"
        is_admin = bool(principal.server_role == "admin" and scope == "owner")
        body = MeResponse(
            scope=scope,  # type: ignore[arg-type]
            server=ServerModeInfo(mode=mode),  # type: ignore[arg-type]
            relation=relation,  # type: ignore[arg-type]
            is_admin=is_admin,
        )
        return JSONResponse(body.model_dump())

    @v1_endpoint
    async def list_kbs(request: Request) -> JSONResponse:
        principal = enforce_v1_auth_policy(request)
        reject_retired_params(request)
        params = request.query_params
        knowledge_type = params.get("knowledge_type")
        if knowledge_type is not None and knowledge_type not in ("real", "fictional"):
            raise V1Error(400, "invalid_knowledge_type", "knowledge_type must be 'real' or 'fictional'")
        joined_raw = params.get("joined")
        if joined_raw is not None and joined_raw not in ("true", "false"):
            raise V1Error(400, "invalid_joined", "joined must be 'true' or 'false'")
        joined = joined_raw == "true"
        try:
            limit = parse_limit(params.get("limit"), default=50, minimum=1, maximum=100)
        except ValueError as exc:
            raise V1Error(400, "invalid_limit", "limit must be an integer between 1 and 100") from exc
        raw_cursor = params.get("cursor")
        cursor_number: int | None = None
        if raw_cursor:
            try:
                cursor_number = decode_number_cursor(raw_cursor)
            except ValueError as exc:
                raise V1Error(400, "invalid_cursor", "Invalid pagination cursor") from exc
        origin = public_origin(ctx, request)

        def _build() -> KnowledgeBaseListResponse:
            shared = ctx.theme_mgr.list_shared_kbs(knowledge_type=knowledge_type)
            roles: dict[int, str] = {}
            states: dict[int, str] = {}
            if principal.account_id is not None:
                conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
                try:
                    roles = kb_collab.account_memberships(conn, principal.account_id, state="active")
                    states = kb_collab.account_membership_states(conn, principal.account_id)
                finally:
                    conn.close()
            if joined:
                shared = [kb for kb in shared if kb.id in roles]
            total = len(shared)
            filtered = [kb for kb in shared if cursor_number is None or (kb.number or 0) < cursor_number]
            page_kbs = filtered[:limit]
            has_more = len(filtered) > limit
            items = [
                _kb_summary(ctx, request, kb, role=roles.get(kb.id), membership_state=states.get(kb.id), origin=origin)
                for kb in page_kbs
            ]
            next_cursor = None
            if has_more and page_kbs and page_kbs[-1].number is not None:
                next_cursor = encode_number_cursor(int(page_kbs[-1].number))

            personal_summary: KnowledgeBaseSummary | None = None
            if principal.account_id is not None and knowledge_type is None and not joined:
                try:
                    personal_kb = ctx.theme_mgr.personal_kb_for(principal.account_id)
                except Exception:  # noqa: BLE001
                    personal_kb = None
                if personal_kb is not None and kb_decide(ctx, request, personal_kb, "read") == "allow":
                    personal_summary = _kb_summary(ctx, request, personal_kb, origin=origin)
            return KnowledgeBaseListResponse.model_validate(
                {
                    **paginated_payload(items, next_cursor=next_cursor, total=total),
                    "personal_kb": personal_summary,
                }
            )

        payload = await asyncio.to_thread(_build)
        return JSONResponse(payload.model_dump(exclude_none=False))

    @v1_endpoint
    async def create_kb(request: Request) -> JSONResponse:
        principal = enforce_v1_auth_policy(request)
        reject_retired_params(request)
        if principal.account_id is None or principal.is_anonymous:
            raise V1Error(401, "authentication_required", "Authentication required")
        body = await read_v1_json(request, CreateKnowledgeBaseRequest)
        label = body.label.strip()
        if not label:
            raise V1Error(400, "invalid_label", "label is required")
        if body.contributor_role == "collaborator":
            require_v1_step_up(principal)
        if not body.is_public:
            raise V1Error(400, "invalid_request", "a shared knowledge base is always public")
        resolved_seeds: list[dict[str, Any]] | None = None
        if body.seed_entities is not None:
            raw_seeds = [item.model_dump(exclude_none=True) for item in body.seed_entities]

            def _resolve_create_seeds() -> list[dict[str, Any]]:
                conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
                try:
                    pool = allowed_seed_kb_ids(conn, account_id=principal.account_id)
                    return list(resolve_seed_entities(conn, raw_seeds, allowed_kb_ids=pool))
                finally:
                    conn.close()

            try:
                resolved_seeds = await asyncio.to_thread(_resolve_create_seeds)
            except ValueError as exc:
                code = str(exc) if str(exc) in ("seed_entities_invalid", "seed_entities_too_many", "seed_entity_not_found") else "invalid_request"
                raise V1Error(400, code, code) from exc
        try:
            kb = await asyncio.to_thread(
                cases.create_shared_kb_with_contributors,
                ctx.theme_mgr,
                label=label,
                description=body.description.strip(),
                ga_measurement_id=body.ga_measurement_id.strip(),
                presentation_enabled=body.presentation_enabled,
                founder_account_id=int(principal.account_id),
                knowledge_type=body.knowledge_type,
                seed_entities=resolved_seeds,
                contributor_accounts=body.contributor_accounts,
                copy_members_from_kbs=body.copy_members_from_kbs,
                contributor_role=body.contributor_role,
                scribe_federation=body.scribe_federation,
                scribe_note_visibility=body.scribe_note_visibility,
                scribe_federation_scope=body.scribe_federation_scope,
            )
        except cases.CaseServiceError as exc:
            raise V1Error(exc.status, exc.code, exc.message, details=exc.details) from exc
        await asyncio.to_thread(_after_kb_founded, ctx, kb.id, int(principal.account_id))
        origin = public_origin(ctx, request)
        summary = await asyncio.to_thread(_kb_summary, ctx, request, kb, role="moderator", membership_state="active", origin=origin)
        resp = KnowledgeBaseDetailResponse(knowledge_base=summary)
        return JSONResponse(resp.model_dump(exclude_none=True), status_code=201)

    @v1_endpoint
    async def get_kb(request: Request) -> JSONResponse:
        kb = resolve_kb(ctx, request, capability="read")
        _, kb_settings, kb_svc = kb_runtime_context(ctx, request, kb)
        origin = public_origin(ctx, request)
        scope = request_auth_scope(request)

        def _build() -> KnowledgeBaseDetailResponse:
            role: str | None = None
            m_state: str | None = None
            principal = enforce_v1_auth_policy(request)
            if kb.is_shared and principal.account_id is not None:
                conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
                try:
                    role = kb_collab.account_memberships(conn, principal.account_id, state="active").get(kb.id)
                    m_state = kb_collab.account_membership_states(conn, principal.account_id).get(kb.id)
                finally:
                    conn.close()
            summary = _kb_summary(ctx, request, kb, role=role, membership_state=m_state, origin=origin)
            ingest_effort: dict[str, Any] | None = None
            extraction_modes: list[Literal["provider", "client"]] | None = None
            ingesting: bool | None = None
            active_jobs: list[dict[str, Any]] | None = None
            if scope in ("owner", "write"):
                ingest_effort = policy.describe_ingest_effort_options(
                    getattr(kb_svc, "s", kb_settings),
                    ctx=getattr(kb_svc, "provider_context", None),
                    provider_error=getattr(kb_svc, "provider_error", None),
                )
                raw_modes = available_extraction_modes(
                    getattr(kb_svc, "s", kb_settings),
                    ctx=getattr(kb_svc, "provider_context", None),
                    provider_error=getattr(kb_svc, "provider_error", None),
                )
                extraction_modes = ["provider" if m == "provider" else "client" for m in raw_modes if m in ("provider", "client")]
                own_account_id = principal.account_id if scope != "anonymous" else None
                jobs = [job for job in jobs_for_requester(get_active_jobs(kb_settings.data_dir), account_id=own_account_id, kb_id=kb.id, sees_kb_jobs=sees_hidden(ctx, request, kb)) if int(job.get("kb_id") or 0) == kb.id]
                primary = get_primary_active_job(kb_settings.data_dir, kb_id=kb.id, jobs=jobs)
                active_jobs = jobs
                ingesting = bool(primary.get("active")) if primary else False
            return KnowledgeBaseDetailResponse(
                knowledge_base=summary,
                ingest_effort=ingest_effort,
                extraction_modes=extraction_modes,
                ingesting=ingesting,
                active_jobs=active_jobs,
            )

        resp = await asyncio.to_thread(_build)
        return JSONResponse(resp.model_dump(exclude_none=True))

    @v1_endpoint
    async def update_kb(request: Request) -> JSONResponse:
        principal = enforce_v1_auth_policy(request)
        kb = resolve_kb(ctx, request, capability="settings")
        body = await read_v1_json(request, UpdateKnowledgeBaseRequest)
        worldview_override = bool(body.worldview_override)
        reason = body.reason
        updates: dict[str, Any] = {}
        for field_name in body.model_fields_set:
            if field_name in ("worldview_override", "reason"):
                continue
            val = getattr(body, field_name)
            if val is None and field_name != "seed_entities":
                raise V1Error(400, f"{field_name}_invalid", f"{field_name} must not be null")
            updates[field_name] = val
        if not updates:
            raise V1Error(400, "invalid_request", "At least one updatable field is required")
        if kb.is_shared and principal.server_role != "admin":
            refused = sorted(set(updates) & {"ga_measurement_id", "presentation_enabled"})
            if refused:
                raise V1Error(403, f"{refused[0]}_admin_only", f"{refused[0]} can only be changed by an admin")

        def _read_old_effective() -> Literal["real", "fictional"] | None:
            # The knowledge type before the change. A personal knowledge base has none (U1); a shared knowledge base without a valid type gives None, with no default (U10), and ``update_kb`` of the store refuses a type change of it.
            if kb.is_personal:
                return None
            if ctx.settings.db_file.is_file():
                conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
                try:
                    return worldview.kb_knowledge_type(conn, kb.id)
                except (LookupError, ValueError):
                    pass
                finally:
                    conn.close()
            registry_type = kb.effective_knowledge_type if kb.effective_knowledge_type in ("real", "fictional") else kb.knowledge_type
            return "real" if registry_type == "real" else ("fictional" if registry_type == "fictional" else None)

        old_effective = await asyncio.to_thread(_read_old_effective)
        if worldview_override and principal.server_role != "admin":
            raise V1Error(
                403,
                "worldview_firewall_admin_only",
                "Only a server administrator may override the worldview firewall",
                details={"source_worldview": old_effective, "target_worldview": updates.get("knowledge_type") or old_effective, "operation": "update_kb"},
            )
        override_used = False
        cleaned_reason: str | None = None
        update_kwargs = dict(updates)
        if kb.is_shared and old_effective == "fictional" and updates.get("knowledge_type") == "real":
            if principal.server_role != "admin":
                raise V1Error(
                    403,
                    "worldview_firewall_blocked",
                    "Fictional knowledge bases cannot transition to real without an admin override",
                    details={"source_worldview": "fictional", "target_worldview": "real", "operation": "update_kb"},
                )
            if not worldview_override:
                raise V1Error(
                    409,
                    "worldview_override_required",
                    "Transitioning a fictional knowledge base to real requires worldview_override=true and a non-empty reason",
                    details={"source_worldview": "fictional", "target_worldview": "real", "operation": "update_kb"},
                )
            require_v1_step_up(principal)
            try:
                cleaned_reason = worldview.validate_override_reason(reason)
            except worldview.WorldviewFirewallError as exc:
                raise V1Error(
                    exc.status_code,
                    exc.code,
                    str(exc),
                    details={"source_worldview": "fictional", "target_worldview": "real", "operation": "update_kb"},
                ) from exc
            override_used = True
            update_kwargs.update(
                {
                    "allow_worldview_override": True,
                    "actor_account_id": int(principal.account_id) if principal.account_id is not None else None,
                    "reason": cleaned_reason,
                    "operation": "update_kb",
                }
            )
        if "seed_entities" in updates and updates["seed_entities"] is not None:
            if kb.is_personal:
                raise V1Error(400, "kb_shared_only", "seed_entities is only supported on shared knowledge bases")
            assert body.seed_entities is not None
            raw_patch_seeds = [item.model_dump(exclude_none=True) for item in body.seed_entities]

            def _resolve_patch_seeds() -> list[dict[str, Any]]:
                conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
                try:
                    pool = allowed_seed_kb_ids(conn, account_id=principal.account_id, target_kb_id=kb.id)
                    return list(resolve_seed_entities(conn, raw_patch_seeds, allowed_kb_ids=pool))
                finally:
                    conn.close()

            try:
                update_kwargs["seed_entities"] = await asyncio.to_thread(_resolve_patch_seeds)
            except ValueError as exc:
                code = str(exc) if str(exc) in ("seed_entities_invalid", "seed_entities_too_many", "seed_entity_not_found") else "invalid_request"
                raise V1Error(400, code, code) from exc
        try:
            updated = await asyncio.to_thread(ctx.theme_mgr.update_kb, kb.id, **update_kwargs)
        except worldview.WorldviewFirewallError as exc:
            raise V1Error(exc.status_code, exc.code, str(exc), details=exc.to_details()) from exc
        except KeyError as exc:
            raise V1Error(404, "not_found", "Knowledge base not found") from exc
        except ValueError as exc:
            msg = str(exc)
            if msg == "scribe_federation_terminated":
                raise V1Error(409, "scribe_federation_terminated", "Scribe Federation has been terminated and cannot be restarted") from exc
            if msg == "scribe_federation_use_terminate":
                raise V1Error(409, "scribe_federation_use_terminate", "Use /scribe-federation/terminate to irreversibly stop Scribe Federation") from exc
            code = msg if msg in ("seed_entities_invalid", "seed_entities_too_many", "seed_entity_not_found", "scribe_note_visibility_required", "scribe_note_visibility_invalid", "scribe_federation_scope_invalid") else "invalid_request"
            raise V1Error(400, code, msg) from exc
        if updated.is_shared:
            def _log_mod() -> None:
                conn = dbm.connect_existing(ctx.settings.db_file)
                try:
                    if override_used:
                        kb_collab.log_moderation(
                            conn,
                            kb_id=updated.id,
                            actor_account_id=principal.account_id,
                            action="worldview_override",
                            target=f"{old_effective}->real",
                            reason=cleaned_reason or "",
                        )
                        other_fields = sorted(set(updates) - {"knowledge_type"})
                        if other_fields:
                            kb_collab.log_moderation(
                                conn,
                                kb_id=updated.id,
                                actor_account_id=principal.account_id,
                                action="settings",
                                target=",".join(other_fields),
                            )
                    else:
                        kb_collab.log_moderation(
                            conn,
                            kb_id=updated.id,
                            actor_account_id=principal.account_id,
                            action="settings",
                            target=",".join(sorted(updates)),
                        )
                    conn.commit()
                    if "seed_entities" in updates:
                        made = auto_contribution.run_all(conn, origin=contributions.canonical_origin(ctx.settings))
                        if made:
                            contributions.run_pending_merge_jobs(
                                conn,
                                lambda kb_id: ctx.service_pool.get_service(kb_id).provider,
                                lambda kb_id: ctx.theme_mgr.get_settings_for_kb(kb_id, ctx.settings),
                            )
                finally:
                    conn.close()
                if override_used and principal.account_id is not None:
                    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(ctx.settings.data_dir))
                    try:
                        auth_db.record_admin_audit(
                            auth_conn,
                            actor_account_id=int(principal.account_id),
                            action="kb_worldview_override",
                            detail={
                                "kb_id": updated.id,
                                "kb_number": kb_number_str(updated),
                                "from_worldview": old_effective,
                                "to_worldview": "real",
                                "operation": "update_kb",
                                "reason": cleaned_reason,
                            },
                        )
                    finally:
                        auth_conn.close()

            await asyncio.to_thread(_log_mod)
        origin = public_origin(ctx, request)
        summary = await asyncio.to_thread(_kb_summary, ctx, request, updated, origin=origin)
        resp = KnowledgeBaseDetailResponse(knowledge_base=summary)
        return JSONResponse(resp.model_dump(exclude_none=True))

    @v1_endpoint
    async def delete_kb(request: Request) -> JSONResponse:
        principal = enforce_v1_auth_policy(request)
        kb = resolve_kb(ctx, request, capability="delete")
        raw_apply = request.query_params.get("apply")
        if raw_apply not in (None, "true", "false"):
            raise V1Error(400, "invalid_apply", "apply must be 'true' or 'false'")
        if kb.is_personal:
            raise V1Error(400, "kb_personal_cannot_delete", "Personal knowledge bases cannot be deleted")

        def _plan() -> DeleteKnowledgeBasePlan:
            conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
            try:
                counts = theme_summary(conn, include_hidden=True, kb_id=kb.id)
                members = conn.execute("SELECT COUNT(*) FROM kb_memberships WHERE kb_id=?", (kb.id,)).fetchone()[0]
                contribs = conn.execute("SELECT COUNT(*) FROM kb_contributions WHERE kb_id=?", (kb.id,)).fetchone()[0]
                return DeleteKnowledgeBasePlan(
                    documents=int(counts["documents"]),
                    entities=int(counts["entities"]),
                    relations=int(counts["relations"]),
                    members=int(members),
                    contributions=int(contribs),
                )
            finally:
                conn.close()

        origin = public_origin(ctx, request)
        plan = await asyncio.to_thread(_plan)
        summary_before = await asyncio.to_thread(_kb_summary, ctx, request, kb, origin=origin)
        if raw_apply != "true":
            resp = DeleteKnowledgeBaseResponse(applied=False, knowledge_base=summary_before, would_delete=plan)
            return JSONResponse(resp.model_dump(exclude_none=True))

        try:
            deleted = await asyncio.to_thread(ctx.theme_mgr.delete_kb, kb.id, purge=True)
        except ValueError as exc:
            raise V1Error(400, "invalid_request", str(exc)) from exc
        if hasattr(ctx.service_pool, "remove_service"):
            ctx.service_pool.remove_service(deleted.id)
        actor_id = principal.account_id
        if actor_id is not None:
            def _audit() -> None:
                auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(ctx.settings.data_dir))
                try:
                    auth_db.record_admin_audit(
                        auth_conn,
                        actor_account_id=actor_id,
                        action="kb_delete",
                        detail={"kb_number": kb_number_str(deleted), "deleted": plan.model_dump()},
                    )
                finally:
                    auth_conn.close()

            await asyncio.to_thread(_audit)
        resp = DeleteKnowledgeBaseResponse(applied=True, knowledge_base=summary_before, would_delete=plan)
        return JSONResponse(resp.model_dump(exclude_none=True))

    @v1_endpoint
    async def list_themes(request: Request) -> JSONResponse:
        enforce_v1_auth_policy(request)
        reject_retired_params(request)
        params = request.query_params
        knowledge_type = params.get("knowledge_type")
        if knowledge_type is not None and knowledge_type not in ("real", "fictional"):
            raise V1Error(400, "invalid_knowledge_type", "knowledge_type must be 'real' or 'fictional'")
        try:
            limit = parse_limit(params.get("limit"), default=50, minimum=1, maximum=100)
        except ValueError as exc:
            raise V1Error(400, "invalid_limit", "limit must be an integer between 1 and 100") from exc
        raw_cursor = params.get("cursor")
        cursor_number: int | None = None
        if raw_cursor:
            try:
                cursor_number = decode_number_cursor(raw_cursor)
            except ValueError as exc:
                raise V1Error(400, "invalid_cursor", "Invalid pagination cursor") from exc
        origin = public_origin(ctx, request)

        def _build() -> ThemeListResponse:
            conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
            try:
                rows = themes_store.list_themes(conn, knowledge_type=knowledge_type)
                remote_ids = {kb.id for kb in remote_kbs.list_all(conn)}
                sorted_rows = sorted(rows, key=lambda r: int(r["number"]), reverse=True)
                total = len(sorted_rows)
                filtered = [r for r in sorted_rows if cursor_number is None or int(r["number"]) < cursor_number]
                page_rows = filtered[:limit]
                has_more = len(filtered) > limit
                items: list[ThemeSummary] = []
                for row in page_rows:
                    num_int = int(row["number"])
                    num_str = ids.format_public_id(num_int)
                    ktype_lit: Literal["real", "fictional"] = "fictional" if str(row["knowledge_type"]) == "fictional" else "real"
                    items.append(
                        ThemeSummary(
                            number=num_str,
                            url=f"{origin}/themes/{num_str}",
                            label=str(row["label"]),
                            description=str(row["description"] or ""),
                            knowledge_type=ktype_lit,
                            state=str(row["state"]),
                            knowledge_bases=len(themes_store.theme_members(conn, int(row["id"]))),
                            remote_knowledge_bases=sum(
                                1
                                for m in themes_store.remote_members(conn, theme_id=int(row["id"]))
                                if int(m["remote_kb_id"]) in remote_ids
                            ),
                        )
                    )
                next_cursor = encode_number_cursor(int(page_rows[-1]["number"])) if (has_more and page_rows) else None
                return ThemeListResponse.model_validate(paginated_payload(items, next_cursor=next_cursor, total=total))
            finally:
                conn.close()

        payload = await asyncio.to_thread(_build)
        return JSONResponse(payload.model_dump())

    @v1_endpoint
    async def list_theme_documents(request: Request) -> JSONResponse:
        enforce_v1_auth_policy(request)
        reject_retired_params(request)
        params = request.query_params
        raw_theme = str(request.path_params.get("theme_number") or "").strip()
        try:
            theme_num_int = ids.parse_public_id(raw_theme)
        except ValueError as exc:
            raise V1Error(404, "theme_not_found", "Theme not found") from exc
        kb_filter = (params.get("kb") or "").strip() or None
        q = (params.get("q") or "").strip()
        if len(q) > 200:
            raise V1Error(400, "invalid_query", "q must be 200 characters or less")
        try:
            limit = parse_limit(params.get("limit"), default=50, minimum=1, maximum=300)
        except ValueError as exc:
            raise V1Error(400, "invalid_limit", "limit must be an integer between 1 and 300") from exc
        before = (params.get("before") or "").strip() or None
        if before:
            try:
                dbm.decode_documents_cursor(before)
            except ValueError as exc:
                raise V1Error(400, "invalid_cursor", "before must be <fetched_at>:<id>") from exc

        def _build() -> ThemeDocumentListResponse | None:
            conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
            try:
                theme = themes_store.get_theme_by_number(conn, theme_num_int)
                if theme is None or str(theme["state"] or "") != "active":
                    return None
                data = theme_documents_list(conn, int(theme["id"]), q=q, kb_number=kb_filter, limit=limit, before=before)
                num_str = ids.format_public_id(int(theme["number"]))
                ktype: Literal["real", "fictional"] = "fictional" if str(theme["knowledge_type"] or "") == "fictional" else "real"
                members = [ThemeMemberKbSummary(kb_number=m["kb_number"], label=m["label"], description=m["description"], knowledge_type=m["knowledge_type"], documents=m["documents"], entities=m["entities"], url=m["url"]) for m in data["knowledge_bases"]]
                docs = [ThemeDocumentItem(**d) for d in data["documents"]]
                return ThemeDocumentListResponse(theme_number=num_str, theme_label=str(theme["label"]), knowledge_type=ktype, documents=docs, total=int(data["total"]), next_before=data["next_before"], knowledge_bases=members)
            finally:
                conn.close()

        payload = await asyncio.to_thread(_build)
        if payload is None:
            raise V1Error(404, "theme_not_found", "Theme not found")
        return JSONResponse(payload.model_dump())

    @v1_endpoint
    async def get_theme_graph(request: Request) -> Response:
        principal = enforce_v1_auth_policy(request)
        reject_retired_params(request)
        params = request.query_params
        raw_theme = str(request.path_params.get("theme_number") or "").strip()
        try:
            theme_num_int = ids.parse_public_id(raw_theme)
        except ValueError as exc:
            raise V1Error(404, "theme_not_found", "Theme not found") from exc
        kb_filter = (params.get("kb") or "").strip() or None
        try:
            max_nodes = parse_limit(params.get("max_nodes"), default=600, minimum=1, maximum=1200)
        except ValueError as exc:
            raise V1Error(400, "invalid_max_nodes", "max_nodes must be an integer between 1 and 1200") from exc
        raw_layers = (params.get("layers") or "").strip().lower()
        if not raw_layers or raw_layers in ("0", "false"):
            include_layers = False
        elif raw_layers in ("1", "true"):
            include_layers = True
        else:
            raise V1Error(400, "invalid_layers", "layers must be 0 or 1")
        try:
            max_remote_layers = parse_limit(params.get("max_remote_layers"), default=3, minimum=1, maximum=5)
        except ValueError as exc:
            raise V1Error(400, "invalid_max_remote_layers", "max_remote_layers must be an integer between 1 and 5") from exc
        try:
            max_remote_nodes = parse_limit(params.get("max_remote_nodes"), default=48, minimum=1, maximum=100)
        except ValueError as exc:
            raise V1Error(400, "invalid_max_remote_nodes", "max_remote_nodes must be an integer between 1 and 100") from exc

        from .graph import serialize_portal_payload

        db_token = dbm.db_change_token(ctx.settings.db_file)
        body_key = (
            "theme_graph",
            str(ctx.settings.db_file),
            int(theme_num_int),
            kb_filter or "",
            int(max_nodes),
            bool(include_layers),
            int(max_remote_layers),
            int(max_remote_nodes),
            principal.account_id if include_layers else None,
        )
        cached_peek = _THEME_GRAPH_BODIES.peek(db_token, body_key)
        if cached_peek is not None:
            return Response(cached_peek, media_type="application/json")

        def _resolve_or_render() -> bytes | None:
            def _revalidate() -> str | None:
                conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
                try:
                    theme = themes_store.get_theme_by_number(conn, theme_num_int)
                    if theme is None or str(theme["state"] or "") != "active":
                        return None
                    members_meta = theme_member_shared_kbs(conn, int(theme["id"]))
                    return dbm.theme_graph_content_token_from_conn(
                        conn,
                        int(theme["id"]),
                        [int(m["id"]) for m in members_meta],
                        include_layers=include_layers,
                    )
                finally:
                    conn.close()

            cached = _THEME_GRAPH_BODIES.get_or_revalidate(db_token, body_key, _revalidate)
            if cached is not None:
                return cached

            conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
            try:
                conn.execute("BEGIN")
                theme = themes_store.get_theme_by_number(conn, theme_num_int)
                if theme is None or str(theme["state"] or "") != "active":
                    return None
                theme_id = int(theme["id"])
                members_meta = theme_member_shared_kbs(conn, theme_id)
                sec_token = dbm.theme_graph_content_token_from_conn(
                    conn,
                    theme_id,
                    [int(m["id"]) for m in members_meta],
                    include_layers=include_layers,
                )
                data = theme_graph_payload(
                    conn,
                    theme_id,
                    kb_number=kb_filter,
                    max_nodes=max_nodes,
                    include_layers=include_layers,
                    max_remote_layers=max_remote_layers,
                    max_remote_nodes=max_remote_nodes,
                    viewer_account_id=principal.account_id,
                )
                num_str = ids.format_public_id(int(theme["number"]))
                ktype: Literal["real", "fictional"] = "fictional" if str(theme["knowledge_type"] or "") == "fictional" else "real"
                members = [ThemeMemberKbSummary(kb_number=m["kb_number"], label=m["label"], description=m["description"], knowledge_type=m["knowledge_type"], documents=m["documents"], entities=m["entities"], url=m["url"]) for m in data["knowledge_bases"]]
                nodes = [ThemeGraphEntityItem(**n) for n in data["nodes"]]
                edges = [ThemeGraphEdgeItem(**e) for e in data["edges"]]
                stats = ThemeGraphStats(**data["stats"])
                layers_out = None
                bridges_out = None
                if include_layers:
                    layers_out, bridges_out = serialize_portal_payload({"layers": data.get("layers") or [], "bridges": data.get("bridges") or []})
                resp = ThemeGraphResponse(
                    theme_number=num_str,
                    theme_label=str(theme["label"]),
                    knowledge_type=ktype,
                    nodes=nodes,
                    edges=edges,
                    stats=stats,
                    knowledge_bases=members,
                    layers=layers_out,
                    bridges=bridges_out,
                )
            finally:
                try:
                    conn.rollback()
                except Exception:  # noqa: BLE001
                    pass
                conn.close()

            out = resp.model_dump()
            if not include_layers:
                out.pop("layers", None)
                out.pop("bridges", None)
            rendered = bytes(JSONResponse(out).body)
            _THEME_GRAPH_BODIES.put(db_token, body_key, rendered, secondary_token=sec_token)
            return rendered

        body = await asyncio.to_thread(_resolve_or_render)
        if body is None:
            raise V1Error(404, "theme_not_found", "Theme not found")
        return Response(body, media_type="application/json")

    @v1_endpoint
    async def get_theme_graph_intelligence(request: Request) -> JSONResponse:
        enforce_v1_auth_policy(request)
        reject_retired_params(request)
        params = request.query_params
        raw_theme = str(request.path_params.get("theme_number") or "").strip()
        try:
            theme_num_int = ids.parse_public_id(raw_theme)
        except ValueError as exc:
            raise V1Error(404, "theme_not_found", "Theme not found") from exc
        kb_filter = (params.get("kb") or "").strip() or None
        try:
            max_nodes = parse_limit(params.get("max_nodes"), default=600, minimum=1, maximum=1200)
        except ValueError as exc:
            raise V1Error(400, "invalid_max_nodes", "max_nodes must be an integer between 1 and 1200") from exc

        def _load() -> GraphIntelligenceResponse | None:
            conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
            try:
                theme = themes_store.get_theme_by_number(conn, theme_num_int)
                if theme is None or str(theme["state"] or "") != "active":
                    return None
                theme_id = int(theme["id"])
            finally:
                conn.close()
            raw = graph_cache.get_theme_graph_intelligence(
                ctx.settings.db_file,
                ctx.settings.data_dir,
                theme_id=theme_id,
                kb_number=kb_filter,
                max_nodes=max_nodes,
            )
            return GraphIntelligenceResponse.model_validate(raw)

        payload = await asyncio.to_thread(_load)
        if payload is None:
            raise V1Error(404, "theme_not_found", "Theme not found")
        return JSONResponse(payload.model_dump())

    return {
        "health": health,
        "me": me,
        "list_kbs": list_kbs,
        "create_kb": create_kb,
        "get_kb": get_kb,
        "update_kb": update_kb,
        "delete_kb": delete_kb,
        "list_themes": list_themes,
        "list_theme_documents": list_theme_documents,
        "get_theme_graph": get_theme_graph,
        "get_theme_graph_intelligence": get_theme_graph_intelligence,
    }
