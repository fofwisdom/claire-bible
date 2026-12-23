"""Graph, entity, neighborhood, path, and search endpoints for `/api/v1/*`."""

from __future__ import annotations

import asyncio
from typing import Any, Literal

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ...collaboration import worldview as worldview_mod
from ...collaboration.worldview import Worldview
from ...extract.provider import _accepts_kwarg
from ...i18n.context import get_locale
from ...ontology import wikidata
from ...ontology.label_language import display_label
from ...retrieval.query import search as _retrieval_search
from ...store import db as dbm, graph_cache, layer_bridges, permalinks
from ...store.knowledge_base import KnowledgeBaseInfo
from ...store.queries import entities_picker_list, graph_json, kb_cross_layer_bridges_detail, list_contradiction_groups, mixed_ids_for_view, node_detail, unit_worldview_reader
from ...store.temporal import TemporalValidationError, normalize_utc_instant
from ...store.vectors import entity_neighbor_similarity, make_vector_store
from ..mcp_tools import graph_neighbors_impl, graph_path_impl
from ..response_cache import DbBodyCache
from ..security import request_auth_scope
from ._context import (
    MAX_ANONYMOUS_SEARCH_RESULTS,
    MAX_SEARCH_RESULTS,
    V1Context,
    apply_source_rule,
    enforce_v1_auth_policy,
    entity_language_kwargs,
    hides_sources,
    kb_decide,
    kb_number_str,
    kb_runtime_context,
    read_v1_json,
    resolve_kb,
    sees_hidden,
)
from .errors import V1Error, not_found_error, v1_endpoint
from .pagination import parse_limit
from .schemas import (
    ConsolidatedObservationItem,
    ConsolidatedRelationItem,
    ContradictionGroupItem,
    ContradictionListResponse,
    ContradictionSummary,
    EntityBridgeItem,
    EntityDetailResponse,
    EntityNeighborsResponse,
    EntityPickerItem,
    EntityRelationSummary,
    EntitySimilarityResponse,
    EntitySourceDocument,
    EntitySummaryListResponse,
    EntityWorldviewResponse,
    GraphBridgeItem,
    GraphEntityItem,
    GraphIntelligenceResponse,
    GraphPathEntityItem,
    GraphPathRelationItem,
    GraphPathResponse,
    GraphRelationItem,
    GraphRemoteEntity,
    GraphRemoteLayer,
    GraphRemoteRelation,
    GraphResponse,
    GraphStats,
    NeighborEntityItem,
    NeighborViaItem,
    PropositionEvidenceItem,
    PropositionItem,
    PropositionWorldviewResponse,
    SearchHitItem,
    SearchRequest,
    SearchResponse,
    SetWorldviewRequest,
    WikidataExportResponse,
)

# Finished bodies of ``GET /kbs/{kb}/graph``, each valid while the change token of its DB file is the same or ``graph_content_token`` confirms no graph-affecting state changed.
_GRAPH_BODIES = DbBodyCache()

MAX_NEIGHBORS_LIMIT = 200
MAX_SIMILARITY_LIMIT = 300
MAX_ENTITIES_PICKER_LIMIT = 200
MAX_PATH_HOPS = 8
MAX_REMOTE_LAYERS_CAP = 5
MAX_REMOTE_NODES_CAP = 100


def _direction(raw: Any) -> Literal["in", "out"]:
    return "out" if str(raw) == "out" else "in"


def _can_view_kb_bridges(ctx: V1Context, request: Request, kb: KnowledgeBaseInfo) -> bool:
    del ctx
    if not kb.is_personal:
        return True
    principal = enforce_v1_auth_policy(request)
    return (
        principal.account_id is not None
        and kb.account_id is not None
        and int(principal.account_id) == int(kb.account_id)
        and request_auth_scope(request) != "anonymous"
    )


def _can_edit_worldview(ctx: V1Context, request: Request, kb: KnowledgeBaseInfo) -> bool:
    if kb.state == "archived":
        return False
    return kb_decide(ctx, request, kb, "maintain") == "allow" and request_auth_scope(request) == "owner"


def _parse_layers_flag(request: Request) -> bool:
    raw = request.query_params.get("layers")
    if raw is None or not raw.strip():
        return False
    val = raw.strip().lower()
    if val in ("1", "true"):
        return True
    if val in ("0", "false"):
        return False
    raise V1Error(400, "invalid_layers", "layers must be 0 or 1")


def _parse_bool_query(request: Request, name: str, *, default: bool) -> bool:
    raw = request.query_params.get(name)
    if raw is None or not raw.strip():
        return default
    val = raw.strip().lower()
    if val in ("true", "1", "yes"):
        return True
    if val in ("false", "0", "no"):
        return False
    raise V1Error(400, f"invalid_{name}", f"{name} must be a boolean")


def _parse_as_of_query(request: Request) -> str | None:
    raw = request.query_params.get("as_of")
    if raw is None:
        return None
    if not raw.strip():
        raise TemporalValidationError("as_of must not be empty", field="as_of")
    return normalize_utc_instant(raw, field="as_of")


def _parse_exclude_ids(request: Request) -> list[str]:
    values: list[str] = []
    for raw in request.query_params.getlist("exclude_ids"):
        for part in raw.split(","):
            cleaned = part.strip()
            if cleaned:
                values.append(cleaned)
    return values


def _visible_entity_ids(conn: Any, kb_id: int, include_hidden: bool) -> set[str] | None:
    if include_hidden:
        return None
    hidden_docs = dbm.hidden_document_ids(conn, kb_id=kb_id) | dbm.pending_document_ids(conn, kb_id=kb_id)
    if not hidden_docs:
        return None
    visible: set[str] = set()
    for ent in dbm.all_entities(conn, kb_id=kb_id):
        if not ent.sources or any(src not in hidden_docs for src in ent.sources):
            visible.add(ent.id)
    return visible


