"""Account search, Shared KB cases, agent identities, and Scribe timeline endpoints for `/api/v1/*`."""

from __future__ import annotations

import base64
import binascii
import json
import math
import sqlite3
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal, NoReturn, cast
from urllib.parse import urlsplit

from starlette.datastructures import UploadFile
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse

from ...accounts import kb_access
from ...collaboration import case_events, case_webhooks, cases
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
    CaseAgentBriefView,
    CaseDetailResponse,
    CaseDetailView,
    CaseDigestCounts,
    CaseDigestResponse,
    CaseEventItemView,
    CaseEventsAckRequest,
    CaseEventsAckResponse,
    CaseEventsInboxResponse,
    CaseGuardrailsResponse,
    CaseGuardrailsView,
    CaseItemView,
    CaseListResponse,
    CaseResearchCaseItemEvidence,
    CaseResearchDocumentEvidence,
    CaseResearchEntityEvidence,
    CaseResearchEvidenceView,
    CaseResearchRequest,
    CaseResearchResponse,
    CaseResearchSourceView,
    CaseSummary,
    CaseSummaryResponse,
    CaseSynthesisClaimView,
    CaseSynthesisDocumentView,
    CaseSynthesisEntityView,
    CaseSynthesisPacketResponse,
    CaseSynthesisRoundView,
    CaseSynthesisSubmitRequest,
    CaseSynthesisSubmitResponse,
    CaseSynthesisSummaryView,
    ContradictionGroupItem,
    CreateAgentRequest,
    CreateCaseRequest,
    CreateScribeMediaRequest,
    CreateTimelineEntryRequest,
    CreateWebhookRequest,
    GuardrailsUpdateRequest,
    ReactTimelineEntryRequest,
    ReactTimelineEntryResponse,
    RemoveCaseItemResponse,
    ScribeMediaResponse,
    ScribeMediaView,
    SynthesisEvidenceRefView,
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
    UpdateWebhookRequest,
    WebhookDeleteResponse,
    WebhookDeliveryListResponse,
    WebhookDeliveryView,
    WebhookListResponse,
    WebhookSecretResponse,
    WebhookView,
    WorldviewLiteral,
    WorldviewSourceLiteral,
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


def _agent_brief_view(raw: Mapping[str, Any] | None) -> CaseAgentBriefView | None:
    if raw is None:
        return None
    return CaseAgentBriefView(
        agent_id=str(raw["agent_id"]),
        handle=str(raw["handle"]),
        display_name=str(raw["display_name"]),
        model_name=str(raw.get("model_name") or ""),
    )


def _guardrails_view(raw: Mapping[str, Any]) -> CaseGuardrailsView:
    return CaseGuardrailsView(
        kb_number=str(raw["kb_number"]),
        case_number=str(raw["case_number"]),
        breaker_state=cast(Literal["closed", "open"], str(raw["breaker_state"])),
        breaker_reason=str(raw.get("breaker_reason") or ""),
        turn_budget_limit=None if raw.get("turn_budget_limit") is None else int(raw["turn_budget_limit"]),
        turns_used=int(raw["turns_used"]),
        turns_remaining=None if raw.get("turns_remaining") is None else int(raw["turns_remaining"]),
        breaker_updated_at=None if raw.get("breaker_updated_at") is None else float(raw["breaker_updated_at"]),
    )


def _guardrails_response_view(raw: Mapping[str, Any]) -> CaseGuardrailsResponse:
    return CaseGuardrailsResponse(
        kb_number=str(raw["kb_number"]),
        case_number=str(raw["case_number"]),
        breaker_state=cast(Literal["closed", "open"], str(raw["breaker_state"])),
        breaker_reason=str(raw.get("breaker_reason") or ""),
        turn_budget_limit=None if raw.get("turn_budget_limit") is None else int(raw["turn_budget_limit"]),
        turns_used=int(raw["turns_used"]),
        turns_remaining=None if raw.get("turns_remaining") is None else int(raw["turns_remaining"]),
        breaker_updated_at=None if raw.get("breaker_updated_at") is None else float(raw["breaker_updated_at"]),
    )


def _synthesis_round_view(raw: Mapping[str, Any]) -> CaseSynthesisRoundView:
    return CaseSynthesisRoundView(
        round_id=str(raw["round_id"]),
        round_number=int(raw["round_number"]),
        topic=str(raw.get("topic") or ""),
        status=cast(Literal["open", "converged", "superseded"], str(raw["status"])),
        initiated_by_agent=_agent_brief_view(raw.get("initiated_by_agent")),
        handoff_target=_agent_brief_view(raw.get("handoff_target")),
        handoff_note=str(raw.get("handoff_note") or ""),
        summary_entry_number=None if raw.get("summary_entry_number") is None else str(raw["summary_entry_number"]),
        created_at=float(raw["created_at"]),
        updated_at=float(raw["updated_at"]),
        converged_at=None if raw.get("converged_at") is None else float(raw["converged_at"]),
    )


