"""Cross-layer theme subscription, bridge, and suggestion endpoints for `/api/v1/kbs/{kb}/*`."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from typing import Any, Literal

from starlette.requests import Request
from starlette.responses import JSONResponse

from ...core import ids
from ...ontology import tbox
from ...ontology.base import normalize_name
from ...ontology.bridges import BRIDGE_KINDS, BRIDGE_STATUSES, BridgeWorldviewError, check_bridge_worldview, is_mention_bridge
from ...store import db as dbm, layer_bridges, themes as themes_store
from ...store.knowledge_base import KnowledgeBaseInfo, KnowledgeBaseNotFound
from ...store.queries import kb_cross_layer_bridges_detail
from ..security import request_auth_scope
from ._context import (
    V1Context,
    enforce_v1_auth_policy,
    kb_number_str,
    read_optional_v1_json_dict,
    read_v1_json,
    resolve_kb,
    sees_hidden,
)
from .errors import V1Error, not_found_error, v1_endpoint
from .pagination import parse_limit
from .schemas import (
    AcceptBridgeSuggestionRequest,
    AcceptBridgeSuggestionResponse,
    AvailableLayerThemeItem,
    BridgeDetailResponse,
    BridgeListResponse,
    BridgeSuggestionItem,
    BridgeSuggestionListResponse,
    CreateBridgeRequest,
    CreateLayerSubscriptionRequest,
    CrossLayerBridgeItem,
    DeleteBridgeResponse,
    DeleteLayerSubscriptionResponse,
    DismissBridgeSuggestionResponse,
    LayerCandidateKbItem,
    LayerSubscriptionDetailResponse,
    LayerSubscriptionItem,
    LayerSubscriptionListResponse,
    UpdateLayerSubscriptionRequest,
)


def _require_personal_owner_if_personal(ctx: V1Context, request: Request, kb: KnowledgeBaseInfo) -> None:
    """Enforce B1 isolation so anonymous and non-owner readers never see personal subscriptions, bridges, or suggestions."""
    del ctx
    if not kb.is_personal:
        return
    principal = enforce_v1_auth_policy(request)
    if principal.account_id is None or request_auth_scope(request) == "anonymous":
        raise not_found_error("Knowledge base not found")
    if kb.account_id is None or int(principal.account_id) != int(kb.account_id):
        raise V1Error(403, "kb_capability_required", "Insufficient knowledge base permissions")


def _parse_bool_query(request: Request, name: str, *, default: bool) -> bool:
    raw = request.query_params.get(name)
    if raw is None or not raw.strip():
        return default
    low = raw.strip().lower()
    if low in ("true", "1", "yes"):
        return True
    if low in ("false", "0", "no"):
        return False
    raise V1Error(400, f"invalid_{name}", f"{name} must be a boolean")


def _parse_theme_number(raw: str) -> int:
    text = str(raw or "").strip()
    if not text or not text.isascii() or not text.isdigit() or text[0] == "0":
        raise V1Error(400, "invalid_theme", "theme must be a valid external theme number")
    try:
        number = ids.parse_public_id(text)
    except ValueError as exc:
        raise V1Error(400, "invalid_theme", "theme must be a valid external theme number") from exc
    if number < ids.MIN_CURRENT_NUMBER:
        raise V1Error(400, "invalid_theme", "Internal integer theme_id is not accepted; use external theme number")
    return number


def _resolve_theme_row(conn: sqlite3.Connection, raw_number: str) -> dict[str, Any]:
    number = _parse_theme_number(raw_number)
    row = themes_store.get_theme_by_number(conn, number)
    if row is None:
        raise V1Error(404, "theme_not_found", "Theme not found")
    return row


def _resolve_preferred_kb_id(ctx: V1Context, raw_kb_number: str) -> int:
    text = str(raw_kb_number or "").strip()
    if not text or not text.isascii() or not text.isdigit() or text[0] == "0":
        raise V1Error(400, "invalid_kb", "preferred_kb_number must be an external knowledge base number")
    try:
        number = ids.parse_public_id(text)
    except ValueError as exc:
        raise V1Error(400, "invalid_kb", "preferred_kb_number must be an external knowledge base number") from exc
    if number < ids.MIN_CURRENT_NUMBER:
        raise V1Error(400, "invalid_kb", "Internal integer kb_id is not accepted; use external knowledge base number")
    try:
        target = ctx.theme_mgr.get_kb_by_number(number)
    except KnowledgeBaseNotFound as exc:
        raise V1Error(422, "preferred_kb_not_in_theme", "Preferred knowledge base is not an active member of this theme") from exc
    if not target.is_shared:
        raise V1Error(422, "preferred_kb_not_in_theme", "Preferred knowledge base is not an active member of this theme")
    return int(target.id)


def _raise_domain_error(exc: Exception) -> None:
    if isinstance(exc, BridgeWorldviewError):
        raise V1Error(exc.status_code, exc.code, str(exc), details=exc.to_details()) from exc
    if isinstance(exc, layer_bridges.LayerBridgeError):
        raise V1Error(exc.status_code, exc.code, str(exc), details=exc.details or None) from exc
    raise exc


def _worldview_lit(raw: Any) -> Literal["real", "fictional"]:
    return "fictional" if str(raw) == "fictional" else "real"


def _kb_meta(conn: sqlite3.Connection, kb_id: int | None, cache: dict[int, dict[str, Any] | None]) -> dict[str, Any] | None:
    if kb_id is None:
        return None
    key = int(kb_id)
    if key not in cache:
        row = conn.execute("SELECT id, number, label, state FROM knowledge_bases WHERE id=?", (key,)).fetchone()
        if row is None:
            cache[key] = None
        else:
            cache[key] = {
                "id": int(row[0]),
                "number": ids.format_public_id(int(row[1])) if row[1] is not None else None,
                "label": str(row[2] or ""),
                "state": str(row[3] or "active"),
            }
    return cache[key]


def _serialize_subscription(conn: sqlite3.Connection, sub: dict[str, Any], kb_cache: dict[int, dict[str, Any] | None]) -> LayerSubscriptionItem:
    pref_id = int(sub["preferred_kb_id"]) if sub.get("preferred_kb_id") is not None else None
    res = layer_bridges.resolve_theme_canonical(conn, int(sub["target_theme_id"]), preferred_kb_id=pref_id)
    pref_meta = _kb_meta(conn, pref_id, kb_cache)
    canon_meta = _kb_meta(conn, res.canonical_kb_id, kb_cache)
    theme_num = ids.format_public_id(int(res.theme_number)) if res.theme_number is not None else ""
    mode_val: Literal["active", "paused", "stale"] = sub["mode"] if sub["mode"] in ("active", "paused", "stale") else "stale"
    return LayerSubscriptionItem(
        theme_number=theme_num,
        theme_label=res.theme_label or "",
        knowledge_type=_worldview_lit(res.theme_knowledge_type),
        theme_state=res.theme_state or "empty",
        preferred_kb_number=pref_meta["number"] if pref_meta is not None else None,
        canonical_kb_number=canon_meta["number"] if canon_meta is not None else None,
        canonical_kb_label=canon_meta["label"] if canon_meta is not None else "",
        resolution_source=res.resolution_source,
        mode=mode_val,
        auto_ground_ingest=bool(sub.get("auto_ground_ingest")),
        created_at=float(sub["created_at"]),
        updated_at=float(sub["updated_at"]),
    )


def _theme_candidate_kbs(conn: sqlite3.Connection, theme_id: int, knowledge_type: str, theme_canonical_kb_id: int | None) -> list[LayerCandidateKbItem]:
    rows = conn.execute(
        """
        SELECT kb.id, kb.number, kb.label
        FROM theme_knowledge_bases tkb
        JOIN knowledge_bases kb ON kb.id = tkb.kb_id
        WHERE tkb.theme_id = ?
          AND COALESCE(tkb.excluded, 0) = 0
          AND COALESCE(kb.is_personal, 0) = 0
          AND COALESCE(kb.state, 'active') = 'active'
          AND kb.knowledge_type = ?
          AND COALESCE(kb.effective_knowledge_type, kb.knowledge_type) = ?
        ORDER BY kb.id ASC
        """,
        (int(theme_id), knowledge_type, knowledge_type),
    ).fetchall()
    items: list[LayerCandidateKbItem] = []
    for row in rows:
        kb_num = ids.format_public_id(int(row[1])) if row[1] is not None else None
        items.append(
            LayerCandidateKbItem(
                kb_number=kb_num,
                label=str(row[2] or ""),
                is_theme_canonical=(theme_canonical_kb_id is not None and int(row[0]) == int(theme_canonical_kb_id)),
            )
        )
    return items


def _find_visible_target_entity(conn: sqlite3.Connection, *, target_kb_id: int, target_entity_id: str | None, target_name: str | None) -> dict[str, Any] | None:
    hidden_docs = dbm.hidden_document_ids(conn, kb_id=target_kb_id) | dbm.pending_document_ids(conn, kb_id=target_kb_id)

    def _visible(row: sqlite3.Row | None) -> bool:
        if row is None:
            return False
        if not hidden_docs:
            return True
        sources = json.loads(row["sources"]) if row["sources"] else []
        return not sources or any(str(s) not in hidden_docs for s in sources)

    if target_entity_id is not None and target_entity_id.strip():
        row = conn.execute(
            "SELECT id, name, norm_name, type, observations, sources FROM entities WHERE id=? AND kb_id=?",
            (target_entity_id.strip(), target_kb_id),
        ).fetchone()
        if not _visible(row):
            return None
        return {
            "id": str(row["id"]),
            "name": str(row["name"]),
            "norm_name": str(row["norm_name"]),
            "type": str(row["type"]),
        }

    if target_name is not None and target_name.strip():
        norm = normalize_name(target_name) or target_name.strip().casefold()
        rows = conn.execute(
            "SELECT id, name, norm_name, type, observations, sources FROM entities WHERE kb_id=? AND norm_name=? ORDER BY id ASC",
            (target_kb_id, norm),
        ).fetchall()
        for row in rows:
            if _visible(row):
                return {
                    "id": str(row["id"]),
                    "name": str(row["name"]),
                    "norm_name": str(row["norm_name"]),
                    "type": str(row["type"]),
                }
        for ent in dbm.find_entities_by_name_or_alias(conn, norm, kb_id=target_kb_id):
            row = conn.execute(
                "SELECT id, name, norm_name, type, observations, sources FROM entities WHERE id=? AND kb_id=?",
                (ent.id, target_kb_id),
            ).fetchone()
            if _visible(row):
                return {
                    "id": str(row["id"]),
                    "name": str(row["name"]),
                    "norm_name": str(row["norm_name"]),
                    "type": str(row["type"]),
                }
    return None


def _serialize_suggestion(conn: sqlite3.Connection, sug: dict[str, Any], kb_cache: dict[int, dict[str, Any] | None]) -> BridgeSuggestionItem:
    src_kb_id = int(sug["source_kb_id"])
    src_eid = str(sug["source_entity_id"])
    src_row = conn.execute("SELECT name, type FROM entities WHERE id=? AND kb_id=?", (src_eid, src_kb_id)).fetchone()
    res = layer_bridges.resolve_theme_canonical(conn, int(sug["target_theme_id"]))
    tgt_kb_id = int(sug["target_kb_id"])
    tgt_kb_meta = _kb_meta(conn, tgt_kb_id, kb_cache)
    tgt_eid = str(sug["target_entity_id"])
    tgt_row = conn.execute("SELECT name, observations FROM entities WHERE id=? AND kb_id=?", (tgt_eid, tgt_kb_id)).fetchone()
    tgt_summary = ""
    if tgt_row is not None and tgt_row[1]:
        try:
            obs = json.loads(tgt_row[1])
        except (TypeError, ValueError):
            obs = []
        if isinstance(obs, list):
            for item in obs:
                cleaned = " ".join(str(item).split()).strip()
                if cleaned:
                    tgt_summary = cleaned[:160]
                    break
    theme_num = ids.format_public_id(int(res.theme_number)) if res.theme_number is not None else None
    return BridgeSuggestionItem(
        id=int(sug["id"]),
        source_entity_id=src_eid,
        source_entity_name=str(src_row[0]) if src_row is not None else src_eid,
        source_entity_type=str(src_row[1]) if src_row is not None else "Concept",
        source_document_id=sug.get("source_document_id"),
        target_theme_number=theme_num,
        target_theme_label=res.theme_label or "",
        target_worldview=_worldview_lit(res.theme_knowledge_type),
        target_kb_number=tgt_kb_meta["number"] if tgt_kb_meta is not None else None,
        target_kb_label=tgt_kb_meta["label"] if tgt_kb_meta is not None else "",
        target_entity_id=tgt_eid,
        target_name=str(tgt_row[0]) if tgt_row is not None else str(sug["target_norm_name"]),
        target_norm_name=str(sug["target_norm_name"]),
        target_entity_type=str(sug["target_entity_type"]),
        target_summary=tgt_summary,
        proposed_bridge_kind=sug["proposed_bridge_kind"],
        score=float(sug["score"]),
        status=sug["status"],
        created_at=float(sug["created_at"]),
        updated_at=float(sug["updated_at"]),
    )


def build_layer_handlers(ctx: V1Context) -> dict[str, Any]:
    """Build Starlette handlers for v1 layer subscription, bridge, and suggestion endpoints."""

    @v1_endpoint
    async def list_layers(request: Request) -> JSONResponse:
        kb = resolve_kb(ctx, request, capability="read")
        _require_personal_owner_if_personal(ctx, request, kb)

        def _load() -> LayerSubscriptionListResponse:
            conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
            try:
                kb_cache: dict[int, dict[str, Any] | None] = {}
                subs_raw = layer_bridges.list_subscriptions(conn, kb.id)
                subs = [_serialize_subscription(conn, sub, kb_cache) for sub in subs_raw]
                subscribed_theme_ids = {int(sub["target_theme_id"]) for sub in subs_raw}

                themes = sorted(
                    (t for t in themes_store.list_themes(conn) if t.get("state") == "active"),
                    key=lambda t: int(t["number"]),
                    reverse=True,
                )
                available: list[AvailableLayerThemeItem] = []
                for th in themes:
                    tid = int(th["id"])
                    res = layer_bridges.resolve_theme_canonical(conn, tid)
                    canon_meta = _kb_meta(conn, res.canonical_kb_id, kb_cache)
                    t_canon_raw = th.get("canonical_kb_id")
                    t_canon_id = int(t_canon_raw) if t_canon_raw is not None else None
                    available.append(
                        AvailableLayerThemeItem(
                            theme_number=ids.format_public_id(int(th["number"])),
                            label=str(th["label"]),
                            description=str(th.get("description") or ""),
                            knowledge_type=_worldview_lit(th["knowledge_type"]),
                            state=str(th["state"]),
                            canonical_kb_number=canon_meta["number"] if canon_meta is not None else None,
                            canonical_kb_label=canon_meta["label"] if canon_meta is not None else "",
                            subscribed=tid in subscribed_theme_ids,
                            candidate_kbs=_theme_candidate_kbs(conn, tid, str(th["knowledge_type"]), t_canon_id),
                        )
                    )
                return LayerSubscriptionListResponse(
                    kb_number=kb_number_str(kb),
                    max_subscriptions=layer_bridges.max_layer_subscriptions_per_kb(conn),
                    subscriptions=subs,
                    available_themes=available,
                )
            finally:
                conn.close()

        payload = await asyncio.to_thread(_load)
        return JSONResponse(payload.model_dump())

    @v1_endpoint
    async def create_layer(request: Request) -> JSONResponse:
        principal = enforce_v1_auth_policy(request)
        kb = resolve_kb(ctx, request, capability="curate")
        body = await read_v1_json(request, CreateLayerSubscriptionRequest)
        pref_kb_id = _resolve_preferred_kb_id(ctx, body.preferred_kb_number) if body.preferred_kb_number is not None else None

        def _write() -> LayerSubscriptionDetailResponse:
            conn = dbm.connect_existing(ctx.settings.db_file)
            try:
                theme_row = _resolve_theme_row(conn, body.target_theme_number)
                sub = layer_bridges.create_subscription(
                    conn,
                    kb_id=kb.id,
                    target_theme_id=int(theme_row["id"]),
                    preferred_kb_id=pref_kb_id,
                    mode=body.mode,
                    auto_ground_ingest=body.auto_ground_ingest,
                    created_by_account_id=principal.account_id,
                )
                conn.commit()
                kb_cache: dict[int, dict[str, Any] | None] = {}
                return LayerSubscriptionDetailResponse(
                    kb_number=kb_number_str(kb),
                    subscription=_serialize_subscription(conn, sub, kb_cache),
                )
            except (layer_bridges.LayerBridgeError, BridgeWorldviewError) as exc:
                conn.rollback()
                _raise_domain_error(exc)
                raise
            finally:
                conn.close()

        payload = await asyncio.to_thread(_write)
        return JSONResponse(payload.model_dump(), status_code=201)

    @v1_endpoint
    async def update_layer(request: Request) -> JSONResponse:
        kb = resolve_kb(ctx, request, capability="curate")
        raw_theme = str(request.path_params.get("theme_number") or request.path_params.get("theme") or "")
        body = await read_v1_json(request, UpdateLayerSubscriptionRequest)
        if not body.model_fields_set:
            raise V1Error(400, "invalid_request", "At least one updatable field is required")
        update_kwargs: dict[str, Any] = {}
        if "preferred_kb_number" in body.model_fields_set:
            update_kwargs["preferred_kb_id"] = _resolve_preferred_kb_id(ctx, body.preferred_kb_number) if body.preferred_kb_number is not None else None
        if "mode" in body.model_fields_set:
            if body.mode is None:
                raise V1Error(400, "invalid_mode", "mode must not be null")
            update_kwargs["mode"] = body.mode
        if "auto_ground_ingest" in body.model_fields_set:
            if body.auto_ground_ingest is None:
                raise V1Error(400, "invalid_auto_ground_ingest", "auto_ground_ingest must not be null")
            update_kwargs["auto_ground_ingest"] = body.auto_ground_ingest

        def _write() -> LayerSubscriptionDetailResponse:
            conn = dbm.connect_existing(ctx.settings.db_file)
            try:
                theme_row = _resolve_theme_row(conn, raw_theme)
                sub = layer_bridges.update_subscription(
                    conn,
                    kb_id=kb.id,
                    target_theme_id=int(theme_row["id"]),
                    **update_kwargs,
                )
                conn.commit()
                kb_cache: dict[int, dict[str, Any] | None] = {}
                return LayerSubscriptionDetailResponse(
                    kb_number=kb_number_str(kb),
                    subscription=_serialize_subscription(conn, sub, kb_cache),
                )
            except (layer_bridges.LayerBridgeError, BridgeWorldviewError) as exc:
                conn.rollback()
                _raise_domain_error(exc)
                raise
            finally:
                conn.close()

        payload = await asyncio.to_thread(_write)
        return JSONResponse(payload.model_dump())

    @v1_endpoint
    async def delete_layer(request: Request) -> JSONResponse:
        kb = resolve_kb(ctx, request, capability="curate")
        raw_theme = str(request.path_params.get("theme_number") or request.path_params.get("theme") or "")
        purge_bridges = _parse_bool_query(request, "purge_bridges", default=False)

        def _write() -> DeleteLayerSubscriptionResponse:
            conn = dbm.connect_existing(ctx.settings.db_file)
            try:
                theme_row = _resolve_theme_row(conn, raw_theme)
                req_tid = int(theme_row["id"])
                target_tid = req_tid
                if layer_bridges.get_subscription(conn, kb.id, req_tid) is None:
                    resolved = layer_bridges.resolve_active_theme(conn, req_tid)
                    if resolved is not None:
                        target_tid = int(resolved["id"])
                deleted = layer_bridges.delete_subscription(
                    conn,
                    kb_id=kb.id,
                    target_theme_id=target_tid,
                    mark_bridges_stale=True,
                    purge_bridges=purge_bridges,
                )
                if not deleted:
                    raise V1Error(404, "subscription_not_found", "Layer subscription not found")
                conn.commit()
                return DeleteLayerSubscriptionResponse(
                    kb_number=kb_number_str(kb),
                    theme_number=ids.format_public_id(int(theme_row["number"])),
                    deleted=True,
                    bridges_purged=purge_bridges,
                )
            finally:
                conn.close()

        payload = await asyncio.to_thread(_write)
        return JSONResponse(payload.model_dump())

    @v1_endpoint
    async def list_bridges(request: Request) -> JSONResponse:
        kb = resolve_kb(ctx, request, capability="read")
        _require_personal_owner_if_personal(ctx, request, kb)
        include_hidden = sees_hidden(ctx, request, kb)
        params = request.query_params
        entity_id = (params.get("entity_id") or "").strip() or None
        raw_theme = (params.get("target_theme") or "").strip() or None
        raw_kind = (params.get("bridge_kind") or "").strip() or None
        raw_status = (params.get("status") or "").strip() or None
        if raw_kind is not None and raw_kind not in BRIDGE_KINDS:
            raise V1Error(422, "invalid_bridge_kind", f"bridge_kind must be one of {BRIDGE_KINDS}")
        if raw_status is not None and raw_status not in BRIDGE_STATUSES:
            raise V1Error(422, "invalid_bridge_status", f"status must be one of {BRIDGE_STATUSES}")

        def _load() -> BridgeListResponse:
            conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
            try:
                target_theme_id: int | None = None
                if raw_theme is not None:
                    theme_row = _resolve_theme_row(conn, raw_theme)
                    resolved = layer_bridges.resolve_active_theme(conn, int(theme_row["id"]))
                    target_theme_id = int(resolved["id"]) if resolved is not None else int(theme_row["id"])
                rows = kb_cross_layer_bridges_detail(
                    conn,
                    kb_id=kb.id,
                    entity_id=entity_id,
                    target_theme_id=target_theme_id,
                    bridge_kind=raw_kind,
                    status=raw_status,
                    include_hidden=include_hidden,
                    require_active_target=False,
                )
                items = [CrossLayerBridgeItem.model_validate(row) for row in rows]
                return BridgeListResponse(kb_number=kb_number_str(kb), items=items, total=len(items))
            finally:
                conn.close()

        payload = await asyncio.to_thread(_load)
        return JSONResponse(payload.model_dump())

    @v1_endpoint
    async def create_bridge(request: Request) -> JSONResponse:
        kb = resolve_kb(ctx, request, capability="curate")
        body = await read_v1_json(request, CreateBridgeRequest)

        def _write() -> BridgeDetailResponse:
            conn = dbm.connect_existing(ctx.settings.db_file)
            try:
                src_ent = dbm.get_entity(conn, body.source_entity_id, kb_id=kb.id)
                if src_ent is None:
                    raise V1Error(404, "source_entity_not_found", "Source entity not found")
                if body.source_document_id is not None:
                    if conn.execute("SELECT 1 FROM documents WHERE id=? AND kb_id=?", (body.source_document_id, kb.id)).fetchone() is None:
                        raise V1Error(404, "document_not_found", "Source document not found")

                theme_row = _resolve_theme_row(conn, body.target_theme_number)
                sub = layer_bridges.get_subscription(conn, kb.id, int(theme_row["id"]))
                pref_kb = int(sub["preferred_kb_id"]) if sub is not None and sub.get("preferred_kb_id") is not None else None
                res = layer_bridges.resolve_theme_canonical(conn, int(theme_row["id"]), preferred_kb_id=pref_kb)
                if res.resolved_theme_id is None or res.theme_state != "active":
                    raise V1Error(422, "theme_not_active", "Target theme is not active")
                if res.canonical_kb_id is None:
                    raise V1Error(422, "bridge_target_not_found", "Target theme has no active canonical shared KB")

                target_ent = _find_visible_target_entity(
                    conn,
                    target_kb_id=res.canonical_kb_id,
                    target_entity_id=body.target_entity_id,
                    target_name=body.target_name,
                )
                if target_ent is None:
                    raise V1Error(422, "bridge_target_not_found", "Target entity was not found in the resolved canonical KB")

                from ...collaboration import worldview as worldview_mod

                if body.source_document_id is not None and kb.is_personal and is_mention_bridge(body.bridge_kind):
                    drow = conn.execute("SELECT worldview_hint FROM documents WHERE id=? AND kb_id=?", (body.source_document_id, kb.id)).fetchone()
                    if drow is not None and drow[0] == "real":
                        src_wv = "real"
                    else:
                        src_wv = worldview_mod.document_worldview(conn, kb.id, body.source_document_id)
                elif body.source_document_id is not None:
                    src_wv = worldview_mod.document_worldview(conn, kb.id, body.source_document_id)
                else:
                    src_wv = worldview_mod.effective_worldview(conn, kb.id)
                check_bridge_worldview(src_wv, str(res.theme_knowledge_type), body.bridge_kind)

                if not tbox.are_classes_compatible(src_ent.type, target_ent["type"]):
                    raise V1Error(
                        422,
                        "bridge_homonym_disjoint_blocked",
                        f"Entity types {src_ent.type!r} and {target_ent['type']!r} are incompatible for cross-layer bridging (CB7)",
                        details={"source_type": src_ent.type, "target_type": target_ent["type"]},
                    )

                created = layer_bridges.upsert_bridge(
                    conn,
                    source_kb_id=kb.id,
                    source_entity_id=src_ent.id,
                    source_document_id=body.source_document_id,
                    target_theme_id=res.resolved_theme_id,
                    resolved_target_kb_id=res.canonical_kb_id,
                    resolved_target_entity_id=target_ent["id"],
                    target_norm_name=target_ent["norm_name"],
                    target_entity_type=target_ent["type"],
                    bridge_kind=body.bridge_kind,
                    origin="manual",
                    status="active",
                    confidence=float(body.confidence),
                    rationale=body.rationale.strip(),
                )
                conn.commit()
                enriched = next(
                    (
                        item
                        for item in kb_cross_layer_bridges_detail(
                            conn,
                            kb_id=kb.id,
                            entity_id=src_ent.id,
                            status=None,
                            include_hidden=True,
                            require_active_target=False,
                        )
                        if item["id"] == created["id"]
                    ),
                    None,
                )
                assert enriched is not None
                return BridgeDetailResponse(
                    kb_number=kb_number_str(kb),
                    bridge=CrossLayerBridgeItem.model_validate(enriched),
                )
            except (layer_bridges.LayerBridgeError, BridgeWorldviewError) as exc:
                conn.rollback()
                _raise_domain_error(exc)
                raise
            finally:
                conn.close()

        payload = await asyncio.to_thread(_write)
        return JSONResponse(payload.model_dump(), status_code=201)

    @v1_endpoint
    async def delete_bridge_endpoint(request: Request) -> JSONResponse:
        kb = resolve_kb(ctx, request, capability="curate")
        bridge_id = str(request.path_params.get("bridge_id") or "").strip()
        if not bridge_id:
            raise V1Error(400, "invalid_bridge_id", "bridge_id is required")
        reject = _parse_bool_query(request, "reject", default=False)

        def _write() -> DeleteBridgeResponse:
            conn = dbm.connect_existing(ctx.settings.db_file)
            try:
                existing = layer_bridges.get_bridge(conn, bridge_id)
                if existing is None or int(existing["source_kb_id"]) != int(kb.id):
                    raise not_found_error("Bridge not found")
                if reject:
                    layer_bridges.update_bridge_status(conn, bridge_id, status="rejected")
                else:
                    layer_bridges.delete_bridge(conn, bridge_id, source_kb_id=kb.id)
                conn.commit()
                return DeleteBridgeResponse(
                    kb_number=kb_number_str(kb),
                    bridge_id=bridge_id,
                    deleted=not reject,
                    status="rejected" if reject else "deleted",
                )
            finally:
                conn.close()

        payload = await asyncio.to_thread(_write)
        return JSONResponse(payload.model_dump())

    @v1_endpoint
    async def list_bridge_suggestions(request: Request) -> JSONResponse:
        kb = resolve_kb(ctx, request, capability="read")
        _require_personal_owner_if_personal(ctx, request, kb)
        include_hidden = sees_hidden(ctx, request, kb)
        params = request.query_params
        raw_status = (params.get("status") or "pending").strip()
        status_filter: str | None = None if raw_status == "all" else raw_status
        try:
            limit = parse_limit(params.get("limit"), default=50, minimum=1, maximum=200)
        except ValueError as exc:
            raise V1Error(400, "invalid_limit", "limit must be an integer between 1 and 200") from exc

        def _load() -> BridgeSuggestionListResponse:
            conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
            try:
                rows = layer_bridges.list_suggestions(conn, kb.id, status=status_filter, limit=limit)
                hidden_docs = set() if include_hidden else (dbm.hidden_document_ids(conn, kb_id=kb.id) | dbm.pending_document_ids(conn, kb_id=kb.id))
                kb_cache: dict[int, dict[str, Any] | None] = {}
                items: list[BridgeSuggestionItem] = []
                for sug in rows:
                    if not include_hidden and hidden_docs:
                        if sug.get("source_document_id") and str(sug["source_document_id"]) in hidden_docs:
                            continue
                        src_ent = dbm.get_entity(conn, str(sug["source_entity_id"]), kb_id=kb.id)
                        if src_ent is None or (src_ent.sources and not any(s not in hidden_docs for s in src_ent.sources)):
                            continue
                    items.append(_serialize_suggestion(conn, sug, kb_cache))
                return BridgeSuggestionListResponse(kb_number=kb_number_str(kb), items=items, total=len(items))
            except layer_bridges.LayerBridgeError as exc:
                _raise_domain_error(exc)
                raise
            finally:
                conn.close()

        payload = await asyncio.to_thread(_load)
        return JSONResponse(payload.model_dump())

    @v1_endpoint
    async def accept_bridge_suggestion(request: Request) -> JSONResponse:
        principal = enforce_v1_auth_policy(request)
        kb = resolve_kb(ctx, request, capability="curate")
        raw_id = str(request.path_params.get("id") or "").strip()
        try:
            sug_id = int(raw_id)
        except ValueError as exc:
            raise V1Error(400, "invalid_suggestion_id", "suggestion id must be an integer") from exc
        if sug_id <= 0:
            raise V1Error(400, "invalid_suggestion_id", "suggestion id must be positive")
        raw_body = await read_optional_v1_json_dict(request)
        if raw_body:
            req = AcceptBridgeSuggestionRequest.model_validate(raw_body)
            subscribe = req.subscribe
        else:
            subscribe = _parse_bool_query(request, "subscribe", default=True)

        def _write() -> AcceptBridgeSuggestionResponse:
            conn = dbm.connect_existing(ctx.settings.db_file)
            try:
                sug = layer_bridges.get_suggestion(conn, sug_id, source_kb_id=kb.id)
                if sug is None:
                    raise V1Error(404, "suggestion_not_found", "Bridge suggestion not found")
                src_ent = dbm.get_entity(conn, str(sug["source_entity_id"]), kb_id=kb.id)
                if src_ent is not None and not tbox.are_classes_compatible(src_ent.type, str(sug["target_entity_type"])):
                    raise V1Error(
                        422,
                        "bridge_homonym_disjoint_blocked",
                        f"Entity types {src_ent.type!r} and {sug['target_entity_type']!r} are incompatible for cross-layer bridging (CB7)",
                        details={"source_type": src_ent.type, "target_type": str(sug["target_entity_type"])},
                    )
                updated_sug, created_br = layer_bridges.accept_suggestion(
                    conn,
                    sug_id,
                    source_kb_id=kb.id,
                    subscribe=subscribe,
                    actor_account_id=principal.account_id,
                )
                conn.commit()
                kb_cache: dict[int, dict[str, Any] | None] = {}
                enriched = next(
                    (
                        item
                        for item in kb_cross_layer_bridges_detail(
                            conn,
                            kb_id=kb.id,
                            entity_id=str(created_br["source_entity_id"]),
                            status=None,
                            include_hidden=True,
                            require_active_target=False,
                        )
                        if item["id"] == created_br["id"]
                    ),
                    None,
                )
                assert enriched is not None
                return AcceptBridgeSuggestionResponse(
                    kb_number=kb_number_str(kb),
                    suggestion=_serialize_suggestion(conn, updated_sug, kb_cache),
                    bridge=CrossLayerBridgeItem.model_validate(enriched),
                )
            except (layer_bridges.LayerBridgeError, BridgeWorldviewError) as exc:
                conn.rollback()
                _raise_domain_error(exc)
                raise
            finally:
                conn.close()

        payload = await asyncio.to_thread(_write)
        return JSONResponse(payload.model_dump())

    @v1_endpoint
    async def dismiss_bridge_suggestion(request: Request) -> JSONResponse:
        kb = resolve_kb(ctx, request, capability="curate")
        raw_id = str(request.path_params.get("id") or "").strip()
        try:
            sug_id = int(raw_id)
        except ValueError as exc:
            raise V1Error(400, "invalid_suggestion_id", "suggestion id must be an integer") from exc
        if sug_id <= 0:
            raise V1Error(400, "invalid_suggestion_id", "suggestion id must be positive")

        def _write() -> DismissBridgeSuggestionResponse:
            conn = dbm.connect_existing(ctx.settings.db_file)
            try:
                updated_sug = layer_bridges.dismiss_suggestion(conn, sug_id, source_kb_id=kb.id)
                if updated_sug is None:
                    raise V1Error(404, "suggestion_not_found", "Bridge suggestion not found")
                conn.commit()
                kb_cache: dict[int, dict[str, Any] | None] = {}
                return DismissBridgeSuggestionResponse(
                    kb_number=kb_number_str(kb),
                    suggestion=_serialize_suggestion(conn, updated_sug, kb_cache),
                )
            finally:
                conn.close()

        payload = await asyncio.to_thread(_write)
        return JSONResponse(payload.model_dump())

    return {
        "list_layers": list_layers,
        "create_layer": create_layer,
        "update_layer": update_layer,
        "delete_layer": delete_layer,
        "list_bridges": list_bridges,
        "create_bridge": create_bridge,
        "delete_bridge": delete_bridge_endpoint,
        "list_bridge_suggestions": list_bridge_suggestions,
        "accept_bridge_suggestion": accept_bridge_suggestion,
        "dismiss_bridge_suggestion": dismiss_bridge_suggestion,
    }
