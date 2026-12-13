"""Cross-layer theme subscription, bridge, and suggestion endpoints for `/api/v1/kbs/{kb}/*`."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from typing import Any, Literal

from starlette.requests import Request
from starlette.responses import JSONResponse

from ...collaboration import layer_lexicon, worldview as worldview_mod
from ...collaboration.worldview import Worldview
from ...core import ids
from ...ontology.base import normalize_name
from ...ontology.bridges import BRIDGE_KINDS, BRIDGE_STATUSES, BridgeWorldviewError, check_bridge_worldview
from ...store import db as dbm, layer_bridges, themes as themes_store
from ...store.knowledge_base import KnowledgeBaseInfo, KnowledgeBaseNotFound
from ...store.queries import kb_cross_layer_bridges_detail
from ..security import request_auth_scope
from ._context import (
    V1Context,
    enforce_v1_auth_policy,
    kb_decide,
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
    AvailableLayerKbItem,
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


def _parse_kb_number(raw: str, *, field_name: str = "target_kb_number") -> int:
    text = str(raw or "").strip()
    if not text or not text.isascii() or not text.isdigit() or text[0] == "0":
        raise V1Error(400, "invalid_kb", f"{field_name} must be an external knowledge base number")
    try:
        number = ids.parse_public_id(text)
    except ValueError as exc:
        raise V1Error(400, "invalid_kb", f"{field_name} must be an external knowledge base number") from exc
    if number < ids.MIN_CURRENT_NUMBER:
        raise V1Error(400, "invalid_kb", "Internal integer kb_id is not accepted; use external knowledge base number")
    return number


def _resolve_preferred_kb_id(ctx: V1Context, raw_kb_number: str) -> int:
    number = _parse_kb_number(raw_kb_number, field_name="preferred_kb_number")
    try:
        target = ctx.theme_mgr.get_kb_by_number(number)
    except KnowledgeBaseNotFound as exc:
        raise V1Error(422, "preferred_kb_not_in_theme", "Preferred knowledge base is not an active member of this theme") from exc
    if not target.is_shared:
        raise V1Error(422, "preferred_kb_not_in_theme", "Preferred knowledge base is not an active member of this theme")
    return int(target.id)


def _enforce_direct_target_kb_access(ctx: V1Context, request: Request, target: KnowledgeBaseInfo) -> None:
    """Enforce B1 isolation on direct-KB layer targets: active shared KB readable by caller, or caller's own personal KB."""
    if target.is_personal:
        principal = enforce_v1_auth_policy(request)
        if principal.account_id is None or request_auth_scope(request) == "anonymous":
            raise V1Error(404, "target_kb_not_found", "Target knowledge base not found")
        if target.account_id is None or int(principal.account_id) != int(target.account_id):
            raise V1Error(403, "kb_capability_required", "Cannot subscribe to another user's private personal knowledge base")
        return
    if kb_decide(ctx, request, target, "read") != "allow":
        raise V1Error(403, "kb_capability_required", "Insufficient permissions for target knowledge base")


def _resolve_direct_target_kb(ctx: V1Context, request: Request, raw_kb_number: str) -> KnowledgeBaseInfo:
    number = _parse_kb_number(raw_kb_number, field_name="target_kb_number")
    try:
        target = ctx.theme_mgr.get_kb_by_number(number)
    except KnowledgeBaseNotFound as exc:
        raise V1Error(404, "target_kb_not_found", "Target knowledge base not found") from exc
    _enforce_direct_target_kb_access(ctx, request, target)
    return target


