"""`/api/v1/kbs/{kb}/document-merges/*`: proposal review, merge list, split, and sweep endpoints (DOCUMENT_MERGE_AND_SPLIT_DESIGN.md Section 10)."""

from __future__ import annotations

import asyncio
import importlib
import sqlite3
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from starlette.requests import Request
from starlette.responses import JSONResponse

from ... import notifications
from ...core.config import ProviderUnavailableError
from ...store import db as dbm
from ...store import document_merge as dm_store
from ...store.knowledge_base import KnowledgeBaseInfo, kb_label
from ...store.public_index import SqlitePublicIndexStore
from ._context import V1Context, enforce_v1_auth_policy, kb_number_str, read_v1_json, resolve_kb
from .errors import V1Error, not_found_error, v1_endpoint

LIMIT_MAX = 200


class _SealedModel(BaseModel):
    """Base response model with strict typing and no unknown fields (PRINCIPLES C4)."""

    model_config = ConfigDict(extra="forbid", strict=True)


class _InputModel(BaseModel):
    """Base JSON request model that forbids unknown fields (PRINCIPLES C4)."""

    model_config = ConfigDict(extra="forbid", strict=True)


class DocumentMergeDocBrief(_SealedModel):
    """Summary of one document inside a merge proposal."""

    id: str
    title: str
    url: str | None = None
    source_type: str | None = None
    author: str | None = None
    published_at: str | None = None
    fetched_at: float | None = None
    raw_chars: int = 0
    content_hash: str = ""
    hidden: bool = False
    partial: bool = False


class DocumentMergeOwnVerdict(_SealedModel):
    """Latest verdict recorded by the authenticated caller on a proposal."""

    verdict: Literal["apply", "reject", "unsure"]
    note: str | None = None
    created_at: float


class DocumentMergeVerdictsSummary(_SealedModel):
    """Aggregated verdict counts and caller verdict for one proposal."""

    counts: dict[str, int]
    own: DocumentMergeOwnVerdict | None = None


class DocumentMergeProposalEffects(_SealedModel):
    """Predicted effects shown before a person submits an apply verdict (Section 11.2)."""

    leaves_lists: list[str]
    representative_document_id: str | None = None
    compiled_title: str | None = None
    federation_activity: bool = False


class DocumentMergeProposalItem(_SealedModel):
    """Detailed view of one document merge or split proposal."""

    id: int
    kb_number: str
    candidate_id: int | None = None
    kind: Literal["duplicate", "compilation", "split"]
    status: Literal["open", "applied", "rejected", "invalid", "expired"]
    member_ids: list[str]
    members: list[DocumentMergeDocBrief]
    member_content_hashes: dict[str, str]
    order: list[str] | None = None
    title: str | None = None
    merge_id: int | None = None
    judgement: dict[str, Any]
    signals: Any | None = None
    directional_relation: str | None = None
    provider: str | None = None
    model: str | None = None
    prompt_version: str | None = None
    verdicts: DocumentMergeVerdictsSummary
    effects: DocumentMergeProposalEffects | None = None
    created_at: float
    decided_at: float | None = None


class DocumentMergeProposalListResponse(_SealedModel):
    """Response for `GET /api/v1/kbs/{kb}/document-merges/proposals`."""

    kb_number: str
    proposals: list[DocumentMergeProposalItem]


class DocumentMergeVerdictRequest(_InputModel):
    """Request body for `POST /api/v1/kbs/{kb}/document-merges/proposals/{id}/verdict`. No member field is permitted."""

    verdict: Literal["apply", "reject", "unsure"]
    note: str | None = Field(default=None, max_length=500)


class DocumentMergeMemberItem(_SealedModel):
    """Member entry inside a recorded document merge."""

    document_id: str
    position: int
    content_hash_at_apply: str
    title: str | None = None
    url: str | None = None


class DocumentMergeItem(_SealedModel):
    """View of one open or split document merge."""

    id: int
    kb_number: str
    kind: Literal["duplicate", "compilation"]
    state: Literal["open", "split"]
    proposal_id: int | None = None
    representative_document_id: str | None = None
    compiled_document_id: str | None = None
    applied_at: float
    applied_by_me: bool = False
    split_at: float | None = None
    split_by_me: bool = False
    split_reason: str | None = None
    supersedes: int | None = None
    superseded_by: int | None = None
    members: list[DocumentMergeMemberItem]