def serialize_portal_payload(portal: dict[str, Any]) -> tuple[list[GraphRemoteLayer], list[GraphBridgeItem]]:
    """Serialize query_portal_subgraph / query_theme_portal_subgraph output into sealed GraphRemoteLayer and GraphBridgeItem lists.

    The worldviews come from the portal: the knowledge type of each layer (``None`` for a personal target knowledge base), and the source and target worldview of each bridge (the effective worldview of its source entity, KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 12; ``None`` when it is not judged).
    """
    node_lookup: dict[tuple[str, str], dict[str, Any]] = {}
    layers_out: list[GraphRemoteLayer] = []
    for layer in portal.get("layers") or []:
        wv = layer.get("knowledge_type")
        target_kind: Literal["theme", "kb"] = "kb" if layer.get("target_kind") == "kb" else "theme"
        theme_num = layer.get("theme_number")
        canon_num = layer.get("canonical_kb_number")
        canon_lbl = str(layer.get("canonical_kb_label") or "")
        target_kb_num = layer.get("target_kb_number") or canon_num
        target_kb_lbl = str(layer.get("target_kb_label") or canon_lbl)
        layer_key = str(layer.get("layer_key") or (f"kb:{target_kb_num}" if target_kind == "kb" else f"theme:{theme_num or ''}"))
        r_nodes = []
        for rn in layer.get("nodes") or []:
            r_nodes.append(
                GraphRemoteEntity(
                    id=str(rn["id"]),
                    name=str(rn["name"]),
                    type=str(rn["type"]),
                    layer_z=int(rn["layer_z"]),
                    is_anchor=bool(rn["is_anchor"]),
                    anchor_entity_id=str(rn["anchor_entity_id"]),
                    observation_preview=str(rn.get("observation_preview") or ""),
                    worldview=rn.get("worldview"),
                )
            )
            node_lookup[(layer_key, str(rn["id"]))] = rn
        r_edges = [
            GraphRemoteRelation(
                id=str(re["id"]),
                source_id=str(re["source_id"]),
                target_id=str(re["target_id"]),
                type=str(re["type"]),
            )
            for re in (layer.get("edges") or [])
        ]
        layers_out.append(
            GraphRemoteLayer(
                layer_key=layer_key,
                target_kind=target_kind,
                theme_number=theme_num,
                theme_label=str(layer.get("theme_label") or ""),
                target_kb_number=target_kb_num,
                target_kb_label=target_kb_lbl,
                knowledge_type=wv,
                worldview=wv,
                z=int(layer["z"]),
                canonical_kb_number=canon_num,
                canonical_kb_label=canon_lbl,
                resolved_kb_number=canon_num,
                resolved_kb_label=canon_lbl,
                nodes=r_nodes,
                edges=r_edges,
            )
        )
    bridges_out: list[GraphBridgeItem] = []
    for br in portal.get("bridges") or []:
        br_target_kind: Literal["theme", "kb"] = "kb" if br.get("target_kind") == "kb" else "theme"
        t_num = br.get("target_theme_number")
        t_kb_num = br.get("target_kb_number") or br.get("resolved_target_kb_number")
        t_kb_lbl = str(br.get("target_kb_label") or "")
        br_layer_key = str(br.get("layer_key") or (f"kb:{t_kb_num}" if br_target_kind == "kb" else f"theme:{t_num or ''}"))
        t_eid = str(br.get("resolved_target_entity_id") or "")
        r_node = node_lookup.get((br_layer_key, t_eid))
        bridges_out.append(
            GraphBridgeItem(
                id=str(br["id"]),
                layer_key=br_layer_key,
                source_entity_id=str(br["source_entity_id"]),
                source_document_id=br.get("source_document_id"),
                source_worldview=br.get("source_worldview"),
                target_kind=br_target_kind,
                target_theme_number=t_num,
                target_theme_label=str(br.get("target_theme_label") or ""),
                target_kb_number=t_kb_num,
                target_kb_label=t_kb_lbl,
                target_worldview=br.get("target_worldview"),
                resolved_target_kb_number=br.get("resolved_target_kb_number"),
                resolved_target_entity_id=br.get("resolved_target_entity_id"),
                target_name=str(r_node["name"]) if r_node is not None else str(br["target_norm_name"]),
                target_norm_name=str(br["target_norm_name"]),
                target_entity_type=str(br["target_entity_type"]),
                target_summary=str(r_node.get("observation_preview") or "") if r_node is not None else "",
                bridge_kind=br["bridge_kind"],
                origin=br["origin"],
                status=br["status"],
                confidence=float(br["confidence"]),
                rationale=str(br.get("rationale") or ""),
                layer_z=int(br["layer_z"]),
                created_at=float(br["created_at"]),
                updated_at=float(br["updated_at"]),
            )
        )
    return layers_out, bridges_out