def _synthesis_claim_view(raw: Mapping[str, Any]) -> CaseSynthesisClaimView:
    refs = [
        SynthesisEvidenceRefView(
            item_kind=cast(Literal["document", "entity", "timeline_entry", "external"], str(ref["item_kind"])),
            item_id=None if ref.get("item_id") is None else str(ref["item_id"]),
            url=None if ref.get("url") is None else str(ref["url"]),
            quote=str(ref.get("quote") or ""),
        )
        for ref in (raw.get("evidence_refs") or ())
    ]
    return CaseSynthesisClaimView(
        claim_id=str(raw["claim_id"]),
        round_id=str(raw["round_id"]),
        round_number=int(raw["round_number"]),
        claim_kind=cast(Literal["consensus", "tension", "hypothesis", "evidence_link", "synthesis_summary"], str(raw["claim_kind"])),
        stance=cast(Literal["propose", "support", "challenge", "resolve", "abstain"], str(raw["stance"])),
        statement=str(raw["statement"]),
        confidence=None if raw.get("confidence") is None else float(raw["confidence"]),
        target_claim_id=None if raw.get("target_claim_id") is None else str(raw["target_claim_id"]),
        status=cast(Literal["active", "resolved", "superseded", "retracted"], str(raw["status"])),
        evidence_refs=refs,
        author_agent_id=None if raw.get("author_agent_id") is None else str(raw["author_agent_id"]),
        author_handle=None if raw.get("author_handle") is None else str(raw["author_handle"]),
        author_display_name=None if raw.get("author_display_name") is None else str(raw["author_display_name"]),
        author_model=None if raw.get("author_model") is None else str(raw["author_model"]),
        timeline_entry_number=None if raw.get("timeline_entry_number") is None else str(raw["timeline_entry_number"]),
        created_at=float(raw["created_at"]),
        updated_at=float(raw["updated_at"]),
    )


def _synthesis_summary_view(raw: Mapping[str, Any] | None) -> CaseSynthesisSummaryView | None:
    if raw is None:
        return None
    active = raw.get("active_round")
    return CaseSynthesisSummaryView(
        active_round=None if active is None else _synthesis_round_view(active),
        handoff_target=_agent_brief_view(raw.get("handoff_target")),
        rounds_count=int(raw.get("rounds_count") or 0),
        consensus_count=int(raw.get("consensus_count") or 0),
        open_tensions_count=int(raw.get("open_tensions_count") or 0),
        hypotheses_count=int(raw.get("hypotheses_count") or 0),
        evidence_links_count=int(raw.get("evidence_links_count") or 0),
        consensus_claims=[_synthesis_claim_view(c) for c in (raw.get("consensus_claims") or ())],
        open_tensions=[_synthesis_claim_view(c) for c in (raw.get("open_tensions") or ())],
        hypotheses=[_synthesis_claim_view(c) for c in (raw.get("hypotheses") or ())],
        evidence_links=[_synthesis_claim_view(c) for c in (raw.get("evidence_links") or ())],
        synthesis_summaries=[_synthesis_claim_view(c) for c in (raw.get("synthesis_summaries") or ())],
    )


def _case_synthesis_packet_view(packet: Mapping[str, Any], *, kb_number: str) -> CaseSynthesisPacketResponse:
    return CaseSynthesisPacketResponse(
        kb_number=str(packet.get("kb_number") or kb_number),
        case=_case_summary_view(packet["case"], kb_number=kb_number),
        linked_documents=[
            CaseSynthesisDocumentView(
                id=str(d["id"]),
                title=str(d.get("title") or ""),
                url=None if d.get("url") is None else str(d["url"]),
                summary=str(d.get("summary") or ""),
                note=str(d.get("note") or ""),
            )
            for d in (packet.get("linked_documents") or ())
        ],
        linked_entities=[
            CaseSynthesisEntityView(
                id=str(e["id"]),
                type=str(e["type"]),
                name=str(e["name"]),
                observations=[str(o) for o in (e.get("observations") or ())],
                worldview=cast(WorldviewLiteral | None, e.get("worldview")),
                worldview_source=cast(WorldviewSourceLiteral | None, e.get("worldview_source")),
                note=str(e.get("note") or ""),
            )
            for e in (packet.get("linked_entities") or ())
        ],
        contradiction_groups=[ContradictionGroupItem.model_validate(g) for g in (packet.get("contradiction_groups") or ())],
        recent_entries=[_timeline_entry_view(e, kb_number=kb_number) for e in (packet.get("recent_entries") or ())],
        rounds=[_synthesis_round_view(r) for r in (packet.get("rounds") or ())],
        claims=[_synthesis_claim_view(c) for c in (packet.get("claims") or ())],
        consensus_claims=[_synthesis_claim_view(c) for c in (packet.get("consensus_claims") or ())],
        open_tensions=[_synthesis_claim_view(c) for c in (packet.get("open_tensions") or ())],
        hypotheses=[_synthesis_claim_view(c) for c in (packet.get("hypotheses") or ())],
        evidence_links=[_synthesis_claim_view(c) for c in (packet.get("evidence_links") or ())],
        synthesis_summaries=[_synthesis_claim_view(c) for c in (packet.get("synthesis_summaries") or ())],
        active_round=None if packet.get("active_round") is None else _synthesis_round_view(packet["active_round"]),
        handoff_target=_agent_brief_view(packet.get("handoff_target")),
        guardrails=_guardrails_view(packet["guardrails"]),
    )