class DocumentMergeListResponse(_SealedModel):
    """Response for `GET /api/v1/kbs/{kb}/document-merges`."""

    kb_number: str
    merges: list[DocumentMergeItem]


class DocumentMergeVerdictResponse(_SealedModel):
    """Response for `POST /api/v1/kbs/{kb}/document-merges/proposals/{id}/verdict`."""

    proposal: DocumentMergeProposalItem
    verdict: Literal["apply", "reject", "unsure"]
    status: str
    merge: DocumentMergeItem | None = None
    followup_candidate_id: int | None = None


class DocumentMergeSplitRequest(_InputModel):
    """Request body for `POST /api/v1/kbs/{kb}/document-merges/{id}/split`."""

    reason: str = Field(default="", max_length=500)


class DocumentMergeSplitResponse(_SealedModel):
    """Response for `POST /api/v1/kbs/{kb}/document-merges/{id}/split`."""

    merge: DocumentMergeItem
    reason_note: str | None = None


class DocumentMergeSweepRequest(_InputModel):
    """Optional request body for `POST /api/v1/kbs/{kb}/document-merges/sweep`."""

    dry_run: bool = False
    limit: int | None = Field(default=None, ge=1, le=500)


class DocumentMergeSweepResponse(_SealedModel):
    """Response for `POST /api/v1/kbs/{kb}/document-merges/sweep`."""

    kb_number: str
    dry_run: bool
    result: dict[str, Any]


def _path_int(request: Request, name: str) -> int:
    raw = str(request.path_params.get(name) or "")
    if not raw.isascii() or not raw.isdigit():
        raise not_found_error("Not found")
    return int(raw)


def _load_docs_briefs(conn: sqlite3.Connection, doc_ids: list[str]) -> dict[str, DocumentMergeDocBrief]:
    if not doc_ids:
        return {}
    ph = ",".join("?" for _ in doc_ids)
    rows = conn.execute(
        f"SELECT id, title, url, source_type, author, published_at, fetched_at, raw_text, raw_chars, content_hash, partial, hidden FROM documents WHERE id IN ({ph})",
        tuple(doc_ids),
    ).fetchall()
    out: dict[str, DocumentMergeDocBrief] = {}
    for row in rows:
        raw_chars_val = row["raw_chars"] if "raw_chars" in row.keys() and row["raw_chars"] is not None else len(str(row["raw_text"] or ""))
        out[str(row["id"])] = DocumentMergeDocBrief(
            id=str(row["id"]),
            title=str(row["title"] or ""),
            url=str(row["url"]) if row["url"] else None,
            source_type=str(row["source_type"]) if row["source_type"] else None,
            author=str(row["author"]) if row["author"] else None,
            published_at=str(row["published_at"]) if row["published_at"] else None,
            fetched_at=float(row["fetched_at"]) if row["fetched_at"] is not None else None,
            raw_chars=int(raw_chars_val),
            content_hash=str(row["content_hash"] or ""),
            hidden=bool(row["hidden"]),
            partial=bool(row["partial"]),
        )
    return out


def _proposal_effects(conn: sqlite3.Connection, proposal: dict[str, Any]) -> DocumentMergeProposalEffects | None:
    kind = str(proposal["kind"])
    member_ids = [str(m) for m in proposal.get("member_ids") or []]
    if kind == "duplicate":
        if not member_ids:
            return None
        ph = ",".join("?" for _ in member_ids)
        rows = conn.execute(f"SELECT id, hidden, partial, raw_text, fetched_at FROM documents WHERE id IN ({ph})", tuple(member_ids)).fetchall()
        docs = [dict(r) for r in rows]
        if not docs:
            return None
        rep_id = dm_store.select_representative(docs)
        return DocumentMergeProposalEffects(
            leaves_lists=[doc_id for doc_id in member_ids if doc_id != rep_id],
            representative_document_id=rep_id,
            compiled_title=None,
            federation_activity=False,
        )
    if kind == "compilation":
        return DocumentMergeProposalEffects(
            leaves_lists=member_ids,
            representative_document_id=None,
            compiled_title=str(proposal.get("title") or "").strip() or None,
            federation_activity=False,
        )
    return DocumentMergeProposalEffects(leaves_lists=[], representative_document_id=None, compiled_title=None, federation_activity=False)


