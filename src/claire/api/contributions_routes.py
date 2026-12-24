"""Batched builder and cached collection handler for ``GET /api/contributions``."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ..collaboration import contributions
from ..core import ids
from ..federation.knowledge import offers as kf_offers
from ..store import db as dbm
from ..store import kb_collab
from . import collections
from .namespace import _public_origin
from .response_cache import DbBodyCache
from .security import request_auth_scope

_SQL_CHUNK_SIZE = 500


def _chunked(items: Sequence[Any], size: int = _SQL_CHUNK_SIZE) -> Iterable[Sequence[Any]]:
    for idx in range(0, len(items), size):
        yield items[idx : idx + size]


def _parse_worldview_projection(raw_meta: Any) -> dict[str, Any] | None:
    if not raw_meta:
        return None
    try:
        meta = json.loads(raw_meta)
    except (TypeError, ValueError):
        return None
    if not isinstance(meta, dict):
        return None
    proj = meta.get("worldview_projection")
    if not isinstance(proj, dict) or not proj.get("projected"):
        return None
    return {
        "projected": True,
        "kept_statements": int(proj.get("kept_statements") or 0),
        "dropped_statements": int(proj.get("dropped_statements") or 0),
        "requires_text_review": bool(proj.get("requires_text_review", False)),
    }


def _load_documents_meta(conn: sqlite3.Connection, doc_ids: list[str]) -> dict[str, tuple[str | None, dict[str, Any] | None]]:
    out: dict[str, tuple[str | None, dict[str, Any] | None]] = {}
    for chunk in _chunked(doc_ids):
        marks = ",".join("?" for _ in chunk)
        for row in conn.execute(f"SELECT id, title, meta FROM documents WHERE id IN ({marks})", tuple(chunk)).fetchall():
            out[str(row[0])] = (row[1], _parse_worldview_projection(row[2]))
    return out


def _load_accounts_summary(conn: sqlite3.Connection, account_ids: list[int]) -> dict[int, dict[str, Any]]:
    out: dict[int, dict[str, Any]] = {}
    for chunk in _chunked(account_ids):
        marks = ",".join("?" for _ in chunk)
        for row in conn.execute(f"SELECT id, public_id, display_name FROM accounts WHERE id IN ({marks})", tuple(chunk)).fetchall():
            out[int(row[0])] = {"account": ids.format_public_id(int(row[1])), "display_name": row[2]}
    return out


def _load_revisions_by_contribution(conn: sqlite3.Connection, public_ids: list[int]) -> dict[int, list[dict[str, Any]]]:
    out: dict[int, list[dict[str, Any]]] = {}
    for chunk in _chunked(public_ids):
        marks = ",".join("?" for _ in chunk)
        for row in conn.execute(
            f"SELECT contribution_public_id, document_id, state, created_at FROM kb_contribution_revisions WHERE contribution_public_id IN ({marks}) ORDER BY id",
            tuple(chunk),
        ).fetchall():
            out.setdefault(int(row[0]), []).append({"document": row[1], "state": row[2], "created_at": row[3]})
    return out


def _load_inbound_by_contribution(conn: sqlite3.Connection, public_ids: list[int]) -> dict[int, dict[str, Any]]:
    out: dict[int, dict[str, Any]] = {}
    for chunk in _chunked(public_ids):
        marks = ",".join("?" for _ in chunk)
        for row in conn.execute(
            f"SELECT contribution_public_id, domain, capability_iri, grant_valid FROM kf_inbound_offers WHERE contribution_public_id IN ({marks}) ORDER BY id DESC",
            tuple(chunk),
        ).fetchall():
            cid = int(row[0])
            if cid not in out:
                out[cid] = {"domain": row[1], "capability_iri": row[2], "grant_valid": row[3]}
    return out


def _load_remote_kbs_by_iri(conn: sqlite3.Connection, iris: list[str]) -> dict[str, tuple[int, str | None, str | None]]:
    out: dict[str, tuple[int, str | None, str | None]] = {}
    for chunk in _chunked(iris):
        marks = ",".join("?" for _ in chunk)
        for row in conn.execute(
            f"SELECT iri, id, label, url FROM kf_remote_knowledge_bases WHERE iri IN ({marks})",
            tuple(chunk),
        ).fetchall():
            out[str(row[0])] = (int(row[1]), row[2], row[3])
    return out


def _load_outbox_delivery(conn: sqlite3.Connection, offer_iris: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for chunk in _chunked(offer_iris):
        marks = ",".join("?" for _ in chunk)
        for row in conn.execute(
            f"SELECT activity_iri, status FROM kf_outbox WHERE activity_iri IN ({marks}) ORDER BY id",
            tuple(chunk),
        ).fetchall():
            iri = str(row[0])
            if iri not in out:
                status = row[1]
                out[iri] = "delivered" if status == "delivered" else "pending" if status == "pending" else "failed"
    return out


def build_account_contributions(
    conn: sqlite3.Connection,
    *,
    account_id: int,
    origin: str | None,
    kb_ref_fn: Callable[[int], dict[str, Any]],
) -> list[dict[str, Any]]:
    """Build the full contribution list for ``account_id`` using batched SQL queries."""
    contrib_rows = kb_collab.contributions_of_account(conn, account_id, origin=origin)
    auto_rows = kf_offers.automatic_of_account(conn, account_id) if origin in (None, "auto") else []

    doc_ids = sorted(
        {
            str(doc_id)
            for row in contrib_rows
            for doc_id in (row["document_id"], row["source_document_id"])
            if doc_id
        }
        | {str(row["source_document_id"]) for row in auto_rows if row["source_document_id"]}
    )
    docs_by_id = _load_documents_meta(conn, doc_ids) if doc_ids else {}

    contributor_ids = sorted({int(row["contributor_account_id"]) for row in contrib_rows if row["contributor_account_id"] is not None})
    accounts_by_id = _load_accounts_summary(conn, contributor_ids) if contributor_ids else {}

    contrib_public_ids = [int(row["public_id"]) for row in contrib_rows]
    revisions_by_contrib = _load_revisions_by_contribution(conn, contrib_public_ids) if contrib_public_ids else {}
    inbound_by_contrib = _load_inbound_by_contribution(conn, contrib_public_ids) if contrib_public_ids else {}

    kb_refs: dict[int, dict[str, Any]] = {}
    items: list[dict[str, Any]] = []
    for row in contrib_rows:
        kb_id = int(row["kb_id"])
        if kb_id not in kb_refs:
            kb_refs[kb_id] = kb_ref_fn(kb_id)
        public_id = int(row["public_id"])
        doc_entry = docs_by_id.get(str(row["document_id"])) if row["document_id"] else None
        title = None if doc_entry is None else doc_entry[0]
        if title is None and row["source_document_id"]:
            src_entry = docs_by_id.get(str(row["source_document_id"]))
            title = None if src_entry is None else src_entry[0]
        contrib_acc_id = row["contributor_account_id"]
        contributor = accounts_by_id.get(int(contrib_acc_id)) if contrib_acc_id is not None else None
        offer = inbound_by_contrib.get(public_id)
        view: dict[str, Any] = {
            **kb_refs[kb_id],
            "number": ids.format_public_id(public_id),
            "document": row["document_id"],
            "source_document_id": row["source_document_id"],
            "title": title,
            "origin": row["origin"],
            "state": row["state"],
            "contributor": contributor,
            "approved": row["approved_at"] is not None,
            "approved_at": row["approved_at"],
            "updates_stopped": bool(row["updates_frozen"]),
            "contributed_at": row["contributed_at"],
            "revised_at": row["revised_at"],
            "remote": (
                None
                if not row["remote_source_iri"]
                else {
                    "document": row["remote_source_iri"],
                    "knowledge_base": row["remote_source_kb_iri"],
                    "credit": row["remote_credit_iri"],
                }
            ),
            "origin_removed": (
                None
                if row["origin_removed_at"] is None
                else {
                    "at": row["origin_removed_at"],
                    "reason": row["origin_removed_reason"],
                    "waiting": contributions.in_origin_review(row),
                }
            ),
            "reason": row["decision_reason"],
            "revisions": revisions_by_contrib.get(public_id, []),
            "offer": (
                None
                if offer is None
                else {
                    "actor": row["remote_credit_iri"],
                    "server": offer["domain"],
                    "with_grant": bool(offer["capability_iri"]),
                    "grant_valid": bool(offer["grant_valid"]),
                }
            ),
        }
        if doc_entry is not None and doc_entry[1] is not None:
            view["worldview_projection"] = doc_entry[1]
        items.append(view)

    if origin in (None, "auto"):
        if auto_rows:
            remote_iris = sorted({str(row["kb_iri"]) for row in auto_rows if row["kb_iri"]})
            remote_by_iri = _load_remote_kbs_by_iri(conn, remote_iris) if remote_iris else {}
            offer_iris = sorted({str(row["offer_iri"]) for row in auto_rows if row["offer_iri"]})
            delivery_by_offer = _load_outbox_delivery(conn, offer_iris) if offer_iris else {}
            for row in auto_rows:
                rec = remote_by_iri.get(str(row["kb_iri"]))
                offer_iri = row["offer_iri"]
                delivery = delivery_by_offer.get(str(offer_iri)) if offer_iri else None
                src_entry = docs_by_id.get(str(row["source_document_id"])) if row["source_document_id"] else None
                items.append(
                    {
                        "knowledge_base": None,
                        "label": None if rec is None else rec[1],
                        "number": None,
                        "document": row["source_document_id"],
                        "title": None if src_entry is None else src_entry[0],
                        "origin": "auto",
                        "state": row["state"],
                        "approved": row["state"] == "accepted",
                        "reason": row["reason_code"],
                        "contributed_at": row["created_at"],
                        "remote_target": {
                            "remote_id": None if rec is None else rec[0],
                            "server": row["domain"],
                            "url": None if rec is None else rec[2],
                            "actor": row["kb_iri"],
                            "result": row["result_iri"],
                            "with_grant": bool(row["capability_iri"]),
                            "delivery": delivery,
                            "decided_at": row["decided_at"],
                        },
                    }
                )
        items.sort(key=lambda item: -float(item["contributed_at"] or 0.0))

    return items


def _build_collection_payload(
    *,
    collection_url: str,
    query: collections.CollectionQuery,
    items: list[dict[str, Any]],
) -> dict[str, Any]:
    if query.page:
        filtered = list(items)
        if query.max_id is not None:
            filtered = [i for i in filtered if int(i["number"]) < query.max_id]
        elif query.min_id is not None:
            filtered = sorted((i for i in filtered if int(i["number"]) > query.min_id), key=lambda i: int(i["number"]))[: query.limit]
            filtered.reverse()
        elif query.since_id is not None:
            filtered = [i for i in filtered if int(i["number"]) > query.since_id]
        page_items = filtered[: query.limit] if query.min_id is None else filtered
        return collections.collection_page(
            collection_url=collection_url,
            query=query,
            items=page_items,
            item_number="number",
            is_first_page=query.max_id is None and query.min_id is None and query.since_id is None,
        )
    data = collections.collection_root(collection_url=collection_url, total_items=len(items))
    data["contributions"] = items
    return data


async def handle_account_contributions(
    request: Request,
    *,
    db_file: Path,
    cache: DbBodyCache,
    account_id: int,
    kb_ref_fn: Callable[[int], dict[str, Any]],
) -> Response:
    """Serve ``GET /api/contributions`` with ``DbBodyCache`` backing both 200 and 304 responses."""
    origin = request.query_params.get("origin")
    if origin is not None and origin not in kb_collab.CONTRIBUTION_ORIGINS:
        return JSONResponse({"error": "origin_invalid"}, status_code=400)
    query = collections.parse_collection_query(request.query_params)
    collection_url = f"{_public_origin(request)}/api/contributions"
    anonymous = request_auth_scope(request) == "anonymous"

    # Read the DB change token before touching the cache or opening a connection.
    db_token = dbm.db_change_token(db_file)
    body_key = ("api_contributions", str(db_file), account_id, origin, collection_url, query, anonymous)
    cached = cache.get(db_token, body_key)
    if cached is not None:
        etag_bytes, _, body = cached.partition(b"\n")
        etag = etag_bytes.decode("utf-8")
        hdrs = collections.collection_cache_headers(anonymous=anonymous, etag=etag)
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=hdrs)
        return Response(body, media_type="application/json", headers=hdrs)

    def _render() -> tuple[str, bytes]:
        conn = dbm.connect_existing(db_file, readonly=True)
        try:
            items = build_account_contributions(conn, account_id=account_id, origin=origin, kb_ref_fn=kb_ref_fn)
        finally:
            conn.close()
        data = _build_collection_payload(collection_url=collection_url, query=query, items=items)
        etag_val = collections.collection_etag([json.dumps(data, sort_keys=True, default=str)])
        body_bytes = bytes(JSONResponse(data).body)
        return etag_val, body_bytes

    etag, body = await asyncio.to_thread(_render)
    cache.put(db_token, body_key, etag.encode("utf-8") + b"\n" + body)
    hdrs = collections.collection_cache_headers(anonymous=anonymous, etag=etag)
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=hdrs)
    return Response(body, media_type="application/json", headers=hdrs)