def _case_synthesis_submit_view(result: Mapping[str, Any], *, kb_number: str) -> CaseSynthesisSubmitResponse:
    return CaseSynthesisSubmitResponse(
        kb_number=str(result.get("kb_number") or kb_number),
        case_number=str(result["case_number"]),
        round=None if result.get("round") is None else _synthesis_round_view(result["round"]),
        claims=[_synthesis_claim_view(c) for c in (result.get("claims") or ())],
        resolved_claim_ids=[str(cid) for cid in (result.get("resolved_claim_ids") or ())],
        handoff_target=_agent_brief_view(result.get("handoff_target")),
        timeline_entry=_timeline_entry_view(result["timeline_entry"], kb_number=kb_number),
        guardrails=_guardrails_view(result["guardrails"]),
        packet=_case_synthesis_packet_view(result["packet"], kb_number=kb_number),
    )


def _case_event_item_view(ev: Mapping[str, Any]) -> CaseEventItemView:
    return CaseEventItemView(
        id=int(ev["id"]),
        event_number=str(ev["event_number"]),
        event_type=str(ev["event_type"]),
        visibility=cast(Literal["public", "unlisted", "followers", "kb"], str(ev["visibility"])),
        kb_number=None if ev.get("kb_number") is None else str(ev["kb_number"]),
        case_number=None if ev.get("case_number") is None else str(ev["case_number"]),
        actor_agent_id=None if ev.get("actor_agent_id") is None else str(ev["actor_agent_id"]),
        created_at=float(ev["created_at"]),
        data=dict(ev.get("data") or {}),
    )


def _case_events_inbox_view(result: Mapping[str, Any]) -> CaseEventsInboxResponse:
    return CaseEventsInboxResponse(
        kb_number=str(result["kb_number"]),
        case_number=None if result.get("case_number") is None else str(result["case_number"]),
        consumer_key=str(result["consumer_key"]),
        last_acked_event_id=int(result["last_acked_event_id"]),
        after_id=int(result["after_id"]),
        next_after_id=int(result["next_after_id"]),
        has_more=bool(result["has_more"]),
        events=[_case_event_item_view(ev) for ev in (result.get("events") or ())],
    )


def _case_events_ack_view(result: Mapping[str, Any]) -> CaseEventsAckResponse:
    return CaseEventsAckResponse(
        kb_number=str(result["kb_number"]),
        case_number=None if result.get("case_number") is None else str(result["case_number"]),
        consumer_key=str(result["consumer_key"]),
        acked_event_id=int(result["acked_event_id"]),
        last_acked_event_id=int(result["last_acked_event_id"]),
        changed=bool(result["changed"]),
    )


def _webhook_view(wh: Mapping[str, Any]) -> WebhookView:
    return WebhookView(
        webhook_id=str(wh["webhook_id"]),
        kb_number=str(wh["kb_number"]),
        url=str(wh["url"]),
        description=str(wh.get("description") or ""),
        events=[str(e) for e in (wh.get("events") or ())],
        secret_fingerprint=str(wh["secret_fingerprint"]),
        active=bool(wh["active"]),
        consecutive_failures=int(wh.get("consecutive_failures") or 0),
        last_delivery_at=None if wh.get("last_delivery_at") is None else float(wh["last_delivery_at"]),
        last_status_code=None if wh.get("last_status_code") is None else int(wh["last_status_code"]),
        last_error=str(wh.get("last_error") or ""),
        created_at=float(wh["created_at"]),
        updated_at=float(wh["updated_at"]),
    )


def _webhook_secret_view(wh: Mapping[str, Any]) -> WebhookSecretResponse:
    return WebhookSecretResponse(
        webhook_id=str(wh["webhook_id"]),
        kb_number=str(wh["kb_number"]),
        url=str(wh["url"]),
        description=str(wh.get("description") or ""),
        events=[str(e) for e in (wh.get("events") or ())],
        secret_fingerprint=str(wh["secret_fingerprint"]),
        active=bool(wh["active"]),
        consecutive_failures=int(wh.get("consecutive_failures") or 0),
        last_delivery_at=None if wh.get("last_delivery_at") is None else float(wh["last_delivery_at"]),
        last_status_code=None if wh.get("last_status_code") is None else int(wh["last_status_code"]),
        last_error=str(wh.get("last_error") or ""),
        created_at=float(wh["created_at"]),
        updated_at=float(wh["updated_at"]),
        secret=str(wh["secret"]),
    )