def build_proposal_item(
    conn: sqlite3.Connection,
    proposal: dict[str, Any],
    *,
    kb_number: str,
    viewer_account_id: int | None,
) -> DocumentMergeProposalItem:
    """Build a sealed API proposal representation from a stored proposal dictionary."""
    member_ids = [str(m) for m in proposal.get("member_ids") or []]
    briefs = _load_docs_briefs(conn, member_ids)
    members = [briefs[doc_id] if doc_id in briefs else DocumentMergeDocBrief(id=doc_id, title="") for doc_id in member_ids]
    verdicts = dm_store.verdicts_of_proposal(conn, int(proposal["id"]))
    counts: dict[str, int] = {}
    own: DocumentMergeOwnVerdict | None = None
    for v in verdicts:
        v_key = str(v["verdict"])
        counts[v_key] = counts.get(v_key, 0) + 1
        if viewer_account_id is not None and int(v["account_id"]) == int(viewer_account_id):
            own = DocumentMergeOwnVerdict(
                verdict=v["verdict"],
                note=str(v["note"]) if v["note"] is not None else None,
                created_at=float(v["created_at"]),
            )
    signals: Any = None
    if proposal.get("candidate_id") is not None:
        cand = dm_store.get_candidate(conn, int(proposal["candidate_id"]))
        if cand is not None:
            signals = cand.get("signals")
    return DocumentMergeProposalItem(
        id=int(proposal["id"]),
        kb_number=kb_number,
        candidate_id=int(proposal["candidate_id"]) if proposal.get("candidate_id") is not None else None,
        kind=proposal["kind"],
        status=proposal["status"],
        member_ids=member_ids,
        members=members,
        member_content_hashes={str(k): str(v) for k, v in (proposal.get("member_content_hashes") or {}).items()},
        order=[str(x) for x in proposal["order"]] if proposal.get("order") is not None else None,
        title=str(proposal["title"]) if proposal.get("title") is not None else None,
        merge_id=int(proposal["merge_id"]) if proposal.get("merge_id") is not None else None,
        judgement=dict(proposal.get("judgement") or {}),
        signals=signals,
        directional_relation=str(proposal["directional_relation"]) if proposal.get("directional_relation") is not None else None,
        provider=str(proposal["provider"]) if proposal.get("provider") is not None else None,
        model=str(proposal["model"]) if proposal.get("model") is not None else None,
        prompt_version=str(proposal["prompt_version"]) if proposal.get("prompt_version") is not None else None,
        verdicts=DocumentMergeVerdictsSummary(counts=counts, own=own),
        effects=_proposal_effects(conn, proposal) if proposal["status"] == "open" else None,
        created_at=float(proposal["created_at"]),
        decided_at=float(proposal["decided_at"]) if proposal.get("decided_at") is not None else None,
    )


def build_merge_item(
    conn: sqlite3.Connection,
    merge: dict[str, Any],
    *,
    kb_number: str,
    viewer_account_id: int | None,
) -> DocumentMergeItem:
    """Build a sealed API merge representation from a stored merge dictionary."""
    raw_members = list(merge.get("members") or [])
    briefs = _load_docs_briefs(conn, [str(m["document_id"]) for m in raw_members])
    members = [
        DocumentMergeMemberItem(
            document_id=str(m["document_id"]),
            position=int(m["position"]),
            content_hash_at_apply=str(m.get("content_hash_at_apply") or ""),
            title=briefs[str(m["document_id"])].title if str(m["document_id"]) in briefs else None,
            url=briefs[str(m["document_id"])].url if str(m["document_id"]) in briefs else None,
        )
        for m in raw_members
    ]
    succ_row = conn.execute("SELECT id FROM document_merges WHERE supersedes=? ORDER BY id DESC LIMIT 1", (int(merge["id"]),)).fetchone()
    superseded_by = int(succ_row[0]) if succ_row is not None else None
    applied_by = merge.get("applied_by")
    split_by = merge.get("split_by")
    return DocumentMergeItem(
        id=int(merge["id"]),
        kb_number=kb_number,
        kind=merge["kind"],
        state="open" if merge.get("split_at") is None else "split",
        proposal_id=int(merge["proposal_id"]) if merge.get("proposal_id") is not None else None,
        representative_document_id=str(merge["representative_document_id"]) if merge.get("representative_document_id") else None,
        compiled_document_id=str(merge["compiled_document_id"]) if merge.get("compiled_document_id") else None,
        applied_at=float(merge["applied_at"]),
        applied_by_me=viewer_account_id is not None and applied_by is not None and int(applied_by) == int(viewer_account_id),
        split_at=float(merge["split_at"]) if merge.get("split_at") is not None else None,
        split_by_me=viewer_account_id is not None and split_by is not None and int(split_by) == int(viewer_account_id),
        split_reason=str(merge["split_reason"]) if merge.get("split_reason") else None,
        supersedes=int(merge["supersedes"]) if merge.get("supersedes") is not None else None,
        superseded_by=superseded_by,
        members=members,
    )