def build_graph_handlers(ctx: V1Context) -> dict[str, Any]:
    """Build Starlette route handlers for v1 graph, entity, and search endpoints."""

    @v1_endpoint
    async def search_kb(request: Request) -> JSONResponse:
        principal = enforce_v1_auth_policy(request)
        kb = resolve_kb(ctx, request, capability="read")
        _, kb_settings, kb_svc = kb_runtime_context(ctx, request, kb)
        body = await read_v1_json(request, SearchRequest)
        query = body.query.strip()
        if not query:
            raise V1Error(400, "invalid_query", "query is required")
        norm_as_of = normalize_utc_instant(body.as_of, field="as_of") if body.as_of is not None else None
        include_inferred = bool(body.include_inferred)

        scope = request_auth_scope(request) or principal.scope
        is_cross_account = (
            principal.account_id is not None
            and kb.account_id is not None
            and principal.account_id != kb.account_id
        ) or (kb.is_shared and kb_decide(ctx, request, kb, "review") != "allow")
        include_hidden = (scope != "anonymous") and not is_cross_account

        requested_mode = body.mode or ""
        if scope == "anonymous" or is_cross_account:
            mode = "fts"
            limit = max(1, min(MAX_ANONYMOUS_SEARCH_RESULTS, body.limit))
            summarize = False
            runner = ctx.run_anonymous_search
        elif scope in ("owner", "write", "readonly"):
            if requested_mode == "fts":
                mode = "fts"
                limit = max(1, min(MAX_SEARCH_RESULTS, body.limit))
                summarize = False
                runner = ctx.run_anonymous_search
            else:
                mode = "hybrid"
                limit = max(1, min(MAX_SEARCH_RESULTS, body.limit))
                summarize = (scope == "owner") and bool(body.summarize)
                runner = ctx.run_expensive
        else:
            raise V1Error(401, "authentication_required", "Authentication required")

        if norm_as_of is None and include_inferred:
            result = await runner(
                kb_svc.search,
                query,
                include_hidden=include_hidden,
                limit=limit,
                summarize=summarize,
                mode=mode,
            )
        elif _accepts_kwarg(kb_svc.search, "as_of"):
            result = await runner(
                kb_svc.search,
                query,
                include_hidden=include_hidden,
                limit=limit,
                summarize=summarize,
                mode=mode,
                as_of=norm_as_of,
                include_inferred=include_inferred,
            )
        else:
            def _temporal_search() -> Any:
                conn = dbm.connect_existing(kb_settings.db_file, readonly=True)
                try:
                    if mode == "fts":
                        return _retrieval_search(conn, None, None, query, limit=limit, summarize=False, mode="fts", include_hidden=include_hidden, kb_id=kb.id, as_of=norm_as_of, include_inferred=include_inferred)
                    vstore = make_vector_store(conn, "brute", kb_id=kb.id)
                    return _retrieval_search(conn, vstore, getattr(kb_svc, "provider", None), query, limit=limit, summarize=summarize, mode="hybrid", include_hidden=include_hidden, kb_id=kb.id, as_of=norm_as_of, include_inferred=include_inferred)
                finally:
                    conn.close()

            result = await runner(_temporal_search)

        def _hit_worldviews() -> tuple[list[Worldview | None], set[str]]:
            conn = dbm.connect_existing(kb_settings.db_file, readonly=True)
            try:
                unit_wv = unit_worldview_reader(conn, kb.id)
                return [unit_wv(hit.entity.worldview) for hit in result.hits], mixed_ids_for_view(conn, kb.id, [str(hit.entity.id) for hit in result.hits])
            finally:
                conn.close()

        hit_wvs, mixed_ids = await asyncio.to_thread(_hit_worldviews) if result.hits else ([], set())
        hits = [
            SearchHitItem(
                id=str(hit.entity.id),
                type=str(hit.entity.type),
                name=display_label(hit.entity.name, hit.entity.aliases, principal.entity_language),
                via=[str(v) for v in (hit.via or [])],
                score=float(hit.score),
                worldview=hit_wv,
                mixed=str(hit.entity.id) in mixed_ids,
            )
            for hit, hit_wv in zip(result.hits, hit_wvs, strict=True)
        ]
        resp = SearchResponse(
            query=str(result.query),
            mode=mode,  # type: ignore[arg-type]
            answer=result.answer if summarize else None,
            kb_number=kb_number_str(kb),
            hits=hits,
        )
        return JSONResponse(resp.model_dump())

    @v1_endpoint
    async def get_graph(request: Request) -> Response:
        kb = resolve_kb(ctx, request, capability="read")
        _, kb_settings, _ = kb_runtime_context(ctx, request, kb)
        include_hidden = sees_hidden(ctx, request, kb)
        lang_kwargs = entity_language_kwargs(request)
        include_inferred = _parse_bool_query(request, "include_inferred", default=True)
        as_of = _parse_as_of_query(request)
        include_layers = _parse_layers_flag(request)
        try:
            max_remote_layers = parse_limit(request.query_params.get("max_remote_layers"), default=3, minimum=1, maximum=MAX_REMOTE_LAYERS_CAP)
        except ValueError as exc:
            raise V1Error(400, "invalid_max_remote_layers", f"max_remote_layers must be an integer between 1 and {MAX_REMOTE_LAYERS_CAP}") from exc
        try:
            max_remote_nodes = parse_limit(request.query_params.get("max_remote_nodes"), default=48, minimum=1, maximum=MAX_REMOTE_NODES_CAP)
        except ValueError as exc:
            raise V1Error(400, "invalid_max_remote_nodes", f"max_remote_nodes must be an integer between 1 and {MAX_REMOTE_NODES_CAP}") from exc
        can_view_bridges = _can_view_kb_bridges(ctx, request, kb)
        can_edit_wv = _can_edit_worldview(ctx, request, kb)
        viewer_account_id = enforce_v1_auth_policy(request).account_id
        # The answer is a function of the rows of the DB and of these values (``response_cache``). The token comes before the read.
        db_token = dbm.db_change_token(kb_settings.db_file)
        body_key = ("graph", str(kb_settings.db_file), kb.id, include_hidden, lang_kwargs.get("entity_language"), include_inferred, as_of, include_layers, max_remote_layers, max_remote_nodes, can_view_bridges, can_edit_wv, viewer_account_id, get_locale())
        body = _GRAPH_BODIES.peek(db_token, body_key)
        if body is not None:
            return Response(body, media_type="application/json")

        def _load() -> tuple[GraphResponse, str | None]:
            conn = dbm.connect_existing(kb_settings.db_file, readonly=True)
            try:
                conn.execute("BEGIN")
                sec_token = dbm.graph_content_token_from_conn(conn, kb.id, include_layers=include_layers)
                raw = graph_json(conn, include_hidden=include_hidden, kb_id=kb.id, include_inferred=include_inferred, as_of=as_of, **lang_kwargs)
                entities = [
                    GraphEntityItem(
                        id=str(n["id"]),
                        name=str(n["label"]),
                        type=str(n["group"]),
                        sources=[str(s) for s in (n.get("sources") or [])],
                        observation_preview=str(n.get("obs") or ""),
                        created_at=float(n["created_at"]) if n.get("created_at") is not None else None,
                        degree=int(n.get("degree") or 0),
                        worldview=n["worldview"],
                        worldview_source=n.get("worldview_source"),
                        mixed=bool(n["mixed"]),
                    )
                    for n in (raw.get("nodes") or [])
                ]
                relations = [
                    GraphRelationItem(
                        id=str(e["id"]),
                        proposition_id=e.get("proposition_id"),
                        source_id=str(e["from"]),
                        target_id=str(e["to"]),
                        type=str(e["label"]),
                        provisional=bool(e.get("provisional", False)),
                        origin=e.get("origin"),
                        rule_id=e.get("rule_id"),
                        inferred=bool(e.get("inferred", False)),
                        valid_from=e.get("valid_from"),
                        valid_to=e.get("valid_to"),
                        contradiction_group_id=e.get("contradiction_group_id"),
                        sources=[str(src) for src in (e.get("sources") or []) if src],
                        worldview=e["worldview"],
                        worldview_source=e.get("worldview_source"),
                        worldview_disputed=bool(e.get("worldview_disputed", False)),
                    )
                    for e in (raw.get("edges") or [])
                ]
                raw_stats = raw.get("stats") or {}
                stats = GraphStats(
                    entities=int(raw_stats.get("entities", len(entities))),
                    relations=int(raw_stats.get("relations", len(relations))),
                    max_degree=int(raw_stats.get("max_degree", 0)),
                )
                layers_out: list[GraphRemoteLayer] | None = None
                bridges_out: list[GraphBridgeItem] | None = None
                if include_layers:
                    if can_view_bridges:
                        portal = layer_bridges.query_portal_subgraph(
                            conn,
                            kb_id=kb.id,
                            max_remote_layers=max_remote_layers,
                            max_remote_nodes=max_remote_nodes,
                            visible_source_entity_ids={ent.id for ent in entities},
                            include_hidden=include_hidden,
                            viewer_account_id=viewer_account_id,
                        )
                        layers_out, bridges_out = serialize_portal_payload(portal)
                    else:
                        layers_out = []
                        bridges_out = []
                return (
                    GraphResponse(
                        kb_number=kb_number_str(kb),
                        entities=entities,
                        relations=relations,
                        stats=stats,
                        can_edit_worldview=can_edit_wv,
                        layers=layers_out,
                        bridges=bridges_out,
                    ),
                    sec_token,
                )
            finally:
                try:
                    conn.rollback()
                except Exception:  # noqa: BLE001
                    pass
                conn.close()

        def _resolve_or_render() -> bytes:
            cached = _GRAPH_BODIES.get_or_revalidate(
                db_token,
                body_key,
                lambda: dbm.graph_content_token(kb_settings.db_file, kb.id, include_layers=include_layers),
            )
            if cached is not None:
                return cached
            resp, sec_token = _load()
            data = resp.model_dump()
            if not include_layers:
                data.pop("layers", None)
                data.pop("bridges", None)
            rendered = bytes(JSONResponse(data).body)
            _GRAPH_BODIES.put(db_token, body_key, rendered, secondary_token=sec_token)
            return rendered

        body = await asyncio.to_thread(_resolve_or_render)
        return Response(body, media_type="application/json")

    @v1_endpoint
    async def get_graph_intelligence(request: Request) -> JSONResponse:
        kb = resolve_kb(ctx, request, capability="read")
        _, kb_settings, _ = kb_runtime_context(ctx, request, kb)
        include_hidden = sees_hidden(ctx, request, kb)
        include_inferred = _parse_bool_query(request, "include_inferred", default=True)
        as_of = _parse_as_of_query(request)

        def _load() -> GraphIntelligenceResponse:
            raw = graph_cache.get_kb_graph_intelligence(
                kb_settings.db_file,
                kb_settings.data_dir,
                kb_id=kb.id,
                include_hidden=include_hidden,
                include_inferred=include_inferred,
                as_of=as_of,
            )
            return GraphIntelligenceResponse.model_validate(raw)

        payload = await asyncio.to_thread(_load)
        return JSONResponse(payload.model_dump())

    @v1_endpoint
    async def list_entities(request: Request) -> JSONResponse:
        kb = resolve_kb(ctx, request, capability="read")
        _, kb_settings, _ = kb_runtime_context(ctx, request, kb)
        include_hidden = sees_hidden(ctx, request, kb)
        lang_kwargs = entity_language_kwargs(request)
        params = request.query_params
        q = (params.get("q") or "").strip()
        if len(q) > 200:
            raise V1Error(400, "invalid_query", "q must be 200 characters or less")
        entity_type = (params.get("type") or "").strip() or None
        if entity_type is not None and len(entity_type) > 100:
            raise V1Error(400, "invalid_type", "type must be 100 characters or less")
        try:
            limit = parse_limit(params.get("limit"), default=100, minimum=1, maximum=MAX_ENTITIES_PICKER_LIMIT)
        except ValueError as exc:
            raise V1Error(400, "invalid_limit", f"limit must be an integer between 1 and {MAX_ENTITIES_PICKER_LIMIT}") from exc
        cursor = (params.get("cursor") or "").strip() or None

        def _load() -> EntitySummaryListResponse:
            conn = dbm.connect_existing(kb_settings.db_file, readonly=True)
            try:
                data = entities_picker_list(
                    conn,
                    kb_id=kb.id,
                    q=q,
                    entity_type=entity_type,
                    limit=limit,
                    cursor=cursor,
                    include_hidden=include_hidden,
                    **lang_kwargs,
                )
            except ValueError as exc:
                if str(exc) == "invalid_cursor":
                    raise V1Error(400, "invalid_cursor", "Invalid pagination cursor") from exc
                raise
            finally:
                conn.close()
            return EntitySummaryListResponse(
                items=[EntityPickerItem(**item) for item in data["items"]],
                next_cursor=data["next_cursor"],
                total=int(data["total"]),
            )

        payload = await asyncio.to_thread(_load)
        return JSONResponse(payload.model_dump())

    @v1_endpoint
    async def get_entity_similarity(request: Request) -> JSONResponse:
        kb = resolve_kb(ctx, request, capability="read")
        _, kb_settings, _ = kb_runtime_context(ctx, request, kb)
        entity_id = str(request.path_params.get("entity_id") or "").strip()
        if not entity_id:
            raise V1Error(400, "invalid_entity_id", "entity_id is required")
        try:
            limit = parse_limit(request.query_params.get("limit"), default=120, minimum=1, maximum=MAX_SIMILARITY_LIMIT)
        except ValueError as exc:
            raise V1Error(400, "invalid_limit", f"limit must be an integer between 1 and {MAX_SIMILARITY_LIMIT}") from exc
        include_hidden = sees_hidden(ctx, request, kb)
        include_inferred = _parse_bool_query(request, "include_inferred", default=True)
        as_of = _parse_as_of_query(request)

        def _load() -> EntitySimilarityResponse | None:
            conn = dbm.connect_existing(kb_settings.db_file, readonly=True)
            try:
                ent = dbm.get_entity(conn, entity_id, kb_id=kb.id)
                if ent is None:
                    return None
                visible = _visible_entity_ids(conn, kb.id, include_hidden)
                if visible is not None and entity_id not in visible:
                    return None
                sim = entity_neighbor_similarity(
                    conn,
                    kb.id,
                    entity_id,
                    include_hidden=include_hidden,
                    include_inferred=include_inferred,
                    as_of=as_of,
                    limit=limit,
                )
                return EntitySimilarityResponse(
                    kb_number=kb_number_str(kb),
                    **sim,
                )
            finally:
                conn.close()

        payload = await asyncio.to_thread(_load)
        if payload is None:
            raise not_found_error("Entity not found")
        return JSONResponse(payload.model_dump())

    @v1_endpoint
    async def get_entity(request: Request) -> JSONResponse:
        kb = resolve_kb(ctx, request, capability="read")
        _, kb_settings, _ = kb_runtime_context(ctx, request, kb)
        entity_id = str(request.path_params.get("entity_id") or "").strip()
        if not entity_id:
            raise V1Error(400, "invalid_entity_id", "entity_id is required")
        docs_mode = request.query_params.get("docs", "full")
        if docs_mode not in ("full", "brief"):
            raise V1Error(400, "invalid_docs", "docs must be 'full' or 'brief'")
        include_hidden = sees_hidden(ctx, request, kb)
        mask_sources = hides_sources(ctx, request, kb)
        lang_kwargs = entity_language_kwargs(request)
        include_inferred = _parse_bool_query(request, "include_inferred", default=True)
        as_of = _parse_as_of_query(request)
        include_bridges = _parse_bool_query(request, "include_bridges", default=False)
        can_view_bridges = _can_view_kb_bridges(ctx, request, kb)
        can_edit_wv = _can_edit_worldview(ctx, request, kb)
        viewer_account_id = enforce_v1_auth_policy(request).account_id

        def _load() -> EntityDetailResponse | None:
            bridges_list: list[EntityBridgeItem] | None = None
            conn = dbm.connect_existing(kb_settings.db_file, readonly=True)
            try:
                rep = node_detail(
                    conn,
                    entity_id,
                    include_hidden=include_hidden,
                    kb_id=kb.id,
                    docs_brief=(docs_mode == "brief"),
                    include_inferred=include_inferred,
                    as_of=as_of,
                    **lang_kwargs,
                )
                if rep is None:
                    return None
                if mask_sources and isinstance(rep.get("documents"), list):
                    rep["documents"] = apply_source_rule(conn, kb, rep["documents"])
                if include_bridges:
                    if can_view_bridges:
                        raw_bridges = kb_cross_layer_bridges_detail(
                            conn,
                            kb_id=kb.id,
                            entity_id=entity_id,
                            status="active",
                            include_hidden=include_hidden,
                            require_active_target=True,
                            viewer_account_id=viewer_account_id,
                            include_virtual=True,
                        )
                        bridges_list = [
                            EntityBridgeItem(
                                id=item["id"],
                                bridge_kind=item["bridge_kind"],
                                origin=item["origin"],
                                status=item["status"],
                                confidence=item["confidence"],
                                rationale=item["rationale"],
                                source_worldview=item["source_worldview"],
                                target_kind="kb" if item.get("target_kind") == "kb" else "theme",
                                target_theme_number=item["target_theme_number"],
                                target_theme_label=item["target_theme_label"],
                                target_kb_number=item.get("target_kb_number"),
                                target_kb_label=str(item.get("target_kb_label") or ""),
                                target_worldview=item["target_worldview"],
                                canonical_kb_number=item["canonical_kb_number"],
                                canonical_kb_label=item["canonical_kb_label"],
                                target_entity_id=item["target_entity_id"],
                                target_name=item["target_name"],
                                target_norm_name=item["target_norm_name"],
                                target_entity_type=item["target_entity_type"],
                                target_summary=item["target_summary"],
                            )
                            for item in raw_bridges
                        ]
                    else:
                        bridges_list = []
            finally:
                conn.close()

            permalink: str | None = None
            link_access_val: bool | None = None
            try:
                wconn = dbm.connect_existing(kb_settings.db_file)
                try:
                    token = permalinks.ensure_entity(wconn, entity_id)
                    wconn.commit()
                    if token is not None:
                        permalink = permalinks.entity_path(token)
                        link_access_val = bool(permalinks.link_access(wconn, "entity", entity_id))
                finally:
                    wconn.close()
            except Exception:  # noqa: BLE001
                pass

            relations = [
                EntityRelationSummary(
                    id=str(n["id"]),
                    proposition_id=n.get("proposition_id"),
                    name=str(n["name"]),
                    type=str(n["type"]),
                    relation=str(n["rel"]),
                    direction=_direction(n["dir"]),
                    provisional=bool(n.get("provisional", False)),
                    inferred=bool(n.get("inferred", False)),
                    valid_from=n.get("valid_from"),
                    valid_to=n.get("valid_to"),
                    contradiction_group_id=n.get("contradiction_group_id"),
                    contradiction_kind=n.get("contradiction_kind"),
                    contradiction_category=n.get("contradiction_category"),
                    relation_worldview=n["relation_worldview"],
                    worldview_source=n.get("worldview_source"),
                    worldview_disputed=bool(n.get("worldview_disputed", False)),
                )
                for n in (rep.get("neighbors") or [])
            ]
            propositions = [
                PropositionItem(
                    id=str(p["id"]),
                    predicate=str(p["predicate"]),
                    object_entity_id=p.get("object_entity_id"),
                    literal_text=p.get("literal_text"),
                    origin=str(p["origin"]),
                    rule_id=p.get("rule_id"),
                    confidence=float(p.get("confidence", 1.0)),
                    valid_from=p.get("valid_from"),
                    valid_to=p.get("valid_to"),
                    evidence=[
                        PropositionEvidenceItem(
                            document_id=ev.get("document_id"),
                            quote=ev.get("quote"),
                            span_start=ev.get("span_start"),
                            span_end=ev.get("span_end"),
                        )
                        for ev in (p.get("evidence") or [])
                    ],
                    contradiction_group_id=p.get("contradiction_group_id"),
                    worldview=p["worldview"],
                    worldview_source=p.get("worldview_source"),
                    worldview_disputed=bool(p.get("worldview_disputed", False)),
                )
                for p in (rep.get("propositions") or [])
            ]
            documents = [
                EntitySourceDocument(
                    id=str(d["id"]),
                    title=str(d.get("title") or "(제목 없음)"),
                    url=d.get("url"),
                    summary=str(d.get("summary") or ""),
                    fetched_at=float(d["fetched_at"]) if d.get("fetched_at") is not None else None,
                    has_detail=bool(d["has_detail"]) if "has_detail" in d else None,
                    source_type=d.get("source_type"),
                    has_raw_file=bool(d["has_raw_file"]) if "has_raw_file" in d else None,
                    detail=d.get("detail"),
                    detail_format=d.get("detail_format"),
                    detail_html=d.get("detail_html"),
                    lang=d.get("lang"),
                    summary_language=d.get("summary_language"),
                    content_language=d.get("content_language"),
                )
                for d in (rep.get("documents") or [])
            ]
            return EntityDetailResponse(
                id=str(rep["id"]),
                kb_number=kb_number_str(kb),
                name=str(rep["name"]),
                type=str(rep["type"]),
                aliases=[str(a) for a in (rep.get("aliases") or [])],
                observations=[str(o) for o in (rep.get("observations") or [])],
                observation_worldviews=list(rep["observation_worldviews"]),
                observation_proposition_ids=list(rep.get("observation_proposition_ids") or []),
                observation_worldview_sources=list(rep.get("observation_worldview_sources") or []),
                observation_worldview_disputed=list(rep.get("observation_worldview_disputed") or []),
                provisional=bool(rep.get("provisional", False)),
                worldview=rep["worldview"],
                worldview_source=rep.get("worldview_source"),
                mixed=bool(rep["mixed"]),
                can_edit_worldview=can_edit_wv,
                wikidata_qid=rep.get("wikidata_qid"),
                permalink=permalink,
                link_access=link_access_val,
                relations=relations,
                consolidated_observations=[ConsolidatedObservationItem.model_validate(item) for item in (rep.get("consolidated_observations") or [])],
                consolidated_relations=[ConsolidatedRelationItem.model_validate(item) for item in (rep.get("consolidated_relations") or [])],
                contradiction_summary=ContradictionSummary.model_validate(rep.get("contradiction_summary") or {}),
                contradictions=[ContradictionGroupItem.model_validate(item) for item in (rep.get("contradictions") or [])],
                propositions=propositions,
                documents=documents,
                bridges=bridges_list,
            )

        payload = await asyncio.to_thread(_load)
        if payload is None:
            raise not_found_error("Entity not found")
        return JSONResponse(payload.model_dump(exclude_none=True))

    @v1_endpoint
    async def get_entity_neighbors(request: Request) -> JSONResponse:
        principal = enforce_v1_auth_policy(request)
        kb = resolve_kb(ctx, request, capability="read")
        _, kb_settings, _ = kb_runtime_context(ctx, request, kb)
        entity_id = str(request.path_params.get("entity_id") or "").strip()
        if not entity_id:
            raise V1Error(400, "invalid_entity_id", "entity_id is required")
        try:
            limit = parse_limit(request.query_params.get("limit"), default=50, minimum=1, maximum=MAX_NEIGHBORS_LIMIT)
        except ValueError as exc:
            raise V1Error(400, "invalid_limit", f"limit must be an integer between 1 and {MAX_NEIGHBORS_LIMIT}") from exc
        exclude_ids = _parse_exclude_ids(request)
        include_hidden = sees_hidden(ctx, request, kb)
        directed = _parse_bool_query(request, "directed", default=False)
        include_inferred = _parse_bool_query(request, "include_inferred", default=True)
        as_of = _parse_as_of_query(request)

        def _load() -> EntityNeighborsResponse | None:
            conn = dbm.connect_existing(kb_settings.db_file, readonly=True)
            try:
                ent = dbm.get_entity(conn, entity_id, kb_id=kb.id)
                if ent is None:
                    return None
                visible = _visible_entity_ids(conn, kb.id, include_hidden)
                if visible is not None and entity_id not in visible:
                    return None
                hidden_exclude = list(exclude_ids)
                if visible is not None:
                    all_ent_ids = {e.id for e in dbm.all_entities(conn, kb_id=kb.id)}
                    hidden_exclude.extend(eid for eid in all_ent_ids if eid not in visible)
                raw = graph_neighbors_impl(
                    conn,
                    entity_id,
                    exclude_ids=hidden_exclude,
                    limit=limit,
                    kb_id=kb.id,
                    directed=directed,
                    include_inferred=include_inferred,
                    as_of=as_of,
                    include_hidden=include_hidden,
                )
                items: list[NeighborEntityItem] = []
                for item in raw.get("neighbors") or []:
                    other = dbm.get_entity(conn, str(item["id"]), kb_id=kb.id)
                    label = display_label(other.name, other.aliases, principal.entity_language) if other else str(item["name"])
                    items.append(
                        NeighborEntityItem(
                            id=str(item["id"]),
                            name=label,
                            type=str(item["type"]),
                            degree=int(item["degree"]),
                            via=[
                                NeighborViaItem(
                                    from_id=str(v["from"]),
                                    relation=str(v["rel"]),
                                    direction=_direction(v["dir"]),
                                    worldview=v["worldview"],
                                )
                                for v in (item.get("via") or [])
                            ],
                            worldview=item["worldview"],
                            mixed=bool(item["mixed"]),
                        )
                    )
                return EntityNeighborsResponse(
                    entity_id=entity_id,
                    kb_number=kb_number_str(kb),
                    items=items,
                    truncated=bool(raw.get("truncated", False)),
                    omitted=int(raw.get("omitted", 0)),
                )
            finally:
                conn.close()

        payload = await asyncio.to_thread(_load)
        if payload is None:
            raise not_found_error("Entity not found")
        return JSONResponse(payload.model_dump())

    @v1_endpoint
    async def get_graph_path(request: Request) -> JSONResponse:
        principal = enforce_v1_auth_policy(request)
        kb = resolve_kb(ctx, request, capability="read")
        _, kb_settings, _ = kb_runtime_context(ctx, request, kb)
        from_entity_id = (request.query_params.get("from_entity_id") or "").strip()
        to_entity_id = (request.query_params.get("to_entity_id") or "").strip()
        if not from_entity_id or not to_entity_id:
            raise V1Error(400, "invalid_request", "from_entity_id and to_entity_id are required")
        try:
            max_hops = parse_limit(request.query_params.get("max_hops"), default=4, minimum=1, maximum=MAX_PATH_HOPS)
        except ValueError as exc:
            raise V1Error(400, "invalid_max_hops", f"max_hops must be an integer between 1 and {MAX_PATH_HOPS}") from exc
        include_hidden = sees_hidden(ctx, request, kb)
        directed = _parse_bool_query(request, "directed", default=False)
        include_inferred = _parse_bool_query(request, "include_inferred", default=True)
        as_of = _parse_as_of_query(request)

        def _load() -> GraphPathResponse:
            conn = dbm.connect_existing(kb_settings.db_file, readonly=True)
            try:
                visible = _visible_entity_ids(conn, kb.id, include_hidden)
                if visible is not None and (from_entity_id not in visible or to_entity_id not in visible):
                    return GraphPathResponse(kb_number=kb_number_str(kb), found=False, reason="entity not found")
                raw = graph_path_impl(
                    conn,
                    from_entity_id,
                    to_entity_id,
                    max_hops=max_hops,
                    kb_id=kb.id,
                    directed=directed,
                    include_inferred=include_inferred,
                    as_of=as_of,
                    include_hidden=include_hidden,
                )
                path_items: list[GraphPathEntityItem] = []
                for step in raw.get("path") or []:
                    step_id = str(step["id"])
                    if visible is not None and step_id not in visible:
                        return GraphPathResponse(kb_number=kb_number_str(kb), found=False, hops_tried=max_hops)
                    ent = dbm.get_entity(conn, step_id, kb_id=kb.id)
                    label = display_label(ent.name, ent.aliases, principal.entity_language) if ent else str(step["name"])
                    path_items.append(GraphPathEntityItem(id=step_id, name=label, type=str(step["type"]), worldview=step["worldview"], mixed=bool(step["mixed"])))
                rel_items = [
                    GraphPathRelationItem(
                        type=str(r["type"]),
                        direction=_direction(r["dir"]),
                        inferred=bool(r.get("inferred", False)),
                        rule_id=r.get("rule_id"),
                        valid_from=r.get("valid_from"),
                        valid_to=r.get("valid_to"),
                        worldview=r["worldview"],
                    )
                    for r in (raw.get("relations") or [])
                ]
                return GraphPathResponse(
                    kb_number=kb_number_str(kb),
                    found=bool(raw.get("found", False)),
                    path=path_items,
                    relations=rel_items,
                    reason=raw.get("reason"),
                    hops_tried=raw.get("hops_tried"),
                )
            finally:
                conn.close()

        payload = await asyncio.to_thread(_load)
        return JSONResponse(payload.model_dump(exclude_none=True))

    @v1_endpoint
    async def patch_entity_worldview(request: Request) -> JSONResponse:
        principal = enforce_v1_auth_policy(request)
        kb = resolve_kb(ctx, request, capability="maintain")
        if kb.state == "archived":
            raise V1Error(403, "kb_archived", "Archived knowledge base is read-only")
        _, kb_settings, _ = kb_runtime_context(ctx, request, kb)
        entity_id = str(request.path_params.get("entity_id") or "").strip()
        if not entity_id:
            raise V1Error(400, "invalid_entity_id", "entity_id is required")
        body = await read_v1_json(request, SetWorldviewRequest)

        def _update() -> EntityWorldviewResponse:
            conn = dbm.connect_existing(kb_settings.db_file)
            try:
                try:
                    result = worldview_mod.set_entity_worldview(
                        conn,
                        kb_id=kb.id,
                        entity_id=entity_id,
                        worldview=body.worldview,
                        actor_account_id=principal.account_id,
                        reason=body.reason,
                    )
                except LookupError as exc:
                    conn.rollback()
                    raise not_found_error(str(exc)) from exc
                except ValueError as exc:
                    conn.rollback()
                    raise V1Error(400, "invalid_worldview", str(exc)) from exc
                conn.commit()
            finally:
                conn.close()
            _GRAPH_BODIES.clear()
            graph_cache.clear_ram_cache()
            return EntityWorldviewResponse(**result)

        payload = await asyncio.to_thread(_update)
        return JSONResponse(payload.model_dump())

    @v1_endpoint
    async def patch_proposition_worldview(request: Request) -> JSONResponse:
        principal = enforce_v1_auth_policy(request)
        kb = resolve_kb(ctx, request, capability="maintain")
        if kb.state == "archived":
            raise V1Error(403, "kb_archived", "Archived knowledge base is read-only")
        _, kb_settings, _ = kb_runtime_context(ctx, request, kb)
        proposition_id = str(request.path_params.get("proposition_id") or "").strip()
        if not proposition_id:
            raise V1Error(400, "invalid_proposition_id", "proposition_id is required")
        body = await read_v1_json(request, SetWorldviewRequest)

        def _update() -> PropositionWorldviewResponse:
            conn = dbm.connect_existing(kb_settings.db_file)
            try:
                try:
                    result = worldview_mod.set_proposition_worldview(
                        conn,
                        kb_id=kb.id,
                        proposition_id=proposition_id,
                        worldview=body.worldview,
                        actor_account_id=principal.account_id,
                        reason=body.reason,
                    )
                except LookupError as exc:
                    conn.rollback()
                    raise not_found_error(str(exc)) from exc
                except ValueError as exc:
                    conn.rollback()
                    raise V1Error(400, "invalid_worldview", str(exc)) from exc
                conn.commit()
            finally:
                conn.close()
            _GRAPH_BODIES.clear()
            graph_cache.clear_ram_cache()
            return PropositionWorldviewResponse(**result)

        payload = await asyncio.to_thread(_update)
        return JSONResponse(payload.model_dump(exclude_none=True))

    @v1_endpoint
    async def export_entity_wikidata(request: Request) -> JSONResponse:
        kb = resolve_kb(ctx, request, capability="read")
        _, kb_settings, _ = kb_runtime_context(ctx, request, kb)
        entity_id = str(request.path_params.get("entity_id") or "").strip()
        if not entity_id:
            raise V1Error(400, "invalid_entity_id", "entity_id is required")
        include_hidden = sees_hidden(ctx, request, kb)
        mask_sources = hides_sources(ctx, request, kb)

        def _export() -> WikidataExportResponse:
            conn = dbm.connect_existing(kb_settings.db_file, readonly=True)
            try:
                ent = dbm.get_entity(conn, entity_id, kb_id=kb.id)
                if ent is None:
                    raise not_found_error("Entity not found")
                hidden_docs = set() if include_hidden else (dbm.hidden_document_ids(conn, kb_id=kb.id) | dbm.pending_document_ids(conn, kb_id=kb.id))
                if not include_hidden and hidden_docs and ent.sources and not any(s not in hidden_docs for s in ent.sources):
                    raise not_found_error("Entity not found")
                unit_wv = unit_worldview_reader(conn, kb.id)
                ent_wv = unit_wv(ent.worldview)
                ent_payload = {"id": ent.id, "worldview": ent_wv, "props": ent.props}
                qid = wikidata._entity_same_as_qid(ent_payload)
                raw_props = dbm.list_entity_propositions(conn, entity_id, kb_id=kb.id, include_superseded=False, include_inferred=True)
                export_props: list[dict[str, Any]] = []
                ent_cache: dict[str, Any] = {}
                for p in raw_props:
                    if str(p.get("subject_entity_id") or "") != entity_id:
                        continue
                    obj_id = p.get("object_entity_id")
                    if not obj_id:
                        continue
                    if not include_hidden and hidden_docs:
                        ev = p.get("evidence") or []
                        if ev and not any(e.get("document_id") not in hidden_docs for e in ev):
                            continue
                    obj_id_str = str(obj_id)
                    if obj_id_str not in ent_cache:
                        ent_cache[obj_id_str] = dbm.get_entity(conn, obj_id_str, kb_id=kb.id)
                    target_ent = ent_cache[obj_id_str]
                    if target_ent is None:
                        continue
                    if not include_hidden and hidden_docs and target_ent.sources and not any(s not in hidden_docs for s in target_ent.sources):
                        continue
                    export_props.append({
                        **p,
                        "worldview": unit_wv(p.get("worldview")),
                        "object_entity": {"id": target_ent.id, "worldview": unit_wv(target_ent.worldview), "props": target_ent.props},
                    })
                source_url = ""
                if not mask_sources:
                    for did in ent.sources or []:
                        if not include_hidden and did in hidden_docs:
                            continue
                        row = dbm.get_document_row(conn, did, kb_id=kb.id)
                        if row and row["url"] and str(row["url"]).strip().lower().startswith(("http://", "https://")):
                            source_url = str(row["url"]).strip()
                            break
                try:
                    qs_text = wikidata.export_quickstatements(ent_payload, export_props, source_url=source_url)
                except ValueError as exc:
                    raise V1Error(422, "wikidata_export_ineligible", str(exc)) from exc
                if qid is None:
                    raise V1Error(422, "wikidata_export_ineligible", "Entity lacks a valid wd:Q... identifier")
                return WikidataExportResponse(qid=qid, quickstatements=qs_text)
            finally:
                conn.close()

        payload = await asyncio.to_thread(_export)
        return JSONResponse(payload.model_dump())

    @v1_endpoint
    async def get_contradictions(request: Request) -> JSONResponse:
        enforce_v1_auth_policy(request)
        kb = resolve_kb(ctx, request, capability="read")
        _, kb_settings, _ = kb_runtime_context(ctx, request, kb)
        raw_category = (request.query_params.get("category") or "").strip() or None
        if raw_category is not None and raw_category not in ("conflict", "schema_mismatch"):
            raise V1Error(400, "invalid_category", "category must be 'conflict' or 'schema_mismatch'")
        include_hidden = sees_hidden(ctx, request, kb)
        include_inferred = _parse_bool_query(request, "include_inferred", default=True)
        as_of = _parse_as_of_query(request)
        limit = parse_limit(request.query_params.get("limit"), default=100, maximum=500)
        raw_offset = request.query_params.get("offset")
        try:
            offset = max(0, int(raw_offset)) if raw_offset not in (None, "") else 0
        except ValueError as exc:
            raise V1Error(400, "invalid_offset", "offset must be a non-negative integer") from exc

        def _load() -> ContradictionListResponse:
            conn = dbm.connect_existing(kb_settings.db_file, readonly=True)
            try:
                res = list_contradiction_groups(
                    conn,
                    kb_id=kb.id,
                    category=raw_category,
                    include_hidden=include_hidden,
                    as_of=as_of,
                    include_inferred=include_inferred,
                    limit=limit,
                    offset=offset,
                )
                return ContradictionListResponse(
                    kb_number=kb_number_str(kb),
                    category=raw_category,
                    conflicts_count=res["conflicts_count"],
                    schema_mismatches_count=res["schema_mismatches_count"],
                    schema_mismatch_rows_count=res["schema_mismatch_rows_count"],
                    total=res["total"],
                    limit=res["limit"],
                    offset=res["offset"],
                    groups=[ContradictionGroupItem.model_validate(g) for g in res["groups"]],
                )
            finally:
                conn.close()

        payload = await asyncio.to_thread(_load)
        return JSONResponse(payload.model_dump())

    return {
        "search_kb": search_kb,
        "get_graph": get_graph,
        "get_graph_intelligence": get_graph_intelligence,
        "get_contradictions": get_contradictions,
        "list_entities": list_entities,
        "get_entity": get_entity,
        "get_entity_neighbors": get_entity_neighbors,
        "get_entity_similarity": get_entity_similarity,
        "get_graph_path": get_graph_path,
        "patch_entity_worldview": patch_entity_worldview,
        "patch_proposition_worldview": patch_proposition_worldview,
        "export_entity_wikidata": export_entity_wikidata,
    }