def _resolve_layer_path_target(conn: sqlite3.Connection, ctx: V1Context, request: Request, raw_target: str) -> tuple[Literal["theme", "kb"], dict[str, Any] | KnowledgeBaseInfo]:
    """Resolve PATCH/DELETE `/layers/{target}` by theme number first, then by direct KB number (namespaces are disjoint)."""
    number = _parse_theme_number(raw_target)
    theme_row = themes_store.get_theme_by_number(conn, number)
    if theme_row is not None:
        return "theme", theme_row
    try:
        kb_target = ctx.theme_mgr.get_kb_by_number(number)
    except KnowledgeBaseNotFound as exc:
        raise V1Error(404, "subscription_not_found", "Layer subscription target not found") from exc
    _enforce_direct_target_kb_access(ctx, request, kb_target)
    return "kb", kb_target


def _raise_domain_error(exc: Exception) -> None:
    if isinstance(exc, BridgeWorldviewError):
        raise V1Error(exc.status_code, exc.code, str(exc), details=exc.to_details()) from exc
    if isinstance(exc, layer_bridges.LayerBridgeError):
        raise V1Error(exc.status_code, exc.code, str(exc), details=exc.details or None) from exc
    raise exc


def _worldview_or_none(raw: Any) -> Worldview | None:
    """Return ``raw`` as a worldview, or ``None`` when it is not one (a personal knowledge base has no knowledge type, and a not-judged entity has no worldview; rule U10: no default)."""
    return worldview_mod.effective_unit_worldview(None, raw if isinstance(raw, str) else None)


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
    mode_val: Literal["active", "paused", "stale"] = sub["mode"] if sub["mode"] in ("active", "paused", "stale") else "stale"
    if sub.get("target_kb_id") is not None and sub.get("target_theme_id") is None:
        resolved = layer_bridges.resolve_subscription_target(conn, sub)
        kb_num = resolved["kb_number"]
        kb_lbl = str(resolved["kb_label"] or "")
        return LayerSubscriptionItem(
            target_kind="kb",
            theme_number=None,
            theme_label="",
            target_theme_number=None,
            target_theme_label=None,
            target_kb_number=kb_num,
            target_kb_label=kb_lbl,
            knowledge_type=_worldview_or_none(resolved["worldview"]),
            theme_state=str(resolved["state"] or "active"),
            preferred_kb_number=None,
            canonical_kb_number=kb_num,
            canonical_kb_label=kb_lbl,
            resolution_source=str(resolved["resolution_source"] or "direct_kb"),
            mode=mode_val,
            auto_ground_ingest=bool(sub.get("auto_ground_ingest")),
            created_at=float(sub["created_at"]),
            updated_at=float(sub["updated_at"]),
        )

    pref_id = int(sub["preferred_kb_id"]) if sub.get("preferred_kb_id") is not None else None
    res = layer_bridges.resolve_theme_canonical(conn, int(sub["target_theme_id"]), preferred_kb_id=pref_id)
    pref_meta = _kb_meta(conn, pref_id, kb_cache)
    canon_meta = _kb_meta(conn, res.canonical_kb_id, kb_cache)
    theme_num = ids.format_public_id(int(res.theme_number)) if res.theme_number is not None else ""
    theme_lbl = res.theme_label or ""
    return LayerSubscriptionItem(
        target_kind="theme",
        theme_number=theme_num,
        theme_label=theme_lbl,
        target_theme_number=theme_num or None,
        target_theme_label=theme_lbl,
        target_kb_number=None,
        target_kb_label=None,
        knowledge_type=_worldview_or_none(res.theme_knowledge_type),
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
    if sug.get("target_theme_id") is not None:
        res = layer_bridges.resolve_theme_canonical(conn, int(sug["target_theme_id"]))
        target_kind: Literal["theme", "kb"] = "theme"
        theme_num = ids.format_public_id(int(res.theme_number)) if res.theme_number is not None else None
        theme_label = res.theme_label or ""
        target_wv = _worldview_or_none(res.theme_knowledge_type)
    else:
        target_kind = "kb"
        theme_num = None
        theme_label = ""
        target_wv = layer_bridges.direct_target_worldview(conn, tgt_kb_id, tgt_eid)
    return BridgeSuggestionItem(
        id=int(sug["id"]),
        source_entity_id=src_eid,
        source_entity_name=str(src_row[0]) if src_row is not None else src_eid,
        source_entity_type=str(src_row[1]) if src_row is not None else "Concept",
        source_document_id=sug.get("source_document_id"),
        target_kind=target_kind,
        target_theme_number=theme_num,
        target_theme_label=theme_label,
        target_worldview=target_wv,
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


def _visible_doc_count_for_kb(conn: sqlite3.Connection, kb_id: int) -> int:
    tombstone_clause = " AND NOT EXISTS (SELECT 1 FROM purged_tombstones pt WHERE pt.id = d.id AND pt.kb_id = d.kb_id)" if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='purged_tombstones' LIMIT 1").fetchone() is not None else ""
    row = conn.execute(
        f"SELECT COUNT(*) FROM documents d WHERE d.kb_id=? AND COALESCE(d.hidden, 0)=0 AND COALESCE(d.extraction_status, 'extracted') != 'pending'{tombstone_clause}",
        (int(kb_id),),
    ).fetchone()
    return int(row[0]) if row is not None else 0


def build_layer_handlers(ctx: V1Context) -> dict[str, Any]:
    """Build Starlette handlers for v1 layer subscription, bridge, and suggestion endpoints."""

    @v1_endpoint
    async def list_layers(request: Request) -> JSONResponse:
        kb = resolve_kb(ctx, request, capability="read")
        _require_personal_owner_if_personal(ctx, request, kb)
        principal = enforce_v1_auth_policy(request)
        auth_scope = request_auth_scope(request)

        candidate_kbs: list[KnowledgeBaseInfo] = []
        for cand in ctx.theme_mgr.list_kbs(include_private=True):
            if cand.id == kb.id or cand.number is None or cand.state != "active":
                continue
            if cand.is_personal:
                if principal.account_id is not None and auth_scope != "anonymous" and cand.account_id is not None and int(cand.account_id) == int(principal.account_id):
                    candidate_kbs.append(cand)
            elif kb_decide(ctx, request, cand, "read") == "allow":
                candidate_kbs.append(cand)

        def _load() -> LayerSubscriptionListResponse:
            conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
            try:
                kb_cache: dict[int, dict[str, Any] | None] = {}
                subs_raw = layer_bridges.list_subscriptions(conn, kb.id)
                subs = [_serialize_subscription(conn, sub, kb_cache) for sub in subs_raw]
                subscribed_theme_ids = {int(sub["target_theme_id"]) for sub in subs_raw if sub.get("target_theme_id") is not None}
                subscribed_kb_ids = {int(sub["target_kb_id"]) for sub in subs_raw if sub.get("target_kb_id") is not None}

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
                            knowledge_type=_worldview_or_none(th["knowledge_type"]),
                            state=str(th["state"]),
                            canonical_kb_number=canon_meta["number"] if canon_meta is not None else None,
                            canonical_kb_label=canon_meta["label"] if canon_meta is not None else "",
                            subscribed=tid in subscribed_theme_ids,
                            candidate_kbs=_theme_candidate_kbs(conn, tid, str(th["knowledge_type"]), t_canon_id),
                        )
                    )

                available_kbs: list[AvailableLayerKbItem] = []
                for cand in sorted(candidate_kbs, key=lambda c: (1 if c.is_personal else 0, -(c.number or 0))):
                    available_kbs.append(
                        AvailableLayerKbItem(
                            kb_number=ids.format_public_id(int(cand.number)) if cand.number is not None else "",
                            label=str(cand.label or ""),
                            knowledge_type=layer_bridges.layer_kb_worldview(conn, cand.id),
                            is_personal=bool(cand.is_personal),
                            visible_documents=_visible_doc_count_for_kb(conn, cand.id),
                            subscribed=cand.id in subscribed_kb_ids,
                        )
                    )

                return LayerSubscriptionListResponse(
                    kb_number=kb_number_str(kb),
                    max_subscriptions=layer_bridges.max_layer_subscriptions_per_kb(conn),
                    subscriptions=subs,
                    available_themes=available,
                    available_kbs=available_kbs,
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
        direct_target_kb: KnowledgeBaseInfo | None = None
        pref_kb_id: int | None = None
        if body.target_kb_number is not None and body.target_kb_number.strip():
            direct_target_kb = _resolve_direct_target_kb(ctx, request, body.target_kb_number)
            if body.preferred_kb_number is not None:
                pref_kb_id = _parse_kb_number(body.preferred_kb_number, field_name="preferred_kb_number")
                if direct_target_kb.number is None or int(pref_kb_id) != int(direct_target_kb.number):
                    raise V1Error(422, "preferred_kb_not_supported_for_direct_kb", "preferred_kb_number is only supported for theme subscriptions")
                pref_kb_id = None
        elif body.preferred_kb_number is not None:
            pref_kb_id = _resolve_preferred_kb_id(ctx, body.preferred_kb_number)

        def _write() -> LayerSubscriptionDetailResponse:
            conn = dbm.connect_existing(ctx.settings.db_file)
            try:
                if direct_target_kb is not None:
                    sub = layer_bridges.create_subscription(
                        conn,
                        kb_id=kb.id,
                        target_kb_id=direct_target_kb.id,
                        mode=body.mode,
                        auto_ground_ingest=body.auto_ground_ingest,
                        created_by_account_id=principal.account_id,
                    )
                else:
                    assert body.target_theme_number is not None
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
        raw_target = str(request.path_params.get("theme_number") or request.path_params.get("theme") or "")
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
                target_kind, target_obj = _resolve_layer_path_target(conn, ctx, request, raw_target)
                if target_kind == "kb":
                    assert isinstance(target_obj, KnowledgeBaseInfo)
                    sub = layer_bridges.update_subscription(
                        conn,
                        kb_id=kb.id,
                        target_kb_id=target_obj.id,
                        **update_kwargs,
                    )
                else:
                    assert isinstance(target_obj, dict)
                    sub = layer_bridges.update_subscription(
                        conn,
                        kb_id=kb.id,
                        target_theme_id=int(target_obj["id"]),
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
        raw_target = str(request.path_params.get("theme_number") or request.path_params.get("theme") or "")
        purge_bridges = _parse_bool_query(request, "purge_bridges", default=False)

        def _write() -> DeleteLayerSubscriptionResponse:
            conn = dbm.connect_existing(ctx.settings.db_file)
            try:
                target_kind, target_obj = _resolve_layer_path_target(conn, ctx, request, raw_target)
                if target_kind == "kb":
                    assert isinstance(target_obj, KnowledgeBaseInfo)
                    deleted = layer_bridges.delete_subscription_by_target(
                        conn,
                        kb_id=kb.id,
                        target_kb_id=target_obj.id,
                        mark_bridges_stale=True,
                        purge_bridges=purge_bridges,
                    )
                    if not deleted:
                        raise V1Error(404, "subscription_not_found", "Layer subscription not found")
                    conn.commit()
                    return DeleteLayerSubscriptionResponse(
                        kb_number=kb_number_str(kb),
                        target_kind="kb",
                        theme_number=None,
                        target_kb_number=kb_number_str(target_obj),
                        deleted=True,
                        bridges_purged=purge_bridges,
                    )

                assert isinstance(target_obj, dict)
                req_tid = int(target_obj["id"])
                target_tid = req_tid
                if layer_bridges.get_subscription(conn, kb.id, req_tid) is None:
                    resolved = layer_bridges.resolve_active_theme(conn, req_tid)
                    if resolved is not None:
                        target_tid = int(resolved["id"])
                deleted = layer_bridges.delete_subscription_by_target(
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
                    target_kind="theme",
                    theme_number=ids.format_public_id(int(target_obj["number"])),
                    target_kb_number=None,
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
        viewer_account_id = enforce_v1_auth_policy(request).account_id
        params = request.query_params
        entity_id = (params.get("entity_id") or "").strip() or None
        raw_theme = (params.get("target_theme") or "").strip() or None
        raw_target_kb = (params.get("target_kb") or "").strip() or None
        raw_kind = (params.get("bridge_kind") or "").strip() or None
        raw_status = (params.get("status") or "").strip() or None
        include_virtual = _parse_bool_query(request, "include_virtual", default=(raw_status in (None, "active")))
        if raw_kind is not None and raw_kind not in BRIDGE_KINDS:
            raise V1Error(422, "invalid_bridge_kind", f"bridge_kind must be one of {BRIDGE_KINDS}")
        if raw_status is not None and raw_status not in BRIDGE_STATUSES:
            raise V1Error(422, "invalid_bridge_status", f"status must be one of {BRIDGE_STATUSES}")
        direct_filter_kb_id: int | None = None
        if raw_target_kb is not None:
            direct_filter_kb_id = _resolve_direct_target_kb(ctx, request, raw_target_kb).id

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
                    target_kb_id=direct_filter_kb_id,
                    bridge_kind=raw_kind,
                    status=raw_status,
                    include_hidden=include_hidden,
                    require_active_target=False,
                    viewer_account_id=viewer_account_id,
                    include_virtual=include_virtual,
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
        direct_target_kb: KnowledgeBaseInfo | None = None
        if body.target_kb_number is not None and body.target_kb_number.strip():
            direct_target_kb = _resolve_direct_target_kb(ctx, request, body.target_kb_number)
            if direct_target_kb.id == kb.id:
                raise V1Error(422, "self_layer_bridge", "A knowledge base cannot create a cross-layer bridge to itself")
            if direct_target_kb.state != "active":
                raise V1Error(422, "target_kb_not_active", "Target knowledge base is not active")

        def _write() -> BridgeDetailResponse:
            conn = dbm.connect_existing(ctx.settings.db_file)
            try:
                src_ent = dbm.get_entity(conn, body.source_entity_id, kb_id=kb.id)
                if src_ent is None:
                    raise V1Error(404, "source_entity_not_found", "Source entity not found")
                if body.source_document_id is not None:
                    if conn.execute("SELECT 1 FROM documents WHERE id=? AND kb_id=?", (body.source_document_id, kb.id)).fetchone() is None:
                        raise V1Error(404, "document_not_found", "Source document not found")

                resolved_theme_id: int | None = None
                direct_kb_id: int | None = None
                target_kb_id: int
                target_theme_wv: Worldview | None = None
                if direct_target_kb is not None:
                    direct_kb_id = direct_target_kb.id
                    target_kb_id = direct_target_kb.id
                else:
                    assert body.target_theme_number is not None
                    theme_row = _resolve_theme_row(conn, body.target_theme_number)
                    sub = layer_bridges.get_subscription(conn, kb.id, int(theme_row["id"]))
                    pref_kb = int(sub["preferred_kb_id"]) if sub is not None and sub.get("preferred_kb_id") is not None else None
                    res = layer_bridges.resolve_theme_canonical(conn, int(theme_row["id"]), preferred_kb_id=pref_kb)
                    if res.resolved_theme_id is None or res.theme_state != "active":
                        raise V1Error(422, "theme_not_active", "Target theme is not active")
                    if res.canonical_kb_id is None:
                        raise V1Error(422, "bridge_target_not_found", "Target theme has no active canonical shared KB")
                    resolved_theme_id = res.resolved_theme_id
                    target_kb_id = res.canonical_kb_id
                    target_theme_wv = _worldview_or_none(res.theme_knowledge_type)

                target_ent = _find_visible_target_entity(
                    conn,
                    target_kb_id=target_kb_id,
                    target_entity_id=body.target_entity_id,
                    target_name=body.target_name,
                )
                if target_ent is None:
                    raise V1Error(422, "bridge_target_not_found", "Target entity was not found in the resolved target KB")

                if body.scope != "theme":
                    # The source worldview of a bridge is the effective worldview of its source entity, not of a document (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 12). A not-judged source entity or personal target entity refuses the bridge (rule U10). ``upsert_bridge`` checks the same rules when it writes.
                    src_wv = layer_bridges.require_source_entity_worldview(conn, kb.id, src_ent.id)
                    target_wv = target_theme_wv if target_theme_wv is not None else layer_bridges.require_direct_target_worldview(conn, target_kb_id, target_ent["id"])
                    check_bridge_worldview(src_wv, target_wv, body.bridge_kind)

                if not layer_lexicon.is_bridge_class_compatible(src_ent.type, target_ent["type"], body.bridge_kind):
                    raise V1Error(
                        422,
                        "bridge_homonym_disjoint_blocked",
                        f"Entity types {src_ent.type!r} and {target_ent['type']!r} are incompatible for cross-layer bridging (CB7)",
                        details={"source_type": src_ent.type, "target_type": target_ent["type"]},
                    )

                if body.scope == "theme":
                    if kb.is_personal:
                        raise V1Error(422, "theme_scope_shared_only", "Theme-shared bridges require a shared knowledge base")
                    active_theme_ids = themes_store.themes_of_kb(conn, kb.id)
                    if not active_theme_ids:
                        raise V1Error(422, "kb_not_in_active_theme", "Knowledge base does not belong to an active theme")
                    source_theme_id = int(active_theme_ids[0])
                    created_tbr = layer_bridges.upsert_theme_bridge(
                        conn,
                        source_theme_id=source_theme_id,
                        source_norm_name=src_ent.norm_name or normalize_name(src_ent.name) or src_ent.name,
                        source_entity_type=src_ent.type,
                        target_theme_id=resolved_theme_id,
                        target_kb_id=direct_kb_id,
                        resolved_target_kb_id=target_kb_id,
                        resolved_target_entity_id=target_ent["id"],
                        target_norm_name=target_ent["norm_name"],
                        target_entity_type=target_ent["type"],
                        bridge_kind=body.bridge_kind,
                        origin="manual",
                        status=body.status,
                        confidence=float(body.confidence),
                        rationale=body.rationale.strip(),
                    )
                    conn.commit()
                    tgt_kb_meta = _kb_meta(conn, target_kb_id, {})
                    tgt_theme_meta = themes_store.get_theme(conn, resolved_theme_id) if resolved_theme_id is not None else None
                    t_num = ids.format_public_id(int(tgt_theme_meta["number"])) if tgt_theme_meta is not None and tgt_theme_meta.get("number") is not None else None
                    # A theme bridge has no source entity: its source worldview is the knowledge type of the source theme, and its target is a theme or a shared knowledge base (``upsert_theme_bridge``).
                    src_theme_meta = themes_store.get_theme(conn, source_theme_id)
                    theme_src_wv = _worldview_or_none(src_theme_meta["knowledge_type"]) if src_theme_meta is not None else None
                    theme_tgt_wv = target_theme_wv if target_theme_wv is not None else layer_bridges.layer_kb_worldview(conn, target_kb_id)
                    bridge_item = CrossLayerBridgeItem(
                        id=str(created_tbr["id"]),
                        source_entity_id=src_ent.id,
                        source_entity_name=src_ent.name,
                        source_entity_type=src_ent.type,
                        source_document_id=body.source_document_id,
                        source_worldview=theme_src_wv,
                        target_kind="theme" if resolved_theme_id is not None else "kb",
                        target_theme_number=t_num,
                        target_theme_label=str(tgt_theme_meta["label"] or "") if tgt_theme_meta is not None else "",
                        target_kb_number=tgt_kb_meta["number"] if tgt_kb_meta is not None else None,
                        target_kb_label=tgt_kb_meta["label"] if tgt_kb_meta is not None else "",
                        target_worldview=theme_tgt_wv,
                        canonical_kb_number=tgt_kb_meta["number"] if tgt_kb_meta is not None else None,
                        canonical_kb_label=tgt_kb_meta["label"] if tgt_kb_meta is not None else "",
                        target_entity_id=target_ent["id"],
                        target_name=target_ent["name"],
                        target_norm_name=target_ent["norm_name"],
                        target_entity_type=target_ent["type"],
                        target_summary="",
                        bridge_kind=body.bridge_kind,
                        origin="manual",
                        status=body.status,
                        confidence=float(created_tbr["confidence"]),
                        rationale=str(created_tbr.get("rationale") or ""),
                        created_at=float(created_tbr["created_at"]),
                        updated_at=float(created_tbr["updated_at"]),
                    )
                    return BridgeDetailResponse(kb_number=kb_number_str(kb), bridge=bridge_item)

                created = layer_bridges.upsert_bridge(
                    conn,
                    source_kb_id=kb.id,
                    source_entity_id=src_ent.id,
                    source_document_id=body.source_document_id,
                    target_theme_id=resolved_theme_id,
                    target_kb_id=direct_kb_id,
                    resolved_target_kb_id=target_kb_id,
                    resolved_target_entity_id=target_ent["id"],
                    target_norm_name=target_ent["norm_name"],
                    target_entity_type=target_ent["type"],
                    bridge_kind=body.bridge_kind,
                    origin="manual",
                    status=body.status,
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
                if layer_bridges.parse_virtual_bridge_id(bridge_id) is not None:
                    if not reject:
                        raise V1Error(422, "virtual_bridge_requires_reject", "Auto-projected or theme-inherited bridges must be hidden using ?reject=true")
                    rejected_row = layer_bridges.reject_virtual_bridge(conn, source_kb_id=kb.id, bridge_id=bridge_id)
                    if rejected_row is None:
                        raise not_found_error("Bridge not found")
                    conn.commit()
                    return DeleteBridgeResponse(
                        kb_number=kb_number_str(kb),
                        bridge_id=bridge_id,
                        deleted=False,
                        status="rejected",
                    )

                tbr = layer_bridges.get_theme_bridge(conn, bridge_id)
                if tbr is not None:
                    if kb.is_personal or int(tbr["source_theme_id"]) not in set(themes_store.themes_of_kb(conn, kb.id)):
                        raise not_found_error("Bridge not found")
                    if reject:
                        conn.execute("UPDATE theme_layer_bridges SET status='rejected', updated_at=? WHERE id=?", (time.time(), bridge_id))
                    else:
                        conn.execute("DELETE FROM theme_layer_bridges WHERE id=?", (bridge_id,))
                    conn.commit()
                    return DeleteBridgeResponse(
                        kb_number=kb_number_str(kb),
                        bridge_id=bridge_id,
                        deleted=not reject,
                        status="rejected" if reject else "deleted",
                    )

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
            except (layer_bridges.LayerBridgeError, BridgeWorldviewError) as exc:
                conn.rollback()
                _raise_domain_error(exc)
                raise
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
                if sug.get("target_theme_id") is None:
                    try:
                        target_kb_info = ctx.theme_mgr.get_kb(int(sug["target_kb_id"]))
                    except KnowledgeBaseNotFound as exc:
                        raise V1Error(404, "target_kb_not_found", "Target knowledge base not found") from exc
                    _enforce_direct_target_kb_access(ctx, request, target_kb_info)
                src_ent = dbm.get_entity(conn, str(sug["source_entity_id"]), kb_id=kb.id)
                if src_ent is not None and not layer_lexicon.is_bridge_class_compatible(src_ent.type, str(sug["target_entity_type"]), str(sug["proposed_bridge_kind"])):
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