def _after_merge_change(
    conn: sqlite3.Connection,
    *,
    db_file: Any,
    kb: KnowledgeBaseInfo,
    kb_number: str,
    merge_id: int,
    variant: str,
    actor_account_id: int,
) -> None:
    """Refresh public directory counters and emit a `document_merge_changed` notice after commit."""
    if kb.account_id is not None:
        SqlitePublicIndexStore(conn).refresh_counters_for_account(int(kb.account_id))
    if kb.is_shared:
        recipients = notifications.kb_people_managers(conn, kb.id)
        target = f"/syndication?stage=contribute&tab=kb_manage&kb={kb_number}&subtab=merge&merge={int(merge_id)}"
    else:
        recipients = [int(kb.account_id)] if kb.account_id is not None else []
        target = f"/settings/kb?tab=personal&merge={int(merge_id)}"
    label = kb_label(str(kb.label or ""), is_personal=kb.is_personal)
    notifications.emit(
        db_file,
        kind="document_merge_changed",
        account_ids=recipients,
        target=target,
        params={"variant": variant, "kb": label},
        group=f"kb:{kb.id}",
        actor_account_id=actor_account_id,
    )


def _load_sweep_module() -> Any | None:
    try:
        return importlib.import_module("claire.extract.document_merge_sweep")
    except ModuleNotFoundError as exc:
        if exc.name in ("claire.extract.document_merge_sweep", "claire.extract.document_merge"):
            return None
        raise


def _build_provider_for_sweep(ctx: V1Context) -> Any:
    from ...extract.provider import get_provider

    return get_provider(ctx.settings)