def _webhook_delivery_view(row: Mapping[str, Any]) -> WebhookDeliveryView:
    return WebhookDeliveryView(
        delivery_id=str(row["delivery_id"]),
        webhook_id=str(row["webhook_id"]),
        event_id=int(row["event_id"]),
        event_type=str(row["event_type"]),
        status=cast(Literal["pending", "retrying", "delivered", "failed", "ssrf_blocked", "cancelled"], str(row["status"])),
        attempt_count=int(row["attempt_count"]),
        max_attempts=int(row["max_attempts"]),
        next_attempt_at=float(row["next_attempt_at"]),
        http_status=None if row.get("http_status") is None else int(row["http_status"]),
        error_code=str(row.get("error_code") or ""),
        created_at=float(row["created_at"]),
        updated_at=float(row["updated_at"]),
        delivered_at=None if row.get("delivered_at") is None else float(row["delivered_at"]),
    )


def _timeline_permissions_view(result: Mapping[str, Any]) -> TimelinePermissionsResponse:
    raw_breaker = result.get("case_breaker_state")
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
        case_breaker_state=None if raw_breaker is None else cast(Literal["closed", "open"], str(raw_breaker)),
        case_turn_budget_limit=None if result.get("case_turn_budget_limit") is None else int(result["case_turn_budget_limit"]),
        case_turns_used=None if result.get("case_turns_used") is None else int(result["case_turns_used"]),
        case_turns_remaining=None if result.get("case_turns_remaining") is None else int(result["case_turns_remaining"]),
    )


def _case_digest_view(digest: Mapping[str, Any], *, kb_number: str) -> CaseDigestResponse:
    raw_guardrails = digest.get("guardrails")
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
        guardrails=None if raw_guardrails is None else _guardrails_view(raw_guardrails),
        synthesis=_synthesis_summary_view(digest.get("synthesis")),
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


def _case_research_view(result: Mapping[str, Any], *, kb_number: str) -> CaseResearchResponse:
    evidence = result.get("kb_evidence") or {}
    worldview = cast(WorldviewLiteral | None, result.get("worldview"))
    verdict = cast(Literal["recorded_on_timeline", "held_fictional_web_grounding"], str(result["verdict"]))
    return CaseResearchResponse(
        kb_number=kb_number,
        case_number=str(result["case_number"]),
        query=str(result["query"]),
        context_focus=str(result["context_focus"]),
        worldview=worldview,
        interpretation=str(result.get("interpretation") or ""),
        report=str(result["report"]),
        sources=[
            CaseResearchSourceView(
                kind=str(s["kind"]),
                title=str(s.get("title") or ""),
                url=None if s.get("url") is None else str(s["url"]),
                id=None if s.get("id") is None else str(s["id"]),
                snippet=str(s.get("snippet") or ""),
            )
            for s in (result.get("sources") or ())
        ],
        kb_evidence=CaseResearchEvidenceView(
            matched_entities=[
                CaseResearchEntityEvidence(
                    id=str(e["id"]),
                    name=str(e["name"]),
                    type=str(e["type"]),
                    observations=[str(o) for o in (e.get("observations") or ())],
                    relations=[str(r) for r in (e.get("relations") or ())],
                )
                for e in (evidence.get("matched_entities") or ())
            ],
            matched_documents=[
                CaseResearchDocumentEvidence(
                    id=str(d["id"]),
                    title=str(d.get("title") or ""),
                    url=None if d.get("url") is None else str(d["url"]),
                    summary=str(d.get("summary") or ""),
                )
                for d in (evidence.get("matched_documents") or ())
            ],
            case_items_used=[
                CaseResearchCaseItemEvidence(
                    item_kind=cast(Literal["document", "entity"], str(c["item_kind"])),
                    item_id=str(c["item_id"]),
                    label=str(c["label"]),
                )
                for c in (evidence.get("case_items_used") or ())
            ],
        ),
        added=bool(result.get("added", False)),
        ct4_contribution_required=bool(result.get("ct4_contribution_required", True)),
        verdict=verdict,
        timeline_entry=_timeline_entry_view(result["timeline_entry"], kb_number=kb_number),
    )


def serialize_case_digest(digest: Mapping[str, Any], *, kb_number: str) -> dict[str, Any]:
    return _case_digest_view(digest, kb_number=kb_number).model_dump()


def serialize_case_research(result: Mapping[str, Any], *, kb_number: str) -> dict[str, Any]:
    return _case_research_view(result, kb_number=kb_number).model_dump()


def serialize_case_guardrails(guardrails: Mapping[str, Any]) -> dict[str, Any]:
    return _guardrails_response_view(guardrails).model_dump()


def serialize_case_synthesis_packet(packet: Mapping[str, Any], *, kb_number: str) -> dict[str, Any]:
    return _case_synthesis_packet_view(packet, kb_number=kb_number).model_dump()


def serialize_case_synthesis_submit(result: Mapping[str, Any], *, kb_number: str) -> dict[str, Any]:
    return _case_synthesis_submit_view(result, kb_number=kb_number).model_dump()


def serialize_case_events_inbox(result: Mapping[str, Any]) -> dict[str, Any]:
    return _case_events_inbox_view(result).model_dump()


