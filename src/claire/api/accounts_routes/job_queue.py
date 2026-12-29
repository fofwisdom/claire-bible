"""Job queue routes for the account owner.

| Path | Method | Function |
| :--- | :--- | :--- |
| ``/api/me/job-queue`` | GET, HEAD | Return active slots, queued items, staged items, and recent error or done rows |
| ``/api/me/job-queue/{inbox_id}/retry`` | POST | Put one failed inbox row back into the queue and start retry through the queue coordinator |
| ``/api/me/job-queue/{inbox_id}/cancel`` | POST | Cancel a queued/staged/error inbox item or purge a completed document (supports ``dry_run``) |
| ``/api/me/job-queue/jobs/{job_id}/cancel`` | POST | Request cooperative cancellation (and compensating rollback) for an active running job |
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

from ...accounts import kb_access
from ...core.secret_scrub import scrub_text
from ...i18n import t
from ...ingest import active as active_mod
from ...ingest.active import _MAX_EXPENSIVE_JOBS, get_active_jobs
from ...ingest.queue_manager import get_queue_coordinator, unlink_unreferenced_raw_file
from ...ingest.renditions import _run_background_rendition_job
from ...ingest.service import IngestService
from ...store import db as dbm
from ...store import kb_collab, permalinks
from ...store import rendition_jobs as rj_store
from ...store.knowledge_base import KnowledgeBaseInfo, KnowledgeBaseNotFound, get_kb_manager
from ..principal import Principal, request_principal
from ..security import read_json_body
from .common import AccountsContext, open_db

ME_JOB_QUEUE_PATH = "/api/me/job-queue"
ME_JOB_QUEUE_RETRY_PATH = "/api/me/job-queue/{inbox_id}/retry"
ME_JOB_QUEUE_CANCEL_PATH = "/api/me/job-queue/{inbox_id}/cancel"
ME_JOB_QUEUE_JOB_CANCEL_PATH = "/api/me/job-queue/jobs/{job_id}/cancel"
ME_JOB_QUEUE_RENDITION_RETRY_PATH = "/api/me/job-queue/renditions/{job_id}/retry"
ME_JOB_QUEUE_RENDITION_CANCEL_PATH = "/api/me/job-queue/renditions/{job_id}/cancel"

NO_STORE = {"Cache-Control": "no-store"}
_HISTORY_LIMIT = 12
_TITLE_MAX_LEN = 120
_JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_KNOWN_JOB_KINDS = frozenset({"ingest", "rendition", "reingest", "regenerate", "worldview_judgement", "purge"})
_NON_INGEST_ACTIVE_JOB_KINDS = frozenset({"reingest", "regenerate", "worldview_judgement", "purge"})
_STAGE_INDEX_MAP: dict[str, int] = {
    "init": 0,
    "fetch": 0,
    "classify_watch": 0,
    "cancelling": 0,
    "waiting_parent": 0,
    "queued": 0,
    "extract": 1,
    "resolve": 2,
    "detail": 3,
    "render_detail": 3,
    "summarize": 3,
    "purge": 3,
    "done": 4,
}


def _normalize_job_kind(raw: Any) -> str:
    kind = str(raw or "").strip().lower()
    return kind if kind in _KNOWN_JOB_KINDS else "ingest"
_log = logging.getLogger(__name__)


def _settings(ctx: AccountsContext) -> Any:
    current = ctx.current_settings()
    if current is not None:
        return current
    from ...core.config import get_settings

    return get_settings()


def _not_found_no_store() -> Response:
    return PlainTextResponse("Not Found", status_code=404, headers=NO_STORE)


def _owner(request: Request) -> tuple[Principal, Response | None]:
    principal = request_principal(request)
    if principal.account_id is None or principal.scope != "owner":
        return principal, _not_found_no_store()
    return principal, None


def _is_admin(principal: Principal) -> bool:
    return principal.account_id is not None and principal.server_role == "admin" and principal.scope == "owner"


def _positive_int(raw: Any) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if raw > 0 else None
    if isinstance(raw, str) and raw.isascii() and raw.isdigit() and len(raw) <= 18:
        value = int(raw)
        return value if value > 0 else None
    return None


def _float_or_none(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _short_title(raw: Any) -> str:
    clean = re.sub(r"\s+", " ", str(raw or "")).strip()
    if len(clean) > _TITLE_MAX_LEN:
        clean = clean[: _TITLE_MAX_LEN - 1].rstrip() + "…"
    return scrub_text(clean)


def _stage_index(stage: str, *, fallback: int = 0) -> int:
    return _STAGE_INDEX_MAP.get(stage.strip().lower(), fallback)


def _inbox_mode(row: sqlite3.Row) -> str:
    raw_mode = row["extraction_mode"] if "extraction_mode" in row.keys() else None
    return raw_mode if raw_mode in ("provider", "client") else "provider"


def _job_mode(job: dict[str, Any]) -> str:
    raw_mode = job.get("mode") or job.get("extraction_mode")
    return raw_mode if raw_mode in ("provider", "client") else "provider"


def _inbox_fallback_title(row: sqlite3.Row) -> str:
    if row["file_name"]:
        return _short_title(row["file_name"])
    if row["kind"] == "composite" and isinstance(row["payload"], str) and row["payload"]:
        try:
            meta = json.loads(row["payload"])
        except Exception:
            meta = None
        if isinstance(meta, dict):
            candidate = meta.get("url") or meta.get("attachment_name")
            if candidate:
                return _short_title(candidate)
    candidate = row["payload"] or row["file_ref"] or f"inbox#{row['id']}"
    return _short_title(candidate)


def _inbox_url_for_tombstone(row: sqlite3.Row) -> str | None:
    if row["kind"] == "url" and isinstance(row["payload"], str) and row["payload"].strip():
        return row["payload"].strip()
    if row["kind"] == "composite" and isinstance(row["payload"], str) and row["payload"]:
        try:
            meta = json.loads(row["payload"])
        except Exception:
            meta = None
        if isinstance(meta, dict) and isinstance(meta.get("url"), str) and meta["url"].strip():
            return meta["url"].strip()
    return None


def _safe_raw_file_path(data_dir: Path, file_ref: Any) -> Path | None:
    if not isinstance(file_ref, str) or not file_ref.strip():
        return None
    raw_root = (data_dir / "raw").resolve()
    ref_path = Path(file_ref.strip())
    candidate = ref_path.resolve() if ref_path.is_absolute() else (data_dir / ref_path).resolve()
    if not candidate.is_relative_to(raw_root):
        candidate = ref_path.resolve()
        if not candidate.is_relative_to(raw_root):
            return None
    return candidate if candidate.is_file() else None


def _visible_kbs(
    conn: sqlite3.Connection | None,
    theme_mgr: Any,
    *,
    account_id: int,
    is_admin: bool,
) -> tuple[dict[int, KnowledgeBaseInfo], set[int], set[int], set[int]]:
    all_kbs = list(theme_mgr.list_kbs(include_private=True))
    my_kb_ids = {kb.id for kb in all_kbs if kb.account_id is not None and int(kb.account_id) == int(account_id)}
    if is_admin:
        by_id = {kb.id: kb for kb in all_kbs}
        all_ids = set(by_id)
        return by_id, my_kb_ids, all_ids, all_ids
    active_shared: set[int] = set()
    if conn is not None:
        active_shared = set(kb_collab.account_memberships(conn, account_id, state="active").keys())
    readable: dict[int, KnowledgeBaseInfo] = {}
    staged_kb_ids = set(my_kb_ids)
    public_actor = kb_access.Actor(account_id=account_id, scope="owner", is_admin=False, membership=None)
    for kb in all_kbs:
        if kb.id in my_kb_ids:
            readable[kb.id] = kb
            continue
        if kb.is_personal:
            decision = kb_access.decide(
                is_personal=True,
                owner_account_id=kb.account_id,
                is_public=bool(kb.is_public),
                capability="read",
                actor=public_actor,
            )
            if decision == "allow":
                readable[kb.id] = kb
            continue
        if kb.id in active_shared:
            readable[kb.id] = kb
            staged_kb_ids.add(kb.id)
        elif kb.is_public:
            decision = kb_access.decide(
                is_personal=False,
                owner_account_id=kb.account_id,
                is_public=True,
                capability="read",
                actor=public_actor,
            )
            if decision == "allow":
                readable[kb.id] = kb
    return readable, my_kb_ids, set(my_kb_ids), staged_kb_ids


def _load_account_owners(conn: sqlite3.Connection | None) -> dict[int, tuple[str | None, str | None]]:
    if conn is None:
        return {}
    owners: dict[int, tuple[str | None, str | None]] = {}
    try:
        rows = conn.execute("SELECT id, username, display_name FROM accounts").fetchall()
    except sqlite3.OperationalError:
        return {}
    for row in rows:
        uname = scrub_text(str(row["username"])) if row["username"] else None
        dname = scrub_text(str(row["display_name"])) if row["display_name"] else None
        owners[int(row["id"])] = (uname, dname)
    return owners


def _owner_for_kb(
    kb: KnowledgeBaseInfo | None,
    owners: dict[int, tuple[str | None, str | None]],
) -> tuple[str | None, str | None]:
    if kb is None:
        return None, None
    owner_acc_id = kb.account_id if kb.account_id is not None else kb.created_by_account_id
    if owner_acc_id is None:
        return None, None
    return owners.get(int(owner_acc_id), (None, None))


def _fetch_all_inbox_rows(conn: sqlite3.Connection, *, statuses: tuple[str, ...], order_sql: str, limit: int | None = None) -> list[sqlite3.Row]:
    if not statuses:
        return []
    status_marks = ",".join("?" for _ in statuses)
    sql = f"SELECT * FROM raw_inbox WHERE status IN ({status_marks}) ORDER BY {order_sql}"
    params: list[Any] = [*statuses]
    if limit is not None:
        sql += " LIMIT ?"
        params.append(int(limit))
    return conn.execute(sql, tuple(params)).fetchall()


def _fetch_inbox_rows(conn: sqlite3.Connection, visible_ids: list[int], *, statuses: tuple[str, ...], order_sql: str, limit: int | None = None) -> list[sqlite3.Row]:
    if not visible_ids or not statuses:
        return []
    kb_marks = ",".join("?" for _ in visible_ids)
    status_marks = ",".join("?" for _ in statuses)
    sql = f"SELECT * FROM raw_inbox WHERE kb_id IN ({kb_marks}) AND status IN ({status_marks}) ORDER BY {order_sql}"
    params: list[Any] = [*visible_ids, *statuses]
    if limit is not None:
        sql += " LIMIT ?"
        params.append(int(limit))
    return conn.execute(sql, tuple(params)).fetchall()


def _resolve_document_metadata(conn: sqlite3.Connection, db_file: Path, doc_targets: dict[str, int], *, ensure_tokens: bool, now: float) -> tuple[dict[str, str], dict[str, str], dict[str, dict[str, Any]], dict[str, bool]]:
    if not doc_targets:
        return {}, {}, {}, {}
    doc_ids = list(doc_targets.keys())
    titles: dict[str, str] = {}
    existing_docs: dict[str, str] = {}
    claims: dict[str, dict[str, Any]] = {}
    doc_hidden: dict[str, bool] = {}
    for start in range(0, len(doc_ids), 500):
        chunk = doc_ids[start : start + 500]
        marks = ",".join("?" for _ in chunk)
        for row in conn.execute(f"SELECT id, title, extraction_status, claim_token, lease_expires_at, claimed_by_client_id, hidden FROM documents WHERE id IN ({marks})", tuple(chunk)).fetchall():
            did = str(row["id"])
            existing_docs[did] = str(row["extraction_status"] or "extracted")
            doc_hidden[did] = bool(row["hidden"])
            if row["title"]:
                titles[did] = _short_title(row["title"])
            lease_exp = _float_or_none(row["lease_expires_at"])
            is_claimed = bool(row["claim_token"] and lease_exp is not None and lease_exp > now)
            claims[did] = {
                "claimed_active": is_claimed,
                "claimed_by": scrub_text(row["claimed_by_client_id"]) if (is_claimed and row["claimed_by_client_id"]) else None,
                "lease_expires_at": lease_exp if is_claimed else None,
            }
    existing_doc_ids = list(existing_docs.keys())
    tokens = permalinks.tokens_of(conn, "document", existing_doc_ids) if existing_doc_ids else {}
    missing_token_ids = [did for did in existing_doc_ids if tokens.get(did) is None and existing_docs.get(did) != "pending"]
    if ensure_tokens and missing_token_ids and db_file.is_file():
        def _ensure_missing_tokens() -> dict[str, str]:
            rw_conn = dbm.connect_existing(db_file, readonly=False)
            try:
                created: dict[str, str] = {}
                for did in missing_token_ids:
                    created[did] = permalinks.ensure_document(rw_conn, did, doc_targets[did])
                rw_conn.commit()
                return created
            finally:
                rw_conn.close()

        try:
            tokens.update(dbm.run_with_busy_retry(_ensure_missing_tokens))
        except sqlite3.OperationalError:
            pass
    urls: dict[str, str] = {}
    for did in existing_doc_ids:
        token = tokens.get(did)
        if token:
            urls[did] = permalinks.permalink_path(token)
        elif existing_docs.get(did) != "pending":
            urls[did] = f"/?id={quote(did, safe='')}"
    return titles, urls, claims, doc_hidden


def _kb_purge_allowed(theme_mgr: Any, settings: Any, kb_id: int) -> bool:
    try:
        kb_settings = theme_mgr.get_settings_for_kb(kb_id, settings)
    except Exception:  # noqa: BLE001
        kb_settings = settings
    return bool(getattr(kb_settings, "is_purge_allowed", getattr(settings, "is_purge_allowed", False)))


def _build_redacted_queue_item(
    *,
    kind: str,
    raw_id: Any,
    kb_id: int,
    status: str,
    order: int | None,
    stage: str,
    stage_index: int,
    created_at: float | None,
    updated_at: float | None,
    owner_username: str | None = None,
    owner_display_name: str | None = None,
) -> dict[str, Any]:
    """Return a strictly redacted server-wide queue row for an inaccessible private/shared KB."""
    digest = hashlib.sha256(f"{kind}:{raw_id}:{kb_id}".encode("utf-8")).hexdigest()[:12]
    job_kind = _normalize_job_kind(kind)
    is_rendition = job_kind == "rendition"
    status_suffix = status if status in ("running", "queued", "error", "done") else "queued"
    return {
        "id": f"masked:{digest}",
        "inbox_id": None,
        "rendition_job_id": None,
        "parent_inbox_id": None,
        "job_kind": job_kind,
        "template": None,
        "waiting_parent": bool(is_rendition and stage == "waiting_parent"),
        "redacted": True,
        "is_mine": False,
        "owner_username": owner_username,
        "owner_display_name": owner_display_name,
        "status": status,
        "order": order,
        "title": t(f"nav.queue.redacted_{job_kind}_{status_suffix}"),
        "source": "private",
        "kb_id": None,
        "kb_label": "",
        "mode": "provider",
        "stage": stage,
        "stage_index": stage_index,
        "msg": "",
        "created_at": created_at,
        "updated_at": updated_at,
        "document_id": None,
        "doc_url": None,
        "can_retry": False,
        "can_cancel": False,
        "can_purge": False,
        "cancel_requested": False,
        "cancel_queued": False,
        "claimed_active": False,
        "claimed_by": None,
        "lease_expires_at": None,
    }


def _build_job_item(job: dict[str, Any], *, status: str, kb: KnowledgeBaseInfo | None, is_mine: bool, manageable_kb_ids: set[int], doc_titles: dict[str, str], doc_urls: dict[str, str], fallback_index: int, purge_allowed_for_kb: bool, owner_username: str | None = None, owner_display_name: str | None = None) -> dict[str, Any]:
    kb_id = int(job.get("kb_id") or 0)
    raw_doc_id = job.get("doc_id") or (job.get("result") or {}).get("document_id")
    doc_id = str(raw_doc_id) if raw_doc_id else None
    job_kind = _normalize_job_kind(job.get("kind"))
    template = str(job.get("template")) if (job_kind == "rendition" and job.get("template")) else None
    raw_rid = job.get("rendition_job_id")
    rendition_job_id = int(raw_rid) if raw_rid is not None else None
    raw_iid = job.get("inbox_id")
    parent_inbox_id = int(raw_iid) if (job_kind == "rendition" and raw_iid is not None) else None
    default_running_stage = "detail" if job_kind == "rendition" else ("purge" if job_kind == "purge" else "init")
    raw_stage = str(job.get("stage") or ("done" if status == "done" else ("error" if status == "error" else default_running_stage)))
    stage_idx = 4 if status == "done" else _stage_index(raw_stage, fallback=(3 if job_kind in ("rendition", "purge") else 0))
    title = doc_titles.get(doc_id, "") if doc_id else ""
    if not title:
        title = _short_title(job.get("title") or job.get("payload") or job.get("job_id") or "")
    job_id = str(job.get("job_id") or f"job:{kb_id}:{fallback_index}")
    kb_label = scrub_text(kb.label if kb is not None else (job.get("theme_label") or f"KB #{kb_id}"))
    created_at = _float_or_none(job.get("started_at"))
    updated_at = _float_or_none(job.get("updated_at") or job.get("completed_at") or job.get("started_at"))
    can_manage = kb_id in manageable_kb_ids
    can_cancel = status == "running" and job_kind != "purge" and can_manage
    can_purge = status == "done" and job_kind == "ingest" and doc_id is not None and can_manage and purge_allowed_for_kb
    doc_url = doc_urls.get(doc_id) if (doc_id and job_kind != "purge") else None
    if doc_url and job_kind == "rendition" and template and doc_url.startswith("/silvercord/"):
        doc_url = f"{doc_url}/renditions/{template}"
    purged_document_ids = list((job.get("result") or {}).get("purged_document_ids") or []) if job_kind == "purge" else None
    return {
        "id": job_id,
        "inbox_id": None,
        "rendition_job_id": rendition_job_id,
        "parent_inbox_id": parent_inbox_id,
        "job_kind": job_kind,
        "template": template,
        "waiting_parent": False,
        "redacted": False,
        "is_mine": is_mine,
        "owner_username": owner_username,
        "owner_display_name": owner_display_name,
        "status": status,
        "order": None,
        "title": title,
        "source": scrub_text(str(job.get("source") or "web")),
        "kb_id": kb_id,
        "kb_label": kb_label,
        "mode": _job_mode(job),
        "stage": raw_stage,
        "stage_index": stage_idx,
        "msg": scrub_text(str(job.get("msg") or "")),
        "created_at": created_at,
        "updated_at": updated_at,
        "document_id": doc_id,
        "doc_url": doc_url,
        "purged_document_ids": purged_document_ids,
        "can_retry": False,
        "can_cancel": can_cancel,
        "can_purge": can_purge,
        "cancel_requested": bool(job.get("cancel_requested")) if status == "running" else False,
        "cancel_queued": False,
        "claimed_active": False,
        "claimed_by": None,
        "lease_expires_at": None,
    }


def _build_purge_op_item(
    op: dict[str, Any],
    *,
    order: int,
    kb: KnowledgeBaseInfo | None,
    is_mine: bool,
    owner_username: str | None = None,
    owner_display_name: str | None = None,
) -> dict[str, Any]:
    kb_id = int(op.get("kb_id") or 0)
    target_ids = [str(x) for x in op.get("target_ids") or [] if x]
    queued_at = _float_or_none(op.get("queued_at"))
    kb_label = scrub_text(kb.label if kb is not None else (op.get("theme_label") or f"KB #{kb_id}"))
    return {
        "id": str(op["job_id"]),
        "inbox_id": None,
        "rendition_job_id": None,
        "parent_inbox_id": None,
        "job_kind": "purge",
        "template": None,
        "waiting_parent": False,
        "redacted": False,
        "is_mine": is_mine,
        "owner_username": owner_username,
        "owner_display_name": owner_display_name,
        "status": "queued",
        "order": order,
        "title": _short_title(op.get("title") or (target_ids[0] if target_ids else op["job_id"])),
        "source": scrub_text(str(op.get("source") or "web")),
        "kb_id": kb_id,
        "kb_label": kb_label,
        "mode": "provider",
        "stage": "queued",
        "stage_index": 0,
        "msg": "",
        "created_at": queued_at,
        "updated_at": queued_at,
        "document_id": target_ids[0] if len(target_ids) == 1 else None,
        "doc_url": None,
        "purged_document_ids": target_ids,
        "can_retry": False,
        "can_cancel": False,
        "can_purge": False,
        "cancel_requested": False,
        "cancel_queued": False,
        "claimed_active": False,
        "claimed_by": None,
        "lease_expires_at": None,
    }


def _build_inbox_item(row: sqlite3.Row, *, status: str, order: int | None, kb: KnowledgeBaseInfo | None, is_mine: bool, manageable_kb_ids: set[int], doc_titles: dict[str, str], doc_urls: dict[str, str], doc_claims: dict[str, dict[str, Any]], purge_allowed_for_kb: bool, cancel_queued: bool = False, owner_username: str | None = None, owner_display_name: str | None = None) -> dict[str, Any]:
    inbox_id = int(row["id"])
    kb_id = int(row["kb_id"])
    doc_id = str(row["document_id"]) if row["document_id"] else None
    if cancel_queued:
        stage, stage_idx = "cancelling", 0
    elif status == "done":
        stage, stage_idx = "done", 4
    elif status == "staged":
        stage, stage_idx = "staged", 1
    elif status == "error":
        stage, stage_idx = "error", 0
    else:
        stage, stage_idx = "queued", 0
    title = (doc_titles.get(doc_id, "") if doc_id else "") or _inbox_fallback_title(row)
    mode = "client" if status == "staged" else _inbox_mode(row)
    raw_status = str(row["status"] or "")
    can_manage = kb_id in manageable_kb_ids
    can_retry = (not cancel_queued) and raw_status in ("error", "failed") and can_manage
    can_cancel = (not cancel_queued) and status in ("queued", "staged", "error") and can_manage
    can_purge = (not cancel_queued) and status == "done" and doc_id is not None and can_manage and purge_allowed_for_kb
    claim_info = doc_claims.get(doc_id, {}) if (status == "staged" and doc_id) else {}
    msg = scrub_text(str(row["error"] or "")) if status == "error" else ""
    created_at = _float_or_none(row["received_at"])
    updated_at = _float_or_none(row["last_attempt"] if row["last_attempt"] is not None else row["received_at"])
    return {
        "id": f"inbox:{inbox_id}",
        "inbox_id": inbox_id,
        "rendition_job_id": None,
        "parent_inbox_id": None,
        "job_kind": "ingest",
        "template": None,
        "waiting_parent": False,
        "redacted": False,
        "is_mine": is_mine,
        "owner_username": owner_username,
        "owner_display_name": owner_display_name,
        "status": status,
        "order": order,
        "title": title,
        "source": scrub_text(str(row["source"] or "web")),
        "kb_id": kb_id,
        "kb_label": scrub_text(kb.label if kb is not None else f"KB #{kb_id}"),
        "mode": mode,
        "stage": stage,
        "stage_index": stage_idx,
        "msg": msg,
        "created_at": created_at,
        "updated_at": updated_at,
        "document_id": doc_id,
        "doc_url": doc_urls.get(doc_id) if (doc_id and status != "staged" and not cancel_queued) else None,
        "can_retry": can_retry,
        "can_cancel": can_cancel,
        "can_purge": can_purge,
        "cancel_requested": False,
        "cancel_queued": cancel_queued,
        "claimed_active": bool(claim_info.get("claimed_active", False)),
        "claimed_by": claim_info.get("claimed_by"),
        "lease_expires_at": claim_info.get("lease_expires_at"),
    }


def _build_rendition_item(row: sqlite3.Row, *, status: str, order: int | None, kb: KnowledgeBaseInfo | None, is_mine: bool, manageable_kb_ids: set[int], doc_titles: dict[str, str], doc_urls: dict[str, str], owner_username: str | None = None, owner_display_name: str | None = None) -> dict[str, Any]:
    job_id = int(row["id"])
    kb_id = int(row["kb_id"])
    doc_id = str(row["document_id"]) if row["document_id"] else None
    template = str(row["template"])
    raw_status = str(row["status"] or "")
    waiting_parent = raw_status == "waiting_parent"
    if status == "done":
        stage, stage_idx = "done", 4
    elif status == "running":
        stage, stage_idx = "detail", 3
    elif status == "error":
        stage, stage_idx = "error", 0
    elif waiting_parent:
        stage, stage_idx = "waiting_parent", 0
    else:
        stage, stage_idx = "queued", 0
    doc_title = (doc_titles.get(doc_id, "") if doc_id else "") or doc_id or f"rendition#{job_id}"
    can_manage = kb_id in manageable_kb_ids
    can_retry = raw_status in ("error", "failed") and can_manage
    can_cancel = status in ("queued", "error", "running") and can_manage
    msg = scrub_text(str(row["error"] or "")) if status == "error" else ""
    base_url = doc_urls.get(doc_id) if doc_id else None
    doc_url = f"{base_url}/renditions/{template}" if (base_url and base_url.startswith("/silvercord/") and status == "done") else base_url
    return {
        "id": f"rendition:{job_id}",
        "inbox_id": None,
        "rendition_job_id": job_id,
        "parent_inbox_id": int(row["parent_inbox_id"]) if row["parent_inbox_id"] is not None else None,
        "job_kind": "rendition",
        "template": template,
        "waiting_parent": waiting_parent,
        "redacted": False,
        "is_mine": is_mine,
        "owner_username": owner_username,
        "owner_display_name": owner_display_name,
        "status": status,
        "order": order,
        "title": doc_title,
        "source": scrub_text(str(row["source"] or "web")),
        "kb_id": kb_id,
        "kb_label": scrub_text(kb.label if kb is not None else f"KB #{kb_id}"),
        "mode": "provider",
        "stage": stage,
        "stage_index": stage_idx,
        "msg": msg,
        "created_at": _float_or_none(row["created_at"]),
        "updated_at": _float_or_none(row["updated_at"]),
        "document_id": doc_id,
        "doc_url": doc_url if status == "done" else None,
        "can_retry": can_retry,
        "can_cancel": can_cancel,
        "can_purge": False,
        "cancel_requested": False,
        "cancel_queued": False,
        "claimed_active": False,
        "claimed_by": None,
        "lease_expires_at": None,
    }


def _collect_queue_state(ctx: AccountsContext, principal: Principal) -> dict[str, Any]:
    assert principal.account_id is not None
    settings = _settings(ctx)
    theme_mgr = get_kb_manager(settings)
    is_admin = _is_admin(principal)
    now = time.time()
    purge_allowed_global = bool(getattr(settings, "is_purge_allowed", False))
    coordinator = get_queue_coordinator(getattr(settings, "data_dir", None))
    conn = open_db(ctx, readonly=True) if ctx.db_file.is_file() else None
    try:
        all_kbs = {kb.id: kb for kb in theme_mgr.list_kbs(include_private=True)}
        owners = _load_account_owners(conn)
        readable_kbs, my_kb_ids, manageable_kb_ids, staged_kb_ids = _visible_kbs(conn, theme_mgr, account_id=int(principal.account_id), is_admin=is_admin)
        staged_ids = sorted(staged_kb_ids)
        purge_cache: dict[int, bool] = {kid: _kb_purge_allowed(theme_mgr, settings, kid) for kid in manageable_kb_ids}
        all_jobs = get_active_jobs(settings.data_dir)
        running_jobs = [j for j in all_jobs if j.get("active")]
        completed_jobs = [j for j in all_jobs if not j.get("active")]

        running_payloads: dict[int, set[str]] = {}
        running_doc_ids: dict[int, set[str]] = {}
        running_rendition_ids: set[int] = set()
        for job in running_jobs:
            jid_kb = int(job.get("kb_id") or 0)
            if str(job.get("kind") or "") == "rendition":
                raw_rid = job.get("rendition_job_id")
                if raw_rid is not None:
                    try:
                        running_rendition_ids.add(int(raw_rid))
                    except (TypeError, ValueError):
                        pass
                continue
            payload_val = job.get("payload")
            if isinstance(payload_val, str) and payload_val:
                bucket = running_payloads.setdefault(jid_kb, set())
                bucket.add(payload_val)
                norm = dbm._normalize_inbox_match_value(payload_val)
                if norm:
                    bucket.add(norm)
            doc_val = job.get("doc_id") or (job.get("result") or {}).get("document_id")
            if doc_val:
                running_doc_ids.setdefault(jid_kb, set()).add(str(doc_val))

        cancelling_rows: list[sqlite3.Row] = []
        queued_rows: list[sqlite3.Row] = []
        staged_rows: list[sqlite3.Row] = []
        error_rows: list[sqlite3.Row] = []
        done_rows: list[sqlite3.Row] = []
        rendition_running_rows: list[sqlite3.Row] = []
        rendition_queued_rows: list[sqlite3.Row] = []
        rendition_error_rows: list[sqlite3.Row] = []
        rendition_done_rows: list[sqlite3.Row] = []
        if conn is not None:
            cancelling_rows = _fetch_all_inbox_rows(conn, statuses=("cancelling",), order_sql="received_at ASC, id ASC")
            raw_received = _fetch_all_inbox_rows(conn, statuses=("received",), order_sql="received_at ASC, id ASC")
            for row in raw_received:
                rkb = int(row["kb_id"])
                active_set = running_payloads.get(rkb, set())
                if active_set and (dbm._inbox_row_active_candidates(row) & active_set):
                    continue
                if row["document_id"] and str(row["document_id"]) in running_doc_ids.get(rkb, set()):
                    continue
                queued_rows.append(row)
            if staged_ids:
                staged_rows = _fetch_inbox_rows(conn, staged_ids, statuses=("staged",), order_sql="received_at ASC, id ASC")
            error_rows = _fetch_all_inbox_rows(conn, statuses=("error", "failed"), order_sql="COALESCE(last_attempt, received_at) DESC, id DESC", limit=_HISTORY_LIMIT)
            done_rows = _fetch_all_inbox_rows(conn, statuses=("done",), order_sql="COALESCE(last_attempt, received_at) DESC, id DESC", limit=_HISTORY_LIMIT)

            try:
                cancelling_ids = {int(r["id"]) for r in cancelling_rows}
                for r in rj_store.list_queue_jobs(conn, statuses=("running",), order_sql="created_at ASC, id ASC"):
                    if int(r["id"]) not in running_rendition_ids:
                        rendition_running_rows.append(r)
                for r in rj_store.list_queue_jobs(conn, statuses=("waiting_parent", "queued"), order_sql="created_at ASC, id ASC"):
                    if r["parent_inbox_id"] is not None and int(r["parent_inbox_id"]) in cancelling_ids:
                        continue
                    rendition_queued_rows.append(r)
                rendition_error_rows = rj_store.list_queue_jobs(conn, statuses=("error", "failed"), order_sql="updated_at DESC, id DESC", limit=_HISTORY_LIMIT)
                rendition_done_rows = rj_store.list_queue_jobs(conn, statuses=("done",), order_sql="COALESCE(completed_at, updated_at) DESC, id DESC", limit=_HISTORY_LIMIT)
            except sqlite3.OperationalError:
                pass

        pending_purge_ops = coordinator.list_pending_purge_ops()
        has_pending_ops = bool(cancelling_rows or coordinator.list_pending_cancel_ops() or pending_purge_ops or rendition_running_rows)
        history_rows = [*error_rows, *done_rows]
        history_doc_keys = {(int(r["kb_id"]), str(r["document_id"])) for r in history_rows if r["document_id"]}
        history_payloads: dict[int, set[str]] = {}
        for row in history_rows:
            history_payloads.setdefault(int(row["kb_id"]), set()).update(dbm._inbox_row_active_candidates(row))

        dedup_completed_jobs: list[dict[str, Any]] = []
        for job in completed_jobs:
            jkb = int(job.get("kb_id") or 0)
            jkind = _normalize_job_kind(job.get("kind"))
            if jkind == "rendition":
                continue
            if jkind in _NON_INGEST_ACTIVE_JOB_KINDS:
                dedup_completed_jobs.append(job)
                continue
            jdoc = job.get("doc_id") or (job.get("result") or {}).get("document_id")
            if jdoc and (jkb, str(jdoc)) in history_doc_keys:
                continue
            jpayload = job.get("payload")
            jnorm = dbm._normalize_inbox_match_value(jpayload) if isinstance(jpayload, str) else ""
            kb_hist_payloads = history_payloads.get(jkb, set())
            if kb_hist_payloads and ((isinstance(jpayload, str) and jpayload in kb_hist_payloads) or (jnorm and jnorm in kb_hist_payloads)):
                continue
            dedup_completed_jobs.append(job)

        doc_targets: dict[str, int] = {}
        for job in running_jobs:
            jkb = int(job.get("kb_id") or 0)
            if not (is_admin or jkb in readable_kbs):
                continue
            did = job.get("doc_id") or (job.get("result") or {}).get("document_id")
            if did:
                doc_targets[str(did)] = jkb
        for job in dedup_completed_jobs:
            jkb = int(job.get("kb_id") or 0)
            if not (is_admin or jkb in readable_kbs):
                continue
            did = job.get("doc_id") or (job.get("result") or {}).get("document_id")
            if did:
                doc_targets[str(did)] = jkb
        for row in (*cancelling_rows, *queued_rows, *history_rows):
            rkb = int(row["kb_id"])
            if (is_admin or rkb in readable_kbs) and row["document_id"]:
                doc_targets[str(row["document_id"])] = rkb
        for row in staged_rows:
            if row["document_id"]:
                doc_targets[str(row["document_id"])] = int(row["kb_id"])
        for row in (*rendition_running_rows, *rendition_queued_rows, *rendition_error_rows, *rendition_done_rows):
            rkb = int(row["kb_id"])
            if (is_admin or rkb in readable_kbs) and row["document_id"]:
                doc_targets[str(row["document_id"])] = rkb

        doc_titles, doc_urls, doc_claims, doc_hidden = _resolve_document_metadata(conn, ctx.db_file, doc_targets, ensure_tokens=True, now=now) if conn is not None else ({}, {}, {}, {})

        def _can_view(rkb: int, doc_id_val: Any) -> bool:
            if is_admin:
                return True
            if rkb not in readable_kbs:
                return False
            if rkb not in my_kb_ids and doc_id_val and doc_hidden.get(str(doc_id_val), False):
                return False
            return True

        running_items: list[dict[str, Any]] = []
        for idx, job in enumerate(running_jobs):
            jkb = int(job.get("kb_id") or 0)
            kb_obj = readable_kbs.get(jkb) or all_kbs.get(jkb)
            owner_username, owner_display_name = _owner_for_kb(kb_obj, owners)
            raw_doc_id = job.get("doc_id") or (job.get("result") or {}).get("document_id")
            if _can_view(jkb, raw_doc_id):
                running_items.append(
                    _build_job_item(job, status="running", kb=kb_obj, is_mine=(jkb in my_kb_ids), manageable_kb_ids=manageable_kb_ids, doc_titles=doc_titles, doc_urls=doc_urls, fallback_index=idx, purge_allowed_for_kb=purge_cache.get(jkb, purge_allowed_global), owner_username=owner_username, owner_display_name=owner_display_name)
                )
            else:
                jkind = _normalize_job_kind(job.get("kind"))
                jstage = str(job.get("stage") or ("detail" if jkind == "rendition" else ("purge" if jkind == "purge" else "init")))
                running_items.append(
                    _build_redacted_queue_item(
                        kind=jkind,
                        raw_id=job.get("job_id") or idx,
                        kb_id=jkb,
                        status="running",
                        order=None,
                        stage=jstage,
                        stage_index=_stage_index(jstage, fallback=(3 if jkind in ("rendition", "purge") else 0)),
                        created_at=_float_or_none(job.get("started_at")),
                        updated_at=_float_or_none(job.get("updated_at") or job.get("started_at")),
                        owner_username=owner_username,
                        owner_display_name=owner_display_name,
                    )
                )
        for row in rendition_running_rows:
            rkb = int(row["kb_id"])
            kb_obj = readable_kbs.get(rkb) or all_kbs.get(rkb)
            owner_username, owner_display_name = _owner_for_kb(kb_obj, owners)
            if _can_view(rkb, row["document_id"]):
                running_items.append(
                    _build_rendition_item(row, status="running", order=None, kb=kb_obj, is_mine=(rkb in my_kb_ids), manageable_kb_ids=manageable_kb_ids, doc_titles=doc_titles, doc_urls=doc_urls, owner_username=owner_username, owner_display_name=owner_display_name)
                )
            else:
                running_items.append(
                    _build_redacted_queue_item(
                        kind="rendition",
                        raw_id=row["id"],
                        kb_id=rkb,
                        status="running",
                        order=None,
                        stage="detail",
                        stage_index=3,
                        created_at=_float_or_none(row["created_at"]),
                        updated_at=_float_or_none(row["updated_at"]),
                        owner_username=owner_username,
                        owner_display_name=owner_display_name,
                    )
                )

        queued_entries: list[tuple[tuple[int, float, int, str], str, Any]] = []
        for row in cancelling_rows:
            queued_entries.append(((0, float(row["received_at"] or 0.0), int(row["id"]), ""), "cancelling", row))
        for op in pending_purge_ops:
            queued_entries.append(((0, float(op.get("queued_at") or 0.0), 0, str(op.get("job_id") or "")), "purge_op", op))
        for row in queued_rows:
            queued_entries.append(((1, float(row["received_at"] or 0.0), int(row["id"]), ""), "inbox", row))
        for row in rendition_queued_rows:
            queued_entries.append(((1, float(row["created_at"] or 0.0), int(row["id"]), ""), "rendition", row))
        queued_entries.sort(key=lambda item: item[0])

        queued_items: list[dict[str, Any]] = []
        for idx, (_, entry_kind, entry) in enumerate(queued_entries):
            order = idx + 1
            if entry_kind == "purge_op":
                pkb = int(entry.get("kb_id") or 0)
                kb_obj = readable_kbs.get(pkb) or all_kbs.get(pkb)
                owner_username, owner_display_name = _owner_for_kb(kb_obj, owners)
                target_ids = [str(x) for x in entry.get("target_ids") or [] if x]
                first_doc_id = target_ids[0] if target_ids else None
                if _can_view(pkb, first_doc_id):
                    queued_items.append(_build_purge_op_item(entry, order=order, kb=kb_obj, is_mine=(pkb in my_kb_ids), owner_username=owner_username, owner_display_name=owner_display_name))
                else:
                    queued_items.append(_build_redacted_queue_item(kind="purge", raw_id=entry.get("job_id") or idx, kb_id=pkb, status="queued", order=order, stage="queued", stage_index=0, created_at=_float_or_none(entry.get("queued_at")), updated_at=_float_or_none(entry.get("queued_at")), owner_username=owner_username, owner_display_name=owner_display_name))
                continue
            row = entry
            rkb = int(row["kb_id"])
            kb_obj = readable_kbs.get(rkb) or all_kbs.get(rkb)
            owner_username, owner_display_name = _owner_for_kb(kb_obj, owners)
            is_vis = _can_view(rkb, row["document_id"])
            if entry_kind == "cancelling":
                if is_vis:
                    queued_items.append(_build_inbox_item(row, status="queued", order=order, kb=kb_obj, is_mine=(rkb in my_kb_ids), manageable_kb_ids=manageable_kb_ids, doc_titles=doc_titles, doc_urls=doc_urls, doc_claims=doc_claims, purge_allowed_for_kb=purge_cache.get(rkb, purge_allowed_global), cancel_queued=True, owner_username=owner_username, owner_display_name=owner_display_name))
                else:
                    queued_items.append(_build_redacted_queue_item(kind="ingest", raw_id=row["id"], kb_id=rkb, status="queued", order=order, stage="queued", stage_index=0, created_at=_float_or_none(row["received_at"]), updated_at=_float_or_none(row["last_attempt"] if row["last_attempt"] is not None else row["received_at"]), owner_username=owner_username, owner_display_name=owner_display_name))
            elif entry_kind == "inbox":
                if is_vis:
                    queued_items.append(_build_inbox_item(row, status="queued", order=order, kb=kb_obj, is_mine=(rkb in my_kb_ids), manageable_kb_ids=manageable_kb_ids, doc_titles=doc_titles, doc_urls=doc_urls, doc_claims=doc_claims, purge_allowed_for_kb=purge_cache.get(rkb, purge_allowed_global), owner_username=owner_username, owner_display_name=owner_display_name))
                else:
                    queued_items.append(_build_redacted_queue_item(kind="ingest", raw_id=row["id"], kb_id=rkb, status="queued", order=order, stage="queued", stage_index=0, created_at=_float_or_none(row["received_at"]), updated_at=_float_or_none(row["last_attempt"] if row["last_attempt"] is not None else row["received_at"]), owner_username=owner_username, owner_display_name=owner_display_name))
            else:
                if is_vis:
                    queued_items.append(_build_rendition_item(row, status="queued", order=order, kb=kb_obj, is_mine=(rkb in my_kb_ids), manageable_kb_ids=manageable_kb_ids, doc_titles=doc_titles, doc_urls=doc_urls, owner_username=owner_username, owner_display_name=owner_display_name))
                else:
                    st = "waiting_parent" if str(row["status"]) == "waiting_parent" else "queued"
                    queued_items.append(_build_redacted_queue_item(kind="rendition", raw_id=row["id"], kb_id=rkb, status="queued", order=order, stage=st, stage_index=0, created_at=_float_or_none(row["created_at"]), updated_at=_float_or_none(row["updated_at"]), owner_username=owner_username, owner_display_name=owner_display_name))

        staged_items: list[dict[str, Any]] = []
        for row in staged_rows:
            rkb = int(row["kb_id"])
            kb_obj = readable_kbs.get(rkb) or all_kbs.get(rkb)
            owner_username, owner_display_name = _owner_for_kb(kb_obj, owners)
            staged_items.append(
                _build_inbox_item(row, status="staged", order=None, kb=kb_obj, is_mine=(rkb in my_kb_ids), manageable_kb_ids=manageable_kb_ids, doc_titles=doc_titles, doc_urls=doc_urls, doc_claims=doc_claims, purge_allowed_for_kb=purge_cache.get(rkb, purge_allowed_global), owner_username=owner_username, owner_display_name=owner_display_name)
            )

        error_history_items: list[dict[str, Any]] = []
        done_history_items: list[dict[str, Any]] = []
        for row in error_rows:
            rkb = int(row["kb_id"])
            kb_obj = readable_kbs.get(rkb) or all_kbs.get(rkb)
            owner_username, owner_display_name = _owner_for_kb(kb_obj, owners)
            if _can_view(rkb, row["document_id"]):
                error_history_items.append(_build_inbox_item(row, status="error", order=None, kb=kb_obj, is_mine=(rkb in my_kb_ids), manageable_kb_ids=manageable_kb_ids, doc_titles=doc_titles, doc_urls=doc_urls, doc_claims=doc_claims, purge_allowed_for_kb=purge_cache.get(rkb, purge_allowed_global), owner_username=owner_username, owner_display_name=owner_display_name))
            else:
                error_history_items.append(_build_redacted_queue_item(kind="ingest", raw_id=row["id"], kb_id=rkb, status="error", order=None, stage="error", stage_index=0, created_at=_float_or_none(row["received_at"]), updated_at=_float_or_none(row["last_attempt"] if row["last_attempt"] is not None else row["received_at"]), owner_username=owner_username, owner_display_name=owner_display_name))
        for row in done_rows:
            rkb = int(row["kb_id"])
            kb_obj = readable_kbs.get(rkb) or all_kbs.get(rkb)
            owner_username, owner_display_name = _owner_for_kb(kb_obj, owners)
            if _can_view(rkb, row["document_id"]):
                done_history_items.append(_build_inbox_item(row, status="done", order=None, kb=kb_obj, is_mine=(rkb in my_kb_ids), manageable_kb_ids=manageable_kb_ids, doc_titles=doc_titles, doc_urls=doc_urls, doc_claims=doc_claims, purge_allowed_for_kb=purge_cache.get(rkb, purge_allowed_global), owner_username=owner_username, owner_display_name=owner_display_name))
            else:
                done_history_items.append(_build_redacted_queue_item(kind="ingest", raw_id=row["id"], kb_id=rkb, status="done", order=None, stage="done", stage_index=4, created_at=_float_or_none(row["received_at"]), updated_at=_float_or_none(row["last_attempt"] if row["last_attempt"] is not None else row["received_at"]), owner_username=owner_username, owner_display_name=owner_display_name))
        for row in rendition_error_rows:
            rkb = int(row["kb_id"])
            kb_obj = readable_kbs.get(rkb) or all_kbs.get(rkb)
            owner_username, owner_display_name = _owner_for_kb(kb_obj, owners)
            if _can_view(rkb, row["document_id"]):
                error_history_items.append(_build_rendition_item(row, status="error", order=None, kb=kb_obj, is_mine=(rkb in my_kb_ids), manageable_kb_ids=manageable_kb_ids, doc_titles=doc_titles, doc_urls=doc_urls, owner_username=owner_username, owner_display_name=owner_display_name))
            else:
                error_history_items.append(_build_redacted_queue_item(kind="rendition", raw_id=row["id"], kb_id=rkb, status="error", order=None, stage="error", stage_index=0, created_at=_float_or_none(row["created_at"]), updated_at=_float_or_none(row["updated_at"]), owner_username=owner_username, owner_display_name=owner_display_name))
        for row in rendition_done_rows:
            rkb = int(row["kb_id"])
            kb_obj = readable_kbs.get(rkb) or all_kbs.get(rkb)
            owner_username, owner_display_name = _owner_for_kb(kb_obj, owners)
            if _can_view(rkb, row["document_id"]):
                done_history_items.append(_build_rendition_item(row, status="done", order=None, kb=kb_obj, is_mine=(rkb in my_kb_ids), manageable_kb_ids=manageable_kb_ids, doc_titles=doc_titles, doc_urls=doc_urls, owner_username=owner_username, owner_display_name=owner_display_name))
            else:
                done_history_items.append(_build_redacted_queue_item(kind="rendition", raw_id=row["id"], kb_id=rkb, status="done", order=None, stage="done", stage_index=4, created_at=_float_or_none(row["created_at"]), updated_at=_float_or_none(row["updated_at"]), owner_username=owner_username, owner_display_name=owner_display_name))
        for idx, job in enumerate(dedup_completed_jobs):
            jstatus = "error" if str(job.get("stage") or "").lower() == "error" else "done"
            jkb = int(job.get("kb_id") or 0)
            kb_obj = readable_kbs.get(jkb) or all_kbs.get(jkb)
            owner_username, owner_display_name = _owner_for_kb(kb_obj, owners)
            raw_doc_id = job.get("doc_id") or (job.get("result") or {}).get("document_id")
            if _can_view(jkb, raw_doc_id):
                built_job = _build_job_item(job, status=jstatus, kb=kb_obj, is_mine=(jkb in my_kb_ids), manageable_kb_ids=manageable_kb_ids, doc_titles=doc_titles, doc_urls=doc_urls, fallback_index=idx, purge_allowed_for_kb=purge_cache.get(jkb, purge_allowed_global), owner_username=owner_username, owner_display_name=owner_display_name)
            else:
                jkind = _normalize_job_kind(job.get("kind"))
                jstage = "error" if jstatus == "error" else "done"
                built_job = _build_redacted_queue_item(kind=jkind, raw_id=job.get("job_id") or f"done:{idx}", kb_id=jkb, status=jstatus, order=None, stage=jstage, stage_index=(0 if jstatus == "error" else 4), created_at=_float_or_none(job.get("started_at")), updated_at=_float_or_none(job.get("updated_at") or job.get("completed_at") or job.get("started_at")), owner_username=owner_username, owner_display_name=owner_display_name)
            if jstatus == "error":
                error_history_items.append(built_job)
            else:
                done_history_items.append(built_job)

        def _history_sort_key(item: dict[str, Any]) -> tuple[float, int]:
            return (float(item["updated_at"] or 0.0), item["inbox_id"] or item["rendition_job_id"] or 0)

        error_history_items.sort(key=_history_sort_key, reverse=True)
        done_history_items.sort(key=_history_sort_key, reverse=True)
        error_history_items = error_history_items[:_HISTORY_LIMIT]
        done_history_items = done_history_items[:_HISTORY_LIMIT]
        history_items = [*error_history_items, *done_history_items]
        history_items.sort(key=_history_sort_key, reverse=True)

        error_count = sum(1 for item in history_items if item["status"] == "error")
        done_count = sum(1 for item in history_items if item["status"] == "done")
        items = [*running_items, *queued_items, *staged_items, *history_items]
    finally:
        if conn is not None:
            conn.close()

    if has_pending_ops:
        coordinator.ensure_recovery(ctx.db_file, settings)

    return {
        "max_slots": _MAX_EXPENSIVE_JOBS,
        "busy_slots": len(running_items),
        "purge_allowed": purge_allowed_global,
        "counts": {
            "running": len(running_items),
            "queued": len(queued_items),
            "staged": len(staged_items),
            "error": error_count,
            "done": done_count,
        },
        "items": items,
        "server_time": now,
    }


def _prepare_retry(ctx: AccountsContext, principal: Principal, inbox_id: int) -> tuple[Literal["ok"], Any, KnowledgeBaseInfo] | tuple[Literal["not_found"], int, None] | tuple[Literal["conflict"], int, str | None]:
    """Check ownership and status, then mark the inbox row as received before coordinator dispatch."""
    if not ctx.db_file.is_file():
        return ("not_found", 404, None)
    assert principal.account_id is not None
    account_id = int(principal.account_id)
    settings = _settings(ctx)
    theme_mgr = get_kb_manager(settings)
    is_admin = _is_admin(principal)

    def _update_row() -> tuple[Literal["ok"], Any, KnowledgeBaseInfo] | tuple[Literal["not_found"], int, None] | tuple[Literal["conflict"], int, str | None]:
        conn = open_db(ctx)
        try:
            row = dbm.get_inbox(conn, inbox_id, kb_id=dbm.ANY_KB)  # The row gives its knowledge base; the owner check below uses it.
            if row is None:
                return ("not_found", 404, None)
            kb_id = int(row["kb_id"])
            try:
                kb = theme_mgr.get_kb(kb_id)
            except KnowledgeBaseNotFound:
                return ("not_found", 404, None)
            owns_kb = kb.account_id is not None and int(kb.account_id) == account_id
            if not (is_admin or owns_kb):
                return ("not_found", 404, None)
            row_status = str(row["status"] or "")
            if row_status not in ("error", "failed"):
                return ("conflict", 409, row_status)
            cur = conn.execute("UPDATE raw_inbox SET status='received', error=NULL, next_retry_at=NULL WHERE id=? AND status IN ('error', 'failed')", (inbox_id,))
            conn.commit()
            if cur.rowcount == 0:
                return ("conflict", 409, row_status)
            kb_settings = theme_mgr.get_settings_for_kb(kb.id, settings)
            return ("ok", kb_settings, kb)
        finally:
            conn.close()

    return dbm.run_with_busy_retry(_update_row)


def _run_retry_inbox(kb_settings: Any, kb_id: int, inbox_id: int) -> None:
    IngestService(kb_settings, kb_id=kb_id).retry_inbox(inbox_id)


def _matching_running_job_id(data_dir: Path, kb_id: int, inbox_id: int, row: sqlite3.Row, doc_id: str | None) -> str | None:
    candidates = dbm._inbox_row_active_candidates(row)
    for job in get_active_jobs(data_dir):
        if not job.get("active") or int(job.get("kb_id") or 0) != kb_id:
            continue
        job_inbox_id = job.get("inbox_id")
        if job_inbox_id is not None and int(job_inbox_id) == inbox_id:
            return str(job.get("job_id") or "")
        jdoc = job.get("doc_id") or (job.get("result") or {}).get("document_id")
        if doc_id and jdoc and str(jdoc) == doc_id:
            return str(job.get("job_id") or "")
        jpayload = job.get("payload")
        if isinstance(jpayload, str) and jpayload:
            jnorm = dbm._normalize_inbox_match_value(jpayload)
            if jpayload in candidates or (jnorm and jnorm in candidates):
                return str(job.get("job_id") or "")
    return None


def _execute_inbox_cancel_dry_run(ctx: AccountsContext, principal: Principal, inbox_id: int, *, tombstone: bool) -> tuple[int, dict[str, Any] | None]:
    if not ctx.db_file.is_file():
        return 404, None
    assert principal.account_id is not None
    settings = _settings(ctx)
    theme_mgr = get_kb_manager(settings)
    is_admin = _is_admin(principal)
    coordinator = get_queue_coordinator(getattr(settings, "data_dir", None))
    conn = open_db(ctx, readonly=True)
    try:
        row = dbm.get_inbox(conn, inbox_id, kb_id=dbm.ANY_KB)  # The row gives its knowledge base; the owner check below uses it.
        if row is None:
            return 404, None
        kb_id = int(row["kb_id"])
        try:
            kb = theme_mgr.get_kb(kb_id)
        except KnowledgeBaseNotFound:
            return 404, None
        owns_kb = kb.account_id is not None and int(kb.account_id) == int(principal.account_id)
        if not (is_admin or owns_kb):
            return 404, None
        kb_settings = theme_mgr.get_settings_for_kb(kb.id, settings)
        data_dir = Path(getattr(kb_settings, "data_dir", settings.data_dir))
        purge_allowed = bool(getattr(kb_settings, "is_purge_allowed", getattr(settings, "is_purge_allowed", False)))
        row_status = str(row["status"] or "")
        if row_status == "cancelling":
            return 409, {"error": "cancel_already_queued"}
        doc_id = str(row["document_id"]) if row["document_id"] else None
        if (tombstone or doc_id is not None) and not purge_allowed:
            return 403, {"error": "purge_disabled_by_policy"}

        doc_row = conn.execute("SELECT id, claim_token, lease_expires_at, claimed_by_client_id FROM documents WHERE id=? AND kb_id=?", (doc_id, kb_id)).fetchone() if doc_id else None
        will_queue = bool(coordinator.has_active_jobs(data_dir) or coordinator.list_pending_cancel_ops())

        if row_status in ("received", "error", "failed") and (doc_id is None or doc_row is None):
            matched_job_id = _matching_running_job_id(data_dir, kb_id, inbox_id, row, doc_id)
            if matched_job_id is not None:
                return 409, {"error": "item_currently_running", "job_id": matched_job_id}
            safe_file = _safe_raw_file_path(data_dir, row["file_ref"])
            return 200, {
                "dry_run": True,
                "mode": "inbox_cancel",
                "inbox_id": inbox_id,
                "status": row_status,
                "purged_count": 0,
                "orphan_entities_count": 0,
                "shared_entities_count": 0,
                "orphan_relations_count": 0,
                "disk_files_count": 1 if safe_file is not None else 0,
                "federation_objects_count": 0,
                "claimed_active": False,
                "will_queue": False,
                "tombstone": tombstone,
            }

        if row_status == "staged" and doc_id is not None and doc_row is not None:
            now = time.time()
            lease_exp = _float_or_none(doc_row["lease_expires_at"])
            claimed_active = bool(doc_row["claim_token"] and lease_exp is not None and lease_exp > now)
            claimed_by = scrub_text(doc_row["claimed_by_client_id"]) if (claimed_active and doc_row["claimed_by_client_id"]) else None
            lease_out = lease_exp if claimed_active else None
            impact = dbm.estimate_document_purge_impact(conn, data_dir, [doc_id], kb_id=kb_id)
            return 200, {
                "dry_run": True,
                "mode": "staged_cancel",
                "inbox_id": inbox_id,
                "document_id": doc_id,
                "claimed_active": claimed_active,
                "claimed_by": claimed_by,
                "lease_expires_at": lease_out,
                **impact,
                "will_queue": will_queue,
                "tombstone": tombstone,
            }

        if row_status == "done" or (row_status in ("error", "failed") and doc_id is not None and doc_row is not None):
            if row_status in ("error", "failed"):
                matched_job_id = _matching_running_job_id(data_dir, kb_id, inbox_id, row, doc_id)
                if matched_job_id is not None:
                    return 409, {"error": "item_currently_running", "job_id": matched_job_id}
            if doc_id is None or doc_row is None:
                return 200, {
                    "dry_run": True,
                    "mode": "document_purge",
                    "inbox_id": inbox_id,
                    "document_id": doc_id,
                    "claimed_active": False,
                    "purged_count": 0,
                    "target_documents": [],
                    "orphan_entities_count": 0,
                    "shared_entities_count": 0,
                    "orphan_relations_count": 0,
                    "disk_files_count": 0,
                    "federation_objects_count": 0,
                    "will_queue": False,
                    "tombstone": tombstone,
                }
            impact = dbm.estimate_document_purge_impact(conn, data_dir, [doc_id], kb_id=kb_id)
            return 200, {
                "dry_run": True,
                "mode": "document_purge",
                "inbox_id": inbox_id,
                "document_id": doc_id,
                "claimed_active": False,
                **impact,
                "will_queue": will_queue,
                "tombstone": tombstone,
            }

        return 409, {"error": "inbox_not_cancellable", "status": row_status}
    finally:
        conn.close()


def _execute_inbox_cancel(ctx: AccountsContext, principal: Principal, inbox_id: int, *, dry_run: bool, tombstone: bool, force: bool) -> tuple[int, dict[str, Any] | None]:
    if dry_run:
        return _execute_inbox_cancel_dry_run(ctx, principal, inbox_id, tombstone=tombstone)
    if not ctx.db_file.is_file():
        return 404, None
    assert principal.account_id is not None
    account_id = int(principal.account_id)
    settings = _settings(ctx)
    theme_mgr = get_kb_manager(settings)
    is_admin = _is_admin(principal)
    coordinator = get_queue_coordinator(getattr(settings, "data_dir", None))

    def _write() -> tuple[int, dict[str, Any] | None]:
        conn = open_db(ctx)
        try:
            row = dbm.get_inbox(conn, inbox_id, kb_id=dbm.ANY_KB)  # The row gives its knowledge base; the owner check below uses it.
            if row is None:
                return 404, None
            kb_id = int(row["kb_id"])
            try:
                kb = theme_mgr.get_kb(kb_id)
            except KnowledgeBaseNotFound:
                return 404, None
            owns_kb = kb.account_id is not None and int(kb.account_id) == account_id
            if not (is_admin or owns_kb):
                return 404, None
            kb_settings = theme_mgr.get_settings_for_kb(kb.id, settings)
            data_dir = Path(getattr(kb_settings, "data_dir", settings.data_dir))
            purge_allowed = bool(getattr(kb_settings, "is_purge_allowed", getattr(settings, "is_purge_allowed", False)))
            row_status = str(row["status"] or "")
            if row_status == "cancelling":
                return 409, {"error": "cancel_already_queued"}
            doc_id = str(row["document_id"]) if row["document_id"] else None
            if (tombstone or doc_id is not None) and not purge_allowed:
                return 403, {"error": "purge_disabled_by_policy"}

            doc_row = conn.execute("SELECT id, claim_token, lease_expires_at, claimed_by_client_id FROM documents WHERE id=? AND kb_id=?", (doc_id, kb_id)).fetchone() if doc_id else None

            if row_status in ("received", "error", "failed") and (doc_id is None or doc_row is None):
                matched_job_id = _matching_running_job_id(data_dir, kb_id, inbox_id, row, doc_id)
                if matched_job_id is not None:
                    return 409, {"error": "item_currently_running", "job_id": matched_job_id}
                conn.execute("BEGIN IMMEDIATE")
                try:
                    cur = conn.execute("DELETE FROM raw_inbox WHERE id=? AND kb_id=? AND status IN ('received', 'error', 'failed')", (inbox_id, kb_id))
                    if cur.rowcount == 0:
                        conn.rollback()
                        return 409, {"error": "inbox_status_changed"}
                    if tombstone:
                        t_url = _inbox_url_for_tombstone(row)
                        conn.execute(
                            "INSERT OR REPLACE INTO purged_tombstones (id, kb_id, url, canonical_url, content_hash, reason, purged_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (f"inbox:{inbox_id}", kb_id, t_url, t_url, None, "queue_inbox_cancel", time.time()),
                        )
                    conn.commit()
                except Exception:
                    if conn.in_transaction:
                        conn.rollback()
                    raise
                unlink_unreferenced_raw_file(conn, data_dir, row["file_ref"])
                return 200, {"ok": True, "action": "cancelled", "inbox_id": inbox_id, "tombstone": tombstone}

            if row_status == "staged" and doc_id is not None and doc_row is not None:
                now = time.time()
                lease_exp = _float_or_none(doc_row["lease_expires_at"])
                claimed_active = bool(doc_row["claim_token"] and lease_exp is not None and lease_exp > now)
                claimed_by = scrub_text(doc_row["claimed_by_client_id"]) if (claimed_active and doc_row["claimed_by_client_id"]) else None
                lease_out = lease_exp if claimed_active else None
                if claimed_active and not force:
                    return 409, {"error": "staged_claim_active", "claimed_by": claimed_by, "lease_expires_at": lease_out}
                if coordinator.has_active_jobs(data_dir) or coordinator.list_pending_cancel_ops():
                    cur = conn.execute("UPDATE raw_inbox SET status='cancelling' WHERE id=? AND kb_id=? AND status=?", (inbox_id, kb_id, row_status))
                    conn.commit()
                    if cur.rowcount == 0:
                        return 409, {"error": "inbox_status_changed"}
                    coordinator.enqueue_cancel_purge(db_file=ctx.db_file, inbox_id=inbox_id, kb_id=kb_id, document_id=doc_id, prev_status=row_status, tombstone=tombstone, force=force, reason="queue_staged_cancel", file_ref=(str(row["file_ref"]) if row["file_ref"] else None))
                    return 202, {"ok": True, "action": "cancel_queued", "inbox_id": inbox_id, "document_id": doc_id, "tombstone": tombstone, "queued": True}
                dbm.purge_document_cascade(conn, data_dir, [doc_id], reason="queue_staged_cancel", dry_run=False, tombstone=tombstone, kb_id=kb_id, heal=False, vacuum=False)
                cur = conn.execute("DELETE FROM raw_inbox WHERE id=? AND kb_id=?", (inbox_id, kb_id))
                if cur.rowcount > 0:
                    conn.commit()
                unlink_unreferenced_raw_file(conn, data_dir, row["file_ref"])
                return 200, {"ok": True, "action": "purged_staged", "inbox_id": inbox_id, "document_id": doc_id, "tombstone": tombstone}

            if row_status == "done" or (row_status in ("error", "failed") and doc_id is not None and doc_row is not None):
                if row_status in ("error", "failed"):
                    matched_job_id = _matching_running_job_id(data_dir, kb_id, inbox_id, row, doc_id)
                    if matched_job_id is not None:
                        return 409, {"error": "item_currently_running", "job_id": matched_job_id}
                if doc_id is None or doc_row is None:
                    conn.execute("DELETE FROM raw_inbox WHERE id=? AND kb_id=?", (inbox_id, kb_id))
                    conn.commit()
                    return 200, {"ok": True, "action": "purged_document", "inbox_id": inbox_id, "document_id": doc_id, "tombstone": tombstone, "stats": {"purged_count": 0, "rolled_back_merges": 0, "pruned_entities": 0, "pruned_relations": 0, "disk_files_unlinked": 0}}
                if coordinator.has_active_jobs(data_dir) or coordinator.list_pending_cancel_ops():
                    cur = conn.execute("UPDATE raw_inbox SET status='cancelling' WHERE id=? AND kb_id=? AND status=?", (inbox_id, kb_id, row_status))
                    conn.commit()
                    if cur.rowcount == 0:
                        return 409, {"error": "inbox_status_changed"}
                    coordinator.enqueue_cancel_purge(db_file=ctx.db_file, inbox_id=inbox_id, kb_id=kb_id, document_id=doc_id, prev_status=row_status, tombstone=tombstone, force=force, reason="queue_panel_purge", file_ref=(str(row["file_ref"]) if row["file_ref"] else None))
                    return 202, {"ok": True, "action": "cancel_queued", "inbox_id": inbox_id, "document_id": doc_id, "tombstone": tombstone, "queued": True}
                report = dbm.purge_document_cascade(conn, data_dir, [doc_id], reason="queue_panel_purge", dry_run=False, tombstone=tombstone, kb_id=kb_id, heal=False, vacuum=False)
                cur = conn.execute("DELETE FROM raw_inbox WHERE id=? AND kb_id=?", (inbox_id, kb_id))
                if cur.rowcount > 0:
                    conn.commit()
                unlink_unreferenced_raw_file(conn, data_dir, row["file_ref"])
                rollback_stats = report.get("graph_rollback") or {}
                return 200, {
                    "ok": True,
                    "action": "purged_document",
                    "inbox_id": inbox_id,
                    "document_id": doc_id,
                    "tombstone": tombstone,
                    "stats": {
                        "purged_count": report.get("purged_count", 0),
                        "rolled_back_merges": rollback_stats.get("rolled_back_merges", 0),
                        "pruned_entities": rollback_stats.get("pruned_entities", 0),
                        "pruned_relations": rollback_stats.get("pruned_relations", 0),
                        "disk_files_unlinked": report.get("disk_files_unlinked", 0),
                    },
                }

            return 409, {"error": "inbox_not_cancellable", "status": row_status}
        finally:
            conn.close()

    return coordinator.run_serialized_write(_write)


def _execute_job_cancel(ctx: AccountsContext, principal: Principal, job_id: str, *, tombstone: bool) -> tuple[int, dict[str, Any] | None]:
    assert principal.account_id is not None
    settings = _settings(ctx)
    data_dir = Path(getattr(settings, "data_dir", "data"))
    job_file = data_dir / "active_jobs" / f"{job_id}.json"
    if not job_file.is_file():
        return 404, None
    try:
        job = json.loads(job_file.read_text(encoding="utf-8"))
    except Exception:
        return 404, None
    if not isinstance(job, dict):
        return 404, None
    kb_id = int(job.get("kb_id") or 0)
    theme_mgr = get_kb_manager(settings)
    try:
        kb = theme_mgr.get_kb(kb_id)
    except KnowledgeBaseNotFound:
        return 404, None
    is_admin = _is_admin(principal)
    owns_kb = kb.account_id is not None and int(kb.account_id) == int(principal.account_id)
    if not (is_admin or owns_kb):
        return 404, None
    kb_settings = theme_mgr.get_settings_for_kb(kb.id, settings)
    purge_allowed = bool(getattr(kb_settings, "is_purge_allowed", getattr(settings, "is_purge_allowed", False)))
    if tombstone and not purge_allowed:
        return 403, {"error": "purge_disabled_by_policy"}
    if not job.get("active"):
        return 409, {"error": "job_already_finished", "document_id": job.get("doc_id")}
    marker = active_mod.request_job_cancel(data_dir, job_id, tombstone=tombstone, reason="queue_running_cancel")
    if marker is None:
        return 409, {"error": "job_already_finished", "document_id": job.get("doc_id")}
    return 202, {"ok": True, "action": "cancel_requested", "job_id": job_id, "tombstone": tombstone}


def _prepare_rendition_retry(ctx: AccountsContext, principal: Principal, job_id: int) -> tuple[Literal["ok"], Any, KnowledgeBaseInfo] | tuple[Literal["not_found"], int, None] | tuple[Literal["conflict"], int, str | None]:
    if not ctx.db_file.is_file():
        return ("not_found", 404, None)
    assert principal.account_id is not None
    account_id = int(principal.account_id)
    settings = _settings(ctx)
    theme_mgr = get_kb_manager(settings)
    is_admin = _is_admin(principal)
    coordinator = get_queue_coordinator(getattr(settings, "data_dir", None))

    def _update_row() -> tuple[Literal["ok"], Any, KnowledgeBaseInfo] | tuple[Literal["not_found"], int, None] | tuple[Literal["conflict"], int, str | None]:
        conn = open_db(ctx)
        try:
            job = rj_store.get_job(conn, job_id)
            if job is None:
                return ("not_found", 404, None)
            try:
                kb = theme_mgr.get_kb(job.kb_id)
            except KnowledgeBaseNotFound:
                return ("not_found", 404, None)
            owns_kb = kb.account_id is not None and int(kb.account_id) == account_id
            if not (is_admin or owns_kb):
                return ("not_found", 404, None)
            if job.status not in ("error", "failed"):
                return ("conflict", 409, job.status)
            if not rj_store.requeue_for_retry(conn, job_id):
                return ("conflict", 409, job.status)
            conn.commit()
            kb_settings = theme_mgr.get_settings_for_kb(kb.id, settings)
            return ("ok", kb_settings, kb)
        finally:
            conn.close()

    return coordinator.run_serialized_write(_update_row, operation="rendition_retry")


def _execute_rendition_cancel(ctx: AccountsContext, principal: Principal, job_id: int) -> tuple[int, dict[str, Any] | None]:
    if not ctx.db_file.is_file():
        return 404, None
    assert principal.account_id is not None
    account_id = int(principal.account_id)
    settings = _settings(ctx)
    theme_mgr = get_kb_manager(settings)
    is_admin = _is_admin(principal)
    coordinator = get_queue_coordinator(getattr(settings, "data_dir", None))

    def _write() -> tuple[int, dict[str, Any] | None]:
        conn = open_db(ctx)
        try:
            job = rj_store.get_job(conn, job_id)
            if job is None:
                return 404, None
            try:
                kb = theme_mgr.get_kb(job.kb_id)
            except KnowledgeBaseNotFound:
                return 404, None
            owns_kb = kb.account_id is not None and int(kb.account_id) == account_id
            if not (is_admin or owns_kb):
                return 404, None
            if job.status in ("waiting_parent", "queued", "error", "failed"):
                if not rj_store.mark_cancelled(conn, job_id):
                    return 409, {"error": "rendition_not_cancellable", "status": job.status}
                conn.commit()
                return 200, {"ok": True, "action": "cancelled_rendition", "rendition_job_id": job_id}
            if job.status == "running":
                kb_settings = theme_mgr.get_settings_for_kb(kb.id, settings)
                data_dir = Path(getattr(kb_settings, "data_dir", settings.data_dir))
                active_match = next(
                    (
                        j
                        for j in get_active_jobs(data_dir)
                        if j.get("active") and str(j.get("kind") or "") == "rendition" and int(j.get("rendition_job_id") or 0) == job_id
                    ),
                    None,
                )
                if active_match is None:
                    rj_store.mark_cancelled(conn, job_id)
                    conn.commit()
                    return 200, {"ok": True, "action": "cancelled_rendition", "rendition_job_id": job_id}
                marker = active_mod.request_job_cancel(
                    data_dir,
                    str(active_match["job_id"]),
                    tombstone=False,
                    reason="queue_rendition_cancel",
                )
                if marker is None:
                    return 409, {"error": "job_already_finished"}
                return 202, {"ok": True, "action": "cancel_requested", "rendition_job_id": job_id, "job_id": str(active_match["job_id"])}
            return 409, {"error": "rendition_not_cancellable", "status": job.status}
        finally:
            conn.close()

    return coordinator.run_serialized_write(_write, operation="rendition_cancel")


async def _optional_json_body(request: Request) -> dict[str, Any]:
    raw = await request.body()
    if not raw or not raw.strip():
        return {}
    return await read_json_body(request)


def routes(ctx: AccountsContext) -> list[Route]:
    async def job_queue_get(request: Request) -> Response:
        principal, denied = _owner(request)
        if denied is not None:
            return denied
        state = await asyncio.to_thread(_collect_queue_state, ctx, principal)
        return JSONResponse(state, headers=NO_STORE)

    async def job_queue_retry_post(request: Request) -> Response:
        principal, denied = _owner(request)
        if denied is not None:
            return denied
        inbox_id = _positive_int(request.path_params.get("inbox_id"))
        if inbox_id is None:
            return _not_found_no_store()
        outcome = await asyncio.to_thread(_prepare_retry, ctx, principal, inbox_id)
        if outcome[0] == "not_found":
            return _not_found_no_store()
        if outcome[0] == "conflict":
            return JSONResponse({"error": "inbox_not_retryable", "status": outcome[2]}, status_code=409, headers=NO_STORE)
        _, kb_settings, kb = outcome
        settings = _settings(ctx)
        coordinator = get_queue_coordinator(getattr(settings, "data_dir", None))
        coordinator.enqueue_retry(db_file=ctx.db_file, kb_settings=kb_settings, kb_id=kb.id, inbox_id=inbox_id, retry_fn=_run_retry_inbox)
        return JSONResponse({"ok": True, "inbox_id": inbox_id, "status": "queued"}, status_code=202, headers=NO_STORE)

    async def job_queue_cancel_post(request: Request) -> Response:
        principal, denied = _owner(request)
        if denied is not None:
            return denied
        inbox_id = _positive_int(request.path_params.get("inbox_id"))
        if inbox_id is None:
            return _not_found_no_store()
        body = await _optional_json_body(request)
        for field in ("dry_run", "tombstone", "force"):
            if field in body and not isinstance(body[field], bool):
                return JSONResponse({"error": "invalid_request", "fields": [field]}, status_code=400, headers=NO_STORE)
        dry_run = bool(body.get("dry_run", False))
        tombstone = bool(body.get("tombstone", False))
        force = bool(body.get("force", False))
        status_code, payload = await asyncio.to_thread(_execute_inbox_cancel, ctx, principal, inbox_id, dry_run=dry_run, tombstone=tombstone, force=force)
        if payload is None:
            return _not_found_no_store()
        return JSONResponse(payload, status_code=status_code, headers=NO_STORE)

    async def job_queue_job_cancel_post(request: Request) -> Response:
        principal, denied = _owner(request)
        if denied is not None:
            return denied
        job_id = str(request.path_params.get("job_id") or "")
        if not _JOB_ID_RE.fullmatch(job_id):
            return _not_found_no_store()
        body = await _optional_json_body(request)
        if "tombstone" in body and not isinstance(body["tombstone"], bool):
            return JSONResponse({"error": "invalid_request", "fields": ["tombstone"]}, status_code=400, headers=NO_STORE)
        tombstone = bool(body.get("tombstone", False))
        status_code, payload = await asyncio.to_thread(_execute_job_cancel, ctx, principal, job_id, tombstone=tombstone)
        if payload is None:
            return _not_found_no_store()
        return JSONResponse(payload, status_code=status_code, headers=NO_STORE)

    async def job_queue_rendition_retry_post(request: Request) -> Response:
        principal, denied = _owner(request)
        if denied is not None:
            return denied
        job_id = _positive_int(request.path_params.get("job_id"))
        if job_id is None:
            return _not_found_no_store()
        outcome = await asyncio.to_thread(_prepare_rendition_retry, ctx, principal, job_id)
        if outcome[0] == "not_found":
            return _not_found_no_store()
        if outcome[0] == "conflict":
            return JSONResponse({"error": "rendition_not_retryable", "status": outcome[2]}, status_code=409, headers=NO_STORE)
        _, kb_settings, kb = outcome
        settings = _settings(ctx)
        coordinator = get_queue_coordinator(getattr(settings, "data_dir", None))
        coordinator.enqueue_rendition_job(
            db_file=ctx.db_file,
            kb_settings=kb_settings,
            kb_id=kb.id,
            job_id=job_id,
            run_fn=_run_background_rendition_job,
        )
        return JSONResponse({"ok": True, "rendition_job_id": job_id, "status": "queued"}, status_code=202, headers=NO_STORE)

    async def job_queue_rendition_cancel_post(request: Request) -> Response:
        principal, denied = _owner(request)
        if denied is not None:
            return denied
        job_id = _positive_int(request.path_params.get("job_id"))
        if job_id is None:
            return _not_found_no_store()
        status_code, payload = await asyncio.to_thread(_execute_rendition_cancel, ctx, principal, job_id)
        if payload is None:
            return _not_found_no_store()
        return JSONResponse(payload, status_code=status_code, headers=NO_STORE)

    return [
        Route(ME_JOB_QUEUE_PATH, job_queue_get, methods=["GET", "HEAD"]),
        Route(ME_JOB_QUEUE_RETRY_PATH, job_queue_retry_post, methods=["POST"]),
        Route(ME_JOB_QUEUE_CANCEL_PATH, job_queue_cancel_post, methods=["POST"]),
        Route(ME_JOB_QUEUE_JOB_CANCEL_PATH, job_queue_job_cancel_post, methods=["POST"]),
        Route(ME_JOB_QUEUE_RENDITION_RETRY_PATH, job_queue_rendition_retry_post, methods=["POST"]),
        Route(ME_JOB_QUEUE_RENDITION_CANCEL_PATH, job_queue_rendition_cancel_post, methods=["POST"]),
    ]