def build_document_merge_handlers(ctx: V1Context) -> dict[str, Any]:
    """Return the Starlette handlers for `/api/v1/kbs/{kb}/document-merges*`."""

    def _run(work: Any, *, readonly: bool = False) -> Any:
        conn = dbm.connect_existing(ctx.settings.db_file, readonly=readonly)
        try:
            return work(conn)
        except dm_store.DocumentMergeError as exc:
            raise V1Error(exc.status_code, exc.code, exc.message, details=exc.metadata or None) from exc
        except sqlite3.OperationalError as exc:
            if dbm.is_sqlite_locked_error(exc):
                raise V1Error(409, "database_busy", "The database is busy. Try again later.") from exc
            raise
        finally:
            conn.close()

    @v1_endpoint
    async def list_proposals(request: Request) -> JSONResponse:
        kb = resolve_kb(ctx, request, capability="document_merge")
        principal = enforce_v1_auth_policy(request)
        q = request.query_params
        status = q.get("status") or None
        if status is not None and status not in dm_store.PROPOSAL_STATUSES:
            raise V1Error(400, "invalid_status", f"status must be one of: {', '.join(dm_store.PROPOSAL_STATUSES)}")
        raw_limit = q.get("limit", "50")
        if not raw_limit.isascii() or not raw_limit.isdigit() or not (1 <= int(raw_limit) <= LIMIT_MAX):
            raise V1Error(400, "invalid_limit", f"limit must be from 1 to {LIMIT_MAX}")
        kb_num = kb_number_str(kb) or ""

        def _build(conn: sqlite3.Connection) -> DocumentMergeProposalListResponse:
            rows = dm_store.list_proposals(conn, kb_id=kb.id, status=status, limit=int(raw_limit))
            items = [build_proposal_item(conn, r, kb_number=kb_num, viewer_account_id=principal.account_id) for r in rows]
            return DocumentMergeProposalListResponse(kb_number=kb_num, proposals=items)

        payload = await asyncio.to_thread(_run, _build, readonly=True)
        return JSONResponse(payload.model_dump())

    @v1_endpoint
    async def verdict(request: Request) -> JSONResponse:
        kb = resolve_kb(ctx, request, capability="document_merge")
        principal = enforce_v1_auth_policy(request)
        if principal.channel != "cookie" or principal.account_id is None:
            raise V1Error(403, "person_verdict_required", "A browser session of a person is required for merge verdicts")
        account_id = int(principal.account_id)
        proposal_id = _path_int(request, "id")
        body = await read_v1_json(request, DocumentMergeVerdictRequest)
        kb_num = kb_number_str(kb) or ""

        def _decide(conn: sqlite3.Connection) -> DocumentMergeVerdictResponse:
            existing = dm_store.get_proposal(conn, proposal_id)
            if existing is None or int(existing["kb_id"]) != kb.id:
                raise not_found_error("Proposal not found")
            try:
                res = dm_store.record_verdict(conn, proposal_id=proposal_id, account_id=account_id, verdict=body.verdict, note=body.note)
            except ValueError as exc:
                raise V1Error(400, "invalid_request", str(exc)) from exc
            merge_obj = res.get("merge")
            if body.verdict == "apply" and merge_obj is not None:
                variant = "split" if existing["kind"] == "split" else "applied"
                _after_merge_change(conn, db_file=ctx.settings.db_file, kb=kb, kb_number=kb_num, merge_id=int(merge_obj["id"]), variant=variant, actor_account_id=account_id)
            updated_prop = dm_store.get_proposal(conn, proposal_id)
            assert updated_prop is not None
            return DocumentMergeVerdictResponse(
                proposal=build_proposal_item(conn, updated_prop, kb_number=kb_num, viewer_account_id=account_id),
                verdict=body.verdict,
                status=str(res["status"]),
                merge=build_merge_item(conn, merge_obj, kb_number=kb_num, viewer_account_id=account_id) if merge_obj is not None else None,
                followup_candidate_id=int(res["followup_candidate_id"]) if res.get("followup_candidate_id") is not None else None,
            )

        payload = await asyncio.to_thread(_run, _decide)
        return JSONResponse(payload.model_dump())

    @v1_endpoint
    async def list_merges(request: Request) -> JSONResponse:
        kb = resolve_kb(ctx, request, capability="document_merge")
        principal = enforce_v1_auth_policy(request)
        q = request.query_params
        state = q.get("state") or None
        if state is not None and state not in ("open", "split"):
            raise V1Error(400, "invalid_state", "state must be 'open' or 'split'")
        raw_limit = q.get("limit", "50")
        if not raw_limit.isascii() or not raw_limit.isdigit() or not (1 <= int(raw_limit) <= LIMIT_MAX):
            raise V1Error(400, "invalid_limit", f"limit must be from 1 to {LIMIT_MAX}")
        open_only = True if state == "open" else (False if state == "split" else None)
        kb_num = kb_number_str(kb) or ""

        def _build(conn: sqlite3.Connection) -> DocumentMergeListResponse:
            rows = dm_store.list_merges(conn, kb_id=kb.id, open_only=open_only, limit=int(raw_limit))
            items = [build_merge_item(conn, r, kb_number=kb_num, viewer_account_id=principal.account_id) for r in rows]
            return DocumentMergeListResponse(kb_number=kb_num, merges=items)

        payload = await asyncio.to_thread(_run, _build, readonly=True)
        return JSONResponse(payload.model_dump())

    @v1_endpoint
    async def split(request: Request) -> JSONResponse:
        kb = resolve_kb(ctx, request, capability="document_merge")
        principal = enforce_v1_auth_policy(request)
        if principal.channel != "cookie" or principal.account_id is None:
            raise V1Error(403, "person_verdict_required", "A browser session of a person is required to split a merge")
        account_id = int(principal.account_id)
        merge_id = _path_int(request, "id")
        body = await read_v1_json(request, DocumentMergeSplitRequest)
        reason_note = body.reason.strip() or None
        kb_num = kb_number_str(kb) or ""

        def _split(conn: sqlite3.Connection) -> DocumentMergeSplitResponse:
            existing = dm_store.get_merge(conn, merge_id)
            if existing is None or int(existing["kb_id"]) != kb.id:
                raise not_found_error("Merge not found")
            updated = dm_store.split_merge(conn, merge_id=merge_id, reason="person", actor_account_id=account_id)
            _after_merge_change(conn, db_file=ctx.settings.db_file, kb=kb, kb_number=kb_num, merge_id=merge_id, variant="split", actor_account_id=account_id)
            return DocumentMergeSplitResponse(
                merge=build_merge_item(conn, updated, kb_number=kb_num, viewer_account_id=account_id),
                reason_note=reason_note,
            )

        payload = await asyncio.to_thread(_run, _split)
        return JSONResponse(payload.model_dump())

    @v1_endpoint
    async def sweep(request: Request) -> JSONResponse:
        kb = resolve_kb(ctx, request, capability="document_merge")
        enforce_v1_auth_policy(request)
        raw_body = await request.body()
        if raw_body.strip():
            body = await read_v1_json(request, DocumentMergeSweepRequest)
        else:
            body = DocumentMergeSweepRequest()
        kb_num = kb_number_str(kb) or ""

        def _sweep(conn: sqlite3.Connection) -> DocumentMergeSweepResponse:
            sweep_mod = _load_sweep_module()
            if sweep_mod is None:
                if body.dry_run:
                    open_candidates = len(dm_store.list_candidates(conn, kb_id=kb.id, open_only=True))
                    return DocumentMergeSweepResponse(
                        kb_number=kb_num,
                        dry_run=True,
                        result={"dry_run": True, "kb_ids": [kb.id], "open_candidates": open_candidates, "estimated_calls": open_candidates},
                    )
                raise V1Error(503, "sweep_unavailable", "Document merge sweep engine is not available")
            try:
                provider = None if body.dry_run else _build_provider_for_sweep(ctx)
                res = sweep_mod.run_sweep(
                    conn,
                    trigger="api",
                    kb_ids=[kb.id],
                    provider=provider,
                    limit=body.limit,
                    data_dir=getattr(ctx.settings, "data_dir", None),
                    dry_run=body.dry_run,
                )
            except ProviderUnavailableError as exc:
                raise V1Error(503, "provider_unavailable", str(exc)) from exc
            except Exception as exc:
                if type(exc).__name__ == "SweepRunning":
                    raise V1Error(409, "sweep_running", str(exc) or "A document merge sweep is already running") from exc
                if type(exc).__name__ == "InvalidDocumentMergeSetting":
                    raise V1Error(409, "invalid_stored_setting", str(exc)) from exc
                raise
            result_dict = res.to_dict() if hasattr(res, "to_dict") else dict(res)
            return DocumentMergeSweepResponse(kb_number=kb_num, dry_run=body.dry_run, result=result_dict)

        payload = await asyncio.to_thread(_run, _sweep)
        return JSONResponse(payload.model_dump())

    return {
        "list_document_merge_proposals": list_proposals,
        "document_merge_proposal_verdict": verdict,
        "list_document_merges": list_merges,
        "document_merge_split": split,
        "document_merge_sweep": sweep,
    }


__all__ = [
    "DocumentMergeDocBrief",
    "DocumentMergeItem",
    "DocumentMergeListResponse",
    "DocumentMergeMemberItem",
    "DocumentMergeOwnVerdict",
    "DocumentMergeProposalEffects",
    "DocumentMergeProposalItem",
    "DocumentMergeProposalListResponse",
    "DocumentMergeSplitRequest",
    "DocumentMergeSplitResponse",
    "DocumentMergeSweepRequest",
    "DocumentMergeSweepResponse",
    "DocumentMergeVerdictRequest",
    "DocumentMergeVerdictResponse",
    "DocumentMergeVerdictsSummary",
    "build_document_merge_handlers",
    "build_merge_item",
    "build_proposal_item",
]