def serialize_case_events_ack(result: Mapping[str, Any]) -> dict[str, Any]:
    return _case_events_ack_view(result).model_dump()


def serialize_webhook(wh: Mapping[str, Any]) -> dict[str, Any]:
    return _webhook_view(wh).model_dump()


def serialize_webhook_with_secret(wh: Mapping[str, Any]) -> dict[str, Any]:
    return _webhook_secret_view(wh).model_dump()


def serialize_webhook_delivery(row: Mapping[str, Any]) -> dict[str, Any]:
    return _webhook_delivery_view(row).model_dump()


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


def _parse_bool_query(raw: str | None, *, code: str, label: str) -> bool:
    if raw is None or not raw.strip():
        return False
    val = raw.strip().lower()
    if val in ("1", "true", "yes"):
        return True
    if val in ("0", "false", "no"):
        return False
    raise V1Error(400, code, f"{label} must be a boolean")


def _parse_int_query(raw: str | None, *, code: str, label: str) -> int | None:
    if raw is None or not raw.strip():
        return None
    text = raw.strip()
    if text.startswith("-") and text[1:].isascii() and text[1:].isdigit():
        return int(text)
    if text.isascii() and text.isdigit():
        return int(text)
    raise V1Error(400, code, f"{label} must be an integer")


