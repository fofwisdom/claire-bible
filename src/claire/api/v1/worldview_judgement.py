"""`/api/v1/kbs/personal/.../worldview-judgement`: the worldview judgement of documents of the caller's personal knowledge base that are not judged (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 14).

The judgement asks the server provider of the account (the API path), thus an agent client gets 403 ``agent_client_provider_refused``: an agent client judges a document by a regeneration. The server never starts a judgement by itself; these routes are the action of the owner.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict
from starlette.requests import Request
from starlette.responses import JSONResponse

from ...ingest import worldview_judgement as wj
from ._context import V1Context, kb_number_str, refuse_server_api_for_agent_client, resolve_personal_kb_context
from .errors import V1Error, not_found_error, v1_endpoint

JudgementStatus = Literal["judged", "partly_judged", "already_judged", "graph_updated", "not_extracted", "extraction_unreadable", "changed", "failed"]


class _SealedModel(BaseModel):
    """Base response model with strict typing and no unknown fields (PRINCIPLES C4)."""

    model_config = ConfigDict(extra="forbid", strict=True)


class WorldviewJudgementDocumentResult(_SealedModel):
    """The judgement of one document. The unit lists name units as `entities[<index>]` or `relations[<index>]` (the index in the stored extraction), with a reason."""

    document_id: str
    status: JudgementStatus
    based_on_extraction_id: int | None
    extraction_id: int | None
    provider: str | None
    model: str | None
    entities_judged: int
    relations_judged: int
    fictional_statements: int
    entities_written: int
    evidence_rows_written: int
    not_judged: list[str]
    unmapped: list[str]
    conflicts: list[str]
    mixed_entity_ids: list[str]
    bridges_rejected: int
    bridges_unjudged: int
    error: str | None


class WorldviewJudgementResponse(_SealedModel):
    """Response of the worldview judgement routes: one item for each document, in the order of the run."""

    kb_number: str | None
    documents: list[WorldviewJudgementDocumentResult]
    counts: dict[str, int]
    cancelled: bool
    stopped_reason: str | None


def _response(kb: Any, run: dict[str, Any]) -> JSONResponse:
    body = WorldviewJudgementResponse.model_validate({"kb_number": kb_number_str(kb), "documents": run["documents"], "counts": run["counts"], "cancelled": run["cancelled"], "stopped_reason": run["stopped_reason"]})
    return JSONResponse(body.model_dump())


def build_worldview_judgement_handlers(ctx: V1Context) -> dict[str, Any]:
    """Return the Starlette handlers of the worldview judgement routes."""

    async def _run(request: Request, **kwargs: Any) -> JSONResponse:
        kb, _, kb_svc = resolve_personal_kb_context(ctx, request)
        await refuse_server_api_for_agent_client(ctx, request)
        try:
            run = await ctx.run_expensive(kb_svc.judge_worldviews, **kwargs)
        except LookupError:
            raise not_found_error("Document not found") from None
        except wj.WorldviewJudgementRefused as exc:
            raise V1Error(409, exc.code, exc.message) from exc
        return _response(kb, run)

    @v1_endpoint
    async def judge_personal_document_worldview(request: Request) -> JSONResponse:
        doc_id = str(request.path_params.get("doc_id") or "").strip()
        if not doc_id:
            raise V1Error(400, "invalid_document_id", "Document id is required")
        return await _run(request, document_ids=[doc_id])

    @v1_endpoint
    async def judge_personal_worldviews(request: Request) -> JSONResponse:
        return await _run(request, all_unjudged=True)

    return {
        "judge_personal_document_worldview": judge_personal_document_worldview,
        "judge_personal_worldviews": judge_personal_worldviews,
    }