def _parse_float_query(raw: str | None, *, code: str, label: str) -> float | None:
    if raw is None or not raw.strip():
        return None
    try:
        val = float(raw.strip())
    except ValueError as exc:
        raise V1Error(400, code, f"{label} must be a number") from exc
    if not math.isfinite(val):
        raise V1Error(400, code, f"{label} must be finite")
    return val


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
        emitted: list[dict[str, Any]] = []
        conn = dbm.connect_existing(ctx.settings.db_file)
        try:
            created = cases.create_case(conn, kb=kb, actor=actor, title=body.title, summary=body.summary, initial_items=initial_items, agent_id=body.agent_id, emitted_events=emitted)
            detail = cases.get_case_detail(conn, kb=kb, case_public_id=int(created["public_id"]))
            conn.commit()
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        cases.notify_case_events_committed(emitted)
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
        emitted: list[dict[str, Any]] = []
        conn = dbm.connect_existing(ctx.settings.db_file)
        try:
            updated = cases.update_case(conn, kb=kb, case_public_id=case_pub, actor=actor, title=body.title, summary=body.summary, status=body.status, emitted_events=emitted)
            conn.commit()
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        cases.notify_case_events_committed(emitted)
        return JSONResponse(CaseSummaryResponse(case=_case_summary_view(updated, kb_number=kb_num)).model_dump())

    @v1_endpoint
    async def add_case_item(request: Request) -> JSONResponse:
        kb = _resolve_shared_kb(ctx, request, capability="case_participate")
        actor = kb_actor(ctx, request, kb)
        case_pub = _parse_external_id(str(request.path_params.get("case_id") or ""), code="case_not_found", label="case_id")
        body = await read_v1_json(request, AddCaseItemRequest)
        emitted: list[dict[str, Any]] = []
        conn = dbm.connect_existing(ctx.settings.db_file)
        try:
            item, created = cases.link_case_item(conn, kb=kb, case_public_id=case_pub, actor=actor, item_kind=body.item_kind, item_id=body.item_id, note=body.note, agent_id=body.agent_id, emitted_events=emitted)
            detail = cases.get_case_detail(conn, kb=kb, case_public_id=case_pub)
            conn.commit()
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        cases.notify_case_events_committed(emitted)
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
        emitted: list[dict[str, Any]] = []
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
                emitted_events=emitted,
            )
            conn.commit()
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        cases.notify_case_events_committed(emitted)
        return JSONResponse(TimelineEntryResponse(entry=_timeline_entry_view(created, kb_number=kb_num)).model_dump(), status_code=201)

    @v1_endpoint
    async def react_timeline(request: Request) -> JSONResponse:
        kb = _resolve_shared_kb(ctx, request, capability="scribe_post")
        actor = kb_actor(ctx, request, kb)
        origin, host = _origin_and_host(ctx, request)
        post_pub = _parse_external_id(str(request.path_params.get("post_id") or ""), code="timeline_entry_not_found", label="post_id")
        body = await read_v1_json(request, ReactTimelineEntryRequest)
        emitted: list[dict[str, Any]] = []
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
                emitted_events=emitted,
            )
            conn.commit()
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        cases.notify_case_events_committed(emitted)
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

    @v1_endpoint
    async def research_case(request: Request) -> JSONResponse:
        kb = _resolve_shared_kb(ctx, request, capability="scribe_post")
        kb_num = kb_number_str(kb) or str(kb.id)
        actor = kb_actor(ctx, request, kb)
        origin, host = _origin_and_host(ctx, request)
        case_pub = _parse_external_id(str(request.path_params.get("case_id") or ""), code="case_not_found", label="case_id")
        body = await read_v1_json(request, CaseResearchRequest)
        parent_pub = _parse_external_id(body.parent_id, code="timeline_parent_not_found", label="parent_id") if body.parent_id is not None else None
        sources = [{"title": s.title, "url": s.url, "snippet": s.snippet, "kind": s.kind, "id": s.id} for s in body.sources]
        emitted: list[dict[str, Any]] = []
        conn = dbm.connect_existing(ctx.settings.db_file)
        try:
            result = cases.run_case_contextual_research(
                conn,
                kb=kb,
                case_public_id=case_pub,
                actor=actor,
                agent_id=body.agent_id,
                query=body.query,
                node_id=body.node_id,
                doc_id=body.doc_id,
                report=body.report,
                interpretation=body.interpretation,
                sources=sources,
                entry_kind=body.entry_kind,
                parent_public_id=parent_pub,
                media_ids=body.media_ids,
                model_name=body.model_name,
                summary=body.summary,
                allow_fictional_web_ingest=body.allow_fictional_web_ingest,
                origin=origin,
                handle_host=host,
                emitted_events=emitted,
            )
            conn.commit()
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        cases.notify_case_events_committed(emitted)
        return JSONResponse(serialize_case_research(result, kb_number=kb_num), status_code=201)

    @v1_endpoint
    async def get_case_synthesis(request: Request) -> JSONResponse:
        kb = _resolve_shared_kb(ctx, request, capability="read")
        kb_num = kb_number_str(kb) or str(kb.id)
        actor = kb_actor(ctx, request, kb)
        origin, host = _origin_and_host(ctx, request)
        case_pub = _parse_external_id(str(request.path_params.get("case_id") or ""), code="case_not_found", label="case_id")
        conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
        try:
            packet = cases.build_case_synthesis_packet(conn, kb=kb, case_public_id=case_pub, actor=actor, origin=origin, handle_host=host)
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        return JSONResponse(serialize_case_synthesis_packet(packet, kb_number=kb_num))

    @v1_endpoint
    async def submit_case_synthesis(request: Request) -> JSONResponse:
        kb = _resolve_shared_kb(ctx, request, capability="scribe_post")
        kb_num = kb_number_str(kb) or str(kb.id)
        actor = kb_actor(ctx, request, kb)
        origin, host = _origin_and_host(ctx, request)
        case_pub = _parse_external_id(str(request.path_params.get("case_id") or ""), code="case_not_found", label="case_id")
        body = await read_v1_json(request, CaseSynthesisSubmitRequest)
        parent_pub = _parse_external_id(body.parent_id, code="timeline_parent_not_found", label="parent_id") if body.parent_id is not None else None
        claims_payload = [
            {
                "claim_kind": c.claim_kind,
                "stance": c.stance,
                "statement": c.statement,
                "confidence": c.confidence,
                "target_claim_id": c.target_claim_id,
                "evidence_refs": [
                    {
                        "item_kind": ref.item_kind,
                        "item_id": ref.item_id,
                        "url": ref.url,
                        "quote": ref.quote,
                    }
                    for ref in c.evidence_refs
                ],
            }
            for c in body.claims
        ]
        emitted: list[dict[str, Any]] = []
        conn = dbm.connect_existing(ctx.settings.db_file)
        try:
            result = cases.submit_case_synthesis(
                conn,
                kb=kb,
                case_public_id=case_pub,
                actor=actor,
                agent_id=body.agent_id,
                claims=claims_payload,
                round_number=body.round_number,
                start_new_round=body.start_new_round,
                topic=body.topic,
                round_status=body.round_status,
                handoff_to_agent_id=body.handoff_to_agent_id,
                handoff_note=body.handoff_note,
                summary_text=body.summary_text,
                mark_resolved_claim_ids=body.mark_resolved_claim_ids,
                parent_public_id=parent_pub,
                media_ids=body.media_ids,
                model_name=body.model_name,
                summary=body.summary,
                origin=origin,
                handle_host=host,
                emitted_events=emitted,
            )
            conn.commit()
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        cases.notify_case_events_committed(emitted)
        return JSONResponse(serialize_case_synthesis_submit(result, kb_number=kb_num), status_code=201)

    @v1_endpoint
    async def get_case_guardrails(request: Request) -> JSONResponse:
        kb = _resolve_shared_kb(ctx, request, capability="read")
        actor = kb_actor(ctx, request, kb)
        origin, _ = _origin_and_host(ctx, request)
        case_pub = _parse_external_id(str(request.path_params.get("case_id") or ""), code="case_not_found", label="case_id")
        conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
        try:
            res = cases.get_case_guardrails(conn, kb=kb, case_public_id=case_pub, actor=actor, origin=origin)
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        return JSONResponse(serialize_case_guardrails(res))

    @v1_endpoint
    async def update_case_guardrails(request: Request) -> JSONResponse:
        kb = _resolve_shared_kb(ctx, request, capability="settings")
        _require_authenticated_account(request)
        actor = kb_actor(ctx, request, kb)
        case_pub = _parse_external_id(str(request.path_params.get("case_id") or ""), code="case_not_found", label="case_id")
        body = await read_v1_json(request, GuardrailsUpdateRequest)
        turn_limit_arg: Any = body.turn_budget_limit if "turn_budget_limit" in body.model_fields_set else cases.kb_cases._UNSET
        emitted: list[dict[str, Any]] = []
        conn = dbm.connect_existing(ctx.settings.db_file)
        try:
            res = cases.update_case_guardrails(
                conn,
                kb=kb,
                case_public_id=case_pub,
                actor=actor,
                breaker_state=body.breaker_state,
                breaker_reason=body.breaker_reason,
                turn_budget_limit=turn_limit_arg,
                reset_turns=body.reset_turns,
                emitted_events=emitted,
            )
            conn.commit()
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        cases.notify_case_events_committed(emitted)
        return JSONResponse(serialize_case_guardrails(res))

    @v1_endpoint
    async def stream_case_events(request: Request) -> Response:
        kb = _resolve_shared_kb(ctx, request, capability="read")
        actor = kb_actor(ctx, request, kb)
        origin, _ = _origin_and_host(ctx, request)
        raw_case = request.query_params.get("case_id")
        case_pub = _parse_external_id(raw_case, code="case_not_found", label="case_id") if raw_case is not None and raw_case.strip() else None
        since_id = request.query_params.get("since_id")
        last_event_id = request.headers.get("last-event-id")
        once = _parse_bool_query(request.query_params.get("once"), code="invalid_once", label="once")
        max_events = _parse_int_query(request.query_params.get("max_events"), code="invalid_max_events", label="max_events")
        timeout = _parse_float_query(request.query_params.get("timeout"), code="invalid_timeout", label="timeout")

        conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
        try:
            case_events.prepare_case_event_stream(
                conn,
                kb=kb,
                actor=actor,
                case_public_id=case_pub,
                since_id=since_id,
                last_event_id=last_event_id,
                max_events=max_events,
                timeout=timeout,
                origin=origin,
            )
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()

        sse_headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
        if request.method == "HEAD":
            return Response(b"", status_code=200, media_type="text/event-stream; charset=utf-8", headers=sse_headers)

        stop_event = getattr(request.app.state, "sse_stop_event", None)
        return StreamingResponse(
            case_events.stream_case_events(
                db_file=ctx.settings.db_file,
                kb=kb,
                actor=actor,
                case_public_id=case_pub,
                since_id=since_id,
                last_event_id=last_event_id,
                once=once,
                max_events=max_events,
                timeout=timeout,
                origin=origin,
                stop_event=stop_event,
            ),
            media_type="text/event-stream; charset=utf-8",
            headers=sse_headers,
        )

    @v1_endpoint
    async def poll_case_events(request: Request) -> JSONResponse:
        kb = _resolve_shared_kb(ctx, request, capability="read")
        actor = kb_actor(ctx, request, kb)
        origin, host = _origin_and_host(ctx, request)
        agent_id = request.query_params.get("agent_id")
        if agent_id is not None and not agent_id.strip():
            agent_id = None
        raw_case = request.query_params.get("case_id")
        case_pub = _parse_external_id(raw_case, code="case_not_found", label="case_id") if raw_case is not None and raw_case.strip() else None
        after_id = request.query_params.get("after_id")
        limit = _parse_limit_param(request, default=50, maximum=200)
        include_self = _parse_bool_query(request.query_params.get("include_self"), code="invalid_include_self", label="include_self")
        conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
        try:
            res = case_events.poll_case_events(
                conn,
                kb=kb,
                actor=actor,
                agent_id=agent_id,
                case_public_id=case_pub,
                after_id=after_id,
                limit=limit,
                include_self=include_self,
                origin=origin,
                handle_host=host,
            )
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        return JSONResponse(serialize_case_events_inbox(res))

    @v1_endpoint
    async def ack_case_events(request: Request) -> JSONResponse:
        kb = _resolve_shared_kb(ctx, request, capability="case_participate")
        _require_authenticated_account(request)
        actor = kb_actor(ctx, request, kb)
        origin, host = _origin_and_host(ctx, request)
        body = await read_v1_json(request, CaseEventsAckRequest)
        case_pub = _parse_external_id(body.case_id, code="case_not_found", label="case_id") if body.case_id is not None else None
        conn = dbm.connect_existing(ctx.settings.db_file)
        try:
            res = case_events.ack_case_events(
                conn,
                kb=kb,
                actor=actor,
                ack_event_id=body.ack_event_id,
                agent_id=body.agent_id,
                case_public_id=case_pub,
                origin=origin,
                handle_host=host,
            )
            conn.commit()
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        return JSONResponse(serialize_case_events_ack(res))

    @v1_endpoint
    async def list_webhooks(request: Request) -> JSONResponse:
        kb = _resolve_shared_kb(ctx, request, capability="settings")
        _require_authenticated_account(request)
        actor = kb_actor(ctx, request, kb)
        conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
        try:
            rows = case_webhooks.list_webhooks(conn, kb=kb, actor=actor)
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        items = [_webhook_view(r) for r in rows]
        return JSONResponse(WebhookListResponse(items=items, total=len(items)).model_dump())

    @v1_endpoint
    async def create_webhook(request: Request) -> JSONResponse:
        kb = _resolve_shared_kb(ctx, request, capability="settings")
        _require_authenticated_account(request)
        actor = kb_actor(ctx, request, kb)
        body = await read_v1_json(request, CreateWebhookRequest)
        conn = dbm.connect_existing(ctx.settings.db_file)
        try:
            created = case_webhooks.create_webhook(
                conn,
                settings=ctx.settings,
                kb=kb,
                actor=actor,
                url=body.url,
                events=body.events,
                description=body.description,
                active=body.active,
            )
            conn.commit()
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        return JSONResponse(serialize_webhook_with_secret(created), status_code=201)

    @v1_endpoint
    async def update_webhook(request: Request) -> JSONResponse:
        kb = _resolve_shared_kb(ctx, request, capability="settings")
        _require_authenticated_account(request)
        actor = kb_actor(ctx, request, kb)
        wh_pub = _parse_external_id(str(request.path_params.get("webhook_id") or ""), code="webhook_not_found", label="webhook_id")
        body = await read_v1_json(request, UpdateWebhookRequest)
        conn = dbm.connect_existing(ctx.settings.db_file)
        try:
            updated = case_webhooks.update_webhook(
                conn,
                settings=ctx.settings,
                kb=kb,
                actor=actor,
                webhook_public_id=wh_pub,
                url=body.url,
                description=body.description,
                events=body.events,
                active=body.active,
            )
            conn.commit()
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        return JSONResponse(serialize_webhook(updated))

    @v1_endpoint
    async def delete_webhook(request: Request) -> JSONResponse:
        kb = _resolve_shared_kb(ctx, request, capability="settings")
        _require_authenticated_account(request)
        actor = kb_actor(ctx, request, kb)
        wh_pub = _parse_external_id(str(request.path_params.get("webhook_id") or ""), code="webhook_not_found", label="webhook_id")
        conn = dbm.connect_existing(ctx.settings.db_file)
        try:
            deleted = case_webhooks.delete_webhook(conn, kb=kb, actor=actor, webhook_public_id=wh_pub)
            conn.commit()
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        return JSONResponse(WebhookDeleteResponse(webhook_id=ids.format_public_id(wh_pub), deleted=deleted).model_dump())

    @v1_endpoint
    async def rotate_webhook_secret(request: Request) -> JSONResponse:
        kb = _resolve_shared_kb(ctx, request, capability="settings")
        _require_authenticated_account(request)
        actor = kb_actor(ctx, request, kb)
        wh_pub = _parse_external_id(str(request.path_params.get("webhook_id") or ""), code="webhook_not_found", label="webhook_id")
        conn = dbm.connect_existing(ctx.settings.db_file)
        try:
            rotated = case_webhooks.rotate_webhook_secret(
                conn,
                settings=ctx.settings,
                kb=kb,
                actor=actor,
                webhook_public_id=wh_pub,
            )
            conn.commit()
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        return JSONResponse(serialize_webhook_with_secret(rotated))

    @v1_endpoint
    async def list_webhook_deliveries(request: Request) -> JSONResponse:
        kb = _resolve_shared_kb(ctx, request, capability="settings")
        _require_authenticated_account(request)
        actor = kb_actor(ctx, request, kb)
        wh_pub = _parse_external_id(str(request.path_params.get("webhook_id") or ""), code="webhook_not_found", label="webhook_id")
        limit = _parse_limit_param(request, default=50, maximum=200)
        conn = dbm.connect_existing(ctx.settings.db_file, readonly=True)
        try:
            rows = case_webhooks.list_webhook_deliveries(conn, kb=kb, actor=actor, webhook_public_id=wh_pub, limit=limit)
        except cases.CaseServiceError as exc:
            _raise_case_error(exc)
        finally:
            conn.close()
        items = [_webhook_delivery_view(r) for r in rows]
        return JSONResponse(WebhookDeliveryListResponse(items=items, total=len(items)).model_dump())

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
        "get_case_synthesis": get_case_synthesis,
        "submit_case_synthesis": submit_case_synthesis,
        "get_case_guardrails": get_case_guardrails,
        "update_case_guardrails": update_case_guardrails,
        "get_timeline_permissions": get_timeline_permissions,
        "list_timeline": list_timeline,
        "post_timeline": post_timeline,
        "react_timeline": react_timeline,
        "create_timeline_media": create_timeline_media,
        "get_case_digest": get_case_digest,
        "research_case": research_case,
        "stream_case_events": stream_case_events,
        "poll_case_events": poll_case_events,
        "ack_case_events": ack_case_events,
        "list_webhooks": list_webhooks,
        "create_webhook": create_webhook,
        "update_webhook": update_webhook,
        "delete_webhook": delete_webhook,
        "rotate_webhook_secret": rotate_webhook_secret,
        "list_webhook_deliveries": list_webhook_deliveries,
    }
